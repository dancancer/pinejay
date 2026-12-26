import type { ApiError } from "../api";
import { readStorage, writeStorage } from "./theme";

export interface UploadItem { file: File; state: "waiting" | "sending" | "saved" | "exists" | "failed"; sent: number; reason?: string }
export type UploadResult = { status: "saved"; folder_id: number; dir: string; name: string } | { status: "exists" };

export interface Transport {
  /** 逐个回答库里是不是已经有了。 */
  have(files: File[]): Promise<boolean[]>;
  put(file: File, batch: string, onSent: (bytes: number) => void, signal: AbortSignal): Promise<UploadResult>;
  /** 现在连不连得上服务端。 */
  alive(): Promise<boolean>;
  scan(): Promise<unknown>;
  /** 等一会儿；网络恢复时提前结束。 */
  pause(ms: number): Promise<void>;
}

// 和服务端 scan.py 认识的格式一致
const KINDS = "heic heif hif jpg jpeg png tif tiff webp arw pef dng x3f raf nef cr2 cr3 orf rw2 srw 3fr iiq nrw sr2 mp4 mov m4v mts m2ts mkv avi 3gp webm mxf insv".split(" ");
export const ACCEPT = ["image/heic", "image/heif", "image/jpeg", "image/png", "video/mp4", "video/quicktime", ...KINDS.map(k => `.${k}`)].join(",");
const known = (name: string) => KINDS.includes(name.split(".").at(-1)!.toLowerCase()) && name.includes(".");

const iphone = () => /iPhone|iPad/.test(navigator.userAgent) || /Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1; // iPad 自称是 Mac
/** iPhone 默认把 HEIC 转成 JPEG 再交给网页，accept 怎么写都一样，只能请用户在选照片时改。传来过 HEIC 就是改好了，不再提。 */
export const maybeConverted = (files: File[]) => iphone() && !readStorage("heic") && files.some(f => /\.jpe?g$/i.test(f.name));

const CHECK = 50, PARALLEL = 2, RETRIES = 2, SCAN_EVERY = 60_000, RECONNECT = 3000;
/** 换哪一张都会失败的原因，不必一张张试下去。 */
const HOPELESS = ["inbox_not_set", "folder_offline", "folder_not_writable", "not_authenticated", "forbidden"];

