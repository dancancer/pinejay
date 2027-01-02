// 按份拆分并运行浏览器测试：前 32 项依赖彼此建的相册和状态，必须在第 0 份里按顺序跑，其余平均分。
import { spawn } from "node:child_process";
import { createWriteStream, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const PINNED_COUNT = 32;
const DEFAULT_TEST_FILE = path.join(import.meta.dirname, "app.test.mjs");

export function extractTestNames(source) {
  const totalDecls = (source.match(/^test\(/gm) || []).length;
  const names = [];
  for (const m of source.matchAll(/^test\("((?:[^"\\]|\\.)*)"/gm)) {
    names.push(JSON.parse(`"${m[1]}"`));
  }
  if (names.length !== totalDecls) {
    throw new Error(`测试项数对不上：找到 ${totalDecls} 处 test(，只解析出 ${names.length} 个名称`);
  }
  const seen = new Set();
  for (const name of names) {
    if (seen.has(name)) throw new Error(`存在重复的测试名称：${name}`);
    seen.add(name);
  }
  return names;
}

export function escapeRegex(text) {
  return text.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
}

export function buildPattern(names) {
  return `^(?:${names.map(escapeRegex).join("|")})$`;
}

export function splitTests(names, total, pinned = PINNED_COUNT) {
  if (!Number.isInteger(total) || total < 2) {
    throw new Error(`份数必须是大于等于 2 的整数，收到：${total}`);
  }
  if (names.length < pinned) {
    throw new Error(`测试总数 ${names.length} 少于必须顺序运行的前 ${pinned} 项`);
  }
  const rest = names.slice(pinned);
  const chunk = Math.ceil(rest.length / (total - 1));
  const parts = [names.slice(0, pinned)];
  for (let i = 0; i < total - 1; i++) {
    parts.push(rest.slice(i * chunk, (i + 1) * chunk));
  }
  const sum = parts.reduce((acc, part) => acc + part.length, 0);
  if (sum !== names.length) {
    throw new Error(`拆分后总数对不上：期望 ${names.length}，实际 ${sum}`);
  }
  for (let i = 0; i < parts.length; i++) {
    if (parts[i].length === 0) {
      throw new Error(`第 ${i} 份为空，请调小份数（当前共 ${names.length} 项，拆成 ${total} 份）`);
    }
    // 核对正则只命中本份测试，既不漏跑也不跨份多跑
    const re = new RegExp(buildPattern(parts[i]));
    const matched = names.filter((n) => re.test(n));
    if (matched.length !== parts[i].length || matched.some((n, idx) => n !== parts[i][idx])) {
      throw new Error(`第 ${i} 份匹配项对不上：期望 ${parts[i].length} 项，实际命中 ${matched.length} 项`);
    }
  }
  return parts;
}

export function parseNodeTestSummary(output) {
  const clean = output.replace(/\x1b\[[0-9;]*m/g, "");
  const read = (label) => {
    const m = clean.match(new RegExp(`^[ℹi]\\s+${label}\\s+(\\d+)\\s*$`, "m"));
    return m ? Number(m[1]) : null;
  };
  const tests = read("tests");
  if (tests === null) return null;
  return {
    tests,
    pass: read("pass") ?? 0,
    fail: read("fail") ?? 0,
    cancelled: read("cancelled") ?? 0,
    skipped: read("skipped") ?? 0,
  };
}

function parseArgs(argv) {
  const opts = { total: 3, shard: null, check: false, pattern: false, log: null, file: DEFAULT_TEST_FILE };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--check") opts.check = true;
    else if (arg === "--pattern") opts.pattern = true;
    else if (arg === "--total") opts.total = Number(argv[++i]);
    else if (arg === "--shard") opts.shard = Number(argv[++i]);
    else if (arg === "--log") opts.log = argv[++i];
    else if (arg === "--file") opts.file = path.resolve(argv[++i]);
    else throw new Error(`未知参数：${arg}`);
  }
  return opts;
}

async function runShard(testFile, expectedNames, logPath) {
  const pattern = buildPattern(expectedNames);
  let logStream = null;
  if (logPath) {
    mkdirSync(path.dirname(logPath), { recursive: true });
    logStream = createWriteStream(logPath, { encoding: "utf8" });
  }
  const writeLog = (chunk) => {
    if (logStream) logStream.write(chunk);
  };

  let captured = "";
  const child = spawn(
    process.execPath,
    ["--test", "--test-reporter=spec", `--test-name-pattern=${pattern}`, testFile],
    { stdio: ["ignore", "pipe", "pipe"] },
  );
  child.stdout.on("data", (chunk) => {
    process.stdout.write(chunk);
    writeLog(chunk);
    captured += chunk.toString("utf8");
  });
  child.stderr.on("data", (chunk) => {
    process.stderr.write(chunk);
    writeLog(chunk);
  });

  const { code, signal } = await new Promise((resolve, reject) => {
    child.once("error", reject);
    child.once("close", (c, s) => resolve({ code: c, signal: s }));
  });

  let exitCode = code ?? 1;
  const summary = parseNodeTestSummary(captured);
  if (signal) {
    const msg = `\n浏览器测试被信号中断：${signal}\n`;
    process.stderr.write(msg);
    writeLog(msg);
    exitCode = 1;
  } else if (!summary) {
    const msg = `\n未能读取到测试统计行，期望运行 ${expectedNames.length} 项\n`;
    process.stderr.write(msg);
    writeLog(msg);
    exitCode = 1;
  } else if (summary.tests !== expectedNames.length || summary.skipped !== 0 || summary.cancelled !== 0) {
    const msg = `\n测试项数对不上：本份应跑 ${expectedNames.length} 项，实际跑了 ${summary.tests} 项（通过 ${summary.pass}，失败 ${summary.fail}，跳过 ${summary.skipped}，取消 ${summary.cancelled}）\n`;
    process.stderr.write(msg);
    writeLog(msg);
    exitCode = 1;
  }

  if (logStream) {
    await new Promise((resolve) => logStream.end(resolve));
  }
  return exitCode;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const names = extractTestNames(readFileSync(opts.file, "utf8"));
  const parts = splitTests(names, opts.total);

  if (opts.check) {
    const detail = parts.map((p, i) => `第 ${i} 份 ${p.length} 项`).join("，");
    console.log(`共 ${names.length} 项，拆成 ${opts.total} 份：${detail}`);
    return;
  }
  if (!Number.isInteger(opts.shard) || opts.shard < 0 || opts.shard >= opts.total) {
    throw new Error(`--shard 必须是 0 到 ${opts.total - 1} 之间的整数，收到：${opts.shard}`);
  }
  if (opts.pattern) {
    process.stdout.write(buildPattern(parts[opts.shard]));
    return;
  }
  const exitCode = await runShard(opts.file, parts[opts.shard], opts.log);
  process.exit(exitCode);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((err) => {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
  });
}
