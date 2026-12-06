# 画布节点模型（canvas node model）—— Pro P0 的可寻址工件层

配套：`docs/basic-pro-architecture.md` §2 L2 / §4 P0。落地文件：`end/canvas.py`（纯数据层，只 import stdlib，
不注册 RPC、不调模型、不读 tier/mode），配合 `end/server.py` 的 `canvas.*` RPC handler。

本文只描述**已经落地**的模型与规则，行号以当前工作区 `end/canvas.py` / `end/server.py` 为准。

## 1. 定位与边界

`end/canvas.py` 是「无限画布」的纯数据地基：一个**可寻址工件图**。它回答三件事：

1. 每个工件有一个**稳定 id**（`"kind:seq"`），跨读、跨删、跨重跑都不复用；
2. 每个工件带**来源谱系**（provenance）与**内容版本**（revision），改动可追、可回滚；
3. 定向改一个节点后，能算出**哪些下游阶段受影响**（脏集）。

它**不做**的事：不决定怎么重跑（rerun 归 `end/server.py` 的 RPC 层与既有 `end/rerun.py`）、
不调模型、不读 `project["mode"]`、不判 tier。因此它是 L2 控制面的纯模块，不给内核（L1）加依赖边。

## 2. 节点模型与落盘结构

一个画布是纯 dict（`end/canvas.py:8-10`）：

```python
{"nodes": {node_id: node}, "history": [record], "next_seq": int}
```

落盘文件是 `<项目目录>/canvas.json`（`end/canvas.py:64-65`），原子写（先写 `.tmp` 再 `replace`，
`save_canvas` :128-135）。`load_canvas`（:93-125）**永不抛错**：文件缺失/损坏/顶层非对象 → 返回空图。

每个节点（`new_node`，`end/canvas.py:138-162`）：

```python
{
  "id": "script:1",        # "<kind>:<seq>"，稳定、项目内唯一
  "kind": "script",        # 见下方 KINDS；创建时【不校验】，未来可加
  "text": "…",             # 正文（资产/镜头即其 prompt）
  "revision": 0,           # 内容版本（text/params 变化才 +1）
  "provenance": {},        # 来源谱系：谁生成的 / 依据哪版输入 / 哪个模型
  "status": "draft",       # 状态（默认 draft）
  "params": {},            # 可扩展参数袋（如 {"spec_ref": "图1"}）
}
```

**KINDS**（`end/canvas.py:44`）是架构文档里点名的 8 个 kind，但**只作文档、不是封闭集合**：

```python
KINDS = ("brief", "script", "scene", "shot", "asset", "image", "clip", "join")
```

`new_node` 创建节点时**不校验 kind 是否在 KINDS 里**，所以 P1（可控分镜）/ P2（可控生图）/ P3（可控 AI 编辑）
是「加 kind」，不是「改核心」。

## 3. id 稳定规则（`next_seq` 持久计数器）

- `next_seq` 是画布里**持久化、单调递增**的 id 计数器（`end/canvas.py:18-22`）。写盘时一起存，load 时读回。
- 新 id 来自 `next_seq` 计数器，**不是**列表下标、也**不是**从现存节点反推（`new_node` :146-151）：
  删除一个节点**绝不释放**它的序号，旧 id 永不复用——否则一个 stale 客户端引用会静默命中另一个新工件。
- 兼容：旧文件没有 `next_seq` 时，load 时按 `max(existing seq) + 1` 迁移（`load_canvas` :119-124）；
  计数器若落后于现存最大 id，也会被顶上去，保证未来 `new_node` 永不铸出碰撞 id。

测试钉住：`tests/test_canvas_nodes.py` 的 `test_ids_not_reused_after_delete`、`test_next_seq_migrates_from_legacy_file`。

## 4. 从 spec 物化：`seed_from_spec`（关键）

这是让画布在**真实项目**里可用的关键一步：`canvas.get` 首次打开时，不是给一张空图，而是从项目的
`spec` 物化出节点图（`rpc_canvas_get`，`end/server.py:3888-3907`；`seed_from_spec`，`end/canvas.py:280-319`）。

