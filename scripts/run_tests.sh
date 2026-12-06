#!/usr/bin/env bash
# AiVideo 全量测试固定流程（单一入口，零新依赖）。
#
# 分层（默认全离线、确定性、不调真实模型、不起真实后端）：
#   1 manifest     RPC manifest 与 end/server.py METHODS 一致性（gen_rpc_manifest --check）
#   2 backend      后端离线全量 pytest（tests/，conftest 隔离 .env 的 PG/鉴权）
#   3 web          web 前端 node 测试（test_watch_poll / test_front_auth）
#   4 mini-static  小程序静态自检（dev/check.js：语法/JSON/路由/require/WXML/util 契约）
#   5 mini-e2e     小程序端到端 harness（dev/harness.js：自管 mock，场景 A~H）
#   6 real         【可选 --real】真实模型流程验证（real_flow_check.py，止于 feed，不出图/出片）
#
# 用法：
#   scripts/run_tests.sh                 # 跑 1~5（全离线）
#   scripts/run_tests.sh --real          # 1~5 + 真实模型流程（耗模型额度/时间）
#   scripts/run_tests.sh --only backend  # 只跑指定层（逗号分隔：manifest,backend,web,mini-static,mini-e2e,real）
#   scripts/run_tests.sh --list          # 只打印测试点清单，不执行
#   scripts/run_tests.sh --collect       # 打印后端用例收集数（pytest --collect-only）
#   AIVIDEO_TEST_PYTHON=/path/python scripts/run_tests.sh   # 覆盖解释器
#
# 退出码：任一层失败 → 非 0；全过 → 0。日志在 logs/tests/<stage>.log。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
LOGDIR="$ROOT/logs/tests"
mkdir -p "$LOGDIR"

# --- 解释器选择（与 restart.sh 同口径，优先含 pytest+pg 依赖的 venv） -----------
if [[ -n "${AIVIDEO_TEST_PYTHON:-}" ]]; then
  PY="$AIVIDEO_TEST_PYTHON"
elif [[ -x "$ROOT/.venv-test/bin/python" ]]; then
  PY="$ROOT/.venv-test/bin/python"
elif [[ -x "$ROOT/.venv-review/bin/python" ]]; then
  PY="$ROOT/.venv-review/bin/python"
else
  PY="$(command -v python3)"
fi

ALL_STAGES="manifest backend web mini-static mini-e2e real"
RUN_REAL=0
ONLY=""
MODE="run"

for arg in "$@"; do
  case "$arg" in
    --real) RUN_REAL=1 ;;
    --list) MODE="list" ;;
    --collect) MODE="collect" ;;
    --only) shift_next=1 ;;
    --only=*) ONLY="${arg#--only=}" ;;
    -h|--help) sed -n '2,30p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *)
      if [[ "${shift_next:-0}" == "1" ]]; then ONLY="$arg"; shift_next=0;
      else echo "未知参数: $arg（-h 看用法）" >&2; exit 2; fi ;;
  esac
done
# 兼容 --only a,b 形式（上面 --only 后置取值）
if [[ -n "${ONLY}" ]]; then
  STAGES="$(echo "$ONLY" | tr ',' ' ')"
else
  STAGES="manifest backend web mini-static mini-e2e"
  [[ "$RUN_REAL" == "1" ]] && STAGES="$STAGES real"
fi

