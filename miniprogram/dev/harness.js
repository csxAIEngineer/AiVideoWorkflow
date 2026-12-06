#!/usr/bin/env node
/**
 * reyvAI 小程序 · 端到端联调 harness（QA 名下文件，零依赖）
 * 用法：在 miniprogram/ 下 `node dev/harness.js`。
 *
 * 流程：
 *  - spawn `node dev/mock-server.js --port 8795`，HTTP 探活等待就绪；结束后必须 kill。
 *  - 构造 global.wx shim（request/downloadFile→Node http；storage→内存 Map；路由/交互→记录数组）
 *    与 Page shim，然后 require ../utils/rpc.js、../utils/autopilot.js、../pages/result/result.js。
 *  - 场景 A（全自动）：60s 内 onDone；aspect_wait 自动答 '9:16'；gate 自动选推进项；
 *    render 恰好一次；answers 非空；videoUrl 绝对地址且 HTTP GET 200。
 *  - 场景 B（手动）：manual=true 出 pendingQuestion 且不自动 send_message；
 *    answer('9:16') 后流程继续；setManual(false) 切回自动能走完。
 *  - 场景 C（容错）：projectId 不存在 → onError 404；stop() 后无残留轮询/定时器；
 *    创建失败后 retry 重建；持续 403 可见原因；进程能自然退出（unref 看门狗兜底检测）。
 *  - 场景 D（cookie jar 取证）：rpc 持久化键 aivideo_cookie；成片页 downloadWithCookie
 *    行为化验证（Page shim + downloadFile shim）必须带与 rpc 层一致的 Cookie。
 *  - 场景 E（决策表危险路径）：mock brief 关键词变体——剧本 suspect（200 原门重问）、
 *    废止交付门（全 reject → 直接 render；manual 下 canRender 出片按钮）、技术停点
 *    （先返修再 render）；锁序列 aspect/combat 自动回答。
 *  - 场景 F（--auth 媒体链路）：第二个 mock（--auth）验证 401 门、登录、相对媒体地址、
 *    无 Cookie 401 / 带 Cookie 200、成片页 require 模式下载缓存与保存相册全链路。
 *  - 场景 G（--auth 微信静默登录）：第三个 mock（--auth）验证 utils/wxlogin.js——
 *    getWxid 持久化 24hex 且幂等；silentLogin 成功种 wxtoken_ 会话；登录后 projects.list 200
 *    且全程未调 auth.login；wxid 非法 mock 返回 400。
 *  - 场景 H（瘦执行器）：autopilot 决策走服务端 policy.decide——requestLog 有 policy.decide、
 *    创建透传 mode=fast、执行 directive.rpc、answers 含 rule_id/note、render 一次、
 *    sig 去重（同 rule_id+sig 不重复执行）、manual 不调 decide、refine wait_human 交页面、
 *    error directive → onError。mock 自管（主 mock 已实现 policy.decide）。
 *  - 场景 H 第二条主链路（H7，本会话真实卡死案例 5695a4053fc5）：单步生图/出镜上游瞬时失败
 *    → mock 写 run_state.paused_by='failure' 停在 paused；
 *    H7a autopilot 按 directive 执行 projects.reset 后恢复，最终 onDone 且有片（reset 仅 1 次）；
 *    H7d 必败演练：retry→retry→有界 error，reset 绝不无限（预算 2，避免重复计费）；
 *    H7e/H7f 用户手动暂停（paused_by='user'）只 wait_human，autopilot 不自动 resume/reset。
 *
 * 每个断言打印 PASS/FAIL；有 FAIL 则 exit 1。
 */
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const cp = require('child_process');

const PORT = 8795;
const BASE = 'http://127.0.0.1:' + PORT;
const AUTH_PORT = 8796;
const AUTH_BASE = 'http://127.0.0.1:' + AUTH_PORT;
const WX_AUTH_PORT = 8797;
const WX_AUTH_BASE = 'http://127.0.0.1:' + WX_AUTH_PORT;

const failures = [];
let passCount = 0;
let scenarioAId = ''; // 场景 A 完成的项目 id（场景 D 媒体取证用）
function pass(name) { passCount += 1; console.log('PASS ' + name); }
function fail(name, detail) {
  failures.push({ name: name, detail: String(detail == null ? '' : detail) });
  console.log('FAIL ' + name + ' — ' + detail);
}
function check(name, cond, detail) { if (cond) pass(name); else fail(name, detail); }
function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
async function waitFor(pred, timeoutMs, stepMs) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    let v = null;
    try { v = pred(); } catch (e) { v = null; }
    if (v) return v;
    if (Date.now() >= deadline) return null;
    await sleep(stepMs || 100);
  }
}

/* ---------------- wx shim ---------------- */

const storageMap = new Map();
const nav = { redirects: [], navigates: [], back: [] };
const ui = { toasts: [], modals: [], loadings: [] };
const requestLog = [];
const downloadCalls = []; // wx.downloadFile 取证：{url, header, statusCode}
const saveCalls = [];     // wx.saveVideoToPhotosAlbum 取证：{filePath}
let wxLoginCalls = 0;     // wx.login 调用计数（场景 G：code='mockcode_'+n）

// downloadFile shim：真实 HTTP GET（带调用方 header），200 → 假临时文件路径。
function shimDownloadFile(opts) {
  const rec = { url: String(opts.url || ''), header: Object.assign({}, opts.header || {}), statusCode: 0 };
  downloadCalls.push(rec);
  let u;
  try { u = new URL(rec.url); } catch (e) {
    if (typeof opts.fail === 'function') opts.fail({ errMsg: 'downloadFile:fail bad url' });
    return;
  }
  const req = http.request({
    hostname: u.hostname, port: u.port, path: u.pathname + u.search,
    method: 'GET', headers: rec.header, agent: false
  }, function (res) {
    const chunks = [];
    res.on('data', function (c) { chunks.push(c); });
    res.on('end', function () {
      rec.statusCode = res.statusCode;
      if (typeof opts.success !== 'function') return;
      if (res.statusCode === 200) {
        opts.success({ statusCode: 200, tempFilePath: 'wxfile://tmp_mock_film_' + downloadCalls.length + '.mp4' });
      } else {
        opts.success({ statusCode: res.statusCode });
      }
    });
  });
  req.on('error', function (err) {
    if (typeof opts.fail === 'function') opts.fail({ errMsg: 'downloadFile:fail ' + (err && err.message) });
  });
  req.setTimeout(10000, function () { req.destroy(new Error('download timeout')); });
  req.end();
}

// Page shim：捕获页面配置对象（result.js 行为化测试用）
let capturedPage = null;
global.Page = function (obj) { capturedPage = obj; };
function bindPage(page) {
  page.data = Object.assign({}, page.data);
  page.setData = function (patch) { Object.assign(page.data, patch); };
  return page;
}

function shimRequest(opts) {
  const url = String(opts.url || '');
  const method = (opts.method || 'GET').toUpperCase();
  const headers = Object.assign({}, opts.header || {});
  let body = null;
  if (opts.data != null) {
    body = typeof opts.data === 'string' ? opts.data : JSON.stringify(opts.data);
    if (!headers['Content-Type'] && !headers['content-type']) headers['Content-Type'] = 'application/json';
  }
  // rpcMethod：JSON-RPC 请求体里的 method（场景 G 断言「全程未调 auth.login」用）
  const rpcMethod = (opts.data && typeof opts.data === 'object' && typeof opts.data.method === 'string') ? opts.data.method : '';
  requestLog.push({ url: url, method: method, rpcMethod: rpcMethod, at: Date.now() });
  let settled = false;
  const u = new URL(url);
  const req = http.request({
    hostname: u.hostname,
    port: u.port,
    path: u.pathname + u.search,
    method: method,
    headers: headers,
    agent: false // 不复用连接，避免 keep-alive 干扰「自然退出」判定
  }, function (res) {
    const chunks = [];
    res.on('data', function (c) { chunks.push(c); });
    res.on('end', function () {
      if (settled) return;
      settled = true;
      const text = Buffer.concat(chunks).toString('utf8');
      let data = text;
      const ctype = String(res.headers['content-type'] || '');
      if (opts.dataType !== 'text' && (ctype.indexOf('json') >= 0 || opts.dataType === 'json')) {
        try { data = JSON.parse(text); } catch (e) { /* 保留字符串，交给 rpc 层判定 */ }
      }
      if (typeof opts.success === 'function') {
        opts.success({ statusCode: res.statusCode, data: data, header: res.headers });
      }
    });
  });
  req.on('error', function (err) {
    if (settled) return;
    settled = true;
    if (typeof opts.fail === 'function') opts.fail({ errMsg: 'request:fail ' + (err && err.message) });
  });
  if (opts.timeout) {
    req.setTimeout(opts.timeout, function () { req.destroy(new Error('timeout')); });
  }
  if (body != null) req.write(body);
  req.end();
  return {
    abort: function () {
      if (!settled) { try { req.destroy(new Error('abort')); } catch (e) {} }
    }
  };
}

