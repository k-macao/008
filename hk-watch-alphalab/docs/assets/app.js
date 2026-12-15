'use strict';

const HKT = 'Asia/Hong_Kong';
const COLORS = {
  grid: '#0b3f50',
  gridStrong: '#155a6e',
  amber: '#ffd74a',
  cyan: '#23f0ff',
  green: '#5dff5d',
  red: '#ff5c5c',
  dim: '#7d91b3',
  up: '#ff5c5c',
  down: '#5dff5d',
};
const METRIC_SPECS = [
  { label: 'VWAP DEV', key: 'vwap_deviation_pct', kind: 'pct' },
  { label: 'VOL RATIO 20M', key: 'volume_ratio_20m', kind: 'ratio' },
  { label: 'ATR NORM', key: 'atr_norm_move', kind: 'ratio' },
  { label: 'BENCH 15M', key: 'benchmark_15m_ret_pct', kind: 'pct' },
  { label: 'SPREAD vs 2X', key: 'spread_vs_expected_2x_pct', kind: 'pct' },
  { label: 'RET 15M', key: 'ret_15m_pct', kind: 'pct' },
  { label: 'DAY VWAP', key: 'day_vwap', kind: 'price' },
];
const PRIORITIES = ['LOW', 'MEDIUM', 'HIGH', 'CRITICAL'];
const appState = { data: null, chartSymbol: null };

const dfClock = new Intl.DateTimeFormat('en-GB', {
  timeZone: HKT,
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});
const dfTime = new Intl.DateTimeFormat('en-GB', {
  timeZone: HKT,
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});
const dfShort = new Intl.DateTimeFormat('en-GB', {
  timeZone: HKT,
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
});
const dfDate = new Intl.DateTimeFormat('en-GB', {
  timeZone: HKT,
  day: '2-digit',
  month: '2-digit',
  year: 'numeric',
});

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[ch]));
}

function asNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function fmtNumber(value, minDigits, maxDigits) {
  const n = asNumber(value);
  if (n === null) return '--';
  return n.toLocaleString('en-US', {
    minimumFractionDigits: minDigits,
    maximumFractionDigits: maxDigits,
  });
}

function priceDecimals(n) {
  const a = Math.abs(n);
  if (a >= 1000) return 0;
  if (a >= 1) return 3;
  return 4;
}

function fmtPrice(value) {
  const n = asNumber(value);
  if (n === null) return '--';
  const d = priceDecimals(n);
  return fmtNumber(n, d, d);
}

function fmtSignedPrice(value) {
  const n = asNumber(value);
  if (n === null) return '--';
  const d = priceDecimals(n);
  return (n > 0 ? '+' : '') + fmtNumber(n, d, d);
}

function fmtPct(value) {
  const n = asNumber(value);
  if (n === null) return '--';
  return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
}

function fmtRatio(value) {
  const n = asNumber(value);
  if (n === null) return '--';
  return n.toFixed(2) + 'x';
}

function fmtCompact(value) {
  const n = asNumber(value);
  if (n === null) return '--';
  return new Intl.NumberFormat('en-US', {
    notation: 'compact',
    maximumFractionDigits: 2,
  }).format(n);
}

function fmtDateTime(iso) {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--';
  return dfDate.format(d) + ' ' + dfTime.format(d) + ' HKT';
}

function fmtTime(iso) {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--';
  return dfTime.format(d);
}

function signedClass(value) {
  const n = asNumber(value);
  if (n === null || n === 0) return '';
  return n > 0 ? 'up' : 'down';
}

function arrow(value) {
  const n = asNumber(value);
  if (n === null || n === 0) return '·';
  return n > 0 ? '▲' : '▼';
}

function priorityClass(priority) {
  const p = String(priority || 'LOW').toUpperCase();
  return PRIORITIES.includes(p) ? 'p-' + p : 'p-LOW';
}

function safeUrl(value) {
  const s = String(value || '');
  return /^https?:\/\//i.test(s) ? s : '#';
}

function metricCard(spec, metrics) {
  const value = metrics ? metrics[spec.key] : null;
  let text = '--';
  let cls = '';
  if (spec.kind === 'pct') {
    text = fmtPct(value);
    cls = signedClass(value);
  } else if (spec.kind === 'ratio') {
    text = fmtRatio(value);
  } else if (spec.kind === 'price') {
    text = fmtPrice(value);
  }
  return (
    '<div class="metric">' +
    '<div class="k">' + esc(spec.label) + '</div>' +
    '<div class="v ' + cls + '">' + esc(text) + '</div>' +
    '</div>'
  );
}

