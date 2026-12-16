"""Build the canvas shot list from a storyboard body."""

import ast
import json
import logging
import re
import time

from end.packing_gate import OWNER_BOARD, OWNER_FEED
from end.prompt_gate import delivery_units
from extensibility import Failure
from end.workflow_from_spec import MAX_SHOT_REFERENCES, MIN_SECONDS, _clamp_duration
from hint_contracts import HintContract, register

_LOG = logging.getLogger(__name__)

PLACEHOLDER_PROMPT = "按这张资产图演这一镜"
_NAME_STOP = {
    "角色",
    "四格",
    "九宫",
    "宫格",
    "场景",
    "母版",
    "设定",
    "图板",
    "纯图",
    "关键",
    "道具",
    "特效",
    "元素",
    "女主",
    "男主",
    "参考",
    "素材",
    "状态",
    "锁定",
}
_PROMPT_KEYS = ("camera_spec", "visual_content", "blocking_note")


def storyboard_rows(value):
    """Shot dicts from a list, a JSON text, or a Python literal."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("shots", "storyboard", "items"):
            found = value.get(key)
            if isinstance(found, list):
                return storyboard_rows(found)
        if value.get("visual_content") or value.get("shot_id") or value.get("camera_spec"):
            return [value]
        return []
    text = str(value or "").strip()
    if not text or text[0] not in "[{":
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, (dict, list)):
        try:
            data = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return []
    return storyboard_rows(data)


def shots_are_placeholder(shots):
    """True when the canvas has no shot, or only the upload stand-in."""
    if not isinstance(shots, list) or not shots:
        return True
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        prompt = str(shot.get("prompt") or "").strip()
        if prompt and prompt != PLACEHOLDER_PROMPT:
            return False
    return True


def _shot_id(row, index):
    raw = str(row.get("shot_id") or row.get("id") or "")
    match = re.search(r"(\d+)", raw)
    number = int(match.group(1)) if match else index + 1
    return "S%02d" % number


def _dialogue(row):
    text = str(row.get("dialogue") or "").strip()
    if text in ("无", "无。", "无对白"):
        return ""
    return text


def _prompt(row):
    written = str(row.get("prompt") or "").strip()
    parts = []
    for key in _PROMPT_KEYS:
        text = str(row.get(key) or "").strip()
        if text and text not in ("无", "无。"):
            parts.append(text)
    description = str(row.get("description") or "").strip()
    if description and description not in parts:
        parts.insert(0, description)
    for key in ("action_phase", "vfx"):
        text = str(row.get(key) or "").strip()
        if text and text not in ("无", "无。") and text not in parts:
            parts.append(text)
    joined = "\n".join(parts)
    if written and len(written) >= len(joined):
        return written
    return joined


def _duration_value(row):
    raw = row.get("duration")
    if raw in (None, ""):
        raw = row.get("duration_sec")
    if raw not in (None, ""):
        return raw
    match = re.search(
        r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})",
        str(row.get("time_range") or ""),
    )
    if not match:
        return None
    start = int(match.group(1)) * 60 + int(match.group(2))
    end = int(match.group(3)) * 60 + int(match.group(4))
    if end <= start:
        return None
    return end - start


def _ref_ids(row):
    found = []
    for key in ("images", "scene_ref", "character_refs"):
        value = row.get(key)
        values = value if isinstance(value, list) else [value]
        for item in values:
            text = str(item or "").strip()
            if text and text not in found:
                found.append(text)
    return found


def _needles(asset):
    raw = "%s %s" % (asset.get("title") or "", asset.get("subject") or "")
    parts = re.split(r"[·•|/\\\s（）()【】\[\]、，,：:《》\"“”']+", raw)
    found = []
    for part in parts:
        part = part.strip()
        if len(part) >= 2 and part not in _NAME_STOP and part not in found:
            found.append(part)
        cjk = "".join(re.findall(r"[\u4e00-\u9fff]", part))
        for offset in range(0, len(cjk) - 1, 2):
            word = cjk[offset : offset + 2]
            if word not in _NAME_STOP and word not in found:
                found.append(word)
    return found


def _images(row, assets, blob, locks=None):
    listed = []
    for name in _ref_ids(row):
        if name not in listed:
            listed.append(name)
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id or asset_id in listed:
            continue
        if any(needle in blob for needle in _needles(asset)):
            listed.append(asset_id)
    return listed[:_reference_cap(locks)]


# Longer keys first so 女主 is not read as 男, and 药盒 is not only 药.
_TITLE_KEYS = (
    ("女主", ("female protagonist", "female", "woman")),
    ("男主", ("male protagonist", "male", "man")),
    ("怪物", ("monster", "creature")),
    ("客厅", ("living room", "apartment")),
    ("公寓", ("living room", "apartment")),
    ("胶囊", ("capsule", "medicine", "pill", "box")),
    ("药盒", ("medicine box", "medicine", "capsule", "box")),
    ("药", ("medicine", "capsule", "pill", "box")),
)
_H3_FIELD = re.compile(
    r"(?m)^(subject_definitions|summary|retention_analysis|detailed_description|"
    r"overall_soundscape|non_diegetic_music)\s*[:：][ \t]*$"
)
_SUBJECT_LINE = re.compile(r"^(\s*<Subject\s+(\d+)\b[^>]*>)(.*)$")
_PICTURE_LINE = re.compile(r"^\s*<Picture\s+\d+\b")


def _asset_blob(asset):
    return "%s %s" % (asset.get("title") or "", asset.get("subject") or "")


def _is_frame_asset(asset):
    """A Picture tag only owns an image when that image is a real keyframe."""
    blob = _asset_blob(asset)
    return any(word in blob for word in ("关键帧", "首帧", "尾帧"))


def _aliases_for(asset):
    title = _asset_blob(asset)
    found = []
    for key, phrases in _TITLE_KEYS:
        if key not in title:
            continue
        if key not in found:
            found.append(key)
        for phrase in phrases:
            if phrase not in found:
                found.append(phrase)
    return found


def _asset_rank(asset):
    kind = str(asset.get("subject_kind") or "")
    title = _asset_blob(asset)
    if kind == "character" or any(word in title for word in ("角色", "女主", "男主", "怪物")):
        return 0
    if kind == "location" or any(word in title for word in ("九宫", "母版", "场景", "客厅")):
        return 1
    return 2


def _board_order(asset):
    """Scene master before the nine-grid of the same room."""
    return 1 if "九宫" in _asset_blob(asset) else 0


def _hit_at(text, aliases):
    raw = str(text or "")
    lowered = raw.lower()
    best = None
    for alias in aliases:
        if re.search(r"[\u4e00-\u9fff]", alias):
            pos = raw.find(alias)
        else:
            match = re.search(r"(?<!\w)%s(?!\w)" % re.escape(alias.lower()), lowered)
            pos = match.start() if match else -1
        if pos >= 0 and (best is None or pos < best):
            best = pos
    return best


def _match_assets(text, assets, locks=None):
    """Asset ids whose title words show up in ``text``, master before nine-grid."""
    ranked = []
    for index, asset in enumerate(assets or []):
        if not isinstance(asset, dict) or _is_frame_asset(asset):
            continue
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id:
            continue
        pos = _hit_at(text, _aliases_for(asset))
        if pos is None:
            continue
        ranked.append((pos, _asset_rank(asset), _board_order(asset), index, asset_id))
    ranked.sort()
    found = []
    for _pos, _rank, _board, _index, asset_id in ranked:
        if asset_id not in found:
            found.append(asset_id)
    return found[:_reference_cap(locks)]


def _h3_fields(text):
    matches = list(_H3_FIELD.finditer(str(text or "")))
    if not matches:
        return None
    fields = {"__preamble": text[: matches[0].start()].strip(), "__order": []}
    for index, match in enumerate(matches):
        name = match.group(1)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        fields[name] = text[match.end() : end].strip()
        fields["__order"].append(name)
    return fields


def _wan_fields(text):
    """Official Wan section bodies, or None when the unit is not Wan-shaped."""
    from Agents.workers.feed.wan_format import WAN_FIELD_LINE, WAN_SHOT_HEADING, canonical_wan_name

    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    marks = []
    offset = 0
    for line in raw.splitlines(keepends=True):
        core = line[:-1] if line.endswith("\n") else line
        match = WAN_FIELD_LINE.match(core)
        name = canonical_wan_name(match.group("name")) if match else ""
        if name:
            marks.append((name, offset, offset + len(line), (match.group("rest") or "").strip()))
        elif WAN_SHOT_HEADING.match(core):
            marks.append(("", offset, offset + len(line), ""))
        offset += len(line)
    headers = []
    in_shots = False
    for index, (name, start, end, rest) in enumerate(marks):
        if not name:
            continue
        # A 台词： line left inside the 分镜 body is body text, not a new
        # section, when a timed 分镜 heading follows it: treating it as a
        # header would steal the later shot blocks into the 台词 section.
        if in_shots and index + 1 < len(marks) and not marks[index + 1][0]:
            continue
        in_shots = name == "分镜"
        headers.append((name, start, end, rest))
    if not headers:
        return None
    fields = {"__preamble": raw[: headers[0][1]].strip(), "__order": []}
    for index, (name, _start, end, rest) in enumerate(headers):
        stop = headers[index + 1][1] if index + 1 < len(headers) else len(raw)
        body = raw[end:stop].strip()
        if rest:
            body = rest if not body else rest + "\n" + body
        if name not in fields["__order"]:
            fields["__order"].append(name)
            fields[name] = body
        elif body:
            fields[name] = (fields[name] + "\n" + body).strip() if fields[name] else body
    return fields


def _join_wan(fields):
    chunks = []
    preamble = fields.get("__preamble") or ""
    if preamble:
        chunks.append(preamble)
    for name in fields.get("__order") or []:
        body = fields.get(name) or ""
        chunks.append("%s:\n%s" % (name, body) if body else "%s:" % name)
    return "\n".join(chunks).strip()


def _source_text(unit):
    wan = _wan_fields(unit)
    if wan and str(wan.get("参考素材引用") or "").strip():
        return wan["参考素材引用"]
    fields = _h3_fields(unit)
    if fields and str(fields.get("subject_definitions") or "").strip():
        return fields["subject_definitions"]
    return str(unit or "")


def _frame_ids(unit, rows):
    """Keyframe stills named by this unit. Other units do not inherit them."""
    if "<Picture" not in str(unit or ""):
        return []
    source = _source_text(unit)
    found = []
    for asset in rows:
        if not isinstance(asset, dict) or not _is_frame_asset(asset):
            continue
        if _hit_at(source, _aliases_for(asset)) is None:
            continue
        asset_id = str(asset.get("id") or "").strip()
        if asset_id and asset_id not in found:
            found.append(asset_id)
    return found


def images_for_feed_unit(unit, assets, locks=None):
    """Stills for one delivery unit. A Picture tag takes a slot only for its own keyframe."""
    rows = [item for item in (assets or []) if isinstance(item, dict)]
    frames = _frame_ids(unit, rows)
    stills = [asset_id for asset_id in _match_assets(_source_text(unit), rows, locks)
                if asset_id not in frames]
    return (frames + stills)[:_reference_cap(locks)]


def _reference_cap(locks=None):
    """这一层该收几张参考图：有路线身份走包，没有才落 `MAX_SHOT_REFERENCES` 旧口径。

    S4 之前这里三处都直接按常数切片（写死 8），于是 happywan-45 在包里
    登记的 20 个交付位根本流不到看板与提交；而编号对账会照实报"第 9~20 张越界"——
    那不是误报，是配额没打通。
    """
    try:
        from end.render.prompts import effective_ref_image_cap
        from locks import route_pack_id

        pack_id = route_pack_id(locks=locks) if isinstance(locks, dict) else (str(locks or "") or None)
        if pack_id:
            return int(effective_ref_image_cap(pack_id))
    except Exception:      # noqa: BLE001（认不出路线就退回旧常数，不静默放大）
        pass
    return int(MAX_SHOT_REFERENCES)


def _tag_with_id(tag, rest, asset_id):
    mark = "(%s)" % asset_id
    if mark in tag or mark in rest:
        return tag + rest
    return "%s %s%s" % (tag, mark, rest)


def _head_kind(head):
    low = str(head or "").lower()
    if any(word in low for word in ("environment", "场景", "客厅", "公寓")):
        return 1
    if any(word in low for word in ("prop", "medicine", "capsule", "道具", "胶囊")):
        return 2
    if any(word in low for word in ("monster", "creature", "怪物", "female", "male", "woman", "man", "女主", "男主")):
        return 0
    return None


def _choice_for_line(line, assets):
    """Role in the label wins. The sentence after the colon does not retag the subject."""
    head = line.split(":", 1)[0]
    chosen = _match_assets(head, assets)
    if chosen:
        return chosen
    whole = _match_assets(line, assets)
    kind = _head_kind(head)
    if kind is None:
        return whole
    by_id = {str(asset.get("id") or ""): asset for asset in assets or [] if isinstance(asset, dict)}
    narrowed = [asset_id for asset_id in whole if _asset_rank(by_id.get(asset_id) or {}) == kind]
    return narrowed or whole


def _strip_pictures(body):
    lines = []
    for line in str(body or "").splitlines():
        if _PICTURE_LINE.match(line):
            continue
        cleaned = re.sub(r"<Picture\s+\d+>", "", line)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).rstrip()
        if cleaned.strip():
            lines.append(cleaned)
    return "\n".join(lines).strip()


def _rewrite_subjects(body, assets, keep_pictures):
    lines = []
    numbers = []
    for line in str(body or "").splitlines():
        if _PICTURE_LINE.match(line):
            if keep_pictures and line.strip():
                lines.append(line.rstrip())
            continue
        if not keep_pictures:
            line = _strip_pictures(line)
            if not line:
                continue
        match = _SUBJECT_LINE.match(line)
        if not match:
            if line.strip():
                lines.append(line.rstrip())
            continue
        number = match.group(2)
        if number not in numbers:
            numbers.append(number)
        chosen = _choice_for_line(line, assets)
        if chosen:
            line = _tag_with_id(match.group(1), match.group(3), chosen[0])
        lines.append(line.rstrip())
    return "\n".join(lines).strip(), numbers


def _rewrite_retention(body, numbers):
    kept = []
    for line in str(body or "").splitlines():
        if "<Picture" in line and "<Subject" not in line:
            continue
        if line.strip():
            kept.append(line.rstrip())
    if kept:
        return "\n".join(kept).strip()
    return "\n".join("<Subject %s>: fully_preserved" % number for number in numbers)


def _join_h3(fields):
    chunks = []
    preamble = fields.get("__preamble") or ""
    if preamble:
        chunks.append(preamble)
    for name in fields.get("__order") or []:
        body = fields.get(name) or ""
        chunks.append("%s:\n%s" % (name, body) if body else "%s:" % name)
    return "\n".join(chunks).strip()


# --- Wan 台词/音效 deterministic noise cleanup (issue #3) -------------------
# The packer sometimes leaves JSON-escape residue (\" ) and a nested speaker
# duplicate next to the clean canonical line, plus a stray 「无」 empty-marker.
# wan-adapter.md §一: 栏名必须保留，无内容写「无」; §二: 无对白必须显式写「无台词」.
# These helpers clean only clear noise and never rewrite a clean spoken line.
_WAN_ESCAPED_QUOTE = '\\"'
_SPEAKER_VERBS = ("说道", "说", "道", "喊", "问", "答", "开口", "低语", "轻声", "喃喃")
_NON_DIALOGUE_LABELS = (
    "情绪", "情节", "动作", "声音", "音效", "风格", "氛围", "表演", "提示", "音乐", "BGM",
)
_WAN_SPEAKER_SPLIT = re.compile(r"^([^：:\n]{1,30})[:：]\s*(.*)$")
_WAN_QUOTE_STRIP = "\"“”' "


def _speaker_name(head):
    """Speaker name without performance cues or the speaking verb."""
    name = re.sub(r"[（(][^）)]*[）)]", "", str(head or "")).strip()
    for verb in _SPEAKER_VERBS:
        if name.endswith(verb):
            name = name[: -len(verb)]
            break
    return name.strip()


def _utterance_key(line):
    """Normalized spoken content used to spot an escaped duplicate of a line.

    Only a nested label naming the SAME outer speaker is stripped, so a line
    whose utterance merely contains a colon (记住：…) is not merged with another.
    """
    text = str(line or "").strip().replace(_WAN_ESCAPED_QUOTE, '"')
    match = _WAN_SPEAKER_SPLIT.match(text)
    if not match:
        return text.strip(_WAN_QUOTE_STRIP).strip()
    name = _speaker_name(match.group(1))
    body = match.group(2).strip().strip(_WAN_QUOTE_STRIP).strip()
    if name:
        nested = re.match(
            r"^%s\s*(?:[（(][^）)]*[）)])?\s*[:：]\s*(.*)$" % re.escape(name), body
        )
        if nested:
            body = nested.group(1).strip().strip(_WAN_QUOTE_STRIP).strip()
    return body


def _is_dialogue_line(line):
    """A spoken line, not an empty-marker nor a metadata label (情绪：…)."""
    text = str(line or "").strip()
    if not text or text in ("无", "无。", "无台词", "无对白"):
        return False
    match = _WAN_SPEAKER_SPLIT.match(text)
    if match:
        head = re.sub(r"[（(][^）)]*[）)]", "", match.group(1)).strip()
        if any(head.startswith(label) for label in _NON_DIALOGUE_LABELS):
            return False
        return True
    return bool(re.search(r"[\"“]", text))


def _has_nested_label(line):
    """True when a spoken line nests its own speaker label inside the quote.

    朋友丙说："朋友丙：你怎么了？…" → True（全角冒号嵌套，未必带 \\\" 转义）。
    Used to prefer a clean twin over a nested/escaped duplicate.
    """
    text = str(line or "").strip().replace(_WAN_ESCAPED_QUOTE, '"')
    match = _WAN_SPEAKER_SPLIT.match(text)
    if not match:
        return False
    name = _speaker_name(match.group(1))
    if not name:
        return False
    body = match.group(2).strip().strip(_WAN_QUOTE_STRIP).strip()
    return bool(re.match(
        r"^%s\s*(?:[（(][^）)]*[）)])?\s*[:：]\s*(.*)$" % re.escape(name), body,
    ))


def _clean_wan_dialogue(body):
    """Dedupe spoken lines by utterance and drop a stray 「无」; keep clean dialogue.

    Idempotent. The model sometimes emits the dialogue twice — once with a
    nested speaker label (朋友丙说："朋友丙：…", escaped or full-width colon)
    and once clean. Lines sharing one utterance key collapse to a single
    canonical occurrence: a clean (non-nested, non-escaped) twin is preferred,
    otherwise the first occurrence is kept and unescaped in place so no spoken
    content is lost. A 「无」 beside real dialogue is residue and dropped; a
    section that is only 「无」 becomes the canonical 「无台词」。A truly empty
    slot is left for the fill path.
    """
    entries = [line.strip() for line in str(body or "").splitlines() if line.strip()]
    if not entries:
        return body
    clean_keys = set()
    for line in entries:
        if _is_dialogue_line(line) and _WAN_ESCAPED_QUOTE not in line and not _has_nested_label(line):
            key = _utterance_key(line)
            if key:
                clean_keys.add(key)
    kept = []
    seen = set()
    for line in entries:
        if not _is_dialogue_line(line):
            kept.append(line)
            continue
        key = _utterance_key(line)
        if key and key in seen:
            continue
        if key and key in clean_keys and (_WAN_ESCAPED_QUOTE in line or _has_nested_label(line)):
            # A clean twin exists; skip this nested/escaped copy, keep the clean one.
            continue
        if key:
            seen.add(key)
        kept.append(line.replace(_WAN_ESCAPED_QUOTE, '"'))
    has_dialogue = any(_is_dialogue_line(line) for line in kept)
    kept = [line for line in kept if not (line in ("无", "无。") and has_dialogue)]
    if kept and all(line in ("无", "无。", "无对白") for line in kept):
        kept = ["无台词"]
    if not kept:
        return body
    return "\n".join(kept)


def _clean_wan_sound(body):
    """音效 / BGM 栏名保留，正文空时按规范写「无」（wan-adapter.md §一）。"""
    if not str(body or "").strip():
        return "无"
    return body


def bind_feed_unit(unit, assets):
    """Attach asset ids to Subject lines and drop Picture lines that have no still."""
    text = str(unit or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    rows = [item for item in (assets or []) if isinstance(item, dict)]
    ids = images_for_feed_unit(text, rows)
    wan = _wan_fields(text)
    if wan:
        if "参考素材引用" in wan:
            keep_pictures = bool(_frame_ids(text, rows))
            body, _numbers = _rewrite_subjects(wan.get("参考素材引用") or "", rows, keep_pictures)
            wan["参考素材引用"] = body
            if not keep_pictures:
                for name in wan.get("__order") or []:
                    if name == "参考素材引用":
                        continue
                    wan[name] = _strip_pictures(wan.get(name) or "")
        if "台词" in wan:
            wan["台词"] = _clean_wan_dialogue(wan.get("台词") or "")
        if "音效 / BGM" in wan:
            wan["音效 / BGM"] = _clean_wan_sound(wan.get("音效 / BGM") or "")
        return _join_wan(wan), ids
    fields = _h3_fields(text)
    if not fields or "subject_definitions" not in fields:
        return text, ids
    keep_pictures = bool(_frame_ids(text, rows))
    body, numbers = _rewrite_subjects(fields.get("subject_definitions") or "", rows, keep_pictures)
    fields["subject_definitions"] = body
    if not keep_pictures:
        for name in fields.get("__order") or []:
            if name == "subject_definitions":
                continue
            cleaned = _strip_pictures(fields.get(name) or "")
            if name == "retention_analysis":
                cleaned = _rewrite_retention(cleaned, numbers)
            fields[name] = cleaned
    return _join_h3(fields), ids


def bind_feed_document(feed, assets):
    """Rewrite every delivery unit. Returns ``(feed, image id lists)``."""
    raw = str(feed or "")
    rows = [item for item in (assets or []) if isinstance(item, dict)]
    units = delivery_units(raw)
    if not raw.strip() or not rows or not units:
        return raw, []
    rewritten = []
    groups = []
    for unit in units:
        text, ids = bind_feed_unit(unit, rows)
        rewritten.append(text.strip())
        groups.append(ids)
    first = units[0].splitlines()[0] if units[0] else ""
    start = raw.find(first) if first else 0
    prefix = raw[:start].strip() if start > 0 else ""
    body = "\n\n".join(block for block in rewritten if block)
    if prefix:
        body = prefix + "\n\n" + body
    if raw.endswith("\n"):
        body += "\n"
    return body, groups


# ---------------------------------------------------------------- S4之三：参考素材编号 ↔ media 顺序
#
# 厂商口径（`short-drama-director/references/happywan-adapter.md` §一，万相/Seedance 同规则，
# 见 `wan-adapter.md` §三.8 与 `sd-feed-engine/references/asset-mapping-and-rules.md` §二 铁律 2）：
# **编号按类分别计数**——第 k 个 ``reference_image`` = 图k、第 k 个 ``reference_video`` = 视频k、
# 第 k 个 ``reference_audio`` = 音频k；提示词里的出现顺序必须与 media 数组同序，**不跨类连号**
# （不存在"图5、视频6"）。
#
# 现状是**两套账**，它们在两个地方分叉：
#   账本 A（提示词里的编号）＝稿子上写死的 图N / 视频N / 音频N。``_rewrite_subjects``
#     （本文件 :419-446）只给 ``<Subject N>`` 贴一个资产 id 标记 ``(_id)``，**从不重编号**；
#     ``<Subject N>`` / ``<Picture N>`` 是 H3 壳自己的自索引，与本层这条「图N ↔ media 位置」
#     不是一套号——壳内自索引要不要跟着改是 h3 壳那侧的事，本轮不混进这条判据。
#   账本 B（media 数组）＝``images_for_feed_unit``（本文件 :366-372）把**关键帧排到最前**再按
#     命中序补静图，提交时 ``render/prompts.py:622-628`` 照这个列表逐个 append
#     ``{"role": "reference_image"}``，并按本路线 ``limits.ref.image`` 截断。
#   于是 A 说"图1 是客厅"，B 把 图3（关键帧）放在第 1 个 reference_image 位——厂商按 B 的
#   **位置**记账，两边各说各话；截断（第 9 张被丢掉）同样只动 B 不动 A。
#
# 本轮把 B 的位置账算出来与 A 对账，**只报错、不重排**：素材顺序是用户/上游的创作决定
# （``intake.py`` / ``image_store`` 正在被另一路改），代码没有权为了数字好看把它调一遍——
# 与本轮一路拒绝"静默钳时长/静默夹 --max-refs"是同一条纪律。要修的是稿子那一侧的账
# （改引用行序，或按 media 位置重编 图N），所以 owner 走 ``feed``（L2 返修那一档），
# 不是 ``storyboard``（那条 owner 的含义是"根因在镜头表 → L4 escalate 重切全片"）。
REF_CLASS_BY_ROLE = {
    "reference_image": "图",
    "reference_video": "视频",
    "reference_audio": "音频",
}
REF_CLASSES = ("图", "视频", "音频")
# 「意图 / 插图 / 配图 / 截图」里的「图」不是素材编号——一个窄前瞻守卫挡住它，
# 与 ``seam_ledger.py:501`` 剥「图1（说明）」后缀的口径配套（那边解资产 id，这边解编号）。
_REF_GUARD = "意图试绘插补配截略拼"
REF_NUMBER_RE = re.compile(r"(?<![%s])(视频|音频|图)[ \t]*([0-9]{1,3})" % _REF_GUARD)
# 复用已登记的 structure 码：``packing_gate.GATE_CODES["structure"] = EXT-PACK-05`` 已在
# ``gates.packing_gate_lines`` 的 blocking 集合里（新造一个码名会被那边降级成 WARN，等于没拦）。
REFERENCE_FAILURE_CODE = "EXT-PACK-05"
# R4（提及序倒挂）用**没登记进 GATE_CODES 的码名**：``gates.packing_gate_lines`` 的既有分级
# 是「owner 认得且 code 在 GATE_CODES 里才判 FAIL，否则降 WARN」——所以这条天然出成 WARN 行。
# 分级理由：正文先说 图3 再说 图1 不改变 media 位置账（厂商仍按数组序编号），它是可修的风格
# 问题，不是「把错的素材当对的用」。这里不新造 severity 字段，也不去改 packing_gate。
REFERENCE_ORDER_HINT_CODE = "REF-ORDER"
# R1（越界引用）分三种话术：**没挂上**、**被配额截断**、**图册里根本没这一号**。
# 三种修法不同，消费者（``end/gates.py`` 的返修简报 / 看板 UI）必须分得开。分流靠**前缀常量**
# 而不是新码：新码要进 ``packing_gate.GATE_CODES`` 才拦得住人，而那张表被
# ``tests/test_ws3_packing.py::GateCodesTest`` 逐字典钉成「WS4 读的契约」（不在本轮所有权内），
# 素材链路的配额族码（``seam_ledger.QUOTA_CODES`` = EXT-MAT-0x）也刻意**不**占那张表
# （``tests/test_s4_quota.py`` 钉着「别新造第三种」）。所以这里三条共用已登记的 EXT-PACK-05，
# 用前缀 + ``scope`` 带类名分流（``gates.consume_packing_failures`` 的去重键是 (code, scope)，
# scope 带上类名才不会把同一单元的两类账压成一条）。
REFERENCE_UNMOUNTED_MARK = "参考素材未挂"
REFERENCE_TRUNCATED_MARK = "参考素材被上限截断"
REFERENCE_UNKNOWN_ASSET_MARK = "参考素材不在图册"
# 越界引用要落到具体那一格：本层能确证的只有「位置账」，所以把实际挂上的编号序列也写进文案。
REFERENCE_NOT_FIXED_BY_RENUMBER = "只把稿面编号改成别的数字去迁就 media 位置不算修好。"


def _reference_range_text(cls, numbers):
    """``[1,2,…,9]`` → ``图1…图9``；两三个 → ``图1、图2``；空 → ``（一个都没挂）``。

    也收 media 里的**标识**（``图7`` / ``图7_2`` / ``A1``）：能解出类内编号的说编号，
    解不出的原样列出（``A1`` 这类 id 不带厂商编号，但位置账仍要说清它挂在第几位）。
    """
    nums = []
    for item in numbers or []:
        value = item if isinstance(item, int) else _asset_class_number(item)
        if value is not None:
            nums.append(int(value))
    if not nums:
        raw = [str(item).strip() for item in (numbers or []) if str(item).strip()]
        if not raw:
            return "（一个都没挂）"
        return "、".join(raw[:6]) + ("…共 %d 个" % len(raw) if len(raw) > 6 else "")
    nums = sorted(set(nums))
    if len(nums) <= 3:
        return "、".join("%s%d" % (cls, n) for n in nums)
    return "%s%d…%s%d" % (cls, nums[0], cls, nums[-1])


def _reference_int(value):
    """配额位解成 int；解不出 → ``None``（不拿 0 当「没有配额」，也不拿它当「无限」）。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _reference_titles(assets):
    """资产列表 → ``{id: 标题}``，只为把「图10」说成「图10「女主·成年」」。读不到 → {}。"""
    titles = {}
    for asset in assets or []:
        if isinstance(asset, dict) and asset.get("id"):
            title = str(asset.get("title") or asset.get("subject") or "").strip()
            if title:
                titles[str(asset["id"]).strip()] = title
    return titles


