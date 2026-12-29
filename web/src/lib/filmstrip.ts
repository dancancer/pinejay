import type { Photo } from "../types";
import type { Section } from "./source";

/** 缩略图列表里的一格；所在的月份还没取到时没有 photo，先占位。 */
export interface Cell { index: number; photo: Photo | undefined }

const size = (s: Section) => s.done ? s.photos.length : Math.max(s.count, s.photos.length);

export const countAll = (sections: Section[]): number => sections.reduce((n, s) => n + size(s), 0);

/** 照片在整份列表里排第几；没取的月份按目录里的张数算，找不到时是 -1。 */
export function indexOf(sections: Section[], id: number): number {
  let before = 0;
  for (const s of sections) {
    const at = s.photos.findIndex(p => p.id === id);
    if (at >= 0) return before + at;
    before += size(s);
  }
  return -1;
}

/** 第 first 到 last 格（含），以及其中还要再取的月份。 */
export function slice(sections: Section[], first: number, last: number): { cells: Cell[]; missing: Section[] } {
  const cells: Cell[] = [], missing: Section[] = [];
  let before = 0;
  for (const s of sections) {
    const n = size(s), from = Math.max(first - before, 0), to = Math.min(last - before, n - 1);
    if (before > last) break;
    for (let i = from; i <= to; i++) cells.push({ index: before + i, photo: s.photos[i] });
    if (from <= to && to >= s.photos.length && !s.done) missing.push(s);
    before += n;
  }
  return { cells, missing };
}
