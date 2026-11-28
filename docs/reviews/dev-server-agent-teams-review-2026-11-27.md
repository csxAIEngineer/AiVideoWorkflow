# dev-server 分支 Agent Teams 评审报告（2026-11-27）

> 整合员报告。输入：五路专项评审（剧本链路 SF、资产锁定 AL、架构 AR、技能 SK、错误与测试 ER）共 51 条 finding 及交叉验证结论。
> 处理规则：rejected 剔除（本轮无）；confirmed 保留原严重度；**未获得交叉验证 verdict 的条目一律标注「待核实」**（本轮恰全部为 P2，无需降级）。
> 合并同根因条目 4 组：ER-01←SF-08+AL-9（调试插桩）、AL-6←ER-02（locks 非原子写/静默重置）、AL-8←AR-08（快照 shim 双模块身份）。合并后共 **47 条**，另加整合员复核新增 IN-01（测试库残留致迁移测试红，P2）共 **48 条**：P0×2、P1×22、P2×24（其中 P2 待核实 16 条）。
> 所有行号证据均来自评审员只读核查与交叉验证复现，整合员另行运行了 `git log --oneline main..dev-server`（79 个提交）与全量 pytest 复核。

---

## 一、任务进展概览（基于 git log main..dev-server 的 79 个提交）

`git log --oneline main..dev-server | wc -l` = **79**（含 9 个 merge 提交）。按主题归纳：

| 主题 | 提交数 | 代表提交 | 完成度判断 |
|---|---|---|---|
| 账户系统/认证/PG | 8 | d21edc9（PG 数据层/认证核心/迁移/登录页）、f96cd85（会话中间件/归属过滤/管理接口）、2a53fd7/5a826dd（admin 会话）、5894231（compose profile pg） | **第一阶段功能完成**（登录/归属/管理后台/双后端部署齐备）。但双存储抽象未统一：SQLite 分支静默丢弃 user_id（AR-06），SQLite 墓碑纯内存与 PG 持久墓碑不对称（AL-5）。当前 auth 强制依赖 PG，无实际越权，属一致性收尾未完。 |
| 评审修复/删除安全 | 2 | ce8eba0（落实上轮评审 P0/P1，测试恢复全绿 1054）、091051a（删除项目停 worker+墓碑） | **部分完成**。ce8eba0 修复了上轮报告项，但本轮仍复现 2 个 P0（SF-01 context_hash 断裂、AL-1 资产锁位置绑定），且关键交接函数零测试覆盖（SF-04）；091051a 的删除协议在 replace=True 覆盖注册、forget_project 清停止标记、SQLite 内存墓碑三处留有复活窗口（AL-4/AL-5）。 |
| 性能/缓存/媒体分发 | 11 | c38fba0（RPC gzip+内容哈希缓存）、7dd4be6/0992303（历史列表瘦查询）、1f9b8cb（私有 OSS 预签名）、d462c74（中文对象名签名）、d912602（尾帧签名刷新）、5cd53ec（clips 上 COS）、1196b41（队列等待状态） | **基本完成**。本轮未发现该主题的直接 P0；遗留问题是 RPC 契约散落前端字面量（AR-05）与幂等下载无 API 级重试（ER-03，日志中 4 次实际连接重置）。 |
| 万相(Wan)迁移/时长/封装 | 16 | f3082d5（P4 挂 wan-adapter）、909c578（封装壳切万相公式）、cc9f410/39ce3b0/bd93314（30s clip 上限）、71c93e7（收尾走万相检查）、74f1532（catalog 打进镜像） | **基本完成**。11-19 日志中 wan-adapter.md 缺失的 3 次 RuntimeError 已被 ce8eba0/288187b 一线修复（ER 评审日志归纳）；残留 registry.parse_route 兜底模型 "2.5" 与产品默认 h3 不一致的潜在陷阱（SK-09）。 |
| 骨架折叠/补槽（skeleton_fold） | 19 | 8a97a15/a0ce955（先盖槽再补问）、71ead27（截断 JSON 按已写槽折叠）、c65eb79/1e65927/b5a91e3（正文盖进锁定标题）、d66eb67（九宫格对齐）、a05b1dc/05e5347/e8a8ad4（假角色抽取） | **迭代收敛中，仍是最高频回归区**：19 个 fix 提交集中在同一模块（1536 行，AR-07），说明缺测试钉住与模块边界。剧本链的截断折叠已修（71ead27），但意见/修复候选路径仍无截断检测（SF-03）。 |
| 剧本链路/技能/模型路由 | 11 | a2f803d（候选走 repair_story_graph）、9794c02/28dfc00（slim skill）、4baa192（drop 来源登记 specialist）、0cf856e/a31e241（qwen 路由切换）、3ca36e9（SCRIPT_VERSION） | **设计良好但隐式契约断裂**。多停点/幂等/预算控制细致，130 个相关测试全绿；然而 context_hash 两套基准导致意见稿无法确认（SF-01，P0）与 worker 语义报告交接失效（SF-01/SF-02），全绿测试因 mock 掩盖而未暴露。 |
| 前端/对话 | 3 | e18a398（素材标签/双布局）、8fd1fae（停点提示）、32843da（进展条去离线看板） | 完成，无重大 finding。 |
| Merge 提交 | 9 | 7f69e72/4d008ac/328b1bd/7f47039/66b5a20/1acb631/b65255d 等 | — |

**总体进展判断**：功能面（账户、万相迁移、性能、媒体私有化）已基本落地；正确性收尾（状态机隐式契约、资产锁身份绑定、删除协议）与架构偿债（巨型模块、双向依赖）是当前主要欠账。

---

## 二、总体结论

dev-server 的 79 个提交完成了账户系统第一阶段、万相迁移、性能优化与大量折叠/补槽修复，评审员基线全量测试 1063 通过、1 跳过、0 失败（整合员复核为 1062 通过 + 1 个环境残留导致的迁移测试失败，非代码回归，见 IN-01），工程纪律（幂等键、预算、退避、epoch 守卫、run_state 原子写）总体良好。但两处 P0 隐式契约断裂——剧本 confirm 的 context_hash 双基准（SF-01）与资产锁按位置图号而非主体身份绑定（AL-1）——均已用真实函数只读复现，且恰好落在全绿测试未覆盖的交接路径上，说明「测试绿」不等于「交接对」。架构上，end↔Agents↔AI 三层双向依赖靠 130 处函数内延迟 import 维持，四个巨型模块（server.py 5074 行、stage_runner.py 4863 行、render_loop.py 3700 行、skeleton_fold.py 1536 行）是维护成本与回归高发的主因，但内部簇边界清晰、可低风险拆分。最紧迫的数据/计费风险是调试插桩残留（46 处 region agent log、约 288MB 日志仍在增长、容器内每次调用静默抛错）与 locks.json 非原子写+损坏静默重置。技能侧 74 个不可达 md（1.21MB）可归档，但真正的 token 杠杆在已路由大文件（asset≈67K/storyboard≈72K/Seedance feed≈78K tok），且打戏 SKILL.md 存在指向未挂载库的悬空引用需先修。建议按第七节五批次两周内先止血、再统一契约、最后启动拆分。

---

## 三、P0 立即修复（2 条，均 confirmed）

