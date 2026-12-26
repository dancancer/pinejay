// 按系统-架构下载、校验并提取随桌面安装包附带的 ffmpeg / ffprobe（仅此两个程序，不含 ffplay 与文档）。
import { execFileSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { chmodSync, copyFileSync, createReadStream, createWriteStream, existsSync, mkdirSync, mkdtempSync, readdirSync, renameSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";

export const FFMPEG_VERSION = "9.1";

// 版本和 SHA-256 写死；校验不通过立刻报错，绝不静默替换。
// Windows 包来自 GyanD/codexffmpeg GitHub Releases，SHA-256 与 gyan.dev 原包完全一致。
export const FFMPEG_TARGETS = {
  "darwin-arm64": [
    {
      file: `ffmpeg-${FFMPEG_VERSION}-darwin-arm64.zip`,
      url: "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip",
      sha256: "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1",
      binaries: ["ffmpeg"],
    },
    {
      file: `ffprobe-${FFMPEG_VERSION}-darwin-arm64.zip`,
      url: "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffprobe.zip",
      sha256: "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd",
      binaries: ["ffprobe"],
    },
  ],
  "darwin-x64": [
    {
      file: `ffmpeg-${FFMPEG_VERSION}-darwin-x64.zip`,
      url: "https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/ffmpeg.zip",
      sha256: "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e",
      binaries: ["ffmpeg"],
    },
    {
      file: `ffprobe-${FFMPEG_VERSION}-darwin-x64.zip`,
      url: "https://ffmpeg.martin-riedl.de/download/macos/amd64/1795212433_9.1/ffprobe.zip",
      sha256: "41ca7b7cba7992e33f1da3f1bf54db8ec103a4d387b1bfac3162062e8b1074ad",
      binaries: ["ffprobe"],
    },
  ],
  "win32-x64": [
    {
      file: `ffmpeg-${FFMPEG_VERSION}-win32-x64.zip`,
      url: "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
      sha256: "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
      binaries: ["ffmpeg.exe", "ffprobe.exe"],
    },
  ],
};

export function systemTar(hostPlatform = process.platform) {
  return hostPlatform === "win32"
    ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe")
    : "tar";
}

export async function sha256File(filePath) {
  const hash = createHash("sha256");
  await pipeline(createReadStream(filePath), hash);
  return hash.digest("hex");
}

export async function downloadToFile(url, dest) {
  const res = await fetch(url, { redirect: "follow" });
  if (!res.ok || !res.body) {
    throw new Error(`下载 ${url} 失败（HTTP ${res.status}）`);
  }
  await pipeline(Readable.fromWeb(res.body), createWriteStream(dest));
}

/** 优先复用校验通过的本地缓存；否则先写临时文件，校验 SHA-256 通过后再原子改名。 */
export async function fetchVerifiedArchive(entry, cacheDir, { download = downloadToFile } = {}) {
  mkdirSync(cacheDir, { recursive: true });
  const target = path.join(cacheDir, entry.file);
  if (existsSync(target)) {
    const got = await sha256File(target);
    if (got === entry.sha256) return { archive: target, fromCache: true };
    rmSync(target, { force: true });
  }
  const tmp = path.join(cacheDir, `.${entry.file}.${process.pid}.${randomBytes(4).toString("hex")}.tmp`);
  try {
    await download(entry.url, tmp);
    const got = await sha256File(tmp);
    if (got !== entry.sha256) {
      throw new Error(`校验 ${entry.file} 失败：期望 ${entry.sha256}，实际 ${got}`);
    }
    renameSync(tmp, target);
    return { archive: target, fromCache: false };
  } catch (err) {
    rmSync(tmp, { force: true });
    throw err;
  }
}

function findFilesByName(dir, wantedSet, found = new Map()) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) findFilesByName(full, wantedSet, found);
    else if (entry.isFile() && wantedSet.has(entry.name) && !found.has(entry.name)) found.set(entry.name, full);
  }
  return found;
}

/** 用系统自带 tar 解压 zip，并只拷出需要的 ffmpeg / ffprobe 可执行文件。 */
export function extractBinaries(archive, wantedNames, outDir, { targetPlatform = process.platform, hostPlatform = process.platform } = {}) {
  const stage = mkdtempSync(path.join(os.tmpdir(), "pinejay-ffmpeg-"));
  try {
    execFileSync(systemTar(hostPlatform), ["-xf", archive, "-C", stage], { stdio: ["ignore", "pipe", "inherit"] });
    const found = findFilesByName(stage, new Set(wantedNames));
    const missing = wantedNames.filter((name) => !found.has(name));
    if (missing.length) {
      throw new Error(`压缩包 ${path.basename(archive)} 缺少必需文件：${missing.join(", ")}`);
    }
    mkdirSync(outDir, { recursive: true });
    for (const name of wantedNames) {
      const dest = path.join(outDir, name);
      copyFileSync(found.get(name), dest);
      if (targetPlatform !== "win32") chmodSync(dest, 0o755);
    }
  } finally {
    rmSync(stage, { recursive: true, force: true });
  }
}

/** 按 platform-arch 下载、校验并把 ffmpeg / ffprobe 放到 outDir。 */
export async function installFfmpeg({
  platform = process.platform,
  arch = process.arch,
  cacheDir,
  outDir,
  targets = FFMPEG_TARGETS,
  download = downloadToFile,
} = {}) {
  const key = `${platform}-${arch}`;
  const entries = targets[key];
  if (!entries) throw new Error(`没有为 ${key} 配置 ffmpeg 安装包`);
  rmSync(outDir, { recursive: true, force: true });
  mkdirSync(outDir, { recursive: true });
  const results = [];
  for (const entry of entries) {
    const { archive, fromCache } = await fetchVerifiedArchive(entry, cacheDir, { download });
    extractBinaries(archive, entry.binaries, outDir, { targetPlatform: platform });
    results.push({ file: entry.file, fromCache, binaries: entry.binaries });
  }
  const expected = platform === "win32" ? ["ffmpeg.exe", "ffprobe.exe"] : ["ffmpeg", "ffprobe"];
  const missing = expected.filter((name) => !existsSync(path.join(outDir, name)));
  if (missing.length) throw new Error(`输出目录缺少必需文件：${missing.join(", ")}`);
  return { key, outDir, files: expected.map((name) => path.join(outDir, name)), results };
}