global.wx = {
  request: shimRequest,
  getStorageSync: function (k) { return storageMap.has(k) ? storageMap.get(k) : ''; },
  setStorageSync: function (k, v) { storageMap.set(k, v); },
  removeStorageSync: function (k) { storageMap.delete(k); },
  redirectTo: function (o) { nav.redirects.push(o && o.url); },
  navigateTo: function (o) { nav.navigates.push(o && o.url); },
  navigateBack: function (o) { nav.back.push(o || {}); if (o && typeof o.fail === 'function') o.fail({ errMsg: 'navigateBack:fail shim' }); },
  showToast: function (o) { ui.toasts.push(o || {}); },
  showModal: function (o) { ui.modals.push(o || {}); },
  showLoading: function (o) { ui.loadings.push(o || {}); },
  hideLoading: function () {},
  getSystemInfoSync: function () { return { platform: 'devtools' }; },
  downloadFile: shimDownloadFile,
  saveVideoToPhotosAlbum: function (o) {
    saveCalls.push({ filePath: o && o.filePath });
    if (o && typeof o.success === 'function') o.success({});
  },
  createVideoContext: function () { return { pause: function () {}, play: function () {} }; },
  reLaunch: function (o) { nav.redirects.push(o && o.url); },
  openSetting: function () {},
  // wx.login shim（场景 G）：success 返回 {code:'mockcode_'+n}
  login: function (o) {
    wxLoginCalls += 1;
    if (o && typeof o.success === 'function') o.success({ code: 'mockcode_' + wxLoginCalls });
  }
};

// shim 就绪后才 require 实现模块（utils 顶层不碰 wx，这里再保险一层）
const rpcMod = require('../utils/rpc.js');
const AutopilotMod = require('../utils/autopilot.js');
const Autopilot = AutopilotMod.Autopilot || AutopilotMod;
const wxlogin = require('../utils/wxlogin.js');

rpcMod.setBaseUrl(BASE);

// 记录型 rpc 包装：统计每个场景的方法调用（不改实现，只包一层）
function makeRpc(log) {
  return function (method, params) {
    log.push({ method: method, params: params, at: Date.now() });
    return rpcMod.rpc(method, params);
  };
}
function countMethod(log, method) {
  return log.filter(function (c) { return c.method === method; }).length;
}

function httpGet(url, headers) {
  return new Promise(function (resolve, reject) {
    const u = new URL(url);
    const req = http.request({
      hostname: u.hostname, port: u.port, path: u.pathname + u.search,
      method: 'GET', headers: Object.assign({}, headers || {}), agent: false
    }, function (res) {
      const chunks = [];
      res.on('data', function (c) { chunks.push(c); });
      res.on('end', function () {
        resolve({ statusCode: res.statusCode, header: res.headers, body: Buffer.concat(chunks) });
      });
    });
    req.on('error', reject);
    req.setTimeout(10000, function () { req.destroy(new Error('GET timeout')); });
    req.end();
  });
}

/* ---------------- mock-server 生命周期（工厂：主服务 + --auth 服务） ---------------- */

// 裸 HTTP JSON-RPC（探活用，不经 rpc 层，避免 baseUrl/会话副作用）
function rpcAt(base, method, params) {
  return new Promise(function (resolve, reject) {
    const body = JSON.stringify({ jsonrpc: '2.0', method: method, params: params || {}, id: 1 });
    const u = new URL(base + '/rpc');
    const req = http.request({
      hostname: u.hostname, port: u.port, path: u.pathname, method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) },
      agent: false
    }, function (res) {
      const chunks = [];
      res.on('data', function (c) { chunks.push(c); });
      res.on('end', function () {
        try {
          const j = JSON.parse(Buffer.concat(chunks).toString('utf8'));
          if (j.error) reject(Object.assign(new Error(j.error.message), { code: j.error.code }));
          else resolve(j.result);
        } catch (e) { reject(e); }
      });
    });
    req.on('error', reject);
    req.setTimeout(3000, function () { req.destroy(new Error('probe timeout')); });
    req.write(body);
    req.end();
  });
}

const liveServers = [];
function startMockServer(port, auth) {
  const args = [path.join(__dirname, 'mock-server.js'), '--port', String(port)];
  if (auth) args.push('--auth');
  const child = cp.spawn(process.execPath, args, { stdio: ['ignore', 'pipe', 'pipe'] });
  const st = { child: child, log: '', exited: null, base: 'http://127.0.0.1:' + port };
  liveServers.push(st);
  child.stdout.on('data', function (d) { st.log += d.toString(); });
  child.stderr.on('data', function (d) { st.log += d.toString(); });
  child.on('exit', function (code, signal) { st.exited = { code: code, signal: signal }; });
  st.ready = async function (timeoutMs) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (st.exited) throw new Error('mock-server 提前退出 code=' + st.exited.code + '\n' + st.log);
      try {
        const res = await rpcAt(st.base, 'config.get', {});
        if (res && res.model) return;
      } catch (e) { /* 未就绪，继续探活 */ }
      await sleep(150);
    }
    throw new Error('mock-server ' + timeoutMs + 'ms 内未就绪\n' + st.log);
  };
  st.kill = async function () {
    if (st.exited) return;
    st.child.kill('SIGTERM');
    const gone = await waitFor(function () { return st.exited; }, 3000, 50);
    if (!gone) {
      st.child.kill('SIGKILL');
      await waitFor(function () { return st.exited; }, 2000, 50);
    }
  };
  return st;
}

/* ---------------- 快速推进 helper（直接 rpc，不经 autopilot 的 2.5s 轮询） ---------------- */

// 创建项目并快速推进到 stopPred 命中的视图；停点自动按选项原文作答。
async function driveUntil(brief, stopPred, maxSteps, mode) {
  const created = await rpcMod.rpc('projects.create', mode ? { brief: brief, mode: mode } : { brief: brief });
  const id = created.id;
  let v = created;
  for (let i = 0; i < (maxSteps || 120); i += 1) {
    if (stopPred(v)) return { id: id, v: v };
    v = await rpcMod.rpc('projects.tick', { id: id });
    if (stopPred(v)) return { id: id, v: v };
    const phase = (v.progress && v.progress.phase) || '';
    if (v.can_reply && phase === 'drill_wait') {
      v = await rpcMod.rpc('projects.send_message', { id: id, text: '① 产品种草广告' });
    } else if (v.can_reply && phase === 'lock_wait') {
      const q = v.question || {};
      const text = q.id === 'duration' ? '30秒' : ((q.options || [])[0] || '30秒');
      v = await rpcMod.rpc('projects.send_message', { id: id, text: text });
    } else if (v.can_reply && phase === 'aspect_wait') {
      v = await rpcMod.rpc('projects.send_message', { id: id, text: '9:16' });
    } else if (v.can_reply && v.status === 'gate') {
      // 门停点：过滤 reject 项后优先「继续」（与决策表一致）
      const q = v.question || {};
      const effects = v.option_effects || {};
      const opts = (q.options || []).filter(function (o) {
        const e = effects[o] || effects['*'];
        return !(e && e.effect === 'reject');
      });
      const text = opts.indexOf('继续') >= 0 ? '继续' : (opts[0] || '继续');
      v = await rpcMod.rpc('projects.send_message', { id: id, text: text });
    } else if (v.status === 'done' && phase === 'prompts_ready') {
      v = await rpcMod.rpc('projects.render', { id: id });
    }
  }
  throw new Error('driveUntil 超过步数上限（brief=' + brief + '）');
}
function isGate(v) { return v && v.status === 'gate'; }

/* ---------------- 场景 A：全自动 ---------------- */

