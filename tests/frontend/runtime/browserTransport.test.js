import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { createBrowserTransport } from "@workspace/runtime/browserTransport";

const nativeAny = Object.getOwnPropertyDescriptor(AbortSignal, "any");

function removeNativeAny() {
  Object.defineProperty(AbortSignal, "any", { value: undefined, configurable: true, writable: true });
}

function pendingEventStream() {
  return new Response(new ReadableStream(), {
    status: 200,
    headers: { "content-type": "text/event-stream" },
  });
}

beforeEach(() => {
  removeNativeAny();
});

afterEach(() => {
  if (nativeAny) {
    Object.defineProperty(AbortSignal, "any", nativeAny);
  } else {
    delete AbortSignal.any;
  }
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("without AbortSignal.any", () => {
  test("links caller and scope aborts onto a pending request", async () => {
    const fetchMock = vi.fn(async (url) => new Response("ok", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    await transport.fetch("/api/health", { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const { signal } = fetchMock.mock.calls[0][1];
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);

    controller.abort();
    expect(signal.aborted).toBe(true);
  });

  test("aborts a pending request when the transport is disposed", async () => {
    let resolveFetch;
    const fetchMock = vi.fn(() => new Promise((resolve) => {
      resolveFetch = () => resolve(new Response("ok"));
    }));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();

    const pending = transport.fetch("/api/health");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const { signal } = fetchMock.mock.calls[0][1];

    transport.dispose();
    expect(signal.aborted).toBe(true);
    resolveFetch();
    await pending;
  });

  test("subscribes to a progress stream and aborts it on close or dispose", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(pendingEventStream()));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();

    const connection = transport.subscribe("/api/jobs/job-1/events");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    expect(fetchMock.mock.calls[0][0]).toBe("/api/jobs/job-1/events");
    const { signal } = fetchMock.mock.calls[0][1];
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);

    connection.close();
    expect(signal.aborted).toBe(true);

    transport.subscribe("/api/jobs/job-2/events");
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    const disposeSignal = fetchMock.mock.calls[1][1].signal;
    transport.dispose();
    expect(disposeSignal.aborted).toBe(true);
  });

  test("cancels a rejected progress stream response", async () => {
    const cancel = vi.fn();
    const fetchMock = vi.fn(async () => new Response(new ReadableStream({ cancel }), {
      status: 500,
      headers: { "content-type": "text/event-stream" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();

    const connection = transport.subscribe("/api/jobs/job-1/events");
    await vi.waitFor(() => expect(cancel).toHaveBeenCalledOnce());
    connection.close();
    transport.dispose();
  });

  test("starts requests already aborted when the caller signal is aborted", async () => {
    let fetchInit;
    const fetchMock = vi.fn((url, init) => {
      fetchInit = init;
      return new Promise(() => {});
    });
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();
    controller.abort();

    transport.fetch("/api/health", { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    expect(fetchInit.signal.aborted).toBe(true);
  });
});

describe("abort link lifetime", () => {
  test("releases the link once json() consumes the body", async () => {
    const fetchMock = vi.fn(async () => new Response('{"ok":true}', {
      headers: { "content-type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    const response = await transport.fetch("/api/health", { signal: controller.signal });
    const { signal } = fetchMock.mock.calls[0][1];
    await expect(response.json()).resolves.toEqual({ ok: true });

    transport.dispose();
    expect(signal.aborted).toBe(false);
    controller.abort();
    expect(signal.aborted).toBe(false);
  });

  test("releases the link once a streamed body completes", async () => {
    const fetchMock = vi.fn(async () => new Response(new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode("chunk"));
        controller.close();
      },
    })));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    const response = await transport.fetch("/api/agent/chat/stream", { signal: controller.signal });
    const { signal } = fetchMock.mock.calls[0][1];
    const reader = response.body.getReader();
    await reader.read();
    await expect(reader.read()).resolves.toMatchObject({ done: true });

    transport.dispose();
    expect(signal.aborted).toBe(false);
  });

  test("keeps the link while the body is streaming and aborts it", async () => {
    const fetchMock = vi.fn((url, init) => {
      const stream = new ReadableStream({
        start(controller) {
          init.signal.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")));
        },
      });
      return Promise.resolve(new Response(stream));
    });
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    const response = await transport.fetch("/api/agent/chat/stream", { signal: controller.signal });
    const { signal } = fetchMock.mock.calls[0][1];
    const reader = response.body.getReader();
    const pendingRead = reader.read();

    transport.dispose();
    expect(signal.aborted).toBe(true);
    await expect(pendingRead).rejects.toThrow();
  });

  test("releases the link and cancels the body when the reader is canceled", async () => {
    const cancel = vi.fn();
    const fetchMock = vi.fn(async () => new Response(new ReadableStream({ cancel })));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    const response = await transport.fetch("/api/jobs/job-1/events", { signal: controller.signal });
    const { signal } = fetchMock.mock.calls[0][1];
    const reader = response.body.getReader();
    await reader.cancel();

    expect(cancel).toHaveBeenCalledOnce();
    transport.dispose();
    expect(signal.aborted).toBe(false);
  });
});

describe("with native AbortSignal.any", () => {
  test("delegates signal linking to the native implementation", async () => {
    const anySpy = vi.fn((signals) => signals[0]);
    Object.defineProperty(AbortSignal, "any", { value: anySpy, configurable: true, writable: true });
    const fetchMock = vi.fn(() => new Promise(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    transport.fetch("/api/health", { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    expect(anySpy).toHaveBeenCalledOnce();
    expect(fetchMock.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);
  });
});
