import { api } from './api.js';
import { h, clear, openModal, toast, confirmDialog } from './ui.js';
import { state, loadViews } from './state.js';
import { askText } from './fm.js';

// SAVED VIEWS: a named set of Devices filters (search, platform, state, health, location, group, tag,
// maintenance, sort). A view never stores devices or selections. One view can be the default.
export function openSavedViews({ current, apply }) {
  const list = h('div');
  const name = h('input', { type: 'text', maxLength: 60, placeholder: 'Name for the current filters', 'aria-label': 'View name' });
  const err = h('div', { class: 'page-note bad' });
  const describe = (f) => Object.entries(f).map(([k, v]) => `${k.replace('_id', '').replace('provider', 'platform')}: ${v}`).join(', ') || 'No filters';
  async function run(fn) { err.textContent = ''; try { await fn(); await loadViews(); draw(); } catch (e) { err.textContent = e.message; } }
  function draw() {
    clear(list);
    if (!state.views.length) { list.append(h('div', { class: 'faint', text: 'No saved views yet.', style: { padding: '8px 0' } })); return; }
    state.views.forEach((v) => list.append(h('div', { class: 'kvrow', style: { height: 'auto', padding: '6px 0', alignItems: 'flex-start' } },
      h('div', { style: { minWidth: 0 } }, h('div', null, v.name, v.is_default ? h('span', { class: 'badge blue', text: 'Default', style: { marginLeft: '8px' } }) : null),
        h('div', { class: 'snote', text: describe(v.filters) })),
      h('div', { style: { display: 'flex', gap: '4px', flexShrink: 0 } },
        h('button', { class: 'btn tiny', type: 'button', text: 'Apply', onclick: () => { apply(v.filters); m.close(); } }),
        h('button', { class: 'btn tiny quiet', type: 'button', text: v.is_default ? 'Clear default' : 'Make default', onclick: () => run(() => (v.is_default ? api.del('/views-default') : api.post(`/views/${v.id}/default`))) }),
        h('button', { class: 'btn tiny quiet', type: 'button', text: 'Rename', onclick: async () => {
          const n = await askText({ title: 'Rename view', label: 'View name', value: v.name, max: 60 });
          if (n) run(() => api.patch(`/views/${v.id}`, { name: n, filters: v.filters }));
        } }),
        h('button', { class: 'btn tiny quiet', type: 'button', text: 'Delete', onclick: async () => { if (await confirmDialog({ title: 'Delete view', message: `Delete the view “${v.name}”? Devices are not affected.`, confirmLabel: 'Delete', danger: true })) run(() => api.del(`/views/${v.id}`)); } })))));
  }
  const m = openModal({ title: 'Saved views', wide: true,
    body: [h('p', { class: 'dim', text: 'A view remembers filters only. It never stores devices or selections.', style: { margin: '0 0 8px' } }), list,
      h('div', { class: 'mfield' }, h('span', { class: 'kv-label', text: 'Save current filters as' }),
        h('div', { style: { display: 'flex', gap: '6px' } }, name, h('button', { class: 'btn primary', type: 'button', text: 'Save view', onclick: () => {
          if (!name.value.trim()) { err.textContent = 'Enter a name for the view.'; return; }
          const f = current();
          if (!Object.keys(f).length) { err.textContent = 'Set at least one filter first.'; return; }
          run(async () => { await api.post('/views', { name: name.value.trim(), filters: f }); name.value = ''; toast('View saved', 'ok'); });
        } }))), err],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() })] });
  draw();
}
