import { api } from './api.js';
import { h, clear, toast, busy, spinner, confirmDialog, methodLabel, platformBadge, tc } from './ui.js';
import { icon } from './icons.js';
import { state, loadDevices, loadStatus } from './state.js';
import { renderNetCheck } from './netcheck.js';
import { createNetworksPanel, offerBanner } from './networks.js';
import { renderScanSummary, openTestIp, reasonText } from './discdiag.js';

// The shared "find devices" component, used by the first-run wizard and the Discovery page.
// ONE main button, FIND DEVICES: runs every discovery strategy together (Bonjour on this computer's
// network, saved/learned networks scanned with the cross-subnet method, known devices). The person
// never has to know which technique found what. Manual methods remain: ADD BY IP, SCAN IP RANGE.
// It looks for Apple TVs and Google / Android TVs together. Results accumulate in `found`; the owner decides what to do with them via onChange.

const READY = {
  READY: ['green', 'Ready'],
  NEEDS_PAIRING: ['amber', 'Needs pairing'],
  NO_COMPANION: ['amber', 'Port not seen - pair to check'],
  CHECK: ['grey', 'Check device'],
};

export function candidateStatus(c) {
  return READY[c.ready] || ['grey', tc(c.ready || 'Unknown')];
}

// ---- result filtering: the default view shows only NEW (not yet managed) devices ----------------- //
// DISCOVERED (it answered), MANAGED (it is in the fleet), PAIRED (credentials work) and CONNECTED (a
// session is open) are different facts. The one filter here is "already present in the managed fleet".
export const TYPE_FILTERS = [['ALL', 'All'], ['APPLE_TV', 'Apple TV'], ['ANDROID_TV', 'Google TV']];

export function createResultsView({ onChange } = {}) {
  const view = { showManaged: false, type: 'ALL' };
  const box = h('div', { class: 'results-bar' });
  let source = () => [];
  const typed = () => source().filter((c) => view.type === 'ALL' || (c.provider || 'APPLE_TV') === view.type);
  const split = () => {
    const all = typed();
    return { fresh: all.filter((c) => !c.managed), managed: all.filter((c) => c.managed) };
  };
  // what the list should show right now (new ones; plus managed ones when asked)
  const visible = () => { const { fresh, managed } = split(); return view.showManaged ? [...fresh, ...managed] : fresh; };
  function draw() {
    const { fresh, managed } = split();
    clear(box);
    const typeSel = h('div', { class: 'seg', role: 'group', 'aria-label': 'Device type' }, TYPE_FILTERS.map(([k, label]) =>
      h('button', { class: 'seg-btn' + (view.type === k ? ' on' : ''), type: 'button', text: label, 'aria-pressed': String(view.type === k),
        onclick: () => { view.type = k; draw(); if (onChange) onChange(); } })));
    box.append(h('div', { class: 'results-head' },
      h('span', { class: 'new-count' }, h('b', { text: String(fresh.length) }), ` new device${fresh.length === 1 ? '' : 's'}`), typeSel,
      h('span', { class: 'spacer' }),
      managed.length ? h('span', { class: 'faint', text: `${managed.length} already managed` }) : null,
      managed.length ? h('button', { class: 'btn small quiet', type: 'button', text: view.showManaged ? 'Hide managed devices' : 'Show managed devices',
        onclick: () => { view.showManaged = !view.showManaged; draw(); if (onChange) onChange(); } }) : null));
  }
  return { el: box, view, visible, split, bind(fn) { source = fn; draw(); }, redraw: draw };
}

const SRC_LABEL = { mdns: 'Bonjour / mDNS', network_scan: 'Network scan', cached: 'Known device', manual: 'Added by IP' };
export const sourceChips = (c) => h('span', { class: 'src-chips' }, (c.sources || []).map((s) => h('span', { class: 'src-chip', text: SRC_LABEL[s] || s })));

const STRAT_CLASS = { running: 'run', complete: 'ok', error: 'bad', skipped: 'dim', pending: 'dim', cancelled: 'dim' };