function renderWatchCard(symbol) {
  const quote = symbol.quote || null;
  const metrics = symbol.metrics || {};
  const changePct = quote ? quote.change_pct : null;
  const cls = signedClass(changePct);
  let quoteHtml = '';
  if (quote) {
    quoteHtml =
      '<div class="price ' + cls + '">' + esc(fmtPrice(quote.price)) + '</div>' +
      '<div class="chg-line ' + cls + '">' +
        esc(arrow(changePct)) + ' ' + esc(fmtPct(changePct)) +
        ' <span class="dim">(' + esc(fmtSignedPrice(quote.change)) + ')</span>' +
      '</div>' +
      '<div class="quote-meta">' +
        'OPEN ' + esc(fmtPrice(quote.open)) +
        ' · HIGH ' + esc(fmtPrice(quote.high)) +
        ' · LOW ' + esc(fmtPrice(quote.low)) +
        ' · PREV ' + esc(fmtPrice(quote.prev_close)) +
      '</div>' +
      '<div class="quote-meta">' +
        'QUOTE ' + esc(String(quote.source || '--').toUpperCase()) +
        ' @ ' + esc(fmtTime(quote.timestamp)) +
        ' · VOL ' + esc(fmtCompact(quote.volume)) +
      '</div>';
  } else {
    quoteHtml =
      '<div class="price dim">NO SIGNAL</div>' +
      '<div class="quote-meta">没有拿到实时行情，健康守卫已接管。</div>';
  }

  const benchmark = symbol.benchmark_quote ? symbol.benchmark_quote : null;
  const benchmarkHtml = benchmark
    ? '<div class="underlying-line">UNDERLYING · ' +
      esc(benchmark.name || benchmark.code || '--') +
      ' <strong>' + esc(fmtPrice(benchmark.price)) + '</strong> ' +
      '<span class="' + signedClass(benchmark.change_pct) + '">' +
        esc(fmtPct(benchmark.change_pct)) +
      '</span> @ ' + esc(String(benchmark.source || '--').toUpperCase()) +
      ' ' + esc(fmtTime(benchmark.timestamp)) + '</div>'
    : '';

  const metricsHtml = METRIC_SPECS.map((spec) => metricCard(spec, metrics)).join('');
  const metricsFoot =
    '<div class="metrics-foot">' +
      'METRICS @ ' + esc(fmtDateTime(symbol.metrics_timestamp)) +
      ' · SESSION ' + esc(symbol.metrics_session || symbol.session || '--') +
      (symbol.last_bar_timestamp ? ' · BAR ' + esc(fmtTime(symbol.last_bar_timestamp)) : '') +
    '</div>';

  return (
    '<article class="watch-card">' +
      '<div class="watch-head">' +
        '<div>' +
          '<div class="sym-name">' + esc(symbol.name || symbol.code || '--') + '</div>' +
          '<div class="sym-code">' +
            esc(symbol.code || '--') +
            ' · ' + esc(symbol.currency || '') +
            (symbol.leverage ? ' · ' + esc(symbol.leverage) + 'x' : '') +
            ' · BENCH ' + esc(symbol.benchmark || '--') +
          '</div>' +
        '</div>' +
        '<div class="quote-block">' + quoteHtml + '</div>' +
      '</div>' +
      '<div class="metrics">' + metricsHtml + '</div>' +
      metricsFoot +
      benchmarkHtml +
    '</article>'
  );
}

