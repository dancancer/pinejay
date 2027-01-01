import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api } from "../api";
import type { Album, Filters, Scan, Zoom } from "../types";
import { PhotoSource } from "./source";

/* ---- 地址与滚动恢复 ---- */
export interface Place { path: string; query: URLSearchParams; kind: "init" | "push" | "replace" | "pop" }
export interface WallAnchor { key: string; photo: number; photoId?: number; offset: number }
/** inside：这一条后面还有站内的页面，点返回可以直接后退；直接打开网址进来的那条没有，后退会离开这里。 */
interface HistoryExtra { inside?: boolean; scroll?: number; view?: Record<string, unknown> }
type ViewSnapshot = () => Record<string, unknown> | null;

/** 去掉 photo / play 参数后的页面标识：开关大图或轮播不算换页，离开当前页才算换页。 */
export function pageKey(pathname = location.pathname, search = location.search): string {
  const q = new URLSearchParams(search);
  q.delete("photo");
  q.delete("play");
  const s = q.toString();
  return s ? `${pathname}?${s}` : pathname;
}

const currentState = (): HistoryExtra => (history.state && typeof history.state === "object" ? history.state as HistoryExtra : {});
const scroller = () => document.querySelector<HTMLElement>("[data-scroll]");
let lastKind: Place["kind"] = "init";
let activePageKey = pageKey();
let restoringScroll = false;
let unlockScrollRaf = 0;
function setRestoringScroll(on: boolean, defer = false) {
  cancelAnimationFrame(unlockScrollRaf);
  unlockScrollRaf = 0;
  if (on || !defer) {
    restoringScroll = on;
  } else {
    unlockScrollRaf = requestAnimationFrame(() => {
      unlockScrollRaf = 0;
      restoringScroll = false;
    });
  }
}
/** 是否正处于历史后退/刷新的位置恢复期，供照片墙屏蔽手机端“飞快掠过”测速。 */
export function isRestoringScroll(): boolean { return restoringScroll; }
const viewProviders = new Set<ViewSnapshot>();
let pendingWallRestore: { key: string; anchor: WallAnchor } | null = null;
let wallRestoreCancel: (() => void) | null = null;
let wallRestoreDone: (() => void) | null = null;
const read = (): Place => ({ path: location.pathname, query: new URLSearchParams(location.search), kind: lastKind });
const moved = new EventTarget();

/** 刷新页面时若历史条目带照片墙锚点，提前挂起给随后挂载的 Wall 认领。 */
{
  const initWall = currentState().view?.wall as WallAnchor | null | undefined;
  if (initWall) {
    pendingWallRestore = { key: activePageKey, anchor: initWall };
    setRestoringScroll(true);
  }
}

/** 注册当前页面的轻量视图快照（如照片墙锚点），离开或滚动时自动写入历史条目。 */
export function registerHistoryView(fn: ViewSnapshot): () => void {
  viewProviders.add(fn);
  return () => { viewProviders.delete(fn); };
}

function collectHistoryView(base?: Record<string, unknown>): Record<string, unknown> | undefined {
  let out = base ? { ...base } : undefined;
  for (const fn of viewProviders) {
    const patch = fn();
    if (!patch) continue;
    out = { ...out, ...patch };
  }
  return out;
}

/** 照片墙挂载后认领当前历史条目的锚点恢复权；返回 null 表示本次不按锚点恢复。 */
export function claimWallRestore(onCancel: () => void): { anchor: WallAnchor; done(): void } | null {
  if (!pendingWallRestore || pendingWallRestore.key !== pageKey()) return null;
  const anchor = pendingWallRestore.anchor;
  pendingWallRestore = null;
  wallRestoreCancel = onCancel;
  const done = () => {
    if (wallRestoreCancel === onCancel) wallRestoreCancel = null;
    const cb = wallRestoreDone;
    wallRestoreDone = null;
    cb?.();
    setRestoringScroll(false, true);
  };
  return { anchor, done };
}

