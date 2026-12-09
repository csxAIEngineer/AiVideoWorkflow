'use strict';

// 自动驾驶状态机 —— 瘦执行器（thin executor）。
// 决策大脑在服务端 policy.decide（声明式门策略表，见仓库 docs/gate-policy.md 与
// config/gate_policy.json）。本模块不再内置任何停点决策矩阵（aspect/drill/lock/gate/
// script_candidate/asset_repair/retired 等分支已删除），只负责：
// - 轮询 projects.tick 约 2500ms，busy 防重叠，generation token 作废在途响应。
// - 当 tick 显示 can_reply 或 gate 且非 manual → rpc('policy.decide', {id})：
//     · wait_human → 不自动执行，pendingQuestion 交页面等人答；
//     · rpc 非空   → 执行 rpc(directive.rpc, Object.assign({id}, directive.params))，
//                    把 {rule_id, note} 记入 answers 决策日志；
//     · error      → onError（错误卡 + 重试）。
// - manual=true 不调 decide 自动执行，只展示问题，等 answer(text)。
// - 保留的保护：pause/resume/retry/stop、render 一次（renderRequested，按
//   content_revision 复位、409 复位）、sig 去重（同 directive.rule_id+sig 不重复执行）、
//   循环熔断兜底、网络错误指数退避（上限 30s）、onDone(media_urls)。
// - 创建项目 params 带 mode（小程序默认 'fast' 快出）与 aspect（用户画幅提示，供服务端
//   intake 自动答画幅；真实服务端未消费时按表默认，见集成说明）。
// - 所有 wx 调用只发生在注入的 rpc 内部，本模块顶层不碰 wx，Node 可 require。

const rpcModule = require('./rpc.js');
const format = require('./format.js');

const POLL_MS = 2500;
const MAX_BACKOFF_MS = 30000;
const LOOP_LIMIT = 3;

// 画幅停点展示用的固定四选项（仅 UI 规范化，不是决策）。
const ASPECT_OPTIONS = ['16:9', '9:16', '21:9', '其他'];

/* ---------- 纯工具函数 ---------- */

function phaseOf(view) {
  return (view && view.progress && view.progress.phase) || '';
}

function pipelineOf(view) {
  return (view && view.progress && view.progress.pipeline) || {};
}

function promptsReady(view) {
  return !!view && view.status === 'done' && phaseOf(view) === 'prompts_ready';
}

function canReply(view) {
  if (!view) return false;
  if (typeof view.can_reply === 'boolean') return view.can_reply;
  const phase = phaseOf(view);
  if (view.status === 'drilling') {
    return phase === 'drill_wait' || phase === 'aspect_wait' || phase === 'lock_wait';
  }
  if (view.status === 'gate') return phase.indexOf('gate_') === 0;
  return promptsReady(view);
}

// 最后一条带选项的 assistant 消息：从后往前找第一条 assistant，
// 有 options 就用它，没有就返回 null（不再往前翻）。参照 front/app.js。
function latestChoiceMessage(view) {
  const messages = (view && view.messages) || [];
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i];
    if (!message || message.role !== 'assistant') continue;
    if ((message.options || []).length) return message;
    return null;
  }
  return null;
}

function normalizeAspect(value) {
  const match = String(value == null ? '' : value).match(/16:9|9:16|21:9/);
  return match ? match[0] : '16:9';
}

// 问题去重键（熔断兜底用）：phase/question/选项/pipeline 任一变化即新键。
function questionKey(view, question) {
  const pipeline = pipelineOf(view);
  const options = (question && question.options) || [];
  return [
    phaseOf(view),
    (question && question.id) || '',
    (question && (question.reply || question.text)) || '',
    options.join(','),
    pipeline.current || '',
    String(pipeline.passed === true),
    (question && question.unit_id) || ''
  ].join('|');
}

