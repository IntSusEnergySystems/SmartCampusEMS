/* ============================================================
   Smart Campus V2G — EMS control interface (/control<site>/)
   ------------------------------------------------------------
    ONE IDEA: a consigne timeline. Every line is a power setpoint —
    the first one ("Maintenant") applies immediately, the following
    ones at their own time. Each line carries its own slider and,
    for devices with a battery/vehicle SoC, its own SoC window
    (floor on the discharge side / ceiling on the charge side).

    SITE: one codebase serves every site — the site (and the device
    catalogue, page title, Eniris warning, telemetry site) comes
    from ?action=devices, which derives it from the URL alias
    (/control<site>/, symlinks to the same control/ directory).

    HIERARCHY: the device tabs (level 1) select the apparatus; when
    a device bundles several CONTROLS (independent subsystems — the
    SMA hybrid has a battery and a PV limit; the SigenStor has an
    ESS battery and a DC EV charger), a second selector row (level
    2) appears underneath: one pill per control, its own timeline,
    plot, SoC window and action buttons. Controls declared
    `exclusive` (SMA: one shared operating-mode register) release
    their siblings when one is applied — the released pill is shown
    as such.

    - The "Maintenant" slider parks itself on the *measured* power
       (control.measure in the device YAML) or on the active override
       when there is one, and stops following as soon as the operator
       touches it. The small triangle above the rail always marks the
       latest measurement, so measured-vs-setpoint is visible.
     - Scheduled lines mirror the pending rows of ems_commands
       (execute_at ahead). A line whose time has passed disappears and
       the ones below shift up (local prune + 10 s server poll).
     - The SoC window maps onto the EMS stop condition: charging sends
       target_soc = ceiling, discharging target_soc = floor. Bounds
       left at their limits (0 / 100 %) send no stop condition.
     - Slider at 0 on a bidirectional device = mode "none" = restore —
       unless the control declares `zero: hold` (Sigen DC chargers): there
       0 is a real 0 W setpoint and ↺ is the only release.
     - A control may set something else than a power (`kind` in the YAML):
       a temperature is the same slider in °C with decimals; a switch or a
       choice of modes has one button per state in place of the slider
       (`choices`: the value of a line is then the index of its state, -1
       for none). Both can be scheduled like the rest.
     - Value-less actions (wake, charger_on…) are standalone buttons:
       they are never part of the schedule. Control-scoped buttons sit
       in the level-2 banner; device-level ones in the side card.
     - Everything else is unchanged: POST set/clear/cancel →
       ems_commands → bridge → MQTT → the Pi patches its override file
       and applies it (~1–4 s). See docs/ems_control.md.
     Polling: history 2 s while a command is in flight else 15 s;
     setpoint 5 s; schedule 10 s; readings 15 s; plot 60 s.
     ============================================================ */

"use strict";

const EMS_CONTROL = {
  api: "api.php",
  monitoringApi: "/api/monitoring.php",
  site: null,             // set from ?action=devices (from the URL)
  timeZone: "Europe/Brussels",
  locale: "fr-BE",
  historyFastMs: 2000,   // while pending/sent rows exist
  historySlowMs: 15000,
  setpointMs: 5000,
  scheduleMs: 10000,
  readingsMs: 15000,
  chartMs: 60000,
  tickMs: 1000,          // countdowns + prune of due lines
  scheduleStepMin: 30,   // default gap for a new scheduled line
  chartHours: 6,
};

const el = (id) => document.getElementById(id);

const state = {
  devices: null,     // dkey -> device spec (from the device YAML)
  tab: null,         // selected level-1 entry id (group id or device dkey)
  device: "",        // selected dkey
  control: "",       // selected control id (level-2 selector; "" = sole control)
  rows: [],          // consigne timeline of the selected (device, control)
  nodes: new Map(),  // row key -> DOM element
  schedule: [],      // pending scheduled commands (all devices)
  setpoint: null,    // ems_setpoint mirror payload (incl. the _strategy block)
  strategy: null,    // ?action=devices → {available, state, auto_count, …}
  pilotBusy: false,  // a pilot switch is in flight
  latest: null,      // /api/monitoring.php?action=latest payload
  series: null,      // ?action=series payload for the plot
  chart: null,
  dragging: false,
  renderPending: false,
  historyBusy: false,
  historyTimer: null,
  seq: 0,            // local key counter for unsaved lines
};

/* ---------------- small helpers ---------------- */

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const pad2 = (n) => String(n).padStart(2, "0");

function fmtInt(v) {
  return Math.round(Number(v) || 0).toLocaleString(EMS_CONTROL.locale);
}

/** Signed display of a setpoint / measurement: "+2 400", "−1 000", "0". */
function fmtSigned(v) {
  const n = Math.round(Number(v) || 0);
  return (n > 0 ? "+" : n < 0 ? "−" : "") + fmtInt(Math.abs(n));
}

/** Signed only where the sign carries meaning (bidirectional devices); whole
    numbers, except a temperature. */
function fmtValue(v, signed, unit) {
  if (unit === "°C") {
    return (Number(v) || 0).toLocaleString(EMS_CONTROL.locale, { minimumFractionDigits: 1, maximumFractionDigits: 2 });
  }
  return signed ? fmtSigned(v) : fmtInt(v);
}

function fmtWithUnit(v, unit, signed) {
  return `${fmtValue(v, signed !== false, unit)} ${unit || ""}`.trim();
}

/** Parse what the operator typed in a value field (spaces, +, −, comma). */
function parseSigned(str) {
  const s = String(str)
    .replace(/[\s   ]/g, "")
    .replace(/[−–]/g, "-")
    .replace(/\+/g, "")
    .replace(/,/g, ".");
  const n = parseFloat(s);
  return isNaN(n) ? null : n;
}

/* UTC ISO from the API → Europe/Brussels display. */
function fmtUtc(iso, opts) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return new Intl.DateTimeFormat(EMS_CONTROL.locale, Object.assign({
    timeZone: EMS_CONTROL.timeZone,
    dateStyle: "short",
    timeStyle: "medium",
  }, opts)).format(d);
}

/* --- Brussels wall clock (the API speaks Brussels local for execute_at) --- */

function bxParts(date) {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: EMS_CONTROL.timeZone,
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const get = (t) => parts.find((p) => p.type === t).value;
  return { date: `${get("year")}-${get("month")}-${get("day")}`, time: `${get("hour")}:${get("minute")}` };
}

const bxStamp = (date) => { const p = bxParts(date); return `${p.date}T${p.time}`; };
const bxDate = (date) => bxParts(date).date;
const bxTime = (date) => bxParts(date).time;

/** Brussels wall clock "YYYY-MM-DDTHH:MM" → Date (DST-safe by iteration). */
function fromBx(stamp) {
  const asUtc = Date.parse(stamp + ":00Z");
  let guess = asUtc;
  for (let i = 0; i < 2; i++) {
    const off = Date.parse(bxStamp(new Date(guess)) + ":00Z") - guess;
    guess = asUtc - off;
  }
  return new Date(guess);
}

/** "YYYY-MM-DD" + 1 day (calendar arithmetic, DST-proof). */
function bxNextDay(dateStr) {
  const [y, m, d] = dateStr.split("-").map(Number);
  const u = new Date(Date.UTC(y, m - 1, d) + 86400000);
  return `${u.getUTCFullYear()}-${pad2(u.getUTCMonth() + 1)}-${pad2(u.getUTCDate())}`;
}

/** A HH:MM typed by the operator → next occurrence at/after `after`. */
function resolveTime(hhmm, after) {
  const floor = (after || new Date()).getTime();
  let day = bxDate(new Date(Math.max(floor, Date.now())));
  let when = fromBx(`${day}T${hhmm}`);
  if (when.getTime() <= floor + 30000) {
    when = fromBx(`${bxNextDay(day)}T${hhmm}`);
  }
  return when;
}

/** "dans 12 min" / "demain · dans 14 h" — the countdown under a time field. */
function relLabel(date) {
  const diff = date.getTime() - Date.now();
  if (diff <= 0) return "échue";
  const mins = Math.round(diff / 60000);
  let rel;
  if (mins < 1) rel = "imminent";
  else if (mins < 60) rel = `dans ${mins} min`;
  else if (mins < 1440) rel = `dans ${Math.floor(mins / 60)} h ${pad2(mins % 60)}`;
  else rel = `dans ${Math.round(mins / 1440)} j`;
  const today = bxDate(new Date());
  const day = bxDate(date);
  if (day === today) return rel;
  return (day === bxNextDay(today) ? "demain · " : `${day.slice(8, 10)}/${day.slice(5, 7)} · `) + rel;
}

function ago(iso) {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (isNaN(t)) return null;
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `il y a ${s} s`;
  if (s < 3600) return `il y a ${Math.round(s / 60)} min`;
  return `il y a ${Math.round(s / 3600)} h`;
}

async function getJson(url) {
  const res = await fetch(url, { headers: { "X-Requested-With": "XMLHttpRequest" } });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body || body.ok === false) {
    throw new Error((body && body.error) || `HTTP ${res.status}`);
  }
  return body;
}

