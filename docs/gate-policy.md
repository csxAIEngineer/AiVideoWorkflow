# 门策略（快出 / 精修）——声明式决策表 + 服务端解释器

目标：快出（fast）与精修（refine）是**项目级模式**，web 与小程序共用。策略是**数据**（一张表），
解释器是**通用小代码**，客户端是**瘦执行器**。核心管线（stage_gates/auto_gate_action/refine 行为）不改。

## 1. 模式

- `projects.create` 新增参数 `mode`: `"fast" | "refine"`（默认 `refine`）。存 `project["mode"]`。
- `projects.tick` / `projects.get` / `projects.list` 视图新增字段 `mode`。
- 小程序默认 fast；web 立项给「快出 / 精修」二选一。

## 2. 新 RPC：`policy.decide`

- params: `{ id }`（项目 id，走现有 ownership 门）。
- 返回 directive：
  ```json
  { "rule_id": "fast-script-exhausted", "note": "…中文…",
    "wait_human": false, "rpc": "projects.send_message",
    "params": { "text": "保持原稿" }, "budget_left": 0 }
  ```
  - `wait_human=true` 时 `rpc=null`：客户端展示问题卡片等人答（refine 的门、手动模式）。
  - `rpc` 非空：客户端用现有公开 RPC 执行（params 已含所需字段；客户端补 `id`）。
  - `error=true`（可选）：有界硬错误，客户端错误卡+重试。
- 服务端在 decide 内维护预算/去重（见 §5），写回 `progress.pipeline.policy`。

## 3. 表：`config/gate_policy.json`

```json
{ "refine": [ {row}, … ], "fast": [ {row}, … ] }
```
row schema：
```json
{ "id": "fast-script-exhausted",
  "when": { "status": "gate", "current": "script", "budget_exhausted": true },
  "do": { "rpc": "projects.send_message", "params": { "text": "保持原稿" } },
  "budget": { "model": 1 },
  "fallback": "error",
  "note": "快出：剧本语义预算用完→按原稿继续，不纠缠" }
```
- `when`：事实名→条件，**AND**。条件 DSL 极小：标量=eq；`{"in":[…]}`、`{"gt":n}`、`{"lt":n}`、
  `{"exists":bool}`、`{"not":cond}`。复杂判断由 normalize 预计算成布尔事实，表里只写事实名。
- `do`：`{"rpc":…, "params":…}` 或 `{"wait_human":true}`。
- `budget.model`：该行最多执行次数；耗尽→`fallback`（另一 row id 或 `"error"`）。
- `fallback` 必填；`note` 必填中文（可阅读/可审查）。
- 顺序匹配，第一条命中生效。

## 4. 事实（normalize(view, locks) 产出，表只引用这些名字）

status, phase, current(pipeline.current), passed, check, repairs, auto_retries,
worker_exhausted, budget_exhausted, question_id, options(list), all_options_reject,
has_video, has_error, can_reply, render_recovery(bool), generation_hold,
needs_human_storyboard, has_storyboard_draft, aspect, brief,
semantic_blocked（语义审稿 blocked；快出先返修一次再接受，避免下游资产填不满）,
semantic_soft_unpassed（语义审稿 suspect/failed；快出自动修复一次，第二次仍不过不再修、按原稿接受）,
stage_age_s（同阶段停留秒数，decide 维护 stage/stage_started_at）,
stall_paused（是否看门狗自动暂停；用户手动暂停为 false，不会被自动 resume）,
render_failed（渲染失败暂停：`status=="paused"` **且** `run_state.paused_by=="failure"`；
  用户手动暂停 `user` / 看门狗暂停 / 已恢复后 `""` / run_state.json 缺失或损坏 → 一律 false。
  策略读盘**只读不改盘**，`folder=None` 返回安全默认不抛错：end/gate_policy.py:148-165、:167-195）,
render_step（失败的那一步 id = run_state.current_step）,
render_epoch（该步的重置代数，`reset_current_step` 每重置一次 +1 —— 进 sig 用，见 §5）,
（三者由 normalize 写入 end/gate_policy.py:273-275；用户暂停/看门狗暂停永远命不到重试行）。

`budget_exhausted` = worker_exhausted 或 repairs/auto_retries 达 REPAIR_LIMIT 语义。
`all_options_reject` = option_effects['*'].effect=='reject' 或所有 option 均 reject。

