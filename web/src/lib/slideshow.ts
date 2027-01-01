import { readStorage, writeStorage } from "./theme";
import type { Filters, Photo, PhotoPage, VideoPart } from "../types";

export const SLIDESHOW_INTERVALS = [5, 10, 30] as const;
export type SlideshowInterval = (typeof SLIDESHOW_INTERVALS)[number];

export interface SlideshowPrefs {
  interval: SlideshowInterval;
  shuffle: boolean;
  caption: boolean;
  playVideo: boolean;
}

export interface Slide { key: string; photos: Photo[] }
export interface DeckBackend {
  photos(f: Filters, signal?: AbortSignal): Promise<PhotoPage>;
  timeline?(f: Filters, signal?: AbortSignal): Promise<{ total: number; months: { month: string; count: number }[] }>;
}

export function readSlideshowPrefs(): SlideshowPrefs {
  const n = Number(readStorage("slideshow.interval"));
  return {
    interval: (SLIDESHOW_INTERVALS as readonly number[]).includes(n) ? (n as SlideshowInterval) : 10,
    shuffle: readStorage("slideshow.shuffle") === "1",
    caption: readStorage("slideshow.caption") !== "0",
    playVideo: readStorage("slideshow.video") === "1",
  };
}

export function saveSlideshowPrefs(patch: Partial<SlideshowPrefs>): void {
  if (patch.interval !== undefined) writeStorage("slideshow.interval", String(patch.interval));
  if (patch.shuffle !== undefined) writeStorage("slideshow.shuffle", patch.shuffle ? "1" : "0");
  if (patch.caption !== undefined) writeStorage("slideshow.caption", patch.caption ? "1" : "0");
  if (patch.playVideo !== undefined) writeStorage("slideshow.video", patch.playVideo ? "1" : "0");
}

