# 打包两口径与场次标题层级差（G1 门 strict vs 提交侧非 strict）

来源：案例 [5685c555d477 / d223f252c659](reviews/case-5685c555d477-route-identity-clamp-2026-12-16.md)
后续清单第 4 项（§10.2），机制修正见 §6.1，口径裁决见 §8.6。
本文档**只解释口径，不改判据**：两分支代码均按 lead 裁决保留。
行号为 2026-12-16 dev-server 快照，漂移时以函数名为准。

## 1. 一句话结论

- **G1 门（strict）**：单元下界 `max(路线 unit_min, 4)`——2–3 秒单元在**门阶段**判红
  `EXT-PACK-01` 返修，不让「装不满一发请求」的单元溜到渲染端被静默抬。
- **提交侧（非 strict，`report=None`）**：下界按**显式路线身份**回包 `unit_min`
  （happywan-45 → 2 秒，按稿面发），无身份/旧锁值保持 4 秒兼容下界；上界 `clip_limit`
  钳位保留，越窗由对账兜底拦下。
- 两分支**互斥**（同一次调用只走一条）、**不同阶段**、**不同目的**，不是同一处的两个矛盾判据。
- 场次标题：**机检认形状不认层级**（H1～H6 合规形状都认）；提示词/参考示例**推荐 `##`**
  不变；返修文案已对齐机检口径（不再把 `##` 写成硬性要求）。

## 2. 口径 A：G1 门（strict，判红返修）

| 项 | 内容 |
|---|---|
| 阶段 | 封装划分门（L1–L4 裁定）与一切传 `report=list` 的 strict 时长窗 |
| 目的 | 门绿就必须能原样渲染：消灭「门绿了但成片时长≠分镜」的静默改稿 |
| 下界 | `effective_unit_min = max(unit_min, RENDER_MIN_SECONDS=4)` |
| 上界 | 路线包 `unit_max` |
| 失败出口 | `Failure(owner, EXT-PACK-01)` → L2 返修简报；单镜超上限 → `owner=storyboard` → L4 |

代码位置：

- `end/packing_gate.py:58` `RENDER_MIN_SECONDS = 4`（一发请求最短，接口下限）。
- `end/packing_gate.py:713` `effective_unit_min()`：G1 下界 = `max(路线 unit_min, 4)`（lead 裁定）。
  为什么不能直接用厂商下界：三条包 `unit_seconds[0]=2` 是**接口能力**，而一发请求实际最短 4 秒
  （`end/workflow_from_spec.MIN_SECONDS=4`、`group_shot_durations(minimum=4)`）。若 G1 按 2 判绿，
  模型裁出一条 3 秒单元会通过闸门，却在渲染端被静默抬到 4 秒——又造出一处静默。
  厂商事实保持纯净（`limits.unit_seconds` 不改），有效下限放在消费侧。
- `end/packing_gate.py:727` `gate_unit_sums()`：每单元 Σ ∈ [有效下界, `unit_max`]；
  短于下界 → `owner=feed`、`EXT-PACK-01`（码表 `:37`），fix_hint「把这一单元并进相邻单元」；
  单镜自己超上限 → `owner=storyboard`（L4 数据来源，封装层无权默默拆镜）。
- strict 钳位同源：`end/workflow_from_spec.py:147` `_clamp_duration(report=list)`——
  窗来自 `_route_duration_window`（`:23`，下界 `max(unit_min, MIN_SECONDS)`），
  越窗**只报失败、原样返回、不改数**（`:177-179`、`:185-187`，失败形状 `_report_duration_failure` `:98`）。
  `min_seconds` 只换下界口径：单元跨度按包 `unit_min`，单镜按一发最短 `MIN_SECONDS`
  （消费点 `end/board_shots.py:1182-1184`、`end/intake.py:774-776`）。
- L3 DP 兜底同口径：`end/packing_gate.py:939` `dp_fallback_groups` 的 `low = max(unit_min, 4)`，
  且**必须显式传窗**——裸问 `clip_limit` 在身份丢失时落回默认包（案例 §4、§6.1）。

**2–3 秒单元在这条口径下的命运**：门阶段判红返修（并进相邻单元），不是放到提交侧再抬。

