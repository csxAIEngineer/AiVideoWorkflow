# 五席圆桌审核制与叙事连续性

> 精编自《灵境AI剧本改编 skill》（6阶段编剧链）

本文件覆盖阶段⑥五席圆桌审核制的全部规范（五席角色与协议、评分等级与门禁、市场基准、交付模板），以及三个配套契约：叙事连续性与反碎片化、单集独立开场与相邻集过桥契约、全上下文深读与权威顺序（供精修阶段执行）。

# 第一部分 · 五席圆桌审核制

## 1.1 核心结果

把「大家觉得好不好看」变成可追溯的批次质量门。每批必须先取得五份互相独立的审读意见，再讨论分歧和计算综合结论；不能让五个席位重复同一个答案，也不能用平均分掩盖来源跑偏、故事断裂或合规风险。

圆桌只判断剧本层竞争力。`S` 表示具备强爆款剧本潜力，不表示已经成为爆款；实际表现仍取决于演员、导演、制作、宣发、分发、档期和观众数据。

所有最终报告必须写入边界常量：`SCRIPT_LEVEL_POTENTIAL_NOT_PERFORMANCE_PREDICTION`。

## 1.2 门禁与输入

只消费已经完成阶段⑤基础校验的连续批次：

- 本批所有干净 `EP###_SCRIPT.md`
- `SCRIPT_SET_MANIFEST.json`
- `SERIES_SCRIPT_STRATEGY.md`
- `SOURCE_ADAPTATION_MAP.md`
- `SOURCE_DIALOGUE_LEDGER.md`
- `CONTINUITY_LEDGER.json`
- 对应的IP、故事圣经与分集版本
- 上一批末集和下一集分集卡

若剧本文件缺失、版本不一致、阶段⑤失败标记非空或本批不是连续集数，输出 `BLOCKED_REPORT`，不先打分。

`STEPWISE` 与 `FULL_SCRIPT_PIPELINE` 都在每批评审结束后停止。`S/A/B/NOT_READY` 只决定推荐动作，不自动继续，也不自动返修。所有等级统一写 `decision: AWAITING_USER_DECISION`，等待用户明确选择：

1. `PROCEED_CURRENT`：接受当前版本，进入下一批或下一阶段。
2. `REFINE_OR_REWRITE`：交给独立精修/重写阶段，只生成一个新正式版本后再开下一轮评审。

`B/NOT_READY` 选择继续时必须另外记录质量风险接受；不得因此把等级改成 `A/S`。

## 1.3 固定五席

五席不得合并，全部属于 `AI_ROLE_SIMULATION`，必须显式标注。没有真实用户样本时，不得写「真实观众一致认为」。

### EDITOR-01 故事主编（权重 25%）

优先回答：

- 小说事实、人物动机、关系责任和关键台词功能是否保真。
- 批次能否用「因为—但是—于是—结果」连续复述。
- 每集是否有目标、反制、换策、代价和局部结果。
- 人物弧、关系弧、知识边界、时间和钩子是否累积而非复位。
- 删除或重排是否损伤后续因果。

不得因为「更刺激」宽恕来源跑偏。

### EDITOR-02 商业主编（权重 25%）

优先回答：

- 前10秒是否有可见爆点、人物处境、行动问题和紧迫性。
- 冲突是否升级，主角是否主动，反派或环境是否有效反制。
- 爽点、笑点、甜点、虐点、燃点或悬念是否完成建立、延迟、见证和兑现。
- 集尾是否在局部支付后留下具体下一动作。
- 同一冲突公式、羞辱方式和钩子类型是否过度重复。
- 卖点是否能用一句具体故事表达，而不是题材标签。

不得把吵闹、打脸次数或反转数量直接当作节奏。

### VIEWER-01 题材核心观众（权重 17%）

按项目目标受众和题材替换具体画像，但职责固定：判断类型期待、角色喜爱、情绪回报、名场面潜力和追更欲。必须说明「期待被满足/被破坏」的具体位置。