# --- 测试点清单 ---------------------------------------------------------------
print_list() {
  cat <<'EOF'
AiVideo 测试点清单（固定流程 scripts/run_tests.sh）

[1 manifest] RPC 契约一致性
  - front/methods.js == end/server.py METHODS（gen_rpc_manifest.py --check）
  - 由 tests/test_rpc_contract.py 再钉一遍（前端方法集⊆注册表/owner 元数据/分发）

[2 backend] 后端离线全量 pytest（tests/，142 模块；conftest 隔离 PG/鉴权）
  门策略与快出/精修:
    gate_policy / fast_real_flow(6真实案例端到端) / auto_gates / auto_chain_flow
    confirm_drift / confirm_context_hash / asset_slot_fill / noop_repair_accounting
    script_accept / script_review / script_revision / script_opinion / opinion_candidate_gates
    delivery_retired / acceptance_gaps
  立项/锁/意图:
    intake_brief_tokens / drill_intent_capture / a3_lock_prompt / duration_choices
    seam_choices / scene_lock_mode / locks_durability / optimize_brief / product_names
  剧本/资产/分镜/封装 结构与机检:
    script_skeleton / script_cast_gate / script_cast_bold / script_chain / script_two_critics
    script_formal_skill / script_format_normalize / script_loading / script_stop_left_notice
    asset_skeleton / asset_blocks / asset_first_check / asset_gate_escape / asset_prompt_shape
    asset_subject_identity / asset_voice_hard_check / asset_voice_label / asset_image_no_labels
    asset_skeleton_no_cast / p2_asset_loop / fold_refill / skeleton_fold
    storyboard_contract / storyboard_skeleton / storyboard_dialogue_no_emotion / storyboard_asset_prompt
    feed_shot_skeleton / feed_ready_check / feed_style_lock / feed_packing_plan / feed_packing_collapse
    feed_dialogue_coverage / feed_dialogue_noise / feed_unit_dialogue / feed_debug_log
    seam_ledger / seam_skeleton / shot_contract / shot_contract_view / shot_duration_badge
    sk03_trim_contract / board_shots / prompt_handoff
  返修/修订图:
    repair_graph / repair_rules / repair_story_graph / revise_graph / revise_prompt
    rc1_rc2_repair / script_repair_graph / rerun_from / retouch
  渲染/出片/媒体:
    render_loop / render_split / image_node / image_store / minimax_image / download_retry
    media_range / clip_limit / soundtrack / job_steps / worker_complete / worker_state_rpc
    task_queue_wait_state / canvas_output_status / trace_list_display / trace_replay
  账户/鉴权/传输/存储:
    auth_rpc / account_pg / wx_login / migrate_pg / rpc_hardening / project_api
    project_tick / project_list_summaries / store_contract / transport_asset_io_units
    upload_binding / upload_coverage_gate / upload_semantic_coverage / delete_safety
    static_cache / media_range / h6_retention
  模型客户端/技能/架构:
    qwen_api / qwen_env / qwen_vision / text_route / text_ask_meta / parse_route_fallback
    route_skill / skill_templates / skill_archive / critic_skill / roundtable_split
    agents_rpc / agent_layout / generator_layout / llm_jobs / json_object / extensibility
    import_contract / process_split / stage_split_facade / stage_loops / suite_graph
    suite_graph_debug / no_debug_instrumentation / hook_capability / emotion_list_gate
    dialogue_pollution_gate / director_pipeline / draft_material_labels / chat_column_scroll
    chat_media_display / crew / review_truncation / script_chain

[3 web] web 前端 node 测试
  - tests/test_watch_poll.js（轮询/快照/驱动布防撤防，9 断言）
  - tests/test_front_auth.js（登录/401/主题/静态接线，7 断言）
  - tests/test_fast_driver.js（快出 paused 低频通道/失败迹象首问/间隔下限，5 断言）

[4 mini-static] 小程序静态自检 dev/check.js（8 组）
  - syntax(全部 .js node --check) / json / pages 路由四件套 / require 可解析+导出名
  - wxml 标签配对 / util 契约(config/rpc/format/autopilot/wxlogin/materials) / 瘦执行器契约
  - 素材(光标插入/重编号/创建参数 + 首页选图接线 + create 透传)

[5 mini-e2e] 小程序端到端 harness dev/harness.js（自管 mock，82 断言）
  A 全自动出片  B 手动切换  C 容错(404/stop)  D cookie jar 键一致
  E 决策表变体(suspect/废止交付门/技术停点/锁序列)  F --auth 媒体链路(401/相对地址/Cookie下载/保存相册)
  G --auth 微信静默登录  H 瘦执行器(policy.decide 驱动) + H7 渲染失败有界自愈(reset≤2/用户暂停不自动恢复/成片先交付)
  I 图素材上传(create materials 归一【U1 title】/光标标签保留/超8MB 413/坏base64 400/无素材原样)

[6 real]（--real 可选）真实模型流程验证 scripts/real_flow_check.py
  - 真实模型跑 剧本→资产→分镜→封装，止于 feed，绝不进 render/出图/出片
  - 耗模型额度与时间；需 .env 配好密钥；默认不跑
EOF
}

