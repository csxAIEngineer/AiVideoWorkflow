# 案例记录 · 5685c555d477 路线身份丢失 → 时长钳位错误（停在技术校验）

记录时间：2026-12-16 12:24（北京时间）｜方式：只读快照，未改动项目任何状态。
状态：**已记录，待查代码根因**（用户指示先记录例子，暂不修复、不重跑）。
2026-12-16 12:38 补充：§7 追加「20 秒 RPC 超时 × 大 payload × 重复立项」附带观察（与钳位 bug 相互独立；本项目本身即重试产物）。
2026-12-16 13:25 补充：§8 追加「H1 场次标题 → 骨架抽空 → 分镜门误报镜号」观察（发生在重复项 d223f252c659 上；与 §7 的重复立项同源串联）。
2026-12-16 13:40 补充：§9 追加根因「立项锁把 mm:ss 误读成秒（2:55 → 2 秒）」——§8 症状的上游；含可重跑复现脚本。

## 1. 项目元数据（服务器 PG `projects` 表）

| 项 | 值 |
|---|---|
| 项目 id | `5685c555d477` |
| 标题 | EP001-SC01｜内·窑坊·夜（0s - 2s） |
| 归属 | user_id 8 = **gelaoshi**（内测账号） |
| 所在机器 | 阿里云开发机 121.43.227.240，`/root/aivideo`，PG 容器 `aivideo-db-1` |
| 路线包 | `happywan-45`（45 秒路线） |
| 提交模式 | `preview-480` |
| 模型 / 模板 | `qwen3.8-flash` / `short-drama-director` |
| 创建 / 启动 | 2026-12-16 02:44:29 UTC（北京 10:44） |
| 最后更新 | 2026-12-16 04:18:36 UTC（北京 12:18） |
| finished_at | 空（未完成） |

## 2. 快照时的运行状态（progress_json）

- `status=gate`，`stage=技术校验`，`phase=gate_machine`，`percent=50`
- `pipeline`：accepted = script / asset / storyboard / feed / seam；`current=feed`，`action=wait`，`passed=false`
- `semantic_status=failed`，`semantic_owner=feed`；**语义审查未被调用**，出图未继续
- `generation_hold=technical`（技术性暂停，停在拼接之前）
- 计数器：`model_repairs=8`，`repairs=0`，`machine_repairs=0`，`auto_retries=0`，`retry_write=false`
- 页面挂起问题：`question.id=feed`，唯一选项「根据建议修改」
- 其他：`soundtrack=off`，`lock_machine=true`，`worker_loop=true`，`debug_llm=false`

## 3. 闸门报告原文（progress_json.pipeline.report / repair，逐字）

> 这一发成片对不上稿：请求 4 秒，落盘成片实测 4.042 秒，差 +0.042 秒（容差 ±0.5 秒）。这一发：reference_task_type=reference、参考图 2 张、参考视频 0 条。厂商 usage：声明 output_video_duration=4 秒（其余 input_video_duration=0.0、fps=24、SR=480、ratio=4:7），另外写了 dynamic_range、video_count。**分镜写的是 2 秒，这一发实际按 4 秒提交（提交前被钳位，是我们自己减掉的）。**短掉的 2 秒不是云端减的：提交链路拿不到路线身份时 `clip_limit` 会落回默认包，于是 45 秒的稿子按 30 秒发出去，厂商给回 30 秒、按它的口径完全正确。先查调用方有没有把 locks 传进 `collect_steps`，再谈云端。 已停在拼接之前并暂停出片：先把路线身份补回提交链路再重跑——没修好之前重发也只会再被钳一次。

要点拆解：

1. 时长容差本身**通过**（+0.042s 在 ±0.5s 内）；失败点是**稿实不符**：分镜 2 秒（与标题 0s–2s 一致），实际按 4 秒提交。
2. 钳位发生在**提交前、我们自己这一侧**，不是云端减的。
3. 系统给出的根因假设：提交链路拿不到路线身份 → `clip_limit` 落回默认包（30s 档）→ 时长按错误窗口钳位。
4. 8 次模型修复无效是预期内的：这是机械性钳位错误，改稿修不掉。
5. 口径不一致的背景：原始 brief 是 **175 秒（2:55）七幕全片**（逐字证据见 §6），项目却走 `happywan-45`（45s 路线）、标题只切第一镜 `EP001-SC01（0s–2s）`——brief、路线窗口、分镜时长三者口径不一致，是这场钳位纠纷的背景。

## 4. 相关代码指针（本地仓库 grep，行号为 2026-12-16 快照；具体丢失点待查）

- 诊断文案的产生处：`end/render_loop.py:2361`、`:2398`、`:2566`（报告即系统自产）。
- 失败模式已有注释记载：`end/packing_gate.py:133-134`、`:922-924`——锁值没登记进 `alias_of` 时 `clip_limit("happywan-45") == 30`（实测），路线窗被悄悄改写；必须显式传窗，只透传 locks 兜不住这条路线。
- `collect_steps` 定义：`end/workflow_from_spec.py:583`（签名含 `locks=None`）。
- **不带 locks 的调用点（候选丢失点，待逐一核对本发走的是哪条）**：
  - `end/comfy_loop.py:523`
  - `end/image_node.py:86`
  - `end/rerun.py:101`、`:289`、`:411`
  - `end/revise.py:189`
  - `end/script_review.py:891`
- 带 locks 的对照调用：`end/render_loop.py:4068`、`:4231`、`:4257`、`:4271`、`:4762`。
- 相关历史案例：`docs/p35-scaffold-repair-deadlock.md`（同为 happywan-45 路线的闸门对撞案例，根因不同）。

## 5. 处置建议（闸门原话）与后续

- 先把路线身份补回提交链路再重跑；**没修好之前重发只会被再钳一次**。
- 待办：
  - [x] 核对本发提交实际走的 `collect_steps` 调用点，确认 locks 在哪丢的（§6.1 已结：真因 4s 下界，非丢 locks）
  - [x] 确认 `happywan-45` 锁值是否登记进 `alias_of`（§6.1：clip_limit==45 直认，无需 alias_of）
  - [ ] 修复后重跑，验证 2 秒分镜按 2 秒提交（代码已离线验证 run_local_pipeline duration=2；**线上重跑待部署**，用户暂缓 #1）
- 本记录未对项目做任何写操作；账号/项目状态查询均为只读。
- 附带观察（与钳位独立的另一个 bug）：见 §7。

## 6. 证据复现

原始提示词（`projects.brief` 列逐字快照，2026-12-16 12:27 北京时间只读取回，8106 字节）：
[case-5685c555d477-original-brief.txt](case-5685c555d477-original-brief.txt)

取回命令：

```bash
ssh -i ~/.ssh/ssh-rsa root@121.43.227.240 \
  'DSN=$(sed -n "s/^AIVIDEO_PG_DSN=//p" /root/aivideo/.env); \
   docker exec aivideo-db-1 psql "$DSN" -At \
   -c "SELECT brief FROM projects WHERE id='\''5685c555d477'\'';"'
```

状态快照查询：

```bash
ssh -i ~/.ssh/ssh-rsa root@121.43.227.240 \
  'DSN=$(sed -n "s/^AIVIDEO_PG_DSN=//p" /root/aivideo/.env); \
   docker exec aivideo-db-1 psql "$DSN" -x \
   -c "SELECT id,title,status,stage,progress_json FROM projects WHERE id='\''5685c555d477'\'';"'
```

### 6.1 机制修正（fix-route-clamp 交付发现，2026-12-16 14:2x，验收独立复核中）

闸门报告（§3）的诊断**部分过时**，修复期实测修正：

- 生产提交链 `render_loop.py:4762/:4990` **早已带 locks**（早前 c07eddc/fd6757f 修过）；本案 2→4 的真机制＝`_clamp_duration` 旧钳位分支（report=None）一律 `max(MIN_SECONDS=4, min(clip_limit,x))`：happywan-45 窗 [2,45] 内合法的 2 秒被 **legacy H3 的 4 秒下界**抬成 4。
- 「丢 locks → 45→30」是**另一事故**（79e5e6284835）的机制；候选无锁调用点中唯一真备选提交链 `comfy_loop.run_cloud_pipeline:523` 无生产调用方（仅测试引用）；image_node/rerun/revise/script_review 属视图/编辑/审查路径，一并补锁。
- `clip_limit("happywan-45")` 现==**45**（P3 pack_index 直认）；`packing_gate.py` 注释 ==30 为 P3 前旧实测，已更新。**无需 alias_of 登记、无需改根 locks.py**。
- 修复口径：旧分支下界改「显式路线身份→该包 unit_min；无身份→MIN_SECONDS」；上界 clip_limit、strict(report)、4s 占位未动；越窗上界钳位（45 on wan3-30→30）保留。
- 两口径并存：G1 门下界仍 max(unit_min,4)（2–3 秒单元门阶段判红返修）；提交侧按稿面原样发不再静默抬。

