"use strict";

// fast-driver.js 的 paused 低频通道（docs/gate-policy.md §11 末尾的过期表述已更正：
// 该通道在 9826ff6 已实现，此前零测试覆盖）。这里补齐验证，不改驱动逻辑。
//
// 覆盖：
//   - render_fail 迹象（view.render_failed / pipeline.render_failed / stage 前缀
//     「已暂停：生图失败」）→ 立即首问一次；
//   - 非失败迹象的 paused → 须 ~15s 未动才问；
//   - 两次 decide 间隔 ≥ PAUSED_POLL_MS(15s)；
//   - 用户手动暂停（非失败迹象 paused）不被客户端自动 resume/reset（交服务端 wait_human）；
//   - humanBusy 遇 done / error / retouching / debug_llm 不问 decide。
//
// 零新依赖：从源码进 vm 上下文，注入假时钟与桩 rpc（风格同 tests/test_watch_poll.js）。

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const source = fs.readFileSync(path.join(__dirname, "..", "front", "fast-driver.js"), "utf8");

function makeClock(start) {
  let now = start == null ? 1700000000000 : start;
  return {
    now() { return now; },
    advance(ms) { now += ms; },
  };
}

function makeDriver(clock, opts) {
  opts = opts || {};
  const calls = [];          // [method, params]
  const onWaitHuman = [];
  const onError = [];
  const onExecuted = [];
  const onDecision = [];

  const decideImpl = opts.decide || (() => ({ rule_id: "stub", wait_human: true, rpc: null, params: {} }));

  const deps = {
    rpc: async (method, params) => {
      calls.push([method, params]);
      if (method === "policy.decide") return decideImpl(params);
      return { ok: true };
    },
    getView: opts.getView || (() => null),
    isHumanBusy: opts.isHumanBusy || (() => false),
    onWaitHuman: (d) => { onWaitHuman.push(d); },
    onError: (d) => { onError.push(d); },
    onExecuted: (d) => { onExecuted.push(d); },
    onDecision: (d) => { onDecision.push(d); },
  };

  const context = {
    Object, String, JSON, Promise, Array, Math,
    Date: { now: () => clock.now() },
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  const driver = context.FastDriver;
  assert.ok(driver, "fast-driver.js should export FastDriver");
  driver.configure(deps);
  return { driver, calls, onWaitHuman, onError, onExecuted, onDecision };
}

async function settle() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  await new Promise((resolve) => setImmediate(resolve));
}

function decideCalls(calls) {
  return calls.filter((row) => row[0] === "policy.decide").length;
}

function pausedView(extra) {
  const view = {
    id: "p1", mode: "fast", status: "paused",
    progress: { phase: "paused", pipeline: {}, question: { id: "", options: [] } },
  };
  return Object.assign(view, extra || {});
}

async function testRenderFailImmediateFirstAsk() {
  const failViews = [
    { name: "view.render_failed", view: pausedView({ render_failed: true }) },
    { name: "pipeline.render_failed", view: pausedView({ progress: { phase: "paused", pipeline: { render_failed: true }, question: { id: "", options: [] } } }) },
    { name: "stage 前缀", view: pausedView({ stage: "已暂停：生图失败（图1）" }) },
  ];
  for (const item of failViews) {
    const clock = makeClock();
    const { driver, calls } = makeDriver(clock, {});
    driver.start("p1");
    driver.feed(item.view);
    await settle();
    assert.strictEqual(decideCalls(calls), 1, item.name + " 应立即首问一次");
    driver.stop();
  }
}

async function testNonFailPauseWaitsForIdle() {
  const clock = makeClock();
  const { driver, calls } = makeDriver(clock, {});
  driver.start("p1");
  const view = pausedView(); // 无 render_fail 迹象：须 ~15s 未动才问
  driver.feed(view);
  await settle();
  assert.strictEqual(decideCalls(calls), 0, "刚暂停未满 15s 不问");
  clock.advance(15000);
  driver.feed(view); // 视图未动，但已过 15s
  await settle();
  assert.strictEqual(decideCalls(calls), 1, "15s 未动才问");
  driver.stop();
}

async function testPausedReaskRespectsMinInterval() {
  const clock = makeClock();
  const { driver, calls } = makeDriver(clock, {});
  driver.start("p1");
  const view = pausedView({ render_failed: true });
  driver.feed(view);
  await settle();
  assert.strictEqual(decideCalls(calls), 1);
  driver.feed(view); // 立即再喂：不足 15s
  await settle();
  assert.strictEqual(decideCalls(calls), 1, "两次询问间隔必须 ≥ PAUSED_POLL_MS");
  clock.advance(15000);
  driver.feed(view);
  await settle();
  assert.strictEqual(decideCalls(calls), 2, "满 15s 后才允许再问");
  driver.stop();
}

