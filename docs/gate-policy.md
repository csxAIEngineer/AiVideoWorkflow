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
stage_age_s（同阶段停留秒数，decide 维护 stage/stage_started_at）,
stall_paused（是否看门狗自动暂停；用户手动暂停为 false，不会被自动 resume）。

`budget_exhausted` = worker_exhausted 或 repairs/auto_retries 达 REPAIR_LIMIT 语义。
`all_options_reject` = option_effects['*'].effect=='reject' 或所有 option 均 reject。

## 5. 预算 / 去重 / 看门狗（服务端，decide 内）

- 存 `progress.pipeline.policy = { counts:{rule_id:n}, last_sig, last_rule, started_at }`。
- sig = hash(status+phase+question_id+options.join)。同 sig 同 rule 重复 decide → 返回同 directive 不增计数（幂等）。
- 新 sig 命中行 → counts[row]++ ；超 budget.model → 走 fallback。
- 看门狗：stage wall_timeout 由表 row `budget.wall_s` 可选 + 项目级上限；超时→fallback。
- 每次 decide 把 `{rule_id, note, rpc, at}` 追加进项目 events/决策日志（可审查回放）。

## 6. 客户端职责（瘦）

- 轮询 tick；当 `can_reply` 或 gate 且非手动 → 调 `policy.decide`：
  - `wait_human` → 展示问题卡片（现有 UI）。
  - `rpc` → 执行（补 id），记录决策日志 chips。
  - `error` → 错误卡+重试。
- 手动模式 / refine 人工门：不调 decide 自动执行，展示问题等人答。
- 删除客户端硬编码决策矩阵（mini autopilot / web 判断），改为上述通用执行。
- pause/resume/retry/stop/去重/render 一次 等现有保护保留。

## 7. 快出推进矩阵（fast 表必须覆盖的停点）

intake(drill/lock/aspect) 自动答默认；script 门/预算用完→accept 推进；asset/feed/seam 耗尽→accept 当前；
storyboard 耗尽→keep；needs_human→FILL/COMPLETE 一次→keep；script_candidate/asset_repair_choice 确定序；
废止交付门→render；technical hold→答返修一次→render；render 失败→有界 retry→error。
**完整性底线不放宽**：structural skeleton/锁/画幅/媒体存在 仍硬检（fast 表不得 bypass）。

## 8. 审查 / 测试

- 表进 git；diff 即策略变更。决策日志带 rule_id 可回放。
- `tests/test_gate_policy.py`：按表行自动用例（录制 gate view → 断言命中行/动作/预算耗尽走 fallback）。
- `--explain` CLI：喂录制 view 打印命中行（人工审查工具）。