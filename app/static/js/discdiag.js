import { api } from './api.js';
import { h, clear, toast, busy, openModal, spinner } from './ui.js';
import { openPairModal } from './pairing.js';

// DISCOVERY DIAGNOSTICS (0.10.1): TEST IP, the known-IP comparison table, the scan-complete summary
// and the per-address scan records. Read-only: nothing here adds, pairs or changes a device.
// All text goes through h() (textContent) - no raw HTML is ever built here.

const GOOD = new Set(['OPEN', 'PASS', 'YES', 'APPLE_TV', 'GOOGLE_TV']);
const BAD = new Set(['TIMEOUT', 'FAIL', 'FAILED', 'UNREACHABLE', 'ERROR', 'UNAVAILABLE']);
const wordClass = (w) => (GOOD.has(w) ? 'good' : BAD.has(w) ? 'bad' : 'dim');
const word = (w) => h('span', { class: `tword ${wordClass(String(w))}`, text: String(w == null ? '—' : w).replace(/_/g, ' ') });

const row = (label, value, note) => h('div', { class: 'trow' },
  h('span', { class: 'tlabel', text: label }), value instanceof Node ? value : word(value),
  note ? h('span', { class: 'faint tnote', text: note }) : null);

const section = (title, ...rows) => h('div', { class: 'tsec' }, h('div', { class: 'sub-title', text: title }), ...rows.filter(Boolean));

export const REASON_TEXT = {
  ALREADY_MANAGED: 'Already in the fleet',
  NO_SUPPORTED_PROTOCOL: 'Answered, but no Apple TV or Google TV service',
  ALL_PROBES_TIMEOUT: 'Nothing answered (all probes timed out)',
  PROVIDER_IDENTIFICATION_FAILED: 'Looked like a streaming device, identification failed',
  SCAN_CANCELLED: 'Scan cancelled before this address was checked',
  INVALID_ADDRESS: 'Not a valid address',
  DUPLICATE_STABLE_ID: 'Same device already listed at another address',
  FILTERED_BY_USER: 'Excluded by you',
  HOST_UNREACHABLE: 'Host unreachable (no route)',
};
export const reasonText = (r) => REASON_TEXT[r] || (r ? r.replace(/_/g, ' ').toLowerCase() : '');

// ---- one address, every stage ------------------------------------------------------------------- //
export function renderTestReport(rep) {
  const n = rep.network || {}, a = rep.apple_tv || {}, d = rep.android_tv || {}, f = rep.fleet || {};
  const final = rep.final_result || 'UNKNOWN_HOST';
  const tone = final === 'APPLE_TV' || final === 'GOOGLE_TV' ? 'ok' : final === 'NO_RESPONSE' ? 'warn' : 'info';
  const el = h('div', { class: 'treport' },
    h('div', { class: 'trow ip' }, h('span', { class: 'tlabel', text: 'IP' }), h('b', { class: 'mono', text: rep.ip }),
      rep.duration_ms != null ? h('span', { class: 'faint tnote', text: `${rep.duration_ms} ms` }) : null),
    section('Network',
      row('Ping', n.ping || 'NOT_RUN', 'informational only'),
      ...(n.ports || []).map((p) => row(`TCP ${p.port}`, p.state, `${p.label || ''}${p.ms != null && p.state === 'OPEN' ? ` · ${p.ms} ms` : ''}`)),
      n.retried ? h('div', { class: 'faint tnote', text: 'Nothing answered at first, so every port was tried again with a longer timeout.' }) : null),
    section('Apple TV',
      row('Candidate (Apple service open)', a.candidate || 'NO'),
      row('AirPlay info', a.airplay_info || 'NOT_ATTEMPTED', a.airplay_info_detail),
      row('pyatv identification', a.pyatv_identification || 'NOT ATTEMPTED', a.pyatv_detail),
      row('Companion detected', a.companion_detected || 'NO'), row('MRP detected', a.mrp_detected || 'NO'),
      row('AirPlay detected', a.airplay_detected || 'NO'),
      row('Stable identifier', h('span', { class: 'mono', text: a.stable_identifier || '—' })),
      row('Name', h('span', { text: a.name || '—' }))),
    section('Android TV',
      row('Remote v2 candidate', d.remote_v2_candidate || 'NO'),
      d.tls_handshake_6467 ? row('TLS handshake (6467)', d.tls_handshake_6467) : null,
      d.tls_handshake_6466 ? row('TLS handshake (6466)', d.tls_handshake_6466, d.tls_version) : null,
      d.certificate ? row('Certificate', d.certificate, d.certificate_cn) : null,
      d.certificate_ip_identity ? row('Certificate IP identity', d.certificate_ip_identity, d.certificate_ip_identity_note) : null,
      row('Protocol identification', d.protocol_identification || 'NOT ATTEMPTED', d.detail),
      d.confidence_label ? row('Confidence', d.confidence_label) : null,
      d.identity ? row('Identity', h('span', { text: d.identity })) : null,
      row('Pairing state', d.pairing_state || 'UNKNOWN'),
      d.stable_identifier ? row('Stable identifier', h('span', { class: 'mono', text: d.stable_identifier })) : null,
      d.name ? row('Name', h('span', { text: d.name })) : null,
      ...(d.evidence || []).map((t) => h('div', { class: 'faint tnote', text: `· ${t}` }))),
    section('Fleet',
      row('Already managed', f.already_managed || 'NO'),
      row('Matched device', h('span', { text: f.matched_device || '—' })),
      row('Match method', h('span', { text: f.match_method || 'None' })),
      f.ip_changed ? h('div', { class: 'faint tnote', text: `The fleet has this device at ${f.managed_ip}. Its address will be updated on the next scan.` }) : null),
    h('div', { class: `notice ${tone} tfinal` }, h('div', { class: 'tfinal-word' }, h('span', { class: 'faint', text: 'Final result  ' }), h('b', { text: rep.final_label || final.replace(/_/g, ' ') })),
      rep.reason_not_shown ? h('div', { class: 'faint', text: reasonText(rep.reason_not_shown) + (rep.reason_detail ? ` – ${rep.reason_detail}` : '') }) : null));
  const why = rep.why || [];
  if (why.length) el.append(section('Why', h('ul', { class: 'twhy' }, why.map((t) => h('li', { text: t })))));
  if ((rep.timeline || []).length) {
    el.append(h('details', { class: 'method advanced' }, h('summary', { text: 'Timeline' }),
      h('div', { class: 'ttimeline' }, rep.timeline.map((t) => h('div', { class: 'tl' },
        h('span', { class: 'mono faint', text: `${t.ms} ms` }), h('span', { class: 'mono', text: t.stage }), h('span', { text: t.text }))))));
  }
  return el;
}

