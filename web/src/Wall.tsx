import { Layers, Check, Star } from "lucide-react";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Button } from "@/components/ui/button";
import { t } from "./i18n";
import { estimateMonth, layoutDays, layoutFlat, ratio, visible, type Block, type Metrics } from "./lib/layout";
import type { PhotoSource, Section } from "./lib/source";
import type { Photo } from "./types";

const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);
const metrics = (width: number, flat: boolean): Metrics => ({ width, row: width < 560 ? 116 : width < 1000 ? 172 : 204, gap: width < 560 ? 3 : 5, head: flat ? 0 : width < 560 ? 48 : 58, space: flat ? 0 : width < 560 ? 14 : 22 });

interface Laid { blocks: Block[]; height: number }
interface Props {
  source: PhotoSource; picked: Set<number>; label: string;
  onOpen(id: number): void; onPick(id: number, range: boolean): void; onStar(p: Photo): void;
}

/** 照片墙：只画屏幕附近的行。没取回的月份先占估计的高度，取回后保持眼前的照片不动。 */
export function Wall({ source, picked, label, onOpen, onPick, onStar }: Props) {
  const box = useRef<HTMLDivElement>(null), scroller = useRef<HTMLElement | null>(null);
  const [width, setWidth] = useState(0), [view, setView] = useState({ top: 0, height: 900 });
  const flat = !source.byMonth;
  const m = useMemo(() => metrics(width, flat), [width, flat]);

  useLayoutEffect(() => {
    const el = box.current!, sc = scroller.current = el.closest<HTMLElement>("[data-scroll]")!;
    const measure = () => { setWidth(Math.floor(el.clientWidth)); setView({ top: sc.scrollTop - el.offsetTop, height: sc.clientHeight }); };
    let frame = 0;
    const onScroll = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(() => setView({ top: sc.scrollTop - el.offsetTop, height: sc.clientHeight })); };
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(el); watch.observe(sc);
    sc.addEventListener("scroll", onScroll, { passive: true });
    return () => { watch.disconnect(); sc.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); };
  }, []);

  // 按“这批照片 + 这个宽度”缓存排版，滚动时不重算
  const cache = useRef(new WeakMap<Photo[], { m: Metrics; laid: Laid }>());
  const lay = (s: Section): Laid => {
    if (!s.photos.length) return { blocks: [], height: 0 };
    const hit = cache.current.get(s.photos);
    if (hit?.m === m) return hit.laid;
    const laid = flat ? layoutFlat(s.photos, m) : layoutDays(s.photos, m);
    cache.current.set(s.photos, { m, laid });
    return laid;
  };
  const placed = useMemo(() => {
    let top = 0;
    return width ? source.sections.map(s => {
      const laid = lay(s), rest = s.done ? 0 : estimateMonth(Math.max(1, s.count - s.photos.length), m);
      const at = { s, laid, top, height: laid.height + rest };
      top += at.height;
      return at;
    }) : [];
    // lay 只依赖 m 和各段内容，内容变化由 version 反映
  }, [source, source.version, m, width]);
  const total = placed.length ? placed.at(-1)!.top + placed.at(-1)!.height : 0;

  // 记住屏幕顶上那一行是谁；上方高度变了就把滚动位置补回来
  const anchor = useRef<{ key: string; photo: number; offset: number } | null>(null);
  useLayoutEffect(() => {
    const a = anchor.current, sc = scroller.current;
    if (!a || !sc || view.top <= 0) return;
    const p = placed.find(p => p.s.key === a.key);
    if (!p) return;
    const b = a.photo < 0 ? undefined : p.laid.blocks.find(b => b.kind === "row" && b.start <= a.photo && a.photo < b.end);
    const want = p.top + (b?.top ?? 0) + a.offset, now = sc.scrollTop - box.current!.offsetTop;
    if (Math.abs(want - now) > 1) { sc.scrollTop += want - now; setView(v => ({ ...v, top: want })); }
  }, [placed]);
  useLayoutEffect(() => {
    const p = placed.findLast(p => p.top <= Math.max(0, view.top));
    if (!p) { anchor.current = null; return; }
    const row = visible(p.laid.blocks, view.top - p.top, Infinity).find(b => b.kind === "row");
    anchor.current = row?.kind === "row" ? { key: p.s.key, photo: row.start, offset: view.top - p.top - row.top } : { key: p.s.key, photo: -1, offset: view.top - p.top };
  }, [placed, view]);

  // 多画一屏，多取两屏
  const near = placed.filter(p => p.top + p.height > view.top - view.height && p.top < view.top + view.height * 2);
  useEffect(() => {
    const ask = () => {
      for (const p of placed) {
        if (p.s.done || p.s.loading || p.s.failed) continue;
        const start = p.top + p.laid.height;
        if (start < view.top + view.height * 3 && p.top + p.height > view.top - view.height * 2) void source.more(p.s);
      }
    };
    // 拖着滚动条飞快掠过时不取，停下来再取
    const timer = setTimeout(ask, 60);
    return () => clearTimeout(timer);
  }, [placed, view, source]);

  const jump = useCallback((key: string) => {
    const p = placed.find(p => p.s.key <= key) ?? placed.at(-1);
    if (p && scroller.current) { anchor.current = null; scroller.current.scrollTop = p.top + box.current!.offsetTop; }
  }, [placed]);
  const current = placed.findLast(p => p.top <= view.top + view.height * 0.25)?.s.key ?? placed[0]?.s.key ?? "";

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

  return <>
    <div ref={box} className={picked.size ? "wall picking" : "wall"} role="group" aria-label={label} style={{ height: total }} onKeyDown={onKey}>
      {near.map(p => <SectionView key={p.s.key} s={p.s} top={p.top} laid={p.laid} height={p.height} from={view.top - p.top - view.height} to={view.top - p.top + view.height * 2}
        m={m} picked={picked} onOpen={onOpen} onPick={onPick} onStar={onStar} retry={() => void source.more(p.s)} />)}
    </div>
    {!flat && <Years sections={source.sections} current={current} jump={jump} />}
  </>;
}