`spec` 是**纯 dict**（`load_spec` 的结果，`seed_from_spec` 不 import `end` 对象，保持纯）：

| spec 里的一项 | 物化成 | `params.spec_ref` | `text` |
| --- | --- | --- | --- |
| `spec["script"]` | 1 个 `script` 节点 | `"script"` | `spec["script"]` |
| `spec["assets"]` 里每一项 | 1 个 `asset` 节点 | 该项的 `id`（如 `图1`） | 该项的 `prompt` |
| `spec["shots"]` 里每一项 | 1 个 `shot` 节点 | 该项的 `id`（如 `S01`） | 该项的 `prompt` |

物化规则：

- **增量 + 幂等**：已存在同 `spec_ref` 的节点**原样保留**——id、revision、用户已 patch 的 text 都不会被
  重写（`seed_from_spec` :300-318 经 `find_by_spec_ref` 判存在）。重复 seed 既不重复建节点、也不覆盖用户编辑。
- 只有**尚未物化**的 spec 项才新建节点；`assets`/`shots` 缺失、空列表、或条目没有 id → 静默跳过，不报错。
- 只有 seed 真产生了新节点才写盘（`rpc_canvas_get` 比较前后 `len(nodes)` 再 `save_canvas`）。

`find_by_spec_ref(canvas, ref)`（`end/canvas.py:269-277`）：返回第一个 `params["spec_ref"] == ref` 的节点，
是物化幂等的判据。

## 5. `spec_ref` 与 spec id 的对应（rerun 定位用）

- `script` 节点的 `spec_ref` 固定是字面 `"script"`（对应 spec 的 `script` 键）。
- `asset` / `shot` 节点的 `spec_ref` = 该项在 spec 里的稳定 `id`（`图1` / `S01`）。
- 这个对应让 `canvas.patch` 在定向重跑时能**精确定位** spec 里那一项，而不必另造一张「节点 id → spec 项」映射表：
  `rerun_from("asset", target_id="图1")` / `rerun_from("shot", target_id="S01")`（见 §7）。

## 6. 脏集规则表

`patch` 返回「受影响的**下游阶段名**」（脏集），不是节点 id。脏集由 `_DOWNSTREAM` 产生
（`end/canvas.py:50-57`），但**只在 `canvas.py` 产出、不在此消费**——rerun 归集成层（`end/server.py`）所有。

| 改动的节点 kind | 脏集（需重跑的下游阶段） |
| --- | --- |
| `brief` | `script`、`asset`、`storyboard`、`feed` |
| `script` | `asset`、`storyboard`、`feed` |
| `scene` | `storyboard`、`feed` |
| `asset` | `image` |
| `shot` | `clip` |
| `image` | `clip` |
| `clip` / `join`（及表外任何 kind） | （空集，无下游） |

注意：脏集里出现的是**阶段名**（`storyboard`、`feed`、`image`、`clip` 等），与节点 kind 名部分重合但语义不同
（阶段名对应管线里的写作/出片步骤）。前端节点图画布用 `dirtyLabel` 把脏集名翻成中文（front/canvas-graph.js:92-97）。

## 7. rerun 映射（哪些真的会重跑、哪些只落盘）

`canvas.patch` 落盘后，按节点 kind 决定是否触发重跑。映射在 `_RERUN_NODE_BY_KIND`
（`end/server.py:3877-3881`）：

```python
_RERUN_NODE_BY_KIND = {"script": "script", "asset": "asset", "shot": "shot"}
```

| 节点 kind | 落盘后动作 | 说明 |
| --- | --- | --- |
| `script` | `save_project_content({"script": text})` + `rerun_from("script")` | 重跑剧本 |
| `asset` | `save_project_content({"assets": [{"id": spec_ref, "prompt": text}]})` + `rerun_from("asset", target_id=spec_ref)` | 精确重跑那一项资产 |
| `shot` | `save_project_content({"shots": [{"id": spec_ref, "prompt": text}]})` + `rerun_from("shot", target_id=spec_ref)` | 精确重跑那一个镜头 |
| `brief` / `scene` / `image` / `clip` | **只落盘 + 回传脏集**，不触发 rerun | 见下「为什么」 |

