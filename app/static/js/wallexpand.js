import { h, clear, busy, toast } from './ui.js';
import { api } from './api.js';
import { icon } from './icons.js';
import { state, deviceById, hasCap, on } from './state.js';
import { createRemote } from './remote.js';
import { createTextPanel } from './textinput.js';
import { launchApp } from './launch.js';
import { appTarget } from './operations.js';
import { capNote } from './fm.js';
import { tileStatus, statusDot, appText } from './wallcommon.js';

// EXPANDED DEVICE VIEW: opened from a wall tile, over the wall (no navigation away). It owns NO control logic:
// REMOTE is createRemote (the fast command path), KEYBOARD is createTextPanel (the same component and the same
// provider-specific text path as the Control page), applications go through launchApp. The large screen area
// reports honestly what the device's ScreenSource delivers - today nothing, so it says so.
let X = null;

export function expandedDeviceId() { return X ? X.id : null; }

export function closeExpanded() {
  if (!X) return;
  const x = X; X = null;
  x.off.forEach((f) => f());
  clearInterval(x.timer);
  if (x.holding) api.post(`/screen-sources/${x.id}/expanded`, { visible: false }).catch(() => {});
  const fr = x.el.querySelector('.wx-frame'); if (fr) fr.removeAttribute('src');      // ends a live MJPEG connection
  x.remote.destroy(); if (x.text) x.text.destroy();
  document.removeEventListener('keydown', x.onKey, true);
  x.el.remove();
  if (x.onClose) x.onClose();
}

