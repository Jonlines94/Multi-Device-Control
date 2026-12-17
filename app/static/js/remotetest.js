import { api } from './api.js';
import { h, clear } from './ui.js';

// REMOTE RESPONSE TEST - interactive. NOTHING is sent unless the person presses the button:
//   "Press RIGHT five times", then "Press LEFT five times". Each press is recorded with the
//   server-side command latency and the browser round trip, so repeated-command reliability
//   (the "works once, then stops" failure) is measured rather than guessed.
const STEPS = [{ key: 'right', label: 'Right', count: 5 }, { key: 'left', label: 'Left', count: 5 }];

export function createRemoteTest({ getDevice }) {
  const body = h('div');
  let results = [];      // {n, key, ok, command_ms, rtt_ms, connection, message}
  let running = false;

  function stepIndex() {
    let left = results.length;
    for (let i = 0; i < STEPS.length; i++) {
      if (left < STEPS[i].count) return { i, done: left };
      left -= STEPS[i].count;
    }
    return { i: STEPS.length, done: 0 };
  }

  async function press(step) {
    const dev = getDevice();
    if (!dev || running) return;
    running = true; draw();
    const n = results.length + 1;
    const t0 = performance.now();
    let data;
    try { data = await api.post(`/remote/${dev.id}/${step.key}`, {}); }
    catch (e) { data = e.data || { ok: false, message: e.message }; data.ok = false; }
    results.push({
      n, key: step.label, ok: !!data.ok, command_ms: data.latency_ms, rtt_ms: Math.round(performance.now() - t0),
      connection: data.timing ? data.timing.connection : null, retried: !!(data.timing && data.timing.retried), message: data.message,
    });
    running = false; draw();
  }

  function stats() {
    const ok = results.filter((r) => r.ok);
    const lat = ok.map((r) => r.command_ms).filter((x) => typeof x === 'number');
    return {
      ok: ok.length, total: results.length,
      min: lat.length ? Math.min(...lat) : null, max: lat.length ? Math.max(...lat) : null,
      avg: lat.length ? Math.round(lat.reduce((a, b) => a + b, 0) / lat.length) : null,
      news: results.filter((r) => r.connection === 'new').length,
    };
  }

  function draw() {
    clear(body);
    const dev = getDevice();
    const { i, done } = stepIndex();
    const finished = i >= STEPS.length;
    body.append(h('div', { class: 'page-note', text: 'Sends nothing by itself. Watch the Apple TV: each press below moves the highlight once.' }));
    if (!dev) { body.append(h('div', { class: 'faint', text: 'Choose an Apple TV first.' })); return; }
    if (!finished) {
      const s = STEPS[i];
      body.append(h('div', { class: 'rtest-pad' },
        h('div', { class: 'dim', text: `Press ${s.label} ${s.count} times below.  ${done} / ${s.count}` }),
        h('button', { class: 'btn primary big', type: 'button', disabled: running, text: s.label, onclick: () => press(s) })));
    } else {
      const st = stats();
      const good = st.ok === st.total;
      body.append(h('div', { class: `result-banner ${good ? 'green' : 'red'}`, text: good ? `All ${st.total} presses succeeded` : `${st.total - st.ok} of ${st.total} presses failed` }),
        h('div', { class: 'timing-line', text: `command latency min ${st.min ?? '–'} · avg ${st.avg ?? '–'} · max ${st.max ?? '–'} ms   ·   new connections during the test: ${st.news}` }));
    }
    if (results.length) {
      body.append(h('div', { class: 'tbl-wrap', style: { marginTop: '12px' } },
        results.map((r) => h('div', { class: 'rtest-row' },
          h('span', { text: String(r.n) }), h('span', { text: r.key }),
          h('span', { class: r.ok ? 'ok' : 'fail', text: r.ok ? 'SUCCESS' : 'FAILED' }),
          h('span', { class: 'faint', text: r.ok
            ? `${r.command_ms ?? '?'} ms  (browser round trip ${r.rtt_ms} ms${r.connection === 'new' ? ' · reconnected' : ''}${r.retried ? ' · retried once' : ''})`
            : r.message })))));
    }
    body.append(h('div', { class: 'toolbar', style: { marginTop: '12px' } },
      h('button', { class: 'btn small quiet', type: 'button', text: results.length ? 'Start over' : 'READY', disabled: !results.length || running, onclick: () => { results = []; draw(); } })));
  }
  draw();
  return { el: h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Remote response test' }), body), reset() { results = []; draw(); }, redraw: draw };
}
