export type Theme = "auto" | "light" | "dark";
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
