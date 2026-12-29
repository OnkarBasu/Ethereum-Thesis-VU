import { SERIES, CAT, el, fmt, pct, lineChart, barChart, heatmap, sparkline,
         segmentedBar, choropleth, lorenzChart,
         showTip, hideTip } from './charts.js';

const LEVELS = ['country', 'asn', 'provider'];
const LEVEL_LABEL = { country: 'Country', asn: 'ASN', provider: 'Organisation' };
const SERIES_KEYS = ['hhi', 'entropy', 'gini', 'nakamoto'];
const SERIES_LABEL = {
  hhi: 'HHI', entropy: 'Entropy', gini: 'Gini', nakamoto: 'Nakamoto'
};
const SERIES_HELP = {
  hhi: 'Sum of squared shares. Higher = more concentrated.',
  entropy: 'Shannon entropy, bits. Higher = more diverse.',
  gini: 'Inequality of the count distribution, 0 = equal.',
  nakamoto: 'Entities needed to exceed 50%. Lower = easier to capture.'
};
const SERIES_COLOR = Object.fromEntries(SERIES_KEYS.map((k, i) => [k, SERIES[i]]));

const D = {};           // loaded JSON
let state = { level: 'asn', range: 180, tableView: false };

async function load(name) {
  try {
    const r = await fetch(`data/${name}.json`, { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    return await r.json();
  } catch (e) {
    console.warn(`could not load ${name}.json`, e);
    return null;
  }
}

/* ======================= header ======================= */
function renderMeta() {
  const m = D.meta;
  const bar = document.getElementById('statusbar');
  if (!m) { bar.innerHTML = '<span class="chip">No data loaded</span>'; return; }

  const asnOk = (m.pct_asn_resolved ?? 0) >= 97;
  // Data age: the newest snapshot is yesterday's (UTC) at best, because a
  // day's last commit only exists once the day is over.
  const ageDays = Math.round((Date.now() - Date.parse((m.data_through || m.last_day) + 'T23:59:59Z')) / 86400000);
  const fresh = ageDays <= 2;
  const items = [
    `<span class="chip" title="Each day is that UTC day's last upstream commit${m.commit_latest ? ' (latest: ' + m.commit_latest + ')' : ''}"><span class="dot ${fresh ? '' : 'warn'}"></span>Data through <b>${m.data_through || m.last_day}</b></span>`,
    `<span class="chip" title="Days upstream committed at least once; ${m.calendar_days ? (m.calendar_days - m.n_days) + ' calendar days had no commit' : ''}"><b>${m.n_days.toLocaleString()}</b> daily snapshots since ${m.first_day}${m.coverage_pct ? ` &middot; ${m.coverage_pct}% of days` : ''}</span>`,
    `<span class="chip" title="Forecast models are fitted only on days since ${m.regime_start}, when upstream changed which nodes it publishes"><b>${m.n_days_modelled}</b> days used for forecasting</span>`,
    `<span class="chip" title="Upstream published ${m.records_in_file_latest ?? '?'} records on ${m.last_day}; ${m.nodes_before_cap_latest ?? '?'} had a public IPv4 address. At most ${m.node_cap} are sampled per day.">Latest day <b>${m.nodes_latest ?? '--'}</b> nodes${m.records_in_file_latest ? ` of ${m.records_in_file_latest.toLocaleString()} published` : ''}</span>`,
    `<span class="chip"><span class="dot ${asnOk ? '' : 'warn'}"></span>ASN resolved <b>${fmt(m.pct_asn_resolved, 1)}%</b></span>`,
    `<span class="chip">GeoLite2 <b>${m.maxmind_asn_build || '--'}</b></span>`,
    `<span class="chip">Page built ${m.generated_at.replace('T', ' ').slice(0, 16)} UTC</span>`,
  ];
  bar.innerHTML = items.join('');
  document.getElementById('subtitle').textContent =
    `Daily concentration of Ethereum's discovery network at country, ASN and operator level, with ${m.horizons.join('/')}-day forecasts. ` +
    `History covers every day since ${m.first_day}; forecasts use the ${m.n_days_modelled} days since ${m.regime_start}.`;
}

/* ======================= KPI tiles ======================= */
function renderKpis() {
  const host = document.getElementById('kpis');
  if (!D.kpi || !D.kpi.length) { host.innerHTML = '<p class="empty">No metrics yet.</p>'; return; }
  host.innerHTML = '';

  for (const level of LEVELS) {
    const block = document.createElement('div');
    block.innerHTML = `<h3 style="font-size:12px;font-weight:600;margin:14px 0 8px;color:var(--text-secondary)">${LEVEL_LABEL[level]} level</h3>`;
    const grid = document.createElement('div');
    grid.className = 'grid g4';

    for (const key of SERIES_KEYS) {
      const k = D.kpi.find(r => r.level === level && r.series === key);
      if (!k) continue;
      const tile = document.createElement('div');
      tile.className = 'kpi';
      // Direction: for HHI/Gini/Nakamoto a rise means different things, so the
      // delta is stated plainly and never coloured as "good" or "bad".
      tile.innerHTML =
        `<div class="label">${SERIES_LABEL[key]}</div>` +
        `<div class="value">${fmt(k.current, key === 'nakamoto' ? 1 : 4)}</div>` +
        `<div class="delta">${pct(k.delta_pct)} vs 30d ago</div>`;
      const box = document.createElement('div');
      tile.appendChild(box);
      box.appendChild(sparkline(k.spark, 160, 30, SERIES_COLOR[key]));
      tile.title = SERIES_HELP[key];
      grid.appendChild(tile);
    }
    block.appendChild(grid);
    host.appendChild(block);
  }
}

/* ======================= outlook ======================= */
/* Which direction of each metric means "more concentrated". Declared once,
   here, so the verdict sentence cannot drift out of step with the numbers. */
const CONC_SIGN = { hhi: +1, gini: +1, entropy: -1, nakamoto: -1 };
const ARROW = { up: '\u25b2', down: '\u25bc', flat: '\u2013' };

const originLabel = d => d || 'The latest day';

function renderOutlook() {
  const f = D.forecasts;
  const vHost = document.getElementById('outlook-verdicts');
  const tHost = document.getElementById('outlook-table');
  const nHost = document.getElementById('outlook-note');
  if (!f || !f.live || !f.live.length) {
    vHost.innerHTML = '';
    tHost.innerHTML = '<p class="empty">No live forecast yet &mdash; run forecast.py.</p>';
    nHost.textContent = '';
    return;
  }
  const live = f.live;
  const horizons = [...new Set(live.map(r => r.horizon))].sort((a, b) => a - b);
  const at = (lvl, ser, h) =>
    live.find(r => r.level === lvl && r.series === ser && r.horizon === h);
  const originDate = live[0].origin_date;

  /* A move counts only if it is larger than the model's own typical error at
     that horizon. Below that, the forecast is not saying anything the holdout
     can distinguish from noise. */
  const material = r => {
    if (!r || r.predicted == null || !r.current || r.band_pct == null) return 0;
    const move = r.predicted - r.current;
    if (Math.abs(move) <= Math.abs(r.predicted) * r.band_pct / 100) return 0;
    return move > 0 ? 1 : -1;
  };

  /* Verdict reads off the longest horizon whose holdout is not provisional, so
     the headline never rests on the thinnest evidence on the page. */
  const solid = horizons.filter(h => !live.some(r => r.horizon === h && r.provisional));
  const vH = solid.length ? solid[solid.length - 1] : horizons[0];

  vHost.innerHTML = '';
  for (const level of LEVELS) {
    let net = 0, reverting = 0, extreme = null;
    const moved = [];
    for (const key of SERIES_KEYS) {
      const r = at(level, key, vH);
      const dir = material(r);
      if (!dir) continue;
      net += dir * CONC_SIGN[key];
      moved.push(`${SERIES_LABEL[key]} ${dir > 0 ? 'up' : 'down'}`);
      // Is the move simply heading back toward the recent median? If the last
      // observed day was an outlier, every model predicts a return to normal,
      // and reporting that as a trend would overstate what was found.
      if (r.median_90d != null) {
        const gapNow = r.median_90d - r.current;
        if (gapNow !== 0 && Math.sign(gapNow) === dir) reverting++;
      }
      if (r.current_pctile != null &&
          (extreme === null || Math.abs(r.current_pctile - 50) > Math.abs(extreme.current_pctile - 50))) {
        extreme = r;
      }
    }
    const verdict = net > 0 ? 'More concentrated'
                  : net < 0 ? 'Less concentrated'
                  : 'Little change expected';
    const mostlyReversion = moved.length > 0 && reverting >= Math.ceil(moved.length / 2);

    let note = '';
    if (mostlyReversion && extreme) {
      const p = extreme.current_pctile;
      const ord = `${Math.round(p)}th percentile (${p <= 50 ? 'low' : 'high'} end)`;
      note = `<p class="sub" style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border)">` +
             `<strong>Mostly reversion.</strong> ${originLabel(originDate)} was itself unusual for this window &mdash; ` +
             `${SERIES_LABEL[extreme.series]} sat at the ${ord} of the last 90 days &mdash; and ` +
             `${reverting} of the ${moved.length} moves head back toward the 90-day median rather than past it. ` +
             `Read this as a return to normal, not as a new trend.</p>`;
    }

    const card = document.createElement('div');
    card.className = 'card verdict';
    card.innerHTML =
      `<h3>${LEVEL_LABEL[level]} level</h3>` +
      `<p class="big">${verdict}</p>` +
      `<p class="sub">over the next ${vH} day${vH === 1 ? '' : 's'}. ` +
      (moved.length
        ? `${moved.length} of ${SERIES_KEYS.length} metrics move by more than the model&rsquo;s own error: ${moved.join(', ')}.`
        : `No metric moves by more than the model&rsquo;s own typical error, so the forecast is consistent with the network holding where it is.`) +
      `</p>` + note;
    vHost.appendChild(card);
  }

  /* ---- the table: every level, every metric, every horizon ---- */
  const nCols = 2 + horizons.length;
  let html = `<table><thead><tr><th>Metric</th>` +
             `<th class="num">Now<br><span style="font-weight:400;color:var(--text-secondary)">${originDate}</span></th>`;
  for (const h of horizons) {
    const prov = live.some(r => r.horizon === h && r.provisional);
    html += `<th class="num">+${h} day${h === 1 ? '' : 's'}` +
            (prov ? `<br><span class="tag">provisional</span>` : '') + `</th>`;
  }
  html += `</tr></thead><tbody>`;

  let provCount = 0;
  for (const level of LEVELS) {
    html += `<tr class="lvlrow"><td colspan="${nCols}">${LEVEL_LABEL[level]} level</td></tr>`;
    for (const key of SERIES_KEYS) {
      const digits = key === 'nakamoto' ? 1 : 4;
      const first = at(level, key, horizons[0]);
      if (!first) continue;
      html += `<tr><td><span class="swatch" style="background:${SERIES_COLOR[key]}"></span>${SERIES_LABEL[key]}</td>` +
              `<td class="num">${fmt(first.current, digits)}</td>`;
      for (const h of horizons) {
        const r = at(level, key, h);
        if (!r || r.predicted == null) { html += `<td class="num">&ndash;</td>`; continue; }
        if (r.provisional) provCount++;
        const ch = r.change_pct;
        const sig = material(r) !== 0;
        const arrow = ch == null ? ARROW.flat
                    : ch > 0 ? ARROW.up : ch < 0 ? ARROW.down : ARROW.flat;
        const tip = [
          `${SERIES_LABEL[key]} at ${LEVEL_LABEL[level].toLowerCase()} level, ${r.target_date}`,
          `Predicted ${fmt(r.predicted, digits)}` +
            (r.band_lo != null ? `, typically within ${fmt(r.band_lo, digits)} to ${fmt(r.band_hi, digits)}` : ''),
          `Naive carry-forward would say ${fmt(r.naive, digits)}`,
          `Model: ${r.algorithm || 'n/a'} (holdout MAPE ${fmt(r.mape, 2)}%, ${r.n_holdout} days)`,
          r.current_pctile != null
            ? `Today sits at the ${Math.round(r.current_pctile)}th percentile of the last 90 days (median ${fmt(r.median_90d, digits)})`
            : null,
          sig ? 'Move exceeds the model\u2019s typical error' : 'Move is within the model\u2019s typical error',
        ].filter(Boolean).join(' \u2014 ');
        html += `<td class="num" title="${tip.replace(/"/g, '&quot;')}">` +
                `${fmt(r.predicted, digits)} ` +
                `<span class="dir${sig ? ' strong' : ''}">${arrow}&nbsp;${Math.abs(ch ?? 0).toFixed(1)}%</span></td>`;
      }
      html += `</tr>`;
    }
  }
  tHost.innerHTML = html + `</tbody></table>`;

  nHost.innerHTML =
    `&ldquo;Now&rdquo; is the observed value on ${originDate}, the most recent complete ` +
    `UTC day. Percentages are the predicted change from that value; a bold arrow means ` +
    `the move is larger than the model&rsquo;s own typical error on held-out days, a grey ` +
    `one means it is not.` +
    ` The Nakamoto coefficient is a count of entities, so a fractional prediction ` +
    `such as 6.1 should be read as &ldquo;between 6 and 7&rdquo;.` +
    (provCount ? ` ${provCount} of ${live.length} predictions are provisional.` : '');
}

/* ======================= EDA ======================= */
function renderEda() {
  const e = D.eda;
  if (!e) return;

  const host = document.getElementById('eda-tops');
  host.innerHTML = '';
  for (const [i, level] of LEVELS.entries()) {
    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML = `<h3>Top 5 by ${level === 'asn' ? 'ASN' : LEVEL_LABEL[level].toLowerCase()}</h3>` +
                     `<p class="sub">Share of nodes, summed over the last ${e.window_days} days` +
                     `${D.meta && D.meta.window_first_day ? ` (${D.meta.window_first_day} &rarr; ${D.meta.last_day})` : ''}</p>`;
    const box = document.createElement('div');
    box.className = 'chartbox';
    card.appendChild(box);
    host.appendChild(card);
    barChart(box, { rows: e.top[level] || [], color: SERIES[i] });
  }

  // heatmap
  const hmHost = document.getElementById('heatmap');
  heatmap(hmHost, e.heatmap);
  const note = document.getElementById('heatmap-note');
  if (e.heatmap) {
    const multi = e.heatmap.multi_country_orgs || [];
    note.innerHTML = multi.length
      ? `<strong>${fmt(e.heatmap.multi_country_share_pct, 2)}%</strong> of nodes sit with operators present in more than one of these countries. ` +
        `Widest spread: ${multi.slice(0, 3).map(o => `${o.org} (${o.n_countries})`).join(', ')}.`
      : '';
  }
}

function escHtml(t) {
  return String(t).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/* Colour follows the entity: each of the current top-5 companies keeps one
   slot everywhere it appears (composition bar, trend lines). */
function providerColors() {
  const top = (D.eda && D.eda.top && D.eda.top.provider) || [];
  return new Map(top.map((t, i) => [t.entity, { color: CAT[i], cls: i === 3 ? 's4' : '' }]));
}

/* ======================= headline ======================= */
function renderHeadline() {
  const host = document.getElementById('headline');
  host.innerHTML = '';
  const k = (lvl, ser) => (D.kpi || []).find(r => r.level === lvl && r.series === ser);
  const top = lvl => ((D.eda && D.eda.top && D.eda.top[lvl]) || [])[0];
  const tiles = [];

  const nakDelta = r => {
    if (!r) return '';
    const d = r.current - r.prior_30d;
    return d === 0 ? 'Unchanged vs 30d ago' : `${d > 0 ? '+' : '\u2212'}${Math.abs(d)} vs 30d ago`;
  };
  const np = k('provider', 'nakamoto'), nc = k('country', 'nakamoto');
  tiles.push(['Companies holding 50%', np ? fmt(np.current, 0) : '--', nakDelta(np)]);
  tiles.push(['Countries holding 50%', nc ? fmt(nc.current, 0) : '--', nakDelta(nc)]);
  const tp = top('provider'), tc = top('country');
  tiles.push(['Largest company', tp ? fmt(tp.share_pct, 1) + '%' : '--', tp ? escHtml(tp.label) : '']);
  tiles.push(['Largest country', tc ? fmt(tc.share_pct, 1) + '%' : '--', tc ? escHtml(tc.label) : '']);
  const m = D.meta || {};
  tiles.push(['Usable nodes, latest day',
              m.nodes_before_cap_latest != null ? Number(m.nodes_before_cap_latest).toLocaleString() : '--',
              `${m.last_day}: ${m.records_in_file_latest ?? '?'} published, ${m.nodes_before_cap_latest ?? '?'} with a public IPv4`]);

  for (const [label, value, delta] of tiles) {
    const t = document.createElement('div');
    t.className = 'kpi headline';
    t.innerHTML = `<div class="label">${label}</div><div class="value">${value}</div>` +
                  `<div class="delta">${delta}</div>`;
    host.appendChild(t);
  }
}

/* ======================= composition ======================= */
const CATEGORY_ORDER = ['datacenter', 'cloud', 'isp', 'university'];
const CATEGORY_LABEL = { datacenter: 'Datacenter / hosting', cloud: 'Cloud', isp: 'ISP / residential',
                         university: 'University', unknown: 'Unknown' };

function renderComposition() {
  const c = D.eda && D.eda.composition;
  if (!c) return;
  const pc = providerColors();
  const other = { color: 'var(--other)', cls: 'other' };
  segmentedBar(document.getElementById('comp-provider'),
    (c.provider || []).map(p => ({ ...p, ...(p.other ? other : (pc.get(p.entity) || other)) })));
  const top5 = (c.provider || []).filter(p => !p.other).reduce((a, p) => a + p.share_pct, 0);
  document.getElementById('comp-provider-sub').textContent =
    `The five largest operators hold ${fmt(top5, 1)}% of node-days over the last ${D.eda.window_days} days.`;

  // Hosting type: colour fixed per category; "unknown" takes the neutral.
  segmentedBar(document.getElementById('comp-category'),
    (c.category || []).map(p => {
      const i = CATEGORY_ORDER.indexOf(p.entity);
      return { ...p, label: CATEGORY_LABEL[p.entity] || p.label,
               ...(i < 0 ? other : { color: CAT[i], cls: i === 3 ? 's4' : '' }) };
    }));
}

/* ======================= map ======================= */
function renderMap() {
  const data = (D.eda && D.eda.map) || {};
  choropleth(document.getElementById('worldmap'), D.world, data);
  const rows = Object.entries(data).sort((a, b) => a[1].rank - b[1].rank).slice(0, 10);
  const n = Object.keys(data).length;
  document.getElementById('map-table').innerHTML =
    `<table><thead><tr><th>#</th><th>Country</th><th class="num">Share</th></tr></thead><tbody>` +
    rows.map(([code, v]) => `<tr><td>${v.rank}</td><td>${escHtml(v.label)}</td>` +
      `<td class="num">${fmt(v.share_pct, 2)}%</td></tr>`).join('') +
    `</tbody></table><p class="sub" style="margin:8px 0 0">${n} countries have at least one node.</p>`;
}

/* ======================= trends ======================= */
function regimeWeekIdx(weeks) {
  const rs = D.meta && D.meta.regime_start;
  if (!rs) return null;
  let idx = null;
  weeks.forEach((w, i) => { if (w <= rs) idx = i; });
  return idx;
}

function renderTrends() {
  const t = D.trends;
  for (const level of ['country', 'provider']) {
    const host = document.getElementById(`trend-${level}`);
    if (!t || !t[level]) { host.innerHTML = '<p class="empty">No trend data yet.</p>'; continue; }
    const pc = providerColors();
    const series = t[level].map((s, i) => ({
      name: s.label,
      color: level === 'provider' ? ((pc.get(s.entity) || {}).color || CAT[i]) : CAT[i],
      values: s.values,
    }));
    host.innerHTML = '';
    const leg = document.createElement('div');
    leg.className = 'legend';
    leg.innerHTML = series.map(s => `<span class="item"><i style="background:${s.color}"></i>${escHtml(s.name)}</span>`).join('');
    host.appendChild(leg);
    const box = document.createElement('div');
    box.className = 'chartbox';
    host.appendChild(box);
    lineChart(box, { dates: t.weeks, series, height: 220, directLabels: false,
                     valueDigits: 2, valueSuffix: '%',
                     vlineIdx: regimeWeekIdx(t.weeks), vlineLabel: 'collection change' });

    const last = t.weeks.length - 1;
    const det = document.createElement('details');
    det.className = 'tbl';
    det.innerHTML = `<summary>Show table</summary><table><thead><tr><th>Week of ${t.weeks[last]}</th>` +
      `<th class="num">Share</th><th class="num">A year earlier</th></tr></thead><tbody>` +
      series.map(s => `<tr><td><span class="swatch" style="background:${s.color}"></span>${escHtml(s.name)}</td>` +
        `<td class="num">${fmt(s.values[last], 2)}%</td>` +
        `<td class="num">${last >= 52 ? fmt(s.values[last - 52], 2) + '%' : '--'}</td></tr>`).join('') +
      `</tbody></table>`;
    host.appendChild(det);
  }

  const s = D.series;
  const box = document.getElementById('size-chart');
  if (!s || !s.nodes_before_cap) { box.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  const rs = D.meta && D.meta.regime_start;
  lineChart(box, {
    dates: s.dates,
    series: [{ name: 'Nodes before cap', color: 'var(--series-1)', values: s.nodes_before_cap }],
    height: 180, directLabels: false, valueDigits: 0,
    refLine: { value: (D.meta && D.meta.node_cap) || 1000,
               label: `Sample cap: ${((D.meta && D.meta.node_cap) || 1000).toLocaleString()}` },
    vlineIdx: rs ? s.dates.indexOf(rs) : null, vlineLabel: 'collection change',
  });
}

/* ======================= Lorenz ======================= */
function renderLorenz() {
  const L = D.eda && D.eda.lorenz;
  const host = document.getElementById('lorenz');
  if (!L || !L.levels) { host.innerHTML = '<p class="empty">No data yet.</p>'; return; }
  const series = LEVELS.filter(l => L.levels[l]).map((l, i) => ({
    name: LEVEL_LABEL[l], color: CAT[i], x: L.levels[l].x, y: L.levels[l].y }));
  document.getElementById('lorenz-legend').innerHTML = series.map(s =>
    `<span class="item"><i style="background:${s.color}"></i>${s.name}</span>`).join('');
  const p = L.levels.provider;
  document.getElementById('lorenz-sub').textContent =
    `${L.day}. The further a curve sags below the diagonal, the more unequal that level is.` +
    (p ? ` The largest 10% of organisations hold ${fmt(p.top10pct_share, 1)}% of nodes.` : '');
  lorenzChart(host, { series, height: 260 });
}

/* ======================= history ======================= */
function sliceTail(arr, n) { return n >= arr.length ? arr : arr.slice(arr.length - n); }

function renderHistory() {
  const s = D.series;
  const host = document.getElementById('history');
  if (!s) { host.innerHTML = '<p class="empty">No series yet.</p>'; return; }
  host.innerHTML = '';

  const n = state.range === 0 ? s.dates.length : state.range;
  const dates = sliceTail(s.dates, n);

  if (state.tableView) {
    renderHistoryTable(host, dates, n);
    return;
  }

  // One chart per metric: a single y-axis each, never two scales on one plot.
  for (const key of SERIES_KEYS) {
    const col = `${key}_${state.level}`;
    if (!s[col]) continue;
    const weak = ((D.meta && D.meta.weak_series) || [])
      .find(w => w.level === state.level && w.series === key);
    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML = `<h3>${SERIES_LABEL[key]}</h3><p class="sub">${SERIES_HELP[key]}` +
      (weak ? ` <span style="color:var(--critical)">Lower confidence &mdash; ${weak.note}</span>` : '') +
      `</p>`;
    const box = document.createElement('div');
    box.className = 'chartbox';
    card.appendChild(box);
    host.appendChild(card);
    const rs = D.meta && D.meta.regime_start;
    lineChart(box, {
      dates,
      series: [{ name: SERIES_LABEL[key], color: SERIES_COLOR[key],
                 values: sliceTail(s[col], n) }],
      height: 170, directLabels: false,
      valueDigits: key === 'nakamoto' ? 0 : 4,
      vlineIdx: rs ? dates.indexOf(rs) : null,
      vlineLabel: 'collection change',
    });
  }
}

function renderHistoryTable(host, dates, n) {
  const s = D.series;
  const cols = SERIES_KEYS.map(k => `${k}_${state.level}`).filter(c => s[c]);
  const rows = dates.map((d, i) => {
    const base = s.dates.length - dates.length;
    return `<tr><td>${d}</td>` +
      cols.map(c => `<td class="num">${fmt(s[c][base + i], 4)}</td>`).join('') +
      `</tr>`;
  }).reverse();
  const card = document.createElement('div');
  card.className = 'card';
  card.style.gridColumn = '1 / -1';
  card.innerHTML =
    `<h3>${LEVEL_LABEL[state.level]} level &mdash; table view</h3>` +
    `<p class="sub">Most recent first. ${dates.length} rows.</p>` +
    `<div style="max-height:420px;overflow:auto"><table><thead><tr><th>Date</th>` +
    SERIES_KEYS.filter(k => s[`${k}_${state.level}`])
      .map(k => `<th class="num">${SERIES_LABEL[k]}</th>`).join('') +
    `</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  host.appendChild(card);
}

/* ======================= forecasts ======================= */
function renderForecasts() {
  const f = D.forecasts;
  const host = document.getElementById('forecast-table');
  if (!f || !f.holdout || !f.holdout.length) {
    host.innerHTML = '<p class="empty">No trained models yet. Run train.py.</p>';
    document.getElementById('forecast-charts').innerHTML = '';
    return;
  }

  const rows = f.holdout.filter(r => r.level === state.level);
  const byKey = new Map(rows.map(r => [`${r.series}|${r.horizon}`, r]));
  const horizons = [...new Set(f.holdout.map(r => r.horizon))].sort((a, b) => a - b);

  let html = `<table><thead><tr><th>Metric</th><th>Horizon</th><th>Winning algorithm</th>` +
             `<th class="num">MAPE</th><th class="num">Na&iuml;ve</th><th class="num">Skill</th></tr></thead><tbody>`;
  for (const key of SERIES_KEYS) {
    for (const h of horizons) {
      const r = byKey.get(`${key}|${h}`);
      if (!r) continue;
      const skill = r.skill_pct;
      const good = skill !== null && skill > 0;
      html += `<tr>` +
        `<td><span class="swatch" style="background:${SERIES_COLOR[key]}"></span>${SERIES_LABEL[key]}</td>` +
        `<td>h = ${h}${r.provisional ? ' <span class="tag" title="Holdout is shorter than two horizon lengths">provisional</span>' : ''}</td>` +
        `<td style="color:var(--text-secondary)">${r.algorithm || '--'}</td>` +
        `<td class="num">${fmt(r.mape, 3)}%</td>` +
        `<td class="num" style="color:var(--text-secondary)">${fmt(r.mape_naive, 3)}%</td>` +
        `<td class="num" style="color:${good ? 'var(--delta-good)' : 'var(--critical)'}">` +
        `${good ? '\u25b2' : '\u25bc'} ${fmt(Math.abs(skill), 1)}%</td></tr>`;
    }
  }
  html += `</tbody></table>`;
  host.innerHTML = html;

  renderForecastCharts();
}

function renderForecastCharts() {
  const host = document.getElementById('forecast-charts');
  host.innerHTML = '';
  const s = D.series, f = D.forecasts;
  if (!s || !f) return;

  const live = (f.live || []).filter(r => r.level === state.level);

  for (const key of SERIES_KEYS) {
    const col = `${key}_${state.level}`;
    if (!s[col]) continue;
    const tail = 120;
    const dates = sliceTail(s.dates, tail).slice();
    const hist = sliceTail(s[col], tail).slice();

    const mine = live.filter(r => r.series === key)
                     .sort((a, b) => a.horizon - b.horizon);
    const fcDates = [...dates];
    const fcVals = new Array(dates.length).fill(null);
    const nvVals = new Array(dates.length).fill(null);
    const anchor = dates.length - 1;
    fcVals[anchor] = hist[anchor];
    nvVals[anchor] = hist[anchor];

    // Extend the axis one slot per calendar day so each horizon sits at its
    // true distance from the origin (h=30 is 30 days out, not 3 slots out).
    const maxH = mine.length ? Math.max(...mine.map(r => r.horizon)) : 0;
    const origin = new Date(dates[anchor] + 'T00:00:00Z');
    const bandLo = new Array(dates.length).fill(null);
    const bandHi = new Array(dates.length).fill(null);
    // The band has zero width at the origin: that value is observed, not predicted.
    bandLo[anchor] = hist[anchor];
    bandHi[anchor] = hist[anchor];
    for (let h = 1; h <= maxH; h++) {
      const d = new Date(origin.getTime() + h * 86400000);
      fcDates.push(d.toISOString().slice(0, 10));
      hist.push(null);
      const r = mine.find(m => m.horizon === h);
      fcVals.push(r ? r.predicted : null);
      nvVals.push(r ? r.naive : null);
      bandLo.push(r && r.band_lo != null ? r.band_lo : null);
      bandHi.push(r && r.band_hi != null ? r.band_hi : null);
    }
    const anyProv = mine.some(r => r.provisional);

    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML =
      `<h3>${SERIES_LABEL[key]} forecast</h3>` +
      `<p class="sub">${mine.length ? `Origin ${mine[0].origin_date}; horizons ${mine.map(m => m.horizon).join(', ')} days ahead${anyProv ? ' <span class="tag">30d provisional</span>' : ''}` : 'No live forecast yet'}</p>` +
      `<div class="legend">
         <span class="item"><i style="background:${SERIES_COLOR[key]}"></i>Observed</span>
         <span class="item"><i class="dash" style="color:${SERIES_COLOR[key]}"></i>Forecast</span>
         <span class="item"><i class="dash" style="color:var(--text-secondary)"></i>Na&iuml;ve carry-forward</span>
         <span class="item"><i style="background:${SERIES_COLOR[key]};opacity:.25"></i>Typical error range</span>
       </div>`;
    const box = document.createElement('div');
    box.className = 'chartbox';
    card.appendChild(box);
    host.appendChild(card);

    lineChart(box, {
      dates: fcDates,
      series: [
        { name: 'Observed', color: SERIES_COLOR[key], values: hist },
        // The forecast continues the observed series, so it keeps the
        // series' own hue and is told apart by its dash, not by a new colour.
        { name: 'Forecast', color: SERIES_COLOR[key], values: fcVals, dashed: true, connectGaps: true },
        { name: 'Na\u00efve', color: 'var(--text-secondary)', values: nvVals, dashed: true, connectGaps: true },
      ],
      height: 180, directLabels: false, markerIdx: anchor,
      valueDigits: key === 'nakamoto' ? 1 : 4,
      ribbon: { lo: bandLo, hi: bandHi, color: SERIES_COLOR[key],
                name: 'Typical error range' },
    });
  }
}

/* ======================= drift ======================= */
const BAND_ICON = {
  stable: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3.2 3.2L13 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  moderate: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" stroke-width="2"/></svg>',
  major: '<svg class="ico" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2.6l5.8 10.2H2.2z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="M8 6.6v3" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>'
};

function renderDrift() {
  const d = D.drift;
  const host = document.getElementById('drift');
  if (!d) { host.innerHTML = '<p class="empty">No drift data yet.</p>'; return; }
  host.innerHTML = '';

  /* --- live vs holdout accuracy --- */
  const acc = (d.live_accuracy || []).filter(r => r.level === state.level);
  const accCard = document.createElement('div');
  accCard.className = 'card';
  accCard.style.gridColumn = '1 / -1';
  accCard.innerHTML = `<h3>Live accuracy vs frozen holdout</h3>
    <p class="sub">Forecasts made in production, settled once the target day arrived. A live MAPE well above the holdout MAPE is the clearest drift signal there is.</p>`;
  if (!acc.length) {
    const pend = d.live_accuracy_pending || [];
    accCard.insertAdjacentHTML('beforeend', pend.length
      ? `<p class="empty">No forecast has reached its target date yet. ${
          pend.map(r => `h&nbsp;=&nbsp;${r.horizon} first settles <b>${r.first_settles}</b>`).join('; ')
        }. Until then, holdout performance in the Forecasts section is the only accuracy evidence on this page.</p>`
      : '<p class="empty">No forecasts have matured yet &mdash; this fills in once the pipeline has run for a few days.</p>');
  } else {
    let t = `<table><thead><tr><th>Metric</th><th>Horizon</th><th class="num">Settled</th>` +
            `<th class="num">Live MAPE</th><th class="num">Last 30</th><th class="num">Holdout</th><th class="num">Na&iuml;ve</th></tr></thead><tbody>`;
    for (const r of acc.sort((a, b) => a.series.localeCompare(b.series) || a.horizon - b.horizon)) {
      const worse = r.holdout_mape && r.live_mape > r.holdout_mape * 1.5;
      t += `<tr><td><span class="swatch" style="background:${SERIES_COLOR[r.series]}"></span>${SERIES_LABEL[r.series]}</td>` +
           `<td>h = ${r.horizon}</td><td class="num">${r.n_settled}</td>` +
           `<td class="num" style="color:${worse ? 'var(--critical)' : 'inherit'}">${fmt(r.live_mape, 3)}%</td>` +
           `<td class="num">${fmt(r.live_mape_30d, 3)}%</td>` +
           `<td class="num" style="color:var(--text-secondary)">${fmt(r.holdout_mape, 3)}%</td>` +
           `<td class="num" style="color:var(--text-secondary)">${fmt(r.live_naive_mape, 3)}%</td></tr>`;
    }
    accCard.insertAdjacentHTML('beforeend', t + '</tbody></table>');
  }
  host.appendChild(accCard);

  /* --- PSI --- */
  const psi = (d.psi || []).filter(r => r.level === state.level);
  const psiCard = document.createElement('div');
  psiCard.className = 'card';
  const pb = (d.psi_baseline || {});
  psiCard.innerHTML = `<h3>Input distribution shift (PSI)</h3>
    <p class="sub">Last ${pb.n_recent_days || 30} days against the other
       ${pb.n_baseline_days || '?'} days of the modelled window. Thresholds are
       calibrated per series by resampling that baseline against itself, because
       the textbook 0.1/0.25 bands assume far more data than a 30-day window has.</p>`;
  if (!psi.length) {
    psiCard.insertAdjacentHTML('beforeend', '<p class="empty">Not enough history yet.</p>');
  } else {
    let t = `<table><thead><tr><th>Series</th><th class="num">PSI</th>` +
            `<th class="num">Noise ceiling</th><th>Assessment</th></tr></thead><tbody>`;
    for (const r of psi) {
      t += `<tr><td><span class="swatch" style="background:${SERIES_COLOR[r.series]}"></span>${SERIES_LABEL[r.series]}</td>` +
           `<td class="num">${fmt(r.psi, 3)}</td>` +
           `<td class="num" style="color:var(--text-secondary)">${fmt(r.threshold_moderate, 3)}</td>` +
           `<td><span class="band ${r.band}">${BAND_ICON[r.band]}${r.band}</span></td></tr>`;
    }
    psiCard.insertAdjacentHTML('beforeend', t + '</tbody></table>');
  }
  host.appendChild(psiCard);

  /* --- churn --- */
  const churn = (d.churn || {})[state.level];
  const cCard = document.createElement('div');
  cCard.className = 'card';
  cCard.innerHTML = `<h3>Entity churn</h3>
    <p class="sub">${LEVEL_LABEL[state.level]}s appearing or leaving between the last two 7-day windows.</p>`;
  if (!churn) {
    cCard.insertAdjacentHTML('beforeend', '<p class="empty">Not enough history yet.</p>');
  } else {
    cCard.insertAdjacentHTML('beforeend',
      `<div style="display:flex;gap:22px;margin-bottom:10px">
         <div><div class="label" style="font-size:11px;color:var(--text-secondary)">Arrived</div>
              <div style="font-size:19px;font-weight:650">${churn.n_arrived}</div></div>
         <div><div class="label" style="font-size:11px;color:var(--text-secondary)">Departed</div>
              <div style="font-size:19px;font-weight:650">${churn.n_departed}</div></div>
       </div>`);
    const list = (churn.arrived || []).slice(0, 5);
    if (list.length) {
      cCard.insertAdjacentHTML('beforeend',
        `<table><thead><tr><th>Largest arrivals</th><th class="num">Nodes</th></tr></thead><tbody>` +
        list.map(a => `<tr><td>${a.label || a.entity}</td><td class="num">${a.nodes}</td></tr>`).join('') +
        `</tbody></table>`);
    }
  }
  host.appendChild(cCard);

  /* --- provenance --- */
  const p = d.provenance;
  if (p) {
    const pCard = document.createElement('div');
    pCard.className = 'card';
    pCard.style.gridColumn = '1 / -1';
    pCard.innerHTML = `<h3>Collection provenance</h3>
      <p class="sub">Resolution rate and sample size. A jump in a metric that coincides with a GeoLite2 rebuild is a database change, not a network change.</p>
      <div class="legend">
        <span class="item"><i style="background:var(--series-1)"></i>ASN resolved %</span>
        <span class="item"><i style="background:var(--series-3)"></i>Country resolved %</span>
      </div>`;
    const box = document.createElement('div');
    box.className = 'chartbox';
    pCard.appendChild(box);
    pCard.insertAdjacentHTML('beforeend',
      `<p class="sub" style="margin:10px 0 0">GeoLite2 builds in this series: ${
        (p.maxmind_builds_seen || []).join(', ') || '--'}. Cap currently ${
        p.cap_binding ? 'binding (more nodes exist upstream than are sampled)' : 'not binding'}.</p>`);
    host.appendChild(pCard);
    lineChart(box, {
      dates: p.dates,
      series: [
        { name: 'ASN %', color: 'var(--series-1)', values: p.pct_asn_resolved },
        { name: 'Country %', color: 'var(--series-3)', values: p.pct_country_resolved },
      ],
      height: 150, directLabels: false, valueDigits: 1,
    });
  }
}

/* ======================= controls ======================= */
function wireControls() {
  const lvl = document.getElementById('level-picker');
  lvl.innerHTML = LEVELS.map(l =>
    `<button class="ghost" data-level="${l}" aria-pressed="${l === state.level}">${LEVEL_LABEL[l]}</button>`).join('');
  lvl.addEventListener('click', e => {
    const b = e.target.closest('button[data-level]');
    if (!b) return;
    state.level = b.dataset.level;
    [...lvl.querySelectorAll('button')].forEach(x =>
      x.setAttribute('aria-pressed', x.dataset.level === state.level));
    renderHistory(); renderForecasts(); renderDrift();
  });

  const rng = document.getElementById('range-picker');
  const RANGES = [[90, '90d'], [180, '180d'], [365, '1y'], [0, 'All']];
  rng.innerHTML = RANGES.map(([v, l]) =>
    `<button class="ghost" data-range="${v}" aria-pressed="${v === state.range}">${l}</button>`).join('');
  rng.addEventListener('click', e => {
    const b = e.target.closest('button[data-range]');
    if (!b) return;
    state.range = +b.dataset.range;
    [...rng.querySelectorAll('button')].forEach(x =>
      x.setAttribute('aria-pressed', +x.dataset.range === state.range));
    renderHistory();
  });

  const tv = document.getElementById('table-toggle');
  tv.addEventListener('click', () => {
    state.tableView = !state.tableView;
    tv.setAttribute('aria-pressed', state.tableView);
    tv.textContent = state.tableView ? 'Chart view' : 'Table view';
    renderHistory();
  });

  const th = document.getElementById('theme-toggle');
  th.addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme');
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('theme', next); } catch (e) {}
    redraw();
  });
}

function redraw() {
  renderHeadline(); renderKpis(); renderOutlook();
  renderEda(); renderComposition(); renderMap();
  renderTrends(); renderHistory(); renderLorenz(); renderForecasts(); renderDrift();
}

let rt = null;
window.addEventListener('resize', () => {
  clearTimeout(rt);
  rt = setTimeout(redraw, 160);
});

/* ======================= boot ======================= */
(async function main() {
  try {
    const t = localStorage.getItem('theme');
    if (t) document.documentElement.setAttribute('data-theme', t);
  } catch (e) {}

  const [meta, kpi, eda, series, forecasts, drift, trends, world] = await Promise.all(
    ['meta', 'kpi', 'eda', 'series', 'forecasts', 'drift', 'trends', 'world'].map(load));
  Object.assign(D, { meta, kpi, eda, series, forecasts, drift, trends, world });

  renderMeta();
  wireControls();
  redraw();
})();
