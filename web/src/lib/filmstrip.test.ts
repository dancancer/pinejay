import { describe, expect, it } from "vitest";
import type { Photo } from "../types";
import { countAll, indexOf, slice } from "./filmstrip";
import type { Section } from "./source";

const photos = (...ids: number[]) => ids.map(id => ({ id }) as Photo);
const section = (key: string, count: number, list: Photo[], done = false): Section => ({ key, count, photos: list, cursor: null, done, loading: false, failed: false });

describe("缩略图列表", () => {
  const sections = [section("2024-06", 3, photos(1, 2, 3), true), section("2024-05", 4, []), section("2024-04", 5, photos(8, 9))];

  it("没取的月份按张数占位，序号仍然对得上", () => {
    expect(countAll(sections)).toBe(12);
    expect(indexOf(sections, 3)).toBe(2);
    expect(indexOf(sections, 8)).toBe(7);
    expect(indexOf(sections, 99)).toBe(-1);
  });

  it("只给出要画的几格，并指出还要取哪些月份", () => {
    const { cells, missing } = slice(sections, 2, 8);
    expect(cells.map(c => [c.index, c.photo?.id])).toEqual([[2, 3], [3, undefined], [4, undefined], [5, undefined], [6, undefined], [7, 8], [8, 9]]);
    expect(missing.map(s => s.key)).toEqual(["2024-05"]);
    expect(slice(sections, 9, 9).missing.map(s => s.key)).toEqual(["2024-04"]);
    expect(slice(sections, 40, 60)).toEqual({ cells: [], missing: [] });
  });

  it("取完后以实际张数为准，后面的序号跟着更正", () => {
    const fixed = [sections[0]!, section("2024-05", 4, photos(5, 6), true), sections[2]!];
    expect(countAll(fixed)).toBe(10);
    expect(indexOf(fixed, 8)).toBe(5);
    expect(slice(fixed, 3, 5).cells.map(c => c.photo?.id)).toEqual([5, 6, 8]);
  });
});