function renderHealth(data) {
  const h = data.health || {};
  const errors = Array.isArray(data.fetch_errors) ? data.fetch_errors : [];
  const paused = Boolean(h.paused);
  const healthy = Boolean(h.healthy);
  const statusText = paused ? 'PAUSED' : healthy ? 'OK' : 'WARN';
  const statusClass = paused ? 'red' : healthy ? 'green' : 'amber';
  const delay = asNumber(h.delay_seconds);
  const heartbeat = asNumber(h.heartbeat_age_seconds);
  const rows = [];
  rows.push(['STATUS', statusText]);
  rows.push(['SOURCE', String(h.source || '--').toUpperCase()]);
  rows.push(['QUOTE DELAY', delay === null ? '--' : delay.toFixed(1) + ' s']);
  rows.push(['HEARTBEAT', heartbeat === null ? '--' : heartbeat.toFixed(1) + ' s']);
  rows.push(['MARKET', h.market_open ? 'OPEN' : 'CLOSED']);
  rows.push(['REASON', h.reason || '--']);

  const kvHtml = rows.map(([k, v]) =>
    '<div class="kv"><span class="k">' + esc(k) + '</span>' +
    '<span class="v ' + (k === 'STATUS' ? statusClass : '') + '">' + esc(v) + '</span></div>'
  ).join('');

  let errorsHtml = '';
  if (errors.length) {
    errorsHtml =
      '<details class="feed-errors"><summary>FEED ERRORS (' + errors.length + ')</summary><ul>' +
      errors.map((e) =>
        '<li>' + esc(e.symbol || e.key || '--') + ' · ' +
        esc(String(e.provider || '--').toUpperCase()) + ': ' + esc(e.error || '') + '</li>'
      ).join('') +
      '</ul></details>';
  } else {
    errorsHtml = '<div class="muted-note">NO FEED ERRORS · 主备切换未报错</div>';
  }
  return (
    '<section class="panel">' +
      '<div class="panel-title">[ FEED HEALTH ]<span class="meta">' + esc(statusText) + '</span></div>' +
      kvHtml + errorsHtml +
    '</section>'
  );
}

function renderBenchmarks(data) {
  const benchmarks = Array.isArray(data.benchmarks) ? data.benchmarks : [];
  if (!benchmarks.length) {
    return (
      '<section class="panel"><div class="panel-title">[ UNDERLYING ]<span class="meta">REFERENCE</span></div>' +
      '<div class="empty">NO BENCHMARK CONFIGURED</div></section>'
    );
  }
  const rows = benchmarks.map((b) => {
    const q = b.quote || null;
    if (!q) {
      return '<div class="bench-row"><span class="bench-name">' + esc(b.name || b.code || '--') +
        '</span><span class="dim">NO SIGNAL</span></div>';
    }
    const cls = signedClass(q.change_pct);
    return (
      '<div class="bench-row">' +
        '<span class="bench-name">' + esc(b.name || b.code || '--') + ' ' +
          '<span class="dim">' + esc(b.code || '') + '</span></span>' +
        '<span><span class="bench-price">' + esc(fmtPrice(q.price)) + '</span> ' +
          '<span class="' + cls + '">' + esc(fmtPct(q.change_pct)) + '</span></span>' +
      '</div>' +
      '<div class="muted-note">' + esc(String(q.source || '--').toUpperCase()) +
        ' @ ' + esc(fmtTime(q.timestamp)) + '</div>'
    );
  }).join('');
  return (
    '<section class="panel"><div class="panel-title">[ UNDERLYING ]<span class="meta">REFERENCE</span></div>' +
    rows + '</section>'
  );
}

function renderAlerts(alerts) {
  const list = Array.isArray(alerts) ? alerts : [];
  if (!list.length) {
    return (
      '<section class="panel"><div class="panel-title">[ ALERT TAPE ]<span class="meta">TODAY</span></div>' +
      '<div class="empty">NO ALERTS TODAY · 今日暂无规则触发</div></section>'
    );
  }
  const items = list.map((alert) => {
    const isSystem = alert.kind === 'SYSTEM_HEALTH' || alert.rule_id === 'SYSTEM_HEALTH';
    const tagClass = isSystem ? 'sys' : priorityClass(alert.priority);
    const priorityText = isSystem ? 'SYS' : String(alert.priority || 'LOW').toUpperCase();
    return (
      '<div class="alert">' +
        '<div class="alert-top">' +
          '<span class="tag ' + tagClass + '">' + esc(priorityText) + '</span>' +
          '<strong>' + esc(alert.rule_name || alert.rule_id || '--') + '</strong>' +
          '<span class="alert-time">' + esc(fmtTime(alert.timestamp)) + ' HKT</span>' +
          (alert.symbol ? '<span class="dim">' + esc(alert.symbol) + '</span>' : '') +
        '</div>' +
        '<div class="alert-msg">' + esc(alert.message || '') + '</div>' +
      '</div>'
    );
  }).join('');
  return (
    '<section class="panel"><div class="panel-title">[ ALERT TAPE ]<span class="meta">TODAY</span></div>' +
    items + '</section>'
  );
}

