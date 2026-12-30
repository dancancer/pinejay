import { useCan } from "./lib/permissions";
import { Aperture, Archive, ArchiveRestore, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Copy, Download, File, Film, GalleryThumbnails, Images, Info, ListTodo, MapPin, Maximize, MessageSquareText, Minimize, MoreHorizontal, Pause, Play, ScanSearch, SlidersHorizontal, SquarePen, Star, UsersRound, X, ZoomIn, ZoomOut, type LucideIcon } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { toast } from "sonner";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Separator } from "@/components/ui/separator";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api, signedOut } from "./api";
import { Filmstrip, type FilmSide } from "./Filmstrip";
import { lang, t } from "./i18n";
import { go, useMedia, useWakeLock } from "./lib/hooks";
import { duration, size } from "./lib/size";
import { canFullscreen, exitFullscreen, isFullscreen } from "./lib/slideshow";
import type { PhotoSource } from "./lib/source";
import { readStorage, writeStorage } from "./lib/theme";
import { AUTOPLAY_SECONDS, readAutoplaySeconds, useFullscreen, useIdle, useStored } from "./lib/viewing";
import { clamp, FIT, MIN_SCALE, pan, pinch, toggleZoom, zoomAt, type Bounds, type Point, type Zoom } from "./lib/zoom";
import { useLookSpec } from "./looks";
import type { AdjustField, ClockScope, Photo, PhotoDetail, PhotoFile, PhotoRender, PlaceCandidate } from "./types";
import { folderUrl } from "./views/Folders";

const TOOL = "size-10 max-[760px]:size-11 rounded-lg text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15";
/** 常用的留在工具条上；menu 的一直收在“更多操作”里，带名字和快捷键。fold 的只在照片区窄到排不下时收进去。按照片区自己的宽度算，信息栏开着也对。 */
const FOLD = "@max-[700px]:hidden", UNFOLD = "hidden @max-[700px]:flex";

interface Tool { id: string; icon: LucideIcon; label: string; hint?: string; tip?: string; run(): void; pressed?: boolean; disabled?: boolean; fold?: boolean; menu?: boolean; text?: boolean; className?: string }
function ToolButton({ tool: x }: { tool: Tool }) {
  if (x.text) return <Button className="mr-1 h-9 self-center rounded-lg px-3 @max-[700px]:hidden" title={x.hint} onClick={x.run}><x.icon className="size-4" />{x.label}</Button>;
  return <Button variant="ghost" size="icon" className={`${TOOL} aria-pressed:bg-white/20 ${x.fold ? FOLD : ""} ${x.className ?? ""}`} aria-label={x.label} title={`${x.tip ?? x.label}${x.hint ? `  ${x.hint}` : ""}`} aria-pressed={x.pressed} disabled={x.disabled} onClick={x.run}><x.icon className="size-5" /></Button>;
}

const USE_SMALL = typeof matchMedia === "function" && matchMedia("(max-width: 760px) and (orientation: portrait)").matches;
const place = (p: PhotoDetail["place"]) => { if (!p) return ""; const names = [...new Set([p.country, p.province, p.city].filter(Boolean))]; return lang === "en" ? names.reverse().join(", ") : names.join(" "); };
/** 库里一律用 / 分隔；Windows 的文件夹（C:\\… 或 \\\\NAS\\…）显示成那边习惯的 \\。 */
const asPath = (p: string) => /^([a-z]:|\\\\)/i.test(p) ? p.replace(/\//g, "\\") : p;
const shutter = (s: number) => s >= 0.4 ? `${+s.toFixed(1)}s` : `1/${Math.round(1 / s)}s`;

const signed = (n: number) => (n > 0 ? "+" : "−") + Math.abs(n);
const amount = (field: AdjustField, v: number) => field === "temperature" ? `${v}K` : field === "exposure" ? `${signed(v)} EV` : signed(field === "tint" ? v : Math.round(v * 100));

const fileFormat = (f: PhotoFile) => {
  if (f.kind === "video") return f.rel_path.split("/").at(-1) ?? "VIDEO";
  const ext = f.rel_path.split(".").at(-1)?.toUpperCase() ?? "";
  const base = f.kind === "raw" ? `RAW (${ext})` : f.kind === "jpeg" ? "JPEG" : ext || f.kind.toUpperCase();
  return f.role === "derivative" ? `${base} · ${t.enhancedFile}` : base;
};

const formatCodec = (codec: string | null) => {
  if (!codec) return "";
  const low = codec.toLowerCase();
  if (low === "h264") return "H.264";
  if (low === "hevc" || low === "h265") return "HEVC";
  return codec.toUpperCase();
};

/** 按错误码给出当前语言的提示，避免英文界面弹出服务端中文兜底文案。 */
const downloadErrorText = (code?: string) => {
  if (code === "not_ready") return t.downloadEditedNotReady;
  if (code === "folder_offline") return t.downloadOffline;
  if (code === "file_missing" || code === "not_found") return t.downloadMissing;
  if (code === "file_changed") return t.downloadChanged;
  if (code === "path_not_allowed") return t.downloadForbidden;
  if (code === "render_failed") return t.adjustedFailed;
  return t.downloadFailed;
};

async function showDownloadError(res: Response) {
  const body = await res.json().catch(() => null);
  const code = body?.error?.code as string | undefined;
  if (res.status === 401 && code === "not_authenticated") signedOut.dispatchEvent(new Event("change"));
  else toast.error(downloadErrorText(code));
}

function saveAs(url: string, name: string) {
  const a = document.createElement("a");
  a.href = url;
  a.setAttribute("download", name);
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** 先用 HEAD 确认文件可读再交给浏览器流式下载，既不把大文件读进内存，也能在文件变动或断连时弹出对应语言提示。 */
async function downloadUrl(url: string) {
  try {
    const r = await fetch(url, { method: "HEAD", credentials: "same-origin" });
    if (!r.ok) return void await showDownloadError(await fetch(url, { credentials: "same-origin" }));
    saveAs(url, "");
  } catch {
    toast.error(t.downloadFailed);
  }
}

const making = new Set<string>();

/** 自动修好的全尺寸图是点了才现做的，浏览器自己下会十几秒没动静，所以在页面里等，做好再存。 */
async function downloadAdjusted(url: string) {
  if (making.has(url)) return;
  making.add(url);
  const waiting = toast.loading(t.adjustedMaking);
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) return void await showDownloadError(r);
    const name = /filename\*=UTF-8''([^;]+)/.exec(r.headers.get("Content-Disposition") ?? "")?.[1];
    const file = URL.createObjectURL(await r.blob());
    saveAs(file, name ? decodeURIComponent(name) : "");
    setTimeout(() => URL.revokeObjectURL(file), 60_000);
  } catch {
    toast.error(t.adjustedFailed);
  } finally {
    making.delete(url);
    toast.dismiss(waiting);
  }
}

