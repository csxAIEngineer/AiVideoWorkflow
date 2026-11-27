"""Missing-slot detection and refill for folded stage skeletons.

Moved verbatim from Agents/workers/skeleton_fold.py (AR-07, batch 4, refill
cluster). Helpers that still live in skeleton_fold are imported lazily inside
each function so internal calls keep resolving through the old module
namespace (patch compatibility) and no import cycle is created.
"""

import re


_LABEL_LINE = re.compile(r"^(.+?)\s*[:：]\s*(.*)$")
LEFTOVER_LABEL_NOTE = "可能只是标签没对上"


def unmatched_specialist_partials(task, folded, partials):
    """Specialist bodies (or leftover lines) that were not stamped into the fold.

    Label mismatch is the expected case: the body is still useful, but the
    slot name did not match the skeleton.
    """
    from Agents.workers.skeleton_fold import _note_as_markdown
    del task  # the folded draft already reflects this task's slot names
    folded_lines = _folded_line_index(folded)
    leftovers = []
    for item in partials or []:
        skill = ""
        if isinstance(item, dict):
            skill = str(item.get("skill") or "")
        unused = _unused_note_text(_note_as_markdown(item), folded_lines)
        if unused:
            leftovers.append({"skill": skill, "text": unused})
    return leftovers


def fold_has_empty_slots(folded, task=""):
    """True when the folded skeleton still has an unfilled slot."""
    from Agents.workers.skeleton_fold import _feed_has_empty_slots, _feed_units
    text = str(folded or "")
    if "【填写" in text:
        return True
    if str(task or "") == "feed" or _feed_units(text):
        return _feed_has_empty_slots(text)
    return False


_STORY_CONTRACT_FIELDS = ("动作", "景别机位")
_STORY_OPTIONAL_FILL = ("旁白",)
_STORY_SLOT_LINE = re.compile(
    r"^(动作|景别机位|时长|资产|对白|旁白|画面层|声景)\s*[:：]\s*(.*)$"
)
_REFILL_SYSTEM = (
    "只补还空着的槽。只返回漏掉的内容，不要重写已经盖上的栏，不要另写一份完整稿。"
    "填上去之后必须满足故事一致性、人物一致性、逻辑合理。"
)


def missing_contract_slots(task, folded):
    """Official slots the gate still needs after fold, as ``(unit, field)`` pairs.

    Storyboard expands a filled 画面层 into 动作/景别机位 before checking.
    Packing lists official Wan fields that are still empty.
    """
    task = str(task or "").strip()
    if task == "storyboard":
        return _storyboard_missing_slots(folded)
    if task == "feed":
        return _feed_missing_slots(folded)
    return []


def missing_slot_refill_system(task=""):
    """System prompt for a missing-slot refill, not a whole-draft merge."""
    del task
    return _REFILL_SYSTEM


def missing_slot_refill_prompt(task, folded, missing, leftovers=None):
    """Ask the model to return only the missing slot contents."""
    del task
    blocks = ["漏掉的槽："]
    for unit, field in missing or []:
        blocks.append("%s %s" % (unit, field))
    unit_labels = {str(unit).strip() for unit, _field in missing or []}
    if len(unit_labels) > 1 and all(label.startswith("单元") for label in unit_labels):
        blocks.extend([
            "",
            "涉及多个单元时，按【封装单元 N/M】标题分段返回，每段只写该单元漏掉的栏；"
            "也可写成「单元N 栏名：正文」。不要只回第一个单元。",
        ])
    blocks.extend([
        "",
        "只返回漏掉的内容，不要重写已经盖上的栏。",
        "填上去之后必须满足故事一致性、人物一致性、逻辑合理。",
    ])
    leftover_blocks = []
    for item in leftovers or []:
        if isinstance(item, dict):
            body = str(item.get("text") or "").strip()
            skill = str(item.get("skill") or "")
        else:
            body = str(item or "").strip()
            skill = ""
        if not body:
            continue
        if skill:
            leftover_blocks.extend(["", "## %s" % skill, body])
        else:
            leftover_blocks.extend(["", body])
    if leftover_blocks:
        blocks.extend(["", "可参考的专员正文（可能只是标签没对上）："] + leftover_blocks)
    if str(folded or "").strip():
        blocks.extend(["", "已盖上的骨架：", str(folded).rstrip()])
    return "\n".join(blocks)


