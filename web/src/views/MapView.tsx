import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { Minus, Mountain, Plus, X } from "lucide-react";
import { paintedAtlas, type Atlas, type Theme } from "painted-atlas";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ErrorMsg } from "@/components/ErrorMsg";
import { Button } from "@/components/ui/button";
import { DialogFooter } from "@/components/ui/dialog";
import { Progress } from "@/components/ui/progress";
import { api } from "../api";
import { Dialog } from "../Dialog";
import { lang, t } from "../i18n";
import { useAsync } from "../lib/hooks";
import { size } from "../lib/size";
import type { MapPoint, Scan, SettingsData } from "../types";

maplibregl.setWorkerUrl(workerUrl);
/** 照片圆圈的直径，照片越多越大。服务端按同样的算法合并会互相盖住的点（search.py 的 pin_size），两边要一起改。 */
const pinSize = (count: number) => Math.round(40 + Math.min(26, Math.log10(count) * 9));

/** 选中的范围是“南,西,北,东”。地图变窄后重取的点范围会变，所以按点在不在范围里判断，不比对范围本身。 */
const inArea = (area: string | null, p: { lat: number; lon: number }) => {
  if (!area) return false;
  const [s, w, n, e] = area.split(",").map(Number) as [number, number, number, number];
  return p.lat >= s && p.lat <= n && (w <= e ? p.lon >= w && p.lon <= e : p.lon >= w || p.lon <= e);
};

