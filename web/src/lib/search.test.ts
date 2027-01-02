import { describe, expect, it, vi } from "vitest";
import { buildSearch, emptySearchSemanticNotice, exitSearchUrl, readScope, searchPlaceholder, searchUrl, withoutScopeUrl, withPlainUrl } from "./search";

describe("readScope", () => {
  it("reads scope from person, album, starred, trip, and /search urls", () => {
    expect(readScope("/people/3", new URLSearchParams())).toEqual({ kind: "person", id: 3 });
    expect(readScope("/albums/7", new URLSearchParams())).toEqual({ kind: "album", id: 7 });
    expect(readScope("/starred", new URLSearchParams())).toEqual({ kind: "starred" });
    expect(readScope("/trip", new URLSearchParams("from=2022-07-10&to=2022-07-12"))).toEqual({ kind: "trip", from: "2022-07-10", to: "2022-07-12" });
    expect(readScope("/search", new URLSearchParams("q=海边&person=3"))).toEqual({ kind: "person", id: 3 });
    expect(readScope("/search", new URLSearchParams("q=海边&album=5"))).toEqual({ kind: "album", id: 5 });
    expect(readScope("/search", new URLSearchParams("q=海边&starred=1"))).toEqual({ kind: "starred" });
    expect(readScope("/search", new URLSearchParams("q=海边&trip=2022-07-10..2022-07-12"))).toEqual({ kind: "trip", from: "2022-07-10", to: "2022-07-12" });
    expect(readScope("/", new URLSearchParams())).toBeNull();
    expect(readScope("/", new URLSearchParams("view=folders"))).toBeNull();
    expect(readScope("/", new URLSearchParams("view=folders&folder=2"))).toEqual({ kind: "folder", id: 2, dir: "" });
    expect(readScope("/", new URLSearchParams("view=folders&folder=2&dir=2024%2F100%25%20%E6%97%85%E8%A1%8C%20"))).toEqual({ kind: "folder", id: 2, dir: "2024/100% 旅行 " });
    expect(readScope("/search", new URLSearchParams("q=海边&folder=2&dir=2024%2F%E6%97%85%E8%A1%8C"))).toEqual({ kind: "folder", id: 2, dir: "2024/旅行" });
    expect(readScope("/search", new URLSearchParams("q=海边"))).toBeNull();
  });
});

