/* ============================================================
   Smart Campus V2G — site strategy editor (/control/script.html)
   ------------------------------------------------------------
   ONE IDEA: edit the Python file the EMS actually runs, and see
   immediately whether it compiled.

   Who owns what
     The EMS host (the Pi) is the authority — what runs is
     EMS/data/strategy.<site>.py over there. This page stores
     versions server-side (ems_scripts) and pushes them through
     the SAME ems_commands queue as every setpoint: the Pi
     compiles the file before installing it and answers in the
     command's `result`, which is what the console shows.

   Deliberately lightweight
     A plain <textarea> with a line-number gutter — no editor
     library, no bundler, nothing loaded from a CDN. The part
     that actually saves time is the components palette on the
     right: it is built from the real device registry and the
     live telemetry channels, and inserts the exact accessor at
     the cursor. Type in its search box and press Enter to insert
     the first match — that is the autocompletion.

   Polling
     The strategy status (state, sha, logs, conflicts) rides the
     setpoint mirror the EMS republishes at least every 30 s, so
     the console refreshes on its own with a single cheap SELECT
     and no command round-trip. Full documentation:
     docs/ems_strategy.md.
   ============================================================ */

"use strict";

const SCRIPT_UI = {
  api: "script-api.php",
  stateMs: 10000,       // mirror poll while the page is visible
  commandMs: 1000,      // polling one queued command (save / pull / reload)
  commandTimeoutMs: 30000,
  tab: "    ",
};

const el = (id) => document.getElementById(id);

const S = {
  site: "",
  components: [],
  strategy: null,
  version: null,
  loaded: "",          // last text known to be in sync with the server
  busy: false,
  timer: null,
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

async function getJson(url) {
  const res = await fetch(url, { credentials: "same-origin" });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || body.ok === false) {
    throw new Error(body.error || `HTTP ${res.status}`);
  }
  return body;
}

async function postJson(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest" },
    body: JSON.stringify(payload || {}),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok || body.ok === false) {
    throw new Error(body.error || `HTTP ${res.status}`);
  }
  return body;
}

function setStatus(msg, cls) {
  const box = el("save-status");
  box.textContent = msg || "";
  // `.ok` / `.err` modifiers come from ems-control.css (shared with /control/).
  box.className = `ems-status${cls ? " " + cls : ""}`;
}

function localTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("fr-BE", {
      timeZone: "Europe/Brussels", dateStyle: "short", timeStyle: "medium",
    });
  } catch (err) {
    return iso;
  }
}

/* ---------------- editor ---------------- */

function renderGutter() {
  const code = el("code");
  const lines = code.value.split("\n").length;
  const gutter = el("gutter");
  if (gutter.childElementCount !== lines) {
    let html = "";
    for (let i = 1; i <= lines; i++) html += `<span>${i}</span>`;
    gutter.innerHTML = html;
  }
  gutter.scrollTop = code.scrollTop;
}

/** Insert text at the caret, keeping undo history where the browser allows. */
function insertAtCursor(text) {
  const code = el("code");
  code.focus();
  const start = code.selectionStart;
  const end = code.selectionEnd;
  if (!document.execCommand || !document.execCommand("insertText", false, text)) {
    code.value = code.value.slice(0, start) + text + code.value.slice(end);
    code.selectionStart = code.selectionEnd = start + text.length;
  }
  renderGutter();
}

/** Mark the line a Python error points at (« ligne 12 » in the EMS reply). */
function gotoLine(line) {
  const code = el("code");
  const lines = code.value.split("\n");
  if (line < 1 || line > lines.length) return;
  let pos = 0;
  for (let i = 0; i < line - 1; i++) pos += lines[i].length + 1;
  code.focus();
  code.setSelectionRange(pos, pos + lines[line - 1].length);
  // Rough scroll: put the target line near the top of the viewport.
  const lineHeight = code.scrollHeight / Math.max(1, lines.length);
  code.scrollTop = Math.max(0, (line - 3) * lineHeight);
  renderGutter();
}

function dirty() {
  return el("code").value !== S.loaded;
}

/* ---------------- components palette ---------------- */

