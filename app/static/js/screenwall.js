import { h, clear, toast, openModal, confirmDialog, busy } from './ui.js';
import { api } from './api.js';
import { icon } from './icons.js';
import { shell } from './shell.js';
import { state, deviceById, on } from './state.js';
import { tileStatus, statusDot, appText, STATUS_COLOR } from './wallcommon.js';
import { openDeviceSelector } from './wallselect.js';
import { openExpanded, closeExpanded, expandedDeviceId } from './wallexpand.js';
import { createRemote } from './remote.js';

// SCREEN WALL: a 5 x 5 multiviewer of managed devices (positions 1-25, row by row).
// Assignments live in the database and are saved the moment they change. Tiles are drawn from the CENTRAL
// device state: no per-tile polling. The screen area never fakes a picture - no device offers a screen source
// today, so every populated tile shows SCREEN PREVIEW NOT AVAILABLE.
const PAD = (n) => String(n).padStart(2, '0');
const W = { ctrl: false, picked: new Set(), remote: null, panel: null, walls: [], wall: null, edit: false, mode: false, tiles: [], root: null, grid: null, offs: [], dragFrom: null, sel: null, vis: null, caps: {}, meta: {}, seqs: {}, timer: null, ticking: false };

const remember = (id) => { try { sessionStorage.setItem('atvfc.wall', String(id)); } catch (e) { /* convenience only */ } };
const remembered = () => { try { return Number(sessionStorage.getItem('atvfc.wall')) || null; } catch (e) { return null; } };

