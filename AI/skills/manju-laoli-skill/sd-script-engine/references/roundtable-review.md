## 1.12 台词七维诊断框架

> 融合自 script-writing-studio 03 模块。**与 `short-drama-director/references/dialogue-doctor-7d.md`（总控）双向互链**：那份管"台词七宗罪的症状清单"，本框架管"**逐句过七维**的量化诊断"。

### 1.12.1 七维定义（每条台词都过）

| 维度 | 核心拷问 | 红线 |
|---|---|---|
| **① 角色辨识度** | 遮住角色名，能不能认出谁在说？ | A 角色台词换给 B 说也毫无违和 = 严重不及格 |
| **② 潜台词层级** | 字面说的是不是真意？有几层？ | 所有台词都是 0 层（想什么说什么）= 像 AI 写的而非戏 |
| **③ 冲突推进力** | 这一句让张力前进了，还是原地踏步？ | 连续 3 句以上没推进任何东西 = 该删 |
| **④ 类型语感** | 这句话在这个类型里成立吗？ | 单句混入跨类型违和词 = 立即标红 |
| **⑤ 信息效率** | 用最少的字传递最多的东西吗？ | 连续两句设定灌输 = 重写 |
| **⑥ 节奏与音乐性** | 读出来好听吗？长短句搭配吗？ | 通篇齐整长句 / 通篇短促独词 = 单调 |
| **⑦ 金句潜力** | 能不能截图发抖音 / 引用 / 复用？ | **加分项非底线**；一集 1-3 句即可，满篇金句 = 没有金句 |

### 1.12.2 各维检查项速查

```
① 角色辨识度：词汇库 / 句长偏好 / 句式习惯 / 口头禅语气词 / 文化层
② 潜台词层级：字面意vs真实意图（0层直白/1层反话/2层错位/3层折射）/ 观众解码难度 / 双方不知情时的双关
③ 冲突推进力：信息量/立场/关系/情绪温度/下一步动作 至少一项变化 / 回合感 / 拒绝反驳加码
④ 类型语感：古装忌现代词 / 都市忌文言密度 / 悬疑信息控制 / 喜剧反转错位 / 年代术语匹配
⑤ 信息效率：反exposition / 一句多用（≥2项=优秀）/ 删字测试 / 替换测试
⑥ 节奏音乐性：长短交错 / 停顿点 / 语气词颗粒度 / 压韵排比（高级项）/ 可朗读性
⑦ 金句潜力：可独立成句 / 修辞钩子 / 真理+反差 / 角色烙印
```

### 1.12.3 输出硬契约（★ 关键）

**诊断台词时，必须按「原台词 → 改写建议 → 为什么这么改」结构输出，且"为什么这么改"必须给出 ≥3 条维度依据。**

```
【原台词】"你根本不懂我！"
【改写建议】"（把烟按灭）……你以为你懂了？"
【为什么这么改】
  ① 角色辨识度：加"把烟按灭"的动作绑定，区别于其他角色
  ② 潜台词层级：从 0 层直白情绪 → 1 层反诘（表面质问，实则逃避）
  ③ 信息效率：删掉"根本"这类无效加强词，用动作替代形容词
```

⚠️ **凡"改写建议"未附 ≥3 条维度依据的，视为不合格产出，必须重做。**

### 1.12.4 与其他模块的边界

- **本框架不改台词**：只做诊断 + 改写建议；实际改写由剧本阶段执行。
- **不改剧本结构**：结构问题回 `six-stage-pipeline.md`。
- **不涉分镜**：台词分配节拍属分镜引擎职责。

# 第二部分 · 叙事连续性与反碎片化

本规则判断剧本正文是否真的是完整、流畅的故事，而不是字段齐全的剧情片段。锁稿前必须执行，不得用分镜、音乐、剪辑或元数据掩盖剧本问题。

## 2.1 完整故事单元

每集不要求解决全剧主线，但必须完成一个可复述的 `STORY_UNIT`：

```yaml
STORY_UNIT:
  entry_pressure: "开场已经作用于人物的压力，不是背景介绍"
  active_goal: "主角本集要完成、阻止、取得或确认什么"
  first_strategy: "主角首先采取的可见行动"
  counteraction: "对手、规则、环境或关系对象如何主动反制"
  strategy_change: "原办法失效后，主角换了什么做法"
  visible_cost: "本集画面中实际支付或确认的代价"
  local_result: "本集完成、失败或部分完成的明确结果"
  new_pressure_or_closure: "交给下一集的新行动压力，或本弧闭合结论"
```

