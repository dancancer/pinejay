import type { Filters, Library, UnderstandPart, UnderstandResult } from "../types";
import { FILTER_KEYS } from "./filters";

export type SemanticState = Library["features"]["semantic_search"];

/** 搜索框提示语：图库状态未返回前留空，避免先闪出与实际能力不符的提示。 */
export function searchPlaceholder(
  scopeName: string | null,
  semantic: SemanticState | undefined,
  labels: { searchIn(n: string): string; searchHint: string; searchHintBasic: string },
): string {
  if (scopeName) return labels.searchIn(scopeName);
  if (semantic === undefined) return "";
  return semantic === "ready" ? labels.searchHint : labels.searchHintBasic;
}

/** 按文字没搜到时，决定是否给主人显示开启或准备“用一句话找图”的提示。 */
export function emptySearchSemanticNotice(
  semantic: SemanticState | undefined,
  readonly: boolean | undefined,
  hasRest: boolean,
): "off" | "preparing" | null {
  if (readonly || !hasRest) return null;
  if (semantic === "off" || semantic === "preparing") return semantic;
  return null;
}

export type SearchScope =
  | { kind: "person"; id: number }
  | { kind: "album"; id: number }
  | { kind: "starred" }
  | { kind: "trip"; from: string; to: string }
  | { kind: "folder"; id: number; dir: string };
const TRIP_RE = /^(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})$/;

function positiveInt(raw: string | null): number {
  if (!raw || !/^\d+$/.test(raw)) return 0;
  const n = Number(raw);
  return Number.isSafeInteger(n) && n > 0 ? n : 0;
}

/** 从当前路径和参数读出搜索范围（人物、相册、星标、旅行、文件夹）。 */
export function readScope(path: string, q: URLSearchParams): SearchScope | null {
  const person = /^\/people\/(\d+)$/.exec(path);
  if (person) return { kind: "person", id: Number(person[1]) };
  const album = /^\/albums\/(\d+)$/.exec(path);
  if (album) return { kind: "album", id: Number(album[1]) };
  if (path === "/starred") return { kind: "starred" };
  if (path === "/trip") {
    const from = q.get("from"), to = q.get("to");
    if (from && to) return { kind: "trip", from, to };
    return null;
  }
  if (path === "/" && q.get("view") === "folders") {
    const fid = positiveInt(q.get("folder"));
    if (fid) return { kind: "folder", id: fid, dir: q.get("dir") ?? "" };
    return null;
  }
  if (path !== "/search") return null;
  const pid = positiveInt(q.get("person"));
  if (pid) return { kind: "person", id: pid };
  const aid = positiveInt(q.get("album"));
  if (aid) return { kind: "album", id: aid };
  if (q.get("starred") === "1") return { kind: "starred" };
  const trip = TRIP_RE.exec(q.get("trip") ?? "");
  if (trip) return { kind: "trip", from: trip[1]!, to: trip[2]! };
  const fid = positiveInt(q.get("folder"));
  if (fid) return { kind: "folder", id: fid, dir: q.get("dir") ?? "" };
  return null;
}

function appendFilters(target: URLSearchParams, q: URLSearchParams, skipDates = false) {
  for (const key of FILTER_KEYS) {
    if (skipDates && (key === "from" || key === "to")) continue;
    const v = q.get(key);
    if (v) target.set(key, v);
  }
}

// 年 / 月只在时间线、人物、星标和搜索结果页有；改词或清空时留着，免得被打回“日”
function appendBy(target: URLSearchParams, q: URLSearchParams) {
  const by = q.get("by");
  if (by === "year" || by === "month") target.set("by", by);
}

function appendScope(target: URLSearchParams, scope: SearchScope | null) {
  if (!scope) return;
  if (scope.kind === "person") target.set("person", String(scope.id));
  else if (scope.kind === "album") target.set("album", String(scope.id));
  else if (scope.kind === "starred") target.set("starred", "1");
  else if (scope.kind === "trip") target.set("trip", `${scope.from}..${scope.to}`);
  else if (scope.kind === "folder") {
    target.set("folder", String(scope.id));
    if (scope.dir) target.set("dir", scope.dir);
  }
}

/** 清空搜索后回到原来的范围页（保留筛选条件）。 */
export function exitSearchUrl(path: string, q: URLSearchParams): string {
  const scope = readScope(path, q);
  const next = new URLSearchParams();
  appendFilters(next, q, scope?.kind === "trip");
  let base = "/";
  if (scope?.kind === "person") base = `/people/${scope.id}`;
  else if (scope?.kind === "album") base = `/albums/${scope.id}`;
  else if (scope?.kind === "starred") base = "/starred";
  else if (scope?.kind === "trip") {
    base = "/trip";
    next.set("from", scope.from);
    next.set("to", scope.to);
  } else if (scope?.kind === "folder") {
    next.set("view", "folders");
    next.set("folder", String(scope.id));
    if (scope.dir) next.set("dir", scope.dir);
  } else if (q.get("view") === "folders") {
    next.set("view", "folders");
  }
  if (scope?.kind !== "album" && scope?.kind !== "trip" && !next.has("view")) appendBy(next, q);
  return next.size ? `${base}?${next}` : base;
}

