import { readFileSync } from "node:fs";
import { feature } from "topojson-client";
import { expect, test } from "vitest";
import topo from "world-atlas/land-10m.json";
import cities from "../assets/cities.json";
import { LAND, PLACES, SEA } from "./spots";
import { mend, unroll } from "./world";

test("跨过 180 度的接着数，不跳回去", () => {
  expect(unroll([[179, 0], [-179, 0], [-179, 5], [179, 5], [179, 0]])).toEqual([[179, 0], [181, 0], [181, 5], [179, 5], [179, 0]]);
  expect(unroll([[1, 1], [2, 1], [2, 2], [1, 1]])).toEqual([[1, 1], [2, 1], [2, 2], [1, 1]]);
});

test("附带的陆地数据修过后没有横贯全图的线", () => {
  const world = mend(feature(topo as never, (topo as never as { objects: { land: never } }).objects.land) as never);
  const rings = world.features.flatMap(f => (f.geometry as { coordinates: number[][][][] }).coordinates.flat());
  expect(rings.length).toBeGreaterThan(1000);
  // 只有南极洲沿极点合上的那一段例外
  expect(rings.filter(r => r.some((p, i) => i && Math.abs(p[0]! - r[i - 1]![0]!) > 180 && p[1]! > -90))).toEqual([]);
  expect(rings.every(r => r[0]![0] === r.at(-1)![0] && r[0]![1] === r.at(-1)![1])).toBe(true);
});

test("里海是水，不会被填成陆地", () => {
  const world = mend(feature(topo as never, (topo as never as { objects: { land: never } }).objects.land) as never);
  const span = (r: number[][]) => [Math.min(...r.map(p => p[0]!)), Math.max(...r.map(p => p[0]!))] as const;
  const lakes = world.features.flatMap(f => (f.geometry as { coordinates: number[][][][] }).coordinates).filter(p => p.length > 1);
  expect(lakes.length).toBeGreaterThan(0);
  for (const [outer, ...holes] of lakes) for (const h of holes) {
    expect(span(h)[0]).toBeGreaterThanOrEqual(span(outer!)[0]);
    expect(span(h)[1]).toBeLessThanOrEqual(span(outer!)[1]);
  }
});

test("底图只有整片陆地和城市名，不带国界和国名", () => {
  expect(Object.keys((topo as never as { objects: object }).objects)).toEqual(["land"]);
  const source = readFileSync("src/views/MapView.tsx", "utf8") + readFileSync("src/lib/cartoon.ts", "utf8");
  expect(source).not.toMatch(/countries-|borders/);
  expect(source.match(/world-atlas\/[\w-]+/g)).toEqual(["world-atlas/land-10m"]);
  expect(source).not.toMatch(/https?:/);
  const names = new Set((cities as unknown as string[][]).map(c => c[3]));
  for (const n of ["北京", "台北", "香港"]) expect(names).toContain(n);
  for (const n of ["中国", "日本", "辛菲罗波尔", "塞瓦斯托波尔", "耶路撒冷", "斯利那加", "普里什蒂纳"]) expect(names).not.toContain(n); // 国家名和有争议的地方
});

test("动物和风景画在陆地上，海里的画在海里，都避开有争议的地方", () => {
  const world = mend(feature(topo as never, (topo as never as { objects: { land: never } }).objects.land) as never);
  const inside = (x: number, y: number, r: number[][]) => { let hit = false; for (let i = 0, j = r.length - 1; i < r.length; j = i++) { const [ax, ay] = r[i]!, [bx, by] = r[j]!; if (ay! > y !== by! > y && x < ((bx! - ax!) * (y - ay!)) / (by! - ay!) + ax!) hit = !hit; } return hit; };
  const shapes = world.features.flatMap(f => (f.geometry as { coordinates: number[][][][] }).coordinates);
  const onLand = (x: number, y: number) => [-360, 0, 360].some(turn => shapes.some(([outer, ...holes]) => inside(x + turn, y, outer!) && !holes.some(h => inside(x + turn, y, h))));
  const wild = LAND.flatMap(([name, at]) => at.map(([x, y]) => [name, x, y] as const));
  expect([...wild, ...PLACES].filter(([, x, y]) => !onLand(x, y))).toEqual([]);
  expect(SEA.filter(([name, x, y]) => name !== "balloon" && onLand(x, y))).toEqual([]);
  // 西、南、东、北：克什米尔和阿克赛钦、藏南、西撒哈拉、克里米亚、以色列和周边、高加索、科索沃、千岛群岛、马尔维纳斯群岛
  const disputed = [[72, 32, 80.5, 37], [91, 26.5, 97.5, 29.5], [-17.5, 20.5, -8.5, 28], [32, 44, 37, 46.5], [34, 29, 36.5, 34], [39, 40.5, 47, 43.7], [20, 41.8, 21.8, 43.3], [145, 43, 157, 51], [-62, -53, -57, -51]];
  expect([...wild, ...PLACES, ...SEA].filter(([, x, y]) => disputed.some(([w, s, e, n]) => x > w! && x < e! && y > s! && y < n!))).toEqual([]);
});