function paletteEntries() {
  const q = el("palette-search").value.trim().toLowerCase();
  const out = [];
  for (const dev of S.components) {
    const items = [];
    for (const c of dev.controls || []) {
      const bounds = c.min !== null && c.max !== null && c.unit
        ? `${c.min}…${c.max} ${c.unit}` : "";
      items.push({
        kind: "control",
        label: c.label || c.id || dev.device,
        meta: [c.pilot === "auto" ? "automatique" : "manuel", bounds].filter(Boolean).join(" · "),
        snippet: c.snippet,
        hay: `${dev.device} ${c.id} ${c.label} ${c.snippet}`.toLowerCase(),
      });
    }
    for (const ch of dev.channels || []) {
      items.push({
        kind: "channel",
        label: ch.channel,
        meta: ch.label || "",
        snippet: ch.snippet,
        hay: `${dev.device} ${ch.channel} ${ch.label}`.toLowerCase(),
      });
    }
    const kept = q ? items.filter((i) => i.hay.indexOf(q) !== -1) : items;
    if (kept.length) out.push({ device: dev.device, label: dev.label, items: kept });
  }
  return out;
}

function renderPalette() {
  const box = el("palette");
  const groups = paletteEntries();
  if (!groups.length) {
    box.innerHTML = '<p class="placeholder">Aucun composant.</p>';
    return;
  }
  box.innerHTML = groups.map((g) => `
    <div class="scr-group">
      <h3 title="${esc(g.device)}">${esc(g.label || g.device)}</h3>
      ${g.items.map((i) => `
        <button type="button" class="scr-item scr-item--${i.kind}"
          data-snippet="${esc(i.snippet)}" title="${esc(i.snippet)}">
          <span class="scr-item__name">${esc(i.label)}</span>
          ${i.meta ? `<span class="scr-item__meta">${esc(i.meta)}</span>` : ""}
        </button>`).join("")}
    </div>`).join("");
  for (const btn of box.querySelectorAll(".scr-item")) {
    btn.addEventListener("click", () => insertAtCursor(btn.dataset.snippet));
  }
}

/* ---------------- status / console ---------------- */

const STATE_LABEL = {
  ok: "en marche",
  error: "en erreur",
  suspended: "suspendue",
  missing: "aucun script",
  disabled: "désactivée",
};

function renderMeta() {
  const box = el("script-meta");
  const st = S.strategy;
  const parts = [];
  if (st) {
    const label = STATE_LABEL[st.state] || st.state;
    parts.push(`<span class="scr-state scr-state--${esc(st.state)}">${esc(label)}</span>`);
    if (st.sha) parts.push(`<span>version <code>${esc(String(st.sha).slice(0, 8))}</code></span>`);
    if (st.interval_s) parts.push(`<span>cycle ${esc(st.interval_s)} s</span>`);
    parts.push(`<span>${esc(st.auto_count || 0)} contrôle(s) en automatique</span>`);
  }
  parts.push('<a href="./">← Contrôle</a>');
  box.innerHTML = parts.map((p) => `<span>${p}</span>`).join("");

  const alert = el("script-alert");
  const problems = [];
  if (st && st.state === "suspended") {
    problems.push("La stratégie est <strong>suspendue</strong> après plusieurs échecs : "
      + "tous les contrôles automatiques ont été relâchés. Corrigez le script puis "
      + "« Enregistrer », ou cliquez « Relancer ».");
  }
  for (const c of (st && st.conflicts) || []) {
    problems.push("Consigne ignorée — " + esc(c));
  }
  alert.hidden = !problems.length;
  alert.innerHTML = problems.map((p) => `<span>⚠ ${p}</span>`).join("<br />");
}

