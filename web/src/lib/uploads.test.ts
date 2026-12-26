import { expect, test, vi } from "vitest";
import { ApiError } from "../api";
import { ACCEPT, batchName, maybeConverted, Uploader, type Transport, type UploadResult } from "./uploads";

vi.mock("../i18n", () => ({ lang: "zh", t: {} }));

const file = (name: string, size = 100) => new File([new Uint8Array(size)], name);
const files = (n: number) => Array.from({ length: n }, (_, i) => file(`IMG_${i}.HEIC`));
const lost = () => new ApiError("offline", "", 0);

/** 假的服务端。behave 决定每次上传怎样，不给就存好。 */
function setup(behave: (name: string, turn: number, signal: AbortSignal) => Promise<UploadResult | void> | void = () => {}, more: Partial<Transport> = {}) {
  const log = { puts: [] as string[], batches: new Set<string>(), scans: 0, pauses: [] as number[], most: 0 };
  let now = 0;
  const turns = new Map<string, number>();
  const net: Transport = {
    have: async list => list.map(() => false),
    async put(f, batch, onSent, signal) {
      log.puts.push(f.name); log.batches.add(batch);
      log.most = Math.max(log.most, ++now);
      const turn = (turns.get(f.name) ?? 0) + 1;
      turns.set(f.name, turn);
      try {
        onSent(f.size / 2);
        await Promise.resolve();
        return await behave(f.name, turn, signal) ?? { status: "saved", folder_id: 7, dir: batch, name: f.name };
      } finally { now--; }
    },
    alive: async () => true,
    scan: async () => { log.scans++; },
    pause: async ms => { log.pauses.push(ms); },
    ...more,
  };
  return { u: new Uploader(net), log };
}
const states = (u: Uploader) => u.items.map(x => x.state);

test("传完一批：同时两个，最后催一次扫描，记得存在哪", async () => {
  const { u, log } = setup();
  const seen: number[] = [];
  u.subscribe(() => seen.push(u.percent));
  await u.start(files(5));
  expect(u.phase).toBe("done");
  expect(u.count("saved")).toBe(5);
  expect(log.most).toBe(2);
  expect(log.scans).toBe(1);
  expect([...log.batches]).toEqual([u.where!.dir]);
  expect(u.where).toEqual({ folder: 7, dir: expect.stringMatching(/^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d$/) });
  expect(seen).toEqual([...seen].sort((a, b) => a - b)); // 进度不往回跳
  expect(seen.at(-1)).toBe(100);
});

test("库里已有的不传；全都有时不扫描，也没有可看的", async () => {
  const { u, log } = setup(undefined, { have: async list => list.map(f => f.name !== "IMG_1.HEIC") });
  await u.start(files(3));
  expect(states(u)).toEqual(["exists", "saved", "exists"]);
  expect(log.puts).toEqual(["IMG_1.HEIC"]);
  const all = setup(async () => ({ status: "exists" }));
  await all.u.start(files(2));
  expect([all.u.count("exists"), all.u.where, all.log.scans]).toEqual([2, null, 0]);
});

test("查不了有没有时照样传，由服务端再查", async () => {
  const { u } = setup(undefined, { have: async () => { throw new ApiError("internal_error", "", 500); } });
  await u.start(files(2));
  expect(u.count("saved")).toBe(2);
});

test("断网时停住，连上后接着传，不算失败次数", async () => {
  let online = true, checks = 0;
  const phases: string[] = [];
  const { u, log } = setup(async (name, turn) => {
    if (name === "IMG_1.HEIC" && turn <= 5) { online = false; throw lost(); }
  }, { alive: async () => online || ++checks % 3 === 0 && (online = true) });
  u.subscribe(() => { if (phases.at(-1) !== u.phase) phases.push(u.phase); });
  await u.start(files(3));
  expect(u.count("saved")).toBe(3);
  expect(phases).toContain("offline");
  expect(phases.at(-1)).toBe("done");
  expect(log.puts.filter(n => n === "IMG_1.HEIC")).toHaveLength(6);
  expect(log.batches.size).toBe(1);
});

test("刚开始查有没有时就断网，连上后重新查", async () => {
  let turn = 0;
  const { u } = setup(undefined, { have: async list => { if (!turn++) throw lost(); return list.map(() => true); }, alive: async () => turn > 1 || !(turn++ < 2) });
  await u.start(files(2));
  expect(u.count("exists")).toBe(2);
});

test("锁屏打断的不算失败；网络好好的却总传不上，重试两次后列出来", async () => {
  const locked = setup(async (_, turn) => { if (turn <= 4) { locked.u.hidden(); throw lost(); } });
  await locked.u.start(files(1));
  expect(states(locked.u)).toEqual(["saved"]);
  const broken = setup(async name => { if (name === "IMG_0.HEIC") throw lost(); });
  await broken.u.start(files(2));
  expect(states(broken.u)).toEqual(["failed", "saved"]);
  expect(broken.log.puts.filter(n => n === "IMG_0.HEIC")).toHaveLength(3);
  expect(broken.u.items[0]!.reason).toBe("offline");
});

