import { useRef, useState, type ReactNode } from "react";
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

export function Dialog({ title, onClose, children, wide }: { title: string; onClose(): void; children: ReactNode; wide?: boolean }) {
  return (
    <ShadcnDialog open onOpenChange={open => { if (!open) onClose(); }}>
      <DialogContent showCloseButton={false} className={wide ? "sm:max-w-[560px]" : "sm:max-w-[420px]"}>
        <DialogHeader>
          <DialogTitle className="text-[19px]">{title}</DialogTitle>
        </DialogHeader>
        {children}
      </DialogContent>
    </ShadcnDialog>
  );
}

export function Ask({ title, text, yes, onYes, onNo }: { title: string; text: string; yes: string; onYes(): void; onNo(): void }) {
  const confirmed = useRef(false);
  return (
    <AlertDialog open onOpenChange={open => { if (!open && !confirmed.current) onNo(); }}>
      <AlertDialogContent className="sm:max-w-[420px]">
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

export function NameAlbum({ title, value = "", label = t.albumName, yes, onYes, onNo }: { title: string; value?: string; label?: string; yes: string; onYes(name: string): void; onNo(): void }) {
  const [name, set] = useState(value);
  return (
    <Dialog title={title} onClose={onNo}>
      <form onSubmit={e => { e.preventDefault(); if (name.trim()) onYes(name.trim()); }}>
        <Input autoFocus aria-label={label} placeholder={label} value={name} onChange={e => set(e.target.value)} maxLength={200} />
        <DialogFooter className="mt-5">
          <Button type="button" variant="secondary" onClick={onNo}>{t.cancel}</Button>
          <Button type="submit" disabled={!name.trim()}>{yes}</Button>
        </DialogFooter>
      </form>
    </Dialog>
  );
}

export function ChooseAlbum({ albums, onChoose, onNew, onNo }: { albums: Album[]; onChoose(a: Album): void; onNew(): void; onNo(): void }) {
  return (
    <Dialog title={t.addToAlbum} onClose={onNo}>
      <ul className="browse">
        <li><Button variant="ghost" className="w-full justify-start min-h-[42px] px-3 text-primary font-medium" onClick={onNew}>{t.newAlbum}</Button></li>
        {albums.map(a => (
          <li key={a.id}>
            <Button variant="ghost" className="w-full justify-start min-h-[42px] px-3 font-normal" onClick={() => onChoose(a)}>
              <span>{a.title}</span>
              <span className="ml-auto text-sm text-muted-foreground">{t.count(a.photos)}</span>
            </Button>
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