if [[ "$MODE" == "list" ]]; then print_list; exit 0; fi
if [[ "$MODE" == "collect" ]]; then
  echo "后端用例收集（pytest --collect-only）："
  "$PY" -m pytest tests --collect-only -p no:warnings 2>/dev/null | grep -E 'tests collected|error' | tail -1
  exit 0
fi

# --- 单层执行器 ---------------------------------------------------------------
declare -a RESULTS=()
OVERALL=0

run_stage() {
  local name="$1" desc="$2"; shift 2
  local log="$LOGDIR/$name.log"
  printf '\n\033[1m▶ [%s]\033[0m %s\n' "$name" "$desc"
  local start=$SECONDS
  if "$@" >"$log" 2>&1; then
    local dt=$((SECONDS-start))
    local summary; summary="$(grep -E 'passed|项 PASS|组通过|ok [0-9]|methods\)' "$log" | tail -1)"
    printf '  \033[32mPASS\033[0m (%ss) %s\n' "$dt" "${summary:-见 $log}"
    RESULTS+=("PASS|$name|${dt}s|${summary:-ok}")
  else
    local code=$?
    local dt=$((SECONDS-start))
    printf '  \033[31mFAIL\033[0m (exit %s, %ss) 日志: %s\n' "$code" "$dt" "$log"
    tail -15 "$log" | sed 's/^/    /'
    RESULTS+=("FAIL|$name|${dt}s|exit $code")
    OVERALL=1
  fi
}

stage_manifest()    { "$PY" scripts/gen_rpc_manifest.py --check && echo "manifest 一致 ($(grep -c '": {' front/methods.js) methods)"; }
stage_backend()     { "$PY" -m pytest tests -p no:warnings; }
stage_web()         { node tests/test_watch_poll.js && node tests/test_front_auth.js && node tests/test_fast_driver.js && node tests/test_canvas_graph.js && node tests/test_basic_page.js; }
stage_mini_static() { ( cd miniprogram && node dev/check.js ); }
stage_mini_e2e()    { ( cd miniprogram && node dev/harness.js ); }
stage_real()        { "$PY" scripts/real_flow_check.py; }

echo "AiVideo 全量测试固定流程"
echo "解释器: $PY"
echo "层: $STAGES"
[[ "$RUN_REAL" == "1" ]] && echo "⚠ --real：将调用真实模型（止于 feed），耗额度/时间"

for s in $STAGES; do
  case "$s" in
    manifest)    run_stage manifest    "RPC manifest 一致性"        stage_manifest ;;
    backend)     run_stage backend     "后端离线全量 pytest"         stage_backend ;;
    web)         run_stage web         "web 前端 node 测试"          stage_web ;;
    mini-static) run_stage mini-static "小程序静态自检 check.js"     stage_mini_static ;;
    mini-e2e)    run_stage mini-e2e    "小程序端到端 harness A~I"    stage_mini_e2e ;;
    real)        run_stage real        "真实模型流程(止于 feed)"     stage_real ;;
    *) echo "未知层: $s（可选: $ALL_STAGES）" >&2; OVERALL=1 ;;
  esac
done

# --- 汇总 ---------------------------------------------------------------------
printf '\n\033[1m════ 汇总 ════\033[0m\n'
printf '%-6s %-13s %-8s %s\n' "结果" "层" "耗时" "摘要"
for r in "${RESULTS[@]}"; do
  IFS='|' read -r st nm dt sm <<<"$r"
  if [[ "$st" == "PASS" ]]; then printf '\033[32m%-6s\033[0m %-13s %-8s %s\n' "$st" "$nm" "$dt" "$sm"
  else printf '\033[31m%-6s\033[0m %-13s %-8s %s\n' "$st" "$nm" "$dt" "$sm"; fi
done
if [[ "$OVERALL" == "0" ]]; then printf '\n\033[32m全部通过 ✔\033[0m\n'
else printf '\n\033[31m有失败层 ✘（详见 logs/tests/）\033[0m\n'; fi
exit "$OVERALL"
