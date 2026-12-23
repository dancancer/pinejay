import type { Album, Facets, Filters, Folder, Library, MapPoint, MonthCount, CopyGroups, Person, PhotoDetail, PhotoPage, Scan } from "./types";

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
    if (value === undefined || value === "" || value === false && key !== "available" && key !== "has_place") continue;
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
      ...(body === undefined ? {} : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError("offline", "连不上 Pinejay 服务", 0);
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const e = data?.error;
    if (response.status === 401 && e?.code === "not_authenticated") signedOut.dispatchEvent(new Event("change"));
    throw new ApiError(e?.code ?? "internal_error", e?.message ?? `HTTP ${response.status}`, response.status, e?.details);
  }
  return data as T;
}

const get = <T,>(path: string, signal?: AbortSignal) => call<T>("GET", path, undefined, signal);

export const api = {
  session: () => get<{ authenticated: boolean; mode: "token" | "password" }>("/session"),
  signIn: (password: string) => call<unknown>("POST", "/session", { password }),
  signOut: () => call<unknown>("DELETE", "/session"),
  library: () => get<Library>("/library"),

  timeline: (f: Filters, signal?: AbortSignal) => get<{ total: number; months: MonthCount[] }>(`/photos/timeline${query(f)}`, signal),
  photos: (f: Filters, signal?: AbortSignal) => get<PhotoPage>(`/photos${query(f)}`, signal),
  photo: (id: number, signal?: AbortSignal) => get<PhotoDetail>(`/photos/${id}`, signal),
  edit: (id: number, change: Record<string, unknown>) => call<PhotoDetail>("PATCH", `/photos/${id}`, change),
  star: (photo_ids: number[], starred: boolean) => call<unknown>("POST", "/photos/star", { photo_ids, starred }),
  map: (f: Filters, signal?: AbortSignal) => get<{ points: MapPoint[]; total: number; without_place: number }>(`/photos/map${query(f)}`, signal),
  facets: () => get<Facets>("/photos/facets"),

  albums: () => get<{ albums: Album[] }>("/albums").then(r => r.albums),
  createAlbum: (title: string, photo_ids: number[] = []) => call<Album>("POST", "/albums", { title, photo_ids }),
  editAlbum: (id: number, change: { title?: string; cover_photo_id?: number | null }) => call<Album>("PATCH", `/albums/${id}`, change),
  deleteAlbum: (id: number) => call<unknown>("DELETE", `/albums/${id}`),
  addToAlbum: (id: number, photo_ids: number[]) => call<Album & { added: number }>("POST", `/albums/${id}/photos`, { photo_ids }),
  removeFromAlbum: (id: number, photo_ids: number[]) => call<unknown>("POST", `/albums/${id}/photos/remove`, { photo_ids }),

  copies: (offset: number) => get<CopyGroups>(`/copies${query({ offset })}`),
  people: (hidden: boolean) => get<{ people: Person[] }>(`/people${query({ hidden })}`).then(r => r.people),
  person: (id: number) => get<Person>(`/people/${id}`),
  editPerson: (id: number, change: { name?: string | null; hidden?: boolean }) => call<Person>("PATCH", `/people/${id}`, change),
  mergePeople: (id: number, person_ids: number[]) => call<Person>("POST", `/people/${id}/merge`, { person_ids }),
  notPerson: (id: number, photo_ids: number[]) => call<Person>("POST", `/people/${id}/remove`, { photo_ids }),

  folders: () => get<{ folders: Folder[] }>("/folders").then(r => r.folders),
  addFolder: (path: string) => call<Folder>("POST", "/folders", { path }),
  removeFolder: (id: number) => call<unknown>("DELETE", `/folders/${id}`),
  browse: (path?: string) => get<{ path: string; parent: string | null; folders: { name: string; path: string }[] }>(`/folders/browse${query({ path })}`),

  scan: () => get<Scan>("/scan"),
  startScan: (accept_missing?: number[]) => call<unknown>("POST", "/scan", accept_missing ? { accept_missing } : {}),
  settings: () => get<Record<string, unknown>>("/settings"),
  saveSettings: (change: Record<string, unknown>) => call<Record<string, unknown>>("PATCH", "/settings", change),
  testVision: () => call<{ models?: string[] }>("POST", "/settings/vision/test", {}),
};
