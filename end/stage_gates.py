"""Stage machine gates (moved from end/stage_runner.py, AR-03 batch 4).

check_stage/gate_result/_gate_copy plus the gate label/phase/percent tables.
end/stage_runner.py re-exports every name here (end/server.py imports
_GATE_LABEL/_GATE_PHASE/_PERCENT/_gate_copy from stage_runner). check_feed is
resolved through the old stage_runner namespace because tests patch
"end.stage_runner.check_feed"; stage_runner-defined helpers/constants are
imported lazily for the same reason and to avoid an import cycle.
"""

import json
from pathlib import Path

from end.board_shots import (
    apply_feed_binding,
    apply_storyboard_shots,
    bind_feed_document,
    shots_are_placeholder,
)
from end.gates import (
    check_asset_blocks,
    dialogue_emotion_claim,
    invented_upload_claim,
    skeleton_gate_required,
    style_lock_required,
    uncovered_upload_claim,
    unverified_claim,
)
from end.intake import load_intake
from end.product_names import (
    EMPTY_DRAFT,
    EMPTY_DRAFT_REPLY,
    FEED_PASS,
    MACHINE_FAIL,
    MACHINE_GATE,
    STAGE_NAME,
    STORYBOARD_PASS,
    is_empty_draft,
)
from end.stages.feed_format import feed_duration_failures
from end.stages.previs import coerce_previs
from end.stages.voiceover import patch_h3_voiceover
from end.storyboard_contract import (
    has_shot_headings,
    known_ids,
    lock_projected_shots,
    marker_present,
    needs_human,
    project_into_spec,
    project_shots,
    read_hold,
)

_GATE_PHASE = {
    "recon": "gate_intel",
    "script": "gate_script",
    "asset": "gate_asset",
    "storyboard": "gate_storyboard",
    "seam": "gate_seam",
    "feed": "gate_feed",
}
_GATE_LABEL = {
    "recon": "对标情报卡",
    "script": "剧本门",
    "asset": "资产门",
    "storyboard": "分镜门",
    "seam": "分镜衔接",
    "feed": STAGE_NAME,
}
_PERCENT = {"recon": 18, "script": 30, "asset": 46, "storyboard": 62, "feed": 69, "seam": 76, "qc": 88}


def _repair_ledger_tail(accounting):
    """分账文案：空转轮与槽位补全不算「自动改了」，单独如实列出。

    accounting: {"noop_skips": 空转轮数, "slot_fills": 槽位补全次数}。全 0 返回空串，
    旧调用（不传 accounting）文案不变。
    """
    noop = int((accounting or {}).get("noop_skips") or 0)
    fills = int((accounting or {}).get("slot_fills") or 0)
    parts = []
    if noop:
        parts.append("%d 轮无可改项（未改稿，不计入返修）" % noop)
    if fills:
        parts.append("%d 次槽位补全" % fills)
    if not parts:
        return ""
    return "（另：%s）" % "、".join(parts)


