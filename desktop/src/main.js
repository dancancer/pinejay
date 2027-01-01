"use strict";
const { app, dialog, Menu } = require("electron");
const { ServerProcess } = require("./server-process");
const { createWindow } = require("./window");

let window = null;
let address = null;
let quitting = false;

const server = new ServerProcess({
  onExit: (output) => {
    dialog.showErrorBox("RawLab Photos 意外停止了", output || "请重新打开 RawLab Photos。");
    app.exit(1);
  },
});

async function open() {
  if (window) {
    if (window.isMinimized()) window.restore();
    window.focus();
    return;
  }
  const created = createWindow(address);
  window = created.window;
  window.once("ready-to-show", () => window.show());
  window.on("closed", () => (window = null));
  await created.loaded;
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => address && open());
  app.on("activate", () => address && open());
  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
  app.on("before-quit", (event) => {
    if (quitting) return;
    event.preventDefault(); // 等服务端收尾完再退出
    quitting = true;
    server.stop().finally(() => app.quit());
  });
  app.whenReady().then(async () => {
    if (process.platform !== "darwin") Menu.setApplicationMenu(null); // 默认菜单是给开发者用的英文菜单
    try {
      address = await server.start();
      if (!quitting) await open();
    } catch (error) {
      if (quitting) return;
      dialog.showErrorBox("RawLab Photos 启动失败", error.message);
      app.quit();
    }
  });
}
