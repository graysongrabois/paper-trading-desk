// The chart: candles, the brain's lines, "said yes" and "held" shading, trade markers, entry and break-even lines,
// and the analysis pane. It draws only array entries at or before the viewer clock K (no future bar is ever drawn).
import { usd } from './fmt.js';

const LW = window.LightweightCharts;
export const TONE = { a: '#a78bfa', b: '#22d3ee', c: '#8fa3c4', d: '#c9b07a', e: '#e39ac0' };
const OTHER = ['#6f7f95', '#93a0b4', '#5f7391', '#a39a86', '#7d8aa0', '#647189', '#b0a5c0', '#7a8c8c'];
const C = { up: '#2ebd85', down: '#f6465d', warn: '#f0b90b', blue: '#4c8dff', ink: '#e6ebf2', mute: '#8b98a9', line: '#232c38' };

export function lineDefs(data, sym) {
  // Every line this stock can show on the candles: the brain's own, what the model reads, then anything else logged.
  const A = data.symbols[sym] || { ov: {} }, spec = data.rule, seen = new Set(), out = [];
  for (const l of spec.lines) if (A.ov[l.key]) { out.push({ ...l, group: 'brain', color: TONE[l.tone] || TONE.a }); seen.add(l.key); }
  for (const l of spec.context_lines) if (A.ov[l.key]) { out.push({ ...l, group: 'context', color: TONE[l.tone] || TONE.c }); seen.add(l.key); }
  const label = k => k.startsWith('sma_') ? `${k.slice(4)}-bar average` : k.startsWith('hh_prev_') ? `highest high, last ${k.slice(8)} bars` : k.startsWith('ll_prev_') ? `lowest low, last ${k.slice(8)} bars` : k;
  const rank = k => (k.startsWith('sma_') ? 0 : k.startsWith('hh_') ? 1 : 2) * 1000 + parseInt(k.replace(/\D+/g, '') || '0', 10);
  Object.keys(A.ov).filter(k => !seen.has(k)).sort((x, y) => rank(x) - rank(y)).forEach((k, i) => out.push({ key: k, label: label(k), group: 'other', color: OTHER[i % OTHER.length] }));
  return out;
}

export class Chart {
  constructor(el, hooks) { this.el = el; this.hooks = hooks; this.chart = null; }

  destroy() {
    if (this.chart) { this.chart.remove(); this.chart = null; }
    this.main = null; this.lines = {}; this.pane = {}; this.priceLines = []; this.markers = null; this.box = null; this.times = [];
  }

  // Trade replay. `t` is one finished trade from the data (or null). Nothing of the exit is drawn until the viewer clock reaches it.
  setFocus(t) { this.focus = t || null; }
  zoomTo(a, b) {
    if (!this.chart || !this.times.length) return;
    const idx = k => { const t = this.ts[Math.max(0, Math.min(this.ts.length - 1, k))]; let i = this.times.findIndex(x => x >= t); return i < 0 ? this.times.length - 1 : i; };
    this.chart.timeScale().setVisibleLogicalRange({ from: idx(a) - 0.5, to: idx(b) + 0.5 });
  }

