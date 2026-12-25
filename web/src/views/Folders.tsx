import { ChevronRight } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { t } from "../i18n";
import { useLookSpec } from "../looks";
import type { Folder, FolderChild } from "../types";

const FILTER_KEYS = ["camera", "lens", "raw", "from", "to"] as const;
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

/** 切换照片页的时间线 / 文件夹视图，保留筛选条件、去掉 photo 与文件夹内部参数。 */
export function photosViewUrl(mode: "timeline" | "folders", q: URLSearchParams): string {
  if (mode === "folders") return folderUrl(null, "", q);
  const next = new URLSearchParams();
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
              <span>{t.count(f.photos)}</span>
              {f.status === "offline" && <Badge variant="outline" className="border-dashed border-guess text-guess bg-transparent font-normal">{t.st_offline}</Badge>}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** 子文件夹卡片网格：超过 80 个时随滚动分批展开，几百上千个子目录也流畅。 */
export function SubfolderGrid({ items, onOpen }: { items: FolderChild[]; onOpen(dir: string): void }) {
  const FolderCover = useLookSpec().FolderCover;
  const [shown, setShown] = useState(BATCH);
  const sentinel = useRef<HTMLDivElement>(null);
  useEffect(() => { setShown(BATCH); }, [items]);
  useEffect(() => {
    const el = sentinel.current;
    if (!el || shown >= items.length) return;
    const io = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) setShown(n => Math.min(items.length, n + BATCH));
    }, { rootMargin: "600px" });
    io.observe(el);
    return () => io.disconnect();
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
            <span className="meta soft num">{t.count(c.photos)}</span>
          </button>
        </li>
      ))}
    </ul>
    {shown < items.length && <div ref={sentinel} className="folder-more" aria-hidden="true" />}
  </>;
}
