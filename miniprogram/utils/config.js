'use strict';

// 后端地址配置。默认本地 End 服务；真机预览可改为电脑局域网 IP。
// 注意：本模块顶层不访问 wx，保证 Node 可直接 require 做单测。

const DEFAULT_BASE_URL = 'http://127.0.0.1:8787';
const STORAGE_KEY = 'aivideo_base_url';

// 归一化：去尾斜杠、补协议。空值回退默认地址。
function normalizeBaseUrl(url) {
  let value = String(url == null ? '' : url).trim();
  if (!value) return DEFAULT_BASE_URL;
  value = value.replace(/\/+$/, '');
  if (!/^https?:\/\//i.test(value)) value = 'http://' + value;
  return value;
}

function loadBaseUrl() {
  try {
    if (typeof wx !== 'undefined' && wx.getStorageSync) {
      const saved = wx.getStorageSync(STORAGE_KEY);
      if (saved) return normalizeBaseUrl(saved);
    }
  } catch (e) {
    // storage 不可用时回退默认值
  }
  return DEFAULT_BASE_URL;
}

// 持久化并返回归一化后的地址。
function saveBaseUrl(url) {
  const value = normalizeBaseUrl(url);
  try {
    if (typeof wx !== 'undefined' && wx.setStorageSync) {
      wx.setStorageSync(STORAGE_KEY, value);
    }
  } catch (e) {
    // 忽略持久化失败，内存值仍生效
  }
  return value;
}

module.exports = {
  DEFAULT_BASE_URL: DEFAULT_BASE_URL,
  loadBaseUrl: loadBaseUrl,
  saveBaseUrl: saveBaseUrl,
  normalizeBaseUrl: normalizeBaseUrl
};
