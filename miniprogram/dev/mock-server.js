#!/usr/bin/env node
/**
 * reyvAI 微信小程序 · 免后端演示 / 自动化联调 mock 服务
 * =====================================================
 * 纯 Node（http 模块，零依赖），实现 End 的 JSON-RPC 子集。
 * 字段名与语义严格对照 miniprogram/docs/CONTRACT.md。
 *
 * 用法：
 *   node dev/mock-server.js                 # 默认 127.0.0.1:8790，免鉴权
 *   node dev/mock-server.js --port 8793     # 换端口
 *   node dev/mock-server.js --auth          # 开启鉴权：微信静默登录（auth.wx_login）或 demo / demo1234567
 *
 * 关键设计：
 * - 每个项目一条【确定性状态脚本】，状态在每次 projects.tick 调用时推进一步，
 *   不用真实定时器 —— harness / 自动化可以在秒级内跑完整个流程。
 * - 等待用户输入的停点（drill_wait / lock_wait / aspect_wait / gate / prompts_ready）
 *   tick 不推进，必须由 send_message / render 推动。
 * - paused 时 tick 不推进；pause/resume/reset 改变可观察状态。
 * - 成片终态是 status='done' + progress.phase='done' + has_video=true
 *   （CONTRACT §3.1：源码没有 'finished' 这个 status）。
 * - 内存存储，进程退出无残留。
 *
 * 与真实后端的已知差异（演示用，勿当契约）：
 * - 默认免鉴权时 auth.login 直接放行（真实后端未配 PostgreSQL 会 503）。
 * - auth.wx_login 为本地降级实现：不调微信 code2Session，code 非空即放行，
 *   按 wxid（24 位小写 hex）内存创建/复用用户 wx_<wxid>，Cookie 为 wxtoken_<wxid>。
 * - 成片是一段最小合法 MP4 头（ftyp+free+mdat），不可真正播放画面。
 * - 媒体地址与真实后端一致：相对路径 /media/projects/<id>/video（下载 +?download=1）。
 *
 * brief 关键词触发的演练场景（CONTRACT §3.4/§5.3 危险路径）：
 * - 「模拟失败」：进入出片阶段置 error，演练 onError/retry。
 * - 「模拟可疑」：剧本门语义 suspect，选项 [接受可疑项并继续, 根据建议修改]；
 *   普通「继续」被原门重问（200，reply 换拒绝文案，_repeat_gate 语义，非 409）。
 * - 「模拟交付门」：废止交付语义门，option_effects['*'].effect='reject'，
 *   render_recovery='projects.render'，一切 send_message 409（data.reason=delivery_review_retired）。
 * - 「模拟技术块」：gate_machine 技术停点，generation_hold='technical'，
 *   直接 render 409 technical_block；答「根据建议修改」返修后才能出片。
 * - 「模拟决策错误」：gate 停点 policy.decide 返回 error directive，演练瘦执行器 onError。
 * - 「模拟生图失败」：进入出片首个子任务时置**失败暂停**（等价
 *   end/render_loop.pause_for_failure → run_state.paused_by='failure'，
 *   status='paused'、error 仍为 null）；收到 projects.reset 后重试并推进到 has_video。
 * - 「模拟生图必败」：同上，但每次重试都失败 → 有界重试（最多 2 次）后
 *   policy.decide 返回 error directive，绝不再自动重置（避免重复计费）。
 * - 用户手动暂停走 projects.pause（等价 run_state.paused_by='user'）：
 *   policy.decide 只返回 wait_human，绝不自动 resume/reset。
 *
 * 门策略（docs/gate-policy.md）：
 * - projects.create 接收 mode（'fast'|'refine'，默认 refine，与真实服务端一致）与
 *   aspect（客户端画幅提示）；tick/get/list 视图带 mode 字段。
 * - policy.decide（需会话）按状态返回 fast directive，形态严格对照 §2；
 *   小程序 autopilot 是瘦执行器，决策全部走此方法（mock 自包含，真实表在 config/gate_policy.json）。
 *
 * 路线包（CONTRACT §2.13，P3-C）：
 * - video.packs.list（public，无需登录）返回本端可见路线的用户可见投影；过滤规则与真实后端
 *   一致——只出 status==='active' 且 clients 含本端的包（happywan-45=new、minih3-15=deprecated
 *   在 mock 里同样**不出现**，用来验过滤而不是靠删数据）。
 * - projects.create 接收 route_pack + client：不可见的包 → 400「这条路线现在不能选：X」；
 *   选定的包 id 落在视图的 progress.route_pack（与 end/server.py 同一格）。
 * - duration 一问的建议值由 ROUTE_PACK_TABLE 算出（单段上限 / 总时长预设），不再写死秒数区间；
 *   真实表在 config/route_packs.json（读端 pack_resolver，投影在 end/server.py）。
 */
'use strict';

const http = require('http');
const crypto = require('crypto');

/* ----------------------------- CLI 参数 ----------------------------- */

const argv = process.argv.slice(2);
function readOpt(name, dflt) {
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--' + name && i + 1 < argv.length) return argv[i + 1];
    if (argv[i].indexOf('--' + name + '=') === 0) return argv[i].slice(name.length + 3);
  }
  return dflt;
}
const PORT = parseInt(readOpt('port', '8790'), 10) || 8790;
const AUTH = argv.indexOf('--auth') !== -1;
const HOST = '127.0.0.1';
const BASE = 'http://' + HOST + ':' + PORT;
const COOKIE_NAME = 'aivideo_user';
const MOCK_TOKEN = 'mocktoken';
const WX_TOKEN_PREFIX = 'wxtoken_';
const WXID_RE = /^[a-f0-9]{24}$/;
const DEMO_USER = { username: 'demo', password: 'demo1234567' };
const wxUsers = new Map(); // wxid -> user 对象（auth.wx_login 内存创建/复用）

/* ----------------------------- 小工具 ----------------------------- */

function nowIso() { return new Date().toISOString(); }
function newId() { return crypto.randomBytes(6).toString('hex'); } // 12 位小写 hex
function norm(s) { return String(s == null ? '' : s).replace(/\s+/g, ' ').trim(); }
function sha1(s) { return crypto.createHash('sha1').update(String(s)).digest('hex'); }

class RpcError extends Error {
  constructor(code, message, data) {
    super(message);
    this.code = code;
    this.rpcMessage = message;
    this.data = data || null;
  }
}

function demoUserObject(username) {
  return {
    id: 1,
    username: username || DEMO_USER.username,
    role: 'user',
    status: 'active',
    must_change_password: false,
    last_login_at: nowIso(),
    prev_login_at: null,
    created_at: nowIso()
  };
}

// auth.wx_login：按 wxid 内存创建/复用微信用户（本地开发降级：不走 code2Session）。
function wxUserObject(wxid) {
  let u = wxUsers.get(wxid);
  if (!u) {
    u = {
      id: wxUsers.size + 2, // demo 用户 id=1，wx 用户从 2 起
      username: 'wx_' + wxid,
      role: 'user',
      status: 'active',
      must_change_password: false,
      last_login_at: nowIso(),
      prev_login_at: null,
      created_at: nowIso()
    };
    wxUsers.set(wxid, u);
  } else {
    u.prev_login_at = u.last_login_at;
    u.last_login_at = nowIso();
  }
  return u;
}

/* ----------------------------- 状态脚本 ----------------------------- */
/*
 * 每个项目沿 SCRIPT 前进；wait 标记的停点 tick 不推进，等用户动作。
 * create 落在 step 0；每次 tick（非停点、非 paused）step+1。
 */
const SCRIPT = [
  /* 0  */ { status: 'drilling',  phase: 'drill_think',   stage: '正在想方向',     percent: 2,   message: '正在理解你的需求…' },
  /* 1  */ { status: 'drilling',  phase: 'drill_wait',    stage: '等你回答',       percent: 5,   message: '想先确认一个方向', wait: 'drill' },
  /* 2  */ { status: 'drilling',  phase: 'lock_wait',     stage: '锁定关键参数',   percent: 8,   message: '逐项锁定关键参数', wait: 'lock' },
  /* 3  */ { status: 'drilling',  phase: 'aspect_wait',   stage: '等你选画幅',     percent: 10,  message: '最后确认画幅', wait: 'aspect' },
  /* 4  */ { status: 'writing',   phase: 'writing',       stage: '编剧正在写剧本', percent: 18,  message: '剧本创作中…', pipelineCurrent: 'script' },
  /* 5  */ { status: 'writing',   phase: 'writing',       stage: '正在写资产提示词', percent: 30, message: '资产提示词创作中…', pipelineCurrent: 'asset' },
  /* 6  */ { status: 'writing',   phase: 'writing',       stage: '正在写分镜',     percent: 42,  message: '分镜创作中…', pipelineCurrent: 'storyboard' },
  /* 7  */ { status: 'writing',   phase: 'writing',       stage: '正在写投喂稿',   percent: 54,  message: '投喂稿封装中…', pipelineCurrent: 'feed' },
  /* 8  */ { status: 'gate',      phase: 'gate_asset',    stage: '资产门',         percent: 58,  message: '机检已过，等你确认', wait: 'gate' },
  /* 9  */ { status: 'done',      phase: 'prompts_ready', stage: '提示词已就绪',   percent: 60,  message: '提示词已就绪，说「出图」或点出片', wait: 'render' },
  /* 10 */ { status: 'building',  phase: 'building',      stage: '准备出片',       percent: 62,  message: '正在装配出片任务…' },
  /* 11 */ { status: 'rendering', phase: 'images',        stage: '正在生静帧',     percent: 68,  message: '静帧生成中…' },
  /* 12 */ { status: 'rendering', phase: 'videos',        stage: '正在出镜',       percent: 76,  message: '镜头 1 出镜中…' },
  /* 13 */ { status: 'rendering', phase: 'videos',        stage: '正在出镜',       percent: 84,  message: '镜头 2 出镜中…' },
  /* 14 */ { status: 'rendering', phase: 'audio',         stage: '正在配旁白',     percent: 90,  message: '旁白配音中…' },
  /* 15 */ { status: 'rendering', phase: 'join',          stage: '正在拼接',       percent: 96,  message: '拼接成片中…' },
  /* 16 */ { status: 'done',      phase: 'done',          stage: '成片完成',       percent: 100, message: '成片已完成', final: true }
];
const STEP_BUILDING = 10;
const STEP_RENDER_START = 11;
const STEP_FINAL = SCRIPT.length - 1;

