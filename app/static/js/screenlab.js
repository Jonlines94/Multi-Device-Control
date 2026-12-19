import { h, clear, toast, busy } from './ui.js';
import { api } from './api.js';
import { shell } from './shell.js';
import { state } from './state.js';

// SCREEN CAPTURE LAB: an engineering tool. Pick a managed device, set its SCREEN SOURCE, then try every
// legitimate capture method that applies to it. A frame only counts as PASS after the engineer confirms it matches
// what the physical device is showing. Nothing here generates or substitutes a picture.
const L = { id: null, data: null, runs: [], busy: false, root: null, shown: null };

const MODE_LABEL = { AUTO: 'Auto', APPLE_NATIVE: 'Apple native', MAC_AIRPLAY: 'Mac AirPlay (QuickTime method)', GOOGLE_NATIVE: 'Google native', NETWORK_VIDEO: 'Network video', EXTERNAL_AV: 'External AV', NONE: 'None' };
const STATUS_CLASS = { PASS: 'ok', FRAME_RECEIVED: 'info', FAIL: 'bad', FAIL_NOT_MATCHING: 'bad', NOT_SUPPORTED: 'warn', UNAVAILABLE: 'warn', INFO: 'info', NEEDS_SETUP: 'warn' };
const NETWORK = ['NETWORK_VIDEO', 'EXTERNAL_AV'];

const hashId = () => Number((location.hash.split('/')[2] || '').split('?')[0]) || null;
const lastRun = (m) => [...L.runs].reverse().find((r) => r.method === m);

async function load() {
  if (!L.id) { L.data = null; L.runs = []; return draw(); }
  try {
    L.data = await api.get(`/screen-lab/methods?device_id=${L.id}`);
    L.runs = L.data.runs || [];
    L.src = await api.get(`/screen-sources/${L.id}`);
  } catch (e) { toast(e.message, 'error'); L.data = null; }
  draw();
}

function deviceSelect() {
  const sel = h('select', { 'aria-label': 'Device' }, h('option', { value: '', text: 'Select a device' }),
    ...state.devices.filter((d) => (d.lifecycle || 'ACTIVE') === 'ACTIVE').map((d) => h('option', { value: String(d.id), text: `${d.room_name} (${d.platform === 'ANDROID_TV' ? 'Google TV' : 'Apple TV'})` })));
  sel.value = L.id ? String(L.id) : '';
  sel.onchange = () => { L.id = Number(sel.value) || null; L.shown = null; history.replaceState(null, '', L.id ? `#/screenlab/${L.id}` : '#/screenlab'); load(); };
  return sel;
}

