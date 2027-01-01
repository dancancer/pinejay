/** 照片墙的排版，全部是纯计算：每行铺满宽度，行高接近目标值。 */
export interface Sized { width: number | null; height: number | null }
export interface Row { start: number; end: number; height: number }
export interface DayBlock { kind: "day"; date: string; count: number; top: number; height: number; left: number; width: number; first: number }
export interface RowBlock extends Row { kind: "row"; top: number; left: number }
export type Block = DayBlock | RowBlock;
export interface Metrics {
  width: number;
  row: number;
  gap: number;
  /** 日期在照片上方时占的高度；桌面分栏模式为 0。 */
  head: number;
  /** 两天之间的留白 */
  space: number;
  /** 并排放的几天，每天至少占多宽（日期要放得下）。 */
  minDay?: number;
  /** 桌面挂历模式：左侧日期栏宽度（0 表示日期在上方）。 */
  side?: number;
  /** 桌面挂历模式：日期栏与照片之间的空隙。 */
  sideGap?: number;
  /** 桌面挂历模式：每天至少占的高度，保证日期栏文字完整放下。 */
  minDayHeight?: number;
}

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

const BESIDE = 28, BESIDE_SIDE = 36, MIN_DAY = 250;
/**
 * 只有零星几张的日子一天占一行太空，相邻的几天并排放，各带各的日期。
 * - 桌面分栏模式（m.side > 0）：日期在左边占一列（宽 m.side，空 m.sideGap），右面排照片；
 * - 上方标题模式（!m.side）：日期在照片上方占一条（高 m.head）。
 */
export function layoutDays(photos: (Sized & { taken: { at: string } })[], m: Metrics): { blocks: Block[]; height: number } {
  const days: { date: string; from: number; to: number; natural: number }[] = [];
  for (let i = 0; i < photos.length;) {
    const date = photos[i]!.taken.at.slice(0, 10);
    let j = i, natural = -m.gap;
    while (j < photos.length && photos[j]!.taken.at.startsWith(date)) natural += ratio(photos[j++]!) * m.row + m.gap;
    days.push({ date, from: i, to: j, natural });
    i = j;
  }

  const side = m.side ?? 0;
  const sideGap = m.sideGap ?? 20;
  const minDay = m.minDayHeight ?? 168;
  const blocks: Block[] = [];
  let top = 0;

  if (side > 0) {
    const photoWidth = Math.max(120, m.width - side - sideGap);
    const slotWidth = (x: typeof days[0]) => side + sideGap + x.natural;
    for (let d = 0; d < days.length;) {
      const group = [days[d]!];
      let used = slotWidth(days[d]!);
      while (used <= m.width && d + group.length < days.length) {
        const next = days[d + group.length]!;
        const more = used + BESIDE_SIDE + slotWidth(next);
        if (more > m.width) break;
        group.push(next);
        used = more;
      }
      d += group.length;

      if (group.length === 1) {
        const x = group[0]!;
        const rows = justify(photos, x.from, x.to, { ...m, width: photoWidth });
        let rowsHeight = 0;
        for (let r = 0; r < rows.length; r++) rowsHeight += rows[r]!.height + (r ? m.gap : 0);
        const dayHeight = Math.max(minDay, rowsHeight);
        blocks.push({ kind: "day", date: x.date, count: x.to - x.from, first: x.from, top, height: dayHeight, left: 0, width: side });
        let rowTop = top;
        for (const row of rows) {
          blocks.push({ kind: "row", ...row, top: rowTop, left: side + sideGap });
          rowTop += row.height + m.gap;
        }
        top += dayHeight + m.space;
      } else {
        const bandHeight = Math.max(minDay, m.row);
        let left = 0;
        const heads: Block[] = [], rows: Block[] = [];
        for (const x of group) {
          heads.push({ kind: "day", date: x.date, count: x.to - x.from, first: x.from, top, height: bandHeight, left, width: side });
          rows.push({ kind: "row", start: x.from, end: x.to, height: m.row, top, left: left + side + sideGap });
          left += slotWidth(x) + BESIDE_SIDE;
        }
        blocks.push(...heads, ...rows);
        top += bandHeight + m.space;
      }
    }
    return { blocks, height: Math.max(0, top - m.space) };
  }

  for (let d = 0; d < days.length;) {
    const group = [days[d]!], space = (x: typeof group[0]) => Math.max(m.minDay ?? MIN_DAY, x.natural);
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
  return { blocks, height: Math.max(0, top - m.space) };
}

export function layoutFlat(photos: Sized[], m: Metrics): { blocks: Block[]; height: number } {
  let top = 0;
  const blocks: Block[] = justify(photos, 0, photos.length, m).map(row => {
    const block: RowBlock = { kind: "row", ...row, top, left: 0 };
    top += row.height + m.gap;
    return block;
  });
  return { blocks, height: Math.max(0, top - m.space) };
}

/** 还没取回的月份先估一个高度：平均比例约 1.35，按每 40 张算一天。 */
export function estimateMonth(count: number, m: Metrics): number {
  if (!count) return 0;
  const side = m.side ?? 0;
  const effWidth = side > 0 ? Math.max(120, m.width - side - (m.sideGap ?? 20)) : m.width;
  const days = Math.min(20, Math.ceil(count / 40));
  const rows = Math.max(1, count * (m.row * 1.18 + m.gap) / effWidth + (days - 1) * 0.25);
  return rows * (m.row + m.gap) + (days - 1) * m.space + (side > 0 ? 0 : days * m.head);
}

const maxEnds = new WeakMap<Block[], Float64Array>();
function prefixMaxEnd(blocks: Block[]): Float64Array {
  let arr = maxEnds.get(blocks);
  if (arr) return arr;
  arr = new Float64Array(blocks.length);
  let best = -Infinity;
  for (let i = 0; i < blocks.length; i++) {
    const end = blocks[i]!.top + blocks[i]!.height;
    if (end > best) best = end;
    arr[i] = best;
  }
  maxEnds.set(blocks, arr);
  return arr;
}

/** 返回与 [from, to] 有交集的块；块按 top 递增，支持跨多行的日期栏。 */
export function visible(blocks: Block[], from: number, to: number): Block[] {
  if (!blocks.length) return [];
  const ends = prefixMaxEnd(blocks);
  let lo = 0, hi = blocks.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (ends[mid]! < from) lo = mid + 1; else hi = mid;
  }
  const out: Block[] = [];
  for (let i = lo; i < blocks.length && blocks[i]!.top <= to; i++) {
    const b = blocks[i]!;
    if (b.top + b.height >= from) out.push(b);
  }
  return out;
}
