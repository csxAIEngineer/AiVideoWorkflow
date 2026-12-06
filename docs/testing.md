# AiVideo 测试固定流程与测试点

单一入口：**`scripts/run_tests.sh`**（零新依赖：bash + 仓库 venv + node）。
默认全离线、确定性、**不调真实模型、不起真实后端**；任一层失败 → 退出码非 0。日志在 `logs/tests/<层>.log`。

## 怎么跑

```bash
scripts/run_tests.sh                 # 全离线 5 层（manifest/backend/web/mini-static/mini-e2e）
scripts/run_tests.sh --real          # 追加真实模型流程验证（耗额度/时间，止于 feed）
scripts/run_tests.sh --only backend  # 只跑某层（逗号分隔多层）
scripts/run_tests.sh --list          # 打印测试点清单
scripts/run_tests.sh --collect       # 后端用例收集数
AIVIDEO_TEST_PYTHON=/path/python scripts/run_tests.sh   # 覆盖解释器
```

解释器优先 `.venv-test` → `.venv-review` → `python3`（须含 pytest + psycopg/argon2）。
后端用 **pytest**（`tests/conftest.py` 逐测试隔离 `.env` 的 PG/鉴权）；不要用 `python -m unittest`（不读 conftest，会继承开发机 .env 致假失败）。

## 分层（固定顺序）

| # | 层 | 命令 | 覆盖 | 是否调模型/后端 |
|---|---|---|---|---|
| 1 | manifest | `gen_rpc_manifest.py --check` | front/methods.js == end/server.py METHODS（47 方法） | 否 |
| 2 | backend | `pytest tests` | 后端离线全量（142 模块，1898 通过 / 1 跳过） | 否 |
| 3 | web | `node tests/test_watch_poll.js` + `test_front_auth.js` + `test_fast_driver.js` + `test_canvas_graph.js` + `test_basic_page.js` | 轮询/快照/驱动布防、登录/401/主题/静态接线、快出 paused 低频通道、节点图画布纯函数、Basic 门卡/画布接线/布局回归 | 否 |
| 4 | mini-static | `miniprogram/dev/check.js` | 语法/JSON/路由四件套/require+导出/WXML 配对/util 契约/瘦执行器契约/素材光标插入（8 组） | 否 |
| 5 | mini-e2e | `miniprogram/dev/harness.js` | 自管 mock，场景 A~I（82 断言） | 否（mock） |
| 6 | real（`--real`） | `scripts/real_flow_check.py` | 真实模型 剧本→资产→分镜→封装，**止于 feed，不出图/出片** | 是 |

## 测试点清单

### 1 manifest — RPC 契约
- `front/methods.js` 与 `end/server.py` METHODS 一致；`tests/test_rpc_contract.py` 再钉（前端方法集⊆注册表 / owner 元数据 / 分发）。

