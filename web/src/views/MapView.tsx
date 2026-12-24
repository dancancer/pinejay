import type { FeatureCollection } from "geojson";
import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import { Minus, Plus, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { mend } from "../lib/world";
import type { MapPoint } from "../types";

maplibregl.setWorkerUrl(workerUrl);
const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/** 底图只有陆地轮廓，不画国界；随程序自带：看地图不会向任何网站发请求，也就不会把去过哪里告诉别人。 */
async function land(): Promise<FeatureCollection> {
  const [{ feature }, { default: topo }] = await Promise.all([import("topojson-client"), import("world-atlas/land-50m.json")]);
  return mend(feature(topo as never, (topo as unknown as { objects: { land: never } }).objects.land) as unknown as FeatureCollection);
}

export function MapView({ area, setArea, children, theme }: { area: string | null; setArea(a: string | null): void; children: ReactNode; theme: string }) {
  const box = useRef<HTMLDivElement>(null), map = useRef<maplibregl.Map | null>(null), marks = useRef(new Map<string, maplibregl.Marker>());
  const [points, setPoints] = useState<{ points: MapPoint[]; total: number; without_place: number } | null>(null);
  const choose = useRef(setArea); choose.current = setArea;

  useEffect(() => {
    const m = map.current = new maplibregl.Map({
      container: box.current!, attributionControl: false, dragRotate: false, pitchWithRotate: false, touchPitch: false, renderWorldCopies: true,
      center: [105, 32], zoom: 2.4, maxZoom: 14, minZoom: 1,
      style: { version: 8, sources: {}, layers: [{ id: "sea", type: "background", paint: { "background-color": css("--sea") } }] },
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
    m.on("load", async () => {
      m.addSource("land", { type: "geojson", data: await land(), tolerance: 0.2 });
      m.addLayer({ id: "land", type: "fill", source: "land", paint: { "fill-color": css("--land"), "fill-outline-color": css("--coast") } });
    });
    m.on("moveend", () => void load());
    // 先看全世界有哪些点，再把镜头对准它们
    void api.map({ zoom: 3 }).then(r => {
      if (first && r.points.length) {
        first = false;
        const bounds = new maplibregl.LngLatBounds();
        for (const p of r.points) bounds.extend([p.lon, p.lat]);
        m.fitBounds(bounds, { padding: 90, maxZoom: 9, animate: false });
      } else setPoints(r);
    }).catch(() => setPoints({ points: [], total: 0, without_place: 0 }));
    const size = new ResizeObserver(() => m.resize());
    size.observe(box.current!);
    return () => { size.disconnect(); stop.abort(); marks.current.clear(); m.remove(); map.current = null; };
  }, []);

  useEffect(() => {
    const m = map.current;
    if (!m?.getLayer("sea")) return;
    m.setPaintProperty("sea", "background-color", css("--sea"));
    if (m.getLayer("land")) { m.setPaintProperty("land", "fill-color", css("--land")); m.setPaintProperty("land", "fill-outline-color", css("--coast")); }
  }, [theme]);

  useEffect(() => {
    const m = map.current;
    if (!m || !points) return;
    const keep = new Set<string>();
    for (const p of points.points) {
      const key = `${p.photo_id}:${p.count}:${p.bbox}`;
      keep.add(key);
      let mark = marks.current.get(key);
      if (!mark) {
        const b = document.createElement("button"), size = Math.round(40 + Math.min(26, Math.log10(p.count) * 9));
        b.className = p.inferred ? "pin guess" : "pin";
        b.style.width = b.style.height = `${size}px`;
        b.setAttribute("aria-label", t.count(p.count) + (p.inferred ? `，${t.guessedPlace}` : ""));
        const img = document.createElement("img");
        img.alt = ""; img.src = `/api/v1/photos/${p.photo_id}/thumb`; img.onerror = () => img.remove();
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
      <div className="zoom"><button aria-label={t.zoomIn} onClick={() => map.current?.zoomIn()}><Plus size={18} /></button><button aria-label={t.zoomOut} onClick={() => map.current?.zoomOut()}><Minus size={18} /></button></div>
      {none ? <div className="empty over"><h2>{t.mapEmpty}</h2><p>{t.mapHint}</p></div>
        : points && (points.without_place > 0 || guessed) && <p className="mapnote">{points.without_place > 0 && <span>{t.withoutPlace(points.without_place)}</span>}{guessed && <span>{t.guessedDot}</span>}</p>}
    </div>
    {area && <div className="here" data-scroll><button className="ib shut" aria-label={t.close} onClick={() => setArea(null)}><X /></button>{children}</div>}
  </div>;
}
