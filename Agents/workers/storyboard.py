"""Storyboard worker: generate → critique → field and contract checks.

Named gaps (``S01 缺时长``) go back to the generator. An empty board or a shot
list that disagrees with the manuscript stops for a person. The generator
repairs the named fields. It does not replace the whole board the way 「补全」 does.
"""

from typing import TypedDict

from Agents.checks import check_storyboard_draft
from Agents.worker import (
    DEFAULT_MAX_ATTEMPTS,
    base_state,
    bound_complete,
    compile_worker,
    critic_only,
    decide,
    escalate_revision_note,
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
from Agents.workers.storyboard_skeleton import (
    format_storyboard_skeleton,
    restore_storyboard_locks,
    storyboard_skeleton,
)

STAGE = "storyboard"
TASK = "storyboard"

GENERATOR_SYSTEM = "\n".join((
    "你是分镜生成员。你只写一份完整分镜，放在 storyboard 字符串。",
    "审查员只交报告，不会替你改稿。机检查空稿、镜号和字段是否齐。",
    "分镜怎么写，以技能原文为准。",
    # L3 格式消歧（docs/script-field-label-ambiguity.md §8）：标注行加【】，机检字段保持裸写。
    # 实测依据（storyboard_contract._FIELD / project_shots）：
    #   【动作】→「分镜未完成：S01 缺动作」FAIL；【对白】→ 对白被静默丢成空（比 FAIL 更糟）。
    # 分镜格式没有钩子栏（钩子在剧本层由 EXT-HOOK-01 校验），这里不承诺它。
    "字段写法硬规范：机检字段与骨架已印出的字段行必须裸写、禁止加【】：动作：、景别机位：、时长：、资产：、站位：、朝向：、光线：、对白：、旁白：。"
    "机检按裸字段名读取，写成【动作】会报「缺动作」，写成【对白】会把这一镜的对白整句丢掉。",
    "在这些字段之外新增的标注/说明行（音效、视觉基调、段缝处理、段缝衔接、任何自造字段）写成「【字段名】内容」，"
    "与剧本已有的【音效】同一写法，整行不加粗、字段名后不写冒号；不要写成裸冒号行，也不要塞进对白：栏。",
    "正例：【音效】雨声渐强。反例：视觉基调：暖黄转冷、段缝衔接：末帧定格承接——"
    "裸冒号标注行与台词同形（X：Y），解析靠词表消歧、补不完，【】行在语法上就不是台词。",
    "机检点名缺哪一镜的哪个字段，就只补那个字段。其他镜原样保留。",
    "不要把整份分镜换成一次「补全」。不要写预演故事板。",
    "审查报告里如果夹了改写稿，那份稿作废。",
))

CRITIC_SYSTEM = "\n".join((
    "你是分镜审查员。你只审查，只交报告。",
    "禁止改写分镜，禁止输出 storyboard、draft、rewrite、text。",
    "整段回复只能是一个 JSON 对象：",
    '{"verdict":"accept 或 revise","issues":[{"target":"S01","severity":"blocking 或 note","detail":"一句话"}]}',
    "没有要改的地方时 verdict 为 accept，issues 为空数组。",
    "detail 只指出缺的字段，不写替换后的整镜。",
    "评判标准只是机检技能：空稿、镜号、字段、hold、镜头不一致。",
    "不要用写作技能审查。机检会在你之后再跑。你只交报告。",
))


class StoryboardState(TypedDict, total=False):
    stage: str
    task: str
    source: str
    opening: str
    draft: str
    locks: dict
    intake: list
    known_ids: list
    assets: list
    shots: list
    supplied_shots: list
    hold: str
    skill_pack: str
    partials: list
    attempt: int
    max_attempts: int
    model: str
    critic_report: dict
    machine_report: dict
    history: list
    status: str
    stop_reason: str
    passed: bool
    generator_note: str
    error: str


def _looks_like_board(text):
    raw = str(text or "")
    return "## S" in raw or "\"storyboard\"" in raw or '"storyboard"' in raw


def absorb_storyboard(raw):
    data = extract_json_object(raw)
    if isinstance(data, dict) and isinstance(data.get("shots"), list):
        return {"supplied_shots": data.get("shots")}
    return {}


def extract_storyboard(raw, previous=""):
    data = extract_json_object(raw)
    text = ""
    if isinstance(data, dict):
        text = str(data.get("storyboard") or "").strip()
        if not text:
            candidate = str(data.get("text") or "").strip()
            if candidate.startswith("##"):
                text = candidate
    if not text:
        cleaned = strip_fence(raw)
        if "## S" in cleaned or cleaned.startswith("##"):
            text = cleaned.strip()
    if not text:
        return str(previous or "")
    return text



def _with_skeleton(text, state):
    skeleton = format_storyboard_skeleton(storyboard_skeleton(state))
    body = str(text or "").strip()
    if not skeleton:
        return body
    if skeleton.strip() in body:
        return body
    if not body:
        return skeleton.strip()
    return "%s\n\n%s" % (body, skeleton.strip())


def _with_escalate(text, state):
    """退回那一轮的**第一稿**简报也要带上这份账，不只返修轮。

    ``escalate_revision_note`` 过去只挂在 ``revision_brief``（attempt ≥ 2）里，而分镜机检从不
    因为"某一镜装不进单段上限"打 FAIL——那是出片侧 packing 门的账，不是镜头字段的账。于是
    退回后的第一次落笔看不到"哪一镜 / 超了多少 / 建议拆几段"，改完还是同一笔账。
    没有退回记录（``machine_report`` 不带 packing）时**一字不加**，现行为不变。
    """
    note = escalate_revision_note((state or {}).get("machine_report"))
    body = str(text or "").strip()
    if not note:
        return body
    if note in body:
        return body
    return "%s\n\n%s" % (body, note) if body else note


def _first_write_user(state):
    opening = str(state.get("opening") or "").strip()
    if opening:
        user = opening
    else:
        user = "任务：分镜\n\n剧本：\n%s" % str(state.get("source") or "").strip()
    return _with_skeleton(_with_escalate(user, state), state)


def generator_messages(state):
    system = {"role": "system", "content": GENERATOR_SYSTEM}
    if int(state.get("attempt") or 0) < 1:
        return [system, {"role": "user", "content": _first_write_user(state)}]
    user = revision_brief(
        STAGE,
        "任务：分镜",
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
            "待审分镜：\n%s" % str(state.get("draft") or "").strip(),
        )},
    ]


