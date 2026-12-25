import { ChevronLeft, ChevronRight, Pause, Play, SlidersHorizontal, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api } from "./api";
import { t } from "./i18n";
import {
  ambientBackground, checkServerHealth, exitFullscreen, isLandscapeViewport, playableVideoParts,
  readSlideshowPrefs, saveSlideshowPrefs, SlideDeck, SlidePreloader, slidePhotoUrl,
  SLIDESHOW_INTERVALS, type Slide, type SlideshowInterval, type SlideshowPrefs,
} from "./lib/slideshow";
import { readLook, readTheme, resolveTheme, syncThemeColor, themeColor } from "./lib/theme";
import type { Filters, Photo } from "./types";

interface Props { filters: Filters; onClose(): void }

const FADE_MS = 520;
const HIDE_CONTROLS_MS = 3000;
const RETRY_OFFLINE_MS = 1500;
const MAX_BAD_SKIPS = 20;
const CTRL_BTN = "size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15";
const prefersReducedMotion = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

function formatDay(p: Photo): string {
  const raw = p.taken?.at?.slice(0, 10);
  if (!raw || raw.length < 10) return "";
  const d = new Date(`${raw}T12:00`);
  return Number.isNaN(d.getTime()) ? "" : t.day(d);
}

function ratioStyle(ratio: number | null): CSSProperties | undefined {
  return ratio && Number.isFinite(ratio) && ratio > 0 ? { "--ar": String(ratio) } as CSSProperties : undefined;
}

function SlideImage({ photo, className }: { photo: Photo; className?: string }) {
  const url = slidePhotoUrl(photo);
  const initial = photo.width && photo.height ? photo.width / photo.height : null;
  const [ratio, setRatio] = useState<number | null>(initial);
  const imgRef = useRef<HTMLImageElement>(null);
  const sync = useCallback((el: HTMLImageElement | null) => {
    if (!el || el.naturalWidth <= 0 || el.naturalHeight <= 0) return;
    const next = el.naturalWidth / el.naturalHeight;
    setRatio(cur => (cur && Math.abs(cur - next) < 0.005 ? cur : next));
  }, []);
  useEffect(() => {
    setRatio(initial);
    if (imgRef.current?.complete) sync(imgRef.current);
  }, [photo.id, url, initial, sync]);
  if (!url) return null;
  return <img ref={imgRef} src={url} className={className} style={ratioStyle(ratio)} alt={photo.description ?? ""} draggable={false} onLoad={e => sync(e.currentTarget)} />;
}

