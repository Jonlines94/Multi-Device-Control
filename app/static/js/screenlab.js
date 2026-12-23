import { h, clear, toast, busy } from './ui.js';
import { api } from './api.js';
import { shell } from './shell.js';
import { state } from './state.js';

// SCREEN CAPTURE LAB: an engineering tool. Pick a managed device, set its SCREEN SOURCE, then try every
// legitimate capture method that applies to it. A frame only counts as PASS after the engineer confirms it matches
// what the physical device is showing. Nothing here generates or substitutes a picture.
const L = { id: null, data: null, runs: [], busy: false, root: null, shown: null, bridge: null, pair: null, pairTimer: null, bench: null };

const MODE_LABEL = { AUTO: 'Auto', APPLE_LIVE: 'Apple TV live (tvOS 27, Screen Bridge)', APPLE_NATIVE: 'Apple native', MAC_AIRPLAY: 'Mac AirPlay (QuickTime method)', GOOGLE_ADB: 'Google TV screen view (ADB)', GOOGLE_NATIVE: 'Google native', NETWORK_VIDEO: 'Network video', EXTERNAL_AV: 'External AV', NONE: 'None' };
const STATUS_CLASS = { PASS: 'ok', FRAME_RECEIVED: 'info', FAIL: 'bad', FAIL_NOT_MATCHING: 'bad', NOT_SUPPORTED: 'warn', UNAVAILABLE: 'warn', INFO: 'info', NEEDS_SETUP: 'warn' };
const NETWORK = ['NETWORK_VIDEO', 'EXTERNAL_AV'];

const hashId = () => Number((location.hash.split('/')[2] || '').split('?')[0]) || null;
const lastRun = (m) => [...L.runs].reverse().find((r) => r.method === m);

