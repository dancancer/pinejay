import { describe, expect, it } from "vitest";
import { computeSameDayPreview, computeShiftPreview, formatLocalSec, parseLocalSec } from "./batchTime";

describe("batchTime", () => {
  it("跨天跨年挪动保持精确秒差且不受夏令时影响", () => {
    const res = computeShiftPreview(
      ["2023-12-31T23:30:00", "2024-01-01T08:15:30"],
      "2024-01-01T01:30:00",
    );
    expect(res).toEqual({
      shift_s: 7200,
      from: "2024-01-01 01:30:00",
      to: "2024-01-01 10:15:30",
    });
  });

  it("同一天保留各张原来的时分秒", () => {
    const res = computeSameDayPreview(
      ["2024-02-29T19:05:09", "2023-05-01T08:15:40", "2024-06-01T12:00:00"],
      "1998-07-01",
    );
    expect(res).toEqual({
      from: "1998-07-01 08:15:40",
      to: "1998-07-01 19:05:09",
    });
  });

  it("非法日期或挪动超年份范围返回 null", () => {
    expect(parseLocalSec("1998-02-29")).toBeNull();
    expect(computeSameDayPreview(["2024-01-01T10:00:00"], "1998-02-29")).toBeNull();
    expect(computeShiftPreview(["2024-01-01T00:00:00", "2025-01-01T00:00:00"], "9999-12-31T23:00:00")).toBeNull();
    expect(formatLocalSec(parseLocalSec("0001-01-01T00:00:00")! - 1)).toBeNull();
  });
});
