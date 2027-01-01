// 用本机小 zip 文件离线测试 ffmpeg 打包逻辑：校验失败即停、缓存复用、缺文件报错、不拷多余文件。
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { FFMPEG_TARGETS, installFfmpeg, sha256File, systemTar } from "../scripts/ffmpeg.mjs";

function makeZip(tmpRoot, zipName, files) {
  const src = path.join(tmpRoot, `src-${zipName}`);
  mkdirSync(src, { recursive: true });
  for (const [rel, content] of Object.entries(files)) {
    const full = path.join(src, rel);
    mkdirSync(path.dirname(full), { recursive: true });
    writeFileSync(full, content);
  }
  const zipPath = path.join(tmpRoot, zipName);
  const topNames = readdirSync(src);
  execFileSync(systemTar(), ["-a", "-cf", zipPath, "-C", src, ...topNames]);
  return zipPath;
}

test("FFMPEG_TARGETS covers darwin-arm64, darwin-x64, and win32-x64 with pinned 64-hex sha256", () => {
  for (const key of ["darwin-arm64", "darwin-x64", "win32-x64"]) {
    assert.ok(FFMPEG_TARGETS[key]?.length, `缺少目标 ${key}`);
    for (const entry of FFMPEG_TARGETS[key]) {
      assert.match(entry.sha256, /^[0-9a-f]{64}$/);
      assert.ok(entry.url.startsWith("https://"));
    }
  }
  assert.ok(FFMPEG_TARGETS["win32-x64"][0].url.includes("github.com/GyanD/codexffmpeg/releases/download/9.1/"));
});

test("stops on sha256 mismatch without leaving cache or temp files", async () => {
  const tmp = mkdtempSync(path.join(os.tmpdir(), "pinejay-fftest-"));
  try {
    const zip = makeZip(tmp, "bad.zip", { "bin/ffmpeg.exe": "fake-ffmpeg", "bin/ffprobe.exe": "fake-ffprobe" });
    const cacheDir = path.join(tmp, "cache");
    const outDir = path.join(tmp, "out");
    const targets = {
      "win32-x64": [{ file: "bad.zip", url: "https://example.invalid/bad.zip", sha256: "0".repeat(64), binaries: ["ffmpeg.exe", "ffprobe.exe"] }],
    };
    await assert.rejects(
      installFfmpeg({ platform: "win32", arch: "x64", cacheDir, outDir, targets, download: async (_u, dest) => copyFileSync(zip, dest) }),
      /校验 bad\.zip 失败/,
    );
    assert.deepEqual(readdirSync(cacheDir), [], "校验失败后不应留下缓存或临时文件");
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("reuses verified cache without re-downloading and extracts only ffmpeg & ffprobe", async () => {
  const tmp = mkdtempSync(path.join(os.tmpdir(), "pinejay-fftest-"));
  try {
    const zip = makeZip(tmp, "win.zip", {
      "ffmpeg-9.1/bin/ffmpeg.exe": "BIN-FFMPEG",
      "ffmpeg-9.1/bin/ffprobe.exe": "BIN-FFPROBE",
      "ffmpeg-9.1/bin/ffplay.exe": "SHOULD-NOT-COPY",
      "ffmpeg-9.1/doc/ffmpeg.html": "<html>doc</html>",
    });
    const hash = await sha256File(zip);
    const cacheDir = path.join(tmp, "cache");
    const outDir = path.join(tmp, "out");
    const targets = {
      "win32-x64": [{ file: "win.zip", url: "https://example.invalid/win.zip", sha256: hash, binaries: ["ffmpeg.exe", "ffprobe.exe"] }],
    };
    let downloads = 0;
    const download = async (_u, dest) => { downloads++; copyFileSync(zip, dest); };

    const first = await installFfmpeg({ platform: "win32", arch: "x64", cacheDir, outDir, targets, download });
    assert.equal(downloads, 1);
    assert.equal(first.results[0].fromCache, false);
    assert.deepEqual(readdirSync(outDir).sort(), ["ffmpeg.exe", "ffprobe.exe"]);
    assert.equal(readFileSync(path.join(outDir, "ffmpeg.exe"), "utf8"), "BIN-FFMPEG");
    assert.equal(readFileSync(path.join(outDir, "ffprobe.exe"), "utf8"), "BIN-FFPROBE");

    // 第二次复用缓存，不触发下载
    const second = await installFfmpeg({ platform: "win32", arch: "x64", cacheDir, outDir, targets, download });
    assert.equal(downloads, 1, "缓存校验通过时不应重复下载");
    assert.equal(second.results[0].fromCache, true);
    assert.deepEqual(readdirSync(outDir).sort(), ["ffmpeg.exe", "ffprobe.exe"]);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("throws when expected binary is missing inside archive or target is unsupported", async () => {
  const tmp = mkdtempSync(path.join(os.tmpdir(), "pinejay-fftest-"));
  try {
    const zip = makeZip(tmp, "incomplete.zip", { "bin/ffmpeg.exe": "ONLY-FFMPEG" });
    const hash = await sha256File(zip);
    const cacheDir = path.join(tmp, "cache");
    const outDir = path.join(tmp, "out");
    const targets = {
      "win32-x64": [{ file: "incomplete.zip", url: "https://example.invalid/inc.zip", sha256: hash, binaries: ["ffmpeg.exe", "ffprobe.exe"] }],
    };
    await assert.rejects(
      installFfmpeg({ platform: "win32", arch: "x64", cacheDir, outDir, targets, download: async (_u, dest) => copyFileSync(zip, dest) }),
      /缺少必需文件.*ffprobe\.exe/,
    );
    await assert.rejects(
      installFfmpeg({ platform: "linux", arch: "arm64", cacheDir, outDir }),
      /没有为 linux-arm64 配置/,
    );
    assert.equal(existsSync(path.join(outDir, "ffprobe.exe")), false);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});
