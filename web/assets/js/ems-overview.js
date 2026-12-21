/* ============================================================
   Smart Campus V2G — live overview pages
   (/controlb49/overview.html, /controlb52/overview.html — docs/ems_overview.md)
   ------------------------------------------------------------
   One script, two sites: everything site-specific (the nodes of the
   diagram, how raw telemetry becomes flows, which controls the side
   panel offers, what the plot shows) lives in SITES below; the rest
   is shared machinery.

   DATA (all same-origin, behind the control pages' Basic Auth)
     overview-api.php?action=state  every 15 s, every 2–3 s in burst mode:
                                latest values (+ the EMS `_live` block
                                in burst), pilot + applied setpoints,
                                price, B52 chargers seen by OCPP
     overview-api.php?action=day    once, then every 10 min: today's
                                2-min series + day-ahead prices
     api.php?action=devices     once: slider bounds, modes, SoC window
                                of each control — the device YAML, the
                                SAME spec /controlb49/ uses
     api.php?action=set|clear|pilot   the control bar and the
                                Automatique/Manuel switch — the SAME
                                write path and validation as the
                                control page (no conflict possible:
                                both pages show the EMS mirror)
     overview-api.php?action=burst  the « Mode rapide » switch
   LAYOUT
     One wide SVG (viewBox 1700 × 560). The building and its nodes are
     drawn in a group shifted by SCENE_DX; the controls of the site sit
     on the free margins, each one right beside the node it drives and
     without any frame of its own (HTML in a <foreignObject>, so it
     scales with the drawing). Nothing else: key figures only.
   FLOWS
     Every link is drawn from its node to the hub. A flow f > 0
     travels node → hub (the node supplies), f < 0 hub → node.
     Width ∝ √|f|, dot speed ∝ √|f|, a chevron at mid-length gives
     the direction even on a still screenshot.
   COST (the page must run on a Raspberry Pi all day)
     Three layers: a static background SVG (building, tracks,
     bands), a <canvas> with the moving dots only, a static
     foreground SVG (hub, nodes, chevrons, controls). Only the
     canvas changes between data refreshes: 6 frames/s (?fps=),
     nothing at all when no link carries power, paused by the browser when the
     tab is hidden. No SVG filter, no endless CSS animation, the
     plot redrawn at most every 10 s in burst mode.
   PLOT
     Two modes. Normally: today 00:00 → 24:00 (same x axis on both
     sites, so the two screens line up); the DB series (2-min
     buckets) is refined client-side by the live samples of the
     current bucket. In « Mode rapide »: the last 10 minutes, one
     marked point per EMS sample (every 5 s on B49, 10 s on B52) —
     the stored ~60-s rows (?action=recent) as a start, then the live
     samples from the SHARED history the server keeps in a temp file
     (state&since=T returns the ones a window does not have yet), so
     every window draws exactly the same points. Nothing in MySQL.
   ============================================================ */

"use strict";

const OV = {
  api: "overview-api.php",
  control: "api.php",
  tz: "Europe/Brussels",
  locale: "fr-BE",
  pollMs: 15000,
  dayMs: 600000,
  fastWindowS: 600,       // « Mode rapide » plot: the last 10 minutes
  renewBeforeS: 120,      // renew the burst when less than this is left
  burstGraceMs: 25000,    // after asking, how long before saying it failed
  touchHoldMs: 90000,     // a touched slider stops following for this long
  staleS: 300,            // older measurements are shown as "—"
};

const C = {
  pv: "#e9a23b", battery: "#2a9d8f", grid: "#5b7c99", house: "#3a4d62",
  car: "#7a5fb0", ac: "#4f9fd1", dc: "#1d4e89", hub: "#0b3c5d",
  price: "#c0563b", ink: "#1c2733",
};

/* ---------------- tiny helpers ---------------- */

const $ = (id) => document.getElementById(id);
const SVGNS = "http://www.w3.org/2000/svg";
const XHTML = "http://www.w3.org/1999/xhtml";
const SCENE_DX = 350;     // the building is drawn at x + SCENE_DX of the 1700-wide viewBox
const VIEW_W = 1700;
const VIEW_H = 560;
// Dot animation rate: 6 frames/s by default — the dots are slow, so that is
// enough to read as a flow (measured: ~2 % of a desktop core in software
// rendering; 12/s ≈ 4 %, 60/s ≈ 25 %). ?fps=2 for a very weak screen
// computer, ?fps=0 for still dots (the chevrons still give the direction).
const FPS = (() => {
  const v = Number(new URLSearchParams(location.search).get("fps"));
  return isFinite(v) && v >= 0 && new URLSearchParams(location.search).has("fps") ? Math.min(30, v) : 6;
})();
const FRAME_MS = FPS > 0 ? 1000 / FPS : Infinity;

function svg(tag, attrs, parent) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v !== undefined && v !== null) n.setAttribute(k, v);
  }
  if (parent) parent.appendChild(n);
  return n;
}

/* DOM writes only when the value changed: on a Pi every needless write is a
   style recalc + repaint of part of a 1920-px page, every 2 s in burst mode. */
function setText(el, v) { v = String(v ?? ""); if (el._t !== v) { el._t = v; el.textContent = v; } }
function setHtml(el, v) { if (el._h !== v) { el._h = v; el.innerHTML = v; } }
function setAttr(el, k, v) { v = String(v); if ((el._a || (el._a = {}))[k] !== v) { el._a[k] = v; el.setAttribute(k, v); } }
function setVar(el, k, v) { if ((el._v || (el._v = {}))[k] !== v) { el._v[k] = v; el.style.setProperty(k, v); } }
function setProp(el, k, v) { if (el[k] !== v) el[k] = v; }

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const num = (v, d = 0) => Number(v).toLocaleString(OV.locale, {
  minimumFractionDigits: d, maximumFractionDigits: d,
});

/** A power as [number, unit]: W below 1 kW on the house, kW elsewhere. */
function fmtP(w, kwOnly) {
  if (w === null || w === undefined || !isFinite(w)) return ["—", ""];
  const a = Math.abs(w);
  if (!kwOnly && a < 1000) return [num(Math.round(a / 10) * 10), "W"];
  const kw = a / 1000;
  return [num(kw, kw >= 100 ? 0 : kw >= 10 ? 1 : kwOnly ? 1 : 2), "kW"];
}
const fmtPs = (w, kwOnly) => fmtP(w, kwOnly).join(" ").trim();

function clock(epochS, withSec) {
  return new Date(epochS * 1000).toLocaleTimeString(OV.locale, {
    timeZone: OV.tz, hour: "2-digit", minute: "2-digit",
    second: withSec ? "2-digit" : undefined,
  });
}

const val = (values, dev, ch) => {
  const d = values && values[dev];
  const v = d ? d[ch] : undefined;
  return v === undefined || v === null ? null : Number(v);
};

async function getJson(url) {
  const res = await fetch(url, { cache: "no-store", credentials: "same-origin" });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body || body.ok === false) throw new Error((body && body.error) || `HTTP ${res.status}`);
  return body;
}

async function postJson(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    body: JSON.stringify(payload),
  });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body || body.ok === false) throw new Error((body && body.error) || `HTTP ${res.status}`);
  return body;
}

let toastTimer = null;
function toast(msg, err) {
  const t = $("ov-toast");
  t.textContent = msg;
  t.classList.toggle("is-err", !!err);
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, err ? 7000 : 4000);
}

/* ---------------- icons (24 × 24, stroked) ---------------- */

const ICON = {
  sun: "M12 7.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9z M12 1.5v2.5 M12 20v2.5 M1.5 12H4 M20 12h2.5 M4.6 4.6l1.8 1.8 M17.6 17.6l1.8 1.8 M4.6 19.4l1.8-1.8 M17.6 6.4l1.8-1.8",
  pylon: "M8 22 12 2l4 20 M5 6.5h14 M6.5 10.5h11 M9.2 15h5.6 M7.2 22h9.6 M9.8 10.5 14.6 18 M14.2 10.5 9.4 18",
  car: "M2.5 15.5v-3.2l2.3-4.6c.3-.5.8-.8 1.3-.8h11.8c.5 0 1 .3 1.3.8l2.3 4.6v3.2a1 1 0 0 1-1 1h-17a1 1 0 0 1-1-1z M2.8 12.3h18.4 M8.6 16.5a2 2 0 1 1-4 0 M19.4 16.5a2 2 0 1 1-4 0",
  battery: "M3 7h15a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1z M21.5 10.5v3 M6 10.5v3 M9.5 10.5v3 M13 10.5v3",
  home: "M3 11.5 12 4l9 7.5 M5.5 9.5V20h13V9.5 M10 20v-5.5h4V20",
  building: "M4 21V5.5L12 3v18 M12 8h8v13 M2.5 21h19 M7 8h2 M7 12h2 M7 16h2 M15 12h2 M15 16h2",
  charger: "M5 21V5a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v16 M3 21h14 M8 7h4 M15 10h2a2 2 0 0 1 2 2v4.5a1.2 1.2 0 0 0 2.4 0V9.5l-2-2 M10.8 10.5 9 14h3l-1.8 3.5",
};
const BOLT = "M13.5 2 5 13.5h6.2L10 22l9-12.2h-6.4z";

/* ============================================================
   Site definitions
   ============================================================ */

