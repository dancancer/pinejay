/** 文件夹换位置核对结果与排除子路径的纯逻辑。 */

export interface FolderCheck {
  checked: number;
  found: number;
  missing: string[];
}

export type MoveVerdict = "empty" | "all" | "partial" | "none";

/** 把核对结果归类，决定界面怎么提示用户。 */
export function moveVerdict(r: FolderCheck): MoveVerdict {
  if (r.checked === 0) return "empty";
  if (r.found === r.checked) return "all";
  return r.found > 0 ? "partial" : "none";
}

interface AbsPath {
  root: string;
  parts: string[];
  windows: boolean;
}

function splitAbs(raw: string): AbsPath | null {
  const s = raw.replace(/\\/g, "/");
  let root = "", rest = "", windows = false;
  if (raw.startsWith("\\\\")) {
    const m = s.match(/^\/\/([^/]+)\/([^/]+)(\/.*)?$/);
    if (!m) return null;
    root = `//${m[1]!.toLowerCase()}/${m[2]!.toLowerCase()}/`;
    rest = m[3] ?? "";
    windows = true;
  } else if (/^[a-zA-Z]:($|[\\/])/.test(raw)) {
    root = `${raw[0]!.toLowerCase()}:/`;
    rest = s.slice(2);
    windows = true;
  } else if (raw.startsWith("/")) {
    root = "/";
    rest = s;
  } else {
    return null;
  }
  const parts = rest.split("/").filter(Boolean);
  if (parts.some(p => p === "." || p === "..")) return null;
  return { root, parts, windows };
}

function samePart(a: string, b: string, windows: boolean): boolean {
  return windows ? a.toLowerCase() === b.toLowerCase() : a === b;
}

/** 目标是 root 里面的子目录时返回以 / 分隔的相对路径，否则（相同、在外头或非法）返回 null。 */
export function subpathOf(root: string, target: string): string | null {
  const base = splitAbs(root), child = splitAbs(target);
  if (!base || !child || base.root !== child.root || child.parts.length <= base.parts.length) return null;
  for (let i = 0; i < base.parts.length; i++) {
    if (!samePart(base.parts[i]!, child.parts[i]!, base.windows)) return null;
  }
  return child.parts.slice(base.parts.length).join("/");
}

/** 目标是 root 本身或它的子目录，用来限制“选不收录的子文件夹”时不能翻出这个文件夹。 */
export function isInsideOrSame(root: string, target: string): boolean {
  const base = splitAbs(root), child = splitAbs(target);
  if (!base || !child || base.root !== child.root || child.parts.length < base.parts.length) return false;
  for (let i = 0; i < base.parts.length; i++) {
    if (!samePart(base.parts[i]!, child.parts[i]!, base.windows)) return false;
  }
  return true;
}