// directive 去重签名（对齐服务端 sig 语义：status+phase+question_id+options，
// 另加 pipeline.current/passed）。不含 updated_at/events 长度——服务端每次 decide
// 会追加决策日志事件，若把 events 计入 sig 会导致同停点被误判为「已变化」而重复执行。
function directiveSig(view) {
  const question = (view && view.question) || {};
  const pipeline = pipelineOf(view);
  return [
    (view && view.status) || '',
    phaseOf(view),
    question.id || '',
    ((question.options || []).join(',')),
    pipeline.current || '',
    String(pipeline.passed === true)
  ].join('|');
}

function messagesSignature(view) {
  return [
    (view && view.updated_at) || '',
    String(((view && view.events) || []).length),
    (view && view.content_revision) || ''
  ].join('|');
}

/* ---------- Autopilot ---------- */

class Autopilot {
  constructor(opts) {
    const options = opts || {};
    this.rpc = typeof options.rpc === 'function' ? options.rpc : rpcModule.rpc;
    this.brief = options.brief || '';
    this.aspect = normalizeAspect(options.aspect);
    this.materials = Array.isArray(options.materials) ? options.materials : [];
    this.mode = options.mode === 'refine' ? 'refine' : 'fast'; // 小程序默认快出
    this.projectId = options.projectId || null;
    this.manual = !!options.manual;
    this.onState = typeof options.onState === 'function' ? options.onState : function () {};
    this.onDone = typeof options.onDone === 'function' ? options.onDone : function () {};
    this.onError = typeof options.onError === 'function' ? options.onError : function () {};

    this.timer = null;
    this.busy = false;
    this.stopped = true;
    this.generation = 0;

    this.raw = null; // 最近一次 tick / public_view
    this.state = null; // 最近一次规范化快照
    this.answers = [];
    this.videoUrl = '';
    this.doneEmitted = false;
    this.errorEmitted = false;

    this.renderRequested = false;
    this.renderRevision = null;
    this.renderFails = {};

    this.counts = {}; // 熔断兜底：rule_id+questionKey → 已执行次数
    this.loopBreak = false; // 熔断后等效 manual
    this._lastDirectiveKey = ''; // 最近执行的 rule_id+sig（sig 去重）
    this._lastErrorKey = ''; // 最近一次 policy error 的键（防重复 onError）

    this.fails = 0;
    this.interval = POLL_MS;
    this.connectionLost = false;
    this.tickKnownFails = 0; // rpcKnown 且非 401/404 的持续错误计数（如 403 域名未白名单）
    this.tickKnownText = ''; // 连续 ≥3 次后给页面可见的原因文案

    this.drillCache = null; // drill_wait 选项（来自 projects.get 的 messages）
    this.drillFetchFailed = false;
    this.gateCache = null; // gate 但 tick.question 为空时的兜底
    this._lastAction = '';
    this._lastSendKey = '';
  }

  /* ----- 生命周期 ----- */

  async start() {
    this.stop(); // 清表 + 递增 generation，作废在途响应
    this.stopped = false;
    if (!this.projectId) {
      await this._createProject();
      return;
    }
    this._schedule(0);
  }

  // 创建分支（start 与「创建失败后 retry」共用）：失败 _fail → onError，可再次 retry。
  async _createProject() {
    const gen = this.generation;
    const brief = String(this.brief || '').trim();
    if (!brief) {
      this._fail(new Error('先写一句想拍什么'));
      return;
    }
    try {
      const view = await this.rpc('projects.create', {
        brief: brief,
        mode: this.mode,
        aspect: this.aspect,
        materials: this.materials,
        // 端标识（CONTRACT §2.13）：服务端按它过滤可选路线。一期小程序不做路线选择器，
        // 只声明自己是谁 —— 不传 route_pack 就走服务端默认路线（与改造前一致）。
        client: 'mini'
      });
      if (gen !== this.generation || this.stopped) return;
      this._applyRaw(view);
      this._emitState();
      this._schedule(this.interval);
    } catch (err) {
      if (gen !== this.generation || this.stopped) return;
      this._fail(err);
    }
  }

  stop() {
    this.stopped = true;
    this.generation += 1;
    if (this.timer) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    this.busy = false;
  }

