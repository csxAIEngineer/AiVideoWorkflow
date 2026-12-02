'use strict';

// 终端演示：复用真实 utils/rpc.js + utils/autopilot.js 连 mock 后端，
// 展示「输入提示词 → 全自动出片」的每一步决策。
// 用法：node dev/mock-server.js --port 8792 &  然后  node dev/demo.js [port] [brief] [aspect]

const http = require('http');
const path = require('path');

const PORT = Number(process.argv[2] || 8792);
const BRIEF = process.argv[3] || '雨夜都市里的一段悬疑短剧，女主在车站捡到一部旧手机';
const ASPECT = process.argv[4] || '9:16';
const BASE = 'http://127.0.0.1:' + PORT;

/* ---------- 最小 wx shim（与 harness 同款思路） ---------- */
const storage = new Map();
global.wx = {
  request(opts) {
    const body = JSON.stringify(opts.data);
    const req = http.request(BASE + '/rpc', {
      method: 'POST',
      headers: Object.assign({ 'Content-Length': Buffer.byteLength(body) }, opts.header)
    }, (res) => {
      let raw = '';
      res.on('data', (c) => { raw += c; });
      res.on('end', () => {
        let data = raw;
        try { data = JSON.parse(raw); } catch (e) {}
        opts.success && opts.success({ statusCode: res.statusCode, data, header: res.headers });
      });
    });
    req.on('error', () => opts.fail && opts.fail({ errMsg: 'request:fail' }));
    req.write(body);
    req.end();
    return { abort() { req.destroy(); } };
  },
  getStorageSync: (k) => (storage.has(k) ? storage.get(k) : ''),
  setStorageSync: (k, v) => storage.set(k, v),
  removeStorageSync: (k) => storage.delete(k),
  redirectTo: () => {},
  showToast: () => {},
  showModal: () => {},
  getSystemInfoSync: () => ({ platform: 'devtools' })
};

const rpcMod = require(path.join(__dirname, '..', 'utils', 'rpc.js'));
const { Autopilot } = require(path.join(__dirname, '..', 'utils', 'autopilot.js'));
rpcMod.setBaseUrl(BASE);

const t0 = Date.now();
function log(msg) {
  const s = ((Date.now() - t0) / 1000).toFixed(1).padStart(5);
  console.log('[' + s + 's] ' + msg);
}

let lastLine = '';
let lastAnswers = 0;
const pilot = new Autopilot({
  rpc: rpcMod.rpc,
  brief: BRIEF,
  aspect: ASPECT,
  onState(st) {
    if (st.answers && st.answers.length > lastAnswers) {
      for (let i = lastAnswers; i < st.answers.length; i += 1) {
        const a = st.answers[i];
        log('🤖 自动回答：「' + (a.question || '').slice(0, 30) + '…」→ 选择「' + a.choice + '」');
      }
      lastAnswers = st.answers.length;
    }
    const line = (st.stage || '') + ' | ' + (st.percent || 0) + '% | ' + (st.message || '');
    if (line !== lastLine) {
      lastLine = line;
      log('📍 ' + line);
    }
  },
  onDone(info) {
    log('✅ 出片完成！videoUrl=' + info.videoUrl);
    http.get(info.videoUrl, (res) => {
      log('🎬 成片地址 HTTP ' + res.statusCode + '（mock 返回占位 MP4；真实后端此处是真实成片）');
      res.resume();
      res.on('end', () => { pilot.stop(); process.exit(0); });
    }).on('error', (e) => { log('成片下载失败：' + e.message); process.exit(1); });
  },
  onError(err) {
    log('❌ 失败：' + err.message);
    pilot.stop();
    process.exit(1);
  }
});

log('🚀 提交提示词：「' + BRIEF + '」 画幅 ' + ASPECT + '（全自动模式）');
pilot.start();
setTimeout(() => { log('演示超时（180s）'); pilot.stop(); process.exit(1); }, 180000).unref();
