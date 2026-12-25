import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { Minus, Plus, X } from "lucide-react";
import { paintedAtlas, type Atlas, type Theme } from "painted-atlas";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { api } from "../api";
import { lang, t } from "../i18n";
import type { MapPoint } from "../types";

maplibregl.setWorkerUrl(workerUrl);
/** 照片圆圈的直径，照片越多越大。 */
const pinSize = (count: number) => Math.round(40 + Math.min(26, Math.log10(count) * 9));

/** relief 是地形画到了第几级，0 是没有，还没问到时不给。 */
export function MapView({ area, setArea, children, theme, relief }: { area: string | null; setArea(a: string | null): void; children: ReactNode; theme: Theme; relief?: number }) {
  const box = useRef<HTMLDivElement>(null), map = useRef<maplibregl.Map | null>(null), marks = useRef(new Map<string, maplibregl.Marker>());
  const [points, setPoints] = useState<{ points: MapPoint[]; total: number; without_place: number } | null>(null);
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
      try { const r = await api.map({ zoom: Math.round(m.getZoom()), view }, stop.signal); setPoints(r); } catch { /* 移动地图会再取 */ }
    };
    const world = api.map({ zoom: 3 });
    m.on("moveend", () => void load());
    // 先看全世界有哪些点，再把镜头对准它们
    void world.then(r => {
      if (first && r.points.length) {
        first = false;
        const bounds = new maplibregl.LngLatBounds();
        for (const p of r.points) bounds.extend([p.lon, p.lat]);
        m.fitBounds(bounds, { padding: 90, maxZoom: 9, animate: false });
      } else setPoints(r);
    }).catch(() => setPoints({ points: [], total: 0, without_place: 0 }));
    const size = new ResizeObserver(() => m.resize());
    size.observe(box.current!);
    return () => { size.disconnect(); stop.abort(); marks.current.clear(); m.remove(); map.current = atlas.current = null; };
  }, []);

  // 底图。地形下载好了或者关掉了就擦掉重画；一张画完才画下一张，图层不会重名
  useEffect(() => {
    if (relief === undefined) return;
    let wanted = true;
    const next = (job: () => Promise<void> | void) => { painting.current = painting.current.then(job).catch((e: unknown) => console.error(e)); }; // 底图没下载成功，照片圆圈照样能点
    next(async () => {
      const m = map.current;
      if (!m || !wanted) return; // 已经离开地图，不用再下载底图
      const a = await paintedAtlas(m, { lang, theme: look.current, ...(relief && { relief: "/relief/{theme}/{z}/{x}/{y}.webp", reliefTop: relief }) });
      if (map.current !== m) return;
      atlas.current = a; a.setTheme(look.current); makeRoom();
    });
    return () => { wanted = false; next(() => { atlas.current?.remove(); atlas.current = null; }); };
  }, [relief]);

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
        b.onclick = e => { e.stopPropagation(); choose.current(p.bbox); };
        mark = new maplibregl.Marker({ element: b }).setLngLat([p.lon, p.lat]).addTo(m);
        marks.current.set(key, mark);
      }
      mark.getElement().classList.toggle("on", area === p.bbox);
    }
    for (const [key, mark] of marks.current) if (!keep.has(key)) { mark.remove(); marks.current.delete(key); }
  }, [points, area]);

  const none = points && !points.points.length && points.total === points.without_place;
  const guessed = useMemo(() => points?.points.some(p => p.inferred), [points]);
  return <div className={area ? "mapview split" : "mapview"}>
    <div className="mapbox"><div ref={box} className="canvas" />
      <div className="zoom"><Button variant="ghost" size="icon" className="size-10 rounded-none" aria-label={t.zoomIn} onClick={() => map.current?.zoomIn()}><Plus className="size-[18px]" /></Button><Button variant="ghost" size="icon" className="size-10 rounded-none" aria-label={t.zoomOut} onClick={() => map.current?.zoomOut()}><Minus className="size-[18px]" /></Button></div>
      {none ? <div className="empty over"><h2>{t.mapEmpty}</h2><p>{t.mapHint}</p></div>
        : points && (points.without_place > 0 || guessed) && <p className="mapnote">{points.without_place > 0 && <span>{t.withoutPlace(points.without_place)}</span>}{guessed && <span>{t.guessedDot}</span>}</p>}
    </div>
    {area && <div className="here" data-scroll><Button variant="ghost" size="icon" className="shut size-10 rounded-full" aria-label={t.close} onClick={() => setArea(null)}><X className="size-5" /></Button>{children}</div>}
  </div>;
}