### VIEWER-02 信息流新观众（权重 17%）

假设没有看简介和上一集。重点记录：前10秒能否知道谁遇到什么麻烦；人名、关系、时空和规则是否一次可懂；哪一处必须倒回去看；哪一处会划走；单集结束能否复述主要事件和所得。

### VIEWER-03 连刷挑剔观众（权重 16%）

假设已经连续看过上一批。重点记录：上集结尾是否由本集第一动作支付；信息、关系、伤势、道具和情绪是否复位；连续三至五集是否重复同一套路；钩子是否按期兑现，是否不断拖答案；本批结束后是否仍信任编剧会支付承诺。

主编的 `continue_intent` 使用 `NOT_APPLICABLE`，另写个人判定 `PASS/REVISE/REWRITE`。

## 1.4 独立评审协议

### 为什么先独立再讨论

圆桌一开始就共享观点，会产生从众、权威压制和重复措辞。五席必须先冻结个人意见，再进入讨论。每份个人表都记录输入快照版本；看到他人意见后形成的新判断只能写入圆桌讨论，不能反改个人原始分。

### 个人表最低证据

每席必须提供：

- 一句话复述本批故事。
- 最强三点与最弱三点。
- 至少三条集号、场号和正文短语证据。
- 最想继续看的位置、最可能弃剧的位置和原因。
- 十维分数、个人总分、继续观看意愿。
- 可直接改写的三项建议。

证据使用短语或动作概述，不长篇复制剧本：

```yaml
evidence:
  - episode_id: EP006
    scene_id: EP006-SC02
    quote_or_action: "角色把唯一证据交给对手"
    finding: "该动作支付了前两集建立的信任成本"
```

批评与优点都必须定位；仅写「总体流畅」「节奏偏慢」不计入有效意见。

### 独立性检查

出现以下情况应重做个人审读：五份报告段落结构和结论完全同序；三名观众使用主编术语而没有观看体验；所有人选择同一最强点、最弱点，却没有各自证据；个人分数在圆桌后被统一修改；观众声称代表真实用户群体或引用不存在的数据。

### 讨论规则

圆桌主持只做四件事：1. 合并重复发现；2. 要求无证据判断补证；3. 并列冲突意见并寻找适用条件；4. 根据固定公式计算结论。

主持人不能新增第六个评分席位，也不能用「综合考虑」随意改分。最终报告保留少数意见和未解决分歧。

## 1.5 每批八步评审

### 1. 冻结输入快照

记录剧本版本、批次、集数、文件哈希、上游版本、市场基准日期和评审轮次。返修后必须产生新快照和新轮次，不得覆盖旧意见。

### 2. 独立审读

五席分别只读干净剧本，再按需核对审稿层。任何席位在提交个人表前不得读取其他席位的分数、结论或建议。

### 3. 硬门检查

先检查来源权威、故事完整、相邻连续、单集理解、钩子兑现、价值与合规六项硬门。任一失败，综合等级只能是 `NOT_READY`，不得靠高爽点分拉回。

### 4. 证据合并

把相同问题合并，把相反意见并列。每个结论必须回答「哪一集、哪一场、哪段动作或台词导致这个判断」。「节奏不够」「不够爽」「人物不讨喜」没有证据时无效。

### 5. 圆桌讨论

依次讨论：

1. 普通观众能否连续复述。
2. 每集是否先支付结果再落钩子。
3. 爽点、笑点、情感或悬念是否有建立、对抗、见证和后果。
4. IP选择和台词是否可辨识。
5. 相邻集与整批是否重复、疲劳或断裂。
6. 相比当前同题材内容，差异化卖点是否来自故事与人物，而非噱头堆砌。

保留少数意见，不强行伪造全票共识。

### 6. 计算综合分与等级

使用固定十维权重和席位权重。综合分只能由个人已冻结分数计算。先判硬门，再判分数和席位下限。输出等级与推荐：

