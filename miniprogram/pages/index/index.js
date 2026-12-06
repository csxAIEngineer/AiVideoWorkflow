// pages/index/index.js
// 首页：一句话 brief + 画幅 → 全自动出片；最近项目列表；服务地址入口。
// 仅调用共享 utils（core 实现），不自行实现 rpc。
var rpcMod = require('../../utils/rpc.js');
var config = require('../../utils/config.js');
var format = require('../../utils/format.js');
var materialsUtil = require('../../utils/materials.js');

// 兼容两种导出形态：module.exports = rpc 函数（挂静态方法）或 { rpc, setBaseUrl, ... }
var rpc = typeof rpcMod === 'function' ? rpcMod : rpcMod.rpc;

var ASPECTS = [
  { value: '9:16', label: '9:16 竖屏' },
  { value: '16:9', label: '16:9 横屏' },
  { value: '21:9', label: '21:9 电影' }
];

// 徽标配色：按 status + phase 区分（done ≠ 有片，见 CONTRACT §3）
function badgeClass(status, phase) {
  if (status === 'done') return phase === 'done' ? 'ok' : 'ready';
  if (status === 'error') return 'err';
  if (status === 'paused') return 'pause';
  if (status === 'gate') return 'gate';
  return 'run';
}

Page({
  data: {
    brief: '',
    briefLen: 0,
    canSubmit: false,
    aspects: ASPECTS,
    aspect: '9:16',
    projects: [],
    listLoading: false,
    listFailed: false,
    // 图素材：插入 brief 光标处的 【U<n> title】 标签 + 缩略图 chips
    materials: [],
    maxMaterials: materialsUtil.MAX_MATERIALS,
    uploading: false,
    cursor: -1
  },

  onShow: function () {
    this.loadProjects();
  },

  // 最近项目：projects.list 取前 8 条；行内没有 has_video/question，
  // 判完成一律用 status==='done' && progress.phase==='done'（CONTRACT §2.2）。
  loadProjects: function () {
    var that = this;
    var seq = (this._loadSeq || 0) + 1;
    this._loadSeq = seq;
    this.setData({ listLoading: true });
    rpc('projects.list', {}).then(function (rows) {
      if (seq !== that._loadSeq) return; // 作废过期响应
      var list = (rows || []).slice(0, 8).map(function (row) {
        var progress = row.progress || {};
        var phase = progress.phase || '';
        var finished = row.status === 'done' && phase === 'done';
        var statusText = format.statusLabel(row.status);
        // done+prompts_ready 只是提示词就绪，徽标显示「待出片」避免误以为已成片
        if (row.status === 'done' && phase === 'prompts_ready') statusText = '待出片';
        return {
          id: row.id,
          title: row.title || row.brief || '未命名项目',
          statusText: statusText,
          badge: badgeClass(row.status, phase),
          stage: row.stage || '',
          time: format.timeAgo(row.updated_at || row.created_at || ''),
          finished: finished
        };
      });
      that.setData({ projects: list, listLoading: false, listFailed: false });
    }).catch(function (err) {
      if (seq !== that._loadSeq) return;
      // 401 由 rpc 层统一清会话并跳登录；页面静默置空列表即可，不弹 toast
      var failed = !(err && err.rpcKnown && err.code === 401);
      that.setData({ projects: [], listLoading: false, listFailed: failed });
    });
  },

  onBriefInput: function (e) {
    var value = e.detail.value;
    // 记忆最后光标：文件选择器夺焦后，插入标签仍落在光标处而非末尾（对齐 web 首页）。
    if (typeof e.detail.cursor === 'number') this._cursor = e.detail.cursor;
    var patch = { brief: value, briefLen: value.length };
    var can = value.trim().length > 0;
    if (can !== this.data.canSubmit) patch.canSubmit = can;
    this.setData(patch);
  },

  onBriefBlur: function (e) {
    if (e && e.detail && typeof e.detail.cursor === 'number') this._cursor = e.detail.cursor;
  },

  // 选图 → 读 base64 → 在记忆光标处插 【U<n> title】 标签 → 缩略图 chip。
  onPickImage: function () {
    var that = this;
    var room = materialsUtil.MAX_MATERIALS - this.data.materials.length;
    if (room <= 0) {
      wx.showToast({ title: '最多 ' + materialsUtil.MAX_MATERIALS + ' 张图', icon: 'none' });
      return;
    }
    wx.chooseMedia({
      count: room,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['original', 'compressed'],
      success: function (res) { that._acceptImages((res && res.tempFiles) || []); },
      fail: function () { /* 用户取消：不动作 */ }
    });
  },

  _acceptImages: function (tempFiles) {
    var that = this;
    var picked = (tempFiles || []).slice(0, materialsUtil.MAX_MATERIALS - this.data.materials.length);
    if (!picked.length) return;
    this.setData({ uploading: true });
    var fs = wx.getFileSystemManager();
    var chain = Promise.resolve();
    var oversize = 0;
    picked.forEach(function (tf) {
      chain = chain.then(function () {
        var size = Number(tf.size) || 0;
        if (size > materialsUtil.MAX_IMAGE_BYTES) { oversize += 1; return; }
        return new Promise(function (resolve) {
          fs.readFile({
            filePath: tf.tempFilePath,
            encoding: 'base64',
            success: function (r) { that._addMaterial(tf, String(r.data || '')); resolve(); },
            fail: function () { resolve(); }
          });
        });
      });
    });
    chain.then(function () {
      that.setData({ uploading: false });
      if (oversize) wx.showToast({ title: oversize + ' 张超过 8MB 已跳过', icon: 'none' });
    });
  },

  _addMaterial: function (tf, base64) {
    var filename = materialsUtil.baseName(tf.tempFilePath) || '图片';
    var list = this.data.materials.slice();
    var index = list.length + 1;
    var token = materialsUtil.materialToken(filename, index);
    var cursor = (typeof this._cursor === 'number') ? this._cursor : this.data.brief.length;
    var inserted = materialsUtil.insertAtCursor(this.data.brief, cursor, token);
    this._cursor = inserted.cursor;
    list.push({
      id: 'm' + index + '_' + Date.now(),
      filename: filename,
      token: token,
      mark: materialsUtil.materialMark(filename, index),
      url: tf.tempFilePath,
      base64: base64
    });
    this.setData({
      materials: list,
      brief: inserted.text,
      briefLen: inserted.text.length,
      cursor: inserted.cursor,
      canSubmit: inserted.text.trim().length > 0
    });
  },

  // 删除素材：清掉 brief 里对应标签并按剩余顺序重编号 U1..Un。
  onRemoveMaterial: function (e) {
    var id = e.currentTarget.dataset.id;
    var list = this.data.materials.filter(function (m) { return m.id !== id; });
    var removed = this.data.materials.filter(function (m) { return m.id === id; })[0];
    var brief = this.data.brief;
    if (removed) brief = materialsUtil.removeToken(brief, removed.token);
    brief = materialsUtil.renumberTokens(brief, list);
    this.setData({ materials: list, brief: brief, briefLen: brief.length, canSubmit: brief.trim().length > 0 });
  },

  onAspectTap: function (e) {
    var value = e.currentTarget.dataset.value;
    if (value && value !== this.data.aspect) this.setData({ aspect: value });
  },

  // 一键生成：写 globalData.pending，跳 task 页（auto=1 全自动）
  onSubmit: function () {
    var brief = this.data.brief.trim();
    if (!brief) return;
    var app = getApp();
    if (!app.globalData) app.globalData = {};
    // mode 透传：小程序默认快出（fast）。决策大脑在服务端 policy.decide，
    // 创建时把 mode 交给服务端存 project["mode"]（docs/gate-policy.md §1）。
    app.globalData.pending = {
      brief: brief,
      aspect: this.data.aspect,
      mode: 'fast',
      materials: materialsUtil.buildCreateMaterials(this.data.materials)
    };
    wx.navigateTo({ url: '/pages/task/task?auto=1' });
  },

  // 点项目：成片完成 → result；其余（含待出片/失败/进行中）→ task 继续
  onProjectTap: function (e) {
    var id = e.currentTarget.dataset.id;
    if (!id) return;
    var item = null;
    var list = this.data.projects;
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === id) { item = list[i]; break; }
    }
    if (item && item.finished) {
      wx.navigateTo({ url: '/pages/result/result?id=' + id });
    } else {
      wx.navigateTo({ url: '/pages/task/task?id=' + id + '&auto=1' });
    }
  },

  // 长按删除：showModal 确认 → projects.delete → 刷新；409 忙碌提示稍后重试
  onProjectLongPress: function (e) {
    var id = e.currentTarget.dataset.id;
    if (!id) return;
    var that = this;
    var item = null;
    var list = this.data.projects;
    for (var i = 0; i < list.length; i++) {
      if (list[i].id === id) { item = list[i]; break; }
    }
    var title = item ? item.title : '该项目';
    wx.showModal({
      title: '删除项目',
      content: '确定删除「' + title + '」？删除后不可恢复。',
      confirmText: '删除',
      confirmColor: '#E5484D',
      success: function (res) {
        if (!res.confirm) return;
        rpc('projects.delete', { id: id }).then(function () {
          wx.showToast({ title: '已删除', icon: 'success' });
          that.loadProjects();
        }).catch(function (err) {
          if (err && err.rpcKnown && err.code === 404) {
            that.loadProjects(); // 已不存在，直接刷新
            return;
          }
          wx.showToast({ title: (err && err.message) || '删除失败，请稍后重试', icon: 'none' });
        });
      }
    });
  },

  onRetryList: function () {
    this.loadProjects();
  },

  // 服务地址：editable showModal 修改 baseUrl（config 持久化 + rpc 生效）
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
        that.loadProjects();
      }
    });
  }
});