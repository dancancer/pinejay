import { expect, test } from "vitest";
import type { Filters, Photo } from "../types";
import { duration } from "./size";
import { MOBILE_PAGE, parseOrder, PhotoSource, type Backend } from "./source";

const photo = (id: number, month: string, at = `${month}-01T10:00:00`): Photo => ({
  id, taken: { at, source: "camera", inferred: false }, width: 3, height: 2, starred: false,
  available: true, has_raw: false, adjusted: false, edited: false, burst: 0, description: null, place_name: null, place_inferred: false,
  small_url: `/s/${id}`, thumb_url: `/t/${id}`, preview_url: `/p/${id}`, color: "#667788",
});

function fake(months: Record<string, number>) {
  let id = 0;
  const all = Object.entries(months).flatMap(([m, n]) => Array.from({ length: n }, () => photo(++id, m)));
  const calls: Filters[] = [];
  const backend: Backend = {
    async timeline() {
      const count = new Map<string, number>();
      for (const p of all) { const m = p.taken.at.slice(0, 7); count.set(m, (count.get(m) ?? 0) + 1); }
      return { total: all.length, months: [...count].map(([month, n]) => ({ month, count: n })) };
    },
    async photos(f) {
      calls.push(f);
      const list = f.month || f.year ? all.filter(p => p.taken.at.startsWith(String(f.month ?? f.year))) : all;
      const from = Number(f.cursor ?? 0), to = from + Number(f.limit);
      return { photos: list.slice(from, to), next_cursor: to < list.length ? String(to) : null, total: from ? undefined : list.length };
    },
  };
  return { all, calls, backend };
}

test("零散的年份整年合成一段，照片多的年份仍按月；翻页、直接打开和刷新都接得上", async () => {
  const { all, calls, backend } = fake({ "2024-06": 2, "2024-01": 1, "2023-08": 40, "2023-07": 1, "2022-03": 1 });
  const s = new PhotoSource(backend, { starred: true }, true, 300, true);
  await s.start();
  expect(s.sections.map(x => [x.key, x.count, x.months])).toEqual([["2024-06", 3, ["2024-06", "2024-01"]], ["2023-08", 40, undefined], ["2023-07", 1, undefined], ["2022-03", 1, undefined]]);
  await s.reveal(3, "2024-01");
  expect(calls).toEqual([expect.objectContaining({ starred: true, year: 2024 })]);
  expect(calls[0]!.month).toBeUndefined();
  expect((await s.neighbour(3, 1))?.id).toBe(4);
  await s.refresh(new Set(["2024-06"]));
  expect(s.sections[0]!.photos.map(p => p.id)).toEqual(all.slice(0, 3).map(p => p.id));
});

