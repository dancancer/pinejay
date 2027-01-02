import { lang, t } from "./i18n";
import type { Trip, Album, FamilyRole, Permission, Backups, ClockRule, ClockScope, CompareGroup, CompareItemsPage, CompareSideInput, CompareStatus, CorrectBeforeItem, CorrectResult, Problems, SessionInfo, SettingsData, Share, SmallEstimate, SmallVideos, Token, Facets, Filters, Folder, FolderChildren, Library, MapPoint, MemoriesData, MonthCount, CopyGroups, Person, PhotoDetail, PhotoPage, PlaceCandidate, PlaceInput, Scan, ScanChangeKind, ScanReportDetail, ScanReportSummary, TogetherPerson, UnderstandResult, UpdateCheck, Zoom } from "./types";
import type { UploadResult } from "./lib/uploads";

export class ApiError extends Error {
  constructor(readonly code: string, message: string, readonly status: number, readonly details: Record<string, unknown> = {}) {
    super(message);
  }
}

/** 登录失效时通知最外层换到登录页。 */
export const signedOut = new EventTarget();

export function query(params: Filters): string {
  const q = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    if (value === "" && key !== "dir") continue;
    if (value === false && key !== "available" && key !== "has_place" && key !== "include_subfolders") continue;
    for (const v of Array.isArray(value) ? value : [value]) q.append(key, String(v));
  }
  const text = q.toString();
  return text && `?${text}`;
}

async function call<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method, signal, credentials: "same-origin",
      headers: { "Accept-Language": lang, ...(body !== undefined && { "Content-Type": "application/json" }) }, // 地名按界面的语言给
      ...(body !== undefined && { body: JSON.stringify(body) }),
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError("offline", "连不上 RawLab Photos 服务", 0);
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) throw failure(response.status, data, path !== "/session");
  return data as T;
}

function failure(status: number, data: { error?: { code: string; message: string; details?: Record<string, unknown> } } | null, notify = true): ApiError {
  const e = data?.error;
  if (notify && ((status === 401 && e?.code === "not_authenticated") || (status === 403 && e?.code === "forbidden"))) signedOut.dispatchEvent(new Event("change"));
  const code = e?.code ?? "internal_error";
  const desktop = typeof window !== "undefined" && !!window.pinejayDesktop;
  const message = code === "disk_full"
    ? t.diskFull
    : e?.code === "internal_error"
      ? (desktop ? t.serverErrorDesktop : t.serverError)
      : (e?.message ?? `HTTP ${status}`);
  return new ApiError(code, message, status, e?.details);
}

