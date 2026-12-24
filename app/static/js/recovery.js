import { api } from './api.js';
import { h, clear, toast, openModal, busy, confirmDialog } from './ui.js';
import { state, loadStatus, loadDevices, loadLocations, loadTags, loadViews, loadSettings } from './state.js';
import { field, plural, fmtDate, askText } from './fm.js';

// SETTINGS -> Backup & recovery / Import & export / Support bundle, and the DATABASE REQUIRES ATTENTION screen.
// Nothing here ever deletes data silently: restores take a safety snapshot first and roll back on failure.
export const TABS = [['general', 'General'], ['backup', 'Backup & recovery'], ['data', 'Import & export'], ['support', 'Support bundle']];

export function settingsTabs(active) {
  return h('div', { class: 'tabs', role: 'tablist' }, TABS.map(([id, label]) => h('a', { href: id === 'general' ? '#/settings' : `#/settings/${id}`, class: id === active ? 'on' : '', role: 'tab', 'aria-selected': id === active ? 'true' : 'false', text: label })));
}

const size = (n) => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const KIND = { manual: 'Manual', 'bulk-edit': 'Before bulk edit', 'replace-device': 'Before device replacement', import: 'Before import', restore: 'After restore', migration: 'Before upgrade', 'pre-restore': 'Before restore', scheduled: 'Scheduled' };

async function afterRestore() {
  await loadStatus();
  await Promise.allSettled([loadDevices(), loadLocations(), loadTags(), loadViews(), loadSettings()]);
  location.hash = '#/settings/backup';
}

function readAsBase64(file) {
  return new Promise((res, rej) => {
    const fr = new FileReader();
    fr.onload = () => res(String(fr.result).split(',')[1] || '');
    fr.onerror = () => rej(new Error('The file could not be read'));
    fr.readAsDataURL(file);
  });
}


// ------------------------------------------------------------------ Automatic backups (0.31.0)
function autoBackupPanel() {
  const el = h('div', { class: 'panel', style: { marginBottom: '22px' } });
  let s = null;
  const put = async (body, ok) => { try { s = await api.put('/auto-backup', body); if (ok) toast(ok, 'ok'); draw(); } catch (e) { toast(e.message, 'error', 7000); draw(); } };
  function draw() {
    clear(el);
    el.append(h('h3', { class: 'section-title', text: 'Automatic backups' }),
      h('p', { class: 'faint', text: 'A backup every night, copied to a folder you choose - ideally the NAS or a file share, so a dead PC loses nothing. Old copies are removed after the days you set.' }));
    if (!s) { el.append(h('div', { class: 'faint', text: 'Loading…' })); return; }
    const on = h('input', { type: 'checkbox', checked: !!s.enabled, 'aria-label': 'Automatic backups', onchange: (e) => put({ enabled: e.target.checked }, e.target.checked ? 'Automatic backups on' : 'Automatic backups off') });
    const t = h('input', { type: 'time', value: s.time, 'aria-label': 'Backup time', onchange: (e) => put({ time: e.target.value }, `Backups at ${e.target.value}`) });
    const folder = h('input', { type: 'text', value: s.folder || '', placeholder: 'e.g. \\\\NAS\\Backups\\Fleet  (empty = this computer)', spellcheck: 'false', style: { flex: '1', minWidth: '260px' } });
    const saveF = h('button', { class: 'btn small', type: 'button', text: 'Save folder', onclick: (e) => busy(e.currentTarget, () => put({ folder: folder.value.trim() }, folder.value.trim() ? 'Folder saved - test write OK' : 'Backups stay on this computer')) });
    const keep = h('select', { 'aria-label': 'Keep for', onchange: (e) => put({ keep_days: Number(e.target.value) }, 'Saved') },
      [7, 14, 30, 60, 90, 180].map((d) => h('option', { value: d, text: `${d} days`, selected: d === s.keep_days })));
    const pair = h('input', { type: 'checkbox', checked: !!s.pairings, 'aria-label': 'Include TV pairings', onchange: (e) => put({ pairings: e.target.checked }, 'Saved') });
    const now = h('button', { class: 'btn small', type: 'button', text: 'Back up now', onclick: (e) => busy(e.currentTarget, async () => {
      try { s = await api.post('/auto-backup/run', {}); toast('Backup made', 'ok'); draw(); } catch (err) { toast(err.message, 'error', 8000); } }) });
    const last = s.last_error
      ? h('div', { class: 'snote warn', text: `Last backup FAILED (${String(s.last_run || '').replace('T', ' ')}): ${s.last_error}` })
      : s.last_ok ? h('div', { class: 'faint', text: `Last backup ${String(s.last_ok).replace('T', ' ')} → ${s.last_file || ''}` })
        : h('div', { class: 'faint', text: 'No automatic backup yet.' });
    el.append(
      h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Back up every night', h('small', { text: 'If the computer is off at that time, it backs up as soon as it is on again.' })), h('div', { class: 'row', style: { gap: '8px', alignItems: 'center' } }, on, t)),
      h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Folder', h('small', { text: 'A network share works if this computer can open it. The folder is checked when you save.' })), h('div', { class: 'row', style: { gap: '8px', flex: '1', justifyContent: 'flex-end' } }, folder, saveF)),
      h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Keep copies for', h('small', { text: 'Older copies in that folder are deleted; the newest is always kept.' })), keep),
      h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Include TV pairings', h('small', { text: 'Lets a restore work without pairing every TV again. The file then holds the pairing keys - keep the folder private.' })), pair),
      h('div', { class: 'opt' }, last, now));
  }
  draw();
  api.get('/auto-backup').then((r) => { s = r; draw(); }).catch((e) => { clear(el); el.append(h('div', { class: 'faint', text: e.message })); });
  return el;
}

