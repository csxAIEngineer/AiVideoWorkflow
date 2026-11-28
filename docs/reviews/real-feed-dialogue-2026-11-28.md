# feed「对白被压缩」机检修复 · 真实模型验证报告（2026-11-28）

- 分支：`fix/auto-chain-to-render`；被验提交 `9dfb7da`（台词本体匹配）+ `8d0f288`（空标记「无」跳过）。run1 在 HEAD `8d0f288` 下跑；验证期间 lead 提交 `822e4ed`（自动链 flow，改 `end/server.py`/`end/script_accept.py`/tests），run3 在 `822e4ed` 下跑。**两个 HEAD 的 feed 机检路径逐字节一致**（`end/stages/feed_format.py` 零改动；`end/stage_runner.py` 仅多 2 行 import `_SPOKEN_SPEAKER`/`_spoken_utterance`），归因不受影响。
- 验证工程师 harness：`scripts/real_flow_check.py`（本次唯一改动的代码文件：接入真实事故案例 + 对白覆盖审计 + 复跑卫生；+223/−5 行）。
- 真实事故项目：`data/web_projects/823e80c34eb9`（从容时刻·舒缓凝胶，60s，h3/track1/source1/R2/M1，16:9，段缝 1/3/4，风格「自然光 · 水与雾 · 极长镜 · 时间质感（AI 难）」）。
- 原始产物：`output/real-flow-check/823e80c34eb9-confirm-feed/`（最新一次成稿、metrics.json、debug/trace、feed-debug.jsonl 调用侧车）；三次运行归档 `output/real-feed-dialogue-evidence/{run1,run2-connection-error,run3}/`；日志 `output/real-feed-dialogue-run{,2,3}.log`。
- 纪律核验：`data/` 原件零改动（事故项目原件 mtime 仍为 19:31–19:43 跑前时间；主库 `data/aivideo.db` mtime 仍为 2026-11-27T08:59，projects 行数 12 不变）；隔离区 `_harness_state/` 始终为空（零 DB 写入）；无 git 写操作（仅 `rev-parse`/`status`/`diff`/`log` 只读）；三次运行 RPC 计量只出现 `ping / text.ask / text.complete / llm.status`，**无任何 image/video/OSS/write 调用**；流程止于 feed 门（`accept_action=finish` 仅记录未执行），未进 seam/finish/render；未触碰另一 agent 在改的 `end/server.py`/`tests/test_script_accept.py`。

## 一、总结论

**修复在真实模型输出下生效，两次独立真实采样均首检即过。** 用真实模型（配置解析 `qwen3.8-flash`，千问 test 环境 `https://maas.qianwenaiapi.com`）+ 当前工作区代码，对真实事故项目以磁盘真实成稿为前置重跑 feed：

- **run1 / run3 均首检 PASS**（`check_stage('feed')` 报告空串，**FAIL 列表 = ∅，WARN 列表 = ∅**），`gate_action=advance`，`machine_repairs=0`、`rule_repairs=0`、`rule_repair_needed=false`——旧代码在此项目「修补 3 次卡死」的现象消失。
- 分镜 6 句真实对白**全部覆盖**（`all_covered=true`、`missing=[]`、`feed_duration_failures=[]`、`dialogue_compression_errors=[]`）。关键句「女生：不能再凑合了。」在**两次**真实输出中都被模型写成事故同款格式 `女生说："不能再凑合了。"`（run1 第 49 行 / run3 第 45 行），`exact_match=false` 但 `body_match=true`——`9dfb7da` 的本体匹配通道被真实输出实际走到，不是纸面容忍。
- run3 还额外走到第二个本体匹配点：「女生：普通生活可以随性，但状态不能将就。」被写成 `女生说："普通生活可以随性，但状态不能将就。"`（**弯引号**变体，run3 第 70 行），同样本体覆盖——`_spoken_utterance` 对直/弯引号都剥。
- 16 处空标记「无」（对白：无 / 旁白：无）按 `8d0f288` 全部跳过（`empty_markers_skipped=16`），不再参与压缩机检。
- 时长/结构机检同过：3 封装单元 18+20+22=60s = 分镜合计；11 分镜起止秒与骨架一致；万相七栏 ×3 齐全；画风锁三段原样；无 `[Shot]/At` 语法。

**修复必要性实证**：对两次全新真实输出模拟旧精确子串机检——run1 仍会误报 1 句（`女生：不能再凑合了。`），run3 仍会误报 2 句（再加 `普通生活可以随性…`）。模型**稳定复现**事故格式（非偶发），旧机检必卡；新机检放行，且「真缺对白仍 FAIL」边界由提交自带回归测试保障（§五）。

