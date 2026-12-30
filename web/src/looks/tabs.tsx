import { CalendarDays, Folder as FolderIcon, Images } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { t } from "../i18n";
import { go } from "../lib/hooks";
import type { Metrics } from "../lib/layout";
import { yearHue } from "../lib/theme";
import type { Album, Trip } from "../types";
import { DayPlace } from "../components/DayPlace";
import { OrderSwitch } from "../components/OrderSwitch";
import { TRIP_ORDERS } from "../lib/source";
import { pickDayPlace, type AlbumCoverProps, type DayHeaderProps, type FolderCoverProps, type LookSpec, type TileMetaProps, type TripsListProps, type ViewerDateProps, type YearsProps } from "./index";

const FIRST_TRIPS = 6;
const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);
const tripDay = (text: string) => new Date(`${text}T00:00:00`);
const span = (trip: Pick<Trip, "from" | "to">) => t.span(tripDay(trip.from), tripDay(trip.to));

function TabsYearSep() {
  return null;
}

function TabsDayHeader({ block: b, photos, offsetY }: DayHeaderProps) {
  const d = day(b.date), yr = b.date.slice(0, 4), dhue = yearHue(yr);
  const hasVideo = photos.some(p => !!p.video);
  const showCount = b.width >= 220;
  const showPlace = b.width >= 300 && pickDayPlace(photos).length > 0;
  return (
    <h2 className="day" data-hue={dhue ?? undefined} style={{ top: b.top + offsetY, left: b.left, width: b.width, height: b.height }}>
      <span className="sr">{t.day(d)}</span>
      <span className="day-main num">{t.monthDay(d)} {t.weekday(d)}</span>
      <span className="day-year digits">{yr}</span>
      {(showPlace || showCount) && (
        <span className="day-meta">
          {showPlace && <DayPlace photos={photos} />}
          {showPlace && showCount && <span className="sep" aria-hidden="true">·</span>}
          {showCount && <span className="day-cnt num">{hasVideo ? t.items(b.count) : t.count(b.count)}</span>}
        </span>
      )}
    </h2>
  );
}

function TabsTileMeta({ photo: p, flat }: TileMetaProps) {
  const yr = p.taken.at.slice(0, 4), hue = flat ? yearHue(yr) : null;
  if (!flat && !p.has_raw) return null;
  return (
    <span className="tile-meta">
      {flat && hue != null && <span className="tile-year digits" data-hue={hue}>{yr}</span>}
      {p.has_raw && <span className="raw">RAW</span>}
    </span>
  );
}

interface YearEntry { year: string; hue: number; firstKey: string; total: number; weight: number; months: { key: string; num: number; raw: string }[] }

/** 按权重分配高度，最矮不低于平均高度的 0.75 倍，保证铺满可用高度（年份很少时设上限避免过大）。 */
function distributeHeights(weights: number[], totalSpace: number, minH: number, maxH: number): number[] {
  const n = weights.length;
  if (!n) return [];
  const heights = new Array<number>(n).fill(minH);
  const fixed = new Array<boolean>(n).fill(false);
  let remaining = Math.max(0, totalSpace);
  for (let pass = 0; pass < n + 1; pass++) {
    let wSum = 0;
    for (let i = 0; i < n; i++) if (!fixed[i]) wSum += weights[i]!;
    if (wSum <= 0) break;
    let changed = false;
    for (let i = 0; i < n; i++) {
      if (fixed[i]) continue;
      const h = (weights[i]! / wSum) * remaining;
      if (h < minH) { heights[i] = minH; fixed[i] = true; remaining -= minH; changed = true; }
      else if (h > maxH) { heights[i] = maxH; fixed[i] = true; remaining -= maxH; changed = true; }
    }
    if (!changed) {
      for (let i = 0; i < n; i++) if (!fixed[i]) heights[i] = (weights[i]! / wSum) * remaining;
      break;
    }
  }
  return heights;
}

const mobileQuery = matchMedia("(max-width: 760px)");

/**
 * 右侧年份标签：从照片区右缘向右伸到底板上，悬停或聚焦 0.15 秒在左侧弹出月份网格。
 * 默认主题也用它，只换样式：给了 glide 就多画一个标出当前年份的滑块，换年份时一年一年滑过去，glide 是每一行最多多高。
 */