async function load() {
  if (!L.id) {
    L.data = null; L.runs = [];
    try { L.fleet = await api.get('/atv-bridge/devices'); } catch (e) { L.fleet = null; }
    try { L.gfleet = await api.get('/google-adb/devices'); } catch (e) { L.gfleet = null; }
    return draw();
  }
  try {
    L.data = await api.get(`/screen-lab/methods?device_id=${L.id}`);
    L.runs = L.data.runs || [];
    L.src = await api.get(`/screen-sources/${L.id}`);
    L.bridge = L.data.device.provider === 'ANDROID_TV' ? null : await api.get(`/atv-bridge/status?device_id=${L.id}`).catch(() => null);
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
  // a Google TV has no picture of its own: a new source starts on Network video (an encoder stream)
  const thisDev = state.devices.find((d) => d.id === L.id) || {};
  mode.value = cur.mode === 'AUTO' && !cur.address && thisDev.provider === 'ANDROID_TV' && (env.modes || []).includes('NETWORK_VIDEO') ? 'NETWORK_VIDEO' : cur.mode;
  const labels = env.type_labels || {};
  const type = h('select', {}, ...(env.types || []).map((t) => h('option', { value: t, text: labels[t] || t })));
  type.value = cur.source_type || (env.types || [])[0] || '';
  // UDP (0.25.0): the network card the multicast is joined on is kept in the address as ?localaddr=
  const splitUdp = (a) => { const m = /[?&]localaddr=([0-9.]+)/.exec(a || ''); return { base: (a || '').replace(/[?&]localaddr=[0-9.]+/, '').replace(/\?$/, ''), card: m ? m[1] : '' }; };
  const start = cur.source_type === 'UDP' ? splitUdp(cur.address) : { base: cur.address || '', card: '' };
  const addr = h('input', { type: 'text', value: start.base, autocomplete: 'off', spellcheck: 'false' });
  const ifaces = env.interfaces || [];
  const card = h('select', { 'aria-label': 'Network card' }, h('option', { value: '', text: 'Let Windows choose' }),
    ...ifaces.map((i) => h('option', { value: i.address, text: `${i.name} - ${i.address}${i.up ? '' : ' (down)'}` })));
  card.value = start.card;
  const PH = { HTTP_SNAPSHOT: 'http://encoder/snapshot.jpg', MJPEG: 'http://encoder/video.mjpg', RTSP: 'rtsp://encoder/stream1',
    HLS: 'http://encoder/live/index.m3u8', SRT: 'srt://encoder:9000', UDP: 'udp://239.1.1.1:5000' };
  const HINT = { UDP: 'The multicast (or unicast) address and port the encoder sends this input to - on a ZeeVee HDb2880i it is set per channel in its web page. About 20 Mbps per 1080 stream.' };
  const user = h('input', { type: 'text', value: '', placeholder: cur.has_credentials ? 'Saved' : 'Optional', autocomplete: 'off' });
  const pass = h('input', { type: 'password', value: '', placeholder: cur.has_credentials ? 'Saved, leave empty to keep' : 'Optional', autocomplete: 'new-password' });
  const label = h('input', { type: 'text', value: cur.expected_label || '', placeholder: 'What this source should show' });
  const fps = h('input', { type: 'number', value: cur.fps || 2, min: '0.2', max: '10', step: '0.5' });
  const addrHint = h('span', { class: 'hint' });
  const cardRow = h('div', { class: 'field' }, h('label', { text: 'Receive on network card' }), card,
    h('span', { class: 'hint', text: "Choose this computer's card on the stream's VLAN. If nothing arrives, the switch must forward the multicast to this computer (IGMP) and Windows Firewall must let FFmpeg receive." }));
  const authRow = h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'User name' }), user), h('div', { class: 'field' }, h('label', { text: 'Password' }), pass));
  const syncType = () => {
    const t = type.value, udp = t === 'UDP';
    addr.placeholder = PH[t] || '';
    addrHint.textContent = HINT[t] || 'Do not put a user name or password in the address.';
    cardRow.style.display = udp ? '' : 'none';
    authRow.style.display = udp ? 'none' : '';
  };
  type.addEventListener('change', syncType);
  const netBox = h('div', {},
    h('div', { class: 'field' }, h('label', { text: 'Source type' }), type),
    h('div', { class: 'field' }, h('label', { text: 'Stream address' }), addr, addrHint),
    cardRow, authRow,
    h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'Expected device' }), label), h('div', { class: 'field' }, h('label', { text: 'Frames per second' }), fps)));
  const liveBox = bridgeBox();
  const sync = () => { netBox.style.display = NETWORK.includes(mode.value) ? '' : 'none'; liveBox.style.display = mode.value === 'APPLE_LIVE' ? '' : 'none'; };
  mode.onchange = sync; sync(); syncType();
  const ff = env.ffmpeg || {};
  const save = h('button', { class: 'btn primary', text: 'Save source' });
  const test = h('button', { class: 'btn', text: 'Test source' });
  save.onclick = () => busy(save, async () => {
    const body = { mode: mode.value, expected_label: label.value, clear_credentials: false };
    if (NETWORK.includes(mode.value)) {
      let address = addr.value.trim();
      if (type.value === 'UDP' && card.value) address += `${address.includes('?') ? '&' : '?'}localaddr=${card.value}`;
      Object.assign(body, { source_type: type.value, address, fps: Number(fps.value) || 2 });
      if (pass.value && type.value !== 'UDP') { body.username = user.value; body.password = pass.value; }
    }
    try { await api.put(`/screen-sources/${L.id}`, body); toast('Screen source saved', 'success'); await load(); } catch (e) { toast(e.message, 'error'); }
  });
  test.onclick = () => busy(test, async () => {
    try { const r = await api.post(`/screen-sources/${L.id}/test`, {}); await load(); L.shown = r.result.run_id; draw(); } catch (e) { toast(e.message, 'error'); }
  });
  return h('div', { class: 'lab-sec' }, h('h3', { text: 'Screen source' }),
    h('div', { class: 'field' }, h('label', { text: 'Source' }), mode),
    netBox, liveBox,
    h('div', { class: 'hint faint', text: ff.available ? 'FFmpeg found: RTSP, HLS, SRT and UDP / RTP multicast are available.' : 'FFmpeg is not installed: HTTP snapshot and MJPEG work without it; RTSP, HLS, SRT and UDP multicast need it (winget install ffmpeg).' }),
    h('div', { class: 'row', style: 'gap:8px;margin-top:10px' }, save, test));
}


