import { lang } from "../i18n";

export type DayTone = "weekday" | "sat" | "sun";

export interface CalendarDay {
  day: number;
  month: number;
  year: number;
  dow: number;
  tone: DayTone;
  lunar: string;
  festival: string | null;
}

const LUNAR_FMT = new Intl.DateTimeFormat("zh-CN-u-ca-chinese", { month: "long", day: "numeric" });
const CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"];

function lunarDayText(n: number): string {
  if (n <= 10) return `初${CN_NUM[n - 1] ?? ""}`;
  if (n < 20) return `十${CN_NUM[n - 11] ?? ""}`;
  if (n === 20) return "二十";
  if (n < 30) return `廿${CN_NUM[n - 21] ?? ""}`;
  return "三十";
}

function lunarParts(d: Date): { month: string; day: number } {
  const parts = LUNAR_FMT.formatToParts(d);
  const rawMonth = parts.find(p => p.type === "month")?.value ?? "";
  const month = rawMonth.replace("十一月", "冬月").replace("十二月", "腊月");
  const day = Number(parts.find(p => p.type === "day")?.value ?? 0);
  return { month, day };
}

/** 计算北京时间 y-4-day hBJ:00 时的太阳视黄经（度），用于精确判断清明（15°）。 */
function solarLon(y: number, m: number, d: number, hBJ: number): number {
  const dt = new Date(Date.UTC(y, m - 1, d, hBJ - 8, 0, 0));
  const jd = dt.getTime() / 86400000 + 2440587.5;
  const T = (jd - 2451545.0) / 36525;
  const L0 = (280.46646 + T * (36000.76983 + 0.0003032 * T)) % 360;
  const M = ((357.52911 + T * (35999.05029 - 0.0001537 * T)) * Math.PI) / 180;
  const C =
    (1.914602 - T * (0.004817 + 0.000014 * T)) * Math.sin(M) +
    (0.019993 - 0.000101 * T) * Math.sin(2 * M) +
    0.000289 * Math.sin(3 * M);
  return (((L0 + C) % 360) + 360) % 360;
}

const qingmingCache = new Map<number, number>();
function qingmingDay(year: number): number {
  let hit = qingmingCache.get(year);
  if (hit !== undefined) return hit;
  hit = 5;
  for (const day of [4, 5, 6]) {
    if (solarLon(year, 4, day, 0) <= 15 && solarLon(year, 4, day, 24) >= 15) {
      hit = day;
      break;
    }
  }
  qingmingCache.set(year, hit);
  return hit;
}

function detectFestival(year: number, month: number, day: number, lMonth: string, lDay: number): string | null {
  if (lMonth === "正月" && lDay === 1) return "春节";
  if (lMonth === "腊月" && lDay >= 29) {
    const next = new Date(year, month - 1, day + 1, 12, 0, 0);
    const tomorrow = lunarParts(next);
    if (tomorrow.month === "正月" && tomorrow.day === 1) return "除夕";
  }
  if (month === 1 && day === 1) return "元旦";
  if (month === 5 && day === 1) return "劳动节";
  if (month === 10 && day === 1) return "国庆节";
  if (month === 4 && day === qingmingDay(year)) return "清明";
  if (lMonth === "正月" && lDay === 15) return "元宵节";
  if (lMonth === "五月" && lDay === 5) return "端午节";
  if (lMonth === "八月" && lDay === 15) return "中秋节";
  if (lMonth === "九月" && lDay === 9) return "重阳节";
  return null;
}

const cache = new Map<string, CalendarDay>();

/** 解析 YYYY-MM-DD（或 ISO 字符串）的日历信息：周末/节日配色、中文农历与传统节日。 */
export function calendarDay(dateStr: string, locale: "zh" | "en" = lang): CalendarDay {
  const key = `${locale}:${dateStr.slice(0, 10)}`;
  const hit = cache.get(key);
  if (hit) return hit;

  const year = Number(dateStr.slice(0, 4));
  const month = Number(dateStr.slice(5, 7));
  const day = Number(dateStr.slice(8, 10));
  const d = new Date(year, month - 1, day, 12, 0, 0);
  const dow = d.getDay();

  let lunar = "";
  let festival: string | null = null;
  if (locale === "zh") {
    const lp = lunarParts(d);
    if (lp.month && lp.day) {
      lunar = `${lp.month}${lunarDayText(lp.day)}`;
      festival = detectFestival(year, month, day, lp.month, lp.day);
    }
  }
  const tone: DayTone = festival || dow === 0 ? "sun" : dow === 6 ? "sat" : "weekday";
  const result: CalendarDay = { day, month, year, dow, tone, lunar, festival };
  cache.set(key, result);
  return result;
}
