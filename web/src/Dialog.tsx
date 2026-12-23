import { useEffect, useRef, useState, type ReactNode } from "react";
import { t } from "./i18n";
import type { Album } from "./types";

/** 用浏览器自带的 dialog：焦点圈定、Esc 关闭、背景不可点都由它负责。 */
export function Dialog({ title, onClose, children, wide }: { title: string; onClose(): void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { const d = ref.current!; if (!d.open) d.showModal(); return () => d.close(); }, []);
  return <dialog ref={ref} className={wide ? "wide" : ""} aria-label={title} onCancel={e => { e.preventDefault(); onClose(); }} onMouseDown={e => { if (e.target === ref.current) onClose(); }}><div className="inner"><h2>{title}</h2>{children}</div></dialog>;
}
export function Ask({ title, text, yes, onYes, onNo }: { title: string; text: string; yes: string; onYes(): void; onNo(): void }) {
  return <Dialog title={title} onClose={onNo}><p>{text}</p><div className="acts end"><button className="btn" autoFocus onClick={onNo}>{t.cancel}</button><button className="btn danger" onClick={onYes}>{yes}</button></div></Dialog>;
}
export function NameAlbum({ title, value = "", label = t.albumName, yes, onYes, onNo }: { title: string; value?: string; label?: string; yes: string; onYes(name: string): void; onNo(): void }) {
  const [name, set] = useState(value);
  return <Dialog title={title} onClose={onNo}><form onSubmit={e => { e.preventDefault(); if (name.trim()) onYes(name.trim()); }}><input className="field" autoFocus aria-label={label} placeholder={label} value={name} onChange={e => set(e.target.value)} maxLength={200} />
    <div className="acts end"><button type="button" className="btn" onClick={onNo}>{t.cancel}</button><button className="btn main" disabled={!name.trim()}>{yes}</button></div></form></Dialog>;
}
export function ChooseAlbum({ albums, onChoose, onNew, onNo }: { albums: Album[]; onChoose(a: Album): void; onNew(): void; onNo(): void }) {
  return <Dialog title={t.addToAlbum} onClose={onNo}><ul className="browse"><li><button className="new" onClick={onNew}>{t.newAlbum}</button></li>{albums.map(a => <li key={a.id}><button onClick={() => onChoose(a)}>{a.title}<span className="soft">{t.count(a.photos)}</span></button></li>)}</ul></Dialog>;
}
