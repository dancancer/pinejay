import { readFileSync } from "node:fs";
import { feature } from "topojson-client";
import { expect, test } from "vitest";
import topo from "world-atlas/land-10m.json";
import cities from "../assets/cities.json";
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