## 7. 附带观察：20 秒 RPC 超时 × 大 payload × 重复立项（2026-12-16 12:38 补记）

来源：用户两张现场截图（§7.6）＋「点上传也超时、可能内容太多」的现场报告；服务器证据均只读。
**未清理、未修复**：重复项目清理待用户确认；代码修复另开任务。

### 7.1 现象

- 12:28:45 与 12:31:30，页面（121.43.227.240:8787）两次弹原生 alert「连接中断：请求超时」。
- 用户报告：点「上传图素材」同样超时；「内容太多」作为触发条件成立（见 §7.2）。
- 第二张截图可见提交输入区：约 8KB 的 brief 全文 + U1/U2 两张图素材 + HappyWan 45s 路线。

### 7.2 机制

| 环节 | 事实 | 证据 |
|---|---|---|
| 前端看门狗 | 所有 `/rpc` 一律 20s abort，抛「连接中断：请求超时」 | `front/rpc.js:2`（`RPC_TIMEOUT_MS=20000`）、`:29` |
| 上传 | `projects.set_asset_image`，整图 base64 进 RPC body | `front/app.js:4564-4580`；`end/server.py:4383` |
| 提交 | `projects.create`，brief + 全部附图 base64 同一请求 | `front/app.js:3740`；`end/server.py:3904` |
| 服务器侧耐心 | nginx `proxy_read_timeout 600s`、`client_max_body_size 200m` | 服务器 `/etc/nginx/conf.d/aivideo.conf:33,35` |
| 超时 ≠ 没执行 | 前端 abort 后服务器继续做完 | 12:31 提交：项目行落库 12:31:20，`POST /rpc` 12:31:49 才 200（5993B，nginx access log） |

大 base64 payload 在慢上行下**光传输就能吃满 20s**；create 的同步段（素材解码落盘、写锁、`start_drill` 写库）再叠加。`start_drill` 本身是异步投递任务（`end/server.py:2024-2032`），不等 LLM；>20s 的精确构成（传输 vs 同步段 vs 等锁）**未 profile，标待查**。

### 7.3 后果：同一份 brief 的 4 个项目（重复立项）

| 项目 | 创建（北京） | 归属 | 快照状态 |
|---|---|---|---|
| `0cc0da8f96da` | 10:44:05 | gelaoshi | drilling / lock_wait 0%（排队卡住） |
| `5685c555d477` | 10:44:29 | gelaoshi | gate / 技术校验（**本案例主项目，本身即重试产物**，距上一发 24s） |
| `4e93c8a0a70f` | 12:27:21 | gelaoshi | drilling / lock_wait 0%（排队卡住） |
| `d223f252c659` | 12:31:20 | shaneson | drilling / lock_wait 0%（排队卡住） |

- 3 个 lock_wait 项停在 `lock_wait` 相位。**【#4 profile 纠正】** 此 `lock_wait` 是 drill 向用户提锁问题的相位（`_ask_lock`，server.py:748-764），**等的是用户回答，不是线程锁竞争**；早期「等锁排队、让锁后开跑烧额度」表述不精确。用户作答后才会续跑（届时才耗额度）。
- gelaoshi 的微信客户端（123.90.9.114）6s 轮询在 12:27:48 后骤停，与 alert 阻塞 JS／页面挂起一致。

### 7.4 诊断修正（留痕）

初判「客户端/网络瞬时问题」被两件事推翻：用户的上传超时报告；12:31:49 的服务器完成日志（请求确实到达并执行）。超时是前端看门狗行为，不是链路丢失。第一次 alert（12:28:45）无对应服务器完成记录，与大 body 传输中途 abort（请求未收全）一致。

### 7.5 处置与待查

- 操作约定：超时后**先刷新列表确认是否已生效**再决定重试，不盲目重发。
- [x] 边界留痕（验收观察 a）：提交指纹＝draftMaterialRecord{filename,narration}，**不含文件字节**；超时失败后换同名同旁述但内容不同的图重试会复用 nonce 拿回旧项目（旧图）；仅限失败重试窗口，与「同稿」语义一致；加固可选指纹含内容 hash（后续决策）
- [ ] 清理 3 个 lock_wait 重复项（**用户跳过** #2，线上操作暂缓）
- [x] 代码修复方向：按方法放宽超时（create/set_asset_image 180s）＋create 幂等键 client_nonce（一轮 §7 已修；异步回执+轮询未采用，以 180s+幂等替代）
- [x] profile create/upload 的 >20s 构成（第三轮 #4 已完成，见 §12.3：主因＝慢上行传输＋每图串行视觉 LLM 读图；等锁非因素）

### 7.6 截图证据

12:28:45 第一次 alert：

![12:28:45 超时弹窗](case-5685c555d477-timeout-alert-1228.webp)

12:31:30 第二次 alert（可见提交输入区与 U1/U2 素材）：

![12:31:30 超时弹窗与输入区](case-5685c555d477-timeout-alert-1231.webp)

## 8. 附带观察：H1 场次标题 → 骨架抽空 → 分镜门误报镜号（2026-12-16 13:25 补记）

对象：`d223f252c659`（§7 的重复项之一，shaneson 归属）。快照 13:19:56（北京）：`status=gate`、`stage=分镜门`、`phase=gate_storyboard`、62%；`repairs=3`、`model_repairs=6`、`worker_exhausted=true`；`semantic_status=blocked`、`semantic_owner=script`；选项「根据建议修改 / 先用这一稿继续」。
闸门报告原文：**「无法从剧本抽出场次骨架，不能校验时长锁」**。
证据逐字件：[case-d223f252c659-script-storyboard-evidence.md](case-d223f252c659-script-storyboard-evidence.md)（剧本、分镜、关键锁）。
**未改动任何稿子或状态**；处置待用户决定。

### 8.1 用户之问与概念澄清

问：「分镜缺镜号，但镜号不是写在骨架上的吗？」
答：镜号确由骨架发，且**这份分镜的镜号没写错**；坏在骨架的上一层——剧本一个场次都没被抽出来，骨架为空。

两层骨架：

| 层 | 内容 | 产生处 |
|---|---|---|
| 场次标题 | `EP001-SC01｜…（0s - 25s）` | 模型写在剧本里 |
| 镜号 | `S01、S02…` | 骨架程序按场次编号：`Agents/workers/storyboard_skeleton.py:293`（`"id": "S%02d" % index`），分镜照抄 |

d223 分镜写 `## S01`、时长 2 —— 命名与命名空间都合规，**不是分镜漏写镜号**。

### 8.2 真实触发链

1. 闸门失败条件：骨架 `shots` 为空 **且** `duration_lock` 非空 → 报「无法从剧本抽出场次骨架」（`storyboard_skeleton.py:780-782`）。d223 `locks.duration_seconds=2`，锁在、骨架空。
2. 骨架为空的原因：`_scene_units` → `parse_script_scenes` → `_scene_blocks` 用 `_SCENE_HEAD = ^#{2,6}\s+`（`Agents/workers/script_skeleton.py:8`；合规标题正则 `_CONFORMING_HEADING` `:25` 同口径）。
3. d223 剧本唯一场次标题是**单个 `#`（H1）**：`# EP001-SC01｜内·窑坊·夜（0s - 25s）` → 不被认作场次标题 → 0 场次 → 0 镜。
4. 责任在**剧本格式漂移**（模型写成 H1）；3 次规则返修 + 6 次模型返修都没碰标题层级 → `worker_exhausted` 停门。

### 8.3 旁证与附带口径问题

- 同路线的 `5685c555d477` 现剧本也是 H1 标题，且同样在分镜门磨 7 轮（03:03:37–03:09:53 UTC）后才于 03:10:12 推进——**共性格式坑，非孤例**。5685 最终如何过门：事件标签只记阶段名，未记判据，**待查**。
- 口径不一致：标题 `（0s - 25s）`（模型按 brief 把第一幕写成 25 秒）vs 锁 `duration_seconds=2`。即便标题被认出，`_scene_seconds` 也会把时长按锁重分配——稿与锁从一开始未对齐。

### 8.4 处置选项（待用户决定）

1. **点名返修**：返修简报加「场次标题改 `##`」一项，改剧本一行，不动代码（最省事）。
2. 放宽解析器认 H1：需连带评估 `_CONFORMING_HEADING` 机检口径，影响面大。
3. 页面「先用这一稿继续」：可跳过，但时长锁无人校验，**不建议**。

### 8.5 待查

- [x] 5685 分镜门最终过门路径（第三轮 #6 已结：**STORYBOARD_KEEP「先用这一稿继续」跳过**，证据强指人工点选；非返修/非 restore，见 §12.4）
- [x] 剧本 worker 的标题格式约束为何没拦住 H1（第三轮 #6 已结：H1 同躲抽取＋格式扫描两张网，剧本门无最少场次底线→vacuous pass；提示词软推荐自带 H1 示例；返修只改点名项无门点名标题，见 §12.4）
- [ ] 与 §7 串联：重复项各自跑流水线，格式漂移概率 ×N；清理重复项可降低复发面（**用户跳过** #2）