def reference_ceilings(route=None):
    """这条路线真能交付的每类条数 ``{类: int}``。**判据不在本层**：只问
    ``end/seam_ledger.reference_quota``（唯一入口，``ui.ref_slots``）——不写第二套配额。

    问不出身份（没记路线 / 模块不可用 / 值不合法）→ 返回 ``{}``：对账照做，但**不宣称**
    「被配额截断」，退回「未挂」那一话术（少说一句，比拿别处的数冒充本路线强）。
    """
    found = {}
    if not route:
        return found
    try:
        from end.seam_ledger import quota_route, reference_quota
    except Exception:                                        # noqa: BLE001 拿不到配额不判截断
        return found
    if not quota_route(route):
        return found
    for kind, cls in (("image", "图"), ("video", "视频"), ("audio", "音频")):
        try:
            value = int(reference_quota(route, kind))
        except Exception:                                    # noqa: BLE001
            continue
        if value > 0:
            found[cls] = value
    return found
# 与看板时长账（``BOARD_SOURCE``）分账：两层各自刷新自己那一段，互不抹掉。
NUMBERING_SOURCE = "board_numbering"


def _asset_class_number(label):
    """资产 id ``图3`` / ``图3_2`` / `` 视频 1`` → 它自报的类内编号；解不出 → ``None``。

    ``A1`` / ``U1`` 这类 id 不带厂商编号（编号来自《素材接线单》的行序），返回 ``None``
    让对账只判**在范围内的位置**，不拿 id 猜创作意图。
    """
    match = REF_NUMBER_RE.search(str(label or ""))
    if not match:
        return None
    try:
        return int(match.group(2))
    except (TypeError, ValueError):
        return None


