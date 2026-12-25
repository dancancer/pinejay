import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api } from "../api";
import type { Album, Filters, Scan } from "../types";
import { PhotoSource } from "./source";

/* ---- 地址与滚动恢复 ---- */
export interface Place { path: string; query: URLSearchParams; kind: "init" | "push" | "replace" | "pop" }
interface HistoryExtra { inside?: boolean; scroll?: number; view?: Record<string, unknown> }

/** 去掉 photo 参数后的页面标识：开关大图不算换页，离开当前页才算换页。 */
export function pageKey(pathname = location.pathname, search = location.search): string {
  const q = new URLSearchParams(search);
  q.delete("photo");
  const s = q.toString();
  return s ? `${pathname}?${s}` : pathname;
}

const currentState = (): HistoryExtra => (history.state && typeof history.state === "object" ? history.state as HistoryExtra : {});
const scroller = () => document.querySelector<HTMLElement>("[data-scroll]");
let lastKind: Place["kind"] = "init";
let activePageKey = pageKey();
let restoringScroll = false;
const read = (): Place => ({ path: location.pathname, query: new URLSearchParams(location.search), kind: lastKind });
const moved = new EventTarget();

/** 把页面级轻量状态（例如已展开的子文件夹数量）合并写入当前历史条目。 */
export function saveHistoryView(patch: Record<string, unknown>) {
  const prev = currentState();
  history.replaceState({ ...prev, view: { ...prev.view, ...patch } }, "", location.href);
}

/** 读取当前历史条目里保存的页面级状态。 */
export function readHistoryView<T = unknown>(key: string): T | undefined {
  return currentState().view?.[key] as T | undefined;
}

export function go(url: string, replace = false) {
  const next = new URL(url, location.href);
  const leaving = pageKey(location.pathname, location.search);
  const entering = pageKey(next.pathname, next.search);
  const scroll = scroller()?.scrollTop ?? 0;
  const prev = currentState();
  if (!replace) {
    // 离开当前历史条目前先记下它的滚动位置，后退时可原位恢复
    history.replaceState({ ...prev, inside: prev.inside ?? true, scroll }, "", location.href);
    // 同页开关大图沿用原页滚动位置和视图状态，在大图里跳去别页再后退时不丢失原页位置
    const nextState: HistoryExtra = leaving === entering ? { ...prev, inside: true, scroll } : { inside: true };
    history.pushState(nextState, "", url);
    lastKind = "push";
  } else {
    const nextState: HistoryExtra = leaving === entering ? { ...prev, inside: true, scroll } : { inside: true };
    history.replaceState(nextState, "", url);
    lastKind = "replace";
  }
  activePageKey = entering;
  if (leaving !== entering) restoringScroll = false;
  moved.dispatchEvent(new Event("move"));
}
export function useLocation(): Place {
  const [at, set] = useState(read);
  useEffect(() => {
    const onPop = () => {
      const nextKey = pageKey();
      // 跨页后退/前进且目标历史条目记有滚动位置时，立即上锁，防止旧页面的延迟滚动写回把它清成 0
      if (nextKey !== activePageKey && Number(currentState().scroll ?? 0) > 0) restoringScroll = true;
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
export function setParams(change: Record<string, string | null>, replace = false) {
  const q = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(change)) if (v === null || v === "") q.delete(k); else q.set(k, v);
  go(location.pathname + (q.size ? `?${q}` : ""), replace);
}

/** 全站通用的滚动位置记录与恢复：前进到新页回顶部；后退/前进历史条目等内容高度够了再恢复（图片未加载完也准）。 */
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
        if (prev.scroll !== target.scrollTop) {
          history.replaceState({ ...prev, scroll: target.scrollTop }, "", location.href);
        }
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

    const want = Number(currentState().scroll ?? 0);
    if (loc.kind === "push" || want <= 0) {
      if (changed) sc.scrollTop = 0;
      return;
    }

    let done = false, raf = 0;
    restoringScroll = true;
    const scrollKeys = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);
    const onInput = (e: Event) => {
      if ((e.target as Element | null)?.closest?.(".viewer")) return;
      if (e.type === "keydown" && !scrollKeys.has((e as KeyboardEvent).key)) return;
      finish();
    };
    const finish = () => {
      if (done) return;
      done = true;
      restoringScroll = false;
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
        finish();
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
      if (!done && el && el.scrollHeight - el.clientHeight > 0) el.scrollTop = Math.min(want, el.scrollHeight - el.clientHeight);
      finish();
    }, 3000);

    tryRestore();
    return finish;
  }, [key, loc.kind]);
}

/* ---- 数据 ---- */
export function useSource(filters: Filters, byMonth: boolean): PhotoSource {
  const key = JSON.stringify([filters, byMonth]);
  const [held, hold] = useState(() => ({ key, source: new PhotoSource(api, filters, byMonth) }));
  let current = held;
  if (held.key !== key) { current = { key, source: new PhotoSource(api, filters, byMonth) }; hold(current); }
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
export function useScan(): { scan: Scan | null; lost: boolean | null; poke: () => void } {
  const [scan, set] = useState<Scan | null>(null);
  const [lost, setLost] = useState<boolean | null>(null);
  const timer = useRef(0);
  const tick = useCallback(async () => {
    clearTimeout(timer.current);
    let busy = false;
    try { const s = await api.scan(); busy = s.running || s.insight.running || !!s.relief.download; set(s); setLost(false); } catch (e) { setLost((e as { code?: string }).code === "offline"); busy = true; }
    timer.current = window.setTimeout(tick, document.hidden ? 30000 : busy ? 2000 : 20000);
  }, []);
  useEffect(() => {
    void tick();
    const on = () => { if (!document.hidden) void tick(); };
    document.addEventListener("visibilitychange", on);
    return () => { clearTimeout(timer.current); document.removeEventListener("visibilitychange", on); };
  }, [tick]);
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
