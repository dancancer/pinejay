import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { Dialog } from "../Dialog";
import { t } from "../i18n";

const mac = /Mac|iPhone|iPad/.test(navigator.platform);
const TYPING = 'input,textarea,select,[role="alertdialog"],[role="dialog"]:not(.viewer),[role="combobox"],[role="listbox"],[role="menu"],[contenteditable]';
/** 正在打字或开着别的弹窗时，单个字母的快捷键不生效。 */
export const typing = (e: KeyboardEvent) => e.defaultPrevented || e.isComposing || !!(e.target as HTMLElement | null)?.closest?.(TYPING) || !!document.querySelector('[data-slot="dialog-content"],[data-slot="alert-dialog-content"]');

export function ShortcutsDialog({ onClose }: { onClose(): void }) {
  const groups: [string, [string[], string][]][] = [
    [t.keysWall, [
      [["/"], t.searchLabel], [["↑", "↓", "←", "→"], t.keysMove], [["Enter"], t.keysOpen],
      [["X"], t.keysPick], [["S"], t.keysStar], [[t.keysDragKey], t.keysDrag], [[mac ? "⌘ A" : "Ctrl A"], t.keysAll], [["Esc"], t.cancelSelect],
    ]],
    [t.keysViewer, [
      [["←", "→"], t.keysTurn], [["S"], t.keysStar], [["+", "-", "0"], t.keysZoom], [["I"], t.info], [["T"], t.thumbs],
      [["F"], t.fullscreen], [[t.spaceKey], t.autoplay], [["H"], t.barHide], [["R"], t.openRawlab], [["Esc"], t.back],
    ]],
  ];
  return <Dialog title={t.keysTitle} onClose={onClose} wide>
    <div className="keys">{groups.map(([title, rows]) => <section key={title}><h3>{title}</h3><dl>
      {rows.map(([keys, what]) => <div key={what}><dt>{what}</dt><dd>{keys.map(k => <kbd key={k}>{k}</kbd>)}</dd></div>)}
    </dl></section>)}</div>
    <DialogFooter className="mt-3"><Button variant="secondary" onClick={onClose}>{t.done}</Button></DialogFooter>
  </Dialog>;
}

/** 按 ? 打开快捷键说明；设置页的入口发同名事件。 */
export function Shortcuts() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const show = () => setOpen(true);
    const key = (e: KeyboardEvent) => { if (e.key === "?" && !typing(e)) { e.preventDefault(); show(); } };
    addEventListener("keydown", key); addEventListener("show-shortcuts", show);
    return () => { removeEventListener("keydown", key); removeEventListener("show-shortcuts", show); };
  }, []);
  return open ? <ShortcutsDialog onClose={() => setOpen(false)} /> : null;
}