async function postJson(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    body: JSON.stringify(payload),
  });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body || body.ok === false) {
    throw new Error((body && body.error) || `HTTP ${res.status}`);
  }
  return body;
}

function setStatus(msg, cls) {
  const box = el("cmd-status");
  box.textContent = msg || "";
  box.className = "ems-status" + (cls ? " " + cls : "");
}

/* ---------------- device / control spec helpers ---------------- */

function deviceSpec(dkey) {
  return (state.devices && state.devices[dkey || state.device]) || null;
}

/** Control list of a device; v1 single-control devices give [{id: "", …}]. */
function deviceControls(dkey) {
  const s = deviceSpec(dkey);
  return (s && s.controls) || [];
}

function controlSpec(dkey, cid) {
  const list = deviceControls(dkey);
  return list.find((c) => c.id === cid) || list[0] || null;
}

/** Selected control of the selected device — the timeline's spec. */
function currentSpec() {
  return controlSpec(state.device, state.control);
}

function isMultiControl(dkey) {
  return deviceControls(dkey).length > 1;
}

function defaultControl(dkey) {
  const c = deviceControls(dkey)[0];
  return c ? c.id : "";
}

/** Every mode word a control understands (power directions + action buttons). */
function controlModes(c) {
  const modes = [];
  if (c && c.power && !c.choices) {
    modes.push(c.power.charge_mode);
    if (c.power.discharge_mode) modes.push(c.power.discharge_mode);
  }
  (c && c.choices || []).forEach((a) => modes.push(a.mode));
  (c && c.actions || []).forEach((a) => modes.push(a.mode));
  return modes;
}

/**
 * Resolve the control a command/queue row targets: explicit params.control,
 * else the device's sole control, else the unique control owning the mode
 * word (mirrors control/api.php). Returns null when ambiguous or unknown.
 */
function resolveControlId(dkey, mode, cid) {
  const list = deviceControls(dkey);
  if (cid) return list.some((c) => c.id === cid) ? cid : null;
  if (list.length === 1) return list[0].id;
  const owners = list.filter((c) => controlModes(c).includes(mode));
  return owners.length === 1 ? owners[0].id : null;
}

/** Control id of a queue/mirror entry ("" for single-control devices). */
function entryControl(entry, dkey) {
  const cid = (entry && entry.params && entry.params.control) || "";
  if (cid) return cid;
  const mode = (entry && (entry.mode || entry.command)) || "";
  const resolved = resolveControlId(dkey, mode, "");
  return resolved === null ? null : resolved;
}

function controlLabel(dkey, cid) {
  const c = controlSpec(dkey, cid);
  return (c && (c.label || c.id)) || "";
}

function deviceLabel(dkey) {
  const spec = deviceSpec(dkey);
  return (spec && spec.label) || dkey;
}

function shortLabel(dkey) {
  // "Ambibox ambiCHARGE — borne DC V2G" → "Ambibox ambiCHARGE"
  return shortText(deviceLabel(dkey));
}

function shortText(s) {
  return String(s || "").split("—")[0].trim();
}

function isBidirectional(p) {
  return !!(p && p.discharge_mode && p.min < 0);
}

/**
 * Where a slider sits when nothing is being asked of the device: 0 for a
 * bidirectional one (neither charging nor discharging), but the *top* of the
 * scale for a curtailment slider — 100 % on the SMA means "no limit", while
 * 0 % would mean "PV fully curtailed". No state at all for a switch.
 */
function neutralValue(p) {
  if (p.choices) return -1;
  if (isBidirectional(p)) return 0;
  return p.unit === "%" ? p.max : p.min;
}

function clampStep(v, p) {
  const step = p.step || 1;
  const n = Number((Math.round((Number(v) || 0) / step) * step).toFixed(2));
  return Math.max(p.min, Math.min(p.max, n));
}

function latestReading(channel, dkey) {
  const data = state.latest && state.latest.available && state.latest.data;
  const dev = data && data[dkey || state.device];
  return (dev && dev[channel]) || null;
}

/** Measured power in slider units (null when unavailable or unit-incompatible). */
function measuredValue() {
  const spec = currentSpec();
  if (!spec || !spec.measure || !spec.power) return null;
  const r = latestReading(spec.measure.channel);
  if (!r || r.value === null || r.value === undefined) return null;
  if (spec.power.choices) return spec.kind === "switch" ? (Number(r.value) ? 1 : 0) : null;
  if ((spec.measure.unit || r.unit) !== spec.power.unit) return null;
  return Number(r.value) * (spec.measure.scale || 1);
}

/** Measured power for display, whatever its unit ({value, unit, ts} | null). */
function measuredDisplay() {
  const spec = currentSpec();
  if (!spec || !spec.measure) return null;
  const r = latestReading(spec.measure.channel);
  if (!r || r.value === null || r.value === undefined) return null;
  return {
    value: Number(r.value) * (spec.measure.scale || 1),
    unit: spec.measure.unit || r.unit || "",
    ts: r.ts,
  };
}

/**
 * The numeric setpoint carried by a command/override payload. The queue writes
 * it as `value`, while the Pi's setpoint mirror republishes it under the
 * driver's own param key (`power_w`, `percent` — see the drivers' mode_map()),
 * so both spellings have to be understood here.
 */
const POWER_PARAM_KEYS = ["value", "power_w", "percent", "temperature_c"];

function paramValue(params) {
  const p = params || {};
  for (const k of POWER_PARAM_KEYS) {
    if (p[k] !== undefined && p[k] !== null && p[k] !== "" && isFinite(Number(p[k]))) {
      return Number(p[k]);
    }
  }
  return null;
}

/** Active override for the selected (device, control), as a signed setpoint. */
function appliedSetpoint() {
  const sp = state.setpoint;
  const spec = currentSpec();
  if (!sp || !sp.available || !spec || !spec.power) return null;
  const dev = (sp.setpoints || {})[state.device];
  if (!dev) return null;
  // v2 mirror: {dkey: {control_id: {command, params}}}. The pre-v2 mirror
  // put the entry directly under the dkey — read it for the control the
  // mode word resolves to, so a not-yet-restarted Pi still displays.
  let ov = dev[spec.id];
  if (!ov && dev.command) {
    const legacyCid = entryControl({ mode: dev.command, params: dev.params }, state.device);
    if (legacyCid === spec.id) ov = dev;
  }
  if (!ov || !ov.command || ov.command === "none") return null;
  const p = spec.power;
  if (p.choices) {
    const i = p.choices.findIndex((c) => c.mode === (ov.mode || ov.command));
    return i < 0 ? null : { value: i, target_soc: null };
  }
  const raw = paramValue(ov.params);
  if (raw === null) return null;                       // action-mode override
  // The mirror carries the generic mode word (`mode`) next to the driver-level
  // command; the sliders are declared in mode words, so prefer it. `command`
  // is the fallback for a Pi that has not been updated yet.
  const mode = ov.mode || ov.command;
  let value;
  if (p.discharge_mode && mode === p.discharge_mode) value = -raw;
  else if (mode === p.charge_mode) value = raw;
  else return null;
  const t = ov.target_soc !== undefined && ov.target_soc !== "" && ov.target_soc !== null
    ? parseInt(ov.target_soc, 10)
    : parseInt((ov.params || {}).target_soc, 10);
  return { value, target_soc: isNaN(t) ? null : t };
}

/** SoC window → the EMS stop condition for that direction. */
function socTarget(spec, value, socMin, socMax) {
  if (!spec.soc) return null;
  if (value > 0 && socMax !== null && socMax < spec.soc.max) return socMax;
  if (value < 0 && socMin !== null && socMin > spec.soc.min) return socMin;
  return null;
}

function summarize(dkey, mode, params) {
  const dspec = deviceSpec(dkey);
  const p = params || {};
  const labels = {
    charge: "Charge", discharge: "Décharge", limit: "Limitation",
    wake: "Réveil borne", charger_on: "Démarrage borne DC",
    charger_off: "Arrêt borne DC", remote_ems: "Remote EMS", none: "Restaurer",
    temperature: "Température",
  };
  // Prefix the control on multi-control devices: "Batterie ESS · Charge 2 kW"
  const cid = entryControl({ mode, params: p }, dkey);
  const choices = (cid !== null && (controlSpec(dkey, cid) || {}).choices) || [];
  let out = (choices.find((c) => c.mode === mode) || {}).label || labels[mode] || mode;
  if (cid && isMultiControl(dkey)) {
    out = `${controlLabel(dkey, cid)} · ${out}`;
  }
  const cspec = cid !== null ? controlSpec(dkey, cid) : null;
  const v = paramValue(p);
  if (v !== null) {
    const unit = (cspec && cspec.power && cspec.power.unit) || "";
    out += ` ${fmtValue(v, false, unit)}${unit ? " " + unit : ""}`;
  }
  if (p.target_soc !== undefined) out += ` · arrêt à ${p.target_soc} % SoC`;
  if (p.duration_s) {
    const mins = Math.round(p.duration_s / 60);
    out += ` · ${mins >= 60 ? Math.round(mins / 6) / 10 + " h" : mins + " min"}`;
  }
  return out;
}