// ------------------------------------------------------------------ Backup & recovery
async function backupTab(root) {
  root.append(autoBackupPanel());
  const health = h('div'), snaps = h('div'), packs = h('div'), box = h('div');
  const note = h('input', { type: 'text', maxLength: 200, placeholder: 'Optional note', 'aria-label': 'Snapshot note' });

  async function drawHealth() {
    clear(health);
    try {
      const r = await api.get('/database/health');
      const bad = (r.health.checks || []).filter((c) => !c.ok);
      health.append(h('div', { class: 'kvrow' }, h('span', { text: 'Database' }), h('b', { text: bad.length ? 'Requires attention' : 'Healthy' })),
        ...bad.map((c) => h('div', { class: 'snote', text: `${c.name}: ${c.detail || 'failed'}` })));
    } catch (e) { health.append(h('div', { class: 'faint', text: e.message })); }
  }
  async function drawSnaps() {
    clear(snaps);
    let list = [];
    try { list = (await api.get('/snapshots')).snapshots; } catch (e) { snaps.append(h('div', { class: 'faint', text: e.message })); return; }
    if (!list.length) { snaps.append(h('div', { class: 'faint', text: 'No configuration snapshots yet. One is taken automatically before large changes, imports, replacements and upgrades.' })); return; }
    snaps.append(h('table', { class: 'grid' }, h('thead', null, h('tr', null, ['Taken', 'Reason', 'Devices', 'Size', ''].map((t) => h('th', { text: t })))),
      h('tbody', null, list.map((s) => h('tr', null,
        h('td', { text: fmtDate(s.created_at) || 'UNKNOWN' }), h('td', null, KIND[s.kind] || s.kind, s.note ? h('span', { class: 'csub', text: s.note }) : null),
        h('td', { text: String(s.devices) }), h('td', { class: 'dim', text: size(s.size) }),
        h('td', { style: { textAlign: 'right', whiteSpace: 'nowrap' } },
          h('button', { class: 'btn tiny', type: 'button', text: 'RESTORE', onclick: async () => {
            if (!(await confirmDialog({ title: 'Restore snapshot', message: `Restore the configuration from ${fmtDate(s.created_at)}? A safety snapshot of the current state is taken first, and the restore is rolled back if anything fails.`, confirmLabel: 'Restore' }))) return;
            try { await api.post('/snapshots/restore', { name: s.name, confirm: true }); toast('Snapshot restored', 'ok', 5000); await afterRestore(); location.reload(); } catch (e) { toast(e.message, 'error', 7000); }
          } }),
          h('button', { class: 'btn tiny quiet', type: 'button', text: 'Delete', onclick: async () => { if (await confirmDialog({ title: 'Delete snapshot', message: 'Delete this snapshot? The live configuration is not affected.', confirmLabel: 'Delete', danger: true })) { await api.del(`/snapshots/${s.name}`); drawSnaps(); } } })))))));
  }
  async function drawPacks() {
    clear(packs);
    let r;
    try { r = await api.get('/backups'); } catch (e) { packs.append(h('div', { class: 'faint', text: e.message })); return; }
    if (!r.backups.length) { packs.append(h('div', { class: 'faint', text: 'No backup packages yet.' })); return; }
    packs.append(h('table', { class: 'grid' }, h('thead', null, h('tr', null, ['Package', 'Created', 'Size', ''].map((t) => h('th', { text: t })))),
      h('tbody', null, r.backups.map((b) => h('tr', null, h('td', null, h('span', { class: 'mono', text: b.name })), h('td', { text: fmtDate(b.created_at) || 'UNKNOWN' }), h('td', { class: 'dim', text: size(b.size) }),
        h('td', { style: { textAlign: 'right', whiteSpace: 'nowrap' } },
          h('a', { class: 'btn tiny', href: `/api/backups/${encodeURIComponent(b.name)}/download`, text: 'Download', style: { textDecoration: 'none' } }),
          h('button', { class: 'btn tiny quiet', type: 'button', text: 'Validate and restore', onclick: () => restoreDialog({ name: b.name }) })))))));
  }
  async function restoreDialog(source) {
    let info;
    try { info = await api.post('/backups/inspect', source); } catch (e) { toast(e.message, 'error', 7000); return; }
    const m = info.manifest;
    const cred = h('input', { type: 'checkbox', disabled: !m.files.some((f) => f.category === 'pairing_credentials' || f.category === 'dpapi_secrets') });
    const dp = m.files.some((f) => f.category === 'dpapi_secrets');
    const go = h('button', { class: 'btn primary', type: 'button', text: 'Restore', onclick: (e) => busy(e.currentTarget, async () => {
      try { const r = await api.post('/backups/restore', { ...source, restore_credentials: cred.checked, confirm: true }); m2.close(); toast(`Restored${r.rolled_back ? ' (rolled back)' : ''}`, 'ok', 6000); await afterRestore(); location.reload(); } catch (er) { toast(er.message, 'error', 8000); }
    }) });
    const m2 = openModal({ title: 'Restore backup', name: source.name || 'Uploaded package', wide: true,
      body: [h('div', { class: 'kvrow' }, h('span', { text: 'Package check' }), h('b', { text: 'Valid - every file matches its checksum' })),
        h('div', { class: 'kvrow' }, h('span', { text: 'Created' }), h('b', { text: fmtDate(m.created_at) || 'UNKNOWN' })),
        h('div', { class: 'kvrow' }, h('span', { text: 'Application version' }), h('b', { text: m.app_version || 'UNKNOWN' })),
        h('div', { class: 'kvrow' }, h('span', { text: 'Devices' }), h('b', { text: String(m.devices ?? 'UNKNOWN') })),
        h('div', { class: 'kvrow' }, h('span', { text: 'Made on this computer' }), h('b', { text: info.same_machine ? 'Yes' : 'No' })),
        h('div', { class: 'kv-label', text: 'Contents', style: { marginTop: '10px' } }),
        h('div', { class: 'pre', text: m.files.map((f) => `${f.path}  [${f.category}${f.portable ? '' : ', machine-bound'}]`).join('\n') }),
        info.warnings.map((w) => h('div', { class: 'banner warn', text: w.charAt(0) + w.slice(1).toLowerCase() })),
        h('label', { class: 'check', style: { gap: '8px', marginTop: '8px' } }, cred, 'Also restore stored credentials from this package'),
        dp ? h('div', { class: 'snote', text: info.same_machine ? 'Application account passwords are protected by this Windows user and can be restored here.' : 'Application account passwords are bound to the computer that made the package. They are not portable and will not be restored here; re-enter them under Accounts.' }) : null,
        h('p', { class: 'snote', text: 'A safety snapshot of the current state is taken first. If the restore fails, the previous state is put back.' })],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m2.close() }), go] });
  }
  const credBox = h('input', { type: 'checkbox', 'aria-label': 'Include credentials' });
  const file = h('input', { type: 'file', accept: '.linesdevbackup,application/zip', class: 'hidden', onchange: async (e) => {
    const f = e.target.files[0]; e.target.value = '';
    if (!f) return;
    try { restoreDialog({ data_base64: await readAsBase64(f) }); } catch (er) { toast(er.message, 'error'); }
  } });
  box.append(
    h('h3', { class: 'section-title', text: 'Database' }), health,
    h('h3', { class: 'section-title', text: 'Configuration snapshots', style: { marginTop: '22px' } }),
    h('p', { class: 'dim', style: { margin: '0 0 8px', maxWidth: '72ch' }, text: 'A snapshot is a quick copy of the fleet configuration (devices, locations, tags, groups, settings, history) kept on this computer. Restore one to undo a large change.' }),
    h('div', { class: 'toolbar' }, note, h('button', { class: 'btn small', type: 'button', text: 'Create snapshot', onclick: (e) => busy(e.currentTarget, async () => { try { await api.post('/snapshots', { note: note.value.trim() }); note.value = ''; toast('Snapshot created', 'ok'); drawSnaps(); } catch (er) { toast(er.message, 'error'); } }) })),
    snaps,
    h('h3', { class: 'section-title', text: 'Backup packages', style: { marginTop: '22px' } }),
    h('p', { class: 'dim', style: { margin: '0 0 8px', maxWidth: '72ch' }, text: 'A backup package (.linesdevbackup) can be copied to another computer. The database, branding and settings are portable. Application account passwords are protected by Windows for this user on this computer: they are not portable, and a package made elsewhere cannot give them back.' }),
    h('div', { class: 'toolbar' },
      h('label', { class: 'check', style: { gap: '7px', fontSize: '12.5px' } }, credBox, 'Include stored pairing credentials and protected account data (sensitive: keep the package private)'),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', type: 'button', text: 'Create backup', onclick: (e) => busy(e.currentTarget, async () => { try { const r = await api.post('/backups', { include_credentials: credBox.checked }); toast(`Backup created: ${r.name}`, 'ok', 5000); drawPacks(); } catch (er) { toast(er.message, 'error'); } }) }),
      file, h('button', { class: 'btn small', type: 'button', text: 'Restore from file…', onclick: () => file.click() })),
    packs);
  root.append(box);
  await Promise.all([drawHealth(), drawSnaps(), drawPacks()]);
}