test("失败一次的自动再传；一直失败的点重试还能传进同一批", async () => {
  let fixed = false;
  const { u, log } = setup(async (name, turn) => {
    if (name === "IMG_0.HEIC" && turn === 1) throw new ApiError("internal_error", "", 500);
    if (name === "IMG_1.HEIC" && !fixed) throw new ApiError("internal_error", "", 500);
  });
  await u.start(files(3));
  expect(states(u)).toEqual(["saved", "failed", "saved"]);
  expect(u.canRetry).toBe(true);
  fixed = true;
  await u.retry();
  expect(u.count("saved")).toBe(3);
  expect(log.batches.size).toBe(1);
  expect(log.scans).toBe(2);
});

test("反向代理说服务端没在运行时等它回来，不当成失败", async () => {
  let up = false;
  const { u } = setup(async (_, turn) => { if (turn === 1) throw new ApiError("internal_error", "", 502); }, { alive: async () => up || !(up = true) });
  await u.start(files(1));
  expect(states(u)).toEqual(["saved"]);
});

test("磁盘满、太大只算这一张的，不重试；文件夹没连上时不再一张张试", async () => {
  const { u, log } = setup(async name => { if (name === "IMG_0.HEIC") throw new ApiError("disk_full", "", 507); if (name === "IMG_1.HEIC") throw new ApiError("request_too_large", "", 413); });
  await u.start(files(3));
  expect(u.items.map(x => x.reason ?? x.state)).toEqual(["disk_full", "request_too_large", "saved"]);
  expect(log.puts).toHaveLength(3);
  const gone = setup(async () => { throw new ApiError("folder_offline", "", 503); });
  await gone.u.start(files(120));
  expect(gone.u.count("failed")).toBe(120);
  expect(gone.log.puts.length).toBeLessThanOrEqual(2);
  expect([gone.u.phase, gone.u.cancelled]).toEqual(["done", false]);
});

test("不认识的格式不传，也不给重试", async () => {
  const { u, log } = setup();
  await u.start([file("a.gif"), file("heic"), file("b.jpg")]);
  expect(u.items.map(x => x.reason ?? x.state)).toEqual(["unsupported_file", "unsupported_file", "saved"]);
  expect(log.puts).toEqual(["b.jpg"]);
  expect(u.canRetry).toBe(false);
});

test("取消后马上停，已经存好的照样去扫描；关掉后回到开头", async () => {
  const { u, log } = setup((name, _, signal) => name === "IMG_0.HEIC" ? undefined : new Promise((_, no) => signal.addEventListener("abort", () => no(lost()))));
  const running = u.start(files(5));
  while (u.count("sending") < 2 || !u.count("saved")) await new Promise(r => setTimeout(r));
  void u.start(files(9)); // 正在传时再点没有用
  expect(u.items).toHaveLength(5);
  u.cancel();
  await running;
  expect([u.phase, u.cancelled, u.count("saved"), u.count("failed"), log.scans]).toEqual(["done", true, 1, 0, 1]);
  expect(log.puts).toHaveLength(3);
  u.clear();
  expect([u.phase, u.items.length]).toEqual(["idle", 0]);
});

test("等网络恢复时也能取消", async () => {
  const { u } = setup(async () => { throw lost(); }, { alive: async () => false, pause: () => new Promise(r => setTimeout(r, 1)) });
  const running = u.start(files(3));
  while (u.phase !== "offline") await new Promise(r => setTimeout(r));
  u.cancel();
  await running;
  expect(u.phase).toBe("done");
});

test("iPhone 传来的是 JPEG 时提醒可以传原图；传来过 HEIC 就不再提，别的设备不提", async () => {
  const kept = new Map<string, string>();
  const on = (userAgent: string, maxTouchPoints = 5) => vi.stubGlobal("navigator", { userAgent, maxTouchPoints });
  vi.stubGlobal("localStorage", { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => kept.set(k, v) });
  try {
    const jpeg = [file("a.png"), file("IMG_1.jpeg")];
    on("Mozilla/5.0 (iPhone; CPU iPhone OS 27_2 like Mac OS X)");
    expect([maybeConverted(jpeg), maybeConverted([file("a.png"), file("b.mov")])]).toEqual([true, false]);
    on("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"); // iPad
    expect(maybeConverted(jpeg)).toBe(true);
    on("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", 0);
    expect(maybeConverted(jpeg)).toBe(false);
    on("Mozilla/5.0 (Linux; Android 16)");
    expect(maybeConverted(jpeg)).toBe(false);
    on("Mozilla/5.0 (iPhone; CPU iPhone OS 27_2 like Mac OS X)");
    await setup().u.start(jpeg);
    expect(maybeConverted(jpeg)).toBe(true);
    await setup().u.start([file("IMG_2.HEIC")]);
    expect(maybeConverted(jpeg)).toBe(false);
  } finally {
    vi.unstubAllGlobals();
  }
});

test("批次名按本地时间；选择器认得 HEIC、RAW 和视频", () => {
  expect(batchName(new Date(2026, 0, 2, 3, 4, 5))).toBe("2026-01-02 03.04.05");
  expect(ACCEPT.split(",")).toEqual(expect.arrayContaining(["image/heic", ".heic", ".arw", ".mov"]));
});
