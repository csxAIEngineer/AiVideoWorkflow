# Basic / Pro 前端设计与产品交互权威文档（reyvAI）

状态：**设计稿**（本文只描述「做什么、为什么、长什么样」，不落实现代码；mockup 见 `docs/mockups/`）。
配套：`docs/basic-pro-architecture.md`（三层/不变量/边界）、`docs/canvas-model.md`（节点模型/脏集/rerun 映射）。
基线：`dev-server`。行号以当前工作区为准。

---

## 0. 结论先行（三条）

1. **两页的差别是「谁做决定」，不是「谁更高级」。**
   - **Basic（快出，wire 值 `fast`）**：没有停点。一句话 → 成片，每个停点都由服务端策略表自动答默认并推进，每个出口都有界（B2/B3）。产品面是一句话框 + 进度 + 交付。
   - **Pro（精修，wire 值 `refine`）**：每个停点都是你的决定。画布 + 检查器 + 单节点重跑，多轮 Agent 返修 + 迭代确认。产品面是节点图画布。
   - 它们是**一个内核、两个 SKU**（内核不读 tier），不是两套代码、不是两套皮肤。

2. **三条已拍板的产品决定照此设计，不推翻：**
   - 立项**不问**快出/精修，`#create-mode` 下拉删除；新项目一律默认 Basic。
   - 模式**单向**：Basic → Pro 可迁移；Pro → Basic 不允许（回去 = 扔掉已确认的稿）。
   - 「进画布精修」这道门**只放两处**：成片交付时刻 + 错误/撞顶卡。不做独立导航项。

3. **这道门不是空话，需要一个新的后端 RPC。** 现状 `gate_policy.write_mode()` 全仓只在 `projects.create` 被调用一次（`end/server.py:3470`），没有任何 RPC 能改已存在项目的 mode。§6 给出 `projects.upgrade_to_pro` 的完整机制。前端「转精修」按钮只有在它落地后才可用，**在此之前按钮文案需降级为「精修能力建设中」或直接隐藏**（诚实边界，§7）。

---

## 1. 信息架构：去掉 `#create-mode` 后的状态机

### 1.1 顶层页面状态

页面只有三种「面」，由现有 `settleSurface`/`syncCenter`（`front/app.js:1659/1667`）决定主视图是画布还是聊天列；本文不改它的签名，只在其上叠加 Basic/Pro 的内容差异。

| 面 | 判定（复用现有函数） | Basic 下显示 | Pro 下显示 |
|---|---|---|---|
| **立项** | `chatHome`（drilling） | 一句话 composer + 立项追问自动答的进度 | 同左（Pro 立项追问也自动答，见下） |
| **运行** | `chatHome`（writing/gate）或 `canvasHome`（building/rendering） | 进度三问卡 + 自动推进 | 画布节点图 + 检查器 + 门等人 |
| **交付** | `canvasHome`（done + `has_video` / `video_file`） | 成片 + 下载 + **那道门** | 成片 + 画布可继续精修 |

### 1.2 状态与转移（以 `project.status` / `progress.phase` 为真源）

```
                    ┌──────────────────────────────────────────────────────────┐
                    │  Basic（fast）：无人值守，每个停点自动出口、每个出口有界      │
                    └──────────────────────────────────────────────────────────┘
 [立项：composer]                                                                
      │  一句话 +（可选）图素材/钩子/优化提示词                                     ▲
      │  projects.create(mode="fast")  ← 客户端必须显式传 "fast"（服务端缺省是 refine）│
      ▼                                                                          │
 [drilling 立项追问] ──(fast-intake-* 自动答默认)──▶ [writing 剧本/资产/分镜/投喂]  │
      │                                                    │  fast-write-stall 看门狗 │
      │◀────────────────────────────────────────────────────┘                      │
      ▼                                                                          │
 [building/rendering 出图出片] ──(fast-prompts-ready 自动 render)──▶               │
      │                                                    │  fast-render-failed 重试 │
      ▼                                                                          │
 [done + has_video 交付]  ─────────── 那道门（交付卡：下载 / 进画布精修）────────────┘
      │
      │  错误/撞顶卡：fast-error-giveup / fast-render-failed-error /
      │  fast-stage-error / fast-script-machine-error / fast-storyboard-structural-error
      │  / fast-project-ceiling（项目级 60 次上限）
      │
      │  [转精修继续 →] = projects.upgrade_to_pro（单向、不可逆）
      ▼
                    ┌──────────────────────────────────────────────────────────┐
                    │  Pro（refine）：每个停点都是你的决定                            │
                    └──────────────────────────────────────────────────────────┘
 [同 stop，但 tier 放开] → 门变成 wait_human（refine-gate-human / refine-prompts-human / refine-error-human）
      → 画布节点图（script/asset/shot） + 检查器 + 单节点 patch/revert + 脏集选择性重跑
```

**关键转移（单向门）：**

| 从 | 到 | 触发 | 后端 |
|---|---|---|---|
| 立项/运行/交付（fast） | Pro（refine） | 交付卡或错误/撞顶卡的「转精修」按钮 | `projects.upgrade_to_pro`（§6） |
| Pro（refine） | Basic（fast） | **不存在** | 服务端 409/400 拒绝（§6.5） |

**两个易错点（写出来，避免实现踩坑）：**