async function loadWalls(prefer) {
  const data = await api.get('/screen-walls');
  W.walls = data.walls;
  const want = prefer || (W.wall && W.wall.id) || remembered();
  const pick = W.walls.find((w) => w.id === want) || W.walls.find((w) => w.is_default) || W.walls[0];
  await loadWall(pick.id);
}
async function loadWall(id) {
  W.wall = (await api.get(`/screen-walls/${id}`)).wall;
  remember(id);
  W.seqs = {}; W.meta = {};
  await loadCaps();
  report(true);
  draw();
  startFrames();
}
// What each device's screen source can deliver (from its SCREEN SOURCE mapping). Only devices that can show a
// picture are ever polled, and they are polled by ONE timer for the whole wall.
async function loadCaps() {
  try { W.caps = (await api.get('/screen-walls/capabilities')).devices || {}; } catch (e) { W.caps = {}; }
}
const hasPicture = (id) => !!(W.caps[String(id)] && W.caps[String(id)].has_picture);
const FRAME_MS = 400;
const LIVE_FRAME_MS = 150;
function startFrames() {
  stopFrames();
  if (!W.wall || !W.wall.slot_list.some((s) => s.device_id != null && hasPicture(s.device_id))) return;
  const gen = W.gen = (W.gen || 0) + 1;
  W.timer = setTimeout(() => loop(gen), FRAME_MS);
}
function stopFrames() { if (W.timer) clearTimeout(W.timer); W.timer = null; W.gen = (W.gen || 0) + 1; }
// Live tiles (0.19.0) need quicker refreshes than stills: poll faster only while a tile is live.
async function loop(gen) {
  if (gen !== W.gen) return;
  await tick();
  if (gen !== W.gen) return;                       // stopped or restarted meanwhile: this chain ends
  const live = Object.values(W.meta || {}).some((m) => m && m.live);
  W.timer = setTimeout(() => loop(gen), live ? LIVE_FRAME_MS : FRAME_MS);
}
async function tick() {
  if (W.ticking || document.hidden || !W.wall) return;
  W.ticking = true;
  try {
    const m = (await api.get('/screen-sources/frames')).frames || {};
    W.meta = m;
    W.wall.slot_list.forEach((s, i) => { if (s.device_id != null && hasPicture(s.device_id)) paintFrame(W.tiles[i], s.device_id, m[String(s.device_id)]); });
  } catch (e) { /* server briefly unreachable: keep the last pictures */ } finally { W.ticking = false; }
}
// Show the newest picture; label what it really is (source, size, rate); never invent one.
function paintFrame(t, id, m) {
  if (!t) return;
  const img = t.querySelector('.wframe'), np = t.querySelector('.wnp'), tag = t.querySelector('.wsrc'), msg = t.querySelector('.wnp-msg');
  if (!img) return;
  if (m && m.seq > 0) {
    if (W.seqs[id] !== m.seq) { W.seqs[id] = m.seq; img.src = `/api/screen-sources/${id}/frame?seq=${m.seq}`; }
    const stale = m.age_s != null && m.age_s > (m.stale_after_s || 6);
    t.classList.toggle('has-frame', true); t.classList.toggle('stale', stale);
    if (tag) tag.textContent = stale ? 'NO SIGNAL' : m.source === 'apple_live' ? (m.live ? `APPLE TV LIVE · ${m.fps} FPS${m.decoder ? (m.gpu ? ' · GPU' : ' · CPU') : ''}` : `APPLE TV · STILL EVERY ${m.still_every_s || 15} S`)
      : `${(m.source || '').replace('network_video', 'NETWORK VIDEO').replace('appletv', 'APPLE TV').toUpperCase()} · ${m.width}×${m.height} · ${m.fps} FPS`;
  } else {
    t.classList.remove('has-frame', 'stale');
    if (msg) msg.textContent = m && m.error ? m.error : m && m.note ? m.note.toUpperCase() : m ? 'CONNECTING…' : 'WAITING FOR SOURCE';
  }
}
function setWall(wall) {
  W.wall = wall;
  const i = W.walls.findIndex((w) => w.id === wall.id);
  if (i >= 0) W.walls[i] = { ...W.walls[i], name: wall.name, assigned: wall.assigned, is_default: wall.is_default };
  draw();
}
// The wall is "visible": tell the server so it can start the previews it needs (none exist today) and
// release every one when we leave. Never starts anything just because a wall exists.
function report(force) {
  const visible = !!(W.root && W.root.isConnected && !document.hidden && W.wall);
  const key = visible ? W.wall.id : 0;
  if (!force && W.vis === key) return;
  if (W.vis && W.vis !== key) api.post(`/screen-walls/${W.vis}/view`, { visible: false }).catch(() => {});
  W.vis = key;
  if (visible) api.post(`/screen-walls/${W.wall.id}/view`, { visible: true }).catch(() => {});
}