def _gate_copy(stage, passed, report, tries=0, has_draft=False, accounting=None):
    from end import stage_runner
    if passed and stage == "script":
        return (
            "剧本门。机检已过，没有打回项。继续才进入资产。"
            "精修会先让你选改法，再写一版，写完仍停在这里。",
            ["继续", "精修"],
        )
    if passed and stage == "recon":
        return "对标情报卡写好了。确认后才写剧本。这张卡是来源，不是事实。", ["确认", "继续"]
    if passed and stage == "asset":
        return "资产门。机检已过。继续就进入分镜。", ["继续"]
    if passed and stage == "storyboard":
        return STORYBOARD_PASS, ["继续"]
    if passed and stage == "feed":
        return FEED_PASS, ["继续"]
    if passed and stage == "seam":
        return "分镜衔接。账本已过。继续才出图出片。", ["继续"]
    tail = (report or "").strip()
    if len(tail) > 1200:
        tail = tail[-1200:]
    if stage == "feed" and is_empty_draft(report):
        return EMPTY_DRAFT_REPLY, [stage_runner.ASSET_REVISE]
    if stage == "storyboard" and needs_human(report):
        if str(report or "").strip() == "分镜是空的" or not has_draft:
            reply = "分镜没写出来。预演稿不能当作分镜。"
            options = [stage_runner.STORYBOARD_FILL]
        elif tries:
            reply = "已自动改了%d次，还是没过。分镜还缺字段。" % tries
            options = [stage_runner.STORYBOARD_COMPLETE]
        else:
            reply = "分镜还缺字段，没有自动改写。"
            options = [stage_runner.STORYBOARD_COMPLETE]
        reply += _repair_ledger_tail(accounting)
        if tail:
            reply = reply + "\n" + tail
        return reply, options
    if stage in ("asset", "storyboard", "feed"):
        if stage == "feed":
            reply = MACHINE_FAIL
        else:
            reply = "机检没过。根据建议修改会按下面这些项改。"
        if tries:
            # tries 只含真实返修轮（pipeline["repairs"] 不再计 no-op 空转）。
            reply = "已自动改了%d次，还是没过。%s" % (tries, reply)
        reply += _repair_ledger_tail(accounting)
        if tail:
            reply = reply + "\n" + tail
        options = [stage_runner.ASSET_REVISE]
        if stage == "storyboard" and has_draft:
            options.append(stage_runner.STORYBOARD_KEEP)
        return reply, options
    if stage == "script":
        keep = "通过的部分留下"
    else:
        keep = "通过的部分留下"
    if tries:
        reply = "机检没过。已按检查结果自动改了%d次，还剩这些。根据建议修改会按这些项改上一稿，%s。" % (tries, keep)
    else:
        reply = "机检没过。下面是还要改的地方。根据建议修改会按这些项改上一稿，%s。" % keep
    reply += _repair_ledger_tail(accounting)
    if tail:
        reply = reply + "\n" + tail
    return reply, [stage_runner.ASSET_REVISE]


def gate_result(stage, passed, report, pipeline, has_draft=False):
    # tries 只认真实返修计数（no-op 空转记在 noop_skips，不进 repairs）。
    tries = int((pipeline or {}).get("repairs") or 0)
    fills = (pipeline or {}).get("slot_fills")
    if isinstance(fills, dict):
        fills = sum(int(value or 0) for value in fills.values())
    skips = (pipeline or {}).get("noop_skips")
    if isinstance(skips, dict):
        # 按阶段分账：门文案只列本阶段的空转轮，不把上一阶段的账算进来。
        skips = int(skips.get(stage) or 0)
    accounting = {
        "noop_skips": int(skips or 0),
        "slot_fills": int(fills or 0),
    }
    reply, options = _gate_copy(stage, passed, report, tries, has_draft=has_draft, accounting=accounting)
    phase = _GATE_PHASE.get(stage, "gate_fail")
    label = _GATE_LABEL.get(stage, "停在门上")
    if not passed and str((pipeline or {}).get("check") or "") == "machine":
        phase = "gate_machine"
        label = MACHINE_GATE
    stored = dict(pipeline or {})
    stored.update(
        {
            "current": stage,
            "action": "wait",
            "passed": bool(passed),
            "report": report or "",
        }
    )
    return {
        "terminal": "gate",
        "status": "gate",
        "stage": label,
        "progress": {
            "percent": _PERCENT.get(stage, 50),
            "phase": phase,
            "message": reply.split("\n", 1)[0],
            "pipeline": stored,
            "question": {"id": stage, "kind": "single", "reply": reply, "options": options, "cards": []},
        },
        "message": {
            "role": "assistant",
            "content": reply,
            "options": options,
            "choice_kind": "single",
            "cards": [],
        },
    }


