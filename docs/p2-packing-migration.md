# P2 · 单元划分裁决权迁移清单（DP → 写稿模型）

> 范围：`docs/` 之外只新增本文件。所有行号在 2026-12-09 的 HEAD 上逐条核实过。
> 命名告警：本文的 **P2 = 本次迁移工作包**，不是流水线阶段号。流水线阶段号见
> `AI/skills/pack_resolver.py:55-60`（`P2=asset`、`P3=storyboard`、`P4=feed`）；
> `docs/architecture-extensibility.md:16` 又把 "P2" 用作"内容类型注册表"。
> 下文凡指阶段一律写全（分镜 P3 / 封装 P4），凡指本工作包写 "P2 迁移"。

---

## 1 目标与不变式

**目标**：把"哪些镜头合成一个渲染单元"的裁决权从 `group_shot_durations` 的 DP 代价函数
（`end/stages/feed_format.py:517-566`）移到封装写稿模型。模型只出**切点**（镜头号区间），
秒数由程序 sum。DP 降为 `packing.fallback:"dp"` 应急旁路，退出默认路径。

**迁移后必须仍然成立的不变式**：

| # | 不变式 | 现在的实现 | 迁移后由谁保证 |
|---|---|---|---|
| I1 | 一个封装单元 = 一次视频 API 调用 | `end/workflow_from_spec.py:296-299` 注释与实现 | 不变；单元数来源改变 |
| I2 | 单元 Σ 秒 == 该单元所覆盖 shot 的 duration 之和 | DP 自己保证（`plan.py:138/239/402` 全是 `sum(group)`） | **G1 门** + 程序 sum，模型永不写秒数 |
| I3 | 镜头不遗漏、不重复、**顺序不变** | DP 按序切片天然成立 | **G2 门**（必须显式写，模型可违反；顺序错 = 时码全乱） |
| I4 | 每个切点必须声明接续手段，且与本路线 `caps` 相容 | 现由 seam 阶段（封装之后）补记，封装期无人判 | **G3 门**：三情形（连贯动作被拆开 / oner / 单场超上限被拆开）才允许 first_frame，其余用参考素材锁一致性（`Agents/workers/seam.py:62`）。**`① 末帧定格承接` 不是禁区，是 G3 的合法答案**（见 §9 R1） |
| I4b | 「单元内不得跨场景」**不是**不变式 | 现网允许同场景切换与对话拆分留在同一单元（`Agents/workers/seam.py:62` 把它们归为离散镜头走 reference） | 不作门。跨场景只构成一个**更好的切点理由**，不构成必须切 |
| I5 | 单元号在 `feed.md` / `spec.feed_units` / 回传 Pro `unit_index` 三处一致 | `seam_ledger.packed_units` 与 `feed_package.build_feed_package` 同源；Pro 侧映射在 `end/http_transport.py:631-648`（`unit_index` → `_feed_units` → `assemble_steps` → `step_id`） | 不变；同源改为"已裁定切点" |
| I6 | 机检只判不写 | **已破**：`end/gates.py:129-144` 在门内回写 `feed.md`（:142） | §3-S2 修复项 |
| I7 | 数值单源（路线能力卡 + 派生层） | **已破**：`pack_resolver` 在生产代码里零调用方（仅 `tests/` 与 `scripts/`） | §3-S5 + PR-1 |
| I8 | 任何降级都可见且可计费 | **已破**：§3 的 9 处静默动作 | 本文全部消灭 |

**不改的结论**（只精确化）：DP 摘出默认路径；模型出切点不出秒数；四道硬门（§4）；
四级出口 **模型 → 返修（`packing.max_repair = {fast:1, refine:3}`）→ DP 旁路三处留痕
（`packing.fallback="dp"`）→ escalate 回 P3 分镜（`packing.escalate_to="storyboard"`）→
只有连分镜都无法拆才 paused 等人**；能力卡事实从剧本阶段（P1）起注入。

---

## 2 消费点清单

`group_shot_durations` 的**外部直接调用点 5 处**（`common.py:207`、`skeleton.py:159`、
`seam_ledger.py:622`、`board_shots.py:754`、`feed_format.py:656`），加 `feed_format.py:514`
的 `group_shot_durations → _pack_shot_durations` 内部一跳。
**合计 41 个消费点** = A 组 10 + B 组 13 + C 组 18（下表逐行可数；`A注` 是 re-export 面，不计入）。

### 2.1 A 组 · DP 本体与同族贪心（`end/stages/feed_format.py`）

| # | 位置 | 现在拿它干什么 | 迁移后职责 | 影响的可见产出 |
|---|---|---|---|---|
| A1 | `feed_format.py:480-514` `group_shot_durations` | 唯一 DP 入口；默认 `minimum=4, target_min=8`，`limit=clip_limit(locks)`，`target_max=pack_limit(locks)` | **降为兜底**：改名为 `dp_pack_shot_durations` 并由 `packing.fallback=="dp"` 显式调用；默认路径不再 import | 单元数、每单元秒数、单元标题 `N/M` |
| A2 | `feed_format.py:517-566` `_pack_shot_durations`（`cost` 在 530-544） | O(n²) 代价函数：填到 30 优先，短于 4 罚 1000，超限拆 | 保留不动（兜底体），但**加 `# UNREACHABLE-FROM-DEFAULT` 头注**，并在 `cost` 处标注口径来源 | 同上 |
| A3 | `feed_format.py:349-362` `_unit_over_cap` | 扫单元内 `At MM:SS.mmm` 判是否超 `pack_limit()`（**不读 locks**） | 改为**校验器**（G1 的旧形态）；只读不写；或随 A4 一起下线 | 无（纯判） |
| A4 | `feed_format.py:365-390` `_settle_ready_units` | 掉 Shot 1 时钟 + 对超限单元调 A5 拆刀 + 重编号标题 | **删除默认路径**；兜底时也只由 `packing.fallback` 显式触发 | 封装稿段数、单元标题、时间码 |
| A5 | `feed_format.py:293-322` `_expand_overlong_unit`（递归 :322）+ `_restamp_shot:259-268` + `_renumber_feed_heads:332-346` | 把切点越过 clip_limit 的镜头挪进新单元，**重写这些镜头的 `At` 时间码**并整体重编号 | **静默降级 → 报错**（§3-S2）；模型已裁切点后此函数无正当输入 | 单元数、镜内时间码、`N/M` 标题 |
| A6 | `feed_format.py:625-694` `feed_duration_failures` | 机检。三段：总时长被压缩（:655-677）、单镜超限（:678-683）、对白被压缩（:684-693）。**:656 内部调 A1 把"建议分组"写进返修文案** | **拆**：保留三段判定为校验器；**删 :656-668 的 DP 建议语段**，改为引用已裁定单元；对白段 :684-693 与 G4 重叠，保留（`_spoken_utterance:594-603` 的本体匹配是唯一实现，别复制） | 返修简报正文（会告诉模型"应按这些单元写回"） |
| A7 | `feed_format.py:711-737` `normalize_h3_shot_cuts` → :736 调 A4 | 归一化 H3 切点格式 | 保留格式归一（`_normalize_h3_shot_cuts_block:740-748`、`_flip_leading_shot_clocks:697-708`），**摘掉 :736 的 `_settle_ready_units`** | 封装稿正文 |
| A8 | `feed_format.py:393-402` `_declared_h3_duration` | 声明时长；`<4` 静默抬到 4 | 改为按能力卡 `unit_min_seconds` 判 FAIL，不再抬 | `duration:` 行 |
| A9 | `feed_format.py:449-469` `_fill_missing_h3_duration` / `_fill_duration_block:420-446` | 缺 duration 时按"最后一刀 + 末镜长"补写 | **保留但改为断言**：迁移后 duration 由程序从切点算，缺行属于程序 bug，不是模型 bug → 报错，不补写 | `duration:` 行 |
| A10 | `feed_format.py:791-811` `_shot_groups`（第二套贪心分组器，cap 用 `pack_limit()` **不读 locks**） | 被 `_normalize_loose_h3:995` 用；把裸 H3 散文按 30s 贪心切段，:1008-1011 再 `span or 4` 静默抬底 | **删除**：切点由模型裁定，不允许从散文时间码反推分组 | 段数、`duration:`、段标题 |
| **A注** | `end/stage_runner.py:108-159` | facade：`_pack_shot_durations`(:129)、`group_shot_durations`(:128)、`_shot_groups`(:142)、`_expand_overlong_unit`(:117)、`_unit_over_cap`(:120)、`_settle_ready_units`(:121)、`feed_duration_failures`(:136) 全量 re-export | **不计入 41**，但与被删符号同步摘除；`tests/test_stage_split_facade.py:45-60` 会**自动红**（它按 AST 扫模块级 def 逐个断言 re-export 同一对象） | `patch("end.stage_runner.*")` 的 24 处测试钩子 |

### 2.2 B 组 · 写稿侧（`Agents/workers/feed/`）