function sourceForm() {
  const cur = (L.src && L.src.source) || { mode: 'AUTO', fps: 2 };
  const env = L.src || {};
  const mode = h('select', {}, ...(env.modes || Object.keys(MODE_LABEL)).map((m) => h('option', { value: m, text: MODE_LABEL[m] || m })));
  mode.value = cur.mode;
  const type = h('select', {}, ...(env.types || []).map((t) => h('option', { value: t, text: t })));
  type.value = cur.source_type || (env.types || [])[0] || '';
  const addr = h('input', { type: 'text', value: cur.address || '', placeholder: 'http://host/snapshot.jpg or rtsp://host/stream', autocomplete: 'off', spellcheck: 'false' });
  const user = h('input', { type: 'text', value: '', placeholder: cur.has_credentials ? 'Saved' : 'Optional', autocomplete: 'off' });
  const pass = h('input', { type: 'password', value: '', placeholder: cur.has_credentials ? 'Saved, leave empty to keep' : 'Optional', autocomplete: 'new-password' });
  const label = h('input', { type: 'text', value: cur.expected_label || '', placeholder: 'What this source should show' });
  const fps = h('input', { type: 'number', value: cur.fps || 2, min: '0.2', max: '10', step: '0.5' });
  const netBox = h('div', {},
    h('div', { class: 'field' }, h('label', { text: 'Source type' }), type),
    h('div', { class: 'field' }, h('label', { text: 'Stream address' }), addr, h('span', { class: 'hint', text: 'Do not put a user name or password in the address.' })),
    h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'User name' }), user), h('div', { class: 'field' }, h('label', { text: 'Password' }), pass)),
    h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'Expected device' }), label), h('div', { class: 'field' }, h('label', { text: 'Frames per second' }), fps)));
  const sync = () => { netBox.style.display = NETWORK.includes(mode.value) ? '' : 'none'; };
  mode.onchange = sync; sync();
  const ff = env.ffmpeg || {};
  const save = h('button', { class: 'btn primary', text: 'Save source' });
  const test = h('button', { class: 'btn', text: 'Test source' });
  save.onclick = () => busy(save, async () => {
    const body = { mode: mode.value, expected_label: label.value, clear_credentials: false };
    if (NETWORK.includes(mode.value)) {
      Object.assign(body, { source_type: type.value, address: addr.value.trim(), fps: Number(fps.value) || 2 });
      if (pass.value) { body.username = user.value; body.password = pass.value; }
    }
    try { await api.put(`/screen-sources/${L.id}`, body); toast('Screen source saved', 'success'); await load(); } catch (e) { toast(e.message, 'error'); }
  });
  test.onclick = () => busy(test, async () => {
    try { const r = await api.post(`/screen-sources/${L.id}/test`, {}); await load(); L.shown = r.result.run_id; draw(); } catch (e) { toast(e.message, 'error'); }
  });
  return h('div', { class: 'lab-sec' }, h('h3', { text: 'Screen source' }),
    h('div', { class: 'field' }, h('label', { text: 'Source' }), mode),
    netBox,
    h('div', { class: 'hint faint', text: ff.available ? 'FFmpeg found, RTSP, HLS and SRT are available.' : 'FFmpeg is not installed. HTTP snapshot and MJPEG work without it.' }),
    h('div', { class: 'row', style: 'gap:8px;margin-top:10px' }, save, test));
}

function frameBox() {
  const run = L.runs.find((r) => r.run_id === L.shown) || [...L.runs].reverse().find((r) => r.frame_id);
  if (!run || !run.frame_id) {
    return h('div', { class: 'lab-sec' }, h('h3', { text: 'Display frame' }),
      h('div', { class: 'faint', text: 'No frame yet. Run a method that returns a picture.' }));
  }
  const img = h('img', { src: `/api/screen-lab/frame/${run.frame_id}`, alt: 'Frame retrieved from the device' });
  const yes = h('button', { class: 'btn primary', text: 'Matches the device' });
  const no = h('button', { class: 'btn', text: 'Does not match' });
  const confirm = (ok) => async () => { try { await api.post('/screen-lab/confirm', { run_id: run.run_id, passed: ok }); await load(); } catch (e) { toast(e.message, 'error'); } };
  yes.onclick = confirm(true); no.onclick = confirm(false);
  return h('div', { class: 'lab-sec' }, h('h3', { text: `Display frame: ${run.label}` }),
    h('div', { class: 'lab-frame' }, img,
      h('div', { class: 'lab-frame-cap' },
        h('span', { text: `${run.resolution || 'unknown size'}` }), h('span', { text: `${run.frame_bytes || 0} bytes` }),
        run.possibly_blank ? h('span', { class: 'lab-status warn', text: 'Possibly blank. Protected video shows black by design.' }) : null,
        run.confirmed === null ? h('span', { class: 'faint', text: 'Change something on the device, run again, then confirm.' }) : h('span', { class: `lab-status ${run.confirmed ? 'ok' : 'bad'}`, text: run.confirmed ? 'Confirmed' : 'Rejected' }))),
    run.status === 'FRAME_RECEIVED' || run.confirmed !== null ? h('div', { class: 'row', style: 'gap:8px;margin-top:10px' }, yes, no) : null);
}