/** 把页面级轻量状态（例如已展开的子文件夹数量）合并写入当前历史条目。 */
export function saveHistoryView(patch: Record<string, unknown>) {
  const prev = currentState();
  history.replaceState({ ...prev, view: { ...prev.view, ...patch } }, "", location.href);
}

/** 读取当前历史条目里保存的页面级状态。 */
export function readHistoryView<T = unknown>(key: string): T | undefined {
  return currentState().view?.[key] as T | undefined;
}

/** start 是新页面一打开就要用的视图状态，例如照片墙要停在哪一张。 */
export function go(url: string, replace = false, start?: Record<string, unknown>) {
  const next = new URL(url, location.href);
  const leaving = pageKey(location.pathname, location.search);
  const entering = pageKey(next.pathname, next.search);
  const scroll = scroller()?.scrollTop ?? 0;
  const prev = currentState();
  const view = collectHistoryView(prev.view);
  if (!replace) {
    // 离开当前历史条目前先记下它的滚动位置与视图锚点，后退时可原位恢复
    history.replaceState({ ...prev, scroll, ...(view && { view }) }, "", location.href);
    // 同页开关大图沿用原页滚动位置和视图状态，在大图里跳去别页再后退时不丢失原页位置
    const nextState: HistoryExtra = leaving === entering ? { ...prev, inside: true, scroll, ...(view && { view }) } : { inside: true, ...(start && { view: start }) };
    history.pushState(nextState, "", url);
    lastKind = "push";
  } else {
    const nextState: HistoryExtra = leaving === entering ? { ...prev, scroll, ...(view && { view }) } : { inside: prev.inside };
    history.replaceState(nextState, "", url);
    lastKind = "replace";
  }
  activePageKey = entering;
  if (leaving !== entering) {
    const wall = start?.wall as WallAnchor | undefined;
    pendingWallRestore = wall ? { key: entering, anchor: wall } : null;
    const cancel = wallRestoreCancel;
    wallRestoreCancel = null;
    cancel?.();
    const cb = wallRestoreDone;
    wallRestoreDone = null;
    cb?.();
    setRestoringScroll(!!wall);
  }
  moved.dispatchEvent(new Event("move"));
}
export function useLocation(): Place {
  const [at, set] = useState(read);
  useEffect(() => {
    const onPop = () => {
      const nextKey = pageKey();
      // 跨页后退/前进且目标历史条目记有锚点或滚动位置时，立即上锁并挂起锚点，防止旧页延迟滚动写回清零
      if (nextKey !== activePageKey) {
        const wall = readHistoryView<WallAnchor>("wall") ?? null;
        const scroll = Number(currentState().scroll ?? 0);
        pendingWallRestore = wall ? { key: nextKey, anchor: wall } : null;
        setRestoringScroll(!!wall || scroll > 0);
      }
      activePageKey = nextKey;
      lastKind = "pop";
      set(read());
    };
    const onMove = () => set(read());
    addEventListener("popstate", onPop); moved.addEventListener("move", onMove);
    return () => { removeEventListener("popstate", onPop); moved.removeEventListener("move", onMove); };
  }, []);
  return at;
}
/** 改当前地址里的参数；值为 null 表示去掉。 */
export function setParams(change: Record<string, string | null>, replace = false, start?: Record<string, unknown>) {
  const q = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(change)) if (v === null || v === "") q.delete(k); else q.set(k, v);
  go(location.pathname + (q.size ? `?${q}` : ""), replace, start);
}

