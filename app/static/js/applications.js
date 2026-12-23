import { api } from './api.js';
import { h, clear, toast, busy, openModal, confirmDialog, timeAgo, platformBadge, platformShort } from './ui.js';
import { state, loadGroups, loadLocations, flatLocations, deviceById } from './state.js';
import { shell } from './shell.js';
import { openDrawer } from './drawer.js';
import { openProvisionDrawer } from './provision.js';
import { appsPage } from './apps.js';
import { libraryPanel } from './applibrary.js';
import { STATE, glyph, legend, stateWord, startSignIn, openObserveDialog } from './appshared.js';

// APPLICATIONS: what is installed, which account each device is expected to carry, and whether anyone has verified it.
// Four views over the same data: Overview (one compact row per application), Readiness (the device x application matrix),
// Accounts (named accounts, assignments, secure storage) and Launch (the earlier launch tools).
const P = { tab: 'library', ov: null, flt: { app: '', account: '', group: '', location: '', platform: '', state: '', attention: false }, root: null, body: null, timer: null };
const TABS = [['library', 'App library'], ['launch', 'Launch'], ['accounts', 'Accounts'], ['overview', 'Provisioning'], ['readiness', 'Readiness']];   // 0.29.0: everyday tabs first
const AUTH = { TEXT_CREDENTIALS: 'Typed credentials', DEVICE_CODE: 'Device code', ACCOUNT_LINK: 'Account link', QR_ACTIVATION: 'QR activation', USER_ACTION_REQUIRED: 'Operator signs in', UNSUPPORTED: 'Not supported' };
const CRED = { NONE: ['No credentials stored', 'grey'], OK: ['Stored securely', 'green'], UNREADABLE_HERE: ['Stored, cannot be read on this computer', 'amber'], VAULT_UNAVAILABLE: ['Secure storage unavailable', 'red'] };
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

function setTab(t) {
  if (P.tab === 'launch' && t !== 'launch') { try { appsPage.cleanup(); } catch (e) { /* not mounted */ } }
  if (P.lib) { P.lib.destroy(); P.lib = null; }
  P.tab = t;
  history.replaceState(null, '', t === 'library' ? '#/applications' : `#/applications/${t}`);
  drawTabs(); load();
}
function drawTabs() {
  clear(P.tabs);
  P.tabs.append(h('div', { class: 'seg', role: 'tablist' }, TABS.map(([k, t]) => h('button', { class: 'seg-btn' + (P.tab === k ? ' on' : ''), type: 'button', role: 'tab', 'aria-selected': P.tab === k ? 'true' : 'false', text: t, onclick: () => setTab(k) }))));
}
async function load() {
  if (!P.body) return;
  try {
    if (P.tab === 'overview') { P.ov = await api.get('/apps/overview'); drawOverview(); }
    else if (P.tab === 'readiness') { await drawReadiness(); }
    else if (P.tab === 'accounts') { await drawAccounts(); }
    else if (P.tab === 'library') {     // 0.24.0: tick streaming apps onto the remotes
      clear(P.body);
      if (P.lib) P.lib.destroy();
      P.lib = libraryPanel({ selectedIds: () => [...state.selection] });
      P.body.append(P.lib.el);
    }
    else { clear(P.body); appsPage.render(P.body); }
  } catch (e) { clear(P.body); P.body.append(h('div', { class: 'faint', text: e.message })); }
}
function gateText(ov) {
  return ['APPLE_TV', 'ANDROID_TV'].map((p) => {
    const g = ov.credential_gate[p];
    const why = g.allowed ? 'allowed' : !g.vault ? 'secure storage unavailable' : g.text_entry_evidence !== 'HARDWARE_TESTED' ? `text entry not yet confirmed on a real ${platformShort(p)}` : 'switched off';
    return { p, ok: g.allowed, why };
  });
}

