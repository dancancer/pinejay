/** 看大图时的缩放和平移，全部是纯计算。状态只有 { scale, x, y }，平移以窗口中心为原点。 */
export interface Zoom { scale: number; x: number; y: number }
export interface Box { width: number; height: number }
export interface Point { x: number; y: number }
export interface Bounds { view: Box; image: Box }

export const MIN_SCALE = 1;
export const MAX_SCALE = 6;
export const DOUBLE_SCALE = 2.5;
export const FIT: Zoom = { scale: 1, x: 0, y: 0 };

const zero = (n: number) => Math.abs(n) < 1e-6 ? 0 : n;
const bound = (v: number, limit: number) => zero(Math.max(-limit, Math.min(limit, v)));

/** 图片按比例放进窗口后的显示尺寸（1 倍时）。 */
export function fitBox(view: Box, natural: Box): Box {
  if (view.width <= 0 || view.height <= 0 || natural.width <= 0 || natural.height <= 0) return { width: 0, height: 0 };
  const s = Math.min(view.width / natural.width, view.height / natural.height);
  return { width: natural.width * s, height: natural.height * s };
}

const PREVIEW_EDGE = 1600;
/** 1600 那档摊到屏幕上要放大才够时，才去取 4K 那档。 */
export function needsLarge(view: Box, ratio: number, scale: number, dpr: number): boolean {
  const b = fitBox(view, { width: ratio, height: 1 });
  return Math.max(b.width, b.height) * scale * dpr > PREVIEW_EDGE * 1.05;
}

/** 限制倍率和位置在边界内；缩回 1 倍时自动居中。 */
export function clamp(z: Zoom, b: Bounds): Zoom {
  const scale = Number.isFinite(z.scale) ? Math.max(MIN_SCALE, Math.min(MAX_SCALE, z.scale)) : MIN_SCALE;
  if (scale <= MIN_SCALE) return FIT;
  const maxX = Math.max(0, (b.image.width * scale - b.view.width) / 2);
  const maxY = Math.max(0, (b.image.height * scale - b.view.height) / 2);
  const x = Number.isFinite(z.x) ? bound(z.x, maxX) : 0;
  const y = Number.isFinite(z.y) ? bound(z.y, maxY) : 0;
  return { scale, x, y };
}

/** 以窗口内某一点为中心缩放到目标倍率；不传点时以窗口中心缩放。 */
export function zoomAt(z: Zoom, nextScale: number, b: Bounds, point?: Point): Zoom {
  const cur = clamp(z, b);
  const scale = Number.isFinite(nextScale) ? Math.max(MIN_SCALE, Math.min(MAX_SCALE, nextScale)) : MIN_SCALE;
  if (scale <= MIN_SCALE) return FIT;
  const fx = point ? point.x - b.view.width / 2 : 0;
  const fy = point ? point.y - b.view.height / 2 : 0;
  const ratio = scale / cur.scale;
  return clamp({ scale, x: fx - (fx - cur.x) * ratio, y: fy - (fy - cur.y) * ratio }, b);
}

/** 拖动一段距离，不能拖出边界。 */
export function pan(z: Zoom, dx: number, dy: number, b: Bounds): Zoom {
  const cur = clamp(z, b);
  if (cur.scale <= MIN_SCALE) return FIT;
  return clamp({ scale: cur.scale, x: cur.x + dx, y: cur.y + dy }, b);
}

/** 双击或点放大按钮：未放大时以该点为中心放到 2.5 倍，已放大时回到适合窗口。 */
export function toggleZoom(z: Zoom, b: Bounds, point?: Point): Zoom {
  return z.scale > MIN_SCALE ? FIT : zoomAt(z, DOUBLE_SCALE, b, point);
}

/** 双指捏合：按两指间距缩放，同时跟随两指中点平移。 */
export function pinch(z: Zoom, from: readonly [Point, Point], to: readonly [Point, Point], b: Bounds): Zoom {
  const d0 = Math.hypot(from[1].x - from[0].x, from[1].y - from[0].y);
  const d1 = Math.hypot(to[1].x - to[0].x, to[1].y - to[0].y);
  const m0 = { x: (from[0].x + from[1].x) / 2, y: (from[0].y + from[1].y) / 2 };
  const m1 = { x: (to[0].x + to[1].x) / 2, y: (to[0].y + to[1].y) / 2 };
  if (d0 <= 0) return pan(z, m1.x - m0.x, m1.y - m0.y, b);
  const cur = clamp(z, b);
  const scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, cur.scale * (d1 / d0)));
  if (scale <= MIN_SCALE) return FIT;
  const cx = b.view.width / 2, cy = b.view.height / 2;
  const ratio = scale / cur.scale;
  return clamp({ scale, x: (m1.x - cx) - (m0.x - cx - cur.x) * ratio, y: (m1.y - cy) - (m0.y - cy - cur.y) * ratio }, b);
}