/** House residual of B49: what the inverter feeds, the car and the grid. */
function modelB49(v) {
  const ac = val(v, "sma_b49", "ac_power");
  const bat = val(v, "sma_b49", "battery_power");
  const dc = val(v, "sma_b49", "dc_power");
  const house = val(v, "signals_b49", "house_demand_w");
  const plugged = val(v, "ambibox_b49", "ev_connected") === 1;
  const ambAc = val(v, "ambibox_b49", "ac_power");
  // PV in AC terms = inverter output + battery charge: the balance then closes
  // exactly (the inverter's own losses stay on the PV side).
  const pv = ac !== null && bat !== null ? Math.max(0, ac + bat) : (dc !== null ? Math.max(0, dc) : null);
  const car = ambAc === null ? 0 : -ambAc;                 // + charge / − V2G
  const grid = house !== null && ac !== null ? house + car - ac : null;   // + import
  return { pv, bat, house, car, grid, ac, plugged,
           soc: val(v, "sma_b49", "battery_soc"),
           carSoc: val(v, "ambibox_b49", "vehicle_soc") };
}

/**
 * Why the car cannot follow a consigne right now, from the Ambibox telemetry
 * (docs/V2G_charging.md), or null. A session the car sets up as *direct
 * charge* — in ChargeLoop with no ISO 15118 limits (ev_max_* and
 * max_discharge_w all 0) — charges at the car's own rate whatever the
 * setpoint: the borne stores it and ignores it, a wake does not change that
 * (tested 2026-11-26). The car opens such a session when its own charging
 * mode is not « bidirectionnel » — set it in the car, then replug
 * (2026-11-26: the fix that worked).
 */
function ambiboxHealth(v) {
  const n = (ch) => val(v, "ambibox_b49", ch);
  if (n("replug_required") === 1) return "borne en erreur : débrancher puis rebrancher la voiture";
  if (n("ev_connected") === 1 && n("session_state") === 5 && n("ev_max_charge_w") === 0 &&
      n("ev_max_discharge_w") === 0 && n("max_discharge_w") === 0) {
    return "session non bidirectionnelle : la borne ignore toute consigne — " +
           "mettre la voiture en charge bidirectionnelle, puis la rebrancher";
  }
  return null;
}

function modelB52(v, ocpp) {
  const grid = val(v, "eniris_b52", "grid");
  const pv = val(v, "eniris_b52", "pv");
  const bat = val(v, "sigen_b52_stack", "ess_power") ?? val(v, "eniris_b52", "battery");
  const dc = val(v, "eniris_b52", "charger_dc");
  const ac = ocpp && ocpp.ac && ocpp.ac.power_w !== null && ocpp.ac.power_w !== undefined
    ? Number(ocpp.ac.power_w) : val(v, "eniris_b52", "charger_ac");
  const building = grid !== null && pv !== null && bat !== null && dc !== null
    ? Math.max(0, grid + pv - bat - dc - (ac || 0)) : null;
  return { grid, pv, bat, dc, ac, building,
           soc: val(v, "sigen_b52_stack", "ess_soc"),
           cap: val(v, "sigen_b52_stack", "ess_capacity_kwh") };
}

const SITES = {
  b49: {
    title: "Maison B49 — autoconsommation",
    sub: "PV et batterie (onduleur SMA), voiture bidirectionnelle · ménage simulé de 2 750 kWh/an, le reste mesuré",
    other: { label: "B52 — bâtiment →", href: "/controlb52/overview.html" },
    controlHref: "/controlb49/",
    monitoringHref: "/monitoring/#b49-flow",
    kwOnly: false,
    pref: 6000,          // W of the thickest link
    idle: 50,            // W below which a flow is drawn (and named) as idle
    stale: ["sma_b49", "signals_b49"],
    liveMs: 2000,
    burstText: "toutes les 5 s",
    scene: "house",
    hub: { x: 500, y: 300, label: "tableau" },
    nodes: [
      { id: "pv", x: 500, y: 68, w: 236, h: 100, color: C.pv, icon: "sun", label: "Panneaux PV",
        href: "/monitoring/#b49-sma", title: "Production PV — page monitoring de l'onduleur SMA" },
      { id: "grid", x: 116, y: 300, w: 212, h: 150, color: C.grid, icon: "pylon", label: "Réseau",
        href: "/monitoring/#b49-eem", extra: "price", title: "Réseau — compteur de la maison (monitoring)" },
      { id: "car", x: 884, y: 300, w: 212, h: 128, color: C.car, icon: "car", label: "Voiture",
        href: "/controlb49/#ambibox_b49", extra: "carsoc", title: "Borne bidirectionnelle Ambibox — page de contrôle" },
      { id: "battery", x: 362, y: 466, w: 206, h: 128, color: C.battery, icon: "battery", label: "Batterie",
        href: "/controlb49/#sma_b49/battery", extra: "soc", title: "Batterie SMA — page de contrôle" },
      { id: "house", x: 638, y: 466, w: 206, h: 128, color: C.house, icon: "home", label: "Maison",
        href: "/monitoring/#b49-signals", extra: "note", note: "ménage simulé",
        title: "Consommation simulée du ménage (monitoring)" },
    ],
    links: [
      { id: "pv", d: "M500,118 L500,281", color: C.pv },
      { id: "grid", d: "M222,300 L480,300", color: C.grid },
      { id: "car", d: "M778,300 L520,300", color: C.car },
      { id: "battery", d: "M362,407 C362,352 455,336 486,314", color: C.battery },
      { id: "house", d: "M638,407 C638,352 545,336 514,314", color: C.house },
    ],
    model: (v) => modelB49(v),
    flows: (m) => ({ pv: m.pv, grid: m.grid, car: -m.car, battery: m.bat === null ? null : -m.bat,
                     house: m.house === null ? null : -m.house }),
    nodeText(m, data) {
      const st = (p, pos, neg, zero, idle) => (p === null ? "pas de mesure" : Math.abs(p) < idle ? zero : p > 0 ? pos : neg);
      const plugged = m.plugged;
      return {
        pv: { p: m.pv, cap: m.pv === null ? "pas de mesure" : m.pv < 25 ? "pas de soleil" : "production" },
        grid: { p: m.grid, cap: st(m.grid, "soutirage", "injection", "≈ équilibre", 50), strong: true,
                price: data.price },
        battery: { p: m.bat, cap: st(m.bat, "en charge", "en décharge", "au repos", 50), soc: m.soc, kwh: 6.4 },
        house: { p: m.house, cap: "consommation" },
        car: { p: plugged ? m.car : 0,
               cap: !plugged ? "non branchée" : Math.abs(m.car) < 50 ? "branchée — en pause"
                 : m.car > 0 ? "en charge" : "restitue (V2G)",
               soc: plugged ? m.carSoc : null },
      };
    },
    controls: [
      { key: "sma_b49/battery", device: "sma_b49", control: "battery", title: "Pilotage",
        color: C.battery, measure: (m) => m.bat, at: [110, 410, 480, 130],
        // the setpoint is the battery's discharge power, PV comes on top
        // (measured 2026-11-26, docs/ems_overview.md §4)
        auto: "Autoconsommation : la batterie stocke le surplus PV (après la voiture) " +
              "et fournit ce que le PV ne couvre pas (maison + voiture)." },
      { key: "ambibox_b49", device: "ambibox_b49", control: "", title: "Pilotage de la borne",
        color: C.car, measure: (m) => (m.plugged ? m.car : 0), at: [1128, 384, 480, 130],
        health: ambiboxHealth,
        auto: "Le surplus PV va d'abord à la voiture (dès 1,5 kW, par pas de 500 W) ; " +
              "pas de charge sur le réseau, pas de V2G automatique." },
    ],
    plot: "balance",
    plotTitle: "Aujourd'hui — puissances de la maison",
  },

  b52: {
    title: "Bâtiment B52 — arbitrage de prix",
    sub: "Batterie Sigenstack de 193 kWh, 15 bornes de recharge, PV SolarEdge · mesures en direct",
    other: { label: "← B49 — maison", href: "/controlb49/overview.html" },
    controlHref: "/controlb52/",
    monitoringHref: "/monitoring/#b52-flow",
    kwOnly: true,
    pref: 150000,
    idle: 500,
    stale: ["eniris_b52"],
    liveMs: 3000,
    burstText: "toutes les 10 s",
    scene: "building",
    hub: { x: 500, y: 300, label: "TGBT" },
    nodes: [
      { id: "pv", x: 500, y: 68, w: 236, h: 100, color: C.pv, icon: "sun", label: "PV SolarEdge",
        href: "/monitoring/#b52-solaredge", title: "3 onduleurs SolarEdge (monitoring)" },
      { id: "grid", x: 116, y: 300, w: 212, h: 150, color: C.grid, icon: "pylon", label: "Réseau",
        href: "/monitoring/#b52-eem", extra: "price", title: "Compteurs TGBT (monitoring)" },
      { id: "ac", x: 876, y: 178, w: 236, h: 150, color: C.ac, icon: "charger", label: "Bornes AC",
        href: "/monitoring/#b52-ac-chargers", extra: "slots", slots: 10, title: "10 bornes Autel AC (monitoring)" },
      { id: "dc", x: 876, y: 424, w: 236, h: 150, color: C.dc, icon: "charger", label: "Bornes DC",
        href: "/monitoring/#b52-dc-chargers", extra: "slots", slots: 5, title: "5 bornes Sigen DC (monitoring)" },
      { id: "battery", x: 360, y: 466, w: 206, h: 128, color: C.battery, icon: "battery", label: "Batterie",
        href: "/controlb52/#sigen_b52_stack/ess", extra: "soc", title: "Sigenstack — page de contrôle" },
      { id: "building", x: 600, y: 466, w: 206, h: 128, color: C.house, icon: "building", label: "Bâtiment",
        href: "/monitoring/#b52-flow", extra: "note", note: "bureaux et labos", title: "Bilan du bâtiment (monitoring)" },
    ],
    links: [
      { id: "pv", d: "M500,118 L500,281", color: C.pv },
      { id: "grid", d: "M222,300 L480,300", color: C.grid },
      // the parking feeder: two parallel lanes leaving the TGBT to the right
      { id: "ac", d: "M758,178 C726,178 740,293 690,293 L519,293", color: C.ac },
      { id: "dc", d: "M758,424 C726,424 740,307 690,307 L519,307", color: C.dc },
      { id: "battery", d: "M360,407 C360,352 455,336 486,314", color: C.battery },
      { id: "building", d: "M600,407 C600,356 540,338 512,316", color: C.house },
    ],
    model: (v, data) => modelB52(v, data && data.ocpp),
    flows: (m) => ({ pv: m.pv, grid: m.grid, ac: m.ac === null ? null : -m.ac, dc: m.dc === null ? null : -m.dc,
                     battery: m.bat === null ? null : -m.bat, building: m.building === null ? null : -m.building }),
    nodeText(m, data) {
      const st = (p, pos, neg, zero, idle) => (p === null ? "pas de mesure" : Math.abs(p) < idle ? zero : p > 0 ? pos : neg);
      const o = data.ocpp || {};
      const cars = (f) => {
        if (!f) return "état OCPP indisponible";
        const n = f.connected;
        return n === 0 ? "aucune voiture" : `${n} voiture${n > 1 ? "s" : ""} · ${f.charging} en charge`;
      };
      return {
        pv: { p: m.pv, cap: m.pv === null ? "pas de mesure" : m.pv < 500 ? "pas de soleil" : "production" },
        grid: { p: m.grid, cap: st(m.grid, "soutirage", "injection", "≈ équilibre", 500), strong: true, price: data.price },
        battery: { p: m.bat, cap: st(m.bat, "en charge", "en décharge", "au repos", 1000), soc: m.soc, kwh: m.cap || 193 },
        building: { p: m.building, cap: "consommation" },
        ac: { p: m.ac, cap: cars(o.ac), slots: o.ac ? o.ac.boxes : null },
        dc: { p: m.dc, cap: cars(o.dc), slots: o.dc ? o.dc.boxes : null },
      };
    },
    controls: [
      { key: "ac", locked: true, title: "Pilotage", color: C.ac, max: 220000,
        measure: (m) => m.ac, at: [1362, 134, 320, 110],
        lockedNote: "10 × 22 kW · plafond : Eniris / serveur OCPP" },
      { key: "dc", locked: true, title: "Pilotage", color: C.dc, max: 125000,
        measure: (m) => m.dc, at: [1362, 380, 320, 110],
        lockedNote: "5 × 25 kW · plafond : Eniris / serveur OCPP" },
      { key: "sigen_b52_stack/ess", device: "sigen_b52_stack", control: "ess", title: "Pilotage",
        color: C.battery, measure: (m) => m.bat, at: [110, 410, 480, 130],
        auto: "Arbitrage : charge ≤ 40 kW aux heures creuses, décharge ≤ 15 kW aux heures de pointe (SoC 40–60 %)." },
    ],
    plot: "price",
    plotTitle: "Aujourd'hui — prix d'achat et batterie",
  },
};

