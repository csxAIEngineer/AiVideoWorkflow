# 资产首检失败根治（38fc307）真实模型实证报告

- 日期：2026-11-28
- 分支：`fix/sk03-content-pruning`，被验提交 `38fc307`（fix: 根治资产首检失败——机械格式行首检前确定性补齐）
- 模型：`qwen3.8-flash`（从配置解析 `resolved_model(None) or normalize_model(None)`，尊重 `AIVIDEO_TEXT_MODEL`；本次无覆盖）
- 驱动：`scripts/real_flow_check.py` 新增 `--stage <pid>:asset` 当前包单阶段重跑模式（镜像 `run_ab` 的前置成稿复制 / pipeline setup，但用**当前 registry**，不加载 prepack）
- 纪律：止于资产阶段；严禁出图/出片/图像视频 OSS API（全程仅文本调用）；DB 隔离（`setup_env` 重绑 `output/real-flow-check/_harness_state/` + gate pause）；`data/` 原件零改动；无 git 写操作；真实调用串行。

## 1. 结论（一句话）

**3 案例资产阶段首检全部直接 PASS，`machine_repairs=0`、`rule_repairs=0`，门动作 `advance`，不再触发事后 `_rule_repair` 修补。** 修复前 3 案例首检全 FAIL（3 / 12 / 25 条机检错误）靠 `_rule_repair` 兜底；修复后首检即过。程序补的机械格式行全部在位，模型创意描述逐行保留。

## 2. 首检 PASS/FAIL + repairs 对照表（修复前 vs 后）

| 案例 | 修复前首检 | 修复前错误数（签名） | 修复前事后修补 | 修复后首检 | 修复后 machine_repairs | 修复后 rule_repairs | 修复后门动作 | 修复后 accept 重置 repairs |
|---|---|---|---|---|---|---|---|---|
| 58a8ad3c2c77 凝视 R2 | **FAIL** repairs=1 | 3（A2×1, A4×2） | `_rule_repair` PASS repairs=2，0 调用 | **PASS** repairs=1 | **0** | **0** | advance | 0 |
| 962f81776136 眼睛先下班 | **FAIL** repairs=1 | 12（A2×5, A4×4, A6×3） | `_rule_repair` PASS repairs=2，0 调用 | **PASS** repairs=1 | **0** | **0** | advance | 0 |
| 93874d8761e6 红白喜事 | **FAIL** repairs=1 | 25（A2×9, A4×16） | `_rule_repair` PASS repairs=2，0 调用 | **PASS** repairs=1 | **0** | **0** | advance | 0 |

- 修复前基线取自动跑产物 `output/real-flow-check/<pid>/metrics.json` 的 asset 两步（首检 FAIL → `_rule_repair` PASS）。
- 修复后取自 `output/real-flow-check/<pid>-confirm-asset/metrics.json`（单步 execute）。
- 三案例修复后 `first_check_report` 均为空串（无机检错误），`final_check_passed=True`（成稿落盘后复核亦 PASS）。

### repairs 计数语义说明（重要，避免误读）

`execute` 里 `pipeline["repairs"]` 是**写稿尝试计数**（`attempts`），首检后无条件 `attempts+=1 → repairs=attempts`，与是否通过无关：

- 修复前：首检 FAIL 时 `repairs=1`（第 1 次写稿失败），随后 `_rule_repair` 步 `repairs=2`（第 2 次尝试，0 模型调用，规则修补）。
- 修复后：首检 PASS 时 `repairs=1`（**仅 1 次写稿尝试，无第二次**），`machine_repairs=0`、`rule_repairs=0`，门动作 `advance`（生产里 `rewrite` 才会先走 `_rule_repair`，`advance` 表示无任何事后修补）；`accept_pipeline` 进入下游前把 `repairs` 重置为 **0**。

因此任务目标「首检直接 PASS、repairs=0」的实证对应是：**首检 PASS + 无修补步（machine_repairs=0 / rule_repairs=0 / gate=advance）+ accept 重置 repairs=0**。门快照里的 `repairs=1` 是单次写稿尝试计数，不是修补次数；修复前那个 `repairs=1` 伴随的是 `passed=False` 与一条 FAIL report，修复后伴随的是 `passed=True` 与空 report。

## 3. 格式行抽查结论（程序补齐在位 + 创意保留）

对每案例成稿逐块审计（`metrics.json.format_audit`，按「种类：」行判型，对照 `asset-raw-model.md` 模型原稿）：

| 案例 | 块数 | 角色 | 道具 | 场景母版 | 九宫格 | 必需机械行全在位 | 创意行保留 |
|---|---|---|---|---|---|---|---|
| 58a8ad3c2c77 | 3 | 1 | 0 | 1 | 1 | ✅ | ✅（0 行丢失） |
| 962f81776136 | 7 | 2 | 3 | 1 | 1 | ✅ | ✅（0 行丢失） |
| 93874d8761e6 | 30 | 8 | 14 | 4 | 4 | ✅ | ✅（0 行丢失） |

红白喜事 30 块成稿机械格式行精确计数（与块型一一对应）：

