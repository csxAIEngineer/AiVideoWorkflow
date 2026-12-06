# Basic / Pro 双版本架构拆分（方案 v1）

状态：**已实现**。架构（tier 收敛点 / 画布节点模型 / 确认版本与剧情权 / RPC 门控 / 前端检查器）已全部落地；
backend 1898 passed / 1 skipped、web 4 个 node 测试套全绿、RPC manifest 47 methods。本文描述架构与边界，
代码落点见各 § 的 file:line 引用（以当前工作区文件为准）。
基线：`dev-server`（HEAD `434f2a9` + 本分支未提交的实现改动）。

---

## 0. 结论（先看这三条）

1. **一个内核，两个 SKU。不 fork 代码，不复制流程。**
   Basic 与 Pro 的差异只允许落在三层：**能力集**（能调哪些 RPC）、**停点策略**（每个停点谁做决定）、
   **产品面**（一句话框 / 画布）。写稿图、机检、渲染循环、交付链路全部共用一份。

2. **现有的 `mode: "fast" | "refine"` 就是 Basic/Pro 的线上真源，保留不动。**
   架构名（Basic/Pro）由新模块 `end/tier.py` 统一收口，Basic = `fast`，Pro = `refine`。
   不重命名 wire 值 → 47 个 RPC、1898 个测试、小程序 autopilot 零迁移风险。

3. **唯一铁律（机检）：内核不读 tier。**
   `stage_runner / render_loop / gates / stage_gates / repair_units` 一旦读到 mode 或 tier，
   测试直接红。先例已在仓库里：`tests/test_asset_slot_fill.py:261` 用「读 mode 即失败」的假对象钉住槽位补全。

> 一句话：**Basic 是 Pro 的能力子集 + 无人值守策略，不是另一套代码。**

---

## 1. 现状盘点（不要重复造轮子）

这个仓库已经把「快出 / 精修」做成了一版**策略拆分**（不是架构拆分）。下面是能直接接上的资产：

| 已有 | 位置 | 对本方案的意义 |
|---|---|---|
| 停点策略表（fast 33 行 / refine 6 行）+ 解释器 | `config/gate_policy.json`、`end/gate_policy.py`（`normalize_mode` :71、`PROJECT_WALL_S=1800` :58） | **Basic/Pro 的差异真源**。表是数据，解释器是小代码 |
| 结构化失败契约 `Failure(owner, code, scope, message, fix_hint)` + `compose_repair_brief` | `extensibility.py:17`、`:36` | **Pro「按归属返修」的现成原语**，已被 `end/stage_gates.py:348`、`end/hook.py` 使用 |
| 能力注册表 `CAPABILITIES` / 子码 `SUBCODES` / `validate_capabilities()` | `extensibility.py:98`（SUBCODES）、`:116`（CAPABILITIES）、`:126`（validate_capabilities） | **Pro 新能力的注册入口**。新能力 = 注册一条（reference + tests + subcodes） |
| 6 个真实卡死案例 + 保障矩阵 + 11 条不变式 | `docs/gate-policy.md` §9–§11 | Basic 的验收底座，直接继承 |
| 剧情权 / 确认版本 / 按归属返修 的设计 | `docs/script-led-agent-flow.md` | **Pro P0 的蓝图**，尚未实现。本方案不改它的结论，只补执行路径 |
| 分层依赖冻结（27 条边，只减不增） | `tests/import_baseline.json`、`docs/architecture-deps.md` | 新增模块必须守住方向 |
| RPC manifest 自动生成 | `scripts/gen_rpc_manifest.py`、`front/methods.js` | 新增 RPC 不许手改前端清单 |
| 画布编辑（整段 / 单块 / 单步） | `end/server.py:2784 save_project_content`、`end/revise.py`、`end/retouch.py` | Pro 节点的**现有最小颗粒**：blob → 图N/段N/投喂单元 → asset/shot |
| 快出前端驱动 | `front/fast-driver.js`（`humanBusy` :125、paused 低频通道 :243–248）、`miniprogram/utils/autopilot.js` | Basic 的客户端执行器 |

### 本方案要补的缺口（且只补这些）

