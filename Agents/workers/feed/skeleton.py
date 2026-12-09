"""Local shot headings, cut times, and the gates for empty packed shots."""

import importlib
import re
from end.product_names import (
    UNIT_HEAD_LINE,
    UNIT_NAME,
)

from Agents.workers.feed.common import (
    _BOARD_DURATION,
    _BOARD_HEAD,
    _H3_FIELD_LINE,
    _H3_FIELD_NAMES,
    _insert_field,
    _storyboard_text,
    _style_units,
    _unit_label,
)
from Agents.workers.feed.wan_format import (
    WAN_FIELD_LINE,
    WAN_SECTIONS,
    WAN_SHOT_HEADING,
    canonical_wan_name,
    is_wan_shaped,
)
from Agents.workers.feed.style import (
    _STYLE_WRITERS,
    _subject_body,
)

# The repair names these packing writers and tells them to restore the skeleton.
_SKELETON_WRITERS = _STYLE_WRITERS


def format_cut_timecode(seconds):
    """``MM:SS.mmm`` from a second count. The unit timeline starts at 00:00.000."""
    total_ms = int(round(float(seconds) * 1000.0))
    if total_ms < 0:
        total_ms = 0
    minutes, remainder = divmod(total_ms, 60000)
    secs, millis = divmod(remainder, 1000)
    return "%02d:%02d.%03d" % (minutes, secs, millis)


def _unit_shots(durations, ids=None):
    """Local headings for one packed unit, as official Wan start-end 分镜 lines."""
    from Agents.workers.feed.wan_format import wan_shot_heading

    shots = []
    elapsed = 0.0
    for index, raw in enumerate(durations or [], 1):
        seconds = float(raw)
        start = elapsed
        end = elapsed + seconds
        shot = {
            "local": index,
            "duration": seconds,
            "start": start,
            "end": end,
            "cut": format_cut_timecode(start),
            "heading": wan_shot_heading(index, start, end),
        }
        if ids is not None and index - 1 < len(ids):
            shot["id"] = ids[index - 1]
        shots.append(shot)
        elapsed += seconds
    return shots


def _canonical_shot_id(raw, fallback_index):
    match = re.search(r"(\d+)", str(raw or ""))
    if match:
        return "S%02d" % int(match.group(1))
    return "S%02d" % int(fallback_index)


def _storyboard_heading_ids(text):
    found = []
    for line in str(text or "").splitlines():
        match = _BOARD_HEAD.match(line.strip())
        if match:
            found.append(_canonical_shot_id(match.group(1), len(found) + 1))
    return found


def _storyboard_duration_rows(text):
    """One row per ``时长`` line, in the same order as ``storyboard_duration_list``."""
    rows = []
    current = ""
    for line in str(text or "").splitlines():
        stripped = line.strip()
        head = _BOARD_HEAD.match(stripped)
        if head:
            current = _canonical_shot_id(head.group(1), len(rows) + 1)
            continue
        duration = _BOARD_DURATION.match(stripped)
        if not duration:
            continue
        shot_id = current or _canonical_shot_id("", len(rows) + 1)
        current = ""
        rows.append({"id": shot_id, "duration": float(duration.group(1))})
    return rows


def _packing_shot_rows(state):
    """Positive shots in the same order ``packing_groups`` consumes.

    Canvas durations win when any shot declares one, matching
    ``shot_duration_list``. Ids come from the shot, otherwise the storyboard
    heading in that same order.
    """
    state = state or {}
    canvas = []
    for shot in state.get("shots") or []:
        if not isinstance(shot, dict) or shot.get("duration") in (None, ""):
            continue
        try:
            seconds = float(shot.get("duration"))
        except (TypeError, ValueError):
            continue
        if seconds <= 0:
            continue
        canvas.append((shot, seconds))
    if canvas:
        board_ids = _storyboard_heading_ids(_storyboard_text(state))
        rows = []
        board_at = 0
        for index, (shot, seconds) in enumerate(canvas):
            raw = shot.get("id") if shot.get("id") not in (None, "") else shot.get("shot_id")
            if str(raw or "").strip():
                shot_id = _canonical_shot_id(raw, index + 1)
            elif board_at < len(board_ids):
                shot_id = board_ids[board_at]
                board_at += 1
            else:
                shot_id = "S%02d" % (index + 1)
            rows.append({"id": shot_id, "duration": seconds})
        return rows
    return [row for row in _storyboard_duration_rows(_storyboard_text(state)) if row["duration"] > 0]