| # | 位置 | 现在拿它干什么 | 迁移后职责 | 影响的可见产出 |
|---|---|---|---|---|
| B1 | `common.py:193-207` `packing_groups`（**:207** 调 A1） | 写稿侧唯一漏斗；行源 `shot_duration_list` | 改为 `adjudicated_groups(state)`：优先读 `state["packing"]["cuts"]`，缺失才调 A1 兜底并留痕 | 全部下游 |
| B2 | `skeleton.py:143-168` `packing_shot_skeleton`（**:159** 又调一次 A1） | **第二条独立 DP 路径**，行源是 `_packing_shot_rows:106-140`（canvas 优先，回落分镜标题），**与 B1 不同源** | 接口不动（签名 `packing_shot_skeleton(state, limit=None)`），内部换成 `groups_from_cuts(_packing_shot_rows(state), state["packing"]["cuts"])` | `[Shot N] At MM:SS.mmm` 骨架、`分镜N（起-止）` |
| B3 | `skeleton.py:324-421` `shot_skeleton_failures`（**:336** 调 B2） | 已经是个纯校验器：拿 DP 骨架逐段对镜号/切点/空正文 | **G2（覆盖与顺序）落章之后的格式层**：骨架来源变了，函数体不改；错误文案里"不要自己发明切点"必须删（切点正是模型裁的） | 封装门 FAIL 文案、返修目标 |
| B4 | `plan.py:144-201` `packing_plan_note`（**:147** 调 B1，**:163** 调 B2，**:190** 调 scaffold，**:191** 调 B9） | 把 DP 分组、每段 duration、骨架、"不要自己另分组"写进首写与返修 user 消息 | **换成 §5 的新输入块**（能力卡 + shot 表 + 可下刀位置及每刀可用的接续手段）；删掉所有 `【…】镜头 a-b：x+y=z` 与"不要自己发明切点"句 | 发给模型的第一份简报 |
| B5 | `plan.py:99-141` `h3_packing_scaffold(groups, style="")` | 用 groups 预写单元标题 + `duration: sum(group)`(:138) + 四字段骨架 | **接口不变**（groups 作参数），只换调用方喂进来的 groups 来源 | 空骨架正文 |
| B6 | `plan.py:230-253` `correct_unit_durations(text, groups, h3)` + `_materialize_units:376-412` + `_render_planned_unit:337-373` + `_write_unit_duration:415-424` | 把 DP 的段数与秒数**覆写**回模型稿；段数不符时 :245 走 `_materialize_units` 重建每段 | 改为**校验后落章**：先跑 §4 四门，过了才写 `duration:`；不符 → 返修（不再重建、不再 `_assign_source_units:300-334` 硬塞） | 单元数、`duration:`、单元正文归属 |
| B7 | `plan.py:583-598` `spoken_lines_for_units(state, groups)` | 按 DP 组长度把分镜台词切给各单元；:595-597 把余下单句**全塞进最后一单元** | 入参改为裁定 groups；:595-597 的兜底尾巴改为 **G2 报错**（镜头序对不上就是划分错） | 每单元 `台词:` 内容 |
| B8 | `plan.py:664-693` `place_owned_spoken_lines`（**:671** 调 B1，:677 段数不符直接原样返回） | 把分镜台词写进"拥有该镜头的单元" | 保留，改数据源；:677 的静默 `return raw` 改成报错（这是第 8 处静默） | 台词落在哪一段 |
| B9 | `plan.py:742-768` `packing_unit_asset_lines`（**:751** 调 B1 → `seam_ledger.unit_storyboard_images`） | 每单元一行 `资产：` | 保留，改数据源 | `资产：` 行内容与条数 |
| B10 | `plan.py:900-947` `apply_packing_plan`（**:922** 调 B1，**:943** 调 B2，:944 调 B9，:940/:947 写 `meta["fold_source"]`） | 封装稿定稿总入口：折 JSON → 覆写 duration → 补台词 → 注风格锁 → 注镜号骨架 → 注资产 | 加一步"读/裁切点"。**不新增 `meta["packing_source"]`**：来源只落 `run_state.packing.source`（§7.2），`meta` 的 `fold_source`（:940/:947）保持只记折叠路径 | 最终 `feed.md` |
| B11 | `repair.py:62-83` `draft_is_complete`（调 B2）+ `last_complete_draft:85-104` + `merge_targeted_repair:107-130` | 用 DP 骨架判断"这稿齐不齐"，决定返修能合回哪一版基稿 | 保留，改数据源；**注意**：模型改切点会让上一版基稿"不完整"，`named_repair_units:21-31` 按单元号合并会跨划分错并 | 返修后保留哪些单元正文 |
| B12 | `loop.py:66` / `:100`（`packing_plan_note`）、`:139`（镜号锁返修简报里调 B2）、`:161`（审查简报里调 B2）、`:227`（调 B10） | 每轮把 DP 事实注入 generator / critic user 消息 | 四处都换成读裁定结果；`:141` "切点和镜号已经按分镜算好…不要自己发明切点" 整段作废重写 | 提示词正文 |
| B13 | `Agents/workers/critic.py:116` `_source(runner.feed_duration_failures)`、`:125` `_source(feed.packing_shot_skeleton)` | 把 DP 与 A6 的**源码**塞进审查 skill | 改为塞新校验器源码；`tests/test_critic_skill.py:116/:120` 直接断这两个串存在，必须同步 | 审查员看到的规则文本 |

### 2.3 C 组 · 下游与交付（`end/`、`AI/`）

| # | 位置 | 现在拿它干什么 | 迁移后职责 | 影响的可见产出 |
|---|---|---|---|---|
| C1 | `end/seam_ledger.py:599-633` `_shot_slices`（**:622** 调 A1，**不传 locks**；:623-626 段数不符时回落"一镜一单元"或空） | 决定"哪些分镜落在哪个封装单元" | 改为读裁定切点；:616-626 两条静默回落都要报错 | 段缝台账条数、每单元参考图、每单元 `action_continuous` |
| C2 | `seam_ledger.py:658-677` `unit_storyboard_images`（:665 调 C1） | 每单元资产栏并集，交给 C5 的 `_union_shot_images:648-655` → `cap_reference_ids` | 保留，改数据源 | 每单元参考图**条数**（见 S4） |
| C3 | `seam_ledger.py:680-736` `packed_units`（:702/:705 调 C1/C2，:731-734 从成员镜头提 `action_continuous`） | 出片用的单元表 | 保留，改数据源 | `spec.feed_units`、提交单元数 |
| C4 | `seam_ledger.py:776-787` `units_for_submit`（:778 调 C3） | 单元 + 台账合并后的提交参数 | 保留 | `video_mode` / `first_frame_source` |
| C5 | `seam_ledger.py:1309-1341` `seam_blocks_render`（:1320 调 C3） | 无台账就锁住出图出片 | 保留 | 能否出片 |
| C6 | `end/workflow_from_spec.py:296-364` `collect_steps`（:307 C4、:308 C2、:310 C1、:333 `_duration_from_feed`→S1） | 一个单元一条 ComfyUI 视频节点 | 保留，改数据源 | ComfyUI 图、clip 文件数与 `step_id` |
| C7 | `end/feed_package.py:165-189` `_shot_unit_slices`（:167 调 C1；:170-188 分组对不上时**按声明秒数贪心填装**）→ 被 `build_feed_package:336` 调 | 生成回传 Pro 的 manifest | 保留，**删 :170-188 贪心回落**（第 9 处静默）；`units[].index/id=U1..` 直接来自裁定序 | **回传 Pro 单元号 `unit_index`、`units[].shotIds`、`seams` 链**（`docs/pro-result-return.md:15`） |
| C8 | `end/stage_gates.py:301` `_spec_patch` | `merged["feed_units"] = packed_units(merged)` | 保留 | `spec.json` |
| C9 | `end/stage_gates.py:428-451` seam 门（:436 调 C3） | 用单元数校台账条数 | 保留 | 分镜衔接门 PASS/FAIL |
| C10 | `end/stage_gates.py:452-491` feed 门（:468 `check_feed`、:470 A6、:480 B3） | 封装硬检总入口 | **四门挂在这里，且跑在 :468 之前**（§4.4） | 封装门 |
| C11 | `end/stage_runner.py:2146-2176` seam worker（:2154 调 C3） | 把单元喂给衔接环 | 保留 | 衔接账本 |
| C12 | `end/gates.py:129-144` `_prepare_h3_feed`（:139 调 A7，**:142 `Path(path).write_text` 回写 `feed.md`**），由 `check_feed:247` 与 `check_prompt:268` 调 | 门内格式化 + 落盘 | **必须改成只判不写**（I6/S2） | 盘上的 `feed.md` 正文 |
| C13 | `Agents/checks.py:118-188` `check_feed_draft`（:153 `check_feed`、:171 A6、:186-187 风格锁+B3） | worker 环内机检 | 四门挂这里（与 C10 同序） | 环内返修触发 |
| C14 | `end/board_shots.py:727-757` `packing_membership`（:754 调 A1，不传 locks） | "每个分镜属于哪个单元"——**当前无生产调用方**，只有 `tests/test_feed_packing_collapse.py:104` | 二选一：接进看板显示（改读裁定切点），或**直接删**。别默认它活着 | 看板（若接线）；否则无 |
| C15 | `end/board_shots.py:705-724` `apply_storyboard_shots` → `_shots_for_units:692-704`（用 `delivery_units(feed)`） | 无分镜行时每单元造一条 shot | 保留（单元数变了条数就变） | `spec.shots` |
| C16 | `AI/skills/registry.py:436-451` `_feed_merge_shape` | 把 `pack_limit` 写进 merge prompt："最后一刀不超过 %s 秒" | 改读能力卡 `unit_max_seconds`；这句在切点模型下要重写为"切点不超过… " | 合并模型提示词 |
| C17 | `Agents/workers/storyboard_skeleton.py:93-94` `_max_shot_seconds`→`pack_limit`；`:160` `_split_overlong_shots` | 分镜阶段按 30 预切镜头（见 S3） | §3-S3 | `spec.shots` 镜号与时长 |
| C18 | `locks.py:232-244` `clip_limit` / `:247-254` `pack_limit` | 硬顶常量 | §3-S5；`SEGMENT_LIMITS:16`、`DEFAULT_CLIP_LIMIT:19`、`DEFAULT_PACK_LIMIT:20` 成为兜底专用 | 全局秒数口径 |

**核实说明**：用户给的行号全部命中——`plan.py:147/671/751/922` 精确（147=packing_plan_note、
671=place_owned_spoken_lines、751=packing_unit_asset_lines、922=apply_packing_plan）；
`common.py:207` 精确；`skeleton.py:159` 精确；`seam_ledger.py` `_shot_slices` 的调用在 **622**（函数起 599）；
`board_shots.py` 调用在 **754**（函数起 727）；`workflow_from_spec.py` 消费点在 296-364；
`feed_format.py` 内部四个函数分别在 293 / 349 / 365 / 625，另 `_shot_groups` 在 791。

---

## 3 静默降级消灭表

本轮真正要消灭的东西。用户列的 5 处全部核实存在、行号准确；另发现 **4 处同类**（S6–S9），一并列出。

