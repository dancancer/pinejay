import type { Album, Filters, Highlight, MonthCount, Photo, PhotoPage } from "../types";

export type Order = "oldest" | "newest" | "album";
export const TRIP_ORDERS = ["oldest", "newest"] as const;
export type TripOrder = (typeof TRIP_ORDERS)[number];
/** 相册列表的排法：自己排的顺序，或按里面照片的拍摄时间。 */
export const ALBUM_LIST_ORDERS = ["manual", "newest", "oldest"] as const;
export type AlbumListOrder = (typeof ALBUM_LIST_ORDERS)[number];
export interface Section { key: string; count: number; photos: Photo[]; cursor: string | null; done: boolean; loading: boolean; failed: boolean; /** 按年、按月看时这个月的代表照片 */ picks?: Highlight[]; /** 照片很少的一年整年合成一段时，里面有哪些月份 */ months?: string[] }
export interface Backend {
  timeline(f: Filters, signal?: AbortSignal): Promise<{ total: number; has_videos?: boolean; months: MonthCount[] }>;
  photos(f: Filters, signal?: AbortSignal): Promise<PhotoPage>;
}
export const DESKTOP_PAGE = 300;
export const MOBILE_PAGE = 100;
const DEFAULT_PAGE = typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches ? MOBILE_PAGE : DESKTOP_PAGE;

/** 从早到晚看每本最早的一张，从晚到早看每本最晚的一张；一张有时间的都没有的排最后，日期相同的保持手动顺序。 */
export function orderAlbums(albums: Album[], order: AlbumListOrder): Album[] {
  if (order === "manual") return albums;
  const key = (a: Album) => (order === "oldest" ? a.taken_from : a.taken_to) ?? "", sign = order === "oldest" ? 1 : -1;
  return [...albums].sort((a, b) => {
    const x = key(a), y = key(b);
    if (!x || !y) return Number(!x) - Number(!y);
    return x === y ? 0 : x < y ? -sign : sign;
  });
}

/** 解析网址或浏览器里记下的顺序；不在允许的取值里时按默认值处理。 */
export function parseOrder<T extends string>(value: string | null | undefined, allowed: readonly T[], fallback: T): T {
  return value && (allowed as readonly string[]).includes(value) ? value as T : fallback;
}

/**
 * 照片墙的数据：时间线按月分段、滚到才取；搜索结果和相册只有一段，往下滚继续取。
 * 段里的照片只增不改顺序，界面靠 version 判断要不要重画。
 */
export class PhotoSource {
  sections: Section[] = [];
  total = 0;
  hasVideos = false;
  /** 用一句话找图时，没列出来的不太像的照片有多少张。 */
  lessSimilar = 0;
  private lessCursor: string | null = null;
  private loose = false;
  state: "loading" | "ready" | "failed" = "loading";
  error: unknown = null;
  version = 0;
  private listeners = new Set<() => void>();
  private stop = new AbortController();
  private pending = new Map<Section, Promise<void>>();

  constructor(private backend: Backend, readonly filters: Filters, readonly byMonth: boolean, readonly pageSize: number = DEFAULT_PAGE, readonly joinSparse = false) {}

  /** 用现成的照片列表构造只读数据源（供“往年今天”大图左右翻页）。 */
  static fromList(photos: Photo[]): PhotoSource {
    const empty: Backend = { timeline: async () => ({ total: 0, months: [] }), photos: async () => ({ photos: [], next_cursor: null }) };
    const src = new PhotoSource(empty, {}, false);
    src.sections = photos.length ? [{ ...section("", photos.length), photos: [...photos], done: true }] : [];
    src.total = photos.length;
    src.hasVideos = photos.some(p => !!p.video);
    src.state = "ready";
    return src;
  }

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  snapshot = () => this.version;
  private changed() { this.version++; this.listeners.forEach(fn => fn()); }
  dispose() { this.stop.abort(); this.listeners.clear(); }

  async start() {
    this.state = "loading"; this.error = null; this.changed();
    try {
      this.sections = await this.outline();
      this.state = "ready";
    } catch (error) {
      if (this.stop.signal.aborted) return;
      this.state = "failed"; this.error = error;
    }
    this.changed();
  }

  private async outline(): Promise<Section[]> {
    if (this.byMonth) {
      // 时间线接口只认筛选参数，不认 sort，且月份总是新的在前；正序时把月份倒过来
      const { sort, ...rest } = this.filters;
      const { total, has_videos, months } = await this.backend.timeline(rest, this.stop.signal);
      this.total = total;
      this.hasVideos = Boolean(has_videos);
      const list = (sort === "oldest" ? [...months].reverse() : months).map(m => ({ ...section(m.month, m.count), picks: m.photos }));
      return this.joinSparse ? joinYears(list) : list;
    }
    const page = await this.backend.photos({ ...this.filters, ...(this.loose && { loose: true }), limit: this.pageSize }, this.stop.signal);
    this.total = page.total ?? page.photos.length;
    this.hasVideos = Boolean(page.has_videos ?? page.photos.some(p => !!p.video));
    this.lessSimilar = page.less_similar ?? 0;
    this.lessCursor = page.less_similar_cursor ?? null;
    return [{ ...section("", this.total), photos: page.photos, cursor: page.next_cursor, done: !page.next_cursor }];
  }

