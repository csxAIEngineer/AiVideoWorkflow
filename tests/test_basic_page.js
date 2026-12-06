"use strict";

// W5-basic-page：Basic 三段式（提交/等待/交付）+ 交付那道门。
// 覆盖：
//   - 立项不再问快出/精修：#create-mode 元素与 app.js 里的 modeEl 绑定都被删除，create 显式 mode:"fast"；
//   - 等待段三问卡（在跑什么阶段/还要多久/失败自动重试几次）与 budget_left 缺失时的上界口径；
//   - 交付门文案原文（下载成片 / 进画布精修 → / 不可逆说明）；
//   - 错误卡/撞顶卡上的「转精修继续 →」；
//   - upgrade_to_pro 不可用（RPC 不在 manifest / 服务端 -32601）时降级为「精修暂未开放」。
// 零新依赖：从 front/app.js 切片进 vm 上下文（风格同 tests/test_front_auth.js）。

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const appSource = fs.readFileSync(path.join(__dirname, "..", "front", "app.js"), "utf8");
const indexHtml = fs.readFileSync(path.join(__dirname, "..", "front", "index.html"), "utf8");
const canvasGraphCss = fs.readFileSync(path.join(__dirname, "..", "front", "canvas-graph.css"), "utf8");
const stylesCss = fs.readFileSync(path.join(__dirname, "..", "front", "styles.css"), "utf8");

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
    rpcMissing: (error) => !!(error && error.code === -32601),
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
  assert.ok(card, "fast + done + has_video 应渲染交付门");
  const text = collectText(card);
  assert.ok(text.includes("成片已就绪"));
  assert.ok(text.includes("下载成片"));
  assert.ok(text.includes("进画布精修 →"), "门按钮文案原文");
  assert.ok(text.includes("进入精修后不可回到快出；已确认的稿会原样保留。"), "不可逆说明原文");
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
  assert.ok(ceilingText.includes("转精修继续 →"), "撞顶卡应有转精修继续 →");
  assert.ok(ceilingText.includes("手动重试"));
  assert.ok(ceilingText.includes("转精修不可逆。"), "不可逆说明原文");

  const error = { id: "p1", mode: "fast", status: "error", progress: {} };
  const errorCard = context.stopGateCard(error);
  assert.ok(errorCard, "status=error 应渲染错误卡");
  const errorText = collectText(errorCard);
  assert.ok(errorText.includes("自动返修没修过，快出停在这里"), "错误卡标题原文");
  assert.ok(errorText.includes("转精修继续 →"), "错误卡应有转精修继续 →");

  // 无停止态 / 非 fast → null。
  assert.strictEqual(context.stopGateCard({ id: "p1", mode: "fast", status: "writing", progress: {} }), null);
  assert.strictEqual(context.stopGateCard({ id: "p1", mode: "refine", status: "error", progress: {} }), null);

  // 门背后的真实信号：error=true 的 directive（gate_policy 的 fast-error-giveup 等不落 status=error）。
  vm.runInContext("fastStopDirective = { error: true }", context);
  const directiveCard = context.stopGateCard({ id: "p1", mode: "fast", status: "gate", progress: {} });
  assert.ok(directiveCard, "error=true 的 directive 应显示错误卡");
  assert.ok(collectText(directiveCard).includes("转精修继续 →"));
}

async function testUpgradeDegradation() {
  // 服务端 -32601「没有这个接口」→ 降级为「精修暂未开放」，不抛错、不静默。
  const context = basicContext({
    rpc: async () => { const error = new Error("没有这个接口"); error.code = -32601; throw error; },
  });
  const button = fakeElement("button");
  await context.requestUpgradeToPro({ id: "p1" }, button);
  assert.strictEqual(collectText(button), "精修暂未开放", "-32601 应降级为「精修暂未开放」");
  assert.strictEqual(button.disabled, true);

  // 方法不在 manifest（front/methods.js 无 projects.upgrade_to_pro）→ 同样降级。
  const context2 = basicContext({
    RPC_METHODS: { "projects.create": {} },
    rpc: async () => { throw new Error("不该被调用"); },
  });
  const button2 = fakeElement("button");
  await context2.requestUpgradeToPro({ id: "p1" }, button2);
  assert.strictEqual(collectText(button2), "精修暂未开放", "manifest 缺方法应降级");
  assert.strictEqual(button2.disabled, true);
}