/** relief 是地形画到了第几级，0 是没有，还没问到时不给。 */
export function MapView({ area, setArea, children, theme, relief, reliefState, readonly, onReliefChange }: {
  area: string | null; setArea(a: string | null): void; children: ReactNode; theme: Theme; relief?: number; reliefState?: Scan["relief"] | null; readonly?: boolean; onReliefChange?(): void;
}) {
  const box = useRef<HTMLDivElement>(null), map = useRef<maplibregl.Map | null>(null), marks = useRef(new Map<string, maplibregl.Marker>());
  const [points, setPoints] = useState<{ points: MapPoint[]; total: number; without_place: number; relief?: number } | null>(null);
  const { data: loaded } = useAsync(() => readonly ? Promise.resolve(undefined) : api.settings(), [readonly]);
  const [savedSettings, setSavedSettings] = useState<SettingsData | null>(null);
  const settings = savedSettings ?? loaded;
  const [asking, setAsking] = useState(false), [busy, setBusy] = useState(false), [error, fail] = useState("");
  const atlas = useRef<Atlas | null>(null), look = useRef(theme), painting = useRef(Promise.resolve()); look.current = theme;
  const seen = useRef<MapPoint[]>([]), choose = useRef(setArea); choose.current = setArea;
  const makeRoom = () => atlas.current?.avoid(seen.current.map(p => ({ lng: p.lon, lat: p.lat, size: pinSize(p.count) })));

  useEffect(() => {
    const m = map.current = new maplibregl.Map({
      container: box.current!, attributionControl: { compact: true }, dragRotate: false, pitchWithRotate: false, touchPitch: false, renderWorldCopies: true,
      center: [105, 32], zoom: 2.4, maxZoom: 14, minZoom: 1,
      style: { version: 8, sources: {}, layers: [] },
    });
    m.touchZoomRotate.disableRotation();
    let stop = new AbortController(), first = true;
    const load = async () => {
      stop.abort(); stop = new AbortController();
      const b = m.getBounds(), clamp = (v: number, a: number) => Math.max(-a, Math.min(a, v));
      const wide = b.getEast() - b.getWest() >= 360, wrap = (x: number) => ((x + 180) % 360 + 360) % 360 - 180;
      const view = [clamp(b.getSouth(), 90), wide ? -180 : wrap(b.getWest()), clamp(b.getNorth(), 90), wide ? 180 : wrap(b.getEast())].map(v => v.toFixed(5)).join(",");
      try { const r = await api.map({ zoom: Number(m.getZoom().toFixed(2)), view }, stop.signal); setPoints(r); } catch { /* 移动地图会再取 */ }
    };
    const world = api.map({ zoom: 3 });
    m.on("moveend", () => void load());
    // 先看全世界有哪些点，再把镜头对准它们
    void world.then(r => {
      if (first && r.points.length) {
        first = false;
        const bounds = new maplibregl.LngLatBounds();
        for (const p of r.points) { const [s, w, n, e] = p.bbox.split(",").map(Number) as [number, number, number, number]; bounds.extend([w, s]).extend([e, n]); }
        m.fitBounds(bounds, { padding: 90, maxZoom: 9, animate: false });
      } else setPoints(r);
    }).catch(() => setPoints({ points: [], total: 0, without_place: 0 }));
    const size = new ResizeObserver(() => m.resize());
    size.observe(box.current!);
    return () => { size.disconnect(); stop.abort(); marks.current.clear(); m.remove(); map.current = atlas.current = null; };
  }, []);

  // 底图。地形下载好了或者关掉了就擦掉重画；一张画完才画下一张，图层不会重名
  const effectiveRelief = relief ?? points?.relief;
  useEffect(() => {
    if (effectiveRelief === undefined) return;
    let wanted = true;
    const next = (job: () => Promise<void> | void) => { painting.current = painting.current.then(job).catch((e: unknown) => console.error(e)); }; // 底图没下载成功，照片圆圈照样能点
    next(async () => {
      const m = map.current;
      if (!m || !wanted) return; // 已经离开地图，不用再下载底图
      const a = await paintedAtlas(m, { lang, theme: look.current, ...(effectiveRelief && { relief: "/relief/{theme}/{z}/{x}/{y}.webp", reliefTop: effectiveRelief }) });
      if (map.current !== m) return;
      atlas.current = a; a.setTheme(look.current); makeRoom();
    });
    return () => { wanted = false; next(() => { atlas.current?.remove(); atlas.current = null; }); };
  }, [effectiveRelief]);

  useEffect(() => atlas.current?.setTheme(theme), [theme]);

  useEffect(() => {
    const m = map.current;
    if (!m || !points) return;
    seen.current = points.points;
    makeRoom();
    const keep = new Set<string>();
    for (const p of points.points) {
      const key = `${p.photo_id}:${p.count}:${p.bbox}`;
      keep.add(key);
      let mark = marks.current.get(key);
      if (!mark) {
        const b = document.createElement("button"), size = pinSize(p.count);
        b.className = p.inferred ? "pin guess" : "pin";
        b.style.width = b.style.height = `${size}px`;
        b.setAttribute("aria-label", t.count(p.count) + (p.inferred ? `，${t.guessedPlace}` : ""));
        const img = document.createElement("img");
        img.alt = ""; img.src = p.thumb_url ?? `/api/v1/photos/${p.photo_id}/small`; img.onerror = () => img.remove();
        b.append(img);
        if (p.count > 1) { const n = document.createElement("span"); n.textContent = p.count > 9999 ? `${Math.round(p.count / 1000)}k` : String(p.count); b.append(n); }
        b.onclick = e => {
          e.stopPropagation(); choose.current(p.bbox);
          // 照片栏打开后地图变窄，把点的地方移到剩下部分的中间
          requestAnimationFrame(() => { m.resize(); m.easeTo({ center: [p.lon, p.lat], duration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 240 }); });
        };
        mark = new maplibregl.Marker({ element: b }).setLngLat([p.lon, p.lat]).addTo(m);
        marks.current.set(key, mark);
      }
      mark.getElement().classList.toggle("on", area === p.bbox || inArea(area, p));
    }
    for (const [key, mark] of marks.current) if (!keep.has(key)) { mark.remove(); marks.current.delete(key); }
  }, [points, area]);

  const none = points && !points.points.length && points.total === points.without_place;
  const guessed = useMemo(() => points?.points.some(p => p.inferred), [points]);
  const reliefOn = settings?.map_relief === "on" || settings?.map_relief === "auto" && !!(reliefState?.top || relief);
  const setRelief = async (on: boolean) => {
    setBusy(true); fail("");
    try { const next = await api.saveSettings({ map_relief: on ? "on" : "off" }); setSavedSettings(next); onReliefChange?.(); } catch (e) { fail((e as Error).message); } finally { setBusy(false); }
  };
  const toggleRelief = () => {
    if (!settings || busy) return;
    if (reliefOn) { void setRelief(false); return; }
    // 第一次开启下载前先说明要下载约 57 MB
    if (settings.map_relief === "auto" && !reliefState?.top && !relief) { setAsking(true); return; }
    void setRelief(true);
  };
  const dl = reliefState?.download, problem = reliefState?.problem;
  const dlPct = dl?.total ? Math.min(100, Math.round((dl.done / dl.total) * 100)) : 0;
  return <div className={area ? "mapview split" : "mapview"}>
    <h1 className="sr">{t.map}</h1><div className="mapbox"><div ref={box} className="canvas" />
      {(dl || problem || error) && <div className="map-status" role="status">
        {dl && <><span className="num">{`${t.working_relief} ${size(dl.done)} / ${size(dl.total)}`}</span><Progress value={dlPct} aria-label={t.working_relief} className="h-1" /></>}
        {problem && <><ErrorMsg>{problem}</ErrorMsg><span className="soft small">{t.reliefRetry}</span></>}
        {error && <ErrorMsg>{error}</ErrorMsg>}
      </div>}
      <div className="map-controls">
        {!readonly && <div className={reliefOn ? "map-btn on" : "map-btn"}><Button variant={reliefOn ? "default" : "ghost"} size="icon" className="size-10 rounded-none" disabled={!settings || busy} aria-label={reliefOn ? t.reliefOn : t.reliefOff} aria-pressed={reliefOn} title={t.relief} onClick={toggleRelief}><Mountain className="size-[18px]" /></Button></div>}
        <div className="zoom"><Button variant="ghost" size="icon" className="size-10 rounded-none" aria-label={t.zoomIn} onClick={() => map.current?.zoomIn()}><Plus className="size-[18px]" /></Button><Button variant="ghost" size="icon" className="size-10 rounded-none" aria-label={t.zoomOut} onClick={() => map.current?.zoomOut()}><Minus className="size-[18px]" /></Button></div>
      </div>
      {none ? <div className="empty over"><h2>{t.mapEmpty}</h2><p>{t.mapHint}</p></div>
        : points && (points.without_place > 0 || guessed) && <p className="mapnote">{points.without_place > 0 && <span>{t.withoutPlace(points.without_place)}</span>}{guessed && <span>{t.guessedDot}</span>}</p>}
    </div>
    {area && <div className="here" data-scroll><Button variant="ghost" size="icon" className="shut size-10 rounded-full" aria-label={t.close} onClick={() => setArea(null)}><X className="size-5" /></Button>{children}</div>}
    {asking && <Dialog title={t.relief} onClose={() => setAsking(false)}>
      <p className="soft">{t.reliefHint}</p>
      <DialogFooter className="mt-5"><Button variant="secondary" onClick={() => setAsking(false)}>{t.cancel}</Button><Button disabled={busy} onClick={() => { setAsking(false); void setRelief(true); }}>{t.reliefConfirm}</Button></DialogFooter>
    </Dialog>}
  </div>;
}