export function Slideshow({ filters, onClose }: Props) {
  const rootRef = useRef<HTMLDivElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const pauseBtnRef = useRef<HTMLButtonElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const fromRef = useRef(document.activeElement as HTMLElement | null);

  const [prefs, setPrefs] = useState<SlideshowPrefs>(readSlideshowPrefs);
  const [landscape, setLandscape] = useState(() => isLandscapeViewport(window.innerWidth, window.innerHeight));
  const [active, setActive] = useState<Slide | null>(null);
  const [exiting, setExiting] = useState<Slide | null>(null);
  const [paused, setPaused] = useState(false);
  const [controlsVisible, setControlsVisible] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [empty, setEmpty] = useState(false);
  const [offlineWaiting, setOfflineWaiting] = useState(false);
  const [videoPartIdx, setVideoPartIdx] = useState(0);
  const [videoFailed, setVideoFailed] = useState(false);
  const [videoRatio, setVideoRatio] = useState<number | null>(null);
  const [canPrev, setCanPrev] = useState(false);

  const deckRef = useRef<SlideDeck | null>(null);
  const preloaderRef = useRef<SlidePreloader | null>(null);
  const stopRef = useRef<AbortController | null>(null);
  const fadeTimer = useRef(0), hideTimer = useRef(0), turnRef = useRef(0);
  const lastMouse = useRef<{ x: number; y: number } | null>(null);
  const advancing = useRef(false);
  const wasFullscreen = useRef(!!document.fullscreenElement);
  const filterKey = useMemo(() => JSON.stringify(filters), [filters]);

  const live = useRef({ prefs, landscape, paused, settingsOpen, active, onClose });
  live.current = { prefs, landscape, paused, settingsOpen, active, onClose };

  const syncPreload = useCallback(async (cur: Slide | null) => {
    const deck = deckRef.current, preloader = preloaderRef.current, signal = stopRef.current?.signal;
    if (!deck || !preloader || signal?.aborted) return;
    try {
      const upcoming = await deck.peek(2, live.current.landscape, signal);
      if (signal?.aborted) return;
      const keep = cur ? cur.photos.map(slidePhotoUrl).filter((u): u is string => !!u) : [];
      const nextUrls = upcoming.flatMap(s => s.photos.map(slidePhotoUrl)).filter((u): u is string => !!u);
      preloader.sync(keep, nextUrls);
    } catch { /* 断网留待重试，不打断当前照片 */ }
  }, []);

  const showSlide = useCallback((slide: Slide) => {
    clearTimeout(fadeTimer.current);
    const prev = live.current.active;
    if (prev && prev.key !== slide.key && !prefersReducedMotion()) {
      setExiting(prev);
      fadeTimer.current = window.setTimeout(() => setExiting(null), FADE_MS);
    } else {
      setExiting(null);
    }
    const v = slide.photos.length === 1 ? slide.photos[0] : null;
    const vw = v?.video?.width ?? v?.width, vh = v?.video?.height ?? v?.height;
    setActive(slide);
    setVideoPartIdx(0);
    setVideoFailed(false);
    setVideoRatio(vw && vh ? vw / vh : null);
    setOfflineWaiting(false);
    setCanPrev(deckRef.current?.canPrev ?? false);
    void syncPreload(slide);
  }, [syncPreload]);

  const stepNext = useCallback(async (manual = false) => {
    const deck = deckRef.current, preloader = preloaderRef.current, signal = stopRef.current?.signal;
    if (!deck || !preloader || advancing.current || signal?.aborted) return;
    if (deck.isSingleSlideLibrary(live.current.landscape) && live.current.active) return;
    const myTurn = turnRef.current;
    advancing.current = true;
    try {
      for (let skipped = 0; skipped < MAX_BAD_SKIPS; skipped++) {
        const target = (await deck.peek(1, live.current.landscape, signal))[0];
        if (signal?.aborted || myTurn !== turnRef.current) return;
        if (!target) {
          if (deck.isSingleSlideLibrary(live.current.landscape) && live.current.active) return;
          setActive(null); setExiting(null); setOfflineWaiting(false); setEmpty(true); return;
        }
        if (preloader.hasError(target)) preloader.retry(target);
        const ok = preloader.isSlideReady(target) || await preloader.waitForSlide(target);
        if (signal?.aborted || myTurn !== turnRef.current) return;
        if (!ok) {
          if (await checkServerHealth(signal) === "offline") {
            if (!signal?.aborted && myTurn === turnRef.current) setOfflineWaiting(true);
            return;
          }
          if (signal?.aborted || myTurn !== turnRef.current) return;
          // 服务端在线：单张坏图或已被删，跳过继续取下一张
          const bad = preloader.failedPhotoIds(target);
          deck.markBad(bad.length ? bad : target.photos.map(p => p.id));
          continue;
        }
        if (!manual && live.current.paused) return;
        const committed = await deck.next(live.current.landscape, signal);
        if (signal?.aborted || myTurn !== turnRef.current) return;
        if (committed) showSlide(committed);
        else { setActive(null); setExiting(null); setEmpty(true); }
        return;
      }
      // 整轮连续坏图达到上限，进入空态避免无限跳过
      setActive(null); setExiting(null); setOfflineWaiting(false); setEmpty(true);
    } catch {
      if (!signal?.aborted && myTurn === turnRef.current) setOfflineWaiting(true);
    } finally {
      advancing.current = false;
    }
  }, [showSlide]);

  const stepPrev = useCallback(() => {
    const deck = deckRef.current;
    if (!deck?.canPrev) return;
    turnRef.current++;
    const prev = deck.prev();
    if (prev) showSlide(prev);
  }, [showSlide]);

  const updatePrefs = useCallback((patch: Partial<SlideshowPrefs>) => {
    saveSlideshowPrefs(patch);
    setPrefs(old => {
      if (patch.shuffle !== undefined && patch.shuffle !== old.shuffle && deckRef.current) {
        turnRef.current++;
        deckRef.current.setShuffle(patch.shuffle);
      }
      return { ...old, ...patch };
    });
  }, []);

  const close = useCallback(() => { exitFullscreen(); live.current.onClose(); }, []);

  useEffect(() => {
    const onResize = () => setLandscape(isLandscapeViewport(window.innerWidth, window.innerHeight));
    addEventListener("resize", onResize);
    return () => removeEventListener("resize", onResize);
  }, []);

  // 初始化队列与卸载中断控制器，并立即开播第一张
  useEffect(() => {
    const stop = new AbortController();
    stopRef.current = stop;
    deckRef.current = new SlideDeck(api, filters, live.current.prefs.shuffle);
    preloaderRef.current = new SlidePreloader();
    advancing.current = false;
    turnRef.current++;
    setActive(null); setExiting(null); setEmpty(false); setOfflineWaiting(false); setCanPrev(false);
    void stepNext(true);
    return () => {
      stop.abort();
      clearTimeout(fadeTimer.current);
      preloaderRef.current?.disposeAll();
      deckRef.current = preloaderRef.current = stopRef.current = null;
    };
  }, [filterKey, stepNext]);

  useEffect(() => { if (live.current.active) void syncPreload(live.current.active); }, [prefs.shuffle, landscape, syncPreload]);

  const singlePhoto = active?.photos.length === 1 ? active.photos[0]! : null;
  const videoParts = useMemo(
    () => (prefs.playVideo && singlePhoto?.video && singlePhoto.available !== false && !videoFailed ? playableVideoParts(singlePhoto.video) : []),
    [prefs.playVideo, singlePhoto, videoFailed],
  );
  const currentVideoPart = videoParts[videoPartIdx] ?? null;

  useEffect(() => {
    if (!active || paused || empty || currentVideoPart) return;
    const timer = window.setTimeout(() => void stepNext(false), prefs.interval * 1000);
    return () => clearTimeout(timer);
  }, [active, paused, empty, currentVideoPart, prefs.interval, stepNext]);

  useEffect(() => {
    if (!offlineWaiting || paused) return;
    const retry = () => { void stepNext(false); };
    const timer = window.setInterval(retry, RETRY_OFFLINE_MS);
    addEventListener("online", retry);
    return () => { clearInterval(timer); removeEventListener("online", retry); };
  }, [offlineWaiting, paused, stepNext]);

  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    v.muted = true;
    if (paused) v.pause();
    else void v.play().catch(err => { if (err?.name !== "AbortError") setVideoFailed(true); });
  }, [paused, currentVideoPart?.url]);

  useEffect(() => {
    const v = videoRef.current;
    return () => { if (v) { v.pause(); v.removeAttribute("src"); v.load(); } };
  }, [active?.key, videoPartIdx, currentVideoPart?.url]);

  // 屏幕常亮 Wake Lock：串行防并发重入，切回前台重新申请
  useEffect(() => {
    if (paused) return;
    const wl = (navigator as Navigator & { wakeLock?: { request(type: "screen"): Promise<{ release(): Promise<void> }> } }).wakeLock;
    if (!wl) return;
    let alive = true, requesting = false;
    let sentinel: { release(): Promise<void> } | null = null;
    const acquire = async () => {
      if (!alive || requesting || document.visibilityState !== "visible") return;
      requesting = true;
      try {
        const lock = await wl.request("screen");
        if (!alive) void lock.release().catch(() => {});
        else { void sentinel?.release().catch(() => {}); sentinel = lock; }
      } catch { /* 静默降级 */ } finally { requesting = false; }
    };
    void acquire();
    const onVis = () => { if (document.visibilityState === "visible") void acquire(); };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      alive = false;
      document.removeEventListener("visibilitychange", onVis);
      void sentinel?.release().catch(() => {});
      sentinel = null;
    };
  }, [paused]);

  useEffect(() => {
    const onFs = () => {
      if (document.fullscreenElement) wasFullscreen.current = true;
      else if (wasFullscreen.current) { wasFullscreen.current = false; live.current.onClose(); }
    };
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  const scheduleHide = useCallback(() => {
    clearTimeout(hideTimer.current);
    if (!live.current.settingsOpen) {
      hideTimer.current = window.setTimeout(() => { if (!live.current.settingsOpen) setControlsVisible(false); }, HIDE_CONTROLS_MS);
    }
  }, []);
  const revealControls = useCallback(() => { setControlsVisible(true); scheduleHide(); }, [scheduleHide]);

  // 控制条隐藏时把留在隐藏按钮上的焦点收回根容器，防止读屏焦点失联与确认键误触隐藏按钮
  useEffect(() => {
    if (!controlsVisible && controlsRef.current?.contains(document.activeElement)) {
      rootRef.current?.focus({ preventScroll: true });
    }
  }, [controlsVisible]);

  useEffect(() => {
    if (settingsOpen) { clearTimeout(hideTimer.current); setControlsVisible(true); }
    else if (controlsVisible) scheduleHide();
  }, [settingsOpen, controlsVisible, scheduleHide]);
  useEffect(() => () => clearTimeout(hideTimer.current), []);

  const bg = useMemo(() => ambientBackground(active?.photos ?? []), [active]);
  useEffect(() => { syncThemeColor(bg.color); }, [bg.color]);
  useEffect(() => {
    const back = fromRef.current;
    rootRef.current?.focus();
    return () => {
      const dark = typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches;
      syncThemeColor(themeColor(readLook(), resolveTheme(readTheme(), dark)));
      back?.focus({ preventScroll: true });
    };
  }, []);

  const handlers = useRef({ stepNext, stepPrev, close, revealControls });
  handlers.current = { stepNext, stepPrev, close, revealControls };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      handlers.current.revealControls();
      if (live.current.settingsOpen) return;
      if (e.key === "Tab") {
        const buttons = [...(rootRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled):not([tabindex="-1"])') ?? [])]
          .filter(el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden");
        // 控制条刚从隐藏变为显示，按钮要等下一帧才能接焦点；不拦下来焦点会跑到后面的页面
        if (!buttons.length) { e.preventDefault(); requestAnimationFrame(() => pauseBtnRef.current?.focus({ preventScroll: true })); return; }
        const i = buttons.indexOf(document.activeElement as HTMLElement);
        if (i < 0 || (e.shiftKey ? i <= 0 : i === buttons.length - 1)) {
          e.preventDefault();
          buttons[i < 0 ? 0 : e.shiftKey ? buttons.length - 1 : 0]?.focus();
        }
        return;
      }
      const target = e.target as HTMLElement | null;
      if (e.key === "Escape" || e.key === "GoBack" || e.key === "BrowserBack") { e.preventDefault(); handlers.current.close(); }
      else if (e.key === "ArrowRight" || e.key === "MediaTrackNext") { e.preventDefault(); void handlers.current.stepNext(true); }
      else if (e.key === "ArrowLeft" || e.key === "MediaTrackPrevious") { e.preventDefault(); handlers.current.stepPrev(); }
      else if (e.key === " " || e.key === "MediaPlayPause") { e.preventDefault(); setPaused(v => !v); }
      else if ((e.key === "Enter" || e.key === "Select") && !target?.closest("button,a,[role='switch'],[role='radio']")) { e.preventDefault(); setPaused(v => !v); }
      else if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); requestAnimationFrame(() => pauseBtnRef.current?.focus({ preventScroll: true })); }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse") return;
    if (lastMouse.current && Math.hypot(e.clientX - lastMouse.current.x, e.clientY - lastMouse.current.y) < 3) return;
    lastMouse.current = { x: e.clientX, y: e.clientY };
    revealControls();
  };

  const renderLayer = (slide: Slide, kind: "active" | "exiting") => {
    const isVideo = kind === "active" && currentVideoPart;
    return (
      <div key={slide.key} className={`ss-layer ${kind === "exiting" ? "exiting" : exiting ? "entering" : ""}`} data-slide-ids={slide.photos.map(p => p.id).join(",")}>
        <div className="ss-fit">
          {isVideo ? (
            <video
              ref={videoRef} key={`${slide.key}:${videoPartIdx}`} className="ss-video" style={ratioStyle(videoRatio)}
              src={currentVideoPart.url} poster={slidePhotoUrl(slide.photos[0]!) ?? undefined} muted autoPlay playsInline
              onLoadedMetadata={e => { const { videoWidth: w, videoHeight: h } = e.currentTarget; if (w > 0 && h > 0) setVideoRatio(w / h); }}
              onEnded={() => {
                if (videoPartIdx + 1 < videoParts.length) setVideoPartIdx(i => i + 1);
                else if (deckRef.current?.isSingleSlideLibrary(live.current.landscape)) {
                  if (videoParts.length > 1) setVideoPartIdx(0);
                  else { const v = videoRef.current; if (v) { v.currentTime = 0; void v.play().catch(() => setVideoFailed(true)); } }
                } else void stepNext(false);
              }}
              onError={() => { if (!navigator.onLine) setOfflineWaiting(true); else setVideoFailed(true); }}
            />
          ) : slide.photos.length >= 2 ? (
            <div className="ss-pair">{slide.photos.map(p => <SlideImage key={p.id} photo={p} />)}</div>
          ) : (
            <SlideImage photo={slide.photos[0]!} className="ss-img" />
          )}
        </div>
      </div>
    );
  };

  const captionItems = useMemo(() => {
    if (!prefs.caption || !active) return [];
    const raw = active.photos.map(p => ({ date: formatDay(p), place: p.place_name ?? "", inferred: Boolean(p.place_name && p.place_inferred) })).filter(c => c.date || c.place);
    return raw.length === 2 && raw[0]!.date === raw[1]!.date && raw[0]!.place === raw[1]!.place && raw[0]!.inferred === raw[1]!.inferred ? [raw[0]!] : raw;
  }, [prefs.caption, active]);

  return (
    <div
      ref={rootRef} className={controlsVisible || empty ? "slideshow" : "slideshow idle"}
      style={{ backgroundColor: bg.color, backgroundImage: bg.background }}
      role="dialog" aria-modal="true" aria-label={t.ssLabel} tabIndex={-1}
      onPointerMove={onPointerMove} onPointerDown={revealControls} onTouchStart={revealControls}
    >
      <div className="ss-stage">
        {exiting && renderLayer(exiting, "exiting")}
        {active && renderLayer(active, "active")}
        {empty && <div className="ss-empty"><p>{t.ssEmpty}</p><Button variant="secondary" onClick={close}>{t.ssExit}</Button></div>}
      </div>

      {offlineWaiting && <div className="ss-status" role="status">{t.ssOffline}</div>}

      {captionItems.length > 0 && (
        <div className={settingsOpen ? "ss-caption hidden-mobile" : controlsVisible ? "ss-caption lifted" : "ss-caption"}>
          {captionItems.map((c, idx) => (
            <span key={idx} className="ss-caption-item">
              {idx > 0 && <span className="ss-caption-sep" aria-hidden="true">·</span>}
              {c.date && <span className="num">{c.date}</span>}
              {c.place && <span className={c.inferred ? "ss-place guess" : "ss-place"} title={c.inferred ? t.guessedPlace : undefined}>{c.place}</span>}
              {c.inferred && <span className="ss-guess">{t.guessedPlace}</span>}
            </span>
          ))}
        </div>
      )}

      {!empty && (
        <div ref={controlsRef} className={controlsVisible ? "ss-controls visible" : "ss-controls"} role="toolbar" aria-label={t.ssLabel} aria-hidden={!controlsVisible} onPointerDown={e => e.stopPropagation()}>
          <Button variant="ghost" size="icon" className={`${CTRL_BTN} disabled:opacity-35`} aria-label={t.previous} title={t.previous} tabIndex={controlsVisible ? 0 : -1} disabled={!canPrev} onClick={stepPrev}><ChevronLeft className="size-6" /></Button>
          <Button ref={pauseBtnRef} variant="ghost" size="icon" className={CTRL_BTN} aria-label={paused ? t.ssResume : t.ssPause} title={paused ? t.ssResume : t.ssPause} aria-pressed={paused} tabIndex={controlsVisible ? 0 : -1} onClick={() => setPaused(v => !v)}>{paused ? <Play className="size-6 translate-x-0.5" /> : <Pause className="size-6" />}</Button>
          <Button variant="ghost" size="icon" className={CTRL_BTN} aria-label={t.next} title={t.next} tabIndex={controlsVisible ? 0 : -1} onClick={() => void stepNext(true)}><ChevronRight className="size-6" /></Button>
          <Popover open={settingsOpen} onOpenChange={setSettingsOpen}>
            <PopoverTrigger asChild>
              <Button variant="ghost" size="icon" className={`${CTRL_BTN} aria-expanded:bg-white/20`} aria-label={t.ssSettings} title={t.ssSettings} tabIndex={controlsVisible ? 0 : -1}><SlidersHorizontal className="size-5" /></Button>
            </PopoverTrigger>
            <PopoverContent side="top" align="center" sideOffset={12} collisionPadding={16} className="z-50 w-[300px] max-w-[calc(100vw-32px)] grid gap-4 p-4">
              <div className="grid gap-1.5">
                <Label className="text-muted-foreground font-normal">{t.ssOrder}</Label>
                <ToggleGroup type="single" variant="segmented" value={prefs.shuffle ? "random" : "list"} onValueChange={v => { if (v) updatePrefs({ shuffle: v === "random" }); }} aria-label={t.ssOrder} className="w-full">
                  <ToggleGroupItem value="list" className="flex-1">{t.ssOrderList}</ToggleGroupItem>
                  <ToggleGroupItem value="random" className="flex-1">{t.ssOrderRandom}</ToggleGroupItem>
                </ToggleGroup>
              </div>
              <div className="grid gap-1.5">
                <Label className="text-muted-foreground font-normal">{t.ssInterval}</Label>
                <ToggleGroup type="single" variant="segmented" value={String(prefs.interval)} onValueChange={v => { if (v) updatePrefs({ interval: Number(v) as SlideshowInterval }); }} aria-label={t.ssInterval} className="w-full">
                  {SLIDESHOW_INTERVALS.map(sec => <ToggleGroupItem key={sec} value={String(sec)} className="flex-1 num">{t.ssSeconds(sec)}</ToggleGroupItem>)}
                </ToggleGroup>
              </div>
              <div className="flex items-center justify-between gap-3">
                <Label htmlFor="ss-caption-toggle" className="font-normal cursor-pointer">{t.ssShowCaption}</Label>
                <Switch id="ss-caption-toggle" checked={prefs.caption} onCheckedChange={v => updatePrefs({ caption: v })} />
              </div>
              <div className="flex items-start justify-between gap-3">
                <Label htmlFor="ss-video-toggle" className="grid gap-0.5 font-normal cursor-pointer">
                  <span>{t.ssPlayVideo}</span>
                  <span className="text-xs text-muted-foreground">{t.ssPlayVideoHint}</span>
                </Label>
                <Switch id="ss-video-toggle" checked={prefs.playVideo} onCheckedChange={v => updatePrefs({ playVideo: v })} />
              </div>
            </PopoverContent>
          </Popover>
          <Button variant="ghost" size="icon" className={CTRL_BTN} aria-label={t.ssExit} title={t.ssExit} tabIndex={controlsVisible ? 0 : -1} onClick={close}><X className="size-6" /></Button>
        </div>
      )}
    </div>
  );
}
