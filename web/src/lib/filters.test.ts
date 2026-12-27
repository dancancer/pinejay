import { describe, expect, it } from "vitest";
import {
  CLEAR_FILTERS,
  countActiveFilters,
  filtersFromQuery,
  FOCAL_OPTIONS,
  ISO_OPTIONS,
  queryFromFilters,
  SHUTTER_OPTIONS,
  SHUTTER_PRESETS,
} from "./filters";

describe("filtersFromQuery / queryFromFilters", () => {
  it("converts all ISO, focal, shutter, and RAW presets round-trip", () => {
    for (const iso of ISO_OPTIONS) {
      const q = new URLSearchParams({ iso });
      const f = filtersFromQuery(q);
      expect(queryFromFilters(f).get("iso")).toBe(iso);
    }
    for (const focal of FOCAL_OPTIONS) {
      const q = new URLSearchParams({ focal });
      const f = filtersFromQuery(q);
      expect(queryFromFilters(f).get("focal")).toBe(focal);
    }
    for (const shutter of SHUTTER_OPTIONS) {
      const q = new URLSearchParams({ shutter });
      const f = filtersFromQuery(q);
      expect(queryFromFilters(f).get("shutter")).toBe(shutter);
    }

    const combo = new URLSearchParams("camera=X-T3&lens=XF35mm&iso=ge3200&focal=normal&shutter=slow&raw=1&edited=1&from=2010-01-01&to=2015-12-31&media=photo&tucked=all");
    const parsed = filtersFromQuery(combo);
    expect(parsed).toEqual({
      media: "photo",
      camera: "X-T3",
      lens: "XF35mm",
      iso_min: 3200,
      focal_min: 35,
      focal_max: 70,
      shutter_min: 0.01666,
      shutter_max: 1,
      has_raw: true,
      edited: true,
      tucked: "all",
      date_from: "2010-01-01",
      date_to: "2015-12-31",
    });
    const back = queryFromFilters(parsed);
    expect(Object.fromEntries(back)).toEqual(Object.fromEntries(combo));
  });

  it("maps ISO and focal preset boundaries accurately", () => {
    expect(filtersFromQuery(new URLSearchParams("iso=le400"))).toMatchObject({ iso_max: 400 });
    expect(filtersFromQuery(new URLSearchParams("iso=le400")).iso_min).toBeUndefined();
    expect(filtersFromQuery(new URLSearchParams("iso=ge1600"))).toMatchObject({ iso_min: 1600 });
    expect(filtersFromQuery(new URLSearchParams("iso=ge3200"))).toMatchObject({ iso_min: 3200 });
    expect(filtersFromQuery(new URLSearchParams("iso=ge6400"))).toMatchObject({ iso_min: 6400 });

    expect(filtersFromQuery(new URLSearchParams("focal=wide"))).toMatchObject({ focal_max: 35 });
    expect(filtersFromQuery(new URLSearchParams("focal=wide")).focal_min).toBeUndefined();
    expect(filtersFromQuery(new URLSearchParams("focal=normal"))).toMatchObject({ focal_min: 35, focal_max: 70 });
    expect(filtersFromQuery(new URLSearchParams("focal=tele"))).toMatchObject({ focal_min: 70, focal_max: 200 });
    expect(filtersFromQuery(new URLSearchParams("focal=super"))).toMatchObject({ focal_min: 200 });
    expect(filtersFromQuery(new URLSearchParams("focal=super")).focal_max).toBeUndefined();
  });

  it("uses shutter_min as lower bound of exposure seconds (longer exposure) and shutter_max as upper bound (faster)", () => {
    // 长曝光 1 秒以上：exposure_s >= 1
    const long = filtersFromQuery(new URLSearchParams("shutter=long"));
    expect(long.shutter_min).toBe(1);
    expect(long.shutter_max).toBeUndefined();

    // 1/60 到 1 秒：包含 1/60s 与 1s，排除 1/64s 与 2s
    const slow = filtersFromQuery(new URLSearchParams("shutter=slow"));
    expect(slow.shutter_min).toBe(SHUTTER_PRESETS.slow.shutter_min);
    expect(slow.shutter_max).toBe(1);
    expect(1 / 60 >= Number(slow.shutter_min)).toBe(true);
    expect(1 / 64 >= Number(slow.shutter_min)).toBe(false);
    expect(1 <= Number(slow.shutter_max)).toBe(true);
    expect(2 <= Number(slow.shutter_max)).toBe(false);
    // 自动相册若存了精确的 1/60 也能还原成 slow
    expect(queryFromFilters({ shutter_min: 1 / 60, shutter_max: 1 }).get("shutter")).toBe("slow");

    // 1/500 或更快：exposure_s <= 0.002，包含 1/500s 与 1/1000s，排除 1/250s
    const fast = filtersFromQuery(new URLSearchParams("shutter=fast"));
    expect(fast.shutter_min).toBeUndefined();
    expect(fast.shutter_max).toBe(0.002);
    expect(1 / 500 <= Number(fast.shutter_max)).toBe(true);
    expect(1 / 1000 <= Number(fast.shutter_max)).toBe(true);
    expect(1 / 250 <= Number(fast.shutter_max)).toBe(false);
  });

  it("ignores unknown preset values and counts active filters accurately", () => {
    const q = new URLSearchParams("iso=bogus&focal=unknown&shutter=wrong&raw=0&edited=0");
    expect(countActiveFilters(q)).toBe(0);
    const f = filtersFromQuery(q);
    expect(Object.values(f).some(Boolean)).toBe(false);

    expect(countActiveFilters(new URLSearchParams("iso=ge3200&focal=wide&shutter=fast&raw=1"))).toBe(4);
    expect(Object.keys(CLEAR_FILTERS)).toContain("iso");
    expect(Object.keys(CLEAR_FILTERS)).toContain("focal");
    expect(Object.keys(CLEAR_FILTERS)).toContain("shutter");
    expect(Object.keys(CLEAR_FILTERS)).toContain("raw");
  });
});
