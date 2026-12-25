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

export interface Slide {
  key: string;
  photos: Photo[];
}

export interface DeckBackend {
  photos(f: Filters, signal?: AbortSignal): Promise<PhotoPage>;
  timeline?(f: Filters, signal?: AbortSignal): Promise<{ months: { month: string; count: number }[] }>;
}

const PREF_INTERVAL = "slideshow.interval";
const PREF_SHUFFLE = "slideshow.shuffle";
const PREF_CAPTION = "slideshow.caption";
const PREF_VIDEO = "slideshow.video";

export function readSlideshowPrefs(): SlideshowPrefs {
  const rawInterval = Number(readStorage(PREF_INTERVAL));
  const interval: SlideshowInterval = (SLIDESHOW_INTERVALS as readonly number[]).includes(rawInterval)
    ? (rawInterval as SlideshowInterval)
    : 10;
  return {
    interval,
    shuffle: readStorage(PREF_SHUFFLE) === "1",
    caption: readStorage(PREF_CAPTION) !== "0",
    playVideo: readStorage(PREF_VIDEO) === "1",
  };
}

export function saveSlideshowPrefs(patch: Partial<SlideshowPrefs>): void {
  if (patch.interval !== undefined) writeStorage(PREF_INTERVAL, String(patch.interval));
  if (patch.shuffle !== undefined) writeStorage(PREF_SHUFFLE, patch.shuffle ? "1" : "0");
  if (patch.caption !== undefined) writeStorage(PREF_CAPTION, patch.caption ? "1" : "0");
  if (patch.playVideo !== undefined) writeStorage(PREF_VIDEO, patch.playVideo ? "1" : "0");
}