| # | 位置 | 现在的静默动作 | 改成什么 | 返修简报打到哪 |
|---|---|---|---|---|
| **S1** | `end/workflow_from_spec.py:21-35` `_clamp_duration`（`max(MIN_SECONDS, min(limit, int(value)))`；`MIN_SECONDS=4` 在 :11）。调用方：`:53`/`:61`（`_duration_from_feed`）、`:267`/`:269`（`collect_steps`）、`end/board_shots.py:682`、`end/intake.py:709` | 超 30 的声明被**下钳**成 30，短于 4 的被**上抬**成 4，且取 `int()` 丢小数 | **报错→有界失败**。此处已在出片构图期，门全跑完了，没有环能返修；抛 `PackingFactsError`，由 `render_loop` 落 `paused_by="failure"`（现成机制 `end/render_loop.py:1456`）。**`clamp` 不是合法兜底**（`packing.fallback` 只允许 `dp|none`，§4.4） | **feed（P4）**——`duration:` 与镜头和不符是封装稿的事；若根因是"这一单元在当前 `unit_max` 下装不下"，按 §4.4 走 **L4 `escalate_to="storyboard"`** 而不是 paused。简报必须带上"哪个单元、声明多少、镜头和多少"。例外：`intake.py:709` 是立项占位（无分镜），保留 4s 但改名为 `placeholder_duration()` 并加"仅占位"断言 |
| **S2** | `feed_format.py:293-322` `_expand_overlong_unit` + `_restamp_shot:259-268` + `_renumber_feed_heads:332-346`，经 `_settle_ready_units:382` ← `normalize_h3_shot_cuts:736` ← **`end/gates.py:139`**，且 `gates.py:142` **把改写结果写回 `feed.md`** | 机检内部把越界镜头挪段、**改写其 `At` 时间码**、重编号 `N/M`，然后落盘。模型和门看到的是被悄悄改过的稿 | **报错→返修**，并把 `_prepare_h3_feed` 改成纯函数（不再 `write_text`）。切点由模型裁定后，程序无权挪段 | **feed（P4）**。G1 的 `fix_hint` 直接给"把镜头 k 之后并入下一单元" |
| **S3** | `Agents/workers/storyboard_skeleton.py:97-127` `_split_overlong_shots`，调用点 `:160`（`max_shot_seconds` 来自 `:93-94` = `pack_limit`） | 按 30 预切长镜头：`:111 _fill_to_limit` 造份额、**:119-121 非末子镜清空 `dialogue`/`narration`**、**:122-123 打 `action_continuous=True`**、**:125-126 重编号全部镜号 S%02d**；全程不留记录 | **拆镜本身是对的（分镜层职权），错在静默**。P2 迁移期**保留现网行为**，但**命中即写 `packing.reason`，不许静默**；上游剧本"写了一个装不下的镜头"必须显形（这也是 L4 的数据来源） | **storyboard（P3）**。若该场在 `unit_max` 下确实无处可拆 → 走 L4 `escalate_to="storyboard"`，不是把封装稿打回 |
| **S4** | `seam_ledger.py:294-323` `reference_id_cap` + `cap_reference_ids`（**`:316 _LOG.warning` 后砍尾**）；同族 `:283-291 _listed_ids` 连 warning 都没有，直接 `>= H3_MAX_REFERENCE_IMAGES(22)` 截断 | 单元参考图超上限只写日志，悄悄丢尾部资产 → 角色一致性静默劣化 | **第一步只做报错化**（不砍尾、不静默），本质是 G1 的副作用：单元凑太满 → 覆盖镜头太多 → 资产并集超上限。返修动作 = 让模型在这个边界多加一刀。耗尽 → DP 旁路重算 → 仍超 → L4。**"改读 `limits.ref.image`"是另一件事，见 §9 R11** | **feed（P4）**，走 G1 |
| **S5** | `locks.py:247-254` `pack_limit = min(DEFAULT_PACK_LIMIT=30, clip_limit)` | 硬顶 30，**无视路线**。`config/route_packs.json:179` 的 `happywan-45` 写 `limits.unit_seconds=[2,45]`，派生 `pack_target = min(总时长, 45)`，却被这个 `min()` 压成 30；而 `pack_resolver` 在生产代码里**零调用方**（只有 `tests/test_pack_resolver.py`、`tests/test_route_packs.py`、`scripts/gen_pack_skill_index.py`） | 改 fail-closed 读 `limits.unit_seconds[1]`（段目标走派生层 `derive_pack_facts` 的 `pack_target`——**`limits.pack_target` 这个数据键已删除**，不许再写）；取不到卡**报错**，不回落 30。`min(...,DEFAULT_PACK_LIMIT)` 整体删除 | 不是返修问题，是**事实来源**问题。挂 PR-1（只改读源，不放开路线） |
| **S6**（补） | `feed_format.py:791-811` `_shot_groups` | **第二套分组器**（贪心按时间码，`cap=pack_limit()` 不读 locks），从裸 H3 散文反推段与 `duration`（`:1008-1011 span or 4`） | 随 A10 删除；`_normalize_loose_h3:981-1022` 只保留字段名归一，不再造段 | feed（P4）；触发时说明模型根本没按骨架写 → **G2** 先 FAIL |
| **S7**（补） | `feed_format.py:484` 默认 `minimum=4`、`:393-402` `<4→4`、`workflow_from_spec.py:11 MIN_SECONDS=4` vs `limits.unit_seconds=[2,30]`（wan3-30，`config/route_packs.json`） | 三处口径不一致，实际生效的是最紧的 4：一条 2–3s 的合法短单元会被判死 | 统一成 `limits.unit_seconds[0]`；G1 的 `unit_min` 只有一个来源 | 不是返修，是 §4 G1 的参数定义（§9 未决①） |
| **S8**（补） | `plan.py:677` `place_owned_spoken_lines` 段数不符时 `return raw`；`plan.py:925-926` 只记 `fold_source="materialize"` 就重建每段 | 台词归位整步被跳过，无人知道 | 报错→L2 返修（feed）；重建分支按 §5.3-B6 改成"四门没过就抛" | feed（P4）；`meta["fold_source"]` 继续只记折叠路径，**不塞来源**（§7.2） |
| **S9**（补） | `feed_package.py:170-188` 分组对不上时按 `unit["duration"]` 贪心填装；`seam_ledger.py:616-626` 时长不可用时回落"一镜一单元" | 回传 Pro 的 `shotIds` 可能与真实划分无关，且完全静默 | 报错（`FeedPackageError`，现成异常类）→ 有界失败，不产 manifest | feed（P4）；这是**交付面**，报错比错传好 |

---

## 4 四道门设计

### 4.1 落点

**新建 `end/packing_gate.py`**（纯函数、无 IO、无 LLM、不 import `Agents/`）。理由：

- 要同时被环内 `Agents/checks.py:118 check_feed_draft` 和门外 `end/stage_gates.py:452 check_stage('feed')` 调用——现成同构就是 `feed_duration_failures`（`Agents/checks.py:171` 与 `end/stage_gates.py:470` 双挂）与 `shot_skeleton_failures`（`Agents/checks.py:187` / `end/stage_gates.py:480` 双挂）。
- `end/` 可以 import `AI/skills/pack_resolver`（`end/locks.py` 的反向禁令只针对 `AI/` 不许 import `end/`，见其 docstring）。

| 门 | 判据（与 `docs/route-pack-skill-schema.md` §13.5 一致） | 函数 | 事实来源 |
|---|---|---|---|
| **G1 时长窗** | 每单元 `Σ ∈ [limits.unit_seconds[0], limits.unit_seconds[1]]`。段目标 `pack_target` **只用于排序，不缩窗** | `gate_unit_sums(cuts, rows, facts)` | 能力卡 `limits.unit_seconds` + 派生层。现状差距：DP 的 `cost` 只有软罚（`feed_format.py:539-544`），且**单镜超 `limit` 记 0 分**（`:534-536`）——DP 会心安理得吐出一个超长单元，不构成门 |
| **G2 覆盖完整且顺序不变** | shot 无遗漏、无重复、**不乱序**：区间严格递增、首尾相接、正好覆盖 P3 全部正时长镜 | `gate_shot_coverage(cuts, rows)` | P3 分镜镜号序列。顺序错 = 时码全乱（时间码由程序按 rows 顺序累加，`skeleton.py:46 _unit_shots`）。现状差距：只有 prose 要求（`plan.py:124-126`），无程序判据；正时长口径见 `skeleton.py:107`、`common.py:193-207` |
| **G3 接续手段合法** | 每个切点声明 `SEAM_OPTIONS` 之一（`locks.py:27`），且与本路线 `caps.continuity` / `caps.frames_vs_reference_mutex` 相容 | `gate_seam_choice(cuts, seams, rows, facts)` | `caps.continuity.extend` + `caps.frames_vs_reference_mutex` + 三情形规则（`Agents/workers/seam.py:62`、判据 `seam_ledger.py:382-398 needs_first_frame`）。同链已有硬门可复用文案：「视频延长只能配 ①」`seam_ledger.py:1083`、「首帧不能再带参考图」`:1088`、「② 不能写定格」`:1148` |
| **G4 对白不跨单元截断** | 一句台词不许跨单元截断：台词所在镜整体落在同一单元 | `gate_dialogue_whole(cuts, rows)` | `storyboard_spoken_lines`（`feed_format.py:578-588`）/ `spoken_lines_for_units`（`plan.py:583-598`、`plan.py:148`）。现状差距：**至今无人判**；反证是 P3 拆超长镜时把对白整体挪到最后一个子镜（`storyboard_skeleton.py:119-121`），说明跨段台词一直靠"删掉一半"收拾 |

**G3 的三情形（唯一允许首帧接续的情形）**：① 连贯动作被拆开（`action_continuous`）② 一镜到底（`oner`）
③ 单场超过路线上限被拆开。**其余切点一律用参考素材锁一致性**（`Agents/workers/seam.py:62`，
程序侧判据 `needs_first_frame` `end/seam_ledger.py:382-398`）。

**两处明确不作门**（写成门会死人）：

1. **撤销「`① 末帧定格承接` 处不可切」**。`action_continuous` 是 P3 拆超长镜时由程序亲手打的标
   （`Agents/workers/storyboard_skeleton.py:123` `child["action_continuous"] = True`），
   而缝合审批正读它（`end/seam_ledger.py:395` → `needs_first_frame` 返回 `True`）。
   它是**唯一"该切且必须接续"的位置**，是 G3 的合法答案，不是禁区。死锁实证见 §9 R1。
2. **删除「单元内不得跨场景」这类约束**。现网允许同场景切换与对话拆分留在同一单元
   （`Agents/workers/seam.py:62` 把"对话拆分、剧情连续、同场景切换"归为离散镜头走 reference）；
   跨场景也不是必须切的理由，只构成一个**更好的切点理由**。

