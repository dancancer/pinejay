"use strict";
// 用真的 Electron 走一遍：起服务端、带令牌开窗（不显示）、检查隔离与导航限制、关掉。npm run smoke
const assert = require("node:assert/strict");
const { mkdtempSync, rmSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { app, shell } = require("electron");
const { ServerProcess } = require("../src/server-process");
const { createWindow } = require("../src/window");

const data = mkdtempSync(path.join(os.tmpdir(), "pinejay-smoke-"));
process.env.PINEJAY_DATA_DIR = data;
app.setPath("userData", path.join(data, "electron"));
app.dock?.hide();
app.on("window-all-closed", () => {});

async function run() {
  const server = new ServerProcess();
  let address;
  try {
    address = await server.start();
    const { window, loaded } = createWindow(address);
    await loaded;
    const page = (code) => window.webContents.executeJavaScript(code);
    assert.equal(window.webContents.getURL(), `${address.url}/`, "打开后地址栏里不应留下令牌");
    assert.equal(await page(`fetch("/api/v1/library").then((r) => r.status)`), 200);
    const post = `fetch("/api/v1/albums", { method: "POST", headers: { "Content-Type": "application/json" }, body: '{"title":"x"}' }).then((r) => r.status)`;
    assert.equal(await page(post), 201);
    assert.equal(await page(`document.cookie`), "", "页面脚本不应读得到令牌");
    assert.deepEqual(
      await page(`[typeof require, typeof process, typeof window.pinejayDesktop.chooseFolder, typeof window.pinejayDesktop.openLogs]`),
      ["undefined", "undefined", "function", "function"],
    );

    const openedPaths = [];
    shell.openPath = async (target) => { openedPaths.push(target); return ""; };
    await page(`window.pinejayDesktop.openLogs("/should/be/ignored")`);
    assert.deepEqual(openedPaths, [address.logs]);

    const opened = [];
    shell.openExternal = async (target) => opened.push(target);
    await page(`window.open("https://example.com/"); window.open("file:///etc/hosts"); location.href = "https://example.com/"; 0`);
    await new Promise((r) => setTimeout(r, 500));
    assert.equal(window.webContents.getURL(), `${address.url}/`, "不应离开本机页面");
    assert.ok(opened.every((target) => target === "https://example.com/"));
    window.destroy();
  } finally {
    await server.stop();
  }
  await assert.rejects(fetch(`${address.url}/api/v1/health`));
}

app.whenReady().then(run).then(
  () => 0,
  (error) => {
    console.error(error);
    return 1;
  },
).then((code) => {
  console.log(code ? "smoke: failed" : "smoke: ok");
  app.exit(code);
});
app.on("quit", () => {
  try {
    rmSync(data, { recursive: true, force: true });
  } catch {
    // Windows 上 Electron 退出前还占着这个目录，删不掉时不能抛错，否则会弹框卡住
  }
});