// ------------------------------------------------------------------ page / toolbar ----
function meta() {
  const w = W.wall;
  return w ? `${w.name}  ·  ${w.slots} SLOTS  ·  ${w.assigned} ASSIGNED` : '';
}
function actions() {
  const sel = h('select', { class: 'wall-select', 'aria-label': 'Wall', onchange: (e) => loadWall(Number(e.target.value)) },
    ...W.walls.map((w) => h('option', { value: String(w.id), text: w.name + (w.is_default ? '  (default)' : ''), selected: W.wall && w.id === W.wall.id })));
  const menu = h('button', { class: 'btn icon', type: 'button', 'aria-label': 'Wall options', title: 'Wall options', onclick: (e) => wallMenu(e.currentTarget) }, icon('more', 15));
  return [sel, menu,
    h('button', { class: 'btn' + (W.ctrl ? ' primary' : ''), type: 'button', id: 'wall-remote-btn', title: 'Control several devices on this wall at once', onclick: () => setCtrl(!W.ctrl) }, icon('control', 14), W.ctrl ? 'Close remote' : 'Remote'),
    h('button', { class: 'btn' + (W.edit ? ' primary' : ''), type: 'button', id: 'wall-edit-btn', onclick: () => { W.edit = !W.edit; if (W.edit) setCtrl(false, true); draw(); } }, icon('edit', 14), W.edit ? 'Done' : 'Edit wall'),
    h('button', { class: 'btn', type: 'button', id: 'wall-mode-btn', onclick: () => setMode(true) }, icon('expand', 14), 'Wall mode')];
}
function wallMenu(anchor) {
  document.querySelectorAll('.wall-menu').forEach((n) => n.remove());
  const w = W.wall;
  const close = () => { menu.remove(); document.removeEventListener('mousedown', away, true); };
  const away = (e) => { if (!menu.contains(e.target)) close(); };
  const item = (label, fn, danger) => h('button', { class: 'wm-item' + (danger ? ' danger' : ''), type: 'button', text: label, onclick: () => { close(); fn(); } });
  const menu = h('div', { class: 'wall-menu', role: 'menu' },
    item('New wall…', () => nameDialog('New wall', '', 'Create wall', async (n) => { const r = await api.post('/screen-walls', { name: n }); await loadWalls(r.wall.id); })),
    item('Rename wall…', () => nameDialog('Rename wall', w.name, 'Rename', async (n) => { setWall((await api.patch(`/screen-walls/${w.id}`, { name: n })).wall); })),
    item('Duplicate wall…', () => nameDialog('Duplicate wall', `${w.name} Copy`, 'Duplicate', async (n) => { const r = await api.post(`/screen-walls/${w.id}/duplicate`, { name: n }); await loadWalls(r.wall.id); })),
    w.is_default ? null : item('Set as default wall', async () => { setWall((await api.post(`/screen-walls/${w.id}/default`)).wall); await loadWalls(w.id); }),
    item('Screen capture lab…', () => { location.hash = '#/screenlab'; }),
    item('Delete wall…', () => deleteWall(), true));
  const r = anchor.getBoundingClientRect();
  Object.assign(menu.style, { top: `${r.bottom + 4}px`, right: `${Math.max(8, window.innerWidth - r.right)}px` });
  document.body.append(menu);
  setTimeout(() => document.addEventListener('mousedown', away, true), 0);
}
function nameDialog(title, initial, confirmLabel, run) {
  const input = h('input', { type: 'text', maxLength: 40, value: initial, 'aria-label': 'Wall name', autocomplete: 'off', spellcheck: false });
  const err = h('div', { class: 'wall-err' });
  const go = async () => {
    err.textContent = '';
    try { await run(input.value); m.close(); } catch (e) { err.textContent = e.message; }
  };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  const m = openModal({ title, body: [h('div', { class: 'field' }, h('label', { text: 'Wall name' }), input), err],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), h('button', { class: 'btn primary', type: 'button', text: confirmLabel, onclick: go })] });
  setTimeout(() => { input.focus(); input.select(); }, 30);
}
async function deleteWall() {
  const w = W.wall;
  if (W.walls.length <= 1) { toast('At least one wall is required. Rename it or clear its slots instead.', 'warn', 5000); return; }
  const ok = await confirmDialog({ title: 'Delete wall', message: `Delete "${w.name}"? The devices on it are not affected.`, confirmLabel: 'Delete wall', danger: true });
  if (!ok) return;
  let confirm = false;
  if (w.is_default) {
    confirm = await confirmDialog({ title: 'Default wall', message: `"${w.name}" is the default wall. Delete it anyway? Another wall becomes the default.`, confirmLabel: 'Delete default wall', danger: true });
    if (!confirm) return;
  }
  try { await api.del(`/screen-walls/${w.id}${confirm ? '?confirm=true' : ''}`); W.wall = null; await loadWalls(); toast('Wall deleted', 'ok'); } catch (e) { toast(e.message, 'error'); }
}

// ------------------------------------------------------------------ grid ----
function draw() {
  if (!W.root) return;
  shell.setPage({ title: 'Screen Wall', meta: meta(), actions: W.mode ? [] : actions() });
  document.body.classList.toggle('wall-edit', W.edit);
  W.root.classList.toggle('editing', W.edit);
  clear(W.grid);
  W.tiles = [];
  if (!W.wall) return;
  W.wall.slot_list.forEach((s) => { const t = buildTile(s); W.tiles.push(t); W.grid.append(t); });
  drawPanel();
}

