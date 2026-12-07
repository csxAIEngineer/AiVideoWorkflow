"use strict";

// Basic 快出页回归（Pro 层删除后）：提交/等待/交付三段 + 有界停止卡。
// 覆盖：
//   - 立项不再问快出/精修：#create-mode 元素与 app.js 里的 modeEl 绑定都被删除，create 显式 mode:"fast"；
//   - 等待段三问卡（在跑什么阶段/还要多久/失败自动重试几次）与 budget_left 缺失时的上界口径；
//   - 交付卡文案（成片已就绪 / 下载成片），且不再含任何精修邀约；
//   - 错误卡/撞顶卡上的「手动重试」，且不再含升级门按钮；
//   - Pro 层文案与接线（进画布精修/转精修/CanvasGraph/graphActive）已从源码清除。
// 零新依赖：从 front/app.js 切片进 vm 上下文（风格同 tests/test_front_auth.js）。

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const appSource = fs.readFileSync(path.join(__dirname, "..", "front", "app.js"), "utf8");
const indexHtml = fs.readFileSync(path.join(__dirname, "..", "front", "index.html"), "utf8");

const blockStart = appSource.indexOf("const PROJECT_MODEL_CALL_LIMIT = 60;");
const blockEnd = appSource.indexOf("\n// 快出决策 note 记入现有事件流");
assert.ok(blockStart >= 0 && blockEnd > blockStart, "basic block not found in app.js");
const basicBlock = appSource.slice(blockStart, blockEnd);

// --- 极简 DOM 桩：只需 append/textContent/className/addEventListener ---

function collectText(node) {
  if (node == null) return "";
  if (node.nodeType === 3) return String(node.data || "");
  if (node._textContent != null) return node._textContent;
  return (node.children || []).map(collectText).join("");
}

