// Thin client for the local Destiny API. Credentials never pass through here:
// the server never returns them and the browser never sends them.
export class ApiError extends Error {
  constructor(message, code, status) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function call(method, path, body) {
  let res;
  try {
    res = await fetch('/api' + path, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-ATVFC-Request': '1' },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: 'no-store',
    });
  } catch (e) {
    throw new ApiError('Server not reachable', 'UNREACHABLE', 0);
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON error body */ }
  if (!res.ok || (data && data.ok === false)) {
    const err = new ApiError((data && data.message) || 'Request failed', (data && data.code) || 'ERROR', res.status);
    err.data = data;   // the full JSON body, e.g. timing of a failed remote press
    throw err;
  }
  return data;
}

export const api = {
  get: (p) => call('GET', p),
  post: (p, b) => call('POST', p, b === undefined ? {} : b),
  put: (p, b) => call('PUT', p, b),
  patch: (p, b) => call('PATCH', p, b),
  del: (p) => call('DELETE', p),
};
