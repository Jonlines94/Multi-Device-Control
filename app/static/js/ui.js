// DOM helpers. Everything is built with textContent (never innerHTML), so device
// names, notes and app names can never inject markup.

// ---- sentence case for interface chrome ------------------------------------------------- //
// The interface labels are written in the code as ALL CAPS in many places. The visual system
// uses sentence case, so UI-chrome strings (buttons, headings, table headers, labels, toasts)
// are normalised here. Only strings that are ENTIRELY upper case are touched, and only for
// chrome element types, so device names, group names and notes are never altered.
const KEEP = { tv: 'TV', atv: 'ATV', ip: 'IP', pin: 'PIN', pyatv: 'pyatv', mrp: 'MRP', mdns: 'mDNS', dns: 'DNS', tls: 'TLS', ok: 'OK',
  api: 'API', ssid: 'SSID', id: 'ID', cidr: 'CIDR', url: 'URL', tvos: 'tvOS', os: 'OS', hdmi: 'HDMI', cec: 'CEC', led: 'LED', usb: 'USB',
  wifi: 'Wi-Fi', 'wi-fi': 'Wi-Fi', lan: 'LAN', vlan: 'VLAN', adb: 'ADB', mac: 'MAC', uuid: 'UUID', sqlite: 'SQLite', json: 'JSON', csv: 'CSV',
  apple: 'Apple', google: 'Google', android: 'Android', netflix: 'Netflix', youtube: 'YouTube', plex: 'Plex', spotify: 'Spotify',
  companion: 'Companion', airplay: 'AirPlay', bonjour: 'Bonjour', lines: 'Lines', dev: 'Dev', v2: 'v2', ms: 'ms' };
export function tc(str) {
  if (typeof str !== 'string' || str.length < 2) return str;
  const letters = str.replace(/[^A-Za-z]/g, '');
  if (letters.length < 2 || letters !== letters.toUpperCase()) return str;     // already mixed case: leave it
  let out = str.replace(/\s*[→▸›»]+\s*$/u, '').replace(/…$/u, '…');
  out = out.toLowerCase().replace(/[a-z][a-z0-9-]*/g, (w) => (KEEP[w] !== undefined ? KEEP[w] : w));
  return out.replace(/^[^A-Za-z]*([a-z])/, (m, c) => m.slice(0, -1) + c.toUpperCase());
}
// Native append / prepend / replaceChildren would print the word "null" for a null argument;
// the page builders use `cond ? node : null` everywhere, so drop empty values globally.
for (const m of ['append', 'prepend', 'replaceChildren']) {
  const orig = Element.prototype[m];
  Element.prototype[m] = function (...nodes) { return orig.apply(this, nodes.filter((n) => n !== null && n !== undefined && n !== false)); };
}
const CHROME = new Set(['button', 'label', 'h1', 'h2', 'h3', 'h4', 'th', 'summary', 'legend']);
const CHROME_CLASS = /(^|\s)(section-title|sub-title|kv-label|btn|seg-btn|modal-title|method-title|step-title|check-word|sys-label|wiz-title)(\s|$)/;

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  const chrome = CHROME.has(tag) || (props && typeof props.class === 'string' && CHROME_CLASS.test(props.class));
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = chrome ? tc(v) : v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k in el && k !== 'list') { try { el[k] = v; } catch (e) { el.setAttribute(k, v); } }
      else el.setAttribute(k, v === true ? '' : v);
    }
  }
  append(el, children);
  return el;
}

export function append(el, children) {
  const chrome = el.tagName && (CHROME.has(el.tagName.toLowerCase()) || CHROME_CLASS.test(el.className || ''));
  for (const c of children.flat(Infinity)) {
    if (c === undefined || c === null || c === false) continue;
    el.appendChild(c instanceof Node ? c : document.createTextNode(chrome ? tc(String(c)) : String(c)));
  }
  return el;
}

export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