export function TabsYears({ sections, current, jump, glide }: YearsProps & { glide?: number }) {
  const nav = useRef<HTMLElement>(null), popRef = useRef<HTMLDivElement>(null);
  const [navH, setNavH] = useState(650);
  const [mobile, setMobile] = useState(mobileQuery.matches);
  const [popover, setPopover] = useState<{ year: string; centerY: number } | null>(null);
  const [dragging, setDragging] = useState<{ year: string; y: number } | null>(null);
  const openTimer = useRef(0), closeTimer = useRef(0);
  const dragRef = useRef<{ id: number; startY: number; captured: boolean; lastYear: string } | null>(null);
  const suppressFocusOpen = useRef(false);

  const years = useMemo<YearEntry[]>(() => {
    const map = new Map<string, YearEntry>();
    for (const s of sections) {
      const y = s.key.slice(0, 4);
      let entry = map.get(y);
      if (!entry) {
        entry = { year: y, hue: yearHue(y) ?? 0, firstKey: s.key, total: 0, weight: 1, months: [] };
        map.set(y, entry);
      }
      entry.total += s.count;
      for (const key of s.months ?? [s.key]) entry.months.push({ key, num: Number(key.slice(5, 7)), raw: key.slice(5, 7) });
    }
    for (const e of map.values()) {
      e.weight = Math.sqrt(Math.max(1, e.total));
      e.months.sort((a, b) => a.num - b.num);
    }
    return [...map.values()];
  }, [sections]);

  useEffect(() => {
    const on = () => setMobile(mobileQuery.matches);
    mobileQuery.addEventListener("change", on);
    return () => mobileQuery.removeEventListener("change", on);
  }, []);

  useLayoutEffect(() => {
    const el = nav.current;
    if (!el) return;
    const measure = () => setNavH(el.clientHeight);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [years.length]);

  const closePopover = (restoreFocus: boolean) => {
    const yr = popover?.year;
    setPopover(null);
    if (restoreFocus && yr) {
      // 归还焦点到年份标签时抑制一次 onFocus 自动重开浮层
      suppressFocusOpen.current = true;
      nav.current?.querySelector<HTMLButtonElement>(`.year-tab[data-year="${yr}"]`)?.focus({ preventScroll: true });
      requestAnimationFrame(() => { suppressFocusOpen.current = false; });
    }
  };

  useEffect(() => () => { clearTimeout(openTimer.current); clearTimeout(closeTimer.current); }, []);
  useEffect(() => {
    if (!popover) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closePopover(true);
      }
    };
    // 用捕获阶段拦截 Esc，避免穿透到照片墙清空已选照片
    addEventListener("keydown", onKey, { capture: true });
    return () => removeEventListener("keydown", onKey, { capture: true });
  }, [popover]);

  const now = dragging?.year ?? current.slice(0, 4);
  const nowIdx = years.findIndex(y => y.year === now);
  // 滑块现在停在哪一年：换年份时一年一年走到新的那年，隔得越远每步越快，总共约半秒
  const [lit, setLit] = useState(-1);
  const walk = useRef({ to: -1, step: 160 });
  useEffect(() => {
    if (!glide || lit === nowIdx) return;
    if (lit < 0 || nowIdx < 0 || dragging || matchMedia("(prefers-reduced-motion: reduce)").matches) { setLit(nowIdx); return; }
    const fresh = walk.current.to !== nowIdx;
    if (fresh) walk.current = { to: nowIdx, step: Math.max(26, Math.min(160, 480 / Math.abs(nowIdx - lit))) };
    const timer = setTimeout(() => setLit(lit + Math.sign(nowIdx - lit)), fresh ? 0 : walk.current.step);
    return () => clearTimeout(timer);
  }, [glide, lit, nowIdx, dragging]);

  // 手机上年份块平时不出现，免得挡照片；滚动时淡入，停下 1.4 秒后淡出
  const [awake, setAwake] = useState(false);
  useEffect(() => {
    const sc = glide && mobile ? nav.current?.closest("[data-scroll]") : null;
    if (!sc) return;
    let timer = 0;
    const on = () => { setAwake(true); clearTimeout(timer); timer = window.setTimeout(() => setAwake(false), 1400); };
    sc.addEventListener("scroll", on, { passive: true });
    return () => { clearTimeout(timer); sc.removeEventListener("scroll", on); };
  }, [glide, mobile, years.length]);

  if (years.length < 2) return null;

  const GAP = mobile ? 1 : 0;
  const totalGaps = Math.max(0, years.length - 1) * GAP;
  const avail = Math.max(years.length * 14, navH - totalGaps);
  const avg = avail / years.length;
  const minH = mobile ? Math.max(12, avg * 0.7) : Math.max(18, avg * 0.75);
  const maxH = mobile ? 56 : Math.max(avg * 1.35, 96);
  const proportional = glide ? years.map(() => mobile ? avg : Math.min(glide, avg)) : distributeHeights(years.map(y => y.weight), avail, minH, maxH);
  // 桌面整条统一方向：最矮放不下竖写(<34)时先改成等高；等高仍放不下就整条横写
  const VERT_MIN = 34;
  const equalDesktop = !glide && !mobile && Math.min(...proportional) < VERT_MIN;
  const heights = equalDesktop ? years.map(() => Math.min(maxH, avg)) : proportional;
  const railMode = mobile || glide ? "" : (equalDesktop && avg < VERT_MIN) ? " horiz" : avg < 54 ? " compact" : "";

  const scheduleOpen = (year: string, el: HTMLElement, fromFocus = false) => {
    if (mobile || dragging || (fromFocus && suppressFocusOpen.current)) return;
    clearTimeout(closeTimer.current);
    clearTimeout(openTimer.current);
    const r = el.getBoundingClientRect();
    const centerY = r.top + r.height / 2;
    const delay = popover ? 60 : 150;
    openTimer.current = window.setTimeout(() => setPopover({ year, centerY }), delay);
  };
  const scheduleClose = () => {
    clearTimeout(openTimer.current);
    clearTimeout(closeTimer.current);
    closeTimer.current = window.setTimeout(() => setPopover(null), 130);
  };
  const keepOpen = () => { clearTimeout(closeTimer.current); };

  // 年份少或限了高度时排不满整列，按标签实际位置算，不按整列高度折算
  const totalUsed = heights.reduce((a, b) => a + b, 0) + totalGaps;
  const pickByY = (clientY: number) => {
    const el = nav.current;
    if (!el) return null;
    const r = el.getBoundingClientRect();
    const rel = Math.max(0, Math.min(r.height - 1, clientY - r.top));
    let acc = 0;
    for (let i = 0; i < years.length; i++) {
      const h = heights[i]! + GAP;
      if (rel < acc + h || i === years.length - 1) return { entry: years[i]!, rel };
      acc += h;
    }
    return null;
  };

  const onPointerDown = (e: PointerEvent<HTMLElement>) => {
    if ((e.target as HTMLElement).closest(".year-pop")) return;
    if (e.button !== 0 && e.pointerType === "mouse") return;
    dragRef.current = { id: e.pointerId, startY: e.clientY, captured: false, lastYear: "" };
  };
  const onPointerMove = (e: PointerEvent<HTMLElement>) => {
    const d = dragRef.current;
    if (!d || d.id !== e.pointerId) return;
    if (!d.captured) {
      if (Math.abs(e.clientY - d.startY) < 4) return;
      d.captured = true;
      clearTimeout(openTimer.current);
      clearTimeout(closeTimer.current);
      setPopover(null);
      e.currentTarget.setPointerCapture(e.pointerId);
    }
    const hit = pickByY(e.clientY);
    if (hit) {
      setDragging({ year: hit.entry.year, y: hit.rel });
      if (hit.entry.year !== d.lastYear) {
        d.lastYear = hit.entry.year;
        jump(hit.entry.firstKey);
      }
    }
  };
  const onPointerUp = (e: PointerEvent<HTMLElement>) => {
    const d = dragRef.current;
    if (!d || d.id !== e.pointerId) return;
    dragRef.current = null;
    if (d.captured) {
      setDragging(null);
    } else if (!mobile && e.target === nav.current) {
      const hit = pickByY(e.clientY);
      if (hit && hit.rel < totalUsed) jump(hit.entry.firstKey);
    }
  };

  const dragEntry = dragging ? years.find(y => y.year === dragging.year) : null;
  const popEntry = !mobile && !dragging && popover ? years.find(y => y.year === popover.year) ?? null : null;
  const popRows = popEntry ? Math.ceil(popEntry.months.length / 6) : 1;
  const popEstH = 44 + popRows * 30;
  const popTop = popover ? Math.max(12, Math.min(innerHeight - popEstH - 12, Math.round(popover.centerY - popEstH / 2))) : 0;

  return <>
    <nav ref={nav} className={["years", dragging && "dragging", awake && "awake"].filter(Boolean).join(" ")} aria-label={t.years}
      onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>
      {glide && !mobile && lit >= 0 && lit < years.length && (
        <span className="year-mark" aria-hidden="true" style={{
          height: `${heights[lit]!.toFixed(1)}px`, transitionDuration: `${Math.round(walk.current.step * 1.2)}ms`,
          transform: `translateY(${heights.slice(0, lit).reduce((a, b) => a + b, 0).toFixed(1)}px)`,
        }} />
      )}
      {years.map((y, idx) => {
        const active = y.year === now;
        const h = heights[idx]!;
        return (
          <button key={y.year} type="button" className={`year-tab digits${railMode}`} data-year={y.year} data-hue={y.hue}
            aria-current={active ? "true" : undefined}
            data-lit={glide && idx === lit ? "true" : undefined}
            style={{ height: `${h.toFixed(1)}px`, zIndex: active ? years.length + 2 : years.length - idx }}
            onMouseEnter={e => scheduleOpen(y.year, e.currentTarget)}
            onMouseLeave={scheduleClose}
            onFocus={e => scheduleOpen(y.year, e.currentTarget, true)}
            onBlur={scheduleClose}
            onClick={() => { clearTimeout(openTimer.current); setPopover(null); jump(y.firstKey); }}>
            <span>{y.year}</span>
          </button>
        );
      })}
      {mobile && dragging && dragEntry && (
        <span className="year-drag-bubble digits" data-hue={dragEntry.hue} style={{ top: `${Math.max(18, Math.min(navH - 18, dragging.y))}px` }}>
          {dragEntry.year}
        </span>
      )}
    </nav>
    {popEntry && (
      <div ref={popRef} className="year-pop" data-hue={popEntry.hue} style={{ top: `${popTop}px` }}
        onMouseEnter={keepOpen} onMouseLeave={scheduleClose} onFocus={keepOpen}
        onBlur={e => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) scheduleClose(); }}>
        <div className="year-pop-head num">
          <span className="year-pop-dot" aria-hidden="true" />
          <b>{t.yearCount(popEntry.year, popEntry.total)}</b>
          {glide && <span className="soft">{t.jumpMonth}</span>}
        </div>
        <div className="year-pop-grid">
          {popEntry.months.map(mo => (
            <button key={mo.key} type="button" className="year-pop-m digits"
              data-active={mo.key === current ? "true" : undefined}
              aria-label={t.month(popEntry.year, mo.raw)}
              onClick={() => { closePopover(true); jump(mo.key); }}>
              {glide ? t.monthShort(new Date(2000, mo.num - 1, 1)) : mo.num}
            </button>
          ))}
        </div>
      </div>
    )}
  </>;
}

