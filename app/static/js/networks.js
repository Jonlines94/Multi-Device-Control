import { api } from './api.js';
import { h, clear, toast, busy, confirmDialog } from './ui.js';
import { state } from './state.js';

// DISCOVERY NETWORKS: the address ranges FIND APPLE TVs searches.
//   AUTO     this computer's own networks, detected with their real subnet mask
//   MANUAL   added by hand (CIDR)
//   LEARNED  added after an Apple TV was found there (the "search this network?" offer)

const SOURCE = { auto: ['Auto', 'green'], manual: ['Manual', ''], learned: ['Learned', 'amber'] };
export const sourceBadge = (s) => { const [t, c] = SOURCE[s] || [String(s || '').toUpperCase(), '']; return h('span', { class: `badge ${c}`, text: t }); };

// "An Apple TV was found on network X. Search it for other Apple TVs?" - editable CIDR, never silent.
export function offerBanner(offer, { onDone } = {}) {
  const cidr = h('input', { type: 'text', value: offer.cidr, 'aria-label': 'Network to search', class: 'mono', spellcheck: false, style: { maxWidth: '200px' } });
  const el = h('div', { class: 'notice info offer' },
    h('div', { text: offer.message, style: { marginBottom: '10px' } }),
    h('div', { class: 'inline-form' }, h('span', { class: 'faint', text: offer.mask_known ? 'Network:' : 'Suggested network (edit if needed):' }), cidr,
      h('button', { class: 'btn primary small', type: 'button', text: 'Yes - add network', onclick: (e) => busy(e.currentTarget, async () => {
        try {
          const v = cidr.value.trim();
          await api.post('/networks', { name: `Learned ${v}`, cidr: v, source: 'learned' });
          toast(`Network ${v} added – Find devices will search it`, 'ok', 5000);
          el.remove(); if (onDone) onDone('added');
        } catch (err) { toast(err.message, 'error', 6000); }
      }) }),
      h('button', { class: 'btn small quiet', type: 'button', text: 'Not now', onclick: async () => {
        try { await api.post('/networks/suggestions/dismiss', { cidr: offer.cidr }); } catch (e) { /* not critical */ }
        el.remove(); if (onDone) onDone('dismissed');
      } })));
  return el;
}

export function createNetworksPanel({ onScan, onScanAll, onChange } = {}) {
  const box = h('div', { class: 'net-box' });
  const detected = h('div', { class: 'net-detected' });
  const name = h('input', { type: 'text', placeholder: 'Name, e.g. Guest wing', maxLength: 60, 'aria-label': 'Network name' });
  const cidr = h('input', { type: 'text', placeholder: 'CIDR, e.g. 192.168.20.0/24', 'aria-label': 'Network address range', spellcheck: false });

  async function load() {
    let nets = [];
    try { nets = (await api.get('/networks')).networks; } catch (e) { clear(box); box.append(h('div', { class: 'faint', text: e.message })); return; }
    clear(box);
    const enabled = nets.filter((n) => n.enabled);
    if (onScanAll && enabled.length > 1) box.append(h('div', { class: 'toolbar' },
      h('button', { class: 'btn small', type: 'button', text: `Scan all (${enabled.length})`, title: 'Scan every enabled network, each one separately',
        onclick: (e) => busy(e.currentTarget, async () => onScanAll(enabled.map((n) => n.id))) })));
    if (!nets.length) box.append(h('div', { class: 'faint', text: 'No networks yet. Add one below, or press RE-DETECT to include this computer’s own network.' }));
    nets.forEach((n) => box.append(h('div', { class: 'net-row' },
      h('label', { class: 'check', title: 'Include in FIND APPLE TVs' }, h('input', { type: 'checkbox', checked: n.enabled, 'aria-label': `Include ${n.cidr}`, onchange: async (e) => {
        try { await api.patch(`/networks/${n.id}`, { enabled: e.target.checked }); if (onChange) onChange(); } catch (err) { toast(err.message, 'error'); load(); }
      } })),
      h('span', { class: 'net-cidr mono', text: n.cidr }), sourceBadge(n.source),
      h('span', { class: 'net-name faint', text: n.name === n.cidr ? '' : n.name }),
      h('span', { class: 'faint', text: `${n.hosts.toLocaleString()} addresses${n.last_scanned ? ` · last scan found ${n.last_found}` : ''}` }),
      h('span', { class: 'spacer' }),
      onScan ? h('button', { class: 'btn small', type: 'button', text: 'Scan', title: `Scan only ${n.cidr}`, onclick: () => onScan(n) }) : null,
      h('button', { class: 'btn small quiet', type: 'button', text: 'Remove', onclick: async () => {
        if (!(await confirmDialog({ title: 'Remove network', message: `Remove ${n.cidr} (${n.name}) from the discovery networks?${n.source === 'auto' ? ' It will not be added back automatically.' : ''}`, confirmLabel: 'Remove', danger: true }))) return;
        try { await api.del(`/networks/${n.id}`); load(); loadDetected(); if (onChange) onChange(); } catch (err) { toast(err.message, 'error'); }
      } }))));
  }

  async function loadDetected() {
    let ifs = [];
    try { ifs = (await api.get('/networks/detected')).interfaces; } catch (e) { return; }
    clear(detected);
    detected.append(h('div', { class: 'sub-title', text: 'Detected on this computer' }));
    if (!ifs.length) { detected.append(h('div', { class: 'faint', text: 'No network adapters with an IPv4 address were found.' })); return; }
    ifs.forEach((i) => detected.append(h('div', { class: 'det-row' + (i.suitable ? '' : ' dim') },
      h('span', { class: 'det-name', text: i.name }), h('span', { class: 'mono', text: `${i.ip}/${i.prefix}` }),
      h('span', { class: 'mono faint', text: i.cidr }),
      h('span', { class: 'faint', text: i.configured ? 'searched' : i.reason }))));
  }

  const add = h('button', { class: 'btn', type: 'button', text: 'Add network', onclick: (e) => busy(e.currentTarget, async () => {
    if (!cidr.value.trim()) { cidr.focus(); return; }
    try {
      await api.post('/networks', { name: name.value.trim() || cidr.value.trim(), cidr: cidr.value.trim() });
      name.value = ''; cidr.value = ''; await load(); await loadDetected(); if (onChange) onChange();
    } catch (err) { toast(err.message, 'error', 5000); }
  }) });
  cidr.addEventListener('keydown', (e) => { if (e.key === 'Enter') add.click(); });
  const redetect = h('button', { class: 'btn quiet', type: 'button', text: 'Re-detect', title: 'Add this computer’s own networks again', onclick: (e) => busy(e.currentTarget, async () => {
    try {
      const r = await api.post('/networks/detect');
      toast(r.added.length ? `${r.added.length} network${r.added.length === 1 ? '' : 's'} detected` : 'Nothing new detected', r.added.length ? 'ok' : 'info');
      await load(); await loadDetected(); if (onChange) onChange();
    } catch (err) { toast(err.message, 'error'); }
  }) });

  const el = h('div', { class: 'networks' }, box,
    h('div', { class: 'inline-form', style: { marginTop: '12px' } }, name, cidr, add, redetect), detected);
  load(); loadDetected();
  return { el, load, loadDetected };
}