def parse_reference_numbers(text):
    """提示词正文 → ``{类: [编号, …]}``，按**首次出现序**去重。

    三类各自成账：``{"图": [1, 2], "视频": [6]}`` 就是"图5、视频6"那类跨类连号的形状。
    """
    found = {}
    for cls, digits in REF_NUMBER_RE.findall(str(text or "")):
        try:
            number = int(digits)
        except (TypeError, ValueError):
            continue
        bucket = found.setdefault(cls, [])
        if number not in bucket:
            bucket.append(number)
    return found


def media_reference_ledger(media):
    """media 数组 → ``{类: [标识, …]}``（数组序 = 厂商编号序）。

    收三种形状，因为这条账在链路上有三个现场：
      * ``[{"role": "reference_image", "url": …}]``——提交时的真数组（``assemble_shot_media``）；
      * ``["图1", "图3"]``——看板行上的 ``shot["images"]``（一律算图类，除非 id 自己写着 视频N/音频N）；
      * ``{"reference_image": […], "视频": […]}``——调用方已经分类的账。
    ``first_frame`` / ``last_frame`` 不占参考编号位（厂商是另一套槽），直接跳过。
    """
    ledger = {cls: [] for cls in REF_CLASSES}

    def add(cls, item):
        if cls not in ledger:
            return
        label = item
        if isinstance(item, dict):
            role = str(item.get("role") or "").strip()
            cls = REF_CLASS_BY_ROLE.get(role, cls)
            label = (item.get("asset_id") or item.get("id") or item.get("url")
                     or item.get("name") or "")
        label = str(label or "").strip()
        if not label:
            return
        ledger[cls].append(label)

    if isinstance(media, dict):
        for key, values in media.items():
            cls = REF_CLASS_BY_ROLE.get(str(key)) or (str(key) if str(key) in REF_CLASSES else "")
            if not cls:
                continue
            for item in (values or []):
                add(cls, item)
        return ledger
    for item in (media or []):
        if isinstance(item, dict):
            cls = REF_CLASS_BY_ROLE.get(str(item.get("role") or "").strip(), "")
            if not cls:
                continue                       # 首尾帧一类的非参考槽：不记参考账
            add(cls, item)
            continue
        text = str(item or "").strip()
        if not text:
            continue
        head = REF_NUMBER_RE.match(text)
        cls = head.group(1) if head else "图"
        add(cls, text)
    return ledger