## 5. 预算 / 去重 / 看门狗（服务端，decide 内）

- 存 `progress.pipeline.policy = { counts:{rule_id:n}, last_sig, last_rule, started_at, stage,
  stage_started_at, stall_pause }`。
- sig = hash(status+phase+question_id+options.join)，**当 `render_failed` 为真时再追加
  `|render:<render_step>|epoch:<render_epoch>`**（end/gate_policy.py:337-350）。原因见案例 6：
  `projects.reset` 会把失败步的 epoch +1 ⇒ 「同一步再次失败」是**新停点**；若不加这段，同 sig 的
  幂等早返会绕过 `budget.model`，自动重置（= 重复付费）无限循环。
  同 sig 同 rule 重复 decide → 返回同 directive 不增计数（幂等）。
- 新 sig 命中行 → counts[row]++ ；超 budget.model → 走 fallback。
- 看门狗：stage wall_timeout 由表 row `budget.wall_s` 可选 + 项目级上限 `PROJECT_WALL_S=1800`
  （end/gate_policy.py:54、:596-599）；超时→fallback，即使 sig 没变也强制走（有界错误除外，见 §9 案例 4）。
- **绝不静默停**：连一行都没命中时也返回 `wait_human=true`（`rule_id` 空串、不写事件流，
  end/gate_policy.py:613-622）；表末行 `fast-unmatched-human` 已把所有「不在推进中」的停点交人工。
- 每次 decide 把 `{rule_id, note, rpc, sig, policy:true}` 追加进项目 events/决策日志（可审查回放）。

## 6. 客户端职责（瘦）

- **分工（当前）**：**web 端不自动替用户作答**——不加载/不接线快出驱动，停点交现有问答 UI 由用户手动选择/出片；
  **小程序 autopilot 保持自动**（下述瘦执行器）。服务端 `policy.decide` 现仅供小程序调用。
- 轮询 tick；当 `can_reply` 或 gate 且非手动 → 调 `policy.decide`：
  - `wait_human` → 展示问题卡片（现有 UI）。
  - `rpc` → 执行（补 id），记录决策日志 chips。
  - `error` → 错误卡+重试。
- **推进中的静默态也要低频问 decide**（否则看门狗与失败暂停没人踢）：`status∈{writing,building,paused}`
  且无门时按窗口问一次（小程序已接，miniprogram/utils/autopilot.js:713-722）。客户端**绝不擅自** resume/reset，
  只执行服务端 directive。（web 曾有的 paused 低频通道/`renderFailSign` 快路径随 web 手动化不再接线，
  模块 `front/fast-driver.js` 保留作单元参考，测试 tests/test_fast_driver.js。）
- 手动模式 / refine 人工门：不调 decide 自动执行，展示问题等人答。
- 删除客户端硬编码决策矩阵（mini autopilot / web 判断），改为上述通用执行。
- pause/resume/retry/stop/去重/render 一次 等现有保护保留。

## 7. 快出推进矩阵（fast 表必须覆盖的停点）

intake(drill/lock/aspect) 自动答默认；script 门/预算用完→accept 推进；asset/feed/seam 耗尽→accept 当前；
storyboard 耗尽→keep；needs_human→FILL/COMPLETE 一次→keep；script_candidate/asset_repair_choice 确定序；
废止交付门→render；technical hold→先重确认→返修一次→render；**渲染失败暂停（paused_by=failure）→
有界 reset×2 → error**；写稿静默卡死 → pause→resume→error；
**末行 `fast-unmatched-human` 兜底：任何没被专门行命中的「非推进态」停点都 `wait_human`，绝不静默停**。
**完整性底线不放宽**：structural skeleton/锁/画幅/媒体存在 仍硬检（fast 表不得 bypass）。

## 8. 审查 / 测试

- 表进 git；diff 即策略变更。决策日志带 rule_id 可回放。
- `tests/test_gate_policy.py`：按表行自动用例（录制 gate view → 断言命中行/动作/预算耗尽走 fallback）。
- `tests/test_fast_real_flow.py`：**本会话真实案例 1–6 的端到端回归**（`Case1MachineAnnotationDriftTest` …
  `Case6RenderFailureTest` + `NoSilentStopTest`）；同一录制同时断言 fast 自动推进、refine 交人工。
