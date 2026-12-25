import { expect, test } from "vitest";
import type { Filters, Photo } from "../types";
import { MOBILE_PAGE, PhotoSource, type Backend } from "./source";

const photo = (id: number, month: string): Photo => ({
  id, taken: { at: `${month}-01T10:00:00`, source: "camera", inferred: false }, width: 3, height: 2, starred: false,
  available: true, has_raw: false, adjusted: false, burst: 0, description: null, place_name: null, place_inferred: false,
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
      const list = f.month ? all.filter(p => p.taken.at.startsWith(String(f.month))) : all;
      const from = Number(f.cursor ?? 0), to = from + Number(f.limit);
      return { photos: list.slice(from, to), next_cursor: to < list.length ? String(to) : null, total: from ? undefined : list.length };
    },
  };
  return { all, calls, backend };
}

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