/* ---------------------------------------------------------------------------
 * 路线投影（P3-C，`video.packs.list` 的 mock 等价物）。
 *
 * 真源是 config/route_packs.json（读端 pack_resolver，服务端 end/server.py 投影）。
 * 这份 fixture **只是 mock 的自包含副本**（harness 不起 python），字段名与过滤规则
 * 与 CONTRACT §2.13 逐条对齐：
 *   - 只出 status==='active' 且 clients 含本端的包（new/deprecated/removed/base 全滤掉，
 *     所以 happywan-45 与 minih3-15 在 mock 里也看不见）；
 *   - status 非 active 的包留在表里但**不出现在列表**，用来验「过滤」而不是靠删数据；
 *   - unit_seconds=单段、total_presets=成片总时长、ref_slots=现网交付位（厂商天花板不在投影里）。
 * 改动真表时请同步这里，或在 harness 里改成打真实后端（`--base-url`）。
 * ------------------------------------------------------------------------- */
const ROUTE_PACK_TABLE = [
  { id: 'wan3-30', status: 'active', clients: ['basic', 'pro', 'mini'], tier: 'paid',
    label: '万相 3.0 · 30 秒', desc: '出片走 Wan 3.0，壳用 wan7（= 今天的默认路线）。',
    badge: '默认', price_hint: '480P 现网档',
    unit_seconds: [2, 30], smart_duration: true, total_presets: [15, 30],
    ref_slots: { image: 9, video: 5, audio: 5 },
    resolutions: ['480P', '720P', '1080P'], ratios: ['16:9', '9:16', '1:1', 'adaptive'],
    render_allowed: true, deliver_prompts_only: false },
  { id: 'seedance-prompts', status: 'active', clients: ['pro'], tier: 'paid',
    label: '即梦 Seedance · 只交付提示词', desc: 'render_allowed=false：不出片，交付投喂稿与机检报告。',
    badge: '仅提示词', price_hint: '不计费（无渲染）',
    unit_seconds: [2, 30], smart_duration: false, total_presets: [15, 30, 60],
    ref_slots: { image: 9, video: 0, audio: 0 },
    resolutions: ['720P', '1080P'], ratios: [],
    render_allowed: false, deliver_prompts_only: true },
  /* 已上架但未对终端开放（素材链路 S4 改造前不许让用户选到 50 张参考的路线）→ 列表里不出现 */
  { id: 'happywan-45', status: 'new', clients: ['basic', 'pro'], tier: 'paid',
    label: '一次成片 · 45 秒', desc: '整片一条出，最多 70 个参考素材位。',
    badge: '高速', price_hint: '720P 0.9元/秒',
    unit_seconds: [2, 45], smart_duration: true, total_presets: [30, 45, 60],
    ref_slots: { image: 20, video: 3, audio: 2 },
    resolutions: ['480P', '720P', '1080P'], ratios: ['21:9', '16:9', '9:16', '1:1', 'adaptive'],
    render_allowed: true, deliver_prompts_only: false },
  /* 已弃用：任何端都不给新立项（pro 的历史项目仍按旧锁值跑，翻译不走这张列表） */
  { id: 'minih3-15', status: 'deprecated', clients: ['pro'], tier: 'paid',
    label: 'MiniMax H3 · 15 秒（已弃用）', desc: 'OmniRef 本地档。',
    badge: '即将下线', price_hint: '本地档',
    unit_seconds: [4, 15], smart_duration: false, total_presets: [10, 15],
    ref_slots: { image: 9, video: 1, audio: 1 },
    resolutions: ['768P'], ratios: [],
    render_allowed: true, deliver_prompts_only: false }
];
const ROUTE_PACK_DEFAULT = 'wan3-30';   /* = 后端 pack_for_locks({})：数据侧 alias_of 的 "" 键 */
const ROUTE_PACK_CLIENTS = ['basic', 'pro', 'mini'];

function packVisible(row, client) {
  return row.status === 'active' && (row.clients || []).indexOf(client) >= 0;
}

function packProjection(row) {
  return {
    id: row.id, label: row.label, desc: row.desc, badge: row.badge, price_hint: row.price_hint,
    unit_seconds: row.unit_seconds.slice(), smart_duration: !!row.smart_duration,
    total_presets: row.total_presets.slice(),
    ref_slots: { image: row.ref_slots.image, video: row.ref_slots.video, audio: row.ref_slots.audio },
    resolutions: row.resolutions.slice(), ratios: row.ratios.slice(),
    render_allowed: !!row.render_allowed, deliver_prompts_only: !!row.deliver_prompts_only,
    tier: row.tier
  };
}

function routePacksFor(client) {
  const rows = [];
  ROUTE_PACK_TABLE.forEach(function (row) {
    if (packVisible(row, client)) rows.push(packProjection(row));
  });
  rows.sort(function (a, b) { return a.id < b.id ? -1 : a.id > b.id ? 1 : 0; });
  return rows;
}

function routePackRow(id) {
  const list = ROUTE_PACK_TABLE;
  for (let i = 0; i < list.length; i += 1) {
    if (list[i].id === String(id || '')) return list[i];
  }
  return null;
}

function defaultPackRow() {
  return routePackRow(ROUTE_PACK_DEFAULT) || ROUTE_PACK_TABLE[0];
}

/* 时长一问的建议值：全部由路线投影算，客户端不再写死「15~60 秒」这种区间。 */
function durationAskReply(row) {
  const unit = row.unit_seconds[1];
  const presets = (row.total_presets || []).join(' / ');
  return '成片时长要多少秒？（本路线 ' + row.label + ' 单段最多 ' + unit +
    ' 秒；预设 ' + presets + ' 秒。写超过 ' + unit + ' 秒就是多段片，会按 ⌈总时长/' + unit + '⌉ 拆）';
}

/* lock_wait 问题序列（CONTRACT §3.5 顺序的子集：track→source→aspect→duration→seam→style→combat）
   duration 的建议值取自路线投影（默认包），不是这里的常量。 */
const LOCK_QUESTIONS = [
  { id: 'track',    kind: 'single', reply: '先定赛道：这条片子属于哪一类？', options: ['① 国内剧', '② 海外剧', '③ 解说叙事', '④ 其他'] },
  { id: 'source',   kind: 'single', reply: '素材来源怎么定？', options: ['① 原创', '② 改编', '③ 对标爆款', '④ 热点速成'] },
  { id: 'aspect',   kind: 'single', reply: '成片画幅选哪个？只锁成片，不要默认竖屏。', options: ['16:9', '9:16', '21:9'] },
  { id: 'duration', kind: 'number', reply: durationAskReply(defaultPackRow()), options: [] },
  { id: 'seam',     kind: 'multi',  reply: '段与段之间怎么衔接？可多选，用「、」连接。', options: ['① 末帧定格承接', '② 换机位硬切', '③ 空镜过渡', '④ 技巧型转场'] },
  { id: 'style',    kind: 'cards',  reply: '画风按你的推荐走，还是指定一种？', options: ['按你的推荐走', '写实纪录片风', '商业广告风'], cards: [] },
  { id: 'combat',   kind: 'single', reply: '打斗强度按哪档读？R1 写实克制，R2 商业高燃，R3 玄幻大招。', options: ['R1 写实克制', 'R2 商业高燃', 'R3 玄幻大招'] }
];

const DRILL_QUESTION = {
  id: 'drill', kind: 'single',
  reply: '想先确认方向：这条片子更偏哪种？',
  options: ['① 产品种草广告', '② 品牌故事片', '③ 其他']
};
const ASPECT_OPTIONS = ['16:9', '9:16', '21:9', '其他'];
const GATE_QUESTION = {
  id: 'asset', kind: 'single',
  reply: '资产门。机检已过，没有打回项。继续才进入分镜。',
  options: ['继续', '根据建议修改'], cards: []
};

/* brief 关键词触发的门变体（替换默认资产门，SCRIPT step 8）。
   字段语义对照 CONTRACT §3.3/§3.4/§5.3 与 end/server.py answer_gate/_repeat_gate。 */