- **服务端 `normalize_mode` 缺省是 refine**（`end/gate_policy.py:71-73`：只有字面 `"fast"` 才是 Basic）。所以「新项目默认 Basic」是**客户端责任**：`startBrief` 去掉 `modeEl` 三元后必须**硬编码 `mode: "fast"`**，不能省略字段（省略会让服务端落成 refine）。理由：服务端缺省向 Pro 收敛是安全方向（fail-safe），Basic 默认必须由前端显式声明。
- **mode 的唯一持久真源是 sidecar `<folder>/mode.json`**（`end/gate_policy.py` 顶部注释 + `read_mode/write_mode`；`end/store_rows.py` 的 COLUMNS 会丢弃未知的 `mode` 键）。所以「迁移模式」= 原子改 `mode.json`，不涉及主表 schema 变更。这也让 tier 门控在 sidecar 翻转后**自动放开**（`_project_tier` 读 `read_mode`，`end/server.py:4466-4472`）。

---

## 2. Basic 页设计：提交 / 等待 / 交付

> 核心不是「简洁」，而是「**让你敢走开**」。三问必须时刻有答案：**在跑什么阶段、还要多久、失败会自动重试几次**。

### 2.1 提交段

**现状直接复用，只做一处删除：**

- 保留：`#composer` 里的 `#brief`（一句话）、`#optimize-brief`（优化提示词）、`#hook`（前10秒钩子）、`#materials`（图素材）、`#settings-toggle`（设置里的模型/模版/声轨/Debug）。
- 删除：`#create-mode` 下拉（`front/index.html:146-151` 的 `<label class="model-picker mode-picker">`），以及 `front/app.js` 里三处绑定：`modeEl` 声明（:19）、`syncComposer` 的 `modeEl.disabled`（:1596）、`startBrief` 的 `mode:` 三元（:3525-3526）。
- `startBrief` 里 `mode` 改为常量 `"fast"`。

**文案（composer 占位，不改）：**「文字决定要拍成什么样：时长、广告、感觉、情节和结尾。用户没写的部分，用读图补上身份和场景。」

### 2.2 等待段：三问卡

在现有 `progressPanel`（`front/app.js:681`，渲染到 `#chat-pin` 的 `.job` 卡片）之上，为 fast 项目追加一条「三问摘要」——不是新面板，是 `.job` 卡里的一行/一块。三问的答案都来自已上线的后端事实：

| 问 | 答案来源 | 显示 |
|---|---|---|
| 在跑什么阶段 | `autoRun(project).text`（:149）或 `progress.message` / `workerWaitText` | 「正在写剧本…，自动返修第 2 次」 |
| 还要多久 | `progress.percent` + `elapsedLabel`；单停点墙钟上界 `PROJECT_WALL_S=1800s`（`end/gate_policy.py:58`） | 「第 3/7 段 · 已用 2 分 10 秒 · 本步最多 30 分钟」 |
| 失败自动重试几次 | 行级 `budget.model`（`config/gate_policy.json`）+ `policy.decide` 返回的 `budget_left` | 「本步自动重试还剩 1 次，用尽转有界错误卡」 |

> 为什么是「上界」而非「倒计时」：后端给的是预算上界（`budget.model` 次推进 / `PROJECT_WALL_S` 秒墙钟），不是精确 ETA。所以文案用「最多」「还剩 N 次」这种**上界口径**，不假装有精确倒计时（诚实边界，§7）。`model_calls_total` 计的是「推进类 RPC 派发次数的保守上界」（含少量零模型 RPC），不是严格模型调用次数（`end/gate_policy.py:7-9`）。

```
┌─ 任务进展 · 快速稿（#fast-badge 同款徽标）───────────────────── 已用 2 分 10 秒 ─┐
│  建立项目 ●→ 立项追问 ●→ 剧本 ●→ 资产 ○→ 分镜 ○→ 投喂 ○→ 出图出片 ○→ 交付 ○        │
│  ▓▓▓▓▓▓▓▓▓▓▓░░░░░░░░░  42%                                                  │
│  正在写资产…，自动返修第 1 次                                                    │
│  ─────────────────────────────────────────────────────────────                │
│  三问：阶段=写资产 ｜ 本步最多 30 分钟 ｜ 本步自动重试还剩 1 次（用尽转错误卡）      │
│  [暂停]  [重置当前步骤]                                                         │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 2.3 交付段：那道门的位置

`status==="done" && has_video`（`fast-done` 行）时渲染交付卡。这是「门」的第一处。

**位置（置顶，不置底）：** 交付卡与错误/撞顶卡统一挂到对话列顶的固定区 `#chat-pin` 的 `.chat-gate` 槽（`fillChatPin(progress, actions, gate)` 第三参），排在进度卡之前；不再 append 到 `thread` 消息流末尾。理由：workflow 对话列是新→旧排序，置底等于把门埋在最旧消息下面，用户交付后找不到「进画布精修」。门卡出现时即使没有进度卡，`#chat-pin` 也保持显示。

```
┌─ 成片已就绪 ────────────────────────────────────────────────────────────────┐
│  ████████████████████  (预览 video)                                          │
│  ████████████████████                                                       │
│  ───────────────────────────────────────────────────────────────────────    │
│  这一版是快出默认：立项、剧本、分镜、投喂、出片都没停过，一路自动走完。            │
│  想改某一个镜头或图，可以进画布精修——进去后每个改动都要你确认。                  │
│                                                                              │
│  [下载成片]            [进画布精修 →]                                        │
│  ↳ 说明：进入精修后不可回到快出；已确认的稿会原样保留。                           │
└──────────────────────────────────────────────────────────────────────────────┘
```

