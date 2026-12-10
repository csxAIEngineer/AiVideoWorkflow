"""Declarative gate policy interpreter (docs/gate-policy.md §1-5, §7, §8).

The policy is *data* (config/gate_policy.json); this module is a small generic
interpreter; the client is a thin executor. The core pipeline
(stage_gates/auto_gate_action/refine behavior) is NOT changed here.

Naming honesty: `model_calls_total` / `project_model_call_limit` 是「模型调用次数的
保守上界」——计的是推进类 RPC 派发次数，含少数零模型 RPC（如 projects.pause /
projects.media_urls），只会更早封顶、不会放宽。

Public surface:
  normalize_mode(value)            -> "fast" | "refine"
  load_table(path=None)            -> {"refine": [row, ...], "fast": [row, ...]}
  normalize(view, locks, folder=None) -> facts (names strictly per docs §4)
  match(facts, rows)               -> first matching row (or None)
  decide(project, view, locks)     -> directive (docs §2/§5), writes back
                                      progress.pipeline.policy via end.db.write_project
  read_mode(folder)/write_mode(folder, mode)  -> project-level mode sidecar

Mode persistence note: end/store_rows.py COLUMNS is a fixed schema and
_row_values() drops unknown project keys, so project["mode"] alone would not
survive write_project/read_project. We set project["mode"] for the in-memory
view AND persist a tiny sidecar (<folder>/mode.json) so tick/get/list/decide
can resolve it without touching the storage layer (out of this change's scope).

Predicate DSL (docs §3), AND across `when` keys:
  scalar                -> eq
  {"in": [...]}         -> fact value is a member of the list (list facts compare
                           by equality against each element)
  {"gt": n} / {"lt": n} -> numeric comparison
  {"exists": bool}      -> fact present (non-None) == bool
  {"not": cond}         -> negation of a nested condition

`do.params` may carry interpreter-resolved markers (server computes the real
params, client only adds `id`, docs §2):
  text "@drill"        -> advance pick from the drill options (project messages)
  text "@intake"       -> per-question lock default (question_id dispatch)
  text "@aspect"       -> brief-locked aspect or 16:9
  text "@asset_choice" -> local phrase repair first, then the model option
  rpc projects.script_revision.accept_as_is -> base_token/text_hash/idempotency_key
                          computed from script_revision.revision_token / script_accept._validate
"""

import hashlib
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE_PATH = ROOT / "config" / "gate_policy.json"
MODE_NAME = "mode.json"
# The render loop's own state file (end/render_loop.py write_locked/save_run_state).
# It is the only place that records WHO paused a rendering run.
RUN_STATE_NAME = "run_state.json"

# Project-level watchdog cap (docs §5): every stop is bounded even when a row
# omits budget.wall_s. Effective timeout = min(row.wall_s or inf, PROJECT_WALL_S).
PROJECT_WALL_S = 1800

# Project-level model-call ceiling (B3, docs/gate-policy.md):
# the VALUE is data (config/gate_policy.json "project_model_call_limit"), not
# code. It bounds the TOTAL advancing dispatches of one fast/Basic project across
# ALL rows and stops, so a pathological project that ping-pongs between stops to
# farm per-row budgets still converges to a bounded error instead of billing
# forever. Sent to the client as a sticky {"error": true} (I5), rule_id below.
PROJECT_CEILING_RULE = "fast-project-ceiling"

MODES = ("fast", "refine")


def normalize_mode(value):
    """Only "fast" selects fast; everything else (incl. None) is refine (docs §1)."""
    return "fast" if str(value or "").strip().lower() == "fast" else "refine"


def mode_path(folder):
    return Path(folder) / MODE_NAME


def read_mode(folder):
    path = mode_path(folder)
    if not path.is_file():
        return "refine"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "refine"
    return normalize_mode(data.get("mode") if isinstance(data, dict) else data)