这些字段必须能在正文中指向具体动作、台词和结果。不能把「承担风险」「关系改变」只写在审稿元数据中，正文却没有人失去、拒绝、暴露、负责或改变行动。

## 2.2 CONTINUOUS_SCENE_SPLIT 连续场景拆集

同一地点、同一时间、同一目标的一场戏，默认作为一个完整场次或一集处理。只有同时满足以下条件才允许跨集：

1. 前一集已经完成一次局部兑现，不是把一句话或一个动作拦腰截断。
2. 集尾发生不可逆状态变化，例如证据出现、行动启动、身份暴露、选择落地或关系破裂。
3. 下一集开场立即支付钩子，并建立新的行动目标或策略，不只是继续上一轮解释。
4. 两集分别具有独立的 `STORY_UNIT`，删去集号后不是一场普通谈判被机械切成两半。

若不满足，标记 `CONTINUOUS_SCENE_SPLIT` 并退回分集合并或重排。

## 2.3 单集独立开场与相邻集过桥

每集是独立发布的视频，也是连续剧的一环。首场前 10 秒必须用正在发生的危险、冲突、证据、行动或反常状态，同时建立行动主体、直接困境、本集目标和 `WHY_NOW`；不能要求观众先看上一集简介才能理解。

相邻集按「上一集最后变化 → 本集第一动作 → 本集新目标/新策略」连读。允许用 1–3 秒动作、声音或短句重叠帮助独立观看，但不能完整复播上一集，也不能先解释几十秒才兑现上集钩子。

每集执行：`STANDALONE_EPISODE_TEST`、`LAST_FRAME_FIRST_ACTION_TEST`、`FLASHBACK_ANCHOR_TEST`（完整定义见第三部分）。

## 2.4 冲突、代价与关系转变

**方案必须经历抵抗**：人物提出方案后，至少出现一次针对该方案的质疑、阻止、失败、条件交换或现实检验。仅在纸上列步骤、说清道理、对方立即同意，标记 `CHECKLIST_SOLUTION`。

**关系转变必须有证据**：从敌对到合作、怀疑到信任、疏离到亲近，都要有触发行动：保护、拒绝利益、公开站队、交出控制权、承担责任或付出资源。只有一句漂亮台词或一次眼神就达成共识，标记 `SUDDEN_CONSENSUS`。

**可见代价必须发生**：代价可以是失去时间、资源、机会、身份安全、关系信任或道德退路。必须在本集发生、被确认或触发后果；只写「可能被问责」「承担风险」但无人采取导致风险的行动，标记 `UNPAID_COST`。

**赌注先建立再调用**：资格、生命、婚姻、项目、秘密或亲人等赌注，在人物拿它施压前必须被观众建立。突然说「你连资格也不要了」，而前文没有资格线，标记 `UNESTABLISHED_STAKE`。

**情感必须改变行动**：创伤、亲情和爱情不能只用摸道具、闪回或一句宣言代表。情感证据必须影响人物选择、迟疑、隐瞒、牺牲或策略；否则标记 `EMOTION_BY_LABEL`。

## 2.5 反碎片化标记总表

出现任一未解决标记时，剧本不得 `LOCKED`：

