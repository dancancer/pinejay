import { describe, expect, it, vi } from "vitest";
vi.mock("./i18n", () => ({ lang: "zh" }));
import { query } from "./api";

describe("query", () => {
  it("保留 dir 空串与 include_subfolders=false，同时保留子目录首尾空格", () => {
    expect(query({ folder_id: 1, dir: "", include_subfolders: false })).toBe("?folder_id=1&dir=&include_subfolders=false");
    expect(query({ folder_id: 1, dir: "2024/trip ", include_subfolders: true })).toBe("?folder_id=1&dir=2024%2Ftrip+&include_subfolders=true");
  });

  it("照旧忽略普通参数的空字符串和 false", () => {
    expect(query({ q: "", has_raw: false, available: false, has_place: false })).toBe("?available=false&has_place=false");
  });
});