function renderRules(data) {
  const rules = Array.isArray(data.rules) ? data.rules : [];
  const meta = [data.rules_generated_by, data.rules_version].filter(Boolean).join(' · ') || '--';
  if (!rules.length) {
    return (
      '<section class="panel"><div class="panel-title">[ RULES ]<span class="meta">' + esc(meta) + '</span></div>' +
      '<div class="empty">NO RULES LOADED</div></section>'
    );
  }
  const items = rules.map((rule) => {
    const conditions = Array.isArray(rule.conditions) ? rule.conditions : [];
    const condText = conditions.map((c) =>
      esc(c.metric) + ' ' + esc(c.op) + ' ' + esc(c.value)
    ).join(' · ');
    const cooldown = rule.cooldown_seconds === undefined ? '--' : rule.cooldown_seconds;
    const resetParts = [];
    if (rule.reset_metric) resetParts.push(rule.reset_metric);
    if (rule.reset_below !== undefined && rule.reset_below !== null) {
      resetParts.push('<' + rule.reset_below);
    }
    if (rule.reset_above !== undefined && rule.reset_above !== null) {
      resetParts.push('>' + rule.reset_above);
    }
    const resetText = resetParts.length ? resetParts.join(' ') : 'NONE';
    return (
      '<div class="rule">' +
        '<div class="rule-head">' +
          '<span class="tag ' + priorityClass(rule.priority) + '">' + esc(String(rule.priority || 'LOW')) + '</span>' +
          '<span class="rule-name"' + (rule.enabled === false ? ' style="color:var(--dim)"' : '') + '>' +
            esc(rule.name || rule.id || '--') + '</span>' +
          '<span class="rule-id">' + esc(rule.id || '') + '</span>' +
        '</div>' +
        '<div class="cond">' + condText + '</div>' +
        '<div class="cond">COOLDOWN ' + esc(cooldown) + 's · RESET ' + esc(resetText) + '</div>' +
      '</div>'
    );
  }).join('');
  return (
    '<section class="panel"><div class="panel-title">[ RULES ]<span class="meta">' + esc(meta) + '</span></div>' +
    items + '</section>'
  );
}

function renderPush(data) {
  const push = data.push || {};
  const slots = Array.isArray(push.slots) ? push.slots : [];
  const sent = Array.isArray(push.sent_today) ? push.sent_today : [];
  const slotHtml = slots.map((slot) => {
    const isSent = sent.includes(slot);
    return '<li class="push-slot' + (isSent ? ' sent' : '') + '">' + esc(slot) + '</li>';
  }).join('');
  const link = data.page_url
    ? '<div class="muted-note">PUBLISH: <a href="' + esc(safeUrl(data.page_url)) +
      '" target="_blank" rel="noopener">' + esc(data.page_url) + '</a></div>'
    : '';
  const lastResult = push.last_result
    ? '<div class="kv"><span class="k">LAST PUSH</span><span class="v">' + esc(push.last_result) + '</span></div>'
    : '';
  return (
    '<section class="panel">' +
      '<div class="panel-title">[ PUSH 3X/DAY ]<span class="meta">WECHAT · PUSHPLUS</span></div>' +
      '<ul class="push-list">' + (slotHtml || '<li class="empty">NO SLOTS</li>') + '</ul>' +
      '<div class="kv"><span class="k">NEXT SLOT</span><span class="v">' + esc(push.next_slot || '--') + '</span></div>' +
      '<div class="kv"><span class="k">LAST SUMMARY</span><span class="v">' + esc(fmtDateTime(push.last_summary_at)) + '</span></div>' +
      lastResult +
      '<div class="muted-note">每天 3 次汇总推送；盘中每 15 分钟更新 GitHub Pages 数据。</div>' +
      link +
    '</section>'
  );
}

