import { Layers, Check, Star } from "lucide-react";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Button } from "@/components/ui/button";
import { t } from "./i18n";
import { claimWallRestore, registerHistoryView, type WallAnchor } from "./lib/hooks";
import { estimateMonth, layoutDays, layoutFlat, ratio, visible, type Block, type Metrics } from "./lib/layout";
import type { PhotoSource, Section } from "./lib/source";
import { useLookSpec, type LookSpec } from "./looks";
import type { Photo } from "./types";

const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);

interface Laid { blocks: Block[]; height: number }
interface Props {
  source: PhotoSource; picked: Set<number>; label: string;
  flat?: boolean; compact?: boolean; hideYears?: boolean;
  onYearChange?(year: string | null): void;
  onOpen(id: number): void; onPick(id: number, range: boolean): void; onStar(p: Photo): void;
}

/** 照片墙：只画屏幕附近的行。没取回的月份先占估计的高度，取回后保持眼前的照片不动。 */
export function Wall({ source, picked, label, flat, compact, hideYears, onYearChange, onOpen, onPick, onStar }: Props) {
  const spec = useLookSpec();
  const box = useRef<HTMLDivElement>(null), scroller = useRef<HTMLElement | null>(null);
  const [width, setWidth] = useState(0), [view, setView] = useState({ top: 0, height: 900 });
  const isFlat = flat ?? !source.byMonth;
  const { m, useSide } = useMemo(() => spec.metrics(width, isFlat, !!compact), [spec, width, isFlat, compact]);

  // 按“这批照片 + 这个宽度”缓存排版，滚动时不重算
  const cache = useRef(new WeakMap<Photo[], { m: Metrics; laid: Laid }>());
  const lay = (s: Section): Laid => {
    if (!s.photos.length) return { blocks: [], height: 0 };
    const hit = cache.current.get(s.photos);
    if (hit?.m === m) return hit.laid;
    const laid = isFlat ? layoutFlat(s.photos, m) : layoutDays(s.photos, m);
    cache.current.set(s.photos, { m, laid });
    return laid;
  };
  const placed = useMemo(() => {
    let top = 0, prevYear = "";
    return width ? source.sections.map((s, idx) => {
      const year = !isFlat && s.key ? s.key.slice(0, 4) : "";
      const { gapBefore, yearHead } = spec.sectionSpacing(prevYear, year, idx, isFlat, m, useSide);
      if (year) prevYear = year;
      top += gapBefore;
      const laid = lay(s), rest = s.done ? 0 : estimateMonth(Math.max(1, s.count - s.photos.length), m);
      const at = { s, laid, top, yearHead, year, height: yearHead + laid.height + rest };
      top += at.height;
      return at;
    }) : [];
    // lay 只依赖 m 和各段内容，内容变化由 version 反映
  }, [source, source.version, m, width, isFlat, useSide, spec]);
  const total = placed.length ? placed.at(-1)!.top + placed.at(-1)!.height : 0;

  type PlacedItem = (typeof placed)[number];
  const placedRef = useRef(placed);
  placedRef.current = placed;
  const layoutRef = useRef({ m, useSide });
  layoutRef.current = { m, useSide };

  // 记住屏幕顶上那一行是谁；上方高度变了、窗口改宽或后退返回时都靠它保持位置
  const anchor = useRef<WallAnchor | null>(null);
  const restoring = useRef<{ anchor: WallAnchor; done(): void } | null>(null);
  const applyingAnchor = useRef(false);
  const applyRaf = useRef(0);

  const findRow = (p: PlacedItem, a: WallAnchor, allowIndexFallback: boolean): Extract<Block, { kind: "row" }> | undefined => {
    if (a.photo < 0 && a.photoId == null) return undefined;
    if (a.photoId != null) {
      const idx = p.s.photos.findIndex(x => x.id === a.photoId);
      if (idx >= 0) return p.laid.blocks.find((b): b is Extract<Block, { kind: "row" }> => b.kind === "row" && b.start <= idx && idx < b.end);
      if (!allowIndexFallback) return undefined;
    }
    if (a.photo >= 0) return p.laid.blocks.find((b): b is Extract<Block, { kind: "row" }> => b.kind === "row" && b.start <= a.photo && a.photo < b.end);
    return undefined;
  };

  const captureAnchor = useCallback((): WallAnchor | null => {
    const sc = scroller.current, el = box.current, list = placedRef.current;
    if (!sc || !el || !list.length) return null;
    const top = sc.scrollTop - el.offsetTop;
    // 在顶部或照片墙上方（例如上方的子文件夹卡片里）时不记照片墙锚点，交给页面像素恢复
    if (sc.scrollTop <= 0 || top < 0) return null;
    const p = list.find(p => p.top + p.height > top + 1) ?? list.at(-1);
    if (!p) return null;
    const { m: metrics, useSide: side } = layoutRef.current;
    // 停在段首标题附近（含跳转留白）时直接锚定段首，避免上方加载或窗口变宽后偏移
    const contentStart = p.top + p.yearHead + (side ? 0 : metrics.head);
    if (top < contentStart) return { key: p.s.key, photo: -1, offset: top - p.top };
    const row = visible(p.laid.blocks, top - p.top - p.yearHead, Infinity).find(b => b.kind === "row");
    return row?.kind === "row"
      ? { key: p.s.key, photo: row.start, photoId: p.s.photos[row.start]?.id, offset: top - p.top - p.yearHead - row.top }
      : { key: p.s.key, photo: -1, offset: top - p.top };
  }, []);

  const applyScroll = (sc: HTMLElement, el: HTMLElement, target: number) => {
    cancelAnimationFrame(applyRaf.current);
    applyingAnchor.current = true;
    sc.scrollTop = target;
    setView(v => ({ ...v, top: sc.scrollTop - el.offsetTop }));
    applyRaf.current = requestAnimationFrame(() => { applyingAnchor.current = false; });
  };

  useLayoutEffect(() => {
    const el = box.current!, sc = scroller.current = el.closest<HTMLElement>("[data-scroll]")!;
    const measure = () => { setWidth(Math.floor(el.clientWidth)); setView({ top: sc.scrollTop - el.offsetTop, height: sc.clientHeight }); };
    let frame = 0;
    const onScroll = () => {
      // 滚动时同步刷新锚点，避免宽度变化或月份加载赶在下一帧前用旧锚点把位置拉回去
      if (!restoring.current && !applyingAnchor.current) anchor.current = captureAnchor();
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => setView({ top: sc.scrollTop - el.offsetTop, height: sc.clientHeight }));
    };
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(el); watch.observe(sc);
    sc.addEventListener("scroll", onScroll, { passive: true });
    return () => { watch.disconnect(); sc.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); cancelAnimationFrame(applyRaf.current); };
  }, [captureAnchor]);

  // 挂载或切换数据源时认领历史后退/刷新带回来的照片墙锚点
  useLayoutEffect(() => {
    const claimed = claimWallRestore(() => { restoring.current = null; });
    if (claimed) {
      restoring.current = claimed;
      anchor.current = claimed.anchor;
    } else {
      restoring.current = null;
    }
    return () => {
      if (restoring.current) {
        const r = restoring.current;
        restoring.current = null;
        r.done();
      }
    };
  }, [source]);

  // 离开页面或滚动停稳时把当前照片墙锚点写入历史条目
  useEffect(() => registerHistoryView(() => ({ wall: restoring.current ? restoring.current.anchor : captureAnchor() })), [captureAnchor]);

  useLayoutEffect(() => {
    const sc = scroller.current, el = box.current;
    if (!sc || !el) return;
    const r = restoring.current;
    if (r) {
      if (!placed.length) return;
      const a = r.anchor;
      const p = placed.find(x => x.s.key === a.key);
      if (!p) {
        restoring.current = null;
        r.done();
        return;
      }
      if (a.photo >= 0 || a.photoId != null) {
        const b = findRow(p, a, p.s.done || p.s.failed);
        if (b) {
          const target = Math.max(0, Math.round(el.offsetTop + p.top + p.yearHead + b.top + a.offset));
          applyScroll(sc, el, target);
          anchor.current = { key: a.key, photo: b.start, photoId: p.s.photos[b.start]?.id, offset: a.offset };
          restoring.current = null;
          r.done();
          return;
        }
        if (!p.s.done && !p.s.failed) {
          const approx = p.s.count > 0 && a.photo >= 0
            ? Math.min(Math.max(0, p.height - p.yearHead), Math.round((a.photo / p.s.count) * Math.max(0, p.height - p.yearHead)))
            : 0;
          const target = Math.max(0, Math.round(el.offsetTop + p.top + p.yearHead + approx + a.offset));
          if (Math.abs(sc.scrollTop - target) > 1) applyScroll(sc, el, target);
          anchor.current = a;
          return;
        }
      }
      const target = Math.max(0, Math.round(el.offsetTop + p.top + a.offset));
      applyScroll(sc, el, target);
      anchor.current = { key: a.key, photo: -1, offset: a.offset };
      restoring.current = null;
      r.done();
      return;
    }

    const a = anchor.current;
    if (!a || sc.scrollTop <= 0) return;
    const p = placed.find(p => p.s.key === a.key);
    if (!p) return;
    const b = findRow(p, a, true);
    const want = p.top + (b ? p.yearHead + b.top : 0) + a.offset;
    const now = sc.scrollTop - el.offsetTop;
    if (Math.abs(want - now) > 1) applyScroll(sc, el, Math.max(0, Math.round(want + el.offsetTop)));
  }, [placed]);

  useLayoutEffect(() => {
    if (restoring.current) return;
    anchor.current = captureAnchor();
  }, [placed, view, m.head, useSide, captureAnchor]);

  // 多画一屏，多取两屏；正在按历史锚点恢复时立刻拉取目标段不等防抖
  const near = placed.filter(p => p.top + p.height > view.top - view.height && p.top < view.top + view.height * 2);
  useEffect(() => {
    const r = restoring.current;
    if (r && (r.anchor.photo >= 0 || r.anchor.photoId != null)) {
      const target = placed.find(p => p.s.key === r.anchor.key);
      if (target && !target.s.done && !target.s.loading && !target.s.failed) void source.more(target.s);
    }
    const ask = () => {
      for (const p of placed) {
        if (p.s.done || p.s.loading || p.s.failed) continue;
        const start = p.top + p.yearHead + p.laid.height;
        if (start < view.top + view.height * 3 && p.top + p.height > view.top - view.height * 2) void source.more(p.s);
      }
    };
    // 拖着滚动条飞快掠过时不取，停下来再取
    const timer = setTimeout(ask, 60);
    return () => clearTimeout(timer);
  }, [placed, view, source]);

  const oldest = source.filters.sort === "oldest";
  const jump = useCallback((key: string) => {
    if (restoring.current) {
      const r = restoring.current;
      restoring.current = null;
      r.done();
    }
    const p = placed.find(p => oldest ? p.s.key >= key : p.s.key <= key) ?? placed.at(-1);
    const el = box.current, sc = scroller.current;
    if (p && el && sc) {
      const offset = -spec.jumpOffset;
      const target = p.top === 0 ? 0 : Math.max(0, Math.round(p.top + el.offsetTop + offset));
      anchor.current = { key: p.s.key, photo: -1, offset: target - el.offsetTop - p.top };
      applyScroll(sc, el, target);
    }
  }, [placed, oldest, spec.jumpOffset]);
  const current = placed.findLast(p => p.top <= view.top + view.height * 0.25)?.s.key ?? placed[0]?.s.key ?? "";
  const currentYear = isFlat ? null : (current.slice(0, 4) || null);

  useEffect(() => { onYearChange?.(currentYear); }, [currentYear, onYearChange]);
  useEffect(() => () => onYearChange?.(null), [onYearChange]);

  // 键盘：方向键在照片之间移动
  const onKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const from = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>("[data-id]");
    if (!from || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    const all = [...box.current!.querySelectorAll<HTMLElement>("[data-id]")], i = all.indexOf(from);
    let to = e.key === "ArrowLeft" ? all[i - 1] : e.key === "ArrowRight" ? all[i + 1] : undefined;
    if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      const r = from.getBoundingClientRect(), x = r.left + r.width / 2, down = e.key === "ArrowDown";
      const rows = all.map(el => ({ el, r: el.getBoundingClientRect() })).filter(o => down ? o.r.top > r.top + 2 : o.r.top < r.top - 2);
      const y = down ? Math.min(...rows.map(o => o.r.top)) : Math.max(...rows.map(o => o.r.top));
      to = rows.filter(o => Math.abs(o.r.top - y) < 2).sort((a, b) => Math.abs(a.r.left + a.r.width / 2 - x) - Math.abs(b.r.left + b.r.width / 2 - x))[0]?.el;
    }
    const btn = to?.querySelector<HTMLElement>(".open");
    btn?.focus({ preventScroll: true });
    to?.scrollIntoView({ block: "nearest" });
  };

  const Years = spec.Years;
  return <>
    <div ref={box} className={picked.size ? "wall picking" : "wall"} role="group" aria-label={label} style={{ height: total }} onKeyDown={onKey}>
      {near.map(p => <SectionView key={p.s.key} s={p.s} top={p.top} yearHead={p.yearHead} year={p.year} laid={p.laid} height={p.height}
        from={view.top - p.top - view.height} to={view.top - p.top + view.height * 2}
        m={m} flat={isFlat} useSide={useSide} spec={spec} picked={picked} onOpen={onOpen} onPick={onPick} onStar={onStar} retry={() => void source.more(p.s)} />)}
    </div>
    {source.byMonth && !isFlat && !hideYears && <Years sections={source.sections} current={current} jump={jump} />}
  </>;
}

