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
    dataset: {},
    value: "",
    disabled: false,
    _textContent: null,
    replaceChildren() { this.children = []; },
    append(...items) {
      items.forEach((item) => { if (item != null) this.children.push(item); });
    },
    appendChild(item) { this.children.push(item); return item; },
    setAttribute(name, value) { this.attributes[name] = String(value); },
    getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; },
    addEventListener(name, fn) { this.listeners[name] = fn; },
  };
  Object.defineProperty(el, "textContent", {
    get() { return collectText(el); },
    set(value) { el._textContent = value == null ? "" : String(value); el.children = []; },
  });
  const classes = {
    add(name) { if (!classes.contains(name)) el.className = (el.className + " " + name).trim(); },
    remove(name) { classes._set(el.className.split(" ").filter((item) => item && item !== name)); },
    contains(name) { return el.className.split(" ").indexOf(name) >= 0; },
    toggle(name, on) {
      const want = on === undefined ? !classes.contains(name) : !!on;
      if (want) classes.add(name); else classes.remove(name);
      return want;
    },
    _set(list) { el.className = list.join(" "); },
  };
  el.classList = classes;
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

// ---------------------------------------------------------------- 立项必选出镜路线（P3-C 后半）
//
// 这一组翻了旧口径：旧行为是「`route_pack` 交空串给后端，由后端落默认路线」（app.js 里那句
// 注释），lead 2026-12-09 的决策把它作废——立项前**必须**选一条出镜路线，后端同一条改成
// 「多包端不带 route_pack → 400 + `error.data.code === "ROUTE_PACK_REQUIRED"`，不猜默认包」。
// 之前两个 web 层文件都没有断言钉过「空串照发」（grep 无 route_pack），所以这里没有旧断言要改，
// 而是把新契约钉死：未选 → 发送被拦且不发 create；选完 → create 带正确 route_pack；
// 投影失败/空数组 → 不回落、继续按住；只有一条可见包 → 自动选中（判据是条数，不是包名）；
// 已立项 → 只读回显且不拦 send_message。撞回 400 时只认 code，**不匹配文案**。

const routeBlockStart = appSource.indexOf("async function loadRoutePacks() {");
// 从 loadRoutePacks 往后找 section 末尾：`// ① 全能参考` 这句在 2251 行也出现过，必须定向搜。
const routeBlockEnd = appSource.indexOf("// ① 全能参考 / ② 首尾帧 与 model 这两道锁", routeBlockStart);
const syncBlockStart = appSource.indexOf("function syncComposer() {");
const syncBlockEnd = appSource.indexOf("function workflowMode(project) {");
const briefBlockStart = appSource.indexOf("async function startBrief(text) {");
const briefBlockEnd = appSource.indexOf("async function sendText(text) {");
assert.ok(routeBlockStart >= 0 && routeBlockEnd > routeBlockStart, "路线包选择器 block not found in app.js");
assert.ok(syncBlockStart >= 0 && syncBlockEnd > syncBlockStart, "syncComposer block not found in app.js");
assert.ok(briefBlockStart >= 0 && briefBlockEnd > briefBlockStart, "startBrief block not found in app.js");

// 三段连成一个可跑的最小页面：路线投影 + 发送门禁（syncComposer）+ 立项（startBrief）。
const routeSource = [
  // app.js 的模块级状态与文案常量（真源在 app.js，这里只是切片入口）。
  'let routePacks = [];',
  'let routePackDefault = "";',
  'let RPC_CLIENT = "basic";',
  'let current = null;',
  'let sending = false;',
  'let otherOpen = false;',
  'let draftMaterials = [];',
  'const ROUTE_PLACEHOLDER_TEXT = "选出镜路线";',
  'const ROUTE_UNAVAILABLE_TEXT = "路线列表读不到";',
  'const ROUTE_UNRECORDED_TEXT = "立项时未记路线";',
  'const routeRequiredEl = document.querySelector("#route-required");',
  'const ROUTE_REQUIRED_CODE = "ROUTE_PACK_REQUIRED";',
  'let routeProjectionError = "";',
  'let routeProjectionTried = false;',
  'let routeOptionsKey = "";',
  appSource.slice(routeBlockStart, routeBlockEnd),
  appSource.slice(syncBlockStart, syncBlockEnd),
  appSource.slice(briefBlockStart, briefBlockEnd),
].join("\n");