入口：`evaluate_packing(cuts, seams, rows, facts) -> list[Failure]`。全部返回
`extensibility.Failure`，**不再返回字符串列表**（与 A6 的旧形态区分开）。
四道门是**程序逻辑**，写在 `end/`，**不进 pack、也不进 binding**——`packing` 块只声明
谁裁决（`decider`）/ 退到哪（`fallback`）/ 修几次（`max_repair`）/ 升级给谁（`escalate_to`）/
目标覆写（`target_override`）。全过 → 采纳，落 `run_state.packing.source = "model"`。

### 4.2 `compose_repair_brief` 怎么接

`extensibility.py:36-50` 已按 `owner` 分组并自动合并机检+语义（RC2），无需改造，只需喂结构化 Failure：

```python
Failure(owner="feed", code="EXT-PACK-01", message="单元 2 Σ=34s 超上限 30s",
        scope="封装单元 2/4 · 镜头 8-12", fix_hint="把镜头 12 并入单元 3")
```

- `owner` 只有两个取值：`"feed"`（模型能自己改切点/换接续手段解决的）与 `"storyboard"`
  （根因在镜头表，例如 S3 造的 `action_continuous` 链超 `unit_max`，模型无论怎么切都无解）。
  这条路由就是 L4 `packing.escalate_to="storyboard"` 的实现机制——`compose_repair_brief` 把
  `storyboard` 块单独成段，交回 `stage_runner` 的返修分账（`end/stage_runner.py:2946-2950`
  的 `attempts >= REPAIR_LIMIT` 判定就是这条链的出口）。
- **简报三件必带**（§13.6 L2 口径）：① 哪道门红；② 哪一刀（单元序号 + 边界镜号）；
  ③ 实测值（该单元 Σ、上下限、可下刀位置清单）。缺任何一件就是"模型不知道该改什么"的无意义返修。
- 同步登记：`extensibility.py:98-103 SUBCODES` 加 `EXT-PACK-01..04`，
  `:116-123 CAPABILITIES` 加一条 `packing-cuts`（`reference` 指向新能力文档、`tests` 指向
  `tests/test_packing_gate.py`、`stage:"P4"`），否则 `validate_capabilities()`（`:126-139`）红。
- 现成挂载范例：`end/stage_gates.py:346-351`（script 分支已经在用 Failure + compose_repair_brief）。

### 4.3 与现有 `check_feed` / `feed_duration_failures` 的关系：**并列，且四门先跑**

| 阶段 | 顺序 | 说明 |
|---|---|---|
| 环内 | `check_feed_draft`（`Agents/checks.py:118`）内：**先** `evaluate_packing` → 有 FAIL 就**直接返回**，跳过 :153 `check_feed` 与 :171 `feed_duration_failures` | 切点没定，格式化与秒数复算都没有意义 |
| 门外 | `check_stage('feed')`（`end/stage_gates.py:452`）内：**先**四门 → 过了才 :468 `check_feed`、:470 `feed_duration_failures`、:480 `shot_skeleton_failures` | 同上；并保证 `check_feed` 不再回写文件（C12/S2） |

不替代的理由与边界：

- `check_feed`（`end/gates.py:219-258`）管**万相结构 / 噪声 / 段标题自相矛盾**，与划分无关。
- `feed_duration_failures` 的三段里，**总时长被压缩（:655-677）被 G1 + 程序 sum 取代**（模型不写秒数，程序算的必然等于镜头和）；**单镜超限（:678-683）移交给 S3 的分镜门**；**对白被压缩（:684-693）与 G4 重叠但保留**——G4 查"切点位置会不会截断句子"，旧段查"正文里句子还在不在"，两者对象不同。删除 :656-668 的 DP 建议分组文案（A6）。
- `shot_skeleton_failures`（B3）是 G2/G3 之后的**格式层**（镜号从 1 起、首镜不带时间、切点时间码对不对），保留但**必须改读裁定骨架**，否则它会拿 DP 骨架去否决模型刚裁定的合法划分——**这是迁移里最容易漏的一处对立**。

### 4.4 四级出口（L1–L4）

```
L1  模型划分 → 四道门全过 ──► 采纳（packing.source="model"）→ 继续写单元正文
        │ 任一门红
        ▼
L2  返修，上限 = packing.max_repair 按端分档 {fast:1, refine:3}（§7.1）
    简报走 compose_repair_brief（extensibility.py:36-50），三件必带（§4.2）
        │ 用满仍未过
        ▼
L3  DP 旁路（packing.fallback="dp"）→ 继续出片，三处留痕缺一不可（§7.2）
    fallback 合法值只有 dp | none；**clamp / 静默重切不是合法兜底**
        │ DP 也造不出合法划分
        ▼
L4  escalate 回 P3 分镜（packing.escalate_to="storyboard"）；连分镜都拆不开 → paused 等人
```

**L4 不是失败，是把问题退回给正确的阶段。** 走到 L4 的可解情形只有一类：**某场戏/某个镜头在当前
`unit_max` 下装不下**——该由分镜层拆镜或挪台词，而不是把封装稿打回去重写（段数与上下限不会因为
重写正文就变合法）。拆镜权本来就在分镜层：`Agents/workers/storyboard_skeleton.py:160` 的
`_split_overlong_shots`（def 在 `:97`）干的就是这件事。**只有连分镜都无法拆**（剧情就是一镜不可断）
**才 `paused` 等人**，且返修对象仍是 P3，附 `packing.reason` 说明哪一刀无处可下。

`minih3-15` 不参与本迁移：`packing = {decider:"dp", fallback:"none", max_repair:{fast:0,refine:0},
escalate_to:"none"}`（`config/route_packs.json:305-306`）——即将下线的路线继续用老算法，这是显式表达
而非遗漏；它同时是 `prefer=short_cuts` 与 `decider=dp` 两个枚举值的唯一活体样本，删了这两条取值就成了死字段。

---

## 5 模型契约

### 5.1 新输入块（替换 `packing_plan_note` 的分组段，B4）

三段，全由程序生成，按序拼进 `loop.py:66`（首写）与 `loop.py:100`（返修）的 user 消息：

1. **能力卡段** — 数值**一律来自 `derive_pack_facts(pack_id, total_seconds)`**（派生层，§13.2 的四个
   派生键 `unit_is_film` / `min_units` / `seam_gate` / `pack_target` / `tail_seconds`），渲染成
   `render_capability_card(pack_id, total_seconds, stage)` 的文本。`pack_for_locks(locks)`
   （`AI/skills/pack_resolver.py:940`）定位包名。
   **`resolve_slots`（`:854-904`）只负责把派生值转发给写作侧**（`slots.seam_gate` 的 `from` 指向
   `facts.seam_gate`）；**派生键不是 pack 事实名，数据里不许再存 `caps.seam_gate` / `limits.pack_target`**
   （`config/route_packs.json` 顶部 `_comment` 第 12 条已把这两条从数据里删除，lint 见到即红）。
   `total_seconds` 缺失时 `derive_pack_facts` 返回**保守值**（`seam_gate="unknown"`）而**不抛错**——
   `lint()` 与 `docs/schema/pack-skill-index.md` 要在无项目上下文下也能渲染。
   **注入点从 P1 剧本阶段起**（`STAGES:55` 已支持 P1；今天生产链路一次没读过，见 I7）：落点在剧本
   简报组装处（与 `Agents/workers/script_skeleton.py` 的骨架注入同层），不在封装阶段才第一次出现。
   现网差距：P1/P2 的 prompt **完全不提单段上限**（`end/stage_runner.py:1392-1395`）。
2. **shot 表段** — 一行一镜：`镜头 3 ｜ S03 ｜ 7.0s ｜ 在场: 女生 ｜ 对白: 有 ｜ 连续: 是/否`。
   数据源 `skeleton.py:106-140 _packing_shot_rows`（**先与 `common.py` 的 `shot_duration_list` 合并成
   单一行源**，见 §9 R3）。
3. **可下刀位置段** — 程序按 rows 预先算出每个边界 `i|i+1` 的**事实**与**该刀可用的承接手段**，
   不做"可切/不可切"的判决（G3 判的是手段是否相容，不是位置）：
   `边界 7|8：跨场景 EP001-SC01→SC02 · 承接可选 ①②③④` /
   `边界 4|5：连贯动作被拆开（action_continuous）· 承接应选 ①，首帧接续，这一发不带参考图` /
   `边界 9|10：一镜到底（oner）· 承接应选 ①` /
   `边界 6|7：同场景切换（台词已说完）· 承接用参考素材锁一致性`。

### 5.2 输出格式与解析

模型**只出切点，不出秒数**；但 G3 要求**每刀声明一个承接手段**（`SEAM_OPTIONS`，`locks.py:27`），
否则 G3 无输入可判。允许的唯一形态：

```
单元1: 镜头 1-7
切点理由: 前七镜是雨巷相遇的完整节拍
承接: ①
单元2: 镜头 8-12
切点理由: 换到山道，情绪转场
承接: ②
```

`承接` 只在"这一单元**之后**还有一刀"时必填；末单元不写。解析函数
`parse_cut_plan(text, shot_count) -> (cuts, seams)`，放 **`end/packing_gate.py`**
（与门同模块、同测试文件）。正则（MULTILINE）：

```python
_CUT_LINE = re.compile(
    r"^[ \t]*单元[ \t]*(\d+)[ \t]*[:：][ \t]*镜头[ \t]*"
    r"(\d+)(?:[ \t]*[-–—~][ \t]*(\d+))?[ \t]*$"
)
_SEAM_LINE = re.compile(r"^[ \t]*承接[ \t]*[:：][ \t]*([①②③④])[ \t]*$")
```

硬性规则（解析层拒绝，不进门）：单镜单元允许写成 `镜头 9`（等价 9-9）；出现 `秒`/`s`/`（…）`
时间注 → 解析失败；单元号必须从 1 起且连续；首段 start 必须为 1；末段 end 必须等于 `shot_count`；
同一段重复出现两行 → 失败；非末单元缺 `承接` → 失败。任何失败都是"结构错"，直接进 L2 返修
而非 L3 兜底（`packing.fallback` 只兜"划分无解"，不兜"格式不对"）。

### 5.3 骨架链：接口不变、数据源换掉