interface SectionProps extends Omit<Props, "source" | "label" | "flat" | "compact" | "hideYears" | "onYearChange"> {
  s: Section; top: number; yearHead: number; year: string; laid: Laid; height: number; from: number; to: number; m: Metrics; flat: boolean; useSide: boolean; spec: LookSpec; retry(): void;
}
function SectionView({ s, top, yearHead, year, laid, height, from, to, m, flat, useSide, spec, picked, onOpen, onPick, onStar, retry }: SectionProps) {
  const YearSep = spec.YearSep;
  const DayHeader = spec.DayHeader;
  return <section style={{ position: "absolute", top, left: 0, right: 0, height }}>
    {yearHead > 0 && <YearSep year={year} height={yearHead} />}
    {visible(laid.blocks, from - yearHead, to - yearHead).map(b => {
      if (b.kind === "day") {
        const list = s.photos.slice(b.first, b.first + b.count);
        return <DayHeader key={b.date} block={b} photos={list} sectionKey={s.key} offsetY={yearHead} useSide={useSide} />;
      }
      let left = b.left;
      return s.photos.slice(b.start, b.end).map(p => {
        const w = ratio(p) * b.height, x = left;
        left += w + m.gap;
        return <Tile key={p.id} p={p} x={x} y={b.top + yearHead} w={w} h={b.height} flat={flat} TileMeta={spec.TileMeta} picked={picked.has(p.id)} picking={picked.size > 0} onOpen={onOpen} onPick={onPick} onStar={onStar} />;
      });
    })}
    {!s.done && (s.failed
      ? <div className="gap failed" style={{ top: yearHead + laid.height, height: Math.max(0, height - yearHead - laid.height) }}><p>{t.loadFailed}<Button variant="secondary" onClick={retry}>{t.retry}</Button></p></div>
      : <div className="gap" aria-hidden="true" style={{ top: yearHead + laid.height + (laid.height || useSide ? 0 : m.head), height: Math.max(0, height - yearHead - laid.height - (useSide ? 0 : m.head)), ["--row" as string]: `${m.row + m.gap}px` }}>{s.key && !laid.height && !useSide && <span>{t.month(s.key.slice(0, 4), s.key.slice(5))}</span>}</div>)}
  </section>;
}

