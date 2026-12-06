#!/usr/bin/env node
/**
 * reyvAI 小程序 · 静态检查（QA 名下文件，零依赖）
 * 用法：在 miniprogram/ 下 `node dev/check.js`；发现问题 exit 1。
 *
 * 检查项：
 *  1) 所有 .js 跑 node --check（child_process）
 *  2) 所有 .json JSON.parse
 *  3) app.json pages 与页面四件套（js/json/wxml/wxss）存在性互相核对
 *  4) require 相对路径可解析；被 require 模块的 module.exports 含所调用名字（正则粗查）
 *  5) WXML 标签配对粗检（自闭合标签除外；wx: 属性不参与配对）
 *  6) 页面 js 引用的 util 方法名在 util 导出中存在（含共享 util API 契约核对）
 *
 * 只做静态检查，不启动任何服务、不修改任何实现文件。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const cp = require('child_process');

const ROOT = path.resolve(__dirname, '..'); // miniprogram/
const failures = [];
let passCount = 0;

function rel(file) { return path.relative(ROOT, file).split(path.sep).join('/'); }
function pass(name) { passCount += 1; console.log('PASS ' + name); }
function fail(name, detail) {
  failures.push({ name: name, detail: detail });
  console.log('FAIL ' + name + ' — ' + detail);
}
function read(file) { return fs.readFileSync(file, 'utf8'); }

/* ---------- 收集文件 ---------- */

function walk(dir, out) {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  for (let i = 0; i < entries.length; i += 1) {
    const e = entries[i];
    if (e.name === 'node_modules' || e.name === '.git') continue;
    const full = path.join(dir, e.name);
    if (e.isDirectory()) walk(full, out);
    else if (e.isFile()) out.push(full);
  }
  return out;
}

const allFiles = walk(ROOT, []);
const jsFiles = allFiles.filter(function (f) { return f.slice(-3) === '.js'; });
const jsonFiles = allFiles.filter(function (f) { return f.slice(-5) === '.json'; });
const wxmlFiles = allFiles.filter(function (f) { return f.slice(-5) === '.wxml'; });

/* ---------- 1) node --check ---------- */

(function checkSyntax() {
  let bad = 0;
  for (let i = 0; i < jsFiles.length; i += 1) {
    const f = jsFiles[i];
    const r = cp.spawnSync(process.execPath, ['--check', f], { encoding: 'utf8' });
    if (r.status !== 0) {
      bad += 1;
      fail('syntax ' + rel(f), (r.stderr || r.stdout || 'node --check 失败').trim().split('\n').slice(0, 6).join(' | '));
    }
  }
  if (!bad) pass('syntax: ' + jsFiles.length + ' 个 .js 全部通过 node --check');
})();

/* ---------- 2) JSON.parse ---------- */

(function checkJson() {
  let bad = 0;
  for (let i = 0; i < jsonFiles.length; i += 1) {
    const f = jsonFiles[i];
    try { JSON.parse(read(f)); } catch (e) {
      bad += 1;
      fail('json ' + rel(f), e.message);
    }
  }
  if (!bad) pass('json: ' + jsonFiles.length + ' 个 .json 全部可解析');
})();

/* ---------- 3) app.json pages ↔ 四件套 ---------- */

const EXTS = ['.js', '.json', '.wxml', '.wxss'];
let appPages = null;

(function checkPages() {
  const appJsonPath = path.join(ROOT, 'app.json');
  let app = null;
  try { app = JSON.parse(read(appJsonPath)); } catch (e) {
    fail('pages app.json', '无法解析：' + e.message);
    return;
  }
  appPages = Array.isArray(app.pages) ? app.pages : [];
  if (!appPages.length) fail('pages app.json', 'pages 为空');

  // 正向：每个注册页面四件套齐全
  let bad = 0;
  for (let i = 0; i < appPages.length; i += 1) {
    const p = appPages[i];
    const missing = EXTS.filter(function (ext) { return !fs.existsSync(path.join(ROOT, p + ext)); });
    if (missing.length) {
      bad += 1;
      fail('pages 四件套 ' + p, '缺少 ' + missing.join(' '));
    }
  }
  // 反向：pages/ 下实际存在的页面目录必须注册且四件套齐全
  const pagesDir = path.join(ROOT, 'pages');
  if (fs.existsSync(pagesDir)) {
    const dirs = fs.readdirSync(pagesDir, { withFileTypes: true }).filter(function (e) { return e.isDirectory(); });
    for (let i = 0; i < dirs.length; i += 1) {
      const name = dirs[i].name;
      const base = 'pages/' + name + '/' + name;
      const present = EXTS.filter(function (ext) { return fs.existsSync(path.join(ROOT, base + ext)); });
      if (!present.length) continue; // 不是页面目录
      if (appPages.indexOf(base) === -1) {
        bad += 1;
        fail('pages 注册 ' + base, '磁盘存在页面文件但未登记进 app.json pages');
      }
      const missing = EXTS.filter(function (ext) { return present.indexOf(ext) === -1; });
      if (missing.length) {
        bad += 1;
        fail('pages 四件套 ' + base, '缺少 ' + missing.join(' '));
      }
    }
  }
  if (!bad) pass('pages: app.json ' + appPages.length + ' 页与磁盘四件套互相核对一致');
})();

