import { h } from './ui.js';

// Connection lifecycle states reported by the server (services/connection.py).
//   ● CONNECTED   ○ DISCONNECTED   ◐ CONNECTING / RECONNECTING   ● ERROR
export const CONN = {
  CONNECTED: ['', 'green', 'Connected'],
  DISCONNECTED: ['', 'grey', 'Disconnected'],
  CONNECTING: ['', 'amber', 'Connecting'],
  RECONNECTING: ['', 'amber', 'Reconnecting'],
  FAILED: ['', 'red', 'Error'],
};

export function connBadge(stateName) {
  const [glyph, color, label] = CONN[stateName] || CONN.DISCONNECTED;
  return h('span', { class: `conn ${color}`, 'data-state': stateName || 'DISCONNECTED' },
    h('span', { class: `dot ${color} conn-dot`, 'aria-hidden': 'true' }), h('span', { class: 'conn-l', text: label }));
}

export function timingLine(t) {
  if (!t) return '';
  const parts = [];
  for (const [k, label] of [['lookup', 'lookup'], ['config', 'config'], ['discovery', 'discovery'], ['connect', 'connect'], ['command', 'command']]) {
    if (t[k] !== undefined) parts.push(`${label} ${t[k]} ms`);
  }
  parts.push(`total ${t.total} ms`);
  return parts.join(' · ');
}