const VARIANT_GATES = {
  suspect: {
    phase: 'gate_script', stage: '剧本门', percent: 58, message: '语义审查有可疑项',
    question: { id: 'script', kind: 'single', reply: '剧本门。语义审查发现可疑项，接受可疑项才能继续。', options: ['接受可疑项并继续', '根据建议修改'], cards: [] },
    pipeline: { current: 'script', passed: true, action: 'wait', report: '', semantic_scope: 'script', semantic_status: 'suspect' },
    effects: {}, recovery: '', hold: ''
  },
  retired: {
    phase: 'gate_feed', stage: '交付门（已废止）', percent: 58, message: '交付语义审查已废止',
    question: { id: 'delivery', kind: 'single', reply: '出图前的语义审查已经取消。要生成请明确调用 projects.render。', options: ['再审一次', '接受可疑项并出片'], cards: [] },
    pipeline: { current: 'feed', passed: true, action: 'wait', report: '', semantic_scope: 'delivery', semantic_status: 'passed' },
    effects: { '*': { effect: 'reject', reason: 'delivery_review_retired', render: false, recovery: 'projects.render' } },
    recovery: 'projects.render', hold: ''
  },
  technical: {
    phase: 'gate_machine', stage: '技术校验停点', percent: 58, message: '出图前技术校验未过',
    question: { id: 'machine', kind: 'single', reply: '出图前技术校验未过，按建议返修后才能出片。', options: ['根据建议修改'], cards: [] },
    pipeline: { current: 'feed', passed: false, action: 'rewrite', report: '技术校验未过', check: 'machine', generation_hold: 'technical' },
    effects: { '根据建议修改': { effect: 'technical_rewrite', render: false } },
    recovery: 'projects.render', hold: 'technical'
  }
};

function variantOfBrief(brief) {
  if (brief.indexOf('模拟可疑') !== -1) return 'suspect';
  if (brief.indexOf('模拟交付门') !== -1) return 'retired';
  if (brief.indexOf('模拟技术块') !== -1) return 'technical';
  return '';
}

/* step 8 的门按项目变体覆写；其余步骤用默认 SCRIPT。 */
function stepSpec(p) {
  const base = SCRIPT[p.step];
  if (p.step === 8 && p.variant && VARIANT_GATES[p.variant]) {
    return Object.assign({}, base, VARIANT_GATES[p.variant], { wait: 'gate' });
  }
  return base;
}

/* 出片子任务（CONTRACT §2.3：kind ∈ image|video|join|audio|subtitles） */
const TASK_DEFS = [
  { id: '图1',  kind: 'image', title: '静帧：产品主体', duration: null, detail: 'MiniMax 生图' },
  { id: '镜1',  kind: 'video', title: '出镜：镜头 1',   duration: 5,    detail: 'MiniMax H3 出镜' },
  { id: '镜2',  kind: 'video', title: '出镜：镜头 2',   duration: 5,    detail: 'MiniMax H3 出镜' },
  { id: '旁白', kind: 'audio', title: '旁白配音',       duration: null, detail: '千问 TTS' },
  { id: '拼接', kind: 'join',  title: '拼接成片',       duration: null, detail: 'ffmpeg 拼接' }
];
const TASK_STATES = {
  10: ['pending', 'pending', 'pending', 'pending', 'pending'],
  11: ['running', 'pending', 'pending', 'pending', 'pending'],
  12: ['done', 'running', 'pending', 'pending', 'pending'],
  13: ['done', 'done', 'running', 'pending', 'pending'],
  14: ['done', 'done', 'done', 'running', 'pending'],
  15: ['done', 'done', 'done', 'done', 'running'],
  16: ['done', 'done', 'done', 'done', 'done']
};

const CREW = [
  { id: 'script', name: '编剧' },
  { id: 'asset', name: '资产' },
  { id: 'storyboard', name: '分镜' },
  { id: 'check', name: '机检' },
  { id: 'feed', name: '提示词封装' },
  { id: 'seam', name: '分镜衔接' }
];

/* ----------------------------- 内存存储 ----------------------------- */

const projects = new Map();
const loginFails = new Map(); // username -> [timestamps]（--auth 限流用）

/* 图素材（对齐 end/intake.material_title / rewrite_brief_material_tokens / server._materials_from_params） */
const MAX_MATERIAL_BYTES = 8 * 1024 * 1024;
function matBaseName(name) {
  const parts = String(name || '').split(/[\\/]/);
  return parts[parts.length - 1] || '';
}
function matStem(name) {
  const b = matBaseName(name);
  const dot = b.lastIndexOf('.');
  return dot > 0 ? b.slice(0, dot) : b;
}
function matTitle(filename, index) {
  const stem = matStem(filename);
  let kept = '';
  for (const ch of stem) {
    if (/[0-9A-Za-z\u4e00-\u9fff]/.test(ch) || ' _-—'.includes(ch)) kept += ch;
  }
  const text = kept.trim().split(/\s+/).filter(Boolean).join(' ').slice(0, 24).trim();
  return text || ('素材' + index);
}
function parseMaterials(raw) {
  if (!raw) return [];
  if (!Array.isArray(raw)) throw new RpcError(400, '内容格式不对');
  const out = [];
  raw.forEach((item, i) => {
    if (!item || typeof item !== 'object') throw new RpcError(400, '内容格式不对');
    const b64 = String(item.data_base64 || '');
    let bytes = 0;
    try { bytes = Buffer.from(b64, 'base64').length; } catch (e) { throw new RpcError(400, '图片解码失败'); }
    if (!b64 || !bytes) throw new RpcError(400, '图片解码失败');
    if (bytes > MAX_MATERIAL_BYTES) throw new RpcError(413, '图片太大');
    const filename = matBaseName(item.filename) || ('图片' + (i + 1));
    out.push({
      id: 'U' + (i + 1),
      title: matTitle(filename, i + 1),
      narration: String(item.narration || '').replace(/\s+/g, ' ').trim().slice(0, 800),
      filename: filename
    });
  });
  return out;
}
function rewriteMaterialTokens(brief, mats) {
  let text = String(brief || '');
  if (!mats.length || text.indexOf('【') === -1) return text;
  const aliases = mats.map((m) => {
    const mark = (m.id + ' ' + m.title).trim();
    const names = new Set([mark, m.id, m.title, m.filename, matStem(m.filename)]);
    return { mark, names: Array.from(names).filter(Boolean) };
  });
  return text.replace(/【([^【】]*)】/g, (whole, inner) => {
    const raw = String(inner || '').trim();
    if (!raw) return whole;
    const folded = raw.toLowerCase();
    const hits = [];
    for (const a of aliases) {
      if (raw === a.mark || a.names.some((n) => String(n).toLowerCase() === folded)) {
        if (!hits.includes(a.mark)) hits.push(a.mark);
      }
    }
    return hits.length === 1 ? '【' + hits[0] + '】' : whole;
  });
}

function createProject(params) {
  const briefRaw = norm(params.brief);
  if (!briefRaw) throw new RpcError(400, '先选一个方向');
  // 图素材：与真实后端 _materials_from_params + rewrite_brief_material_tokens 同语义。
  const mats = parseMaterials(params.materials);
  const brief = rewriteMaterialTokens(briefRaw, mats);
  // mode：项目级快出/精修（docs/gate-policy.md §1）。真实服务端默认 refine；
  // 小程序 autopilot 创建时传 fast。aspect 是客户端画幅提示，供 intake 自动答画幅。
  const mode = params.mode == null ? 'refine' : String(params.mode);
  if (mode !== 'fast' && mode !== 'refine') throw new RpcError(400, 'mode 只能是 fast 或 refine');
  const clientAspect = /^(16:9|9:16|21:9)$/.test(String(params.aspect || '')) ? String(params.aspect) : '';
  /* 路线（P3-C，CONTRACT §2.13）：只接受本端**可见**的包 id；不可见 → 400，与真实后端同形。
     空/不传 = 默认路线（后端由 pack_for_locks({}) 翻，这里是 ROUTE_PACK_DEFAULT）。 */
  const routeClient = ROUTE_PACK_CLIENTS.indexOf(String(params.client || '').toLowerCase()) >= 0
    ? String(params.client).toLowerCase() : 'basic';
  const routeWanted = norm(params.route_pack);
  const routeRow = routeWanted ? routePackRow(routeWanted) : null;
  if (routeWanted && (!routeRow || !packVisible(routeRow, routeClient))) {
    throw new RpcError(400, '这条路线现在不能选：' + routeWanted);
  }
  const routePack = routeRow ? routeRow.id : (defaultPackRow() ? defaultPackRow().id : '');
  const id = newId();
  const ts = nowIso();
  const p = {
    id: id,
    brief: brief,
    title: brief.length > 16 ? brief.slice(0, 16) + '…' : brief,
    model: 'mock-text',
    template: params.template || 'default',
    soundtrack: params.soundtrack === 'narration' ? 'narration' : 'off',
    status: 'drilling',
    stage: '正在想方向',
    error: null,
    step: 0,
    lockIndex: 0,
    aspect: '',
    messages: [{ role: 'user', content: brief }],
    events: [],
    tasks: [],
    video_file: '',
    has_video: false,
    created_at: ts,
    started_at: ts,
    updated_at: ts,
    finished_at: null,
    pausedFrom: null,
    contentVersion: 1,
    mode: mode,
    clientAspect: clientAspect,
    routePack: routePack,
    routeClient: routeClient,
    materials: mats,
    policy: { counts: {}, last_sig: '', last_rule: '', last_directive: null },
    simulateError: brief.indexOf('模拟失败') !== -1,
    simulatePolicyError: brief.indexOf('模拟决策错误') !== -1,
    /* 案例 6（5695a4053fc5）演练：单步生图/出镜上游瞬时失败。
       p.runState 是真实 <folder>/run_state.json 的内存等价物（end/render_loop.py）：
       paused_by ∈ '' | 'user' | 'failure'，current_step = 失败/暂停的那一步，
       epoch = 该步被 projects.reset 重置的次数（reset_current_step 里 +1）。 */
    simulateRenderFail: brief.indexOf('模拟生图失败') !== -1,
    simulateRenderFailAlways: brief.indexOf('模拟生图必败') !== -1,
    armRenderFail: false,
    renderFails: 0,
    renderEpoch: 0,
    runState: { paused_by: '', current_step: '', epoch: 0, paused: false, pause_reason: '' },
    errorFired: false,
    variant: variantOfBrief(brief),
    generationHold: '',
    renderRecovery: '',
    progress: {
      percent: 0, phase: '', message: '', current: '', total: 6,
      /* 立项选定的路线（真实后端同一格：end/server.py 写 progress.route_pack） */
      route_pack: routePack,
      pipeline: { current: '', passed: false, action: 'wait', report: '' },
      question: null,
      soundtrack: params.soundtrack === 'narration' ? 'narration' : 'off',
      lock_machine: 'h3',
      calls: 0
    }
  };
  projects.set(id, p);
  applyStep(p, '项目已创建，开始立项钻问');
  return p;
}