/* ---------- 4/6) require 解析 + 导出名字粗查 ---------- */

// 提取 module.exports 形态与名字（正则粗查，够覆盖本项目五个 util 与页面写法）
const exportCache = {};
function getExports(file) {
  if (exportCache[file]) return exportCache[file];
  const src = read(file);
  const names = {};
  let kind = 'unknown';
  const m = /module\.exports\s*=\s*/.exec(src);
  if (m) {
    const rest = src.slice(m.index + m[0].length);
    if (rest.charAt(0) === '{') {
      kind = 'object';
      // 花括号配对截出导出对象（跳过字符串，防字符串内花括号干扰）
      let depth = 0, end = -1, quote = null, esc = false;
      for (let i = 0; i < rest.length; i += 1) {
        const c = rest.charAt(i);
        if (esc) { esc = false; continue; }
        if (quote) {
          if (c === '\\') esc = true;
          else if (c === quote) quote = null;
          continue;
        }
        if (c === '"' || c === "'" || c === '`') { quote = c; continue; }
        if (c === '{') depth += 1;
        else if (c === '}') { depth -= 1; if (depth === 0) { end = i; break; } }
      }
      const block = end >= 0 ? rest.slice(0, end + 1) : rest;
      const keyRe = /^\s*([A-Za-z_$][\w$]*)\s*:/gm;
      let km;
      while ((km = keyRe.exec(block)) !== null) names[km[1]] = true;
    } else {
      kind = 'value'; // module.exports = 函数/类/标识符
    }
  }
  // 附加静态属性：module.exports.X = ...
  const attachRe = /module\.exports\.([A-Za-z_$][\w$]*)\s*=/g;
  let am;
  while ((am = attachRe.exec(src)) !== null) names[am[1]] = true;
  // exports.X = ...（排除 module.exports.X）
  const expRe = /(^|[^.\w$])exports\.([A-Za-z_$][\w$]*)\s*=/g;
  let em;
  while ((em = expRe.exec(src)) !== null) names[em[2]] = true;
  const info = { kind: kind, names: names };
  exportCache[file] = info;
  return info;
}

function resolveRequire(fromFile, spec) {
  if (spec.charAt(0) !== '.') return { bare: true };
  const base = path.resolve(path.dirname(fromFile), spec);
  const candidates = [base, base + '.js', base + '.json', path.join(base, 'index.js')];
  for (let i = 0; i < candidates.length; i += 1) {
    if (fs.existsSync(candidates[i]) && fs.statSync(candidates[i]).isFile()) return { file: candidates[i] };
  }
  return { missing: true };
}

const FUNCTION_STATICS = { call: 1, apply: 1, bind: 1, prototype: 1, constructor: 1, name: 1, length: 1 };

// 把字符串字面量与注释掩成等长空白（保留换行），避免 require 路径里的
// "config.js" 之类被误当成 alias.property 用法。正则粗查，够本项目用。
function maskLiterals(src) {
  let out = '';
  let i = 0;
  const n = src.length;
  while (i < n) {
    const c = src.charAt(i);
    const d = src.charAt(i + 1);
    if (c === '/' && d === '/') {
      while (i < n && src.charAt(i) !== '\n') { out += ' '; i += 1; }
    } else if (c === '/' && d === '*') {
      out += '  '; i += 2;
      while (i < n && !(src.charAt(i) === '*' && src.charAt(i + 1) === '/')) {
        out += src.charAt(i) === '\n' ? '\n' : ' '; i += 1;
      }
      if (i < n) { out += '  '; i += 2; }
    } else if (c === '"' || c === "'" || c === '`') {
      const q = c;
      out += ' '; i += 1;
      while (i < n) {
        if (src.charAt(i) === '\\') { out += '  '; i += 2; continue; }
        if (src.charAt(i) === q) { out += ' '; i += 1; break; }
        out += src.charAt(i) === '\n' ? '\n' : ' '; i += 1;
      }
    } else {
      out += c; i += 1;
    }
  }
  return out;
}

