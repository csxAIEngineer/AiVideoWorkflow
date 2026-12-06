"use strict";

// Pro 节点图画布（front/canvas-graph.js）测试。
//
// 逻辑与视图分离：画布把可测的纯逻辑放在 IIFE 顶部，测试从源码进 vm 上下文，
// 直接断言纯函数，不依赖 DOM / 真实后端（风格同 tests/test_fast_driver.js）。
// 视图层已从 LiteGraph 换成纯 DOM + SVG 画布，视图断言相应改为「源码特征 + DOM 容器」
// 断言（不再要求 LGraph / LGraphCanvas 引擎）。
//
// 覆盖：
//   - groupByKind()：节点按 kind 分组；
//   - isSolidEdge() / edgeStyle() / deriveEdges()：script→asset/shot 实线，
//     image/clip/join/brief/scene 相关边一律虚线（不许画假五段链）；
//   - dirtyLabel() / dirtyClassForStage() / dirtyDownstreamText()：脏集阶段名 →
//     中文 + 样式类（会重跑 is-dirty vs 只落盘 is-dirty-frozen）；
//   - describePatchResult() / describeTierError() / placeholderNote()：changed:false、
//     rerun_error、403、尚未物化标注；
//   - fitView()：适应画面的缩放边界（0 节点 / 1 节点 / 超宽）；
//   - DOM 画布接线：查询 #canvas-wrap / #canvas-nodes / #canvas-edges，content 层
//     transform、只渲染 solid 实边与真实节点（剔除占位）、localStorage 持久化、视图级隐藏。

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const assert = require("assert");

const source = fs.readFileSync(path.join(__dirname, "..", "front", "canvas-graph.js"), "utf8");

