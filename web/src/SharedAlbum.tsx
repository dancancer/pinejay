import { ChevronLeft, ChevronRight, Download, Film, Play, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Toaster } from "@/components/ui/sonner";
import { lang, t } from "./i18n";
import { layoutFlat, ratio } from "./lib/layout";
import { duration, size } from "./lib/size";
import { readLook } from "./lib/theme";
import type { SharedAlbumInfo, SharedDownload, SharedPhoto, SharedPhotoPage } from "./types";

const USE_SMALL = typeof matchMedia === "function" && matchMedia("(max-width: 760px) and (orientation: portrait)").matches;
const darkQuery = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;

async function fetchJson<T>(url: string, signal?: AbortSignal): Promise<{ ok: boolean; status: number; data: T | null }> {
  const res = await fetch(url, { credentials: "same-origin", signal, headers: { "Accept-Language": lang } });
  const data = await res.json().catch(() => null);
  return { ok: res.ok, status: res.status, data };
}

function downloadLabel(d: SharedDownload): string {
  if (d.kind === "edited") return t.downloadEdited;
  const ext = d.ext.toUpperCase();
  if (d.kind === "raw") return `RAW (${ext})`;
  if (d.kind === "jpeg") return "JPEG";
  if (d.kind === "video") return `${t.video} (${ext})`;
  return ext || d.kind.toUpperCase();
}

