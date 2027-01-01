export type Theme = "auto" | "light" | "dark";
export const LOOKS = ["wing", "tabs", "calendar"] as const;
export type Look = (typeof LOOKS)[number];
/** 没选过主题时用的；public/theme-init.js 里也写了一份，要一起改。 */
export const DEFAULT_LOOK: Look = "wing";
export const PALETTES = ["jay", "pine", "acorn", "feather", "dusk", "graphite"] as const;
export type Palette = (typeof PALETTES)[number];

export function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function writeStorage(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // 隐私模式或存储受限时静默忽略
  }
}

export function readLook(): Look {
  const v = readStorage("look");
  return (LOOKS as readonly string[]).includes(v ?? "") ? (v as Look) : DEFAULT_LOOK;
}

export function saveLook(v: Look): void {
  writeStorage("look", v);
}

export function readTheme(): Theme {
  const v = readStorage("theme");
  return v === "light" || v === "dark" || v === "auto" ? v : "auto";
}

export function saveTheme(v: Theme): void {
  writeStorage("theme", v);
}

export function readPalette(): Palette {
  const v = readStorage("palette");
  return (PALETTES as readonly string[]).includes(v ?? "") ? (v as Palette) : "jay";
}

export function savePalette(v: Palette): void {
  writeStorage("palette", v);
}

export function resolveTheme(theme: Theme, systemDark: boolean): "light" | "dark" {
  return theme === "auto" ? (systemDark ? "dark" : "light") : theme;
}

/** 与顶栏背景一致的状态栏颜色，随主题与深浅切换。默认主题的外框浅色是浅灰，深色是图标的炭灰。 */
export function themeColor(look: Look, mode: "light" | "dark"): string {
  if (look === "wing") return mode === "dark" ? "#242424" : "#f3f3f3";
  return mode === "dark" ? (look === "calendar" ? "#121417" : "#131416") : "#ffffff";
}

export function syncThemeColor(color: string): void {
  const meta = document.querySelector<HTMLMetaElement>('meta[name="theme-color"]');
  if (meta) meta.content = color;
}

/** 年份按 year % 7 映射到 7 个固定年份色，不随调色板变动。 */
export function yearHue(year: number | string | null | undefined): number | null {
  const n = typeof year === "number" ? year : Number(year);
  if (!Number.isFinite(n) || n <= 0) return null;
  return ((Math.trunc(n) % 7) + 7) % 7;
}
