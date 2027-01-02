"use strict";
// 建窗口，并把页面能做的事限制到最少。
const { BrowserWindow, dialog, ipcMain, session, shell } = require("electron");
const path = require("node:path");

const isOwn = (address, origin) => {
  try {
    return new URL(address).origin === origin;
  } catch {
    return false;
  }
};

function createWindow({ url, token, logs }, options = {}) {
  const origin = new URL(url).origin;
  // 会话只放在内存里：令牌每次启动都换，没有需要留到下次的东西
  const partition = session.fromPartition("pinejay");
  partition.setPermissionRequestHandler((contents, permission, callback) => {
    callback(permission === "fullscreen" && isOwn(contents.getURL(), origin));
  });
  partition.setPermissionCheckHandler((contents, permission, requester) => permission === "fullscreen" && isOwn(requester, origin));

  const window = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 720,
    minHeight: 480,
    show: false,
    ...options,
    webPreferences: {
      session: partition,
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webviewTag: false,
    },
  });

  const contents = window.webContents;
  const stayHome = (event) => {
    if (!isOwn(event.url, origin)) event.preventDefault();
  };
  contents.on("will-navigate", stayHome);
  contents.on("will-frame-navigate", stayHome);
  contents.on("will-redirect", stayHome);
  contents.on("will-attach-webview", (event) => event.preventDefault());
  contents.setWindowOpenHandler(({ url: target }) => {
    // 外部链接交给系统浏览器；其他协议（file:、自定义协议）一律不理
    if (target.startsWith("https://")) shell.openExternal(target);
    return { action: "deny" };
  });

  ipcMain.removeHandler("choose-folder");
  ipcMain.handle("choose-folder", async (event) => {
    if (event.sender !== contents || !isOwn(event.senderFrame?.url, origin)) return null;
    const result = await dialog.showOpenDialog(window, { properties: ["openDirectory"] });
    return result.canceled ? null : result.filePaths[0];
  });

  ipcMain.removeHandler("open-logs");
  ipcMain.handle("open-logs", async (event) => {
    if (event.sender !== contents || !isOwn(event.senderFrame?.url, origin) || !logs) return;
    await shell.openPath(logs);
  });

  const loaded = window.loadURL(`${url}/open?token=${encodeURIComponent(token)}`);
  return { window, loaded };
}

module.exports = { createWindow };
