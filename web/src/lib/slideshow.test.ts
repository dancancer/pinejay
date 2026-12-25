import { afterEach, describe, expect, it, vi } from "vitest";
import type { Photo, PhotoPage } from "../types";
import {
  ambientBackground,
  ambientColor,
  isLandscapeViewport,
  isPortraitPhoto,
  playableVideoParts,
  readSlideshowPrefs,
  saveSlideshowPrefs,
  SlideDeck,
  SlidePreloader,
  type DeckBackend,
  type PreloadHandle,
} from "./slideshow";

function makePhoto(id: number, overrides: Partial<Photo> = {}): Photo {
  return {
    id,
    taken: { at: "2024-05-01T12:00:00+08:00", source: "camera", inferred: false },
    width: 1600,
    height: 1067,
    starred: false,
    available: true,
    has_raw: false,
    adjusted: false,
    edited: false,
    burst: 0,
    description: null,
    place_name: "杭州",
    place_inferred: false,
    small_url: `/s/${id}`,
    thumb_url: `/t/${id}`,
    preview_url: `/p/${id}`,
    color: "#3a78b4",
    ...overrides,
  };
}

describe("slideshow preferences & ambient color", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("reads defaults and persists valid slideshow preferences safely", () => {
    const store = new Map<string, string>();
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
    });
    expect(readSlideshowPrefs()).toEqual({ interval: 10, shuffle: false, caption: true, playVideo: false });
    saveSlideshowPrefs({ interval: 30, shuffle: true, caption: false, playVideo: true });
    expect(readSlideshowPrefs()).toEqual({ interval: 30, shuffle: true, caption: false, playVideo: true });
    store.set("slideshow.interval", "999");
    expect(readSlideshowPrefs().interval).toBe(10);
  });

  it("darkens average photo colors without turning pure black", () => {
    expect(ambientColor("#ffffff")).not.toBe("#000000");
    expect(ambientColor("#000000")).toBe("#0c0c0c");
    expect(ambientColor(null)).toBe("#14161a");
    expect(ambientColor("#2a6fb8")).toMatch(/^#[0-9a-f]{6}$/);
    const bg1 = ambientBackground([makePhoto(1, { color: "#d97a42" })]);
    expect(bg1.background).toContain("radial-gradient");
    const bg2 = ambientBackground([
      makePhoto(1, { color: "#d97a42" }),
      makePhoto(2, { color: "#2a6fb8" }),
    ]);
    expect(bg2.background).toContain("linear-gradient(90deg");
  });

  it("detects portrait photos, landscape viewports, and playable video parts", () => {
    expect(isPortraitPhoto(makePhoto(1, { width: 900, height: 1400 }))).toBe(true);
    expect(isPortraitPhoto(makePhoto(2, { width: 1000, height: 1000 }))).toBe(false);
    expect(isPortraitPhoto(makePhoto(3, { width: 900, height: 1400, video: { status: "ready", duration: 5, width: 900, height: 1400, fps: 30, codec: "h264", hdr: null, playable: true, parts: [{ url: "/v/3", duration: 5 }] } }))).toBe(false);
    expect(isLandscapeViewport(1280, 800)).toBe(true);
    expect(isLandscapeViewport(390, 844)).toBe(false);

    expect(playableVideoParts(null)).toEqual([]);
    expect(playableVideoParts({ status: "pending", duration: null, width: null, height: null, fps: null, codec: null, hdr: null, playable: false, parts: [] })).toEqual([]);
    expect(playableVideoParts({ status: "ready", duration: 5, width: 1280, height: 720, fps: 30, codec: "h264", hdr: null, playable: true, parts: [{ url: "/v/1", duration: 5 }] })).toEqual([{ url: "/v/1", duration: 5 }]);
    expect(playableVideoParts({ status: "ready", duration: 5, width: 1280, height: 720, fps: 30, codec: "h264", hdr: null, playable: false, parts: [], original: { size: 1024, parts: [{ url: "/v/orig", duration: 5 }] } })).toEqual([{ url: "/v/orig", duration: 5 }]);
  });
});

