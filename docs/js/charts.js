/* ------------------------------------------------------------------
   Minimal SVG chart helpers. No dependencies, no build step.

   Conventions enforced here so individual call sites cannot break them:
     * one y-axis per chart, never two
     * 2px lines, >=8px markers, 4px rounded bar ends at the baseline
     * recessive grid, secondary-ink axis labels
     * a hover layer on every plotted form
   ------------------------------------------------------------------ */
const NS = 'http://www.w3.org/2000/svg';

export const SERIES = ['var(--series-1)','var(--series-2)','var(--series-3)','var(--series-4)'];
// Five categorical slots, fixed order, for part-to-whole and share trends.
export const CAT = ['var(--series-1)','var(--series-2)','var(--series-3)',
                    'var(--series-4)','var(--series-5)'];

function esc(t) {
  return String(t).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

export function el(tag, attrs = {}, parent = null) {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) n.setAttribute(k, v);
  }
  if (parent) parent.appendChild(n);
  return n;
}

export function fmt(v, digits = 4) {
  if (v === null || v === undefined || Number.isNaN(v)) return '--';
  const a = Math.abs(v);
  if (a >= 1000) return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
  if (a >= 100)  return v.toFixed(1);
  if (a >= 10)   return v.toFixed(2);
  return v.toFixed(digits);
}

export function pct(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return '--';
  return (v > 0 ? '+' : '') + v.toFixed(digits) + '%';
}

/* ---------------- tooltip singleton ---------------- */
let tipEl = null;
function tip() {
  if (!tipEl) {
    tipEl = document.createElement('div');
    tipEl.className = 'tooltip';
    document.body.appendChild(tipEl);
  }
  return tipEl;
}
export function showTip(html, evt) {
  const t = tip();
  t.innerHTML = html;
  t.classList.add('on');
  const pad = 14;
  let x = evt.clientX + pad, y = evt.clientY + pad;
  const r = t.getBoundingClientRect();
  if (x + r.width > window.innerWidth - 8) x = evt.clientX - r.width - pad;
  if (y + r.height > window.innerHeight - 8) y = evt.clientY - r.height - pad;
  t.style.left = x + 'px';
  t.style.top = y + 'px';
}
export function hideTip() { if (tipEl) tipEl.classList.remove('on'); }

/* ---------------- scales ---------------- */
function niceTicks(lo, hi, count = 4) {
  if (lo === hi) { const p = Math.abs(lo) * 0.1 || 1; lo -= p; hi += p; }
  const span = hi - lo;
  const raw = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const norm = raw / mag;
  const step = (norm >= 7.5 ? 10 : norm >= 3 ? 5 : norm >= 1.5 ? 2 : 1) * mag;
  const start = Math.ceil(lo / step) * step;
  const out = [];
  for (let v = start; v <= hi + step * 1e-9; v += step) out.push(v);
  return out;
}