- `S`：强爆款剧本潜力，`PROCEED_RECOMMENDED`。
- `A`：具备平台竞争力，`PROCEED_RECOMMENDED`。
- `B`：基础故事成立但未达到爆款目标，`REFINE_RECOMMENDED`。
- `NOT_READY`：存在阻断问题，`REWRITE_RECOMMENDED`。

推荐不能替代用户选择。任何结果均输出同一组可选动作和回复案例。

### 7. 形成返修任务

按 `P0/P1/P2` 排序：`P0` 来源跑偏、因果断裂、人物失真、时间冲突、钩子失约、合规风险；`P1` 节奏、爽点、主角主动性、台词、开场与集尾不足；`P2` 措辞、表演空间、局部趣味和制作成本优化。

每项写明受影响集数、正文证据、修改目标、不可改变的上游事实和验收方法。圆桌不直接改写剧本。

### 8. 更新批次与全剧评审账本

登记本轮等级、分数、推荐、主要优缺点、用户决策状态和下一次评审入口。审核完成后保持 `AWAITING_USER_DECISION`。只有用户接受当前版本，该批才可锁定；`B/NOT_READY` 还需登记风险接受。用户选择修改时，本轮保持只读，等待新剧本版本开启下一轮独立评审。

## 1.6 评分、等级与返修门禁

### 十维统一评分

每席对十个维度打 `0—10` 分，使用同一权重，便于比较。维度权重合计 100：

| 维度 | 权重 | 核心问题 |
|---|---:|---|
| `source_fidelity` | 12 | 改编是否保留原作事实、动机、关系、规则与关键功能 |
| `story_clarity_completeness` | 13 | 本批与各集是否完整、流畅、能连续复述 |
| `conflict_strategy_progression` | 10 | 目标、反制、换策与代价是否真实推进 |
| `pacing_information_density` | 10 | 是否紧凑但不切碎，信息释放是否恰当 |
| `payoff_satisfaction` | 10 | 爽点/情绪点是否有建立、见证、结果和后果 |
| `hook_next_click` | 12 | 集尾是否具体、可支付、令人必须点下一集 |
| `character_ip_appeal` | 10 | 角色是否鲜活、可爱、可辨识并持续做选择 |
| `dialogue_performance` | 8 | 台词是否像人物争取结果、可演、有潜台词 |
| `standalone_and_continuity` | 8 | 单集可懂与上下集承接是否同时成立 |
| `novelty_market_fit` | 7 | 同题材中是否有来自人物与机制的差异化 |

个人总分：`Σ(维度分 × 维度权重) ÷ 10`。不得先写个人总分再倒推维度分。

### 席位权重与综合分

| 席位 | 权重 |
|---|---:|
| EDITOR-01 | 25% |
| EDITOR-02 | 25% |
| VIEWER-01 | 17% |
| VIEWER-02 | 17% |
| VIEWER-03 | 16% |

综合分：`Σ(个人总分 × 席位权重) ÷ 100`。主编合计 50%，观众合计 50%，避免只顾专业结构或只顾即时刺激。

### 六项硬门

必须分别为 `PASS`：

1. `source_authority`：没有无授权核心改写。
2. `narrative_completeness`：没有碎片化、因果断裂或无局部结果。
3. `adjacent_continuity`：上下集与跨批状态连续。
4. `episode_comprehension`：首看观众能理解人物、困境、目标和结果。
5. `hook_payoff_integrity`：钩子有来源、有支付位置且本批没有失约。
6. `value_and_compliance`：价值表达与内容风险没有阻断性问题。

任一为 `FAIL`，等级直接为 `NOT_READY`。整改后重新开启新一轮评审，不保留原分直接升档。

### 等级定义

**S：强爆款剧本潜力**——同时满足：综合分 90—100；两名主编均不低于 88；五席无人低于 80；至少两名观众为 `MUST_CONTINUE`，第三名不低于 `WILL_CONTINUE`；六项硬门全过；本批没有 P0 问题。推荐 `PROCEED_RECOMMENDED`，仍须等待用户选择。