  setManual(value) {
    this.manual = !!value;
    if (!this.manual) {
      // 用户明确切回自动：清除熔断与计数，按当前快照重新决策。
      this.loopBreak = false;
      this.counts = {};
      this._lastDirectiveKey = '';
      this._lastErrorKey = '';
      // 手动模式可能已直接调过 projects.render：出片进行中则置位标志，防重复 render。
      if (this.raw && (this.raw.status === 'building' || this.raw.status === 'rendering')) {
        this.renderRequested = true;
        this.renderRevision = this.raw.content_revision || null;
      }
    }
    this._emitState();
    if (!this.stopped && !this.manual) this._schedule(0);
  }

  /* ----- 手动交互 ----- */

  // manual 模式页面回答入口；auto 模式下用户也可抢答。
  async answer(text) {
    const body = String(text == null ? '' : text).trim();
    if (!body) throw new Error('先回答这一个问题');
    if (!this.projectId) throw new Error('项目尚未创建');
    const pending = this.state && this.state.pendingQuestion;
    this._lastAction = 'answer';
    const result = await this.rpc('projects.send_message', { id: this.projectId, text: body });
    this.answers.push({
      question: (pending && pending.text) || '',
      choice: body,
      at: new Date().toISOString()
    });
    this._lastDirectiveKey = ''; // 用户已答，允许下一轮重新决策
    this._applyRaw(result);
    // 用户用出片指令触发了渲染：置位标志，避免切回 auto 后重复 render。
    if (result && (result.status === 'building' || result.status === 'rendering')) {
      this.renderRequested = true;
      this.renderRevision = result.content_revision || null;
    }
    this._emitState();
    return result;
  }

  // 仅 writing/building/rendering 可暂停（PAUSABLE_STATUSES），按状态映射不盲调。
  async pause() {
    const status = this.raw && this.raw.status;
    if (status === 'paused') return this.raw;
    if (status !== 'writing' && status !== 'building' && status !== 'rendering') {
      const err = new Error('现在还不能暂停');
      err.code = 409;
      err.rpcKnown = true;
      throw err;
    }
    this._lastAction = 'pause';
    const result = await this.rpc('projects.pause', { id: this.projectId });
    this._applyRaw(result);
    this._emitState();
    return result;
  }

  // 仅 paused 可恢复；恢复后继续轮询。
  async resume() {
    const status = this.raw && this.raw.status;
    if (status !== 'paused') {
      if (status === 'writing' || status === 'building' || status === 'rendering') return this.raw;
      const err = new Error('现在没有暂停');
      err.code = 409;
      err.rpcKnown = true;
      throw err;
    }
    this._lastAction = 'resume';
    const result = await this.rpc('projects.resume', { id: this.projectId });
    this._applyRaw(result);
    this._emitState();
    if (this.stopped && !this.doneEmitted) this._restartPolling();
    return result;
  }

  // error 恢复（CONTRACT §5.4）：render_recovery='projects.render' → render，否则 reset。
  async retry() {
    this.errorEmitted = false;
    this.loopBreak = false;
    this._lastDirectiveKey = '';
    this._lastErrorKey = '';
    this.connectionLost = false;
    this.fails = 0;
    this.interval = POLL_MS;
    // 用户显式重试给一轮新预算：清问题计数与 render 熔断计数，
    // 否则同一 key counts>=3 / renderFails>=3 会让重试立即再次熔断（按钮形同虚设）。
    this.counts = {};
    this.renderFails = {};
    this.tickKnownFails = 0;
    this.tickKnownText = '';
    if (!this.projectId) {
      // 创建失败后的重试：重走 create 分支（brief 仍在实例里），不再是死路。
      if (!String(this.brief || '').trim()) throw new Error('项目尚未创建');
      this.stop();
      this.stopped = false;
      await this._createProject();
      return null;
    }
    const view = this.raw || {};
    let result = null;
    if (view.render_recovery === 'projects.render') {
      this._lastAction = 'render';
      this.renderRequested = true;
      this.renderRevision = view.content_revision || null;
      try {
        result = await this.rpc('projects.render', { id: this.projectId });
      } catch (err) {
        this.renderRequested = false;
        if (err && err.rpcKnown && err.code === 409) {
          // 状态已变：重新 tick 再决策。
          this._restartPolling();
          return null;
        }
        throw err;
      }
    } else {
      this._lastAction = 'reset';
      try {
        result = await this.rpc('projects.reset', { id: this.projectId });
      } catch (err) {
        if (err && err.rpcKnown && err.code === 409) {
          this._restartPolling();
          return null;
        }
        throw err;
      }
      this.renderRequested = false;
    }
    this._applyRaw(result);
    this._emitState();
    this._restartPolling();
    return result;
  }

