"""Feed/H3 duration and section formatting (moved from end/stage_runner.py, AR-03 batch 4).

Pure text helpers; end/stage_runner.py re-exports all names. Calls into
stage_runner state helpers (_read/_write_internal) resolve through the old
module namespace so patch("end.stage_runner.*") keeps working.
"""

import json
import math
import re
from pathlib import Path

from end.locks import clip_limit, pack_limit
# WS-3：单元窗只有一个出处——路线事实（``limits.unit_seconds`` × 派生层）。
# 本文件的秒数判据一律走 ``unit_window_for``，不再裸调 ``pack_limit()`` 拿默认包硬切。
from end.packing_gate import Failure, unit_window_for
from hint_contracts import HintContract, register
from end.product_names import (
    DRAFT_NAME,
    GATE_UNIT_HEAD,
    UNIT_HEAD_ANY,
    UNIT_HEAD_LINE,
    UNIT_RENUMBER,
    UNIT_TOKEN,
    has_unit_heading,
    mentions_unit,
    unit_heading,
)

_H3_SECTION_FIELDS = (
    "subject_definitions",
    "summary",
    "retention_analysis",
    "detailed_description",
    "overall_soundscape",
    "non_diegetic_music",
)
# Packing no longer writes these. They stay recognizable so a leftover block
# can be removed without pouring its body into the next section.
_H3_OMITTED_FIELDS = ("summary", "retention_analysis")
_H3_OMITTED_ALT = "|".join(_H3_SECTION_FIELDS)


def _h3_field_header(line):
    """A Ref2VA field line. Closing angle tags are marked ``close``."""
    text = str(line or "").strip()
    if not text:
        return None
    close = re.match(r"^</[ \t]*(%s)[ \t]*>[ \t]*$" % _H3_OMITTED_ALT, text)
    if close:
        return close.group(1), "close"
    wrap = re.match(
        r"^<[ \t]*(%s)[ \t]*>.*?</[ \t]*\1[ \t]*>[ \t]*$" % _H3_OMITTED_ALT,
        text,
    )
    if wrap:
        return wrap.group(1), "wrap"
    opened = re.match(r"^<[ \t]*(%s)[ \t]*>" % _H3_OMITTED_ALT, text)
    if opened:
        return opened.group(1), "open"
    bracket = re.match(r"^【[ \t]*(%s)[ \t]*】" % _H3_OMITTED_ALT, text)
    if bracket:
        return bracket.group(1), "head"
    colon = re.match(r"^(%s)[ \t]*[:：]" % _H3_OMITTED_ALT, text)
    if colon:
        return colon.group(1), "head"
    bare = re.match(r"^(%s)[ \t]*$" % _H3_OMITTED_ALT, text)
    if bare:
        return bare.group(1), "head"
    return None


_LOOSE_UNIT_HEAD = re.compile(r"^【[ \t]*%s[ \t]+\d+[ \t]*/[ \t]*\d+" % UNIT_TOKEN)


def strip_omitted_h3_sections(text):
    """Drop ``summary`` and ``retention_analysis`` blocks, including their bodies.

    The other four sections stay in place. A line that merely mentions those
    words is not a heading and is left alone. A unit heading ends a dropped
    block so the next unit is not swallowed.
    """
    raw = str(text or "")
    if not raw or not any(name in raw for name in _H3_OMITTED_FIELDS):
        return raw
    kept = []
    omitting = False
    for line in raw.splitlines(keepends=True):
        core = line[:-2] if line.endswith("\r\n") else line[:-1] if line.endswith(("\n", "\r")) else line
        header = _h3_field_header(core)
        if header:
            name, kind = header
            if kind == "close":
                if name in _H3_OMITTED_FIELDS or omitting:
                    omitting = False
                    continue
                kept.append(line)
                continue
            if name in _H3_OMITTED_FIELDS:
                omitting = kind != "wrap"
                continue
            omitting = False
            kept.append(line)
            continue
        if UNIT_HEAD_ANY.match(core) or _LOOSE_UNIT_HEAD.match(core.strip()):
            omitting = False
            kept.append(line)
            continue
        if omitting:
            continue
        kept.append(line)
    return "".join(kept)


_FEED_FENCE = re.compile(
    r"^```(?:json|text|markdown)?[ \t]*\r?\n(.*)\r?\n```[ \t]*$",
    re.S | re.I,
)
_LEADING_DURATION = re.compile(
    r"^(?:[ \t]*(?:duration|duration_seconds)[ \t]*[:=：][^\n]*\n)+",
    re.I,
)


def _strip_feed_fence(text):
    raw = str(text or "").strip()
    match = _FEED_FENCE.match(raw)
    if not match:
        return raw
    return match.group(1).strip()


def _jsonish_feed_text(value):
    """Drop a leading duration line or fence when a JSON object is the draft."""
    raw = _strip_feed_fence(str(value or "").strip().lstrip("\ufeff"))
    if not raw:
        return ""
    peeled = _strip_feed_fence(_LEADING_DURATION.sub("", raw, count=1).strip())
    if peeled[:1] in "{[":
        return peeled
    return raw


def _feed_payload(value):
    if isinstance(value, (dict, list)):
        return value
    text = _jsonish_feed_text(value)
    if not text or text[0] not in "{[":
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, (dict, list)):
        try:
            import ast

            data = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return None
    if isinstance(data, (dict, list)):
        return data
    return None


def _feed_segments(payload):
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    segments = payload.get("segments")
    if isinstance(segments, list) and segments:
        return [item for item in segments if isinstance(item, dict)]
    content = payload.get("content")
    if isinstance(content, dict) and any(content.get(field) for field in _H3_SECTION_FIELDS):
        return [payload]
    if any(payload.get(field) for field in _H3_SECTION_FIELDS):
        return [{"content": payload}]
    return []