function mustGet(id) {
  const p = projects.get(String(id || ''));
  if (!p) throw new RpcError(404, '没有这个项目');
  return p;
}

function pushEvent(p, message) {
  p.events.push({ at: nowIso(), message: message });
  p.updated_at = nowIso();
}

function pushAssistant(p, content, options) {
  const msg = { role: 'assistant', content: content };
  if (options && options.length) msg.options = options.slice();
  p.messages.push(msg);
}

/* 把 SCRIPT[step]（或变体门）的快照落到项目上 */
function applyStep(p, eventMessage) {
  const s = stepSpec(p);
  p.status = s.status;
  p.stage = s.stage;
  p.error = null;
  p.progress.percent = s.percent;
  p.progress.phase = s.phase;
  p.progress.message = s.message;
  p.progress.pipeline = pipelineFor(p, s);
  p.generationHold = s.hold || '';
  p.renderRecovery = s.recovery || '';
  if (TASK_STATES[p.step]) {
    p.tasks = TASK_DEFS.map(function (d, i) {
      return { id: d.id, kind: d.kind, title: d.title, duration: d.duration, state: TASK_STATES[p.step][i], detail: d.detail };
    });
  }
  /* 停点问题写入 progress.question（drill_wait/aspect_wait/prompts_ready 不写，
     保留上一阶段残留 —— 与真实后端 remember() 行为一致，CONTRACT §2.3） */
  if (s.wait === 'lock') {
    const q = LOCK_QUESTIONS[p.lockIndex];
    p.progress.question = { id: q.id, kind: q.kind, reply: q.reply, options: q.options.slice(), cards: q.cards || [] };
    pushAssistant(p, q.reply, q.options);
  } else if (s.wait === 'drill') {
    pushAssistant(p, DRILL_QUESTION.reply, DRILL_QUESTION.options);
  } else if (s.wait === 'aspect') {
    pushAssistant(p, '最后确认画幅：16:9、9:16 还是 21:9？', ASPECT_OPTIONS);
  } else if (s.wait === 'gate') {
    const gq = s.question || GATE_QUESTION;
    p.progress.question = { id: gq.id, kind: gq.kind, reply: gq.reply, options: gq.options.slice(), cards: gq.cards || [] };
    pushAssistant(p, gq.reply, gq.options);
  } else if (s.wait === 'render') {
    pushAssistant(p, '提示词已经就绪。说「出图」或点「出片」开始生成。');
  }
  if (s.final) {
    p.has_video = true;
    p.video_file = 'film.mp4';
    p.finished_at = nowIso();
  }
  pushEvent(p, eventMessage || s.stage);
}

function pipelineFor(p, s) {
  if (s.pipeline) return Object.assign({}, s.pipeline);
  if (s.wait === 'gate') {
    return { current: 'asset', passed: true, action: 'wait', report: '', semantic_scope: '', semantic_status: '' };
  }
  if (s.phase === 'writing') {
    return { current: s.pipelineCurrent || 'script', passed: false, action: 'write', report: '' };
  }
  if (s.phase === 'prompts_ready' || s.status === 'building' || s.status === 'rendering' || s.final) {
    return { current: 'feed', passed: true, action: 'finish', report: '' };
  }
  return { current: 'recon', passed: false, action: 'wait', report: '' };
}

/* tick 推进一步：停点 / paused / error / 终态 不推进 */
function advanceOnTick(p) {
  if (p.status === 'paused' || p.status === 'error') return;
  const s = SCRIPT[p.step];
  if (s.wait) return;
  if (p.step >= STEP_FINAL) return;
  /* 案例 6 演练：进入第一个出片子任务 → 上游瞬时失败，置失败暂停（不是 error）。
     「模拟生图失败」只失败这一次，重置后即推进到 has_video；
     「模拟生图必败」每次尝试都失败，用于演练有界重试预算耗尽 → error。 */
  if (p.armRenderFail && SCRIPT[p.step + 1] && SCRIPT[p.step + 1].status === 'rendering') {
    p.armRenderFail = false;
    p.step += 1;
    pauseForRenderFailure(p, TASK_DEFS[0].id, '上游没有返回图片（no image generated）');
    return;
  }
  p.step += 1;
  /* 「模拟失败」演练：进入出片阶段时置 error */
  if (p.simulateError && !p.errorFired && SCRIPT[p.step].status === 'rendering') {
    p.errorFired = true;
    p.status = 'error';
    p.stage = '出片失败';
    p.error = '出片服务暂时不可用（mock 模拟失败）';
    p.progress.phase = 'error';
    p.progress.message = p.error;
    pushEvent(p, p.error);
    return;
  }
  applyStep(p);
}

/* ----------------------------- 视图装配 ----------------------------- */

function canReply(p) {
  const phase = p.progress.phase;
  if (p.status === 'drilling' && (phase === 'drill_wait' || phase === 'aspect_wait' || phase === 'lock_wait')) return true;
  if (p.status === 'gate' && phase.indexOf('gate_') === 0) return true;
  return promptsReady(p);
}
function promptsReady(p) { return p.status === 'done' && p.progress.phase === 'prompts_ready'; }

function activeRole(p) {
  const phase = p.progress.phase;
  if (['done', 'error', 'paused', 'building', 'rendering'].indexOf(p.status) !== -1) return '';
  if (phase === 'gate_asset') return 'asset';
  if (phase === 'gate_storyboard') return 'storyboard';
  if (phase === 'gate_machine') return 'check';
  if (phase === 'gate_feed') return 'feed';
  if (phase === 'gate_script') return 'script';
  if (phase === 'prompts_ready' || phase === 'aspect_wait') return '';
  if (p.status === 'writing' || p.status === 'drilling' || p.status === 'gate') return 'script';
  return '';
}

function progressView(p) {
  const prog = {};
  Object.keys(p.progress).forEach(function (k) { prog[k] = p.progress[k]; });
  prog.crew = CREW.map(function (c) { return { id: c.id, name: c.name }; });
  prog.active_role = activeRole(p);
  if (p.pausedFrom) prog.paused_from = p.pausedFrom.status;
  return prog;
}

function contentRevision(p) {
  return sha1([p.brief, p.aspect, p.contentVersion, p.has_video ? '1' : '0'].join('|')).slice(0, 16);
}

function optionEffects(p) {
  if (p.status === 'gate' && p.step === 8 && p.variant && VARIANT_GATES[p.variant]) {
    const src = VARIANT_GATES[p.variant].effects;
    const out = {};
    Object.keys(src).forEach(function (k) { out[k] = Object.assign({}, src[k]); });
    return out;
  }
  if (p.status === 'gate' && p.progress.phase === 'gate_asset') {
    return { '根据建议修改': { effect: 'asset_rewrite', render: false } };
  }
  return {};
}

/* tick 轻量视图（字段名严格按 CONTRACT §2.3，不含 messages/video_url） */
function tickView(p) {
  return {
    id: p.id,
    brief: p.brief,
    title: p.title,
    status: p.status,
    stage: p.stage,
    error: p.error,
    events: p.events.slice(),
    tasks: p.tasks.slice(),
    created_at: p.created_at,
    started_at: p.started_at,
    updated_at: p.updated_at,
    finished_at: p.finished_at,
    prompt_id: 'mock-prompt-' + p.id,
    video_file: p.video_file,
    has_video: p.has_video,
    has_spec: p.step >= STEP_BUILDING,
    mode: p.mode,
    model: p.model,
    model_label: 'Mock 文本模型',
    template: p.template,
    template_label: '默认模板',
    debug_llm: false,
    debug_stop: false,
    progress: progressView(p),
    can_reply: canReply(p),
    question: p.progress.question ? cloneQuestion(p.progress.question) : null,
    generation_hold: p.generationHold || '',
    render_recovery: p.renderRecovery || '',
    option_effects: optionEffects(p),
    content_revision: contentRevision(p),
    worker_state: '',
    worker_kind: '',
    worker_queue: []
  };
}

