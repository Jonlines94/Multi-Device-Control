import { h, clear, toast, openModal, confirmDialog, busy } from './ui.js';
import { api } from './api.js';
import { icon } from './icons.js';
import { shell } from './shell.js';
import { state, deviceById, on } from './state.js';
import { tileStatus, statusDot, appText, STATUS_COLOR } from './wallcommon.js';
import { openDeviceSelector } from './wallselect.js';
import { openExpanded, closeExpanded, expandedDeviceId } from './wallexpand.js';
import { createRemote } from './remote.js';
import { launchTask } from './operations.js';
import { startSignIn } from './appshared.js';

// SCREEN WALL: a multiviewer of managed devices (1-25 screens, row by row; 0.21.0 the number of screens and the
// wall's group are set in WALL SETTINGS - a group wall shows and controls only that group's devices).
// Assignments live in the database and are saved the moment they change. Tiles are drawn from the CENTRAL
// device state: no per-tile polling. The screen area never fakes a picture - no device offers a screen source
// today, so every populated tile shows SCREEN PREVIEW NOT AVAILABLE.
const PAD = (n) => String(n).padStart(2, '0');
const W = { load: null, ctrl: false, picked: new Set(), remote: null, panel: null, walls: [], wall: null, edit: false, mode: false, tiles: [], root: null, grid: null, offs: [], dragFrom: null, sel: null, vis: null, caps: {}, meta: {}, seqs: {}, timer: null, ticking: false };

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
// 0.32.0: an Apple TV sends pictures only when its screen changes, so a quiet screen at "0.2 FPS" is up to date, not
// slow. Say which it is: SCREEN STILL (nothing changing), PC BUSY (moving faster than this computer can show), or the rate.
function appleLiveTag(m) {
  const hw = m.decoder ? (m.gpu ? ' · GPU' : ' · CPU') : '';
  if (m.picture === 'still') return `APPLE TV LIVE · SCREEN STILL${hw}`;
  if (m.picture === 'busy') return `APPLE TV LIVE · ${m.fps ?? 0} FPS · PC BUSY${hw}`;
  return `APPLE TV LIVE · ${m.fps} FPS${hw}`;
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
    if (tag) tag.textContent = stale ? 'NO SIGNAL' : m.source === 'google_adb' ? (m.live ? `GOOGLE TV LIVE · ${m.fps} FPS` : `GOOGLE TV · STILL EVERY ${m.still_every_s || 10} S`)
      : m.source === 'apple_live' ? (m.live ? appleLiveTag(m) : `APPLE TV · STILL EVERY ${m.still_every_s || 15} S`)
      : `${(m.source || '').replace('network_video', 'NETWORK VIDEO').replace('appletv', 'APPLE TV').toUpperCase()} · ${m.width}×${m.height} · ${m.fps} FPS`;
  } else {
    t.classList.remove('has-frame', 'stale');
    if (msg) msg.textContent = m && m.error ? m.error : m && m.note ? m.note.toUpperCase() : m ? 'CONNECTING…' : 'WAITING FOR SOURCE';
  }
}
function setWall(wall) {
  W.wall = wall;
  const i = W.walls.findIndex((w) => w.id === wall.id);
  if (i >= 0) W.walls[i] = { ...W.walls[i], name: wall.name, assigned: wall.assigned, is_default: wall.is_default, size: wall.size, group_id: wall.group_id, group_name: wall.group_name };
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
  if (!w) return '';
  return [w.name, `${w.size || w.slots} SCREENS`, `${w.assigned} ASSIGNED`, w.group_name ? `GROUP: ${w.group_name.toUpperCase()}` : null,
    w.hidden_assigned ? `${w.hidden_assigned} HIDDEN` : null].filter(Boolean).join('  ·  ');
}
function actions() {
  // 0.27.12: walls are tabs (Crew ATV, Guest ATV, Owner ATV...) instead of a drop-down; + makes a new one
  const sel = h('div', { class: 'seg wall-tabs', role: 'tablist', 'aria-label': 'Walls' },
    ...W.walls.map((w) => {
      const on = !!(W.wall && w.id === W.wall.id);
      // 0.28.1: the selected tab has an × to delete it; right-click any tab for its options
      const tab = h('button', { type: 'button', role: 'tab', class: 'seg-btn' + (on ? ' on' : ''), 'aria-selected': String(on), 'data-wall': String(w.id),
        title: (w.group_name ? `${w.name} - group ${w.group_name}` : w.name) + '\nRight-click for options',
        onclick: () => { if (!on) loadWall(w.id); },
        oncontextmenu: async (e) => { e.preventDefault(); const at = e.currentTarget; if (!on) await loadWall(w.id); wallMenu(document.querySelector(`.wall-tabs [data-wall="${w.id}"]`) || at); } },
        h('span', { text: w.name }),
        on && W.walls.length > 1 ? h('span', { class: 'wall-tab-x', role: 'button', 'aria-label': `Delete ${w.name}`, title: `Delete ${w.name}`, text: '×',
          onclick: (e) => { e.stopPropagation(); deleteWall(); } }) : null);
      return tab;
    }),
    h('button', { type: 'button', class: 'seg-btn wall-tab-add', title: 'New wall', 'aria-label': 'New wall', text: '+', onclick: () => wallSettings(null) }));
  const menu = h('button', { class: 'btn icon', type: 'button', 'aria-label': 'Wall options', title: 'Wall options', onclick: (e) => wallMenu(e.currentTarget) }, icon('more', 15));
  const missing = missingFromWall();
  return [sel, menu,
    missing.length ? h('button', { class: 'btn', type: 'button', id: 'wall-fill-btn', title: `Put the ${W.wall.group_name} devices that are not on this wall into its empty screens`, onclick: () => fillWall(false) },
      icon('plus', 14), `Add ${missing.length} from ${W.wall.group_name}`) : null,
    W.liveOk ? h('button', { class: 'btn' + (W.load ? ' primary' : ''), type: 'button', id: 'wall-live-btn', title: 'How many Apple TV tiles play live at once, and how this computer is coping', onclick: () => toggleLoad() },
      icon('pulse', 14), W.liveLimit != null ? `Live ${W.liveLimit}` : 'Live') : null,
    h('button', { class: 'btn' + (W.ctrl ? ' primary' : ''), type: 'button', id: 'wall-remote-btn', title: 'Control several devices on this wall at once', onclick: () => setCtrl(!W.ctrl) }, icon('control', 14), W.ctrl ? 'Close remote' : 'Remote'),
    h('button', { class: 'btn' + (W.edit ? ' primary' : ''), type: 'button', id: 'wall-edit-btn', onclick: () => { W.edit = !W.edit; if (W.edit) setCtrl(false, true); draw(); } }, icon('edit', 14), W.edit ? 'Done' : 'Edit wall'),
    h('button', { class: 'btn', type: 'button', id: 'wall-mode-btn', onclick: () => setMode(true) }, icon('expand', 14), 'Wall mode')];
}
// ------------------------------------------------------------------ live tiles + load readout (0.23.0) ----
// Change how many Apple TV tiles play live (applies at once, up to 40) and watch what it costs: every live tile's
// measured frame rate against the target, and this computer's CPU / memory. For finding the breaking point.
async function checkLive() {
  try {
    const b = await api.get('/atv-bridge/status');
    W.liveOk = !!b.available; W.liveLimit = b.wall ? b.wall.max_live_tiles : null;
  } catch (e) { W.liveOk = false; }
  if (W.wall) shell.setPage({ title: 'Screen Wall', meta: meta(), actions: actions() });
}
function toggleLoad() {
  if (W.load) { clearTimeout(W.load.timer); W.load.el.remove(); W.load = null; }
  else {
    const el = h('div', { class: 'wall-load', role: 'dialog', 'aria-label': 'Live tiles and load' });
    W.root.append(el);
    W.load = { el, timer: null, data: null };
    pollLoad();
  }
  shell.setPage({ title: 'Screen Wall', meta: meta(), actions: actions() });
}
async function setLive(changes) {
  try {
    const r = await api.post('/atv-bridge/wall', changes);
    W.liveLimit = r.wall.max_live_tiles;
    shell.setPage({ title: 'Screen Wall', meta: meta(), actions: actions() });
    if (W.load) { clearTimeout(W.load.timer); pollLoad(); }
  } catch (e) { toast(e.message, 'error'); }
}
async function pollLoad() {
  if (!W.load) return;
  try { W.load.data = await api.get('/atv-bridge/load'); } catch (e) { W.load.data = { error: e.message }; }
  if (!W.load) return;
  drawLoad();
  W.load.timer = setTimeout(pollLoad, 2000);
}
const VERDICT = { OK: 'ok', IDLE: '', STRUGGLING: 'warn', 'AT LIMIT': 'warn', OVERLOADED: 'bad' };
function drawLoad() {
  const L = W.load, d = L.data || {};
  clear(L.el);
  if (d.error) { L.el.append(h('div', { class: 'wall-err', text: d.error })); return; }
  const w = d.wall || {};
  const limit = w.max_live_tiles ?? 0, max = d.max_allowed || 40;
  const appleOnWall = (W.wall ? W.wall.slot_list : []).filter((s) => s.device_id != null && (deviceById(s.device_id) || {}).provider !== 'ANDROID_TV').length;
  const num = h('input', { type: 'number', min: 0, max, value: String(limit), class: 'wl-num', 'aria-label': 'Most tiles live at once' });
  num.addEventListener('change', () => setLive({ max_live_tiles: Math.max(0, Math.min(max, Number(num.value) || 0)) }));
  num.addEventListener('keydown', (e) => e.stopPropagation());
  const step = (n) => h('button', { class: 'btn small', type: 'button', text: n > 0 ? `+${n}` : String(n), onclick: () => setLive({ max_live_tiles: Math.max(0, Math.min(max, limit + n)) }) });
  const fps = h('select', { 'aria-label': 'Tile frames per second', onchange: (e) => setLive({ tile_fps: Number(e.target.value) }) },
    ...[1, 2, 4, 6, 8, 10, 12, 15].map((v) => h('option', { value: String(v), text: `${v} fps`, selected: Number(w.tile_fps) === v })));
  const c = d.computer || {}, hp = c.helpers || {};
  const pct = (v) => (v == null ? '–' : `${Math.round(v)}%`);
  const verdict = d.verdict || 'IDLE';
  const tiles = (d.tiles || []).filter((t) => t.tile);
  const rank = (t) => (t.picture === 'busy' ? 0 : t.picture === 'still' ? 2 : 1);
  tiles.sort((a, b) => rank(a) - rank(b) || (a.fps ?? 99) - (b.fps ?? 99));
  L.el.append(
    h('div', { class: 'wl-head' }, h('b', { text: 'Live tiles' }), h('button', { class: 'btn icon quiet', type: 'button', 'aria-label': 'Close', onclick: () => toggleLoad() }, icon('close', 13))),
    h('div', { class: 'wl-row' }, h('span', { text: 'Most live at once' }), h('div', { class: 'wl-ctl' }, step(-1), num, step(1),
      h('button', { class: 'btn small', type: 'button', text: `All (${appleOnWall})`, title: 'Every Apple TV on this wall', onclick: () => setLive({ max_live_tiles: Math.min(max, appleOnWall) }) }))),
    h('div', { class: 'wl-row' }, h('span', { text: 'Frames per second per tile' }), fps),
    h('div', { class: `wl-verdict ${VERDICT[verdict] || ''}`, text: verdict === 'IDLE' ? 'No live tiles yet' : verdict }),
    h('div', { class: 'wl-stats' },
      stat('Live now', `${d.live_now ?? 0} / ${limit}${d.still_now ? ` · ${d.still_now} still` : ''}`), stat('Target', `${d.target_fps ?? '–'} fps`),
      stat('Average', d.average_fps != null ? `${d.average_fps} fps` : '–'), stat('Slowest', d.slowest_fps != null ? `${d.slowest_fps} fps` : '–'),
      stat('This PC CPU', `${pct(c.cpu_percent)}${c.cpus ? ` · ${c.cpus} cores` : ''}`), stat('Memory', pct(c.memory_percent)),
      stat('Helpers', `${hp.count ?? 0} · ${pct(hp.cpu_percent)} CPU · ${hp.memory_mb != null ? `${hp.memory_mb} MB` : '–'}`)),
    tiles.length ? h('div', { class: 'wl-tiles' }, ...tiles.slice(0, 40).map((t) => h('div', { class: 'wl-tile' + (t.picture === 'busy' ? ' slow' : '') + (t.picture === 'still' ? ' still' : ''),
      title: `Apple TV sends ${t.tv_fps ?? '?'} fps${t.tv_size ? ` at ${t.tv_size}` : ''}; shown ${t.fps ?? '?'} fps${t.backlog_s ? `; ${t.backlog_s} s behind` : ''}${t.resets ? `; caught up ${t.resets}×` : ''}` },
      h('span', { class: 'wl-name', text: t.name }),
      h('span', { class: 'mono wl-fps', text: t.picture === 'still' ? 'still' : t.fps != null ? `${t.fps}${t.tv_fps != null ? ` / ${t.tv_fps}` : ''} fps` : 'starting' }),
      h('span', { class: 'mono faint', text: t.tv_size ? t.tv_size.replace('x', '×') : (t.decode_ms != null ? `${t.decode_ms} ms` : '') }),
      h('span', { class: 'faint', text: t.picture === 'busy' ? 'PC busy' : t.gpu ? 'GPU' : t.decoder ? 'CPU' : '' })))) : null,
    h('div', { class: 'wl-hint faint', text: 'Shown / sent: pictures shown per second against what the Apple TV is sending. An Apple TV only sends when its screen changes, so a home screen reads "still" - that is up to date, not slow. Test with something moving on screen. PC busy means this computer cannot keep up with that tile; it catches up by itself instead of falling behind. Tiles over the limit show stills; the expanded view is always live.' }));
}
const stat = (k, v) => h('div', { class: 'wl-stat' }, h('span', { class: 'faint', text: k }), h('b', { text: v }));

