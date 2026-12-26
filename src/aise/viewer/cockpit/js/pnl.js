// The profit-and-loss line (dock tab "P&L"): net result after costs, bar by bar, with a dot at every finished trade.
// Like the main chart it draws only entries at or before the viewer clock K. Every number comes from the server.
import { usd, pct, cls, esc } from './fmt.js';

const LW = window.LightweightCharts;
let chart = null, net = null, hold = null, marks = null, host = null, fit = true, tsToK = new Map(), hooks = {}, hoverK = null, last = null;

export function init(h) { hooks = h; }
export function destroy() { if (chart) chart.remove(); chart = net = hold = marks = host = null; hoverK = null; }

export function sync(S) {
  const el = document.getElementById('pnlchart'), d = S.data;
  if (!el || !d || !d.n_bars) { destroy(); return; }
  const P = d.portfolio, ts = d.clock.ts, K = Math.min(S.K, ts.length - 1);
  if (host !== el) {
    destroy(); host = el; fit = true;
    chart = LW.createChart(el, {
      autoSize: true,
      layout: { background: { type: 'solid', color: 'transparent' }, textColor: '#8b98a9', fontSize: 11, attributionLogo: false,
        fontFamily: '-apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, system-ui, sans-serif' },
      grid: { vertLines: { color: '#141a22' }, horzLines: { color: '#141a22' } },
      rightPriceScale: { borderColor: '#232c38' },
      timeScale: { borderColor: '#232c38', timeVisible: d.track !== 'daily', secondsVisible: false, rightOffset: 3 },
      crosshair: { mode: LW.CrosshairMode.Normal, vertLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' }, horzLine: { color: '#4a5668', labelBackgroundColor: '#2a3442' } },
      handleScale: false, handleScroll: false,
    });
    const fmt = { type: 'custom', minMove: 0.01, formatter: v => usd(v) };
    hold = chart.addSeries(LW.LineSeries, { color: '#6f7f95', lineWidth: 1, lineStyle: LW.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat: fmt });
    net = chart.addSeries(LW.BaselineSeries, { baseValue: { type: 'price', price: 0 }, lineWidth: 2, priceFormat: fmt, priceLineVisible: false,
      topLineColor: '#2ebd85', topFillColor1: 'rgba(46,189,133,.30)', topFillColor2: 'rgba(46,189,133,.04)',
      bottomLineColor: '#f6465d', bottomFillColor1: 'rgba(246,70,93,.04)', bottomFillColor2: 'rgba(246,70,93,.30)' });
    net.createPriceLine({ price: 0, color: '#3a4656', lineWidth: 1, lineStyle: LW.LineStyle.Solid, axisLabelVisible: false, title: '' });
    marks = LW.createSeriesMarkers(net, []);
    chart.subscribeCrosshairMove(p => { const k = p && p.time != null && tsToK.has(p.time) ? tsToK.get(p.time) : null; if (k !== hoverK) { hoverK = k; if (last) summary(last); } });
    chart.subscribeClick(p => { if (p && p.time != null && tsToK.has(p.time)) hooks.onClick(tsToK.get(p.time)); });
  }
  tsToK = new Map(ts.map((t, i) => [t, i]));
  const line = arr => { const out = []; for (let k = 0; k <= K; k++) if (arr[k] != null) out.push({ time: ts[k], value: arr[k] }); return out; };
  net.setData(line(P.net));
  hold.setData(line(P.hold));
  const ms = d.trades.filter(t => t.exit_k <= K).map(t => ({ time: ts[t.exit_k], position: t.net_usd >= 0 ? 'aboveBar' : 'belowBar', shape: 'circle',
    color: t.net_usd >= 0 ? '#2ebd85' : '#f6465d', text: `${t.symbol} ${usd(t.net_usd)}` })).sort((a, b) => a.time - b.time);
  if (ms.length > 6) ms.forEach(m => { m.text = ''; });              // many trades: dots only, the readout names the ones under the pointer
  marks.setMarkers(ms);
  if (fit) { chart.timeScale().fitContent(); fit = false; }
  last = S; summary(S);
}

function summary(S) {
  const el = document.getElementById('pnlsum'), d = S.data; if (!el || !d) return;
  const P = d.portfolio, K = Math.min(S.K, d.n_bars - 1), k = hoverK != null && hoverK <= K ? hoverK : K;
  let hi = 0, lo = 0;
  for (let i = 0; i <= K; i++) { if (P.net[i] > P.net[hi]) hi = i; if (P.net[i] < P.net[lo]) lo = i; }
  const here = d.trades.filter(t => t.exit_k === k).map(t => `${esc(t.symbol)} <b class="${cls(t.net_usd)}">${usd(t.net_usd)}</b>`).join(', ');
  el.innerHTML = `<span data-tip="pnlread"><b>${d.clock.et[k]}</b> ET${k === K ? '' : ' (under the pointer)'}</span>${here ? `<span>sold here: ${here}</span>` : ''}
    <span>net after costs <b class="${cls(P.net[k])}">${usd(P.net[k])} (${pct(P.net_pct[k])})</b></span>
    <span>finished trades <b class="${cls(P.realized[k])}">${usd(P.realized[k])}</b> · still open <b class="${cls(P.open[k])}">${usd(P.open[k])}</b></span>
    <span><i class="key dash"></i>just holding <b class="${cls(P.hold[k])}">${usd(P.hold[k])}</b></span>
    <span class="mute">best ${usd(P.net[hi])} at ${esc(d.clock.et[hi])} · worst ${usd(P.net[lo])} at ${esc(d.clock.et[lo])}</span>
    <span class="mute">● a finished trade: click it to replay that trade</span>`;
}