function parseHex(hex: string | null | undefined): [number, number, number] | null {
  if (!hex) return null;
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return null;
  const raw = m[1]!.length === 3 ? m[1]!.split("").map(c => c + c).join("") : m[1]!;
  const n = parseInt(raw, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function toHex(r: number, g: number, b: number): string {
  const ch = (v: number) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0");
  return `#${ch(r)}${ch(g)}${ch(b)}`;
}

/** 把照片平均色压暗为低亮度环境底色，避免纯黑死板边且保证前景白字高对比度。 */
export function ambientColor(hex: string | null | undefined, factor = 0.2): string {
  const parsed = parseHex(hex);
  if (!parsed) return "#14161a";
  const [r, g, b] = parsed.map(v => Math.max(12, Math.min(54, Math.round(v * factor + 6))));
  return toHex(r!, g!, b!);
}

export function ambientBackground(photos: Photo[]): { color: string; background: string } {
  if (photos.length >= 2) {
    const c1 = ambientColor(photos[0]?.color, 0.22);
    const c2 = ambientColor(photos[1]?.color, 0.22);
    const p1 = parseHex(c1)!, p2 = parseHex(c2)!;
    const mid = toHex((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2, (p1[2] + p2[2]) / 2);
    return { color: mid, background: `linear-gradient(90deg, ${c1} 0%, ${c2} 100%)` };
  }
  const inner = ambientColor(photos[0]?.color, 0.24);
  const edge = ambientColor(photos[0]?.color, 0.11);
  return { color: inner, background: `radial-gradient(ellipse at center, ${inner} 0%, ${edge} 100%)` };
}

export function isPortraitPhoto(p: Photo): boolean {
  return !p.video && !!p.width && !!p.height && p.height > p.width * 1.05;
}

export function isLandscapeViewport(width: number, height: number): boolean {
  return width > height * 1.15;
}

export function slidePhotoUrl(p: Photo): string | null {
  return p.preview_url ?? p.thumb_url ?? p.small_url ?? null;
}

export function playableVideoParts(video: Photo["video"]): VideoPart[] {
  if (!video) return [];
  const state = video.status ?? (video.codec ? "ready" : "pending");
  if (state !== "ready") return [];
  if (video.playable && video.parts.length > 0) return video.parts;
  if (video.original && video.original.parts.length > 0) return video.original.parts;
  return [];
}

/** 请求进入原生全屏；iPhone 浏览器或无用户手势时静默失败，界面自动以铺满视口方式工作。 */
export function enterFullscreen(): void {
  try {
    const el = document.documentElement as HTMLElement & { webkitRequestFullscreen?: () => Promise<void> | void };
    if (document.fullscreenElement) return;
    if (typeof el.requestFullscreen === "function") {
      void Promise.resolve(el.requestFullscreen()).catch(() => {});
    } else if (typeof el.webkitRequestFullscreen === "function") {
      void Promise.resolve(el.webkitRequestFullscreen()).catch(() => {});
    }
  } catch {
    // 不支持全屏时安静回落到铺满页面
  }
}

export function exitFullscreen(): void {
  try {
    const doc = document as Document & { webkitExitFullscreen?: () => Promise<void> | void; webkitFullscreenElement?: Element | null };
    if (doc.fullscreenElement && typeof doc.exitFullscreen === "function") {
      void Promise.resolve(doc.exitFullscreen()).catch(() => {});
    } else if (doc.webkitFullscreenElement && typeof doc.webkitExitFullscreen === "function") {
      void Promise.resolve(doc.webkitExitFullscreen()).catch(() => {});
    }
  } catch {
    // 忽略退出全屏异常
  }
}

export function fisherYates<T>(items: readonly T[], rng: () => number = Math.random): T[] {
  const out = items.slice();
  for (let i = out.length - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    const tmp = out[i]!;
    out[i] = out[j]!;
    out[j] = tmp;
  }
  return out;
}

const MAX_HISTORY = 50;
const PAGE_LIMIT = 200;

/**
 * 轮播播放队列：支持顺序与随机循环播放，并把内存占用限制在常数级（仅保留当前页待播项与最近 50 条回看历史）。
 */
export class SlideDeck {
  private upcoming: Photo[] = [];
  private history: Slide[] = [];
  private historyPos = -1;
  private singlePage: Photo[] | null = null;
  private cursor: string | null = null;
  private fetchedOnce = false;
  private monthOrder: string[] = [];
  private monthPos = 0;
  private monthCursor: string | null = null;
  private usingMonths = false;
  private seq = 0;
  private lastId: number | null = null;
  private loading: Promise<void> | null = null;

  constructor(
    private backend: DeckBackend,
    private filters: Filters,
    private byMonth: boolean,
    private shuffle: boolean,
    private pageLimit = PAGE_LIMIT,
    private rng: () => number = Math.random,
  ) {}

  get current(): Slide | null {
    return this.historyPos >= 0 ? (this.history[this.historyPos] ?? null) : null;
  }

  get historySize(): number {
    return this.history.length;
  }

  get bufferSize(): number {
    return this.upcoming.length;
  }

  get canPrev(): boolean {
    return this.historyPos > 0;
  }

  setShuffle(next: boolean): void {
    if (this.shuffle === next) return;
    this.shuffle = next;
    // 保留当前正在看的画面，只重排后续待播队列
    if (this.historyPos >= 0 && this.historyPos < this.history.length - 1) {
      this.history.splice(this.historyPos + 1);
    }
    this.upcoming = [];
    this.cursor = null;
    this.monthOrder = [];
    this.monthPos = 0;
    this.monthCursor = null;
    this.usingMonths = false;
    if (this.singlePage) {
      this.refillFromSinglePage();
    } else {
      this.fetchedOnce = false;
    }
  }

  private refillFromSinglePage(): void {
    if (!this.singlePage || this.singlePage.length === 0) return;
    let next = this.shuffle ? fisherYates(this.singlePage, this.rng) : this.singlePage.slice();
    if (this.shuffle && next.length > 1 && this.lastId !== null && next[0]!.id === this.lastId) {
      // 随机新一轮开头与上一轮结尾撞车时换一张开头
      const swap = 1 + Math.floor(this.rng() * (next.length - 1));
      [next[0], next[swap]] = [next[swap]!, next[0]!];
    }
    this.upcoming.push(...next);
  }

  private async fetchChunk(signal?: AbortSignal): Promise<void> {
    if (this.singlePage) {
      this.refillFromSinglePage();
      return;
    }
    // 首次拉取先拿一页：总数不超过一页时直接记住完整列表，后续循环零额外请求
    if (!this.fetchedOnce) {
      const page = await this.backend.photos({ ...this.filters, limit: this.pageLimit }, signal);
      this.fetchedOnce = true;
      if (!page.next_cursor) {
        this.singlePage = page.photos;
        this.refillFromSinglePage();
        return;
      }
      if (this.shuffle && this.byMonth && this.backend.timeline) {
        try {
          const { sort: _sort, ...rest } = this.filters;
          const tl = await this.backend.timeline(rest, signal);
          if (tl.months.length > 1) {
            this.usingMonths = true;
            this.monthOrder = fisherYates(tl.months.map(m => m.month), this.rng);
            this.monthPos = 0;
            this.monthCursor = null;
            await this.fetchNextMonthChunk(signal);
            return;
          }
        } catch {
          // 时间线失败时直接用已取到的第一页继续
        }
      }
      this.cursor = page.next_cursor;
      const items = this.shuffle ? fisherYates(page.photos, this.rng) : page.photos;
      this.upcoming.push(...items);
      return;
    }

    if (this.usingMonths) {
      await this.fetchNextMonthChunk(signal);
      return;
    }

    const page = await this.backend.photos(
      { ...this.filters, limit: this.pageLimit, ...(this.cursor ? { cursor: this.cursor } : {}) },
      signal,
    );
    this.cursor = page.next_cursor;
    const items = this.shuffle ? fisherYates(page.photos, this.rng) : page.photos;
    this.upcoming.push(...items);
  }

  private async fetchNextMonthChunk(signal?: AbortSignal): Promise<void> {
    for (let tries = 0; tries < this.monthOrder.length + 1; tries++) {
      if (this.monthPos >= this.monthOrder.length) {
        this.monthOrder = fisherYates(this.monthOrder, this.rng);
        this.monthPos = 0;
        this.monthCursor = null;
      }
      const month = this.monthOrder[this.monthPos];
      if (!month) return;
      const page = await this.backend.photos(
        { ...this.filters, month, limit: this.pageLimit, ...(this.monthCursor ? { cursor: this.monthCursor } : {}) },
        signal,
      );
      if (page.next_cursor) {
        this.monthCursor = page.next_cursor;
      } else {
        this.monthCursor = null;
        this.monthPos++;
      }
      if (page.photos.length > 0) {
        this.upcoming.push(...(this.shuffle ? fisherYates(page.photos, this.rng) : page.photos));
        return;
      }
    }
  }

  async ensureBuffer(minPhotos = 6, signal?: AbortSignal): Promise<void> {
    if (this.singlePage && this.singlePage.length === 0) return;
    if (this.singlePage && this.singlePage.length === 1 && this.history.length > 0) return;
    while (this.upcoming.length < minPhotos) {
      if (!this.loading) {
        this.loading = this.fetchChunk(signal).finally(() => { this.loading = null; });
      }
      await this.loading;
      if (this.singlePage && this.singlePage.length <= 1) break;
      if (this.upcoming.length === 0) break;
    }
  }

  private takeFromUpcoming(offset: number, landscape: boolean): { photos: Photo[]; consumed: number } | null {
    const first = this.upcoming[offset];
    if (!first) return null;
    const second = this.upcoming[offset + 1];
    if (landscape && second && second.id !== first.id && isPortraitPhoto(first) && isPortraitPhoto(second)) {
      return { photos: [first, second], consumed: 2 };
    }
    return { photos: [first], consumed: 1 };
  }

  /** 是否只有 1 张（或刚好 1 对竖图）覆盖了整个列表，无需原地重复淡入淡出。 */
  isSingleSlideLibrary(landscape: boolean): boolean {
    if (!this.singlePage) return false;
    if (this.singlePage.length <= 1) return true;
    if (this.singlePage.length === 2 && landscape && isPortraitPhoto(this.singlePage[0]!) && isPortraitPhoto(this.singlePage[1]!)) {
      return true;
    }
    return false;
  }

  /** 预览接下来的 count 张画面（不推进指针），供预加载后面两张使用。 */
  async peek(count: number, landscape: boolean, signal?: AbortSignal): Promise<Slide[]> {
    const out: Slide[] = [];
    let h = this.historyPos + 1;
    while (out.length < count && h < this.history.length) {
      out.push(this.history[h]!);
      h++;
    }
    if (out.length >= count || this.isSingleSlideLibrary(landscape)) return out;
    await this.ensureBuffer((count - out.length) * 2 + 2, signal);
    let offset = 0;
    while (out.length < count) {
      const taken = this.takeFromUpcoming(offset, landscape);
      if (!taken) break;
      out.push({ key: `peek:${offset}:${taken.photos.map(p => p.id).join("-")}`, photos: taken.photos });
      offset += taken.consumed;
    }
    return out;
  }

  /** 前进到下一张（首次调用时取第一张）。 */
  async next(landscape: boolean, signal?: AbortSignal): Promise<Slide | null> {
    if (this.historyPos + 1 < this.history.length) {
      this.historyPos++;
      return this.history[this.historyPos]!;
    }
    if (this.history.length > 0 && this.isSingleSlideLibrary(landscape)) {
      return this.current;
    }
    await this.ensureBuffer(6, signal);
    const taken = this.takeFromUpcoming(0, landscape);
    if (!taken) return this.current;
    this.upcoming.splice(0, taken.consumed);
    this.lastId = taken.photos[taken.photos.length - 1]!.id;
    const slide: Slide = { key: `${++this.seq}:${taken.photos.map(p => p.id).join("-")}`, photos: taken.photos };
    this.history.push(slide);
    if (this.history.length > MAX_HISTORY) {
      this.history.shift();
    }
    this.historyPos = this.history.length - 1;
    return slide;
  }

  prev(): Slide | null {
    if (this.historyPos <= 0) return this.current;
    this.historyPos--;
    return this.history[this.historyPos]!;
  }
}

export interface PreloadHandle {
  promise: Promise<boolean>;
  dispose(): void;
}

export type ImageLoader = (url: string) => PreloadHandle;

function browserImageLoader(url: string): PreloadHandle {
  const img = new Image();
  img.decoding = "async";
  let settled = false;
  let finish: (ok: boolean) => void = () => {};
  const promise = new Promise<boolean>(resolve => {
    finish = (ok: boolean) => {
      if (settled) return;
      settled = true;
      img.onload = null;
      img.onerror = null;
      resolve(ok);
    };
    img.onload = () => {
      if (typeof img.decode === "function") {
        void img.decode().then(() => finish(true), () => finish(true));
      } else {
        finish(true);
      }
    };
    img.onerror = () => finish(false);
  });
  img.src = url;
  return {
    promise,
    dispose() {
      img.onload = null;
      img.onerror = null;
      // 清空 src 立即释放浏览器解码缓存，避免长时间播放内存增长
      img.src = "";
      finish(false);
    },
  };
}

interface CacheEntry {
  status: "loading" | "ready" | "error";
  handle: PreloadHandle;
}

/** 仅保留当前与后面两张画面的图片预加载缓存，用完的立即释放。 */
export class SlidePreloader {
  private entries = new Map<string, CacheEntry>();

  constructor(private load: ImageLoader = browserImageLoader) {}

  get size(): number {
    return this.entries.size;
  }

  private ensureUrl(url: string): CacheEntry {
    const existing = this.entries.get(url);
    if (existing) return existing;
    const handle = this.load(url);
    const entry: CacheEntry = { status: "loading", handle };
    this.entries.set(url, entry);
    void handle.promise.then(ok => {
      if (this.entries.get(url) === entry) {
        entry.status = ok ? "ready" : "error";
      }
    });
    return entry;
  }

  /** 同步保留集合与预加载集合：移出不再需要的图片并释放内存，预加载后面两张。 */
  sync(keepUrls: string[], preloadUrls: string[]): void {
    const keep = new Set<string>([...keepUrls, ...preloadUrls]);
    for (const [url, entry] of this.entries) {
      if (!keep.has(url)) {
        entry.handle.dispose();
        this.entries.delete(url);
      }
    }
    for (const url of preloadUrls) {
      this.ensureUrl(url);
    }
  }

  isSlideReady(slide: Slide): boolean {
    const urls = slide.photos.map(slidePhotoUrl).filter((u): u is string => !!u);
    if (urls.length === 0) return true;
    return urls.every(url => this.entries.get(url)?.status === "ready");
  }

  hasError(slide: Slide): boolean {
    return slide.photos.some(p => {
      const u = slidePhotoUrl(p);
      return !!u && this.entries.get(u)?.status === "error";
    });
  }

  retry(slide: Slide): void {
    for (const p of slide.photos) {
      const u = slidePhotoUrl(p);
      if (!u) continue;
      const old = this.entries.get(u);
      if (old && old.status === "error") {
        old.handle.dispose();
        this.entries.delete(u);
      }
      this.ensureUrl(u);
    }
  }

  async waitForSlide(slide: Slide): Promise<boolean> {
    const urls = slide.photos.map(slidePhotoUrl).filter((u): u is string => !!u);
    if (urls.length === 0) return true;
    const results = await Promise.all(urls.map(u => this.ensureUrl(u).handle.promise));
    return results.every(Boolean);
  }

  disposeAll(): void {
    for (const entry of this.entries.values()) {
      entry.handle.dispose();
    }
    this.entries.clear();
  }
}