function cloneQuestion(q) {
  return { id: q.id, kind: q.kind, reply: q.reply, options: (q.options || []).slice(), cards: (q.cards || []).slice() };
}

/* public_view = tick 全部字段 + 重字段（CONTRACT §2.4） */
function publicView(p) {
  const v = tickView(p);
  const filmRel = p.has_video ? '/media/projects/' + p.id + '/video' : '';
  v.messages = p.messages.slice();
  v.script = p.step >= 5 ? '《' + p.title + '》\n\n' + p.brief + '\n\n（mock 剧本正文：开场钩子 → 产品亮点 → 行动号召。）' : '';
  v.storyboard = p.step >= 7 ? [
    { id: 'S01', title: '开场钩子', duration: 5, prompt: '产品特写，柔光' },
    { id: 'S02', title: '亮点展示', duration: 5, prompt: '使用场景，中景' }
  ] : [];
  v.image_prompts = p.step >= 6 ? ['产品主体静帧：柔光棚拍，浅色背景'] : [];
  v.assets = p.step >= 6 ? [{ id: 'A01', name: '产品主体', prompt: '柔光棚拍，浅色背景' }] : [];
  v.shots = v.storyboard.slice();
  v.has_workflow = p.step >= STEP_BUILDING;
  v.has_board = false;
  v.board_url = '';
  v.video_url = filmRel;
  v.video_download_url = filmRel ? filmRel + '?download=1' : '';
  v.images = [];
  v.clips = [];
  v.materials = (p.materials || []).map((m) => ({ id: m.id, title: m.title, narration: m.narration }));
  v.semantic = null;
  v.semantic_scope = '';
  v.semantic_status = '';
  v.delivery_semantic_review = 'retired';
  v.delivery_blocks_render = false;
  v.nodes = [];
  v.debug_files = [];
  v.debug_trace = null;
  v.traces = [];
  v.deliverables = [];
  return v;
}

/* list 行（menu_view，CONTRACT §2.2：没有 has_video/question/messages） */
function menuView(p) {
  return {
    id: p.id,
    brief: p.brief,
    title: p.title,
    status: p.status,
    stage: p.stage,
    error: p.error,
    created_at: p.created_at,
    started_at: p.started_at,
    updated_at: p.updated_at,
    finished_at: p.finished_at,
    mode: p.mode,
    debug_llm: false,
    debug_stop: false,
    progress: progressView(p),
    worker_state: '',
    worker_kind: ''
  };
}

/* ----------------------------- 动作语义 ----------------------------- */

function wantsRender(text) {
  const t = norm(text);
  if (/不出图|不出片|别出图|不要出图|先不出/.test(t)) return false;
  return /出图出片|出图|出片|生成图片|跑图/.test(t);
}

function startRender(p) {
  p.step = STEP_BUILDING;
  p.contentVersion += 1;
  // 案例 6 演练：装配完成后进入第一个渲染子任务时置失败暂停（只失败一次）。
  p.armRenderFail = p.simulateRenderFail || p.simulateRenderFailAlways;
  applyStep(p, '已触发出片，准备装配任务');
}

/* 等价 end/render_loop.RenderRun.pause_for_failure：写 run_state.paused_by='failure'
   并把项目置成 status=paused / phase=paused（不是 error 终态，视图里看不出是谁暂停的）。 */
function pauseForRenderFailure(p, stepId, reason) {
  p.renderFails += 1;
  p.pausedFrom = { status: 'rendering', phase: p.progress.phase, step: p.step };
  p.runState = {
    paused_by: 'failure', current_step: stepId, paused: true,
    epoch: p.renderEpoch, pause_reason: reason
  };
  p.status = 'paused';
  p.stage = '已暂停：出片子任务失败';
  p.error = null; // 瞬时失败停在 paused，不是 error
  p.progress.phase = 'paused';
  p.progress.message = '已暂停：' + reason;
  if (p.tasks && p.tasks.length) {
    p.tasks = p.tasks.map(function (t) {
      return t.id === stepId ? Object.assign({}, t, { state: 'error', detail: reason }) : t;
    });
  }
  pushEvent(p, '渲染失败暂停：' + stepId + '（run_state.paused_by=failure）');
}

function sendMessage(p, text) {
  const t = norm(text);
  if (!t) throw new RpcError(400, '先回答这一个问题');
  if (!canReply(p)) throw new RpcError(409, '还在想上一句，或这条片子已经开始做了');
  const phase = p.progress.phase;
  p.messages.push({ role: 'user', content: t });

  if (phase === 'drill_wait') {
    p.step = 2; // → lock_wait
    p.lockIndex = 0;
    applyStep(p, '方向已确认，开始锁定关键参数');
    return;
  }

  if (phase === 'lock_wait') {
    const q = LOCK_QUESTIONS[p.lockIndex];
    let ok = false;
    if (q.kind === 'number') {
      ok = /^\d+\s*秒?$/.test(t);
    } else if (q.kind === 'multi') {
      const parts = t.split('、').map(norm).filter(Boolean);
      ok = parts.length > 0 && parts.every(function (x) { return q.options.indexOf(x) !== -1; });
    } else {
      ok = q.options.indexOf(t) !== -1; // 只接受选项原文（空白归一精确匹配）
    }
    if (!ok) {
      /* 答错原样重问，reply 换成错误提示（locks.py 语义） */
      p.progress.question = { id: q.id, kind: q.kind, reply: '这一问要选给出的选项。' + q.reply, options: q.options.slice(), cards: q.cards || [] };
      pushAssistant(p, p.progress.question.reply, q.options);
      pushEvent(p, '锁参数回答无效，重问');
      return;
    }
    p.lockIndex += 1;
    if (p.lockIndex < LOCK_QUESTIONS.length) {
      const nq = LOCK_QUESTIONS[p.lockIndex];
      p.progress.question = { id: nq.id, kind: nq.kind, reply: nq.reply, options: nq.options.slice(), cards: nq.cards || [] };
      pushAssistant(p, nq.reply, nq.options);
      pushEvent(p, '已锁定：' + q.id);
    } else {
      p.step = 3; // → aspect_wait
      applyStep(p, '关键参数已锁定，最后确认画幅');
    }
    return;
  }

  if (phase === 'aspect_wait') {
    let m = t.match(/^(16:9|9:16|21:9)$/);
    if (!m) m = t.match(/画幅[:：]\s*(16:9|9:16|21:9)/);
    if (!m) {
      pushAssistant(p, '画幅请选 16:9、9:16 或 21:9。', ASPECT_OPTIONS);
      pushEvent(p, '画幅回答无效，重问');
      return;
    }
    p.aspect = m[1];
    p.step = 4; // → writing
    applyStep(p, '画幅已锁定 ' + p.aspect + '，开始写剧本');
    return;
  }

  if (p.status === 'gate') {
    const variant = (p.step === 8 && p.variant) ? p.variant : '';

    if (variant === 'retired') {
      /* 废止交付门：一切回答 409（end/server.py _reject_retired_delivery） */
      throw new RpcError(409,
        '出图前的语义审查已经取消。「' + t + '」不会再审，也不会出图。要生成请明确调用 projects.render。',
        { reason: 'delivery_review_retired', semantic_scope: 'delivery', render: false, recovery: 'projects.render', option: t });
    }

    if (variant === 'suspect') {
      if (t === '接受可疑项并继续' || t === '根据建议修改') {
        if (t === '根据建议修改') p.contentVersion += 1;
        p.step = 9; // → prompts_ready
        applyStep(p, t === '接受可疑项并继续' ? '已接受可疑项，提示词就绪' : '按建议返修后通过，提示词就绪');
        return;
      }
      if (t === '继续' || t === '接受' || t === '确认') {
        /* 普通继续被拒：_repeat_gate 语义 —— 200 原门重问（reply 换拒绝文案），不是 409 */
        const base = VARIANT_GATES.suspect.question;
        p.progress.question = { id: base.id, kind: base.kind, reply: '有可疑项。普通继续不能代替「接受可疑项并继续」。\n' + base.reply, options: base.options.slice(), cards: [] };
        pushAssistant(p, p.progress.question.reply, base.options);
        pushEvent(p, '普通继续被拒，原门重问');
        return;
      }
      pushAssistant(p, '这一问要选给出的选项。', VARIANT_GATES.suspect.question.options);
      pushEvent(p, '门回答无效，重问');
      return;
    }

    if (variant === 'technical') {
      if (t === '根据建议修改') {
        p.contentVersion += 1;
        p.step = 9; // 返修完成 → prompts_ready（applyStep 清 generation_hold/render_recovery）
        applyStep(p, '技术返修完成，提示词就绪');
        return;
      }
      pushAssistant(p, '这一问要选给出的选项。', VARIANT_GATES.technical.question.options);
      pushEvent(p, '门回答无效，重问');
      return;
    }

    if (t === '继续' || t === '根据建议修改') {
      if (t === '根据建议修改') p.contentVersion += 1;
      p.step = 9; // → prompts_ready
      applyStep(p, t === '继续' ? '资产门通过，提示词就绪' : '按机检建议返修后通过，提示词就绪');
      return;
    }
    pushAssistant(p, '这一问要选给出的选项。', GATE_QUESTION.options);
    pushEvent(p, '门回答无效，重问');
    return;
  }

  if (promptsReady(p)) {
    if (wantsRender(t)) {
      startRender(p);
    } else {
      pushAssistant(p, '提示词已经就绪，说「出图」即可开始出片。');
      pushEvent(p, '提示词就绪，等待出片指令');
    }
    return;
  }

  /* 其余可回复状态兜底：重问 */
  pushAssistant(p, '这一问要选给出的选项。');
}