export function toast(message, kind = 'info', ms = 3600) {
  const root = document.getElementById('toasts');
  const t = h('div', { class: `toast ${kind}`, text: tc(String(message)) });
  root.appendChild(t);
  setTimeout(() => { t.style.opacity = '0'; t.style.transition = 'opacity .25s'; setTimeout(() => t.remove(), 280); }, ms);
}

const OPEN_MODALS = new Set();
// 0.29.3: a pop-up belongs to the page it was opened on - moving to another page closes it
export function closeAllModals() { [...OPEN_MODALS].forEach((m) => m.close()); }

export function openModal({ title, name, sub, body, footer, wide = false, onClose }) {
  const root = document.getElementById('modal-root');
  const back = h('div', { class: 'modal-back', role: 'dialog', 'aria-modal': 'true' });
  const bodyEl = h('div', { class: 'modal-body' }, body);
  const footEl = h('div', { class: 'modal-foot' }, footer);
  const head = h('div', { class: 'modal-head' },
    h('div', null,
      h('div', { class: 'modal-title', text: title }),
      name ? h('div', { class: 'modal-sub' }, name, sub ? h('small', { text: sub }) : null) : null),
    h('button', { class: 'modal-x', type: 'button', 'aria-label': 'Close', text: '×', onclick: () => api.close() }));
  const box = h('div', { class: 'modal' + (wide ? ' wide' : '') }, head, bodyEl, footer ? footEl : null);
  back.appendChild(box);
  let closed = false;
  const onKey = (e) => { if (e.key === 'Escape') api.close(); };
  const api = {
    el: box, bodyEl, footEl,
    close() {
      if (closed) return; closed = true;
      OPEN_MODALS.delete(api);
      document.removeEventListener('keydown', onKey);
      back.remove();
      if (onClose) onClose();
    },
    setBody(...nodes) { clear(bodyEl); append(bodyEl, nodes); },
    setFooter(...nodes) { clear(footEl); append(footEl, nodes); },
  };
  back.addEventListener('mousedown', (e) => { if (e.target === back) api.close(); });
  document.addEventListener('keydown', onKey);
  root.appendChild(back);
  OPEN_MODALS.add(api);
  return api;
}

export function confirmDialog({ title, message, confirmLabel = 'Confirm', danger = false, detail }) {
  return new Promise((resolve) => {
    let settled = false;
    const done = (v) => { if (!settled) { settled = true; resolve(v); } };
    const m = openModal({
      title, body: [h('p', { text: message, style: { margin: '0 0 6px' } }),
        detail ? h('div', { class: 'mono', text: detail, style: { fontSize: '20px', letterSpacing: '.12em', padding: '14px 0 4px', color: 'var(--accent)' } }) : null],
      footer: [
        h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => { done(false); m.close(); } }),
        h('button', { class: 'btn ' + (danger ? 'danger' : 'primary'), type: 'button', text: confirmLabel, onclick: () => { done(true); m.close(); } }),
      ],
      onClose: () => done(false),
    });
  });
}

export function timeAgo(iso) {
  if (!iso) return 'never';
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 5) return 'just now';
  if (s < 60) return `${s}s ago`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const hr = Math.round(m / 60);
  if (hr < 48) return `${hr} h ago`;
  return `${Math.round(hr / 24)} d ago`;
}

export function statusColor(status) {
  return status === 'online' ? 'green' : status === 'offline' ? 'red' : 'grey';
}

export function statusLine(color, text) {
  return h('div', { class: `status-line ${color}` }, h('span', { class: `dot ${color}` }), tc(text));
}

export function spinner() { return h('span', { class: 'spinner', 'aria-hidden': 'true' }); }

// Disable a button and show a spinner while an async action runs.
export async function busy(btn, fn) {
  if (btn.disabled) return;
  const label = btn.textContent;
  btn.disabled = true;
  clear(btn); append(btn, [spinner(), label]);
  try { return await fn(); } finally {
    clear(btn); btn.textContent = label; btn.disabled = false;
  }
}

