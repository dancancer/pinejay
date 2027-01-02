export type TakenSource = "camera" | "manual" | "clock" | "zone" | "folder" | "file";
export type SessionRole = "owner" | "family";
export const permissions = ["upload", "download", "star", "albums", "info"] as const;
export type Permission = typeof permissions[number];
export interface FamilyRole { id: number; name: string; can: Permission[]; created_at: string }
export interface SessionInfo { authenticated: boolean; mode: "token" | "password"; role?: SessionRole | null; can: Permission[]; role_name?: string }
export interface Share { id: number; token: string; url: string; album_id: number; album_title: string; allow_download: boolean; allow_video?: boolean; created_at: string; expires_at: string | null; hidden_photos?: number }
export interface SharedVideo { status?: "ready" | "pending" | "failed"; duration: number | null; playable: boolean; blocked?: boolean; parts: VideoPart[]; original?: { size: number; parts: VideoPart[] } | null }
export interface SharedDownload { id: number; kind: string; ext: string; size: number; url: string }
export interface SharedPhoto { id: number; width: number | null; height: number | null; date: string; is_video: boolean; color: string | null; small_url: string | null; thumb_url: string | null; preview_url: string | null; video?: SharedVideo | null; available?: boolean; downloads?: SharedDownload[] }
export interface SharedAlbumInfo { title: string; photos: number; allow_download: boolean; allow_video?: boolean }
export interface SharedPhotoPage { photos: SharedPhoto[]; next_cursor: string | null; total?: number }
export type PlaceSource = "gps" | "manual" | "nearby" | "model";

export type AdjustField = "exposure" | "temperature" | "tint" | "highlights" | "shadows" | "black_point" | "white_point" | "vibrance";

export interface VideoPart { url: string; duration: number | null }
export interface VideoInfo {
  status?: "ready" | "pending" | "failed";
  duration: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  codec: string | null;
  hdr: string | null;
  playable: boolean;
  parts: VideoPart[];
  original?: { size: number; parts: VideoPart[] } | null;
  /** 只给主人：放不动的视频能不能提前生成小视频、排队了没有 */
  small?: { state: "none" | "queued" | "working" | "paused" | "failed"; message?: string } | null;
}
export interface SmallFolder { folder_id: number; dir: string; name: string; total: number; done: number; failed: number; unread: number; bytes: number }
export interface SmallVideos {
  available: boolean; paused: boolean; limit_gb: number; used_bytes: number; free_bytes: number | null; folder: string;
  state: { state: string; name?: string; progress?: number }; folders: SmallFolder[];
}
export interface SmallEstimate { videos: number; done: number; unread: number; duration: number; bytes: number; seconds: number | null; selected: boolean }

export interface Photo {
  id: number;
  taken: { at: string; source: TakenSource; inferred: boolean };
  width: number | null;
  height: number | null;
  starred: boolean;
  tucked?: boolean;
  available: boolean;
  has_raw: boolean;
  adjusted: boolean;
  edited: boolean;
  burst: number;
  description: string | null;
  place_name: string | null;
  place_inferred: boolean;
  small_url: string | null;
  thumb_url: string | null;
  preview_url: string | null;
  large_url?: string | null;
  color: string | null;
  video?: VideoInfo | null;
  score?: number;
  file?: { id: number; name: string; kind: string; size: number; fingerprint?: string | null; download_url: string } | null;
}

export interface Place {
  lat: number | null; lon: number | null;
  country: string | null; province: string | null; city: string | null;
  source: PlaceSource; inferred: boolean; name_inferred?: boolean;
}
export interface PlaceCandidate { country: string | null; province: string | null; city: string | null; name: string }
export interface PlaceInput { country?: string | null; province?: string | null; city?: string | null; lat?: number | null; lon?: number | null }
export interface CorrectBeforeItem { photo_id: number; taken_at?: string | null; place?: PlaceInput | null }
export interface CorrectResult { changed: number; skipped: number; before: CorrectBeforeItem[] }

export interface PhotoFile { id: number; rel_path: string; kind: string; role: string; size: number; download_url: string }
export interface PhotoEdit {
  file_id?: number;
  file_name?: string;
  version?: number;
  seq?: number;
  fingerprint?: string;
  summary: { look?: string | null; monochrome?: boolean; hdr?: boolean; local_adjustments?: boolean; crop_aspect?: string | null } | null;
  updated_at: string;
}
export interface PhotoRender {
  version: number;
  current: boolean;
  full: boolean;
  width: number;
  height: number;
  size: number;
  download_url: string | null;
}