/* ---------------- sparkline ---------------- */
export function sparkline(values, w = 150, h = 30, color = 'var(--series-1)') {
  const svg = el('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`,
                          'aria-hidden': 'true', class: 'spark' });
  const v = values.filter(x => x !== null && !Number.isNaN(x));
  if (v.length < 2) return svg;
  const lo = Math.min(...v), hi = Math.max(...v);
  const span = hi - lo || 1;
  const x = i => (i / (values.length - 1)) * w;
  const y = d => h - 2 - ((d - lo) / span) * (h - 4);
  let d = '';
  values.forEach((d0, i) => {
    if (d0 === null || Number.isNaN(d0)) return;
    d += (d ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(d0).toFixed(1);
  });
  el('path', { d, fill: 'none', stroke: color, 'stroke-width': 2,
               'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, svg);
  const last = values[values.length - 1];
  if (last !== null && !Number.isNaN(last)) {
    el('circle', { cx: w, cy: y(last), r: 2.5, fill: color }, svg);
  }
  return svg;
}

/* ---------------- line chart ----------------
   series: [{name, color, values:[number|null], dashed?:bool}]
   Direct end-labels satisfy the relief rule for light mode.
--------------------------------------------- */
export function lineChart(mount, { dates, series, height = 180,
                                   yLabel = '', valueDigits = 4,
                                   directLabels = true, markerIdx = null,
                                   vlineIdx = null, vlineLabel = '',
                                   valueSuffix = '', refLine = null,
                                   ribbon = null }) {
  mount.innerHTML = '';
  const W = mount.clientWidth || 560;
  const padL = 46, padR = directLabels ? 60 : 14, padT = 10, padB = 22;
  const H = height, iw = W - padL - padR, ih = H - padT - padB;

  const all = series.flatMap(s => s.values).filter(v => v !== null && !Number.isNaN(v));
  if (!all.length) { mount.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  if (ribbon) {
    for (const v of [...(ribbon.lo || []), ...(ribbon.hi || [])]) {
      if (v !== null && !Number.isNaN(v)) all.push(v);
    }
  }
  if (refLine) all.push(refLine.value);
  let lo = Math.min(...all), hi = Math.max(...all);
  const ticks = niceTicks(lo, hi, 4);
  lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
  const span = hi - lo || 1;

  const n = dates.length;
  const X = i => padL + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const Y = v => padT + ih - ((v - lo) / span) * ih;

  const svg = el('svg', { width: '100%', height: H, viewBox: `0 0 ${W} ${H}`,
                          role: 'img' }, mount);

  ticks.forEach(t => {
    el('line', { x1: padL, x2: padL + iw, y1: Y(t), y2: Y(t), class: 'gridline' }, svg);
    const tx = el('text', { x: padL - 7, y: Y(t) + 3.5, 'text-anchor': 'end' }, svg);
    tx.textContent = fmt(t, valueDigits <= 2 ? 1 : 3) + valueSuffix;
  });
  el('line', { x1: padL, x2: padL + iw, y1: padT + ih, y2: padT + ih, class: 'axisline' }, svg);

  const nLab = Math.min(4, n);
  for (let k = 0; k < nLab; k++) {
    const i = Math.round((k / Math.max(nLab - 1, 1)) * (n - 1));
    const tx = el('text', { x: X(i), y: H - 5,
      'text-anchor': k === 0 ? 'start' : k === nLab - 1 ? 'end' : 'middle' }, svg);
    tx.textContent = String(dates[i]).slice(2);
  }

  // Regime boundary: a break in how the data was collected, drawn before the
  // series so it reads as background, not as another line of data.
  if (vlineIdx !== null && vlineIdx > 0 && vlineIdx < n) {
    el('line', { x1: X(vlineIdx), x2: X(vlineIdx), y1: padT, y2: padT + ih,
                 stroke: 'var(--axis)', 'stroke-width': 1.5,
                 'stroke-dasharray': '4 3' }, svg);
    if (vlineLabel) {
      // Near the right edge the label goes on the left of the line.
      const right = X(vlineIdx) > padL + iw * 0.8;
      const t = el('text', { x: X(vlineIdx) + (right ? -4 : 4), y: padT + 9,
                             'font-size': 9.5,
                             'text-anchor': right ? 'end' : 'start' }, svg);
      t.textContent = vlineLabel;
    }
  }

  // Reference line: 1.5px dashed, secondary ink, full plot width, under the
  // data lines, ending in its name and number.
  if (refLine) {
    el('line', { x1: padL, x2: padL + iw, y1: Y(refLine.value), y2: Y(refLine.value),
                 stroke: 'var(--text-secondary)', 'stroke-width': 1.5,
                 'stroke-dasharray': '6 4' }, svg);
    const t = el('text', { x: padL + iw * (refLine.labelAt ?? 0.5), y: Y(refLine.value) - 5,
                           'text-anchor': 'middle' }, svg);
    t.textContent = refLine.label;
  }

  // Uncertainty ribbon: a filled area, 12% opacity, drawn before the lines so
  // it reads as ground the forecast sits on rather than as a series of its own.
  if (ribbon && ribbon.lo && ribbon.hi) {
    const top = [], bot = [];
    for (let i = 0; i < n; i++) {
      const l = ribbon.lo[i], h = ribbon.hi[i];
      if (l === null || h === null || l === undefined || h === undefined ||
          Number.isNaN(l) || Number.isNaN(h)) continue;
      top.push(X(i).toFixed(1) + ' ' + Y(h).toFixed(1));
      bot.push(X(i).toFixed(1) + ' ' + Y(l).toFixed(1));
    }
    if (top.length > 1) {
      el('path', { d: 'M' + top.join('L') + 'L' + bot.reverse().join('L') + 'Z',
                   fill: ribbon.color || 'var(--series-1)', 'fill-opacity': 0.12,
                   stroke: 'none' }, svg);
    }
  }

  series.forEach(s => {
    let d = '', open = false;
    s.values.forEach((v, i) => {
      if (v === null || Number.isNaN(v)) { if (!s.connectGaps) open = false; return; }
      d += (open ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(v).toFixed(1);
      open = true;
    });
    if (!d) return;
    el('path', { d, fill: 'none', stroke: s.color, 'stroke-width': 2,
                 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
                 'stroke-dasharray': s.dashed ? '5 4' : null }, svg);

    if (markerIdx !== null && s.values[markerIdx] != null) {
      el('circle', { cx: X(markerIdx), cy: Y(s.values[markerIdx]), r: 4.5,
                     fill: s.color, stroke: 'var(--surface-1)',
                     'stroke-width': 2 }, svg);
    }
    if (directLabels) {
      let li = s.values.length - 1;
      while (li >= 0 && (s.values[li] === null || Number.isNaN(s.values[li]))) li--;
      if (li >= 0) {
        const t = el('text', { x: X(li) + 7, y: Y(s.values[li]) + 3.5,
                               class: 'lbl' }, svg);
        t.textContent = s.name;
      }
    }
  });

  // hover crosshair
  const hl = el('line', { y1: padT, y2: padT + ih, class: 'axisline',
                          opacity: 0, 'stroke-dasharray': '3 3' }, svg);
  const hit = el('rect', { x: padL, y: padT, width: iw, height: ih,
                           fill: 'transparent' }, svg);
  hit.addEventListener('mousemove', e => {
    const bb = svg.getBoundingClientRect();
    const rel = (e.clientX - bb.left) * (W / bb.width);
    let i = Math.round(((rel - padL) / iw) * (n - 1));
    i = Math.max(0, Math.min(n - 1, i));
    hl.setAttribute('x1', X(i)); hl.setAttribute('x2', X(i));
    hl.setAttribute('opacity', 1);
    let html = `<div class="tt-t">${dates[i]}</div>`;
    series.forEach(s => {
      const v = s.values[i];
      if (v === null || v === undefined || Number.isNaN(v)) return;
      html += `<div class="tt-r"><span><span class="swatch" style="background:${s.color}"></span>${esc(s.name)}</span><span>${fmt(v, valueDigits)}${valueSuffix}</span></div>`;
    });
    if (ribbon && ribbon.lo && ribbon.lo[i] != null && ribbon.hi[i] != null) {
      html += `<div class="tt-r"><span>${esc(ribbon.name || 'Typical error range')}</span><span>${fmt(ribbon.lo[i], valueDigits)} &ndash; ${fmt(ribbon.hi[i], valueDigits)}</span></div>`;
    }
    if (refLine) html += `<div class="tt-r"><span>${esc(refLine.label)}</span><span></span></div>`;
    showTip(html, e);
  });
  hit.addEventListener('mouseleave', () => { hl.setAttribute('opacity', 0); hideTip(); });
  return svg;
}

/* ---------------- horizontal bars ---------------- */
export function barChart(mount, { rows, height = null, valueKey = 'share_pct',
                                  labelKey = 'label', suffix = '%',
                                  color = 'var(--series-1)' }) {
  mount.innerHTML = '';
  if (!rows || !rows.length) { mount.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  const W = mount.clientWidth || 420;
  const rowH = 26, padL = 0, padR = 52;
  const H = height || rows.length * rowH + 6;
  const iw = W - padL - padR;
  const hi = Math.max(...rows.map(r => r[valueKey])) || 1;

  const svg = el('svg', { width: '100%', height: H, viewBox: `0 0 ${W} ${H}`,
                          role: 'img' }, mount);
  rows.forEach((r, i) => {
    const y = i * rowH + 3;
    const bw = Math.max(2, (r[valueKey] / hi) * iw);
    const g = el('g', {}, svg);
    el('rect', { x: padL, y: y + 7, width: bw, height: 11, rx: 4, fill: color }, g);
    const lt = el('text', { x: padL + 2, y: y + 4, class: 'lbl' }, g);
    lt.textContent = r[labelKey] && r[labelKey].length > 34
      ? r[labelKey].slice(0, 33) + '\u2026' : (r[labelKey] || r.entity);
    const vt = el('text', { x: W, y: y + 16.5, 'text-anchor': 'end' }, g);
    vt.textContent = fmt(r[valueKey], 2) + suffix;
    const hit = el('rect', { x: 0, y, width: W, height: rowH, fill: 'transparent' }, g);
    hit.addEventListener('mousemove', e => showTip(
      `<div class="tt-t">${r[labelKey] || r.entity}</div>` +
      (r.entity && r.entity !== r[labelKey] ? `<div class="tt-r"><span>Code</span><span>${r.entity}</span></div>` : '') +
      `<div class="tt-r"><span>Share</span><span>${fmt(r.share_pct, 2)}%</span></div>` +
      (r.nodes !== undefined ? `<div class="tt-r"><span>Node-days</span><span>${r.nodes.toLocaleString()}</span></div>` : ''), e));
    hit.addEventListener('mouseleave', hideTip);
  });
  return svg;
}

/* ---------------- heatmap ---------------- */
const SEQ = ['var(--seq-100)','var(--seq-250)','var(--seq-400)','var(--seq-550)','var(--seq-700)'];
function seqColor(frac) {
  if (frac <= 0) return 'transparent';
  const i = Math.min(SEQ.length - 1, Math.floor(frac * SEQ.length));
  return SEQ[i];
}

export function heatmap(mount, hm) {
  mount.innerHTML = '';
  if (!hm || !hm.cells || !hm.cells.length) {
    mount.innerHTML = '<p class="empty">No heatmap data yet.</p>'; return;
  }
  const W = mount.clientWidth || 640;
  const padL = 128, padT = 54;
  const cols = hm.orgs.length, rowsN = hm.countries.length;
  const cw = Math.max(26, (W - padL - 6) / cols);
  const ch = 27;
  const H = padT + rowsN * ch + 6;

  const svg = el('svg', { width: '100%', height: H, viewBox: `0 0 ${W} ${H}`,
                          role: 'img' }, mount);
  const byKey = new Map(hm.cells.map(c => [c.country + '\u0000' + c.org, c]));
  const maxv = Math.max(...hm.cells.map(c => c.share_of_country_pct), 1);

  hm.orgs.forEach((org, j) => {
    const x = padL + j * cw + cw / 2;
    const t = el('text', { x, y: padT - 9, 'text-anchor': 'start',
      transform: `rotate(-38 ${x} ${padT - 9})` }, svg);
    t.textContent = org.length > 17 ? org.slice(0, 16) + '\u2026' : org;
  });

  hm.countries.forEach((c, i) => {
    const y = padT + i * ch;
    const t = el('text', { x: padL - 9, y: y + ch / 2 + 3.5, 'text-anchor': 'end',
                           class: 'lbl' }, svg);
    t.textContent = c;
    hm.orgs.forEach((org, j) => {
      const cell = byKey.get(c + '\u0000' + org);
      const v = cell ? cell.share_of_country_pct : 0;
      const x = padL + j * cw;
      // 2px surface gap between fills
      el('rect', { x: x + 1, y: y + 1, width: cw - 2, height: ch - 2, rx: 3,
                   fill: seqColor(v / maxv),
                   stroke: v > 0 ? 'none' : 'var(--grid)' }, svg);
      if (v >= maxv * 0.45) {
        // Inline style: the stylesheet's svg text rule would beat a fill attribute.
        const vt = el('text', { x: x + cw / 2, y: y + ch / 2 + 3.5,
          'text-anchor': 'middle', style: 'fill:#ffffff', 'font-weight': 600 }, svg);
        vt.textContent = Math.round(v);
      }
      const hit = el('rect', { x, y, width: cw, height: ch, fill: 'transparent' }, svg);
      hit.addEventListener('mousemove', e => showTip(
        `<div class="tt-t">${c} \u00b7 ${org}</div>` +
        `<div class="tt-r"><span>Share of ${c}</span><span>${fmt(v, 2)}%</span></div>` +
        `<div class="tt-r"><span>Node-days</span><span>${cell ? cell.nodes.toLocaleString() : 0}</span></div>`, e));
      hit.addEventListener('mouseleave', hideTip);
    });
  });
  return svg;
}

/* ---------------- tall segmented bar ----------------
   One whole split into <= 6 parts. Each part is its own block (2px surface
   gap, 4px corners), its share printed inside at the leading edge only when
   it fits; a legend names the parts in block order, hover gives every
   part's name, amount and share, and a collapsible table carries the rest.
   parts: [{label, nodes, share_pct, color, cls}]
------------------------------------------------------ */
export function segmentedBar(mount, parts, { unit = 'node-days' } = {}) {
  mount.innerHTML = '';
  if (!parts || !parts.length) { mount.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  const bar = document.createElement('div');
  bar.className = 'segbar';
  bar.setAttribute('role', 'img');
  bar.setAttribute('aria-label', parts.map(p => `${p.label} ${p.share_pct.toFixed(1)}%`).join(', '));
  mount.appendChild(bar);

  for (const p of parts) {
    if (!(p.share_pct > 0)) continue;
    const seg = document.createElement('div');
    seg.className = 'seg ' + (p.cls || '');
    seg.style.flex = `${p.share_pct} 1 0`;
    seg.style.background = p.color;
    seg.tabIndex = 0;
    const lab = document.createElement('span');
    lab.textContent = Math.round(p.share_pct) + '%';
    seg.appendChild(lab);
    const html = `<div class="tt-t">${esc(p.label)}</div>` +
      `<div class="tt-r"><span>Share</span><span>${fmt(p.share_pct, 2)}%</span></div>` +
      `<div class="tt-r"><span>${unit}</span><span>${p.nodes.toLocaleString()}</span></div>`;
    seg.addEventListener('mousemove', e => showTip(html, e));
    seg.addEventListener('mouseleave', hideTip);
    seg.addEventListener('focus', () => {
      const r = seg.getBoundingClientRect();
      showTip(html, { clientX: r.left + r.width / 2, clientY: r.bottom });
    });
    seg.addEventListener('blur', hideTip);
    bar.appendChild(seg);
  }
  // Measure, then drop any label that would not fit with padding both sides.
  requestAnimationFrame(() => {
    for (const seg of bar.children) {
      const lab = seg.firstChild;
      if (lab && lab.offsetWidth + 7 > seg.clientWidth) lab.remove();
    }
  });

  const leg = document.createElement('ul');
  leg.className = 'seglegend';
  leg.innerHTML = parts.map(p =>
    `<li><i style="background:${p.color}"></i>${esc(p.label)}</li>`).join('');
  mount.appendChild(leg);

  const det = document.createElement('details');
  det.className = 'tbl';
  det.innerHTML = `<summary>Show table</summary><table><thead><tr><th>Part</th>` +
    `<th class="num">Share</th><th class="num">${unit}</th></tr></thead><tbody>` +
    parts.map(p => `<tr><td><span class="swatch" style="background:${p.color}"></span>${esc(p.label)}</td>` +
      `<td class="num">${fmt(p.share_pct, 2)}%</td><td class="num">${p.nodes.toLocaleString()}</td></tr>`).join('') +
    `</tbody></table>`;
  mount.appendChild(det);
}

/* ---------------- choropleth ----------------
   Sequential blue, stepped bins; a country with no nodes gets the empty
   fill, kept distinct from the lowest bin. Countries are separated by a
   hairline in the surface colour, never a dark border.
   world: {width, height, countries:[{id, name, d}]}
   data:  {ISO2: {label, nodes, share_pct, rank}}
--------------------------------------------- */
export const MAP_BINS = [
  { min: 15,  label: '15%+',      color: 'var(--seq-700)' },
  { min: 5,   label: '5\u201315%',  color: 'var(--seq-550)' },
  { min: 2,   label: '2\u20135%',   color: 'var(--seq-400)' },
  { min: 0.5, label: '0.5\u20132%', color: 'var(--seq-250)' },
  { min: 0,   label: '<0.5%',     color: 'var(--seq-100)' },
];

function binFor(v) {
  for (const b of MAP_BINS) if (v >= b.min) return b;
  return MAP_BINS[MAP_BINS.length - 1];
}

export function choropleth(mount, world, data, { unit = 'node-days' } = {}) {
  mount.innerHTML = '';
  if (!world || !world.countries) { mount.innerHTML = '<p class="empty">Map geometry not loaded.</p>'; return; }
  const svg = el('svg', { width: '100%', viewBox: `0 0 ${world.width} ${world.height}`,
                          class: 'map', role: 'img',
                          'aria-label': 'World map shaded by each country\u2019s share of nodes' }, mount);
  for (const c of world.countries) {
    const v = data[c.id];
    const p = el('path', { d: c.d, fill: v ? binFor(v.share_pct).color : 'var(--map-empty)',
                           class: v ? 'has' : null }, svg);
    if (v) {
      const html = `<div class="tt-t">${esc(v.label)}</div>` +
        `<div class="tt-r"><span>Share</span><span>${fmt(v.share_pct, 2)}%</span></div>` +
        `<div class="tt-r"><span>Rank</span><span>#${v.rank}</span></div>` +
        `<div class="tt-r"><span>${unit}</span><span>${v.nodes.toLocaleString()}</span></div>`;
      p.addEventListener('mousemove', e => showTip(html, e));
      p.addEventListener('mouseleave', hideTip);
    }
  }
  const scale = document.createElement('div');
  scale.className = 'map-scale';
  scale.innerHTML = [...MAP_BINS].reverse().map(b =>
    `<span class="step"><i style="background:${b.color}"></i>${b.label}</span>`).join('') +
    `<span class="step"><i style="background:var(--map-empty);box-shadow:inset 0 0 0 1px var(--grid)"></i>No nodes</span>`;
  mount.appendChild(scale);
}

/* ---------------- x/y line chart (Lorenz) ----------------
   series: [{name, color, x:[0..1], y:[0..1]}]; both axes in percent.
   Draws the line of perfect equality as a reference line.
---------------------------------------------------------- */
export function lorenzChart(mount, { series, height = 260 }) {
  mount.innerHTML = '';
  if (!series || !series.length) { mount.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  const W = mount.clientWidth || 420;
  const padL = 40, padR = 12, padT = 10, padB = 30;
  const iw = W - padL - padR, ih = height - padT - padB;
  const X = v => padL + v * iw, Y = v => padT + ih - v * ih;
  const svg = el('svg', { width: '100%', height, viewBox: `0 0 ${W} ${height}`, role: 'img' }, mount);

  [0, 0.25, 0.5, 0.75, 1].forEach(t => {
    el('line', { x1: padL, x2: padL + iw, y1: Y(t), y2: Y(t), class: 'gridline' }, svg);
    const ty = el('text', { x: padL - 7, y: Y(t) + 3.5, 'text-anchor': 'end' }, svg);
    ty.textContent = Math.round(t * 100) + '%';
    const tx = el('text', { x: X(t), y: padT + ih + 14,
      'text-anchor': t === 0 ? 'start' : t === 1 ? 'end' : 'middle' }, svg);
    tx.textContent = Math.round(t * 100) + '%';
  });
  el('line', { x1: padL, x2: padL + iw, y1: Y(0), y2: Y(0), class: 'axisline' }, svg);
  const xl = el('text', { x: padL + iw / 2, y: height - 2, 'text-anchor': 'middle' }, svg);
  xl.textContent = 'Share of entities, smallest first';

  el('line', { x1: X(0), y1: Y(0), x2: X(1), y2: Y(1), stroke: 'var(--text-secondary)',
               'stroke-width': 1.5, 'stroke-dasharray': '6 4' }, svg);
  const eq = el('text', { x: X(0.5) - 6, y: Y(0.5) - 8, 'text-anchor': 'end' }, svg);
  eq.textContent = 'Perfect equality';

  for (const s of series) {
    const d = s.x.map((x, i) => (i ? 'L' : 'M') + X(x).toFixed(1) + ' ' + Y(s.y[i]).toFixed(1)).join('');
    el('path', { d, fill: 'none', stroke: s.color, 'stroke-width': 2,
                 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }, svg);
  }

  const hl = el('line', { y1: padT, y2: padT + ih, class: 'axisline', opacity: 0,
                          'stroke-dasharray': '3 3' }, svg);
  const hit = el('rect', { x: padL, y: padT, width: iw, height: ih, fill: 'transparent' }, svg);
  const interp = (s, x) => {
    let i = s.x.findIndex(v => v >= x);
    if (i <= 0) return s.y[Math.max(i, 0)];
    const t = (x - s.x[i - 1]) / ((s.x[i] - s.x[i - 1]) || 1);
    return s.y[i - 1] + t * (s.y[i] - s.y[i - 1]);
  };
  hit.addEventListener('mousemove', e => {
    const bb = svg.getBoundingClientRect();
    const x = Math.max(0, Math.min(1, ((e.clientX - bb.left) * (W / bb.width) - padL) / iw));
    hl.setAttribute('x1', X(x)); hl.setAttribute('x2', X(x)); hl.setAttribute('opacity', 1);
    let html = `<div class="tt-t">Smallest ${Math.round(x * 100)}% of entities hold</div>`;
    for (const s of series) {
      html += `<div class="tt-r"><span><span class="swatch" style="background:${s.color}"></span>${esc(s.name)}</span><span>${(interp(s, x) * 100).toFixed(1)}%</span></div>`;
    }
    showTip(html, e);
  });
  hit.addEventListener('mouseleave', () => { hl.setAttribute('opacity', 0); hideTip(); });
}