| # | 缺口 | 性质 |
|---|---|---|
| G1 | 没有 tier 收敛点：`mode` 散落在策略表与客户端，没有「这个模式能干什么」的单一事实 | 架构 |
| G2 | 没有可寻址工件模型：编辑颗粒是 blob / 块 / 步骤，没有稳定节点 id 与来源谱系 → **无限画布的地基** | 架构 |
| G3 | 没有「已确认剧本」系统对象（哈希+版本+来源），下游不记录自己依据哪一版 | 功能 |
| G4 | 归属路由停在抽象层：`Failure.owner` 有了，但 `auto_gate_action` 决定 `rewrite` 前不看 owner | 功能 |
| G5 | Basic 没有**项目级**成本上限（只有行级 `budget.model` + 1800s 墙钟），病态项目可逐行刷预算 | 风险 |
| G6 | `front/fast-driver.js` 的 paused 低频通道补测试（实现 `9826ff6` 早已落地，此前零测试；现 `tests/test_fast_driver.js` 5 断言） | 验证（已补齐） |

---

## 2. 架构分层与唯一收敛点

```
┌─ L3 产品面（按 tier 门控）────────────────────────────────┐
│ Basic: 一句话输入 + 进度 + 成片                            │
│ Pro:   画布（节点列表/检查器）+ 差异预览 + 单节点重跑      │
├─ L2 控制面（Pro 独有，可注册能力）────────────────────────┤
│ end/tier.py            能力表（数据）+ allows()/require()  │
│ end/canvas.py          节点图：稳定 id + revision + 谱系    │
│ end/script_authority.py 确认版本 + 剧情权结构规则          │
├─ L1 内核（共用，【禁止】读 tier/mode）────────────────────┤
│ intake → 写稿 → 机检 → 渲染 → 交付                          │
│ 不变式 I1–I10 / no-op 分账 / 槽位补全（mode-agnostic）      │
├─ L0 供应商 ──────────────────────────────────────────────┤
│ qwen3.8-flash / MiniMax-H3-Image / MiniMax-H3 / 本地 OmniRef │
└──────────────────────────────────────────────────────────┘
```

### `end/tier.py` —— 唯一收敛点

```python
BASIC = "fast"      # wire 值不变
PRO   = "refine"
TIERS = (BASIC, PRO)

tier_of(project_or_view)            -> BASIC | PRO     # 未知/None → PRO（安全默认，与 normalize_mode 一致）
capabilities(tier)                  -> frozenset[str]  # 从 config/tier_capabilities.json 读
allows(tier, capability)            -> bool            # 未知能力 → False（fail-closed）
require(tier, capability)           -> None | raises TierDenied
pure_capabilities()                 -> frozenset[str]  # 纯能力开关（非 RPC 方法名），如 narrative.escalate
gated_capabilities()                -> frozenset[str]  # Pro 独占能力（含纯开关）= refine - fast
gated_rpcs()                        -> frozenset[str]  # Pro 独占 RPC 方法名（不含纯开关）
```

规则：
- **能力表是数据**（`config/tier_capabilities.json`），解释器是小代码。与 `gate_policy` 同一套哲学：diff 即能力变更。
- **失败方向**：未知能力一律 `False`。Basic 默认拿不到任何 Pro 能力，新能力默认只给 Pro，再显式下放。
- **RPC 门控的单一真源**：`gated_rpcs() = capabilities(PRO) - capabilities(BASIC) - pure_capabilities()`
  （已剔除纯开关，end/tier.py:86-89）。
  能力名与已注册 RPC 方法名重名的条目，即代表该方法为 Pro 独占；不重名的能力名是纯能力开关
  （P1/P2/P3 的能力未必是 RPC）。`end/server.py` 的统一路由（`rpc_call`）读这张表拦一次
  （`_enforce_tier_gate`，end/server.py:4475-4478），
  **不在每个 handler 里手写判断，也不给 `METHODS` 加按 tier 的字段**。
  - 理由：能力表已经声明了「Pro 有什么」，再给条目加字段就是同一事实存两处，必然漂移。
  - 好处：`METHODS` 保持恰好 5 键、`front/methods.js` 保持 4 字段，`tests/test_rpc_contract.py`
    两条精确 schema 断言**零改动**——不为了新实现去松既有契约钉子。
  - 残余风险与对策：新 Pro 方法若忘登记能力表，会变成对 Basic 开放（fail-open）。
    由 `test_no_pro_namespace_method_ungated` 兜住：`canvas.*` / `script_authority.*` 命名空间
    里的任何已注册方法必须出现在 `gated_rpcs()` 里，否则测试红。**约定：Pro 独占方法必须落在
    Pro 命名空间，并同时登记能力表。**

### 新的 Pro RPC（Pro-only，Basic 直接拒绝）

