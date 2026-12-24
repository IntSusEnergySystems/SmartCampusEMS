/* ============================================================
   SmartCampusEMS — EMS monitoring (config-driven)
   ------------------------------------------------------------
   Render model
   - The pages of every site come from GET ?action=layout, i.e. from the
     `monitoring:` part of web.<site>.yaml. Widget types, bindings and options:
     docs/web_config.md.
   - Hash routing: /monitoring/#<pageId>. Default hash is set via
     history.replaceState (no duplicate hashchange). renderPage() uses
     a sequence guard (_renderSeq) so concurrent/stale async renders
     cannot duplicate DOM; widget HTML is built once then assigned.
   - Latest values: GET ?action=latest&site=… ; auto-refresh 60 s.
     Optional `alerts[]` (active rows from ems_alerts) when page.showAlerts.
   - Timeseries labels and banner timestamps: API returns UTC (…Z); UI shows Europe/Brussels.
      Values are server-side bucket-averaged (capped near maxpoints);
      the frontend plots labels/series as returned (no downsampling).
   - Staleness: `latest` carries a per-channel `ts`. Values older than
      MONITORING.staleAfterMin (vs the payload's newest ts) are rendered muted
      with their timestamp ("HH:MM*") in table/pivot widgets, and as "—" plus
      "Dernière mesure …" in flow widgets, so a device that stopped publishing
      (crashed driver, dead collector, Eniris) never looks live.

   Plot look & feel
   - All plots (here, on the landing page and on /control/) share ONE visual
     template: assets/js/chart-theme.js (SC_CHART). Palette, line weight,
     gridlines, legend, tooltip and area fills are defined there, never in the
     draw*Widget() functions below.
   ============================================================ */

const MONITORING = {
  api: "/api/monitoring.php",
  refreshMs: 60000,
  /** Real-time mode (server switch `realtime`, docs/realtime.md): EMS pages
   *  refresh this often while visible. OCPP pages keep refreshMs — one
   *  ocpp_latest costs ~60 stevedb queries. */
  realtimeRefreshMs: 20000,
  /** DB timestamps are UTC; display in local site time (Belgium). */
  timeZone: "Europe/Brussels",
  locale: "fr-BE",
  defaultRange: "day",
  ranges: [
    { key: "day", label: "1 J" },
    { key: "week", label: "1 semaine" },
    { key: "month", label: "1 mois" },
    { key: "all", label: "Tout" },
  ],
  /** Readings older than this (minutes, vs the payload's newest ts) are shown
   *  muted with their timestamp instead of looking live. */
  staleAfterMin: 10,

  /** Filled at start-up from ?action=layout. */
  siteLabels: {},           // nav group headings
  pages: [],                // of every site, in menu order
};

/* ---------- helpers ---------- */

/** Parse API/MySQL timestamp (UTC, often naive) → Date. */
function parseUtcTs(ts) {
  if (ts === null || ts === undefined || ts === "") return null;
  const s = String(ts).trim();
  if (/[Zz]$/.test(s) || /[+-]\d{2}:\d{2}$/.test(s)) {
    return new Date(s);
  }
  return new Date(s.replace(" ", "T") + "Z");
}

function fmtLocalDateTime(dt, options) {
  if (!dt || isNaN(dt.getTime())) return "—";
  return dt.toLocaleString(MONITORING.locale, {
    timeZone: MONITORING.timeZone,
    ...options,
  });
}