(function checkRequires() {
  // 页面 js + app.js + utils（utils 内部互 require 也顺带核对）
  const targets = jsFiles.filter(function (f) {
    const r = rel(f);
    return r.indexOf('pages/') === 0 || r === 'app.js' || r.indexOf('utils/') === 0;
  });
  let bad = 0;
  let resolvedCount = 0;
  let nameChecks = 0;
  for (let i = 0; i < targets.length; i += 1) {
    const f = targets[i];
    const src = read(f);
    const masked = maskLiterals(src); // 用法扫描在掩码后的源码上做

    // 所有 require 的字面量路径先做可解析性检查
    const reqRe = /require\(\s*['"]([^'"]+)['"]\s*\)/g;
    let rm;
    while ((rm = reqRe.exec(src)) !== null) {
      const spec = rm[1];
      const r = resolveRequire(f, spec);
      if (r.bare) continue; // 非相对路径（本项目应为零 npm 依赖，出现即提示）
      if (r.missing) {
        bad += 1;
        fail('require 解析 ' + rel(f), 'require("' + spec + '") 找不到目标文件');
      } else resolvedCount += 1;
    }

    // 别名形式：var X = require('...') → X.name  usage 必须在导出里
    const aliasRe = /(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*require\(\s*['"]([^'"]+)['"]\s*\)/g;
    let am;
    while ((am = aliasRe.exec(src)) !== null) {
      const alias = am[1];
      const r = resolveRequire(f, am[2]);
      if (!r.file) continue;
      const info = getExports(r.file);
      if (info.kind === 'unknown') continue; // 形态识别不了就不粗查，避免误报
      const useRe = new RegExp('\\b' + alias + '\\s*\\.\\s*([A-Za-z_$][\\w$]*)', 'g');
      let um;
      while ((um = useRe.exec(masked)) !== null) {
        const name = um[1];
        nameChecks += 1;
        if (info.names[name]) continue;
        if (info.kind === 'value' && FUNCTION_STATICS[name]) continue;
        bad += 1;
        fail('导出名字 ' + rel(f), alias + '.' + name + ' 不在 ' + rel(r.file) + ' 的 module.exports 中');
      }
    }

    // 解构形式：const { a, b: c } = require('...')
    const destRe = /(?:var|let|const)\s*\{([^}]+)\}\s*=\s*require\(\s*['"]([^'"]+)['"]\s*\)/g;
    let dm;
    while ((dm = destRe.exec(src)) !== null) {
      const r = resolveRequire(f, dm[2]);
      if (!r.file) continue;
      const info = getExports(r.file);
      if (info.kind === 'unknown') continue;
      const parts = dm[1].split(',');
      for (let j = 0; j < parts.length; j += 1) {
        const name = parts[j].split(':')[0].trim();
        if (!name) continue;
        nameChecks += 1;
        if (!info.names[name]) {
          bad += 1;
          fail('导出名字 ' + rel(f), '解构的 ' + name + ' 不在 ' + rel(r.file) + ' 的 module.exports 中');
        }
      }
    }
  }
  if (!bad) pass('require: ' + resolvedCount + ' 处相对 require 可解析；' + nameChecks + ' 处导出名字粗查通过');
})();

/* ---------- 5) WXML 标签配对粗检 ---------- */