/* ------- type tabs (level 1) + member/control pills (level 2) --------------
 *
 * Level 1 = one tab per controllable TYPE, in registry order. Devices may
 * declare a `group:` in the registry ({id, label}): every member of a group
 * collapses into a single tab ("Bornes DC Sigen (P52)" for the five EVDC).
 * Ungrouped devices get their own tab.
 * Level 2 = one pill per reachable (device, control) pair of the selected
 * tab — the sub-devices inside a group ("Borne DC 1"…), or the controls of
 * one multi-control device (SMA Batterie / Limite PV). Hidden when there is
 * only one pair. Commands always target the real device dkey.
 * -------------------------------------------------------------------------- */

/** Level-1 entries: [{id, label, members: [dkey…]}]. */
function topLevelTabs() {
  const tabs = [];
  const byId = new Map();
  for (const dkey of Object.keys(state.devices || {})) {
    const g = (deviceSpec(dkey) || {}).group;
    if (g && g.id) {
      if (!byId.has(g.id)) {
        const t = { id: g.id, label: g.label || g.id, members: [] };
        byId.set(g.id, t);
        tabs.push(t);
      }
      byId.get(g.id).members.push(dkey);
    } else {
      tabs.push({ id: dkey, label: deviceLabel(dkey), members: [dkey] });
    }
  }
  return tabs;
}

function currentTab() {
  const tabs = topLevelTabs();
  return tabs.find((t) => t.id === state.tab) || tabs[0] ||
    { id: "", label: "", members: state.device ? [state.device] : [] };
}

function renderTabs() {
  const box = el("device-tabs");
  box.innerHTML = "";
  for (const t of topLevelTabs()) {
    const pending = state.schedule.filter((c) => t.members.includes(c.device)).length;
    const active = t.members.some((dk) =>
      deviceControls(dk).some((c) => controlOverride(dk, c.id)));
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ems-tab";
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", String(t.id === state.tab));
    btn.title = t.label;
    btn.innerHTML = esc(shortText(t.label)) +
      (active ? ' <span class="ems-tab__dot" title="Override actif dans ce groupe"></span>' : "") +
      (pending ? ` <span class="ems-tab__badge" title="${pending} consigne(s) planifiée(s)">${pending}</span>` : "");
    btn.addEventListener("click", () => selectTab(t));
    box.appendChild(btn);
  }
  renderControlTabs();
}

/* ---------------- pilotage : manuel vs stratégie ----------------
   A control is driven either by the operator (this page) or by the site
   strategy script (script.html, same site alias). The EMS publishes which, inside
   setpoint mirror under the reserved `_strategy` key — so the switch below
   always shows what the EMS really does, never a local guess.
   With the strategy disabled on the EMS the switch is not rendered at all and
   this page behaves exactly as it did before. See docs/ems_strategy.md. */

/** The `_strategy` block of the mirror, or null when the feature is off. */
function strategyBlock() {
  const sp = state.setpoint;
  const block = sp && sp.available && sp.setpoints ? sp.setpoints._strategy : null;
  return block && typeof block === "object" ? block : null;
}

function strategyAvailable() {
  return !!strategyBlock() || !!(state.strategy && state.strategy.available);
}

/** "manual" | "auto" for one control — mirror first, config as a fallback. */
function pilotOf(dkey, cid) {
  const block = strategyBlock();
  if (block && block.pilot) {
    const key = cid ? `${dkey}/${cid}` : dkey;
    const value = block.pilot[key] !== undefined ? block.pilot[key] : block.pilot[dkey];
    if (value) return value === "auto" ? "auto" : "manual";
  }
  const spec = controlSpec(dkey, cid);
  return spec && spec.pilot === "auto" ? "auto" : "manual";
}

function isAuto() {
  return pilotOf(state.device, state.control) === "auto";
}

/** Strategy setpoints refused because this control is still in manual. */
function pilotConflicts() {
  const block = strategyBlock();
  if (!block || !Array.isArray(block.conflicts)) return [];
  const needle = state.control ? `${state.device}/${state.control}` : state.device;
  return block.conflicts.filter((c) => String(c).indexOf(needle) === 0);
}

async function setPilot(mode) {
  if (state.pilotBusy) return;
  state.pilotBusy = true;
  renderPilot();
  try {
    await postJson(`${EMS_CONTROL.api}?action=pilot`, {
      device: state.device,
      control: state.control,
      pilot: mode,
    });
    // Clear the timeline BEFORE the confirmation: switching pilot mode also
    // clears that control's manual override on the EMS, so any line still on
    // screen is stale — and resetTimeline() wipes the status line.
    resetTimeline();
    setStatus(
      mode === "auto"
        ? "Contrôle confié à la stratégie du site — les consignes manuelles sont relâchées."
        : "Contrôle repris en manuel — la consigne est relâchée, à vous de la fixer.",
      "ok",
    );
    await loadSetpoint();
    loadHistory(true);
  } catch (err) {
    setStatus(`Changement de pilotage refusé : ${err.message}`, "err");
  } finally {
    state.pilotBusy = false;
    renderPilot();
  }
}

/**
 * The pilot switch: two buttons, nothing else. Hidden entirely when the EMS
 * runs no strategy, so the page keeps its original shape.
 */
function renderPilot() {
  const box = el("tl-pilot");
  if (!box) return;
  if (!strategyAvailable() || !currentSpec()) {
    box.hidden = true;
    box.innerHTML = "";
    document.body.classList.remove("is-auto");
    return;
  }
  const mode = pilotOf(state.device, state.control);
  box.hidden = false;
  const btn = (value, label, title) =>
    `<button type="button" class="ems-pilot__btn" data-pilot="${value}"
       aria-pressed="${mode === value}" title="${esc(title)}"
       ${state.pilotBusy ? "disabled" : ""}>${esc(label)}</button>`;
  box.innerHTML =
    `<span class="ems-pilot__label">Pilotage</span>` +
    btn("manual", "Manuel", "Les consignes de cette page s'appliquent") +
    btn("auto", "Automatique", "Le script de stratégie du site pilote ce contrôle") +
    `<a class="ems-pilot__link" href="script.html" title="Éditer la stratégie du site">script ↗</a>`;
  for (const b of box.querySelectorAll("[data-pilot]")) {
    b.addEventListener("click", () => {
      if (b.dataset.pilot !== mode) setPilot(b.dataset.pilot);
    });
  }
  document.body.classList.toggle("is-auto", mode === "auto");
  const note = el("pilot-note");
  if (note) {
    const conflicts = pilotConflicts();
    if (mode === "auto") {
      note.hidden = false;
      note.className = "ems-note";
      note.innerHTML =
        "Ce contrôle est piloté par la <a href=\"script.html\">stratégie du site</a> : " +
        "les consignes manuelles ci-dessous sont inactives.";
    } else if (conflicts.length) {
      note.hidden = false;
      note.className = "ems-note ems-note--warn";
      note.innerHTML =
        "La stratégie a demandé « " + esc(conflicts[0].split("—").pop().trim()) +
        " » sur ce contrôle : ignorée, le pilotage est manuel.";
    } else {
      note.hidden = true;
      note.innerHTML = "";
    }
  }
}

function selectTab(t) {
  if (t.id === state.tab && t.members.includes(state.device)) return;
  state.tab = t.id;
  state.device = t.members[0] || "";
  state.control = defaultControl(state.device);
  resetTimeline();
  renderTabs();
  renderActions();
  renderPilot();
  renderScale();
  syncRows();
  renderRows(true);
  renderChips();
  renderChart();
  loadReadings();
  loadChart();
}

/** Setpoint-mirror entry of one control — handles both mirror shapes. */
function controlOverride(dkey, cid) {
  const sp = state.setpoint;
  if (!sp || !sp.available) return null;
  const dev = (sp.setpoints || {})[dkey];
  if (!dev) return null;
  if (dev[cid] && dev[cid].command) return dev[cid];
  if (dev.command && entryControl({ mode: dev.command, params: dev.params }, dkey) === cid) {
    return dev;  // pre-v2 mirror (entry directly under the dkey)
  }
  return null;
}

/**
 * Level-2 selector: one pill per (device, control) pair reachable from the
 * selected level-1 tab — the sub-devices inside a group ("Borne DC 1"…), or
 * the controls of one multi-control device (SMA Batterie / Limite PV), plus
 * that pair's value-less action buttons. Hidden when there is a single pair.
 * On `exclusive` devices (SMA) the non-selected control with an active
 * override is shown as released — its override is lifted by the EMS as soon
 * as another control is applied.
 */
