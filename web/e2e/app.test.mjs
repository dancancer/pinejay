// 用合成照片和真实服务端走一遍主要操作：npm run build && npm run e2e（需要本机装有 Chrome）
import http from "node:http";
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { chromium } from "playwright-core";

const SERVER = join(import.meta.dirname, "../../server"), dir = mkdtempSync(join(tmpdir(), "pinejay-e2e-"));
let server, browser, address, page;
const errors = [];

before(async () => {
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
for i in range(240):
    make_photo(root / f"{i:03d}.jpg", seed=i, taken=f"{2008 + i // 15}-{1 + i % 12:02d}-{1 + i % 28:02d}T10:00:00", size=(240, 160) if i % 3 else (160, 240))
import shutil
shutil.copytree(root, root / "old", ignore=lambda d, names: [n for n in names if n > "004.jpg"])
for i in range(4):
    make_photo(root / f"burst/{i}.jpg", seed=999, taken=f"2023-12-31T10:00:{i * 2:02d}", note=str(i))
for i in range(9):
    make_photo(root / f"trip/{i}.jpg", seed=2000 + i, taken=f"2022-07-1{i // 3}T1{i % 3}:00:00", gps=(35.01, 135.77))
for i in range(12):
    make_photo(root / f"home/{i}.jpg", seed=3000 + i, taken=f"2022-{1 + i:02d}-03T10:00:00", gps=(30.25, 120.17))
`, join(dir, "photos")], { cwd: SERVER });
  execFileSync("uv", ["run", "pinejay", "--data-dir", join(dir, "data"), "add-folder", join(dir, "photos")], { cwd: SERVER });
  execFileSync("uv", ["run", "pinejay", "--data-dir", join(dir, "data"), "scan"], { cwd: SERVER });
  server = spawn("uv", ["run", "pinejay", "--data-dir", join(dir, "data"), "serve", "--desktop"], { cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/", PINEJAY_MODEL_URL: "http://127.0.0.1:1/{name}" } }); // 地形和模型不真的去下载
  const line = await new Promise(resolve => server.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
  address = line;
  browser = await chromium.launch({ channel: "chrome" });
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
  page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  await page.goto(`${line.url}/open?token=${line.token}`);
  await page.locator(".tile img").first().waitFor();
});
after(async () => {
  await browser?.close();
  const gone = new Promise(resolve => server?.once("exit", resolve));
  server?.stdin.end();
  await gone;
  rmSync(dir, { recursive: true, force: true });
});
// 默认主题的标识是 wing，各项按主题循环的检查都覆盖三套
const LOOKS = ["wing", "tabs", "calendar"], LOOK_NAMES = { wing: "默认主题", tabs: "年份标签", calendar: "挂历" };
const useLook = async look => {
  await page.goto(`${address.url}/settings`);
  await page.getByRole("button", { name: LOOK_NAMES[look] }).click();
  await page.waitForFunction(v => document.documentElement.dataset.look === v, look);
};
/** 大图工具条放得下就直接点，窄了在“更多操作”里。 */
const viewerMenu = async (p, name) => { await p.locator(".vbar").waitFor(); const b = p.locator(".vbar").getByRole("button", { name, exact: true }); if (await b.isVisible()) return b.click(); await p.locator(".vbar").getByRole("button", { name: "更多操作" }).click(); await p.getByRole("menuitem", { name }).click(); };
const home = async () => { await page.goto(address.url); await page.locator(".tile img").first().waitFor(); };

test("只画屏幕附近的照片，跳到最早的年份也对得上", async () => {
  assert.ok(await page.locator(".tile").count() < 120, "滚动区域没有锁住高度，全库都画出来了");
  assert.equal(await page.locator(".years [aria-current]").textContent(), "2023");
  await page.locator(".years button").last().click();
  await page.waitForFunction(() => document.querySelector(".years [aria-current]").textContent === "2008");
  await page.locator(".day", { hasText: "2008年" }).first().waitFor();
});

test("看大图：翻页、加星标、Esc 返回；刷新后星标还在", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  const first = await page.locator(".stage > img").getAttribute("src");
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(src => document.querySelector(".stage > img")?.getAttribute("src") !== src, first);
  const saved = page.waitForResponse(r => r.url().endsWith("/photos/star") && r.ok());
  await page.keyboard.press("s");
  await saved;
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  await page.reload();
  await page.locator(".tile.starred").waitFor();
  assert.equal(await page.locator(".tile.starred").count(), 1);
});

test("选几张放进新相册", async () => {
  await home();
  // 重新打开会回到上次看的位置；先回到顶部等照片墙停稳，再按次序点
  await page.waitForTimeout(400);
  await page.evaluate(() => { document.querySelector(".scroll").scrollTop = 0; });
  await page.waitForFunction(() => document.querySelector(".years [aria-current]")?.textContent === "2023");
  await page.waitForTimeout(200);
  for (const i of [0, 2, 3]) { await page.locator(".tile").nth(i).hover(); await page.locator(".tile .pick").nth(i).click(); }
  await page.getByRole("button", { name: "放进相册" }).click();
  await page.getByRole("button", { name: "新建相册" }).click();
  await page.getByLabel("相册名称").fill("测试相册");
  await page.getByRole("button", { name: "新建", exact: true }).click();
  await page.getByRole("link", { name: "相册" }).click();
  await page.getByRole("button", { name: /测试相册.*3 张/ }).click();
  await page.locator(".tile").nth(2).waitFor();
  assert.equal(await page.locator(".tile").count(), 3);
});

test("找不到时给出提示，清空后回到全部", async () => {
  await page.getByRole("searchbox").fill("绝对没有的词");
  await page.keyboard.press("Enter");
  await page.getByRole("heading", { name: "没有找到" }).waitFor();
  await page.getByRole("button", { name: "清除" }).click();
  await page.locator(".tile img").first().waitFor();
});

test("地图和设置能打开，全程没有页面错误", async () => {
  await page.getByRole("link", { name: "地图" }).click();
  await page.locator(".pin").first().waitFor();
  assert.ok(await page.locator(".pin").count() >= 2); // 杭州和京都
  await page.locator(".maplibregl-ctrl-attrib a", { hasText: "GeoNames" }).waitFor({ state: "attached" }); // 底图画好以后才有
  await page.getByRole("link", { name: "设置" }).click();
  await page.getByText("已连接，270 张").waitFor();
  assert.deepEqual(errors, []);
});

test("一模一样的照片只显示一张，设置里能看到其他几份在哪", async () => {
  await page.goto(`${address.url}/settings`);
  await page.getByRole("button", { name: "看看是哪些" }).click();
  await page.locator(".copies li").first().waitFor();
  assert.equal(await page.locator(".copies li").count(), 5);
  assert.match(await page.locator(".copies li").first().innerText(), /photos\/old\/00\d\.jpg/);
  const shown = await page.evaluate(async () => (await (await fetch("/api/v1/library")).json()).photos);
  assert.equal(shown, 262);
});

test("改一张的时间，同一台相机的一起改；在设置里能撤销", async () => {
  await home();
  await page.locator(".years button").last().click();
  await page.locator(".day", { hasText: "2008年" }).first().waitFor();
  await page.locator(".tile .open").last().click();
  await page.getByRole("button", { name: "改时间" }).click();
  await page.getByLabel(/同一文件夹里这台相机的 2\d\d 张/).check();
  await page.locator('.details input[type="datetime-local"]').fill("2001-02-03T04:05:06");
  await page.getByRole("button", { name: "保存" }).click();
  await page.locator(".details h2", { hasText: "2001年2月3日" }).waitFor();
  await page.goto(`${address.url}/settings`);
  await page.getByText(/往前调了 \d+/).waitFor();
  await page.getByRole("button", { name: "撤销" }).click();
  await page.getByText(/往前调了/).waitFor({ state: "detached" });
});

test("令牌只显示一次，可以收回；备份能手动做", async () => {
  assert.equal(await page.locator("#set-backup h2").innerText(), "备份相册和标记");
  await page.getByPlaceholder(/给谁用/).fill("测试助手");
  await page.getByRole("button", { name: "发一个令牌" }).click();
  const token = await page.locator(".fresh code").innerText();
  const status = () => page.evaluate(async key => (await fetch("/api/v1/library", { headers: { Authorization: `Bearer ${key}` }, credentials: "omit" })).status, token);
  assert.equal(await status(), 200);
  await page.getByRole("button", { name: "收回" }).click();
  await page.getByRole("button", { name: "收回" }).waitFor({ state: "detached" });
  assert.equal(await status(), 401);
  await page.getByRole("button", { name: "现在备份" }).click();
  await page.getByText(/最近一份：/).waitFor();
});

test("连拍收成一叠：大图下面能逐张看，设置里能关掉", async () => {
  await home();
  const stack = page.locator(".tile", { has: page.locator(".many", { hasText: "4" }) });
  await stack.locator(".open").click();
  const strip = page.locator(".strip button");
  await strip.first().waitFor();
  assert.equal(await strip.count(), 4);
  const other = page.locator('.strip button[aria-pressed="false"]').last(), src = await page.locator(".stage > img").getAttribute("src");
  await other.click();
  await page.waitForFunction(old => document.querySelector(".stage > img")?.getAttribute("src") !== old, src);
  assert.equal(await strip.count(), 4);
  await page.keyboard.press("ArrowRight"); // 翻到下一张时离开这一叠，而不是停在原地
  await page.locator(".strip").waitFor({ state: "detached" });
  await page.keyboard.press("Escape");
  const count = () => page.evaluate(async () => (await (await fetch("/api/v1/library")).json()).photos);
  const before = await count();
  await page.goto(`${address.url}/settings`);
  await page.getByRole("switch", { name: /把相似的照片收到一起/ }).click();
  for (let i = 0; i < 50 && await count() !== before + 3; i++) await page.waitForTimeout(100);
  assert.equal(await count(), before + 3);
});

test("旅行列在相册页，能存成自动相册；自动相册不出现在“放进相册”里", async () => {
  await page.goto(`${address.url}/albums`);
  await page.locator(".trips button", { hasText: "日本 京都" }).click();
  await page.locator(".tile img").first().waitFor();
  assert.equal(await page.locator(".tile").count(), 9);
  await page.getByRole("button", { name: "存成自动相册" }).click();
  assert.equal(await page.getByLabel("相册名称").inputValue(), "日本 京都");
  await page.getByLabel("相册名称").fill("那年京都");
  await page.getByRole("button", { name: "新建", exact: true }).click();
  await page.locator(".title h1", { hasText: "那年京都" }).waitFor();
  await page.locator(".tile img").first().waitFor();
  assert.equal(await page.locator(".tile").count(), 9);
  await page.locator(".tile").first().hover();
  await page.locator(".tile .pick").first().click();
  assert.equal(await page.getByRole("button", { name: "移出相册" }).count(), 0);
  await page.getByRole("button", { name: "放进相册" }).click();
  await page.getByRole("button", { name: "新建相册" }).waitFor();
  assert.equal(await page.locator('[role="dialog"] button', { hasText: "那年京都" }).count(), 0);
  await page.keyboard.press("Escape");
});

test("英文界面里的地名是英文", async () => {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "en-US", storageState: await page.context().storageState() });
  const p = await context.newPage();
  await p.goto(`${address.url}/albums`);
  await p.locator(".trips button", { hasText: "Kyoto, Japan" }).click();
  await p.locator(".day .pl", { hasText: "Kyoto" }).first().waitFor();
  assert.ok(await p.locator(".day .pl .place-pin").count(), "照片自带定位的地名前应有定位图标");
  if (process.env.SHOT) await p.screenshot({ path: `${process.env.SHOT}/en-trip.png` });
  await p.locator(".tile .open, .tile button").first().click();
  await p.locator("aside", { hasText: "Kyoto, Japan" }).waitFor();
  await p.locator(".stage img").first().waitFor();
  await p.waitForTimeout(400);
  if (process.env.SHOT) await p.screenshot({ path: `${process.env.SHOT}/en-photo.png` });
  await context.close();
});

test("第一次接看图模型：选好的模型、同时看几张和跳过思考都会存下来", async () => {
  const asked = [], model = http.createServer((req, res) => {
    let body = "";
    req.on("data", d => body += d).on("end", () => {
      if (body) asked.push(JSON.parse(body));
      res.end(JSON.stringify(req.method === "GET" ? { data: [{ id: "see-1" }, { id: "see-2" }] } : { choices: [{ message: { content: "蓝色" } }] }));
    });
  }).listen(0, "127.0.0.1");
  await new Promise(resolve => model.once("listening", resolve));
  const save = change => page.evaluate(c => fetch("/api/v1/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(c) }).then(r => r.json()), change);
  try {
    await save({ analysis_paused: true });
    await page.goto(`${address.url}/settings`);
    const adv = page.locator("details#set-advanced");
    assert.equal(await adv.evaluate(el => el.open), false);
    await page.locator("#set-advanced summary").click();
    let saved = page.waitForResponse(r => r.url().endsWith("/settings") && r.request().method() === "PATCH");
    await adv.getByRole("switch", { name: /跳过思考/ }).click();
    await saved;
    saved = page.waitForResponse(r => r.url().endsWith("/settings") && r.request().method() === "PATCH");
    await adv.getByLabel("同时看几张").fill("8");
    await adv.getByLabel("同时看几张").press("Enter");
    await saved;
    await page.getByRole("button", { name: "接上模型" }).click();
    const form = page.locator("#set-smart form.form");
    await form.getByLabel("服务地址").fill(`http://127.0.0.1:${model.address().port}/v1`);
    await form.getByRole("button", { name: "连接" }).click();
    await form.getByRole("combobox", { name: "用哪个模型" }).waitFor();
    await form.getByRole("button", { name: "开始看照片" }).click();
    await page.getByText("正在使用 see-1").waitFor();
    const s = await save({});
    assert.deepEqual([s.vision_model, s.vision_concurrency, s.vision_extra_body], ["see-1", 8, { chat_template_kwargs: { enable_thinking: false } }]);
    assert.equal(asked.length, 1); // 暂停时只有试用的那一次
  } finally {
    await save({ vision_enabled: false, vision_concurrency: 2, vision_extra_body: {}, analysis_paused: false });
    model.close();
  }
});

test("换找图用的模型：说清要下多少、下到哪了、用的是不是显卡", async () => {
  const save = change => page.evaluate(c => fetch("/api/v1/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(c) }).then(r => r.json()), change);
  const insight = {}, embed = { done: 5, total: 20 };
  const change = async (url, edit) => page.route(url, async route => { const response = await route.fetch(), data = await response.json(); edit(data); await route.fulfill({ json: data }); });
  try {
    await save({ analysis_paused: true, semantic_enabled: true }); // 暂停着，不会真的去下载
    await change("**/api/v1/library", d => { d.features.semantic_search = "ready"; });
    await change("**/api/v1/scan", d => { Object.assign(d.insight, insight); Object.assign(d.progress.embed, embed); });
    const shows = async text => { await page.goto(`${address.url}/settings`); await page.locator(".switch-row", { hasText: "用一句话找图" }).getByText(text).waitFor(); };
    await shows("已看 5 / 20 张");
    await page.locator("#set-advanced summary").click();
    const choice = page.getByRole("combobox", { name: "找图用的模型" });
    await choice.click();
    assert.deepEqual(await page.getByRole("option").allTextContents(), ["标准（约 191 MB）", "更准确（约 1.6 GB）"]);
    const saved = page.waitForResponse(r => r.url().endsWith("/settings") && r.request().method() === "PATCH");
    await page.getByRole("option", { name: "更准确（约 1.6 GB）" }).click();
    await saved;
    assert.equal((await save({})).semantic_model, "accurate");
    Object.assign(insight, { running: true, stage: "embed", semantic_download: { done: 4e8, total: 1.6e9 } });
    await shows("正在下载模型 400.0 MB / 1.6 GB");
    await page.locator(".status", { hasText: "正在下载模型" }).waitFor();
    Object.assign(insight, { semantic_download: null, semantic_device: { on: "gpu", reason: null } });
    await shows("分析画面用的是显卡。");
    insight.semantic_device = { on: "cpu", reason: "no_usable_gpu" };
    await shows("没有找到能用的显卡");
    Object.assign(insight, { semantic_device: { on: "cpu", reason: "no_gpu_support" }, semantic_problem: "模型下载不了" }); // 没装显卡版的不提显卡
    await shows("模型下载不了");
    assert.equal(await page.getByText("分析画面用的是").count(), 0);
  } finally {
    await page.unrouteAll({ behavior: "wait" });
    await save({ semantic_enabled: false, semantic_model: "standard", analysis_paused: false });
  }
});

test("打开地形：在地图上说明大小并显示进度与出错，下好以后地图自己重画，关掉就擦掉", async () => {
  const relief = { top: 0, download: null, problem: null }, asked = [], change = () => page.route("**/api/v1/scan", async route => { const data = await (await route.fetch()).json(); await route.fulfill({ json: { ...data, relief } }); });
  const saved = () => page.waitForResponse(r => r.url().endsWith("/settings") && r.request().method() === "PATCH").then(r => r.json());
  try {
    await change();
    await page.route("**/relief/**", route => { asked.push(new URL(route.request().url()).pathname); return route.fulfill({ status: 404 }); });
    await page.goto(`${address.url}/settings`);
    assert.equal(await page.locator("#set-map").count(), 0);
    await page.goto(`${address.url}/map`);
    await page.locator(".pin").first().waitFor();
    const btn = page.locator(".map-btn button");
    assert.equal(await btn.getAttribute("aria-pressed"), "false");
    await btn.click();
    const dlg = page.getByRole("dialog");
    await dlg.getByText(/57 MB/).waitFor();
    let saving = saved();
    Object.assign(relief, { download: { done: 2e7, total: 56_940_544 } });
    await dlg.getByRole("button", { name: "开启并下载" }).click();
    assert.equal((await saving).map_relief, "on");
    await page.locator(".map-status", { hasText: "正在下载地形 20.0 MB / 56.9 MB" }).waitFor();
    await page.locator(".status", { hasText: "正在下载地形" }).waitFor();
    await page.waitForTimeout(1200);
    assert.deepEqual(asked, []);
    Object.assign(relief, { top: 6, download: null });
    await page.waitForRequest(/\/relief\/light\/[0-6]\/\d+\/\d+\.webp$/); // 没有刷新页面
    Object.assign(relief, { top: 0, problem: "地形下载不了：连不上" });
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await page.locator(".map-status", { hasText: "地形下载不了：连不上" }).waitFor();
    saving = saved();
    await btn.click();
    assert.equal((await saving).map_relief, "off");
    await page.waitForFunction(() => document.querySelector(".map-btn button")?.getAttribute("aria-pressed") === "false");
    assert.deepEqual(errors, []);
  } finally {
    await page.unrouteAll({ behavior: "wait" });
    await page.evaluate(() => fetch("/api/v1/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ map_relief: "auto" }) }));
  }
});

test("问不到整理进度时，地图的底图照样画", async () => {
  try {
    await page.route("**/api/v1/scan", route => route.fulfill({ status: 500, json: { error: { code: "internal_error", message: "服务端出错了" } } }));
    const drawn = page.waitForRequest(/\/assets\/cities-.*\.json$/);
    await page.goto(`${address.url}/map`);
    await drawn;
    await page.locator(".pin").first().waitFor();
  } finally {
    await page.unrouteAll({ behavior: "wait" });
  }
});

test("设置里切换主题配色马上生效，刷新后仍然保持；默认主题颜色固定，不显示配色", async () => {
  await page.goto(`${address.url}/settings`);
  await page.getByRole("button", { name: "默认主题" }).waitFor();
  assert.equal(await page.getByRole("group", { name: "配色" }).count(), 0);
  await useLook("tabs");
  const group = page.getByRole("group", { name: "配色" });
  const pine = group.getByRole("button", { name: "松林绿" });
  await pine.click();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.palette), "pine");
  assert.equal(await pine.getAttribute("aria-pressed"), "true");
  await page.reload();
  await page.getByRole("group", { name: "配色" }).waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.palette), "pine");
  await page.getByRole("group", { name: "配色" }).getByRole("button", { name: "松鸦蓝" }).click();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.palette), "jay");
  await useLook("wing");
  assert.deepEqual(errors, []);
});

test("大图里操作时间单选组时方向键不翻页、不误关大图", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  const src = await page.locator(".stage > img").getAttribute("src");
  await page.getByRole("button", { name: "改时间" }).click();
  const one = page.getByRole("radio", { name: "只改这一张" });
  await one.waitFor();
  await one.focus();
  await page.keyboard.press("ArrowRight");
  assert.equal(await page.locator(".stage > img").getAttribute("src"), src);
  assert.equal(await page.locator(".viewer").count(), 1);
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  assert.deepEqual(errors, []);
});

test("弹窗关闭后焦点回到原按钮；原按钮消失时落到主区域不丢到 body", async () => {
  await page.goto(`${address.url}/albums`);
  const createBtn = page.getByRole("button", { name: "新建相册" });
  await createBtn.click();
  await page.getByLabel("相册名称").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("dialog").waitFor({ state: "detached" });
  assert.equal(await page.evaluate(() => document.activeElement?.textContent?.trim()), "新建相册");

  // 建一个临时相册再删除，原删除按钮卸载后焦点应落在 main 而非 body
  await createBtn.click();
  await page.getByLabel("相册名称").fill("待删相册");
  await page.getByRole("button", { name: "新建", exact: true }).click();
  await page.locator(".title h1", { hasText: "待删相册" }).waitFor();
  await page.getByRole("button", { name: "删除相册" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "删除相册" }).click();
  await page.waitForURL(`${address.url}/albums`);
  assert.equal(await page.evaluate(() => document.activeElement?.tagName), "MAIN");
  assert.deepEqual(errors, []);
});

test("多选后在放进相册弹窗按 Esc 不清空已选；无 Tooltip 时一次 Esc 关大图", async () => {
  await home();
  for (const i of [0, 1]) { await page.locator(".tile").nth(i).hover(); await page.locator(".tile .pick").nth(i).click(); }
  await page.locator(".bar", { hasText: "已选 2 张" }).waitFor();
  await page.getByRole("button", { name: "放进相册" }).click();
  await page.getByRole("dialog").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("dialog").waitFor({ state: "detached" });
  assert.equal(await page.locator(".bar", { hasText: "已选 2 张" }).count(), 1);
  await page.keyboard.press("Escape");
  await page.locator(".bar").waitFor({ state: "detached" });

  // 聚焦大图顶栏图标按钮后按一次 Esc 直接退出大图
  await page.locator(".tile .open").first().click();
  await page.locator(".viewer").waitFor();
  await page.locator(".vbar .star").focus();
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  assert.deepEqual(errors, []);
});

test("大图末尾是自动修图切换组时按 Tab 焦点回绕不逃出大图", async () => {
  await page.route("**/api/v1/photos/*", async route => {
    if (!/\/api\/v1\/photos\/\d+$/.test(route.request().url())) return route.continue();
    const data = await (await route.fetch()).json();
    data.description = null;
    data.adjustment = { keep_original: false, changes: [{ field: "exposure", value: 0.5 }] };
    await route.fulfill({ json: data });
  });
  try {
    await home();
    await page.locator(".tile .open").first().click();
    const adjusted = page.getByRole("radio", { name: "修过的" });
    await adjusted.waitFor();
    await adjusted.focus();
    await page.keyboard.press("Tab");
    const inside = await page.evaluate(() => {
      const a = document.activeElement;
      return !!a && a !== document.body && !!a.closest(".viewer");
    });
    assert.equal(inside, true);
    await page.keyboard.press("Escape");
    await page.locator(".viewer").waitFor({ state: "detached" });
  } finally {
    await page.unroute("**/api/v1/photos/*");
  }
  assert.deepEqual(errors, []);
});

test("自动修好的图：下载菜单写明尺寸，现做时有提示，文件名正确，失败说原因", async () => {
  let edge = null, fail = false;
  await page.route("**/api/v1/photos/*", async route => {
    if (!/\/api\/v1\/photos\/\d+$/.test(route.request().url())) return route.continue();
    const data = await (await route.fetch()).json();
    data.adjustment = { keep_original: false, changes: [{ field: "exposure", value: 0.5 }], download_url: `/api/v1/photos/${data.id}/adjusted`, download_edge: edge };
    await route.fulfill({ json: data });
  });
  await page.route("**/api/v1/photos/*/adjusted", async route => {
    await new Promise(r => setTimeout(r, 400));
    if (fail) return route.fulfill({ status: 500, json: { error: { code: "render_failed", message: "没做出来" } } });
    await route.fulfill({ contentType: "image/jpeg", body: "jpeg", headers: { "Content-Disposition": `attachment; filename="IMG_1.jpg"; filename*=UTF-8''${encodeURIComponent("IMG_1-自动修图.jpg")}` } });
  });
  const open = async () => {
    await home();
    await page.locator(".tile .open").first().click();
    await page.getByRole("radio", { name: "修过的" }).waitFor();
    await page.getByRole("button", { name: "下载原图" }).click();
    return page.getByRole("menuitem", { name: /下载自动修好的图/ });
  };
  try {
    let item = await open();
    assert.match(await item.textContent(), /全尺寸/);
    assert.ok(await page.getByRole("menuitem").count() >= 2, "原文件仍可下载");
    const saved = page.waitForEvent("download");
    await item.click();
    await page.getByText("正在做自动修好的图").waitFor();
    assert.equal((await saved).suggestedFilename(), "IMG_1-自动修图.jpg");
    await page.getByText("正在做自动修好的图").waitFor({ state: "detached" });

    edge = 1600; fail = true;
    item = await open();
    assert.match(await item.textContent(), /1600 像素/);
    await item.click();
    await page.getByText("没能做出自动修好的图").waitFor();
  } finally {
    await page.unroute("**/api/v1/photos/*/adjusted");
    await page.unroute("**/api/v1/photos/*");
  }
  assert.deepEqual(errors, []);
});

test("提示条避开多选工具条与手机底栏；超长相册名一行截断不撑破弹窗", async () => {
  // 电脑端：多选报错时提示条在 .bar 上方不重叠
  await page.route("**/api/v1/photos/star", route => route.fulfill({ status: 500, json: { error: { code: "internal_error", message: "星标保存失败" } } }));
  try {
    await home();
    await page.locator(".tile").first().hover();
    await page.locator(".tile .pick").first().click();
    await page.locator(".bar").getByRole("button", { name: /星标/ }).click();
    await page.locator("[data-sonner-toast]").first().waitFor();
    const gapDesktop = await page.evaluate(() => {
      const bar = document.querySelector(".bar").getBoundingClientRect();
      const toast = document.querySelector("[data-sonner-toast]").getBoundingClientRect();
      return bar.top - toast.bottom;
    });
    assert.ok(gapDesktop >= 0, `桌面端提示条盖住了多选栏：gap=${gapDesktop}`);
  } finally {
    await page.unroute("**/api/v1/photos/star");
  }

  // 超长相册名在放进相册弹窗中截断且不撑破弹窗
  const longName = "非常长的相册名称".repeat(20);
  await page.route("**/api/v1/albums", async route => {
    if (route.request().method() !== "GET") return route.continue();
    const data = await (await route.fetch()).json();
    data.albums = [{ id: 9999, title: longName, photos: 12, not_found: 0, cover_photo_id: null, cover_chosen: false, filters: null }, ...data.albums];
    await route.fulfill({ json: data });
  });
  try {
    await home();
    await page.locator(".tile").first().hover();
    await page.locator(".tile .pick").first().click();
    await page.getByRole("button", { name: "放进相册" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByText("12 张").waitFor();
    const fit = await page.evaluate(() => {
      const d = document.querySelector('[role="dialog"]').getBoundingClientRect();
      const btn = document.querySelector('[role="dialog"] .browse li:nth-child(2) button');
      const label = btn.querySelector("span:first-child");
      const count = btn.querySelector("span:last-child").getBoundingClientRect();
      return { width: d.width, truncated: label.scrollWidth > label.clientWidth, countInside: count.right <= d.right };
    });
    assert.ok(fit.width <= 460, `弹窗被长相册名撑宽：${fit.width}`);
    assert.equal(fit.truncated, true);
    assert.equal(fit.countInside, true);
    await page.keyboard.press("Escape");
  } finally {
    await page.unroute("**/api/v1/albums");
  }

  // 手机端：提示条避开底部导航栏
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  try {
    await mp.route("**/api/v1/photos/star", route => route.fulfill({ status: 500, json: { error: { code: "internal_error", message: "手机端提示测试" } } }));
    await mp.goto(address.url);
    await mp.locator(".tile .pick").first().waitFor({ state: "attached" });
    await mp.locator(".tile .pick").first().click({ force: true });
    await mp.locator(".bar").getByRole("button", { name: /星标/ }).click();
    await mp.locator("[data-sonner-toast]").first().waitFor();
    const rects = await mp.evaluate(() => ({
      nav: document.querySelector("nav.side").getBoundingClientRect(),
      bar: document.querySelector(".bar").getBoundingClientRect(),
      toast: document.querySelector("[data-sonner-toast]").getBoundingClientRect(),
    }));
    assert.ok(rects.toast.bottom <= rects.nav.top, `手机端提示条盖住底栏：toast=${rects.toast.bottom}, nav=${rects.nav.top}`);
    assert.ok(rects.toast.bottom <= rects.bar.top, `手机端提示条盖住多选栏：toast=${rects.toast.bottom}, bar=${rects.bar.top}`);
  } finally {
    await mobile.close();
  }
  assert.deepEqual(errors, []);
});

test("搜索认出地点和年份成标签，可点回普通词；相册和旅行里搜索只限范围，清空回原页", async () => {
  // 1. 全库搜索：识别出“京都”和“2022”，点标签可退回普通词，刷新保留状态，条件可存成自动相册
  await home();
  await page.getByRole("searchbox").fill("京都 2022");
  await page.keyboard.press("Enter");
  const placeChip = page.getByRole("button", { name: /地点：京都/ });
  const yearChip = page.getByRole("button", { name: /2022 年/ });
  await placeChip.waitFor();
  await yearChip.waitFor();
  await page.locator(".tile").nth(8).waitFor();
  assert.equal(await page.locator(".tile").count(), 9);
  assert.equal(await page.getByRole("button", { name: "存成自动相册" }).count(), 1);
  assert.equal(await page.getByRole("radio", { name: "按画面" }).count(), 0);
  await placeChip.click();
  await placeChip.waitFor({ state: "detached" });
  assert.match(page.url(), /plain=/);
  await page.reload();
  await yearChip.waitFor();
  assert.equal(await placeChip.count(), 0);

  // 2. 在普通相册里搜索：默认只在相册里找，不带出相册外照片，不显示“存成自动相册”，没找到时可一键去全部照片找，清空回相册页
  await page.goto(`${address.url}/albums`);
  await page.getByRole("button", { name: /测试相册.*3 张/ }).click();
  await page.locator(".tile").nth(2).waitFor();
  const albumPath = new URL(page.url()).pathname;
  await page.getByRole("searchbox").fill("京都");
  await page.keyboard.press("Enter");
  const scopeChip = page.getByRole("button", { name: /不再只限“测试相册”/ });
  await scopeChip.waitFor();
  assert.equal(await page.getByRole("button", { name: "存成自动相册" }).count(), 0);
  await page.getByRole("heading", { name: "没有找到" }).waitFor();
  // 清空搜索回到原来的相册页
  await page.getByRole("button", { name: "清除" }).click();
  await page.waitForFunction(p => location.pathname === p, albumPath);
  await page.locator(".tile").nth(2).waitFor();
  // 再搜一次点“去全部照片找”，立即搜出全库的 9 张京都照片
  await page.getByRole("searchbox").fill("京都");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: "去全部照片找", exact: true }).click();
  await page.locator(".tile").nth(8).waitFor();
  assert.equal(await page.locator(".tile").count(), 9);
  assert.equal(await scopeChip.count(), 0);

  // 3. 自动相册里搜索不带出相册外照片（“那年京都”只有 2022 年京都的 9 张）
  await page.goto(`${address.url}/albums`);
  await page.getByRole("button", { name: /那年京都.*9 张/ }).click();
  await page.locator(".tile").nth(8).waitFor();
  await page.getByRole("searchbox").fill("杭州");
  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: /不再只限“那年京都”/ }).waitFor();
  await page.getByRole("heading", { name: "没有找到" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "存成自动相册" }).count(), 0);

  // 4. 开启“用一句话找图”时无按画面/按文字切换，点标签改回普通词后走 semantic 且隐藏“存成自动相册”
  const semanticUrls = [];
  await page.route("**/api/v1/library", async route => {
    const data = await (await route.fetch()).json();
    data.features.semantic_search = "ready";
    await route.fulfill({ json: data });
  });
  await page.route("**/api/v1/photos?*", async route => {
    const url = route.request().url();
    if (url.includes("semantic=")) {
      semanticUrls.push(url);
      // 先发给真服务端核对参数合法（不会因参数重名或格式错返回 400）
      const real = await route.fetch();
      assert.notEqual(real.status(), 400, `参数被真服务端拒绝：${url}`);
      return route.fulfill({ json: { photos: [], next_cursor: null, total: 0, less_similar: 0, less_similar_cursor: null } });
    }
    return route.continue();
  });
  try {
    await home();
    await page.getByRole("searchbox").fill("京都");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: /地点：京都.*当成画面找/ }).waitFor();
    assert.equal(await page.getByRole("button", { name: "存成自动相册" }).count(), 1);
    await page.getByRole("button", { name: /地点：京都.*当成画面找/ }).click();
    await page.getByRole("heading", { name: "没有找到" }).waitFor();
    assert.ok(semanticUrls.some(u => u.includes("semantic=")), "点回普通词后应走按画面搜索");
    assert.equal(await page.getByRole("button", { name: "存成自动相册" }).count(), 0);
  } finally {
    await page.unroute("**/api/v1/library");
    await page.unroute("**/api/v1/photos?*");
  }
  assert.deepEqual(errors, []);
});

test("看大图缩放：双击、按钮、键盘，放大后滑动不翻页，切图还原", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  const img = page.locator(".stage > img");
  await img.waitFor();
  const firstSrc = await img.getAttribute("src");
  assert.equal(await img.getAttribute("data-scale"), "1.00");

  // 双击放大到 2.5 倍，再双击还原
  await img.dblclick();
  assert.equal(await img.getAttribute("data-scale"), "2.50");
  await img.dblclick();
  assert.equal(await img.getAttribute("data-scale"), "1.00");

  // 按钮与键盘 + / - / 0
  await page.getByRole("button", { name: "放大" }).click();
  assert.equal(await img.getAttribute("data-scale"), "2.50");
  await page.getByRole("button", { name: "还原大小" }).click();
  assert.equal(await img.getAttribute("data-scale"), "1.00");
  await page.keyboard.press("+");
  assert.ok(Number(await img.getAttribute("data-scale")) > 1.3);
  await page.keyboard.press("0");
  assert.equal(await img.getAttribute("data-scale"), "1.00");

  // 放大后左右滑动不翻页、下滑不关闭
  await page.getByRole("button", { name: "放大" }).click();
  const swipe = (x0, y0, x1, y1) => page.evaluate(([a, b, c, d]) => {
    const el = document.querySelector(".stage");
    const mk = (x, y) => new Touch({ identifier: 1, target: el, clientX: x, clientY: y });
    el.dispatchEvent(new TouchEvent("touchstart", { touches: [mk(a, b)], changedTouches: [mk(a, b)], bubbles: true }));
    el.dispatchEvent(new TouchEvent("touchmove", { touches: [mk(c, d)], changedTouches: [mk(c, d)], bubbles: true, cancelable: true }));
    el.dispatchEvent(new TouchEvent("touchend", { touches: [], changedTouches: [mk(c, d)], bubbles: true }));
  }, [x0, y0, x1, y1]);
  await swipe(500, 350, 260, 350);
  assert.equal(await img.getAttribute("src"), firstSrc);
  await swipe(500, 200, 500, 420);
  assert.equal(await page.locator(".viewer").count(), 1);

  // 方向键任何时候都能翻页，换照片后回到 1 倍
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(old => document.querySelector(".stage > img")?.getAttribute("src") !== old, firstSrc);
  assert.equal(await img.getAttribute("data-scale"), "1.00");
  const secondSrc = await img.getAttribute("src");
  // 缩回 1 倍后左右滑动恢复翻页
  await swipe(500, 350, 260, 350);
  await page.waitForFunction(old => document.querySelector(".stage > img")?.getAttribute("src") !== old, secondSrc);
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  assert.deepEqual(errors, []);
});

test("看大图：缩略图列表换边和收起、收起工具条、全屏几秒不动就藏、自动播放、归档后接着看下一张还能撤销", async () => {
  await home();
  const img = page.locator(".stage > img"), film = page.locator(".film"), now = film.locator('button[aria-current="true"]'), bar = page.locator(".vbar");
  const src = () => img.getAttribute("src"), moved = old => page.waitForFunction(o => document.querySelector(".stage > img")?.getAttribute("src") !== o, old);
  const open = n => page.locator(".tile .open").nth(n).click(), more = name => viewerMenu(page, name);
  await open(3);
  await img.waitFor(); await now.waitFor();
  assert.ok((await film.boundingBox()).y > (await img.boundingBox()).y, "默认在照片下方");

  // 点缩略图换照片，方向键翻页时高亮跟着走
  let old = await src();
  await film.locator('button[aria-current="true"] + button').click();
  await moved(old);
  const label = await now.getAttribute("aria-label");
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(l => document.querySelector('.film button[aria-current="true"]')?.getAttribute("aria-label") !== l, label);

  // 放到左侧，刷新后还记得；直接打开很早以前的照片，前后翻页和列表也接得上
  await page.getByRole("button", { name: "放到左侧" }).click();
  await page.locator(".film.left").waitFor();
  assert.ok((await film.boundingBox()).x < (await img.boundingBox()).x);
  const early = await page.evaluate(async () => (await (await fetch("/api/v1/photos?sort=oldest&limit=5")).json()).photos[3].id);
  await page.goto(`${address.url}/?photo=${early}`);
  await page.locator(".film.left").waitFor(); await now.waitFor();
  old = await src();
  await page.keyboard.press("ArrowLeft");
  await moved(old);

  // 收起列表和工具条，照片变大；都能再放出来
  await page.getByRole("button", { name: "放到下方" }).click();
  const height = async () => (await page.locator(".stage").evaluate(s => { const c = getComputedStyle(s); return s.clientHeight - parseFloat(c.paddingTop) - parseFloat(c.paddingBottom); }));
  const h0 = await height();
  await film.getByRole("button", { name: "收起缩略图列表" }).click();
  await film.waitFor({ state: "detached" });
  const h1 = await height();
  await more("收起工具条");
  await bar.waitFor({ state: "detached" });
  assert.ok(h1 > h0 + 60 && await height() > h1 + 40);
  await page.getByRole("button", { name: "展开工具条" }).click();
  await bar.waitFor();
  await page.keyboard.press("t");
  await film.waitFor();

  // 全屏：照片贴满屏幕，信息栏先让开，三秒不动全藏起来；Esc 先退全屏，不关大图
  const isFull = want => page.waitForFunction(w => !!document.fullscreenElement === w, want);
  await more("全屏");
  await isFull(true);
  await page.locator(".viewer.full").waitFor();
  assert.equal(await page.locator(".details").count(), 0);
  const fit = await img.evaluate(el => Math.min(Math.abs(el.offsetWidth - innerWidth), Math.abs(el.offsetHeight - innerHeight)));
  assert.ok(fit <= 1, `照片没有贴满屏幕，差 ${fit}px`);
  await page.mouse.move(600, 400);
  await page.locator(".viewer.idle").waitFor({ timeout: 6000 });
  await page.waitForFunction(() => getComputedStyle(document.querySelector(".vbar")).visibility === "hidden");
  await page.mouse.move(660, 440);
  await page.waitForFunction(() => !document.querySelector(".viewer.idle"));
  await page.keyboard.press("Escape");
  await isFull(false);
  assert.equal(await page.locator(".viewer").count(), 1);

  // 在全屏里直接关掉大图，也会退出全屏
  await page.keyboard.press("f");
  await isFull(true);
  await bar.getByRole("button", { name: "返回" }).click();
  await page.locator(".viewer").waitFor({ state: "detached" });
  await isFull(false);

  // 自动播放：按设好的秒数往后翻，放大时先停住，暂停后不再动
  await page.evaluate(() => localStorage.setItem("viewer.seconds", "3"));
  await home();
  await open(1);
  await img.waitFor();
  old = await src();
  await page.keyboard.press(" ");
  await bar.getByRole("button", { name: "暂停自动播放" }).waitFor();
  await moved(old);
  await page.keyboard.press("+");
  old = await src();
  await page.waitForTimeout(3600);
  assert.equal(await src(), old);
  await page.keyboard.press("0");
  await moved(old);
  await bar.getByRole("button", { name: "暂停自动播放" }).click();
  old = await src();
  await page.waitForTimeout(3600);
  assert.equal(await src(), old);

  // 放到最后一张就停下并说一声
  const last = await page.evaluate(async () => (await (await fetch("/api/v1/photos?sort=oldest&limit=1")).json()).photos[0].id);
  await page.goto(`${address.url}/?photo=${last}`);
  await now.waitFor();
  await more("自动播放");
  await page.getByText("已经放到最后一张").waitFor({ timeout: 8000 });
  await bar.getByRole("button", { name: "暂停自动播放" }).waitFor({ state: "detached" });

  // 用键盘按工具条上的按钮，名字变了焦点也还在上面
  const starBtn = bar.locator("button.star");
  await starBtn.focus();
  await page.keyboard.press("Enter");
  await bar.getByRole("button", { name: "取消星标" }).waitFor();
  assert.ok(await starBtn.evaluate(b => b === document.activeElement));
  await page.keyboard.press("Enter");
  await bar.getByRole("button", { name: "加星标" }).waitFor();

  // 归档：直接点工具条上的按钮，接着看下一张；撤销后照片回到照片墙
  await home();
  const total = () => page.locator(".title .num").first().textContent(), before = await total();
  await open(2);
  await img.waitFor();
  old = await src();
  await more("归档");
  await moved(old);
  await now.waitFor();
  await page.getByText("已归档，不再显示在照片墙").waitFor();
  await page.getByRole("button", { name: "撤销" }).click();
  await page.keyboard.press("Escape");
  await page.waitForFunction(b => document.querySelector(".title .num")?.textContent === b, before);

  // 手机宽度：放不下的收进“更多操作”，缩略图列表默认不开，只能放下方
  const phone = await browser.newContext({ viewport: { width: 360, height: 740 }, locale: "zh-CN", hasTouch: true, isMobile: true, storageState: { cookies: await page.context().cookies(), origins: [] } });
  try {
    const m = await phone.newPage();
    await m.goto(address.url);
    await m.locator(".tile .open").first().click();
    await m.locator(".vbar").waitFor();
    assert.equal(await m.locator(".film").count(), 0);
    await m.getByRole("button", { name: "更多操作" }).click();
    await m.getByRole("menuitem", { name: "缩略图列表" }).click();
    await m.locator(".film.bottom").waitFor();
    assert.equal(await m.getByRole("button", { name: "放到左侧" }).count(), 0);
    await m.getByRole("button", { name: "更多操作" }).click();
    await m.getByRole("menuitem", { name: "自动播放" }).click();
    await m.getByRole("button", { name: "暂停自动播放" }).waitFor();
    assert.ok(await m.evaluate(() => { const v = document.querySelector(".vbar"); return v.scrollWidth <= v.clientWidth && document.documentElement.scrollWidth <= innerWidth; }), "手机工具条超出屏幕");
  } finally { await phone.close(); }
  await page.evaluate(() => { for (const k of ["viewer.seconds", "viewer.film", "viewer.film.side", "viewer.bar"]) localStorage.removeItem(k); });
  assert.deepEqual(errors, []);
});

test("信息页写一句话：手写后模型原话可展开且两边都能搜到，清空后恢复", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  await page.locator(".details h2").waitFor();
  const pid = Number(new URL(page.url()).searchParams.get("photo"));
  // 给这张照片补一条模型描述，再重新打开验证真实联动
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from pinejay import config, search, store, vision, vocab
s = store.Store(config.Config(Path(sys.argv[1])))
pid = int(sys.argv[2])
cid = s.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
vision.save(s.conn, cid, vocab.normalize({"description": "窗台上的橘猫打盹", "keywords": "橘猫"}), "{}", "m")
search.refresh_texts(s, pid)
s.close()
`, join(dir, "data"), String(pid)], { cwd: SERVER });

  await page.reload();
  await page.locator(".details", { hasText: "窗台上的橘猫打盹" }).waitFor();
  await page.getByRole("button", { name: "写一句话" }).click();
  await page.getByLabel("写一句话").fill("阳光下的小家伙");
  await page.getByRole("button", { name: "保存" }).click();
  await page.locator(".details", { hasText: "阳光下的小家伙" }).waitFor();
  // 模型原话默认收起，可展开查看
  await page.getByRole("button", { name: "查看模型原来的描述" }).click();
  await page.locator(".details", { hasText: "窗台上的橘猫打盹" }).waitFor();

  // 手写词与模型原话词都能通过搜索找到
  for (const kw of ["小家伙", "橘猫"]) {
    await page.goto(`${address.url}/search?q=${encodeURIComponent(kw)}`);
    await page.locator(".tile img").first().waitFor();
    assert.equal(await page.locator(".tile").count(), 1);
  }

  // 清空恢复后回到模型原话，手写词不再搜到
  await page.locator(".tile .open").first().click();
  await page.getByRole("button", { name: "清空恢复" }).click();
  await page.locator(".details", { hasText: "窗台上的橘猫打盹" }).waitFor();
  await page.goto(`${address.url}/search?q=${encodeURIComponent("小家伙")}`);
  await page.getByRole("heading", { name: "没有找到" }).waitFor();
  assert.deepEqual(errors, []);
});

test("信息页改地点：中英文候选保存、支持自定义城市名和恢复原地点", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  await page.locator(".details", { hasText: "不知道在哪里拍的" }).waitFor();
  await page.getByRole("button", { name: "改地点" }).click();
  await page.getByLabel("改地点").fill("杭州市");
  await page.getByRole("option", { name: "中国 浙江省 杭州" }).click();
  await page.locator(".details", { hasText: "中国 浙江省 杭州" }).waitFor();

  // 按新地名搜得到
  await page.goto(`${address.url}/search?q=${encodeURIComponent("杭州")}`);
  await page.locator(".tile img").first().waitFor();
  assert.ok(await page.locator(".tile").count() >= 1);

  // 自定义输入并恢复原地点
  await page.locator(".tile .open").first().click();
  await page.getByRole("button", { name: "改地点" }).click();
  await page.getByLabel("改地点").fill("外婆家院子");
  await page.getByRole("option", { name: "就用“外婆家院子”" }).click();
  await page.locator(".details", { hasText: "外婆家院子" }).waitFor();
  await page.getByRole("button", { name: "恢复原来的地点" }).click();
  await page.locator(".details", { hasText: "不知道在哪里拍的" }).waitFor();
  await page.keyboard.press("Escape");
  assert.deepEqual(errors, []);
});

test("找相似：未开启不显示，开启后走真服务端且无 date_to 冲突，筛选面板和搜索页都可用", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  await page.locator(".details h2").waitFor();
  const originUrl = page.url();
  const pid = Number(new URL(originUrl).searchParams.get("photo"));
  await page.locator(".vbar").getByRole("button", { name: "归档" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "找相似" }).count(), 0);
  assert.equal(await page.getByRole("button", { name: "更多操作" }).isVisible(), false, "放得下时不收起按钮");
  await page.keyboard.press("Escape");

  const saveSettings = change => page.evaluate(c => fetch("/api/v1/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(c) }).then(r => r.json()), change);
  // 写入合成向量（先不给当前照片写向量，测真实 409；再补上，测真实 200），全程不拦截 /photos
  execFileSync("uv", ["run", "python", "-c", `
import sys, numpy as np
from pathlib import Path
from pinejay import config, embed, store
s = store.Store(config.Config(Path(sys.argv[1])))
pid = int(sys.argv[2])
m = embed.MODELS["standard"]
mdir = s.cfg.data_dir / "models"
mdir.mkdir(parents=True, exist_ok=True)
for name in (embed.VOCAB.name, f"{m.name}.image.onnx", f"{m.name}.text.onnx"):
    (mdir / name).write_bytes(b"x")
others = [r[0] for r in s.conn.execute("SELECT DISTINCT content_id FROM photos WHERE id<>? AND content_id IS NOT NULL ORDER BY taken_at DESC LIMIT 3", (pid,))]
vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32).tobytes()
with s.tx() as c:
    c.execute("INSERT OR REPLACE INTO state(key, value) VALUES('embed_model', ?)", (m.name,))
    c.executemany("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?,?,?)", [(cid, m.name, vec) for cid in others])
s.close()
`, join(dir, "data"), String(pid)], { cwd: SERVER });

  const similarRequests = [];
  const onReq = req => {
    const u = new URL(req.url());
    if (u.pathname === "/api/v1/photos" && u.searchParams.has("similar_to")) similarRequests.push(u);
  };
  page.on("request", onReq);
  try {
    await saveSettings({ analysis_paused: true, semantic_enabled: true });
    await page.goto(originUrl);
    await page.locator(".details h2").waitFor();

    const notReadyResp = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/photos" && new URL(r.url()).searchParams.has("similar_to"));
    await viewerMenu(page, "找相似");
    const r409 = await notReadyResp;
    assert.equal(new URL(page.url()).pathname, `/similar/${pid}`);
    assert.equal(r409.status(), 409);
    // 发给真服务端的参数里不能混入 date_to，筛选按钮也不应多出计数角标
    const firstUrl = new URL(r409.url());
    assert.equal(firstUrl.searchParams.get("similar_to"), String(pid));
    assert.equal(firstUrl.searchParams.has("date_to"), false);
    assert.equal(await page.getByRole("button", { name: "筛选", exact: true }).count(), 1);
    await page.locator(".title h1", { hasText: "和这张相似的" }).waitFor();
    await page.locator(".similar-ref img").waitFor();
    await page.getByRole("heading", { name: "这张照片还没看完画面，过一会儿再来找相似的。" }).waitFor();

    // 补上目标照片的向量，点重试直接从真服务端拿到 200 和 3 张相似照片
    execFileSync("uv", ["run", "python", "-c", `
import sys, numpy as np
from pathlib import Path
from pinejay import config, embed, store
s = store.Store(config.Config(Path(sys.argv[1])))
pid = int(sys.argv[2])
m = embed.MODELS["standard"]
cid = s.conn.execute("SELECT content_id FROM photos WHERE id=?", (pid,)).fetchone()[0]
vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32).tobytes()
with s.tx() as c:
    c.execute("INSERT OR REPLACE INTO embeddings(content_id, model, vec) VALUES(?,?,?)", (cid, m.name, vec))
s.close()
`, join(dir, "data"), String(pid)], { cwd: SERVER });

    const okResp = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/photos" && new URL(r.url()).searchParams.get("similar_to") === String(pid));
    await page.getByRole("button", { name: "重试" }).click();
    assert.equal((await okResp).status(), 200);
    await page.locator(".tile img").first().waitFor();
    assert.equal(await page.locator(".tile").count(), 3);

    // 筛选面板在 /similar/{id} 上能正常按截止日期筛选，不会和路径参数打架
    await page.getByRole("button", { name: "筛选", exact: true }).click();
    const filteredResp = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/photos" && new URL(r.url()).searchParams.get("date_to") === "2020-01-01");
    await page.getByLabel("到", { exact: true }).fill("2020-01-01");
    assert.equal((await filteredResp).status(), 200);
    assert.equal(await page.getByRole("button", { name: "筛选 1" }).count(), 1);
    await page.getByRole("button", { name: "全部清除" }).click();
    await page.locator(".tile").nth(2).waitFor();
    await page.keyboard.press("Escape");

    // 点标题旁小图回到原来那张
    await page.getByRole("button", { name: "回到原来那张" }).click();
    await page.waitForURL(originUrl);
    await page.locator(".viewer").waitFor();
    await page.keyboard.press("Escape");

    // 从搜索结果页点开的大图同样有“找相似”按钮且发出的请求不含 date_to
    await page.goto(`${address.url}/search?q=${encodeURIComponent("京都")}`);
    await page.locator(".tile .open").first().click();
    const fromSearchResp = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/photos" && new URL(r.url()).searchParams.has("similar_to"));
    await viewerMenu(page, "找相似");
    const rSearch = await fromSearchResp;
    assert.notEqual(rSearch.status(), 400);
    assert.equal(new URL(rSearch.url()).searchParams.has("date_to"), false);
    assert.match(new URL(page.url()).pathname, /^\/similar\/\d+$/);
    assert.ok(similarRequests.every(u => !u.searchParams.has("date_to") || u.searchParams.get("date_to") === "2020-01-01"));
  } finally {
    page.off("request", onReq);
    await saveSettings({ semantic_enabled: false, analysis_paused: false });
    execFileSync("uv", ["run", "python", "-c", `
import sys, shutil
from pathlib import Path
from pinejay import config, store
s = store.Store(config.Config(Path(sys.argv[1])))
with s.tx() as c:
    c.execute("DELETE FROM embeddings")
    c.execute("DELETE FROM state WHERE key='embed_model'")
s.close()
shutil.rmtree(Path(sys.argv[1]) / "models", ignore_errors=True)
`, join(dir, "data")], { cwd: SERVER });
  }
  assert.deepEqual(errors, []);
});

test("手机宽度下信息页的写一句话和改地点输入框不被遮挡，Esc 不误关大图", async () => {
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  try {
    await mp.goto(address.url);
    await mp.locator(".tile .open").first().click();
    await mp.getByRole("button", { name: "照片信息" }).click();
    await mp.getByRole("button", { name: "写一句话" }).click();
    const box = await mp.getByLabel("写一句话").boundingBox();
    assert.ok(box && box.y >= 0 && box.y + box.height <= 844, `写一句话输入框超出视口：${JSON.stringify(box)}`);
    await mp.keyboard.press("Escape");
    assert.equal(await mp.locator(".viewer").count(), 1);

    await mp.getByRole("button", { name: "改地点" }).click();
    await mp.getByLabel("改地点").fill("京都");
    const opt = mp.getByRole("option", { name: "日本 京都府 京都" });
    await opt.waitFor();
    const inputBox = await mp.getByLabel("改地点").boundingBox();
    const optBox = await opt.boundingBox();
    assert.ok(inputBox && inputBox.y >= 0 && inputBox.y + inputBox.height <= 844);
    assert.ok(optBox && optBox.y >= inputBox.y + inputBox.height - 2 && optBox.y + optBox.height <= 844);
  } finally {
    await mobile.close();
  }
  assert.deepEqual(errors, []);
});

test("输入法组合态下 Esc、上下方向键、回车不关闭编辑框或误选候选", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  await page.locator(".details h2").waitFor();

  const composingKey = (selector, key, extra = {}) => page.evaluate(([sel, k, ex]) => {
    const el = document.querySelector(sel);
    el.dispatchEvent(new KeyboardEvent("keydown", { key: k, isComposing: true, bubbles: true, cancelable: true, ...ex }));
  }, [selector, key, extra]);

  // 写一句话：组合态 Esc 和 Ctrl+Enter 不退出也不提交
  await page.getByRole("button", { name: "写一句话" }).click();
  await page.getByLabel("写一句话").fill("ni");
  await composingKey('.details textarea[aria-label="写一句话"]', "Escape");
  await composingKey('.details textarea[aria-label="写一句话"]', "Enter", { ctrlKey: true });
  assert.equal(await page.getByLabel("写一句话").count(), 1);
  await page.keyboard.press("Escape");
  assert.equal(await page.getByLabel("写一句话").count(), 0);

  // 改地点：组合态上下方向键、Esc、Enter 不移动候选也不关闭或提交
  await page.getByRole("button", { name: "改地点" }).click();
  await page.getByLabel("改地点").fill("京都");
  const firstOpt = page.getByRole("option", { name: "日本 京都府 京都" });
  await firstOpt.waitFor();
  assert.equal(await firstOpt.getAttribute("aria-selected"), "true");
  await composingKey('.details input[aria-label="改地点"]', "ArrowDown");
  assert.equal(await firstOpt.getAttribute("aria-selected"), "true");
  await composingKey('.details input[aria-label="改地点"]', "Escape");
  await composingKey('.details input[aria-label="改地点"]', "Enter");
  assert.equal(await page.getByLabel("改地点").count(), 1);
  await page.keyboard.press("Escape");
  assert.equal(await page.getByLabel("改地点").count(), 0);
  await page.keyboard.press("Escape");
  assert.deepEqual(errors, []);
});

test("改地点输入后立刻回车会等新候选回来再保存，不误存旧候选或无省市自定义名", async () => {
  await home();
  await page.locator(".tile .open").first().click();
  await page.locator(".details", { hasText: "不知道在哪里拍的" }).waitFor();

  await page.route("**/api/v1/places*", async route => {
    const q = new URL(route.request().url()).searchParams.get("q") ?? "";
    if (q === "杭州") await new Promise(r => setTimeout(r, 350));
    await route.continue();
  });
  try {
    await page.getByRole("button", { name: "改地点" }).click();
    // 先把旧词“北京”的候选加载出来
    await page.getByLabel("改地点").fill("北京");
    await page.getByRole("option", { name: "中国 北京市", exact: true }).waitFor();
    // 立刻改成“杭州”并马上按回车（落在 120ms 防抖和 350ms 慢响应之前）
    const saved = page.waitForResponse(r => /\/api\/v1\/photos\/\d+$/.test(r.url()) && r.request().method() === "PATCH");
    await page.getByLabel("改地点").fill("杭州");
    await page.keyboard.press("Enter");
    const detail = await (await saved).json();
    assert.deepEqual([detail.place.country, detail.place.province, detail.place.city], ["中国", "浙江省", "杭州"]);
    assert.ok(detail.place.lat !== null && detail.place.lon !== null);
    await page.locator(".details", { hasText: "中国 浙江省 杭州" }).waitFor();
    // 恢复原地点，不影响后续状态
    await page.getByRole("button", { name: "恢复原来的地点" }).click();
    await page.locator(".details", { hasText: "不知道在哪里拍的" }).waitFor();
  } finally {
    await page.unroute("**/api/v1/places*");
  }
  await page.keyboard.press("Escape");
  assert.deepEqual(errors, []);
});

test("设置里切换主题立即生效且刷新后保留，挂历下点年份跳到正确日期", async () => {
  await home();
  assert.equal(await page.evaluate(() => document.documentElement.dataset.look), "wing");
  try {
    await page.goto(`${address.url}/settings`);
    const calBtn = page.getByRole("button", { name: "挂历" });
    const wingBtn = page.getByRole("button", { name: "默认主题" });
    await calBtn.waitFor();
    assert.equal(await wingBtn.getAttribute("aria-pressed"), "true");
    await calBtn.click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.look), "calendar");
    assert.equal(await calBtn.getAttribute("aria-pressed"), "true");

    await page.reload();
    await calBtn.waitFor();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.look), "calendar");
    assert.equal(await calBtn.getAttribute("aria-pressed"), "true");

    await page.getByRole("link", { name: "照片" }).click();
    await page.locator(".day-side").first().waitFor();
    await page.locator(".years button").last().click();
    await page.waitForFunction(() => document.querySelector(".years [aria-current]")?.textContent === "2008");
    const day2008 = page.locator(".day-side", { hasText: "2008年" }).first();
    await day2008.waitFor();
    const box = await day2008.boundingBox();
    assert.ok(box && box.y >= 0 && box.y < 800, `2008年日期不在视口内：${JSON.stringify(box)}`);
  } finally {
    await page.goto(`${address.url}/settings`);
    await page.getByRole("button", { name: "默认主题" }).click();
    assert.equal(await page.evaluate(() => document.documentElement.dataset.look), "wing");
  }
  assert.deepEqual(errors, []);
});

test("点年份后那一年的开头离顶栏留白合适，不露前一天照片且改宽仍准", async () => {
  try {
    for (const look of LOOKS) {
      await useLook(look);
      await home();
      await page.locator('.years button[data-year="2016"]').click();
      await page.locator(".day", { hasText: "2016年" }).first().waitFor();
      await page.waitForTimeout(250);

      const [low, high] = { wing: [11.5, 16.5], tabs: [15.5, 20.5], calendar: [9.5, 14.5] }[look];
      const checkLanding = () => page.evaluate(sel => {
        const topBottom = document.querySelector(".top").getBoundingClientRect().bottom;
        const first2016 = [...document.querySelectorAll(sel)].find(d => d.textContent?.includes("2016"));
        if (!first2016) return null;
        const head = first2016.getBoundingClientRect();
        const tiles = [...document.querySelectorAll(".tile")].map(t => t.getBoundingClientRect());
        const peeking = tiles.filter(r => r.top < head.top && r.bottom > topBottom + 0.5);
        return { gap: head.top - topBottom, peeking: peeking.length };
      }, ".year-sep");

      const beforeResize = await checkLanding();
      assert.ok(beforeResize, `${look} 未找到 2016 年开头`);
      assert.ok(beforeResize.gap >= low && beforeResize.gap <= high, `${look} 跳转留白不在 ${low}~${high}px：${beforeResize.gap}`);
      assert.equal(beforeResize.peeking, 0, `${look} 上方露出了前一天照片的边`);

      await page.setViewportSize({ width: 1040, height: 800 });
      await page.waitForTimeout(200);
      const afterResize = await checkLanding();
      assert.ok(afterResize && afterResize.gap >= low && afterResize.gap <= high, `${look} 改宽后跳转留白偏移：${JSON.stringify(afterResize)}`);
      assert.equal(afterResize.peeking, 0, `${look} 改宽后上方露出了前一天照片的边`);
      await page.setViewportSize({ width: 1280, height: 800 });
    }
  } finally {
    await page.setViewportSize({ width: 1280, height: 800 });
    await useLook("wing");
  }
  assert.deepEqual(errors, []);
});

test("三套主题下手机宽度都没有横向滚动条，主题示意图并排放得下", async () => {
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  const mobileErrors = [];
  mp.on("pageerror", e => mobileErrors.push(e.message));
  try {
    for (const look of LOOKS) {
      await mp.goto(`${address.url}/settings`);
      await mp.getByRole("button", { name: LOOK_NAMES[look] }).click();
      await mp.waitForFunction(v => document.documentElement.dataset.look === v, look);
      const cards = await mp.locator(".look-card").evaluateAll(els => els.map(e => e.getBoundingClientRect()));
      assert.equal(cards.length, LOOKS.length);
      assert.ok(cards.every(c => Math.abs(cards[0].y - c.y) < 4), `${look} 手机上主题卡片未并排`);
      assert.ok(cards.at(-1).right <= 390.5, `${look} 主题卡片超出手机右缘`);

      for (const route of ["/", "/albums", "/archive", "/people", "/starred", "/settings", "/map"]) {
        await mp.goto(`${address.url}${route}`);
        await mp.waitForTimeout(150);
        const overflow = await mp.evaluate(() => {
          const doc = document.documentElement.scrollWidth - document.documentElement.clientWidth;
          const sc = document.querySelector(".scroll");
          const inner = sc ? sc.scrollWidth - sc.clientWidth : 0;
          const cur = document.querySelector('.side > a[aria-current]');
          const curBg = cur ? getComputedStyle(cur).backgroundColor : null;
          const firstSet = document.querySelector('.set:first-of-type');
          const firstSetPadTop = firstSet ? parseFloat(getComputedStyle(firstSet).paddingTop) : null;
          return { doc, inner, curBg, firstSetPadTop };
        });
        assert.ok(overflow.doc <= 0 && overflow.inner <= 0, `${look} ${route} 出现横向滚动条：${JSON.stringify(overflow)}`);
        assert.equal(overflow.curBg, "rgba(0, 0, 0, 0)", `${look} ${route} 手机底栏选中项背景应透明：${overflow.curBg}`);
        if (route === "/settings") {
          assert.equal(overflow.firstSetPadTop, look === "calendar" ? 8 : 2, `${look} 手机设置页首节 padding-top 异常：${overflow.firstSetPadTop}`);
        }
      }
    }
  } finally {
    await mobile.close();
  }
  assert.deepEqual(mobileErrors, []);
  assert.deepEqual(errors, []);
});

test("年份标签点当前年份回到年初，拖动同一年不反复跳，月份框 Esc 不清空已选且还焦点", async () => {
  await home();
  // 滚到 2023 年中段后点当前年份 2023（鼠标和键盘），应回到年初
  await page.evaluate(() => { document.querySelector(".scroll").scrollTop = 480; });
  await page.waitForTimeout(120);
  const tab2023 = page.locator('.years button[data-year="2023"]');
  assert.equal(await tab2023.getAttribute("aria-current"), "true");
  await tab2023.click();
  await page.waitForFunction(() => document.querySelector(".scroll").scrollTop < 30);

  await page.evaluate(() => { document.querySelector(".scroll").scrollTop = 480; });
  await page.waitForTimeout(120);
  await tab2023.focus();
  await page.keyboard.press("Enter");
  await page.waitForFunction(() => document.querySelector(".scroll").scrollTop < 30);

  // 拖动跨越年份时只切到目标年，在同一年内小幅移动不会反复跳动
  const b23 = await tab2023.boundingBox();
  const b22 = await page.locator('.years button[data-year="2022"]').boundingBox();
  await page.mouse.move(b23.x + b23.width / 2, b23.y + b23.height / 2);
  await page.mouse.down();
  await page.mouse.move(b22.x + b22.width / 2, b22.y + b22.height / 2, { steps: 6 });
  await page.waitForTimeout(80);
  const yAfterEnter22 = await page.evaluate(() => document.querySelector(".scroll").scrollTop);
  await page.mouse.move(b22.x + b22.width / 2, b22.y + b22.height / 2 + 6, { steps: 3 });
  await page.mouse.up();
  const yAfterStay22 = await page.evaluate(() => document.querySelector(".scroll").scrollTop);
  assert.equal(await page.locator(".years [aria-current]").textContent(), "2022", "拖到哪一年就该停在哪一年");
  assert.ok(Math.abs(yAfterStay22 - yAfterEnter22) <= 2, `同一年内拖动导致位置跳动：${yAfterEnter22} -> ${yAfterStay22}`);

  // 换年份时黄色滑块一年一年经过中间的年份；系统要求减少动效时直接到位
  const setTop = y => page.evaluate(y => { document.querySelector(".scroll").scrollTop = y; }, y);
  const settled = y => page.waitForFunction(y => document.querySelector(".years [data-lit]")?.dataset.year === y, y);
  await page.evaluate(() => {
    window.__lit = [];
    new MutationObserver(list => { for (const m of list) if (m.target.dataset?.lit) window.__lit.push(m.target.dataset.year); }).observe(document.querySelector(".years"), { subtree: true, attributes: true, attributeFilter: ["data-lit"] });
  });
  await settled("2022");
  const trail = () => page.evaluate(() => window.__lit.splice(0));
  await trail();
  await page.locator('.years button[data-year="2016"]').click();
  await settled("2016");
  const order = await page.locator(".years button").evaluateAll(els => els.map(e => e.dataset.year));
  assert.deepEqual(await trail(), order.slice(order.indexOf("2022") + 1, order.indexOf("2016") + 1), "滑块应依次经过中间每一年");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.locator('.years button[data-year="2022"]').click();
  await settled("2022");
  assert.deepEqual(await trail(), ["2022"], "减少动效时应直接到位");
  await page.emulateMedia({ reducedMotion: null });
  await setTop(yAfterStay22);
  await page.waitForTimeout(120);

  // 年份排不满整列时，点下面的空白不跳
  const strip = await page.locator(".years").boundingBox(), lastTab = await page.locator(".years button").last().boundingBox();
  assert.ok(strip.y + strip.height > lastTab.y + lastTab.height + 40, "默认主题的年份应排不满整列");
  await page.mouse.click(strip.x + 20, strip.y + strip.height - 10);
  await page.waitForTimeout(120);
  assert.equal(await page.evaluate(() => document.querySelector(".scroll").scrollTop), yAfterStay22, "点年份下面的空白不应跳转");

  // 选两张照片后打开月份框，按 Esc 只关月份框、不清空选择且焦点回对应年份标签
  await home();
  for (const i of [0, 1]) {
    await page.locator(".tile").nth(i).hover();
    await page.locator(".tile .pick").nth(i).click();
  }
  await page.locator(".bar", { hasText: "已选 2 张" }).waitFor();
  const tab2022 = page.locator('.years button[data-year="2022"]');
  await tab2022.focus();
  await page.locator(".year-pop .year-pop-m").first().waitFor();
  await page.locator(".year-pop .year-pop-m").first().focus();
  await page.keyboard.press("Escape");
  await page.locator(".year-pop").waitFor({ state: "detached" });
  assert.equal(await page.locator(".bar", { hasText: "已选 2 张" }).count(), 1, "月份框按 Esc 清空了已选照片");
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("data-year")), "2022");

  // 选月份后焦点也回到对应年份标签
  const tab2020 = page.locator('.years button[data-year="2020"]');
  await tab2020.hover();
  await page.locator(".year-pop .year-pop-m").first().waitFor();
  await page.locator(".year-pop .year-pop-m").first().click();
  await page.locator(".year-pop").waitFor({ state: "detached" });
  assert.equal(await page.evaluate(() => document.activeElement?.getAttribute("data-year")), "2020");
  await page.keyboard.press("Escape"); // 清空测试选择的 2 张
  assert.deepEqual(errors, []);
});

test("某个人页面标题头像是 52 像素，设置页切换主题外观一节留在原位，搜索标签间距合适", async () => {
  await page.route("**/api/v1/people/999", route => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ id: 999, name: "测试人物", photos: 0, face_url: null, hidden: false }),
  }));
  try {
    for (const look of LOOKS) {
      await page.goto(`${address.url}/settings`);
      await page.getByRole("button", { name: LOOK_NAMES[look] }).click();
      await page.waitForFunction(v => document.documentElement.dataset.look === v, look);

      await page.goto(`${address.url}/people/999`);
      const face = page.locator(".title .face");
      await face.waitFor();
      const fb = await face.boundingBox();
      assert.ok(fb && Math.abs(fb.width - 52) <= 1 && Math.abs(fb.height - 52) <= 1, `${look} 人物标题头像尺寸不对：${JSON.stringify(fb)}`);

      await page.goto(`${address.url}/search?q=2022`);
      await page.locator(".search-chips").waitFor();
      await page.locator(".day").first().waitFor();
      const gap = await page.evaluate(() => {
        const chips = document.querySelector(".search-chips").getBoundingClientRect();
        const firstDay = document.querySelector(".year-sep").getBoundingClientRect();
        return firstDay.top - chips.bottom;
      });
      assert.ok(gap >= 12 && gap <= 20, `${look} 搜索条件标签与首日间距异常：${gap}`);
    }

    // 设置页滚动到“外观”一节后切换主题，“外观”一节留在屏幕原位
    await page.goto(`${address.url}/settings`);
    const sec = page.locator("#set-look");
    await sec.waitFor();
    await sec.scrollIntoViewIfNeeded();
    await page.waitForTimeout(120);
    const yBefore = (await sec.boundingBox()).y;
    await page.getByRole("button", { name: "默认主题" }).click();
    await page.waitForFunction(() => document.documentElement.dataset.look === "wing");
    const yAfter = (await sec.boundingBox()).y;
    assert.ok(Math.abs(yAfter - yBefore) <= 2, `切回默认主题后外观节跳动：${yBefore} -> ${yAfter}`);
  } finally {
    await page.unroute("**/api/v1/people/999");
  }
  assert.deepEqual(errors, []);
});

test("localStorage 抛错时首屏仍有默认主题和系统深浅，手机地图抽屉照片贴边且标题对齐", async () => {
  // 1. localStorage 抛错时 theme-init.js 仍设好默认的 data-look 与系统深色
  const restricted = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN", colorScheme: "dark" });
  await restricted.addInitScript(() => {
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      get() { throw new DOMException("blocked", "SecurityError"); },
    });
  });
  const rp = await restricted.newPage();
  const rpErrors = [];
  rp.on("pageerror", e => rpErrors.push(e.message));
  try {
    // 拦住主脚本验证纯首帧（theme-init.js + CSS）状态
    await rp.route("**/assets/index-*.js", route => route.abort());
    await rp.goto(address.url, { waitUntil: "domcontentloaded" });
    const firstPaint = await rp.evaluate(() => ({
      look: document.documentElement.dataset.look,
      theme: document.documentElement.dataset.theme,
      bg: getComputedStyle(document.body).backgroundColor,
    }));
    assert.equal(firstPaint.look, "wing");
    assert.equal(firstPaint.theme, "dark");
    assert.equal(firstPaint.bg, "rgb(22, 22, 22)");
  } finally {
    await restricted.close();
  }
  assert.deepEqual(rpErrors, []);

  // 2. 手机地图抽屉：三套主题下照片贴边、标题左缘与日期对齐且不压关闭按钮
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  try {
    for (const look of LOOKS) {
      await mp.goto(`${address.url}/settings`);
      await mp.getByRole("button", { name: LOOK_NAMES[look] }).click();
      await mp.waitForFunction(v => document.documentElement.dataset.look === v, look);

      await mp.goto(`${address.url}/map`);
      await mp.locator(".pin").first().waitFor();
      await mp.locator(".pin").first().click();
      await mp.locator(".here .tile").first().waitFor();
      const layout = await mp.evaluate(() => {
        const wall = document.querySelector(".here .wall").getBoundingClientRect();
        const tiles = [...document.querySelectorAll(".here .tile")].map(el => el.getBoundingClientRect());
        const minLeft = Math.min(...tiles.map(r => r.left));
        const title = document.querySelector(".here .title").getBoundingClientRect();
        const h1 = document.querySelector(".here .title h1").getBoundingClientRect();
        const shut = document.querySelector(".here .shut").getBoundingClientRect();
        const day = document.querySelector(".here .day-main, .here .day-bar .day-num")?.getBoundingClientRect();
        return { wallLeft: wall.left, wallRight: wall.right, minLeft, titleLeft: title.left, h1Left: h1.left, h1Right: h1.right, shutLeft: shut.left, dayLeft: day?.left ?? null };
      });
      assert.ok(layout.wallLeft <= 1 && layout.wallRight >= 388, `${look} 手机地图抽屉照片墙未贴边：${JSON.stringify(layout)}`);
      assert.ok(layout.minLeft <= 1, `${look} 手机地图抽屉照片未贴左边：${JSON.stringify(layout)}`);
      assert.ok(layout.titleLeft <= 1, `${look} 手机地图抽屉标题容器未与照片左缘对齐：${JSON.stringify(layout)}`);
      assert.ok(layout.dayLeft !== null && Math.abs(layout.h1Left - layout.dayLeft) <= 2, `${look} 标题与日期未左对齐：${JSON.stringify(layout)}`);
      assert.ok(layout.h1Right <= layout.shutLeft + 1, `${look} 标题与关闭按钮重叠：${JSON.stringify(layout)}`);
    }
  } finally {
    await mobile.close();
  }
  assert.deepEqual(errors, []);
});

test("文件夹改名、不收录子文件夹、换位置核对与目录展开高级（真服务端）", async () => {
  const extra = join(dir, "extra"), moved = join(dir, "extra-moved"), partial = join(dir, "extra-partial"), wrong = join(dir, "extra-wrong");
  mkdirSync(wrong, { recursive: true });
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "keep/a.jpg", seed=501, taken="2024-06-01T10:00:00", size=(120, 90))
make_photo(root / "keep/b.jpg", seed=502, taken="2024-06-02T10:00:00", size=(120, 90))
make_photo(root / "skip/c.jpg", seed=503, taken="2024-06-03T10:00:00", size=(120, 90))
`, extra], { cwd: SERVER });
  cpSync(extra, moved, { recursive: true });
  cpSync(extra, partial, { recursive: true });
  rmSync(join(partial, "skip/c.jpg"));

  const added = await page.evaluate(p => fetch("/api/v1/folders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: p, name: "临时硬盘" }) }).then(r => r.json()), extra);
  for (let i = 0; i < 60; i++) {
    const list = await page.evaluate(() => fetch("/api/v1/folders").then(r => r.json()).then(d => d.folders));
    if (list.find(f => f.id === added.id)?.photos === 3) break;
    await page.waitForTimeout(100);
  }

  try {
    await page.goto(`${address.url}/settings`);
    // 和模型有关的都在“AI 功能”一节，更多选项默认收着；没有“地图”“人物”“高级”这些单独的节
    assert.equal(await page.locator("#set-map").count(), 0);
    assert.equal(await page.locator("details#set-advanced").evaluate(el => el.open), false);
    await page.locator("#set-advanced summary").click();
    assert.equal(await page.locator("details#set-advanced").evaluate(el => el.open), true);
    const toc = await page.locator(".settings-toc button").allTextContents();
    assert.ok(toc.includes("AI 功能") && !toc.some(x => ["人物", "自动修图", "高级"].includes(x)), toc.join());
    for (const name of [/用一句话找图/, /找出照片里的人/, /把照片自动调到/, /暂停后台任务/]) assert.equal(await page.locator("#set-smart").getByRole("switch", { name }).count(), 1);
    await page.locator("#set-smart").getByRole("button", { name: "发一个令牌" }).waitFor();

    // 1. 文件夹改名，以及弹窗关闭后焦点回到该文件夹的“更多操作”按钮
    const row = () => page.locator(".folders li", { hasText: /临时硬盘|旅游硬盘/ });
    const menuBtn = () => row().getByRole("button", { name: /更多操作/ });
    for (const item of ["改名", "不收录的子文件夹", "换了位置", "移除"]) {
      await menuBtn().click();
      await page.getByRole("menuitem", { name: item }).click();
      await page.locator('[role="dialog"], [role="alertdialog"]').waitFor();
      await page.keyboard.press("Escape");
      await page.locator('[role="dialog"], [role="alertdialog"]').waitFor({ state: "detached" });
      await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label")?.includes("临时硬盘 的更多操作"));
    }
    await menuBtn().click();
    await page.getByRole("menuitem", { name: "改名" }).click();
    const dlg = page.getByRole("dialog");
    await dlg.getByLabel("文件夹名称").fill("旅游硬盘");
    await dlg.getByRole("button", { name: "保存" }).click();
    await page.locator(".folders li b", { hasText: "旅游硬盘" }).waitFor();

    // 2. 不收录子文件夹：只能选里面的子目录，排除后标签删除按钮热区 >= 28px 且可直接恢复
    await menuBtn().click();
    await page.getByRole("menuitem", { name: "不收录的子文件夹" }).click();
    await page.getByRole("dialog").getByText(/原文件不动/).waitFor();
    await page.getByRole("dialog").getByRole("button", { name: "添加子文件夹" }).click();
    assert.equal(await page.getByRole("dialog").getByRole("button", { name: "上一级" }).count(), 0);
    assert.equal(await page.getByRole("dialog").getByRole("button", { name: "不收录这个子文件夹" }).isDisabled(), true);
    await page.getByRole("dialog").getByRole("button", { name: "skip", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "不收录这个子文件夹" }).click();
    await page.getByRole("dialog").getByText("skip", { exact: true }).waitFor();
    await page.getByRole("dialog").getByRole("button", { name: "完成" }).click();
    const chipBtn = row().getByRole("button", { name: "恢复收录 skip" });
    await chipBtn.waitFor();
    const chipBox = await chipBtn.boundingBox();
    assert.ok(chipBox && chipBox.width >= 28 && chipBox.height >= 28, `排除标签删除热区偏小：${JSON.stringify(chipBox)}`);
    await chipBtn.click();
    await row().locator(".excluded-chip", { hasText: "skip" }).waitFor({ state: "detached" });

    // 3. 桌面版（window.pinejayDesktop）：软链接路径也能排除；换位置“重新选择”后取消选框不会卡死
    const extraLink = join(dir, "extra-link");
    symlinkSync(extra, extraLink);
    try {
      await page.evaluate(queue => {
        window.__picks = queue;
        window.pinejayDesktop = { chooseFolder: async () => window.__picks.shift() ?? null };
      }, [join(extraLink, "skip")]);
      await menuBtn().click();
      await page.getByRole("menuitem", { name: "不收录的子文件夹" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "添加子文件夹" }).click();
      await page.getByRole("dialog").getByText("skip", { exact: true }).waitFor();
      await page.getByRole("dialog").getByRole("button", { name: "恢复收录" }).click();
      await page.getByRole("dialog").getByRole("button", { name: "完成" }).click();

      // 3a. 核对结果窗点“重新选择”后取消系统选框，再点“换了位置”仍能正常打开
      await page.evaluate(queue => { window.__picks = queue; }, [wrong, null, moved]);
      await menuBtn().click();
      await page.getByRole("menuitem", { name: "换了位置" }).click();
      await page.getByRole("dialog").getByText(/看起来不是同一个文件夹/).waitFor();
      await page.getByRole("dialog").getByRole("button", { name: "重新选择" }).click();
      await page.getByRole("dialog").waitFor({ state: "detached" });
      await menuBtn().click();
      await page.getByRole("menuitem", { name: "换了位置" }).click();
      await page.getByRole("dialog").getByText(/全部对得上/).waitFor();
      await page.keyboard.press("Escape");
      await page.getByRole("dialog").waitFor({ state: "detached" });

      // 3b. 报错窗（重叠目录）点“重新选择”后取消系统选框，再点“换了位置”仍能正常打开
      await page.evaluate(queue => { window.__picks = queue; }, [join(dir, "photos"), null, moved]);
      await menuBtn().click();
      await page.getByRole("menuitem", { name: "换了位置" }).click();
      await page.getByRole("dialog").getByText(/重叠/).waitFor();
      await page.getByRole("dialog").getByRole("button", { name: "重新选择" }).click();
      await page.getByRole("dialog").waitFor({ state: "detached" });
      await menuBtn().click();
      await page.getByRole("menuitem", { name: "换了位置" }).click();
      await page.getByRole("dialog").getByText(/全部对得上/).waitFor();
      await page.keyboard.press("Escape");
      await page.getByRole("dialog").waitFor({ state: "detached" });
    } finally {
      await page.evaluate(() => { delete window.pinejayDesktop; delete window.__picks; });
      rmSync(extraLink, { force: true });
    }

    // 4. 文件夹离线时直接显示“换了位置”按钮，且浏览默认从最近一个还存在的上级目录开始
    rmSync(extra, { recursive: true, force: true });
    await page.evaluate(() => fetch("/api/v1/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }));
    for (let i = 0; i < 60; i++) {
      const list = await page.evaluate(() => fetch("/api/v1/folders").then(r => r.json()).then(d => d.folders));
      if (list.find(f => f.id === added.id)?.status === "offline") break;
      await page.waitForTimeout(100);
    }
    await page.reload();
    await row().getByText(/没有连上/).waitFor();
    await row().getByRole("button", { name: "换了位置" }).click();
    const pick = async name => {
      // 直接从最近存在的上级目录（dir）开始，无需先点“上一级”
      await page.getByRole("dialog").getByRole("button", { name, exact: true }).click();
      await page.getByRole("dialog").getByRole("button", { name: "就用这个文件夹" }).click();
    };
    await pick("extra-wrong");
    await page.getByRole("dialog").getByText(/看起来不是同一个文件夹/).waitFor();
    assert.equal(await page.getByRole("dialog").getByRole("button", { name: "仍然换到这里" }).count(), 0);
    await page.getByRole("dialog").getByRole("button", { name: "重新选择" }).click();

    await pick("extra-partial");
    await page.getByRole("dialog").getByText(/对上了 2 个/).waitFor();
    await page.getByRole("dialog").getByText("skip/c.jpg").waitFor();
    await page.getByRole("dialog").getByRole("button", { name: "重新选择" }).click();

    await pick("extra-moved");
    await page.getByRole("dialog").getByText(/全部对得上/).waitFor();
    await page.getByRole("dialog").getByRole("button", { name: "确认换到这里" }).click();
    await page.locator(".folders li", { hasText: "extra-moved" }).waitFor();
  } finally {
    await page.evaluate(id => fetch(`/api/v1/folders/${id}`, { method: "DELETE" }), added.id);
    rmSync(extra, { recursive: true, force: true });
    rmSync(moved, { recursive: true, force: true });
    rmSync(partial, { recursive: true, force: true });
    rmSync(wrong, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("三套主题下地图地形按钮与放大缩小对齐，手机抽屉打开时不被挡住", async () => {
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  try {
    for (const look of LOOKS) {
      await page.goto(`${address.url}/settings`);
      await page.getByRole("button", { name: LOOK_NAMES[look] }).click();
      await page.waitForFunction(v => document.documentElement.dataset.look === v, look);
      await page.goto(`${address.url}/map`);
      await page.locator(".map-btn").waitFor();
      const desk = await page.evaluate(() => {
        const bEl = document.querySelector(".map-btn"), zEl = document.querySelector(".zoom");
        const b = bEl.getBoundingClientRect(), z = zEl.getBoundingClientRect();
        return { dx: Math.abs(b.right - z.right), dw: Math.abs(b.width - z.width), gap: z.top - b.bottom, br: getComputedStyle(bEl).borderRadius, zr: getComputedStyle(zEl).borderRadius };
      });
      assert.ok(desk.dx <= 1 && desk.dw <= 1 && desk.gap >= 6 && desk.br === desk.zr, `${look} 桌面地形按钮未对齐或圆角不一致：${JSON.stringify(desk)}`);

      await mp.goto(`${address.url}/settings`);
      await mp.getByRole("button", { name: LOOK_NAMES[look] }).click();
      await mp.waitForFunction(v => document.documentElement.dataset.look === v, look);
      await mp.goto(`${address.url}/map`);
      await mp.locator(".pin").first().waitFor();
      await mp.locator(".pin").first().click();
      await mp.locator(".here .tile").first().waitFor();
      const mob = await mp.evaluate(() => {
        const b = document.querySelector(".map-btn").getBoundingClientRect();
        const z = document.querySelector(".zoom").getBoundingClientRect();
        const h = document.querySelector(".here").getBoundingClientRect();
        const box = document.querySelector(".mapbox").getBoundingClientRect();
        return { dx: Math.abs(b.right - z.right), bTop: b.top, boxTop: box.top, zBottom: z.bottom, hTop: h.top };
      });
      assert.ok(mob.dx <= 1 && mob.bTop >= mob.boxTop && mob.zBottom <= mob.hTop + 1, `${look} 手机抽屉遮挡了地图按钮：${JSON.stringify(mob)}`);
    }
  } finally {
    await mobile.close();
    await page.goto(`${address.url}/settings`);
    await page.getByRole("button", { name: "默认主题" }).click();
    await page.waitForFunction(() => document.documentElement.dataset.look === "wing");
  }
  assert.deepEqual(errors, []);
});

test("相册页的旅行可以选先看最早还是最近的，刷新后还记得", async () => {
  // 测试照片只有一次旅行，在真接口的回答后面补一次更早的
  const add = async route => {
    const r = await route.fetch(), body = await r.json();
    await route.fulfill({ response: r, json: { trips: [...body.trips, { ...body.trips[0], title: "更早的一次", from: "2019-03-01", to: "2019-03-03" }] } });
  };
  await page.route("**/api/v1/trips", add);
  try {
    await page.goto(`${address.url}/albums`);
    const names = () => page.locator(".trips button b").allTextContents(), group = page.locator('[aria-label="排列顺序"]');
    await group.waitFor();
    const newest = await names();
    assert.equal(newest.length, 2);
    assert.equal(newest[1], "更早的一次");
    await group.getByRole("radio", { name: "从早到晚" }).click();
    assert.deepEqual(await names(), [...newest].reverse());
    await page.reload();
    await group.waitFor();
    assert.deepEqual(await names(), [...newest].reverse());
    await group.getByRole("radio", { name: "从晚到早" }).click();
    assert.deepEqual(await names(), newest);
  } finally {
    await page.unroute("**/api/v1/trips", add);
    await page.evaluate(() => localStorage.removeItem("trip-order"));
  }
});

test("手机上点最右边的照片会打开它，不会跳到别的年份；按住年份块拖动才换年（三套主题）", async () => {
  await Promise.all(LOOKS.map(async look => {
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, locale: "zh-CN" }), p = await c.newPage();
  await p.addInitScript(l => localStorage.setItem("look", l), look);
  try {
    await p.goto(`${address.url}/open?token=${address.token}`);
    await p.locator(".tile img").first().waitFor();
    const scroll = () => p.evaluate(() => document.querySelector(".scroll").scrollTop);
    // 测试照片多数一天一两张，铺不到右边；往下找到有一行铺满的地方
    let at = null;
    for (let y = 900; !at && y < 15000; y += 400) {
      await p.evaluate(y => { document.querySelector(".scroll").scrollTop = y; }, y);
      await p.waitForTimeout(160);
      at = await p.evaluate(() => {
        const x = [...document.querySelectorAll(".tile")].map(x => ({ id: x.dataset.id, r: x.getBoundingClientRect() })).find(x => x.r.right > 385 && x.r.top > 200 && x.r.bottom < 700);
        return x ? { id: x.id, y: x.r.top + x.r.height * 0.7 } : null;
      });
    }
    assert.ok(at, "应该能找到一张贴着右边的照片");
    await p.waitForTimeout(1800);
    const before = await scroll();
    await p.touchscreen.tap(382, at.y);
    await p.waitForFunction(id => new URLSearchParams(location.search).get("photo") === id, at.id);
    await p.goBack();
    await p.waitForFunction(() => !location.search);
    await p.waitForTimeout(300);
    assert.ok(Math.abs(await scroll() - before) <= 2, "点照片不该换位置");

    await p.evaluate(() => { document.querySelector(".scroll").scrollTop += 40; });
    const now = p.locator(".years.awake [aria-current]");
    await now.waitFor();
    const b = await now.boundingBox(), year = await now.textContent();
    const cdp = await c.newCDPSession(p), y0 = b.y + b.height / 2;
    const touch = (type, y) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints: type === "touchEnd" ? [] : [{ x: b.x + 30, y }] });
    await touch("touchStart", y0);
    for (let k = 1; k <= 8; k++) await touch("touchMove", y0 + (y0 < 420 ? k : -k) * 35);
    if (look !== "calendar") await p.locator(".year-drag-bubble").waitFor({ timeout: 5000 });
    await touch("touchEnd");
    await p.locator(".year-drag-bubble").waitFor({ state: "detached" });
    assert.notEqual(await p.locator(".years [aria-current]").textContent(), year, `${look} 拖动后应换到别的年份`);
  } finally { await c.close(); }
  }));
});

test("旅行页的日期不算筛选，全部清除后还是这次旅行", async () => {
  await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
  await page.locator(".tile img").first().waitFor();
  assert.equal(await page.locator(".filter-badge").count(), 0);
  await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12&media=photo`);
  await page.locator(".tile img").first().waitFor();
  assert.equal(await page.locator(".filter-badge").textContent(), "1");
  await page.locator(".filter-trigger").click();
  assert.equal(await page.locator("#filter-from").count(), 0);
  await page.getByRole("button", { name: "全部清除" }).click();
  await page.waitForFunction(() => location.search === "?from=2022-07-10&to=2022-07-12");
  await page.goto(`${address.url}/trip`);
  await page.waitForFunction(() => location.pathname === "/albums");
});

test("相册改名没存上时弹窗留着并说明原因，再存一次能成", async () => {
  const album = await page.evaluate(() => fetch("/api/v1/albums", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ title: "改名测试", photo_ids: [] }) }).then(r => r.json()));
  const broken = r => r.request().method() === "PATCH" ? r.fulfill({ status: 500, json: { error: { code: "internal", message: "磁盘写不进去" } } }) : r.continue();
  try {
    await page.route(`**/api/v1/albums/${album.id}`, broken);
    await page.goto(`${address.url}/albums/${album.id}`);
    await page.getByRole("button", { name: "改名" }).click();
    await page.getByLabel("相册名称").fill("新名字");
    await page.getByRole("button", { name: "保存" }).click();
    await page.locator('[role="dialog"] .err').waitFor();
    assert.equal(await page.getByLabel("相册名称").inputValue(), "新名字");
    await page.unroute(`**/api/v1/albums/${album.id}`, broken);
    await page.getByRole("button", { name: "保存" }).click();
    await page.locator(".title h1", { hasText: "新名字" }).waitFor();
    assert.equal(await page.locator('[role="dialog"]').count(), 0);
  } finally {
    await page.unroute(`**/api/v1/albums/${album.id}`, broken);
    await page.evaluate(id => fetch(`/api/v1/albums/${id}`, { method: "DELETE" }), album.id);
  }
});

test("一次选一整天、全选、X 和 S 快捷键、按 ? 看说明；Tab 只在一张照片上停一次", async () => {
  await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
  await page.locator(".tile img").first().waitFor();
  const picked = () => page.locator(".tile.picked").count();
  const day = page.locator(".day", { hasText: "7月10日" }).first();
  await day.hover();
  await day.getByRole("button", { name: /选这一天/ }).click();
  assert.equal(await picked(), 3);
  await day.getByRole("button", { name: /取消这一天/ }).click();
  assert.equal(await picked(), 0);
  await page.keyboard.press("ControlOrMeta+a");
  await page.waitForFunction(() => document.querySelectorAll(".tile.picked").length === 9);
  await page.keyboard.press("Escape");
  assert.equal(await picked(), 0);

  await page.mouse.move(2, 2);
  await page.locator(".tile .open").nth(1).focus();
  await page.keyboard.press("x");
  assert.equal(await picked(), 1);
  await page.keyboard.press("x");
  assert.equal(await picked(), 0);
  const id = await page.evaluate(() => document.activeElement.closest(".tile").dataset.id);
  await page.keyboard.press("s");
  await page.locator(`.tile.starred[data-id="${id}"]`).waitFor();
  await page.keyboard.press("s");
  await page.locator(`.tile.starred[data-id="${id}"]`).waitFor({ state: "detached" });
  assert.equal(await page.locator('.tile .open[tabindex="0"]').count(), 1);
  await page.keyboard.press("Tab");
  assert.equal(await page.evaluate(() => !!document.activeElement.closest(".tile")), false, "按一次 Tab 就该离开照片墙");

  await page.keyboard.press("?");
  const keys = page.getByRole("dialog", { name: "快捷键" });
  await keys.waitFor();
  await page.keyboard.press("x");
  assert.equal(await picked(), 0, "开着说明时快捷键不生效");
  await page.keyboard.press("Escape");
  await keys.waitFor({ state: "detached" });
  await page.locator(".search input").focus();
  await page.keyboard.type("?");
  assert.equal(await page.locator(".search input").inputValue(), "?");
  assert.equal(await keys.count(), 0);
});

test("拖动鼠标框选：接着能批量操作和打包下载；原来选好的保留，Esc 放弃，手抖和手机不算", async () => {
  await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
  await page.locator(".tile img").first().waitFor();
  const picked = () => page.locator(".tile.picked").evaluateAll(els => els.map(e => e.dataset.id).sort());
  const spot = async n => { const b = await page.locator(".tile").nth(n).boundingBox(); return { x: b.x + b.width / 2, y: b.y + b.height / 2 }; };
  const drag = async (a, b) => { await page.mouse.move(a.x, a.y); await page.mouse.down(); await page.mouse.move((a.x + b.x) / 2, (a.y + b.y) / 2, { steps: 4 }); await page.mouse.move(b.x, b.y, { steps: 4 }); await page.waitForTimeout(80); };
  const id = n => page.locator(".tile").nth(n).getAttribute("data-id");
  const two = [await id(0), await id(1)].sort(), other = await id(5);

  await drag(await spot(0), await spot(1));
  assert.ok(await page.locator(".marquee").isVisible());
  await page.mouse.up();
  assert.deepEqual(await picked(), two);
  assert.equal(await page.locator(".viewer").count(), 0, "松手不能把照片打开");
  assert.equal(await page.locator(".marquee").isVisible(), false);
  assert.equal(await page.evaluate(() => getSelection().toString().trim()), "");

  const p5 = await spot(5);
  await drag(p5, { x: p5.x + 12, y: p5.y + 12 });
  assert.deepEqual(await picked(), [...two, other].sort());
  await page.keyboard.press("Escape");
  assert.deepEqual(await picked(), two, "拖到一半按 Esc 只放弃这一次");
  await page.mouse.up();
  assert.deepEqual(await picked(), two);

  const bar = page.locator(".bar");
  for (const name of ["加星标", "加入待修", "放进相册", "下载", "归档"]) await bar.getByRole("button", { name, exact: true }).waitFor();
  const [file] = await Promise.all([page.waitForEvent("download"), bar.getByRole("button", { name: "下载", exact: true }).click()]);
  assert.equal(file.suggestedFilename(), "RawLab Photos 2 张.zip");
  assert.equal(await file.failure(), null);
  await page.keyboard.press("Escape");

  // 手抖一两个像素仍是点开照片
  const p0 = await spot(0);
  await page.mouse.move(p0.x, p0.y); await page.mouse.down(); await page.mouse.move(p0.x + 2, p0.y + 1); await page.mouse.up();
  await page.locator(".viewer").waitFor();
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
});

test("框选拖到底边会自动往下滚，滚出屏幕的也留着；松手后点照片照常", async () => {
  await home();
  const b = await page.locator(".tile").first().boundingBox(), size = page.viewportSize();
  await page.mouse.move(b.x + 5, b.y + 5); await page.mouse.down();
  await page.mouse.move(b.x + 60, size.height - 60, { steps: 5 });
  await page.mouse.move(b.x + 60, size.height - 4, { steps: 3 });
  await page.waitForFunction(() => document.querySelector("[data-scroll]").scrollTop > 900);
  await page.mouse.up();
  const top = await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
  await page.waitForTimeout(150);
  assert.equal(await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop), top, "松手就停");
  const n = Number(/\d+/.exec(await page.locator(".bar b").innerText())[0]);
  assert.ok(n > 5, `选中 ${n} 张`);
  await page.locator(".bar").getByRole("button", { name: "取消选择" }).click();
  assert.equal(await page.locator(".tile.picked").count(), 0);
});

test("直接打开照片网址，翻过页再返回是回到照片墙，不会退到之前的网页", async () => {
  await home();
  const id = await page.locator(".tile").nth(3).getAttribute("data-id");
  await page.goto("about:blank");
  await page.goto(`${address.url}/?photo=${id}`);
  await page.locator(".details h2").waitFor();
  await page.locator(".turn.right:enabled").waitFor();
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(old => new URLSearchParams(location.search).get("photo") !== old, id);
  await page.locator(".vbar").getByRole("button", { name: "返回" }).click();
  await page.waitForTimeout(500);
  assert.equal(page.url(), `${address.url}/`);
  assert.equal(await page.locator(".viewer").count(), 0);
  await page.locator(".tile img").first().waitFor();
});

test("另外两套主题也能一次选一整天；看大图的信息栏在浅色下也是深底", async () => {
  try {
    for (const look of ["tabs", "calendar"]) {
      await useLook(look);
      await page.emulateMedia({ colorScheme: "light" });
      await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
      await page.locator(".tile img").first().waitFor();
      const day = page.locator(".day", { hasText: "7月10日" }).first();
      await day.hover();
      await day.getByRole("button", { name: /选这一天/ }).click();
      assert.equal(await page.locator(".tile.picked").count(), 3, look);
      await page.keyboard.press("Escape");
      await page.locator(".tile .open").first().click();
      await page.locator(".details h2").waitFor();
      const [bg, fg] = await page.locator(".details").evaluate(e => [getComputedStyle(e).backgroundColor, getComputedStyle(e.querySelector("h2")).color].map(c => c.match(/\d+/g).slice(0, 3).reduce((a, b) => a + Number(b), 0) / 3));
      assert.ok(bg < 60 && fg > 90, `${look} 信息栏底色 ${bg}，文字 ${fg}`);
      await page.keyboard.press("Escape");
    }
  } finally { await useLook("wing"); }
});

test("日期标题滚走后顶上写着这是哪天，下一个标题快到时让开", async () => {
  await home();
  const look = y => page.evaluate(y => { document.querySelector(".scroll").scrollTop = y; }, y);
  assert.equal(await page.locator(".now-day").count(), 0);
  // 每隔 25 像素停一下：这条日期出现时，不能压着任何日期标题
  let seen = 0;
  for (let y = 100; y < 2600; y += 25) {
    await look(y);
    await page.waitForTimeout(24);
    const hit = await page.evaluate(() => {
      const bar = document.querySelector(".now-day p")?.getBoundingClientRect();
      return bar && { over: [...document.querySelectorAll(".day, .year-sep")].some(d => { const r = d.getBoundingClientRect(); return r.bottom > bar.top + 1 && r.top < bar.bottom - 1; }), text: document.querySelector(".now-day").textContent };
    });
    if (!hit) continue;
    seen++;
    assert.ok(!hit.over, `滚到 ${y} 时盖住了日期标题`);
    assert.match(hit.text, /^\d{4}年\d{1,2}月/);
  }
  assert.ok(seen > 5, `应该常能看到：${seen}`);
});

test("相册可以按照片时间排，待修仍在最前，没有时间的在最后，刷新后还记得", async () => {
  // 只改接口回答：五本相册，其中一本是待修
  const book = (id, title, from, to) => ({ id, title, photos: 1, not_found: 0, cover_photo_id: null, cover_url: null, cover_chosen: false, filters: null, taken_from: from, taken_to: to });
  const albums = route => route.request().method() === "GET" ? route.fulfill({ json: { albums: [book(9001, "没有时间", null, null), book(9002, "跨很多年", "2010-01-01", "2025-12-31"), book(9003, "老照片", "2012-01-01", "2012-02-01"), book(9005, "近几年", "2020-01-01", "2020-02-01"), book(9004, "放着要修", "2024-01-01", "2024-01-02")] } }) : route.continue();
  const library = async route => { const r = await route.fetch(); await route.fulfill({ response: r, json: { ...await r.json(), todo_album_id: 9004 } }); };
  await page.route("**/api/v1/albums", albums);
  await page.route("**/api/v1/library", library);
  try {
    await page.goto(`${address.url}/albums`);
    const list = page.locator(".albums:not(.trips):not(.trip-cards)"), group = page.locator('[aria-label="相册排列顺序"]'), arrows = list.locator('[aria-label="相册前移"]');
    const names = () => list.locator("li b").allTextContents();
    await group.waitFor();
    assert.deepEqual(await group.getByRole("radio").allTextContents(), ["手动", "从晚到早", "从早到晚"]);
    assert.deepEqual(await names(), ["放着要修", "没有时间", "跨很多年", "老照片", "近几年"]);
    assert.equal(await arrows.count(), 0, "没点调整顺序时不该有箭头");
    await page.getByRole("button", { name: "调整顺序" }).click();
    assert.equal(await arrows.count(), 4);
    await group.getByRole("radio", { name: "从早到晚" }).click();
    assert.deepEqual(await names(), ["放着要修", "跨很多年", "老照片", "近几年", "没有时间"]);
    assert.equal(await arrows.count(), 0);
    await group.getByRole("radio", { name: "从晚到早" }).click();
    assert.deepEqual(await names(), ["放着要修", "跨很多年", "近几年", "老照片", "没有时间"]);
    await page.reload();
    await group.waitFor();
    assert.equal(await group.getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");
    await group.getByRole("radio", { name: "手动" }).click();
    assert.deepEqual(await names(), ["放着要修", "没有时间", "跨很多年", "老照片", "近几年"]);
  } finally {
    await page.unroute("**/api/v1/albums", albums);
    await page.unroute("**/api/v1/library", library);
    await page.evaluate(() => localStorage.removeItem("album-order"));
  }
});

test("旅行默认从第一天开始看并可切换顺序，网址参数刷新、后退、看大图返回与非法值都对", async () => {
  await home();
  assert.equal(await page.locator('[aria-label="排列顺序"]').count(), 0, "主时间线不应有排序切换");
  await page.goto(`${address.url}/starred`);
  assert.equal(await page.locator('[aria-label="排列顺序"]').count(), 0, "星标页不应有排序切换");

  await page.goto(`${address.url}/albums`);
  await page.locator(".trips button", { hasText: "日本 京都" }).click();
  await page.locator(".tile img").first().waitFor();
  const group = page.locator('[aria-label="排列顺序"]');
  await group.waitFor();
  assert.deepEqual(await group.getByRole("radio").allTextContents(), ["从早到晚", "从晚到早"]);
  assert.equal(await group.getByRole("radio", { name: "从早到晚" }).getAttribute("aria-checked"), "true");

  const dayTexts = () => page.locator(".day .day-main, .day .day-num").allTextContents();
  const tileIds = () => page.locator(".tile").evaluateAll(els => els.map(e => Number(e.dataset.id)));
  const ascDays = await dayTexts();
  assert.ok(ascDays[0].includes("7月10日") && ascDays.at(-1).includes("7月12日"), `旅行默认应从第一天开始：${JSON.stringify(ascDays)}`);
  const ascIds = await tileIds();
  assert.equal(ascIds.length, 9);

  // 看大图按右键应往后走到第二张，按 Esc 返回后顺序不变
  await page.locator(".tile .open").first().click();
  await page.locator(".stage > img").waitFor();
  assert.ok(page.url().includes(`photo=${ascIds[0]}`));
  await page.keyboard.press("ArrowRight");
  await page.waitForFunction(id => location.search.includes(`photo=${id}`), ascIds[1]);
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  assert.deepEqual(await tileIds(), ascIds);

  // 切到从晚到早：网址带 order=newest，刷新、看大图返回和后退都不变
  await group.getByRole("radio", { name: "从晚到早" }).click();
  await page.waitForFunction(() => new URLSearchParams(location.search).get("order") === "newest");
  await page.waitForFunction(first => Number(document.querySelector(".tile")?.getAttribute("data-id")) === first, ascIds.at(-1));
  const descDays = await dayTexts();
  assert.ok(descDays[0].includes("7月12日") && descDays.at(-1).includes("7月10日"), `切到倒序后日期顺序不对：${JSON.stringify(descDays)}`);

  await page.reload();
  await page.locator(".tile img").first().waitFor();
  assert.equal(await group.getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");
  assert.equal((await tileIds())[0], ascIds.at(-1));

  await page.locator(".tile .open").first().click();
  await page.locator(".stage > img").waitFor();
  await page.keyboard.press("Escape");
  await page.locator(".viewer").waitFor({ state: "detached" });
  assert.equal(new URLSearchParams(new URL(page.url()).search).get("order"), "newest");

  await page.getByRole("link", { name: "相册" }).click();
  await page.locator(".trips button").first().waitFor();
  await page.goBack();
  await page.locator(".tile img").first().waitFor();
  assert.equal(await group.getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");
  assert.equal((await tileIds())[0], ascIds.at(-1));

  // 非法 order 按默认（从早到晚）处理
  await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12&order=bogus`);
  await page.locator(".tile img").first().waitFor();
  assert.equal(await group.getByRole("radio", { name: "从早到晚" }).getAttribute("aria-checked"), "true");
  assert.deepEqual(await tileIds(), ascIds);
  assert.deepEqual(errors, []);
});

test("相册换顺序、刷新不闪错序、正序年份条跳转与普通相册换封面和移出回退", async () => {
  // 通过真接口挑跨多年照片建立一个普通相册和一个自动相册
  const setup = await page.evaluate(async () => {
    const oldest = (await (await fetch("/api/v1/photos?sort=oldest&limit=300")).json()).photos;
    const byYear = new Map();
    for (const p of oldest) {
      const y = p.taken.at.slice(0, 4);
      if (!byYear.has(y)) byYear.set(y, []);
      if (byYear.get(y).length < 6) byYear.get(y).push(p.id);
    }
    const years = [...byYear.keys()].slice(0, 4); // 4 个最早的年份，共 24 张
    const picked = [byYear.get(years[2])[0], byYear.get(years[0])[0], byYear.get(years[3])[0], byYear.get(years[1])[0],
      ...years.flatMap(y => byYear.get(y).slice(1))];
    const manual = await (await fetch("/api/v1/albums", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "顺序封面测试", photo_ids: picked }),
    })).json();
    const auto = await (await fetch("/api/v1/albums", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "多年自动测试", filters: { date_from: `${years[0]}-01-01`, date_to: `${years[3]}-12-31` } }),
    })).json();
    return { manual, auto, picked, years };
  });

  const group = page.locator('[aria-label="排列顺序"]');
  const tileIds = () => page.locator(".tile").evaluateAll(els => els.map(e => Number(e.dataset.id)));
  try {
    // 1. 普通相册默认按相册里的顺序，选中 1 张出现“设为封面”，选中 2 张不出现
    await page.goto(`${address.url}/albums/${setup.manual.id}`);
    await page.locator(".tile img").first().waitFor();
    assert.deepEqual(await group.getByRole("radio").allTextContents(), ["相册里的顺序", "从晚到早", "从早到晚"]);
    assert.equal(await group.getByRole("radio", { name: "相册里的顺序" }).getAttribute("aria-checked"), "true");
    assert.equal(await page.locator(".day").count(), 0);
    assert.deepEqual((await tileIds()).slice(0, 4), setup.picked.slice(0, 4));

    const coverCandidate = setup.picked[1];
    await page.locator(`.tile[data-id="${coverCandidate}"]`).hover();
    await page.locator(`.tile[data-id="${coverCandidate}"] .pick`).click();
    await page.getByRole("button", { name: "设为封面" }).waitFor();
    await page.locator(`.tile[data-id="${setup.picked[2]}"]`).hover();
    await page.locator(`.tile[data-id="${setup.picked[2]}"] .pick`).click();
    assert.equal(await page.getByRole("button", { name: "设为封面" }).count(), 0, "多选两张时不应出现设为封面");
    await page.locator(`.tile[data-id="${setup.picked[2]}"] .pick`).click();
    await page.getByRole("button", { name: "设为封面" }).waitFor();

    // 设为封面后，等相册列表刷新出新封面（相册页会先画缓存再拉最新列表）
    const waitCover = async (photoId, msg) => {
      try {
        await card.locator(`img[src*="/photos/${photoId}/small"]`).waitFor({ timeout: 5000 });
      } catch {
        assert.fail(`${msg}（实际封面：${await card.locator("img").getAttribute("src").catch(() => null)}）`);
      }
    };
    const patched = page.waitForResponse(r => r.url().endsWith(`/albums/${setup.manual.id}`) && r.request().method() === "PATCH" && r.ok());
    await page.getByRole("button", { name: "设为封面" }).click();
    await patched;
    await page.getByRole("link", { name: "相册" }).click();
    const card = page.locator(".albums button", { hasText: "顺序封面测试" });
    await card.waitFor();
    await waitCover(coverCandidate, "相册列表未立刻更新为新封面");

    // 把封面照片移出相册后，封面回到自动选的第一张
    await card.click();
    await page.locator(`.tile[data-id="${coverCandidate}"]`).waitFor();
    await page.locator(`.tile[data-id="${coverCandidate}"]`).hover();
    await page.locator(`.tile[data-id="${coverCandidate}"] .pick`).click();
    const removed = page.waitForResponse(r => r.url().endsWith(`/albums/${setup.manual.id}/photos/remove`) && r.ok());
    await page.getByRole("button", { name: "移出相册" }).click();
    await removed;
    await page.getByRole("link", { name: "相册" }).click();
    await card.waitFor();
    await waitCover(setup.picked[0], "移出封面后未回到自动选的第一张");

    // 2. 普通相册切到从早到晚：右侧年份正序排，年份标签月份框和挂历年份跳转都对，Shift 连选也对
    await card.click();
    await page.locator(".tile img").first().waitFor();
    await group.getByRole("radio", { name: "从早到晚" }).click();
    await page.waitForFunction(() => new URLSearchParams(location.search).get("order") === "oldest");
    await page.locator(".day").first().waitFor();
    const tabsYears = await page.locator(".years button").allTextContents();
    assert.deepEqual(tabsYears, setup.years, `年份标签在正序下应从早到晚排：${JSON.stringify(tabsYears)}`);

    // 年份标签：点最后一个年份跳到该年，悬停弹月份框并可点击跳转
    await page.locator(`.years button[data-year="${setup.years.at(-1)}"]`).click();
    await page.locator(".day", { hasText: `${setup.years.at(-1)}年` }).first().waitFor();
    const tabFirst = page.locator(`.years button[data-year="${setup.years[0]}"]`);
    await tabFirst.hover();
    await page.locator(".year-pop .year-pop-m").first().waitFor();
    await page.locator(".year-pop .year-pop-m").first().click();
    await page.waitForFunction(() => document.querySelector(".scroll").scrollTop < 30);

    // Shift 连选前 3 张
    const orderedIds = await tileIds();
    await page.locator(`.tile[data-id="${orderedIds[0]}"]`).hover();
    await page.locator(`.tile[data-id="${orderedIds[0]}"] .pick`).click();
    await page.locator(`.tile[data-id="${orderedIds[2]}"] .pick`).click({ modifiers: ["Shift"] });
    await page.locator(".bar", { hasText: "已选 3 张" }).waitFor();
    await page.keyboard.press("Escape");

    // 切到挂历主题，同样验证正序年份条顺序与跳转，再切回默认主题
    await page.goto(`${address.url}/settings`);
    await page.getByRole("button", { name: "挂历" }).click();
    await page.waitForFunction(() => document.documentElement.dataset.look === "calendar");
    await page.goto(`${address.url}/albums/${setup.manual.id}?order=oldest`);
    await page.locator(".years button").first().waitFor();
    assert.deepEqual(await page.locator(".years button").allTextContents(), setup.years);
    await page.locator(".years button").last().click();
    await page.waitForFunction(y => document.querySelector(".years [aria-current]")?.textContent === y, setup.years.at(-1));
    await page.goto(`${address.url}/settings`);
    await page.getByRole("button", { name: "默认主题" }).click();
    await page.waitForFunction(() => document.documentElement.dataset.look === "wing");

    // 3. 刷新直达自动相册与普通相册，相册信息没回来前不先按错顺序发请求
    const reqs = [];
    const onReq = r => { if (r.url().includes("/api/v1/photos")) reqs.push(r.url()); };
    page.on("request", onReq);
    try {
      await page.goto(`${address.url}/albums/${setup.auto.id}`);
      await page.locator(".tile img").first().waitFor();
      assert.deepEqual(await group.getByRole("radio").allTextContents(), ["从晚到早", "从早到晚"]);
      assert.equal(await group.getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");
      assert.equal(reqs.some(u => u.includes("sort=album")), false, `直达自动相册时发出了错顺序请求：${JSON.stringify(reqs)}`);

      // 自动相册不出现设为封面和移出相册
      await page.locator(".tile").first().hover();
      await page.locator(".tile .pick").first().click();
      assert.equal(await page.getByRole("button", { name: "设为封面" }).count(), 0);
      assert.equal(await page.getByRole("button", { name: "移出相册" }).count(), 0);
      await page.keyboard.press("Escape");

      // 自动相册传非法 order=album 按默认从晚到早处理
      await page.goto(`${address.url}/albums/${setup.auto.id}?order=album`);
      await page.locator(".tile img").first().waitFor();
      assert.equal(await group.getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");

      // 普通相册带 order=oldest 刷新直达也不发 sort=album 请求
      reqs.length = 0;
      await page.goto(`${address.url}/albums/${setup.manual.id}?order=oldest`);
      await page.locator(".tile img").first().waitFor();
      assert.equal(await group.getByRole("radio", { name: "从早到晚" }).getAttribute("aria-checked"), "true");
      assert.equal(reqs.some(u => u.includes("sort=album")), false, `直达正序相册时发出了错顺序请求：${JSON.stringify(reqs)}`);
    } finally {
      page.off("request", onReq);
    }

    // 4. 手机 390px 下旅行页和相册页在两套主题均无横向溢出
    const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
    const mp = await mobile.newPage();
    try {
      for (const look of LOOKS) {
        await mp.goto(`${address.url}/settings`);
        await mp.getByRole("button", { name: LOOK_NAMES[look] }).click();
        await mp.waitForFunction(v => document.documentElement.dataset.look === v, look);
        for (const route of ["/trip?from=2022-07-10&to=2022-07-12", `/albums/${setup.manual.id}?order=oldest`]) {
          await mp.goto(`${address.url}${route}`);
          await mp.locator(".tile img").first().waitFor();
          const overflow = await mp.evaluate(() => ({
            doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            sc: (document.querySelector(".scroll")?.scrollWidth ?? 0) - (document.querySelector(".scroll")?.clientWidth ?? 0),
          }));
          assert.ok(overflow.doc <= 0 && overflow.sc <= 0, `${look} ${route} 手机出现横向滚动条：${JSON.stringify(overflow)}`);
        }
      }
    } finally {
      await mobile.close();
    }
  } finally {
    await page.evaluate(async ids => {
      for (const id of ids) await fetch(`/api/v1/albums/${id}`, { method: "DELETE" });
    }, [setup.manual.id, setup.auto.id]);
  }
  assert.deepEqual(errors, []);
});

test("窄桌面和平板宽度下多选工具条不盖住侧栏且关闭按钮可点", async () => {
  const album = await page.evaluate(async () => {
    const photos = (await (await fetch("/api/v1/photos?sort=oldest&limit=300")).json()).photos;
    const picked = [];
    const seen = new Set();
    for (const p of photos) {
      const y = p.taken.at.slice(0, 4);
      if (seen.size < 3 || seen.has(y)) { seen.add(y); picked.push(p.id); }
      if (picked.length >= 12) break;
    }
    return (await fetch("/api/v1/albums", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "窄屏工具条测试", photo_ids: picked }),
    })).json();
  });

  const cases = [
    { width: 768, locale: "zh-CN", closeLabel: "取消选择" },
    { width: 820, locale: "en-US", closeLabel: "Clear selection" },
  ];
  try {
    for (const { width, locale, closeLabel } of cases) {
      const ctx = await browser.newContext({ viewport: { width, height: 800 }, locale, storageState: await page.context().storageState() });
      const p = await ctx.newPage();
      const ctxErrors = [];
      p.on("pageerror", e => ctxErrors.push(e.message));
      try {
        for (const look of LOOKS) {
          await p.addInitScript(l => localStorage.setItem("look", l), look);
          for (const order of ["album", "oldest"]) {
            await p.goto(`${address.url}/albums/${album.id}?order=${order}`);
            await p.locator(".tile img").first().waitFor();
            await p.locator(".tile .pick").first().click({ force: true });
            await p.locator(".bar").waitFor();

            const box = await p.evaluate(label => {
              const bar = document.querySelector(".bar").getBoundingClientRect();
              const side = document.querySelector(".side").getBoundingClientRect();
              const rail = document.querySelector(".rail-board")?.getBoundingClientRect() ?? document.querySelector(".years")?.getBoundingClientRect() ?? null;
              const close = document.querySelector(`.bar button[aria-label="${label}"]`).getBoundingClientRect();
              return { bar, side, rail, close };
            }, closeLabel);
            assert.ok(box.bar.left >= box.side.right - 0.5, `${look} ${width} ${order} 工具条盖住侧栏：${JSON.stringify(box)}`);
            assert.ok(box.bar.right <= width - 0.5, `${look} ${width} ${order} 工具条越出右缘：${JSON.stringify(box)}`);
            if (box.rail) assert.ok(box.bar.right <= box.rail.left + 1, `${look} ${width} ${order} 工具条盖住年份条：${JSON.stringify(box)}`);
            assert.ok(box.close.left >= box.side.right && box.close.right <= width, `${look} ${width} ${order} 关闭按钮超出可见范围：${JSON.stringify(box)}`);

            await p.locator(`.bar button[aria-label="${closeLabel}"]`).click();
            await p.locator(".bar").waitFor({ state: "detached" });
          }
        }
      } finally {
        await ctx.close();
      }
      assert.deepEqual(ctxErrors, []);
    }
  } finally {
    await page.evaluate(id => fetch(`/api/v1/albums/${id}`, { method: "DELETE" }), album.id);
  }
  assert.deepEqual(errors, []);
});

test("存成自动相册跳转不发错顺序请求，相册列表加载失败显示重试", async () => {
  let createdId = 0;
  const reqs = [];
  const onReq = r => { if (r.url().includes("/api/v1/photos")) reqs.push(r.url()); };
  page.on("request", onReq);
  try {
    await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
    await page.locator(".tile img").first().waitFor();
    reqs.length = 0;

    await page.getByRole("button", { name: "存成自动相册" }).click();
    await page.getByLabel("相册名称").fill("自动相册防闪测试");
    const created = page.waitForResponse(r => r.url().endsWith("/api/v1/albums") && r.request().method() === "POST" && r.ok());
    await page.getByRole("button", { name: "新建", exact: true }).click();
    createdId = (await (await created).json()).id;

    await page.locator(".title h1", { hasText: "自动相册防闪测试" }).waitFor();
    await page.locator(".tile img").first().waitFor();
    assert.equal(reqs.some(u => u.includes("sort=album")), false, `存成自动相册跳转后发出了错顺序请求：${JSON.stringify(reqs)}`);
    assert.equal(await page.locator('[aria-label="排列顺序"]').getByRole("radio", { name: "从晚到早" }).getAttribute("aria-checked"), "true");

    // 首次直达相册页时 /api/v1/albums 失败，应显示“重试”且点重试后能正常加载
    let failOnce = true;
    await page.route("**/api/v1/albums", route => {
      if (route.request().method() === "GET" && failOnce) {
        failOnce = false;
        return route.fulfill({ status: 500, contentType: "application/json", body: JSON.stringify({ error: { code: "internal_error", message: "boom" } }) });
      }
      return route.continue();
    });
    try {
      await page.goto(`${address.url}/albums/${createdId}`);
      await page.getByRole("heading", { name: "没能取到照片" }).waitFor();
      await page.getByRole("button", { name: "重试" }).click();
      await page.locator(".title h1", { hasText: "自动相册防闪测试" }).waitFor();
      await page.locator(".tile img").first().waitFor();
    } finally {
      await page.unroute("**/api/v1/albums");
    }
  } finally {
    page.off("request", onReq);
    if (createdId) await page.evaluate(id => fetch(`/api/v1/albums/${id}`, { method: "DELETE" }), createdId);
  }
  assert.deepEqual(errors, []);
});

test("切换顺序加载期间标题栏右侧控件不左右跳，空相册不显示顺序切换", async () => {
  const emptyAlbum = await page.evaluate(async () => (await fetch("/api/v1/albums", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: "空相册测试", photo_ids: [] }),
  })).json());

  try {
    // 1. 空相册不显示顺序切换
    await page.goto(`${address.url}/albums/${emptyAlbum.id}`);
    await page.getByRole("heading", { name: "这个相册还是空的" }).waitFor();
    assert.equal(await page.locator('[aria-label="排列顺序"]').count(), 0, "空相册不应显示顺序切换");

    // 2. 旅行页切换顺序加载期间，右侧排序控件不左右跳动
    await page.goto(`${address.url}/trip?from=2022-07-10&to=2022-07-12`);
    await page.locator(".tile img").first().waitFor();
    const group = page.locator('[aria-label="排列顺序"]');
    const before = await group.boundingBox();
    assert.ok(before);

    let release;
    const held = new Promise(resolve => { release = resolve; });
    let holdNext = true;
    await page.route("**/api/v1/photos/timeline*", async route => {
      if (holdNext) { holdNext = false; await held; }
      await route.continue();
    });
    try {
      await group.getByRole("radio", { name: "从晚到早" }).click();
      await page.waitForTimeout(60);
      const during = await group.boundingBox();
      release();
      await page.locator(".tile img").first().waitFor();
      const after = await group.boundingBox();
      assert.ok(during && Math.abs(during.x - before.x) <= 1, `加载期间排序切换左右跳动：${before.x} -> ${during?.x}`);
      assert.ok(after && Math.abs(after.x - before.x) <= 1, `加载完成后排序切换位置偏移：${before.x} -> ${after?.x}`);
    } finally {
      release?.();
      await page.unroute("**/api/v1/photos/timeline*");
    }
  } finally {
    await page.evaluate(id => fetch(`/api/v1/albums/${id}`, { method: "DELETE" }), emptyAlbum.id);
  }
  assert.deepEqual(errors, []);
});

test("看大图下载原图：单文件直下中文名、RAW+JPEG 选格式大小、离线文件夹按钮说明原因", async () => {
  const dlDir = join(dir, "dl-photos");
  const movedDir = join(dir, "dl-offline");
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "西湖日落.jpg", seed=901, taken="2025-06-01T18:00:00")
make_photo(root / "西湖晨雾.jpg", seed=902, taken="2025-06-02T07:00:00")
(root / "西湖晨雾.ARW").write_bytes(bytes(i % 251 for i in range(120_000)))
`, dlDir], { cwd: SERVER });

  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  const waitIdle = async () => {
    for (let i = 0; i < 80; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };

  let folderId = null;
  try {
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: dlDir, name: "下载测试" }) });
    assert.equal(added.status, 201);
    folderId = added.body.id;
    let list = [];
    for (let i = 0; i < 80; i++) {
      list = (await req(`/api/v1/photos?folder_id=${folderId}`)).body.photos;
      if (list.length === 2) break;
      await page.waitForTimeout(100);
    }
    assert.equal(list.length, 2);
    const details = await Promise.all(list.map(async x => (await req(`/api/v1/photos/${x.id}`)).body));
    const single = details.find(d => d.files.length === 1);
    const pair = details.find(d => d.files.length === 2);
    assert.ok(single && pair);

    // 1）单文件：点击直接下载，中文文件名和字节完全一致
    await page.goto(`${address.url}/?photo=${single.id}`);
    await page.locator(".viewer .vbar").waitFor();
    const singleBtn = page.getByRole("button", { name: "下载原图" });
    await singleBtn.waitFor();
    await page.waitForFunction(() => !document.querySelector('button[aria-label="下载原图"]')?.disabled);
    const singleDl = page.waitForEvent("download");
    await singleBtn.click();
    const dl1 = await singleDl;
    assert.equal(dl1.suggestedFilename(), "西湖日落.jpg");
    const saved1 = readFileSync(await dl1.path());
    assert.ok(saved1.equals(readFileSync(join(dlDir, "西湖日落.jpg"))));

    // 2）RAW + JPEG：弹出菜单列出格式和大小，Esc 只关菜单不关大图，点选 RAW 下载原文件
    await page.goto(`${address.url}/?photo=${pair.id}`);
    await page.locator(".viewer .vbar").waitFor();
    const pairBtn = page.getByRole("button", { name: "下载原图" });
    await page.waitForFunction(() => !document.querySelector('button[aria-label="下载原图"]')?.disabled);
    await pairBtn.click();
    const rawItem = page.getByRole("menuitem", { name: /RAW \(ARW\).*120 KB/ });
    const jpgItem = page.getByRole("menuitem", { name: /JPEG.*\d+ KB/ });
    await rawItem.waitFor();
    await jpgItem.waitFor();
    await page.keyboard.press("Escape");
    await rawItem.waitFor({ state: "detached" });
    assert.equal(await page.locator(".viewer").count(), 1);

    await pairBtn.click();
    await rawItem.waitFor();
    const rawDl = page.waitForEvent("download");
    await rawItem.click();
    const dl2 = await rawDl;
    assert.equal(dl2.suggestedFilename(), "西湖晨雾.ARW");
    const saved2 = readFileSync(await dl2.path());
    assert.ok(saved2.equals(readFileSync(join(dlDir, "西湖晨雾.ARW"))));

    // 3）文件夹断开：按钮说明原因，点击弹出提示不发起下载
    renameSync(dlDir, movedDir);
    await req("/api/v1/scan", { method: "POST", body: "{}" });
    await waitIdle();
    await page.goto(`${address.url}/?photo=${single.id}`);
    const offlineBtn = page.getByRole("button", { name: "文件夹没有连上，接回后再下载" });
    await offlineBtn.waitFor();
    assert.equal(await offlineBtn.getAttribute("aria-disabled"), "true");
    assert.equal(await offlineBtn.getAttribute("title"), "文件夹没有连上，接回后再下载");
    await offlineBtn.click({ force: true });
    await page.locator("[data-sonner-toast]", { hasText: "文件夹没有连上，接回后再下载" }).waitFor();
  } finally {
    if (folderId !== null) await req(`/api/v1/folders/${folderId}`, { method: "DELETE" });
    rmSync(dlDir, { recursive: true, force: true });
    rmSync(movedDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("三档预览：电脑用 480 WebP、手机竖屏用 320 WebP 与每页 100 张、格子带平均色、封面与地图长期缓存、旧浏览器自动回落 JPEG", async () => {
  await home();
  await page.locator(".tile img").first().waitFor();
  const desktopInfo = await page.evaluate(() => {
    const tile = document.querySelector(".tile");
    const img = tile.querySelector("img");
    return { bg: tile.style.backgroundColor, src: img.getAttribute("src") };
  });
  assert.ok(desktopInfo.bg && desktopInfo.bg.startsWith("rgb("), `格子未铺平均色：${desktopInfo.bg}`);
  assert.match(desktopInfo.src, /\/thumb\?.*v=/, `电脑端应加载 /thumb：${desktopInfo.src}`);

  // 电脑端快速滚动（3000 px/s）不触发测速卸载，所有可见格子都保留 <img>
  const desktopFastMissingImg = await page.evaluate(async () => {
    const sc = document.querySelector("[data-scroll]"), box = sc.getBoundingClientRect();
    let withoutImg = 0, total = 0, t0 = performance.now(), last = t0;
    while (performance.now() - t0 < 800) {
      await new Promise(r => requestAnimationFrame(r));
      const n = performance.now();
      sc.scrollTop += 3000 * (n - last) / 1000;
      last = n;
      for (const el of document.querySelectorAll(".tile")) {
        const q = el.getBoundingClientRect();
        if (q.bottom > box.top && q.top < box.bottom) {
          total++;
          if (!el.querySelector("img")) withoutImg++;
        }
      }
    }
    return { withoutImg, total };
  });
  assert.ok(desktopFastMissingImg.total > 0 && desktopFastMissingImg.withoutImg === 0,
    `电脑端快滚时不应卸载可见格子的 img：${JSON.stringify(desktopFastMissingImg)}`);

  // 校验 AVIF 与不认 AVIF 的浏览器回落 JPEG（带 Vary: Accept）
  const firstPhoto = await page.evaluate(async () => (await (await fetch("/api/v1/photos?limit=1")).json()).photos[0]);
  const avifRes = await page.request.get(`${address.url}${firstPhoto.preview_url}`, { headers: { Accept: "image/avif,image/webp,*/*" } });
  assert.equal(avifRes.headers()["content-type"], "image/avif");
  assert.equal(avifRes.headers()["vary"], "Accept");
  const jpegRes = await page.request.get(`${address.url}${firstPhoto.preview_url}`, { headers: { Accept: "image/webp,*/*" } });
  assert.equal(jpegRes.headers()["content-type"], "image/jpeg");
  assert.equal(jpegRes.headers()["vary"], "Accept");

  // 相册与旅行封面带版本号并允许长期缓存
  await page.goto(`${address.url}/albums`);
  await page.locator(".cover img").first().waitFor();
  const coverSrc = await page.locator(".cover img").first().getAttribute("src");
  assert.match(coverSrc, /\/small\?.*v=/, `封面应带版本号：${coverSrc}`);
  const coverRes = await page.request.get(`${address.url}${coverSrc}`);
  assert.match(coverRes.headers()["cache-control"], /immutable/);

  // 地图圆点图带版本号并允许长期缓存
  await page.goto(`${address.url}/map`);
  await page.locator(".pin img").first().waitFor();
  const pinSrc = await page.locator(".pin img").first().getAttribute("src");
  assert.match(pinSrc, /\/small\?.*v=/, `地图圆点应带版本号：${pinSrc}`);
  const pinRes = await page.request.get(`${address.url}${pinSrc}`);
  assert.match(pinRes.headers()["cache-control"], /immutable/);

  // 手机竖屏：每页 100 张 + 320 WebP，缩放窗口后不换档
  const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
  const mp = await mobile.newPage();
  const reqs = [];
  mp.on("request", r => reqs.push(r.url()));
  try {
    await mp.goto(address.url);
    await mp.locator(".tile img").first().waitFor();
    await mp.waitForTimeout(150);
    const listReq = reqs.find(u => u.includes("/api/v1/photos?") && u.includes("limit="));
    assert.ok(listReq && listReq.includes("limit=100"), `手机端应每页取 100 张：${listReq}`);
    const smallSrcs = await mp.locator(".tile img").evaluateAll(els => els.map(el => el.getAttribute("src")));
    assert.ok(smallSrcs.length > 0 && smallSrcs.every(s => s.includes("/small?")), `手机竖屏应全部用 /small：${smallSrcs.slice(0, 3)}`);
    const smallRes = await mp.request.get(`${address.url}${smallSrcs[0]}`);
    assert.equal(smallRes.headers()["content-type"], "image/webp");
    // 窗口放大后不切换已定好的清晰度档位
    await mp.setViewportSize({ width: 1280, height: 800 });
    await mp.waitForTimeout(150);
    const afterResize = await mp.locator(".tile img").first().getAttribute("src");
    assert.ok(afterResize.includes("/small?"), `缩放窗口后不应换档：${afterResize}`);
  } finally {
    await mobile.close();
  }

  // 空间不足暂停旧预览图转换时，设置页应一行写明原因且不影响看图
  await page.route("**/api/v1/scan", async route => {
    const res = await route.fetch();
    const json = await res.json();
    json.insight.preview_problem = "硬盘空间不够，旧预览图先不转换，照片照常能看";
    await route.fulfill({ response: res, json });
  });
  try {
    await page.goto(`${address.url}/settings`);
    await page.getByText("硬盘空间不够，旧预览图先不转换，照片照常能看").waitFor();
  } finally {
    await page.unroute("**/api/v1/scan");
  }
  assert.deepEqual(errors, []);
});

test("照片页时间线与文件夹切换：单/多文件夹、刷新与后退、无拍摄时间按文件名排、特殊字符目录、离线、跨 300 张与范围搜索", async () => {
  const extraDir = join(dir, "old-albums");
  const movedDir = join(dir, "old-albums-offline");
  const specialSub = "2024/100% 家庭 纪念 ";
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
sub = root / sys.argv[2]
make_photo(sub / "c.jpg", seed=911, taken="2020-01-01T10:00:00")
make_photo(sub / "B.jpg", seed=912, taken=None)
make_photo(sub / "a.jpg", seed=913, taken="2025-01-01T10:00:00")
make_photo(root / "many" / "img_0000.jpg", seed=914, taken=None)
`, extraDir, specialSub], { cwd: SERVER });

  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  const waitIdle = async () => {
    for (let i = 0; i < 80; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };

  let extraFolderId = null;
  try {
    // 1）单个照片文件夹时：点“文件夹”直接进入根目录，不多点一次；进入子目录后刷新和后退都对
    await home();
    await page.getByRole("radio", { name: "文件夹" }).click();
    await page.waitForURL(u => u.pathname === "/" && u.searchParams.get("view") === "folders");
    await page.locator(".folder-grid button", { hasText: "trip" }).waitFor();
    await page.locator(".folder-grid button", { hasText: "trip" }).click();
    await page.waitForURL(u => u.searchParams.get("dir") === "trip");
    await page.locator(".tile img").first().waitFor();
    assert.equal(await page.locator(".tile").count(), 9);
    await page.reload();
    await page.locator(".tile img").first().waitFor();
    assert.equal(new URL(page.url()).searchParams.get("dir"), "trip");
    await page.goBack();
    await page.waitForURL(u => u.searchParams.get("view") === "folders" && !u.searchParams.get("dir"));
    await page.locator(".folder-grid button", { hasText: "trip" }).waitFor();
    await page.goBack();
    await page.waitForURL(u => u.pathname === "/" && !u.searchParams.get("view"));

    // 2）添加第二个照片文件夹：变成多文件夹入口；进入带空格、中文和 % 的子目录并验证按文件名排（含无拍摄时间）
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: extraDir, name: "老相册" }) });
    assert.equal(added.status, 201);
    extraFolderId = added.body.id;
    await waitIdle();

    // 在 many 子目录补足到 320 张（复用已有缩略图内容），测前端翻页跨过 300 张
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from pinejay import config, store
s = store.Store(config.Config(Path(sys.argv[1])))
fid = int(sys.argv[2])
cid = s.conn.execute("SELECT content_id FROM photos WHERE folder_id=? AND dir='many' LIMIT 1", (fid,)).fetchone()[0]
with s.tx() as c:
    for i in range(1, 320):
        stem = f"img_{i:04d}"
        pid = c.execute(
            "INSERT INTO photos(folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src) "
            "VALUES(?, 'many', ?, ?, 'jpg', 0, '2024-01-01T00:00:00', '2024-01-01T00:00:00', 'file')",
            (fid, stem, cid)).lastrowid
        c.execute(
            "INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) "
            "VALUES(?, ?, 'many', ?, 'jpg', 'jpeg', 100, 1, ?, ?, 'primary')",
            (fid, f"many/{stem}.jpg", f"{stem}.jpg", cid, pid))
s.close()
`, join(dir, "data"), String(extraFolderId)], { cwd: SERVER });

    await page.goto(`${address.url}/?view=folders`);
    await page.locator(".folder-grid button", { hasText: "老相册" }).waitFor();
    assert.equal(await page.locator(".folder-grid li").count(), 2);
    await page.locator(".folder-grid button", { hasText: "老相册" }).click();
    await page.locator('.folder-path button', { hasText: "全部文件夹" }).waitFor();
    await page.locator(".folder-grid button", { hasText: "2024" }).click();
    await page.locator(".folder-grid button", { hasText: "100% 家庭 纪念" }).click();
    await page.waitForURL(u => u.searchParams.get("dir") === specialSub);
    await page.locator(".tile img").nth(2).waitFor();

    // 刷新后仍在特殊字符子目录，且按文件名 a -> B -> c 排，大图翻页只在当前 3 张里
    await page.reload();
    await page.locator(".tile img").nth(2).waitFor();
    const specialPhotos = (await req(`/api/v1/photos?folder_id=${extraFolderId}&dir=${encodeURIComponent(specialSub)}&include_subfolders=false&sort=name`)).body.photos;
    const shownIds = await page.locator(".tile").evaluateAll(els => els.map(e => Number(e.getAttribute("data-id"))));
    assert.deepEqual(shownIds, specialPhotos.map(p => p.id));

    await page.locator(".tile .open").first().click();
    await page.locator(".details .path", { hasText: "a.jpg" }).waitFor();
    await page.keyboard.press("ArrowRight");
    await page.locator(".details .path", { hasText: "B.jpg" }).waitFor();
    await page.keyboard.press("ArrowRight");
    await page.locator(".details .path", { hasText: "c.jpg" }).waitFor();
    await page.keyboard.press("ArrowRight");
    await page.waitForTimeout(120);
    await page.locator(".details .path", { hasText: "c.jpg" }).waitFor();
    await page.keyboard.press("Escape");

    // 3）文件夹内搜索默认限定当前文件夹，可一键放大到全部，清空回到当前文件夹
    const searchInput = page.getByLabel("搜索照片");
    assert.equal(await searchInput.getAttribute("placeholder"), "在“100% 家庭 纪念 ”里找");
    await searchInput.fill("B");
    await searchInput.press("Enter");
    await page.waitForURL(u => u.pathname === "/search" && u.searchParams.get("dir") === specialSub);
    const scopeChip = page.getByRole("button", { name: /不再只限“100% 家庭 纪念 ”/ });
    await scopeChip.waitFor();
    await page.locator(".tile").first().waitFor();
    assert.equal(await page.locator(".tile").count(), 1);
    await scopeChip.click();
    await page.waitForURL(u => u.pathname === "/search" && !u.searchParams.has("folder") && !u.searchParams.has("dir"));

    // 4）从时间线点开大图，在信息面板点文件夹路径直接跳到那个文件夹
    await page.goto(`${address.url}/?photo=${specialPhotos[0].id}`);
    const folderLink = page.locator('.details button[title="在文件夹里查看"]');
    await folderLink.waitFor();
    await folderLink.click();
    await page.waitForURL(u => u.searchParams.get("view") === "folders" && u.searchParams.get("dir") === specialSub && !u.searchParams.has("photo"));
    await page.locator(".tile img").nth(2).waitFor();

    // 5）翻页跨过 300 张：进入 many 目录，滚到底部自动加载第二页并到达第 320 张
    await page.locator(".folder-path button", { hasText: "老相册" }).click();
    await page.locator(".folder-grid button", { hasText: "many" }).click();
    await page.locator(".title", { hasText: "320 张" }).waitFor();
    await page.locator(".tile img").first().waitFor();
    const page2Resp = page.waitForResponse(r => {
      const u = new URL(r.url());
      return u.pathname === "/api/v1/photos" && u.searchParams.get("dir") === "many" && u.searchParams.has("cursor");
    });
    await page.evaluate(() => {
      const sc = document.querySelector("[data-scroll]");
      sc.scrollTop = sc.scrollHeight;
    });
    assert.equal((await page2Resp).status(), 200);
    await page.waitForTimeout(150);
    await page.evaluate(() => {
      const sc = document.querySelector("[data-scroll]");
      sc.scrollTop = sc.scrollHeight;
    });
    await page.locator(".tile .open").last().click();
    await page.locator(".details .path", { hasText: "img_0319" }).waitFor();
    await page.keyboard.press("Escape");

    // 6）断开的文件夹：入口带“没有连上”标记，进入后有离线提示且已有缩略图照常可见；空离线子目录不重复印两遍离线提示
    renameSync(extraDir, movedDir);
    await req("/api/v1/scan", { method: "POST", body: "{}" });
    await waitIdle();
    await page.goto(`${address.url}/?view=folders`);
    await page.locator(".folder-grid li", { hasText: "老相册" }).locator("text=没有连上").waitFor();
    await page.locator(".folder-grid button", { hasText: "老相册" }).click();
    await page.locator(".folder-note", { hasText: "这个文件夹现在没有连上" }).waitFor();
    await page.locator(".folder-grid img").first().waitFor();
    await page.goto(`${address.url}/?view=folders&folder=${extraFolderId}&dir=nonexistent-empty`);
    await page.locator(".empty", { hasText: "这个文件夹里没有照片" }).waitFor();
    assert.equal(await page.locator("text=这个文件夹现在没有连上").count(), 1);
  } finally {
    if (extraFolderId !== null) await req(`/api/v1/folders/${extraFolderId}`, { method: "DELETE" });
    rmSync(extraDir, { recursive: true, force: true });
    rmSync(movedDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("文件夹视图修复：手机各宽度不裁切、几百子目录不因轮询弹回、全站后退恢复位置与展开数、筛选展开深层且清除回归卡片", async () => {
  const bulkDir = join(dir, "bulk-folders");
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "parent/deep/raw_shot.jpg", seed=920, taken="2024-08-01T10:00:00")
(root / "parent/deep/raw_shot.ARW").write_bytes(b"rawdata" * 100)
make_photo(root / "many-dirs/direct_a.jpg", seed=921, taken="2024-08-02T10:00:00")
make_photo(root / "many-dirs/d_000/p.jpg", seed=922, taken="2024-08-03T10:00:00")
`, bulkDir], { cwd: SERVER });

  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  const waitIdle = async () => {
    for (let i = 0; i < 80; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };

  // 先在单文件夹状态下验证：1）顶层搜索清除回到 /?view=folders；2）大图点根目录文件夹不带冗余 folder=1
  await home();
  await page.goto(`${address.url}/?view=folders`);
  await page.locator(".folder-grid button", { hasText: "trip" }).waitFor();
  const box = page.getByLabel("搜索照片");
  await box.fill("2022");
  await box.press("Enter");
  await page.waitForURL(u => u.pathname === "/search" && u.searchParams.get("view") === "folders");
  await page.getByRole("button", { name: "清除" }).click();
  await page.waitForURL(u => u.pathname === "/" && u.searchParams.get("view") === "folders" && !u.searchParams.has("folder"));

  const rootPhoto = (await req("/api/v1/photos?dir=&include_subfolders=false&limit=1")).body.photos[0];
  await page.goto(`${address.url}/?photo=${rootPhoto.id}`);
  await page.locator('.details button[title="在文件夹里查看"]').click();
  await page.waitForURL(u => u.pathname === "/" && u.searchParams.get("view") === "folders" && !u.searchParams.has("folder"));
  assert.equal(await page.getByLabel("搜索照片").getAttribute("placeholder"), "搜人名、地点、年份、相机或文件名");

  let bulkId = null;
  try {
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: bulkDir, name: "大目录测试" }) });
    assert.equal(added.status, 201);
    bulkId = added.body.id;
    await waitIdle();

    // 在 many-dirs 下补齐 130 个子目录（复用缩略图），测试滚动展开、/scan 轮询、后退恢复与手机多宽度不裁切
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from pinejay import config, store
s = store.Store(config.Config(Path(sys.argv[1])))
fid = int(sys.argv[2])
cid = s.conn.execute("SELECT content_id FROM photos WHERE folder_id=? AND dir='many-dirs/d_000' LIMIT 1", (fid,)).fetchone()[0]
with s.tx() as c:
    for i in range(1, 130):
        d = f"many-dirs/d_{i:03d}"
        pid = c.execute(
            "INSERT INTO photos(folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src) "
            "VALUES(?, ?, 'p', ?, 'jpg', 0, '2024-08-03T10:00:00', '2024-08-03T10:00:00', 'camera')",
            (fid, d, cid)).lastrowid
        c.execute(
            "INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) "
            "VALUES(?, ?, ?, 'p.jpg', 'jpg', 'jpeg', 100, 1, ?, ?, 'primary')",
            (fid, f"{d}/p.jpg", d, cid, pid))
s.close()
`, join(dir, "data"), String(bulkId)], { cwd: SERVER });

    // 1）有筛选条件时：父目录和多文件夹顶层都隐藏子文件夹，直接显示含更深层的匹配照片，路径条保留；清除筛选回归卡片
    await page.goto(`${address.url}/?view=folders&folder=${bulkId}&dir=parent`);
    await page.locator(".folder-grid button", { hasText: "deep" }).waitFor();
    await page.getByRole("button", { name: "筛选" }).click();
    await page.getByLabel("只看有 RAW 的").click();
    await page.keyboard.press("Escape");
    await page.locator(".tile img").first().waitFor();
    assert.equal(await page.locator(".folder-grid").count(), 0);
    assert.equal(await page.locator(".folder-path", { hasText: "parent" }).count(), 1);
    assert.equal(await page.locator(".empty").count(), 0);
    assert.equal(await page.locator(".tile").count(), 1);
    // 多文件夹最上层开筛选也直接显示全部照片文件夹里的 RAW
    await page.locator(".folder-path button", { hasText: "全部文件夹" }).click();
    await page.locator(".tile img").first().waitFor();
    assert.equal(await page.locator(".folder-grid").count(), 0);
    assert.equal(await page.locator(".folder-path", { hasText: "全部文件夹" }).count(), 1);
    // 清除筛选后回到文件夹卡片
    await page.getByRole("button", { name: /筛选/ }).click();
    await page.getByRole("button", { name: "全部清除" }).click();
    await page.keyboard.press("Escape");
    await page.locator(".folder-grid button", { hasText: "大目录测试" }).waitFor();

    // 2）130 个子目录滚动展开 + /scan 轮询不弹回 + 点进子目录再后退恢复展开数量和滚动位置 + 看大图期间轮询不跳偏
    let childrenFetches = 0;
    const onReq = r => { if (new URL(r.url()).pathname === `/api/v1/folders/${bulkId}/children`) childrenFetches++; };
    page.on("request", onReq);
    try {
      await page.goto(`${address.url}/?view=folders&folder=${bulkId}&dir=many-dirs`);
      await page.locator(".folder-grid li").nth(79).waitFor();
      assert.equal(await page.locator(".folder-grid li").count(), 80);
      await page.evaluate(() => { const sc = document.querySelector("[data-scroll]"); sc.scrollTop = sc.scrollHeight; });
      await page.locator(".folder-grid li").nth(129).waitFor();
      assert.equal(await page.locator(".folder-grid li").count(), 130);
      await page.waitForTimeout(200);
      const beforePollFetches = childrenFetches;
      const savedTop = await page.evaluate(() => { const sc = document.querySelector("[data-scroll]"); sc.scrollTop = 2200; return sc.scrollTop; });
      await page.waitForTimeout(180);
      // 触发一次 visibilitychange 立即轮询 /api/v1/scan，不应重拉 children 或收起卡片
      const scanResp = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/scan");
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      assert.equal((await scanResp).status(), 200);
      await page.waitForTimeout(250);
      assert.equal(childrenFetches, beforePollFetches, "空闲 /scan 轮询不应重复请求 children");
      assert.equal(await page.locator(".folder-grid li").count(), 130, "轮询后已展开的 130 个子目录被重置了");
      const afterPollTop = await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
      assert.ok(Math.abs(afterPollTop - savedTop) <= 4, `轮询后滚动位置跳偏：${savedTop} -> ${afterPollTop}`);

      // 点进深处子目录（前进回顶部），再后退恢复 130 个子目录和滚动位置
      const d100 = page.locator(".folder-grid button", { hasText: "d_100" });
      await d100.scrollIntoViewIfNeeded();
      const beforeClickTop = await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
      assert.ok(beforeClickTop > 2000, `d_100 应在深处（实际 scrollTop=${beforeClickTop}）`);
      await d100.click();
      await page.waitForURL(u => u.searchParams.get("dir") === "many-dirs/d_100");
      await page.locator(".tile img").first().waitFor();
      assert.equal(await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop), 0);
      await page.goBack();
      await page.waitForURL(u => u.searchParams.get("dir") === "many-dirs");
      await page.locator(".folder-grid li").nth(129).waitFor();
      await page.waitForFunction(want => Math.abs(document.querySelector("[data-scroll]").scrollTop - want) <= 24, beforeClickTop);
      assert.equal(await page.locator(".folder-grid li").count(), 130);

      // 滚到底部点开直属照片大图，看大图期间触发 /scan 轮询，按 Esc 关掉大图后 130 个子目录和位置都不跳回
      await page.locator(".wall").waitFor();
      const bottomTop = await page.evaluate(() => { const sc = document.querySelector("[data-scroll]"); sc.scrollTop = sc.scrollHeight; return sc.scrollTop; });
      await page.locator(".tile .open").first().click();
      await page.locator(".viewer").waitFor();
      const scanWhileViewer = page.waitForResponse(r => new URL(r.url()).pathname === "/api/v1/scan");
      await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
      assert.equal((await scanWhileViewer).status(), 200);
      await page.waitForTimeout(200);
      await page.keyboard.press("Escape");
      await page.locator(".viewer").waitFor({ state: "detached" });
      assert.equal(await page.locator(".folder-grid li").count(), 130);
      const afterViewerTop = await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
      assert.ok(Math.abs(afterViewerTop - bottomTop) <= 10, `关闭大图后滚动位置跳偏：${bottomTop} -> ${afterViewerTop}`);
    } finally {
      page.off("request", onReq);
    }

    // 3）全站通用后退恢复：时间线滚到中段点开大图 -> 跳文件夹 -> 后退关闭大图回到原时间线位置
    await home();
    await page.evaluate(() => { const sc = document.querySelector("[data-scroll]"); sc.scrollTop = Math.min(900, sc.scrollHeight - sc.clientHeight); });
    await page.waitForTimeout(200);
    // 选当前视口内可见的照片卡片点击，避免 Playwright 为点击视口外首张而滚回顶部
    const visiblePhotoId = await page.evaluate(() => {
      const sc = document.querySelector("[data-scroll]").getBoundingClientRect();
      for (const el of document.querySelectorAll(".tile[data-id]")) {
        const r = el.getBoundingClientRect();
        if (r.top >= sc.top && r.bottom <= sc.bottom) return el.dataset.id;
      }
      return null;
    });
    assert.ok(visiblePhotoId, "滚动后视口内应有可见照片");
    const tlTop = await page.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
    assert.ok(tlTop >= 300, `时间线应已滚动到中段（实际 scrollTop=${tlTop}）`);
    await page.locator(`.tile[data-id="${visiblePhotoId}"] .open`).click();
    await page.locator('.details button[title="在文件夹里查看"]').click();
    await page.waitForURL(u => u.searchParams.get("view") === "folders");
    await page.waitForTimeout(100);
    await page.goBack();
    await page.locator(".viewer").waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".viewer").waitFor({ state: "detached" });
    await page.waitForFunction(want => Math.abs(document.querySelector("[data-scroll]").scrollTop - want) <= 30, tlTop, { timeout: 6000 }).catch(async err => {
      const diag = await page.evaluate(() => {
        const sc = document.querySelector("[data-scroll]");
        return { scrollTop: sc?.scrollTop, scrollHeight: sc?.scrollHeight, clientHeight: sc?.clientHeight, state: history.state, href: location.href, look: document.documentElement.dataset.look };
      });
      throw new Error(`时间线后退未恢复到 ${tlTop}: ${JSON.stringify(diag)} (${err.message})`);
    });

    // 4）手机宽度 320 / 390 / 430 × 两套主题：每张文件夹卡片右缘都不超出屏幕，无横向溢出，切换按钮贴右
    for (const width of [320, 390, 430]) {
      const mobile = await browser.newContext({ viewport: { width, height: 800 }, locale: "zh-CN", storageState: await page.context().storageState() });
      const mp = await mobile.newPage();
      try {
        for (const look of LOOKS) {
          await mp.goto(`${address.url}/settings`);
          await mp.getByRole("button", { name: LOOK_NAMES[look] }).click();
          await mp.waitForFunction(v => document.documentElement.dataset.look === v, look);
          await mp.goto(`${address.url}/?view=folders&folder=${bulkId}&dir=many-dirs`);
          await mp.locator(".folder-grid li").nth(15).waitFor();
          await mp.waitForTimeout(120);
          const check = await mp.evaluate(w => {
            const sc = document.querySelector("[data-scroll]");
            const cards = [...document.querySelectorAll(".folder-grid > li")].slice(0, 20).map(el => el.getBoundingClientRect());
            const maxRight = Math.max(...cards.map(r => r.right));
            const minLeft = Math.min(...cards.map(r => r.left));
            const end = document.querySelector(".title-end").getBoundingClientRect();
            return { docOverflow: document.documentElement.scrollWidth - w, scOverflow: sc.scrollWidth - sc.clientWidth, maxRight, minLeft, endRight: end.right };
          }, width);
          assert.ok(check.docOverflow <= 0 && check.scOverflow <= 0, `${look} ${width}px 横向溢出：${JSON.stringify(check)}`);
          assert.ok(check.minLeft >= 0 && check.maxRight <= width + 0.5, `${look} ${width}px 文件夹卡片右列被裁切：${JSON.stringify(check)}`);
          assert.ok(check.endRight >= width - 24, `${look} ${width}px 标题栏切换按钮未靠右对齐：${JSON.stringify(check)}`);
        }
      } finally {
        await mobile.close();
      }
    }
  } finally {
    if (bulkId !== null) await req(`/api/v1/folders/${bulkId}`, { method: "DELETE" });
    rmSync(bulkDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("时间线后退按照片墙锚点恢复：两套主题、1280 与 390 宽、三档深度回来仍在同一行且误差不超过 50 像素", async () => {
  const tallDir = join(dir, "anchor-restore");
  execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "seed_tall.jpg", seed=950, taken="2025-12-01T10:00:00", size=(160, 240))
make_photo(root / "seed_wide.jpg", seed=951, taken="2025-11-01T10:00:00", size=(360, 160))
`, tallDir], { cwd: SERVER });

  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  const waitIdle = async () => {
    for (let i = 0; i < 80; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };

  let fid = null;
  try {
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: tallDir, name: "锚点恢复测试" }) });
    assert.equal(added.status, 201);
    fid = added.body.id;
    await waitIdle();

    // 构造 18 个月：奇数月 24 张竖图分散在 24 天（远高于估算），偶数月 24 张宽图挤在 1 天（明显低于估算）
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from pinejay import config, store
s = store.Store(config.Config(Path(sys.argv[1])))
fid = int(sys.argv[2])
tall_cid = s.conn.execute("SELECT content_id FROM photos WHERE folder_id=? AND stem='seed_tall'", (fid,)).fetchone()[0]
wide_cid = s.conn.execute("SELECT content_id FROM photos WHERE folder_id=? AND stem='seed_wide'", (fid,)).fetchone()[0]
with s.tx() as c:
    for m in range(18):
        year = 2025 - (m // 12)
        month = 12 - (m % 12)
        spread = (m % 2 == 1)
        cid = tall_cid if spread else wide_cid
        for i in range(24):
            day = (i + 1) if spread else 15
            taken = f"{year}-{month:02d}-{day:02d}T10:{i:02d}:00"
            stem = f"m{m:02d}_{i:02d}"
            pid = c.execute(
                "INSERT INTO photos(folder_id, dir, stem, content_id, formats, has_raw, added_at, taken_at, taken_src) "
                "VALUES(?, '', ?, ?, 'jpg', 0, ?, ?, 'camera')",
                (fid, stem, cid, taken, taken)).lastrowid
            c.execute(
                "INSERT INTO files(folder_id, rel_path, dir, name, ext, kind, size, mtime, content_id, photo_id, role) "
                "VALUES(?, ?, '', ?, 'jpg', 'jpeg', 100, 1, ?, ?, 'primary')",
                (fid, f"{stem}.jpg", f"{stem}.jpg", cid, pid))
s.close()
`, join(dir, "data"), String(fid)], { cwd: SERVER });

    const firstRow = p => p.evaluate(() => {
      const sc = document.querySelector("[data-scroll]");
      const sr = sc.getBoundingClientRect();
      const tiles = [...document.querySelectorAll(".tile[data-id]")].map(el => {
        const r = el.getBoundingClientRect();
        return { id: el.dataset.id, top: r.top - sr.top, bottom: r.bottom - sr.top };
      }).filter(t => t.bottom > 1 && t.top < sr.height).sort((a, b) => a.top - b.top);
      const first = tiles[0] ?? null;
      const rowIds = first ? tiles.filter(t => Math.abs(t.top - first.top) < 8).map(t => t.id) : [];
      return { scrollTop: Math.round(sc.scrollTop), scrollHeight: sc.scrollHeight, firstTop: first ? Math.round(first.top) : null, rowIds };
    });

    let maxHeightDrift = 0;
    const storageState = await page.context().storageState();
    for (const [look, width] of [["wing", 1280], ["tabs", 1280], ["calendar", 1280], ["wing", 390], ["tabs", 390], ["calendar", 390]]) {
      const ctx = await browser.newContext({ viewport: { width, height: 800 }, locale: "zh-CN", storageState });
      await ctx.addInitScript(l => localStorage.setItem("look", l), look);
      const p = await ctx.newPage();
      const pageErrors = [];
      p.on("pageerror", e => pageErrors.push(e.message));
      try {
        for (const ratio of [0.18, 0.5, 0.8]) {
          await p.goto(`${address.url}/`);
          await p.locator(".tile img").first().waitFor();
          await p.waitForTimeout(200);
          const initH = await p.evaluate(() => document.querySelector("[data-scroll]").scrollHeight);
          await p.evaluate(r => {
            const sc = document.querySelector("[data-scroll]");
            sc.scrollTop = Math.round((sc.scrollHeight - sc.clientHeight) * r);
          }, ratio);
          await p.waitForTimeout(450);
          const before = await firstRow(p);
          assert.ok(before.scrollTop >= 800, `${look} ${width} r=${ratio} 未滚动到足够深度：${before.scrollTop}`);
          assert.ok(before.rowIds.length > 0, `${look} ${width} r=${ratio} 离开前屏幕首行应有照片`);
          maxHeightDrift = Math.max(maxHeightDrift, Math.abs(before.scrollHeight - initH));

          // 前往相册页再后退，验证后退不会归零且回到离开时的同一行照片，且手机恢复位置时正常加载图片（不误判为飞快掠过）
          await p.evaluate(() => [...document.querySelectorAll("a")].find(a => a.getAttribute("href") === "/albums").click());
          await p.waitForURL(u => u.pathname === "/albums");
          await p.waitForTimeout(250);
          await p.goBack();
          await p.waitForURL(u => u.pathname === "/");
          await p.locator(".tile[data-id]").first().waitFor();
          await p.waitForTimeout(500);
          const after = await firstRow(p);
          const sameRow = before.rowIds.some(id => after.rowIds.includes(id));
          const dy = before.firstTop != null && after.firstTop != null ? Math.abs(after.firstTop - before.firstTop) : 9999;
          assert.ok(after.scrollTop > 0, `${look} ${width} r=${ratio} 后退归零：${JSON.stringify({ before, after })}`);
          assert.ok(sameRow && dy <= 50, `${look} ${width} r=${ratio} 后退首行错位或超 50px：${JSON.stringify({ before, after, dy })}`);
          const visibleLoaded = await p.evaluate(() => {
            const box = document.querySelector("[data-scroll]").getBoundingClientRect();
            const imgs = [...document.querySelectorAll(".tile")].filter(el => {
              const r = el.getBoundingClientRect();
              return r.bottom > box.top && r.top < box.bottom;
            }).map(el => el.querySelector("img"));
            return imgs.length > 0 && imgs.every(img => img && img.complete && img.naturalWidth > 0);
          });
          assert.ok(visibleLoaded, `${look} ${width} r=${ratio} 后退恢复位置后可视区图片未正常加载`);
        }
        assert.deepEqual(pageErrors, []);
      } finally {
        await ctx.close();
      }
    }
    assert.ok(maxHeightDrift > 200, `模拟月份真实高度应明显偏离估算高度，实际最大差值=${maxHeightDrift}`);
  } finally {
    if (fid !== null) await req(`/api/v1/folders/${fid}`, { method: "DELETE" });
    rmSync(tallDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("待修清单：大图与多选自动建待修相册、相册页置顶标图标、移出改名删除自动清空且手机双主题无溢出（真服务端）", async () => {
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  // 先建一个普通相册，验证待修相册在相册页会排在它前面
  await home();
  const earlier = (await req("/api/v1/albums", { method: "POST", body: JSON.stringify({ title: "更早的普通相册" }) })).body;
  let todoId = null;
  try {
    assert.equal((await req("/api/v1/library")).body.todo_album_id, null);

    // 1）看大图点击“加入待修”：第一次用自动建“待修”相册并指定 todo_album_id，不弹窗，星标不受影响
    await page.locator(".tile .open").first().click();
    await page.locator(".viewer").waitFor();
    const addBtn = page.getByRole("button", { name: "加入待修" });
    await addBtn.waitFor();
    await addBtn.click();
    await page.getByRole("button", { name: "移出待修" }).waitFor();
    assert.equal(await page.getByRole("button", { name: "移出待修" }).getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator(".viewer").getByRole("button", { name: "加星标" }).getAttribute("aria-pressed"), "false");
    todoId = (await req("/api/v1/library")).body.todo_album_id;
    assert.ok(todoId > 0, "首次加入待修应自动创建并指定 todo_album_id");

    // 2）在大图里直接点“移出待修”再关大图
    await page.getByRole("button", { name: "移出待修" }).click();
    await page.getByRole("button", { name: "加入待修" }).waitFor();
    await page.keyboard.press("Escape");
    await page.locator(".viewer").waitFor({ state: "detached" });

    // 3）多选工具条批量“加入待修”2 张照片
    await page.locator(".tile .pick").nth(0).click();
    await page.locator(".tile .pick").nth(1).click();
    await page.locator(".bar").getByRole("button", { name: "加入待修" }).click();
    await page.locator(".bar").waitFor({ state: "detached" });

    // 4）相册页：“待修”排在最前（在更早的普通相册之前）并用小图标标出
    const albumList = page.locator("ul.albums:not(.trips):not(.trip-cards)");
    await page.locator('nav a[href="/albums"]').click();
    await albumList.locator("> li").first().waitFor();
    const firstAlbum = albumList.locator("> li").first();
    assert.equal(await firstAlbum.getAttribute("data-todo"), "true");
    assert.ok((await firstAlbum.textContent()).includes("待修"));
    assert.ok((await firstAlbum.textContent()).includes("2 张"));
    assert.equal(await firstAlbum.locator("svg").count() >= 1, true);

    // 5）手机宽度（390px）× 两套主题：相册页、待修相册多选工具条、大图顶栏均无横向溢出
    const storageState = await page.context().storageState();
    for (const look of LOOKS) {
      const mctx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState });
      await mctx.addInitScript(l => localStorage.setItem("look", l), look);
      const mp = await mctx.newPage();
      try {
        await mp.goto(`${address.url}/albums`);
        await mp.locator('.albums > li[data-todo="true"]').waitFor();
        assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${look} 手机相册页横向溢出`);
        await mp.locator('.albums > li[data-todo="true"] button').click();
        await mp.locator(".tile .pick").first().waitFor();
        await mp.locator(".tile .pick").first().click();
        await mp.locator(".bar").getByRole("button", { name: "移出待修" }).waitFor();
        assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${look} 手机多选条横向溢出`);
        await mp.locator(".bar").getByRole("button", { name: "取消选择" }).click();
        await mp.locator(".tile .open").first().click();
        await mp.locator(".viewer").waitFor();
        await mp.getByRole("button", { name: "移出待修" }).waitFor();
        assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${look} 手机大图横向溢出`);
      } finally {
        await mctx.close();
      }
    }

    // 6）进入待修相册：多选移出 1 张、改名（仍排第一带图标）、删除相册（todo_album_id 自动变 null）
    await firstAlbum.locator("button").click();
    await page.locator(".tile .pick").first().waitFor();
    await page.locator(".tile .pick").first().click();
    await page.locator(".bar").getByRole("button", { name: "移出待修" }).click();
    await page.waitForFunction(() => document.querySelectorAll(".tile").length === 1);

    await page.getByRole("button", { name: "改名" }).click();
    const nameInput = page.getByRole("dialog").getByLabel("相册名称");
    await nameInput.fill("本周精修");
    await page.getByRole("dialog").getByRole("button", { name: "保存" }).click();
    await page.locator("h1", { hasText: "本周精修" }).waitFor();

    await page.locator('nav a[href="/albums"]').click();
    await albumList.locator('> li[data-todo="true"]').waitFor();
    assert.ok((await albumList.locator("> li").first().textContent()).includes("本周精修"));

    await albumList.locator('> li[data-todo="true"] button').click();
    await page.getByRole("button", { name: "删除相册" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "删除相册" }).click();
    await page.waitForURL(u => u.pathname === "/albums");
    assert.equal((await req("/api/v1/library")).body.todo_album_id, null);
    todoId = null;
  } finally {
    if (todoId) await req(`/api/v1/albums/${todoId}`, { method: "DELETE" });
    await req(`/api/v1/albums/${earlier.id}`, { method: "DELETE" });
  }
  assert.deepEqual(errors, []);
});

// 在 DOM 内截住链接，不把测试链接交给操作系统。
async function rawlabPage(context, mobile = false) {
  const p = await context.newPage();
  await p.addInitScript(phone => {
    Object.defineProperty(navigator, "platform", { value: phone ? "iPhone" : "MacIntel" });
    window.links = [];
    const click = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function () {
      if (this.protocol === "rawlab:") window.links.push(this.href);
      else click.call(this);
    };
  }, mobile);
  return p;
}

async function checkRawlab(context, url) {
  const p = await rawlabPage(context);
  const edit = p.getByRole("button", { name: "用 RawLab 修" });
  await p.goto(url);
  await p.locator(".tile .open").first().click();
  await p.locator(".viewer button[aria-label='加入待修']:enabled").waitFor();
  assert.equal(await edit.count(), 0);
  const lib = await (await context.request.get(url + "/api/v1/library")).json();
  assert.equal(lib.rawlab_connected, false);
  const login = await context.request.post(url + "/api/v1/session", { data: { password: "owner-pass-1234", device: "RawLab Mac" } });
  assert.equal(login.status(), 201);
  await p.reload();
  await edit.click();
  await p.getByText(/没有打开？/).waitFor({ timeout: 5000 });
  await p.keyboard.press("r");
  const id = new URL(p.url()).searchParams.get("photo");
  const prefix = `rawlab://pinejay/open?library=${lib.library_id}&photos=`;
  assert.deepEqual(await p.evaluate(() => window.links), [prefix + id, prefix + id]);
  const detail = await (await context.request.get(url + "/api/v1/photos/" + id)).json();
  const endpoint = url + "/api/v1/edits/" + detail.file.fingerprint;
  const headers = { Authorization: "Bearer " + (await login.json()).token };
  const saved = await context.request.put(endpoint, { headers, data: { expected_version: 0, state: { exposure: 1 } } });
  assert.equal(saved.status(), 200);
  const jpeg = execFileSync("uv", ["run", "python", "-c",
    "import sys; from PIL import Image; Image.new('RGB', (400, 400), (35, 190, 90)).save(sys.stdout.buffer, 'JPEG')"], { cwd: SERVER });
  const uploaded = await context.request.put(endpoint + "/render?version=1&full=true", { data: jpeg, headers: { ...headers, "Content-Type": "image/jpeg" } });
  assert.equal(uploaded.status(), 200);
  const refreshed = p.waitForResponse(r => r.url().endsWith("/photos/" + id));
  await p.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  assert.ok((await refreshed).ok());
  await p.locator('.stage > img[src*="view=edited"]').waitFor();
  await p.close();
  assert.equal((await context.request.delete(endpoint + "?expected_version=1", { headers })).status(), 200);

  const dir = process.env.RAWLAB_SHOT;
  for (const look of LOOKS) for (const theme of ["light", "dark"]) {
    if (!dir && (look !== "tabs" || theme !== "light")) continue;
    for (const phone of [false, true]) {
      const tab = await rawlabPage(context, phone);
      try {
        if (phone) await tab.setViewportSize({ width: 390, height: 844 });
        await tab.addInitScript(([l, t]) => { localStorage.look = l; localStorage.theme = t; }, [look, theme]);
        await tab.goto(url);
        await tab.locator(".tile .open").first().click();
        await tab.locator(".viewer button[aria-label='加入待修']:enabled").waitFor();
        const button = tab.getByRole("button", { name: "用 RawLab 修" });
        if (!phone) await button.waitFor();
        assert.equal(await button.count(), phone ? 0 : 1);
        const suffix = `${look}-${theme}-${phone ? "phone" : "mac"}.png`;
        if (dir) await tab.screenshot({ path: join(dir, "viewer-" + suffix) });
        await tab.keyboard.press("Escape");
        await tab.locator(".viewer").waitFor({ state: "detached" });
        const ids = [];
        for (const i of [1, 0]) {
          const tile = tab.locator(".tile").nth(i);
          ids.push(await tile.getAttribute("data-id"));
          await tile.hover();
          await tile.locator(".pick").click();
        }
        await tab.locator(".bar").waitFor();
        assert.equal(await button.count(), phone ? 0 : 1);
        if (!phone) {
          await button.click();
          assert.deepEqual(await tab.evaluate(() => window.links), [prefix + ids.join(",")]);
        }
        assert.ok(await tab.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        if (dir) await tab.screenshot({ path: join(dir, "bar-" + suffix) });
      } finally { await tab.close(); }
    }
  }
}

test("视频收进图库：格子有时长、点开按需播放、翻走即停、不可播提示、照片/视频筛选与双主题深浅桌面手机截图", async () => {
  const vDir = mkdtempSync(join(tmpdir(), "pinejay-video-e2e-"));
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { credentials: "same-origin", headers: opt?.body ? { "Content-Type": "application/json" } : {}, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);
  const waitIdle = async () => {
    for (let i = 0; i < 120; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && !s.video?.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };
  let folderId = null;
  try {
    // 合成：1 张照片 + 2 个自动可播 MP4 + 1 个超大尺寸 H.264 MP4（不可自动播但可直接播原片）+ 1 个 AVI（不可播）
    execFileSync("uv", ["run", "python", "-c", `
import subprocess, sys
from pathlib import Path
from pinejay import video
from tests.conftest import make_photo

t = video.find_tools()
assert t.status == "ready", "需要本机 ffmpeg"
root = Path(sys.argv[1])
make_photo(root / "2025-05-01_pic.jpg", seed=7, taken="2025-05-01T10:00:00", size=(320, 240))
def synth(name, color, ts=None, size="320x180", avi=False):
    cmd = [t.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=24:d=2.0"]
    if avi:
        cmd += ["-c:v", "mpeg4", str(root / name)]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2.0", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"]
        cmd += ["-metadata", f"creation_time={ts}", "-metadata", "make=ACME", "-metadata", "model=V1", "-movflags", "use_metadata_tags", str(root / name)]
    subprocess.run(cmd, check=True)
synth("20250501_110000.mp4", "orange", "2025-05-01T03:00:00Z")
synth("20250501_120000.mp4", "white", "2025-05-01T04:00:00Z")
synth("20250501_130000.mp4", "teal", "2025-05-01T05:00:00Z", size="2048x1152")
synth("20250501_140000.avi", "purple", avi=True)
`, vDir], { cwd: SERVER });

    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: vDir, name: "视频测试" }) });
    assert.equal(added.status, 201, JSON.stringify(added));
    folderId = added.body.id;
    await waitIdle();

    const mixed = await rawlabPage(page.context());
    try {
      const lib = (await req("/api/v1/library")).body;
      await mixed.route("**/api/v1/library", r => r.fulfill({ json: { ...lib, rawlab_connected: true } }));
      const url = `${address.url}/?from=2025-05-01&to=2025-05-01`;
      await mixed.goto(url);
      const button = mixed.getByRole("button", { name: "用 RawLab 修" });
      await mixed.locator(".tile:not(:has(.dur)) .open").first().click();
      await mixed.locator(".viewer button[aria-label='加入待修']:enabled").waitFor();
      assert.equal(await button.count(), 0, "桌面版不显示入口");
      await mixed.route("**/api/v1/session", r => r.fulfill({ json: { authenticated: true, role: "owner", mode: "password" } }));
      await mixed.goto(url);
      const video = mixed.locator(".tile:has(.dur)").first();
      await video.locator(".open").click();
      await mixed.locator(".viewer button[aria-label='加入待修']:enabled").waitFor();
      assert.equal(await button.count(), 0);
      await mixed.keyboard.press("Escape");
      await mixed.locator(".viewer").waitFor({ state: "detached" });
      await video.hover();
      await video.locator(".pick").click();
      await mixed.locator(".bar").waitFor();
      assert.equal(await button.count(), 0);
      const still = mixed.locator(".tile:not(:has(.dur))").first();
      await still.hover();
      await still.locator(".pick").click();
      await button.click();
      assert.deepEqual(await mixed.evaluate(() => window.links), [`rawlab://pinejay/open?library=${lib.library_id}&photos=${await still.getAttribute("data-id")}`]);
    } finally { await mixed.close(); }

    // 1. 筛选“视频”：标题显示“4 项”，只列出 4 条视频，格子右下角有时长角标
    await home();
    await page.getByRole("button", { name: /^筛选/ }).click();
    await page.getByRole("radio", { name: "视频" }).click();
    await page.locator(".title", { hasText: "4 项" }).waitFor();
    await page.locator(".tile .many.dur").nth(3).waitFor();
    assert.equal(await page.locator(".tile").count(), 4);
    assert.equal(await page.locator(".tile .many.dur").first().innerText(), "0:02");

    // 2. 筛选“照片”：标题显示“张”，无视频时长角标
    await page.getByRole("radio", { name: "照片" }).click();
    await page.locator(".title", { hasText: "张" }).waitFor();
    assert.equal(await page.locator(".tile .many.dur").count(), 0);

    // 3. 切回“视频”，测 AVI 直接不可播、MP4 原片点播及解码失败降级、自动可播视频按需加载/空格暂停/翻走即停
    await page.getByRole("radio", { name: "视频" }).click();
    await page.locator(".title", { hasText: "4 项" }).waitFor();
    await page.keyboard.press("Escape"); // 关筛选浮层

    const videoReqs = [];
    const onReq = r => { if (r.url().includes("/video")) videoReqs.push(r.url()); };
    page.on("request", onReq);
    try {
      // 最新的 14:00 是 AVI：直接显示不可播提示，没有播放按钮，不请求 /video
      await page.locator(".tile .open").first().click();
      await page.locator(".vnotice", { hasText: "这个视频太大或格式特殊，浏览器放不了，可以下载原文件" }).waitFor();
      assert.equal(await page.locator(".vplay").count(), 0);
      assert.equal(await page.locator("video.vplayer").count(), 0);
      assert.equal(videoReqs.length, 0);

      // 翻到下一条（13:00 超大分辨率 MP4 原片）：显示封面、播放按钮和“播放原片，XX KB”，不请求 /video
      await page.keyboard.press("ArrowRight");
      await page.locator(".vplay").waitFor();
      const hintText = await page.locator(".vplay-hint").innerText();
      assert.match(hintText, /^播放原片，\d/);
      const origTitle = await page.locator(".vplay").getAttribute("title");
      assert.ok(origTitle?.includes("空格"), `中文播放按钮提示应含“空格”：${origTitle}`);
      assert.equal(await page.locator("video.vplayer").count(), 0);
      assert.equal(videoReqs.length, 0);

      // 点播放后通过 source=original 直接播放原片
      await page.locator(".vplay").click();
      await page.locator("video.vplayer").waitFor();
      await page.waitForFunction(() => {
        const v = document.querySelector("video.vplayer");
        return !!v && v.readyState >= 2;
      });
      assert.ok(videoReqs.some(u => u.includes("source=original")), `点原片播放应请求 source=original：${videoReqs}`);

      // 翻走再回来，模拟原片放不出来（浏览器触发 error）：应换成不可播提示且不再显示播放按钮
      await page.keyboard.press("ArrowRight");
      await page.locator(".vplay").waitFor();
      const failOnce = route => route.fulfill({ status: 415, contentType: "text/plain", body: "unsupported" });
      await page.route("**/video?*source=original*", failOnce);
      try {
        await page.keyboard.press("ArrowLeft");
        await page.locator(".vplay-hint").waitFor();
        await page.locator(".vplay").click();
        await page.locator(".vnotice", { hasText: "这个视频太大或格式特殊，浏览器放不了，可以下载原文件" }).waitFor();
        assert.equal(await page.locator(".vplay").count(), 0);
      } finally {
        await page.unroute("**/video?*source=original*", failOnce);
      }

      // 翻到下一条（12:00 浅色自动可播视频）：先显示封面和播放按钮，无“播放原片”小字，仍不请求新的 /video
      const beforeAutoReqs = videoReqs.length;
      await page.keyboard.press("ArrowRight");
      await page.locator(".vplay").waitFor();
      assert.equal(await page.locator(".vplay-hint").count(), 0);
      assert.equal(await page.locator("video.vplayer").count(), 0);
      assert.equal(videoReqs.length, beforeAutoReqs);

      // 打开信息栏确认显示时长、尺寸、帧率、编码
      if (await page.locator(".details").count() === 0) await page.keyboard.press("i");
      await page.locator(".details", { hasText: "320 × 180" }).waitFor();
      await page.locator(".details", { hasText: "24 fps" }).waitFor();
      await page.locator(".details", { hasText: "H.264" }).waitFor();

      // 点播放按钮才开始请求并播放
      await page.locator(".vplay").click();
      await page.locator("video.vplayer").waitFor();
      await page.waitForFunction(() => {
        const v = document.querySelector("video.vplayer");
        return !!v && v.readyState >= 2;
      });
      assert.ok(videoReqs.some(u => u.endsWith("/video?part=0")), `点播放后应请求 /video?part=0：${videoReqs}`);

      // 空格暂停、再按空格继续
      const beforePaused = await page.locator("video.vplayer").evaluate(v => v.paused);
      await page.keyboard.press(" ");
      await page.waitForFunction(was => document.querySelector("video.vplayer")?.paused === !was, beforePaused);

      // 右键翻到下一条（11:00 彩色可播视频）：立刻停播并卸载 <video>
      await page.keyboard.press("ArrowRight");
      await page.locator(".vplay").waitFor();
      assert.equal(await page.locator("video.vplayer").count(), 0);

      // 关闭大图
      await page.keyboard.press("Escape");
      await page.locator(".viewer").waitFor({ state: "detached" });
    } finally {
      page.off("request", onReq);
    }

    // 3.5 英文界面核对筛选、原片小字与按钮提示文案
    const enCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "en-US", storageState: await page.context().storageState() });
    const enPage = await enCtx.newPage();
    try {
      await enPage.goto(`${address.url}/?from=2025-05-01&to=2025-05-01`);
      await enPage.getByRole("button", { name: /^Filter/ }).click();
      await enPage.getByRole("radio", { name: "Videos" }).click();
      await enPage.locator(".title", { hasText: "4 items" }).waitFor();
      await enPage.keyboard.press("Escape");
      await enPage.locator(".tile .open").nth(1).click(); // 13:00 原片 MP4
      await enPage.locator(".vplay-hint", { hasText: /^Play original, / }).waitFor();
      assert.match((await enPage.locator(".vplay").getAttribute("title")) ?? "", /^Play original, .*Space$/);
      await enPage.keyboard.press("ArrowRight"); // 12:00 自动可播 MP4
      assert.equal(await enPage.locator(".vplay").getAttribute("title"), "Play video  Space");
    } finally {
      await enCtx.close();
    }

    // 3.6 按文件夹看：有视频的文件夹显示“项”、封面可以是视频、视频时长角标可见、点开能播且不出现 RawLab 编辑元素
    await home();
    await page.getByRole("radio", { name: "文件夹" }).click();
    const vCard = page.locator(".folder-grid button", { hasText: "视频测试" });
    await vCard.waitFor();
    await vCard.locator(".meta", { hasText: "5 项" }).waitFor();
    await vCard.click();
    await page.locator(".title", { hasText: "5 项" }).waitFor();
    await page.locator(".tile .many.dur").nth(3).waitFor();
    assert.equal(await page.locator(".tile").count(), 5);
    await page.locator(".tile .open").nth(1).click(); // 20250501_110000.mp4（按文件名排在 2025-05-01_pic.jpg 之后）
    await page.locator(".vplay").waitFor();
    assert.equal(await page.locator(".details", { hasText: /RawLab/i }).count(), 0);
    await page.keyboard.press("Escape");
    await page.locator(".viewer").waitFor({ state: "detached" });

    // 3.7 验证：后台处理视频期间 running=false / video.running=true 时侧栏显示进度、设置页“现在检查新照片”可点且 last_finished.at 变化刷新文件夹；
    //          以及未读信息（pending）与读失败（failed）视频在中英文下的提示与无时长角标（vmark）
    await home();
    let scanTick = 0;
    let folderFetches = 0;
    const onFoldersReq = r => { if (r.url().endsWith("/api/v1/folders") && r.method() === "GET") folderFetches++; };
    page.on("request", onFoldersReq);
    const mockVideoScan = async route => {
      try {
        const resp = await route.fetch();
        const body = await resp.json();
        scanTick++;
        body.running = false;
        body.stage = null;
        body.video = { running: true, stage: "meta", started_at: "2025-05-01T12:00:00+08:00" };
        body.progress.meta = { done: 2, total: 5, failed: 0, enabled: true };
        body.last_finished = { at: `2025-05-01T12:00:0${Math.min(9, scanTick)}+08:00`, ok: true, stopped: false, added: 0, changed: 0, removed: 0 };
        await route.fulfill({ response: resp, json: body });
      } catch { /* 页面或上下文已关闭 */ }
    };
    await page.route("**/api/v1/scan", mockVideoScan);
    try {
      await page.goto(`${address.url}/settings`);
      await page.locator(".status", { hasText: "正在读拍摄信息" }).waitFor();
      await page.getByText("视频测试").waitFor();
      const scanBtn = page.getByRole("button", { name: "现在检查新照片" });
      await scanBtn.waitFor();
      assert.equal(await scanBtn.isDisabled(), false, "后台处理视频时“现在检查新照片”应可点击");
      const beforeReloads = folderFetches;
      await page.waitForTimeout(2300); // 下一次 2s 轮询 last_finished.at 推进，触发设置页自动刷新文件夹列表
      assert.ok(folderFetches > beforeReloads, `last_finished.at 变化后设置页应重拉文件夹列表（before=${beforeReloads}, after=${folderFetches}）`);
    } finally {
      await page.unroute("**/api/v1/scan", mockVideoScan);
      page.off("request", onFoldersReq);
    }

    // 验证 pending / failed 视频提示和无时长角标（中英文）
    for (const [locale, pendingText, failedText] of [
      ["zh-CN", "还在整理，稍后再试", "这个视频读不出来，可能已经损坏，可以下载原文件"],
      ["en-US", "Still organising, try again shortly", "This video cannot be read. The file may be damaged; you can download the original file."],
    ]) {
      const stCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale, storageState: await page.context().storageState() });
      const stPage = await stCtx.newPage();
      try {
        await stPage.route("**/api/v1/photos?*", async route => {
          try {
            const resp = await route.fetch();
            const body = await resp.json();
            const vids = (body.photos ?? []).filter(x => x.video);
            if (vids.length >= 2) {
              vids[0].video = { status: "pending", duration: null, width: null, height: null, fps: null, codec: null, hdr: null, playable: false, parts: [], original: null };
              vids[0].preview_url = null;
              vids[1].video = { status: "failed", duration: null, width: null, height: null, fps: null, codec: null, hdr: null, playable: false, parts: [], original: null };
              vids[1].preview_url = null;
            }
            await route.fulfill({ response: resp, json: body });
          } catch { /* 页面已关闭 */ }
        });
        await stPage.route("**/api/v1/photos/*", async route => {
          if (!/\/api\/v1\/photos\/\d+$/.test(route.request().url())) return route.continue();
          try {
            const resp = await route.fetch();
            const body = await resp.json();
            if (body.video) {
              const isFirst = body.taken?.at?.includes("14:00:00");
              body.video = { status: isFirst ? "pending" : "failed", duration: null, width: null, height: null, fps: null, codec: null, hdr: null, playable: false, parts: [], original: null };
              body.preview_url = null;
            }
            await route.fulfill({ response: resp, json: body });
          } catch { /* 页面已关闭 */ }
        });
        await stPage.goto(`${address.url}/?from=2025-05-01&to=2025-05-01&media=video`);
        await stPage.locator(".tile .many.vmark").nth(1).waitFor();
        assert.equal(await stPage.locator(".tile .many.vmark").count(), 2);
        await stPage.locator(".tile .open").first().click();
        await stPage.locator(".vnotice", { hasText: pendingText }).waitFor();
        assert.equal(await stPage.locator(".vplay").count(), 0);
        await stPage.keyboard.press("ArrowRight");
        await stPage.locator(".vnotice", { hasText: failedText }).waitFor();
        assert.equal(await stPage.locator(".vplay").count(), 0);
      } finally {
        await stPage.unrouteAll({ behavior: "ignoreErrors" });
        await stCtx.close();
      }
    }

    // 4. 按需拍双主题 × 深浅 × 电脑和手机宽度截图，并校验手机宽度无横向溢出
    if (process.env.VIDEO_SHOT) {
      const shotDir = process.env.VIDEO_SHOT;
      mkdirSync(shotDir, { recursive: true });
      const state = await page.context().storageState();
      for (const look of LOOKS) {
        for (const theme of ["light", "dark"]) {
          for (const [kind, vp] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 390, height: 844 }]]) {
            const ctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState: state });
            const p = await ctx.newPage();
            try {
              await p.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
              // 混放日（2025-05-01：1 张照片 + 4 条视频）
              await p.goto(`${address.url}/?from=2025-05-01&to=2025-05-01`);
              await p.locator(".tile .many.dur").first().waitFor();
              await p.waitForTimeout(250);
              const overflow = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
              assert.ok(overflow <= 0, `${look}-${theme}-${kind} 横向溢出 ${overflow}px`);
              await p.screenshot({ path: join(shotDir, `wall-${look}-${theme}-${kind}.png`) });
              // 打开视频大图：自动可播封面、原片点播封面、不可播提示
              await p.locator(".tile .open").nth(2).click(); // 12:00 白色封面自动可播
              await p.locator(".vplay").waitFor();
              await p.waitForTimeout(200);
              await p.screenshot({ path: join(shotDir, `viewer-play-${look}-${theme}-${kind}.png`) });
              await p.keyboard.press("ArrowLeft"); // 13:00 原片 MP4
              await p.locator(".vplay-hint").waitFor();
              await p.waitForTimeout(200);
              await p.screenshot({ path: join(shotDir, `viewer-original-${look}-${theme}-${kind}.png`) });
              await p.keyboard.press("ArrowLeft"); // 14:00 AVI 不可播
              await p.locator(".vnotice").waitFor();
              await p.waitForTimeout(200);
              await p.screenshot({ path: join(shotDir, `viewer-unplayable-${look}-${theme}-${kind}.png`) });
            } finally {
              await ctx.close();
            }
          }
        }
      }
      // 再拍一张筛选面板展开图
      await home();
      await page.getByRole("button", { name: /^筛选/ }).click();
      await page.getByRole("radio", { name: "视频" }).waitFor();
      await page.waitForTimeout(150);
      await page.screenshot({ path: join(shotDir, "filter-panel-tabs-light-desktop.png") });
      await page.keyboard.press("Escape");
    }
  } finally {
    if (folderId !== null) await req(`/api/v1/folders/${folderId}`, { method: "DELETE" });
    rmSync(vDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("小视频：选文件夹看估算、后台生成、点开能放、删掉回到只有封面，手机也走一遍（真服务端）", async () => {
  const sDir = mkdtempSync(join(tmpdir(), "pinejay-small-e2e-"));
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { credentials: "same-origin", headers: opt?.body ? { "Content-Type": "application/json" } : {}, ...opt });
    return { status: r.status, type: r.headers.get("content-type"), body: r.status === 204 || !r.headers.get("content-type")?.includes("json") ? null : await r.json().catch(() => null) };
  }, [path, init]);
  const until = async (check, what) => {
    for (let i = 0; i < 600; i++) { if (await check()) return; await page.waitForTimeout(100); }
    throw new Error(`${what}超时`);
  };
  let folderId = null;
  try {
    // 两个浏览器放不动的 HEVC 10 位视频 + 一个本来就能放的 H.264
    execFileSync("uv", ["run", "python", "-c", `
import subprocess, sys
from pathlib import Path
from pinejay import video
t = video.find_tools()
root = Path(sys.argv[1]) / "trip"
root.mkdir(parents=True)
def synth(name, color, size, codec):
    v = ["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error", "-tag:v", "hvc1"] if codec == "hevc" else ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    subprocess.run([t.ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=3,hue=h={color}", "-f", "lavfi", "-i", "sine=f=440:d=3",
                    *v, "-c:a", "aac", "-shortest", "-metadata", "creation_time=2025-06-0%sT03:00:00Z" % name[0], str(root / name)], check=True)
synth("1a.mp4", 0, "1920x1080", "hevc")
synth("2b.mp4", 120, "1280x720", "hevc")
synth("3ok.mp4", 240, "320x180", "h264")
`, sDir], { cwd: SERVER });
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: sDir, name: "小视频测试" }) });
    assert.equal(added.status, 201, JSON.stringify(added));
    folderId = added.body.id;
    await until(async () => { const s = (await req("/api/v1/scan")).body; return !s.running && !s.video?.running && s.last_finished; }, "扫描");

    // 1. 文件夹页 → “…” → 生成小视频：先看到多少个、多大，再看到实测的时间
    await page.goto(`${address.url}/?view=folders&folder=${folderId}&dir=trip`);
    await page.getByRole("button", { name: "trip 的更多操作" }).click();
    await page.getByRole("menuitem", { name: "生成能流畅播放的小视频" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByText("要生成 2 个视频，一共不到 1 分钟").waitFor();
    await dialog.getByText(/^大约占 \d/).waitFor();
    await dialog.getByText(/^按这台电脑的速度，大约要|^测不出这台电脑要多久/).waitFor({ timeout: 60000 });
    await dialog.getByRole("button", { name: "开始生成" }).click();
    await dialog.waitFor({ state: "detached" });
    await until(async () => (await req("/api/v1/small-videos")).body.folders[0]?.done === 2, "生成");

    // 2. 点开就能放：用的是生成好的 720p，支持分段读取
    await page.reload();
    await page.locator(".tile .open").first().click();
    await page.locator(".vplay").click();
    await page.locator("video.vplayer").waitFor();
    await page.waitForFunction(() => { const v = document.querySelector("video.vplayer"); return v && v.readyState >= 2 && v.videoHeight === 720; }, null, { timeout: 15000 });
    const src = await page.locator("video.vplayer").getAttribute("src");
    const ranged = await page.evaluate(async u => { const r = await fetch(u, { headers: { Range: "bytes=0-9" } }); return [r.status, r.headers.get("content-type")]; }, src);
    assert.deepEqual(ranged, [206, "video/mp4"]);
    await page.keyboard.press("Escape");

    // 3. 手机尺寸：设置里看到进度和占用，取消并删除
    const mobile = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState: await page.context().storageState() });
    const mp = await mobile.newPage();
    try {
      await mp.goto(`${address.url}/settings`);
      const sec = mp.locator("#set-small");
      await sec.getByText("已生成 2 / 2 个", { exact: false }).waitFor();
      await sec.getByText(/^小视频共占 \d/).waitFor();
      assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth - innerWidth) <= 0, "手机宽度横向溢出");
      await sec.getByRole("button", { name: "取消 小视频测试 / trip" }).click();
      await mp.getByRole("alertdialog").getByText("已生成的 2 个也会删掉").waitFor();
      await mp.getByRole("button", { name: "取消并删除" }).click();
      await sec.getByText("还没有选文件夹。").waitFor();
      // 手机上从文件夹页再选一次，能看到估算
      await mp.goto(`${address.url}/?view=folders&folder=${folderId}&dir=trip`);
      await mp.getByRole("button", { name: "trip 的更多操作" }).click();
      await mp.getByRole("menuitem", { name: "生成能流畅播放的小视频" }).click();
      await mp.getByRole("dialog").getByText("要生成 2 个视频", { exact: false }).waitFor();
      assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth - innerWidth) <= 0, "手机对话框横向溢出");
      await mp.getByRole("dialog").getByRole("button", { name: "取消" }).click();
    } finally { await mobile.close(); }

    // 4. 删掉以后回到只有封面，并告诉主人可以生成
    await page.goto(`${address.url}/?view=folders&folder=${folderId}&dir=trip`);
    await page.locator(".tile .open").first().click();
    await page.locator(".vnotice", { hasText: "可以在照片页的“文件夹”里给这个文件夹生成能流畅播放的小视频" }).waitFor();
    // MP4 原片仍可点“播放原片”，但不再是自动播放的小视频
    assert.match(await page.locator(".vplay-hint").innerText(), /^播放原片，\d/);
    assert.equal((await req(src)).status, 404);
    await page.keyboard.press("Escape");

    // 5. 按需拍截图：两套主题 × 深浅 × 电脑和手机（估算对话框、设置一节、大图提示）
    if (process.env.SMALL_SHOT) {
      const shotDir = process.env.SMALL_SHOT;
      mkdirSync(shotDir, { recursive: true });
      await req("/api/v1/small-videos/folders", { method: "POST", body: JSON.stringify({ folder_id: folderId, dir: "trip" }) });
      await req("/api/v1/settings", { method: "PATCH", body: JSON.stringify({ small_video_paused: true }) });
      const state = await page.context().storageState();
      for (const look of LOOKS) for (const theme of ["light", "dark"]) for (const [kind, vp] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 390, height: 844 }]]) {
        const ctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState: state });
        const p = await ctx.newPage();
        try {
          await p.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
          await p.goto(`${address.url}/?view=folders&folder=${folderId}&dir=trip`);
          await p.locator(".tile").first().waitFor();
          await p.screenshot({ path: join(shotDir, `folder-${look}-${theme}-${kind}.png`) });
          await p.getByRole("button", { name: "trip 的更多操作" }).click();
          await p.getByRole("menuitem", { name: "生成能流畅播放的小视频" }).click();
          await p.getByRole("dialog").getByText("这个文件夹已经在生成了", { exact: false }).waitFor();
          await p.waitForTimeout(200);
          await p.screenshot({ path: join(shotDir, `dialog-${look}-${theme}-${kind}.png`) });
          await p.keyboard.press("Escape");
          await p.locator(".tile .open").first().click();
          await p.locator(".vnotice", { hasText: "已暂停生成小视频" }).waitFor();
          await p.waitForTimeout(200);
          await p.screenshot({ path: join(shotDir, `viewer-${look}-${theme}-${kind}.png`) });
          await p.goto(`${address.url}/settings`);
          await p.locator("#set-small").getByText("已暂停。").waitFor();
          await p.locator("#set-small").scrollIntoViewIfNeeded();
          await p.waitForTimeout(200);
          assert.ok(await p.evaluate(() => document.documentElement.scrollWidth - innerWidth) <= 0, `${look}-${theme}-${kind} 横向溢出`);
          await p.screenshot({ path: join(shotDir, `settings-${look}-${theme}-${kind}.png`) });
        } finally { await ctx.close(); }
      }
      await req("/api/v1/settings", { method: "PATCH", body: JSON.stringify({ small_video_paused: false }) });
      await req("/api/v1/small-videos/clear", { method: "POST", body: "{}" });
    }
  } finally {
    if (folderId !== null) await req(`/api/v1/folders/${folderId}`, { method: "DELETE" });
    rmSync(sDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("修图成片：角标、筛选“修过的”、大图原片切换、RawLab 信息与下载修好的图（真服务端）", async () => {
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);

  const jpegB64 = execFileSync("uv", ["run", "python", "-c",
    "import base64, io; from PIL import Image; b = io.BytesIO(); Image.new('RGB', (600, 400), (35, 190, 90)).save(b, 'JPEG', quality=92); print(base64.b64encode(b.getvalue()).decode())"
  ], { cwd: SERVER, encoding: "utf8" }).trim();

  await home();
  const list = (await req("/api/v1/photos?include=file&limit=2")).body.photos;
  const target = list[0];
  const unedited = list[1];
  const fp = target.file.fingerprint;
  assert.ok(fp, "目标照片应有内容指纹");

  let editVer = 0;
  try {
    // 1）先只写编辑参数，不传成片：列表带已修角标、筛选“修过的”只剩这一张、下载菜单提示“修好的图正在准备”且不能点
    const saved = await req(`/api/v1/edits/${fp}`, {
      method: "PUT",
      body: JSON.stringify({
        expected_version: 0,
        state: { exposure: 0.4 },
        summary: { look: "Classic Chrome", monochrome: false, hdr: false, local_adjustments: false },
      }),
    });
    assert.equal(saved.status, 200);
    editVer = saved.body.version;

    await home();
    await page.locator(`.tile[data-id="${target.id}"] .edited-mark[data-edited="true"]`).waitFor();
    assert.equal(await page.locator(`.tile[data-id="${unedited.id}"] .edited-mark`).count(), 0);

    await page.getByRole("button", { name: "筛选" }).click();
    await page.getByRole("switch", { name: "只看修过的" }).click();
    await page.keyboard.press("Escape");
    await page.waitForFunction(id => {
      const tiles = [...document.querySelectorAll(".tile")];
      return tiles.length === 1 && tiles[0].getAttribute("data-id") === String(id);
    }, target.id);
    await page.getByRole("button", { name: /筛选/ }).click();
    await page.getByRole("button", { name: "全部清除" }).click();
    await page.keyboard.press("Escape");

    // 看大图：信息栏写“在 RawLab 修过”和外观名称，下载菜单里“修好的图正在准备”不可点
    await page.goto(`${address.url}/?photo=${target.id}`);
    await page.locator(".details", { hasText: "在 RawLab 修过" }).waitFor();
    await page.locator(".details", { hasText: "Classic Chrome" }).waitFor();
    await page.getByRole("button", { name: "下载原图" }).click();
    const prepItem = page.getByRole("menuitem", { name: "修好的图正在准备" });
    await prepItem.waitFor();
    assert.equal(await prepItem.getAttribute("aria-disabled"), "true");
    await page.keyboard.press("Escape");

    // 2）上传全尺寸裁切修图成片（400x400）：看大图默认显示 view=edited，放大后切“原片”回到适合窗口大小，再切回“修过的”也还原缩放
    const cropB64 = execFileSync("uv", ["run", "python", "-c",
      "import base64, io; from PIL import Image; b = io.BytesIO(); Image.new('RGB', (400, 400), (35, 190, 90)).save(b, 'JPEG', quality=92); print(base64.b64encode(b.getvalue()).decode())"
    ], { cwd: SERVER, encoding: "utf8" }).trim();
    const upStatus = await page.evaluate(async ([url, b64]) => {
      const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
      const r = await fetch(url, { method: "PUT", headers: { "Content-Type": "image/jpeg" }, body: bin });
      return r.status;
    }, [`/api/v1/edits/${fp}/render?version=${editVer}&full=true`, cropB64]);
    assert.equal(upStatus, 200);

    // 拦截一次详情返回 UTC 跨日时间，确认信息栏日期与时分都按浏览器本地时间算（不会拼出“本地日期 + UTC 时分”）
    const utcIso = "2026-12-25T19:40:26+00:00";
    const expectedLocal = await page.evaluate(iso => {
      const d = new Date(iso);
      return `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    }, utcIso);
    let spoofOnce = true;
    await page.route(`**/api/v1/photos/${target.id}`, async route => {
      const resp = await route.fetch();
      const body = await resp.json();
      if (spoofOnce && body.edits?.[0]) {
        spoofOnce = false;
        body.edits[0].updated_at = utcIso;
      }
      await route.fulfill({ response: resp, json: body });
    });
    try {
      await page.goto(`${address.url}/?photo=${target.id}`);
      await page.locator('.stage > img[src*="view=edited"]').waitFor();
      await page.locator(".details", { hasText: expectedLocal }).waitFor();
      // 放大后再切“原片”，应回到 1.00 适合窗口，且原图不套裁切后的宽高属性
      await page.getByRole("button", { name: "放大" }).click();
      await page.waitForFunction(() => Number(document.querySelector(".stage > img")?.getAttribute("data-scale")) > 1.2);
      const toggle = page.locator('.details [aria-label="在 RawLab 修过"]');
      await toggle.getByRole("radio", { name: "原片" }).click();
      await page.locator('.stage > img[src*="view=original"]').waitFor();
      assert.equal(await page.locator(".stage > img").getAttribute("data-scale"), "1.00");
      assert.equal(await page.locator(".stage > img").getAttribute("width"), null);
      // 放大后再切回“修过的”，同样回到 1.00 适合窗口
      await page.getByRole("button", { name: "放大" }).click();
      await page.waitForFunction(() => Number(document.querySelector(".stage > img")?.getAttribute("data-scale")) > 1.2);
      await toggle.getByRole("radio", { name: "修过的" }).click();
      await page.locator('.stage > img[src*="view=edited"]').waitFor();
      assert.equal(await page.locator(".stage > img").getAttribute("data-scale"), "1.00");
    } finally {
      await page.unroute(`**/api/v1/photos/${target.id}`);
    }

    await page.getByRole("button", { name: "下载原图" }).click();
    const dlItem = page.getByRole("menuitem", { name: /下载修好的图/ });
    await dlItem.waitFor();
    assert.ok((await dlItem.textContent()).includes("KB") || (await dlItem.textContent()).includes("MB"));
    const dlPromise = page.waitForEvent("download");
    await dlItem.click();
    const dl = await dlPromise;
    assert.ok(dl.suggestedFilename().endsWith("-已修.jpg"), `下载文件名应以 -已修.jpg 结尾，实际 ${dl.suggestedFilename()}`);

    // 没修过的照片不出现“下载修好的图”或“修好的图正在准备”
    await page.goto(`${address.url}/?photo=${unedited.id}`);
    await page.locator(".viewer").waitFor();
    assert.equal(await page.locator(".details", { hasText: "在 RawLab 修过" }).count(), 0);
    assert.equal(await page.locator("text=下载修好的图").count(), 0);

    // 3）两套主题 × 手机宽度：照片墙角标与大图信息面板均无横向溢出
    const storageState = await page.context().storageState();
    for (const look of LOOKS) {
      const mctx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState });
      await mctx.addInitScript(l => localStorage.setItem("look", l), look);
      const mp = await mctx.newPage();
      try {
        await mp.goto(`${address.url}/`);
        await mp.locator(`.tile[data-id="${target.id}"] .edited-mark[data-edited="true"]`).waitFor();
        assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${look} 手机列表横向溢出`);
        await mp.goto(`${address.url}/?photo=${target.id}`);
        await mp.locator('.stage > img[src*="view=edited"]').waitFor();
        assert.ok(await mp.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${look} 手机大图横向溢出`);
      } finally {
        await mctx.close();
      }
    }
  } finally {
    if (editVer > 0) await req(`/api/v1/edits/${fp}?expected_version=${editVer}`, { method: "DELETE" });
  }
  assert.deepEqual(errors, []);
});

test("家人角色、手机上传、隐藏文件夹隔离与相册分享（真服务端）", async () => {
  // 1. 桌面版（token 模式）设置里不显示“家人角色”和“不给家人看”
  await page.goto(`${address.url}/settings`);
  await page.getByRole("heading", { name: "照片文件夹" }).waitFor();
  assert.equal(await page.getByText("家人角色").count(), 0);
  assert.equal(await page.getByLabel("不给家人看").count(), 0);

  // 2. 启动一台独立的密码模式真实服务端（NAS 版）
  const nasDir = mkdtempSync(join(tmpdir(), "pinejay-family-e2e-"));
  const pubRoot = join(nasDir, "public_photos");
  const secRoot = join(nasDir, "secret_photos");
  const dataDir = join(nasDir, "data");
  let nasServer;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
pub, sec = Path(sys.argv[1]), Path(sys.argv[2])
for i in range(4):
    make_photo(pub / f"trip/pub_{i}.jpg", seed=700 + i, taken=f"2024-05-0{i + 1}T10:00:00", make="Canon", model="R6", gps=(39.9042, 116.4074))
for i in range(3):
    make_photo(sec / f"vault/sec_{i}.jpg", seed=800 + i, taken=f"2024-06-0{i + 1}T10:00:00", make="SecretCam", model="X9", gps=(29.6525, 91.1721))
`, pubRoot, secRoot], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", pubRoot], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", secRoot], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "scan"], { cwd: SERVER });

    nasServer = spawn("uv", ["run", "pinejay", "--data-dir", dataDir, "serve", "--host", "127.0.0.1", "--port", "0"], {
      cwd: SERVER,
      stdio: ["ignore", "pipe", "ignore"],
      env: { ...process.env, PINEJAY_PASSWORD: "owner-pass-1234", PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const nasUrl = await new Promise((resolve, reject) => {
      let buf = "";
      nasServer.stdout.on("data", chunk => {
        buf += String(chunk);
        const m = buf.match(/http:\/\/127\.0\.0\.1:\d+/);
        if (m) resolve(m[0]);
      });
      nasServer.once("exit", code => reject(new Error(`NAS server exited early: ${code}`)));
    });

    const ownerCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN", permissions: ["clipboard-read", "clipboard-write"] });
    const ownerPage = await ownerCtx.newPage();
    const nasErrors = [];
    ownerPage.on("pageerror", e => nasErrors.push(e.message));
    try {
      // 主人登录
      await ownerPage.goto(nasUrl);
      await ownerPage.getByLabel("密码").fill("owner-pass-1234");
      await ownerPage.getByRole("button", { name: "登录" }).click();
      await ownerPage.locator(".tile img").first().waitFor();
      await ownerPage.locator(".title", { hasText: "7 张" }).waitFor();

      await checkRawlab(ownerCtx, nasUrl);
      // 设置里配置两个家人角色并勾选“不给家人看”
      await ownerPage.getByRole("link", { name: "设置" }).click();
      await ownerPage.getByRole("heading", { name: "家人与分享" }).waitFor();
      const add = ownerPage.getByRole("button", { name: "加一个角色" });
      const dialog = ownerPage.getByRole("dialog");
      const save = async () => {
        await dialog.getByRole("button", { name: "保存" }).click();
        await dialog.waitFor({ state: "hidden" });
      };
      const tick = name => dialog.getByRole("checkbox", { name, exact: true }).click();
      await add.click();
      assert.equal(await dialog.getByLabel("角色名字").inputValue(), "家人");
      await dialog.getByText(/请先在照片文件夹里选一个收件箱/).waitFor();
      await dialog.getByLabel("密码", { exact: true }).fill("family-pass-5678");
      for (const key of ["上传照片", "下载原图"]) await tick(key);
      await save();
      const roles = ownerPage.locator("#set-family");
      await roles.getByText("能看", { exact: true }).waitFor();
      await add.click();
      await dialog.getByLabel("角色名字").fill("爱人");
      await dialog.getByLabel("密码", { exact: true }).fill("upload-pass-1234");
      for (const key of ["加星标", "整理相册", "改照片信息"]) await tick(key);
      await save();
      const editor = roles.locator("li", { hasText: "爱人" });
      await editor.getByText(/上传照片/).waitFor();
      const inboxId = await ownerPage.evaluate(async () => {
        const folders = (await (await fetch("/api/v1/folders")).json()).folders;
        const inbox_folder_id = folders.find(f => f.name === "public_photos").id;
        const r = await fetch("/api/v1/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ inbox_folder_id }) });
        return (await r.json()).inbox_folder_id;
      });
      assert.ok(inboxId);
      const shots = process.env.ROLES_SHOT;
      if (shots) {
        mkdirSync(shots, { recursive: true });
        for (const look of LOOKS) for (const theme of ["light", "dark"]) {
          await ownerPage.evaluate(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
          for (const [kind, width, height] of [["desktop", 1280, 860], ["mobile", 390, 844]]) {
            await ownerPage.setViewportSize({ width, height });
            await ownerPage.reload();
            await editor.waitFor();
            await roles.evaluate(el => el.scrollIntoView({ block: "start" }));
            await ownerPage.waitForTimeout(200);
            assert.equal(await ownerPage.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
            await ownerPage.screenshot({ path: join(shots, `settings-${look}-${theme}-${kind}.png`), animations: "disabled" });
            await editor.getByRole("button", { name: "修改角色" }).click();
            await dialog.waitFor();
            assert.ok(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth));
            await ownerPage.screenshot({ path: join(shots, `dialog-${look}-${theme}-${kind}.png`), animations: "disabled" });
            await dialog.getByRole("button", { name: "取消" }).click();
          }
        }
        await ownerPage.setViewportSize({ width: 1280, height: 800 });
        await ownerPage.evaluate(() => { localStorage.removeItem("look"); localStorage.removeItem("theme"); });
        await ownerPage.reload();
      }

      const secLi = ownerPage.locator(".folders li", { hasText: "secret_photos" });
      await secLi.getByRole("switch", { name: "不给家人看" }).click();
      await secLi.getByText("家人不可见").waitFor();

      // 主人建一本相册并生成分享链接（开启允许下载原图，确认提示“原图里可能带有拍摄地点”与局域网复制提示）
      await ownerPage.getByRole("link", { name: "照片" }).click();
      await ownerPage.locator(".tile").nth(1).waitFor();
      for (const i of [3, 4]) { // 选公共照片（5月的排在6月后面）
        await ownerPage.locator(".tile").nth(i).hover();
        await ownerPage.locator(".tile .pick").nth(i).click();
      }
      await ownerPage.getByRole("button", { name: "放进相册" }).click();
      await ownerPage.getByRole("button", { name: "新建相册" }).click();
      await ownerPage.getByLabel("相册名称").fill("全家出游");
      await ownerPage.getByRole("button", { name: "新建", exact: true }).click();
      await ownerPage.getByRole("link", { name: "相册" }).click();
      await ownerPage.getByRole("button", { name: /全家出游/ }).click();
      await ownerPage.getByRole("button", { name: "分享相册" }).click();
      await ownerPage.getByText("原图里可能带有拍摄地点").waitFor();
      assert.equal(await ownerPage.getByText("可以播放视频").count(), 0, "纯照片相册不应显示“可以播放视频”");
      await ownerPage.getByLabel(/允许下载原图/).click();
      await ownerPage.getByRole("button", { name: "生成分享链接" }).click();
      await ownerPage.getByText("这个链接只有这台电脑能打开。请用局域网地址打开 RawLab Photos，再复制链接").waitFor();
      assert.equal(await ownerPage.locator('[role="dialog"] .fresh').count(), 0, "刚生成的链接不应在上方重复显示");
      const shareUrl = (await ownerPage.locator('[role="dialog"] ul.lines.short code').first().innerText()).trim();
      assert.match(shareUrl, /\/s\/[A-Za-z0-9_-]{43}$/);

      // 模拟 http:// 局域网无 navigator.clipboard：先走 execCommand 回退成功，再测全失败时选中链接并提示手动复制
      await ownerPage.evaluate(() => {
        Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
      });
      await ownerPage.locator('[role="dialog"] ul.lines.short').getByRole("button", { name: "复制链接" }).first().click();
      await ownerPage.getByText("这个链接只有这台电脑能打开。请用局域网地址打开 RawLab Photos，再复制链接").waitFor();
      await ownerPage.evaluate(() => { document.execCommand = () => false; });
      await ownerPage.locator('[role="dialog"] ul.lines.short').getByRole("button", { name: "复制链接" }).first().click();
      await ownerPage.getByText("按 Ctrl+C / ⌘C 复制").waitFor();
      const selectedUrl = await ownerPage.evaluate(() => window.getSelection()?.toString() ?? "");
      assert.equal(selectedUrl, shareUrl);

      // 截图：相册分享弹窗 & 设置里的“家人与分享”
      const shotDir = process.env.FAMILY_SHOT;
      if (shotDir) {
        mkdirSync(shotDir, { recursive: true });
        await ownerPage.waitForTimeout(200);
        await ownerPage.screenshot({ path: join(shotDir, "share-dialog-tabs-light-desktop.png"), animations: "disabled" });
      }
      await ownerPage.getByRole("button", { name: "完成" }).click();

      await ownerPage.getByRole("link", { name: "设置" }).click();
      await ownerPage.locator("#set-family", { hasText: "全家出游" }).waitFor();
      if (shotDir) {
        await ownerPage.locator("#set-family").scrollIntoViewIfNeeded();
        await ownerPage.waitForTimeout(200);
        await ownerPage.screenshot({ path: join(shotDir, "settings-family-tabs-light-desktop.png"), animations: "disabled" });
      }

      // 3. 匿名浏览器打开分享链接：无需登录、不加载 App-*.js、带 noindex/no-referrer、可左右翻与下载
      const guestCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
      const guestPage = await guestCtx.newPage();
      const guestScripts = [];
      guestPage.on("pageerror", e => nasErrors.push(e.message));
      guestPage.on("request", r => { if (r.resourceType() === "script") guestScripts.push(r.url()); });
      try {
        await guestPage.goto(shareUrl);
        await guestPage.getByRole("heading", { name: "全家出游" }).waitFor();
        await guestPage.locator(".tile img").first().waitFor();
        assert.equal(await guestPage.locator(".tile").count(), 2);
        assert.equal(await guestPage.locator('meta[name="robots"]').getAttribute("content"), "noindex, nofollow");
        assert.equal(await guestPage.locator('meta[name="referrer"]').getAttribute("content"), "no-referrer");
        assert.ok(!guestScripts.some(u => /\/(main|App)-[^/]+\.js/.test(u)), `分享页不应加载主界面模块：${guestScripts}`);
        assert.ok(guestScripts.some(u => /\/share-[^/]+\.js/.test(u)), `分享页应走独立入口包：${guestScripts}`);
        if (shotDir) await guestPage.screenshot({ path: join(shotDir, "shared-album-tabs-light-desktop.png") });

        await guestPage.locator(".tile .open").first().click();
        const firstSrc = await guestPage.locator(".stage > img").getAttribute("src");
        await guestPage.getByRole("button", { name: "下载原图" }).waitFor();
        assert.equal(await guestPage.getByRole("button", { name: /星标/ }).count(), 0);
        assert.equal(await guestPage.getByRole("button", { name: "用 RawLab 修" }).count(), 0);
        assert.equal(await guestPage.getByRole("button", { name: "照片信息" }).count(), 0);
        await guestPage.keyboard.press("ArrowRight");
        await guestPage.waitForFunction(src => document.querySelector(".stage > img")?.getAttribute("src") !== src, firstSrc);
        await guestPage.keyboard.press("Escape");
        await guestPage.locator(".viewer").waitFor({ state: "detached" });

        // 乱写链接和带句点乱写链接都返回 404 且展示统一失效页
        const badResp = await guestPage.goto(`${nasUrl}/s/totally-wrong-link-123`);
        assert.equal(badResp.status(), 404);
        await guestPage.getByRole("heading", { name: "这个链接已经失效，请向分享的人再要一个" }).waitFor();
        const dotResp = await guestPage.goto(`${nasUrl}/s/totally-wrong-link-123.`);
        assert.equal(dotResp.status(), 404);
        await guestPage.getByRole("heading", { name: "这个链接已经失效，请向分享的人再要一个" }).waitFor();
      } finally {
        await guestCtx.close();
      }

      // 4. 家人用同一个登录框登录：只看到公共照片、无任何写按钮和设置入口、看不到完整路径
      const famCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
      const famPage = await famCtx.newPage();
      famPage.on("pageerror", e => nasErrors.push(e.message));
      try {
        await famPage.goto(nasUrl);
        await famPage.getByLabel("密码").fill("family-pass-5678");
        await famPage.getByRole("button", { name: "登录" }).click();
        await famPage.locator(".tile img").first().waitFor();
        await famPage.locator(".title", { hasText: "4 张" }).waitFor();
        assert.equal(await famPage.locator(".tile").count(), 4);
        assert.equal(await famPage.getByRole("link", { name: "设置" }).count(), 0);
        assert.equal(await famPage.locator(".tile .pick").count(), 0);
        assert.equal(await famPage.locator(".tile .fav").count(), 0);
        await famPage.getByRole("button", { name: "退出登录" }).waitFor();

        assert.equal(await famPage.locator(".upload-button").count(), 0);
        if (shots) await famPage.screenshot({ path: join(shots, "off-wall.png") });
        // 家人登录也能用全屏轮播，且不放出隐藏文件夹里的照片
        const visibleIds = new Set(await famPage.evaluate(() => [...document.querySelectorAll(".tile")].map(el => el.getAttribute("data-id"))));
        await famPage.getByRole("button", { name: "播放" }).click();
        await famPage.locator(".slideshow .ss-layer img").first().waitFor();
        for (let step = 0; step < 5; step++) {
          const shownIds = (await famPage.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids") ?? "").split(",");
          for (const id of shownIds) assert.ok(visibleIds.has(id), `家人轮播不应出现隐藏文件夹照片：${id}`);
          await famPage.keyboard.press("ArrowRight");
          await famPage.waitForTimeout(80);
        }
        await famPage.keyboard.press("Escape");
        await famPage.locator(".slideshow").waitFor({ state: "detached" });

        // 打开大图与信息栏：无星标/待修/修改按钮，路径不露服务器绝对路径
        await famPage.locator(".tile .open").first().click();
        await famPage.locator(".stage > img").waitFor();
        assert.equal(await famPage.getByRole("button", { name: /星标/ }).count(), 0);
        assert.equal(await famPage.getByRole("button", { name: "用 RawLab 修" }).count(), 0);
        assert.equal(await famPage.getByRole("button", { name: /待修/ }).count(), 0);
        assert.equal(await famPage.getByRole("button", { name: "下载原图" }).count(), 0);
        await famPage.keyboard.press("s");
        if (await famPage.locator(".details").count() === 0) await famPage.keyboard.press("i");
        await famPage.locator(".details").waitFor();
        const detailText = await famPage.locator(".details").innerText();
        assert.ok(detailText.includes("public_photos"), `应显示文件夹名：${detailText}`);
        assert.ok(!detailText.includes(nasDir), `不应暴露服务器完整路径：${detailText}`);
        assert.equal(await famPage.locator(".details", { hasText: "改时间" }).count(), 0);
        assert.equal(await famPage.locator(".details", { hasText: "改地点" }).count(), 0);
        assert.equal(await famPage.locator(".details", { hasText: "写一句话" }).count(), 0);
        if (shots) await famPage.screenshot({ path: join(shots, "off-viewer.png") });
        if (shotDir) await famPage.screenshot({ path: join(shotDir, "family-viewer-tabs-light-desktop.png") });
        await famPage.keyboard.press("Escape");

        // 相册页无新建/分享/改名/删除按钮
        await famPage.getByRole("link", { name: "相册" }).click();
        await famPage.getByRole("button", { name: /全家出游/ }).waitFor();
        assert.equal(await famPage.getByRole("button", { name: "新建相册" }).count(), 0);
        await famPage.getByRole("button", { name: /全家出游/ }).click();
        await famPage.getByRole("heading", { name: "全家出游" }).waitFor();
        assert.equal(await famPage.getByRole("button", { name: "分享相册" }).count(), 0);
        assert.equal(await famPage.getByRole("button", { name: "改名" }).count(), 0);
        assert.equal(await famPage.getByRole("button", { name: "删除相册" }).count(), 0);

        // 手动访问 /settings 和 /compare 自动跳回首页
        await famPage.goto(`${nasUrl}/settings`);
        await famPage.waitForURL(u => u.pathname === "/");
        await famPage.goto(`${nasUrl}/compare`);
        await famPage.waitForURL(u => u.pathname === "/");
        await famPage.locator(".tile img").first().waitFor();

        // 双主题 × 深浅 × 电脑/手机宽度检查无横向溢出（按需截图）
        if (shotDir) {
          const famState = await famCtx.storageState();
          for (const look of LOOKS) {
            for (const theme of ["light", "dark"]) {
              for (const [kind, vp] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 390, height: 844 }]]) {
                const c1 = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState: famState });
                const p1 = await c1.newPage();
                try {
                  await p1.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
                  await p1.goto(nasUrl);
                  await p1.locator(".tile img").first().waitFor();
                  await p1.waitForTimeout(150);
                  const ov = await p1.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
                  assert.ok(ov <= 0, `family-${look}-${theme}-${kind} 横向溢出 ${ov}px`);
                  await p1.screenshot({ path: join(shotDir, `family-${look}-${theme}-${kind}.png`) });
                } finally { await c1.close(); }

                const c2 = await browser.newContext({ viewport: vp, locale: "zh-CN", colorScheme: theme });
                const p2 = await c2.newPage();
                try {
                  await p2.addInitScript(l => { localStorage.setItem("look", l); }, look);
                  await p2.goto(shareUrl);
                  await p2.locator(".tile img").first().waitFor();
                  await p2.waitForTimeout(150);
                  const ov = await p2.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
                  assert.ok(ov <= 0, `shared-${look}-${theme}-${kind} 横向溢出 ${ov}px`);
                  await p2.screenshot({ path: join(shotDir, `shared-${look}-${theme}-${kind}.png`) });
                } finally { await c2.close(); }
              }
            }
          }
        }

        // 另一台手机用能上传的密码登录。查看这批照片时，扫描可能刚开始。
        const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN" });
        try {
          const mobile = await phone.newPage();
          mobile.on("pageerror", e => nasErrors.push(e.message));
          await mobile.goto(nasUrl);
          await mobile.getByLabel("密码").fill("upload-pass-1234");
          await mobile.getByRole("button", { name: "登录" }).click();
          await mobile.locator(".tile img").nth(3).waitFor();
          await mobile.locator(".upload-button").waitFor();
          if (shots) await mobile.screenshot({ path: join(shots, "on-wall.png") });
          await mobile.locator(".tile .open").first().click();
          await mobile.locator(".stage > img").waitFor();
          await mobile.getByRole("button", { name: "下载原图" }).waitFor();
          await mobile.keyboard.press("s");
          await mobile.locator('.viewer .star[aria-pressed="true"]').waitFor();
          assert.equal(await mobile.getByRole("button", { name: /待修/ }).count(), 0);
          if (shots) await mobile.screenshot({ path: join(shots, "on-viewer.png") });
          await mobile.keyboard.press("i");
          await mobile.getByRole("button", { name: "改时间" }).waitFor();
          await mobile.goto(nasUrl);
          await mobile.locator('input[type="file"]').setInputFiles(["000.jpg", "001.jpg"].map(n => join(dir, "photos", n)));
          await mobile.getByRole("button", { name: "看这次传的" }).click();
          await mobile.locator(".title", { hasText: "2 张" }).waitFor();
          await mobile.locator(".tile img").nth(1).waitFor();
          assert.equal(await mobile.locator(".tile").count(), 2);
          assert.ok(!(await mobile.locator("body").innerText()).includes(nasDir));

          // 上传途中被主人撤掉上传权限：第 1 张传好后暂停后续请求，主人撤权后再放行，进度条不消失并显示失败张数与原因
          await mobile.goto(nasUrl);
          await mobile.locator(".upload-button").waitFor();
          let releaseRest;
          const restGate = new Promise(resolve => { releaseRest = resolve; });
          let markBlocked;
          const secondBlocked = new Promise(resolve => { markBlocked = resolve; });
          await mobile.route("**/api/v1/uploads*", async route => {
            if (route.request().url().includes("name=002.jpg")) {
              await route.continue();
              return;
            }
            markBlocked();
            await restGate;
            await route.continue();
          });
          const savedFirst = mobile.waitForResponse(r => r.url().includes("/api/v1/uploads") && r.url().includes("name=002.jpg") && r.status() === 200);
          await mobile.locator('input[type="file"]').setInputFiles(["002.jpg", "003.jpg", "004.jpg"].map(n => join(dir, "photos", n)));
          await savedFirst;
          await secondBlocked;
          await mobile.locator(".upload-bar").waitFor();
          await editor.getByRole("button", { name: "修改角色" }).click();
          for (const key of ["上传照片", "下载原图", "加星标", "改照片信息"]) await tick(key);
          await save();
          await editor.getByText(/上传照片/).waitFor({ state: "detached" });
          releaseRest();
          await mobile.locator(".upload-button").waitFor({ state: "detached" });
          await mobile.locator(".upload-bar").getByText("传好 1 张").waitFor();
          await mobile.locator(".upload-bar .upload-failed", { hasText: "2 张没传上，看看原因" }).click();
          await mobile.locator(".upload-list li", { hasText: "003.jpg" }).getByText("主人没有开放上传照片").waitFor();
          await mobile.locator(".upload-list li", { hasText: "004.jpg" }).getByText("主人没有开放上传照片").waitFor();
          assert.equal(await mobile.getByRole("button", { name: "重试" }).count(), 0);
          await mobile.unroute("**/api/v1/uploads*");
          await mobile.keyboard.press("Escape");
          await mobile.locator(".upload-bar").getByRole("button", { name: "关闭" }).click();
          await mobile.locator(".upload-bar").waitFor({ state: "detached" });

          const status = await mobile.evaluate(async () => (await fetch("/api/v1/uploads?name=x.jpg&batch=2026-12-26%2020.30.45",
            { method: "PUT", headers: { "Content-Type": "application/octet-stream" }, body: "x" })).status);
          assert.equal(status, 403);
          await mobile.goto(`${nasUrl}/compare`);
          await mobile.waitForURL(u => u.pathname === "/");
          await mobile.locator(".tile img").nth(1).waitFor();
          assert.equal(await mobile.getByRole("link", { name: "设置" }).count(), 0);
          assert.equal(await mobile.locator(".upload-button").count(), 0);
          // 现在只剩整理相册，多选和排序仍可用，星标、待修、收起、分享和删除都不可用。
          assert.equal(await mobile.locator(".tile .fav").count(), 0);
          for (const i of [0, 1]) await mobile.locator(".tile .pick").nth(i).click();
          assert.equal(await mobile.locator(".bar").getByRole("button", { name: /星标|待修|收起/ }).count(), 0);
          await mobile.getByRole("button", { name: "放进相册" }).click();
          await mobile.getByRole("button", { name: "新建相册" }).click();
          await mobile.getByLabel("相册名称").fill("手机照片");
          await mobile.getByRole("button", { name: "新建", exact: true }).click();
          await mobile.getByRole("link", { name: "相册" }).click();
          await mobile.getByRole("button", { name: "调整顺序" }).click();
          await mobile.locator(".albums li", { hasText: "手机照片" }).getByRole("button", { name: "相册前移" }).click();
          await mobile.locator(".albums li").first().getByText("手机照片", { exact: true }).click();
          await mobile.getByRole("button", { name: "改名" }).click();
          await mobile.getByLabel("相册说明").fill("刚从手机传的");
          await mobile.getByRole("button", { name: "保存" }).click();
          await mobile.getByText("刚从手机传的").waitFor();
          assert.equal(await mobile.getByRole("button", { name: /分享相册|删除相册/ }).count(), 0);
          const firstPhoto = await mobile.locator(".tile").first().getAttribute("data-id");
          await mobile.locator(".tile .pick").first().click();
          await mobile.getByRole("button", { name: "移到最后" }).click();
          await mobile.locator(`.tile[data-id="${firstPhoto}"]`).waitFor();
          await mobile.waitForFunction(id => document.querySelectorAll(".tile")[1]?.dataset.id === id, firstPhoto);
          await editor.getByRole("button", { name: "删除角色" }).click();
          await ownerPage.getByRole("alertdialog").getByRole("button", { name: "删除角色" }).click();
          await editor.waitFor({ state: "detached" });
          const sessionAfterDelete = mobile.waitForResponse(r => r.url().endsWith("/api/v1/session"));
          await mobile.reload();
          const sessionResp = await sessionAfterDelete;
          assert.equal(sessionResp.status(), 200);
          assert.equal((await sessionResp.json()).authenticated, false);
          await mobile.getByRole("button", { name: "登录" }).waitFor();
          await famPage.reload();
          await famPage.locator(".tile img").first().waitFor();
        } finally { await phone.close(); }

        // 家人点击退出登录回到登录页
        await famPage.getByRole("button", { name: "退出登录" }).click();
        await famPage.getByRole("button", { name: "登录" }).waitFor();
      } finally {
        await famCtx.close();
      }

      // 5. 主人在设置里收回分享链接 -> 原链接立刻变 404
      await ownerPage.locator("#set-family").getByRole("button", { name: "收回" }).click();
      await ownerPage.getByText("还没有正在分享的相册").waitFor();
      const revokedCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
      const revokedPage = await revokedCtx.newPage();
      try {
        await revokedPage.goto(shareUrl);
        await revokedPage.getByRole("heading", { name: "这个链接已经失效，请向分享的人再要一个" }).waitFor();
        if (shotDir) await revokedPage.screenshot({ path: join(shotDir, "shared-404-tabs-light-desktop.png") });
      } finally {
        await revokedCtx.close();
      }

      // 6. 相册包含“不给家人看”的照片时，分享弹窗提示具体张数，但照常可生成链接
      const hiddenAlbId = await ownerPage.evaluate(async () => {
        const list = (await (await fetch("/api/v1/photos?limit=20")).json()).photos;
        const sec = list.find(p => p.taken.at.startsWith("2024-06"));
        const res = await fetch("/api/v1/albums", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: "含私密照片相册", photo_ids: [sec.id] }),
        });
        return (await res.json()).id;
      });
      await ownerPage.goto(`${nasUrl}/albums/${hiddenAlbId}`);
      await ownerPage.getByRole("button", { name: "分享相册" }).click();
      await ownerPage.getByText("这本相册里有 1 张不给家人看的照片，打开链接的人能看到").waitFor();
      await ownerPage.getByRole("button", { name: "生成分享链接" }).click();
      await ownerPage.locator('[role="dialog"] ul.lines.short code').first().waitFor();
      await ownerPage.getByRole("button", { name: "完成" }).click();
      assert.deepEqual(nasErrors, []);
    } finally {
      await ownerCtx.close();
    }
  } finally {
    if (nasServer) {
      const done = new Promise(resolve => nasServer.once("exit", resolve));
      nasServer.kill("SIGTERM");
      await done;
    }
    rmSync(nasDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("全屏轮播：多入口、顺序/随机、暂停、键盘、刷新直播、竖图并排、视频两种模式、断网恢复、300 张稳态与手机桌面清单", async () => {
  // 1）验证 PWA 清单、图标、无 Service Worker 与主题状态栏颜色
  const manifestRes = await page.evaluate(async () => {
    const r = await fetch("/manifest.webmanifest");
    const json = await r.json();
    const iconStatuses = await Promise.all(json.icons.map(async ic => {
      const ir = await fetch(ic.src);
      return { src: ic.src, purpose: ic.purpose, sizes: ic.sizes, status: ir.status, type: ir.headers.get("content-type") };
    }));
    const swRegs = navigator.serviceWorker ? (await navigator.serviceWorker.getRegistrations()).length : 0;
    return { status: r.status, type: r.headers.get("content-type"), json, iconStatuses, swRegs };
  });
  assert.equal(manifestRes.status, 200);
  assert.ok(manifestRes.type.includes("application/manifest+json"), `manifest content-type 应为 application/manifest+json，实际 ${manifestRes.type}`);
  assert.equal(manifestRes.json.display, "standalone");
  assert.equal(manifestRes.json.name, "RawLab Photos");
  assert.ok(manifestRes.iconStatuses.some(i => i.purpose === "maskable" && i.status === 200));
  for (const ic of manifestRes.iconStatuses) {
    assert.equal(ic.status, 200, `图标 ${ic.src} 应可访问`);
    assert.ok(ic.type?.startsWith("image/png"));
  }
  assert.equal(manifestRes.swRegs, 0, "不应注册 Service Worker");

  // 状态栏 theme-color 跟随主题与深浅
  const storageState = await page.context().storageState();
  for (const [look, theme, expected] of [
    ["wing", "light", "#f3f3f3"],
    ["wing", "dark", "#242424"],
    ["tabs", "light", "#ffffff"],
    ["tabs", "dark", "#131416"],
    ["calendar", "light", "#ffffff"],
    ["calendar", "dark", "#121417"],
  ]) {
    const tcCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN", storageState });
    await tcCtx.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
    const tp = await tcCtx.newPage();
    try {
      await tp.goto(`${address.url}/`);
      await tp.locator(".top").waitFor();
      const got = await tp.evaluate(() => document.querySelector('meta[name="theme-color"]')?.getAttribute("content"));
      assert.equal(got, expected, `${look}/${theme} theme-color 不符`);
    } finally {
      await tcCtx.close();
    }
  }

  // 2）真服务端：相册、旅行、星标、文件夹、搜索结果页均有“播放”入口，且刷新 ?play=1 直接开播
  const listResp = await page.evaluate(async () => (await fetch("/api/v1/photos?limit=6")).json());
  const samplePhotos = listResp.photos.filter(p => !p.video && p.preview_url).slice(0, 4);
  assert.ok(samplePhotos.length >= 3, "需要至少 3 张真服务端照片");
  const album = await page.evaluate(async ids => (await fetch("/api/v1/albums", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: "轮播测试相册", photo_ids: ids }),
  })).json(), samplePhotos.map(p => p.id));

  try {
    await page.evaluate(id => fetch("/api/v1/photos/star", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ photo_ids: [id], starred: true }),
    }), samplePhotos[0].id);

    for (const url of [
      `${address.url}/albums/${album.id}`,
      `${address.url}/trip?from=2022-07-10&to=2022-07-12`,
      `${address.url}/starred`,
      `${address.url}/?view=folders`,
      `${address.url}/search?q=2022`,
    ]) {
      await page.goto(url);
      await page.getByRole("button", { name: "播放" }).waitFor();
    }

    // 从相册进入轮播：顺序换图、键盘左右/空格暂停/设置持久化、刷新直播、Esc 退出
    await page.goto(`${address.url}/albums/${album.id}`);
    await page.evaluate(() => {
      localStorage.removeItem("slideshow.interval");
      localStorage.removeItem("slideshow.shuffle");
      localStorage.removeItem("slideshow.caption");
      localStorage.removeItem("slideshow.video");
    });
    await page.getByRole("button", { name: "播放" }).click();
    await page.locator(".slideshow .ss-layer img").first().waitFor();
    assert.ok(page.url().includes("play=1"), "进入轮播后地址应含 play=1 供收藏");

    const firstId = await page.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids");
    const bgColor = await page.evaluate(() => getComputedStyle(document.querySelector(".slideshow")).backgroundColor);
    assert.notEqual(bgColor, "rgb(0, 0, 0)", "周围底色应用照片平均色压暗而非纯黑");

    // 控制条默认隐藏，按键后出现
    assert.equal(await page.locator(".ss-controls").getAttribute("aria-hidden"), "true");
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.locator(".ss-controls").getAttribute("aria-hidden"), "false");
    await page.waitForFunction(prev => {
      const layers = document.querySelectorAll(".slideshow .ss-layer");
      const last = layers[layers.length - 1];
      return last && last.getAttribute("data-slide-ids") !== prev;
    }, firstId);
    const secondId = await page.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids");
    assert.notEqual(secondId, firstId);

    // 左键回到上一张
    await page.keyboard.press("ArrowLeft");
    await page.waitForFunction(want => {
      const layers = document.querySelectorAll(".slideshow .ss-layer");
      return layers[layers.length - 1]?.getAttribute("data-slide-ids") === want;
    }, firstId);

    // 打开设置改为 5 秒、关闭字幕再打开、切到随机并验证记住
    await page.getByRole("button", { name: "播放设置" }).click();
    await page.getByRole("radio", { name: "5 秒" }).click();
    await page.getByRole("switch", { name: "显示日期和地点" }).click();
    assert.equal(await page.locator(".ss-caption").count(), 0);
    await page.getByRole("switch", { name: "显示日期和地点" }).click();
    await page.locator(".ss-caption").waitFor();
    await page.getByRole("radio", { name: "随机" }).click();
    await page.keyboard.press("Escape"); // 关设置浮层
    await page.locator(".slideshow").waitFor();

    // 空格暂停：等 5.4 秒不应自动切换
    await page.keyboard.press(" ");
    assert.equal(await page.getByRole("button", { name: "继续播放" }).getAttribute("aria-pressed"), "true");
    const pausedId = await page.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids");
    await page.waitForTimeout(5400);
    assert.equal(await page.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids"), pausedId, "暂停期间不应自动换图");

    // 刷新带 ?play=1 的地址直接开播并记住 5 秒和随机设置
    await page.reload();
    await page.locator(".slideshow .ss-layer img").first().waitFor();
    assert.equal(await page.evaluate(() => localStorage.getItem("slideshow.interval")), "5");
    assert.equal(await page.evaluate(() => localStorage.getItem("slideshow.shuffle")), "1");
    await page.keyboard.press("Escape");
    await page.locator(".slideshow").waitFor({ state: "detached" });
    assert.ok(!page.url().includes("play=1"), "退出后应去掉 play=1");
  } finally {
    await page.evaluate(id => fetch(`/api/v1/albums/${id}`, { method: "DELETE" }), album.id);
    await page.evaluate(id => fetch("/api/v1/photos/star", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ photo_ids: [id], starred: false }),
    }), samplePhotos[0].id);
  }

  // 3）竖图横屏并排、推测地点、视频两种设置、断网恢复、300 张长时间播放图片节点数不变
  const realPreviewUrl = samplePhotos[0].preview_url;
  const mp4Path = join(dir, "ss-clip.mp4");
  const hasFfmpeg = (() => {
    try {
      execFileSync("ffmpeg", ["-y", "-f", "lavfi", "-i", "color=c=0x2266aa:s=320x180:d=0.6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", mp4Path], { stdio: "ignore" });
      return true;
    } catch { return false; }
  })();
  const mp4Bytes = hasFfmpeg ? readFileSync(mp4Path) : null;

  const ssCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN", storageState, reducedMotion: "reduce" });
  const sp = await ssCtx.newPage();
  const spErrors = [];
  sp.on("pageerror", e => spErrors.push(e.message));
  try {
    await sp.addInitScript(() => {
      localStorage.setItem("slideshow.interval", "5");
      localStorage.setItem("slideshow.shuffle", "0");
      localStorage.setItem("slideshow.caption", "1");
      localStorage.setItem("slideshow.video", "0");
    });

    const fixturePhotos = [
      { id: 9001, taken: { at: "2024-06-01T10:00:00+08:00", source: "camera", inferred: false }, width: 600, height: 900, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0, description: null, place_name: "大理", place_inferred: true, small_url: "/ss-img/9001.svg", thumb_url: "/ss-img/9001.svg", preview_url: "/ss-img/9001.svg", color: "#3b76a8" },
      { id: 9002, taken: { at: "2024-06-01T10:05:00+08:00", source: "camera", inferred: false }, width: 600, height: 900, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0, description: null, place_name: "大理", place_inferred: true, small_url: "/ss-img/9002.svg", thumb_url: "/ss-img/9002.svg", preview_url: "/ss-img/9002.svg", color: "#4d8a68" },
      { id: 9003, taken: { at: "2024-06-02T11:00:00+08:00", source: "camera", inferred: false }, width: 1280, height: 720, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0, description: null, place_name: "丽江", place_inferred: false, small_url: "/ss-img/9003.svg", thumb_url: "/ss-img/9003.svg", preview_url: "/ss-img/9003.svg", color: "#b86b3a", video: { status: "ready", duration: 0.6, width: 320, height: 180, fps: 25, codec: "h264", hdr: null, playable: true, parts: [{ url: "/ss-vid/9003.mp4", duration: 0.6 }] } },
      { id: 9004, taken: { at: "2024-06-03T12:00:00+08:00", source: "camera", inferred: false }, width: 1600, height: 1067, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0, description: null, place_name: "香格里拉", place_inferred: false, small_url: "/ss-img/9004.svg", thumb_url: "/ss-img/9004.svg", preview_url: "/ss-img/9004.svg", color: "#685496" },
    ];
    await sp.route("**/ss-img/*.svg", async route => {
      const m = /\/(\d+)\.svg/.exec(route.request().url());
      const id = Number(m?.[1] ?? 1);
      const colors = ["#3b76a8", "#4d8a68", "#b86b3a", "#685496"];
      const c = colors[id % colors.length];
      await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900"><rect width="600" height="900" fill="${c}"/></svg>` });
    });
    if (mp4Bytes) {
      await sp.route("**/ss-vid/*.mp4", async route => {
        await route.fulfill({ status: 200, contentType: "video/mp4", body: mp4Bytes });
      });
    }
    await sp.route("**/api/v1/photos/timeline*", async route => {
      await route.fulfill({ json: { total: fixturePhotos.length, has_videos: true, months: [{ month: "2024-06", count: fixturePhotos.length }] } });
    });
    await sp.route("**/api/v1/photos?*", async route => {
      await route.fulfill({ json: { photos: fixturePhotos, next_cursor: null, total: fixturePhotos.length, has_videos: true } });
    });

    // 竖图两张在横屏上并排，推测地点带虚线样式与“推测的地点”标识
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator(".slideshow .ss-pair img").nth(1).waitFor();
    assert.equal(await sp.locator(".slideshow .ss-pair img").count(), 2, "横屏上相邻两张竖图应并排显示");
    assert.equal(await sp.locator(".ss-caption .ss-guess", { hasText: "推测的地点" }).count(), 1);

    // 切到视频：默认只显示封面，不创建 video 元素
    await sp.keyboard.press("ArrowRight");
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9003"] img').waitFor();
    assert.equal(await sp.locator(".slideshow video").count(), 0, "默认视频只显示封面");

    // 开启“也放视频”：静音播放，放完自动切到下一张（9004）
    if (mp4Bytes) {
      await sp.getByRole("button", { name: "播放设置" }).click();
      await sp.getByRole("switch", { name: /也放视频/ }).click();
      await sp.keyboard.press("Escape");
      await sp.locator(".slideshow video").waitFor();
      assert.equal(await sp.evaluate(() => document.querySelector(".slideshow video")?.muted), true, "视频应静音播放");
      await sp.locator('.slideshow .ss-layer[data-slide-ids="9004"]').waitFor({ timeout: 8000 });
    } else {
      await sp.keyboard.press("ArrowRight");
      await sp.locator('.slideshow .ss-layer[data-slide-ids="9004"]').waitFor();
    }

    // 断网恢复：/api/v1/health 与图片同时断连，停在 9101 并提示；恢复后自动切到 9102
    const netPhotos = [
      { ...fixturePhotos[3], id: 9101, preview_url: "/ss-img/9101.svg", small_url: "/ss-img/9101.svg", thumb_url: "/ss-img/9101.svg" },
      { ...fixturePhotos[3], id: 9102, preview_url: "/ss-img/9102.svg", small_url: "/ss-img/9102.svg", thumb_url: "/ss-img/9102.svg" },
      { ...fixturePhotos[3], id: 9103, preview_url: "/ss-img/9103.svg", small_url: "/ss-img/9103.svg", thumb_url: "/ss-img/9103.svg" },
    ];
    let blockNext = true;
    await sp.unroute("**/ss-img/*.svg");
    await sp.route("**/ss-img/*.svg", async route => {
      if (blockNext && route.request().url().includes("9102")) return route.abort("internetdisconnected");
      await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"><rect width="800" height="600" fill="#3a6b8c"/></svg>` });
    });
    await sp.route("**/api/v1/health", async route => {
      if (blockNext) return route.abort("internetdisconnected");
      await route.fulfill({ status: 200, json: { ok: true } });
    });
    await sp.unroute("**/api/v1/photos?*");
    await sp.route("**/api/v1/photos?*", async route => {
      await route.fulfill({ json: { photos: netPhotos, next_cursor: null, total: netPhotos.length } });
    });
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9101"] img').waitFor();
    await sp.locator(".ss-status", { hasText: "网络已断开，恢复后继续" }).waitFor({ timeout: 8000 });
    assert.equal(await sp.locator(".slideshow .ss-layer").last().getAttribute("data-slide-ids"), "9101", "断网时应停在当前这张");
    blockNext = false;
    await sp.evaluate(() => window.dispatchEvent(new Event("online")));
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9102"] img').waitFor({ timeout: 6000 });
    assert.equal(await sp.locator(".ss-status").count(), 0);
    await sp.unroute("**/api/v1/health");

    // 坏图跳过与整轮坏图进空态：/api/v1/health 正常时单张 404 直接跳到下一张，不误报断网；全坏图进空态不死循环
    await sp.unroute("**/ss-img/*.svg");
    await sp.route("**/ss-img/*.svg", async route => {
      if (route.request().url().includes("9102")) return route.fulfill({ status: 404, body: "missing" });
      await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"><rect width="800" height="600" fill="#3a6b8c"/></svg>` });
    });
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9101"] img').waitFor();
    await sp.keyboard.press("ArrowRight");
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9103"] img').waitFor({ timeout: 5000 });
    assert.equal(await sp.locator(".ss-status").count(), 0, "单张坏图不应误报网络已断开");

    await sp.unroute("**/ss-img/*.svg");
    await sp.route("**/ss-img/*.svg", route => route.fulfill({ status: 404, body: "missing" }));
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator(".ss-empty", { hasText: "没有可以播放的照片" }).waitFor({ timeout: 5000 });
    assert.equal(await sp.locator(".ss-controls").count(), 0, "空态不渲染底部隐藏工具栏");

    // 播放途中列表变空：多页列表第一页 8 张，播到剩余不足 6 张时服务端变空，请求次数有上限且退出后不再发请求
    await sp.unroute("**/ss-img/*.svg");
    await sp.route("**/ss-img/*.svg", async route => {
      await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600"><rect width="800" height="600" fill="#3a6b8c"/></svg>` });
    });
    const page1Photos = Array.from({ length: 8 }, (_, i) => ({
      ...fixturePhotos[3], id: 9401 + i,
      preview_url: `/ss-img/${9401 + i}.svg`, small_url: `/ss-img/${9401 + i}.svg`, thumb_url: `/ss-img/${9401 + i}.svg`,
    }));
    let listEmptied = false;
    let photoApiCalls = 0, slideCalls = 0;
    await sp.unroute("**/api/v1/photos?*");
    await sp.route("**/api/v1/photos?*", async route => {
      photoApiCalls++;
      // 顺序播放的轮播不带 month；带 month 的是后面照片墙自己在取（整理期间退出轮播后会原地刷新一次）
      if (!new URL(route.request().url()).searchParams.has("month")) slideCalls++;
      if (listEmptied) return route.fulfill({ json: { photos: [], next_cursor: null, total: 0 } });
      return route.fulfill({ json: { photos: page1Photos, next_cursor: "p2", total: 20 } });
    });
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9401"] img').waitFor();
    listEmptied = true;
    for (let i = 1; i < 8; i++) {
      await sp.keyboard.press("ArrowRight");
      await sp.locator(`.slideshow .ss-layer[data-slide-ids="${9401 + i}"] img`).waitFor();
    }
    await sp.keyboard.press("ArrowRight");
    await sp.locator(".ss-empty", { hasText: "没有可以播放的照片" }).waitFor({ timeout: 5000 });
    assert.ok(photoApiCalls <= 8, `列表变空时请求数应有上限，实际 ${photoApiCalls}`);
    await sp.keyboard.press("Escape");
    await sp.locator(".slideshow").waitFor({ state: "detached" });
    const afterExitCalls = slideCalls;
    await sp.waitForTimeout(300);
    assert.equal(slideCalls, afterExitCalls, "退出轮播后轮播不应再发 /api/v1/photos 请求");

    // 控制条 3 秒隐藏后 visibility:hidden 且焦点回根容器，按 Enter 暂停不误触隐藏设置按钮
    await sp.unroute("**/api/v1/photos?*");
    await sp.route("**/api/v1/photos?*", async route => {
      await route.fulfill({ json: { photos: netPhotos, next_cursor: null, total: netPhotos.length } });
    });
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9101"] img').waitFor();
    await sp.keyboard.press("ArrowUp");
    await sp.locator(".ss-controls.visible").waitFor();
    await sp.getByRole("button", { name: "播放设置" }).focus();
    await sp.waitForTimeout(3300);
    const hiddenCheck = await sp.evaluate(() => {
      const ctrl = document.querySelector(".ss-controls");
      return {
        vis: ctrl ? getComputedStyle(ctrl).visibility : null,
        insideCtrl: ctrl ? ctrl.contains(document.activeElement) : false,
      };
    });
    assert.equal(hiddenCheck.vis, "hidden", "隐藏时工具栏应为 visibility: hidden");
    assert.equal(hiddenCheck.insideCtrl, false, "隐藏时焦点不应留在隐藏工具栏按钮上");
    await sp.keyboard.press("Enter");
    assert.equal(await sp.getByRole("button", { name: "继续播放" }).getAttribute("aria-pressed"), "true", "隐藏后按 Enter 应暂停播放而非误触隐藏按钮");
    assert.equal(await sp.getByRole("radio", { name: "10 秒" }).count(), 0, "按 Enter 不应误打开设置浮层");
    await sp.waitForTimeout(3300);
    await sp.keyboard.press("Tab");
    await sp.waitForFunction(() => document.activeElement?.closest(".ss-controls"), null, { timeout: 2000 });

    // 目录同时有直属照片与子文件夹时，点播放包含子文件夹（include_subfolders=true）
    let folderPlayUrl = "";
    await sp.route("**/api/v1/folders/*/children*", async route => {
      await route.fulfill({
        json: {
          folder_id: 1, dir: "", status: "online", photos: 5, direct_photos: 1, has_videos: false,
          children: [{ name: "sub", dir: "sub", photos: 4, direct_photos: 4, has_children: false, has_videos: false, cover_photo_id: 9101, cover_thumb_url: "/ss-img/9101.svg" }],
        },
      });
    });
    await sp.unroute("**/api/v1/photos?*");
    await sp.route("**/api/v1/photos?*", async route => {
      const u = route.request().url();
      if (u.includes("include_subfolders=true")) folderPlayUrl = u;
      await route.fulfill({ json: { photos: netPhotos, next_cursor: null, total: netPhotos.length } });
    });
    await sp.goto(`${address.url}/?view=folders`);
    await sp.getByRole("button", { name: "播放" }).click();
    await sp.locator('.slideshow .ss-layer[data-slide-ids="9101"] img').waitFor();
    assert.ok(folderPlayUrl.includes("include_subfolders=true"), `含子文件夹的目录播放应带上 include_subfolders=true，实际 ${folderPlayUrl}`);
    await sp.unroute("**/api/v1/folders/*/children*");

    // 300 张长时间播放：连续切换 300 次跨页循环，图片 DOM 节点数始终保持不变
    const many = Array.from({ length: 320 }, (_, i) => ({
      id: 10000 + i,
      taken: { at: "2024-06-01T10:00:00+08:00", source: "camera", inferred: false },
      width: 1200, height: 800, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0,
      description: null, place_name: null, place_inferred: false,
      small_url: realPreviewUrl, thumb_url: realPreviewUrl, preview_url: `/ss-many/${i}.svg`, color: "#2d526e",
    }));
    await sp.route("**/ss-many/*.svg", async route => {
      await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="80" height="60"><rect width="80" height="60" fill="#2d526e"/></svg>` });
    });
    await sp.unroute("**/api/v1/photos?*");
    await sp.route("**/api/v1/photos?*", async route => {
      const u = new URL(route.request().url());
      const start = Number(u.searchParams.get("cursor") ?? 0);
      const limit = Number(u.searchParams.get("limit") ?? 200);
      const slice = many.slice(start, start + limit);
      const next = start + slice.length < many.length ? String(start + slice.length) : null;
      await route.fulfill({ json: { photos: slice, next_cursor: next, total: many.length } });
    });
    await sp.goto(`${address.url}/starred?play=1`);
    await sp.locator('.slideshow .ss-layer[data-slide-ids="10000"] img').waitFor();
    await sp.keyboard.press(" "); // 暂停自动计时，用右键连续播 300 张
    const initialImgs = await sp.locator(".slideshow img").count();
    assert.equal(initialImgs, 1);
    for (let step = 1; step <= 300; step++) {
      await sp.keyboard.press("ArrowRight");
      await sp.locator(`.slideshow .ss-layer[data-slide-ids="${10000 + step}"] img`).waitFor();
    }
    const after300Imgs = await sp.locator(".slideshow img").count();
    assert.equal(after300Imgs, initialImgs, `放 300 张后图片节点数不应增长：${initialImgs} -> ${after300Imgs}`);

    // 4）四种屏幕（1920×1080、844×390、1024×768、390×844）× 横图、小图、单张竖图、全景长图、并排竖图：
    //    用与 slide3.mjs 相同的量法验证不超出屏幕、不变形裁切，且宽或高有一边贴满所在区域
    const fitFixtures = [
      { id: 9201, w: 1500, h: 1000, label: "3:2横图", color: "#356a96", place: "大理", inferred: true },
      { id: 9202, w: 360, h: 270, label: "4:3小图", color: "#4e7c59", place: "丽江", inferred: false },
      { id: 9203, w: 800, h: 1200, label: "2:3单张竖图", color: "#9c6244", place: "香格里拉", inferred: false },
      { id: 9204, w: 2400, h: 600, label: "4:1全景长图", color: "#5f528c", place: "茶卡盐湖", inferred: false },
      { id: 9205, w: 800, h: 1200, label: "并排竖图A", color: "#2f6a9e", place: "大理", inferred: true },
      { id: 9206, w: 900, h: 1350, label: "并排竖图B", color: "#3f7d58", place: "大理", inferred: true },
    ];
    const fitById = new Map(fitFixtures.map(x => [x.id, x]));
    const fitList = fitFixtures.map(x => ({
      id: x.id,
      taken: { at: "2024-06-01T10:00:00+08:00", source: "camera", inferred: false },
      width: x.w, height: x.h, starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0,
      description: x.label, place_name: x.place, place_inferred: x.inferred,
      small_url: `/ss-fit/${x.id}.svg`, thumb_url: `/ss-fit/${x.id}.svg`, preview_url: `/ss-fit/${x.id}.svg`, color: x.color,
    }));
    for (const [vw, vh] of [[1920, 1080], [844, 390], [1024, 768], [390, 844]]) {
      const fctx = await browser.newContext({ viewport: { width: vw, height: vh }, locale: "zh-CN", storageState, reducedMotion: "reduce" });
      const fp = await fctx.newPage();
      const fErrors = [];
      fp.on("pageerror", e => fErrors.push(e.message));
      try {
        await fp.addInitScript(() => {
          localStorage.setItem("slideshow.interval", "30");
          localStorage.setItem("slideshow.shuffle", "0");
          localStorage.setItem("slideshow.caption", "1");
          localStorage.setItem("slideshow.video", "0");
        });
        await fp.route("**/ss-fit/*.svg", async route => {
          const id = Number(/\/(\d+)\.svg/.exec(route.request().url())?.[1] ?? 0);
          const item = fitById.get(id);
          const w = item?.w ?? 800, h = item?.h ?? 600, c = item?.color ?? "#356a96";
          await route.fulfill({
            status: 200, contentType: "image/svg+xml",
            body: `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><rect width="${w}" height="${h}" fill="${c}"/><rect x="16" y="16" width="${w - 32}" height="${h - 32}" fill="none" stroke="#ffffff" stroke-width="6" opacity="0.65"/></svg>`,
          });
        });
        await fp.route("**/api/v1/photos/timeline*", async route => {
          await route.fulfill({ json: { total: fitList.length, months: [{ month: "2024-06", count: fitList.length }] } });
        });
        await fp.route("**/api/v1/photos?*", async route => {
          await route.fulfill({ json: { photos: fitList, next_cursor: null, total: fitList.length } });
        });
        await fp.goto(`${address.url}/starred?play=1`);
        const isLandscape = vw > vh * 1.15;
        const expectedSlides = isLandscape
          ? ["9201", "9202", "9203", "9204", "9205,9206"]
          : ["9201", "9202", "9203", "9204", "9205", "9206"];
        for (let i = 0; i < expectedSlides.length; i++) {
          const wantIds = expectedSlides[i];
          if (i > 0) await fp.keyboard.press("ArrowRight");
          await fp.locator(`.slideshow .ss-layer[data-slide-ids="${wantIds}"] img`).first().waitFor();
          await fp.waitForFunction(ids => {
            const imgs = [...document.querySelectorAll(`.slideshow .ss-layer[data-slide-ids="${ids}"] img`)];
            return imgs.length === ids.split(",").length && imgs.every(im => im.complete && im.naturalWidth > 0);
          }, wantIds);
          const metrics = await fp.evaluate(ids => {
            const imgs = [...document.querySelectorAll(`.slideshow .ss-layer[data-slide-ids="${ids}"] img`)];
            const regionW = imgs.length === 2 ? (innerWidth - 12) / 2 : innerWidth;
            const regionH = innerHeight;
            return imgs.map(im => {
              const r = im.getBoundingClientRect();
              const k = im.naturalWidth / im.naturalHeight;
              const f = getComputedStyle(im).objectFit;
              const over = r.right > innerWidth + 1 || r.bottom > innerHeight + 1 || r.top < -1 || r.left < -1;
              const ratioErr = Math.abs(r.width / r.height - k);
              const fills = Math.abs(r.width - regionW) <= 2 || Math.abs(r.height - regionH) <= 2;
              return { over, ratioErr, fills, objectFit: f, left: r.left, right: r.right, w: Math.round(r.width), h: Math.round(r.height), regionW: Math.round(regionW), regionH };
            });
          }, wantIds);
          for (const m of metrics) {
            assert.equal(m.over, false, `${vw}x${vh} [${wantIds}] 图片超出屏幕：${JSON.stringify(m)}`);
            assert.ok(m.ratioErr <= 0.02, `${vw}x${vh} [${wantIds}] 图片比例变形：${JSON.stringify(m)}`);
            assert.equal(m.fills, true, `${vw}x${vh} [${wantIds}] 未贴满所在区域的宽或高：${JSON.stringify(m)}`);
          }
          if (metrics.length === 2) {
            assert.ok(metrics[0].right <= metrics[1].left + 1, `${vw}x${vh} 并排竖图重叠：${JSON.stringify(metrics)}`);
          }
          if (vw === 844 && vh === 390 && i === expectedSlides.length - 1) {
            await fp.locator(".ss-controls.visible").waitFor();
            const overlap = await fp.evaluate(() => {
              const c = document.querySelector(".ss-caption")?.getBoundingClientRect();
              const b = document.querySelector(".ss-controls")?.getBoundingClientRect();
              return c && b ? { cBottom: Math.round(c.bottom), bTop: Math.round(b.top) } : null;
            });
            assert.ok(overlap && overlap.cBottom <= overlap.bTop + 1, `844x390 字幕与控制条重叠：${JSON.stringify(overlap)}`);
          }
          if (process.env.SLIDESHOW_SHOT && i === expectedSlides.length - 1) {
            mkdirSync(process.env.SLIDESHOW_SHOT, { recursive: true });
            await fp.screenshot({ path: join(process.env.SLIDESHOW_SHOT, `fit-${vw}x${vh}.png`) });
          }
        }
      } finally {
        await fctx.close();
      }
      assert.deepEqual(fErrors, []);
    }

    // 按需拍摄视觉验收截图（两套主题 × 深浅 × 手机/横屏平板 + 白色底边高对比测试）
    if (process.env.SLIDESHOW_SHOT) {
      const shotDir = process.env.SLIDESHOW_SHOT;
      mkdirSync(shotDir, { recursive: true });
      for (const look of LOOKS) {
        for (const theme of ["light", "dark"]) {
          for (const [kind, vp] of [["tablet", { width: 1024, height: 768 }], ["phone", { width: 390, height: 844 }]]) {
            const vctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState });
            const vpPage = await vctx.newPage();
            try {
              await vpPage.addInitScript(([l, th]) => {
                localStorage.setItem("look", l);
                localStorage.setItem("theme", th);
                localStorage.setItem("slideshow.interval", "10");
                localStorage.setItem("slideshow.shuffle", "0");
                localStorage.setItem("slideshow.caption", "1");
                localStorage.setItem("slideshow.video", "0");
              }, [look, theme]);
              await vpPage.goto(`${address.url}/`);
              await vpPage.getByRole("button", { name: "播放" }).waitFor();
              await vpPage.locator(".tile img").first().waitFor();
              await vpPage.waitForTimeout(200);
              const ov = await vpPage.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
              assert.ok(ov <= 0, `${look}-${theme}-${kind} 列表页横向溢出 ${ov}px`);
              await vpPage.screenshot({ path: join(shotDir, `entry-${look}-${theme}-${kind}.png`) });
            } finally {
              await vctx.close();
            }
          }
        }
      }
      // 轮播画面截图：横屏平板（竖图并排 + 推测地点、带控制条与设置面板）和手机（单张竖图 + 控制条与字幕避让）
      for (const [kind, vp] of [["tablet", { width: 1024, height: 768 }], ["phone", { width: 390, height: 844 }]]) {
        for (const theme of ["light", "dark"]) {
          const vctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState });
          const vpPage = await vctx.newPage();
          try {
            await vpPage.addInitScript(th => {
              localStorage.setItem("theme", th);
              localStorage.setItem("slideshow.interval", "10");
              localStorage.setItem("slideshow.shuffle", "0");
              localStorage.setItem("slideshow.caption", "1");
              localStorage.setItem("slideshow.video", "0");
            }, theme);
            await vpPage.route("**/ss-img/*.svg", async route => {
              const isFirst = route.request().url().includes("9001");
              const bg = isFirst ? "#2f6a9e" : "#3f7d58";
              const accent = isFirst ? "#f4c97a" : "#e8b47c";
              await route.fulfill({ status: 200, contentType: "image/svg+xml", body: `<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900"><rect width="600" height="900" fill="${bg}"/><circle cx="300" cy="340" r="140" fill="${accent}" opacity="0.88"/><rect x="80" y="560" width="440" height="220" rx="24" fill="#18222c" opacity="0.35"/><rect x="12" y="12" width="576" height="876" fill="none" stroke="#ffffff" stroke-width="4" opacity="0.5"/></svg>` });
            });
            await vpPage.route("**/api/v1/photos/timeline*", async route => {
              await route.fulfill({ json: { total: fixturePhotos.length, months: [{ month: "2024-06", count: fixturePhotos.length }] } });
            });
            await vpPage.route("**/api/v1/photos?*", async route => {
              await route.fulfill({ json: { photos: fixturePhotos, next_cursor: null, total: fixturePhotos.length } });
            });
            await vpPage.goto(`${address.url}/starred?play=1`);
            await vpPage.locator(".slideshow .ss-layer img").first().waitFor();
            await vpPage.waitForTimeout(600);
            if (theme === "dark") {
              await vpPage.screenshot({ path: join(shotDir, `play-clean-${kind}.png`) });
            }
            await vpPage.mouse.move(160, 180);
            await vpPage.mouse.move(220, 210);
            await vpPage.locator(".ss-controls.visible").waitFor();
            await vpPage.waitForTimeout(250);
            if (theme === "dark") {
              await vpPage.screenshot({ path: join(shotDir, `play-controls-${kind}.png`) });
            }
            await vpPage.getByRole("button", { name: "播放设置" }).click();
            await vpPage.getByRole("radio", { name: "10 秒" }).waitFor();
            await vpPage.waitForTimeout(200);
            await vpPage.screenshot({ path: join(shotDir, `play-settings-${theme}-${kind}.png`) });
          } finally {
            await vctx.close();
          }
        }
        // 底部纯白色照片截图：验证字幕与控制条压在亮白底部上的清晰对比度
        const wctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState });
        const wp = await wctx.newPage();
        try {
          await wp.addInitScript(() => {
            localStorage.setItem("slideshow.interval", "30");
            localStorage.setItem("slideshow.shuffle", "0");
            localStorage.setItem("slideshow.caption", "1");
            localStorage.setItem("slideshow.video", "0");
          });
          const wPhoto = {
            id: 9301, taken: { at: "2024-12-20T10:00:00+08:00", source: "camera", inferred: false },
            width: kind === "tablet" ? 1200 : 800, height: kind === "tablet" ? 900 : 1200,
            starred: false, available: true, has_raw: false, adjusted: false, edited: false, burst: 0,
            description: "雪地白色底边", place_name: "哈尔滨", place_inferred: true,
            small_url: "/ss-white.svg", thumb_url: "/ss-white.svg", preview_url: "/ss-white.svg", color: "#e8eef5",
          };
          await wp.route("**/ss-white.svg", async route => {
            const w = wPhoto.width, h = wPhoto.height;
            await route.fulfill({
              status: 200, contentType: "image/svg+xml",
              body: `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><rect width="${w}" height="${Math.round(h * 0.45)}" fill="#8ab8e6"/><rect y="${Math.round(h * 0.45)}" width="${w}" height="${h - Math.round(h * 0.45)}" fill="#ffffff"/></svg>`,
            });
          });
          await wp.route("**/api/v1/photos/timeline*", async route => {
            await route.fulfill({ json: { total: 1, months: [{ month: "2024-12", count: 1 }] } });
          });
          await wp.route("**/api/v1/photos?*", async route => {
            await route.fulfill({ json: { photos: [wPhoto], next_cursor: null, total: 1 } });
          });
          await wp.goto(`${address.url}/starred?play=1`);
          await wp.locator(".slideshow .ss-layer img").waitFor();
          await wp.mouse.move(160, 180);
          await wp.mouse.move(220, 210);
          await wp.locator(".ss-controls.visible").waitFor();
          await wp.waitForTimeout(250);
          await wp.screenshot({ path: join(shotDir, `play-white-bottom-${kind}.png`) });
        } finally {
          await wctx.close();
        }
      }
    }
  } finally {
    await ssCtx.close();
  }
  assert.deepEqual(spErrors, []);
  assert.deepEqual(errors, []);
});

test("截图和证件自动归档：筛选三态、大图归档按钮、批量归档和取消、设置开关（真服务端）", async () => {
  const tuckDir = mkdtempSync(join(tmpdir(), "pinejay-tuck-e2e-"));
  const photoRoot = join(tuckDir, "photos");
  const dataDir = join(tuckDir, "data");
  let tuckServer = null;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from PIL import Image
sys.path.insert(0, "tests")
from conftest import make_photo
root = Path(sys.argv[1])
for i in range(3):
    make_photo(root / f"trip/normal_{i}.jpg", seed=300 + i, taken=f"2024-05-0{i + 1}T10:00:00", make="Canon", model="R6")
make_photo(root / "shots/Screenshot_20240505.jpg", seed=310, size=(360, 640), taken=None, make=None, model=None)
(root / "shots").mkdir(parents=True, exist_ok=True)
Image.new("RGB", (300, 600), (40, 120, 200)).save(root / "shots/IMG_long.png", format="PNG")
`, photoRoot], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", photoRoot], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "scan"], { cwd: SERVER });
    // 给收起的截屏图写入一个仅出现在收起照片里的人物，供验证人物页全收起空状态
    // 同时把全部照片记为已扫脸，防止后台 people.run 重扫纯色合成图时把这里写入的假人脸删掉
    execFileSync("uv", ["run", "python", "-c", `
import sys, numpy as np
from pathlib import Path
from pinejay.config import Config
from pinejay.store import Store, now
from pinejay import people, settings
store = Store(Config(Path(sys.argv[1])))
with store.tx() as c:
    cid = c.execute("SELECT content_id FROM photos WHERE stem='img_long'").fetchone()[0]
    pid = c.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('截屏小人', 0, ?)", (now(),)).lastrowid
    c.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.4, 0.4, 0.9, ?, ?)",
              (cid, np.ones(128, dtype=np.float32).tobytes(), pid))
    c.executemany("INSERT OR REPLACE INTO face_scans(content_id, model) VALUES(?, ?)",
                  [(r[0], people.MODEL) for r in c.execute("SELECT id FROM contents").fetchall()])
settings.update(store, {"people_enabled": True})
store.close()
`, dataDir], { cwd: SERVER });

    tuckServer = spawn("uv", ["run", "pinejay", "--data-dir", dataDir, "serve", "--host", "127.0.0.1", "--port", "0"], {
      cwd: SERVER,
      stdio: ["ignore", "pipe", "ignore"],
      env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/", PINEJAY_MODEL_URL: "http://127.0.0.1:1/{name}" },
    });
    const openUrl = await new Promise((resolve, reject) => {
      let buf = "";
      tuckServer.stdout.on("data", chunk => {
        buf += String(chunk);
        const m = buf.match(/http:\/\/127\.0\.0\.1:\d+\/open\?token=\S+/);
        if (m) resolve(m[0]);
      });
      tuckServer.once("exit", code => reject(new Error(`tuck server exited early: ${code}`)));
    });
    const baseUrl = new URL(openUrl).origin;

    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    const p = await ctx.newPage();
    const tuckErrors = [];
    p.on("pageerror", e => tuckErrors.push(e.message));
    const shotDir = process.env.TUCK_SHOT;
    if (shotDir) mkdirSync(shotDir, { recursive: true });
    try {
      await p.goto(openUrl);
      await p.locator(".tile img").first().waitFor();
      await p.locator(".title", { hasText: "3 张" }).waitFor();
      assert.equal(await p.locator(".tile").count(), 3);

      // 人物照片全被收起时，人物页显示明确引导文案而非“正在准备这张照片”
      await p.goto(`${baseUrl}/people/1`);
      await p.getByRole("heading", { name: "这个人的照片都归档了，可以在筛选里选“只看归档”" }).waitFor();
      assert.equal(await p.getByText("正在准备这张照片").count(), 0);
      await p.goto(baseUrl);
      await p.locator(".title", { hasText: "3 张" }).waitFor();

      // 打开筛选：看到“归档的照片”与“已归档 2 张”
      await p.getByRole("button", { name: "筛选" }).click();
      await p.getByText("归档的照片").waitFor();
      await p.getByText("已归档 2 张").waitFor();
      if (shotDir) {
        await p.waitForTimeout(150);
        await p.screenshot({ path: join(shotDir, "filter-tabs-light-desktop.png"), animations: "disabled" });
      }

      // 切到“只看归档” -> 看到 2 张截图
      await p.getByRole("radio", { name: "只看归档" }).click();
      await p.locator(".title", { hasText: "2 张" }).waitFor();
      await p.locator(".tile img").first().waitFor();
      assert.equal(await p.locator(".tile").count(), 2);
      await p.keyboard.press("Escape");

      // 打开第一张截图大图 -> 工具条显示“取消归档” -> 点它 -> 列表剩 1 张
      await p.locator(".tile .open").first().click();
      await p.locator(".stage > img").waitFor();
      const back = p.locator(".vbar").getByRole("button", { name: "取消归档" });
      await back.waitFor();
      if (shotDir) {
        await p.waitForTimeout(150);
        await p.screenshot({ path: join(shotDir, "viewer-tabs-light-desktop.png"), animations: "disabled" });
      }
      const first = p.url();
      await back.click();
      await p.getByText("已取消归档").waitFor();
      await p.waitForFunction(u => location.href !== u, first); // 这张不在“只看归档”里了，接着看下一张
      await p.keyboard.press("Escape");
      await p.locator(".viewer").waitFor({ state: "detached" });
      await p.locator(".title", { hasText: "1 张" }).waitFor();

      // 切回默认“不显示” -> 照片墙变成 4 张；再切到“一起显示” -> 5 张
      await p.getByRole("button", { name: /筛选/ }).click();
      await p.getByText("已归档 1 张").waitFor();
      await p.getByRole("radio", { name: "不显示" }).click();
      await p.locator(".title", { hasText: "4 张" }).waitFor();
      await p.getByRole("radio", { name: "一起显示" }).click();
      await p.locator(".title", { hasText: "5 张" }).waitFor();
      await p.getByRole("radio", { name: "不显示" }).click();
      await p.locator(".title", { hasText: "4 张" }).waitFor();
      await p.keyboard.press("Escape");

      // 多选 2 张批量“归档” -> 墙上剩 2 张
      for (const i of [0, 1]) {
        await p.locator(".tile").nth(i).hover();
        await p.locator(".tile .pick").nth(i).click();
      }
      await p.locator(".bar").getByRole("button", { name: "归档", exact: true }).click();
      await p.getByText("已归档，不再显示在照片墙").waitFor();
      await p.locator(".title", { hasText: "2 张" }).waitFor();

      // 切到“只看归档”后多选 2 张批量“取消归档” -> 剩 1 张归档
      await p.getByRole("button", { name: /筛选/ }).click();
      await p.getByText("已归档 3 张").waitFor();
      await p.getByRole("radio", { name: "只看归档" }).click();
      await p.locator(".title", { hasText: "3 张" }).waitFor();
      await p.keyboard.press("Escape");
      for (const i of [0, 1]) {
        await p.locator(".tile").nth(i).hover();
        await p.locator(".tile .pick").nth(i).click();
      }
      await p.locator(".bar").getByRole("button", { name: "取消归档" }).click();
      await p.getByText("已取消归档").waitFor();
      await p.locator(".title", { hasText: "1 张" }).waitFor();

      // 相册页标题旁有【归档】入口 -> 归档页列出全部归档照片，筛选里不再重复给“归档的照片”
      await p.getByRole("link", { name: "相册" }).click();
      await p.getByRole("button", { name: "归档 1", exact: true }).click();
      await p.getByRole("heading", { name: "归档", exact: true }).waitFor();
      assert.equal(new URL(p.url()).pathname, "/archive");
      assert.equal(await p.getByRole("link", { name: "相册" }).getAttribute("aria-current"), "page");
      await p.locator(".title", { hasText: "1 张" }).waitFor();
      await p.getByText("归档的照片不出现在照片墙").waitFor();
      await p.getByRole("button", { name: "筛选" }).click();
      await p.getByText("相机", { exact: true }).waitFor();
      assert.equal(await p.getByRole("radio", { name: "只看归档" }).count(), 0);
      await p.keyboard.press("Escape");

      // 在归档页取消最后一张 -> 空状态；撤销后回来，相册页的张数跟着变
      await p.locator(".tile .open").first().click();
      await viewerMenu(p, "取消归档");
      await p.locator(".viewer").waitFor({ state: "detached" });
      await p.getByRole("heading", { name: "没有归档的照片" }).waitFor();
      await p.locator('[data-sonner-toast][data-front="true"]').getByRole("button", { name: "撤销" }).click(); // 前面几步的提示还叠在下面
      await p.locator(".title", { hasText: "1 张" }).waitFor();
      await p.locator(".tile img").first().waitFor();

      // 在归档页里搜索，只找归档的
      await p.getByRole("searchbox").fill("png");
      await p.keyboard.press("Enter");
      await p.waitForURL(u => u.pathname === "/search" && u.searchParams.get("tucked") === "only");
      await p.goto(`${baseUrl}/albums`);
      await p.getByRole("button", { name: "归档 1", exact: true }).waitFor();

      // 文件夹视图下 5 张照常全部出现；点击全屏轮播时请求必带 tucked=hide，不把截图播上大屏
      await p.goto(`${baseUrl}/?view=folders`);
      await p.locator(".title", { hasText: "5 张" }).waitFor();
      const ssReqPromise = p.waitForRequest(req => req.url().includes("/api/v1/photos?") && req.url().includes("tucked=hide"));
      await p.getByRole("button", { name: "播放" }).click();
      const ssReq = await ssReqPromise;
      assert.ok(new URL(ssReq.url()).searchParams.get("tucked") === "hide");
      await p.locator(".slideshow").waitFor();
      await p.keyboard.press("Escape");
      await p.locator(".slideshow").waitFor({ state: "detached" });

      // 筛选只看截图后切换视图与搜索都保留 tucked=only
      await p.goto(`${baseUrl}/?tucked=only`);
      await p.locator(".title", { hasText: "1 张" }).waitFor();
      await p.getByRole("radio", { name: "文件夹" }).click();
      await p.waitForFunction(() => new URL(location.href).searchParams.get("tucked") === "only");
      await p.getByRole("radio", { name: "日", exact: true }).click();
      await p.waitForFunction(() => new URL(location.href).searchParams.get("tucked") === "only");

      // 设置里关闭“自动归档截图和证件” -> 照片墙 5 张，筛选里不显示“归档的照片”
      await p.getByRole("link", { name: "设置" }).click();
      const tuckSwitch = p.getByRole("switch", { name: "自动归档截图和证件" });
      await tuckSwitch.waitFor();
      assert.equal(await tuckSwitch.getAttribute("aria-checked"), "true");
      if (shotDir) {
        await tuckSwitch.scrollIntoViewIfNeeded();
        await p.waitForTimeout(150);
        await p.screenshot({ path: join(shotDir, "settings-tabs-light-desktop.png"), animations: "disabled" });
      }
      await tuckSwitch.click();
      await p.waitForFunction(() => document.querySelector("#sw-tuck")?.getAttribute("aria-checked") === "false");
      await p.getByRole("link", { name: "照片" }).click();
      await p.locator(".title", { hasText: "5 张" }).waitFor();
      await p.getByRole("button", { name: "筛选" }).click();
      await p.getByText("相机", { exact: true }).waitFor();
      assert.equal(await p.getByText("归档的照片").count(), 0, "关闭开关后筛选里不应显示归档的照片");
      await p.keyboard.press("Escape");
      await p.getByRole("link", { name: "相册" }).click();
      await p.getByRole("button", { name: "新建相册" }).waitFor();
      assert.equal(await p.getByRole("button", { name: /^归档/ }).count(), 0, "关闭开关后相册页不应显示归档入口");

      // 重新开启并按需做双主题 × 深浅 × 桌面/手机截图与横向溢出检查
      await p.getByRole("link", { name: "设置" }).click();
      await p.getByRole("switch", { name: "自动归档截图和证件" }).click();
      await p.waitForFunction(() => document.querySelector("#sw-tuck")?.getAttribute("aria-checked") === "true");
      if (shotDir) {
        const state = await ctx.storageState();
        for (const look of LOOKS) {
          for (const theme of ["light", "dark"]) {
            for (const [kind, vp] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 390, height: 844 }]]) {
              const c1 = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState: state });
              const p1 = await c1.newPage();
              try {
                await p1.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); }, [look, theme]);
                await p1.goto(baseUrl);
                await p1.locator(".tile img").first().waitFor();
                await p1.getByRole("button", { name: "筛选" }).click();
                await p1.getByText("归档的照片").waitFor();
                await p1.waitForTimeout(150);
                const ov = await p1.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
                assert.ok(ov <= 0, `tuck-${look}-${theme}-${kind} 横向溢出 ${ov}px`);
                await p1.screenshot({ path: join(shotDir, `tuck-filter-${look}-${theme}-${kind}.png`), animations: "disabled" });
                for (const [route, ready] of [["albums", ".title button"], ["archive", ".tile img"]]) {
                  await p1.goto(`${baseUrl}/${route}`);
                  await p1.locator(ready).first().waitFor();
                  await p1.waitForTimeout(150);
                  const wide = await p1.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
                  assert.ok(wide <= 0, `${route}-${look}-${theme}-${kind} 横向溢出 ${wide}px`);
                  await p1.screenshot({ path: join(shotDir, `${route}-${look}-${theme}-${kind}.png`), animations: "disabled" });
                }
              } finally { await c1.close(); }
            }
          }
        }
      }
      assert.deepEqual(tuckErrors, []);
    } finally {
      await ctx.close();
    }
  } finally {
    if (tuckServer) {
      const done = new Promise(resolve => tuckServer.once("exit", resolve));
      tuckServer.kill("SIGTERM");
      await done;
    }
    rmSync(tuckDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("往年今天与人物同框：首页回忆条收起记住与大图独立翻页、人物页同框叠加与存成自动相册及双主题深浅桌面手机截图", async () => {
  const mDir = mkdtempSync(join(tmpdir(), "pinejay-memories-e2e-"));
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { credentials: "same-origin", headers: opt?.body ? { "Content-Type": "application/json" } : {}, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);
  const waitIdle = async () => {
    for (let i = 0; i < 120; i++) {
      const s = (await req("/api/v1/scan")).body;
      if (!s.running && !s.video?.running && s.last_finished) return;
      await page.waitForTimeout(100);
    }
    throw new Error("扫描超时");
  };
  let folderId = null;
  let createdAlbumId = null;
  let seededPeopleIds = [];
  try {
    // 合成当前设备本地月日在往年（1 年前、3 年前、5 年前）的照片，用于“往年今天”和“同框”
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    const yNow = now.getFullYear(), mm = pad(now.getMonth() + 1), dd = pad(now.getDate());
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo

root, y_now, mm, dd = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
# 闰年 02-29 若往年非闰年则落到 02-28
def day_for(y):
    if mm == "02" and dd == "29" and not (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)):
        return f"{y}-02-28"
    return f"{y}-{mm}-{dd}"

make_photo(root / "m1.jpg", seed=701, taken=f"{day_for(y_now - 1)}T10:00:00", gps=(30.25, 120.17), size=(320, 240))
make_photo(root / "m2.jpg", seed=702, taken=f"{day_for(y_now - 1)}T15:00:00", gps=(30.25, 120.17), size=(320, 240))
make_photo(root / "m3.jpg", seed=703, taken=f"{day_for(y_now - 3)}T11:30:00", gps=(35.01, 135.77), size=(320, 240))
make_photo(root / "m4.jpg", seed=704, taken=f"{day_for(y_now - 5)}T09:15:00", gps=(39.90, 116.40), size=(320, 240))
`, mDir, String(yNow), mm, dd], { cwd: SERVER });

    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: mDir, name: "往年与同框" }) });
    assert.equal(added.status, 201, JSON.stringify(added));
    folderId = added.body.id;
    await waitIdle();

    // 1. 首页顶部显示“往年今天”，写出“1 年前”“3 年前”和地点；点开大图只在这排左右翻；可收起并记住；加筛选后隐藏
    await home();
    await page.evaluate(() => localStorage.removeItem("memories"));
    await page.reload();
    const memSection = page.locator("section.memories");
    await memSection.waitFor();
    await memSection.locator(".memories-title", { hasText: "往年今天" }).waitFor();
    const cards = memSection.locator(".memory-card");
    const cardCount = await cards.count();
    assert.ok(cardCount >= 4, `往年今天至少应有 4 张，实际 ${cardCount}`);
    await memSection.locator(".memory-meta", { hasText: "1 年前" }).first().waitFor();
    await memSection.locator(".memory-meta", { hasText: "3 年前" }).first().waitFor();

    // 点开第一张进入大图，向后翻到这一排末尾后“下一张”禁用（不会翻出这排）
    await cards.first().click();
    await page.locator(".viewer").waitFor();
    for (let i = 1; i < cardCount; i++) {
      await page.keyboard.press("ArrowRight");
      await page.waitForTimeout(80);
    }
    assert.equal(await page.locator(".turn.right").isDisabled(), true, "往年今天大图翻到这一排末尾应停住");
    await page.keyboard.press("Escape");
    await page.locator(".viewer").waitFor({ state: "detached" });

    // 收起后只剩一行小字，刷新后仍然记住收起，再点展开恢复卡片
    await memSection.locator(".memories-toggle", { hasText: "收起" }).click();
    await page.locator("section.memories.collapsed .memories-bar").waitFor();
    assert.equal(await page.locator(".memory-card").count(), 0);
    await page.reload();
    await page.locator("section.memories.collapsed .memories-bar").waitFor();
    await page.locator("section.memories.collapsed .memories-bar").click();
    await page.locator(".memory-card").first().waitFor();

    // 加上筛选条件后，首页“往年今天”不再显示
    await page.goto(`${address.url}/?raw=1`);
    await page.waitForTimeout(200);
    assert.equal(await page.locator("section.memories").count(), 0);

    // 2. 同框：写入 3 位已命名人物与 1 位未命名人物的人脸数据，测同框列表、叠加第三人、不列未命名、存成自动相册
    const seeded = JSON.parse(execFileSync("uv", ["run", "python", "-c", `
import json, sqlite3, sys
import numpy as np
from pathlib import Path
from pinejay.store import now

data_dir, fid = Path(sys.argv[1]), int(sys.argv[2])
conn = sqlite3.connect(data_dir / "library.db")
conn.execute("ATTACH DATABASE ? AS u", (str(data_dir / "user.db"),))
cids = [r[0] for r in conn.execute("SELECT content_id FROM photos WHERE folder_id=? ORDER BY id", (fid,))]
assert len(cids) == 4, cids
vec = np.ones(128, dtype=np.float32).tobytes()
p1 = conn.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('小满', 0, ?)", (now(),)).lastrowid
p2 = conn.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('阿青', 0, ?)", (now(),)).lastrowid
p3 = conn.execute("INSERT INTO u.people(name, hidden, created_at) VALUES('朵朵', 0, ?)", (now(),)).lastrowid
p4 = conn.execute("INSERT INTO u.people(name, hidden, created_at) VALUES(NULL, 0, ?)", (now(),)).lastrowid
for cid in cids:
    conn.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.1, 0.1, 0.15, 0.15, 0.95, ?, ?)", (cid, vec, p1))
for cid in cids[:3]:
    conn.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.3, 0.1, 0.15, 0.15, 0.95, ?, ?)", (cid, vec, p2))
for cid in cids[:2]:
    conn.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.5, 0.1, 0.15, 0.15, 0.95, ?, ?)", (cid, vec, p3))
for cid in cids:
    conn.execute("INSERT INTO faces(content_id, x, y, w, h, score, vec, person_id) VALUES(?, 0.7, 0.1, 0.15, 0.15, 0.95, ?, ?)", (cid, vec, p4))
conn.commit()
conn.close()
print(json.dumps({"p1": p1, "p2": p2, "p3": p3, "p4": p4}))
`, join(dir, "data"), String(folderId)], { cwd: SERVER, encoding: "utf8" }).trim());
    seededPeopleIds = [seeded.p1, seeded.p2, seeded.p3, seeded.p4];

    await page.goto(`${address.url}/people/${seeded.p1}`);
    const tog = page.locator("section.together");
    await tog.waitFor();
    // 只列已命名的阿青（一起 3 张）和朵朵（一起 2 张），不列未命名
    assert.equal(await tog.locator(".together-card").count(), 2);
    await tog.locator(".together-card", { hasText: "阿青" }).locator(".soft", { hasText: "一起 3 张" }).waitFor();
    await tog.locator(".together-card", { hasText: "朵朵" }).locator(".soft", { hasText: "一起 2 张" }).waitFor();

    // 点阿青：看两人都在的 3 张照片，可再加朵朵
    await tog.locator(".together-card", { hasText: "阿青" }).click();
    await page.locator(".together-chip", { hasText: "阿青" }).waitFor();
    await page.locator(".title", { hasText: "3 张" }).waitFor();
    await tog.locator(".together-card", { hasText: "朵朵" }).locator(".soft", { hasText: "一起 2 张" }).waitFor();

    // 再点朵朵：看三人都在的 2 张照片
    await tog.locator(".together-card", { hasText: "朵朵" }).click();
    await page.locator(".together-chip", { hasText: "朵朵" }).waitFor();
    await page.locator(".title", { hasText: "2 张" }).waitFor();

    // 存成自动相册（条件为三个人都在）
    await tog.getByRole("button", { name: "存成自动相册" }).click();
    const dlg = page.locator('[role="dialog"]');
    await dlg.waitFor();
    await dlg.getByRole("button", { name: "新建" }).click();
    await page.waitForURL(/\/albums\/\d+/);
    createdAlbumId = Number(page.url().split("/").at(-1));
    await page.locator(".title", { hasText: "2 张" }).waitFor();

    // 3. 拍双主题 × 深浅 × 电脑和手机宽度截图，并确认手机宽度无横向溢出
    if (process.env.MEMORIES_SHOT) {
      const shotDir = process.env.MEMORIES_SHOT;
      mkdirSync(shotDir, { recursive: true });
      const state = await page.context().storageState();
      for (const look of LOOKS) {
        for (const theme of ["light", "dark"]) {
          for (const [kind, vp] of [["desktop", { width: 1280, height: 800 }], ["mobile", { width: 390, height: 844 }]]) {
            const ctx = await browser.newContext({ viewport: vp, locale: "zh-CN", storageState: state });
            const p = await ctx.newPage();
            try {
              await p.addInitScript(([l, th]) => { localStorage.setItem("look", l); localStorage.setItem("theme", th); localStorage.setItem("memories", "on"); }, [look, theme]);
              await p.goto(`${address.url}/`);
              await p.locator("section.memories .memory-card img").first().waitFor();
              await p.waitForTimeout(250);
              const ov1 = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
              assert.ok(ov1 <= 0, `memories-${look}-${theme}-${kind} 横向溢出 ${ov1}px`);
              await p.screenshot({ path: join(shotDir, `memories-${look}-${theme}-${kind}.png`) });

              await p.goto(`${address.url}/people/${seeded.p1}`);
              await p.locator("section.together .together-card").first().waitFor();
              await p.waitForTimeout(250);
              const ov2 = await p.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
              assert.ok(ov2 <= 0, `together-${look}-${theme}-${kind} 横向溢出 ${ov2}px`);
              await p.screenshot({ path: join(shotDir, `together-${look}-${theme}-${kind}.png`) });
            } finally {
              await ctx.close();
            }
          }
        }
      }
      // 另拍收起态与同框已选两人态截图
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN", storageState: state });
      const p = await ctx.newPage();
      try {
        await p.addInitScript(() => { localStorage.setItem("look", "tabs"); localStorage.setItem("theme", "light"); localStorage.setItem("memories", "off"); });
        await p.goto(`${address.url}/`);
        await p.locator("section.memories.collapsed").waitFor();
        await p.waitForTimeout(200);
        await p.screenshot({ path: join(shotDir, "memories-collapsed-tabs-light-desktop.png") });
        await p.goto(`${address.url}/people/${seeded.p1}?with=${seeded.p2}`);
        await p.locator(".together-chip", { hasText: "阿青" }).waitFor();
        await p.waitForTimeout(200);
        await p.screenshot({ path: join(shotDir, "together-selected-tabs-light-desktop.png") });
      } finally {
        await ctx.close();
      }
    }
  } finally {
    if (createdAlbumId) await req(`/api/v1/albums/${createdAlbumId}`, { method: "DELETE" }).catch(() => {});
    if (seededPeopleIds.length) {
      execFileSync("uv", ["run", "python", "-c", `
import sqlite3, sys
from pathlib import Path
data_dir = Path(sys.argv[1])
ids = [int(x) for x in sys.argv[2:]]
marks = ",".join("?" * len(ids))
conn = sqlite3.connect(data_dir / "library.db")
conn.execute("ATTACH DATABASE ? AS u", (str(data_dir / "user.db"),))
conn.execute(f"DELETE FROM faces WHERE person_id IN ({marks})", ids)
conn.execute(f"DELETE FROM u.people WHERE id IN ({marks})", ids)
conn.commit()
conn.close()
`, join(dir, "data"), ...seededPeopleIds.map(String)], { cwd: SERVER });
    }
    if (folderId !== null) await req(`/api/v1/folders/${folderId}`, { method: "DELETE" });
    rmSync(mDir, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("从手机传照片：设好收件箱，选 5 张（1 张已有、1 张先失败一次），传完能看到这一批（真服务端）", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-upload-e2e-"));
  const dirs = Object.fromEntries(["photos", "phone", "inbox", "locked", "data"].map(n => [n, join(work, n)]));
  let upServer = null;
  try {
    mkdirSync(dirs.inbox);
    mkdirSync(dirs.locked, { mode: 0o555 });
    execFileSync("uv", ["run", "python", "-c", `
import shutil, sys
from pathlib import Path
from tests.conftest import make_photo
photos, phone = Path(sys.argv[1]), Path(sys.argv[2])
for i in range(3):
    make_photo(photos / f"{i}.jpg", seed=500 + i, taken=f"2024-05-0{i + 1}T10:00:00")
for i in range(4):
    make_photo(phone / f"IMG_000{i}.jpg", seed=600 + i, taken=f"2026-11-0{i + 1}T10:00:00", size=(1600, 1200))
shutil.copyfile(photos / "1.jpg", phone / "IMG_0009.jpg")
`, dirs.photos, dirs.phone], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dirs.data, "add-folder", dirs.photos], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dirs.data, "scan"], { cwd: SERVER });
    upServer = spawn("uv", ["run", "pinejay", "--data-dir", dirs.data, "serve", "--desktop"], { cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" } });
    const { url, token } = await new Promise(resolve => upServer.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));

    const context = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, locale: "zh-CN", userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 27_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Mobile/15E148 Safari/604.1" });
    const p = await context.newPage(), problems = [];
    p.on("pageerror", e => problems.push(e.message));
    try {
      // 用桌面版的选文件夹接口代替在网页里一层层点进临时目录
      await p.addInitScript(() => { window.pinejayDesktop = { chooseFolder: async () => sessionStorage.getItem("pick") }; });
      await p.goto(`${url}/open?token=${token}`);
      await p.locator(".tile img").first().waitFor();
      assert.equal(await p.getByRole("button", { name: "上传" }).count(), 0, "没设收件箱时不该有上传按钮");

      // 不能写的文件夹：说清怎么办，也不会顺带加进库里
      await p.goto(`${url}/settings`);
      const choose = async path => { await p.evaluate(v => sessionStorage.setItem("pick", v), path); await p.getByRole("button", { name: "选文件夹" }).click(); };
      await choose(dirs.locked);
      await p.getByText(/没法往这个文件夹里存照片.*:ro/).waitFor();
      assert.equal(await p.locator(".folders > li").count(), 1);
      await choose(dirs.inbox);
      await p.getByRole("button", { name: "停用" }).waitFor();
      await p.locator(".folders > li").nth(1).waitFor();

      await p.getByRole("link", { name: "照片", exact: true }).click();
      await p.getByRole("button", { name: "上传" }).waitFor();
      const puts = [];
      await p.route("**/api/v1/uploads?*", async route => {
        const name = new URL(route.request().url()).searchParams.get("name");
        puts.push(name);
        if (name === "IMG_0002.jpg" && puts.filter(n => n === name).length === 1) await route.abort("connectionreset");
        else await route.continue();
      });
      const pick = () => p.locator('input[type="file"]').setInputFiles(["0", "1", "2", "3", "9"].map(i => join(dirs.phone, `IMG_000${i}.jpg`)));
      await pick();
      const bar = p.locator(".upload-bar");
      await bar.waitFor();
      // 换到别的页面不中断，也不挡住底部导航
      await p.getByRole("link", { name: "星标" }).click();
      await bar.getByText("传好 4 张，1 张库里已有，跳过").waitFor();
      assert.deepEqual([...puts].sort(), ["IMG_0000.jpg", "IMG_0001.jpg", "IMG_0002.jpg", "IMG_0002.jpg", "IMG_0003.jpg"]);
      const layout = await p.evaluate(() => ({ bar: document.querySelector(".upload-bar").getBoundingClientRect().bottom, nav: document.querySelector(".side").getBoundingClientRect().top, over: document.documentElement.scrollWidth - innerWidth }));
      assert.ok(layout.bar <= layout.nav && layout.over <= 0, JSON.stringify(layout));

      await bar.getByRole("button", { name: "看这次传的" }).click();
      await p.locator(".title", { hasText: "4 张" }).waitFor();
      await p.locator(".tile img").nth(3).waitFor();
      assert.equal(await p.locator(".tile").count(), 4);
      assert.equal(await bar.count(), 0);
      const batches = readdirSync(dirs.inbox);
      assert.equal(batches.length, 1);
      assert.match(batches[0], /^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d$/);
      assert.deepEqual(readdirSync(join(dirs.inbox, batches[0])).sort(), ["IMG_0000.jpg", "IMG_0001.jpg", "IMG_0002.jpg", "IMG_0003.jpg"]);
      assert.deepEqual(readdirSync(dirs.photos).sort(), ["0.jpg", "1.jpg", "2.jpg"], "原来的照片文件夹不能变");

      // 再选一遍同样的，一张都不重复传
      await pick();
      await bar.getByText("5 张库里已有，跳过").waitFor();
      assert.equal(puts.length, 5);
      assert.equal(await bar.getByRole("button", { name: "看这次传的" }).count(), 0);

      // iPhone 传来的是 JPEG：告诉用户怎么传 HEIC 原图；改好以后不再提
      await bar.getByRole("button", { name: "想传 HEIC 原图？" }).click();
      await p.getByText(/“格式”改成“当前”/).waitFor();
      const tip = await p.locator('[data-slot="popover-content"]').boundingBox();
      assert.ok(tip.x >= 0 && tip.x + tip.width <= 390 && tip.y >= 0, JSON.stringify(tip));
      await p.keyboard.press("Escape");
      await p.locator('input[type="file"]').setInputFiles({ name: "IMG_0010.heic", mimeType: "image/heic", buffer: Buffer.from("heic".repeat(500)) });
      await bar.getByText("传好 1 张").waitFor();
      await pick();
      await bar.getByText("5 张库里已有，跳过").waitFor();
      assert.equal(await bar.getByRole("button", { name: "想传 HEIC 原图？" }).count(), 0);
      assert.deepEqual(problems, []);
    } finally {
      await context.close();
    }
  } finally {
    const gone = upServer && new Promise(resolve => upServer.once("exit", resolve));
    upServer?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("拉远看：年里点某月、月里点某张，停在那一天那张照片上；后退两次原样回到年（真服务端，电脑和手机）", async () => {
  const root = join(dir, "far-away");
  const req = (path, init) => page.evaluate(async ([p, opt]) => {
    const r = await fetch(p, { headers: { "Content-Type": "application/json" }, ...opt });
    return { status: r.status, body: r.status === 204 ? null : await r.json().catch(() => null) };
  }, [path, init]);
  let fid = null;
  try {
    // 2005 年 8 月 26 天、每天 10 张，比手机的一页多得多；2004 年每月和 2005 年 1 月各一张
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
for d in range(1, 27):
    for i in range(10):
        make_photo(root / f"{d:02d}-{i}.jpg", seed=d * 100 + i, taken=f"2005-08-{d:02d}T{8 + i:02d}:00:00", size=(180, 120) if i % 3 else (120, 180))
for m in range(1, 13):
    make_photo(root / f"m{m}.jpg", seed=m, taken=f"2004-{m:02d}-28T23:59:00", size=(180, 120))
make_photo(root / "new.jpg", seed=20, taken="2005-01-01T00:01:00", size=(180, 120))
`, root], { cwd: SERVER });
    const added = await req("/api/v1/folders", { method: "POST", body: JSON.stringify({ path: root, name: "很久以前" }) });
    assert.equal(added.status, 201, JSON.stringify(added));
    fid = added.body.id;
    for (let i = 0; ; i++) {
      // 刚加完文件夹时扫描可能还没开始，先等 273 张都进库
      const s = (await req("/api/v1/scan")).body, { total } = (await req(`/api/v1/photos/timeline?folder_id=${fid}`)).body;
      if (total === 273 && !s.running && s.progress.preview.done >= s.progress.preview.total) break;
      assert.ok(i < 300, "扫描超时");
      await page.waitForTimeout(100);
    }
    const months = (await req("/api/v1/photos/highlights?by=month")).body.months;
    const picks = months.find(m => m.month === "2005-08").photos;
    assert.equal(picks.length, 12);
    const early = picks[0], date = Number(early.taken_at.slice(8, 10));

    const state = await page.context().storageState();
    for (const [look, options] of [["wing", { viewport: { width: 1280, height: 800 } }], ["wing", { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }], ["tabs", { viewport: { width: 1280, height: 800 } }], ["calendar", { viewport: { width: 1280, height: 800 } }], ["tabs", { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }], ["calendar", { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }]]) {
      const ctx = await browser.newContext({ ...options, locale: "zh-CN", storageState: state });
      await ctx.addInitScript(l => localStorage.setItem("look", l), look);
      const p = await ctx.newPage(), where = `${look} ${options.viewport.width}`, problems = [];
      p.on("pageerror", e => problems.push(e.message));
      const by = v => p.waitForFunction(want => new URL(location.href).searchParams.get("by") === want, v);
      const flat = async () => assert.ok(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth && document.querySelector("[data-scroll]").scrollWidth <= document.querySelector("[data-scroll]").clientWidth), `${where} 出现横向滚动`);
      const top = () => p.evaluate(() => Math.round(document.querySelector("[data-scroll]").scrollTop));
      // 相对滚动区域的上下边，没露出来就是 null
      const seen = selector => p.evaluate(sel => {
        const el = document.querySelector(sel), sc = document.querySelector("[data-scroll]").getBoundingClientRect(), r = el?.getBoundingClientRect();
        return r && r.top >= sc.top - 1 && r.bottom <= sc.bottom + 1 ? Math.round(r.top - sc.top) : null;
      }, selector);
      try {
        await p.goto(address.url);
        await p.locator(".tile img").first().waitFor();
        assert.equal(await p.getByRole("radio", { name: "日", exact: true }).getAttribute("aria-checked"), "true");
        await p.getByRole("radio", { name: "年", exact: true }).click();
        await by("year");
        const year = p.locator('.overview [data-key="2005"]');
        await year.waitFor();
        assert.equal(await year.locator("li").count(), 12, "每年都是十二格");
        assert.equal(await year.getByRole("button").count(), 2, "没有照片的月份不能点");
        await flat();
        const cell = p.getByRole("button", { name: "2005年8月，260 张" });
        await cell.scrollIntoViewIfNeeded();
        await p.waitForTimeout(300);
        const yearTop = await top();
        assert.ok(yearTop > 300, `${where} 2005 年应该在下面：${yearTop}`);

        await cell.click();
        await by("month");
        await p.getByRole("heading", { name: "2005年8月" }).waitFor();
        await p.waitForTimeout(300);
        const month = '.overview [data-key="2005-08"]';
        const head = await seen(`${month} h2`);
        assert.ok(head !== null && head <= 40, `${where} 没停在 2005 年 8 月：${head}`);
        assert.equal(await p.locator(`${month} li`).count(), 12);
        await flat();
        const monthTop = await top();

        await p.locator(`${month} button`).first().click();
        await by(null);
        await p.waitForFunction(id => document.querySelector(`.tile[data-id="${id}"]`), early.id);
        await p.waitForTimeout(500);
        assert.notEqual(await seen(`.tile[data-id="${early.id}"]`), null, `${where} 那张照片不在屏幕里`);
        assert.ok(await p.locator(".day", { hasText: `2005年8月${date}日` }).count() > 0, `${where} 没停在 8 月 ${date} 日`);
        assert.equal(await p.getByRole("radio", { name: "日", exact: true }).getAttribute("aria-checked"), "true");

        await p.goBack();
        await by("month");
        await p.locator(month).waitFor();
        await p.waitForTimeout(500);
        assert.ok(Math.abs(await top() - monthTop) <= 2, `${where} 后退没回到原来的月份`);
        await p.goBack();
        await by("year");
        await year.waitFor();
        await p.waitForTimeout(500);
        assert.ok(Math.abs(await top() - yearTop) <= 2, `${where} 后退没回到原来的年份`);

        // 年份条照样能跳；从导航进来总是“日”。默认主题的手机版只有当前年份接收点按，其余年份只给读屏软件用
        const pickYear = async l => await l.evaluate(el => getComputedStyle(el).pointerEvents) === "none" ? l.dispatchEvent("click") : l.click();
        await p.getByRole("radio", { name: "月", exact: true }).click();
        await by("month");
        await p.locator(month).waitFor();
        for (const y of ["2008", "2005", "2004"]) {
          await pickYear(p.locator(".years button", { hasText: y }));
          await p.waitForTimeout(150);
          assert.equal(await p.locator(".years [aria-current]").textContent(), y, `${where} 点了 ${y} 年，亮着的不是它`);
        }
        assert.notEqual(await seen('.overview [data-key="2004-12"] h2'), null, `${where} 年份条没跳到 2004 年`);
        // 跳转落点只挡一次：滚走再滚回落点，亮着的要跟着画面走
        const newest = await p.locator(".years button").first().textContent();
        await pickYear(p.locator(".years button").first());
        await p.waitForTimeout(150);
        const landing = await p.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
        await p.evaluate(() => document.querySelector('.overview [data-key="2005-08"]').scrollIntoView());
        await p.waitForFunction(() => document.querySelector(".years [aria-current]")?.textContent === "2005");
        await p.evaluate(y => { document.querySelector("[data-scroll]").scrollTop = y; }, landing);
        await p.waitForTimeout(150);
        assert.equal(await p.locator(".years [aria-current]").textContent(), newest, `${where} 滚回跳转落点后高亮卡在旧年份`);
        await p.getByRole("link", { name: "照片", exact: true }).click();
        await by(null);
        await p.locator(".tile").first().waitFor();
        assert.deepEqual(problems, []);
      } finally {
        await ctx.close();
      }
    }

    // 筛选、星标和搜索同样能拉远；按相似度排的搜索没有先后，不给年和月
    await page.goto(`${address.url}/?by=year&from=2005-01-01&to=2005-01-31`);
    await page.getByRole("button", { name: "2005年1月，1 张" }).waitFor();
    assert.equal(await page.locator(".overview section").count(), 1);
    await page.goto(`${address.url}/?by=month&media=video`);
    await page.getByRole("heading", { name: "没有找到" }).waitFor();
    await page.route("**/api/v1/photos/highlights?*", r => r.abort());
    await page.goto(`${address.url}/?by=year`);
    await page.getByRole("heading", { name: "没能取到照片" }).waitFor();
    await page.unroute("**/api/v1/photos/highlights?*");
    await page.getByRole("button", { name: "重试" }).click();
    await page.locator(".overview section").first().waitFor();
    await req("/api/v1/photos/star", { method: "POST", body: JSON.stringify({ photo_ids: [early.id], starred: true }) });
    await page.goto(`${address.url}/starred?by=year`);
    await page.getByRole("button", { name: "2005年8月，1 张" }).waitFor();
    assert.equal(await page.getByRole("radio", { name: "文件夹" }).count(), 0);
    await page.goto(`${address.url}/search?q=2005`);
    await page.getByRole("radio", { name: "年", exact: true }).click();
    await page.getByRole("button", { name: "2005年8月，260 张" }).waitFor();
    assert.equal(await page.locator(".overview section").count(), 1);
    // 改搜索词、清空搜索都还停在“年”
    const checked = async name => assert.equal(await page.getByRole("radio", { name, exact: true }).getAttribute("aria-checked"), "true", `应停在“${name}”`);
    await page.getByRole("searchbox").fill("2004");
    await page.keyboard.press("Enter");
    await page.getByRole("button", { name: "2004年12月，1 张" }).waitFor();
    await checked("年");
    await page.getByRole("button", { name: "清除" }).click();
    await page.waitForFunction(() => location.pathname === "/" && new URL(location.href).searchParams.get("by") === "year");
    await page.getByRole("button", { name: "2005年8月，260 张" }).waitFor();
    await checked("年");
    await page.route("**/api/v1/library", async r => { const res = await r.fetch(), body = await res.json(); body.features.semantic_search = "ready"; await r.fulfill({ response: res, json: body }); });
    // 按画面找没有先后，带过来的 by 要从网址里去掉
    await page.goto(`${address.url}/search?q=${encodeURIComponent("海边")}&by=year`);
    await page.locator(".library .empty").waitFor();
    assert.equal(await page.getByRole("radio", { name: "年", exact: true }).count(), 0);
    await page.waitForFunction(() => !new URL(location.href).searchParams.has("by"));
    await page.unroute("**/api/v1/library");
  } finally {
    if (fid !== null) await req(`/api/v1/folders/${fid}`, { method: "DELETE" });
    rmSync(root, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("按年看：五位数张数在两套主题、手机到宽屏各种宽度下都不出格，几列按格子实际能用的宽度定", async () => {
  const state = await page.context().storageState();
  for (const look of LOOKS) for (const width of [360, 390, 1280, 1512, 1600, 1920]) {
    const phone = width < 760, where = `${look} ${width}`;
    const ctx = await browser.newContext({ viewport: { width, height: 900 }, locale: "zh-CN", storageState: state, ...(phone && { isMobile: true, hasTouch: true }) });
    await ctx.addInitScript(l => localStorage.setItem("look", l), look);
    const p = await ctx.newPage();
    try {
      // 真服务端的结果，只把每月张数改成五位数
      await p.route("**/api/v1/photos/highlights?*", async r => {
        const res = await r.fetch(), body = await res.json();
        for (const m of body.months) m.count = 88888;
        await r.fulfill({ response: res, json: body });
      });
      await p.goto(`${address.url}/?by=year`);
      await p.getByRole("button", { name: /88,888 张/ }).first().waitFor();
      const got = await p.evaluate(() => {
        document.querySelector(".overview").classList.remove("lazy");   // 屏幕外的也排出来量
        const out = [], cols = new Set(), cells = [];
        for (const li of document.querySelectorAll(".overview li")) {
          const r = li.getBoundingClientRect(), ol = li.parentElement;
          cols.add(getComputedStyle(ol).gridTemplateColumns.split(" ").length);
          cells.push(Math.round(r.width));
          for (const x of li.querySelectorAll(".ov-month > *")) {
            const b = x.getBoundingClientRect();
            if (b.left < r.left - 0.5 || b.right > r.right + 0.5) out.push(`${li.closest("section").dataset.key} ${x.textContent} 超出 ${Math.round(Math.max(r.left - b.left, b.right - r.right))}px`);
          }
        }
        return { out, cols: [...cols], cell: Math.min(...cells), grid: Math.round(document.querySelector(".ov-grid").clientWidth), wrapped: [...document.querySelectorAll(".ov-month")].filter(m => m.children.length === 2 && m.children[1].getBoundingClientRect().top >= m.children[0].getBoundingClientRect().bottom - 1).length };
      });
      assert.deepEqual(got.out, [], `${where} 张数出格`);
      assert.equal(got.cols.length, 1, `${where} 各年列数不一致`);
      if (!phone) assert.equal(got.wrapped, 0, `${where} 电脑上张数不该挤到第二行`);
      const [cols] = got.cols;
      assert.equal(cols, phone ? 4 : got.grid >= 1180 ? 12 : 6, `${where} 列数不对：格子区 ${got.grid}px`);
      assert.equal(await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${where} 横向滚动`);
    } finally {
      await ctx.close();
    }
  }
});

test("直达“月”再点一张进“日”：上方“往年今天”晚到撑开时，照片仍停在原处；用户动过就不再挪（真服务端）", async () => {
  const root = join(dir, "late-memories");
  const req = path => page.evaluate(async p => (await fetch(p)).json(), path);
  let fid = null;
  try {
    // 2005 年 8 月每天 10 张，够把目标照片推到一屏以外
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
for d in range(1, 27):
    for i in range(10):
        make_photo(root / f"{d:02d}-{i}.jpg", seed=5000 + d * 100 + i, taken=f"2005-08-{d:02d}T{8 + i:02d}:00:00", size=(180, 120))
`, root], { cwd: SERVER });
    fid = (await page.evaluate(async p => (await fetch("/api/v1/folders", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: p, name: "晚到的往年今天" }) })).json(), root)).id;
    for (let i = 0; ; i++) {
      const s = await req("/api/v1/scan"), { total } = await req(`/api/v1/photos/timeline?folder_id=${fid}`);
      if (total === 260 && !s.running && s.progress.preview.done >= s.progress.preview.total) break;
      assert.ok(i < 300, "扫描超时");
      await page.waitForTimeout(100);
    }
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 700 }, locale: "zh-CN", storageState: await page.context().storageState() });
    const p = await ctx.newPage();
    try {
      // “往年今天”按住不放，换成 2006-08-15（去年同一天有照片），等照片停好再放行
      let release;
      const gate = new Promise(r => { release = r; });
      await p.route("**/api/v1/photos/memories?*", async r => {
        await gate;
        const u = new URL(r.request().url());
        u.searchParams.set("date", "2006-08-15");
        await r.continue({ url: u.href });
      });
      const top = sel => p.evaluate(s => Math.round(document.querySelector(s).getBoundingClientRect().top - document.querySelector("[data-scroll]").getBoundingClientRect().top), sel);
      await p.goto(`${address.url}/?by=month`);
      // Chrome 自己会做滚动锚定，Safari 没有；关掉它才量得出照片墙自己有没有补回
      await p.addStyleTag({ content: "[data-scroll] { overflow-anchor: none; }" });
      const month = '.overview [data-key="2005-08"]';
      await p.locator(`${month} button`).nth(6).scrollIntoViewIfNeeded();
      await p.locator(`${month} button`).nth(6).click();
      await p.waitForFunction(() => !new URL(location.href).searchParams.get("by"));
      await p.waitForTimeout(800);
      const tile = await p.evaluate(() => {
        const sc = document.querySelector("[data-scroll]").getBoundingClientRect();
        const t = [...document.querySelectorAll(".tile")].find(x => x.getBoundingClientRect().top >= sc.top + 100);
        return t?.dataset.id;
      });
      assert.ok(tile, "日视图里没有照片");
      const sel = `.tile[data-id="${tile}"]`, before = await top(sel);
      assert.equal(await p.locator(".memory-card").count(), 0, "往年今天应该还没到");
      release();
      await p.locator(".memory-card").first().waitFor();
      await p.waitForTimeout(400);
      assert.ok(Math.abs(await top(sel) - before) <= 2, `往年今天撑开后照片被顶走：${before} → ${await top(sel)}`);

      // 平时滚动不受影响：滚多少就停在哪，不被拉回
      const was = await p.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
      await p.mouse.move(640, 400);
      await p.mouse.wheel(0, 240);
      await p.waitForTimeout(400);
      const moved = await p.evaluate(() => document.querySelector("[data-scroll]").scrollTop);
      assert.ok(moved > was + 100, `滚轮没滚动：${was} → ${moved}`);
      await p.waitForTimeout(400);
      assert.ok(Math.abs(await p.evaluate(() => document.querySelector("[data-scroll]").scrollTop) - moved) <= 1, "滚动后被拉回");
    } finally {
      await ctx.close();
    }
  } finally {
    if (fid !== null) await page.evaluate(async id => fetch(`/api/v1/folders/${id}`, { method: "DELETE" }), fid);
    rmSync(root, { recursive: true, force: true });
  }
  assert.deepEqual(errors, []);
});

test("扫描后说清变化：设置里看到一行摘要，点开按三类看明细且新照片能点开看", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-scan-changes-"));
  const photosDir = join(work, "photos"), dataDir = join(work, "data");
  let srv;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "keep.jpg", seed=1, taken="2024-05-01T10:00:00")
make_photo(root / "to_move.jpg", seed=2, taken="2024-05-02T10:00:00")
make_photo(root / "to_delete.jpg", seed=3, taken="2024-05-03T10:00:00")
`, photosDir], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", photosDir], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "scan"], { cwd: SERVER });
    srv = spawn("uv", ["run", "pinejay", "--data-dir", dataDir, "serve", "--desktop"], {
      cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const info = await new Promise(resolve => srv.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    const p = await context.newPage();
    const problems = [];
    p.on("pageerror", e => problems.push(e.message));
    try {
      await p.goto(`${info.url}/open?token=${info.token}`);
      await p.locator(".tile img").first().waitFor();
      await p.goto(`${info.url}/settings`);
      // 首次扫描记录：只记数量
      await p.locator(".scan-changes-bar").getByText(/新发现 3/).waitFor();

      // 制造新增、改名移动、删除
      execFileSync("uv", ["run", "python", "-c", `
import os, sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
make_photo(root / "brand_new.jpg", seed=9, taken="2024-05-09T10:00:00")
(root / "brand_new.arw").write_bytes(b"RAW-BYTES" * 50)
os.rename(root / "to_move.jpg", root / "moved_here.jpg")
(root / "to_delete.jpg").unlink()
`, photosDir], { cwd: SERVER });

      await p.getByRole("button", { name: "现在检查新照片" }).click();
      await p.locator(".scan-changes-bar").getByText(/新发现 2.*换了位置 1.*没找到 1/).waitFor({ timeout: 15000 });
      await p.locator(".scan-changes-bar").getByRole("button", { name: "查看清单" }).click();

      const dlg = p.getByRole("dialog", { name: "扫描变化记录" });
      await dlg.waitFor();
      // 默认落到“没找到”：写出原来的位置
      await dlg.getByText(/to_delete\.jpg/).waitFor();
      // 切到“换了位置”：写出从哪到哪
      await dlg.getByRole("radio", { name: /换了位置/ }).click();
      await dlg.getByText(/to_move\.jpg/).waitFor();
      await dlg.getByText(/moved_here\.jpg/).waitFor();
      // 切到“新发现”：RAW 与 JPEG 分开数，点开新照片进入大图
      await dlg.getByRole("radio", { name: /新发现/ }).click();
      await dlg.getByText(/RAW 1 · JPEG \/ HEIC 1/).waitFor();
      await dlg.locator("button.scan-report-row", { hasText: "brand_new.jpg" }).click();
      await p.locator(".viewer").waitFor();
      assert.deepEqual(problems, []);
    } finally {
      await context.close();
    }
  } finally {
    const gone = srv && new Promise(resolve => srv.once("exit", resolve));
    srv?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("比较两个文件夹：拒绝同一目录，按内容比出差异并下载带 BOM 的 CSV", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-compare-"));
  const leftDir = join(work, "old_disk"), rightDir = join(work, "new_disk"), dataDir = join(work, "data");
  let srv;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import shutil, sys
from pathlib import Path
from tests.conftest import make_photo
left, right = Path(sys.argv[1]), Path(sys.argv[2])
make_photo(left / "same.jpg", seed=1, taken="2024-05-01T10:00:00")
make_photo(left / "renamed_src.jpg", seed=2, taken="2024-05-02T10:00:00")
make_photo(left / "missing_on_new.jpg", seed=3, taken="2024-05-03T10:00:00", size=(300, 200))
right.mkdir(parents=True, exist_ok=True)
shutil.copy2(left / "same.jpg", right / "same.jpg")
shutil.copy2(left / "renamed_src.jpg", right / "renamed_dst.jpg")
make_photo(right / "extra_on_new.jpg", seed=4, taken="2024-05-04T10:00:00", size=(150, 120))
`, leftDir, rightDir], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", leftDir], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "scan"], { cwd: SERVER });
    srv = spawn("uv", ["run", "pinejay", "--data-dir", dataDir, "serve", "--desktop"], {
      cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const info = await new Promise(resolve => srv.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    const p = await context.newPage();
    const problems = [];
    p.on("pageerror", e => problems.push(e.message));
    try {
      await p.goto(`${info.url}/open?token=${info.token}`);
      await p.locator(".tile img").first().waitFor();
      await p.goto(`${info.url}/settings`);
      await p.getByRole("button", { name: "比较两个文件夹" }).click();
      await p.getByRole("heading", { name: "比较两个文件夹" }).waitFor();

      // 先选同一个文件夹，应直接报错不运行
      await p.locator("#compare-left").selectOption({ label: "old_disk" });
      await p.locator("#compare-right").selectOption({ label: "old_disk" });
      await p.getByRole("button", { name: "开始比较" }).click();
      await p.getByText(/同一个文件夹/).waitFor();

      // 右边改为通过浏览选择 new_disk（用文件夹选择弹窗走 GET /folders/browse）
      await p.locator("section.compare-card").nth(1).getByRole("button", { name: "选择其他文件夹" }).click();
      const browseDlg = p.getByRole("dialog", { name: "右边文件夹" });
      await browseDlg.waitFor();
      await browseDlg.getByRole("button", { name: "上一级" }).click();
      await browseDlg.getByRole("button", { name: "new_disk" }).click();
      await browseDlg.getByRole("button", { name: "就用这个文件夹" }).click();

      await p.getByRole("button", { name: "开始比较" }).click();
      await p.getByText("右边没找到这 1 个文件").waitFor({ timeout: 15000 });
      await p.getByText("左边没找到这 1 个文件").waitFor();
      await p.getByText(/另有 1 个文件两边都有，但位置或名字不同/).waitFor();
      await p.getByText(/missing_on_new\.jpg/).waitFor();
      // 文案检查：不能出现“已安全备份”，且必须说明不是逐字节
      const bodyText = await p.locator(".compare-result").innerText();
      assert.ok(!bodyText.includes("已安全备份"));
      assert.ok(bodyText.includes("不是逐字节"));

      await p.getByRole("radio", { name: /只在右边/ }).click();
      await p.getByText(/extra_on_new\.jpg/).waitFor();

      // 下载 CSV 并校验 UTF-8 BOM
      const csvBytes = await p.evaluate(async () => {
        const r = await fetch("/api/v1/folders/compare/csv");
        return Array.from(new Uint8Array(await r.arrayBuffer()));
      });
      assert.deepEqual(csvBytes.slice(0, 3), [0xef, 0xbb, 0xbf]);
      assert.deepEqual(problems, []);
    } finally {
      await context.close();
    }
  } finally {
    const gone = srv && new Promise(resolve => srv.once("exit", resolve));
    srv?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("导出整理结果：设置备份区可下载 zip，内含照片和相册 CSV、XMP 和说明", async () => {
  // 先通过真实接口给第一张照片加星标并写说明，确保单独跑这条测试也能产出 xmp/
  const firstId = await page.evaluate(async () => {
    const r = await (await fetch("/api/v1/photos?limit=1")).json();
    const id = r.photos[0].id;
    await fetch("/api/v1/photos/star", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ photo_ids: [id], starred: true }) });
    return id;
  });
  assert.ok(firstId > 0);
  await page.goto(`${address.url}/settings`);
  const link = page.locator("#set-backup").getByRole("link", { name: "导出整理结果" });
  await link.waitFor();
  assert.equal(await link.getAttribute("href"), "/api/v1/backups/export");
  const dlPromise = page.waitForEvent("download");
  await link.click();
  const dl = await dlPromise;
  assert.match(dl.suggestedFilename(), /^rawlab-photos-export-\d{8}\.zip$/);
  const savePath = join(dir, "exported.zip");
  await dl.saveAs(savePath);
  const listing = execFileSync("uv", ["run", "python", "-c", `
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    assert zf.testzip() is None
    print("\\n".join(zf.namelist()))
`, savePath], { cwd: SERVER, encoding: "utf-8" });
  assert.ok(listing.includes("照片.csv"));
  assert.ok(listing.includes("相册.csv"));
  assert.ok(listing.includes("说明.txt"));
  assert.ok(listing.includes("xmp/"));
});

test("多文件夹最上层开筛选：数量与列表按全部口径展示，包含副本、连拍子帧和截图", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-e2e-folders-top-"));
  const dataDir = join(work, "data");
  const f1 = join(work, "folder_a");
  const f2 = join(work, "folder_b");
  let srv;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import shutil, sys
from pathlib import Path
from PIL import Image
sys.path.insert(0, "tests")
from conftest import make_photo

f1, f2 = Path(sys.argv[1]), Path(sys.argv[2])
f1.mkdir(parents=True, exist_ok=True)
f2.mkdir(parents=True, exist_ok=True)
# 3 帧连拍 + 1 张跨夹重复照片 + 1 张自动收起截图 = 5 张
for i in range(3):
    make_photo(f1 / f"burst_{i}.jpg", seed=700, taken=f"2024-07-01T10:00:0{i}", make="Sony", model="A7M4", note=f"b{i}")
dup = make_photo(f1 / "dup.jpg", seed=710, taken="2024-07-02T10:00:00", make="Sony", model="A7M4")
Image.new("RGB", (300, 600), (40, 90, 140)).save(f1 / "Screenshot_top.png")
# 第二个文件夹：跨夹副本 + 1 张普通照片 = 2 张；两个文件夹合计 7 张（去重折叠后仅 3 张）
shutil.copy2(dup, f2 / "dup_copy.jpg")
make_photo(f2 / "only_b.jpg", seed=720, taken="2024-07-03T10:00:00", make="Sony", model="A7M4")
`, f1, f2], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", f1], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "add-folder", f2], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", dataDir, "scan"], { cwd: SERVER });

    srv = spawn("uv", ["run", "pinejay", "--data-dir", dataDir, "serve", "--desktop"], {
      cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const ready = await new Promise((resolve, reject) => {
      let buf = "";
      srv.stdout.on("data", chunk => {
        buf += chunk;
        const i = buf.indexOf("\n");
        if (i >= 0) resolve(JSON.parse(buf.slice(0, i)));
      });
      srv.once("exit", code => reject(new Error(`server exited early: ${code}`)));
    });

    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    const p = await context.newPage();
    try {
      await p.goto(`${ready.url}/open?token=${ready.token}`);
      await p.locator(".tile img").first().waitFor({ timeout: 15000 });
      // 普通照片墙折叠去重 + 自动收起截图：共 3 张
      assert.equal(await p.locator(".tile").count(), 3);

      // 切到“文件夹”最上层：未筛选时合计 7 张
      await p.goto(`${ready.url}/?view=folders`);
      await p.locator(".folder-grid button", { hasText: "folder_a" }).waitFor();
      assert.match(await p.locator("header.title .num").innerText(), /7/);

      // 开启筛选（类型：照片）：仍按全部口径显示 7 张（不扣掉副本、连拍子帧和截图）
      await p.getByRole("button", { name: "筛选" }).click();
      await p.getByRole("radio", { name: "照片", exact: true }).click();
      await p.keyboard.press("Escape");
      await p.locator(".tile img").nth(6).waitFor();
      assert.match(await p.locator("header.title .num").innerText(), /7/);
      assert.equal(await p.locator(".tile").count(), 7);

      // 清除筛选后回到文件夹卡片，数量仍为 7 张
      await p.getByRole("button", { name: /筛选/ }).click();
      await p.getByRole("button", { name: "全部清除" }).click();
      await p.keyboard.press("Escape");
      await p.locator(".folder-grid button", { hasText: "folder_a" }).waitFor();
      assert.match(await p.locator("header.title .num").innerText(), /7/);
    } finally {
      await context.close();
    }
  } finally {
    const gone = srv && new Promise(resolve => srv.once("exit", resolve));
    srv?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("拍摄参数筛选：感光度、焦距、快门、只看有 RAW、单个去掉、文字搜索与自动相册", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-shot-filters-"));
  let srv;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import random, sys
from pathlib import Path
from PIL import Image
from tests.conftest import rational

root = Path(sys.argv[1])
root.mkdir(parents=True, exist_ok=True)

def write_shot(path: Path, seed: int, taken: str, *, iso: int, focal35: int, exposure_s: float, raw_pair: bool = False):
    rng = random.Random(seed)
    im = Image.new("RGB", (320, 240), tuple(rng.randrange(256) for _ in range(3)))
    for _ in range(12):
        x, y = rng.randrange(320), rng.randrange(240)
        im.paste(tuple(rng.randrange(256) for _ in range(3)), (x, y, min(320, x + 60), min(240, y + 60)))
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "ACME", "ShotCam"
    ifd = exif.get_ifd(0x8769)
    ifd[0x9003] = taken.replace("-", ":").replace("T", " ")
    ifd.update({
        0x829D: rational(2.8),
        0x829A: rational(exposure_s),
        0x8827: iso,
        0x920A: rational(focal35),
        0xA405: focal35,
        0xA434: "ACME Prime",
    })
    im.save(path, quality=90, exif=exif)
    if raw_pair:
        # 有效 TIFF/EXIF 头的 DNG，使 has_raw=1 且 basic/exiftool 都能读出完整 EXIF
        path.with_suffix(".dng").write_bytes(exif.tobytes()[6:])

write_shot(root / "01_iso200_wide_fast.jpg", 11, "2014-05-01T10:00:00", iso=200, focal35=24, exposure_s=1 / 1000)
write_shot(root / "02_iso3200_std_slow.jpg", 22, "2014-06-15T20:00:00", iso=3200, focal35=50, exposure_s=1 / 60, raw_pair=True)
write_shot(root / "03_iso6400_tele_long.jpg", 33, "2018-09-10T22:00:00", iso=6400, focal35=135, exposure_s=2.0)
from datetime import date
today = date.today()
# 放在往年今天，用于验证加条件后隐藏“往年这几天”
write_shot(root / "04_iso1600_super_mid.jpg", 44, f"2020-{today.month:02d}-{today.day:02d}T15:00:00", iso=1600, focal35=300, exposure_s=1 / 200)
# 无 EXIF 的扫描件/截图：不应符合任何拍摄参数档位
Image.new("RGB", (320, 240), (180, 180, 180)).save(root / "05_no_exif_scan.png")
`, join(work, "photos")], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "add-folder", join(work, "photos")], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "scan"], { cwd: SERVER });
    srv = spawn("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "serve", "--desktop"], {
      cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const addr = await new Promise(resolve => srv.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
    // 五张分在四个年份，窗口高一点才会一次都画出来
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 1100 }, locale: "zh-CN" });
    const p = await ctx.newPage();
    const errs = [];
    p.on("pageerror", e => errs.push(e.message));
    try {
      await p.goto(`${addr.url}/open?token=${addr.token}`);
      await p.locator(".tile img").nth(4).waitFor();
      assert.equal(await p.locator(".tile").count(), 5);

      const waitPhotos = async () => {
        await p.waitForTimeout(100);
        await p.locator(".tile img").first().waitFor();
      };
      const openFilter = () => p.getByRole("button", { name: /^筛选/ }).click();
      const closeFilter = () => p.keyboard.press("Escape");

      // 1. 感光度 3200 以上 -> 应正好 2 张（ISO 3200 和 6400），排除无 EXIF 与低感
      await openFilter();
      await p.getByLabel("感光度", { exact: true }).selectOption("ge3200");
      await closeFilter();
      await waitPhotos();
      assert.equal(new URL(p.url()).searchParams.get("iso"), "ge3200");
      assert.equal(await p.locator(".tile").count(), 2);
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).waitFor();

      // 2. 叠加“只看有 RAW 的” -> 正好 1 张（2014 ISO 3200 + DNG），刷新后条件和结果仍在
      await openFilter();
      await p.getByLabel("只看有 RAW 的", { exact: true }).click();
      await closeFilter();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 1);
      assert.equal(new URL(p.url()).searchParams.get("raw"), "1");
      assert.equal(await p.getByRole("button", { name: "筛选 2" }).count(), 1);
      await p.reload();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 1);
      assert.equal(new URL(p.url()).searchParams.get("iso"), "ge3200");
      assert.equal(new URL(p.url()).searchParams.get("raw"), "1");

      // 3. 存成自动相册并打开 -> 还是这 1 张，刷新后仍在，且展示已存条件；按浏览器后退回到原筛选网址
      await p.getByRole("button", { name: "存成自动相册" }).click();
      await p.getByLabel("相册名称").fill("高感 RAW 重修");
      await p.getByRole("button", { name: "新建", exact: true }).click();
      await p.locator(".title h1", { hasText: "高感 RAW 重修" }).waitFor();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 1);
      await p.locator(".search-chips", { hasText: "感光度 3200 以上" }).waitFor();
      await p.locator(".search-chips", { hasText: "只看有 RAW 的" }).waitFor();
      await p.reload();
      await p.locator(".title h1", { hasText: "高感 RAW 重修" }).waitFor();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 1);

      await p.goBack();
      await p.waitForFunction(() => new URL(location.href).searchParams.get("iso") === "ge3200");
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 1);

      // 4. 单个去掉“只看有 RAW 的”芯片 -> 回到 2 张；与文字搜索“2014”联用 -> 1 张；再去掉感光度芯片 -> 2014 的 2 张
      await p.getByRole("button", { name: "去掉 只看有 RAW 的" }).click();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 2);
      assert.equal(new URL(p.url()).searchParams.get("raw"), null);
      await p.getByRole("searchbox").fill("2014");
      await p.keyboard.press("Enter");
      await p.waitForFunction(() => location.pathname === "/search" && document.querySelectorAll(".tile").length === 1);
      assert.equal(new URL(p.url()).searchParams.get("iso"), "ge3200");
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).click();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 2);

      // 5. 回到首页测快门三档方向和焦距四档，确认每档都精准命中 1 张且不误收无 EXIF 的 PNG
      await p.goto(addr.url);
      await p.locator(".tile img").nth(4).waitFor();
      for (const [preset, expectedStem] of [["long", "03_iso6400_tele_long"], ["slow", "02_iso3200_std_slow"], ["fast", "01_iso200_wide_fast"]]) {
        await openFilter();
        await p.getByLabel("快门", { exact: true }).selectOption(preset);
        await closeFilter();
        await p.waitForFunction(() => document.querySelectorAll(".tile img").length === 1);
        const rel = await p.evaluate(async () => {
          const src = document.querySelector(".tile img")?.getAttribute("src") ?? "";
          const id = /\/photos\/(\d+)\//.exec(src)?.[1];
          const detail = await (await fetch(`/api/v1/photos/${id}`)).json();
          return detail.files?.[0]?.rel_path ?? "";
        });
        assert.ok(rel.startsWith(expectedStem), `快门 ${preset} 命中错误：${rel}`);
      }

      // 全部清除恢复 5 张
      await openFilter();
      await p.getByRole("button", { name: "全部清除" }).click();
      await closeFilter();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 5);

      for (const [preset, expectedStem] of [["wide", "01_iso200_wide_fast"], ["normal", "02_iso3200_std_slow"], ["tele", "03_iso6400_tele_long"], ["super", "04_iso1600_super_mid"]]) {
        await openFilter();
        await p.getByLabel("焦距（等效）", { exact: true }).selectOption(preset);
        await closeFilter();
        await p.waitForFunction(() => document.querySelectorAll(".tile img").length === 1);
        const rel = await p.evaluate(async () => {
          const src = document.querySelector(".tile img")?.getAttribute("src") ?? "";
          const id = /\/photos\/(\d+)\//.exec(src)?.[1];
          const detail = await (await fetch(`/api/v1/photos/${id}`)).json();
          return detail.files?.[0]?.rel_path ?? "";
        });
        assert.ok(rel.startsWith(expectedStem), `焦距 ${preset} 命中错误：${rel}`);
      }

      // 6. 加条件后隐藏“往年这几天”；年/月视图、星标与搜索年视图里选拍摄参数，代表照片、数量和条件标签都跟着变
      await p.goto(addr.url);
      await p.locator(".memories").waitFor();
      await openFilter();
      await p.getByLabel("感光度", { exact: true }).selectOption("ge3200");
      await closeFilter();
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 2);
      assert.equal(await p.locator(".memories").count(), 0);

      // 切到年视图和月视图
      await p.getByRole("radio", { name: "年" }).click();
      await p.locator(".overview.by-year section").first().waitFor();
      await p.waitForFunction(() => document.querySelectorAll(".overview.by-year section").length === 2);
      assert.equal(await p.locator(".overview.by-year li:not(.blank) img").count(), 2);
      await p.locator(".title", { hasText: "2 张" }).waitFor();
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).waitFor();

      await p.getByRole("radio", { name: "月" }).click();
      await p.locator(".overview.by-month section").first().waitFor();
      await p.waitForFunction(() => document.querySelectorAll(".overview.by-month section").length === 2);
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).waitFor();

      // 去掉条件芯片后，年视图恢复全部年份
      await p.getByRole("radio", { name: "年" }).click();
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).click();
      await p.waitForFunction(() => document.querySelectorAll(".overview.by-year section").length >= 3);
      await p.locator(".title", { hasText: "5 张" }).waitFor();

      // 星标页与搜索结果页在年视图下叠加拍摄参数
      await p.evaluate(async () => {
        const list = (await (await fetch("/api/v1/photos?year=2014&limit=20")).json()).photos;
        const targets = list.map(x => x.id);
        await fetch("/api/v1/photos/star", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ photo_ids: targets, starred: true }),
        });
      });
      await p.goto(`${addr.url}/starred?by=year`);
      await p.locator(".title", { hasText: "2 张" }).waitFor();
      await openFilter();
      await p.getByLabel("感光度", { exact: true }).selectOption("ge3200");
      await closeFilter();
      await p.locator(".title", { hasText: "1 张" }).waitFor();
      assert.equal(await p.locator(".overview.by-year li:not(.blank) img").count(), 1);
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).waitFor();

      await p.goto(`${addr.url}/search?q=2014&by=year`);
      await p.locator(".title", { hasText: "2 张" }).waitFor();
      await openFilter();
      await p.getByLabel("感光度", { exact: true }).selectOption("ge3200");
      await closeFilter();
      await p.locator(".title", { hasText: "1 张" }).waitFor();
      assert.equal(await p.locator(".overview.by-year li:not(.blank) img").count(), 1);
      await p.getByRole("button", { name: "去掉 感光度 3200 以上" }).waitFor();

      // 7. 自动相册页：旅行存下的日期显示为一段（如“2012年10月4日至8日”），不拆成起止两个
      const tripAlbum = await p.evaluate(async () => {
        const res = await fetch("/api/v1/albums", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: "国庆旅行", filters: { date_from: "2012-10-04", date_to: "2012-10-08", iso_min: 3200 } }),
        });
        return res.json();
      });
      await p.goto(`${addr.url}/albums/${tripAlbum.id}`);
      await p.locator(".title h1", { hasText: "国庆旅行" }).waitFor();
      await p.locator(".search-chips", { hasText: "2012年10月4日至8日" }).waitFor();
      await p.locator(".search-chips", { hasText: "感光度 3200 以上" }).waitFor();
      const chipsText = await p.locator(".search-chips").textContent();
      assert.ok(!chipsText.includes("2012-10-04 起") && !chipsText.includes("至 2012-10-08"), `旅行日期不应拆成两段：${chipsText}`);

      // 8. 手机宽度下打开筛选面板可滚动且底部“全部清除”不被视口或底部导航挡住
      await p.goto(`${addr.url}/?iso=ge3200`);
      await p.waitForFunction(() => document.querySelectorAll(".tile").length === 2);
      await p.setViewportSize({ width: 375, height: 667 });
      await openFilter();
      const layout = await p.evaluate(() => {
        const pop = document.querySelector(".filter-popover");
        const sc = pop.querySelector(".overflow-y-auto");
        const reset = [...pop.querySelectorAll("button")].find(b => b.textContent?.trim() === "全部清除");
        const nav = document.querySelector(".side");
        return {
          scrollable: sc.scrollHeight > sc.clientHeight,
          popBottom: pop.getBoundingClientRect().bottom,
          resetBottom: reset.getBoundingClientRect().bottom,
          navTop: nav.getBoundingClientRect().top,
          vh: window.innerHeight,
        };
      });
      assert.equal(layout.scrollable, true, `手机上面板内容应可滚动：${JSON.stringify(layout)}`);
      assert.ok(layout.resetBottom <= layout.vh, `全部清除按钮超出屏幕：${JSON.stringify(layout)}`);
      assert.ok(layout.popBottom <= layout.navTop + 1, `筛选面板压住底部导航：${JSON.stringify(layout)}`);

      assert.deepEqual(errs, []);
    } finally {
      await ctx.close();
    }
  } finally {
    const gone = srv && new Promise(resolve => srv.once("exit", resolve));
    srv?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("设置里从备份恢复星标和相册：确认后自动重启刷新，也能用恢复前另存的那份换回来", async () => {
  const work = mkdtempSync(join(tmpdir(), "pinejay-e2e-restore-"));
  let srv;
  try {
    execFileSync("uv", ["run", "python", "-c", `
import sys
from pathlib import Path
from tests.conftest import make_photo
root = Path(sys.argv[1])
for i in range(3):
    make_photo(root / f"p{i}.jpg", seed=500 + i, taken=f"2024-08-0{i + 1}T10:00:00")
`, join(work, "photos")], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "add-folder", join(work, "photos")], { cwd: SERVER });
    execFileSync("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "scan"], { cwd: SERVER });
    srv = spawn("uv", ["run", "pinejay", "--data-dir", join(work, "data"), "serve", "--desktop"], {
      cwd: SERVER, stdio: ["pipe", "pipe", "ignore"], env: { ...process.env, PINEJAY_RELIEF_URL: "http://127.0.0.1:1/" },
    });
    const addr = await new Promise(resolve => srv.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
    const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    const errs = [];
    try {
      const p = await ctx.newPage();
      p.on("pageerror", e => errs.push(e.message));
      await p.goto(`${addr.url}/open?token=${addr.token}`);
      await p.locator(".tile img").first().waitFor();

      // 首次扫描会自动生成每日备份；先清空备份目录，验证没有备份时不显示“从备份恢复”按钮
      await p.waitForFunction(async () => !(await (await fetch("/api/v1/scan")).json()).running);
      rmSync(join(work, "data", "backups"), { recursive: true, force: true });
      await p.goto(`${addr.url}/settings`);
      await p.locator("#set-backup").getByText("还没有备份").waitFor();
      assert.equal(await p.locator("#set-backup").getByRole("button", { name: "从备份恢复" }).count(), 0);

      // 加星标和相册，然后在设置里点“现在备份”
      const ids = await p.evaluate(async () => {
        const list = (await (await fetch("/api/v1/photos")).json()).photos.map(x => x.id);
        await fetch("/api/v1/photos/star", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ photo_ids: [list[0]], starred: true }) });
        const alb = await (await fetch("/api/v1/albums", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: "老回忆", photo_ids: [list[0], list[1]] }) })).json();
        return { list, albId: alb.id };
      });
      await p.locator("#set-backup").getByRole("button", { name: "现在备份" }).click();
      await p.locator("#set-backup").getByRole("button", { name: "从备份恢复" }).waitFor();

      // 改掉星标和相册
      await p.evaluate(async ({ list, albId }) => {
        await fetch("/api/v1/photos/star", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ photo_ids: [list[0]], starred: false }) });
        await fetch("/api/v1/photos/star", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ photo_ids: [list[2]], starred: true }) });
        await fetch(`/api/v1/albums/${albId}`, { method: "DELETE" });
        await fetch("/api/v1/albums", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: "改动后", photo_ids: [list[2]] }) });
      }, ids);

      // 点“从备份恢复” -> 选备份 -> 确认说明 -> 恢复并自动刷新提示成功
      await p.locator("#set-backup").getByRole("button", { name: "从备份恢复" }).click();
      const dlg = p.locator('[data-slot="dialog-content"]');
      await dlg.getByRole("radiogroup", { name: "选择要恢复的备份" }).waitFor();
      await dlg.getByRole("button", { name: "恢复", exact: true }).click();
      await dlg.getByText(/星标、相册、人名和你改过的信息/).waitFor();
      await dlg.getByText(/先把现在的另存一份/).waitFor();
      await dlg.getByText(/照片不受影响/).waitFor();
      const reloaded = p.waitForEvent("load", { timeout: 25000 });
      await dlg.getByRole("button", { name: "恢复", exact: true }).click();
      await reloaded;
      await p.getByText("已从备份恢复").waitFor({ timeout: 10000 });

      // 验证星标和相册回到备份时的样子
      await p.getByRole("link", { name: "相册" }).click();
      await p.getByRole("button", { name: /老回忆.*2 张/ }).waitFor();
      assert.equal(await p.getByRole("button", { name: /改动后/ }).count(), 0);
      await p.getByRole("link", { name: "星标" }).click();
      await p.locator(".tile").first().waitFor();
      assert.equal(await p.locator(".tile").count(), 1);

      // 再用恢复前自动另存的那份（排在最前）换回来
      await p.goto(`${addr.url}/settings`);
      await p.locator("#set-backup").getByRole("button", { name: "从备份恢复" }).click();
      assert.equal(await dlg.locator('[role="radio"]').count(), 2);
      await dlg.getByRole("button", { name: "恢复", exact: true }).click();
      const reloaded2 = p.waitForEvent("load", { timeout: 25000 });
      await dlg.getByRole("button", { name: "恢复", exact: true }).click();
      await reloaded2;
      await p.getByText("已从备份恢复").waitFor({ timeout: 10000 });

      await p.getByRole("link", { name: "相册" }).click();
      await p.getByRole("button", { name: /改动后.*1 张/ }).waitFor();
      assert.equal(await p.getByRole("button", { name: /老回忆/ }).count(), 0);
      assert.deepEqual(errs, []);
    } finally {
      await ctx.close();
    }
  } finally {
    const gone = srv && new Promise(resolve => srv.once("exit", resolve));
    srv?.stdin.end();
    await gone;
    rmSync(work, { recursive: true, force: true });
  }
});

test("搜索框提示按找图开关切换，无结果时按身份和状态提示", async () => {
  let semantic = "off";
  let releaseLibrary = null;
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
  const p = await ctx.newPage();
  const errs = [];
  p.on("pageerror", e => errs.push(e.message));
  try {
    await p.route("**/api/v1/library", async route => {
      const res = await route.fetch();
      const body = await res.json();
      if (releaseLibrary) await releaseLibrary;
      body.features.semantic_search = semantic;
      await route.fulfill({ response: res, json: body });
    });

    // 1. 图库状态未回来前不先闪出“说说你要找的画面”
    let unlock;
    releaseLibrary = new Promise(resolve => { unlock = resolve; });
    await p.goto(`${address.url}/open?token=${address.token}`);
    const box = p.getByLabel("搜索照片");
    await box.waitFor();
    assert.equal(await box.getAttribute("placeholder"), "");
    unlock();
    releaseLibrary = null;
    await p.waitForFunction(() => document.querySelector('input[aria-label="搜索照片"]')?.getAttribute("placeholder") === "搜人名、地点、年份、相机或文件名");

    // 2. semantic_search=off 时，主人按文字没搜到，显示去设置开启的链接并跳到 set-smart
    await box.fill("海边的日落");
    await box.press("Enter");
    await p.getByRole("heading", { name: "没有找到" }).waitFor();
    const link = p.getByRole("link", { name: "打开“用一句话找图”" });
    await link.waitFor();
    assert.equal(await link.getAttribute("href"), "/settings#set-smart");
    await link.click();
    await p.waitForURL(u => u.pathname === "/settings" && u.hash === "#set-smart");
    await p.locator("#set-smart").waitFor();
    await p.waitForFunction(() => {
      const el = document.getElementById("set-smart");
      return el && el.getBoundingClientRect().top < window.innerHeight && el.getBoundingClientRect().bottom > 0;
    });

    // 3. semantic_search=preparing 时，说正在准备，不给链接
    semantic = "preparing";
    await p.goto(`${address.url}/search?q=${encodeURIComponent("海边的日落")}`);
    await p.getByRole("heading", { name: "没有找到" }).waitFor();
    assert.equal(await p.getByLabel("搜索照片").getAttribute("placeholder"), "搜人名、地点、年份、相机或文件名");
    await p.getByText("“用一句话找图”正在准备，好了之后就能按画面找。").waitFor();
    assert.equal(await p.getByRole("link", { name: "打开“用一句话找图”" }).count(), 0);

    // 4. semantic_search=not_installed 时，不提一句话找图
    semantic = "not_installed";
    await p.goto(`${address.url}/search?q=${encodeURIComponent("海边的日落")}`);
    await p.getByRole("heading", { name: "没有找到" }).waitFor();
    assert.equal(await p.getByLabel("搜索照片").getAttribute("placeholder"), "搜人名、地点、年份、相机或文件名");
    assert.equal(await p.locator(".empty", { hasText: "用一句话找图" }).count(), 0);

    // 5. semantic_search=ready 时，搜索框恢复“说说你要找的画面”
    semantic = "ready";
    await p.goto(address.url);
    await p.waitForFunction(() => document.querySelector('input[aria-label="搜索照片"]')?.getAttribute("placeholder") === "说说你要找的画面");

    // 6. 家人（只读）按文字没找到时，不显示开启提示或设置链接
    semantic = "off";
    await p.route("**/api/v1/session", route => route.fulfill({ json: { authenticated: true, mode: "password", role: "family", can: [], role_name: "家人" } }));
    await p.goto(`${address.url}/search?q=${encodeURIComponent("海边的日落")}`);
    await p.getByRole("heading", { name: "没有找到" }).waitFor();
    assert.equal(await p.getByLabel("搜索照片").getAttribute("placeholder"), "搜人名、地点、年份、相机或文件名");
    assert.equal(await p.locator(".empty", { hasText: "用一句话找图" }).count(), 0);
    assert.equal(await p.getByRole("link", { name: "打开“用一句话找图”" }).count(), 0);

    assert.deepEqual(errs, []);
  } finally {
    await ctx.close();
  }
});

test("设置页关于一节：版本号、四种检查更新结果、桌面日志按钮与开源链接", async () => {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
  const p = await ctx.newPage();
  const errs = [];
  p.on("pageerror", e => errs.push(e.message));
  try {
    let calls = 0;
    let nextReply = { status: 200, json: { current: "0.1.0", status: "up_to_date", latest: "0.1.0", url: "https://github.com/dancancer/rawlab-photos/releases/tag/v0.1.0" } };
    await p.route("**/api/v1/updates/check", route => {
      calls += 1;
      return route.fulfill(nextReply);
    });

    await p.goto(`${address.url}/open?token=${address.token}`);
    await p.locator(".tile img").first().waitFor();
    await p.goto(`${address.url}/settings`);

    const tocBtn = p.locator(".settings-toc button", { hasText: "关于" });
    await tocBtn.waitFor();
    await tocBtn.click();

    const sec = p.locator("#set-about");
    await sec.waitFor();
    await sec.getByText(/RawLab Photos.*0\.1\.0/).waitFor();
    // 打开设置不自动联网检查更新
    assert.equal(calls, 0);
    // 非桌面版（没有 openLogs）不显示“打开日志文件夹”
    assert.equal(await sec.getByRole("button", { name: "打开日志文件夹" }).count(), 0);

    // 开源链接
    const srcLink = sec.getByRole("link", { name: "源代码和许可证（GPL-3.0）" });
    assert.equal(await srcLink.getAttribute("href"), "https://github.com/dancancer/rawlab-photos");
    assert.equal(await srcLink.getAttribute("target"), "_blank");

    const checkBtn = sec.getByRole("button", { name: "检查新版本" });

    // 1. 已经是最新版
    await checkBtn.click();
    await sec.getByText("已经是最新版。").waitFor();
    assert.equal(calls, 1);

    // 2. 有新版本
    nextReply = { status: 200, json: { current: "0.1.0", status: "update_available", latest: "0.2.0", url: "https://github.com/dancancer/rawlab-photos/releases/tag/v0.2.0" } };
    await checkBtn.click();
    await sec.getByText("有新版本 0.2.0").waitFor();
    const dlLink = sec.getByRole("link", { name: "去下载" });
    assert.equal(await dlLink.getAttribute("href"), "https://github.com/dancancer/rawlab-photos/releases/tag/v0.2.0");
    assert.equal(await dlLink.getAttribute("target"), "_blank");

    // 3. 还没有发布过安装包
    nextReply = { status: 200, json: { current: "0.1.0", status: "no_releases", latest: null, url: null } };
    await checkBtn.click();
    await sec.getByText("还没有发布过安装包。").waitFor();

    // 4. 连不上 GitHub（502）
    nextReply = { status: 502, json: { error: { code: "update_check_failed", message: "连不上 GitHub，请过一会儿再试" } } };
    await checkBtn.click();
    await sec.getByText("连不上 GitHub，请过一会儿再试。").waitFor();
    const relLink = sec.getByRole("link", { name: "打开发布页" });
    assert.equal(await relLink.getAttribute("href"), "https://github.com/dancancer/rawlab-photos/releases");
    assert.equal(await relLink.getAttribute("target"), "_blank");
    assert.equal(calls, 4);

    // 5. 桌面版有 openLogs 时显示“打开日志文件夹”并调用它
    const deskPage = await ctx.newPage();
    deskPage.on("pageerror", e => errs.push(e.message));
    await deskPage.addInitScript(() => {
      window.__logsOpened = 0;
      window.pinejayDesktop = {
        chooseFolder: async () => null,
        openLogs: async () => { window.__logsOpened += 1; },
      };
    });
    await deskPage.goto(`${address.url}/settings`);
    const logBtn = deskPage.locator("#set-about").getByRole("button", { name: "打开日志文件夹" });
    await logBtn.waitFor();
    await logBtn.click();
    assert.equal(await deskPage.evaluate(() => window.__logsOpened), 1);

    assert.deepEqual(errs, []);
  } finally {
    await ctx.close();
  }
});

test("还没有添加文件夹时显示欢迎页，不是空白", async () => {
  const data = mkdtempSync(join(tmpdir(), "pinejay-e2e-empty-"));
  const srv = spawn("uv", ["run", "pinejay", "--data-dir", data, "serve", "--desktop"], { cwd: SERVER, stdio: ["pipe", "pipe", "ignore"] });
  const ctx = await browser.newContext({ locale: "zh-CN" });
  try {
    const line = await new Promise(resolve => srv.stdout.once("data", d => resolve(JSON.parse(String(d).split("\n")[0]))));
    const p = await ctx.newPage();
    await p.goto(`${line.url}/open?token=${line.token}`);
    await p.getByRole("heading", { name: "先告诉 RawLab Photos 照片放在哪里" }).waitFor({ timeout: 10000 });
  } finally {
    await ctx.close();
    const gone = new Promise(resolve => srv.once("exit", resolve));
    srv.stdin.end();
    await gone;
    rmSync(data, { recursive: true, force: true });
  }
});

test("硬盘快满左下角常驻提示，写满时按语言显示原因", async () => {
  // 拦截 /api/v1/scan 返回 disk_low: true，确认三套主题左下角一直显示中文提示，写满 507 弹人话
  await home();
  await page.route("**/api/v1/scan", async route => {
    const res = await route.fetch();
    const body = await res.json();
    body.disk_low = true;
    await route.fulfill({ response: res, json: body });
  });
  await page.route("**/api/v1/photos/star", async route => {
    await route.fulfill({
      status: 507,
      contentType: "application/json",
      body: JSON.stringify({ error: { code: "disk_full", message: "硬盘满了，这次没有存上。清出一些空间再试一次。" } }),
    });
  });
  try {
    await page.reload();
    await page.locator(".tile img").first().waitFor();
    for (const look of LOOKS) {
      await useLook(look);
      const st = page.locator(".side .status");
      await st.waitFor();
      assert.match(await st.textContent(), /硬盘快满了.*清出空间后会自动接着做/);
    }
    await home();
    await page.locator(".tile").first().hover();
    await page.locator(".tile .fav").first().click();
    await page.getByText("硬盘满了，这次没有存上。清出一些空间再试一次。").waitFor();

    // 英文界面：左下角和 507 提示都显示英文
    const enCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "en-US" });
    try {
      const enPage = await enCtx.newPage();
      await enPage.route("**/api/v1/scan", async route => {
        const res = await route.fetch();
        const body = await res.json();
        body.disk_low = true;
        await route.fulfill({ response: res, json: body });
      });
      await enPage.route("**/api/v1/photos/star", async route => {
        await route.fulfill({
          status: 507,
          contentType: "application/json",
          body: JSON.stringify({ error: { code: "disk_full", message: "硬盘满了，这次没有存上。清出一些空间再试一次。" } }),
        });
      });
      await enPage.goto(`${address.url}/open?token=${address.token}`);
      await enPage.locator(".tile img").first().waitFor();
      const enSt = enPage.locator(".side .status");
      await enSt.waitFor();
      assert.match(await enSt.textContent(), /Disk almost full.*free up space/i);
      await enPage.locator(".tile").first().hover();
      await enPage.locator(".tile .fav").first().click();
      await enPage.getByText("The disk is full, so this could not be saved. Free up some space and try again.").waitFor();
    } finally {
      await enCtx.close();
    }

    // 手机宽度下左下角状态栏隐藏，但设置页里能看到硬盘快满提示，且与 preview_problem 并存时只显示这一条
    const mobCtx = await browser.newContext({ viewport: { width: 390, height: 844 }, locale: "zh-CN" });
    try {
      const mobPage = await mobCtx.newPage();
      await mobPage.route("**/api/v1/scan", async route => {
        const res = await route.fetch();
        const body = await res.json();
        body.disk_low = true;
        body.insight.preview_problem = "硬盘空间不够，旧预览图先不转换";
        await route.fulfill({ response: res, json: body });
      });
      await mobPage.goto(`${address.url}/open?token=${address.token}`);
      await mobPage.locator(".tile img").first().waitFor();
      await mobPage.getByRole("link", { name: "设置" }).click();
      const note = mobPage.locator("#set-folders .note");
      await note.waitFor();
      assert.equal(await note.count(), 1);
      assert.equal(await note.textContent(), "硬盘快满了，先停下整理，清出空间后会自动接着做");
    } finally {
      await mobCtx.close();
    }

    // 家人登录时不显示左下角硬盘提示
    const famCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
    try {
      const famPage = await famCtx.newPage();
      await famPage.route("**/api/v1/session", async route => {
        await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ authenticated: true, mode: "password", role: "family", can: ["star"], role_name: "家人" }) });
      });
      await famPage.goto(`${address.url}/open?token=${address.token}`);
      await famPage.locator(".tile img").first().waitFor();
      assert.equal(await famPage.locator(".side .status").count(), 0);
    } finally {
      await famCtx.close();
    }
  } finally {
    await page.unroute("**/api/v1/scan");
    await page.unroute("**/api/v1/photos/star");
  }
});

test("多选批量改地点和时间、恢复自动、撤销、键盘走通与权限隔离", async () => {
  await home();
  // 跳到 2022 年 7 月（只有十余张照片，全部直接渲染在首屏，既有无定位照片也有 trip 里带 GPS 的照片）
  const picks = await page.evaluate(async () => {
    const pg = await fetch("/api/v1/photos?date_from=2022-07-01&date_to=2022-07-31&limit=50").then(r => r.json());
    const gps = pg.photos.find(p => p.place_name && !p.place_inferred);
    const plain = pg.photos.filter(p => !p.place_name).slice(0, 2);
    return { gps, plain };
  });
  assert.ok(picks.gps && picks.plain.length === 2, "测试集应包含 2022-07 带 GPS 与无定位照片");
  const ids = [picks.plain[0].id, picks.plain[1].id, picks.gps.id];

  // 先把其中一张无定位照片单张改成苏州，验证后面批量改并撤销时能恢复这个手动值
  await page.evaluate(id => fetch(`/api/v1/photos/${id}`, {
    method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ place: { country: "中国", province: "江苏省", city: "苏州" } }),
  }), picks.plain[0].id);

  // 进 2022-07 筛选视图，3 张照片全部在屏幕上直接勾选
  await page.goto(`${address.url}/?from=2022-07-01&to=2022-07-31`);
  await page.locator(".tile img").first().waitFor();
  for (const id of ids) {
    const tile = page.locator(`.tile[data-id="${id}"]`);
    await tile.scrollIntoViewIfNeeded();
    await tile.locator(".pick").click({ force: true });
  }
  await page.locator(".bar").getByText("已选 3 张").waitFor();

  // 1) 失败时弹窗不关、选择不丢、说清原因
  await page.route("**/api/v1/photos/correct", route => route.fulfill({
    status: 500, contentType: "application/json",
    body: JSON.stringify({ error: { code: "internal_error", message: "boom" } }),
  }), { times: 1 });
  await page.locator(".bar").getByRole("button", { name: "改地点和时间" }).click();
  await page.getByRole("menuitem", { name: "改地点" }).click();
  const dlg = page.getByRole("dialog");
  await dlg.getByLabel("改地点").fill("杭州市");
  await dlg.getByRole("option", { name: "中国 浙江省 杭州" }).click();
  await dlg.getByRole("button", { name: "保存" }).click();
  await dlg.locator(".err").waitFor();
  assert.equal(await dlg.isVisible(), true, "失败时弹窗不能关闭");
  assert.equal(await page.locator(".bar").getByText("已选 3 张").isVisible(), true, "失败时选择不能丢失");

  // 2) 真请求保存：默认勾选“自带定位的照片不改”，应提示“已改 2 张，1 张自带定位，没有改”，带撤销
  await dlg.getByRole("button", { name: "保存" }).click();
  await dlg.waitFor({ state: "detached" });
  const toastEl = page.locator("[data-sonner-toast]", { hasText: "已改 2 张，1 张自带定位，没有改" });
  await toastEl.waitFor();
  assert.equal(await page.locator(".bar").count(), 0, "成功后应清空选择");
  // 验证服务端状态：无定位的 2 张已改成杭州，带 GPS 的没改
  const afterPlace = await page.evaluate(arr => Promise.all(arr.map(id => fetch(`/api/v1/photos/${id}`).then(r => r.json()))), ids);
  assert.equal(afterPlace[0].place.city, "杭州");
  assert.equal(afterPlace[1].place.city, "杭州");
  assert.equal(afterPlace[2].place.source, "gps");

  // 3) 点撤销：恢复之前的手动值（苏州）和原本无定位的状态
  await toastEl.getByRole("button", { name: "撤销" }).click();
  await page.locator("[data-sonner-toast]", { hasText: "已撤销" }).waitFor();
  const afterUndoPlace = await page.evaluate(arr => Promise.all(arr.map(id => fetch(`/api/v1/photos/${id}`).then(r => r.json()))), ids);
  assert.equal(afterUndoPlace[0].place.city, "苏州");
  assert.equal(afterUndoPlace[1].place, null);

  // 4) 批量改时间（整体挪动）+ 撤销
  for (const id of [picks.plain[0].id, picks.plain[1].id]) {
    const tile = page.locator(`.tile[data-id="${id}"]`);
    await tile.scrollIntoViewIfNeeded();
    await tile.locator(".pick").click({ force: true });
  }
  await page.locator(".bar").getByRole("button", { name: "改地点和时间" }).click();
  await page.getByRole("menuitem", { name: "改时间" }).click();
  const timeDlg = page.getByRole("dialog");
  await timeDlg.getByText(/最早一张现在是/).waitFor();
  const origAt0 = afterUndoPlace[0].taken.at;
  const origAt1 = afterUndoPlace[1].taken.at;
  const earliestOrig = origAt0 < origAt1 ? origAt0 : origAt1;
  const shiftedTarget = earliestOrig.replace(/T\d\d:/, "T12:");
  await timeDlg.getByLabel("最早一张的真实时间").fill(shiftedTarget);
  await timeDlg.getByText(/改完后：/).waitFor();
  await timeDlg.getByRole("button", { name: "保存" }).click();
  await timeDlg.waitFor({ state: "detached" });
  const timeToast = page.locator("[data-sonner-toast]", { hasText: "已改 2 张" }).last();
  await timeToast.waitFor();
  const afterShift = await page.evaluate(arr => Promise.all(arr.map(id => fetch(`/api/v1/photos/${id}`).then(r => r.json()))), [picks.plain[0].id, picks.plain[1].id]);
  assert.notEqual(afterShift[0].taken.at, origAt0);
  await timeToast.getByRole("button", { name: "撤销" }).click();
  await page.waitForTimeout(300);
  const afterUndoShift = await page.evaluate(arr => Promise.all(arr.map(id => fetch(`/api/v1/photos/${id}`).then(r => r.json()))), [picks.plain[0].id, picks.plain[1].id]);
  assert.equal(afterUndoShift[0].taken.at, origAt0);
  assert.equal(afterUndoShift[1].taken.at, origAt1);

  // 5) 恢复自动的地点和时间：先清掉 plain[0] 的苏州，再点一次提示都没有手动改过
  const t0 = page.locator(`.tile[data-id="${picks.plain[0].id}"]`);
  await t0.scrollIntoViewIfNeeded();
  await t0.locator(".pick").click({ force: true });
  await page.locator(".bar").getByRole("button", { name: "改地点和时间" }).click();
  await page.getByRole("menuitem", { name: "恢复自动的地点和时间" }).click();
  await page.locator("[data-sonner-toast]", { hasText: "已改 1 张" }).last().waitFor();
  await t0.locator(".pick").click({ force: true });
  await page.locator(".bar").getByRole("button", { name: "改地点和时间" }).click();
  await page.getByRole("menuitem", { name: "恢复自动的地点和时间" }).click();
  await page.locator("[data-sonner-toast]", { hasText: "选中的照片都没有手动改过地点或时间" }).waitFor();
  await page.keyboard.press("Escape");
  await page.locator(".bar").waitFor({ state: "detached" });

  // 6) 纯键盘走通：选照片 -> 打开菜单 -> 打开改地点弹窗 -> 按 Esc 不清空选择并回焦点 -> 再打开 -> 键盘输入并保存 -> 恢复
  await t0.locator(".open").focus();
  await page.keyboard.press("x");
  await page.locator(".bar").waitFor();
  const batchTrigger = page.locator(".bar").getByRole("button", { name: "改地点和时间" });
  await batchTrigger.focus();
  await page.keyboard.press("Enter");
  await page.getByRole("menuitem", { name: "改地点" }).waitFor();
  await page.keyboard.press("Enter");
  await page.getByRole("dialog").waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("dialog").waitFor({ state: "detached" });
  assert.equal(await page.locator(".bar").getByText("已选 1 张").isVisible(), true, "弹窗按 Esc 不应清空已选");
  await page.waitForFunction(() => document.activeElement?.textContent?.includes("改地点和时间"));
  await page.keyboard.press("Enter");
  await page.getByRole("menuitem", { name: "改地点" }).waitFor();
  await page.keyboard.press("Enter");
  await page.getByRole("dialog").waitFor();
  await page.keyboard.type("苏州");
  await page.getByRole("option", { name: /苏州/ }).first().waitFor();
  await page.keyboard.press("Tab");
  await page.keyboard.press("Space"); // 取消勾选“自带定位的照片不改”
  assert.equal(await page.getByRole("checkbox", { name: "自带定位的照片不改" }).getAttribute("data-state"), "unchecked");
  await page.keyboard.press("Tab"); // 取消
  await page.keyboard.press("Tab"); // 保存
  await page.keyboard.press("Enter");
  await page.getByRole("dialog").waitFor({ state: "detached" });
  await page.locator("[data-sonner-toast]", { hasText: "已改 1 张" }).last().waitFor();
  // 还原测试数据
  await page.evaluate(id => fetch(`/api/v1/photos/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ place: null }) }), picks.plain[0].id);

  // 7) 权限隔离：没有 info 权限的家人看不到按钮；只有 info 权限的家人能选中并看到按钮
  const famNoInfoCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
  const famOnlyInfoCtx = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "zh-CN" });
  try {
    const p1 = await famNoInfoCtx.newPage();
    await p1.route("**/api/v1/session", r => r.fulfill({ json: { authenticated: true, mode: "password", role: "family", can: ["star", "albums"], role_name: "无改信息权" } }));
    await p1.goto(`${address.url}/open?token=${address.token}`);
    await p1.locator(".tile img").first().waitFor();
    await p1.locator(".tile .pick").first().click({ force: true });
    await p1.locator(".bar").waitFor();
    assert.equal(await p1.locator(".bar").getByRole("button", { name: "改地点和时间" }).count(), 0);

    const p2 = await famOnlyInfoCtx.newPage();
    await p2.route("**/api/v1/session", r => r.fulfill({ json: { authenticated: true, mode: "password", role: "family", can: ["info"], role_name: "只改信息" } }));
    await p2.goto(`${address.url}/open?token=${address.token}`);
    await p2.locator(".tile img").first().waitFor();
    await p2.locator(".tile .pick").first().click({ force: true });
    await p2.locator(".bar").getByRole("button", { name: "改地点和时间" }).waitFor();
  } finally {
    await famNoInfoCtx.close();
    await famOnlyInfoCtx.close();
  }
  assert.deepEqual(errors, []);
});