| 格式行 | 出现次数 | 应覆盖 |
|---|---|---|
| `整板固定 16:9。` | 30 | 全部 30 块 |
| `全图共 4 格，不多不少。` | 22 | 8 角色 + 14 道具 |
| `图底声纹锚：波形非文字。` | 8 | 8 角色 |
| `道具设定图。` | 14 | 14 道具 |
| `全图共 9 格，不多不少。` | 4 | 4 九宫格 |

程序新增行样例（修复签名，逐字与机检关键词对齐）：

- 角色块（图1 沈棠）新增：`整板固定 16:9。` / `全图共 4 格，不多不少。` / `图底声纹锚：波形非文字。` / `【≤8 词音色速览标签】沿用本块已写的音色描述。` / `【五官 10 项锁定】面部结构以本块已写的头部与脸部描述为准。` / `extra fifth panel, five-panel layout, different face, second face`
- 道具块（图9 结婚证）新增：`整板固定 16:9。` / `全图共 4 格，不多不少。` / `道具设定图。` / `禁止手持，不出现手。`（四格字段名 `正面视图/45° 侧视图/顶部俯视图/关键细节特写` 模型已自写，审计 `PROP_FIELDS=True`，幂等不重复加）

创意保留实证：逐块比对模型原稿与成稿，`creative_lines_dropped=[]`（全部块）。例：凝视 图1 `格1：【面部特写】厚涂质感，高对比阴影。浅色短毛猫……` 原稿与成稿逐字相同。程序只**追加**机械行，未删改任何创意描述。

## 4. 残留 FAIL 归因

**无残留 FAIL。** 3 案例首检均 PASS，无需归因。

需向 lead 说明的两点观察（非修复缺陷）：

1. **内部 P2 环自身机检仍报 `p2.status=fail`**：`run_p2_asset_loop` 内部的 `check_asset_draft` 检的是**程序补丁前**的模型原稿，模型不稳定写版式事实，故内部机检仍失败、耗尽内部预算。这与修复前一致（基线同样 10 调用），**不是回归**。修复作用点在 `execute` 内 `patch_asset_phrases`（首检前）之后的 `check_stage` 阶段门——该首检现在确定性 PASS。内部环行为未改。
2. **红白喜事真实调用耗时偏长（1741s，15 调用 vs 基线 425s/10 调用）**：30 块大稿的 generator 多次触及 1200s 单次调用 deadline（`GENERATOR_TIMEOUT=1200`，`_call_with_deadline` 到期关 socket），触发内部重试（13 generator + 2 critic）。这是大稿在当前 API 时延下的真实模型可靠性问题，**与修复无关**；最终仍产出成稿且首检 PASS。已如实记录，未伪造。凝视/眼睛先下班两案例调用数与基线持平（各 10 调用）。

## 5. 调用次数 / 耗时

| 案例 | 资产 traced 调用 | generator/critic | 资产耗时 | RPC 计数 |
|---|---|---|---|---|
| 58a8ad3c2c77 | 10 | 7 / 3 | 105.4s | ping×5, text.ask×2 |
| 962f81776136 | 10 | 7 / 3 | 187.1s | ping×5, text.ask×2 |
| 93874d8761e6 | 15 | 13 / 2 | 1741.2s | ping×5, text.ask×2 |
| 合计 | 35 | — | 2033.7s（≈34min） | — |

- `text.ask` 为资产块分类器（`_llm_asset_kinds`）短调用；`ping` 为 RPC 连通探测。
- 另有每次运行前 preflight `ask_text` 各 1 次（共 4 次，含 1 次单独 `--preflight`）。
- 全程仅文本调用，**无任何图像/视频/OSS API**。

## 6. 纪律核对

- 止于资产：`run_stage` 只 execute 一次 asset；`accept_pipeline` 仅做管线转移到 storyboard，**不 execute 下游**。
- 出图/出片：write 走 `complete_text → invoke_text`（纯文本）；RPC 计数仅 ping/text.ask。✅
- DB 隔离：`setup_env` 重绑 `db.DB_PATH/DATA` 到 `_harness_state/`，`AIVIDEO_PG_DSN=" "`，gate pause。✅
- `data/` 原件：只读（sqlite `mode=ro` + 文件复制）；`git status data/` 无跟踪改动。✅
- git 写操作：无（仅 `git show/log/status/diff` 只读）。✅
- 改动范围：仅 `scripts/real_flow_check.py`（+230 行：`audit_asset_format` / `trace_role_counts` / `run_stage` / `--stage` CLI）。未改任何生产代码 / skill / 既有测试。✅（`DemoAnalyse/*` 删除为本次之前已存在的工作区状态，非本次所为。）

## 7. 复现命令

```bash
python3 scripts/real_flow_check.py --preflight --port 8801
python3 scripts/real_flow_check.py --stage 58a8ad3c2c77:asset --port 8801
python3 scripts/real_flow_check.py --stage 962f81776136:asset --port 8801
python3 scripts/real_flow_check.py --stage 93874d8761e6:asset --port 8801
```

## 8. 产物路径

- `output/real-flow-check/58a8ad3c2c77-confirm-asset/`（`metrics.json`、`asset.md`、`asset-raw-model.md`、`debug/trace/`）
- `output/real-flow-check/962f81776136-confirm-asset/`
- `output/real-flow-check/93874d8761e6-confirm-asset/`
- 本报告：`docs/reviews/asset-first-check-confirm-2026-11-28.md`