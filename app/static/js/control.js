import { h, clear, busy } from './ui.js';
import { state, on, hasCap, deviceById } from './state.js';
import { shell } from './shell.js';
import { createRemote } from './remote.js';
import { createTextPanel } from './textinput.js';
import { createTargets } from './targets.js';
import { runOperation, launchTask } from './operations.js';

// CONTROL: one remote, one or many devices (Apple TV and Google TV), concurrent, per-device results.
export const controlPage = {
  id: 'control', label: 'Control',
  render(root) {
    shell.setPage({ title: 'Control' });
    this.targets = createTargets({ title: 'Devices' });
    this.remote = createRemote({ getTargets: () => [...state.selection], showHeader: true });
    this.text = createTextPanel({ getTargets: () => [...state.selection] });
    this.note = h('div', { class: 'page-note', style: { textAlign: 'center', maxWidth: '330px', margin: '0 auto' } });
    this.apps = h('div', { class: 'rapps' });
    const upd = () => {
      const n = state.selection.size;
      shell.setMeta(n ? `${n} selected` : 'Select a device');
      this.note.textContent = n === 0 ? 'Select one or more devices on the left.' : n === 1 ? '' : `Every key is sent to all ${n} devices at the same time. A failure on one never stops the others.`;
      this.remote.resetPower();
      this.text.refresh();
      this.drawApps();
      if (this.remote.retarget) { clearTimeout(this.rt); this.rt = setTimeout(() => this.remote.retarget(), 250); }
    };
    root.append(h('div', { class: 'ctl' }, this.targets.el,
      h('div', { class: 'stage' }, this.remote.el, this.note, this.text.el, this.apps)));
    upd();
    this.offs = [on('selection', upd), on('favourites', () => this.drawApps()), on('devices', () => { this.remote.redrawHeader(); this.drawApps(); })];
  },
  drawApps() {
    clear(this.apps);
    const ds = [...state.selection].map(deviceById).filter(Boolean);
    this.apps.classList.toggle('hidden', !ds.length);
    if (!ds.length) return;
    const can = ds.some((d) => hasCap(d, 'APP_LAUNCH'));
    this.apps.append(h('h3', { text: 'Applications' }));
    if (!can) { this.apps.append(h('div', { class: 'faint', text: 'Application launch is not available on this platform in this build.' })); return; }
    if (!state.favourites.length) { this.apps.append(h('div', { class: 'faint', text: 'No favourite applications yet. Add some under Applications.' })); return; }
    this.apps.append(h('div', { class: 'app-chips' }, state.favourites.map((f) => h('button', { class: 'btn', type: 'button', text: f.name,
      onclick: () => runOperation({ title: `Launch ${f.name}`, sub: `${state.selection.size} device${state.selection.size === 1 ? '' : 's'}`, ids: [...state.selection], task: launchTask(f) }) }))));
  },
  cleanup() { this.targets.destroy(); this.remote.destroy(); this.text.destroy(); (this.offs || []).forEach((f) => f()); },
};