  // 页面「开始出片」按钮的显式入口（additive，不改共享 API 既有签名）：
  // 经状态机置位 renderRequested/renderRevision，避免页面绕过状态机直调 rpc
  // 导致切回 auto 时重复 render。失败走 _handleActionError（409 计数/熔断、401/404）。
  async renderNow() {
    if (!this.projectId) throw new Error('项目尚未创建');
    const gen = this.generation;
    try {
      await this._doRender(gen, true);
    } catch (err) {
      if (gen === this.generation && !this.stopped) this._handleActionError(err);
      throw err;
    }
    return this.raw;
  }

  /* ----- 轮询 ----- */

  _restartPolling() {
    if (this.doneEmitted) return;
    this.stop();
    this.stopped = false;
    this._schedule(0);
  }

  _schedule(delay) {
    if (this.stopped) return;
    if (this.timer) clearTimeout(this.timer);
    const gen = this.generation;
    const self = this;
    this.timer = setTimeout(function () {
      self.timer = null;
      if (self.stopped || gen !== self.generation) return;
      self._poll();
    }, delay);
  }

  async _poll() {
    if (this.stopped || this.busy || !this.projectId) return;
    this.busy = true;
    const gen = this.generation;
    let view = null;
    try {
      view = await this.rpc('projects.tick', { id: this.projectId });
    } catch (err) {
      this.busy = false;
      if (gen !== this.generation || this.stopped) return;
      this._handleTickError(err);
      return;
    }
    if (gen !== this.generation || this.stopped) {
      this.busy = false;
      return;
    }
    this.fails = 0;
    this.interval = POLL_MS;
    this.connectionLost = false;
    this.tickKnownFails = 0;
    this.tickKnownText = '';
    this._applyRaw(view);
    try {
      await this._ensureQuestions(gen);
    } catch (err) {
      if (gen === this.generation && !this.stopped) {
        this.busy = false;
        this._handleActionError(err);
        if (!this.stopped) this._schedule(this.interval);
        return;
      }
      this.busy = false;
      return;
    }
    if (gen !== this.generation || this.stopped) {
      this.busy = false;
      return;
    }
    this._emitState();
    try {
      await this._decide(gen);
    } catch (err) {
      if (gen === this.generation && !this.stopped) this._handleActionError(err);
    }
    this.busy = false;
    if (!this.stopped && gen === this.generation) this._schedule(this.interval);
  }

  _handleTickError(err) {
    if (err && err.rpcKnown) {
      if (err.code === 401) {
        this.stop(); // rpc 层已清会话并跳登录
        return;
      }
      if (err.code === 404) {
        this._fail(err); // 项目被删/非本人
        return;
      }
      // 409 等状态冲突：不退避，下一轮重新决策。
      // 但持续出现的非 401/404 已知错误（403 来源不被允许、-32603 等）
      // 不能静默无限轮询：连续 ≥3 次把原因写进快照 message，让用户可见。
      this.tickKnownFails += 1;
      if (this.tickKnownFails >= 3) {
        this.tickKnownText = '服务返回错误：' + (err.message || '未知错误') + '（仍在重试）';
        this._emitState();
      }
      this.interval = POLL_MS;
      this._schedule(POLL_MS);
      return;
    }
    // 网络/超时：指数退避，上限 30s；连续 ≥3 次给页面提示。
    this.fails += 1;
    this.interval = Math.min(this.interval * 2, MAX_BACKOFF_MS);
    if (this.fails >= 3) {
      this.connectionLost = true;
      this._emitState();
    }
    this._schedule(this.interval);
  }

