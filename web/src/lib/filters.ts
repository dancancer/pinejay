import type { Filters } from "../types";

export const FILTER_KEYS = ["media", "camera", "lens", "iso", "focal", "shutter", "raw", "edited", "tucked", "from", "to"] as const;
export type FilterKey = typeof FILTER_KEYS[number];

export type IsoPreset = "le400" | "ge1600" | "ge3200" | "ge6400";
export type FocalPreset = "wide" | "normal" | "tele" | "super";
export type ShutterPreset = "long" | "slow" | "fast";

export const ISO_OPTIONS: readonly IsoPreset[] = ["le400", "ge1600", "ge3200", "ge6400"];
export const FOCAL_OPTIONS: readonly FocalPreset[] = ["wide", "normal", "tele", "super"];
export const SHUTTER_OPTIONS: readonly ShutterPreset[] = ["long", "slow", "fast"];

export const ISO_PRESETS: Record<IsoPreset, Partial<Pick<Filters, "iso_min" | "iso_max">>> = {
  le400: { iso_max: 400 },
  ge1600: { iso_min: 1600 },
  ge3200: { iso_min: 3200 },
  ge6400: { iso_min: 6400 },
};

export const FOCAL_PRESETS: Record<FocalPreset, Partial<Pick<Filters, "focal_min" | "focal_max">>> = {
  wide: { focal_max: 35 },
  normal: { focal_min: 35, focal_max: 70 },
  tele: { focal_min: 70, focal_max: 200 },
  super: { focal_min: 200 },
};

// exposure_s 单位为秒：shutter_min 是下限（更慢/长曝），shutter_max 是上限（更快）。
// 1/60s 浮点约为 0.0166667，取 0.01666 避免舍入误差漏掉 1/60s，同时不会误收 1/64s（0.015625）。
export const SHUTTER_PRESETS: Record<ShutterPreset, Partial<Pick<Filters, "shutter_min" | "shutter_max">>> = {
  long: { shutter_min: 1 },
  slow: { shutter_min: 0.01666, shutter_max: 1 },
  fast: { shutter_max: 0.002 },
};

export function readIsoPreset(raw: string | null): IsoPreset | "" {
  return raw && raw in ISO_PRESETS ? raw as IsoPreset : "";
}

export function readFocalPreset(raw: string | null): FocalPreset | "" {
  return raw && raw in FOCAL_PRESETS ? raw as FocalPreset : "";
}

export function readShutterPreset(raw: string | null): ShutterPreset | "" {
  return raw && raw in SHUTTER_PRESETS ? raw as ShutterPreset : "";
}

/** 把网址查询参数转成接口筛选条件；无效档位直接忽略。 */
export function filtersFromQuery(q: URLSearchParams): Filters {
  const iso = readIsoPreset(q.get("iso"));
  const focal = readFocalPreset(q.get("focal"));
  const shutter = readShutterPreset(q.get("shutter"));
  return {
    media: q.get("media") ?? undefined,
    camera: q.get("camera") ?? undefined,
    lens: q.get("lens") ?? undefined,
    ...(iso ? ISO_PRESETS[iso] : {}),
    ...(focal ? FOCAL_PRESETS[focal] : {}),
    ...(shutter ? SHUTTER_PRESETS[shutter] : {}),
    has_raw: q.get("raw") === "1" || undefined,
    edited: q.get("edited") === "1" || undefined,
    tucked: q.get("tucked") ?? undefined,
    date_from: q.get("from") ?? undefined,
    date_to: q.get("to") ?? undefined,
  };
}

function matchIso(min: unknown, max: unknown): IsoPreset | "" {
  if (min === undefined && max === 400) return "le400";
  if (max === undefined && min === 1600) return "ge1600";
  if (max === undefined && min === 3200) return "ge3200";
  if (max === undefined && min === 6400) return "ge6400";
  return "";
}

function matchFocal(min: unknown, max: unknown): FocalPreset | "" {
  if (min === undefined && max === 35) return "wide";
  if (min === 35 && max === 70) return "normal";
  if (min === 70 && max === 200) return "tele";
  if (min === 200 && max === undefined) return "super";
  return "";
}

function matchShutter(min: unknown, max: unknown): ShutterPreset | "" {
  if (min === 1 && max === undefined) return "long";
  if (typeof min === "number" && Math.abs(min - 1 / 60) < 0.0002 && max === 1) return "slow";
  if (min === undefined && typeof max === "number" && Math.abs(max - 0.002) < 1e-6) return "fast";
  return "";
}

/** 把接口筛选条件（含自动相册条件）转回网址查询参数。 */
export function queryFromFilters(f: Filters): URLSearchParams {
  const q = new URLSearchParams();
  if (typeof f.media === "string" && f.media) q.set("media", f.media);
  if (typeof f.camera === "string" && f.camera) q.set("camera", f.camera);
  if (typeof f.lens === "string" && f.lens) q.set("lens", f.lens);
  const iso = matchIso(f.iso_min, f.iso_max);
  if (iso) q.set("iso", iso);
  const focal = matchFocal(f.focal_min, f.focal_max);
  if (focal) q.set("focal", focal);
  const shutter = matchShutter(f.shutter_min, f.shutter_max);
  if (shutter) q.set("shutter", shutter);
  if (f.has_raw === true) q.set("raw", "1");
  if (f.edited === true) q.set("edited", "1");
  if (typeof f.tucked === "string" && f.tucked) q.set("tucked", f.tucked);
  if (typeof f.date_from === "string" && f.date_from) q.set("from", f.date_from);
  if (typeof f.date_to === "string" && f.date_to) q.set("to", f.date_to);
  return q;
}

/** 统计网址里当前生效的筛选条件个数。旅行页的日期就是这次旅行本身，keepDates 时不算筛选。 */
export function countActiveFilters(q: URLSearchParams, keepDates = false): number {
  let n = 0;
  if (q.get("media")) n++;
  if (q.get("camera")) n++;
  if (q.get("lens")) n++;
  if (readIsoPreset(q.get("iso"))) n++;
  if (readFocalPreset(q.get("focal"))) n++;
  if (readShutterPreset(q.get("shutter"))) n++;
  if (q.get("raw") === "1") n++;
  if (q.get("edited") === "1") n++;
  if (q.get("tucked")) n++;
  if (!keepDates && q.get("from")) n++;
  if (!keepDates && q.get("to")) n++;
  return n;
}

/** 清空全部筛选条件用的 setParams 补丁。 */
export const CLEAR_FILTERS: Record<FilterKey, null> = {
  media: null, camera: null, lens: null, iso: null, focal: null, shutter: null,
  raw: null, edited: null, tucked: null, from: null, to: null,
};

/** 旅行页清空筛选时留住日期，否则就变成全部照片了。 */
export function clearFilters(keepDates: boolean): Partial<Record<FilterKey, null>> {
  if (!keepDates) return CLEAR_FILTERS;
  const { from: _from, to: _to, ...rest } = CLEAR_FILTERS;
  return rest;
}
