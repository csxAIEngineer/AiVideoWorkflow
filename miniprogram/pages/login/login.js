// pages/login/login.js
// 登录页：仅服务端开启鉴权（require 模式）时被启动动线 / rpc 层 401 跳转过来。
// onLoad 先微信身份静默登录（auth.wx_login，CONTRACT §1.6）：成功直接 redirectTo 首页；
// 失败才展示账号密码表单兜底（auth.login）。成功后 rpc 层自动种 cookie（Set-Cookie → storage）。
var rpcMod = require('../../utils/rpc.js');
var config = require('../../utils/config.js');
var wxlogin = require('../../utils/wxlogin.js');

// 兼容两种导出形态：module.exports = rpc 函数（挂静态方法）或 { rpc, setBaseUrl, ... }
var rpc = typeof rpcMod === 'function' ? rpcMod : rpcMod.rpc;

// 与 end/auth.py 一致：USERNAME_RE = ^[a-z0-9_]{3,32}$（服务端会 strip+lower），密码 ≥10 位
var USERNAME_RE = /^[a-z0-9_]{3,32}$/;
var MIN_PASSWORD = 10;

Page({
  data: {
    autoLogging: true, // onLoad 先展示「微信身份自动登录中…」loading 态
    username: '',
    password: '',
    error: '',
    submitting: false,
    canSubmit: false
  },

  onLoad: function () {
    var that = this;
    this.setData({ autoLogging: true });
    wxlogin.silentLogin().then(function () {
      // rpc 层已解析 Set-Cookie 并持久化会话，直接进首页
      wx.redirectTo({ url: '/pages/index/index' });
    }).catch(function () {
      // 静默登录失败：隐藏 loading，展示账号密码表单兜底
      that.setData({ autoLogging: false });
    });
  },

  onUsernameInput: function (e) {
    var value = e.detail.value;
    var patch = { username: value };
    if (this.data.error) patch.error = '';
    var can = !this.data.submitting && value.trim().length > 0 && this.data.password.length > 0;
    if (can !== this.data.canSubmit) patch.canSubmit = can;
    this.setData(patch);
  },

  onPasswordInput: function (e) {
    var value = e.detail.value;
    var patch = { password: value };
    if (this.data.error) patch.error = '';
    var can = !this.data.submitting && this.data.username.trim().length > 0 && value.length > 0;
    if (can !== this.data.canSubmit) patch.canSubmit = can;
    this.setData(patch);
  },

  onLogin: function () {
    if (this.data.submitting || !this.data.canSubmit) return;
    // 服务端按 strip+lower 归一登录名，这里保持一致
    var username = this.data.username.trim().toLowerCase();
    var password = this.data.password;
    if (!USERNAME_RE.test(username)) {
      this.setData({ error: '登录名需为 3~32 位小写字母、数字或下划线' });
      return;
    }
    if (password.length < MIN_PASSWORD) {
      this.setData({ error: '密码至少 10 位' });
      return;
    }
    var that = this;
    var patch = { submitting: true, canSubmit: false };
    if (this.data.error) patch.error = '';
    this.setData(patch);
    rpc('auth.login', { username: username, password: password }).then(function () {
      // rpc 层已解析 Set-Cookie 并持久化会话；登录页内 401 不会触发跳转（已在登录页）
      wx.redirectTo({ url: '/pages/index/index' });
    }).catch(function (err) {
      var message = (err && err.message) || '登录失败，请稍后重试';
      if (err && err.rpcKnown === false) {
        message = '连接服务失败，请检查下方「服务地址」';
      }
      that.setData({ submitting: false, error: message, canSubmit: true });
    });
  },

  // 返回：登录页常由 redirectTo 进入（栈内可能只有本页），navigateBack 失败则回首页
  onBack: function () {
    wx.navigateBack({
      delta: 1,
      fail: function () {
        wx.redirectTo({ url: '/pages/index/index' });
      }
    });
  },

  // 服务地址：连错地址时自救（同首页逻辑）
  onEditBaseUrl: function () {
    var that = this;
    var current = rpcMod.getBaseUrl() || config.loadBaseUrl() || config.DEFAULT_BASE_URL;
    wx.showModal({
      title: '服务地址',
      editable: true,
      content: current,
      placeholderText: config.DEFAULT_BASE_URL,
      confirmText: '保存',
      success: function (res) {
        if (!res.confirm) return;
        var url = (res.content || '').trim().replace(/\/+$/, '');
        if (!/^https?:\/\/\S+$/.test(url)) {
          wx.showToast({ title: '地址需以 http:// 或 https:// 开头', icon: 'none' });
          return;
        }
        config.saveBaseUrl(url);
        rpcMod.setBaseUrl(url);
        wx.showToast({ title: '已保存', icon: 'success' });
        if (that.data.error) that.setData({ error: '' });
      }
    });
  }
});