def write_mode(folder, mode):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = mode_path(folder)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps({"mode": normalize_mode(mode)}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return normalize_mode(mode)


def load_table(path=None):
    """Read the decision table. Data, not code: a diff here is a policy change."""
    target = Path(path) if path else TABLE_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("gate_policy.json 必须是对象")
    table = {}
    for mode in MODES:
        rows = data.get(mode) or []
        if not isinstance(rows, list):
            raise ValueError("gate_policy.json %s 必须是数组" % mode)
        table[mode] = rows
    return table


def load_project_model_call_limit(path=None):
    """Read the fast project-level ceiling from the data file (docs §3 B3).

    Data, not code: the chosen value lives in config/gate_policy.json so a diff
    there is a policy change. Missing / invalid / <1 is a loud config error
    (fail closed) — we never silently drop the ceiling and allow unbounded
    billing on an unattended Basic project.

    命名诚实：这是「模型调用次数的保守上界」——计的是推进类 RPC 派发次数，含少数
    零模型 RPC（如 projects.pause / projects.media_urls），只会更早封顶、不会放宽。
    """
    target = Path(path) if path else TABLE_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    value = data.get("project_model_call_limit")
    if isinstance(value, bool):
        raise ValueError("config/gate_policy.json project_model_call_limit 必须是整数")
    try:
        limit = int(value)
    except (TypeError, ValueError):
        raise ValueError(
            "config/gate_policy.json 缺少 project_model_call_limit（项目级模型调用上限）"
        )
    if limit < 1:
        raise ValueError("config/gate_policy.json project_model_call_limit 必须 >= 1")
    return limit


# --- facts (docs §4) -------------------------------------------------------

def _pipeline(view):
    return ((view or {}).get("progress") or {}).get("pipeline") or {}


def _question(view):
    question = ((view or {}).get("progress") or {}).get("question") or {}
    return question if isinstance(question, dict) else {}


def _norm_text(value):
    return " ".join(str(value if value is not None else "").split())


def _can_reply(view):
    if isinstance((view or {}).get("can_reply"), bool):
        return view["can_reply"]
    status = (view or {}).get("status") or ""
    phase = ((view or {}).get("progress") or {}).get("phase") or ""
    if status == "drilling":
        return phase in ("drill_wait", "aspect_wait", "lock_wait")
    if status == "gate":
        return phase.startswith("gate_")
    return status == "done" and phase == "prompts_ready"


def _all_options_reject(view, options):
    effects = (view or {}).get("option_effects") or {}
    wildcard = effects.get("*")
    if isinstance(wildcard, dict) and wildcard.get("effect") == "reject":
        return True
    if not options:
        return False
    for label in options:
        effect = effects.get(label)
        if not (isinstance(effect, dict) and effect.get("effect") == "reject"):
            return False
    return True


def _read_run_state(folder):
    """Read `<folder>/run_state.json` for facts. Never raises, never mutates.

    end/render_loop.load_run_state() quarantines a corrupt file (it renames it
    aside, to preserve in-flight paid task ids). A policy read must stay pure,
    so anything unreadable/missing/broken degrades to an empty state here; the
    render loop itself keeps the quarantine behaviour.
    """
    if folder is None:
        return {}
    try:
        path = Path(folder) / RUN_STATE_NAME
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def render_failed(view, folder):
    """Public helper for the tick view: True only when the render loop paused on a
    step failure (run_state.paused_by == "failure"). Never true for a user pause."""
    return bool(_render_facts(view or {}, folder)[0])


def _render_facts(view, folder):
    """(render_failed, render_step, render_epoch) — docs §4, case 5695a4053fc5.

    A render pause and a user pause look identical from the project view:
    status/phase are both `paused`. Only the render loop knows who paused it, and
    it writes that into run_state.json `paused_by` (end/render_loop.py:
    "" | "user" (mark_user_pause) | "failure" (pause_for_failure)).

    - render_failed is True **only** for `status == "paused"` + `paused_by ==
      "failure"`. A user pause ("user"), a watchdog pause, a resumed/rebuilt run
      (paused_by "") and a missing/corrupt file are all False, so the fast table
      never auto-resets or auto-resumes something the user stopped.
    - render_step is the failing step id (run_state `current_step`).
    - render_epoch is that step's reset epoch (bumped by reset_current_step).
      It is what makes two failures of the same step two different signatures,
      so `budget.model` really bounds the retries instead of looping idempotently.
    """
    state = _read_run_state(folder)
    step = str(state.get("current_step") or "")
    paused = str((view or {}).get("status") or "")
    render_failed = paused == "paused" and str(state.get("paused_by") or "") == "failure"
    epoch = ""
    steps = state.get("steps")
    if isinstance(steps, dict):
        row = steps.get(step)
        if isinstance(row, dict) and row.get("epoch") is not None:
            epoch = str(row.get("epoch"))
    return render_failed, step, epoch


def normalize(view, locks, folder=None):
    """Produce the fact dict. Fact names are strictly those in docs §4.

    Complex judgments are precomputed here into booleans so the table only
    references fact names. `folder` (optional) lets us read the storyboard
    draft and the render loop's run_state.json on disk; without them we fall
    back to the view text / KEEP option and to the safe defaults
    (render_failed=False, render_step="").
    """
    from end.stage_runner import REPAIR_LIMIT, STORYBOARD_KEEP

    view = view or {}
    locks = locks or {}
    progress = view.get("progress") or {}
    pipeline = _pipeline(view)
    question = _question(view)
    options = [_norm_text(item) for item in (question.get("options") or []) if _norm_text(item)]

    repairs = int(pipeline.get("repairs") or 0)
    auto_retries = int(pipeline.get("auto_retries") or 0)
    machine_repairs = int(pipeline.get("machine_repairs") or 0)
    worker_exhausted = bool(pipeline.get("worker_exhausted"))
    budget_exhausted = (
        worker_exhausted
        or repairs >= REPAIR_LIMIT
        or auto_retries >= REPAIR_LIMIT
        or machine_repairs >= REPAIR_LIMIT
    )

    current = str(pipeline.get("current") or "")
    passed = bool(pipeline.get("passed"))
    report = str(pipeline.get("report") or "")

    from end.storyboard_contract import needs_human

    needs_human_storyboard = bool(
        current == "storyboard" and not passed and needs_human(report)
    )

    has_storyboard_draft = False
    if folder is not None:
        from end.stage_runner import storyboard_has_draft

        has_storyboard_draft = bool(storyboard_has_draft(folder))
    if not has_storyboard_draft:
        has_storyboard_draft = bool(str(view.get("storyboard") or "").strip()) or (
            STORYBOARD_KEEP in options
        )

    from end.locks import locked_aspect

    brief = str(view.get("brief") or "")
    aspect = str(locks.get("aspect") or "") or locked_aspect(brief)

    status = str(view.get("status") or "")
    render_failed, render_step, render_epoch = _render_facts(view, folder)
    return {
        "status": status,
        "phase": str(progress.get("phase") or ""),
        "current": current,
        "passed": passed,
        "check": str(pipeline.get("check") or ""),
        "repairs": repairs,
        "auto_retries": auto_retries,
        "worker_exhausted": worker_exhausted,
        "budget_exhausted": budget_exhausted,
        "question_id": str(question.get("id") or ""),
        "options": options,
        "all_options_reject": _all_options_reject(view, options),
        "has_video": bool(view.get("has_video")),
        "has_error": status == "error" or bool(view.get("error")),
        "can_reply": _can_reply(view),
        "render_recovery": (view.get("render_recovery") == "projects.render"),
        # 案例6：单步生图/出镜上游瞬时失败 → 渲染循环 pause_for_failure 写
        # run_state.json paused_by='failure'。project 视图本身分不清是谁暂停的。
        "render_failed": render_failed,
        "render_step": render_step,
        "render_epoch": render_epoch,
        "generation_hold": str(view.get("generation_hold") or ""),
        "needs_human_storyboard": needs_human_storyboard,
        "has_storyboard_draft": has_storyboard_draft,
        "aspect": aspect,
        "brief": brief,
        # Semantic block owned upstream: accepting such a script as-is leaves
        # downstream asset slots unfilled (unrecoverable by asset-side repair).
        "semantic_blocked": str(pipeline.get("semantic_status") or "") == "blocked",
        # Semantic review not clean-passed but soft (suspect/failed): fast gets ONE
        # auto-repair; a second failure accepts as-is (no second repair).
        "semantic_soft_unpassed": str(pipeline.get("semantic_status") or "") in ("suspect", "failed"),
        # Watchdog facts (filled with real values by decide; defaults keep normalize pure).
        "stage_age_s": 0.0,
        "stall_paused": False,
    }


# --- predicate DSL (docs §3) ----------------------------------------------

def _eval_condition(facts, name, cond):
    if isinstance(cond, dict):
        ok = True
        for op, arg in cond.items():
            if op == "in":
                ok = ok and (facts.get(name) in (arg or []))
            elif op == "gt":
                value = facts.get(name)
                ok = ok and isinstance(value, (int, float)) and value > arg
            elif op == "lt":
                value = facts.get(name)
                ok = ok and isinstance(value, (int, float)) and value < arg
            elif op == "exists":
                present = name in facts and facts.get(name) is not None
                ok = ok and (present == bool(arg))
            elif op == "not":
                ok = ok and not _eval_condition(facts, name, arg)
            elif op == "eq":
                ok = ok and (facts.get(name) == arg)
            else:
                # Unknown operator: fail closed.
                ok = False
        return ok
    # scalar -> eq
    return facts.get(name) == cond


def match(facts, rows):
    """First row whose `when` (AND of fact conditions) matches. Order matters."""
    for row in rows or []:
        when = row.get("when") or {}
        if all(_eval_condition(facts, name, cond) for name, cond in when.items()):
            return row
    return None


def _row_by_id(rows, row_id):
    for row in rows or []:
        if row.get("id") == row_id:
            return row
    return None


# --- signature / policy state (docs §5) -----------------------------------

def compute_sig(facts):
    payload = "|".join([
        str(facts.get("status") or ""),
        str(facts.get("phase") or ""),
        str(facts.get("question_id") or ""),
        ",".join(facts.get("options") or []),
    ])
    if facts.get("render_failed"):
        # 案例6 的关键边界：projects.reset 会把失败步的 epoch +1，于是「同一步再
        # 次失败」是一个**新停点**而不是同 sig 的幂等重复。没有这两段，同 sig 的
        # 幂等早返会绕过 budget.model，让自动重置（= 重复付费）无限循环。
        payload += "|render:" + str(facts.get("render_step") or "")
        payload += "|epoch:" + str(facts.get("render_epoch") or "")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _policy_of(project):
    pipeline = ((project or {}).get("progress") or {}).get("pipeline") or {}
    policy = pipeline.get("policy")
    return dict(policy) if isinstance(policy, dict) else {}


# --- param resolvers (server computes, client only adds id) ----------------

_ADVANCE_ORDER = [
    "继续", "接受可疑项并继续", "确认", "接受", "按你的推荐走",
    "先用这一稿继续", "补全", "补写分镜", "根据建议修改", "采用这版剧本", "确认放行", "保持原稿",
]

_INTAKE_DEFAULTS = {
    "track": "① 国内剧",
    "source": "① 原创",
    "narration_kind": "历史人物志",
    "reference_mode": "① 全能参考",
    "seam": "① 末帧定格承接",
    "style": "按你的推荐走",
    "combat": "R1 写实克制",
    "source_landed": "① 原创",
}


def _last_choice_options(project):
    for message in reversed((project or {}).get("messages") or []):
        if isinstance(message, dict) and message.get("role") == "assistant":
            opts = [_norm_text(o) for o in (message.get("options") or []) if _norm_text(o)]
            if opts:
                return opts
            return []
    return []


def _pick_advance(options):
    for label in _ADVANCE_ORDER:
        if label in options:
            return label
    return options[0] if options else ""


def _brief_duration_text(brief):
    from end.locks import explicit_duration_seconds

    seconds = explicit_duration_seconds(brief)
    if seconds:
        return "%d秒" % int(seconds)
    return "30秒"


def _resolve_text(marker, facts, project, view):
    from end.locks import locked_aspect

    options = facts.get("options") or []
    brief = facts.get("brief") or ""
    if marker == "@drill":
        opts = options or _last_choice_options(project)
        return _pick_advance(opts) or "按你推荐的方向继续"
    if marker == "@aspect":
        # facts.aspect already prefers the project-locked aspect (user's UI choice)
        # over brief-derived; fall back to brief then 16:9.
        return facts.get("aspect") or locked_aspect(brief) or "16:9"
    if marker == "@asset_choice":
        for label in options:
            if label.startswith("补上「") and label.endswith("」"):
                return label
        if "交给模型改这一块" in options:
            return "交给模型改这一块"
        return options[0] if options else "根据建议修改"
    if marker == "@intake":
        qid = facts.get("question_id") or ""
        if qid == "aspect":
            answer = facts.get("aspect") or locked_aspect(brief) or "16:9"
        elif qid == "duration":
            answer = _brief_duration_text(brief)
        else:
            answer = _INTAKE_DEFAULTS.get(qid, "")
        # apply_selection only accepts an option that was actually shown.
        if options and answer and answer not in options:
            answer = options[0]
        if not answer and options:
            answer = options[0]
        return answer
    return marker


def _accept_params(project, folder, brief):
    """Compute accept_as_is params, or fall back to send_message 继续.

    Source of truth: end/script_accept.py accept_as_is/_validate requires
    source, acknowledge_risk=True, text_hash, idempotency_key, base_token;
    base_token = end/script_revision.revision_token(id, official, candidate).
    A manuscript whose review already passed cannot use accept_as_is
    (_record_accept -> review_passed); there send_message 继续 is the real path.
    """
    from end.script_repair import load_candidate, official_script
    from end.script_review import content_hash, load_reviews, row_context_hash, story_context
    from end.script_revision import revision_token

    if folder is None:
        return None
    official = official_script(folder)
    if not str(official or "").strip():
        return None  # nothing to accept -> caller emits a bounded error
    row = load_candidate(folder)
    script_hash = content_hash(official)
    context_hash = content_hash(story_context(folder, brief))
    state = load_reviews(folder)
    srow = state.get("script") if isinstance(state.get("script"), dict) else {}
    mapped = srow.get("script_hash") == script_hash and row_context_hash(srow) == context_hash
    if mapped and srow.get("status") == "passed":
        return ("projects.send_message", {"text": "继续"})
    token = revision_token(project["id"], official, row)
    key = "gp-" + hashlib.sha256(
        (str(project["id"]) + script_hash).encode("utf-8")
    ).hexdigest()[:24]
    return (
        "projects.script_revision.accept_as_is",
        {
            "source": "official",
            "acknowledge_risk": True,
            "text_hash": script_hash,
            "base_token": token,
            "idempotency_key": key,
        },
    )


# --- directive construction ------------------------------------------------

def _directive(rule_id, note, wait_human=False, rpc=None, params=None, error=False, budget_left=None):
    out = {
        "rule_id": rule_id or "",
        "note": note or "",
        "wait_human": bool(wait_human),
        "rpc": rpc,
        "params": dict(params or {}),
        "budget_left": budget_left,
    }
    if error:
        out["error"] = True
    if wait_human or error:
        out["rpc"] = None
        out["params"] = {}
    return out


def _ceiling_error_directive(limit):
    """Bounded hard-error card once a fast project exhausts its advance ceiling."""
    return _directive(
        PROJECT_CEILING_RULE,
        "已达本项目推进次数上限（累计 %d 次），转有界错误卡；可手动重试" % limit,
        error=True,
    )


def _build(row, facts, project, view, locks, folder):
    do = row.get("do") or {}
    note = row.get("note") or ""
    rule_id = row.get("id") or ""
    if do.get("wait_human"):
        return _directive(rule_id, note, wait_human=True)
    if do.get("error"):
        return _directive(rule_id, note, error=True)
    rpc = do.get("rpc")
    params = dict(do.get("params") or {})
    if not rpc:
        return _directive(rule_id, note, wait_human=True)
    if rpc == "projects.script_revision.accept_as_is":
        resolved = _accept_params(project, folder, facts.get("brief") or "")
        if resolved is None:
            return _directive(rule_id, note + "（没有正式稿可按）", error=True)
        rpc, params = resolved
    elif rpc == "projects.send_message":
        text = params.get("text")
        if isinstance(text, str) and text.startswith("@"):
            params["text"] = _resolve_text(text, facts, project, view)
    return _directive(rule_id, note, rpc=rpc, params=params)


def _budget(row):
    budget = row.get("budget") or {}
    model = budget.get("model")
    model = int(model) if isinstance(model, (int, float)) else None
    wall = budget.get("wall_s")
    wall = float(wall) if isinstance(wall, (int, float)) else None
    return model, wall


def _fallback_directive(row, rows, facts, project, view, locks, folder, counts, seen):
    """Resolve a row's fallback chain to a concrete directive (bounded, no cycles)."""
    fallback = row.get("fallback")
    note = row.get("note") or ""
    if not fallback or fallback == "error" or fallback in seen:
        return _directive(row.get("id"), note + "（预算/超时已尽，转有界错误）", error=True), row.get("id")
    seen = seen | {fallback}
    fb_row = _row_by_id(rows, fallback)
    if fb_row is None:
        return _directive(row.get("id"), note + "（fallback 行缺失，转有界错误）", error=True), row.get("id")
    model, _wall = _budget(fb_row)
    used = int(counts.get(fb_row.get("id"), 0))
    if model is not None and used >= model:
        return _fallback_directive(fb_row, rows, facts, project, view, locks, folder, counts, seen)
    counts[fb_row.get("id")] = used + 1
    directive = _build(fb_row, facts, project, view, locks, folder)
    if model is not None:
        directive["budget_left"] = max(0, model - counts[fb_row.get("id")])
    return directive, fb_row.get("id")


def decide(project, view, locks):
    """Interpret the table for this project's mode and return a directive.

    Side effects (docs §5): maintain counts/last_sig/last_rule/started_at in
    progress.pipeline.policy, append a decision event, persist via
    end.db.write_project. Idempotent repeats (same sig + same rule) return the
    same directive without incrementing counts or re-writing.
    """
    from end.db import project_dir, read_project, write_project
    from end.render_loop import project_lock

    project = dict(project or {})
    project_id = project.get("id")
    folder = project_dir(project_id)
    mode = normalize_mode(project.get("mode") or read_mode(folder))
    project["mode"] = mode
    facts = normalize(view, locks, folder)
    rows = load_table().get(mode) or []

    policy = _policy_of(project)
    counts = dict(policy.get("counts") or {})
    model_calls_total = int(policy.get("model_calls_total") or 0)
    limit = load_project_model_call_limit()
    sig = compute_sig(facts)
    now_ts = time.time()
    same_sig = policy.get("last_sig") == sig
    started_at = float(policy.get("started_at") or now_ts) if same_sig else now_ts

    # Per-stage wall clock (docs §5 watchdog): a writing/building stage that never
    # reaches a gate (hung/exhausted write worker) must still be observable so the
    # fast table can pause+resume it instead of stalling silently.
    cur_stage = str(facts.get("current") or facts.get("phase") or "")
    if policy.get("stage") != cur_stage:
        stage_started = now_ts
    else:
        stage_started = float(policy.get("stage_started_at") or now_ts)
    facts["stage_age_s"] = now_ts - stage_started
    facts["stall_paused"] = bool(policy.get("stall_pause")) and facts.get("status") == "paused"

    matched = match(facts, rows)
    # Watchdog (docs §5): a stop persisting past its wall timeout falls back even
    # when the signature is unchanged, so an identical stuck gate cannot loop forever.
    timed_out = False
    if matched is not None:
        _model, wall = _budget(matched)
        effective_wall = min(wall, PROJECT_WALL_S) if wall is not None else PROJECT_WALL_S
        timed_out = (now_ts - started_at) > effective_wall

    # Idempotent repeat: same stop signature, same rule, within the watchdog ->
    # same directive, no count increment, no re-write. A bounded ERROR is sticky:
    # once reported for a signature it must not re-fire/re-log every poll (that
    # inflated counts and spammed the event feed while the user reads the card).
    last_rule_prev = policy.get("last_rule")
    last_row = _row_by_id(rows, last_rule_prev) if last_rule_prev else None
    is_ceiling_rule = last_rule_prev == PROJECT_CEILING_RULE
    sticky_error = bool(
        is_ceiling_rule
        or (last_row is not None and (last_row.get("do") or {}).get("error"))
    )
    if same_sig and (last_row is not None or is_ceiling_rule) and (not timed_out or sticky_error):
        if is_ceiling_rule:
            # 项目级上限错误同样粘滞：同 sig 重复 decide 不再写库、不再刷事件（I5）。
            return _ceiling_error_directive(limit)
        directive = _build(last_row, facts, project, view, locks, folder)
        model, _wall = _budget(last_row)
        if model is not None:
            directive["budget_left"] = max(0, model - int(counts.get(last_row.get("id"), 0)))
        return directive

    row = matched
    if row is None:
        # 绝不静默停住（docs §7 完整性底线）：表末行 fast-unmatched-human 已覆盖所有
        # 「不在推进中」的停点，走到这里说明连 status 取值都不认识。同样返回
        # wait_human（交人工、可见），不发任何自动动作、不写事件流（无 rule_id）。
        directive = _directive(
            "", "没有命中的策略行：不自动动作，交人工并等待状态变化", wait_human=True
        )
        last_rule = ""
    else:
        model, wall = _budget(row)
        used = int(counts.get(row.get("id"), 0))
        if (model is not None and used >= model) or timed_out:
            directive, last_rule = _fallback_directive(
                row, rows, facts, project, view, locks, folder, counts, {row.get("id")}
            )
        else:
            counts[row.get("id")] = used + 1
            directive = _build(row, facts, project, view, locks, folder)
            if model is not None:
                directive["budget_left"] = max(0, model - counts[row.get("id")])
            last_rule = row.get("id")

    # B3 项目级成本上限（仅 fast/Basic）：只有推进类动作（rpc 非空）消耗模型调用，
    # wait_human / error 卡不消耗。超上限收敛到有界错误卡，绝不再逐行刷预算。
    if mode == "fast" and directive.get("rpc"):
        if model_calls_total >= limit:
            directive = _ceiling_error_directive(limit)
            last_rule = PROJECT_CEILING_RULE
        else:
            model_calls_total += 1

    new_policy = {
        "counts": counts,
        "model_calls_total": model_calls_total,
        "last_sig": sig,
        "last_rule": last_rule,
        "started_at": started_at,
        "stage": cur_stage,
        "stage_started_at": stage_started,
        # Only a watchdog-initiated pause may be auto-resumed; a user pause never.
        "stall_pause": last_rule == "fast-write-stall-pause",
    }
    _persist(project_id, new_policy, directive, sig, project_lock, read_project, write_project)
    return directive


def _persist(project_id, new_policy, directive, sig, project_lock, read_project, write_project):
    """Merge policy state + decision event into the freshest row and write once."""
    with project_lock(project_id):
        fresh = read_project(project_id)
        if fresh is None:
            return
        progress = dict(fresh.get("progress") or {})
        pipeline = dict(progress.get("pipeline") or {})
        pipeline["policy"] = new_policy
        progress["pipeline"] = pipeline
        fresh["progress"] = progress
        # Only log decisions that actually fire a rule / action / error. A no-match
        # no-op (normal in-progress state) must not spam the event feed every poll.
        if directive.get("rule_id") or directive.get("rpc") or directive.get("error"):
            events = list(fresh.get("events") or [])
            events.append({
                "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "message": "门策略：%s" % (directive.get("note") or directive.get("rule_id") or "等待"),
                "rule_id": directive.get("rule_id") or "",
                "rpc": directive.get("rpc"),
                "sig": sig,
                "policy": True,
            })
            fresh["events"] = events
        write_project(fresh)


# --- --explain CLI (docs §8, human review tool) ----------------------------

def explain(view, locks=None, mode="fast", folder=None):
    facts = normalize(view, locks or {}, folder)
    rows = load_table().get(normalize_mode(mode)) or []
    row = match(facts, rows)
    return {
        "mode": normalize_mode(mode),
        "facts": facts,
        "sig": compute_sig(facts),
        "hit": row,
    }


def _main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(prog="python -m end.gate_policy", description="门策略命中审查")
    parser.add_argument("--explain", metavar="VIEW_JSON", help="录制的 gate view（JSON 字符串或文件路径）")
    parser.add_argument("--mode", default="fast", choices=MODES)
    parser.add_argument("--locks", default=None, help="locks JSON（字符串或文件路径）")
    parser.add_argument("--folder", default=None,
                        help="项目目录（读 run_state.json 出 render_failed/render_step 事实，"
                             "用于人工复核案例 5695a4053fc5 这类渲染暂停停点）")
    args = parser.parse_args(argv)
    if not args.explain:
        parser.print_help()
        return 0

    def _load(value):
        if value is None:
            return {}
        text = str(value).strip()
        if text.startswith("{") or text.startswith("["):
            return json.loads(text)
        path = Path(value)
        return json.loads(path.read_text(encoding="utf-8"))

    view = _load(args.explain)
    locks = _load(args.locks)
    print(json.dumps(explain(view, locks, args.mode, args.folder), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