| 环节 | 现签名 | 改动 | 调用方 |
|---|---|---|---|
| 裁决 | 新增 `adjudicate_packing(state, facts) -> {"cuts":[…], "seams":[…]}`；来源只落 `run_state.packing.source`，**不进返回值、不进 `meta`** | — | `plan.py:900 apply_packing_plan` 开头 |
| B2 骨架 | `packing_shot_skeleton(state, limit=None)` | 签名不变；`:159` 的 A1 调用换成 `groups_from_cuts(rows, cuts)` | `plan.py:163/:943`、`repair.py:67`、`loop.py:139/:161`、`skeleton.py:336` |
| B1 分组 | `packing_groups(state, limit=None)` | 签名不变；`:207` 同上换源 | `plan.py:147/:671/:751/:922` |
| B5 骨架文本 | `h3_packing_scaffold(groups, style="")` | **完全不改**（groups 已是入参） | `plan.py:190`、测试 |
| B6 落章 | `correct_unit_durations(text, groups, h3=None)` | **完全不改签名**；`plan.py:245` 的 `_materialize_units` 重建分支改为"四门没过就抛，不再重建" | `plan.py:924` |
| B10 总入口 | `apply_packing_plan(text, state, meta=None)` | 签名不变；`meta["fold_source"]`（:940/:947）**保持只记折叠路径**，不塞来源 | `loop.py:227` |
| G3 落账 | 新增：把 `seams` 写进 `spec.feed_units[i].d_lock` | `SEAM_SLOT_KEYS`（`seam_ledger.py:855-868`）已含 `d_lock`；`_lock()`（`:211-230`）已能把 `①`→`"1"` | 见 §9 R2：不接这一步，模型声明的承接手段就是装饰 |

`cut → 单元标题/秒数` 的程序侧唯一渲染函数保持 `sum()`，沿用 `plan.py:138`/`:239`/`:402` 三处
`sum(group)` 的现成写法；新增任何"模型写来的秒数"字段都视为契约违规。

---

## 6 测试迁移表

实际钉住 DP 行为的测试文件是 **16 个**（不是 9 个）。口径：`grep` 本文符号命中数。

| 文件（命中数） | 现在断什么 | 迁移后变成什么 | 风险 |
|---|---|---|---|
| `test_clip_limit.py`(30) | `group_shot_durations` 的 6 组精确分组（:57-62）、47 秒镜头凑两个 30（:66-72）、`clip_limit/pack_limit` 常量、`feed_duration_failures` 四种声明（:76-95、:137）、`registry.merge_prompt` 的最后一刀秒数 | **改为兜底路径测试**（显式 `fallback:"dp"` 下仍成立）+ 能力卡测试（`pack_limit` 断言删） | 高。它是 DP 语义的"宪法"；整体删会失去兜底回归。建议改名 `test_dp_fallback.py`，另建 `test_packing_gate.py` |
| `test_feed_packing_plan.py`(40) | `apply_packing_plan` 在 15 个场景里把 DP 分组覆写回稿；`:699` 断"不 dump 多余单元"；`:681` 断"拆而非钳"；`:111/:123/:130 correct_unit_durations` | **改为校验器契约测试**（同样输入下四门给出/不给出 FAIL）；覆写类断言删 | 高。覆盖面最大，逐条判"是格式契约还是划分契约" |
| `test_feed_shot_skeleton.py`(52) | 骨架与 DP 完全耦合：`:137` 断 `[22,20,22]` 三段、`:161` 断简报含骨架、`:346` 断 31s 镜头拆段、`:384` 断某稿原样返回、`:569` 断 Seedance 骨架与 `packing_groups` 同锁 | 拆两份：**切点→骨架**的映射测试（新语义）+ 旧 DP 断言迁到兜底 | 高。`:346` 的断言在新语义下直接反向 |
| `test_seam_ledger.py`(25) | `:321-322` 直接断 `group_shot_durations([5,5,6])==[[5,5,6]]`；`:320+` 断 `_shot_slices` 与提交条数一致 | 段缝条数测试**保留**但改喂裁定 cuts；`:321-322` 移到兜底 | 中。**用户列表里没有这个文件** |
| `test_skeleton_fold.py`(14) | 折叠环把专员正文塞进"已锁定的封装单元/镜号"骨架（`:1257` 起 8 个 packing_* 用例） | **改为校验器/骨架注入测试**：接口不变则大部分不用动 | 中（低改动量，因为 B5/B6 签名保留）。**用户列表里没有** |
| `test_feed_packing_collapse.py`(10) | `:104` 断 `packing_membership` == `apply_feed_binding` 结果；`:95` 断"打包不覆盖 13 条分镜 prompt" | `packing_membership` 若无生产调用方（C14）→ **删**；其余转兜底 | 中。**用户列表里没有** |
| `test_feed_dialogue_coverage.py`(2) | `feed_duration_failures` 的本体匹配三态（容忍说话人格式差异、真缺判死） | **原样保留**（A6 的对白段保留）；可加一条 G4 截断用例 | 低 |
| `test_stage_loops.py`(7) | `:283` 断 38s 压缩 FAIL、`:288` 断 DP 分组和=60、`:325` 断删句返修、`:356` 断产出 `duration` 序列 == DP 规划和 | `:288`/`:356` 转兜底或改读裁定 cuts；`:283/:325` 保留（G4/总和不符） | 中高 |
| `test_feed_package.py`(3) | `:247-264 test_packing_groups_match_render_slices`：断回传 manifest `units[0].shotIds==["S01"]`、`units[1]==["S02","S03"]` | **改为"回传单元号 = 裁定单元号"契约测试**（喂显式 cuts） | 高：这是交付面，改错静默 |
| `test_feed_style_lock.py`(9) | 风格锁与骨架注入顺序（`:130/:141/:159/:266/:267` 走 `apply_packing_plan`/`h3_packing_scaffold`/`packing_plan_note`） | 大部分**不用动**（签名保留）；`:266-267` 断"scaffold 出现在 note 里"必须改 | 低中 |
| `test_feed_unit_dialogue.py`(1) | 单元台词聚合自 `_shot_slices`/`collect_steps` | 保留，改喂 cuts | 低。**用户列表里没有** |
| `test_critic_skill.py`(2) | `:116/:120` 断审查 skill 文本里出现字符串 `feed_duration_failures` | 跟着 B13 改字符串；否则红 | 低（但是 PR 顺序敏感） |
| `test_feed_debug_log.py`(3) | `:356-357` 断 debug record 含 `apply_packing_plan.materialize_units/units` | **扩展**为断 record 里有 `run_state.packing.source` 的镜像（§7.2 第 ④ 处留痕） | 低 |
| `test_fold_refill.py`(1) | `:296` 断 JSON 草稿原样留给 `apply_packing_plan` | 保留 | 低 |
| `test_storyboard_skeleton.py`(隐式) | 不引用 DP 符号，但 `:464/:484/:499` 三个用例断的就是 **S3 的 `_split_overlong_shots`**（40s→[30,10]、80s→[25,25,30]），`:80` 断整数和=锁 | **P2 迁移期全部保留不动**——拆镜行为是对的（分镜层职权），错的只是静默。改为在命中处断"写了 `packing.reason`"，`:473/:496/:506` 里的 `30` 常量在 PR-1b 随路线放开一起改 | 高，且**必须在分镜阶段那一步做**，不能混在封装步里 |
| `test_stage_split_facade.py`(1) | `:45-60` 按 AST 扫 `end/stages/feed_format.py` 的每个模块级 def，逐个断言 `end.stage_runner` 原样 re-export 同一对象 | **删符号必须同步删 re-export**（A注），否则这个文件先红 | 低但**必踩**，且是唯一一个"改了别的文件它就红"的耦合 |
| `test_pack_resolver.py` / `test_route_packs.py` | 只钉**能力卡事实**（`resolve_slots(...)["unit_max_seconds"] == limits.unit_seconds[1]`，`test_route_packs.py:145-158`），**不钉 DP** | S5 接线后**新增**：`derive_pack_facts` 的五个派生键（含 §7.3 的 `tail_seconds` 公式）+ "生产链路真的读卡"各一条；并断 `lint()` 见到 `caps.seam_gate`/`limits.pack_target` 数据键即红 | 低 |

**用户列的 9 个里有 2 个不钉 DP**：

- `test_continuity_policy.py`（476 行）断的是 `end/render/prompts.py` 的连续性决策树
  （extend / first_frame / reference_video / images_only，`test_branch1..5`）与 caps 读取。
  **不需要迁移**；但它是 G3 的**语义上游**——`first_frame` 只在连续动作处使用，正是 §9 R1 那条被撤销
  的"禁区"口径的另一侧。它同时钉住了 `render/prompts.py:385-391` 的裸 `30/15` 尾段常数，
  §7.3 的 `tail_seconds` 派生层要接手的就是这两个数。
- `test_tail_clip.py`（208 行）断 `end/render_loop.py` 尾帧裁剪与 ffmpeg 调用。**不需要迁移**。

### 6.1 可在 P2 之前先建的子集（不依赖裁决权迁移）

| 可先建 | 位置 | 为什么独立 |
|---|---|---|
| G1–G4 单测（红→绿驱动开发） | 新建 `tests/test_packing_gate.py` | 纯函数：输入是显式 `cuts + seams + rows + facts`，与"谁裁定 cuts"无关 |
| `parse_cut_plan` 解析测试 | 同文件 | 只依赖正则与文本 |
| 能力卡/派生层接线测试 | 新建 `tests/test_pack_facts_wired.py` | 断数值来自 `derive_pack_facts`（不是 `resolve_slots` 的槽、更不是 `pack_limit`）；顺带钉住 happywan-45=45（今天=30 是错的）与 §7.3 的 `tail_seconds` 四例 |
| 参考图条数门测试（S4） | 扩 `tests/test_seam_ledger.py` | `cap_reference_ids` 报错化是独立改动 |
| `_prepare_h3_feed` 只判不写（S2/C12） | 扩 `tests/test_auto_gates.py` 或 `test_gates*` | 断"跑完门 feed.md 字节不变"，可先行 |
| `Failure`/subcode 登记 | `extensibility.py:98/:116` | 加数据不动行为；`validate_capabilities()` 立刻可验 |
| **不能先建**：B2/B3/B12/B13 的断言改写、`test_stage_split_facade.py` 同步 | — | 依赖裁决权真的换源 |

### 6.2 「文案与测试同步」**必须先于**放开路线：必须提前改的 17 条断言

新前置（`docs/route-pack-skill-schema.md` §13.1）：`happywan-45` 一生效、45 秒进入分组，
**全仓写死 30 的断言与提示词文案会集体翻红**。所以这 17 条断言必须在"放开路线"那一步**之前**改完，
不能反过来靠集体翻红来发现漏改。口径：`assert*` 行里把 `30` 当作**生效上限**（而非某路线的既有事实）来断的行。