async function triggerDownload(d: SharedDownload) {
  try {
    const r = await fetch(d.url, { method: "HEAD", credentials: "same-origin" });
    if (!r.ok) {
      toast.error(r.status === 503 ? t.downloadOffline : t.downloadFailed);
      return;
    }
    const a = document.createElement("a");
    a.href = d.url;
    a.setAttribute("download", "");
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch {
    toast.error(t.downloadFailed);
  }
}

function ensureMeta(name: string, content: string) {
  let el = document.head.querySelector<HTMLMetaElement>(`meta[name="${name}"]`);
  if (!el) {
    el = document.createElement("meta");
    el.name = name;
    document.head.appendChild(el);
  }
  el.content = content;
}

/** 公开分享相册页（/s/<token>）：使用当前主题默认浅色并跟随系统深浅，不加载主应用与登录逻辑。 */
export function SharedAlbum({ token }: { token: string | null }) {
  const [dark, setDark] = useState(() => darkQuery?.matches ?? false);
  const [info, setInfo] = useState<SharedAlbumInfo | null>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "invalid" | "error">(() => token ? "loading" : "invalid");
  const [photos, setPhotos] = useState<SharedPhoto[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [openIdx, setOpenIdx] = useState<number | null>(null);
  const [gridW, setGridW] = useState(0);
  const gridRef = useRef<HTMLDivElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    ensureMeta("robots", "noindex, nofollow");
    ensureMeta("referrer", "no-referrer");
    if (!darkQuery) return;
    const on = () => setDark(darkQuery.matches);
    darkQuery.addEventListener("change", on);
    return () => darkQuery.removeEventListener("change", on);
  }, []);

  const themeNow = dark ? "dark" : "light";
  const look = useMemo(() => readLook(), []);
  document.documentElement.dataset.look = look;
  document.documentElement.dataset.theme = themeNow;
  document.documentElement.dataset.palette = "jay";

  useEffect(() => {
    if (!token) { setStatus("invalid"); return; }
    const stop = new AbortController();
    setStatus("loading");
    setPhotos([]);
    setCursor(null);
    void Promise.all([
      fetchJson<SharedAlbumInfo>(`/api/v1/shared/${encodeURIComponent(token)}`, stop.signal),
      fetchJson<SharedPhotoPage>(`/api/v1/shared/${encodeURIComponent(token)}/photos?limit=120`, stop.signal),
    ]).then(([a, b]) => {
      if (stop.signal.aborted) return;
      if (a.status === 404 || b.status === 404) { setStatus("invalid"); return; }
      if (!a.ok || !b.ok || !a.data || !b.data) { setStatus("error"); return; }
      setInfo(a.data);
      setPhotos(b.data.photos);
      setCursor(b.data.next_cursor);
      setStatus("ready");
      document.title = `${a.data.title} · RawLab Photos`;
    }, () => {
      if (!stop.signal.aborted) setStatus("error");
    });
    return () => stop.abort();
  }, [token]);

  const loadMore = useCallback(async () => {
    if (!token || !cursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const r = await fetchJson<SharedPhotoPage>(`/api/v1/shared/${encodeURIComponent(token)}/photos?limit=120&cursor=${encodeURIComponent(cursor)}`);
      if (r.status === 404) { setStatus("invalid"); return; }
      if (r.ok && r.data) {
        setPhotos(prev => [...prev, ...r.data!.photos]);
        setCursor(r.data.next_cursor);
      }
    } finally {
      setLoadingMore(false);
    }
  }, [token, cursor, loadingMore]);

  useEffect(() => {
    const el = gridRef.current;
    if (!el) return;
    const measure = () => setGridW(Math.floor(el.clientWidth));
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [status]);

  useEffect(() => {
    const el = sentinelRef.current;
    if (!el || !cursor) return;
    const io = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) void loadMore();
    }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [cursor, loadMore]);

  // 接近翻到已加载的末尾时自动补拉下一页
  useEffect(() => {
    if (openIdx !== null && cursor && openIdx >= photos.length - 8) void loadMore();
  }, [openIdx, cursor, photos.length, loadMore]);

  const metrics = useMemo(() => ({
    width: gridW,
    row: gridW < 560 ? 116 : gridW < 960 ? 186 : 216,
    gap: gridW < 560 ? 3 : 6,
    head: 0,
    space: 0,
  }), [gridW]);

  const laid = useMemo(() => (gridW && photos.length ? layoutFlat(photos, metrics) : { blocks: [], height: 0 }), [gridW, photos, metrics]);

  if (status === "invalid") {
    return <>
      <div className="welcome outline-none" tabIndex={-1}>
        <img src="/icon-256.png" width={88} height={88} alt="" />
        <h1>{t.shareInvalid}</h1>
      </div>
      <Toaster theme={themeNow} position="bottom-center" />
    </>;
  }

  if (status === "error") {
    return <>
      <div className="welcome outline-none" tabIndex={-1}>
        <img src="/icon-256.png" width={88} height={88} alt="" />
        <h1>{t.loadFailed}</h1>
        <Button variant="secondary" onClick={() => location.reload()}>{t.retry}</Button>
      </div>
      <Toaster theme={themeNow} position="bottom-center" />
    </>;
  }

  return <>
    <div className="shared-shell">
      <div className="shared-page">
        <header className="shared-head">
          <div className="shared-brand">
            <img src="/icon-64.png" width={28} height={28} alt="" />
            <span className="soft small">{t.shareFromApp}</span>
          </div>
          {info && <div className="shared-title-row">
            <h1>{info.title}</h1>
            <span className="soft num">{t.count(info.photos)}</span>
          </div>}
        </header>
        {status === "ready" && !photos.length && <div className="empty py-16"><h2>{t.shareEmpty}</h2></div>}
        <div ref={gridRef} className="wall shared-wall" style={{ height: laid.height }} role="group" aria-label={info?.title ?? t.photos}>
          {laid.blocks.map(b => {
            if (b.kind !== "row") return null;
            let left = b.left;
            return photos.slice(b.start, b.end).map((p, off) => {
              const idx = b.start + off;
              const w = ratio(p) * b.height;
              const x = left;
              left += w + metrics.gap;
              const src = USE_SMALL ? (p.small_url ?? p.thumb_url) : (p.thumb_url ?? p.small_url);
              const vdur = p.is_video ? duration(p.video?.duration ?? null) : "";
              return <div key={p.id} className="tile" style={{ transform: `translate(${x.toFixed(2)}px,${b.top.toFixed(2)}px)`, width: w, height: b.height, ...(p.color && { backgroundColor: p.color }) }}>
                <button type="button" className="open" aria-label={`${p.date} ${idx + 1}`} onClick={() => setOpenIdx(idx)}>
                  {src ? <img src={src} alt="" loading="lazy" decoding="async" draggable={false} /> : null}
                </button>
                {p.is_video && <span className={vdur ? "many" : "many vmark"} aria-hidden="true">{vdur || <Play size={11} fill="currentColor" strokeWidth={0} />}</span>}
              </div>;
            });
          })}
        </div>
        {cursor && <div ref={sentinelRef} className="h-6" aria-hidden="true" />}
      </div>
    </div>
    {openIdx !== null && photos[openIdx] && (
      <SharedLightbox
        photos={photos}
        index={openIdx}
        allowDownload={!!info?.allow_download}
        allowVideo={Boolean(info?.allow_video || info?.allow_download)}
        onMove={setOpenIdx}
        onClose={() => setOpenIdx(null)}
      />
    )}
    <Toaster theme={themeNow} position="bottom-center" />
  </>;
}