- `tests/test_fast_budget_ceiling.py`：**B3 项目级模型调用上限**（`progress.pipeline.policy.model_calls_total`
  超限→`{"error":true}` 有界错误卡；同 sig 粘滞幂等；用户手动暂停不计预算、不被自动 resume/reset）。
- `tests/test_fast_driver.js`：**快出 paused 低频通道**（失败迹象立即首问一次、非失败迹象 ~15s 未动才问、
  两次询问间隔 ≥`PAUSED_POLL_MS`、用户暂停不自动恢复、humanBusy 遇 done/error/retouching/debug_llm 不问）。
- 小程序联调演练：`node miniprogram/dev/harness.js` 场景 **H7a~H7f**（案例 6 的失败暂停有界恢复；
  mock 关键词「模拟生图失败」「模拟生图必败」；H1~H6 已被瘦执行器既有断言占用）。
- `--explain` CLI：喂录制 view 打印命中行（人工审查工具）。

## 9. 真实案例目录（本会话「全量真实模型：快出 + 精修」跑出来的卡死）

6 例全部来自本会话真实出片链路（快出 fast 为主，案例 4/6 的共用底座与失败暂停精修同样受益）。项目 id 即 `data/`
下的项目目录名。每条给出：**症状**（用户/评审看到什么）→ **根因**（为什么会死）→ **修复 commit** →
**保障**（表行 / 事实 / 代码位置）→ **回归测试**。案例 1–5 的修复已进 git（`git show <hash>`）；案例 6 的事实
与表行落在**本轮未提交的工作区**（`config/gate_policy.json` 的 fast 表现已 33 行），命名/边界以该文件为准。
端到端回归集中在 **tests/test_fast_real_flow.py**（Case1…Case6 + NoSilentStopTest：同一录制同时断言
fast 自动推进与 refine 交人工）。