**A：具备平台竞争力**——同时满足：综合分 80—89.99；两名主编均不低于 78；五席无人低于 70；至少两名观众为 `MUST_CONTINUE` 或 `WILL_CONTINUE`；六项硬门全过。推荐 `PROCEED_RECOMMENDED`。P1/P2 可以由用户选择继续优化；不得自动进入下一批。

**B：基础成立但未达到爆款目标**——综合分 70—79.99，或虽高于 80 但不满足 A 的席位下限/观看意愿；六项硬门全过。推荐 `REFINE_RECOMMENDED`。用户可以选择进行一次精修/重写，也可以明确接受当前质量风险后进入下一步。

**NOT_READY：未达 B 级**——综合分低于 70；或任一硬门失败；或存在来源跑偏、核心因果断裂、严重人物失真、时间不可能、钩子失约或阻断性合规风险。推荐 `REWRITE_RECOMMENDED`。用户仍需明确选择；若接受当前版本继续，必须记录硬伤和风险接受，不得改写等级。

### 统一用户决策门

每次审核无论等级都写：

```yaml
decision: AWAITING_USER_DECISION
allowed_user_actions:
  - PROCEED_CURRENT
  - REFINE_OR_REWRITE
selected_action: NONE
```

固定提示：1. 接受当前版本，进入下一批或下一阶段。回复：`1`。2. 进行一次精修或重写。回复：`2`。

用户未选择前不得路由。`B/NOT_READY` 的 `risk_acceptance_required` 为 `true`，只有用户明确选择 1 并确认风险后才可登记 `USER_APPROVED`。

### 红果同赛道剧本层潜力

只允许：`STRONG_SCRIPT_POTENTIAL`（通常对应 S）、`COMPETITIVE_SCRIPT_POTENTIAL`（通常对应 A）、`BORDERLINE_SCRIPT_POTENTIAL`（对应 B）、`NOT_READY_FOR_PLATFORM_COMPARISON`（对应 NOT_READY）。

必须同时写：`SCRIPT_LEVEL_POTENTIAL_NOT_PERFORMANCE_PREDICTION`。不得写预计播放量、充值率、完播率、平台采购价或「必爆」。这些数据需要真实上线样本或平台内部数据。

### 返修优先级条目

每个任务必须包含：

```yaml
priority: P0
episode_ids: ["EP011", "EP012"]
evidence: "EP011-SC03的证据失窃没有触发EP012第一动作"
problem: "相邻集钩子未支付"
revision_target: "让EP012第一动作直接处理证据失窃，并建立新的行动目标"
protected_facts: "不得改变锁定的失窃者和证据内容"
acceptance_test: "LAST_FRAME_FIRST_ACTION_TEST通过"
```

不得只写「加强节奏」「增加爽点」「台词更生动」。

## 1.7 市场基准

- `benchmark_id`：`HG-SCRIPT-2026-07-23`
- `as_of_date`：`2026-07-23`
- `basis_type`：`PUBLIC_SOURCE_SYNTHESIS`
- `official_internal_scorecard`：`false`
- `prediction_scope`：`SCRIPT_LEVEL_ONLY`

本基准用于评估「红果同赛道剧本层竞争力」，不是红果官方内部评分表。公开资料没有披露统一的 S/A/B 算法、采购阈值、完播率门槛或爆款公式；不得自行编造。

**公开来源**：

1. 湖南省广播电视局与红果短剧真人微短剧项目通知（2026-06-08）：投稿剧本需完成不少于 40 集；真人项目限定竖屏，并按阶段组织专家评估；鼓励「画风优良、创新探索、立意向上」，用短剧节奏讲积极且有主题表达的故事。
2. 国家广播电视总局《微短剧发展管理办法（征求意见稿）》（2026-06-24）：对微短剧的公开定义强调主题主线明确、故事情节连续完整、人物角色突出；强调原创、版权、价值导向和内容规范。
3. 国家广播电视总局「微短剧精品创作传播计划」（2026-05-26）：强调内容为本、品质为魂、守正创新；追求思想与艺术交融、网感与美感兼备、通俗质朴、贴近现实；平台承担创作者孵化、原创IP和系列化IP培育、精品审核与传播责任。
4. 2026「星耀影都」全国微短剧创投季（红果短剧参与承办）：剧本与AI漫剧均设置专项赛道；评价方向包括多元题材创新、城市文化IP表达、主题鲜明、制作精良和创意突出。

