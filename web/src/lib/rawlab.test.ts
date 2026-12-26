import { expect, test } from "vitest";
import { rawlabLink } from "./rawlab";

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