| # | 案例（项目 id） | 症状 | 根因 | 修复 commit | 保障（表行 / 事实 / 代码） | 回归测试 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `fcdca5a27e1a` | 出图前技术校验报「剧本尚未人工确认，或确认后正文/上下文已变」，**每个项目**渲染前确认都失效 → 死锁 | accept 之后 brief 又被机器追加「画幅：X」（行内/行首）与「已上传图素材：…」块 → story_context/brief 哈希漂移，确认随机器自己的注记过期 | `08a80ae`（brief 指纹排除机器注记 + `brief_norm=2`）、`709af56`（漂移自愈） | 事实层：`clean_brief`/`brief_fingerprint` 剥离机器注记（end/script_review.py:214-226）；accept 落 `brief_hash`/`brief_norm`（end/script_accept.py:467）；正文未变时刷新 `context_hash` 自愈（end/script_review.py:680-699，报错文案同文件 :701） | tests/test_confirm_drift.py:43 / :51 / :61 / :71 / :77；tests/test_fast_real_flow.py:224 `Case1MachineAnnotationDriftTest`（:230 被污染 brief 的过检门仍推进、:242 accept 参数仍映射到录制审查、:258 同门在 refine 交人工） |
| 2 | `b32e23494005` | 同类「确认后上下文已变」，改完 brief 仍复现 | `story_context` 把**可变过程日志** `剧本过程.md`、`剧本链/` 计入确认哈希，accept 后链路继续追加 → 自己把自己顶掉（自漂移） | `12082cf`（机器注记一律不进确认哈希） | `story_context(folder, brief, rich=False)` 默认=干净确认上下文（用户意图 + 稳定上游：`对标情报卡.md`、`剧本链/`），`rich=True` 仅在审查 prompt 里展示过程日志（end/script_review.py:229-258，分支 :239-244） | tests/test_confirm_context_hash.py:81 / :110 / :121 / :144（SF-02 链覆盖）+ tests/test_confirm_drift.py:61；tests/test_fast_real_flow.py:269 `Case2MutableProcessLogTest`（:270 过程日志仅展示、:281 日志增长不挡门、:293 refine 仍 wait_human） |
| 3 | `fcdca`（同案例 1） | 技术 hold 停点上「接受原稿」返回 **409 invalid_phase**，唯一可选项「根据建议修改」只重写剧本、永不重新确认 → 死循环 | 停点归属错位：hold 记在 `phase=gate_machine` + `generation_hold=technical` + `question.id=script`，而 `_at_script_gate` 只认 `phase=gate_script` | `cf97196` | 代码：`_at_script_gate` 放宽（end/script_revision.py:80-96；409 来源 :142-143）；表行 **`fast-technical-script-confirm`**（先按原稿重新 accept 解除 hold，`budget.model=1`，fallback → `fast-technical-repair` → `fast-technical-render`） | tests/test_gate_policy.py:286（行命中）、:766-784 `ScriptGatePhaseTest`；tests/test_fast_real_flow.py:303 `Case3TechnicalHoldTest`（:317 断言 confirm→repair→render→error 有界链、:341 同 hold 重复 decide 幂等） |
| 4 | `ad1a00622062` | 资产门反复失败 + 错误卡刷屏，最后 gate error | 根因链：快出把**语义 blocked** 的剧本静默接受 → 资产 skeleton 缺信息留【填写】槽 → 常规「根据建议修改」对该失败**没有可执行 unit**（空转、不调模型）却照烧 `repairs` 预算 → 预算耗尽 → 有界错误；每轮轮询重新触发，计数与事件流一起刷 | `caa73e2` + `3124e21` + `cd71185` + `9934108` + `426f4cf` | 事实 `semantic_blocked`（end/gate_policy.py:283）+ 表行 **`fast-script-blocked-repair`**（先有界返修一次再接受）；槽位模型补全兜底下沉为 **mode-agnostic 共用底座**（`SLOT_FILL_LIMIT=1`，end/stage_runner.py:1358、:2786-2812；no-op 直路由 :3151-3160；首检直路由 :3163-3177；返修耗尽兜底 :3178-3183）；no-op 不烧预算 + 分账文案（end/stage_gates.py:71-88、`auto_gate_action` :205）；有界错误对同 sig **粘滞幂等**（end/gate_policy.py:601-611）；无命中 no-op 不写事件流（end/gate_policy.py:663-666） | tests/test_asset_slot_fill.py:136 / :181 / :202 / :221 / :261；tests/test_noop_repair_accounting.py:80 / :101 / :122 / :179 / :200 / :289 / :303；tests/test_gate_policy.py:406（同 sig 不增计数）、:787-804 `ErrorStickyTest`；tests/test_fast_real_flow.py:360 `Case4BlockedScriptFlowTest`（:380 耗尽只落 1 张有界错误卡、:405 槽补全共用同一行） |
| 5 | 写稿静默卡死（无门无错误） | writing/building 的 worker 耗尽或模型挂起，既不出 gate 也不出 error，任务页只会「等待」→ 静停 | 快出表当时没有「无门停点」的事实：只有 gate/error/can_reply 才会被 decide 看到，静默态不可观测 | `6159faf` | 新事实 `stage_age_s` / `stall_paused`（end/gate_policy.py:285-286 默认、:581-590 计算、:645 只认看门狗自己按下的暂停）；表行 **`fast-write-stall-pause`**（`stage_age_s>240` → `projects.pause`，`budget.model=1`，fallback error）→ **`fast-write-stall-resume`**（`status=paused` 且 `stall_paused` → `projects.resume`，`budget.model=1`，仍卡 → 有界错误）；客户端低频问 decide（miniprogram/utils/autopilot.js:713-722） | tests/test_gate_policy.py:734-763 `WriteStallWatchdogTest`（含 `test_user_pause_not_auto_resumed` :757、`test_fresh_write_not_stalled` :761）、:428 同 sig 超时仍 fallback；tests/test_fast_real_flow.py:425 `Case5WriteStallTest`（:436 pause→resume→有界错误、:459 用户暂停绝不自动 resume） |
| 6 | `5695a4053fc5` | 单步生图上游 MiniMax 返回「no image generated」→ 渲染循环 `pause_for_failure` 把项目停在 `paused`（`run_state.paused_by=failure`），fast 表无该停点 → 静默停；当时靠**人工重置单步**恢复，但自动重踢又会因 sig 不变被幂等早返吞掉（**残余缺口 = 重复付费 / 无限重置的两面**） | 两层根因：① `paused` 既不是 gate 也不是 error，瘦执行器只会等待；② `render_failed` 若并进旧 sig，同一步第二次失败仍是同 sig → 幂等早返绕过 `budget.model` | 底座（本轮之前已在）：end/render_loop.py:1310-1322（置 `paused_by=failure`）、:774-792（`resume_paused` 重发失败步 attempts）、:689（用户暂停 `paused_by=user`）、end/server.py:2658-2700（`resume_render`）。**本轮（未提交工作区，以 `config/gate_policy.json` 为准）**：三事实 `render_failed`/`render_step`/`render_epoch`（end/gate_policy.py:167-195、:273-275）+ sig 追加 render/epoch（:337-350）+ 表行 **`fast-render-failed-retry`** / **`fast-render-failed-error`**（紧跟 stall 两行之后，fast 表 30 → 33 行）+ 末行 **`fast-unmatched-human`** | 表行 **`fast-render-failed-retry`**：`when{status:'paused', render_failed:true, has_video:false}` → `projects.reset`（**不是 resume**：reset 才重置失败步、清 `paused_by`、epoch+1，且 `reset_render` 允许 `paused`/`error`），`budget.model=2`，fallback → **`fast-render-failed-error`**（有界错误卡，可手动重试）。`has_video:false` 是硬保护：已有成片先由 `fast-done` 交付，绝不自动重置重烧。用户手动暂停（`paused_by=user`）**绝不自动恢复/重置**（end/gate_policy.py:188、:645；end/render_loop.py:689） | tests/test_gate_policy.py:661-732 `RenderFailureFactsTest`（:679 folder=None 安全、:689 损坏 run_state 只读不改盘、:697 失败暂停命中 retry 行、:707 用户暂停永不 render_failed → 落 `fast-unmatched-human`、:722 同一步两次失败是两个停点）；tests/test_fast_real_flow.py:471-561 `Case6RenderFailureTest`（:489 两次 reset 后有界错误、:540 已有成片优先交付、:554 refine 交人工）+ :563 `NoSilentStopTest`；表结构断言 tests/test_gate_policy.py:205 `test_fast_has_no_silent_stop`、:220 `test_render_recovery_rows_placement_and_bounds`；端到端演练 miniprogram/dev/harness.js **H7a~H7f**（mock 关键词「模拟生图失败」「模拟生图必败」） |