/* ----------------------------- policy.decide（门策略 mock 解释器） -----------------------------
 * 瘦客户端把决策交给服务端：本函数按 mock 脚本状态返回 fast directive，
 * 形态严格对照 docs/gate-policy.md §2：{rule_id, note, wait_human, rpc, params, budget_left}。
 * - intake（drill/lock/aspect）自动答默认（画幅用创建时的客户端提示 clientAspect）；
 * - script 门/suspect → send_message 接受文本；gate 耗尽 → keep；retired → render；
 *   technical → 答返修一次；prompts_ready → render；其余 wait_human。
 * - 预算/去重在 decide 内维护（p.policy）：同 sig 同 rule 幂等返回同 directive 不增计数。
 * - 需会话（不在 PUBLIC_METHODS），走 mustGet 的 ownership/404 门。
 * 注意：这是演示用 mock 解释器，真实策略表在 config/gate_policy.json，由服务端解释。
 */

function policySig(p) {
  const q = p.progress.question || {};
  const pipeline = p.progress.pipeline || {};
  let sig = [
    p.status, p.progress.phase, q.id || '', (q.options || []).join(','),
    pipeline.current || '', String(pipeline.passed === true)
  ].join('|');
  // 真实解释器（end/gate_policy.py compute_sig）一致：失败暂停用 run_state 的
  // current_step + epoch 当停点指纹，重置后同一步再失败 = 新停点（预算才会耗尽）。
  if (p.status === 'paused' && p.runState && p.runState.paused_by === 'failure') {
    sig += '|render:' + p.runState.current_step + '|epoch:' + p.runState.epoch;
  }
  return sig;
}

function policyIsRejected(p, label) {
  const effects = optionEffects(p);
  const e = effects[label] || effects['*'];
  return !!(e && e.effect === 'reject');
}

function policyDuration(brief) {
  const text = String(brief || '');
  let m = text.match(/(\d+)\s*秒/);
  if (m) return Math.max(1, parseInt(m[1], 10)) + '秒';
  m = text.match(/(\d+)\s*分钟/);
  if (m) return Math.max(1, parseInt(m[1], 10)) * 60 + '秒';
  if (/半分钟/.test(text)) return '30秒';
  return '30秒';
}

function policyLockAnswer(p, q) {
  const id = q.id || '';
  const opts = q.options || [];
  if (id === 'aspect') return p.clientAspect || '16:9';
  if (id === 'duration') return policyDuration(p.brief);
  if (id === 'seam') return opts[0] || '① 末帧定格承接';
  if (id === 'style') return opts.indexOf('按你的推荐走') >= 0 ? '按你的推荐走' : (opts[0] || '');
  return opts[0] || '';
}

// 按当前状态选 fast 表行（顺序匹配，第一条命中）。
function fastRow(p) {
  const phase = p.progress.phase;
  const q = p.progress.question || {};
  const pipeline = p.progress.pipeline || {};
  if (p.simulatePolicyError && p.status === 'gate') {
    return { id: 'fast-policy-error', note: '快出：策略预算耗尽且无可用兜底（模拟硬错误）', error: true };
  }
  if (p.has_video) {
    // 真实表 fast-done：成片已就绪 → 取媒体地址交付（有片时绝不自动重置重烧）
    return { id: 'fast-done', note: '快出：成片已就绪，取媒体地址交付', rpc: 'projects.media_urls', params: {} };
  }
  if (p.status === 'paused') {
    const rs = p.runState || {};
    if (rs.paused_by === 'failure' && !p.has_video) {
      // config/gate_policy.json: fast-render-failed-retry → fast-render-failed-error
      const used = p.policy.counts['fast-render-failed-retry'] || 0;
      if (used >= 2) {
        return { id: 'fast-render-failed-error', note: '快出：同一渲染步连续失败超预算（2 次），转有界错误卡：可手动重试，不再自动重置以免重复计费', error: true };
      }
      return { id: 'fast-render-failed-retry', note: '快出：单步生图/出镜上游瞬时失败→重置当前失败步重试（有界，最多 2 次），已完成步骤不重复计费', rpc: 'projects.reset', params: {}, budget: 2 };
    }
    // 用户手动暂停（paused_by=user）：只交人工，绝不自动 resume/reset
    return { id: 'fast-unmatched-human', note: '快出：真·未知停点（含用户手动暂停）交人工，绝不自动继续或重置', wait_human: true };
  }
  if (p.status === 'drilling' && phase === 'drill_wait') {
    return { id: 'fast-intake-drill', note: '快出：立项追问按默认方向推进', rpc: 'projects.send_message', params: { text: DRILL_QUESTION.options[0] } };
  }
  if (p.status === 'drilling' && phase === 'lock_wait') {
    return { id: 'fast-intake-lock-' + (q.id || ''), note: '快出：锁参数按默认/用户画幅自动答', rpc: 'projects.send_message', params: { text: policyLockAnswer(p, q) } };
  }
  if (p.status === 'drilling' && phase === 'aspect_wait') {
    return { id: 'fast-intake-aspect', note: '快出：画幅按用户选定值自动答', rpc: 'projects.send_message', params: { text: p.clientAspect || '16:9' } };
  }
  if (p.status === 'gate') {
    if (p.renderRecovery === 'projects.render' && p.generationHold !== 'technical') {
      return { id: 'fast-retired-render', note: '快出：交付门已废止，回答无效→直接出片', rpc: 'projects.render', params: {} };
    }
    if (p.generationHold === 'technical') {
      return { id: 'fast-technical-repair', note: '快出：技术停点先答返修一次', rpc: 'projects.send_message', params: { text: '根据建议修改' }, budget: 1, fallback: 'error' };
    }
    if (p.variant === 'suspect') {
      const usedSem = p.policy.counts['fast-script-semantic-repair'] || 0;
      if (usedSem < 1) {
        p.policy.counts['fast-script-semantic-repair'] = usedSem + 1;
        return { id: 'fast-script-semantic-repair', note: '快出：语义审查不过先自动修复一次', rpc: 'projects.send_message', params: { text: '根据建议修改' } };
      }
      return { id: 'fast-script-suspect', note: '快出：第二次仍不过不再修，接受可疑项推进', rpc: 'projects.send_message', params: { text: '接受可疑项并继续' } };
    }
    if (q.id === 'script_candidate') {
      const text = pipeline.passed === true ? '采用这版剧本' : '保持原稿';
      return { id: 'fast-script-candidate', note: '快出：剧本候选按确定序推进', rpc: 'projects.send_message', params: { text: text } };
    }
    const opts = (q.options || []).filter(function (o) { return !policyIsRejected(p, o); });
    const keep = opts.indexOf('先用这一稿继续') >= 0 ? '先用这一稿继续' : null;
    const advance = opts.indexOf('继续') >= 0 ? '继续' : (opts[0] || '继续');
    return { id: 'fast-gate-advance', note: '快出：机检已过→继续推进', rpc: 'projects.send_message', params: { text: advance }, budget: 3, fallbackKeep: keep };
  }
  if (promptsReady(p)) {
    return { id: 'fast-prompts-render', note: '快出：提示词就绪→出片', rpc: 'projects.render', params: {} };
  }
  // 与真实表末行同名：fast 真·未知停点交人工（可见），绝不静默 no-op。
  return { id: 'fast-unmatched-human', note: '快出：真·未知停点交人工确认，不自动动作', wait_human: true };
}

function buildDirective(row, budgetLeft) {
  const rpc = row.rpc || null;
  const d = {
    rule_id: row.id,
    note: row.note,
    wait_human: !rpc && !row.error,
    rpc: rpc,
    params: row.params || {},
    budget_left: budgetLeft == null ? null : budgetLeft
  };
  if (row.error) { d.error = true; d.wait_human = false; }
  return d;
}

