// iPad version dashboard (0.34.0): see each iPad's iPadOS version and warn the ones behind.
// Visibility only - this never changes an iPad. Pushing iPadOS updates to a fleet needs MDM.
import { h, clear, toast, openModal, confirmDialog, timeAgo } from './ui.js';
import { api } from './api.js';
import { icon } from './icons.js';

const S = { root: null, data: null, check: null, timer: null, pairTimer: null };

const STATUS = {
  up_to_date: { cls: 'green', label: 'Up to date' },
  behind: { cls: 'amber', label: 'Update available' },
  unknown: { cls: 'grey', label: 'Not sure' },
};

async function load() {
  try {
    S.data = await api.get('/ipads');
  } catch (e) {
    if (S.root) { clear(S.root); S.root.append(h('p', { class: 'page-note bad', text: e.message || 'Could not load iPads' })); }
    return;
  }
  draw();
}

async function pollCheck() {
  try { S.check = await api.get('/ipads/check'); } catch { /* ignore */ }
  if (S.check && S.check.running) {
    draw();
    S.timer = setTimeout(pollCheck, 1200);
  } else {
    S.timer = null;
    await load();            // refresh versions once the sweep finishes
  }
}

async function checkIds(ids) {
  try {
    S.check = await api.post('/ipads/check', ids ? { ids } : {});
    if (!S.timer) S.timer = setTimeout(pollCheck, 500);
    draw();
  } catch (e) { toast(e.message || 'Could not start the check', 'error'); }
}

// ------------------------------------------------------------------------------ add / rename / remove
function addDialog() {
  const ip = h('input', { type: 'text', placeholder: 'e.g. 10.0.40.21', autofocus: true });
  const name = h('input', { type: 'text', placeholder: 'e.g. Main saloon iPad (optional)' });
  const err = h('div', { class: 'page-note bad', style: 'display:none' });
  const submit = async () => {
    try {
      const { ipad } = await api.post('/ipads', { ip: ip.value, name: name.value });
      m.close();
      await load();
      toast('iPad added', 'ok');
      pairDialog(ipad);      // pairing is the next step before a version can be read
    } catch (e) { err.textContent = e.message || 'Could not add'; err.style.display = ''; }
  };
  const m = openModal({
    title: 'Add an iPad',
    body: [
      h('p', { class: 'muted', style: 'margin:0 0 10px', text: 'Add the iPad by its IP address, then pair with it once so the controller can read its iPadOS version.' }),
      h('div', { class: 'field' }, h('label', { text: 'IP address' }), ip),
      h('div', { class: 'field' }, h('label', { text: 'Name' }), name),
      err,
    ],
    footer: [
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Add iPad', onclick: submit }),
    ],
  });
  ip.addEventListener('keydown', (e) => { if (e.key === 'Enter') submit(); });
}

async function renameDialog(ipad) {
  const input = h('input', { type: 'text', value: ipad.name || '', autofocus: true });
  const save = async () => {
    try { await api.put(`/ipads/${ipad.id}`, { name: input.value }); m.close(); await load(); }
    catch (e) { toast(e.message || 'Could not rename', 'error'); }
  };
  const m = openModal({
    title: 'Rename iPad',
    body: [h('div', { class: 'field' }, h('label', { text: 'Name' }), input)],
    footer: [
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: save }),
    ],
  });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(); });
}

async function removeIpad(ipad) {
  if (!await confirmDialog({ title: 'Remove iPad', message: `Remove "${ipad.name}" from the list? This only removes it here; the iPad is not touched.`, confirmLabel: 'Remove', danger: true })) return;
  try { await api.del(`/ipads/${ipad.id}`); await load(); toast('Removed', 'ok'); }
  catch (e) { toast(e.message || 'Could not remove', 'error'); }
}

