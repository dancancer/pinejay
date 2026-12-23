import { expect, test } from "vitest";
import { estimateMonth, justify, layoutDays, ratio, visible, type Metrics } from "./layout";

const m: Metrics = { width: 1200, row: 220, gap: 4, head: 48, space: 24 };
let seed = 7;
const rnd = () => (seed = seed * 16807 % 2147483647) / 2147483647;
const shapes = [[3, 2], [2, 3], [4, 3], [16, 9], [1, 1], [9, 16], [6, 1], [null, null]] as const;
const photos = (n: number) => Array.from({ length: n }, (_, i) => {
  const [width, height] = shapes[Math.floor(rnd() * shapes.length)]!;
  return { width, height, taken: { at: `2024-05-${String(28 - Math.floor(i / 37)).padStart(2, "0")}T10:00:00` } };
});

test("每张照片恰好出现一次，顺序不变", () => {
  const list = photos(500);
  const ids = justify(list, 0, 500, m).flatMap(r => Array.from({ length: r.end - r.start }, (_, i) => r.start + i));
  expect(ids).toEqual(Array.from({ length: 500 }, (_, i) => i));
});

test("除最后一行外都铺满宽度，行高不离谱", () => {
  for (const width of [340, 700, 1200, 2400]) {
    const list = photos(300), rows = justify(list, 0, 300, { ...m, width });
    for (const r of rows.slice(0, -1)) {
      const used = list.slice(r.start, r.end).reduce((a, p) => a + ratio(p) * r.height, 0) + m.gap * (r.end - r.start - 1);
      expect(used).toBeCloseTo(width, 3);
      expect(r.height).toBeLessThan(m.row * 2.2);
    }
    const last = rows.at(-1)!;
    expect(last.height).toBeLessThan(m.row * 1.61);
  }
});

test("同一天只有一个日期标题，块之间不重叠", () => {
  const { blocks, height } = layoutDays(photos(200), m);
  expect(new Set(blocks.map(b => b.left)).size).toBe(1);
  expect(blocks.filter(b => b.kind === "day").map(b => b.kind === "day" && b.count)).toEqual([37, 37, 37, 37, 37, 15]);
  blocks.reduce((end, b) => { expect(b.top).toBeGreaterThanOrEqual(end - 1e-6); return b.top + b.height; }, 0);
  expect(height).toBeGreaterThan(blocks.at(-1)!.top);
});

test("只取窗口内的块，和逐个比对的结果一致", () => {
  const { blocks, height } = layoutDays(photos(900), m);
  for (let from = -300; from < height; from += 517) {
    const to = from + 900;
    expect(visible(blocks, from, to)).toEqual(blocks.filter(b => b.top + b.height >= from && b.top <= to));
  }
});

test("估高和真实高度同一量级，滚动条不会大跳", () => {
  for (const n of [5, 80, 600, 3000]) {
    const real = layoutDays(photos(n), m).height, guess = estimateMonth(n, m);
    expect(guess / real).toBeGreaterThan(0.6);
    expect(guess / real).toBeLessThan(1.7);
  }
  expect(estimateMonth(0, m)).toBe(0);
});

test("不会把最后一张单独甩到下一行", () => {
  const five = Array.from({ length: 5 }, () => ({ width: 3, height: 2 }));
  expect(justify(five, 0, 5, m)).toHaveLength(1);
});

test("零散的几天并排放，互不重叠、不出界，照片一张不少", () => {
  const list = Array.from({ length: 40 }, (_, i) => ({ width: i % 3 ? 3 : 2, height: i % 3 ? 2 : 3, taken: { at: `2024-0${1 + Math.floor(i / 25)}-${String(28 - i % 25).padStart(2, "0")}T10:00:00` } }));
  for (const width of [340, 900, 1200]) {
    const { blocks } = layoutDays(list, { ...m, width });
    const rows = blocks.filter(b => b.kind === "row"), heads = blocks.filter(b => b.kind === "day");
    expect(rows.flatMap(r => Array.from({ length: r.end - r.start }, (_, k) => r.start + k)).sort((a, b) => a - b)).toEqual(list.map((_, i) => i));
    expect(heads).toHaveLength(40);
    for (const h of heads) expect(h.left + h.width).toBeLessThanOrEqual(width + 0.01);
    for (const a of heads) for (const b of heads) if (a !== b && a.top === b.top) expect(a.left + a.width <= b.left || b.left + b.width <= a.left).toBe(true);
    if (width > 800) expect(new Set(heads.map(h => h.top)).size).toBeLessThan(25);
  }
});

test("一个月七千张也能在一帧里排完", () => {
  const list = photos(7000), start = performance.now();
  layoutDays(list, m);
  expect(performance.now() - start).toBeLessThan(60);
});