文案（真实可用）：

- 主按钮：`下载成片`
- 门按钮：`进画布精修 →`
- 不可逆说明（按钮下方小字或 hover）：`进入精修后不可回到快出；已确认的稿会原样保留。`
- 门按钮点击后的动作（前端）：`projects.upgrade_to_pro({id})` → 成功后 `syncControlButtons` 刷新（`CanvasGraph.sync` 会把节点图入口从隐藏变显示）→ 点 `#view-canvas` 切到画布（`front/app.js:6103-6110`）。

---

## 3. Pro 页设计（重点）：从「分镜条 + 缩放 + 浮动面板」升级成节点图画布

### 3.0 现状与升级方向

现状 Pro 画布是 `#canvas-wrap` 里的 `#canvas`（空壳）+ `#shotStrip`（分镜条）+ `#canvas-inspector` 侧栏（上一轮加的**静默裸按钮**：只有开关，没有引导、没有节点图、检查器里是「按 kind 分组的列表 + 编辑器」）。

升级目标：**节点图画布**。列表从侧栏搬到画布上成为节点；侧栏退化为「选中节点的检查器」；`#canvas-edges` SVG 画派生连线；脏集在画布上高亮下游。

> 升级是 **diff 不是重写**：`#canvas` / `#canvas-nodes` / `#canvas-edges` / `#canvas-inspector` / `#stage-zoom` / `pointer.mode`（pan/node，`front/app.js:4514-4553`）全部复用。新增一个 `front/canvas-graph.js`（画布布局 + 连线 + 脏集高亮 + 导航的纯函数与视图），检查器侧栏 `#canvas-inspector` 退化为「只渲染选中节点的检查器」。

### 3.1 节点如何呈现

每个节点 = `#canvas-nodes` 里一张卡（新 class `.node-card`）。字段来自 `canvas.get` 返回的节点（`end/canvas.py` `new_node` 六键）。

| 节点字段 | 展示 | 视觉 |
|---|---|---|
| `kind` | 左上角 kind 徽标（`kindLabel`） | 灰底胶囊 |
| `title` / `spec_ref` | 标题行：`title` 或 `kindLabel + spec_ref`（如「镜头 · S01」） | 加粗 |
| `id` | 副行 `script:1` / `asset:2` | 等宽、弱化 |
| `revision` | 「修订 N」 | 弱化数字 |
| `status` | 状态徽标（draft/confirmed…） | 描边胶囊 |
| `provenance` | 折叠「谱系」（谁生成/依据哪版/哪个模型） | `<details>` |
| `rerun_error` | 红色徽标「重跑没起来」 | 红 |
| 未保存态 | 本地 textarea 改了但未提交 → 卡片右上角「未保存」 | 琥珀点 |

```
┌─ [剧本] 剧本 · script:1 ───────────── 未保存 ─┐
│  修订 3 · spec_ref script · 已确认             │
│  （正文前 2 行预览，省略号）                    │
│  ▸ 谱系：qwen3.8-flash · script_version v2      │
└──────────────────────────────────────────────┘
```

### 3.2 连线如何表示派生

派生边画在现有 `#canvas-edges`（`<svg>`，`front/index.html:67`）里。边的语义是**数据派生**：谁生成了谁、谁消费了谁的输出。

- **边的来源是结构规则 + 节点 `provenance`/`spec_ref`，不是另存的拓扑表。** 纯函数 `deriveEdges(nodes)`：对每个 `asset` 节点画 `script → asset`；对每个 `shot` 节点画 `script → shot`。这是 `seed_from_spec`（`end/canvas.py:280-319`）物化出来的真实关系——`script` 是唯一上游，`asset`/`shot` 都从它派生。
- 边方向从左到右（剧本在最左，资产/镜头向右展开，成片 sink 在最右）。边是一条 1.5px 细线（复用 `.canvas-edges path` 的 stroke 色）。

**诚实口径（重要）**：`seed_from_spec` 今天只物化 `script` / `asset` / `shot` 三类节点。`brief` / `scene` / `image` / `clip` / `join` 是 `KINDS` 里点过名但**尚未物化**的 kind。所以：

- 今天能画的实边只有 `script → asset`、`script → shot`。
- `image`（资产生图）、`clip`（镜头出镜）、`join/film`（拼接成片）在画布上以**虚线占位节点**呈现，标注「尚未物化 · P1/P2 后接通」，不画假边。
- 不许画「剧本 → 分镜 → 图 → 镜头 → 成片」的完整五段链——分镜（storyboard）不是种子节点 kind（`end/canvas.py` §4），画出来就是撒谎。§3.6 的 P1 会说明将来如何把这条链真正接上。

```
[brief]·ghost  [script:1]──▶[asset:2 图1]──▶[image]·ghost──▶[clip]·ghost
(未物化)         │          [asset:3 图2]──▶[image]·ghost           │
                 │          [shot:4 S01]──▶[clip]·ghost──▶[join]·ghost──▶[成片]·ghost
                 └────────▶ [shot:5 S02]──▶[clip]·ghost           (虚拟 sink)
```