// ------------------------------------------------------------------ Import & export
async function dataTab(root) {
  const out = h('div');
  const pre = h('div');
  const sample = 'name,ip,provider,location,groups,tags,notes\nLounge,192.168.1.40,APPLE_TV,Deck 1 / Lounge,Lounges,Priority,\n';
  const area = h('textarea', { rows: 6, 'aria-label': 'CSV text', placeholder: sample, style: { width: '100%', fontFamily: 'var(--mono)', fontSize: '12px' } });
  const file = h('input', { type: 'file', accept: '.csv,text/csv', class: 'hidden', onchange: async (e) => { const f = e.target.files[0]; e.target.value = ''; if (f) { area.value = await f.text(); preview(); } } });
  async function preview() {
    clear(pre);
    if (!area.value.trim()) return;
    let r;
    try { r = await api.post('/import/preview', { csv: area.value }); } catch (e) { pre.append(h('div', { class: 'page-note bad', text: e.message })); return; }
    const s = r.summary;
    pre.append(h('div', { class: 'banner', style: { marginTop: '10px' } }, h('span', null, h('b', { text: `${s.OK} ready to import` }), `, ${s.DUPLICATE} duplicates, ${s.ERROR} with errors. Imported devices are created `, h('b', { text: 'unpaired and unverified' }), '. Nothing is paired or contacted by the import.')),
      r.unknown_columns.length ? h('div', { class: 'snote', text: `Ignored columns: ${r.unknown_columns.join(', ')}` }) : null,
      h('table', { class: 'grid' }, h('thead', null, h('tr', null, ['Line', 'Name', 'IP', 'Platform', 'Result'].map((t) => h('th', { text: t })))),
        h('tbody', null, r.rows.slice(0, 200).map((x) => h('tr', null, h('td', { text: String(x.line) }), h('td', { text: x.name }), h('td', { class: 'addr', text: x.ip }), h('td', { text: x.provider }),
          h('td', null, h('span', { class: `badge ${x.status === 'OK' ? 'green' : x.status === 'ERROR' ? 'red' : 'amber'}`, text: x.status === 'OK' ? 'Ready' : x.status === 'ERROR' ? 'Error' : 'Duplicate' }), x.problems.length ? h('span', { class: 'csub', text: x.problems.join('. ') }) : null))))),
      r.rows.length > 200 ? h('div', { class: 'snote', text: `Showing the first 200 of ${r.rows.length} rows.` }) : null,
      h('div', { class: 'toolbar', style: { marginTop: '10px' } }, h('button', { class: 'btn primary', type: 'button', disabled: !s.OK, text: `Import ${s.OK} devices`, onclick: (e) => busy(e.currentTarget, async () => {
        try { const c = await api.post('/import/commit', { csv: area.value }); toast(`${plural(c.created)} imported (unpaired, unverified)`, 'ok', 5000); area.value = ''; clear(pre); await loadDevices(); } catch (er) { toast(er.message, 'error', 6000); }
      }) })));
  }
  out.append(
    h('h3', { class: 'section-title', text: 'Import devices from CSV' }),
    h('p', { class: 'dim', style: { margin: '0 0 8px', maxWidth: '72ch' }, text: 'Columns: name, ip, provider (APPLE_TV or ANDROID_TV), location, groups, tags, notes. Only ip and provider are required. You review every row before anything is created.' }),
    area, h('div', { class: 'toolbar', style: { marginTop: '8px' } }, file, h('button', { class: 'btn small', type: 'button', text: 'Choose file…', onclick: () => file.click() }), h('button', { class: 'btn small primary', type: 'button', text: 'Preview import', onclick: preview })), pre,
    h('h3', { class: 'section-title', text: 'Export devices', style: { marginTop: '26px' } }),
    h('p', { class: 'dim', style: { margin: '0 0 8px', maxWidth: '72ch' }, text: 'Exports names, platform, model, serial, MAC, IP, location, groups, tags, OS version, last seen, health and commissioning status. Credentials, pairing data and secrets are never exported.' }),
    h('a', { class: 'btn small', href: '/api/export/devices.csv', text: 'Export devices (CSV)', style: { textDecoration: 'none' } }));
  root.append(out);
}