function renderControlTabs() {
  const wrap = el("control-row");
  const box = el("control-tabs");
  const actionsBox = el("control-actions");
  if (!wrap || !box) return;
  const t = currentTab();
  if (!t.members.includes(state.device)) {
    // Stale selection (device list reloaded): fall back to the tab's first pair.
    state.device = t.members[0] || "";
    state.control = defaultControl(state.device);
  }
  const grouped = t.members.length > 1;
  box.innerHTML = "";
  if (actionsBox) actionsBox.innerHTML = "";
  let shown = 0;
  for (const dk of t.members) {
    for (const c of deviceControls(dk)) {
      shown++;
      const pending = state.schedule.filter(
        (cmd) => cmd.device === dk && entryControl(cmd, dk) === c.id
      ).length;
      const active = controlOverride(dk, c.id);
      const released = !!(deviceSpec(dk).exclusive && active &&
                          !(dk === state.device && c.id === state.control));
      const clabel = c.label || c.id || "Consigne";
      // Inside a group the DEVICE distinguishes the pills; on one multi-
      // control device the CONTROL does.
      const label = grouped
        ? shortLabel(dk) + (isMultiControl(dk) ? " · " + clabel : "")
        : clabel;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ems-tab ems-tab--sub" + (released ? " ems-tab--released" : "");
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(dk === state.device && c.id === state.control));
      btn.title = released
        ? "Contrôles exclusifs : ce réglage est relâché tant que l'autre contrôle est actif"
        : (grouped ? deviceLabel(dk) + (isMultiControl(dk) ? " · " + clabel : "") : clabel);
      btn.innerHTML =
        esc(label) +
        (active && !released ? ' <span class="ems-tab__dot" title="Override actif"></span>' : "") +
        (pending ? ` <span class="ems-tab__badge" title="${pending} consigne(s) planifiée(s)">${pending}</span>` : "") +
        (released ? ' <span class="ems-tab__rel">relâché</span>' : "");
      btn.addEventListener("click", () => selectPair(dk, c.id));
      box.appendChild(btn);
    }
  }
  wrap.hidden = shown <= 1;
  if (actionsBox) renderControlActions(actionsBox);
}

/** Value-less buttons of the SELECTED control — inline in the banner. */
function renderControlActions(box) {
  const cspec = currentSpec();
  for (const a of (cspec && cspec.actions) || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ems-action-btn ems-action-btn--sub";
    btn.textContent = a.label;
    btn.addEventListener("click", () => sendAction(a, { control: state.control }));
    box.appendChild(btn);
  }
}

function resetTimeline() {
  state.rows = [];
  state.nodes.clear();
  el("tl-rows").innerHTML = "";
  state.series = null;
  setStatus("");
}

function selectPair(dkey, cid) {
  if (dkey === state.device && cid === state.control) return;
  state.device = dkey;
  state.control = cid;
  resetTimeline();
  renderControlTabs();
  renderActions();
  renderPilot();
  renderScale();
  syncRows();
  renderRows(true);
  renderChips();
  renderChart();
  loadReadings();   // pills can switch the concrete device
  loadChart();
}

/* ---------------- standalone action buttons ---------------- */

/** POST one value-less action (control- or device-scoped). */
async function sendAction(a, extra) {
  const payload = Object.assign({ device: state.device, mode: a.mode }, extra || {});
  if (!payload.control) delete payload.control;
  try {
    const res = await postJson(`${EMS_CONTROL.api}?action=set`, payload);
    setStatus(`${a.label} — commande #${res.id} en file.`, "ok");
    loadHistory(true);
    setTimeout(loadSetpoint, 4000);
  } catch (err) {
    setStatus(`Erreur : ${err.message}`, "err");
  }
}

function renderActions() {
  // Device-level buttons only — control-scoped ones live in the level-2 banner.
  const spec = deviceSpec(state.device);
  const actions = (spec && spec.actions) || [];
  el("actions-card").hidden = !actions.length;
  const box = el("f-actions");
  box.innerHTML = "";
  for (const a of actions) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ems-action-btn";
    btn.textContent = a.label;
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        await sendAction(a);
      } finally {
        btn.disabled = false;
      }
    });
    box.appendChild(btn);
  }
}

/* ---------------- timeline: scale header ---------------- */

function renderScale() {
  const spec = currentSpec();
  const box = el("tl-scale");
  el("timeline").classList.toggle("no-soc", !(spec && spec.soc));
  if (!spec || !spec.power) { box.innerHTML = ""; return; }
  const p = spec.power;
  const bidir = isBidirectional(p);
  const socCell = '<span class="ems-scale__hint">SoC min</span>';
  const socCellMax = '<span class="ems-scale__hint">SoC max</span>';
  const bar = bidir
    ? `<div class="ems-scale__bar"><span>← décharge ${fmtInt(Math.abs(p.min))} ${esc(p.unit)}</span><span>0</span><span>charge ${fmtInt(p.max)} ${esc(p.unit)} →</span></div>`
    : p.choices ? `<div class="ems-scale__bar"></div>`
    : `<div class="ems-scale__bar"><span>${fmtWithUnit(p.min, p.unit, false)}</span><span>·</span><span>${fmtWithUnit(p.max, p.unit, false)}</span></div>`;
  box.innerHTML = `<span class="ems-scale__hint">Quand</span>` +
    (spec.soc ? socCell : "") + bar + (spec.soc ? socCellMax : "") +
    `<span class="ems-scale__hint">Consigne</span><span></span>`;
}

/* ---------------- timeline: model ---------------- */

function makeRow(over) {
  const spec = currentSpec();
  return Object.assign({
    key: "", kind: "sched", id: null, at: null,
    value: 0,
    expect: null,      // {value, target_soc, until} — consigne awaiting the mirror
    socMin: spec && spec.soc ? spec.soc.min : null,
    socMax: spec && spec.soc ? spec.soc.max : null,
    dirty: false, busy: false,
  }, over || {});
}

/** Signed value + SoC window of a queued command row. */
function rowFromCommand(c) {
  const spec = currentSpec();
  const p = spec.power;
  const params = c.params || {};
  let value = paramValue(params) || 0;
  if (c.mode === "none") value = neutralValue(p);
  else if (p.choices) value = p.choices.findIndex((x) => x.mode === c.mode);
  else if (p.discharge_mode && c.mode === p.discharge_mode) value = -value;
  const row = makeRow({ key: `cmd-${c.id}`, id: c.id, at: new Date(c.execute_at), value });
  if (spec.soc && params.target_soc !== undefined) {
    if (value < 0) row.socMin = Number(params.target_soc);
    else row.socMax = Number(params.target_soc);
  }
  return row;
}

/**
 * Merge the server's pending schedule into the timeline, keeping local edits.
 * Lines whose time has passed are dropped (the bridge has dispatched them) —
 * the remaining lines shift up on the next render.
 */
function syncRows() {
  const spec = currentSpec();
  if (!spec || !spec.power) { state.rows = []; return; }

  /* --- "Maintenant" line: follows the mirror / measurement until touched --- */
  let now = state.rows.find((r) => r.kind === "now");
  if (!now) {
    now = makeRow({ key: "now", kind: "now" });
    state.rows.push(now);
  }
  if (!now.dirty && !now.busy) {
    let applied = appliedSetpoint();
    const meas = measuredValue();
    // The mirror needs ~1–4 s to echo a fresh consigne. Until it does, keep
    // showing what we just sent instead of snapping back to the old value.
    const exp = now.expect;
    if (exp) {
      const settled = exp.value === null
        ? applied === null
        : (applied !== null && applied.value === exp.value);
      if (settled || Date.now() > exp.until) now.expect = null;
      else applied = exp.value === null ? null : { value: exp.value, target_soc: exp.target_soc };
    }
    now.value = clampStep(
      applied ? applied.value : (meas !== null ? meas : neutralValue(spec.power)),
      spec.power
    );
    if (spec.soc) {
      const t = applied && applied.target_soc !== null ? applied.target_soc : null;
      now.socMin = t !== null && now.value < 0 ? t : spec.soc.min;
      now.socMax = t !== null && now.value >= 0 ? t : spec.soc.max;
    }
  }

  /* --- scheduled lines (of the selected control) --- */
  const mine = new Map();
  for (const c of state.schedule) {
    // A consigne whose time has passed has been handed to the bridge: drop it
    // right away so the line disappears at its own time and the rest shift up.
    if (c.device === state.device && c.execute_at
        && entryControl(c, state.device) === state.control
        && new Date(c.execute_at).getTime() > Date.now()) {
      mine.set(c.id, c);
    }
  }
  const kept = [now];
  for (const row of state.rows) {
    if (row.kind === "now") continue;
    if (row.id !== null) {
      const c = mine.get(row.id);
      if (!c) {
        // The queued row left the queue (dispatched or cancelled). If the
        // operator had pending edits on it, keep them as a new unsaved line
        // instead of throwing the work away.
        if (row.dirty && row.at && row.at.getTime() > Date.now()) {
          row.id = null;
          row.key = `new-${++state.seq}`;
          kept.push(row);
        }
        continue;
      }
      mine.delete(row.id);
      if (!row.dirty && !row.busy) {
        const fresh = rowFromCommand(c);
        row.at = fresh.at;
        row.value = fresh.value;
        row.socMin = fresh.socMin;
        row.socMax = fresh.socMax;
      }
      kept.push(row);
    } else if (row.busy || row.at === null || row.at.getTime() > Date.now()) {
      kept.push(row);                          // local, not yet queued
    }
  }
  for (const c of mine.values()) kept.push(rowFromCommand(c));

  kept.sort((a, b) => rowTime(a) - rowTime(b));
  state.rows = kept;
}