  load(data, sym, view) {
    this.destroy();
    this.data = data; this.sym = sym; this.view = view;
    const A = this.A = data.symbols[sym];
    if (!A || !data.n_bars) return;
    this.ts = data.clock.ts;
    this.tsToK = new Map(this.ts.map((t, i) => [t, i]));
    const chart = this.chart = LW.createChart(this.el, {
      autoSize: true,
      layout: { background: { type: 'solid', color: 'transparent' }, textColor: C.mute, fontSize: 11,
        fontFamily: '-apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, system-ui, sans-serif',
        panes: { separatorColor: C.line, separatorHoverColor: 'rgba(76,141,255,.25)', enableResize: true } },
      grid: { vertLines: { color: '#141a22' }, horzLines: { color: '#141a22' } },
      rightPriceScale: { borderColor: C.line },
      timeScale: { borderColor: C.line, timeVisible: data.track !== 'daily', secondsVisible: false, rightOffset: 4, minBarSpacing: 1.5 },
      crosshair: { mode: LW.CrosshairMode.Normal, vertLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' }, horzLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' } },
    });
    const shade = (id, color) => {
      const s = chart.addSeries(LW.HistogramSeries, { priceScaleId: id, color, lastValueVisible: false, priceLineVisible: false, priceFormat: { type: 'volume' } });
      s.priceScale().applyOptions({ scaleMargins: { top: 0, bottom: 0 } });
      return s;
    };
    this.shadeYes = shade('yes', 'rgba(167,139,250,0.13)');
    this.shadeHeld = shade('held', 'rgba(76,141,255,0.12)');
    // trade replay: a box from the entry price to the exit price over the bars the trade was open (drawn only once the viewer clock has reached the exit)
    this.box = chart.addSeries(LW.BaselineSeries, { lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, visible: false });
    this.main = data.has_ohlc
      ? chart.addSeries(LW.CandlestickSeries, { upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down, priceLineColor: '#55637a' })
      : chart.addSeries(LW.LineSeries, { color: '#c9d3de', lineWidth: 2, priceLineColor: '#55637a' });
    this.defs = lineDefs(data, sym);
    for (const d of this.defs) {
      this.lines[d.key] = chart.addSeries(LW.LineSeries, { color: d.color, lineWidth: d.group === 'brain' ? 2 : 1, priceLineVisible: false, lastValueVisible: false,
        crosshairMarkerVisible: false, visible: !!view.ov[d.key] });
    }
    const spec = data.rule.pane;
    if (spec) {
      const fmt = { type: 'custom', minMove: 0.01, formatter: v => v.toFixed(1) + (spec.unit === '%' ? '%' : '') };
      for (const s of spec.series) {
        if (!A.pane[s.key]) continue;
        this.pane[s.key] = chart.addSeries(LW.LineSeries, { color: TONE[s.tone] || TONE.a, lineWidth: s.style === 'threshold' ? 1 : 2,
          lineStyle: s.style === 'threshold' ? LW.LineStyle.Dashed : LW.LineStyle.Solid, priceLineVisible: false, lastValueVisible: s.style !== 'threshold',
          crosshairMarkerVisible: s.style !== 'threshold', priceFormat: fmt }, 1);
      }
      const first = Object.values(this.pane)[0];
      if (first && spec.zero) first.createPriceLine({ price: 0, color: '#3a4656', lineWidth: 1, lineStyle: LW.LineStyle.Solid, axisLabelVisible: false, title: '' });
      if (spec.strip && A.pane[spec.strip.key] && first) {
        this.strip = chart.addSeries(LW.HistogramSeries, { priceScaleId: 'strip', lastValueVisible: false, priceLineVisible: false, priceFormat: { type: 'volume' } }, 1);
        this.strip.priceScale().applyOptions({ scaleMargins: { top: 0.93, bottom: 0 } });
      } else this.strip = null;
      const panes = chart.panes();
      if (panes[1]) { panes[0].setStretchFactor(3); panes[1].setStretchFactor(spec.series.length > 2 ? 1.9 : 1.5); }
    }
    this.markers = LW.createSeriesMarkers(this.main, []);
    chart.subscribeCrosshairMove(p => this.hooks.onHover(p && p.time != null && this.tsToK.has(p.time) ? this.tsToK.get(p.time) : null));
    chart.subscribeClick(p => { if (p && p.time != null && this.tsToK.has(p.time)) this.hooks.onClick(this.tsToK.get(p.time)); });
    this.fitNext = true;
  }

  setVisible(key, on) { if (this.lines && this.lines[key]) this.lines[key].applyOptions({ visible: on }); }

  setK(K, view) {
    if (!this.chart) return;
    if (view) this.view = view;
    const A = this.A, ts = this.ts, v = this.view;
    const upto = Math.min(K, ts.length - 1);
    const pts = (arr, f) => { const out = []; if (!arr) return out; for (let k = 0; k <= upto; k++) { const x = arr[k]; if (x != null) { const p = f(k, x); if (p) out.push(p); } } return out; };
    const mainPts = pts(A.c, (k, c) => this.data.has_ohlc
      ? (A.o[k] != null ? { time: ts[k], open: A.o[k], high: A.h[k], low: A.l[k], close: c } : { time: ts[k], open: c, high: c, low: c, close: c })
      : { time: ts[k], value: c });
    this.main.setData(mainPts);
    this.times = mainPts.map(x => x.time);
    const f = this.focus;
    if (f && f.symbol === this.sym && f.entry_k != null && f.exit_k <= upto) {
      const win = f.net_usd >= 0, rgb = win ? '46,189,133' : '246,70,93', fill = `rgba(${rgb},.20)`, line = `rgba(${rgb},.9)`;
      this.box.applyOptions({ visible: true, baseValue: { type: 'price', price: f.entry_px }, topLineColor: line, bottomLineColor: line,
        topFillColor1: fill, topFillColor2: fill, bottomFillColor1: fill, bottomFillColor2: fill });
      const bp = []; for (let k = f.entry_k; k <= f.exit_k; k++) if (A.c[k] != null) bp.push({ time: ts[k], value: f.exit_px });
      this.box.setData(bp);
    } else { this.box.setData([]); this.box.applyOptions({ visible: false }); }
    this.shadeYes.setData(v.shadeYes ? pts(A.yes, (k, y) => (y ? { time: ts[k], value: 1 } : null)) : []);
    this.shadeHeld.setData(v.shadeHeld ? pts(A.pos, (k, p) => (p ? { time: ts[k], value: 1 } : null)) : []);
    for (const d of this.defs) this.lines[d.key].setData(pts(A.ov[d.key], (k, x) => ({ time: ts[k], value: x })));
    for (const key of Object.keys(this.pane)) this.pane[key].setData(pts(A.pane[key], (k, x) => ({ time: ts[k], value: x })));
    if (this.strip) this.strip.setData(pts(A.pane[this.data.rule.pane.strip.key], (k, ok) => ({ time: ts[k], value: 1, color: ok ? 'rgba(34,211,238,.55)' : 'rgba(240,185,11,.28)' })));
    // markers: this stock's fills and blocked orders, and any halt, up to K
    const ms = [], halts = new Set();
    if (v.markers) {
      for (const m of this.data.markers) {
        if (m.k > upto || (m.symbol && m.symbol !== this.sym) || A.c[m.k] == null) continue;
        if (m.kind === 'buy') ms.push({ time: ts[m.k], position: 'belowBar', shape: 'arrowUp', color: C.blue, text: 'BUY ' + m.px.toFixed(2) });
        else if (m.kind === 'sell') {
          const t = this.data.trades.find(x => x.symbol === this.sym && x.exit_k === m.k);
          ms.push({ time: ts[m.k], position: 'aboveBar', shape: 'arrowDown', color: t ? (t.net_usd >= 0 ? C.up : C.down) : C.ink, text: t ? 'SELL ' + usd(t.net_usd) : 'SELL' });
        } else if (m.kind === 'blocked' && m.symbol) ms.push({ time: ts[m.k], position: 'aboveBar', shape: 'square', color: C.warn, text: 'blocked' });
        else if (m.kind === 'halt' && !halts.has(m.k)) { halts.add(m.k); ms.push({ time: ts[m.k], position: 'aboveBar', shape: 'square', color: C.down, text: 'HALT' }); }
      }
      ms.sort((x, y) => x.time - y.time);
    }
    this.markers.setMarkers(ms);
    for (const l of this.priceLines) this.main.removePriceLine(l);
    this.priceLines = [];
    if (v.posLines && A.pos[upto] && A.entry[upto] != null) {
      this.priceLines.push(this.main.createPriceLine({ price: A.entry[upto], color: C.blue, lineWidth: 1, lineStyle: LW.LineStyle.Dashed, axisLabelVisible: true, title: 'in  ' + usd(A.open[upto]) }));
      if (A.be[upto] != null) this.priceLines.push(this.main.createPriceLine({ price: A.be[upto], color: C.warn, lineWidth: 1, lineStyle: LW.LineStyle.SparseDotted, axisLabelVisible: false, title: 'break-even' }));
    }
    if (this.fitNext) { this.chart.timeScale().fitContent(); this.fitNext = false; }
  }

  fit() { if (this.chart) this.chart.timeScale().fitContent(); }
  paneTop() { try { const p = this.chart && this.chart.panes(); return p && p[1] ? p[0].getHeight() + 6 : null; } catch (e) { return null; } }
}