def packing_gate():
    """四道门模块（P2 · A2）。

    ``Agents -> end.packing_gate`` 是一条**新的跨层边**，被 R0 契约
    （``tests/import_baseline.json``）拦住，所以按名取模块而不是写 import：
    与 ``end.stage_runner`` / ``end.locks`` 在本包里已有的取法同一套路。
    """
    return importlib.import_module("end.packing_gate")


def packing_fact_rows(state):
    """镜头表行：镜号、时长、场景、对白、``action_continuous`` / ``oner``（门与骨架的唯一行源）。

    顺序与 id 一律照 ``_packing_shot_rows``（也就是 ``packing_groups`` 吃的那份），
    其余字段从画布 shot 或分镜原文里补：G3 要 ``action_continuous``/``scene_id``，
    G4 要 ``dialogue``/``narration``。补不到就是空值——门只会因此少报，不会瞎报。
    """
    state = state or {}
    rows = _packing_shot_rows(state)
    if not rows:
        return []
    canvas = [shot for shot in (state.get("shots") or []) if isinstance(shot, dict)]
    board = _storyboard_duration_rows(_storyboard_text(state))
    by_id = {}
    for item in canvas + board:
        ident = str(item.get("id") or item.get("shot_id") or "").strip()
        if not ident:
            continue
        by_id.setdefault(_canonical_shot_id(ident, 0), item)
    out = []
    for index, row in enumerate(rows):
        source = by_id.get(_canonical_shot_id(row["id"], index + 1)) or {}
        merged = dict(source)
        merged["id"] = row["id"]
        merged["duration"] = row["duration"]
        out.append(merged)
    return out


def cut_plan_text(state, text=""):
    """模型稿里那句「单元N: 镜头 a-b」的出处：本次回稿优先，其次草稿/封装正文。"""
    for candidate in (text, (state or {}).get("draft"), (state or {}).get("feed")):
        body = str(candidate or "")
        if body.strip():
            return body
    return ""


def parse_model_cut_plan(state, text=""):
    """解析模型交的切点 → ``{"found", "cuts", "seams", "failures"}``。

    ``found`` 只说明稿子里**有没有**切点行。解析失败返回 ``EXT-PACK-05`` 的结构化失败，
    **不退回「用 DP 结果覆盖模型」**：格式错是 L2 返修的输入，不是兜底的理由。
    """
    gate = packing_gate()
    rows = packing_fact_rows(state)
    raw = cut_plan_text(state, text)
    if not rows or not raw:
        return {"found": False, "cuts": [], "seams": [], "failures": []}
    if not gate.has_cut_plan_lines(raw):
        return {"found": False, "cuts": [], "seams": [], "failures": []}
    try:
        cuts, seams = gate.parse_cut_plan(raw, len(rows))
    except gate.PackingGateError as error:          # CutPlanError 是它的子类
        return {"found": True, "cuts": [], "seams": [], "failures": list(error.failures)}
    return {"found": True, "cuts": [list(pair) for pair in cuts], "seams": list(seams),
            "failures": []}


_DECLARED_DURATION = re.compile(r"(?m)^duration\s*[:=：]\s*(\d+(?:\.\d+)?)")


def unit_durations_from_text(text):
    """封装稿里每单元那一行 ``duration:`` 的秒数（按单元标题的顺序）。

    这是**程序自己落过章的秒数**，不是模型写的数：切点行被剥掉之后，划分还能从这份
    声明里还原出来（``cuts_from_unit_durations``），镜号锁与出片门才不会拿 DP 去
    否决刚被采纳的那一刀（迁移稿 §9 R5）。
    """
    return [float(match.group(1)) for match in _DECLARED_DURATION.finditer(str(text or ""))]