def audit_reference_numbering(prompt, media, scope="", owner=OWNER_FEED, context="",
                              assets=None, route=None, ceilings=None):
    """编号 ↔ media 顺序对账 → ``[Failure]``。**只记账，不改顺序、不改正文。**

    四条判据（一条不过出一条，全过返回 ``[]``）：

    R1 **范围**：提示词写了 图N，media 同类却不足 N 项 → 厂商按位置会把别的素材当 图N。
       这一条按病根分**三种话术**（同码 ``EXT-PACK-05``，靠前缀常量分流，见上面注释）：
       ``REFERENCE_UNMOUNTED_MARK`` 图册里有、镜头没挂（回 P3 挂 / 改稿面引用）；
       ``REFERENCE_TRUNCATED_MARK`` 稿面引用数超过本路线交付配额（减引用 / 换路线）；
       ``REFERENCE_UNKNOWN_ASSET_MARK`` 图册里也没这一号（发明了不存在的素材）。
    R2 **位置 ↔ 自报编号**：media 第 k 项的 id 自己写着 图n 而 n ≠ k → 两套账分叉的正身。
    R3 **跨类连号**：某类的编号正好接在另一类后面（图1…图5 + 视频6），且 media 给不出
       6 个同类素材来解释它 → 按类分别计数的口径被写成了连号。
    R4 **出现顺序**：同类编号在正文里的首次出现序应递增（先说 图3 再说 图1 = 倒序引用）——
       这条走 ``REFERENCE_ORDER_HINT_CODE``，机检那侧渲染成 WARN，不拦人。

    ``context`` 传整份稿子（其余单元 + 《素材接线单》）：判 R3 时要看见别的单元写过哪些号，
    免得「本单元只提 图3」被误读成跨类连号。
    ``assets`` / ``route`` / ``ceilings`` 只为把 R1 说准：``assets`` 交 ``spec["assets"]``
    （报「图册里有 / 没有」并带上标题），``ceilings`` 或 ``route`` 交本路线交付配额
    （``seam_ledger.reference_quota``）报「被截断」。三者缺省时**只降级措辞**，判据不变——
    拿不到图册就说不出「在资产图册里有」，拿不到配额就不宣称「被上限截断」。

    ``media`` 里一个参考槽都没有时整条跳过：那是文生/首帧路线，编号归 ``intake`` 的
    素材覆盖率那套管，本层不越界造噪声。media 里**没出现**的类也不判 R1/R2（例：稿子写
    「视频1 = 上一段成片」而提交时压根不发上一段 mp4，是 ``assemble_shot_media`` 的既有契约）。
    """
    numbers = parse_reference_numbers(prompt)
    if not numbers:
        return []
    ledger = media_reference_ledger(media)
    if not any(ledger.values()):
        return []
    failures = []
    for cls in REF_CLASSES:
        nums = numbers.get(cls) or []
        if not nums:
            continue
        slots = ledger.get(cls) or []
        # scope 交调用方原样（消费者 ``gates.consume_packing_failures`` 的去重键是
        # (code, scope)，改它的形状会打穿那边那条「同一格只出一条」的用例）。
        # 类名写在 message 里，不在这里改分账粒度。
        unit_scope = scope
        # R2：media 的位置账与 id 自报的编号账分叉（本层唯一能确证的"两套账"形状）。
        # 关键区分：**参考清单顺序 == media 顺序**时，图册号≠位置号只是"非连续选取"的必然
        # （如图1-6+图11，跳过图7-10），清单与 media 同序就是自洽的，不是分叉——模型若按旧提示
        # 把图11改成图7来"修"，url_for(图7) 会取到别的素材，改无可改。只有**清单顺序与 media
        # 顺序不一致**（真重排，如清单图1,图2 而 media [图2,图1]）才是分叉。
        if slots:
            wan = _wan_fields(prompt)
            ref_nums = parse_reference_numbers((wan or {}).get("参考素材引用") or "").get(cls) or []
            slot_nums = [_asset_class_number(label) for label in slots]
            benign_same_order = bool(ref_nums) and ref_nums == slot_nums
            drift = []
            if not benign_same_order:
                for index, label in enumerate(slots, 1):
                    self_number = _asset_class_number(label)
                    if self_number is not None and self_number != index:
                        drift.append((index, label, self_number))
            if drift:
                shown = "、".join("第 %d 位 = %s" % (index, label)
                                  for index, label, _number in drift[:4])
                more = "…共 %d 处" % len(drift) if len(drift) > 4 else ""
                failures.append(Failure(
                    owner, REFERENCE_FAILURE_CODE,
                    "参考素材编号与 media 顺序分叉：%s%s——厂商按位置记编号，"
                    "media 第 %d 个参考位就是 %s%d，稿子里写成 %s%d 的那张素材实际坐在第 %d 位"
                    % (shown, more, drift[0][0], cls, drift[0][0],
                       cls, drift[0][2], drift[0][0]),
                    scope=unit_scope,
                    fix_hint="按 media 顺序改写《素材接线单》/引用行的行序，或把编号改成位置序；"
                             "本层不自动重排素材（顺序是创作决定）。位置账：%s"
                             % "、".join("%d=%s" % (index, label)
                                        for index, label in list(enumerate(slots, 1))[:10]),
                ))
                continue
        # R3：跨类连号（正文形状：某一类的编号接在另一类之后，且 media 解释不了）。
        # 放在 R1 前面：同一条「图5、视频6」，报"连号"比报"越界"更点得到病根。
        # 收窄：整份稿子里（``context`` = 同一份投喂稿的其余单元 + 接线单）出现过本类 1 号时
        # 不算连号——「本单元只提 图3、上一单元提 图1」是正常切分，不是把两类接成一串编号。
        others = [n for other, values in numbers.items() if other != cls for n in values]
        declared = parse_reference_numbers(context)
        if (others and min(nums) == max(others) + 1 and (not slots or min(nums) > len(slots))
                and 1 not in (declared.get(cls) or [])):
            tail = "、".join("%s%d" % (cls, n) for n in nums[:5])
            failures.append(Failure(
                owner, REFERENCE_FAILURE_CODE,
                "跨类连号：%s 接在另一类素材的编号后面——厂商口径是每类各自从 1 起"
                "（第 1 个 reference_video = 视频1），没有「图5、视频6」这种写法" % tail,
                scope=unit_scope,
                fix_hint="把该类的编号从 1 重新起，并与 media 数组里同类素材的第 k 项对齐",
            ))
            continue
        # R1：引用了没挂的素材。判据是**成员**——引用的图册资产在不在 media（slots）里。
        # 非连续选取（图1-6+图11）里图11 挂着（坐第 7 位）→ 合法，不报；图10 没挂 → 该报。
        # 不能用"号 > media 个数"（那把图册号当位置号）——非连续选取会被误伤，模型改编号会取错图。
        # slots 可能是 URL（提交数组）或 图N（看板行），用 _asset_class_number 统一提取图册号。
        mounted_nums = {_asset_class_number(label) for label in slots}
        over = [n for n in nums if n not in mounted_nums]
        if slots and nums and over:
            role = [key for key, value in REF_CLASS_BY_ROLE.items() if value == cls][0]
            titles = _reference_titles(assets)
            have = _reference_range_text(cls, slots)
            named = "、".join("%s%d%s" % (cls, n,
                                          "「%s」" % titles["%s%d" % (cls, n)]
                                          if "%s%d" % (cls, n) in titles else "")
                              for n in over[:4])
            more = "…共 %d 个" % len(over) if len(over) > 4 else ""
            known = [n for n in over if "%s%d" % (cls, n) in (titles or {})] if titles else []
            limit = None
            if isinstance(ceilings, dict):
                limit = ceilings.get(cls)
            elif ceilings not in (None, ""):
                limit = _reference_int(ceilings) if cls == "图" else None
            if limit is None and route:
                limit = reference_ceilings(route).get(cls)
            truncated = bool(limit) and len(slots) >= int(limit)
            if titles and not known:
                failures.append(Failure(
                    owner, REFERENCE_FAILURE_CODE,
                    "%s：%s（资产图册里没有这一号，镜头参考栏实际挂的是 %s，共 %d 个）"
                    "→ 稿面引用了一张不存在的素材" % (REFERENCE_UNKNOWN_ASSET_MARK,
                                                     named + more, have, len(slots)),
                    scope=unit_scope,
                    fix_hint="落点：%s 既不在资产图册、也没挂在任何镜头上。二选一："
                             "① 回 P3 补这张资产并挂进那一镜的参考素材栏；"
                             "② 从 P4 稿面「参考素材引用」删掉这条引用。%s"
                             % (named, REFERENCE_NOT_FIXED_BY_RENUMBER),
                ))
            elif truncated:
                failures.append(Failure(
                    owner, REFERENCE_FAILURE_CODE,
                    "%s：%s（稿面引用 %d 个，本路线交付配额只留 %d 个 %s 位，第 %d 个起被切掉）"
                    "→ 厂商按位置记编号，media 里没有第 %d 位"
                    % (REFERENCE_TRUNCATED_MARK, named + more, max(nums), int(limit), role,
                       int(limit) + 1, over[0]),
                    scope=unit_scope,
                    fix_hint="落点：%s越了本路线的参考素材交付配额（ui.ref_slots.%s=%d，"
                             "实际交付 %d 个）。二选一：① 把稿面引用减到 %d 个以内——"
                             "低风险参考转文字约束，或挪到下一个封装单元；"
                             "② 由用户显式换配额更高的路线/抬配额。本层不替你夹素材，"
                             "也不替你改编号。%s"
                             % (named, role.split("_")[-1], int(limit), len(slots), int(limit),
                                REFERENCE_NOT_FIXED_BY_RENUMBER),
                ))
            else:
                claim = ("在资产图册里有、但 P3 分镜没有任何镜头把它挂进参考素材栏"
                         if known else "不在本单元镜头实际挂上的参考素材里")
                failures.append(Failure(
                    owner, REFERENCE_FAILURE_CODE,
                    "%s：提示词引用 %s（%s，实际挂的是 %s，共 %d 个）"
                    "→ 厂商按位置记编号，第 %d 位是空的"
                    % (REFERENCE_UNMOUNTED_MARK, named + more, claim, have, len(slots), over[0]),
                    scope=unit_scope,
                    fix_hint="落点：%s%s（镜头实际挂的是 %s，共 %d 个）。二选一："
                             "① 回 P3 分镜把它挂进那一镜的参考素材栏；"
                             "② 把 P4 稿面「参考素材引用」改成实际挂上的 %s。%s"
                             % (named, "在资产图册里有、但没有任何镜头把它挂进参考素材栏"
                                if known else "没挂在任何镜头的参考素材栏上",
                                have, len(slots), have, REFERENCE_NOT_FIXED_BY_RENUMBER),
                ))
            continue
        # R4：同类编号倒序出现 → **非阻断**（见 REFERENCE_ORDER_HINT_CODE 的分级说明）。
        if len(nums) > 1 and any(b <= a for a, b in zip(nums, nums[1:])):
            failures.append(Failure(
                owner, REFERENCE_ORDER_HINT_CODE,
                "%s 类编号的出现顺序与 media 数组不一致：%s——「顺序必须与 media 数组一致」"
                % (cls, "、".join("%s%d" % (cls, n) for n in nums[:8])),
                scope=unit_scope,
                fix_hint="按 media 顺序改写引用行；本层不重排 media",
            ))
    return failures