function deviceFor(s) { return s.device_id != null ? deviceById(s.device_id) : null; }

function buildTile(s) {
  const p = s.position;
  const d = deviceFor(s);
  const removed = s.device_id == null && !!s.removed_name;
  const dead = s.device_id != null && !d;                      // retired / replaced: no longer an active device
  const t = h('div', { class: 'wtile', dataset: { pos: String(p) }, role: 'group', 'aria-label': `Slot ${p}` });
  if (W.edit) t.append(h('div', { class: 'wnum', text: PAD(p) }));
  if (d) populated(t, s, d);
  else if (removed || dead) removedTile(t, s, dead ? 'Device unavailable' : s.removed_name);
  else emptyTile(t, s);
  if (W.edit && (d || removed || dead)) dnd(t, s);
  if (W.edit) t.addEventListener('dragover', (e) => { if (W.dragFrom != null) { e.preventDefault(); t.classList.add('drop'); } });
  if (W.edit) t.addEventListener('dragleave', () => t.classList.remove('drop'));
  if (W.edit) t.addEventListener('drop', (e) => { e.preventDefault(); t.classList.remove('drop'); const from = W.dragFrom; W.dragFrom = null; if (from && from !== p) moveSlot(from, p); });
  return t;
}

function populated(t, s, d) {
  const st = tileStatus(d);
  t.classList.add('has', `st-${st.toLowerCase()}`);
  const app = appText(d);
  t.dataset.sig = sig(d);
  t.append(
    h('div', { class: 'wscreen' }, h('img', { class: 'wframe', alt: `Screen of ${d.room_name}`, draggable: false }), h('div', { class: 'wsrc' }), h('div', { class: 'wnp' },
      h('div', { class: 'wnp-name', text: d.room_name }),
      h('div', { class: 'wnp-plat', text: d.platform }),
      statusDot(st),
      app ? h('div', { class: 'wnp-app', text: app }) : null,
      h('div', { class: 'wnp-msg', text: hasPicture(d.id) ? 'WAITING FOR SOURCE' : 'SCREEN PREVIEW NOT AVAILABLE' }))),
    h('div', { class: 'wstrip' },
      h('div', { class: 'ws1' }, h('span', { class: `dot ${STATUS_COLOR[st]}` }), h('span', { class: 'ws-name', text: d.room_name, title: d.room_name }), h('span', { class: 'ws-plat', text: d.platform })),
      h('div', { class: 'ws2' }, h('span', { class: 'ws-loc', text: d.location_path || '', title: d.location_path || '' }), app ? h('span', { class: 'ws-app', text: app, title: app }) : null)));
  if (hasPicture(d.id) && W.meta[String(d.id)]) { delete W.seqs[d.id]; paintFrame(t, d.id, W.meta[String(d.id)]); }
  if (W.edit) editBar(t, s, true);
  else if (W.ctrl) {
    // WALL REMOTE: a click chooses / un-chooses the device; the small button still opens it on its own
    const on_ = W.picked.has(d.id);
    t.classList.add('pickable'); t.classList.toggle('picked', on_);
    t.tabIndex = 0; t.setAttribute('role', 'checkbox'); t.setAttribute('aria-checked', String(on_));
    t.setAttribute('aria-label', `${d.room_name}, ${st}. ${on_ ? 'Controlled by the wall remote' : 'Not controlled'}`);
    t.append(h('div', { class: 'wtick', 'aria-hidden': 'true' }, on_ ? icon('check', 14) : null),
      h('button', { class: 'wopen', type: 'button', title: `Open ${d.room_name} on its own`, 'aria-label': `Open ${d.room_name}`, onclick: (e) => { e.stopPropagation(); openExpanded(d.id); } }, icon('expand', 13)));
    t.addEventListener('click', () => togglePick(d.id));
  } else {
    t.tabIndex = 0; t.setAttribute('role', 'button'); t.setAttribute('aria-label', `${d.room_name}, ${st}. Open device control`);
    t.addEventListener('click', () => openExpanded(d.id));
    t.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openExpanded(d.id); } });
  }
}
const sig = (d) => [d.room_name, d.platform, d.location_path, tileStatus(d), appText(d), W.ctrl, W.picked.has(d.id)].join('|');

