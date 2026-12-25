import { afterEach, describe, expect, it, vi } from "vitest";
import { copyText } from "./copy";

describe("copyText", () => {
  const origNavigator = Object.getOwnPropertyDescriptor(globalThis, "navigator");
  const origDocument = Object.getOwnPropertyDescriptor(globalThis, "document");
  const origWindow = Object.getOwnPropertyDescriptor(globalThis, "window");

  const restore = (name: "navigator" | "document" | "window", desc: PropertyDescriptor | undefined) => {
    if (desc) Object.defineProperty(globalThis, name, desc);
    else delete (globalThis as Record<string, unknown>)[name];
  };

  afterEach(() => {
    restore("navigator", origNavigator);
    restore("document", origDocument);
    restore("window", origWindow);
    vi.restoreAllMocks();
  });

  function installFakeDom(execResult: boolean) {
    let appended = 0;
    let removed = 0;
    let copiedText = "";
    let selectedNode: unknown = null;
    const fakeDocument = {
      activeElement: null,
      body: {
        appendChild: (el: { value: string }) => { appended++; copiedText = el.value; },
      },
      createElement: () => ({
        value: "",
        readOnly: false,
        style: {},
        setAttribute: () => undefined,
        focus: () => undefined,
        select: () => undefined,
        setSelectionRange: () => undefined,
        remove: () => { removed++; },
      }),
      execCommand: vi.fn(() => execResult),
      createRange: () => ({
        selectNodeContents: (el: unknown) => { selectedNode = el; },
      }),
    };
    const removeAllRanges = vi.fn();
    const addRange = vi.fn();
    const fakeWindow = {
      getSelection: () => ({ removeAllRanges, addRange }),
    };
    Object.defineProperty(globalThis, "document", { configurable: true, value: fakeDocument });
    Object.defineProperty(globalThis, "window", { configurable: true, value: fakeWindow });
    return { fakeDocument, removeAllRanges, addRange, state: () => ({ appended, removed, copiedText, selectedNode }) };
  }

  it("uses navigator.clipboard.writeText when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText } } });
    expect(await copyText("http://192.168.1.9/s/abc")).toBe(true);
    expect(writeText).toHaveBeenCalledWith("http://192.168.1.9/s/abc");
  });

  it("falls back to execCommand when navigator.clipboard is missing (http LAN)", async () => {
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
    const dom = installFakeDom(true);
    expect(await copyText("http://192.168.1.9/s/lan")).toBe(true);
    expect(dom.fakeDocument.execCommand).toHaveBeenCalledWith("copy");
    expect(dom.state()).toMatchObject({ appended: 1, removed: 1, copiedText: "http://192.168.1.9/s/lan" });
  });

  it("falls back to execCommand when navigator.clipboard.writeText rejects", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText } } });
    const dom = installFakeDom(true);
    expect(await copyText("secret-token")).toBe(true);
    expect(dom.fakeDocument.execCommand).toHaveBeenCalledWith("copy");
  });

  it("selects fallback element text and returns false when both methods fail", async () => {
    Object.defineProperty(globalThis, "navigator", { configurable: true, value: {} });
    const dom = installFakeDom(false);
    const fakeCode = { tagName: "CODE" } as unknown as HTMLElement;
    expect(await copyText("http://192.168.1.9/s/manual", fakeCode)).toBe(false);
    expect(dom.removeAllRanges).toHaveBeenCalledTimes(1);
    expect(dom.addRange).toHaveBeenCalledTimes(1);
    expect(dom.state().selectedNode).toBe(fakeCode);
  });
});
