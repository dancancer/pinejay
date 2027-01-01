import { expect, test } from "vitest";
import { clamp, DOUBLE_SCALE, FIT, fitBox, MAX_SCALE, MIN_SCALE, needsLarge, pan, pinch, toggleZoom, zoomAt, type Bounds } from "./zoom";

const full: Bounds = { view: { width: 1000, height: 800 }, image: { width: 1000, height: 800 } };
const portrait: Bounds = { view: { width: 1000, height: 800 }, image: { width: 400, height: 800 } };

test("fitBox 按比例放进窗口，零或负尺寸返回 0", () => {
  expect(fitBox({ width: 1000, height: 800 }, { width: 2000, height: 1000 })).toEqual({ width: 1000, height: 500 });
  expect(fitBox({ width: 1000, height: 800 }, { width: 600, height: 1200 })).toEqual({ width: 400, height: 800 });
  expect(fitBox({ width: 0, height: 800 }, { width: 1000, height: 1000 })).toEqual({ width: 0, height: 0 });
});

test("clamp 限制倍率在 1~6 倍，缩回 1 倍自动居中", () => {
  expect(clamp({ scale: 0.5, x: 100, y: -50 }, full)).toEqual(FIT);
  expect(clamp({ scale: 1, x: 100, y: -50 }, full)).toEqual(FIT);
  expect(clamp({ scale: 10, x: 9999, y: -9999 }, full)).toEqual({ scale: MAX_SCALE, x: 2500, y: -2000 });
  expect(clamp({ scale: Number.NaN, x: Number.NaN, y: 10 }, full)).toEqual(FIT);
});

test("缩放后不超过画面边界：竖图放大 2 倍时横向仍居中，3 倍后才可左右拖", () => {
  expect(clamp({ scale: 2, x: 200, y: 600 }, portrait)).toEqual({ scale: 2, x: 0, y: 400 });
  expect(clamp({ scale: 3, x: 200, y: -900 }, portrait)).toEqual({ scale: 3, x: 100, y: -800 });
});

test("以点击处为中心放大时，该点对应的画面位置保持不动", () => {
  const point = { x: 250, y: 200 };
  const z = zoomAt(FIT, 2, full, point);
  expect(z).toEqual({ scale: 2, x: 250, y: 200 });
  // 继续在同一处放大到 4 倍，该点依然贴在 (250, 200)
  const z2 = zoomAt(z, 4, full, point);
  const cx = full.view.width / 2, cy = full.view.height / 2;
  const ux = (point.x - cx - z.x) / z.scale, uy = (point.y - cy - z.y) / z.scale;
  expect(z2.x + ux * z2.scale + cx).toBeCloseTo(point.x, 6);
  expect(z2.y + uy * z2.scale + cy).toBeCloseTo(point.y, 6);
});

test("以角落为中心放大时不会把黑边拉进窗口", () => {
  const z = zoomAt(FIT, 2, full, { x: 0, y: 0 });
  expect(z).toEqual({ scale: 2, x: 500, y: 400 });
  expect(zoomAt(z, 0.2, full, { x: 0, y: 0 })).toEqual(FIT);
  expect(zoomAt(FIT, 9, full)).toEqual({ scale: MAX_SCALE, x: 0, y: 0 });
});

test("拖动不能超出边界，1 倍时不移动", () => {
  expect(pan(FIT, 100, 100, full)).toEqual(FIT);
  const z = zoomAt(FIT, 2, full);
  expect(pan(z, 300, -200, full)).toEqual({ scale: 2, x: 300, y: -200 });
  expect(pan(z, 900, -900, full)).toEqual({ scale: 2, x: 500, y: -400 });
});

test("toggleZoom 在 1 倍和 2.5 倍之间切换", () => {
  const z = toggleZoom(FIT, full, { x: 300, y: 300 });
  expect(z.scale).toBe(DOUBLE_SCALE);
  expect(z.x).toBeCloseTo(300, 6);
  expect(z.y).toBeCloseTo(150, 6);
  expect(toggleZoom(z, full, { x: 300, y: 300 })).toEqual(FIT);
  expect(toggleZoom({ scale: MIN_SCALE + 0.2, x: 0, y: 0 }, full)).toEqual(FIT);
});

test("双指捏合同时处理缩放和中点移动", () => {
  const z = pinch(FIT, [{ x: 150, y: 200 }, { x: 350, y: 200 }], [{ x: 50, y: 200 }, { x: 450, y: 200 }], full);
  expect(z).toEqual({ scale: 2, x: 250, y: 200 });
  const moved = pinch(z, [{ x: 200, y: 200 }, { x: 400, y: 200 }], [{ x: 240, y: 180 }, { x: 440, y: 180 }], full);
  expect(moved).toEqual({ scale: 2, x: 290, y: 180 });
  const shrunk = pinch(z, [{ x: 100, y: 200 }, { x: 500, y: 200 }], [{ x: 290, y: 200 }, { x: 310, y: 200 }], full);
  expect(shrunk).toEqual(FIT);
});

test("屏幕点数超过 1600 那档时才要 4K 那档", () => {
  const screen4k = { width: 1920, height: 1080 };
  expect(needsLarge(screen4k, 1.5, 1, 2)).toBe(true);
  expect(needsLarge({ width: 1440, height: 900 }, 1.5, 1, 1)).toBe(false);
  // 手机上平时不用，双指放大后才去取
  expect(needsLarge({ width: 390, height: 800 }, 1.5, 1, 3)).toBe(false);
  expect(needsLarge({ width: 390, height: 800 }, 1.5, 2.5, 3)).toBe(true);
  expect(needsLarge({ width: 0, height: 0 }, 1.5, 1, 2)).toBe(false);
});