function wallMenu(anchor) {
  document.querySelectorAll('.wall-menu').forEach((n) => n.remove());
  const w = W.wall;
  const close = () => { menu.remove(); document.removeEventListener('mousedown', away, true); };
  const away = (e) => { if (!menu.contains(e.target)) close(); };
  const item = (label, fn, danger) => h('button', { class: 'wm-item' + (danger ? ' danger' : ''), type: 'button', text: label, onclick: () => { close(); fn(); } });
  const menu = h('div', { class: 'wall-menu', role: 'menu' },
    item('New wall…', () => wallSettings(null)),
    item('Screens and group…', () => wallSettings(w)),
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
    footer: [!creating && W.walls.length > 1 ? h('button', { class: 'btn danger wset-del', type: 'button', id: 'wall-settings-delete', text: 'Delete wall…', onclick: () => { m.close(); deleteWall(); } }) : null,
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), h('button', { class: 'btn primary', type: 'button', text: confirmLabel, onclick: go })] });
  setTimeout(() => { input.focus(); input.select(); }, 30);
}
// ------------------------------------------------------------------ wall settings (0.21.0) ----
// How many screens the wall shows (1-25, laid out automatically) and which group it is for.
function layoutOf(n) {
  let best = null;
  for (let c = 1; c <= 5; c += 1) {
    const r = Math.ceil(n / c); if (r > 5) continue;
    const score = [Math.max(c, r), c * r - n, -c];
    if (!best || score[0] < best[0][0] || (score[0] === best[0][0] && (score[1] < best[0][1] || (score[1] === best[0][1] && score[2] < best[0][2])))) best = [score, c, r];
  }
  return { cols: best[1], rows: best[2] };
}
function wallSettings(w) {
  const creating = !w;
  const name = h('input', { type: 'text', maxLength: 40, value: w ? w.name : '', 'aria-label': 'Wall name', autocomplete: 'off', spellcheck: false });
  // 0.27.12: Automatic (default for a new wall) shows its devices plus one empty space and grows as devices are added;
  // Fixed shows exactly the number chosen, for a clean finish
  const autoOn = creating || !!(w && w.auto);
  const mode = h('div', { class: 'seg wset-mode', role: 'radiogroup', 'aria-label': 'Wall size' });
  const modeBtn = (val, text) => h('button', { type: 'button', role: 'radio', 'data-mode': val, text, class: 'seg-btn' });
  const autoBtn = modeBtn('auto', 'Automatic'), fixedBtn = modeBtn('fixed', 'Fixed number');
  mode.append(autoBtn, fixedBtn);
  let sizeMode = autoOn ? 'auto' : 'fixed';
  const size = h('input', { type: 'range', min: 1, max: 25, step: 1, value: String(w && !w.auto ? (w.size || 25) : (w ? Math.max(1, w.size) : 4)), 'aria-label': 'Number of screens', id: 'wall-size' });
  const num = h('input', { type: 'number', min: 1, max: 25, value: size.value, 'aria-label': 'Number of screens (type)', class: 'wset-num' });
  const shape = h('div', { class: 'wset-shape', 'aria-hidden': 'true' });
  const shapeText = h('div', { class: 'faint wset-shape-text' });
  const group = h('select', { 'aria-label': 'Group', id: 'wall-group' }, h('option', { value: '', text: 'No group - any device' }),
    ...state.groups.map((g) => h('option', { value: String(g.id), text: `${g.name} (${g.member_count != null ? g.member_count : (g.device_ids || []).length})`, selected: w && w.group_id === g.id })));
  const fill = h('input', { type: 'checkbox', id: 'wall-fill', checked: creating });
  const fillRow = h('label', { class: 'wset-check' }, fill, h('span', { text: 'Put this group\'s devices on the wall now (empty screens first)' }));
  const replace = h('input', { type: 'checkbox', id: 'wall-replace' });
  const replaceRow = h('label', { class: 'wset-check' }, replace, h('span', { text: 'Start from an empty wall (take everything else off)' }));
  const err = h('div', { class: 'wall-err' });
  const note = h('div', { class: 'faint wset-note' });
  const sizeRow = h('div', { class: 'wset-size' }, size, num);
  const paint = () => {
    autoBtn.setAttribute('aria-checked', String(sizeMode === 'auto')); fixedBtn.setAttribute('aria-checked', String(sizeMode === 'fixed'));
    autoBtn.classList.toggle('on', sizeMode === 'auto'); fixedBtn.classList.toggle('on', sizeMode === 'fixed');
    sizeRow.hidden = sizeMode === 'auto';
    const n = sizeMode === 'auto' ? Math.max(1, (w ? w.assigned : 0) + 1) : Math.max(1, Math.min(25, Number(size.value) || 25));
    const { cols, rows } = layoutOf(n);
    clear(shape); shape.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
    for (let i = 0; i < cols * rows; i += 1) shape.append(h('span', { class: i < n ? 'on' : '' }));
    shapeText.textContent = sizeMode === 'auto'
      ? `Starts with one screen and adds a space each time you put a device on it (now ${n})`
      : `${n} screen${n === 1 ? '' : 's'}  ·  ${cols} across × ${rows} down`;
    const g = state.groups.find((x) => String(x.id) === group.value);
    fillRow.hidden = !g; replaceRow.hidden = !g || !fill.checked || creating;
    const shownNow = w ? w.assigned + (w.hidden_assigned || 0) : 0;
    note.textContent = sizeMode === 'fixed' && w && n < (w.size || 25) && shownNow ? 'Devices past the new number are kept, hidden. Make the wall bigger again to bring them back.'
      : g ? `Only ${g.name} devices can go on this wall, and only they are shown and controlled.` : '';
  };
  autoBtn.addEventListener('click', () => { sizeMode = 'auto'; paint(); });
  fixedBtn.addEventListener('click', () => { sizeMode = 'fixed'; paint(); });
  size.addEventListener('input', () => { num.value = size.value; paint(); });
  num.addEventListener('input', () => { const v = Math.max(1, Math.min(25, Number(num.value) || 1)); size.value = String(v); paint(); });
  group.addEventListener('change', () => { if (!creating) fill.checked = !!group.value && group.value !== String(w.group_id || ''); paint(); });
  fill.addEventListener('change', paint);
  const go = async () => {
    err.textContent = '';
    const n = sizeMode === 'auto' ? 'auto' : Math.max(1, Math.min(25, Number(size.value) || 25));
    const gid = group.value ? Number(group.value) : null;
    try {
      let wall;
      if (creating) {
        wall = (await api.post('/screen-walls', { name: name.value, size: n, group_id: gid, fill: !!gid && fill.checked })).wall;
        m.close(); await loadWalls(wall.id); return;
      }
      const body = { size: n };
      if (name.value.trim() !== w.name) body.name = name.value;
      if (gid) body.group_id = gid; else body.clear_group = true;
      wall = (await api.patch(`/screen-walls/${w.id}`, body)).wall;
      if (gid && fill.checked) wall = (await api.post(`/screen-walls/${w.id}/fill`, { replace: replace.checked })).wall;
      m.close();
      W.picked.clear();
      await loadWalls(wall.id);
      toast('Wall saved', 'ok');
    } catch (e) { err.textContent = e.message; }
  };
  const m = openModal({ title: creating ? 'New wall' : 'Screens and group', body: [
    h('div', { class: 'field' }, h('label', { text: 'Wall name' }), name),
    h('div', { class: 'field' }, h('label', { text: 'Number of screens' }), mode, sizeRow),
    h('div', { class: 'wset-preview' }, shape, shapeText),
    h('div', { class: 'field' }, h('label', { for: 'wall-group', text: 'Group' }), group,
      h('div', { class: 'faint wset-help' }, 'Groups are yours to name (for example Crew ATV, Guest ATV, Owner ATV). Make and fill them under ', h('a', { href: '#/groups', text: 'Groups', onclick: () => m.close() }), '.')),
    fillRow, replaceRow, note, err],
    footer: [!creating && W.walls.length > 1 ? h('button', { class: 'btn danger wset-del', type: 'button', id: 'wall-settings-delete', text: 'Delete wall…', onclick: () => { m.close(); deleteWall(); } }) : null,
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), h('button', { class: 'btn primary', type: 'button', id: 'wall-settings-save', text: creating ? 'Create wall' : 'Save', onclick: go })] });
  paint();
  setTimeout(() => { name.focus(); if (creating) name.select(); }, 30);
}
const inGroup = (id) => { if (!W.wall || !W.wall.group_id) return true; const d = deviceById(id); return !!d && (d.group_ids || []).includes(W.wall.group_id); };
function missingFromWall() {
  const w = W.wall;
  if (!w || !w.group_id || W.mode) return [];
  const shown = new Set(w.slot_list.map((s) => s.device_id).filter((x) => x != null));
  if (!w.slot_list.some((s) => s.device_id == null && !s.removed_name)) return [];      // no empty screen to put them in
  return state.devices.filter((d) => (d.lifecycle || 'ACTIVE') === 'ACTIVE' && (d.group_ids || []).includes(w.group_id) && !shown.has(d.id)).map((d) => d.id);
}
async function fillWall(replace) {
  try {
    const r = await api.post(`/screen-walls/${W.wall.id}/fill`, { replace });
    setWall(r.wall);
    toast(r.did_not_fit ? `${r.placed} added - ${r.did_not_fit} did not fit. Give the wall more screens in Screens and group.` : `${r.placed} added`, r.did_not_fit ? 'warn' : 'ok', 5000);
  } catch (e) { toast(e.message, 'error'); }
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
  if (!state.devices.length && !W.wall.assigned) {     // 0.29.0: nothing to show yet - say what to do instead of empty boxes
    W.grid.style.gridTemplateColumns = '1fr'; W.grid.style.gridTemplateRows = 'auto'; W.grid.style.gridAutoRows = 'auto';
    W.grid.append(h('div', { class: 'wall-empty' }, h('h3', { text: 'Your Screen Wall fills with your TVs' }),
      h('p', { text: 'Add your TVs first. Then click a screen here to put a TV on it; the wall grows as you add them.' }),
      h('a', { class: 'btn primary', href: '#/setup', text: 'Find TVs' })));
    return;
  }
  W.grid.style.gridTemplateColumns = ''; W.grid.style.gridTemplateRows = ''; W.grid.style.gridAutoRows = '';
  fitGrid();
  W.wall.slot_list.forEach((s) => { const t = buildTile(s); W.tiles.push(t); W.grid.append(t); });
  drawPanel();
  if (!W.fitObs && W.grid.parentElement) { W.fitObs = new ResizeObserver(() => fitGrid()); W.fitObs.observe(W.grid.parentElement); }
}

