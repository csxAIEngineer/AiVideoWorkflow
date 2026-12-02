'use strict';

// JSON-RPC 2.0 客户端（POST {baseUrl}/rpc）。
// 契约见 miniprogram/docs/CONTRACT.md §1。
// 要点：
// - id 自增；Content-Type 必须 application/json；20s 超时强制失败。
// - 网络失败/超时/非 JSON → Error{code:0, rpcKnown:false}；
//   服务端 error → Error{code, message, data, rpcKnown:true}。
// - 只有 rpcKnown && code===401 才清会话并跳登录（当前已在登录页则不跳）。
// - wx.request 不自动管理 Cookie：手动 jar，只取 aivideo_user，
//   Set-Cookie 大小写不敏感解析，持久化到 storage key 'aivideo_cookie'。
// - rpc 层不弹 toast，错误文案交给页面。
// - 本模块顶层不访问 wx（Node 可直接 require）。

const config = require('./config.js');

const USER_COOKIE = 'aivideo_user';
const COOKIE_KEY = 'aivideo_cookie';
const RPC_TIMEOUT_MS = 20000;
const LOGIN_PAGE = '/pages/login/login';

let serial = 0;
let baseUrl = null; // 懒加载，避免顶层访问 wx
let cookieToken = null;
let cookieLoaded = false;

/* ---------- storage 安全封装（只在函数体内用 wx） ---------- */

function storageGet(key) {
  try {
    if (typeof wx !== 'undefined' && wx.getStorageSync) return wx.getStorageSync(key);
  } catch (e) {}
  return '';
}

function storageSet(key, value) {
  try {
    if (typeof wx !== 'undefined' && wx.setStorageSync) wx.setStorageSync(key, value);
  } catch (e) {}
}

function storageRemove(key) {
  try {
    if (typeof wx !== 'undefined' && wx.removeStorageSync) wx.removeStorageSync(key);
  } catch (e) {}
}

/* ---------- 会话（手动 cookie jar） ---------- */

function readCookie() {
  if (!cookieLoaded) {
    const saved = storageGet(COOKIE_KEY);
    cookieToken = saved ? String(saved) : null;
    cookieLoaded = true;
  }
  return cookieToken || '';
}

function writeCookie(token) {
  cookieLoaded = true;
  cookieToken = token ? String(token) : null;
  if (token) storageSet(COOKIE_KEY, cookieToken);
  else storageRemove(COOKIE_KEY);
}

function clearSession() {
  writeCookie('');
}

function hasSession() {
  return !!readCookie();
}

// 从响应头里大小写不敏感地收集 Set-Cookie（多条可能被逗号合并）。
function headerSetCookie(header) {
  if (!header || typeof header !== 'object') return '';
  const keys = Object.keys(header);
  const parts = [];
  for (let i = 0; i < keys.length; i += 1) {
    if (keys[i].toLowerCase() === 'set-cookie') {
      const value = header[keys[i]];
      if (Array.isArray(value)) parts.push(value.join(','));
      else if (value != null) parts.push(String(value));
    }
  }
  return parts.join(',');
}

// 只解析 aivideo_user：取最后一次出现（后发的 Set-Cookie 覆盖先发的）。
// 空值或 Max-Age=0 → 删除会话。
function applySetCookie(raw) {
  const text = String(raw || '');
  if (!text) return;
  const re = /(?:^|[,;\s])aivideo_user=([^;,]*)/gi;
  let match = null;
  let last = null;
  while ((match = re.exec(text)) !== null) last = match;
  if (!last) return;
  let value = String(last[1] || '').trim();
  if (value.length >= 2 && value.charAt(0) === '"' && value.charAt(value.length - 1) === '"') {
    value = value.slice(1, -1);
  }
  // 截出本条 cookie 的属性段，避免误读下一条 cookie 的 Max-Age。
  const rest = text.slice(last.index + last[0].length);
  const cut = rest.search(/,\s*[A-Za-z0-9_-]+=/);
  const segment = last[0] + (cut >= 0 ? rest.slice(0, cut) : rest);
  const expired = !value || /max-age\s*=\s*0\b/i.test(segment);
  writeCookie(expired ? '' : value);
}

/* ---------- baseUrl ---------- */

function getBaseUrl() {
  if (baseUrl === null) baseUrl = config.loadBaseUrl();
  return baseUrl;
}

function setBaseUrl(url) {
  baseUrl = config.saveBaseUrl(url);
  return baseUrl;
}

/* ---------- 媒体地址（纯函数，便于 Node 测试） ---------- */