// ---------------------------------------------------------------------------------------- overview
function drawOverview() {
  const ov = P.ov, box = P.body;
  clear(box);
  const gates = gateText(ov);
  box.append(h('div', { class: 'ap-strip' },
    h('span', { class: 'faint', text: 'Typed credentials' }),
    ...gates.map((g) => h('span', { class: 'ap-gate ' + (g.ok ? 'ok' : '') }, h('span', { class: `dot ${g.ok ? 'green' : 'grey'}` }), ` ${platformShort(g.p)}: ${g.ok ? 'allowed' : 'blocked'}`, h('span', { class: 'faint', text: g.ok ? '' : ` (${g.why})` }))),
    h('span', { class: 'spacer' }),
    h('span', { class: 'faint', text: ov.vault.available ? 'Secure storage ready' : 'Secure storage unavailable' })));
  const rows = ov.applications.filter((a) => a.assigned || a.accounts.length || a.id === 'netflix' || a.attention || a.verified);
  const unused = ov.applications.filter((a) => !rows.includes(a));
  box.append(h('div', { class: 'tbl-wrap flat' }, h('table', { class: 'tbl ap-tbl' },
    h('thead', null, h('tr', null, ['Application', 'Assigned', 'Verified', 'Expected', 'Attention', 'Not installed', ''].map((t, i) => h('th', { text: t, class: i && i < 6 ? 'num' : '' })))),
    h('tbody', null, rows.flatMap((a) => appRows(a))))));
  if (unused.length) box.append(h('div', { class: 'faint sm', style: { marginTop: '10px' }, text: `Also in the catalogue, nothing assigned yet: ${unused.map((a) => a.name).join(', ')}. Create an account under Accounts to start using one.` }));
  box.append(h('div', { class: 'faint sm', style: { marginTop: '6px' }, text: 'Nothing here has been signed in on a physical device from this build yet. Verified means a person looked at the television and said so.' }));
}
function appRows(a) {
  const num = (n, cls = '') => h('td', { class: `num ${n ? cls : 'faint'}`, text: String(n) });
  const lastOp = P.ov.latest_operation[a.id];
  const running = lastOp && lastOp.state === 'running';
  const main = h('tr', { class: 'ap-main' },
    h('td', null, h('b', { text: a.name }), a.ids_verified ? null : h('span', { class: 'badge grey', style: { marginLeft: '8px' }, title: 'The technical identifiers for this application have not been confirmed on a device', text: 'Not yet confirmed on a device' })),
    num(a.assigned), num(a.verified, 'green'), num(a.expected, 'accent'), num(a.attention, 'amber b'), num(a.not_installed),
    h('td', { class: 'ap-act' },
      h('button', { class: 'btn small', type: 'button', text: 'View devices', onclick: () => { P.flt = { ...P.flt, app: a.id, account: '', state: '', attention: false }; setTab('readiness'); } }),
      lastOp ? h('button', { class: 'btn small quiet', type: 'button', text: running ? 'Latest run (running)' : 'Latest run', onclick: () => openProvisionDrawer(lastOp) }) : null,
      h('button', { class: 'btn small primary', type: 'button', text: 'Provision missing', disabled: !a.provisionable, title: a.provisionable ? '' : 'No device needs provisioning', onclick: () => provisionMissing(a) })));
  const subs = a.accounts.map((c) => h('tr', { class: 'ap-sub' },
    h('td', null, h('span', { class: 'ap-branch', text: '└' }), c.display_name, c.credentials_configured ? null : h('span', { class: 'faint sm', text: '  no credentials stored' })),
    num(c.assigned), num(c.verified, 'green'), num(c.expected, 'accent'), num(c.attention, 'amber b'), num(c.not_installed), h('td')));
  return [main, ...subs];
}
async function provisionMissing(a) {
  let conc = '';
  const sel = h('select', { 'aria-label': 'Concurrency', onchange: (e) => { conc = e.target.value; } }, [['', 'Automatic'], ['3', '3 at a time'], ['4', '4 at a time'], ['5', '5 at a time']].map(([v, t]) => h('option', { value: v, text: t })));
  const go = h('button', { class: 'btn primary', type: 'button', text: `Provision ${plural(a.provisionable, 'device')}` });
  const m = openModal({
    title: `Provision missing: ${a.name}`,
    body: [h('p', { style: { marginTop: 0 }, text: `${plural(a.provisionable, 'device')} with an assigned account are not yet verified. Devices that are already verified, not installed, not paired or unassigned are left alone.` }),
      h('p', { class: 'faint', text: 'Each device is handled on its own. One failing does not stop the others, and anything needing a person waits for you in the progress panel.' }),
      h('div', { class: 'kv-label', text: 'Concurrency' }), sel],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), go],
  });
  go.onclick = () => busy(go, async () => { m.close(); await startSignIn(a.id, [], { mode: 'missing', concurrency: conc ? Number(conc) : null }); load(); });
}