- `CONTINUOUS_SCENE_SPLIT`：同一场戏因时长机械拆集。
- `CHECKLIST_SOLUTION`：方案靠列清单或解释直接解决，没有抵抗与检验。
- `SUDDEN_CONSENSUS`：关系转变缺少触发行为和代价。
- `UNPAID_COST`：宣称有代价，正文没有支付或后果。
- `UNESTABLISHED_STAKE`：重要赌注第一次出现就被拿来施压。
- `EMOTION_BY_LABEL`：元数据说情绪重要，正文没有改变行动。
- `PROP_ONLY_PROGRESS`：主要进展只靠连续摸、看、放置道具，没有人物策略。
- `EXPOSITION_CHAIN`：连续对白只解释信息，没人改变对话目的或行动。
- `EXPECTED_HOOK_ONLY`：结尾只确认观众已经预料的结果，没有改变下一步行动。
- `UNSOURCED_CORE_PAYOFF`：为让本批显得完整，新增来源未提供的身份、签名、证据、机关、暗号、能力、胜负或谜底。
- `IMPOSSIBLE_TIME_BRIDGE`：相邻集的日期、时段、倒计时或「连续」标记互相冲突，所需经过的时间没有被建立。
- `ALTERED_SOURCE_STAKE`：把原作的期限、触发条件、惩罚强度、资格状态或风险可能性擅自改早、改重、改轻或写成既成事实。
- `SEMANTICALLY_BROKEN_LINE`：台词有气势但主语、对象、条件或并列关系不成立，观众无法准确复述意思。
- `UNESTABLISHED_ACTION_STATE`：用于转折的重要界面、标题、文件、审批或道具状态没有被此前动作建立，突然作为既成事实出现。
- `KEY_LINE_OVERUSE`：来源金句或主题句在相邻集被完整重复，却没有关系位置、行动功能或含义升级。
- `SUMMARY_NOT_SCRIPT`：正文仍是故事概述、场次说明或编剧意图，没有可表演的行动和对白。
- `BEAT_LIST_FRAGMENTATION`：靠节拍标题和短句拼贴代替连续故事。
- `SCENE_CAUSAL_GAP`：上一场结果没有导致下一场，关键过程被场间跳过。
- `PASSIVE_PROTAGONIST`：主角只接收信息和反应，没有主动目标、策略或选择。
- `GENERIC_IP_PERFORMANCE`：角色动作、台词和关系信号可任意换给其他人。
- `VOICE_HOMOGENIZATION`：主要人物句式、攻防方式和语气趋同。
- `DIALOGUE_AS_EXPOSITION`：对白主要承担资料说明，没有争取行动结果。
- `SOURCE_KEY_LINE_LOSS`：关键台词缺失、错置人物或丢失原有行动功能。
- `LOCAL_PAYOFF_MISSING`：只留下下一集钩子，没有支付本集承诺。
- `HOOK_DEBT_BROKEN`：主钩子没有按账本兑现，或下一集没有从承接动作开始支付。
- `MECHANICAL_FAST_PACING`：通过删除动机、反制、反应和代价制造表面快节奏。
- `MAINLINE_DRIFT`：本集主要讲述内容偏离锁定主事件。
- `UNAUTHORIZED_PLOT_INVENTION`：新增来源和上游未授权的重要故事事实。
- `DELETION_CAUSAL_BREAK`：删减导致因果、动机、伏笔或后续理解断裂。
- `SOURCE_MOTIVATION_DRIFT`：人物行动理由偏离原作。
- `TROPE_REPLACEMENT`：用流行套路替换原作冲突机制或人物选择。
- `CONNECTIVE_MATERIAL_OVERREACH`：连接材料实际改变了事实、责任、关系、规则或答案。
- `CROSS_BATCH_STATE_DRIFT`：上一批出口状态与下一批入口状态不一致。
- `BATCH_CONTEXT_GAP`：本批依赖的关键状态未在上游、剧本或连续性账本中建立。
- `STANDALONE_CONTEXT_GAP`：单独观看本集时，前 10 秒无法识别行动主体、直接困境、当前目标或 `WHY_NOW`。
- `EPISODE_OPENING_DEPENDENCY`：本集开场只有看过上一集或读取简介才能理解。
- `ADJACENT_EPISODE_BRIDGE_BREAK`：上一集最后变化没有触发本集第一动作，或人物状态被重置。
- `FLASHBACK_TIME_ANCHOR_MISSING`：闪回、时间经过或返回主时间线缺少正文中的可见时间锚点。

标记必须通过改写正文消除，不能在报告中把标记改为空数组而保留原问题。

## 2.6 SOURCE_BOUNDED_CLOSURE 来源受限的闭合

完整故事单元必须闭合行动问题，不必闭合全剧事实谜团。原文只给出「某物可能与失踪亲人有关」时，可以闭合「人物决定封存、公开验证或与谁合作」，不能新增文件、签名、机关或检测结果证明关联成立。