/* ============================================================
   State
   ============================================================ */

const st = {
  site: null,
  def: null,
  devices: {},        // api.php?action=devices → dkey → spec
  data: null,         // last ?action=state
  fetchedAt: 0,       // ms, when data arrived
  day: null,          // last ?action=day
  live: new Map(),    // bucket index → {sum: {key: v}, n}
  model: null,
  links: {},          // link id → {els…, cur, target, off, len}
  nodes: {},          // node id → refs
  cards: {},          // control key → card state
  chart: null,
  plotMode: "day",    // "day" | "fast" (« Mode rapide »)
  fast: [],           // fast-mode samples [{t, values}] from the server's shared history
  fastDb: [],         // the stored ~60-s rows before them (?action=recent)
  burst: { want: false, sentAt: 0 },
  pollTimer: null,
  inflight: false,
};

/* ============================================================
   Diagram
   ============================================================ */

function buildScene() {
  const root = $("ov-svg");
  const def = st.def;
  const shift = { transform: `translate(${SCENE_DX},0)` };
  const back = svg("g", shift, $("ov-svg-bg"));       // static background layer
  const scene = svg("g", shift, root);                  // static foreground layer
  const bg = svg("g", { class: "dm-bg" }, back);

  svg("line", { class: "dm-ground", x1: 20 - SCENE_DX, y1: 546, x2: 1680 - SCENE_DX, y2: 546 }, bg);
  if (def.scene === "house") {
    svg("path", { class: "dm-house", d: "M252,546 V226 L500,142 L748,226 V546 Z" }, bg);
    // PV modules on both roof slopes
    for (const side of [-1, 1]) {
      const g = svg("g", { transform: `translate(500,142) scale(${side},1)` }, bg);
      for (let i = 0; i < 3; i++) {
        const x0 = 62 + i * 52;
        const y0 = x0 * (84 / 248);
        svg("path", { class: "dm-panel", d: `M${x0},${y0 + 4} l46,${46 * 84 / 248} l0,14 l-46,${-46 * 84 / 248} z` }, g);
        svg("path", { class: "dm-panel-line", d: `M${x0 + 23},${y0 + 4 + 23 * 84 / 248} l0,14` }, g);
      }
    }
    svg("path", { class: "dm-roof", d: "M236,232 L500,142 L764,232" }, bg);
  } else {
    svg("rect", { class: "dm-house", x: 252, y: 168, width: 496, height: 378, rx: 4 }, bg);
    for (let r = 0; r < 2; r++) {
      for (let c = 0; c < 8; c++) {
        svg("rect", { class: "dm-window", x: 272 + c * 60, y: 186 + r * 46, width: 40, height: 26, rx: 3 }, bg);
      }
    }
    for (let i = 0; i < 9; i++) {
      svg("path", { class: "dm-panel", d: `M${268 + i * 52},166 l40,0 l-6,-14 l-40,0 z` }, bg);
    }
    svg("path", { class: "dm-roof", d: "M244,168 H756" }, bg);
  }

  // links: track + band in the background, dots on the canvas, chevron on top
  const lg = svg("g", { class: "dm-links" }, back);
  const cg = svg("g", { class: "dm-chevrons" }, scene);
  for (const l of def.links) {
    const g = svg("g", { class: "dl dl--idle" }, lg);
    const track = svg("path", { class: "dl__track", d: l.d }, g);
    const band = svg("path", { class: "dl__band", d: l.d, stroke: l.color, "stroke-width": 0 }, g);
    const chev = svg("path", { class: "dl__chev dl--idle", d: "M-7,-6 L5,0 L-7,6 Z", fill: l.color }, cg);
    const len = track.getTotalLength();
    st.links[l.id] = { g, track, band, chev, len, color: l.color, path: new Path2D(l.d),
                       off: 0, cur: { w: 0, v: 0 }, target: { w: 0, v: 0, dir: 1 }, dir: 0 };
    placeChevron(st.links[l.id], 1);
  }

  // hub
  const hub = svg("g", { class: "dm-hub" }, scene);
  svg("circle", { cx: def.hub.x, cy: def.hub.y, r: 19 }, hub);
  svg("path", { d: BOLT, transform: `translate(${def.hub.x - 12},${def.hub.y - 12})` }, hub);
  svg("text", { x: def.hub.x, y: def.hub.y + 36 }, hub).textContent = def.hub.label;

  // nodes
  const ng = svg("g", { class: "dm-nodes" }, scene);
  for (const n of def.nodes) st.nodes[n.id] = makeNode(n, ng);
}

function placeChevron(link, dir) {
  const p = link.track.getPointAtLength(link.len / 2);
  const q = link.track.getPointAtLength(Math.min(link.len, link.len / 2 + 1));
  let a = Math.atan2(q.y - p.y, q.x - p.x) * 180 / Math.PI;
  if (dir < 0) a += 180;
  link.chev.setAttribute("transform", `translate(${p.x.toFixed(1)},${p.y.toFixed(1)}) rotate(${a.toFixed(1)})`);
  link.dir = dir;
}

function makeNode(n, parent) {
  const x0 = n.x - n.w / 2;
  const y0 = n.y - n.h / 2;
  const a = svg("a", { class: `dn dn--${n.id}`, href: n.href, target: "_blank", rel: "noopener" }, parent);
  svg("title", {}, a).textContent = n.title + " (nouvel onglet)";
  svg("rect", { class: "dn__shadow", x: x0 + 1, y: y0 + 3, width: n.w, height: n.h, rx: 14 }, a);
  svg("rect", { class: "dn__card", x: x0, y: y0, width: n.w, height: n.h, rx: 14 }, a);
  svg("rect", { x: x0, y: y0 + 14, width: 4, height: n.h - 28, rx: 2, fill: n.color }, a);
  svg("path", { class: "dn__icon", d: ICON[n.icon], stroke: n.color,
                transform: `translate(${x0 + 16},${y0 + 12}) scale(1.05)` }, a);
  svg("text", { class: "dn__label", x: x0 + 48, y: y0 + 30 }, a).textContent = n.label;
  svg("text", { class: "dn__go", x: x0 + n.w - 14, y: y0 + 26, "text-anchor": "end" }, a).textContent = "↗";
  const value = svg("text", { class: "dn__value", x: x0 + 18, y: y0 + 70 }, a);
  const vNum = svg("tspan", {}, value);
  const vUnit = svg("tspan", { class: "dn__unit", dx: 6 }, value);
  const cap = svg("text", { class: "dn__cap", x: x0 + 18, y: y0 + 92, fill: n.color }, a);
  const ref = { n, a, vNum, vUnit, cap, x0, y0 };

  if (n.extra === "soc" || n.extra === "carsoc") {
    const bw = n.w - 36 - 58;
    svg("rect", { class: "dn__bar-bg", x: x0 + 18, y: y0 + n.h - 22, width: bw, height: 8, rx: 4 }, a);
    ref.bar = svg("rect", { x: x0 + 18, y: y0 + n.h - 22, width: 0, height: 8, rx: 4, fill: n.color }, a);
    ref.barW = bw;
    ref.socText = svg("text", { class: "dn__small", x: x0 + n.w - 16, y: y0 + n.h - 14, "text-anchor": "end" }, a);
  } else if (n.extra === "price") {
    ref.buy = svg("text", { class: "dn__price", x: x0 + 18, y: y0 + 118 }, a);
    ref.sell = svg("text", { class: "dn__price", x: x0 + 18, y: y0 + 138 }, a);
  } else if (n.extra === "note") {
    svg("text", { class: "dn__small", x: x0 + 18, y: y0 + n.h - 12 }, a).textContent = n.note;
  } else if (n.extra === "slots") {
    const gap = 5;
    const sw = Math.min(30, (n.w - 36 - gap * (n.slots - 1)) / n.slots);
    ref.slots = [];
    for (let i = 0; i < n.slots; i++) {
      ref.slots.push(svg("rect", { class: "dn__slot dn__slot--off", x: x0 + 18 + i * (sw + gap), y: y0 + n.h - 42,
                                   width: sw, height: 24, rx: 5, stroke: n.color }, a));
    }
  }
  return ref;
}

