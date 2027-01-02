import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { PINNED_COUNT, buildPattern, extractTestNames, parseNodeTestSummary, splitTests } from "./split.mjs";

const APP_TEST = path.join(import.meta.dirname, "app.test.mjs");
const SPLIT_SCRIPT = path.join(import.meta.dirname, "split.mjs");

test("真实 app.test.mjs 拆成 3 份后总数严丝合缝，前 32 项全在第 0 份", () => {
  const source = readFileSync(APP_TEST, "utf8");
  const names = extractTestNames(source);
  const parts = splitTests(names, 3);
  assert.equal(parts.length, 3);
  assert.equal(parts[0].length, PINNED_COUNT);
  assert.deepEqual(parts[0], names.slice(0, PINNED_COUNT));
  assert.deepEqual(parts.flat(), names);
  assert.ok(Math.abs(parts[1].length - parts[2].length) <= 1);
});

test("遇到无法解析的 test( 写法或重名测试立即报错", () => {
  assert.throws(() => extractTestNames('test("正常", () => {})\ntest(`模板`, () => {})\n'), /测试项数对不上/);
  assert.throws(() => extractTestNames('test("同名", () => {})\ntest("同名", () => {})\n'), /重复/);
});

test("正则转义特殊字符且不会跨项误匹配", () => {
  const names = [
    "含问号 ? 和括号 (a+b) 与斜杠 a/b [1]",
    "含问号 ? 和括号 (a+b) 与斜杠 a/b [1] 扩展",
  ];
  const re = new RegExp(buildPattern([names[0]]));
  assert.equal(re.test(names[0]), true);
  assert.equal(re.test(names[1]), false);
});

test("运行分片时写出日志，且遇到跳过导致项数对不上会报错", () => {
  const tmp = mkdtempSync(path.join(os.tmpdir(), "pinejay-split-"));
  // 外层在 node --test 里运行，去掉 NODE_TEST_CONTEXT 避免内层被判为递归调用而跳过文件
  const cleanEnv = { ...process.env };
  delete cleanEnv.NODE_TEST_CONTEXT;
  try {
    const okFile = path.join(tmp, "ok.test.mjs");
    const lines = ['import test from "node:test";'];
    for (let i = 0; i < 34; i++) lines.push(`test("样例 ${i} (a/b?)", () => {});`);
    writeFileSync(okFile, lines.join("\n") + "\n");
    const logPath = path.join(tmp, "logs", "shard1.log");
    execFileSync(process.execPath, [SPLIT_SCRIPT, "--file", okFile, "--shard", "1", "--total", "3", "--log", logPath], {
      stdio: "pipe",
      env: cleanEnv,
    });
    const log = readFileSync(logPath, "utf8");
    const summary = parseNodeTestSummary(log);
    assert.deepEqual(summary, { tests: 1, pass: 1, fail: 0, cancelled: 0, skipped: 0 });

    // 如果有一条被 skip，脚本必须判错，不能悄悄放过
    const skipFile = path.join(tmp, "skip.test.mjs");
    const skipLines = ['import test from "node:test";'];
    for (let i = 0; i < 33; i++) skipLines.push(`test("样例 ${i}", () => {});`);
    skipLines.push('test("样例 33", { skip: true }, () => {});');
    writeFileSync(skipFile, skipLines.join("\n") + "\n");
    assert.throws(
      () => execFileSync(process.execPath, [SPLIT_SCRIPT, "--file", skipFile, "--shard", "2", "--total", "3"], { stdio: "pipe", env: cleanEnv }),
      /测试项数对不上/,
    );
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});
