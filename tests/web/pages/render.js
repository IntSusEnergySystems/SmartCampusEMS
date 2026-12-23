/* Runs a page of web/ in node and returns what it shows.
     node render.js overview  <root> <scenarios.json>   → {name: {page, charts}}
     node render.js monitoring <root> <layout.json|->   → the dashboards the page uses
   <root> is a checkout: its HTML, its scripts. The server's answers come from
   the scenarios file, so nothing here needs a server or a database. */
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { makeDocument, serialize } = require("./minidom.js");

/** Chart.js's tree of defaults: any path can be written. */
const settings = () => new Proxy({}, { get: (t, k) => (k in t ? t[k] : (t[k] = settings())) });

const plain = (o) => JSON.parse(JSON.stringify(o, (k, v) => (typeof v === "function" ? "(function)" : v)));

function browser({ html, url, now, answer }) {
  const document = makeDocument(html);
  const charts = [];
  class Chart {
    constructor(ctx, cfg) { Object.assign(this, { canvas: ctx }, cfg); charts.push(this); }
    update() {}
    destroy() { charts.splice(charts.indexOf(this), 1); }
  }
  Chart.defaults = settings();
  const RealDate = Date;
  class FixedDate extends RealDate {
    constructor(...a) { if (a.length) super(...a); else super(now * 1000); }
    static now() { return now * 1000; }
  }
  const location = new URL(url, "http://ems.test");
  const timers = [];
  const ctx = {
    document, Chart, console, URLSearchParams, URL, Date: FixedDate,
    location, history: { replaceState: (a, b, u) => { location.hash = u; } },
    localStorage: { getItem: () => null, setItem() {} },
    Path2D: class {}, requestAnimationFrame() {}, getComputedStyle: () => ({ fontFamily: "sans" }),
    setTimeout: (f, ms) => timers.push(ms), clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    fetch: async (u) => {
      const q = new URL(u, location);
      const body = answer(q);
      return { ok: body !== undefined, status: body === undefined ? 404 : 200, json: async () => body };
    },
    addEventListener() {},
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  return { ctx: vm.createContext(ctx), document, charts, timers };
}

async function boot(b, root, scripts) {
  for (const s of scripts) vm.runInContext(fs.readFileSync(path.join(root, "web/assets/js", s), "utf8"), b.ctx, { filename: s });
  for (const f of b.document.listeners.DOMContentLoaded || []) await f();
  for (let i = 0; i < 50; i++) await new Promise((r) => setImmediate(r));
}

async function overview(root, scenarios) {
  const html = fs.readFileSync(path.join(root, "web/control/overview.html"), "utf8");
  const out = {};
  for (const s of scenarios) {
    const b = browser({ html, url: `/control${s.site}/overview.html`, now: s.now,
                        answer: (q) => s.answers[q.searchParams.get("action")] });
    await boot(b, root, ["chart-theme.js", "ems-overview.js"]);
    out[s.name] = {
      title: b.document.title,
      page: serialize(b.document.getElementById("ov")).split("\n").filter(Boolean),
      toast: b.document.getElementById("ov-toast").textContent,
      timers: b.timers,
      charts: b.charts.map((c) => plain({ data: c.data, options: c.options })),
    };
  }
  return out;
}

async function monitoring(root, layout) {
  const html = fs.readFileSync(path.join(root, "web/monitoring/index.html"), "utf8");
  const b = browser({ html, url: "/monitoring/", now: 1766500000,
                      answer: (q) => (q.searchParams.get("action") === "layout" ? layout : { available: false }) });
  await boot(b, root, ["chart-theme.js", "monitoring.js"]);
  return {
    dashboards: plain(vm.runInContext("({siteLabels: MONITORING.siteLabels, pages: MONITORING.pages})", b.ctx)),
    nav: serialize(b.document.getElementById("monitoring-nav")).split("\n").filter(Boolean),
    stats: vm.runInContext("MONITORING.pages.flatMap(p => p.widgets).filter(w => w.type === 'battery_stats')" +
                           ".map(renderBatteryStatsPlaceholder)", b.ctx).map((h) => h.replace(/\s+/g, " ").replace(/&#39;/g, "'")),
  };
}

const [what, root, file] = process.argv.slice(2);
const input = file && file !== "-" ? JSON.parse(fs.readFileSync(file, "utf8")) : undefined;
({ overview, monitoring })[what](root, input).then(
  (r) => process.stdout.write(JSON.stringify(r, null, 1) + "\n"),
  (e) => { console.error(e); process.exit(1); });