function renderConsole() {
  const box = el("console");
  const st = S.strategy;
  if (!st) {
    box.textContent = "La stratégie est désactivée sur l'EMS "
      + "(strategy.enabled dans EMS/config/config.yaml).";
    return;
  }
  const lines = [];
  if (st.last_error) {
    lines.push("── dernière erreur ──");
    lines.push(String(st.last_error).trimEnd());
    lines.push("");
  }
  for (const entry of st.logs || []) {
    const level = entry.level && entry.level !== "info" ? ` [${entry.level}]` : "";
    lines.push(`${entry.ts}${level}  ${entry.msg}`);
  }
  if (!lines.length) lines.push("(aucune ligne — le script n'a rien journalisé)");
  box.textContent = lines.join("\n");
  box.scrollTop = box.scrollHeight;

  const sub = el("console-sub");
  const bits = [];
  // The EMS reports naive site-local stamps ("2026-08-26T14:31:02"); only the
  // clock time is interesting here, the date is today by construction.
  if (st.last_run) bits.push(`dernier cycle ${String(st.last_run).split("T").pop()}`);
  if (st.duration_ms) bits.push(`${st.duration_ms} ms`);
  if (st.cycles) bits.push(`${st.cycles} cycles`);
  if (st.prices && st.prices.enabled) {
    bits.push(st.prices.slots
      ? `prix : ${st.prices.slots} créneaux (${st.prices.source})`
      : `prix : indisponibles${st.prices.error ? " — " + st.prices.error : ""}`);
  }
  sub.textContent = bits.join(" · ") || "journal du script sur l'EMS";

  // A compile error names a line: make it clickable.
  const m = /ligne\s+(\d+)/.exec(st.last_error || "");
  box.classList.toggle("scr-console--error", !!st.last_error);
  box.onclick = m ? () => gotoLine(parseInt(m[1], 10)) : null;
}

/* ---------------- server round-trips ---------------- */

async function loadState(first) {
  let data;
  try {
    // The script body is only fetched on the first load; the 10 s status poll
    // would otherwise re-download the whole file to redraw a chip.
    data = await getJson(`${SCRIPT_UI.api}?action=state${first ? "&body=1" : ""}`);
  } catch (err) {
    setStatus(`État indisponible : ${err.message}`, "err");
    return;
  }
  S.strategy = data.strategy || null;
  S.components = data.components || [];
  S.site = data.site || S.site;
  // Site chrome, exactly like ems-control.js: one codebase serves
  // /controlb49/script.html and /controlb52/script.html.
  if (data.site) {
    const title = `Stratégie du site — ${String(data.site).toUpperCase()}`;
    document.title = `${title} — Contrôle EMS`;
    const h1 = el("scr-page-title");
    if (h1) h1.textContent = title;
    const file = el("scr-file");
    if (file) file.textContent = `strategy.${data.site}.py`;
  }
  renderMeta();
  renderConsole();
  renderPalette();

  if (first) {
    if (!data.available) {
      setStatus(data.reason || "stratégie désactivée sur l'EMS", "err");
    }
    const body = (data.version && data.version.body) || "";
    el("code").value = body;
    S.loaded = body;
    S.version = data.version;
    renderGutter();
    if (!body) {
      setStatus("Aucune version enregistrée ici — utilisez « Relire depuis l'EMS » "
        + "pour récupérer le script en place.", "");
    }
    loadVersions();
  }
}

async function loadVersions() {
  let data;
  try {
    data = await getJson(`${SCRIPT_UI.api}?action=versions`);
  } catch (err) {
    return;
  }
  const sel = el("versions");
  const opts = ['<option value="">Versions…</option>'];
  for (const v of data.versions || []) {
    const when = localTime(v.created_at);
    const tag = v.origin === "ems" ? "EMS" : (v.status || "");
    opts.push(`<option value="${v.id}">${esc(when)} · ${esc(v.sha256.slice(0, 8))}`
      + `${tag ? " · " + esc(tag) : ""}</option>`);
  }
  sel.innerHTML = opts.join("");
}

/** Poll one queued command until the EMS answers (or we give up). */
async function awaitCommand(id, label) {
  const started = Date.now();
  for (;;) {
    await new Promise((r) => setTimeout(r, SCRIPT_UI.commandMs));
    let row;
    try {
      row = await getJson(`${SCRIPT_UI.api}?action=command&id=${id}`);
    } catch (err) {
      throw new Error(`${label} : ${err.message}`);
    }
    if (row.status === "done" || row.status === "failed") return row;
    if (Date.now() - started > SCRIPT_UI.commandTimeoutMs) {
      throw new Error(`${label} : l'EMS n'a pas répondu (commande #${id} ${row.status}). `
        + "Le collecteur tourne-t-il ?");
    }
  }
}

