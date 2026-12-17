import { api } from './api.js';
import { h, clear, busy, tc } from './ui.js';
import { icon } from './icons.js';
import { deviceById, hasCap } from './state.js';

// RUN HEALTH CHECK: one device, a fixed pipeline, each step PASS / WARNING / FAIL (or N/A when it does not apply).
// It only ORCHESTRATES existing endpoints (network check, connect, a read-only `info` command, connection stats);
// it adds no protocol code. A failed step makes the dependent steps N/A instead of piling on more errors.
export const STEPS = [
  ['reach', 'Network reachability'], ['ident', 'Provider identification'], ['pair', 'Pairing'], ['conn', 'Connection'],
  ['cmd', 'Command response'], ['lat', 'Latency'], ['apps', 'Application capability'], ['text', 'Text-input capability'],
];
export const WORD = { pass: 'Pass', warn: 'Warning', fail: 'Fail', na: 'N/A' };
const COLOR = { pass: 'green', warn: 'amber', fail: 'red', na: 'grey' };
const MAP = { pass: 'pass', fail: 'fail', warn: 'warn', unknown: 'warn', skip: 'na' };

const lines = (...a) => a.flat().filter((x) => x !== null && x !== undefined && x !== '').join('\n');

export async function runHealthCheck(id, { onStart, onStep } = {}) {
  const out = [];
  const done = (key, status, summary, detail = '', ms = null) => {
    const label = STEPS.find((s) => s[0] === key)[1];
    const r = { key, label, status, summary: tc(summary), detail, ms };
    out.push(r); if (onStep) onStep(r, out); return r;
  };
  const begin = (key) => { if (onStart) onStart(key); };
  const d = deviceById(id) || {};
  const na = (key, why) => done(key, 'na', why);

  // 1-3: one network check gives reachability, identity and the pairing level
  begin('reach');
  let diag = null; const t0 = performance.now();
  try { diag = (await api.post(`/diagnostics/${id}/network`)).diagnostics; } catch (e) {
    done('reach', 'fail', 'Could not run the check', e.message);
    ['ident', 'pair', 'conn', 'cmd', 'lat'].forEach((k) => na(k, 'Skipped'));
    return finish();
  }
  const ms = Math.round(performance.now() - t0);
  const chk = (k) => (diag.checks || []).find((c) => c.key === k);
  const techAll = lines((diag.checks || []).map((c) => `${c.label}: ${c.word}${c.detail ? ' - ' + c.detail : ''}`), '', `State: ${diag.state_label || diag.state}`);
  const reach = chk('reachability');
  const reachable = diag.state !== 'unreachable';
  done('reach', reachable ? 'pass' : 'fail', reachable ? 'Reachable' : 'Not reachable', lines(reach && reach.detail, diag.likely_cause), ms);

  begin('ident');
  const ident = chk('identity');
  if (!reachable) na('ident', 'Skipped: device not reachable');
  else if (!ident) done('ident', 'pass', 'Identified', techAll);
  else done('ident', MAP[ident.status] || 'warn', ident.word, lines(ident.detail, '', techAll));

  begin('pair');
  const paired = diag.state === 'paired' || diag.state === 'controllable';
  if (!reachable) na('pair', 'Skipped: device not reachable');
  else if (paired) done('pair', 'pass', 'Paired', 'Control credentials are stored on this computer.');
  else done('pair', 'warn', 'Not paired', lines(diag.likely_cause, (diag.suggestions || []).map((s) => '- ' + s)));

  // 4: connection
  begin('conn');
  let connected = false;
  if (!reachable || !paired) na('conn', !reachable ? 'Skipped: device not reachable' : 'Skipped: pair the device first');
  else {
    const t = performance.now();
    try {
      const r = await api.post(`/devices/${id}/connection/connect`);
      connected = true;
      const v = r.connection || {};
      done('conn', 'pass', 'Connected', lines(`State: ${v.state}`, v.connection_age_s != null && `Connection age: ${v.connection_age_s} s`, `Commands: ${v.commands_ok ?? 0} ok, ${v.commands_failed ?? 0} failed`), Math.round(performance.now() - t));
    } catch (e) {
      const v = (e.data && e.data.connection) || {};
      done('conn', 'fail', e.message || 'Could not connect', lines(e.data && e.data.code && `Code: ${e.data.code}`, v.state && `State: ${v.state}`, v.last_error && `Last error: ${v.last_error}`), Math.round(performance.now() - t));
    }
  }

  // 5: command response (read-only `info`)
  begin('cmd');
  let cmdMs = null;
  if (!connected) na('cmd', 'Skipped: no connection');
  else {
    try {
      const r = (await api.post('/command', { device_ids: [id], command: 'info' })).results[0];
      cmdMs = r.duration_ms;
      done('cmd', r.ok ? 'pass' : 'fail', r.ok ? 'Answered' : r.message, lines(`Command: info (read only)`, `Code: ${r.code}`, r.protocol && `Protocol: ${r.protocol}`, `Time: ${r.duration_ms} ms`), r.duration_ms);
    } catch (e) { done('cmd', 'fail', e.message, ''); }
  }

  // 6: latency
  begin('lat');
  if (cmdMs === null) na('lat', 'Skipped: no command response');
  else {
    let avg = null, last = null, n = 0;
    try { const v = (await api.get(`/devices/${id}/connection`)).connection; avg = v.average_latency_ms; last = v.last_latency_ms; n = v.samples || 0; } catch (e) { /* use the command time */ }
    const val = avg ?? last ?? cmdMs;
    const st = val <= 150 ? 'pass' : val <= 500 ? 'warn' : 'fail';
    done('lat', st, `${val} ms`, lines(`Round trip of the read-only command: ${cmdMs} ms`, last != null && `Last measured: ${last} ms`, avg != null && `Average: ${avg} ms over ${n} samples`, 'Pass up to 150 ms, warning up to 500 ms.'), val);
  }

  // 7-8: capabilities come from the platform's capability model
  begin('apps');
  const capNote = (c) => ((d.capabilities || {})[c] || {}).note || '';
  if (hasCap(d, 'APP_LAUNCH')) done('apps', 'pass', 'Supported', 'Applications can be listed and launched.');
  else na('apps', 'Not available on this platform in this build');
  begin('text');
  if (hasCap(d, 'TEXT_INPUT')) done('text', 'pass', 'Supported', 'Text can be sent to a focused field.');
  else na('text', 'Not supported on this platform');
  return finish();

  function finish() {
    const bad = out.filter((s) => s.status === 'fail'), warn = out.filter((s) => s.status === 'warn');
    return { steps: out, overall: bad.length ? 'fail' : warn.length ? 'warn' : 'pass', failed: bad, warnings: warn, capNote };
  }
}