// ------------------------------------------------------------------ Support bundle
async function supportTab(root) {
  const box = h('div');
  let pv;
  try { pv = await api.get('/support-bundle/preview'); } catch (e) { root.append(h('div', { class: 'faint', text: e.message })); return; }
  const picked = new Set(pv.categories.map((c) => c.id));
  const manifest = h('div');
  const list = h('div', null, pv.categories.map((c) => h('label', { class: 'kvrow', style: { cursor: 'pointer' } },
    h('span', null, h('input', { type: 'checkbox', checked: true, onchange: (e) => { if (e.target.checked) picked.add(c.id); else picked.delete(c.id); } }), ` ${c.description}`),
    h('span', { class: 'faint mono', text: `${c.file} · ${size(c.size)}` }))));
  const body = () => ({ categories: [...picked] });
  box.append(h('p', { class: 'dim', style: { margin: '0 0 8px', maxWidth: '72ch' }, text: 'A support bundle is a sanitised zip you can send to Lines Dev for diagnosis. Review what goes in, inspect the manifest, then download. The bundle is created on request only; nothing is sent anywhere.' }),
    h('h3', { class: 'section-title', text: 'Included' }), list,
    h('h3', { class: 'section-title', text: 'Never included', style: { marginTop: '16px' } }),
    h('ul', { class: 'dim', style: { margin: '4px 0', paddingLeft: '18px', fontSize: '12.5px' } }, pv.never_included.map((x) => h('li', { text: x }))),
    h('p', { class: 'snote', text: pv.redaction }),
    h('div', { class: 'toolbar', style: { marginTop: '12px' } },
      h('button', { class: 'btn small', type: 'button', text: 'Inspect manifest', onclick: (e) => busy(e.currentTarget, async () => {
        clear(manifest);
        try { const r = await api.post('/support-bundle/manifest', body()); manifest.append(h('div', { class: 'kv-label', text: `Manifest · ${size(r.size)} zipped` }), h('div', { class: 'pre', text: JSON.stringify(r.manifest, null, 2) })); } catch (er) { manifest.append(h('div', { class: 'page-note bad', text: er.message })); }
      }) }),
      h('button', { class: 'btn small primary', type: 'button', text: 'Download support bundle', onclick: (e) => busy(e.currentTarget, async () => {
        if (!picked.size) { toast('Choose at least one item', 'warn'); return; }
        try {
          const res = await fetch('/api/support-bundle', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-ATVFC-Request': '1' }, body: JSON.stringify(body()) });
          if (!res.ok) { let j = {}; try { j = await res.json(); } catch (x) { /* ignore */ } throw new Error(j.message || 'The bundle could not be created'); }
          const blob = await res.blob();
          const a = h('a', { href: URL.createObjectURL(blob), download: (/filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '') || [])[1] || 'support-bundle.zip' });
          document.body.append(a); a.click(); setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 500);
          toast('Support bundle downloaded', 'ok');
        } catch (er) { toast(er.message, 'error', 6000); }
      }) })),
    manifest);
  root.append(box);
}