  _handleActionError(err) {
    const action = this._lastAction;
    this._lastAction = '';
    if (action === 'render') {
      this.renderRequested = false; // 失败复位，允许返修后再触发
      this._lastDirectiveKey = '';
      if (err && err.rpcKnown && err.code === 409) {
        const revision = (this.raw && this.raw.content_revision) || '';
        this.renderFails[revision] = (this.renderFails[revision] || 0) + 1;
        if (this.renderFails[revision] >= LOOP_LIMIT && !this.loopBreak) {
          this.loopBreak = true;
          this._emitState();
          this._emitError(new Error('出片反复被技术校验拦下，已暂停自动出片，请手动处理'));
        }
      }
    }
    if (action === 'send') {
      this._lastDirectiveKey = '';
      const rejectSemantics = !!(err && err.rpcKnown && err.code === 409 &&
        err.data && err.data.reason === 'delivery_review_retired');
      if (!rejectSemantics) this._rollbackCount();
    }
    if (action === 'policy') {
      this._lastDirectiveKey = '';
      this._rollbackCount();
    }
    if (err && err.rpcKnown && err.code === 401) {
      this.stop();
      return;
    }
    if (err && err.rpcKnown && err.code === 404) {
      this._fail(err);
      return;
    }
    if (err && err.rpcKnown) {
      this.interval = POLL_MS; // 409 等：不退避，重新 tick 再决策
      return;
    }
    this.fails += 1;
    this.interval = Math.min(this.interval * 2, MAX_BACKOFF_MS);
    if (this.fails >= 3) {
      this.connectionLost = true;
      this._emitState();
    }
  }

  _rollbackCount() {
    const key = this._lastSendKey;
    if (key && this.counts[key]) this.counts[key] = Math.max(0, this.counts[key] - 1);
  }

  /* ----- 快照应用与规范化 ----- */

  _applyRaw(view) {
    if (!view || typeof view !== 'object') return;
    // 动作返回的 public_view 与在途 tick 可能交错：旧快照不覆盖新快照。
    if (this.raw && this.raw.updated_at && view.updated_at) {
      const prev = Date.parse(this.raw.updated_at);
      const next = Date.parse(view.updated_at);
      if (!isNaN(prev) && !isNaN(next) && next < prev) return;
    }
    this.raw = view;
    if (view.id) this.projectId = view.id;
    // 回到 prompts_ready 且内容指纹变化 → 允许再次出片。
    if (promptsReady(view) && this.renderRequested && view.content_revision !== this.renderRevision) {
      this.renderRequested = false;
    }
    if (view.status !== 'error') this.errorEmitted = false;
  }

  // drill_wait / aspect_wait 的 tick.question 可能是残留旧值，一律以 phase 判定；
  // drill_wait 选项只在 projects.get 的 messages 里，gate 空 question 时同样兜底。
  // 这些只用于 pendingQuestion 展示（manual / wait_human），不参与自动决策。
  async _ensureQuestions(gen) {
    const view = this.raw;
    if (!view) return;
    const phase = phaseOf(view);
    this.drillFetchFailed = false;
    if (view.status === 'drilling' && phase === 'drill_wait') {
      const sig = messagesSignature(view);
      if (this.drillCache && this.drillCache.sig === sig) return;
      try {
        const full = await this.rpc('projects.get', { id: this.projectId });
        if (gen !== this.generation || this.stopped) return;
        const message = latestChoiceMessage(full);
        this.drillCache = {
          sig: sig,
          question: message
            ? { text: message.content || '', options: (message.options || []).slice() }
            : { text: '', options: [] }
        };
      } catch (err) {
        if (gen !== this.generation || this.stopped) return;
        if (err && err.rpcKnown && (err.code === 401 || err.code === 404)) throw err;
        this.drillFetchFailed = true; // 拿不到选项本轮不展示，等下一轮
      }
      return;
    }
    if (view.status === 'gate' && phase.indexOf('gate_') === 0) {
      const question = view.question;
      if (question && ((question.options || []).length || question.reply)) return;
      const sig = messagesSignature(view);
      if (this.gateCache && this.gateCache.sig === sig) return;
      try {
        const full = await this.rpc('projects.get', { id: this.projectId });
        if (gen !== this.generation || this.stopped) return;
        const message = latestChoiceMessage(full);
        this.gateCache = {
          sig: sig,
          question: message
            ? {
                text: message.content || '',
                options: (message.options || []).slice(),
                id: (full.question && full.question.id) || ''
              }
            : null
        };
      } catch (err) {
        if (gen !== this.generation || this.stopped) return;
        if (err && err.rpcKnown && (err.code === 401 || err.code === 404)) throw err;
        // 兜底失败不阻塞：pendingQuestion 可能为空，下一轮再试。
      }
    }
  }