`INFERENCE 不是` 把新谜底写入正式剧本的授权。允许推定的内容仅限不改变主线事实的表情、移动、职业流程和连接动作；一旦新增内容改变观众对身份、责任、世界规则、关键道具或结局的判断，就属于核心事实。未提供的谜底必须保留为 `OPEN_ITEM`，并用人物行动结果产生追看，而不是用编造答案制造闭合。

锁稿时从每个 `local_result` 和钩子反查来源。无法引用 `EVT` 或明确允许的连接推定时，标记 `UNSOURCED_CORE_PAYOFF` 并退回故事圣经或分集阶段。

## 2.7 SOURCE_PRESSURE_CONTRACT 原作压力保真

来源中的压力不只是一句「有危险」，还包含生效时间、触发条件、对象和后果强度。例如「**三天后的开放日必须展出，否则撤项**」不能改成「**今天停展就立即撤项**」；「资格可能受影响」不能写成「已经取消资格」。为了制造强冲突而缩短期限、升级处分或把风险写成事实，属于篡改主线因果，不属于连接推定。

每集在 `SCRIPT_SET_MANIFEST.json` 记录：

```yaml
pressure_contract:
  source_pressure: "来源原意"
  script_pressure: "剧本实际使用的压力"
  onset_and_condition: "何时、在什么条件下触发什么后果"
  source_trace: "SRC-###:范围"
  change_status: "UNCHANGED 或 USER_AUTHORIZED"
```

默认只能写 `UNCHANGED`。只有用户明确授权改变该压力时才能写 `USER_AUTHORIZED`，并在项目 `USER_OVERRIDE` 中留痕。发现剧本把「以后/可能/条件成立才发生」改成「现在/一定/已经发生」，标记 `ALTERED_SOURCE_STAKE`，`source_pressure_fidelity` 不得写 `PASS`。

## 2.8 EPISODE_TRANSITION_CONTRACT 时间线与跨集过桥

相邻两集必须先核对绝对时间、相对时间和倒计时。上一集若明确「开放日在三天后」，下一集不得写成「时间连续」并直接进入开放日；必须用场头、屏显、环境变化、人物状态或一个有效动作建立「三天后」。相反，上一集若以正在下落的杯子作钩子，下一集不得无说明跳到次日。

每集在 `SCRIPT_SET_MANIFEST.json` 记录：

```yaml
timeline:
  entry_time: "本集开场所处的明确时间状态"
  exit_time: "本集结束所处的时间状态"
  elapsed_time: "本集正文实际经过多久"
  transition_from_previous: "承接动作，或明确的时间跳转建立"
  transition_to_next: "连续承接，或下集必须建立的时间跳转"
```

检查所有屏显时间、人物说出的期限、日夜、服装伤势和流程耗时。可以省略无戏剧价值的过程，不能省略会让因果看似瞬移的时间证据。发现矛盾时标记 `IMPOSSIBLE_TIME_BRIDGE`；修复正文和跨集桥后，`timeline_continuity` 才能写 `PASS`。

## 2.9 METADATA_STRIPPED_READ 去元数据通读

锁稿前临时隐藏集头字段、`BEAT` 标题、功能标签、审稿结论和解释性项目符号，只朗读场头、动作、台词、声音与场尾。逐集以及相邻两集连读，回答：

1. 不看说明，能否知道人物此刻要什么、为什么现在必须做？
2. 每个动作是否由上一动作、信息或选择触发，而非作者把新材料摆上桌？
3. 对手是否根据主角行动改变策略？
4. 关系变化能否指出触发行为，而非靠审稿表宣称？
5. 本集结束时是否有实际结果，不只是「准备开始下一步」？
6. 同场跨集是否形成两个完整单元，而不是一个场次的上下半段？
7. 台词是否像人物在争取结果，而非编剧总结主题？
8. 相邻集连读时，日期、倒计时和「连续/稍后/次日」等标记是否真的相容？
9. 剧本使用的期限、惩罚和资格风险，是否与来源的生效条件同样准确？
10. 关键台词能否用直白句准确复述；参与转折的界面、文件和道具状态是否有建立动作？
11. 单独抽出本集时，首场前 10 秒能否识别行动主体、直接困境、本集目标和 `WHY_NOW`？
12. 上一集最后变化是否由本集第一动作直接承接；闪回和时间跳转是否有正文锚点？

任一核心答案为否，`metadata_stripped_read` 不能写 `PASS`。