// ------------------------------------------------------------------------------------------ pairing
function pairDialog(ipad) {
  let session = null;
  const status = h('div', { class: 'pair-state' }, h('span', { class: 'spinner' }), h('span', { text: 'Looking for the iPad…' }));
  const pinWrap = h('div', { style: 'display:none; margin-top:12px' },
    h('div', { class: 'field' }, h('label', { text: 'Code shown on the iPad' }),
      h('input', { type: 'text', inputmode: 'numeric', placeholder: '6-digit code', maxlength: '8', class: 'pair-pin' })));
  const m = openModal({
    title: `Pair with ${ipad.name}`,
    body: [
      h('p', { class: 'muted', style: 'margin:0 0 6px', text: 'A code appears on the iPad screen. Type it here to trust this computer. You only pair once per iPad.' }),
      status, pinWrap,
    ],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() })],
    onClose: () => { clearTimeout(S.pairTimer); S.pairTimer = null; if (session) api.post(`/ipads/pair/${session}/cancel`).catch(() => {}); },
  });
  const pin = pinWrap.querySelector('.pair-pin');
  const setState = (txt, spin = true) => { clear(status); if (spin) status.append(h('span', { class: 'spinner' })); status.append(h('span', { text: txt })); };

  const poll = async () => {
    if (!session) return;
    let st;
    try { st = await api.get(`/ipads/pair/${session}`); } catch { S.pairTimer = setTimeout(poll, 1000); return; }
    if (st.state === 'NEED_PIN') {
      pinWrap.style.display = ''; setState('Waiting for the code…', false);
      if (!pin.dataset.wired) {
        pin.dataset.wired = '1'; pin.focus();
        const send = async () => {
          try { await api.post(`/ipads/pair/${session}/pin`, { pin: pin.value }); setState('Checking the code…'); }
          catch (e) { toast(e.message || 'Wrong code', 'error'); }
        };
        pin.addEventListener('keydown', (e) => { if (e.key === 'Enter') send(); });
        m.setFooter(
          h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
          h('button', { class: 'btn primary', type: 'button', text: 'Pair', onclick: send }));
      }
    } else if (st.state === 'PAIRED') {
      m.close(); toast('Paired', 'ok'); await load(); checkIds([ipad.id]); return;
    } else if (st.state === 'ERROR') {
      pinWrap.style.display = 'none';
      clear(status); status.append(h('span', { class: 'page-note bad', style: 'margin:0', text: st.text || 'Pairing failed' }));
      m.setFooter(
        h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() }),
        h('button', { class: 'btn primary', type: 'button', text: 'Try again', onclick: () => { m.close(); pairDialog(ipad); } }));
      return;
    } else {
      setState(st.text || 'Working…');
    }
    S.pairTimer = setTimeout(poll, 1000);
  };

  (async () => {
    try { const s = await api.post(`/ipads/${ipad.id}/pair`); session = s.session; poll(); }
    catch (e) { clear(status); status.append(h('span', { class: 'page-note bad', style: 'margin:0', text: e.message || 'Could not start pairing' })); }
  })();
}

// ------------------------------------------------------------------------------------ schedule
async function scheduleDialog() {
  let sc;
  try { sc = await api.get('/ipads/schedule'); } catch (e) { toast(e.message || 'Could not load', 'error'); return; }
  const on = h('input', { type: 'checkbox', checked: sc.enabled });
  const time = h('input', { type: 'time', value: sc.time || '03:30' });
  const m = openModal({
    title: 'Automatic version check',
    body: [
      h('p', { class: 'muted', style: 'margin:0 0 10px', text: 'Check every paired iPad once a day and update the warnings. Runs quietly in the background.' }),
      h('label', { class: 'check', style: 'margin-bottom:10px' }, on, h('span', { text: 'Check iPads automatically every day' })),
      h('div', { class: 'field' }, h('label', { text: 'Time of day' }), time),
      sc.last_run ? h('p', { class: 'muted', style: 'margin:10px 0 0', text: `Last automatic check: ${timeAgo(sc.last_run)}` }) : null,
    ],
    footer: [
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: async () => {
        try { await api.put('/ipads/schedule', { enabled: on.checked, time: time.value }); m.close(); toast('Saved', 'ok'); }
        catch (e) { toast(e.message || 'Could not save', 'error'); }
      } }),
    ],
  });
}

// ------------------------------------------------------------------------------------------ render
function row(ip) {
  const st = STATUS[ip.status] || STATUS.unknown;
  const statusCell = !ip.paired
    ? h('span', { class: 'badge grey', text: 'Not paired' })
    : h('span', { class: `badge ${st.cls}`, text: st.label });
  const last = ip.last_ok
    ? h('span', { class: 'muted', text: timeAgo(ip.last_checked) })
    : (ip.last_checked ? h('span', { class: 'page-note bad', style: 'margin:0', text: ip.last_error || 'check failed', title: ip.last_error || '' })
      : h('span', { class: 'muted', text: 'not checked yet' }));
  const actions = [];
  if (!ip.paired) {
    actions.push(h('button', { class: 'btn primary sm', type: 'button', text: 'Pair', onclick: () => pairDialog(ip) }));
  } else {
    actions.push(h('button', { class: 'btn ghost sm', type: 'button', text: 'Check', onclick: () => checkIds([ip.id]) }));
    actions.push(h('button', { class: 'btn ghost sm', type: 'button', text: 'Pair again', onclick: () => pairDialog(ip) }));
  }
  actions.push(h('button', { class: 'btn quiet sm icon', type: 'button', title: 'Rename', onclick: () => renameDialog(ip) }, icon('edit', 15)));
  actions.push(h('button', { class: 'btn quiet sm icon', type: 'button', title: 'Remove', onclick: () => removeIpad(ip) }, icon('trash', 15)));
  return h('tr', {},
    h('td', {}, h('b', { text: ip.name }), ip.device_name && ip.device_name !== ip.name ? h('div', { class: 'muted', style: 'font-size:11px', text: ip.device_name }) : null),
    h('td', { class: 'muted' }, ip.model_name || '—'),
    h('td', {}, ip.product_version ? h('span', { text: ip.product_version }) : h('span', { class: 'muted', text: '—' })),
    h('td', { class: 'muted' }, ip.latest ? ip.latest.version : '—'),
    h('td', {}, statusCell, ip.status === 'behind' ? null : null),
    h('td', {}, last),
    h('td', { style: 'text-align:right; white-space:nowrap' }, h('div', { style: 'display:inline-flex; gap:6px; align-items:center' }, ...actions)));
}

