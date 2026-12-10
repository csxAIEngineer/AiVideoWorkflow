"""Script worker: generate → machine-check critic → semantic-review critic.

The machine-check critic is the existing hard gate: an empty draft, an
unverified image claim, or an invented upload id. FAIL retries. Warnings
alone still pass. Semantic review runs only after that gate passes. It
reviews and does not rewrite. A blocked or failed semantic report goes back
to the generator. Preferences and suspects do not fail the loop. This loop
does not add a style-review gate and does not run ``validate_prompt``.
"""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from Agents.checks import check_script_draft
from Agents.text import resolved_model
from Agents.worker import (
    DEFAULT_MAX_ATTEMPTS,
    base_state,
    bound_complete,
    critic_only,
    decide,
    extract_json_object,
    missing_skill_state,
    normalize_machine,
    parse_critic,
    resolve_skill_pack,
    result_from_state,
    revision_brief,
    run_compiled,
    strip_fence,
)
from Agents.workers.critic import critic_user
from Agents.workers.generator import opening_or_fallback, run_generator
from Agents.workers.script_skeleton import (
    format_script_skeleton,
    restore_script_locks,
    script_skeleton,
    script_skeleton_failures,
    slot_contract_brief,)

STAGE = "script"
TASK = "script"

GENERATOR_SYSTEM = "\n".join((
    "你是剧本生成员。你只写剧本。",
    "审查员只交报告，不会替你改稿。机检只查空稿、没看见图却写已核验、以及编造的上传图编号。",
    "怎么写剧本，以技能原文为准。不要自己加文风门，也不要跑封装稿的 validate_prompt。剧本还没有封装。",
    # 场次标题是机检硬门（script_skeleton._CONFORMING_HEADING）。技能原文只在示例里给过一次，
    # 实测 8643b1844c21 的首稿把标题写成 `## EP001-SC01（0s-45s）`、场景另起一行写【场景】，
    # 于是直接撞「场次标题不是锁定格式」。这里把格式摊成可逐字照抄的一条，并点名不要那些写法。
    "场次标题必须写「## EP001-SC01｜内·地点·夜（0s - 45s）」：EP编号-SC编号 + 全角竖线 ｜ + "
    "内/外·地点·日夜 + 括号里的「起s - 止s」（秒数与连字符之间各留一个空格）。"
    "不要只写「## EP001-SC01（0s-45s）」，不要把场景另起一行写成【场景】，也不要用【人物】代替出场：——"
    "内外、地点、日夜是标题的组成部分，本场可见的角色与关键道具写进裸字段「出场：」。",
    # L3 格式消歧（docs/script-field-label-ambiguity.md §8）：让字段行在语法上就不同于台词行。
    # 标注类加【】——_scene_speaker_entries 跳过【开头的行（【音效】既有约定，实测含冒号内容也跳）；
    # 五个裸写字段由 lead 裁决点名：出场/对白/情节/情绪/钩子。实测依据：
    #   cast_names_for 只读裸「出场：」，【出场】→ cast=[] → FAIL「场次缺出场」，normalize 救不回；
    #   _dialogue_section_lines 只认裸「对白：」，【对白】→ 退回全文扫描（L2 失效）；
    #   end/hook.py:_HOOK_LINE 只读裸「钩子：」，【钩子】→「首场缺 钩子： 字段」；
    #   裸 钩子： 由 L1 注册表保证不会被当说话人，所以裸写是正解，不改 hook 门。
    "字段写法硬规范：标注/说明类字段一律写成「【字段名】内容」，整行不加粗、字段名后不写冒号。"
    "音效、视觉基调、段缝处理、段缝衔接以及任何自造的新字段都这样写，与本稿已有的【音效】同一写法。",
    "正例：【段缝衔接】末帧定格承接下一段。反例：段缝衔接：末帧定格承接、视觉基调：暖黄转冷——"
    "裸冒号字段行与台词同形（X：Y），机检靠词表排除，没登记的新字段名必然被当成说话人。",
    "五个字段必须裸写、禁止加【】：出场：、对白：、情节：、情绪：、钩子：——解析器/门按裸写定位："
    "出场名单读裸「出场：」，对白栏认裸「对白：」，情绪行按裸「情绪：」规范化，情节是剧本格式的固定填写槽，钩子门读裸「钩子：」。"
    "写成【出场】会读不到出场名单，直接报「场次缺出场」；写成【对白】对白栏定位失效。",
    "钩子：仅在钩子锁（hook_required）要求时出现，但出现就必须裸写「钩子：<类型>：<一句抓点>」；"
    "写成【钩子】会被钩子门判「首场缺 钩子： 字段」。",
    "整段回复是一个 JSON 对象。正式剧本放在 script，标题放在 title。圆桌意见放在 internal。",
    "机检失败或语义审查失败时，只改点名的问题。没有点名的段落原样保留。",
    "审查报告里如果夹了改写稿，那份稿作废。",
))