export interface PhotoDetail extends Omit<Photo, "description" | "taken"> {
  taken: Photo["taken"] & { camera_at: string | null; automatic_at: string | null };
  description: { text: string; source: "model" | "manual"; inferred: boolean; model_text?: string | null } | null;
  added_at: string;
  /** download_edge 为空时下载的是全尺寸图，否则是长边这么多像素的图。 */
  adjustment: { keep_original: boolean; changes: { field: AdjustField; value: number }[]; download_url: string; download_edge: number | null } | null;
  edits: PhotoEdit[];
  render: PhotoRender | null;
  place: Place | null;
  camera: { name: string | null; lens: string | null; focal_mm: number | null; focal35_mm: number | null; fnumber: number | null; exposure_s: number | null; iso: number | null; width: number | null; height: number | null };
  tags: Record<string, unknown> | null;
  folder: { id: number; name?: string; path?: string; dir: string };
  files: PhotoFile[];
  album_ids: number[];
  people: { id: number; name: string | null }[];
  copies: CopyPlace[];
  similar: { burst: Photo[]; burst_start: number; burst_total: number; burst_cover: number | null; small: CopyPlace[] };
}

export interface PhotoPage { photos: Photo[]; next_cursor: string | null; total?: number; has_videos?: boolean; less_similar?: number; less_similar_cursor?: string | null }
export interface MemoryItem { year: number; years_ago: number; photo: Photo }
export interface MemoriesData { date: string; mode: "exact" | "nearby" | "empty"; items: MemoryItem[] }
export interface MonthCount { month: string; count: number; photos?: Highlight[] }
/** 按年、按月看时的一张代表照片，只带小图要用的。 */
export interface Highlight { id: number; taken_at: string; small_url: string | null; color: string | null; video: { duration: number | null } | null }
export type Zoom = "year" | "month";
export interface Album { id: number; description?: string; title: string; photos: number; not_found: number; cover_photo_id: number | null; cover_url?: string | null; cover_chosen: boolean; taken_from?: string | null; taken_to?: string | null; filters: Filters | null }
export interface Trip { title: string; from: string; to: string; photos: number; cover_photo_id: number; cover_url?: string | null }
export interface CopyPlace { photo_id: number; path: string; name: string; files: number; bytes: number }
export interface CopyGroups { groups: { photo: Photo; kept: CopyPlace; copies: CopyPlace[] }[]; total: number; photos: number; bytes: number }
export interface Person { id: number; name: string | null; hidden: boolean; photos: number; face_url: string | null }
export interface TogetherPerson { id: number; name: string; photos: number; face_url: string | null }
export interface Folder { id: number; path?: string; name: string; exclude?: string[]; family_hidden?: boolean; photos: number; has_videos?: boolean; cover_photo_id?: number | null; cover_thumb_url?: string | null; status: "pending" | "online" | "offline" | "suspicious"; message?: string | null }
export interface FolderChild { name: string; dir: string; photos: number; direct_photos: number; has_children: boolean; has_videos?: boolean; cover_photo_id: number | null; cover_thumb_url: string | null }
export interface FolderChildren { folder_id: number; dir: string; status: Folder["status"]; photos: number; direct_photos: number; has_videos?: boolean; children: FolderChild[] }
export interface Progress { done?: number; total?: number; failed?: number; enabled?: boolean }
export interface Scan {
  running: boolean; stage: string | null; next_scan_at: string | null; disk_low?: boolean;
  last_finished: { at: string; ok: boolean; stopped: boolean; added: number; changed: number; removed: number } | null;
  video?: { running: boolean; stage: string | null; started_at?: string | null };
  progress: { photos: number; small?: { failed: number } } & Record<"identify" | "meta" | "preview" | "embed" | "vision" | "adjust" | "people" | "large", Progress>;
  insight: { running: boolean; stage: string | null; paused: boolean; waiting_for_model: string | null; people_problem: string | null; semantic_problem: string | null; preview_problem?: string | null; adjust_problem?: string | null;
    semantic_download: { done: number; total: number } | null; semantic_device: { on: "gpu" | "cpu"; reason: string | null } | null };
  relief: { top: number; download: { done: number; total: number } | null; problem: string | null };
}
export type ScanChangeKind = "added" | "moved" | "missing";
export type ScanCategory = "raw" | "jpeg" | "video";
export interface ScanCountBucket { raw: number; jpeg: number; video: number; total: number }
export interface ScanReportSummary {
  id: number; created_at: string; initial: boolean;
  counts: Record<ScanChangeKind, ScanCountBucket>;
  omitted: Record<ScanChangeKind, number>;
  omitted_total: number;
}
export interface ScanReportItem {
  change: ScanChangeKind; category: ScanCategory;
  folder_id: number; folder_name: string; rel_path: string;
  from_folder_id: number | null; from_folder_name: string | null; from_rel_path: string | null;
  photo_id: number | null; thumb_url: string | null;
}
export interface ScanReportDetail extends ScanReportSummary {
  change: ScanChangeKind | null; total_listed: number; items: ScanReportItem[];
}
export type CompareGroup = "only_left" | "only_right" | "unreadable";
export type CompareSideInput = { folder_id: number; dir?: string } | { path: string };
export interface CompareSideInfo { path: string; label: string; folder_id: number | null; dir: string }
export interface CompareStatus {
  id?: string;
  status: "idle" | "running" | "done" | "cancelled" | "error";
  stage?: "walking" | "comparing" | "done";
  left?: CompareSideInfo;
  right?: CompareSideInfo;
  started_at?: string;
  finished_at?: string | null;
  error?: string | null;
  progress?: { scanned_left: number; scanned_right: number; hash_done: number; hash_total: number; reused: number };
  counts?: { left_total: number; right_total: number; only_left: number; only_right: number; same_path: number; different_path: number; unreadable: number };
}
export interface CompareItem { rel_path: string; size?: number; side?: "left" | "right"; reason?: string }
export interface CompareItemsPage { id: string; group: CompareGroup; total: number; items: CompareItem[] }
export type Stage = "identify" | "meta" | "preview" | "embed" | "vision" | "people" | "adjust" | "large";
export interface SettingsData {
  scan_interval_minutes: number; home_timezone: string; camera_clock: "local" | "home"; analysis_paused: boolean;
  auto_adjust: boolean; adjust_url: string; adjust_key_set: boolean; people_enabled: boolean; semantic_enabled: boolean; semantic_model: "standard" | "accurate"; guess_places: boolean; group_similar: boolean; tuck_screenshots: boolean; map_relief: "auto" | "on" | "off"; todo_album_id: number | null; inbox_folder_id: number | null;
  vision_enabled: boolean; vision_base_url: string; vision_model: string; vision_api_key_set: boolean; vision_extra_body: Record<string, unknown>; vision_concurrency: number;
}
export interface ClockRule { model: string; offset_s: number; dir?: string; from?: string; to?: string; numbers?: [number, number][]; note?: string }
export interface ClockScope { scope: "day" | "folder" | "camera"; photos: number }
export interface Problems { problems: { photo_id: number; stage: Stage; message: string | null; rel_path: string | null }[]; total: number }
export interface LastRestore { id: string | null; name: string; ok: boolean; reason: string | null; at: string }
export interface Backups { folder: string; backups: { name: string; size: number }[]; last_restore?: LastRestore | null }
export interface Token { id: number; name: string; created_at: string; seen_at: string }
export interface MapPoint { count: number; lat: number; lon: number; inferred: boolean; photo_id: number; thumb_url?: string | null; bbox: string }
export interface Facets { cameras: Facet[]; lenses: Facet[]; years: Facet[]; tucked?: number }
export interface Facet { value: string | number; count: number }
export interface Library { version: string; library_id: string; rawlab_connected: boolean; photos: number; videos?: number; tucked?: number; copies: number; todo_album_id: number | null; inbox_folder_id: number | null; features: { semantic_search: "ready" | "preparing" | "off" | "not_installed"; vision: "ready" | "off"; people: "ready" | "off" | "not_installed"; auto_adjust: "ready" | "off" | "not_installed"; place_names: boolean | string; metadata_reader: string } }
export interface UpdateCheck { current: string; status: "up_to_date" | "update_available" | "no_releases"; latest: string | null; url: string | null }

/** 与接口的筛选参数同名；数组表示可重复的参数。 */
export type Filters = Record<string, string | number | boolean | string[] | number[] | undefined>;
export type UnderstandKind = "person" | "place" | "year" | "camera" | "file";
export interface UnderstandPart { text: string; kind: UnderstandKind; label: string; filters: Filters }
export interface UnderstandResult { parts: UnderstandPart[]; rest: string }