// 投影 fixture：id 用中性名（测试里也不拿包名当判据），并塞进 platform/host 这类
// 内部字段，验证它们**上不了选项文字**。
function packRow(id, label, badge, price, unitMax, presets) {
  return {
    // short = 下拉里显示的那一行（名字 + 秒数）。真实数据来自 config/route_packs.json 的
    // label.short；badge/单段/价格走 hover title，不在选项里拼（拼过，出现过
    // 「HappyWan · 单段 ≤45 秒 · 高速 · 单段 ≤45s」这种同一数字两遍）。
    id: id, short: label + " " + unitMax + "秒", label: label, badge: badge,
    desc: label + " 说明", price_hint: price,
    unit_seconds: [2, unitMax], smart_duration: true, total_presets: presets,
    ref_slots: { image: 9, video: 1, audio: 1 }, resolutions: [720], ratios: ["16:9"],
    render_allowed: true, tier: "t", platform: "minimax", host: "http://127.0.0.1:9999",
  };
}

function routeHarness() {
  const select = fakeElement("select");
  const label = fakeElement("label");
  const hint = fakeElement("span");
  hint.className = "debug-note hidden";
  const required = fakeElement("span");          // 红色「必选」chip
  required.className = "route-required hidden";
  const send = fakeElement("button");
  const briefEl = fakeElement("div");
  const modelEl = fakeElement("select");
  const templateEl = fakeElement("select");
  const calls = [];
  const durationCalls = [];
  const alerts = [];
  const box = { packs: { packs: [], default: "" }, createError: null };
  const context = Object.assign({
    Object, Array, JSON, String, Number, Boolean, Math, Promise, Set,
    document: {
      createElement: (tag) => fakeElement(tag),
      createTextNode: (text) => fakeTextNode(text),
      // 切片里那行 `const routeRequiredEl = document.querySelector("#route-required")`
      // 会遮蔽 context 上的同名注入值，所以假 document 必须真的应答这个 id；
      // 否则实现里的 `if (routeRequiredEl && ...)` 永远跳过，chip 看着像没生效。
      querySelector: (sel) => (sel === "#route-required" ? required : null),
    },
    rpc: async (method, params) => {
      calls.push([method, params]);
      if (method === "video.packs.list") {
        if (box.packs instanceof Error) throw box.packs;
        return box.packs;
      }
      if (method === "projects.create" && box.createError) throw box.createError;
      return { id: "p-new", can_reply: true, status: "gate", progress: { route_pack: params.route_pack } };
    },
    minimaxVideoEl: select,
    minimaxVideoLabel: label,
    routeHintEl: hint,
    routeRequiredEl: required,
    modelEl: modelEl,
    templateEl: templateEl,
    briefEl: briefEl,
    send: send,
    form: fakeElement("form"),
    latestOptions: () => [],
    freeReplyClosed: () => false,
    isDurationAsk: () => false,
    setBriefDisabled: () => {},
    setBriefPlaceholder: () => {},
    syncControlButtons: () => {},
    setDurationRoute: (presets, unit) => durationCalls.push([presets, unit]),
    clearDurationRoute: () => durationCalls.push(null),
    captureComposerSend: () => ({ text: "做一条 30 秒的猫窝广告", ids: [] }),
    clearDraftMaterials: () => {},
    adoptProject: () => {},
    draftMaterialRecord: () => ({}),
    fileToBase64: async () => "",
    selectedModel: () => "qwen3.8-flash",
    selectedTemplate: () => "",
    redirectIfAuthError: () => false,
    alert: (message) => alerts.push(message),
    debugEl: null, debugPromptEl: null, debugIntentEl: null, soundtrackEl: null, hookEl: null,
  });
  vm.createContext(context);
  vm.runInContext(routeSource, context);
  return {
    context: context, select: select, label: label, hint: hint,
    send: send, briefEl: briefEl, modelEl: modelEl, templateEl: templateEl,
    calls: calls, durationCalls: durationCalls, alerts: alerts, box: box,
    optionTexts() { return select.children.map((item) => item.textContent); },
    optionTitles() { return select.children.map((item) => item.title || ""); },
    required: required,
    createCalls() { return calls.filter((row) => row[0] === "projects.create"); },
    lastDuration() { return durationCalls[durationCalls.length - 1]; },
    hintShown() { return !hint.classList.contains("hidden") && !!hint.textContent; },
  };
}

