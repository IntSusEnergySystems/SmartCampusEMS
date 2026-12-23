/* node formulas.js <cases.json>: [{overview, values, data}] → [{model, flows, text} | {error}]
   buildSite() of web/assets/js/ems-overview.js, without its page. */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "../../../web/assets/js/ems-overview.js"), "utf8");
const ctx = vm.createContext({ document: { addEventListener() {} }, location: { search: "" }, window: {}, URLSearchParams });
vm.runInContext(src + "\nthis.buildSite = buildSite;", ctx);
const out = JSON.parse(fs.readFileSync(process.argv[2], "utf8")).map((c) => {
  try {
    const def = ctx.buildSite(c.overview);
    const m = def.model(c.values || {}, c.data || {});
    return { model: m, flows: def.flows(m), text: def.nodeText(m, c.data || {}), totals: def.totals(c.values || {}) };
  } catch (e) { return { error: e.message }; }
});
process.stdout.write(JSON.stringify(out));