案例 3、4 还有一段可审查的弯路：`0224908`（机检先返修一次）被 `8d74030` 整表 revert，最终由 `caa73e2` 以「**语义 blocked** 才先返修一次，仍不过按原稿继续」的窄条件重建——表行的 `when` 收窄，是为了不把所有剧本机检失败都变成额外模型轮次（预算与成功率的可控权衡）。

## 10. 保障矩阵（卡死类 → fast 机制 → refine 处理 → 回归测试）

**fast 与 refine 的区别（读这张表的前提）**

- **fast = 无人值守**：每个停点都必须有自动出口，且**出口有界**（`budget.model` 次数、`wall_s` 与项目级 `PROJECT_WALL_S=1800`，end/gate_policy.py:54、:594-599）。耗尽 → `fallback` 链 → 最终 `{"error": true}` 有界硬错误 → 客户端错误卡 + 重试。表末行 `fast-unmatched-human` 兜住任何「不在推进中」的漏网停点 → **快出不静默停，也不无限改，更不会无限付费。**
- **refine = 人工门**：`refine` 表只有 6 行——3 行立项自动答（drill/lock/aspect）+ 3 行 `wait_human`（`refine-gate-human`、`refine-prompts-human`、`refine-error-human`）。**`wait_human` 是设计上的逃生口，不是卡死**：项目停在问题卡片等人回答，是产品语义（用户要看每一稿、要自己点头）。
- **共用底线**：完整性硬检（structural skeleton / 锁 / 画幅 / 媒体存在）不因 fast 放宽（§7）；案例 4 的槽位补全、no-op 分账是 **mode-agnostic 底座**，不读 `project.mode`（tests/test_asset_slot_fill.py:261 用「读 mode 即失败」的 project 假对象钉住这一点）。