def audit_feed_numbering(units, media_by_unit, owner=OWNER_FEED, context="",
                         assets=None, route=None, ceilings=None):
    """逐封装单元对账。``media_by_unit[i]`` 是第 i 个单元提交时的 media 账（``None`` → 跳过）。

    ``context`` 传整份投喂稿：判「跨类连号」时要看见别的单元与《素材接线单》写过哪些号。
    ``assets`` / ``route`` 透传给 ``audit_reference_numbering``，只为把 R1 分成
    「未挂 / 被截断 / 不在图册」三种话术；配额只在 ``ceilings`` 没给时才去问一次
    （``reference_ceilings`` → ``seam_ledger.reference_quota``，本层不写第二套）。
    """
    failures = []
    texts = list(units or [])
    total = len(texts)
    if ceilings is None and route:
        ceilings = reference_ceilings(route)
    for index, text in enumerate(texts):
        if index >= len(media_by_unit or []):
            break
        media = (media_by_unit or [])[index]
        if media is None:
            continue
        scope = "封装单元 %d/%d" % (index + 1, total)
        for failure in audit_reference_numbering(text, media, scope=scope, owner=owner,
                                                 context=context, assets=assets,
                                                 ceilings=ceilings):
            if failure.line() not in [item.line() for item in failures]:
                failures.append(failure)
    return failures


