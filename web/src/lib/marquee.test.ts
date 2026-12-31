import { expect, test } from "vitest";
import { edgeSpeed } from "./marquee";

test("拖到上下边附近才自动滚，越靠外越快，有上限", () => {
  expect(edgeSpeed(400, 50, 900)).toBe(0);
  expect(edgeSpeed(98, 50, 900)).toBe(0);
  expect(edgeSpeed(60, 50, 900)).toBeLessThan(0);
  expect(edgeSpeed(890, 50, 900)).toBeGreaterThan(edgeSpeed(860, 50, 900));
  expect(edgeSpeed(5000, 50, 900)).toBe(26);
  expect(edgeSpeed(-5000, 50, 900)).toBe(-26);
});