| 文件 | 行号 | 断的是什么 |
|---|---|---|
| `test_clip_limit.py` | 62 | `group_shot_durations([30,10]) == [[30],[10]]` —— 30 当上限 |
| | 111 | 40s 单场拆成 `[30, 10]` —— S3 按 `pack_limit` 预切 |
| | 152 / 154 | `merge_prompt("feed", …)` 含「最后一刀不超过 **30** 秒」—— 源头是 `AI/skills/registry.py:436-451` |
| | 181 | `assemble_steps` 把 `duration:30` 之外的声明钳到 30 —— **正是 S1 的 clamp 被钉成期望行为** |
| `test_feed_packing_plan.py` | 100 / 101 | DP 把 60s 凑成 `[30, 30]` 且 `all(total <= 30)` |
| | 771 | `_declared(result) == [30, 30]` |
| | 789 | 时间码 `分镜5（00:24.000-00:30.000）：` |
| `test_feed_shot_skeleton.py` | 366 | `assertNotIn("duration: 30", fixed)`（负向，但绑定 30 这个上限） |
| `test_skeleton_fold.py` | 1894 | 同款时间码 `00:30.000` |
| `test_stage_loops.py` | 290 / 291 | `all(sum(group) <= 30 …)` |
| `test_feed_package.py` | 259 | `manifest["units"][0]["duration"] == 30` |
| `test_storyboard_skeleton.py` | 473 / 496 / 506 | `[25,25,30]`、`[30,10]`、`[25,25,30]` —— S3 预切结果 |

**另有 11 条不用改、但必须补对偶**：`test_clip_limit.py:21-29/:33/:34`
（`clip_limit("h3")==30`、`pack_limit("h3")==30`、`segment_limit(...)==30` 等）在 `wan3-30` 上依然为真，
需要**新增** `happywan-45 == 45` 的同形断言，否则 PR-1 的"读卡"改动没有正例守护。
`assertNotIn("duration: 15")` / `assertNotIn("钳成 15")` 这类负向守卫 6 条（`test_clip_limit.py:145`、
`test_feed_packing_plan.py:674`、`test_feed_shot_skeleton.py:288/:294/:365`、`test_stage_loops.py:302`）保持不动。

**同步要改的文案**（不在 tests 里，但同一批）：`Agents/workers/feed/plan.py:156-157`
「每段尽量凑满 30 秒…单镜最长 30 秒」、`end/stage_runner.py:1414` 裸 `pack_limit()` 的
「最后一刀不超过 %s 秒」、`Agents/workers/seam.py:62`「因单场超过 30 秒拆开」、
`plan.py:125`/`loop.py:141`/`skeleton.py:343,:372` 的「不要自己发明切点」。

---

## 7 预算与留痕

### 7.1 新增 1 次 LLM 调用对 B3 的影响：**B3 现在感知不到它**；真正的界是 `max_repair` 按端分档

| 事实 | 位置 |
|---|---|
| `project_model_call_limit = 60`；读法 | `config/gate_policy.json:2`；`end/gate_policy.py:119-143` |
| 只有 `mode == "fast"` **且** directive 带 `rpc`（推进类动作）才计数；`wait_human`/`error` 卡不消耗 | `end/gate_policy.py:704-711`（**`model_calls_total += 1` 在 :711**；越顶收敛到 `_ceiling_error_directive` 在 :707-708） |
| 命名诚实：这是"推进类 RPC 派发次数的保守上界"，不是模型调用数 | `end/gate_policy.py:7-9`、`:127-128` |
| **因此：切点裁决发生在一次 feed 派发内部的 worker 环里，不是一次 RPC 派发 → `model_calls_total` 不加计** | — |

真实约束是**三层夹**，别以为只有两条：

| 层 | 常量 | 位置 |
|---|---|---|
| ① 环内（一次 `run_feed_loop` 派发） | `DEFAULT_MAX_ATTEMPTS = 3`；`decide()` 用 `state["max_attempts"]` 判 `budget_exhausted` | `Agents/worker.py:12`、`:76-89`、`Agents/workers/feed/loop.py:323` |
| ② 门外（gate 级重写） | `REPAIR_LIMIT = 3`——**fast 也会读**：返修底座 fast/refine 共用、**不读 `project.mode`** | `end/stage_runner.py:1352`（注释 `:1353`「fast 与 refine 一致，不读 project.mode」、`:1359`）、上限判定 `:2946-2950`；`end/stage_gates.py:204-252 auto_gate_action` |
| ③ 项目级（B3） | 60 | 见上 |
| 另：出片 HTTP 重试 | `MAX_ATTEMPTS = 5` | `end/render_loop.py:131`、`end/comfy_loop.py:31` |

**`REPAIR_LIMIT=3` 与 `MAX_ATTEMPTS=5` 不是同一维度**：前者是"门没过，允许再让模型重写几轮"
（LLM 语义返修），后者是"一次付费提交失败后 HTTP 轮询/重投几次"（渲染重试，不重写稿）。
`REPAIR_LIMIT` 只认真实返修，空转轮走 `noop_stop` 不烧预算（`end/stage_runner.py:1355-1365` 注释、
`auto_gate_action:243-246`）。

**准确表述（订正）**：`REPAIR_LIMIT = 3` 在快出路径**同样被读**（不是"只在精修成立"），
但**项目级闸门只发得出 1 次返修**——`config/gate_policy.json` 的 `fast-stage-revise.budget.model = 1`
（`when.current` 含 `feed`），用满即落 fallback `fast-stage-error`（`do.error`，有界错误卡等人）。
所以 **3 在 Basic 是纸面数字**。契约因此按端分档：

```
packing.max_repair = {"fast": 1, "refine": 3}      # 已落数据，见 config/route_packs.json:16-18
minih3-15        = {"fast": 0, "refine": 0}        # decider:"dp"，模型不参与裁决 → 无返修可言
```

写成标量就是给 Basic 一个纸面预算，`lint()` 判红。

**新增调用量估算**：每轮环 +1 次裁决 → 单次派发最坏 +3（环内 3 轮）→ refine 侧门最多重写 3 轮 →
**refine 每项目最坏 +9～12 次；fast 侧因 ② 只有 1 次，最坏 +3～6 次**。全部对 `model_calls_total` 不可见。

**快出 34 条规则的预算实况**：34 行里 **27 行带 `budget.model`，合计 72 > `project_model_call_limit` 60**。
两套计数各管各的——规则级 `counts[rule_id]` 与项目级 `model_calls_total`（`end/gate_policy.py:690-711`）——
后果是项目在若干条规则各自用满之前就先撞 B3 顶：

| 规则 | budget | 迁移后的问题 |
|---|---|---|
| `fast-stage-revise`（资产/分镜/衔接/封装失败） | **1** | **最紧的一条**，也是 `max_repair.fast=1` 的数据依据。四道门在快出通道只容一次自动返修 |
| `fast-stage-error` | — | 上一行的 fallback；转错误卡，不计预算 |
| `fast-asset-choice` | 24 | 单行最贵。切点门若把失败误路由成资产问题，会先吃光这 24 |
| `fast-passed-gate` | 8 | 恢复/链上限后推进用；DP 兜底留痕若触发额外停点会挤占 |
| `fast-intake-lock` | 12 | 能力卡从 P1 注入会新增立项期文案，但不新增派发 |

**B3 计数的两种口径，二选一、不许含糊**（`docs/route-pack-skill-schema.md` §13.8）：
① 在派发处显式纳入计数（每轮划分/返修各 +1，fast 最坏 `1 + 1 = 2`）；
② 在文档与看板承认"B3 感知不到封装链的调用增长"，并用 `max_repair` 给封装链单独设界。
**L3 的 DP 旁路两种口径下都不计**（纯函数、零调用）。预算耗尽时按现口径收敛到有界错误卡，
**不许为省调用跳过四道门**。

### 7.2 三处留痕（L3 DP 旁路时）与 `run_state.packing` 字段

**字段名以 `docs/route-pack-skill-schema.md` 为准，`meta["packing_source"]` 已废弃**：

```jsonc
run_state.packing.source        // ∈ {"model", "dp_fallback"}   —— 只有两个来源
run_state.packing.repairs_used  // int  —— "repair" 是尝试次数，不是来源
run_state.packing.reason        // str  —— 兜底时必填：红在哪道门、哪一刀、repairs 用了几轮
```

| 处 | 落点 | 现成形态可参考 |
|---|---|---|
| ① run_state | **`end/render_loop.py:381-389 empty_state()` 加顶层 `"packing": {}`**；写用 `save_run_state`（`:467-480`） | `paused_by`（`:386`，写入点 `:783/:1456`）的"顶层标量 + 谁弄的"习惯；`load_run_state:438-441` 是 `empty_state(); state.update(data)`，未知键天然保留，加键不破坏读 |
| ② 看板 / 交付页 | `progress.pipeline` 镜像 `packing.source`（门侧 `end/stage_gates.py:195-205 gate_result` 的 pipeline dict），文案「本段由兜底算法划分，建议复核」 | 同文件已在用 `pipeline["repairs"]/machine_repairs/noop_skips/slot_fills`（`end/stage_runner.py:1358-1365` 注释） |
| ③ 回传 Pro 契约 | 单元映射链路带上该字段：`end/http_transport.py:631-648`（`unit_index` → `_feed_units` → `assemble_steps` → `step_id`）与 `end/feed_package.py:311-334 units[]`；schema 同步 `docs/schema/feed-package.schema.json` 的 `$defs.unit`（顶层 `additionalProperties:false`，不改 `$defs` 校验直接拒） | `feed_package.py:222 "actionContinuous"` 同层布尔/枚举字段 |
| （建议第 ④ 处） | `Agents/workers/feed/debug.py:360 record["apply_packing_plan"]` 已存计划快照；`meta["fold_source"]`（`plan.py:940/:947`）**保持只记折叠路径**，来源另记 | `tests/test_feed_debug_log.py:356-357` 已经在断这个 dict |