function fmt(v, digits = 1) {
  if (v === null || v === undefined || isNaN(v)) return "—";
  return Number(v).toLocaleString("fr-BE", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

function isPowerUnit(unit) {
  return unit === "W" || unit === "kW";
}

/** Convert a stored reading to kW for display (DB values stay in W). */
function toKw(value, unit) {
  if (value === null || value === undefined || isNaN(value)) return null;
  return unit === "kW" ? value : value / 1000;
}

function fmtPower(w, unit) {
  if (w === null || w === undefined || isNaN(w)) return "—";
  return fmt(toKw(w, unit || "W"), 1) + " kW";
}

function fmtTableValue(val, unit) {
  if (val === null || val === undefined) return "—";
  // Connector state and the joined three-phase currents arrive as strings.
  // Both callers interpolate this return value straight into innerHTML, and
  // before the OCPP tab existed it could only ever be number-ish, so that was
  // safe by construction. It no longer is: `connector_state` is whatever SteVe
  // stored, i.e. a string a charge point put there. Escaped here rather than at
  // the two call sites so the invariant "fmtTableValue returns HTML-safe text"
  // holds for the next caller too.
  if (typeof val === "string" && isNaN(val)) return escapeHtml(val);
  if (isNaN(val)) return "—";
  if (isPowerUnit(unit)) return fmt(toKw(val, unit), 1);
  // Counts, durations, state codes and energies read as integers.
  if (unit === "%" || unit === "Wh" || unit === "kWh" || unit === "s" || unit === "code") {
    return fmt(val, 0);
  }
  return fmt(val, 2);
}

function fmtTableUnit(unit) {
  if (isPowerUnit(unit)) return "kW";
  return unit || "";
}

/** Human names for plot legends (table/pivot rows carry their own labels).
 *  Unknown channels fall back to the raw name with the underscores removed.
 *  Per-widget overrides: `labels: { channel: "…" }`. */
const CHANNEL_LABELS = {
  ac_power: "Puissance AC",
  dc_power: "Puissance DC (PV)",
  battery_power: "Batterie",
  battery_soc: "SoC batterie",
  battery_charge_w: "Charge batterie",
  battery_discharge_w: "Décharge batterie",
  daily_yield_wh: "Production du jour",
  wmod: "Mode WMod",
  ess_power: "Batterie (ESS)",
  ess_soc: "SoC batterie",
  dc_output_power: "Borne DC",
  target_power: "Consigne",
  vehicle_soc: "SoC véhicule",
  p: "Puissance active",
  pv: "PV",
  grid: "Réseau",
  battery: "Batterie",
  charger_dc: "Bornes DC",
  charger_ac: "Bornes AC",
  building_demand: "Demande bâtiment",
  dayahead_eur_mwh: "Prix day-ahead",
  house_demand_w: "Consommation simulée",
  dayahead_next_eur_mwh: "Prix créneau suivant",
  dayahead_day_min_eur_mwh: "Minimum du jour",
  dayahead_day_max_eur_mwh: "Maximum du jour",
  dayahead_age_s: "Ancienneté du relevé",
};

function channelName(ch, overrides) {
  return (overrides && overrides[ch]) || CHANNEL_LABELS[ch] || String(ch).replace(/_/g, " ");
}

/** Legend label WITH its unit — used for right-axis series, where the unit
 *  tells the reader which scale the curve belongs to. */
function seriesLabel(ch, unit, overrides) {
  const u = fmtTableUnit(unit);
  return channelName(ch, overrides) + (u ? " (" + u + ")" : "");
}

function seriesToKw(values, unit) {
  if (!isPowerUnit(unit)) return values;
  return values.map(v => toKw(v, unit));
}

function reading(data, device, channel) {
  return data?.[device]?.[channel]?.value ?? null;
}

function readingUnit(data, device, channel) {
  return data?.[device]?.[channel]?.unit ?? "";
}

/** The dashboards of every site of this host. */
async function loadLayout() {
  const r = await fetch(MONITORING.api + "?action=layout", { cache: "no-store" });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const d = await r.json();
  if (!d.available) throw new Error(d.reason);
  MONITORING.siteLabels = Object.fromEntries(d.sites.map(s => [s.site, s.label]));
  MONITORING.pages = d.sites.flatMap(s => s.pages);
}

/** Reference "now" for staleness = ts of the newest reading in the last
 *  `latest` payload (avoids trusting the browser clock). */
let _latestTs = null;

function isStale(data, device, channel) {
  const cell = data?.[device]?.[channel];
  if (!cell || cell.value === null || cell.value === undefined) return false;
  const ref = parseUtcTs(_latestTs);
  const dt = parseUtcTs(cell.ts);
  if (!ref || !dt) return false;
  return (ref - dt) / 60000 > (MONITORING.staleAfterMin ?? 10);
}

/** Wrap a formatted value: fresh → as-is; stale → muted + "HH:MM*". */
function markStale(html, data, device, channel) {
  if (!isStale(data, device, channel)) return html;
  const dt = parseUtcTs(data?.[device]?.[channel]?.ts);
  const when = dt ? fmtLocalDateTime(dt, { hour: "2-digit", minute: "2-digit" }) : "?";
  return html + ' <span class="stale" title="Dernière mesure : ' + when + '">&gt;' + when + "</span>";
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function renderAlertsBox(alerts) {
  if (!alerts || !alerts.length) {
    return '<div id="monitoring-alerts" class="monitoring-alerts" hidden></div>';
  }
  const items = alerts.map(a => {
    const sev = a.severity === "error" ? "error" : "warning";
    return `<div class="monitoring-alert monitoring-alert--${sev}" role="alert">
      <div class="monitoring-alert__msg">${escapeHtml(a.message || "")}</div>
    </div>`;
  }).join("");
  return `<div id="monitoring-alerts" class="monitoring-alerts">${items}</div>`;
}

function updateAlertsBox(page, latest) {
  if (!page.showAlerts) return;
  const host = document.getElementById("monitoring-alerts");
  if (!host) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = renderAlertsBox(latest.alerts || []);
  const next = tmp.firstElementChild;
  if (next) host.replaceWith(next);
}

function resolveBinding(data, binding) {
  if (!binding) return null;
  let v = null;
  if (binding.static !== undefined && binding.static !== null) {
    v = binding.static;
  } else if (binding.compute === "sum") {
    const terms = binding.terms || [];
    if (!terms.length) return null;
    let sum = 0, any = false;
    for (const t of terms) {
      const tv = resolveBinding(data, t);
      if (tv !== null && tv !== undefined && !isNaN(tv)) { sum += tv; any = true; }
    }
    v = any ? sum : null;
  } else if (binding.compute === "ac_plus_grid") {
    const ac = reading(data, binding.ac.device, binding.ac.channel);
    const grid = reading(data, binding.grid.device, binding.grid.channel);
    if (ac === null && grid === null) v = null;
    else v = (ac ?? 0) + (grid ?? 0);
  } else {
    v = reading(data, binding.device, binding.channel);
  }
  if (v !== null && v !== undefined && !isNaN(v) && binding.scale != null) {
    v *= binding.scale;
  }
  return v;
}

/** The {device, channel} readings a binding is computed from. */
function bindingLeaves(binding) {
  if (!binding || (binding.static !== undefined && binding.static !== null)) return [];
  if (binding.compute === "sum") return (binding.terms || []).flatMap(bindingLeaves);
  if (binding.compute === "ac_plus_grid") return [binding.ac, binding.grid];
  return [binding];
}

/** Oldest stale reading behind a binding (Date), or null when all are fresh.
 *  Same rule as the tables (isStale): judged on the reading's timestamp, not
 *  on its value — an idle charger keeps publishing a fresh 0 every cycle. */
function bindingStaleSince(data, binding) {
  let oldest = null;
  for (const leaf of bindingLeaves(binding)) {
    if (!isStale(data, leaf.device, leaf.channel)) continue;
    const dt = parseUtcTs(data?.[leaf.device]?.[leaf.channel]?.ts);
    if (dt && (!oldest || dt < oldest)) oldest = dt;
  }
  return oldest;
}

/** Flow value: null when any reading behind it is stale, so the node shows
 *  "—" and the arrows go neutral instead of drawing a frozen value as live
 *  (a charger total kept showing 3,7 kW for days after its source stopped). A sum
 *  with one stale term is dashed too — a partial total would be just as false. */
function freshBinding(data, binding) {
  return bindingStaleSince(data, binding) ? null : resolveBinding(data, binding);
}

/** "Dernière mesure …" line under a flow node whose value is stale. */
function flowStaleSub(data, binding) {
  const dt = bindingStaleSince(data, binding);
  if (!dt) return "";
  const when = fmtLocalDateTime(dt, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
  return `<div class="flow-node__sub flow-node__sub--stale">Dernière mesure : ${when}</div>`;
}

function gridExchangeLabel(grid, binding) {
  const unit = binding?.unit || "W";
  const gridImport = grid !== null && grid > 0;
  const gridExport = grid !== null && grid < 0;
  if (gridExport) {
    return (binding.exportLabel || "Export") + " " + fmtPower(Math.abs(grid), unit);
  }
  if (gridImport) {
    return (binding.importLabel || "Import") + " " + fmtPower(grid, unit);
  }
  return fmtPower(grid, unit);
}

function rangeLabel(key) {
  const r = MONITORING.ranges.find(x => x.key === key);
  return r ? r.label : key;
}

function formatSeriesLabel(ts, range) {
  const dt = parseUtcTs(ts);
  if (!dt) return "—";
  if (range === "day") {
    return fmtLocalDateTime(dt, { hour: "2-digit", minute: "2-digit" });
  }
  if (range === "week") {
    return fmtLocalDateTime(dt, { weekday: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  if (range === "month") {
    return fmtLocalDateTime(dt, { day: "numeric", month: "short" });
  }
  return fmtLocalDateTime(dt, { year: "numeric", month: "short", day: "numeric" });
}

/** Full local stamp for chart tooltips (axis labels stay short). */
function tooltipStamp(ts) {
  const dt = parseUtcTs(ts);
  if (!dt) return "";
  return fmtLocalDateTime(dt, {
    weekday: "short", day: "numeric", month: "short",
    hour: "2-digit", minute: "2-digit",
  });
}

/* ---------- state ---------- */

let _latestCache = {};
let _charts = [];
let _chartByHost = {};
let _timeseriesRange = {};
let _currentPageId = null;
let _available = false;
let _renderSeq = 0;

function showOffline(reason) {
  _available = false;
  const banner = document.getElementById("monitoring-banner");
  if (banner) {
    banner.innerHTML =
      '<span class="status-dot"></span> Données non encore disponibles' +
      (reason ? " — " + reason : "") +
      ". Le pipeline EMS (collecteur Pi → MQTT → base de données) alimentera cette page une fois en service.";
  }
}

function showLive(ts) {
  _available = true;
  const banner = document.getElementById("monitoring-banner");
  if (banner) {
    const when = ts ? fmtLocalDateTime(parseUtcTs(ts)) : "—";
    banner.innerHTML = '<span class="status-dot live"></span> En direct — dernière mise à jour ' + when;
  }
}

// Several pages can share the same `site` (e.g. all those of a site) while
// fetching from different backends via `source` (EMS "latest" vs OCPP
// "ocpp_latest", differently-shaped payloads) — key the cache on both so
// switching between such pages can't serve one page's cached blob to
// another and skip the fetch it actually needs.
function latestCacheKey(site, source) {
  return source ? site + ":" + source : site;
}

async function fetchLatest(site, source) {
  const action = source === "ocpp" ? "ocpp_latest" : "latest";
  const r = await fetch(MONITORING.api + "?action=" + action + "&site=" + encodeURIComponent(site), { cache: "no-store" });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const d = await r.json();
  if (!d || !d.available) return null;
  _latestCache[latestCacheKey(site, source)] = d;
  _latestTs = d.ts || _latestTs;
  if (d.realtime) startRealtime();
  return d;
}

async function fetchSeries(device, channels, range, maxpoints, source) {
  const q = new URLSearchParams({
    action: source === "ocpp" ? "ocpp_series" : "series",
    device,
    channels: channels.join(","),
    range: String(range || MONITORING.defaultRange),
    maxpoints: String(maxpoints || 500),
  });
  const r = await fetch(MONITORING.api + "?" + q, { cache: "no-store" });
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}

function destroyCharts() {
  _charts.forEach(c => { try { c.destroy(); } catch (e) { /* ignore */ } });
  _charts = [];
  _chartByHost = {};
}

function destroyChartForHost(hostId) {
  const chart = _chartByHost[hostId];
  if (chart) {
    try { chart.destroy(); } catch (e) { /* ignore */ }
    _charts = _charts.filter(c => c !== chart);
    delete _chartByHost[hostId];
  }
}

/* ---------- navigation ---------- */

function renderNav() {
  const nav = document.getElementById("monitoring-nav");
  if (!nav) return;

  // Nav grouped per site, in the order of the layout. No sub-levels:
  // monitoring stays flat.
  const sites = [];
  const bySite = {};
  MONITORING.pages.forEach(p => {
    if (!bySite[p.site]) { bySite[p.site] = []; sites.push(p.site); }
    bySite[p.site].push(p);
  });

  const links = sites.map(s => {
    const label = (MONITORING.siteLabels && MONITORING.siteLabels[s]) || s.toUpperCase();
    const items = bySite[s].map(p => {
      const cls = p.id === _currentPageId ? " monitoring__link active" : " monitoring__link";
      const disabled = p.enabled === false ? ' aria-disabled="true" class="' + cls.trim() + ' monitoring__link--todo"' : ' class="' + cls.trim() + '"';
      const badge = p.enabled === false ? ' <span class="muted">(bientôt)</span>' : "";
      return `<a href="#${p.id}"${disabled} data-page="${p.id}">${p.title}${badge}</a>`;
    }).join("");
    return `<h4>${escapeHtml(label)}</h4>${items}`;
  }).join("");

  nav.innerHTML = links;
  nav.querySelectorAll("a[data-page]").forEach(a => {
    a.addEventListener("click", e => {
      const page = MONITORING.pages.find(p => p.id === a.dataset.page);
      if (page && page.enabled === false) {
        e.preventDefault();
      }
    });
  });
}

function pageFromHash() {
  const id = (location.hash || "").replace(/^#/, "");
  const page = MONITORING.pages.find(p => p.id === id);
  if (page) return page;
  return MONITORING.pages.find(p => p.enabled !== false) || MONITORING.pages[0];
}

/* ---------- widgets: flow ---------- */

const FLOW_ICONS = {
  pv: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="4" y="18" width="56" height="32" rx="3" fill="#e9a23b" opacity=".25" stroke="#e9a23b" stroke-width="2"/><line x1="12" y1="26" x2="52" y2="26" stroke="#e9a23b" stroke-width="1.5"/><line x1="12" y1="34" x2="52" y2="34" stroke="#e9a23b" stroke-width="1.5"/><line x1="12" y1="42" x2="52" y2="42" stroke="#e9a23b" stroke-width="1.5"/><line x1="22" y1="18" x2="22" y2="50" stroke="#e9a23b" stroke-width="1.5"/><line x1="32" y1="18" x2="32" y2="50" stroke="#e9a23b" stroke-width="1.5"/><line x1="42" y1="18" x2="42" y2="50" stroke="#e9a23b" stroke-width="1.5"/></svg>',
  inverter: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="10" y="14" width="44" height="36" rx="4" fill="#0b3c5d" opacity=".12" stroke="#0b3c5d" stroke-width="2"/><path d="M22 32h8l4-8 4 16 4-8h8" fill="none" stroke="#2a9d8f" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  battery: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="14" y="20" width="40" height="28" rx="4" fill="#2a9d8f" opacity=".2" stroke="#2a9d8f" stroke-width="2"/><rect x="26" y="14" width="16" height="8" rx="2" fill="#2a9d8f" opacity=".5"/><rect x="18" y="28" width="10" height="12" rx="1" fill="#2a9d8f"/><rect x="30" y="24" width="10" height="16" rx="1" fill="#2a9d8f" opacity=".7"/></svg>',
  load: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><path d="M12 48V28l20-12 20 12v20H12z" fill="#0b3c5d" opacity=".1" stroke="#0b3c5d" stroke-width="2"/><rect x="26" y="34" width="12" height="14" fill="#0b3c5d" opacity=".25"/><rect x="22" y="28" width="6" height="6" fill="#0b3c5d" opacity=".2"/><rect x="36" y="28" width="6" height="6" fill="#0b3c5d" opacity=".2"/></svg>',
  grid: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><line x1="32" y1="8" x2="32" y2="56" stroke="#5b7c99" stroke-width="2"/><line x1="20" y1="20" x2="44" y2="20" stroke="#5b7c99" stroke-width="2"/><line x1="16" y1="32" x2="48" y2="32" stroke="#5b7c99" stroke-width="2"/><line x1="20" y1="44" x2="44" y2="44" stroke="#5b7c99" stroke-width="2"/><line x1="32" y1="56" x2="24" y2="48" stroke="#5b7c99" stroke-width="2"/><line x1="32" y1="56" x2="40" y2="48" stroke="#5b7c99" stroke-width="2"/></svg>',
  meter: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="14" y="18" width="36" height="28" rx="4" fill="#5b7c99" opacity=".12" stroke="#5b7c99" stroke-width="2"/><circle cx="32" cy="32" r="10" fill="none" stroke="#5b7c99" stroke-width="2"/><line x1="32" y1="32" x2="40" y2="26" stroke="#0b3c5d" stroke-width="2" stroke-linecap="round"/><line x1="18" y1="42" x2="24" y2="42" stroke="#5b7c99" stroke-width="1.5"/><line x1="40" y1="42" x2="46" y2="42" stroke="#5b7c99" stroke-width="1.5"/></svg>',
  chargerDc: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="16" y="22" width="32" height="28" rx="4" fill="#2a9d8f" opacity=".15" stroke="#2a9d8f" stroke-width="2"/><path d="M30 28l-4 10h4l-2 8 10-14h-5l3-4z" fill="#e9a23b" stroke="#e9a23b" stroke-width="1" stroke-linejoin="round"/><rect x="28" y="14" width="8" height="10" rx="2" fill="#2a9d8f" opacity=".4" stroke="#2a9d8f" stroke-width="1.5"/></svg>',
  chargerAc: '<svg width="56" height="56" viewBox="0 0 64 64" class="flow-svg__icon" aria-hidden="true"><rect x="18" y="20" width="28" height="32" rx="4" fill="#0b3c5d" opacity=".1" stroke="#0b3c5d" stroke-width="2"/><circle cx="32" cy="34" r="8" fill="none" stroke="#5b7c99" stroke-width="2"/><circle cx="32" cy="34" r="3" fill="#5b7c99" opacity=".5"/><path d="M32 42v8M28 50h8" stroke="#5b7c99" stroke-width="2" stroke-linecap="round"/><rect x="26" y="12" width="12" height="10" rx="2" fill="#0b3c5d" opacity=".25" stroke="#0b3c5d" stroke-width="1.5"/></svg>',
};

function flowArrow(label, reverse) {
  const dir = reverse ? "flow-arrow flow-arrow--rev" : "flow-arrow";
  return `<div class="${dir}"><span class="flow-arrow__line"></span><span class="flow-arrow__head"></span><span class="flow-arrow__label">${label}</span></div>`;
}

function flowVerticalArrow(label) {
  return `<div class="flow-arrow flow-arrow--vertical"><span class="flow-arrow__line"></span><span class="flow-arrow__head"></span><span class="flow-arrow__label">${label}</span></div>`;
}

function flowNode(iconKey, label, valueHtml, subHtml) {
  return `<div class="flow-node">${FLOW_ICONS[iconKey] || ""}<div class="flow-node__label">${label}</div><div class="flow-node__value">${valueHtml}</div>${subHtml || ""}</div>`;
}

function renderFlowWidget(widget, data) {
  const b = widget.bindings;
  const hasGen = widget.generation !== false;
  const pv = hasGen ? freshBinding(data, b.pv) : null;
  const inv = hasGen ? freshBinding(data, b.inverter) : null;
  const batt = hasGen ? freshBinding(data, b.battery) : null;
  const soc = hasGen && b.battery?.soc ? freshBinding(data, b.battery.soc) : null;
  const meter = freshBinding(data, b.meter);
  const grid = freshBinding(data, b.grid);
  const house = freshBinding(data, b.house);
  const chargerDc = freshBinding(data, b.chargerDc);
  const chargerAc = freshBinding(data, b.chargerAc);
  const sub = binding => flowStaleSub(data, binding);

  const pvUnit = b.pv?.unit || "W";
  const gridImport = grid !== null && grid > 0;
  const gridExport = grid !== null && grid < 0;
  const gridArrowLabel = gridImport ? (b.grid?.importLabel || "Import") : gridExport ? (b.grid?.exportLabel || "Export") : "AC";

  const battCharge = batt !== null && batt > 0;
  const battDischarge = batt !== null && batt < 0;
  const battLabel = battCharge ? "Charge" : battDischarge ? "Décharge" : "Repos";

  const socSub = soc !== null ? `<div class="flow-node__sub">${fmt(soc, 0)} % SoC</div>` : "";

  const genBlock = !hasGen ? "" : `
      <div class="flow-schematic__gen-block">
        <div class="flow-schematic__row flow-schematic__row--gen">
          ${flowNode("pv", b.pv?.label || "PV", fmtPower(pv, pvUnit), sub(b.pv))}
          ${flowArrow("DC", false)}
          <div class="flow-node flow-node--center">${FLOW_ICONS.inverter}<div class="flow-node__label">${b.inverter?.label || "Onduleur"}</div><div class="flow-node__value">${fmtPower(inv, b.inverter?.unit || "W")}</div>${sub(b.inverter)}</div>
          ${flowArrow(battLabel, battDischarge)}
          ${flowNode("battery", b.battery?.label || "Batterie", fmtPower(batt, b.battery?.unit || "W"), socSub + sub(b.battery))}
        </div>
        <div class="flow-schematic__ac-drop">${flowVerticalArrow("AC")}</div>
      </div>`;

  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    <div class="flow-schematic" role="img" aria-label="Schéma de flux énergétique">
      ${genBlock}
      <div class="flow-schematic__row flow-schematic__row--meter">
        ${flowNode("grid", b.grid?.label || "Réseau", gridExchangeLabel(grid, b.grid), sub(b.grid))}
        ${flowArrow(gridArrowLabel, gridExport)}
        ${flowNode("meter", b.meter?.label || "Compteur EEM", fmtPower(meter, b.meter?.unit || "W"), sub(b.meter))}
      </div>
      <div class="flow-schematic__row flow-schematic__row--loads">
        ${flowNode("load", b.house?.label || "Maison", fmtPower(house, b.house?.unit || "W"), sub(b.house))}
        ${flowNode("chargerDc", b.chargerDc?.label || "Borne DC (Sigen)", fmtPower(chargerDc, b.chargerDc?.unit || "W"), sub(b.chargerDc))}
        ${flowNode("chargerAc", b.chargerAc?.label || "Borne AC (Alfen)", fmtPower(chargerAc, b.chargerAc?.unit || "W"), sub(b.chargerAc))}
      </div>
    </div>
    ${widget.note ? `<p class="muted" style="margin-top:.75rem;font-size:.9rem">${widget.note}</p>` : ""}
  </div>`;
}

function flowSchematicInner(widget, data) {
  const tmp = document.createElement("div");
  tmp.innerHTML = renderFlowWidget(widget, data);
  const el = tmp.querySelector(".flow-schematic");
  return el ? el.outerHTML : "";
}

/* ---------- widgets: table ---------- */

/** Stable DOM id so refreshLatest() updates each table widget in place —
 *  a page may carry several of them (e.g. the two TGBT meters). */
function tableHostId(widget) {
  return "table-" + widget.device + "-" + widget.rows.map(r => r.channel).join("--");
}

function renderTableWidget(widget, data) {
  const rows = widget.rows.map(row => {
    const val = reading(data, widget.device, row.channel);
    const unit = readingUnit(data, widget.device, row.channel) || "";
    const display = fmtTableValue(val, unit);
    const stale = isStale(data, widget.device, row.channel);
    const shown = stale
      ? markStale(display, data, widget.device, row.channel)
      : display;
    return `<tr><td>${row.label}</td><td class="num${stale ? " stale" : ""}">${shown}</td><td>${fmtTableUnit(unit)}</td></tr>`;
  }).join("");

  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    <div class="table-wrap">
      <table class="data" id="${tableHostId(widget)}">
        <thead><tr><th>Mesure</th><th>Valeur</th><th>Unité</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  </div>`;
}

/* ---------- widgets: pivot (rows = measurements, columns = devices) ---------- */

/**
 * Real-time table comparing the same channels across several devices of the
 * same kind (e.g. five DC chargers). Rows are measurements (label carries
 * the unit in parentheses to save a column); columns are devices. Reads the
 * `latest` payload only — refreshed every 60 s by refreshLatest(). Offline
 * devices show "—" in every cell but keep their column, so commissioning new
 * units is just a config edit. Compact variant `.data--pivot` keeps the width
 * manageable (the `.table-wrap` scrolls horizontally on narrow screens).
 */
function pivotHostId(widget) {
  return "pivot-" + widget.devices.map(d => d.device).join("--");
}

function pivotUnit(data, widget, channel) {
  for (const d of widget.devices) {
    const u = readingUnit(data, d.device, channel);
    if (u) return u;
  }
  return "";
}

function renderPivotWidget(widget, data) {
  const devices = widget.devices;
  const head = "<tr><th>Mesure</th>" +
    devices.map(d => `<th>${d.label || d.device}</th>`).join("") + "</tr>";

  const body = widget.rows.map(row => {
    const unit = pivotUnit(data, widget, row.channel);
    const dispUnit = fmtTableUnit(unit) || unit;
    const unitTag = dispUnit ? ` <span class="muted">(${dispUnit})</span>` : "";
    const cells = devices.map(d => {
      const val = reading(data, d.device, row.channel);
      const u = readingUnit(data, d.device, row.channel) || unit;
      const display = fmtTableValue(val, u);
      const stale = isStale(data, d.device, row.channel);
      const shown = stale ? markStale(display, data, d.device, row.channel) : display;
      return `<td class="num${stale ? " stale" : ""}">${shown}</td>`;
    }).join("");
    return `<tr><td>${row.label}${unitTag}</td>${cells}</tr>`;
  }).join("");

  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    <div class="table-wrap">
      <table class="data data--pivot" id="${pivotHostId(widget)}">
        <thead>${head}</thead>
        <tbody>${body}</tbody>
      </table>
    </div>
  </div>`;
}

/* ---------- widgets: timeseries ---------- */

/* Every plot on this page is styled by the shared template in
   assets/js/chart-theme.js (SC_CHART) — the same look as the /control/
   consigne plot. Change the palette / line weight / gridlines there, not here.

   The theme is loaded by a <script> tag in monitoring/index.html, but this file
   does NOT depend on that tag being there: a browser holding a cached copy of
   the page HTML would otherwise break on the missing global. ensureChartTheme()
   injects it on demand, so page and script versions can never disagree. */
let _themeLoad = null;
function ensureChartTheme() {
  const ready = () => {
    const ok = typeof SC_CHART !== "undefined";
    if (ok) SC_CHART.initDefaults();   // idempotent
    return ok;
  };
  if (typeof SC_CHART !== "undefined") return Promise.resolve(ready());
  if (!_themeLoad) {
    _themeLoad = new Promise(resolve => {
      const el = document.createElement("script");
      el.src = "/assets/js/chart-theme.js";
      el.onload = () => resolve(ready());
      el.onerror = () => resolve(false);
      document.head.appendChild(el);
    });
  }
  return _themeLoad;
}

function timeseriesHostId(widget) {
  const allChannels = widget.channels.concat(widget.secondaryChannels || []);
  return "chart-" + widget.device + "-" + allChannels.join("-");
}

function renderRangeToolbar(hostId, activeRange) {
  const buttons = MONITORING.ranges.map(r => {
    const cls = r.key === activeRange ? "monitoring-range-btn active" : "monitoring-range-btn";
    return `<button type="button" class="${cls}" data-range="${r.key}" data-host="${hostId}">${r.label}</button>`;
  }).join("");
  return `<div class="monitoring-range-toolbar" data-host="${hostId}">${buttons}</div>`;
}

function renderTimeseriesPlaceholder(widget, range) {
  const hostId = timeseriesHostId(widget);
  const activeRange = range || widget.defaultRange || MONITORING.defaultRange;
  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    ${renderRangeToolbar(hostId, activeRange)}
    <div class="monitoring-chart-wrap placeholder" id="${hostId}">
      Chargement du graphique…
    </div>
  </div>`;
}

function wireRangeToolbar(widget) {
  const hostId = timeseriesHostId(widget);
  wireRangeToolbarFor(hostId, (range) => drawTimeseriesWidget(widget, range));
}

function wireRangeToolbarFor(hostId, onPick) {
  const toolbar = document.querySelector(`.monitoring-range-toolbar[data-host="${hostId}"]`);
  if (!toolbar || toolbar.dataset.wired === "1") return;
  toolbar.dataset.wired = "1";
  toolbar.querySelectorAll(".monitoring-range-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const range = btn.dataset.range;
      _timeseriesRange[hostId] = range;
      toolbar.querySelectorAll(".monitoring-range-btn").forEach(b => {
        b.classList.toggle("active", b.dataset.range === range);
      });
      onPick(range);
    });
  });
}

async function drawTimeseriesWidget(widget, range) {
  const hostId = timeseriesHostId(widget);
  const host = document.getElementById(hostId);
  if (!host || typeof Chart === "undefined") return;
  if (!await ensureChartTheme()) return;

  const activeRange = range || _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
  _timeseriesRange[hostId] = activeRange;

  const allChannels = widget.channels.concat(widget.secondaryChannels || []);
  const maxpoints = widget.maxpoints || 500;

  destroyChartForHost(hostId);

  const d = await fetchSeries(widget.device, allChannels, activeRange, maxpoints);
  if (!host.isConnected) return;

  if (!d || !d.available) {
    host.className = "monitoring-chart-wrap placeholder";
    host.textContent = "Données historiques non encore disponibles.";
    wireRangeToolbar(widget);
    return;
  }

  const plotRange = d.range || activeRange;
  host.className = "monitoring-chart-wrap";
  host.innerHTML = "<canvas></canvas>";
  const ctx = host.querySelector("canvas");

  const labels = d.labels.map(ts => formatSeriesLabel(ts, plotRange));
  const secondary = widget.secondaryChannels || [];
  const styles = widget.styles || {};
  // One area fill reads as depth; three read as mud — fill only when the plot
  // carries a single leading curve (same rule as the /control/ plot).
  const fillLead = widget.channels.length <= 2;

  const datasets = widget.channels.map((ch, i) => {
    const st = styles[ch] || {};
    return Object.assign({
      label: channelName(ch, widget.labels),
      data: seriesToKw(d.series[ch] || [], d.units[ch]),
    }, SC_CHART.line({
      color: st.color || SC_CHART.colors[i % SC_CHART.colors.length],
      axis: "y",
      unit: fmtTableUnit(d.units[ch]) || widget.yLabel || "",
      fill: st.fill === undefined ? (fillLead && i === 0) : st.fill,
      dashed: st.dashed,
      stepped: st.stepped,
    }));
  });

  secondary.forEach((ch, i) => {
    const st = styles[ch] || {};
    datasets.push(Object.assign({
      label: seriesLabel(ch, d.units[ch], widget.labels),
      scName: channelName(ch, widget.labels),
      data: d.series[ch] || [],
    }, SC_CHART.line({
      color: st.color || SC_CHART.colors[(widget.channels.length + i) % SC_CHART.colors.length],
      axis: "y2",
      unit: fmtTableUnit(d.units[ch]),
      dashed: st.dashed === undefined ? [4, 3] : st.dashed,
    })));
  });

  const chart = new Chart(ctx, {
    type: "line",
    data: { labels, datasets },
    // No chart title: the active range button already names the window.
    options: SC_CHART.options({
      yLabel: widget.yLabel || "kW",
      y2: secondary.length > 0,
      y2Label: widget.y2Label || "%",
      tooltip: { titleFor: (i) => tooltipStamp(d.labels[i]) },
    }),
    plugins: [SC_CHART.zeroLine],
  });
  _charts.push(chart);
  _chartByHost[hostId] = chart;

  wireRangeToolbar(widget);

  const noteId = hostId + "-note";
  const existingNote = document.getElementById(noteId);
  if (existingNote) existingNote.remove();

  if (widget.batteryCapacityKwh && secondary.includes("battery_soc")) {
    const note = document.createElement("p");
    note.id = noteId;
    note.className = "muted";
    note.style.marginTop = ".75rem";
    note.textContent = "Capacité batterie configurée : " + widget.batteryCapacityKwh +
      " kWh (énergie ≈ SoC × capacité).";
    host.parentElement.appendChild(note);
  }
}

/* ---------- widgets: multiseries (one channel across several devices) ---------- */

/**
 * Line chart of a single channel overlaid for several devices of the same kind
 * (e.g. the dc_output_power of five DC chargers). One fetch per device via the
 * existing /api/monitoring.php?device=&channels= endpoint; results are merged
 * onto a union time axis. Because the API bucket boundaries are absolute
 * (FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(ts)/bucketSec)*bucketSec)), devices with
 * the same range/maxpoints share identical bucket timestamps, so the merge is
 * exact. Offline devices (no series) contribute a legend entry but no points.
 *
 * Config:
 *   { type:"multiseries", channel:"dc_output_power",
 *     devices:[ {device,label,color?}, … ],
 *     defaultRange?, maxpoints?, yLabel? }
 * Lines only (pointRadius: 0) for a lean plot. Power channels render in kW.
 */
function multiseriesHostId(widget) {
  return "multi-" + widget.channel + "-" + widget.devices.map(d => d.device).join("--");
}

async function fetchMultiSeries(devices, channel, range, maxpoints, source) {
  const results = await Promise.all(
    devices.map(d => fetchSeries(d.device, [channel], range, maxpoints, source).catch(() => null))
  );
  const byTs = new Map(); // ts(label) -> { devIdx: value }
  let unit = null;
  results.forEach((res, i) => {
    if (!res || !res.available) return;
    if (!unit && res.units && res.units[channel]) unit = res.units[channel];
    const labels = res.labels || [];
    const vals = (res.series && res.series[channel]) || [];
    labels.forEach((ts, j) => {
      let row = byTs.get(ts);
      if (!row) { row = {}; byTs.set(ts, row); }
      row[i] = vals[j];
    });
  });
  const labels = Array.from(byTs.keys()).sort();
  const series = devices.map((_, i) =>
    labels.map(ts => {
      const v = byTs.get(ts)[i];
      return v === undefined ? null : v;
    })
  );
  return { available: labels.length > 0, labels, series, unit };
}

function renderMultiseriesPlaceholder(widget, range) {
  const hostId = multiseriesHostId(widget);
  const activeRange = range || widget.defaultRange || MONITORING.defaultRange;
  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    ${renderRangeToolbar(hostId, activeRange)}
    <div class="monitoring-chart-wrap placeholder" id="${hostId}">
      Chargement du graphique…
    </div>
  </div>`;
}

async function drawMultiseriesWidget(widget, range, source) {
  const hostId = multiseriesHostId(widget);
  const host = document.getElementById(hostId);
  if (!host || typeof Chart === "undefined") return;
  if (!await ensureChartTheme()) return;

  const activeRange = range || _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
  _timeseriesRange[hostId] = activeRange;
  const maxpoints = widget.maxpoints || 500;

  destroyChartForHost(hostId);

  const d = await fetchMultiSeries(widget.devices, widget.channel, activeRange, maxpoints, source);
  if (!host.isConnected) return;

  if (!d || !d.available) {
    host.className = "monitoring-chart-wrap placeholder";
    host.textContent = "Données historiques non encore disponibles.";
    wireRangeToolbarFor(hostId, r => drawMultiseriesWidget(widget, r, source));
    return;
  }

  host.className = "monitoring-chart-wrap";
  host.innerHTML = "<canvas></canvas>";
  const ctx = host.querySelector("canvas");

  const labels = d.labels.map(ts => formatSeriesLabel(ts, activeRange));
  const power = isPowerUnit(d.unit);

  const unit = power ? "kW" : fmtTableUnit(d.unit);
  const datasets = widget.devices.map((dev, i) => {
    const raw = d.series[i] || [];
    return Object.assign({
      label: dev.label || dev.device,
      data: power ? seriesToKw(raw, d.unit) : raw,
      // spanGaps false: an outage (nulls) STOPS the line instead of bridging
      // it with a misleading straight segment (SolarEdge 2026-08-24).
      spanGaps: false,
    }, SC_CHART.line({
      // Several comparable devices → lines only, no fills to confuse them.
      color: dev.color || SC_CHART.colors[i % SC_CHART.colors.length],
      unit,
    }));
  });

  const chart = new Chart(ctx, {
    type: "line",
    data: { labels, datasets },
    options: SC_CHART.options({
      yLabel: widget.yLabel || unit,
      tooltip: { titleFor: (i) => tooltipStamp(d.labels[i]), digits: power ? 1 : 2 },
    }),
    plugins: [SC_CHART.zeroLine],
  });
  chart.$scStamps = d.labels;     // raw UTC stamps — appendLatestPoint() extends them
  _charts.push(chart);
  _chartByHost[hostId] = chart;

  wireRangeToolbarFor(hostId, r => drawMultiseriesWidget(widget, r, source));
}

/* ---------- widgets: balance (weekly stacked-area energy plot) ---------- */

/**
 * Stacked-area energy-balance plot, built on the same Chart.js + fetchSeries
 * pipeline as the `timeseries` widget but with a fixed weekly range (no range
 * toolbar) and a dedicated layout:
 *
 *   ── generation stack (positive) ──
 *     grid import, PV, battery discharge
 *   ── consumption stack (negative) ──
 *     battery charge, AC/DC chargers, grid export
 *   ── overlay line (own stack, positive) ──
 *     building demand
 *
 * Sign conventions follow the DB (matches the SMA / Sigenstack channels):
 *   grid      +import / −export
 *   battery   +charge / −discharge
 *   pv, *_charger, building_demand   always ≥ 0
 *
 * Battery and grid are *split* client-side so each physical channel appears on
 * the correct side of the axis depending on its sign (battery discharging →
 * generation, charging → consumption; same for grid import/export).
 *
 * Config:
 *   { type:"balance", device, range:"week", yLabel:"kW",
 *     grid:     { channel, label, color },          // split: import(+gen) / export(−con)
 *     pv:       { channel, label, color },          // generation stack
 *     battery:  { channel, label, color },          // split: discharge(+gen) / charge(−con)
 *     consumption: [ { channel, label, color }… ],  // negated onto the consumption stack
 *     demand:   { channel, label, color } }         // black line overlay
 * Any of grid / pv / battery / consumption / demand may be omitted.
 */
function balanceHostId(widget) {
  return "balance-" + widget.device;
}

function renderBalancePlaceholder(widget) {
  const hostId = balanceHostId(widget);
  return `
  <div class="card monitoring-widget">
    <h3 class="mt-0">${widget.title}</h3>
    <div class="monitoring-chart-wrap monitoring-chart-wrap--tall placeholder" id="${hostId}">
      Chargement du graphique…
    </div>
  </div>`;
}

async function drawBalanceWidget(widget) {
  const hostId = balanceHostId(widget);
  const host = document.getElementById(hostId);
  if (!host || typeof Chart === "undefined") return;
  if (!await ensureChartTheme()) return;

  const range = widget.range || "week";
  const maxpoints = widget.maxpoints || 500;

  // Collect every channel we need in a single series fetch.
  const need = new Set();
  if (widget.grid) need.add(widget.grid.channel);
  if (widget.pv) need.add(widget.pv.channel);
  if (widget.battery) need.add(widget.battery.channel);
  (widget.consumption || []).forEach(s => need.add(s.channel));
  if (widget.demand) need.add(widget.demand.channel);
  const channels = Array.from(need);

  destroyChartForHost(hostId);

  const d = await fetchSeries(widget.device, channels, range, maxpoints);
  if (!host.isConnected) return;

  if (!d || !d.available) {
    host.className = "monitoring-chart-wrap placeholder";
    host.textContent = "Données historiques non encore disponibles.";
    return;
  }

  const plotRange = d.range || range;
  host.className = "monitoring-chart-wrap monitoring-chart-wrap--tall";
  host.innerHTML = "<canvas></canvas>";
  const ctx = host.querySelector("canvas");

  const labels = d.labels.map(ts => formatSeriesLabel(ts, plotRange));
  const n = labels.length;

  // kW series for one channel; missing/empty buckets count as 0 so the stacks
  // line up across channels with different coverage (e.g. PV still empty).
  function kw(channel) {
    const raw = d.series[channel] || [];
    const unit = d.units[channel];
    const out = new Array(n);
    for (let i = 0; i < n; i++) {
      const v = raw[i];
      out[i] = (v === null || v === undefined) ? 0 : toKw(v, unit);
    }
    return out;
  }

  /* Stacked areas: solid-ish fill (so the stack reads as a block) with a
     hairline border in the full-strength colour to keep the bands crisp. */
  const area = (color) => ({
    backgroundColor: SC_CHART.alpha(color, 0.85),
    borderColor: color,
    borderWidth: 1,
    pointRadius: 0,
    pointHoverRadius: 3,
    cubicInterpolationMode: "monotone",   // no overshoot across the 0 axis
    fill: true,
    yAxisID: "y",
    scUnit: widget.yLabel || "kW",
  });
  const datasets = [];
  // Draw order: Chart.js renders datasets in ascending `order` (lowest = behind).
  // Areas share incremental orders so they stack predictably; the demand line
  // gets the highest order so it is always painted LAST → on the foreground,
  // never buried under the stacked-area fills.
  let order = 0;

  // Grid: +import → generation stack; −export → consumption stack.
  if (widget.grid) {
    const g = kw(widget.grid.channel);
    const c = widget.grid.color || "#cccccc";
    datasets.push({ label: (widget.grid.label || "Réseau") + " (import)",
      data: g.map(v => Math.max(0, v)), stack: "gen", order: ++order, ...area(c) });
    datasets.push({ label: (widget.grid.label || "Réseau") + " (export)",
      data: g.map(v => Math.min(0, v)), stack: "con", order: ++order,
      ...area(c), backgroundColor: SC_CHART.alpha(c, 0.55) });
  }

  // PV: always positive, generation stack.
  if (widget.pv) {
    const c = widget.pv.color || "#f4c430";
    datasets.push({ label: widget.pv.label || "PV",
      data: kw(widget.pv.channel), stack: "gen", order: ++order, ...area(c) });
  }

  // Battery: +charge → consumption; −discharge → generation.
  if (widget.battery) {
    const b = kw(widget.battery.channel);
    const c = widget.battery.color || "#2a9d8f";
    const lbl = widget.battery.label || "Batterie";
    datasets.push({ label: lbl + " (décharge)",
      data: b.map(v => Math.max(0, -v)), stack: "gen", order: ++order, ...area(c) });
    datasets.push({ label: lbl + " (charge)",
      data: b.map(v => Math.min(0, -v)), stack: "con", order: ++order,
      ...area(c), backgroundColor: SC_CHART.alpha(c, 0.55) });
  }

  // Consumption series: raw ≥ 0 values negated onto the consumption stack.
  (widget.consumption || []).forEach(s => {
    const c = s.color || "#5b7c99";
    datasets.push({ label: s.label || s.channel,
      data: kw(s.channel).map(v => -Math.max(0, v)), stack: "con", order: ++order,
      ...area(c) });
  });

  // Demand: black line, its own stack so it doesn't accumulate with the areas,
  // and the highest `order` so it is drawn last — on top of every area fill.
  if (widget.demand) {
    const c = widget.demand.color || "#111111";
    datasets.push(Object.assign({
      label: widget.demand.label || "Demande",
      data: kw(widget.demand.channel), stack: "demand", order: 999,
    }, SC_CHART.line({ color: c, strong: true, unit: widget.yLabel || "kW" })));
  }

  const chart = new Chart(ctx, {
    type: "line",
    data: { labels, datasets },
    // No range toolbar on this widget, so the window is named as a subtitle.
    options: SC_CHART.options({
      subtitle: rangeLabel(plotRange),
      yLabel: widget.yLabel || "kW",
      legend: { swatch: "box" },        // colour chips read better on a stack
      stackedY: true,
      xTicks: 7,
      tooltip: { abs: true, titleFor: (i) => tooltipStamp(d.labels[i]) },
    }),
    plugins: [SC_CHART.zeroLine],
  });
  _charts.push(chart);
  _chartByHost[hostId] = chart;
}

/* ---------- widgets: battery_stats (operation over N days) ---------- */

/**
 * A stationary battery's operation over the last N complete days, from
 * /api/monitoring.php?action=stats (daily rows computed by the 14:30 cron,
 * includes/ems_stats.php — docs/ems_battery_stats.md):
 *   six figures (net result split into arbitrage margin and the battery's own
 *   consumption, prices paid / avoided, round-trip efficiency, own
 *   consumption, use), the average 15-min daily profile (charge, discharge,
 *   buy price) and the result per day.
 *   { type:"battery_stats", device, days, title, note }   note: how energy is priced here
 */
function batteryStatsHostId(widget) {
  return "bstats-" + widget.device;
}

function renderBatteryStatsPlaceholder(widget) {
  const id = batteryStatsHostId(widget);
  return `
  <div class="card monitoring-widget bstats" id="${id}">
    <h3 class="mt-0">${escapeHtml(widget.title)}</h3>
    <p class="bstats__window" id="${id}-win">Chargement…</p>
    <div class="bstats__grid" id="${id}-kpi"></div>
    <div class="bstats__plots">
      <div>
        <h4 class="bstats__h">Profil journalier moyen</h4>
        <div class="monitoring-chart-wrap" id="${id}-profile"></div>
      </div>
      <div>
        <h4 class="bstats__h">Résultat par jour</h4>
        <div class="monitoring-chart-wrap" id="${id}-daily"></div>
      </div>
    </div>
    <p class="bstats__note">${escapeHtml(widget.note || "")}
      Consommation propre = ce que la batterie consomme au repos (auxiliaires, chauffage) — elle
      existe que la stratégie tourne ou non. Variation du stock valorisée au prix d'achat moyen.
      Calcul quotidien.</p>
  </div>`;
}

async function drawBatteryStatsWidget(widget) {
  const id = batteryStatsHostId(widget);
  const box = document.getElementById(id);
  if (!box) return;
  let d = null;
  try {
    const q = new URLSearchParams({ action: "stats", device: widget.device, days: String(widget.days || 30) });
    const r = await fetch(MONITORING.api + "?" + q, { cache: "no-store" });
    d = r.ok ? await r.json() : null;
  } catch (e) { d = null; }
  if (!document.getElementById(id)) return;
  const win = document.getElementById(id + "-win");
  if (!d || !d.available) {
    win.textContent = "Statistiques non encore calculées.";
    return;
  }
  const nf = (v, dec = 0) => (v === null || v === undefined || !isFinite(v)) ? "—"
    : Number(v).toLocaleString("fr-BE", { minimumFractionDigits: dec, maximumFractionDigits: dec });
  const eur = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + nf(Math.abs(v), 0) + " €";
  const day = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("fr-BE", { day: "numeric", month: "short" });
  win.textContent = `Du ${day(d.from)} au ${day(d.to)} — ${d.days} jour${d.days > 1 ? "s" : ""} complet${d.days > 1 ? "s" : ""}` +
    (d.coverage < 0.98 ? ` (données présentes ${nf(d.coverage * 100)} % du temps)` : "");

  const kpi = (label, value, sub, cls) =>
    `<div class="bstats__kpi${cls ? " " + cls : ""}"><span class="bstats__label">${label}</span>` +
    `<span class="bstats__value">${value}</span><span class="bstats__sub">${sub}</span></div>`;
  document.getElementById(id + "-kpi").innerHTML = [
    kpi("Résultat net", eur(d.benefit_eur),
      `arbitrage ${eur(d.arbitrage_eur)} · consommation propre ${eur(-(d.own_cost_eur || 0))}`,
      d.benefit_eur < 0 ? "is-neg" : "is-pos"),
    kpi("Prix moyen à la charge", `${nf(d.price_in_ct, 1)} <small>c€/kWh</small>`,
      `${nf(d.e_in_kwh)} kWh achetés`),
    kpi("Prix moyen à la décharge", `${nf(d.price_out_ct, 1)} <small>c€/kWh</small>`,
      `${nf(d.e_out_kwh)} kWh restitués · écart ${d.spread_ct >= 0 ? "+" : "−"}${nf(Math.abs(d.spread_ct), 1)} c€`),
    kpi("Rendement aller-retour", `${nf(d.rte * 100)} <small>%</small>`,
      `${nf(d.rte_conversion * 100)} % hors consommation propre`),
    kpi("Consommation propre", `${nf(d.own_w / 1000, 2)} <small>kW</small>`,
      `${nf(d.own_kwh)} kWh sur la période`),
    kpi("Utilisation", `${nf(d.cycles, 1)} <small>cycles</small>`,
      `au repos ${nf(d.idle_share * 100)} % du temps`),
  ].join("");

  if (!await ensureChartTheme()) return;
  SC_CHART.initDefaults();

  // average daily profile: charge up, discharge down, buy price on the right
  const hostP = document.getElementById(id + "-profile");
  destroyChartForHost(hostP.id);
  hostP.innerHTML = "<canvas></canvas>";
  const slots = (d.profile.price_ct || []).map((_, i) =>
    `${String(Math.floor(i / 4)).padStart(2, "0")}:${String((i % 4) * 15).padStart(2, "0")}`);
  const bar = (color) => ({ backgroundColor: SC_CHART.alpha(color, 0.75), borderWidth: 0,
    barPercentage: 1, categoryPercentage: 0.9, yAxisID: "y", stack: "p", scUnit: "kW" });
  const optsP = SC_CHART.options({
    yLabel: "kW", y2: true, y2Label: "c€/kWh", stackedY: true, xTicks: 12,
    legend: { swatch: "box" }, tooltip: { digits: 1 },
  });
  optsP.scales.x.stacked = true;
  optsP.scales.y2.min = undefined;
  optsP.scales.y2.max = undefined;
  optsP.scales.y2.grace = "5%";
  const chartP = new Chart(hostP.querySelector("canvas"), {
    data: {
      labels: slots,
      datasets: [
        Object.assign({ type: "bar", label: "Charge moyenne", data: d.profile.charge_kw }, bar("#2a9d8f")),
        Object.assign({ type: "bar", label: "Décharge moyenne",
          data: (d.profile.discharge_kw || []).map((v) => (v === null ? null : -v)) }, bar("#c0563b")),
        Object.assign({ type: "line", label: "Prix d'achat moyen", data: d.profile.price_ct, order: -1 },
          SC_CHART.line({ color: "#0b3c5d", axis: "y2", stepped: true, unit: "c€/kWh" })),
      ],
    },
    options: optsP,
    plugins: [SC_CHART.zeroLine],
  });
  _charts.push(chartP);
  _chartByHost[hostP.id] = chartP;

  // result per day
  const hostD = document.getElementById(id + "-daily");
  destroyChartForHost(hostD.id);
  hostD.innerHTML = "<canvas></canvas>";
  const vals = d.daily.map((x) => x.benefit_eur);
  const optsD = SC_CHART.options({
    yLabel: "€", legend: { display: false }, xTicks: 10,
    tooltip: { digits: 2, titleFor: (i) => {
      const x = d.daily[i];
      return `${day(x.day)} — ${nf(x.e_in_kwh)} kWh achetés, ${nf(x.e_out_kwh)} kWh restitués`;
    } },
  });
  const chartD = new Chart(hostD.querySelector("canvas"), {
    type: "bar",
    data: {
      labels: d.daily.map((x) => day(x.day)),
      datasets: [{ label: "Résultat du jour", data: vals, scUnit: "€", borderWidth: 0,
        backgroundColor: vals.map((v) => (v >= 0 ? "rgba(42,157,143,.8)" : "rgba(192,86,59,.8)")) }],
    },
    options: optsD,
    plugins: [SC_CHART.zeroLine],
  });
  _charts.push(chartD);
  _chartByHost[hostD.id] = chartD;
}

/* ---------- page render ---------- */

async function renderPage(page) {
  const seq = ++_renderSeq;
  _currentPageId = page.id;
  renderNav();

  const body = document.getElementById("monitoring-body");
  if (!body) return;

  destroyCharts();

  if (page.enabled === false) {
    body.innerHTML = `
      <div class="card">
        <h2 class="mt-0">${page.title}</h2>
        <p class="note note--warn">Page en préparation — ${page.todo || "non disponible"}.</p>
      </div>`;
    return;
  }

  let html = '<h2 class="mt-0">' + page.title + "</h2>";
  if (page.note) {
    html += '<p class="monitoring-page-note">' + page.note + "</p>";
  }

  let latest = _latestCache[latestCacheKey(page.site, page.source)];
  if (!latest) {
    try {
      latest = await fetchLatest(page.site, page.source);
    } catch (e) {
      latest = null;
    }
  }
  if (seq !== _renderSeq) return;

  if (!latest) {
    html += '<div class="placeholder">Données non encore disponibles pour le site « ' +
      page.site + ' ».<small>Le collecteur EMS alimentera cette page une fois en service.</small></div>';
    if (page.showAlerts) html += renderAlertsBox([]);
    body.innerHTML = html;
    showOffline();
    return;
  }

  showLive(latest.ts);
  const data = latest.data;

  for (const widget of page.widgets) {
    if (widget.type === "flow") {
      html += renderFlowWidget(widget, data);
    } else if (widget.type === "table") {
      html += renderTableWidget(widget, data);
    } else if (widget.type === "pivot") {
      html += renderPivotWidget(widget, data);
    } else if (widget.type === "timeseries") {
      const hostId = timeseriesHostId(widget);
      const range = _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
      html += renderTimeseriesPlaceholder(widget, range);
    } else if (widget.type === "multiseries") {
      const hostId = multiseriesHostId(widget);
      const range = _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
      html += renderMultiseriesPlaceholder(widget, range);
    } else if (widget.type === "balance") {
      html += renderBalancePlaceholder(widget);
    } else if (widget.type === "battery_stats") {
      html += renderBatteryStatsPlaceholder(widget);
    }
  }

  if (page.showAlerts) {
    html += renderAlertsBox(latest.alerts || []);
  }

  body.innerHTML = html;

  for (const widget of page.widgets) {
    if (widget.type === "timeseries") {
      const hostId = timeseriesHostId(widget);
      const range = _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
      await drawTimeseriesWidget(widget, range);
      if (seq !== _renderSeq) return;
    } else if (widget.type === "multiseries") {
      const hostId = multiseriesHostId(widget);
      const range = _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
      await drawMultiseriesWidget(widget, range, page.source);
      if (seq !== _renderSeq) return;
    } else if (widget.type === "balance") {
      await drawBalanceWidget(widget);
      if (seq !== _renderSeq) return;
    } else if (widget.type === "battery_stats") {
      await drawBatteryStatsWidget(widget);
      if (seq !== _renderSeq) return;
    }
  }
}

async function refreshLatest() {
  const page = MONITORING.pages.find(p => p.id === _currentPageId) || pageFromHash();
  if (!page || page.enabled === false || !page.widgets?.length) return;

  try {
    const latest = await fetchLatest(page.site, page.source);
    if (!latest) {
      if (_available) showOffline();
      return;
    }
    showLive(latest.ts);
    updateAlertsBox(page, latest);

    for (const widget of page.widgets) {
      if (widget.type === "flow") {
        const el = document.querySelector(".flow-schematic");
        if (el) el.outerHTML = flowSchematicInner(widget, latest.data);
      } else if (widget.type === "table") {
        const host = document.getElementById(tableHostId(widget));
        if (host) {
          const tmp = document.createElement("div");
          tmp.innerHTML = renderTableWidget(widget, latest.data);
          const newBody = tmp.querySelector("tbody");
          if (newBody) host.querySelector("tbody").innerHTML = newBody.innerHTML;
        }
      } else if (widget.type === "pivot") {
        const host = document.getElementById(pivotHostId(widget));
        if (host) {
          const tmp = document.createElement("div");
          tmp.innerHTML = renderPivotWidget(widget, latest.data);
          const newBody = tmp.querySelector("tbody");
          if (newBody) host.querySelector("tbody").innerHTML = newBody.innerHTML;
        }
      } else if (widget.type === "multiseries" && _realtime && page.source !== "ocpp") {
        appendLatestPoint(widget, latest.data);
      }
    }
  } catch (e) {
    /* keep last good state */
  }
}

/* ---------- real-time mode (server switch `realtime`, docs/realtime.md) ----------
   Off: one refresh every refreshMs, charts drawn once — as before. On (the
   `latest` payload says so): EMS pages refresh every realtimeRefreshMs while
   the tab is visible, and the 1-day multiseries chart (the DC chargers'
   power) gains each new reading as a point instead of waiting for a reload.
   No extra request: the point comes from the `latest` payload already fetched. */

let _realtime = false;
let _refreshTimer = null;

function startRealtime() {
  if (_realtime) return;
  _realtime = true;
  clearInterval(_refreshTimer);
  const delay = () => {
    const page = MONITORING.pages.find(p => p.id === _currentPageId);
    return page && page.source === "ocpp" ? MONITORING.refreshMs : MONITORING.realtimeRefreshMs;
  };
  const loop = () => {
    _refreshTimer = setTimeout(async () => {
      if (!document.hidden) await refreshLatest();
      loop();
    }, delay());
  };
  loop();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshLatest(); });
}

/** One point per new `latest` stamp on a 1-day multiseries chart. */
function appendLatestPoint(widget, data) {
  const hostId = multiseriesHostId(widget);
  const chart = _chartByHost[hostId];
  const range = _timeseriesRange[hostId] || widget.defaultRange || MONITORING.defaultRange;
  if (!chart || !chart.$scStamps || range !== "day") return;

  let ts = null;
  for (const dev of widget.devices) {
    const cellTs = data?.[dev.device]?.[widget.channel]?.ts;
    if (cellTs && (!ts || parseUtcTs(cellTs) > parseUtcTs(ts))) ts = cellTs;
  }
  const stamps = chart.$scStamps;
  const last = stamps.length ? parseUtcTs(stamps[stamps.length - 1]) : null;
  if (!ts || (last && parseUtcTs(ts) <= last)) return;

  stamps.push(ts);
  chart.data.labels.push(formatSeriesLabel(ts, "day"));
  widget.devices.forEach((dev, i) => {
    const v = reading(data, dev.device, widget.channel);
    const u = readingUnit(data, dev.device, widget.channel);
    // A unit that stopped answering is a gap, not its last value carried on.
    const val = v === null || isStale(data, dev.device, widget.channel) ? null
      : (isPowerUnit(u) ? toKw(v, u) : v);
    if (chart.data.datasets[i]) chart.data.datasets[i].data.push(val);
  });
  chart.update("none");
}

function onHashChange() {
  const page = pageFromHash();
  if (page) renderPage(page);
}

document.addEventListener("DOMContentLoaded", async () => {
  ensureChartTheme();                 // warm up the shared plot template
  try {
    await loadLayout();
  } catch (e) {
    showOffline("configuration des pages illisible (" + escapeHtml(e.message) + ")");
    return;
  }
  if (!location.hash) {
    const first = MONITORING.pages.find(p => p.enabled !== false);
    if (first) history.replaceState(null, "", "#" + first.id);
  }
  renderNav();
  onHashChange();
  if (!_realtime) _refreshTimer = setInterval(refreshLatest, MONITORING.refreshMs);
});

window.addEventListener("hashchange", onHashChange);