### SF-01 意见稿保存后 confirm_script 永久失败：context_hash 基准不一致
- **证据**：`end/script_review.py:414-427,511`（review_script 用 script_review_context，存在 confirmed intent 时追加意见文本）vs `end/script_review.py:536,572,1133`、`end/script_accept.py:176,447`（confirm_script/downstream_allowed/public_semantic/_review_for 一律用 content_hash(story_context(...))，不含 intent）。触发链：`end/script_revision.py:345-376,402` revision_save 带 opinion_id 先 attach_confirmed_intent 再排审稿 → `end/server.py:3709-3725,3838-3844,1080-1107` 审稿落库 row.context_hash 含 intent → 用户点「继续」走 `end/server.py:1499-1504` confirm_script 即失配。交叉验证以真实函数复现：落库 hash=228251c8（含 intent）vs 确认基准 3420ca2b，返回 `(False,'剧本或上下文已变化，旧审查失效，需要重新审查')`；force 重审再生成同一 intent 哈希，**无法自愈**，只能改走 accept_as_is 风险确认接口。
- **影响**：意见→修订→确认主流程被永久阻断，用户被迫绕过语义审查走风险采纳，属阻断流程级缺陷。
- **修复建议**：统一 context_hash 基准——要么 confirm_script/downstream_allowed/public_semantic/_review_for 改用 script_review_context（含 intent）计算，要么 review_script 落库时同时存 story_context 基准哈希供确认比对。补一条 revision_save(opinion_id)→审稿 passed→confirm_script 成功的回归测试（联动 SF-04）。
- **工作量**：M　**验证状态**：confirmed（真实函数复现）

### AL-1 资产锁按位置图号绑定主体：剧本改动后旧描述与参考图静默绑到新主体
- **证据**：`Agents/workers/asset_skeleton.py:322-339` _restore_block 仅在 _scene_name_mismatch（场景类，:267-269）时丢弃 fill，角色/道具块换主体仍原样保留正文。只读复现：剧本 v1「出场：女主、小怪兽」改 v2「出场：小怪兽」后，restore_asset_locks 输出「#### 图1 · 小怪兽（角色）」正文却是「格1：年轻女性，长发，白色连衣裙。」（旧女主描述）；asset_skeleton_failures 只报「自增图号：图4 不在骨架里」，不报主体错位。`end/stage_runner.py:678-691` assets_from_markdown 按图号 id 继承旧 references/subject/depends_on，已上传参考图随位置走。触发路径：`end/server.py:2732-2760` save_project_content 保存画布剧本写 剧本.md/spec.script 但不清 assets.md/spec.assets（仅 `end/rerun.py:489` clear_downstream 的重跑路径清理）。
- **影响**：用户改剧本后，旧角色描述与参考图静默污染新主体的资产生成，产出错误画面且机检不报，属正确性缺陷并浪费付费生成。
- **修复建议**：restore 与 references 继承改用主体身份（名称+种类）匹配而非位置图号；save_project_content 保存剧本内容变更时同步失效资产阶段（或按主体重映射）；asset_skeleton_failures 为角色/道具块增加主体一致性校验，错位时丢 fill 回【填写】。
- **工作量**：M　**验证状态**：confirmed（真实函数复现）

---

## 四、P1 架构优化（22 条，均 confirmed）

### 4.1 剧本链路交接与错误处理（SF 系）

**SF-02 worker 语义报告交接失效：剧本链 05 被覆写致 prepared 拒收、每门多审一次**（M）
证据：worker 审查前 _flush_script_context 把专员 partials 写入剧本链（含 05-正式剧本.md=专员稿，`end/stage_runner.py:3850-3858,4121-4128`；SCRIPT_FILES 含 formal-script.md，`AI/skills/registry.py:402-407`）并据此哈希（:3861-3869）；循环结束后 05 被覆写为导演合并成稿（`end/stage_runner.py:3907`）。End 侧 store_prepared_script_review 重算要求哈希匹配（`end/script_review.py:1168-1174`），失配返回 None → _row_for_gate 回退 review_script 再调一次模型（:1195-1206），违背文件头「不再对同一稿调 complete_review」承诺（:3-6）。仿真复现：prepared.ctx=8a8967dc vs end.ctx=d76941b0 → REJECTED；现有 test_a_passing_worker_is_not_reviewed_again 因 mock 使 partial==成稿而通过。
建议：worker 审查时快照 context 文本/哈希随 prepared 传递，End 直接采信而非重算；或把 05 成稿覆写移到审查哈希计算之前。补专员稿≠成稿时 prepared 仍被采信、review_script 不被二次调用的测试。

**SF-03 意见/修复候选绕过剧本机检与截断检测，可整稿带病入库**（M）
证据：run_opinion_task 单次 ask_text 后 candidate_text 原样落库（`end/script_opinion.py:414-435,450-455`），不做 extract_script/restore_script_locks/script_skeleton_failures；_complete 与 script_repair.default_complete 均 max_output_tokens=2500（`end/script_opinion.py:455`；`end/script_repair.py:712-719`），ask_text 只取 result.text、丢弃 finish_reason/incomplete_reason（`end/ai_client.py:343-357`，对比 complete_node 的 _COMPLETION_META :299-340），整稿重写超 2500 token 即静默截断。accept_as_is(source=opinion) 经 _chosen_text→_write_script 直接写 剧本.md/spec.json 无骨架/锁校验（`end/script_accept.py:338-346,434-441`；`end/script_revision.py:280-294`）。修复图 revise 解析失败 _object(raw) or {} 得空候选仍继续 review（`AI/qwen_api/script_repair_graph.py:170-184`）。
建议：意见/修复候选复用 script_skeleton_failures+restore_script_locks 后再允许采纳；ask_text 暴露 finish_reason，截断判失败；按整稿长度上调 max_output_tokens 或分段续写。

**SF-04 关键交接与意见运行函数零测试覆盖，掩盖 SF-01/SF-02**（M）
证据：grep tests/：store_prepared_script_review、_row_for_gate、run_opinion_task 引用文件数均为 0；attach_confirmed_intent 仅见 `tests/test_script_opinion.py:293-327`（只断言修复图收到 intent，未接 confirm_script/downstream_allowed）；`tests/test_script_two_critics.py:285-318` 的 mock 使专员稿==成稿，掩盖哈希失配。
建议：补三类测试——(1) partial≠成稿时 prepared 仍被采信；(2) attach_confirmed_intent 后 confirm_script/downstream_allowed/public_semantic 一致通过；(3) run_opinion_task 截断/空正文/带锁违规候选处理。把 two_critics 的 mock 改为专员稿≠成稿。

