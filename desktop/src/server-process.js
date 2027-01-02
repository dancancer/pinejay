"use strict";
// 启动和关闭服务端子进程。不依赖 Electron，可以单独测试。
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");

const SERVER_DIR = path.join(__dirname, "..", "..", "server");
const READY_TIMEOUT = 60_000;
const STOP_TIMEOUT = 10_000;

// 安装版用随应用附带的 Python，固定用 UTF-8 输出（Windows 默认按系统编码，报错的中文会变乱码）；开发时用 uv 运行仓库里的服务端
function defaultCommand(bundled = process.resourcesPath && path.join(process.resourcesPath, "server")) {
  if (bundled && fs.existsSync(bundled)) {
    const win = process.platform === "win32";
    const exe = (name) => (win ? `${name}.exe` : name);
    const python = path.join(bundled, "python", ...(win ? ["python.exe"] : ["bin", "python3.12"]));
    return {
      file: python,
      args: ["-I", "-B", "-X", "utf8", "-m", "pinejay", "serve", "--desktop"],
      env: {
        ...process.env,
        PINEJAY_WEB_DIR: path.join(bundled, "web"),
        PINEJAY_EXIFTOOL: path.join(bundled, "exiftool", exe("exiftool")),
        PINEJAY_FFMPEG: path.join(bundled, "ffmpeg", exe("ffmpeg")),
        PINEJAY_FFPROBE: path.join(bundled, "ffmpeg", exe("ffprobe")),
      },
    };
  }
  return { file: process.env.PINEJAY_UV || "uv", args: ["run", "--frozen", "--no-dev", "--project", SERVER_DIR, "pinejay", "serve", "--desktop"] };
}

class ServerProcess {
  constructor({ command = defaultCommand(), readyTimeout = READY_TIMEOUT, stopTimeout = STOP_TIMEOUT, onExit = () => {} } = {}) {
    Object.assign(this, { command, readyTimeout, stopTimeout, onExit });
    this.child = null;
    this.stopping = false;
  }

  // 返回 { url, token, logs }；服务端没起来就抛错，并带上它最后的输出
  start() {
    const detached = process.platform !== "win32"; // 自成一组，必要时能连同子进程一起结束
    const child = spawn(this.command.file, this.command.args, { env: this.command.env, stdio: ["pipe", "pipe", "pipe"], detached, windowsHide: true });
    this.child = child;
    let errors = "";
    child.stderr.on("data", (chunk) => {
      process.stderr.write(chunk);
      errors = (errors + chunk).slice(-4000);
    });
    child.stdin.on("error", () => {}); // 对方先退出时写入会报错，由 exit 事件处理
    this.exited = new Promise((resolve) => {
      child.once("error", (error) => resolve({ error }));
      child.once("exit", (code, signal) => resolve({ code, signal }));
    });
    return new Promise((resolve, reject) => {
      let ready = false;
      const fail = (reason) => reject(new Error(errors.trim() ? `${reason}\n\n${errors.trim()}` : reason));
      const timer = setTimeout(() => {
        fail("服务端迟迟没有就绪");
        this.stop();
      }, this.readyTimeout);
      readline.createInterface({ input: child.stdout }).on("line", (line) => {
        if (ready) return;
        let message;
        try {
          message = JSON.parse(line);
        } catch {
          return;
        }
        if (message.event !== "ready") return;
        ready = true;
        clearTimeout(timer);
        resolve({ url: message.url, token: message.token, logs: message.logs });
      });
      this.exited.then(({ error, code, signal }) => {
        clearTimeout(timer);
        if (!ready) fail(error ? `无法启动服务端：${error.message}` : `服务端启动后退出了（${signal || code}）`);
        else if (!this.stopping) this.onExit(errors.trim());
      });
    });
  }

  // 关掉标准输入，服务端会自己收尾退出；超时才强行结束整组进程
  async stop() {
    if (!this.child) return;
    this.stopping = true;
    this.child.stdin.end();
    let timer;
    const late = new Promise((resolve) => (timer = setTimeout(resolve, this.stopTimeout, "late")));
    if ((await Promise.race([this.exited, late])) === "late") {
      this.killNow();
      await this.exited;
    }
    clearTimeout(timer);
    this.child = null;
  }

  killNow() {
    try {
      if (process.platform === "win32") spawn("taskkill", ["/pid", String(this.child.pid), "/t", "/f"], { windowsHide: true });
      else process.kill(-this.child.pid, "SIGKILL");
    } catch {
      // 已经退出
    }
  }
}

module.exports = { ServerProcess, defaultCommand };
