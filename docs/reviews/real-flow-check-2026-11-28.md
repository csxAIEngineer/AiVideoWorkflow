# SK-03 裁剪后真实流程验证报告（2026-11-28）

- 分支：`fix/sk03-content-pruning`，HEAD `64187ae`（SK-03B）；对照基线 `b0285bc`（SK-03 前 dev-server 合并点）。
- 验证工程师 harness：`scripts/real_flow_check.py`（本次新建，唯一新增代码文件）。
- 原始产物：`output/real-flow-check/`（成稿、metrics.json、debug/trace 全量 prompt 轨迹、summary.json）。
- 纪律核验：`data/` 原件零改动（主库行数 12 不变、58a8ad3c2c77 `updated_at` 仍为 2026-11-27T01:28:38）；无 git 写操作（仅 `git show`/`ls-tree`/`diff` 只读）；RPC 计量只出现 `ping / text.ask / text.complete / write / skills.load / llm.status`，**无任何 image/video/OSS 调用**；流程止于 feed 门，未进 seam/finish/render。

## 一、总统结论

**SK-03 裁剪后真实输出质量保持。** 3 个真实历史案例 × 4 阶段（剧本→资产→分镜→封装）共 **12/12 机检门通过**，全部用真实模型（配置解析 `qwen3.8-flash`，千问 test 环境 `https://maas.qianwenaiapi.com`）+ 当前分支裁剪后技能包跑通。

- 未发现任何可归因于裁剪的质量退化。唯一一次针对性 A/B（案例1 资产阶段，用 `b0285bc` 裁剪前包重跑）复现了**逐字相同的失败签名与占位行**，证明观察到的资产首稿格式省略是模型行为 + 既有程序修补路径，与裁剪无关（§五）。
- `b0285bc..HEAD` 全量 diff 确认：除 `AI/skills` 11 个文件外，**end/ Agents/ AI/qwen_api/ AI/agent/ locks.py 等生产代码零改动**——任何行为差异只能来自技能内容或模型非确定性，这收窄了归因空间。
- SK-03A 的预期行为变化已实证：剧本 internal 圆桌意见改为「台词七维诊断」散文（写稿侧），不再基于五席审核协议格式（案例1 `剧本过程.md`）。这是提交说明中声明的预期变化，非退化。
- 发现 5 处**既有**生产观察点（非裁剪导致，未修改，仅记录，§六）。

## 二、验证设置

| 项 | 值 |
|---|---|
| 文本模型 | 从配置解析：`AI/script.DEFAULT_MODEL` → `normalize_model()` → `qwen3.8-flash`；尊重 `AIVIDEO_TEXT_MODEL` 覆盖（本次未设置）。视频锁 `model=h3` 只 govern 路由/技能包，未写死模型名 |
| 千问环境 | `config/qwen.json env=test` → `QWEN_API_KEY` + `https://maas.qianwenaiapi.com`（.env） |
| 写路径 | `end/stage_runner.execute(project, folder, locks, write_model=end.ai_client.write, load_pack=end.ai_client.load_skill_pack)`；gate 推进复刻 `run_project_gated`/`answer_gate`：`auto_gate_action` → `_rule_repair` → `accept_pipeline`；剧本门按人工「继续」= `confirm_script()` |
| 阶段路由 | script/storyboard/feed 走 Agents worker 环（专员逐原文 + 汇总 + 审查 + 语义审查）；asset 走 `Agents.api.write` → P2 asset 环；技能加载全部经 `AI/skills/registry.load_skill_pack` / `suite_files`（当前分支裁剪后包） |
| AI 后端 | 专用 RPC 端口 8799（harness 自动拉起 `Agents.server`，保证运行当前分支代码，不复用 8791 上可能旧进程） |
| 轨迹 | `AIVIDEO_DEBUG_TRACE=1`：每次 write 的完整 prompt 落 `debug/trace/NNNN.json`（专员/汇总/套件节点在 trace 内；critic 与语义审查不在 trace，单独按 RPC 计量） |
| DB 隔离 | harness 进程重绑 `end.db.DB_PATH/DATA` 到 `output/real-flow-check/_harness_state/`，`AIVIDEO_PG_DSN` 置空白屏蔽 PG，并对临时 pid `gate_for(pid).pause()` 使 `_announce_write_stage` 不写 DB。实测隔离区空——主库零接触 |
| 止点 | `pipeline.only="feed"`；feed 门通过即停，不调 `accept_pipeline` 进 finish/seam，不触 render |
| 连通预检 | `ask_text` 真实调用返回「正常」（1.8s）后才开跑 |

### 测试项目（临时目录 `output/real-flow-check/<pid>/`，data/ 只读）

