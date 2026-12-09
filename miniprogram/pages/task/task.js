// pages/task/task.js —— 自动化流水线页（产品核心）
// 严格按 miniprogram/docs/CONTRACT.md 与共享 util API 实现。
var rpcMod = require('../../utils/rpc.js');
var rpc = typeof rpcMod === 'function' ? rpcMod : rpcMod.rpc;
var autopilotMod = require('../../utils/autopilot.js');
var Autopilot = autopilotMod.Autopilot || autopilotMod;
var format = require('../../utils/format.js');

// 路线（P3-C，CONTRACT §2.13）：移动端不做选择器，只做两件事——**显示当前路线**、
// **时长口径从投影读**。页面上不再出现写死的「30秒 / 15~60 秒」：读不到列表就用
// 不带数字的通用提示，宁可少说一个数，也不说一个可能已经过期的数。
var ROUTE_CLIENT = 'mini';

function routeLabelOf(row) {
  if (!row) return '';
  var parts = [row.label || row.id || ''];
  if (row.badge) parts.push(row.badge);
  if (row.price_hint) parts.push(row.price_hint);
  return parts.filter(function (s) { return !!s; }).join(' · ');
}

// 路线副标题：单段上限 + 只交付提示词的提醒（都取自投影字段）。
function routeHintOf(row) {
  if (!row) return '';
  var unit = (row.unit_seconds || [])[1];
  var parts = [];
  if (unit) parts.push('单段最多 ' + unit + ' 秒，超出按多段拆');
  if (row.render_allowed === false || row.deliver_prompts_only === true) parts.push('只交付提示词，不出片');
  return parts.join(' · ');
}

// 自由输入的 placeholder：时长那一问按包给例子，其余问题不带数字。
function answerPlaceholderFor(question, row) {
  var q = question || {};
  var numberAsk = !((q.options || []).length) && (q.kind === 'number' || q.id === 'duration');
  var unit = numberAsk ? ((row && row.unit_seconds || [])[1]) : 0;
  var preset = numberAsk && row && (row.total_presets || []).length ? row.total_presets[0] : 0;
  if (unit && preset) return '输入回答，如：' + preset + '秒（本路线单段最多 ' + unit + ' 秒）';
  if (unit) return '输入回答，如：' + unit + '秒（本路线单段最多 ' + unit + ' 秒）';
  return '输入回答';
}

// 流水线步骤（纵向步骤条固定文案）
var STEPS = [
  '想方向', '锁定设定', '写剧本', '资产提示词', '分镜',
  '投喂稿', '机检', '出图', '出镜', '旁白', '拼接成片'
];

// 纯函数：phase → 当前步骤索引。未知/停点 phase 保持上一步。
// gate_machine/gate_fail 是「当前阶段机检失败」的覆写相位，只有 percent>=80
// （出片前技术校验 qc=88）才算进入「机检」步；其余按所处阶段保持。
// writing 相位覆盖剧本/资产/分镜/投喂/段缝多个子阶段：优先按 stage 文案定位，
// 否则按 percent 对齐各阶段门百分比（script30/asset46/storyboard62/feed69/seam76/qc88），
// 避免"已到分镜但步骤条还停在写剧本"。
function writingStep(stage, percent) {
  var s = String(stage || '');
  if (/剧本/.test(s)) return 2;
  if (/资产/.test(s)) return 3;
  if (/分镜/.test(s)) return 4;
  if (/投喂|段缝/.test(s)) return 5;
  if (/机检|质检/.test(s)) return 6;
  var p = Number(percent) || 0;
  if (p >= 88) return 6;
  if (p >= 69) return 5;
  if (p >= 62) return 4;
  if (p >= 46) return 3;
  return 2;
}