## 3. 口径 B：提交侧（非 strict，`report=None`，按稿面发）

| 项 | 内容 |
|---|---|
| 阶段 | 出片构图/提交链（门已跑完，没有环能返修）＋分镜落库、立项占位等接不住失败的路径 |
| 目的 | 路线明明允许的时长按稿面原样发，不再静默抬（本案 2→4 的真机制） |
| 下界 | 显式路线身份 → 该包 `unit_min`；无身份/旧锁值 → `MIN_SECONDS=4`（兼容面不动） |
| 上界 | `clip_limit(model, locks)` 钳位**保留**（越窗上界钳位不放开，见 §5） |
| 失败出口 | 无（这些路径接不住 `Failure`）→ 对账兜底（§5） |

代码位置：

- `end/workflow_from_spec.py:176`、`:184`：`report=None` 分支
  `max(_submit_min_seconds(model, locks), min(clip_limit, x))`。
- `end/workflow_from_spec.py:74` `_submit_min_seconds()`：下界回到包事实。
  案例 5685c555d477（route_pack=happywan-45，包窗 [2,45]）：分镜写 2 秒，旧口径
  `max(4, min(limit, x))` 一律抬到 4——路线明明允许 2 秒，提交链路自己把它抬成 4 秒
  （闸门报告那句「提交前被钳位，是我们自己减掉的」）。
- `end/workflow_from_spec.py:47` `_explicit_route_pack()`：只认**包表里登记的 pack id**
  （`route.pack` / `route` / `pack` / model 直给）；旧锁值（如 `h3`）不被 alias 翻译顺手放开，
  保持 4 秒兼容下界（`tests/test_p2_clamp.py`、`tests/test_p2_wire.py` 钉着）。
  包表读不到 → 回落 4 秒（显式降级，不猜数）。
- 机制修正（案例 §6.1）：本案 2→4 的真机制是**旧钳位分支的 legacy H3 4 秒下界**，
  不是「丢 locks → 45→30」——后者是另一事故（79e5e6284835）的机制；
  生产提交链 `render_loop.py:4762/:4990` 早已带 locks。`clip_limit("happywan-45")` 现 == 45
  （P3 pack_index 直认），无需 alias_of 登记。
- TODO（`end/workflow_from_spec.py:135-146`）：`board_shots` 非 strict 分支、`intake` 立项占位
  （保留 4s 占位）、`render_loop` 经 `collect_steps` 的出片构图期——这些路径接住失败之后，
  把 `report=None` 的旧钳位分支**整块删掉**。本次修复不动它们。

## 4. 两口径为什么互斥自洽

- 同一次 `_clamp_duration` 调用：`report` 是 list → strict（只报不改数）；`report=None` →
  旧钳位（下界按显式身份）。**一个调用点只走一条分支**，不存在同处两判。
- G1 门在**划分阶段**先把 2–3 秒单元判红返修；走到门的单元要么 ≥4 秒，要么回分镜/并单元。
  提交侧服务的是**门已跑完或根本没有门**的 legacy 路径：那里不再二次静默抬路线合法的短时长，
  身份丢失造成的钳位由对账兜底拦下（§5）。
- 裁决留痕：lead 2026-12-16（案例 §6.1 修复口径、§10.1 §1 PASS）——
  「G1 门下界仍 max(unit_min,4)；提交侧按稿面原样发不再静默抬」，**代码口径保留，不改动**。

## 5. 越窗上界钳位保留与对账兜底

**上界钳位为什么保留**：身份丢失/旧锁值时 `clip_limit` 落回默认包是另一事故的机制；
放开上界会让超窗稿被静默截断。修复只动**下界**（显式身份回包 `unit_min`），
上界判据不变（45 on wan3-30 → 30 的越窗钳位保留，`tests/test_case_route_identity.py` 钉着）。

**对账三道兜底**（钳位必须看得见，不许自我抹平）：

1. **稿面声明不钳位**：`feed_declared_seconds`（`end/workflow_from_spec.py:196`）只回答
   「稿子上写的是几秒」，读不到 → None（不编）；经 `collect_steps` 落进
   `planned_duration`（`:576`）——用钳后的 `duration` 自己比自己是看不出钳位的。