**诚实记录**：run2 是一次失败运行（模型连接错误 + harness 复跑兜底旧稿，详见 §三/§七），**不计入**有效采样；有效结论基于 run1、run3 两次独立新鲜生成。

## 二、验证设置

| 项 | 值 |
|---|---|
| 文本模型 | 配置解析 `qwen3.8-flash`（`AI/qwen_api/graph.TEXT_MODEL`），尊重 `AIVIDEO_TEXT_MODEL`（本次未设置）；视频锁 `model=h3` 只 govern 路由/技能包 |
| 千问环境 | `config/qwen.json env=test` → `QWEN_API_KEY` + `https://maas.qianwenaiapi.com`（.env） |
| 驱动 | `end/stage_runner.execute` → feed Agents worker 环（`run_feed_loop`：专员逐节点 + critic + 投喂机检），与生产 `run_project_gated` 同路径；机检 = 生产 `check_stage('feed')`（`check_feed` 万相结构 + 噪声闸 `gate_check --model h3` + `feed_duration_failures` + 画风锁 + 镜号锁） |
| 技能包 | 当前工作区 registry：`short-drama-director/references/wan-adapter.md` + `sd-feed-engine/SKILL.md`（P4/h3/track1/动作档 none/M1，2 文件 2 cohort；locks 带 R2 但成稿无打戏词，路由动作档 none，与生产一致） |
| AI 后端 | 专用 RPC 端口 8799（harness 自动拉起 `Agents.server`，运行当前分支代码） |
| DB 隔离 | harness 进程重绑 `end.db.DB_PATH/DATA` 到 `output/real-flow-check/_harness_state/`，`AIVIDEO_PG_DSN` 置空白屏蔽 PG，临时 pid `gate_for(pid).pause()`；实测隔离区空、主库零接触 |
| 止点 | `pipeline.only="feed"`，单阶段一次 execute；feed 门通过即止，不进 seam/finish/render |
| 连通预检 | 每次运行前 `ask_text` 真实调用返回「正常」（1.8s）才开跑 |

### 案例接入（harness 固化）

- 主库 `projects` 表**无此 pid**（活项目走文件态；主库亦无 messages 表），brief 由磁盘 `剧本.md`/`路线.md` 反推（同案例 2/3 法），标题取 spec.json `从容时刻·舒缓凝胶`；`db_brief()` 仍先查主库，查无才落回反推 brief。
- `disk_seed`：`--stage` 重跑时前置剧本/资产/分镜、spec.json、locks.json、分镜契约标记**每次从 `data/web_projects/823e80c34eb9` 只读复制**（核验三份成稿与原件逐字节一致），回归输入恒为事故现场，不依赖此前是否跑过主流程。
- spec 保留真实 `shots`（11 镜，含对白/时长字段）与 `storyboard_contract=shot-prose-v1`，只清 `feed`/`feed_units` 强制真实模型重新封装——与活项目事故时机检输入一致（`feed_duration_failures` 优先取 shots 时长）。
- `stage_only`：不进默认全量跑（避免多余真实调用），显式 `--stage`/`--projects` 才跑；默认不带参数仍只跑原 3 案例（已复算过滤逻辑核验）。
- 历史对照：`history-script.md`/`history-storyboard.md`/`history-feed.md` = 事故原件副本。
- 复跑卫生（run2 后加固）：每次 `--stage` 运行前清 confirm 目录里上一次的本阶段成稿与 debug 计量，避免 `prior_draft` 带旧稿、feed-debug/trace 跨运行累计。

## 三、真实模型运行结果（三次运行，串行）

| 运行 | HEAD | 结果 | feed 阶段耗时 | 真实模型调用 | 说明 |
|---|---|---|---|---|---|
| run1 | `8d0f288` | **首检 PASS**，advance，0 修补 | 40.4s | `text.complete`×3（专员 wan-adapter + 专员 sd-feed-engine + critic）；生成侧 token in=44762 / out=3490 | 新鲜生成 2539 字符；事故句走本体通道 |
| run2 | `822e4ed`（运行中 lead 提交） | **无效采样**：模型连接错误 | 976.5s | `text.complete`×1 失败（`RemoteError: Connection error.`，挂起约 16 分钟后断连）；`llm.status`×486 轮询 | worker 兜底用了 run1 旧稿（prior_draft 污染，harness 复跑卫生问题，已修）；机检对旧稿 PASS，**不是新模型输出**，不计入结论 |
| run3 | `822e4ed` | **首检 PASS**，advance，0 修补 | 40.3s | `text.complete`×3（2 专员 + critic）；生成侧 token in=44762 / out=3261 | 卫生清理后干净复跑；新鲜生成 2385 字符；**两句**走本体通道（含弯引号变体） |

