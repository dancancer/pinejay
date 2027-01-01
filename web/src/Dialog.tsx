import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Button } from "@/components/ui/button";
import {
  Dialog as ShadcnDialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { t } from "./i18n";
import type { Album } from "./types";

/** 打开弹窗前记住焦点，关掉后还给原按钮；原按钮不在页面上时落到主区域，不丢到 body。 */
function useRestoreFocus(target?: HTMLElement | null) {
  const [from] = useState<HTMLElement | null>(() => target ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null));
  useEffect(() => () => {
    const restore = () => {
      if (document.querySelector('[data-slot="dialog-content"],[data-slot="alert-dialog-content"]')) return;
      if (from && from !== document.body && from.isConnected) {
        from.focus({ preventScroll: true });
        if (document.activeElement === from) return;
      }
      const fallback = document.querySelector<HTMLElement>(".viewer, main, .welcome");
      fallback?.focus({ preventScroll: true });
    };
    restore();
    queueMicrotask(restore);
  }, [from]);
}

export function Dialog({ title, onClose, children, wide, returnFocus }: { title: string; onClose(): void; children: ReactNode; wide?: boolean; returnFocus?: HTMLElement | null }) {
  useRestoreFocus(returnFocus);
  return (
    <ShadcnDialog open onOpenChange={open => { if (!open) onClose(); }}>
      <DialogContent showCloseButton={false} onCloseAutoFocus={e => e.preventDefault()} className={wide ? "sm:max-w-[560px]" : "sm:max-w-[420px]"}>
        <DialogHeader>
          <DialogTitle className="text-[19px]">{title}</DialogTitle>
        </DialogHeader>
        {children}
      </DialogContent>
    </ShadcnDialog>
  );
}

export function Ask({ title, text, yes, onYes, onNo, returnFocus }: { title: string; text: string; yes: string; onYes(): void; onNo(): void; returnFocus?: HTMLElement | null }) {
  useRestoreFocus(returnFocus);
  const confirmed = useRef(false);
  return (
    <AlertDialog open onOpenChange={open => { if (!open && !confirmed.current) onNo(); }}>
      <AlertDialogContent onCloseAutoFocus={e => e.preventDefault()} className="sm:max-w-[420px]">
        <AlertDialogHeader>
          <AlertDialogTitle className="text-[19px]">{title}</AlertDialogTitle>
          <AlertDialogDescription className="text-[15px] text-foreground">{text}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter className="mt-2">
          <AlertDialogCancel variant="secondary" autoFocus>{t.cancel}</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={() => { confirmed.current = true; onYes(); }}>{yes}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function NameAlbum({ title, value = "", label = t.albumName, description, yes, onYes, onNo, returnFocus }: { title: string; value?: string; label?: string; yes: string; description?: string; onYes(name: string, description?: string): void | Promise<unknown>; onNo(): void; returnFocus?: HTMLElement | null }) {
  const [name, set] = useState(value), [note, setNote] = useState(description), [error, fail] = useState(""), [busy, setBusy] = useState(false);
  // 交回 Promise 的由调用方在成功后关掉弹窗；没存上就留在这里，写的字不丢
  const submit = () => {
    const saving = onYes(name.trim(), note);
    if (!saving) return;
    setBusy(true); fail("");
    saving.catch((e: Error) => { fail(e.message); setBusy(false); });
  };
  return (
    <Dialog title={title} onClose={onNo} returnFocus={returnFocus}>
      <form onSubmit={e => { e.preventDefault(); if (name.trim() && !busy) submit(); }}>
        <Input autoFocus aria-label={label} placeholder={label} value={name} onChange={e => set(e.target.value)} maxLength={200} />
        {description !== undefined && <Input className="mt-3" aria-label={t.albumDescription} placeholder={t.albumDescription} value={note} onChange={e => setNote(e.target.value)} maxLength={5000} />}
        <ErrorMsg>{error}</ErrorMsg>
        <DialogFooter className="mt-5">
          <Button type="button" variant="secondary" onClick={onNo}>{t.cancel}</Button>
          <Button type="submit" disabled={!name.trim() || busy}>{yes}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

export function ChooseAlbum({ albums, onChoose, onNew, onNo }: { albums: Album[]; onChoose(a: Album): void; onNew(): void; onNo(): void }) {
  return (
    <Dialog title={t.addToAlbum} onClose={onNo}>
      <ul className="browse">
        <li><Button variant="ghost" className="w-full min-w-0 justify-start min-h-[42px] px-3 text-primary font-medium" onClick={onNew}>{t.newAlbum}</Button></li>
        {albums.map(a => (
          <li key={a.id}>
            <Button variant="ghost" className="w-full min-w-0 justify-start gap-3 min-h-[42px] px-3 font-normal" title={a.title} onClick={() => onChoose(a)}>
              <span className="min-w-0 flex-1 truncate text-left">{a.title}</span>
              <span className="shrink-0 text-sm text-muted-foreground">{t.count(a.photos)}</span>
            </Button>
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