# ---------------------------------------------------------------- P2/A4：越窗时长的可见出口
# 看板是**投影**，不是裁决处：行上的秒数照原样落，越窗只登记一条 ``Failure``。
# 把 50 压成 45（或把 3 抬成 4）等于程序替模型改稿，而且下游没人看得出少了 5 秒。
# 字段名沿用 ``skeleton["packing_failures"]`` 的先例；``source`` 分账——看板与 intake 各自刷新
# 自己那一段，谁也不会把别人的失败抹掉，也不会让同一层留下上一次的陈旧条目。
PACKING_FAILURES_KEY = "packing_failures"
BOARD_SOURCE = "board"


def _failure_entry(failure, source):
    """``Failure`` → JSON-safe 条目：看板产物随 ``spec.json`` 直写，dataclass 对象进不去。"""
    return {
        "source": source,
        "owner": str(getattr(failure, "owner", "") or ""),
        "code": str(getattr(failure, "code", "") or ""),
        "message": str(getattr(failure, "message", "") or ""),
        "scope": str(getattr(failure, "scope", "") or ""),
        "fix_hint": str(getattr(failure, "fix_hint", "") or ""),
    }


def packing_failures(spec):
    """看板产物上已登记的结构化失败（只读视图）。"""
    listed = (spec or {}).get(PACKING_FAILURES_KEY)
    return [entry for entry in listed if isinstance(entry, dict)] if isinstance(listed, list) else []


