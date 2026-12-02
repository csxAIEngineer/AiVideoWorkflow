'use strict';

// 微信身份静默登录（auth.wx_login，契约见 docs/CONTRACT.md §1.6）。
// 动线：启动 auth.me required 且未登录 / 运行期 401 跳登录页时，
// 先尝试 silentLogin()（wx.login code + 本机 wxid），成功直接进首页；
// 失败才回落账号密码表单（auth.login 兜底）。
// 要点：
// - wxid 是本机持久化的安装标识：storage key 'aivideo_wxid'，24 位小写 hex，
//   不存在则用 Math.random 拼接生成并持久化（无需 crypto）。
// - 复用 utils/rpc.js 的 rpc：成功后 Set-Cookie 由手动 cookie jar 自动解析持久化。
// - 本模块顶层不访问 wx（Node 可直接 require）。

const rpcMod = require('./rpc.js');

const WXID_KEY = 'aivideo_wxid';
const WXID_RE = /^[a-f0-9]{24}$/;

// 24 位小写 hex：Math.random 拼三段，各截 8 位（不足补齐），无需 crypto。
function randomHex24() {
  let out = '';
  while (out.length < 24) {
    out += Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, '0');
  }
  return out.slice(0, 24);
}

// 读取/生成本机 wxid（只在函数体内访问 wx；storage 异常时退回内存值）。
let memoryWxid = '';
function getWxid() {
  if (memoryWxid && WXID_RE.test(memoryWxid)) return memoryWxid;
  try {
    if (typeof wx !== 'undefined' && wx.getStorageSync) {
      const saved = String(wx.getStorageSync(WXID_KEY) || '');
      if (WXID_RE.test(saved)) {
        memoryWxid = saved;
        return memoryWxid;
      }
    }
  } catch (e) { /* storage 不可用：走生成 */ }
  memoryWxid = randomHex24();
  try {
    if (typeof wx !== 'undefined' && wx.setStorageSync) wx.setStorageSync(WXID_KEY, memoryWxid);
  } catch (e) { /* 忽略持久化失败，内存值仍生效 */ }
  return memoryWxid;
}

// wx.login Promise 化：success 且拿到 code → resolve(code)；fail/无 code → reject。
function wxLoginCode() {
  return new Promise(function (resolve, reject) {
    try {
      if (typeof wx === 'undefined' || !wx.login) {
        reject(new Error('当前环境不支持 wx.login'));
        return;
      }
      wx.login({
        success: function (res) {
          const code = res && res.code ? String(res.code) : '';
          if (code) resolve(code);
          else reject(new Error('wx.login 未返回 code'));
        },
        fail: function (err) {
          reject(new Error((err && err.errMsg) || 'wx.login 失败'));
        }
      });
    } catch (e) {
      reject(e);
    }
  });
}

// 静默登录：getWxid → wx.login 拿 code → rpc('auth.wx_login', {code, wxid})。
// resolve user（与 auth.login 同形态）；失败 reject（错误码语义见 CONTRACT §1.6：
// 503 未启用/未配置、400 wxid 非法、401 code 换取失败/停用、502 微信接口异常）。
function silentLogin() {
  const wxid = getWxid();
  return wxLoginCode().then(function (code) {
    return rpcMod.rpc('auth.wx_login', { code: code, wxid: wxid });
  });
}

module.exports = {
  getWxid: getWxid,
  silentLogin: silentLogin,
  WXID_KEY: WXID_KEY
};