  _buildPendingQuestion(view) {
    const status = view.status;
    const phase = phaseOf(view);
    if (status === 'drilling' && phase === 'aspect_wait') {
      const q = view.question && view.question.id === 'aspect' ? view.question : null;
      return {
        text: (q && q.reply) || '选一个成片画幅。',
        options: ASPECT_OPTIONS.slice()
      };
    }
    if (status === 'drilling' && phase === 'drill_wait') {
      if (this.drillCache && this.drillCache.question) {
        const q = this.drillCache.question;
        return { text: q.text || '', options: (q.options || []).slice() };
      }
      return null; // 选项还在路上
    }
    if (status === 'drilling' && phase === 'lock_wait') {
      const q = view.question;
      if (q && (q.reply || (q.options || []).length)) {
        return { text: q.reply || '', options: (q.options || []).slice(), id: q.id || '', kind: q.kind || '' };
      }
      return null;
    }
    if (status === 'gate' && phase.indexOf('gate_') === 0) {
      const q = view.question;
      if (q && (q.reply || (q.options || []).length)) {
        return { text: q.reply || '', options: (q.options || []).slice(), id: q.id || '', kind: q.kind || '' };
      }
      if (this.gateCache && this.gateCache.question) {
        const cached = this.gateCache.question;
        return { text: cached.text || '', options: (cached.options || []).slice(), id: cached.id || '' };
      }
      return null;
    }
    // prompts_ready / 进行中 / 终态：无待答问题（可出片看 canRender）。
    return null;
  }

  _buildState() {
    const view = this.raw || {};
    const progress = view.progress || {};
    const phase = phaseOf(view);
    const connectionLost = this.connectionLost && this.fails >= 3;
    let message = progress.message || view.stage || '';
    if (connectionLost) message = '连接中断，正在重试';
    if (this.tickKnownText) message = this.tickKnownText;
    const retiredGate = view.status === 'gate' && view.render_recovery === 'projects.render' &&
      view.generation_hold !== 'technical';
    const state = {
      id: view.id || this.projectId || null,
      status: view.status || '',
      stage: view.stage || '',
      phase: phase,
      percent: format.clampPercent(progress.percent),
      message: message,
      tasks: view.tasks || [],
      events: (view.events || []).slice(-30),
      auto: !this.manual && !this.loopBreak,
      pendingQuestion: this._buildPendingQuestion(view),
      answers: this.answers.slice(),
      hasVideo: !!view.has_video,
      videoUrl: this.videoUrl || '',
      error: view.error || null,
      finished: view.status === 'done' && phase === 'done',
      // 附加字段（供页面按钮用）：manual 模式下「可出片」与网络提示。
      canRender: promptsReady(view) || (view.status === 'drilling' && phase === 'aspect_wait') || retiredGate,
      connectionLost: connectionLost
    };
    this.state = state;
    return state;
  }

  _emitState() {
    const state = this._buildState();
    try { this.onState(state); } catch (e) {}
  }

  _emitError(err) {
    try { this.onError(err); } catch (e) {}
  }

  _fail(err) {
    this._emitError(err);
    this.stop();
  }

  /* ----- 瘦执行器：终态判定 + policy.decide（决策在服务端） ----- */