function TabsViewerDate({ photo: p, editing, readonly, onBeginEdit, onUndoFix, editForm }: ViewerDateProps) {
  const d = new Date(p.taken.at), noTime = p.taken.source === "folder";
  const yr = d.getFullYear(), hue = yearHue(yr);
  return (
    <header>
      <CalendarDays size={18} />
      <div>
        <h2 className="detail-date" data-hue={hue ?? undefined}>
          <span className="sr">{t.day(d)}</span>
          <span className="year-pill digits" aria-hidden="true">{yr}</span>
          <span className="num" aria-hidden="true">{t.monthDay(d)}</span>
          <span className="detail-wk" aria-hidden="true">{t.weekday(d)}</span>
        </h2>
        {!editing && (
          <div className="detail-time">
            {!noTime && <span className="num">{p.taken.at.slice(11, 16)}</span>}
            {p.taken.inferred && <Badge variant="outline" className="border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedTime}</Badge>}
            {!readonly && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onBeginEdit}>{t.fixTime}</Button>}
            {!readonly && p.taken.source === "manual" && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onUndoFix}>{t.undoFix}</Button>}
          </div>
        )}
        {editing && editForm}
        {p.taken.source === "clock" && !editing && <p className="soft small mt-1">{t.clockByRule}</p>}
      </div>
    </header>
  );
}