- 每次运行另有 preflight `text.ask`×1（「正常」，1.8s）；`ping` 为 RPC 探活、`llm.status` 为作业轮询，均非模型调用。
- run1/run3 的 `repairs=1` 是 execute 的尝试计数（worker_attempts=1，一次生成尝试），**不是修补**；`machine_repairs=0`、`rule_repairs=0`、`retry_write=false`、`worker_exhausted=false`。
- run2 时间线：20:10:28 提交首个专员调用 → 约 20:26 连接错误返回；run1（20:09）与 run3（约 20:31）均 ~40s 完成，判断为 test 端点瞬时拥堵，非代码问题。失败原文已归档 `output/real-feed-dialogue-evidence/run2-connection-error/`，不伪造。
- 结构指标（run1/run3 一致）：3 单元 duration 18/20/22，合计 60s；七栏 ×3；11 个 `分镜N（MM:SS.mmm-MM:SS.mmm）` 起止秒；`no_shot_at_syntax=true`。

## 四、对白覆盖机检明细（真实输出）

分镜 `storyboard_spoken_lines` 共 6 句（16 处「无」空标记跳过）；feed 先归一 `\"` 转义再匹配。

### run1（feed 2539 字符）

| 分镜对白 | 台词本体 | 精确匹配 | 本体匹配 | 覆盖 |
|---|---|---|---|---|
| 女生：呃……这个数据表明…… | 呃……这个数据表明…… | ✓ | ✓ | ✓ |
| 同学甲：你没事吧？脸有点…… | 你没事吧？脸有点…… | ✓ | ✓ | ✓ |
| 朋友乙：笑一个嘛，别躲啊。 | 笑一个嘛，别躲啊。 | ✓ | ✓ | ✓ |
| 女生（O.S.）：又痒了……这样下去不行。 | 又痒了……这样下去不行。 | ✓ | ✓ | ✓ |
| **女生：不能再凑合了。** | 不能再凑合了。 | **✗** | **✓** | **✓（本体通道）** |
| 女生：普通生活可以随性，但状态不能将就。 | 普通生活可以随性，但状态不能将就。 | ✓ | ✓ | ✓ |

run1 真实 feed 台词栏（第 49 行即事故同款格式）：

```
单元1：女生说："女生：呃……这个数据表明……"
       同学甲说："同学甲：你没事吧？脸有点……"
       朋友乙说："朋友乙：笑一个嘛，别躲啊。"
单元2：画外音："女生（O.S.）：又痒了……这样下去不行。"
       女生说："又痒了……这样下去不行。"
       女生说："不能再凑合了。"          ← exact ✗ / body ✓，修复容忍点
单元3：女生说："女生：普通生活可以随性，但状态不能将就。"
```

### run3（feed 2385 字符，弯引号变体）

| 分镜对白 | 精确匹配 | 本体匹配 | 覆盖 |
|---|---|---|---|
| 女生：呃……这个数据表明…… | ✓ | ✓ | ✓ |
| 同学甲：你没事吧？脸有点…… | ✓ | ✓ | ✓ |
| 朋友乙：笑一个嘛，别躲啊。 | ✓ | ✓ | ✓ |
| 女生（O.S.）：又痒了……这样下去不行。 | ✓ | ✓ | ✓ |
| **女生：不能再凑合了。** | **✗** | **✓** | **✓（本体通道，第 45 行 `女生说："不能再凑合了。"`）** |
| **女生：普通生活可以随性，但状态不能将就。** | **✗** | **✓** | **✓（本体通道，第 70 行 `女生说："普通生活可以随性，但状态不能将就。"`）** |

### 机检结果汇总（run1 / run3 相同）

- `check_stage('feed')`：**PASS**，report=`''`；`check_feed`（万相结构 + 噪声闸）：code=0，report=`''`。
- `feed_duration_failures`：`[]`（时长压缩 ∅、单镜超限 ∅、**对白被压缩 ∅**）。
- **FAIL 列表 = ∅；WARN 列表 = ∅。**
- 画风锁「自然光 · 水与雾 · 极长镜 · 时间质感（AI 难）」三段原样；镜号锁 11 分镜起止秒与骨架一致。

## 五、修复必要性与边界实证

1. **旧机检对新真实输出仍会误判**（精确子串复算）：
   - run1 新 feed → 误报 `["女生：不能再凑合了。"]`（与事故当时逐字相同的失败签名）；
   - run3 新 feed → 误报 `["女生：不能再凑合了。", "女生：普通生活可以随性，但状态不能将就。"]`。
   两次独立运行模型都把事故句写成 `女生说："不能再凑合了。"`（不带嵌套前缀），说明这是**稳定的模型格式行为**，修复是刚需而非碰巧放行。