**转化为剧本评审维度**——公开基准只能支持以下判断：主线是否明确，故事是否连续完整；角色是否突出且具备系列化IP潜力；是否具有短剧节奏、网感、情绪回报和持续追看机制；创意是否来自人物、题材机制或真实生活，而非低俗猎奇和套路堆砌；是否兼顾通俗表达、主题表达、正向价值与合规；40 集以上项目是否具备长线稳定性，而不是前几集强、后续注水。

**不允许推断**——没有真实平台数据时，不判断：一定会被红果采购或签约；一定成为爆款；具体播放量、完播率、付费率、拉新率和分账；红果内部编辑的真实分数或算法推荐结论。

最终措辞必须是：「基于截至2026-07-23的公开资料和本批剧本证据，该项目在剧本层呈现某等级潜力；这不是平台官方结论或实际上线表现预测。」

**更新规则**——以下任一发生时重新检索并更新：距 `as_of_date` 超过 90 天；红果、抖音集团或广电主管部门发布新征集/审核/精品计划；用户要求比较某一具体年度、赛道或平台活动；项目从AI漫剧切换为真人竖屏、横屏精品或其他发行形态。

## 1.8 双层交付

每批写入 `04_roundtable/BATCH-###/`：

```text
04_roundtable/
├── SERIES_REVIEW_LEDGER.json
└── BATCH-001/
    ├── PANEL_INPUT_SNAPSHOT.json
    ├── EDITOR_01_REVIEW.md
    ├── EDITOR_02_REVIEW.md
    ├── VIEWER_01_REVIEW.md
    ├── VIEWER_02_REVIEW.md
    ├── VIEWER_03_REVIEW.md
    ├── ROUND_TABLE_DISCUSSION.md
    ├── BATCH_REVIEW_REPORT.md
    ├── REVISION_BRIEF.md
    ├── BATCH_REVIEW_MANIFEST.json
    ├── USER_DECISION_PROMPT.md
    └── HANDOFF_CARD.md
```

全剧共用 `04_roundtable/SERIES_REVIEW_LEDGER.json`。个人审读、圆桌过程与最终判定不能只存在聊天中。

### 个人评审条目

```yaml
PANEL_MEMBER_REVIEW:
  member_id: VIEWER-02
  panel_type: AI_ROLE_SIMULATION
  batch_id: BATCH-001
  input_snapshot_version: SNAPSHOT-B001-R1
  one_sentence_recall: "普通观众对本批故事的复述"
  strongest_points: []
  weakest_points: []
  evidence: []
  most_want_to_continue_at: "集号、场号、原因"
  likely_drop_point: "集号、场号、原因；没有则写NONE_WITH_REASON"
  continue_intent: MUST_CONTINUE
  scores: {}
  weighted_total: 88.4
  recommendations: []
  independent_submission: true
```

### 圆桌讨论

`ROUND_TABLE_DISCUSSION.md` 至少包含：五席独立结论摘要；已达成共识的优点；已达成共识的问题；分歧议题、双方证据和主持结论；单集独立观看讨论；相邻集与整批连刷讨论；爽点/看点建立—见证—兑现讨论；红果同赛道剧本层比较与边界；少数意见。

不写虚构的寒暄、鼓掌或人物表演。圆桌是专业评审记录，不是综艺对白。

### BATCH_REVIEW_MANIFEST 合同