function schedRows() {
  return state.rows.filter((r) => r.kind === "sched" && r.at);
}

/** Sort key of a timeline line — "Maintenant" always first, then by time. */
function rowTime(r) {
  if (r.kind === "now") return -Infinity;
  return r.at ? r.at.getTime() : Infinity;
}

function sortRows() {
  state.rows.sort((a, b) => rowTime(a) - rowTime(b));
}

function addRow() {
  const spec = currentSpec();
  if (!spec || !spec.power) return;
  const rows = schedRows();
  const last = rows.length ? rows[rows.length - 1] : null;
  const base = last ? Math.max(last.at.getTime(), Date.now()) : Date.now();
  const at = new Date(base + EMS_CONTROL.scheduleStepMin * 60000);
  at.setSeconds(0, 0);
  const prev = last || state.rows.find((r) => r.kind === "now");
  const row = makeRow({
    key: `new-${++state.seq}`,
    at,
    value: prev ? prev.value : neutralValue(spec.power),
    socMin: prev ? prev.socMin : (spec.soc ? spec.soc.min : null),
    socMax: prev ? prev.socMax : (spec.soc ? spec.soc.max : null),
    dirty: true,
  });
  state.rows.push(row);
  sortRows();
  renderRows(true);
  renderChart();
  const node = state.nodes.get(row.key);
  if (node) node.querySelector(".ems-when input").focus();
}

/* ---------------- timeline: rendering ---------------- */

function timelineBusy() {
  if (state.dragging) return true;
  const a = document.activeElement;
  return !!(a && a !== document.body && el("tl-rows").contains(a));
}

/** One button per state of a switch or a choice of modes, in place of the slider. */
function choiceButtons(row, choices) {
  const box = document.createElement("div");
  box.className = "ems-choice";
  choices.forEach((c, i) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "ems-pilot__btn";
    btn.textContent = c.label;
    btn.addEventListener("click", () => { row.value = i; row.dirty = true; updateRow(row); });
    box.appendChild(btn);
  });
  return box;
}

function rowNode(row) {
  const spec = currentSpec();
  const node = document.createElement("div");
  node.className = "ems-row";
  node.dataset.key = row.key;

  const when = document.createElement("div");
  when.className = "ems-when";
  if (row.kind === "now") {
    when.innerHTML = '<span class="ems-when__now">Maintenant</span><span class="ems-when__rel"></span>';
  } else {
    when.innerHTML = '<input type="time" step="300" aria-label="Heure d\'application" />' +
      '<span class="ems-when__rel"></span>';
    const input = when.querySelector("input");
    input.addEventListener("change", () => {
      if (!input.value) return;
      const prev = row.at;
      row.at = resolveTime(input.value, new Date());
      row.dirty = row.dirty || !prev || prev.getTime() !== row.at.getTime();
      sortRows();
      renderRows(true);
      renderChart();
    });
  }
  node.appendChild(when);

  const mkSoc = (side) => {
    const cell = document.createElement("div");
    cell.className = `ems-soc ems-soc--${side}`;
    if (!spec.soc) { node.appendChild(cell); return; }
    const input = document.createElement("input");
    input.type = "number";
    input.min = spec.soc.min;
    input.max = spec.soc.max;
    input.step = spec.soc.step || 5;
    input.setAttribute("aria-label", side === "min" ? "SoC plancher (décharge)" : "SoC plafond (charge)");
    input.title = side === "min"
      ? "Arrêter la décharge à ce SoC (plancher)"
      : "Arrêter la charge à ce SoC (plafond)";
    input.addEventListener("change", () => {
      const v = Math.max(spec.soc.min, Math.min(spec.soc.max, parseInt(input.value, 10) || 0));
      if (side === "min") row.socMin = v; else row.socMax = v;
      row.dirty = true;
      updateRow(row);
    });
    cell.appendChild(input);
    node.appendChild(cell);
  };
  mkSoc("min");

  const track = document.createElement("div");
  track.className = "ems-track";
  track.innerHTML = '<div class="ems-track__rail"></div><div class="ems-track__fill"></div>' +
    '<div class="ems-track__zero"></div><div class="ems-track__meas" title="Puissance mesurée"></div>';
  const range = document.createElement("input");
  range.type = "range";
  range.min = spec.power.min;
  range.max = spec.power.max;
  range.step = spec.power.step;
  range.setAttribute("aria-label", spec.kind === "temperature" ? "Consigne de température" : "Consigne de puissance");
  range.addEventListener("input", () => {
    row.value = clampStep(range.value, spec.power);
    row.dirty = true;
    updateRow(row);
  });
  range.addEventListener("pointerdown", () => { state.dragging = true; });
  track.appendChild(range);
  node.appendChild(spec.power.choices ? choiceButtons(row, spec.power.choices) : track);

  mkSoc("max");

  const value = document.createElement("div");
  value.className = "ems-value";
  if (!spec.power.choices) value.innerHTML = `<input type="text" class="ems-val" inputmode="${spec.kind === "temperature" ? "decimal" : "numeric"}" aria-label="Consigne (valeur exacte)" />` +
    `<span class="ems-value__unit">${esc(spec.power.unit)}</span>`;
  const val = value.querySelector(".ems-val");
  if (val) {
    val.addEventListener("focus", () => {
      val.value = String(spec.kind === "temperature" ? row.value : Math.round(row.value));
      val.select();
    });
    val.addEventListener("change", () => {
      const n = parseSigned(val.value);
      if (n !== null) { row.value = clampStep(n, spec.power); row.dirty = true; }
      updateRow(row);
    });
    val.addEventListener("blur", () => updateRow(row));
  }
  node.appendChild(value);

  const act = document.createElement("div");
  act.className = "ems-rowact";
  const apply = document.createElement("button");
  apply.type = "button";
  apply.className = "ems-icon ems-icon--apply";
  apply.innerHTML = "✓";
  apply.addEventListener("click", () => commitRow(row));
  act.appendChild(apply);
  const del = document.createElement("button");
  del.type = "button";
  del.className = "ems-icon ems-icon--del";
  del.innerHTML = row.kind === "now" ? "↺" : "✕";
  del.title = row.kind === "now"
    ? (spec.power.zero === "hold"
      ? "Restaurer : lever la limite (puissance nominale, la voiture décide)"
      : "Restaurer : lever l'override, l'EMS reprend la main")
    : "Supprimer cette consigne planifiée";
  del.addEventListener("click", () => (row.kind === "now" ? restoreNow(row) : removeRow(row)));
  act.appendChild(del);
  node.appendChild(act);

  return node;
}

function updateChoices(node, row) {
  const meas = row.kind === "now" ? measuredValue() : null;
  node.querySelectorAll(".ems-choice button").forEach((btn, i) => {
    btn.setAttribute("aria-pressed", String(i === row.value));
    btn.title = i === meas ? "État mesuré" : "";
  });
}

function updateSlider(node, row, p, frac, bidir) {
  const track = node.querySelector(".ems-track");
  const meas = row.kind === "now" ? measuredValue() : null;
  track.style.setProperty("--p", frac(row.value).toFixed(4));
  track.style.setProperty("--pz", frac(0).toFixed(4));
  track.style.setProperty("--pm", meas === null ? "-1" : frac(meas).toFixed(4));
  track.classList.toggle("ems-track--neg", row.value < 0);
  track.classList.toggle("ems-track--nomeas", meas === null);
  const range = track.querySelector("input");
  if (document.activeElement !== range) range.value = String(row.value);
  range.title = meas === null ? "" : `Mesuré : ${fmtWithUnit(meas, p.unit, bidir)}`;

  const val = node.querySelector(".ems-val");
  if (document.activeElement !== val) val.value = fmtValue(row.value, bidir, p.unit);
  val.className = "ems-val " + (row.value > 0 ? "ems-val--pos" : row.value < 0 ? "ems-val--neg" : "");
}

