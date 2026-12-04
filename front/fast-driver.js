"use strict";

// 快出（fast）瘦执行器 —— docs/gate-policy.md §6。
// 决策大脑在服务端 policy.decide（声明式表 config/gate_policy.json + 解释器）。
// 客户端只做三件事：看到停点 → 问一次 decide → 按 directive 执行 / 等人 / 报错。
// 这里没有硬编码决策矩阵；预算、去重、看门狗、fallback 全在服务端 decide 内。
//
// 依赖注入（configure）：
//   rpc                      现有 front/rpc.js 的 rpc，签名 (method, params) → Promise
//   getView()                取当前项目视图（app.js 的 current）
//   isHumanBusy(view)        人工干预中（正在发送/意见改稿在飞…）→ 不自动 decide
//   onAuthError(error)       401 跳登录，返回 true 表示已处理
//   onDecision(directive)    执行前记录 note 到现有决策/消息流
//   onExecuted(directive, result)  rpc 成功（result 通常是项目视图）
//   onExecError(directive, error)  rpc 失败 → 现有错误提示
//   onError(directive)       directive.error=true → 现有错误提示（有界硬错误）
//   onWaitHuman(directive)   wait_human=true → 交现有问答 UI（默认无动作）
//
// 生命周期：start(projectId) 布防（含安全巡检定时器）；stop() 撤防并清全部定时器。
// app.js 的 watch() 每次 tick 后 feed(view) 驱动；安全巡检只是兜底，不发额外 RPC。
//
// paused 低频通道（仅 fast）：暂停不再一律视为人工忙。存在失败暂停迹象
// （pipeline.render_failed / stage 前缀「已暂停：生图失败」）可立即首问一次，
// 否则需 ~15s 未动；两次 decide 间隔 ≥15s。「用户手动暂停」由服务端返回
// wait_human（不会自动 resume/reset），客户端只负责问得到，安全性在服务端。