## 9. 根因：立项锁把 mm:ss 误读成秒（2:55 → 2 秒）（2026-12-16 13:40 补记）

来源：用户现场结论「d223f252c659 完整复现线上问题：一段 2 分钟的任务，最终被切割成只剩下 2 秒」。
本地只读复现确认：**「2 秒」不是切割，是立项锁阶段把 `2:55` 误读成 2 秒**。未改代码、未碰服务器。
复现脚本：[case-duration-parse-repro.py](case-duration-parse-repro.py)（读 §6 逐字 brief，仓库根目录 `python3 docs/reviews/case-duration-parse-repro.py` 可重跑）。

### 9.1 复现输出（2026-12-16 13:40 本地）

```
explicit_duration_seconds = 2
_TOTAL_LABEL match = None
loose fallback match = '时长 2'
prepare_locks duration_seconds = 2
```

### 9.2 误读机制

| 步 | 位置 | 行为 |
|---|---|---|
| 严格总时长正则 | `locks.py:891` `_TOTAL_LABEL` | 单位**强制**（分钟/分/秒/s）；`2:55` 是 mm:ss 无单位词 → 失配（设计本意防「共4个」计数误读） |
| 宽松兜底 | `locks.py:931` | `时长` 标签、单位**可选**，在「**总**时长 2:55」内部匹配子串「时长 2」→ 抓分钟位 `2` |
| 单位归一 | `locks.py` `_norm_unit` | None → 默认「秒」→ 2 秒 |
| 静默填锁 | `locks.py:976-979` `prepare_locks` | track/source/model/aspect 齐备即自动填 `duration_seconds`，**不再问用户** |
| 时钟解析缺失 | `explicit_duration_seconds` 全函数 | 无任何 mm:ss 支持 |

### 9.3 连锁：把三层症状串起来

- 175 秒稿 → 锁 2 秒 → 剧本/分镜/提交全按 2 秒口径：5685 的模型按锁写了 `（0s - 2s）` 剧本。
- d223 的模型按 brief 幕时间码写 25 秒第一幕，与 2 秒锁对撞 → **§8 的骨架/分镜门症状是本根因的下游**。
- 与 §1 为两个独立 bug 叠加：解析 175→2；钳位再把分镜 2→提交 4。
- 「2 秒」与路线窗无关：happywan-45 的窗是 45 秒，产不出 2；错在锁的源头解析。

### 9.4 修复方向（待用户决定，未改代码）

1. `_TOTAL_LABEL` 增加 mm:ss 时钟解析（`2:55` → 175）。
2. 兜底正则加负向后顾禁配「总时长/全长」内部；或数字后跟 `:` 时拒绝无单位读取。
3. 回归测试：把本 brief 钉成 fixture，断言 175。

### 9.5 待查

- [x] 盘点同族误读：其它 mm:ss / 「X分Y秒」写法是否也被兜底正则抓错（二轮 §3 已修）
- [x] 填锁路径遇未识别时钟格式是否应回落到提问，而非静默抓数字（一轮冒号守卫已回落提问）
- [x] （验收新观察）「总时长 2:55:99」→175：非法第三段被时钟分支忽略、按 mm:ss 前缀读取（二轮 §3 已拒整→None）
- [x] 边界留痕（验收逐条属实，钉于此）：裸「时长 2:55」→None 回落提问；`parse_duration_answer("2:55")`→None；秒位需两位（「2:5」→None）；「共 3:20」→200；「X分Y秒」丢秒（见上条）
- [x] （第二轮 fix-duration-family 新发现，**第三轮 #5 已裁决修复**）混合单位「2分55s」→175（秒位扩认 s）；「总时长 2:55:」尾孤冒号→None（时钟尾随畸形拒整）；多时长最左优先「90秒 2分55秒」→90（既有约定保留，非 bug）；「1.5分30秒」→120（正常保留）。
- [x] （第二轮验收补充，预存罕见畸形，**第三轮 #5 已裁决修复**）「总时长 2:55:aa」→None、「总时长 2:5599」→None（时钟 lookahead 收紧 `(?![\d:：])` 拒整）。措辞精确化：尾孤冒号/混合单位/最左三条实为**预存行为**，非新引入。

### 8.6 口径发现（fix-h1-skeleton 中期报告，2026-12-16 13:5x，lead 已裁决）

放宽解析器后骨架可抽出（1 场次、S01 按锁 2 重分配），但**证据分镜原文**过机检仍报两条**真锁失败**（非 H1 误报）：

1. `S01 资产锁被改写`：证据无资产对照表，骨架回退 `extract_asset_catalog(剧本)` 合成 图1/图2/图3；分镜只写 图1，图2 → 不等。
2. `S01 对白原文被改写`：骨架把整场 5 句台词 join 成锁定槽（且混入被误当对白的「情节：」「视觉基调：」字段行——`_SKIP_DIALOGUE` 第二真源漏登记，extensibility 注册表认得它们）；分镜只写第 1 句且加表演注记 → 包含判定不过。

生产路径（`Agents/workers/storyboard.py:222-225`）先 `restore_storyboard_locks` 再机检：restore 把对白/资产/时长回写为骨架值后 `failures==[]`。
**lead 裁决**：验收口径＝骨架误报消失＋restore 后 `failures==[]`＋原文不再报「无法抽出骨架」；原文两条真锁失败钉进测试与报告。**不放宽**资产/对白锁语义。另授权分离的一致性修复：`_SKIP_DIALOGUE` 按注册表补登记字段行（只补字段名，不改判定语义）。
连锁备注：解析器修复后剧本门对 d223 会报「场次时段合计 25 秒，锁定为 2 秒」——§9 锁误读的下游真问题，归 fix-duration-parse，集成时复核。
另（验收观察 a）：d223 剧本门还报「出声说话人『瓷杯自述』未出现在出场名单」——证据剧本真内容差异（与 p35 案例同族），与 H1 修无关，留痕不修。

## 10. 修复工程留痕（Agent Teams，2026-12-16 13:45 启动）

组织：lead 负责分析定位与集成；每个问题一个**修复子Agent**＋一个**独立验收子Agent**（验收不改代码，只证伪/证实）。
基线排除：开工前工作区已有未提交修改 `docs/hint-contracts.md`、`end/http_transport.py`、`tests/test_introspect.py`——非本次修复产物，验收 diff 范围排除。
测试门禁：`scripts/run_tests.sh`（离线 1~5 层）；定向用 `python3 -m pytest`（conftest 隔离 .env）。
硬约束：不碰服务器/不部署/不改 data/；不 commit（lead 集成）；文件所有权互斥，越界需求上报 lead。

| 问题 | 修复子Agent | 文件所有权 | 验收子Agent | 结论 |
|---|---|---|---|---|
| §9 mm:ss 误读 | fix-duration-parse | locks.py、tests/test_case_duration_parse.py | accept-duration-parse | **PASS**（14:01） |
| §8 H1 骨架抽空 | fix-h1-skeleton | Agents/workers/script_skeleton.py、storyboard_skeleton.py、tests/test_case_h1_skeleton.py | accept-h1-skeleton | **PASS**（14:24） |
| §1 路线身份钳位 | fix-route-clamp | end/workflow_from_spec.py、board_shots.py、comfy_loop.py、image_node.py、rerun.py、revise.py、script_review.py、packing_gate.py（仅注释）、tests/test_case_route_identity.py（render_loop/pack_resolver 实测无需改） | accept-route-clamp | **PASS**（14:42，机制修正见 §6.1） |
| §7 超时×重复立项 | fix-rpc-timeout | front/rpc.js、front/app.js、end/server.py、tests/test_p3_ui.py（仅同步被钉断言）、tests/test_case_create_idempotency.py | accept-rpc-timeout | **PASS**（14:13） |

所有权冲突预案：`clip_limit` 定义在根 locks.py（§9 领地）；§1 若需改它，上报 lead 协调，不越界。
集成：四路验收通过后 lead 跑全量门禁并复核总 diff，结果回填本表与 §10.1。
分支决策（用户 2026-12-16 13:46）：修复继续在 `dev-server` 工作树进行；**以后 dev-server 取代 main 作主分支/部署源**，见 [docs/branch-policy.md](../branch-policy.md)；部署脚本切换待后续任务，本次未动。

### 10.1 验收与集成结果（待回填）