export function openExpanded(deviceId, { onClose } = {}) {
  if (X && X.id === deviceId) return;
  if (X) { X.onClose = null; closeExpanded(); }
  if (!deviceById(deviceId)) return;
  const remote = createRemote({ getTargets: () => [deviceId], autoCheckPower: false });
  const text = hasCap(deviceById(deviceId), 'TEXT_INPUT') ? createTextPanel({ getTargets: () => [deviceId] }) : null;
  const head = h('div', { class: 'wx-head' });
  const screen = h('div', { class: 'wx-screen' });
  const appsBox = h('div', { class: 'wx-apps' });
  const el = h('div', { class: 'wx-back', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Device control' },
    h('div', { class: 'wx' }, head,
      h('div', { class: 'wx-body' },
        h('div', { class: 'wx-left' }, screen, h('div', { class: 'wx-sec' }, h('div', { class: 'wx-label', text: 'Applications' }), appsBox)),
        h('div', { class: 'wx-right' },
          h('div', { class: 'wx-sec' }, h('div', { class: 'wx-label', text: 'Remote' }), remote.el),
          h('div', { class: 'wx-sec' }, h('div', { class: 'wx-label', text: 'Keyboard' }),
            text ? text.el : h('div', { class: 'faint', text: 'Text entry is not supported by this device.' }))))));
  const onKey = (e) => {
    if (e.key !== 'Escape' || e.defaultPrevented) return;
    if (e.target && e.target.closest && e.target.closest('.tx-live')) return;       // Escape stops the live keyboard first
    if (document.querySelector('.modal-back')) return;
    e.preventDefault(); e.stopPropagation(); closeExpanded();
  };
  el.addEventListener('mousedown', (e) => { if (e.target === el) closeExpanded(); });
  document.addEventListener('keydown', onKey, true);
  X = { id: deviceId, el, remote, text, onKey, onClose, off: [], caps: null, source: null, holding: false, timer: null, seq: 0 };

  function draw() {
    const d = deviceById(deviceId);
    if (!d) { closeExpanded(); return; }
    const st = tileStatus(d);
    clear(head);
    head.append(
      h('div', { class: 'wx-title' }, h('h2', { text: d.room_name, title: d.room_name }),
        h('div', { class: 'wx-sub' }, statusDot(st), h('span', { text: [d.platform, d.location_path].filter(Boolean).join('  ·  ') }), appText(d) ? h('span', { class: 'wx-app', text: appText(d) }) : null)),
      h('button', { class: 'btn quiet icon', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onclick: closeExpanded }, icon('close', 15)));
    const caps = X.caps;
    const key = JSON.stringify([d.room_name, d.platform, st, caps ? caps.has_picture : null, caps ? caps.reason : null]);
    if (caps && caps.has_picture && X.screenKey && X.screenKey.startsWith('P')) {
      // A picture is (or will be) showing: device status updates must not tear it down - that made the live
      // picture flash (0.18.0). Only the labels around it change.
    } else if (X.screenKey !== (caps && caps.has_picture ? 'P' : 'N') + key) {
      X.screenKey = (caps && caps.has_picture ? 'P' : 'N') + key;
      drawScreen(d, st, caps);
    }
    drawApps(d);
  }
  function drawScreen(d, st, caps) {
    clear(screen);
    if (caps && caps.has_picture) {
      screen.append(h('img', { class: 'wx-frame', alt: `Screen of ${d.room_name}` }), h('div', { class: 'wx-src' }),
        h('div', { class: 'wx-noprev wx-wait' }, h('div', { class: 'wx-np-msg', text: 'Waiting for the first picture' })));
    } else {
      const why = caps && caps.reason ? caps.reason : 'No screen source is available for this device.';
      screen.append(h('div', { class: 'wx-noprev' },
        h('div', { class: 'wx-np-name', text: d.room_name }),
        h('div', { class: 'wx-np-line' }, statusDot(st), h('span', { text: `${d.platform}` })),
        h('div', { class: 'wx-np-msg', text: 'Screen preview not available' }),
        h('div', { class: 'wx-np-why', text: why.charAt(0) + why.slice(1).toLowerCase() + '. The remote, keyboard and applications work as usual.' }),
        h('a', { class: 'btn small', href: `#/screenlab/${d.id}`, onclick: closeExpanded, text: 'Screen source and capture lab' })));
    }
  }
  function drawApps(d) {
    clear(appsBox);
    if (!hasCap(d, 'APP_LAUNCH')) appsBox.append(h('div', { class: 'faint', text: capNote(d, 'APP_LAUNCH') || 'Not supported by this device.' }));
    else if (!state.favourites.length) appsBox.append(h('div', { class: 'faint', text: 'No applications yet. Add some under Applications.' }));
    else state.favourites.forEach((f) => {
      const target = appTarget(f, d);
      appsBox.append(h('button', { class: 'btn small', type: 'button', text: f.name, disabled: !target, title: target ? '' : `${f.name} has no mapping for this device`,
        onclick: (e) => busy(e.currentTarget, () => launchApp([d.id], target, f.name)) }));
    });
  }
  X.off.push(on('devices', draw), on('favourites', draw));
  draw();
  // What can this device show? Only a device with a real picture source is polled, and only while this view is open.
  api.get(`/screen-sources/${deviceId}`).then(async (r) => {
    if (!X || X.id !== deviceId) return;
    X.caps = r.capabilities; X.source = r.source;
    draw();
    if (!r.capabilities.has_picture) return;
    try { await api.post(`/screen-sources/${deviceId}/expanded`, { visible: true }); X.holding = true; } catch (e) { toast(e.message, 'error'); return; }
    X.timer = setInterval(async () => {
      if (!X || X.id !== deviceId || document.hidden) return;
      try {
        const m = ((await api.get('/screen-sources/frames')).frames || {})[String(deviceId)];
        const img = screen.querySelector('.wx-frame'), tag = screen.querySelector('.wx-src'), wait = screen.querySelector('.wx-wait');
        let live = screen.querySelector('.wx-live');
        if (m && m.live && img) {                    // Apple TV live, decoded by the Screen Bridge: pushed as MJPEG
          if (live) { live.remove(); live = null; }
          img.style.display = '';
          if (img.dataset.mode !== 'mjpeg') { img.dataset.mode = 'mjpeg'; img.src = `/api/screen-sources/${deviceId}/mjpeg?t=${Date.now()}`; }
          if (wait) wait.remove();
          const who = m.source === 'google_adb' ? 'GOOGLE TV LIVE' : 'APPLE TV LIVE';
          tag.textContent = m.state === 'ERROR' && m.error ? m.error : `${who} · ${m.width}×${m.height} · ${m.fps} FPS${m.decoder ? (m.gpu ? ' · GPU' : ' · CPU') : ''}${m.method === 'screenrecord' ? ' · SCREENRECORD' + (m.method_why ? ` (${m.method_why})` : '') : ''}`;
          return;
        }
        if (img && img.dataset.mode === 'mjpeg') { img.dataset.mode = ''; X.seq = null; }
        if (m && m.live_url) {                       // fallback: the Screen Bridge's own viewer
          if (!live || live.dataset.url !== m.live_url) {
            if (live) live.remove();
            live = h('iframe', { class: 'wx-live wx-frame', src: m.live_url, title: 'Live picture', allow: 'autoplay; fullscreen' });
            live.dataset.url = m.live_url;
            screen.prepend(live);
          }
          if (img) img.style.display = 'none';
          if (wait) wait.remove();
          tag.textContent = 'APPLE TV LIVE';
          return;
        }
        if (live) { live.remove(); if (img) img.style.display = ''; }
        if (wait && m && !m.error && m.note) wait.querySelector('.wx-np-msg').textContent = m.note;
        if (m && m.seq > 0 && img) {
          if (X.seq !== m.seq) { X.seq = m.seq; img.src = `/api/screen-sources/${deviceId}/frame?seq=${m.seq}`; }
          if (wait) wait.remove();
          const stale = m.age_s != null && m.age_s > (m.stale_after_s || 6);
          tag.textContent = stale ? 'NO SIGNAL' : m.source === 'apple_live' ? 'APPLE TV · STILL PICTURE' : m.source === 'google_adb' ? 'GOOGLE TV · STILL PICTURE' : `${(m.source === 'network_video' ? 'NETWORK VIDEO' : m.source.toUpperCase())} · ${m.width}×${m.height} · ${m.fps} FPS`;
        } else if (wait && m && m.error) wait.querySelector('.wx-np-msg').textContent = m.error;
      } catch (e) { /* keep the last picture */ }
    }, 300);
  }).catch(() => {});
  document.getElementById('modal-root').before(el);
}