### 3.3 选中节点后检查器在哪：**右侧固定侧栏（`#canvas-inspector`），不是内联、不是浮动**

**理由（一句）：** 节点正文（prompt）是长文本，需要一个**不随缩放/平移晃动、不被手抓节点手势抢事件**的稳定编辑面；内联编辑会让 textarea 和画布的 pan/zoom/拖动手势打架，浮动面板则会盖住正在改的节点、且要反复拖开才能看上下文。

因此：

- 检查器**复用现有 `#canvas-inspector` 侧栏**，位置不变（`#canvas-wrap` 右侧），但内容从「按 kind 分组的节点列表 + 编辑器」改为「**只显示当前选中节点的检查器**」（列表职责交给画布上的节点卡）。
- 检查器内部结构（`#canvas-inspector` 侧栏，样式 `front/canvas-graph.css`）：目标行（标题 + 状态徽标）、meta 行（修订/spec_ref/kind）、谱系、正文 textarea、动作（提交/回滚）、状态/错误。
- **引导提示（本次要补的关键缺口）**：上一轮的节点检查器开关是静默裸按钮，用户不知道能点。本次给两条引导：
  1. 按钮文案从「节点检查器」→「节点检查器」，但在**首次进入 Pro 画布且用户尚未选中任何节点**时，画布中央显示一个空态提示卡（coach mark）：`点画布上的节点，右边就是它的检查器。改正文 → 提交 → 只会重跑受影响的下游。`
  2. 选中态从「侧栏列表高亮」变成「画布节点卡 + 侧栏双向联动」（点卡选中、点侧栏目标行也能选中）。

### 3.4 脏集如何高亮下游

`canvas.patch` 返回 `dirty`（下游**阶段名**集合，`end/canvas.py` `_DOWNSTREAM`）。高亮用**三种可区分的视觉语言**，全部沿用现有调色板（current=蓝、paused/警告=琥珀、failed=红），不新造色系：

| 状态 | 视觉语言 | 中文文案 |
|---|---|---|
| **改动的源节点**（刚 patch，`changed:true`） | accent 蓝描边（`--accent`）+ 右上角「已改 · 修订 N」 | 已改 · 将按需重跑 |
| **脏集下游**（`dirty` 命中且该节点真的会重跑：script/asset/shot） | 琥珀色**虚线**描边 + 「受影响 · 将重跑 {阶段}」 | 受影响 · 将重跑资产 |
| **脏集下游但只落盘不重跑**（brief/scene/image/clip） | 琥珀虚线 + 「已落盘 · 暂不自动重跑」 | 已落盘 · 暂不自动重跑 |
| **rerun_error** | 红色描边 + 徽标「重跑没起来」 | 已保存，但重跑没起来：正在跑 |

> 为什么「源」和「下游」用不同语言：用户需要一眼分清「我改的是这个」和「系统会顺带重跑的是这些」。琥珀虚线是「间接受影响」，蓝实线是「直接作用对象」，红是「出错了」。这与现有 `.job-steps li.current/.paused/.failed` 的语义对齐（`front/styles.css`）。

**哪些节点会亮**（映射 `_DOWNSTREAM` + `_RERUN_NODE_BY_KIND`，`end/canvas.py:50-57` / `end/server.py:3877-3881`）：

| 改的节点 kind | 会亮的脏集（阶段名） | 真会重跑？ |
|---|---|---|
| `script` | asset、storyboard、feed | 是（`rerun_from("script")`） |
| `asset` | image | 是（`rerun_from("asset", target_id=spec_ref)`） |
| `shot` | clip | 是（`rerun_from("shot", target_id=spec_ref)`） |
| `brief` | script、asset、storyboard、feed | **否，只落盘** |
| `scene` | storyboard、feed | **否，只落盘** |
| `image` | clip | **否，只落盘** |
| `clip` / `join` / 其他 | （空） | — |

### 3.5 revision / 谱系 / 未保存态 / rerun_error 的显示

- **revision**：节点 meta 行「修订 N」。`patch` 只有 `text/params` 变化才 +1（`end/canvas.py:213-215`）。provenance-only 变更**不**推进 revision，检查器在谱系区显示「谱系已更新（未增修订）」。
- **谱系 provenance**：折叠 `<details>`，显示 JSON 关键字段（`generated_by` / `model` / `script_version` / `based_on`）。为什么折叠：它是审计信息，不是编辑对象，默认收起避免噪声。
- **未保存态**：纯客户端状态。textarea 与节点 `text` 不同 → 卡片右上角琥珀「未保存」点 + 检查器提交按钮高亮。为什么单列：`canvas.patch` 幂等（同值第二次 no-op，`end/canvas.py` §8），未保存态提醒用户「这个改动还没落到画布/还没触发重跑」。
- **rerun_error**：`canvas.patch` 返回 `rerun_error` 时，节点卡红色徽标 + 状态条 `.canvas-status` 显示 `describePatchResult` 的文案（`front/canvas-graph.js:159-168`）。此时 patch **已落盘**，只是重跑没起来（正在跑 / 提示词没写完），用户稍后重试即可——这点要在文案里讲清，避免用户以为白改了。

### 3.6 为 P1 / P2 / P3 留的位置（加字段，不动核心）

