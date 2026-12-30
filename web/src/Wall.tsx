import { useCan } from "./lib/permissions";
import { Layers, Check, Play, SlidersHorizontal, Star } from "lucide-react";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Button } from "@/components/ui/button";
import { DayPlace } from "./components/DayPlace";
import { lang, t } from "./i18n";
import { claimWallRestore, isRestoringScroll, registerHistoryView, type WallAnchor } from "./lib/hooks";
import { estimateMonth, layoutDays, layoutFlat, ratio, visible, type Block, type Metrics } from "./lib/layout";
import { useMarquee, type Area } from "./lib/marquee";
import { duration } from "./lib/size";
import type { PhotoSource, Section } from "./lib/source";
import { useLookSpec, type LookSpec } from "./looks";
import type { Photo } from "./types";

const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);
// 屏幕尺寸与清晰度档位启动时一次定好，缩放窗口不重新拉整墙图片
const IS_PHONE = typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches;
const USE_SMALL = typeof matchMedia === "function" && matchMedia("(max-width: 760px) and (orientation: portrait)").matches;
const DWELL_MS = 80;
const BEHIND_DWELL_MS = 180;
const FAST_SPEED = 2400; // 仅手机端生效：超过每秒 2400 像素视为飞快掠过，不请求掠过的图片
const loadedUrls = new Set<string>();
function rememberLoaded(url: string) {
  if (loadedUrls.size > 5000) loadedUrls.clear();
  loadedUrls.add(url);
}

interface Laid { blocks: Block[]; height: number }
interface Props {
  source: PhotoSource; picked: Set<number>; label: string;
  flat?: boolean; compact?: boolean; hideYears?: boolean; readonly?: boolean;
  onYearChange?(year: string | null): void;
  onOpen(id: number): void; onPick(id: number, range: boolean): void; onPickMany?(ids: number[], on: boolean): void; onFrame?(next: Set<number>): void; onStar(p: Photo): void;
}