// APPLE TV LIVE (0.18.0): the Screen Bridge needs Apple's tvOS developer image folder (once) and a pairing per Apple TV.
function bridgeBox() {
  const b = L.bridge;
  if (!b) return h('div', { class: 'hint faint', text: 'Apple TV live is for Apple TV devices.' });
  const box = h('div', { class: 'lab-bridge' });
  if (!b.available) { box.append(h('div', { class: 'lab-status bad', text: b.reason })); return box; }
  const ddi = b.ddi || {};
  const path = h('input', { type: 'text', value: ddi.ok ? '' : (ddi.path || ''), placeholder: 'Folder path, for example /Users/admin/Downloads/tvOS_DDI', autocomplete: 'off', spellcheck: 'false' });
  const use = h('button', { class: 'btn small', text: 'Use this folder' });
  const useFolder = (p) => busy(use, async () => {
    try { const r = await api.post('/atv-bridge/ddi', { path: p, import_copy: true }); toast(`Developer image ${r.ddi.build} ready`, 'success'); await load(); } catch (e) { toast(e.message, 'error'); }
  });
  use.onclick = () => useFolder(path.value.trim());
  const found = (b.candidates || []).filter((c) => c.ok && c.path !== ddi.path);
  box.append(h('div', { class: 'field' }, h('label', { text: "Apple's tvOS developer image" }),
    ddi.ok ? h('div', { class: 'lab-status ok', text: `Ready: build ${ddi.build}` }) : h('div', { class: 'lab-status warn', text: ddi.reason || 'Not chosen' }),
    ddi.ok ? h('div', { class: 'hint faint', text: ddi.path }) : null,
    ...found.map((c) => h('button', { class: 'btn small', style: 'margin-top:6px', text: `Use ${c.build} found in ${c.path}`, onclick: (e) => busy(e.currentTarget, () => useFolder(c.path)) })),
    h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, path, use),
    h('span', { class: 'hint', text: 'The tvOS_DDI folder taken from Xcode 27 (build 27xxx or later). It is copied into the controller\'s data folder.' })));
  const dev = b.device || {};
  const p = L.pair;
  const pairBtn = h('button', { class: 'btn small', text: dev.paired ? 'Pair again' : 'Pair this Apple TV' });
  pairBtn.onclick = () => busy(pairBtn, async () => {
    try { L.pair = await api.post(`/atv-bridge/${L.id}/pair`, {}); pollPair(); draw(); } catch (e) { toast(e.message, 'error'); }
  });
  const forget = h('button', { class: 'btn small quiet', text: 'Forget pairing' });
  forget.onclick = () => busy(forget, async () => { try { await api.del(`/atv-bridge/${L.id}/pair`); await load(); } catch (e) { toast(e.message, 'error'); } });
  const pairArea = h('div', {});
  if (p && p.device_id === L.id && !['PAIRED', 'ERROR'].includes(p.state)) {
    if (p.state === 'NEED_PIN') {
      const pin = h('input', { type: 'text', inputmode: 'numeric', placeholder: 'PIN on the TV', autocomplete: 'off', style: 'max-width:140px' });
      const send = h('button', { class: 'btn small primary', text: 'Pair' });
      send.onclick = () => busy(send, async () => { try { L.pair = await api.post(`/atv-bridge/pair/${p.session}/pin`, { pin: pin.value }); draw(); } catch (e) { toast(e.message, 'error'); } });
      pin.onkeydown = (e) => { if (e.key === 'Enter') send.click(); };
      pairArea.append(h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, pin, send));
      setTimeout(() => pin.focus(), 0);
    } else pairArea.append(h('div', { class: 'faint', style: 'margin-top:6px', text: (p.text || 'Searching for the Apple TV…') }));
  } else if (p && p.device_id === L.id && p.state === 'ERROR') pairArea.append(h('div', { class: 'lab-status bad', style: 'margin-top:6px', text: p.text }));
  box.append(h('div', { class: 'field' }, h('label', { text: 'Pairing for screen view' }),
    dev.paired ? h('div', { class: 'lab-status ok', text: `Paired${dev.pairing && dev.pairing.name ? ` as ${dev.pairing.name}` : ''}${dev.pairing && dev.pairing.paired_at ? `, ${dev.pairing.paired_at.replace('T', ' ')}` : ''}` })
      : h('div', { class: 'lab-status warn', text: dev.replaced ? 'Pairing was replaced by another Apple TV - pair again' : 'Not paired' }),
    h('div', { class: 'hint', text: `On the Apple TV open Settings, Remotes and Devices, Remote App and Devices, then press Pair. Apple TV ${dev.ip || '(no IP address on record)'}.` }),
    h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, pairBtn, dev.paired ? forget : null), pairArea));
  const w = b.wall || {};
  const wl = h('input', { type: 'checkbox', checked: !!w.wall_live });
  const maxT = h('input', { type: 'number', min: '0', max: '40', step: '1', value: w.max_live_tiles ?? 9, style: 'max-width:90px' });
  const tfps = h('input', { type: 'number', min: '1', max: '15', step: '1', value: w.tile_fps ?? 6, style: 'max-width:90px' });
  const small = h('input', { type: 'checkbox', checked: w.request_small !== false });
  const saveW = h('button', { class: 'btn small', text: 'Save wall settings' });
  saveW.onclick = () => busy(saveW, async () => {
    try {
      await api.post('/atv-bridge/wall', { wall_live: wl.checked, max_live_tiles: Number(maxT.value), tile_fps: Number(tfps.value), request_small: small.checked });
      toast('Wall settings saved - they apply straight away.', 'success'); await load();
    } catch (e) { toast(e.message, 'error'); }
  });
  box.append(h('div', { class: 'field' }, h('label', { text: 'Screen Wall (all Apple TVs on Apple TV live)' }),
    h('label', { class: 'row', style: 'gap:8px;align-items:center' }, wl, h('span', { text: 'Live tiles' })),
    h('div', { class: 'row', style: 'gap:12px;margin-top:6px' },
      h('div', { class: 'field' }, h('label', { text: 'Most tiles live at once' }), maxT),
      h('div', { class: 'field' }, h('label', { text: 'Tile frames per second' }), tfps)),
    h('label', { class: 'row', style: 'gap:8px;align-items:center;margin-top:6px' }, small, h('span', { text: 'Ask the Apple TVs for a smaller picture (less work for this computer)' })),
    h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, saveW, benchBtn(maxT)),
    L.bench ? benchView(L.bench, maxT) : null,
    h('span', { class: 'hint', text: `Tiles over the limit show a still every ${b.still_every_s || 15} seconds and turn live when a place frees up. Live now: ${(b.live_tiles || []).length}. The expanded view is always live.` })));
  box.append(h('div', { class: 'hint faint', text: 'Needs tvOS 27 or later. Protected video shows black.' }));
  return box;
}

