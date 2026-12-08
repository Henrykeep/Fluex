import { fetchEventSource } from '@microsoft/fetch-event-source';

// AbortSignal.any() only landed in Safari 17.4 and Chromium 116, so combine the
// signals manually on older engines. The derived signal must stay linked for as
// long as the response body may still be consumed; cleanup() detaches the
// listeners once the caller knows it is done with them.
function linkSignals(signals) {
  if (typeof AbortSignal.any === 'function') {
    return { signal: AbortSignal.any(signals), cleanup() {} };
  }
  if (signals.some(signal => signal.aborted)) {
    const controller = new AbortController();
    controller.abort();
    return { signal: controller.signal, cleanup() {} };
  }
  const controller = new AbortController();
  const abort = () => controller.abort();
  const sources = [...signals];
  const cleanup = () => {
    while (sources.length > 0) sources.pop().removeEventListener('abort', abort);
  };
  controller.signal.addEventListener('abort', cleanup, { once: true });
  for (const signal of sources) signal.addEventListener('abort', abort, { once: true });
  return { signal: controller.signal, cleanup };
}

export function createScopedStorage(namespace, storage = window.localStorage) {
  if (!namespace) throw new Error('A workspace storage namespace is required.');
  return {
    getItem: key => storage.getItem(`${namespace}:${key}`),
    setItem: (key, value) => storage.setItem(`${namespace}:${key}`, value),
    removeItem: key => storage.removeItem(`${namespace}:${key}`),
  };
}

export function createBrowserTransport({ baseUrl = '', headers = () => ({}), resourceUrl = path => path } = {}) {
  let scope = new AbortController();
  const address = path => `${baseUrl}${path}`;
  async function request(path, options = {}) {
    const merged = new Headers(await headers());
    new Headers(options.headers).forEach((value, name) => merged.set(name, value));
    const linked = options.signal ? linkSignals([scope.signal, options.signal]) : null;
    try {
      return await fetch(address(path), {
        ...options, headers: merged, credentials: 'same-origin',
        signal: linked ? linked.signal : scope.signal,
      });
    } catch (error) {
      linked?.cleanup();
      throw error;
    }
  }
  function subscribe(path) {
    const controller = new AbortController();
    const linked = linkSignals([scope.signal, controller.signal]);
    const listeners = new Map();
    const connection = {
      readyState: 0,
      onerror: null,
      addEventListener(name, callback) {
        if (!listeners.has(name)) listeners.set(name, new Set());
        listeners.get(name).add(callback);
      },
      close() { connection.readyState = 2; controller.abort(); },
    };
    fetchEventSource(address(path), {
      fetch: (_url, options) => request(path, options),
      signal: linked.signal,
      openWhenHidden: true,
      async onopen(response) {
        if (!response.ok || !response.headers.get('content-type')?.includes('text/event-stream')) {
          connection.readyState = 2;
          throw new Error(`Progress stream rejected: ${response.status}`);
        }
        connection.readyState = 1;
      },
      onmessage(message) {
        for (const callback of listeners.get(message.event || 'message') ?? []) {
          callback({ data: message.data, lastEventId: message.id });
        }
      },
      onclose() {
        if (!controller.signal.aborted) {
          connection.readyState = 2;
          connection.onerror?.(new Error('Progress stream closed before a terminal event.'));
        }
      },
      onerror(error) {
        if (controller.signal.aborted || scope.signal.aborted) throw error;
        connection.onerror?.(error);
        if (connection.readyState === 2) throw error;
        connection.readyState = 0;
      },
    }).catch(error => {
      if (!controller.signal.aborted && !scope.signal.aborted) connection.onerror?.(error);
    }).finally(() => linked.cleanup());
    return connection;
  }
  return { fetch: request, subscribe, CLOSED: 2, resourceUrl: path => resourceUrl(address(path)), dispose: () => {scope.abort(); scope = new AbortController();} };
}
