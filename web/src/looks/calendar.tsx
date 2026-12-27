import { Folder as FolderIcon, Images } from "lucide-react";
import { useMemo, useRef } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { lang, t } from "../i18n";
import { calendarDay } from "../lib/calendar";
import { go } from "../lib/hooks";
import type { Metrics } from "../lib/layout";
import type { Trip } from "../types";
import { OrderSwitch } from "../components/OrderSwitch";
import { TRIP_ORDERS } from "../lib/source";
import { pickDayPlace, type AlbumCoverProps, type DayHeaderProps, type FolderCoverProps, type LookSpec, type TileMetaProps, type TripsListProps, type ViewerDateProps, type YearsProps } from "./index";

const FIRST_TRIPS = 6;
const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);
const tripDay = (text: string) => new Date(`${text}T00:00:00`);
const shortSpan = (trip: Pick<Trip, "from" | "to">) => t.tripSpan(tripDay(trip.from), tripDay(trip.to));

function CalendarYearSep({ year, height }: { year: string; height: number }) {
  return <div className="year-sep digits" style={{ height }}>{lang === "zh" ? `${year}年` : year}</div>;
}

function CalendarDayPlace({ photos }: { photos: DayHeaderProps["photos"] }) {
  const info = pickDayPlace(photos);
  if (!info) return null;
  return (
    <span className={info.sure ? "pl" : "pl guess"} title={info.sure ? undefined : t.guessedPlace}>
      {info.sure ? info.text : <span className="guess-text">{info.text}</span>}
      {!info.sure && <span className="sr">{t.guessedPlace}</span>}
    </span>
  );
}

function CalendarDayHeader({ block: b, photos, sectionKey, offsetY, useSide }: DayHeaderProps) {
  const d = day(b.date), info = calendarDay(b.date), hasTimeline = !!sectionKey;
  const countText = photos.some(p => !!p.video) ? t.items(b.count) : t.count(b.count);
  if (useSide) {
    return (
      <div className={`day day-side tone-${info.tone}`} style={{ top: b.top + offsetY, left: b.left, width: b.width, height: b.height }}>
        <div className="day-stick">
          <span className="sr">{t.day(d)}</span>
          <div className="day-num digits" aria-hidden="true">{info.day}</div>
          <div className="day-sub">
            <span>{hasTimeline ? t.monthShort(d) : t.yearMonth(d)}</span>
            <span>{t.weekday(d)}</span>
          </div>
          {lang === "zh" && (info.festival
            ? <div className="day-fest">{info.festival}</div>
            : info.lunar && <div className="day-lunar">{info.lunar}</div>)}
          <CalendarDayPlace photos={photos} />
          <div className="day-count num">{countText}</div>
        </div>
      </div>
    );
  }
  return (
    <div className={`day day-bar tone-${info.tone}`} style={{ top: b.top + offsetY, left: b.left, width: b.width, height: b.height }}>
      <span className="sr">{t.day(d)}</span>
      <div className="day-num digits" aria-hidden="true">{info.day}</div>
      <div className="day-meta">
        <div className="day-line1">
          <span className="day-mw">{hasTimeline ? t.monthShort(d) : t.yearMonth(d)} {t.weekday(d)}</span>
          {lang === "zh" && (info.festival
            ? <><span className="day-dot" aria-hidden="true">·</span><span className="day-fest">{info.festival}</span></>
            : info.lunar && <><span className="day-dot" aria-hidden="true">·</span><span className="day-lunar">{info.lunar}</span></>)}
        </div>
        <div className="day-line2">
          <CalendarDayPlace photos={photos} />
          <span className="day-count num">{countText}</span>
        </div>
      </div>
    </div>
  );
}

function CalendarTileMeta({ photo: p }: TileMetaProps) {
  return p.has_raw ? <span className="raw">RAW</span> : null;
}

/** 右侧年份条：间距按有照片的年份平均分，点一下或拖动都能跳。 */
function CalendarYears({ sections, current, jump }: YearsProps) {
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
  return (
    <nav ref={nav} className="years" aria-label={t.years} onPointerMove={e => { if (e.buttons) drag(e.clientY); }}>
      {years.map(([y, key]) => <button key={y} type="button" aria-current={y === now ? "true" : undefined} onClick={() => jump(key)}>{y}</button>)}
    </nav>
  );
}