async function testRouteGate() {
  // ① 投影读不到（RPC 抛错）：不许静默回落默认路线。
  const down = routeHarness();
  down.box.packs = new Error("503 路线表读不到");
  await down.context.loadRoutePacks();
  assert.strictEqual(down.context.selectedRoutePackId(), "", "投影读不到时不得回落任何包名");
  assert.strictEqual(down.select.children.length, 1, "读不到时只有一条「读不到」，不摆可选包");
  assert.ok(down.optionTexts()[0].includes("路线列表读不到"));
  assert.strictEqual(down.select.disabled, true);
  assert.strictEqual(down.send.disabled, true, "投影读不到 → 发送按钮保持 disabled");
  assert.ok(down.hintShown() && down.hint.textContent.includes("路线列表读不到"), "读不到要有可见提示");
  assert.strictEqual(down.lastDuration(), null, "没有选定路线就退回时长兜底格");
  await down.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(down.createCalls().length, 0, "投影读不到时绝不发 projects.create");

  // ② RPC 成功但 packs 是空数组（表在、没有 active 包）＝同样无可选路线，不能因「RPC 没报错」就放行。
  const empty = routeHarness();
  empty.box.packs = { packs: [], default: "" };
  await empty.context.loadRoutePacks();
  assert.strictEqual(empty.send.disabled, true, "空列表不许因为「RPC 没报错」就放行");
  assert.ok(empty.hint.textContent.includes("本端没有可选路线"), empty.hint.textContent);
  assert.ok(empty.optionTexts()[0].includes("本端没有可选路线"));
  assert.strictEqual(empty.context.selectedRoutePackId(), "", "空投影不回落默认包");
  await empty.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(empty.createCalls().length, 0);

  // ②b 首屏还没回话（读取中）：一样按住发送，但话不说成「读不到」。
  const pending = routeHarness();
  pending.context.syncComposer();
  assert.strictEqual(pending.send.disabled, true, "投影还没到位时发送保持禁用");
  assert.ok(pending.hint.textContent.includes("读取中"), pending.hint.textContent);
  assert.ok(!pending.hint.textContent.includes("读不到"), "首屏那一瞬不该报「读不到」");
  await pending.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(pending.createCalls().length, 0);

  // ③ 多包端：默认空占位，未选就拦；选项文字全部来自投影且不泄漏内部字段。
  const many = routeHarness();
  many.box.packs = {
    packs: [packRow("pack-a", "云端标清", "标清", "1 元/条", 30, [15, 30]),
            packRow("pack-b", "云端高清", "高清", "2 元/条", 45, [15, 30, 60])],
    default: "pack-a",
  };
  await many.context.loadRoutePacks();
  assert.strictEqual(many.select.value, "", "多包端默认必须是空占位，不是后端 default");
  assert.strictEqual(many.context.selectedRoutePackId(), "");
  assert.strictEqual(many.send.disabled, true, "未选路线 → 发送按钮 disabled");
  assert.strictEqual(many.optionTexts()[0], "选出镜路线");
  assert.strictEqual(many.optionTexts()[1], "云端标清 30秒", "选项文字只留短名");
  assert.ok(!many.optionTexts()[1].includes("·"), "短名里不该再有分隔符（说明拼接回来了）");
  // 信息不许丢：badge / 单段窗 / 价格 / 参考位 都要在 hover title 里
  const title = many.optionTitles()[1];
  assert.ok(title.includes("单段 2–30 秒"), title);
  assert.ok(title.includes("参考位 图9"), title);
  assert.ok(title.includes("云端标清 说明"), title);
  const blob = many.optionTexts().join("|") + "|" + many.label.title;
  assert.ok(!blob.includes("minimax") && !blob.includes("127.0.0.1"), "选项不许出现 platform/host 等内部字段");
  // 投影就绪后必须重画一次：loadRoutePacks 只填 option，门禁与必选 chip 由 syncComposer 决定。
  many.context.syncComposer();
  assert.strictEqual(many.hint.textContent, "", "「有得选却没选」不再占一条提示");
  assert.ok(!many.required.classList.contains("hidden"), "未选时红色「必选」必须亮着");
  await many.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(many.createCalls().length, 0, "没选路线时 startBrief 也过不去（不交空串给后端）");
  assert.ok(!many.alerts.length, "被门禁拦下时不弹 alert");

  // ④ 选完路线：放行、收提示、时长口径接上，create 带正确 route_pack。
  many.select.value = "pack-b";
  many.select.listeners.change();
  assert.strictEqual(many.context.selectedRoutePackId(), "pack-b");
  assert.ok(many.required.classList.contains("hidden"), "选上之后红色「必选」要自己灭");
  assert.strictEqual(many.send.disabled, false, "选好路线就该放行");
  assert.ok(!many.hintShown(), "放行后提示条要收掉");
  assert.deepStrictEqual(many.lastDuration(), [[15, 30, 60], [2, 45]], "时长预设与单段上限跟着选定路线走");
  await many.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(many.createCalls().length, 1);
  assert.strictEqual(many.createCalls()[0][1].route_pack, "pack-b", "projects.create 必须带上选定的那条");

  // ⑤ 只有一条可见包：自动选中，不逼人再点一次（判据是投影条数，不是包名）。
  const single = routeHarness();
  single.box.packs = { packs: [packRow("pack-only", "唯一路线", "", "", 30, [15])], default: "" };
  await single.context.loadRoutePacks();
  assert.strictEqual(single.select.value, "pack-only", "单包端自动选中");
  assert.strictEqual(single.send.disabled, false, "单包端不该因为「必选」再拦一次");
  assert.ok(!single.hintShown());
  await single.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(single.createCalls()[0][1].route_pack, "pack-only");

  // ⑥ 已立项：只读回显所选路线，且不影响 send_message 那一路。
  //    注意 `let current` 是 vm 的**词法**全局绑定，只能用 runInContext 赋值（挂到 context 属性上没用）。
  const live = routeHarness();
  live.box.packs = many.box.packs;
  await live.context.loadRoutePacks();
  live.select.value = "pack-a";
  vm.runInContext('current = { id: "p1", can_reply: true, status: "gate", progress: { route_pack: "pack-b" } }', live.context);
  live.context.syncComposer();
  assert.strictEqual(live.select.value, "pack-b", "已立项回显立项时那条路线");
  assert.strictEqual(live.select.disabled, true, "已立项后下拉只读：不留中途换路线的入口");
  assert.strictEqual(live.select.children.length, 1, "只读态不给第二个包当备选项");
  assert.strictEqual(vm.runInContext("routeGateState(current).blocked", live.context), false,
    "已立项那条（走 projects.send_message）不受立项门禁");
  assert.ok(!live.hintShown());

  // ⑦ 已立项但项目没记路线：写「未记路线」，不拿默认包冒充。
  const legacy = routeHarness();
  legacy.box.packs = many.box.packs;
  await legacy.context.loadRoutePacks();
  vm.runInContext('current = { id: "p2", can_reply: true, status: "gate", progress: {} }', legacy.context);
  legacy.context.syncComposer();
  assert.ok(legacy.optionTexts()[0].includes("立项时未记路线"), legacy.optionTexts().join(","));
  assert.strictEqual(legacy.select.value, "");
  assert.strictEqual(legacy.context.selectedRoutePackId(), "", "已立项没记路线时也不许拿后端 default 顶上去");

  // ⑦b 回显读序与后端对齐：locks.route 优先于 progress.route_pack。
  const lockFirst = routeHarness();
  lockFirst.box.packs = many.box.packs;
  await lockFirst.context.loadRoutePacks();
  vm.runInContext('current = { id: "p3", can_reply: true, status: "gate",'
    + ' locks: { route: { pack: "pack-b" } }, progress: { route_pack: "pack-a" } }', lockFirst.context);
  lockFirst.context.syncComposer();
  assert.strictEqual(lockFirst.select.value, "pack-b", "只读回显按 locks.route 优先（同 end/server.project_route_pack_id）");
  assert.strictEqual(lockFirst.select.disabled, true);

  // ⑧ 撞回后端 400 ROUTE_PACK_REQUIRED：判定只看 error.data.code（文案会变，不许匹配）。
  const reject = routeHarness();
  reject.box.packs = many.box.packs;
  await reject.context.loadRoutePacks();
  reject.select.value = "pack-a";
  const required = new Error("先选出镜路线：……（文案可能改，别依赖）");
  required.code = 400;
  required.rpcKnown = true;
  required.data = { code: "ROUTE_PACK_REQUIRED", field: "route_pack", client: "basic" };
  reject.box.createError = required;
  await reject.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(reject.select.value, "", "命中 ROUTE_PACK_REQUIRED 就退回空占位");
  assert.strictEqual(reject.send.disabled, true, "退回后发送按钮重新按住");
  // 撞回 ROUTE_PACK_REQUIRED 后：控件回到"未选"，由红色「必选」说明拦在哪一步
  // （原先靠一条常驻提示文案，现在文案删了——两颗东西说同一件事就会互相过期）。
  assert.strictEqual(reject.select.value, "", "被拒后必须回到未选，不能留着空串当已选");
  reject.context.syncComposer();
  assert.ok(!reject.required.classList.contains("hidden"), "被拒后红色「必选」要亮回来");
  assert.strictEqual(reject.alerts.length, 0, "这一路不弹服务端文案（会变），只在发送区提示");
  // 别的错误码保持原样 alert，不动下拉。
  const other = new Error("别的原因");
  other.code = 400;
  other.rpcKnown = true;
  other.data = { code: "SOMETHING_ELSE" };
  reject.select.value = "pack-a";
  reject.box.createError = other;
  await reject.context.startBrief("做一条 30 秒的猫窝广告");
  assert.strictEqual(reject.alerts[reject.alerts.length - 1], "别的原因");
  assert.strictEqual(reject.select.value, "pack-a", "非 ROUTE_PACK_REQUIRED 的错误不动路线选择");
}