function methodsTable() {
  const d = L.data;
  const runAll = h('button', { class: 'btn', text: 'Run all methods' });
  const exp = h('button', { class: 'btn', text: 'Export report' });
  const one = async (id, btn) => {
    await busy(btn, async () => {
      try { const r = await api.post('/screen-lab/run', { device_id: L.id, method: id }); L.shown = r.result.frame_id ? r.result.run_id : L.shown; await load(); } catch (e) { toast(e.message, 'error'); }
    });
  };
  runAll.onclick = () => busy(runAll, async () => {
    for (const m of d.methods) {
      if (m.id === 'google.adb') continue;   // developer configuration: only ever run on its own
      try { const r = await api.post('/screen-lab/run', { device_id: L.id, method: m.id }); if (r.result.frame_id) L.shown = r.result.run_id; } catch (e) { /* the row shows the result */ }
    }
    await load();
  });
  exp.onclick = async () => {
    try {
      const rep = await api.get('/screen-lab/report');
      const url = URL.createObjectURL(new Blob([JSON.stringify(rep, null, 2)], { type: 'application/json' }));
      const a = h('a', { href: url, download: 'screen-capture-lab-report.json' }); document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
    } catch (e) { toast(e.message, 'error'); }
  };
  const rows = d.methods.map((m) => {
    const r = lastRun(m.id);
    const btn = h('button', { class: 'btn small', text: 'Run' });
    btn.onclick = () => one(m.id, btn);
    const st = r ? r.status : 'NOT RUN';
    return h('tr', {},
      h('td', {}, h('div', { text: m.label }), r && r.detail ? h('div', { class: 'lab-detail', text: r.detail }) : null),
      h('td', {}, h('span', { class: 'lab-rank', text: m.rank })),
      h('td', { text: m.connection }), h('td', { text: m.pairing }), h('td', { text: m.permission }),
      h('td', { text: r ? (r.first_frame ? `Yes${r.first_frame_ms != null ? `, ${r.first_frame_ms} ms` : ''}` : 'No') : '' }),
      h('td', { text: r && r.resolution ? r.resolution : '' }),
      h('td', { text: r && r.fps != null ? String(r.fps) : '' }),
      h('td', { text: r && r.latency_ms != null ? `${r.latency_ms} ms` : '' }),
      h('td', {}, h('span', { class: `lab-status ${STATUS_CLASS[st] || ''}`, text: st.replaceAll('_', ' ') })),
      h('td', {}, btn));
  });
  const head = ['Method', 'Rank', 'Connection', 'Pairing', 'Permission', 'First frame', 'Resolution', 'FPS', 'Latency', 'Result', ''];
  return h('div', { class: 'lab-sec' }, h('h3', { text: 'Capture methods' }),
    h('div', { style: 'overflow:auto' }, h('table', { class: 'lab-table' }, h('thead', {}, h('tr', {}, ...head.map((x) => h('th', { text: x })))), h('tbody', {}, ...rows))),
    h('div', { class: 'row', style: 'gap:8px;margin-top:10px' }, runAll, exp),
    h('div', { class: 'hint faint', style: 'margin-top:8px', text: 'Ranks: A automatic after pairing, B one-time permission, C one-time device configuration, D developer configuration, E external hardware.' }));
}

function draw() {
  const root = L.root; if (!root) return;
  clear(root);
  root.append(h('div', { class: 'lab-sec' }, h('h3', { text: 'Screen capture lab' }),
    h('div', { class: 'field' }, h('label', { text: 'Device' }), deviceSelect()),
    h('div', { class: 'hint faint', text: 'A frame is PASS only when you confirm it matches what the physical device shows. Protected video may be black. That is expected.' })));
  if (!L.id || !L.data) return;
  root.append(h('div', { class: 'lab-grid' }, h('div', {}, sourceForm()), h('div', {}, frameBox())), methodsTable());
}

export const screenLabPage = {
  id: 'screenlab', label: 'Screen Capture Lab',
  async render(root) {
    L.root = h('div', { class: 'lab-page' });
    root.append(L.root);
    shell.setPage({ title: 'Screen Capture Lab', meta: '', actions: [] });
    L.id = hashId();
    await load();
  },
  cleanup() { L.root = null; },
};
