# P2 等价性证据面（tests/fixtures/p2_baseline.json）

拥有者：`tests/test_p2_equivalence.py`。**别手改这个 JSON**——要变更基线就显式重跑：

    P2_WRITE_BASELINE=1 .venv-test/bin/python tests/test_p2_equivalence.py

## 给两个并行 agent 的读法
这份快照记的是 **2026-12-09 迁移前**（锁值判据仍在 `locks.py` / `end/gates.py:272` /
`end/stage_runner.py` 里）的**行为真值**，共 1034 格。你们把 `model == "h3"` 换成 pack/caps
读取时，只要行为等价，`tests/test_p2_equivalence.py` 就一直是绿的；**红了就是行为变了**，
失败消息会逐格点名（`! locks_matrix.2.0.seam_needed.30: true -> false` 这种）。

修完不要顺手重生成基线：把差异清单贴给 lead，由 lead 判定是"有意的行为变更"再重跑。

| 节 | 格子 | 内容 |
|---|---|---|
| `locks_matrix` | 227 | 12 档锁值 × {segment_limit, clip_limit(model/locks), pack_limit(model/locks)} × 6 档 duration 的 `seam_needed` + `flags`（矛盾位）+ `prepare_locks` 补锁/`seams=[]`/`pending_question` 会不会问段缝 |
| `locks_contradictions` | 9 | 现在 `pack_limit=30` 但 `seam_needed=False` 的格（空/None/未知模型 × 45/60/300） |
| `validator_model` | 60 | 拦 `run_script` 取 `end/gates.py:272` 真正传给 `--model` 的值（含 `--by-segment`/`--track`） |
| `continuity` | 206 | `continuity_caps(preview/generate/None)` + 其路由来源 + `choose_continuity` 9 档 D × 2 组 caps × 5 条分支 + 5 条边界 D |
| `reference_caps` | 12 | `reference_id_cap()=8`、两处 `H3_MAX_REFERENCE_IMAGES=9`、12 张参考图的截断结果 |
| `feed_instruction` | 69 | 「最后一刀不超过 N 秒」N=30（裸 `pack_limit()`）、12 档锁值各选哪条壳、`mount_header` 的「模型：」行 |
| `prompt_numbers` | 39 | 三段提示词原文里写死的秒数（凑满 N / 单镜最长 N / 最后一刀 N）+ 长度/hash |
| `packing_and_clamp` | 228 | `group_shot_durations` 3 组镜表 × 12 档锁值的分组结果；`_clamp_duration` 钳位 |
| `ratchet_census` | 40 | D 组普查：71 总 / 42 待收口 / 分文件计数（只许降） |
| `pack_resolver_purity` | 1 | `pack_resolver.py` 里模型名判据行数，必须为 0 |
| `structure_guard` | 124 | `end/`、`Agents/` 直接读 `config/route_packs.json` / 吃解析器私有成员的清单，必须为空 |

## prompts/ 目录（P2.5 用，本轮只采集不比对）
`prompts/<kind>__<锁值>.txt` 是提示词**原文**快照：内容是下一批"能力卡注入 + prose 清理"
必然要改的东西，所以本轮**不断言相等**，只断言"存在且非空"（漂移只报告）。
到 P2.5 再把 `assert_matches_or_missing` 换成逐字比对，作为 prose 变更的审阅面。

已知会被这里抓到的两件事：
`packing_plan_note` 对 `2.0` 档仍写"每段尽量凑满 30 秒"（实际按 15 分组）；
`_INSTRUCTION["feed"]` 的 N 来自**不带锁**的裸 `pack_limit()`。