function mapPhaseToStep(phase, prevIndex, percent, stage) {
  var prev = (typeof prevIndex === 'number' && prevIndex >= 0) ? prevIndex : 0;
  switch (phase) {
    case 'drill_think':
    case 'drill_wait':
      return 0;
    case 'lock_wait':
    case 'aspect_wait':
      return 1;
    case 'gate_intel':
    case 'gate_script':
      return 2;
    case 'writing':
      // writing 覆盖多个子阶段：按 stage/percent 前进，且不回退已走过的步
      return Math.max(writingStep(stage, percent), prev);
    case 'gate_asset':
      return 3;
    case 'gate_storyboard':
      return 4;
    case 'gate_feed':
    case 'gate_seam':
      return 5;
    case 'gate_machine':
    case 'gate_fail':
      return (typeof percent === 'number' && percent >= 80) ? 6 : Math.max(writingStep(stage, percent), prev);
    case 'prompts_ready':
    case 'building':
      return 6;
    case 'images':
      return 7;
    case 'videos':
      return 8;
    case 'audio':
      return 9;
    case 'join':
    case 'subtitles':
    case 'done':
      return 10;
    case 'retry':
    case 'reconnect':
    case 'paused':
    case 'error':
    case '':
      return prev;
    default:
      return prev; // 未知 phase 保持上一步
  }
}

function statusTone(status) {
  if (status === 'error') return 'error';
  if (status === 'done') return 'done';
  if (status === 'paused') return 'pause';
  if (status === 'gate') return 'wait';
  return 'run';
}

function summarizeTasks(tasks) {
  if (!tasks || !tasks.length) return '';
  var done = 0;
  var running = '';
  for (var i = 0; i < tasks.length; i++) {
    var t = tasks[i] || {};
    if (t.state === 'done') done++;
    else if (t.state === 'running' && !running) running = t.title || '';
  }
  var s = '任务 ' + done + '/' + tasks.length;
  if (running) s += ' · 进行中：' + running;
  return s;
}

function errorText(err) {
  if (!err) return '出了点问题，请重试';
  if (typeof err === 'string') return err;
  return err.message || '出了点问题，请重试';
}

// 顶部题目只保留一句简短 brief（完整提示词靠「展开」查看）。
function shortTitle(text) {
  var t = String(text || '').replace(/\s+/g, ' ').trim();
  if (!t) return '';
  return t.length > 14 ? t.slice(0, 14) + '…' : t;
}