export async function renderSettingsTab(root, tab) {
  root.append(h('div', { class: 'page-head' }, h('div', null, h('h2', { class: 'page-title', text: 'Settings' }))), settingsTabs(tab));
  if (tab === 'backup') await backupTab(root);
  else if (tab === 'data') await dataTab(root);
  else if (tab === 'support') await supportTab(root);
}

// ------------------------------------------------------------------ DATABASE REQUIRES ATTENTION
export function dbAttentionScreen(root) {
  const info = state.dbAttention || {};
  const checks = (info.checks || []).filter((c) => !c.ok);
  clear(root);
  const snaps = h('div');
  (async () => {
    try {
      const r = await api.get('/snapshots');
      snaps.append(r.snapshots.length ? h('div', null, r.snapshots.slice(0, 8).map((s) => h('div', { class: 'kvrow' }, h('span', { text: `${fmtDate(s.created_at) || 'UNKNOWN'} · ${KIND[s.kind] || s.kind} · ${plural(s.devices)}` }),
        h('button', { class: 'btn tiny', type: 'button', text: 'RESTORE', onclick: async () => {
          if (!(await confirmDialog({ title: 'Restore snapshot', message: 'Restore this snapshot over the damaged database? The damaged file is kept beside it.', confirmLabel: 'Restore' }))) return;
          try { await api.post('/snapshots/restore', { name: s.name, confirm: true }); location.reload(); } catch (e) { toast(e.message, 'error', 7000); }
        } })))) : h('div', { class: 'faint', text: 'No snapshots are available.' }));
    } catch (e) { snaps.append(h('div', { class: 'faint', text: e.message })); }
  })();
  const file = h('input', { type: 'file', accept: '.linesdevbackup,application/zip', class: 'hidden', onchange: async (e) => {
    const f = e.target.files[0]; e.target.value = ''; if (!f) return;
    try {
      const data = await readAsBase64(f);
      const info2 = await api.post('/backups/inspect', { data_base64: data });
      if (await confirmDialog({ title: 'Restore backup', message: `Restore ${f.name}? It is valid (${info2.manifest.devices ?? '?'} devices). The damaged database is kept beside it.`, confirmLabel: 'Restore' })) {
        await api.post('/backups/restore', { data_base64: data, confirm: true }); location.reload();
      }
    } catch (er) { toast(er.message, 'error', 7000); }
  } });
  root.append(h('div', { class: 'recovery' },
    h('h2', { text: 'DATABASE REQUIRES ATTENTION' }),
    h('p', { class: 'dim', text: 'The fleet database did not pass its start-up checks, so the controller has not opened it. Nothing has been deleted or recreated. Your data is exactly as it was.' }),
    checks.length ? h('div', { class: 'pre', text: checks.map((c) => `${c.name}: ${c.detail || 'failed'}`).join('\n') }) : (info.error ? h('div', { class: 'pre', text: `${info.reason || ''} ${info.error}` }) : null),
    h('h3', { class: 'section-title', text: 'Restore from a snapshot' }), snaps,
    h('h3', { class: 'section-title', text: 'Restore from a backup package', style: { marginTop: '18px' } }),
    h('div', { class: 'toolbar' }, file, h('button', { class: 'btn small', type: 'button', text: 'Choose backup file…', onclick: () => file.click() })),
    h('h3', { class: 'section-title', text: 'Start with an empty database', style: { marginTop: '18px' } }),
    h('p', { class: 'dim', text: 'Only if you cannot restore. The damaged file is kept beside the new one; it is never deleted.' }),
    h('div', { class: 'toolbar' },
      h('button', { class: 'btn small danger', type: 'button', text: 'Keep damaged file and start empty', onclick: async () => {
        if (!(await confirmDialog({ title: 'Start with an empty database', message: 'The damaged database is kept (renamed) and a new empty one is created. You can still restore a snapshot or backup afterwards.', confirmLabel: 'Start empty', danger: true }))) return;
        try { await api.post('/database/recover', { action: 'quarantine_and_new', confirm: true }); location.reload(); } catch (e) { toast(e.message, 'error', 7000); }
      } }),
      h('button', { class: 'btn small quiet', type: 'button', text: 'Check again', onclick: () => location.reload() }))));
}