function TabsCover({ id, url, year }: { id: number | null; url?: string | null; year?: string | null }) {
  const hue = yearHue(year);
  const src = url ?? (id ? `/api/v1/photos/${id}/small` : null);
  return (
    <span className="cover-wrap">
      {year && hue != null && <span className="cover-tab digits" data-hue={hue}>{year}</span>}
      <span className="cover">
        {src ? <img src={src} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <Images size={30} strokeWidth={1.4} />}
      </span>
    </span>
  );
}

/** 只有接口明确给出同年日期范围（例如由旅行存成的自动相册）时才展示年份标签，不编造年份。 */
function albumYear(a?: Album): string | null {
  if (!a) return null;
  const from = typeof a.filters?.date_from === "string" ? a.filters.date_from.slice(0, 4) : "";
  const to = typeof a.filters?.date_to === "string" ? a.filters.date_to.slice(0, 4) : "";
  return to && from === to ? to : null;
}

function TabsAlbumCover({ id, url, album }: AlbumCoverProps) {
  return <TabsCover id={id} url={url} year={albumYear(album)} />;
}

function TabsFolderCover({ url, name }: FolderCoverProps) {
  const year = name && /^(19|20)\d\d$/.test(name) ? name : null;
  const hue = yearHue(year);
  return (
    <span className="cover-wrap">
      {year && hue != null && <span className="cover-tab digits" data-hue={hue}>{year}</span>}
      <span className="cover">
        {url ? <img src={url} alt="" loading="lazy" decoding="async" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <FolderIcon size={30} strokeWidth={1.4} />}
      </span>
    </span>
  );
}