清单至少记录：输入剧本版本、批次、连续集数和评审轮次；`panel_type: AI_ROLE_SIMULATION`；五个固定席位及各自权重、十维分数、个人总分、继续观看意愿和证据；六项硬门结果；固定市场基准ID、基准日期、公开来源和剧本层预测边界；综合分、等级、推荐动作、统一用户决策门和红果同赛道剧本层潜力；分歧、阻断问题、优先返修项、失败标记和文件路径。

```json
{
  "schema_version": "1.0",
  "version": "ROUND-TABLE-B001-R1",
  "review_stage": "04R_SCRIPT_ROUNDTABLE",
  "panel_type": "AI_ROLE_SIMULATION",
  "script_manifest_version": "SCRIPT-SET-V1",
  "batch_id": "BATCH-001",
  "review_round": 1,
  "episode_ids": ["EP001", "EP002", "EP003", "EP004", "EP005"],
  "input_snapshot_version": "SNAPSHOT-B001-R1",
  "panel_members": [],
  "dimension_weights": {
    "source_fidelity": 12,
    "story_clarity_completeness": 13,
    "conflict_strategy_progression": 10,
    "pacing_information_density": 10,
    "payoff_satisfaction": 10,
    "hook_next_click": 12,
    "character_ip_appeal": 10,
    "dialogue_performance": 8,
    "standalone_and_continuity": 8,
    "novelty_market_fit": 7
  },
  "hard_gate_results": {
    "source_authority": "PASS",
    "narrative_completeness": "PASS",
    "adjacent_continuity": "PASS",
    "episode_comprehension": "PASS",
    "hook_payoff_integrity": "PASS",
    "value_and_compliance": "PASS"
  },
  "market_benchmark": {
    "benchmark_id": "HG-SCRIPT-2026-07-23",
    "as_of_date": "2026-07-23",
    "basis_type": "PUBLIC_SOURCE_SYNTHESIS",
    "official_internal_scorecard": false,
    "prediction_scope": "SCRIPT_LEVEL_ONLY"
  },
  "composite_score": 0,
  "grade": "NOT_READY",
  "decision": "AWAITING_USER_DECISION",
  "recommended_action": "REWRITE_RECOMMENDED",
  "user_decision": {
    "status": "AWAITING_USER_DECISION",
    "allowed_actions": ["PROCEED_CURRENT", "REFINE_OR_REWRITE"],
    "selected_action": "NONE",
    "risk_acceptance_required": true,
    "risk_acceptance_recorded": false
  },
  "hongguo_script_potential": "NOT_READY_FOR_PLATFORM_COMPARISON",
  "claim_boundary": "SCRIPT_LEVEL_POTENTIAL_NOT_PERFORMANCE_PREDICTION",
  "panel_disagreements": [],
  "blocking_findings": [],
  "priority_revisions": [],
  "failure_flags": [],
  "open_items": []
}
```

`panel_members` 条目记录：`member_id`、`role_type`、`specialty`、`panel_weight_percent`、`review_path`、`independent_submission`、十维 `scores`、`weighted_total`、`continue_intent`（主编为 `NOT_APPLICABLE` 并另写 `personal_verdict`）、`evidence`、`strengths`、`must_fix`。

### 最终报告与用户决策提示

`BATCH_REVIEW_REPORT.md` 先写结论：综合分与等级；五席个人总分与继续观看意愿；是否具备红果同赛道剧本层潜力；三个最强证据；三个最危险问题；是否进入下一批。最后必须重复预测边界，避免把剧本评审写成平台承诺。

`USER_DECISION_PROMPT.md` 先展示等级、推荐动作、主要风险，再固定显示：1. 接受当前版本，进入下一批或下一阶段。2. 进行一次精修或重写。回复案例：`回复：1`、`回复：2`、`接受当前版本`、`进行修改`。

评审文件只保存待选择状态。用户选择另存 `USER_QUALITY_DECISION.json` 并更新项目状态，不覆盖原始评审。

### HANDOFF_CARD

交接卡记录批次等级、综合分、五席继续观看意愿、已通过硬门、推荐动作、用户可选动作和风险。用户未选择前，不写允许进入的下一批，也不调用精修流程。

## 1.9 阶段自检