def compile_storyboard_graph(complete, checker=None):
    check = checker or check_storyboard_draft

    def generate(state):
        attempt = int(state.get("attempt") or 0) + 1
        brief = _with_skeleton(_with_escalate(opening_or_fallback(state, _first_write_user(state)), state), state)
        repair_text = _with_skeleton(revision_brief(
            STAGE,
            "任务：分镜",
            state.get("draft") or "",
            state.get("critic_report"),
            state.get("machine_report"),
        ), state) if attempt > 1 else ""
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
        draft = restore_storyboard_locks(
            extract_storyboard(raw, previous),
            storyboard_skeleton(state),
        )
        note = ""
        if previous.strip() and draft.strip() == previous.strip() and attempt > 1:
            note = "revision_kept_previous"
        update = {"attempt": attempt, "draft": draft, "error": "", "generator_note": note}
        update.update(absorb_storyboard(raw))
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
        return critic_only(parse_critic(raw, _looks_like_board))

    def machine_check(state):
        try:
            produced = check(state.get("draft") or "", state)
        except Exception as exc:
            produced = {
                "ok": False,
                "fatal": "checker_unavailable",
                "exit_code": 2,
                "errors": ["机检没有跑起来：%s" % exc],
                "warnings": [],
                "report": "机检没有跑起来：%s" % exc,
                "needs_human": False,
            }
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

    return compile_worker(StoryboardState, generate, critique, machine_check)


def run_storyboard_loop(
    script,
    *,
    locks=None,
    intake=None,
    known_ids=None,
    assets=None,
    shots=None,
    hold="",
    opening="",
    prior_draft="",
    skill_pack="",
    model=None,
    max_attempts=DEFAULT_MAX_ATTEMPTS,
    client=None,
    timeout=None,
    complete=None,
    checker=None,
    escalate=None,
):
    """Run the storyboard loop once. ``complete`` and ``checker`` are test seams.

    ``escalate`` 是出片侧退回 P3 的那份交接（`end.render_loop.pending_packing_escalate`）。
    没有它，"退回分镜"就只是一句文案：分镜这一环看不到**是哪一镜超了上限、要拆成几段**，
    改完也不知道该销账。这里把它种进 `machine_report.packing`，让
    `Agents/worker.py:escalate_revision_note` 在第一次返修简报里就能读到同一份账
    （数字只有一个来源：路线窗 + 程序累加的秒数）。
    """
    state = base_state(
        STAGE,
        TASK,
        script,
        opening=opening,
        prior_draft=prior_draft,
        model=model,
        max_attempts=max_attempts,
        extra={
            "locks": dict(locks or {}),
            "intake": list(intake or []),
            "known_ids": list(known_ids or []),
            "assets": list(assets or []),
            "shots": list(shots or []),
            "hold": str(hold or ""),
            "skill_pack": str(skill_pack or ""),
        },
    )
    if isinstance(escalate, dict) and escalate:
        state["machine_report"] = dict(state.get("machine_report") or {})
        state["machine_report"]["packing"] = dict(escalate)
    if not str(script or "").strip() and not str(opening or "").strip() and not str(prior_draft or "").strip():
        state["status"] = "fail"
        state["stop_reason"] = "missing_script"
        state["passed"] = False
        return result_from_state(state, draft_key="storyboard")
    try:
        state["skill_pack"] = resolve_skill_pack(
            skill_pack,
            context=opening or script,
            stage="P3",
        )
    except RuntimeError as exc:
        return result_from_state(missing_skill_state(state, exc), draft_key="storyboard")
    app = compile_storyboard_graph(
        complete or bound_complete(model, client, timeout),
        checker=checker,
    )
    final = run_compiled(app, state, missing_reason="missing_script", require_text=False)
    return result_from_state(final, draft_key="storyboard", extra_keys=("supplied_shots",))