function TabsTripsList({ trips, order, onOrder, all, onToggleAll }: TripsListProps) {
  return <>
    <header className="title">
      <h1>{t.trips}</h1>
      <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
        {trips.length > 1 && <OrderSwitch value={order} options={TRIP_ORDERS} onChange={onOrder} />}
        {trips.length > FIRST_TRIPS && (
          <Button variant="secondary" aria-expanded={all} onClick={onToggleAll}>
            {all ? t.tripsLess : t.tripsAll(trips.length)}
          </Button>
        )}
      </div>
    </header>
    <ul className="albums trips">
      {trips.slice(0, all ? undefined : FIRST_TRIPS).map(x => (
        <li key={x.from}>
          <button onClick={() => go(`/trip?from=${x.from}&to=${x.to}`)}>
            <TabsCover id={x.cover_photo_id} url={x.cover_url} year={x.to.slice(0, 4)} />
            <b>{x.title}</b>
            <span className="soft num">{span(x)}</span>
            <span className="soft num">{t.count(x.photos)}</span>
          </button>
        </li>
      ))}
    </ul>
  </>;
}

export const tabsLook: LookSpec = {
  hasBoard: true,
  syncYearHue: true,
  hasPalettes: true,
  mapByMonth: true,
  metrics(width: number, flat: boolean): { m: Metrics; useSide: boolean } {
    return {
      useSide: false,
      m: {
        width,
        row: width < 560 ? 116 : width < 1300 ? 176 : 196,
        gap: width < 560 ? 3 : 5,
        head: flat ? 0 : width < 560 ? 32 : 36,
        space: flat ? 0 : width < 560 ? 18 : width < 1000 ? 34 : 43,
      },
    };
  },
  sectionSpacing(prevYear: string, year: string, idx: number, flat: boolean, m: Metrics) {
    if (flat || idx === 0) return { gapBefore: 0, yearHead: 0 };
    // 跨年时多留 20 像素，保证新一年首个日期标题前有更清晰的呼吸感
    const extra = year && prevYear && year !== prevYear ? 20 : 0;
    return { gapBefore: m.space + extra, yearHead: 0 };
  },
  jumpOffset: 18,
  YearSep: TabsYearSep,
  DayHeader: TabsDayHeader,
  Years: TabsYears,
  TileMeta: TabsTileMeta,
  ViewerDate: TabsViewerDate,
  TripsList: TabsTripsList,
  AlbumCover: TabsAlbumCover,
  FolderCover: TabsFolderCover,
};