/** 全站通用的滚动位置记录与恢复：前进到新页回顶部；后退/前进历史条目有照片墙锚点时交由 Wall 按锚点恢复，其余页面按像素恢复。 */
export function useScrollRestore(loc: Place) {
  const key = pageKey(loc.path, loc.query.toString());
  const prevKey = useRef(key);

  useEffect(() => {
    let timer = 0;
    const cancel = () => { clearTimeout(timer); timer = 0; };
    const onScroll = (e: Event) => {
      if (restoringScroll) return;
      const target = e.target as HTMLElement | null;
      if (!target || !target.hasAttribute("data-scroll")) return;
      const atHref = location.href;
      cancel();
      timer = window.setTimeout(() => {
        if (restoringScroll || location.href !== atHref) return;
        const prev = currentState();
        const view = collectHistoryView(prev.view);
        history.replaceState({ ...prev, scroll: target.scrollTop, ...(view && { view }) }, "", location.href);
      }, 120);
    };
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    addEventListener("popstate", cancel);
    moved.addEventListener("move", cancel);
    return () => {
      cancel();
      document.removeEventListener("scroll", onScroll, { capture: true });
      removeEventListener("popstate", cancel);
      moved.removeEventListener("move", cancel);
    };
  }, []);

  useEffect(() => {
    const changed = prevKey.current !== key;
    prevKey.current = key;
    if (!changed && loc.kind !== "init") return;
    const sc = scroller();
    if (!sc) return;

    const hasWall = !!readHistoryView<WallAnchor>("wall");
    const want = Number(currentState().scroll ?? 0);
    if (!hasWall && (loc.kind === "push" || want <= 0)) {
      if (changed) sc.scrollTop = 0;
      setRestoringScroll(false);
      return;
    }

    const scrollKeys = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);
    if (hasWall) {
      let done = false;
      setRestoringScroll(true);
      const cleanup = () => {
        if (done) return;
        done = true;
        clearTimeout(deadline);
        for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"] as const) window.removeEventListener(ev, onInput, { capture: true });
      };
      const abort = () => {
        if (done) return;
        pendingWallRestore = null;
        const cancel = wallRestoreCancel;
        wallRestoreCancel = null;
        wallRestoreDone = null;
        cancel?.();
        cleanup();
        setRestoringScroll(false);
      };
      const onInput = (e: Event) => {
        if ((e.target as Element | null)?.closest?.(".viewer,.slideshow")) return;
        if (e.type === "keydown" && !scrollKeys.has((e as KeyboardEvent).key)) return;
        abort();
      };
      wallRestoreDone = cleanup;
      for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"] as const) window.addEventListener(ev, onInput, { capture: true, passive: true });
      // 点一张照片跳过来的，张数多的月份要多取几页才轮到它；等的时候用户一滚动就作罢
      const deadline = window.setTimeout(abort, loc.kind === "push" ? 10000 : 3000);
      return () => {
        if (wallRestoreDone === cleanup) wallRestoreDone = null;
        cleanup();
      };
    }

    let done = false, raf = 0;
    setRestoringScroll(true);
    const onInput = (e: Event) => {
      if ((e.target as Element | null)?.closest?.(".viewer")) return;
      if (e.type === "keydown" && !scrollKeys.has((e as KeyboardEvent).key)) return;
      finish();
    };
    const finish = (deferUnlock = false) => {
      if (done) return;
      done = true;
      setRestoringScroll(false, deferUnlock);
      cancelAnimationFrame(raf);
      clearTimeout(deadline);
      ro.disconnect();
      mo.disconnect();
      for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"] as const) window.removeEventListener(ev, onInput, { capture: true });
    };
    const tryRestore = () => {
      if (done) return;
      const el = scroller();
      if (!el) return;
      if (el.scrollHeight - el.clientHeight >= want - 2) {
        el.scrollTop = want;
        finish(true);
      }
    };
    const schedule = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(tryRestore); };

    const ro = new ResizeObserver(schedule);
    ro.observe(sc);
    if (sc.firstElementChild) ro.observe(sc.firstElementChild);
    const mo = new MutationObserver(() => {
      if (sc.firstElementChild) ro.observe(sc.firstElementChild);
      schedule();
    });
    mo.observe(sc, { childList: true, subtree: true });
    for (const ev of ["wheel", "touchstart", "pointerdown", "keydown"] as const) window.addEventListener(ev, onInput, { capture: true, passive: true });
    const deadline = window.setTimeout(() => {
      const el = scroller();
      const jumped = !done && !!el && el.scrollHeight - el.clientHeight > 0;
      if (jumped) el.scrollTop = Math.min(want, el.scrollHeight - el.clientHeight);
      finish(jumped);
    }, 3000);

    tryRestore();
    return () => finish();
  }, [key, loc.kind]);
}