**注意 submit_leases 形态的真实存储**：`end/shot_contract.py:200-205 _video_leases` 读的是
**reviews 侧车**（`end/script_review.py:163 load_reviews` / `:176 save_reviews`），不是 `run_state.json`；
键形态是 `"%s:%s" % (kind, step_id)`（`script_review.py:1172-1173`），值是含
`source_hash`/`payload_hash` 的可校验租约（`:1160-1168`）。
packing 记录是**一次性事实**而非可复用租约，所以放 run_state 顶层；若坚持同构，
则应放 reviews 侧车并照抄 `kind:step_id` + `source_hash` 的可重放校验（避免"留痕指向的稿已不是当轮稿"）。

### 7.3 `pack_target` 与 `tail_seconds`：都是派生量，不是 pack 字段

`limits.pack_target` 这个数据键**已从 `config/route_packs.json` 删除**（`_comment` 第 12 条），
`lint()` 见到即红。两个量的定案公式：

```
pack_target  = packing.target_override ?? min(total_seconds, unit_max)

tail_seconds = None                                   若 min_units ∈ {None, 1}
             = unit_max                               若 total_seconds % unit_max == 0（尾段是满段）
             = total_seconds − unit_max × (min_units − 1)   否则
```

| 实例 | unit_max | total | min_units | tail_seconds |
|---|---|---|---|---|
| `happywan-45` | 45 | 60 | 2 | **15** |
| `happywan-45` | 45 | 90 | 2 | **45**（整除 → 尾段是满段） |
| `wan3-30` | 30 | 95 | 4 | **5**（尾段碎，该重排切点） |
| `wan3-30` | 30 | 300 | 10 | **30** |

**两个必须避开的错式**：`total − unit_max`（`wan3-30@300` 会算出 **270**）；
以及任何把乘数写成 `min_units` 而不是 `min_units − 1` 的变体（会算出 **0**）。
派生层要接手的正是 `end/render/prompts.py:385-391` 里那两个裸常数 30/15
（`{"tail_seconds": min(15, 30 - seconds)}`）；`seam_gate` 同算
（`min_units ≥ 2 → "multi"`，否则 `"none"`，现网同算出处 `locks.py:257-262 seam_needed`）。
> 留档冲突：`docs/route-pack-skill-schema.md:401` 仍印着订正前的 `total_seconds − pack_target × (min_units − 1)`，
> 需 lead 自行改成上式（本文不改那个文件）。

### 7.4 命名与残留检查（本文自查）

`grep -n "packing_source" docs/p2-packing-migration.md` 只应命中**否定式提及**
（§2-B10、§5.3、§7.2 写的是"不新增 / 保持只记折叠路径 / 已废弃"）；
`grep -n "不可切"` 只应命中 §4.1「两处明确不作门」与 §9 R1 的撤销说明。
`clamp` 只允许出现在两种语境：**描述现网行为**（§3-S1 的 `_clamp_duration`、
§6.2 里 `test_clip_limit.py:181` 把这个钳位钉成了期望行为）与**声明它不是合法兜底**（§4.4、PR-5）。
枚举口径：`packing.fallback ∈ {dp, none}`、`packing.decider ∈ {model, dp}`、
`packing.escalate_to ∈ {storyboard, none}`、`packing.max_repair` 必须是 `{fast, refine}` 字典
（写成标量就是给 Basic 纸面预算，lint 判红）。

---

## 8 PR 序列（每步可单独回归）

| PR | 一句话目标 | 涉及文件 | 回归口径 |
|---|---|---|---|
| **PR-1** 派生层接线（只读，**不放开路线**） | `pack_limit`/`clip_limit` 改由 `limits.unit_seconds` + `derive_pack_facts(pack_id, total_seconds)` 取数，删除 `min(DEFAULT_PACK_LIMIT, …)` 硬顶；取不到卡 fail-closed。**本 PR 内现网仍只有 `wan3-30`/`seedance-prompts` 生效，数值仍是 30 → 行为等价**；`happywan-45` 不许在此步放开 | `locks.py:232-254`、新 `end/pack_facts.py`（薄封装）、`pack_resolver.py`（仓库根）（只调用，新增 `derive_pack_facts` 的生产读者）、`config/route_packs.json`（只读） | `test_pack_resolver.py`、`test_route_packs.py`、`test_clip_limit.py:21-34`（**全绿**才算等价切换）、新增 `happywan-45==45` 的**派生层**单测（不进生产路径）、`scripts/run_tests.sh --only backend` |
| **PR-2** 四道门 + 解析器 + G3 落账（新代码，默认不挂） | 新建 `end/packing_gate.py`（`parse_cut_plan` 出 `cuts+seams`、G1–G4、`evaluate_packing`），登记 Failure/subcode，把 `seams` 写进 `feed_units[].d_lock` | 新 `end/packing_gate.py`、新 `tests/test_packing_gate.py`、`extensibility.py:36-50/:98-103/:116-123`、`seam_ledger.py:855-868/:1214` | 只有新测试；老测试全绿即证明"没接线" |
| **PR-3** 机检挂载（只判不写 + 四门并列先跑） | `_prepare_h3_feed` 去回写；`check_feed_draft`/`check_stage('feed')` 先跑四门；删 A6 的 DP 建议文案 | `end/gates.py:129-144`、`Agents/checks.py:118-188`、`end/stage_gates.py:452-491`、`end/stages/feed_format.py:625-694`（:656-668）、`:293-390`（摘 A4/A5） | `test_stage_loops.py:307-320`、`test_feed_packing_plan.py`、`test_feed_debug_log.py`、`docs/reviews/real-feed-dialogue-2026-11-28.md` 同款真实流程 `scripts/real_flow_check.py --real` 止于 feed |
| **PR-4** ⚠️ **不可回退点** — 裁决权切换 | 模型出切点+承接手段、`adjudicate_packing` 落定、DP 降为 `packing.fallback="dp"`、`run_state.packing.{source,repairs_used,reason}` 三处留痕、L4 `escalate_to="storyboard"` | `plan.py:144-201/:900-947`、`skeleton.py:106-168/:324-421`、`loop.py:60-172`、`critic.py:116/:125`、新 `Agents/workers/feed/cuts.py`、`end/feed_package.py:165-189/:311-334`、`end/http_transport.py:631-648`、`docs/schema/feed-package.schema.json`、`end/render_loop.py:381-389` | 逐条：单元数 == `len(cuts)`；`Σ` == 声明；每个切点带 `d_lock` 且过 G3；回传 `unit_index` 与 `feed.md` 段号一致；`packing.source` 三处齐；旧 DP 断言全部迁到兜底用例。**这一步之后，历史项目的单元数、clip `step_id`、已回传 manifest 全部按模型划分固化**（`render_loop.py:2807` 的落盘路径与 `docs/pro-result-return.md:15` 的 `unit_index` 都按序号定位），退回 DP 会让"已生成 clip ↔ 单元"错位，只能按项目前滚，不能整体 revert |
| **PR-5** 静默降级收尾（可拆 5a/5b） | 5a：S1 去 clamp、S4 参考图条数报错化、S6–S9 交付面报错；5b：S3 **保留拆镜行为**、命中即写 `packing.reason`，并把"该场装不下"路由到 L4 | `end/workflow_from_spec.py:21-35`（S1）、`seam_ledger.py:283-323`、`feed_package.py:170-188`、`plan.py:664-693`、`Agents/workers/storyboard_skeleton.py:97-127/:160` | 5a：`test_seam_ledger.py`、`test_feed_package.py`、`test_feed_unit_dialogue.py`；5b：`test_storyboard_skeleton.py:464/:484/:499`（**行为不变**，只加"写了 reason"）、`test_duration_choices.py`、`test_seam_choices.py` |
| **PR-6** 文案与测试同步 = **放开路线的准入门** | 清 §6.2 的 **17 条断言** + 4 处写死 30 的 prose + `stale_number` 124 条；摘 A注 re-export、修审查 skill 字符串、清"不要自己发明切点" | `end/stage_runner.py:108-159`、`critic.py`、`loop.py:141`、`skeleton.py:343/:372`、`plan.py:125/:156-157`、`end/stage_runner.py:1392-1395/:1414`、`AI/skills/registry.py:436-451`、`Agents/workers/seam.py:62`、`AI/skills/manju-laoli-skill/short-drama-director/references/wan-adapter.md:35`、`docs/continuity-policy.md`、`docs/gate-policy.md` | `test_stage_split_facade.py:45-60`、`test_critic_skill.py:116/:120`、`grep -rn "不要自己发明切点"` 归零、`grep -rn "不超过 30"` 只剩按卡渲染处。**PR-6 未完成前不许放开 `happywan-45`（P3）**——`wan-adapter.md:35`「万相单段时长 2–30 秒」是 45s 路线唯一壳本体来源，删净之前 45s 不许上 |

**三条不可调换的依赖**（与 `docs/route-pack-skill-schema.md` §10 一致）：
① 先让挂载等价（PR-1）再动判据（PR-2/3），否则出问题无法归因；
② **能力卡注入（PR-1 + PR-6 的卡侧）先于裁决权移交（PR-4）**——模型拿不到
"单段上下限 / 至少几段 / 尾段几秒 / 哪些承接手段合法"这四件事实，就只能得到三轮无意义返修；
③ **PR-6 先于放开路线（P3）**，不能反过来靠集体翻红发现漏改。

**回退性排序**：PR-1 / PR-2 / PR-3 / PR-5 / PR-6 各自可单独 revert（PR-1 的 `min()` 硬顶删除是事实修正，
revert 会把"45 被压成 30"的错误顶回来）。**PR-4 是唯一不可回退点**。PR-4 自带 per-project 开关
（`packing.decider` 走 `locks.json`，模型改不了锁：`locks.py:222-224 absorb_model_output`），
把"回退"降级为"新项目不启用 + 旧项目按 `run_state.packing` 记录前滚"。

---

## 9 风险与未决