function draw() {
  if (!S.root) return;
  const d = S.data || { ipads: [], counts: {}, feed_ok: true };
  clear(S.root);
  const c = d.counts || {};
  const checking = S.check && S.check.running;

  S.root.append(h('p', { class: 'page-note', text: 'See which iPads are behind on iPadOS and warn the ones that are. This reads versions only — it never changes an iPad. (Pushing iPadOS updates to a fleet needs MDM, which Apple requires for over-the-air OS updates.)' }));

  if (d.helper && !d.helper.available) S.root.append(h('div', { class: 'notice', text: d.helper.reason }));
  if (!d.feed_ok) S.root.append(h('div', { class: 'notice info', text: "Couldn't reach Apple to check the latest iPadOS right now — versions still show, but “update available” warnings may be out of date until the yacht is back online." }));

  // summary
  S.root.append(h('div', { class: 'ipad-summary' },
    h('span', { class: 'badge grey', text: `${c.total || 0} iPad${c.total === 1 ? '' : 's'}` }),
    c.behind ? h('span', { class: 'badge amber', text: `${c.behind} need updating` }) : h('span', { class: 'badge green', text: 'All up to date' }),
    c.unknown ? h('span', { class: 'badge grey', text: `${c.unknown} not sure` }) : null));

  // toolbar
  const tools = h('div', { class: 'ipad-tools' },
    h('button', { class: 'btn primary', type: 'button', onclick: addDialog }, icon('plus', 15), h('span', { text: 'Add iPad' })),
    h('button', { class: 'btn', type: 'button', disabled: checking || !(c.total), onclick: () => checkIds(null) },
      checking ? h('span', { class: 'spinner' }) : icon('refresh', 15),
      h('span', { text: checking ? `Checking ${S.check.done || 0} of ${S.check.total || 0}…` : 'Check all' })),
    checking ? h('button', { class: 'btn quiet', type: 'button', text: 'Stop', onclick: () => api.post('/ipads/check/cancel').catch(() => {}) }) : null,
    h('span', { style: 'flex:1' }),
    h('button', { class: 'btn ghost', type: 'button', onclick: scheduleDialog }, icon('refresh', 15), h('span', { text: 'Daily check' })));
  S.root.append(tools);

  // table / empty
  if (!d.ipads.length) {
    S.root.append(h('div', { class: 'empty-note' },
      h('p', { text: 'No iPads yet.' }),
      h('p', { class: 'muted', text: 'Add an iPad by its IP address, pair with it once, and its iPadOS version will appear here.' })));
    return;
  }
  S.root.append(h('div', { class: 'tbl-wrap' },
    h('table', { class: 'tbl' },
      h('thead', {}, h('tr', {},
        h('th', { text: 'iPad' }), h('th', { text: 'Model' }), h('th', { text: 'iPadOS' }),
        h('th', { text: 'Latest' }), h('th', { text: 'Status' }), h('th', { text: 'Last checked' }), h('th', {}))),
      h('tbody', {}, ...d.ipads.map(row)))));
}

export const ipadsPage = {
  id: 'ipads', label: 'iPads',
  async render(root) {
    S.root = root;
    await load();
    // pick up a check already running (e.g. the nightly one)
    try { S.check = await api.get('/ipads/check'); if (S.check && S.check.running && !S.timer) { S.timer = setTimeout(pollCheck, 500); draw(); } } catch { /* ignore */ }
  },
  cleanup() { S.root = null; clearTimeout(S.timer); S.timer = null; clearTimeout(S.pairTimer); S.pairTimer = null; },
};