// 相对路径拼 baseUrl（去尾斜杠）；绝对 http(s) 签名地址原样返回，勿改查询参数。
function absoluteUrl(base, url) {
  const u = String(url == null ? '' : url);
  if (!u) return '';
  if (/^https?:\/\//i.test(u)) return u;
  const b = String(base == null ? '' : base).replace(/\/+$/, '');
  return b + (u.charAt(0) === '/' ? u : '/' + u);
}

function mediaUrl(url) {
  return absoluteUrl(getBaseUrl(), url);
}

// 媒体地址是否指向后端主机（决定 downloadFile 是否需要带 Cookie）：
// 相对路径一律是后端资源；绝对地址与 baseUrl 同源也是后端资源（require 模式要带 Cookie）；
// 只有外部对象存储签名 URL（异源绝对地址）才免 Cookie。纯函数，Node 可测。
function isBackendUrl(base, url) {
  const u = String(url == null ? '' : url);
  if (!u) return false;
  if (!/^https?:\/\//i.test(u)) return true;
  const bo = urlOrigin(base);
  const uo = urlOrigin(u);
  return !!bo && bo === uo;
}

function urlOrigin(url) {
  const m = String(url == null ? '' : url).match(/^(https?:\/\/[^/]+)/i);
  return m ? m[1].toLowerCase() : '';
}

// require 模式下 wx.downloadFile 需要手动带 Cookie 头。
function cookieHeader() {
  const token = readCookie();
  const header = {};
  if (token) header.Cookie = USER_COOKIE + '=' + token;
  return header;
}

/* ---------- 错误与登录跳转 ---------- */

function networkError(message, timedOut) {
  const err = new Error(message || '连接中断');
  err.code = 0;
  err.data = null;
  err.rpcKnown = false;
  err.rpcTimeout = !!timedOut;
  return err;
}

function redirectLogin() {
  try {
    if (typeof wx === 'undefined' || !wx.redirectTo) return;
    const pages = typeof getCurrentPages === 'function' ? getCurrentPages() : [];
    const current = pages && pages.length ? pages[pages.length - 1] : null;
    const route = (current && current.route) || '';
    if (route === 'pages/login/login') return; // 已在登录页，避免循环
    wx.redirectTo({ url: LOGIN_PAGE });
  } catch (e) {}
}

/* ---------- rpc ---------- */

function rpc(method, params) {
  return new Promise(function (resolve, reject) {
    serial += 1;
    const id = serial;
    const header = { 'Content-Type': 'application/json' };
    const token = readCookie();
    if (token) header.Cookie = USER_COOKIE + '=' + token;

    let settled = false;
    let requestTask = null;
    // 双保险：wx.request timeout + 本地定时器，挂起请求强制失败，
    // 避免调用方（autopilot busy 标志）永久卡死。
    const timer = setTimeout(function () {
      if (settled) return;
      settled = true;
      if (requestTask && typeof requestTask.abort === 'function') {
        try { requestTask.abort(); } catch (e) {}
      }
      reject(networkError('连接中断：请求超时', true));
    }, RPC_TIMEOUT_MS);

    try {
      requestTask = wx.request({
        url: getBaseUrl() + '/rpc',
        method: 'POST',
        timeout: RPC_TIMEOUT_MS,
        header: header,
        data: { jsonrpc: '2.0', method: method, params: params || {}, id: id },
        success: function (res) {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          try { applySetCookie(headerSetCookie(res && res.header)); } catch (e) {}
          let body = res ? res.data : null;
          if (typeof body === 'string') {
            try { body = JSON.parse(body); } catch (e) { body = null; }
          }
          if (!body || typeof body !== 'object') {
            reject(networkError('连接中断：响应不是合法 JSON', false));
            return;
          }
          if (body.error) {
            const rpcError = body.error;
            const err = new Error(rpcError.message || '没有完成');
            err.code = typeof rpcError.code === 'number' ? rpcError.code : 0;
            err.data = rpcError.data != null ? rpcError.data : null;
            err.rpcKnown = true;
            if (err.code === 401) {
              clearSession();
              redirectLogin();
            }
            reject(err);
            return;
          }
          resolve(body.result);
        },
        fail: function () {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          reject(networkError('连接中断', false));
        }
      });
    } catch (e) {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(networkError('连接中断', false));
      }
    }
  });
}

module.exports = {
  rpc: rpc,
  setBaseUrl: setBaseUrl,
  getBaseUrl: getBaseUrl,
  clearSession: clearSession,
  hasSession: hasSession,
  // 供 result 页拼媒体地址 / downloadFile 带 Cookie 使用（见 CONTRACT §6）。
  absoluteUrl: absoluteUrl,
  mediaUrl: mediaUrl,
  isBackendUrl: isBackendUrl,
  cookieHeader: cookieHeader,
  USER_COOKIE: USER_COOKIE
};