/** 照片墙：只画屏幕附近的行。没取回的月份先占估计的高度，取回后保持眼前的照片不动。 */
export function Wall({ source, picked, label, flat, compact, hideYears, readonly, onYearChange, onOpen, onPick, onPickMany, onFrame, onStar }: Props) {
  const spec = useLookSpec();
  const box = useRef<HTMLDivElement>(null), scroller = useRef<HTMLElement | null>(null);
  const [width, setWidth] = useState(0), [view, setView] = useState({ top: 0, height: 900 });
  const [motion, setMotion] = useState<{ dir: 1 | -1; fast: boolean; idle: boolean }>({ dir: 1, fast: false, idle: true });
  const scrollRef = useRef({ top: 0, time: 0, speed: 0, dir: 1 as 1 | -1 });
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
    const top = sc.scrollTop - el.offsetTop;
    // 位置恢复、锚点回补、年份跳转会一次跳很远，清零手机端测速状态，避免误判为“飞快掠过”
    scrollRef.current = { top, time: 0, speed: 0, dir: 1 };
    if (IS_PHONE) setMotion(cur => (cur.fast || !cur.idle ? { dir: 1, fast: false, idle: true } : cur));
    setView(v => ({ ...v, top }));
    applyRaf.current = requestAnimationFrame(() => { applyingAnchor.current = false; });
  };

  useLayoutEffect(() => {
    const el = box.current!, sc = scroller.current = el.closest<HTMLElement>("[data-scroll]")!;
    const measure = () => {
      const top = sc.scrollTop - el.offsetTop;
      setWidth(Math.floor(el.clientWidth));
      setView({ top, height: sc.clientHeight });
      scrollRef.current.top = top;
    };
    let frame = 0, settle = 0;
    const onScroll = () => {
      // 滚动时同步刷新锚点，避免宽度变化或月份加载赶在下一帧前用旧锚点把位置拉回去
      const suppressed = !!(restoring.current || applyingAnchor.current || isRestoringScroll());
      if (!suppressed) anchor.current = captureAnchor();
      else {
        scrollRef.current.time = 0;
        scrollRef.current.speed = 0;
        if (IS_PHONE) setMotion(cur => (cur.fast || !cur.idle ? { dir: 1, fast: false, idle: true } : cur));
      }
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const nextTop = sc.scrollTop - el.offsetTop;
        if (IS_PHONE && !suppressed && !restoring.current && !applyingAnchor.current && !isRestoringScroll()) {
          const now = performance.now();
          const prev = scrollRef.current;
          const dy = nextTop - prev.top;
          if (prev.time > 0 && Math.abs(dy) > 0.5) {
            const dt = Math.max(1, now - prev.time);
            const instant = (Math.abs(dy) * 1000) / dt;
            // 突然高速甩屏立刻拉高速度并暂停预取，减速时平滑回落
            prev.speed = instant > prev.speed ? instant : prev.speed * 0.5 + instant * 0.5;
            prev.dir = dy > 0 ? 1 : -1;
          }
          prev.top = nextTop;
          prev.time = now;
          if (Math.abs(dy) > 0.5) {
            const fast = prev.speed > FAST_SPEED;
            setMotion(cur => (cur.dir === prev.dir && cur.fast === fast && !cur.idle ? cur : { dir: prev.dir, fast, idle: false }));
            clearTimeout(settle);
            settle = window.setTimeout(() => {
              scrollRef.current.speed = 0;
              scrollRef.current.time = 0;
              setMotion(cur => (cur.fast || !cur.idle ? { ...cur, fast: false, idle: true } : cur));
            }, 90);
          }
        } else {
          scrollRef.current.top = nextTop;
          scrollRef.current.time = 0;
          scrollRef.current.speed = 0;
        }
        setView({ top: nextTop, height: sc.clientHeight });
      });
    };
    // 上方晚到的内容（如“往年今天”）撑开时，用户还没动过就按差值补回，别把刚停好的照片顶走；一旦动过就不再插手
    let offset = el.offsetTop, touched = false;
    const touch = () => { touched = true; };
    const shift = () => {
      const now = el.offsetTop, was = offset, rel = scrollRef.current.top;
      offset = now;
      if (now === was || touched || rel + was <= 0) return;
      if (Math.abs(sc.scrollTop - (rel + now)) > 1) applyScroll(sc, el, Math.round(rel + now));
    };
    measure();
    const watch = new ResizeObserver(() => { shift(); measure(); });
    watch.observe(el); watch.observe(sc);
    if (el.parentElement) watch.observe(el.parentElement);
    const inputs = ["wheel", "touchstart", "pointerdown", "keydown"] as const;
    for (const ev of inputs) window.addEventListener(ev, touch, { capture: true, passive: true });
    sc.addEventListener("scroll", onScroll, { passive: true });
    return () => { watch.disconnect(); for (const ev of inputs) window.removeEventListener(ev, touch, { capture: true }); sc.removeEventListener("scroll", onScroll); cancelAnimationFrame(frame); clearTimeout(settle); cancelAnimationFrame(applyRaf.current); };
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
          anchor.current = a;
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
    // 记住的那张还在原位就不改记：一个月没取完时每行排哪几张还会变，改记成同一行的第一张，取完重排后就会跟着它错开
    const a = anchor.current, sc = scroller.current, el = box.current;
    const p = a?.photoId != null ? placed.find(p => p.s.key === a.key) : undefined, b = p && findRow(p, a!, false);
    if (b && sc && el && Math.abs(p!.top + p!.yearHead + b.top + a!.offset - (sc.scrollTop - el.offsetTop)) <= 1) return;
    anchor.current = captureAnchor();
  }, [placed, view, m.head, useSide, captureAnchor]);

  // 电脑保持原本“多画一屏、多取两屏 + 60ms 停顿防抖”；手机只多取前后一屏；恢复历史锚点时立刻拉取目标段
  const fetchPad = IS_PHONE ? 1 : 2;
  const near = placed.filter(p => p.top + p.height > view.top - view.height && p.top < view.top + view.height * 2);
  const askMoreRef = useRef<() => void>(() => {});
  askMoreRef.current = () => {
    const list = IS_PHONE && motion.dir < 0 ? [...placed].reverse() : placed;
    for (const p of list) {
      if (p.s.done || p.s.loading || p.s.failed) continue;
      const start = p.top + p.yearHead + p.laid.height;
      if (start < view.top + view.height * (fetchPad + 1) && p.top + p.height > view.top - view.height * fetchPad) void source.more(p.s);
    }
  };
  const phoneMoreTimer = useRef(0);
  useEffect(() => () => clearTimeout(phoneMoreTimer.current), []);
  useEffect(() => {
    const r = restoring.current;
    if (r && (r.anchor.photo >= 0 || r.anchor.photoId != null)) {
      const target = placed.find(p => p.s.key === r.anchor.key);
      // 要停的那张可能在这个月很靠后，一次多取些（接口上限 500），少跑几趟
      if (target && !target.s.done && !target.s.loading && !target.s.failed) void source.more(target.s, 500);
    }
    if (!IS_PHONE) {
      // 电脑端沿用原本做法：拖着滚动条飞快掠过时不取，停下来再取
      const timer = setTimeout(() => askMoreRef.current(), 60);
      return () => clearTimeout(timer);
    }
    if (motion.fast && !r) {
      clearTimeout(phoneMoreTimer.current);
      phoneMoreTimer.current = 0;
      return;
    }
    if (motion.idle || r) {
      clearTimeout(phoneMoreTimer.current);
      phoneMoreTimer.current = 0;
      askMoreRef.current();
      return;
    }
    if (!phoneMoreTimer.current) {
      phoneMoreTimer.current = window.setTimeout(() => {
        phoneMoreTimer.current = 0;
        askMoreRef.current();
      }, 60);
    }
  }, [placed, view, source, fetchPad, motion.fast, motion.idle, motion.dir]);

  const oldest = source.filters.sort === "oldest";
  const jump = useCallback((key: string) => {
    if (restoring.current) {
      const r = restoring.current;
      restoring.current = null;
      r.done();
    }
    const p = placed.find(p => p.s.months?.includes(key)) ?? placed.find(p => oldest ? p.s.key >= key : p.s.key <= key) ?? placed.at(-1);
    const el = box.current, sc = scroller.current;
    if (p && el && sc) {
      const offset = -spec.jumpOffset;
      // 整年合成一段的，跳到那个月的第一天；还没取回来就先到这一年开头
      const day = p.s.months && key !== p.s.key ? p.laid.blocks.find(b => b.kind === "day" && b.date.startsWith(key)) : undefined, top = p.top + (day ? p.yearHead + day.top : 0);
      const target = top === 0 ? 0 : Math.max(0, Math.round(top + el.offsetTop + offset));
      anchor.current = { key: p.s.key, photo: -1, offset: target - el.offsetTop - p.top };
      applyScroll(sc, el, target);
    }
  }, [placed, oldest, spec.jumpOffset]);
  const current = placed.findLast(p => p.top <= view.top + view.height * 0.25)?.s.key ?? placed[0]?.s.key ?? "";
  const currentYear = isFlat ? null : (current.slice(0, 4) || null);

  useEffect(() => { onYearChange?.(currentYear); }, [currentYear, onYearChange]);
  useEffect(() => () => onYearChange?.(null), [onYearChange]);

  // 框选：按排版算框到了谁，滚出屏幕、没画出来的也算得到
  const frame = useRef<HTMLDivElement>(null);
  useMarquee({ box, frame, on: !!onFrame && !readonly, picked, onPick: next => onFrame?.(next), hit: (a: Area) => placedRef.current.flatMap(p => {
    const down = p.top + p.yearHead;
    return visible(p.laid.blocks, a.top - down, a.bottom - down).flatMap(b => {
      if (b.kind !== "row") return [];
      let left = b.left;
      return p.s.photos.slice(b.start, b.end).filter(x => { const from = left, to = from + ratio(x) * b.height; left = to + layoutRef.current.m.gap; return from < a.right && to > a.left; }).map(x => x.id);
    });
  }) });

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

  // 日期标题滚出去以后，顶上留一条写着这是哪天；下一个标题快到顶时收起，不盖住它
  const BAND = 34;
  const stuck = (() => {
    if (!spec.stickyDate || isFlat || compact || useSide || view.top <= 0) return null;
    const i = placed.findLastIndex(p => p.top <= view.top), p = placed[i];
    if (!p) return null;
    const at = view.top - p.top - p.yearHead, next = placed[i + 1];
    if (at < 0 || next && next.top - view.top < BAND) return null;
    const days = p.laid.blocks.filter(b => b.kind === "day");
    if (days.some(b => b.top + b.height > at && b.top < at + BAND)) return null;
    const last = days.findLast(b => b.top <= at), row = days.filter(b => b.top === last?.top);
    const on = last?.date ?? p.s.key, month = { text: t.month(on.slice(0, 4), on.slice(5, 7)), photos: [] as Photo[] };
    if (!last || row.length > 1 || at > p.laid.height) return month;
    const d = new Date(`${last.date}T12:00`);
    return { text: `${t.day(d)} ${t.weekday(d)}`, photos: p.s.photos.slice(last.first, last.first + last.count) };
  })();
  // 断网时一屏可能有好几段没取到，只在最上面那段提示一次，重试时一起重试
  const failed = near.filter(p => p.s.failed), firstFailed = failed.find(p => p.top + p.height > view.top && p.top < view.top + view.height) ?? failed[0];

  // Tab 只停一张照片，其余用方向键走；停过的那张滚出去了，就换成屏幕里的第一张
  const [cursor, setCursor] = useState(0);
  const shownIds = near.flatMap(p => visible(p.laid.blocks, view.top - p.top - p.yearHead, view.top - p.top - p.yearHead + view.height).flatMap(b => b.kind === "row" ? p.s.photos.slice(b.start, b.end).map(x => x.id) : []));
  const tabId = shownIds.includes(cursor) ? cursor : shownIds[0] ?? 0;

  const Years = spec.Years;
  return <>
    <div ref={box} className={picked.size ? "wall picking" : "wall"} role="group" aria-label={label} style={{ height: total }} onKeyDown={onKey}
      onFocus={e => { const id = Number((e.target as HTMLElement).closest<HTMLElement>("[data-id]")?.dataset.id); if (id) setCursor(id); }}>
      {stuck && <div className="now-day" aria-hidden="true"><p><b className="num">{stuck.text}</b>{stuck.photos.length > 0 && <DayPlace photos={stuck.photos} />}</p></div>}
      <div ref={frame} className="marquee" aria-hidden="true" />
      {near.map(p => <SectionView key={p.s.key} s={p.s} top={p.top} yearHead={p.yearHead} year={p.year} laid={p.laid} height={p.height}
        from={view.top - p.top - view.height} to={view.top - p.top + view.height * 2}
        visFrom={view.top - p.top} visTo={view.top - p.top + view.height}
        dir={motion.dir} fast={motion.fast} idle={motion.idle}
        m={m} flat={isFlat} useSide={useSide} readonly={readonly} spec={spec} picked={picked} tabId={tabId} onOpen={onOpen} onPick={onPick} onPickMany={onPickMany} onStar={onStar} quiet={p !== firstFailed} retry={() => { for (const x of failed) void source.more(x.s); }} />)}
    </div>
    {source.byMonth && !isFlat && !hideYears && <Years sections={source.sections} current={current} jump={jump} />}
  </>;
}