def record_packing_failures(target, failures, source):
    """把本层这次收集的失败刷进 ``target[packing_failures]``（就地改，返回同一个 dict）。

    空账且本层没留过条目 → 整个键撤掉：健康项目不该凭空多一个字段。
    """
    if not isinstance(target, dict):
        return target
    listed = target.get(PACKING_FAILURES_KEY)
    others = [
        entry
        for entry in (listed if isinstance(listed, list) else [])
        if not (isinstance(entry, dict) and entry.get("source") == source)
    ]
    fresh = [_failure_entry(failure, source) for failure in (failures or [])]
    if others or fresh:
        target[PACKING_FAILURES_KEY] = others + fresh
    else:
        target.pop(PACKING_FAILURES_KEY, None)
    return target


def warn_packing_failures(failures, label, log=None):
    """兜底必须可观测（同 ``storyboard_skeleton`` 那条 WARNING）：命中就打印，绝不静默。"""
    lines = [str(getattr(failure, "line", lambda: failure)()) for failure in (failures or [])]
    if lines:
        (log if log is not None else _LOG).warning("%s：%s", label, "；".join(lines))
    return lines


def shots_from_storyboard(value, assets=None, locks=None, report=None):
    """One canvas shot per storyboard row. Empty when the body is not a shot list.

    ``report`` 传 list → **不再钳位**：越窗的秒数原样落在行上，同时往 ``report`` 里落一条
    ``Failure``（``owner=storyboard`` = L4 escalate 的路由键，``code=EXT-PACK-01`` = G1 时长窗）。
    ``locks`` 只用来问本路线的时长窗——旧代码连路线都不问，45 秒路线的镜头会被**默认包**压掉。
    不传 ``report`` = 旧的静默钳位，原样保留给还没接住失败的调用方（见 ``_clamp_duration`` 的 TODO）。
    """
    strict = isinstance(report, list)
    shots = []
    for index, row in enumerate(storyboard_rows(value)):
        prompt = _prompt(row)
        if not prompt:
            continue
        dialogue = _dialogue(row)
        duration_raw = _duration_value(row)
        shot_id = _shot_id(row, index)
        blob = "\n".join(
            str(row.get(key) or "")
            for key in (
                "shot_id",
                "visual_content",
                "camera_spec",
                "blocking_note",
                "dialogue",
                "prompt",
                "description",
                "scene_ref",
            )
        )
        if strict:
            duration = _clamp_duration(duration_raw, dialogue, locks=locks, report=report,
                                       scope="镜头 %s" % shot_id, owner=OWNER_BOARD,
                                       min_seconds=MIN_SECONDS)
        else:
            # 旧静默钳位也要带路线身份：丢了 locks 就等于让**默认包**替本路线钳数
            # （案例 5685c555d477 的丢失形状）。下界/上界口径见 _clamp_duration。
            duration = _clamp_duration(duration_raw, dialogue, locks=locks)
        shots.append(
            {
                "id": shot_id,
                "duration": duration,
                "prompt": prompt,
                "images": _images(row, assets, blob, locks),
                "dialogue": dialogue,
                "narration": str(row.get("narration") or "").strip(),
            }
        )
    return shots


def _shots_for_units(current, units):
    """One shot per delivery unit when the storyboard never became rows."""
    rows = [dict(shot) for shot in current if isinstance(shot, dict)]
    made = []
    for index, text in enumerate(units):
        shot = dict(rows[index] if index < len(rows) else (rows[0] if rows else {}))
        shot["prompt"] = text
        if index >= len(rows) or not shot.get("id"):
            shot["id"] = "S%02d" % (index + 1)
        made.append(shot)
    return made


def apply_storyboard_shots(spec, report=None):
    """Fill shots from the storyboard when the canvas list is empty or a stand-in.

    P2/A4：这条重写路径不再静默钳时长。行照原样落，越窗只出失败——``report``（调用方给的
    list，机检/封装那侧的通道）+ 看板产物自己的 ``packing_failures`` 字段 + 一条 WARNING。
    既不丢行，也不把秒数改小。画布已是用户真实行时这条路径根本没跑，本层旧账随之撤掉。

    路线身份只从 ``spec["locks"]`` 取（``read_locks(folder)`` 在调用方手里，本层没有 folder）：
    读不到就按默认包的窗报数——**数已经不压了**，差的只是那句文案引用哪条上限。
    """
    spec = spec if isinstance(spec, dict) else {}
    current = spec.get("shots") if isinstance(spec.get("shots"), list) else []
    placeholder = shots_are_placeholder(current)
    collected = report if isinstance(report, list) else []
    mark = len(collected)
    mine = []
    updated = None
    if placeholder:
        locks = spec.get("locks") if isinstance(spec.get("locks"), dict) else None
        derived = shots_from_storyboard(spec.get("storyboard"), spec.get("assets"),
                                        locks=locks, report=collected)
        mine = collected[mark:]
        if derived:
            updated = dict(spec)
            updated["shots"] = derived
        else:
            from end.prompt_gate import delivery_units

            units = delivery_units(spec.get("feed"))
            if units:
                updated = dict(spec)
                updated["shots"] = _shots_for_units(current, units)
    if updated is None:
        # 这一轮没写行（画布已是真实行，或分镜没有可用行）：本层旧账跟着撤掉，别挂着上一次的红灯。
        if PACKING_FAILURES_KEY not in spec:
            return spec
        updated = dict(spec)
    record_packing_failures(updated, mine, BOARD_SOURCE)
    warn_packing_failures(mine, "分镜行的时长越本路线时长窗（看板只投影：不丢行、不把秒数改小）")
    return updated


def packing_membership(shots, limit=None, locks=None):
    """Which packed unit each storyboard shot belongs to.

    Display only. Unit 1 is the first packed group, for example S01–S03.
    This does not write packed text onto ``shot.prompt``.
    """
    from end.locks import clip_limit
    if limit is None:
        limit = clip_limit(locks=locks)
    from end.stage_runner import group_shot_durations

    ids = []
    durations = []
    for index, shot in enumerate(shots or []):
        if not isinstance(shot, dict):
            continue
        try:
            seconds = float(shot.get("duration"))
        except (TypeError, ValueError):
            continue
        if seconds <= 0:
            continue
        durations.append(seconds)
        raw = str(shot.get("id") or "").strip()
        ids.append(raw or ("S%02d" % (index + 1)))
    found = []
    cursor = 0
    for group in group_shot_durations(durations, limit):
        found.append(ids[cursor:cursor + len(group)])
        cursor += len(group)
    return found


def feed_media_ledgers(units, groups, shots, feed_units=None):
    """每个封装单元**提交时**的 media 账（与 ``assemble_shot_media`` 同源的那份顺序）。

    **优先用该单元 ``feed_units[index].images**``：封装单元 ≠ 分镜镜头，一个单元打包多个镜头。
    若按索引拿 ``shots[index]``（分镜镜头）会错位——实测 4b7d1f1bc667 有 11 个分镜镜头、
    只有 2 个封装单元，单元2/2 被映到第 2 个分镜镜头（挂的是单元1/2 的图），对账拿错 media。
    每单元 feed_unit 的 images 才是这一单元真正要发的那组。

    没有 feed_units 时退回旧口径：真实画布行上的 ``images`` 优先（那是用户/上游挂定的顺序，
    仅在镜头与单元 1:1 时索引才可靠）；行上没有才用 ``bind_feed_document`` 的绑定序。
    返回 ``None`` 表示这一单元没有 media 账，对账跳过它（不拿空数组去判"引用了不存在的图"）。

    **多单元且分镜数不等时不按索引配对**：单元 2/2 拿 ``rows[1]``（S02）当 media，只有
    「单元数 == 分镜数」（1:1）时才成立。实测 ea006ae94a85（8 分镜 / 2 单元）：分镜放不进
    单元时退回 ``rows[1] = S02`` ⇒ 单元 2/2 的 media 被当成 图1…图6、图10，与它稿面写的
    图7… 一比就判「编号与 media 顺序分叉」，机检连拦三轮返修。判不出来就返回 ``None``
    （对账跳过），不拿别的镜头的资产当这一单元的证据。

    只有一个单元时它覆盖全部镜头：media 取所有分镜资产按分镜顺序的并集（事故项目
    79e5e6284835 的「挂 9 引 10」正是靠这一格判出来的）。
    """
    rows = [shot for shot in (shots or []) if isinstance(shot, dict)]
    fu = [item for item in (feed_units or []) if isinstance(item, dict)]
    total = len(units or [])
    ledgers = []
    for index in range(total):
        unit_images = []
        if index < len(fu):
            unit_images = [str(item).strip() for item in (fu[index].get("images") or [])
                           if str(item).strip()]
        if unit_images:
            ledgers.append(unit_images)
            continue
        bound = list((groups or [])[index]) if index < len(groups or []) else []
        if total == 1 and rows:
            union = []
            for shot in rows:
                for item in shot.get("images") or []:
                    text = str(item).strip()
                    if text and text not in union:
                        union.append(text)
            ledgers.append(union or bound or None)
            continue
        if len(rows) != total:
            ledgers.append(bound or None)
            continue
        row = rows[index]
        images = [str(item).strip() for item in (row.get("images") or []) if str(item).strip()]
        ledgers.append(images or bound or None)
    return ledgers