| 卡死类 | 触发事实（§4） | fast 保障行（边界） | refine 处理 | 回归测试 |
| --- | --- | --- | --- | --- |
| 确认哈希被机器注记自己顶掉（技术校验死锁） | `generation_hold=technical` + `question_id=script` | 机制层先修（`clean_brief`/`story_context` 干净 + 漂移自愈）→ 表行 `fast-technical-script-confirm` 重新确认 1 次，仍不过 → `fast-technical-repair`（1 次）→ `fast-technical-render`（1 次）→ error | 人看技术校验卡片，自己点「接受原稿/继续」；技术停点同 sig 也可重新 `accept_as_is`（`_at_script_gate` 放宽对两种模式都生效） | tests/test_confirm_drift.py、tests/test_confirm_context_hash.py、tests/test_gate_policy.py:286；tests/test_fast_real_flow.py:224 / :269 |
| 停点归属错位（409 invalid_phase 死循环） | `phase=gate_machine`、`generation_hold=technical`、`question_id=script` | `fast-technical-script-confirm`（model=1）→ `fast-technical-repair`（1）→ `fast-technical-render`（1）→ error | `refine-gate-human` 等人（不会 409，因为人在页面上重确认） | tests/test_gate_policy.py:766-784；tests/test_fast_real_flow.py:303 |
| 剧本语义 blocked 被静默接受 → 下游资产填不满 | `semantic_blocked`、`budget_exhausted=false` | `fast-script-blocked-repair`（1 次返修）→ `fast-script-accept`（1 次按原稿接受） | 人在剧本门上自己决定「根据建议修改」或接受可疑项 | tests/test_gate_policy.py:290、:248-343；tests/test_fast_real_flow.py:360 |
| 语义审查 suspect/failed 直接接受、不修复 | `semantic_soft_unpassed`、`budget_exhausted=false` | `fast-script-semantic-repair`（**自动修复一次**）→ 第二次仍不过 `fast-script-accept`（不再修） | 人在剧本门上自己决定返修或接受 | tests/test_gate_policy.py `SemanticSoftRepairOnceTest`；harness E1a |
| 返修空转烧预算 → 有界错误 | `repairs`、`budget_exhausted`（`noop_skips` 不计入） | no-op 不计数 + 首检/no-op 直路由槽位补全（`SLOT_FILL_LIMIT=1`）→ 仍不过 `fast-stage-revise`（1）→ `fast-stage-error`（error=true） | 同一底座：`3124e21` 起槽位补全与分账不区分模式 | tests/test_noop_repair_accounting.py、tests/test_asset_slot_fill.py |
| 错误卡刷屏 / 计数被轮询烧光 | 同 `sig` 重复 decide | 粘滞幂等：同 sig 同 rule 直接返回同 directive，不增 counts、不再写事件（end/gate_policy.py:601-611）；无命中不写事件（:662-666） | 同样幂等；人不在时也不会把 refine 的预算刷空 | tests/test_gate_policy.py:406、:787-804 |
| 写稿静默卡死（无门无错误） | `stage_age_s`、`stall_paused`、`status∈{writing,building,paused}` | `fast-write-stall-pause`（>240s，1 次）→ `fast-write-stall-resume`（1 次）→ 仍卡转有界错误（`fallback:"error"`） | `paused` 交人：`refine` 表不自动 resume（用户暂停 = 用户意图） | tests/test_gate_policy.py:734-763；tests/test_fast_real_flow.py:425 |
| 渲染单步失败暂停（`paused_by=failure`） | `render_failed` + `render_step` + `render_epoch` | `fast-render-failed-retry`：**`projects.reset`（不是 resume）**，`budget.model=2`，`has_video:false` 硬保护（已有成片先由 `fast-done` 交付，绝不自动重置重烧）→ `fast-render-failed-error`（有界错误卡）。**sig 追加 step+epoch**，使「同一步第二次失败」成为新停点，`budget.model` 才真的兜住重复付费（end/gate_policy.py:337-350） | 人点「重置单步 / 继续出片」或改提示词——精修本就允许逐步把关；`refine` 表无自动行 → 落 `refine-gate-human`/`wait_human` | tests/test_gate_policy.py:661-732、:220（行位置与边界）、:205（无静默停）；tests/test_fast_real_flow.py:471-561；tests/test_render_loop.py:455、:500、:561-563；harness H7a~H7f |
| 项目 `error` 态 | `status=error`、`has_error` | `fast-error-retry`（`projects.reset`，model=1，`wall_s=600`）→ `fast-error-giveup`（`error=true` 硬停，不再自愈） | `refine-error-human` → `wait_human` 展示错误等人 | tests/test_gate_policy.py:253、:417 |
| 未知/新增停点（含用户手动暂停、done 无片） | 未被专门行命中的任何非推进态 | 表末行 **`fast-unmatched-human`** → `wait_human`（**表覆盖不全时是「交给人」，不是「静默无动作」**）；解释器连一行都没命中时同样返回 `wait_human=true` 且不写事件（end/gate_policy.py:613-622） | `refine-gate-human` 天然 `wait_human` | tests/test_gate_policy.py:189（§7 停点全覆盖）、:205（末行 + 无静默停）、:238（`when` 只用 §4 事实名）、:439、:316；tests/test_fast_real_flow.py:563 `NoSilentStopTest` |