interface SectionProps extends Omit<Props, "source" | "label" | "flat" | "compact" | "hideYears" | "onYearChange" | "onFrame"> {
  s: Section; top: number; yearHead: number; year: string; laid: Laid; height: number; from: number; to: number; visFrom: number; visTo: number; dir: 1 | -1; fast: boolean; idle: boolean; m: Metrics; flat: boolean; useSide: boolean; readonly?: boolean; spec: LookSpec; tabId: number; quiet: boolean; retry(): void;
}
function SectionView({ s, top, yearHead, year, laid, height, from, to, visFrom, visTo, dir, fast, idle, m, flat, useSide, readonly, spec, picked, tabId, onOpen, onPick, onPickMany, onStar, quiet, retry }: SectionProps) {
  const YearSep = spec.YearSep;
  const DayHeader = spec.DayHeader;
  return <section style={{ position: "absolute", top, left: 0, right: 0, height }}>
    {yearHead > 0 && <YearSep year={year} height={yearHead} />}
    {visible(laid.blocks, from - yearHead, to - yearHead).map(b => {
      if (b.kind === "day") {
        const list = s.photos.slice(b.first, b.first + b.count);
        // 一段还没取完时，最后那天可能不全，先不给“选这一天”
        const whole = s.done || b.first + b.count < s.photos.length, all = list.every(p => picked.has(p.id));
        return <DayHeader key={b.date} block={b} photos={list} sectionKey={s.key} offsetY={yearHead} useSide={useSide}
          pick={onPickMany && !readonly && whole ? { all, toggle: () => onPickMany(list.map(p => p.id), !all) } : undefined} />;
      }
      let left = b.left;
      const y = b.top + yearHead;
      // 电脑端不做分区限流（保持常量避免 memo 重绘）；手机端：0 屏幕内最先请求，1 前进方向预取一屏，2 身后一屏
      const rank: 0 | 1 | 2 = !IS_PHONE ? 0
        : (y + b.height > visFrom && y < visTo) ? 0
        : (dir > 0 ? y >= visTo : y + b.height <= visFrom) ? 1 : 2;
      return s.photos.slice(b.start, b.end).map(p => {
        const w = ratio(p) * b.height, x = left;
        left += w + m.gap;
        return <Tile key={p.id} p={p} x={x} y={y} w={w} h={b.height} rank={rank} fast={fast} idle={idle} flat={flat} readonly={readonly} TileMeta={spec.TileMeta} picked={picked.has(p.id)} picking={picked.size > 0} tab={p.id === tabId} onOpen={onOpen} onPick={onPick} onStar={onStar} />;
      });
    })}
    {!s.done && (s.failed
      ? <div className="gap failed" style={{ top: yearHead + laid.height, height: Math.max(0, height - yearHead - laid.height) }}>{!quiet && <p>{t.loadFailed}<Button variant="secondary" onClick={retry}>{t.retry}</Button></p>}</div>
      : <div className="gap" aria-hidden="true" style={{ top: yearHead + laid.height + (laid.height || useSide ? 0 : m.head), height: Math.max(0, height - yearHead - laid.height - (useSide ? 0 : m.head)), ["--row" as string]: `${m.row + m.gap}px` }}>{s.key && !laid.height && !useSide && <span>{t.month(s.key.slice(0, 4), s.key.slice(5))}</span>}</div>)}
  </section>;
}

