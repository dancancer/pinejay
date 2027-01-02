"use strict";
const { contextBridge, ipcRenderer } = require("electron");

// 界面据此判断是否在桌面版里：有 window.pinejayDesktop 就能用系统的文件夹选择框
contextBridge.exposeInMainWorld("pinejayDesktop", {
  platform: process.platform,
  chooseFolder: () => ipcRenderer.invoke("choose-folder"),
  openLogs: () => ipcRenderer.invoke("open-logs"),
});