function renderScene() {
  const def = st.def;
  const m = st.model;
  if (!m) return;
  const data = st.data || {};
  const flows = def.flows(m);
  for (const l of def.links) {
    const link = st.links[l.id];
    const f = flows[l.id];
    const a = f === null || f === undefined ? 0 : Math.abs(f);
    const idle = a < def.idle;
    link.g.classList.toggle("dl--idle", idle);
    link.chev.classList.toggle("dl--idle", idle);
    const x = Math.sqrt(Math.min(1, a / def.pref));
    // slow on purpose: a glance must tell the direction, not chase the dots
    link.target = { w: idle ? 0 : 3 + 9 * x, v: idle ? 0 : 12 + 48 * x, dir: f > 0 ? 1 : -1 };
    // whole units only, no transition: a band that changes width repaints the
    // background drawing — at most once per refresh, and only for a real change
    setAttr(link.band, "stroke-width", idle ? 0 : Math.round(link.target.w + 7));
    if (!idle && link.target.dir !== link.dir) placeChevron(link, link.target.dir);
  }

  const texts = def.nodeText(m, data);
  const stale = staleNow();
  for (const n of def.nodes) {
    const ref = st.nodes[n.id];
    const t = texts[n.id] || {};
    const [vn, vu] = fmtP(stale ? null : t.p, def.kwOnly);
    setText(ref.vNum, vn);
    setText(ref.vUnit, vu);
    setText(ref.cap, stale ? "pas de mesure récente" : t.cap || "");
    ref.cap.classList.toggle("dn__cap--strong", !!t.strong);
    ref.a.classList.toggle("dn--stale", stale);
    if (ref.bar) {
      const soc = t.soc;
      const ok = soc !== null && soc !== undefined && isFinite(soc) && soc > 0;
      setAttr(ref.bar, "width", ok ? (ref.barW * Math.max(0, Math.min(100, soc)) / 100).toFixed(1) : 0);
      setText(ref.socText, ok
        ? (n.extra === "soc" && t.kwh ? `${num(soc)} % · ${num(soc * t.kwh / 100, 1)} kWh` : `${num(soc)} %`)
        : (n.extra === "carsoc" ? "SoC —" : "—"));
    }
    if (ref.buy) {
      const p = t.price;
      setHtml(ref.buy, p ? `<tspan class="k">Achat </tspan><tspan class="v">${num(p.buy_ct, 1)}</tspan><tspan class="k"> c€/kWh</tspan>` : "");
      setHtml(ref.sell, p ? `<tspan class="k">Vente </tspan><tspan class="v">${num(p.sell_ct, 1)}</tspan><tspan class="k"> c€/kWh</tspan>` : "");
    }
    if (ref.slots) {
      const boxes = t.slots || [];
      ref.slots.forEach((r, i) => {
        const b = boxes[i];
        const cls = !b ? "off" : !b.online ? "off" : b.charging ? "charging" : b.connected ? "connected" : "free";
        setAttr(r, "class", `dn__slot dn__slot--${cls}`);
        setAttr(r, "fill", cls === "charging" ? n.color : cls === "connected" ? n.color + "66" : "#fff");
        const label = b ? `${n.label.replace("Bornes", "Borne")} ${b.n} — ${b.online ? (b.state || "?") : "sans contact"}` : "";
        let tt = r.querySelector("title");
        if (!tt) tt = svg("title", {}, r);
        setText(tt, label);
      });
    }
  }
}

/* ---- the dots layer ---- */

const dots = { canvas: null, ctx: null, box: null, k: 1, ex: 0, ey: 0, blank: true };

/** The canvas covers only the links' bounding box (viewBox units, root
    coordinates): the smaller the layer, the cheaper each frame is to
    composite. Placed with the same maths as preserveAspectRatio meet. */
function fitDots() {
  const c = dots.canvas;
  const host = c.parentElement;
  const W = host.clientWidth;
  const H = host.clientHeight;
  if (!dots.box) {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const L of Object.values(st.links)) {
      const b = L.track.getBBox();
      x0 = Math.min(x0, b.x); y0 = Math.min(y0, b.y);
      x1 = Math.max(x1, b.x + b.width); y1 = Math.max(y1, b.y + b.height);
    }
    const m = 14;                                   // half the widest dot + margin
    dots.box = { x: x0 - m + SCENE_DX, y: y0 - m, w: x1 - x0 + 2 * m, h: y1 - y0 + 2 * m };
  }
  const s = Math.min(W / VIEW_W, H / VIEW_H);
  const ox = (W - VIEW_W * s) / 2;
  const oy = (H - VIEW_H * s) / 2;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const b = dots.box;
  Object.assign(c.style, { left: `${ox + b.x * s}px`, top: `${oy + b.y * s}px`,
                           width: `${b.w * s}px`, height: `${b.h * s}px` });
  c.width = Math.max(1, Math.round(b.w * s * dpr));
  c.height = Math.max(1, Math.round(b.h * s * dpr));
  dots.k = s * dpr;                                 // scene units → canvas pixels
  dots.ex = dots.k * (SCENE_DX - b.x);
  dots.ey = dots.k * -b.y;
  dots.blank = false;                               // force one redraw
}

let lastFrame = 0;
const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** One loop for the whole page: eases widths/speeds, draws the dots, and
    draws nothing at all while no link carries power — the static SVG layers
    are never touched here.
    Scheduling, measured at 6 frames/s (headless Chromium, refresh off, % of
    a desktop core): a rAF loop that skips frames 6.4 % — it keeps the
    browser producing 60 frames/s; a plain timer 3.8 %; a timer then ONE rAF
    per frame 3.7–4.1 %, and that one pauses by itself in a hidden tab (no
    rAF there). Still dots: 1.6 %. */
function frame() {
  requestAnimationFrame(draw);
}

function draw(ts) {
  setTimeout(frame, FPS > 0 ? FRAME_MS : 1000);
  const dt = lastFrame && ts - lastFrame < 2000 ? Math.min(0.2, (ts - lastFrame) / 1000) : 0;
  lastFrame = ts;
  const ctx = dots.ctx;
  if (!ctx) return;
  const active = Object.values(st.links).filter((L) => L.target.w > 0 || L.cur.w > 0.05);
  if (!active.length) {
    if (!dots.blank) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, dots.canvas.width, dots.canvas.height); dots.blank = true; }
    return;
  }
  dots.blank = false;
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, dots.canvas.width, dots.canvas.height);
  ctx.setTransform(dots.k, 0, 0, dots.k, dots.ex, dots.ey);
  ctx.lineCap = "round";
  for (const L of active) {
    const e = Math.min(1, dt * 4);
    L.cur.w += (L.target.w - L.cur.w) * e;
    L.cur.v += (L.target.v - L.cur.v) * e;
    const w = L.cur.w;
    if (w < 0.05) continue;
    const spacing = 18 + w * 2.2;
    // never more than a third of the dot spacing per frame: at a low frame
    // rate faster dots would strobe (seem to stand still or run backwards)
    const v = Math.min(L.cur.v, spacing * FPS / 3);
    if (!reduceMotion && FPS > 0) L.off = (L.off - L.target.dir * v * dt) % (spacing * 1000);
    ctx.setLineDash([0.01, spacing]);
    ctx.lineDashOffset = L.off;
    ctx.lineWidth = w;
    ctx.strokeStyle = L.color;
    ctx.stroke(L.path);
  }
}

function staleNow() {
  const d = st.data;
  if (!d) return true;
  if (d.live && d.live.active) return false;
  const ages = d.ages || {};
  const extra = (Date.now() - st.fetchedAt) / 1000;
  return st.def.stale.some((dev) => ages[dev] === undefined || ages[dev] + extra > OV.staleS);
}

/* ============================================================
   Controls: on the drawing, beside their node, no frame
   ============================================================ */

function controlSpec(c) {
  const dev = st.devices[c.device];
  if (!dev) return null;
  return (dev.controls || []).find((x) => x.id === c.control) || null;
}

const bidir = (p) => !!(p && p.discharge_mode && p.min < 0);
const clampStep = (v, p) => {
  const step = p.step || 1;
  return Math.max(p.min, Math.min(p.max, Math.round((Number(v) || 0) / step) * step));
};