def cuts_from_unit_durations(rows, durations, tolerance=0.05):
    """单元秒数 → 切点区间。要求每单元都能按镜头表**逐位累加**对上，对不上返回 ``[]``。

    只还原**边界落在真实镜号上**的划分：镜头是整数秒、时间码按镜头累加，所以一列声明
    秒数要么逐位对得上，要么就说明这份稿子与镜头表无关（返回空，交给调用方回落）。
    """
    seconds = [float(row.get("duration") or 0) for row in rows or []]
    wanted = [float(value) for value in durations or []]
    if not seconds or not wanted or abs(sum(seconds) - sum(wanted)) > tolerance:
        return []
    cuts = []
    cursor = 0
    for value in wanted:
        index = cursor
        while index < len(seconds) and sum(seconds[cursor:index + 1]) < value - tolerance:
            index += 1
        if index >= len(seconds):
            return []
        if abs(sum(seconds[cursor:index + 1]) - value) > tolerance:
            return []
        cuts.append([cursor + 1, index + 1])
        cursor = index + 1
    if cursor != len(seconds):
        return []
    return cuts


def declared_seams(state, units):
    """已落账的接续手段（``spec.feed_units[].d_lock`` / ``state["seams"]``），拿不到给空表。"""
    want = max(0, int(units or 0) - 1)
    if want <= 0:
        return []
    raw = (state or {}).get("seams") or (state or {}).get("d_locks")
    if isinstance(raw, dict):
        raw = [raw.get(index) for index in range(2, want + 2)]
    gate = packing_gate()
    codes = [gate.SEAM_BY_CODE.get(str(item or "").strip(), "") for item in list(raw or [])[:want]]
    while len(codes) < want:
        codes.append("")
    return [code for code in codes if code] or None


def adopted_packing(state, text="", mode=None, repairs_used=None):
    """P2 · A2 的唯一裁决入口：模型交了切点就按四道门裁，**没交切点才沿用 DP（现行为）**。

    返回 ``end.packing_gate.decide_packing`` 的形状并补两个顺手键：``rows``（门用的镜头表）
    与 ``groups``（每单元的秒数组，秒数由程序 ``sum``）。``outcome`` 为 ``""`` 表示这份稿子
    既没交切点也没从单元秒数还原出划分（A2 之前的旧行为，不是降级）；``origin`` 记切点从哪来：
    ``cut_plan`` = 模型交的切点行（四道门全跑），``units`` = 已落章的单元秒数还原
    （G3 没有新的声明可比，只跑 G1/G2/G4，理由同 L3 兜底）。
    """
    state = state if isinstance(state, dict) else {}
    gate = packing_gate()
    rows = packing_fact_rows(state)
    empty = {"outcome": "", "origin": "", "cuts": [], "seams": [], "groups": [], "units": [],
             "failures": [], "record": None, "brief": "", "reason": "", "rows": rows}
    if not rows:
        return empty
    cached = state.get("packing_decision")
    fresh = bool(text) and gate.has_cut_plan_lines(text)
    if isinstance(cached, dict) and cached.get("outcome") and not fresh:
        return cached
    locks = state.get("locks") if isinstance(state.get("locks"), dict) else {}
    origin = ""
    raw = cut_plan_text(state, text)
    plan = parse_model_cut_plan(state, text)
    if plan["found"] and not plan["cuts"]:
        # 切点行在稿里，但结构不合法（含「模型写了秒数」）→ 结构化失败，绝不拿 DP 覆盖。
        decision = dict(empty)
        decision.update({"outcome": "repair", "origin": "cut_plan", "failures": plan["failures"],
                         "reason": plan["failures"][0].line() if plan["failures"] else ""})
        decision["brief"] = gate.compose_repair_brief(plan["failures"]) if plan["failures"] else ""
        state["packing_decision"] = decision
        return decision
    cuts = list(plan["cuts"])
    seams = plan["seams"]
    if cuts:
        origin = "cut_plan"
    else:
        recovered = cuts_from_unit_durations(rows, unit_durations_from_text(raw))
        if recovered:
            cuts, origin = recovered, "units"
            seams = declared_seams(state, len(cuts))
    if not cuts:
        return empty
    if mode is None:
        mode = _packing_mode(state, locks)
    if repairs_used is None:
        repairs_used = _repair_rounds_used(state)
    decision = gate.decide_packing(
        rows,
        cuts=cuts,
        seams=seams,
        model=locks.get("model"),
        locks=locks,
        mode=mode,
        repairs_used=repairs_used,
        total_seconds=locks.get("duration_seconds"),
        gates=("G1", "G2", "G4") if origin == "units" else None,
    )
    decision["rows"] = gate.normalize_rows(rows)
    decision["origin"] = origin
    decision.setdefault("source", decision.get("outcome") or "")
    state["packing_decision"] = decision
    return decision


