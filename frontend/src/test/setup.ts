import { configure } from '@testing-library/dom';
import '@testing-library/jest-dom/vitest';

// jsdom has no layout APIs that React Flow (FE-06 graph) needs. Test-only stubs.
if (!('ResizeObserver' in globalThis)) {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
}
if (!('DOMMatrixReadOnly' in globalThis)) {
  globalThis.DOMMatrixReadOnly = class {
    m22 = 1;
    constructor(transform?: string) {
      const scale = transform?.match(/scale\(([\d.]+)\)/)?.[1];
      if (scale) this.m22 = Number(scale);
    }
  } as unknown as typeof DOMMatrixReadOnly;
}

// Allow for slower jsdom rendering when multiple suites share a CPU.
configure({ asyncUtilTimeout: 4000 });