// ------------------------------------------------------------------ wall remote (0.20.0) ----
// One remote for many devices: the buttons and the keyboard go to every chosen tile at the same time.
const wallDeviceIds = () => (W.wall ? W.wall.slot_list.map((s) => s.device_id).filter((id) => id != null && deviceById(id)) : []);
function setCtrl(on_, quiet) {
  if (on_ === W.ctrl) return;
  W.ctrl = on_;
  if (on_) {
    W.edit = false;
    if (!W.picked.size) wallDeviceIds().forEach((id) => W.picked.add(id));     // start with the whole wall
    W.remote = createRemote({ getTargets: () => [...W.picked].filter((id) => wallDeviceIds().includes(id)), fanOut: true });
  } else if (W.remote) { W.remote.destroy(); W.remote = null; }
  drawPanel();
  if (!quiet) draw();
}
function togglePick(id) {
  if (W.picked.has(id)) W.picked.delete(id); else W.picked.add(id);
  refreshPicks();
}
function pickWhere(fn) { W.picked = new Set(wallDeviceIds().filter(fn)); refreshPicks(); }
function refreshPicks() {
  if (W.remote) W.remote.retarget();
  W.wall && W.wall.slot_list.forEach((s, i) => {
    const t = W.tiles[i]; if (!t || s.device_id == null) return;
    const d = deviceById(s.device_id); if (!d) return;
    if (t.dataset.sig !== sig(d)) { const n = buildTile(s); t.replaceWith(n); W.tiles[i] = n; }
  });
  drawPanel();
}
function drawPanel() {
  if (!W.root) return;
  if (!W.ctrl || !W.remote) { if (W.panel) W.panel.remove(); W.panel = null; W.root.classList.remove('with-remote'); return; }
  const ids = wallDeviceIds();
  const n = [...W.picked].filter((id) => ids.includes(id)).length;
  const head = h('div', { class: 'wr-head' },
    h('div', { class: 'wr-title', text: n ? `Controlling ${n} of ${ids.length}` : 'Choose devices' }),
    h('button', { class: 'btn icon quiet', type: 'button', 'aria-label': 'Close remote', title: 'Close remote', onclick: () => setCtrl(false) }, icon('close', 14)));
  const quick = h('div', { class: 'wr-quick' },
    h('button', { class: 'btn small', type: 'button', text: 'All', onclick: () => pickWhere(() => true) }),
    h('button', { class: 'btn small', type: 'button', text: 'Online', onclick: () => pickWhere((id) => tileStatus(deviceById(id)) === 'ONLINE') }),
    h('button', { class: 'btn small', type: 'button', text: 'Apple TV', onclick: () => pickWhere((id) => (deviceById(id).provider || 'APPLE_TV') === 'APPLE_TV') }),
    h('button', { class: 'btn small', type: 'button', text: 'Google TV', onclick: () => pickWhere((id) => deviceById(id).provider === 'ANDROID_TV') }),
    h('button', { class: 'btn small quiet', type: 'button', text: 'None', onclick: () => pickWhere(() => false) }));
  const hint = h('div', { class: 'wr-hint', text: 'Click tiles to choose which devices follow this remote. Tick "Keyboard" on the remote to use the arrow keys, Enter and Backspace.' });
  const body = h('div', { class: 'wr-body' }, head, quick, W.remote.el, hint);
  if (W.panel) W.panel.replaceWith(body); else W.root.append(body);
  W.panel = body; W.panel.classList.add('wall-remote');
  W.root.classList.add('with-remote');
}