def auto_gate_action(outcome):
    """Decide what End does after execute returns a gate.

    Script, polish, and an already-open per-block question stay human.
    Recon, asset, storyboard, and feed advance on pass. A failed asset,
    storyboard, or feed gate is repaired by rules first, then by the model.
    """
    from end import stage_runner
    if not outcome or outcome.get("terminal") != "gate":
        return "stop"
    progress = outcome.get("progress") or {}
    pipeline = progress.get("pipeline") or {}
    question = progress.get("question") or {}
    if question.get("id") in ("script_revise", "asset_repair_choice"):
        return "stop"
    current = str(pipeline.get("current") or "")
    passed = bool(pipeline.get("passed"))
    retries = int(pipeline.get("auto_retries") or 0)
    repairs = int(pipeline.get("repairs") or 0)
    needs_retry = bool(pipeline.get("retry_write")) and not passed
    if current == "script":
        if needs_retry and not pipeline.get("worker_exhausted") and retries < stage_runner.REPAIR_LIMIT - 1:
            return "retry_write"
        return "stop"
    if current not in ("recon", "asset", "storyboard", "seam", "feed"):
        return "stop"
    if current == "storyboard" and not passed and needs_human(pipeline.get("report")):
        return "stop"
    if pipeline.get("worker_exhausted") and current in ("storyboard", "seam", "feed") and not passed:
        return "stop"
    if needs_retry:
        if retries >= stage_runner.REPAIR_LIMIT - 1:
            return "stop"
        return "retry_write"
    if not passed:
        # 空转轮已路由失败类兜底且仍失败（或兜底不可用/已耗尽）：有界停门，
        # 落原 gate 失败路径等人处理。no-op 本身不增 repairs，不会提前烧尽预算。
        if pipeline.get("noop_stop"):
            return "stop"
        if str(pipeline.get("check") or "") == "machine":
            if int(pipeline.get("machine_repairs") or 0) >= stage_runner.REPAIR_LIMIT:
                return "stop"
            return "rewrite"
        # REPAIR_LIMIT 只认真实返修计数（repairs 已排除 no-op 空转轮）。
        if repairs >= stage_runner.REPAIR_LIMIT:
            return "stop"
        return "rewrite"
    return "advance"


def _spec_patch(stage, result, previous, locks=None):
    merged = dict(previous or {})
    result = result or {}
    if stage == "script":
        if result.get("title"):
            merged["title"] = result.get("title")
        if result.get("script"):
            merged["script"] = result.get("script")
    elif stage == "asset":
        if result.get("image_prompts"):
            merged["image_prompts"] = result.get("image_prompts")
        if result.get("assets"):
            merged["assets"] = result.get("assets")
    elif stage == "storyboard":
        if result.get("_storyboard_contract"):
            merged = project_into_spec(merged, result)
        else:
            if result.get("storyboard"):
                merged["storyboard"] = result.get("storyboard")
            if result.get("previs"):
                merged["previs"] = coerce_previs(result.get("previs") or "")
            merged = apply_storyboard_shots(merged)
        from end.seam_ledger import drop_packing

        merged = drop_packing(merged)
    elif stage == "seam":
        if isinstance(result.get("seam_ledger"), dict):
            merged["seam_ledger"] = result.get("seam_ledger")
        if isinstance(result.get("feed_units"), list) and result.get("feed_units"):
            merged["feed_units"] = result.get("feed_units")
    elif stage == "feed":
        from end.seam_ledger import packed_units, strip_seam

        merged = strip_seam(merged)
        if result.get("feed"):
            merged["feed"] = result.get("feed")
        if merged.get("storyboard_contract"):
            before = dict(merged)
            merged = apply_feed_binding(merged, locks=locks)
            merged = lock_projected_shots(before, merged)
        else:
            incoming = result.get("shots")
            if isinstance(incoming, list) and incoming and not shots_are_placeholder(incoming):
                merged["shots"] = incoming
            merged = apply_storyboard_shots(merged)
            merged = apply_feed_binding(merged, locks=locks)
        # 身份必须在 ``merged.pop("locks", None)`` **之前**取走：这一格写下的 feed_units 是
        # 后续提交与台账的读数的来源，无身份收口就等于把默认包的条数钉成这条项目的事实。
        # 调用方（``stage_runner``）手里有 ``read_locks(folder)``，带不带由那一路决定。
        merged["feed_units"] = packed_units(merged, locks=locks or merged.get("locks"))
    merged.pop("locks", None)
    return merged