export function openTestIp(ip = '', { onAdd } = {}) {
  const input = h('input', { type: 'text', value: ip, placeholder: '192.168.1.122', autocomplete: 'off', spellcheck: false, 'aria-label': 'IP address to test' });
  const out = h('div', { class: 'test-out' });
  let m;
  const run = () => busy(go, async () => {
    const v = input.value.trim();
    if (!v) { input.focus(); return; }
    clear(out); out.append(h('div', { class: 'faint' }, spinner(), ' Testing every stage…'));
    try {
      const r = await api.post('/discovery/test-ip', { ip: v });
      clear(out); out.append(renderTestReport(r.report));
      const ok = r.report.final_result === 'APPLE_TV' || r.report.final_result === 'GOOGLE_TV';
      const droid = r.report.final_result === 'GOOGLE_TV';
      if (ok && !(r.report.fleet || {}).already_managed) {
        out.append(h('div', { class: 'toolbar' },
          onAdd ? h('button', { class: 'btn small', type: 'button', text: 'Add device', onclick: () => { m.close(); onAdd(v); } }) : null,
          droid ? h('button', { class: 'btn small', type: 'button', text: 'Pair device',
            onclick: () => openPairModal({ name: (r.report.android_tv || {}).name || v, ip: v, provider: 'ANDROID_TV', onPaired: () => toast('Paired', 'ok') }) }) : null));
      }
    } catch (e) { clear(out); out.append(h('div', { class: 'notice error', text: e.message })); }
  });
  const go = h('button', { class: 'btn primary', type: 'button', text: 'Test device', onclick: run });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go.click(); });
  m = openModal({ title: 'Test IP', wide: true,
    body: [h('div', { class: 'field' }, h('label', { text: 'IP address' }), h('div', { class: 'inline-form' }, input, go),
      h('div', { class: 'hint', text: 'Runs the same identification as a scan and shows every stage. Nothing is added or changed.' })), out],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() })] });
  input.focus();
  if (ip) go.click();
  return m;
}

// ---- several known addresses, one table ---------------------------------------------------------- //
function compareTable(rows, onTest) {
  const ports = [7000, 49152, 49153, 6466, 6467];
  const st = (r, p) => ((r.network.ports || []).find((x) => x.port === p) || {}).state || '—';
  return h('table', { class: 'grid compare' },
    h('thead', null, h('tr', null, ['IP', 'Ping', ...ports.map((p) => String(p)), 'Apple', 'Google', 'Fleet', 'Result', 'Why', ''].map((t) => h('th', { text: t })))),
    h('tbody', null, rows.map((r) => h('tr', null,
      h('td', { class: 'addr', text: r.ip }),
      h('td', null, word(r.network.ping || '—')),
      ...ports.map((p) => h('td', null, word(st(r, p)))),
      h('td', null, word(r.apple_tv.pyatv_identification || (r.apple_tv.candidate === 'YES' ? 'FAIL' : '—'))),
      h('td', null, word(r.android_tv.protocol_identification || '—')),
      h('td', { class: 'dim', text: r.fleet.already_managed === 'YES' ? `Managed (${r.fleet.match_method})` : '—' }),
      h('td', null, h('b', { class: wordClass(r.final_result), text: r.final_label || r.final_result })),
      h('td', { class: 'dim why', text: (r.why || [])[0] || reasonText(r.reason_not_shown) }),
      h('td', { class: 'act' }, h('button', { class: 'btn small quiet', type: 'button', text: 'Details', onclick: () => onTest(r) }))))));
}