function parseHex(hex: string | null | undefined): [number, number, number] | null {
  const m = hex && /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return null;
  const raw = m[1]!.length === 3 ? m[1]!.split("").map(c => c + c).join("") : m[1]!;
  const n = parseInt(raw, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

const toHex = (r: number, g: number, b: number) =>
  "#" + [r, g, b].map(v => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0")).join("");

/** 把照片平均色压暗为低亮度环境底色，避免纯黑死板边且保证前景白字高对比度。 */
export function ambientColor(hex: string | null | undefined, factor = 0.2): string {
  const rgb = parseHex(hex);
  if (!rgb) return "#14161a";
  const [r, g, b] = rgb.map(v => Math.max(12, Math.min(54, Math.round(v * factor + 6))));
  return toHex(r!, g!, b!);
}

export function ambientBackground(photos: Photo[]): { color: string; background: string } {
  if (photos.length >= 2) {
    const c1 = ambientColor(photos[0]?.color, 0.22), c2 = ambientColor(photos[1]?.color, 0.22);
    const p1 = parseHex(c1)!, p2 = parseHex(c2)!;
    return {
      color: toHex((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2, (p1[2] + p2[2]) / 2),
      background: `linear-gradient(90deg, ${c1} 0%, ${c2} 100%)`,
    };
  }
  const inner = ambientColor(photos[0]?.color, 0.24), edge = ambientColor(photos[0]?.color, 0.11);
  return { color: inner, background: `radial-gradient(ellipse at center, ${inner} 0%, ${edge} 100%)` };
}

export const isPortraitPhoto = (p: Photo): boolean => !p.video && !!p.width && !!p.height && p.height > p.width * 1.05;
export const isLandscapeViewport = (w: number, h: number): boolean => w > h * 1.15;
/** 放映总是铺满屏幕，屏幕比 1600 那档细时用 4K 那档。 */
const fineScreen = (): boolean => typeof screen !== "undefined" && Math.max(screen.width, screen.height) * devicePixelRatio > 1680;
export const slidePhotoUrl = (p: Photo): string | null => (fineScreen() ? p.large_url : null) ?? p.preview_url ?? p.thumb_url ?? p.small_url ?? null;

export function playableVideoParts(video: Photo["video"]): VideoPart[] {
  if (!video || (video.status ?? (video.codec ? "ready" : "pending")) !== "ready") return [];
  if (video.playable && video.parts.length > 0) return video.parts;
  return video.original?.parts.length ? video.original.parts : [];
}

/** 区分断网与单张坏图：/api/v1/health 正常说明服务端在线，失败的那张图可直接跳过。 */
export async function checkServerHealth(signal?: AbortSignal): Promise<"online" | "offline"> {
  try {
    const r = await fetch("/api/v1/health", { credentials: "same-origin", cache: "no-store", signal });
    return r.ok ? "online" : "offline";
  } catch {
    return "offline";
  }
}

type OldSafari = Document & { webkitFullscreenEnabled?: boolean; webkitFullscreenElement?: Element | null };
/** iPhone 上的浏览器不让网页全屏，这时不显示全屏按钮。 */
export const canFullscreen = (): boolean => Boolean(document.fullscreenEnabled || (document as OldSafari).webkitFullscreenEnabled);
export const isFullscreen = (): boolean => Boolean(document.fullscreenElement || (document as OldSafari).webkitFullscreenElement);

export function enterFullscreen(): void {
  const el = document.documentElement as HTMLElement & { webkitRequestFullscreen?: () => Promise<void> | void };
  const fn = el.requestFullscreen ?? el.webkitRequestFullscreen;
  if (!document.fullscreenElement && typeof fn === "function") {
    try { void Promise.resolve(fn.call(el)).catch(() => {}); } catch { /* 静默回落 */ }
  }
}

export function exitFullscreen(): void {
  const doc = document as Document & { webkitExitFullscreen?: () => Promise<void> | void; webkitFullscreenElement?: Element | null };
  const fn = doc.fullscreenElement ? doc.exitFullscreen : doc.webkitFullscreenElement ? doc.webkitExitFullscreen : undefined;
  if (typeof fn === "function") {
    try { void Promise.resolve(fn.call(doc)).catch(() => {}); } catch { /* 忽略 */ }
  }
}

export function fisherYates<T>(items: readonly T[], rng: () => number = Math.random): T[] {
  const out = items.slice();
  for (let i = out.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    [out[i], out[j]] = [out[j]!, out[i]!];
  }
  return out;
}

const MAX_HISTORY = 50;
const PAGE_LIMIT = 200;

interface MonthBucket { month: string; remaining: number; cursor: string | null; pool: Photo[]; done: boolean }

/** 轮播队列：顺序/加权多月随机循环播放，自动跳过无预览/坏图，内存与空列表请求数均有严格上限。 */
export class SlideDeck {
  private upcoming: Photo[] = [];
  private history: Slide[] = [];
  private historyPos = -1;
  private singlePage: Photo[] | null = null;
  private cursor: string | null = null;
  private fetchedOnce = false;
  private exhausted = false;
  private initialMonths: { month: string; count: number }[] = [];
  private buckets: MonthBucket[] = [];
  private badIds = new Set<number>();
  private seq = 0;
  private lastId: number | null = null;
  private loading: Promise<void> | null = null;
  private filters: Filters;

  constructor(
    private backend: DeckBackend,
    filters: Filters,
    private shuffle: boolean,
    private pageLimit = PAGE_LIMIT,
    private rng: () => number = Math.random,
  ) {
    // 轮播筛选里没写 tucked 时一律按收起请求，避免截图和证件播上大屏
    this.filters = filters.tucked ? filters : { ...filters, tucked: "hide" };
  }

  get current(): Slide | null { return this.historyPos >= 0 ? (this.history[this.historyPos] ?? null) : null; }
  get historySize(): number { return this.history.length; }
  get bufferSize(): number { return this.upcoming.length; }
  get canPrev(): boolean { return this.historyPos > 0; }

  setShuffle(next: boolean): void {
    if (this.shuffle === next) return;
    this.shuffle = next;
    if (this.historyPos >= 0) this.history.splice(this.historyPos + 1);
    this.upcoming = [];
    this.cursor = null;
    this.exhausted = false;
    this.buckets = [];
    this.initialMonths = [];
    if (this.singlePage) this.refillSinglePage();
    else this.fetchedOnce = false;
  }

  /** 标记读不出来的坏图并从待播缓冲、单页缓存和后续回看队列里移除。 */
  markBad(ids: readonly number[]): void {
    for (const id of ids) this.badIds.add(id);
    this.upcoming = this.upcoming.filter(p => !this.badIds.has(p.id));
    if (this.singlePage) {
      this.singlePage = this.singlePage.filter(p => !this.badIds.has(p.id));
      if (!this.singlePage.length) this.exhausted = true;
    }
    for (const b of this.buckets) {
      if (b.pool.length) b.pool = b.pool.filter(p => !this.badIds.has(p.id));
      if (b.done) b.remaining = b.pool.length;
    }
    if (this.historyPos + 1 < this.history.length) {
      this.history = [
        ...this.history.slice(0, this.historyPos + 1),
        ...this.history.slice(this.historyPos + 1).filter(s => s.photos.every(p => !this.badIds.has(p.id))),
      ];
    }
  }

  private valid(items: Photo[]): Photo[] {
    return items.filter(p => !!slidePhotoUrl(p) && !this.badIds.has(p.id));
  }

  private pushChunk(items: Photo[]): number {
    const clean = this.valid(items);
    if (!clean.length) return 0;
    const list = this.shuffle ? fisherYates(clean, this.rng) : clean;
    if (this.shuffle && list.length > 1 && this.lastId !== null && list[0]!.id === this.lastId) {
      const swap = 1 + Math.floor(this.rng() * (list.length - 1));
      [list[0], list[swap]] = [list[swap]!, list[0]!];
    }
    this.upcoming.push(...list);
    return list.length;
  }

  private refillSinglePage(): void {
    if (!this.singlePage?.length) { this.exhausted = true; return; }
    if (!this.pushChunk(this.singlePage)) this.exhausted = true;
  }

  private resetBuckets(): void {
    this.buckets = this.initialMonths
      .filter(m => m.count > 0)
      .map(m => ({ month: m.month, remaining: m.count, cursor: null, pool: [], done: false }));
  }

  /** 大库随机：按各月剩余张数加权从多个月份混抽一批，同一轮内不重复、各月占比贴近真实分布。 */
  private async fetchBucketBatch(signal?: AbortSignal): Promise<void> {
    const batchSize = this.history.length === 0 ? 12 : 24;
    let resetUsed = false;
    for (let attempt = 0; attempt < 4; attempt++) {
      if (signal?.aborted) return;
      let total = this.buckets.reduce((s, b) => s + b.remaining, 0);
      if (total <= 0) {
        if (resetUsed || !this.initialMonths.length) { this.exhausted = true; return; }
        this.resetBuckets();
        resetUsed = true;
        total = this.buckets.reduce((s, b) => s + b.remaining, 0);
        if (total <= 0) { this.exhausted = true; return; }
      }
      const need = new Map<MonthBucket, number>();
      const rem = this.buckets.map(b => b.remaining);
      const draws = Math.min(batchSize, total);
      let left = total;
      for (let d = 0; d < draws && left > 0; d++) {
        let r = this.rng() * left;
        let idx = rem.length - 1;
        for (let i = 0; i < rem.length; i++) {
          if (rem[i]! <= 0) continue;
          r -= rem[i]!;
          if (r < 0) { idx = i; break; }
        }
        const b = this.buckets[idx]!;
        rem[idx] = rem[idx]! - 1;
        left--;
        need.set(b, (need.get(b) ?? 0) + 1);
      }
      const batch: Photo[] = [];
      await Promise.all([...need.entries()].map(async ([b, want]) => {
        while (b.pool.length < want && !b.done) {
          const page = await this.backend.photos(
            { ...this.filters, month: b.month, limit: Math.max(want, 20), ...(b.cursor ? { cursor: b.cursor } : {}) },
            signal,
          );
          b.cursor = page.next_cursor;
          if (!page.next_cursor) b.done = true;
          const got = this.valid(page.photos);
          if (got.length) b.pool.push(...fisherYates(got, this.rng));
          if (!page.photos.length) { b.done = true; break; }
        }
        const take = Math.min(want, b.pool.length);
        if (take > 0) batch.push(...b.pool.splice(0, take));
        b.remaining = b.done ? b.pool.length : Math.max(b.pool.length, b.remaining - take);
      }));
      if (batch.length > 0) { this.pushChunk(batch); return; }
    }
    this.exhausted = true;
  }

  private async fetchChunk(signal?: AbortSignal): Promise<void> {
    if (this.exhausted || signal?.aborted) return;
    if (this.singlePage) { this.refillSinglePage(); return; }
    if (!this.fetchedOnce) {
      if (this.shuffle && this.backend.timeline && !this.filters.similar_to && !this.filters.semantic) {
        try {
          const { sort: _sort, ...rest } = this.filters;
          const tl = await this.backend.timeline(rest, signal);
          if (tl.months.length === 0) { this.fetchedOnce = true; this.singlePage = []; this.exhausted = true; return; }
          if (tl.months.length > 1 && tl.total > this.pageLimit) {
            this.fetchedOnce = true;
            this.initialMonths = tl.months.filter(m => m.count > 0);
            this.resetBuckets();
            await this.fetchBucketBatch(signal);
            return;
          }
        } catch (err) {
          if (signal?.aborted) throw err;
          // 时间线失败时退回普通分页
        }
      }
      const page = await this.backend.photos({ ...this.filters, limit: this.pageLimit }, signal);
      this.fetchedOnce = true;
      if (!page.next_cursor) { this.singlePage = this.valid(page.photos); this.refillSinglePage(); return; }
      this.cursor = page.next_cursor;
      this.pushChunk(page.photos);
      return;
    }
    if (this.initialMonths.length > 0) { await this.fetchBucketBatch(signal); return; }
    const hadCursor = !!this.cursor;
    const page = await this.backend.photos(
      { ...this.filters, limit: this.pageLimit, ...(this.cursor ? { cursor: this.cursor } : {}) },
      signal,
    );
    this.cursor = page.next_cursor;
    const added = this.pushChunk(page.photos);
    if (!hadCursor && !page.next_cursor) {
      this.singlePage = this.valid(page.photos);
      if (!added) this.exhausted = true;
    }
  }

  isSingleSlideLibrary(landscape: boolean): boolean {
    if (!this.singlePage) return false;
    return this.singlePage.length === 1
      || (this.singlePage.length === 2 && landscape && isPortraitPhoto(this.singlePage[0]!) && isPortraitPhoto(this.singlePage[1]!));
  }

  private async ensureBuffer(minPhotos: number, signal?: AbortSignal): Promise<void> {
    let emptyFetches = 0;
    while (this.upcoming.length < minPhotos && !this.exhausted && !signal?.aborted) {
      const before = this.upcoming.length;
      if (!this.loading) this.loading = this.fetchChunk(signal).finally(() => { this.loading = null; });
      await this.loading;
      if (this.upcoming.length === before) {
        if (++emptyFetches >= 2) { this.exhausted = true; break; }
      } else {
        emptyFetches = 0;
      }
      if (this.singlePage && this.singlePage.length <= 1) break;
    }
  }

  private take(offset: number, landscape: boolean): { photos: Photo[]; consumed: number } | null {
    const first = this.upcoming[offset];
    if (!first) return null;
    const second = this.upcoming[offset + 1];
    if (landscape && second && second.id !== first.id && isPortraitPhoto(first) && isPortraitPhoto(second)) {
      return { photos: [first, second], consumed: 2 };
    }
    return { photos: [first], consumed: 1 };
  }

  /** 预览接下来的 count 张画面（不推进指针），供预加载后面两张使用。 */
  async peek(count: number, landscape: boolean, signal?: AbortSignal): Promise<Slide[]> {
    const out: Slide[] = [];
    for (let h = this.historyPos + 1; out.length < count && h < this.history.length; h++) out.push(this.history[h]!);
    if (out.length >= count || this.isSingleSlideLibrary(landscape)) return out;
    await this.ensureBuffer((count - out.length) * 2 + 2, signal);
    for (let offset = 0; out.length < count;) {
      const taken = this.take(offset, landscape);
      if (!taken) break;
      out.push({ key: `peek:${offset}:${taken.photos.map(p => p.id).join("-")}`, photos: taken.photos });
      offset += taken.consumed;
    }
    return out;
  }

  async next(landscape: boolean, signal?: AbortSignal): Promise<Slide | null> {
    if (this.historyPos + 1 < this.history.length) return this.history[++this.historyPos]!;
    if (this.history.length > 0 && this.isSingleSlideLibrary(landscape)) return this.current;
    await this.ensureBuffer(6, signal);
    const taken = this.take(0, landscape);
    if (!taken) return this.exhausted ? null : this.current;
    this.upcoming.splice(0, taken.consumed);
    this.lastId = taken.photos.at(-1)!.id;
    const slide: Slide = { key: `${++this.seq}:${taken.photos.map(p => p.id).join("-")}`, photos: taken.photos };
    this.history.push(slide);
    if (this.history.length > MAX_HISTORY) this.history.shift();
    this.historyPos = this.history.length - 1;
    return slide;
  }

  prev(): Slide | null {
    if (this.historyPos <= 0) return this.current;
    return this.history[--this.historyPos]!;
  }
}

export interface PreloadHandle { promise: Promise<boolean>; dispose(): void }
export type ImageLoader = (url: string) => PreloadHandle;

function browserImageLoader(url: string): PreloadHandle {
  const img = new Image();
  img.decoding = "async";
  let settled = false;
  let finish: (ok: boolean) => void = () => {};
  const promise = new Promise<boolean>(resolve => {
    finish = ok => {
      if (settled) return;
      settled = true;
      img.onload = img.onerror = null;
      resolve(ok);
    };
    img.onload = () => {
      if (typeof img.decode === "function") void img.decode().then(() => finish(true), () => finish(true));
      else finish(true);
    };
    img.onerror = () => finish(false);
  });
  img.src = url;
  return {
    promise,
    dispose() {
      img.onload = img.onerror = null;
      img.src = "";
      finish(false);
    },
  };
}

interface CacheEntry { status: "loading" | "ready" | "error"; handle: PreloadHandle }

/** 仅保留当前与后面两张画面的图片预加载缓存，用完的立即释放。 */
export class SlidePreloader {
  private entries = new Map<string, CacheEntry>();
  constructor(private load: ImageLoader = browserImageLoader) {}
  get size(): number { return this.entries.size; }

  private ensure(url: string): CacheEntry {
    const existing = this.entries.get(url);
    if (existing) return existing;
    const entry: CacheEntry = { status: "loading", handle: this.load(url) };
    this.entries.set(url, entry);
    void entry.handle.promise.then(ok => {
      if (this.entries.get(url) === entry) entry.status = ok ? "ready" : "error";
    });
    return entry;
  }

  sync(keepUrls: string[], preloadUrls: string[]): void {
    const keep = new Set([...keepUrls, ...preloadUrls]);
    for (const [url, entry] of this.entries) {
      if (!keep.has(url)) { entry.handle.dispose(); this.entries.delete(url); }
    }
    for (const url of preloadUrls) this.ensure(url);
  }

  private urls(slide: Slide): string[] {
    return slide.photos.map(slidePhotoUrl).filter((u): u is string => !!u);
  }

  isSlideReady(slide: Slide): boolean {
    return this.urls(slide).every(u => this.entries.get(u)?.status === "ready");
  }

  hasError(slide: Slide): boolean {
    return this.urls(slide).some(u => this.entries.get(u)?.status === "error");
  }

  failedPhotoIds(slide: Slide): number[] {
    return slide.photos
      .filter(p => { const u = slidePhotoUrl(p); return !u || this.entries.get(u)?.status === "error"; })
      .map(p => p.id);
  }

  retry(slide: Slide): void {
    for (const u of this.urls(slide)) {
      const old = this.entries.get(u);
      if (old?.status === "error") { old.handle.dispose(); this.entries.delete(u); }
      this.ensure(u);
    }
  }

  async waitForSlide(slide: Slide): Promise<boolean> {
    const list = this.urls(slide);
    return !list.length || (await Promise.all(list.map(u => this.ensure(u).handle.promise))).every(Boolean);
  }

  disposeAll(): void {
    for (const entry of this.entries.values()) entry.handle.dispose();
    this.entries.clear();
  }
}
