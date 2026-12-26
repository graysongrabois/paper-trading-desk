// Formatting only. Every number shown comes from the server (viewer/cockpit.py); nothing here computes money.
const MINUS = '−';
export const sign = x => (x < 0 ? MINUS : '+');
export const usd = (x, d = 2) => (x == null ? '—' : sign(x) + '$' + Math.abs(x).toFixed(d));
export const money = (x, d = 2) => (x == null ? '—' : '$' + Math.abs(x).toFixed(d));
export const pct = (x, d = 2) => (x == null ? '—' : sign(x) + Math.abs(x).toFixed(d) + '%');
export const px = (x, d = 2) => (x == null ? '—' : (+x).toFixed(d));
export const cls = x => (x == null || Math.abs(x) < 0.005 ? 'flat' : x > 0 ? 'up' : 'down');
export const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
export const vol = v => (v == null ? '—' : v >= 1e6 ? (v / 1e6).toFixed(2) + 'M' : v >= 1e3 ? (v / 1e3).toFixed(1) + 'K' : String(Math.round(v)));
export const mmss = s => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
export const unitVal = (v, unit) => (v == null ? '—' : unit === '%' ? v.toFixed(1) + '%' : unit === 'bp' ? v.toFixed(1) + ' bp' : v.toFixed(2));

const P = {
  play: '<polygon points="6 4 20 12 6 20 6 4"/>',
  pause: '<line x1="8" y1="5" x2="8" y2="19"/><line x1="16" y1="5" x2="16" y2="19"/>',
  back: '<polyline points="15 6 9 12 15 18"/>',
  fwd: '<polyline points="9 6 15 12 9 18"/>',
  start: '<polyline points="18 6 12 12 18 18"/><line x1="7" y1="6" x2="7" y2="18"/>',
  next: '<polyline points="6 6 12 12 6 18"/><polyline points="13 6 19 12 13 18"/>',
  prev: '<polyline points="18 6 12 12 18 18"/><polyline points="11 6 5 12 11 18"/>',
  down: '<polyline points="6 9 12 15 18 9"/>',
  up: '<polyline points="6 15 12 9 18 15"/>',
  x: '<line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 1-1 1.7"/><line x1="12" y1="17" x2="12" y2="17.01"/>',
  layers: '<polygon points="12 3 21 8 12 13 3 8 12 3"/><polyline points="3 13 12 18 21 13"/>',
  fit: '<polyline points="4 9 4 4 9 4"/><polyline points="20 9 20 4 15 4"/><polyline points="4 15 4 20 9 20"/><polyline points="20 15 20 20 15 20"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="1.5"/>',
  power: '<path d="M12 3v9"/><path d="M6.4 6.6a8 8 0 1 0 11.2 0"/>',
  brain: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>',
  plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
};
export const icon = n => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${P[n] || ''}</svg>`;