- **§9 PASS**（accept-duration-parse，2026-12-16 14:01）：diff 仅 locks.py +28/−8 与新测试；31 项独立探针 0 失败；复现关键行 175；新回归 16 passed；存量超集 30 文件 539 passed/1 skipped（skip 归因预存环境）；语义审查：时钟锚定总时长标签、`(?<!总)`＋冒号守卫纵深防御有效（空格拆标签绕过后顾仍被冒号守卫兜住）；5 条残留边界属实非阻塞；新观察「2:55:99→175」已入 §9.5。
- **§7 PASS**（accept-rpc-timeout，2026-12-16 14:13）：diff＝rpc.js +15/−1、app.js +29（两 hunk 均 nonce）、server.py 单 hunk +71；原主体 `_create_project_once` 与 git HEAD **逐字节 122 行 IDENTICAL**；test_p3_ui.py 未改；定向 42+248=290 全绿；web+manifest PASS；独立 node 探针 8/8+18/18（指纹 9 维逐维证敏）；独立后端 6 用例（临时 tests/test_accept_tmp_rpc_probe.py 跑完已删，已声明）：跨 owner 反例走完整分发（B 用 A 的 nonce 得 B 自己的新项目）、4 路并发同键单项目、在飞条目不被淘汰、首发失败唤醒 follower 并真正再建、129 字符→400；缺键旧客户端/小程序零影响；6 条残留风险属实。非阻塞观察 a（指纹不含文件字节）已入 §7.5。
- §8 / §1：待回填。
- **§8 PASS**（accept-h1-skeleton，2026-12-16 14:24）：diff＝script_skeleton +10/−2（仅两正则层级＋注释，形状谓词零改动）、storyboard_skeleton +7/−0（仅 _SKIP_DIALOGUE 补 15 字段名）；44/44 独立探针过六条裁决口径；锁语义未放宽经行为反证（restore 稿改资产仍红、对白只写首句仍红）；对账测试 monkeypatch 转红实证；16 新＋473 定向＋493 批量×2 全绿；**全量 tests/ 3126 passed/12 skipped/0 failed（403s，四路修复共存）＝集成基线**。flaky 归因独立复核：**预存并发/时机 flake**（单跑×2 绿、回退对照绿、fixture 纯散文、server.py diff 仅 create hunk、resume_agent_tasks 零改动）——修复者「兄弟改 server.py」假设不成立，表述已纠。残留 6 条属实；观察 a（瓷杯自述不在出场名单）入 §8.6。
- **§1 PASS**（accept-route-clamp，2026-12-16 14:42）：机制修正独立证实——旧版 `_clamp_duration` 隔离 exec：locks 齐全仍 2→4（4s 下界），丢 locks 只影响上界（45→30，另一事故）；49+21 项独立探针全过（含 route-str/route-dict 两形、越窗上界保留、无锁+report 只报不改数、21 调用点间谍）；19 新＋696 核心＋716 批量全绿；diff 8 文件 167+/51−，render_loop/retouch/intake/gate_policy/stage_gates/end/locks/pack_resolver 零 diff；G1 下界实在 `end/packing_gate.py:713 effective_unit_min=max(unit_min,4)` 未动，与提交侧非 strict 分支互斥自洽。
- **flaky 最终归因**（accept-route-clamp 隔离实验）：预存**测试隔离缺口**——test_script_accept 只 patch ai_client/Popen，未 patch critic 路径（Agents.text.complete_text→invoke_text→responses_client），经 load_dotenv 读未跟踪 .env 真实 key 发真实网络调用（50-80s）撑大 Event.wait 时序窗；纯净 HEAD 无 .env 稳绿 3.3s、带 .env 51s、带 .env+并发负载复现红。**与四路修复无关**；后续另开测试隔离任务。
- 集成复核清单（lead）：① ~~flaky 归因~~ 已结（上条）；② §9 落地后 d223 真实锁=175，剧本门「25 vs 175」属内容真差异（剧本只写第一幕），非解析 bug；③ 全量门禁集成重跑（结果见下）。

### 10.2 后续任务清单（非本轮，待用户排期）

1. test_script_accept 测试隔离：patch critic 网络路径／隔离 .env（flaky 根因）。
2. §7 加固可选：nonce 存 sessionStorage（整页刷新不丢）；提交指纹含内容 hash（失败重试换图边界）。
3. §9 同族盘点：「X分Y秒」丢秒、「2:55:99」前缀读、parse_duration_answer 时钟作答。
4. 口径文档：G1 门（strict 判红返修）vs 提交侧（非 strict 按稿面）两口径；提示词/返修文案仍推荐 ## 与机检认 H1 的层级差。
5. 分支策略落地：部署脚本切换 dev-server（docs/branch-policy.md）；main 回灌另行决定。
6. 服务器侧：修复未部署（本轮只改本地）；线上 4 个重复项目与停门项目待用户决定清理/重跑。
7. （1b 验收新发现）C 组不装 offline_guard 的桥接测试预存触网缺口：**test_escalate_route 16/16 全触真实供应商边界**（socket 级探针阻断取证 21 次：escalate 16/repair_rules 3/storyboard_asset_prompt 2/stage_loops 0）——与 test_script_accept 同族，建议并入测试隔离后续任务；非 1b 阻塞。

### 10.3 集成验收（lead，2026-12-16 14:55）

- **全量门禁** `scripts/run_tests.sh` 离线 5 层全 PASS（exit 0）：manifest 44 methods 一致；backend **3126 passed / 12 skipped**（397s）；web 8 checks；mini-static 8 组；mini-e2e **82 PASS / 0 FAIL**。与 §8 验收基线一致。
- **总 diff 复核**：17 文件 335+/66−，其中预存 3 文件（docs/hint-contracts.md、end/http_transport.py、tests/test_introspect.py）**排除于提交**；修复 14 文件＋4 新测试＋7 文档留痕，与 §10 所有权表逐文件吻合，无越界混入。
- **关键 hunk lead 亲复核**：locks.py 时钟分支锚定总时长标签＋`(?<!总)`＋冒号守卫；rpc.js 按方法超时表（看门狗语义保留）；server.py 幂等包装（锁外执行首发、失败清键唤醒等待者、有界淘汰只清已完成、owner 隔离）；workflow_from_spec 仅非 strict 下界替换（上界 clip_limit／strict／4s 占位未动）。
- **集成提交**：dev-server 本地提交（只含修复＋留痕）；**未 push、未部署**；服务器与线上数据零改动。

## 11. 第二轮修复工程（后续清单 1–5，2026-12-16 16:45 启动）

用户决策：第 6 项（线上重复项目/停门清理）**跳过**；1–5 按老方法修复（lead 分析定位 → 子AgentA 修 → 子AgentB 独立验收）。
基线：第一轮集成提交 `88b0adc`；预存 3 处未提交修改继续排除。

| 项 | 修复子Agent | 文件所有权 | 验收子Agent | 结论 |
|---|---|---|---|---|
| 1 test_script_accept 隔离 | fix-test-isolation | tests/test_script_accept.py | accept-test-isolation | **PASS**（17:0x，55s→3.2s） |
| 1b offline_guard 同源缺口（lead 新增） | fix-offline-guard | tests/offline_guard.py | accept-offline-guard | **PASS＋RATIFY**（17:14） |
| 2 nonce sessionStorage＋指纹内容 hash | fix-nonce-hardening | front/app.js、tests/test_case_nonce_hardening.py | accept-nonce-hardening | **PASS**（17:1x） |
| 3 mm:ss 同族（复合单位/非法第三段/时钟作答） | fix-duration-family | locks.py、tests/test_case_duration_family.py | accept-duration-family | **PASS**（17:2x） |
| 4 两口径文档＋返修文案对齐 | fix-caliber-docs | script_skeleton.py:937 文案、docs/packing-calibers.md、tests/test_case_heading_copy.py、tests/test_hint_contracts_script.py（唯一存量同步） | accept-caliber-docs | **PASS**（17:04） |
| 5 部署脚本切 dev-server | fix-deploy-branch | scripts/deploy-dev-server.sh、deploy-main-to-server.sh、docs/branch-policy.md | accept-deploy-branch | **PASS**（16:5x） |

lead 裁决摘要：① 只补测试侧离线守卫（critic 网络边界桩），不改业务代码；② 非加密 hash（现网无 crypto.subtle）、sessionStorage per-tab、不可用回落内存；③ 复合单位 N分M秒→N*60+M、非法第三段拒整回落提问、parse_duration_answer 接受裸时钟；④ G1/提交两口径**代码保留**，只对齐 :937 文案＋新建口径文档；⑤ 默认 ref=dev-server 已提交代码（worktree），wrapper 保留文件名改语义，**验证严禁真部署/联系服务器**。
lead 追加裁决（1b）：fix-test-isolation 发现 tests/offline_guard.py 拦不到 httpx responses_client 的同源缺口 → 纳入本轮：守卫栈补 responses_client AssertionError 守卫，默认守、自桩内层优先；消费方普查清单进报告；误伤消费方不改、报 lead。
lead 对 1b 偏离的追认：一刀切 side_effect 实测误伤 test_agent_layout 3 条合法自桩（client≠None 直通、无网络）；fix-offline-guard 按裁决逃逸 clause 改**直通守卫**（client=None 守死／client≠None 镜像工厂直通＝显式自桩放行），消费方零改动——**追认通过**，待 accept-offline-guard 独立复证偏离必要性。

