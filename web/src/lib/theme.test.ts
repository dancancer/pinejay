import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PALETTES, readLook, readPalette, readTheme, saveLook, savePalette, saveTheme, yearHue, type Look } from "./theme";

const cssByLook: Record<Look, string> = {
  tabs: readFileSync(resolve(import.meta.dirname, "../looks/tabs.css"), "utf8"),
  calendar: readFileSync(resolve(import.meta.dirname, "../looks/tabs.css"), "utf8"),
};

function parseVars(css: string, selectorPattern: RegExp): Record<string, string> {
  const match = css.match(selectorPattern);
  if (!match?.[1]) return {};
  const vars: Record<string, string> = {};
  for (const m of match[1].matchAll(/(--[a-z-]+)\s*:\s*([^;]+);/g)) {
    vars[m[1]!] = m[2]!.trim();
  }
  return vars;
}

function rgb(hex: string): [number, number, number] {
  const raw = hex.replace("#", "");
  const full = raw.length === 3 ? raw.split("").map(c => c + c).join("") : raw;
  const n = parseInt(full, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function luminance(hex: string): number {
  const [r, g, b] = rgb(hex).map(v => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

function contrast(a: string, b: string): number {
  const [l1, l2] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (l1! + 0.05) / (l2! + 0.05);
}

function colorDistance(a: string, b: string): number {
  const [r1, g1, b1] = rgb(a);
  const [r2, g2, b2] = rgb(b);
  return Math.hypot(r1 - r2, g1 - g2, b1 - b2);
}

function baseVars(look: Look, mode: "light" | "dark"): Record<string, string> {
  const css = cssByLook[look];
  const pattern = mode === "light"
    ? new RegExp(`\\[data-look="${look}"\\]\\s*\\{([^}]+)\\}`)
    : new RegExp(`:root\\[data-theme="dark"\\]\\[data-look="${look}"\\][^\\{]*\\{([^}]+)\\}`);
  return parseVars(css, pattern);
}

function paletteVars(look: Look, id: string, mode: "light" | "dark"): Record<string, string> {
  const css = cssByLook[look];
  const pattern = mode === "light"
    ? new RegExp(`\\[data-look="${look}"\\]\\[data-palette="${id}"\\][^\\{]*\\{([^}]+)\\}`)
    : new RegExp(`:root\\[data-theme="dark"\\]\\[data-look="${look}"\\]\\[data-palette="${id}"\\][^\\{]*\\{([^}]+)\\}`);
  return parseVars(css, pattern);
}

describe("theme palettes", () => {
  it("keeps contrast >= 4.5 across all 6 palettes in both light and dark modes", () => {
    expect(PALETTES).toHaveLength(6);
    for (const look of ["tabs"] as const) {
      for (const id of PALETTES) {
        for (const mode of ["light", "dark"] as const) {
          const base = baseVars(look, mode);
          const p = paletteVars(look, id, mode);
          expect(p["--primary"], `${look} ${id} ${mode} --primary`).toMatch(/^#[0-9a-f]{6}$/i);
          expect(p["--primary-foreground"], `${look} ${id} ${mode} --primary-foreground`).toMatch(/^#[0-9a-f]{6}$/i);
          expect(p["--accent"], `${look} ${id} ${mode} --accent`).toMatch(/^#[0-9a-f]{6}$/i);
          expect(p["--accent-foreground"], `${look} ${id} ${mode} --accent-foreground`).toMatch(/^#[0-9a-f]{6}$/i);
          expect(p["--sidebar"], `${look} ${id} ${mode} --sidebar`).toMatch(/^#[0-9a-f]{6}$/i);

          // 主色按钮上的文字
          expect(contrast(p["--primary-foreground"]!, p["--primary"]!), `${look} ${id} ${mode} button text`).toBeGreaterThanOrEqual(4.5);
          // 主色文字在背景上
          expect(contrast(p["--primary"]!, base["--background"]!), `${look} ${id} ${mode} primary on bg`).toBeGreaterThanOrEqual(4.5);
          // 选中项文字在选中底色上
          expect(contrast(p["--accent-foreground"]!, p["--accent"]!), `${look} ${id} ${mode} selected text`).toBeGreaterThanOrEqual(4.5);
        }
      }
    }
  });

  it("never overrides photo neutrals, star yellow, destructive red, or map colors in palettes", () => {
    const fixed = ["--background", "--well", "--star", "--guess", "--destructive", "--sea"];
    for (const id of PALETTES) {
      for (const mode of ["light", "dark"] as const) {
        const p = paletteVars("tabs", id, mode);
        for (const key of fixed) {
          expect(p[key], `tabs ${id} ${mode} should not override ${key}`).toBeUndefined();
        }
      }
    }
  });

  it("keeps acorn brown clearly distinct from star yellow and guessed brown", () => {
    for (const mode of ["light", "dark"] as const) {
      const base = baseVars("tabs", mode);
      const acorn = paletteVars("tabs", "acorn", mode)["--primary"]!;
      expect(colorDistance(acorn, base["--star"]!), `acorn vs star (${mode})`).toBeGreaterThan(75);
      expect(colorDistance(acorn, base["--guess"]!), `acorn vs guess (${mode})`).toBeGreaterThan(40);
    }
  });
});

describe("theme storage safety", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("handles missing, invalid, and throwing localStorage without crashing", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new Error("blocked"); },
      setItem: () => { throw new Error("quota"); },
    });
    expect(readLook()).toBe("tabs");
    expect(readTheme()).toBe("auto");
    expect(readPalette()).toBe("jay");
    expect(() => saveLook("calendar")).not.toThrow();
    expect(() => saveTheme("dark")).not.toThrow();
    expect(() => savePalette("pine")).not.toThrow();

    const store = new Map<string, string>([["look", "weird"], ["theme", "weird"], ["palette", "nope"]]);
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => { store.set(k, v); },
    });
    expect(readLook()).toBe("tabs");
    expect(readTheme()).toBe("auto");
    expect(readPalette()).toBe("jay");
    saveLook("calendar");
    saveTheme("dark");
    savePalette("dusk");
    expect(readLook()).toBe("calendar");
    expect(readTheme()).toBe("dark");
    expect(readPalette()).toBe("dusk");
    expect(yearHue(2026)).toBe(3);
    expect(yearHue("invalid")).toBeNull();
  });
});