export function createFinder({ onChange, onJob, inline = true } = {}) {
  const found = new Map();            // identifier-or-ip -> candidate
  let job = null;                      // running job id
  let stopPoll = false;
  let netPanel = null;
  let lastScan = null;                 // the newest job's `scan` block (live counts, per-network summary)

  const status = h('div', { class: 'finder-status' });
  const results = h('div', { class: 'finder-results' });
  const diagBox = h('div');
  const offerBox = h('div');

  const rv = createResultsView({ onChange: () => { renderResults(); if (onChange) onChange([...found.values()]); } });
  rv.bind(() => [...found.values()]);
  const emitChange = () => { rv.redraw(); if (onChange) onChange([...found.values()]); };

  function merge(list) {
    let added = 0;
    for (const c of list) {
      const key = c.identifier || c.ip;
      const existing = [...found.entries()].find(([, v]) => (v.identifier || v.ip) === key);
      if (existing) found.delete(existing[0]);
      else added += 1;
      found.set(c.ip, c);
    }
    emitChange();
    return added;
  }

  function say(text, kind = 'info') {
    clear(status);
    if (text) status.append(h('div', { class: `notice ${kind}` }, kind === 'busy' ? spinner() : null, kind === 'busy' ? ' ' : null, tc(text)));
  }

  // ------------------------------------------------------------------ jobs -- //
  const bar = (p) => h('span', { class: 'meter sig' }, h('i', { style: { width: `${Math.round(Math.max(0, Math.min(1, p || 0)) * 100)}%` } }));
  const stateWord = (st) => ({ complete: 'Done', done: 'Done', running: 'Scanning', pending: 'Queued', queued: 'Queued', skipped: 'Nothing to do', error: 'Failed', cancelled: 'Cancelled' }[st] || st);
  const stateCls = (st) => ({ complete: 'ok', done: 'ok', running: 'run', error: 'bad' }[st] || '');

  // A slim live scan panel: one signature progress line, one row per strategy, one sub-row per network.
  function jobUi(j, foot) {
    clear(status);
    const running = j.state === 'running';
    const newCount = [...found.values()].filter((c) => !c.managed).length;
    const title = running ? 'Discovering devices' : j.state === 'cancelled' ? 'Discovery cancelled' : j.state === 'error' ? 'Discovery stopped' : 'Discovery finished';
    const rows = [];
    if (j.strategies) {
      for (const s of j.strategies) {
        rows.push(h('div', { class: 'srow' }, h('span', { class: 'nm', text: s.label }),
          h('span', { class: `st ${stateCls(s.state)}` }, s.state === 'complete' ? icon('check', 12) : null, ` ${stateWord(s.state)}`),
          bar(s.progress), h('span', { class: 'dt', text: s.detail || '', title: s.detail || '' }), h('span', { class: 'sec', text: s.seconds != null ? `${s.seconds}s` : '' })));
        (s.networks || []).forEach((n) => rows.push(h('div', { class: 'srow sub' }, h('span', { class: 'nm', text: n.cidr, title: n.name || '' }),
          h('span', { class: `st ${stateCls(n.state)}` }, ` ${stateWord(n.state)}`), bar(n.progress),
          h('span', { class: 'dt', text: n.state === 'queued' ? '' : `${n.found} found${n.note ? ' · ' + n.note : ''}` }),
          h('span', { class: 'sec', text: n.state === 'done' ? `${n.seconds}s` : '' }))));
        if (s.hint) rows.push(h('div', { class: 'srow-hint', text: s.hint }));
      }
    } else {
      rows.push(h('div', { class: 'srow' }, h('span', { class: 'nm', text: j.phase || 'Scanning', title: j.description }),
        h('span', { class: `st ${running ? 'run' : 'ok'}` }, running ? null : icon('check', 12), running ? ' Scanning' : ' Done'), bar((j.percent || 0) / 100),
        h('span', { class: 'dt', text: j.total ? `${j.done} / ${j.total} addresses · ${j.description}` : j.description }), h('span', { class: 'sec', text: `${j.elapsed}s` })));
    }
    const sc = j.scan || null;
    if (sc) lastScan = sc;
    const live = sc && sc.live;
    const liveLine = live && live.total ? h('div', { class: 'scan-live' },
      h('div', { class: 'sl-net' }, h('span', { class: 'faint', text: running ? 'Scanning ' : 'Scanned ' }), h('b', { class: 'mono', text: live.network })),
      h('div', { class: 'sl-count' }, h('b', { text: String(live.checked) }), ` / ${live.total} addresses checked`),
      h('div', { class: 'sl-tallies' },
        h('span', null, 'Apple TV ', h('b', { text: String(live.apple) })), h('span', null, 'Google TV ', h('b', { text: String(live.google) })),
        h('span', null, 'Unknown candidates ', h('b', { text: String(live.unknown) })),
        live.managed ? h('span', { class: 'faint' }, 'Already managed ', h('b', { text: String(live.managed) })) : null),
      running && live.phase ? h('div', { class: 'faint', text: live.phase }) : null) : null;
    const summary = !running && sc ? renderScanSummary(sc) : null;
    if (onJob) onJob(j, sc);
    status.append(h('div', { class: 'scan' + (running ? '' : ' idle') },
      h('div', { class: 'scan-bar' }, h('i', { style: { width: `${running ? j.percent : 100}%` } })),
      h('div', { class: 'scan-head' }, running ? spinner() : null, h('b', { text: title }), h('span', { class: 'faint', text: `${j.elapsed}s` }),
        h('span', { class: 'cnt' }, h('b', { text: String(newCount) }), ` new device${newCount === 1 ? '' : 's'} found`),
        running ? h('button', { class: 'btn small quiet', type: 'button', text: 'Cancel', onclick: cancel }) : null),
      liveLine, h('div', { class: 'scan-rows' }, rows), summary,
      foot ? h('div', { class: `scan-foot ${foot.kind}`, text: foot.text }) : null));
  }

  async function cancel() {
    if (!job) return;
    try { await api.post(`/scan/${job}/cancel`); } catch (e) { /* the poll shows the final state */ }
  }

  async function runJob(path, body, label) {
    clear(diagBox);
    stopPoll = false;
    let start;
    try {
      try { start = await api.post(path, body); } catch (e) {
        if (e.code !== 'CONFIRM_LARGE_SCAN') throw e;
        const x = e.data || {};
        const mins = Math.max(1, Math.round((x.estimate_seconds || 60) / 60));
        const ok = await confirmDialog({ title: 'Large scan', confirmLabel: 'Scan anyway',
          message: `This scans ${(x.hosts || 0).toLocaleString()} addresses, more than the usual ${(x.limit || 1024).toLocaleString()}. It will take about ${mins} minute${mins === 1 ? '' : 's'} and can be cancelled at any time.` });
        if (!ok) return;
        start = await api.post(path, { ...body, confirm_large: true });
      }
    } catch (e) { say(e.message, 'error'); return; }
    job = start.job.id;
    let since = 0;
    jobUi(start.job);
    while (!stopPoll) {
      await new Promise((r) => setTimeout(r, 400));
      let j;
      try { j = (await api.get(`/scan/${job}?since=${since}`)).job; } catch (e) { say(e.message, 'error'); return; }
      if (j.strategies) { merge(j.found); renderResults(); }          // FIND: the full merged list every time
      else { since += j.found.length; if (j.found.length) { merge(j.found); renderResults(); } }
      jobUi(j);
      if (j.state !== 'running') {
        const n = j.found_total;
        const tail = j.state === 'cancelled' ? 'Scan cancelled.' : j.state === 'error' ? (j.message || 'The scan stopped unexpectedly.') : '';
        const none = n === 0 && j.state === 'done' ? (j.strategies ? j.message : noneHelp(label)) : '';
        const c = j.counts;
        const foundTxt = !n ? '' : c ? `${n} device${n === 1 ? '' : 's'} found (${c.new} new, ${c.managed} already managed).` : `${n} device${n === 1 ? '' : 's'} found.`;
        const line = [tail, foundTxt, none].filter(Boolean).join(' ');
        jobUi(j, line ? { text: tc(line), kind: n ? 'ok' : j.state === 'done' ? 'warn' : '' } : null);
        job = null;
        if (netPanel) netPanel.load();
        return;
      }
    }
  }

  function noneHelp(label) {
    return label === 'auto'
      ? 'Nothing answered Bonjour. That is normal when the devices are on another network – use Find devices, Add by IP or Scan IP range instead.'
      : 'No device answered in that range. Check the addresses, or use Add by IP on one known device to see exactly what is blocked.';
  }

  // ------------------------------------------------------------- methods ---- //
  const findBtn = h('button', { class: 'btn primary big', type: 'button', onclick: (e) => busy(e.currentTarget, () => runJob('/find', {}, 'find')) }, icon('discovery', 15), 'Find devices');
  const findBox = h('div', { class: 'find-bar' }, findBtn,
    h('span', { class: 'page-note', text: 'Searches this computer’s own network (Bonjour), every saved network and your known devices – Apple TV and Google TV together. Nothing is added until you choose.' }));

  const autoBtn = h('button', { class: 'btn', type: 'button', text: 'Bonjour only', onclick: (e) => busy(e.currentTarget, () => runJob('/scan/auto', { timeout: 8 }, 'auto')) });

  const ipInput = h('input', { type: 'text', placeholder: 'e.g. 192.168.1.50', inputMode: 'decimal', autocomplete: 'off', 'aria-label': 'Device IP address' });
  ipInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') addByIp(ipBtn); });
  const ipBtn = h('button', { class: 'btn', type: 'button', text: 'Add by IP', onclick: (e) => addByIp(e.currentTarget) });

  async function addByIp(btn) {
    const ip = ipInput.value.trim();
    if (!ip) { ipInput.focus(); return; }
    clear(diagBox); clear(offerBox);
    await busy(btn, async () => {
      say('Checking device…', 'busy');
      try {
        const r = await api.post('/discover/ip', { ip });
        if (r.found) {
          merge(r.devices); renderResults();
          const d = r.devices[0];
          say(`${d.provider === 'ANDROID_TV' ? 'Google TV' : 'Apple TV'} found – ${d.name || d.ip}${d.managed ? ' (already in the fleet)' : ''} (${methodLabel(d.method)})`, 'ok');
          if (r.network_offer) offerBox.append(offerBanner(r.network_offer, { onDone: () => { if (netPanel) netPanel.load(); } }));
        } else {
          say('No Apple TV or Google TV identified at that address', 'warn');
          const idn = r.identification;
          if (idn) diagBox.append(h('div', { class: 'notice warn why-box' },
            h('div', { class: 'why-head', text: `${ip}: ${idn.final_label || 'UNKNOWN HOST'}${idn.reason_not_shown ? ' – ' + reasonText(idn.reason_not_shown) : ''}` }),
            h('ul', { class: 'twhy' }, (idn.why || []).map((t) => h('li', { text: t }))),
            h('div', { class: 'toolbar' }, h('button', { class: 'btn small', type: 'button', text: 'Test IP', onclick: () => openTestIp(ip) }))));
          if (r.diagnostics) diagBox.append(h('div', { class: 'panel flat' }, h('h3', { class: 'section-title', text: `Network check – ${ip}` }), renderNetCheck(r.diagnostics)));
        }
      } catch (e) { say(e.message, 'error'); }
    });
  }

  const rangeInput = h('input', { type: 'text', placeholder: '192.168.1.1 - 192.168.1.254   or   192.168.1.0/24', autocomplete: 'off', spellcheck: false, 'aria-label': 'IP range' });
  const rangeNote = h('div', { class: 'page-note' });
  let previewTimer;
  rangeInput.addEventListener('input', () => {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      const t = rangeInput.value.trim();
      if (!t) { rangeNote.textContent = ''; return; }
      try {
        const p = await api.post('/targets/preview', { target: t });
        rangeNote.textContent = `${p.count.toLocaleString()} address${p.count === 1 ? '' : 'es'} · about ${p.estimate_seconds < 60 ? p.estimate_seconds + ' seconds' : Math.ceil(p.estimate_seconds / 60) + ' minutes'}${p.has_ipv6 ? ' · IPv6 is not scanned' : ''}${p.warning ? ' · ' + p.warning : ''}`;
        rangeNote.className = 'page-note';
      } catch (e) { rangeNote.textContent = e.message; rangeNote.className = 'page-note bad'; }
    }, 300);
  });
  const hintBtn = h('button', { class: 'btn small quiet', type: 'button', text: 'Use this computer’s network', onclick: async () => {
    try {
      const hint = await api.get('/network/hint');
      if (hint.suggested_cidr) { rangeInput.value = hint.suggested_cidr; rangeInput.dispatchEvent(new Event('input')); }
      else toast('Could not work out this computer’s network', 'warn');
    } catch (e) { toast(e.message, 'error'); }
  } });
  const rangeBtn = h('button', { class: 'btn', type: 'button', text: 'Scan IP range', onclick: (e) => {
    const t = rangeInput.value.trim();
    if (!t) { rangeInput.focus(); return; }
    return busy(e.currentTarget, () => runJob('/scan/range', { target: t }, 'range'));
  } });
  rangeInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') rangeBtn.click(); });

  const card = (title, note, ...body) => h('div', { class: 'method' },
    h('div', { class: 'method-title', text: title }), note ? h('div', { class: 'page-note', text: note }) : null, ...body);

  netPanel = createNetworksPanel({ onScan: (n) => runJob('/find', { network_ids: [n.id] }, 'selected'),
    onScanAll: (ids) => runJob('/find', { network_ids: ids }, 'selected') });
  const methods = h('div', { class: 'methods' },
    card('Add by IP', 'Enter the address shown on the device (Apple TV: Settings → Network; Google TV: Settings → Network & Internet). Works across routed networks.',
      h('div', { class: 'inline-form' }, ipInput, ipBtn)),
    card('Scan IP range', 'Checks every address in a range. Works across routed networks. You can cancel at any time.',
      h('div', { class: 'inline-form' }, rangeInput, rangeBtn), h('div', { class: 'range-extra' }, hintBtn), rangeNote));
  const advanced = h('details', { class: 'method advanced' },
    h('summary', { text: 'Discovery networks and other methods' }),
    h('div', { class: 'page-note', style: { margin: '10px 0' }, text: 'Find devices searches these networks. Add the address ranges where the devices live (a building, deck or cabin network); they are remembered.' }),
    netPanel.el,
    h('div', { class: 'method-title', style: { marginTop: '20px' }, text: 'Bonjour only' }),
    h('div', { class: 'page-note', text: 'Listens for Apple TVs announcing themselves on this computer’s own network (about 8 seconds). Included in Find devices already.' }), autoBtn);

  // networks that fleet devices live on but nobody told us to search yet
  (async () => {
    try {
      const s = (await api.get('/networks/suggestions')).suggestions;
      s.forEach((o) => offerBox.append(offerBanner({ ...o, message: `${o.message} (${o.devices.join(', ')})` }, { onDone: () => { if (netPanel) netPanel.load(); } })));
    } catch (e) { /* offers are optional */ }
  })();

  // ------------------------------------------------------------- results --- //
  function renderResults() {
    clear(results);
    if (!inline) return;
    rv.visible().forEach((c) => {
      const [color, label] = candidateStatus(c);
      results.append(h('div', { class: 'found-row' },
        h('span', { class: 'found-name', text: c.name || c.ip }),
        h('span', { class: 'mono faint', text: c.ip }), platformBadge(c.provider),
        h('span', { class: `badge ${c.managed ? 'green' : color}`, text: c.managed ? 'Managed' : label }),
        h('span', { class: 'faint', text: [c.model, methodLabel(c.method)].filter(Boolean).join(' · ') }), sourceChips(c)));
    });
  }

  const directBox = h('div', { class: 'finder' }, h('div', { class: 'sub-title', style: { marginTop: '6px' }, text: 'Or add directly' }), methods, advanced);
  const el = h('div', { class: 'finder' }, findBox, status, offerBox, directBox, diagBox, inline ? rv.el : null, results);
  return {
    el, rv, found, parts: { findBox, status, offerBox, directBox, diagBox }, merge, renderResults, runJob,
    loadNets: () => netPanel.load(), getScan: () => lastScan,
    clearFound() { found.clear(); emitChange(); renderResults(); },
    destroy() { stopPoll = true; if (job) api.post(`/scan/${job}/cancel`).catch(() => {}); },
  };
}

// Add candidates to the fleet in one call. Returns the bulk result.
export async function addCandidates(cands, extra = {}) {
  const group_ids = extra.groupIds || [];
  const items = cands.map((c) => ({
    ip: c.ip, identifier: c.identifier || undefined, provider: c.provider || undefined,
    room_name: (extra.names && extra.names[c.ip]) || c.name || c.ip, group_ids,
    sources: c.sources || undefined,
  }));
  const r = await api.post('/devices/bulk', { items });
  await loadDevices(); loadStatus();
  return r;
}