function policyDecide(p) {
  const sig = policySig(p);
  let row;
  if (p.mode !== 'fast') {
    row = { id: 'refine-human-gate', note: '精修：此停点交人工确认', wait_human: true };
  } else {
    row = fastRow(p);
  }

  // 幂等：同 sig 同 rule 重复 decide → 返回同 directive，不增计数（docs §5）。
  if (p.policy.last_sig === sig && p.policy.last_rule === row.id && p.policy.last_directive) {
    pushEvent(p, 'policy.decide：' + row.id + '（幂等）');
    return p.policy.last_directive;
  }

  let directive;
  let budgetLeft = null;
  if (row.error) {
    directive = buildDirective(row, 0);
  } else if (row.wait_human || !row.rpc) {
    directive = buildDirective(row, null);
  } else {
    const used = p.policy.counts[row.id] || 0;
    if (row.budget != null && used >= row.budget) {
      // 预算耗尽 → fallback：keep（有则接受当前稿）或 error。
      if (row.fallbackKeep) {
        directive = buildDirective({ id: row.id + '-keep', note: '快出：预算用完→接受当前稿继续', rpc: 'projects.send_message', params: { text: row.fallbackKeep } }, 0);
      } else {
        directive = buildDirective({ id: row.id + '-exhausted', note: '快出：预算用完且无兜底→硬错误', error: true }, 0);
      }
    } else {
      if (row.budget != null) {
        p.policy.counts[row.id] = used + 1;
        budgetLeft = row.budget - (used + 1);
      }
      directive = buildDirective(row, budgetLeft);
    }
  }
  p.policy.last_sig = sig;
  p.policy.last_rule = row.id;
  p.policy.last_directive = directive;
  pushEvent(p, 'policy.decide：' + row.id + (directive.rpc ? ' → ' + directive.rpc : (directive.error ? ' → error' : ' → wait_human')));
  return directive;
}

/* ----------------------------- RPC 方法表 ----------------------------- */

const PUBLIC_METHODS = { 'auth.me': 1, 'auth.login': 1, 'auth.wx_login': 1, 'auth.logout': 1, 'config.get': 1, 'video.packs.list': 1 };

function cookieToken(req) {
  const raw = req.headers.cookie || '';
  const parts = raw.split(';');
  for (let i = 0; i < parts.length; i++) {
    const kv = parts[i].trim();
    const eq = kv.indexOf('=');
    if (eq > 0 && kv.slice(0, eq).trim() === COOKIE_NAME) return kv.slice(eq + 1).trim();
  }
  return '';
}
// 会话校验：mocktoken（auth.login）或 wxtoken_<24hex>（auth.wx_login）均有效。
function hasSession(req) {
  const token = cookieToken(req);
  if (token === MOCK_TOKEN) return true;
  return token.indexOf(WX_TOKEN_PREFIX) === 0 && WXID_RE.test(token.slice(WX_TOKEN_PREFIX.length));
}

// 当前会话对应的用户：wx 会话返回该 wx 用户，否则 demo 用户；无会话返回 null。
function sessionUser(req) {
  const token = cookieToken(req);
  if (token === MOCK_TOKEN) return demoUserObject();
  if (token.indexOf(WX_TOKEN_PREFIX) === 0) {
    const wxid = token.slice(WX_TOKEN_PREFIX.length);
    if (WXID_RE.test(wxid)) return wxUsers.get(wxid) || wxUserObject(wxid);
  }
  return null;
}

const METHODS = {
  'auth.me': function (params, ctx) {
    return { user: sessionUser(ctx.req), required: AUTH };
  },

  /* 微信身份静默登录（CONTRACT §1.6）：code + wxid → user + Set-Cookie。
     mock 为本地降级实现：不校验 code 换取（非空即可），按 wxid 创建/复用用户。 */
  'auth.wx_login': function (params, ctx) {
    const wxid = String(params.wxid == null ? '' : params.wxid);
    const code = String(params.code == null ? '' : params.code).trim();
    if (!WXID_RE.test(wxid)) throw new RpcError(400, 'wxid 需为 24 位小写十六进制字符串');
    if (!code) throw new RpcError(400, '缺少微信登录 code');
    const user = wxUserObject(wxid);
    ctx.setCookie = COOKIE_NAME + '=' + WX_TOKEN_PREFIX + wxid + '; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800';
    return user;
  },

  'auth.login': function (params, ctx) {
    const username = norm(params.username);
    const password = String(params.password == null ? '' : params.password);
    if (AUTH) {
      if (!/^[a-z0-9_]{3,32}$/.test(username) || password.length < 10) {
        throw new RpcError(400, '登录名或密码格式不对');
      }
      const fails = (loginFails.get(username) || []).filter(function (t) { return Date.now() - t < 60000; });
      if (fails.length >= 5) throw new RpcError(429, '尝试次数过多');
      if (username !== DEMO_USER.username || password !== DEMO_USER.password) {
        fails.push(Date.now());
        loginFails.set(username, fails);
        throw new RpcError(401, '登录名或密码不对，或账号已停用');
      }
      loginFails.delete(username);
    }
    /* 默认免鉴权：直接放行（真实后端未配 PostgreSQL 会 503，mock 差异见文件头） */
    ctx.setCookie = COOKIE_NAME + '=' + MOCK_TOKEN + '; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800';
    return demoUserObject(username || DEMO_USER.username);
  },

  'auth.logout': function (params, ctx) {
    ctx.setCookie = COOKIE_NAME + '=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0';
    return { ok: true };
  },

  'config.get': function () {
    return {
      debug_llm: false,
      debug_trace: false,
      model: 'mock-text',
      models: [{ id: 'mock-text', label: 'Mock 文本模型' }],
      template: 'default',
      templates: [{ id: 'default', label: '默认模板' }],
      minimax_video: false
    };
  },

  /* 路线投影（CONTRACT §2.13）：与真实后端 video.packs.list 同形——
     只出 status==='active' 且 clients 含本端的包；未知端 → 400。 */
  'video.packs.list': function (params) {
    const client = String((params || {}).client || 'basic').toLowerCase();
    if (ROUTE_PACK_CLIENTS.indexOf(client) < 0) {
      throw new RpcError(400, '没有「' + client + '」这个端的路线表（可用：' + ROUTE_PACK_CLIENTS.join(' / ') + '）');
    }
    const packs = routePacksFor(client);
    let fallback = '';
    for (let i = 0; i < packs.length; i += 1) {
      if (packs[i].id === ROUTE_PACK_DEFAULT) fallback = packs[i].id;
    }
    return { client: client, default: fallback || (packs.length ? packs[0].id : ''), packs: packs };
  },

  'brief.optimize': function (params) {
    const text = norm(params.text);
    if (!text) throw new RpcError(400, '先写几句想拍什么');
    const type = params.type || 'commercial';
    if (['commercial', 'comic', 'short_drama', 'other'].indexOf(type) === -1) {
      throw new RpcError(400, '暂不支持这个视频类型：' + type);
    }
    return { text: text, type: type };
  },

  'projects.create': function (params) {
    return publicView(createProject(params));
  },

  'projects.list': function () {
    const rows = [];
    projects.forEach(function (p) { rows.push(menuView(p)); });
    rows.sort(function (a, b) { return a.created_at < b.created_at ? 1 : a.created_at > b.created_at ? -1 : 0; });
    return rows;
  },

  'projects.get': function (params) {
    return publicView(mustGet(params.id));
  },

  'projects.tick': function (params) {
    const p = mustGet(params.id);
    advanceOnTick(p);
    return tickView(p);
  },

  /* 门策略决策（docs/gate-policy.md §2）：需会话，走 mustGet 的 404/ownership 门。
     返回 directive，客户端瘦执行器据此执行 rpc / 展示问题 / 报错。 */
  'policy.decide': function (params) {
    const p = mustGet(params.id);
    return policyDecide(p);
  },

  'projects.send_message': function (params) {
    const p = mustGet(params.id);
    sendMessage(p, params.text);
    return publicView(p);
  },

  'projects.render': function (params) {
    const p = mustGet(params.id);
    /* 允许条件三选一（CONTRACT §2.6，end/server.py rpc_render） */
    const allowed = promptsReady(p) ||
      (p.status === 'drilling' && p.progress.phase === 'aspect_wait') ||
      p.renderRecovery === 'projects.render';
    if (!allowed) throw new RpcError(409, '提示词还没就绪');
    if (p.generationHold === 'technical') {
      /* 技术停点未返修：409 technical_block（CONTRACT §2.6） */
      throw new RpcError(409, '技术校验未过，先按建议返修再出片', {
        reason: 'technical_block', owner: 'check', render: false, technical: true,
        generation_hold: 'technical', recovery: 'projects.render'
      });
    }
    startRender(p);
    return publicView(p);
  },

  'projects.pause': function (params) {
    const p = mustGet(params.id);
    if (['writing', 'building', 'rendering'].indexOf(p.status) === -1) {
      throw new RpcError(409, '现在还不能暂停');
    }
    p.pausedFrom = { status: p.status, phase: p.progress.phase, step: p.step };
    p.status = 'paused';
    p.stage = '已暂停';
    p.progress.phase = 'paused';
    p.progress.message = '已暂停，可随时继续';
    // 等价 end/render_loop.mark_user_pause：paused_by='user' 绝不会被策略自动继续/重置
    p.runState = {
      paused_by: 'user', current_step: TASK_DEFS[0].id, paused: true,
      epoch: p.renderEpoch, pause_reason: '已暂停'
    };
    pushEvent(p, '用户暂停（run_state.paused_by=user）');
    return publicView(p);
  },

  'projects.resume': function (params) {
    const p = mustGet(params.id);
    if (p.status !== 'paused') throw new RpcError(409, '现在没有暂停');
    const from = p.pausedFrom || { step: p.step };
    p.pausedFrom = null;
    p.step = from.step;
    p.runState = { paused_by: '', current_step: p.runState.current_step, paused: false,
                   epoch: p.renderEpoch, pause_reason: '' };
    applyStep(p, '继续执行');
    return publicView(p);
  },

  'projects.reset': function (params) {
    const p = mustGet(params.id);
    if (['paused', 'error'].indexOf(p.status) === -1) {
      throw new RpcError(409, '只有暂停或失败的步骤可以重置');
    }
    p.pausedFrom = null;
    p.error = null;
    // 等价 end/render_loop.reset_current_step：清 paused_by、该步 epoch +1
    // （+1 让下一次同一步的失败成为新停点 sig，fast 表的预算才真的能耗尽）
    p.renderEpoch += 1;
    p.runState = { paused_by: '', current_step: TASK_DEFS[0].id, paused: false,
                   epoch: p.renderEpoch, pause_reason: '' };
    p.step = STEP_RENDER_START; // 重置当前出片步骤并重新 rendering（phase images）
    if (p.simulateRenderFailAlways) p.armRenderFail = true; // 必败演练：这次尝试仍会失败
    applyStep(p, '重置出片步骤，重新生静帧');
    return publicView(p);
  },

  'projects.delete': function (params) {
    const p = mustGet(params.id);
    if (['building', 'rendering'].indexOf(p.status) !== -1) {
      throw new RpcError(409, '项目正在停止出片，请稍后重试删除');
    }
    projects.delete(p.id);
    return { ok: true, id: p.id };
  },

  'projects.media_urls': function (params) {
    const p = mustGet(params.id);
    /* 与真实后端 _public_film_urls 一致：相对路径 /media/projects/<id>/video，下载 +?download=1 */
    const rel = p.has_video ? '/media/projects/' + p.id + '/video' : '';
    return { id: p.id, video_url: rel, video_download_url: rel ? rel + '?download=1' : '', has_video: p.has_video, clips: [] };
  }
};