describe("searchUrl / exitSearchUrl / withoutScopeUrl / withPlainUrl", () => {
  it("keeps scope and active filters when searching from scoped pages and returns on clear", () => {
    const u1 = searchUrl("海边", "/people/3", new URLSearchParams("camera=X-T3&raw=1&edited=1"));
    expect(u1).toBe(`/search?q=${encodeURIComponent("海边")}&person=3&camera=X-T3&raw=1&edited=1`);
    expect(exitSearchUrl("/search", new URLSearchParams(u1.split("?")[1]))).toBe("/people/3?camera=X-T3&raw=1&edited=1");

    const u2 = searchUrl("日落", "/trip", new URLSearchParams("from=2022-07-10&to=2022-07-12&camera=X-T3"));
    expect(u2).toBe(`/search?q=${encodeURIComponent("日落")}&trip=2022-07-10..2022-07-12&camera=X-T3`);
    expect(withoutScopeUrl(new URLSearchParams(u2.split("?")[1]))).toBe(`/search?q=${encodeURIComponent("日落")}&camera=X-T3`);
    expect(exitSearchUrl("/search", new URLSearchParams(u2.split("?")[1]))).toBe("/trip?camera=X-T3&from=2022-07-10&to=2022-07-12");

    const u3 = searchUrl("猫", "/albums/9", new URLSearchParams());
    expect(exitSearchUrl("/search", new URLSearchParams(u3.split("?")[1]))).toBe("/albums/9");
    expect(exitSearchUrl("/search", new URLSearchParams("q=猫"))).toBe("/");

    const u4 = searchUrl("日落", "/", new URLSearchParams("view=folders&folder=2&dir=2024%2F100%25%20%E6%97%85%E8%A1%8C%20&raw=1"));
    const q4 = new URLSearchParams(u4.split("?")[1]);
    expect(q4.get("folder")).toBe("2");
    expect(q4.get("dir")).toBe("2024/100% 旅行 ");
    expect(q4.get("raw")).toBe("1");
    expect(withoutScopeUrl(q4)).toBe(`/search?q=${encodeURIComponent("日落")}&raw=1`);
    const back4 = new URLSearchParams(exitSearchUrl("/search", q4).split("?")[1]);
    expect(back4.get("view")).toBe("folders");
    expect(back4.get("folder")).toBe("2");
    expect(back4.get("dir")).toBe("2024/100% 旅行 ");
    expect(back4.get("raw")).toBe("1");

    // 从文件夹顶层（无 folder 范围）搜索后清空，回到 /?view=folders 而非时间线
    const u5 = searchUrl("猫", "/", new URLSearchParams("view=folders&raw=1"));
    expect(u5).toBe(`/search?q=${encodeURIComponent("猫")}&view=folders&raw=1`);
    expect(exitSearchUrl("/search", new URLSearchParams(u5.split("?")[1]))).toBe("/?raw=1&view=folders");

    // 保留 tucked 筛选条件（搜索、清空搜索）
    expect(searchUrl("2024", "/archive", new URLSearchParams("iso=ge3200&by=year"))).toBe("/search?q=2024&iso=ge3200&tucked=only&by=year");
    const u6 = searchUrl("2024", "/", new URLSearchParams("tucked=only"));
    expect(u6).toBe("/search?q=2024&tucked=only");
    expect(exitSearchUrl("/search", new URLSearchParams(u6.split("?")[1]))).toBe("/?tucked=only");

    // 保留拍摄参数筛选条件（搜索、清空搜索、去范围）
    const u7 = searchUrl("2014", "/starred", new URLSearchParams("iso=ge3200&focal=wide&shutter=fast&raw=1"));
    expect(u7).toBe("/search?q=2014&starred=1&iso=ge3200&focal=wide&shutter=fast&raw=1");
    expect(withoutScopeUrl(new URLSearchParams(u7.split("?")[1]))).toBe("/search?q=2014&iso=ge3200&focal=wide&shutter=fast&raw=1");
    expect(exitSearchUrl("/search", new URLSearchParams(u7.split("?")[1]))).toBe("/starred?iso=ge3200&focal=wide&shutter=fast&raw=1");
  });

  it("keeps year / month view when changing or clearing the search", () => {
    const u1 = searchUrl("北京", "/", new URLSearchParams("by=year&iso=ge3200&raw=1"));
    expect(u1).toBe(`/search?q=${encodeURIComponent("北京")}&iso=ge3200&raw=1&by=year`);
    expect(exitSearchUrl("/search", new URLSearchParams(u1.split("?")[1]))).toBe("/?iso=ge3200&raw=1&by=year");
    expect(searchUrl("海边", "/search", new URLSearchParams("q=北京&by=month&focal=wide&shutter=fast&plain=北京"))).toBe(`/search?q=${encodeURIComponent("海边")}&focal=wide&shutter=fast&by=month`);
    expect(searchUrl("", "/search", new URLSearchParams("q=北京&person=3&by=month"))).toBe("/people/3?by=month");
    expect(exitSearchUrl("/search", new URLSearchParams("q=猫&starred=1&by=year"))).toBe("/starred?by=year");
    // 相册、旅行和文件夹没有年 / 月；不认识的值不带过去
    expect(exitSearchUrl("/search", new URLSearchParams("q=猫&album=9&by=year"))).toBe("/albums/9");
    expect(exitSearchUrl("/search", new URLSearchParams("q=猫&view=folders&by=year"))).toBe("/?view=folders");
    expect(searchUrl("猫", "/", new URLSearchParams("by=week"))).toBe(`/search?q=${encodeURIComponent("猫")}`);
  });

  it("preserves tucked filter when building folder and view switch urls", async () => {
    vi.stubGlobal("document", { documentElement: { lang: "" } });
    vi.stubGlobal("navigator", { language: "zh-CN" });
    vi.stubGlobal("location", { pathname: "/", search: "" });
    vi.stubGlobal("history", { state: null, replaceState() {}, pushState() {} });
    vi.stubGlobal("addEventListener", () => {});
    vi.stubGlobal("matchMedia", () => ({ matches: false, addEventListener() {}, removeEventListener() {} }));
    try {
      const { folderUrl, photosViewUrl } = await import("../views/Folders");
      expect(folderUrl(2, "shots", new URLSearchParams("tucked=only&iso=ge3200&shutter=long"))).toBe("/?view=folders&folder=2&dir=shots&iso=ge3200&shutter=long&tucked=only");
      expect(photosViewUrl("folders", new URLSearchParams("tucked=all"))).toBe("/?view=folders&tucked=all");
      expect(photosViewUrl("day", new URLSearchParams("view=folders&tucked=only&focal=tele"))).toBe("/?focal=tele&tucked=only");
      expect(photosViewUrl("year", new URLSearchParams("view=folders&folder=2&dir=a&photo=9&iso=ge3200&focal=wide&shutter=fast&raw=1"))).toBe("/?by=year&iso=ge3200&focal=wide&shutter=fast&raw=1");
      expect(photosViewUrl("month", new URLSearchParams("by=year&iso=ge6400&raw=1"))).toBe("/?by=month&iso=ge6400&raw=1");
      expect(photosViewUrl("folders", new URLSearchParams("by=year&raw=1"))).toBe("/?view=folders&raw=1");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("resets plain on new search and appends plain without duplicates", () => {
    const q = new URLSearchParams("q=大海 日落&person=3&plain=大海&photo=42");
    const fresh = searchUrl("海边", "/search", q);
    expect(fresh).toBe(`/search?q=${encodeURIComponent("海边")}&person=3`);

    const with1 = withPlainUrl(new URLSearchParams("q=大海 日落&photo=9"), "大海");
    expect(new URLSearchParams(with1.split("?")[1]).getAll("plain")).toEqual(["大海"]);
    expect(new URLSearchParams(with1.split("?")[1]).get("photo")).toBeNull();
    const with2 = withPlainUrl(new URLSearchParams(with1.split("?")[1]), "大海");
    expect(new URLSearchParams(with2.split("?")[1]).getAll("plain")).toEqual(["大海"]);
  });
});

describe("buildSearch", () => {
  it("merges parts, scope, narrowed filters, and rest for smart search", () => {
    const plan = buildSearch(
      {
        parts: [
          { text: "朵朵", kind: "person", label: "朵朵", filters: { person_id: 3 } },
          { text: "2019", kind: "year", label: "2019", filters: { year: 2019 } },
          { text: "X-T3", kind: "camera", label: "X-T3", filters: { q: "X-T3" } },
          { text: "35mm", kind: "camera", label: "35mm", filters: { q: "35mm" } },
        ],
        rest: "海边",
      },
      null,
      { has_raw: true },
      true,
    );
    expect(plan.filters).toEqual({ has_raw: true, person_id: 3, year: 2019, q: "X-T3 35mm", semantic: "海边" });
    expect(plan.byMonth).toBe(false);
    expect(plan.canKeepAlbum).toBe(false);
  });

  it("allows auto-album only when representable without semantic or album_id", () => {
    const allStructured = buildSearch(
      { parts: [{ text: "朵朵", kind: "person", label: "朵朵", filters: { person_id: 3 } }], rest: "" },
      null,
      {},
      true,
    );
    expect(allStructured.byMonth).toBe(true);
    expect(allStructured.canKeepAlbum).toBe(true);

    const textOnly = buildSearch({ parts: [], rest: "海边" }, { kind: "starred" }, {}, false);
    expect(textOnly.filters).toEqual({ starred: true, q: "海边" });
    expect(textOnly.byMonth).toBe(true);
    expect(textOnly.canKeepAlbum).toBe(true);

    const inAlbum = buildSearch({ parts: [], rest: "海边" }, { kind: "album", id: 2 }, {}, false);
    expect(inAlbum.filters).toEqual({ album_id: 2, q: "海边" });
    expect(inAlbum.canKeepAlbum).toBe(false);

    const inSubfolder = buildSearch({ parts: [], rest: "日落" }, { kind: "folder", id: 2, dir: "2024/100% 旅行 " }, {}, false);
    expect(inSubfolder.filters).toEqual({ folder_id: 2, dir: "2024/100% 旅行 ", include_subfolders: true, q: "日落" });
    expect(inSubfolder.byMonth).toBe(true);

    const inRootFolder = buildSearch({ parts: [], rest: "日落" }, { kind: "folder", id: 2, dir: "" }, {}, false);
    expect(inRootFolder.filters).toEqual({ folder_id: 2, q: "日落" });
  });

  it("keeps person scope when searching another person name", () => {
    const plan = buildSearch(
      { parts: [{ text: "小明", kind: "person", label: "小明", filters: { person_id: 4 } }], rest: "" },
      { kind: "person", id: 3 },
      {},
      true,
    );
    expect(plan.filters).toEqual({ person_id: 3, q: "小明" });
  });

  it("returns empty when recognized year has no overlap with trip dates", () => {
    const plan = buildSearch(
      { parts: [{ text: "2020", kind: "year", label: "2020", filters: { year: 2020 } }], rest: "" },
      { kind: "trip", from: "2019-01-29", to: "2019-02-08" },
      {},
      true,
    );
    expect(plan.empty).toBe(true);
    expect(plan.canKeepAlbum).toBe(false);
  });

  it("intersects recognized year with existing date filters and cross-year trips", () => {
    const fromFilter = buildSearch(
      { parts: [{ text: "2020", kind: "year", label: "2020", filters: { year: 2020 } }], rest: "" },
      null,
      { date_from: "2019-06-01" },
      true,
    );
    expect(fromFilter.empty).toBe(false);
    expect(fromFilter.filters).toEqual({ date_from: "2020-01-01", date_to: "2020-12-31" });
    expect(fromFilter.canKeepAlbum).toBe(true);

    const crossTrip = buildSearch(
      { parts: [{ text: "2020", kind: "year", label: "2020", filters: { year: 2020 } }], rest: "" },
      { kind: "trip", from: "2019-12-28", to: "2020-01-05" },
      {},
      true,
    );
    expect(crossTrip.empty).toBe(false);
    expect(crossTrip.filters).toEqual({ date_from: "2020-01-01", date_to: "2020-01-05" });
  });
});

describe("searchPlaceholder & emptySearchSemanticNotice", () => {
  const labels = {
    searchIn: (n: string) => `在“${n}”里找`,
    searchHint: "说说你要找的画面",
    searchHintBasic: "搜人名、地点、年份、相机或文件名",
  };

  it("shows semantic hint only when ready, hides hint while loading, and keeps scoped hint", () => {
    expect(searchPlaceholder(null, undefined, labels)).toBe("");
    expect(searchPlaceholder(null, "ready", labels)).toBe("说说你要找的画面");
    expect(searchPlaceholder(null, "off", labels)).toBe("搜人名、地点、年份、相机或文件名");
    expect(searchPlaceholder(null, "preparing", labels)).toBe("搜人名、地点、年份、相机或文件名");
    expect(searchPlaceholder(null, "not_installed", labels)).toBe("搜人名、地点、年份、相机或文件名");
    expect(searchPlaceholder("京都", undefined, labels)).toBe("在“京都”里找");
    expect(searchPlaceholder("京都", "off", labels)).toBe("在“京都”里找");
  });

  it("shows empty-search smart guidance only to owner with text search when off or preparing", () => {
    expect(emptySearchSemanticNotice("off", false, true)).toBe("off");
    expect(emptySearchSemanticNotice("preparing", false, true)).toBe("preparing");
    expect(emptySearchSemanticNotice("ready", false, true)).toBeNull();
    expect(emptySearchSemanticNotice("not_installed", false, true)).toBeNull();
    expect(emptySearchSemanticNotice(undefined, false, true)).toBeNull();
    expect(emptySearchSemanticNotice("off", true, true)).toBeNull();
    expect(emptySearchSemanticNotice("preparing", true, true)).toBeNull();
    expect(emptySearchSemanticNotice("off", false, false)).toBeNull();
  });
});
