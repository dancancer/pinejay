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
  slidePhotoUrl,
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

function makeRng(seed = 42): () => number {
  let s = seed;
  return () => {
    s = (s * 1664525 + 1013904223) % 4294967296;
    return s / 4294967296;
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
    const deck = new SlideDeck(backend, {}, false);

    const s1 = await deck.next(true);
    expect(s1?.photos.map(p => p.id)).toEqual([1]);
    const peeked = await deck.peek(2, true);
    expect(peeked.map(s => s.photos.map(p => p.id))).toEqual([[2, 3], [4]]);

    expect((await deck.next(true))?.photos.map(p => p.id)).toEqual([2, 3]);
    expect((await deck.next(true))?.photos.map(p => p.id)).toEqual([4]);
    expect((await deck.next(true))?.photos.map(p => p.id)).toEqual([1]);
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
    const deck = new SlideDeck(backend, {}, false);
    expect((await deck.next(false))?.photos.map(p => p.id)).toEqual([1]);
    expect((await deck.next(false))?.photos.map(p => p.id)).toEqual([2]);
  });

  it("stops cleanly with bounded requests when a multi-page list becomes empty mid-playback", async () => {
    let emptied = false;
    let calls = 0;
    const firstPage = Array.from({ length: 10 }, (_, i) => makePhoto(i + 1));
    const backend: DeckBackend = {
      photos: async (f) => {
        calls++;
        if (emptied) return { photos: [], next_cursor: null, total: 0 };
        if (!f.cursor) return { photos: firstPage, next_cursor: "p2", total: 20 };
        return { photos: [], next_cursor: null, total: 10 };
      },
    };
    const deck = new SlideDeck(backend, {}, false, 10);
    // 播前 5 张后列表变空（缓冲里剩 5 张 < minPhotos 6）
    for (let i = 0; i < 5; i++) expect(await deck.next(true)).not.toBeNull();
    emptied = true;
    const beforeCalls = calls;
    const remaining: number[] = [];
    for (let i = 0; i < 10; i++) {
      const s = await deck.next(true);
      if (!s) break;
      remaining.push(s.photos[0]!.id);
    }
    expect(remaining).toEqual([6, 7, 8, 9, 10]);
    expect(await deck.next(true)).toBeNull();
    // 列表变空后最多拉取 2 次即终止，绝不死循环
    expect(calls - beforeCalls).toBeLessThanOrEqual(2);
  });

  it("filters photos without preview URLs and removes marked bad photos without looping", async () => {
    const list = [
      makePhoto(1, { preview_url: null, thumb_url: null, small_url: null }),
      makePhoto(2),
      makePhoto(3),
    ];
    const backend: DeckBackend = {
      photos: async () => ({ photos: list, next_cursor: null, total: list.length }),
    };
    const deck = new SlideDeck(backend, {}, false);
    expect((await deck.peek(1, true))[0]?.photos.map(p => p.id)).toEqual([2]);
    deck.markBad([2]);
    expect((await deck.next(true))?.photos.map(p => p.id)).toEqual([3]);
    deck.markBad([3]);
    expect(await deck.peek(1, true)).toEqual([]);
    expect(await deck.next(true)).toBeNull();
  });

  it("samples 30k photos proportionally across months in shuffle mode with no duplicates in a round", async () => {
    // 50 个月共 30,000 张（各月张数不等，其中 2023-06 占 600 张即真实占比 2.0%）
    const months = Array.from({ length: 50 }, (_, idx) => {
      const y = 2020 + Math.floor(idx / 12);
      const m = String((idx % 12) + 1).padStart(2, "0");
      const month = `${y}-${m}`;
      const count = month === "2023-06" ? 600 : (idx % 2 === 0 ? 1000 : 200);
      return { month, count };
    });
    // 调整最后一个月使总张数严格为 30,000
    const diff = 30000 - months.reduce((s, x) => s + x.count, 0);
    months[months.length - 1]!.count += diff;
    const targetMonth = "2023-06";
    expect(months.some(m => m.month === targetMonth && m.count === 600)).toBe(true);
    expect(months.reduce((s, x) => s + x.count, 0)).toBe(30000);

    const makeBackend = (): DeckBackend => ({
      timeline: async () => ({ total: 30000, months }),
      photos: async (f) => {
        const month = String(f.month ?? "");
        const mIdx = months.findIndex(x => x.month === month);
        const start = f.cursor ? Number(f.cursor) : 0;
        const limit = Number(f.limit ?? 20);
        const count = mIdx >= 0 ? months[mIdx]!.count : 0;
        const end = Math.min(count, start + limit);
        const photos: Photo[] = [];
        for (let i = start; i < end; i++) {
          photos.push(makePhoto(mIdx * 1000 + i + 1, { taken: { at: `${month}-15T12:00:00+08:00`, source: "camera", inferred: false } }));
        }
        return { photos, next_cursor: end < count ? String(end) : null, total: count };
      },
    });

    // 跨 10 组种子各取前 100 张（覆盖文件夹/相册/搜索等非按月视图），2024-06 占比应接近 2.0%
    let targetHits = 0;
    const totalDrawn = 10 * 100;
    for (let run = 0; run < 10; run++) {
      const deck = new SlideDeck(makeBackend(), { folder_id: 1, include_subfolders: true, sort: "name" }, true, 200, makeRng(100 + run));
      const seen = new Set<number>();
      for (let i = 0; i < 100; i++) {
        const s = await deck.next(true);
        expect(s).not.toBeNull();
        const p = s!.photos[0]!;
        expect(seen.has(p.id), "前 100 张内不应出现重复照片").toBe(false);
        seen.add(p.id);
        if (p.taken.at.startsWith(targetMonth)) targetHits++;
      }
      expect(deck.historySize).toBeLessThanOrEqual(50);
    }
    const share = targetHits / totalDrawn;
    expect(share).toBeGreaterThanOrEqual(0.01);
    expect(share).toBeLessThanOrEqual(0.035);

    // 验证一整轮（多月合计 360 张 > pageLimit 200）内所有照片恰好各出现一次，无重复
    const smallMonths = [
      { month: "2024-01", count: 120 },
      { month: "2024-02", count: 120 },
      { month: "2024-03", count: 120 },
    ];
    const fullRoundBackend: DeckBackend = {
      timeline: async () => ({ total: 360, months: smallMonths }),
      photos: async (f) => {
        const month = String(f.month ?? "");
        const mIdx = smallMonths.findIndex(x => x.month === month);
        const start = f.cursor ? Number(f.cursor) : 0;
        const limit = Number(f.limit ?? 20);
        const end = Math.min(120, start + limit);
        const photos: Photo[] = [];
        for (let i = start; i < end; i++) {
          photos.push(makePhoto(mIdx * 1000 + i + 1, { taken: { at: `${month}-10T12:00:00+08:00`, source: "camera", inferred: false } }));
        }
        return { photos, next_cursor: end < 120 ? String(end) : null, total: 120 };
      },
    };
    const roundDeck = new SlideDeck(fullRoundBackend, { album_id: 5, sort: "album" }, true, 200, makeRng(7));
    const roundIds = new Set<number>();
    for (let i = 0; i < 360; i++) {
      const s = await roundDeck.next(true);
      expect(s).not.toBeNull();
      roundIds.add(s!.photos[0]!.id);
    }
    expect(roundIds.size).toBe(360);
  });

  it("shuffles cursor fallback cleanly and keeps bounded memory across 350 slides", async () => {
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
    const deck = new SlideDeck(backend, { similar_to: 1 }, true, 30, makeRng(42));
    const seenIds: number[] = [];
    for (let i = 0; i < 350; i++) {
      const s = await deck.next(true);
      expect(s).not.toBeNull();
      seenIds.push(s!.photos[0]!.id);
    }
    expect(seenIds.slice(0, 30)).not.toEqual(all.slice(0, 30).map(p => p.id));
    expect(deck.historySize).toBeLessThanOrEqual(50);
    expect(deck.bufferSize).toBeLessThanOrEqual(60);
  });

  it("sends tucked=hide by default for photos and timeline requests, and preserves explicit tucked", async () => {
    const seenPhotos: Record<string, unknown>[] = [];
    const seenTimeline: Record<string, unknown>[] = [];
    const backend: DeckBackend = {
      timeline: async (f) => {
        seenTimeline.push({ ...f });
        return { total: 40, months: [{ month: "2024-01", count: 20 }, { month: "2024-02", count: 20 }] };
      },
      photos: async (f) => {
        seenPhotos.push({ ...f });
        return { photos: [makePhoto(1)], next_cursor: null, total: 1 };
      },
    };
    const folderDeck = new SlideDeck(backend, { folder_id: 1, q: "上海" }, true, 10);
    await folderDeck.next(true);
    expect(seenTimeline[0]?.tucked).toBe("hide");
    expect(seenPhotos[0]?.tucked).toBe("hide");

    const explicitDeck = new SlideDeck(backend, { folder_id: 1, tucked: "only" }, false, 10);
    await explicitDeck.next(true);
    expect(seenPhotos.at(-1)?.tucked).toBe("only");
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

    preloader.sync(["/p/2"], ["/p/3", "/p/4"]);
    expect(preloader.size).toBe(3);

    controls.get("/p/3")!(false);
    expect(await preloader.waitForSlide(s3)).toBe(false);
    expect(preloader.hasError(s3)).toBe(true);
    expect(preloader.failedPhotoIds(s3)).toEqual([3]);

    preloader.retry(s3);
    controls.get("/p/3")!(true);
    expect(await preloader.waitForSlide(s3)).toBe(true);
    expect(preloader.isSlideReady(s3)).toBe(true);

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

describe("4K 屏幕上的放映", () => {
  afterEach(() => vi.unstubAllGlobals());
  it("屏幕够细才用 4K 那档，没有时用 1600 那档", () => {
    const p = makePhoto(1, { large_url: "/l/1" });
    expect(slidePhotoUrl(p)).toBe("/p/1");
    vi.stubGlobal("screen", { width: 1920, height: 1080 });
    vi.stubGlobal("devicePixelRatio", 2);
    expect(slidePhotoUrl(p)).toBe("/l/1");
    expect(slidePhotoUrl(makePhoto(2))).toBe("/p/2");
    vi.stubGlobal("devicePixelRatio", 0.75);
    expect(slidePhotoUrl(p)).toBe("/p/1");
  });
});