function SharedLightbox({ photos, index, allowDownload, allowVideo, onMove, onClose }: {
  photos: SharedPhoto[]; index: number; allowDownload: boolean; allowVideo: boolean; onMove(i: number): void; onClose(): void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const videoEl = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [playFailed, setPlayFailed] = useState(false);
  const [partIdx, setPartIdx] = useState(0);
  const p = photos[index]!;
  const vid = p.is_video ? (p.video ?? null) : null;
  const videoBlocked = Boolean(vid && (vid.blocked || !allowVideo));
  const playParts = vid && !videoBlocked ? (vid.playable && vid.parts.length > 0 ? vid.parts : (vid.original?.parts ?? [])) : [];
  const activePart = vid && !videoBlocked && playing && !playFailed ? playParts[partIdx] ?? null : null;
  const videoNotice = !vid ? null
    : videoBlocked ? t.shareVideoBlocked
    : vid.status === "pending" ? t.videoPending
    : vid.status === "failed" ? t.videoFailed
    : (playFailed || playParts.length === 0) ? t.videoNotPlayable
    : null;

  useEffect(() => {
    setPlaying(false);
    setPlayFailed(false);
    setPartIdx(0);
    for (const n of [photos[index + 1], photos[index - 1]]) {
      if (n?.preview_url && !n.is_video) new Image().src = n.preview_url;
    }
  }, [index, photos]);

  useEffect(() => {
    const v = videoEl.current;
    return () => { if (v) { v.pause(); v.removeAttribute("src"); v.load(); } };
  }, [index, partIdx, playing]);

  useEffect(() => {
    box.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); onClose(); }
      else if (e.key === "ArrowLeft" && index > 0) { e.preventDefault(); onMove(index - 1); }
      else if (e.key === "ArrowRight" && index + 1 < photos.length) { e.preventDefault(); onMove(index + 1); }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [index, photos.length, onMove, onClose]);

  const touchStart = useRef<{ x: number; y: number } | null>(null);
  const onTouchStart = (e: React.TouchEvent) => {
    if (e.touches.length !== 1 || (e.target as HTMLElement).closest("button,video,.vbar,.turn")) return;
    touchStart.current = { x: e.touches[0]!.clientX, y: e.touches[0]!.clientY };
  };
  const onTouchEnd = (e: React.TouchEvent) => {
    if (!touchStart.current || !e.changedTouches.length) return;
    const dx = e.changedTouches[0]!.clientX - touchStart.current.x;
    const dy = e.changedTouches[0]!.clientY - touchStart.current.y;
    touchStart.current = null;
    if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) {
      if (dx < 0 && index + 1 < photos.length) onMove(index + 1);
      else if (dx > 0 && index > 0) onMove(index - 1);
    } else if (dy > 90 && dy > Math.abs(dx) * 1.5) {
      onClose();
    }
  };

  const downloads = allowDownload ? (p.downloads ?? []) : [];
  const bg = USE_SMALL ? (p.small_url ?? p.thumb_url) : (p.thumb_url ?? p.small_url);
  const btnCls = "size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15";

  return <div ref={box} className="viewer" role="dialog" aria-modal="true" aria-label={t.photos} tabIndex={-1}>
    <div className="stage" onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
      <div className="vbar">
        <Button variant="ghost" size="icon" className={btnCls} aria-label={t.back} title={t.back} onClick={onClose}><X className="size-6" /></Button>
        {activePart && playParts.length > 1 && <span className="vpart num">{t.videoPart(partIdx + 1, playParts.length)}</span>}
        <span className="grow" />
        {allowDownload && downloads.length === 1 && (
          <Button variant="ghost" size="icon" className={btnCls} aria-label={p.is_video ? t.downloadVideo : (downloads[0]!.kind === "edited" ? t.downloadEdited : t.download)} title={p.is_video ? t.downloadVideo : (downloads[0]!.kind === "edited" ? t.downloadEdited : t.download)} onClick={() => void triggerDownload(downloads[0]!)}><Download className="size-6" /></Button>
        )}
        {allowDownload && downloads.length > 1 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon" className={btnCls} aria-label={p.is_video ? t.downloadVideo : t.download} title={p.is_video ? t.downloadVideo : t.download}><Download className="size-6" /></Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-48">
              {downloads.map(d => <DropdownMenuItem key={d.id} className="justify-between gap-4 py-2 text-[14px]" onSelect={() => void triggerDownload(d)}>
                <span>{downloadLabel(d)}</span>
                <span className="num text-[13px] text-muted-foreground">{size(d.size)}</span>
              </DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      {activePart
        ? <video ref={videoEl} key={`${p.id}:${partIdx}`} className="vplayer" src={activePart.url} poster={p.preview_url ?? undefined} controls autoPlay playsInline onError={() => { setPlaying(false); setPlayFailed(true); }} onEnded={() => { if (partIdx + 1 < playParts.length) setPartIdx(i => i + 1); }} />
        : <>
          {p.preview_url
            ? <img key={p.preview_url} src={p.preview_url} alt="" style={bg ? { backgroundImage: `url("${bg}")` } : undefined} width={p.width ?? undefined} height={p.height ?? undefined} draggable={false} />
            : (p.is_video ? <Film className="size-12 text-white/35" aria-hidden="true" /> : <p className="soft">{t.noPreview}</p>)}
          {vid && !playFailed && playParts.length > 0 && <div className="vplay-wrap">
            <button type="button" className="vplay" aria-label={t.playVideo} onClick={() => { setPartIdx(0); setPlaying(true); }}><Play className="size-8 translate-x-0.5" fill="currentColor" /></button>
          </div>}
          {videoNotice && <p className="vnotice" role="status">{videoNotice}</p>}
        </>}
      <Button variant="ghost" size="icon" className={`turn left ${btnCls} disabled:opacity-0 max-[760px]:hidden`} aria-label={t.previous} disabled={index <= 0} onClick={() => onMove(index - 1)}><ChevronLeft className="size-[30px]" /></Button>
      <Button variant="ghost" size="icon" className={`turn right ${btnCls} disabled:opacity-0 max-[760px]:hidden`} aria-label={t.next} disabled={index + 1 >= photos.length} onClick={() => onMove(index + 1)}><ChevronRight className="size-[30px]" /></Button>
    </div>
  </div>;
}