(function checkWxml() {
  for (let i = 0; i < wxmlFiles.length; i += 1) {
    const f = wxmlFiles[i];
    // 注释替换为等长空白（保留换行，行号不漂移）
    const src = read(f).replace(/<!--[\s\S]*?-->/g, function (m) { return m.replace(/[^\n]/g, ' '); });
    // 属性段允许引号内出现 '>'（如 wx:if="{{a > 0}}"）；wx: 属性只是属性，不参与配对
    const tagRe = /<(\/?)([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*?)(\/?)>/g;
    const stack = [];
    let tm;
    let fileBad = 0;
    while ((tm = tagRe.exec(src)) !== null) {
      const closing = tm[1] === '/';
      const name = tm[2];
      const selfClose = tm[4] === '/';
      const line = src.slice(0, tm.index).split('\n').length;
      if (selfClose && !closing) continue; // 自闭合除外
      if (closing) {
        const top = stack.pop();
        if (!top) {
          fileBad += 1;
          fail('wxml 配对 ' + rel(f), 'L' + line + ' 多余的闭合标签 </' + name + '>');
        } else if (top.name !== name) {
          fileBad += 1;
          fail('wxml 配对 ' + rel(f), 'L' + line + ' </' + name + '> 与 L' + top.line + ' 未闭合的 <' + top.name + '> 不匹配');
        }
      } else {
        stack.push({ name: name, line: line });
      }
    }
    for (let j = 0; j < stack.length; j += 1) {
      fileBad += 1;
      fail('wxml 配对 ' + rel(f), 'L' + stack[j].line + ' <' + stack[j].name + '> 未闭合');
    }
  }
  const wxmlFails = failures.filter(function (x) { return x.name.indexOf('wxml 配对') === 0; }).length;
  if (!wxmlFails) pass('wxml: ' + wxmlFiles.length + ' 个 .wxml 标签配对粗检通过');
})();

/* ---------- 6) 共享 util API 契约核对 ---------- */

(function checkUtilContract() {
  const expect = {
    'utils/config.js': ['DEFAULT_BASE_URL', 'loadBaseUrl', 'saveBaseUrl'],
    'utils/rpc.js': ['rpc', 'setBaseUrl', 'getBaseUrl', 'clearSession', 'hasSession'],
    'utils/format.js': ['statusLabel', 'phaseLabel', 'timeAgo', 'clampPercent'],
    'utils/wxlogin.js': ['getWxid', 'silentLogin'],
    'utils/materials.js': ['MAX_MATERIALS', 'MAX_IMAGE_BYTES', 'materialToken', 'insertAtCursor', 'removeToken', 'renumberTokens', 'buildCreateMaterials']
  };
  let bad = 0;
  Object.keys(expect).forEach(function (r) {
    const f = path.join(ROOT, r);
    if (!fs.existsSync(f)) { bad += 1; fail('util 契约 ' + r, '文件不存在'); return; }
    const info = getExports(f);
    const missing = expect[r].filter(function (n) { return !info.names[n]; });
    if (missing.length) {
      bad += 1;
      fail('util 契约 ' + r, '导出缺少 ' + missing.join(', '));
    }
  });
  // config.DEFAULT_BASE_URL 字面值
  const cfgSrc = read(path.join(ROOT, 'utils/config.js'));
  if (!/DEFAULT_BASE_URL\s*=\s*['"]http:\/\/127\.0\.0\.1:8787['"]/.test(cfgSrc)) {
    bad += 1;
    fail('util 契约 utils/config.js', "DEFAULT_BASE_URL 应为 'http://127.0.0.1:8787'");
  }
  // Autopilot 类与七个生命周期/交互方法
  const apFile = path.join(ROOT, 'utils/autopilot.js');
  const apSrc = read(apFile);
  const apInfo = getExports(apFile);
  if (apInfo.kind !== 'value' || !/class\s+Autopilot/.test(apSrc)) {
    bad += 1;
    fail('util 契约 utils/autopilot.js', '未找到 class Autopilot 或导出形态不对');
  }
  const methods = ['start', 'stop', 'answer', 'pause', 'resume', 'retry', 'setManual'];
  const missingMethods = methods.filter(function (n) {
    return !new RegExp('^\\s*(async\\s+)?' + n + '\\s*\\([^)]*\\)\\s*\\{', 'm').test(apSrc);
  });
  if (missingMethods.length) {
    bad += 1;
    fail('util 契约 utils/autopilot.js', '缺少方法 ' + missingMethods.join(', '));
  }
  if (!bad) pass('util 契约: config/rpc/format/autopilot/wxlogin/materials 导出与共享 API 一致');
})();

/* ---------- 7) autopilot 瘦执行器契约（决策已移服务端 policy.decide） ---------- */

(function checkThinExecutor() {
  const apSrc = read(path.join(ROOT, 'utils/autopilot.js'));
  let bad = 0;
  // 决策必须走服务端 policy.decide
  if (apSrc.indexOf('policy.decide') === -1) {
    bad += 1;
    fail('瘦执行器 utils/autopilot.js', '未找到 policy.decide 调用（决策应走服务端，见 docs/gate-policy.md）');
  }
  // 硬编码停点决策矩阵应已删除（这些符号不该再出现在实现里）
  const removed = ['ADVANCE_ORDER', '_lockAnswer', 'pickAdvance', '_sendAnswer', 'durationAnswer'];
  const stillThere = removed.filter(function (n) { return apSrc.indexOf(n) !== -1; });
  if (stillThere.length) {
    bad += 1;
    fail('瘦执行器 utils/autopilot.js', '残留硬编码决策矩阵符号：' + stillThere.join(', '));
  }
  // mock 必须实现 policy.decide，且 create 接收 mode（harness 自包含联调）
  const mockSrc = read(path.join(ROOT, 'dev/mock-server.js'));
  if (mockSrc.indexOf("'policy.decide'") === -1) {
    bad += 1;
    fail('瘦执行器 dev/mock-server.js', '未实现 policy.decide 方法');
  }
  if (mockSrc.indexOf('params.mode') === -1) {
    bad += 1;
    fail('瘦执行器 dev/mock-server.js', 'create 未接收 mode 参数');
  }
  if (!bad) pass('瘦执行器: autopilot 走 policy.decide、硬编码矩阵已删、mock 实现 decide/mode');
})();

/* ---------- 8) 图素材：光标插入/重编号/创建参数 + 首页接线 ---------- */

(function checkMaterials() {
  const M = require(path.join(ROOT, 'utils/materials.js'));
  let bad = 0;
  const eq = (name, got, want) => {
    if (got !== want) { bad += 1; fail('素材 ' + name, 'got=' + JSON.stringify(got) + ' want=' + JSON.stringify(want)); }
  };
  // 标签格式与后端官方 mark 一致：【U1 title】
  eq('token', M.materialToken('窄缝收纳盒-白底图.png', 1), '【U1 窄缝收纳盒-白底图】');
  eq('title-fallback', M.materialToken('###.png', 2), '【U2 素材2】');
  // 光标插入：落在光标处而非末尾，新光标在标签后
  const ins = M.insertAtCursor('开头结尾', 2, '【U1 x】');
  eq('insert-text', ins.text, '开头【U1 x】结尾');
  eq('insert-cursor', ins.cursor, 2 + '【U1 x】'.length);
  // 光标越界夹取
  eq('insert-clamp', M.insertAtCursor('ab', 99, 'T').text, 'abT');
  eq('insert-neg', M.insertAtCursor('ab', -3, 'T').text, 'Tab');
  // 删除 + 重编号
  const mats = [
    { filename: 'a.png', token: M.materialToken('a.png', 1) },
    { filename: 'b.png', token: M.materialToken('b.png', 2) }
  ];
  let brief = '前' + mats[0].token + '中' + mats[1].token + '后';
  brief = M.removeToken(brief, mats[0].token);
  const rest = [mats[1]];
  brief = M.renumberTokens(brief, rest);
  eq('renumber', brief, '前中【U1 b】后');
  eq('renumber-token', rest[0].token, '【U1 b】');
  // 创建参数三字段
  const rec = M.buildCreateMaterials([{ filename: 'a.png', narration: ' n ', base64: 'QUJD' }])[0];
  eq('record-keys', Object.keys(rec).sort().join(','), 'data_base64,filename,narration');
  eq('record-b64', rec.data_base64, 'QUJD');
  // 首页接线：光标记忆 + 选图 + 移除 + 提交带 materials
  const idxSrc = read(path.join(ROOT, 'pages/index/index.js'));
  ['onPickImage', 'onRemoveMaterial', 'onBriefBlur', 'insertAtCursor', 'buildCreateMaterials', 'chooseMedia'].forEach((n) => {
    if (idxSrc.indexOf(n) === -1) { bad += 1; fail('素材首页接线', 'index.js 缺少 ' + n); }
  });
  const idxWxml = read(path.join(ROOT, 'pages/index/index.wxml'));
  if (idxWxml.indexOf('bindblur="onBriefBlur"') === -1 || idxWxml.indexOf('cursor="{{cursor}}"') === -1) {
    bad += 1; fail('素材首页接线', 'textarea 需 bindblur 记忆光标 + cursor 绑定');
  }
  // autopilot create 透传 materials
  const apSrc2 = read(path.join(ROOT, 'utils/autopilot.js'));
  if (apSrc2.indexOf('materials: this.materials') === -1) {
    bad += 1; fail('素材创建链路', 'autopilot create 未透传 materials');
  }
  if (!bad) pass('素材: 光标插入/重编号/创建参数 + 首页选图接线 + create 透传');
})();

/* ---------- 汇总 ---------- */

console.log('----------------------------------------');
console.log('check: ' + passCount + ' 组通过, ' + failures.length + ' 项失败');
if (failures.length) {
  console.log('失败明细:');
  for (let i = 0; i < failures.length; i += 1) {
    console.log('  [' + (i + 1) + '] ' + failures[i].name + ' — ' + failures[i].detail);
  }
  process.exit(1);
}
process.exit(0);