/** Refresh one row's visuals (no DOM structure change). */
function updateRow(row) {
  const node = state.nodes.get(row.key);
  const spec = currentSpec();
  if (!node || !spec || !spec.power) return;
  const p = spec.power;
  const span = (p.max - p.min) || 1;
  const frac = (v) => Math.max(0, Math.min(1, (v - p.min) / span));
  const bidir = isBidirectional(p);

  node.classList.toggle("ems-row--now", row.kind === "now");
  node.classList.toggle("ems-row--dirty", !!row.dirty);
  node.classList.toggle("ems-row--busy", !!row.busy);

  if (p.choices) updateChoices(node, row); else updateSlider(node, row, p, frac, bidir);

  if (spec.soc) {
    const cells = node.querySelectorAll(".ems-soc");
    const bounds = [row.socMin, row.socMax];
    const limits = [spec.soc.min, spec.soc.max];
    cells.forEach((cell, i) => {
      const input = cell.querySelector("input");
      if (!input) return;
      if (document.activeElement !== input) input.value = String(bounds[i]);
      cell.classList.toggle("ems-soc--set", bounds[i] !== limits[i]);
    });
  }

  const rel = node.querySelector(".ems-when__rel");
  if (row.kind === "now") {
    const applied = appliedSetpoint();
    rel.textContent = applied ? "override actif" : "aucun override";
  } else {
    const input = node.querySelector(".ems-when input");
    if (input && document.activeElement !== input && row.at) input.value = bxTime(row.at);
    rel.textContent = row.at ? relLabel(row.at) : "";
  }

  const apply = node.querySelector(".ems-icon--apply");
  apply.disabled = !row.dirty && row.kind !== "now";
  apply.classList.toggle("ems-icon--armed", !!row.dirty);
  apply.title = row.kind === "now"
    ? "Appliquer maintenant"
    : (row.id === null ? "Planifier cette consigne" : "Remplacer la consigne planifiée");
}

/** Reconcile the row list with the DOM. Never runs while the operator
    is dragging a slider or typing in a field (deferred instead). */
function renderRows(force) {
  if (!force && timelineBusy()) { state.renderPending = true; return; }
  state.renderPending = false;
  const host = el("tl-rows");
  const spec = currentSpec();
  if (!spec || !spec.power) {
    host.innerHTML = '<p class="ems-empty">Cet appareil n\'expose pas de consigne de puissance.</p>';
    state.nodes.clear();
    return;
  }
  const seen = new Set();
  for (const row of state.rows) {
    seen.add(row.key);
    if (!state.nodes.has(row.key)) state.nodes.set(row.key, rowNode(row));
  }
  for (const [key, node] of state.nodes) {
    if (!seen.has(key)) { node.remove(); state.nodes.delete(key); }
  }
  state.rows.forEach((row, i) => {
    const node = state.nodes.get(row.key);
    if (host.children[i] !== node) host.insertBefore(node, host.children[i] || null);
    updateRow(row);
  });
}

/**
 * Session health of the selected device, read from ordinary telemetry.
 *
 * Both conditions look identical from `ac_power` alone — the charger sits at
 * 0 W, or keeps charging, while the consigne says otherwise — so the operator
 * has no way to tell "my order is queued" from "my order can never apply".
 * Channels a device does not publish read as null, so anything other than the
 * Ambibox simply never warns. See docs/V2G_charging.md.
 *
 * @returns {string|null} HTML message, or null when the session is healthy.
 */
function sessionWarning() {
  const num = (ch) => {
    const r = latestReading(ch);
    return r && r.value !== null && r.value !== undefined ? Number(r.value) : null;
  };

  // Charger in Error: no setpoint of any kind can bring a session back up.
  if (num("replug_required") === 1) {
    return "<strong>Rebranchement requis</strong> — la borne est en erreur. " +
      "Débranchez puis rebranchez le câble du véhicule : aucune consigne ne " +
      "peut être appliquée d'ici là.";
  }

  // Session negotiated as *direct charge*: in ChargeLoop the EV publishes no
  // ISO 15118 limits, so the wallbox accepts target_power into its register
  // and ignores it — charge and discharge alike. (The same zeros are read
  // during Setup / CableChk and with no car: only a settled ChargeLoop is a
  // verdict.) A wake_up does not renegotiate it (tested 2026-11-26). The car
  // opens such a session when its own charging mode is not bidirectional:
  // set it in the car, then replug (docs/V2G_charging.md §8).
  if (
    num("ev_connected") === 1 && num("session_state") === 5 &&
    num("ev_max_charge_w") === 0 && num("ev_max_discharge_w") === 0 &&
    num("max_discharge_w") === 0
  ) {
    return "<strong>Session non bidirectionnelle</strong> — la voiture charge en " +
      "mode normal : la borne accepte les consignes mais les <em>ignore</em>. " +
      "Choisissez le mode de charge bidirectionnel dans la voiture, puis " +
      "débranchez-la et rebranchez-la.";
  }
  return null;
}

function renderSessionWarning() {
  const box = el("session-warn");
  if (!box) return;
  const msg = sessionWarning();
  box.innerHTML = msg ? "\u26a0 " + msg : "";
  box.hidden = !msg;
}

function renderChips() {
  const box = el("tl-chips");
  const spec = currentSpec();
  renderSessionWarning();   // before the early return, so it clears too
  if (!spec) { box.innerHTML = ""; return; }
  const chips = [];
  const m = measuredDisplay();
  if (m) {
    const bidir = isBidirectional(spec.power);
    const cls = bidir && m.value > 0 ? "ems-chip--pos" : m.value < 0 ? "ems-chip--neg" : "";
    const state = spec.kind === "switch" ? spec.choices[m.value ? 1 : 0].label : fmtWithUnit(m.value, m.unit, bidir);
    chips.push(`<span class="ems-chip ${cls}">mesuré <b>${esc(state)}</b></span>`);
  }
  if (spec.soc) {
    const r = latestReading(spec.soc.channel);
    if (r && r.value !== null && r.value !== undefined) {
      chips.push(`<span class="ems-chip">SoC <b>${fmtInt(r.value)} %</b></span>`);
    }
  }
  const ts = (m && m.ts) || (state.latest && state.latest.ts);
  const rel = ago(ts);
  if (rel) {
    const stale = Date.now() - new Date(ts).getTime() > 300000;
    chips.push(`<span class="ems-chip ${stale ? "ems-chip--stale" : ""}">télémétrie <b>${esc(rel)}</b></span>`);
  }
  box.innerHTML = chips.join("");
  const cl = isMultiControl(state.device) && controlLabel(state.device, state.control);
  el("tl-title").textContent =
    `Consignes — ${shortLabel(state.device)}${cl ? " · " + cl : ""}`;
}

function renderMeta() {
  const parts = [];
  if (state.setpoint && state.setpoint.ts) {
    parts.push(`Miroir override : ${esc(fmtUtc(state.setpoint.ts, { dateStyle: undefined, timeStyle: "medium" }))}`);
  }
  if (state.latest && state.latest.ts) {
    parts.push(`Télémétrie : ${esc(fmtUtc(state.latest.ts, { dateStyle: undefined, timeStyle: "medium" }))}`);
  }
  parts.push('<a href="/monitoring/">Monitoring →</a>');
  el("ems-meta").innerHTML = parts.map((p) => `<span>${p}</span>`).join("");
}

/* ---------------- timeline: actions ---------------- */

async function commitRow(row) {
  const spec = currentSpec();
  if (!spec || !spec.power) return;
  const p = spec.power;
  const v = clampStep(row.value, p);
  const reverse = isBidirectional(p) && v < 0;
  const payload = { device: state.device };
  if (state.control) payload.control = state.control;
  if (p.choices) {
    if (v < 0) { setStatus("Choisissez d'abord un état.", "err"); return; }
    payload.mode = p.choices[v].mode;
  } else if (isBidirectional(p) && v === 0 && p.zero !== "hold") {
    payload.mode = "none";
  } else {
    payload.mode = reverse ? p.discharge_mode : p.charge_mode;
    payload.value = reverse ? -v : v;
    const t = socTarget(spec, v, row.socMin, row.socMax);
    if (t !== null) payload.target_soc = t;
  }
  if (row.kind === "sched") {
    if (!row.at) { setStatus("Heure manquante.", "err"); return; }
    if (row.at.getTime() <= Date.now()) { setStatus("Cette heure est déjà passée.", "err"); return; }
    payload.execute_at = bxStamp(row.at);
  }

  row.busy = true;
  updateRow(row);
  let rekeyed = false;
  try {
    const previous = row.id;
    const res = await postJson(`${EMS_CONTROL.api}?action=set`, payload);
    let stale = null;
    if (previous !== null) {
      // Replacing an already queued consigne: insert first, then drop the old
      // row — the reverse order could lose the consigne if the insert failed.
      stale = await postJson(`${EMS_CONTROL.api}?action=cancel`, { id: previous })
        .then(() => null)
        .catch(() => previous);
    }
    row.dirty = false;
    if (row.kind === "sched") {
      row.id = res.id;
      row.key = `cmd-${res.id}`;
      rekeyed = true;
      setStatus(`Consigne #${res.id} planifiée pour ${bxTime(row.at)}.`
        + (stale ? ` ⚠ l'ancienne consigne #${stale} n'a pas pu être annulée (déjà partie).` : ""),
        stale ? "err" : "ok");
    } else {
      row.expect = {
        value: payload.mode === "none" ? null : v,
        target_soc: payload.target_soc !== undefined ? payload.target_soc : null,
        until: Date.now() + 20000,
      };
      setStatus(`Consigne #${res.id} en file — application dans ~1–4 s.`, "ok");
      setTimeout(loadSetpoint, 4000);
    }
  } catch (err) {
    setStatus(`Erreur : ${err.message}`, "err");
  } finally {
    row.busy = false;
    if (rekeyed) {                       // the DOM node is filed under the old key
      state.nodes.clear();
      el("tl-rows").innerHTML = "";
    }
    renderRows(true);
  }
  loadHistory(true);
  loadSchedule();
  renderChart();
}