function emptyTile(t, s) {
  t.classList.add('empty');
  if (W.mode) { t.append(h('div', { class: 'wscreen' })); return; }
  t.append(h('button', { class: 'wselect', type: 'button', 'aria-label': `Select device for slot ${s.position}`, onclick: () => selectFor(s.position) }, icon('plus', 14), h('span', { text: 'SELECT DEVICE' })));
}
function removedTile(t, s, name) {
  t.classList.add('removed');
  t.append(h('div', { class: 'wscreen' }, h('div', { class: 'wnp' }, h('div', { class: 'wnp-msg bad', text: 'DEVICE REMOVED' }), name ? h('div', { class: 'wnp-name', text: name }) : null,
    W.mode ? null : h('button', { class: 'btn small', type: 'button', text: 'SELECT REPLACEMENT', onclick: () => selectFor(s.position) }))));
  if (W.edit) editBar(t, s, false);
}
function editBar(t, s, hasDevice) {
  t.append(h('div', { class: 'wedit' },
    h('button', { class: 'btn small', type: 'button', text: 'CHANGE DEVICE', onclick: () => selectFor(s.position) }),
    h('button', { class: 'btn small danger', type: 'button', text: 'CLEAR SLOT', onclick: () => clearSlot(s.position) }),
    h('button', { class: 'btn small quiet', type: 'button', text: 'MOVE TO SLOT…', onclick: () => pickSlot(s.position, 'move') }),
    h('button', { class: 'btn small quiet', type: 'button', text: 'SWAP WITH…', onclick: () => pickSlot(s.position, 'swap') })));
}
function dnd(t, s) {
  t.draggable = true;
  t.addEventListener('dragstart', (e) => { W.dragFrom = s.position; t.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', String(s.position)); } catch (x) { /* ignore */ } });
  t.addEventListener('dragend', () => { W.dragFrom = null; t.classList.remove('dragging'); });
}

// ------------------------------------------------------------------ slot actions (all save immediately) ----
function selectFor(position) {
  openDeviceSelector({ wall: W.wall, position, onDone: (wall) => setWall(wall), onJump: (p) => flash(p) });
}
async function clearSlot(position) {
  try { setWall((await api.del(`/screen-walls/${W.wall.id}/slots/${position}`)).wall); } catch (e) { toast(e.message, 'error'); }
}
async function moveSlot(from, to) {
  try { setWall((await api.post(`/screen-walls/${W.wall.id}/slots/${from}/move`, { to_position: to })).wall); } catch (e) { toast(e.message, 'error'); }
}
// MOVE TO SLOT… (empty targets) / SWAP WITH… (occupied targets): the accessible alternative to drag and drop.
function pickSlot(from, mode) {
  const occupied = (s) => s.device_id != null || !!s.removed_name;
  const grid = h('div', { class: 'wpick' });
  W.wall.slot_list.forEach((s) => {
    const d = deviceFor(s);
    const ok = s.position !== from && (mode === 'move' ? !occupied(s) : occupied(s));
    grid.append(h('button', { class: 'wpick-cell' + (s.position === from ? ' from' : ''), type: 'button', disabled: !ok,
      title: s.position === from ? 'This slot' : d ? d.room_name : s.removed_name ? `${s.removed_name} (removed)` : 'Empty',
      onclick: () => { m.close(); moveSlot(from, s.position); } },
      h('b', { text: PAD(s.position) }), h('span', { text: d ? d.room_name : s.removed_name ? 'Removed' : '' })));
  });
  const m = openModal({ title: mode === 'move' ? `Move slot ${PAD(from)} to an empty slot` : `Swap slot ${PAD(from)} with`, wide: true, body: [grid],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() })] });
}
function flash(position) {
  const t = W.tiles[position - 1];
  if (!t) return;
  t.scrollIntoView({ block: 'nearest' });
  t.classList.add('flash'); setTimeout(() => t.classList.remove('flash'), 1600);
  const b = t.querySelector('button, [tabindex]'); if (b) b.focus();
}