/* ----------------------------- HTTP / JSON-RPC ----------------------------- */

function rpcReply(res, id, payload, setCookie) {
  const body = JSON.stringify(Object.assign({ jsonrpc: '2.0' }, payload, { id: id }));
  const headers = { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body) };
  if (setCookie) headers['Set-Cookie'] = setCookie;
  res.writeHead(200, headers); // HTTP 恒 200（CONTRACT §1.1）
  res.end(body);
}

function handleRpc(req, res) {
  const chunks = [];
  let size = 0;
  req.on('data', function (c) {
    size += c.length;
    if (size > 10 * 1024 * 1024) {
      rpcReply(res, null, { error: { code: 413, message: '内容太大' } });
      req.destroy();
      return;
    }
    chunks.push(c);
  });
  req.on('end', function () {
    const ctype = String(req.headers['content-type'] || '');
    if (ctype.indexOf('application/json') === -1) {
      rpcReply(res, null, { error: { code: 415, message: '需要 application/json' } });
      return;
    }
    let msg;
    try {
      msg = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    } catch (e) {
      rpcReply(res, null, { error: { code: -32700, message: '请求体不是合法 JSON' } });
      return;
    }
    const id = msg && Object.prototype.hasOwnProperty.call(msg, 'id') ? msg.id : undefined;
    const validId = id === null || typeof id === 'string' || typeof id === 'number';
    if (!msg || msg.jsonrpc !== '2.0' || typeof msg.method !== 'string' || !validId) {
      rpcReply(res, validId ? id : null, { error: { code: -32600, message: 'JSON-RPC 报文不完整' } });
      return;
    }
    if (msg.params != null && (typeof msg.params !== 'object' || Array.isArray(msg.params))) {
      rpcReply(res, id, { error: { code: -32602, message: 'params 必须是对象' } });
      return;
    }
    const params = msg.params || {};
    const fn = METHODS[msg.method];
    if (!fn) {
      rpcReply(res, id, { error: { code: -32601, message: '没有这个接口' } });
      return;
    }
    if (AUTH && !PUBLIC_METHODS[msg.method] && !hasSession(req)) {
      rpcReply(res, id, { error: { code: 401, message: '需要登录' } });
      return;
    }
    const ctx = { req: req, setCookie: '' };
    try {
      const result = fn(params, ctx);
      rpcReply(res, id, { result: result }, ctx.setCookie);
    } catch (e) {
      if (e instanceof RpcError) {
        const err = { code: e.code, message: e.rpcMessage };
        if (e.data) err.data = e.data;
        rpcReply(res, id, { error: err }, ctx.setCookie);
      } else {
        rpcReply(res, id, { error: { code: -32603, message: '服务端内部错误：' + e.message } });
      }
    }
  });
}

/* ----------------------------- 媒体（最小合法 MP4） ----------------------------- */

function mp4Box(type, payload) {
  const b = Buffer.alloc(8 + payload.length);
  b.writeUInt32BE(8 + payload.length, 0);
  b.write(type, 4, 'ascii');
  payload.copy(b, 8);
  return b;
}
const MP4_BYTES = Buffer.concat([
  mp4Box('ftyp', Buffer.concat([Buffer.from('isom'), (function () { const x = Buffer.alloc(4); x.writeUInt32BE(0x200, 0); return x; })(), Buffer.from('isomiso2mp41')])),
  mp4Box('free', Buffer.alloc(0)),
  mp4Box('mdat', Buffer.from('reyvAI mock film payload'))
]);

function handleMedia(req, res, id) {
  /* 守卫顺序与真实后端一致：先会话 401，再存在性 404（CONTRACT §6.3） */
  if (AUTH && !hasSession(req)) {
    res.writeHead(401, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('需要登录');
    return;
  }
  const p = projects.get(id);
  if (!p || !p.has_video) {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('没有这个项目');
    return;
  }
  /* ?download=1 → Content-Disposition: attachment（CONTRACT §6.1） */
  const disposition = /[?&]download=1/.test(String(req.url || ''))
    ? 'attachment; filename="film.mp4"' : 'inline';
  const range = String(req.headers.range || '');
  const m = range.match(/^bytes=(\d*)-(\d*)$/);
  if (m && (m[1] || m[2])) {
    let start = m[1] ? parseInt(m[1], 10) : 0;
    let end = m[2] ? parseInt(m[2], 10) : MP4_BYTES.length - 1;
    if (!m[1]) { start = Math.max(0, MP4_BYTES.length - end); end = MP4_BYTES.length - 1; } // suffix range
    if (start >= MP4_BYTES.length || end < start) {
      res.writeHead(416, { 'Content-Range': 'bytes */' + MP4_BYTES.length });
      res.end();
      return;
    }
    end = Math.min(end, MP4_BYTES.length - 1);
    const slice = MP4_BYTES.slice(start, end + 1);
    res.writeHead(206, {
      'Content-Type': 'video/mp4',
      'Accept-Ranges': 'bytes',
      'Content-Disposition': disposition,
      'Content-Range': 'bytes ' + start + '-' + end + '/' + MP4_BYTES.length,
      'Content-Length': slice.length
    });
    res.end(slice);
    return;
  }
  res.writeHead(200, {
    'Content-Type': 'video/mp4',
    'Accept-Ranges': 'bytes',
    'Content-Disposition': disposition,
    'Content-Length': MP4_BYTES.length
  });
  res.end(MP4_BYTES);
}

/* ----------------------------- 启动 ----------------------------- */

const server = http.createServer(function (req, res) {
  let pathname;
  try {
    pathname = new URL(req.url, BASE).pathname;
  } catch (e) {
    res.writeHead(400); res.end(); return;
  }
  if (req.method === 'POST' && pathname === '/rpc') { handleRpc(req, res); return; }
  /* 规范地址 /media/projects/<id>/video（CONTRACT §6.1）；兼容旧演示地址 film.mp4 */
  const mediaMatch = pathname.match(/^\/media\/projects\/([0-9a-f]{12})\/(?:video|film\.mp4)$/);
  if (req.method === 'GET' && mediaMatch) { handleMedia(req, res, mediaMatch[1]); return; }
  res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end('not found');
});

server.on('error', function (e) {
  if (e && e.code === 'EADDRINUSE') {
    console.error('[mock-server] 端口 ' + PORT + ' 已被占用：换一个端口，如 node dev/mock-server.js --port 8795');
  } else {
    console.error('[mock-server] 启动失败：' + (e && e.message));
  }
  process.exit(1);
});

server.listen(PORT, HOST, function () {
  console.log('[mock-server] reyvAI mock RPC 已启动：' + BASE + '/rpc');
  console.log('[mock-server] 鉴权：' + (AUTH
    ? '开启（微信静默登录 auth.wx_login → Cookie ' + COOKIE_NAME + '=' + WX_TOKEN_PREFIX + '<wxid>；账号密码兜底 demo / demo1234567 → ' + MOCK_TOKEN + '）'
    : '关闭（免登录直接可用）'));
  console.log('[mock-server] 状态脚本按 projects.tick 逐次推进，无真实定时器；内存存储，退出无残留。');
});

process.on('SIGINT', function () { server.close(function () { process.exit(0); }); });
process.on('SIGTERM', function () { server.close(function () { process.exit(0); }); });