CRITIC_SYSTEM = "\n".join((
    "你是剧本审查员。你只审查，只交报告。",
    "禁止改写剧本，禁止输出 script、draft、rewrite、text。",
    "整段回复只能是一个 JSON 对象：",
    '{"verdict":"accept 或 revise","issues":[{"target":"位置","severity":"blocking 或 note","detail":"一句话"}]}',
    "没有要改的地方时 verdict 为 accept，issues 为空数组。",
    "detail 只指出问题，不写替换后的正文。",
    "评判标准只是机检技能：空稿、没看见图却写已核验、编造的上传图编号。",
    "不要用文风或写作技能审查。机检会在你之后再跑。你只交报告。",
))


class ScriptState(TypedDict, total=False):
    stage: str
    task: str
    source: str
    opening: str
    draft: str
    title: str
    internal: str
    partials: list
    locks: dict
    intake: list
    skill_pack: str
    partials: list
    attempt: int
    max_attempts: int
    model: str
    critic_report: dict
    machine_report: dict
    semantic_report: dict
    review_context: str
    history: list
    status: str
    stop_reason: str
    passed: bool
    generator_note: str
    error: str


def _looks_like_script(text):
    raw = str(text or "")
    if "\"script\"" in raw or '"script"' in raw:
        return True
    return len(raw) > 80 and "verdict" not in raw and ("场" in raw or "剧本" in raw)


def extract_script(raw, previous=""):
    data = extract_json_object(raw)
    text = ""
    if isinstance(data, dict):
        text = str(data.get("script") or "").strip()
    if not text:
        cleaned = strip_fence(raw)
        if cleaned and not cleaned.startswith("{"):
            text = cleaned.strip()
    if not text:
        return str(previous or "")
    return text


def absorb_script(raw):
    data = extract_json_object(raw)
    if not isinstance(data, dict):
        return {}
    payload = {}
    title = str(data.get("title") or "").strip()
    if title:
        payload["title"] = title
    internal = str(data.get("internal") or "").strip()
    if internal:
        payload["internal"] = internal
    partials = data.get("partials")
    if isinstance(partials, list):
        payload["partials"] = partials
    return payload


def _semantic_retry(state):
    """True when the machine check passed and semantic review must be repaired."""
    machine = state.get("machine_report") or {}
    semantic = state.get("semantic_report") or {}
    if not machine.get("ok"):
        return False
    return str(semantic.get("status") or "") in ("blocked", "failed")