  async _decide(gen) {
    const view = this.raw;
    if (!view || this.stopped || gen !== this.generation) return;
    const status = view.status;
    const phase = phaseOf(view);
    const auto = !this.manual && !this.loopBreak;

    // 1. has_video → media_urls 取绝对地址 → onDone，停轮询。
    if (view.has_video === true) {
      await this._finish(gen, false);
      return;
    }
    // 2. error → onError，停自动决策，等 retry()。
    if (status === 'error') {
      if (!this.errorEmitted) {
        this.errorEmitted = true;
        const err = new Error(view.error || '出片失败');
        err.code = 'PROJECT_ERROR';
        err.rpcKnown = true;
        this._emitError(err);
      }
      this.stop();
      return;
    }
    // 3. paused → 不自动执行普通决策；但看门狗自动暂停(stall_paused)需低频问 decide
    //    以便服务端 resume 重踢（用户手动暂停时 decide 返回 no-op，不会自动继续）。
    // 4. done+done 但无片：异常态，media_urls 核实；仍无 → onError。
    if (status === 'done' && phase === 'done' && !view.has_video) {
      await this._finish(gen, true);
      return;
    }
    // manual / 熔断：不调 decide 自动执行，pendingQuestion 已交页面。
    if (!auto) return;
    // 触发条件：can_reply（含 drill/lock/aspect/prompts_ready）或 gate。
    // 其余（drill_think/writing/building/rendering）→ 等待，不动作。
    const isGate = status === 'gate' && phase.indexOf('gate_') === 0;
    if (!canReply(view) && !isGate) {
      // writing/building/paused 无门停点：低频问服务端看门狗（stage_age_s / stall_paused），
      // 回收 worker 耗尽/模型挂起造成的静默卡死；其余状态等待不动作。
      const idle = status === 'writing' || status === 'building' || status === 'paused';
      if (!idle) return;
      const exhausted = !!(((view.progress || {}).pipeline) || {}).worker_exhausted;
      const now = Date.now();
      if (!exhausted && now - (this._lastWriteDecide || 0) < 15000) return;
      this._lastWriteDecide = now;
    }

    // 决策大脑在服务端：只传 id（ownership 门由服务端把）。
    this._lastAction = 'decide';
    const directive = await this.rpc('policy.decide', { id: this.projectId });
    if (gen !== this.generation || this.stopped) return;
    this._lastAction = '';
    if (!directive || typeof directive !== 'object') return; // 形态异常：等下一轮

    // error=true：有界硬错误 → 错误卡 + 重试（同键只报一次）。
    if (directive.error) {
      this._policyError(directive, view);
      return;
    }
    // wait_human（或无 rpc）：不自动执行，pendingQuestion 交页面等人答。
    if (directive.wait_human || !directive.rpc) return;
    // rpc 非空：执行 directive.rpc（params 已含所需字段，客户端只补 id）。
    await this._executeDirective(gen, directive);
  }

  _policyError(directive, view) {
    const key = String(directive.rule_id || 'policy-error') + '|' + directiveSig(view);
    if (key === this._lastErrorKey) return; // 同键不重复 onError
    this._lastErrorKey = key;
    const err = new Error(directive.note || '策略判定失败，请重试');
    err.code = 'POLICY_ERROR';
    err.rpcKnown = true;
    this._emitError(err);
  }

  async _executeDirective(gen, directive) {
    const view = this.raw;
    const ruleId = String(directive.rule_id || '');
    const method = String(directive.rpc || '');
    if (!method) return;
    const sig = directiveSig(view);
    const key = ruleId + '|' + sig;
    // sig 去重：同 directive.rule_id+sig 已执行过 → 不重复执行（等快照变化）。
    if (key === this._lastDirectiveKey) return;

    const params = Object.assign({ id: this.projectId }, directive.params || {});
    const question = view.question || null;
    const questionText = (question && (question.reply || question.text)) ||
      (this.state && this.state.pendingQuestion && this.state.pendingQuestion.text) || '';

    // 循环熔断兜底（服务端预算/去重是第一道；这里防服务端异常时客户端死循环）。
    const breakerKey = ruleId + '|' + questionKey(view, question);
    const count = this.counts[breakerKey] || 0;
    if (count >= LOOP_LIMIT) {
      if (!this.loopBreak) {
        this.loopBreak = true; // 等效 manual：pendingQuestion 交页面，继续轮询
        this._emitState();
        const err = new Error('同一个问题反复出现，已暂停自动回答，请手动处理');
        err.code = 'LOOP_BREAK';
        this._emitError(err);
      }
      return;
    }
    // 发起 rpc 前复查：决策期间用户可能已切手动/熔断/停表，作废本次自动执行。
    if (this.manual || this.loopBreak || this.stopped || gen !== this.generation) return;
    this.counts[breakerKey] = count + 1;
    this._lastSendKey = breakerKey;

    if (method === 'projects.render') {
      // render 一次保护由 _doRender 统一把守（renderRequested/renderRevision/409 复位）。
      const executed = await this._doRender(gen);
      if (gen !== this.generation || this.stopped) return;
      this._lastDirectiveKey = key;
      if (executed) this._logDecision(directive, params, questionText);
      return;
    }

    this._lastAction = method === 'projects.send_message' ? 'send' : 'policy';
    const result = await this.rpc(method, params);
    if (gen !== this.generation || this.stopped) return;
    this._lastDirectiveKey = key;
    this._applyRaw(result);
    this._logDecision(directive, params, questionText);
  }