export function createComparePanel() {
  const ta = h('textarea', { rows: 5, placeholder: '192.168.1.122\n192.168.1.123\n192.168.1.124', spellcheck: false, 'aria-label': 'Known IP addresses, one per line' });
  const out = h('div', { class: 'test-out' });
  const go = h('button', { class: 'btn', type: 'button', text: 'Compare these addresses', onclick: () => busy(go, async () => {
    if (!ta.value.trim()) { ta.focus(); return; }
    clear(out); out.append(h('div', { class: 'faint' }, spinner(), ' Testing…'));
    try {
      const r = await api.post('/discovery/test-ips', { ips: ta.value });
      clear(out);
      out.append(h('div', { class: 'faint', text: `${r.tested} tested${r.invalid ? `, ${r.invalid} not valid` : ''}` }),
        h('div', { class: 'table-wrap' }, compareTable(r.rows, (rep) => {
          const m = openModal({ title: `Test IP – ${rep.ip}`, wide: true, body: [renderTestReport(rep)], footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() })] });
        })));
    } catch (e) { clear(out); out.append(h('div', { class: 'notice error', text: e.message })); }
  }) });
  return { el: h('div', { class: 'compare-panel' },
    h('div', { class: 'page-note', text: 'Paste addresses you know are streaming devices (one per line). The result table shows where each one stops.' }), ta, h('div', { class: 'toolbar' }, go), out) };
}

// ---- SCAN COMPLETE ------------------------------------------------------------------------------- //
const fact = (label, value) => h('div', { class: 'sfact' }, h('span', { class: 'sv', text: String(value) }), h('span', { class: 'sl', text: label }));

function summaryBlock(s, title) {
  return h('div', { class: 'scan-summary' },
    h('div', { class: 'sub-title' }, title || s.network || 'Scan', s.cancelled ? h('span', { class: 'faint', text: '  (cancelled)' }) : null),
    h('div', { class: 'sfacts' },
      fact('Addresses checked', `${s.addresses_checked}${s.addresses_total ? ` / ${s.addresses_total}` : ''}`),
      fact('Responding hosts', s.responding_candidate_hosts), fact('Apple TVs', s.apple_tvs), fact('Google TVs', s.google_tvs),
      fact('Already managed', s.already_managed), fact('Unknown candidates', s.unknown_candidates),
      fact('Timeouts', s.timeouts), fact('Duration', `${s.duration_seconds} s`)));
}

export function renderScanSummary(scan) {
  if (!scan || !scan.summary) return null;
  const nets = scan.networks || [];
  const el = h('div', { class: 'scan-complete' }, h('div', { class: 'sc-title', text: scan.live && scan.live.state === 'running' ? 'Scan in progress' : 'Scan complete' }));
  if (nets.length > 1) {
    nets.forEach((s) => el.append(summaryBlock(s, `${s.network_name && s.network_name !== s.network ? s.network_name + ' · ' : ''}${s.network}`)));
    el.append(summaryBlock(scan.summary, 'All networks'));
  } else el.append(summaryBlock(nets[0] || scan.summary));
  return el;
}

// ---- per-address records of the newest scan (Discovery -> Diagnostics) --------------------------- //
const VIEWS = [['all', 'All'], ['responding', 'Responding'], ['unknown', 'Unknown candidates'], ['not_shown', 'Not shown'], ['apple', 'Apple TV'], ['google', 'Google TV'], ['managed', 'Managed'], ['silent', 'No response']];

