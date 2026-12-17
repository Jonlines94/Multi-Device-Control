import { h, clear, openModal } from './ui.js';
import { state, deviceById, on } from './state.js';
import { pairState, pairDevice } from './pairstate.js';

// PAIRING QUEUE: several devices need pairing. They are paired ONE AT A TIME (a code on the television needs a person), using the
// same pairing component as everywhere else. Nothing here pairs in bulk or unattended.
export function openPairQueue(ids) {
  const total = ids.length;
  const body = h('div', { class: 'pq' });
  const head = h('div', { class: 'pq-head' });
  let m;
  const done = () => ids.filter((id) => { const d = deviceById(id); return d && pairState(d).key === 'PAIRED'; }).length;

  function draw() {
    clear(head); clear(body);
    const n = done();
    head.append(h('div', { class: 'pq-title', text: n === total ? 'All devices are paired' : `${total - n} device${total - n === 1 ? '' : 's'} require${total - n === 1 ? 's' : ''} pairing` }),
      h('div', { class: 'tx-sub', text: `Completed: ${n} / ${total}` }));
    let marked = false;
    ids.forEach((id, i) => {
      const d = deviceById(id);
      if (!d) return;
      const ok = pairState(d).key === 'PAIRED';
      const next = !ok && !marked; if (next) marked = true;
      body.append(h('div', { class: 'pq-row' + (ok ? ' ok' : '') },
        h('span', { class: 'pq-n', text: `${i + 1}.` }),
        h('span', { class: 'pq-name' }, h('span', { text: d.room_name }), h('small', { class: 'faint', text: ` ${d.provider === 'ANDROID_TV' ? 'Google TV' : 'Apple TV'} · ${d.ip}` })),
        ok ? h('span', { class: 'status-line green' }, h('span', { class: 'dot green' }), 'Paired')
          : h('button', { class: 'btn small' + (next ? ' primary' : ''), type: 'button', text: 'Pair', onclick: () => pairDevice(d, draw) })));
    });
  }
  draw();
  const off = on('devices', draw);
  m = openModal({ title: 'Pairing queue', body: [head, body], wide: false, footer: [h('button', { class: 'btn primary', type: 'button', text: 'Close', onclick: () => m.close() })], onClose: off });
  return m;
}
