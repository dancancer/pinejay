import type { FeatureCollection } from "geojson";
import type * as maplibregl from "maplibre-gl";
import { lang } from "../i18n";
import { mend } from "./world";

// 放得越大，标的城市越多：人口（万）至少这么多
const SHOWN = ["step", ["zoom"], 600, 3, 400, 4, 180, 5, 70, 6, 30, 7, 0] as unknown as number;

const css = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const points = (rows: [number, number, Record<string, unknown>][]): FeatureCollection =>
  ({ type: "FeatureCollection", features: rows.map(([x, y, properties]) => ({ type: "Feature", properties, geometry: { type: "Point", coordinates: [x, y] } })) });

// 数据里漏掉，或缩小后会被略去的岛礁，画成小岛补上
const ISLETS: [number, number][] = [[123.47, 25.74], [124.56, 25.92], [119.6, 23.57], [112.34, 16.83], [111.6, 16.5], [114.36, 10.38], [117.76, 15.15], [116.72, 20.7], [112.89, 9.55], [115.53, 9.9], [112.28, 3.97], [114.29, 10.18], [111.92, 8.65], [114.93, 9.55]];

// 插画放在城市点的上方；有争议的地方不放
const PLACES: [string, number, number][] = [
  ["tiantan", 116.39, 39.9], ["greatwall", 106.2, 38.5], ["dayanta", 108.94, 34.27], ["panda", 104.07, 30.67],
  ["huanghelou", 114.27, 30.58], ["xihu", 120.17, 30.25], ["guilin", 110.29, 25.27], ["snowman", 126.65, 45.75],
  ["camel", 94.66, 40.14], ["fuji", 139.75, 35.69], ["tuktuk", 100.5, 13.75], ["koala", 151.21, -33.87],
  ["eiffel", 2.35, 48.86], ["bigben", -0.12, 51.5], ["pyramid", 31.25, 30.05], ["liberty", -74, 40.72]];
const SEA: [string, number, number][] = [
  ["whale", 168, 24], ["sailboat", -42, 32], ["dolphin", -128, 12], ["turtle", 78, -16], ["palm", -152, -14],
  ["balloon", 60, 62], ["plane", -20, 4], ["cloud", 178, -34], ["compass", -108, -42]];

let towns: [number, number, number, string, string][] = [];

/** 城市的小圆点。和名字放在同一层，名字放不下时圆点也不画。 */
function town(m: maplibregl.Map) {
  const c = document.createElement("canvas"); c.width = c.height = 24;
  const g = c.getContext("2d")!;
  g.beginPath(); g.arc(12, 12, 9, 0, 7); g.fillStyle = css("--town"); g.fill(); g.lineWidth = 3; g.strokeStyle = "#fff"; g.stroke();
  const picture = g.getImageData(0, 0, 24, 24);
  if (m.hasImage("town")) m.updateImage("town", picture); else m.addImage("town", picture, { pixelRatio: 2 });
}

/** 图片是一格一格排好的，按格切开给地图用。 */
async function cut(m: maplibregl.Map, url: string, columns: number, names: string[]) {
  const img = new Image(); img.src = url; await img.decode();
  const size = img.naturalWidth / columns, c = document.createElement("canvas"); c.width = c.height = size;
  const g = c.getContext("2d", { willReadFrequently: true })!;
  names.forEach((name, i) => {
    g.clearRect(0, 0, size, size); g.drawImage(img, i % columns * size, Math.floor(i / columns) * size, size, size, 0, 0, size, size);
    m.addImage(name, g.getImageData(0, 0, size, size), { pixelRatio: 2 });
  });
}

/** 城市上有照片圆圈时，插画挪到圆圈左上边站着，不被盖住。 */
function art(m: maplibregl.Map, pins: { lon: number; lat: number }[]) {
  const spots = pins.map(p => m.project([p.lon, p.lat]));
  return points([...PLACES, ...SEA].map(([icon, x, y], i) => {
    const at = m.project([x, y]), taken = spots.some(s => Math.hypot(s.x - at.x, s.y - at.y) < 34);
    return [x, y, { icon, sea: i >= PLACES.length, aside: taken ? [-62, -30] : [0, 0] }];
  }));
}

export function makeRoom(m: maplibregl.Map, pins: { lon: number; lat: number }[]) {
  (m.getSource("art") as maplibregl.GeoJSONSource | undefined)?.setData(art(m, pins));
  const spots = pins.map(p => m.project([p.lon, p.lat]));
  // 圆圈盖住的城市，名字挪到圆圈下面
  (m.getSource("cities") as maplibregl.GeoJSONSource | undefined)?.setData(points(towns.map(([x, y, people, zh, en], order) => {
    const at = m.project([x, y]), spot = spots.find(s => Math.hypot(s.x - at.x, s.y - at.y) < 26);
    return [x, y, { name: lang === "zh" ? zh : en, people, order, below: spot ? [0, 2.5] : [0, 0.5] }];
  })));
}