// One-line result for the operation drawer.
export const healthTask = () => async (id) => {
  const r = await runHealthCheck(id);
  if (r.overall === 'fail') return { status: r.failed.find((s) => s.key === 'reach') ? 'offline' : 'failed', detail: `${r.failed[0].label}: ${r.failed[0].summary}` };
  if (r.overall === 'warn') return { status: 'success', detail: `Warning - ${r.warnings[0].label}: ${r.warnings[0].summary}` };
  return { status: 'success', detail: 'All checks passed' };
};

// The panel used in the device drawer.
export function healthPanel(deviceId) {
  const rows = new Map();
  const list = h('div', { class: 'hc-list' });
  const verdict = h('div', { class: 'hc-verdict' });
  STEPS.forEach(([key, label]) => {
    const dot = h('span', { class: 'dot grey' });
    const word = h('span', { class: 'hc-word grey', text: '' });
    const sum = h('span', { class: 'hc-sum' });
    const det = h('pre', { class: 'hc-detail', hidden: true });
    const tog = h('button', { class: 'hc-row', type: 'button', 'aria-expanded': 'false', disabled: true, onclick: () => {
      const open = det.hidden; det.hidden = !open; tog.setAttribute('aria-expanded', String(open)); tog.classList.toggle('open', open);
    } }, dot, h('span', { class: 'hc-label', text: label }), word, h('span', { class: 'hc-chev' }, icon('down', 12)));
    const line = h('div', { class: 'hc-item' }, tog, sum, det);
    rows.set(key, { dot, word, sum, det, tog });
    list.append(line);
  });
  function reset() {
    rows.forEach((r) => { r.dot.className = 'dot grey'; r.word.textContent = ''; r.sum.textContent = ''; r.det.textContent = ''; r.det.hidden = true; r.tog.disabled = true; r.tog.classList.remove('open'); });
    clear(verdict);
  }
  const btn = h('button', { class: 'btn small', type: 'button', onclick: (e) => busy(e.currentTarget, async () => {
    reset();
    const res = await runHealthCheck(deviceId, {
      onStart: (k) => { const r = rows.get(k); r.dot.className = 'dot amber pulse'; r.word.textContent = '…'; r.word.className = 'hc-word grey'; },
      onStep: (s) => {
        const r = rows.get(s.key), c = COLOR[s.status];
        r.dot.className = `dot ${c}`; r.word.textContent = WORD[s.status]; r.word.className = `hc-word ${c}`;
        r.sum.textContent = s.summary + (s.ms != null && s.key !== 'lat' ? ` · ${s.ms} ms` : '');
        r.det.textContent = s.detail || 'No further technical detail.'; r.tog.disabled = false;
        if (s.status === 'fail' || s.status === 'warn') { r.det.hidden = false; r.tog.classList.add('open'); r.tog.setAttribute('aria-expanded', 'true'); }
      },
    });
    verdict.append(h('span', { class: `hc-v ${COLOR[res.overall]}` }, h('span', { class: `dot ${COLOR[res.overall]}` }), { pass: 'Healthy', warn: 'Working, with warnings', fail: 'Needs attention' }[res.overall]));
  }) }, icon('pulse', 13), 'Run health check');
  return { el: h('div', { class: 'hc' }, h('div', { class: 'hc-head' }, btn, verdict), list), run: () => btn.click() };
}