### 2 backend — 后端离线全量（按主题）
- **门策略 / 快出 / 精修**：`gate_policy`、`fast_real_flow`（6 真实案例端到端）、`auto_gates`、`auto_chain_flow`、`confirm_drift`、`confirm_context_hash`、`asset_slot_fill`、`noop_repair_accounting`、`script_accept`、`script_review`、`script_revision`、`script_opinion`、`opinion_candidate_gates`、`delivery_retired`、`acceptance_gaps`
- **Basic/Pro 拆分（tier/canvas/script_authority）**：`tier_capabilities`（能力门控）、`kernel_purity`（内核不读 tier）、`canvas_nodes`（画布节点模型）、`script_authority`（确认版本/剧情权/归属路由）、`tier_rpc_gate`（RPC 门控）、`fast_budget_ceiling`（项目级成本上限 B3）
- **立项 / 锁 / 意图**：`intake_brief_tokens`、`drill_intent_capture`、`a3_lock_prompt`、`duration_choices`、`seam_choices`、`scene_lock_mode`、`locks_durability`、`optimize_brief`、`product_names`
- **剧本 / 资产 / 分镜 / 封装 结构与机检**：`script_skeleton`、`script_cast_gate`、`script_cast_bold`、`script_chain`、`script_two_critics`、`script_formal_skill`、`script_format_normalize`、`script_loading`、`script_stop_left_notice`、`asset_skeleton`、`asset_blocks`、`asset_first_check`、`asset_gate_escape`、`asset_prompt_shape`、`asset_subject_identity`、`asset_voice_hard_check`、`asset_voice_label`、`asset_image_no_labels`、`asset_skeleton_no_cast`、`p2_asset_loop`、`fold_refill`、`skeleton_fold`、`storyboard_contract`、`storyboard_skeleton`、`storyboard_dialogue_no_emotion`、`storyboard_asset_prompt`、`feed_shot_skeleton`、`feed_ready_check`、`feed_style_lock`、`feed_packing_plan`、`feed_packing_collapse`、`feed_dialogue_coverage`、`feed_dialogue_noise`、`feed_unit_dialogue`、`feed_debug_log`、`seam_ledger`、`seam_skeleton`、`shot_contract`、`shot_contract_view`、`shot_duration_badge`、`sk03_trim_contract`、`board_shots`、`prompt_handoff`
- **返修 / 修订图**：`repair_graph`、`repair_rules`、`repair_story_graph`、`revise_graph`、`revise_prompt`、`rc1_rc2_repair`、`script_repair_graph`、`rerun_from`、`retouch`
- **渲染 / 出片 / 媒体**：`render_loop`、`render_split`、`image_node`、`image_store`、`minimax_image`、`download_retry`、`media_range`、`clip_limit`、`soundtrack`、`job_steps`、`worker_complete`、`worker_state_rpc`、`task_queue_wait_state`、`canvas_output_status`、`trace_list_display`、`trace_replay`
- **账户 / 鉴权 / 传输 / 存储**：`auth_rpc`、`account_pg`、`wx_login`、`migrate_pg`、`rpc_hardening`、`project_api`、`project_tick`、`project_list_summaries`、`store_contract`、`transport_asset_io_units`、`upload_binding`、`upload_coverage_gate`、`upload_semantic_coverage`、`delete_safety`、`static_cache`、`h6_retention`
- **模型客户端 / 技能 / 架构**：`qwen_api`、`qwen_env`、`qwen_vision`、`text_route`、`text_ask_meta`、`parse_route_fallback`、`route_skill`、`skill_templates`、`skill_archive`、`critic_skill`、`roundtable_split`、`agents_rpc`、`agent_layout`、`generator_layout`、`llm_jobs`、`json_object`、`extensibility`、`import_contract`、`process_split`、`stage_split_facade`、`stage_loops`、`suite_graph`、`suite_graph_debug`、`no_debug_instrumentation`、`hook_capability`、`emotion_list_gate`、`dialogue_pollution_gate`、`director_pipeline`、`draft_material_labels`、`chat_column_scroll`、`chat_media_display`、`crew`、`review_truncation`

### 3 web — 前端 node
- `test_watch_poll.js`：轮询/快照字段/快出驱动布防撤防（9 断言）
- `test_front_auth.js`：登录/401 跳转/主题/静态接线（7 断言）
- `test_fast_driver.js`：快出 paused 低频通道 / 失败迹象首问一次 / 两次询问间隔下限 / 用户暂停不自动恢复（5 断言）
- `test_canvas_graph.js`：节点图画布纯函数（groupByKind/isSolidEdge/deriveEdges/dirtyLabel/describePatchResult/describeTierError/fitView，7 断言）
- `test_basic_page.js`：Basic 三问/交付门/错误卡/文案原文/画布接线/布局回归（9 断言）

### 4 mini-static — 小程序静态（8 组）
syntax（全部 .js `node --check`）/ json / pages 路由四件套 / require 可解析+导出名 / WXML 标签配对 / util 契约（config/rpc/format/autopilot/wxlogin/materials）/ 瘦执行器契约（autopilot 走 policy.decide、硬编码矩阵已删、mock 实现 decide/mode）/ 素材（光标插入/重编号/创建参数 + 首页选图接线 + create 透传）

### 5 mini-e2e — 小程序端到端（自管 mock，82 断言）
- **A** 全自动出片 **B** 手动切换 **C** 容错（404/stop） **D** cookie jar 键一致
- **E** 决策表变体（suspect / 废止交付门 / 技术停点 / 锁序列 aspect+combat）
- **F** `--auth` 媒体链路（401 门 / 相对地址 / Cookie 下载 / 保存相册）
- **G** `--auth` 微信静默登录（getWxid 持久化 / silentLogin / 免 auth.login / 非法 wxid 400）
- **H** 瘦执行器（policy.decide 驱动 / directive 执行 / rule_id+note / sig 去重 / manual 不调 decide / wait_human / error）
- **H7** 渲染失败有界自愈（reset≤2 / 用户暂停不自动恢复 / 成片先交付）
- **I** 图素材上传（create materials 归一 `【U1 title】` / 光标标签保留中部 / 超 8MB 413 / 坏 base64 400 / 无素材原样）

### 6 real（`--real`）— 真实模型流程
`scripts/real_flow_check.py`：真实模型跑 剧本→资产→分镜→封装，**止于 feed，绝不进 render/出图/出片**；需 `.env` 密钥，耗额度/时间，默认不跑。

## 与"不卡机检"保障的关系
门策略/快出/精修的真实卡死案例与保障矩阵见 [gate-policy.md](gate-policy.md) §9–§11；
其端到端回归落在 `tests/test_fast_real_flow.py`（backend 层）与 harness H/H7（mini-e2e 层），由本固定流程统一覆盖。
