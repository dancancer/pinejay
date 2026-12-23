/** 照片墙的排版，全部是纯计算：每行铺满宽度，行高接近目标值。 */
export interface Sized { width: number | null; height: number | null }
export interface Row { start: number; end: number; height: number }
export interface DayBlock { kind: "day"; date: string; count: number; top: number; height: number; left: number; width: number; first: number }
export interface RowBlock extends Row { kind: "row"; top: number; left: number }
export type Block = DayBlock | RowBlock;
export interface Metrics { width: number; row: number; gap: number; head: number; /** 两天之间的留白 */ space: number }

/** 全景和长截图按这个范围裁，避免一张图占满一整行或细成一条线。 */
export const ratio = (p: Sized) => p.width && p.height ? Math.min(3.2, Math.max(0.5, p.width / p.height)) : 1.5;

/**
 * 断行时通盘考虑整段，让各行高度都接近目标，避免最后一张孤零零掉到下一行。
 * best[i] 是从第 i 张排到末尾的最小代价；一行最多放 MAX_ROW 张，所以耗时随张数线性增长。
 */
const MAX_ROW = 16, LOOSE = 0.12;
export function justify(items: Sized[], start: number, end: number, m: Metrics): Row[] {
  const n = end - start, best = new Float64Array(n + 1), cut = new Int32Array(n), loose = new Uint8Array(n);
  for (let i = n - 1; i >= 0; i--) {
    best[i] = Infinity;
    let sum = 0;
    for (let j = i + 1; j <= n && j - i <= MAX_ROW; j++) {
      sum += ratio(items[start + j - 1]!);
      const h = (m.width - m.gap * (j - i - 1)) / sum;
      if (h > m.row && j === n) {
        // 收尾的一行允许不铺满：越空代价越高
        const cost = i ? LOOSE + 0.25 * (1 - m.row / h) : 0;
        if (cost < best[i]!) { best[i] = cost; cut[i] = j; loose[i] = 1; }
      }
      const off = (h - m.row) / m.row, cost = off * off * (off > 0.6 ? 6 : 1) + best[j]!;
      if (h > 0 && cost < best[i]!) { best[i] = cost; cut[i] = j; loose[i] = 0; }
      if (h < m.row * 0.55) break;
    }
  }
  const rows: Row[] = [];
  for (let i = 0; i < n; i = cut[i]!) {
    let sum = 0;
    for (let k = i; k < cut[i]!; k++) sum += ratio(items[start + k]!);
    rows.push({ start: start + i, end: start + cut[i]!, height: loose[i] ? m.row : (m.width - m.gap * (cut[i]! - i - 1)) / sum });
  }
  return rows;
}

const BESIDE = 28, MIN_DAY = 250;
/** 只有零星几张的日子一天占一行太空，相邻的几天并排放，各带各的日期。 */
export function layoutDays(photos: (Sized & { taken: { at: string } })[], m: Metrics): { blocks: Block[]; height: number } {
  const days: { date: string; from: number; to: number; natural: number }[] = [];
  for (let i = 0; i < photos.length;) {
    const date = photos[i]!.taken.at.slice(0, 10);
    let j = i, natural = -m.gap;
    while (j < photos.length && photos[j]!.taken.at.startsWith(date)) natural += ratio(photos[j++]!) * m.row + m.gap;
    days.push({ date, from: i, to: j, natural });
    i = j;
  }
  const blocks: Block[] = [];
  let top = 0;
  for (let d = 0; d < days.length;) {
    const group = [days[d]!], space = (x: typeof group[0]) => Math.max(MIN_DAY, x.natural);
    let used = space(days[d]!);
    while (used <= m.width && d + group.length < days.length) {
      const next = days[d + group.length]!, more = used + BESIDE + space(next);
      if (more > m.width) break;
      group.push(next); used = more;
    }
    d += group.length;
    if (group.length === 1) {
      const x = group[0]!;
      blocks.push({ kind: "day", date: x.date, count: x.to - x.from, first: x.from, top, height: m.head, left: 0, width: m.width });
      top += m.head;
      for (const row of justify(photos, x.from, x.to, m)) { blocks.push({ kind: "row", ...row, top, left: 0 }); top += row.height + m.gap; }
    } else {
      let left = 0;
      const heads: Block[] = [], rows: Block[] = [];
      for (const x of group) {
        heads.push({ kind: "day", date: x.date, count: x.to - x.from, first: x.from, top, height: m.head, left, width: space(x) });
        rows.push({ kind: "row", start: x.from, end: x.to, height: m.row, top: top + m.head, left });
        left += space(x) + BESIDE;
      }
      blocks.push(...heads, ...rows);
      top += m.head + m.row + m.gap;
    }
    top += m.space;
  }
  return { blocks, height: top };
}

export function layoutFlat(photos: Sized[], m: Metrics): { blocks: Block[]; height: number } {
  let top = 0;
  const blocks: Block[] = justify(photos, 0, photos.length, m).map(row => {
    const block: RowBlock = { kind: "row", ...row, top, left: 0 };
    top += row.height + m.gap;
    return block;
  });
  return { blocks, height: top };
}

/** 还没取回的月份先估一个高度：平均比例约 1.35，按每 40 张算一天。 */
export function estimateMonth(count: number, m: Metrics): number {
  if (!count) return 0;
  const days = Math.min(20, Math.ceil(count / 40));
  const rows = count * (m.row * 1.35 + m.gap) / m.width + days * 0.35;
  return rows * (m.row + m.gap) + days * (m.head + m.space);
}

/** 返回与 [from, to] 有交集的块；块按 top 递增。 */
export function visible(blocks: Block[], from: number, to: number): Block[] {
  let lo = 0, hi = blocks.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (blocks[mid]!.top + blocks[mid]!.height < from) lo = mid + 1; else hi = mid;
  }
  const out: Block[] = [];
  for (let i = lo; i < blocks.length && blocks[i]!.top <= to; i++) out.push(blocks[i]!);
  return out;
}