| # | 风险 | 证据 | 处置建议 |
|---|---|---|---|
| ~~R1~~ **已定案（本轮撤销）** | 原「G2 切点禁区」——「`① 末帧定格承接` 处不可切」**是错的，已从本文删除**。撤销理由（死锁反例，正是它证明不能当禁区写）：40 秒的一场连续戏，路线 `unit_max = 30`。G1 要求至少两段 → 必须在这场戏内部下刀；而这场戏内部**唯一**的合法边界就是被拆开的那个连续动作处（`action_continuous`）。把它列为禁区 → **G1 ∧ G3 无可行划分** → L1 恒红、L2 恒耗尽、L3 的 DP 不看 `d_lock` 也交不回带承接手段的账 → 恒 L4。字面实现即死锁：一条 40 秒的单场戏永远出不来片 | 打标处 `Agents/workers/storyboard_skeleton.py:123`（`child["action_continuous"] = True`）；审批处 `end/seam_ledger.py:395`（`needs_first_frame` 正读它返回 `True`）；三情形原文 `Agents/workers/seam.py:62`；`SEAM_OPTIONS` 在 `locks.py:27`；`gate_policy.py:419` 的 `"seam":"① 末帧定格承接"` 是**立项级默认答复**，不是每缝类型 | 新 G3 反过来**承认**它：切在连续动作处 + 声明 `①` 是正解（§4.1）。真无处可切的（不可断的一镜）才走 L4 退回 P3，而不是把封装稿打回重写 |
| **R2** | **模型声明的承接手段若不落账，G3 就是装饰**。`d_lock`/`scene_relation`/`first_frame_source` 历史上是 seam 阶段（封装**之后**）才写的（`seam_ledger.py:1214 row["seam_d_lock"]`）。G3 在封装期能判（`caps.continuity` + `caps.frames_vs_reference_mutex` 数据齐备），但判完的 `seams` 必须落到 `feed_units[].d_lock`，否则衔接环（`stage_runner.py:2146-2176`）与出片（`units_for_submit`）读到的仍是 seam 模型另猜的一版 | `SEAM_SLOT_KEYS:855-868` 已含 `d_lock`；`_lock():211-230` 已能 `①`→`"1"`；`fold_seam_entries:961-993` 会覆写 `d_lock` | PR-2 就把落账接通（§5.3 最后一行），并在 PR-4 的回归里加断言：**封装期声明的 `d_lock` 必须原样出现在 `spec.feed_units` 与 seam 台账里**，被 seam 模型改写的情况要显式记录而不是静默覆盖 |
| **R3** | **两条 DP 路径的行源不同**，迁移后模型给的"镜头 1-7"会与骨架 id 错位。`packing_groups` 用 `shot_duration_list(state)`（`common.py:204`），而 `packing_shot_skeleton` 用 `_packing_shot_rows`（`skeleton.py:106-140`，canvas 优先 / 回落分镜标题 id / 补 `S%02d`）；`_shot_slices`（`seam_ledger.py:599-633`）又是第三个源且**不传 locks**，Seedance 2.0（15s）下必然错组 | 上述三处 | PR-4 前必须先合并成**一个** `packing_rows(state)`，并让所有下游只认 `shot_index`（1..N）不认 id；`seam_ledger.py:622` 补传 locks |
| **R4** | **`REPAIR_LIMIT=3` 在 Basic 是纸面数字**：代码允许 3 次，但快出闸门只发得出 1 次返修 | `end/stage_runner.py:1352`（`REPAIR_LIMIT=3`，注释 `:1353` 明写 fast/refine 共用、不读 `project.mode`；上限判定 `:2946-2950`）vs `config/gate_policy.json` 的 `fast-stage-revise.budget.model=1` → 超了落 `fast-stage-error` | 已定案：契约写成 `packing.max_repair={fast:1, refine:3}`（§7.1），**不是**去提 `fast-stage-revise` 的预算。提预算属于另一件事，若要提须单独一个 commit 便于回退 |
| **R5** | **`shot_skeleton_failures` 会用旧骨架否决新裁决**。它拿 `packing_shot_skeleton`（B2）逐镜比 `At`/`分镜N（起-止）`，且 `:343` 直接写"不要自己另分组，不要自己发明切点" | `skeleton.py:341-345`、`:370-374`、`loop.py:141-148`、`plan.py:125` | 必须与 B2 同一 PR 改数据源 + 同步删文案；否则四门放行、镜号锁打回，死循环烧到 paused |
| **R6** | **`_prepare_h3_feed` 停止回写会让存量项目变红**。历史上靠门内重写（拆刀、去 Shot1 时钟、重编号）而通过的 `feed.md`，改只判不写后会 FAIL | `end/gates.py:141-143` | PR-3 单独上线，用 `scripts/real_flow_check.py --real` 对活项目跑一遍并数 FAIL 增量；增量非零就保留一次性迁移脚本而不是长期双写 |
| **R7** | **B3 盲区**：新增 3–12 次调用不进 `model_calls_total`，项目成本上升但看板的 60 上限不动，"看着没超其实更贵" | `end/gate_policy.py:7-9`、`:704-711`（`+= 1` 在 :711） | 二选一、不许含糊（§7.1）：① 派发处显式纳入计数；② 承认 B3 感知不到并用 `max_repair` 单独设界。留痕第 ④ 处记 `packing.repairs_used`。**L3 的 DP 旁路两种口径下都不计** |
| **R8** | **S5 一旦生效，45s 会立刻进入分组**，全仓按 30 写死的断言与提示词文案集体翻红 | `config/route_packs.json:179`（`happywan-45.limits.unit_seconds=[2,45]`）vs `locks.py:254`；`plan.py:123-126`、`:156-158` 硬写"30" | 已拆成 **PR-1 只改读源、不放开路线** + **PR-6 文案与 17 条断言同步**；`stale_number` 124 条清零是放开 `happywan-45` 的准入门 |
| **R9** | **`packing_membership` 疑似死代码**（唯一引用是测试） | `board_shots.py:727-757`、`grep` 无生产调用方 | 先确认看板是否真显示单元归属；不显示就删，别为它写迁移 |
| **R10** ⚠️新 | **`caps` 数据与现网机检口径冲突**：`caps.frames_vs_reference_mutex` 只有 `happywan-45=true`（`wan3-30`/`minih3-15`/`seedance-prompts` 均 `false`），但代码对**所有**路线硬施互斥——`seam_ledger.py:1086-1088`「首帧不能再带参考图」无路线分支、`_first_frame():336-344` 直接 `images: []`、`write_unit_fields:1216-1220` 非 reference 就清空 `images`。同理 `caps.continuity.extend` 有四值（`protocol_extend`/`tail_hint`/`none`），而 `seam_ledger.py:1083`「视频延长只能配 ①」也无分支 | `config/route_packs.json` 各包 `caps`；上述四处代码 | **G3 不许照 caps 判**，否则比现网松、会放过现网 FAIL 的账。二选一：(a) 本轮把 G3 判据实现为"与现网机检同严"，`mutex=false` 的路线**照样**禁首帧带参考图，并把 caps 该位改 true 或删该位；(b) 先按 caps 放、同步改上述四处机检。**建议 (a)**，并把冲突记进 `docs/route-pack-skill-schema.md`（本文不改那个文件） |
| **R11** ⚠️新 | **参考图条数的"卡值"接不得**：`limits.ref.image` 在 happywan-45 是 **50**、其余包是 9，而 `reference_id_cap()` 恒等于 `min(MAX_SHOT_REFERENCES=8, H3_MAX_REFERENCE_IMAGES=9)=8`（`workflow_from_spec.py:13`、`seam_ledger.py:22/:294-298`）。S4 若按"改读卡"来实现，放开 45s 路线那天提交上限会从 8 跳到 50 | 上述五处 | S4 的第一步只做**报错化**（不砍尾、不静默），读不读卡与它无关；`ref_image_max` 接 `limits.ref.image` 是独立决定，需平台侧确认提交上限，**不要塞进 P2 迁移** |
| **未决** | ① G1 的 `unit_min` 取 2（`limits.unit_seconds[0]`）还是 4（现行 `feed_format.py:484`/`_declared_h3_duration:393-402`/`workflow_from_spec.py:11`）——S7；② `pack_target` 与 `packing_target` 两个键名在数据注释里并存（`route_packs.json:18/:181`），定一个；③ DP 旁路的**产物是否落盘**（落盘则 `feed.md` 与模型稿分叉，需要第二份文件）；④ `derive_pack_facts` 的 `seam_gate="unknown"` 是否允许进能力卡正文（还是只在 `total` 缺失时内部用） | — | 建议在 PR-2 的评审里逐条定死，不要留到 PR-4 |

---

## 10 修订记录（本轮 lead 定案的落点）

| 定案 | 落点 |
|---|---|
| 撤销「`① 末帧定格承接` 处不可切」；四道门改为 G1 时长窗 / G2 覆盖完整且顺序不变 / G3 接续手段合法 / G4 对白不跨单元截断 | §1 I3/I4/I4b、§4.1（判据表 + 两处明确不作门）、§9 R1（标注为已定案，保留死锁反例作证据） |
| 删除「单元内不得跨场景」这类约束 | §1 I4b、§4.1 不作门第 2 条 |
| L4 = escalate 回 P3 分镜（不是失败，是把问题退回正确的阶段）；只有连分镜都无法拆才 paused | §4.4 新增整节、§1 结论段、§3-S1/S3、§9 R4 |
| `REPAIR_LIMIT=3` 在 fast 也会被读（`stage_runner.py:1352`，注释 `:1353`）；准确表述为"代码允许 3、快出闸门只发得出 1"；契约按端分档 `packing.max_repair={fast:1,refine:3}`，`minih3-15={0,0}` | §7.1 全节重写、§9 R4 |
| B3 计数落点写准在 `end/gate_policy.py:704-711`（`+= 1` 在 :711）；保留"34 条里 27 条带 `budget.model`，合计 72 > 60" | §7.1、§9 R7 |
| 留痕字段统一为 `run_state.packing.{source,repairs_used,reason}`，`source ∈ {model, dp_fallback}`；**废弃 `meta["packing_source"]`** | §2-B10、§5.3、§6 表（`test_feed_debug_log` 行）、§7.2 |
| 能力卡数值一律来自 `derive_pack_facts(pack_id, total_seconds)`；`resolve_slots` 只转发派生值；数据里不许再存 `caps.seam_gate` / `limits.pack_target`；`total` 缺失返回保守值（`seam_gate="unknown"`）而不抛错 | §5.1 第 1 段、§3-S5、§6.1、§6 表（`test_pack_resolver` 行）、§9 未决④ |
| `pack_target = packing.target_override ?? min(total_seconds, unit_max)`；`tail_seconds` 用三分支公式（附 4 例），并点名两个错式 | §7.3 新增 |
| 「文案与测试同步（17 条断言 + 4 处 prose + `stale_number` 124 条）」是放开 `happywan-45` 的准入门，排在路线放开之前 | §6.2 新增、§8 PR-1/PR-6 拆分与三条依赖 |