// SPEED TEST (0.19.1): how fast this computer decodes an Apple TV's 4K stream, and what that means for live tiles.
function benchBtn(maxT) {
  const b = h('button', { class: 'btn small', text: 'Test this computer' });
  b.onclick = () => busy(b, async () => {
    try { L.bench = await api.post('/atv-bridge/bench', {}); draw(); } catch (e) { toast(e.message, 'error'); }
  });
  return b;
}
function benchView(r, maxT) {
  const rows = (r.results || []).map((x) => h('tr', {},
    h('td', { text: x.decoder }), h('td', { text: x.error ? 'not available' : `${x.decode_ms ?? '-'} ms` }),
    h('td', { text: x.error ? '' : `${x.fps_achieved} fps` })));
  const use = h('button', { class: 'btn small', text: `Use ${r.suggested_live_tiles} live tiles` });
  use.onclick = () => busy(use, async () => {
    try { await api.post('/atv-bridge/wall', { max_live_tiles: r.suggested_live_tiles }); maxT.value = r.suggested_live_tiles; toast('Saved', 'success'); } catch (e) { toast(e.message, 'error'); }
  });
  return h('div', { class: 'lab-sec', style: 'margin-top:8px' },
    h('div', { text: `Best decoder here: ${r.best} (${r.hardware ? 'graphics hardware' : 'processor'}), ${r.cpus} processor cores.` }),
    h('table', { class: 'lab-table', style: 'margin-top:6px' }, h('thead', {}, h('tr', {}, h('th', { text: 'Decoder' }), h('th', { text: 'Time per 4K frame' }), h('th', { text: 'Top speed' }))), h('tbody', {}, ...rows)),
    h('div', { class: 'hint', style: 'margin-top:6px', text: `Estimate: about ${r.suggested_live_tiles} tiles live at once on this computer (each live Apple TV sends up to 60 frames a second while its picture moves). Check it on the Screen Wall: each tile shows its real frame rate.` }),
    h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, use));
}

function pollPair() {
  clearTimeout(L.pairTimer);
  const step = async () => {
    if (!L.pair || !L.root) return;
    try {
      const prev = L.pair.state;
      L.pair = await api.get(`/atv-bridge/pair/${L.pair.session}`);
      if (L.pair.state === 'PAIRED') { toast('Apple TV paired for screen view', 'success'); await load(); return; }
      if (L.pair.state !== prev || L.pair.state === 'SEARCHING') draw();
      if (L.pair.state !== 'ERROR') L.pairTimer = setTimeout(step, 1000);
    } catch (e) { /* the session ended */ }
  };
  L.pairTimer = setTimeout(step, 1000);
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
  const one = h('div', { class: 'lab-sec' }, h('h3', { text: L.id ? 'Screen setup for one TV' : 'Advanced: a different screen source for one TV' }),
    h('div', { class: 'field' }, h('label', { text: 'TV' }), deviceSelect()),
    h('div', { class: 'hint faint', text: L.id ? 'A frame is PASS only when you confirm it matches what the physical device shows. Protected video may be black. That is expected.'
      : 'Only needed for special set-ups, such as a video encoder in front of a TV. Most TVs just need pairing in the lists above.' }));
  if (!L.id) {
    // 0.29.0: plain steps first, the everyday lists next, the advanced option last
    root.append(h('div', { class: 'lab-sec lab-intro' }, h('h3', { text: 'See what every TV is showing' }),
      h('div', { class: 'lab-intro-cols' },
        h('div', {}, h('b', { text: 'Apple TV' }), h('p', { text: 'Press Pair next to the TV (or Pair all). A code appears on the TV; type it here. Once per TV.' })),
        h('div', {}, h('b', { text: 'Google TV' }), h('p', { text: 'On the TV turn on Developer options, then USB debugging. Press Connect here and allow it on the TV. Once per TV.' }))),
      h('p', { class: 'hint faint', text: 'Paired TVs show live on the Screen Wall by themselves. Netflix, Disney+ and other protected video shows black - that is expected.' })));
    if (L.fleet) root.append(fleetBox());
    if (L.gfleet && L.gfleet.devices.length) root.append(googleBox());
    root.append(one);
    return;
  }
  root.append(one);
  if (!L.data) return;
  root.append(h('div', { class: 'lab-grid' }, h('div', {}, sourceForm()), h('div', {}, frameBox())), methodsTable());
}

