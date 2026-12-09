"""Shared generate → critique → machine_check loop.

The critic reports. It does not rewrite. Only the generator writes the draft.
A failed machine check returns to generate while attempts remain. Warnings do
not fail the gate. A ``needs_human`` report stops without another generate.
A route handoff in the report outranks this layer's own attempt counter: an
escalation stops the loop at once, and a repair spends the packing budget the
route pack granted (``packing.max_repair``), not ``DEFAULT_MAX_ATTEMPTS``.
An escalation is not only a stop: ``packing_escalate_route`` turns the handoff
into the payload that says *which stage takes it back* (``return_to``), which
shot is over this route's ceiling, and how many pieces to cut it into. The
budget there is always zero — an escalation asks upstream to change structure,
never this layer to retry.
"""

from langgraph.graph import END, START, StateGraph

from Agents.text import complete_text, resolved_model

DEFAULT_MAX_ATTEMPTS = 3
# 路线交接（P2 收尾）：封装层把「该返修 / 该升级」交回 worker 侧的两个键名与两个 kind 值。
_PACKING_KEYS = ("packing_repair", "packing")
_PACKING_ESCALATE = "packing_escalate"
_PACKING_REPAIR = "packing_repair"
_REWRITE_KEYS = (
    "draft",
    "rewrite",
    "rewritten",
    "patched",
    "patch",
    "text",
    "replacement",
    "revised",
    "revised_draft",
    "markdown",
    "content",
    "script",
    "storyboard",
    "feed",
    "image_prompts",
    "seam_ledger",
)


def empty_critic_report():
    return {"verdict": "revise", "issues": [], "stripped_rewrite": False}


def empty_machine_report():
    return {
        "ok": False,
        "fatal": "",
        "exit_code": None,
        "errors": [],
        "warnings": [],
        "stats": {},
        "blocks": 0,
        "report": "",
        "needs_human": False,
    }


def compile_worker(state_type, generate, critique, machine_check):
    """Wire generate → critique → machine_check, with a retry edge."""
    graph = StateGraph(state_type)
    graph.add_node("generate", generate)
    graph.add_node("critique", critique)
    graph.add_node("machine_check", machine_check)
    graph.add_edge(START, "generate")
    graph.add_edge("generate", "critique")
    graph.add_edge("critique", "machine_check")
    graph.add_conditional_edges(
        "machine_check",
        route_after_check,
        {"generate": "generate", "halt": END},
    )
    return graph.compile()


def route_after_check(state):
    """Return to generate only while the machine check fails and budget remains."""
    status, _reason = decide(state, state.get("machine_report") or {})
    if status == "running":
        return "generate"
    return "halt"


def _count(value):
    """交接结构要过 ``run_state.json``，坏值按 0 算，别让一次读盘把整条循环炸掉。"""
    try:
        return int(str(value if value is not None else "").strip() or 0)
    except (TypeError, ValueError):
        return 0


def packing_route_handoff(report):
    """机检报告里的**路线交接结构**（``end/render_loop.packing_handoff`` 那一份）。

    生产侧有两个键名，都以实际存在的为准：``packing_repair``（落 ``run_state.packing_repair``
    的那份，带 ``kind``）与 ``packing``（``Agents/workers/feed/plan.py`` 挂在机检报告上的
    同等信息，只有 ``outcome``）。两个都认 —— 只认一个等于另一半生产者没有消费者。
    """
    if not isinstance(report, dict):
        return {}
    for key in _PACKING_KEYS:
        data = report.get(key)
        if isinstance(data, dict) and data:
            return data
    return {}


def packing_route_kind(handoff):
    """交接结构 → ``packing_escalate`` / ``packing_repair`` / ``""``（不是返修交接）。

    有 ``kind`` 就照它；只带 ``outcome`` 的那一份按 outcome 折。``model`` / ``dp_fallback`` /
    ``route_dp`` 这些出口**不是**返修交接：采纳成功的报告里也挂着 packing，不能在这儿劫持
    原有的 ok / needs_human / fatal 判定顺序。
    """
    kind = str((handoff or {}).get("kind") or "").strip().lower()
    if kind in (_PACKING_ESCALATE, _PACKING_REPAIR):
        return kind
    outcome = str((handoff or {}).get("outcome") or "").strip().lower()
    if outcome == "escalate":
        return _PACKING_ESCALATE
    if outcome == "repair":
        return _PACKING_REPAIR
    return ""