2. **提交前拦**：`guard_planned_vs_requested`（`end/render_loop.py:2324`，调用点 `:5148`）——
   用真 locks 重算 `_duration_from_feed` ≠ 本次请求值（超容差）→ `GenerationBlocked` 暂停。
   只拦「同一份单元因拿没拿到身份算出不同秒数」这一种签名；稿面本身超窗是四道门与
   `feed_duration_failures` 的职责，这里不越权。没有任何理由花一发 45 秒的钱去证明同一个不等式。
3. **下载后对账**：`end/render_loop.py:2560-2634`——请求 vs 落盘实测（±容差）；
   即使实测相符，`planned ≠ asked` 也独立判 `status=clamped / kind=local`
   「这一发成片对不上稿」，停在拼接之前并暂停出片。本案（案例 §3 闸门报告）即这道抓住 2→4。

## 6. 标题层级差：`##` 推荐 vs H1 合规

**机检认形状不认层级**（案例 §8 修复，`fix-h1-skeleton`）：

- `Agents/workers/script_skeleton.py:13` `_SCENE_HEAD = ^#{1,6}\s+`；
  `:33` `_CONFORMING_HEADING = ^#{1,6}\s+(EP\d+-SC\d+)\s*｜\s*.+?（起s - 止s）$`。
  H1～H6 的合规形状都认；「是不是场次」仍由场号/时间范围判，普通文章 H1 不被当场次。
  旧口径 `^#{2,6}` 抽不到 H1 场次 → 骨架抽空 → 分镜门误报「无法从剧本抽出场次骨架」（案例 §8.2）。

**提示词/参考示例推荐 `##`——保留为推荐，不改**：

- `AI/skills/manju-laoli-skill/sd-script-engine/references/formal-script.md:34`
  示例 `## EP001-SC01｜内·地点·夜（0s - 15s）`。
- `Agents/workers/script_skeleton.py:153` 首写骨架「场次标题必须用锁定格式：## …」。
  推荐≠强制：合规 H1 不被点名，restore 不强行改层级（`tests/test_case_h1_skeleton.py` 钉着）。

**返修文案对齐（本次改动，案例 §10.2 第 4 项）**：

- 旧文案（`script_skeleton.py:937`）「须为 ## EP001-SC01｜内·地点·日（0s - 15s）」
  把推荐层级写成硬性要求，与机检口径对撞（§8.6 层级差）。
- 新文案：「场次标题不是锁定格式：%s。须为合规形状（机检认形状不认层级，## 或 # 均可，推荐 ##）：
  ## EP001-SC01｜内·地点·日（0s - 15s）」——只改这一处字符串，判据代码零改动；
  契约 `script.scene_heading_nonconforming` 承诺的格式示例仍逐字在正文里。
- Segment 垃圾表的「删掉」分支（稿里已有真场次时）不受影响。

## 7. 测试锚点

| 口径 | 测试 |
|---|---|
| 提交侧下界按显式身份、上界保留、strict 只报不改 | `tests/test_case_route_identity.py`、`tests/test_accept_duration.py`、`tests/test_p2_clamp.py` |
| H1 骨架抽取、合规 H1 与 ## 同口径、坏形状仍点名 | `tests/test_case_h1_skeleton.py` |
| 返修文案与机检层级口径一致（本次新增） | `tests/test_case_heading_copy.py` |
| 提示词契约闭环（含改格式/删掉两分支） | `tests/test_hint_contracts_script.py` |

定向命令：

```bash
.venv-test/bin/python -m pytest tests/test_case_heading_copy.py tests/test_case_h1_skeleton.py \
  -o addopts="-p no:cacheprovider" -q
```

## 8. 残留与边界

- `report=None` 旧钳位分支是保命过渡：调用方接住失败后整块删除（§3 TODO），届时两口径归一。
- 无身份/旧锁值的 4 秒兼容下界、越窗上界钳位、4s 立项占位均**有意保留**，不是漏改。
- 本文档与文案对齐不改变任何判据行为；机检/门/钳位的既有测试锚点全部原样通过。