export function createRecordsPanel({ onAdd } = {}) {
  const st = { view: 'unknown', q: '' };
  const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Address filter' });
  const q = h('input', { type: 'text', placeholder: 'Filter by IP', 'aria-label': 'Filter by IP address', spellcheck: false, class: 'mono' });
  const head = h('div'), body = h('div'), note = h('div', { class: 'faint' });
  let timer;
  q.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => { st.q = q.value.trim(); load(); }, 250); });

  function drawSeg() {
    clear(seg);
    VIEWS.forEach(([k, label]) => seg.append(h('button', { class: 'seg-btn' + (st.view === k ? ' on' : ''), type: 'button', text: label, 'aria-pressed': String(st.view === k),
      onclick: () => { st.view = k; drawSeg(); load(); } })));
  }
  const dash = (v) => (v == null || v === '' ? '—' : v);
  function recRow(r) {
    const open = (r.open_ports || []).join(', ') || '—';
    const probes = Object.entries(r.provider_probe_result || {}).map(([k, v]) => `${k.replace(/_/g, ' ').toLowerCase()}: ${v.outcome}`).join(' · ') || '—';
    return h('tr', { title: (r.why || []).join(' ') },
      h('td', { class: 'addr', text: r.ip }), h('td', null, word(r.ping_result)),
      h('td', { class: 'mono', text: open }), h('td', { class: 'dim', text: probes }),
      h('td', { class: 'mono dim', text: `${r.duration_ms} ms` }),
      h('td', null, h('b', { class: wordClass(r.final_classification), text: r.classification_label || r.final_classification })),
      h('td', { class: 'dim', text: r.reason_not_shown ? reasonText(r.reason_not_shown) : (r.managed ? 'Shown' : 'Shown') }),
      h('td', { class: 'act' },
        h('button', { class: 'btn small quiet', type: 'button', text: 'Test IP', onclick: () => openTestIp(r.ip, { onAdd }) }),
        onAdd && r.final_classification === 'UNKNOWN_HOST' && r.candidate ? h('button', { class: 'btn small quiet', type: 'button', text: 'Add manually', onclick: () => onAdd(r.ip) }) : null));
  }
  async function load() {
    clear(body);
    let d;
    try { d = await api.get(`/discovery/diagnostics?view=${encodeURIComponent(st.view)}&q=${encodeURIComponent(st.q)}&limit=300`); } catch (e) { body.append(h('div', { class: 'notice error', text: e.message })); return; }
    clear(head);
    if (!d.available) { body.append(h('div', { class: 'faint', text: d.message })); return; }
    const sum = renderScanSummary({ summary: d.summary, networks: d.networks, live: d.live });
    if (sum) head.append(sum);
    note.textContent = `${d.rows_total.toLocaleString()} address${d.rows_total === 1 ? '' : 'es'} in this view${d.rows.length < d.rows_total ? `, first ${d.rows.length} shown` : ''}${d.truncated ? '. Silent addresses of a very large scan are counted, not listed.' : ''}`;
    if (!d.rows.length) { body.append(h('div', { class: 'faint', style: { padding: '10px 0' }, text: st.view === 'unknown' ? 'No unknown candidates in the last scan.' : 'Nothing in this view.' })); return; }
    body.append(h('div', { class: 'table-wrap' }, h('table', { class: 'grid compare' },
      h('thead', null, h('tr', null, ['IP', 'Ping', 'Open ports', 'Provider probes', 'Time', 'Result', 'Why not listed', ''].map((t) => h('th', { text: t })))),
      h('tbody', null, d.rows.map(recRow)))));
  }
  drawSeg();
  const el = h('div', { class: 'records-panel' }, head,
    h('div', { class: 'results-head' }, seg, h('span', { class: 'spacer' }), q,
      h('button', { class: 'btn small quiet', type: 'button', text: 'Refresh', onclick: (e) => busy(e.currentTarget, load) })), note, body);
  return { el, load, setView(v) { st.view = v; drawSeg(); } };
}

// ---- the whole Diagnostics section --------------------------------------------------------------- //
export function createDiagnosticsSection({ onAdd } = {}) {
  const ipInput = h('input', { type: 'text', placeholder: 'IP address, e.g. 192.168.1.122', autocomplete: 'off', spellcheck: false, 'aria-label': 'IP address to test' });
  const testBtn = h('button', { class: 'btn', type: 'button', text: 'Test device', onclick: () => { const v = ipInput.value.trim(); if (v) openTestIp(v, { onAdd }); else ipInput.focus(); } });
  ipInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') testBtn.click(); });
  const records = createRecordsPanel({ onAdd });
  const compare = createComparePanel();
  const el = h('details', { class: 'method advanced diag-section', style: { marginTop: '20px' } },
    h('summary', { text: 'Diagnostics: test an address, compare known devices, last scan records' }),
    h('div', { class: 'method-title', style: { marginTop: '12px' }, text: 'Test IP' }),
    h('div', { class: 'inline-form' }, ipInput, testBtn),
    h('div', { class: 'method-title', style: { marginTop: '20px' }, text: 'Compare known addresses' }), compare.el,
    h('div', { class: 'method-title', style: { marginTop: '20px' }, text: 'Last scan, address by address' }), records.el);
  el.addEventListener('toggle', () => { if (el.open) records.load(); });
  return { el, records, open() { el.open = true; records.load(); } };
}
