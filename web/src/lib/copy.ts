/** 选中页面里的某个文本节点（比如 <code>），供剪贴板不可用时让用户直接按 Ctrl+C / ⌘C 复制。 */
export function selectElementText(el: HTMLElement | null | undefined): boolean {
  if (!el) return false;
  if ((typeof HTMLInputElement !== "undefined" && el instanceof HTMLInputElement) || (typeof HTMLTextAreaElement !== "undefined" && el instanceof HTMLTextAreaElement)) {
    el.focus();
    el.select();
    return true;
  }
  const sel = typeof window !== "undefined" ? window.getSelection?.() : null;
  if (!sel || typeof document === "undefined" || typeof document.createRange !== "function") return false;
  const range = document.createRange();
  range.selectNodeContents(el);
  sel.removeAllRanges();
  sel.addRange(range);
  return true;
}

/**
 * 共用的文字复制：优先走 navigator.clipboard，非安全上下文（如 http:// 局域网 NAS）
 * 回退到临时 textarea + document.execCommand("copy")；都不行时选中 fallbackEl 文字并返回 false。
 */
export async function copyText(text: string, fallbackEl?: HTMLElement | null): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 某些浏览器在权限受限或非焦点状态会抛错，继续尝试 execCommand 回退
    }
  }
  if (typeof document !== "undefined" && document.body && typeof document.execCommand === "function") {
    const prev = typeof HTMLElement !== "undefined" && document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;
    area.setAttribute("aria-hidden", "true");
    area.style.position = "fixed";
    area.style.top = "0";
    area.style.left = "-9999px";
    area.style.opacity = "0";
    area.style.fontSize = "16px";
    document.body.appendChild(area);
    let ok = false;
    try {
      area.focus({ preventScroll: true });
      area.select();
      area.setSelectionRange(0, text.length);
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    } finally {
      area.remove();
      prev?.focus({ preventScroll: true });
    }
    if (ok) return true;
  }
  selectElementText(fallbackEl);
  return false;
}