### 11.1 验收与集成结果（待回填）

- lead 集成待办（第二轮）：① ~~deploy-guide 同步~~ **已完成**（lead 亲改 L32-43：dev-server 部署源、裸调默认已提交代码、需本地 dev-server 否则 --ref origin/dev-server）；② 脚本改动须随集成提交进 dev-server 才会在部署生效；③ 行为变化周知：裸调 deploy-dev-server.sh 不再带未提交改动。
④ ~~v=99 缓存号 bump~~ **已完成**（lead 亲改：index.html:237 v=99→v=100＋**7 处钉桩同步**——test_front_auth.js:296、test_chat_column_scroll.py:85、test_trace_list_display.py:106、test_draft_material_labels.py:342、test_job_steps.py:58、test_chat_media_display.py:55、test_canvas_output_status.py:229；验证 28 passed＋web 层 PASS）。
- **§5 PASS**（accept-deploy-branch）：3 文件 +28/−20；逻辑段（worktree/rsync/ssh/docker/dry-run/参数解析）与 HEAD **逐字节 IDENTICAL** 仅移位；11 例独立干跑（裸调/--ref main/sha/非法/空/restart-only/dry-run/单分支 clone 三例）全符合，未提交标记部署源=0；wrapper "$@" 透传与显式 --ref 覆盖保留；--dry-run 的 rsync -n 仍连服务器（自报准确）、--restart-only --dry-run 纯 echo 不连；单分支 clone 无本地 dev-server 时裸调失败、--ref origin/dev-server 可绕过（实证）；deploy/deploy.sh 与 dev-host-lib 零 diff。残留：deploy-guide L32/L35/L41/L42 写 main＋**L43 裸调描述双重过时**（lead 同步）；脚本未提交（lead 集成提交）。
- **§4 PASS**（accept-caliber-docs，17:04）：script_skeleton 仅 :937-938 文案 hunk、判据零改动；502/502 独立探针（合规 5 形状×H1~H6 不点名、坏形状点名且新标记齐、机检⇔文案逐层对账、Segment 分支不回归、两口径行为 G 组证实）；文档行号抽查 22 处全一致；render_loop/packing_gate/workflow_from_spec 零 diff（裁决④代码保留证实）；57/132 passed、10 skip 归因预存 fixture。非阻塞留痕：修复者自报「7 测试」实为 6（计数笔误，覆盖无缺口）；自报 211/286 为更大超集口径，以验收指定命令 57/132 为准；旧文案历史引用实在 :1185（自报 :1184 偏 1 行）。
- **§1 PASS**（accept-test-isolation）：diff 纯增 41/0 三 hunk；单跑×2 3.07/3.22s、批量×2 3.43/3.45s、1b 落地后最终态复跑绿（对比基线 55.12s ≈17×）；key 置空等效对照行为一致；语义保真反证：注入 blocking revise 时 seam 返修循环×3 真实传播（桩非死代码、链活着）；ScriptAcceptTest 守卫触发 0 次属实。**措辞精确化**：mock 机检为阶段门权威（stage_runner.py:3999），blocking critic 不翻最终门——第二判红源主因是**额外真实网络轮次的时延**撑大 wait_until_idle(30)，非「blocking 翻门」。残留属实：role-blind 桩（显式判红保证只在 ScriptAcceptTest）；from-import 绑定不受模块属性 patch 影响（test_text_route.py:11，供 1b 普查参考）。
- **§2 PASS**（accept-nonce-hardening）：app.js +95/−1（4 物理 hunk/2 逻辑区）；35/35 独立探针（FNV-1a 向量＋BigInt 模 2^32 交叉实现 53 串全等；刷新恢复/成功清除/换内容换键/同字节复用；**hash 不进 create 载荷**顶层 12 键/materials 行 3 键；三种不可用回落跑完整 startBrief；10 种损坏条目清理；128 收/129 拒对齐服务端）；升级窗口「至多一次重复」实证；51 passed＋web PASS；无 crypto.subtle/randomUUID 依赖；hash 实测 ≈40ms/MB（自报 50 偏保守）。非阻塞微观察：空串条目加载期不 removeItem（下次写覆盖，无功能影响）；单 pending 槽不回溯旧键；**复制标签页共享 sessionStorage→服务端 (owner,nonce) 去重兜底**（per-tab 方案固有边界）；长度前缀为 base64 文本长（修复者注释准确）。v=99 待办确认（index.html:237＋test_draft_material_labels:342）。
- **§3 PASS**（accept-duration-family）：locks.py +61/−18 恰 4 hunk 全在时长解析区、无 clip_limit 混入；end/locks shim 零 diff 且同一性证实；85/85 独立探针（三裁决×多标签/全角/空格、守卫反例全列、prepare_locks 受益）；正则组号直检（时钟 1/2/3、复合 4/5、简单 6/7）＋复合先于简单＋负向前瞻含全角；39 passed＋超集 591/1（skip 预存 feed.md）；repro 175。**HEAD 对照证实改动面恰为三裁决**（2:55:99 175→None、三处复合→175、parse 裸时钟 None→175），其余行为零变化。新边界四条属实入 §9.5；验收另补两条预存罕见畸形（2:55:aa／2:5599）入 §9.5 待裁决。
- **1b PASS＋RATIFY**（accept-offline-guard，17:14）：offline_guard +22 纯增；47 消费方独立复核零 diff（仅预存 test_introspect）；**偏离必要性独立复证**：一刀切形→test_agent_layout 3 failed／交付直通形→3 passed；7/7 语义探针（守死/直通可用/桥接端到端/uninstall 恒等恢复/内层自桩优先/load_dotenv+OpenAI 计数 0/install 幂等 LIFO）；964/1/0＋C 组 4 文件 55/0（socket 级阻断防触网取证）。critique() 吞 AssertionError→revise-note 四处属实（确定性离线）。**新发现**：test_escalate_route 16/16 触真实边界（C 组预存缺口最重）→ §10.2 项 7。lead 追认直通守卫（镜像 graph.py:97-98）。
- **lead 集成动作（第二轮）**：v=99→v=100＋7 钉桩同步（28 passed＋web PASS）；deploy-guide L32-43 同步；全量门禁与提交见下。
- **第二轮集成验收（lead，17:24）**：`scripts/run_tests.sh` 离线 5 层全 PASS（exit 0）——manifest 44 methods；backend **3157 passed / 12 skipped**（291s；较一轮 +31＝duration_family 23＋heading_copy 6＋nonce_hardening 2）；web 8 checks；mini-static 8 组；mini-e2e 82/0。总 diff 22 跟踪文件 309+/60−＋4 新文件，逐文件归因与 §11 所有权表吻合；预存 3 文件排除于提交。lead 亲复核 hunk：offline_guard 直通守卫镜像 graph.py:97-98、locks 复合/时钟/负向前瞻组号序。集成提交 dev-server（只含二轮修复＋留痕＋v=100），未 push、未部署。

## 12. 第三轮：剩余开放项（2026-12-16 17:3x 启动）

用户决策：除 **#1 线上部署重跑**、**#2 线上重复项目清理**（均暂缓）外，其余开放项全做。lead 分析定位＋子AgentA 修＋子AgentB 验收（研究项单 Agent）。

| 项 | 负责 | 所有权/方式 | 结论 |
|---|---|---|---|
| #3 C组触网隔离 | fix-cgroup-isolation ＋ accept-cgroup-isolation | tests/test_escalate_route/repair_rules/storyboard_asset_prompt/stage_loops.py（install_worker_bridge→offline_guard＋canned accept） | **PASS**（17:47） |
| #5 罕见畸形时长 | fix-malformed-duration ＋ accept-malformed-duration | locks.py＋tests/test_case_malformed_duration.py（2分55s→175；时钟尾随畸形拒整） | **PASS**（17:5x） |
| #4 >20s profile | research-create-profile | 只读＋离线测量（隔离 tmp，不污染 data/不连服务器） | **已完成**（§12.3） |
| #6 历史考古 | research-5685-history | 只读（服务器 cat/ls/grep/psql SELECT 零写＋本地代码考古） | **已完成**（§12.4） |
| #7 main 回灌 | **lead 亲自** | 独立 worktree merge，不 push | **已完成** |
| 销账陈旧 checkbox | **lead 亲自** | §5/§7.5/§8.5/§9.5 已修项勾 [x]，跳过/进行中注明 | **已完成** |

### 12.1 lead 亲自完成项