2. **事故原件离线复核**（不耗模型调用）：对磁盘原始 `feed.md` 跑当前 `feed_duration_failures` → `[]`；6 句中仅「女生：不能再凑合了。」走本体通道（`covered_by_body_only`），其余精确即在；旧规则复算同样只误报该句。与提交说明的事故归因逐字吻合。
3. **空标记「无」**：旧 `storyboard_spoken_lines` 会把 16 处「旁白：无/对白：无」的「无」当对白查覆盖（事故 feed 恰好别处含「无」字蒙混过关）；当前代码全部跳过，两次真实运行均不依赖任何「无」字巧合。
4. **真缺对白仍 FAIL 的边界**：由 `tests/test_feed_dialogue_coverage.py`（9dfb7da/8d0f288 新增 11 例：真删该句仍 FAIL、空标记、VO/旁白/转义、本体 helper、真实事故内嵌回归）保障；本次未改任何生产代码与测试，仅验证真实输出放行侧。
5. **引号鲁棒性**：run1 直引号 `"…"`、run3 弯引号 `"…"` 均本体覆盖（`_spoken_utterance` 剥 `\"“”'`），转义 `\"` 归一通道由测试覆盖。

## 六、复跑命令（已固化）

```bash
python3 scripts/real_flow_check.py --stage 823e80c34eb9:feed
```

- 前置成稿自动取磁盘真实原件（disk_seed 每次刷新），真实模型重跑 feed 一次，记录首检结果 + 对白覆盖审计（`metrics.json.dialogue_audit`）+ 真实调用计量（`rpc_counts`、`feed_debug`）。
- 产物：`output/real-flow-check/823e80c34eb9-confirm-feed/`（`feed.md`、`metrics.json`、`debug/feed-debug.jsonl`、`debug/feed-attempt-1-*.txt` 每节点模型原文、`debug/trace/`）。
- 默认全量跑（不带参数）仍只跑原 3 案例，不含本事故案例；`--projects 823e80c34eb9` 可显式跑其全链（本次未跑，止于 feed 的回归只用 `--stage`）。
- 本次三次运行即以此命令串行执行（run2 后追加了复跑卫生清理，run3 已验证清理生效：侧车无 `-2` 后缀、feed-debug 单条、trace 从 0001 重起）。

## 七、残留问题与观察（不改生产代码，报告 lead）

1. **【harness 已修】复跑兜底旧稿**：run2 模型连接错误时，worker 环的 `state.draft` 仍是上一次运行留在 confirm 目录的 feed（`prior_draft`），机检对旧稿 PASS，`execute` 因 draft 非空不抛「这一步没有正文」——一次失败运行被记成 PASS。已在 harness `run_stage` 加复跑卫生（每次运行前清本阶段旧稿 + debug 计量），run3 验证生效。**生产侧对应观察**：feed 返修时若模型调用失败且磁盘已有旧 feed，`run_feed_loop` 会保留旧稿过机检（`last_complete_draft` 语义）；首次封装无旧稿则走 `RuntimeError`→未完成写路径。这是既有生产语义、非本次修复引入，是否要在连接错误时显式标注「沿用旧稿」请 lead 定夺。
2. **【模型行为，非缺陷】说话人格式稳定复现事故**：两次运行事故句都写成 `女生说："X"`（无嵌套前缀），其余句多写成 `女生说："女生：X"`（嵌套前缀）；run3 末句也去掉嵌套前缀并换弯引号。修复后这些都不算压缩——符合提交意图。
3. **【模型行为，既有】O.S. 句重复**：单元 2 台词栏同时出现 `画外音："女生（O.S.）：又痒了……"` 与 `女生说："又痒了……"`（run3 为 `画外音说` + `女生（O.S.）说`），同一句两种说话人格式各写一遍——与事故原件 feed 完全相同的写法，噪声闸放行。非对白覆盖问题，仅记录。
4. **【环境】test 端点瞬时拥堵**：run2 首个专员调用挂起约 16 分钟后 `Connection error.`（generator 预算 timeout=1200s 内断连）；前后运行均 ~40s 正常。失败已如实归档，未重试掩盖。
5. **【计量 cosmetic，已修】trace 标签/feed-debug 跨运行累计**：复跑时 trace `_attempt` 按目录内历史记录数标「返修 N」、feed-debug.jsonl 追加旧记录——复跑卫生清理后消失（run3 标签恢复「提示词封装」、单条 attempt）。
6. **【无关改动隔离】**：验证期间 HEAD 从 `8d0f288` 移到 `822e4ed`（lead 自动链提交）；feed 机检路径两 HEAD 逐字节一致（仅 import 增量），且 harness 未触碰 `end/server.py`/`end/script_accept.py`/tests。run1 归因 `8d0f288`、run3 归因 `822e4ed`，结论对两者同时成立。