def _packing_mode(state, locks=None):
    """返修档：``fast`` 与 ``refine`` 的预算不同（``packing.max_repair`` 按端分档）。"""
    for source in (locks, state):
        for key in ("packing_mode", "mode", "gate_mode"):
            value = str(((source or {}).get(key)) or "").strip().lower()
            if value in ("fast", "refine"):
                return value
    try:
        policy = importlib.import_module("end.gate_policy")
    except Exception:                               # noqa: BLE001（没这层就按 refine，不猜）
        return "refine"
    for source in (locks, state):
        for key in ("packing_mode", "mode", "gate_mode"):
            value = (source or {}).get(key)
            if value not in (None, ""):
                try:
                    return policy.normalize_mode(value)
                except Exception:                   # noqa: BLE001
                    return "refine"
    return "refine"


def _repair_rounds_used(state):
    """已经用掉几轮返修：封装图的重写轮数就是 ``attempt-1``（首写不占预算）。"""
    try:
        return max(0, int((state or {}).get("attempt") or 1) - 1)
    except (TypeError, ValueError):
        return 0


def adopted_groups(state, text=""):
    """被采纳的划分 → 每单元秒数组；没采纳到就返回 ``[]``（调用方自己回落 DP）。"""
    decision = adopted_packing(state, text)
    if decision.get("outcome") != "model":
        return []
    return [list(group) for group in decision.get("groups") or []]


def packing_shot_skeleton(state, limit=None):
    """Local ``[Shot N]`` headings for each packed unit.

    Numbers restart at 1 inside the unit. ``[Shot 1]`` has no cut. Each later
    cut is the sum of the earlier shots in that unit, as ``MM:SS.mmm``.
    A span over the clip limit stays its own unit at its real length. It is
    not clamped, and it is not given a cut time by shortening it.

    P2 · A2：单元分组按**采纳后的划分**出。模型交的切点过了四道门就用它
    （``adopted_packing``），没交切点或没采纳才回落到 DP 分组（现行为）。
    """
    from end.locks import clip_limit

    rows = _packing_shot_rows(state)
    if not rows:
        return []
    groups = adopted_groups(state)
    if not groups:
        if limit is None:
            limit = clip_limit(locks=(state or {}).get("locks"))
        runner = importlib.import_module("end.stage_runner")
        groups = runner.group_shot_durations(
            [row["duration"] for row in rows], limit, locks=(state or {}).get("locks")
        )
    skeleton = []
    cursor = 0
    for group in groups:
        ids = [rows[cursor + offset]["id"] for offset in range(len(group))]
        cursor += len(group)
        skeleton.append(_unit_shots(group, ids))
    return skeleton


def format_shot_skeleton(skeleton):
    """One line per unit: storyboard ids, then the local headings the writer fills."""
    lines = []
    units = list(skeleton or [])
    total = len(units)
    for index, shots in enumerate(units, 1):
        ident = "、".join(str(shot.get("id") or "") for shot in shots if shot.get("id"))
        rendered = " / ".join(shot["heading"] for shot in shots)
        if ident:
            lines.append("【%s %s/%s】%s：%s" % (UNIT_NAME, index, total, ident, rendered))
        else:
            lines.append("【%s %s/%s】%s" % (UNIT_NAME, index, total, rendered))
    return "\n".join(lines)


_SHOT_HEADING_LINE = re.compile(r"^[ \t]*\[Shot\s+(\d+)\]([^\n]*)$")


_CLOCK_PREFIX = re.compile(
    r"^[ \t]{0,14}(?:At|在)[ \t]*\d{1,2}:\d{2}\.\d{3}(?:[ \t]*处)?[ \t]*[,，]?[ \t]*",
    re.IGNORECASE,
)


_OFFICIAL_CUT = re.compile(r"^[ \t]+At[ \t]+(\d{2}:\d{2}\.\d{3})(?!\d)")


_EARLY_CLOCK = re.compile(
    r"^[^\n]{0,14}?(?:At|在)[ \t]*\d{1,2}:\d{2}",
    re.IGNORECASE,
)


def _match_section(line):
    raw = str(line or "").strip()
    field = _H3_FIELD_LINE.match(raw)
    if field:
        return field.group(1), field.group(2)
    field = WAN_FIELD_LINE.match(raw)
    if field:
        return canonical_wan_name(field.group("name")), field.group("rest")
    return None


def _known_section_names():
    return set(_H3_FIELD_NAMES) | set(WAN_SECTIONS)