test("从头翻到尾，跨页跨月都不漏不重，再翻回来", async () => {
  const { all, backend } = fake({ "2024-06": 650, "2024-05": 3, "2024-01": 301 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  await s.more(s.sections[0]!);
  const seen = [1];
  for (let p = await s.neighbour(1, 1); p; p = await s.neighbour(p.id, 1)) seen.push(p.id);
  expect(seen).toEqual(all.map(p => p.id));
  const back: number[] = [];
  for (let p = await s.neighbour(954, -1); p; p = await s.neighbour(p.id, -1)) back.push(p.id);
  expect(back).toEqual(all.map(p => p.id).reverse().slice(1));
});

test("往前翻到还没打开的大月份，落在那个月的最后一张", async () => {
  const { backend } = fake({ "2024-06": 650, "2024-05": 3 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  await s.more(s.sections[1]!);
  expect((await s.neighbour(651, -1))?.id).toBe(650);
});

test("直接打开的照片在没取过的月份里：取到有它为止，前后就接得上", async () => {
  const { backend, calls } = fake({ "2024-06": 5, "2024-01": 900 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  expect(await s.neighbour(400, 1)).toBeNull();
  await s.reveal(400, "2024-01");
  expect((await s.neighbour(400, 1))?.id).toBe(401);
  expect(calls).toHaveLength(1);
  await s.reveal(9999, "2024-01"); // 不在这份列表里：取完这个月就停
  expect(calls).toHaveLength(2);
  await s.reveal(1, "1999-01");
  expect(calls).toHaveLength(2);
});

test("同一段同时只发一个请求", async () => {
  const { backend, calls } = fake({ "2024-06": 10 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  await Promise.all([s.more(s.sections[0]!), s.more(s.sections[0]!), s.more(s.sections[0]!)]);
  expect(calls).toHaveLength(1);
  expect(s.sections[0]!.photos).toHaveLength(10);
});

test("取失败后可以重试，不会当成已取完", async () => {
  const { backend } = fake({ "2024-06": 10 });
  let broken = true;
  const s = new PhotoSource({ ...backend, photos: f => broken ? Promise.reject(new Error("断网")) : backend.photos(f) }, {}, true);
  await s.start();
  await s.more(s.sections[0]!);
  expect(s.sections[0]).toMatchObject({ failed: true, done: false, loading: false });
  broken = false;
  await s.more(s.sections[0]!);
  expect(s.sections[0]).toMatchObject({ failed: false, done: true });
});

test("扫描时刷新：新照片出现，已打开的部分不倒退", async () => {
  const { all, backend } = fake({ "2024-06": 400, "2024-05": 5 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  await s.more(s.sections[0]!); await s.more(s.sections[0]!);
  all.push(photo(9001, "2024-06"));
  await s.refresh(new Set(["2024-06"]));
  expect(s.sections[0]).toMatchObject({ count: 401, done: true });
  expect(s.sections[0]!.photos.at(-1)!.id).toBe(9001);
  expect(s.total).toBe(406);
});

test("星标和移除只影响指定的照片", async () => {
  const { backend } = fake({ "2024-06": 5, "2024-05": 1 });
  const s = new PhotoSource(backend, {}, true);
  await s.start();
  await s.more(s.sections[0]!); await s.more(s.sections[1]!);
  s.patch([2], { starred: true });
  expect(s.sections[0]!.photos.filter(p => p.starred).map(p => p.id)).toEqual([2]);
  s.drop([6]);
  expect(s.sections.map(x => x.key)).toEqual(["2024-06"]);
  expect(s.total).toBe(5);
});

test("看不太像的照片时接在后面，前面的留在原处", async () => {
  const all = Array.from({ length: 1000 }, (_, i) => photo(i + 1, "2024-06")), near = 450;
  const make = async () => {
    const s = new PhotoSource({
      timeline: () => Promise.reject(new Error("用不到")),
      async photos(f) {
        const list = f.loose ? all : all.slice(0, near), from = Number(f.cursor ?? 0), to = from + Number(f.limit);
        return { photos: list.slice(from, to), next_cursor: to < list.length ? String(to) : null, ...(!from && { total: list.length, less_similar: all.length - list.length, less_similar_cursor: f.loose ? null : String(near) }) };
      },
    }, { semantic: "猫" }, false);
    await s.start();
    return s;
  };
  const ids = async (s: PhotoSource) => { while (!s.sections[0]!.done) await s.more(s.sections[0]!); return s.sections[0]!.photos.map(p => p.id); };
  const every = all.map(p => p.id);

  const done = await make();
  expect(await ids(done)).toEqual(every.slice(0, near));
  done.showLessSimilar();
  expect([done.total, done.lessSimilar, done.sections[0]!.photos.length]).toEqual([1000, 0, near]);
  expect(await ids(done)).toEqual(every);
  await done.refresh(new Set([""]));
  expect(done.sections[0]!.photos.map(p => p.id)).toEqual(every);

  // 相近的还没取完、甚至正在取的时候点，也不漏不重
  const early = await make();
  early.showLessSimilar();
  expect(await ids(early)).toEqual(every);
  const busy = await make(), running = busy.more(busy.sections[0]!);
  busy.showLessSimilar();
  await running;
  expect(await ids(busy)).toEqual(every);
});

test("手机端每页取 100 张", async () => {
  const { backend, calls } = fake({ "2024-06": 250 });
  const s = new PhotoSource(backend, {}, true, MOBILE_PAGE);
  await s.start();
  await s.more(s.sections[0]!);
  expect(calls[0]?.limit).toBe(100);
  expect(s.sections[0]!.photos).toHaveLength(100);
  expect(s.sections[0]!.done).toBe(false);
});

function fakeOrdered(items: Photo[]) {
  const timelineCalls: Filters[] = [], photoCalls: Filters[] = [];
  const backend: Backend = {
    async timeline(f) {
      timelineCalls.push(f);
      if ("sort" in f) throw new Error("timeline 不认 sort");
      const count = new Map<string, number>();
      for (const p of items) { const m = p.taken.at.slice(0, 7); count.set(m, (count.get(m) ?? 0) + 1); }
      return { total: items.length, months: [...count].sort(([a], [b]) => b.localeCompare(a)).map(([month, n]) => ({ month, count: n })) };
    },
    async photos(f) {
      photoCalls.push(f);
      const list = (f.month ? items.filter(p => p.taken.at.startsWith(String(f.month))) : [...items]).sort((a, b) =>
        f.sort === "oldest" ? a.taken.at.localeCompare(b.taken.at) || a.id - b.id : b.taken.at.localeCompare(a.taken.at) || b.id - a.id);
      const from = Number(f.cursor ?? 0), to = from + Number(f.limit);
      return { photos: list.slice(from, to), next_cursor: to < list.length ? String(to) : null, total: from ? undefined : list.length };
    },
  };
  return { timelineCalls, photoCalls, backend };
}

function makeTimed(months: Record<string, number>) {
  let id = 0;
  return Object.entries(months).flatMap(([m, n]) => Array.from({ length: n }, (_, i) => {
    const day = String(2 + Math.floor(i / 24)).padStart(2, "0"), hour = String(i % 24).padStart(2, "0");
    return photo(++id, m, `${m}-${day}T${hour}:00:00`);
  }));
}

test("正序跨月翻页：请求时间线去掉 sort，月份倒成正序，前后翻图不漏不重", async () => {
  const all = makeTimed({ "2024-05": 350, "2024-06": 4, "2024-07": 305 });
  const { timelineCalls, photoCalls, backend } = fakeOrdered(all);
  const s = new PhotoSource(backend, { date_from: "2024-05-01", date_to: "2024-07-31", sort: "oldest" }, true);
  await s.start();
  expect(timelineCalls).toEqual([{ date_from: "2024-05-01", date_to: "2024-07-31" }]);
  expect(s.sections.map(x => [x.key, x.count])).toEqual([["2024-05", 350], ["2024-06", 4], ["2024-07", 305]]);
  expect(s.total).toBe(659);

  await s.more(s.sections[0]!);
  const seen = [all[0]!.id];
  for (let p = await s.neighbour(all[0]!.id, 1); p; p = await s.neighbour(p.id, 1)) seen.push(p.id);
  expect(seen).toEqual(all.map(p => p.id));
  expect(photoCalls.every(c => c.sort === "oldest" && typeof c.month === "string")).toBe(true);

  const back: number[] = [];
  for (let p = await s.neighbour(all.at(-1)!.id, -1); p; p = await s.neighbour(p.id, -1)) back.push(p.id);
  expect(back).toEqual(all.map(p => p.id).reverse().slice(1));

  // 正序下从后面月份往前翻到未打开的大月份，落在那个月的最后一张
  const s2 = new PhotoSource(backend, { sort: "oldest" }, true);
  await s2.start();
  await s2.more(s2.sections[1]!);
  expect((await s2.neighbour(s2.sections[1]!.photos[0]!.id, -1))?.id).toBe(all[349]!.id);
});

test("显式传 sort=newest 时请求时间线也去掉 sort，月份保持新的在前", async () => {
  const all = makeTimed({ "2024-05": 2, "2024-06": 3 });
  const { timelineCalls, photoCalls, backend } = fakeOrdered(all);
  const s = new PhotoSource(backend, { album_id: 7, sort: "newest" }, true);
  await s.start();
  expect(timelineCalls).toEqual([{ album_id: 7 }]);
  expect(s.sections.map(x => x.key)).toEqual(["2024-06", "2024-05"]);
  await s.more(s.sections[0]!);
  expect(photoCalls[0]).toMatchObject({ album_id: 7, sort: "newest", month: "2024-06" });
  expect(s.sections[0]!.photos.map(p => p.id)).toEqual([5, 4, 3]);
});

test("正序下扫描原地刷新：新照片和新月份加入后顺序不乱", async () => {
  const all = makeTimed({ "2024-05": 400, "2024-06": 5 });
  const { timelineCalls, backend } = fakeOrdered(all);
  const s = new PhotoSource(backend, { sort: "oldest" }, true);
  await s.start();
  await s.more(s.sections[0]!); await s.more(s.sections[0]!);
  expect(s.sections[0]).toMatchObject({ key: "2024-05", count: 400, done: true });

  const earliest = photo(9001, "2024-05", "2024-05-01T00:00:00");
  const latest = photo(9002, "2024-05", "2024-05-31T23:59:59");
  all.push(latest, earliest, photo(9003, "2024-04", "2024-04-15T10:00:00"), photo(9004, "2024-07", "2024-07-02T10:00:00"));
  await s.refresh(new Set(["2024-05"]));

  expect(timelineCalls).toHaveLength(2);
  expect(s.sections.map(x => x.key)).toEqual(["2024-04", "2024-05", "2024-06", "2024-07"]);
  expect(s.total).toBe(409);
  const may = s.sections[1]!;
  expect(may).toMatchObject({ key: "2024-05", count: 402, done: true });
  expect(may.photos[0]!.id).toBe(9001);
  expect(may.photos.at(-1)!.id).toBe(9002);
  expect(may.photos.map(p => p.id)).toEqual([9001, ...all.filter(p => p.id <= 400).map(p => p.id), 9002]);
});

test("parseOrder 只接受允许的顺序，非法或缺失时按默认处理", () => {
  const trip = ["oldest", "newest"] as const;
  expect(parseOrder(null, trip, "oldest")).toBe("oldest");
  expect(parseOrder("", trip, "oldest")).toBe("oldest");
  expect(parseOrder("oldest", trip, "oldest")).toBe("oldest");
  expect(parseOrder("newest", trip, "oldest")).toBe("newest");
  expect(parseOrder("album", trip, "oldest")).toBe("oldest");
  expect(parseOrder("invalid", trip, "oldest")).toBe("oldest");

  const manual = ["album", "newest", "oldest"] as const;
  expect(parseOrder(null, manual, "album")).toBe("album");
  expect(parseOrder("album", manual, "album")).toBe("album");
  expect(parseOrder("newest", manual, "album")).toBe("newest");
  expect(parseOrder("oldest", manual, "album")).toBe("oldest");
  expect(parseOrder("OLDEST", manual, "album")).toBe("album");

  const auto = ["newest", "oldest"] as const;
  expect(parseOrder(null, auto, "newest")).toBe("newest");
  expect(parseOrder("oldest", auto, "newest")).toBe("oldest");
  expect(parseOrder("album", auto, "newest")).toBe("newest");
});

test("视频时长格式化与 hasVideos 标记", async () => {
  expect(duration(null)).toBe("");
  expect(duration(0.4)).toBe("0:01");
  expect(duration(12)).toBe("0:12");
  expect(duration(75)).toBe("1:15");
  expect(duration(3665)).toBe("1:01:05");

  const s = new PhotoSource({
    async timeline() { return { total: 2, has_videos: true, months: [{ month: "2025-05", count: 2 }] }; },
    async photos() { return { photos: [], next_cursor: null, total: 2, has_videos: true }; },
  }, {}, true);
  await s.start();
  expect(s.hasVideos).toBe(true);
});

test("按年按月看的代表照片：刷新后换成新挑的，不留旧的；取一页可以临时多取", async () => {
  const { backend, calls } = fake({ "2024-06": 700 });
  let round = 0;
  const pick = () => [{ id: ++round, taken_at: "2024-06-01T10:00:00", small_url: null, color: null, video: null }];
  const s = new PhotoSource({ ...backend, timeline: async () => ({ total: 700, months: [{ month: "2024-06", count: 700, photos: pick() }] }) }, {}, true);
  await s.start();
  expect(s.sections[0]!.picks!.map(p => p.id)).toEqual([1]);
  await s.refresh(new Set());
  expect(s.sections[0]!.picks!.map(p => p.id)).toEqual([2]);
  await s.more(s.sections[0]!, 500);
  await s.more(s.sections[0]!);
  expect(calls.map(f => f.limit)).toEqual([500, 300]);
  expect(s.sections[0]!.done).toBe(true);
});
