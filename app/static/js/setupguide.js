// SETUP GUIDE (0.29.0): "Get set up" on the Overview - what is done, what is next, one button for each step.
// Worked out live by the server from what the app already knows; it ticks itself as things get done.
import { api } from './api.js';
import { h, clear, toast } from './ui.js';

export function setupGuide() {
  const el = h('section', { class: 'sg', 'aria-label': 'Setup guide' });
  let data = null;
  let open = null;            // which step is expanded (the next one by default)

  async function load() {
    try { data = await api.get('/setup-guide'); } catch { return; }
    draw();
  }

  async function setHidden(v) {
    try { data = await api.put('/setup-guide/hidden', { hidden: v }); draw(); if (v) toast('Setup guide hidden. Settings > Getting started shows it again.'); } catch (e) { toast(e.message); }
  }

  function draw() {
    clear(el);
    if (!data) return;
    if (data.hidden) { el.hidden = true; return; }
    el.hidden = false;
    const pct = Math.round(100 * data.done / data.total);
    const cur = open || data.next;
    const head = h('div', { class: 'sg-head' },
      h('div', { class: 'sg-ring', style: `--p:${pct}`, 'aria-hidden': 'true' }, h('span', { text: `${data.done}/${data.total}` })),
      h('div', { class: 'sg-titles' },
        h('h3', { text: data.complete ? 'You\u2019re all set up' : 'Get set up' }),
        h('p', { class: 'muted', text: data.complete
          ? 'Everything needed is done. Optional steps are still here if you want them.'
          : 'Follow these steps in order. Each one ticks itself when it is done.' })),
      h('button', { class: 'btn ghost sm', type: 'button', text: data.complete ? 'Close' : 'Hide', title: 'Hide this guide (it can be opened again from Settings)', onclick: () => setHidden(true) }));
    const list = h('ol', { class: 'sg-steps' }, ...data.steps.map((s, i) => {
      const isOpen = s.key === cur;
      return h('li', { class: 'sg-step' + (s.done ? ' done' : '') + (isOpen ? ' open' : '') },
        h('button', { class: 'sg-row', type: 'button', 'aria-expanded': String(isOpen), onclick: () => { open = isOpen ? '__none' : s.key; draw(); } },
          h('span', { class: 'sg-n', text: s.done ? '✓' : String(i + 1) }),
          h('span', { class: 'sg-t' }, h('b', { text: s.title }), s.optional ? h('small', { text: 'optional' }) : null),
          h('span', { class: 'sg-d', text: s.detail })),
        isOpen ? h('div', { class: 'sg-body' }, h('p', { text: s.why }),
          h('a', { class: 'btn' + (s.done ? '' : ' primary'), href: s.go, text: s.done ? `${s.button} again` : s.button })) : null);
    }));
    el.append(head, h('div', { class: 'sg-bar' }, h('i', { style: `width:${pct}%` })), list);
  }

  load();
  return { el, load, show: () => setHidden(false) };
}

export async function showSetupGuide() {
  try { await api.put('/setup-guide/hidden', { hidden: false }); } catch { /* ignore */ }
  location.hash = '#/dashboard';
}