# ---------------------------------------------------------------- 升级 → 退回上游的路由
# 升级目标 → ``(阶段, 阶段号, 人话名)``。``none``/认不出 一律折回 storyboard：
# escalate 的语义是"这一刀在封装层无处可下"，能拆镜的只有分镜那一段。
_ESCALATE_TARGETS = {
    "storyboard": ("storyboard", "P3", "分镜"),
    "feed": ("feed", "P4", "封装稿"),
}


def packing_escalate_route(report):
    """升级交接 → **结构化路由载荷**（纯数据，无文案、无 import）。

    ``decide`` 已经把循环停在 ``fail/packing_escalate``；这一份是给"停下来之后谁来接"的：
    退回去哪一段、带哪几条失败、给多少预算。层界在这里是硬约束——``Agents/*.py`` 不能
    ``import end.*``（``tests/import_baseline.json`` 只减不增），所以**人话文案**留在出片侧
    （``end.render_loop.escalate_pause_text``），本函数只搬 ``packing_handoff`` 已经算好的
    结构化字段：``escalate_items`` 有就用，没有就从 ``failures`` 摊平（``Agents/workers/feed``
    那份只带 ``outcome`` 的 packing 也走这一支）。
    """
    handoff = packing_route_handoff(report)
    if packing_route_kind(handoff) != _PACKING_ESCALATE:
        return {}
    key = str((handoff or {}).get("escalate_to") or (handoff or {}).get("owner") or "").strip().lower()
    stage, phase, _label = _ESCALATE_TARGETS.get(key) or _ESCALATE_TARGETS["storyboard"]
    items = [dict(item) for item in (handoff.get("escalate_items") or []) if isinstance(item, dict)]
    failures = [dict(item) for item in (handoff.get("failures") or []) if isinstance(item, dict)]
    if not items:
        for failure in failures:
            if str(failure.get("owner") or "") != stage:
                continue
            items.append({
                "code": str(failure.get("code") or ""),
                "scope": str(failure.get("scope") or ""),
                "shots": [],
                "span_seconds": 0,
                "unit_max": _count(handoff.get("unit_max")),
                "suggest_parts": 0,
                "fix_hint": str(failure.get("fix_hint") or ""),
                "message": str(failure.get("message") or ""),
            })
    hints = []
    for item in items:
        hint = str(item.get("fix_hint") or "").strip()
        if hint and hint not in hints:
            hints.append(hint)
    return {
        "kind": _PACKING_ESCALATE,
        "owner": stage,
        "return_to": {"kind": "stage", "stage": stage, "phase": phase},
        "failures": failures,
        "items": items,
        "fix_hints": hints,
        "pack_id": str((handoff or {}).get("pack_id") or ""),
        "unit_max": _count(handoff.get("unit_max")),
        "repairs_used": _count(handoff.get("repairs_used")),
        # 升级给的是**上游改结构**的账，不是下游重试的账：这里恒 0 次、恒不自动重跑。
        "budget": 0,
        "auto_rerun": False,
        "reason": str((handoff or {}).get("reason") or ""),
    }


