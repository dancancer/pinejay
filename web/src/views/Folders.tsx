import { ChevronRight, MoreHorizontal } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { api } from "../api";
import { Dialog } from "../Dialog";
import { t } from "../i18n";
import { readHistoryView, saveHistoryView } from "../lib/hooks";
import { size } from "../lib/size";
import { useLookSpec } from "../looks";
import type { Folder, FolderChild, SmallEstimate, Zoom } from "../types";

const FILTER_KEYS = ["media", "camera", "lens", "raw", "edited", "tucked", "from", "to"] as const;
const BATCH = 80;

/** 生成文件夹视图网址，保留筛选条件；dir 走 URLSearchParams 编码，兼容空格、中文与 %。 */
export function folderUrl(folderId?: number | null, dir = "", q?: URLSearchParams): string {
  const next = new URLSearchParams();
  next.set("view", "folders");
  if (folderId) {
    next.set("folder", String(folderId));
    if (dir) next.set("dir", dir);
  }
  if (q) for (const k of FILTER_KEYS) { const v = q.get(k); if (v) next.set(k, v); }
  return `/?${next}`;
}

export type PhotosView = Zoom | "day" | "folders";

/** 照片页在年 / 月 / 日 / 文件夹之间切换，保留筛选条件、去掉 photo 与文件夹内部参数。 */
export function photosViewUrl(mode: PhotosView, q: URLSearchParams): string {
  if (mode === "folders") return folderUrl(null, "", q);
  const next = new URLSearchParams();
  if (mode !== "day") next.set("by", mode);
  for (const k of FILTER_KEYS) { const v = q.get(k); if (v) next.set(k, v); }
  return next.size ? `/?${next}` : "/";
}

export function FolderBreadcrumbs({ folders, active, dir, onOpen }: { folders: Folder[]; active: Folder | null; dir: string; onOpen(folderId: number | null, dir: string): void }) {
  const multi = folders.length > 1;
  const parts = dir ? dir.split("/") : [];
  if (!multi && !active) return null;
  return (
    <nav className="folder-path" aria-label={t.folderPath}>
      {multi && (active
        ? <button type="button" onClick={() => onOpen(null, "")}>{t.allFolders}</button>
        : <span aria-current="page">{t.allFolders}</span>)}
      {active && <>
        {multi && <ChevronRight size={14} aria-hidden="true" />}
        {parts.length > 0
          ? <button type="button" onClick={() => onOpen(multi ? active.id : null, "")}>{active.name}</button>
          : <span aria-current="page">{active.name}</span>}
        {parts.map((part, i) => {
          const target = parts.slice(0, i + 1).join("/");
          const last = i === parts.length - 1;
          return <span key={target} className="inline-flex items-center gap-1.5 min-w-0">
            <ChevronRight size={14} aria-hidden="true" />
            {last
              ? <span aria-current="page" title={part}>{part}</span>
              : <button type="button" title={part} onClick={() => onOpen(active.id, target)}>{part}</button>}
          </span>;
        })}
      </>}
    </nav>
  );
}

/** 多个照片文件夹时的顶层入口，卡片沿用各自主题的相册样式。 */
export function FolderRoots({ folders, onOpen }: { folders: Folder[]; onOpen(folderId: number): void }) {
  const FolderCover = useLookSpec().FolderCover;
  return (
    <ul className="albums folder-grid">
      {folders.map(f => (
        <li key={f.id}>
          <button type="button" onClick={() => onOpen(f.id)}>
            <FolderCover url={f.cover_thumb_url ?? null} name={f.name} />
            <b title={f.name}>{f.name}</b>
            <span className="meta soft num inline-flex items-center gap-2">
              <span>{f.has_videos ? t.items(f.photos) : t.count(f.photos)}</span>
              {f.status === "offline" && <Badge variant="outline" className="border-dashed border-guess text-guess bg-transparent font-normal">{t.st_offline}</Badge>}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** 子文件夹卡片网格：超过 80 个时随滚动分批展开，支持绑定内部滚动容器并在后退时恢复已展开数量。 */
export function SubfolderGrid({ items, onOpen }: { items: FolderChild[]; onOpen(dir: string): void }) {
  const FolderCover = useLookSpec().FolderCover;
  const [shown, setShown] = useState(() => Math.max(BATCH, Number(readHistoryView<number>("folderShown") ?? 0)));
  const sentinel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const el = sentinel.current;
    if (!el || shown >= items.length) return;
    const root = el.closest<HTMLElement>("[data-scroll]");
    const grow = () => setShown(n => {
      const next = Math.min(items.length, n + BATCH);
      if (next !== n) saveHistoryView({ folderShown: next });
      return next;
    });
    const io = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) grow();
    }, { root, rootMargin: "800px 0px" });
    io.observe(el);
    // 拖滚动条直达底部时，哨兵仍留在视口附近则继续补批，不必反复拖拽
    const frame = requestAnimationFrame(() => {
      const top = el.getBoundingClientRect().top;
      const bottom = root ? root.getBoundingClientRect().bottom : innerHeight;
      if (top <= bottom + 800) grow();
    });
    return () => { io.disconnect(); cancelAnimationFrame(frame); };
  }, [shown, items.length]);

  if (!items.length) return null;
  const slice = items.slice(0, shown);
  return <>
    <ul className="albums folder-grid">
      {slice.map(c => (
        <li key={c.dir}>
          <button type="button" onClick={() => onOpen(c.dir)}>
            <FolderCover url={c.cover_thumb_url} name={c.name} />
            <b title={c.name}>{c.name}</b>
            <span className="meta soft num">{c.has_videos ? t.items(c.photos) : t.count(c.photos)}</span>
          </button>
        </li>
      ))}
    </ul>
    {shown < items.length && <div ref={sentinel} className="folder-more" aria-hidden="true" />}
  </>;
}