| RPC | 作用 | 阶段 |
|---|---|---|
| `canvas.get` | 返回节点图（id/kind/revision/provenance/status） | P0（已实现） |
| `canvas.patch` | 定向改一个节点 → 脏集 → 选择性重跑 | P0（已实现） |
| `canvas.revert` | 还原到 patch 前的 before 快照 | P0（已实现） |
| `script_authority.get` | 当前确认版本 {hash, version, source, at} | P0（已实现） |
| `script_authority.escalate` | 人工确认新正文并递增版本 | P0（已实现） |

> `canvas.*` 与 `script_authority.*` 都在 Pro 能力集里，Basic 调用返回语义明确的拒绝（不是 -32601，避免被当成「接口不存在」而误导客户端）。

---

## 3. Basic 版定义（快出）

**目标**：一句话 → 成片。无人值守，每个停点有出口，每个出口有界。

路径：`create(mode=fast, brief)` → 立项自动答默认（`fast-intake-*`）→ 剧本/资产/分镜/投喂自动推进
→ `fast-prompts-ready` 自动出片 → `fast-done` 交付。

### 不变量

| ID | 不变量 | 机制落点 |
|---|---|---|
| **B1** | 一句话可达：一次 create + 零人工输入，能走到 `has_video` | 新增离线端到端（录制视图驱动 decide 循环） |
| **B2** | 每个停点有出口，每个出口有界 | 继承 I1/I2（表 33 行覆盖 §7 矩阵） |
| **B3** | **项目级推进次数上限**：累计派发 ≥ N（默认 60）→ 有界错误卡，绝不无限计费 | `gate_policy` 维护 `progress.pipeline.policy.model_calls_total`，超限收敛到 `{"error": true}` |
| **B4** | Basic 不暴露 Pro 面：`canvas.*` / `script_authority.*` 一律拒绝 | `tier.require()` + 路由层门控 |
| **B5** | 不静默停（含写稿卡死、渲染失败暂停） | 继承 I1/I4/I5/I7（末行 `fast-unmatched-human`） |
| **B6** | 完整性底线不放宽（structural / 锁 / 画幅 / 媒体存在） | 继承 I10 |

**B3 是本次唯一新增的 Basic 硬能力**。现状：行级 `budget.model` 只限单行，`PROJECT_WALL_S=1800` 只限单停点墙钟；
一个项目若在多行之间来回，仍可累计出远超预期的调用。Basic 是无人值守产品，必须有项目级天花板。

**B3 的诚实口径（不要过度声称）**：

- 计的是**推进类 RPC 派发次数**，含少数零模型 RPC（`projects.pause` / `projects.media_urls`），
  是「模型调用次数」的**保守上界**，只会更早封顶、不会放宽。
- 计的是**不同停点**的派发；同一个 sig 的幂等早返不重复计数（I5）。
  因此「≤60 次模型调用」不是严格等式——同 sig 空转另有 **`PROJECT_WALL_S` 墙钟**与
  **客户端 sig 去重**（`front/fast-driver.js` 的 `REDECIDE_MS=15000`、
  `miniprogram/utils/autopilot.js:759`）双重兜底。
- 结论：三重机制叠加保证**有界、不无限计费**，但不能宣传成「恰好最多 60 次模型调用」。

### Basic 不做什么（产品语义）

- 不做画布、不做单节点编辑、不做差异预览
- 不展示每一稿让人点头（那不是 Basic，是 Pro）
- 不因为「模型可能写得更好」而多跑一轮；预算优先给一次跑通

---

## 4. Pro 版定义与能力阶梯（精修 → 无限画布）

**目标**：多轮 Agent 返修 + 迭代确认，最终以无限画布承载细颗粒 AI 控制与编辑。

### 能力阶梯

| 级 | 内容 | 本方案 |
|---|---|---|
| **P0** | 可寻址工件 + 确认版本 + 归属路由 | ✅ 实施 |
| **P1** | 可控分镜：节点级结构化字段（机位/动作/时长），逐节点校验 | 只留数据模型扩展点 |
| **P2** | 可控生图：资产/镜头节点 seed、参考图、候选 keep/discard | 只留数据模型扩展点 |
| **P3** | 可控 AI 编辑：自然语言指向节点/区间 → diff 预览 → accept/reject | 只留数据模型扩展点 |

P1–P3 **不写空壳 RPC**。`canvas.py` 的节点 `kind` 与 `params` 设计成可扩展，将来是「加 kind」，不是「加子系统」。