- **#7 main 回灌**：main↔dev-server 分歧（main 独有 4 提交含 `c237417 FEED_TO_PRO_UI=false`；dev-server 独有 6）。在独立 worktree `/tmp/aivideo-main-backfill` 检 main、`merge --no-ff dev-server`：冲突仅两个 deploy 脚本（main 旧策略 vs dev-server 新策略），按 branch-policy 取 dev-server 版（`checkout --theirs`）；`front/app.js` 自动合并**同时保住** main 的 `FEED_TO_PRO_UI=false`(:84) 与 dev-server nonce 加固。无残留冲突标记、bash -n OK。merge commit **`9e212c7`**；dev-server 未受扰动仍 `d59a7aa`；worktree 已清理；**未 push**。branch-policy.md 已更新回灌落地。
- **销账**：§5 调用点/alias_of、§7.5 代码修复方向、§9.5 盘点/填锁回落/2:55:99/两条待裁决 → 勾 [x]；#1/#2 相关与 #4/#6 进行中项保留 [ ] 并注明。

### 12.2 子Agent 验收与集成结果（待回填）

- **#3 PASS**（accept-cgroup-isolation，17:47）：4 文件 +47/−16；offline_guard/worker_model/test_script_accept/业务代码零 diff；probe_guard 21/21（install 超集＋幂等早退＋LIFO 恒等恢复＋depth 配平＋双 uninstall 安全；stage_loops 调用时 import 使 complete_text patch 生效、0 桥接 critic）；**独立零触网取证**：非本地 connect/DNS/OpenAI/httpx 构造全 0、守卫 fail-closed 触发 0、downgrade 0、canned accept 轮=21 全==_CRITIC_ACCEPT，逐文件对账 escalate 16/repair_rules 3/storyboard 2/stage_loops 0 与基线 21 次触网精确吻合；55 passed＋回归 36 passed；**语义保真反证** STUB_IS_LIVE=True（blocking 模 critic 轮 16→20、裁决 6→31 真实传播，证伪死代码；最终门由 mock 机检把守 blocking 不翻门）。非阻塞：回环计数口径差异（修复者自报 6 次，验收实测 2 connect＋2 DNS 全 127.0.0.1:8791，不影响零非本地 egress 结论）。
- **#5 PASS**（accept-malformed-duration）：locks.py +10/−9 恰 3 hunk 全在时长解析区 L907–996、无 clip_limit 混入；parse_duration_answer fullmatch 未改；end/locks shim 零 diff 四符号同一性实证；新测试 31×4 类；**独立探针 102 案×2 路=204 检查 0 失败**（四裁决＋守卫全列）；**HEAD 对照独立更大语料复证**：3260 输入×2 函数=6520 比较（含 1999 fuzz，大于修复者 807/1614 口径），1110 差异=族A 复合 s/S 182＋族B 时钟尾随拒整 922＋B* 6，**0 未分类 0 第三族**，legal/guard 输入 0 差异；B* 6 条逐条人工复核＝拒整后按既有搜索序回落读文中另一合法时长（属族B机制非第三族）；70 passed＋严格 import 29 文件 565/1（git archive HEAD 隔离树改前基线直接复证同值）＋含新测试 30 文件 582/1；repro 175。非阻塞留痕 5 条：大写 S 不对称预存保留、边界 d 措辞精确化（1:02:55:30/2:55:55:99 HEAD 已拒，本轮新增拒 2:55:55:/1:02:550）、B* 回落交互、计数口径、2分钟55s HEAD=120 非 None。
- **第三轮集成验收（lead）**：见 §12.5。

### 12.5 第三轮集成验收（lead，17:58）

- **全量门禁** `scripts/run_tests.sh` 离线 5 层全 PASS（exit 0）：manifest 44 methods；backend **3188 passed / 12 skipped**（243s；较二轮 +31＝malformed_duration 31 新测试）；web 8 checks；mini-static 8 组；mini-e2e 82/0。
- **总 diff 归因**：#3 四测试（escalate_route/repair_rules/stage_loops/storyboard_asset_prompt）＋#5 locks.py/新测试＋lead 文档（branch-policy 回灌更新/案例 §12）；预存 3 文件（hint-contracts/http_transport/test_introspect）排除于提交。lead 亲复核 #5 locks hunk（时钟前瞻 `(?![\d:：])`＋复合秒位 `(?:秒|s)` 三处）与 #3 offline_guard 改造归因。
- **集成提交** dev-server（只含三轮修复＋留痕）；**未 push、未部署**。main 已在 #7 回灌至 `9e212c7`（含一/二轮），三轮新提交如需同步 main 另行 merge（branch-policy）。
- **三轮合计**：12 修复/研究子Agent＋8 独立验收子Agent（#3/#5 各 fix+accept，一/二轮 10 修复 10 验收），零越界、零服务器写操作、零 data/ 污染。
- **仍开放（用户暂缓/待裁决）**：#1 线上部署重跑、#2 线上重复项目清理（暂缓）；可选后续——多图读图并行化（#4）、剧本门「至少一场」底线机检（#6）、上传独立通道/异步回执（§7.5 治本）。

## 13. 全量含真实模型测试（2026-12-16 19:49–20:13，用户要求「文本流程不被机检卡住」）

命令 `scripts/run_tests.sh --real`（job bash-ed025c692cc64139）；preflight 真实连通 OK（qwen3.8-flash 1.5s）。止于 feed，不出图/出片（harness 既定）。

**离线 5 层全 PASS**：manifest 44；backend **3188 passed/12 skipped**（253s）；web 8；mini-static 8 组；mini-e2e 82/0。三轮修复离线全绿。

**真实层：harness exit 0（汇总显示「real PASS/全部通过」具误导）——实际 3 案例文本流程全卡在剧本门，按用户标准未达标。** `real_flow_check.py` 对案例门失败不抛错、照常 exit 0，故「real PASS」仅表示 harness 没崩，不代表文本流程过门。

| 案例 | 剧本门结果 | 根因（真实模型写稿内容错误） |
|---|---|---|
| 962f81776136 眼睛先下班(60s) | 停：时长 75≠60 | SC03/SC04 时间段重叠（均 45-60s），逐场相加 75；重写 1 次未改对 |
| 93874d8761e6 红白喜事(120s) | 停：语义 continuity 阻断 | 时长其实对(120=120)；保镖/律师在出场名单但正文未描写（语义审查非机检） |
| 2f666ecb4f77 丝路新通(无角色60s) | 停：时长 90≠60＋场次缺出场 | 模型写成多 EP 混乱结构(EP001/002/003/004)、时间段重叠相加 90；EP002/003/004 三场漏写「出场：」行 |

**非三轮修复回归（坐实）**：① 三案例场次标题全 `##`(H2) 非 H1 → §8 H1 修复不涉；② 时长锁显式 60/120，不走 §9/§3/§5 brief 解析；③ `git diff 88b0adc^..HEAD -- script_skeleton.py` 仅 H1 正则＋:937 文案，**时长合计门:951/出场门:966 零改动**。

**「卡死」辨析**：未发生 max_chain=40 无限空转——harness 每案例剧本门限 1 次额外重写、2 步即有界停止（非死循环）；但文本流程**被门卡住没过**（blocked，非 spinning）。用户标准「不被机检卡住」按 blocked 解读＝未达标。

**定性**：真实模型内容质量问题（重叠时段/漏出场/出场-正文不一致）＋剧本门 1 次重写预算不足以纠正——**预存问题，与本案三轮修复无关**。是否 pursuit（提示词约束模型别写重叠时段/漏出场、或加重写预算、或重跑看非确定性）待用户决策；本轮仅跑测＋定位，未改码。

### 13.1 根本原因（用户洞察「三个是同一个问题」，lead 定位坐实）

**一句话：剧本「首写提示词」与「剧本机检」之间存在场次结构契约缺口——机检把场次当成总时长的一个精确划分来卡，但首写从没把这个划分契约告诉模型；模型即兴写场次必然违约，而返修又被「只改点名项/结构只读」锁死无法重排场次，于是任何首写结构错误都变成永久卡门。**

**机检侧要求的结构不变量**（`Agents/workers/script_skeleton.py:940-966`，三轮未改）：
- ① 时长合计：`total = sum(每场 duration)`，`total != 锁` 即报「场次时段合计 X 锁定 Y」——**sum-based，隐含「场次是时间轴的连续、不重叠划分」**。
- ② 每场出场：`characterless = 全片无真实出场 且 无角色对白` 才豁免；否则每场必须有「出场：」。
- ③ 出声说话人 ⊆ 出场名单（`scene_speaker_cast_issues` blocking）。

**首写侧给的契约**（`format_script_skeleton` scenes-空分支，首写骨架无已确认场次）：只给「场次标题锁定格式示例 `## EP001-SC01（0s-15s）`＋DURATION_TARGET＋每场要有出场」，**没有场次数、没有每场时长预算、没有「起止秒连续不重叠、逐场相加=总时长」**。提示词甚至明说「还没有已确认的场次结构…可在正文里写出结构」→ 模型自由发挥场次划分。

