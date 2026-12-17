import { api } from './api.js';
import { h, clear, toast, busy, openModal, platformShort } from './ui.js';
import { loadDevices } from './state.js';

// PROVISIONING DIAGNOSTICS. Everything here is measurement. UNKNOWN means "not established", never "failed",
// and a capability only becomes "Hardware tested" when an operator records what they saw on a real television.
const LEVEL = { HARDWARE_TESTED: 'Hardware tested', SIMULATED: 'Simulated', IMPLEMENTED: 'Implemented', UNSUPPORTED: 'Unsupported', UNKNOWN: 'Unknown', LAST_KNOWN: 'Last known' };
const STATE_COLOR = { AVAILABLE: 'green', UNAVAILABLE: 'grey', UNKNOWN: 'amber', PASS: 'green', FAIL: 'red', OPERATOR: 'amber' };
const pretty = (v) => String(v).replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase());
const lvl = (l) => h('span', { class: `lvl lvl-${l}`, text: LEVEL[l] || l });
const word = (s) => ({ AVAILABLE: 'Available', UNAVAILABLE: 'Unavailable', UNKNOWN: 'Unknown', PASS: 'Pass', FAIL: 'Fail', OPERATOR: 'Operator', SKIPPED: 'Skipped' })[s] || s;

