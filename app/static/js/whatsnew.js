// WHAT'S NEW (0.29.2): once after an update, the changes since the version this person last used.
import { api } from './api.js';
import { h, openModal } from './ui.js';

// a tiny, safe markdown subset: "- " bullets and **bold** (text only, never HTML)
function line(text) {
  const out = h('span');
  text.split(/(\*\*[^*]+\*\*)/).forEach((part) => {
    if (/^\*\*[^*]+\*\*$/.test(part)) out.append(h('b', { text: part.slice(2, -2) }));
    else if (part) out.append(document.createTextNode(part));
  });
  return out;
}

export async function maybeShowWhatsNew() {
  let r;
  try { r = await api.get('/whats-new'); } catch { return; }
  if (!r || !r.sections || !r.sections.length) return;
  const body = h('div', { class: 'wn' }, ...r.sections.map((s) => h('section', { class: 'wn-sec' },
    h('h4', {}, h('span', { class: 'wn-ver', text: s.version }), s.title ? ` ${s.title}` : ''),
    h('ul', {}, ...s.lines.filter((l) => /^\s*[-*] /.test(l)).map((l) => h('li', {}, line(l.replace(/^\s*[-*] /, ''))))))));
  const done = () => m.close();          // closing (Got it, x or Esc) marks it seen
  const m = openModal({ title: `Updated to ${r.version}`, sub: 'What\u2019s new', body, wide: true,
    footer: [h('button', { class: 'btn primary', type: 'button', text: 'Got it', onclick: done })], onClose: () => { api.post('/whats-new/seen', {}).catch(() => {}); } });
}