async function testUserPauseNotAutoResumed() {
  const clock = makeClock();
  const decide = () => ({ rule_id: "fast-unmatched-human", wait_human: true, rpc: null, params: {} });
  const { driver, calls, onWaitHuman } = makeDriver(clock, { decide });
  driver.start("p1");
  driver.feed(pausedView()); // 首次见到该视图：lastMoveAt 记到当前
  await settle();
  assert.strictEqual(decideCalls(calls), 0, "未满 15s 未动不问");
  clock.advance(15000);
  driver.feed(pausedView()); // 用户手动暂停：无失败迹象，客户端只问得到，安全性在服务端
  await settle();
  assert.strictEqual(decideCalls(calls), 1, "用户暂停也要问 decide（交服务端裁决）");
  assert.strictEqual(onWaitHuman.length, 1, "服务端 wait_human → 交人工，客户端不自动动作");
  const methods = calls.map((row) => row[0]);
  assert.ok(!methods.includes("projects.resume"), "客户端绝不自动 resume");
  assert.ok(!methods.includes("projects.reset"), "客户端绝不自动 reset");
  driver.stop();
}

async function testHumanBusyGates() {
  const base = () => ({ id: "p1", mode: "fast", status: "gate", progress: { phase: "gate_script", pipeline: {}, question: { id: "script", options: ["继续"] } } });
  const cases = [
    { name: "done", view: { id: "p1", mode: "fast", status: "done", can_reply: true, progress: { phase: "prompts_ready", pipeline: {}, question: { id: "", options: [] } } } },
    { name: "error", view: { id: "p1", mode: "fast", status: "error", progress: { phase: "images", pipeline: {}, question: { id: "", options: [] } } } },
    { name: "retouching", view: Object.assign(base(), { progress: { phase: "gate_script", retouching: true, pipeline: {}, question: { id: "script", options: ["继续"] } } }) },
    { name: "debug_llm", view: Object.assign(base(), { debug_llm: true }) },
  ];
  for (const item of cases) {
    const clock = makeClock();
    const { driver, calls } = makeDriver(clock, {});
    driver.start("p1");
    driver.feed(item.view);
    await settle();
    assert.strictEqual(decideCalls(calls), 0, item.name + " 不问 decide");
    driver.stop();
  }
}

// ---------------------------------------------------------------- 立项必选出镜路线 × 驱动通道
//
// lead 2026-12-09 决策：`projects.create` 必须带 route_pack（旧行为「空串照发、后端落默认」作废），
// 前端发送区加了路线门禁。driver 喂的是**已立项**项目的 tick，走 projects.send_message，
// 那条路没有路线可带 —— 所以门禁一旦判错（把在跑的项目当新项目），driver 每喂一帧就会
// 把下拉解锁 + 把发送按钮按住。这里钉住三件依赖：
//   1) 门禁判定复用既有状态 `current` / `current.can_reply`，不另造「是否已立项」标记；
//   2) 只读回显读 `progress.route_pack`，故 `progress` 与 `can_reply` 都必须留在 TICK_FIELDS 里；
//   3) driver 自己不立项（从不发 projects.create），必选门禁与它无关，别去那儿加第二条判定。

async function testRouteGateKeepsDriverPath() {
  const appSource = fs.readFileSync(path.join(__dirname, "..", "front", "app.js"), "utf8");

  // 注意 JS 的 `split(sep, limit)` 是**截断结果数组**（不像 python 的 maxsplit），一律 indexOf + slice。
  const gateAt = appSource.indexOf("function routeGateState(project) {");
  assert.ok(gateAt >= 0, "app.js 应有 routeGateState（立项门禁判定）");
  const gate = appSource.slice(gateAt).split("\n}")[0];
  assert.ok(gate.indexOf("!(project && project.can_reply)") >= 0,
    "立项判定必须复用 can_reply（与 form submit 的分界同一条式子），不许另造标记");

  const tickAt = appSource.indexOf("const TICK_FIELDS = [");
  assert.ok(tickAt >= 0, "app.js 应有 TICK_FIELDS");
  const tick = appSource.slice(tickAt).split("];")[0];
  assert.ok(tick.indexOf('"progress"') >= 0, "TICK_FIELDS 要带 progress：只读回显的路线在它里面");
  assert.ok(tick.indexOf('"can_reply"') >= 0, "TICK_FIELDS 要带 can_reply：门禁判定读它");

  // driver 侧：喂进失败暂停帧，只问 decide / 控制，绝不出现 projects.create。
  const clock = makeClock();
  const { driver, calls } = makeDriver(clock, {});
  driver.start("p1");
  driver.feed(pausedView({ render_failed: true }));
  await settle();
  const methods = calls.map((row) => row[0]);
  assert.ok(methods.indexOf("projects.create") < 0, "FastDriver 不立项，路线必选不该在那条路上再加一道");
  assert.ok(methods.indexOf("policy.decide") >= 0, "本用例确实跑到了 driver 的 rpc 通道");
  driver.stop();
}

(async () => {
  await testRenderFailImmediateFirstAsk();
  await testNonFailPauseWaitsForIdle();
  await testPausedReaskRespectsMinInterval();
  await testUserPauseNotAutoResumed();
  await testHumanBusyGates();
  await testRouteGateKeepsDriverPath();
  console.log("ok 6 test_fast_driver checks");
})().catch((error) => { console.error(error); process.exit(1); });
