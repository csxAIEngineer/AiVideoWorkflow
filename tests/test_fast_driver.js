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

(async () => {
  await testRenderFailImmediateFirstAsk();
  await testNonFailPauseWaitsForIdle();
  await testPausedReaskRespectsMinInterval();
  await testUserPauseNotAutoResumed();
  await testHumanBusyGates();
  console.log("ok 5 test_fast_driver checks");
})().catch((error) => { console.error(error); process.exit(1); });