_H3_AT = re.compile(r"(\[Shot\s+\d+\][^\n]{0,14}?(?:At|在)\s*)(\d{1,2}):(\d{2})\.(\d{3})")


def _feed_span(time_range):
    match = re.match(r"(\d+):(\d{2})\s*-\s*(\d+):(\d{2})", str(time_range or "").strip())
    if not match:
        return None, None
    start = int(match.group(1)) * 60 + int(match.group(2))
    end = int(match.group(3)) * 60 + int(match.group(4))
    if end <= start:
        return None, None
    return start, end - start


def _rebase_cuts(body, start):
    if not start:
        return body

    def local(match):
        seconds = int(match.group(2)) * 60 + int(match.group(3)) + int(match.group(4)) / 1000
        shifted = max(0, seconds - start)
        whole = int(shifted)
        millis = int(round((shifted - whole) * 1000))
        return "%s%02d:%02d.%03d" % (match.group(1), whole // 60, whole % 60, millis)

    return _H3_AT.sub(local, body)


_H3_FIELD_ALT = "|".join(_H3_SECTION_FIELDS)
_LOOSE_FIELD = re.compile(
    r"^(?:【\s*)?(%s)(?:\s*】)?\s*[:：]?\s*$" % _H3_FIELD_ALT
)
_H3_COLON_FIELD = re.compile(r"^[ \t]*(?:%s)[ \t]*[:：]" % _H3_FIELD_ALT)
_H3_BARE_FIELD = re.compile(r"^[ \t]*(%s)[ \t]*$" % _H3_FIELD_ALT)
_H3_BRACKET_FIELD = re.compile(
    r"^[ \t]*【[ \t]*(%s)[ \t]*】[ \t]*[:：]?[ \t]*(.*)$" % _H3_FIELD_ALT
)
_H3_ANGLE_WRAP = re.compile(
    r"^[ \t]*<\s*(%s)\s*>(.*?)</\s*\1\s*>[ \t]*$" % _H3_FIELD_ALT
)
_H3_ANGLE_OPEN = re.compile(r"^[ \t]*<\s*(%s)\s*>(.*)$" % _H3_FIELD_ALT)
_H3_ANGLE_CLOSE = re.compile(r"^[ \t]*</\s*(%s)\s*>[ \t]*$" % _H3_FIELD_ALT)
_SHOT_HEAD = re.compile(r"\[Shot\s+\d+\]")
_SHOT_CLOCK = re.compile(
    r"\[Shot\s+(\d+)\][^\n]{0,40}?(?:At|在)\s*(\d{1,2}):(\d{2})\.(\d{3})"
)
_SHOT1_CLOCK = re.compile(
    r"(\[Shot\s*1\])[^\n]{0,40}?(?:At|在)\s*\d{1,2}:\d{2}\.\d{3}\s*,?\s*"
)
_SHOT_RANGE = re.compile(
    r"^(\[Shot\s+(\d+)\])\s*\[(\d{1,2}:\d{2}\.\d{3})\s*[-–—]\s*(\d{1,2}:\d{2}\.\d{3})\]\s*",
    re.M,
)
_LEADING_SHOT_CLOCK = re.compile(
    r"(?m)^([ \t]*)(?:At|在)\s+(\d{1,2}:\d{2}\.\d{3})\s+(\[Shot\s+(\d+)\])[ \t]*"
)
_UNIT_HEAD_LINE = UNIT_HEAD_LINE
_DURATION_LINE = re.compile(r"(?m)^(?:duration|duration_seconds)\s*[:=]")


def _format_clock(seconds):
    whole = max(0, int(seconds))
    millis = int(round((float(seconds) - int(seconds)) * 1000))
    if millis >= 1000:
        whole += 1
        millis -= 1000
    if millis < 0:
        millis = 0
    return "%02d:%02d.%03d" % (whole // 60, whole % 60, millis)


_LEADING_CLOCK = re.compile(
    r"^(\[Shot\s+\d+\])(?:[^\n]{0,40}?(?:At|在)\s*\d{1,2}:\d{2}\.\d{3}\s*,?\s*)?"
)
_CUT_LEAD = re.compile(
    r"^(?:the camera cuts to|the shot cuts to|the shot transitions to|the shot changes to|the shot switches to)\s+",
    re.I,
)
_FEED_TAIL = re.compile(r"(?m)^(---\s*|《素材接线单》)")


def _restamp_shot(chunk, number, seconds, first):
    chunk = str(chunk or "").strip()
    match = _LEADING_CLOCK.match(chunk)
    rest = chunk[match.end():].strip() if match else chunk
    head = "[Shot %d]" % number
    if first:
        rest = _CUT_LEAD.sub("", rest)
        return ("%s %s" % (head, rest)).strip()
    return "%s At %s, %s" % (head, _format_clock(seconds), rest)


def _detail_span(lines):
    start = None
    for index, line in enumerate(lines):
        match = _LOOSE_FIELD.match(line.strip())
        if match and match.group(1) == "detailed_description":
            start = index
            break
    if start is None:
        return None, None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _LOOSE_FIELD.match(lines[index].strip()):
            end = index
            break
    return start, end


def _cut_moment(seconds):
    if seconds is None:
        return None
    return float(seconds)


def _expand_overlong_unit(block, limit=None, locks=None, report=None):
    """WS-3 起**只报不切**：返回原单元，越界镜头以结构化失败交回写稿模型。

    旧形态在这里物理拆刀——把越界镜头挪进新单元、用 ``_restamp_shot`` 重写它们的 ``At``
    时间码、再 ``_renumber_feed_heads`` 改标题，于是模型和机检看到的是被悄悄改过的稿
    （``docs/p2-packing-migration.md`` §3-S2）。切点由写稿模型裁定之后，程序无权挪段。

    ``report`` 给一个 list 就能收走 ``extensibility.Failure``（红在哪一刀、实测多少秒）。
    不传也只是**不切**，绝不会回头自己改稿。
    """
    if limit is None:
        cap = float(unit_window_for(locks=locks).get("unit_max") or pack_limit(locks=locks))
    else:
        cap = float(limit)
    lines = str(block or "").splitlines()
    start, end = _detail_span(lines)
    if start is None:
        return [str(block or "").strip()]
    offenders = [
        (number, seconds)
        for number, seconds, _chunk in _shot_pieces("\n".join(lines[start + 1:end]))
        if seconds is not None and seconds > cap + 0.001
    ]
    if offenders and report is not None:
        head = _UNIT_HEAD_LINE.search(str(block or ""))
        label = head.group(0).strip("# \t") if head else DRAFT_NAME
        number, seconds = offenders[0]
        report.append(Failure(
            "feed",
            "EXT-PACK-01",
            "%s 的第 %d 镜切点在 %ss，超过本路线单段上限 %ss（共 %d 镜越界）——程序不再替你拆单元" % (
                label, number, format_seconds(seconds), format_seconds(cap), len(offenders)),
            scope=label,
            fix_hint="从镜头 %d 起另写一个封装单元：单元号顺延、该单元时间码从 00:00.000 重排，"
                     "并为这一刀声明接续手段（①②③④ 之一）" % number,
        ))
    return [str(block or "").strip()]


def _peel_feed_tail(block):
    match = _FEED_TAIL.search(str(block or ""))
    if not match:
        return str(block or ""), ""
    return block[:match.start()].rstrip(), block[match.start():].strip()


def _renumber_feed_heads(text):
    matches = list(_UNIT_HEAD_LINE.finditer(text))
    if not matches:
        return text
    total = len(matches)
    out = text
    for number, match in reversed(list(enumerate(matches, 1))):
        line = match.group(0)
        replaced = UNIT_RENUMBER.sub(
            lambda found, index=number, count=total: "%s%s/%s" % (found.group(1), index, count),
            line,
            count=1,
        )
        out = out[:match.start()] + replaced + out[match.end():]
    return out


def _unit_over_cap(text, limit=None, locks=None):
    """这一段的切点是否越过**本路线**的单段上限（只判，不写）。"""
    if limit is None:
        cap = float(unit_window_for(locks=locks).get("unit_max") or pack_limit(locks=locks))
    else:
        cap = float(limit)
    heads = list(_UNIT_HEAD_LINE.finditer(text))
    spans = [text] if not heads else []
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(text)
        spans.append(text[match.start():end])
    for block in spans:
        for _number, seconds in (
            (int(match.group(1)), int(match.group(2)) * 60 + int(match.group(3)) + int(match.group(4)) / 1000)
            for match in _SHOT_CLOCK.finditer(block)
        ):
            if seconds > cap + 0.001:
                return True
    return False


def _report_declared_over_cap(text, locks=None, report=None):
    """声明时长越上限 → 结构化失败。**只报，不改一个字的文本**。

    两类根因分开落，封装层才知道该不该重试自己：

    * 单元里只装了一个镜头 → **单镜超上限**，``owner=storyboard``。那一刀在封装层无处可下，
      返修对象是分镜（L4 escalate 的数据来源），所以这条**不写封装单元号**，别把封装返修循环点起来；
    * 单元里装了多个镜头 → 划分问题，``owner=feed``，模型把这一刀收早一点就能修。

    只判 ``duration:`` 这一路：切点越过上限（时间码那种）由 ``_expand_overlong_unit`` 负责，
    同一个单元不重复记两条同 owner 的条目。
    """
    if report is None:
        return
    cap = float(unit_window_for(locks=locks).get("unit_max") or pack_limit(locks=locks))
    if cap <= 0:
        return
    known = [str(getattr(failure, "scope", "") or "") for failure in report]
    for block in _feed_units(text):
        seconds = _unit_declared_seconds(block)
        if seconds is None or seconds <= cap + 0.001:
            continue
        head = _UNIT_HEAD_LINE.search(block)
        label = head.group(0).lstrip("#").strip() if head else DRAFT_NAME
        if any(label in item for item in known):
            continue                                   # 切点那条已经报过这一单元
        shots = len(_SHOT_HEAD.findall(block))
        if shots <= 1:
            mark = _SHOT_HEAD.search(block)
            digits = re.search(r"\d+", mark.group(0)) if mark else None
            where = ("镜头 %s" % digits.group(0)) if digits else "本单元唯一镜头"
            report.append(Failure(
                "storyboard",
                "EXT-PACK-01",
                "%s 只装了 %s 却声明 %ss，超过本路线单段上限 %ss——单镜超上限，封装层这一刀无处可下" % (
                    label, where, format_seconds(seconds), format_seconds(cap)),
                scope=where,
                fix_hint="回分镜把 %s 拆成两段以上（每段 ≤ %ss）并打 action_continuous 让下一段承接；"
                         "禁止压成 %ss，程序也不替你压" % (where, format_seconds(cap), format_seconds(cap)),
            ))
            continue
        report.append(Failure(
            "feed",
            "EXT-PACK-01",
            "%s 声明 %ss，超过本路线单段上限 %ss（共 %d 镜）——程序不再替你压时长" % (
                label, format_seconds(seconds), format_seconds(cap), shots),
            scope=label,
            fix_hint="把这一单元的最后一刀收早一点（每单元 ≤ %ss），多出的镜头并入下一个封装单元"
                     % format_seconds(cap),
        ))


def _settle_ready_units(raw, locks=None, report=None):
    """掉 Shot 1 时钟 + 把越界单元记进 ``report``。**不拆单元**（WS-3）。

    拆刀曾是本文件最大的静默降级：门内把越界镜头挪进新单元、重写时间码、改标题再落盘
    （``end/gates.py`` 的 ``_prepare_h3_feed`` 走的就是这条路）。现在越界只出结构化失败，
    由返修回路 ``compose_repair_brief`` 接管；单元号自相矛盾仍按标题行数归一（那是格式，不是划分）。

    P2/A1：``report`` 给了就多跑一遍**声明时长**的越界判定（``_report_declared_over_cap``）——
    单镜超上限那种没有越界切点，只看时间码永远看不见它。
    """
    stripped = _SHOT1_CLOCK.sub(r"\1 ", str(raw or ""))
    out = stripped
    if _unit_over_cap(stripped, locks=locks):
        heads = list(_UNIT_HEAD_LINE.finditer(stripped))
        if heads:
            for index, match in enumerate(heads):
                stop = heads[index + 1].start() if index + 1 < len(heads) else len(stripped)
                block = stripped[match.start():stop]
                if _unit_over_cap(block, limit=None, locks=locks):
                    _expand_overlong_unit(block, locks=locks, report=report)
            out = _renumber_feed_heads(stripped)
        else:
            _expand_overlong_unit(stripped, locks=locks, report=report)
    # 切点那条先落，声明那条只补切点看不见的（单镜单元 / 尾镜跨过上限却没写越界切点）。
    _report_declared_over_cap(stripped, locks=locks, report=report)
    return out


def _declared_h3_duration(seconds):
    """Integer seconds H3 writes on ``duration``.

    Four seconds is the shortest render. A span over the clip limit stays
    over the limit. Callers split that unit. They do not clamp it.
    """
    whole = int(math.ceil(float(seconds) - 1e-9))
    if whole < 4:
        return 4
    return whole


def _last_cut_seconds(block):
    clocks = list(_SHOT_CLOCK.finditer(block))
    if not clocks:
        return None
    last = clocks[-1]
    return int(last.group(2)) * 60 + int(last.group(3)) + int(last.group(4)) / 1000.0


def _unit_without_tail(block):
    match = _FEED_TAIL.search(str(block or ""))
    if not match:
        return str(block or ""), ""
    return block[: match.start()], block[match.start() :]


def _fill_duration_block(block, last_shot_seconds=0):
    """Declare the unit span. The last cut is only the start of the last shot.

    ``last_shot_seconds`` is that shot's length. Leaving it at 0 keeps a unit
    that already ends on the last cut. Adding it stops the declaration from
    dropping the last shot. An existing duration line is left alone so a short
    declaration stays visible to the hard gate.
    """
    body, tail = _unit_without_tail(block)
    if _DURATION_LINE.search(body):
        return block
    seconds = _last_cut_seconds(body)
    extra = float(last_shot_seconds or 0)
    if seconds is None:
        if extra <= 0:
            return block
        seconds = 0
    shown = _declared_h3_duration(float(seconds) + extra)
    unit = _UNIT_HEAD_LINE.search(body)
    line = "duration: %s" % shown
    if unit:
        filled = body[: unit.end()] + "\n" + line + body[unit.end() :]
    elif body.startswith("\n"):
        filled = line + body
    else:
        filled = line + "\n" + body
    return filled + tail


def _fill_missing_h3_duration(text, shot_durations=None):
    raw = str(text or "")
    durations = [float(item) for item in (shot_durations or [])]
    heads = list(_UNIT_HEAD_LINE.finditer(raw))
    if not heads:
        last = durations[-1] if len(durations) == 1 else 0
        return _fill_duration_block(raw, last_shot_seconds=last)
    parts = [raw[: heads[0].start()]]
    cursor = 0
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
        block = raw[match.start() : end]
        count = len(_SHOT_HEAD.findall(block))
        last = 0
        if durations and count:
            chunk = durations[cursor : cursor + count]
            cursor += len(chunk)
            if chunk:
                last = chunk[-1]
        parts.append(_fill_duration_block(block, last_shot_seconds=last))
    return "".join(parts)


def format_seconds(value):
    number = float(value)
    if abs(number - round(number)) < 1e-6:
        return str(int(round(number)))
    text = ("%.1f" % number).rstrip("0").rstrip(".")
    return text or "0"


def group_shot_durations(
    durations,
    limit=None,
    locks=None,
    minimum=4,
    target_min=8,
    target_max=None,
    merge_limit=None,
):
    """Pack consecutive shot lengths into render units.

    Aim to fill toward ``target_max`` (30 seconds on Wan 3.0). A span over
    30 seconds is split rather than packed together; later units are
    stitched with first_frame. The hard render cap is ``limit`` (also 30
    on Wan 3.0). A unit never stays in range by shortening a shot. A shot
    longer than ``limit`` stays in its own unit at its real length so the
    caller can split the shot instead of clamping. A leftover shorter than
    ``minimum`` is kept only when no legal merge exists. D-lock marks are
    not available yet, so they do not split a unit.
    """
    if limit is None:
        limit = clip_limit(locks=locks)
    if target_max is None:
        target_max = pack_limit(locks=locks)
    if merge_limit is None:
        merge_limit = target_max
    shots = []
    for raw in durations or []:
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            shots.append(seconds)
    return _pack_shot_durations(shots, limit, minimum, target_max, merge_limit)


def _pack_shot_durations(shots, limit, minimum, target_max, merge_limit=None):
    """L3 应急兜底的代价函数（``packing_gate.decide_packing`` 只在返修用满后调它）。

    默认划分路径不再走这里：裁决权在写稿模型（``packing.decider="model"``）。
    旧签名里的 ``target_min`` 是死参数——它传进 ``cost`` 却从未被读，已删（WS-3）；
    ``group_shot_durations`` 的公开签名保持不动（``target_min`` 仍在，兼容旧调用点）。
    """
    if merge_limit is None:
        merge_limit = limit
    count = len(shots)
    if not count:
        return []
    prefix = [0.0]
    for seconds in shots:
        prefix.append(prefix[-1] + seconds)

    def span(start, end):
        return prefix[end] - prefix[start]

    def cost(start, end):
        if start >= end:
            return None
        total = span(start, end)
        if end - start == 1:
            if total > limit + 1e-6:
                return 0.0
        elif total > merge_limit + 1e-6:
            return None
        if total + 1e-6 < minimum:
            return 1000.0 + (minimum - total)
        if total > target_max + 1e-6:
            return (total - target_max) ** 2
        # Prefer filling up to the pack target (30s on Wan 3.0).
        return (target_max - total) ** 2

    infinite = 10 ** 18
    best = [(0.0, -1)] + [(infinite, -1)] * count
    for end in range(1, count + 1):
        for start in range(end):
            penalty = cost(start, end)
            if penalty is None:
                continue
            total = best[start][0] + penalty
            if total < best[end][0] - 1e-9:
                best[end] = (total, start)
    groups = []
    end = count
    while end > 0:
        start = best[end][1]
        if start < 0:
            groups.append(shots[:end])
            break
        groups.append(shots[start:end])
        end = start
    groups.reverse()
    return groups


def storyboard_duration_list(text):
    found = []
    for line in str(text or "").splitlines():
        match = re.match(r"^时长\s*[:：]\s*(\d+(?:\.\d+)?)", line.strip())
        if match:
            found.append(float(match.group(1)))
    return found


def storyboard_spoken_lines(text):
    found = []
    for line in str(text or "").splitlines():
        match = re.match(r"^(?:对白|旁白)\s*[:：]\s*(.+)$", line.strip())
        if not match:
            continue
        spoken = match.group(1).strip()
        # 「无」是空标记（无对白/旁白），不是要保留的台词，不参与压缩机检。
        if spoken and spoken not in ("无", "无。", "无台词", "无对白"):
            found.append(spoken)
    return found


_SPOKEN_SPEAKER = re.compile(r"^[^：:]{1,30}(?:[（(][^）)]*[）)])?\s*[:：]\s*(.*)$", re.S)


def _spoken_utterance(spoken):
    """The spoken content without its speaker label/quotes.

    分镜「对白：女生：不能再凑合了。」与封装「女生说："不能再凑合了。"」是同一句
    台词的不同说话人格式。按本体匹配，避免格式差异被误判为「对白被压缩」。
    """
    text = str(spoken or "").strip().replace('\\"', '"')
    match = _SPOKEN_SPEAKER.match(text)
    body = match.group(1).strip() if match else text
    return body.strip("\"“”' ").strip()


def _feed_units(text):
    raw = str(text or "")
    heads = list(_UNIT_HEAD_LINE.finditer(raw))
    if not heads:
        return [raw] if raw.strip() else []
    units = []
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
        units.append(raw[match.start() : end])
    return units


def _unit_declared_seconds(block):
    match = re.search(r"(?m)^(?:duration|duration_seconds)\s*[:=]\s*(\d+(?:\.\d+)?)", str(block or ""))
    if match:
        return float(match.group(1))
    return None


def feed_duration_failures(feed, storyboard="", shots=None, limit=None, locks=None):
    """Hard failures when a packed feed is shorter than the storyboard.

    Merging shots into one unit is allowed. The sum of declared unit
    durations must not fall below the storyboard total, spoken lines must
    remain, and a storyboard span over the pack target (30s on Wan 3.0)
    must be split rather than clamped; later units are stitched with
    first_frame. A feed that has not declared a duration yet is not failed here.
    The format checker still owns missing-field warnings.
    """
    if limit is None:
        limit = pack_limit(locks=locks)
    durations = []
    for shot in shots or []:
        if isinstance(shot, dict) and shot.get("duration") not in (None, ""):
            try:
                durations.append(float(shot.get("duration")))
            except (TypeError, ValueError):
                continue
    if not durations:
        durations = storyboard_duration_list(storyboard)
    declared = []
    if _UNIT_HEAD_LINE.search(str(feed or "")):
        for block in _feed_units(feed):
            seconds = _unit_declared_seconds(block)
            if seconds is not None:
                declared.append(seconds)
    errors = []
    board_total = sum(durations)
    feed_total = sum(declared)
    if durations and declared and feed_total + 0.05 < board_total:
        groups = group_shot_durations(durations, limit, locks=locks)
        rendered = "；".join(
            "%s=%s" % (
                "+".join(format_seconds(item) for item in group),
                format_seconds(sum(group)),
            )
            for group in groups
        )
        errors.append(
            "时长被压缩：分镜合计 %ss，封装声明 %ss（%s）。"
            "可以合并镜头，但总时长不得短于分镜，情节和对白不得压缩。"
            "单段故事板跨度超过 %ss 必须拆成下一单元，禁止钳到 %ss。"
            "应按这些单元写回时长：%s。"
            % (
                format_seconds(board_total),
                format_seconds(feed_total),
                "+".join(format_seconds(item) for item in declared),
                format_seconds(limit),
                format_seconds(limit),
                rendered,
            )
        )
    for seconds in durations:
        if seconds > limit + 0.05:
            errors.append(
                "单镜 %ss 超过 %ss，不能钳成 %ss，必须把这一镜拆开。"
                % (format_seconds(seconds), format_seconds(limit), format_seconds(limit))
            )
    if _UNIT_HEAD_LINE.search(str(feed or "")):
        feed_norm = str(feed or "").replace('\\"', '"')
        for spoken in storyboard_spoken_lines(storyboard):
            if spoken in feed_norm:
                continue
            # 说话人格式差异（女生：X vs 女生说："X"）不算压缩；按台词本体匹配。
            utterance = _spoken_utterance(spoken)
            if utterance and utterance in feed_norm:
                continue
            errors.append("对白被压缩：%s缺少「%s」。不要为了压时长删对白或旁白。" % (DRAFT_NAME, spoken))
    return errors


def _flip_leading_shot_clocks(text):
    """Move ``At MM:SS.mmm [Shot N]`` so the shot tag comes first.

    Shot 1 drops the clock. Later shots become ``[Shot N] At MM:SS.mmm,``.
    """
    def repl(match):
        indent, clock, head, number = match.group(1), match.group(2), match.group(3), int(match.group(4))
        if number == 1:
            return indent + head + " "
        return "%s%s At %s, " % (indent, head, clock)

    return _LEADING_SHOT_CLOCK.sub(repl, str(text or ""))


def normalize_h3_shot_cuts(text, locks=None, report=None):
    """Turn ``[Shot N] [start-end]`` ranges into H2 ``At MM:SS.mmm`` cuts.

    Shot 1 drops the clock. Later shots keep the range start as the cut point.
    WS-3：越界单元**不再被拆开**——那是写稿模型的职权。传 ``report=[]`` 就拿得到
    结构化失败（哪一刀、实测多少秒），交给返修回路；``locks`` 决定单段上限取哪条路线。
    """
    raw = str(text or "")
    if "[Shot" not in raw:
        return raw
    raw = _flip_leading_shot_clocks(raw)
    if _SHOT_RANGE.search(raw):
        heads = list(_UNIT_HEAD_LINE.finditer(raw))
        if len(heads) <= 1:
            prefix = raw[: heads[0].start()] if heads else ""
            body = raw[heads[0].start():] if heads else raw
            raw = prefix + _normalize_h3_shot_cuts_block(body)
        else:
            parts = []
            if heads[0].start() > 0:
                parts.append(raw[:heads[0].start()])
            for index, match in enumerate(heads):
                end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
                parts.append(_normalize_h3_shot_cuts_block(raw[match.start():end]))
            raw = "".join(parts)
    settled = _fill_missing_h3_duration(_settle_ready_units(raw, locks=locks, report=report))
    return settled


def _normalize_h3_shot_cuts_block(text):
    def repl(match):
        head, number, start = match.group(1), int(match.group(2)), match.group(3)
        if number == 1:
            return head + " "
        return "%s At %s, " % (head, start)

    out = _SHOT_RANGE.sub(repl, str(text or ""))
    return _SHOT1_CLOCK.sub(r"\1 ", out)


def _loose_h3_sections(text):
    sections = {}
    current = None
    buf = []

    def flush():
        if current:
            sections[current] = "\n".join(buf).strip()

    for line in str(text or "").splitlines():
        match = _LOOSE_FIELD.match(line.strip())
        if match:
            flush()
            current = match.group(1)
            buf = []
        elif current:
            buf.append(line)
    flush()
    return sections


def _shot_pieces(body):
    marks = list(_SHOT_HEAD.finditer(body))
    if not marks:
        return []
    pieces = []
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(body)
        chunk = body[mark.start():end].strip()
        clock = _SHOT_CLOCK.match(chunk)
        if clock:
            seconds = int(clock.group(2)) * 60 + int(clock.group(3)) + int(clock.group(4)) / 1000
            number = int(clock.group(1))
        else:
            number = int(re.match(r"\[Shot\s+(\d+)\]", chunk).group(1))
            seconds = None
        pieces.append((number, seconds, chunk))
    return pieces


def _shot_groups(pieces, locks=None):
    """裸 H3 散文的贪心分段（``_normalize_loose_h3`` 用）。上限取**本路线**的单元窗。"""
    cap = float(unit_window_for(locks=locks).get("unit_max") or pack_limit(locks=locks))
    groups = []
    current = []
    origin = 0
    last = 0
    for number, seconds, chunk in pieces:
        if seconds is None:
            seconds = last
        last = seconds
        if current and seconds >= origin + cap:
            groups.append((origin, current))
            origin = int(seconds // cap) * cap
            current = [(number, seconds, chunk)]
        else:
            if not current:
                origin = int(seconds // cap) * cap
            current.append((number, seconds, chunk))
    if current:
        groups.append((origin, current))
    return groups


_UNIT_HEAD = GATE_UNIT_HEAD
_TAIL_MARK = re.compile(r"^(?:---\s*|强制禁止项)")


def _order_h3_block(block):
    """Move the six H3 sections into checker order. Leave an already-correct block untouched."""
    lines = block.splitlines()
    if not lines:
        return block
    preamble = []
    fields = {}
    order = []
    current = None
    buf = []
    tail = []
    closed = False

    def flush():
        nonlocal current, buf
        if current:
            fields[current] = buf
        current = None
        buf = []

    for line in lines[1:]:
        match = None if closed else _LOOSE_FIELD.match(line.strip())
        if match:
            flush()
            current = match.group(1)
            if current not in order:
                order.append(current)
            buf = []
            continue
        if current and _TAIL_MARK.match(line.strip()):
            flush()
            closed = True
            tail.append(line)
            continue
        if closed or (not current and fields):
            tail.append(line)
        elif current:
            buf.append(line)
        else:
            preamble.append(line)
    flush()
    wanted = [field for field in _H3_SECTION_FIELDS if field in fields]
    if not fields or order == wanted:
        return block
    out = [lines[0], *preamble]
    for field in wanted:
        body = "\n".join(fields[field]).strip("\n")
        out.append("%s:" % field)
        if body:
            out.append(body)
    while tail and not tail[0].strip():
        tail.pop(0)
    if tail:
        if out and out[-1].strip():
            out.append("")
        out.extend(tail)
    text = "\n".join(out)
    if block.endswith("\n"):
        text += "\n"
    return text


def _reorder_ready_h3(raw):
    """Reorder each finished H3 unit. The checker rejects sound sections placed before detailed_description."""
    matches = list(_UNIT_HEAD.finditer(raw))
    if not matches:
        return raw
    pieces = [raw[:matches[0].start()]]
    before = []
    after = []
    changed = False
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
        block = raw[match.start():end]
        ordered = _order_h3_block(block)
        pieces.append(ordered)
        before.append(_h3_names(block))
        after.append(_h3_names(ordered))
        changed = changed or ordered != block
    if not changed:
        return raw
    return "".join(pieces)


def _h3_names(block):
    names = []
    for line in block.splitlines():
        match = _LOOSE_FIELD.match(line.strip())
        if match and match.group(1) not in names:
            names.append(match.group(1))
    return names


def _line_ending(line):
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    if line.endswith("\r"):
        return line[:-1], "\r"
    return line, ""


def _field_lines(name, body):
    """A body that is only a section name stays on the colon line so the next pass leaves it."""
    body = str(body or "").strip()
    if not body:
        return ["%s:" % name]
    if _H3_BARE_FIELD.match(body):
        return ["%s: %s" % (name, body)]
    return ["%s:" % name, body]


def _coerce_h3_field_line(core):
    """Turn one header line into ``field:``. A line that already uses a colon stays as written."""
    if _H3_COLON_FIELD.match(core):
        return [core]
    wrapped = _H3_ANGLE_WRAP.match(core)
    if wrapped:
        return _field_lines(wrapped.group(1), wrapped.group(2))
    opened = _H3_ANGLE_OPEN.match(core)
    if opened:
        name = opened.group(1)
        body = re.sub(r"</\s*%s\s*>" % re.escape(name), "", opened.group(2))
        return _field_lines(name, body)
    if _H3_ANGLE_CLOSE.match(core):
        return []
    bracket = _H3_BRACKET_FIELD.match(core)
    if bracket:
        return _field_lines(bracket.group(1), bracket.group(2))
    bare = _H3_BARE_FIELD.match(core)
    if bare:
        return ["%s:" % bare.group(1)]
    return [core]


def _coerce_h3_field_block(block):
    pieces = []
    for line in str(block or "").splitlines(keepends=True):
        core, ending = _line_ending(line)
        rewritten = _coerce_h3_field_line(core)
        if not rewritten:
            continue
        if len(rewritten) == 1:
            pieces.append(rewritten[0] + ending)
        else:
            pieces.append("\n".join(rewritten) + ending)
    return "".join(pieces)


def _coerce_h3_field_heads(text):
    """Per feed unit, make section names line-start ``field:`` before the ready shortcut."""
    raw = str(text or "")
    heads = list(_UNIT_HEAD_LINE.finditer(raw))
    if not heads:
        return _coerce_h3_field_block(raw)
    parts = [_coerce_h3_field_block(raw[: heads[0].start()])]
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
        parts.append(_coerce_h3_field_block(raw[match.start() : end]))
    return "".join(parts)


def _normalize_loose_h3(text, locks=None):
    """Turn bare H3 field names into line-oriented sections the checker can see."""
    raw = _coerce_h3_field_heads(str(text or ""))
    ready = bool(re.search(r"(?m)^subject_definitions\s*[:：]", raw)) and has_unit_heading(raw)
    sections = {} if ready else _loose_h3_sections(raw)
    bare = len(re.findall(
        r"(?m)^(?:%s)\s*$" % "|".join(_H3_SECTION_FIELDS),
        raw,
    ))
    if ready:
        return normalize_h3_shot_cuts(_reorder_ready_h3(raw), locks=locks)
    if "subject_definitions" not in sections or "detailed_description" not in sections:
        return normalize_h3_shot_cuts(raw, locks=locks)
    pieces = _shot_pieces(sections.get("detailed_description") or "")
    groups = _shot_groups(pieces, locks=locks) or [(0, [])]
    total = len(groups)
    blocks = []
    for index, (origin, shots) in enumerate(groups, 1):
        lines = [unit_heading(index, total, index)]
        last = origin
        shot_text = []
        for number, seconds, chunk in shots:
            last = max(last, seconds)
            chunk = _rebase_cuts(chunk, origin)
            if number == 1:
                chunk = _SHOT1_CLOCK.sub(r"\1 ", chunk)
            shot_text.append(chunk)
        span = int(round(last - origin)) or 4
        if span < 4:
            span = 4
        lines.append("duration: %s" % span)
        for field in _H3_SECTION_FIELDS:
            if field == "detailed_description":
                body = "\n\n".join(shot_text).strip()
            else:
                body = sections.get(field) or ""
            if not body:
                continue
            lines.append("%s:" % field)
            lines.append(body)
        blocks.append("\n".join(lines))
    return normalize_h3_shot_cuts("\n\n".join(blocks).strip(), locks=locks)


def _looks_like_feed_text(text):
    raw = str(text or "")
    return (
        "subject_definitions" in raw
        or mentions_unit(raw)
        or "【时间轴分镜】" in raw
    )


_NESTED_FEED_KEYS = ("feed", "text", "markdown", "body", "content")


def _nested_feed_markdown(value, depth=0):
    """Markdown trapped under a JSON ``feed`` string. Empty when this is not that shell.

    Structured ``segments`` stay on the segment renderer. A clean headed draft
    does not start with ``{``, so it is left untouched.
    """
    if depth > 4 or value in (None, ""):
        return ""
    payload = value if isinstance(value, (dict, list)) else _feed_payload(value)
    if isinstance(payload, dict):
        if _feed_segments(payload):
            return ""
        for key in _NESTED_FEED_KEYS:
            if key not in payload:
                continue
            inner = payload.get(key)
            if isinstance(inner, (dict, list)):
                found = _nested_feed_markdown(inner, depth + 1)
                if found:
                    return found
                continue
            if not isinstance(inner, str) or not inner.strip():
                continue
            found = _nested_feed_markdown(inner, depth + 1)
            if found:
                return found
            if _looks_like_feed_text(inner):
                return inner
        return ""
    if isinstance(value, str) and depth and _looks_like_feed_text(value):
        return value
    return ""


def _pregate_feed(folder, pipeline):
    """Heal a nested feed shell before a model call.

    Return ``(result, healed)``. ``healed`` is true only when line-start units
    were recovered and the report is not asking for some other fix, so the
    caller must not spend an AI repair attempt.
    """
    from end import stage_runner
    from end.prompt_gate import delivery_units
    from end.repair_rules.feed_unit_headers import feed_has_unit_head, recover_feed_units

    stored = stage_runner._read(Path(folder) / "_内部_" / "feed.md")
    recovered = recover_feed_units(stored)
    gained = (
        bool(recovered.strip())
        and recovered.strip() != stored.strip()
        and bool(delivery_units(recovered))
        and not feed_has_unit_head(stored)
    )
    if not gained:
        return None, False
    report = str((pipeline or {}).get("repair") or (pipeline or {}).get("report") or "")
    if "FAIL" in report:
        stage_runner._write_internal(folder, "feed.md", recovered)
        return None, False
    return {"feed": recovered}, True


def feed_from_result(result):
    """The feed draft, even when the merge put the six sections in text."""
    from end.repair_rules.feed_unit_headers import recover_feed_units

    result = result if isinstance(result, dict) else {}
    rendered = recover_feed_units(result.get("feed") or "")
    if _looks_like_feed_text(rendered) or rendered.strip():
        if rendered.strip():
            return rendered
    candidates = [result.get("text"), result.get("internal")]
    for item in result.get("partials") or []:
        if isinstance(item, dict):
            candidates.append(item.get("text"))
    for candidate in candidates:
        rendered_alt = recover_feed_units(candidate or "")
        if _looks_like_feed_text(rendered_alt):
            return rendered_alt
    return rendered


def render_feed_text(value, locks=None):
    """Write an H3 segment object as one six-section block per segment.

    A ``duration:`` line wrapped around ``{"feed": "<markdown>"}`` is unwrapped
    first, so unit heads land at line start. The gate still requires those heads.
    ``locks`` 只决定一处：**单元上限取哪条路线**（旧写法裸调 ``pack_limit()`` = 默认包）。
    """
    payload = _feed_payload(value)
    segments = _feed_segments(payload) if payload is not None else []
    if not segments and isinstance(payload, dict):
        for key in _NESTED_FEED_KEYS:
            nested = payload.get(key)
            if isinstance(nested, (dict, list)):
                segments = _feed_segments(nested)
                if segments:
                    break
    if not segments:
        inner = _nested_feed_markdown(value)
        if inner:
            return _normalize_loose_h3(inner, locks=locks)
        return _normalize_loose_h3(str(value or ""), locks=locks)
    total = len(segments)
    blocks = []
    for index, segment in enumerate(segments, 1):
        content = segment.get("content")
        if not isinstance(content, dict):
            content = segment
        lines = [unit_heading(index, total, index)]
        start, span = _feed_span(segment.get("time_range") or "")
        if span:
            shown = int(span) if span == int(span) else span
            lines.append("duration: %s" % shown)
        for field in _H3_SECTION_FIELDS:
            body = str(content.get(field) or "").strip()
            if field == "detailed_description" and start:
                body = _rebase_cuts(body, start)
            if not body:
                continue
            lines.append("%s:" % field)
            lines.append(body)
        blocks.append("\n".join(lines))
    return normalize_h3_shot_cuts("\n\n".join(blocks).strip(), locks=locks)


# ---------------------------------------------------------------- 提示词契约登记（划分/时长）
# 正文留在 _expand_overlong_unit / _report_declared_over_cap；闭环测试在 tests/test_hint_contracts_packing.py。
for _contract in (
    HintContract("feed.format.cut_over_cap", "end/stages/feed_format.py:_expand_overlong_unit",
                 promises=("另写一个封装单元", "00:00.000", "接续手段"),
                 forbids=("程序替你拆单元",),
                 note="切点越上限 → 从越界镜起另写单元、单元号顺延、时间码从 00:00.000 重排、声明承接。"),
    HintContract("feed.format.single_shot_over_cap", "end/stages/feed_format.py:_report_declared_over_cap",
                 promises=("拆成两段以上", "action_continuous"),
                 forbids=("压成", "程序替你压"),
                 note="单镜超上限 owner=storyboard；拆镜后封装层仍须重划单元，否则撞 declared_over_cap（跨层振荡）。见回报。"),
    HintContract("feed.format.declared_over_cap", "end/stages/feed_format.py:_report_declared_over_cap",
                 promises=("收早一点", "并入下一个封装单元"),
                 forbids=("程序替你压时长",),
                 note="多镜单元声明越上限 → 最后一刀收早，多出的镜头并入下一单元。"),
):
    register(_contract)
del _contract