/** An HTML block placed on the drawing at [x, y, w, h] (viewBox units). */
function onDrawing(at, className) {
  const [x, y, w, h] = at;
  const fo = svg("foreignObject", { x, y, width: w, height: h, class: "ov-fo" }, $("ov-svg"));
  const div = document.createElementNS(XHTML, "div");
  div.className = className;
  fo.appendChild(div);
  return div;
}

function buildControls() {
  $("ov-svg").querySelectorAll(".ov-fo").forEach((n) => n.remove());
  for (const c of st.def.controls) {
    const card = onDrawing(c.at, "dc" + (c.locked ? " dc--locked" : ""));
    const spec = c.locked ? null : controlSpec(c);
    const p = c.locked
      ? { min: 0, max: c.max, step: 1000, unit: "W" }
      : (spec && spec.power) || { min: -1, max: 1, step: 1, unit: "W" };
    const soc = !c.locked && spec && spec.soc ? spec.soc : null;
    const ui = { c, spec, p, soc, card, value: 0, touchedAt: 0, socMin: soc ? soc.min : null,
                 socMax: soc ? soc.max : null, busy: false, pilotWant: null, pilotAt: 0 };
    st.cards[c.key] = ui;

    const pilotDisabled = c.locked ? " disabled" : "";
    card.innerHTML =
      `<div class="dc__head"><span class="dc__dot" style="background:${c.color}"></span>` +
      `<h3 class="dc__title">${esc(c.title)}</h3>` +
      `<div class="dc__pilot" role="radiogroup" aria-label="Pilotage">` +
      `<button type="button" data-pilot="auto"${pilotDisabled}>Automatique</button>` +
      `<button type="button" data-pilot="manual"${pilotDisabled}>Manuel</button></div></div>` +
      `<div class="dc__row${soc ? "" : " dc__row--nosoc"}"></div>` +
      `<div class="dc__state"></div>`;
    if (c.locked) {
      card.querySelectorAll(".dc__pilot button").forEach((b) => {
        b.title = "Non modifiable : la puissance des bornes est gérée par Eniris / le serveur OCPP.";
      });
    } else {
      card.querySelectorAll(".dc__pilot button").forEach((b) => {
        b.addEventListener("click", () => setPilot(ui, b.dataset.pilot));
      });
    }
    buildBar(ui, card.querySelector(".dc__row"));
    if (bidir(p)) {
      ui.track.title = `← décharge ${fmtPs(Math.abs(p.min), true)} · charge ${fmtPs(p.max, true)} →`;
    }
  }

}

function buildBar(ui, row) {
  const p = ui.p;
  const mkSoc = (side) => {
    const cell = document.createElement("div");
    cell.className = `ems-soc ems-soc--${side}`;
    const input = document.createElement("input");
    input.type = "number";
    input.min = ui.soc.min;
    input.max = ui.soc.max;
    input.step = ui.soc.step || 5;
    input.title = side === "min" ? "Arrêter la décharge à ce SoC (plancher)" : "Arrêter la charge à ce SoC (plafond)";
    input.setAttribute("aria-label", input.title);
    input.addEventListener("change", () => {
      const v = Math.max(ui.soc.min, Math.min(ui.soc.max, parseInt(input.value, 10) || 0));
      if (side === "min") ui.socMin = v; else ui.socMax = v;
      ui.touchedAt = Date.now();
      updateCard(ui);
    });
    cell.appendChild(input);
    row.appendChild(cell);
  };
  if (ui.soc) mkSoc("min");

  const track = document.createElement("div");
  track.className = "ems-track";
  track.innerHTML = '<div class="ems-track__rail"></div><div class="ems-track__fill"></div>' +
    '<div class="ems-track__zero"></div><div class="ems-track__meas" title="Puissance mesurée"></div>';
  const range = document.createElement("input");
  range.type = "range";
  range.min = p.min;
  range.max = p.max;
  range.step = p.step;
  range.setAttribute("aria-label", "Consigne de puissance");
  range.addEventListener("input", () => {
    ui.value = clampStep(range.value, p);
    ui.touchedAt = Date.now();
    updateCard(ui);
  });
  track.appendChild(range);
  row.appendChild(track);

  if (ui.soc) mkSoc("max");

  const value = document.createElement("div");
  value.className = "ems-value";
  value.innerHTML = `<input type="text" class="ems-val" inputmode="numeric" aria-label="Consigne (valeur exacte)" />` +
    `<span class="ems-value__unit">${esc(ui.c.locked ? "kW" : p.unit)}</span>`;
  const vin = value.querySelector(".ems-val");
  vin.addEventListener("focus", () => { if (!ui.c.locked) { vin.value = String(Math.round(ui.value)); vin.select(); } });
  vin.addEventListener("change", () => {
    const n = Number(String(vin.value).replace(/\s/g, "").replace(",", ".").replace("−", "-"));
    if (isFinite(n)) { ui.value = clampStep(n, p); ui.touchedAt = Date.now(); }
    updateCard(ui);
  });
  vin.addEventListener("blur", () => updateCard(ui));
  row.appendChild(value);

  const act = document.createElement("div");
  act.className = "ems-rowact";
  const apply = document.createElement("button");
  apply.type = "button";
  apply.className = "ems-icon ems-icon--apply";
  apply.textContent = "✓";
  apply.title = "Appliquer maintenant";
  apply.addEventListener("click", () => applyCard(ui));
  const del = document.createElement("button");
  del.type = "button";
  del.className = "ems-icon ems-icon--del";
  del.textContent = "↺";
  del.title = "Restaurer : lever la consigne, l'EMS reprend la main";
  del.addEventListener("click", () => restoreCard(ui));
  act.append(apply, del);
  row.appendChild(act);
  if (ui.c.locked) {
    range.disabled = true;
    vin.readOnly = true;
    apply.disabled = del.disabled = true;
    act.style.visibility = "hidden";
  }
  Object.assign(ui, { track, range, vin, apply, del });
}

/** Applied setpoint in slider convention (+ charge / − discharge), or null. */
function appliedSigned(ui, ctl) {
  const a = ctl && ctl.applied;
  if (!a || a.value === null || !ui.p) return null;
  if (ui.p.discharge_mode && a.mode === ui.p.discharge_mode) return -a.value;
  if (a.mode === ui.p.charge_mode) return a.value;
  return null;
}

function pilotOf(ui) {
  if (ui.c.locked) return "auto";
  const ctl = st.data && st.data.controls ? st.data.controls[ui.c.key] : null;
  return ctl ? ctl.pilot : "manual";
}

function updateCard(ui) {
  const p = ui.p;
  const ctl = !ui.c.locked && st.data && st.data.controls ? st.data.controls[ui.c.key] : null;
  const pilot = ui.pilotWant || pilotOf(ui);
  const auto = pilot === "auto";
  const meas = st.model ? ui.c.measure(st.model) : null;
  const applied = appliedSigned(ui, ctl);
  const strategyOk = st.data && st.data.strategy && st.data.strategy.available;

  // where the handle rests: in auto (or locked) it shows what the device does;
  // in manual the active override, else the measurement — until touched.
  const touched = !ui.c.locked && !auto && Date.now() - ui.touchedAt < OV.touchHoldMs;
  if (!touched) {
    let v = auto || ui.c.locked ? meas : (applied !== null ? applied : meas);
    if (v === null || v === undefined || !isFinite(v)) v = 0;
    // auto / locked: show the measurement as is; manual: a reachable setpoint
    ui.value = ui.c.locked || auto ? Math.max(p.min, Math.min(p.max, v)) : clampStep(v, p);
    if (ui.soc && Date.now() - ui.touchedAt >= OV.touchHoldMs) {
      ui.socMin = ui.soc.min;
      ui.socMax = ui.soc.max;
    }
  }

  ui.card.classList.toggle("dc--auto", auto && !ui.c.locked);
  ui.card.classList.toggle("dc--busy", ui.busy);
  const btns = ui.card.querySelectorAll(".dc__pilot button");
  btns.forEach((b) => setAttr(b, "aria-pressed", String(b.dataset.pilot === pilot)));
  ui.card.querySelector(".dc__pilot").classList.toggle("is-busy", !!ui.pilotWant);
  if (!ui.c.locked) btns.forEach((b) => setProp(b, "disabled", !strategyOk || !!ui.pilotWant));

  // slider visuals (the control page's .ems-track maths)
  const span = (p.max - p.min) || 1;
  const frac = (v) => Math.max(0, Math.min(1, (v - p.min) / span));
  setVar(ui.track, "--p", frac(ui.value).toFixed(3));
  setVar(ui.track, "--pz", frac(Math.max(p.min, Math.min(p.max, 0))).toFixed(3));
  setVar(ui.track, "--pm", meas === null || meas === undefined ? "-1" : frac(meas).toFixed(3));
  ui.track.classList.toggle("ems-track--neg", ui.value < 0);
  ui.track.classList.toggle("ems-track--nomeas", meas === null || meas === undefined);
  if (document.activeElement !== ui.range) setProp(ui.range, "value", String(ui.value));
  setProp(ui.range, "disabled", !!(ui.c.locked || auto));
  if (document.activeElement !== ui.vin) {
    setProp(ui.vin, "value", ui.c.locked
      ? fmtP(ui.value, true)[0]
      : (ui.value > 0 ? "+" : ui.value < 0 ? "−" : "") + num(Math.abs(Math.round(ui.value))));
  }
  setProp(ui.vin, "readOnly", !!(ui.c.locked || auto));
  setProp(ui.vin, "className", "ems-val " + (ui.value > 0 ? "ems-val--pos" : ui.value < 0 ? "ems-val--neg" : ""));
  if (ui.soc) {
    ui.card.querySelectorAll(".ems-soc").forEach((cell, i) => {
      const input = cell.querySelector("input");
      const bound = i === 0 ? ui.socMin : ui.socMax;
      if (document.activeElement !== input) setProp(input, "value", String(bound));
      setProp(input, "disabled", !!auto);
      cell.classList.toggle("ems-soc--set", bound !== (i === 0 ? ui.soc.min : ui.soc.max));
    });
  }
  setProp(ui.apply, "disabled", !!(ui.c.locked || auto || ui.busy));
  setProp(ui.del, "disabled", !!(ui.c.locked || auto || ui.busy));
  ui.apply.classList.toggle("ems-icon--armed", touched);

  // one state line under the bar
  const stateEl = ui.card.querySelector(".dc__state");
  if (ui.c.locked) {
    const f = st.data && st.data.ocpp ? st.data.ocpp[ui.c.key] : null;
    setHtml(stateEl, esc(ui.c.lockedNote) + (f ? "" : " · état OCPP indisponible"));
    return;
  }
  const a = ctl && ctl.applied;
  // the node beside it already shows the power: only say what is asked
  let s = "";
  if (a && a.value !== null) {
    const who = a.source === "script" ? "stratégie" : "manuelle";
    const words = Object.assign({ discharge: "décharge", charge: "charge" },
      a.source === "script" ? ui.c.scriptVerb || {} : {});
    const verb = words[a.mode] || a.mode;
    s = `consigne ${who} : <b>${esc(verb)} ${esc(fmtPs(a.value, st.def.kwOnly))}</b>`;
  } else {
    s = auto ? "en attente de la stratégie" : "aucune consigne";
  }
  if (!strategyOk) s = "stratégie arrêtée : pilotage manuel seulement";
  // a consigne the device cannot follow must not read as in force
  const warn = ui.c.health && st.data ? ui.c.health(st.data.values || {}) : null;
  if (warn) s = `⚠ ${esc(warn)}`;
  stateEl.classList.toggle("dc__state--warn", !!warn);
  setHtml(stateEl, s);
  setProp(ui.card, "title", !strategyOk ? "" : auto ? "Automatique — " + ui.c.auto
    : "Manuel — glissez puis ✓ pour appliquer ; ↺ lève la consigne. Les champs % arrêtent la charge / décharge à ce SoC.");
}