const STALLED = 30_000;
/** 传一个文件。要显示传了多少，fetch 做不到，所以用 XMLHttpRequest。 */
export function putUpload(file: File, batch: string, onSent: (bytes: number) => void, signal: AbortSignal): Promise<UploadResult> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    // 换了网络时连接可能一直挂着不报错，半分钟没动静就当断了
    let timer = 0;
    const watch = () => { clearTimeout(timer); timer = window.setTimeout(() => xhr.abort(), STALLED); };
    const q = new URLSearchParams({ batch, name: file.name, ...(file.lastModified > 0 && { modified: String(Math.floor(file.lastModified)) }) });
    xhr.open("PUT", `/api/v1/uploads?${q}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.responseType = "json";
    xhr.upload.onprogress = e => { onSent(e.loaded); watch(); };
    xhr.upload.onload = () => clearTimeout(timer);
    xhr.onload = () => { if (xhr.status === 200 && xhr.response) resolve(xhr.response as UploadResult); else reject(failure(xhr.status, xhr.response)); };
    xhr.onerror = xhr.onabort = () => reject(new ApiError("offline", "连不上 RawLab Photos 服务", 0));
    xhr.onloadend = () => { clearTimeout(timer); signal.removeEventListener("abort", stop); };
    const stop = () => xhr.abort();
    signal.addEventListener("abort", stop);
    watch();
    xhr.send(file);
  });
}

const get = <T,>(path: string, signal?: AbortSignal) => call<T>("GET", path, undefined, signal);

export const api = {
  session: () => get<SessionInfo>("/session"),
  signIn: (password: string) => call<unknown>("POST", "/session", { password }),
  signOut: () => call<unknown>("DELETE", "/session"),
  roles: () => get<{ roles: FamilyRole[] }>("/roles").then(r => r.roles),
  saveRole: (id: number | undefined, data: { name: string; password?: string; can: Permission[] }) =>
    call<FamilyRole>(id ? "PATCH" : "POST", id ? `/roles/${id}` : "/roles", data),
  deleteRole: (id: number) => call<void>("DELETE", `/roles/${id}`),
  library: () => get<Library>("/library"),

  timeline: (f: Filters, signal?: AbortSignal) => get<{ total: number; has_videos?: boolean; months: MonthCount[] }>(`/photos/timeline${query(f)}`, signal),
  highlights: (by: Zoom, f: Filters, signal?: AbortSignal) => get<{ total: number; has_videos?: boolean; months: MonthCount[] }>(`/photos/highlights${query({ by, ...f })}`, signal),
  memories: (date: string, signal?: AbortSignal) => get<MemoriesData>(`/photos/memories${query({ date })}`, signal),
  photos: (f: Filters, signal?: AbortSignal) => get<PhotoPage>(`/photos${query(f)}`, signal),
  photo: (id: number, signal?: AbortSignal) => get<PhotoDetail>(`/photos/${id}`, signal),
  edit: (id: number, change: Record<string, unknown>) => call<PhotoDetail>("PATCH", `/photos/${id}`, change),
  star: (photo_ids: number[], starred: boolean) => call<unknown>("POST", "/photos/star", { photo_ids, starred }),
  correct: (body: { photo_ids: number[]; place: PlaceInput; skip_gps?: boolean } | { photo_ids: number[]; shift_s: number } | { photo_ids: number[]; date: string } | { photo_ids: number[]; reset: true } | { before: CorrectBeforeItem[] }) =>
    call<CorrectResult>("POST", "/photos/correct", body),
  tuck: (photo_ids: number[], tucked: boolean) => call<unknown>("POST", "/photos/tuck", { photo_ids, tucked }),
  map: (f: Filters, signal?: AbortSignal) => get<{ points: MapPoint[]; total: number; without_place: number; relief?: number }>(`/photos/map${query(f)}`, signal),
  places: (q: string, signal?: AbortSignal) => get<{ places: PlaceCandidate[] }>(`/places${query({ q })}`, signal).then(r => r.places),
  facets: () => get<Facets>("/photos/facets"),
  understand: (q: string, plain: string[] = [], signal?: AbortSignal) => get<UnderstandResult>(`/photos/understand${query({ q, ...(plain.length && { plain }) })}`, signal),

  albums: () => get<{ albums: Album[] }>("/albums").then(r => r.albums),
  createAlbum: (title: string, photo_ids: number[] = []) => call<Album>("POST", "/albums", { title, photo_ids }),
  createAutoAlbum: (title: string, filters: Filters) => call<Album>("POST", "/albums", { title, filters }),
  trips: () => get<{ trips: Trip[] }>("/trips").then(r => r.trips),
  editAlbum: (id: number, change: { title?: string; description?: string; cover_photo_id?: number | null }) => call<Album>("PATCH", `/albums/${id}`, change),
  deleteAlbum: (id: number) => call<unknown>("DELETE", `/albums/${id}`),
  addToAlbum: (id: number, photo_ids: number[]) => call<Album & { added: number }>("POST", `/albums/${id}/photos`, { photo_ids }),
  orderAlbums: (album_ids: number[]) => call<{ albums: Album[] }>("PUT", "/albums/order", { album_ids }),
  moveInAlbum: (id: number, photo_ids: number[], before: number | null) => call<Album>("POST", `/albums/${id}/photos/move`, { photo_ids, before }),
  removeFromAlbum: (id: number, photo_ids: number[]) => call<unknown>("POST", `/albums/${id}/photos/remove`, { photo_ids }),
  shares: (albumId?: number) => get<{ shares: Share[] }>(`/shares${albumId ? query({ album_id: albumId }) : ""}`).then(r => r.shares),
  albumShares: (albumId: number) => get<{ shares: Share[]; hidden_photos?: number; has_videos?: boolean }>(`/shares${query({ album_id: albumId })}`),
  createShare: (albumId: number, expires_days: number | null, allow_download: boolean, allow_video = false) => call<Share>("POST", `/albums/${albumId}/shares`, { expires_days, allow_download, allow_video }),
  deleteShare: (id: number) => call<void>("DELETE", `/shares/${id}`),

  copies: (offset: number) => get<CopyGroups>(`/copies${query({ offset })}`),
  people: (hidden: boolean) => get<{ people: Person[] }>(`/people${query({ hidden })}`).then(r => r.people),
  person: (id: number) => get<Person>(`/people/${id}`),
  personTogether: (id: number, withIds: number[] = [], signal?: AbortSignal) => get<{ people: TogetherPerson[] }>(`/people/${id}/together${withIds.length ? query({ with: withIds }) : ""}`, signal).then(r => r.people),
  editPerson: (id: number, change: { name?: string | null; hidden?: boolean }) => call<Person>("PATCH", `/people/${id}`, change),
  mergePeople: (id: number, person_ids: number[]) => call<Person>("POST", `/people/${id}/merge`, { person_ids }),
  notPerson: (id: number, photo_ids: number[]) => call<Person>("POST", `/people/${id}/remove`, { photo_ids }),

  folders: () => get<{ folders: Folder[] }>("/folders").then(r => r.folders),
  folderChildren: (id: number, dir = "", signal?: AbortSignal) => get<FolderChildren>(`/folders/${id}/children${dir ? query({ dir }) : ""}`, signal),
  addFolder: (path: string) => call<Folder>("POST", "/folders", { path }),
  editFolder: (id: number, change: { path?: string; name?: string; exclude?: string[]; family_hidden?: boolean }) => call<Folder>("PATCH", `/folders/${id}`, change),
  checkFolder: (id: number, path: string) => call<{ checked: number; found: number; missing: string[] }>("POST", `/folders/${id}/check`, { path }),
  addExclude: (id: number, path: string) => call<Folder>("POST", `/folders/${id}/exclude`, { path }),
  removeFolder: (id: number) => call<unknown>("DELETE", `/folders/${id}`),
  browse: (path?: string, parent?: boolean) => get<{ path: string; parent: string | null; folders: { name: string; path: string }[] }>(`/folders/browse${query({ path, ...(parent && { parent: true }) })}`),
  compareStatus: () => get<CompareStatus>("/folders/compare"),
  startCompare: (left: CompareSideInput, right: CompareSideInput) => call<CompareStatus>("POST", "/folders/compare", { left, right }),
  cancelCompare: () => call<CompareStatus>("POST", "/folders/compare/cancel", {}),
  compareItems: (group: CompareGroup, offset = 0, limit = 100) => get<CompareItemsPage>(`/folders/compare/items${query({ group, offset, limit })}`),

  health: () => call<unknown>("GET", "/health", undefined, AbortSignal.timeout(5000)),
  inLibrary: (fingerprints: string[]) => call<{ matches: Record<string, unknown[] | boolean> }>("POST", "/files/lookup", { fingerprints, on_disk: true }).then(r => r.matches),

  scan: () => get<Scan>("/scan"),
  startScan: (accept_missing?: number[]) => call<unknown>("POST", "/scan", accept_missing ? { accept_missing } : {}),
  scanReports: () => get<{ reports: ScanReportSummary[] }>("/scan/reports").then(r => r.reports),
  scanReport: (id: number, change?: ScanChangeKind, offset = 0, limit = 100) => get<ScanReportDetail>(`/scan/reports/${id}${query({ change, offset, limit })}`),
  settings: () => get<SettingsData>("/settings"),
  saveSettings: (change: Record<string, unknown>) => call<SettingsData>("PATCH", "/settings", change),
  clockScopes: (id: number) => get<{ scopes: ClockScope[] }>(`/photos/${id}/clock`).then(r => r.scopes),
  fixClock: (id: number, taken_at: string, scope: string) => call<PhotoDetail>("POST", `/photos/${id}/clock`, { taken_at, scope }),
  clockRules: () => get<{ rules: ClockRule[] }>("/clock-rules").then(r => r.rules),
  saveClockRules: (rules: ClockRule[]) => call<unknown>("PUT", "/clock-rules", { rules }),
  problems: () => get<Problems>("/problems?limit=100"),
  retryProblems: () => call<unknown>("POST", "/problems/retry", {}),
  backups: (signal?: AbortSignal) => get<Backups>("/backups", signal),
  makeBackup: () => call<unknown>("POST", "/backups", {}),
  restoreBackup: (name: string) => call<{ name: string; id: string }>("POST", "/backups/restore", { name }),
  checkUpdates: () => call<UpdateCheck>("POST", "/updates/check", {}),
  tokens: () => get<{ tokens: Token[] }>("/tokens").then(r => r.tokens),
  createToken: (name: string) => call<{ name: string; token: string }>("POST", "/tokens", { name }),
  deleteToken: (id: number) => call<void>("DELETE", `/tokens/${id}`),
  testVision: (model?: string) => call<{ models: string[] }>("POST", "/settings/vision/test", model ? { model } : {}),
  testAdjust: (service: { adjust_url: string; adjust_key?: string }) => call<{ parallel: number }>("POST", "/settings/adjust/test", service),
  smallVideos: () => get<SmallVideos>("/small-videos"),
  smallEstimate: (folder_id: number, dir: string, measure = false, signal?: AbortSignal) => get<SmallEstimate>(`/small-videos/estimate${query({ folder_id, dir, ...(measure && { measure: true }) })}`, signal),
  smallSelect: (folder_id: number, dir: string) => call<SmallVideos>("POST", "/small-videos/folders", { folder_id, dir }),
  smallUnselect: (folder_id: number, dir: string) => call<SmallVideos>("POST", "/small-videos/folders/remove", { folder_id, dir }),
  smallClear: () => call<SmallVideos>("POST", "/small-videos/clear", {}),
};
