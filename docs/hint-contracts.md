# 提示词契约（hint contracts）

机制地基：仓库根 `hint_contracts.py`（HEAD `59320ac` 提交）。
本轮迁移：剧本 / 分镜层 6 条，闭环测试在 `tests/test_hint_contracts_script.py`。

## 1. 机制是什么

提示词在「检测层判不了」的地方替模型做决定——而过去**没有任何一处检查那个决定**。
踩过三种坑，每种都让模型白跑一轮甚至反复振荡（每轮计费）：

| 形态 | 实例 | 后果 |
|---|---|---|
| 指向**不存在**的字段 | 「就写进钩子栏」（分镜格式里没有钩子栏） | 模型找不到栏，下一轮同样 FAIL |
| 指向**有害**的动作 | 「把字段名写进出场名单」 | 语义审查报幽灵角色 → 删掉又撞回机检 → 振荡 |
| 指向**错误**的动作 | 「Segment N 须为 ## EP001-SC01｜…」 | 把垃圾标题改写成真场次，凭空多出 4 场（实测 707bdc4cf185） |

每条会改变模型行为的提示词，在**发出点**登记一份 `HintContract`：

- `id`：稳定标识（`<层>.<判据>`）；
- `where`：`文件:函数`——正文位置；
- `promises`：承诺的出路里**可机检的标记**（字段名 / 格式 / 动作关键词）；
- `forbids`：明令禁止的动作；
- `note`：为什么这么写 / 踩过什么坑。

同 id 重复登记直接报错（重复意味着有人改了没同步）。

## 2. 三条性质怎么验

每条契约配一组 `assert_hint_loop(hint_id, failing, fixed, gate)`：

1. **存在**——`promises`/`forbids` 的标记必须真的出现在发出的提示词正文里
   （`ContractRegistryTest` 逐条渲染正文比对）；承诺的出路必须真的存在
   （`【字段名】` 行真的被解析器跳过；锁定格式真的被 `_CONFORMING_HEADING` 接受；
   「回 P2 补资产」补来的 id 写进资产栏真的全绿）。
2. **正确**——`failing` 必须是**真实形状**（优先实测项目原文），且必须被 gate 拒；
   `fixed` 是照提示词改完的文本，必须通过。
3. **安全**——`fixed` 必须通过 gate 的**全部**检查，不是只过原来抱怨的那一道。
   只断言「原来那条 FAIL 消失」会漏掉振荡。

gate 由调用方归一成 `text -> (passed, detail)`，跑该层全部门：

- **剧本层** = `check_script_draft`（无图声称 / 虚构上传 / 骨架失败，含说话人体检）
  + `check_hook` + 幽灵候选代理（见 §5 边界①）。
- **分镜层** = `check_storyboard_draft`（project_shots / 镜号一致性 / hold /
  结构说话人 / 分镜骨架）。

`failing` 样例来源（全部盘上可查）：

| 契约 | failing 真实形状 | fixed |
|---|---|---|
| `script.onscreen_speaker_absent` | 073527ea50a0 剧本（无「对白：」栏）+ 逐字取自 707bdc4cf185 的未登记字段行「段尾接续策略：…」 | ① 改「【段尾接续策略】」；② 真台词写进出场（e2dd8f5027f8 卡死稿形态）；③ 改「女主（O.S.）」 |
| `script.offscreen_unregistered` | 具名画外音未登记（V5 卡死稿形态），**strict 门**下 | 登记进出场（真实形状②）；或「露脸」路：出场 + 动作行 |
| `script.scene_heading_nonconforming` | 707bdc4cf185 原文（尾部 4 个 Segment N；先把 SC02 的 46s 补成 45s 以孤立标题问题） | **删掉** Segment 标题及名下残留（不是改写成场次） |
| `script.first_write_heading_format` | 真实已确认稿改成时钟时段 / Segment 标题（提示词明令禁止的两种形态） | 锁定格式原文 |
| `script.scene_cast_required` | 真实已确认稿删一行「出场：」 | 补回原文 |
| `storyboard.asset_empty_with_picture` | abc123abc123 原文（空图册，spec.storyboard_hold 在案）；3ff5a307a2c2 原文 S03 资产栏清空（模拟该项目在 S07 上真实做过的「对不上就留空」） | ① P2 补资产后写上 id；② 这一镜演的就是图册素材，挂回对应 id（原文） |