def semantic_revision_brief(draft, report):
    """Repair text for a blocked or failed semantic review. Not a new draft."""
    report = report or {}
    sections = [
        "任务：剧本",
        "任务：建议修补",
        "阶段：script",
        "机检已过。语义审查未通过。只改审查点名的问题，没有点名的段落原样保留。",
        # F1 的案发点就在这里：V2 已过机检，是这一轮语义审查要求把「主角」从出场删掉，
        # 删完立刻撞上机检的「说话人 ∈ 出场」。槽位归属必须在这一行就说清（`出场` 是填写槽）。
        slot_contract_brief(),
        "不要整篇另起一套。语义审查只交报告，没有改稿权。报告里夹带的稿作废。",
        "偏好不阻断。单独的可疑项也不当作这次的失败项。阻断和审查失败要处理。",
    ]
    body = str(draft or "").strip()
    if body:
        sections.append("上一稿：\n%s" % body)
    reason = str(report.get("reason") or "").strip()
    if not reason:
        from end.script_review import format_issues

        reason = format_issues(report.get("issues") or [])
    if reason:
        sections.append("语义审查报告（只读，按它改）：\n%s" % reason)
    return "\n\n".join(sections)



def _with_skeleton(text, state):
    skeleton = format_script_skeleton(script_skeleton(state))
    body = str(text or "").strip()
    if not skeleton:
        return body
    if skeleton in body:
        return body
    if not body:
        return skeleton
    return "%s\n\n%s" % (body, skeleton)


def _first_write_user(state):
    opening = str(state.get("opening") or "").strip()
    if opening:
        user = opening
    else:
        story = str(state.get("source") or "").strip()
        user = "任务：剧本\n\n用户原文\n%s" % story
    return _with_skeleton(user, state)


def generator_messages(state):
    system = {"role": "system", "content": GENERATOR_SYSTEM}
    if int(state.get("attempt") or 0) < 1:
        return [system, {"role": "user", "content": _first_write_user(state)}]
    if _semantic_retry(state):
        user = semantic_revision_brief(
            state.get("draft") or "",
            state.get("semantic_report"),
        )
        return [system, {"role": "user", "content": _with_skeleton(user, state)}]
    user = revision_brief(
        STAGE,
        "任务：剧本",
        state.get("draft") or "",
        state.get("critic_report"),
        state.get("machine_report"),
    )
    return [system, {"role": "user", "content": _with_skeleton(user, state)}]


def critic_messages(state):
    return [
        {"role": "system", "content": CRITIC_SYSTEM},
        {"role": "user", "content": critic_user(
            TASK,
            "阶段：剧本审查。只交 JSON 报告，不要改稿。",
            "待审稿：\n%s" % str(state.get("draft") or "").strip(),
        )},
    ]


_REWRITE_KEYS = ("script", "draft", "rewrite", "rewritten", "text", "replacement", "revised", "content")


def default_script_reviewer(draft, state):
    """Semantic review through the existing rubric. Tests can replace this."""
    from end.script_review import review_script_text

    context = str((state or {}).get("review_context") or (state or {}).get("source") or "")
    return review_script_text(draft, context)


def _semantic_status(report):
    """Blocked and failed stop the loop. Suspects and preferences do not."""
    report = report or {}
    issues = [item for item in (report.get("issues") or []) if isinstance(item, dict)]
    severities = {str(item.get("severity") or "") for item in issues}
    status = str(report.get("status") or "")
    if "block" in severities or status == "blocked":
        return "blocked", issues
    if status == "failed":
        return "failed", issues
    if "suspect" in severities or status == "suspect":
        return "suspect", issues
    if status == "passed":
        return "passed", issues
    return "failed", issues


def _clean_semantic(report):
    status, issues = _semantic_status(report if isinstance(report, dict) else {})
    source = report if isinstance(report, dict) else {}
    cleaned = {
        "status": status,
        "reason": str(source.get("reason") or ""),
        "issues": issues,
        "script_hash": str(source.get("script_hash") or ""),
        "context_hash": str(source.get("context_hash") or ""),
    }
    if source.get("cache_key"):
        cleaned["cache_key"] = source.get("cache_key")
    if source.get("attempts"):
        cleaned["attempts"] = source.get("attempts")
    for key in _REWRITE_KEYS:
        cleaned.pop(key, None)
    return cleaned