def _field_parts(block, name):
    lines = str(block or "").splitlines(keepends=True)
    header_at = None
    inline = ""
    for index, raw_line in enumerate(lines):
        field = _match_section(raw_line)
        if field and field[0] == name:
            header_at = index
            inline = str(field[1] or "").strip()
            break
    if header_at is None:
        return None
    body_end = header_at + 1
    while body_end < len(lines):
        field = _match_section(lines[body_end])
        if field and field[0] in _known_section_names():
            break
        body_end += 1
    return header_at, inline, lines[header_at + 1:body_end], body_end, lines


def _detailed_description_text(block):
    parsed = _field_parts(block, "分镜") or _field_parts(block, "detailed_description")
    if parsed is None:
        return None
    _header, inline, body_lines, _end, _lines = parsed
    parts = []
    if inline:
        parts.append(inline)
    for raw in body_lines:
        parts.append(raw.rstrip("\r\n"))
    return "\n".join(parts)


_BARE_WAN_SHOT = re.compile(
    r"^[ \t]*分镜\s*(?P<num>\d+)\s*[:：](?P<tail>.*)$"
)


def _heading_match(line):
    raw = str(line or "")
    wan = WAN_SHOT_HEADING.match(raw.strip())
    if wan:
        return (
            int(wan.group("num")),
            "（%s-%s）" % (wan.group("start"), wan.group("end")),
            wan.group("tail") or "",
        )
    bare = _BARE_WAN_SHOT.match(raw.strip())
    if bare:
        return int(bare.group("num")), "", bare.group("tail") or ""
    match = _SHOT_HEADING_LINE.match(raw)
    if match:
        return int(match.group(1)), match.group(2) or "", match.group(2) or ""
    return None


def _shot_headings(block):
    body = _detailed_description_text(block)
    if body is None:
        return []
    found = []
    for line in body.splitlines():
        match = _heading_match(line)
        if match:
            found.append((match[0], match[1]))
    return found


_SUBJECT_TAG = re.compile(r"<Subject\s+\d+\b", re.I)


def _definition_lines(block):
    parsed = _subject_body(block)
    if parsed is None:
        return []
    _header, inline, body_lines, _end, _lines = parsed[:5]
    lines = []
    if inline:
        lines.append(inline)
    for raw in body_lines:
        stripped = raw.strip()
        if stripped:
            lines.append(stripped)
    return lines


def _subject_tag_missing(block):
    """True when subject_definitions has no ``<Subject N>``.

    The style-lock line alone does not count. An empty field does not either.
    """
    return _SUBJECT_TAG.search("\n".join(_definition_lines(block))) is None


def _soundscape_empty(block):
    parsed = _field_parts(block, "overall_soundscape")
    if parsed is None:
        return True
    _header, inline, body_lines, _end, _lines = parsed
    if str(inline or "").strip():
        return False
    return not any(raw.strip() for raw in body_lines)