function renderChartPanel(data) {
  const symbols = Array.isArray(data.symbols) ? data.symbols : [];
  const symbol = symbols.find((s) => Array.isArray(s.sparkline) && s.sparkline.length > 1) || symbols[0];
  appState.chartSymbol = symbol || null;
  const name = symbol ? (symbol.name || symbol.code || '--') : '--';
  const meta = symbol && symbol.quote ? 'LAST ' + fmtPrice(symbol.quote.price) : 'WAITING';
  return (
    '<section class="panel">' +
      '<div class="panel-title">[ INTRADAY TAPE ]<span class="meta">' + esc(name) + ' · ' + esc(meta) + '</span></div>' +
      '<div class="chart-wrap"><canvas id="price-chart" class="chart-canvas"></canvas></div>' +
      '<div class="muted-note">5 分钟连续交易 K 线 · 竞价时段价格不进入指标窗口</div>' +
    '</section>'
  );
}

function render(data) {
  appState.data = data;
  document.title = String(data.page_title || 'HK-WATCH // ALPHALAB');

  const health = data.health || {};
  const paused = Boolean(health.paused);
  const healthy = Boolean(health.healthy);
  const healthText = paused ? 'FEED: PAUSED' : healthy ? 'FEED: OK' : 'FEED: WARN';
  const healthClass = paused ? 'bad' : healthy ? 'ok' : 'warn';
  const session = String(data.session || 'CLOSED');
  const sessionClass = session === 'CONTINUOUS_AM' || session === 'CONTINUOUS_PM'
    ? 'ok'
    : session === 'PRE_OPEN_CAS' || session === 'CLOSING_UCM' || session === 'LUNCH_BREAK'
      ? 'warn'
      : '';
  const sessionBadge = document.getElementById('session-badge');
  sessionBadge.textContent = 'SESSION: ' + session + ' / ' + (data.session_label || '--');
  sessionBadge.className = 'badge ' + sessionClass;
  const healthBadge = document.getElementById('health-badge');
  healthBadge.textContent = healthText;
  healthBadge.className = 'badge ' + healthClass;
  const updated = document.getElementById('updated');
  updated.textContent = 'LAST SYNC: ' + fmtDateTime(data.generated_at);
  const sourceLine = document.getElementById('source-line');
  const errors = Array.isArray(data.fetch_errors) ? data.fetch_errors.length : 0;
  sourceLine.textContent = 'SOURCE: ' + String(health.source || '--').toUpperCase() +
    (errors ? ' · ' + errors + ' ERR' : '');

  const symbols = Array.isArray(data.symbols) ? data.symbols : [];
  const watchHtml = symbols.length
    ? symbols.map(renderWatchCard).join('')
    : '<div class="empty">NO WATCHLIST SYMBOLS</div>';
  const app = document.getElementById('app');
  app.innerHTML =
    '<div class="grid">' +
      '<div class="col-main">' +
        '<section class="panel">' +
          '<div class="panel-title">[ WATCHLIST ]<span class="meta">' +
            'RULES ' + esc(data.rules_version || '--') + ' · ' + esc(symbols.length) + ' SYMBOL(S)' +
          '</span></div>' +
          watchHtml +
        '</section>' +
        renderChartPanel(data) +
      '</div>' +
      '<aside class="col-side">' +
        renderHealth(data) +
        renderBenchmarks(data) +
        renderAlerts(data.alerts) +
        renderRules(data) +
        renderPush(data) +
      '</aside>' +
    '</div>';

  const footerVersion = document.getElementById('footer-version');
  if (footerVersion) {
    footerVersion.textContent =
      'WATCHLIST ' + (data.watchlist_version || '--') +
      ' · RULES ' + (data.rules_version || '--') +
      ' · ' + (data.rules_generated_by || '--') +
      ' · ' + (data.rules_version ? 'ALPHALAB CONTRACT' : '');
  }
  drawChart();
}

