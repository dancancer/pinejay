"use strict";
// Electron 自带的示例程序用不到
const { rmSync } = require("node:fs");
const path = require("node:path");

exports.default = async ({ appOutDir, packager, electronPlatformName }) => {
  const resources = electronPlatformName === "darwin" ? path.join(`${packager.appInfo.productFilename}.app`, "Contents", "Resources") : "resources";
  rmSync(path.join(appOutDir, resources, "default_app.asar"), { force: true });
};