var FastDriver = (function () {
  const SAFETY_POLL_MS = 3000;    // 兜底巡检：重看最近视图，正常由 feed 驱动
  const EXEC_COOLDOWN_MS = 4000;  // 执行完一条 rpc 后等视图跟上，避免连发
  const REDECIDE_MS = 15000;      // 同停点超过这个间隔才再问 decide（服务端幂等兜底/看门狗）
  const RETRY_BASE_MS = 2000;     // decide/执行失败后的退避重试
  const RETRY_MAX_MS = 30000;
  const EXECUTED_CAP = 200;       // 已执行去重键上限，防无限增长
  const PAUSED_POLL_MS = 15000;   // fast+paused：未动阈值 & 两次 decide 的最小间隔

  let deps = null;
  let projectId = "";
  let safetyTimer = null;
  let retryTimer = null;
  let inFlight = false;
  let lastView = null;
  let decidedSig = "";      // 已问过 decide 的停点签名
  let decidedAt = 0;
  let execAt = 0;           // 最近一次执行 rpc 的时刻
  let errorSig = "";        // 已报过错的停点签名（等视图变化或重试）
  let errorAt = 0;
  let fails = 0;
  let lastMoveSig = "";     // 视图「动没动」的签名（比 decide sig 宽：含 message/percent/stage）
  let lastMoveAt = 0;
  let pausedAskedAt = 0;    // 最近一次对 paused 项目问 decide 的时刻（0=本轮暂停还没问过）
  const executed = {};      // sig|rule|params → true，客户端执行去重
  let executedKeys = [];

  function configure(next) {
    deps = next || null;
  }

  function questionOf(view) {
    const progress = (view && view.progress) || {};
    return progress.question || (view && view.question) || null;
  }

  function optionsOf(view) {
    const messages = (view && view.messages) || [];
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index];
      if (message && message.role === "assistant") return (message.options || []).slice();
    }
    return [];
  }

  // 与服务端 §5 的 sig 同义：status+phase+question_id+options。
  function sigOf(view) {
    const question = questionOf(view) || {};
    const progress = (view && view.progress) || {};
    return [
      (view && view.status) || "",
      progress.phase || "",
      question.id || "",
      optionsOf(view).join("\n"),
    ].join("|");
  }

  function atStop(view) {
    if (!view) return false;
    return view.status === "gate" || !!view.can_reply;
  }

  // 失败暂停迹象（tick 视图 render_failed 为首选真源；判定本体在服务端 run_state.paused_by）。
  function renderFailSign(view) {
    if (view && view.render_failed) return true;
    const progress = (view && view.progress) || {};
    const pipeline = progress.pipeline || {};
    if (pipeline.render_failed) return true;
    return String((view && view.stage) || "").indexOf("已暂停：生图失败") === 0;
  }

  // 「动没动」签名：decide sig 之外再看 message/percent/pipeline 推进/舞台文案。
  function moveSigOf(view) {
    const progress = (view && view.progress) || {};
    const pipeline = progress.pipeline || {};
    return [
      sigOf(view),
      progress.message || "",
      progress.percent || 0,
      pipeline.current || "",
      pipeline.action || "",
      (view && view.stage) || "",
      (view && view.worker_state) || "",
    ].join("|");
  }

  function noteMovement(view) {
    const move = moveSigOf(view);
    if (move !== lastMoveSig) {
      lastMoveSig = move;
      lastMoveAt = Date.now();
    }
    // 离开 paused：下一次失败暂停允许立即首问。
    if (view.status !== "paused") pausedAskedAt = 0;
  }

  // 人工干预 / 现有保护：完成、报错、修片、debug 停点、用户正在操作。
  // paused 不再一律判忙：fast 走 evaluate 里的低频通道，手动暂停由服务端 wait_human 兜底。
  function humanBusy(view) {
    if (!view) return true;
    if (deps && typeof deps.isHumanBusy === "function" && deps.isHumanBusy(view)) return true;
    if (view.status === "done" || view.status === "error") return true;
    const progress = view.progress || {};
    if (progress.retouching) return true;
    if (view.debug_llm || progress.debug_llm || view.debug_stop || progress.debug_stop) return true;
    return false;
  }

  function clearTimers() {
    if (safetyTimer != null) { clearInterval(safetyTimer); safetyTimer = null; }
    if (retryTimer != null) { clearTimeout(retryTimer); retryTimer = null; }
  }

  function stop() {
    clearTimers();
    projectId = "";
    inFlight = false;
    lastView = null;
    decidedSig = "";
    decidedAt = 0;
    execAt = 0;
    errorSig = "";
    errorAt = 0;
    fails = 0;
    lastMoveSig = "";
    lastMoveAt = 0;
    pausedAskedAt = 0;
    Object.keys(executed).forEach((key) => { delete executed[key]; });
    executedKeys = [];
  }

  function start(id) {
    if (!id) { stop(); return; }
    if (projectId === id) {
      // 同一项目重复布防（watch 重开）：保留去重状态，只确保定时器在跑。
      if (safetyTimer == null && deps) {
        safetyTimer = setInterval(safetyPoll, SAFETY_POLL_MS);
      }
      return;
    }
    stop();
    projectId = id;
    lastMoveAt = Date.now(); // 新布防：无失败迹象的暂停先等 ~15s 未动再问
    if (deps) safetyTimer = setInterval(safetyPoll, SAFETY_POLL_MS);
  }

  function safetyPoll() {
    if (!deps || !projectId) return;
    const view = (typeof deps.getView === "function" && deps.getView()) || lastView;
    if (view && view.id === projectId) {
      noteMovement(view);
      evaluate(view);
    }
  }

  function scheduleRetry() {
    if (retryTimer != null) clearTimeout(retryTimer);
    // 退避不得短于执行冷却，否则重试会被冷却挡下而空转。
    const delay = Math.max(EXEC_COOLDOWN_MS, Math.min(RETRY_BASE_MS * Math.pow(2, Math.max(0, fails - 1)), RETRY_MAX_MS));
    retryTimer = setTimeout(() => {
      retryTimer = null;
      safetyPoll();
    }, delay);
  }

  function rememberExecuted(key) {
    executed[key] = true;
    executedKeys.push(key);
    while (executedKeys.length > EXECUTED_CAP) {
      delete executed[executedKeys.shift()];
    }
  }

  async function execute(directive, view, sig, pid) {
    const params = Object.assign({}, directive.params || {}, { id: pid });
    // 去重键带 budget_left：服务端明确给了新的预算余量（如有界 reset×2 的第 2 次）才放行，
    // 幂等重问返回同 directive（同 budget_left）时仍然只执行一次。
    const key = sig + "|" + (directive.rule_id || "") + "|" + JSON.stringify(directive.params || {})
      + "|" + (directive.budget_left == null ? "" : directive.budget_left);
    if (executed[key]) return; // 同停点同规则同参数同预算只执行一次（服务端预算之外的客户端去重）
    rememberExecuted(key);
    execAt = Date.now();
    if (deps.onDecision) deps.onDecision(directive, view);
    try {
      // directive.rpc 来自服务端策略表，只会是现有公开 RPC（docs/gate-policy.md §2）。
      const send = deps.rpc;
      const result = await send(directive.rpc, params);
      if (projectId !== pid) return; // 已切走/撤防：丢弃迟到结果
      fails = 0;
      if (deps.onExecuted) deps.onExecuted(directive, result, view);
    } catch (error) {
      if (projectId !== pid) return;
      delete executed[key];
      const at = executedKeys.indexOf(key);
      if (at >= 0) executedKeys.splice(at, 1);
      if (deps.onAuthError && deps.onAuthError(error)) return;
      if (deps.onExecError) deps.onExecError(directive, error, view);
      // 执行失败：放开该停点的 decide 记录，退避后重试（次数仍由服务端预算约束）。
      decidedSig = "";
      decidedAt = 0;
      fails += 1;
      scheduleRetry();
    }
  }

  async function evaluate(view) {
    if (!deps || !projectId || inFlight) return;
    if (!view || view.id !== projectId) return;
    if (view.mode !== "fast") return;
    const paused = view.status === "paused";
    if (!atStop(view) && !paused) return;
    if (humanBusy(view)) return;
    const pid = projectId;
    const sig = sigOf(view);
    const now = Date.now();
    // 失败暂停新轮次：离开过 paused（pausedAskedAt 归零）且 view 有失败迹象 → 立即首问一次。
    const freshFailPause = paused && pausedAskedAt === 0 && renderFailSign(view);
    if (paused) {
      // fast+paused 低频通道：失败迹象可立即首问一次，否则须 ~15s 未动；两问 ≥15s。
      const idle = now - lastMoveAt >= PAUSED_POLL_MS;
      if (!freshFailPause && !idle) return;
      if (now - pausedAskedAt < PAUSED_POLL_MS) return;
    }
    if (sig === errorSig && now - errorAt < REDECIDE_MS) return; // 已报错：等重试间隔或视图变化
    // 新轮次失败暂停的首问不受上一轮同 sig 冷却限制；其余同 sig 冷却照旧（不得循环问）。
    if (!freshFailPause && sig === decidedSig && now - decidedAt < REDECIDE_MS) return;
    if (now - execAt < EXEC_COOLDOWN_MS) return; // 刚执行完：等视图跟上
    if (paused) pausedAskedAt = now;
    inFlight = true;
    let directive = null;
    try {
      directive = await deps.rpc("policy.decide", { id: pid });
    } catch (error) {
      inFlight = false;
      if (projectId !== pid) return;
      if (deps.onAuthError && deps.onAuthError(error)) return;
      fails += 1;
      scheduleRetry();
      return;
    }
    inFlight = false;
    if (projectId !== pid) return;
    if (!directive || typeof directive !== "object") return;
    fails = 0;
    if (directive.error) {
      errorSig = sig;
      errorAt = Date.now();
      if (deps.onError) deps.onError(directive, view);
      return;
    }
    if (directive.wait_human) {
      decidedSig = sig;
      decidedAt = Date.now();
      // 交现有问答 UI：问题卡片由现有 paintTranscript 渲染，这里不做额外动作。
      if (deps.onWaitHuman) deps.onWaitHuman(directive, view);
      return;
    }
    if (directive.rpc) {
      decidedSig = sig;
      decidedAt = Date.now();
      await execute(directive, view, sig, pid);
      return;
    }
    // 既无 rpc 也非 wait_human：保守当等人，不自动动作。
    decidedSig = sig;
    decidedAt = Date.now();
  }

  // app.js watch() 每次 tick 后调用：喂最新视图，立即评估。
  function feed(view) {
    if (!view) return;
    lastView = view;
    if (!projectId || view.id !== projectId) return;
    noteMovement(view);
    evaluate(view);
  }

  // 手动重试（错误卡上的重试用）：清错误记录，立刻再问一次。
  function retry() {
    errorSig = "";
    errorAt = 0;
    decidedSig = "";
    decidedAt = 0;
    fails = 0;
    safetyPoll();
  }

  return {
    configure: configure,
    start: start,
    stop: stop,
    feed: feed,
    retry: retry,
    // 供测试/调试观察的内部状态快照。
    state: function () {
      return {
        projectId: projectId,
        inFlight: inFlight,
        decidedSig: decidedSig,
        errorSig: errorSig,
        fails: fails,
        armed: safetyTimer != null,
        lastView: lastView,
      };
    },
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = FastDriver;