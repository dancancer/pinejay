import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LOOKS, PALETTES, readLook, readPalette, readTheme, saveLook, savePalette, saveTheme, themeColor, yearHue, type Look } from "./theme";

const cssByLook: Record<Look, string> = {
  wing: readFileSync(resolve(import.meta.dirname, "../looks/wing.css"), "utf8"),
  tabs: readFileSync(resolve(import.meta.dirname, "../looks/tabs.css"), "utf8"),
  calendar: readFileSync(resolve(import.meta.dirname, "../looks/calendar.css"), "utf8"),
};

/** 默认主题的颜色固定，不跟六套配色变，单独测。 */
const PALETTE_LOOKS = ["tabs", "calendar"] as const;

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

function hueVars(hue: number, mode: "light" | "dark"): Record<string, string> {
  const css = cssByLook.tabs;
  const pattern = mode === "light"
    ? new RegExp(`\\[data-look="tabs"\\]\\s*\\[data-hue="${hue}"\\]\\s*\\{([^}]+)\\}`)
    : new RegExp(`:root\\[data-theme="dark"\\]\\[data-look="tabs"\\]\\s*\\[data-hue="${hue}"\\][^\\{]*\\{([^}]+)\\}`);
  return parseVars(css, pattern);
}

describe("theme palettes", () => {
  it("keeps contrast >= 4.5 across all 6 palettes x 2 looks in both light and dark modes", () => {
    expect(PALETTES).toHaveLength(6);
    expect(LOOKS).toEqual(["wing", "tabs", "calendar"]);
    for (const look of PALETTE_LOOKS) {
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
          // 侧栏文字在侧栏底色上
          expect(contrast(base["--sidebar-foreground"]!, p["--sidebar"]!), `${look} ${id} ${mode} sidebar text`).toBeGreaterThanOrEqual(4.5);
        }
      }
    }
  });

  it("keeps year-hue tab and popover text readable in both light and dark modes", () => {
    for (const mode of ["light", "dark"] as const) {
      const base = baseVars("tabs", mode);
      for (let hue = 0; hue < 7; hue++) {
        const h = hueVars(hue, mode);
        expect(h["--y"], `hue ${hue} ${mode} --y`).toMatch(/^#[0-9a-f]{6}$/i);
        expect(h["--y-on"], `hue ${hue} ${mode} --y-on`).toMatch(/^#[0-9a-f]{6}$/i);
        expect(h["--y-ink"], `hue ${hue} ${mode} --y-ink`).toMatch(/^#[0-9a-f]{6}$/i);
        expect(h["--y-soft"], `hue ${hue} ${mode} --y-soft`).toMatch(/^#[0-9a-f]{6}$/i);
        expect(contrast(h["--y-on"]!, h["--y"]!), `hue ${hue} ${mode} tab text`).toBeGreaterThanOrEqual(4.5);
        expect(contrast(h["--y-ink"]!, h["--y-soft"]!), `hue ${hue} ${mode} popover month text`).toBeGreaterThanOrEqual(4.5);
        expect(contrast(h["--y-ink"]!, base["--background"]!), `hue ${hue} ${mode} ink on bg`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it("keeps map pin and guessed-place badge contrast >= 4.5 in both looks and modes", () => {
    for (const look of PALETTE_LOOKS) {
      for (const mode of ["light", "dark"] as const) {
        const base = baseVars(look, mode);
        // 推测地点角标 .pin.guess span（--background 字配 --guess 底）
        expect(contrast(base["--background"]!, base["--guess"]!), `${look} ${mode} guessed pin badge`).toBeGreaterThanOrEqual(4.5);
        // 普通地点角标 .pin span
        const pinBg = look === "calendar" ? base["--cal-ink"]! : base["--foreground"]!;
        const pinFg = look === "calendar" ? "#ffffff" : base["--background"]!;
        expect(contrast(pinFg, pinBg), `${look} ${mode} pin badge`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it("keeps the viewer info panel readable on its fixed dark background", () => {
    for (const look of PALETTE_LOOKS) {
      const v = parseVars(cssByLook[look], /\.details \{\s*(--background[^}]+)\}/);
      for (const fg of ["--foreground", "--muted-foreground", "--guess", "--destructive"]) expect(contrast(v[fg]!, v["--background"]!), `${look} ${fg}`).toBeGreaterThanOrEqual(4.5);
      expect(contrast(v["--muted-foreground"]!, v["--secondary"]!), `${look} muted on secondary`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("never overrides photo neutrals, star yellow, destructive red, or map colors in palettes", () => {
    const fixed = ["--background", "--well", "--star", "--guess", "--destructive", "--sea"];
    for (const look of PALETTE_LOOKS) {
      for (const id of PALETTES) {
        for (const mode of ["light", "dark"] as const) {
          const p = paletteVars(look, id, mode);
          for (const key of fixed) {
            expect(p[key], `${look} ${id} ${mode} should not override ${key}`).toBeUndefined();
          }
        }
      }
    }
  });

  it("keeps acorn brown clearly distinct from star yellow and guessed brown", () => {
    for (const look of PALETTE_LOOKS) {
      for (const mode of ["light", "dark"] as const) {
        const base = baseVars(look, mode);
        const acorn = paletteVars(look, "acorn", mode)["--primary"]!;
        expect(colorDistance(acorn, base["--star"]!), `${look} acorn vs star (${mode})`).toBeGreaterThan(75);
        expect(colorDistance(acorn, base["--guess"]!), `${look} acorn vs guess (${mode})`).toBeGreaterThan(40);
      }
    }
  });
  it("keeps wing colours readable in both modes, on the frame and in the year list", () => {
    const css = cssByLook.wing;
    const light = baseVars("wing", "light");
    for (const mode of ["light", "dark"] as const) {
      const v = { ...light, ...baseVars("wing", mode) };
      const pairs: [string, string][] = [
        ["--foreground", "--background"], ["--muted-foreground", "--background"], ["--muted-foreground", "--secondary"],
        ["--link", "--background"], ["--primary", "--background"], ["--primary-foreground", "--primary"],
        ["--accent-foreground", "--accent"], ["--destructive", "--background"], ["--guess", "--background"], ["--background", "--guess"],
        ["--sidebar-foreground", "--sidebar"], ["--frame-muted", "--sidebar"], ["--frame-muted", "--frame-field"], ["--sidebar-accent-foreground", "--sidebar-accent"],
      ];
      for (const [fg, bg] of pairs) expect(contrast(v[fg]!, v[bg]!), `${mode} ${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    }
    // 看大图信息栏不分深浅，固定用深色这组
    const frame = parseVars(css, /\.details \{\s*(--sidebar[^}]+)\}/);
    for (const [fg, bg] of [["--foreground", "--background"], ["--muted-foreground", "--background"], ["--muted-foreground", "--secondary"], ["--link", "--background"], ["--guess", "--background"], ["--destructive", "--background"]] as const) {
      expect(contrast(frame[fg]!, frame[bg]!), `frame ${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
    }
    // 年份列表：当前年份是黄色滑块上的深字，其余是外框上的浅灰字
    expect(css).toMatch(/\.year-tab\[data-lit\] \{ color: #242424;/);
    expect(contrast("#242424", light["--f-yellow"]!), "current year").toBeGreaterThanOrEqual(4.5);
  });

  it("keeps themeColor matched with top bar background across looks and modes", () => {
    for (const mode of ["light", "dark"] as const) expect(themeColor("wing", mode)).toBe(baseVars("wing", mode)["--sidebar"]);
    for (const look of PALETTE_LOOKS) {
      for (const mode of ["light", "dark"] as const) {
        const base = baseVars(look, mode);
        expect(themeColor(look, mode), `${look} ${mode} theme-color`).toBe(base["--background"]);
      }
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
    expect(readLook()).toBe("wing");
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
    expect(readLook()).toBe("wing");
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