function fakeElement(tag) {
  const el = {
    nodeType: 1,
    tagName: String(tag || "div").toLowerCase(),
    className: "",
    children: [],
    attributes: {},
    listeners: {},
    _textContent: null,
    append(...items) {
      items.forEach((item) => { if (item != null) this.children.push(item); });
    },
    appendChild(item) { this.children.push(item); return item; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  };
  Object.defineProperty(el, "textContent", {
    get() { return collectText(el); },
    set(value) { el._textContent = value == null ? "" : String(value); el.children = []; },
  });
  return el;
}

function fakeTextNode(text) {
  return { nodeType: 3, data: String(text) };
}

function fakeDocument() {
  return {
    createElement(tag) { return fakeElement(tag); },
    createTextNode(text) { return fakeTextNode(text); },
    querySelector() { return null; },
  };
}

const JOB_STEPS = ["立项锁定", "赛道分流", "剧本", "资产锁定", "分镜", "提示词封装", "投喂机检", "分镜衔接"];

function basicContext(extra) {
  const context = Object.assign({
    Object, JSON, String, Number, Promise,
    document: fakeDocument(),
    autoRun: () => null,
    workerWaiting: () => false,
    workerWaitText: () => "等待中",
    inDrill: () => false,
    jobIndex: () => 3,
    elapsedLabel: () => "已用 2 分 10 秒",
    JOB_STEPS,
    rpc: async () => ({}),
    redirectIfAuthError: () => false,
    setSaveState: () => {},
    syncControlButtons: () => {},
    watch: () => {},
    postControl: () => {},
    current: null,
    alert: () => {},
  }, extra || {});
  vm.createContext(context);
  vm.runInContext(basicBlock, context);
  return context;
}

function testNoCreateMode() {
  assert.ok(!indexHtml.includes('id="create-mode"'), "index.html 不应再有 #create-mode 下拉");
  assert.ok(!appSource.includes('querySelector("#create-mode")'), "app.js 不应再读取 #create-mode");
  assert.ok(!appSource.includes("modeEl"), "app.js 不应再有 modeEl 绑定");
  assert.ok(appSource.includes('mode: "fast"'), "startBrief 应硬编码 mode: \"fast\"");
  assert.ok(!appSource.includes('modeEl.value === "fast"'), "不应再有三元 mode 选择");
}

function testBasicThreeQuestions() {
  const context = basicContext();
  const project = { id: "p1", mode: "fast", status: "writing", progress: { percent: 42 } };
  const card = context.basicThreeQuestions(project);
  assert.ok(card, "fast 运行中项目应渲染三问卡");
  const text = collectText(card);
  assert.ok(text.includes("在跑什么阶段"), "三问之一：在跑什么阶段");
  assert.ok(text.includes("还要多久"), "三问之一：还要多久");
  assert.ok(text.includes("失败自动重试几次"), "三问之一：失败自动重试几次");
  assert.ok(text.includes("30 分钟"), "PROJECT_WALL_S=1800s → 本步最多 30 分钟");
  assert.ok(text.includes("1800 秒"), "应写明服务端墙钟上界 1800 秒");
  assert.ok(text.includes("第 4/8 段"), "jobIndex=3 → 第 4/8 段");
  assert.ok(text.includes("用尽转有界错误卡"), "重试用尽应转有界错误卡");
  // budget_left 拿不到时给上界口径，而不是假倒计时。
  assert.ok(text.includes("行级 budget.model"), "拿不到 budget_left 时应报行级 budget.model 上界口径");
  // budget_left 拿到时显示「还剩 N 次」。
  vm.runInContext("fastBudgetLeft = 1", context);
  const retryText = collectText(context.basicThreeQuestions(project));
  assert.ok(retryText.includes("本步自动重试还剩 1 次"), "有 budget_left 时应显示还剩 N 次");
  // 非 fast / done / error 不渲染三问卡。
  assert.strictEqual(context.basicThreeQuestions({ id: "p1", mode: "refine", status: "writing", progress: {} }), null);
  assert.strictEqual(context.basicThreeQuestions({ id: "p1", mode: "fast", status: "done", progress: {} }), null);
  assert.strictEqual(context.basicThreeQuestions({ id: "p1", mode: "fast", status: "error", progress: {} }), null);
}

function testDeliveryGate() {
  const context = basicContext();
  const project = { id: "p1", mode: "fast", status: "done", has_video: true, video_url: "/media/x.mp4" };
  const card = context.deliveryGateCard(project);
  assert.ok(card, "fast + done + has_video 应渲染交付卡");
  const text = collectText(card);
  assert.ok(text.includes("成片已就绪"));
  assert.ok(text.includes("下载成片"));
  assert.ok(!text.includes("进画布精修"), "Pro 已删除：交付卡不应再有精修邀约");
  assert.strictEqual(context.deliveryGateCard({ id: "p1", mode: "fast", status: "done", has_video: false }), null);
  assert.strictEqual(context.deliveryGateCard({ id: "p1", mode: "refine", status: "done", has_video: true }), null);
}

function testStopGateCard() {
  const context = basicContext();
  const ceiling = { id: "p1", mode: "fast", status: "writing", progress: { pipeline: { policy: { model_calls_total: 60 } } } };
  const ceilingCard = context.stopGateCard(ceiling);
  assert.ok(ceilingCard, "撞顶（60 次）应渲染撞顶卡");
  const ceilingText = collectText(ceilingCard);
  assert.ok(ceilingText.includes("快出已到推进上限"), "撞顶卡标题原文");
  assert.ok(ceilingText.includes("累计推进了 60 次"), "撞顶卡正文应提到 60 次");
  assert.ok(ceilingText.includes("手动重试"));
  assert.ok(!ceilingText.includes("转精修"), "Pro 已删除：撞顶卡不应再有转精修");

  const error = { id: "p1", mode: "fast", status: "error", progress: {} };
  const errorCard = context.stopGateCard(error);
  assert.ok(errorCard, "status=error 应渲染错误卡");
  const errorText = collectText(errorCard);
  assert.ok(errorText.includes("自动返修没修过，快出停在这里"), "错误卡标题原文");
  assert.ok(!errorText.includes("转精修"), "Pro 已删除：错误卡不应再有转精修");

  // 无停止态 / 非 fast → null。
  assert.strictEqual(context.stopGateCard({ id: "p1", mode: "fast", status: "writing", progress: {} }), null);
  assert.strictEqual(context.stopGateCard({ id: "p1", mode: "refine", status: "error", progress: {} }), null);

  // 门背后的真实信号：error=true 的 directive（gate_policy 的 fast-error-giveup 等不落 status=error）。
  vm.runInContext("fastStopDirective = { error: true }", context);
  const directiveCard = context.stopGateCard({ id: "p1", mode: "fast", status: "gate", progress: {} });
  assert.ok(directiveCard, "error=true 的 directive 应显示错误卡");
  assert.ok(collectText(directiveCard).includes("手动重试"));
}

function testStaticCopy() {
  // 原文照抄防回归：交付卡与错误/撞顶卡的基础文案要在源码里。
  ["下载成片", "快出已到推进上限", "自动返修没修过，快出停在这里"].forEach((copy) => {
    assert.ok(appSource.includes(copy), "源码应含文案原文：" + copy);
  });
  // Pro 层文案必须已从源码清除。
  ["进画布精修", "转精修继续", "转精修不可逆", "精修暂未开放", "projects.upgrade_to_pro"].forEach((copy) => {
    assert.ok(!appSource.includes(copy), "Pro 已删除，源码不应再含：" + copy);
  });
}

function testProLayerPurged() {
  // Pro 画布接线整体清除：CanvasGraph/graphActive/升级门函数与 DOM 挂载点都不存在。
  ["CanvasGraph", "graphActive", "upgradeGateButton", "requestUpgradeToPro",
    "collapseChatForCanvas", "syncCanvasChat", "projectMediaSignature",
    "canvas-inspector", "showUpgradeUnavailable"].forEach((sym) => {
    assert.ok(!appSource.includes(sym), "app.js 不应再引用 " + sym);
  });
  assert.ok(!indexHtml.includes("canvas-graph"), "index.html 不应再加载 canvas-graph 资源");
  assert.ok(!indexHtml.includes("canvas-inspector"), "index.html 不应再有 #canvas-inspector");
}

(async () => {
  testNoCreateMode();
  testBasicThreeQuestions();
  testDeliveryGate();
  testStopGateCard();
  testStaticCopy();
  testProLayerPurged();
  console.log("ok 6 test_basic_page checks");
})().catch((error) => { console.error(error); process.exit(1); });
