# AI/skills/_archive · 批次 3 技能剪枝归档（SK-02 / SK-10）

归档日期：2026-11-27。执行者：agent-skills（lead 统一提交）。
本目录保存**任何路由组合下都不注入、且无运行时调用方**的技能文件，保留原目录结构。
回滚 = 把文件按原路径移回 `AI/skills/`（或 git restore 对应路径）。

> ⚠️ 剪枝只省仓库维护面，**不省运行时 token**——这些文件本就不注入模型上下文。

## 一、不可达 md（SK-02，71 份，1,183,010 字节）

可达集用 `AI/skills/registry.py` 的路由函数重算（不盲信评审清单）：

- `slice_context.resolve_files` 全组合：6 阶段 × 4 赛道 × 4 动作档（none/R1/R2/R3）× 3 模型（2.5/2.0/h3）× 4 来源 × 2 预演 = 2304 组；
- `registry.suite_files` 全部任务（lock/script/board/route 静态清单 + asset/storyboard/feed/qc 共 1536 组简报）；
- `registry.script_step_pack` 剧本步 1~6（含精修）、`template_files`/`drill_system_prompt` 的 host 三文件、`director_text` 的总控 SKILL.md；
- 运行时其它读取方：`locks._catalog_cards`（style-bible/director-style-catalog-74.md）、`Agents/workers/critic.py`（machine-check-manual.md）、`Agents/workers/feed/plan.py`/`style.py`。

结果：151 份 md 中 79 份可达、72 份不可达。不可达中 **1 份保留**（见下），**71 份归档**。
逐个核对 `tests/` 无断言依赖（h3-adapter.md 的 7 处引用全部是 `assertNotIn`；README.md 仅 `end/repair_rules/README.md` 同名无关）。

### 与评审报告（74 份 / 1,210,951 B）的差异——重算修正

- **保留 `manju-laoli-skill/short-drama-director/references/style-bible/director-style-catalog-74.md`**：
  `locks.py:_catalog_cards()` 运行时读取（画风卡 74 组），**可达，不得归档**。报告将其计入不可达有误。
- **保留 `_backups/sd-script-engine/source-registration.md`**：`tests/test_script_formal_skill.py` 钉住备份存在且与原文字节相等（SK-05 keep）。
- 其余差异以本次重算为准（71 份 / 1,183,010 B）。

## 二、开发脚本簇（SK-10，7 份 py + 1 份 json，282,917 字节）

均位于 `manju-laoli-skill/short-drama-director/`，运行时（end/ Agents/ AI/ locks.py）与 tests/ 零调用：

| 文件 | 字节 | 说明 |
|---|---|---|
| scripts/check_package.py | 198,262 | 包级自检（见下「豁免」） |
| scripts/project_bundle.py | 12,856 | 项目交付包校验（开发工具） |
| scripts/generate_emotion_curve.py | 5,665 | 情绪曲线绘图（matplotlib，开发工具） |
| scripts/sd_core.py | 16,718 | 跨阶段状态台账核心（仅 --state 开发分支用） |
| scripts/style-lock-ladder.py | 25,040 | 画风星级阶梯（数据已内联进 style-lock-recommend.py，无 import 依赖） |
| scripts/compile_feed.py | 10,768 | **重算新增**：顶层 `import sd_core`，唯一引用方是同被归档的 check_package.py；随 sd_core 一并归档，避免留死 import |
| scripts/test_project_bundle.py | 9,825 | project_bundle 的开发测试；随主文件同目录归档，`import project_bundle` 与 `EXAMPLE=parents[1]/examples/…` 在归档内仍可解析（实测 18 tests OK） |
| examples/stability-project.json | 3,783 | 仅 test_project_bundle.py 使用的样例数据，随迁保持相对路径 |

### 耦合处理（最小改法）

1. **validate_prompt.py `--state` 分支**（运行态不传 --state）：在条件 `import sd_core` 前把
   `AI/skills/_archive/manju-laoli-skill/short-drama-director/scripts` 同步进 `sys.path`。
   实测：`--state` 对账正常触发 STATE-1 判据；sd_core 缺失时原有 try/except 仍降级为 WARN。
2. **test_project_bundle.py ↔ project_bundle.py**：同目录整体归档，零 import 改动。
3. **check_package.py 读取 CHANGELOG/README 等归档候选 → 豁免**：check_package 本身即归档对象，
   是**冻结的历史包自检快照**。其 `BASE = dirname(dirname(__file__))` 现指向归档内的总控目录，
   `EXPECTED_REFS=50`、CHANGELOG/README 在位、各脚本 --self-test 互锁等断言**不再对活体套件成立**，
   不得再用作打包门禁。活体套件的结构守护由 tests/（test_skill_templates / test_suite_graph 等）承担。
4. **compile_feed.py --self-test** 的 subprocess 路径（SCRIPT_DIR/validate_prompt.py、../../sd-feed-engine/scripts/gate_check.py）
   按归档目录解析后不再存在——冻结快照，不作为门禁；如需复活，移回原路径即可。

## 三、留存不动（明确排除）

- `AI/skills/_backups/`（测试钉住）；
- `style-bible/director-style-catalog-74.md`（locks.py 运行时读取）；
- `scripts/style-lock-recommend.py`（locks._recommend_module 运行时加载，自包含仅 import re）；
- `scripts/slice_context.py`、`validate_prompt.py`、`audit_contract.py`、`build_board_lite.py`、
  `check_asset_blocks.py`、`test_slice_stability.py`、`test_validator_stability.py`、
  `sd-feed-engine/scripts/gate_check.py`、`script_feed_diff.py`、`sd-storyboard-engine/scripts/check_p45.py`、
  `sd-qc-engine/scripts/validate_seedance_segment_map.py`（运行时/留存测试依赖）；
- 顶层 `AI/skills/short-drama-director/host/` 三文件（SK-06 keep，前端展示 + drill 注入）。

## 四、已知遗留（不在本批次范围）

- 42 份**已注入** md 内部存在指向归档文件的「参见/权威」交叉引用（如 machine-check-manual.md 引 h3-adapter.md、
  r1-combat-core.md §八引 martial-styles-extended.md）。专员无文件工具，这些指针本就无法执行；
  三个打戏引擎 SKILL.md 的悬空「必读」已按 SK-01 改写为「招式只来自已挂载原文」。
  其余注入文本的交叉引用清理属内容级裁剪（SK-03，批次 5）。
- R1 路由不挂载两份跨引擎护栏（combat-rhythm/combat-intensity），但 sd-real SKILL.md 索引仍列「跨引擎共用」——
  评审未 flagged 的既有口径，保留待 SK-03 统一处理。
