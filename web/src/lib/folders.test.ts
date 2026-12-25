import { expect, test } from "vitest";
import { isInsideOrSame, moveVerdict, subpathOf } from "./folders";

test("POSIX 路径下只接受严格子目录并去掉多余斜杠", () => {
  expect(subpathOf("/Users/a/Photos", "/Users/a/Photos/2024/raw")).toBe("2024/raw");
  expect(subpathOf("/Users/a/Photos/", "/Users/a/Photos/2024/")).toBe("2024");
  expect(subpathOf("/", "/Photos/tmp")).toBe("Photos/tmp");
  expect(subpathOf("/Users/a/Photos", "/Users/a/Photos")).toBeNull();
  expect(subpathOf("/Users/a/Photos", "/Users/a/Photos2/sub")).toBeNull();
  expect(subpathOf("/Users/a/Photos", "/Users/a/Other")).toBeNull();
  expect(subpathOf("/Users/a/Photos", "/Users/a/Photos/../Other")).toBeNull();
  expect(subpathOf("/Users/a/Photos", "2024/raw")).toBeNull();
});

test("Windows 盘符与 UNC 路径同样识别子目录并拒绝越界", () => {
  expect(subpathOf("D:\\Photos", "D:\\Photos\\2024\\tmp\\")).toBe("2024/tmp");
  expect(subpathOf("D:\\Photos", "d:\\photos\\2024\\Raw")).toBe("2024/Raw");
  expect(subpathOf("D:\\", "D:\\2024\\sub")).toBe("2024/sub");
  expect(subpathOf("D:\\Photos", "D:\\Photos")).toBeNull();
  expect(subpathOf("D:\\Photos", "D:\\Photos2\\sub")).toBeNull();
  expect(subpathOf("D:\\Photos", "E:\\Photos\\sub")).toBeNull();
  expect(subpathOf("D:\\Photos", "D:sub")).toBeNull();
  expect(subpathOf("D:\\Photos", "D:\\Photos\\..\\Other")).toBeNull();
  expect(subpathOf("\\\\nas\\share\\Photos", "\\\\NAS\\Share\\Photos\\raw\\2024")).toBe("raw/2024");
  expect(subpathOf("\\\\nas\\share\\Photos", "\\\\nas\\other\\Photos\\raw")).toBeNull();
});

test("isInsideOrSame 允许目录本身和子目录，拒绝父目录与兄弟目录", () => {
  expect(isInsideOrSame("/Photos", "/Photos")).toBe(true);
  expect(isInsideOrSame("/Photos", "/Photos/a/b")).toBe(true);
  expect(isInsideOrSame("/Photos", "/")).toBe(false);
  expect(isInsideOrSame("/Photos", "/Photos2")).toBe(false);
  expect(isInsideOrSame("D:\\Photos", "d:\\photos")).toBe(true);
  expect(isInsideOrSame("D:\\Photos", "D:\\")).toBe(false);
});

test("moveVerdict 区分空、全部匹配、部分匹配和完全对不上", () => {
  expect(moveVerdict({ checked: 0, found: 0, missing: [] })).toBe("empty");
  expect(moveVerdict({ checked: 50, found: 50, missing: [] })).toBe("all");
  expect(moveVerdict({ checked: 50, found: 49, missing: ["a.jpg"] })).toBe("partial");
  expect(moveVerdict({ checked: 50, found: 0, missing: ["a.jpg"] })).toBe("none");
});