## 2.10 跨批连续性

长剧分批输出时，批次边界不是叙事边界。每一批都维护人物位置、身体与情绪状态、目标、知识和秘密，关系位置，道具归属，时间与倒计时，伏笔状态和钩子债务。

新批次开始前必须读取全剧策略、全部分集卡、上一批末集完整正文和 `CONTINUITY_LEDGER.json`。只读上一批摘要会遗漏台词承诺、动作位置和情绪余波。逐项验证：

1. 上一批出口人物状态等于本批入口状态。
2. 上一批集尾动作由本批第一动作直接支付，或明确建立合法时间跳转。
3. 已公开与未公开信息没有复位或越权泄露。
4. 伤势、服装、道具、地点和流程耗时连续。
5. 关系变化累积，不因换批恢复到早期位置。
6. 关键台词 `PRIMARY_USE`、伏笔和钩子账本跨批唯一。

不一致时分别标记 `CROSS_BATCH_STATE_DRIFT` 或 `BATCH_CONTEXT_GAP`。每批完成后连读「上一批末集 + 本批全部集 + 下一批分集卡首集」；全部批次完成后执行全剧去元数据通读。

## 2.11 锁稿质量合同

`SCRIPT_SET_MANIFEST.json` 中每个锁定集必须记录完整 `story_unit`、`pressure_contract`、`timeline`、空的 `fragmentation_flags`，以及以下 `quality_gates` 全部为 `PASS`：

```yaml
quality_gates:
  source_event_fidelity: PASS
  deletion_safety: PASS
  episode_plan_fidelity: PASS
  source_bounded_closure: PASS
  source_pressure_fidelity: PASS
  timeline_continuity: PASS
  narrative_continuity: PASS
  episode_completeness: PASS
  scene_causality: PASS
  active_opposition: PASS
  visible_cost_or_consequence: PASS
  relationship_turn_evidence: PASS
  key_dialogue_fidelity: PASS
  dialogue_naturalness: PASS
  ip_dramatization: PASS
  visual_story_progression: PASS
  audience_comprehension: PASS
  local_payoff_and_hook: PASS
  first_10_seconds_hook: PASS
  standalone_episode_comprehension: PASS
  adjacent_episode_bridge: PASS
  flashback_time_anchor: PASS
  metadata_stripped_read: PASS
  duration_table_read: PASS
  cross_batch_continuity: PASS
fragmentation_flags: []
failure_flags: []
```

若本集不包含关系转变，`relationship_turn_evidence: PASS` 表示正文没有伪造关系变化；不能使用 `N/A` 绕过检查。若本集没有闪回，`flashback_time_anchor: PASS` 表示没有伪造或遗漏时间跳转，同样不使用 `N/A` 绕过检查。

## 2.12 合成对照

弱版本：角色写出三条方案，对方听完立即同意，两人宣布共同承担风险；为增强结尾，又从道具里弹出一份原文不存在的身份证明。它同时触发 `CHECKLIST_SOLUTION`、`SUDDEN_CONSENSUS`、`UNPAID_COST` 和 `UNSOURCED_CORE_PAYOFF`。

有效版本：角色先封存证据，对方因必须提交材料而准备发送旧方案；角色提出替代方案但被主管拒绝；对方主动删除能保住自己的噱头标题并签名承担延期责任，才换来一次限时验证。关系变化由行动触发，代价已经进入现实流程。

# 第三部分 · 单集独立开场与相邻集过桥契约

本规则解决两个必须同时成立的观看入口：

1. 连续观看：上一集最后的状态、钩子或动作自然触发下一集第一动作。
2. 单集观看：观众没有看上一集，也能在本集前 10 秒内知道谁正处在什么困境、本集要解决什么、为什么必须现在行动。

不能用「上集回顾」替代戏剧开场，也不能为了单集可懂重复解释整段前情。最小补课信息必须嵌在正在发生的冲突、选择、证据或危险中。

## 3.1 前 10 秒双入口

首场前 10 秒至少同时提供：

- 一个可见爆点：危险、行动、证据、反常、冲突、身份落差、不可逆选择或关系突变。
- 最小人物处境：行动主体是谁，他正在承受什么直接压力。
- 本集行动问题：他现在要完成、阻止、确认或夺回什么。
- `WHY_NOW`：为什么不能晚一点再做。