// ---------------------------------------------------------------------------------------- readiness matrix
async function drawReadiness() {
  const f = P.flt;
  const [cat, accts, mx] = await Promise.all([api.get('/apps/catalogue'), api.get('/apps/accounts'), api.get(readyUrl())]);
  if (!state.locations) await loadLocations().catch(() => {});
  const box = P.body; clear(box);
  const sel = (key, label, opts) => { const s = h('select', { 'aria-label': label, onchange: (e) => { P.flt[key] = e.target.value; load(); } }, opts.map(([v, t]) => h('option', { value: v, text: t }))); s.value = f[key]; return s; };
  box.append(h('div', { class: 'ap-filters' },
    sel('app', 'Application', [['', 'Applications in use'], ...cat.applications.map((a) => [a.id, a.name])]),
    sel('account', 'Account', [['', 'Any account'], ...accts.accounts.map((a) => [String(a.id), a.display_name])]),
    sel('group', 'Group', [['', 'Any group'], ...state.groups.map((g) => [String(g.id), g.name])]),
    sel('location', 'Location', [['', 'Any location'], ...flatLocations().map((l) => [String(l.id), `${'  '.repeat(l.depth)}${l.name}`])]),
    sel('platform', 'Platform', [['', 'Any platform'], ['APPLE_TV', 'Apple TV'], ['ANDROID_TV', 'Google TV']]),
    sel('state', 'Readiness', [['', 'Any readiness'], ...Object.entries(STATE).map(([k, v]) => [k, v[0]])]),
    h('label', { class: 'check ap-chk' }, h('input', { type: 'checkbox', checked: f.attention, onchange: (e) => { P.flt.attention = e.target.checked; load(); } }), h('span', { text: ' Needs attention' })),
    h('span', { class: 'spacer' }), legend()));
  if (!mx.devices.length) { box.append(h('div', { class: 'faint', style: { padding: '18px 0' }, text: 'No devices match these filters.' })); return; }
  const apps = mx.apps;
  const head = h('tr', null, h('th', { text: 'Device' }), h('th', { text: 'Location' }), ...apps.map((a) => h('th', { class: 'ag-col', text: a.name })));
  const foot = h('tr', { class: 'ag-sum' }, h('td', { colSpan: 2, class: 'faint', text: `${plural(mx.devices.length, 'device')}` }),
    ...apps.map((a) => { const s = mx.summary[a.id]; return h('td', { class: 'ag-col' }, h('div', { class: 'ag-tot', text: `${s.verified}/${s.assigned}` }),
      h('button', { class: 'btn small quiet', type: 'button', text: 'Provision missing', disabled: !s.provisionable, onclick: () => provisionMissing({ id: a.id, name: a.name, provisionable: s.provisionable }) })); }));
  box.append(h('div', { class: 'tbl-wrap ap-mx' }, h('table', { class: 'tbl' }, h('thead', null, head),
    h('tbody', null, mx.devices.map((r) => h('tr', { class: r.attention ? 'attn' : '' },
      h('td', null, h('a', { href: '#', class: 'ap-dev', text: r.name, onclick: (e) => { e.preventDefault(); openDrawer(r.device_id); } }), platformBadge(r.provider, true)),
      h('td', { class: 'faint', text: r.location_path || '—' }),
      ...apps.map((a) => cellButton(r, r.cells[a.id]))))),
    h('tfoot', null, foot))));
  box.append(h('div', { class: 'faint sm', style: { marginTop: '8px' }, text: 'Click a cell to see or record what the television shows. A launched application is not a signed-in application.' }));
}
function readyUrl() {
  const f = P.flt, q = new URLSearchParams();
  if (f.app) q.set('apps', f.app); if (f.account) q.set('account_id', f.account); if (f.group) q.set('group_id', f.group); if (f.location) q.set('location_id', f.location);
  if (f.platform) q.set('platform', f.platform); if (f.state) q.set('states', f.state); if (f.attention) q.set('attention', 'true');
  return `/apps/readiness?${q}`;
}
function cellButton(row, c) {
  const exp = c.expected_account;
  const tip = [stateWord(c), exp ? `Expected: ${exp.name}` : 'No account assigned', c.last_verified_at ? `Verified ${timeAgo(c.last_verified_at)}` : null, c.reason].filter(Boolean).join(' · ');
  return h('td', { class: 'ag-col' }, h('button', { class: 'ag-cell', type: 'button', title: tip, 'aria-label': `${row.name}: ${tip}`, onclick: () => cellMenu(row, c) }, glyph(c),
    h('span', { class: 'ag-lbl', text: exp ? exp.name : '' })));
}
function cellMenu(row, c) {
  const exp = c.expected_account;
  const [word, color] = STATE[c.state] || [c.state, 'grey'];
  const body = [h('div', { class: 'cm-state' }, glyph(c), h('b', { text: stateWord(c) }), h('span', { class: `sw ${color}` })),
    h('dl', { class: 'dl' }, h('dt', { text: 'Application' }), h('dd', { text: c.name || c.app_id }),
      h('dt', { text: 'Expected account' }), h('dd', { text: exp ? `${exp.name} (from ${(exp.source && exp.source.type || '').toLowerCase()}${exp.source && exp.source.name ? ` ${exp.source.name}` : ''})` : 'None assigned' }),
      h('dt', { text: 'Last verified' }), h('dd', { text: c.last_verified_at ? `${timeAgo(c.last_verified_at)} by ${c.verified_by || 'operator'}` : 'Never' }),
      h('dt', { text: 'Reason' }), h('dd', { text: c.reason || '—' }),
      c.last_error ? [h('dt', { text: 'Last error' }), h('dd', { text: c.last_error })] : null)];
  const m = openModal({ title: row.name, name: c.name || c.app_id, body, footer: [
    h('button', { class: 'btn quiet', type: 'button', text: 'Device', onclick: () => { m.close(); openDrawer(row.device_id); } }),
    h('button', { class: 'btn', type: 'button', text: 'What does it show?', onclick: () => { m.close(); openObserveDialog(row.device_id, c.app_id, c.name || c.app_id, load); } }),
    exp && c.state !== 'NOT_INSTALLED' && c.state !== 'UNSUPPORTED' ? h('button', { class: 'btn primary', type: 'button', text: 'Sign in', onclick: () => { m.close(); startSignIn(c.app_id, [row.device_id]); } }) : null] });
}