def apply_missing_slot_refill(task, folded, refill_raw):
    """Stamp refill values into empty contract slots; keep already-filled locks."""
    from Agents.workers.skeleton_fold import _fold_feed, _json_object, folded_merge_output
    task = str(task or "").strip()
    if not str(folded or "").strip():
        return refill_raw
    refill_text = _draft_from_merge_raw(task, refill_raw)
    if task == "storyboard":
        draft = _stamp_storyboard_missing_slots(folded, refill_text)
        return folded_merge_output(task, draft)
    if task == "feed":
        from Agents.workers.feed.wan_format import is_wan_shaped
        from Agents.workers.feed.extract import _has_official_field_line

        if not is_wan_shaped(refill_text) and (
            _json_object(refill_text) is not None or _has_official_field_line(refill_text)
        ):
            # Leftover H3 or bare-JSON refill bodies stay intact for apply_packing_plan.
            return refill_raw
        draft = _fold_feed(folded, [refill_text])
        return folded_merge_output(task, draft or folded)
    return folded


def _storyboard_field_map(body):
    from Agents.workers.skeleton_fold import _filled
    fields = {}
    for line in str(body or "").splitlines():
        match = _STORY_SLOT_LINE.match(line.strip())
        if match and match.group(1) not in fields:
            fields[match.group(1)] = match.group(2).strip()
    layer = fields.get("画面层")
    if _filled(layer):
        from Agents.workers.storyboard_skeleton import _split_picture_layer
        action, camera = _split_picture_layer(layer)
        if action and not _filled(fields.get("动作")):
            fields["动作"] = action
        if camera and not _filled(fields.get("景别机位")):
            fields["景别机位"] = camera
    return fields


def _storyboard_missing_slots(folded):
    from Agents.workers.skeleton_fold import _filled, _storyboard_sections
    missing = []
    for shot_id, body in _storyboard_sections(folded):
        fields = _storyboard_field_map(body)
        for name in _STORY_CONTRACT_FIELDS:
            if not _filled(fields.get(name)):
                missing.append((shot_id, name))
        for name in _STORY_OPTIONAL_FILL:
            if name in fields and not _filled(fields.get(name)):
                missing.append((shot_id, name))
    return missing


def _feed_missing_slots(folded):
    from Agents.workers.skeleton_fold import _feed_units, _wan_field_empty
    missing = []
    for unit in _feed_units(folded):
        label = "单元%s" % unit["index"]
        for name, _header, body in unit["fields"]:
            if _wan_field_empty(name, body):
                missing.append((label, name))
    return missing


def _expand_picture_layer_fills(fills):
    from Agents.workers.skeleton_fold import _filled
    from Agents.workers.storyboard_skeleton import _split_picture_layer

    for (shot_id, name), value in list(fills.items()):
        if name != "画面层" or not _filled(value):
            continue
        action, camera = _split_picture_layer(value)
        if action:
            fills.setdefault((shot_id, "动作"), action)
        if camera:
            fills.setdefault((shot_id, "景别机位"), camera)


def _stamp_storyboard_missing_slots(folded, refill_text):
    from Agents.workers.skeleton_fold import _apply_storyboard_fills, _storyboard_already_filled, _storyboard_note_fills, _storyboard_sections
    sections = _storyboard_sections(folded)
    if not sections:
        return str(folded or "")
    shot_ids = [shot_id for shot_id, _body in sections]
    already = _storyboard_already_filled(sections)
    fills = _storyboard_note_fills([refill_text], shot_ids, already)
    _expand_picture_layer_fills(fills)
    return _apply_storyboard_fills(folded, fills)