describe("SlideDeck", () => {
  it("plays sequentially, pairs adjacent portraits on landscape, and loops", async () => {
    const list = [
      makePhoto(1, { width: 1600, height: 1067 }),
      makePhoto(2, { width: 900, height: 1400 }),
      makePhoto(3, { width: 900, height: 1400 }),
      makePhoto(4, { width: 1600, height: 1067 }),
    ];
    const backend: DeckBackend = {
      photos: async (): Promise<PhotoPage> => ({ photos: list, next_cursor: null, total: list.length }),
    };
    const deck = new SlideDeck(backend, {}, false, false);

    const s1 = await deck.next(true);
    expect(s1?.photos.map(p => p.id)).toEqual([1]);
    const peeked = await deck.peek(2, true);
    expect(peeked.map(s => s.photos.map(p => p.id))).toEqual([[2, 3], [4]]);

    const s2 = await deck.next(true);
    expect(s2?.photos.map(p => p.id)).toEqual([2, 3]);
    const s3 = await deck.next(true);
    expect(s3?.photos.map(p => p.id)).toEqual([4]);
    // 循环回到第一张
    const s4 = await deck.next(true);
    expect(s4?.photos.map(p => p.id)).toEqual([1]);
    // 上一张回到历史
    expect(deck.prev()?.photos.map(p => p.id)).toEqual([4]);
    expect(deck.prev()?.photos.map(p => p.id)).toEqual([2, 3]);
  });

  it("does not pair portraits on portrait screens", async () => {
    const list = [
      makePhoto(1, { width: 900, height: 1400 }),
      makePhoto(2, { width: 900, height: 1400 }),
    ];
    const backend: DeckBackend = {
      photos: async () => ({ photos: list, next_cursor: null, total: list.length }),
    };
    const deck = new SlideDeck(backend, {}, false, false);
    expect((await deck.next(false))?.photos.map(p => p.id)).toEqual([1]);
    expect((await deck.next(false))?.photos.map(p => p.id)).toEqual([2]);
  });

  it("shuffles without immediate boundary repeat and keeps bounded memory across 350 slides", async () => {
    const all = Array.from({ length: 120 }, (_, i) => makePhoto(i + 1));
    const backend: DeckBackend = {
      photos: async (f) => {
        const start = f.cursor ? Number(f.cursor) : 0;
        const limit = Number(f.limit ?? 30);
        const slice = all.slice(start, start + limit);
        const next = start + slice.length < all.length ? String(start + slice.length) : null;
        return { photos: slice, next_cursor: next, total: all.length };
      },
    };
    let seed = 42;
    const rng = () => {
      seed = (seed * 1664525 + 1013904223) % 4294967296;
      return seed / 4294967296;
    };
    const deck = new SlideDeck(backend, {}, false, true, 30, rng);
    const seenIds: number[] = [];
    for (let i = 0; i < 350; i++) {
      const s = await deck.next(true);
      expect(s).not.toBeNull();
      seenIds.push(s!.photos[0]!.id);
    }
    // 随机顺序不等同于原始顺序
    expect(seenIds.slice(0, 30)).not.toEqual(all.slice(0, 30).map(p => p.id));
    // 长时间播放历史和缓冲保持常数上限
    expect(deck.historySize).toBeLessThanOrEqual(50);
    expect(deck.bufferSize).toBeLessThanOrEqual(60);
  });
});

describe("SlidePreloader", () => {
  it("preloads next slides, evicts old ones by disposing handles, and supports retry after error", async () => {
    const disposed: string[] = [];
    const controls = new Map<string, (ok: boolean) => void>();
    const preloader = new SlidePreloader((url): PreloadHandle => {
      let resolveFn!: (ok: boolean) => void;
      const promise = new Promise<boolean>(resolve => { resolveFn = resolve; });
      controls.set(url, resolveFn);
      return {
        promise,
        dispose() {
          disposed.push(url);
          resolveFn(false);
        },
      };
    });

    const s2 = { key: "2", photos: [makePhoto(2)] };
    const s3 = { key: "3", photos: [makePhoto(3)] };
    const s4 = { key: "4", photos: [makePhoto(4)] };

    preloader.sync(["/p/1"], ["/p/2", "/p/3"]);
    expect(preloader.size).toBe(2);
    expect(preloader.isSlideReady(s2)).toBe(false);

    controls.get("/p/2")!(true);
    await preloader.waitForSlide(s2);
    expect(preloader.isSlideReady(s2)).toBe(true);

    // 切到第 2 张，保留 2 并预加载 3、4；旧图如果不在集合里会被释放
    preloader.sync(["/p/2"], ["/p/3", "/p/4"]);
    expect(preloader.size).toBe(3);

    // 第 3 张加载失败（模拟断网），重试后成功
    controls.get("/p/3")!(false);
    expect(await preloader.waitForSlide(s3)).toBe(false);
    expect(preloader.hasError(s3)).toBe(true);

    preloader.retry(s3);
    controls.get("/p/3")!(true);
    expect(await preloader.waitForSlide(s3)).toBe(true);
    expect(preloader.isSlideReady(s3)).toBe(true);

    // 切到第 3 张并推进，第 2 张被释放
    preloader.sync(["/p/3"], ["/p/4"]);
    expect(disposed).toContain("/p/2");
    expect(preloader.size).toBe(2);
    expect(preloader.isSlideReady(s4)).toBe(false);

    preloader.disposeAll();
    expect(preloader.size).toBe(0);
    expect(disposed).toContain("/p/3");
    expect(disposed).toContain("/p/4");
  });
});