function renderSide() {
  for (const ui of Object.values(st.cards)) {
    if (ui.pilotWant && (pilotOf(ui) === ui.pilotWant || Date.now() - ui.pilotAt > 25000)) {
      if (pilotOf(ui) !== ui.pilotWant) toast("Le changement de pilotage n'a pas (encore) été confirmé par l'EMS.", true);
      ui.pilotWant = null;
    }
    updateCard(ui);
  }
}

async function setPilot(ui, mode) {
  if (pilotOf(ui) === mode || ui.pilotWant) return;
  ui.pilotWant = mode;
  ui.pilotAt = Date.now();
  ui.touchedAt = 0;
  updateCard(ui);
  try {
    const payload = { device: ui.c.device, pilot: mode };
    if (ui.c.control) payload.control = ui.c.control;
    const res = await postJson(`${OV.control}?action=pilot`, payload);
    toast(`${ui.c.title} : ${mode === "auto" ? "automatique" : "manuel"} demandé (#${res.id}) — l'EMS confirme en quelques secondes.`);
    pollSoon();
  } catch (err) {
    ui.pilotWant = null;
    toast(`Pilotage refusé : ${err.message}`, true);
    updateCard(ui);
  }
}

function socTarget(ui, v) {
  if (!ui.soc) return null;
  if (v > 0 && ui.socMax !== null && ui.socMax < ui.soc.max) return ui.socMax;
  if (v < 0 && ui.socMin !== null && ui.socMin > ui.soc.min) return ui.socMin;
  return null;
}

async function applyCard(ui) {
  const p = ui.p;
  const v = clampStep(ui.value, p);
  const payload = { device: ui.c.device };
  if (ui.c.control) payload.control = ui.c.control;
  if (bidir(p) && v === 0 && p.zero !== "hold") {
    payload.mode = "none";
  } else {
    payload.mode = v < 0 ? p.discharge_mode : p.charge_mode;
    payload.value = Math.abs(v);
    const t = socTarget(ui, v);
    if (t !== null) payload.target_soc = t;
  }
  ui.busy = true;
  updateCard(ui);
  try {
    const res = await postJson(`${OV.control}?action=${payload.mode === "none" ? "clear" : "set"}`, payload);
    toast(`Consigne #${res.id} envoyée — appliquée par l'EMS en ~2 s.`);
    ui.touchedAt = Date.now() - OV.touchHoldMs + 8000;    // follow the EMS again shortly
    pollSoon();
  } catch (err) {
    toast(`Consigne refusée : ${err.message}`, true);
  } finally {
    ui.busy = false;
    updateCard(ui);
  }
}

async function restoreCard(ui) {
  ui.busy = true;
  updateCard(ui);
  try {
    const payload = { device: ui.c.device };
    if (ui.c.control) payload.control = ui.c.control;
    const res = await postJson(`${OV.control}?action=clear`, payload);
    toast(`Restauration #${res.id} envoyée — l'EMS reprend la main.`);
    ui.touchedAt = 0;
    pollSoon();
  } catch (err) {
    toast(`Erreur : ${err.message}`, true);
  } finally {
    ui.busy = false;
    updateCard(ui);
  }
}

/* ============================================================
   Burst switch
   ============================================================ */

const burstKey = () => `sc-overview-burst-${st.site}`;

function loadBurstWish() {
  try { st.burst.want = localStorage.getItem(burstKey()) === "1"; } catch (e) { st.burst.want = false; }
}

function saveBurstWish() {
  try { localStorage.setItem(burstKey(), st.burst.want ? "1" : "0"); } catch (e) { /* private mode */ }
}

async function sendBurst(on) {
  st.burst.sentAt = Date.now();
  try {
    await postJson(`${OV.api}?action=burst`, { on });
  } catch (err) {
    toast(`Mode rapide : ${err.message}`, true);
  }
  renderBurst();
}

function renderBurst() {
  const b = $("ov-burst");
  const sub = $("ov-burst-sub");
  const live = st.data && st.data.live && st.data.live.active ? st.data.live : null;
  const pending = st.burst.want && !live && Date.now() - st.burst.sentAt < OV.burstGraceMs;
  const failed = st.burst.want && !live && !pending;
  setAttr(b, "aria-checked", String(!!live || pending));
  b.classList.toggle("is-pending", pending);
  b.classList.toggle("is-failed", failed);
  $("ov").classList.toggle("ov--live", !!live);
  setText(sub, live ? `${st.def.burstText} · jusqu'à ${clock(live.until)}`
    : pending ? "activation…"
    : failed ? "refusée par l'EMS (temps réel coupé ?)"
    : "rafraîchi chaque minute");
}

function maybeRenewBurst() {
  if (!st.burst.want || document.hidden) return;
  const live = st.data && st.data.live && st.data.live.active ? st.data.live : null;
  const now = Date.now();
  if (now - st.burst.sentAt < 30000) return;
  if (!live || live.until - now / 1000 < OV.renewBeforeS) sendBurst(true);
}

function toggleBurst() {
  const shown = $("ov-burst").getAttribute("aria-checked") === "true";
  st.burst.want = !shown;
  saveBurstWish();
  sendBurst(st.burst.want);
  pollSoon();
}

/* ============================================================
   Plot
   ============================================================ */

/** Raw series of today (DB buckets refined by live samples), by key. */
function mergedSeries() {
  const d = st.day;
  if (!d) return null;
  const nowS = Date.now() / 1000;
  const count = Math.max(0, Math.ceil((Math.min(nowS, d.t1) - d.t0) / d.step));
  const out = {};
  for (const [key, arr] of Object.entries(d.series || {})) {
    const a = new Array(count).fill(null);
    for (let i = 0; i < Math.min(count, arr.length); i++) a[i] = arr[i];
    out[key] = a;
  }
  const dbLen = Math.max(0, ...Object.values(d.series || {}).map((x) => x.length));
  for (const [i, acc] of st.live) {
    if (i >= count) continue;
    for (const [key, sum] of Object.entries(acc.sum)) {
      if (!out[key]) continue;
      if (i >= dbLen - 1 || out[key][i] === null) out[key][i] = sum / acc.n;
    }
  }
  return { series: out, count, t0: d.t0, t1: d.t1, step: d.step };
}

function addLiveSample() {
  const d = st.day;
  if (!d || !st.data) return;
  const nowS = st.data.now || Date.now() / 1000;
  const i = Math.floor((nowS - d.t0) / d.step);
  if (i < 0) return;
  const acc = st.live.get(i) || { sum: {}, n: 0 };
  acc.n += 1;
  for (const key of Object.keys(d.series || {})) {
    const [dev, ch] = key.split("/");
    const v = val(st.data.values, dev, ch);
    acc.sum[key] = (acc.sum[key] || 0) + (v === null ? 0 : v);
  }
  st.live.set(i, acc);
  for (const k of st.live.keys()) if (k < i - 6) st.live.delete(k);   // DB has them
}

const nowLine = {
  id: "ovNow",
  afterDatasetsDraw(chart, args, opts) {
    const x = chart.scales.x;
    const nowX = opts && opts.at;
    if (!x || nowX === undefined || nowX === null) return;
    const px = x.getPixelForValue(nowX);
    const { top, bottom, right } = chart.chartArea;
    if (px < chart.chartArea.left || px > right) return;
    const c = chart.ctx;
    c.save();
    c.fillStyle = "rgba(16,32,48,.035)";
    c.fillRect(px, top, right - px, bottom - top);
    c.strokeStyle = "rgba(11,60,93,.75)";
    c.lineWidth = 1.5;
    c.setLineDash([4, 3]);
    c.beginPath();
    c.moveTo(px, top);
    c.lineTo(px, bottom);
    c.stroke();
    c.setLineDash([]);
    c.fillStyle = "#0b3c5d";
    c.font = "600 11px " + Chart.defaults.font.family;
    const label = "maintenant";
    const flip = px + 5 + c.measureText(label).width > right;
    c.textAlign = flip ? "right" : "left";
    c.fillText(label, flip ? px - 5 : px + 5, top + 11);
    c.restore();
  },
};