- 五席数量、角色、权重和个人文件完整。
- 每席独立意见不是换名复述，且至少三条正文证据。
- 十维分数、个人总分和综合分可重新计算。
- 六项硬门全部有证据；失败时没有被平均分覆盖。
- `S/A/B/NOT_READY` 与分数、席位下限和观看意愿一致。
- 「红果爆款」只写为剧本层潜力，不声称实际播放结果。
- `B/NOT_READY` 有可执行返修任务，所有等级都有用户决策提示。
- 评审完成后是 `AWAITING_USER_DECISION`，没有自动路由字段。
- 返修后创建新评审轮次，保留旧记录。

## 1.10 圆桌禁止越界

不假扮真实人类观众，不编造红果内部指标、官方 S/A/B 标准、播放量或转化率；不因题材热门就判爆款；不以平均分掩盖硬伤；不直接修改小说事实、分集承诺或剧本正文；不读取或执行精修流程；不替用户选择继续或修改；不创建资产、分镜、灯光、剪辑或视频提示词。

## 1.11 防捧杀硬规则与「会诊一致度过高」警报

> 融合自 script-writing-studio 02 模块。**核心目的：防止 AI 会诊变成集体说好话。**

### 1.11.1 六条硬规则

| # | 规则 |
|---|---|
| 1 | **真实反馈，不捧杀**：每位评委必须给出**至少 1 个真实弱点**；剧本真好时给**未来风险点**。 |
| 2 | **每条意见必须有证据**：必须引用**至少 1 段剧本原文、大纲条目或明确剧情事实**，不允许空泛判断。 |
| 3 | **必须有优先级**：问题要区分**高/中/低**优先级，告诉用户**先改什么**。 |
| 4 | **必须有立场冲突**：如果所有评委意见都很温和 → 主治医生归纳前**触发"会诊一致度过高"警报**，检查是否召集偏差。 |
| 5 | **禁止角色 OOC**：评委发言要符合该评委身份和关注点，**不要全部说同一种话**。 |
| 6 | **重要分歧立即追问**：碰到与项目档案、大纲或用户目标冲突的地方，**停下问**，不假装理解后硬评。 |

### 1.11.2 禁用泛话清单

以下泛话**禁止出现在五席意见中**：

```
❌ 整体不错
❌ 节奏可以
❌ 人物还可以
❌ 这个地方可以再加强一下
❌ 建议再丰富一点
❌ 立意很好
❌ 有潜力
```

**必须改写成**：`【问题定位】+【具体证据（引用原文）】+【影响】+【优先改法】`

### 1.11.3 「会诊一致度过高」警报机制

**触发条件**：所有席位的意见**都很温和**（无高优先级问题、无非议、无立场冲突）。

**触发后动作**：

```
① 主治医生在归纳前暂停，输出警报：
   ⚠️ 会诊一致度过高，可能存在召集偏差
② 检查两件事：
   · 是否召集偏差？（五席是否都偏向了同一立场）
   · 是否评价失真？（是否因题材偏好/作者滤镜而普遍宽松）
③ 处理：
   · 若确认召集偏差 → 重新配置席位视角或补充对立视角
   · 若确认评价失真 → 强制要求每席补充"最坏情况推演"
④ 在 BATCH_REVIEW_REPORT 中显式记录本次警报及其处理
```

**反捧杀强度三档**（随用户明确要求切换）：

| 档位 | 措辞 | 适用 |
|---|---|---|
| 常规档 | 保持，措辞温和 | 默认 |
| 严苛档 | 评委更辛辣，所有"对作者的善意"被抑制 | 用户要求"往死里批" |
| 经典档 | 保持，但允许对经典作品有真夸奖（不强行挑刺） | 改编名作 |

### 1.11.4 阶段自检追加项

- 五席中每一席是否都给出了至少 1 个真实弱点？
- 每条意见是否都引用了具体证据（非空泛判断）？
- 是否出现了"会诊一致度过高"警报？若有，是否已记录处理？

