// pages/result/result.js —— 成片页
// 契约要点：tick 无 video_url；media_urls 取址，空则 projects.get 回退；
// 相对路径拼 baseUrl（去尾斜杠），绝对签名 URL 原样用、过期重取；
// require 模式下 <video> 不带 Cookie → downloadFile 带 Cookie 头播本地临时文件。
// Cookie 读取/地址拼接一律复用 rpc 层导出（cookieHeader/absoluteUrl/isBackendUrl），
// 不自实现：rpc 层持久化键是 'aivideo_cookie'（COOKIE_KEY），页面猜键会拿到空值。
var rpcMod = require('../../utils/rpc.js');
var rpc = typeof rpcMod === 'function' ? rpcMod : rpcMod.rpc;
var getBaseUrl = rpcMod.getBaseUrl;
var hasSession = rpcMod.hasSession;
var absoluteUrl = rpcMod.absoluteUrl;
var cookieHeader = rpcMod.cookieHeader;
var isBackendUrl = rpcMod.isBackendUrl;
var format = require('../../utils/format.js');

function isHttpUrl(url) {
  return /^https?:\/\//i.test(url || '');
}

function errorText(err) {
  if (!err) return '加载失败，请重试';
  if (typeof err === 'string') return err;
  return err.message || '加载失败，请重试';
}