  /** 取这一段的下一页；同一段同时只有一个请求。 */
  more(s: Section, limit = this.pageSize): Promise<void> {
    if (s.done) return Promise.resolve();
    const running = this.pending.get(s);
    if (running) return running;
    s.loading = true; s.failed = false;
    const loose = this.loose;
    const job = this.backend.photos({ ...this.filters, ...(s.months ? { year: Number(s.key.slice(0, 4)) } : s.key && { month: s.key }), ...(this.loose && { loose: true }), limit, ...(s.cursor && { cursor: s.cursor }) }, this.stop.signal)
      .then(page => {
        const seen = new Set(s.photos.map(p => p.id));
        s.photos = s.photos.concat(page.photos.filter(p => !seen.has(p.id)));
        if (!this.hasVideos && page.photos.some(p => !!p.video)) this.hasVideos = true;
        // 取的途中点了“看看不太像的”：相近的取完了，就接着取其余的
        s.cursor = page.next_cursor ?? (loose === this.loose ? null : this.lessCursor);
        s.done = !s.cursor;
        if (s.done) s.count = s.photos.length;
      })
      .catch(() => { s.failed = true; })
      .finally(() => { s.loading = false; this.pending.delete(s); if (!this.stop.signal.aborted) this.changed(); });
    this.pending.set(s, job);
    return job;
  }

  /** 把不太像的照片接在后面，已经看过的留在原处。 */
  showLessSimilar() {
    const s = this.sections[0];
    if (!s || !this.lessSimilar) return;
    this.loose = true;
    s.cursor ??= this.lessCursor;
    s.done = !s.cursor;
    s.count += this.lessSimilar; this.total += this.lessSimilar; this.lessSimilar = 0;
    this.changed();
  }

  /** 扫描期间照片会变多、小图会补上：重新取目录和已打开的段，全部到齐后一次换上，画面不闪。 */
  async refresh(open: Set<string>) {
    if (this.state !== "ready") return;
    try {
      const old = new Map(this.sections.map(s => [s.key, s]));
      const next = await this.outline();
      for (const s of next) {
        const was = old.get(s.key);
        if (!was || !this.byMonth) continue;
        if (!!was.months !== !!s.months) continue;
        if (!open.has(s.key)) { if (was.count === s.count && was.photos.every(p => p.thumb_url)) Object.assign(s, was, { loading: false, picks: s.picks }); continue; }
        while (!s.done && s.photos.length < was.photos.length) {
          const before = s.photos.length;
          await this.more(s);
          if (s.failed || s.photos.length === before) return;
        }
      }
      if (!this.byMonth && next[0]) while (!next[0].done && next[0].photos.length < (old.get("")?.photos.length ?? 0)) {
        await this.more(next[0]);
        if (next[0].failed) return;
      }
      this.sections = next;
      this.changed();
    } catch { /* 下一轮再试，旧内容仍可用 */ }
  }

  find(id: number): Photo | undefined {
    for (const s of this.sections) { const p = s.photos.find(p => p.id === id); if (p) return p; }
    return undefined;
  }

  /** 看大图时的上一张、下一张；到了已取部分的边上就继续取，跨月也接得上。 */
  async neighbour(id: number, step: 1 | -1): Promise<Photo | null> {
    let i = this.sections.findIndex(s => s.photos.some(p => p.id === id));
    if (i < 0) return null;
    let at = this.sections[i]!.photos.findIndex(p => p.id === id) + step;
    for (;;) {
      const s = this.sections[i];
      if (!s) return null;
      if (at >= 0 && at < s.photos.length) return s.photos[at]!;
      if (step === 1 && !s.done) { await this.more(s); if (s.failed) return null; continue; }
      i += step;
      const next = this.sections[i];
      if (!next) return null;
      if (step === 1) at = 0;
      else {
        while (!next.done) { await this.more(next); if (next.failed) return null; }
        at = next.photos.length - 1;
      }
    }
  }

  /** 直接打开的大图（刷新或点网址进来）所在的月份可能还没取过：取到有它为止，前后翻页才接得上。 */
  async reveal(id: number, month: string): Promise<void> {
    const s = this.byMonth ? this.sections.find(s => s.key === month || s.months?.includes(month)) : undefined;
    while (s && !s.done && !s.photos.some(p => p.id === id)) { await this.more(s, 500); if (s.failed) return; }
  }

  patch(ids: Iterable<number>, change: Partial<Photo>) {
    const set = new Set(ids);
    for (const s of this.sections) if (s.photos.some(p => set.has(p.id))) s.photos = s.photos.map(p => set.has(p.id) ? { ...p, ...change } : p);
    this.changed();
  }

  drop(ids: Iterable<number>) {
    const set = new Set(ids);
    for (const s of this.sections) {
      const left = s.photos.filter(p => !set.has(p.id)), gone = s.photos.length - left.length;
      if (gone) { s.photos = left; s.count -= gone; this.total -= gone; }
    }
    this.sections = this.sections.filter(s => s.count > 0);
    this.changed();
  }
}

const section = (key: string, count: number): Section => ({ key, count, photos: [], cursor: null, done: false, loading: false, failed: false });

/** 星标、人物这类零散的照片一个月往往只有一两张，按月分段会留下大片空白：平均每月不到 8 张的年份合成一段，几个月的照片就能排在同一行。 */
function joinYears(list: Section[]): Section[] {
  const out: Section[] = [];
  for (let i = 0; i < list.length;) {
    const year = list[i]!.key.slice(0, 4), group = list.slice(i).filter(s => s.key.startsWith(year)), count = group.reduce((n, s) => n + s.count, 0);
    if (group.length > 1 && count < group.length * 8) out.push({ ...group[0]!, count, months: group.map(s => s.key) });
    else out.push(...group);
    i += group.length;
  }
  return out;
}
