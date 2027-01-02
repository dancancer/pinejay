"use strict";
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const { existsSync, mkdirSync, mkdtempSync, realpathSync, rmSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { ServerProcess, defaultCommand } = require("../src/server-process");

const fake = (script) => ({ file: process.execPath, args: ["-e", script] });
const READY = `console.log("noise"); console.log(JSON.stringify({ event: "ready", url: "http://127.0.0.1:1", token: "t", logs: "/tmp/pinejay-logs" }));`;
const alive = (pid) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};

test("uses the bundled server only when it is there", () => {
  const nowhere = path.join(os.tmpdir(), "pinejay-not-bundled");
  assert.ok(defaultCommand(nowhere).args.includes("--project"));
  const { file, args, env } = defaultCommand(__dirname); // 任意一个存在的目录
  assert.ok(file.startsWith(path.join(__dirname, "python")));
  assert.deepEqual(args.slice(0, 2), ["-I", "-B"]); // 不受用户自己的 Python 影响，也不往应用里写文件
  assert.ok(env.PINEJAY_WEB_DIR.startsWith(__dirname) && env.PINEJAY_EXIFTOOL.startsWith(__dirname));
  assert.ok(env.PINEJAY_FFMPEG.startsWith(path.join(__dirname, "ffmpeg")));
  assert.ok(env.PINEJAY_FFPROBE.startsWith(path.join(__dirname, "ffmpeg")));
});

const bundled = path.join(__dirname, "..", "build", "server");
test("the bundled server runs without any developer tools", { skip: !existsSync(bundled) && "先执行 npm run bundle" }, async () => {
  const data = mkdtempSync(path.join(os.tmpdir(), "pinejay-bundled-"));
  const media = mkdtempSync(path.join(os.tmpdir(), "pinejay-media-"));
  const command = defaultCommand(bundled);
  const cleanPath = process.platform === "win32" ? (process.env.SystemRoot || "C:\\Windows") : "/usr/bin:/bin";
  command.env = { ...command.env, PATH: cleanPath, PINEJAY_DATA_DIR: data };
  // 用安装包自带的 ffmpeg 现场造一段 1 秒视频，验证剥离 PATH 后服务端仍能读时长和抽封面
  execFileSync(command.env.PINEJAY_FFMPEG, ["-y", "-f", "lavfi", "-i", "color=c=0x2266aa:s=320x180:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", path.join(media, "sample.mp4")], { env: command.env, stdio: "ignore" });
  const server = new ServerProcess({ command });
  try {
    const { url, token } = await server.start();
    const call = (at, opts = {}) => fetch(`${url}${at}`, { ...opts, headers: { Authorization: `Bearer ${token}`, ...(opts.headers || {}) } });
    const { features } = await (await call("/api/v1/library")).json();
    assert.equal(features.metadata_reader, "exiftool");
    assert.equal(features.people, "off"); // 不是 not_installed
    assert.match(await (await call("/")).text(), /<div id="root">/);

    assert.equal((await call("/api/v1/folders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: media }) })).status, 201);
    let found = null;
    for (let i = 0; i < 60; i++) {
      const { photos } = await (await call("/api/v1/photos")).json();
      if (photos.length && photos[0].video?.duration >= 0.8 && photos[0].thumb_url) { found = photos[0]; break; }
      await new Promise((r) => setTimeout(r, 200));
    }
    assert.ok(found, "剥离 PATH 后服务端应使用自带 ffmpeg 收录视频并生成封面和时长");
    const thumb = await call(found.thumb_url);
    assert.equal(thumb.status, 200);
    assert.match(thumb.headers.get("content-type") || "", /^image\//);
  } finally {
    await server.stop();
    rmSync(data, { recursive: true, force: true });
    rmSync(media, { recursive: true, force: true });
  }
});

test("runs the real server and stops it cleanly", async () => {
  const data = mkdtempSync(path.join(os.tmpdir(), "pinejay-desktop-"));
  process.env.PINEJAY_DATA_DIR = data;
  const server = new ServerProcess({ command: defaultCommand() });
  try {
    const { url, token, logs } = await server.start();
    // Windows 临时目录常带 8.3 短路径（如 RUNNER~1），realpathSync.native 才展开成与服务端一致的长路径
    assert.equal(logs, path.join(realpathSync.native(data), "logs"));
    assert.ok(existsSync(path.join(logs, "server.log")));
    const get = (headers) => fetch(`${url}/api/v1/library`, { headers });
    assert.equal((await get({})).status, 401);
    assert.equal((await get({ Authorization: `Bearer ${token}` })).status, 200);
    const pid = server.child.pid;
    await server.stop();
    assert.equal(alive(pid), false);
    await assert.rejects(get({}));
  } finally {
    await server.stop();
    rmSync(data, { recursive: true, force: true });
  }
});

test("reports why the server failed to start", async () => {
  const server = new ServerProcess({ command: fake(`console.error("disk is full"); process.exit(3)`) });
  await assert.rejects(server.start(), /disk is full/);
  await assert.rejects(new ServerProcess({ command: { file: "/no/such/program", args: [] } }).start(), /无法启动/);
});

test("gives up when the server never becomes ready", async () => {
  const server = new ServerProcess({ command: fake(`process.stdin.resume(); process.stdin.on("end", () => process.exit(0))`), readyTimeout: 200 });
  await assert.rejects(server.start(), /没有就绪/);
});

test("kills the whole group when the server ignores the request to stop", async () => {
  const stubborn = `const c = require("child_process").spawn(process.execPath, ["-e", "setInterval(()=>{},1000)"]);
    console.error("child " + c.pid); ${READY} setInterval(() => {}, 1000);`;
  const server = new ServerProcess({ command: fake(stubborn), stopTimeout: 300 });
  const pids = [];
  const started = server.start();
  server.child.stderr.on("data", (d) => pids.push(Number(/child (\d+)/.exec(d)?.[1])));
  await started;
  pids.push(server.child.pid);
  while (pids.length < 2) await new Promise((r) => setTimeout(r, 20));
  await server.stop();
  await new Promise((r) => setTimeout(r, 200));
  assert.deepEqual(pids.map(alive), [false, false]);
});

test("tells the shell when the server dies on its own, but not when asked to stop", async () => {
  let calls = 0;
  const crash = new ServerProcess({ command: fake(`${READY} setTimeout(() => process.exit(1), 100)`), onExit: () => calls++ });
  await crash.start();
  await crash.exited;
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(calls, 1);
  const normal = new ServerProcess({ command: fake(`${READY} process.stdin.resume(); process.stdin.on("end", () => process.exit(0))`), onExit: () => calls++ });
  await normal.start();
  await normal.stop();
  assert.equal(calls, 1);
});