// ------------------------------------------------------------- Apple TV screen view, every device (0.26.0) ----
// One list of every Apple TV and whether it can show its screen yet. "Pair all unpaired" walks through them one
// after another: each one shows a PIN on its TV, you type it here, and the next starts. Once paired, an Apple TV on
// AUTO shows live on the Screen Wall with no further setting.
const FSTATE = { READY: ['Ready', 'ok'], NOT_PAIRED: ['Not paired', 'warn'], PAIR_AGAIN: ['Pair again', 'bad'], NOT_READY: ['Not ready', 'warn'] };
function fleetBox() {
  const f = L.fleet, Q = (L.queue = L.queue || { ids: [], cur: null, sess: null, done: 0 });
  const box = h('div', { class: 'lab-sec atv-fleet' });
  const c = f.counts || {};
  box.append(h('h3', { text: 'Apple TV screen view' }),
    h('div', { class: 'hint faint', text: `${c.READY || 0} ready · ${(c.NOT_PAIRED || 0) + (c.PAIR_AGAIN || 0)} to pair · ${c.NOT_READY || 0} not ready. A paired Apple TV shows live on the Screen Wall by itself (source Auto).` }));
  if (!f.available) { box.append(h('div', { class: 'lab-status bad', text: f.reason })); return box; }
  if (!f.ddi || !f.ddi.ok) {
    // 0.29.0: choose the folder right here (once for every Apple TV), no need to open a TV first
    const path = h('input', { type: 'text', placeholder: 'Folder path, for example C:\\Users\\you\\Downloads\\tvOS_DDI', autocomplete: 'off', spellcheck: 'false', style: 'flex:1;min-width:240px' });
    const use = h('button', { class: 'btn primary small', type: 'button', text: 'Use this folder' });
    use.onclick = () => busy(use, async () => {
      try { const r = await api.post('/atv-bridge/ddi', { path: path.value.trim(), import_copy: true }); toast(`Developer image ${r.ddi.build} ready`, 'success'); L.fleet = await api.get('/atv-bridge/devices'); draw(); } catch (e) { toast(e.message, 'error'); }
    });
    box.append(h('div', { class: 'lab-status warn', text: `First, Apple's tvOS developer image (once on this computer, for every Apple TV): ${(f.ddi && f.ddi.reason) || 'not chosen yet'}.` }),
      h('div', { class: 'row', style: 'gap:8px;margin:8px 0 4px;flex-wrap:wrap' }, path, use),
      h('div', { class: 'hint faint', text: 'This is the tvOS_DDI folder from Xcode 27 or later on a Mac. Put it in Downloads or on the Desktop and it is found by itself - or paste its path here.' }));
  }
  const todo = f.devices.filter((d) => ['NOT_PAIRED', 'PAIR_AGAIN'].includes(d.state) && String(d.status).toLowerCase() === 'online');
  const allBtn = h('button', { class: 'btn primary', type: 'button', disabled: !todo.length || !f.ddi?.ok || !!Q.cur, text: todo.length ? `Pair all unpaired (${todo.length})` : 'Nothing to pair' });
  allBtn.onclick = () => { Q.ids = todo.map((d) => d.id); Q.done = 0; nextInQueue(); };
  const stopBtn = Q.cur ? h('button', { class: 'btn', type: 'button', text: 'Stop after this one', onclick: () => { Q.ids = []; draw(); } }) : null;
  box.append(h('div', { class: 'row', style: 'gap:8px;margin:8px 0' }, allBtn, stopBtn,
    Q.cur || Q.done ? h('span', { class: 'faint', text: `${Q.done} paired${Q.ids.length ? ` · ${Q.ids.length} still to go` : ''}` }) : null));
  const rows = f.devices.map((d) => {
    const [word, cls] = FSTATE[d.state] || [d.state, ''];
    const online = String(d.status).toLowerCase() === 'online';
    const active = Q.cur === d.id;
    const pairBtn = h('button', { class: 'btn small', type: 'button', disabled: !online || !!Q.cur || !f.ddi?.ok, text: d.state === 'READY' ? 'Pair again' : 'Pair' });
    pairBtn.onclick = () => { Q.ids = []; Q.done = 0; startQueuePair(d.id); };
    const row = h('div', { class: 'atvf-row' + (active ? ' active' : '') },
      h('span', { class: 'atvf-name', text: d.name, title: d.location || '' }),
      h('span', { class: 'mono faint', text: d.ip || '-' }),
      h('span', { class: `dot ${online ? 'green' : 'grey'}`, title: online ? 'Online' : 'Offline' }),
      h('span', { class: `lab-pill ${cls}`, text: word, title: d.reason || '' }),
      h('span', { class: 'row', style: 'gap:4px;justify-content:flex-end' }, pairBtn,
        h('a', { class: 'btn small quiet', href: `#/screenlab/${d.id}`, text: 'Open', onclick: () => { L.id = d.id; setTimeout(load, 0); } })));
    if (active && Q.sess) row.append(queueArea(d));
    return row;
  });
  box.append(h('div', { class: 'atvf-list' }, ...rows));
  return box;
}
function queueArea(d) {
  const Q = L.queue, s = Q.sess || {};
  const area = h('div', { class: 'atvf-pair' });
  if (s.state === 'NEED_PIN') {
    const pin = h('input', { type: 'text', inputmode: 'numeric', placeholder: `PIN on ${d.name}`, autocomplete: 'off', style: 'max-width:160px' });
    const send = h('button', { class: 'btn small primary', type: 'button', text: 'Pair' });
    send.onclick = () => busy(send, async () => { try { Q.sess = await api.post(`/atv-bridge/pair/${s.session}/pin`, { pin: pin.value }); draw(); } catch (e) { toast(e.message, 'error'); } });
    pin.onkeydown = (e) => { if (e.key === 'Enter') send.click(); };
    area.append(h('span', { text: 'Type the PIN shown on this Apple TV:' }), pin, send);
    setTimeout(() => pin.focus(), 30);
  } else if (s.state === 'ERROR') {
    area.append(h('span', { class: 'lab-status bad', text: s.text || 'Pairing failed' }),
      h('button', { class: 'btn small', type: 'button', text: 'Try again', onclick: () => startQueuePair(d.id) }),
      h('button', { class: 'btn small quiet', type: 'button', text: Q.ids.length ? 'Skip to the next' : 'Close', onclick: () => { Q.cur = null; Q.sess = null; nextInQueue(); } }));
  } else {
    area.append(h('span', { class: 'faint', text: s.text || (s.state === 'SEARCHING' ? 'Finding the Apple TV pairing service…' : 'Starting…') }));
  }
  return area;
}
async function startQueuePair(id) {
  const Q = L.queue;
  Q.cur = id; Q.sess = { state: 'STARTING' }; draw();
  try { Q.sess = await api.post(`/atv-bridge/${id}/pair`, {}); } catch (e) { Q.sess = { state: 'ERROR', text: e.message }; draw(); return; }
  draw(); pollQueue();
}
function pollQueue() {
  clearTimeout(L.pairTimer);
  const Q = L.queue;
  const step = async () => {
    if (!L.root || !Q.cur || !Q.sess || !Q.sess.session) return;
    try {
      const prev = Q.sess.state;
      Q.sess = await api.get(`/atv-bridge/pair/${Q.sess.session}`);
      if (Q.sess.state === 'PAIRED') { Q.done += 1; toast('Apple TV paired for screen view', 'success'); Q.cur = null; Q.sess = null; await refreshFleet(); nextInQueue(); return; }
      if (Q.sess.state !== prev) draw();
      if (Q.sess.state !== 'ERROR') L.pairTimer = setTimeout(step, 1000);
    } catch (e) { Q.sess = { state: 'ERROR', text: e.message }; draw(); }
  };
  L.pairTimer = setTimeout(step, 1000);
}
async function refreshFleet() { try { L.fleet = await api.get('/atv-bridge/devices'); } catch (e) { /* keep the old list */ } draw(); }
function nextInQueue() {
  const Q = L.queue;
  const id = Q.ids.shift();
  if (id == null) { Q.cur = null; Q.sess = null; refreshFleet(); return; }
  startQueuePair(id);
}