def submitted_media_ledgers(spec, units, groups, shots, locks=None):
    """对账用的 media 账 = **每个单元真正挂上的那一组**（按单元覆盖面，不是按索引）。

    ``feed_media_ledgers`` 只有在 ``feed_units`` 齐全时才拿得到每单元 images；而
    ``apply_feed_binding`` 跑在 ``store_stage`` 写 ``feed_units`` **之前**，第一轮存盘时那本账
    还不存在，于是旧写法退回 ``shots[index]``——那是**按索引把封装单元当分镜镜头**，只有
    1:1 时才成立。实测项目 8e7e69131376（8 分镜 / 2 单元）：单元 2/2 拿到的是 S02 的图
    （图1…图5、图10），而它的稿面写的是 图6…图12，R2 当场判「编号与 media 顺序分叉」，
    机检连拦三轮返修、最后带着一份本来能过的稿子升级到人工门。

    覆盖面用 ``seam_ledger.unit_storyboard_images``（提交路径同一个 ``_shot_slices``），
    但取 ``capped=False`` 的那一份：交付配额截断是另一本账（``cap_reference_ids`` 记的
    ``EXT-MAT-01``）。拿收口后的账判编号，会把"镜头确实挂上了第 9 张、只是超过配额"说成
    "P3 没挂"或"编号分叉"，措辞与落点都指错格子（tests/test_gate_consume 那条真事故形状）。
    算不出来（没有分镜行 / 老项目形状）就原样交给 ``feed_media_ledgers`` 的旧口径。

    ``locks`` = 路线身份：``_shot_slices`` 要按这条路线的单段上限重切分镜（happywan-45 是
    45 秒）。不给就只能按默认包 30 秒切，组数与封装单元对不上，对不出每单元的 media。
    """
    stored = [item for item in (spec.get("feed_units") or []) if isinstance(item, dict)]
    try:
        from end.seam_ledger import unit_storyboard_images

        fresh = unit_storyboard_images(
            spec, len(units), locks=locks or spec.get("locks"), capped=False
        )
    except Exception:                       # noqa: BLE001 - 拿不到就落旧口径，不换判据
        fresh = None
    if fresh and len(fresh) == len(units):
        return [{"images": list(ids or [])} for ids in fresh]
    return stored


def apply_feed_binding(spec, locks=None):
    """Point each feed unit at the asset stills it actually names.

    Real storyboard rows keep their own prompts and 资产栏 images. Packed
    unit text stays on ``feed``. A placeholder or empty canvas still receives
    one shot per unit, because there is no storyboard row to keep.

    S4之三：绑完顺手做一次**编号 ↔ media 顺序对账**（``audit_feed_numbering``）。结果只进
    看板产物 ``packing_failures``（source = ``board_numbering``）+ 一条 WARNING，
    **不改 media、不改正文、不重排素材**——违反的是稿子那侧的账，修它要走封装返修（owner=feed）。

    ``locks`` = 路线身份（``locks.json`` 那份）。盘上的 ``spec`` 从不带 ``locks``，所以不显式
    传进来时这一层只能按默认包算：单段上限按 30 秒重切分镜（对不出每单元 media）、
    参考素材配额按 8 张（happywan-45 是 20）——编号对账和配额都被算成别的路线。
    """
    spec = dict(spec or {})
    locks = locks or spec.get("locks")
    assets = [item for item in (spec.get("assets") or []) if isinstance(item, dict)]
    feed, groups = bind_feed_document(spec.get("feed") or "", assets)
    if not groups:
        return spec
    spec["feed"] = feed
    current = [shot for shot in (spec.get("shots") or []) if isinstance(shot, dict)]
    units = delivery_units(feed)
    mine = audit_feed_numbering(units, feed_media_ledgers(units, groups, current,
                                                          feed_units=submitted_media_ledgers(
                                                              spec, units, groups, current,
                                                              locks=locks)),
                                context=feed, assets=assets,
                                route=locks if isinstance(locks, dict) else spec.get("model"))
    record_packing_failures(spec, mine, NUMBERING_SOURCE)
    warn_packing_failures(mine, "参考素材编号与 media 顺序不一致（看板只记账：不重排素材、不改正文）")
    if current and not shots_are_placeholder(current):
        return spec
    shots = []
    for index, ids in enumerate(groups):
        shot = dict(current[index]) if index < len(current) else {}
        if not shot.get("id"):
            shot["id"] = "S%02d" % (index + 1)
        if ids:
            shot["images"] = list(ids)
        if index < len(units) and units[index].strip():
            shot["prompt"] = units[index].strip()
        shots.append(shot)
    if len(current) > len(groups):
        shots.extend(dict(shot) for shot in current[len(groups) :])
    spec["shots"] = shots
    return spec


# ---------------------------------------------------------------- 提示词契约登记（编号对账）
# 正文留在 audit_reference_numbering 各判据处；闭环测试在 tests/test_hint_contracts_packing.py。
_WHERE = "end/board_shots.py:audit_reference_numbering"
for _contract in (
    HintContract("board.numbering.divergence", _WHERE,
                 promises=("media 顺序", "位置序", "素材接线单"),
                 forbids=("本层自动重排素材",),
                 note="R2 出路在 media/接线单侧（重排行序或按位置重编号）；只改稿面散文不清 R2。见回报。"),
    HintContract("board.numbering.cross_class", _WHERE,
                 promises=("从 1 重新起", "第 k 项"),
                 note="R3 每类各自从 1 起，没有「图5、视频6」连号。"),
    HintContract("board.numbering.unknown_asset", _WHERE,
                 promises=("回 P3 补这张资产", "删掉这条引用"),
                 forbids=("只把稿面编号改成别的数字去迁就 media 位置",),
                 note="R1 图册里也没这一号 = 发明了不存在的素材。"),
    HintContract("board.numbering.truncated", _WHERE,
                 promises=("减到", "ui.ref_slots", "换配额更高的路线"),
                 forbids=("本层替你夹素材", "替你改编号"),
                 note="R1 稿面引用越交付配额 → 减引用或换路线，本层不夹。"),
    HintContract("board.numbering.unmounted", _WHERE,
                 promises=("回 P3 分镜把它挂进", "改成实际挂上的"),
                 forbids=("只把稿面编号改成别的数字去迁就 media 位置",),
                 note="R1 图册里有、镜头没挂 → 回 P3 挂或改稿面引用。实测项目 79e5e6284835 真分叉。"),
    HintContract("board.numbering.order", _WHERE,
                 promises=("按 media 顺序改写引用行",), forbids=("本层重排 media",),
                 note="R4 提及序倒挂，机检侧渲染成 WARN（REF-ORDER 未登记进 GATE_CODES），不拦人。"),
):
    register(_contract)
del _contract