interface SectionProps extends Omit<Props, "source" | "label"> { s: Section; top: number; laid: Laid; height: number; from: number; to: number; m: Metrics; retry(): void }
function SectionView({ s, top, laid, height, from, to, m, picked, onOpen, onPick, onStar, retry }: SectionProps) {
  return <section style={{ position: "absolute", top, left: 0, right: 0, height }}>
    {visible(laid.blocks, from, to).map(b => {
      if (b.kind === "day") {
        const list = s.photos.slice(b.first, b.first + b.count), d = day(b.date);
        return <h2 key={b.date} className="day" style={{ top: b.top, left: b.left, width: b.width, height: b.height }}>{t.day(d)}<span className="wk">{t.weekday(d)}</span><DayPlace list={list} /></h2>;
      }
      let left = b.left;
      return s.photos.slice(b.start, b.end).map(p => {
        const w = ratio(p) * b.height, x = left;
        left += w + m.gap;
        return <Tile key={p.id} p={p} x={x} y={b.top} w={w} h={b.height} picked={picked.has(p.id)} picking={picked.size > 0} onOpen={onOpen} onPick={onPick} onStar={onStar} />;
      });
    })}
    {!s.done && (s.failed
      ? <div className="gap failed" style={{ top: laid.height, height: height - laid.height }}><p>{t.loadFailed}<Button variant="secondary" onClick={retry}>{t.retry}</Button></p></div>
      : <div className="gap" aria-hidden="true" style={{ top: laid.height + (laid.height ? 0 : m.head), height: Math.max(0, height - laid.height - m.head), ["--row" as string]: `${m.row + m.gap}px` }}>{s.key && !laid.height && <span>{t.month(s.key.slice(0, 4), s.key.slice(5))}</span>}</div>)}
  </section>;
}

/** 当天去了哪里：最多列两个地名；只要有一张是照片自带的，就不算推测。 */
function DayPlace({ list }: { list: Photo[] }) {
  const names = new Map<string, { n: number; sure: boolean }>();
  for (const p of list) if (p.place_name) { const v = names.get(p.place_name) ?? { n: 0, sure: false }; v.n++; v.sure ||= !p.place_inferred; names.set(p.place_name, v); }
  const top = [...names].sort((a, b) => b[1].n - a[1].n).slice(0, 2);
  if (!top.length) return null;
  const sure = top.some(([, v]) => v.sure);
  return <span className={sure ? "pl" : "pl guess"} title={sure ? undefined : t.guessedPlace}>{top.map(([n]) => n).join(" · ")}{!sure && <span className="sr">{t.guessedPlace}</span>}</span>;
}

interface TileProps { p: Photo; x: number; y: number; w: number; h: number; picked: boolean; picking: boolean; onOpen(id: number): void; onPick(id: number, range: boolean): void; onStar(p: Photo): void }
const Tile = memo(function Tile({ p, x, y, w, h, picked, picking, onOpen, onPick, onStar }: TileProps) {
  const click = (e: MouseEvent) => picking || e.metaKey || e.ctrlKey || e.shiftKey ? onPick(p.id, e.shiftKey) : onOpen(p.id);
  const name = [t.day(day(p.taken.at)), p.place_name, p.description, p.burst > 0 && t.burst(p.burst)].filter(Boolean).join("，");
  return <div data-id={p.id} className={`tile${p.starred ? " starred" : ""}${picked ? " picked" : ""}`} style={{ transform: `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`, width: w, height: h }}>
    <button className="open" aria-label={name} onClick={click}>{p.thumb_url ? <img src={h > 260 && p.preview_url ? p.preview_url : p.thumb_url} alt="" decoding="async" draggable={false} /> : null}</button>
    <button className="pick" aria-label={t.select} aria-pressed={picked} onClick={e => onPick(p.id, e.shiftKey)}><Check size={14} strokeWidth={3} /></button>
    <button className="fav" aria-label={p.starred ? t.unstar : t.star} aria-pressed={p.starred} onClick={() => onStar(p)}><Star size={18} /></button>
    {p.has_raw && <span className="raw">RAW</span>}
    {p.burst > 0 && <span className="many" aria-hidden="true"><Layers size={14} />{p.burst}</span>}
  </div>;
});

/** 右侧年份条：间距按有照片的年份平均分，点一下或拖动都能跳。 */
function Years({ sections, current, jump }: { sections: Section[]; current: string; jump(key: string): void }) {
  const nav = useRef<HTMLElement>(null);
  const years = useMemo(() => {
    const first = new Map<string, string>();
    for (const s of sections) if (!first.has(s.key.slice(0, 4))) first.set(s.key.slice(0, 4), s.key);
    return [...first];
  }, [sections]);
  if (years.length < 2) return null;
  const now = current.slice(0, 4);
  const drag = (y: number) => {
    const r = nav.current!.getBoundingClientRect();
    const hit = years[Math.max(0, Math.min(years.length - 1, Math.floor((y - r.top) / r.height * years.length)))];
    if (hit && hit[0] !== now) jump(hit[1]);
  };
  return <nav ref={nav} className="years" aria-label={t.years} onPointerMove={e => { if (e.buttons) drag(e.clientY); }}>
    {years.map(([y, key]) => <button key={y} aria-current={y === now ? "true" : undefined} onClick={() => jump(key)}>{y}</button>)}
  </nav>;
}
