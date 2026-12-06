'use strict';

// 图素材纯函数工具（首页上传 + 光标插入）。对齐 web 首页与后端契约：
// - 标签文本 = 【U<n> <title>】（web materialMark/materialToken）；
//   后端 end/intake.rewrite_brief_material_tokens 会按 filename/stem/官方 mark 归一。
// - title 规则与 end/intake.material_title 一致（保留字母数字/空格/_-—/中文，≤24 字）。
// - 创建参数 materials: [{filename, narration, data_base64}]（end/server._materials_from_params）。
// 本模块顶层不访问 wx（Node 可直接 require 做测试）。

var MAX_MATERIALS = 8;
var MAX_IMAGE_BYTES = 8 * 1024 * 1024; // end/server.MAX_ASSET_IMAGE_BYTES

function baseName(name) {
  var s = String(name == null ? '' : name);
  var parts = s.split(/[\\/]/);
  return parts[parts.length - 1] || '';
}

function fileStem(name) {
  var base = baseName(name);
  var dot = base.lastIndexOf('.');
  return dot > 0 ? base.slice(0, dot) : base;
}

function isTitleChar(ch) {
  return /[0-9A-Za-z\u4e00-\u9fff]/.test(ch) || ' _-—'.indexOf(ch) >= 0;
}

function materialTitle(filename, index) {
  var stem = fileStem(filename);
  var kept = '';
  for (var i = 0; i < stem.length; i += 1) {
    if (isTitleChar(stem.charAt(i))) kept += stem.charAt(i);
  }
  var text = kept.trim().split(/\s+/).filter(Boolean).join(' ').slice(0, 24).trim();
  return text || ('素材' + index);
}

function materialMark(filename, index) {
  return 'U' + index + ' ' + materialTitle(filename, index);
}

function materialToken(filename, index) {
  return '【' + materialMark(filename, index).replace(/】/g, '') + '】';
}

// 在光标处插入 token；cursor 夹到 [0, len]；返回新文本与新光标（落在标签后）。
function insertAtCursor(text, cursor, token) {
  var s = String(text == null ? '' : text);
  var t = String(token == null ? '' : token);
  var pos = Number(cursor);
  if (!isFinite(pos)) pos = s.length;
  pos = Math.max(0, Math.min(s.length, Math.floor(pos)));
  return { text: s.slice(0, pos) + t + s.slice(pos), cursor: pos + t.length };
}

// 移除首个出现的 token（删除素材时同步清掉 brief 里的标签）。
function removeToken(text, token) {
  var s = String(text == null ? '' : text);
  var t = String(token == null ? '' : token);
  if (!t) return s;
  var at = s.indexOf(t);
  if (at < 0) return s;
  return s.slice(0, at) + s.slice(at + t.length);
}

function replaceFirst(text, from, to) {
  var s = String(text == null ? '' : text);
  var at = s.indexOf(from);
  if (at < 0) return s;
  return s.slice(0, at) + to + s.slice(at + from.length);
}

// 删除/重排后按当前顺序重编号标签（U1..Un），并同步每个素材的 token 字段。
// materials: [{filename, token, ...}]；返回重编号后的 brief。
function renumberTokens(brief, materials) {
  var s = String(brief == null ? '' : brief);
  var list = materials || [];
  for (var i = 0; i < list.length; i += 1) {
    var next = materialToken(list[i].filename, i + 1);
    if (list[i].token && list[i].token !== next) {
      s = replaceFirst(s, list[i].token, next);
    }
    list[i].token = next;
  }
  return s;
}

// 创建参数：仅保留后端需要的三字段。
function buildCreateMaterials(items) {
  return (items || []).map(function (it) {
    return {
      filename: String((it && it.filename) || ''),
      narration: String((it && it.narration) || ''),
      data_base64: String((it && it.base64) || '')
    };
  });
}

module.exports = {
  MAX_MATERIALS: MAX_MATERIALS,
  MAX_IMAGE_BYTES: MAX_IMAGE_BYTES,
  baseName: baseName,
  fileStem: fileStem,
  materialTitle: materialTitle,
  materialMark: materialMark,
  materialToken: materialToken,
  insertAtCursor: insertAtCursor,
  removeToken: removeToken,
  renumberTokens: renumberTokens,
  buildCreateMaterials: buildCreateMaterials
};