第 3 条另有两钉：**删掉之后「场次时段合计」门不误伤**——707bdc4cf185 的
SC01 `0s-45s` + SC02 `46s-60s` 丢 1 秒（59≠60）是**真问题**，只删标题后它必须仍在；
以及**旧文案的错误修法走不通**——把 4 个垃圾标题改写成真场次会凭空多出 4 场，
时长合计门立刻拦住。

## 3. 为什么契约只记元数据、不搬正文

45+ 条提示词散在 `end/packing_gate.py`、`end/board_shots.py`、
`Agents/workers/script_skeleton.py` 等处。搬进一个中心文件会：

- **破坏局部性**——改判据的人看不到它发出的提示词，改提示词的人看不到判据；
- **让提示词和发出它的判据分家**——两边各改各的，口径漂移（F1 对撞的根因之一
  就是「同一份清单手抄两遍」）。

所以正文留在原地，契约只登记「它承诺了什么 / 禁止了什么 / 闭环在哪」。
登记放在模块级（import 时一次），`where` 指回发出函数。

## 4. 根级导入纪律

`hint_contracts.py` 在仓库根。按 `from hint_contracts import ...` 导入：
`tests/import_edges.py` 只拦**目标 head 属于 end/Agents/AI** 的跨层边，
根级模块这样导入**不产生新边**（与 `extensibility.py` / `locks.py` 同理）。
**不要**把它挪进 `end/`，也不要写 `from end.hint_contracts import ...`。
本轮 `tests/test_import_contract.py` 验证通过（无新增边）。

## 5. 机制够不着的地方（如实记）

1. **语义审查是模型调用**，离线闭环用它的机检事实底座 `cast_speaker_facts`
   做代理：`unmentioned_cast` 相对 failing 基线**不得新增**（用「不得新增」而非
   「必须为空」，因为实测稿的道具名本来就可能未被正文点到——审查口径里道具不算幽灵）。
   但代理判不了「这一行到底是不是台词」：把字段名写进出场名单，机检**恰好能过**
   （字段行本身在正文里「提到」了那个名字）。闭环改用说话人事实钉住振荡机制——
   错误修法喂给解析器一个假角色（`onscreen` 里出现字段名），正确修法从源头消掉它；
   真正的幽灵裁决仍属审查模型。
2. **机检判不了语义匹配**：给输电塔镜头挂一个对照表里不相关的 id（图1 驼队），
   机检放行。「不要为了过机检随便挂一个资产」只能靠文案禁令 + 语义审查兜底。
   测试把这条边界钉成显式断言，而不是假装它被修好了。
3. **gate 依赖 state**：分镜骨架门需要剧本 + 时长锁。3ff5a307a2c2 的旧格式剧本
   抽不出场次骨架（与本提示词无关的既有失败），该路闭环的 state 不带剧本/时长锁，
   让其余全部门真跑；骨架门由它自己的测试套件覆盖。
4. **标记在场 ≠ 措辞正确**：promises/forbids 是关键词比对，换一种说法可能保留标记
   却改变含义。行为由闭环钉，措辞漂移靠登记报错 + review。
5. **不可机检的承诺没有闭环**：「不要虚构出场姓名」「不要在骨架外另起一篇完整剧本」
   这类语义约束，本轮只登记 forbids 或列入未迁清单，不造假闭环。
6. **gate 归一靠自觉**：`assert_hint_loop` 不检查 gate 是否真跑了全部门；
   偷懒只跑抱怨的那一道，闭环会静默变弱。约定靠 review 维持。

## 6. 本轮顺手修的解析器缺口（l3-format-2 实测）

`**【音效】**：雨声`（加粗包住【】再带冒号）曾被读成说话人「【音效】」——
行首不是【，`startswith` 跳不掉它。修法：`_scene_speaker_entries` 剥完加粗后
再看一次 `label.startswith("【")`。裸【音效】、【字段名】逃生口行为不变；
`**【新字段名】**：内容` 变体也走通了。回归钉在 `BoldBracketAnnotationTest`。
另按裁决：**钩子保持裸写**（`钩子：` 是被 `check_hook` 消费的结构字段，
L1 注册表已保证它不是说话人；加【】会 FAIL），本轮未改。