export const formatEditTime = (iso: string) => {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace("T", " ");
  return `${t.day(d)} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

interface Props { openRawlab?(ids: number[]): void; id: number; source: PhotoSource; canFindSimilar?: boolean; singleFolder?: boolean; todoAlbumId?: number | null; readonly?: boolean; onMove(id: number): void; onClose(): void; onStar(p: { id: number; starred: boolean }): void; onTodo(id: number, on: boolean): Promise<number | null>; onTuck?(id: number, tucked: boolean): Promise<void> }

export function Viewer({ id, source, openRawlab, canFindSimilar, singleFolder, todoAlbumId, readonly, onMove, onClose, onStar, onTodo, onTuck }: Props) {
  const can = useCan();
  const box = useRef<HTMLDivElement>(null), stage = useRef<HTMLDivElement>(null), pic = useRef<HTMLImageElement>(null), videoEl = useRef<HTMLVideoElement>(null);
  const from = useRef(document.activeElement as HTMLElement | null);
  const [detail, setDetail] = useState<PhotoDetail | null>(null), [failed, setFailed] = useState(false);
  const [viewOriginal, setViewOriginal] = useState(false);
  const [todoBusy, setTodoBusy] = useState(false);
  const [tuckBusy, setTuckBusy] = useState(false);
  const [showInfo, setInfo] = useState(() => readStorage("info") !== "off" && innerWidth > 900);
  const [full, toggleFull] = useFullscreen(), idle = useIdle(full, box);
  // 进全屏先把信息栏让开；全屏里再打开的，退出后不影响平时的选择
  const [fullInfo, setFullInfo] = useState(false);
  useEffect(() => { if (!full) setFullInfo(false); }, [full]);
  const infoOpen = full ? fullInfo : showInfo;
  const [bar, setBar] = useStored<"on" | "off">("viewer.bar", () => readStorage("viewer.bar") === "off" ? "off" : "on");
  const [film, setFilm] = useStored<"on" | "off">("viewer.film", () => { const v = readStorage("viewer.film"); return v === "on" || v === "off" ? v : innerWidth > 900 ? "on" : "off"; });
  const [side, setSide] = useStored<FilmSide>("viewer.film.side", () => readStorage("viewer.film.side") === "left" ? "left" : "bottom");
  const narrow = useMedia("(max-width: 760px)");
  const [auto, setAuto] = useState(false), [seconds, setSeconds] = useState(readAutoplaySeconds);
  const [loaded, setLoaded] = useState<{ src: string; ratio: number } | null>(null);
  const [ends, setEnds] = useState({ prev: true, next: true });
  const [zoom, setZoom] = useState<Zoom>(FIT);
  const [playing, setPlaying] = useState(false);
  const [playFailed, setPlayFailed] = useState(false);
  const [partIdx, setPartIdx] = useState(0);
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  const listed: Photo | undefined = source.find(id);
  const p = detail?.id === id ? detail : null, kept = detail?.similar.burst.find(x => x.id === id);
  // 在一叠里换着看时，新的详情到之前先用手上这份，底部那排不闪
  const burst = (p || kept) && detail ? detail.similar.burst : [], shown = p ?? listed ?? kept;
  const vid = shown?.video ?? null;
  const vidRef = useRef(vid);
  vidRef.current = vid;
  const playingRef = useRef(playing);
  playingRef.current = playing;
  const playFailedRef = useRef(playFailed);
  playFailedRef.current = playFailed;
  // 连拍里没列在外面的那几张，前后翻页从这一叠的封面算起
  const anchor = listed ? id : burst.length && detail?.similar.burst_cover || id;

  // 要赶在新照片画出来之前还原，否则会先按上一张的放大倍数闪一下
  useLayoutEffect(() => {
    setZoom(FIT);
    setViewOriginal(false);
    setPlaying(false);
    setPlayFailed(false);
    setPartIdx(0);
  }, [id]);

  useEffect(() => {
    const stop = new AbortController();
    setFailed(false);
    api.photo(id, stop.signal).then(setDetail, () => { if (!stop.signal.aborted) setFailed(true); });
    return () => stop.abort();
  }, [id]);

  // 切到 Mac 应用时，浏览器可能只失去焦点，标签页依然可见。
  useEffect(() => {
    if (!openRawlab || !p || vid) return;
    const stop = new AbortController();
    let loading = false;
    const refresh = () => {
      if (document.hidden || loading) return;
      loading = true;
      api.photo(id, stop.signal).then(d => {
        if (stop.signal.aborted) return;
        if (d.preview_url !== p.preview_url) { setZoom(FIT); setViewOriginal(false); }
        setDetail(d);
        source.patch([id], { edited: d.edited, small_url: d.small_url, thumb_url: d.thumb_url, preview_url: d.preview_url, color: d.color, width: d.width, height: d.height });
      }, () => {}).finally(() => { loading = false; });
    };
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      stop.abort();
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [id, source, p, !!openRawlab, vid]);

  // 切到别的照片、换段或关掉大图时立刻停播并清掉 src 断开下载
  useEffect(() => {
    const v = videoEl.current;
    return () => {
      if (v) {
        v.pause();
        v.removeAttribute("src");
        v.load();
      }
    };
  }, [id, partIdx, playing]);

  // 舞台尺寸变化（窗口缩放或开关信息栏）时重新把放大后的画面限制在边界内
  const bounds = (): Bounds => {
    const s = stage.current, img = pic.current;
    if (!s || !img) return { view: { width: 0, height: 0 }, image: { width: 0, height: 0 } };
    return { view: { width: s.clientWidth, height: s.clientHeight }, image: { width: img.offsetWidth, height: img.offsetHeight } };
  };
  /** 把屏幕坐标换算成以图片 1 倍布局中心为基准的窗口坐标，避免顶栏/连拍条留白导致缩放偏心。 */
  const toPoint = (clientX: number, clientY: number, cur: Zoom): Point => {
    const s = stage.current, img = pic.current;
    if (!s || !img) return { x: 0, y: 0 };
    const r = img.getBoundingClientRect();
    const cx = (r.left + r.right) / 2 - cur.x, cy = (r.top + r.bottom) / 2 - cur.y;
    return { x: clientX - cx + s.clientWidth / 2, y: clientY - cy + s.clientHeight / 2 };
  };
  useEffect(() => {
    const s = stage.current;
    if (!s) return;
    const ro = new ResizeObserver(() => setZoom(z => clamp(z, bounds())));
    ro.observe(s);
    return () => ro.disconnect();
  }, []);

  // 提前取好前后两张，翻页不等
  useEffect(() => {
    let live = true;
    void Promise.all([source.neighbour(anchor, -1), source.neighbour(anchor, 1)]).then(([a, b]) => {
      if (!live) return;
      setEnds({ prev: !!a, next: !!b });
      for (const n of [b, a]) if (n?.preview_url) new Image().src = n.preview_url;
    });
    return () => { live = false; };
  }, [anchor, source, source.version]);
  const month = p?.taken.at.slice(0, 7);
  useEffect(() => { if (month && source.state === "ready" && !source.find(anchor)) void source.reveal(anchor, month); }, [anchor, month, source, source.state]);
  const move = async (step: 1 | -1) => { const n = await source.neighbour(anchor, step); if (n) onMove(n.id); };
  const star = () => { if (!shown) return; setDetail(d => d && { ...d, starred: !shown.starred }); onStar({ id, starred: shown.starred }); };
  const inTodo = !!(todoAlbumId && p?.album_ids.includes(todoAlbumId));
  const toggleTodo = async () => {
    if (!p || todoBusy) return;
    const next = !inTodo;
    setTodoBusy(true);
    try {
      const tid = await onTodo(id, next);
      if (tid) setDetail(d => d && d.id === id ? { ...d, album_ids: next ? [...new Set([...d.album_ids, tid])] : d.album_ids.filter(x => x !== tid) } : d);
    } finally {
      setTodoBusy(false);
    }
  };
  const isTucked = Boolean(listed?.tucked ?? p?.tucked ?? shown?.tucked);
  const toggleTuck = async () => {
    if (!onTuck || tuckBusy) return;
    const next = !isTucked, had = !!source.find(anchor);
    setTuckBusy(true);
    try {
      const beside = await source.neighbour(anchor, 1) ?? await source.neighbour(anchor, -1);
      await onTuck(anchor, next);
      setDetail(d => d && d.id === id ? { ...d, tucked: next } : d);
      // 这张已经不在当前列表里了，接着看旁边那张；等结果时用户自己翻走了就不动
      if (had && !source.find(anchor) && act.current.id === id) { if (beside) onMove(beside.id); else onClose(); }
    } finally {
      setTuckBusy(false);
    }
  };
  const zoomBy = (factor: number) => { if (pic.current && !vidRef.current) setZoom(z => zoomAt(z, z.scale * factor, bounds())); };
  const resetZoom = () => setZoom(FIT);
  const videoState = (cur: Photo["video"]) => !cur ? null : (cur.status ?? (cur.codec ? "ready" : "pending"));
  const canPlayVideo = (cur: Photo["video"]) => videoState(cur) === "ready" && Boolean((cur!.playable && cur!.parts.length > 0) || (cur!.original && cur!.original.parts.length > 0));
  const togglePlay = () => {
    const cur = vidRef.current;
    if (playFailedRef.current || !canPlayVideo(cur)) return;
    if (!playingRef.current) { setPartIdx(0); setPlaying(true); return; }
    const v = videoEl.current;
    if (!v) return;
    if (v.paused) void v.play();
    else v.pause();
  };

  const edit = openRawlab && p && !vid ? () => openRawlab([id]) : undefined;
  const toggleInfo = () => { if (full) setFullInfo(v => !v); else setInfo(v => !v); };
  const toggleFilm = () => setFilm(film === "on" ? "off" : "on");
  const toggleBar = () => setBar(bar === "on" ? "off" : "on");
  const toggleAuto = () => setAuto(v => !v);
  const leave = () => { if (isFullscreen()) exitFullscreen(); else onClose(); };
  const now = { id, move, star, leave, onClose, zoomBy, resetZoom, togglePlay, edit, toggleInfo, toggleFilm, toggleBar, toggleAuto, toggleFull };
  const act = useRef(now);
  act.current = now;
  useEffect(() => {
    const back = from.current;
    box.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      const target = e.target as Node | null;
      // 浮层挂在 body 下的 Portal 里，事件来源在大图外部控件上时放行
      if (target instanceof HTMLElement && target !== document.body && target !== document.documentElement && !box.current?.contains(target)) return;
      if (e.key === "Tab") {
        const f = [...box.current!.querySelectorAll<HTMLElement>('button:not(:disabled):not([tabindex="-1"]),input:not(:disabled):not([tabindex="-1"]),textarea:not(:disabled):not([tabindex="-1"]),select:not(:disabled):not([tabindex="-1"]),a[href]:not([tabindex="-1"]),[tabindex]:not([tabindex="-1"])')].filter(el => el.getClientRects().length > 0);
        const i = f.indexOf(document.activeElement as HTMLElement);
        if (e.shiftKey ? i <= 0 : i === f.length - 1) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0]?.focus(); }
        return;
      }
      if ((target as HTMLElement | null)?.closest('input,textarea,select,dialog,[role="radiogroup"],[role="combobox"],[role="listbox"],[role="menu"]') || e.metaKey || e.ctrlKey || e.altKey) return;
      const a = act.current;
      if (e.key === "Escape") a.leave();
      else if (e.key === "ArrowLeft") void a.move(-1);
      else if (e.key === "ArrowRight") void a.move(1);
      else if (e.key === " " && !(target as HTMLElement | null)?.closest("button,a")) {
        if (!playFailedRef.current && canPlayVideo(vidRef.current)) a.togglePlay();
        else if (!e.repeat) a.toggleAuto();
      }
      else if (e.key.toLowerCase() === "s" && can("star")) a.star();
      else if (e.key.toLowerCase() === "r" && !e.repeat) a.edit?.();
      else if (e.key.toLowerCase() === "i") a.toggleInfo();
      else if (e.key.toLowerCase() === "t" && !e.repeat) a.toggleFilm();
      else if (e.key.toLowerCase() === "h" && !e.repeat) a.toggleBar();
      else if (e.key.toLowerCase() === "f" && !e.repeat && canFullscreen()) a.toggleFull();
      else if (e.key === "+" || e.key === "=") a.zoomBy(1.4);
      else if (e.key === "-" || e.key === "_") a.zoomBy(1 / 1.4);
      else if (e.key === "0") a.resetZoom();
      else return;
      e.preventDefault();
    };
    addEventListener("keydown", key);
    return () => { removeEventListener("keydown", key); back?.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => { writeStorage("info", showInfo ? "on" : "off"); }, [showInfo]);

  // 滚轮、触控板捏合和手机双指缩放/拖动都需要非被动监听以阻止浏览器原生缩放滚动
  useEffect(() => {
    const s = stage.current;
    if (!s) return;
    // 触摸视频播放器（包括手机上拖进度条）不进入翻页/缩放手势
    const isControl = (el: EventTarget | null) => el instanceof HTMLElement && !!el.closest("button,video,.vbar,.strip,.turn,.vplayer,.vnotice,.vplay-wrap,.vplay-hint");
    const onWheel = (e: WheelEvent) => {
      if (!pic.current || vidRef.current || isControl(e.target)) return;
      e.preventDefault();
      const factor = Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.002));
      setZoom(z => zoomAt(z, z.scale * factor, bounds(), toPoint(e.clientX, e.clientY, z)));
    };
    let single: { x: number; y: number; lx: number; ly: number; moved: boolean } | null = null;
    let two: { pts: [Point, Point]; at: number; moved: boolean } | null = null;
    let lastTap: { at: number; x: number; y: number } | null = null;
    let hadPinch = false;
    const onTouchStart = (e: TouchEvent) => {
      if (isControl(e.target)) return;
      if (e.touches.length === 2) {
        hadPinch = true; single = null;
        const a = e.touches[0]!, b = e.touches[1]!;
        two = { pts: [{ x: a.clientX, y: a.clientY }, { x: b.clientX, y: b.clientY }], at: Date.now(), moved: false };
      } else if (e.touches.length === 1) {
        const c = e.touches[0]!;
        single = { x: c.clientX, y: c.clientY, lx: c.clientX, ly: c.clientY, moved: false };
        hadPinch = false;
      }
    };
    const onTouchMove = (e: TouchEvent) => {
      if (e.touches.length === 2 && two && pic.current && !vidRef.current) {
        e.preventDefault();
        const a = e.touches[0]!, b = e.touches[1]!;
        const next: [Point, Point] = [{ x: a.clientX, y: a.clientY }, { x: b.clientX, y: b.clientY }];
        if (Math.hypot(next[0].x - two.pts[0].x, next[0].y - two.pts[0].y) > 4 || Math.hypot(next[1].x - two.pts[1].x, next[1].y - two.pts[1].y) > 4) two.moved = true;
        const prev = two.pts;
        two.pts = next;
        setZoom(z => pinch(z, [toPoint(prev[0].x, prev[0].y, z), toPoint(prev[1].x, prev[1].y, z)], [toPoint(next[0].x, next[0].y, z), toPoint(next[1].x, next[1].y, z)], bounds()));
      } else if (e.touches.length === 1 && single) {
        const c = e.touches[0]!;
        if (Math.hypot(c.clientX - single.x, c.clientY - single.y) > 6) single.moved = true;
        if (zoomRef.current.scale > MIN_SCALE) {
          e.preventDefault();
          const dx = c.clientX - single.lx, dy = c.clientY - single.ly;
          single.lx = c.clientX; single.ly = c.clientY;
          setZoom(z => pan(z, dx, dy, bounds()));
        }
      }
    };
    const onTouchEnd = (e: TouchEvent) => {
      if (two && e.touches.length < 2) {
        // 双指轻点放大/还原
        if (!two.moved && Date.now() - two.at < 260 && pic.current && !vidRef.current) {
          const mx = (two.pts[0].x + two.pts[1].x) / 2, my = (two.pts[0].y + two.pts[1].y) / 2;
          setZoom(z => toggleZoom(z, bounds(), toPoint(mx, my, z)));
        }
        two = null;
        return;
      }
      if (!single || e.touches.length > 0) return;
      const end = single; single = null;
      if (hadPinch) { hadPinch = false; return; }
      const c = e.changedTouches[0]!;
      if (!end.moved && pic.current && !vidRef.current) {
        const now = Date.now();
        if (lastTap && now - lastTap.at < 300 && Math.hypot(c.clientX - lastTap.x, c.clientY - lastTap.y) < 32) {
          lastTap = null;
          setZoom(z => toggleZoom(z, bounds(), toPoint(c.clientX, c.clientY, z)));
        } else {
          lastTap = { at: now, x: c.clientX, y: c.clientY };
        }
        return;
      }
      // 放大时左右滑和下滑都用于拖动查看，缩回 1 倍后恢复翻页和关闭
      if (zoomRef.current.scale > MIN_SCALE) return;
      const dx = c.clientX - end.x, dy = c.clientY - end.y;
      if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) void act.current.move(dx < 0 ? 1 : -1);
      else if (dy > 90 && dy > Math.abs(dx) * 1.5) act.current.onClose();
    };
    const onTouchCancel = () => { single = null; two = null; hadPinch = false; };
    s.addEventListener("wheel", onWheel, { passive: false });
    s.addEventListener("touchstart", onTouchStart, { passive: true });
    s.addEventListener("touchmove", onTouchMove, { passive: false });
    s.addEventListener("touchend", onTouchEnd, { passive: true });
    s.addEventListener("touchcancel", onTouchCancel);
    return () => {
      s.removeEventListener("wheel", onWheel);
      s.removeEventListener("touchstart", onTouchStart);
      s.removeEventListener("touchmove", onTouchMove);
      s.removeEventListener("touchend", onTouchEnd);
      s.removeEventListener("touchcancel", onTouchCancel);
    };
  }, []);

  // 鼠标放大后拖动查看
  const drag = useRef<{ id: number; x: number; y: number; captured: boolean } | null>(null);
  const [dragging, setDragging] = useState(false);
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse" || e.button !== 0 || zoom.scale <= MIN_SCALE) return;
    if ((e.target as HTMLElement).closest("button,.vbar,.strip,.turn")) return;
    drag.current = { id: e.pointerId, x: e.clientX, y: e.clientY, captured: false };
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!drag.current || drag.current.id !== e.pointerId) return;
    const dx = e.clientX - drag.current.x, dy = e.clientY - drag.current.y;
    if (!drag.current.captured) {
      if (Math.hypot(dx, dy) < 3) return;
      drag.current.captured = true;
      e.currentTarget.setPointerCapture(e.pointerId);
      setDragging(true);
    }
    drag.current.x = e.clientX; drag.current.y = e.clientY;
    setZoom(z => pan(z, dx, dy, bounds()));
  };
  const endDrag = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!drag.current || drag.current.id !== e.pointerId) return;
    drag.current = null;
    setDragging(false);
  };
  const onDoubleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!pic.current || vidRef.current || (e.target as HTMLElement).closest("button,video,.vbar,.strip,.turn,.vplayer,.vnotice,.vplay-wrap,.vplay-hint")) return;
    setZoom(z => toggleZoom(z, bounds(), toPoint(e.clientX, e.clientY, z)));
  };

  const zoomed = zoom.scale > MIN_SCALE;
  const showingOriginal = Boolean(!vid && p?.render && viewOriginal);
  const switchOriginal = (next: boolean) => { setViewOriginal(next); setZoom(FIT); };
  const previewSrc = showingOriginal ? `/api/v1/photos/${id}/preview?view=original` : (shown?.preview_url ?? null);
  const thumbBg = showingOriginal
    ? `/api/v1/photos/${id}/${USE_SMALL ? "small" : "thumb"}?view=original`
    : ((USE_SMALL ? shown?.small_url ?? shown?.thumb_url : shown?.thumb_url) ?? null);
  const vidState = videoState(vid);
  const playParts = vidState === "ready" && vid ? (vid.playable && vid.parts.length > 0 ? vid.parts : (vid.original?.parts ?? [])) : [];
  const originalOnly = Boolean(vidState === "ready" && vid && !(vid.playable && vid.parts.length > 0) && vid.original && vid.original.parts.length > 0);
  const activePart = vid && playing && !playFailed ? playParts[partIdx] ?? null : null;
  // 自动播放：照片显示出来后停够时间再翻；视频有小副本的放完再翻，要放原文件的太大，只停在封面上
  const autoVideo = auto && !playFailed && vidState === "ready" && !!vid?.playable && vid.parts.length > 0;
  useEffect(() => { if (autoVideo) { setPartIdx(0); setPlaying(true); } }, [autoVideo, id]);
  useEffect(() => {
    const v = videoEl.current;
    // 有的浏览器不让自己出声播放，改成静音继续放
    if (auto && activePart && v) void v.play().catch(e => { if (e?.name === "NotAllowedError") { v.muted = true; void v.play().catch(() => setPlayFailed(true)); } });
  }, [auto, activePart?.url]);
  const advance = async () => {
    const n = await source.neighbour(anchor, 1);
    if (act.current.id !== id) return true;
    if (n) { onMove(n.id); return true; }
    if (source.sections.some(s => s.failed)) return false; // 断网了，等会儿再试
    setAuto(false); toast(t.autoplayEnd);
    return true;
  };
  const advanceRef = useRef(advance);
  advanceRef.current = advance;
  const settled = !!shown && (failed || (!previewSrc ? !!p : loaded?.src === previewSrc));
  useEffect(() => {
    if (!auto || autoVideo || activePart || !settled || zoomed) return;
    let live = true, timer = 0;
    const wait = (ms: number) => { timer = window.setTimeout(() => void turn(), ms); };
    const turn = async () => {
      const busy = document.hidden || document.querySelector('[role="menu"]') || box.current?.querySelector(".details form");
      if (busy || !await advanceRef.current()) { if (live) wait(1000); }
    };
    wait(seconds * 1000);
    return () => { live = false; clearTimeout(timer); };
  }, [auto, autoVideo, activePart, settled, zoomed, seconds, id]);
  useWakeLock(auto);
  const videoNotice = !vid ? null
    : vidState === "pending" ? t.videoPending
    : vidState === "failed" ? t.videoFailed
    : (playFailed || playParts.length === 0) ? t.videoNotPlayable
    : null;
  const downloadFiles = p?.files ? (p.video ? p.files.filter(f => f.kind === "video") : p.files) : null;
  // 只有主人拿得到 small：放不动的视频在“下载原文件”之外再说一句能不能生成小视频
  const smallState = readonly ? null : p?.video?.small ?? null;
  const smallNote = !smallState ? null : smallState.state === "queued" ? t.smallQueued : smallState.state === "working" ? t.smallWorking : smallState.state === "paused" ? t.smallPausedOne : smallState.state === "failed" ? t.smallFailedOne(smallState.message ?? "") : t.smallCan;
  const originalLabel = originalOnly && vid?.original ? t.playOriginal(size(vid.original.size)) : null;
  const originalTitle = originalOnly && vid?.original ? t.playOriginalHint(size(vid.original.size)) : null;
  // 全屏时按比例放到贴满屏幕；读到真图之前先用登记的宽高
  const ratio = (loaded?.src === previewSrc && loaded?.ratio) || (!showingOriginal && shown?.width && shown.height ? shown.width / shown.height : 1.5);
  const barOn = bar === "on";
  const autoTool: Tool = { id: "auto", icon: auto ? Pause : Play, label: auto ? t.autoplayPause : t.autoplay, hint: vid ? undefined : t.spaceKey, pressed: auto, run: toggleAuto, menu: !auto };
  const viewTools: Tool[] = [
    ...(canFullscreen() ? [{ id: "full", icon: full ? Minimize : Maximize, label: full ? t.exitFullscreen : t.fullscreen, hint: "F", run: toggleFull, menu: !full, fold: true }] : []),
    ...(previewSrc && !vid ? [{ id: "zoom", icon: zoomed ? ZoomOut : ZoomIn, label: zoomed ? t.zoomReset : t.zoomIn, hint: "+ / - / 0", pressed: zoomed, run: () => setZoom(z => toggleZoom(z, bounds())), fold: true }] : []),
    ...(canFindSimilar ? [{ id: "similar", icon: ScanSearch, label: t.findSimilar, run: () => go(`/similar/${id}`), menu: true }] : []),
  ];
  const photoTools: Tool[] = [
    ...(!readonly ? [{ id: "todo", icon: ListTodo, label: inTodo ? t.removeFromTodo : t.addToTodo, pressed: inTodo, disabled: !p || todoBusy, run: () => void toggleTodo(), fold: auto, className: "aria-pressed:bg-white/25 aria-pressed:ring-1 aria-pressed:ring-white/45" }] : []),
    ...(can("star") ? [{ id: "star", icon: Star, label: shown?.starred ? t.unstar : t.star, hint: "S", pressed: !!shown?.starred, run: star, className: "star aria-pressed:bg-transparent" }] : []),
    ...(!readonly && onTuck ? [{ id: "archive", icon: isTucked ? ArchiveRestore : Archive, label: isTucked ? t.untuck : t.tuck, tip: isTucked ? undefined : t.tuckTip, disabled: tuckBusy, run: () => void toggleTuck(), menu: true }] : []),
    ...(edit ? [{ id: "rawlab", icon: SquarePen, label: t.openRawlab, hint: "R", run: edit, fold: true, text: true }] : []),
    { id: "thumbs", icon: GalleryThumbnails, label: t.thumbs, hint: "T", pressed: film === "on", run: toggleFilm, menu: true },
  ];
  const hideBar: Tool = { id: "bar", icon: ChevronUp, label: t.barHide, hint: "H", run: toggleBar, menu: true };
  const onBar = (x: Tool) => !x.menu, folded = [...photoTools.filter(x => x.id === "rawlab"), autoTool, ...viewTools, ...photoTools.filter(x => x.id !== "rawlab"), hideBar].filter(x => x.menu || x.fold);
  const cls = ["viewer", infoOpen && "with-info", full && "full", !barOn && "bare", idle && "idle"].filter(Boolean).join(" ");
  return <div ref={box} className={cls} role="dialog" aria-modal="true" aria-label={t.photos} tabIndex={-1}>
    <div ref={stage} className={burst.length ? "stage has-strip" : "stage"} onDoubleClick={onDoubleClick} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={endDrag} onPointerCancel={endDrag}>
      {!barOn && <Button variant="ghost" size="icon" className={`vshow ${TOOL}`} aria-label={t.barShow} title={`${t.barShow}  H`} onClick={toggleBar}><ChevronDown className="size-5" /></Button>}
      {barOn && <div className="vbar">
        <ToolButton tool={{ id: "close", icon: X, label: t.back, run: onClose }} />
        {activePart && playParts.length > 1 && <span className="vpart num">{t.videoPart(partIdx + 1, playParts.length)}</span>}
        <span className="grow" />
        {photoTools.filter(x => x.text).map(x => <ToolButton key={x.id} tool={x} />)}
        {onBar(autoTool) && <ToolButton tool={autoTool} />}
        {auto && <DropdownMenu>
          <DropdownMenuTrigger asChild><Button variant="ghost" className="num h-11 min-w-10 rounded-full px-1.5 text-[13px] text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15" aria-label={`${t.ssInterval} ${t.ssSeconds(seconds)}`} title={t.ssInterval}>{t.ssSeconds(seconds)}</Button></DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuLabel className="font-normal text-muted-foreground">{t.ssInterval}</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={String(seconds)} onValueChange={v => { setSeconds(Number(v)); writeStorage("viewer.seconds", v); }}>
              {AUTOPLAY_SECONDS.map(n => <DropdownMenuRadioItem key={n} value={String(n)} className="num py-2 text-[14px]">{t.ssSeconds(n)}</DropdownMenuRadioItem>)}
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>}
        {viewTools.filter(onBar).map(x => <ToolButton key={x.id} tool={x} />)}
        {can("download") && <DownloadButton available={shown?.available ?? true} files={downloadFiles} isVideo={!!vid} edited={!vid && (p?.edited ?? shown?.edited ?? false)} render={vid ? null : (p?.render ?? null)} adjustment={vid || p?.edited ? null : (p?.adjustment ?? null)} />}
        {photoTools.filter(x => onBar(x) && !x.text).map(x => <ToolButton key={x.id} tool={x} />)}
        <ToolButton tool={{ id: "info", icon: Info, label: t.info, hint: "I", pressed: infoOpen, run: toggleInfo }} />
        <DropdownMenu>
          <DropdownMenuTrigger asChild><Button variant="ghost" size="icon" className={TOOL} aria-label={t.moreActions} title={t.moreActions}><MoreHorizontal className="size-5" /></Button></DropdownMenuTrigger>
          {/* 不淡出：淡出的那一会儿菜单还占着焦点，紧接着按的 Esc、方向键会被它吞掉 */}
          <DropdownMenuContent align="end" className="data-[state=closed]:animate-none">
            {folded.map(x => <DropdownMenuItem key={x.id} disabled={x.disabled} title={x.tip} className={`gap-2.5 py-2 text-[14px] max-[760px]:py-2.5 ${x.menu ? "" : UNFOLD}`} onSelect={x.run}><x.icon className="size-[18px]" /><span>{x.id === "thumbs" && x.pressed ? t.thumbsHide : x.label}</span>{x.hint && <kbd className="ml-auto pl-6 max-[760px]:hidden">{x.hint}</kbd>}</DropdownMenuItem>)}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>}
      {activePart
        ? <video ref={videoEl} key={`${id}:${partIdx}`} className="vplayer" src={activePart.url} poster={shown?.preview_url ?? undefined} controls autoPlay playsInline onKeyDown={e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight" || e.key === " ") e.preventDefault(); }} onError={() => { setPlaying(false); setPlayFailed(true); }} onEnded={() => { if (partIdx + 1 < playParts.length) setPartIdx(i => i + 1); else if (auto) { setPlaying(false); void advance().then(ok => { if (!ok) { setAuto(false); toast(t.loadFailed); } }); } }} />
        : <>
          {previewSrc
            ? <img ref={pic} key={previewSrc} src={previewSrc} alt={listed?.description ?? p?.description?.text ?? ""} data-scale={zoom.scale.toFixed(2)} onLoad={e => setLoaded({ src: previewSrc, ratio: e.currentTarget.naturalWidth / (e.currentTarget.naturalHeight || 1) })} onError={() => setLoaded({ src: previewSrc, ratio: 0 })} style={{ "--ar": ratio, ...(thumbBg && { backgroundImage: `url("${thumbBg}")` }), ...(!vid && zoomed && { transform: `translate3d(${zoom.x}px, ${zoom.y}px, 0) scale(${zoom.scale})`, cursor: dragging ? "grabbing" : "grab" }) } as CSSProperties} width={showingOriginal ? undefined : (shown?.width ?? undefined)} height={showingOriginal ? undefined : (shown?.height ?? undefined)} draggable={false} />
            : (vid && !failed ? <Film className="size-12 text-white/35" aria-hidden="true" /> : <p className="soft">{failed ? t.loadFailed : t.noPreview}</p>)}
          {vid && !playFailed && playParts.length > 0 && <div className="vplay-wrap">
            <button type="button" className="vplay" aria-label={originalLabel ?? t.playVideo} title={originalTitle ?? t.playVideoHint} onClick={() => { setPartIdx(0); setPlaying(true); }}><Play className="size-8 translate-x-0.5" fill="currentColor" /></button>
            {originalLabel && <p className="vplay-hint num" aria-hidden="true" onClick={() => { setPartIdx(0); setPlaying(true); }}>{originalLabel}</p>}
          </div>}
          {(videoNotice || smallNote) && <p className="vnotice" role="status">{videoNotice}{smallNote && <span className="block">{smallNote}{smallState?.state === "none" && p && <button type="button" className="ml-1.5 py-0.5 font-medium underline underline-offset-2" onClick={() => go(folderUrl(p.folder.id, p.folder.dir))}>{t.smallGo}</button>}</span>}</p>}
        </>}
      <Button variant="ghost" size="icon" className="turn left size-11 rounded-lg text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 disabled:opacity-0 max-[760px]:hidden" aria-label={t.previous} disabled={!ends.prev} onClick={() => void move(-1)}><ChevronLeft className="size-7" /></Button>
      <Button variant="ghost" size="icon" className="turn right size-11 rounded-lg text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 disabled:opacity-0 max-[760px]:hidden" aria-label={t.next} disabled={!ends.next} onClick={() => void move(1)}><ChevronRight className="size-7" /></Button>
      {burst.length > 0 && <Strip burst={burst} start={detail!.similar.burst_start} total={detail!.similar.burst_total} id={id} onMove={onMove} />}
    </div>
    {film === "on" && <Filmstrip key={narrow ? "bottom" : side} source={source} id={anchor} side={narrow ? "bottom" : side} movable={!narrow} onMove={n => { if (n !== id) onMove(n); box.current?.focus({ preventScroll: true }); }} onSide={setSide} onHide={() => setFilm("off")} />}
    {infoOpen && <aside className="details" aria-label={t.info}>{p && <Details key={p.id} p={p} singleFolder={singleFolder} readonly={readonly} viewOriginal={viewOriginal} onViewOriginal={switchOriginal} onChange={d => { if (d.preview_url !== detail?.preview_url) setZoom(FIT); setDetail(d); source.patch([d.id], { taken: d.taken, adjusted: d.adjusted, edited: d.edited, small_url: d.small_url, thumb_url: d.thumb_url, preview_url: d.preview_url, color: d.color, width: d.width, height: d.height, place_name: d.place_name, place_inferred: d.place_inferred, description: d.description?.text ?? null, video: d.video }); }} />}</aside>}
  </div>;
}

function DownloadButton({ available, files, isVideo, edited, render, adjustment }: { available: boolean; files: PhotoFile[] | null; isVideo?: boolean; edited: boolean; render: PhotoRender | null; adjustment: PhotoDetail["adjustment"] }) {
  const cls = "size-10 max-[760px]:size-11 rounded-lg text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15";
  const label = isVideo ? t.downloadVideo : t.download;
  const showEdited = Boolean(!isVideo && edited);
  const canDownloadEdited = Boolean(showEdited && render?.full && render.current && render.download_url);
  if (!available && !canDownloadEdited) {
    return <Button variant="ghost" size="icon" className={`${cls} opacity-45`} aria-disabled="true" aria-label={t.downloadOffline} title={t.downloadOffline} onClick={() => toast(t.downloadOffline)}><Download className="size-5" /></Button>;
  }
  if ((!files || files.length === 0) && !showEdited) {
    return <Button variant="ghost" size="icon" className={cls} disabled aria-label={label} title={label}><Download className="size-5" /></Button>;
  }
  if (!showEdited && !adjustment && files && files.length === 1) {
    return <Button variant="ghost" size="icon" className={cls} aria-label={label} title={label} onClick={() => void downloadUrl(files[0]!.download_url)}><Download className="size-5" /></Button>;
  }
  return <DropdownMenu>
    <DropdownMenuTrigger asChild>
      <Button variant="ghost" size="icon" className={cls} aria-label={label} title={label}><Download className="size-5" /></Button>
    </DropdownMenuTrigger>
    <DropdownMenuContent align="end" className="min-w-56">
      {showEdited && (canDownloadEdited
        ? <DropdownMenuItem className="justify-between gap-4 py-2 text-[14px]" onSelect={() => void downloadUrl(render!.download_url!)}>
            <span>{t.downloadEdited}</span>
            <span className="num text-[13px] text-muted-foreground">{size(render!.size)}</span>
          </DropdownMenuItem>
        : <DropdownMenuItem disabled className="py-2 text-[14px]">{t.editedPreparing}</DropdownMenuItem>)}
      {adjustment && <DropdownMenuItem className="justify-between gap-4 py-2 text-[14px]" onSelect={() => void downloadAdjusted(adjustment.download_url)}>
        <span>{t.downloadAdjusted}</span>
        <span className="num text-[13px] text-muted-foreground">{adjustment.download_edge ? t.pixels(adjustment.download_edge) : t.fullSize}</span>
      </DropdownMenuItem>}
      {(showEdited || adjustment) && files && files.length > 0 && <DropdownMenuSeparator />}
      {files?.map(f => available
        ? <DropdownMenuItem key={f.id} className="justify-between gap-4 py-2 text-[14px]" onSelect={() => void downloadUrl(f.download_url)}>
            <span>{fileFormat(f)}</span>
            <span className="num text-[13px] text-muted-foreground">{size(f.size)}</span>
          </DropdownMenuItem>
        : <DropdownMenuItem key={f.id} disabled className="justify-between gap-4 py-2 text-[14px]">
            <span>{fileFormat(f)}</span>
            <span className="text-[13px] text-muted-foreground">{t.st_offline}</span>
          </DropdownMenuItem>)}
    </DropdownMenuContent>
  </DropdownMenu>;
}

function Strip({ burst, start, total, id, onMove }: { burst: Photo[]; start: number; total: number; id: number; onMove(id: number): void }) {
  const now = useRef<HTMLButtonElement>(null);
  useEffect(() => { now.current?.scrollIntoView({ inline: "center", block: "nearest" }); }, [id, start]); // 新版 Chrome 会返回 Promise，不能当清理函数交出去
  return <div className="strip" role="group" aria-label={t.burstAll} onTouchStart={e => e.stopPropagation()}>{burst.map((x, i) => <button key={x.id} ref={x.id === id ? now : undefined} aria-label={t.burstNth(start + i + 1, total)} aria-pressed={x.id === id} onClick={() => onMove(x.id)}>
    {(x.small_url ?? x.thumb_url) && <img src={(x.small_url ?? x.thumb_url)!} alt="" loading="lazy" draggable={false} />}{x.starred && <Star size={12} />}</button>)}</div>;
}

function Details({ p, singleFolder, readonly, viewOriginal, onViewOriginal, onChange }: { p: PhotoDetail; singleFolder?: boolean; readonly?: boolean; viewOriginal: boolean; onViewOriginal(v: boolean): void; onChange(d: PhotoDetail): void }) {
  const can = useCan();
  const spec = useLookSpec();
  const [editing, edit] = useState(false), [value, set] = useState(""), [error, fail] = useState(""), [adjustError, failAdjust] = useState("");
  const c = p.camera, where = place(p.place);
  const [scopes, offer] = useState<ClockScope[]>([]), [scope, pick] = useState("");
  const begin = () => { set(p.taken.at.slice(0, 19)); pick(""); offer([]); edit(true); if (!readonly) void api.clockScopes(p.id).then(offer, () => undefined); };
  const save = async (taken_at: string | null) => { try { onChange(taken_at && scope ? await api.fixClock(p.id, taken_at, scope) : await api.edit(p.id, { taken_at })); edit(false); fail(""); } catch (e) { fail((e as Error).message); } };
  const keep = async (keep_original: boolean) => { try { onChange(await api.edit(p.id, { keep_original })); failAdjust(""); } catch (e) { failAdjust((e as Error).message); } };
  const shot = c && [c.focal_mm && `${+c.focal_mm.toFixed(1)}mm`, c.fnumber && `f/${c.fnumber}`, c.exposure_s && shutter(c.exposure_s), c.iso && `ISO ${c.iso}`].filter(Boolean).join("   ");
  const videoFiles = p.video ? p.files.filter(f => f.kind === "video") : [];
  const main = videoFiles[0] ?? p.files[0];
  const totalBytes = videoFiles.length > 1 ? videoFiles.reduce((acc, f) => acc + f.size, 0) : (main?.size ?? 0);
  const videoSpecs = p.video ? [
    duration(p.video.duration),
    p.video.width && p.video.height && `${p.video.width} × ${p.video.height}`,
    p.video.fps && `${+p.video.fps.toFixed(2)} fps`,
    formatCodec(p.video.codec),
    p.video.hdr && (p.video.hdr === "dolby_vision" ? "Dolby Vision" : "HDR"),
  ].filter(Boolean).join(" · ") : "";
  const ViewerDate = spec.ViewerDate;
  const editForm = <form onSubmit={e => { e.preventDefault(); void save(value); }}>
    <Input type="datetime-local" step="1" required aria-label={t.fixTime} value={value} onChange={e => set(e.target.value)} autoFocus />
    {scopes.length > 0 && <fieldset className="mt-3"><legend className="mb-2 text-sm text-muted-foreground">{t.clockScope}</legend>
      <RadioGroup value={scope} onValueChange={pick} className="gap-2">
        {[{ scope: "", photos: 1 }, ...scopes].map(s => {
          const rid = `scope-${s.scope || "one"}`;
          return <div key={s.scope} className="flex items-center gap-2.5 min-h-[30px]">
            <RadioGroupItem value={s.scope} id={rid} />
            <Label htmlFor={rid} className="text-[15px] font-normal cursor-pointer">{s.scope ? t[`scope_${s.scope as ClockScope["scope"]}`](s.photos) : t.scope_one}</Label>
          </div>;
        })}
      </RadioGroup></fieldset>}
    <div className="acts"><Button type="submit">{t.save}</Button><Button type="button" variant="secondary" onClick={() => edit(false)}>{t.cancel}</Button></div>
    <ErrorMsg>{error}</ErrorMsg>
  </form>;
  return <>
    <ViewerDate photo={p} editing={editing} readonly={!can("info")} onBeginEdit={begin} onUndoFix={() => void save(null)} editForm={editForm} />
    <section><MapPin size={18} /><div>
      {where ? <p>{where}{(p.place!.inferred || p.place!.name_inferred) && <Badge variant="outline" className="ml-2 border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedPlace}</Badge>}</p> : p.place?.lat != null ? <p className="num">{p.place.lat.toFixed(4)}, {p.place.lon!.toFixed(4)}</p> : <p className="soft">{t.noPlace}</p>}
      {can("info") && <PlaceEditor p={p} onChange={onChange} />}
    </div></section>
    {(can("info") || p.description) && <NoteSection p={p} readonly={!can("info")} onChange={onChange} />}
    {p.people.length > 0 && <section><UsersRound size={18} /><div><p className="chips">{p.people.map(x => <Button key={x.id} variant="link" className="h-auto p-0 text-sm font-normal" onClick={() => go(`/people/${x.id}`)}>{x.name ?? t.whoIsThis}</Button>)}</p></div></section>}
    {p.video && videoSpecs && <section><Film size={18} /><div><p>{t.video}</p><p className="soft num">{videoSpecs}</p></div></section>}
    {c?.name && <section><Aperture size={18} /><div><p>{c.name}</p>{c.lens && <p className="soft">{c.lens}</p>}{shot && <p className="soft num shot">{shot}</p>}</div></section>}
    {main && <section><File size={18} /><div><p className="path">{main.rel_path.split("/").at(-1)}</p>
      <p><Button variant="link" className="h-auto p-0 text-left text-sm font-normal whitespace-normal path" title={t.openFolder} onClick={() => go(folderUrl(singleFolder && !p.folder.dir ? null : p.folder.id, p.folder.dir))}>{asPath([p.folder.path ?? p.folder.name, p.folder.dir].filter(Boolean).join("/"))}</Button></p>
      <p className="soft num">{[c?.width && c.height && !p.video && `${c.width} × ${c.height}`, size(totalBytes), videoFiles.length > 1 && t.videoParts(videoFiles.length)].filter(Boolean).join(lang === "en" ? ", " : "，")}</p></div></section>}
    {p.copies.length > 0 && <section><Copy size={18} /><div><p>{t.copiesAlso(p.copies.length)}</p>{p.copies.slice(0, 5).map(c => <p key={c.photo_id} className="soft path">{asPath(`${c.path}/${c.name}`)}</p>)}</div></section>}
    {p.similar.small.length > 0 && <section><Images size={18} /><div><p>{t.smallAlso(p.similar.small.length)}</p>{p.similar.small.slice(0, 5).map(c => <p key={c.photo_id} className="soft path">{asPath(`${c.path}/${c.name}`)}</p>)}</div></section>}
    {!p.video && p.edits?.length > 0 && (() => {
      const ed = p.edits.find(e => e.file_id != null && e.file_id === p.file?.id) ?? p.edits[0]!;
      return <section><SlidersHorizontal size={18} /><div>
        <p>{t.editedInRawLab}</p>
        <p className="soft num">{[ed.summary?.look, formatEditTime(ed.updated_at)].filter(Boolean).join(" · ")}</p>
        {p.render && <ToggleGroup type="single" variant="segmented" value={viewOriginal ? "original" : "edited"} onValueChange={v => { if (v) onViewOriginal(v === "original"); }} aria-label={t.editedInRawLab} className="mt-2">
          <ToggleGroupItem value="edited">{t.adjustedView}</ToggleGroupItem>
          <ToggleGroupItem value="original">{t.originalView}</ToggleGroupItem>
        </ToggleGroup>}
      </div></section>;
    })()}
    {!p.video && !p.render && p.adjustment && <section><SlidersHorizontal size={18} /><div><p>{t.autoAdjust}</p>
      <p className="soft num">{p.adjustment.changes.map(x => `${t[`adj_${x.field}`]} ${amount(x.field, x.value)}`).join("，")}</p>
      {!readonly && <ToggleGroup type="single" variant="segmented" value={p.adjustment.keep_original ? "original" : "adjusted"} onValueChange={v => { if (v) void keep(v === "original"); }} aria-label={t.autoAdjust} className="mt-2">
        <ToggleGroupItem value="adjusted">{t.adjustedView}</ToggleGroupItem>
        <ToggleGroupItem value="original">{t.originalView}</ToggleGroupItem>
      </ToggleGroup>}
      <ErrorMsg>{adjustError}</ErrorMsg></div></section>}
    {!p.available && <p className="note">{t.offlinePhoto}</p>}
  </>;
}

function NoteSection({ p, readonly, onChange }: { p: PhotoDetail; readonly?: boolean; onChange(d: PhotoDetail): void }) {
  const trigger = useRef<HTMLButtonElement>(null);
  const [editing, setEditing] = useState(false), [value, setValue] = useState(""), [saving, setSaving] = useState(false), [error, setError] = useState("");
  const [modelOpen, setModelOpen] = useState(false);
  const manual = p.description?.source === "manual", modelText = p.description?.model_text ?? (p.description?.source === "model" ? p.description.text : null);
  const begin = () => { setValue(manual ? p.description!.text : ""); setError(""); setEditing(true); };
  const close = () => { setEditing(false); requestAnimationFrame(() => trigger.current?.focus()); };
  const save = async (text: string | null) => {
    setSaving(true); setError("");
    try { onChange(await api.edit(p.id, { description: text })); close(); }
    catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  };
  return <section><MessageSquareText size={18} /><div>
    {editing ? <form onSubmit={e => { e.preventDefault(); void save(value.trim() || null); }}>
      <textarea className="w-full rounded-md border border-input bg-transparent px-3 py-2 text-[15px] leading-snug text-foreground placeholder:text-muted-foreground focus-visible:outline-2 focus-visible:outline-ring resize-y" rows={3} maxLength={5000} aria-label={t.writeNote} placeholder={t.noteHint} value={value} autoFocus onFocus={e => e.currentTarget.scrollIntoView({ block: "center" })} onChange={e => setValue(e.target.value)} onKeyDown={e => {
        if (e.nativeEvent.isComposing) return;
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
        else if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void save(value.trim() || null); }
      }} />
      <div className="acts">
        <Button type="submit" disabled={saving}>{t.save}</Button>
        <Button type="button" variant="secondary" disabled={saving} onClick={close}>{t.cancel}</Button>
        {manual && <Button type="button" variant="ghost" disabled={saving} onClick={() => void save(null)}>{t.clearNote}</Button>}
      </div>
      <ErrorMsg>{error}</ErrorMsg>
    </form> : <>
      {manual && <p className="whitespace-pre-wrap">{p.description!.text}</p>}
      {!manual && modelText && <><p className="whitespace-pre-wrap">{modelText}</p><p className="soft small mt-1">{t.modelSaid}</p></>}
      {!readonly && <p className={manual || modelText ? "mt-1" : undefined}>
        <Button ref={trigger} variant="link" className="h-auto p-0 mr-3.5 text-sm font-normal" onClick={begin}>{t.writeNote}</Button>
        {manual && <Button variant="link" className="h-auto p-0 text-sm font-normal" onClick={() => void save(null)}>{t.clearNote}</Button>}
      </p>}
      {manual && modelText && <Collapsible open={modelOpen} onOpenChange={setModelOpen} className="mt-2">
        <CollapsibleTrigger asChild>
          <Button variant="link" className="h-auto p-0 text-sm font-normal text-muted-foreground gap-1">
            <ChevronDown className={modelOpen ? "size-3.5 rotate-180" : "size-3.5"} />{modelOpen ? t.hideModelNote : t.showModelNote}
          </Button>
        </CollapsibleTrigger>
        <CollapsibleContent className="mt-1.5">
          <Separator className="mb-2" />
          <p className="soft text-sm whitespace-pre-wrap">{modelText}</p>
          <p className="soft small mt-1">{t.modelSaid}</p>
        </CollapsibleContent>
      </Collapsible>}
      <ErrorMsg>{error}</ErrorMsg>
    </>}
  </div></section>;
}

function PlaceEditor({ p, onChange }: { p: PhotoDetail; onChange(d: PhotoDetail): void }) {
  const trigger = useRef<HTMLButtonElement>(null), composing = useRef(false);
  const timer = useRef<number | null>(null), gen = useRef(0);
  const inflight = useRef<{ q: string; promise: Promise<PlaceCandidate[]>; stop: AbortController } | null>(null);
  const [editing, setEditing] = useState(false), [q, setQ] = useState("");
  const [result, setResult] = useState<{ q: string; items: PlaceCandidate[] } | null>(null);
  const [active, setActive] = useState(0), [saving, setSaving] = useState(false), [error, setError] = useState("");
  const typed = q.trim(), fresh = result?.q === typed, items = fresh ? result.items : [];
  const cancelPending = () => {
    if (timer.current !== null) { clearTimeout(timer.current); timer.current = null; }
    inflight.current?.stop.abort();
    inflight.current = null;
  };
  const close = () => {
    gen.current++;
    cancelPending();
    setEditing(false); setQ(""); setResult(null); setSaving(false);
    requestAnimationFrame(() => trigger.current?.focus());
  };
  useEffect(() => {
    if (!editing) return;
    cancelPending();
    const run = () => {
      timer.current = null;
      const stop = new AbortController();
      const promise = api.places(typed, stop.signal);
      inflight.current = { q: typed, promise, stop };
      void promise.then(list => {
        if (inflight.current?.promise === promise) inflight.current = null;
        setResult({ q: typed, items: list });
        setActive(0);
      }, () => {
        if (inflight.current?.promise === promise) inflight.current = null;
      });
    };
    if (typed) timer.current = window.setTimeout(run, 120);
    else run();
    return cancelPending;
  }, [editing, typed]);

  const save = async (next: { country?: string | null; province?: string | null; city?: string | null } | null) => {
    const id = gen.current;
    setSaving(true); setError("");
    try {
      const updated = await api.edit(p.id, { place: next });
      if (gen.current !== id) return;
      onChange(updated); close();
    } catch (e) {
      if (gen.current === id) { setError((e as Error).message); setSaving(false); }
    }
  };
  const options: ({ kind: "pick"; item: PlaceCandidate } | { kind: "typed"; text: string })[] = [
    ...items.map(item => ({ kind: "pick" as const, item })),
    ...(typed ? [{ kind: "typed" as const, text: typed }] : []),
  ];
  const choose = (opt: (typeof options)[number]) => {
    if (opt.kind === "pick") void save({ country: opt.item.country, province: opt.item.province, city: opt.item.city });
    else void save({ city: opt.text });
  };
  // 按回车时若当前输入的候选还没回来，先等它回来再决定选候选还是按自定义城市保存
  const submit = async () => {
    if (saving) return;
    if (fresh) {
      const pick = options[active] ?? options[0];
      if (pick) choose(pick);
      return;
    }
    const id = gen.current;
    setSaving(true); setError("");
    try {
      let list: PlaceCandidate[];
      if (inflight.current?.q === typed) {
        list = await inflight.current.promise;
      } else {
        cancelPending();
        const stop = new AbortController();
        const promise = api.places(typed, stop.signal);
        inflight.current = { q: typed, promise, stop };
        list = await promise;
        if (inflight.current?.promise === promise) inflight.current = null;
      }
      if (gen.current !== id) return;
      setResult({ q: typed, items: list });
      setActive(0);
      if (list[0]) await save({ country: list[0].country, province: list[0].province, city: list[0].city });
      else if (typed) await save({ city: typed });
      else setSaving(false);
    } catch (e) {
      if (gen.current === id) { setError((e as Error).message); setSaving(false); }
    }
  };

  if (!editing) {
    return <>
      <p className="mt-1">
        <Button ref={trigger} variant="link" className="h-auto p-0 mr-3.5 text-sm font-normal" onClick={() => { setQ(""); setResult(null); setError(""); setEditing(true); }}>{t.fixPlace}</Button>
        {p.place?.source === "manual" && <Button variant="link" className="h-auto p-0 text-sm font-normal" disabled={saving} onClick={() => void save(null)}>{t.undoPlace}</Button>}
      </p>
      <ErrorMsg>{error}</ErrorMsg>
    </>;
  }
  return <form onSubmit={e => { e.preventDefault(); if (!composing.current) void submit(); }}>
    <Input autoFocus aria-label={t.fixPlace} placeholder={t.placeHint} value={q} disabled={saving} onFocus={e => e.currentTarget.scrollIntoView({ block: "center" })} onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }} onChange={e => setQ(e.target.value)} onKeyDown={e => {
      if (e.nativeEvent.isComposing) return;
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === "Enter") { e.preventDefault(); void submit(); }
      else if (e.key === "ArrowDown" && options.length) { e.preventDefault(); setActive(i => (i + 1) % options.length); }
      else if (e.key === "ArrowUp" && options.length) { e.preventDefault(); setActive(i => (i - 1 + options.length) % options.length); }
    }} />
    {options.length > 0 && <div role="listbox" aria-label={t.placeHint} className="mt-1.5 grid gap-0.5 rounded-lg border border-border bg-popover p-1">
      {options.map((opt, i) => <Button key={opt.kind === "pick" ? `${opt.item.country ?? ""}|${opt.item.province ?? ""}|${opt.item.city ?? ""}|${i}` : `typed:${opt.text}`} type="button" variant="ghost" role="option" aria-selected={i === active} disabled={saving} className={i === active ? "h-auto min-h-9 w-full justify-start whitespace-normal px-2.5 py-1.5 text-left text-sm font-normal bg-accent text-accent-foreground" : "h-auto min-h-9 w-full justify-start whitespace-normal px-2.5 py-1.5 text-left text-sm font-normal"} onMouseEnter={() => setActive(i)} onClick={() => choose(opt)}>
        {opt.kind === "pick" ? opt.item.name : t.useTypedPlace(opt.text)}
      </Button>)}
    </div>}
    <div className="acts"><Button type="button" variant="secondary" onClick={close}>{t.cancel}</Button></div>
    <ErrorMsg>{error}</ErrorMsg>
  </form>;
}
