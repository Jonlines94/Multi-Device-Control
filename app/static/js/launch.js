import { api } from './api.js';
import { toast } from './ui.js';
import { roomName } from './state.js';

// Launch an application (by bundle id) on one or several devices. The server reports per-device results.
export async function launchApp(ids, bundleId, label) {
  if (!ids.length) { toast('Select a device first', 'warn'); return null; }
  try {
    const data = await api.post('/command', { device_ids: ids, command: 'launch_app', params: { bundle_id: bundleId } });
    const s = data.summary;
    if (s.succeeded === s.total) toast(`${label || bundleId} launched on ${ids.length === 1 ? (roomName(ids[0]) || '1 device') : `${s.succeeded} devices`}`, 'ok');
    else {
      const bad = data.results.find((r) => !r.ok);
      toast(`${label || bundleId}: ${s.succeeded} of ${s.total} launched${bad ? ' – ' + bad.message : ''}`, 'warn', 5200);
    }
    return data;
  } catch (e) { toast(e.message, 'error'); return null; }
}
