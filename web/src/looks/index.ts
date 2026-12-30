import { createContext, useContext, type ComponentType, type ReactNode } from "react";
import type { DayBlock, Metrics } from "../lib/layout";
import type { Section } from "../lib/source";
import type { TripOrder } from "../lib/source";
import { DEFAULT_LOOK, type Look } from "../lib/theme";
import type { Album, Photo, PhotoDetail, Trip } from "../types";
import { calendarLook } from "./calendar";
import { tabsLook } from "./tabs";
import { wingLook } from "./wing";

export interface DayHeaderProps {
  block: DayBlock;
  photos: Photo[];
  sectionKey: string;
  offsetY: number;
  useSide: boolean;
  /** 选中这一天的全部照片；还没取全或不能选时不给。 */
  pick?: { all: boolean; toggle(): void };
}

export interface YearsProps {
  sections: Section[];
  current: string;
  jump(key: string): void;
}

export interface TileMetaProps {
  photo: Photo;
  flat: boolean;
}

export interface ViewerDateProps {
  photo: PhotoDetail;
  editing: boolean;
  readonly?: boolean;
  onBeginEdit(): void;
  onUndoFix(): void;
  editForm: ReactNode;
}

export interface TripsListProps {
  trips: Trip[];
  order: TripOrder;
  onOrder(v: TripOrder): void;
  all: boolean;
  onToggleAll(): void;
}

export interface AlbumCoverProps {
  id: number | null;
  url?: string | null;
  album?: Album;
}

export interface FolderCoverProps {
  url: string | null;
  name?: string;
}

export interface LookSpec {
  /** 桌面端是否有右侧底板（需要为 .app 加 with-rail 和 .rail-board） */
  hasBoard: boolean;
  /** 是否把当前年份色挂到 .app 的 data-hue 上 */
  syncYearHue: boolean;
  /** 是否跟着六套配色变；颜色固定的主题在设置里不显示配色 */
  hasPalettes: boolean;
  /** 地图地点侧栏是否按月分段加载 */
  mapByMonth: boolean;
  /** 宽屏时把标题行右边的按钮放到顶栏右端。 */
  toolsInTop?: boolean;
  /** 日期标题滚出去以后，在顶上留一条写着现在是哪天。 */
  stickyDate?: boolean;
  /** 星标和人物页里照片零散的年份，几个月排在一起。 */
  joinSparse?: boolean;
  /** 照片墙尺寸：行高、间距、日期栏 */
  metrics(width: number, flat: boolean, compact: boolean): { m: Metrics; useSide: boolean };
  /** 跨段/跨年留白与年份标题高度 */
  sectionSpacing(prevYear: string, year: string, idx: number, flat: boolean, m: Metrics, useSide: boolean): {
    gapBefore: number;
    yearHead: number;
  };
  /** 跳转到某年/某月时，第一天标题距滚动容器顶部的留白（像素） */
  jumpOffset: number;
  /** 换年分隔标题 */
  YearSep: ComponentType<{ year: string; height: number }>;
  /** 一天的日期标题 */
  DayHeader: ComponentType<DayHeaderProps>;
  /** 右侧年份导航 */
  Years: ComponentType<YearsProps>;
  /** 缩略图左下角标记 */
  TileMeta: ComponentType<TileMetaProps>;
  /** 看大图信息栏顶部的日期块 */
  ViewerDate: ComponentType<ViewerDateProps>;
  /** 相册页上方的旅行列表 */
  TripsList: ComponentType<TripsListProps>;
  /** 相册卡片封面 */
  AlbumCover: ComponentType<AlbumCoverProps>;
  /** 文件夹卡片封面（沿用各自主题的相册卡片样式） */
  FolderCover: ComponentType<FolderCoverProps>;
}

/** 当天去了哪里：最多列两个地名，各自标明是否确定；同一地名只要有一张不是推测的，就算确定。 */
export function pickDayPlace(list: Photo[]): { name: string; sure: boolean }[] {
  const names = new Map<string, { n: number; sure: boolean }>();
  for (const p of list) {
    if (!p.place_name) continue;
    const v = names.get(p.place_name) ?? { n: 0, sure: false };
    v.n++;
    v.sure ||= !p.place_inferred;
    names.set(p.place_name, v);
  }
  return [...names].sort((a, b) => b[1].n - a[1].n).slice(0, 2).map(([name, v]) => ({ name, sure: v.sure }));
}

export const LOOK_SPECS: Record<Look, LookSpec> = {
  wing: wingLook,
  tabs: tabsLook,
  calendar: calendarLook,
};

export const LookContext = createContext<Look>(DEFAULT_LOOK);
export const useLookSpec = () => LOOK_SPECS[useContext(LookContext)];