/** 文件夹页右上角的“…”：给当前这一层（含下级）生成小视频。只给主人。 */
export function FolderSmallAction({ folderId, dir, name }: { folderId: number; dir: string; name: string }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return <>
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button ref={trigger} variant="ghost" size="icon" className="size-9" aria-label={t.folderActions(name)} title={t.moreActions}><MoreHorizontal className="size-4" /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => setOpen(true)}>{t.smallMake}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    {open && <SmallVideoDialog folderId={folderId} dir={dir} onClose={() => setOpen(false)} returnFocus={trigger.current} />}
  </>;
}

/** 选之前先说清：多少个、多长、多大、按这台电脑的速度要多久（测不了就不说）。 */
function SmallVideoDialog({ folderId, dir, onClose, returnFocus }: { folderId: number; dir: string; onClose(): void; returnFocus?: HTMLElement | null }) {
  const [est, setEst] = useState<SmallEstimate | null>(null), [measuring, setMeasuring] = useState(false);
  const [error, fail] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => {
    const stop = new AbortController();
    api.smallEstimate(folderId, dir, false, stop.signal).then(first => {
      setEst(first);
      if (!first.videos || first.selected) return;
      setMeasuring(true);
      return api.smallEstimate(folderId, dir, true, stop.signal).then(full => setEst(full)).finally(() => { if (!stop.signal.aborted) setMeasuring(false); });
    }).catch((e: Error) => { if (!stop.signal.aborted) fail(e.message); });
    return () => stop.abort();
  }, [folderId, dir]);
  const start = async () => {
    setBusy(true);
    try { await api.smallSelect(folderId, dir); onClose(); } catch (e) { fail((e as Error).message); setBusy(false); }
  };
  const nothing = est && !est.videos && !est.done && !est.unread;
  return <Dialog title={t.smallMake} onClose={onClose} returnFocus={returnFocus}>
    <p className="soft">{t.smallMakeHint}</p>
    {est && !nothing && <ul className="grid gap-1 text-[15px] num" aria-live="polite">
      {est.videos > 0 && <li>{t.smallCount(est.videos, t.smallSpan(est.duration))}</li>}
      {est.videos > 0 && <li>{t.smallSpace(size(est.bytes))}</li>}
      {est.videos > 0 && !est.selected && <li className={measuring ? "soft" : undefined}>{measuring ? t.smallMeasuring : est.seconds != null ? t.smallTime(t.smallSpan(est.seconds)) : t.smallNoTime}</li>}
      {est.done > 0 && <li className="soft">{t.smallDone(est.done)}</li>}
      {est.unread > 0 && <li className="soft">{t.smallUnread(est.unread)}</li>}
    </ul>}
    {nothing && <p>{t.smallNothing}</p>}
    {est?.selected && <p>{t.smallAlready}</p>}
    {est && !nothing && !est.selected && <p className="soft small">{t.smallWhere}</p>}
    <ErrorMsg>{error}</ErrorMsg>
    <DialogFooter className="mt-2">
      <Button variant="secondary" onClick={onClose}>{est && (nothing || est.selected) ? t.close : t.cancel}</Button>
      {est && !nothing && !est.selected && <Button disabled={busy} onClick={() => void start()}>{t.smallStart}</Button>}
    </DialogFooter>
  </Dialog>;
}