// ------------------------------------------------------------------ live updates from the central state ----
function onDevices() {
  if (!W.wall || !W.grid) return;
  W.wall.slot_list.forEach((s, i) => {
    const t = W.tiles[i]; if (!t) return;
    const d = deviceFor(s);
    const had = t.classList.contains('has');
    if (!!d !== had) { const n = buildTile(s); t.replaceWith(n); W.tiles[i] = n; return; }   // appeared / disappeared
    if (d && t.dataset.sig !== sig(d)) { const n = buildTile(s); t.replaceWith(n); W.tiles[i] = n; }
  });
}

// ------------------------------------------------------------------ wall mode ----
function setMode(on_) {
  W.mode = on_;
  document.body.classList.toggle('wall-mode', on_);
  if (on_) { W.edit = false; document.body.classList.remove('wall-edit'); showExit(); }
  else document.querySelectorAll('.wall-exit').forEach((n) => n.remove());
  draw();
}
let exitTimer = null;
function showExit() {
  document.querySelectorAll('.wall-exit').forEach((n) => n.remove());
  const b = h('button', { class: 'wall-exit', type: 'button', onclick: () => setMode(false) }, 'EXIT WALL MODE', h('kbd', { text: 'ESC' }));
  document.body.append(b);
  const poke = () => { b.classList.add('on'); clearTimeout(exitTimer); exitTimer = setTimeout(() => b.classList.remove('on'), 2800); };
  W.pokeExit = poke; poke();
}
function onKey(e) {
  if (e.key !== 'Escape' || !W.mode || e.defaultPrevented) return;
  if (expandedDeviceId() != null || document.querySelector('.modal-back') || document.querySelector('.wall-menu')) return;
  if (e.target && e.target.closest && e.target.closest('.tx-live')) return;
  e.preventDefault(); setMode(false);
}
const onMove = () => { if (W.mode && W.pokeExit) W.pokeExit(); };
const onVis = () => report(false);

export const screenWallPage = {
  id: 'screenwall', label: 'Screen Wall',
  async render(root) {
    W.edit = false; W.mode = false;
    document.querySelector('.view').classList.add('view-wall');
    W.grid = h('div', { class: 'wall-grid', role: 'group', 'aria-label': 'Screen wall, 5 columns by 5 rows' });
    W.root = h('div', { class: 'wall-page' }, h('div', { class: 'wall-stage' }, W.grid));
    root.append(W.root);
    shell.setPage({ title: 'Screen Wall', meta: '', actions: [] });
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousemove', onMove);
    document.addEventListener('visibilitychange', onVis);
    W.offs = [on('devices', onDevices), on('favourites', () => {})];
    try { await loadWalls(); } catch (e) { root.append(h('div', { class: 'faint', text: e.message })); }
  },
  onDevices,
  cleanup() {
    stopFrames();
    if (W.vis) api.post(`/screen-walls/${W.vis}/view`, { visible: false }).catch(() => {});
    W.vis = null;
    closeExpanded();
    if (W.remote) { W.remote.destroy(); W.remote = null; }
    W.ctrl = false; W.panel = null;
    W.mode = false; W.edit = false;
    document.body.classList.remove('wall-edit', 'wall-mode');
    document.querySelector('.view').classList.remove('view-wall');
    document.removeEventListener('keydown', onKey);
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('visibilitychange', onVis);
    W.offs.forEach((f) => f()); W.offs = [];
    document.querySelectorAll('.wall-menu, .wall-exit').forEach((n) => n.remove());
    W.root = null; W.grid = null; W.tiles = [];
  },
};