## 11. 不变式（保证「不卡死」的机检清单）

每条 = 一句话不变式 + 机制落点 + 机检（测试或表结构断言）。改表或改解释器时，这 11 条是 review 清单。

1. **每个停点必有出口。** fast 表覆盖 §7 全部停点（33 行），并保留 `fast-gate-unknown`、末行 `fast-unmatched-human`（均 `wait_human`）与 `fast-*error` 兜底；解释器在**连一行都没命中**时也返回 `wait_human=true`（`rule_id` 空串、不写事件），保证「不静默、不空转」（end/gate_policy.py:613-622）。
   机检：tests/test_gate_policy.py:189（必需行 id 全在）、:205（末行 = `fast-unmatched-human`，无静默停）、:238（`when` 只引用 §4 事实名，防事实拼错导致永不命中）、:171（每行 `note` 必填中文）、:182（`fallback` 目标必存在）；tests/test_fast_real_flow.py:563 `NoSilentStopTest`（:584 每个录制停点都有行命中、:600 未知 status 也不静默）。
2. **每个出口必有界。** 每行 `budget.model` 是执行上限（当前多为 1；立项 3/12/2、`fast-asset-choice` 24、`fast-passed-gate` 8、**`fast-render-failed-retry` 2**）；无 `budget` 的行必须直接 `do.error` 或 `do.wait_human`。fallback 链带 `seen` 集合防环（end/gate_policy.py:534-552）。
   机检：tests/test_gate_policy.py:220（render 两行的位置/预算/fallback 边界断言）。
3. **预算耗尽必有界错误。** 超 `budget.model` 或超墙钟 → `_fallback_directive` 收敛到 `{"error": true}`（end/gate_policy.py:623-635、:538-539），客户端渲染错误卡 + 重试（miniprogram/utils/autopilot.js:731-735；front/fast-driver.js:205-211）。
   机检：tests/test_gate_policy.py:417；tests/test_fast_real_flow.py:489（两次 reset 后有界错误，**绝不无限计费**）。
4. **同一停点不无限循环，且幂等不得绕过预算。** 同 `sig` + 同 rule 幂等返回不增计数；同 `sig` 停留超过 `min(wall_s, PROJECT_WALL_S)` 即使签名不变也强制走 fallback（end/gate_policy.py:594-611）。**例外必须显式扩展 sig**：自动重踢类动作（`projects.reset` 使 `render_epoch`+1）要把 `render_step`/`render_epoch` 并进 sig（end/gate_policy.py:337-350），否则「同一步再失败」被幂等早返吞掉，`budget.model` 形同虚设 → 无限重置 = 无限付费（案例 6 的残余缺口）。空转轮不消耗返修预算（end/stage_runner.py:3151-3160，`noop_stop` 有界停门）。
   机检：tests/test_gate_policy.py:722（同一步两次失败是两个停点）、:406、:428。