`node.params` 是**整体替换**的可扩展参数袋（`end/canvas.py:176-197`），`new_node` **不校验 kind**（`end/canvas.py:44` 注释）。所以三个阶梯都是「加 kind / 加 params 键」，不需要改 `end/canvas.py` 核心、不需要新子系统。检查器里给每类留一个**默认灰掉的「未设置」字段区**，值有了就点亮：

| 阶梯 | 节点 | 预留 `params` 键 | 检查器 UI（未设置时） |
|---|---|---|---|
| **P1 可控分镜** | `shot` | `camera`（机位）、`action`（动作）、`duration`（时长） | 「机位 / 动作 / 时长」三个只读+可填字段，灰字「未设置」；有值则结构化展示，逐节点校验在 `check` 侧扩展 |
| **P2 可控生图** | `asset` / `shot` | `seed`、`ref_images`、`keep_discard`（候选取舍） | 「seed / 参考图 / 候选」区，灰字「未设置」 |
| **P3 可控 AI 编辑** | 任意节点 | 自然语言 → `patch` 的 `text/params` + `provenance`，diff 预览 = `patch/revert` 之上 UI | 检查器新增一个「用一句话改这个节点」输入框；改后走 diff 预览 → accept（提交 patch）/ reject（revert） |

**为什么 P1/P2/P3 只留位置不实现**：`docs/basic-pro-architecture.md` §4 明确 P1–P3「不写空壳 RPC」「加 kind 不加子系统」。这里对应地在 UI 上「加字段区、不动节点卡核心、不画假连线」，与后端一致。

### 3.7 画布导航

复用现有 `#stage-zoom`（`−`/`+`/`适应画面`，`front/index.html:41-45`）与 `pointer.mode`（pan/node，`front/app.js:4514-4553`），新增两个纯视图动作：

| 导航 | 交互 | 实现落点 |
|---|---|---|
| 平移 | 空白处拖拽（`pointer.mode==="pan"`） | 复用现有 pan |
| 缩放 | 滚轮 / `#zoom-in` / `#zoom-out` | 复用现有 |
| 定位到某节点 | 检查器目标行点击、或顶部搜索框输入 id/`spec_ref` → 该节点居中 + 选中 | 新增 `locate(nodeId)`（`front/canvas-graph.js`） |
| 回到全景 | `#zoom-fit`「适应画面」 | 复用现有，语义=fit 全部节点 + 虚线占位 |

### 3.8 Pro 页 ASCII 线框图（四张）

**（a）节点图全景（尚未选中节点，空态引导）**

```
┌ 顶部 #stage-bar ────────────────────────────────────────────────────────────┐
│ [画布] [预览]   [节点检查器]  ◼ 精修  分工…      [−][+][适应画面]   [暂停][继续] │
└─────────────────────────────────────────────────────────────────────────────┘
┌ #canvas-wrap ────────────────────────────────────────────────────────────┐
│ ┌ #canvas ────────────────────────────────────────────  ┌ #canvas-inspector┐│
│ │                                                       │  (空态引导)       ││
│ │   [brief]ghost    [script:1 剧本]──▶[asset:2 图1]      │  点画布上的节点，   ││
│ │   (未物化)          │             [asset:3 图2]──▶…    │  右边就是它的检查器 ││
│ │                    └──────▶[shot:4 S01]──▶…            │  改正文 → 提交 →   ││
│ │                           [shot:5 S02]──▶…            │  只重跑受影响下游   ││
│ │   [image]ghost [clip]ghost [join]ghost [成片]ghost     │                    ││
│ └───────────────────────────────────────────────────────┘│  (虚线占位=未物化) ││
│  #shotStrip（分镜条）可保留为缩略导航，或随节点图隐藏      └────────────────────┘│
└─────────────────────────────────────────────────────────────────────────────┘
```

**（b）选中一个 `shot` 节点**

```
│   [script:1]──▶[shot:4 S01]◀──accent 蓝描边（选中）        ┌ 节点检查器 ──────┐│
│                 │                                          │ 镜头 · S01       ││
│                 │                                          │ 修订 2 · shot:4  ││
│                 └──▶[clip]ghost                            │ ▸ 谱系           ││
│                                                            │ ─────────────── ││
│                                                            │ 正文 textarea:   ││
│                                                            │  （该镜头的 prompt）││
│                                                            │ [提交修改][回滚]  ││
│                                                            │ 已保存，影响：出镜 ││
└────────────────────────────────────────────────────────────┴─────────────────┘
```

**（c）patch 后脏集高亮（改 `shot:4`，下游 `clip` 受影响）**

```
│   [shot:4 S01] ══ 蓝实线「已改 · 修订 3」                    │  已保存，影响：出镜  │
│        └──▶ [clip]ghost ══ 琥珀虚线「受影响 · 将重跑出镜」    │  重跑：出镜          │
│   （其余节点不亮）                                          │                     │
```

**（d）revert 确认（点击回滚）**

```
┌ 回滚这个节点？ ─────────────────────────────────────────────┐
│  将把「镜头 · S01」还原到上一次修改前（修订 3 → 修订 2）。      │
│  回滚本身也能再撤销一次。                                     │
│              [取消]   [回滚]                                 │
└────────────────────────────────────────────────────────────┘
```

---

## 4. 那道门（transition gate）：两处的完整设计