def shot_skeleton_failures(text, state=None):
    """Fail a packed unit whose local shots disagree with the storyboard skeleton.

    The skeleton is known before packing. ``[Shot 1]`` has no timestamp.
    Each later heading is ``[Shot N] At MM:SS.mmm`` at the sum of the earlier
    shots in that unit only. Episode-wide numbers, a missing or extra
    ``[Shot N]``, a timestamp on the first shot, or any other cut time fails.
    A heading with no body fails too. ``subject_definitions`` that is only the
    style-lock line, and an empty ``overall_soundscape``, fail the same gate.
    This does not invent a cut. H2 and H7 still check each unit on their own;
    this gate does not weaken those rules.
    """
    skeleton = packing_shot_skeleton(state)
    if not skeleton:
        return []
    units = _style_units(text)
    errors = []
    if len(units) != len(skeleton):
        errors.append(
            "镜号锁：封装稿有 %s 段，已采纳的划分是 %s 段。单元按这一份切点走，"
            "要改刀就在切点行里改，别在正文里另起一段。"
            % (len(units), len(skeleton))
        )
    total = max(len(units), len(skeleton))
    mismatched = len(units) != len(skeleton)
    for index, shots in enumerate(skeleton):
        if index >= len(units):
            break
        block = units[index]
        label = _unit_label(block, index + 1, total)
        if mismatched:
            # `_unit_label` 会照抄稿子自己写的「封装单元 1/1」。段数本来就不对时，
            # 这个 1/1 读起来像在认可那个错误的总数——同一条报告里前一句刚说
            # 「封装稿有 1 段，已采纳的划分是 2 段」。所以段数不一致时改用权威编号，
            # 并把稿上写的原样附在后面，既不隐瞒也不背书。
            declared = _unit_label(block, index + 1, total)
            label = "%s %s/%s（稿上写的是 %s）" % (UNIT_NAME, index + 1, len(skeleton), declared)
        wan = is_wan_shaped(block)
        if not wan and _subject_tag_missing(block):
            errors.append(
                "镜号锁：%s 的 subject_definitions 没有 <Subject N>。"
                "只有画面风格锁定句不算主体。把这一段的主体定义写回去，不要只留锁定句。"
                % label
            )
        if not wan and _soundscape_empty(block):
            errors.append(
                "镜号锁：%s 的 overall_soundscape 是空的。写上这一段的环境声，不要留空。"
                % label
            )
        found = _shot_headings(block)
        expected_numbers = [shot["local"] for shot in shots]
        found_numbers = [number for number, _tail in found]
        if found_numbers != expected_numbers:
            shown = "、".join("分镜%s" % number for number in found_numbers) or "（没有分镜）"
            want = "、".join(shot["heading"] for shot in shots)
            errors.append(
                "镜号锁：%s 的镜号是 %s，必须按这个本地骨架写：%s。"
                # 尾句同 plan.py 那一处：裁决权已交给模型，「不要自己发明切点」是互斥指令。
                "不要沿用全集镜号，不要增删、合并或调换镜头。"
                "切点只在「单元N: 镜头 a-b」那一行里改，不要在正文里另起一段。"
                % (label, shown, want)
            )
            continue
        for shot, (_number, tail) in zip(shots, found):
            want = "（%s-%s）" % (
                format_cut_timecode(shot.get("start", 0.0)),
                format_cut_timecode(
                    shot.get("end", shot.get("start", 0.0) + float(shot.get("duration") or 0))
                ),
            )
            if want in (tail or "") or want in (shot.get("heading") or "") and (tail or "").startswith("（"):
                if want not in (tail or ""):
                    errors.append(
                        "镜号锁：%s 的分镜%s 起止秒必须是 %s。"
                        "不要自己改切点，也不要漏掉时间码。"
                        % (label, shot["local"], want)
                    )
                continue
            # Leftover H3 drafts still use At MM:SS.mmm after [Shot N].
            if not wan:
                if shot["local"] == 1:
                    if _EARLY_CLOCK.search(tail or ""):
                        errors.append(
                            "镜号锁：%s 的 [Shot 1] 不能带时间戳（写了 At 也不行，包括 At 00:00.000）。"
                            "首镜没有切点。" % label
                        )
                    continue
                match = _OFFICIAL_CUT.match(tail or "")
                got = match.group(1) if match else ""
                if got != shot["cut"]:
                    errors.append(
                        "镜号锁：%s 的 [Shot %s] 切点必须是 At %s，紧跟在镜号后面。"
                        "不要自己改切点，也不要漏掉时间码。"
                        % (label, shot["local"], shot["cut"])
                    )
                continue
            errors.append(
                "镜号锁：%s 的分镜%s 起止秒必须是 %s。"
                "不要自己改切点，也不要漏掉时间码。"
                % (label, shot["local"], want)
            )
        for number, prose in _shot_sections(block):
            if not str(prose or "").strip():
                errors.append(
                    "镜号锁：%s 的 [Shot %s] 没有正文。"
                    "把这一镜的画面和对白写在预计算的骨架下面，不要只留空标题。"
                    % (label, number)
                )
    return errors


def _strip_clock(tail, keep_comma):
    match = _CLOCK_PREFIX.match(tail or "")
    if not match:
        return tail or ""
    rest = tail[match.end():]
    if keep_comma and rest.strip() and re.search(r"[,，]", match.group(0)):
        if rest.startswith((" ", "\t")):
            return "," + rest
        return ", " + rest
    return rest.lstrip(" \t")


def _join_heading(heading, prose):
    if not str(prose or "").strip():
        return heading
    if prose[0].isspace() or prose[0] in ",，":
        return heading + prose
    return heading + " " + prose