interface TileProps { p: Photo; x: number; y: number; w: number; h: number; rank: 0 | 1 | 2; fast: boolean; idle: boolean; flat: boolean; readonly?: boolean; TileMeta: LookSpec["TileMeta"]; picked: boolean; picking: boolean; tab: boolean; onOpen(id: number): void; onPick(id: number, range: boolean): void; onStar(p: Photo): void }
const Tile = memo(function Tile({ p, x, y, w, h, rank, fast, idle, flat, readonly, TileMeta, picked, picking, tab, onOpen, onPick, onStar }: TileProps) {
  const can = useCan();
  const click = (e: MouseEvent) => !readonly && (picking || e.metaKey || e.ctrlKey || e.shiftKey) ? onPick(p.id, e.shiftKey) : onOpen(p.id);
  const dur = p.video ? duration(p.video.duration) : "";
  const name = [t.day(day(p.taken.at)), p.place_name, p.description, !p.video && p.edited && t.editedBadge, p.video && (dur ? `${t.video} ${dur}` : t.video), p.burst > 0 && t.burst(p.burst)].filter(Boolean).join(lang === "en" ? ", " : "，");
  const src = USE_SMALL
    ? (p.small_url ?? p.thumb_url)
    : (h > 260 && p.preview_url ? p.preview_url : p.thumb_url);
  // 电脑端直接按原本方式加载，不做停留、测速或卸载
  const [activeSrc, setActiveSrc] = useState<string | null>(() => {
    if (!src) return null;
    if (!IS_PHONE) return src;
    return loadedUrls.has(src) || (!fast && rank === 0) ? src : null;
  });
  const prevImg = useRef<HTMLImageElement | null>(null);
  const bindImg = useCallback((node: HTMLImageElement | null) => {
    const prev = prevImg.current;
    if (IS_PHONE && prev && prev !== node && !prev.complete) prev.src = "";
    prevImg.current = node;
  }, []);

  useEffect(() => {
    if (!IS_PHONE) { setActiveSrc(src); return; }
    if (!src) { setActiveSrc(null); return; }
    if (loadedUrls.has(src)) { setActiveSrc(src); return; }
    if (fast) {
      // 手机上已经在屏幕里开始下载的，不因为一时滚快了就取消
      if (rank !== 0) setActiveSrc(null);
      return;
    }
    if (rank === 0) { setActiveSrc(src); return; }
    if (rank === 2 && !idle) { setActiveSrc(null); return; }
    const timer = window.setTimeout(() => setActiveSrc(src), rank === 1 ? DWELL_MS : BEHIND_DWELL_MS);
    return () => clearTimeout(timer);
  }, [src, rank, fast, idle]);

  return <div data-id={p.id} className={`tile${p.starred ? " starred" : ""}${picked ? " picked" : ""}`}
    style={{ transform: `translate(${x.toFixed(2)}px,${y.toFixed(2)}px)`, width: w, height: h, ...(p.color && !picked && { backgroundColor: p.color }) }}>
    <button className="open" tabIndex={tab ? 0 : -1} aria-keyshortcuts={readonly ? undefined : "X S"} aria-label={name} onClick={click}>{activeSrc ? <img ref={bindImg} src={activeSrc} alt="" decoding="async" fetchPriority={IS_PHONE ? (rank === 0 ? "high" : "low") : undefined} draggable={false} onLoad={IS_PHONE ? () => rememberLoaded(activeSrc) : undefined} /> : null}</button>
    {!readonly && <button className="pick" tabIndex={-1} aria-label={t.select} aria-pressed={picked} onClick={e => onPick(p.id, e.shiftKey)}><Check size={14} strokeWidth={3} /></button>}
    {can("star") && <button className="fav" tabIndex={-1} aria-label={p.starred ? t.unstar : t.star} aria-pressed={p.starred} onClick={() => onStar(p)}><Star size={22} /></button>}
    <TileMeta photo={p} flat={flat} />
    {((!p.video && p.edited) || p.video || p.burst > 0) && <span className="tile-badges" aria-hidden="true">
      {!p.video && p.edited && <span className="edited-mark" data-edited="true"><SlidersHorizontal size={12} /></span>}
      {p.video && (dur ? <span className="many dur"><Play size={11} fill="currentColor" />{dur}</span> : <span className="many vmark"><Play size={11} fill="currentColor" /></span>)}
      {p.burst > 0 && <span className="many"><Layers size={14} />{p.burst}</span>}
    </span>}
  </div>;
});