function loadGraph() {
  const context = {
    Object, String, JSON, Promise, Array, Math, Boolean, Number,
    parseInt, isNaN, console,
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  const graph = context.CanvasGraph;
  assert.ok(graph, "canvas-graph.js should export CanvasGraph");
  return graph;
}

function testGroupByKind() {
  const graph = loadGraph();
  const nodes = {
    "shot:6": { kind: "shot", text: "S01" },
    "asset:3": { kind: "asset", text: "图2" },
    "script:1": { kind: "script", text: "剧本" },
    "asset:2": { kind: "asset", text: "图1" },
  };
  const groups = graph.groupByKind(nodes);
  const kinds = Array.from(groups.map((g) => g.kind));
  assert.deepStrictEqual(kinds, ["script", "asset", "shot"], "组按节点 id 稳定顺序出现");
  const assetGroup = groups.find((g) => g.kind === "asset");
  assert.deepStrictEqual(Array.from(assetGroup.ids), ["asset:2", "asset:3"], "同 kind 内按 id 排序");
  assert.strictEqual(groups.length, 3, "三个 kind 分三组");
}

function testEdgeSolidVsDashed() {
  const graph = loadGraph();

  // 实线：今天唯二的真实派生边。
  assert.strictEqual(graph.isSolidEdge("script", "asset"), true, "script→asset 实线");
  assert.strictEqual(graph.isSolidEdge("script", "shot"), true, "script→shot 实线");
  assert.strictEqual(graph.edgeStyle("script", "asset"), "solid", "script→asset 样式实线");

  // 虚线：image / clip / join / brief / scene 相关边全是占位虚线。
  ["image", "clip", "join", "brief", "scene"].forEach((kind) => {
    assert.strictEqual(graph.isSolidEdge("script", kind), false, "script→" + kind + " 虚线");
    assert.strictEqual(graph.isSolidEdge(kind, "shot"), false, kind + "→shot 虚线");
  });
  assert.strictEqual(graph.isSolidEdge("asset", "image"), false, "asset→image 虚线占位");
  assert.strictEqual(graph.isSolidEdge("shot", "clip"), false, "shot→clip 虚线占位");
  assert.strictEqual(graph.isSolidEdge("clip", "join"), false, "clip→join 虚线占位");
  assert.strictEqual(graph.isSolidEdge("join", "film"), false, "join→film 虚线占位");
  assert.strictEqual(graph.edgeStyle("asset", "image"), "ghost", "asset→image 样式虚线");

  // 绝不画假的五段链：storyboard 不是节点 kind，script→storyboard / storyboard→shot 不能是实线。
  assert.strictEqual(graph.isSolidEdge("script", "storyboard"), false, "script→storyboard 不能是实线");
  assert.strictEqual(graph.isSolidEdge("storyboard", "image"), false, "storyboard→image 不能是实线");
}

function testDeriveEdges() {
  const graph = loadGraph();
  const nodes = {
    "script:1": { kind: "script" },
    "asset:2": { kind: "asset" },
    "shot:4": { kind: "shot" },
  };
  const model = graph.buildGraphModel(nodes);
  const solid = model.edges.filter((e) => e.solid);
  const dashed = model.edges.filter((e) => !e.solid);

  // 实边恰好是 script→asset 与 script→shot。
  assert.deepStrictEqual(
    Array.from(solid.map((e) => e.fromKind + ">" + e.toKind).sort()),
    ["script>asset", "script>shot"],
    "实边只有 script→asset / script→shot"
  );
  // 虚线占位只画 image→clip→join→film 单链，不画 asset×image / shot×clip 十字扇形。
  assert.deepStrictEqual(
    Array.from(dashed.map((e) => e.fromKind + ">" + e.toKind).sort()),
    ["clip>join", "image>clip", "join>film"],
    "占位边只有未来管线单链"
  );
  assert.strictEqual(dashed.some((e) => e.fromKind === "asset" || e.fromKind === "shot"), false,
    "占位边不从 asset/shot 扇出（去掉十字交叉乱线）");
  // 占位边不包含任何「分镜」节点（storyboard 不物化）。
  assert.strictEqual(dashed.some((e) => e.fromKind === "storyboard" || e.toKind === "storyboard"), false,
    "占位边不含 storyboard（不画假分镜链）");
  // 每个 edge 都带判定所需的 fromKind/toKind。
  assert.ok(solid.every((e) => e.from && e.to), "边带两端 id");
}

function testEdgePath() {
  const graph = loadGraph();
  const s = { x: 40, y: 100, w: 240, h: 150 };
  const t = { x: 400, y: 40, w: 240, h: 150 };
  const d = graph.edgePath(s, t);
  // 起点 = 源右缘中点 (280,175)，终点 = 目标左缘中点 (400,115)。
  assert.ok(d.indexOf("M 280 175") === 0, "路径从源右缘中点出发");
  assert.ok(d.indexOf("C ") > 0, "是三次贝塞尔而非直线");
  assert.ok(d.indexOf("400 115") > 0, "路径到目标左缘中点");
  // 控制点水平外推，保证曲线不斜穿中间节点。
  assert.ok(/C 340 175, 340 115/.test(d), "控制点水平外推 dx=60");
}

function testLayoutSeparatesRealAndGhost() {
  const graph = loadGraph();
  const nodes = {
    "script:1": { kind: "script" },
    "asset:2": { kind: "asset" },
    "asset:3": { kind: "asset" },
    "shot:4": { kind: "shot" },
  };
  const laid = graph.layoutGraph(graph.buildGraphModel(nodes).entries);
  const byId = {};
  laid.forEach((e) => { byId[e.id] = e; });

  // 真实节点与占位节点分列：script 在 col0，asset/shot 在 col1，占位在 col2。
  assert.strictEqual(byId["script:1"].x, 40, "剧本在 col0");
  assert.strictEqual(byId["asset:2"].x, 400, "资产在 col1");
  assert.strictEqual(byId["shot:4"].x, 400, "镜头在 col1");
  assert.strictEqual(byId["__placeholder__:image"].x, 760, "占位在 col2");

  // 剧本不再被 brief/scene 占位挤到下面：script.y 应接近资产/镜头组的垂直中心。
  const assetTop = byId["asset:2"].y;
  const shotBottom = byId["shot:4"].y + byId["shot:4"].h;
  const scriptCenter = byId["script:1"].y + byId["script:1"].h / 2;
  const groupCenter = (assetTop + shotBottom) / 2;
  assert.ok(Math.abs(scriptCenter - groupCenter) < 80, "剧本垂直居中对齐资产/镜头组");

  // 资产组在上、镜头组在下，不混堆。
  assert.ok(byId["shot:4"].y > byId["asset:3"].y, "镜头组在资产组下方");
  // 占位单链纵排：image 在 clip 上方。
  assert.ok(byId["__placeholder__:image"].y < byId["__placeholder__:clip"].y, "占位链 image→clip 纵排");
}

function testDirtyStageInfo() {
  const graph = loadGraph();

  // 阶段名 → 中文。
  assert.strictEqual(graph.dirtyLabel("asset"), "资产");
  assert.strictEqual(graph.dirtyLabel("storyboard"), "分镜");
  assert.strictEqual(graph.dirtyLabel("feed"), "投喂");
  assert.strictEqual(graph.dirtyLabel("clip"), "出镜");
  assert.strictEqual(graph.dirtyLabel("image"), "图片");
  assert.strictEqual(graph.dirtyLabel("script"), "剧本");
  assert.strictEqual(graph.dirtyLabel("unknown-stage"), "unknown-stage", "未知阶段原样返回");

  // 会重跑（script/asset/shot）→ is-dirty；只落盘 → is-dirty-frozen。
  assert.strictEqual(graph.dirtyClassForStage("asset"), "is-dirty");
  assert.strictEqual(graph.dirtyClassForStage("shot"), "is-dirty");
  assert.strictEqual(graph.dirtyClassForStage("script"), "is-dirty");
  assert.strictEqual(graph.dirtyClassForStage("image"), "is-dirty-frozen");
  assert.strictEqual(graph.dirtyClassForStage("clip"), "is-dirty-frozen");
  assert.strictEqual(graph.dirtyClassForStage("brief"), "is-dirty-frozen");
  assert.strictEqual(graph.dirtyClassForStage("scene"), "is-dirty-frozen");

  // 下游文案：会重跑带「将重跑」，只落盘带「暂不自动重跑」。
  assert.strictEqual(graph.dirtyDownstreamText("asset"), "受影响 · 将重跑资产");
  assert.strictEqual(graph.dirtyDownstreamText("clip"), "已落盘 · 暂不自动重跑");
  assert.strictEqual(graph.sourceChipText(3), "已改 · 修订 3");
}

function testDescribePatchResult() {
  const graph = loadGraph();

  const unchanged = graph.describePatchResult({ changed: false, dirty: [], revision: 0, rerun: null });
  assert.ok(unchanged.indexOf("没有变化") >= 0, "changed:false 提示未变化");
  assert.ok(unchanged.indexOf("未重跑") >= 0, "changed:false 提示未重跑");

  const rerunErr = graph.describePatchResult({
    changed: true, dirty: ["script"], revision: 3, rerun: null, rerun_error: "正在跑，稍后再试",
  });
  assert.ok(rerunErr.indexOf("已保存") >= 0, "rerun_error 仍提示已保存");
  assert.ok(rerunErr.indexOf("重跑没起来") >= 0, "rerun_error 提示重跑没起来");
  assert.ok(rerunErr.indexOf("正在跑，稍后再试") >= 0, "rerun_error 带出原始信息");

  const normal = graph.describePatchResult({
    changed: true, dirty: ["asset", "storyboard"], revision: 2, rerun: "asset",
  });
  assert.ok(normal.indexOf("已保存") >= 0, "正常结果含已保存");
  assert.ok(normal.indexOf("资产") >= 0 && normal.indexOf("分镜") >= 0, "正常结果含脏集中文");
}

function testDescribeTierError() {
  const graph = loadGraph();
  const raw = "当前是快出版本，不支持精修接口";
  const message = graph.describeTierError({ code: 403, message: raw });
  assert.ok(message.indexOf("快出") >= 0, "403 提示提到快出版本");
  assert.ok(message.indexOf("精修") >= 0, "403 提示提到精修");
  assert.notStrictEqual(message, raw, "403 是重写过的可读提示，不是原始报错");
  assert.strictEqual(graph.describeTierError({ code: 500, message: "boom" }), "boom", "非 403 保留原始信息");
  assert.strictEqual(graph.placeholderNote(), "尚未物化 · P1/P2 后接通", "占位节点标注未物化");
}

function testFitView() {
  const graph = loadGraph();
  const viewport = { width: 1000, height: 600 };

  // 0 节点：返回默认视图。
  const empty = graph.fitView([], viewport);
  assert.strictEqual(empty.scale, 1, "0 节点 scale=1");
  assert.strictEqual(empty.x, 0, "0 节点 x=0");
  assert.strictEqual(empty.y, 0, "0 节点 y=0");

  // 1 节点：居中，且 scale 不超过 maxScale。
  const one = graph.fitView([{ x: 0, y: 0, w: 200, h: 100 }], viewport);
  assert.ok(one.scale > 0 && one.scale <= 2, "1 节点 scale 有界");
  const cx = (viewport.width - 200 * one.scale) / 2;
  const cy = (viewport.height - 100 * one.scale) / 2;
  assert.ok(Math.abs(one.x - cx) < 1e-9, "1 节点水平居中");
  assert.ok(Math.abs(one.y - cy) < 1e-9, "1 节点垂直居中");

  // 超宽：fit 小于 minScale 时夹到 minScale，并左上对齐。
  const wide = graph.fitView([{ x: 0, y: 0, w: 10000, h: 100 }], viewport);
  assert.strictEqual(wide.scale, 0.25, "超宽夹到 minScale=0.25");
  assert.strictEqual(wide.x, 36, "超宽 x 左上对齐 + pad");
  assert.strictEqual(wide.y, 36, "超宽 y 左上对齐 + pad");

  // computeBounds 覆盖宽高。
  const bounds = graph.computeBounds([{ x: 10, y: 20, w: 100, h: 50 }]);
  assert.strictEqual(bounds.minX, 10);
  assert.strictEqual(bounds.minY, 20);
  assert.strictEqual(bounds.maxX, 110);
  assert.strictEqual(bounds.maxY, 70);
  assert.strictEqual(graph.computeBounds([]), null, "空 bounds 为 null");
}

function testLayoutGroupedBoxes() {
  const graph = loadGraph();
  const nodes = {
    "script:1": { kind: "script", params: { spec_ref: "script" } },
    "asset:2": { kind: "asset", params: { spec_ref: "图1" } },
    "asset:3": { kind: "asset", params: { spec_ref: "图2" } },
    "asset:7": { kind: "asset", params: { spec_ref: "图3" } }, // 不被任何组引用 → orphan
    "shot:4": { kind: "shot", params: { spec_ref: "S01" } },
    "shot:5": { kind: "shot", params: { spec_ref: "S02" } },
    "shot:6": { kind: "shot", params: { spec_ref: "S03" } },
  };
  const groups = [
    { id: "封装单元 1/2", title: "封装单元 1/2", shots: ["S01", "S02"], assets: ["图1"] },
    { id: "封装单元 2/2", title: "封装单元 2/2", shots: ["S03"], assets: ["图2"] },
  ];
  const model = graph.buildGraphModel(nodes);
  const result = graph.layoutGrouped(model.entries, groups);
  const laid = result.laid;
  const boxes = result.boxes;
  const byId = {};
  laid.forEach((e) => { byId[e.id] = e; });

  assert.strictEqual(boxes.length, 2, "两个 group 两个包围盒");

  // 组间不重叠（从左到右，右组左缘 >= 左组右缘）。
  assert.ok(boxes[1].x >= boxes[0].x + boxes[0].w, "组间水平不重叠");

  // script 在组外左侧。
  const script = byId["script:1"];
  assert.ok(script.x < boxes[0].x, "script 在所有 group 左侧（组外）");

  // 包围盒确实圈住成员节点（按实际节点位置 + 内边距）。
  const contained = (box, id) => {
    const e = byId[id];
    assert.ok(e.x >= box.x && e.x + e.w <= box.x + box.w, id + " 在包围盒水平范围内");
    assert.ok(e.y >= box.y && e.y + e.h <= box.y + box.h, id + " 在包围盒垂直范围内");
  };
  assert.ok(boxes[0].memberIds.indexOf("asset:2") >= 0, "组1 成员含 asset:2");
  assert.ok(boxes[0].memberIds.indexOf("shot:4") >= 0, "组1 成员含 shot:4");
  contained(boxes[0], "asset:2");
  contained(boxes[0], "shot:4");
  assert.ok(boxes[1].memberIds.indexOf("shot:6") >= 0, "组2 成员含 shot:6");
  contained(boxes[1], "shot:6");

  // orphan 资产不进任何组，排在所有 group 之后。
  const orphan = byId["asset:7"];
  boxes.forEach((b) => {
    assert.ok(b.memberIds.indexOf("asset:7") < 0, "orphan 资产不进任何组");
  });
  assert.ok(orphan.x > boxes[1].x + boxes[1].w, "orphan 排在所有 group 右侧");
}

function testComputeGroupBoxes() {
  const graph = loadGraph();
  const entries = [
    { id: "asset:2", specRef: "图1", x: 100, y: 50, w: 280, h: 240 },
    { id: "shot:3", specRef: "S01", x: 400, y: 60, w: 280, h: 240 },
  ];
  const groups = [{ id: "封装单元 1/1", title: "封装单元 1/1", shots: ["S01"], assets: ["图1"] }];
  const boxes = graph.computeGroupBoxes(entries, groups, 10);
  assert.strictEqual(boxes.length, 1, "一个 group 一个包围盒");
  const b = boxes[0];
  assert.deepStrictEqual(Array.from(b.memberIds), ["asset:2", "shot:3"], "成员按 assets 后 shots 顺序");
  // minX=100, maxX=400+280=680 → x=100-10=90, w=(680-100)+20=600。
  assert.strictEqual(b.x, 90, "包围盒左缘带内边距");
  assert.strictEqual(b.w, 600, "包围盒宽度覆盖两列");
  // minY=50, maxY=60+240=300 → y=50-10=40, h=(300-50)+20=270。
  assert.strictEqual(b.y, 40, "包围盒上缘带内边距");
  assert.strictEqual(b.h, 270, "包围盒高度覆盖最高节点");

  // 空成员组：不抛错、memberIds 为空。
  const empty = graph.computeGroupBoxes(entries, [{ id: "x", title: "x", shots: ["S99"], assets: [] }], 10);
  assert.strictEqual(empty[0].memberIds.length, 0, "无成员组返回空成员列表");
}

function testComputeGroupBoxesSharedAssets() {
  const graph = loadGraph();
  // 图1 被两个组共用：节点只能画一次，首次引用组拥有它，第二组不重复圈入 → 包围盒不重叠。
  const entries = [
    { id: "asset:1", specRef: "图1", x: 360, y: 40, w: 280, h: 240 },
    { id: "shot:2", specRef: "S01", x: 696, y: 40, w: 280, h: 240 },
    { id: "shot:3", specRef: "S02", x: 1048, y: 40, w: 280, h: 240 },
  ];
  const groups = [
    { id: "g1", title: "g1", shots: ["S01"], assets: ["图1"] },
    { id: "g2", title: "g2", shots: ["S02"], assets: ["图1"] },
  ];
  const boxes = graph.computeGroupBoxes(entries, groups, 10);
  assert.strictEqual(boxes.length, 2, "两个组两个包围盒");
  assert.deepStrictEqual(Array.from(boxes[0].memberIds), ["asset:1", "shot:2"], "图1 归属首个引用组");
  assert.deepStrictEqual(Array.from(boxes[1].memberIds), ["shot:3"], "第二组只圈自己的镜头，不重复圈图1");
  assert.ok(boxes[1].x >= boxes[0].x + boxes[0].w, "共用资产不导致包围盒重叠");
}

function testInspectorRenderOutlet() {
  const graph = loadGraph();
  // 检查器渲染出口必须存在且导出，供 render() 每次刷新时保持 #canvas-inspector 有内容。
  assert.strictEqual(typeof graph.renderInspector, "function", "canvas-graph 应导出 renderInspector");
  // 挂载目标是 #canvas-inspector（右侧固定侧栏，不随画布平移缩放），而非 #canvas-nodes。
  assert.ok(source.includes('document.querySelector("#canvas-inspector")'), "应查询 #canvas-inspector");
  assert.ok(/function renderInspector\(\)\s*\{[^]*?inspectorEl\(\)/.test(source), "renderInspector 通过 inspectorEl 取 #canvas-inspector");
  assert.ok(!/function renderInspector\(\)\s*\{[^]*?nodesEl\(\)/.test(source),
    "renderInspector 不得把内容写进 #canvas-nodes");
}

function testDomCanvasWiring() {
  // 视图层换成纯 DOM + SVG 画布（干净室复刻 infinite-canvas，不再依赖 LiteGraph）。
  assert.ok(!source.includes("new LGraphCanvas"), "视图层不应再创建 LGraphCanvas");
  assert.ok(!source.includes("new LGraph"), "视图层不应再创建 LGraph");
  assert.ok(source.includes('document.querySelector("#canvas-wrap")'), "应查询 #canvas-wrap 视口层");
  assert.ok(source.includes('document.querySelector("#canvas-nodes")'), "应查询 #canvas-nodes 节点卡容器");
  assert.ok(source.includes('document.querySelector("#canvas-edges")'), "应查询 #canvas-edges SVG 连线层");
  assert.ok(source.includes('document.querySelector("#canvas-groups")'), "应查询 #canvas-groups 分组框容器");
  // 内容层用 transform(translate+scale) 驱动视图（平移 + 缩放）。
  assert.ok(/\.style\.transform\s*=/.test(source), "应设置内容层 style.transform");
  // 只画真实派生边：视图层把派生边过滤成 solid，占位链不参与渲染。
  assert.ok(source.includes("filter((e) => e.solid)"), "视图层应只连真实派生边");
  assert.ok(source.includes("filter((e) => !e.placeholder)"), "视图层应只渲染真实节点（剔除占位）");
  // 坐标/尺寸/视口持久化 localStorage + 视图级 hidden overlay（删除=隐藏，不入后端）。
  assert.ok(source.includes("localStorage"), "应持久化坐标/视口到 localStorage");
  assert.ok(/overlay\.hidden/.test(source), "应有视图级 hidden overlay（删除=隐藏 spec 节点）");
  // 撤销/重做栈 + 视图级 CRUD（复制粘贴删除恢复）。
  assert.ok(/undoStack/.test(source) && /redoStack/.test(source), "应有前端撤销/重做栈");
  assert.ok(source.includes("hiddenLinks"), "连线删除也应走视图级 overlay");
}

(async () => {
  testGroupByKind();
  testEdgeSolidVsDashed();
  testDeriveEdges();
  testEdgePath();
  testLayoutSeparatesRealAndGhost();
  testDirtyStageInfo();
  testDescribePatchResult();
  testDescribeTierError();
  testFitView();
  testLayoutGroupedBoxes();
  testComputeGroupBoxes();
  testComputeGroupBoxesSharedAssets();
  testInspectorRenderOutlet();
  testDomCanvasWiring();
  console.log("ok 14 test_canvas_graph checks");
})().catch((error) => { console.error(error); process.exit(1); });