function testRouteStaticWiring() {
  // 控件位置：路线下拉与提示条都在发送区（composer-actions）里，不再藏在「设置」条里。
  const actionsStart = indexHtml.indexOf('class="composer-actions"');
  const settingsStart = indexHtml.indexOf('id="composer-settings"');
  const selectAt = indexHtml.indexOf('id="minimax-video"');
  const hintAt = indexHtml.indexOf('id="route-hint"');
  const sendAt = indexHtml.indexOf('id="send"');
  assert.ok(actionsStart >= 0 && settingsStart > actionsStart, "composer-actions / composer-settings 顺序不对");
  assert.ok(selectAt > actionsStart && selectAt < settingsStart, "出镜路线下拉必须在 composer-actions 里（设置条之外）");
  assert.ok(hintAt > actionsStart && hintAt < settingsStart, "门禁提示条要挂在发送区旁边");
  assert.ok(hintAt < sendAt, "提示条在发送按钮旁");
  assert.ok(!appSource.includes('"路线：默认"'), "旧的空列表回落文案（路线：默认）应已清除");
  // 旧的两处「不硬」痕迹：读不到时按默认包发出去。文案性叙述允许留（写明已作废），判据不许留。
  assert.ok(!appSource.includes("不在前端猜包名"), "旧的「空串照发」口径已随 lead 2026-12-09 必选决策作废");
  assert.ok(!appSource.includes(": routePackDefault;"), "selectedRoutePackId 不许再回落到后端 default");
  assert.ok(appSource.includes("if (!selectedRoutePackId()) {"), "startBrief 里要有必选守卫");
  assert.ok(appSource.includes("send.disabled = !showInput || sending || route.blocked"),
    "发送按钮的 disabled 必须叠上路线门禁");
  assert.ok(appSource.includes('route_pack: selectedRoutePackId()'), "create 参数仍从投影读数（tests/test_p3_ui.py 同钉）");
  assert.ok(appSource.includes('=== ROUTE_REQUIRED_CODE'), "后端标记只认 error.data.code");
}

(async () => {
  testNoCreateMode();
  testBasicThreeQuestions();
  testDeliveryGate();
  testStopGateCard();
  testStaticCopy();
  testProLayerPurged();
  await testRouteGate();
  testRouteStaticWiring();
  console.log("ok 8 test_basic_page checks");
})().catch((error) => { console.error(error); process.exit(1); });