爆点不是无来源闪回、喊口号、突然打人或单独展示奇观。它必须来自本集主事件、上集钩子、已授权重排或来源允许的连接动作，并在本集得到推进或结算。

不要在开头塞入世界观、人物小传和全剧前情。若删除某条背景后，观众仍能理解本集行动，就不应放入前 10 秒。

## 3.2 STANDALONE_EPISODE_TEST

把本集干净剧本单独交给一名不知道上集内容的观众，只阅读首场前 10 秒和本集正文。观众必须能回答：

1. 谁是当前行动主体？
2. 他眼前遇到什么具体麻烦？
3. 本集当前要解决或确认什么？
4. 为什么必须现在处理？
5. 本集结束时实际得到什么？
6. 为什么愿意继续看下一集？

前四题任一无法回答，标记 `STANDALONE_CONTEXT_GAP`；只能依赖集名、简介、审稿字段或上一集才能回答，标记 `EPISODE_OPENING_DEPENDENCY`。

单集可懂不等于单集封闭。观众可以不知道全剧谜底，但不能不知道当前行动因果。

## 3.3 LAST_FRAME_FIRST_ACTION_TEST

逐对连读相邻两集，先只看：上一集局部兑现；上一集最后不可逆变化或主钩子；上游锁定的 `next_episode_first_action`；下一集第一场的首个有效动作。

必须形成：

`上一集最后变化 → 下一集第一动作 → 下一集新目标或新策略`

下一集不能重置人物位置、身体、情绪、知识、关系、道具或危险，也不能先解释几十秒再支付上集钩子。若第一动作不是由上一集产生，标记 `ADJACENT_EPISODE_BRIDGE_BREAK`。

允许用 1–3 秒动作、声音或关键短句重叠帮助单集观众进入，但不得完整复播上一集结尾；重复内容必须同时承担新一集的目标建立或策略变化。

## 3.4 时间跳转与闪回

相邻集或首场发生时间跳转时，观众必须在正文看见或听见时间证据，不能只在清单里写「闪回」：

- `CONTINUOUS`：连续动作、同一声音、未完成动作或明确「连续」状态。
- `FLASHBACK`：可见「数小时前/三日前」等进入锚点；回到主时间线时再给返回锚点。
- `ELAPSED`：用屏显、环境、服装、伤势、流程结果或台词建立经过时间。
- `PARALLEL`：用「与此同时」、共同声源、同一事件反馈或同步时点建立为何此刻切入。
- `SERIES_OPENING`：第一集开篇，不消费上集状态。

把「三日前」写成「当日稍早」、把「数日后」写成「连续」、闪回结束后直接切回现在而无提示，标记 `FLASHBACK_TIME_ANCHOR_MISSING` 或 `IMPOSSIBLE_TIME_BRIDGE`。

## 3.5 结构化合同

每集在 `SCRIPT_SET_MANIFEST.json` 写入：

```yaml
opening_contract:
  hook_type: DANGER
  visual_or_conflict_hook: "花轿突然侧倾，主角撞向轿壁"
  protagonist_and_situation: "苏棠正在被迫送往陌生婚局"
  immediate_conflict: "轿夫故意加重颠簸"
  active_goal_or_question: "她必须先稳住身体并逼停颠轿"
  why_now: "继续颠簸会令体弱身体失去行动能力"
  first_10_seconds_evidence_text: "轿身猛地向一侧倾斜"
  standalone_test_summary: "盲看可识别主角、颠轿危险、即时目标与时限"
  status: PASS

transition_contract:
  previous_episode_id: EP003
  previous_local_payoff: "上集锁定的局部兑现原文"
  previous_hook_id: HK-EP003
  planned_first_action: "上集锁定的 next_episode_first_action 原文"
  first_action_evidence_text: "轿身再次猛地侧倾"
  causal_bridge: "上一集第一次侧倾未解决，下一集继续升级并迫使苏棠反制"
  opening_time_relation: CONTINUOUS
  source_time_basis: "SRC-001:L95，花轿驶出信王府所在长街后"
  time_consistency_summary: "与上集出口均为替嫁当日送嫁途中，没有提前或重置"
  opening_time_anchor_evidence_text: "连续"
  return_to_main_timeline_evidence_text: NOT_APPLICABLE
  no_reset_proof: "人物仍在轿内，针囊在袖中，危险和身体状态连续"
  status: PASS
```