**三案例＝同一契约缺口的三种违约**：
- 962：SC03/SC04 时段重叠（均 45-60s）→ 逐场 sum=75≠60（违约①；时间轴其实 0-60 是对的，但多写了一场重叠）。
- 2f666：多 EP 混乱＋时段重叠 sum=90≠60（违约①）；且部分场把景物列成「出场」使 `any_real_cast=True`→`characterless=False`，触发**全场**出场要求，而 EP002/003/004 漏写「出场：」（违约②）——无角色豁免因「有的场写了出场」而失效。
- 93874：时长对（120=120），但出场名单含正文未描写的保镖/律师（违约③，语义 continuity）。

**为何卡住修不掉**：返修简报「机检没过。只改点名的失败项，没有点名的段落原样保留」（`Agents/worker.py:429`），与「结构只读不得增删」互斥（:431 注释明示 F1 机制）——**无法合并重叠场、无法跨场补出场、无法重排 cast**，故结构错误在 1 次重写预算内必然修不掉 → 停在剧本门。

**非三轮修复回归**：`git diff 88b0adc^..HEAD -- script_skeleton.py` 仅 H1 正则＋:937 文案；时长合计门/出场门/format_script_skeleton scenes-空分支/worker.py 返修约束**零改动**。契约缺口预存。

**修复方向（待裁决，未改码）**：a) 首写注入**确定性场次-时长骨架**（按锁时长/段缝预切场次、给每场起止秒预算，模型只填内容）——治本，消除即兴划分；b) 首写提示词**补划分契约**（场次数/每场时长/连续不重叠/sum=总时长/每场出场/cast⊆正文）——轻量；c) 返修**放开结构重排**（允许合并/增删场）——解「修不掉」，但与「结构只读」纪律冲突需权衡；d) 机检时长改**时间轴跨度**而非逐场 sum（容忍重叠）——放宽口径，慎用。推荐 a 或 b。

### 13.2 option a 首版修复＝生产死代码（accept-scene-skeleton 抓出，lead 核实，FAIL）

fix-scene-skeleton 首版离线全绿（3215 passed、判据零改、planned 隔离、27 新测试），但**预切骨架在真实生产首写根本没发给模型**——死代码。三方证据（验收）＋lead 亲核：
- **接线断点**：`Agents/workers/generator.py:188 opening_or_fallback(state, fallback)` opening 非空即返回 opening、**丢弃 fallback**；生产 `end/stage_runner.py:_produce_script`→`_script_suite_brief`（恒非空）作 opening 传入 `run_script_loop` → 唯一首写注入点 `_first_write_user`（含 `_with_skeleton`/预切）**永不执行**。`_script_suite_brief` 只有场次格式文案、无预切骨架。
- **证据**：真实重跑 962 trace 0002（首写）user 消息无「当前剧本骨架/首写预切场次骨架」任何文本；离线 probe_wiring 复现（opening 非空=生产形状→首写无骨架；opening 空=回退形状→含预切）；`generator_messages`（27 测试钉的 API）生产零调用、仅测试消费。
- **含义**：962 本次真实重写过剧本门是**模型非确定性＋既有路线卡引导**，非预切功劳。首版 27 测试钉单元函数＋测试专用 API，**没钉生产接线**——「离线绿≠生产生效」的典型教训。
- **处置**：叫停真实重跑止损；返工把预切接进 `stage_runner._script_suite_brief` fresh 首写（注入点 lead 已定位），再重新验收（含真实重跑）。
- **验收终报确认**（accept-scene-skeleton）：离线各项 PASS（判据逐字零改 42 函数、planned 隔离 54 检查＋1136 次 HEAD 行为比对 0 差异、3215/12/0）；生产接线 FAIL 三方证据坐实。962 部分重跑止于 storyboard 入口、无 max_chain 空转、过门归因非预切（模型自发 2 场×30s 跟路线卡）。非阻塞 F-A/F-B（restore whitespace/EP 归一窄边，门 verdict 0 差异）、F-C（test_feed_dialogue_noise 硬依赖可变 harness 输出无 skip 守卫）、F-D（锁值无上限理论）。
- **重验收陷阱（务必）**：`stage_runner:2913 prior_draft=_read(剧本.md)`——真实重跑前**必须先移出 3 案例旧文件夹**（output/real-flow-check/<pid>），否则旧稿成 prior、首写预切注入失效→误判返工无效。改前基线存档 /tmp/accept_scene_skeleton/before/。移出后 test_feed_dialogue_noise 会因缺 962 feed.md 而 fail（F-C），离线全量前需恢复或单独排除。

### 13.3 返工接线＋重新验收（fix-scene-wiring / accept-scene-wiring，PASS）

**返工**：`end/stage_runner.py _script_suite_brief` +20/−1，fresh=not(revise/repair/rewriting/script_from) 且正整数时长锁→追加 `format_script_skeleton(script_skeleton({locks,draft:""}))`（判定委托 _planned_duration 单一真源）；repair/精修/script_from 不注入；`_script_brief` 核实为零调用死代码未注入。新接线测试 17（钉生产接线非单元）。离线全量 **3232 passed/12 skipped**（3215+17）。

**真实重跑逐案例（重跑前已移出旧文件夹避 prior_draft 陷阱；qwen3.8-flash，text.complete 59 次）**：

| 案例 | 首写trace含预切 | 模型按预切 | 剧本机检 | 语义门 | 到达阶段 |
|---|---|---|---|---|---|
| 962 (60s) | ✅ | specialist 4×15，**director 合并改 2×30**（sum=60 不重叠） | ✅过 | suspect 接受 | **script→asset→storyboard→feed 全过** |
| 93874 (120s) | ✅ | **终稿精确 8×15**（sum=120、8 场全有出场） | ✅过 | ❌照片道具连续性 | 停剧本门（语义） |
| 2f666 (无角色60s) | ✅ | specialist 4×15，director 合并 2×30（sum=60、2 场全有出场） | ✅过 | ❌玉米种子幽灵道具/转场 | 停剧本门（语义） |

**结论（区分机检 vs 语义）**：改前三案例全卡剧本门（sum75≠60／律师语义／sum90≠60+缺出场）。本次**结构性机检违约（sum≠锁/重叠/缺出场）全部消除**——§13.1  targeted 根因已修；962 文本流程全通至 feed。**93874/2f666 机检全过、余语义审查阻断**（预切不治语义，与 §13.1 残留预判一致）。按用户「不被机检卡住」口径＝机检根因已达标；若口径是「全流程到 feed」则 2/3 仍停语义门（另一层问题）。无 max_chain 空转。

**F-W1（重要，供裁决）**：预切是**软契约**——specialist 层遵循，但 **director 合并层可重划分**（962/2f666 被合并 2×30）；director user 只附节点正文未附预切简报；机检不查「与预切划分一致」（planned 非锁 by design）→过门归因=sum 合规而非预切强制。是否 pursuit（合并层附预切／机检加 planned 划分一致性／接受合并自由）待裁决。F-W2 路线卡「60s→2段」与预切 4×15 并存未冲突；F-W3 对白节点 EP 编号终稿归一未影响门。

**验收证据**：接线探针 43/43（生产形状 opening 反转证实预切送达 specialist）；判据函数级比对 failures diff 恰为 planned-skip 6 行、去除后逐字==HEAD，时长/出场/说话人判据零改；残留 3 条（返修轮 opening 张力/fresh pipeline 级/lock_brief 两次）属实非阻塞。纪律：零仓库代码改动、零 DB 副作用、未碰服务器/.env。

### 13.4 全量＋真实模型回测（2026-12-17 00:1x，用户要求「避免门控卡死」）

离线 5 层全 PASS（backend 3246/12 skip）。真实回测 fresh 首写（先移出 3 案例旧文件夹避 prior_draft 陷阱；58a8/823e 保留因有测试依赖）：

| 案例 | script | asset | storyboard | feed | 结局 |
|---|---|---|---|---|---|
| 962 | ✅ | ✅ | ✅ | ✅ | 全通至 feed（460s） |
| 93874 | ✅ | ✅ | ✅ | ✅ | 全通至 feed（718s） |
| 2f666 无角色 | ✅ | ✅(1次规则修补) | ✅ | ❌ | feed 门有界停：[Shot 1] 没有正文（559s） |

**判定：无门控卡死**——三案例均无 max_chain=40 空转；**改前的结构机检死锁（sum75≠60/sum90≠60/缺出场）全消除**（预切生效，首写 trace 含预切）；剧本门语义阻断均 1 次重写内修好（step0 fail→step1 pass）。2f666 停 feed 门镜号正文检查（模型留空 [Shot 1]）＝另一道门的模型内容问题、有界停非死锁，与结构死锁不同源。