function xAxis(d, mode) {
  const fast = mode === "fast";
  return {
    type: "linear",
    min: 0,
    max: d.t1 - d.t0,
    grid: { display: true, color: "rgba(16,32,48,.05)", drawTicks: false },
    border: { color: SC_CHART.gridLine },
    ticks: {
      stepSize: fast ? 60 : 7200,
      padding: 6,
      maxRotation: 0,
      autoSkip: fast,
      callback: (v) => clock(d.t0 + v),
    },
    // the fast window slides: put the ticks on whole minutes (x = seconds
    // since local midnight, so multiples of 60 are whole minutes)
    afterBuildTicks: fast ? (scale) => {
      const ticks = [];
      for (let v = Math.ceil(scale.min / 60) * 60; v <= scale.max; v += 60) ticks.push({ value: v });
      scale.ticks = ticks;
    } : undefined,
  };
}

function buildChart(mode) {
  if (typeof Chart === "undefined" || !st.day) return;
  SC_CHART.initDefaults();
  mode = mode || st.plotMode;
  st.plotMode = mode;
  const fast = mode === "fast";
  const d = st.day;
  const ctx = $("ov-chart");
  // fast mode: every EMS sample is a visible point, joined by straight segments
  const dot = (c) => (c.raw && c.raw.y ? 2.4 : 0);
  const area = (color, strength) => ({
    backgroundColor: SC_CHART.alpha(color, strength),
    borderColor: color,
    borderWidth: 1,
    pointRadius: fast ? dot : 0,
    pointBackgroundColor: color,
    pointBorderWidth: 0,
    pointHoverRadius: 3,
    cubicInterpolationMode: fast ? "default" : "monotone",
    tension: 0,
    yAxisID: "y",
    scUnit: "kW",
  });
  let datasets;
  let opts;
  if (st.def.plot === "balance") {
    // Explicit fills: each band fills down to the band below it in its own
    // stack ('-1' = previous dataset of this array), the first one to 0.
    const gen = (label, color, key, fill) => ({ label, key, stack: "gen", ...area(color, 0.82), fill, data: [] });
    const con = (label, color, key, fill) => ({ label, key, stack: "con", ...area(color, 0.5), fill, data: [] });
    datasets = [
      gen("PV", C.pv, "pv", "origin"),
      gen("Batterie (décharge)", C.battery, "batD", "-1"),
      gen("Voiture (V2G)", C.car, "carD", "-1"),
      gen("Réseau (soutirage)", C.grid, "imp", "-1"),
      con("Batterie (charge)", C.battery, "batC", "origin"),
      con("Voiture (charge)", C.car, "carC", "-1"),
      con("Réseau (injection)", C.grid, "exp", "-1"),
      Object.assign({ label: "Consommation de la maison", key: "house", stack: "line", order: -1, data: [] },
        SC_CHART.line({ color: C.ink, strong: true, unit: "kW" }),
        fast ? { pointRadius: 2.6, pointBackgroundColor: C.ink, cubicInterpolationMode: "default", tension: 0 } : {}),
    ];
    opts = SC_CHART.options({ yLabel: "kW", legend: { swatch: "box" }, stackedY: true,
      tooltip: { digits: 2, titleFor: (i) => tipTime(i) } });
  } else {
    datasets = [
      Object.assign({ label: "Batterie (+ charge / − décharge)", key: "bat", data: [] },
        SC_CHART.line({ color: C.battery, unit: "kW" }),
        { fill: { target: "origin", above: SC_CHART.alpha(C.battery, 0.35), below: SC_CHART.alpha(C.price, 0.32) },
          borderWidth: 1.4 },
        fast ? { pointRadius: 2.6, pointBackgroundColor: C.battery, cubicInterpolationMode: "default", tension: 0 } : {}),
      Object.assign({ label: "Prix d'achat (c€/kWh TVAC)", key: "price", data: [], order: -1 },
        SC_CHART.line({ color: C.hub, axis: "y2", stepped: true, unit: "c€/kWh" }), { borderWidth: 2 }),
    ];
    opts = SC_CHART.options({ yLabel: "kW", y2: true, y2Label: "c€/kWh", y2Min: null, y2Max: null,
      legend: { swatch: "line" }, tooltip: { digits: 1, titleFor: (i) => tipTime(i) } });
    opts.scales.y2.min = undefined;
    opts.scales.y2.max = undefined;
    opts.scales.y2.grace = "8%";
  }
  opts.scales.x = xAxis(d, mode);
  opts.animation = false;
  opts.normalized = true;
  opts.plugins.ovNow = { at: null };
  opts.plugins.legend.position = "top";
  opts.plugins.legend.align = "end";
  opts.layout = { padding: { top: 0, right: 4, bottom: 0, left: 0 } };
  if (st.chart) st.chart.destroy();
  st.chart = new Chart(ctx, { type: "line", data: { datasets }, options: opts, plugins: [nowLine, SC_CHART.zeroLine] });
  setText($("ov-plot-title"), fast
    ? `En direct — 10 dernières minutes, un point toutes les ${st.def.burstText.replace("toutes les ", "")}`
    : st.def.plotTitle);
}

let tipT0 = 0;
let tipXs = [];
function tipTime(i) {
  const x = tipXs[i];
  return x === undefined ? "" : clock(tipT0 + x, st.plotMode === "fast");
}

/** B49 balance bands from rows of raw values ({x, values}) — the same model
    as the diagram, for 2-min buckets and for 5-s samples alike. */
function b49Columns(rows) {
  const cols = { pv: [], batD: [], carD: [], imp: [], batC: [], carC: [], exp: [], house: [] };
  for (const r of rows) {
    const x = modelB49(r.values);
    const has = x.ac !== null && x.bat !== null;
    const push = (k, w) => cols[k].push({ x: r.x, y: has ? kw(w) : null });
    push("pv", x.pv);
    push("batD", Math.max(0, -(x.bat || 0)));
    push("carD", Math.max(0, -x.car));
    push("imp", x.grid === null ? null : Math.max(0, x.grid));
    push("batC", -Math.max(0, x.bat || 0));
    push("carC", -Math.max(0, x.car));
    push("exp", x.grid === null ? null : -Math.max(0, -x.grid));
    cols.house.push({ x: r.x, y: kw(x.house) });
  }
  return cols;
}

/** SCR and SSR over the rows of the plotted window (x in s, any spacing):
    SCR = (PV − export) / PV, SSR = (house + car − import) / (house + car).
    Each row weighs the time to the next one (gaps over 5 min count as one
    step); `label` names the window the figures belong to. */
function b49Rates(rows, step, label) {
  const e = { pv: 0, load: 0, imp: 0, exp: 0 };
  for (let i = 0; i < rows.length; i++) {
    const gap = i + 1 < rows.length ? rows[i + 1].x - rows[i].x : step;
    const h = (gap > 0 && gap <= 300 ? gap : step) / 3600;
    const x = modelB49(rows[i].values);
    if (x.ac === null || x.bat === null || x.house === null) continue;
    e.pv += (x.pv || 0) * h;
    e.load += (x.house + Math.max(0, x.car)) * h;
    e.imp += Math.max(0, x.grid) * h;
    e.exp += Math.max(0, -x.grid) * h;
  }
  const pct = (v) => (v === null ? "—" : `${num(Math.max(0, Math.min(1, v)) * 100)} %`);
  const scr = e.pv > 1 ? (e.pv - e.exp) / e.pv : null;            // Wh
  const ssr = e.load > 1 ? (e.load - e.imp) / e.load : null;
  return `SCR <b>${pct(scr)}</b> · SSR <b>${pct(ssr)}</b> ` +
    `<span class="ov-plot__win">sur la fenêtre affichée (${esc(label)})</span>`;
}

/** Buy-price step line of the day (c€/kWh), for the B52 plot. */
function pricePoints(d) {
  const t = d.tariff || { vat: 0.21, tau_vol: 91.07, lambda: 0 };
  const buy = (p) => (1 + t.lambda) * (1 + t.vat) * (p + t.tau_vol) / 10;
  const prices = d.prices || [];
  const pts = prices.map(([ts, p]) => ({ x: ts - d.t0, y: buy(p) }));
  if (prices.length) pts.push({ x: d.t1 - d.t0, y: buy(prices[prices.length - 1][1]) });
  return { pts, buy, prices };
}