### 不变量

| ID | 不变量 | 机制落点 |
|---|---|---|
| **P1** | 存在「已确认剧本」对象：`{hash, version, source, at}`；正文变即失效，直到再次确认 | 新增 `end/script_authority.py` |
| **P2** | 下游落盘带 `script_version`；不符则不标「最新」 | `spec.json` + `progress` |
| **P3** | 剧情权**结构规则**：台词原文消失/被替换、角色名增减、下游试图写 `script` → 退回剧本门 + 差异报告 | `script_authority.check()` 纯函数，不调模型 |
| **P4** | 节点 id 稳定 + `patch` 幂等 + 谱系可追（谁生的、依据哪版） | `end/canvas.py` |
| **P5** | 定向编辑只重跑受影响步骤；未点名工件 revision **不变** | `canvas` 脏集 → 现有 `end/rerun.py` |
| **P6** | 归属路由：`Failure.owner` → 对应阶段；**剧情越权**退回剧本门；分不出不停门只标注 | `auto_gate_action` 读 owner（落点见下方裁决） |
| **P7** | 可逆：`patch` 存 before/after，`revert` 可还原 | `canvas.py` |
| **P8** | 改一个节点不得改别的节点的**意义**（越权即触发 P3） | `script_authority` 前置检查 |

### P6 的分层裁决（容易搞错，写清楚）

最初的设计写的是「分不出归属就停门、绝不就地重写」。**实施时发现这条太激进，已修正**：
`classify_owner` 是关键词启发式，真实机检报告里大量条目不命中任何关键词 → 全落 unknown；
若 Pro 遇 unknown 就停门，「多轮 Agent 返修」会退化成「人工逐条点头」，而且噪声会淹没
P6 的真目标（拦住剧情越权）。停得太多等于没停。

| 归属判定 | Pro（refine） | Basic（fast） |
|---|---|---|
| `owner == script` 且当前阶段不是 script | **escalate + stop**：退回剧本门 + 差异说明（P6 的真目标） | **维持现有就地返修，不升级** |
| `owner == unknown` | **不停门**：维持既有有界就地返修，标 `unclassified` 供审计 | 同 Pro，另标「未分类」 |
| `owner ∈ {asset, storyboard, feed}` | 维持现状 | 维持现状 |

**Basic 一律不强制执行剧情权，这是有意的产品取舍，不是遗漏。** 快出是无人值守一条龙：
把剧本退回重写会烧预算、拖慢出片。所以 Basic 选择「最快的安全路径」。
**不得**把 Basic 描述成「保证剧情不被改动」——它只保证有界、不静默停、不无限计费。

实现方式：把「剧情权升级」登记成一条 **Pro 独有的纯能力开关**（`narrative.escalate`，
在 `config/tier_capabilities.json` 的 `"pure"` 段里声明，因此不参与 RPC 门控），
用 `tier.allows(...)` 判断。这样 tier 差异是**数据里的一条能力**，不是 `stage_runner` 里的
`if mode == "fast"`——后者会被内核纯度测试抓红。

### 诚实边界（写进文档与测试名）

P3 是**结构规则**，不是语义裁判。它能抓：台词整句消失/换句、角色名增减、越权写 `script`。
它**抓不住**：动机改写、情绪基调漂移、因果对调但句子还在。
**不得**把「结构检查通过」当作「剧情没变」来宣传。开放式语义判断仍是一次模型调用，不能当门禁。

---

## 5. 边界规则（review 清单）

1. **内核不读 tier/mode。** 机检：`tests/test_kernel_purity.py`，用「读即抛」的假对象喂内核纯函数。
2. **新能力必走注册表。** 复用 `extensibility.validate_capabilities()`：新能力必须带 reference 文档 + 测试 + 已注册 subcode。
3. **能力表是数据。** `config/tier_capabilities.json`，diff 即能力变更，解释器不写 if-else 分支。
4. **依赖只减不增。** `tests/import_baseline.json` 27 条边是上限；新增模块走根级纯模块或同层。
5. **RPC 清单不许手改。** 改 `METHODS` → `python scripts/gen_rpc_manifest.py` → `--check` 必须绿。
6. **不许空壳。** 没有实现的 RPC 不注册；没有测试的能力不进 `CAPABILITIES`。
7. **不重命名 wire 值。** `fast` / `refine` 保持不变，只在架构层收敛为 Basic/Pro。