Page({
  data: {
    id: '',
    title: '',
    titleShort: '',
    brief: '',
    briefOpen: false,
    status: '',
    phase: '',
    statusText: '准备中',
    statusTone: 'run',
    phaseText: '',
    stage: '',
    message: '',
    percent: 0,
    stepIndex: 0,
    steps: STEPS.map(function (label, i) {
      return { label: label, state: i === 0 ? 'active' : 'todo' };
    }),
    answers: [],
    events: [],
    scrollTarget: '',
    taskSummary: '',
    manual: false,
    pendingQuestion: null,
    freeText: '',
    /* 路线（P3-C）：当前出镜路线的名字与副标题，全部来自 video.packs.list 投影 */
    routeLabel: '',
    routeHint: '',
    answerPlaceholder: '输入回答',
    answering: false,
    hasError: false,
    errorText: '',
    canPause: false,
    canResume: false,
    pauseText: '暂停',
    controlling: false,
    showRender: false,
    readyText: '提示词已就绪，可以出片了',
    rendering: false,
    finished: false
  },

  onLoad: function (options) {
    var opts = options || {};
    var app = getApp();
    var manual = opts.auto === '0';
    var aspect = opts.aspect || '';
    var conf = null;
    // review=1：已完成项目回看进度，只展示快照，onDone 不再回跳 result（防回弹）。
    this._review = opts.review === '1';

    if (opts.id) {
      // 续跑已有项目：恢复当初选定的画幅（按项目持久化），避免 aspect_wait 恒答默认值。
      var savedAspect = '';
      try { savedAspect = wx.getStorageSync('aivideo_aspect_' + opts.id) || ''; } catch (e) { savedAspect = ''; }
      aspect = aspect || savedAspect || '9:16';
      conf = { projectId: opts.id };
      this.setData({ id: opts.id });
    } else {
      var pending = (app && app.globalData) ? app.globalData.pending : null;
      if (pending && pending.brief) {
        app.globalData.pending = null; // 读后清空
        aspect = pending.aspect || aspect || '9:16';
        // mode 透传（默认 fast 快出）；历史续跑走 projectId 分支，mode 由服务端项目持有。
        conf = {
          brief: pending.brief,
          mode: pending.mode || opts.mode || 'fast',
          materials: Array.isArray(pending.materials) ? pending.materials : []
        };
        this.setData({ brief: pending.brief, title: '新的短片', titleShort: shortTitle(pending.brief) });
      }
    }
    if (!aspect) aspect = '9:16';

    if (!conf) {
      var self0 = this;
      wx.showToast({ title: '缺少项目信息', icon: 'none' });
      setTimeout(function () { self0.leaveBack(); }, 600);
      return;
    }

    this._leaving = false;
    this._metaLoaded = false;
    this._firstShow = true;
    this._lastState = null;
    this._aspectSaved = false;

    var self = this;
    conf.rpc = rpc;
    conf.aspect = aspect;
    conf.manual = manual;
    conf.onState = function (state) { self.handleState(state); };
    conf.onDone = function (d) { self.handleDone(d); };
    conf.onError = function (err) { self.handleError(err); };

    this._routeRow = null;      // 当前路线在投影里的那一行（读不到 = null，页面退化成不带数字）
    this.loadRoute();

    this.autopilot = new Autopilot(conf);
    this.setData({ manual: manual });
    this.autopilot.start();
  },

  // 一次 onState → 一次 setData（合并快照，不逐字段刷）
  handleState: function (state) {
    if (this._leaving || !state) return;
    this._lastState = state;

    var stepIndex = mapPhaseToStep(state.phase, this.data.stepIndex, state.percent, state.stage);
    var steps = STEPS.map(function (label, i) {
      return {
        label: label,
        state: i < stepIndex ? 'done' : (i === stepIndex ? 'active' : 'todo')
      };
    });

    var rawEvents = (state.events || []).slice(-8);
    var events = rawEvents.map(function (e, i) {
      e = e || {};
      return { id: 'evt-' + i, time: format.timeAgo(e.at), message: e.message || '' };
    });

    // 决策胶囊只展示「选了什么」，紧凑单行；规则说明(note)在实时动态里可查，不逐条重复。
    var all = state.answers || [];
    var answers = all.slice(-8).map(function (a, i) {
      a = a || {};
      return { k: 'a' + i, label: a.choice || '' };
    });

    var status = state.status || '';
    var canPause = ['writing', 'building', 'rendering'].indexOf(status) >= 0;
    var canResume = status === 'paused';
    var isManual = this.data.manual;
    // 出片按钮交给状态机的 canRender（含「废止交付门」retiredGate）：
    // 手动或熔断（auto=false）时展示，避免全 reject 门无出片按钮的死胡同。
    // aspect_wait 停点交给问题卡片答画幅，不展示出片按钮（此时 render 只会原地返回）。
    var renderable = !!state.canRender && state.phase !== 'aspect_wait';
    var showRender = (isManual || !state.auto) && renderable;
    var readyText = '提示词已就绪，可以出片了';
    if (status === 'gate' && renderable) readyText = '此交付门已废止，回答无效，直接出片';

    var patch = {
      id: state.id || this.data.id,
      status: status,
      phase: state.phase || '',
      statusText: format.statusLabel(status),
      statusTone: statusTone(status),
      phaseText: format.phaseLabel(state.phase),
      stage: state.stage || '',
      message: state.message || '',
      percent: format.clampPercent(state.percent),
      stepIndex: stepIndex,
      steps: steps,
      events: events,
      answers: answers,
      answersCount: all.length,
      scrollTarget: events.length ? 'evt-' + (events.length - 1) : '',
      taskSummary: summarizeTasks(state.tasks),
      pendingQuestion: state.pendingQuestion || null,
      answerPlaceholder: answerPlaceholderFor(state.pendingQuestion, this._routeRow),
      canPause: canPause,
      canResume: canResume,
      pauseText: canResume ? '继续' : '暂停',
      showRender: showRender,
      readyText: readyText,
      finished: !!state.finished
    };

    if (status === 'error') {
      patch.hasError = true;
      patch.errorText = errorText(state.error);
    } else if (this.data.hasError) {
      patch.hasError = false;
      patch.errorText = '';
    }

    this.setData(patch);

    // 项目 id 首次可见时把用户选定画幅按项目持久化，供历史续跑恢复。
    if (!this._aspectSaved && state.id && this.autopilot) {
      this._aspectSaved = true;
      this.rememberAspect(state.id, this.autopilot.aspect);
    }

    if (!this._metaLoaded && state.id) {
      this._metaLoaded = true;
      this.loadMeta(state.id);
    }
  },

  rememberAspect: function (id, aspect) {
    if (!id || !/^(16:9|9:16|21:9)$/.test(aspect || '')) return;
    try { wx.setStorageSync('aivideo_aspect_' + id, aspect); } catch (e) { /* 存储失败不阻塞 */ }
  },

  // 路线列表（CONTRACT §2.13）：只取本端可见的包，默认那条 = 服务端投影给的 default。
  // 失败不阻塞流程（与 loadMeta 同一口径）：读不到就不显示路线、placeholder 不带数字。
  loadRoute: function () {
    var self = this;
    rpc('video.packs.list', { client: ROUTE_CLIENT }).then(function (result) {
      if (self._leaving || !result) return;
      var packs = result.packs || [];
      var wanted = result.default || '';
      var row = null;
      for (var i = 0; i < packs.length; i += 1) {
        if (packs[i].id === wanted) row = packs[i];
      }
      if (!row && packs.length) row = packs[0];
      self._routeRow = row;
      var patch = {
        routeLabel: routeLabelOf(row),
        routeHint: routeHintOf(row)
      };
      patch.answerPlaceholder = answerPlaceholderFor(self.data.pendingQuestion, row);
      self.setData(patch);
    }).catch(function () { /* 路线表读不到：页面按无路线口径走，不自编数字 */ });
  },

  // 快照没有 title/brief，进页补一次 projects.get（只一次）
  loadMeta: function (id) {
    var self = this;
    rpc('projects.get', { id: id }).then(function (view) {
      if (self._leaving || !view) return;
      var brief = view.brief || self.data.brief;
      self.setData({
        title: view.title || '未命名短片',
        titleShort: shortTitle(brief || view.title),
        brief: brief
      });
      // 续跑项目构造时没有 brief：回灌 autopilot，duration 问按 brief 写的时长回答
      // （CONTRACT §3.5；autopilot 内部也会优先用 tick 快照自带的 brief 兜底）。
      if (view.brief && self.autopilot && !self.autopilot.brief) {
        self.autopilot.brief = view.brief;
      }
    }).catch(function () { /* 标题拿不到不阻塞流程 */ });
  },

  // 展开/收起完整提示词（brief）。默认收起为一行，顶部题目只用简短 brief。
  onToggleBrief: function () {
    this.setData({ briefOpen: !this.data.briefOpen });
  },

  handleDone: function (d) {
    if (this._leaving) return;
    this.setData({ finished: true, percent: 100 });
    if (this.autopilot) this.autopilot.stop();
    if (this._review) {
      // 回看模式：留在进度页展示完成快照，不回跳 result（避免 result→task→result 回弹）。
      wx.showToast({ title: '成片已完成', icon: 'none' });
      return;
    }
    var id = (d && d.id) || this.data.id;
    wx.redirectTo({ url: '/pages/result/result?id=' + id });
  },

  handleError: function (err) {
    if (this._leaving) return;
    this.setData({ hasError: true, errorText: errorText(err) });
  },

  onToggleMode: function (e) {
    var auto = !!(e.detail && e.detail.value);
    var manual = !auto;
    // 先落 data.manual 再 setManual：setManual 会同步 onState，
    // handleState 依据最新 manual 与 canRender 重算出片按钮（含熔断/废止门）。
    this.setData({ manual: manual });
    if (this.autopilot) this.autopilot.setManual(manual);
  },

  // —— 问题卡片 ——
  onAnswerTap: function (e) {
    var text = e.currentTarget.dataset.text;
    this.sendAnswer(text);
  },

  onFreeInput: function (e) {
    this.setData({ freeText: e.detail.value });
  },

  onFreeSend: function () {
    var text = (this.data.freeText || '').trim();
    if (!text) {
      wx.showToast({ title: '先输入回答', icon: 'none' });
      return;
    }
    this.setData({ freeText: '' });
    this.sendAnswer(text);
  },

  sendAnswer: function (text) {
    if (!text || this.data.answering || !this.autopilot) return;
    var self = this;
    // 用户在画幅停点/画幅锁问亲自改了画幅：同步 autopilot 与按项目持久化，续跑时恢复一致。
    var pq = this.data.pendingQuestion;
    var isAspectQ = this.data.phase === 'aspect_wait' || (pq && pq.id === 'aspect');
    if (isAspectQ && /^(16:9|9:16|21:9)$/.test(text)) {
      this.autopilot.aspect = text;
      this.rememberAspect(this.data.id, text);
    }
    this.setData({ answering: true });
    var finish = function () { self.setData({ answering: false }); };
    try {
      var p = this.autopilot.answer(text);
      if (p && typeof p.then === 'function') {
        p.then(finish, function (err) { finish(); self.toastErr(err); });
      } else {
        finish();
      }
    } catch (err) {
      finish();
      self.toastErr(err);
    }
  },

  // 手动模式可出片（prompts_ready / 废止交付门）：经 autopilot 显式出片，
  // 内部置位 renderRequested/renderRevision，切回 auto 不会重复 render。
  onRenderTap: function () {
    var self = this;
    if (!this.data.id || this.data.rendering || !this.autopilot) return;
    this.setData({ rendering: true });
    this.autopilot.renderNow().then(function () {
      self.setData({ rendering: false, showRender: false });
    }).catch(function (err) {
      self.setData({ rendering: false });
      self.toastErr(err);
    });
  },

  // —— 控制条 ——
  onPauseResume: function () {
    var self = this;
    if (!this.autopilot || this.data.controlling) return;
    var p = null;
    if (this.data.canResume) p = this.autopilot.resume();
    else if (this.data.canPause) p = this.autopilot.pause();
    else return;
    this.setData({ controlling: true });
    var finish = function () { self.setData({ controlling: false }); };
    if (p && typeof p.then === 'function') {
      p.then(finish, function (err) { finish(); self.toastErr(err); });
    } else {
      finish();
    }
  },

  onRetry: function () {
    if (!this.autopilot) return;
    this.setData({ hasError: false, errorText: '' });
    try {
      var p = this.autopilot.retry();
      var self = this;
      if (p && typeof p.then === 'function') {
        p.catch(function (err) { self.handleError(err); });
      }
    } catch (err) {
      this.handleError(err);
    }
  },

  // 重置：rpc projects.reset 后 retry（retry 内部 409 会重新 tick 决策）
  onReset: function () {
    var self = this;
    var id = this.data.id;
    if (!id) {
      // 项目尚未创建（create 失败）：重置等价于重试创建，不再是静默死路。
      this.onRetry();
      return;
    }
    wx.showLoading({ title: '正在重置…', mask: true });
    rpc('projects.reset', { id: id }).then(function () {
      wx.hideLoading();
      self.setData({ hasError: false, errorText: '' });
      if (self.autopilot) {
        var p = self.autopilot.retry();
        if (p && typeof p.then === 'function') {
          p.catch(function (err) { self.handleError(err); });
        }
      }
    }).catch(function (err) {
      wx.hideLoading();
      self.toastErr(err);
    });
  },

  // 收起：停表返回，项目在后台继续跑
  onCollapse: function () {
    this._leaving = true;
    if (this.autopilot) this.autopilot.stop();
    wx.navigateBack({
      fail: function () {
        wx.redirectTo({ url: '/pages/index/index' });
      }
    });
  },

  leaveBack: function () {
    wx.navigateBack({
      fail: function () {
        wx.redirectTo({ url: '/pages/index/index' });
      }
    });
  },

  toastErr: function (err) {
    wx.showToast({ title: errorText(err), icon: 'none' });
  },

  // —— 生命周期：停表/恢复 ——
  onShow: function () {
    if (this._firstShow) { this._firstShow = false; return; }
    if (this.autopilot && !this.data.finished && !this._leaving) {
      this.autopilot.start();
    }
  },

  onHide: function () {
    if (this.autopilot) this.autopilot.stop();
  },

  onUnload: function () {
    this._leaving = true;
    if (this.autopilot) this.autopilot.stop();
  }
});