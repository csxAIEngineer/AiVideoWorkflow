"""Stage machine checks. These call the existing checkers. They do not reimplement them.

Asset drafts stay on ``check_asset_blocks``. ``validate_prompt`` runs only for
an encapsulated feed. Warnings alone do not fail a gate that has no FAIL.
"""

import importlib
import re

from product_names import EMPTY_DRAFT


def _stage_runner():
    return importlib.import_module("end.stage_runner")


def _gates():
    return importlib.import_module("end.gates")


def _contract():
    return importlib.import_module("end.storyboard_contract")


def report(errors, warnings=None, *, fatal="", needs_human=False):
    errors = [str(item) for item in (errors or []) if str(item).strip()]
    warnings = [str(item) for item in (warnings or []) if str(item).strip()]
    return {
        "ok": not errors and not fatal,
        "fatal": fatal,
        "exit_code": 0 if not errors and not fatal else (2 if fatal else 1),
        "errors": errors,
        "warnings": warnings,
        "stats": {},
        "blocks": 0,
        "report": "\n".join(errors),
        "needs_human": bool(needs_human) and bool(errors or fatal),
    }


def check_script_draft(text, state=None):
    """Empty draft, unverified image claims, invented upload ids. No style review."""
    state = state or {}
    gates = _gates()
    raw = str(text or "")
    if not raw.strip():
        return report(["剧本是空的"])
    errors = []
    mode = str((state.get("locks") or {}).get("material_mode") or "M1")
    claim = gates.unverified_claim(raw, mode)
    if claim:
        errors.append("没看见图，却写了%s" % claim)
    invented = gates.invented_upload_claim(raw, state.get("intake") or [])
    if invented:
        errors.append(invented)
    from Agents.workers.script_skeleton import script_skeleton, script_skeleton_failures

    errors.extend(script_skeleton_failures(raw, script_skeleton(state)))
    return report(errors)


def storyboard_stops_for_person(text):
    """Empty boards and conflicts wait for a person.

    A named field gap (``S01 缺时长``) is repaired by the generator. It is not
    the full-board 「补全」 rewrite.
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    contract = _contract()
    if not contract.needs_human(raw):
        return False
    if raw.startswith("分镜未完成") and re.search(r"S\d+\s*缺", raw):
        return False
    return True


def check_storyboard_draft(text, state=None):
    """Empty board and project_shots / known-id failures. The generator fixes named fields."""
    state = state or {}
    gates = _gates()
    contract = _contract()
    raw = str(text or "")
    if not raw.strip():
        return report(["分镜是空的"], needs_human=True)
    errors = []
    mode = str((state.get("locks") or {}).get("material_mode") or "M1")
    claim = gates.unverified_claim(raw, mode)
    if claim:
        errors.append("没看见图，却写了%s" % claim)
    invented = gates.invented_upload_claim(raw, state.get("intake") or [])
    if invented:
        errors.append(invented)
    known = state.get("known_ids")
    if known is None:
        known = contract.known_ids(state.get("assets") or [])
    _shots, field_report = contract.project_shots(raw, known)
    if field_report:
        errors.append(field_report)
    elif state.get("shots"):
        conflict = contract.shots_conflict(_shots, state.get("shots"))
        if conflict:
            errors.append(conflict)
    hold = str(state.get("hold") or "").strip()
    if hold:
        errors.append(hold)
    # 钩子写进对白栏 → speaker=钩子 → 渲染层会念成旁白。分镜这一环就拦住，别等封装。
    hook_report = gates.structural_speaker_report(
        gates.structural_speaker_offenders(gates.storyboard_dialogue_lines(raw)), "分镜对白栏")
    if hook_report:
        errors.append(hook_report)
    from Agents.workers.storyboard_skeleton import (
        storyboard_skeleton,
        storyboard_skeleton_failures,
    )

    errors.extend(storyboard_skeleton_failures(raw, storyboard_skeleton(state)))
    joined = "\n".join(errors)
    return report(errors, needs_human=storyboard_stops_for_person(joined))


def _project_spec(state):
    """返修环里的账本：`spec.json` 里的 `packing_failures`。

    为什么必须在这里读：`check_feed_draft` 把稿子写成**临时文件**再跑机检，
    `gates.load_project_spec` 那套「从机检文件位置回推项目 spec.json」在这一路**必然失效**
    ——于是 intake / board / board_numbering / submit_media 四本账在返修环里全部隐形，
    模型看不到"为什么没过"，只能凭上一稿措辞猜。这正是 F1 那类振荡的燃料。

    用 stdlib 直接读，不 import `end.*`：`Agents → end` 是冻结的跨层边
    （`tests/import_baseline.json` 只减不增）。读不到 / 非 dict → `{}`，行为与改前相同。
    """
    import json
    import os

    folder = str((state or {}).get("project_folder") or "").strip()
    if not folder:
        return {}
    target = os.path.join(folder, "spec.json")
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.load(handle)
    except Exception:      # noqa: BLE001（老项目 / 还没落盘 / 坏 JSON：都按"没有账"走）
        return {}
    return data if isinstance(data, dict) else {}


def check_feed_draft(text, state=None):
    """H3 ``check_feed`` / ``validate_prompt``, plus duration, style, and shot skeleton.

    A warnings-only validator exit still passes. Duration shrink, a clamped
    over-limit span, deleted dialogue, a packed unit that misses the locked
    style sentence or carries a different one, and a unit whose local
    ``分镜N（起-止）`` headings disagree with the storyboard
    skeleton are FAILs even when the validator only printed an info line.
    """
    state = state or {}
    runner = _stage_runner()
    gates = _gates()
    raw = str(text or "")
    if not raw.strip():
        return report([EMPTY_DRAFT])
    errors = []
    warnings = []
    mode = str((state.get("locks") or {}).get("material_mode") or "M1")
    claim = gates.unverified_claim(raw, mode)
    if claim:
        errors.append("没看见图，却写了%s" % claim)
    import tempfile
    from pathlib import Path

    handle = tempfile.NamedTemporaryFile(
        "w",
        suffix=".md",
        prefix="feed-loop-",
        encoding="utf-8",
        delete=False,
    )
    path = Path(handle.name)
    try:
        handle.write(raw if raw.endswith("\n") else raw + "\n")
        handle.close()
        code, feed_report = gates.check_feed(
            path,
            (state.get("locks") or {}).get("model"),
            mode,
            (state.get("locks") or {}).get("track") or "1",
            spec=_project_spec(state),
        )
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    if code != 0:
        errors.append(feed_report or "投喂机检没过")
    else:
        for line in str(feed_report or "").splitlines():
            if "WARN" in line:
                warnings.append(line.strip())
    errors.extend(
        runner.feed_duration_failures(
            raw,
            state.get("storyboard") or "",
            state.get("shots") or [],
            locks=(state.get("locks") or {}),
        )
    )
    # 画风锁 / 镜号骨架硬门是否附加：真源是路线包 caps（锁值归一化后查包，不再比名字）。
    model_lock = (state.get("locks") or {}).get("model")
    if gates.style_lock_required(model_lock) or gates.skeleton_gate_required(model_lock):
        from Agents.workers.feed import (
            agreed_style,
            shot_skeleton_failures,
            style_lock_failures,
        )

        if gates.style_lock_required(model_lock):
            errors.extend(style_lock_failures(raw, agreed_style(state)))
        if gates.skeleton_gate_required(model_lock):
            errors.extend(shot_skeleton_failures(raw, state))
    return report(errors, warnings)