门的**共同契约**：一个卡片 + 一个次级按钮「进画布精修/转精修继续 →」+ 一句不可逆说明。点击后：`projects.upgrade_to_pro` → 成功后刷新当前项目 → 打开画布（`#view-canvas` 切到画布 + `CanvasGraph.sync` 同步节点图）。

### 4.1 第一处：成片交付时刻（交付卡）

- 触发：`status==="done" && has_video`（`fast-done`）。
- 卡片位置：`paintTranscript` 成片下方（Basic 交付段）。
- 文案（原文，见 §2.3）：
  - 主按钮：`下载成片`
  - 门按钮：`进画布精修 →`
  - 不可逆说明：`进入精修后不可回到快出；已确认的稿会原样保留。`

### 4.2 第二处：错误 / 撞顶卡

**（a）撞顶卡（项目级推进上限，`fast-project-ceiling`）**

- 触发：`progress.pipeline.policy.model_calls_total >= project_model_call_limit(60)`（`end/gate_policy.py:703-708` + `config/gate_policy.json:2`）。
- 文案（原文）：
  - 标题：`快出已到推进上限`
  - 正文：`这条片子累计推进了 60 次，快出不会再自动往下跑，避免继续计费。你可以手动重试，或转精修继续——精修每个停点都停下来等你决定，不再自动消耗。`
  - 按钮：`[手动重试]` `[转精修继续 →]`
  - 不可逆说明：`转精修不可逆。`

**（b）错误卡（自动返修/重试预算用尽）**

- 触发：`status==="error"`（`fast-error-giveup` / `fast-render-failed-error` / `fast-stage-error` / `fast-script-machine-error` / `fast-storyboard-structural-error`）。这些行的 `do.error=true` 已返回有界错误卡（`end/gate_policy.py:529-546`）。
- 文案（原文）：
  - 标题：`自动返修没修过，快出停在这里`
  - 正文：`当前步骤自动重试已达上限，快出不会无限重试，避免重复计费。`
  - 按钮：`[手动重试]` `[转精修继续 →]`
  - 不可逆说明：`转精修不可逆。`

**（c）tier 拒绝 403（Basic 误触 Pro 接口，防御性文案）**

- 触发：Basic 项目调用 `canvas.*` / `script_authority.*`，路由层 `_enforce_tier_gate` 抛 403，message `当前是快出版本，不支持精修接口`（`end/server.py:4463`）。
- 前端已用 `describeTierError`（`front/canvas-graph.js:170-176`）翻译成：`画布检查器仅「精修」版可用；当前是快出版本，不支持精修接口。`
- 本次补一句引导（跟在拒绝文案后）：`要从交付卡或错误卡「转精修」后，才能打开画布。`

---

## 5. 模式迁移机制设计（后端缺口，`projects.upgrade_to_pro`）

### 5.0 为什么必须有它

`gate_policy.write_mode()` 全仓只在 `projects.create` 被调用（`end/server.py:3470`）。而 `fast-project-ceiling` / 各错误卡的文案已经在承诺「可转精修继续」（`end/gate_policy.py:550`、`config/gate_policy.json` 各 `note`）。承诺已有、RPC 没有 → 这道门是空话。本节补上机制。

### 5.1 入参

```jsonc
// projects.upgrade_to_pro
{
  "id": "项目 12 位 hex id",          // 必填，owner_param=id，走现有归属门控
  "idempotency_key": "client-uuid"    // 可选，重试安全；与 mode.json 里存的一致则幂等去重
}
```

返回：

```jsonc
{
  "mode": "refine",      // 迁移后（或已是）的 mode
  "upgraded": true,      // 本次是否真的发生了 fast→refine
  "already": false,      // true = 之前已经是 refine（幂等）
  "tier": "refine",
  "at": "2026-12-06T07:13:09+08:00"
}
```

### 5.2 幂等保证

`upgrade_to_pro` 是**单调状态机**：`fast → refine`，`refine → refine` 幂等成功，`refine → fast` 拒绝。

- 已 `refine` → 返回 `{upgraded:false, already:true}`，**不追加审计事件**。
- 同 `idempotency_key` 的并发/重试 → mode.json 里存 `request_id`，若与入参一致则**去重**（不重复写事件、不重复返回「已迁移」）。
- 迁移结果与写入顺序无关：**sidecar `mode.json` 是唯一持久真源**，任何读点都 `project.get("mode") or read_mode(folder)`，所以 sidecar 一翻，所有读点一致。

### 5.3 tier 门控如何随之放开

不需要额外「解锁」步骤。`_enforce_tier_gate` 每次 RPC 前调 `_project_tier(params)` → `tier.tier_of(gate_policy.read_mode(project_dir(id)))`（`end/server.py:4466-4472`）。mode.json 变成 `"refine"` 后，`canvas.*` / `script_authority.*` 下一次调用即放行。`narrative.escalate`（纯能力开关，剧情权升级）也随 tier 生效（`tier.allows(refine, ...)`）。

### 5.4 已有 canvas / spec 怎么处理

- **不重建、不改写、不 seed。** `upgrade_to_pro` 不动 `canvas.json`、不动 `spec.json`、不动媒体产物。
- 用户第一次 `canvas.get` 时，`seed_from_spec` 才物化节点图（`end/server.py:3888-3907`），且**增量幂等**：已存在同 `spec_ref` 的节点原样保留（id/revision/用户已 patch 的 text 都不被重写）。所以「先出片、再进门」不会丢任何东西。
- 已交付的视频/媒体原样保留，用户可先下载再进门（交付卡主按钮）。

