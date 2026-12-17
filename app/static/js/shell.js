import { h, clear } from './ui.js';
import { icon } from './icons.js';

// The command bar: page title, a count/meta line, an optional search box and page actions.
// Pages call shell.setPage({...}); the bar itself never holds page logic.
const S = { query: '', handler: null };

export const shell = {
  get query() { return S.query; },
  setPage({ title, meta = '', search = null, actions = [] }) {
    document.getElementById('cmd-title').textContent = title || '';
    this.setMeta(meta);
    const wrap = document.getElementById('cmd-search');
    clear(wrap);
    S.handler = null; S.query = '';
    if (search) {
      const input = h('input', { type: 'text', id: 'cmd-search-input', placeholder: search.placeholder || 'Search…', 'aria-label': search.placeholder || 'Search', autocomplete: 'off', spellcheck: false });
      input.addEventListener('input', () => { S.query = input.value; if (S.handler) S.handler(input.value); });
      input.addEventListener('keydown', (e) => { if (e.key === 'Escape') { input.value = ''; S.query = ''; if (S.handler) S.handler(''); input.blur(); } });
      S.handler = search.onInput;
      wrap.append(icon('search', 14), input, h('kbd', { text: '/' }));
      wrap.classList.remove('hidden');
    } else wrap.classList.add('hidden');
    const act = document.getElementById('cmd-actions');
    clear(act); actions.forEach((a) => act.append(a));
  },
  clearQuery() { S.query = ''; },
  setQuery(q) { S.query = q || ''; },
  setMeta(text) { document.getElementById('cmd-meta').textContent = text || ''; },
  focusSearch() {
    const i = document.getElementById('cmd-search-input');
    if (i) { i.focus(); i.select(); return true; }
    return false;
  },
};

// "/" focuses the page's own search box. CTRL+K (handled in palette.js) opens the command palette.
document.addEventListener('keydown', (e) => {
  const t = e.target;
  const typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
  if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey && !document.querySelector('.modal-back, .palette-back')) {
    if (shell.focusSearch()) e.preventDefault();
  }
});

export function cmdButton({ label, icon: ic, primary = false, onclick, title }) {
  return h('button', { class: 'btn' + (primary ? ' primary' : ''), type: 'button', title, onclick }, ic ? icon(ic, 14) : null, label);
}