5. **错误粘滞但不刷屏。** 已对某 sig 报过的 error 保持粘滞（不再增计数、不再写事件、不再重复 onError）：end/gate_policy.py:601-611；无命中 no-op 不写事件流 :662-666；客户端同 `rule_id+sig` 只报一次 miniprogram/utils/autopilot.js:742-744。机检：tests/test_gate_policy.py:787-804 `ErrorStickyTest`（幂等早返时 `write_project` 调用数为 0）。
6. **机器注记一律不进确认哈希。** 确认只随**用户真实意图**漂移：`clean_brief` 剥离画幅标签与「已上传图素材」块，`story_context` 默认排除过程日志（`rich=True` 仅审查展示），accept 记 `brief_hash`/`brief_norm=2`，正文未变时刷新 `context_hash` 自愈。代码：end/script_review.py:214-258、:680-699、end/script_accept.py:467。机检：tests/test_confirm_drift.py（brief 真改了要挡住，机器追加的要放过）、tests/test_confirm_context_hash.py、tests/test_fast_real_flow.py:224 / :269。
7. **失败暂停可重置。** 渲染失败暂停写 `run_state.paused_by="failure"`（end/render_loop.py:1310-1322）；`resume_paused` 把失败步 `attempts=0`、状态回 `pending`（:774-792）；快出走 `projects.reset`（重置失败步 + 清 `paused_by` + epoch+1，`reset_render` 允许 `paused`/`error`；end/server.py:3550-3562）。机检：tests/test_render_loop.py:455、:500、:561-563；tests/test_fast_real_flow.py:479（命中 reset 而非 resume）。
8. **用户暂停不被自动恢复，也不被自动重置。** 只有看门狗自己按下的暂停才置 `stall_pause`（end/gate_policy.py:645）；`render_failed` 只在 `paused_by=="failure"` 为真（:188），用户 `user` / 已恢复 `""` / run_state 缺失损坏一律 false → 落 `fast-unmatched-human` 交人工（策略读盘只读，损坏文件不被改写：:148-165）。机检：tests/test_gate_policy.py:757、:679、:689、:707；tests/test_fast_real_flow.py:459、:530；harness H7e/H7f。
9. **策略读盘必须纯（可离线复现）。** `normalize` 读 `run_state.json` 只取事实、绝不写盘、绝不抛错（folder=None 亦安全），因此 `--explain` 喂录制 view 就能离线复现命中（end/gate_policy.py:148-195、:680-692）。命中的 directive 追加进 `events`（含 `rule_id`/`note`/`rpc`/`sig`/`policy:true`，:662-674），状态存 `progress.pipeline.policy`（counts/last_sig/last_rule/stage/stall_pause）。表进 git，diff 即策略变更。
10. **完整性底线不放宽。** structural skeleton / 锁 / 画幅 / 媒体存在 仍硬检，fast 表不得 bypass（§7）；兜底动作（槽位补全、按原稿接受）过检后才推进，历史已通过块不删（tests/test_asset_slot_fill.py:202）；`has_video` 为真时 `fast-done` 先交付，**渲染重试行带 `has_video:false` 硬保护**，已有成片不会被自动重置重烧（tests/test_fast_real_flow.py:540）。
11. **项目级推进次数上限（B3，仅 fast/Basic）。** 一个 fast 项目累计「推进类 RPC 派发次数」达到 `config/gate_policy.json` 的 `project_model_call_limit`（默认 60）→ 收敛到 `{"error": true}` 有界错误卡，note 给出路「可手动重试」，绝不无限计费（end/gate_policy.py:701-708、`_ceiling_error_directive` :546-552）。口径是**保守上界**：计的是推进类 RPC 派发次数，含少数零模型 RPC（`projects.pause` / `projects.media_urls`），只会更早封顶、不会放宽（end/gate_policy.py:119-143）；同一 sig 的幂等早返**不重复计数**（§5 幂等早返，end/gate_policy.py:668-676）；`wait_human` / `error` 卡不消耗。该上限只在 `mode == "fast"` 生效，refine 不套用。机检：tests/test_fast_budget_ceiling.py（超限转有界错误、同 sig 粘滞幂等、用户手动暂停不计预算）。

**客户端配合（已修复，测试已补齐）**：表行与事实已就绪，`policy.decide` 由客户端低频询问才被踢。

- 小程序已接：`status∈{writing,building,paused}` 且无门时低频问 decide（约 15s 窗口、`worker_exhausted` 立即问，miniprogram/utils/autopilot.js:713-722）→ 案例 5 看门狗与案例 6 失败暂停的自动恢复在小程序侧端到端可用（harness H7a~H7f 断言）。
- **web 已修复**：`front/fast-driver.js` 的 `humanBusy(view)`（:125）不再把 `status === "paused"` 判为「人工干预中」，并有 paused 低频通道（:243-248，`PAUSED_POLL_MS=15000`）与 `renderFailSign` 快路径（:89-96）：失败迹象（`view.render_failed` / `pipeline.render_failed` / stage 前缀「已暂停：生图失败」）立即首问一次，非失败迹象须 ~15s 未动才问，两次询问间隔 ≥15s；用户手动暂停由服务端返回 wait_human 兜底，客户端不自动 resume/reset。该修复已在 `9826ff6` 落地；此前「web 未接」的记载是**过期表述**——当时缺的是**测试**，现已补 `tests/test_fast_driver.js`（接入 scripts/run_tests.sh 的 stage_web）。