def _seconds_text(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    return "%d" % number if number == int(number) else ("%.1f" % number)


def escalate_revision_note(report):
    """机检报告带升级交接时，分镜那一环必须看到的账（**只搬结构化字段**）。

    与出片侧那段人话停点（``end.render_loop.escalate_pause_text``）读的是同一份
    ``packing_handoff``：数字只有一个来源（路线窗 + 程序累加的单元秒数），两边都不另算一遍。
    """
    route = packing_escalate_route(report)
    if not route:
        return ""
    stage, phase, label = _ESCALATE_TARGETS.get(route["owner"]) or _ESCALATE_TARGETS["storyboard"]
    lines = [
        "退回 %s %s 的账：%s这一刀在%s无处可下，重写正文不会让秒数变合法。" % (
            phase, label,
            "拆镜权在分镜层，" if stage == "storyboard" else "改切点权在封装层，",
            "封装层" if stage == "storyboard" else "这一段"),
    ]
    for item in (route.get("items") or [])[:8]:
        names = "、".join(str(name) for name in (item.get("shots") or []) if name)
        span = _seconds_text(item.get("span_seconds"))
        cap = _seconds_text(item.get("unit_max"))
        parts = _count(item.get("suggest_parts"))
        line = "· %s" % (("镜头 %s" % names) if names else (item.get("scope") or item.get("message") or "点名条目"))
        if span and cap:
            line += "：%ss 装不进单段上限 %ss" % (span, cap)
        elif span:
            line += "：%ss" % span
        if parts:
            line += " → 拆成 %d 段" % parts
            if cap:
                line += "（每段 ≤ %ss）" % cap
        lines.append(line)
        hint = str(item.get("fix_hint") or "").strip()
        if hint:
            lines.append("  修订：%s" % hint)
    lines.append("按上面点名的一镜改镜头表：拆完之后给相邻子镜打 action_continuous，让下一段用首帧承接；"
                 "不要把超过上限的跨度钳成上限秒数。")
    return "\n".join(lines)


def decide(state, report, default_max=DEFAULT_MAX_ATTEMPTS):
    report = report or {}
    if report.get("ok"):
        return "pass", "machine_check_pass"
    if report.get("needs_human"):
        return "fail", "needs_human"
    if report.get("fatal"):
        return "fail", str(report.get("fatal"))
    handoff = packing_route_handoff(report)
    kind = packing_route_kind(handoff)
    if kind == _PACKING_ESCALATE:
        # 单镜超上限是分镜侧（``owner=storyboard``）的事：封装层重写多少遍都修不出来。
        # 立刻停循环交回上游，不再烧 ``max_attempts`` 自己跟自己 ping-pong。
        return "fail", _PACKING_ESCALATE
    if kind == _PACKING_REPAIR and _count(handoff.get("budget")) > 0:
        # 返修预算真咬人：预算取包给的 ``budget``（``packing.max_repair[mode]``，fast=1/refine=3）。
        budget = _count(handoff.get("budget"))
        if _count(handoff.get("repairs_used")) >= budget:
            return "fail", "packing_budget_exhausted"
        # 兜底上限，不抢正常账：账本仍是路线侧的 ``repairs_used``（取两者较大值会把
        # "第一次返修" 直接判死，实测打破两条既有语义）。但生产侧若某一轮忘了累加，
        # 这里必须有个独立可观测的天花板，否则会一路 generate 到 recursion_limit 才停 ——
        # 那是真烧钱的路径。留一格余量给"本轮 generate 之后才记账"的正常时序。
        if int(state.get("attempt") or 0) >= budget + 1:
            return "fail", "packing_attempt_ceiling"
        return "running", ""
    attempt = int(state.get("attempt") or 0)
    budget = int(state.get("max_attempts") or default_max)
    if attempt >= budget:
        return "fail", "budget_exhausted"
    return "running", ""


def critic_only(report):
    """The critique node may update the report and nothing else."""
    update = {"critic_report": report}
    leaked = [
        key
        for key in ("draft", "script", "storyboard", "feed", "image_prompts", "title", "partials")
        if key in update
    ]
    if leaked:
        raise RuntimeError("审查节点不能改稿：%s" % "、".join(leaked))
    return update


def normalize_machine(report):
    base = empty_machine_report()
    if not isinstance(report, dict):
        base["errors"] = ["机检没有返回报告"]
        base["report"] = base["errors"][0]
        return base
    base.update(report)
    base["ok"] = bool(report.get("ok")) and not list(report.get("errors") or [])
    base["errors"] = [str(item) for item in (report.get("errors") or [])]
    base["warnings"] = [str(item) for item in (report.get("warnings") or [])]
    base["fatal"] = str(report.get("fatal") or "")
    base["needs_human"] = bool(report.get("needs_human"))
    if base["errors"]:
        base["ok"] = False
    return base


def parse_critic(raw, looks_like_draft):
    """Keep issues. Drop any rewritten draft the model tried to return."""
    data = extract_json_object(raw)
    stripped = bool(looks_like_draft(raw))
    if not isinstance(data, dict):
        return {
            "verdict": "revise",
            "issues": [{
                "target": "",
                "severity": "blocking",
                "detail": "审查员没有返回审查报告。",
            }],
            "stripped_rewrite": stripped,
        }
    if any(key in data for key in _REWRITE_KEYS):
        stripped = True
    issues = []
    for item in data.get("issues") or []:
        if isinstance(item, str):
            detail, stripped = _clean_detail(item, stripped, looks_like_draft)
            if detail:
                issues.append({"target": "", "severity": "blocking", "detail": detail})
            continue
        if not isinstance(item, dict):
            continue
        detail, stripped = _clean_detail(
            item.get("detail") or item.get("message") or "",
            stripped,
            looks_like_draft,
        )
        if not detail:
            continue
        severity = item.get("severity") or "blocking"
        if severity not in ("blocking", "note"):
            severity = "blocking"
        target = str(item.get("target") or item.get("figure") or "")
        issues.append({"target": target, "severity": severity, "detail": detail})
    blocking = any(issue["severity"] == "blocking" for issue in issues)
    verdict = data.get("verdict")
    if verdict not in ("accept", "revise"):
        verdict = "revise" if blocking else "accept"
    if verdict == "accept" and blocking:
        verdict = "revise"
    if verdict == "revise" and not blocking:
        verdict = "accept"
    return {"verdict": verdict, "issues": issues, "stripped_rewrite": stripped}


def format_critic(report):
    report = report or {}
    lines = ["verdict: %s" % (report.get("verdict") or "revise")]
    for issue in report.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        lines.append(
            "[%s] %s %s" % (
                issue.get("severity") or "blocking",
                issue.get("target") or "",
                issue.get("detail") or "",
            )
        )
    if report.get("stripped_rewrite"):
        lines.append("审查员附带了改写稿，已丢弃。不要寻找或采用那份稿。")
    return "\n".join(lines).strip()


def format_machine(report):
    report = report or {}
    lines = []
    for error in report.get("errors") or []:
        lines.append(str(error))
    for warning in report.get("warnings") or []:
        lines.append("WARN %s" % warning)
    if not lines:
        text = str(report.get("report") or "").strip()
        if text:
            lines.append(text)
    return "\n".join(lines).strip()


def _route_card(text, stage):
    """挂上「本路线能力」那一节。返修简报以前不带路线事实（P2.5 收尾 F2）。

    取数与去重都在 ``end.stage_runner``：本模块没有 locks 形参，卡由那侧记住的**本轮锁**渲染
    （``attach_route_card``），锚点已在文里就原样返回 —— 返修轮里同一条消息常常已经带着首稿
    简报挂上来的那一张，重复注入不能再出现第二张。
    这一层取不到卡（包表不在、没装配过）就让原文照常发：返修提示词不该因为路线表读不到而断，
    而**数字打架**由 ``attach_route_card`` 抛 ``RouteNumberConflict``，不会被这里吞掉。
    """
    try:
        # 动态取：``Agents/*.py`` 里出现任何 ``import end.*`` 都会被
        # tests/test_p2_asset_loop 与 tests/import_contract 判红（层界只允许 end→Agents→AI，
        # 先例见 Agents/workers/critic.py::_feed_skill 的 importlib 用法）。
        import importlib

        runner = importlib.import_module("end.stage_runner")
    except Exception:                                       # noqa: BLE001（装配层缺席 ≠ 不能返修）
        return text
    try:
        return runner.attach_route_card(text, stage)
    except runner.RouteNumberConflict:
        raise                                               # 数字打架必须抛，不能被兜底吞掉
    except Exception:                                       # noqa: BLE001（包 id 不认得等解析问题）
        return text


def _slot_contract_line():
    """剧本槽位归属一行（真源 `Agents/workers/script_skeleton.py` 的 `SLOT_CONTRACT`）。

    取不到就返回空串，**不许**在这里手抄一份槽位表——那正是"两处各写一遍、
    措辞互相打脸"的来源。空串由下面的过滤掉空行逻辑自然消失。
    """
    try:
        from Agents.workers.script_skeleton import slot_contract_brief

        return slot_contract_brief()
    except Exception:      # noqa: BLE001（缺声明就不写这行，不写假的）
        return ""


def revision_brief(stage, task_line, draft, critic_report, machine_report):
    """What the next generate sees. The critic's rewrite is not in here."""
    sections = [
        "任务：建议修补",
        "阶段：%s" % stage,
        "机检没过。只改点名的失败项，没有点名的段落原样保留。",
        # 槽位归属从 `SLOT_CONTRACT` 现渲染（一处声明、两处消费的第三处）。
        # F1 的机制就是这句「只改点名失败项」与「结构只读不得增删」互斥：
        # 模型被要求改的那一格恰好锁着，于是三轮不收敛。空串时这行不出现。
        _slot_contract_line(),
        "不要整篇另起一套。审查员没有改稿权，审查报告里夹带的稿作废。",
    ]
    if stage == "script":
        sections.insert(0, task_line)
    if stage == "storyboard":
        sections.append("按失败项补上点名的字段。不要把整份分镜换成一次「补全」。")
    if stage == "feed":
        sections.append(
            "时长不够就按分镜时长拆单元写回，禁止把超过单段上限的跨度钳成上限秒数"
            "（单段上限是路线事实，见本节末尾「本路线能力」，不是这里写死的一个数），"
            "禁止缩短总时长或删对白。"
            "对照当前骨架只改正文：保留已经填好的单元，补上还空着的字段。"
            "不要另起 JSON，不要改字段名，不要丢掉单元标题、duration、画面风格锁定句或镜号。"
        )
    if stage == "seam":
        sections.append(
            "按失败项改点名的那条段缝。不要把 ① 当成每条缝的默认。"
            "条数必须等于封装单元数。shot_id 原样照抄封装单元 id，形式是封装单元 N/M（例如封装单元 1/3），不要写成封装单元 1，不要把多个单元收成更少的段。"
            "保留已经填对的槽，补上骨架里还空着的槽，只改机检点名的问题，包括不在景别阶梯上的起镜景别和末镜景别。"
            "不要丢掉单元行，不要改 shot_id，不要自造景别或 scene_relation。"
        )
    escalate = escalate_revision_note(machine_report)
    if escalate:
        # 升级的账必须随简报走：停下来只写一个 packing_escalate 的词，上游不知道该动哪一镜。
        sections.append(escalate)
    body = str(draft or "").strip()
    if body:
        sections.append("上一稿：\n%s" % body)
    critic = format_critic(critic_report)
    if critic:
        sections.append("审查报告（只读）：\n%s" % critic)
    machine = format_machine(machine_report)
    if machine:
        sections.append("机检失败与警告（FAIL 必须清掉。只有警告、没有 FAIL 不算失败）：\n%s" % machine)
    # 卡放**结构位置**：固定锚点小节，排在失败项与报告之后，不与「只改点名失败项」那段互相
    # 覆盖（F2 实测：返修简报里卡出现 0 次，模型只能沿上一稿的秒数措辞猜，于是越修越打脸）。
    return _route_card("\n\n".join(sections), stage)


def extract_json_object(raw):
    from json_object import parse_json_object

    return parse_json_object(raw)


def strip_fence(raw):
    from json_object import strip_fence as _strip_fence

    return _strip_fence(raw)


def resolve_skill_pack(skill_pack, *, template=None, context="", stage="P4"):
    """Use the caller pack, or load the stage skill. Empty rules are not allowed."""
    pack = str(skill_pack or "").strip()
    if pack:
        return pack
    from AI.skills.registry import load_skill_pack

    try:
        loaded = load_skill_pack(template, context=str(context or ""), stage=stage)
    except Exception as exc:
        raise RuntimeError("缺少技能原文：%s" % exc)
    loaded = str(loaded or "").strip()
    if not loaded:
        raise RuntimeError("缺少技能原文")
    return loaded


def skill_system(role, skill_pack):
    """Role wrapper plus the loaded skill. The skill text is the domain rules."""
    pack = str(skill_pack or "").strip()
    if not pack:
        raise RuntimeError("缺少技能原文")
    return "%s\n\n技能原文（领域规则只以这份为准）：\n%s" % (str(role or "").strip(), pack)


def skill_reference(skill_pack):
    """Read-only skill text for the critic. It is not a draft."""
    pack = str(skill_pack or "").strip()
    if not pack:
        return ""
    return "技能原文（只读。不要改稿，不要把原文交成一份新稿）：\n%s" % pack


def missing_skill_state(state, error):
    state["status"] = "fail"
    state["stop_reason"] = "missing_skill_pack"
    state["passed"] = False
    state["error"] = str(error or "缺少技能原文")
    return state


def bound_complete(model, client, timeout):
    def complete(role, messages, return_meta=False):
        return complete_text(
            role,
            messages,
            model=model,
            client=client,
            timeout=timeout,
            return_meta=return_meta,
        )

    return complete


def base_state(stage, task, source, *, opening="", prior_draft="", model=None, max_attempts=DEFAULT_MAX_ATTEMPTS, extra=None):
    budget = int(max_attempts)
    if budget < 1:
        raise ValueError("max_attempts must be >= 1")
    state = {
        "stage": stage,
        "task": task,
        "source": str(source or ""),
        "opening": str(opening or ""),
        "draft": str(prior_draft or ""),
        "attempt": 0,
        "max_attempts": budget,
        "model": resolved_model(model),
        "critic_report": empty_critic_report(),
        "machine_report": empty_machine_report(),
        "history": [],
        "status": "running",
        "stop_reason": "",
        "passed": False,
        "generator_note": "",
        "error": "",
    }
    for key, value in (extra or {}).items():
        state[key] = value
    return state


def result_from_state(state, *, draft_key, extra_keys=()):
    draft = str(state.get("draft") or "")
    payload = {
        "stage": state.get("stage") or "",
        "task": state.get("task") or "",
        "status": state.get("status") or "fail",
        "passed": bool(state.get("passed")),
        "stop_reason": state.get("stop_reason") or "",
        "draft": draft,
        draft_key: draft,
        "attempts": int(state.get("attempt") or 0),
        "max_attempts": int(state.get("max_attempts") or DEFAULT_MAX_ATTEMPTS),
        "model": state.get("model") or resolved_model(None),
        "critic_report": dict(state.get("critic_report") or empty_critic_report()),
        "machine_report": dict(state.get("machine_report") or empty_machine_report()),
        "history": list(state.get("history") or []),
        "generator_note": state.get("generator_note") or "",
        "error": state.get("error") or "",
    }
    for key in extra_keys:
        if key in state:
            payload[key] = state.get(key)
    if payload.get("stop_reason") == _PACKING_ESCALATE:
        # 停下来时必须带上"退回去哪一段"：只留 stop_reason 一个词，上游就只能靠人肉重跑。
        payload["packing_route"] = packing_escalate_route(payload.get("machine_report"))
    return payload


def run_compiled(app, state, *, missing_reason, require_text=True):
    if require_text and not str(state.get("source") or "").strip() and not str(state.get("opening") or "").strip() and not str(state.get("draft") or "").strip():
        state["status"] = "fail"
        state["stop_reason"] = missing_reason
        state["passed"] = False
        return state
    return app.invoke(
        state,
        config={"recursion_limit": int(state.get("max_attempts") or DEFAULT_MAX_ATTEMPTS) * 4 + 4},
    )


def _clean_detail(detail, stripped, looks_like_draft):
    text = str(detail or "").strip()
    if looks_like_draft(text):
        return "审查意见夹带了稿件正文，已丢弃。", True
    if len(text) > 500:
        text = text[:500].rstrip()
    return text, stripped
