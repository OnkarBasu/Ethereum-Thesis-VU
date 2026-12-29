/* Render smoke test: executes the dashboard's full render path in Node against
 * the real docs/data/*.json, with a minimal DOM shim, and fails if any renderer
 * throws or any panel comes back empty.
 *
 * This is not a browser -- it does not check layout, contrast or overflow. It
 * exists to catch the failure CI cannot otherwise see: a JS error that leaves
 * the published page blank while every file still returns HTTP 200.
 *
 *   node scripts/smoke_render.mjs .
 */
// Minimal DOM shim: enough to execute the dashboard's render path in Node and
// surface real runtime errors. Not a browser -- layout is not simulated.
import fs from 'fs';
import path from 'path';
import { pathToFileURL } from 'url';
const ROOT = path.resolve(process.argv[2] || '.');

class Elem {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = {}; this.style = {};
    this.dataset = {}; this._html = ''; this.textContent = '';
    this.classList = { add: () => {}, remove: () => {}, contains: () => false };
    this.className = ''; this.clientWidth = 560; this.title = '';
  }
  set innerHTML(v) { this._html = String(v); this.children = []; }
  get innerHTML() { return this._html; }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  insertAdjacentHTML(_, h) { this._html += String(h); }
  addEventListener() {}
  querySelectorAll() { return []; }
  closest() { return null; }
  getBoundingClientRect() { return { left: 0, top: 0, width: 560, height: 180 }; }
  get firstChild() { return this.children[0] || null; }
  // Recursively collect rendered HTML so the test can assert on content.
  dump() {
    return this._html + this.children.map(c => (c.dump ? c.dump() : '')).join('');
  }
  // Charts are built as SVG element trees, not innerHTML, so HTML length alone
  // reports an SVG-only panel as empty. Count built nodes as well.
  nodes() {
    return this.children.reduce((n, c) => n + 1 + (c.nodes ? c.nodes() : 0), 0);
  }
}

const registry = new Map();
globalThis.document = {
  documentElement: new Elem('html'),
  body: new Elem('body'),
  createElement: t => new Elem(t),
  createElementNS: (_, t) => new Elem(t),
  getElementById: id => {
    if (!registry.has(id)) registry.set(id, new Elem('div'));
    return registry.get(id);
  },
  addEventListener: () => {},
};
globalThis.window = { addEventListener: () => {} };
globalThis.localStorage = { getItem: () => null, setItem: () => {} };
globalThis.requestAnimationFrame = cb => cb();
globalThis.fetch = async (url) => {
  const f = path.join(ROOT, 'docs', url.split('?')[0]);
  if (!fs.existsSync(f)) return { ok: false, status: 404 };
  return { ok: true, status: 200, json: async () => JSON.parse(fs.readFileSync(f, 'utf8')) };
};
globalThis.__registry = registry;

const errs = [];
process.on('unhandledRejection', e => errs.push('unhandledRejection: ' + (e && e.stack || e)));
process.on('uncaughtException', e => errs.push('uncaughtException: ' + (e && e.stack || e)));
const warn = console.warn;
console.warn = (...a) => errs.push('console.warn: ' + a.join(' '));

try {
  await import(pathToFileURL(path.join(ROOT, 'docs/js/app.js')).href);
  await new Promise(r => setTimeout(r, 500));
} catch (e) {
  errs.push('import failed: ' + (e && e.stack || e));
}
console.warn = warn;

/* Panels that must contain something for the page to be worth publishing. */
const REQUIRED = ['statusbar', 'headline', 'kpis', 'outlook-verdicts', 'outlook-table',
                  'eda-tops', 'heatmap', 'worldmap', 'history', 'forecast-table',
                  'forecast-charts', 'drift'];

let failed = 0;
console.log('--- panels ---');
for (const id of REQUIRED) {
  const h = registry.get(id);
  const chars = h ? h.dump().length : 0;
  const nodes = h ? h.nodes() : 0;
  const ok = chars > 40 || nodes > 5;
  if (!ok) failed++;
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${id.padEnd(18)} ${String(chars).padStart(6)} chars  ${String(nodes).padStart(5)} nodes`);
}

if (errs.length) {
  console.log('--- errors ---');
  errs.forEach(e => console.log('FAIL ' + e));
  failed += errs.length;
}

console.log(failed ? `\nSMOKE TEST FAILED (${failed} problem${failed === 1 ? '' : 's'})`
                   : '\nSMOKE TEST PASSED');
process.exitCode = failed ? 1 : 0;