async function restoreNow(row) {
  row.busy = true;
  updateRow(row);
  try {
    const payload = { device: state.device };
    if (state.control) payload.control = state.control;
    const res = await postJson(`${EMS_CONTROL.api}?action=clear`, payload);
    setStatus(`Restauration #${res.id} en file — l'EMS reprend la main.`, "ok");
    row.dirty = false;
    row.expect = { value: null, target_soc: null, until: Date.now() + 20000 };
    setTimeout(loadSetpoint, 4000);
  } catch (err) {
    setStatus(`Erreur : ${err.message}`, "err");
  } finally {
    row.busy = false;
    updateRow(row);
  }
  loadHistory(true);
}

async function removeRow(row) {
  if (row.id === null) {
    state.rows = state.rows.filter((r) => r !== row);
    renderRows(true);
    renderChart();
    return;
  }
  row.busy = true;
  updateRow(row);
  try {
    await postJson(`${EMS_CONTROL.api}?action=cancel`, { id: row.id });
    state.rows = state.rows.filter((r) => r !== row);
    setStatus(`Consigne #${row.id} annulée.`, "ok");
  } catch (err) {
    row.busy = false;
    setStatus(`Erreur annulation : ${err.message}`, "err");
  }
  renderRows(true);
  renderChart();
  loadHistory(true);
  loadSchedule();
}

/* ---------------- plot: measured power + planned setpoints ---------------- */

const nowLinePlugin = {
  id: "emsNowLine",
  afterDatasetsDraw(chart, args, opts) {
    const i = opts && opts.index;
    if (i === undefined || i === null || i < 0) return;
    const x = chart.scales.x.getPixelForValue(i);
    const { top, bottom } = chart.chartArea;
    const ctx = chart.ctx;
    ctx.save();
    ctx.setLineDash([4, 3]);
    ctx.strokeStyle = "#94a3b3";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, top);
    ctx.lineTo(x, bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = "#94a3b3";
    ctx.font = "10px " + (getComputedStyle(document.body).fontFamily || "sans-serif");
    ctx.textAlign = "left";
    ctx.fillText("maintenant", x + 3, top + 9);
    ctx.restore();
  },
};

function renderChart() {
  const spec = currentSpec();
  const canvas = el("tl-chart");
  if (!canvas || !window.Chart || !spec || !spec.power) return;
  if (state.chart) { state.chart.destroy(); state.chart = null; }

  const s = state.series;
  const p = spec.power;
  const powerUnit = p.unit === "W" ? "kW" : p.unit;
  const div = p.unit === "W" ? 1000 : 1;
  const measure = spec.measure;
  const measureIsPower = !!(measure && (measure.unit || p.unit) === p.unit);

  /* --- past axis (measured) --- */
  const now = Date.now();
  const past = [];
  const measured = [];
  const socSeries = [];
  if (s && s.labels) {
    s.labels.forEach((iso, i) => {
      const t = new Date(iso).getTime();
      if (isNaN(t) || t > now) return;
      past.push(t);
      const mv = measure && s.series[measure.channel] ? s.series[measure.channel][i] : null;
      const mUnit = (measure && measure.unit) || (s.units && measure && s.units[measure.channel]) || "";
      measured.push(mv === null || mv === undefined
        ? null
        : mv * (measure.scale || 1) / (mUnit === "W" ? 1000 : 1));
      const sv = spec.soc && s.series[spec.soc.channel] ? s.series[spec.soc.channel][i] : null;
      socSeries.push(sv === null || sv === undefined ? null : sv);
    });
  }

  /* --- future axis (planned consignes) --- */
  const rows = schedRows().slice().sort((a, b) => a.at - b.at);
  const lastAt = rows.length ? rows[rows.length - 1].at.getTime() : 0;
  const horizon = Math.min(now + 12 * 3600000, Math.max(now + 3600000, lastAt + 1800000));
  const bucket = Math.max(60000, (s && s.bucketSec ? s.bucketSec : 180) * 1000);
  const step = Math.max(bucket, Math.ceil((horizon - now) / 70 / 60000) * 60000);
  const future = [];
  for (let t = now; t <= horizon; t += step) future.push(t);
  if (future[future.length - 1] < horizon) future.push(horizon);

  const applied = appliedSetpoint();
  const setpointAt = (t) => {
    let v = applied ? applied.value : null;
    for (const r of rows) if (r.at.getTime() <= t) v = r.value;
    return v;
  };
  const plan = past.map(() => null).concat(future.map((t) => {
    const v = setpointAt(t);
    return v === null || (p.choices && v < 0) ? null : v / div;
  }));
  if (past.length && plan[past.length] !== null) plan[past.length - 1] = plan[past.length];

  const times = past.concat(future);
  const labels = times.map((t) => bxTime(new Date(t)));

  const datasets = [];
  if (measure) {
    datasets.push({
      label: p.choices ? "Mesuré" : `Mesuré (${measureIsPower ? powerUnit : "kW"})`,
      data: measured.concat(future.map(() => null)),
      borderColor: "#0b3c5d",
      backgroundColor: "rgba(11,60,93,.10)",
      borderWidth: 1.6,
      pointRadius: 0,
      fill: true,
      tension: .25,
      spanGaps: true,
      yAxisID: "y",
    });
  }
  datasets.push({
    label: p.choices ? "Consigne" : `Consigne (${p.unit === "W" ? "kW" : p.unit})`,
    data: plan,
    borderColor: "#2a9d8f",
    borderWidth: 2,
    borderDash: [6, 4],
    pointRadius: 0,
    stepped: "after",
    fill: false,
    spanGaps: false,
    yAxisID: p.unit === "%" ? "y2" : "y",
  });
  if (spec.soc && socSeries.some((v) => v !== null)) {
    datasets.push({
      label: "SoC (%)",
      data: socSeries.concat(future.map(() => null)),
      borderColor: "#e9a23b",
      borderWidth: 1.2,
      pointRadius: 0,
      fill: false,
      spanGaps: true,
      yAxisID: "y2",
    });
  }

  const scales = {
    x: { ticks: { maxTicksLimit: 9, autoSkip: true, font: { size: 10 } }, grid: { display: false } },
    y: {
      position: "left",
      title: { display: true, text: measureIsPower || !measure ? powerUnit : "kW" },
      grid: { color: "rgba(16,32,48,.06)" },
    },
  };
  if (datasets.some((d) => d.yAxisID === "y2")) {
    scales.y2 = {
      position: "right", min: 0, max: 100,
      title: { display: true, text: "%" },
      grid: { drawOnChartArea: false },
    };
  }

  state.chart = new Chart(canvas.getContext("2d"), {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 18, font: { size: 11 } } },
        emsNowLine: { index: past.length ? past.length - 1 : 0 },
        tooltip: {
          callbacks: {
            title: (items) => {
              const t = times[items[0].dataIndex];
              return fmtUtc(new Date(t).toISOString(), { dateStyle: "short", timeStyle: "short" });
            },
          },
        },
      },
      scales,
    },
    plugins: [nowLinePlugin],
  });
}

async function loadChart() {
  const spec = currentSpec();
  if (!spec) return;
  const chans = [];
  if (spec.measure) chans.push(spec.measure.channel);
  if (spec.soc) chans.push(spec.soc.channel);
  if (!chans.length) { state.series = null; renderChart(); return; }
  try {
    const body = await getJson(`${EMS_CONTROL.monitoringApi}?action=series&device=${encodeURIComponent(state.device)}`
      + `&channels=${encodeURIComponent(chans.join(","))}&hours=${EMS_CONTROL.chartHours}&maxpoints=150`);
    state.series = body.available ? body : null;
  } catch (err) {
    state.series = null;
  }
  renderChart();
}

/* ---------------- active override (mirror) ---------------- */

