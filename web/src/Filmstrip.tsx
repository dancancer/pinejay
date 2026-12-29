import { ChevronDown, ChevronLeft, Film, PanelBottom, PanelLeft, Star } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { t } from "./i18n";
import { countAll, indexOf, slice } from "./lib/filmstrip";
import type { PhotoSource } from "./lib/source";

export type FilmSide = "bottom" | "left";
const STEP = 68, SPARE = 6;
const TOOL = "size-8 rounded-full text-white/80 hover:bg-white/15 hover:text-white dark:hover:bg-white/15";

/** 看大图时的缩略图列表：和照片墙用同一份数据，只画看得见的几格，翻到没取过的月份再去取。 */
export function Filmstrip({ source, id, side, movable, onMove, onSide, onHide }: { source: PhotoSource; id: number; side: FilmSide; movable: boolean; onMove(id: number): void; onSide(side: FilmSide): void; onHide(): void }) {
  const scroller = useRef<HTMLDivElement>(null), across = side === "bottom";
  const version = useSyncExternalStore(source.subscribe, source.snapshot);
  const total = useMemo(() => countAll(source.sections), [source, version]);
  const now = useMemo(() => indexOf(source.sections, id), [source, version, id]);
  const [view, setView] = useState({ first: 0, last: -1 });
  const { cells, missing } = useMemo(() => slice(source.sections, view.first, view.last), [source, version, view]);

  const measure = useCallback(() => {
    const el = scroller.current;
    if (!el) return;
    const at = across ? el.scrollLeft : el.scrollTop, room = across ? el.clientWidth : el.clientHeight;
    const first = Math.max(0, Math.floor(at / STEP) - SPARE), last = Math.ceil((at + room) / STEP) + SPARE;
    setView(v => v.first === first && v.last === last ? v : { first, last });
  }, [across]);

  const nowRef = useRef(now);
  nowRef.current = now;
  const center = useCallback((smooth: boolean) => {
    const el = scroller.current;
    if (!el || nowRef.current < 0) return;
    const at = across ? el.scrollLeft : el.scrollTop, room = across ? el.clientWidth : el.clientHeight;
    const to = Math.max(0, nowRef.current * STEP + STEP / 2 - room / 2);
    // 离得远时直接跳过去，免得一路划过几百张
    el.scrollTo({ [across ? "left" : "top"]: to, behavior: smooth && Math.abs(to - at) < room ? "smooth" : "instant" });
  }, [across]);

  const shown = now >= 0;
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    center(false); measure();
    const watch = new ResizeObserver(() => { center(false); measure(); });
    watch.observe(el);
    // 鼠标滚轮只有上下，横着排时转成左右
    const wheel = (e: WheelEvent) => {
      if (!across || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
      e.preventDefault();
      el.scrollLeft += e.deltaMode === WheelEvent.DOM_DELTA_LINE ? e.deltaY * 16 : e.deltaY;
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => { watch.disconnect(); el.removeEventListener("wheel", wheel); };
  }, [across, center, measure, shown]);

  const was = useRef({ id, now });
  useLayoutEffect(() => {
    const el = scroller.current, { id: oldId, now: old } = was.current;
    was.current = { id, now };
    if (!el || now < 0 || old < 0) return;
    if (oldId !== id) center(true);
    // 前面的月份取完后张数更正了：跟着挪，用户翻到哪还停在哪
    else if (old !== now) el.scrollBy({ [across ? "left" : "top"]: (now - old) * STEP, behavior: "instant" });
  }, [id, now, across, center]);

  // 拖着滚动条飞快掠过时不取，停下来再取；取失败的等再翻动时重试
  const asked = useRef(view);
  useEffect(() => {
    if (!missing.length) return;
    const timer = setTimeout(() => {
      const moved = asked.current !== view;
      asked.current = view;
      for (const s of missing) if (!s.loading && (!s.failed || moved)) void source.more(s);
    }, 80);
    return () => clearTimeout(timer);
  }, [missing, view, source]);

  if (!shown) return null;
  return <div className={`film ${side}`} role="group" aria-label={t.thumbs}>
    <div ref={scroller} className="film-scroll" onScroll={measure}>
      <div className="film-all" style={{ [across ? "width" : "height"]: total * STEP }}>
        {cells.map(({ index, photo }) => {
          const src = photo && (photo.small_url ?? photo.thumb_url);
          return <button key={photo?.id ?? `at-${index}`} type="button" disabled={!photo} tabIndex={index === now ? 0 : -1} aria-label={t.burstNth(index + 1, total)} aria-current={index === now ? "true" : undefined}
            style={{ [across ? "left" : "top"]: index * STEP, ...(photo?.color && { backgroundColor: photo.color }) }} onClick={() => photo && onMove(photo.id)}>
            {src && <img src={src} alt="" draggable={false} />}
            {photo?.video && <Film className="film-kind" size={13} aria-hidden="true" />}
            {photo?.starred && <Star className="film-star" size={12} aria-hidden="true" />}
          </button>;
        })}
      </div>
    </div>
    <div className="film-tools">
      {movable && <Button variant="ghost" size="icon" className={TOOL} aria-label={across ? t.thumbsLeft : t.thumbsBottom} title={across ? t.thumbsLeft : t.thumbsBottom} onClick={() => onSide(across ? "left" : "bottom")}>{across ? <PanelLeft className="size-[18px]" /> : <PanelBottom className="size-[18px]" />}</Button>}
      <Button variant="ghost" size="icon" className={TOOL} aria-label={t.thumbsHide} title={`${t.thumbsHide}  T`} onClick={onHide}>{across ? <ChevronDown className="size-5" /> : <ChevronLeft className="size-5" />}</Button>
    </div>
  </div>;
}