def _heading_prose(tail, following):
    """Scene text under one heading. A cut time by itself is not a body."""
    rest = _strip_clock(tail or "", False).strip().lstrip(",，").strip()
    more = [line.strip() for line in following if str(line or "").strip()]
    return "\n".join(part for part in ([rest] if rest else []) + more if part).strip()


def _shot_sections(block):
    body = _detailed_description_text(block)
    if body is None:
        return []
    lines = body.splitlines()
    indexes = [index for index, line in enumerate(lines) if _heading_match(line)]
    sections = []
    for pos, index in enumerate(indexes):
        match = _heading_match(lines[index])
        end = indexes[pos + 1] if pos + 1 < len(indexes) else len(lines)
        prose = _heading_prose(match[2] if len(match) > 2 else match[1], lines[index + 1:end])
        sections.append((match[0], prose))
    return sections


def _rewrite_shot_lines(lines, shots):
    """Renumber the headings already present. Append any heading that is missing.

    Prose that followed a heading stays with that heading. Nothing new is
    written after a heading the model did not already fill. Extra headings
    past the skeleton are left for the gate to name. A blob with no headings
    stays a blob: it is not hung under ``[Shot 1]`` with empty later heads.
    """
    lines = list(lines)
    indexes = [index for index, line in enumerate(lines) if _heading_match(line)]
    paired = min(len(indexes), len(shots))
    for slot in range(paired):
        line_index = indexes[slot]
        match = _heading_match(lines[line_index])
        indent = re.match(r"[ \t]*", lines[line_index]).group(0)
        tail = match[2] if len(match) > 2 else match[1]
        prose = _strip_clock(tail or "", False)
        lines[line_index] = _join_heading(indent + shots[slot]["heading"], prose)
    if paired >= len(shots):
        return lines
    missing = [shot["heading"] for shot in shots[paired:]]
    if paired == 0:
        if not any(line.strip() for line in lines):
            return missing
        # One local shot can take the prose. A multi-shot blob must not be
        # hung under [Shot 1] with empty later headings appended.
        if len(shots) == 1:
            lines.insert(0, shots[0]["heading"])
            return lines
        return lines
    lines.extend(missing)
    return lines


def _replace_description(parsed, shots):
    header_at, inline, body_lines, body_end, lines = parsed
    content = []
    if inline:
        content.append(inline)
    for raw in body_lines:
        content.append(raw.rstrip("\r\n"))
    rewritten = _rewrite_shot_lines(content, shots)
    new_lines = ["分镜:\n"]
    for line in rewritten:
        new_lines.append(line + "\n")
    return "".join(lines[:header_at] + new_lines + lines[body_end:])


def _insert_description(block, shots):
    snippet = "\n".join(shot["heading"] for shot in shots)
    trailing = "\n" if str(block).endswith("\n") else ""
    placed = _insert_field(str(block).rstrip("\n"), "分镜", snippet)
    if trailing and not placed.endswith("\n"):
        placed += "\n"
    return placed


def _patch_unit_block(block, shots):
    if not shots:
        return block
    parsed = _field_parts(block, "分镜") or _field_parts(block, "detailed_description")
    if parsed is None:
        if "subject_definitions" not in block and "overall_soundscape" not in block:
            return block
        return _insert_description(block, shots)
    return _replace_description(parsed, shots)


def inject_shot_skeleton(text, skeleton):
    """Write the precomputed local headings back into each packed unit.

    Existing shot prose stays on the heading it already followed, in order.
    The first heading loses any timestamp. Later headings get the exact
    ``At MM:SS.mmm``. A missing heading is inserted with no new scene text
    when some headings are already there. A prose blob with no headings is
    left as-is, so the gate can ask the writer to fill the skeleton. An
    extra heading is left in place so the gate can name it. This runs
    after the model writes and again after a repair.
    """
    skeleton = [list(unit or []) for unit in (skeleton or [])]
    raw = str(text or "")
    if not skeleton or not any(skeleton):
        return raw
    heads = list(UNIT_HEAD_LINE.finditer(raw))
    if not heads:
        if len(skeleton) == 1 and (
            "subject_definitions" in raw or "detailed_description" in raw
            or "分镜:" in raw or "分镜：" in raw
        ):
            return _patch_unit_block(raw, skeleton[0])
        return raw
    if len(heads) != len(skeleton):
        return raw
    parts = [raw[: heads[0].start()]]
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
        parts.append(_patch_unit_block(raw[match.start():end], skeleton[index]))
    return "".join(parts)
