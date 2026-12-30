import { Folder as FolderIcon, Images } from "lucide-react";
import type { ReactNode } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { t } from "../i18n";
import { go } from "../lib/hooks";
import type { Metrics } from "../lib/layout";
import type { Trip } from "../types";
import { DayPlace } from "../components/DayPlace";
import { OrderSwitch } from "../components/OrderSwitch";
import { TRIP_ORDERS } from "../lib/source";
import { pickDayPlace, type AlbumCoverProps, type DayHeaderProps, type FolderCoverProps, type LookSpec, type TileMetaProps, type TripsListProps, type ViewerDateProps, type YearsProps } from "./index";
import { TabsYears } from "./tabs";

const FIRST_TRIPS = 6;
const day = (s: string) => new Date(`${s.slice(0, 10)}T12:00`);
const tripDay = (text: string) => new Date(`${text}T00:00:00`);
const span = (trip: Pick<Trip, "from" | "to">) => t.span(tripDay(trip.from), tripDay(trip.to));

/** 日期里的数字用大号数字字体，“月”“日”或英文月份保持小字，中英文共用。 */
function BigDate({ date }: { date: Date }) {
  return <>{t.monthDay(date).match(/\d+|\D+/g)?.map((x, i) => /\d/.test(x) ? <b key={i} className="digits">{x}</b> : <i key={i}>{x}</i>)}</>;
}

function WingYearSep({ year, height }: { year: string; height: number }) {
  return <div className="year-sep digits" style={{ height }}>{year}</div>;
}

function WingDayHeader({ block: b, photos, offsetY }: DayHeaderProps) {
  const d = day(b.date);
  const hasVideo = photos.some(p => !!p.video);
  const showCount = b.width >= 220;
  const showPlace = b.width >= 280 && pickDayPlace(photos).length > 0;
  return (
    <h2 className="day" style={{ top: b.top + offsetY, left: b.left, width: b.width, height: b.height }}>
      <span className="sr">{t.day(d)}</span>
      <span className="day-main" aria-hidden="true"><BigDate date={d} /></span>
      <span className="day-meta">
        <span className="day-wk">{t.weekday(d)}</span>
        {showPlace && <DayPlace photos={photos} />}
        {showCount && <span className="day-cnt num">{hasVideo ? t.items(b.count) : t.count(b.count)}</span>}
      </span>
    </h2>
  );
}

function WingTileMeta({ photo: p, flat }: TileMetaProps) {
  if (!flat && !p.has_raw) return null;
  return (
    <span className="tile-meta">
      {flat && <span className="tile-year digits">{p.taken.at.slice(0, 4)}</span>}
      {p.has_raw && <span className="raw">RAW</span>}
    </span>
  );
}

/** 普通的年份列表，每行最高 34；黄色滑块标出当前年份，换年份时一年一年滑过去。 */
function WingYears(props: YearsProps) {
  return <TabsYears {...props} glide={34} />;
}

function WingViewerDate({ photo: p, editing, readonly, onBeginEdit, onUndoFix, editForm }: ViewerDateProps) {
  const d = new Date(p.taken.at), noTime = p.taken.source === "folder";
  return (
    <header>
      <h2 className="detail-date">
        <span className="sr">{t.day(d)}</span>
        <span className="detail-day" aria-hidden="true"><BigDate date={d} /></span>
        <span className="detail-year digits" aria-hidden="true">{d.getFullYear()}</span>
      </h2>
      {!editing && (
        <div className="detail-time">
          <span>{t.weekday(d)}</span>
          {!noTime && <span className="digits">{p.taken.at.slice(11, 16)}</span>}
          {p.taken.inferred && <Badge variant="outline" className="border-dashed border-guess text-guess bg-transparent font-normal">{t.guessedTime}</Badge>}
          {!readonly && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onBeginEdit}>{t.fixTime}</Button>}
          {!readonly && p.taken.source === "manual" && <Button variant="link" className="h-auto p-0 text-[13px] font-normal" onClick={onUndoFix}>{t.undoFix}</Button>}
        </div>
      )}
      {editing && editForm}
      {p.taken.source === "clock" && !editing && <p className="soft small mt-1">{t.clockByRule}</p>}
    </header>
  );
}

/** 封面后面露出两条底边，表示里面有一叠照片。 */
function StackCover({ src, children }: { src: string | null; children: ReactNode }) {
  return (
    <span className="cover-wrap">
      <span className="sheet far" aria-hidden="true" />
      <span className="sheet near" aria-hidden="true" />
      <span className="cover">
        {src ? <img src={src} alt="" loading="lazy" decoding="async" onError={e => { e.currentTarget.style.visibility = "hidden"; }} /> : children}
      </span>
    </span>
  );
}

function WingAlbumCover({ id, url }: Pick<AlbumCoverProps, "id" | "url">) {
  return <StackCover src={url ?? (id ? `/api/v1/photos/${id}/small` : null)}><Images size={30} strokeWidth={1.4} /></StackCover>;
}

function WingFolderCover({ url }: FolderCoverProps) {
  return <StackCover src={url}><FolderIcon size={30} strokeWidth={1.4} /></StackCover>;
}

function WingTripsList({ trips, order, onOrder, all, onToggleAll }: TripsListProps) {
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
            <WingAlbumCover id={x.cover_photo_id} url={x.cover_url} />
            <b>{x.title}</b>
            <span className="soft num">{span(x)}</span>
            <span className="soft num">{t.count(x.photos)}</span>
          </button>
        </li>
      ))}
    </ul>
  </>;
}

export const wingLook: LookSpec = {
  hasBoard: true,
  syncYearHue: false,
  hasPalettes: false,
  mapByMonth: true,
  metrics(width: number, flat: boolean): { m: Metrics; useSide: boolean } {
    return {
      useSide: false,
      m: {
        width,
        row: width < 560 ? 116 : width < 1300 ? 188 : 212,
        gap: width < 560 ? 2 : 4,
        head: flat ? 0 : width < 560 ? 36 : 44,
        space: flat ? 0 : width < 560 ? 16 : 30,
      },
    };
  },
  sectionSpacing(prevYear: string, year: string, idx: number, flat: boolean, m: Metrics) {
    if (flat) return { gapBefore: 0, yearHead: 0 };
    // 第一段也写年份，滚到哪一年都先看到大字
    const yearHead = year && year !== prevYear ? (m.width < 560 ? 48 : 72) : 0;
    return { gapBefore: idx === 0 ? 0 : m.space, yearHead };
  },
  jumpOffset: 14,
  YearSep: WingYearSep,
  DayHeader: WingDayHeader,
  Years: WingYears,
  TileMeta: WingTileMeta,
  ViewerDate: WingViewerDate,
  TripsList: WingTripsList,
  AlbumCover: WingAlbumCover,
  FolderCover: WingFolderCover,
};
