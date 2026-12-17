import { describe, expect, it } from "vitest";
import { ApiKeyStore, DEFAULT_API_BASE, resolveApiBase } from "../src/config";

function docWithMeta(content: string | null): Document {
  const doc = document.implementation.createHTMLDocument("t");
  if (content !== null) {
    const meta = doc.createElement("meta");
    meta.name = "anydoc-api-base";
    meta.content = content;
    doc.head.append(meta);
  }
  return doc;
}

describe("resolveApiBase", () => {
  it("defaults to /api", () => {
    expect(resolveApiBase(docWithMeta(null))).toBe(DEFAULT_API_BASE);
    expect(resolveApiBase(docWithMeta(""), "")).toBe("/api");
  });

  it("prefers the meta tag over the build value", () => {
    expect(resolveApiBase(docWithMeta("https://api.example.com/"), "/x")).toBe("https://api.example.com");
  });

  it("uses the build value when the meta tag is empty", () => {
    expect(resolveApiBase(docWithMeta("  "), "http://localhost:8000//")).toBe("http://localhost:8000");
  });

  it("never returns an empty base", () => {
    expect(resolveApiBase(docWithMeta("/"))).toBe("/api");
  });
});

class MemoryStorage implements Storage {
  private data = new Map<string, string>();
  get length(): number {
    return this.data.size;
  }
  clear(): void {
    this.data.clear();
  }
  getItem(key: string): string | null {
    return this.data.get(key) ?? null;
  }
  key(index: number): string | null {
    return [...this.data.keys()][index] ?? null;
  }
  removeItem(key: string): void {
    this.data.delete(key);
  }
  setItem(key: string, value: string): void {
    this.data.set(key, value);
  }
}

class BrokenStorage extends MemoryStorage {
  override getItem(): string | null {
    throw new Error("denied");
  }
  override setItem(): void {
    throw new Error("denied");
  }
}

describe("ApiKeyStore", () => {
  it("stores, trims and clears the key", () => {
    const storage = new MemoryStorage();
    const store = new ApiKeyStore(storage);
    expect(store.get()).toBeNull();
    store.set("  secret-key-0123456789  ");
    expect(store.get()).toBe("secret-key-0123456789");
    expect(new ApiKeyStore(storage).get()).toBe("secret-key-0123456789");
    store.set("");
    expect(store.get()).toBeNull();
    expect(storage.length).toBe(0);
  });

  it("falls back to memory when storage fails", () => {
    const store = new ApiKeyStore(new BrokenStorage());
    store.set("k");
    expect(store.get()).toBe("k");
    const none = new ApiKeyStore(null);
    none.set("m");
    expect(none.get()).toBe("m");
  });
});
