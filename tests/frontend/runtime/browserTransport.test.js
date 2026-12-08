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
    let resolveFetch;
    const fetchMock = vi.fn((url, init) => new Promise((resolve) => {
      resolveFetch = () => resolve({ ok: true, url, init });
    }));
    vi.stubGlobal("fetch", fetchMock);
    const transport = createBrowserTransport();
    const controller = new AbortController();

    const pending = transport.fetch("/api/health", { signal: controller.signal });
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    const { signal } = fetchMock.mock.calls[0][1];
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);

    controller.abort();
    expect(signal.aborted).toBe(true);
    resolveFetch();
    await pending;
  });

  test("aborts a pending request when the transport is disposed", async () => {
    let resolveFetch;
    const fetchMock = vi.fn(() => new Promise((resolve) => {
      resolveFetch = () => resolve({ ok: true });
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
