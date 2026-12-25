import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api } from "../api";
import type { Album, Filters, Scan } from "../types";
import { PhotoSource } from "./source";

/* ---- 地址 ---- */
export interface Place { path: string; query: URLSearchParams }
const read = (): Place => ({ path: location.pathname, query: new URLSearchParams(location.search) });
const moved = new EventTarget();
export function go(url: string, replace = false) {
  history[replace ? "replaceState" : "pushState"]({ inside: true }, "", url);
  moved.dispatchEvent(new Event("move"));
}
export function useLocation(): Place {
  const [at, set] = useState(read);
  useEffect(() => {
    const on = () => set(read());
    addEventListener("popstate", on); moved.addEventListener("move", on);
    return () => { removeEventListener("popstate", on); moved.removeEventListener("move", on); };
  }, []);
  return at;
}
/** 改当前地址里的参数；值为 null 表示去掉。 */
export function setParams(change: Record<string, string | null>, replace = false) {
  const q = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(change)) if (v === null || v === "") q.delete(k); else q.set(k, v);
  go(location.pathname + (q.size ? `?${q}` : ""), replace);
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