| pid | 案例 | brief 来源 | locks |
|---|---|---|---|
| 58a8ad3c2c77 | 凝视（猫特写 10s） | 主库真实 brief「【U1 菜花】」+ 复制原件 `intake.json`（U1 素材读图文本，无需真实图片） | 原件 `locks.json` 原样：h3/track1/source1/**R2**/16:9/10s/M2/风格「厚涂质感·高对比阴影·都市写实·动态变形」 |
| 962f81776136 | 眼睛先下班（发丝救援 60s） | 由历史成稿前提反推（深夜加班女生眼睛干涩、男主合电脑递海露滴眼液、「今晚，眼睛先下班」） | h3/track1/source1/combat=none/16:9/60s/段缝全套/风格「2D中式水墨·淡雅留白·克制冷调」（按历史 `路线.md`） |
| 93874d8761e6 | 红白喜事（契约婚姻 120s） | 由历史剧本/分镜反推（领证→逼酒挡酒→宣誓台猝死→律师遗产反转→阴影里孩子喊妈妈） | h3/track1/source1/combat=none/16:9/120s/段缝全套/风格「电影感写实·高对比布光·冷峻克制」 |

案例3 与案例1/2 题材/路由差异最大（多场景群像复仇剧、120s 5 封装单元），历史对照取 `data/web_projects/93874d8761e6/_内部_/分镜.md`（24 镜 120s）及 spec.json 内历史剧本（6 场）。

## 三、每项目 × 每阶段结果

机检 = 生产 `check_stage`（含骨架槽位、锁行、时长、feed 格式机检）；「调用」= trace 内真实模型 prompt 数（专员+汇总+套件节点；critic/语义审查另计）；资产「首检 FAIL→规则修补 PASS」是生产 `_rule_repair` 自动路径，0 次额外模型调用。

### 58a8ad3c2c77 凝视（总耗时 236s）

| 阶段 | 机检 | 字符数 | 调用 | 耗时 | 质量要点 / vs 历史 |
|---|---|---|---|---|---|
| script | **PASS**（首稿即过，含语义审查） | 320 | 5 | 56.8s | 标题/EPISODE_ID/DURATION_TARGET 10s/ASPECT_RATIO 16:9/单场 EP001-SC01 全齐；上传读图身份忠实（青绿虹膜、粉鼻、黑白胡须）。vs 历史 V2（463B）：少「道具/情绪」行、【台词】无、「## 本集结束」；场景写「夜」vs 历史「日」（创作差异）。骨架机检通过；formal-script.md 本次未裁剪 |
| asset | 首检 FAIL（A2/A4×3）→ **规则修补 PASS** | 1844 | 10 | 118.3+0.1s | 3 图块 = 骨架 3 槽（角色菜花四格 + 卧室母版 + 九宫格）；九宫格模式A锁句「仅允许摄影机移动。」整句原样；画风锁全块贯穿。A/B 证明首检失败与裁剪无关（§五） |
| storyboard | **PASS** | 318 | 7 | 42.3s | 2 镜（全景5s→特写缓推5s）合计 10s = 锁；动作/景别机位/时长/资产/对白/旁白六字段全；资产引用 图1/图2 有效 |
| feed | **PASS** | 585 | 2 | 18.1s | 1 封装单元 duration 10；万相七栏顺序齐全；分镜1/2 起止秒首尾相接（00:00–00:05–00:10）；画风锁定句原样；负向清单仅官方项；无 [Shot]/At 语法 |

路由备注：locks 带 R2，但 `mount_header` 仅在成稿含打戏词时挂打戏引擎——本剧无打戏词，storyboard/feed 实际 `动作档：none`。这是既有生产路由逻辑（代码未改），裁剪前后一致；feed h3 路由技能包（wan-adapter + sd-feed-engine/SKILL.md）SK-03 **0 改动**。

### 962f81776136 眼睛先下班（总耗时 575s）

| 阶段 | 机检 | 字符数 | 调用 | 耗时 | 质量要点 / vs 历史 |
|---|---|---|---|---|---|
| script | 首稿语义阻断（causal：递瓶动作与触碰手心矛盾）→ 环内返修 **PASS** | 946 | 7+6 | 120.2+85.6s | 3 场 0–25/25–45/45–60 合计 60s = 锁；本集结束 ✓；关键台词「今晚，眼睛先下班。」、海露滴眼液、合电脑、滴眼后红血丝淡化、卸防微笑全保留；2D 水墨风格入正文。vs 历史（1799B）：结构同构（3 场+本集结束），人物用「女生/男主」（brief 未给「小君」名，创作差异）；语义返修后动作逻辑自洽 |
| asset | 首检 FAIL（12 项：角色 A2/A4、道具 A2/A6）→ **规则修补 PASS** | 2987 | 10 | 238.3+0.3s | 7 图块 = 骨架 7 槽（女生/男主/笔记本/水杯/海露/办公室母版/九宫格）；模式A锁句原样。**道具模板 prop-template.md 未被裁剪却同样首检省略** → 佐证非裁剪因素 |
| storyboard | **PASS** | 1124 | 7 | 92.5s | 8 镜合计 60s = 锁；六字段全；关键台词挂在 S04；资产引用有效 |
| feed | **PASS** | 1806 | 3 | 38.2s | 3 单元 [17,18,25] 合计 60s；8 个分镜起止秒齐全；七栏齐全；无 [Shot]/At。 minor：单元1「音效 / BGM:」正文空；单元2 台词行重复/转义残留（§六-3，feed h3 包 0 改动，非裁剪） |