export function createProvDiag({ getDevice }) {
  const el = h('div', { class: 'provdiag' });
  let data = null, live = null, matrix = null, appId = 'netflix';
  const dev = () => getDevice();

  async function load() {
    const d = dev();
    clear(el);
    if (!d) { el.append(h('div', { class: 'faint', text: 'Choose a device above.' })); return; }
    try {
      [data, matrix] = await Promise.all([api.get(`/provisioning/diagnostics/${d.id}?app_id=${appId}`), api.get(`/provisioning/matrix/${appId}`)]);
    } catch (e) { el.append(h('div', { class: 'bad', text: e.message })); return; }
    draw();
  }

  function draw() {
    const d = dev();
    clear(el);
    const rows = data.fields.map((f) => {
      let value = f.value || '';
      if (live && f.key === 'text_focus') value = live.text_focus.value;
      if (live && f.key === 'current_app' && live.current_app.available) value = live.current_app.value || 'Not reported';
      return h('tr', null, h('td', { text: f.label }),
        h('td', null, h('span', { class: `dot ${STATE_COLOR[f.state] || 'grey'}` }), ' ', h('b', { class: 'pd-state', text: value && ['text_focus', 'last_state'].includes(f.key) ? pretty(value) : word(f.state) }),
          value && !['text_focus', 'last_state'].includes(f.key) ? h('span', { class: 'faint', text: ` · ${value}` }) : null),
        h('td', null, lvl(f.level)), h('td', { class: 'faint pd-note', text: f.note, title: f.note }));
    });
    el.append(
      h('div', { class: 'toolbar pd-bar' },
        h('span', { class: 'faint', text: 'Application' }), h('select', { 'aria-label': 'Application', onchange: (e) => { appId = e.target.value; load(); } }, h('option', { value: 'netflix', text: 'Netflix (research)' })),
        h('span', { class: 'faint', text: `${d.room_name} · ${platformShort(d.provider)}` }), h('span', { class: 'spacer' })),
      h('div', { class: 'tbl-wrap pd-wrap' }, h('table', { class: 'tbl' }, h('thead', null, h('tr', null, ['Check', 'Result', 'Evidence', 'Detail'].map((t) => h('th', { text: t })))), h('tbody', null, rows))),
      h('div', { class: 'toolbar pd-actions' },
        h('button', { class: 'btn small', type: 'button', text: 'Read live state', onclick: (e) => busy(e.currentTarget, async () => {
          try { live = await api.post(`/provisioning/diagnostics/${d.id}/probe?app_id=${appId}`); draw(); } catch (err) { toast(err.message, 'error', 5000); }
        }) }),
        h('button', { class: 'btn small', type: 'button', text: 'Text input test', onclick: () => textTest(d) }),
        h('button', { class: 'btn small', type: 'button', text: 'Netflix provisioning test', onclick: () => netflixTest(d) }),
        h('button', { class: 'btn small', type: 'button', text: 'Export diagnostic report', onclick: (e) => busy(e.currentTarget, () => exportReport(d)) })),
      h('div', { class: 'faint pd-foot', text: 'Unknown means not established yet. It is not a failure. No e-mail, password or activation code is sent or included.' }),
      matrixTable(), methodsBox());
  }

  function matrixTable() {
    const m = matrix;
    const wrap = h('div', { class: 'panel' }, h('div', { class: 'toolbar' }, h('h3', { class: 'section-title', text: 'Capability matrix', style: { margin: 0 } }), h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', type: 'button', text: 'Record hardware result', onclick: () => evidenceDialog() })),
      h('p', { class: 'faint', style: { margin: '4px 0 8px' }, text: 'Hardware tested appears only after an operator records a real-hardware result. Implemented code is never shown as tested.' }));
    wrap.append(h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl' }, h('thead', null, h('tr', null, [h('th', { text: 'Capability' }), h('th', { text: 'Apple TV' }), h('th', { text: 'Google TV' })])),
      h('tbody', null, m.rows.map((r) => h('tr', null, h('td', { text: r.label }),
        ...['APPLE_TV', 'ANDROID_TV'].map((p) => h('td', { title: `${r[p].note}${r[p].device_model ? ` (${r[p].device_model})` : ''} — ${r[p].source}` }, lvl(r[p].level)))))))));
    return wrap;
  }

  function methodsBox() {
    const box = h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Provisioning methods' }));
    api.get(`/provisioning/methods/${appId}`).then((r) => {
      box.append(h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl' }, h('thead', null, h('tr', null, ['Method', 'Apple TV', 'Google TV'].map((t) => h('th', { text: t })))),
        h('tbody', null, Object.keys(r.methods.APPLE_TV).map((k) => h('tr', null, h('td', { text: k.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase()) }),
          ...['APPLE_TV', 'ANDROID_TV'].map((p) => { const v = r.methods[p][k]; return h('td', { title: v.note }, h('span', { class: `dot ${STATE_COLOR[v.state] || 'grey'}` }), ' ', word(v.state), ' ', lvl(v.evidence)); })))))));
    }).catch(() => {});
    return box;
  }

  async function exportReport(d) {
    try {
      const rep = await api.get(`/provisioning/report/${d.id}?app_id=${appId}`);
      const blob = new Blob([JSON.stringify(rep, null, 2)], { type: 'application/json' });
      const a = h('a', { href: URL.createObjectURL(blob), download: `provisioning-diagnostic-${(d.room_name || 'device').replace(/[^A-Za-z0-9]+/g, '-')}.json` });
      document.body.append(a); a.click(); a.remove();
      toast('Report exported', 'ok');
    } catch (e) { toast(e.message, 'error', 5000); }
  }

  function stepList(steps) {
    return h('div', { class: 'pd-steps' }, steps.map((s) => h('div', { class: 'pd-step' }, h('span', { class: `dot ${STATE_COLOR[s.state] || 'grey'}` }), h('span', { class: 'pd-step-name', text: s.name }),
      h('b', { class: 'pd-step-state', text: word(s.state) }), h('span', { class: 'faint pd-step-detail', text: s.detail || '' }), s.ms !== null && s.ms !== undefined ? h('span', { class: 'faint', text: `${s.ms} ms` }) : null)));
  }

  function textTest(d) {
    let mode = 'native';
    const out = h('div');
    const textName = () => (mode === 'netflix' ? 'NETFLIX TEST' : d.provider === 'ANDROID_TV' ? 'GOOGLE TV TEST' : 'APPLE TV TEST');
    const intro = h('div');
    function drawIntro() {
      clear(intro);
      intro.append(h('p', { style: { marginTop: 0 }, text: mode === 'native'
        ? (d.provider === 'ANDROID_TV' ? 'Open a search field on the television (Google TV search). Then run the test.' : 'Open Search on the Apple TV and leave the cursor in the search field. Then run the test.')
        : 'Open Netflix search on the television and leave the cursor in its field. Then run the test.' }),
      h('p', { class: 'faint', text: `The test types only “${textName()}”. No credentials are involved.` }));
    }
    const run = h('button', { class: 'btn primary', type: 'button', text: 'Run test', onclick: (e) => busy(e.currentTarget, async () => {
      clear(out);
      try {
        const r = await api.post(`/provisioning/text-test/${d.id}`, { mode });
        out.append(stepList(r.steps));
        if (r.awaiting_operator) {
          out.append(h('div', { class: 'prov-cp' }, h('div', { class: 'prov-cp-q', text: r.operator_question }),
            h('div', { class: 'prov-cp-opts' },
              h('button', { class: 'btn small primary', type: 'button', text: `Yes, it shows “${r.test_text}”`, onclick: () => confirm(true) }),
              h('button', { class: 'btn small', type: 'button', text: 'No', onclick: () => confirm(false) }))));
        } else if (r.operator_question || r.note) out.append(h('p', { class: 'faint', text: r.operator_question || r.note }));
      } catch (err) { out.append(h('div', { class: 'bad', text: err.message })); }
    }) });
    async function confirm(seen) {
      try { await api.post(`/provisioning/text-test/${d.id}/confirm`, { mode, seen }); toast(seen ? 'Recorded as hardware tested' : 'Recorded: not seen', seen ? 'ok' : 'warn'); clear(out); load(); }
      catch (err) { toast(err.message, 'error'); }
    }
    const seg = h('div', { class: 'seg' }, ['native', 'netflix'].map((v) => h('button', { class: 'seg-btn' + (v === mode ? ' on' : ''), type: 'button', text: v === 'native' ? 'Native search' : 'Netflix search', onclick: (e) => {
      mode = v; seg.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('on', b === e.currentTarget)); clear(out); drawIntro();
    } })));
    drawIntro();
    const m = openModal({ title: 'Text input test', name: d.room_name, sub: platformShort(d.provider), wide: true,
      body: [seg, h('p', { class: 'faint', text: 'Run the native test first. The Netflix test unlocks after the native result has been confirmed on the television.' }), intro, out],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() }), run] });
  }

  function netflixTest(d) {
    const out = h('div');
    const start = h('button', { class: 'btn primary', type: 'button', text: 'Run test', onclick: (e) => busy(e.currentTarget, async () => {
      clear(out);
      try {
        const r = await api.post(`/provisioning/netflix-test/${d.id}`);
        out.append(stepList(r.stages));
        if (r.awaiting_operator) {
          out.append(h('div', { class: 'prov-cp' }, h('div', { class: 'prov-cp-q', text: 'Look at the television. What is Netflix showing?' }),
            h('div', { class: 'prov-cp-opts' }, r.screen_options.map((o) => h('button', { class: 'btn small', type: 'button', text: o, onclick: async () => {
              try { await api.post(`/provisioning/netflix-test/${d.id}/observe`, { screen: o }); toast(`Recorded: ${o.toLowerCase()}`, 'ok'); } catch (err) { toast(err.message, 'error'); }
            } })))));
        }
      } catch (err) { out.append(h('div', { class: 'bad', text: err.message })); }
    }) });
    const m = openModal({ title: 'Netflix provisioning test', name: d.room_name, sub: platformShort(d.provider), wide: true,
      body: [h('p', { style: { marginTop: 0 }, text: 'Connects, launches Netflix, and reports what the device can and cannot tell the controller. No e-mail or password is transmitted.' }), out],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() }), start] });
  }

  function evidenceDialog() {
    const d = dev();
    const prov = h('select', { 'aria-label': 'Platform' }, [['APPLE_TV', 'Apple TV'], ['ANDROID_TV', 'Google TV']].map(([v, t]) => h('option', { value: v, text: t, selected: d && d.provider === v })));
    const feat = h('select', { 'aria-label': 'Capability' }, matrix.rows.map((r) => h('option', { value: r.feature, text: r.label })));
    const level = h('select', { 'aria-label': 'Result' }, [['HARDWARE_TESTED', 'Works (hardware tested)'], ['UNSUPPORTED', 'Does not work (unsupported)'], ['UNKNOWN', 'Reset to unknown']].map(([v, t]) => h('option', { value: v, text: t })));
    const note = h('input', { type: 'text', maxLength: 300, placeholder: 'What you saw on the television', 'aria-label': 'Note' });
    const save = h('button', { class: 'btn primary', type: 'button', text: 'Record', onclick: (e) => busy(e.currentTarget, async () => {
      const row = matrix.rows.find((r) => r.feature === feat.value);
      try {
        await api.post('/provisioning/evidence', { provider: prov.value, feature: feat.value, level: level.value, note: note.value.trim(), app_id: row && row.app_specific ? appId : '*', device_model: (d && d.model) || '' });
        toast('Recorded', 'ok'); m.close(); load();
      } catch (err) { toast(err.message, 'error', 5000); }
    }) });
    const f = (label, ctl) => h('div', { class: 'field' }, h('label', { text: label }), ctl);
    const m = openModal({ title: 'Record hardware result', body: [h('p', { class: 'faint', style: { marginTop: 0 }, text: 'Only record what you observed on a real television.' }), f('Platform', prov), f('Capability', feat), f('Result', level), f('Note (required)', note)],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), save] });
  }

  return { el, load, reset() { data = null; live = null; clear(el); } };
}
