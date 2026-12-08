import { afterEach, describe, expect, test, vi } from "vitest";

const hasOwnDescriptor = Object.getOwnPropertyDescriptor(Object, "hasOwn");
const originalMediaQueryList = globalThis.MediaQueryList;

afterEach(() => {
  if (hasOwnDescriptor) {
    Object.defineProperty(Object, "hasOwn", hasOwnDescriptor);
  } else {
    delete Object.hasOwn;
  }
  if (originalMediaQueryList) {
    globalThis.MediaQueryList = originalMediaQueryList;
  } else {
    delete globalThis.MediaQueryList;
  }
  vi.resetModules();
});

describe("legacy Safari polyfills", () => {
  test("installs Object.hasOwn when the engine lacks it", async () => {
    delete Object.hasOwn;
    vi.resetModules();

    await import("../../../src/frontend/src/polyfills.js");

    expect(typeof Object.hasOwn).toBe("function");
    expect(Object.hasOwn({ a: 1 }, "a")).toBe(true);
    expect(Object.hasOwn({ a: 1 }, "b")).toBe(false);
    expect(Object.hasOwn(Object.create({ a: 1 }), "a")).toBe(false);
  });

  test("routes MediaQueryList event listeners through the addListener API", async () => {
    const calls = [];
    class FakeMediaQueryList {
      addListener(listener) {
        calls.push(["add", listener]);
      }
      removeListener(listener) {
        calls.push(["remove", listener]);
      }
    }
    globalThis.MediaQueryList = FakeMediaQueryList;
    vi.resetModules();

    await import("../../../src/frontend/src/polyfills.js");

    const query = new FakeMediaQueryList();
    const listener = () => {};
    query.addEventListener("change", listener);
    query.removeEventListener("change", listener);
    expect(calls).toEqual([["add", listener], ["remove", listener]]);
  });
});
