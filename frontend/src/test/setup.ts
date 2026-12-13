import '@testing-library/jest-dom'

// jsdom ships `window.localStorage` / `window.sessionStorage` as empty
// objects rather than real Storage instances — `getItem` / `setItem` / `clear`
// are undefined. Install an in-memory Web Storage implementation so tests
// that touch localStorage behave the way they would in a real browser.
class MemoryStorage implements Storage {
  private store = new Map<string, string>()
  get length(): number {
    return this.store.size
  }
  clear(): void {
    this.store.clear()
  }
  getItem(key: string): string | null {
    return this.store.has(key) ? (this.store.get(key) as string) : null
  }
  key(index: number): string | null {
    return Array.from(this.store.keys())[index] ?? null
  }
  removeItem(key: string): void {
    this.store.delete(key)
  }
  setItem(key: string, value: string): void {
    this.store.set(key, String(value))
  }
}

const needsPolyfill = (storage: unknown): boolean =>
  !storage || typeof (storage as Storage).getItem !== 'function'

if (needsPolyfill(globalThis.localStorage)) {
  const ls = new MemoryStorage()
  Object.defineProperty(globalThis, 'localStorage', { value: ls, configurable: true, writable: true })
  Object.defineProperty(window, 'localStorage', { value: ls, configurable: true, writable: true })
}

if (needsPolyfill(globalThis.sessionStorage)) {
  const ss = new MemoryStorage()
  Object.defineProperty(globalThis, 'sessionStorage', { value: ss, configurable: true, writable: true })
  Object.defineProperty(window, 'sessionStorage', { value: ss, configurable: true, writable: true })
}

// jsdom 30 ships a `URL.createObjectURL` that crashes on real Blobs
// (`Cannot read properties of undefined (reading '_buffer')`). The app only
// needs an opaque blob: URL string, so always stub it in tests.
if (typeof URL.createObjectURL !== 'function' || !String(URL.createObjectURL).includes('blob:mock')) {
  Object.defineProperty(URL, 'createObjectURL', {
    value: () => 'blob:mock',
    configurable: true,
    writable: true,
  })
  Object.defineProperty(URL, 'revokeObjectURL', {
    value: () => {},
    configurable: true,
    writable: true,
  })
}

// jsdom does not implement ResizeObserver, which chart components use to
// track container width. A no-op stub is enough for tests — layout never
// actually changes in jsdom.
if (typeof globalThis.ResizeObserver === 'undefined') {
  class NoopResizeObserver {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  }
  Object.defineProperty(globalThis, 'ResizeObserver', {
    value: NoopResizeObserver,
    configurable: true,
    writable: true,
  })
}

// jsdom exposes these browser methods but reports every invocation as unimplemented.
if (typeof window !== 'undefined') {
  window.scrollTo = () => {}
  window.HTMLMediaElement.prototype.load = () => {}
}
