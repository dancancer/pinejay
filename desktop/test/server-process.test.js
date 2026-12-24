"use strict";
const assert = require("node:assert/strict");
const { existsSync, mkdtempSync, rmSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { ServerProcess, defaultCommand } = require("../src/server-process");

const fake = (script) => ({ file: process.execPath, args: ["-e", script] });
const READY = `console.log("noise"); console.log(JSON.stringify({ event: "ready", url: "http://127.0.0.1:1", token: "t" }));`;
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
});

const bundled = path.join(__dirname, "..", "build", "server");
test("the bundled server runs without any developer tools", { skip: !existsSync(bundled) && "先执行 npm run bundle" }, async () => {
  const data = mkdtempSync(path.join(os.tmpdir(), "pinejay-bundled-"));
  const command = defaultCommand(bundled);
  command.env = { ...command.env, PATH: process.platform === "win32" ? process.env.SystemRoot : "/usr/bin:/bin", PINEJAY_DATA_DIR: data };
  const server = new ServerProcess({ command });
  try {
    const { url, token } = await server.start();
    const get = (at) => fetch(`${url}${at}`, { headers: { Authorization: `Bearer ${token}` } });
    const { features } = await (await get("/api/v1/library")).json();
    assert.equal(features.metadata_reader, "exiftool");
    assert.equal(features.people, "off"); // 不是 not_installed
    assert.match(await (await get("/")).text(), /<div id="root">/);
  } finally {
    await server.stop();
    rmSync(data, { recursive: true, force: true });
  }
});

test("runs the real server and stops it cleanly", async () => {
  const data = mkdtempSync(path.join(os.tmpdir(), "pinejay-desktop-"));
  process.env.PINEJAY_DATA_DIR = data;
  const server = new ServerProcess({ command: defaultCommand() });
  try {
    const { url, token } = await server.start();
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