function CalendarViewerDate({ photo: p, editing, readonly, onBeginEdit, onUndoFix, editForm }: ViewerDateProps) {
  const d = new Date(p.taken.at), info = calendarDay(p.taken.at), noTime = p.taken.source === "folder";
  return (
    <header className={`details-cal tone-${info.tone}`}>
      <div className="details-cal-top">
        <span className="details-day digits" aria-hidden="true">{info.day}</span>
        <div className="details-cal-meta">
          <h2 className="digits">
            <span className="sr">{t.day(d)}</span>
            <span aria-hidden="true">{t.yearMonth(d)} {t.weekday(d)}</span>
          </h2>
          {lang === "zh" && (info.festival
            ? <p className="details-fest">{info.festival}</p>
            : info.lunar && <p className="details-lunar">{info.lunar}</p>)}
        </div>
      </div>
      <div className="details-time-row">
        {!noTime && <span className="digits">{p.taken.at.slice(11, 16)}</span>}
        {p.taken.inferred && <Badge variant="outline" className="border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedTime}</Badge>}
        {!readonly && !editing && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onBeginEdit}>{t.fixTime}</Button>}
        {!readonly && !editing && p.taken.source === "manual" && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onUndoFix}>{t.undoFix}</Button>}
      </div>
      {editing && editForm}
      {p.taken.source === "clock" && !editing && <p className="soft small mt-1.5">{t.clockByRule}</p>}
    </header>
  );
}

function CalendarCover({ id, url }: AlbumCoverProps) {
  const src = url ?? (id ? `/api/v1/photos/${id}/small` : null);
  return (
    <span className="cover">
      {src ? <img src={src} alt="" loading="lazy" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <Images size={30} strokeWidth={1.4} />}
    </span>
  );
}

function CalendarFolderCover({ url }: FolderCoverProps) {
  return (
    <span className="cover">
      {url ? <img src={url} alt="" loading="lazy" decoding="async" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : <FolderIcon size={30} strokeWidth={1.4} />}
    </span>
  );
}

function CalendarTripsList({ trips, order, onOrder, all, onToggleAll }: TripsListProps) {
  const tripGroups = useMemo(() => {
    const list = trips.slice(0, all ? undefined : FIRST_TRIPS);
    const groups: { year: string; items: Trip[] }[] = [];
    for (const trip of list) {
      const year = trip.from.slice(0, 4);
      const last = groups.at(-1);
      if (last && last.year === year) last.items.push(trip);
      else groups.push({ year, items: [trip] });
    }
    return groups;
  }, [trips, all]);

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
    <div className="trips-groups trips">
      {tripGroups.map(g => (
        <div key={g.year} className="trip-year-group">
          <div className="trip-year digits">{g.year}</div>
          <ul className="albums trip-cards">
            {g.items.map(x => (
              <li key={x.from}>
                <button onClick={() => go(`/trip?from=${x.from}&to=${x.to}`)}>
                  <CalendarCover id={x.cover_photo_id} url={x.cover_url} />
                  <b>{x.title}</b>
                  <span className="meta">
                    <span className="digits">{shortSpan(x)}</span>
                    <span aria-hidden="true">·</span>
                    <span className="num">{t.count(x.photos)}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  </>;
}

export const calendarLook: LookSpec = {
  brandSub: false,
  hasBoard: false,
  syncYearHue: false,
  mapByMonth: false,
  metrics(width: number, flat: boolean, compact: boolean): { m: Metrics; useSide: boolean } {
    const useSide = !flat && !compact && width >= 680;
    if (flat) return { useSide: false, m: { width, row: width < 560 ? 116 : width < 960 ? 190 : 222, gap: width < 560 ? 3 : 8, head: 0, space: 0 } };
    if (useSide) return { useSide: true, m: { width, row: width < 860 ? 190 : 222, gap: 8, head: 0, space: 44, side: 112, sideGap: 16, minDayHeight: 186 } };
    return { useSide: false, m: { width, row: width < 560 ? 116 : 156, gap: width < 560 ? 3 : 5, head: 56, space: 18 } };
  },
  sectionSpacing(prevYear: string, year: string, idx: number, flat: boolean, m: Metrics, useSide: boolean) {
    if (flat || idx === 0) return { gapBefore: 0, yearHead: 0 };
    const yearHead = year && prevYear && year !== prevYear ? (useSide ? 36 : 32) : 0;
    return { gapBefore: m.space, yearHead };
  },
  jumpOffset: 0,
  YearSep: CalendarYearSep,
  DayHeader: CalendarDayHeader,
  Years: CalendarYears,
  TileMeta: CalendarTileMeta,
  ViewerDate: CalendarViewerDate,
  TripsList: CalendarTripsList,
  AlbumCover: CalendarCover,
  FolderCover: CalendarFolderCover,
};