### 5.5 预算计数（`model_calls_total`）是否延续

- **延续，不清零。** 迁移时原样保留 `progress.pipeline.policy.model_calls_total`（及其 `counts`/`last_sig` 等策略状态）。
- 理由（一句）：计数是**审计事实**（这个项目累计派发了多少次推进），不是 Basic 专属的「配额」。清零会让审计失真、也让「撞顶后转 Pro 继续刷」变成可绕过。
- **上限语义随 tier 变化**：`model_calls_total >= project_model_call_limit(60)` 的封顶**只在 `mode=="fast"` 强制**（`end/gate_policy.py:703`）。转 Pro 后这个项目级上限不再拦住推进——因为 Pro 每个停点都是 `wait_human`（refine 表几乎全等人），不再有「无人值守无限计费」风险；逐行 `budget.model` 仍由 refine 表约束（refine 表没有自动推进的模型行）。这条是 §7 诚实边界里要写清的一条。

### 5.6 审计留痕

两处（belt-and-suspenders，sidecar 是权威，事件是可读历史）：

1. **`<folder>/mode.json`** 从 `{"mode":"refine"}` 扩展为：
   ```jsonc
   {
     "mode": "refine",
     "upgraded_from": "fast",
     "upgraded_at": "2026-12-06T07:13:09+08:00",
     "by": "<owner_id 或 'anon'>",
     "request_id": "client-uuid"
   }
   ```
   向后兼容：`read_mode` 已按 `dict.get("mode")` 读取，加字段不影响既有读点（`end/gate_policy.py:80-88`）。
2. **项目 `events`** 追加一条：`"模式迁移：快出 → 精修"`（`at`/`rule_id:"upgrade-to-pro"`/`rpc:"projects.upgrade_to_pro"`），随 `write_project` 持久化（`events` 是既有列）。

### 5.7 失败回滚

- 提交顺序（在 `project_lock(project_id)` 内）：
  1. 读 sidecar，确认当前是 `fast`（否则走幂等分支）。
  2. **原子写 mode.json**（`tmp` + `replace`，同 `write_mode` 的原子写，`end/gate_policy.py:95-100`）。
  3. `write_project` 追加 `events` 迁移条目 + 内存 `project["mode"]="refine"`。
- **失败语义**：
  - mode.json 写失败 → 整体不变，抛 500，客户端重试（幂等）。
  - mode.json 成功但 `write_project` 失败 → mode 已生效（sidecar 权威），仅审计事件缺失。handler 用 `read_mode==refine` 且「无迁移事件」判定为「需补写事件」，下次 `tick`/重试幂等补上。
- **没有「半迁移」态**：因为 mode 的真相只有 sidecar 一份，它要么是 `fast` 要么是 `refine`，不存在中间值。「回滚」在此语义下=单调状态机的失败点前滚，不需要反向操作。

### 5.8 契约细节（实现约束，与既有规则对齐）

| 项 | 决定 |
|---|---|
| 命名 | `projects.upgrade_to_pro`（比 `set_mode` 更能表达「单向、不可逆」） |
| 注册 | 普通 `projects.*` 方法，`owner_param:"id"`、`track:true`、`admin_only:false`（同 `projects.delete`） |
| **不进 tier 能力表** | 它是 Basic 用户的迁移入口，若写进 `config/tier_capabilities.json` 的 refine 列表，会被 `gated_rpcs()` 拦成 Basic 不可调用，门就关了。**保持它不在 refine 列表。** |
| 不做 Pro→Basic | 入参到达时已是 `refine` → 400/409 `精修不可退回快出`；不做 `set_mode(mode)` 泛化接口（避免绕过单向约束） |
| 清单生成 | 改 `METHODS` 后跑 `python scripts/gen_rpc_manifest.py`，**禁止手改 `front/methods.js`**（规则 `docs/basic-pro-architecture.md` §5.5） |
| 测试 | 新增 handler 必须带测试（无空壳规则）：fast→refine 成功+事件、幂等重复、refine 拒绝、idempotency_key 去重、mode.json 缺失缺省 fast 也能迁移 |

---

## 6. 诚实边界（不许假装能做）

> 逐条列出，写进文档与测试名。实现阶段每条都要能在 UI 文案里找到对应表述，不得夸大。

