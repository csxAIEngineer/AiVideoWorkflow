"use strict";

// Pro 节点图画布（front/canvas-graph.js）—— docs/basic-pro-ux.md §3 P0。
//
// 渲染/交互引擎：干净室自研的纯 DOM + SVG + vanilla JS 无限画布（零构建、无框架）。
// 参考 TangNPC/infinite-canvas 的 docs/canvas-node-manual.md + canvas-shortcuts.md 与截图
// 作为行为/视觉规格；不复制其 AGPL-3.0 + Next/React 源码。
//
// 结构：视口层 #canvas-wrap（overflow:hidden，只在这一层裁剪）内是内容层 #canvas
// （transform translate+scale、overflow:visible 不裁内容），里面放绝对定位 DOM 节点卡
// （#canvas-nodes）、SVG 贝塞尔连线（#canvas-edges）与分组包围框（#canvas-groups）。
// 检查器 #canvas-inspector、小地图、缩放面板、工具栏都钉在视口层，不随画布平移缩放。
//
// 单一渲染所有者：Pro（refine）项目由本画布独占 #canvas-nodes / #canvas-edges；
// Basic（fast）项目仍由 app.js 渲染 .wf-node（graphActive() 为 false，本画布隐藏控件让位）。
//
// 诚实口径（docs/canvas-model.md §6/§7 + docs/basic-pro-ux.md §3.2）：
//   - seed_from_spec 今天只物化 script / asset / shot 三类节点，画布只渲染这三类真实节点；
//   - 只有 script → asset、script → shot 是「真的」派生实边，画布只连这两条实边；
//   - brief / scene / image / clip / join / film 是尚未物化的 kind，画布上不画占位节点、
//     也不画假五段链。它们的布局/派生逻辑仍以纯函数保留（buildGraphModel / layoutGraph /
//     deriveEdges），供 tests 继续验证。
//
// 逻辑与视图分离：顶部纯函数不碰 DOM，供 tests/test_canvas_graph.js 直接测；视图层只在
// configure / sync / load / render / select / fit / locate 等被调用时访问 DOM。
// 加载脚本本身无 DOM 副作用，可在 node vm 里加载（风格同 front/fast-driver.js）。
//
// 视图层 CRUD 语义（lead 补充）：节点是后端 spec 的投影，复制/粘贴/删除/新增只改视图层
// （本地 overlay，存 localStorage），绝不改后端 spec。删除=隐藏，可用「恢复节点/重置布局」
// 找回；粘贴产生本地标注节点。撤销/重做覆盖节点位置/尺寸/隐藏/本地标注 + 连线 + 视口，不入库。
// 双击文本 inline 编辑 → 提交走 canvas.patch（真实后端写）。
//
// 依赖注入（configure，与 fast-driver 同风格）：
//   rpc              现有 front/rpc.js 的 rpc，签名 (method, params) → Promise
//   getProject()     返回当前项目（用于读 project.images / project.clips 匹配真实媒体）
//   onAuthError(e)   401 跳登录，返回 true 表示已处理
//   onSaved(id)      patch/revert 成功后回调（触发主视图刷新）
//   onSelect(id)     选中节点后回调（把选中节点交给右侧检查器）