**为什么 `brief`/`scene`/`image`/`clip` 只落盘不重跑**：

- 既有 `end/rerun.py` 的 `rerun_from` 只接受 `_NODES = ("script", "storyboard", "asset", "shot")`
  （`end/rerun.py:19`）作为**重跑起点**。`brief` 不是可重跑起点（立项/需求，无 `rerun_from("brief")`）；
  `scene` 同样不在 `_NODES`，且 `seed_from_spec` 目前只产 `script`/`asset`/`shot` 节点。
- `image` / `clip` 是**终端产物**（`image→clip` 脏、`clip` 无下游），它们自己不是重跑起点。
- `storyboard` 虽在 `rerun.py` 的 `_NODES` 里，但**不在** `_RERUN_NODE_BY_KIND`——因为 `seed_from_spec`
  不产 `storyboard` 节点（它是下游阶段名，不是种子节点 kind）。

`asset`/`shot` 节点若缺 `params.spec_ref`，则退回「只落盘」（`rpc_canvas_patch` :3951-3953），因为无法定位
spec 里那一项。重跑抛错（正在跑 / 提示词没写完）**不丢 patch**：结果带 `rerun_error`，稍后重试
（`rpc_canvas_patch` :3955-3981）。

## 8. `patch` 幂等三态

`patch(canvas, node_id, text=None, params=None, provenance=None)`（`end/canvas.py:170-224`）在三个维度上幂等：

| 情形 | 行为 | history op | revision | 脏集 |
| --- | --- | --- | --- | --- |
| `text`/`params` 有变化 | 写新值，`revision` +1 | `"patch"` | +1 | 按 kind 的脏集 |
| 仅 `provenance` 有变化 | 只合并 provenance，`revision` **不变** | `"provenance"` | 不变 | 空 |
| 三者都相同 | **no-op**：不 bump、不写 history | （无） | 不变 | 空 |

- `params` 是**整体替换**（不是 merge）；`provenance` 是**合并到现有 dict**（`end/canvas.py:176-197`）。
- `revision` 计的是**内容**版本（text/params），所以 provenance-only 的谱系变更不推进它（:213-215）。
- 幂等是「不重复计费」的地基：同样值 patch 两次，第二次 no-op，不触发任何 rerun（测试
  `test_patch_is_idempotent`、`test_provenance_only_patch_is_applied`）。

## 9. `revert` 语义

`revert(canvas, node_id)`（`end/canvas.py:227-266`）：

- 把该节点回滚到**最近一次** `before` 快照（text / params / revision / provenance 一起还原）；
- 追加一条 `op="revert"` 记录（`before`=当前态、`after`=还原态），所以**回滚本身也可再被 revert**
  （再 revert 一次翻回 revert 前的状态）；
- 返回 `(canvas, True)` 表示已还原；节点不存在或无历史 → `(canvas, False)`。

`rpc_canvas_revert`（`end/server.py:3984-3998`）是薄适配：load → `revert` → save → 返回 `{"reverted": bool}`。

## 10. P1 / P2 / P3 的扩展点（明确一句：加 kind / 加 params 字段，不动核心）

- **P1（可控分镜）**：新增分镜相关 kind，或给 `shot` 节点加结构化字段（机位/动作/时长）——落在 `params`，
  逐节点校验在 `check` 侧扩展，**不新增子系统**。
- **P2（可控生图）**：`asset`/`shot` 节点已经由 `seed_from_spec` 物化出（§4）；参考图、候选 keep/discard
  用新的 `params` 键承载。
- **P3（可控 AI 编辑）**：自然语言指向节点/区间 → 走 `patch` 的 `text`/`params` + `provenance` 谱系，
  diff 预览与 accept/reject 是 `patch`/`revert` 之上的 UI 语义。

落地约束（`end/canvas.py:14-16、:41-44`）：`KINDS` 只是文档、`new_node` 不校验 kind，所以未来 tier 加
kind / 加 params 字段**不需要改 `end/canvas.py` 的核心**；脏集表 `_DOWNSTREAM` 是「加一行 kind 映射」，
`_RERUN_NODE_BY_KIND` 是「加一个 kind 到 rerun 起点的映射」。