async function withBusy(label, fn) {
  if (S.busy) return;
  S.busy = true;
  document.body.classList.add("is-busy");
  setStatus(`${label}…`, "");
  try {
    await fn();
  } catch (err) {
    setStatus(err.message, "err");
  } finally {
    S.busy = false;
    document.body.classList.remove("is-busy");
  }
}

function save() {
  const body = el("code").value;
  return withBusy("Enregistrement", async () => {
    const res = await postJson(`${SCRIPT_UI.api}?action=save`, { body });
    const row = await awaitCommand(res.command_id, "Enregistrement");
    if (row.status === "failed") {
      setStatus(row.result || "refusé par l'EMS", "err");
      const m = /ligne\s+(\d+)/.exec(row.result || "");
      if (m) gotoLine(parseInt(m[1], 10));
      await loadState(false);
      return;
    }
    S.loaded = body;
    setStatus(`Installé sur l'EMS — ${row.result || "ok"}`, "ok");
    await loadState(false);
    loadVersions();
  });
}

function pull() {
  return withBusy("Lecture du script sur l'EMS", async () => {
    if (dirty() && !window.confirm(
      "Les modifications non enregistrées seront perdues. Continuer ?")) {
      setStatus("");
      return;
    }
    const res = await postJson(`${SCRIPT_UI.api}?action=pull`, {});
    const row = await awaitCommand(res.command_id, "Lecture");
    if (row.status === "failed") {
      setStatus(row.result || "l'EMS n'a pas pu lire son script", "err");
      return;
    }
    const imported = await postJson(`${SCRIPT_UI.api}?action=import`,
      { command_id: res.command_id });
    el("code").value = imported.body;
    S.loaded = imported.body;
    renderGutter();
    setStatus("Script récupéré depuis l'EMS.", "ok");
    loadVersions();
  });
}

function reload() {
  return withBusy("Relance", async () => {
    const res = await postJson(`${SCRIPT_UI.api}?action=reload`, {});
    const row = await awaitCommand(res.command_id, "Relance");
    setStatus(row.result || (row.status === "done" ? "rechargé" : "échec"),
      row.status === "done" ? "ok" : "err");
    await loadState(false);
  });
}

async function restoreVersion(id) {
  if (!id) return;
  if (dirty() && !window.confirm(
    "Les modifications non enregistrées seront perdues. Continuer ?")) {
    el("versions").value = "";
    return;
  }
  try {
    const v = await getJson(`${SCRIPT_UI.api}?action=version&id=${id}`);
    el("code").value = v.body;
    renderGutter();
    setStatus("Version chargée dans l'éditeur — « Enregistrer » pour l'envoyer à l'EMS.", "");
  } catch (err) {
    setStatus(err.message, "err");
  }
  el("versions").value = "";
}

/* ---------------- wiring ---------------- */

document.addEventListener("DOMContentLoaded", async () => {
  const code = el("code");

  code.addEventListener("input", renderGutter);
  code.addEventListener("scroll", () => { el("gutter").scrollTop = code.scrollTop; });
  code.addEventListener("keydown", (ev) => {
    if (ev.key === "Tab") {
      ev.preventDefault();
      insertAtCursor(SCRIPT_UI.tab);
    } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      save();
    }
  });

  el("btn-save").addEventListener("click", save);
  el("btn-pull").addEventListener("click", pull);
  el("btn-reload").addEventListener("click", reload);
  el("versions").addEventListener("change", (ev) => restoreVersion(ev.target.value));

  const search = el("palette-search");
  search.addEventListener("input", renderPalette);
  search.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    const first = el("palette").querySelector(".scr-item");
    if (first) insertAtCursor(first.dataset.snippet);
  });

  window.addEventListener("beforeunload", (ev) => {
    if (!dirty()) return;
    ev.preventDefault();
    ev.returnValue = "";
  });

  await loadState(true);
  S.timer = setInterval(() => {
    if (!document.hidden && !S.busy) loadState(false);
  }, SCRIPT_UI.stateMs);
});
