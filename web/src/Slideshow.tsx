import { ChevronLeft, ChevronRight, Pause, Play, SlidersHorizontal, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { api } from "./api";
import { t } from "./i18n";
import {
  ambientBackground,
  exitFullscreen,
  isLandscapeViewport,
  playableVideoParts,
  readSlideshowPrefs,
  saveSlideshowPrefs,
  SlideDeck,
  SlidePreloader,
  slidePhotoUrl,
  SLIDESHOW_INTERVALS,
  type Slide,
  type SlideshowInterval,
  type SlideshowPrefs,
} from "./lib/slideshow";
import { readLook, readTheme, resolveTheme, syncThemeColor, themeColor } from "./lib/theme";
import type { Filters, Photo } from "./types";

interface Props {
  filters: Filters;
  byMonth: boolean;
  onClose(): void;
}

const FADE_MS = 520;
const HIDE_CONTROLS_MS = 3000;
const RETRY_OFFLINE_MS = 1500;
const prefersReducedMotion = () => typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
const formatDay = (p: Photo): string => {
  const raw = p.taken?.at?.slice(0, 10);
  if (!raw || raw.length < 10) return "";
  const d = new Date(`${raw}T12:00`);
  return Number.isNaN(d.getTime()) ? "" : t.day(d);
};

export function Slideshow({ filters, byMonth, onClose }: Props) {
  const rootRef = useRef<HTMLDivElement>(null);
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
  const [canPrev, setCanPrev] = useState(false);

  const prefsRef = useRef(prefs);
  prefsRef.current = prefs;
  const landscapeRef = useRef(landscape);
  landscapeRef.current = landscape;
  const pausedRef = useRef(paused);
  pausedRef.current = paused;
  const settingsOpenRef = useRef(settingsOpen);
  settingsOpenRef.current = settingsOpen;
  const activeRef = useRef(active);
  activeRef.current = active;
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const filterKey = useMemo(() => JSON.stringify([filters, byMonth]), [filters, byMonth]);
  const deckRef = useRef<SlideDeck | null>(null);
  const preloaderRef = useRef<SlidePreloader | null>(null);
  const fadeTimerRef = useRef(0);
  const hideTimerRef = useRef(0);
  const lastMouseRef = useRef<{ x: number; y: number } | null>(null);
  const advancingRef = useRef(false);
  const turnRef = useRef(0);
  const wasFullscreenRef = useRef(!!document.fullscreenElement);

  const updatePrefs = useCallback((patch: Partial<SlideshowPrefs>) => {
    saveSlideshowPrefs(patch);
    setPrefs(old => {
      const next = { ...old, ...patch };
      if (patch.shuffle !== undefined && patch.shuffle !== old.shuffle && deckRef.current) {
        turnRef.current++;
        deckRef.current.setShuffle(patch.shuffle);
      }
      return next;
    });
  }, []);

  const syncPreload = useCallback(async (cur: Slide | null, signal?: AbortSignal) => {
    const deck = deckRef.current;
    const preloader = preloaderRef.current;
    if (!deck || !preloader) return;
    try {
      const upcoming = await deck.peek(2, landscapeRef.current, signal);
      const keep = cur ? cur.photos.map(slidePhotoUrl).filter((u): u is string => !!u) : [];
      const nextUrls = upcoming.flatMap(s => s.photos.map(slidePhotoUrl)).filter((u): u is string => !!u);
      preloader.sync(keep, nextUrls);
    } catch {
      // 断网时留待重试，不打断当前显示的照片
    }
  }, []);

  const showSlide = useCallback((slide: Slide) => {
    clearTimeout(fadeTimerRef.current);
    const prev = activeRef.current;
    if (prev && prev.key !== slide.key && !prefersReducedMotion()) {
      setExiting(prev);
      fadeTimerRef.current = window.setTimeout(() => setExiting(null), FADE_MS);
    } else {
      setExiting(null);
    }
    setActive(slide);
    setVideoPartIdx(0);
    setVideoFailed(false);
    setOfflineWaiting(false);
    setCanPrev(deckRef.current?.canPrev ?? false);
    void syncPreload(slide);
  }, [syncPreload]);

  const stepNext = useCallback(async (manual = false) => {
    const deck = deckRef.current;
    const preloader = preloaderRef.current;
    if (!deck || !preloader || advancingRef.current) return;
    if (deck.isSingleSlideLibrary(landscapeRef.current) && activeRef.current) return;
    const myTurn = turnRef.current;
    advancingRef.current = true;
    try {
      const upcoming = await deck.peek(1, landscapeRef.current);
      if (myTurn !== turnRef.current) return;
      const target = upcoming[0];
      if (!target) {
        setEmpty(true);
        return;
      }
      if (preloader.hasError(target)) {
        preloader.retry(target);
      }
      if (!preloader.isSlideReady(target)) {
        const ok = await preloader.waitForSlide(target);
        if (myTurn !== turnRef.current) return;
        if (!ok) {
          setOfflineWaiting(true);
          return;
        }
      }
      // 等待加载期间如果用户暂停了自动播放，保持在当前这张不切换
      if (!manual && pausedRef.current) return;
      const committed = await deck.next(landscapeRef.current);
      if (myTurn !== turnRef.current) return;
      if (committed) showSlide(committed);
    } catch {
      if (myTurn === turnRef.current) setOfflineWaiting(true);
    } finally {
      advancingRef.current = false;
    }
  }, [showSlide]);

  const stepPrev = useCallback(() => {
    const deck = deckRef.current;
    if (!deck || !deck.canPrev) return;
    turnRef.current++;
    const prev = deck.prev();
    if (prev) showSlide(prev);
  }, [showSlide]);

  const close = useCallback(() => {
    exitFullscreen();
    onCloseRef.current();
  }, []);

  // 监听窗口宽高以决定横屏双竖图并排
  useEffect(() => {
    const onResize = () => setLandscape(isLandscapeViewport(window.innerWidth, window.innerHeight));
    addEventListener("resize", onResize);
    return () => removeEventListener("resize", onResize);
  }, []);

  // 初始化队列与预加载器，加载第一张即开播
  useEffect(() => {
    const stop = new AbortController();
    const deck = new SlideDeck(api, filters, byMonth, prefsRef.current.shuffle);
    const preloader = new SlidePreloader();
    deckRef.current = deck;
    preloaderRef.current = preloader;
    setActive(null);
    setExiting(null);
    setEmpty(false);
    setOfflineWaiting(false);
    setCanPrev(false);

    const boot = async () => {
      try {
        const first = await deck.next(landscapeRef.current, stop.signal);
        if (stop.signal.aborted) return;
        if (!first) {
          setEmpty(true);
          return;
        }
        const ok = await preloader.waitForSlide(first);
        if (stop.signal.aborted) return;
        showSlide(first);
        if (!ok) setOfflineWaiting(true);
      } catch {
        if (!stop.signal.aborted) setOfflineWaiting(true);
      }
    };
    void boot();

    return () => {
      stop.abort();
      clearTimeout(fadeTimerRef.current);
      preloader.disposeAll();
      deckRef.current = null;
      preloaderRef.current = null;
    };
    // filterKey 变化时重建队列
  }, [filterKey, showSlide]);

  // 切随机/顺序或横竖屏变化时立即刷新后面两张预加载
  useEffect(() => {
    if (activeRef.current) void syncPreload(activeRef.current);
  }, [prefs.shuffle, landscape, syncPreload]);

  // 当前画面是否正在播放视频
  const singlePhoto = active && active.photos.length === 1 ? active.photos[0]! : null;
  const videoParts = useMemo(
    () => (prefs.playVideo && singlePhoto?.video && !videoFailed ? playableVideoParts(singlePhoto.video) : []),
    [prefs.playVideo, singlePhoto, videoFailed],
  );
  const isPlayingVideo = videoParts.length > 0;
  const currentVideoPart = isPlayingVideo ? (videoParts[videoPartIdx] ?? null) : null;

  // 自动换图定时器（视频播放时由 onEnded 接管，不按秒数打断）
  useEffect(() => {
    if (!active || paused || empty || isPlayingVideo) return;
    const timer = window.setTimeout(() => {
      void stepNext(false);
    }, prefs.interval * 1000);
    return () => clearTimeout(timer);
  }, [active, paused, empty, isPlayingVideo, prefs.interval, stepNext]);

  // 断网后停在当前这张，监听 online 事件并温和重试，恢复后自动继续
  useEffect(() => {
    if (!offlineWaiting || paused) return;
    const retry = () => {
      if (activeRef.current) {
        void stepNext(false);
      } else if (deckRef.current && preloaderRef.current) {
        void deckRef.current.next(landscapeRef.current).then(first => {
          if (first) {
            void preloaderRef.current?.waitForSlide(first).then(ok => {
              if (ok) showSlide(first);
            });
          }
        }).catch(() => {});
      }
    };
    const timer = window.setInterval(retry, RETRY_OFFLINE_MS);
    addEventListener("online", retry);
    return () => {
      clearInterval(timer);
      removeEventListener("online", retry);
    };
  }, [offlineWaiting, paused, stepNext, showSlide]);

  // 控制视频静音、暂停/继续与离开释放解码缓冲
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    v.muted = true;
    if (paused) v.pause();
    else void v.play().catch(() => {});
  }, [paused, currentVideoPart?.url]);

  useEffect(() => {
    const v = videoRef.current;
    return () => {
      if (v) {
        v.pause();
        v.removeAttribute("src");
        v.load();
      }
    };
  }, [active?.key, videoPartIdx, isPlayingVideo]);

  // 屏幕常亮 Wake Lock：播放期间申请，暂停或离开释放，切回前台重新申请
  useEffect(() => {
    if (paused) return;
    const wl = (navigator as Navigator & { wakeLock?: { request(type: "screen"): Promise<{ release(): Promise<void> }> } }).wakeLock;
    if (!wl) return;
    let alive = true;
    let sentinel: { release(): Promise<void> } | null = null;
    const acquire = async () => {
      if (!alive || document.visibilityState !== "visible") return;
      try {
        const lock = await wl.request("screen");
        if (!alive) {
          void lock.release().catch(() => {});
          return;
        }
        sentinel = lock;
      } catch {
        // 不支持或低电量受限时静默忽略
      }
    };
    void acquire();
    const onVis = () => {
      if (document.visibilityState === "visible") void acquire();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      alive = false;
      document.removeEventListener("visibilitychange", onVis);
      const old = sentinel;
      sentinel = null;
      void old?.release().catch(() => {});
    };
  }, [paused]);

  // 退出系统全屏时同步退出轮播
  useEffect(() => {
    const onFsChange = () => {
      if (document.fullscreenElement) {
        wasFullscreenRef.current = true;
      } else if (wasFullscreenRef.current) {
        wasFullscreenRef.current = false;
        onCloseRef.current();
      }
    };
    document.addEventListener("fullscreenchange", onFsChange);
    return () => document.removeEventListener("fullscreenchange", onFsChange);
  }, []);

  // 控制条自动显示与 3 秒后隐藏；设置面板打开时不自动隐藏
  const scheduleHide = useCallback(() => {
    clearTimeout(hideTimerRef.current);
    if (settingsOpenRef.current) return;
    hideTimerRef.current = window.setTimeout(() => {
      if (!settingsOpenRef.current) setControlsVisible(false);
    }, HIDE_CONTROLS_MS);
  }, []);

  const revealControls = useCallback(() => {
    setControlsVisible(true);
    scheduleHide();
  }, [scheduleHide]);

  useEffect(() => {
    if (settingsOpen) {
      clearTimeout(hideTimerRef.current);
      setControlsVisible(true);
    } else if (controlsVisible) {
      scheduleHide();
    }
  }, [settingsOpen, controlsVisible, scheduleHide]);

  useEffect(() => () => clearTimeout(hideTimerRef.current), []);

  // 状态栏颜色跟当前照片环境色，退出时还原主题状态栏颜色
  const bg = useMemo(() => ambientBackground(active?.photos ?? []), [active]);
  useEffect(() => {
    syncThemeColor(bg.color);
  }, [bg.color]);
  useEffect(() => {
    const back = fromRef.current;
    rootRef.current?.focus();
    return () => {
      const dark = typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches;
      syncThemeColor(themeColor(readLook(), resolveTheme(readTheme(), dark)));
      back?.focus({ preventScroll: true });
    };
  }, []);

  // 键盘与电视遥控器方向键/确认键支持
  const actionsRef = useRef({ stepNext, stepPrev, close, revealControls });
  actionsRef.current = { stepNext, stepPrev, close, revealControls };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || e.metaKey || e.ctrlKey || e.altKey) return;
      actionsRef.current.revealControls();
      if (settingsOpenRef.current) return;
      if (e.key === "Tab") {
        const box = rootRef.current;
        if (!box) return;
        const buttons = [...box.querySelectorAll<HTMLElement>('button:not(:disabled)')].filter(el => el.getClientRects().length > 0);
        if (!buttons.length) return;
        const idx = buttons.indexOf(document.activeElement as HTMLElement);
        if (idx < 0) {
          e.preventDefault();
          buttons[0]?.focus();
        } else if (e.shiftKey ? idx <= 0 : idx === buttons.length - 1) {
          e.preventDefault();
          buttons[e.shiftKey ? buttons.length - 1 : 0]?.focus();
        }
        return;
      }
      const target = e.target as HTMLElement | null;
      if (e.key === "Escape" || e.key === "GoBack" || e.key === "BrowserBack") {
        e.preventDefault();
        actionsRef.current.close();
      } else if (e.key === "ArrowRight" || e.key === "MediaTrackNext") {
        e.preventDefault();
        void actionsRef.current.stepNext(true);
      } else if (e.key === "ArrowLeft" || e.key === "MediaTrackPrevious") {
        e.preventDefault();
        actionsRef.current.stepPrev();
      } else if (e.key === " " || e.key === "MediaPlayPause") {
        e.preventDefault();
        setPaused(v => !v);
      } else if (e.key === "Enter" || e.key === "Select") {
        // 遥控器确认键：焦点在按钮上时让按钮自然触发，否则切换暂停/继续
        if (!target?.closest("button,a,[role='switch'],[role='radio']")) {
          e.preventDefault();
          setPaused(v => !v);
        }
      } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
        e.preventDefault();
        pauseBtnRef.current?.focus({ preventScroll: true });
      }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.pointerType !== "mouse") return;
    const prev = lastMouseRef.current;
    if (prev && Math.hypot(e.clientX - prev.x, e.clientY - prev.y) < 3) return;
    lastMouseRef.current = { x: e.clientX, y: e.clientY };
    revealControls();
  };

  const renderSlideLayer = (slide: Slide, kind: "active" | "exiting") => {
    const isPair = slide.photos.length >= 2;
    const isVideoLayer = kind === "active" && isPlayingVideo && currentVideoPart;
    return (
      <div
        key={slide.key}
        className={`ss-layer ${kind === "exiting" ? "exiting" : exiting ? "entering" : ""}`}
        data-slide-ids={slide.photos.map(p => p.id).join(",")}
      >
        {isVideoLayer ? (
          <video
            ref={videoRef}
            key={`${slide.key}:${videoPartIdx}`}
            className="ss-video"
            src={currentVideoPart.url}
            poster={slidePhotoUrl(slide.photos[0]!) ?? undefined}
            muted
            autoPlay
            playsInline
            onEnded={() => {
              if (videoPartIdx + 1 < videoParts.length) setVideoPartIdx(i => i + 1);
              else if (deckRef.current?.isSingleSlideLibrary(landscapeRef.current)) {
                const v = videoRef.current;
                if (v) { v.currentTime = 0; void v.play().catch(() => {}); }
              } else void stepNext(false);
            }}
            onError={() => {
              if (!navigator.onLine) setOfflineWaiting(true);
              else setVideoFailed(true);
            }}
          />
        ) : isPair ? (
          <div className="ss-pair">
            {slide.photos.map(p => {
              const url = slidePhotoUrl(p);
              return url ? <img key={p.id} src={url} alt={p.description ?? ""} draggable={false} /> : null;
            })}
          </div>
        ) : (
          (() => {
            const p = slide.photos[0]!;
            const url = slidePhotoUrl(p);
            return url ? <img key={p.id} className="ss-img" src={url} alt={p.description ?? ""} draggable={false} /> : null;
          })()
        )}
      </div>
    );
  };

  const captionItems = useMemo(() => {
    if (!prefs.caption || !active) return [];
    const raw = active.photos.map(p => ({
      date: formatDay(p),
      place: p.place_name ?? "",
      inferred: Boolean(p.place_name && p.place_inferred),
    })).filter(c => c.date || c.place);
    if (raw.length === 2 && raw[0]!.date === raw[1]!.date && raw[0]!.place === raw[1]!.place && raw[0]!.inferred === raw[1]!.inferred) {
      return [raw[0]!];
    }
    return raw;
  }, [prefs.caption, active]);

  return (
    <div
      ref={rootRef}
      className={controlsVisible ? "slideshow" : "slideshow idle"}
      style={{ backgroundColor: bg.color, backgroundImage: bg.background }}
      role="dialog"
      aria-modal="true"
      aria-label={t.ssLabel}
      tabIndex={-1}
      onPointerMove={onPointerMove}
      onPointerDown={() => revealControls()}
      onTouchStart={() => revealControls()}
    >
      <div className="ss-stage">
        {exiting && renderSlideLayer(exiting, "exiting")}
        {active && renderSlideLayer(active, "active")}
        {empty && (
          <div className="ss-empty">
            <p>{t.ssEmpty}</p>
            <Button variant="secondary" onClick={close}>{t.ssExit}</Button>
          </div>
        )}
      </div>

      {offlineWaiting && (
        <div className="ss-status" role="status">{t.ssOffline}</div>
      )}

      {captionItems.length > 0 && (
        <div className={settingsOpen ? "ss-caption hidden-mobile" : controlsVisible ? "ss-caption lifted" : "ss-caption"}>
          {captionItems.map((c, idx) => (
            <span key={idx} className="ss-caption-item">
              {idx > 0 && <span className="ss-caption-sep" aria-hidden="true">·</span>}
              {c.date && <span className="num">{c.date}</span>}
              {c.place && (
                <span className={c.inferred ? "ss-place guess" : "ss-place"} title={c.inferred ? t.guessedPlace : undefined}>
                  {c.place}
                </span>
              )}
              {c.inferred && <span className="ss-guess">{t.guessedPlace}</span>}
            </span>
          ))}
        </div>
      )}

      <div
        className={controlsVisible ? "ss-controls visible" : "ss-controls"}
        role="toolbar"
        aria-label={t.ssLabel}
        aria-hidden={!controlsVisible}
        onPointerDown={e => e.stopPropagation()}
      >
        <Button
          variant="ghost"
          size="icon"
          className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 disabled:opacity-35"
          aria-label={t.previous}
          title={t.previous}
          tabIndex={controlsVisible ? 0 : -1}
          disabled={!canPrev}
          onClick={stepPrev}
        >
          <ChevronLeft className="size-6" />
        </Button>

        <Button
          ref={pauseBtnRef}
          variant="ghost"
          size="icon"
          className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15"
          aria-label={paused ? t.ssResume : t.ssPause}
          title={paused ? t.ssResume : t.ssPause}
          aria-pressed={paused}
          tabIndex={controlsVisible ? 0 : -1}
          onClick={() => setPaused(v => !v)}
        >
          {paused ? <Play className="size-6 translate-x-0.5" /> : <Pause className="size-6" />}
        </Button>

        <Button
          variant="ghost"
          size="icon"
          className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15"
          aria-label={t.next}
          title={t.next}
          tabIndex={controlsVisible ? 0 : -1}
          onClick={() => void stepNext(true)}
        >
          <ChevronRight className="size-6" />
        </Button>

        <Popover open={settingsOpen} onOpenChange={setSettingsOpen}>
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15 aria-expanded:bg-white/20"
              aria-label={t.ssSettings}
              title={t.ssSettings}
              tabIndex={controlsVisible ? 0 : -1}
            >
              <SlidersHorizontal className="size-5" />
            </Button>
          </PopoverTrigger>
          <PopoverContent side="top" align="center" sideOffset={12} collisionPadding={16} className="z-50 w-[300px] max-w-[calc(100vw-32px)] grid gap-4 p-4">
            <div className="grid gap-1.5">
              <Label className="text-muted-foreground font-normal">{t.ssOrder}</Label>
              <ToggleGroup
                type="single"
                variant="segmented"
                value={prefs.shuffle ? "random" : "list"}
                onValueChange={v => { if (v) updatePrefs({ shuffle: v === "random" }); }}
                aria-label={t.ssOrder}
                className="w-full"
              >
                <ToggleGroupItem value="list" className="flex-1">{t.ssOrderList}</ToggleGroupItem>
                <ToggleGroupItem value="random" className="flex-1">{t.ssOrderRandom}</ToggleGroupItem>
              </ToggleGroup>
            </div>

            <div className="grid gap-1.5">
              <Label className="text-muted-foreground font-normal">{t.ssInterval}</Label>
              <ToggleGroup
                type="single"
                variant="segmented"
                value={String(prefs.interval)}
                onValueChange={v => { if (v) updatePrefs({ interval: Number(v) as SlideshowInterval }); }}
                aria-label={t.ssInterval}
                className="w-full"
              >
                {SLIDESHOW_INTERVALS.map(sec => (
                  <ToggleGroupItem key={sec} value={String(sec)} className="flex-1 num">{t.ssSeconds(sec)}</ToggleGroupItem>
                ))}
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

        <Button
          variant="ghost"
          size="icon"
          className="size-11 rounded-full text-white hover:bg-white/15 hover:text-white dark:hover:bg-white/15"
          aria-label={t.ssExit}
          title={t.ssExit}
          tabIndex={controlsVisible ? 0 : -1}
          onClick={close}
        >
          <X className="size-6" />
        </Button>
      </div>
    </div>
  );
}
