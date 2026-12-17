import { api } from './api.js';

// Shared client state. Credentials are never part of it (the API never sends them).
export const state = {
  devices: [],
  status: null,
  settings: null,
  favourites: [],
  groups: [],              // [{id, name, description, member_count, device_ids}]
  selection: new Set(),
  ticked: new Set(),       // group ids ticked in SELECT BY GROUP
  serverOk: true,
  dbAttention: null,       // set when the server reports DATABASE REQUIRES ATTENTION (recovery mode)
  locations: null,         // {sites, types, unassigned} (0.10.0)
  tags: [],
  views: [],
  branding: { product_name: 'Streaming Device Fleet Controller', site_name: '', system_name: 'STREAMING DEVICE MANAGEMENT', has_logo: false, logo_version: null, locations: [] },
};

const listeners = {};
export function on(evt, fn) { (listeners[evt] ||= []).push(fn); return () => { listeners[evt] = listeners[evt].filter((f) => f !== fn); }; }
export function emit(evt) { for (const fn of [...(listeners[evt] || [])]) { try { fn(); } catch (e) { console.error(e); } } }

try {
  const saved = JSON.parse(sessionStorage.getItem('atvfc.selection') || '[]');
  if (Array.isArray(saved)) saved.forEach((i) => state.selection.add(i));
  const t = JSON.parse(sessionStorage.getItem('atvfc.ticked') || '[]');
  if (Array.isArray(t)) t.forEach((i) => state.ticked.add(i));
} catch (e) { /* storage unavailable: selection just won't persist */ }

function persistSelection() {
  try {
    sessionStorage.setItem('atvfc.selection', JSON.stringify([...state.selection]));
    sessionStorage.setItem('atvfc.ticked', JSON.stringify([...state.ticked]));
  } catch (e) { /* ignore */ }
}

export const deviceById = (id) => state.devices.find((d) => d.id === id);
export const selectedDevices = () => state.devices.filter((d) => state.selection.has(d.id));
// Capability model: what a device can do is decided by its platform (the server sends it on every device).
export const hasCap = (d, cap) => !!(d && d.capabilities && d.capabilities[cap] && d.capabilities[cap].supported);
export const keysOf = (d) => (d && d.keys) || [];
export const roomName = (id) => (deviceById(id) || {}).room_name;

export function setSelection(ids, tickedGroups = []) { state.selection = new Set(ids); state.ticked = new Set(tickedGroups); persistSelection(); emit('selection'); }
export function toggleSelection(id, on) {
  if (on === undefined) on = !state.selection.has(id);
  if (on) state.selection.add(id); else state.selection.delete(id);
  persistSelection(); emit('selection');
}

// ---- selecting by group: several groups give the UNION of their Apple TVs, each once ---- //
// `state.ticked` is the set of group ids the person ticked. Selection = union of their members
// plus any Apple TVs picked individually. Unticking a group removes only what no other ticked
// group (and no individual pick) still accounts for.
export const groupById = (id) => state.groups.find((g) => g.id === id);
export const membersOf = (gid) => state.devices.filter((d) => (d.group_ids || []).includes(gid)).map((d) => d.id);
export const groupSelected = (gid) => state.ticked.has(gid);
function unionOf(ticks) {
  const ids = new Set();
  ticks.forEach((g) => membersOf(g).forEach((i) => ids.add(i)));
  return ids;
}
export function toggleGroup(gid, on) {
  if (on === undefined) on = !state.ticked.has(gid);
  const manual = new Set([...state.selection].filter((i) => !unionOf(state.ticked).has(i)));
  if (on) state.ticked.add(gid); else state.ticked.delete(gid);
  const next = unionOf(state.ticked);
  manual.forEach((i) => next.add(i));
  state.selection = next;
  persistSelection(); emit('selection');
}
export function selectAllDevices() { state.ticked = new Set(); setSelection(state.devices.map((d) => d.id)); }
export function selectionLabel() {
  const ticked = state.groups.filter((g) => state.ticked.has(g.id)).map((g) => g.name);
  const n = state.selection.size;
  const what = `${n} device${n === 1 ? '' : 's'}`;
  if (!ticked.length && n && n === state.devices.length) return `All devices · ${what}`;
  return ticked.length ? `${ticked.join(' + ')} · ${what}` : what;
}

export async function loadGroups() {
  state.groups = (await api.get('/groups')).groups;
  emit('groups');
}

export async function loadDevices() {
  const [data, grp] = await Promise.all([api.get('/devices'), api.get('/groups').catch(() => null)]);
  state.devices = data.devices;
  if (grp) {
    state.groups = grp.groups;
    const live = new Set(state.groups.map((g) => g.id));
    state.ticked = new Set([...state.ticked].filter((i) => live.has(i)));
  }
  const ids = new Set(state.devices.map((d) => d.id));
  const pruned = [...state.selection].filter((i) => ids.has(i));
  if (pruned.length !== state.selection.size) { state.selection = new Set(pruned); persistSelection(); }
  emit('devices');
  if (grp) emit('groups');
}
export function replaceDevices(devices) { state.devices = devices; emit('devices'); }
export async function refreshGroups() { try { await loadGroups(); } catch (e) { /* keep what we have */ } }

export async function loadStatus() {
  try {
    state.status = await api.get('/status');
    state.serverOk = true;
    state.dbAttention = null;
  } catch (e) {
    if (e.code === 'DB_ATTENTION') { state.serverOk = true; state.dbAttention = (e.data && e.data.recovery) || {}; }
    else state.serverOk = false;
  }
  emit('status');
}

// ---- 0.10.0 fleet management data ---- //
export async function loadLocations() { state.locations = await api.get('/locations'); emit('locations'); return state.locations; }
export async function loadTags() { state.tags = (await api.get('/tags')).tags; emit('tags'); return state.tags; }
export async function loadViews() { state.views = (await api.get('/views')).views; emit('views'); return state.views; }
export function flatLocations() {
  const out = [];
  const walk = (nodes, depth) => nodes.forEach((n) => { out.push({ id: n.id, name: n.name, path: n.path, depth, type: n.type, devices: n.device_count, total: n.total_devices }); walk(n.children || [], depth + 1); });
  ((state.locations && state.locations.sites) || []).forEach((s) => walk(s.children || [], 0));
  return out;
}

export async function loadFavourites() {
  state.favourites = (await api.get('/favourites')).favourites;
  emit('favourites');
}

export async function loadSettings() {
  state.settings = await api.get('/settings');
  emit('settings');
}

export const groups = () => state.groups;
export const locations = () => state.branding.locations || [];

export async function loadBranding() {
  try { state.branding = await api.get('/branding'); } catch (e) { /* keep defaults */ }
  emit('branding');
}
