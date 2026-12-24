import type { FeatureCollection, Position } from "geojson";

/**
 * 跨过 180 度经线的陆地（俄罗斯东端、南极洲）在原始数据里从 180 直接跳到 -180，照画会拉出横贯全图的一条。
 * 把经度接着往下数（181、182……），地图会自己绕回来。
 */
export function unroll(ring: Position[]): Position[] {
  const out: Position[] = [];
  let shift = 0;
  ring.forEach((p, i) => {
    if (i) { const jump = p[0]! - ring[i - 1]![0]!; if (jump > 180) shift -= 360; else if (jump < -180) shift += 360; }
    out.push([p[0]! + shift, p[1]!]);
  });
  const a = out[0]!, b = out.at(-1)!;
  if (Math.abs(b[0]! - a[0]!) > 180) { const pole = a[1]! < 0 ? -90 : 90; out.push([b[0]!, pole], [a[0]!, pole], a); } // 绕了极点一圈，从极点那边合上
  return out;
}

const flat = (ring: Position[]) => ring.every(p => p[1] === ring[0]![1]);

/** 外圈接着数经度时可能整个挪了一圈，里面的湖（里海）要跟着挪，不然会被当成陆地填上。 */
function follow([outer, ...holes]: Position[][]): Position[][] {
  if (!outer) return [];
  const west = outer.reduce((least, p) => Math.min(least, p[0]!), Infinity);
  return [outer, ...holes.map(h => { const shift = Math.ceil((west - Math.min(...h.map(p => p[0]!))) / 360) * 360; return shift ? h.map(p => [p[0]! + shift, p[1]!]) : h; })];
}

export function mend(world: FeatureCollection): FeatureCollection {
  return { ...world, features: world.features.map(f => {
    const g = f.geometry, polygons = g.type === "Polygon" ? [g.coordinates] : g.type === "MultiPolygon" ? g.coordinates : [];
    return { ...f, geometry: { type: "MultiPolygon", coordinates: polygons.map(p => follow(p.filter(r => !flat(r)).map(unroll))).filter(p => p.length) } };
  }) };
}