export function kv(label, value, mono = false) {
  return h('div', null,
    h('div', { class: 'kv-label', text: label }),
    value instanceof Node ? h('div', { class: 'kv-val' }, value)
      : h('div', { class: 'kv-val' + (mono ? ' mono' : ''), text: value === undefined || value === null || value === '' ? '—' : String(value) }));
}

// Per-device result list used by the remote, mass control and applications.
export function renderResults(container, results, { title = 'Results', nameOf } = {}) {
  clear(container);
  if (!results || !results.length) return container;
  const ok = results.filter((r) => r.ok).length;
  container.appendChild(h('div', { class: 'results-head rh' },
    h('span', { text: tc(title) }), h('span', { text: `${ok} / ${results.length} ok` })));
  for (const r of results) {
    const name = (nameOf && nameOf(r)) || r.name;
    let cls = 'ok', label = 'Success';
    if (!r.ok) { cls = 'fail'; label = 'Failed'; } else if (r.verify) { cls = 'verify'; label = 'Accepted'; }
    const row = h('div', { class: 'result-row' },
      h('span', { class: 'rname', text: name }),
      h('span', { class: `rstat ${cls}`, text: `${label}${r.duration_ms ? ' · ' + r.duration_ms + ' ms' : ''}` }));
    if (!r.ok) row.appendChild(h('span', { class: 'rsub', text: r.message }));
    else if (r.verify) row.appendChild(h('span', { class: 'rsub', text: 'Accepted by pyatv – confirm visually on the Apple TV' }));
    else if (r.protocol) row.appendChild(h('span', { class: 'rsub', text: `via ${r.protocol}` }));
    container.appendChild(row);
  }
  return container;
}

// ---- onboarding state ladder: NETWORK REACHABLE -> IDENTIFIED -> PAIRED -> CONTROLLABLE ---- //
// DISCOVERED / MANAGED / PAIRED / CONNECTED are different facts; the ladder shows how far the
// network-and-pairing side has got, in the platform's own words.
const LADDER_KEYS = ['reachable', 'identified', 'paired', 'controllable'];
export const LADDER = [['reachable', 'NETWORK REACHABLE'], ['identified', 'APPLE TV IDENTIFIED'],
  ['paired', 'APPLE TV PAIRED'], ['controllable', 'APPLE TV CONTROLLABLE']];

export function ladder(netState, provider) {
  if (!netState) return h('span', { class: 'faint', text: 'Not checked yet' });
  if (netState === 'unreachable') return h('span', { class: 'ladder' }, h('span', { class: 'rung bad', text: 'Unreachable' }));
  const reached = LADDER_KEYS.indexOf(netState);
  const names = ['Reachable', 'Identified', 'Paired', 'Controllable'];
  const noun = provider === 'ANDROID_TV' ? 'Device' : 'Apple TV';
  return h('span', { class: 'ladder' }, names.map((label, i) =>
    h('span', { class: 'rung' + (i <= reached ? ' on' : ''), title: i === 0 ? 'Network reachable' : `${noun} ${label.toLowerCase()}`, text: label })));
}

export const PLATFORM = { APPLE_TV: ['Apple TV', 'Apple TV'], ANDROID_TV: ['Google TV / Android TV', 'Google TV'] };
export const platformName = (p) => (PLATFORM[p] || PLATFORM.APPLE_TV)[0];
export const platformShort = (p) => (PLATFORM[p] || PLATFORM.APPLE_TV)[1];
export const platformBadge = (p, compact = false) => h('span', { class: `badge platform ${p === 'ANDROID_TV' ? 'android' : 'apple'}`, title: platformName(p), text: compact ? (p === 'ANDROID_TV' ? 'Google TV' : 'Apple TV') : platformShort(p) });

export function methodLabel(m) {
  return ({ 'mdns-multicast': 'Automatic discovery (multicast)', 'mdns-unicast': 'Direct query to the IP (unicast)',
    'ip-probe': 'IP address check (no mDNS)', 'cached-services': 'Saved service information',
    'androidtv-tls': 'Android TV Remote service (identified by protocol)', 'androidtv-mdns': 'Bonjour (Android TV)' })[m] || (m || '—');
}