def leftover_merge_blocks(folded, leftovers):
    """User-facing note so merge maps unmatched bodies into empty slots."""
    blocks = [
        "已经按对上的标签盖进骨架。下面没盖上的专员正文可能只是标签没对上，"
        "请映射到还空着的槽，不要改已经盖上的锁栏。",
    ]
    if str(folded or "").strip():
        blocks.extend(["", "已盖上的骨架：", str(folded).rstrip()])
    if leftovers:
        blocks.extend(["", "没盖上的专员正文（可能只是标签没对上）："])
        for item in leftovers:
            skill = str(item.get("skill") or "")
            body = str(item.get("text") or "").strip()
            if not body:
                continue
            if skill:
                blocks.extend(["", "## %s" % skill, body])
            else:
                blocks.extend(["", body])
    return "\n".join(blocks)


def apply_merge_to_empty_slots(task, folded, merge_raw):
    """Keep already-stamped fold slots; copy merge fills only into empty ones."""
    from Agents.workers.skeleton_fold import _feed_units, _fold_feed, folded_merge_output
    task = str(task or "").strip()
    if not str(folded or "").strip():
        return merge_raw
    merge_text = _draft_from_merge_raw(task, merge_raw)
    if task == "storyboard":
        draft = _fill_empty_storyboard_slots(folded, merge_text)
        return folded_merge_output(task, draft)
    if task == "feed":
        if not _feed_units(merge_text):
            # Informal or JSON merge bodies stay intact for apply_packing_plan.
            return merge_raw
        draft = _fold_feed(folded, [merge_text])
        return folded_merge_output(task, draft)
    return merge_raw


def _folded_line_index(folded):
    found = set()
    for line in str(folded or "").splitlines():
        raw = line.strip()
        if not raw:
            continue
        found.add(raw)
        match = _LABEL_LINE.match(raw)
        if match:
            found.add("%s：%s" % (match.group(1).strip(), match.group(2).strip()))
    return found


def _unused_note_text(note, folded_lines):
    unused = []
    for line in str(note or "").splitlines():
        raw = line.strip()
        if not raw:
            if unused and unused[-1] != "":
                unused.append("")
            continue
        match = _LABEL_LINE.match(raw)
        normalized = "%s：%s" % (match.group(1).strip(), match.group(2).strip()) if match else raw
        if raw in folded_lines or normalized in folded_lines:
            continue
        unused.append(line.rstrip())
    return "\n".join(unused).strip()


def _draft_from_merge_raw(task, raw):
    from Agents.workers.skeleton_fold import _FIELDS, _json_object
    text = str(raw or "").strip()
    data = _json_object(text)
    field = _FIELDS.get(task)
    if isinstance(data, dict):
        if field:
            value = data.get(field)
            if isinstance(value, str) and value.strip():
                return value
        for key in ("storyboard", "feed", "script", "image_prompts", "text"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return text


def _fill_empty_storyboard_slots(folded, merge_text):
    from Agents.workers.skeleton_fold import _STORY_FILL, _STORY_HEAD, _filled, _storyboard_sections
    fills = {}
    current = None
    for line in str(merge_text or "").splitlines():
        heading = _STORY_HEAD.match(line.strip())
        if heading:
            current = heading.group(1).strip()
            continue
        if not current:
            continue
        field = _STORY_FILL.match(line.strip())
        if field and _filled(field.group(2)):
            fills[(current, field.group(1))] = field.group(2).strip()
    sections = _storyboard_sections(folded)
    if not sections:
        return str(folded or "")
    blocks = []
    for shot_id, body in sections:
        lines = []
        for line in str(body or "").splitlines():
            field = _STORY_FILL.match(line.strip())
            key = (shot_id, field.group(1)) if field else None
            if key and not _filled(field.group(2)) and key in fills:
                lines.append("%s：%s" % (field.group(1), fills[key]))
            else:
                lines.append(line)
        blocks.append("\n".join(lines).strip())
    return "\n\n".join(block for block in blocks if block) + "\n"
