import { afterEach, describe, expect, it, vi } from "vitest";
vi.mock("./i18n", () => ({
  lang: "en",
  t: {
    diskFull: "The disk is full, so this could not be saved. Free up some space and try again.",
    serverError: "Something went wrong on the server. See the logs for details.",
    serverErrorDesktop: "Something went wrong on the server. Open logs in Settings -> About.",
  },
}));
import { api, ApiError, query } from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("query", () => {
  it("保留 dir 空串与 include_subfolders=false，同时保留子目录首尾空格", () => {
    expect(query({ folder_id: 1, dir: "", include_subfolders: false })).toBe("?folder_id=1&dir=&include_subfolders=false");
    expect(query({ folder_id: 1, dir: "2024/trip ", include_subfolders: true })).toBe("?folder_id=1&dir=2024%2Ftrip+&include_subfolders=true");
  });

  it("照旧忽略普通参数的空字符串和 false", () => {
    expect(query({ q: "", has_raw: false, available: false, has_place: false })).toBe("?available=false&has_place=false");
  });
});

describe("api error translation", () => {
  it("按错误代码把 disk_full 翻译成当前界面语言", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ error: { code: "disk_full", message: "硬盘满了，这次没有存上。清出一些空间再试一次。" } }),
      { status: 507, headers: { "Content-Type": "application/json" } },
    )));
    await expect(api.star([1], true)).rejects.toMatchObject({
      code: "disk_full",
      status: 507,
      message: "The disk is full, so this could not be saved. Free up some space and try again.",
    });
  });

  it("区分桌面版和 NAS 版的 internal_error 提示", async () => {
    const reply500 = () => new Response(
      JSON.stringify({ error: { code: "internal_error", message: "服务端出错了，详情见日志" } }),
      { status: 500, headers: { "Content-Type": "application/json" } },
    );
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => Promise.resolve(reply500())));
    await expect(api.star([1], true)).rejects.toBeInstanceOf(ApiError);
    await expect(api.star([1], true)).rejects.toMatchObject({
      code: "internal_error",
      message: "Something went wrong on the server. See the logs for details.",
    });
    vi.stubGlobal("window", { pinejayDesktop: { chooseFolder: async () => null } });
    await expect(api.star([1], true)).rejects.toMatchObject({
      code: "internal_error",
      message: "Something went wrong on the server. Open logs in Settings -> About.",
    });
  });
});
