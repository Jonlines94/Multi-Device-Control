// THEME (0.30.1): system (follows the computer's light / dark setting, live) | dark | light.
// The last choice is also kept in this window's storage so the right colours show before the server answers.
const KEY = 'linesdev.theme';
const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
let mode = 'system';

function paint() {
  const light = mode === 'light' || (mode === 'system' && !!(mq && mq.matches));
  document.documentElement.classList.toggle('light', light);
}

export function applyTheme(m) {
  mode = ['system', 'dark', 'light'].includes(m) ? m : 'system';
  try { localStorage.setItem(KEY, mode); } catch { /* storage may be off */ }
  paint();
}

export function themeMode() { return mode; }

try { mode = localStorage.getItem(KEY) || 'system'; } catch { mode = 'system'; }
paint();
if (mq) { const on = () => { if (mode === 'system') paint(); }; if (mq.addEventListener) mq.addEventListener('change', on); else if (mq.addListener) mq.addListener(on); }