export function batchName(at = new Date()): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}.${two(at.getMinutes())}.${two(at.getSeconds())}`;
}

/** 上传队列。放在界面之外，换页时照样接着传。 */
export class Uploader {
  items: UploadItem[] = [];
  phase: "idle" | "sending" | "offline" | "done" = "idle";
  cancelled = false;
  /** 这批存在哪，至少存好一张才有。 */
  where: { folder: number; dir: string } | null = null;
  /** 催过几次扫描，界面据此去看有没有新照片。 */
  scans = 0;
  private batch = "";
  private stop = new AbortController();
  private hides = 0;
  private scannedAt = 0;
  private unscanned = false;
  private version = 0;
  private listeners = new Set<() => void>();

  constructor(private net: Transport) {}

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  snapshot = () => this.version;
  private changed() { this.version++; this.listeners.forEach(fn => fn()); }

  get active() { return this.phase === "sending" || this.phase === "offline"; }
  count(state: UploadItem["state"]) { return this.items.filter(x => x.state === state).length; }
  /** 传了百分之几，按字节算。 */
  get percent() {
    let done = 0, all = 0;
    for (const { file, state, sent } of this.items) { all += file.size; done += state === "waiting" ? 0 : state === "sending" ? Math.min(sent, file.size) : file.size; }
    return all ? Math.floor(done / all * 100) : 100;
  }
  get canRetry() { return !this.active && this.items.some(x => x.state === "failed" && x.reason !== "unsupported_file"); }

  start(files: File[]): Promise<void> {
    if (this.active || !files.length) return Promise.resolve();
    if (files.some(f => /\.hei[cf]$/i.test(f.name))) writeStorage("heic", "1");
    this.batch = batchName();
    this.where = null;
    this.items = files.map(file => known(file.name) ? { file, state: "waiting", sent: 0 } : { file, state: "failed", sent: 0, reason: "unsupported_file" });
    return this.run();
  }
  retry(): Promise<void> {
    if (!this.canRetry) return Promise.resolve();
    for (const x of this.items) if (x.state === "failed" && x.reason !== "unsupported_file") { x.state = "waiting"; x.reason = undefined; }
    return this.run();
  }
  cancel() { this.cancelled = true; this.stop.abort(); this.changed(); }
  clear() { if (!this.active) { this.items = []; this.phase = "idle"; this.changed(); } }
  /** 手机锁屏或切到别的应用时，正在传的会被系统掐断，那不算失败。 */
  hidden() { this.hides++; }

  private async run() {
    const { signal } = this.stop = new AbortController();
    this.cancelled = false;
    this.phase = "sending";
    this.scannedAt = Date.now();
    this.changed();
    const todo = this.items.filter(x => x.state === "waiting");
    for (let i = 0; i < todo.length && !signal.aborted; i += CHECK) {
      const group = todo.slice(i, i + CHECK);
      await this.skipKnown(group, signal);
      const queue = group.filter(x => x.state === "waiting");
      await Promise.all(Array.from({ length: PARALLEL }, async () => {
        for (let item; !signal.aborted && (item = queue.shift());) await this.send(item, signal);
      }));
    }
    await this.scan();
    this.phase = "done";
    this.changed();
  }

  private async skipKnown(group: UploadItem[], signal: AbortSignal) {
    for (;;) {
      try {
        const have = await this.net.have(group.map(x => x.file));
        group.forEach((x, i) => { if (have[i]) x.state = "exists"; });
        this.changed();
        return;
      } catch (e) {
        // 查不了也不要紧，服务端收到后还会再查一遍
        if (signal.aborted || (e as ApiError).status !== 0 || !await this.reconnected(signal)) return;
      }
    }
  }

  /** 连得上就返回 false；连不上就一直等到连上，返回 true。 */
  private async reconnected(signal: AbortSignal) {
    if (await this.net.alive()) return false;
    this.phase = "offline";
    this.changed();
    while (!signal.aborted) {
      await this.net.pause(RECONNECT);
      if (await this.net.alive()) break;
    }
    this.phase = "sending";
    this.changed();
    return true;
  }

  private async send(item: UploadItem, signal: AbortSignal) {
    for (let failures = 0; !signal.aborted;) {
      const hides = this.hides;
      item.state = "sending";
      item.sent = 0;
      this.changed();
      try {
        const got = await this.net.put(item.file, this.batch, n => { item.sent = n; this.changed(); }, signal);
        item.state = got.status;
        if (got.status === "saved") { this.where = { folder: got.folder_id, dir: got.dir }; this.unscanned = true; }
        this.changed();
        if (Date.now() - this.scannedAt > SCAN_EVERY) await this.scan();
        return;
      } catch (e) {
        if (signal.aborted) break;
        const { status, code } = e as ApiError;
        // 没有错误码的 502 之类是中间的反向代理说的，服务端没在运行，和断网一样
        if ((status === 0 || status > 501 && code === "internal_error") && (await this.reconnected(signal) || hides !== this.hides)) continue;
        if (HOPELESS.includes(code)) {
          for (const x of this.items) if (x.state === "waiting" || x.state === "sending") { x.state = "failed"; x.reason = code; }
          this.stop.abort();
          return;
        }
        // 4xx 和磁盘满是文件或磁盘的问题，再传一遍也一样
        if (++failures > RETRIES || status >= 400 && status < 500 || code === "disk_full") {
          item.state = "failed";
          item.reason = code;
          this.changed();
          return;
        }
        await this.net.pause(1000 * failures);
      }
    }
    if (item.state === "sending") item.state = "waiting";
  }

  /** 很多张时隔一段催一次扫描，让照片陆续出现。 */
  private async scan() {
    if (!this.unscanned) return;
    this.unscanned = false;
    this.scannedAt = Date.now();
    await this.net.scan().catch(() => {}); // 催不动也没关系，服务端到点会自己扫
    this.scans++;
    this.changed();
  }
}