/** « Mode rapide » plot: the last 10 minutes, one point per sample. */
function updateFast() {
  if (!st.chart || !st.day || st.plotMode !== "fast") return;
  const d = st.day;
  const now = Date.now() / 1000;
  const from = now - OV.fastWindowS;
  st.fast = st.fast.filter((smp) => smp.t >= from - 60);
  const first = st.fast.length ? st.fast[0].t : Infinity;
  const rows = st.fastDb.filter((smp) => smp.t >= from - 60 && smp.t < first - 2)
    .concat(st.fast)
    .map((smp) => ({ x: smp.t - d.t0, values: smp.values }));
  tipT0 = d.t0;
  tipXs = rows.map((r) => r.x);
  const by = Object.fromEntries(st.chart.data.datasets.map((x) => [x.key, x]));
  if (st.def.plot === "balance") {
    const cols = b49Columns(rows);
    for (const k of Object.keys(cols)) if (by[k]) by[k].data = cols[k];
    const shown = rows.filter((r) => r.x >= from - d.t0);
    setHtml($("ov-plot-sub"), b49Rates(shown, 5, "10 dernières minutes"));
  } else {
    by.bat.data = rows.map((r) => ({ x: r.x, y: kw(val(r.values, "sigen_b52_stack", "ess_power")) }));
    // a 10-min window may hold no 15-min slot start: give the step line its
    // value at both edges, or it would neither scale nor draw
    const { pts } = pricePoints(d);
    const lo = from - d.t0;
    const hi = now - d.t0 + 15;
    const at = (x) => { let y = null; for (const q of pts) { if (q.x <= x) y = q.y; else break; } return y; };
    const inside = pts.filter((q) => q.x > lo && q.x < hi);
    by.price.data = [{ x: lo, y: at(lo) }, ...inside, { x: hi, y: at(hi) }].filter((q) => q.y !== null);
  }
  const xs = st.chart.options.scales.x;
  xs.min = from - d.t0;
  xs.max = now - d.t0 + 15;
  st.chart.options.plugins.ovNow.at = now - d.t0;
  st.chart.update("none");
}

/** Enter / leave the fast plot as the EMS's live window opens / closes. */
async function setPlotMode(mode) {
  if (mode === st.plotMode || !st.day) return;
  if (mode === "fast") {
    st.fastDb = [];
    buildChart("fast");
    try {                                  // the stored rows as a start
      const r = await getJson(`${OV.api}?action=recent`);
      st.fastDb = (r.samples || []).map((smp) => ({ t: smp.t, values: smp.values }));
    } catch (err) { /* the live samples alone will do */ }
    updateFast();
  } else {
    st.fast = [];                          // a later fast mode asks the server again
    st.fastDb = [];
    buildChart("day");
    loadDay();                             // includes what was published meanwhile
  }
}

function kw(w) { return w === null || w === undefined || !isFinite(w) ? null : w / 1000; }

function updateChart() {
  if (!st.chart || !st.day || st.plotMode !== "day") return;
  const m = mergedSeries();
  if (!m) return;
  const half = m.step / 2;
  const xs = [];
  for (let i = 0; i < m.count; i++) xs.push(i * m.step + half);
  tipT0 = m.t0;
  tipXs = xs;
  const ds = st.chart.data.datasets;
  const by = Object.fromEntries(ds.map((x) => [x.key, x]));
  const figs = $("ov-plot-sub");
  if (st.def.plot === "balance") {
    const S = m.series;
    const rows = [];
    for (let i = 0; i < m.count; i++) {
      rows.push({ x: xs[i], values: {
        sma_b49: { ac_power: S["sma_b49/ac_power"][i], battery_power: S["sma_b49/battery_power"][i] },
        ambibox_b49: { ac_power: S["ambibox_b49/ac_power"][i], ev_connected: 1 },
        signals_b49: { house_demand_w: S["signals_b49/house_demand_w"][i] },
      } });
    }
    const cols = b49Columns(rows);
    for (const k of Object.keys(cols)) if (by[k]) by[k].data = cols[k];
    setHtml(figs, b49Rates(rows, m.step, "depuis minuit"));
  } else {
    const B = m.series["sigen_b52_stack/ess_power"] || [];
    by.bat.data = B.slice(0, m.count).map((w, i) => ({ x: xs[i], y: kw(w) }));
    const { pts, buy, prices } = pricePoints(st.day);
    by.price.data = pts;
    // the day so far: energy in and out of the battery, at what average price
    const h = m.step / 3600;
    let eIn = 0, eOut = 0, cIn = 0, cOut = 0;
    const priceAt = (sec) => {
      let p = null;
      for (const [ts, v] of prices) { if (ts <= m.t0 + sec) p = v; else break; }
      return p === null ? null : buy(p);
    };
    B.slice(0, m.count).forEach((w, i) => {
      if (w === null) return;
      const pr = priceAt(i * m.step + half);
      const k = Math.abs(w) / 1000 * h;
      if (w > 0) { eIn += k; if (pr !== null) cIn += k * pr; }
      else { eOut += k; if (pr !== null) cOut += k * pr; }
    });
    setHtml(figs, eIn > 0.1 && eOut > 0.1
      ? `achetée <b>${num(cIn / eIn, 1)}</b> · rendue <b>${num(cOut / eOut, 1)} c€/kWh</b>`
      : "");
  }
  st.chart.options.plugins.ovNow.at = Math.min(Date.now() / 1000, m.t1) - m.t0;
  st.chart.update("none");
}

/* ============================================================
   Data loading
   ============================================================ */

async function loadDay() {
  try {
    const before = st.day ? st.day.t0 : null;
    st.day = await getJson(`${OV.api}?action=day`);
    const i = Math.floor((Date.now() / 1000 - st.day.t0) / st.day.step);
    if (before !== null && before !== st.day.t0) st.live.clear();     // a new day
    for (const k of st.live.keys()) if (k < i - 1) st.live.delete(k);
    if (!st.chart || before !== st.day.t0) buildChart(st.plotMode);
    if (st.plotMode === "fast") updateFast(); else updateChart();
  } catch (err) {
    $("ov-plot-sub").textContent = `Historique du jour indisponible (${err.message}).`;
  }
}

function pollSoon() {
  clearTimeout(st.pollTimer);
  st.pollTimer = setTimeout(poll, 1500);
  setTimeout(() => { if (!st.inflight) poll(); }, 4500);
}

async function poll() {
  clearTimeout(st.pollTimer);
  if (document.hidden) return;
  if (st.inflight) return;
  st.inflight = true;
  try {
    const since = st.plotMode === "fast" && st.fast.length ? st.fast[st.fast.length - 1].t : 0;
    const data = await getJson(`${OV.api}?action=state&since=${since}`);
    st.data = data;
    st.fetchedAt = Date.now();
    st.model = st.def.model(data.values || {}, data);
    addLiveSample();
    renderScene();
    renderSide();
    renderBurst();
    maybeRenewBurst();
    const liveNow = data.live && data.live.active ? data.live : null;
    await setPlotMode(liveNow ? "fast" : "day");
    if (liveNow) {
      // the samples this window does not have yet, from the shared history
      const last = st.fast.length ? st.fast[st.fast.length - 1].t : 0;
      const fresh = (data.fast || []).filter((smp) => smp.t > last);
      if (fresh.length) {
        st.fast.push(...fresh.map((smp) => ({ t: smp.t, values: smp.values })));
        updateFast();
      }
    } else if (Date.now() - (st.chartAt || 0) >= 10000) {
      // the day plot has 2-min buckets: redrawing it every few seconds would
      // only cost CPU (a full canvas redraw of ~6 000 points)
      updateChart();
      st.chartAt = Date.now();
    }
    if (st.day && data.now >= st.day.t1) loadDay();
  } catch (err) {
    $("ov-fresh").textContent = `connexion perdue — ${err.message}`;
    $("ov").classList.add("ov--stale");
  } finally {
    st.inflight = false;
    const live = st.data && st.data.live && st.data.live.active;
    st.pollTimer = setTimeout(poll, live || (st.burst.want && Date.now() - st.burst.sentAt < OV.burstGraceMs)
      ? st.def.liveMs : OV.pollMs);
  }
}

function tickClock() {
  const now = Date.now() / 1000;
  setText($("ov-time"), clock(now, true));
  const d = st.data;
  if (!d) return;
  const stale = staleNow();
  $("ov").classList.toggle("ov--stale", stale);
  let text;
  if (d.live && d.live.active) {
    const age = Math.max(0, Math.round(now - d.live.at));
    text = `en direct · mesure il y a ${age} s`;
  } else {
    const ages = st.def.stale.map((dev) => (d.ages || {})[dev]).filter((x) => x !== undefined);
    const age = ages.length ? Math.round(Math.max(...ages) + (Date.now() - st.fetchedAt) / 1000) : null;
    text = age === null ? "pas de mesure" : `mesure il y a ${age < 120 ? age + " s" : Math.round(age / 60) + " min"}`;
  }
  setText($("ov-fresh"), text);
}

/* ============================================================
   Boot
   ============================================================ */

document.addEventListener("DOMContentLoaded", async () => {
  const path = location.pathname;
  st.site = /\/controlb52\//.test(path) ? "b52" : "b49";
  st.def = SITES[st.site];
  const def = st.def;
  $("ov").dataset.site = st.site;
  document.title = `${def.title} — vue d’ensemble Smart Campus V2G`;
  $("ov-title").textContent = def.title;
  $("ov-sub").textContent = def.sub;
  $("ov-plot-title").textContent = def.plotTitle;
  $("ov-nav").innerHTML =
    `<a href="${def.other.href}">${esc(def.other.label)}</a>` +
    `<a href="${def.controlHref}" target="_blank" rel="noopener">Contrôle détaillé ↗</a>` +
    `<a href="${def.monitoringHref}" target="_blank" rel="noopener">Monitoring ↗</a>`;

  buildScene();
  dots.canvas = $("ov-dots");
  dots.ctx = dots.canvas.getContext("2d");
  fitDots();
  if (window.ResizeObserver) new ResizeObserver(fitDots).observe(dots.canvas.parentElement);
  else window.addEventListener("resize", fitDots);
  frame();

  try {
    const cfg = await getJson(`${OV.control}?action=devices`);
    st.devices = cfg.devices || {};
  } catch (err) {
    toast(`Configuration des contrôles indisponible : ${err.message}`, true);
  }
  buildControls();

  loadBurstWish();
  $("ov-burst").addEventListener("click", toggleBurst);
  if (st.burst.want) sendBurst(true);

  await poll();
  await loadDay();
  setInterval(loadDay, OV.dayMs);
  setInterval(tickClock, 1000);
  tickClock();

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { poll(); }
  });
});