async function testUpgradeSuccess() {
  const calls = [];
  const document = fakeDocument();
  document.querySelector = (sel) => (sel === "#view-canvas" ? { click() { calls.push(["click-canvas"]); } } : null);
  const context = basicContext({
    document,
    current: { id: "p1", mode: "fast" },
    rpc: async (method, params) => { calls.push([method, params]); return { mode: "refine", upgraded: true }; },
    syncControlButtons: (project) => { calls.push(["sync", project && project.mode]); },
    watch: () => { calls.push(["watch"]); },
  });
  const button = fakeElement("button");
  await context.requestUpgradeToPro({ id: "p1" }, button);
  assert.strictEqual(context.current.mode, "refine", "成功后本地 mode 翻成 refine");
  assert.ok(JSON.stringify(calls).includes("projects.upgrade_to_pro"), "应调 projects.upgrade_to_pro");
  assert.ok(calls.some((row) => row[0] === "click-canvas"), "应切到画布视图");
  assert.strictEqual(button.disabled, false, "成功后按钮恢复可点");
}

function testStaticCopy() {
  // 原文照抄防回归：交付门与错误/撞顶卡、降级文案都要在源码里。
  ["进画布精修 →", "进入精修后不可回到快出；已确认的稿会原样保留。",
    "下载成片", "转精修继续 →", "转精修不可逆。", "精修暂未开放",
    "快出已到推进上限", "自动返修没修过，快出停在这里",
  ].forEach((copy) => assert.ok(appSource.includes(copy), "源码应含文案原文：" + copy));
}

function testCanvasGraphWiring() {
  // 加载顺序：canvas-graph.css 必须在 styles.css 之后（id 选择器覆盖布局）。
  const cssLinkAt = indexHtml.indexOf('href="/styles.css');
  const cgCssAt = indexHtml.indexOf('href="/canvas-graph.css');
  assert.ok(cssLinkAt >= 0 && cgCssAt > cssLinkAt, "canvas-graph.css 应在 styles.css 之后加载");

  // 脚本顺序：canvas-graph.js 必须在 app.js 之前（app.js 调 CanvasGraph）。
  const appAt = indexHtml.indexOf('src="/app.js');
  const cgJsAt = indexHtml.indexOf('src="/canvas-graph.js');
  assert.ok(appAt >= 0 && cgJsAt >= 0 && cgJsAt < appAt, "canvas-graph.js 应在 app.js 之前加载");

  // canvas-inspector 退休：不再加载脚本、不再有裸开关按钮。
  assert.ok(!indexHtml.includes('src="/canvas-inspector.js'), "index.html 不应再加载 canvas-inspector.js");
  assert.ok(!indexHtml.includes('id="canvas-inspector-toggle"'), "index.html 不应再有 #canvas-inspector-toggle 裸按钮");

  // app.js 接线：改调 CanvasGraph，不再调 CanvasInspector。
  assert.ok(!appSource.includes("CanvasInspector"), "app.js 不应再引用 CanvasInspector");
  assert.ok(appSource.includes("CanvasGraph.configure({"), "app.js 应接线 CanvasGraph.configure");
  assert.ok(appSource.includes("CanvasGraph.sync(project)"), "app.js 应在 syncControlButtons 调 CanvasGraph.sync");
  assert.ok(appSource.includes("onAuthError: (error) => redirectIfAuthError(error)"), "onAuthError 复用 redirectIfAuthError");
  assert.ok(appSource.includes("onSaved: () => watch()"), "onSaved 触发 watch 刷新");
}