// ------------------------------------------------------- Google TV screen view over ADB (0.27.0) -------------
// Opt-in per TV. A cabled Google TV only allows Wireless debugging on Wi-Fi, so each one is paired ONCE while on
// Wi-Fi; the controller then switches it to the fixed port 5555, which keeps working over the cable until the TV
// restarts. Google TVs that are not paired here stay exactly as before (control only).
const GSTATE = { READY: ['Ready', 'ok'], NOT_PAIRED: ['Not paired', 'warn'], NOT_READY: ['Not ready', 'warn'] };
const G = { open: null, shot: {}, live: {} };
function googleSteps() {
  const li = (t) => h('li', { text: t });
  const none = !(L.gfleet && L.gfleet.counts && L.gfleet.counts.READY);      // open while nothing is set up yet
  return h('details', { class: 'gadb-steps', open: none }, h('summary', { text: 'How to set up a Google TV (once per TV)' }),
    h('p', { text: 'First, on the TV: Settings > System > About. Highlight "Android TV OS build" and press OK 7 times until it says you are a developer.' }),
    h('p', { class: 'strong', text: 'A. USB debugging (try this first - the cable stays in)' }),
    h('ol', {},
      li('Settings > System > Developer options > turn on USB debugging.'),
      li('Here, press Connect next to the TV.'),
      li('The TV asks "Allow USB debugging?": tick "Always allow from this computer" and press OK, then press Connect again.')),
    h('p', { class: 'strong', text: 'B. If A says nothing answered on port 5555: Wireless debugging (Wi-Fi once)' }),
    h('ol', {},
      li('Unplug the network cable and make sure the TV is on Wi-Fi (Settings > Network & Internet). Wireless debugging only turns on over Wi-Fi.'),
      li('Developer options > Wireless debugging: turn it on ("Always allow on this network"), then choose "Pair device with pairing code" and leave that screen open.'),
      li('Here, press Pair and type the IP address and port shown under the code (e.g. 10.30.0.77 : 37001) and the 6-digit code.'),
      li('When it says Ready (cable), plug the network cable back in. After a restart or power cut repeat these steps (no new code), then press Connect.')),
    h('div', { class: 'hint faint', text: 'Protected video (Netflix, Disney+ and similar) shows black. That is expected and is never worked round.' }));
}
function googleBox() {
  const f = L.gfleet, c = f.counts || {};
  const box = h('div', { class: 'lab-sec atv-fleet gadb' });
  box.append(h('h3', { text: 'Google TV screen view (developer mode)' }),
    h('div', { class: 'hint faint', text: `${c.READY || 0} ready · ${c.NOT_PAIRED || 0} not paired · ${c.NOT_READY || 0} not ready. Optional: a Google TV you do not pair here stays control only.` }));
  if (!f.adb) {
    const inst = h('button', { class: 'btn primary', type: 'button', text: 'Install ADB' });
    inst.onclick = () => busy(inst, async () => {
      toast('Installing Google\u2019s ADB tools - this can take a few minutes', 'info');
      try { await api.post('/google-adb/install', {}); toast('ADB installed', 'success'); await refreshGoogle(); } catch (e) { toast(e.message, 'error'); }
    });
    box.append(h('div', { class: 'lab-status warn' }, h('span', { text: 'This computer needs Google\u2019s ADB tool (Android SDK Platform-Tools) to read Google TV screens. ' }), inst));
  }
  box.append(googleSteps());
  const rows = f.devices.map((d) => {
    const [word, cls] = GSTATE[d.state] || [d.state, ''];
    const online = String(d.status).toLowerCase() === 'online';
    const paired = !!d.paired_at;
    const btn = (text, fn, extra = {}) => { const b = h('button', { class: 'btn small' + (extra.primary ? ' primary' : ''), type: 'button', text, disabled: !f.adb }); b.onclick = () => busy(b, fn); return b; };
    const row = h('div', { class: 'atvf-row' + (G.open === d.id ? ' active' : '') },
      h('span', { class: 'atvf-name', text: d.name, title: d.location || '' }),
      h('span', { class: 'mono faint', text: d.ip || '-' }),
      h('span', { class: `dot ${online ? 'green' : 'grey'}`, title: online ? 'Online' : 'Offline' }),
      h('span', { class: `lab-pill ${cls}`, text: word + (d.fixed_port ? ' (cable)' : ''), title: d.reason || '' }),
      h('span', { class: 'row', style: 'gap:4px;justify-content:flex-end' },
        btn('Connect', async () => {
          try { const r = await api.post(`/google-adb/${d.id}/connect`, {}); toast(r.fixed_port ? 'Connected over the cable (port 5555)' : 'Connected (wireless debugging)', 'success'); await refreshGoogle(); } catch (e) { toast(e.message, 'error'); }
        }, { primary: !paired }),
        btn(paired ? 'Pair again' : 'Pair (Wi-Fi)', async () => { G.open = G.open === d.id ? null : d.id; draw(); }),
        paired ? btn('Test', async () => {
          try { G.shot[d.id] = (await api.post(`/google-adb/${d.id}/test`, {})).image; draw(); } catch (e) { toast(e.message, 'error'); }
        }) : null,
        paired ? btn('Live test', async () => {
          toast('Testing the live picture and timing the delay - about a minute. Keep live TV or a video playing on the TV.', 'info');
          try { G.live[d.id] = await api.post(`/google-adb/${d.id}/live-test`, {}); draw(); } catch (e) { toast(e.message, 'error'); }
        }) : null,
        paired ? btn('Forget', async () => {
          if (!confirm(`Forget the screen-view pairing for ${d.name}?`)) return;
          try { await api.del(`/google-adb/${d.id}/pair`); delete G.shot[d.id]; await refreshGoogle(); } catch (e) { toast(e.message, 'error'); }
        }) : null));
    if (G.open === d.id) row.append(googlePairArea(d));
    if (G.live[d.id]) row.append(liveReport(d, G.live[d.id]));
    if (G.shot[d.id]) row.append(h('div', { class: 'atvf-pair' }, h('img', { src: G.shot[d.id], alt: `Screen of ${d.name}`, style: 'max-width:320px;border-radius:6px' }),
      h('span', { class: 'faint', text: 'Does this match what the TV shows?' })));
    return row;
  });
  box.append(h('div', { class: 'atvf-list' }, ...rows));
  return box;
}
function googlePairArea(d) {
  const ip = h('input', { type: 'text', placeholder: 'IP on Wi-Fi (e.g. 10.30.0.77)', autocomplete: 'off', value: d.wifi_ip || '', style: 'max-width:170px' });
  const port = h('input', { type: 'text', inputmode: 'numeric', placeholder: 'Port', autocomplete: 'off', style: 'max-width:80px' });
  const code = h('input', { type: 'text', inputmode: 'numeric', placeholder: '6-digit code', autocomplete: 'off', style: 'max-width:120px' });
  const go = h('button', { class: 'btn small primary', type: 'button', text: 'Pair' });
  go.onclick = () => busy(go, async () => {
    try {
      const r = await api.post(`/google-adb/${d.id}/pair`, { wifi_ip: ip.value.trim() || null, pair_port: Number(port.value), code: code.value });
      toast(r.fixed_port ? 'Paired - plug the network cable back in' : 'Paired (wireless debugging only - it may stop when the cable goes back in)', 'success');
      G.open = null; await refreshGoogle();
    } catch (e) { toast(e.message, 'error'); }
  });
  // the TV shows "10.30.0.77:37001": pasting that into the IP box fills both
  ip.oninput = () => { const m = ip.value.match(/^\s*([\d.]+):(\d+)\s*$/); if (m) { ip.value = m[1]; port.value = m[2]; code.focus(); } };
  code.onkeydown = (e) => { if (e.key === 'Enter') go.click(); };
  setTimeout(() => ip.focus(), 30);
  return h('div', { class: 'atvf-pair' }, h('span', { text: 'From "Pair device with pairing code" on the TV:' }), ip, h('span', { text: ':' }), port, code, go);
}
function liveReport(d, r) {
  const ok = String(r.result || '').startsWith('WORKS');
  const text = JSON.stringify({ device: d.name, ...r }, null, 2);
  const copy = h('button', { class: 'btn small', type: 'button', text: 'Copy report' });
  copy.onclick = async () => { try { await navigator.clipboard.writeText(text); toast('Report copied - paste it to Claude', 'success'); } catch (e) { toast('Could not copy', 'error'); } };
  const close = h('button', { class: 'btn small quiet', type: 'button', text: 'Close' });
  close.onclick = () => { delete G.live[d.id]; draw(); };
  return h('div', { class: 'atvf-pair', style: 'flex-direction:column;align-items:stretch' },
    h('div', { class: `lab-status ${ok ? 'ok' : 'warn'}`, text: `Live test: ${r.result}` }),
    h('pre', { class: 'mono', style: 'max-height:220px;overflow:auto;white-space:pre-wrap;font-size:11px;margin:6px 0', text }),
    h('div', { class: 'row', style: 'gap:6px' }, copy, close));
}
async function refreshGoogle() { try { L.gfleet = await api.get('/google-adb/devices'); } catch (e) { /* keep */ } draw(); }

export const screenLabPage = {
  id: 'screenlab', label: 'Screen setup',
  async render(root) {
    L.root = h('div', { class: 'lab-page' });
    root.append(L.root);
    shell.setPage({ title: 'Screen setup', meta: 'See what each TV is showing', actions: [] });
    L.id = hashId();
    await load();
  },
  cleanup() { L.root = null; clearTimeout(L.pairTimer); },
};