/** 卡通底图：陆地、岛礁、城市名和插画。不画任何边界，也不写国家名。都随程序自带，看地图不会向任何网站发请求。 */
export async function draw(m: maplibregl.Map) {
  const [{ feature }, { default: topo }, { default: cities }, { default: places }, { default: sea }] = await Promise.all([
    import("topojson-client"), import("world-atlas/land-10m.json"), import("../assets/cities.json"), import("../assets/map-places.webp"), import("../assets/map-sea.webp")]);
  towns = cities as unknown as typeof towns;
  const land = mend(feature(topo as never, (topo as unknown as { objects: { land: never } }).objects.land) as unknown as FeatureCollection);
  await Promise.all([cut(m, places, 4, PLACES.map(p => p[0])), cut(m, sea, 3, SEA.map(p => p[0]))]);

  m.addSource("land", { type: "geojson", data: land, tolerance: 0.7 });
  m.addSource("islets", { type: "geojson", data: points(ISLETS.map(([x, y]) => [x, y, {}])) });
  town(m);
  m.addSource("cities", { type: "geojson", data: points([]) });
  m.addSource("art", { type: "geojson", data: art(m, []) });

  const round = { "line-join": "round", "line-cap": "round" } as const;
  m.addLayer({ id: "shallow", type: "line", source: "land", layout: round, paint: { "line-color": css("--shallow"), "line-width": ["interpolate", ["linear"], ["zoom"], 1, 7, 6, 26] } });
  m.addLayer({ id: "foam", type: "line", source: "land", layout: round, paint: { "line-color": css("--foam"), "line-width": ["interpolate", ["linear"], ["zoom"], 1, 3.5, 6, 13] } });
  m.addLayer({ id: "land", type: "fill", source: "land", paint: { "fill-color": css("--land") } });
  m.addLayer({ id: "coast", type: "line", source: "land", layout: round, paint: { "line-color": css("--coast"), "line-width": ["interpolate", ["linear"], ["zoom"], 1, 1.2, 6, 3] } });
  m.addLayer({ id: "islets", type: "circle", source: "islets", minzoom: 1.5, paint: { "circle-color": css("--land"), "circle-stroke-color": css("--coast"), "circle-radius": ["interpolate", ["linear"], ["zoom"], 3, 1, 8, 5], "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 3, 0.8, 8, 2.5] } });
  m.addLayer({ id: "sea-art", type: "symbol", source: "art", filter: ["get", "sea"], maxzoom: 5.5, layout: { "icon-image": ["get", "icon"], "icon-size": ["interpolate", ["linear"], ["zoom"], 1, 0.3, 5, 0.75] } });
  m.addLayer({ id: "names", type: "symbol", source: "cities", minzoom: 2, filter: [">=", ["get", "people"], SHOWN],
    layout: { "icon-image": "town", "icon-size": ["interpolate", ["linear"], ["zoom"], 3, 0.6, 8, 1], "icon-padding": 1, "text-field": ["get", "name"], "text-font": ["PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", "sans-serif"], "text-size": ["interpolate", ["linear"], ["zoom"], 3, 12, 8, 16], "text-anchor": "top", "text-offset": ["get", "below"], "symbol-sort-key": ["get", "order"], "text-padding": 6 },
    paint: { "text-color": css("--name"), "text-halo-color": css("--land"), "text-halo-width": 2 } });
  m.addLayer({ id: "place-art", type: "symbol", source: "art", filter: ["!", ["get", "sea"]], layout: { "icon-image": ["get", "icon"], "icon-anchor": "bottom", "icon-size": ["interpolate", ["linear"], ["zoom"], 1, 0.3, 4, 0.5, 7, 0.85], "icon-offset": ["get", "aside"], "icon-padding": 0, "icon-overlap": "cooperative" } });
}

const COLORS: Record<string, [string, string][]> = {
  sea: [["background-color", "--sea"]], shallow: [["line-color", "--shallow"]], foam: [["line-color", "--foam"]], land: [["fill-color", "--land"]], coast: [["line-color", "--coast"]],
  islets: [["circle-color", "--land"], ["circle-stroke-color", "--coast"]], names: [["text-color", "--name"], ["text-halo-color", "--land"]] };

export function recolor(m: maplibregl.Map) {
  if (m.hasImage("town")) town(m);
  for (const [layer, paints] of Object.entries(COLORS)) if (m.getLayer(layer)) for (const [key, name] of paints) m.setPaintProperty(layer, key as never, css(name) as never);
}