function testCanvasOwnershipAndInfinitePan() {
  // Pro 画布归 CanvasGraph：旧 .wf-node 渲染器必须让位，否则两套同抢 #canvas。
  assert.ok(appSource.includes("function graphActive()"), "应有 graphActive() 判定 Pro 画布所有权");
  assert.ok(/function syncCanvas\(project\)\s*\{[^]*?if \(graphActive\(\)\)/.test(appSource),
    "syncCanvas 在 Pro 下应早退（不渲染 .wf-node）");
  assert.ok(/function patchCanvas\(project\)\s*\{\s*if \(graphActive\(\)\) return/.test(appSource),
    "patchCanvas 在 Pro 下应早退");

  // DOM 画布引擎：Pro 的画布交互（背景平移 / 节点拖拽 / 选中 / 框选）由 canvas-graph.js
  // 自己的 DOM 事件接管，app.js 的 pointerdown 在 Pro 下必须早退，不再启动旧 pan 状态机。
  assert.ok(/function onCanvasPointerDown\(event\)\s*\{[^]*?if \(graphActive\(\)\) return/.test(appSource),
    "Pro 下 pointerdown 应早退，交给 DOM 画布自己的平移/拖拽/选中");
  assert.ok(appSource.includes("CanvasGraph.zoomBy(factor, event.clientX, event.clientY)"), "Pro 滚轮缩放应调 CanvasGraph.zoomBy");
  assert.ok(appSource.includes("CanvasGraph.fit()"), "Pro 适应画面/resize 应调 CanvasGraph.fit");

  // DOM 画布：panBy 把屏幕位移累加到内容层 translate（view.x/view.y）并应用变换；不得钳制平移范围（无限画布）。
  const cg = fs.readFileSync(path.join(__dirname, "..", "front", "canvas-graph.js"), "utf8");
  const panBody = cg.slice(cg.indexOf("function panBy("), cg.indexOf("function setView("));
  assert.ok(/view\.x \+= dx/.test(panBody) && /view\.y \+= dy/.test(panBody),
    "panBy 应把位移累加到内容层 translate（DOM 画布）");
  assert.ok(/applyViewTransform\(\)/.test(panBody), "panBy 应应用内容层变换");
  assert.ok(!/Math\.(max|min)/.test(panBody), "panBy 不得钳制平移范围（无限画布）");
}

function testCanvasLayoutRegression() {
  // 正确模型（FIX2）：视口层 #canvas-wrap 裁剪（styles.css 的 .canvas-wrap 已有
  // position:relative + overflow:hidden），内容层 #canvas 必须 overflow:visible 且不限宽高
  // （被 transform 的内容层不能被裁成细条），检查器 #canvas-inspector 是视口内靠右停靠的
  // absolute 侧栏。旧的「#canvas-wrap 变 flex、.canvas 变 relative + overflow:hidden」是错误设计。
  assert.ok(!/#canvas-wrap\s*\{[^}]*display:\s*flex/.test(canvasGraphCss),
    "#canvas-wrap 不得再被改成 flex（否则裁剪发生在内容层）");
  assert.ok(!/#canvas-wrap\s*>\s*\.canvas\s*\{[^}]*overflow:\s*hidden/.test(canvasGraphCss),
    "内容层 .canvas 不得 overflow:hidden（否则本地 x>457 的节点被裁成细条）");
  assert.ok(!/#canvas-wrap\s*>\s*\.canvas\s*\{[^}]*position:\s*relative/.test(canvasGraphCss),
    "内容层 .canvas 不得 position:relative（应是 absolute 内容层）");
  assert.ok(/#canvas-inspector\s*\{[^}]*position:\s*absolute/.test(canvasGraphCss),
    "#canvas-inspector 应为 absolute 停靠侧栏");
  assert.ok(/#canvas-inspector\s*\{[^}]*right:\s*0/.test(canvasGraphCss),
    "#canvas-inspector 应靠右停靠");
  assert.ok(/#canvas-inspector\s*\{[^}]*width:\s*320px/.test(canvasGraphCss),
    "#canvas-inspector 宽度应为 320px");

  // hidden 覆盖仍在：display:none 压过一切显示规则（id+class 特异性高于 id）。
  assert.ok(/#canvas-wrap\.hidden\s*\{[^}]*display:\s*none/.test(canvasGraphCss), "#canvas-wrap.hidden 必须压过显示");
  assert.ok(/#canvas-inspector\.hidden\s*\{[^}]*display:\s*none/.test(canvasGraphCss), "#canvas-inspector.hidden 必须压过显示");

  // 既有视图（预览/分镜条/缩放）的 hidden 覆盖仍在：styles.css 里显式列了
  // .preview-pane.hidden / .shot-strip.hidden / .stage-zoom.hidden → display:none。
  const hiddenHead = stylesCss.indexOf(".stage-center.hidden");
  assert.ok(hiddenHead >= 0, "styles.css 应有 .stage-center.hidden 覆盖块");
  const hiddenBlock = stylesCss.slice(hiddenHead, hiddenHead + 260);
  ["preview-pane", "shot-strip", "stage-zoom"].forEach((sel) => {
    assert.ok(hiddenBlock.includes("." + sel + ".hidden"), "." + sel + ".hidden 应仍在隐藏覆盖列表");
  });
  assert.ok(/display:\s*none/.test(hiddenBlock), "隐藏覆盖块应含 display:none");
}

function testCanvasInspectorFix() {
  const canvasGraphJs = fs.readFileSync(path.join(__dirname, "..", "front", "canvas-graph.js"), "utf8");

  // ① syncCanvas 在 graphActive 分支不得 replaceChildren（否则清掉 CanvasGraph 的 .node-card 且不回填）。
  const syncFn = appSource.slice(appSource.indexOf("function syncCanvas("), appSource.indexOf("function patchCanvas("));
  const graphBranch = syncFn.slice(syncFn.indexOf("if (graphActive())"), syncFn.indexOf("const plan = nodePlan("));
  assert.ok(graphBranch.includes("return"), "syncCanvas graphActive 分支应 return");
  assert.ok(!graphBranch.includes("replaceChildren"), "syncCanvas graphActive 分支不得 replaceChildren");
  assert.ok(!graphBranch.includes("canvasEdges = []"), "syncCanvas graphActive 分支不得清 canvasEdges");

  // ② canvas-graph 里存在 inspector 渲染出口，且把内容填进 #canvas-inspector（不塞进会被 render() 重建的 #canvas-nodes）。
  assert.ok(canvasGraphJs.includes("function renderInspector("), "canvas-graph 应有 renderInspector 渲染出口");
  assert.ok(canvasGraphJs.includes('document.querySelector("#canvas-inspector")'), "renderInspector 应查询 #canvas-inspector");
  assert.ok(/renderInspector\(\);/.test(canvasGraphJs), "render() 应调用 renderInspector 保持检查器存在");
  assert.ok(canvasGraphJs.includes("submitBtn.addEventListener"), "检查器应有「提交修改」动作");
  assert.ok(canvasGraphJs.includes("revertBtn.addEventListener"), "检查器应有「回滚」动作");

  // ③ app.js 已给 CanvasGraph.configure 接线 onSelect。
  assert.ok(appSource.includes("onSelect:"), "CanvasGraph.configure 应接线 onSelect");
}

function testProCanvasFullWidth() {
  // ① configure 注入 project 数据源（graph-v2 用它读 project.images / project.clips）。
  assert.ok(appSource.includes("getProject: () => current"), "CanvasGraph.configure 应注入 getProject: () => current");

  // ② 画布全宽：进入 Pro 画布视图时复用现有 setChatOpen 收起对话栏，persist=false 不覆盖用户偏好。
  assert.ok(appSource.includes("function collapseChatForCanvas()"), "应有 collapseChatForCanvas 默认收起触发点");
  const collapseFn = appSource.slice(appSource.indexOf("function collapseChatForCanvas()"));
  assert.ok(collapseFn.includes("if (!graphActive()) return;"), "collapseChatForCanvas 应先以 graphActive() 门控（Basic/fast 不受影响）");
  assert.ok(collapseFn.includes('if (centerView !== "canvas") return;'), "预览视图不应收起聊天栏");
  assert.ok(collapseFn.includes("setChatOpen(false, false)"), "应复用 setChatOpen(false, false) 默认收起");
  assert.ok(collapseFn.includes("CanvasGraph.fit()"), "收起后应调 CanvasGraph.fit() 适配新画布尺寸");

  // ③ 轮询拿到新 project 时，仅在 images/clips 签名变化才重绘节点图，避免每秒重建 DOM 抖动。
  assert.ok(appSource.includes("function projectMediaSignature("), "应有 images/clips 签名函数");
  assert.ok(appSource.includes("mediaBefore !== projectMediaSignature(current)"), "仅签名变化才触发 CanvasGraph.render()");
  assert.ok(appSource.includes("CanvasGraph.render()"), "应调用 CanvasGraph.render() 刷新节点图");
}

(async () => {
  testNoCreateMode();
  testBasicThreeQuestions();
  testDeliveryGate();
  testStopGateCard();
  await testUpgradeDegradation();
  await testUpgradeSuccess();
  testStaticCopy();
  testCanvasGraphWiring();
  testCanvasOwnershipAndInfinitePan();
  testCanvasLayoutRegression();
  testCanvasInspectorFix();
  testProCanvasFullWidth();
  console.log("ok 12 test_basic_page checks");
})().catch((error) => { console.error(error); process.exit(1); });