## 7. 还没迁的提示词清单（如实列）

**本轮已迁（6 条）**：见 §2 表格。

**`Agents/workers/script_skeleton.py`（本文件，未迁）**：
- `format_script_skeleton`：「不要在骨架外另起一篇完整剧本」「不要虚构一场列表再把它
  当成锁定项」「不要虚构出场姓名」「不要由程序代写姓名」——语义约束，机检够不着（§5⑤）；
- `struct_note` / `slot_contract_brief`：槽位归属措辞（「出场 是填写槽」「锁定槽只读」）——
  锁槽改写有 `script_skeleton_failures` 的锁门兜着，但提示词本身未登记契约；
  `slot_contract_brief` 的消费接线在 `Agents/worker.py` / `Agents/workers/script.py` /
  `end/stage_runner.py`（他人文件）；
- `scene_speaker_cast_issues` 出声提示词的第三子出路「改成本场已在场的角色」——
  未单独配闭环（两条主出路已覆盖）。

**`storyboard_contract.py`（本文件，未迁）**：
- `asset_field_rules`：「只写对照表完整 id / 不要按类别重编号 / 不要靠名称猜 id /
  不要发明对照表以外的 id / 带后缀 id 原样写 / 对不上对照表时留空」——最后一条是
  3ff5a307a2c2 矛盾的简报侧半边：无画面镜头已豁免，但**有画面**镜头「留空」仍会被拦
  （现在文案指了 P2 / 改写两条真路，不再是死结，但简报措辞本身未迁）；
- `storyboard_instruction`：「不要写 previs / 段、格、六问、九宫格 / 时长必须整数秒不要区间 /
  另写 shots 必须一致」——`shots_conflict` 等门存在，提示词未登记；
- `locked_asset_catalog`：「对照：空。资产字段留空，不要编造 id」——空图册时与
  「有画面缺资产」门的口径衔接未配闭环（abc123abc123 正是这个形状）。

**他人文件（只读，本轮不碰；由并行任务 / 后续迁移）**：
- `end/packing_gate.py`（约 30 处 `fix_hint`：单元号连续 / 首段起镜 / 末段止镜 / 首尾相接…）；
- `end/board_shots.py`（7 处）、`end/gates.py`（6 处）、`end/hook.py`（5 处，
  含「写 SC01 并加 钩子： 字段」——钩子裸写口径见 §6）、`end/stages/feed_format.py`（3 处）、
  `end/seam_ledger.py`（2 处）、`extensibility.py`（4 处）；
- `Agents/workers/script.py`、`Agents/workers/storyboard.py`（L3 简报那路在改）。

---

## 8. 待修问题提示词清单（lead 裁决：记下，下次一起修）

契约机制上线后立刻揪出 4 条**本身有问题**的提示词（hint-packing-2 钉住、未伪造闭环）。
处置如下，**#2 / #4 留待下次一起修；#3 已修**（实测 4b7d1f1bc667 逼出来的，见下表）：

