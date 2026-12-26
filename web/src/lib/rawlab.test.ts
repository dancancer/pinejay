import { expect, test } from "vitest";
import { canOpenRawlab, rawlabLink } from "./rawlab";

const library = "0123456789abcdef0123456789abcdef";
const prefix = `rawlab://pinejay/open?library=${library}&photos=`;

test("只发送图库和照片编号，按选择顺序去重", () => {
  expect(rawlabLink(library, [12])).toBe(prefix + "12");
  expect(rawlabLink(library, [34, 12, 34, 56])).toBe(prefix + "34,12,56");
});

test("整条拒绝无效编号和超量选择", () => {
  expect(rawlabLink(library + "&host=other", [1])).toBeNull();
  for (const invalid of [0, -1, 1.5, NaN, Infinity, 2 ** 53])
    expect(rawlabLink(library, [12, invalid])).toBeNull();
  const ids = Array.from({ length: 500 }, (_, i) => i + 1);
  expect(rawlabLink(library, [])).toBeNull();
  expect(rawlabLink(library, ids)).toBe(prefix + ids.join(","));
  expect(rawlabLink(library, [...ids, 501])).toBeNull();
});

test("Mac 浏览器可用，iPad 桌面模式、手机和其他电脑不可用", () => {
  expect(canOpenRawlab({ platform: "MacIntel", maxTouchPoints: 0 })).toBe(true);
  expect(canOpenRawlab({ platform: "MacIntel", maxTouchPoints: 5 })).toBe(false);
  for (const platform of ["iPhone", "iPad", "Linux armv8l", "Win32"])
    expect(canOpenRawlab({ platform, maxTouchPoints: 0 })).toBe(false);
});
