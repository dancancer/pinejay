/** 批量改时间的纯计算：按日历本地时刻算秒差，不经浏览器本地时区，避免跨夏令时多算或少算一小时。 */

export function parseLocalSec(iso: string): number | null {
  const m = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d):(\d\d)(?::(\d\d))?)?$/.exec(iso.trim());
  if (!m) return null;
  const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
  const h = Number(m[4] ?? 0), mi = Number(m[5] ?? 0), s = Number(m[6] ?? 0);
  if (y < 1 || y > 9999) return null;
  const dt = new Date(0);
  dt.setUTCFullYear(y, mo - 1, d);
  dt.setUTCHours(h, mi, s, 0);
  if (
    dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d ||
    dt.getUTCHours() !== h || dt.getUTCMinutes() !== mi || dt.getUTCSeconds() !== s
  ) return null;
  return Math.floor(dt.getTime() / 1000);
}

export function formatLocalSec(sec: number): string | null {
  const dt = new Date(sec * 1000);
  if (Number.isNaN(dt.getTime())) return null;
  const y = dt.getUTCFullYear();
  if (y < 1 || y > 9999) return null;
  const p = (n: number, w = 2) => String(n).padStart(w, "0");
  return `${p(y, 4)}-${p(dt.getUTCMonth() + 1)}-${p(dt.getUTCDate())} ${p(dt.getUTCHours())}:${p(dt.getUTCMinutes())}:${p(dt.getUTCSeconds())}`;
}

export function computeShiftPreview(times: string[], targetAt: string): { shift_s: number; from: string; to: string } | null {
  const secs = times.map(t => parseLocalSec(t.slice(0, 19))).filter((x): x is number => x !== null);
  const target = parseLocalSec(targetAt);
  if (!secs.length || target === null) return null;
  let earliest = secs[0]!, latest = secs[0]!;
  for (const s of secs) {
    if (s < earliest) earliest = s;
    if (s > latest) latest = s;
  }
  const shift_s = target - earliest;
  const from = formatLocalSec(earliest + shift_s);
  const to = formatLocalSec(latest + shift_s);
  if (!from || !to) return null;
  return { shift_s, from, to };
}

export function computeSameDayPreview(times: string[], date: string): { from: string; to: string } | null {
  if (!/^\d{4}-\d\d-\d\d$/.test(date.trim()) || parseLocalSec(date.trim()) === null || !times.length) return null;
  const clocks = times.map(t => t.slice(11, 19) || "00:00:00");
  let minClock = clocks[0]!, maxClock = clocks[0]!;
  for (const c of clocks) {
    if (c < minClock) minClock = c;
    if (c > maxClock) maxClock = c;
  }
  return { from: `${date.trim()} ${minClock}`, to: `${date.trim()} ${maxClock}` };
}