| # | 契约 id | 问题 | 处置 |
|---|---|---|---|
| 1 | `packing.parse.seam_glyph` | **不可达**：`_SEAM_HEAD`/`_SEAM_LINE` 正则只收①②③④，非法 glyph 静默落「缺承接」，`_set_seam`「不在四项里」分支永不触发 | **已删**（死分支+契约+测试改行为回归）。程序化路径的非法 code 检查在 `evaluate_packing`(G3)，真实可达，保留 |
| 2 | `packing.g1.unit_under_min` | **有害**：文案「并进相邻单元」在合计>unit_max 时撞 over_cap 振荡 | **待修**：改文案为「重平衡切点」。测试已钉安全修法(13+22)与振荡本身，改文案即可止住烧钱振荡 |
| 3 | `board.numbering.divergence` | **错侧**：R2 读的是 `media` 数组的位置账（`slots=ledger.get(cls)`），不是稿面文字；fix_hint 让「改写引用行行序」（改散文）很可能清不掉 R2 | **已修**（实测 4b7d1f1bc667）。查清后是**两个叠加 bug**：① R1/R2 把参考清单的**图册号**当位置号——非连续选取（图1-6+图11）图册号≠位置号是必然，被误判分叉/越界，模型改编号会 `url_for` 取错图，改无可改；② `feed_media_ledgers` 按索引把封装单元映到**分镜镜头**（11 镜头对 2 单元），单元2/2 拿到单元1/2 的 media。修：**R1 改成员判定**（引用的图册资产在不在 media：图11 挂着=合法、图10 没挂=报，用 `_asset_class_number` 从 slot 提取图册号，不再用"号>个数"）；**R2 只判「清单顺序≠media顺序」**（真重排）；`feed_media_ledgers` 优先用每单元 `feed_units[index].images`。**不需要交付侧转编号**：参考图整组作 media 发出，正文用名字，图册号只是标签。⚠️ 中途走过弯路：先试"R1 只查正文号"，放走了真"图10 没挂"案例（`test_gate_consume` 红），改成员判定才对 |
| 4 | `feed.format.single_shot_over_cap` | **跨层振荡**：拆镜后不重划单元会撞 declared_over_cap | **待修**：文案补「拆完要把这些镜头重划成多个≤上限的单元」。测试已钉「拆+重划」 |
| 5 | `board.numbering.truncated` | **误归因**（wan3 循环审计发现，本次未撞到）：`truncated = len(slots)>=limit`（board_shots.py:~1008）在单元满配额时，把「图册里有、P3 没挂」误说成「被配额截断」，同码 EXT-PACK-05 但修法相反 | **待修**：截断证据改用「该单元声明清单长度 > media 长度」，而非「slots 数≥配额」。低配额路线(wan3=8)更易撞 |
| 6 | `board.numbering.divergence` 陈旧账 | **陈旧账拦人**（wan3 循环审计）：R2「分叉」类账不点名编号，`_book_entry_is_stale` 判不出过期；①修好后不再新产生，但历史陈旧账仍可能拦 | **待修**：让 R2 账也带可判过期的指纹，或①修复后清一次历史陈旧账 |

### 双 pack 真实循环打通（2026-12-11，Agents Team）
brief《绿肥红瘦·半生漱玉》60s，分别跑 happywan-45 / wan3-30 到 prompts_ready（出图出片前），全程无 FAIL：
- **happywan-45**（311503b0de1c）：feed 2 单元 45s+15s，参考图 11 张（≤20 配额），repairs=0。
- **wan3-30**（739ed8866cbc）：feed 2 单元各 30s，参考图 7+5 张（≤8 配额），repairs=0，check_feed/check_seam_ledger/check_stage(feed/seam) 全过。
关键修复：① `apply_feed_binding` 在 feed_units 落盘前对账→按索引拿错图误报分叉（`submitted_media_ledgers` 按覆盖面 capped=False）；② `strip_hook_dialogue` 补无引号「钩子：类型：抓点」（EXT-HOOK-02）；③ 剧本坏标题不再当锁回写；④ 路线身份 locks 透传（否则按默认包 8张/30s 判）。
⚠️ 测试隔离缺口：PG 模式下后端测试读真实共享 DB，真实跑的项目会污染 resume 类测试（需 conftest 隔离）。

### #3 的概念备忘（为什么「重排素材」有意义）
厂商只认**位置**不认我们贴的编号：发送数组第 k 张 = 厂商的 图k。若剧本写「图3 是剑」
而剑实际在第 1 位，厂商会拿第 3 位的别的素材当「图3」→ 用错参考图。「重排」= 让两套账对齐：
要么把剑挪到第 3 位（重排 media），要么把剧本改叫它「图1」（改编号）。
哪张图是「图几」是**创作决定**，代码不自动重排（`audit_reference_numbering` 只记账不改顺序）。

### 下次动手顺序建议
1. **#2、#4**：纯文案修正，测试已证明正确行为，低风险，先做。
2. **#3 已修**：R1/R2 图册号 vs 位置号 + `feed_media_ledgers` 每单元 media 映射（见上表）。
   闭环钉在 `tests/test_s4_numbering.py::NonContiguousSelectionTest` 与
   `test_media_ledger_uses_feed_unit_images_when_units_ne_shots`。
3. 修完各自补/更新闭环，跑 `tests/test_hint_contracts_packing.py` + 全量。