/** 在当前页面提交搜索时生成 /search 网址，保留范围与已选筛选条件。 */
export function searchUrl(text: string, path: string, q: URLSearchParams): string {
  const trimmed = text.trim();
  if (!trimmed) return exitSearchUrl(path, q);
  const scope = readScope(path, q);
  const next = new URLSearchParams();
  next.set("q", trimmed);
  appendScope(next, scope);
  // 从文件夹视图顶层进入搜索时记下 view=folders，清空搜索后回到文件夹视图而非时间线
  if (!scope && q.get("view") === "folders") next.set("view", "folders");
  // 旅行页的 from/to 写进 trip 范围，这样点掉旅行范围后不会残留旅行日期
  appendFilters(next, q, path === "/trip");
  if (path === "/archive") next.set("tucked", "only"); // 在归档页里搜，只找归档的
  if (!next.has("view")) appendBy(next, q);
  return `/search?${next}`;
}

/** 去掉搜索范围，改成在全部照片里找。 */
export function withoutScopeUrl(q: URLSearchParams): string {
  const next = new URLSearchParams(q);
  for (const key of ["person", "album", "starred", "trip", "folder", "dir", "photo"]) next.delete(key);
  return next.size ? `/search?${next}` : "/";
}

/** 把某个认出来的词改回普通词。 */
export function withPlainUrl(q: URLSearchParams, word: string): string {
  const next = new URLSearchParams(q);
  next.delete("photo");
  const folded = word.trim().toLowerCase();
  const exists = next.getAll("plain").some(p => p.trim().toLowerCase() === folded);
  if (folded && !exists) next.append("plain", word.trim());
  return `/search?${next}`;
}

export interface SearchPlan {
  filters: Filters;
  parts: UnderstandPart[];
  byMonth: boolean;
  canKeepAlbum: boolean;
  empty: boolean;
}

/** 合并筛选面板、范围、understand 拆出的条件与剩余词，得到传给接口的最终筛选条件。 */
export function buildSearch(understood: UnderstandResult, scope: SearchScope | null, narrowed: Filters, smart: boolean): SearchPlan {
  const filters: Filters = {};
  const qWords: string[] = [];

  for (const [k, v] of Object.entries(narrowed)) {
    if (v !== undefined && v !== "") filters[k] = v;
  }

  let from = typeof filters.date_from === "string" ? filters.date_from : undefined;
  let to = typeof filters.date_to === "string" ? filters.date_to : undefined;
  const intersectDate = (a?: string, b?: string) => {
    if (a && (!from || a > from)) from = a;
    if (b && (!to || b < to)) to = b;
  };

  if (scope?.kind === "person") filters.person_id = scope.id;
  else if (scope?.kind === "album") filters.album_id = scope.id;
  else if (scope?.kind === "starred") filters.starred = true;
  else if (scope?.kind === "trip") intersectDate(scope.from, scope.to);
  else if (scope?.kind === "folder") {
    filters.folder_id = scope.id;
    if (scope.dir) {
      filters.dir = scope.dir;
      filters.include_subfolders = true;
    }
  }

  for (const part of understood.parts) {
    for (const [k, v] of Object.entries(part.filters)) {
      if (v === undefined || v === "") continue;
      if (k === "q" && typeof v === "string") {
        qWords.push(v);
      } else if (k === "year" && typeof v === "number") {
        // 与旅行或筛选面板的日期范围同时存在时取交集，避免互相覆盖或忽略年份
        if (from !== undefined || to !== undefined) {
          const y = String(v).padStart(4, "0");
          intersectDate(`${y}-01-01`, `${y}-12-31`);
        } else {
          filters.year = v;
        }
      } else if (filters[k] === undefined) {
        filters[k] = v;
      } else if (k === "person_id" && filters.person_id !== v) {
        // 已限定在某个人物范围里又输入另一个人名：不覆盖范围，改为用文字共同命中两个人的合照
        qWords.push(part.label);
      }
    }
  }

  const empty = Boolean(from && to && from > to);
  if (from !== undefined) filters.date_from = from;
  if (to !== undefined) filters.date_to = to;

  const rest = understood.rest.trim();
  if (rest) {
    if (smart) filters.semantic = rest;
    else qWords.push(rest);
  }
  if (qWords.length) filters.q = qWords.join(" ");

  const byMonth = !filters.semantic;
  const canKeepAlbum = !empty && !filters.semantic && filters.album_id === undefined && Object.keys(filters).length > 0;
  return { filters, parts: understood.parts, byMonth, canKeepAlbum, empty };
}