/* ---- 屏幕 ---- */
export function useMedia(query: string): boolean {
  const [on, set] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const m = matchMedia(query), change = () => set(m.matches);
    change();
    m.addEventListener("change", change);
    return () => m.removeEventListener("change", change);
  }, [query]);
  return on;
}

/** 播放期间不让屏幕熄灭：串行防并发重入，切回前台重新申请。 */
export function useWakeLock(on: boolean) {
  useEffect(() => {
    if (!on) return;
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
  }, [on]);
}

/* ---- 数据 ---- */
export function useSource(filters: Filters, byMonth: boolean, by?: Zoom, joinSparse = false): PhotoSource {
  const key = JSON.stringify([filters, byMonth, by, joinSparse]);
  const make = () => ({ key, source: new PhotoSource(by ? { ...api, timeline: (f, signal) => api.highlights(by, f, signal) } : api, filters, byMonth, undefined, joinSparse) });
  const [held, hold] = useState(make);
  let current = held;
  if (held.key !== key) { current = make(); hold(current); }
  const { source } = current;
  useEffect(() => { void source.start(); }, [source]);
  useSyncExternalStore(source.subscribe, source.snapshot);
  return source;
}

export function useAsync<T>(load: () => Promise<T>, deps: unknown[]): { data: T | undefined; error: unknown; reload: () => void } {
  const [state, set] = useState<{ data?: T; error?: unknown }>({});
  const [turn, bump] = useState(0);
  useEffect(() => {
    let live = true;
    load().then(data => { if (live) set({ data }); }, error => { if (live) set(s => ({ ...s, error })); });
    return () => { live = false; };
    // deps 由调用方给出
  }, [...deps, turn]);
  return { data: state.data, error: state.error, reload: useCallback(() => bump(n => n + 1), []) };
}

/** 整理进度：忙时两秒看一次，闲时二十秒。lost 是连不上服务端，还没问到时是 null。 */
export function useScan(enabled = true): { scan: Scan | null; lost: boolean | null; poke: () => void } {
  const [scan, set] = useState<Scan | null>(null);
  const [lost, setLost] = useState<boolean | null>(null);
  const timer = useRef(0);
  const tick = useCallback(async () => {
    if (!enabled) return;
    clearTimeout(timer.current);
    let busy = false;
    try { const s = await api.scan(); busy = s.running || !!s.video?.running || s.insight.running || !!s.relief.download; set(s); setLost(false); } catch (e) { setLost((e as { code?: string }).code === "offline"); busy = true; }
    timer.current = window.setTimeout(tick, document.hidden ? 30000 : busy ? 2000 : 20000);
  }, [enabled]);
  useEffect(() => {
    if (!enabled) return;
    void tick();
    const on = () => { if (!document.hidden) void tick(); };
    document.addEventListener("visibilitychange", on);
    return () => { clearTimeout(timer.current); document.removeEventListener("visibilitychange", on); };
  }, [enabled, tick]);
  return { scan, lost, poke: tick };
}

export function useAlbums(): { albums: Album[] | undefined; error: unknown; reload: () => void; put: (album: Album) => void } {
  const [albums, set] = useState<Album[] | undefined>(undefined);
  const [error, setError] = useState<unknown>(null);
  const [turn, bump] = useState(0);
  useEffect(() => {
    let live = true;
    setError(null);
    api.albums().then(
      data => { if (live) { set(data); setError(null); } },
      err => { if (live) setError(err); },
    );
    return () => { live = false; };
  }, [turn]);
  const reload = useCallback(() => bump(n => n + 1), []);
  const put = useCallback((album: Album) => {
    set(old => {
      if (!old) return [album];
      const i = old.findIndex(x => x.id === album.id);
      return i >= 0 ? old.map(x => x.id === album.id ? album : x) : [...old, album];
    });
  }, []);
  return { albums, error, reload, put };
}