def _route_after_machine(state):
    """Retry a machine FAIL. A pass continues to semantic review. A hard stop ends."""
    status, _reason = decide(state, state.get("machine_report") or {})
    if status == "running":
        return "generate"
    if status == "pass":
        return "semantic_review"
    return "halt"


def _route_after_semantic(state):
    if state.get("status") == "running":
        return "generate"
    return "halt"


def compile_script_graph(complete, checker=None, reviewer=None):
    check = checker or check_script_draft
    review = reviewer or default_script_reviewer

    def generate(state):
        attempt = int(state.get("attempt") or 0) + 1
        brief = opening_or_fallback(state, _first_write_user(state))
        if attempt > 1 and _semantic_retry(state):
            repair_text = _with_skeleton(semantic_revision_brief(
                state.get("draft") or "",
                state.get("semantic_report"),
            ), state)
        elif attempt > 1:
            repair_text = _with_skeleton(revision_brief(
                STAGE,
                "任务：剧本",
                state.get("draft") or "",
                state.get("critic_report"),
                state.get("machine_report"),
            ), state)
        else:
            repair_text = ""
        try:
            produced = run_generator(
                TASK,
                brief,
                role=GENERATOR_SYSTEM,
                complete=complete,
                partials=state.get("partials") or [],
                repair_text=repair_text,
            )
        except Exception as exc:
            return {
                "attempt": attempt,
                "error": "%s: %s" % (type(exc).__name__, exc),
                "generator_note": "model_error",
            }
        raw = produced.get("raw") or ""
        previous = str(state.get("draft") or "")
        draft = restore_script_locks(extract_script(raw, previous), script_skeleton(state))
        note = "revision_kept_previous" if previous.strip() and draft.strip() == previous.strip() and attempt > 1 else ""
        update = {"attempt": attempt, "draft": draft, "error": "", "generator_note": note}
        update.update(absorb_script(raw))
        update["partials"] = produced.get("partials") or []
        return update

    def critique(state):
        if state.get("generator_note") == "model_error":
            return critic_only({
                "verdict": "revise",
                "issues": [{
                    "target": "",
                    "severity": "note",
                    "detail": "生成没有返回新稿：%s" % (state.get("error") or ""),
                }],
                "stripped_rewrite": False,
            })
        try:
            raw = complete("critic", critic_messages(state))
        except Exception as exc:
            return critic_only({
                "verdict": "revise",
                "issues": [{
                    "target": "",
                    "severity": "note",
                    "detail": "审查调用失败：%s" % exc,
                }],
                "stripped_rewrite": False,
            })
        return critic_only(parse_critic(raw, _looks_like_script))

    def machine_check(state):
        try:
            produced = check(state.get("draft") or "", state)
        except Exception as exc:
            produced = report_unavailable(exc)
        produced = normalize_machine(produced)
        status, reason = decide(state, produced)
        history = list(state.get("history") or [])
        history.append({
            "attempt": int(state.get("attempt") or 0),
            "draft": str(state.get("draft") or ""),
            "critic_report": dict(state.get("critic_report") or {}),
            "machine_report": produced,
            "generator_note": str(state.get("generator_note") or ""),
        })
        return {
            "machine_report": produced,
            "status": status,
            "stop_reason": reason,
            "passed": status == "pass",
            "history": history,
        }

    def semantic_review(state):
        """Review only. The returned update has no draft."""
        try:
            produced = review(str(state.get("draft") or ""), dict(state))
        except Exception as exc:
            produced = {
                "status": "failed",
                "reason": "语义审查没有完成：%s" % exc,
                "issues": [],
            }
        report = _clean_semantic(produced)
        failing = report["status"] in ("blocked", "failed")
        attempt = int(state.get("attempt") or 0)
        budget = int(state.get("max_attempts") or DEFAULT_MAX_ATTEMPTS)
        if failing and attempt < budget:
            status, reason, passed = "running", "", False
        elif failing:
            status = "fail"
            reason = "semantic_blocked" if report["status"] == "blocked" else "semantic_failed"
            passed = False
        else:
            status, reason, passed = "pass", "script_gate_pass", True
        history = list(state.get("history") or [])
        entry = {
            "attempt": attempt,
            "draft": str(state.get("draft") or ""),
            "critic_report": dict(state.get("critic_report") or {}),
            "machine_report": dict(state.get("machine_report") or {}),
            "semantic_report": report,
            "generator_note": str(state.get("generator_note") or ""),
        }
        if history and history[-1].get("attempt") == attempt:
            history[-1] = entry
        else:
            history.append(entry)
        update = {
            "semantic_report": report,
            "status": status,
            "stop_reason": reason,
            "passed": passed,
            "history": history,
        }
        if "draft" in update or "script" in update:
            raise RuntimeError("语义审查不能改稿")
        return update

    graph = StateGraph(ScriptState)
    graph.add_node("generate", generate)
    graph.add_node("critique", critique)
    graph.add_node("machine_check", machine_check)
    graph.add_node("semantic_review", semantic_review)
    graph.add_edge(START, "generate")
    graph.add_edge("generate", "critique")
    graph.add_edge("critique", "machine_check")
    graph.add_conditional_edges(
        "machine_check",
        _route_after_machine,
        {"generate": "generate", "semantic_review": "semantic_review", "halt": END},
    )
    graph.add_conditional_edges(
        "semantic_review",
        _route_after_semantic,
        {"generate": "generate", "halt": END},
    )
    return graph.compile()