def _load_spec(folder):
    path = Path(folder) / "spec.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def check_stage(folder, stage, locks, title=""):
    from end import stage_runner
    folder = Path(folder)
    internal = folder / "_内部_"
    mode = (locks or {}).get("material_mode") or "M1"
    if stage == "recon":
        text = stage_runner._read(internal / "对标情报卡.md")
        if not text.strip():
            return False, "对标情报卡是空的"
        return True, ""
    if stage == "script":
        text = stage_runner._read(internal / "剧本.md")
        if not text.strip():
            return False, "剧本是空的"
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        invented = invented_upload_claim(text, load_intake(folder))
        if invented:
            return False, invented
        from Agents.workers.script_skeleton import script_skeleton, script_skeleton_failures

        skeleton_errors = script_skeleton_failures(
            text,
            script_skeleton({"locks": locks or {}, "draft": ""}),
        )
        from end.hook import check_hook

        hook_failures = check_hook(text, locks)
        if hook_failures:
            # P1: compose machine + hook failures into one repair brief.
            from extensibility import Failure, compose_repair_brief

            fails = [Failure("script", "SCRIPT-STRUCT", e) for e in skeleton_errors]
            return False, compose_repair_brief(fails + hook_failures)
        if skeleton_errors:
            return False, "；".join(skeleton_errors)
        return True, ""
    if stage == "asset":
        path = internal / "assets.md"
        text = stage_runner._read(path)
        if not path.is_file() or not text.strip():
            return False, "资产稿是空的，继续会再写一次。"
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        items = load_intake(folder)
        invented = invented_upload_claim(text, items)
        if invented:
            return False, invented
        uncovered = uncovered_upload_claim(text, items, assets=_load_spec(folder).get("assets"))
        if uncovered:
            return False, uncovered
        code, report = check_asset_blocks(path)
        from Agents.workers.asset_skeleton import asset_skeleton, asset_skeleton_failures

        asset_locks = dict(locks or {})
        asset_locks["scene_lock_mode"] = stage_runner._scene_lock_mode(folder, locks)
        skeleton_errors = asset_skeleton_failures(
            text,
            asset_skeleton({"script": stage_runner._read(internal / "剧本.md"), "locks": asset_locks}),
        )
        if code != 0 or skeleton_errors:
            parts = []
            if code != 0 and report:
                parts.append(report)
            if skeleton_errors:
                parts.append("；".join(skeleton_errors))
            return False, "\n".join(parts)
        return True, ""
    if stage == "storyboard":
        text = stage_runner._read(internal / "分镜.md")
        if not text.strip():
            return False, "分镜是空的"
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        invented = invented_upload_claim(text, load_intake(folder))
        if invented:
            return False, invented
        spec = _load_spec(folder)
        required = (
            marker_present(folder)
            or spec.get("storyboard_contract") == "shot-prose-v1"
            or has_shot_headings(text)
        )
        if not required:
            return True, ""
        _shots, field_report = project_shots(text, known_ids(spec.get("assets")))
        if field_report:
            return False, field_report
        polluted = dialogue_emotion_claim(text)
        if polluted:
            return False, polluted
        from Agents.workers.storyboard_skeleton import (
            storyboard_skeleton,
            storyboard_skeleton_failures,
        )

        skeleton = storyboard_skeleton({
            "source": stage_runner._read(internal / "剧本.md") or str(spec.get("script") or ""),
            "locks": locks or {},
            "assets": spec.get("assets") or [],
        })
        skeleton_errors = storyboard_skeleton_failures(text, skeleton)
        if skeleton_errors:
            return False, "；".join(skeleton_errors)
        hold = read_hold(folder) or str(spec.get("storyboard_hold") or "").strip()
        if hold:
            return False, hold
        return True, ""
    if stage == "seam":
        from end.seam_ledger import check_seam_ledger, packed_units

        spec = _load_spec(folder)
        feed_text = stage_runner._read(internal / "feed.md") or spec.get("feed") or ""
        spec = dict(spec)
        if feed_text:
            spec["feed"] = feed_text
        # ``check_stage(folder, stage, locks, ...)`` 的形参里就有身份 —— 这道门从前没带进去，
        # 于是它按默认包的条数判这条路线的越界（配额 20 的路线会误报第 9 张起越界）。
        units = packed_units(spec, locks=locks)
        if not units:
            return False, "还没有提示词封装，不能做分镜衔接"
        path = internal / "分镜衔接.json"
        text = stage_runner._read(path)
        if not text.strip():
            return False, "分镜衔接是空的"
        try:
            saved = json.loads(text)
        except json.JSONDecodeError:
            return False, "分镜衔接不是账本"
        body = saved.get("seam_ledger") if isinstance(saved, dict) else {}
        produced = check_seam_ledger(body or {}, units, route=locks)
        if produced.get("ok"):
            return True, ""
        return False, produced.get("report") or "分镜衔接没过"
    if stage == "feed":
        from end.repair_rules.feed_unit_headers import recover_feed_units

        path = internal / "feed.md"
        text = recover_feed_units(stage_runner._read(path))
        bound, _groups = bind_feed_document(text, _load_spec(folder).get("assets") or [])
        if bound.strip():
            text = bound
        if text.strip() and text.strip() != stage_runner._read(path).strip():
            text = patch_h3_voiceover(text)
            stage_runner._write_internal(folder, "feed.md", text)
        if not text.strip():
            return False, EMPTY_DRAFT
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        code, report = stage_runner.check_feed(path, locks.get("model"), mode, locks.get("track") or "1")
        spec_now = _load_spec(folder)
        extras = feed_duration_failures(text, stage_runner._read(internal / "分镜.md"), spec_now.get("shots"), locks=locks)
        # 画风锁 / 镜号骨架硬门是否附加：真源是路线包 caps（锁值归一化后查包，不再比名字）。
        # 身份优先取 route.pack：happywan-45 / minih3-15 没有 alias_of，它们的
        # `locks.model` 仍是 legacy 兜底 "h3"，只按 model 判就会拿 **wan3-30 的 caps**
        # 来决定这条路线附加哪几道硬门（暗渠的第三处实例：前两处是 parse_route 与
        # stage 装配）。判据与装配必须和出片走同一个身份。
        model_lock = str(((locks or {}).get("route") or {}).get("pack")
                         if isinstance((locks or {}).get("route"), dict)
                         else ((locks or {}).get("route") or "")) or (locks or {}).get("model")
        if style_lock_required(model_lock):
            from Agents.workers.feed import agreed_style, style_lock_failures

            script = stage_runner._read(internal / "剧本.md") or str(spec_now.get("script") or "")
            extras.extend(style_lock_failures(text, agreed_style({"script": script, "locks": locks or {}})))
        if skeleton_gate_required(model_lock):
            from Agents.workers.feed import shot_skeleton_failures

            extras.extend(shot_skeleton_failures(text, {
                "storyboard": stage_runner._read(internal / "分镜.md"),
                "shots": spec_now.get("shots") or [],
                "source": str(spec_now.get("source") or ""),
                # 这一格以前没有：`packing_shot_skeleton` 拿不到 locks 就落
                # `clip_limit(locks=None)=30`，于是 happywan-45（上限 45、本片正好 45）
                # 被要求拆成 2 段，而简报那条路径算出的是 1 段——同一个稿子两条路径
                # 判出相反结论，模型三轮返修都改不对（实测项目 fc88537177c8，白跑 3 次）。
                "locks": locks or {},
            }))
        if code != 0:
            if extras:
                return False, (report or "").rstrip() + "\n" + "\n".join(extras)
            return False, report
        if extras:
            return False, "\n".join(extras)
        return True, ""
    return True, ""
