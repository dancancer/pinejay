// 把服务端做成不依赖用户电脑的一份：独立的 Python、依赖、界面文件，放进 build/server，由 electron-builder 装进应用。
import { execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, readdirSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { installFfmpeg } from "./ffmpeg.mjs";

const PYTHON = "3.12.11";
const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const build = path.join(root, "desktop", "build"), out = path.join(build, "server"), home = path.join(out, "python");
const windows = process.platform === "win32";
const run = (file, args, cwd = path.join(root, "server"), env = process.env) =>
  execFileSync(file, args, { cwd, env, stdio: ["ignore", "pipe", "inherit"], encoding: "utf8" });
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
const ffmpegDir = path.join(out, "ffmpeg");
await installFfmpeg({ cacheDir: path.join(build, "ffmpeg"), outDir: ffmpegDir });
const exe = (name) => (windows ? `${name}.exe` : name);
const ffmpegBin = path.join(ffmpegDir, exe("ffmpeg"));
const ffprobeBin = path.join(ffmpegDir, exe("ffprobe"));
for (const name of ["LICENSE", "THIRD_PARTY.md"]) cpSync(path.join(root, name), path.join(out, name));

// 自检：剥离外部 PATH，验证自带 ffmpeg/ffprobe 可跑，且能现场编解码 1 秒 H.264 与 HEVC 并由 pinejay.video 读时长和抽封面
const cleanEnv = {
  ...process.env,
  PATH: windows ? process.env.SystemRoot || "C:\\Windows" : "/usr/bin:/bin",
  PINEJAY_FFMPEG: ffmpegBin,
  PINEJAY_FFPROBE: ffprobeBin,
};
run(ffmpegBin, ["-version"], out, cleanEnv);
run(ffprobeBin, ["-version"], out, cleanEnv);
const selfCheck = `
import platform, subprocess, sys, tempfile
from pathlib import Path
import cv2, rawpy, pillow_heif, pinejay.app, pinejay.video as video
if sys.platform != "darwin" or platform.machine() == "arm64":
    import onnxruntime

tools = video.find_tools()
assert tools.status == "ready" and tools.ffmpeg and tools.ffprobe, tools
assert Path(tools.ffmpeg).resolve() == Path(${JSON.stringify(ffmpegBin)}).resolve(), tools
assert Path(tools.ffprobe).resolve() == Path(${JSON.stringify(ffprobeBin)}).resolve(), tools

with tempfile.TemporaryDirectory() as td:
    for codec, enc, extra in (("h264", "libx264", []), ("hevc", "libx265", ["-tag:v", "hvc1"])):
        clip = Path(td) / f"check_{codec}.mp4"
        subprocess.run([tools.ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=0x2266aa:s=320x180:d=1", "-c:v", enc, "-pix_fmt", "yuv420p", *extra, str(clip)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        info = video.probe(clip, tools=tools)
        assert info["codec"] == codec and info["duration"] and info["duration"] >= 0.8 and info["width"] == 320 and info["height"] == 180, (codec, info)
        cover = video.extract_cover(clip, tools=tools, info=info)
        assert cover is not None and cover.size == (320, 180), (codec, cover)
`;
run(python, ["-I", "-B", "-c", selfCheck], path.join(root, "server"), cleanEnv);
console.log(`服务端已放到 ${out}`);