async function scenarioA() {
  console.log('\n== 场景 A（全自动：brief=雨夜车站悬疑短剧, aspect=9:16）==');
  const calls = [];
  const states = [];
  let done = null;
  let err = null;
  const ap = new Autopilot({
    rpc: makeRpc(calls),
    brief: '雨夜车站悬疑短剧',
    aspect: '9:16',
    onState: function (s) { states.push(s); },
    onDone: function (d) { done = d; },
    onError: function (e) { err = e; }
  });
  const t0 = Date.now();
  await ap.start();
  const finished = await waitFor(function () { return done || err; }, 60000);
  const elapsed = ((Date.now() - t0) / 1000).toFixed(1);

  check('A1 60s 内 onDone（实际 ' + elapsed + 's）', !!done,
    err ? '收到 onError: code=' + err.code + ' ' + err.message : (finished ? '未知' : '60s 超时未完成'));
  if (err) fail('A1-附 全程不应出现 onError', 'code=' + err.code + ' message=' + err.message);

  const aspectAnswered = ap.answers.some(function (a) { return a.choice === '9:16'; });
  check('A2 aspect_wait 被自动回答 9:16', aspectAnswered,
    'answers=' + JSON.stringify(ap.answers.map(function (a) { return a.choice; })));

  const gateAdvance = ap.answers.some(function (a) { return a.choice === '继续'; });
  check('A3 gate 自动选推进选项（继续）', gateAdvance,
    'answers=' + JSON.stringify(ap.answers.map(function (a) { return a.choice; })));

  const renderCalls = countMethod(calls, 'projects.render');
  check('A4 projects.render 恰好一次（实际 ' + renderCalls + '）', renderCalls === 1, 'render 调用次数=' + renderCalls);

  check('A5 answers 决策日志非空（' + ap.answers.length + ' 条）', ap.answers.length > 0, 'answers 为空');

  const url = (done && done.videoUrl) || '';
  check('A6 videoUrl 为绝对 http(s) 地址', /^https?:\/\//i.test(url), 'videoUrl=' + JSON.stringify(url));
  if (/^https?:\/\//i.test(url)) {
    try {
      const res = await httpGet(url);
      check('A7 videoUrl HTTP GET 200（实际 ' + res.statusCode + '）', res.statusCode === 200,
        'statusCode=' + res.statusCode);
    } catch (e) {
      fail('A7 videoUrl HTTP GET 200', e.message);
    }
  } else {
    fail('A7 videoUrl HTTP GET 200', 'videoUrl 非绝对地址，无法 GET');
  }

  scenarioAId = (done && done.id) || '';
  check('A8 onDone 携带项目 id', !!(done && done.id), 'done=' + JSON.stringify(done));
  const last = states[states.length - 1] || {};
  check('A9 终态快照 finished/hasVideo', last.finished === true && last.hasVideo === true,
    'last=' + JSON.stringify({ finished: last.finished, hasVideo: last.hasVideo, status: last.status, phase: last.phase }));
  const badPercent = states.filter(function (s) { return !(s.percent >= 0 && s.percent <= 100); });
  const badEvents = states.filter(function (s) { return (s.events || []).length > 30; });
  check('A10 快照 percent∈[0,100] 且 events≤30', !badPercent.length && !badEvents.length,
    'badPercent=' + badPercent.length + ' badEvents=' + badEvents.length);
  ap.stop();
}

/* ---------------- 场景 B：手动 → 切回自动 ---------------- */

async function scenarioB() {
  console.log('\n== 场景 B（手动：manual=true → answer → setManual(false)）==');
  const calls = [];
  let pending = null;
  let done = null;
  let err = null;
  const ap = new Autopilot({
    rpc: makeRpc(calls),
    brief: '雨夜车站悬疑短剧（手动演练）',
    aspect: '9:16',
    manual: true,
    onState: function (s) { if (s.pendingQuestion && !pending) pending = s.pendingQuestion; },
    onDone: function (d) { done = d; },
    onError: function (e) { err = e; }
  });
  await ap.start();
  await waitFor(function () { return pending || err; }, 20000);
  check('B1 manual 模式出现 pendingQuestion', !!pending,
    err ? 'onError: ' + err.message : '20s 内未出现 pendingQuestion');
  if (pending) {
    check('B2 pendingQuestion 含 text 与 options', typeof pending.text === 'string' && pending.text.length > 0 && Array.isArray(pending.options),
      JSON.stringify(pending));
  }

  // 观察窗：manual 下不得自动 send_message / render
  await sleep(3000);
  const autoSends = countMethod(calls, 'projects.send_message');
  const autoRenders = countMethod(calls, 'projects.render');
  check('B3 manual 不自动 send_message/render（send=' + autoSends + ', render=' + autoRenders + '）',
    autoSends === 0 && autoRenders === 0, '出现自动动作 send=' + autoSends + ' render=' + autoRenders);

  let answerErr = null;
  try { await ap.answer('9:16'); } catch (e) { answerErr = e; }
  check('B4 answer(9:16) 成功', !answerErr, answerErr ? answerErr.message : '');
  const sends = calls.filter(function (c) { return c.method === 'projects.send_message'; });
  check('B5 answer 触发恰好一次 send_message 且 text=9:16',
    sends.length === 1 && sends[0].params && sends[0].params.text === '9:16',
    'sends=' + JSON.stringify(sends.map(function (c) { return c.params; })));
  const phaseAfter = ap.raw && ap.raw.progress && ap.raw.progress.phase;
  check('B6 answer 后流程继续（phase=lock_wait，实际 ' + phaseAfter + '）', phaseAfter === 'lock_wait',
    'raw.phase=' + phaseAfter);

  ap.setManual(false);
  const t0 = Date.now();
  await waitFor(function () { return done || err; }, 75000);
  const elapsed = ((Date.now() - t0) / 1000).toFixed(1);
  check('B7 切回自动后走完 onDone（' + elapsed + 's）', !!done,
    err ? 'onError: code=' + err.code + ' ' + err.message : '75s 超时未完成');
  const renders = countMethod(calls, 'projects.render');
  check('B8 全程 render 恰好一次（实际 ' + renders + '）', renders === 1, 'render=' + renders);
  check('B9 自动阶段 answers 非空（' + ap.answers.length + ' 条）', ap.answers.length > 1,
    'answers=' + JSON.stringify(ap.answers.map(function (a) { return a.choice; })));
  ap.stop();
}

/* ---------------- 场景 C：容错 ---------------- */

async function scenarioC() {
  console.log('\n== 场景 C（容错：404 与 stop()）==');
  const calls = [];
  let err = null;
  const ap = new Autopilot({
    rpc: makeRpc(calls),
    projectId: 'ffffffffffff', // 合法格式但不存在
    onState: function () {},
    onError: function (e) { err = e; }
  });
  await ap.start();
  await waitFor(function () { return err; }, 15000);
  check('C1 不存在项目 onError 收到 404', !!err && err.code === 404 && err.rpcKnown === true,
    err ? 'code=' + err.code + ' rpcKnown=' + err.rpcKnown + ' message=' + err.message : '15s 内未收到 onError');
  check('C2 404 后自动停表（stopped=true）', ap.stopped === true, 'stopped=' + ap.stopped);

  // stop() 后不得有残留轮询
  const calls2 = [];
  const ap2 = new Autopilot({
    rpc: makeRpc(calls2),
    brief: '停表测试',
    aspect: '16:9',
    onState: function () {},
    onError: function () {}
  });
  await ap2.start();
  await sleep(3000); // 至少跑过一轮 tick
  ap2.stop();
  const n = calls2.length;
  await sleep(3000); // 大于一个轮询周期 2500ms
  check('C3 stop() 后无新 RPC（无残留轮询定时器）', calls2.length === n,
    'stop 前 ' + n + ' 次，stop 后 ' + calls2.length + ' 次');
  check('C4 stop() 清空 timer 句柄', ap2.timer === null, 'timer=' + ap2.timer);

  // C5：创建失败死路修复 —— brief 为空创建失败后，补上 brief 再 retry() 应重新创建
  const calls5 = [];
  let err5 = null;
  const ap5 = new Autopilot({
    rpc: makeRpc(calls5),
    brief: '',
    onState: function () {},
    onError: function (e) { err5 = e; }
  });
  await ap5.start();
  check('C5a 空 brief 创建失败 → onError 且项目未创建', !!err5 && !ap5.projectId,
    'err=' + (err5 && err5.message) + ' projectId=' + ap5.projectId);
  ap5.brief = '重试创建演练';
  let retryErr5 = null;
  try { await ap5.retry(); } catch (e) { retryErr5 = e; }
  // 首次 start 因 brief 为空在本地即失败（未发 create）；retry 才真正发一次 create
  check('C5b 创建失败后 retry() 重走 create（不再是死路）',
    !retryErr5 && !!ap5.projectId && countMethod(calls5, 'projects.create') === 1,
    'err=' + (retryErr5 && retryErr5.message) + ' projectId=' + ap5.projectId +
    ' create=' + countMethod(calls5, 'projects.create'));
  ap5.stop();

  // C6：rpcKnown 非 401/404 的持续错误（如 403 域名未白名单）不再静默无限轮询
  let state6 = null;
  const ap6 = new Autopilot({
    rpc: function () {
      return Promise.reject(Object.assign(new Error('来源不被允许'), { code: 403, rpcKnown: true }));
    },
    projectId: 'abcdefabcdef',
    onState: function (s) { state6 = s; },
    onError: function () {}
  });
  await ap6.start();
  const surfaced = await waitFor(function () {
    return state6 && String(state6.message || '').indexOf('服务返回错误') >= 0;
  }, 15000);
  check('C6 持续 403 ≥3 次后快照 message 可见原因（仍保持轮询）',
    !!surfaced && String(state6.message).indexOf('来源不被允许') >= 0 && ap6.stopped === false,
    'message=' + JSON.stringify(state6 && state6.message) + ' stopped=' + ap6.stopped);
  ap6.stop();
  // 进程自然退出由主流程末尾的 unref 看门狗验证
}

/* ---------------- 场景 D：cookie jar 取证（附加） ---------------- */

async function scenarioD() {
  console.log('\n== 场景 D（附加：cookie jar 持久化键 与 result 页读取键一致性）==');
  rpcMod.clearSession();
  await rpcMod.rpc('auth.login', { username: 'demo', password: 'demo1234567' });
  check('D1 auth.login 后 hasSession()=true', rpcMod.hasSession() === true, 'hasSession=false');
  const jarKey = storageMap.get('aivideo_cookie');
  check('D2 rpc 层持久化到 storage[aivideo_cookie]', jarKey === 'mocktoken', '值=' + JSON.stringify(jarKey));
  const me = await rpcMod.rpc('auth.me', {});
  check('D3 后续请求自动带 Cookie（auth.me.user 非空）', !!(me && me.user), 'auth.me=' + JSON.stringify(me));

  // D4（行为化）：require 加载 result.js（Page shim 捕获页面），调 downloadWithCookie，
  // downloadFile shim 记录真实请求头 —— 必须带与 rpc 层一致的 Cookie（读对持久化键）。
  require('../pages/result/result.js');
  const page = bindPage(capturedPage);
  check('D4a result.js 可被 Page shim 加载', !!page && typeof page.downloadWithCookie === 'function',
    'capturedPage 为空或缺 downloadWithCookie');
  let dlErr = null;
  let tmp = '';
  try {
    tmp = await page.downloadWithCookie(BASE + '/media/projects/' + scenarioAId + '/video');
  } catch (e) { dlErr = e; }
  const rec = downloadCalls[downloadCalls.length - 1];
  check('D4b 成片页 downloadWithCookie 带正确 Cookie（aivideo_user=mocktoken）且下载成功',
    !dlErr && !!tmp && rec && rec.statusCode === 200 && rec.header && rec.header.Cookie === 'aivideo_user=mocktoken',
    'err=' + (dlErr && dlErr.message) + ' tmp=' + JSON.stringify(tmp) + ' header=' + JSON.stringify(rec && rec.header));
  const resultSrc = fs.readFileSync(path.join(__dirname, '../pages/result/result.js'), 'utf8');
  check('D4c result.js 不再自实现 cookieHeader 猜 storage 键（aivideo_user）',
    resultSrc.indexOf("getStorageSync('aivideo_user')") === -1,
    'result.js 仍直接读 storage[aivideo_user]');

  await rpcMod.rpc('auth.logout', {});
  check('D5 logout 后会话清除', rpcMod.hasSession() === false, 'hasSession 仍为 true');
}

/* ---------------- 场景 E：决策表危险路径（mock brief 关键词变体） ---------------- */

async function scenarioE() {
  console.log('\n== 场景 E（决策表变体：suspect / 废止交付门 / 技术停点 / 锁序列 aspect+combat）==');

  /* E0：RPC 级契约取证（快速推进，验证 mock 与 CONTRACT/end/server.py 语义一致） */
  // suspect：普通「继续」→ 200 原门重问（_repeat_gate 语义，非 409）
  const sus = await driveUntil('模拟可疑（RPC 重问演练）', isGate);
  let reask = null;
  let reaskErr = null;
  try { reask = await rpcMod.rpc('projects.send_message', { id: sus.id, text: '继续' }); } catch (e) { reaskErr = e; }
  check('E0a suspect 门普通「继续」被 200 原门重问（非 409），reply 含拒绝文案',
    !reaskErr && reask && reask.status === 'gate' &&
    String(reask.question && reask.question.reply).indexOf('有可疑项') === 0,
    reaskErr ? 'err code=' + reaskErr.code : 'view=' + JSON.stringify(reask && reask.question));
  const susAccepted = await rpcMod.rpc('projects.send_message', { id: sus.id, text: '接受可疑项并继续' });
  check('E0b 「接受可疑项并继续」推进到 prompts_ready',
    susAccepted.status === 'done' && susAccepted.progress.phase === 'prompts_ready',
    'status=' + susAccepted.status + ' phase=' + susAccepted.progress.phase);

  // retired：一切回答 409 delivery_review_retired；render 是恢复入口
  const ret = await driveUntil('模拟交付门（RPC 演练）', isGate);
  let retErr = null;
  try { await rpcMod.rpc('projects.send_message', { id: ret.id, text: '再审一次' }); } catch (e) { retErr = e; }
  check('E0c 废止交付门回答 409 且 data.reason=delivery_review_retired、recovery=projects.render',
    !!retErr && retErr.code === 409 && retErr.data && retErr.data.reason === 'delivery_review_retired' &&
    retErr.data.recovery === 'projects.render',
    retErr ? 'code=' + retErr.code + ' data=' + JSON.stringify(retErr.data) : '未拒绝');
  check('E0d 废止交付门视图 option_effects[*].effect=reject 且 render_recovery=projects.render',
    ret.v.option_effects && ret.v.option_effects['*'] && ret.v.option_effects['*'].effect === 'reject' &&
    ret.v.render_recovery === 'projects.render' && ret.v.generation_hold === '',
    JSON.stringify({ effects: ret.v.option_effects, recovery: ret.v.render_recovery, hold: ret.v.generation_hold }));
  const retRender = await rpcMod.rpc('projects.render', { id: ret.id });
  check('E0e 废止交付门 projects.render 成功进入 building', retRender.status === 'building',
    'status=' + retRender.status);

  // technical：直接 render → 409 technical_block；返修后可 render
  const tech = await driveUntil('模拟技术块（RPC 演练）', isGate);
  let techErr = null;
  try { await rpcMod.rpc('projects.render', { id: tech.id }); } catch (e) { techErr = e; }
  check('E0f 技术停点直接 render 409 technical_block（generation_hold=technical）',
    !!techErr && techErr.code === 409 && techErr.data && techErr.data.reason === 'technical_block' &&
    tech.v.generation_hold === 'technical' && tech.v.render_recovery === 'projects.render',
    techErr ? 'code=' + techErr.code + ' data=' + JSON.stringify(techErr.data) : '未拒绝');
  const techFixed = await rpcMod.rpc('projects.send_message', { id: tech.id, text: '根据建议修改' });
  check('E0g 技术停点答「根据建议修改」返修 → prompts_ready 且 hold 清空',
    techFixed.status === 'done' && techFixed.progress.phase === 'prompts_ready' && techFixed.generation_hold === '',
    'status=' + techFixed.status + ' phase=' + techFixed.progress.phase + ' hold=' + techFixed.generation_hold);

  /* E1：autopilot 全自动走 suspect 门（决策表第 9 行：接受可疑项并继续；锁序列 aspect/combat） */
  const calls1 = [];
  let err1 = null;
  const ap1 = new Autopilot({
    rpc: makeRpc(calls1),
    brief: '雨夜车站悬疑短剧（模拟可疑）',
    aspect: '21:9',
    onState: function () {},
    onError: function (e) { err1 = e; }
  });
  await ap1.start();
  await waitFor(function () {
    return err1 || ap1.answers.some(function (a) { return a.choice === '接受可疑项并继续'; });
  }, 60000);
  const choices1 = ap1.answers.map(function (a) { return a.choice; });
  check('E1a suspect 门自动选「接受可疑项并继续」，绝不发普通「继续」',
    !err1 && choices1.indexOf('接受可疑项并继续') >= 0 && choices1.indexOf('继续') === -1,
    'err=' + (err1 && err1.message) + ' choices=' + JSON.stringify(choices1));
  check('E1b 锁序列 aspect 用用户画幅 21:9、combat 选第一项 R1 写实克制',
    choices1.indexOf('21:9') >= 0 && choices1.indexOf('R1 写实克制') >= 0,
    'choices=' + JSON.stringify(choices1));
  ap1.stop();

  /* E2：autopilot 全自动走废止交付门（决策表第 5 行：直接 render，不回答） */
  const calls2 = [];
  let err2 = null;
  const ap2 = new Autopilot({
    rpc: makeRpc(calls2),
    brief: '模拟交付门（自动演练）',
    aspect: '9:16',
    onState: function () {},
    onError: function (e) { err2 = e; }
  });
  await ap2.start();
  await waitFor(function () {
    return err2 || (countMethod(calls2, 'projects.render') >= 1 &&
      ap2.raw && ['building', 'rendering', 'done'].indexOf(ap2.raw.status) >= 0);
  }, 60000);
  const retiredSends = calls2.filter(function (c) {
    return c.method === 'projects.send_message' && c.params &&
      ['再审一次', '接受可疑项并出片'].indexOf(c.params.text) >= 0;
  });
  check('E2a 废止交付门直接 projects.render（不尝试回答全 reject 选项）',
    !err2 && countMethod(calls2, 'projects.render') >= 1 && retiredSends.length === 0,
    'err=' + (err2 && err2.message) + ' render=' + countMethod(calls2, 'projects.render') + ' retiredSends=' + retiredSends.length);
  ap2.stop();

  /* E3：manual 模式停在废止交付门 → canRender=true（页面出片按钮脱困，不死胡同） */
  const retManual = await driveUntil('模拟交付门（手动演练）', isGate);
  const calls3 = [];
  let canRenderSeen = false;
  let pending3 = null;
  const ap3 = new Autopilot({
    rpc: makeRpc(calls3),
    projectId: retManual.id,
    manual: true,
    onState: function (s) { if (s.canRender) { canRenderSeen = true; pending3 = s.pendingQuestion; } },
    onError: function () {}
  });
  await ap3.start();
  await waitFor(function () { return canRenderSeen; }, 15000);
  check('E3a manual 废止交付门 state.canRender=true 且 pendingQuestion 带全 reject 选项',
    canRenderSeen && pending3 && (pending3.options || []).length === 2 &&
    ap3.raw.option_effects['*'] && ap3.raw.option_effects['*'].effect === 'reject',
    'canRender=' + canRenderSeen + ' pending=' + JSON.stringify(pending3));
  await sleep(2600); // 大于一个轮询周期：manual 不得自动 send/render
  check('E3b manual 废止交付门不自动 send_message/render',
    countMethod(calls3, 'projects.send_message') === 0 && countMethod(calls3, 'projects.render') === 0,
    'send=' + countMethod(calls3, 'projects.send_message') + ' render=' + countMethod(calls3, 'projects.render'));
  // 页面出片按钮等价动作：renderNow 经状态机置位标志
  let renderNowErr = null;
  try { await ap3.renderNow(); } catch (e) { renderNowErr = e; }
  check('E3c renderNow 显式出片成功（building/rendering）且置位 renderRequested',
    !renderNowErr && ap3.raw && ['building', 'rendering'].indexOf(ap3.raw.status) >= 0 && ap3.renderRequested === true,
    'err=' + (renderNowErr && renderNowErr.message) + ' status=' + (ap3.raw && ap3.raw.status));
  ap3.stop();

  /* E4：autopilot 全自动走技术停点（先返修「根据建议修改」，再 render；顺序不可颠倒） */
  const calls4 = [];
  let err4 = null;
  const ap4 = new Autopilot({
    rpc: makeRpc(calls4),
    brief: '模拟技术块（自动演练）',
    aspect: '9:16',
    onState: function () {},
    onError: function (e) { err4 = e; }
  });
  await ap4.start();
  await waitFor(function () {
    return err4 || (ap4.answers.some(function (a) { return a.choice === '根据建议修改'; }) &&
      countMethod(calls4, 'projects.render') >= 1);
  }, 75000);
  const repairIdx = calls4.findIndex(function (c) { return c.method === 'projects.send_message' && c.params && c.params.text === '根据建议修改'; });
  const renderIdx = calls4.findIndex(function (c) { return c.method === 'projects.render'; });
  check('E4a 技术停点先答「根据建议修改」返修、后 render（顺序正确），全程无 onError',
    !err4 && repairIdx >= 0 && renderIdx > repairIdx,
    'err=' + (err4 && err4.message) + ' repairIdx=' + repairIdx + ' renderIdx=' + renderIdx);
  ap4.stop();
}

/* ---------------- 场景 F：--auth 媒体链路（第二个 mock，require 模式） ---------------- */

async function scenarioF() {
  console.log('\n== 场景 F（--auth 媒体链路：401 门 / 相对地址 / Cookie 下载 / 保存相册）==');
  const srv = startMockServer(AUTH_PORT, true);
  try {
    await srv.ready(10000);
    console.log('[harness] auth mock-server 就绪：' + AUTH_BASE + '/rpc');
    rpcMod.setBaseUrl(AUTH_BASE);
    rpcMod.clearSession();

    let e401 = null;
    try { await rpcMod.rpc('projects.list', {}); } catch (e) { e401 = e; }
    check('F1 未登录 projects.list → 401（rpcKnown=true）',
      !!e401 && e401.code === 401 && e401.rpcKnown === true,
      e401 ? 'code=' + e401.code + ' rpcKnown=' + e401.rpcKnown : '未拒绝');

    await rpcMod.rpc('auth.login', { username: 'demo', password: 'demo1234567' });
    check('F2 登录后 hasSession=true', rpcMod.hasSession() === true, 'hasSession=false');

    const driven = await driveUntil('窄缝收纳车（auth 媒体演练）', function (v) {
      return v.status === 'done' && v.progress && v.progress.phase === 'done';
    });
    const media = await rpcMod.rpc('projects.media_urls', { id: driven.id });
    check('F3 media_urls 返回相对路径 /media/projects/<id>/video（下载 +?download=1，与真实后端一致）',
      media.video_url === '/media/projects/' + driven.id + '/video' &&
      media.video_download_url === '/media/projects/' + driven.id + '/video?download=1',
      JSON.stringify(media));

    const abs = rpcMod.absoluteUrl(AUTH_BASE, media.video_url);
    const noCookie = await httpGet(abs);
    check('F4a /media/ 无 Cookie → 401', noCookie.statusCode === 401, 'statusCode=' + noCookie.statusCode);
    const withCookie = await httpGet(abs, { Cookie: 'aivideo_user=mocktoken' });
    check('F4b /media/ 带 Cookie → 200', withCookie.statusCode === 200, 'statusCode=' + withCookie.statusCode);

    // 成片页行为化：require 模式 loadAll → 相对路径拼 baseUrl → downloadFile 带 Cookie → 本地临时文件
    const page = bindPage(capturedPage);
    page.onLoad({ id: driven.id });
    const loaded = await waitFor(function () {
      return page.data.loading === false && (page.data.videoSrc || page.data.empty);
    }, 15000);
    const dl = downloadCalls[downloadCalls.length - 1];
    check('F5 成片页 require 模式：downloadFile 带 Cookie 下载缓存，videoSrc 为本地临时文件',
      !!loaded && !!page.data.videoSrc && page.data.videoSrc.indexOf('http') !== 0 &&
      dl && dl.statusCode === 200 && dl.header && dl.header.Cookie === 'aivideo_user=mocktoken' &&
      dl.url === abs,
      'loaded=' + !!loaded + ' videoSrc=' + JSON.stringify(page.data.videoSrc) +
      ' dl=' + JSON.stringify(dl && { url: dl.url, header: dl.header, statusCode: dl.statusCode }));

    // 保存相册（直连播放态）：走 download_url（?download=1）+ Cookie → saveVideoToPhotosAlbum
    page.setData({ videoSrc: page._absVideo });
    const savesBefore = saveCalls.length;
    const dlBefore = downloadCalls.length;
    page.onSave();
    const saved = await waitFor(function () { return saveCalls.length > savesBefore; }, 10000);
    const sdl = downloadCalls[dlBefore];
    check('F6 保存相册：download_url 带 ?download=1 与 Cookie，成功后 saveVideoToPhotosAlbum',
      !!saved && sdl && sdl.url.indexOf('download=1') >= 0 &&
      sdl.header && sdl.header.Cookie === 'aivideo_user=mocktoken' && sdl.statusCode === 200 &&
      saveCalls.length === savesBefore + 1,
      'saved=' + !!saved + ' dl=' + JSON.stringify(sdl && { url: sdl.url, header: sdl.header, statusCode: sdl.statusCode }));

    check('F7 isBackendUrl 判据：相对/同源绝对 → true（要 Cookie），外部签名 URL → false（免 Cookie）',
      rpcMod.isBackendUrl(AUTH_BASE, '/media/x') === true &&
      rpcMod.isBackendUrl(AUTH_BASE, AUTH_BASE + '/media/x') === true &&
      rpcMod.isBackendUrl(AUTH_BASE, 'https://cdn.example.com/x?Expires=1') === false &&
      rpcMod.isBackendUrl(AUTH_BASE, '') === false,
      '判据结果不符合预期');
    page.onUnload();
  } finally {
    await srv.kill();
    console.log('[harness] auth mock-server 已关闭（exit=' + JSON.stringify(srv.exited) + '）');
    rpcMod.setBaseUrl(BASE);
    rpcMod.clearSession();
  }
}

/* ---------------- 场景 G：--auth 微信静默登录（utils/wxlogin.js） ---------------- */

async function scenarioG() {
  console.log('\n== 场景 G（--auth 微信静默登录：getWxid 持久化 / silentLogin / 免 auth.login / 非法 wxid 400）==');
  const srv = startMockServer(WX_AUTH_PORT, true);
  const reqStart = requestLog.length; // G 窗口起点：断言全程未调 auth.login
  try {
    await srv.ready(10000);
    console.log('[harness] wx-auth mock-server 就绪：' + WX_AUTH_BASE + '/rpc');
    rpcMod.setBaseUrl(WX_AUTH_BASE);
    rpcMod.clearSession();

    /* G1：getWxid 持久化且 24 位小写 hex；二次调用同值 */
    const wxid1 = wxlogin.getWxid();
    const saved = storageMap.get('aivideo_wxid');
    const wxid2 = wxlogin.getWxid();
    check('G1 getWxid 持久化到 storage[aivideo_wxid]、24 位小写 hex、二次调用同值',
      /^[a-f0-9]{24}$/.test(wxid1) && saved === wxid1 && wxid2 === wxid1,
      'wxid1=' + JSON.stringify(wxid1) + ' saved=' + JSON.stringify(saved) + ' wxid2=' + JSON.stringify(wxid2));

    /* G2：silentLogin 成功（wx.login shim code + auth.wx_login），会话为 wxtoken_ 前缀 */
    let user = null;
    let silentErr = null;
    try { user = await wxlogin.silentLogin(); } catch (e) { silentErr = e; }
    const jar = String(storageMap.get('aivideo_cookie') || '');
    check('G2 silentLogin 成功返回 user 且 storage[aivideo_cookie] 为 wxtoken_ 前缀',
      !silentErr && !!user && user.username === 'wx_' + wxid1 && user.role === 'user' &&
      user.status === 'active' && user.must_change_password === false &&
      jar.indexOf('wxtoken_') === 0 && jar === 'wxtoken_' + wxid1,
      silentErr ? 'err code=' + silentErr.code + ' ' + silentErr.message :
        'user=' + JSON.stringify(user) + ' jar=' + JSON.stringify(jar));

    /* G3：登录后 projects.list 200；G 全程未调用 auth.login */
    let listErr = null;
    let rows = null;
    try { rows = await rpcMod.rpc('projects.list', {}); } catch (e) { listErr = e; }
    const gCalls = requestLog.slice(reqStart);
    const authLoginCalls = gCalls.filter(function (r) { return r.rpcMethod === 'auth.login'; }).length;
    const wxLoginRpcCalls = gCalls.filter(function (r) { return r.rpcMethod === 'auth.wx_login'; }).length;
    check('G3 静默登录后 projects.list 200（数组），全程未调 auth.login（wx_login=' + wxLoginRpcCalls + ' 次）',
      !listErr && Array.isArray(rows) && authLoginCalls === 0 && wxLoginRpcCalls >= 1,
      listErr ? 'list err code=' + listErr.code + ' ' + listErr.message :
        'auth.login=' + authLoginCalls + ' wx_login=' + wxLoginRpcCalls + ' rows=' + JSON.stringify(rows && rows.length));

    /* G3b：auth.me 已登录返回该 wx 用户（required=true） */
    const me = await rpcMod.rpc('auth.me', {});
    check('G3b auth.me 返回 wx 用户（username=wx_<wxid>，required=true）',
      !!(me && me.user && me.user.username === 'wx_' + wxid1 && me.required === true),
      'auth.me=' + JSON.stringify(me));

    /* G4：wxid 非法 → mock 返回 400 */
    let badErr = null;
    try { await rpcMod.rpc('auth.wx_login', { code: 'mockcode_bad', wxid: 'not-a-valid-wxid' }); } catch (e) { badErr = e; }
    check('G4 wxid 非法时 auth.wx_login 返回 400（rpcKnown=true）',
      !!badErr && badErr.code === 400 && badErr.rpcKnown === true,
      badErr ? 'code=' + badErr.code + ' rpcKnown=' + badErr.rpcKnown + ' ' + badErr.message : '未拒绝');
  } finally {
    await srv.kill();
    console.log('[harness] wx-auth mock-server 已关闭（exit=' + JSON.stringify(srv.exited) + '）');
    rpcMod.setBaseUrl(BASE);
    rpcMod.clearSession();
  }
}

/* ---------------- 场景 H：瘦执行器（policy.decide 驱动） ---------------- */

async function scenarioH() {
  console.log('\n== 场景 H（瘦执行器：policy.decide 驱动 / directive 执行 / rule_id+note / sig 去重 / manual 不调 decide / wait_human / error）==');

  /* H1：全自动走 policy.decide，执行 directive.rpc，answers 带 rule_id/note */
  const reqStart = requestLog.length;
  const calls = [];
  let done = null;
  let err = null;
  const ap = new Autopilot({
    rpc: makeRpc(calls),
    brief: '雨夜车站悬疑短剧（瘦执行器演练）',
    aspect: '9:16',
    onState: function () {},
    onDone: function (d) { done = d; },
    onError: function (e) { err = e; }
  });
  await ap.start();
  await waitFor(function () { return err || countMethod(calls, 'projects.render') >= 1; }, 60000);
  const decideCalls = requestLog.slice(reqStart).filter(function (r) { return r.rpcMethod === 'policy.decide'; }).length;
  check('H1a requestLog 含 policy.decide（autopilot 走服务端决策，实际 ' + decideCalls + ' 次）',
    decideCalls >= 1, 'decide=' + decideCalls);
  const createCall = calls.filter(function (c) { return c.method === 'projects.create'; })[0];
  check('H1b 创建透传 mode=fast', !!createCall && createCall.params && createCall.params.mode === 'fast',
    'create=' + JSON.stringify(createCall && createCall.params));
  check('H1c 执行 directive.rpc（send_message 与 render 均出现）',
    !err && countMethod(calls, 'projects.send_message') >= 1 && countMethod(calls, 'projects.render') >= 1,
    'err=' + (err && err.message) + ' send=' + countMethod(calls, 'projects.send_message') + ' render=' + countMethod(calls, 'projects.render'));
  const autoAnswers = ap.answers.filter(function (a) { return a.rule_id; });
  check('H1d answers 决策日志含 rule_id 且每条带 note（' + autoAnswers.length + ' 条）',
    autoAnswers.length > 0 && autoAnswers.every(function (a) { return typeof a.note === 'string' && a.note.length > 0; }),
    'answers=' + JSON.stringify(ap.answers.map(function (a) { return { rule_id: a.rule_id, note: a.note }; })));
  const ruleIds = autoAnswers.map(function (a) { return a.rule_id; });
  check('H1e 命中 fast 表行（gate-advance 与 prompts-render）',
    ruleIds.indexOf('fast-gate-advance') >= 0 && ruleIds.indexOf('fast-prompts-render') >= 0,
    'ruleIds=' + JSON.stringify(ruleIds));
  const renders = countMethod(calls, 'projects.render');
  check('H1f render 恰好一次（实际 ' + renders + '）', renders === 1, 'render=' + renders);

  /* H2：sig 去重——同 directive.rule_id+sig 不重复执行。
     单一停点（drill/gate/combat）各只答一次；全程 send_message 恰好 10 次
     （drill1 + lock7 + aspect_wait1 + gate1）。注意画幅 '9:16' 出现两次是设计如此：
     lock 序列的 aspect 问 + aspect_wait 确认停点，并非重复执行。 */
  const sendCount = countMethod(calls, 'projects.send_message');
  const gateSends = calls.filter(function (c) { return c.method === 'projects.send_message' && c.params && c.params.text === '继续'; }).length;
  const drillSends = calls.filter(function (c) { return c.method === 'projects.send_message' && c.params && c.params.text === '① 产品种草广告'; }).length;
  const combatSends = calls.filter(function (c) { return c.method === 'projects.send_message' && c.params && c.params.text === 'R1 写实克制'; }).length;
  check('H2 sig 去重：单一停点各答一次（gate=' + gateSends + ', drill=' + drillSends + ', combat=' + combatSends + '），全程 send=' + sendCount + '（期望 10）',
    gateSends === 1 && drillSends === 1 && combatSends === 1 && sendCount === 10,
    'gate=' + gateSends + ' drill=' + drillSends + ' combat=' + combatSends + ' send=' + sendCount);
  ap.stop();

  /* H3：manual 不调 decide 自动执行 */
  const callsM = [];
  let pendingM = null;
  const apM = new Autopilot({
    rpc: makeRpc(callsM),
    brief: '瘦执行器手动演练',
    aspect: '9:16',
    manual: true,
    onState: function (s) { if (s.pendingQuestion && !pendingM) pendingM = s.pendingQuestion; },
    onError: function () {}
  });
  await apM.start();
  await waitFor(function () { return pendingM; }, 20000);
  await sleep(3000);
  check('H3 manual 出现 pendingQuestion 且不调 policy.decide / 不自动 send/render',
    !!pendingM && countMethod(callsM, 'policy.decide') === 0 &&
    countMethod(callsM, 'projects.send_message') === 0 && countMethod(callsM, 'projects.render') === 0,
    'pending=' + !!pendingM + ' decide=' + countMethod(callsM, 'policy.decide') +
    ' send=' + countMethod(callsM, 'projects.send_message') + ' render=' + countMethod(callsM, 'projects.render'));
  apM.stop();

  /* H4：wait_human（refine 门）→ pendingQuestion 交页面，不自动执行 */
  const refine = await driveUntil('精修人工门演练（H）', isGate); // 默认 refine
  const callsW = [];
  let pendingW = null;
  const apW = new Autopilot({
    rpc: makeRpc(callsW),
    projectId: refine.id,
    onState: function (s) { if (s.pendingQuestion) pendingW = s.pendingQuestion; },
    onError: function () {}
  });
  await apW.start();
  await waitFor(function () { return countMethod(callsW, 'policy.decide') >= 1; }, 15000);
  await sleep(2600);
  check('H4 refine 门 decide 返回 wait_human：调了 decide 但不自动 send/render，pendingQuestion 交页面',
    countMethod(callsW, 'policy.decide') >= 1 && !!pendingW &&
    countMethod(callsW, 'projects.send_message') === 0 && countMethod(callsW, 'projects.render') === 0,
    'decide=' + countMethod(callsW, 'policy.decide') + ' pending=' + !!pendingW +
    ' send=' + countMethod(callsW, 'projects.send_message') + ' render=' + countMethod(callsW, 'projects.render'));
  apW.stop();

  /* H5：error directive → onError（错误卡），不执行 */
  const errProj = await driveUntil('模拟决策错误（H）', isGate, 120, 'fast');
  const callsE = [];
  let errE = null;
  const apE = new Autopilot({
    rpc: makeRpc(callsE),
    projectId: errProj.id,
    onState: function () {},
    onError: function (e) { errE = e; }
  });
  await apE.start();
  await waitFor(function () { return errE; }, 15000);
  check('H5 policy.decide error directive → onError（POLICY_ERROR，带 note），不自动 send/render',
    !!errE && errE.code === 'POLICY_ERROR' && /预算耗尽|硬错误/.test(errE.message) &&
    countMethod(callsE, 'projects.send_message') === 0 && countMethod(callsE, 'projects.render') === 0,
    'err=' + (errE && errE.code + ' ' + errE.message) +
    ' send=' + countMethod(callsE, 'projects.send_message') + ' render=' + countMethod(callsE, 'projects.render'));
  apE.stop();

  /* H6：sig 去重直接取证（stub rpc，不依赖 mock 时序）：稳定 gate 快照 + 同 directive，
     每轮 tick 的 updated_at/events 变化（模拟服务端 decide 追加决策日志），但 directiveSig
     不含它们 → 同 rule_id+sig 只执行一次 send_message，后续 decide 命中去重不再执行。 */
  const stubCalls = [];
  let tickN = 0;
  const gateView = {
    id: 'abcdefabcdef', status: 'gate', stage: '资产门',
    progress: { phase: 'gate_asset', percent: 58, message: '机检已过', pipeline: { current: 'asset', passed: true } },
    question: { id: 'asset', kind: 'single', reply: '资产门。机检已过。', options: ['继续', '根据建议修改'] },
    can_reply: true, option_effects: {}, content_revision: 'rev1',
    updated_at: '2026-01-01T00:00:00Z', events: [], tasks: [], has_video: false, error: null
  };
  const stubRpc = function (method, params) {
    stubCalls.push({ method: method, params: params });
    if (method === 'projects.tick') {
      tickN += 1;
      return Promise.resolve(Object.assign({}, gateView, {
        updated_at: '2026-01-01T00:00:0' + tickN + 'Z',
        events: [{ at: 'x', message: 'policy.decide log ' + tickN }]
      }));
    }
    if (method === 'policy.decide') {
      return Promise.resolve({ rule_id: 'fast-gate-advance', note: '快出：机检已过→继续推进', wait_human: false, rpc: 'projects.send_message', params: { text: '继续' }, budget_left: 2 });
    }
    if (method === 'projects.send_message') return Promise.resolve(gateView); // 状态不前进（同 sig）
    return Promise.resolve({});
  };
  const apD = new Autopilot({ rpc: stubRpc, projectId: 'abcdefabcdef', onState: function () {}, onError: function () {} });
  await apD.start();
  await waitFor(function () { return countMethod(stubCalls, 'policy.decide') >= 3; }, 15000);
  apD.stop();
  const dedupSends = countMethod(stubCalls, 'projects.send_message');
  check('H6 sig 去重直接取证：decide≥3 次（updated_at/events 每轮变化）但同 rule_id+sig 只执行一次 send（实际 ' + dedupSends + '）',
    countMethod(stubCalls, 'policy.decide') >= 3 && dedupSends === 1,
    'decide=' + countMethod(stubCalls, 'policy.decide') + ' send=' + dedupSends);

  /* ---------------- H7：案例6——单步生图失败暂停的有界恢复（本会话真实卡死） ----------------
     mock 用 p.runState 等价真实 <folder>/run_state.json：
     pause_for_failure → paused_by='failure'（视图只有 status=paused，看不出是谁暂停的）；
     projects.reset → paused_by='' 且该步 epoch+1（同一步再失败 = 新停点 sig）。 */

  /* H7a：失败暂停 → autopilot 按 directive 走 projects.reset → 最终 onDone，reset 只有 1 次 */
  const promptsA = await driveUntil('模拟生图失败 双镜头短片（H7）', function (v) {
    return v.status === 'done' && ((v.progress || {}).phase === 'prompts_ready');
  }, 120, 'fast');
  const callsF = [];
  let doneF = null, errF = null;
  const apF = new Autopilot({
    rpc: makeRpc(callsF),
    projectId: promptsA.id,
    onState: function () {},
    onDone: function (d) { doneF = d; },
    onError: function (e) { errF = e; }
  });
  await apF.start();
  await waitFor(function () { return doneF || errF; }, 90000);
  const resetsF = countMethod(callsF, 'projects.reset');
  check('H7a 失败暂停被自动恢复：onDone 有片、无 onError（reset=' + resetsF + ', decide=' + countMethod(callsF, 'policy.decide') + '）',
    !!doneF && !errF && resetsF === 1 && countMethod(callsF, 'policy.decide') >= 1,
    'done=' + !!doneF + ' err=' + (errF && errF.code + ' ' + errF.message) + ' reset=' + resetsF);
  const rulesF = apF.answers.map(function (a) { return a.rule_id; });
  check('H7b 决策日志含 fast-render-failed-retry（真实执行 projects.reset 而非 resume）',
    rulesF.indexOf('fast-render-failed-retry') >= 0 &&
    apF.answers.some(function (a) { return a.rule_id === 'fast-render-failed-retry' && a.choice === 'projects.reset'; }),
    'rules=' + JSON.stringify(rulesF));
  check('H7c 渲染只发起一次（render=' + countMethod(callsF, 'projects.render') + '）且 reset 不重复计费（≤2）',
    countMethod(callsF, 'projects.render') === 1 && resetsF <= 2,
    'render=' + countMethod(callsF, 'projects.render') + ' reset=' + resetsF);
  apF.stop();

  /* H7d：必败演练——服务端预算真的耗尽：retry → retry → error，reset 绝不无限 */
  const promptsB = await driveUntil('模拟生图必败 双镜头短片（H7）', function (v) {
    return v.status === 'done' && ((v.progress || {}).phase === 'prompts_ready');
  }, 120, 'fast');
  await rpcMod.rpc('projects.render', { id: promptsB.id });
  const chain = [];
  let resetsB = 0;
  for (let round = 0; round < 5; round += 1) {
    let v = null;
    for (let i = 0; i < 8; i += 1) {
      v = await rpcMod.rpc('projects.tick', { id: promptsB.id });
      if (v.status === 'paused') break;
    }
    if (!v || v.status !== 'paused') break;
    const d = await rpcMod.rpc('policy.decide', { id: promptsB.id });
    chain.push(d.rule_id + ':' + (d.rpc || (d.error ? 'error' : 'wait')));
    if (d.error) break;
    if (d.rpc === 'projects.reset') { resetsB += 1; await rpcMod.rpc('projects.reset', { id: promptsB.id }); continue; }
    break;
  }
  check('H7d 同一步连续失败被有界住：retry→retry→error（reset 实际 ' + resetsB + ' 次，期望 2）',
    resetsB === 2 && chain.length === 3 && chain[2] === 'fast-render-failed-error:error' &&
    chain[0] === 'fast-render-failed-retry:projects.reset' &&
    chain[1] === 'fast-render-failed-retry:projects.reset',
    'chain=' + JSON.stringify(chain) + ' resets=' + resetsB);

  /* H7e：用户手动暂停（run_state.paused_by='user'）绝不自动继续/重置 */
  const promptsC = await driveUntil('用户暂停演练 双镜头短片（H7）', function (v) {
    return v.status === 'done' && ((v.progress || {}).phase === 'prompts_ready');
  }, 120, 'fast');
  await rpcMod.rpc('projects.render', { id: promptsC.id });
  await rpcMod.rpc('projects.tick', { id: promptsC.id });
  const pausedUser = await rpcMod.rpc('projects.pause', { id: promptsC.id });
  const decideUser = await rpcMod.rpc('policy.decide', { id: promptsC.id });
  check('H7e 用户暂停 decide 只交人工：wait_human=true、rpc=null、无 error',
    pausedUser.status === 'paused' && decideUser.wait_human === true &&
    decideUser.rpc == null && !decideUser.error,
    'status=' + pausedUser.status + ' decide=' + JSON.stringify(decideUser));
  const callsU = [];
  const apU = new Autopilot({ rpc: makeRpc(callsU), projectId: promptsC.id, onState: function () {}, onError: function () {} });
  await apU.start();
  await sleep(7000);
  check('H7f autopilot 不会自动继续/重置用户暂停（resume=' + countMethod(callsU, 'projects.resume') +
    ', reset=' + countMethod(callsU, 'projects.reset') + '）',
    countMethod(callsU, 'projects.resume') === 0 && countMethod(callsU, 'projects.reset') === 0,
    'calls=' + JSON.stringify(callsU.map(function (c) { return c.method; })));
  apU.stop();
}

/* ---------------- 场景 I：图素材上传（光标标签 + create materials 归一 + 限额） ---------------- */

async function scenarioI() {
  console.log('\n== 场景 I（图素材：create materials 归一 【U1 title】 / 光标标签保留 / 超 8MB 413 / 坏 base64 400）==');
  const M = require('../utils/materials.js');
  const b64 = Buffer.from('fake-image-bytes').toString('base64');

  /* I1：brief 内 【filename】 标签被归一为官方 【U1 title】，materials 回带 U1 */
  const briefIn = '推广' + M.materialToken('窄缝收纳盒-白底图.png', 1) + '，好用';
  const v1 = await rpcMod.rpc('projects.create', {
    brief: briefIn, mode: 'fast',
    materials: [{ filename: '窄缝收纳盒-白底图.png', narration: '', data_base64: b64 }]
  });
  const mark = '【U1 窄缝收纳盒-白底图】';
  check('I1 create 归一标签为官方 mark 且 materials 回带 U1',
    v1.brief.indexOf(mark) >= 0 && (v1.materials || [])[0] && v1.materials[0].id === 'U1',
    'brief=' + JSON.stringify(v1.brief) + ' materials=' + JSON.stringify(v1.materials));

  /* I2：标签插在光标处（中部），归一后仍在中部而非被挪到末尾 */
  const at = v1.brief.indexOf(mark);
  check('I2 标签保留在插入位置（中部）', at > 0 && at + mark.length < v1.brief.length,
    'at=' + at + ' len=' + v1.brief.length);

  /* I3：超过 8MB → 413 */
  let code3 = 0;
  try {
    await rpcMod.rpc('projects.create', {
      brief: 'x', mode: 'fast',
      materials: [{ filename: 'big.png', narration: '', data_base64: Buffer.alloc(8 * 1024 * 1024 + 1).toString('base64') }]
    });
  } catch (e) { code3 = e.code; }
  check('I3 超 8MB 图片返回 413', code3 === 413, 'code=' + code3);

  /* I4：坏 base64 → 400 */
  let code4 = 0;
  try {
    await rpcMod.rpc('projects.create', {
      brief: 'x', mode: 'fast',
      materials: [{ filename: 'bad.png', narration: '', data_base64: '' }]
    });
  } catch (e) { code4 = e.code; }
  check('I4 空/坏 base64 返回 400', code4 === 400, 'code=' + code4);

  /* I5：无素材时 brief 原样 */
  const v5 = await rpcMod.rpc('projects.create', { brief: '普通一句话【未上传】', mode: 'fast' });
  check('I5 无素材 brief 原样保留', v5.brief === '普通一句话【未上传】', 'brief=' + JSON.stringify(v5.brief));
}

/* ---------------- 主流程 ---------------- */

async function main() {
  const srv = startMockServer(PORT, false);
  try {
    await srv.ready(10000);
    console.log('[harness] mock-server 就绪：' + BASE + '/rpc');
    await scenarioA();
    await scenarioB();
    await scenarioC();
    await scenarioD();
    await scenarioE();
    await scenarioF();
    await scenarioG();
    await scenarioH();
    await scenarioI();
  } finally {
    await srv.kill();
    console.log('[harness] mock-server 已关闭（exit=' + JSON.stringify(srv.exited) + '）');
  }

  console.log('\n----------------------------------------');
  console.log('harness: ' + passCount + ' 项 PASS, ' + failures.length + ' 项 FAIL');
  if (failures.length) {
    console.log('失败明细:');
    for (let i = 0; i < failures.length; i += 1) {
      console.log('  [' + (i + 1) + '] ' + failures[i].name + ' — ' + failures[i].detail);
    }
  }
  process.exitCode = failures.length ? 1 : 0;

  // 自然退出看门狗：unref 不阻止退出；若 5s 后仍活着 → 有残留定时器/句柄
  const watchdog = setTimeout(function () {
    console.log('FAIL Z1 进程未能自然退出 — 疑似残留定时器/句柄（stop() 未清干净或 shim 泄漏）');
    process.exit(1);
  }, 5000);
  watchdog.unref();
  console.log('[harness] 主流程结束，等待进程自然退出（验证无残留定时器）…');
}

main().catch(async function (e) {
  console.error('[harness] 运行异常：' + (e && e.stack || e));
  for (let i = 0; i < liveServers.length; i += 1) {
    try { await liveServers[i].kill(); } catch (e2) { /* 兜底清理 */ }
  }
  process.exit(1);
});