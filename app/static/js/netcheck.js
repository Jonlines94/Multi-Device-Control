import { h, ladder } from './ui.js';

// Renders the result of POST /api/diagnostics/ip (or the `diagnostics` part of
// POST /api/discover/ip): the check list, where the device is on the
// reachable -> identified -> paired -> controllable ladder, the likely cause and
// what to try. Everything is text; nothing from the network is ever markup.
const COLOR = { pass: 'green', fail: 'red', warn: 'amber', unknown: 'grey', skip: 'grey' };

export function renderNetCheck(diag) {
  const rows = diag.checks.map((c) => h('div', { class: 'check-row' },
    h('span', { class: `dot ${COLOR[c.status] || 'grey'}` }),
    h('span', { class: 'check-label', text: c.label }),
    h('span', { class: `check-word ${COLOR[c.status] || 'grey'}`, text: c.word }),
    c.detail ? h('span', { class: 'check-detail', text: c.detail }) : null));
  const state = h('div', { class: 'check-state' },
    h('div', { class: 'kv-label', text: 'Result' }),
    h('div', null, ladder(diag.state)),
    h('div', { class: 'check-state-label', text: diag.state_label }));
  const cause = diag.likely_cause ? h('div', { class: 'cause' },
    h('div', { class: 'kv-label', text: 'Likely cause' }), h('p', { text: diag.likely_cause })) : null;
  const sugg = diag.suggestions && diag.suggestions.length ? h('div', { class: 'cause' },
    h('div', { class: 'kv-label', text: 'What to try' }),
    h('ul', null, diag.suggestions.map((s) => h('li', { text: s })))) : null;
  return h('div', { class: 'netcheck' }, state, h('div', { class: 'check-list' }, rows), cause, sugg);
}