1. **脏集重跑只接通 `script` / `asset` / `shot`。** `brief` / `scene` / `image` / `clip` 改完**只落盘、不自动重跑**（`end/canvas.py` §7、`_RERUN_NODE_BY_KIND`，`end/server.py:3877-3881`）。UI 必须用「已落盘 · 暂不自动重跑」区分，不能画成「会重跑」。
2. **`image` / `clip` / `join` / `brief` / `scene` / `storyboard` 节点今天**不物化**。** `seed_from_spec` 只产 `script` / `asset` / `shot`。画布上这些只能画虚线占位，不画假边。
3. **`rerun_error` 时 patch 已落盘但没重跑**（正在跑 / 提示词没写完）。UI 文案必须说清「已保存，但重跑没起来」，避免用户误以为白改。
4. **`model_calls_total` 是「推进类 RPC 派发次数的保守上界」，不是严格模型调用次数**（含 `projects.pause`/`projects.media_urls` 等零模型 RPC）。「失败会自动重试几次」只能报上界口径（「还剩 N 次」），不能报精确倒计时或精确 ETA。
5. **P3（剧情权结构规则）是结构检查，不是语义裁判**。能抓：台词整句消失/换句、角色名增减、越界写 `script`。抓不住：动机改写、情绪基调漂移、因果对调但句子还在。**不得**把「结构检查通过」宣传成「剧情没变」。
6. **确认版本失效条件**：剧本正文一变，已确认版本即失效，直到再次确认（`script_authority`）。画布上改 `script` 节点会触发这个失效，UI 要提示「改剧本会让下游依据的确认版失效，重跑前需重新确认」。
7. **「转精修」不是无限预算**：Pro 不强制项目级 60 次上限（见 §5.5），但**逐行 `budget.model` 仍在**，且 Pro 每个停点等人。Pro 不承诺「一定修得好」，只承诺「每个停点你做决定、每次返修有界」。
8. **Pro → Basic 不允许**，这是产品决定（回去=扔掉已确认的稿），不是技术做不到。UI 必须在「转精修」按钮旁写明不可逆。
9. **本设计不落实现代码**。§8 映射表给出的是「改哪里」，但 `projects.upgrade_to_pro` 落地前，前端「转精修」按钮需降级（隐藏或「建设中」）。

---

## 7. 与现有代码的映射表（diff 不是重写）

| 新界面元素 | 既有 DOM id / class | 新增 / 改动 | 说明 |
|---|---|---|---|
| 删除 `#create-mode` | `#create-mode`（`index.html:146-151`） | 改动：删除节点 + 删 `app.js` `modeEl`(:19)、`:1596`、`:3525-3526` | `startBrief` 硬编码 `mode:"fast"` |
| Basic 提交段 | `#composer` / `#brief` / `#send` / `#optimize-brief` / `#hook` / `#materials` | 不动 | 复用 |
| Basic 三问摘要条 | `.job`（`progressPanel`, `app.js:681`）内 | 改动：fast 分支加 `.basic-status`（新 class，`styles.css`） | 复用 `.job-head/.job-steps/.job-bar/.job-message` |
| 交付门卡片 | `#chat-pin` 的 `.chat-gate` 置顶槽（`fillChatPin` 第三参） | 改动：`done+has_video` 分支加 `.delivery-gate`（新 class），置顶不置底 | 门按钮调 `upgrade_to_pro` |
| 错误/撞顶卡「转精修」按钮 | `progressPanel` 的 error 分支 / `.error` | 改动：error 分支加 `.gate-card`（新 class）+ 按钮 | 撞顶判定读 `progress.pipeline.policy.model_calls_total` |
| 节点卡片 | `#canvas-nodes`（`index.html:68`，现空容器） | 新增：`front/canvas-graph.js` 渲染 `.node-card`（新 class） | 节点六键来自 `canvas.get` |
| 派生连线 | `#canvas-edges`（`index.html:67`） | 新增：`deriveEdges(nodes)` 写 SVG path | 复用 `.canvas-edges path` stroke |
| 检查器侧栏 | `#canvas-inspector`（`index.html:70`） | 改动：`front/canvas-graph.js` 接管画布，侧栏退化为只显示选中节点 | 复用 `#canvas-inspector` / `.canvas-inspector` |
| 空态引导 | `.canvas-coach`（`front/canvas-graph.css`，新 class） | 改动：首进画布无选中时画布中央 `.canvas-coach` | 解决「静默裸按钮」缺口 |
| 画布导航 | `#stage-zoom`（`−`/`+`/`适应画面`）+ `pointer.mode`（`app.js:4514-4553`） | 改动：新增 `locate()`/fit | 复用 pan/zoom |
| 脏集高亮 | `.node-card.is-source / .is-dirty / .is-dirty-frozen / .is-rerun-error` | 新增（`styles.css`） | 蓝实线=源、琥珀虚线=下游、红=出错 |
| revert 确认 | `window.confirm`（同 `deleteProject`, `app.js:844`） | 改动：`revert` 前加确认 | 复用既有确认风格 |
| P1/P2/P3 字段区 | `#canvas-inspector` 内 | 新增：结构化字段区（灰「未设置」） | `params` 承载，不动核心 |
| Pro 徽标（历史列表对称） | `.fast-badge`（`index.html:34`, `app.js:878`） | 改动（可选）：refine 项目显示 `.pro-badge`「精修」 | 与「快速稿」对称，非独立导航项 |

**新增文件清单（仅设计，不落盘到源码）：** `front/canvas-graph.js`（节点图布局/连线/脏集高亮/导航）；`front/basic-status.js`（可选，Basic 三问摘要，也可并入 `progressPanel`）。

---

## 8. 验收对照（本文能否独立回答）

| 问题 | 落点 |
|---|---|
| 用户如何从 0 到成片 | §2（Basic 三段）+ §1.2 状态机 |
| 如何进门 | §4（两处门的完整设计） |
| 进去后能做什么 | §3（节点图/检查器/脏集高亮/patch/revert/导航） |
| 做不了什么 | §6（诚实边界清单） |
| 迁移机制是否可行 | §5（`projects.upgrade_to_pro` 完整契约） |