### 93874d8761e6 红白喜事（总耗时 943s）

| 阶段 | 机检 | 字符数 | 调用 | 耗时 | 质量要点 / vs 历史 |
|---|---|---|---|---|---|
| script | 首稿语义审查返回非 JSON（审查侧截断）→ 环内重试 **PASS** | 1544 | 7+5 | 174.6+93.5s | 4 场 0–25/25–60/60–90/90–120 合计 120s = 锁；本集结束 ✓；全部关键节拍保留（契约领证/顾母审视/逼酒挡酒/照片露角/宣誓台猝死/红酒溅白纱/律师遗产条款/孩子喊妈妈/僵硬黑屏）。vs 历史 6 场：压缩为 4 场但时长合计与节拍一致（brief 未锁定场数，创作差异） |
| asset | 首检 FAIL（角色 A2/A4、道具 A2/A6 批量）→ **规则修补 PASS** | 9176 | 10 | 424.8+0.9s | 30 图块 = 骨架 30 槽（8 角色+14 道具+4 场景母版+4 九宫格）；4 个九宫格模式A锁句全原样。vs 历史 37 资产：场景对合并（4 vs 6），骨架按本稿剧本生成，机检一致 |
| storyboard | **PASS** | 2683 | 7 | 187.1s | 23 镜合计 120s = 锁（历史 24 镜 120s）；六字段 23/23 全；资产引用有效。minor：S01/S05「对白」字段误填「情绪：…」行（§六-4） |
| feed | **PASS** | 3966 | 2 | 62.4s | 5 单元 [25,21,24,24,26] 合计 120s；23 个分镜起止秒；七栏齐全；绑定程序把超 8 张参考图按序裁剪（生产行为）；无 [Shot]/At |

## 四、真实调用量与耗时

- 主跑合计：**约 124 次真实模型调用**（`text.complete` 74 + `write` 内部 36〔route 2×3 + asset 10×3〕+ `text.ask` 14〔语义审查/资产分类/预检〕），trace 内可核对 prompt 94 条；另有 826 次 `llm.status` 短轮询（非模型调用）。
- A/B：约 12 次（asset 环 10 + critic 1 + 预检 1）。
- 墙钟：主跑 1754s（≈29.2 分钟，项目串行；阶段内套件/专员按生产图并行），A/B 93s。单调用超时沿用生产预算（专员/汇总 1200s），未发生超时。
- 失败重试均走生产预算（worker 环 ≤3 次、规则修补优先），无 harness 私加循环；案例2/3 剧本各 1 次环内语义返修后通过。

## 五、针对性 A/B：资产首检失败的隔离归因

**触发**：3 个项目资产阶段首检全部 FAIL（角色块缺「16:9」整板声明、「全图共 4 格」、图底声纹锚；道具块缺「16:9」、「道具设定图」标识），且 `character-portrait-templates.md` 恰在 SK-03B 被裁 −2,132 字符。按纪律仅对该阶段重跑一次。

**方法**：`git show b0285bc:<path>` 逐文件取出裁剪前技能树 179 份 → `output/real-flow-check/_prepack/`；harness 进程内把 `registry.SUITE/HOST` 指向该树并清缓存，asset 走与 `Agents.api._run_asset` 相同的进程内 P2 环（同一模型、同一 brief/骨架、同一机检），其余前置成稿取主跑磁盘稿。

**结果**（`output/real-flow-check/58a8ad3c2c77-ab-asset/`，成稿副本 `58a8ad3c2c77/asset-ab.md`）：

| 指标 | 裁剪后（主跑） | 裁剪前（b0285bc A/B） |
|---|---|---|
| 首检 | FAIL | **FAIL（逐字相同）** |
| 失败项 | A2 图1 缺 16:9；A4 缺「全图共 4 格」；A4 缺声纹锚 | 完全相同 3 项 |
| 占位行 | 「【≤8 词音色速览标签】沿用本块已写的音色描述。」「【五官 10 项锁定】面部结构以本块已写的头部与脸部描述为准。」 | 逐字相同 |
| 调用数 / 图块 | 10 / 3 | 10 / 3 |
| U1 references | `[]`（未挂上传参考） | `[]`（相同） |