第一集使用：

```yaml
previous_episode_id: SERIES_OPENING
previous_local_payoff: NOT_APPLICABLE
previous_hook_id: NOT_APPLICABLE
planned_first_action: NOT_APPLICABLE
opening_time_relation: SERIES_OPENING
source_time_basis: "来源开篇时间事实"
time_consistency_summary: "系列开篇，没有上集时间状态"
opening_time_anchor_evidence_text: NOT_APPLICABLE
return_to_main_timeline_evidence_text: NOT_APPLICABLE
```

非第一集的 `previous_local_payoff`、`previous_hook_id` 和 `planned_first_action` 必须逐字绑定上一集锁定分集卡，禁止剧本层同义改写。`source_time_basis` 必须引用小说或事件账本的时间事实，`time_consistency_summary` 必须说明来源、分集与正文是否同日、连续、经过时间、闪回或平行；不能把「三日前」改成「当日稍早」。`first_10_seconds_evidence_text`、`first_action_evidence_text` 和适用的时间锚点必须能在干净剧本正文中找到。

## 3.6 锁稿门

以下质量门全部为 `PASS` 才能锁稿：`first_10_seconds_hook`、`standalone_episode_comprehension`、`adjacent_episode_bridge`、`flashback_time_anchor`。

# 第四部分 · 全上下文深读与权威顺序

> 本契约供授权后的精修/重写执行（流程见 [six-stage-pipeline.md](six-stage-pipeline.md) 第八节）。

## 4.1 固定阅读顺序

1. 读取 `SOURCE_MANIFEST` 和用户提供的全部原小说范围。
2. 读取锁定 IP 版本、角色小传、行为锚点、声音规则和关系签名。
3. 读取故事圣经、世界观价值观、事件账本、人物弧、信息边界和改编蓝图。
4. 读取分集规划、本批前后集卡、钩子兑现账本和批次入口出口。
5. 读取当前干净剧本、来源改编地图、关键台词账本和连续性账本。
6. 最后读取五席意见、圆桌报告和返修清单。

不得先看评分再带着结论找证据。

`REFINEMENT_MANIFEST.verified_inputs.read_order` 必须按上述顺序留下机器可检验记录；输入核验还应核对来源文件哈希和五个版本绑定。任何输入缺失或仍为测试/临时未锁定状态，都必须先返回对应上游，不得进入正式精修。

## 4.2 理解简报最低内容

`UPSTREAM_COMPREHENSION_BRIEF.md` 必须回答：

- 当前来源是完整小说还是节选，哪些结论仍是 `OPEN_ITEM`。
- 本批覆盖哪些来源事件，哪些后续因果依赖本批。
- 主角、对手和关键关系各自想要什么，为什么现在行动。
- 锁定 IP 的稳定内核、灵魂选择、缺陷、行为锚点和声音禁区。
- 本批在全剧弧线中的入口、变化、出口和下一批第一动作。
- 每集的命题、局部兑现、主钩子与支付集。
- 人物、道具、伤势、知识、关系和时间的进入与退出状态。
- 不得删除、改序或改义的来源事实与关键台词。

只复述圆桌问题、不复述原作和上游，判定 `CONTEXT_NOT_UNDERSTOOD`。

## 4.3 评审意见的权威边界

评审意见只有三种合法用途：

- 指出正文证据支持的观看或结构问题。
- 提出不改变上游事实的修改目标。
- 暴露需要返回上游的真实冲突。

出现以下情况拒绝意见：

- 要求新增来源没有的核心反转、身份、证据或救援。
- 要求人物违反锁定 IP 换取即时爽感。
- 要求取消分集已锁定的局部兑现或钩子。
- 把平台猜测、个人偏好或分数目标写成故事事实。

拒绝时写明冲突的上游版本、事实和替代处理，不得静默忽略。

## 4.4 长篇来源

长篇可以分段读取，但必须先建立全源索引，再完整读取：本批直接来源段；本批前因；本批后果和未来支付段；角色身份、关系、能力和秘密的全局证据。

不得只读当前三集对应段而误改后续伏笔。