Page({
  data: {
    id: '',
    title: '',
    brief: '',
    statusText: '',
    videoSrc: '',
    loading: true,
    downloading: false,
    empty: false,
    emptyTitle: '',
    emptyText: '',
    loadFailed: false,
    videoError: false,
    saving: false
  },

  onLoad: function (options) {
    var id = (options && options.id) || '';
    if (!id) {
      wx.showToast({ title: '缺少项目信息', icon: 'none' });
      wx.redirectTo({ url: '/pages/index/index' });
      return;
    }
    this._leaving = false;
    this._videoRetried = false;
    this._rawVideo = '';
    this._absVideo = '';
    this._absDownload = '';
    this.setData({ id: id });
    this.loadAll();
  },

  // 取成片地址 + 标题/brief 摘要
  loadAll: function () {
    var self = this;
    var id = this.data.id;
    this.setData({ loading: true, empty: false, loadFailed: false, videoError: false });

    var media = null;
    var view = null;
    var firstErr = null;

    rpc('projects.media_urls', { id: id }).then(function (res) {
      media = res || null;
    }).catch(function (err) {
      firstErr = err;
    }).then(function () {
      // projects.get 既补标题/brief，也在 media_urls 无地址时回退取 video_url
      return rpc('projects.get', { id: id }).then(function (res) {
        view = res || null;
      }).catch(function (err) {
        if (!firstErr) firstErr = err;
      });
    }).then(function () {
      if (self._leaving) return;
      if (view) {
        self.setData({
          title: view.title || 'AiVideo 成片',
          brief: view.brief || '',
          statusText: format.statusLabel(view.status)
        });
      }
      var rel = (media && media.video_url) || (view && view.video_url) || '';
      var dl = (media && media.video_download_url) || (view && view.video_download_url) || '';
      if (!rel) {
        if (!media && !view) {
          var notFound = firstErr && firstErr.rpcKnown && firstErr.code === 404;
          self.setData({
            loading: false,
            empty: true,
            loadFailed: true,
            emptyTitle: notFound ? '项目不存在' : '加载失败',
            emptyText: notFound ? '项目可能已被删除，或不属于当前账号' : errorText(firstErr)
          });
        } else {
          self.setData({
            loading: false,
            empty: true,
            emptyTitle: '还没有成片',
            emptyText: '片子可能还在制作中，回到进度页看看'
          });
        }
        return;
      }

      // 下载地址：服务端给了就用；相对路径且没给才补 ?download=1（绝对签名 URL 绝不改参数）
      if (!dl) {
        dl = isHttpUrl(rel) ? rel : rel + (rel.indexOf('?') >= 0 ? '&download=1' : '?download=1');
      }
      var base = getBaseUrl ? getBaseUrl() : '';
      self._rawVideo = rel;
      self._absVideo = absoluteUrl(base, rel);
      self._absDownload = absoluteUrl(base, dl);
      self._videoRetried = false;

      // 是否带 Cookie 下载看「地址是否指向后端主机」，不看「是否绝对地址」：
      // 同主机绝对地址在 require 模式下同样要 Cookie；只有外部签名 URL 免 Cookie。
      var needCookie = hasSession && hasSession() && isBackendUrl(base, rel);
      if (needCookie) {
        // require 模式：带 Cookie 下载到临时文件再播（兼做缓存）
        self.setData({ downloading: true });
        self.downloadWithCookie(self._absVideo).then(function (tmp) {
          if (self._leaving) return;
          self.setData({ videoSrc: tmp, loading: false, downloading: false });
        }).catch(function () {
          if (self._leaving) return;
          // 下载失败先试直连（本地开发鉴权 off 时可直接播）
          self.setData({ videoSrc: self._absVideo, loading: false, downloading: false });
        });
      } else {
        self.setData({ videoSrc: self._absVideo, loading: false });
      }
    });
  },

  downloadWithCookie: function (url) {
    return new Promise(function (resolve, reject) {
      wx.downloadFile({
        url: url,
        header: cookieHeader(),
        success: function (res) {
          if (res.statusCode === 200 && res.tempFilePath) resolve(res.tempFilePath);
          else reject(new Error('下载失败（' + res.statusCode + '）'));
        },
        fail: function (err) {
          reject(new Error((err && err.errMsg) || '下载失败'));
        }
      });
    });
  },

  // 播放失败：签名过期 → 重取 media_urls；直连失败 → 带 Cookie 下载兜底
  onVideoError: function () {
    var self = this;
    if (this.data.videoError) return;
    if (this._videoRetried) {
      this.setData({ videoError: true });
      return;
    }
    this._videoRetried = true;
    var rel = this._rawVideo;
    var base = getBaseUrl ? getBaseUrl() : '';

    // 只有外部签名 URL 才走「过期重取」；后端资源（相对/同源绝对）走带 Cookie 下载兜底。
    if (isHttpUrl(rel) && !isBackendUrl(base, rel)) {
      rpc('projects.media_urls', { id: this.data.id }).then(function (media) {
        if (self._leaving) return;
        var url = media && media.video_url;
        if (!url) throw new Error('没有可用的播放地址');
        self._rawVideo = url;
        self._absVideo = absoluteUrl(getBaseUrl ? getBaseUrl() : '', url);
        if (media.video_download_url) {
          self._absDownload = absoluteUrl(getBaseUrl ? getBaseUrl() : '', media.video_download_url);
        }
        if (hasSession && hasSession() && isBackendUrl(getBaseUrl ? getBaseUrl() : '', url)) {
          // 重取后仍是后端资源且要求鉴权：带 Cookie 下载再播
          self.downloadWithCookie(self._absVideo).then(function (tmp) {
            if (!self._leaving) self.setData({ videoSrc: tmp, videoError: false });
          }).catch(function () {
            if (!self._leaving) self.setData({ videoError: true });
          });
          return;
        }
        self.setData({ videoSrc: self._absVideo, videoError: false });
      }).catch(function () {
        if (!self._leaving) self.setData({ videoError: true });
      });
    } else if (this.data.videoSrc === this._absVideo) {
      this.downloadWithCookie(this._absVideo).then(function (tmp) {
        if (!self._leaving) self.setData({ videoSrc: tmp, videoError: false });
      }).catch(function () {
        if (!self._leaving) self.setData({ videoError: true });
      });
    } else {
      this.setData({ videoError: true });
    }
  },

  // —— 保存到相册 ——
  onSave: function () {
    var self = this;
    if (this.data.saving) return;
    var src = this.data.videoSrc;
    if (!src) {
      wx.showToast({ title: '暂无可保存的视频', icon: 'none' });
      return;
    }
    this.setData({ saving: true });
    wx.showLoading({ title: '正在保存…', mask: true });

    var finish = function () {
      wx.hideLoading();
      self.setData({ saving: false });
    };
    var save = function (filePath) {
      wx.saveVideoToPhotosAlbum({
        filePath: filePath,
        success: function () {
          finish();
          wx.showToast({ title: '已保存到相册', icon: 'success' });
        },
        fail: function (err) {
          finish();
          var msg = (err && err.errMsg) || '';
          if (/auth\s*den|authDenied|authorize|permission/i.test(msg)) {
            wx.showModal({
              title: '需要相册权限',
              content: '请在设置中允许「保存到相册」后重试',
              confirmText: '去设置',
              cancelText: '取消',
              success: function (r) {
                if (r.confirm) wx.openSetting();
              }
            });
          } else if (/cancel/i.test(msg)) {
            // 用户取消，不提示错误
          } else {
            wx.showToast({ title: '保存失败，请重试', icon: 'none' });
          }
        }
      });
    };

    if (!isHttpUrl(src)) {
      // 已缓存的本地临时文件直接保存
      save(src);
    } else {
      wx.downloadFile({
        url: this._absDownload || src,
        header: cookieHeader(),
        success: function (res) {
          if (res.statusCode === 200 && res.tempFilePath) save(res.tempFilePath);
          else {
            finish();
            wx.showToast({ title: '下载失败（' + res.statusCode + '）', icon: 'none' });
          }
        },
        fail: function () {
          finish();
          wx.showToast({ title: '下载失败，请检查网络', icon: 'none' });
        }
      });
    }
  },

  // —— 分享 ——
  onShareAppMessage: function () {
    return {
      title: (this.data.title || 'AiVideo') + ' · 一句话，自动出片',
      path: '/pages/result/result?id=' + this.data.id
    };
  },

  onAgain: function () {
    wx.redirectTo({ url: '/pages/index/index' });
  },

  // 已完成项目回看进度：带 review=1，task 页只展示快照、不再 onDone 回跳（防回弹）。
  onViewTask: function () {
    wx.navigateTo({ url: '/pages/task/task?id=' + this.data.id + '&auto=0&review=1' });
  },

  // 空态「回到进度页」：让自动驾驶继续推进
  onBackTask: function () {
    wx.navigateTo({ url: '/pages/task/task?id=' + this.data.id + '&auto=1' });
  },

  onRetryLoad: function () {
    this._videoRetried = false;
    this.loadAll();
  },

  onHide: function () {
    if (this._videoCtx) this._videoCtx.pause();
  },

  onReady: function () {
    this._videoCtx = wx.createVideoContext('film', this);
  },

  onUnload: function () {
    this._leaving = true;
  }
});