**插曲**：首轮 962 attempt2 模型调用网络层挂起 13min（网关 198.18.0.107 连接停滞、trace pending，非代码死锁）→叫停清理→preflight 连通恢复（1.8s）→重试全程顺畅。真实层「PASS」仅表示 harness 未崩，逐案例结局以上表为准。

### 12.3 #4 profile 结论（research-create-profile，只读＋离线测量）

**一句话**：>20s 主因＝①慢上行传输大 base64 body ＋ ②**create 同步段里每张图一次串行视觉 LLM 读图**（案例未点明的隐藏大头）；③等锁**不是**因素。本地 decode/落盘/写锁/写库全 ms 级（20MB payload 全链仅 74ms）。180s 是合理宽裕上界但非硬保证。

- **隐藏热点**：`store_materials`（asset_io.py:257-259）对每张图同步调 `read_upload`→`await_job("vision.read")`（每 2s 轮询）→视觉 LLM（qwen3.8-flash，单次 timeout=180s）；读图结果写进 intake_note 开场消息，create 返回前必须拿到。即 create 同步段＝N 张图×串行视觉往返。`start_drill` 确异步投递（不等 drill LLM）。
- **离线分段实测**（隔离 tmp、socket 阻断、vision 桩=0）：create 除 LLM 外全同步段 1×5MB=21ms、3×6.67MB(≈20MB/body28MB)=**74ms**（decode 58ms 占大头）；5MB JPEG=387ms（ffmpeg 转 PNG 362ms）；nonce 包装开销≈0。set_asset_image asset 模式无 LLM（5MB=19ms），reference 模式另加 1 次读图。
- **等锁**：project_lock＝按项目懒创建 RLock；create 全新 uuid 零竞争；抽查 worker 全部临界区（render_loop 11/server 19/stage_runner 2）**无锁内 LLM/网络**，持锁 ms 级；reference 长读图在锁外。同键 follower 等 Event≤120s 是幂等设计等待非锁竞争。**等锁对 >20s 无实质贡献**。
- **传输估算（非实测）**：案例同型 2×4MiB≈11.2MB body，0.5Mbps→179s／1Mbps→90s／5Mbps→18s；微信上行典型 0.5–5Mbps → 传输单独吃满 20s 成立。
- **案例时间戳推算（非实测）**：d223 第二次提交 fetch 起点≈12:31:10、created 12:31:20→传输≈10s；nginx 200 于 12:31:49→服务器同步段≈29s，差额≈28s 主为 2 次串行读图（每次≈10–14s）＋OSS/PG。第一次 alert 无服务器完成记录＝body 未收全即 abort（纯传输失败）。**两种失败模式并存**。
- **180s 结论**：合理宽裕上界（>nonce follower 120s、<nginx 600s），但非测量值非硬保证——最大 92.8MB 需 ≥~4.1Mbps 才进 180s；8 图串行读图理论最坏 8×180s≫180s。**治本仍是上传独立通道/异步回执+轮询**。
- **优化选项（待用户裁决，本轮未改码）**：a) 多图读图并行化（无语义变化，N 倍收益）；b) 读图挪异步 drill（create 先返回，但 intake_note 把 reading 写进开场消息＝语义变化需裁决）；c) 上传独立通道+异步回执（§7.5 已列）。本地 decode/ffmpeg 亚秒级不值得为时延优化。
- **合规**：探针/临时产物全在 /tmp 已清理；data/web_projects 前后均 388 条、零触网（socket 级阻断验证）；零仓库改动。局限：视觉 LLM 往返与慢上行无法离线实测，用案例时间戳推算＋量级估算补足并标注；SQLite/local store 为 PG/OSS 离线代理。

### 12.4 #6 历史考古结论（research-5685-history，全程只读）

行号口径：「修复前」=88b0adc^（与服务器 Dec 11 部署版逐行核对一致）；「现 HEAD」=两轮修复后。

**问 1：5685 怎么过的分镜门 → STORYBOARD_KEEP「先用这一稿继续」跳过，证据强指人工点选（gelaoshi），非返修/非 restore。**
- PG messages_json 逐字：#15/17/19/21 四张分镜门卡均「已自动改了3次…无法从剧本抽出场次骨架」；#16/18/20 三次「根据建议修改」；**#22=user「先用这一稿继续」**；#23 提示词就绪；#24 技术校验（钳位）。KEEP 是过门动作直接记录。
- events 47 条：7 次「分镜门」=4 机检停点（03:03:37/03:05:24/03:07:47/03:09:53）＋3 返修入队（入队也记当前 stage 名，server.py:1604→_enqueue_stage:955）；03:10:12「下一段」=KEEP 置 passed 后 accept_pipeline 入队（server.py:1582-1595 强制 passed=True）。
- trace 0006-0009 四轮全「无法抽出骨架」；返修底稿 ## S01 轮间不变；「场次标题」在四份分镜 trace 出现 **0 次**；剧本以「锁定参考整段保留」＋「只改点名项」锁进返修简报——分镜返修看不见标题根因也无权改剧本。
- 剧本.md mtime 02:55（早于分镜阶段，磨门期间从未被写），标题至今 H1 → 排除返修改对标题。restore 遇空 shots 原样返回（storyboard_skeleton.py:717-719）→ 排除 restore 过门。
- 人工 vs 自动（推断，证据强）：mode=fast 但 **events 无 policy 事件、progress.pipeline.policy=NULL**（部署版 gate_policy 每次命中必写）；首停点即 repairs=3=REPAIR_LIMIT＋worker_exhausted → fast-storyboard-keep 本应第一停点直接 KEEP，与「先返修3轮再 KEEP」矛盾；立项答 R3 偏离 fast 默认 R1；部署 web 不布防自动作答、小程序 autopilot 全版本走 decide。→ 作答者人工：先点 3 次「根据建议修改」（共 4×3=12 次模型尝试）再点 KEEP。mode=fast 只是标签。
- 旁证：剧本门当初是 accept_as_is「按原稿接受」过的（按稿继续幂等.json 03:01「原来的审稿结论还在，没有改成通过」），语义阻断项未解决就放行 → H1 剧本进入下游。
- 不确定：KEEP 动作确定；「谁点的」无专门字段，人工由无 decide 痕迹＋行为与 fast 表矛盾＋R3 偏离共同推出，部署代码不存在不留 decide 痕迹的自动作答路径。

**问 2：H1 为何没被拦 → 判据是「解析器门控」的，H1 是盲区而非违规。**
- _nonconforming_scene_headings 逐行先要求 _SCENE_HEAD 匹配（修复前 ^#{2,6}），不匹配即 continue → H1 根本进不了扫描；同一正则也管抽取（parse_script_scenes→_scene_blocks）→ H1 不被当场次 → 0 场次。
- script_skeleton_failures **无「至少一场」底线检查**：0 场次时锁定场次缺失/格式/时段合计/出场说话人全空转；5685 又无 DURATION_TARGET/ASPECT/STYLE 头部行 → 锁检查也空 → errors=[] → **剧本门机检 vacuous pass**。「场次标题不是锁定格式」只能打 H2-H6 形状坏的标题，永远打不到 H1。
- 生效门：只 script 侧（checks.py:58 check_script_draft＋stage_gates.py:344-347＋script_opinion.py:485/492）；**分镜门不跑 script_skeleton_failures**，只报下游「无法抽出骨架」从不报标题格式。
- 提示词软约束且示例自相矛盾：format_script_skeleton 说「必须 ##」但无一句明禁单 #；formal-script.md:34 场头 ## 示例、**:27 同时给 # 第001集 H1 文档标题示例**、「机器格式纪律」节对标题层级零约束。trace 0004 证实这些都在真实提示词中 → 模型把唯一一场写 H1 与「文档标题=H1」习惯混淆一致（推断）。
- 返修不以失败项回灌标题：机检返修「只改点名项」条目只来自 critic/machine 报告，剧本机检从没报标题 → 从未被点名；语义返修点名内容非层级；分镜返修剧本「锁定参考整段保留」失败文案不点名标题 → 根因在分镜侧不可见不可修；最后 accept_as_is 放行语义阻断，标题更无人过问。
- **一句话**：H1 同躲抽取＋格式扫描两张网（同一把 ^#{2,6}），剧本门无最少场次底线→机检空白放行；提示词软推荐自带 H1 示例；返修只改点名项而无门点名标题 → H1 直达分镜门以「骨架抽空」爆炸，该门返修碰不到锁定剧本 → 12 次尝试空转 → 人工 KEEP 跳过。与 §8.6 自洽（真锁失败是另一层，H1 是解析盲区）。

**修复现状备注**：一轮已放宽 #{1,6}、二轮已对齐 :937 文案；**服务器仍跑旧码（修复未部署，§10.2 项6），线上同类 brief 仍会复现**。
**潜在后续（非本轮，供裁决）**：剧本门「0 场次 vacuous pass」缺口——即便 H1 已认，其它不可解析剧本仍可能 0 场次空白放行；可加「至少一场」底线机检。本轮未改码。