function drawChart() {
  const canvas = document.getElementById('price-chart');
  if (!canvas) return;
  const symbol = appState.chartSymbol;
  const points = symbol && Array.isArray(symbol.sparkline) ? symbol.sparkline : [];
  const rect = canvas.getBoundingClientRect();
  const cssW = Math.max(rect.width, 280);
  const cssH = Math.max(rect.height, 200);
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.floor(cssW * dpr);
  canvas.height = Math.floor(cssH * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);
  ctx.font = '11px "IBM Plex Mono", Consolas, "Courier New", monospace';
  ctx.textBaseline = 'middle';

  const valid = points
    .map((p) => ({ t: p.t, c: asNumber(p.c) }))
    .filter((p) => p.c !== null && p.t);
  if (valid.length < 2) {
    ctx.fillStyle = COLORS.dim;
    ctx.textAlign = 'center';
    ctx.fillText('NO INTRADAY BARS YET', cssW / 2, cssH / 2);
    return;
  }

  const pad = { left: 62, right: 14, top: 14, bottom: 24 };
  const plotW = cssW - pad.left - pad.right;
  const plotH = cssH - pad.top - pad.bottom;
  const minC = Math.min(...valid.map((p) => p.c));
  const maxC = Math.max(...valid.map((p) => p.c));
  const span = maxC - minC || Math.abs(maxC) * 0.01 || 1;
  const lo = minC - span * 0.08;
  const hi = maxC + span * 0.08;
  const x = (i) => pad.left + (valid.length === 1 ? 0.5 : i / (valid.length - 1)) * plotW;
  const y = (v) => pad.top + (1 - (v - lo) / (hi - lo)) * plotH;

  ctx.strokeStyle = COLORS.grid;
  ctx.fillStyle = COLORS.dim;
  ctx.lineWidth = 1;
  ctx.textAlign = 'right';
  for (let i = 0; i <= 4; i += 1) {
    const gy = pad.top + (plotH * i) / 4;
    ctx.beginPath();
    ctx.setLineDash([2, 4]);
    ctx.moveTo(pad.left, gy);
    ctx.lineTo(cssW - pad.right, gy);
    ctx.stroke();
    ctx.setLineDash([]);
    const value = hi - ((hi - lo) * i) / 4;
    ctx.fillText(fmtPrice(value), pad.left - 8, gy);
  }

  ctx.textAlign = 'left';
  ctx.fillText(fmtTime(valid[0].t).slice(0, 5), pad.left, cssH - 10);
  ctx.textAlign = 'right';
  ctx.fillText(fmtTime(valid[valid.length - 1].t).slice(0, 5), cssW - pad.right, cssH - 10);

  ctx.beginPath();
  valid.forEach((p, i) => {
    const px = x(i);
    const py = y(p.c);
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  });
  ctx.strokeStyle = COLORS.amber;
  ctx.lineWidth = 1.6;
  ctx.shadowColor = 'rgba(255, 215, 74, 0.55)';
  ctx.shadowBlur = 7;
  ctx.stroke();
  ctx.shadowBlur = 0;

  ctx.lineTo(x(valid.length - 1), pad.top + plotH);
  ctx.lineTo(x(0), pad.top + plotH);
  ctx.closePath();
  ctx.fillStyle = 'rgba(255, 215, 74, 0.07)';
  ctx.fill();

  const last = valid[valid.length - 1];
  const change = symbol && symbol.quote ? asNumber(symbol.quote.change_pct) : null;
  const dotColor = change === null ? COLORS.amber : change > 0 ? COLORS.up : change < 0 ? COLORS.down : COLORS.amber;
  ctx.beginPath();
  ctx.arc(x(valid.length - 1), y(last.c), 3.2, 0, Math.PI * 2);
  ctx.fillStyle = dotColor;
  ctx.fill();
  ctx.strokeStyle = '#001018';
  ctx.lineWidth = 1;
  ctx.stroke();
}

async function loadData() {
  const app = document.getElementById('app');
  try {
    const resp = await fetch('data/latest.json?ts=' + Date.now(), { cache: 'no-store' });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const data = await resp.json();
    render(data);
    document.body.classList.remove('stale');
  } catch (error) {
    if (!appState.data) {
      app.innerHTML = '<div class="fatal">LOAD FAILED: ' + esc(error && error.message ? error.message : String(error)) +
        '<br>RETRYING EVERY 60s ...</div>';
    } else {
      document.body.classList.add('stale');
      const updated = document.getElementById('updated');
      if (updated) updated.textContent = 'SYNC FAILED · RETRYING / LAST DATA: ' + fmtDateTime(appState.data.generated_at);
    }
  }
}

function tickClock() {
  const clock = document.getElementById('clock');
  if (clock) clock.textContent = dfClock.format(new Date()) + ' HKT';
}

let resizeTimer = null;
window.addEventListener('resize', () => {
  window.clearTimeout(resizeTimer);
  resizeTimer = window.setTimeout(drawChart, 120);
});

tickClock();
window.setInterval(tickClock, 1000);
loadData();
window.setInterval(loadData, 60 * 1000);