  // 决策日志：把服务端给的 {rule_id, note} 与实际执行内容记入 answers（页面 chips 展示 note）。
  _logDecision(directive, params, questionText) {
    const method = String(directive.rpc || '');
    const choice = params.text != null
      ? String(params.text)
      : (method === 'projects.render' ? '出片' : method);
    this.answers.push({
      question: questionText || '',
      choice: choice,
      rule_id: String(directive.rule_id || ''),
      note: String(directive.note || ''),
      at: new Date().toISOString()
    });
    this._emitState();
  }

  // explicit=true 来自页面显式出片（renderNow），manual 下也允许；
  // 自动决策路径在发起 rpc 前复查 manual/stopped/generation，防切换竞态。
  // 返回 true 表示本次确实发起了 projects.render，false 表示被一次保护/竞态拦下。
  async _doRender(gen, explicit) {
    const view = this.raw;
    const revision = (view && view.content_revision) || null;
    // 同一 content_revision 下绝不连续重复 render。
    if (this.renderRequested && this.renderRevision === revision) return false;
    if (this.stopped || gen !== this.generation || (!explicit && this.manual)) return false;
    this.renderRequested = true;
    this.renderRevision = revision;
    this._lastAction = 'render';
    const result = await this.rpc('projects.render', { id: this.projectId });
    if (gen !== this.generation || this.stopped) return true;
    this._applyRaw(result);
    // 画幅未锁时 render 返回 aspect_wait 视图（不是错误）：复位标志，答完画幅再出片。
    if (result && result.status === 'drilling' && phaseOf(result) === 'aspect_wait') {
      this.renderRequested = false;
    }
    this._emitState();
    return true;
  }

  async _finish(gen, missingFile) {
    if (this.doneEmitted) {
      this.stop();
      return;
    }
    this._lastAction = 'media';
    let urls = null;
    try {
      urls = await this.rpc('projects.media_urls', { id: this.projectId });
    } catch (err) {
      if (gen !== this.generation || this.stopped) return;
      if (err && err.rpcKnown && err.code === 404) { this._fail(err); return; }
      if (err && err.rpcKnown && err.code === 401) { this.stop(); return; }
      return; // 瞬时失败：下一轮 tick 再试
    }
    if (gen !== this.generation || this.stopped) return;
    const url = urls && urls.video_url
      ? rpcModule.absoluteUrl(rpcModule.getBaseUrl(), urls.video_url)
      : '';
    if (!url) {
      if (missingFile) {
        const err = new Error('成片文件缺失，请重试或重新出片');
        err.code = 'MEDIA_MISSING';
        this._fail(err);
      }
      return; // has_video 但地址未就绪：下一轮再试
    }
    this.videoUrl = url;
    this.doneEmitted = true;
    this._emitState();
    try { this.onDone({ id: this.projectId, videoUrl: url }); } catch (e) {}
    this.stop();
  }
}

// 兼容两种引入方式：const Autopilot = require(...) 或 const { Autopilot } = require(...)
module.exports = Autopilot;
module.exports.Autopilot = Autopilot;
