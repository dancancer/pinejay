// 把服务端做成不依赖用户电脑的一份：独立的 Python、依赖、界面文件，放进 build/server，由 electron-builder 装进应用。
import { execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, readdirSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const PYTHON = "3.12.11";
const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const build = path.join(root, "desktop", "build"), out = path.join(build, "server"), home = path.join(out, "python");
const windows = process.platform === "win32";
const run = (file, args, cwd = path.join(root, "server")) => execFileSync(file, args, { cwd, stdio: ["ignore", "pipe", "inherit"], encoding: "utf8" });
const uv = process.env.PINEJAY_UV || "uv";

if (!existsSync(path.join(root, "web", "dist", "index.html"))) throw new Error("先在 web/ 里执行 npm run build");
rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });

const downloads = path.join(build, "python");
run(uv, ["python", "install", "--install-dir", downloads, "--no-bin", PYTHON]);
const found = readdirSync(downloads).find((name) => name.startsWith(`cpython-${PYTHON}-`));
cpSync(realpathSync(path.join(downloads, found)), home, { recursive: true, verbatimSymlinks: true });
const python = windows ? path.join(home, "python.exe") : path.join(home, "bin", "python3.12");

const wanted = path.join(build, "requirements.txt");
writeFileSync(wanted, run(uv, ["export", "--frozen", "--no-dev", "--no-emit-project", "--quiet"]));
const install = ["pip", "install", "--python", python, "--break-system-packages", "--link-mode", "copy", "--quiet"];
run(uv, [...install, "--require-hashes", "-r", wanted]);
run(uv, [...install, "--no-deps", "--reinstall-package", "pinejay", path.join(root, "server")]);

// 用不到的部分：自带的界面库、测试、头文件、装包工具
const lib = windows ? path.join(home, "Lib") : path.join(home, "lib", "python3.12");
const drop = (dir, test) => existsSync(dir) && readdirSync(dir).filter(test).forEach((name) => rmSync(path.join(dir, name), { recursive: true, force: true }));
drop(lib, (n) => ["idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "venv", "test", "pydoc_data", "EXTERNALLY-MANAGED"].includes(n) || n.startsWith("config-3"));
drop(path.join(lib, "site-packages"), (n) => /^(pip(-|$)|pythonwin$)/.test(n));
drop(path.join(lib, "lib-dynload"), (n) => /^_(tkinter|test|ctypes_test|xxtest)/.test(n));
drop(home, (n) => ["include", "share", "tcl", "libs"].includes(n));
if (!windows) {
  drop(path.join(home, "lib"), (n) => /^(tcl|tk|itcl|thread|pkgconfig|libtcl|libtk)/.test(n));
  drop(path.join(home, "bin"), (n) => n !== "python3.12");
}
// 应用签名后里面不能再多出文件，所以现在就编译好，运行时不再写缓存
run(python, ["-I", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", lib]);

cpSync(path.join(root, "web", "dist"), path.join(out, "web"), { recursive: true });
cpSync(path.join(root, "desktop", "node_modules", windows ? "exiftool-vendored.exe" : "exiftool-vendored.pl", "bin"), path.join(out, "exiftool"), { recursive: true });
for (const name of ["LICENSE", "THIRD_PARTY.md"]) cpSync(path.join(root, name), path.join(out, name));
run(python, ["-I", "-B", "-c", "import cv2, onnxruntime, rawpy, pillow_heif, pinejay.app"]);
console.log(`服务端已放到 ${out}`);
