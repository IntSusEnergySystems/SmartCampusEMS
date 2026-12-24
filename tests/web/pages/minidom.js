/* Just enough of a browser to run the page scripts in node and read back what
   they draw. No layout: the SVG geometry calls return fixed numbers. */
"use strict";

const VOID = new Set(["meta", "link", "img", "br", "input", "hr"]);
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', "#39": "'" };
const decode = (s) => s.replace(/&(amp|lt|gt|quot|#39);/g, (_, e) => ENTITIES[e]);
const encode = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

class Style {
  setProperty(k, v) { this[k] = v; }
  toString() {
    return Object.entries(this).filter(([, v]) => v !== "").map(([k, v]) => `${k}:${v}`).join(";");
  }
}

class Node {
  constructor(tag, doc) {
    this.localName = tag;
    this.tagName = tag;
    this.ownerDocument = doc;
    this.attrs = {};
    this.childNodes = [];
    this.parentElement = null;
    this.style = new Style();
    this.listeners = {};
    this.clientWidth = 1700;
    this.clientHeight = 560;
    const self = this;
    this.dataset = new Proxy({}, {
      get: (_, k) => self.attrs["data-" + String(k)],
      set: (_, k, v) => { self.attrs["data-" + String(k)] = String(v); return true; },
    });
    this.classList = {
      list: () => (self.attrs.class || "").split(/\s+/).filter(Boolean),
      contains: (c) => self.classList.list().includes(c),
      toggle(c, on) {
        const had = this.contains(c);
        const want = on === undefined ? !had : !!on;
        if (want && !had) self.attrs.class = [...this.list(), c].join(" ");
        if (!want && had) self.attrs.class = this.list().filter((x) => x !== c).join(" ");
        return want;
      },
      add(c) { this.toggle(c, true); },
      remove(c) { this.toggle(c, false); },
    };
  }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = v; }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = v; }
  get children() { return this.childNodes.filter((n) => n instanceof Node); }
  get firstElementChild() { return this.children[0] || null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(k, f) { (this.listeners[k] || (this.listeners[k] = [])).push(f); }
  appendChild(n) { n.parentElement = this; this.childNodes.push(n); return n; }
  insertBefore(n, before) {
    n.remove();
    n.parentElement = this;
    this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, n);
    return n;
  }
  contains(n) { return n === this || descendants(this).includes(n); }
  focus() {}
  append(...ns) { ns.forEach((n) => this.appendChild(n)); }
  remove() {
    const p = this.parentElement;
    if (p) p.childNodes = p.childNodes.filter((n) => n !== this);
  }
  replaceWith(n) {
    const p = this.parentElement;
    p.childNodes[p.childNodes.indexOf(this)] = n;
    n.parentElement = p;
  }
  get textContent() { return this.childNodes.map((n) => (n instanceof Node ? n.textContent : n)).join(""); }
  set textContent(v) { this.childNodes = v === "" ? [] : [String(v)]; }
  get innerHTML() { return this.childNodes.map((n) => (n instanceof Node ? n.outerHTML : encode(n))).join(""); }
  set innerHTML(html) { this.childNodes = []; parse(html, this); }
  get outerHTML() { return serialize(this); }
  set outerHTML(html) {
    const box = new Node("div", this.ownerDocument);
    box.innerHTML = html;
    this.replaceWith(box.firstElementChild);
  }
  querySelectorAll(sel) {
    return sel.split(",").flatMap((s) => {
      let from = [this];
      for (const step of s.trim().split(/\s+/)) {
        from = [...new Set(from.flatMap((n) => descendants(n)).filter((n) => matches(n, step)))];
      }
      return from;
    });
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getTotalLength() { return 100; }
  getPointAtLength(l) { return { x: l, y: 2 * l }; }
  getBBox() { return { x: 0, y: 0, width: 100, height: 100 }; }
  getContext() { return new Proxy({}, { get: () => () => ({ width: 10 }), set: () => true }); }
}

const descendants = (n) => n.children.flatMap((c) => [c, ...descendants(c)]);

function matches(n, step) {
  const m = /^([a-z0-9]*)((?:[.#][\w-]+|\[[^\]]+\])*)$/i.exec(step);
  if (!m) throw new Error(`minidom: selector not supported: ${step}`);
  if (m[1] && n.localName !== m[1]) return false;
  return (m[2].match(/[.#][\w-]+|\[[^\]]+\]/g) || []).every((p) => {
    if (p[0] === ".") return n.classList.contains(p.slice(1));
    if (p[0] === "#") return n.id === p.slice(1);
    const [, k, v] = /^\[([\w-]+)(?:="([^"]*)")?\]$/.exec(p);
    return k in n.attrs && (v === undefined || n.attrs[k] === v);
  });
}

function parse(html, root) {
  let at = root;
  const re = /<!--[\s\S]*?-->|<!doctype[^>]*>|<(\/?)([a-zA-Z][\w-]*)((?:"[^"]*"|'[^']*'|[^>"'])*)>|([^<]+)/gi;
  for (const m of String(html).matchAll(re)) {
    if (m[4] !== undefined) { if (m[4].trim()) at.childNodes.push(decode(m[4].replace(/\s+/g, " "))); continue; }
    if (!m[2]) continue;
    const tag = m[2];
    if (m[1]) {
      while (at !== root && at.localName !== tag) at = at.parentElement;
      if (at !== root) at = at.parentElement;
      continue;
    }
    const n = new Node(tag, root.ownerDocument);
    for (const a of m[3].matchAll(/([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'/]+)))?/g)) {
      const v = decode(a[2] ?? a[3] ?? a[4] ?? "");
      if (a[1] === "style") v.split(";").filter(Boolean).forEach((d) => { const i = d.indexOf(":"); n.style[d.slice(0, i).trim()] = d.slice(i + 1).trim(); });
      else n.attrs[a[1]] = v;
    }
    at.appendChild(n);
    if (!VOID.has(tag) && !/\/\s*$/.test(m[3])) at = n;
  }
}

/** One element per line, attributes sorted, the live form properties included. */
function serialize(n, pad = "") {
  const attrs = { ...n.attrs };
  if (n.style.toString()) attrs.style = n.style.toString();
  if (n.hidden === false) delete attrs.hidden;
  for (const k of ["disabled", "readOnly", "hidden", "checked"]) if (n[k]) attrs["." + k] = "1";
  for (const k of ["value", "min", "max", "step", "type", "title", "href"]) if (n[k] !== undefined) attrs["." + k] = n[k];
  const head = Object.keys(attrs).sort().map((k) => ` ${k}="${encode(attrs[k])}"`).join("");
  const kids = n.childNodes.map((c) => (c instanceof Node ? serialize(c, pad + " ") : `${pad} ${encode(c)}\n`)).join("");
  return kids ? `${pad}<${n.localName}${head}>\n${kids}` : `${pad}<${n.localName}${head}/>\n`;
}

function makeDocument(html) {
  const doc = new Node("#document", null);
  doc.ownerDocument = doc;
  doc.innerHTML = html;
  doc.hidden = false;
  doc.activeElement = null;
  doc.createElement = (t) => new Node(t, doc);
  doc.createElementNS = (_, t) => new Node(t, doc);
  doc.getElementById = (id) => descendants(doc).find((n) => n.id === id) || null;
  doc.body = doc.querySelector("body") || doc;
  doc.head = doc.querySelector("head") || doc;
  return doc;
}

module.exports = { Node, makeDocument, serialize };