// 0.27.9: the wall's shape is chosen for the space it has - the number of columns that gives the BIGGEST 16:9 tiles
// for this window (10 screens on a wide monitor: 5 x 2, not 4 x 3 with half a row empty). Reflows on resize and in
// Wall mode. The stored shape is only the fallback when the space is not known yet.
function bestShape(n, w, h, gap, strip) {
  let best = null;
  for (let cols = 1; cols <= n; cols += 1) {
    const rows = Math.ceil(n / cols);
    if ((cols - 1) * rows >= n) continue;                          // a column fewer would hold them all
    const tw = Math.min((w - (cols - 1) * gap) / cols, ((h - (rows - 1) * gap) / rows - strip) * 16 / 9);
    const empty = cols * rows - n;
    if (!best || tw > best.tw + 0.5 || (Math.abs(tw - best.tw) <= 0.5 && empty < best.empty)) best = { cols, rows, tw, empty };
  }
  return best;
}
function fitGrid() {
  if (!W.wall || !W.grid) return;
  const n = Math.max(1, W.wall.slot_list.length);
  const box = W.grid.parentElement;
  const cs = getComputedStyle(W.grid);
  const gap = parseFloat(cs.getPropertyValue('--gap')) || 6, strip = parseFloat(cs.getPropertyValue('--strip')) || 36;
  const shape = box && box.clientWidth > 50 && box.clientHeight > 50 ? bestShape(n, box.clientWidth, box.clientHeight, gap, strip) : null;
  const cols = shape ? shape.cols : (W.wall.columns || 5), rows = shape ? shape.rows : (W.wall.rows || 5);
  if (W.grid.style.getPropertyValue('--cols') === String(cols) && W.grid.style.getPropertyValue('--rows') === String(rows)) return;
  W.grid.style.setProperty('--cols', String(cols)); W.grid.style.setProperty('--rows', String(rows));
  W.grid.setAttribute('aria-label', `Screen wall, ${cols} columns by ${rows} rows`);
}