**SF-05 四套 JSON 解析/去围栏实现容错不一致**（M）
证据：`Agents/worker.py:240-263`（首 { raw_decode，失败静默 None）；`AI/script.py:47-78,265-274,444-476`（富错误定位+_escape_controls_in_strings 修复）；`AI/qwen_api/script_repair_graph.py:32-42`（整段 json.loads、仅 split 首行去围栏）；`end/script_review.py:225-268` parse_issues（任一 issue 缺字段整份判 None）。同一模型输出在不同模块命运不同，AI/script.py 的截断修复能力未惠及意见/修复路径。
建议：抽共享 parse_json_object（统一去围栏、首 { 定位、可选控制字符修复、截断分类），各模块按需选严格/宽容模式；parse_issues 改逐条丢弃并计数，避免一次坏条目烧掉整次审查预算。

### 4.2 资产门与 A3 锁定模式（AL 系）

**AL-2 旧图块无法删除：keep_missing 复活 + repair 无删除项，资产门死循环且无逃生门**（M）
证据：`end/stage_runner.py:4623,4632` 每次资产写入执行 keep_missing_asset_blocks（:77-107）把新稿缺少的旧图块加回；`end/repair_units.py:102-121,506-528` apply_repairs/_apply_asset 只替换或追加从不删块。复现：报告仅含「自增图号：图4 不在骨架里」时 units_for("asset",...) 返回 []（`end/repair_units.py:601-609` _fail_lines 只收 FAIL/[x] 行，骨架错误不带标记），_repair_with_graph 原样返回；自动修补到 REPAIR_LIMIT 后 stop，门禁只给 ASSET_REVISE（`end/stage_runner.py:1121-1133,1218-1225`），再点重复同一循环；写作阶段 rerun_ready 不成立（`end/rerun.py:135-150,181-182`），唯一能清下游的「从剧本重跑」逃生门不可用。
建议：骨架收缩时允许程序化删除不在骨架里的图块（或剧本变更时清空 assets.md 并归档）；为骨架类错误生成可执行 repair unit 或用户选项。

**AL-3 A3 锁定模式多套真相源互相矛盾：骨架强制模式A，restore 静默把模式B改写为A**（M）
证据：`Agents/workers/asset_skeleton.py:191-194` _locked_lines 硬编码「【参考场景锁定模式】仅允许摄影机移动。」，:207-208 把任何该前缀行当可删标识行；复现模式B句「允许按子区域切换机位与视角」经 restore_asset_locks 后消失。而 `end/stage_runner.py:783` stage_instruction 明确允许 A/B 二选；:455-456,574-583 _infer_grid_lock_line 双模式并存时返回 ""；`end/repair_units.py:214-225` _infer_lock_mode_phrase 同样无法推断，烧完预算落到用户三选。复现 `docs/research/a3-scene-lock-mode.md:116-124` 线上案例。
建议：锁定模式收敛为程序拥有的单一槽位（用户或规则选定），骨架/patch/checker 共用同一来源；checker 校验结构化字段而非自由子串；restore 不得静默改写已选模式B。

### 4.3 删除/停止协议与数据持久性（AL 系）

**AL-4 删除/停止协议依赖单注册线程与内存停止标记：replace=True 与 forget_project 留有复活窗口**（M）
证据：`end/server.py:2574-2591` start_render_thread(replace=True) 在 thread_alive 时直接覆盖注册不停旧线程（:2192-2195,2694 使用）；`end/render_loop.py:160-179` 只跟踪最后一个注册线程；`end/server.py:3542-3548` rpc_delete_project 只等注册线程与 agent queue 退出即 rmtree，随后 forget_project（`end/render_loop.py:182-194`）清 _STOP_EVENTS；save_run_state（:318-327）只查 render_stopped 不查 is_deleted，被覆盖的旧线程或无守卫 RPC（`end/server.py:3869-3890` rpc_set_asset_image 无检查；:2973-3007 参考图路径含耗时 read_upload，远超删除等待 10s）可再 mkdir 复活已删项目并继续付费生成。`tests/test_delete_safety.py:201-209` 只测 forget 前。
建议：replace 前先 request_stop 旧线程并等待退出（或改多线程跟踪）；停止标记持久化或 save_run_state 同时查 is_deleted；长 RPC 入口加墓碑检查，删除等待覆盖在途 RPC。

**AL-5 SQLite 模式墓碑纯内存，进程重启即丢；与 PG 持久墓碑不对称**（S）
证据：`end/db.py:17` _DELETED=set()，:257-264 mark_deleted 只加内存，:304-306 write_project 防复活守卫依赖它；`end/server.py:3533-3545` 409 重试窗口内墓碑已打但行/文件仍在，崩溃/重启后 _DELETED 清空、项目复活，should_resume_project（`end/render_loop.py:343-354`）还可能继续出片。对照 `end/pg_store.py:202-210,259-273` 用 projects.deleted_at 持久墓碑软删除。
建议：SQLite 也持久化墓碑（deleted 标记表或目录内标记文件），重启统一读取；或改两阶段删除协议（先持久标记再异步清文件）。与 AR-06 的契约测试合并落地。

**AL-6（合并 ER-02）locks.json 非原子写、损坏静默重置为空；run_state 损坏同病可致重复计费；锁问答无 project_lock**（S）
证据：`locks.py:140-146` write_locks 直接 path.write_text 无 tmp+rename（对照 `end/render_loop.py:324-327` save_run_state 已有原子写）；`locks.py:127-137` read_locks 遇 OSError/JSONDecodeError 静默返回 blank_locks() 无日志；`end/render_loop.py:290-297` load_run_state 损坏静默 empty_state() 随后被新状态覆盖。后果链：locks.json 损坏→用户已确认 track/source/model/aspect/duration/style 锁全部静默丢失（`locks.py:253-254` 默认补 model="h3"）；run_state.json 损坏→在途付费任务 remote_task_id 丢失（`end/render_loop.py:562,603` 有则续 poll，:2252 无则重新提交）→**重复提交付费任务**。另 `end/server.py:3569-3570` rpc_send_message→answer_lock（:958-986）读改写 locks.json 未持 project_lock（对照 save_project_content:2738 持锁），并发双击丢更新。
建议：write_locks 改 tmp+rename 原子写；read_locks/load_run_state 损坏时把文件改名 .corrupt 隔离并显式报错/上报，绝不静默当空；answer_lock 全程包 project_lock；为两处损坏路径补回归测试。

**AL-7 seam_ledger 职责过重、与 locks.py 边界模糊：用户段缝锁无机器强制**（L）
证据：`end/seam_ledger.py` 1323 行混合别名归一化（:67-98）、打包（:661-717 packed_units）、门禁校验（:999-1167 check_seam_ledger）、提交参数映射（:784-838,1170-1224）与渲染阻断（:1291-1323），反向依赖 render_loop/workflow_from_spec/storyboard_contract/prompt_gate（:133,296,479,533,601 函数内 import）。locks.json["seams"] 只被 locks.py 自身消费（grep end/、Agents/ 无其他消费点）；seam 门 `end/stage_runner.py:1403` check_seam_ledger(body,units) 不接收 locks；`Agents/workers/seam.py:251` 无条件允许 d_lock 1-4，SEAM_OPTIONS 与 D_LOCKS 两套①②③④词汇无交叉校验——用户只勾①②时账本仍可用③④过门。另 `end/repair_units.py:507` 反向 import stage_runner._patch_asset_block 成环。
建议：打包与提交参数映射拆出 seam_ledger，账本只做校验与字段写入；locks["seams"] 传入 check_seam_ledger 强制用户选定集合；理顺 stage_runner/repair_units/seam_ledger 循环依赖（与 AR-01 同步）。

### 4.4 分层与巨型模块（AR 系）——拆分路线图见 4.6

**AR-01 end↔Agents↔AI 三层双向依赖，声明的进程隔离边界已被多处穿透**（L）
证据：声明边界 `end/ai_client.py:1`（"This process does not import the AI package"）、:102 subprocess 启动 Agents.server；`end/product_names.py:3-5`、`end/storyboard_contract.py:3-6`（"AI must not import end"）。实际穿透：(a) end 进程内 import AI——`end/revise.py:150-161`（被 :135,142 真实调用）、`end/script_repair.py:476,538,633,637`、`end/render_loop.py:1408`；(b) Agents 顶层 import end——`Agents/workers/seam.py:26`、`Agents/workers/script.py:157,224`、`Agents/workers/feed/debug.py:78`、`Agents/workers/script_skeleton.py:5`；(c) AI 反向 import Agents——`AI/api.py:355`、`AI/qwen_api/suite_graph.py:195,299,388`；(d) end 内部环——`end/server.py:121` 顶层 import stage_runner 而 `end/stage_runner.py:4492` 延迟反调 server.remember；rerun/retouch/revise/script_opinion/script_revision 均延迟反调 end.server。全部环靠函数内延迟 import 维持（交叉验证 AST 实测：函数内 import server 83 处、stage_runner 47 处；tests patch("end.…") 实测 326 处），import 顺序敏感、重构即断。
建议：(1) 书面固定单向依赖 end→Agents→AI，三层共用纯契约（product_names/locks/storyboard_contract 纯函数/seam_ledger 纯计算）收敛到无副作用 shared 包；(2) stage_runner→server.remember 改注入式 status_writer，rerun 等对 submit_agent_task 的反调改任务队列接口注入；(3) 模型调用二选一：全走 ai_client JSON-RPC，或正式承认 in-process 并删虚假边界声明；(4) AI→Agents 反调上移到 Agents.api 层。先加 import-linter 类契约测试冻结现状再逐条解禁，每步跑 pytest。

**AR-02 end/server.py 5074 行混杂 HTTP 传输、RPC 分发、对话状态机、资产 IO 四种职责**（L）
证据：wc -l=5074，AST 顶层 def/class=188。职责簇：HTTP 传输 4261-5024（_GzipBodyCache:4282、Handler:4653，约 760 行）；RPC 分发 3283-4257（rpc_call:4183）；auth/admin 4015-4163；对话/门控状态机 646-2313（约 1670 行，answer_gate:1287-1543 单函数 256 行）；资产 IO 2400-3100（save_asset_image:2945、store_materials:3010）；重启恢复 3148-3283。33 个测试文件引用，patch("end.server.submit_agent_task") 40 次、call_deepseek 21 次。
建议：拆 end/http_transport.py、end/rpc/（查表分发+handler 分文件）、end/conversation.py、end/asset_io.py、end/resume.py；server.py 保留再导出门面保住 patch 目标与 main()。顺序：HTTP 传输→asset_io→conversation→rpc。_REQUEST_CTX/_AGENT_QUEUE 单例必须单一归属；answer_gate 拆分前先补特征测试。

**AR-03 end/stage_runner.py 4863 行：阶段调度与五类文本规范化算法混在一起**（L）
证据：wc -l=4863，顶层 def=188。簇：资产文本规范化 67-816（assets_from_markdown:660）；阶段调度/机检门 817-1453（check_stage:1291、gate_result:1147）；previs 1454-1786；feed/H3 时长格式 1787-3010（约 1220 行，feed_duration_failures:2397、normalize_h3_shot_cuts:2477）；对白/旁白重写 3011-3525（patch_h3_voiceover:3494）；worker 生产 3526-4497（_produce_script:4012）；execute 4498-4863。跨模块私有耦合：`end/server.py:3895` 直接 import _GATE_LABEL/_GATE_PHASE/_PERCENT/_gate_copy。28 个测试文件引用，patch check_stage 24 次。
建议：拆 end/stages/ 包（asset_text/previs/feed_format/voiceover）+ end/stage_gates.py + end/stage_produce.py；stage_runner 只留编排并再导出旧符号。顺序：纯函数簇→gates→produce（与 AR-01 注入改造同步）。_repair_line/_repair_task 与 end/repair_rules 边界先 grep 核对调用方。

**AR-04 end/render_loop.py 3700 行：渲染生命周期、ffmpeg 工艺、提示词构造与 776 行 RenderContext 上帝类**（L）
证据：wc -l=3700，顶层 def=137。簇：线程/暂停 104-260（project_lock:134、register_thread:160）；run_state 262-660（load_run_state:290、invalidate_steps:398）；ffmpeg/字幕 683-1042（ffmpeg_join:728、build_subtitle_ass:893）；提示词 1043-1717（image_prompt:1089、delivery_prompt:1657）；尾帧承接 1718-2068；RenderContext 2069-2844（交叉验证 AST 实测 776 行 26 方法）；参考图 2895-3220（ensure_reference_min_side:3013）；发布与 run_local_pipeline 3220-3700。19 个测试文件引用。
建议：拆 end/render/ 包（lifecycle/state/ffmpeg/prompts/tails/references），RenderContext 改薄组合上下文，run_local_pipeline 留编排。顺序：ffmpeg+prompts 先行（纯工艺可单测）→state/tails/references→最后 RenderContext（先特征测试锁定 step 状态机）。

**AR-05 RPC 接口面无注册表：39 处 if method == 手写分发，归属/权限靠字符串前缀约定**（M）
证据：`end/server.py:4183-4257` rpc_call if 链（grep -c 'if method ==' = 39），auth./admin. 前缀分流（:4184-4187）；归属门约定式（:4203-4206 仅 projects.* 且非 create/list 且 valid_id 才 _check_owner）；admin-only 硬编码（:4199-4201）；媒体面并行守卫 _media_allowed（:4764-4784）。前端契约散落：front/app.js 19 处 rpc 字面量、:506 动态拼接 rpc("projects."+action)、front/script-edit.js:8-15 私有常量、front/rpc.js 仅 54 行传输封装无方法清单。当前 handler 均经 _request_project 校验，未见实际绕过，但机制上无护栏。
建议：声明式方法表 METHODS={name:{handler,audience,owner_param,admin_only}}，rpc_call 查表分发，归属/admin 规则从表项派生；_media_allowed 与 _check_owner 收敛同一 owner 判定；由方法表生成 front/methods.js manifest；加契约测试（前端方法集⊆注册表、projects.* 必带 owner_param）。保留 log/require 两种 auth_mode 分支语义与 RpcError 码（401/403/404/-32601，前端 rpcNeedsLogin 判据）。

**AR-06 双存储抽象未统一：db.py 逐函数 if/else 门面，SQLite 静默丢弃 user_id，pg_store 反向依赖 db**（M）
证据：`end/db.py:69-73` _pg() 按 AIVIDEO_PG_DSN 切换；read_project:228-235、write_project:285-311、list_*:334-342/406-414 逐函数分支；SQLite 建表（:101-125）无 user_id 列且 list 忽略该参数、write 不落 user_id——门面签名承诺的归属过滤在一个后端静默失效（_auth_active 要求 pg_store.enabled()，`end/server.py:4020-4023`，故当前无实际绕过）。`end/pg_store.py:143,154,164,175,189,233` 反 import end.db 的 COLUMNS/_row_values/row_to_* 成环；墓碑两套实现（db._DELETED 内存 vs pg_store deleted_at）。
建议：定义 ProjectStore 协议，SQLiteStore/PgStore 各自实现，db.py 退化薄门面；行映射抽 end/store_rows.py 解环；SQLite 对 user_id!=None 显式 raise（或补列）；墓碑写双后端共享契约测试（含 AL-5，tests/test_account_pg.py 参数化扩展）。顺序：store_rows（纯函数零风险）→协议化→门面委托。`end/migrate_sqlite_to_pg.py:47` 等调用方符号必须原样保留。

**AR-07 Agents/workers/skeleton_fold.py 1536 行混合四阶段折叠算法与补槽流程**（M）
证据：wc -l=1536，顶层 def=73。簇：入口 fold_stage_draft:43/folded_merge_output:69；_fold_asset:379、_fold_script:403、_fold_storyboard:624、_fold_feed:1023；缺槽检测补写 659-977（missing_contract_slots:699、apply_missing_slot_refill:758）；wan 镜头字段解析 1066-1536（_parse_wan_shot_blocks:1324）。`AI/qwen_api/suite_graph.py:299,388` 直接 import 本模块；tests 仅 test_skeleton_fold.py 一个文件引用，拆分阻力小。本模块对应 git log 中 19 个 fix 提交的最高频回归区。
建议：拆 Agents/workers/fold/ 包（common/asset/script/storyboard/feed/refill），skeleton_fold 保留入口再导出。顺序：refill（最独立）→各阶段 fold→common。suite_graph import 路径经门面同步；以 test_feed_shot_skeleton.py 等现有测试锁定行为，不改算法。

### 4.5 技能与错误处理 P1（SK/ER 系）

**SK-01 打戏引擎 SKILL.md 指示模型读取从未挂载的招式库（悬空引用），与阶段指令直接矛盾**（M）→ 详见第五节剪枝表。
证据要点：slice_context.py:75-103 路由清单不含 moves-library/syntax-corpus/spell-system/martial-styles-extended 等；sd-combat-engine/SKILL.md:45,58-61、sd-real-engine/SKILL.md:42、sd-xuanhuan-engine/SKILL.md:58-59 却写「必读」；specialist 无文件工具（suite_graph 无 tools），`end/stage_runner.py:786` 又规定「招式只来自已挂载原文」，同一 prompt 两条指令冲突。全组合扫描 0 次可达。

**SK-02 74 个 md（1,210,951 字节，占 AI/skills 28%）任何路由组合下都不注入，可整体归档**（M）→ 详见第五节。

**SK-03 真正的上下文预算杠杆在已路由大文件：整文件注入 + 28K 字符 cohort 预算导致多次重复简报**（L）→ 详见第五节。
证据要点：asset 7 文件 88,302 字符≈67K tok（4 块）、storyboard 97,157≈72K tok（5 块）、Seedance feed 107,982≈78K tok（4 块）、R2 打戏 feed 167,066 字符；COHORT_CHAR_BUDGET=28000（`AI/skills/registry.py:524`），每块一次 specialist 调用各带简报；model-adapters.md 单文件 36,580 字符超预算无法再切；critic.py:105-110 的章节切片是好样板。

**ER-01（合并 SF-08、AL-9）生产热路径遍布调试插桩残留：硬编码个人路径、约 288MB 日志持续增长、部署环境每次调用静默抛错**（M）
证据：全仓 grep 计 **46 处 "region agent log"、30 处硬编码 open("/Users/shaneson/AiVideo/.cursor/debug-*.log")**，6 个在用日志名。热点：`AI/qwen_api/client.py:298-318`（每次 HTTP 请求追加）、`AI/qwen_api/graph.py:28-35`（import 即写）,370-389,401-416,439-456（_burst_log 每次文本调用）、`end/image_store/store.py:865-928`（每次 COS PUT 追加 3 条）、`end/stage_runner.py:342,1617,1651,1988,2492,2510,4651-4681`、`end/server.py:1441,2067`、`AI/script.py:347-364`、`AI/skills/manju-laoli-skill/short-drama-director/scripts/validate_prompt.py:5563-5579`、`AI/server.py:81,105`。实测 debug-d078f2.log 264,861,359B≈264MB，6 个在用文件合计约 288MB，mtime 为评审当天（仍在写）；全部包在 except OSError/Exception: pass 中。`Dockerfile:13` WORKDIR /app 且 COPY 了这些文件，容器内绝对路径不存在，每次调用静默抛 FileNotFoundError 再吞掉。tests/ 对这些插桩 0 依赖。
建议：整体移除 region agent log 块与硬编码写入（_burst_enter/_burst_leave 已织入 graph.py:428/435 调用流，需一并摘除）；确需观测改标准 logging+开关+轮转；CI 加 grep 门禁（禁 "region agent log" 与硬编码 /Users/ 路径）防回潮；清理 .cursor/ 存量日志。

**ER-03 幂等下载无 API 级重试：实际发生的连接重置只能靠共享步级重试预算兜底**（S）
证据：logs/ai.log 2026-11-19 有 4 次 MiniMaxImageError「下载网络错误：[Errno 54] Connection reset by peer」（traceback 指向 `AI/minimax_api/image.py:205`，最近一条 12:51:35）。download_image（:188-213）与 `AI/qwen_api/client.py:252-274` download 均单次失败即抛；模块头「不自动重试避免重复计费」注释（image.py:4-5）只应约束生成 POST，下载是幂等 GET 重试安全。当前唯一兜底是 `end/render_loop.py:2511-2513` 转 on_poll_error 的步级重试，与 submit/poll 共享 MAX_ATTEMPTS=5（:45），反复重置耗尽预算触发 pause_for_failure 需人工恢复。
建议：download_image/client.download 内加 2-3 次有限退避重试（仅 URLError/TimeoutError/连接重置类），生成类保持不重试；下载重试不消耗步级 attempts 预算。

### 4.6 巨型模块拆分路线图（按依赖顺序排期）

前置原则：**先冻结、再抽纯函数、后动状态**；每步全量 pytest + patch 目标经门面再导出保持不变（tests 中 patch("end.…") 实测 326 处）。

| 步骤 | 内容 | 依赖 | 对应 finding |
|---|---|---|---|
| R0 | 加 import-linter/AST 契约测试冻结现有 import 现状；书面固定 end→Agents→AI 单向依赖 | 无 | AR-01(1) |
| R1 | 抽纯函数共享层：end/store_rows.py（行映射）；shared/contracts 包收 locks/product_names/storyboard_contract 纯函数（旧路径留一行 re-export 过渡） | R0 | AR-06、AL-8/AR-08（待核实） |
| R2 | 无状态工艺簇先行：end/render/ffmpeg.py + prompts.py；end/stages/feed_format.py + voiceover.py + previs.py；fold/refill.py | R0（可与 R1 并行） | AR-04、AR-03、AR-07 |
| R3 | 传输层剥离：end/http_transport.py（仅经 rpc_call/_REQUEST_CTX 与业务交互，最易剥）；随后 asset_io.py | R0 | AR-02 |
| R4 | RPC 方法表 + 前端 manifest（查表分发替代 39 处 if 链） | R3 | AR-05 |
| R5 | 状态簇：end/stage_gates.py（_gate_copy 转公开 API 供 server）、render/state.py+tails.py+references.py；answer_gate 先补特征测试再拆 end/conversation.py | R2、R3 | AR-03、AR-04、AR-02 |
| R6 | 注入式解环：stage_runner→server.remember 改 status_writer 注入；rerun/retouch/revise/script_opinion/script_revision 改任务队列接口注入；模型调用统一走 ai_client 或正式承认 in-process | R5 | AR-01(2)(3)、SF-09（待核实） |
| R7 | 收尾：RenderContext 薄化、end/rpc/ handler 分文件、seam_ledger 拆打包/映射、AI→Agents 反调上移 | R6 | AR-04、AR-02、AL-7、AR-01(4) |

两周内建议完成 R0–R4 及 R5 的 gates/state 部分（见第七节批次 4）；R6/R7 跨周期推进。

---

## 五、P1/P2 skill 剪枝清单

### 5.1 运行时 AI/skills（含 Agents/skills）

| 技能/文件 | 分类 | 引用证据 | 预计节省体积与 token | 回滚方式 |
|---|---|---|---|---|
| sd-combat-engine/SKILL.md 悬空索引（moves-library.md、syntax-corpus.md 等） | **merge**（文本级，P1，SK-01，confirmed） | SKILL.md:45,58-61 指示读取；slice_context.py:75-103 路由清单不含；全组合扫描 0 可达；stage_runner.py:786 指令矛盾 | 体积≈0；消除 prompt 自相矛盾导致的无效重试（token 间接收益） | git restore 对应 SKILL.md；跑 tests/test_skill_templates.py、tests/test_suite_graph.py |
| sd-real-engine/SKILL.md:42「必读 martial-styles-extended.md」、sd-xuanhuan-engine/SKILL.md:58-59 同类 | **merge**（P1，SK-01） | 同上；specialist 无文件工具（suite_graph 无 tools，graph.py:561 仅 SUBMIT_INTENT） | 同上；或改为 resolve_files 按「用户点名武学」按需挂载 | 同上 |
| 74 个不可达 md：sd-real-engine 202KB(78%)、sd-combat-engine 248KB(63%)、sd-xuanhuan-engine 65KB(56%)、short-drama-director 525KB(48%，含 CHANGELOG 120KB/README 29KB/h3-adapter 25KB/style-bible×8)、sd-qc-engine 44KB(31%) | **archive**（P1，SK-02，confirmed） | 全组合（6阶段×4赛道×4动作档×3模型×4来源×2预演）可达集计算：151 md 中 74 不可达，合计 1,210,951B；grep tests/ 0 断言；test_skill_templates.py:139 反而钉住 h3-adapter 不入 pack | 仓库 **-1.21MB（28%）**；运行时 token **0**（本就不注入，勿以此宣称省 token） | 移 AI/skills/_archive/ 保留结构，勿直接删；git restore（suite 173 文件均被跟踪）；跑 test_skill_templates/test_suite_graph/test_script_formal_skill/test_route_skill/test_critic_skill（基线 38 passed） |
| 已路由大文件：model-adapters.md 36,580 字符、machine-check-manual.md 39,509、six-stage-pipeline.md 28,712、combat-iron-laws.md 27,224、roundtable-review.md 26,679 | **prune/merge**（内容级，P1，SK-03，confirmed） | registry.suite_files+suite_original 实测：asset≈67K tok/4块、storyboard≈72K tok/5块、Seedance feed≈78K tok/4块；COHORT_CHAR_BUDGET=28000（registry.py:524）每块重复带简报；critic.py:105-110 章节切片是样板 | **真正的 token 杠杆**：章节级裁剪/按路由细分可减每块重复简报与整文件注入；用 registry.suite_prompt_chars（registry.py:674）前后对照量化 | git restore + 跑 test_suite_graph/test_director_pipeline/test_feed_packing_plan |
| Seedance feed 引用包 + sd-jieshuo/sd-overseas/sd-recon/sd-xuanhuan 引擎 | **keep**（条件活跃，P2，SK-04，confirmed） | h3 P4 pack=11,407 字符 vs 2.5/2.0=107,982（≈9.5 倍）；本地 6 项目 locks 全 h3/track1/source1 从未命中，但 host/意图分析.md:11 仍向用户开放三选一 | 0（保留）；先加 resolve_files 路由命中遥测，产品确认弃用 Seedance 后再整体 prune 并同步删模型选项 | git restore |
| _backups/sd-script-engine/source-registration.md | **keep**（可选 merge，P2，SK-05，confirmed） | diff 与原文字节相同（11,110B）；tests/test_script_formal_skill.py:12,62-69 钉住备份存在且相等；来自提交 4baa192 | 最多 11KB；须先改测试断言原文关键章节再删备份 | git restore AI/skills/_backups 与 tests/test_script_formal_skill.py；改后必跑该测试 |
| 顶层 AI/skills/short-drama-director/（仅 host/ 三文件） | **keep**（P2，SK-06，confirmed） | 与 suite 版无同名重叠；registry.py:11 HOST、:81-82 drill 只注入意图分析+补充；成稿.md 仅前端展示（registry.py:54→AI/api.py:65）；suite SKILL.md 187KB 仅测试/测量用（merge_director=0，registry.py:682） | 0；可选改名 short-drama-host 消除误解（同步 registry.py:11 与测试路径） | git restore |
| Agents/skills/segment-splicing（generator.md 7,461B + critic.md 2,633B） | **keep**+同步守护（P2，SK-08，confirmed） | seam.py:38-39 挂载；generator.py:21,145-157 _AGENT_SKILLS 优先读；权威原文 segment-splicing.md 58,158B 仅 Seedance 路由注入；slice_context.py:7 记载手写摘要漂移教训；tests/test_seam_ledger.py:888-915,1446-1452 只钉场景词表 | 0；补 D 锁①②③④定义与景别阶梯关键词的同步守护测试，或程序化抽取执行节 | git restore Agents/skills/segment-splicing 与 tests/test_seam_ledger.py |
| registry.parse_route 兜底模型（逻辑级） | **merge**（P2，SK-09，confirmed） | registry.py:222 `model or "2.5"` vs locks.py:253-254 默认 h3、stage_runner.py:916 mount_header 恒带模型行；缺模型行简报会加载 107,982 而非 11,407 字符且出 Seedance [Shot N] At 语法（当前生产未触发，潜在陷阱） | 避免误加载 10 倍 pack（≈96K 字符/次） | 兜底改 h3 或缺行显式报错；git restore AI/skills/registry.py + 跑 test_skill_templates/test_suite_graph；补缺模型行路由测试 |
| suite scripts/ 5 个开发脚本：check_package.py(198,262B)、project_bundle.py、generate_emotion_curve.py、sd_core.py、style-lock-ladder.py | **archive**（P2，SK-10，confirmed，附例外） | 合计 258,541B；grep 运行时/测试无生产调用方。**交叉验证修正**：validate_prompt.py:3816 在 --state 分支条件 import sd_core（运行态不传 --state）、scripts/test_project_bundle.py import project_bundle——归档需同步处理这两处耦合 | 仓库 -258KB；运行时 token 0；check_package 读取 CHANGELOG/README 等归档候选，需同步调整路径或豁免 | git restore（173 文件被跟踪） |

### 5.2 开发侧 .cursor/skills（不影响运行时）

| 技能 | 分类 | 引用证据 | 预计节省 | 回滚方式 |
|---|---|---|---|---|
| investor-outreach、investor-materials、article-writing、market-research、content-engine、nextjs-turbopack、bun-runtime、windows-desktop-e2e（共 8 个） | **archive**（P2，SK-07，confirmed） | .cursor/skills 共 64 目录/74 md/1.2MB；git ls-files=0（**未跟踪**）；grep end/ Agents/ AI/ tests/ 引用 0；融资/内容营销与视频生产无关；全仓 maxdepth2 无 package.json、front/ 为原生 JS；项目 macOS+Web，无 WPF/WinForms/Qt | 开发侧约 1.2MB 中的无关部分；运行时 token 0 | **移动前先 tar 备份或提交入库**（未跟踪，git restore 不可用）；移 .cursor/skills-archive/，回滚=移回 |
| 其余 56 个（tdd-workflow、verification-loop、e2e-testing、git-workflow 等） | **keep** | SK-07：与本项目研发流程相关，description 逐一核对 | 0 | — |

---

## 六、减少错误专项

### 6.1 测试套件当前真实数字

- 评审员实测：`.venv-review/bin/python -m pytest tests -q`（无 pytest-timeout 插件）→ **1063 passed, 1 skipped, 0 failed，145.72s**。唯一跳过：test_live_h3_feed_has_no_hard_failures（依赖本机未跟踪的实盘 feed.md）。
- 整合员复核（2026-11-27 11:39 起，`.venv-review/bin/python -m pytest tests -q`）：**1062 passed, 1 failed, 1 skipped，153.79s**。唯一失败：tests/test_migrate_pg.py::MigrateTest::test_migration_preserves_rows_and_revision，报错 `RuntimeError: PG projects 已有 1 行；拒绝重复导入`（end/migrate_sqlite_to_pg.py:54）。
- **失败定性（IN-01，P2，整合员复核 confirmed）：环境残留导致的测试非密封，非代码回归**。只读查询共享测试库 `postgres://…@127.0.0.1:5433/aivideo_test` 实测存在残留行 id=0f357e1a6ac0、title=测试项目、created_at=2026-11-27 03:21:02 UTC（即本地 11:21，早于整合员本次运行，系此前某次测试/复现运行泄漏；「测试项目」文案出自 tests/test_auth_rpc.py:105 _create）。tests/test_migrate_pg.py:16-26 setUp 不清空 projects 表、:28-39 tearDown 只删自己的 pids，而迁移脚本对非空表直接 raise——任何一次运行泄漏一行，后续全量 pytest 即红。ER 评审员早先运行 1063 全绿与此一致（当时表为空）。修复建议：test_migrate_pg setUp 对测试库 projects 做隔离清理（或迁移测试改用独立 schema/库），并把「测试库残留自清理」纳入与 ER-04 同批的测试密封改造。整合员按只读纪律未删除该残留行，执行批次 1 前需人工清理。
- 关键盲区（SF-04，confirmed）：store_prepared_script_review/_row_for_gate/run_opinion_task 在 tests/ 引用为 0；two_critics 的 mock 使专员稿==成稿掩盖哈希失配——**全绿≠交接路径正确**，两个 P0 均在盲区中。
- 非密封（ER-04，待核实）：tests/test_feed_debug_log.py:205 不带 folder 调 write_feed_debug，默认写真实 ROOT/data（Agents/workers/feed/debug.py:73-80）；评审员实测 data/ 已有 5207 个 feed-attempt-*.txt 与 4.5MB feed-debug.jsonl，pytest 运行期间仍在产生，无清理/轮转。

### 6.2 高频错误归纳（来自 logs/ 与 .cursor/ 实测）

| 错误 | 频次/规模 | 当前状态 |
|---|---|---|
| wan-adapter.md 缺失 RuntimeError | 11-19 共 3 次 | **已修复**（f3082d5/288187b/ce8eba0 一线） |
| 视频下发 BrokenPipe | 11-19 共 26 次 | **已修复**（当前代码核查） |
| MiniMax 下载 Connection reset by peer | 4 次（最近 11-19 12:51:35，AI/minimax_api/image.py:205） | **未修**：幂等 GET 无 API 级重试，靠共享步级预算兜底（ER-03） |
| 调试插桩静默抛错 | 46 处 region agent log/30 个硬编码写入点；6 个在用日志约 288MB 且评审当天仍在写；容器内每次调用 FileNotFoundError 被吞 | **未修**（ER-01，合并 SF-08/AL-9） |
| locks/run_state 损坏静默重置 | 潜在（写中途崩溃/磁盘满即触发） | **未修**（AL-6←ER-02）：用户锁丢失、付费任务重复提交 |

### 6.3 错误处理加固清单（按优先级）

| # | 动作 | 落点 | 工作量 | 状态 |
|---|---|---|---|---|
| 1 | 移除全部调试插桩+CI grep 门禁+清理存量日志 | ER-01 所列 30 个写入点；graph.py:428/435 摘除 _burst 调用 | M | confirmed |
| 2 | write_locks 原子写；read_locks/load_run_state 损坏隔离报错；answer_lock 包 project_lock | locks.py:127-146；end/render_loop.py:290-297；end/server.py:958-986 | S | confirmed |
| 3 | 幂等下载加 2-3 次退避重试，不耗步级预算 | AI/minimax_api/image.py:188-213；AI/qwen_api/client.py:252-274 | S | confirmed |
| 4 | ask_text 暴露 finish_reason，截断判失败；意见/修复候选过机检 | end/ai_client.py:343-357；end/script_opinion.py:414-455；end/script_accept.py:338-346 | M | confirmed（SF-03） |
| 5 | 统一 parse_json_object；parse_issues 逐条丢弃计数 | Agents/worker.py:240-263 等四处 | M | confirmed（SF-05） |
| 6 | 测试密封：feed debug 默认目录改 tempfile/opt-in+轮转，清理存量 | Agents/workers/feed/debug.py:73-80；tests/test_feed_debug_log.py:205 | S | 待核实（ER-04） |
| 7 | await_job 加总期限；jobs._run 捕获 BaseException；超龄 running 看门狗 | end/ai_client.py:255-261；AI/qwen_api/jobs.py:87-96；end/task_queue/queue.py:10-18 | S | 待核实（ER-05） |
| 8 | TaskQueue.submit 的 _queue.put 移入锁内或 put 后复查 _stop 回滚键 | end/task_queue/queue.py:57-66,77-101 | S | 待核实（ER-06） |
| 9 | is_transient 改读结构化 transient 属性/错误码，文本匹配仅兜底 | end/render_loop.py:659-676；QwenError/MiniMaxImageError/RemoteError | M | 待核实（ER-07） |
| 10 | _MEMO 技能包缓存加 TTL/mtime 失效键或手动清缓存 RPC | end/ai_client.py:135-140,190-201 | S | 待核实（ER-08） |
| 11 | _llm_asset_kinds 降级前写 trace/进度，连续降级告警 | end/stage_runner.py:542-552,556-570 | S | 待核实（ER-09） |
| 12 | _TASKS/_JOBS 加上限与 LRU；重启 lost 细化「服务已重启」原因码 | AI/minimax_api/image.py:39,263-266；AI/qwen_api/jobs.py:12-14,134-139 | M | 待核实（ER-10） |
| 13 | 评估进程级 OpenAI client 缓存+每请求 timeout；图编译按 kind 缓存 | AI/qwen_api/graph.py:123,393-436,590 | M | 待核实（ER-11） |
| 14 | 修复图 revise 解析失败/空候选立即 blocked，跳过 review | AI/qwen_api/script_repair_graph.py:170-184 | S | 待核实（SF-07） |
| 15 | 迁移测试对共享测试库残留免疫：setUp 隔离清理或独立 schema；先人工清理 aivideo_test 残留行 0f357e1a6ac0 | tests/test_migrate_pg.py:16-39；end/migrate_sqlite_to_pg.py:54 | S | confirmed（IN-01，整合员复核） |

---

## 七、建议执行顺序（两周落地批次）

> 原则：先止血（P0+数据风险）→ 再统一契约与补测试 → 后启动拆分。每批结束跑全量 pytest（基线 1063 passed, 1 skipped；开跑前先清理 aivideo_test 残留行 0f357e1a6ac0，否则 test_migrate_pg 必红，见 IN-01），patch 目标经门面保持不变。「待核实」条目先花 0.5 天复核（复现/grep），确认后并入对应批次。

**批次 1（D1–D2）止血**：SF-01、AL-1、ER-01、AL-6（含 ER-02）、SF-04 第(2)类测试
验收：① revision_save(opinion_id)→审稿 passed→confirm_script 成功回归测试通过；② restore_asset_locks 主体错位丢 fill 回【填写】+ references 按主体继承测试通过；③ 全仓 grep "region agent log" = 0、硬编码 /Users/ 写入点 = 0，CI 门禁上线；④ write_locks 原子写 + 损坏 .corrupt 隔离测试通过；⑤ 全量 pytest 全绿。

**批次 2（D3–D5）交接与资产门/删除协议**：SF-02、SF-03、SF-04 其余、SF-05、AL-2、AL-3、AL-4、AL-5、ER-03
验收：① 专员稿≠成稿时 prepared 被采信、review_script 不被二次调用测试通过（two_critics mock 改造）；② 意见候选截断判失败+机检拦截测试通过；③ 骨架收缩可删块或生成 repair unit，资产门不再死循环；④ 模式B不被 restore 改写、双模式可由结构化槽位判定；⑤ 删除后进程重启不复活（持久墓碑测试）、replace 前旧线程停止；⑥ 下载重试不耗步级预算测试通过。

**批次 3（D6–D8）契约、存储与技能剪枝**：AR-05、AR-06、SK-01、SK-02、SK-09、SK-10、ER-04（复核后）、IN-01
验收：① RPC 方法表+前端 manifest 契约测试通过（前端方法集⊆注册表、projects.* 必带 owner_param、RpcError 码不变）；② store_rows 抽出、db↔pg_store 解环、双后端墓碑/归属契约测试通过（SQLite 对 user_id 显式 raise）；③ 打戏 SKILL.md 悬空引用清零、74 不可达 md+5 开发脚本入 _archive/（处理 sd_core/project_bundle 耦合），38 个技能测试全绿；④ parse_route 兜底 h3 测试通过；⑤ pytest 密封：运行期间 data/ 无新增 feed-attempt 产物；向 aivideo_test 预置一行残留后 test_migrate_pg 仍能通过（IN-01）。

**批次 4（D9–D12）拆分第一期（R0–R4 + R5 部分）**：AR-01 步骤(1)、AR-02（http_transport、asset_io）、AR-03（feed_format/voiceover/previs + stage_gates）、AR-04（ffmpeg/prompts）、AR-07（refill）
验收：① import-linter/AST 契约测试冻结现状并通过；② 每个模块迁移后全量 pytest 全绿、326 处 patch 目标零改动；③ server.py/stage_runner.py/render_loop.py 行数下降可量化（预期各 -700~-1200 行）；④ 新纯函数模块有独立单测。

**批次 5（D13–D14 启动，跨周期）**：SK-03（内容级裁剪）、AL-7、AR-01 步骤(2)(3)(4)、SF-09（复核后）、AR-04 RenderContext 薄化
验收：① suite_prompt_chars 前后对照报告（目标：storyboard/asset/feed 每 pack 字符数下降且测试全绿）；② check_seam_ledger 接收并强制 locks["seams"] 测试通过；③ shared 层零 end.* import（AST 检查）；④ stage_runner 不再延迟 import end.server。

---

## 附录：被否决/待核实的结论及原因

**被否决（rejected）**：无。本轮 34 条交叉验证 verdict 全部为 confirmed。

**待核实（未获得交叉验证 verdict，保留原严重度 P2 并标注，执行前须先复核）**，共 16 条：

| id | 标题 | 待核实原因/复核动作 |
|---|---|---|
| SF-06 | critique 节点 verdict 与路由解耦，沦为纯咨询调用 | 无 verdict；复核 Agents/workers/script.py:266-279 路由是否读 critic_report |
| SF-07 | 修复图 revise 解析失败不快速失败 | 无 verdict；复核 script_repair_graph.py:170-184 空候选是否继续 review |
| SF-09 | script_review.py 职责过宽（约 500 行出片授权/租约）且 script_* 循环懒加载 | 无 verdict；复核 :909-999,1059-1095 归属与三模块懒加载环；纳入拆分 R6 |
| SF-10 | 剧本 prompt 宣称机检范围与实际不符，机检骨架自参照 | 无 verdict；复核 Agents/checks.py:56-58 与 script_skeleton.py:35-45 是否以当前新稿解析锁定场次 |
| AL-8（合并 AR-08） | 根共享模块快照式 shim 双模块身份；storyboard_contract 延迟回指 end | 两条均无 verdict；复核 end/locks.py:8-10 globals().update 与根 storyboard_contract.py:356,461 的 end 依赖；纳入 R1 |
| AL-10 | asset.py「审查节点不能改稿」守卫是死代码 | 无 verdict；复核 Agents/workers/asset.py:695-700 leaked 检查是否恒空 |
| AL-11 | 角色/道具分类靠关键词猜测（药/枪/盒人名锁成道具） | 无 verdict；复核 asset_skeleton.py:45-47,150-153 正则归类 |
| AR-09 | 根目录 omni 三文件零引用、依赖不存在的 local_api | 无 verdict；复核 grep 零引用与 ECS 部署 runbook 后再移动/删除 |
| ER-04 | 测试非密封，向真实 data/ 写诊断产物 | 无 verdict；复核 test_feed_debug_log.py:205 与 data/ mtime |
| ER-05 | await_job 无限轮询可耗尽 4 worker | 无 verdict；复核 ai_client.py:255-261 与 jobs.py:87-96 |
| ER-06 | TaskQueue.submit/stop 竞态泄漏去重键 | 无 verdict；复核 queue.py:57-66 put 锁外窗口 |
| ER-07 | is_transient 中文文案子串匹配脆弱 | 无 verdict；复核 render_loop.py:659-676 |
| ER-08 | _MEMO 永久缓存技能包，修复后不重启仍用旧规则 | 无 verdict；复核 ai_client.py:135-140,190-201 |
| ER-09 | _llm_asset_kinds 吞异常静默降级无日志 | 无 verdict；复核 stage_runner.py:542-552 |
| ER-10 | 进程内 job/任务表无界增长且重启即丢 | 无 verdict；复核 jobs.py:134-139 与 image.py:263-266 |
| ER-11 | 每次文本调用新建 OpenAI client 并编译 LangGraph | 无 verdict；复核 graph.py:123,590；改动需保超时 close 安全 |

**交叉验证中的数字修正（不影响结论，报告已采用修正值）**：
- AR-01：函数内延迟 import 实测 server 83 处/stage_runner 47 处（原称 81/40）；tests patch("end.…") 实测 **326 处**（原称约 400）。
- AR-02：类方法实测 19（原称 24）。
- AR-03：引用测试文件实测 28（原称 27）。
- AR-04：RenderContext 实测 2069-2844 共 **776 行** 26 方法（原称 779 行）。
- ER-01：6 个在用日志合计实测约 **288MB**（原称约 298MB），量级一致且仍在增长。
- SK-10：「0 命中」略有夸大——validate_prompt.py:3816 在 --state 分支条件 import sd_core、scripts/test_project_bundle.py import project_bundle；归档需处理这两处耦合，archive 结论仍成立。

**合并说明**：ER-01←SF-08+AL-9（同根因：调试插桩残留，取 confirmed P1 严重度）；AL-6←ER-02（同根因：非原子写+损坏静默重置，ER-02 的 run_state 重复计费后果链并入）；AL-8←AR-08（同根因：快照 shim 双模块身份，两条均待核实）。SF-09 与 AR-01/02/03 相关但落点不同（script_* 模块环），保留独立条目并入路线图 R6。