var CanvasGraph = (function () {

  // ---------- 常量与纯函数（可测，无 DOM 副作用） ----------

  const KIND_LABELS = {
    brief: "需求",
    script: "剧本",
    scene: "场景",
    shot: "镜头",
    asset: "资产",
    image: "图片",
    clip: "出镜",
    join: "拼接",
    film: "成片",
    storyboard: "分镜",
    feed: "投喂",
  };

  const DIRTY_LABELS = {
    brief: "需求",
    script: "剧本",
    scene: "场景",
    shot: "镜头",
    asset: "资产",
    image: "图片",
    clip: "出镜",
    join: "拼接",
    storyboard: "分镜",
    feed: "投喂",
  };

  // seed_from_spec 今天会物化的三种 kind（docs/canvas-model.md §4）。
  const MATERIALIZED_KINDS = ["script", "asset", "shot"];

  // 尚未物化、以虚线占位呈现的 kind（含「成片」虚拟 sink）。storyboard/feed 是
  // 阶段名不是节点 kind，不在此列、也不画成节点。
  const PLACEHOLDER_KINDS = ["brief", "scene", "image", "clip", "join", "film"];

  // 今天唯一的两条真实派生边（docs/canvas-model.md §4、docs/basic-pro-ux.md §3.2）。
  const SOLID_PAIRS = {
    "script>asset": true,
    "script>shot": true,
  };

  // 节点图布局：真实节点与占位节点分列，避免混堆。
  //   col0 = 剧本（居中）   col1 = 资产组 / 镜头组（上下分区）   col2 = 未来管线占位（单链）
  const COL_X = [40, 400, 760];
  const COL_Y0 = 40;
  const GAP_Y = 18;
  const GROUP_GAP = 56;
  const NODE_W = 280;
  const NODE_H = 240;
  const GHOST_W = 200;
  const GHOST_H = 64;
  // 分组布局常量：script 最左，各组从左到右排开，组内资产一列 + 分镜一列。
  const SCRIPT_X = 40;
  const GROUP_START_X = 360;
  const GROUP_H_GAP = 72;     // 组间水平留白
  const GROUP_COL_GAP = 56;   // 组内资产列与分镜列之间留白
  const GROUP_PAD = 34;       // group 包围盒内边距（顶部容纳中文标题）
  const GROUP_FONT = 15;
  const GROUP_COLORS = ["#5b9bd5", "#a06bd0", "#6aa84f", "#e2a14a", "#d06b5b", "#4aa3a3"];
  // 占位节点在 col2 的单链顺序（只画链，不画十字交叉）。
  const PLACEHOLDER_CHAIN = ["image", "clip", "join", "film"];

  function kindLabel(name) {
    const key = String(name == null ? "" : name).trim();
    if (!key) return key;
    if (Object.prototype.hasOwnProperty.call(KIND_LABELS, key)) return KIND_LABELS[key];
    return key;
  }

  function dirtyLabel(name) {
    const key = String(name == null ? "" : name).trim();
    if (!key) return "";
    if (Object.prototype.hasOwnProperty.call(DIRTY_LABELS, key)) return DIRTY_LABELS[key];
    return key;
  }

  function specRef(node) {
    return node && node.params && node.params.spec_ref != null ? String(node.params.spec_ref) : "";
  }

  function nodeSeq(id) {
    const m = /:(\d+)$/.exec(String(id == null ? "" : id));
    return m ? parseInt(m[1], 10) : 0;
  }

  function compareNodeIds(a, b) {
    const sa = nodeSeq(a);
    const sb = nodeSeq(b);
    if (sa !== sb) return sa - sb;
    return String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0;
  }

  // 对齐 _RERUN_NODE_BY_KIND（end/server.py:3877-3881）：只有这三种节点改完会真的重跑。
  function rerunCapableKind(kind) {
    const key = String(kind == null ? "" : kind);
    return key === "script" || key === "asset" || key === "shot";
  }

  function isMaterialized(kind) {
    return MATERIALIZED_KINDS.indexOf(String(kind == null ? "" : kind)) >= 0;
  }

  function isPlaceholder(kind) {
    return PLACEHOLDER_KINDS.indexOf(String(kind == null ? "" : kind)) >= 0;
  }

  // 连线判定：只有 script → asset / script → shot 是实线，其余一律虚线占位。
  function isSolidEdge(fromKind, toKind) {
    const key = String(fromKind == null ? "" : fromKind) + ">" + String(toKind == null ? "" : toKind);
    return SOLID_PAIRS[key] === true;
  }

  function edgeStyle(fromKind, toKind) {
    return isSolidEdge(fromKind, toKind) ? "solid" : "ghost";
  }

  function placeholderNote() {
    return "尚未物化 · P1/P2 后接通";
  }

  // 脏集下游的样式类：会重跑的阶段（script/asset/shot）给 is-dirty，
  // 只落盘不重跑的（brief/scene/image/clip 等）给 is-dirty-frozen。
  function dirtyClassForStage(name) {
    return rerunCapableKind(name) ? "is-dirty" : "is-dirty-frozen";
  }

  // 脏集下游文案：会重跑 →「受影响 · 将重跑 {阶段中文}」，只落盘 →「已落盘 · 暂不自动重跑」。
  function dirtyDownstreamText(name) {
    if (rerunCapableKind(name)) return "受影响 · 将重跑" + dirtyLabel(name);
    return "已落盘 · 暂不自动重跑";
  }

  function sourceChipText(revision) {
    return "已改 · 修订 " + (revision == null ? 0 : revision);
  }

  function describePatchResult(result) {
    if (!result) return "";
    if (result.changed === false) return "没有变化，未重跑";
    if (result.rerun_error) return "已保存，但重跑没起来：" + String(result.rerun_error);
    const labels = (Array.isArray(result.dirty) ? result.dirty : []).map(dirtyLabel).filter(Boolean);
    const bits = [];
    if (labels.length) bits.push("影响：" + labels.join("、"));
    if (result.rerun) bits.push("重跑：" + dirtyLabel(result.rerun));
    return "已保存" + (bits.length ? "，" + bits.join("，") : "");
  }

  function describeTierError(error) {
    if (error && error.code === 403) {
      return "画布与节点检查器仅「精修」版可用；当前是快出版本，不支持精修接口。要从交付卡或错误卡「转精修」后，才能打开画布。";
    }
    if (error && error.message) return String(error.message);
    return "没有完成";
  }

  // 节点按 kind 分组（nodes: {id: node}），返回 [{kind, ids:[]}]，组内 id 稳定排序。
  function groupByKind(nodes) {
    const source = nodes && typeof nodes === "object" ? nodes : {};
    const groups = [];
    const index = Object.create(null);
    Object.keys(source).sort(compareNodeIds).forEach((id) => {
      const node = source[id];
      if (!node) return;
      const kind = String(node.kind || "unknown");
      if (!(kind in index)) {
        index[kind] = groups.length;
        groups.push({ kind: kind, ids: [] });
      }
      groups[index[kind]].ids.push(id);
    });
    return groups;
  }

  // 派生边：由结构规则 + 节点 kind 直接推出（docs/basic-pro-ux.md §3.2），
  // 不依赖外部拓扑表。返回 [{from, to, fromKind, toKind, solid}]。
  function deriveEdges(entries) {
    const list = Array.isArray(entries) ? entries : [];
    const byKind = Object.create(null);
    list.forEach((e) => {
      (byKind[e.kind] = byKind[e.kind] || []).push(e);
    });
    const edges = [];
    const link = (from, to, solid) => {
      edges.push({ from: from.id, to: to.id, fromKind: from.kind, toKind: to.kind, solid: !!solid });
    };
    const scripts = byKind.script || [];
    const assets = byKind.asset || [];
    const shots = byKind.shot || [];

    // 实边：script → asset / shot（今天唯二真实派生）。
    scripts.forEach((s) => {
      assets.forEach((a) => link(s, a, isSolidEdge("script", "asset")));
      shots.forEach((sh) => link(s, sh, isSolidEdge("script", "shot")));
    });

    // 虚线占位：只画「未来管线」单链 image→clip→join→film（每 kind 取首个占位节点），
    // 不画 asset×image / shot×clip 的十字交叉扇形（那是上一版乱线的根因）。
    const chain = ["image", "clip", "join", "film"];
    for (let i = 0; i < chain.length - 1; i++) {
      const from = (byKind[chain[i]] || [])[0];
      const to = (byKind[chain[i + 1]] || [])[0];
      if (from && to) link(from, to, isSolidEdge(chain[i], chain[i + 1]));
    }

    return edges;
  }

  // 连线路径（纯函数，可测）：从源右缘中点到目标左缘中点的三次贝塞尔，
  // 控制点水平外推，避免直线斜穿其它节点。返回 SVG path d 字符串。
  // 视图层用 SVG 贝塞尔画线（drawEdgesDom 复用本函数），函数与测试保留。
  function edgePath(s, t) {
    const x1 = s.x + s.w;
    const y1 = s.y + s.h / 2;
    const x2 = t.x;
    const y2 = t.y + t.h / 2;
    const dx = Math.max(40, Math.abs(x2 - x1) * 0.5);
    return "M " + x1 + " " + y1 +
      " C " + (x1 + dx) + " " + y1 + ", " + (x2 - dx) + " " + y2 + ", " + x2 + " " + y2;
  }

  // 图模型：真实节点 + 未物化的虚线占位节点 + 派生边。纯函数，可测。
  // 视图层只渲染其中的真实节点（!placeholder）与实边（solid）。
  function buildGraphModel(nodes) {
    const source = nodes && typeof nodes === "object" ? nodes : {};
    const ids = Object.keys(source).sort(compareNodeIds);
    const entries = [];
    const byKind = Object.create(null);

    ids.forEach((id) => {
      const node = source[id];
      if (!node) return;
      const kind = String(node.kind || "unknown");
      const entry = {
        id: id,
        kind: kind,
        real: true,
        placeholder: false,
        title: String(node.title || ""),
        specRef: specRef(node),
        revision: node.revision == null ? 0 : node.revision,
        status: String(node.status || "draft"),
        provenance: node.provenance && typeof node.provenance === "object" ? node.provenance : {},
        text: String(node.text || ""),
        w: NODE_W,
        h: NODE_H,
      };
      entries.push(entry);
      (byKind[kind] = byKind[kind] || []).push(entry);
    });

    // 合成占位节点：仅在尚无该 kind 真实节点时补一个，用于展示未来管线，不画假实边。
    PLACEHOLDER_KINDS.forEach((kind) => {
      if (byKind[kind] && byKind[kind].length) return;
      const entry = {
        id: "__placeholder__:" + kind,
        kind: kind,
        real: false,
        placeholder: true,
        title: "",
        specRef: "",
        revision: 0,
        status: "",
        provenance: {},
        text: "",
        w: GHOST_W,
        h: GHOST_H,
      };
      entries.push(entry);
      (byKind[kind] = byKind[kind] || []).push(entry);
    });

    return { entries: entries, edges: deriveEdges(entries) };
  }

  // 列布局：真实节点与占位节点分列，剧本垂直居中对齐资产/镜头组。
  // 返回新对象数组（不改原 entries），每个 entry 带 x/y。
  function layoutGraph(entries) {
    const list = Array.isArray(entries) ? entries : [];
    const real = list.filter((e) => !e.placeholder);
    const ghosts = list.filter((e) => e.placeholder);

    const byKind = Object.create(null);
    real.forEach((e) => { (byKind[e.kind] = byKind[e.kind] || []).push(e); });

    const placed = Object.create(null);
    const put = (e, x, y) => { placed[e.id] = Object.assign({}, e, { x: x, y: y }); };

    // col1：资产组在上、镜头组在下，组间留 GROUP_GAP。
    let y1 = COL_Y0;
    const assets = byKind.asset || [];
    assets.forEach((e) => { put(e, COL_X[1], y1); y1 += (e.h || NODE_H) + GAP_Y; });
    if (assets.length && (byKind.shot || []).length) y1 += GROUP_GAP - GAP_Y;
    const shots = byKind.shot || [];
    shots.forEach((e) => { put(e, COL_X[1], y1); y1 += (e.h || NODE_H) + GAP_Y; });
    const col1Bottom = y1 - GAP_Y;

    // col0：剧本垂直居中对齐 col1 的内容高度；无 col1 时顶部对齐。
    const scripts = byKind.script || [];
    const col1Height = Math.max(0, col1Bottom - COL_Y0);
    const scriptBlockH = scripts.reduce((s, e) => s + (e.h || NODE_H), 0) + Math.max(0, scripts.length - 1) * GAP_Y;
    let y0 = COL_Y0 + Math.max(0, (col1Height - scriptBlockH) / 2);
    scripts.forEach((e) => { put(e, COL_X[0], y0); y0 += (e.h || NODE_H) + GAP_Y; });

    // 其它真实 kind（brief/scene 若将来物化）：放 col0 剧本下方。
    real.forEach((e) => {
      if (placed[e.id]) return;
      put(e, COL_X[0], y0); y0 += (e.h || NODE_H) + GAP_Y;
    });

    // col2：占位节点按 PLACEHOLDER_CHAIN 单链纵排；不在链里的占位（brief/scene）放最上。
    const ghostByKind = Object.create(null);
    ghosts.forEach((e) => { (ghostByKind[e.kind] = ghostByKind[e.kind] || []).push(e); });
    let y2 = COL_Y0;
    const chainKinds = PLACEHOLDER_CHAIN.filter((k) => ghostByKind[k]);
    const otherGhosts = ghosts.filter((e) => PLACEHOLDER_CHAIN.indexOf(e.kind) < 0);
    otherGhosts.forEach((e) => { put(e, COL_X[2], y2); y2 += (e.h || GHOST_H) + GAP_Y; });
    if (otherGhosts.length && chainKinds.length) y2 += GROUP_GAP - GAP_Y;
    chainKinds.forEach((k) => {
      ghostByKind[k].forEach((e) => { put(e, COL_X[2], y2); y2 += (e.h || GHOST_H) + GAP_Y; });
    });

    // 保持原 entries 顺序输出。
    return list.map((e) => placed[e.id] || Object.assign({}, e, { x: COL_X[2], y: COL_Y0 }));
  }

  function computeBounds(entries) {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    let found = false;
    (Array.isArray(entries) ? entries : []).forEach((e) => {
      if (e.x == null || e.y == null) return;
      found = true;
      const w = e.w || 0;
      const h = e.h || 0;
      minX = Math.min(minX, e.x);
      minY = Math.min(minY, e.y);
      maxX = Math.max(maxX, e.x + w);
      maxY = Math.max(maxY, e.y + h);
    });
    if (!found) return null;
    return { minX: minX, minY: minY, maxX: maxX, maxY: maxY, width: maxX - minX, height: maxY - minY };
  }

  // 分组包围盒（纯函数，可测）：给定「已定位」条目（含最终 x/y/w/h）与分组定义，
  // 计算每个 group 的包围盒（带 GROUP_PAD 内边距）与成员 id 列表。
  // groups: [{id,title,shots:[specRef],assets:[specRef]}]；成员按 spec_ref 匹配条目。
  function computeGroupBoxes(entries, groups, padding) {
    const pad = padding == null ? GROUP_PAD : padding;
    const list = Array.isArray(entries) ? entries : [];
    const byRef = Object.create(null);
    list.forEach((e) => { if (e.specRef) byRef[e.specRef] = e; });
    // 一个资产可能被多个封装稿共用（如 图1 同时出现在 3 个 feed），节点只能画一次：
    // 首次引用的组拥有它，后续组不再重复圈入，保证包围盒互不重叠。
    const used = Object.create(null);
    const boxes = [];
    (Array.isArray(groups) ? groups : []).forEach((g) => {
      const refs = (Array.isArray(g.assets) ? g.assets : []).concat(Array.isArray(g.shots) ? g.shots : []);
      const members = [];
      refs.forEach((ref) => {
        const e = byRef[String(ref)];
        if (e && !used[e.id] && members.indexOf(e) < 0) {
          used[e.id] = true;
          members.push(e);
        }
      });
      if (!members.length) {
        boxes.push({ id: g.id, title: g.title, x: 0, y: 0, w: 0, h: 0, memberIds: [] });
        return;
      }
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      members.forEach((e) => {
        const x = e.x == null ? 0 : e.x;
        const y = e.y == null ? 0 : e.y;
        const w = e.w || NODE_W;
        const h = e.h || NODE_H;
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x + w);
        maxY = Math.max(maxY, y + h);
      });
      boxes.push({
        id: g.id,
        title: g.title,
        x: minX - pad,
        y: minY - pad,
        w: (maxX - minX) + pad * 2,
        h: (maxY - minY) + pad * 2,
        memberIds: members.map((e) => e.id),
      });
    });
    return boxes;
  }

  // 分组自动布局（纯函数，可测）：script 在最左；每个 group 从左到右排开，组内
  // 资产一列、分镜一列（列间留 GROUP_COL_GAP）；未被任何 group 引用的 orphan 资产/镜头
  // 不画框，排在所有 group 之后。返回 { laid:[{...entry,x,y}], boxes:[包围盒] }。
  function layoutGrouped(entries, groups) {
    const list = Array.isArray(entries) ? entries : [];
    const real = list.filter((e) => !e.placeholder);
    const ghosts = list.filter((e) => e.placeholder);

    const byRef = Object.create(null);
    real.forEach((e) => { if (e.specRef) byRef[e.specRef] = e; });

    const groupsList = (Array.isArray(groups) && groups.length) ? groups : [];

    // 逐组解析成员（按 spec_ref），并登记已被引用的条目，找出 orphan。
    const used = Object.create(null);
    const groupMembers = groupsList.map((g) => {
      const assets = [];
      const shots = [];
      (Array.isArray(g.assets) ? g.assets : []).forEach((r) => {
        const e = byRef[String(r)];
        if (e && !used[e.id]) { used[e.id] = true; assets.push(e); }
      });
      (Array.isArray(g.shots) ? g.shots : []).forEach((r) => {
        const e = byRef[String(r)];
        if (e && !used[e.id]) { used[e.id] = true; shots.push(e); }
      });
      return { def: g, assets: assets, shots: shots };
    });

    const orphanAssets = [];
    const orphanShots = [];
    real.forEach((e) => {
      if (used[e.id]) return;
      if (e.kind === "asset") orphanAssets.push(e);
      else if (e.kind === "shot") orphanShots.push(e);
    });

    const placed = Object.create(null);
    const put = (e, x, y) => { placed[e.id] = Object.assign({}, e, { x: x, y: y }); };

    // 每组内部：资产一列（列 x=0）、分镜一列（资产列右侧），列内纵排。
    const groupLayouts = groupMembers.map((m) => {
      const positions = [];
      let yA = 0;
      m.assets.forEach((e) => { positions.push([e, 0, yA]); yA += (e.h || NODE_H) + GAP_Y; });
      const assetsH = yA - GAP_Y;
      const shotX = m.assets.length ? NODE_W + GROUP_COL_GAP : 0;
      let yS = 0;
      m.shots.forEach((e) => { positions.push([e, shotX, yS]); yS += (e.h || NODE_H) + GAP_Y; });
      const shotsH = yS - GAP_Y;
      const height = Math.max(assetsH, shotsH);
      const width = Math.max(m.assets.length ? NODE_W : 0, m.shots.length ? shotX + NODE_W : 0);
      return { positions: positions, width: width, height: height };
    });

    // 组从左到右排开（组间 GROUP_H_GAP）。
    let groupX = GROUP_START_X;
    let maxHeight = 0;
    groupLayouts.forEach((gl) => {
      gl.positions.forEach((item) => { put(item[0], groupX + item[1], COL_Y0 + item[2]); });
      maxHeight = Math.max(maxHeight, gl.height);
      groupX += gl.width + GROUP_H_GAP;
    });

    // orphan 资产/镜头排在所有 group 之后（不画框），纵向一列。
    let orphanY = COL_Y0;
    orphanAssets.forEach((e) => { put(e, groupX, orphanY); orphanY += (e.h || NODE_H) + GAP_Y; });
    orphanShots.forEach((e) => { put(e, groupX, orphanY); orphanY += (e.h || NODE_H) + GAP_Y; });

    // script：最左，垂直居中对齐最高组的列高。
    const scripts = real.filter((e) => e.kind === "script");
    const others = real.filter((e) => e.kind !== "script" && !placed[e.id]);
    const scriptBlockH = scripts.reduce((s, e) => s + (e.h || NODE_H), 0) + Math.max(0, scripts.length - 1) * GAP_Y;
    let yScript = COL_Y0 + Math.max(0, (maxHeight - scriptBlockH) / 2);
    scripts.forEach((e) => { put(e, SCRIPT_X, yScript); yScript += (e.h || NODE_H) + GAP_Y; });
    others.forEach((e) => { put(e, SCRIPT_X, yScript); yScript += (e.h || NODE_H) + GAP_Y; });

    // 占位节点放最右，不参与 group（视图层会剔除，仅保持输出结构完整）。
    const ghostX = groupX + 120;
    let gy = COL_Y0;
    ghosts.forEach((e) => { put(e, ghostX, gy); gy += (e.h || GHOST_H) + GAP_Y; });

    const laid = list.map((e) => placed[e.id] || Object.assign({}, e, { x: COL_X[2], y: COL_Y0 }));
    const boxes = computeGroupBoxes(laid, groupsList);
    return { laid: laid, boxes: boxes };
  }

  // 适应画面缩放计算：0 节点返回默认；1 节点居中；超宽时夹到 minScale 并左上对齐。
  function fitView(entries, viewport, opts) {
    const opt = opts || {};
    const pad = opt.padding != null ? opt.padding : 36;
    const minScale = opt.minScale != null ? opt.minScale : 0.25;
    const maxScale = opt.maxScale != null ? opt.maxScale : 2;
    const vw = (viewport && viewport.width) || 0;
    const vh = (viewport && viewport.height) || 0;
    const bounds = computeBounds(entries);
    if (!bounds || vw <= 0 || vh <= 0) return { scale: 1, x: 0, y: 0 };
    const boundsW = Math.max(1, bounds.width);
    const boundsH = Math.max(1, bounds.height);
    const fit = Math.min((vw - pad * 2) / boundsW, (vh - pad * 2) / boundsH);
    if (fit < minScale) {
      return { scale: minScale, x: pad - bounds.minX * minScale, y: pad - bounds.minY * minScale };
    }
    const scale = Math.min(maxScale, fit);
    return {
      scale: scale,
      x: (vw - boundsW * scale) / 2 - bounds.minX * scale,
      y: (vh - boundsH * scale) / 2 - bounds.minY * scale,
    };
  }

  // 定位：把某个节点居中（返回新的 {x,y}，scale 不变）。
  function locateView(node, viewport, scale, opts) {
    const s = scale == null ? 1 : scale;
    const vw = (viewport && viewport.width) || 0;
    const vh = (viewport && viewport.height) || 0;
    if (!node || node.x == null || node.y == null) return { x: 0, y: 0 };
    const w = node.w || 0;
    const h = node.h || 0;
    return {
      x: vw / 2 - (node.x + w / 2) * s,
      y: vh / 2 - (node.y + h / 2) * s,
    };
  }


  // ---------- 视图状态 ----------

  const GET_METHOD = "canvas.get";
  const PATCH_METHOD = "canvas.patch";
  const REVERT_METHOD = "canvas.revert";

  // 节点卡彩色标题栏（按 kind；暗色头 + 浅色字）。
  const KIND_HEAD = {
    script: { bg: "#4d3b2a", fg: "#f0e2cf" },
    asset: { bg: "#2a3b4d", fg: "#cfe3f0" },
    shot: { bg: "#3b2a4d", fg: "#e4cff0" },
  };
  // 连线颜色按数据类型：文本琥珀 / 图片蓝 / 视频紫。
  const LINK_COLORS = { text: "#e2a14a", image: "#5b9bd5", video: "#a06bd0" };
  // 脏集四态 → 标题栏强调色（蓝=源、琥珀=下游、红=重跑失败）。
  const DIRTY_COLORS = { source: "#2f5f8f", dirty: "#8a6d1a", frozen: "#7a6a3a", error: "#8f2f2f" };

  const STORE_PREFIX = "aivideo.domcanvas.";
  const MIN_NODE_W = 160;
  const MIN_NODE_H = 100;
  const UNDO_LIMIT = 100;

  let deps = null;          // { rpc, getProject, onAuthError, onSaved, onSelect }
  let projectId = "";
  let nodes = {};           // node_id -> node（后端 spec）
  let order = [];           // node_id 稳定顺序
  let selectedIds = [];     // 多选 id 列表
  let selectedId = "";      // 主选中（检查器对象）
  let dirty = null;         // { sourceId, changed, stages, rerun, rerun_error, revision }
  let busy = false;
  let statusText = "";
  let errorText = "";
  let loadToken = 0;
  let fittedOnce = false;
  let laid = [];            // 可见条目（含本地标注），带 x/y/w/h/local
  let edges = [];           // 可见实边（script→asset / script→shot）
  let groups = [];          // 后端 build_groups 返回的分组定义 [{id,title,shots,assets}]
  let overlay = emptyOverlay();   // 视图层覆盖（隐藏/本地标注/几何/隐藏边/视口）
  let view = { x: 0, y: 0, scale: 1 };  // world→screen 平移（屏幕像素）+ 缩放
  let undoStack = [];
  let redoStack = [];

  // DOM 引用（惰性解析，加载脚本本身不碰 document）。
  let wrapEl = null;
  let contentEl = null;
  let nodesEl = null;
  let edgesSvg = null;
  let groupsEl = null;
  let nodeCards = Object.create(null);  // id -> { card, entry }
  let groupViews = [];                  // [{ id, el }]
  let minimap = null;                   // { el, nodes, viewport, w, h, _s, _world }
  let marqueeEl = null;
  let lightbox = null;

  // 交互会话（null = 空闲）。
  let drag = null;
  let clipboard = [];
  let domBound = false;

  // ---------- 小工具（无 DOM 副作用，调用时才访问 DOM） ----------

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function canvasWrapEl() { return document.querySelector("#canvas-wrap"); }
  function inspectorEl() { return document.querySelector("#canvas-inspector"); }

  function getProject() {
    return (deps && typeof deps.getProject === "function") ? deps.getProject() : null;
  }

  // 匹配规则对齐 front/app.js clipUrlFor：clips 按 id 匹配镜头。
  function clipUrlFor(id) {
    const project = getProject();
    if (!project || !id) return "";
    const found = (project.clips || []).find((clip) => clip.id === String(id));
    return found ? found.url : "";
  }

  // 资产节点的真实图片：spec_ref 是资产 id（如 A1），图片名是资产 references 里的引用名
  // （如 U1 → U1.png）。先按资产 references/depends_on 解析，兜底用 spec_ref 直接匹配图片名。
  function resolveAssetImage(specRef) {
    const project = getProject();
    if (!project || !specRef) return "";
    const key = String(specRef);
    const images = project.images || [];
    const refs = [];
    const asset = (project.assets || []).find((a) => a.id === key);
    if (asset) {
      if (asset.depends_on) refs.push(String(asset.depends_on));
      (Array.isArray(asset.references) ? asset.references : []).forEach((r) => refs.push(String(r)));
    }
    refs.push(key);
    for (let i = 0; i < refs.length; i++) {
      const name = refs[i];
      if (!name) continue;
      const found = images.find((img) => String(img.name || "").replace(/\.[^.]+$/, "") === name);
      if (found) return found.url;
    }
    return "";
  }

  function inspectorVisible() {
    const host = inspectorEl();
    return !!(host && !host.classList.contains("hidden"));
  }

  function inspectorWidth() {
    if (!inspectorVisible()) return 0;
    const host = inspectorEl();
    return host.offsetWidth || 320;
  }

  function viewportSize() {
    const wrap = canvasWrapEl();
    if (!wrap) return { width: 0, height: 0 };
    return {
      width: Math.max(0, wrap.clientWidth - inspectorWidth()),
      height: wrap.clientHeight,
    };
  }

  function callRpc(method, params) {
    const fn = (deps && deps.rpc) || (typeof rpc === "function" ? rpc : null);
    if (!fn) return Promise.reject(new Error("没有 rpc"));
    return Promise.resolve().then(() => fn(method, params));
  }

  function authError(error) {
    const fn = (deps && deps.onAuthError) || (typeof redirectIfAuthError === "function" ? redirectIfAuthError : null);
    return fn ? !!fn(error) : false;
  }

  function notifySaved() {
    if (deps && typeof deps.onSaved === "function") deps.onSaved(projectId);
  }

  function clampScale(value) {
    return Math.max(0.25, Math.min(2, value));
  }

  function nodeTitle(entry) {
    const base = entry.title || kindLabel(entry.kind);
    if (entry.specRef && (entry.kind === "asset" || entry.kind === "shot")) {
      return base + " · " + entry.specRef;
    }
    return base;
  }

  function nodeSub(entry) {
    if (entry.local) return "本地标注";
    const bits = [entry.id, "修订 " + (entry.revision == null ? 0 : entry.revision)];
    if (entry.status) bits.push(entry.status);
    return bits.join(" · ");
  }

  function provSummary(prov) {
    const obj = prov && typeof prov === "object" ? prov : {};
    const keys = ["generated_by", "model", "script_version", "based_on"];
    const bits = [];
    keys.forEach((k) => {
      const v = obj[k];
      if (v != null && v !== "") bits.push(String(v));
    });
    if (!bits.length) {
      Object.keys(obj).forEach((k) => {
        const v = obj[k];
        if (typeof v === "string" || typeof v === "number") bits.push(String(v));
      });
    }
    return bits.slice(0, 4).join(" · ");
  }

  // 脏集状态判定（视图用，输入是纯数据）。
  function nodeStateClass(entry) {
    if (!dirty) return "";
    if (entry.id === dirty.sourceId) {
      if (dirty.rerun_error) return "is-rerun-error";
      if (dirty.changed) return "is-source";
      return "";
    }
    const stages = Array.isArray(dirty.stages) ? dirty.stages : [];
    if (stages.indexOf(entry.kind) >= 0) {
      return rerunCapableKind(entry.kind) ? "is-dirty" : "is-dirty-frozen";
    }
    return "";
  }

  // ---------- 视图层覆盖（overlay，存 localStorage，不入后端） ----------

  function emptyOverlay() {
    return {
      version: 1,
      hidden: {},       // nodeId -> true（被删除/隐藏的 spec 节点）
      local: {},        // localId -> { id, kind, text, specRef, title, revision, x, y, w, h }
      geom: {},         // nodeId -> { x, y, w, h }（位置/尺寸覆盖）
      hiddenLinks: {},  // "from>to" -> true（被删除的派生边）
      view: { x: 0, y: 0, scale: 1 },
    };
  }

  function cloneObj(o) { return JSON.parse(JSON.stringify(o || {})); }

  function loadOverlay() {
    if (!projectId) return emptyOverlay();
    try {
      const data = JSON.parse(localStorage.getItem(STORE_PREFIX + projectId) || "{}");
      if (data && typeof data === "object" && data.version === 1) {
        const o = emptyOverlay();
        o.hidden = data.hidden || {};
        o.local = data.local || {};
        o.geom = data.geom || {};
        o.hiddenLinks = data.hiddenLinks || {};
        o.view = data.view || { x: 0, y: 0, scale: 1 };
        return o;
      }
    } catch (_error) {}
    return emptyOverlay();
  }

  function saveOverlay() {
    if (!projectId) return;
    try {
      localStorage.setItem(STORE_PREFIX + projectId, JSON.stringify(overlay));
    } catch (_error) {}
  }

  function captureSnapshot() {
    return {
      hidden: cloneObj(overlay.hidden),
      local: cloneObj(overlay.local),
      geom: cloneObj(overlay.geom),
      hiddenLinks: cloneObj(overlay.hiddenLinks),
      view: { x: view.x, y: view.y, scale: view.scale },
    };
  }

  function restoreSnapshot(snap) {
    overlay.hidden = cloneObj(snap.hidden);
    overlay.local = cloneObj(snap.local);
    overlay.geom = cloneObj(snap.geom);
    overlay.hiddenLinks = cloneObj(snap.hiddenLinks);
    view.x = snap.view.x;
    view.y = snap.view.y;
    view.scale = snap.view.scale;
    saveOverlay();
    render();
  }

  function pushUndo() {
    undoStack.push(captureSnapshot());
    if (undoStack.length > UNDO_LIMIT) undoStack.shift();
    redoStack.length = 0;
  }

  function commitUndo(before) {
    if (!before) return;
    undoStack.push(before);
    if (undoStack.length > UNDO_LIMIT) undoStack.shift();
    redoStack.length = 0;
  }

  function undo() {
    if (!undoStack.length) return;
    redoStack.push(captureSnapshot());
    restoreSnapshot(undoStack.pop());
  }

  function redo() {
    if (!redoStack.length) return;
    undoStack.push(captureSnapshot());
    restoreSnapshot(redoStack.pop());
  }

  function localSeq() {
    return "local:" + Date.now().toString(36) + ":" + Math.random().toString(36).slice(2, 6);
  }

  function commitGeometry(id, x, y, w, h) {
    if (overlay.local[id]) {
      const l = overlay.local[id];
      l.x = x; l.y = y; l.w = w; l.h = h;
    } else {
      overlay.geom[id] = { x: x, y: y, w: w, h: h };
    }
  }

  function entryById(id) {
    return laid.find((e) => e.id === id) || null;
  }

  // 可见条目 = 真实 spec 节点（去隐藏、套几何覆盖）+ 本地标注节点。
  function effectiveEntries() {
    const model = buildGraphModel(nodes);
    const baseLaid = groups.length
      ? layoutGrouped(model.entries, groups).laid
      : layoutGraph(model.entries);
    const baseReal = baseLaid.filter((e) => !e.placeholder);

    const out = [];
    baseReal.forEach((e) => {
      if (overlay.hidden[e.id]) return;
      const geom = overlay.geom[e.id];
      out.push(Object.assign({}, e, geom || {}));
    });
    Object.keys(overlay.local).forEach((id) => {
      const l = overlay.local[id];
      out.push({
        id: id,
        kind: l.kind || "script",
        real: false,
        placeholder: false,
        local: true,
        title: l.title || "",
        specRef: l.specRef || "",
        revision: l.revision || 0,
        status: "",
        provenance: {},
        text: l.text || "",
        x: l.x, y: l.y,
        w: l.w || NODE_W, h: l.h || NODE_H,
      });
    });
    return out;
  }

  // 可见实边：只连真实派生边（script→asset/shot），且两端都可见、边未被隐藏。
  function visibleEdges(entries) {
    const model = buildGraphModel(nodes);
    const byId = Object.create(null);
    entries.forEach((e) => { byId[e.id] = e; });
    return model.edges.filter((e) => e.solid).filter((e) => {
      if (!byId[e.from] || !byId[e.to]) return false;
      if (overlay.hiddenLinks[e.from + ">" + e.to]) return false;
      return true;
    });
  }

  // ---------- DOM 搭建 ----------

  function ensureDom() {
    if (!wrapEl) {
      wrapEl = document.querySelector("#canvas-wrap");
      contentEl = document.querySelector("#canvas");
      nodesEl = document.querySelector("#canvas-nodes");
      edgesSvg = document.querySelector("#canvas-edges");
      groupsEl = document.querySelector("#canvas-groups");
      if (wrapEl && !wrapEl.dataset.cgBound) {
        wrapEl.dataset.cgBound = "1";
        wrapEl.addEventListener("pointerdown", onWrapPointerDown);
      }
    }
  }

  function bindCanvasEvents() {
    if (domBound || typeof window === "undefined" || typeof document === "undefined") return;
    domBound = true;
    window.addEventListener("pointermove", onWindowPointerMove);
    window.addEventListener("pointerup", onWindowPointerUp);
    document.addEventListener("keydown", onKeyDown);
  }

  function ensureControls() {
    ensureDom();
    if (!wrapEl) return;
    if (!wrapEl.querySelector("#cg-zoom-panel")) {
      const panel = el("div", "cg-zoom-panel");
      panel.id = "cg-zoom-panel";
      const reset = el("button", "cg-zoom-reset", "复位视角");
      reset.type = "button";
      reset.id = "cg-zoom-reset";
      const slider = el("input", "cg-zoom-slider");
      slider.type = "range";
      slider.min = "25";
      slider.max = "200";
      slider.step = "5";
      slider.value = "100";
      slider.id = "cg-zoom-slider";
      slider.setAttribute("aria-label", "缩放");
      const label = el("span", "cg-zoom-label", "100%");
      label.id = "cg-zoom-label";
      panel.append(reset, slider, label);
      wrapEl.append(panel);
      slider.addEventListener("input", () => setView({ scale: Number(slider.value) / 100 }));
      reset.addEventListener("click", () => fit());
    }
    if (!wrapEl.querySelector("#cg-minimap")) {
      const map = el("div", "cg-minimap");
      map.id = "cg-minimap";
      const mNodes = el("div", "cg-minimap-nodes");
      const mViewport = el("div", "cg-minimap-viewport");
      map.append(mNodes, mViewport);
      wrapEl.append(map);
      minimap = { el: map, nodes: mNodes, viewport: mViewport, w: 176, h: 120, _s: 1, _world: null };
      map.addEventListener("pointerdown", onMinimapPointerDown);
    }
    if (!wrapEl.querySelector("#cg-toolbar")) {
      const tb = el("div", "cg-toolbar");
      tb.id = "cg-toolbar";
      const restore = el("button", "cg-tool-btn", "恢复节点");
      restore.type = "button";
      const reset = el("button", "cg-tool-btn", "重置布局");
      reset.type = "button";
      tb.append(restore, reset);
      wrapEl.append(tb);
      restore.addEventListener("click", restoreNodes);
      reset.addEventListener("click", resetLayout);
    }
  }

  function setControlsVisible(show) {
    ["#cg-zoom-panel", "#cg-minimap", "#cg-toolbar"].forEach((sel) => {
      const n = wrapEl && wrapEl.querySelector(sel);
      if (n) n.style.display = show ? "" : "none";
    });
  }

  function clearNodesDom() {
    if (nodesEl) nodesEl.replaceChildren();
    if (edgesSvg) edgesSvg.replaceChildren();
    if (groupsEl) groupsEl.replaceChildren();
    nodeCards = Object.create(null);
    groupViews = [];
  }

  function clearOverlays() {
    const wrap = canvasWrapEl();
    if (!wrap) return;
    ["#canvas-empty", "#canvas-status", "#canvas-error"].forEach((sel) => {
      const node = wrap.querySelector(sel);
      if (node) node.remove();
    });
  }

  // ---------- 节点卡构建 ----------

  function headColor(entry) {
    const state = nodeStateClass(entry);
    if (state === "is-source") return DIRTY_COLORS.source;
    if (state === "is-dirty" || state === "is-dirty-frozen") return DIRTY_COLORS.dirty;
    if (state === "is-rerun-error") return DIRTY_COLORS.error;
    return (KIND_HEAD[entry.kind] || { bg: "#333333" }).bg;
  }

  function headFg(entry) {
    const state = nodeStateClass(entry);
    if (state === "is-source" || state === "is-dirty" || state === "is-dirty-frozen" || state === "is-rerun-error") {
      return "#f5f0e8";
    }
    return (KIND_HEAD[entry.kind] || { fg: "#e8e8e8" }).fg;
  }

  function buildPorts(entry) {
    const frag = document.createDocumentFragment();
    if (entry.local) return frag;
    if (entry.kind === "script") {
      const p = el("span", "cg-node-port out");
      p.style.background = LINK_COLORS.text;
      frag.append(p);
    } else if (entry.kind === "asset" || entry.kind === "shot") {
      const p = el("span", "cg-node-port in");
      p.style.background = entry.kind === "asset" ? LINK_COLORS.image : LINK_COLORS.video;
      frag.append(p);
    }
    return frag;
  }

  function buildTextBody(entry) {
    const body = el("div", "cg-node-body text");
    const preview = el("div", "cg-node-text", entry.text ? entry.text : "（剧本正文尚未生成）");
    body.append(preview);
    return body;
  }

  function buildMediaBody(entry) {
    const box = el("div", "cg-node-body media");
    const badge = el("span", "cg-node-badge", entry.kind === "shot" ? "视频" : "图片");
    box.append(badge);
    if (entry.kind === "asset") {
      const url = resolveAssetImage(entry.specRef);
      if (url) {
        const img = el("img", "cg-node-img");
        img.alt = entry.specRef || "资产";
        img.loading = "lazy";
        img.onload = () => { if (img.naturalWidth) badge.textContent = img.naturalWidth + "×" + img.naturalHeight; };
        img.onerror = () => { badge.textContent = "图片"; };
        img.src = url;
        box.append(img);
      } else {
        box.append(el("div", "cg-node-placeholder", "尚未生成图片"));
      }
    } else {
      const url = clipUrlFor(entry.specRef);
      if (url) {
        const img = el("img", "cg-node-img");
        img.alt = entry.specRef || "镜头";
        loadFirstFrame(url, (dataUrl) => {
          if (dataUrl) { img.src = dataUrl; }
          else { box.replaceChildren(badge, el("div", "cg-node-placeholder", "尚未生成视频")); }
        });
        box.append(img);
      } else {
        box.append(el("div", "cg-node-placeholder", "尚未生成视频"));
      }
    }
    return box;
  }

  function loadFirstFrame(url, cb) {
    const video = document.createElement("video");
    video.muted = true;
    video.playsInline = true;
    video.preload = "metadata";
    let done = false;
    const fail = () => { if (!done) { done = true; cb(""); } };
    video.onloadeddata = () => {
      try { video.currentTime = Math.min(0.1, video.duration || 0.1); } catch (_error) {}
    };
    video.onseeked = () => {
      if (done) return;
      try {
        const w = Math.max(1, video.videoWidth || 320);
        const h = Math.max(1, video.videoHeight || 180);
        const c = document.createElement("canvas");
        c.width = w;
        c.height = h;
        c.getContext("2d").drawImage(video, 0, 0, w, h);
        done = true;
        cb(c.toDataURL("image/jpeg", 0.72));
      } catch (_error) { fail(); }
    };
    video.onerror = fail;
    video.src = url;
  }

  function toolBtn(label, onClick) {
    const b = el("button", "cg-node-toolbtn", label);
    b.type = "button";
    b.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    b.addEventListener("click", (ev) => { ev.stopPropagation(); ev.preventDefault(); onClick(); });
    return b;
  }

  function buildToolbar(entry) {
    const tb = el("div", "cg-node-toolbar");
    if (entry.kind === "asset" || entry.kind === "shot") {
      tb.append(toolBtn("查看大图", () => openLightbox(entry)));
      tb.append(toolBtn("下载", () => downloadMedia(entry)));
    }
    tb.append(toolBtn("编辑", () => editNode(entry)));
    return tb;
  }

  function editNode(entry) {
    if (entry.kind === "script") beginInlineEdit(entry);
    else setSelection([entry.id], entry.id);
  }

  function downloadMedia(entry) {
    const url = entry.kind === "shot" ? clipUrlFor(entry.specRef) : resolveAssetImage(entry.specRef);
    if (!url) return;
    const a = document.createElement("a");
    a.href = url;
    a.download = entry.specRef || entry.id;
    a.target = "_blank";
    a.rel = "noopener";
    document.body.append(a);
    a.click();
    a.remove();
  }

  function openLightbox(entry) {
    const url = entry.kind === "shot" ? clipUrlFor(entry.specRef) : resolveAssetImage(entry.specRef);
    if (!url) return;
    closeLightbox();
    const box = el("div", "cg-lightbox");
    box.id = "cg-lightbox";
    const close = el("button", "cg-lightbox-close", "×");
    close.type = "button";
    box.append(close);
    if (entry.kind === "shot") {
      const video = document.createElement("video");
      video.controls = true;
      video.src = url;
      box.append(video);
    } else {
      const img = el("img", "cg-lightbox-img");
      img.src = url;
      img.alt = entry.specRef || "图片";
      box.append(img);
    }
    document.body.append(box);
    close.addEventListener("click", closeLightbox);
    box.addEventListener("click", (ev) => { if (ev.target === box) closeLightbox(); });
    lightbox = box;
  }

  function closeLightbox() {
    if (lightbox) { lightbox.remove(); lightbox = null; }
  }

  function buildNodeCard(entry) {
    const card = el("div", "cg-node");
    card.dataset.id = entry.id;
    card.dataset.kind = entry.kind;
    if (entry.local) card.classList.add("is-local");

    const head = el("div", "cg-node-head");
    head.style.background = headColor(entry);
    head.style.color = headFg(entry);
    head.append(el("div", "cg-node-title", nodeTitle(entry)));
    head.append(el("div", "cg-node-meta", nodeSub(entry)));
    card.append(head);

    if (entry.kind === "asset" || entry.kind === "shot") card.append(buildMediaBody(entry));
    else card.append(buildTextBody(entry));

    card.append(buildPorts(entry));

    const handle = el("div", "cg-node-resize");
    handle.title = "拖动改尺寸";
    card.append(handle);

    card.append(buildToolbar(entry));

    applyCardGeometry(card, entry);
    applyCardState(card, entry);
    bindCardEvents(card, entry);
    return card;
  }

  function applyCardGeometry(card, entry) {
    card.style.left = entry.x + "px";
    card.style.top = entry.y + "px";
    card.style.width = entry.w + "px";
    card.style.height = entry.h + "px";
  }

  function applyCardState(card, entry) {
    const cls = nodeStateClass(entry);
    card.classList.toggle("is-source", cls === "is-source");
    card.classList.toggle("is-dirty", cls === "is-dirty");
    card.classList.toggle("is-dirty-frozen", cls === "is-dirty-frozen");
    card.classList.toggle("is-rerun-error", cls === "is-rerun-error");
    card.classList.toggle("is-selected", selectedIds.indexOf(entry.id) >= 0);
  }

  function bindCardEvents(card, entry) {
    card.addEventListener("dblclick", (ev) => {
      if (ev.target.closest(".cg-node-toolbar, .cg-node-resize")) return;
      if (entry.kind === "script") beginInlineEdit(entry);
    });
  }

  function buildNodesDom() {
    clearNodesDom();
    if (!nodesEl) return;
    laid.forEach((entry) => {
      const card = buildNodeCard(entry);
      nodesEl.append(card);
      nodeCards[entry.id] = { card: card, entry: entry };
    });
  }

  // ---------- 连线（SVG 贝塞尔） ----------

  function drawEdgesDom() {
    if (!edgesSvg) return;
    edgesSvg.replaceChildren();
    let maxX = 0;
    let maxY = 0;
    edges.forEach((edge) => {
      const s = entryById(edge.from);
      const t = entryById(edge.to);
      if (!s || !t) return;
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", edgePath(s, t));
      path.setAttribute("class", "solid");
      path.setAttribute("stroke", LINK_COLORS.text);
      edgesSvg.append(path);
      maxX = Math.max(maxX, s.x + s.w, t.x + t.w);
      maxY = Math.max(maxY, s.y + s.h, t.y + t.h);
    });
    edgesSvg.setAttribute("width", String(maxX + 100));
    edgesSvg.setAttribute("height", String(maxY + 100));
  }

  // ---------- 分组包围框 ----------

  function drawGroupsDom() {
    if (!groupsEl) return;
    groupsEl.replaceChildren();
    groupViews = [];
    if (!groups.length) return;
    const boxes = computeGroupBoxes(laid, groups);
    boxes.forEach((box, i) => {
      if (!box.memberIds.length) return;
      const g = el("div", "cg-group");
      const color = GROUP_COLORS[i % GROUP_COLORS.length];
      g.style.left = box.x + "px";
      g.style.top = box.y + "px";
      g.style.width = box.w + "px";
      g.style.height = box.h + "px";
      g.style.borderColor = color;
      const label = el("div", "cg-group-label", box.title);
      label.style.background = color;
      g.append(label);
      groupsEl.append(g);
      groupViews.push({ id: box.id, el: g });
    });
  }

  // ---------- 视图变换 ----------

  function applyViewTransform() {
    if (contentEl) {
      contentEl.style.transform = "translate(" + view.x + "px," + view.y + "px) scale(" + view.scale + ")";
    }
    syncZoomControls();
    if (minimap && minimap.el) renderMinimap();
  }

  function syncZoomControls() {
    const slider = document.querySelector("#cg-zoom-slider");
    const label = document.querySelector("#cg-zoom-label");
    const pct = Math.round(view.scale * 100);
    if (slider && String(slider.value) !== String(pct)) slider.value = String(pct);
    if (label) label.textContent = pct + "%";
  }

  function renderMinimap() {
    if (!minimap || !minimap.el) return;
    const bounds = computeBounds(laid);
    const w = minimap.w;
    const h = minimap.h;
    const world = bounds
      ? { minX: bounds.minX, minY: bounds.minY, width: Math.max(1, bounds.width), height: Math.max(1, bounds.height) }
      : { minX: 0, minY: 0, width: 1, height: 1 };
    const s = Math.min(w / world.width, h / world.height);
    minimap._s = s;
    minimap._world = world;
    minimap.nodes.replaceChildren();
    laid.forEach((e) => {
      const dot = el("div", "cg-minimap-node");
      dot.style.left = ((e.x - world.minX) * s) + "px";
      dot.style.top = ((e.y - world.minY) * s) + "px";
      dot.style.width = Math.max(2, e.w * s) + "px";
      dot.style.height = Math.max(2, e.h * s) + "px";
      minimap.nodes.append(dot);
    });
    const vw = viewportSize().width;
    const vh = viewportSize().height;
    const vx = (-view.x / view.scale) - world.minX;
    const vy = (-view.y / view.scale) - world.minY;
    minimap.viewport.style.left = (vx * s) + "px";
    minimap.viewport.style.top = (vy * s) + "px";
    minimap.viewport.style.width = Math.max(4, (vw / view.scale) * s) + "px";
    minimap.viewport.style.height = Math.max(4, (vh / view.scale) * s) + "px";
  }

  function onMinimapPointerDown(event) {
    if (!minimap || !minimap._world) return;
    event.preventDefault();
    const rect = minimap.el.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    const s = minimap._s;
    const wx = px / s + minimap._world.minX;
    const wy = py / s + minimap._world.minY;
    const vw = viewportSize().width;
    const vh = viewportSize().height;
    setView({ x: vw / 2 - wx * view.scale, y: vh / 2 - wy * view.scale });
  }

  // ---------- 内联编辑（双击文本，提交走 canvas.patch） ----------

  function beginInlineEdit(entry) {
    const rec = nodeCards[entry.id];
    if (!rec) return;
    const body = rec.card.querySelector(".cg-node-body");
    if (!body) return;
    const ta = document.createElement("textarea");
    ta.className = "cg-inline-edit";
    ta.spellcheck = false;
    ta.value = entry.text || "";
    body.replaceChildren(ta);
    ta.focus();
    let done = false;
    const finish = (commit) => {
      if (done) return;
      done = true;
      const text = ta.value;
      if (commit && text !== (entry.text || "")) {
        if (entry.local) {
          overlay.local[entry.id].text = text;
          saveOverlay();
          render();
        } else {
          submit(entry.id, text);
        }
      } else {
        render();
      }
    };
    ta.addEventListener("keydown", (ev) => {
      ev.stopPropagation();
      if (ev.key === "Escape") finish(false);
      else if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) finish(true);
    });
    ta.addEventListener("blur", () => finish(true));
  }

  // ---------- 交互：指针 ----------

  function onWrapPointerDown(event) {
    if (!projectId || event.button !== 0) return;
    const target = event.target;
    if (!target || !(target instanceof Element)) return;
    if (target.closest("#canvas-inspector, .cg-toolbar, .cg-zoom-panel, .cg-minimap, .cg-lightbox")) return;
    const resize = target.closest(".cg-node-resize");
    if (resize) { startResize(event, resize); return; }
    const card = target.closest(".cg-node");
    if (card) { startNodePointer(event, card); return; }
    if (event.ctrlKey || event.metaKey) { startMarquee(event); return; }
    startPan(event);
  }

  function startPan(event) {
    event.preventDefault();
    drag = {
      type: "pan",
      startX: event.clientX, startY: event.clientY,
      origView: { x: view.x, y: view.y },
      before: captureSnapshot(), moved: false,
    };
    if (wrapEl) wrapEl.classList.add("cg-panning");
  }

  function startResize(event, handle) {
    const card = handle.closest(".cg-node");
    const id = card && card.dataset.id;
    const entry = id ? entryById(id) : null;
    if (!entry) return;
    event.preventDefault();
    setSelection([id], id);
    drag = {
      type: "resize", id: id,
      startX: event.clientX, startY: event.clientY,
      origW: entry.w, origH: entry.h,
      before: captureSnapshot(), moved: false,
    };
  }

  function startNodePointer(event, card) {
    const id = card.dataset.id;
    event.preventDefault();
    if (event.ctrlKey || event.metaKey) {
      if (selectedIds.indexOf(id) >= 0) {
        setSelection(selectedIds.filter((x) => x !== id), selectedIds[selectedIds.length - 1] || "");
      } else {
        setSelection(selectedIds.concat([id]), id);
      }
    } else if (event.shiftKey) {
      if (selectedIds.indexOf(id) < 0) setSelection(selectedIds.concat([id]), id);
    } else {
      if (selectedIds.indexOf(id) < 0) setSelection([id], id);
    }
    const ids = selectedIds.filter((x) => entryById(x));
    const orig = {};
    ids.forEach((x) => { const e = entryById(x); orig[x] = { x: e.x, y: e.y }; });
    drag = {
      type: "move", ids: ids,
      startX: event.clientX, startY: event.clientY,
      orig: orig, before: captureSnapshot(), moved: false,
    };
  }

  function startMarquee(event) {
    event.preventDefault();
    const rect = wrapEl.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    drag = { type: "marquee", startX: x, startY: y, moved: false };
    if (!marqueeEl) {
      marqueeEl = el("div", "cg-marquee");
      wrapEl.append(marqueeEl);
    }
    marqueeEl.style.display = "block";
    marqueeEl.style.left = x + "px";
    marqueeEl.style.top = y + "px";
    marqueeEl.style.width = "0px";
    marqueeEl.style.height = "0px";
  }

  function onWindowPointerMove(event) {
    if (!drag) return;
    const dx = event.clientX - drag.startX;
    const dy = event.clientY - drag.startY;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (drag.type === "pan") {
      view.x = drag.origView.x + dx;
      view.y = drag.origView.y + dy;
      applyViewTransform();
    } else if (drag.type === "move") {
      const s = view.scale;
      drag.ids.forEach((id) => {
        const e = entryById(id);
        if (!e) return;
        e.x = drag.orig[id].x + dx / s;
        e.y = drag.orig[id].y + dy / s;
        const rec = nodeCards[id];
        if (rec) applyCardGeometry(rec.card, e);
      });
      drawEdgesDom();
      drawGroupsDom();
      renderMinimap();
    } else if (drag.type === "resize") {
      const e = entryById(drag.id);
      if (e) {
        const s = view.scale;
        e.w = Math.max(MIN_NODE_W, drag.origW + dx / s);
        e.h = Math.max(MIN_NODE_H, drag.origH + dy / s);
        const rec = nodeCards[drag.id];
        if (rec) applyCardGeometry(rec.card, e);
        drawEdgesDom();
        drawGroupsDom();
      }
    } else if (drag.type === "marquee") {
      if (!marqueeEl || !wrapEl) return;
      const rect = wrapEl.getBoundingClientRect();
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      const left = Math.min(drag.startX, x);
      const top = Math.min(drag.startY, y);
      marqueeEl.style.left = left + "px";
      marqueeEl.style.top = top + "px";
      marqueeEl.style.width = Math.abs(x - drag.startX) + "px";
      marqueeEl.style.height = Math.abs(y - drag.startY) + "px";
    }
  }

  function onWindowPointerUp() {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (wrapEl) wrapEl.classList.remove("cg-panning");
    if (d.type === "pan") {
      if (d.moved) { commitUndo(d.before); saveOverlay(); }
      else setSelection([], "");
    } else if (d.type === "move") {
      if (d.moved) {
        d.ids.forEach((id) => {
          const e = entryById(id);
          if (e) commitGeometry(id, e.x, e.y, e.w, e.h);
        });
        commitUndo(d.before);
        saveOverlay();
      }
    } else if (d.type === "resize") {
      if (d.moved) {
        const e = entryById(d.id);
        if (e) commitGeometry(d.id, e.x, e.y, e.w, e.h);
        commitUndo(d.before);
        saveOverlay();
      }
    } else if (d.type === "marquee") {
      finalizeMarquee(d);
    }
  }

  function finalizeMarquee(d) {
    // 先读框选矩形（世界坐标换算），再复位 marquee 元素。
    const mw = marqueeEl ? (parseFloat(marqueeEl.style.width) || 0) : 0;
    const mh = marqueeEl ? (parseFloat(marqueeEl.style.height) || 0) : 0;
    const ml = marqueeEl ? (parseFloat(marqueeEl.style.left) || 0) : 0;
    const mt = marqueeEl ? (parseFloat(marqueeEl.style.top) || 0) : 0;
    if (marqueeEl) {
      marqueeEl.style.display = "none";
      marqueeEl.style.width = "0px";
      marqueeEl.style.height = "0px";
    }
    if (!d.moved) { setSelection([], ""); return; }
    const sx = (d.startX - view.x) / view.scale;
    const sy = (d.startY - view.y) / view.scale;
    const ex = (ml + mw - view.x) / view.scale;
    const ey = (mt + mh - view.y) / view.scale;
    const minX = Math.min(sx, ex);
    const maxX = Math.max(sx, ex);
    const minY = Math.min(sy, ey);
    const maxY = Math.max(sy, ey);
    const ids = laid.filter((e) => {
      return e.x < maxX && e.x + e.w > minX && e.y < maxY && e.y + e.h > minY;
    }).map((e) => e.id);
    setSelection(ids, ids.length ? ids[ids.length - 1] : "");
  }

  // ---------- 交互：键盘（仅 Pro 画布视图且非输入框聚焦） ----------

  function isEditableTarget(target) {
    if (!target) return false;
    const tag = (target.tagName || "").toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
  }

  function canvasKeysActive() {
    return !!projectId && !!wrapEl && !wrapEl.classList.contains("hidden") && !busy;
  }

  function onKeyDown(event) {
    if (!canvasKeysActive()) return;
    if (isEditableTarget(event.target)) return;
    const key = event.key;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && key.toLowerCase() === "a") {
      event.preventDefault();
      setSelection(Object.keys(nodeCards), "");
      return;
    }
    if (key === "Escape") {
      event.preventDefault();
      setSelection([], "");
      closeLightbox();
      return;
    }
    if (mod && key.toLowerCase() === "c") { copySelection(); return; }
    if (mod && key.toLowerCase() === "v") { pasteClipboard(); return; }
    if (key === "Delete" || key === "Backspace") { event.preventDefault(); deleteSelection(); return; }
    if (mod && key.toLowerCase() === "z") {
      event.preventDefault();
      if (event.shiftKey) redo(); else undo();
      return;
    }
    if (mod && key.toLowerCase() === "y") { event.preventDefault(); redo(); return; }
  }

  // ---------- 交互：选择 / CRUD / 恢复 ----------

  function setSelection(ids, primaryId) {
    selectedIds = Array.isArray(ids) ? ids.slice() : [];
    if (selectedIds.indexOf(primaryId) < 0) primaryId = selectedIds.length ? selectedIds[selectedIds.length - 1] : "";
    selectedId = primaryId || "";
    Object.keys(nodeCards).forEach((id) => {
      const rec = nodeCards[id];
      if (rec) rec.card.classList.toggle("is-selected", selectedIds.indexOf(id) >= 0);
    });
    renderInspector();
    if (deps && typeof deps.onSelect === "function") deps.onSelect(selectedId);
  }

  function select(id) {
    if (!id) { setSelection([], ""); return; }
    setSelection([id], id);
  }

  function copySelection() {
    clipboard = selectedIds.map((id) => {
      const e = entryById(id);
      if (!e) return null;
      return { kind: e.kind, text: e.text, specRef: e.specRef, title: e.title, revision: e.revision, w: e.w, h: e.h, x: e.x, y: e.y };
    }).filter(Boolean);
  }

  function pasteClipboard() {
    if (!clipboard.length) return;
    pushUndo();
    const newIds = [];
    clipboard.forEach((c) => {
      const id = localSeq();
      overlay.local[id] = {
        id: id,
        kind: c.kind,
        text: c.text,
        specRef: c.specRef,
        title: c.title,
        revision: c.revision,
        x: (c.x || 0) + 32,
        y: (c.y || 0) + 32,
        w: c.w || NODE_W,
        h: c.h || NODE_H,
      };
      newIds.push(id);
    });
    saveOverlay();
    render();
    setSelection(newIds, newIds[newIds.length - 1]);
  }

  function deleteSelection() {
    if (!selectedIds.length) return;
    pushUndo();
    selectedIds.forEach((id) => {
      if (overlay.local[id]) delete overlay.local[id];
      else overlay.hidden[id] = true;
    });
    edges.forEach((e) => {
      if (selectedIds.indexOf(e.from) >= 0 || selectedIds.indexOf(e.to) >= 0) {
        overlay.hiddenLinks[e.from + ">" + e.to] = true;
      }
    });
    setSelection([], "");
    saveOverlay();
    render();
  }

  function restoreNodes() {
    if (!projectId) return;
    pushUndo();
    overlay.hidden = {};
    overlay.hiddenLinks = {};
    saveOverlay();
    render();
  }

  function resetLayout() {
    if (!projectId) return;
    pushUndo();
    overlay.geom = {};
    overlay.hidden = {};
    overlay.hiddenLinks = {};
    view.x = 0; view.y = 0; view.scale = 1;
    saveOverlay();
    render();
    fit();
  }

  // ---------- 渲染 ----------

  function render() {
    ensureDom();
    ensureControls();
    clearOverlays();
    const pro = !!projectId;
    setControlsVisible(pro);

    if (!pro) {
      // Basic（fast）：app.js 的 .wf-node 拥有 #canvas-nodes，本画布不碰，只隐藏控件。
      renderInspector();
      return;
    }

    if (!busy && !errorText && order.length === 0) {
      clearNodesDom();
      if (wrapEl) wrapEl.append(el("p", "canvas-empty", "画布还没有节点。会按 spec 物化剧本 / 资产 / 镜头。"));
      renderInspector();
      return;
    }

    laid = effectiveEntries();
    edges = visibleEdges(laid);
    buildNodesDom();
    drawEdgesDom();
    drawGroupsDom();
    applyViewTransform();

    if (wrapEl && statusText) wrapEl.append(el("p", "canvas-status", statusText));
    if (wrapEl && errorText) wrapEl.append(el("p", "canvas-error", errorText));

    renderInspector();
  }

  // ---------- 检查器（挂 #canvas-inspector，固定右侧栏，不随画布平移缩放） ----------

  function inspectorEmpty(title, note) {
    const box = el("div", "insp-empty");
    box.append(el("b", null, title || "节点检查器"));
    if (note) box.append(el("p", null, note));
    return box;
  }

  function revisionBadge(entry) {
    const rev = entry.revision == null ? 0 : entry.revision;
    let cls = "insp-rev";
    let text = "修订 " + rev;
    if (dirty && dirty.sourceId === entry.id) {
      if (dirty.rerun_error) {
        cls += " error";
        text = "重跑没起来";
      } else if (dirty.changed) {
        cls += " changed";
        text = "已改 · 修订 " + (dirty.revision != null ? dirty.revision : rev);
      }
    }
    return el("span", cls, text);
  }

  function renderInspector() {
    const host = inspectorEl();
    if (!host) return;
    host.replaceChildren();

    const node = selectedId ? nodes[selectedId] : null;
    const entry = selectedId ? entryById(selectedId) : null;

    if (!entry) {
      host.append(inspectorEmpty("节点检查器", "点画布上的节点，在这里查看与修改它的正文。提交后只会重跑受影响的下游。"));
      return;
    }

    if (entry.local) {
      const head = el("div", "insp-head");
      head.append(el("b", "insp-title", nodeTitle(entry)));
      head.append(el("span", "kind", kindLabel(entry.kind)));
      head.append(el("span", "insp-spec", "本地标注"));
      host.append(head);
      host.append(el("p", "insp-prov", "▸ 本地标注节点：粘贴产生的视图层节点，不会写回后端 spec。"));
      host.append(el("pre", "insp-local-text", entry.text || "（空）"));
      const actions = el("div", "insp-actions");
      const del = el("button", "insp-revert", "删除标注");
      del.type = "button";
      del.addEventListener("click", () => {
        pushUndo();
        delete overlay.local[entry.id];
        setSelection([], "");
        saveOverlay();
        render();
      });
      actions.append(del);
      host.append(actions);
      return;
    }

    const head = el("div", "insp-head");
    head.append(el("b", "insp-title", nodeTitle(entry)));
    head.append(el("span", "kind", kindLabel(entry.kind)));
    if (entry.specRef) head.append(el("span", "insp-spec", "spec_ref " + entry.specRef));
    head.append(revisionBadge(entry));
    host.append(head);

    const prov = provSummary(entry.provenance);
    if (prov) host.append(el("p", "insp-prov", "▸ 谱系：" + prov));

    const area = document.createElement("textarea");
    area.className = "insp-text";
    area.rows = 14;
    area.spellcheck = false;
    area.value = String(node.text || "");
    host.append(area);

    const actions = el("div", "insp-actions");
    const submitBtn = el("button", "insp-submit", "提交修改");
    submitBtn.type = "button";
    const revertBtn = el("button", "insp-revert", "回滚");
    revertBtn.type = "button";
    submitBtn.addEventListener("click", () => submit(selectedId, area.value));
    revertBtn.addEventListener("click", () => revert(selectedId));
    actions.append(submitBtn, revertBtn);
    host.append(actions);

    if (errorText) host.append(el("p", "insp-status error", errorText));
    else if (statusText) host.append(el("p", "insp-status ok", statusText));
  }

  // ---------- 数据流 ----------

  async function load() {
    if (!projectId) {
      nodes = {};
      order = [];
      groups = [];
      setSelection([], "");
      dirty = null;
      render();
      return;
    }
    busy = true;
    errorText = "";
    render();
    const token = ++loadToken;
    try {
      const result = await callRpc(GET_METHOD, { id: projectId });
      if (token !== loadToken) return;
      nodes = (result && result.nodes) || {};
      order = Object.keys(nodes).sort(compareNodeIds);
      groups = (result && Array.isArray(result.groups)) ? result.groups : [];
      if (selectedId && !nodes[selectedId]) setSelection([], "");
      busy = false;
      render();
      if (!fittedOnce) {
        const vp = viewportSize();
        if (vp.width && vp.height) {
          fittedOnce = true;
          const saved = overlay.view;
          if (saved && (saved.x !== 0 || saved.y !== 0 || saved.scale !== 1)) {
            view.x = saved.x; view.y = saved.y; view.scale = saved.scale;
            applyViewTransform();
          } else {
            fit();
          }
        }
      }
    } catch (error) {
      if (token !== loadToken) return;
      if (authError(error)) { busy = false; render(); return; }
      errorText = describeTierError(error);
      busy = false;
      render();
    }
  }

  function applyPatchResult(result, sourceId) {
    dirty = {
      sourceId: sourceId || selectedId || "",
      changed: !!(result && result.changed),
      stages: (result && Array.isArray(result.dirty)) ? result.dirty : [],
      rerun: result && result.rerun ? String(result.rerun) : null,
      rerun_error: result && result.rerun_error ? String(result.rerun_error) : null,
      revision: result && result.revision != null ? result.revision : null,
    };
    statusText = describePatchResult(result);
    render();
  }

  function clearDirty() {
    dirty = null;
    statusText = "";
    render();
  }

  async function submit(nodeId, text) {
    const id = nodeId || selectedId;
    const node = nodes[id];
    if (!projectId || !id || busy || !node) return;
    const newText = text == null ? String(node.text || "") : String(text);
    if (newText === String(node.text || "")) {
      statusText = "没有变化，未重跑";
      errorText = "";
      render();
      return;
    }
    busy = true;
    statusText = "";
    errorText = "";
    const token = ++loadToken;
    try {
      const result = await callRpc(PATCH_METHOD, { id: projectId, node_id: id, text: newText });
      if (token !== loadToken) return;
      applyPatchResult(result, id);
      notifySaved();
      busy = false;
      await load();
    } catch (error) {
      if (token !== loadToken) return;
      if (authError(error)) { busy = false; render(); return; }
      errorText = describeTierError(error);
      busy = false;
      render();
    }
  }

  async function revert(nodeId) {
    const id = nodeId || selectedId;
    if (!projectId || !id || busy) return;
    busy = true;
    statusText = "";
    errorText = "";
    const token = ++loadToken;
    try {
      const result = await callRpc(REVERT_METHOD, { id: projectId, node_id: id });
      if (token !== loadToken) return;
      statusText = result && result.reverted ? "已回滚到上一次修改前。" : "没有可回滚的修改。";
      clearDirty();
      notifySaved();
      busy = false;
      await load();
    } catch (error) {
      if (token !== loadToken) return;
      if (authError(error)) { busy = false; render(); return; }
      errorText = describeTierError(error);
      busy = false;
      render();
    }
  }

  // ---------- 导航（映射到 contentEl 的 translate + scale） ----------
  // 约定：screen = world * scale + view.{x,y}，即 world = (screen - view.{x,y}) / scale。

  function fit() {
    const vp = viewportSize();
    if (!vp.width || !vp.height) return;
    const v = fitView(laid, vp);
    view.scale = v.scale;
    view.x = v.x;
    view.y = v.y;
    applyViewTransform();
  }

  function locate(id) {
    const entry = entryById(id);
    if (!entry) return;
    const vp = viewportSize();
    const p = locateView(entry, vp, view.scale);
    view.x = p.x;
    view.y = p.y;
    applyViewTransform();
  }

  function zoomBy(factor, clientX, clientY) {
    const next = clampScale(view.scale * factor);
    if (next === view.scale) { syncZoomControls(); return; }
    const wrap = wrapEl;
    let px;
    let py;
    if (wrap && clientX != null && clientY != null) {
      const rect = wrap.getBoundingClientRect();
      px = clientX - rect.left;
      py = clientY - rect.top;
    } else {
      px = wrap ? wrap.clientWidth / 2 : 0;
      py = wrap ? wrap.clientHeight / 2 : 0;
    }
    const worldX = (px - view.x) / view.scale;
    const worldY = (py - view.y) / view.scale;
    view.scale = next;
    view.x = px - worldX * next;
    view.y = py - worldY * next;
    applyViewTransform();
  }

  function panBy(dx, dy) {
    // 屏幕位移直接累加到内容层 translate（无限画布，不钳制平移范围）。
    view.x += dx;
    view.y += dy;
    applyViewTransform();
  }

  function setView(next) {
    if (!next || typeof next !== "object") return;
    if (next.scale != null) view.scale = clampScale(next.scale);
    if (next.x != null) view.x = next.x;
    if (next.y != null) view.y = next.y;
    applyViewTransform();
  }

  function getView() {
    return { x: view.x, y: view.y, scale: view.scale };
  }

  // ---------- 生命周期 ----------

  function configure(depsIn) {
    deps = depsIn || {};
    ensureDom();
    ensureControls();
    bindCanvasEvents();
  }

  function sync(project) {
    const pro = !!(project && project.id && project.mode !== "fast");
    const pid = pro ? project.id : "";
    if (pid !== projectId) {
      projectId = pid;
      nodes = {};
      order = [];
      groups = [];
      setSelection([], "");
      dirty = null;
      statusText = "";
      errorText = "";
      fittedOnce = false;
      laid = [];
      edges = [];
      undoStack = [];
      redoStack = [];
      overlay = emptyOverlay();
      view = { x: 0, y: 0, scale: 1 };
      if (pid) {
        overlay = loadOverlay();
        view = Object.assign({ x: 0, y: 0, scale: 1 }, overlay.view || {});
        load();
      } else {
        render();
      }
    }
  }

  function state() {
    return {
      projectId: projectId,
      busy: busy,
      nodeCount: order.length,
      hasNodes: laid.length > 0,
      selectedId: selectedId,
      statusText: statusText,
      errorText: errorText,
      view: getView(),
      dirty: dirty ? { sourceId: dirty.sourceId, changed: dirty.changed, stages: dirty.stages.slice() } : null,
    };
  }

  function cardImage(id) {
    const rec = nodeCards[id];
    if (!rec) return false;
    const img = rec.card.querySelector("img.cg-node-img");
    return !!(img && img.src && (img.naturalWidth || img.complete));
  }

  return {
    // 纯函数（可测）
    kindLabel: kindLabel,
    dirtyLabel: dirtyLabel,
    specRef: specRef,
    nodeSeq: nodeSeq,
    compareNodeIds: compareNodeIds,
    rerunCapableKind: rerunCapableKind,
    isMaterialized: isMaterialized,
    isPlaceholder: isPlaceholder,
    isSolidEdge: isSolidEdge,
    edgeStyle: edgeStyle,
    edgePath: edgePath,
    deriveEdges: deriveEdges,
    buildGraphModel: buildGraphModel,
    layoutGraph: layoutGraph,
    layoutGrouped: layoutGrouped,
    computeGroupBoxes: computeGroupBoxes,
    groupByKind: groupByKind,
    dirtyClassForStage: dirtyClassForStage,
    dirtyDownstreamText: dirtyDownstreamText,
    sourceChipText: sourceChipText,
    placeholderNote: placeholderNote,
    describePatchResult: describePatchResult,
    describeTierError: describeTierError,
    computeBounds: computeBounds,
    fitView: fitView,
    locateView: locateView,
    // 视图与数据流
    configure: configure,
    sync: sync,
    load: load,
    render: render,
    renderInspector: renderInspector,
    select: select,
    applyPatchResult: applyPatchResult,
    clearDirty: clearDirty,
    submit: submit,
    revert: revert,
    // 导航
    fit: fit,
    locate: locate,
    zoomBy: zoomBy,
    panBy: panBy,
    setView: setView,
    getView: getView,
    state: state,
    // QA/测试钩子（下划线前缀，非正式公开 API）：暴露 DOM 画布的内部状态，
    // 供浏览器验收脚本断言节点卡 / 连线 / 分组 / 视口 / 覆盖层。
    _debug: function () {
      return {
        projectId: projectId,
        nodeCount: order.length,
        visibleNodeCount: laid.length,
        cardCount: Object.keys(nodeCards).length,
        edgeCount: edges.length,
        groupCount: groupViews.length,
        view: getView(),
        selectedIds: selectedIds.slice(),
        drag: drag ? { type: drag.type, moved: drag.moved } : null,
        undoDepth: undoStack.length,
        redoDepth: redoStack.length,
        overlay: {
          hidden: Object.keys(overlay.hidden),
          local: Object.keys(overlay.local),
          geom: Object.keys(overlay.geom),
          hiddenLinks: Object.keys(overlay.hiddenLinks),
        },
        nodes: laid.map((e) => ({
          id: e.id, kind: e.kind, local: !!e.local,
          x: e.x, y: e.y, w: e.w, h: e.h, specRef: e.specRef || "",
          img: cardImage(e.id),
        })),
        groups: groupViews.map((g) => ({ id: g.id })),
      };
    },
  };
})();

if (typeof module !== "undefined" && module.exports) module.exports = CanvasGraph;