**归因结论**：
1. 首检格式省略是 **qwen3.8-flash 模型行为**，裁剪前后一致；未被裁剪的 prop-template.md 同样省略（案例2/3 道具块），进一步排除裁剪因素。
2. 占位行并非模型输出，而是**既有生产代码** `end/stage_runner.py:912-914`（`_patch_asset_block`）在模型缺项时补写的锚行——b0285bc 以来该代码零改动。
3. 生产 `_rule_repair` 随后补「16:9 / 全图共 4 格 / 声纹」行使门通过，0 次额外模型调用——裁剪前后同一条自动修补路径。
4. 因此资产阶段**无裁剪导致的退化**；首检 FAIL→规则修补 PASS 是既有常态。

## 六、既有生产观察点（非裁剪导致，未修改，仅记录）

1. **角色音色标签占位化**：`_patch_asset_block` 补写的是中文指针句「沿用本块已写的音色描述」，而非技能要求的 ≤8 词英文入图标签；模型首稿也未写真实英文标签（裁剪前后一致）。下游若真出图，图底唯一入图文字将缺失。建议后续批次让规则修补生成真实标签或把该项升为硬机检。
2. **语义审查 JSON 截断**：案例3 剧本首稿语义审查返回非 JSON（`complete_review` 走 `ask_text(max_output_tokens=1800)`，长剧本审查报告易截断），审查判 failed 触发整轮返修，多花 ~1 轮模型调用。建议审查侧加大 token 预算或结构化续写。
3. **feed 台词行重复/转义残留**：案例2 单元2 出现 `男主说：\"男主：今晚，眼睛先下班。\"` + 规范行 + 孤行「无」三行并存；单元1「音效 / BGM:」正文空。feed h3 技能包与 `end/stages/voiceover.py`/`end/board_shots.py` 自 b0285bc 零改动，属模型输出格式噪声 + 既有绑定/修补行为，机检未拦。
4. **分镜「对白」字段污染**：案例3 S01/S05 把剧本「情绪：…」行填进对白字段；字段契约在未被裁剪的 storyboard-sheet-template 与程序指令中，属模型偶发误填，机检未拦。
5. **上传参考未硬挂**：案例1（M2）角色资产 `references=[]`，brief  enrichment 要求「每张上传图都要被一张生成资产引用」，但资产机检不查缺挂（只查编造 id）；裁剪前 A/B 同样为空。建议把上传参考覆盖纳入资产机检。

另：案例1 剧本 vs 历史 V2 少「道具/情绪/【台词】/本集结束」行——历史稿是人工「根据建议修改」后的 V2，本次为 V1 首稿；骨架机检通过，formal-script.md 未裁剪，判为创作/版本差异而非退化。

## 七、harness 用法与产物路径

```bash
python3 scripts/real_flow_check.py --preflight          # 只测真实连通
python3 scripts/real_flow_check.py                      # 全量 3 项目（串行，约 30 分钟）
python3 scripts/real_flow_check.py --projects 58a8ad3c2c77
python3 scripts/real_flow_check.py --ab 58a8ad3c2c77:asset   # 裁剪前包单阶段 A/B
```

- 汇总：`output/real-flow-check/summary.json`；运行日志 `output/real-flow-check-run.log`、A/B 日志 `output/real-flow-check-ab.log`。
- 每项目：`output/real-flow-check/<pid>/`
  - 最终成稿副本 `script.md / asset.md / storyboard.md / feed.md`（规范内部稿在 `_内部_/剧本.md、assets.md、分镜.md、feed.md`）；
  - `metrics.json`（逐次 execute 的机检/字符/调用/耗时/路由 mount/结构指标 + 历史对照指标）；
  - `debug/trace/NNNN.json`（全量 prompt 轨迹）；`history-*.md`（历史成稿副本）；
  - A/B：`58a8ad3c2c77-ab-asset/` 与 `58a8ad3c2c77/asset-ab.md`；裁剪前技能树 `_prepack/`（179 文件，b0285bc）。
- 复核机检：`from end.stage_runner import check_stage; check_stage(folder, stage, locks)`。

## 八、结论重述

在真实模型、真实历史 brief/locks、生产写路径与生产门编排下，SK-03 裁剪后技能包支撑「剧本→资产→分镜→封装」全流程 **12/12 机检通过**，骨架槽位填全、锁行 intact、时长合计与锁一致、feed 万相格式合规、人物/场景跨阶段一致；与历史成稿结构同构、关键节拍保留。唯一针对性 A/B 证明资产首检失败签名裁剪前后逐字相同。**裁剪后真实输出质量保持，未发现裁剪导致的退化**；5 处既有观察点已记录待后续批次处理。