function renderSetpoint() {
  const body = state.setpoint;
  const box = el("active-override");
  if (!body || !body.available) {
    box.innerHTML = `<p class="placeholder">${esc((body && body.reason) || "indisponible")}</p>`;
    return;
  }
  // Flatten the mirror into one line per (dkey, control). v2 shape:
  // {dkey: {control_id: {command, params}}}; pre-v2: {dkey: {command, params}}.
  const lines = [];
  for (const [dkey, dev] of Object.entries(body.setpoints || {})) {
    if (dkey.charAt(0) === "_") continue;   // reserved keys (_strategy)
    const subs = (dev && dev.command)
      ? { "": dev }  // legacy flat entry
      : (dev || {});
    for (const [cid, ov] of Object.entries(subs)) {
      if (!ov || !ov.command || ov.command === "none") continue;
      const params = Object.assign({}, ov.params || {});
      if (ov.target_soc !== undefined && ov.target_soc !== "" && ov.target_soc !== null) {
        params.target_soc = ov.target_soc;
      }
      const expiry = ov.source === "script"
        ? "piloté par la stratégie du site"
        : (ov.expires_at ? `expire à ${esc(ov.expires_at)} (heure site)` : "sans expiration");
      const note = ov.note ? ` · ${esc(ov.note)}` : "";
      const cl = cid && isMultiControl(dkey) ? `${esc(controlLabel(dkey, cid))} — ` : "";
      lines.push(`<div class="ems-ov">
      <b>${esc(shortLabel(dkey))}</b> — ${cl}${esc(summarize(dkey, ov.mode || ov.command, params))}${note}
      <div class="ems-ov-meta">${expiry}</div>
    </div>`);
    }
  }
  if (!lines.length) {
    box.innerHTML = `<p class="placeholder">Aucun override actif — logique de base de l'EMS.</p>`;
    return;
  }
  box.innerHTML = lines.join("");
}

async function loadSetpoint() {
  try {
    state.setpoint = await getJson(`${EMS_CONTROL.api}?action=setpoint`);
  } catch (err) {
    state.setpoint = { available: false, reason: err.message };
  }
  renderSetpoint();
  renderControlTabs();
  renderPilot();
  renderMeta();
  syncRows();
  renderRows();
}

/* ---------------- schedule (server side of the timeline) ---------------- */

async function loadSchedule() {
  try {
    const body = await getJson(`${EMS_CONTROL.api}?action=schedule`);
    state.schedule = body.commands || [];
  } catch (err) {
    setStatus(`Erreur planning : ${err.message}`, "err");
    return;
  }
  renderTabs();
  syncRows();
  renderRows();
}

/* ---------------- command history ---------------- */

function badge(status) {
  const labels = {
    pending: "en file", sent: "envoyée", done: "appliquée",
    failed: "échec", cancelled: "annulée",
  };
  return `<span class="badge badge--${esc(status)}">${labels[status] || esc(status)}</span>`;
}

function renderHistory(body) {
  const tb = el("history-table").querySelector("tbody");
  const rows = body.commands || [];
  if (!rows.length) {
    tb.innerHTML = `<tr><td colspan="6" class="placeholder">Aucune commande.</td></tr>`;
    return;
  }
  tb.innerHTML = rows.map((r) => `<tr>
    <td>${r.id}</td>
    <td>${esc(fmtUtc(r.created_at, { dateStyle: undefined, timeStyle: "medium" }))}
      ${r.execute_at && (r.status === "pending" || r.status === "sent" || r.status === "cancelled")
        ? `<div class="ems-planned">⏱ ${esc(fmtUtc(r.execute_at, { dateStyle: "short", timeStyle: "short" }))}</div>` : ""}</td>
    <td>${esc(shortLabel(r.device))}</td>
    <td class="ems-wrap">${esc(summarize(r.device, r.mode, r.params))}</td>
    <td>${badge(r.status)}</td>
    <td class="ems-wrap">${esc(r.result || "—")}</td>
  </tr>`).join("");
}

async function loadHistory(reschedule) {
  if (state.historyBusy) return;
  state.historyBusy = true;
  let fast = false;
  try {
    const body = await getJson(`${EMS_CONTROL.api}?action=history`);
    renderHistory(body);
    fast = (body.commands || []).some((c) => c.status === "sent"
      || (c.status === "pending" && !c.execute_at));
  } catch (err) {
    el("history-table").querySelector("tbody").innerHTML =
      `<tr><td colspan="6" class="placeholder">Erreur : ${esc(err.message)}</td></tr>`;
  } finally {
    state.historyBusy = false;
  }
  if (reschedule !== false) {
    clearTimeout(state.historyTimer);
    state.historyTimer = setTimeout(
      () => loadHistory(true),
      fast ? EMS_CONTROL.historyFastMs : EMS_CONTROL.historySlowMs
    );
  }
}

/* ---------------- live readings ---------------- */

function renderReadings() {
  const tb = el("readings-table").querySelector("tbody");
  const body = state.latest;
  const data = body && body.available && body.data && body.data[state.device];
  if (!data) {
    tb.innerHTML = `<tr><td colspan="3" class="placeholder">Pas de mesures récentes.</td></tr>`;
    return;
  }
  const rows = Object.entries(data)
    .map(([channel, r]) => ({ channel, ...r }))
    .sort((a, b) => a.channel.localeCompare(b.channel));
  tb.innerHTML = rows.map((r) => `<tr>
    <td>${esc(r.channel)}</td>
    <td><b>${r.value === null || r.value === undefined ? "—" : esc(r.value)}</b> ${esc(r.unit || "")}</td>
    <td>${esc(fmtUtc(r.ts, { dateStyle: undefined, timeStyle: "medium" }))}</td>
  </tr>`).join("");
}

async function loadReadings() {
  try {
    state.latest = await getJson(`${EMS_CONTROL.monitoringApi}?action=latest&site=${EMS_CONTROL.site}`);
  } catch (err) {
    state.latest = { available: false, reason: err.message };
  }
  renderReadings();
  renderChips();
  renderMeta();
  syncRows();
  renderRows();
}

/* ---------------- clock tick: countdowns + prune of due lines ---------------- */

function tick() {
  const before = state.rows.map((r) => r.key).join("|");
  syncRows();
  if (state.rows.map((r) => r.key).join("|") !== before) {
    renderRows();
    renderChart();
  } else if (!timelineBusy()) {
    for (const row of state.rows) {
      const node = state.nodes.get(row.key);
      if (!node || row.kind === "now") continue;
      const rel = node.querySelector(".ems-when__rel");
      if (rel && row.at) rel.textContent = relLabel(row.at);
    }
  }
}

/* ---------------- wiring ---------------- */

document.addEventListener("DOMContentLoaded", async () => {
  el("tl-add").addEventListener("click", addRow);

  // Deferred re-render: never reshuffle rows under a dragging finger.
  document.addEventListener("pointerup", () => {
    state.dragging = false;
    if (state.renderPending) renderRows();
  });
  el("tl-rows").addEventListener("focusout", () => {
    setTimeout(() => { if (state.renderPending && !timelineBusy()) renderRows(); }, 0);
  });

  try {
    const cfg = await getJson(`${EMS_CONTROL.api}?action=devices`);
    state.devices = cfg.devices || {};
    for (const c of Object.values(state.devices).flatMap((d) => d.controls)) {
      if (c.choices) c.power = { choices: c.choices, min: -1, max: c.choices.length - 1, step: 1, unit: "" };
    }
    // Site chrome (title, warning banner, telemetry site) comes from the API —
    // the same codebase serves every /control<site>/.
    EMS_CONTROL.site = cfg.site;
    if (cfg.title) {
      document.title = cfg.title;
      const h1 = el("ems-page-title");
      if (h1) h1.textContent = cfg.title;
    }
    if (cfg.warning) {
      const warn = el("ems-warn");
      if (warn) {
        warn.innerHTML = "⚠ <strong>Conflit Eniris</strong> — " + esc(cfg.warning);
      }
    }
    // Site-strategy availability (pilot switch); null when it is off.
    state.strategy = cfg.strategy || null;
    state.device = Object.keys(state.devices)[0] || "";
    state.control = defaultControl(state.device);
    // Level-1 entry of the initial device (its group, or the device itself).
    const first = topLevelTabs()[0];
    state.tab = first ? first.id : null;
    if (first && !first.members.includes(state.device)) {
      state.device = first.members[0] || "";
      state.control = defaultControl(state.device);
    }
    // Deep link #<dkey> or #<dkey>/<control> (the overview page's diagram opens
    // the device it was clicked on). Initial selection only.
    const [hDev, hCtl] = decodeURIComponent(location.hash.replace(/^#/, "")).split("/");
    if (hDev && state.devices[hDev]) {
      const tab = topLevelTabs().find((t) => t.members.includes(hDev));
      if (tab) state.tab = tab.id;
      state.device = hDev;
      state.control = deviceControls(hDev).some((c) => c.id === hCtl) ? hCtl : defaultControl(hDev);
    }
  } catch (err) {
    setStatus(`Impossible de charger la configuration : ${err.message}`, "err");
    return;
  }

  renderTabs();
  renderActions();
  renderPilot();
  renderScale();
  syncRows();
  renderRows(true);

  await Promise.all([loadSetpoint(), loadReadings(), loadSchedule()]);
  loadHistory(true);
  loadChart();

  setInterval(loadSetpoint, EMS_CONTROL.setpointMs);
  setInterval(loadSchedule, EMS_CONTROL.scheduleMs);
  setInterval(loadReadings, EMS_CONTROL.readingsMs);
  setInterval(loadChart, EMS_CONTROL.chartMs);
  setInterval(tick, EMS_CONTROL.tickMs);
});