// ---------------------------------------------------------------------------------------- accounts
async function drawAccounts() {
  const [ov, accts, asg] = await Promise.all([api.get('/apps/overview'), api.get('/apps/accounts'), api.get('/apps/assignments')]);
  if (!state.locations) await loadLocations().catch(() => {});
  P.ov = ov;
  const box = P.body; clear(box);
  const gates = gateText(ov);
  const toggle = h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: ov.settings.credential_entry, onchange: async (e) => {
    const on = e.target.checked;
    if (on && !(await confirmDialog({ title: 'Allow typed credentials', message: 'The controller will be able to type account credentials into a television when you choose Sign in. It still refuses on any platform whose text entry has not been confirmed on a real device.', confirmLabel: 'Allow' }))) { e.target.checked = false; return; }
    try { await api.post('/apps/settings', { credential_entry: on }); toast(on ? 'Typed credentials allowed' : 'Typed credentials switched off', 'ok'); load(); } catch (err) { toast(err.message, 'error'); e.target.checked = !on; }
  } }), h('span', { text: ' Allow the controller to type credentials' }));
  const test = h('button', { class: 'btn small', type: 'button', text: 'Test secure storage' });
  const testOut = h('span', { class: 'faint sm' });
  test.onclick = () => busy(test, async () => {
    try { const r = await api.post('/apps/secret-test'); testOut.textContent = (r.ok ? 'Passed: ' : 'Failed: ') + r.steps.map((s) => `${s.step} ${s.ok ? 'ok' : 'failed'}`).join(', '); testOut.className = 'sm ' + (r.ok ? 'green' : 'red'); }
    catch (e) { testOut.textContent = e.message; }
  });
  box.append(
    h('div', { class: 'ap-sec' },
      h('div', { class: 'toolbar' }, h('h3', { class: 'section-title', style: { margin: 0 }, text: 'Secure storage and typing' }), h('span', { class: 'spacer' }), test, testOut),
      ov.vault.available ? h('div', { class: 'faint sm', text: 'Account passwords are encrypted by Windows for this user on this computer. They are never shown again, never written to the database, logs or support bundles.' })
        : h('div', { class: 'prov-note warn', text: `${ov.vault.reason} Credentials cannot be saved here.` }),
      h('div', { class: 'ap-gates' }, toggle, ...gates.map((g) => h('span', { class: 'faint sm' }, h('span', { class: `dot ${g.ok ? 'green' : 'grey'}` }), ` ${platformShort(g.p)}: ${g.ok ? 'allowed' : `blocked, ${g.why}`}`))),
      h('div', { class: 'faint sm', text: 'Text entry is confirmed under Diagnostics, Application provisioning, using the text test on a real device.' })),
    h('div', { class: 'ap-sec' },
      h('div', { class: 'toolbar' }, h('h3', { class: 'section-title', style: { margin: 0 }, text: 'Accounts' }), h('span', { class: 'spacer' }),
        h('button', { class: 'btn primary', type: 'button', text: 'New account', onclick: () => accountDialog(null) })),
      accts.accounts.length ? h('div', { class: 'tbl-wrap flat' }, h('table', { class: 'tbl' },
        h('thead', null, h('tr', null, ['Name', 'Application', 'Credentials', 'Method', 'Assigned', ''].map((t) => h('th', { text: t })))),
        h('tbody', null, accts.accounts.map((a) => {
          const [ct, cc] = CRED[a.credentials_state] || [a.credentials_state, 'grey'];
          return h('tr', null, h('td', null, h('b', { text: a.display_name }), a.username_hint ? h('span', { class: 'faint', text: `  ${a.username_hint}` }) : null),
            h('td', { text: (ov.applications.find((x) => x.id === a.app_id) || { name: a.app_id }).name }),
            h('td', null, h('span', { class: `dot ${cc}` }), ` ${ct}`), h('td', { class: 'faint', text: AUTH[a.auth_method] || a.auth_method }),
            h('td', { class: 'num', text: String(a.assignment_count) }),
            h('td', { class: 'ap-act' }, h('button', { class: 'btn small', type: 'button', text: 'Assign', onclick: () => assignDialog(a) }),
              h('button', { class: 'btn small quiet', type: 'button', text: 'Edit', onclick: () => accountDialog(a) })));
        })))) : h('div', { class: 'faint', style: { padding: '12px 0' }, text: 'No accounts yet. Create one, choose a friendly name such as Guest Netflix, then assign it to devices, groups or locations.' })),
    h('div', { class: 'ap-sec' },
      h('div', { class: 'toolbar' }, h('h3', { class: 'section-title', style: { margin: 0 }, text: 'Assignments' })),
      asg.assignments.length ? h('div', { class: 'tbl-wrap flat' }, h('table', { class: 'tbl' },
        h('thead', null, h('tr', null, ['Applies to', 'Application', 'Account', 'Profile', ''].map((t) => h('th', { text: t })))),
        h('tbody', null, asg.assignments.map((x) => h('tr', null,
          h('td', null, h('span', { class: 'badge grey', text: x.scope_type.toLowerCase() }), ` ${scopeName(x)}`),
          h('td', { text: (ov.applications.find((a) => a.id === x.app_id) || { name: x.app_id }).name }), h('td', { text: x.account_name || '' }), h('td', { class: 'faint', text: x.expected_profile || '—' }),
          h('td', { class: 'ap-act' }, h('button', { class: 'btn small quiet danger', type: 'button', text: 'Remove', onclick: async () => {
            try { await api.del(`/apps/assignments?app_id=${x.app_id}&scope_type=${x.scope_type}&scope_id=${x.scope_id}`); load(); } catch (e) { toast(e.message, 'error'); } } })))))))
        : h('div', { class: 'faint', style: { padding: '12px 0' }, text: 'Nothing assigned. A device uses its own assignment first, then its group, then its location.' })));
}
function scopeName(x) {
  if (x.scope_type === 'DEVICE') return (deviceById(x.scope_id) || {}).room_name || `device ${x.scope_id}`;
  if (x.scope_type === 'GROUP') return (state.groups.find((g) => g.id === x.scope_id) || {}).name || `group ${x.scope_id}`;
  return (flatLocations().find((l) => l.id === x.scope_id) || {}).path || (flatLocations().find((l) => l.id === x.scope_id) || {}).name || `location ${x.scope_id}`;
}
async function accountDialog(acct) {
  const cat = (await api.get('/apps/catalogue')).applications;
  const app = h('select', { 'aria-label': 'Application', disabled: !!acct }, cat.map((a) => h('option', { value: a.id, text: a.name })));
  if (acct) app.value = acct.app_id;
  const name = h('input', { type: 'text', maxLength: 60, value: acct ? acct.display_name : '', placeholder: 'Guest Netflix', autocomplete: 'off', 'aria-label': 'Display name' });
  const method = h('select', { 'aria-label': 'Sign-in method' }, [['TEXT_CREDENTIALS', 'Typed credentials'], ['DEVICE_CODE', 'Device code'], ['USER_ACTION_REQUIRED', 'Operator signs in']].map(([v, t]) => h('option', { value: v, text: t })));
  if (acct) method.value = acct.auth_method;
  const user = h('input', { type: 'text', autocomplete: 'off', spellcheck: false, 'aria-label': 'Account e-mail or user name', placeholder: acct && acct.credentials_configured ? 'Stored. Type to replace' : '' });
  const pw = h('input', { type: 'password', autocomplete: 'new-password', spellcheck: false, 'aria-label': 'Account password', placeholder: acct && acct.credentials_configured ? 'Stored. Type to replace' : '' });
  const notes = h('input', { type: 'text', maxLength: 200, value: acct ? acct.notes || '' : '', autocomplete: 'off', 'aria-label': 'Notes' });
  const save = h('button', { class: 'btn primary', type: 'button', text: acct ? 'Save' : 'Create account' });
  const del = acct ? h('button', { class: 'btn quiet danger', type: 'button', text: 'Delete account' }) : null;
  const m = openModal({ title: acct ? 'Edit account' : 'New account', body: [
    h('div', { class: 'field' }, h('label', { text: 'Application' }), app),
    h('div', { class: 'field' }, h('label', { text: 'Name' }), name, h('span', { class: 'hint', text: 'A friendly name such as Guest Netflix or Crew Plex. Never an e-mail address.' })),
    h('div', { class: 'field' }, h('label', { text: 'Sign-in method' }), method),
    h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'E-mail or user name' }), user), h('div', { class: 'field' }, h('label', { text: 'Password' }), pw)),
    h('div', { class: 'hint faint', text: 'Leave both empty to keep what is stored. Credentials are encrypted at once and cannot be read back.' }),
    h('div', { class: 'field' }, h('label', { text: 'Notes' }), notes)], footer: [del, h('span', { class: 'spacer' }), h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), save] });
  save.onclick = () => busy(save, async () => {
    if ((user.value && !pw.value) || (!user.value && pw.value)) { toast('Enter both the user name and the password, or neither', 'warn'); return; }
    const body = { display_name: name.value.trim(), auth_method: method.value, notes: notes.value };
    if (!acct) body.app_id = app.value;
    if (user.value) { body.username = user.value; body.password = pw.value; }
    user.value = ''; pw.value = '';                               // the form keeps nothing once it has been sent
    try { if (acct) await api.put(`/apps/accounts/${acct.id}`, body); else await api.post('/apps/accounts', body); body.password = ''; body.username = ''; m.close(); toast('Saved', 'ok'); load(); }
    catch (e) { toast(e.message, 'error', 6000); }
  });
  if (del) del.onclick = async () => {
    if (!(await confirmDialog({ title: 'Delete account', message: `Delete ${acct.display_name}? Its stored credentials and assignments are removed. Televisions that are already signed in stay signed in.`, confirmLabel: 'Delete', danger: true }))) return;
    try { await api.del(`/apps/accounts/${acct.id}`); m.close(); load(); } catch (e) { toast(e.message, 'error'); }
  };
}
function assignDialog(acct) {
  let scope = 'DEVICE';
  const picked = new Set();
  const list = h('div', { class: 'pick-list', role: 'group', 'aria-label': 'Targets' });
  const profile = h('input', { type: 'text', maxLength: 60, placeholder: 'Optional profile name', autocomplete: 'off', 'aria-label': 'Expected profile' });
  const items = () => scope === 'DEVICE' ? state.devices.filter((d) => (d.lifecycle || 'ACTIVE') === 'ACTIVE').map((d) => [d.id, d.room_name, platformShort(d.provider)])
    : scope === 'GROUP' ? state.groups.map((g) => [g.id, g.name, plural(g.member_count || 0, 'device')]) : flatLocations().map((l) => [l.id, `${'  '.repeat(l.depth)}${l.name}`, plural(l.total || 0, 'device')]);
  const save = h('button', { class: 'btn primary', type: 'button', text: 'Assign', disabled: true });
  const drawList = () => { clear(list); const it = items(); if (!it.length) list.append(h('div', { class: 'faint', text: 'Nothing to choose here yet.' }));
    it.forEach(([id, t, sub]) => list.append(h('label', { class: 'pick-row' }, h('input', { type: 'checkbox', checked: picked.has(id), onchange: (e) => { e.target.checked ? picked.add(id) : picked.delete(id); save.disabled = !picked.size; } }), h('span', { text: t }), h('span', { class: 'faint sm', text: sub })))); };
  const seg = h('div', { class: 'seg' }, [['DEVICE', 'Devices'], ['GROUP', 'Groups'], ['LOCATION', 'Locations']].map(([k, t]) => h('button', { class: 'seg-btn' + (k === scope ? ' on' : ''), type: 'button', text: t, onclick: (e) => {
    scope = k; picked.clear(); save.disabled = true; seg.querySelectorAll('.seg-btn').forEach((b) => b.classList.remove('on')); e.currentTarget.classList.add('on'); drawList(); } })));
  const m = openModal({ title: `Assign ${acct.display_name}`, body: [
    h('p', { class: 'faint', style: { marginTop: 0 }, text: 'A device uses its own assignment first, then its group, then the nearest location. Choosing several is fine.' }), seg, list,
    h('div', { class: 'field', style: { marginTop: '10px' } }, h('label', { text: 'Expected profile' }), profile)],
  footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), save] });
  save.onclick = () => busy(save, async () => {
    try { await api.put('/apps/assignments', { app_id: acct.app_id, scope_type: scope, scope_ids: [...picked], account_id: acct.id, expected_profile: profile.value.trim() }); m.close(); toast('Assigned', 'ok'); load(); }
    catch (e) { toast(e.message, 'error', 6000); }
  });
  drawList();
}

// ---------------------------------------------------------------------------------------- page objects
function makePage(id, label, defaultTab) {
  return {
    id, label,
    async render(root) {
      const sub = (location.hash.split('/')[2] || '').split('?')[0];
      P.tab = TABS.some(([k]) => k === sub) ? sub : defaultTab;
      P.root = root; P.tabs = h('div', { class: 'ap-tabs' }); P.body = h('div', { class: 'ap-body' });
      shell.setPage({ title: label, meta: '', actions: [] });
      await Promise.all([loadGroups().catch(() => {}), loadLocations().catch(() => {})]);
      root.append(P.tabs, P.body);
      drawTabs(); await load();
      P.timer = setInterval(() => { if (P.root && P.root.isConnected && (P.tab === 'overview' || P.tab === 'readiness') && !document.querySelector('.modal-back')) load(); }, 10000);
    },
    cleanup() { clearInterval(P.timer); if (P.lib) { P.lib.destroy(); P.lib = null; } P.root = null; P.body = null; if (appsPage.cleanup) { try { appsPage.cleanup(); } catch (e) { /* not mounted */ } } },
  };
}
export const applicationsPage = makePage('applications', 'Applications', 'library');
export const accountsPage = makePage('accounts', 'Accounts', 'accounts');
