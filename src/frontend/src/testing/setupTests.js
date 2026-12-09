import "@testing-library/jest-dom/vitest";
import { vi } from "vitest";

// Node 26 exposes an experimental localStorage global that can shadow jsdom's
// storage without implementing the Storage contract. Keep unit tests isolated
// from that runtime difference with a small in-memory fallback.
function createMemoryStorage() {
  const values = new Map();
  return {
    get length() { return values.size; },
    clear: () => values.clear(),
    getItem: (key) => values.has(String(key)) ? values.get(String(key)) : null,
    key: (index) => [...values.keys()][index] ?? null,
    removeItem: (key) => values.delete(String(key)),
    setItem: (key, value) => values.set(String(key), String(value)),
  };
}

for (const name of ["localStorage", "sessionStorage"]) {
  let available = false;
  try {
    available = typeof window[name]?.getItem === "function";
  } catch {
    available = false;
  }
  if (!available) {
    Object.defineProperty(window, name, { configurable: true, value: createMemoryStorage() });
  }
}

HTMLCanvasElement.prototype.getContext = vi.fn(function getContext(type) {
  if (type !== "2d") {
    return null;
  }
  return {
    canvas: this,
    save: vi.fn(),
    restore: vi.fn(),
    scale: vi.fn(),
    rotate: vi.fn(),
    translate: vi.fn(),
    setTransform: vi.fn(),
    resetTransform: vi.fn(),
    clearRect: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    closePath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    bezierCurveTo: vi.fn(),
    quadraticCurveTo: vi.fn(),
    arc: vi.fn(),
    rect: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
    clip: vi.fn(),
    fillText: vi.fn(),
    strokeText: vi.fn(),
    setLineDash: vi.fn(),
    getLineDash: vi.fn(() => []),
    measureText: vi.fn((text) => ({ width: String(text).length * 6 })),
    createLinearGradient: vi.fn(() => ({
      addColorStop: vi.fn(),
    })),
  };
});

global.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