def report_unavailable(exc):
    return {
        "ok": False,
        "fatal": "checker_unavailable",
        "exit_code": 2,
        "errors": ["机检没有跑起来：%s" % exc],
        "warnings": [],
        "report": "机检没有跑起来：%s" % exc,
        "needs_human": False,
    }


def run_script_loop(
    story,
    *,
    locks=None,
    intake=None,
    opening="",
    prior_draft="",
    skill_pack="",
    model=None,
    max_attempts=DEFAULT_MAX_ATTEMPTS,
    client=None,
    timeout=None,
    complete=None,
    checker=None,
    reviewer=None,
):
    """Run the script loop once. ``complete``, ``checker``, and ``reviewer`` are test seams."""
    state = base_state(
        STAGE,
        TASK,
        story,
        opening=opening,
        prior_draft=prior_draft,
        model=model,
        max_attempts=max_attempts,
        extra={
            "locks": dict(locks or {}),
            "intake": list(intake or []),
            "skill_pack": str(skill_pack or ""),
            "semantic_report": {},
            "review_context": "",
        },
    )
    if not str(story or "").strip() and not str(opening or "").strip() and not str(prior_draft or "").strip():
        state["status"] = "fail"
        state["stop_reason"] = "missing_script"
        state["passed"] = False
        return _result(state)
    try:
        state["skill_pack"] = resolve_skill_pack(
            skill_pack,
            context=opening or story,
            stage="P1",
        )
    except RuntimeError as exc:
        return _result(missing_skill_state(state, exc))
    app = compile_script_graph(
        complete or bound_complete(model, client, timeout),
        checker=checker,
        reviewer=reviewer,
    )
    final = run_compiled(app, state, missing_reason="missing_script", require_text=False)
    return _result(final)


def _result(state):
    payload = result_from_state(
        state,
        draft_key="script",
        extra_keys=("title", "internal", "partials"),
    )
    payload["title"] = state.get("title") or ""
    payload["internal"] = state.get("internal") or ""
    payload["partials"] = list(state.get("partials") or [])
    payload["semantic_report"] = dict(state.get("semantic_report") or {})
    payload["model"] = state.get("model") or resolved_model(None)
    return payload