interface TileProps { p: Photo; x: number; y: number; w: number; h: number; flat: boolean; TileMeta: LookSpec["TileMeta"]; picked: boolean; picking: boolean; onOpen(id: number): void; onPick(id: number, range: boolean): void; onStar(p: Photo): void }
const Tile = memo(function Tile({ p, x, y, w, h, flat, TileMeta, picked, picking, onOpen, onPick, onStar }: TileProps) {
  const click = (e: MouseEvent) => picking || e.metaKey || e.ctrlKey || e.shiftKey ? onPick(p.id, e.shiftKey) : onOpen(p.id);
  const name = [t.day(day(p.taken.at)), p.place_name, p.description, p.burst > 0 && t.burst(p.burst)].filter(Boolean).join("，");
  return <div data-id={p.id} className={`tile${p.starred ? " starred" : ""}${picked ? " picked" : ""}`} style={{ transform: `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`, width: w, height: h }}>
    <button className="open" aria-label={name} onClick={click}>{p.thumb_url ? <img src={h > 260 && p.preview_url ? p.preview_url : p.thumb_url} alt="" decoding="async" draggable={false} /> : null}</button>
    <button className="pick" aria-label={t.select} aria-pressed={picked} onClick={e => onPick(p.id, e.shiftKey)}><Check size={14} strokeWidth={3} /></button>
    <button className="fav" aria-label={p.starred ? t.unstar : t.star} aria-pressed={p.starred} onClick={() => onStar(p)}><Star size={18} /></button>
    <TileMeta photo={p} flat={flat} />
    {p.burst > 0 && <span className="many" aria-hidden="true"><Layers size={14} />{p.burst}</span>}
  </div>;
});