function deviceFor(s) { return s.device_id != null ? deviceById(s.device_id) : null; }

function buildTile(s) {
  const p = s.position;
  const d = deviceFor(s);
  const removed = s.device_id == null && !!s.removed_name;
  const dead = s.device_id != null && !d;                      // retired / replaced: no longer an active device
  const t = h('div', { class: 'wtile', dataset: { pos: String(p) }, role: 'group', 'aria-label': `Slot ${p}` });
  if (W.edit) t.append(h('div', { class: 'wnum', text: PAD(p) }));
  if (d && !inGroup(d.id)) outOfGroupTile(t, s, d);
  else if (d) populated(t, s, d);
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
  const label = slotLabel(s);
  const name = label || d.room_name;            // a custom tile name (e.g. the channel) wins over the device name
  t.dataset.sig = sig(d, s);
  t.append(
    h('div', { class: 'wscreen' }, h('img', { class: 'wframe', alt: `Screen of ${name}`, draggable: false }), h('div', { class: 'wsrc' }), h('div', { class: 'wnp' },
      h('div', { class: 'wnp-name', text: name, title: label ? `${label} — ${d.room_name}` : d.room_name }),
      label ? h('div', { class: 'wnp-sub', text: d.room_name }) : h('div', { class: 'wnp-plat', text: d.platform }),
      statusDot(st),
      app ? h('div', { class: 'wnp-app', text: app }) : null,
      h('div', { class: 'wnp-msg', text: hasPicture(d.id) ? 'WAITING FOR SOURCE' : 'SCREEN PREVIEW NOT AVAILABLE' }),
      // 0.26.0 / 0.27.0: say how to get a picture - pair it for screen view (Apple TV, and Google TV in developer mode)
      !hasPicture(d.id) && !W.mode && !W.edit ? h('a', { class: 'wnp-setup', href: '#/screenlab',
        onclick: (e) => e.stopPropagation(), text: 'Pair for screen view' }) : null)),
    h('div', { class: 'wstrip' },
      h('div', { class: 'ws1' }, h('span', { class: `dot ${STATUS_COLOR[st]}` }), h('span', { class: 'ws-name', text: name, title: label ? `${label} — ${d.room_name}` : d.room_name }), h('span', { class: 'ws-plat', text: d.platform })),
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
const slotLabel = (s) => (s && s.display_options && s.display_options.label) || '';
const sig = (d, s) => [d.room_name, d.platform, d.location_path, tileStatus(d), appText(d), W.ctrl, W.picked.has(d.id), inGroup(d.id), slotLabel(s)].join('|');
// A group wall never shows or controls a device that is not in its group (it was taken out of the group, say).
function outOfGroupTile(t, s, d) {
  t.classList.add('removed', 'not-in-group');
  t.dataset.sig = sig(d, s);
  t.append(h('div', { class: 'wscreen' }, h('div', { class: 'wnp' },
    h('div', { class: 'wnp-name', text: d.room_name }),
    h('div', { class: 'wnp-msg bad', text: `NOT IN ${String(W.wall.group_name || 'THIS GROUP').toUpperCase()}` }),
    W.mode ? null : h('button', { class: 'btn small', type: 'button', text: 'CLEAR SLOT', onclick: () => clearSlot(s.position) }))));
  if (W.edit) editBar(t, s, true);
}

// ------------------------------------------------------------------ wall remote (0.20.0) ----
// One remote for many devices: the buttons and the keyboard go to every chosen tile at the same time.
const wallDeviceIds = () => (W.wall ? W.wall.slot_list.map((s) => s.device_id).filter((id) => id != null && deviceById(id) && inGroup(id)) : []);
const pickedIds = () => { const ids = wallDeviceIds(); return [...W.picked].filter((id) => ids.includes(id)); };
function setCtrl(on_, quiet) {
  if (on_ === W.ctrl) return;
  W.ctrl = on_;
  if (on_) {
    W.edit = false;
    if (!W.picked.size) wallDeviceIds().forEach((id) => W.picked.add(id));     // start with the whole wall
    W.remote = createRemote({ getTargets: pickedIds, fanOut: true });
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
    if (t.dataset.sig !== sig(d, s)) { const n = buildTile(s); t.replaceWith(n); W.tiles[i] = n; }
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
  const body = h('div', { class: 'wr-body' }, head, quick, W.remote.el, appsSection(), hint);
  if (W.panel) W.panel.replaceWith(body); else W.root.append(body);
  W.panel = body; W.panel.classList.add('wall-remote');
  W.root.classList.add('with-remote');
}

// APPS (0.21.0): one press opens the same application on every chosen device. Each device gets its own id:
// the Apple TV bundle ID, or the Google TV package mapped to it under Applications.
function appsSection() {
  const out = h('div', { class: 'wr-result', role: 'status', 'aria-live': 'polite' });
  const favs = state.favourites || [];
  const run = async (app, btn) => {
    const ids = pickedIds();
    if (!ids.length) { toast('Choose at least one device on the wall', 'warn'); return; }
    btn.disabled = true; out.textContent = `Opening ${app.name} on ${ids.length} device${ids.length === 1 ? '' : 's'}…`;
    try {
      const res = await Promise.all(ids.map((id) => launchTask(app)(id)));
      const ok = res.filter((r) => r.status === 'success').length;
      const unsup = res.filter((r) => r.status === 'unsupported').length;
      out.textContent = `${app.name} → ${ok} of ${ids.length} devices` + (unsup ? ` · ${unsup} have no id for this app on their platform (set it under Applications)` : '')
        + (ok + unsup < ids.length ? ` · ${ids.length - ok - unsup} did not respond` : '');
    } finally { btn.disabled = false; }
  };
  const grid = h('div', { class: 'wr-apps' }, ...favs.map((f) => {
    const b = h('button', { class: 'btn small wr-app', type: 'button', title: `Open ${f.name} on every chosen device\nApple TV: ${f.bundle_id || '-'}\nGoogle TV: ${f.android_id || 'not set'}` }, f.name);
    b.onclick = () => run(f, b);
    return b;
  }));
  const other = h('input', { type: 'text', class: 'mono', placeholder: 'Bundle ID, e.g. com.apple.TVWatchList', 'aria-label': 'Application bundle ID', spellcheck: false, autocomplete: 'off' });
  const go = h('button', { class: 'btn small', type: 'button', text: 'Open' });
  go.onclick = () => { const id = other.value.trim(); if (!id) { other.focus(); return; } run({ name: id, bundle_id: id, android_id: id }, go); };
  other.addEventListener('keydown', (e) => { e.stopPropagation(); if (e.key === 'Enter') go.click(); });
  const signin = h('button', { class: 'btn small', type: 'button', id: 'wall-signin-btn', title: 'Sign the chosen devices in to a streaming application with the accounts assigned under Accounts' }, icon('accounts', 13), 'Sign in…');
  signin.onclick = () => signInDialog();
  return h('div', { class: 'wr-sec' },
    h('div', { class: 'wr-sec-head' }, h('span', { text: 'Apps' }), h('a', { href: '#/applications', class: 'faint', text: 'Manage' })),
    favs.length ? grid : h('div', { class: 'faint', text: 'No favourite applications yet. Add them under Applications.' }),
    h('div', { class: 'wr-other' }, other, go),
    h('div', { class: 'wr-sec-head' }, h('span', { text: 'Accounts' })), signin, out);
}
// SIGN IN: the same gated sign-in as the Accounts page (accounts and credentials stay in the vault; the wall only
// chooses the devices). Only applications that have a sign-in method are offered.
async function signInDialog() {
  const ids = pickedIds();
  if (!ids.length) { toast('Choose at least one device on the wall', 'warn'); return; }
  let apps = [];
  try { apps = ((await api.get('/apps/catalogue')).applications || []).filter((a) => a.provisioner && a.provisioner !== 'NONE'); } catch (e) { toast(e.message, 'error'); return; }
  if (!apps.length) { toast('No application has a sign-in method yet', 'warn'); return; }
  let pick = apps[0].id;
  const list = h('div', { class: 'see-list', role: 'radiogroup', 'aria-label': 'Application' }, ...apps.map((a, i) => h('label', { class: 'see-opt' },
    h('input', { type: 'radio', name: 'wsi', checked: i === 0, onchange: () => { pick = a.id; } }), h('span', null, h('b', { text: a.name }), a.notes ? h('span', { class: 'faint', text: a.notes }) : null))));
  const m = openModal({ title: `Sign in on ${ids.length} device${ids.length === 1 ? '' : 's'}`, body: [
    h('p', { class: 'faint', style: { marginTop: 0 }, text: 'Each device signs in with the account assigned to it under Accounts. Devices with no account, not paired, or on a platform the application does not support are skipped and listed.' }), list],
    footer: [!creating && W.walls.length > 1 ? h('button', { class: 'btn danger wset-del', type: 'button', id: 'wall-settings-delete', text: 'Delete wall…', onclick: () => { m.close(); deleteWall(); } }) : null,
      h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Start sign-in', onclick: () => { m.close(); startSignIn(pick, ids); } })] });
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
    hasDevice ? h('button', { class: 'btn small', type: 'button', text: slotLabel(s) ? 'RENAME…' : 'NAME TILE…', onclick: () => renameTile(s) }) : null,
    h('button', { class: 'btn small', type: 'button', text: 'CHANGE DEVICE', onclick: () => selectFor(s.position) }),
    h('button', { class: 'btn small danger', type: 'button', text: 'CLEAR SLOT', onclick: () => clearSlot(s.position) }),
    h('button', { class: 'btn small quiet', type: 'button', text: 'MOVE TO SLOT…', onclick: () => pickSlot(s.position, 'move') }),
    h('button', { class: 'btn small quiet', type: 'button', text: 'SWAP WITH…', onclick: () => pickSlot(s.position, 'swap') })));
}

// Rename a tile on the wall (e.g. the channel showing) without renaming the device everywhere.
function renameTile(s) {
  const d = deviceFor(s);
  const devName = d ? d.room_name : (s.removed_name || 'this device');
  const current = slotLabel(s);
  const input = h('input', { type: 'text', maxLength: 40, value: current, placeholder: devName,
    'aria-label': 'Tile name', autocomplete: 'off', spellcheck: false });
  const err = h('div', { class: 'wall-err' });
  const save = async (value) => {
    err.textContent = '';
    try { const r = await api.patch(`/screen-walls/${W.wall.id}/slots/${s.position}`, { label: value }); m.close(); setWall(r.wall); }
    catch (e) { err.textContent = e.message; }
  };
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') save(input.value); });
  const foot = [
    current ? h('button', { class: 'btn quiet', type: 'button', text: 'Use device name', onclick: () => save('') }) : null,
    h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
    h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: () => save(input.value) }),
  ];
  const m = openModal({ title: 'Name this tile',
    body: [h('p', { class: 'muted', style: 'margin:0 0 10px', text: `A custom name for this tile on the wall — handy when you’ve set a channel. The device itself stays “${devName}”.` }),
      h('div', { class: 'field' }, h('label', { text: 'Tile name' }), input), err],
    footer: foot });
  setTimeout(() => { input.focus(); input.select(); }, 30);
}
function dnd(t, s) {
  t.draggable = true;
  t.addEventListener('dragstart', (e) => { W.dragFrom = s.position; t.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; try { e.dataTransfer.setData('text/plain', String(s.position)); } catch (x) { /* ignore */ } });
  t.addEventListener('dragend', () => { W.dragFrom = null; t.classList.remove('dragging'); });
}

// ------------------------------------------------------------------ slot actions (all save immediately) ----
function selectFor(position) {
  openDeviceSelector({ wall: W.wall, position, lockGroup: W.wall.group_id || null, onDone: (wall) => setWall(wall), onJump: (p) => flash(p) });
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
    if (d && t.dataset.sig !== sig(d, s)) { const n = buildTile(s); t.replaceWith(n); W.tiles[i] = n; }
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
    if (W.fitObs) { W.fitObs.disconnect(); W.fitObs = null; }   // a new page: watch the new stage, not the old one
    W.grid = h('div', { class: 'wall-grid', role: 'group', 'aria-label': 'Screen wall, 5 columns by 5 rows' });
    W.root = h('div', { class: 'wall-page' }, h('div', { class: 'wall-stage' }, W.grid));
    root.append(W.root);
    shell.setPage({ title: 'Screen Wall', meta: '', actions: [] });
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousemove', onMove);
    document.addEventListener('visibilitychange', onVis);
    W.offs = [on('devices', onDevices), on('favourites', () => drawPanel()), on('groups', () => { if (W.wall) draw(); })];
    try { await loadWalls(); } catch (e) { root.append(h('div', { class: 'faint', text: e.message })); }
    checkLive();
  },
  onDevices,
  cleanup() {
    stopFrames();
    if (W.vis) api.post(`/screen-walls/${W.vis}/view`, { visible: false }).catch(() => {});
    W.vis = null;
    closeExpanded();
    if (W.remote) { W.remote.destroy(); W.remote = null; }
    if (W.load) { clearTimeout(W.load.timer); W.load = null; }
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
