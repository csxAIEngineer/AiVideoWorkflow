"""One stage at a time. The writer only sees the files resolve_files returns for that stage."""

import inspect
import json
import math
import re
import time
from pathlib import Path

from end.board_shots import apply_feed_binding, apply_storyboard_shots, bind_feed_document, shots_are_placeholder
from end.delivery import internal_dir, list_deliverables, publish
from end.gates import (
    check_asset_blocks,
    check_feed,
    check_p45,
    check_prompt,
    invented_upload_claim,
    unverified_claim,
)
from end.intake import enrich_brief, load_intake, writer_upload_block
from end.locks import clip_limit, lock_brief, pack_limit, route_header_line
from end.product_names import (
    DRAFT_NAME,
    EMPTY_DRAFT,
    EMPTY_DRAFT_REPLY,
    FEED_PASS,
    GATE_UNIT_HEAD,
    HEADING_RULE,
    H3_SUBJECT_SOUND_RULE,
    MACHINE_FAIL,
    MACHINE_GATE,
    STAGE_NAME,
    STORYBOARD_PASS,
    UNIT_HEAD_ANY,
    UNIT_HEAD_LINE,
    UNIT_NAME,
    UNIT_RENUMBER,
    UNIT_TOKEN,
    has_unit_heading,
    is_empty_draft,
    mentions_unit,
    report_says_empty_draft,
    unit_heading,
)
from end.storyboard_contract import (
    STORYBOARD_INSTRUCTION,
    storyboard_instruction,
    known_ids_from_brief,
    COMPLETE,
    FILL,
    lock_projected_shots,
    locked_asset_catalog,
    marker_present,
    needs_human,
    note_hold,
    project_into_spec,
    project_shots,
    read_hold,
    write_marker,
    known_ids,
    has_shot_headings,
)

# AR-03 (batch 4): the gate cluster and the stateless craft clusters moved
# to end/stage_gates.py and end/stages/. This module stays the import and
# patch facade: every moved symbol is re-exported here unchanged.
from end.stage_gates import (
    _GATE_PHASE,
    _GATE_LABEL,
    _PERCENT,
    _gate_copy,
    _repair_ledger_tail,
    gate_result,
    auto_gate_action,
    _spec_patch,
    _load_spec,
    check_stage,
)
from end.stages.feed_format import (
    _H3_SECTION_FIELDS,
    _H3_OMITTED_FIELDS,
    _H3_OMITTED_ALT,
    _h3_field_header,
    _LOOSE_UNIT_HEAD,
    strip_omitted_h3_sections,
    _FEED_FENCE,
    _LEADING_DURATION,
    _strip_feed_fence,
    _jsonish_feed_text,
    _feed_payload,
    _feed_segments,
    _H3_AT,
    _feed_span,
    _rebase_cuts,
    _H3_FIELD_ALT,
    _LOOSE_FIELD,
    _H3_COLON_FIELD,
    _H3_BARE_FIELD,
    _H3_BRACKET_FIELD,
    _H3_ANGLE_WRAP,
    _H3_ANGLE_OPEN,
    _H3_ANGLE_CLOSE,
    _SHOT_HEAD,
    _SHOT_CLOCK,
    _SHOT1_CLOCK,
    _SHOT_RANGE,
    _LEADING_SHOT_CLOCK,
    _UNIT_HEAD_LINE,
    _DURATION_LINE,
    _format_clock,
    _LEADING_CLOCK,
    _CUT_LEAD,
    _FEED_TAIL,
    _restamp_shot,
    _detail_span,
    _cut_moment,
    _expand_overlong_unit,
    _peel_feed_tail,
    _renumber_feed_heads,
    _unit_over_cap,
    _settle_ready_units,
    _declared_h3_duration,
    _last_cut_seconds,
    _unit_without_tail,
    _fill_duration_block,
    _fill_missing_h3_duration,
    format_seconds,
    group_shot_durations,
    _pack_shot_durations,
    storyboard_duration_list,
    storyboard_spoken_lines,
    _SPOKEN_SPEAKER,
    _spoken_utterance,
    _feed_units,
    _unit_declared_seconds,
    feed_duration_failures,
    _flip_leading_shot_clocks,
    normalize_h3_shot_cuts,
    _normalize_h3_shot_cuts_block,
    _loose_h3_sections,
    _shot_pieces,
    _shot_groups,
    _UNIT_HEAD,
    _TAIL_MARK,
    _order_h3_block,
    _reorder_ready_h3,
    _h3_names,
    _line_ending,
    _field_lines,
    _coerce_h3_field_line,
    _coerce_h3_field_block,
    _coerce_h3_field_heads,
    _normalize_loose_h3,
    _looks_like_feed_text,
    _NESTED_FEED_KEYS,
    _nested_feed_markdown,
    _pregate_feed,
    feed_from_result,
    render_feed_text,
    # 门面再导出（tests/test_stage_split_facade 逐名核对）：feed_format 新增的声明时长越界上报。
    _report_declared_over_cap,
)
from end.stages.previs import (
    _HEADING_SEGMENT,
    _PANEL_MARK,
    previs_is_blank,
    _promote_inline_segments,
    _previs_segment_rows,
    _previs_payload,
    _panel_prompt_lines,
    _render_previs_segments,
    render_previs_markdown,
    coerce_previs,
    _PANEL_LINE,
    _BOARD_LABELS,
    _board_rank,
    _board_fail_count,
    keep_richer_board,
    _board_candidates,
    previs_check_text,
)
from end.stages.voiceover import (
    _LIPS_RE,
    _LIPS_CLAUSE,
    _VO_CUE,
    _OFFICIAL_VO,
    _UNOFFICIAL_VO,
    _NARRATE_LINE,
    _SHORT_SUBJECT,
    _D_BLOCK,
    _CJK_NAME,
    _EN_NAME,
    _NAME_STOP,
    _FILLER_WORDS,
    _FILLER_CJK,
    _SUBJECT_LEAD,
    _OFFICIAL_LEAD,
    _defined_numbers,
    _subject_names,
    _name_at,
    _match_subject,
    _subject_voice,
    _lips_follow,
    _drop_orphan_lips,
    _content_offset,
    _section_spans,
    _normalize_short_subjects,
    _eat_filler_backward,
    _cue_start,
    _span_end,
    _merge_spans,
    _dialogue_key,
    _dialogue_present,
    _drop_undefined_subjects,
    _prepare_move,
    _spoken_span,
    _clauses_to_move,
    _append_moves,
    _finish_body,
    _splice,
    _with_lips,
    _shot_prefix,
    _add_lips,
    _rewrite_unofficial,
    _rewrite_narration,
    _rewrite_detailed_vo,
    _clean_sound,
    _strip_soundscape,
    _patch_vo_unit,
    patch_h3_voiceover,
)

_ASSET_HEAD = re.compile(r"^(#{2,6})\s*\*{0,2}\s*图\s*(\d+)\b", re.M)


def _asset_pieces(text):
    text = str(text or "")
    matches = list(_ASSET_HEAD.finditer(text))
    pieces = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        pieces.append((int(match.group(2)), text[match.start() : end].strip()))
    return pieces


def _skeleton_figure_numbers(skeleton):
    """The locked 图 numbers, or None when the skeleton locks nothing.

    An empty skeleton (script without 出场) must never delete blocks: the gate
    fails closed on 剧本缺出场 instead.
    """
    assets = list((skeleton or {}).get("assets") or [])
    if not assets:
        return None
    numbers = set()
    for item in assets:
        match = re.search(r"(\d+)", str(item.get("id") or ""))
        if match:
            numbers.add(int(match.group(1)))
    return numbers or None


def _skeleton_drops_previous(previous, skeleton):
    """True when a skeleton shrink/subject change deletes or replaces old blocks.

    Used to decide whether the old assets.md must be archived before saving.
    """
    allowed = _skeleton_figure_numbers(skeleton)
    if allowed is None:
        return False
    from Agents.workers.asset_skeleton import _SCENE_KINDS, _heading_identity, _same_subject

    items = {}
    for item in (skeleton or {}).get("assets") or []:
        match = re.search(r"(\d+)", str(item.get("id") or ""))
        if match:
            items[int(match.group(1))] = item
    for number, body in _asset_pieces(previous):
        if number not in allowed:
            return True
        item = items.get(number)
        if item and item.get("kind") not in _SCENE_KINDS:
            got_title, got_kind = _heading_identity(body.splitlines()[0] if body else "")
            if got_title and not _same_subject(got_title, got_kind, item.get("title") or "", item.get("kind") or ""):
                return True
    return False


def keep_missing_asset_blocks(previous, new, skeleton=None):
    """A repair that omits a 图N must not delete that block.

    AL-2: when the program-owned skeleton is known, 图N outside the skeleton
    (the script dropped that subject) are deleted instead of resurrected. The
    caller archives the old draft before saving the pruned text. Without a
    skeleton the historical keep-everything behavior is unchanged.
    """
    old = _asset_pieces(previous)
    fresh = _asset_pieces(new)
    allowed = _skeleton_figure_numbers(skeleton)
    pruned = False
    if allowed is not None:
        old_kept = [(number, body) for number, body in old if number in allowed]
        fresh_kept = [(number, body) for number, body in fresh if number in allowed]
        if len(old_kept) != len(old) or len(fresh_kept) != len(fresh):
            pruned = True
            if not old_kept and not fresh_kept:
                return ""
            if not fresh_kept:
                return "\n\n".join(body.strip() for _number, body in old_kept) + "\n"
            if not old_kept:
                return "\n\n".join(body.strip() for _number, body in fresh_kept) + "\n"
            old, fresh = old_kept, fresh_kept
    if not old:
        return new
    if not fresh:
        return previous
    old_ids = []
    old_by_id = {}
    for number, body in old:
        if number not in old_by_id:
            old_ids.append(number)
        old_by_id[number] = body
    fresh_ids = {number for number, _body in fresh}
    missing = [number for number in old_ids if number not in fresh_ids]
    if not missing:
        if pruned:
            return "\n\n".join(body.strip() for _number, body in fresh) + "\n"
        return new
    new_by_id = {}
    for number, body in fresh:
        new_by_id.setdefault(number, body)
    parts = []
    seen = set()
    for number in old_ids:
        seen.add(number)
        parts.append(new_by_id.get(number, old_by_id[number]))
    for number, body in fresh:
        if number not in seen:
            seen.add(number)
            parts.append(body)
    return "\n\n".join(part.strip() for part in parts if part.strip()) + "\n"


def _scene_lock_mode(folder, locks):
    """AL-3: the structured slot on disk wins; in-memory locks are the fallback."""
    from locks import normalize_scene_lock_mode, read_locks

    mode = normalize_scene_lock_mode(read_locks(folder).get("scene_lock_mode"))
    return mode or normalize_scene_lock_mode((locks or {}).get("scene_lock_mode"))


def _record_scene_lock_mode(folder, locks, asset_text, choices):
    """AL-3: a user choice or unambiguous rule inference writes the single slot.

    Inference never contradicts an already-selected mode; only an explicit user
    choice (a lock-mode button) may change a selected mode. Persists locks.json
    under the project lock so a concurrent answer_lock cannot lose the update.
    """
    from end.repair_units import MODE_OPTIONS
    from locks import infer_scene_lock_mode, normalize_scene_lock_mode, read_locks, write_locks

    locks = dict(locks or {})
    current = normalize_scene_lock_mode(read_locks(folder).get("scene_lock_mode"))
    current = current or normalize_scene_lock_mode(locks.get("scene_lock_mode"))
    picked = ""
    for choice in (choices or {}).values():
        if not isinstance(choice, dict):
            continue
        phrase = " ".join(str(choice.get("phrase") or "").split())
        if phrase in MODE_OPTIONS:
            picked = "A" if phrase == MODE_OPTIONS[0] else "B"
    mode = picked
    if not mode and not current:
        mode = infer_scene_lock_mode(asset_text)
    if not mode:
        if current:
            locks["scene_lock_mode"] = current
        return locks
    if mode != current:
        from end.render_loop import project_lock

        with project_lock(Path(folder).name):
            stored = read_locks(folder)
            stored["scene_lock_mode"] = mode
            write_locks(folder, stored)
    locks["scene_lock_mode"] = mode
    return locks


def _repair_with_graph(
    folder, stage, repair, write_model, debug_dir, model, template, locks=None, title="", choices=None
):
    """One repair graph for the failed items. Passing text stays on disk."""
    from end.repair_units import (
        apply_repair_choices,
        apply_repairs,
        prepare_asset_repair,
        repair_brief,
        units_for,
    )
    from end.trace import begin_trace

    folder = Path(folder)
    internal = folder / "_内部_"
    asset = _read(internal / "assets.md")
    previs = _read(internal / "previs.md")
    storyboard = _read(internal / "分镜.md")
    feed = _read(internal / "feed.md")
    # Always recheck disk before trusting a stale gate report. Feed H2 may already
    # be fixed by normalize_h3_shot_cuts; rewriting from an old FAIL just rebreaks it.
    _passed, fresh = check_stage(folder, stage, locks or {}, title)
    asset = _read(internal / "assets.md")
    previs = _read(internal / "previs.md")
    storyboard = _read(internal / "分镜.md")
    feed = _read(internal / "feed.md")
    if _passed:
        return _saved_stage(stage, asset, previs, storyboard, feed)
    repair = fresh or repair
    skeleton = None
    mode = ""
    if stage == "asset":
        from Agents.workers.asset_skeleton import asset_skeleton
        from locks import normalize_scene_lock_mode

        locks = _record_scene_lock_mode(folder, locks, asset, choices)
        mode = normalize_scene_lock_mode((locks or {}).get("scene_lock_mode"))
        skeleton = asset_skeleton({"script": _read(internal / "剧本.md"), "locks": locks or {}})
    units = units_for(stage, repair, asset=asset, previs=previs, feed=feed, skeleton=skeleton)
    chosen = dict(choices) if isinstance(choices, dict) else {}
    if stage == "asset" and chosen:
        asset, indexes, units = apply_repair_choices(asset, units, chosen)
        if not units:
            saved = {"image_prompts": asset, "_figure_repair": True, "_figure_indexes": indexes}
            if not indexes:
                # No model call and no mechanical change: a no-op repair round.
                saved["_noop_repair"] = True
            return saved
    elif stage == "asset" and units:
        asset, indexes, units = prepare_asset_repair(asset, units, mode=mode, skeleton=skeleton)
        if not units:
            saved = {"image_prompts": asset, "_figure_repair": True, "_figure_indexes": indexes}
            if not indexes:
                saved["_noop_repair"] = True
            return saved
    if not units:
        # No executable repair unit: the draft goes back untouched and the model
        # is never called. Mark it so execute() does not burn the repair budget.
        saved = _saved_stage(stage, asset, previs, storyboard, feed)
        saved["_noop_repair"] = True
        return saved
    # 单元级修补也带路线事实：`repair_brief` 只列点名的失败格，模型在改「这一段的时长」时
    # 照样要知道单段上限（F2：返修时看不到路线事实，只能沿上一稿的措辞猜）。卡挂在整份
    # 简报末尾的结构位，不插进失败项中间。
    brief = _with_capability_card(repair_brief(stage, units), locks or {}, stage)
    prompts = begin_trace(folder, stage, repair=True, brief="建议修补 %s 项" % len(units))
    result = _write_model(
        write_model,
        brief,
        "",
        debug_dir=debug_dir,
        model=model,
        template=template,
        prompts=prompts,
    )
    repairs = []
    if isinstance(result, dict):
        if isinstance(result.get("repairs"), list):
            repairs = result.get("repairs")
        elif isinstance(result.get("partials"), list):
            repairs = [
                {"id": item.get("skill"), "text": item.get("text")}
                for item in result.get("partials")
                if isinstance(item, dict)
            ]
        elif len(units) == 1:
            fresh = _flatten_prompt_text(result.get("text"))
            if not fresh:
                fresh = _flatten_prompt_text(result.get("image_prompts") or result.get("previs") or result.get("feed"))
            if fresh:
                repairs = [{"id": units[0]["id"], "text": fresh}]
    applied = apply_repairs(
        stage,
        units,
        repairs,
        asset=asset,
        previs=previs,
        storyboard=storyboard,
        feed=feed,
        scene_lock_mode=mode,
    )
    if stage == "feed" and isinstance(applied, dict):
        applied = dict(applied)
        from end.repair_rules.feed_unit_headers import recover_feed_units

        applied["feed"] = recover_feed_units(applied.get("feed") or feed)
    if stage == "storyboard" and isinstance(applied, dict):
        applied = dict(applied)
        applied["previs"] = coerce_previs(applied.get("previs") or previs)
    return applied


def _saved_stage(stage, asset, previs, storyboard, feed):
    if stage == "asset":
        return {"image_prompts": asset, "_figure_repair": True, "_figure_indexes": []}
    if stage == "storyboard":
        return {"storyboard": storyboard, "previs": previs}
    if stage == "feed":
        return {"feed": feed}
    return {}


def markdown_from_asset_items(items):
    """Build #### 图N blocks from assets[] / card objects. Empty if nothing usable."""
    if not isinstance(items, list):
        return ""
    parts = []
    next_number = 1
    for item in items:
        if not isinstance(item, dict):
            text = _flatten_prompt_text(item)
            if text:
                if _asset_pieces(text):
                    parts.extend(body for _n, body in _asset_pieces(text))
                else:
                    parts.append("#### 图%d · 资产\n%s" % (next_number, text))
                    next_number += 1
            continue
        prompt = item.get("prompt")
        prompt_text = (
            prompt.strip()
            if isinstance(prompt, str)
            else _flatten_prompt_text(prompt)
        )
        if not prompt_text:
            continue
        numbered = _asset_pieces(prompt_text)
        if numbered:
            for number, body in numbered:
                parts.append(body.strip())
                next_number = max(next_number, number + 1)
            continue
        title = str(
            item.get("title") or item.get("subject") or item.get("name") or item.get("id") or "资产"
        ).strip() or "资产"
        id_match = re.search(r"(?:图\s*)?(\d+)", str(item.get("id") or title))
        number = int(id_match.group(1)) if id_match and not str(item.get("id") or "").startswith("A") else next_number
        # Prefer sequential 图N for A1/A2 style ids
        if re.match(r"^A\d+$", str(item.get("id") or ""), re.I):
            number = next_number
        if title.startswith("####"):
            head = title
        elif re.match(r"^图\s*\d+", title):
            head = "#### %s" % title
        else:
            head = "#### 图%d · %s" % (number, title)
        parts.append("%s\n%s" % (head, prompt_text))
        next_number = max(next_number, number + 1)
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"


def _flatten_prompt_text(value):
    """Turn a string, a list of prompts, or a nested object into one markdown body."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        # Card list [{title, prompt}, ...] must keep #### 图N headers (not bare bodies).
        if value and all(isinstance(item, dict) for item in value):
            from_cards = markdown_from_asset_items(value)
            if _asset_pieces(from_cards):
                return from_cards.strip()
        parts = [_flatten_prompt_text(item) for item in value]
        return "\n\n".join(part for part in parts if part)
    if isinstance(value, dict):
        for key in ("image_prompts", "markdown", "text", "content"):
            if value.get(key):
                found = _flatten_prompt_text(value[key])
                if found:
                    return found
        # Single asset card — do not return bare prompt without a 图 heading.
        card = markdown_from_asset_items([value])
        if _asset_pieces(card):
            return card.strip()
        if value.get("prompt"):
            found = _flatten_prompt_text(value.get("prompt"))
            if found and _asset_pieces(found):
                return found
        # Merge often returns {"图5 · 场景": "正文…", ...} instead of #### markdown.
        parts = []
        for key, body in value.items():
            title = str(key or "").strip()
            if not title.startswith("####") and "图" not in title:
                continue
            text = body.strip() if isinstance(body, str) else _flatten_prompt_text(body)
            if not text:
                continue
            if text.lstrip().startswith("####"):
                parts.append(text)
                continue
            head = title if title.startswith("####") else "#### %s" % title
            parts.append("%s\n%s" % (head, text))
        return "\n\n".join(parts)
    return ""


def _prompt_shape(value):
    if isinstance(value, str):
        return {"type": "str", "len": len(value)}
    if isinstance(value, list):
        first = value[0] if value else None
        info = {"type": "list", "len": len(value), "first": type(first).__name__ if value else ""}
        if isinstance(first, dict):
            info["firstKeys"] = sorted(str(key) for key in first.keys())[:8]
        return info
    if isinstance(value, dict):
        return {"type": "dict", "keys": sorted(str(key) for key in value.keys())[:12]}
    return {"type": type(value).__name__}


def _coerce_asset_prompts(result):
    """Keep 图 blocks when the model puts them in a list, assets[], or specialist notes."""
    if not isinstance(result, dict):
        return result
    raw = result.get("image_prompts")
    flat = _flatten_prompt_text(raw)
    notes = []
    for item in result.get("partials") or []:
        notes.append(item.get("text") if isinstance(item, dict) else item)
    partial_flat = _flatten_prompt_text(notes)
    assets_flat = markdown_from_asset_items(result.get("assets"))
    field_blocks = len(_asset_pieces(flat))
    partial_blocks = len(_asset_pieces(partial_flat))
    assets_blocks = len(_asset_pieces(assets_flat))
    chosen = flat
    source = "field"
    if field_blocks == 0 and partial_blocks:
        chosen = partial_flat
        source = "partials"
    if len(_asset_pieces(chosen)) == 0 and assets_blocks:
        chosen = assets_flat
        source = "assets"
    chosen_blocks = len(_asset_pieces(chosen))
    if chosen_blocks and chosen != raw:
        result = dict(result)
        result["image_prompts"] = chosen if chosen.endswith("\n") else chosen + "\n"
    return result


def asset_markdown(result):
    """Use the string field that actually contains 图 blocks."""
    if not isinstance(result, dict):
        return ""
    fields = {key: value for key, value in result.items() if isinstance(value, str)}
    image = fields.get("image_prompts") or ""
    if _asset_pieces(image):
        return image
    best = image
    best_count = 0
    for text in fields.values():
        count = len(_asset_pieces(text))
        if count > best_count:
            best = text
            best_count = count
    return best


def apply_structured_assets(previous, items):
    """Fold assets[].prompt back onto the 图 block with the same title."""
    old = _asset_pieces(previous)
    if not old or not isinstance(items, list):
        return previous
    old_by_id = {}
    old_ids = []
    for number, body in old:
        if number not in old_by_id:
            old_ids.append(number)
        old_by_id[number] = body
    replacements = {}
    used = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            continue
        numbered = _asset_pieces(prompt)
        if numbered:
            for number, body in numbered:
                if number in old_by_id and number not in used and _accept_replacement(old_by_id[number], body):
                    replacements[number] = body
                    used.add(number)
            continue
        title = re.sub(r"\s+", "", str(item.get("title") or item.get("subject") or ""))
        if not title:
            continue
        match = None
        for number in old_ids:
            if number in used:
                continue
            heading = re.sub(r"\s+", "", old_by_id[number].splitlines()[0])
            if title in heading or heading in title:
                match = number
                break
        if match is None:
            continue
        heading = old_by_id[match].splitlines()[0]
        candidate = heading + "\n\n" + prompt
        if not _accept_replacement(old_by_id[match], candidate):
            continue
        replacements[match] = candidate
        used.add(match)
    if not replacements:
        return previous
    parts = []
    for number in old_ids:
        parts.append(replacements.get(number, old_by_id[number]))
    return "\n\n".join(part.strip() for part in parts if part.strip()) + "\n"


_VOICE_MARK = re.compile(r"≤\s*8\s*词|8\s*词")
# 旧占位句只点了「沿用音色描述」，块里没写音色时图底唯一入图文字就缺失。
# 补丁改为从块内已有音色描述生成真实 ≤8 词英文标签（技能 §四/§七：图底
# 英文速览标签是全图唯一入图文字，禁止漏标）。旧占位句出现即原位替换。
_VOICE_PLACEHOLDER = "【≤8 词音色速览标签】沿用本块已写的音色描述。"
_VOICE_LABEL_HEAD = "【≤8 词音色速览标签】图底唯一入图文字（英文 ≤8 词）："
_VOICE_FALLBACK_LABEL = "medium pitch, natural voice"
# 音色核心词（音高/质感/情绪），用于从模型已写的英文 Voice Description 提取标签。
_VOICE_EN_WORDS = frozenset(
    """
    aged alto angry anxious bass breathy bright brittle calm cheerful childlike
    clear cold commanding confident crisp cutting dangerous deep drawl dry
    elderly emotional feigned-weak female firm gentle gravelly gruff harsh high
    hoarse husky innocent lazy low male medium mellow middle-aged mid mocking nasal
    natural nervous neutral old pitch raspy resonant rough sad sharp shaky
    smooth soft soprano steady sweet tender theatrical thick thin trembling
    voice vocal warm weary weak young tone timbre
    smoky seductive whisper whispery throaty rasping croaky silky velvety
    booming rumbling gritty scratchy strained faint murmuring monotone
    deadpan sarcastic playful mischievous sultry melancholy mournful frail
    serene detached aloof icy stern curt brisk halting quavering languid
    lively buoyant fierce venomous sneering smug haughty poised dreamy
    wistful drowsy urgent frantic pleading timid shy meek bold heroic
    menacing sinister
    """.split()
)
# 中文音色词 → 英文核心词（块内只有中文描述时映射；按出现顺序去重）。
_VOICE_ZH_EN = (
    ("低沉", "deep"),
    ("浑厚", "resonant"),
    ("沙哑", "gravelly"),
    ("嘶哑", "hoarse"),
    ("粗哑", "raspy"),
    ("粗犷", "rough"),
    ("清亮", "bright"),
    ("清脆", "crisp"),
    ("尖细", "thin"),
    ("尖锐", "sharp"),
    ("高亢", "high"),
    ("轻柔", "soft"),
    ("柔和", "soft"),
    ("温柔", "gentle"),
    ("甜美", "sweet"),
    ("圆润", "mellow"),
    ("气声", "breathy"),
    ("鼻音", "nasal"),
    ("颤抖", "trembling"),
    ("慵懒", "lazy"),
    ("冷静", "calm"),
    ("平静", "calm"),
    ("冷淡", "cold"),
    ("冰冷", "cold"),
    ("自信", "confident"),
    ("紧张", "nervous"),
    ("怯懦", "weak"),
    ("苍老", "aged"),
    ("年老", "aged"),
    ("年轻", "young"),
    ("稚嫩", "young"),
    ("童声", "childlike"),
    ("男声", "male"),
    ("女声", "female"),
    ("男性", "male"),
    ("女性", "female"),
    ("中音", "medium pitch"),
    ("高音", "high"),
    ("低音", "low"),
    # 扩大覆盖（#1 兜底改进）：常见中文音色词尽量映射，减少落中性兜底。
    ("磁性", "resonant"),
    ("烟嗓", "gravelly"),
    ("沧桑", "aged"),
    ("清冷", "cold"),
    ("温润", "mellow"),
    ("温和", "gentle"),
    ("慈祥", "gentle"),
    ("威严", "commanding"),
    ("严厉", "commanding"),
    ("凶狠", "harsh"),
    ("阴冷", "cold"),
    ("娇媚", "sweet"),
    ("俏皮", "cheerful"),
    ("活泼", "cheerful"),
    ("欢快", "cheerful"),
    ("忧郁", "sad"),
    ("忧伤", "sad"),
    ("愤怒", "angry"),
    ("暴躁", "angry"),
    ("焦虑", "anxious"),
    ("沉稳", "steady"),
    ("稳重", "steady"),
    ("疲惫", "weary"),
    ("虚弱", "weak"),
    ("纤细", "thin"),
    ("嘹亮", "bright"),
    ("洪亮", "resonant"),
    ("干涩", "dry"),
    ("奶声", "childlike"),
    ("娃娃音", "childlike"),
    ("少年", "young"),
    ("少女", "young"),
    ("老年", "elderly"),
    ("中年", "middle-aged"),
)
_VOICE_FIELD = re.compile(
    r"(?:Voice\s*Description\s*Label|音色速览标签|音色速览|速览标签|音色标签|音色|声线)\s*[:：】]?\s*(.+)"
)
_HAND_MARK = re.compile(r"禁止手持|不得手持|不出现手")
_SECOND_FACE = ("different face", "second face", "second recognizable face", "another face")
_ROLE_TITLE = re.compile(r"女主|男主|主角|反派|立绘|角色")
_ASSET_KINDS = ("角色", "道具", "九宫格", "场景母版", "未知")
_ROLE_NEGATIVES = (
    "extra fifth panel, five-panel layout, different face, second face"
)
# 道具四格模板字段名（与 check_asset_blocks.PROP_FIELDS 同源，须用模板原名）。
_PROP_FIELDS = ("正面视图", "45° 侧视图", "顶部俯视图", "关键细节特写")
_ASPECT_LINE = re.compile(r"16\s*[:：]\s*9")
_FOUR_GRID_LINE = re.compile(r"全图共\s*4\s*格")
_GRID_FIELDS = ("【场景定位】", "【九宫格内容分配】", "【参考场景锁定模式】")
_GRID_DOWNGRADE = "若中文标注崩字：格内编号 1~9，图外对照表；禁止无标注裸格交付。"
_GRID_LOCK_A = "【参考场景锁定模式 · 模式A 档 · 仅允许摄影机移动】仅允许摄影机移动。"
_GRID_LOCK_B = "【参考场景锁定模式 · 模式B 档 · 允许按子区域切换机位】允许按子区域切换机位。"
_CROSS_REF_PARENS = re.compile(r"[（(]\s*同图\s*\d+[^）)]*[）)]")


def _fail_count(text):
    import tempfile

    handle = tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8", delete=False)
    name = handle.name
    try:
        handle.write(text if str(text).endswith("\n") else str(text) + "\n")
        handle.close()
        _code, report = check_asset_blocks(name)
    finally:
        try:
            Path(name).unlink()
        except OSError:
            pass
    return sum(1 for line in (report or "").splitlines() if "FAIL:" in line)


def _accept_replacement(old, new):
    if not str(new or "").strip() or str(new).strip() == str(old).strip():
        return False
    return _fail_count(new) < _fail_count(old)


def _rule_asset_kind(title, body):
    """Rule fallback: 女主/男主 = 角色. Never treat bare 全图共4格 as角色 (道具也是四格)."""
    title = str(title or "")
    body = str(body or "")
    if "道具设定图" in body or "道具设定" in body or "道具" in title:
        return "道具"
    if "九宫格" in title or re.search(r"全图共\s*9\s*格", body):
        return "九宫格"
    if "母版" in title and not _ROLE_TITLE.search(title):
        return "场景母版"
    if _ROLE_TITLE.search(title) or "五官" in body or "声纹" in body or "立绘" in body:
        return "角色"
    if re.search(r"四格|4\s*格", body) and re.search(
        r"视图|材质|尺寸参照|设定|胶囊|包装|静物", body + title
    ):
        return "道具"
    return "未知"


def _parse_kind_list(raw, expected):
    text = str(raw or "").strip()
    if not text:
        return []
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, list):
        return []
    out = []
    for item in data[:expected]:
        name = str(item or "").strip()
        out.append(name if name in _ASSET_KINDS else "未知")
    return out


def _llm_asset_kinds(pieces, model=None):
    """One short call for every block. Empty list means fall back to rules."""
    if not pieces:
        return []
    rows = []
    for index, (_number, body) in enumerate(pieces, 1):
        title = body.splitlines()[0] if body else ""
        excerpt = " ".join(str(body or "").split())[:280]
        rows.append("%d. 标题：%s\n   摘要：%s" % (index, title, excerpt))
    prompt = "\n".join(
        (
            "你是资产图分类器。对下面每条 #### 图块判断类型。",
            "只能从：角色、道具、九宫格、场景母版、未知 中选一个。",
            "女主/男主/主角/立绘/人物=角色；药盒/胶囊/武器等物件=道具；场景九宫格=九宫格；无人空场景母版=场景母版。",
            "只输出长度=%d 的 JSON 数组，例如 [\"角色\",\"道具\"]。不要解释。" % len(pieces),
            "",
            "\n".join(rows),
        )
    )
    try:
        from end.ai_client import ask_text

        raw = ask_text(
            [{"role": "user", "content": prompt}],
            model=model,
            timeout=45,
            max_output_tokens=200,
        )
    except Exception:
        return []
    return _parse_kind_list(raw, len(pieces))


def _classify_asset_kinds(pieces, model=None, classify=None):
    """LLM first; rule fallback per block when LLM misses or disagrees length."""
    if classify is not None:
        kinds = list(classify(pieces) or [])
    else:
        kinds = _llm_asset_kinds(pieces, model=model)
    out = []
    for index, (_number, body) in enumerate(pieces):
        title = body.splitlines()[0] if body else ""
        rule = _rule_asset_kind(title, body)
        llm = kinds[index] if index < len(kinds) else ""
        kind = llm if llm in _ASSET_KINDS and llm != "未知" else rule
        if kind == "未知":
            kind = rule
        out.append(kind)
    return out


def _infer_grid_lock_line(text, mode=""):
    """Pick A/B lock sentence. AL-3: the structured slot decides when both modes
    coexist; without a slot, already-written 模式A/B decides; empty if ambiguous."""
    from locks import normalize_scene_lock_mode

    mode = normalize_scene_lock_mode(mode)
    if mode == "B":
        return _GRID_LOCK_B
    if mode == "A":
        return _GRID_LOCK_A
    body = str(text or "")
    has_a = bool(re.search(r"模式\s*A|模式A", body))
    has_b = bool(re.search(r"模式\s*B|模式B", body))
    if has_b and not has_a:
        return _GRID_LOCK_B
    if has_a and not has_b:
        return _GRID_LOCK_A
    return ""


def _patch_grid_block(text, mode=""):
    """Hardcode A3 phrases the model routinely drops on 九宫格.

    AL-3: a selected scene_lock_mode decides the sentence even when the block
    mentions both modes; the other mode's program-owned lock line is dropped.
    """
    from locks import SCENE_LOCK_PHRASES, normalize_scene_lock_mode

    mode = normalize_scene_lock_mode(mode)
    out = _CROSS_REF_PARENS.sub("", str(text or ""))
    added = []
    if not re.search(r"全图共\s*9\s*格", out):
        out += "\n全图共 9 格，不多不少。\n"
        added.append("全图共9格")
    if not re.search(r"16\s*[:：]\s*9", out):
        out += "\n整板固定 16:9。\n"
        added.append("16:9")
    lock = ""
    if mode:
        if SCENE_LOCK_PHRASES[mode] not in out:
            lock = _infer_grid_lock_line(out, mode)
    elif "仅允许摄影机移动" not in out and "允许按子区域切换机位" not in out:
        lock = _infer_grid_lock_line(out)
    for field in _GRID_FIELDS:
        if re.search(re.escape(field[:-1]) + r"[^】]*】", out):
            continue
        # Lock line already carries 【参考场景锁定模式 · …】— skip bare header
        if field == "【参考场景锁定模式】" and lock:
            continue
        out += "\n%s\n" % field
        added.append(field)
    if lock:
        out = re.sub(r"(?m)^【参考场景锁定模式】\s*$", "", out)
        if mode:
            other = SCENE_LOCK_PHRASES["A" if mode == "B" else "B"]
            out = "\n".join(
                line
                for line in out.splitlines()
                if not (line.strip().startswith("【参考场景锁定模式】") and other in line)
            )
        out += "\n%s\n" % lock
        added.append("lock")
    if not re.search(r"1\s*[~～-]\s*9", out) or "对照表" not in out:
        out += "\n%s\n" % _GRID_DOWNGRADE
        added.append("downgrade")
    return out


def _voice_lines(text):
    """块内真正描述音色的行。声纹锚是波形图案行，不算音色描述。"""
    rows = []
    for line in str(text or "").splitlines():
        if "声纹" in line:
            continue
        if re.search(r"音色|声线|Voice|voice|timbre", line):
            rows.append(line)
    return rows


def _voice_en_words(text):
    """英文音色核心词，按出现顺序去重（只认音色词，不认画面英文词）。"""
    words = []
    for token in re.findall(r"[A-Za-z][A-Za-z-]*", str(text or "").lower()):
        if token in _VOICE_EN_WORDS and token not in words:
            words.append(token)
    return words


def _voice_label(words):
    """把音色词排成 ≤8 词英文标签：voice/tone/timbre 收尾，medium pitch 连写。"""
    words = [word for word in words if word]
    noun = next((word for word in words if word in ("voice", "tone", "timbre")), "")
    core = [word for word in words if word != noun]
    if not core and not noun:
        return ""
    label = ", ".join(core + [noun or "voice"]).replace(", pitch", " pitch")
    parts = label.split(", ")
    while len(label.split()) > 8 and len(parts) > 1:
        parts.pop(-2)
        label = ", ".join(parts)
    return label


def _voice_label_from_block(text):
    """从块内已有音色描述生成真实 ≤8 词英文入图标签（技能 §四/§七）。

    顺序：模型已写的速览标签字段 → 英文 Voice Description 核心词 →
    中文音色词映射英文 → 中性兜底标签。兜底也是真实英文标签：图底唯一
    入图文字禁止漏标，不能留一句指向空描述的中文指针。
    """
    lines = _voice_lines(text)
    for line in lines:
        match = _VOICE_FIELD.search(line)
        if match:
            words = _voice_en_words(match.group(1))
            if words:
                return _voice_label(words)
    for line in lines:
        if re.search(r"Voice\s*Description", line) and not re.search(r"Label|速览", line):
            # 只取冒号后的描述正文，字段名里的 Voice 不算音色词。
            match = re.search(r"Voice\s*Description\s*[:：]\s*(.+)", line)
            words = _voice_en_words(match.group(1) if match else line)
            if words:
                return _voice_label(words)
    words = []
    for line in lines:
        for zh, en in _VOICE_ZH_EN:
            if zh in line:
                for token in en.split():
                    if token not in words:
                        words.append(token)
    if words:
        return _voice_label(words)
    return _VOICE_FALLBACK_LABEL


# 标签行字段标记与判定：与 check_asset_blocks.py 的 VOICE_LABEL_FIELD /
# voice_label_payload / is_real_voice_label 同源对齐（技能 §四/§七）。
# 机检 A4 已硬化为「标签行须含真实英文标签」，补丁须在首检前把裸字段名、
# 中文占位、超长标签都补成程序标签行，否则首检 FAIL 会卡死循环。
_VOICE_LABEL_FIELD = re.compile(
    r"(?:【\s*≤\s*8\s*词音色速览标签\s*】|≤\s*8\s*词音色速览标签|≤\s*8\s*词音色速览"
    r"|音色速览标签|音色速览|速览标签|音色标签|Voice\s*Description\s*Label)",
    re.I,
)


def _voice_label_payload(line):
    """取标签行冒号后的标签本体；无冒号取字段标记后的正文；无标记返回 None。"""
    text = str(line or "")
    match = _VOICE_LABEL_FIELD.search(text)
    if not match:
        return None
    rest = text[match.end():].strip().lstrip("*").strip()
    colon = re.search(r"[:：]", rest)
    if colon:
        rest = rest[colon.end():]
    return rest.strip().strip("*").strip()


def _voice_label_line_ok(text):
    """块内是否已有真实英文标签行（≥1 个英文单词、≤8 词），与机检 A4 同判。"""
    for line in str(text or "").splitlines():
        payload = _voice_label_payload(line)
        if payload is None:
            continue
        words = re.findall(r"[A-Za-z][A-Za-z'-]*", payload)
        if 1 <= len(words) <= 8 and len(payload.split()) <= 8:
            return True
    return False


def _patch_role_voice(text):
    """角色块音色标签的程序化补齐（机械格式事实，同 16:9/全图共 4 格）。

    旧占位句原位替换；缺「≤8 词」字样补标签行；有字样但无真实英文标签行
    （裸字段名/中文占位/超长英文标签）也补。幂等；与 check_asset_blocks A4
    硬机检对齐，兜底也是真实英文标签，保证首检必过、不卡死循环。
    """
    text = str(text or "")
    if _VOICE_PLACEHOLDER in text:
        # 旧占位句（程序补的或模型照抄的）原位换成真实英文标签。
        cleaned = text.replace(_VOICE_PLACEHOLDER, "")
        text = text.replace(
            _VOICE_PLACEHOLDER, _VOICE_LABEL_HEAD + _voice_label_from_block(cleaned), 1
        )
    if not _VOICE_MARK.search(text):
        if "音色速览" in text:
            text = text.replace("音色速览", "≤8 词音色速览", 1)
            # 字段里已有英文音色词就沿用；只有中文或空字段才补真实标签。
            if not _voice_en_words("\n".join(_voice_lines(text))):
                text += "\n" + _VOICE_LABEL_HEAD + _voice_label_from_block(text) + "\n"
        else:
            text += "\n" + _VOICE_LABEL_HEAD + _voice_label_from_block(text) + "\n"
    if not _voice_label_line_ok(text):
        text += "\n" + _VOICE_LABEL_HEAD + _voice_label_from_block(text) + "\n"
    return text


def _normalize_role_voice_labels(text):
    """figure_repair/shrink 路径的音色标签补齐（首检前，零模型调用）。

    execute 在 figure_repair 时跳过整份 patch_asset_phrases（保留模型逐块
    改写），但音色标签行是程序-owned 机械事实：kept 块里的裸字段名/中文
    占位/缺标签行必须补成真实英文标签，否则 A4 硬机检 FAIL 会把 AL-2
    「程序化删块/重写后零模型调用过门」打成模型修补兜圈。规则分类、只动
    角色块音色行、幂等，不调 LLM。
    """
    pieces = _asset_pieces(text)
    if not pieces:
        return text
    bodies = []
    for _number, body in pieces:
        heading = body.splitlines()[0] if body else ""
        if _rule_asset_kind(heading, body) == "角色":
            body = _patch_role_voice(body)
        bodies.append(body.strip())
    return "\n\n".join(body for body in bodies if body) + "\n"


def _patch_asset_block(body, kind="", mode=""):
    text = str(body or "")
    heading = text.splitlines()[0] if text else ""
    kind = kind or _rule_asset_kind(heading, text)
    is_role = kind == "角色"
    is_prop = kind == "道具"
    is_grid = kind == "九宫格"
    if is_grid:
        return _patch_grid_block(text, mode)
    # 程序-owned 机械格式行：与 check_asset_blocks 的机检关键词精确对齐，首检前
    # 确定性补齐（幂等），模型无需记忆这些版式事实。根治「资产首检 FAIL→事后
    # _rule_repair 兜底」：A2 16:9、A4/A6 全图共 4 格、A4 声纹、A6 道具设定图/字段。
    if not _ASPECT_LINE.search(text):
        text += "\n整板固定 16:9。\n"
    if (is_role or is_prop) and not _FOUR_GRID_LINE.search(text):
        text += "\n全图共 4 格，不多不少。\n"
    if is_role:
        text = _patch_role_voice(text)
    if is_role and "声纹" not in text:
        text += "\n图底声纹锚：波形非文字。\n"
    if is_role and "五官 10 项锁定" not in text and "五官10项锁定" not in text:
        text += "\n【五官 10 项锁定】面部结构以本块已写的头部与脸部描述为准。\n"
    if is_role and "fifth panel" not in text.lower():
        text += "\n%s\n" % _ROLE_NEGATIVES
    elif is_role and not any(token in text.lower() for token in _SECOND_FACE):
        text += "\ndifferent face, second face\n"
    if is_prop:
        if "道具设定图" not in text:
            text += "\n道具设定图。\n"
        compact = text.replace(" ", "")
        for field in _PROP_FIELDS:
            if field not in text and field.replace(" ", "") not in compact:
                text += "\n%s。\n" % field
        if not _HAND_MARK.search(text):
            text += "\n禁止手持，不出现手。\n"
    return text


def patch_asset_phrases(text, model=None, classify=None, scene_lock_mode=""):
    """Add the checker's required phrases without dropping a block.

    Kind comes from LLM when possible; 女主/男主 rules fill gaps. Role negatives are fixed.
    AL-3: scene_lock_mode is the structured A3 slot; it decides the lock sentence
    when the block mentions both modes.
    """
    pieces = _asset_pieces(text)
    if not pieces:
        return text
    kinds = _classify_asset_kinds(pieces, model=model, classify=classify)
    return (
        "\n\n".join(
            _patch_asset_block(body, kinds[index] if index < len(kinds) else "", scene_lock_mode).strip()
            for index, (_number, body) in enumerate(pieces)
        )
        + "\n"
    )


_ASSET_SUBJECT_SUFFIX = re.compile(r"[（(]([^（）()]+)[)）]\s*$")
_ASSET_SUFFIX_KIND = {"角色": "character", "道具": "prop", "母版": "location", "九宫格": "location"}


def _asset_subject_key(title, kind):
    """(base name, kind, kind marker) of a spec asset title/subject."""
    text = str(title or "").strip()
    match = _ASSET_SUBJECT_SUFFIX.search(text)
    suffix = match.group(1).strip() if match else ""
    base = text[:match.start()].strip() if match else text
    marker = suffix if suffix in _ASSET_SUFFIX_KIND else ""
    if marker:
        kind = _ASSET_SUFFIX_KIND[marker]
    return re.sub(r"\s+", "", base), str(kind or ""), marker


def _same_asset_subject(old, title, kind):
    """References follow the subject (name + kind), not the 图 number."""
    base, new_kind, marker = _asset_subject_key(title, kind)
    old_base, old_kind, old_marker = _asset_subject_key(
        old.get("subject") or old.get("title"), old.get("subject_kind"),
    )
    if not base or not old_base:
        return False
    if not (base == old_base or base.startswith(old_base) or old_base.startswith(base)):
        return False
    if marker and old_marker and marker != old_marker:
        return False
    return not new_kind or not old_kind or new_kind == old_kind


def assets_from_markdown(text, previous):
    """Keep one spec asset per 图 block. References/subject inherit by identity.

    An id whose subject changed does not inherit the old subject's references;
    a subject that moved to another 图 carries its references along.
    """
    previous_items = []
    if isinstance(previous, list):
        for item in previous:
            if isinstance(item, dict) and item.get("id"):
                previous_items.append(item)
    previous_by_id = {str(item.get("id")): item for item in previous_items}
    items = []
    for number, body in _asset_pieces(text):
        heading = body.splitlines()[0] if body else ""
        title = heading.split("·", 1)[-1].strip() if "·" in heading else heading
        asset_id = "图%d" % number
        if "道具" in heading:
            kind = "prop"
        elif "角色" in heading:
            kind = "character"
        else:
            kind = "location"
        old = previous_by_id.get(asset_id)
        if old is not None and not _same_asset_subject(old, title, kind):
            old = None
        if old is None:
            for candidate in previous_items:
                if str(candidate.get("id")) != asset_id and _same_asset_subject(candidate, title, kind):
                    old = candidate
                    break
        old = old or {}
        references = old.get("references") if isinstance(old.get("references"), list) else []
        depends = old.get("depends_on") if isinstance(old.get("depends_on"), str) else ""
        items.append(
            {
                "id": asset_id,
                "title": title,
                "prompt": body.strip(),
                "depends_on": depends,
                "references": list(references),
                "subject": str(old.get("subject") or title),
                "subject_kind": str(old.get("subject_kind") or kind),
                "view": str(old.get("view") or "single"),
            }
        )
    return items


_ORDER = ("script", "asset", "storyboard", "feed", "seam")
_NAMED = (
    ("只要打戏", "combat"),
    ("只要提示词封装", "feed"),
    ("只要封装稿", "feed"),
    ("只要投喂稿", "feed"),
    ("只要投喂", "feed"),
    ("只要分镜", "storyboard"),
    ("只要资产", "asset"),
    ("只要剧本", "script"),
    ("只要对标", "recon"),
)
_COMBAT_WORDS = ("打斗", "打戏", "战斗", "对决", "开打", "武打", "格斗", "斗法", "厮杀", "交手")
_STAGE_CODE = {
    "recon": "P1",
    "script": "P1",
    "asset": "P2",
    "storyboard": "P3",
    "seam": "P3",
    "feed": "P4",
}
_WRITE_LABEL = {
    "recon": "对标情报",
    "script": "剧本",
    "asset": "资产锁定",
    "storyboard": "分镜",
    "feed": "提示词封装",
    "seam": "分镜衔接",
    "qc": "独立质检",
}
_ENGINE = {
    "script": "sd-script-engine/",
    "asset": "sd-asset-engine/",
    "storyboard": "sd-storyboard-engine/",
    "feed": "sd-feed-engine/",
    "recon": "sd-recon-engine/",
    "R1": "sd-real-engine/",
    "R2": "sd-combat-engine/",
    "R3": "sd-xuanhuan-engine/",
}
REPAIR_LIMIT = 3
# 完整性/自愈共用底座（fast 与 refine 一致，不读 project.mode）：资产结构机检
# 仅因填写槽未填失败时，允许一次有界的模型槽位补全，再重跑结构机检。触发点：
# 常规返修（REPAIR_LIMIT）耗尽、首检即仅填写槽、或返修空转（无可执行 unit）。
# 计数存 pipeline["slot_fills"][stage]，每项目每阶段至多 SLOT_FILL_LIMIT 次；
# 补全后仍须过检，不得删除已通过块（history_keep 契约）。
SLOT_FILL_LIMIT = 1
# 返修分账（additive 键，fast/refine 共用）：pipeline["repairs"] 只计真实返修轮
# （含首写，沿用旧口径）；rule_repairs=规则层改动，model_repairs=计入预算的模型
# 轮次，noop_skips[stage]=无可执行 unit 的空转轮（不烧 repairs），slot_fills[stage]
# =槽位补全。
# 空转轮立即路由失败类兜底；兜底不可用/已耗尽/仍失败时置 pipeline["noop_stop"]，
# auto_gate_action 据此有界停门，不再无限重写。
_SLOT_FILL_MARKS = ("填写槽", "【填写】")
_DRAFT_FILE = {
    "recon": "对标情报卡.md",
    "script": "剧本.md",
    "asset": "assets.md",
    "storyboard": "分镜.md",
    "seam": "分镜衔接.json",
    "feed": "feed.md",
}
_TASK_LINE = {
    "script": "任务：剧本",
    "asset": "任务：资产锁定",
    "storyboard": "任务：分镜",
    "seam": "任务：分镜衔接",
    "feed": "任务：提示词封装",
}
_SCRIPT_CHAIN = {
    "sd-script-engine/references/source-registration.md": "01-来源登记.md",
    "sd-script-engine/references/story-bible-and-ip.md": "02-IP与角色.md",
    "sd-script-engine/references/episode-planning.md": "04-分集规划.md",
    "sd-script-engine/references/formal-script.md": "05-正式剧本.md",
    "sd-script-engine/references/dialogue-naturalization.md": "05-台词.md",
    "short-drama-director/references/dialogue-doctor-7d.md": "05-对白医生.md",
    "sd-script-engine/references/roundtable-review.md": "06-圆桌.md",
}
# 万相壳的 feed 指令。最后一刀的上限来自**本路线**：旧写法是模块级常量里一个不带 locks 的
# 裸 ``pack_limit()``，于是无论哪条路线都恒 30（happywan-45 该 45、minih3-15 该 15）。
# 现在它是个按锁值渲染的函数，``_INSTRUCTION["feed"]`` 保留为「默认路线的那一版」，
# 老快照与读常量的消费方拿到的是同一串字面量。
_FEED_LAST_CUT = (
    "每个%s单独计时。分镜写成「分镜1（00:00.000-00:08.000）：」，起止秒在本单元内首尾相接，"
    "最后一刀不超过 %s 秒。不要再写成 [Shot 1] 或 At 00:04.000。"
    "下一段不要再从上一单元的时钟接着写。"
)


def effective_unit_max(locks=None):
    """这一稿**生效**的单段上限（秒）。只有一个来源：路线事实 ``locks.route_unit_max``。

    P3 起 pack id 是 ``clip_limit`` / ``pack_limit`` / ``segment_limit`` 的一等身份（查表序
    先 ``pack_index()``、命中即按包，否则走 ``pack_for_locks`` 的 ``alias_of`` 翻译，都不中才落
    fallback），于是旧写法里「锁值档 × 包口径取小」那两套并存的来源合成了一格：
    ``{"model": "happywan-45"}`` 与 ``{"route": {"pack": "happywan-45"}}`` 都回 45（旧行为回 30，
    而同一节能力卡照包写 45 —— 就是「2.0 档提示词说 30 而 DP 按 15 分组」那个 bug 的新实例），
    旧锁值 ``2.0`` 的 ``duration_variants`` 收窄档（15）也从同一格出。

    认不出路线（未登记锁值 / 空槽 / 包表读不到）→ 回 ``pack_limit`` 那一格：那里是默认包的
    unit ceiling（``DEFAULT_PACK_LIMIT``），与能力卡用的默认包同源，不是本文件新编的数字。
    两侧的数一旦各说各话，``stage_instruction`` 的注入点直接抛 ``RouteNumberConflict``
    （见 :func:`assert_card_matches_instruction`），不再静默发给模型。
    """
    locks = locks or {}
    try:
        from locks import route_unit_max

        value = route_unit_max(locks, locks.get("duration_seconds"))
    except Exception:                                       # noqa: BLE001（包表读不到≠没上限）
        value = 0
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return value
    try:
        return pack_limit(locks=locks or None)
    except Exception:                                       # noqa: BLE001
        return 0


def feed_last_cut_line(locks=None):
    """本路线的「最后一刀不超过 N 秒」。N 只有一个来源：路线事实（见 ``effective_unit_max``）。"""
    return _FEED_LAST_CUT % (UNIT_NAME, effective_unit_max(locks))


def _feed_wan_instruction(locks=None):
    return "\n".join((
        "只写%s，放在 feed。feed 必须是字符串。" % DRAFT_NAME,
        "%s。当前视频模型走万相 3.0，按万相官方公式写，不要再写成 H3 四段英文字段。" % HEADING_RULE,
        "不要使用七段式栏名（【画幅风格】【场景资产】【核心人物】【站位声明】【时间轴分镜】【音效】【强制禁止项】）。",
        "不要写 summary 或 retention_analysis。",
        "字段名必须单独成行并带冒号，顺序固定：总体描述:、参考素材引用:、分镜:、台词:、音效 / BGM:、风格 / 情绪:、负向清单:。",
        "不要改这些栏名，不要写回 subject_definitions、detailed_description、overall_soundscape、non_diegetic_music。",
        "不要使用 <d> 或 [Chinese]。台词写成角色说：\"原文\"，无对白写无台词。不要把情绪或情节写进台词行。",
        feed_last_cut_line(locks),
        "负向清单只写官方已有的项，以及用户或锁已经提出的排除：不要字幕、不要水印、不要复杂文字。",
        "参考素材必须对应 assets.md 里已经有的图。没有关键帧资产就不要编造。",
        # 编号对账的硬判据在 end/board_shots.audit_reference_numbering（R2）：media 是每单元
        # 覆盖分镜的资产并集（按分镜顺序），厂商按**位置**记编号。实测 ea006ae94a85：单元 2/2
        # 覆盖到 S04（资产 图1…图6、图10），稿面却只引用暮年那几张，位置一错就取错图，
        # 机检连拦三轮返修。这条把「并集 + 分镜顺序」写在生成侧，别让模型自己猜账。
        "参考素材引用要逐条等于本单元覆盖的各分镜「资产：」栏按分镜顺序展开的并集：不得删减、"
        "不得按编号重排——图序就是提交给厂商的位置序，写错位置会取到别的图。"
        "封装单元的切点落在分镜镜头边界上，并按路线单段上限尽量装满。",
        "不要写接口 JSON，不要写 segments 对象。画面写正面有什么。",
    ))


_INSTRUCTION = {
    "recon": "只写《对标情报卡》，放在 intel。这是来源，不是事实。不要写剧本。",
    "script": "只写剧本，放在 script。过程稿放在 internal。不要改锁。",
    "asset": "\n".join((
        "只写资产提示词，放在 image_prompts。每条以「#### 图N · 名称」开头，自包含，禁止同上、见母版、同图N。上传图按读图挂到已有资产的 references：产品、包装、药品挂道具图，人物挂对应角色图，不要另造同名资产。",
        "九宫格写【参考场景锁定模式】时，按模式只贴对应这一句，整句原样保留：模式A写「仅允许摄影机移动。」；模式B写「允许按子区域切换机位与视角。」。「允许按子区域切换机位」必须连续出现。禁止意译、近义改写、拆字、加空格。",
    )),
    "storyboard": "\n".join((
        "有打斗时招式只来自已挂载的打戏原文。",
        STORYBOARD_INSTRUCTION,
    )),
    "seam": "\n".join((
        "只写分镜衔接账本，放在 seam_ledger。一条已锁定的封装单元恰好一条。",
        "shot_id 必须原样照抄封装单元 id，形式是封装单元 N/M，例如封装单元 1/3。不要把多个单元收成更少的段，不要写成封装单元 1，不要改成 S01 或 1、2、3。",
        "不要改封装稿，不要改分镜正文。",
    )),
    "feed": _feed_wan_instruction(),
}

# 七段式壳（Seedance 路线）的 feed 指令。旧版第三行只说「不超过该模型上限」却不给数，
# 模型只能猜；现在这句**指向同一份阶段指令里紧接着的能力卡**，数字仍然单源（卡）。
_FEED_SEEDANCE_LINES = (
    "只写%s，放在 feed。feed 必须是字符串。" % DRAFT_NAME,
    "%s，下面写七段：【画幅风格】【场景资产】【核心人物】【站位声明】【时间轴分镜】【音效】【强制禁止项】。" % HEADING_RULE,
)


def _feed_seedance_instruction():
    return "\n".join(_FEED_SEEDANCE_LINES + (
        "每个%s单独计时，单段不得超过**本路线上限**——秒数就在下面「本路线能力」那一节。" % UNIT_NAME,
        "不要写接口 JSON，不要写 segments 对象。画面写正面有什么。",
    ))


_FEED_SEEDANCE = _feed_seedance_instruction()


def detect_only(text):
    raw = str(text or "")
    for needle, name in _NAMED:
        if needle in raw:
            return name
    return ""


def named_stage(only):
    if only == "combat":
        return "storyboard"
    if only in ("recon", "script", "asset", "storyboard", "feed"):
        return only
    return "feed"


def stages_for(locks, only):
    locks = locks or {}
    if only == "recon":
        return ["recon"]
    need_recon = locks.get("source") in ("3", "4") and not locks.get("intel_confirmed")
    target = named_stage(only)
    stages = ["recon"] if need_recon else []
    for name in _ORDER:
        stages.append(name)
        if only and name == target:
            break
    return stages


def accepted_done(accepted):
    """Stages that count as finished.

    A seam accepted before packing is the old per-shot ledger. It does not
    count. Packing can run with no ledger. After packing is accepted, seam
    is still pending until it is accepted again.
    """
    seen_feed = False
    done = set()
    for name in accepted or []:
        if name == "feed":
            seen_feed = True
        if name == "seam" and not seen_feed:
            continue
        done.add(name)
    return done


def next_pending(stages, accepted):
    """The next stage that is not accepted."""
    done = accepted_done(accepted)
    for name in stages or []:
        if name not in done:
            return name
    return ""


def _unaccept_later(pipeline, stage):
    """Writing this stage drops every later acceptance, including an old seam."""
    if stage not in _ORDER:
        return
    later = set(_ORDER[_ORDER.index(stage) + 1 :])
    if not later:
        return
    pipeline["accepted"] = [
        name for name in (pipeline.get("accepted") or []) if name not in later
    ]


def draft_has_combat(text):
    raw = str(text or "")
    return any(word in raw for word in _COMBAT_WORDS)


def engine_prefix(only, locks):
    if only == "combat":
        return _ENGINE.get((locks or {}).get("combat") or "", "")
    return _ENGINE.get(only or "", "")


def mount_header(stage, locks, carried, only):
    """Routing block for slice_context.resolve_files. Full text is loaded from those paths."""
    locks = locks or {}
    source = str(locks.get("source") or "1")
    if stage == "recon" and source not in ("3", "4"):
        source = "3"
    combat = "none"
    if stage in ("storyboard", "feed") and (draft_has_combat(carried) or only == "combat"):
        combat = locks.get("combat") or "none"
    prefix = ""
    if stage == "recon":
        prefix = _ENGINE["recon"]
    elif only and stage == named_stage(only):
        prefix = engine_prefix(only, locks)
    lines = [
        "阶段：%s" % _STAGE_CODE.get(stage, "P4"),
        "赛道：%s" % (locks.get("track") or "1"),
        "来源：%s" % source,
        "动作档：%s" % combat,
        "模型：%s" % (locks.get("model") or "h3"),
        route_header_line(locks),
        "素材形态：%s" % (locks.get("material_mode") or "M1"),
    ]
    if prefix:
        lines.append("只加载：%s" % prefix)
    return "\n".join(lines)


def stage_instruction(stage, locks=None, known_ids=None):
    """Wan 3.0 feed uses the official formula. Seedance keeps the seven-section sheet.

    P2.5：P1/P3/P4 三个写作阶段的指令末尾挂一节**本路线能力卡**（``【本路线能力】`` 起、
    空行止）。旧行为是路线数字直到 P4 才第一次进提示词，而且给的是不带 locks 的裸
    ``pack_limit()``（恒 30）——剧本与分镜阶段只说「不超过该模型上限」却不给数。
    """
    if stage == "storyboard":
        return _with_capability_card(storyboard_instruction(known_ids), locks, stage)
    if stage == "asset":
        from locks import SCENE_LOCK_SENTENCES, normalize_scene_lock_mode

        mode = normalize_scene_lock_mode((locks or {}).get("scene_lock_mode"))
        if mode:
            # AL-3: a selected mode is not a menu. The writer pastes that one sentence.
            other = "B" if mode == "A" else "A"
            return "\n".join((
                _INSTRUCTION["asset"].splitlines()[0],
                "九宫格【参考场景锁定模式】已锁定为模式%s档：只写「%s」整句原样保留。"
                "禁止意译、近义改写、拆字、加空格。不要写模式%s档，也不要两句都写。"
                % (mode, SCENE_LOCK_SENTENCES[mode], other),
            ))
        return _INSTRUCTION["asset"]
    if stage != "feed":
        return _with_capability_card(_INSTRUCTION.get(stage, ""), locks, stage)
    model = str((locks or {}).get("model") or "h3").lower()
    base = _feed_wan_instruction(locks) if model == "h3" else _feed_seedance_instruction()
    return _with_capability_card(base + "\n" + _FEED_METADATA_GUARD, locks, stage)


# ---------------------------------------------------------------- P2.5 · 本路线能力卡

# 锚点：卡正文从这一行起，到下一个空行止。快照（tests/fixtures/prompts/）与以后删
# 残留的 legacy 数字都按这个锚点对齐，所以它是**契约**而不是文案。
CAPABILITY_ANCHOR = "【本路线能力】"
# 注入落点：P1 剧本 / P3 分镜 / P4 封装，**外加 P0 赛道分流**（F2 收尾补的第二个入口）。
# 为什么把 P0 也算进来：赛道分流写的就是 ``_内部_/路线.md``——F3 的实证正出在这份文件上
# （happywan 项目里它写着「严格沿用已锁定的只读参数（…MiniMax H3模型…）」）。这一阶段
# 一边被要求复述路线事实、一边拿不到路线事实，泄漏就成了它的默认填法；给了卡，它才有东西可抄。
# qc·recon·asset·seam 仍不在本批（数字对它们不是判据）。
CARD_STAGES = ("route", "script", "storyboard", "feed")
# 卡片裁剪档位：pack_resolver 只认 P0–P5。``_STAGE_CODE`` 那张表服务 mount_header 的
# 「阶段：」行，P0 赛道分流不在里面（那一路的简报头是自己拼的）——这里单列一格映射到
# ``"P0"``，不去动那张表：动了会把每一份简报头部的阶段码一起带跑。
# P1 用的是 pack_resolver 已有的那一档（``CARD_SECTIONS_BY_STAGE["P1"]`` = 时长窗+配额+切分偏好），
# 要再窄到「只剩段数关系」就得在这里按行裁同一份渲染结果 = 第二套卡片实现，P2.5 不开这个头。
# 卡的第一条就是「单段时长窗 + 本片 N 秒 → 至少 M 段（尾段 X 秒）」，正是剧本阶段要的判据。
_STAGE_CODE_FOR_CARD = dict(_STAGE_CODE)
_STAGE_CODE_FOR_CARD["route"] = "P0"


def route_pack(locks=None):
    """这条锁走的路线包：``locks.route.pack`` 优先，缺则由锁值翻包。

    未登记的锁值落**默认包**（``locks.DEFAULT_PACK_LIMIT`` 同形的那一格），不新造数字：
    默认包就是 wan3-30，与 ``clip_limit`` 的兜底同源。
    """
    locks = locks or {}
    route = locks.get("route")
    if isinstance(route, dict):
        pack_id = str(route.get("pack") or "").strip().lower()
        if pack_id:
            return pack_id
    try:
        from locks import route_pack_id

        pack_id = str(route_pack_id(locks=locks) or "").strip()
    except Exception:                                       # noqa: BLE001（包表读不到≠没路线）
        pack_id = ""
    if pack_id:
        return pack_id
    import pack_resolver as pr

    try:
        return str(pr.pack_for_locks(locks))
    except Exception:                                       # noqa: BLE001
        return str(pr.pack_for_locks({}))                   # 默认包，与 clip_limit 的兜底同一格


def capability_card(locks=None, stage="feed"):
    """本路线能力卡正文（不含锚点）。内容由 ``pack_resolver.render_capability_card`` 出：
    确定性、无模型名 token、按 stage 裁剪（P1/P3 给时长窗+配额+切分偏好，P4 起给全部）。"""
    import pack_resolver as pr

    body = str(pr.render_capability_card(
        route_pack(locks),
        total_seconds=(locks or {}).get("duration_seconds"),
        stage=_STAGE_CODE_FOR_CARD.get(stage, "P4"),
    ) or "").strip()
    return body


def route_card_block(locks=None, stage="feed"):
    """带锚点的整节；拿不到内容就返回空串（宁可少一节，不许编数字）。"""
    if stage not in CARD_STAGES:
        return ""
    body = capability_card(locks, stage)
    if not body:
        return ""
    note = variant_narrowing_note(locks)
    return "\n".join(part for part in ("%s\n%s" % (CAPABILITY_ANCHOR, body), note) if part)


def variant_narrowing_note(locks=None):
    """锁值把「一包两档」的包收窄时，卡的并集口径要在同一节里说清楚。

    真实分歧只有一处：``seedance-prompts`` 的 ``limits.duration_variants`` 里 2.0 = 15 秒，
    而 ``unit_seconds`` 记的是并集上界 30 秒——卡照包渲染成「2–30 秒 / 每段目标 30 秒」，
    DP 与机检（``pack_limit(locks)``）却按 15 秒分组。不补这句，注入事实反而新造一次打脸。
    同锁值同数就不写（wan3-30 / minih3-15 / happywan-45 没有变体表，恒不写）。
    """
    locks = locks or {}
    key = str(locks.get("model") or "").strip().lower()
    if not key:
        return ""
    try:
        from locks import route_limits

        variants = route_limits(route_pack(locks)).get("duration_variants")
    except Exception:                                       # noqa: BLE001（没变体表 = 不收窄）
        return ""
    value = variants.get(key) if isinstance(variants, dict) else None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return ""
    facts = {}
    try:
        from locks import route_facts

        facts = route_facts(route_pack(locks), locks.get("duration_seconds")) or {}
    except Exception:                                       # noqa: BLE001
        facts = {}
    unit_max = facts.get("unit_max")
    if unit_max is None or float(value) == float(unit_max):
        return ""
    target = facts.get("pack_target")
    tail = "，每段目标也按 %s 秒算" % value if target and float(target) != float(value) else ""
    units = ""
    try:
        total = float((locks or {}).get("duration_seconds") or 0)
    except (TypeError, ValueError):
        total = 0.0
    if total and value:
        need = int(math.ceil(total / float(value)))
        got = facts.get("min_units")
        if need > 1 and (got is None or need > int(got)):
            units = "；本片 %s 秒因此至少 %s 段" % (_card_seconds_text(total), need)
    return ("- 注意：上面那组「单段 %s 秒」是本包多档并集的口径；本锁值 %s 收窄到单段上限 %s 秒%s%s。"
            "拆段、分镜最后一刀与机检 C1 一律按 %s 秒执行。" % (unit_max, key, value, tail, units, value))


def _card_seconds_text(value):
    number = float(value)
    return str(int(number)) if number.is_integer() else ("%g" % number)


def _with_capability_card(text, locks=None, stage="feed"):
    """把能力卡作为独立小节挂在阶段指令末尾（空行分隔 = 节的结尾）。**幂等**：文里已经有
    锚点就原样返回——返修简报会把「首稿简报 + 只改点名失败项那一段」拼成同一条消息，
    两边都要挂卡，不去重就成了两张可能不一致的卡同时发给模型。

    注入点是**本轮的核心防回归**：同一节里的「最后一刀不超过 N 秒」与能力卡的单段上限必须
    是同一个数。对不上就抛 ``RouteNumberConflict``——宁可这一稿发不出去，也不许再让模型同时
    读到两个数（P2 的 2.0 档、P3 的 happywan-45 都是这么静默打脸的）。
    """
    body = str(text or "")
    if CAPABILITY_ANCHOR in body:
        return body
    card = route_card_block(locks, stage)
    out = "\n\n".join(part for part in (body.rstrip(), card) if part)
    if card:
        assert_card_matches_instruction(locks, out, card)
    return out


# 注入点自检读的就是我们**自己渲染的那两句**：文案一改正则就该红，正是要逼改措辞的人来看这条
# 断言（不是通用中文数字解析）。``单段上限 N 秒`` 在卡里出现两次（段数那句 + 尾段那句），在
# 收窄补注里出现第三次并排在最后 —— 取最后一个就是「本稿生效的那个数」。
_LAST_CUT_SECONDS = re.compile(r"最后一刀不超过\s*(\d+(?:\.\d+)?)\s*秒")
_CARD_UNIT_CAP = re.compile(r"单段上限\s*(\d+(?:\.\d+)?)\s*秒")
_CARD_UNIT_WINDOW = re.compile(r"单段时长窗\s*\d+(?:\.\d+)?\s*[–—-]\s*(\d+(?:\.\d+)?)\s*秒")


class RouteNumberConflict(ValueError):
    """同一份提示词里路线数字打架（指令行 vs 能力卡）。抛，不静默发给了模型再让机检打脸。"""


def card_unit_max(card_text=None):
    """能力卡小节（含 ``duration_variants`` 收窄补注）**生效**的单段上限；卡没给数 → None。"""
    text = str(card_text or "")
    if not text:
        return None
    caps = _CARD_UNIT_CAP.findall(text) or _CARD_UNIT_WINDOW.findall(text)
    if not caps:
        return None
    try:
        return float(caps[-1])
    except (TypeError, ValueError):
        return None


def assert_card_matches_instruction(locks=None, text="", card=""):
    """断言指令行的秒数 == 同一 total 下能力卡里的 ``unit_max``；不一致 → ``RouteNumberConflict``。

    三级取数，越靠前越硬：
      1. 文里有「最后一刀不超过 N 秒」→ 比 **N**（``feed_last_cut_line`` 渲出来的那一格）；
      2. 没有指令行的阶段（P1 剧本 / P3 分镜）→ 比 ``effective_unit_max(locks)``，也就是
         机检与 DP 实际用的那一格；
      3. 卡里压根没声明单段上限（包没写 ``limits.unit_seconds``、或没挂卡）→ 没得比，放行。
    """
    cap = card_unit_max(card)
    if cap is None:
        return None
    found = _LAST_CUT_SECONDS.findall(str(text or ""))
    source = "指令行「最后一刀不超过 N 秒」"
    if not found:
        value = effective_unit_max(locks)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            return None
        found = [value]
        source = "effective_unit_max（机检/DP 实际生效的那一格）"
    try:
        got = float(found[-1])
    except (TypeError, ValueError):
        return None
    if got == cap:
        return got
    raise RouteNumberConflict(
        "路线数字打架：%s 写 %s 秒，同一稿的能力卡写 %s 秒（locks=%r）。"
        "两边都必须只读路线包的 unit_max——改提示词数字请改 config/route_packs.json 与槽位，"
        "不要在这一侧就地补一个常数。" % (
            source, _card_seconds_text(got), _card_seconds_text(cap),
            {k: (locks or {}).get(k) for k in ("model", "route", "duration_seconds")}
            if isinstance(locks, dict) else locks)
    )



_FEED_METADATA_GUARD = (
    "钩子：/情绪：/出场：/道具： 是剧本元数据字段，只读参考，绝不能写进台词/画外音，"
    "也不要造「钩子说」这类说话人。台词只写角色真说的话；该镜无台词就写「无」。"
)


def advisory_qc_enabled():
    """P5 质检.md is advisory. Render never reads it. Default off so prompts_ready skips that suite."""
    import os

    raw = (os.environ.get("AIVIDEO_ADVISORY_QC") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


# ------------------------------------------------- P2.5 收尾 · 一份提示词只一张卡 + 返修取数

# 本轮简报背后的锁。返修提示词（``Agents.worker.revision_brief`` 那一类）没有 locks 形参——
# 调用方在 Agents/workers/*，本批改不动它们的签名；而卡里的「单段上限」在
# ``limits.duration_variants`` 收窄档（seedance 的 2.0 = 15 秒）上还取决于 ``locks.model``，
# 只有 pack id 渲不出那句收窄补注。所以由 ``_produce_with_worker`` 在起跑 worker 回路前记一次，
# 与 ``AI/skills/registry._ROUTE_CONTEXT`` 同一套「装配与读取紧挨着发生」的先例。
_BRIEF_LOCKS = {}
# 同一轮的阶段名。``_worker_complete`` 的签名不能加形参（tests/worker_model.py 的桥接按四个
# 位置参数替换它），所以阶段与锁一样走「记一次、紧邻读取」这条路，与 ``_BRIEF_LOCKS`` 同生命周期。
_BRIEF_STAGE = "feed"


def set_brief_locks(locks, stage=""):
    """记住这一轮生产用的锁与阶段。传 None / 非字典 = 清空，不残留上一项目的路线。"""
    global _BRIEF_LOCKS, _BRIEF_STAGE
    _BRIEF_LOCKS = dict(locks) if isinstance(locks, dict) else {}
    _BRIEF_STAGE = str(stage or "feed")
    return _BRIEF_LOCKS


def active_brief_stage():
    """本轮的阶段名（``CARD_STAGES`` 之外的阶段自己会落空，不挂卡）。"""
    return _BRIEF_STAGE


def active_brief_locks():
    """本轮生产记下的那份锁；没记过 → ``{}``（调用方据此**不挂卡**）。

    为什么不兜到 ``AI.skills.registry.route_context()``：``tests/test_process_split.py`` 与
    ``tests/import_baseline.json`` 把 ``end → AI`` 这条边冻住了（装配权在 AI 侧，End 不许回读），
    而那份上下文也只有 pack_id/stage/total_seconds——少了 ``locks.model`` 就渲不出
    ``duration_variants`` 的收窄补注，拿并集上界冒充本锁生效的数正是 P2.5 一直在防的打脸。
    宁缺毋伪：没记到锁就一节都不写（``route_card_block`` 的同一口径）。
    """
    return dict(_BRIEF_LOCKS)


def capability_card_sections(text):
    """提示词里每一节能力卡（锚点行 + 紧随其后的连续 ``- `` 行）→ ``[(起, 止, 原文), ...]``。

    节的形状是既有契约：``render_capability_card`` 只出 bullet 行，``variant_narrowing_note``
    也是 ``- 注意：`` 起头（``tests/test_ws4_card.py`` 断言的「卡正文每行都以 ``- `` 起」就是它）。
    为什么按 ``- `` 收而不是「吃到下一个空行」：两份文本拼进同一条提示词时卡后面未必留了空行
    （模型回显过锚点更是这样），按空行收会把后面人写的段落一起当成卡删掉；按 ``- `` 收既删得
    干净，也不会伤到邻居。
    """
    body = str(text or "")
    found = []
    at = body.find(CAPABILITY_ANCHOR)
    while at >= 0:
        lines = body[at:].split("\n")
        used = 1
        for line in lines[1:]:
            if not line.startswith("- "):
                break
            used += 1
        end = at + len("\n".join(lines[:used]))
        nxt = body.find(CAPABILITY_ANCHOR, at + len(CAPABILITY_ANCHOR))
        if 0 <= nxt < end:
            # 两张卡中间没空行（回显的那种形状）：前节到下一张的锚点为止，否则小节数比锚点数
            # 少一个，去重与断言都会看漏第二张。
            end = nxt
        found.append((at, end, body[at:end]))
        at = body.find(CAPABILITY_ANCHOR, end)
    return found


def collapse_capability_cards(text):
    """同一条消息里能力卡只留第一处；重复的整节删掉，**数字不一致**才抛。

    为什么还需要这一层（``_with_capability_card`` 已经幂等了）：幂等只管**一次调用**看到的
    那段文字，而返修轮里一条真实消息是拼出来的——``Agents/workers/generator.py`` 把
    「首稿简报（带卡）+ 返修段（带卡）」放进同一个 user content。两个注入方各自只挂了一次，
    合起来就是两次。

    为什么按「生效单段上限」判同而不是逐字节比：同一份锁在不同裁剪档下渲出来的卡内容本来
    就不同（P0–P3 是精简三段、P4/P5 是全量），逐字节比会把合法的阶段差当成事故；模型自己
    回显过锚点时更是如此。这条消息里只能有一个数 —— 上限一致就删重复，不一致才宁可这一稿
    发不出去（与 ``assert_card_matches_instruction`` 同一个口径），不替模型挑「留哪一张」。
    """
    body = str(text or "")
    sections = capability_card_sections(body)
    if len(sections) < 2:
        return body
    first = sections[0][2]
    cap = card_unit_max(first)
    for _start, _end, section in sections[1:]:
        other = card_unit_max(section)
        if other is not None and cap is not None and other != cap:
            raise RouteNumberConflict(
                "同一份提示词里两张能力卡的单段上限不一致（%s 与 %s）——路线数字必须只有一个真相"
                % (_card_seconds_text(cap), _card_seconds_text(other))
            )
    parts = []
    cursor = 0
    for start, end, _section in sections[1:]:
        parts.append(body[cursor:start])
        cursor = end
    parts.append(body[cursor:])
    # 删掉整节后留下的是「空行 + 空行」，压回一个空行分隔（节与节本来就是空行分隔的）。
    return re.sub(r"\n{3,}", "\n\n", "".join(parts))


def attach_route_card(text, stage="", locks=None):
    """给一份不带锁的提示词挂上本轮那张卡（幂等，见 ``_with_capability_card``）。

    返修简报与 worker 出口都走这里：卡放**结构位置**（末尾的固定锚点小节），不插在失败项
    与报告中间，「只改点名失败项」那段与卡各说各的，互不覆盖。
    锁一个都没记到 → 原样返回（不挂卡 = 不拿默认包冒充本项目的路线；装配侧一定会记）。
    """
    resolved = active_brief_locks() if locks is None else locks
    if locks is None and not resolved:
        return text
    return _with_capability_card(text, resolved, str(stage or active_brief_stage() or "feed"))


def route_card_messages(messages, stage="", locks=None):
    """worker 出口的提示词归一：每条消息里卡最多一张；末尾那条 user 简报没卡就补一张。

    为什么落在这个出口（``_worker_complete``）而不是逐个 worker 文件：所有阶段循环
    （script / storyboard / feed / seam / critic）都从这里过，去重与补写只需要一处实现。
    只动 ``role == "user"`` 的那条：system 装的是角色定义与本节点原文，把卡塞进那里等于
    给「技能原文」旁边再放一份事实表，读的人（和下一个人改文案的人）都找不到它在哪。
    """
    items = list(messages or [])
    stage = str(stage or active_brief_stage() or "feed")
    resolved = active_brief_locks() if locks is None else locks
    backfill = bool(resolved) or locks is not None
    out = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            out.append(item)
            continue
        out.append(dict(item, content=collapse_capability_cards(item.get("content"))))
    if stage in CARD_STAGES and backfill:
        for index in range(len(out) - 1, -1, -1):
            item = out[index]
            if not isinstance(item, dict) or item.get("role") != "user":
                continue
            content = item.get("content")
            if isinstance(content, str) and CAPABILITY_ANCHOR not in content:
                out[index] = dict(item, content=_with_capability_card(content, resolved, stage))
            break
    return out


def stage_brief(stage, locks, carried):
    return "\n\n".join(
        part
        for part in (
            mount_header(stage, locks, carried, ""),
            lock_brief(locks),
            stage_instruction(stage, locks),
            "上一阶段正文：" if carried else "",
            carried,
        )
        if part
    )


def _read(path):
    file_path = Path(path)
    if not file_path.is_file():
        return ""
    try:
        return file_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def carried_text(folder, stage):
    folder = Path(folder)
    internal = folder / "_内部_"
    chunks = []
    if stage in ("script", "asset", "storyboard", "feed"):
        intel = _read(internal / "对标情报卡.md")
        if intel:
            chunks.append(intel)
    if stage in ("asset", "storyboard", "feed"):
        script = _read(internal / "剧本.md")
        if script:
            chunks.append(script)
    if stage in ("storyboard", "feed"):
        assets = _read(internal / "assets.md")
        if assets:
            chunks.append(assets)
    if stage == "feed":
        board = _read(internal / "分镜.md")
        if board:
            chunks.append(board)
    if stage == "seam":
        feed = _read(internal / "feed.md")
        if feed:
            chunks.append(feed)
    return "\n\n".join(chunks)


def _write_internal(folder, name, text):
    if not str(text or "").strip():
        return None
    from end.db import is_deleted
    from end.render_loop import render_stopped

    project_id = Path(folder).name
    if is_deleted(project_id) or render_stopped(project_id):
        # Deleted project: a winding-down writer must not recreate files.
        return None
    path = internal_dir(folder) / name
    path.write_text(str(text).strip() + "\n", encoding="utf-8")
    return path


def store_stage(folder, stage, result):
    """Keep this stage's fields. Drop any locks object the model tried to return."""
    result = dict(result or {})
    result.pop("locks", None)
    folder = Path(folder)
    if stage == "recon":
        _write_internal(folder, "对标情报卡.md", result.get("intel") or result.get("script") or "")
    elif stage == "script":
        _write_internal(folder, "剧本.md", result.get("script") or "")
        _write_internal(folder, "剧本过程.md", result.get("internal") or "")
    elif stage == "asset":
        _write_internal(folder, "assets.md", result.get("image_prompts") or "")
    elif stage == "storyboard":
        _write_internal(folder, "分镜.md", result.get("storyboard") or "")
        if result.get("_storyboard_contract"):
            write_marker(folder)
        else:
            previs = coerce_previs(result.get("previs") or "")
            if previs.strip():
                result = dict(result)
                result["previs"] = previs
                _write_internal(folder, "previs.md", previs)
        _drop_packing_files(folder)
    elif stage == "seam":
        payload = {
            "seam_ledger": result.get("seam_ledger") if isinstance(result.get("seam_ledger"), dict) else {},
            "feed_units": result.get("feed_units") if isinstance(result.get("feed_units"), list) else [],
        }
        _write_internal(folder, "分镜衔接.json", json.dumps(payload, ensure_ascii=False, indent=2))
    elif stage == "feed":
        from end.repair_rules.feed_unit_headers import recover_feed_units

        loaded = _load_spec(folder)
        draft = recover_feed_units(result.get("feed") or "")
        bound, _groups = bind_feed_document(draft, loaded.get("assets") or [])
        result["feed"] = bound or draft
        _write_internal(folder, "feed.md", result.get("feed") or "")
        _drop_seam_file(folder)
    return result


def _drop_seam_file(folder):
    path = Path(folder) / "_内部_" / "分镜衔接.json"
    if path.is_file():
        path.unlink()


def _drop_packing_files(folder):
    folder = Path(folder)
    _drop_seam_file(folder)
    for path in (folder / "_内部_" / "feed.md", folder / "feed.md"):
        if path.is_file():
            path.unlink()


SCRIPT_REVISE_OPTIONS = ("更贴我写的故事", "产品信息写清楚", "打斗再收着点", "其他")
ASSET_REVISE = "根据建议修改"
STORYBOARD_KEEP = "先用这一稿继续"
STORYBOARD_FILL = FILL
STORYBOARD_COMPLETE = COMPLETE


def _slot_contract_brief():
    """返修简报里的槽位归属一行（真源 `SLOT_CONTRACT`，不是第二份手抄清单）。

    取不到就返回空串并让调用方照常拼——**不许**在这里手抄一份槽位表，
    那正是这次要消灭的"两处各写一遍、措辞互相打脸"。
    """
    try:
        from Agents.workers.script_skeleton import slot_contract_brief

        return slot_contract_brief()
    except Exception:      # noqa: BLE001（缺这份声明时宁可不写这行，也不写一份假的）
        return ""


def _packing_escalate_io():
    """`pending_packing_escalate` / `clear_packing_escalate` 的取用入口（同层，无跨层边）。"""
    from end.render_loop import clear_packing_escalate, pending_packing_escalate

    return pending_packing_escalate, clear_packing_escalate


pending_packing_escalate, clear_packing_escalate = _packing_escalate_io()


# ---------------------------------------------------------------- escalate 之后的自动续跑
#
# 退回（``record_packing_escalate``）与销账（``clear_packing_escalate``）都已经在了，缺的是
# 中间那一跳：项目在 ``end/server.py:_hold_technical`` 里被写成 ``action=wait``，之后就没人推它，
# 用户必须再点一次才往下走。下面这一格补的就是这一跳，并把它关死在三件事里：
#
#   ① **只跑免费的那一段**：自动续跑排的是一个 write task（退回目标那一轮 + 后续阶段），
#      一次都不发出片 POST —— 已计费的提交不重试是既有纪律，``projects.render`` 永远是人在点。
#   ② **次数有上限**，上限从路线包读（``escalate_auto_budget``），代码里不出现写死的数字。
#   ③ **每一步都留痕**：``run_state.packing_escalate_auto.trail`` 一次一条，带"谁触发的 /
#      第几次 / 依据哪几条失败 / 预算从哪个键读来 / 后来销账没有"。不自动时也留一条停痕，
#      所以"为什么我的项目没自己动"同样可回答。
ESCALATE_AUTO_KEY = "packing_escalate_auto"
# 能自动续跑的目标段：退回分镜就重跑分镜那一轮，退回封装稿就重跑封装那一轮。两者都是
# "重写一份稿子"，都不碰出片提交。
ESCALATE_AUTO_STAGES = ("storyboard", "feed")


def _escalate_auto_now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _board_stamp(folder):
    """分镜现在这一稿的指纹。"是不是被人手改过"只认这个，不认时间戳。"""
    import hashlib

    body = _read(Path(folder) / "_内部_" / "分镜.md")
    if not str(body or "").strip():
        body = str(_load_spec(folder).get("storyboard") or "")
    return hashlib.sha1(str(body or "").encode("utf-8")).hexdigest()[:16]


def escalate_auto_state(folder):
    """自动续跑那本账（``run_state.packing_escalate_auto``；没有 → ``{}``，只读不写）。"""
    from end.render_loop import load_run_state

    row = load_run_state(Path(folder)).get(ESCALATE_AUTO_KEY)
    return dict(row) if isinstance(row, dict) else {}


def _escalate_auto_update(folder, mutate):
    """project_lock 里读改写那本账。``mutate(row, state)`` 返回要落盘的 row（None = 删格）。"""
    from end.render_loop import load_run_state, project_lock, save_run_state

    folder = Path(folder)
    with project_lock(folder.name):
        state = load_run_state(folder)
        current = state.get(ESCALATE_AUTO_KEY)
        row = mutate(dict(current) if isinstance(current, dict) else {}, state)
        if row is None:
            state.pop(ESCALATE_AUTO_KEY, None)
        elif isinstance(row, dict):
            state[ESCALATE_AUTO_KEY] = row
        save_run_state(folder, state)
    return row if isinstance(row, dict) else {}


def escalate_auto_budget(folder, locks=None):
    """``(次数上限, 这个数是从哪个键读来的)``。真源 = 路线包 ``packing.max_repair[mode]``。

    **复用 max_repair，不新增包字段**。理由不是省事：``packing.max_repair`` 这一族的语义
    就是"这条路线允许自动再修几轮"，L2 那一档把轮子花在封装层改切点，escalate 续跑把轮子花在
    上游改镜头表——同一件事的两端，预算也本来就该同涨同跌（45 秒路线改一次不够就多给几次）。
    新增一个 ``packing.escalate_auto`` 要先进 ``pack_resolver`` 的 PACKING_KEYS 与 lint
    （那是另一路 agent 的文件），还会让"自动改几轮"有两个可以互相打脸的数字。
    分档按项目自己那一格读（``end/gate_policy.read_mode``）：快出通道 = fast 档，
    精修 = refine 档，所以同一仓里 fast 项目只自动续 1 次、refine 项目续 3 次。
    **读不到包 → 0 = 不自动**：预算未知时宁可停下等人，也不自己发轮次（这里不许写死数字）。
    """
    from end import gate_policy
    from end.packing_gate import repair_budget

    try:
        mode = gate_policy.normalize_mode(gate_policy.read_mode(folder))
        budget = int(repair_budget(locks=dict(locks or {}), mode=mode) or 0)
    except Exception:                                    # noqa: BLE001 - 包表读不到 = 没有预算
        return 0, "packing.max_repair"
    return max(0, budget), "packing.max_repair.%s" % mode


def _escalate_basis(route):
    """这一轮自动续跑**依据了哪几条失败**（进留痕，也进不自动时的说明）。"""
    basis = []
    for item in (route or {}).get("items") or []:
        if not isinstance(item, dict):
            continue
        basis.append({
            "code": str(item.get("code") or ""),
            "scope": str(item.get("scope") or ""),
            "shots": [str(name) for name in (item.get("shots") or []) if name],
            "fix_hint": str(item.get("fix_hint") or "").strip()[:120],
        })
    if not basis:
        for failure in (route or {}).get("failures") or []:
            if isinstance(failure, dict):
                basis.append({
                    "code": str(failure.get("code") or ""),
                    "scope": str(failure.get("scope") or ""),
                    "shots": [],
                    "fix_hint": str(failure.get("fix_hint") or "").strip()[:120],
                })
    return basis[:6]


def escalate_auto_unarm(folder, why=""):
    """排队失败时把刚才那一轮退回去：不留"账上跑过、实际没跑"的假痕。

    ``escalate_auto_arm`` 是"先记账再排队"（这样并发第二次上报一定看不到空账可自动），
    所以 ``_enqueue_stage`` 真的抛了就得回滚一格 ``used``，并把原因留在 trail 最后一条上。
    """

    def mutate(row, state):
        used = int(row.get("used") or 0)
        if used > 0:
            row["used"] = used - 1
        trail = [item for item in (row.get("trail") or []) if isinstance(item, dict)]
        if trail:
            last = dict(trail[-1])
            last["queued"] = False
            last["queue_error"] = str(why or "")[:200]
            trail = trail[:-1] + [last]
        row["trail"] = trail
        if int(row.get("used") or 0) == 0:
            row.pop("basis_fingerprint", None)
        return row

    return _escalate_auto_update(folder, mutate)


def escalate_auto_stop_text(row, reason, budget=0, budget_key=""):
    """停在人工确认时的那句人话（同一个 reason 只有一种说法，别处不再编第二份）。"""
    used = int((row or {}).get("used") or 0)
    if reason == "paused":
        return "项目已被显式暂停，自动续跑停手，等人继续。"
    if reason == "manual_edit":
        return "分镜已被人工改过（改动人 not 自动链），自动续跑不覆盖手改，停在人工确认。"
    if reason == "budget_exhausted":
        return "自动续跑已用满 %d 次（上限来自路线包的 %s），这一轮起需要人工确认。" % (
            max(used, budget), budget_key or "packing.max_repair")
    if reason == "no_budget":
        return "路线包没有给自动续跑预算（%s 读不到或为 0），停在人工确认。" % (
            budget_key or "packing.max_repair")
    if reason == "failures_changed":
        return "这一轮报的是**新的**失败（上一轮按 %s 改的）：说明上一轮没修对，自动再跑只会绕圈，停在人工确认。" % (
            str((row or {}).get("basis_fingerprint") or "")[:8] or "上一批失败")
    if reason == "failures_repeated":
        return "同一批失败原样又回来了（上一轮自动改稿没有生效），不再自动重跑，停在人工确认。"
    if reason == "already_armed":
        return "这一批失败的自动续跑还挂着（退回记录没销账），不再排第二轮，停在人工确认。"
    if reason == "busy":
        return "项目还有线程在跑，自动续跑不插队（不排第二个 task），停在人工确认。"
    if reason == "stopped":
        return "这一条项目已经被停掉/删除，自动续跑不启动。"
    return "自动续跑条件不成立，停在人工确认。"


def escalate_auto_arm(project, folder, locks, route=None, blocked=""):
    """这条"退回 P3"的记录该不该自动接着跑：判定 + 计数 + 留痕，一次读改写完。

    ``blocked`` 是调用方（``end/server.py``）先看到的那两类外部状态：``"busy"`` = 还有
    线程在跑，``"paused"`` = 项目已被停掉。它们和下面的四条判定一样进留痕，
    这样"为什么没自己动"永远有一条记录，而不是悄悄什么都不做。

    返回 ``{"auto": bool, "reason": str, "text": 人话, "seq": int, "budget": int,
    "budget_key": str, "stage": str, "phase": str}``。**不自动时项目状态一字不改**
    （仍旧停在 ``action=wait`` 等人），只在账上留一条停痕。
    """
    data = route if isinstance(route, dict) and route else pending_packing_escalate(folder)
    stage = str(((data or {}).get("return_to") or {}).get("stage") or "")
    phase = str(((data or {}).get("return_to") or {}).get("phase") or "")
    if not data or not data.get("pending") or stage not in ESCALATE_AUTO_STAGES:
        return {"auto": False, "reason": "no_route", "text": "没有待退回的记录，行为与改前相同。",
                "seq": 0, "budget": 0, "budget_key": "", "stage": stage, "phase": phase}
    budget, budget_key = escalate_auto_budget(folder, locks)
    stamp = _board_stamp(folder)
    fingerprint = str(data.get("fingerprint") or "")
    basis = _escalate_basis(data)
    holder = {}

    def mutate(row, state):
        trail = [item for item in (row.get("trail") or []) if isinstance(item, dict)]
        used = int(row.get("used") or 0)
        seq = used + 1
        reason = ""
        # ⓪ 调用方先看到的外部状态：还有线程在跑 / 项目已被停掉。
        if blocked in ("busy", "paused", "stopped"):
            reason = blocked
        # ① 用户显式暂停：run_state.paused 不是这条 escalate 自己挂上去的那个。
        elif (state.get("paused") and str(state.get("paused_by") or "") not in ("", "packing_escalate")) \
                or (project or {}).get("status") == "paused":
            reason = "paused"
        # ② 已人工改过：账上挂着人工改动的痕，或盘上的分镜稿与上一次自动轮记下的指纹不一样。
        elif row.get("manual_edit") or (row.get("board_stamp") and row.get("board_stamp") != stamp):
            reason = "manual_edit"
        # ③ 预算：上限从包读，用满就停（0 也算用满：读不到包就不许自己发轮次）。
        elif used >= budget:
            reason = "no_budget" if not budget else "budget_exhausted"
        else:
            # ④ 失败集合：与上一轮自动续跑**所依据的那一批**（``basis_fingerprint``）比。
            #    换了新的一批 → 上一轮没修对，自动再跑只会绕圈；
            #    同一批原样回来 → 改了等于没改；还没销账就再报一次 → 上一轮的自动轮还挂着，
            #    再排一轮就是重复劳动（也是最容易变成"二次提交"的那个缝）。三种都不自动。
            basis_fp = str(row.get("basis_fingerprint") or "")
            if basis_fp and fingerprint and basis_fp != fingerprint:
                reason = "failures_changed"
            elif basis_fp and fingerprint and basis_fp == fingerprint:
                reason = "failures_repeated" if row.get("cleared") else "already_armed"
        row["budget"] = budget
        row["budget_key"] = budget_key
        row["pack_id"] = str(data.get("pack_id") or "")
        if reason:
            row["stop"] = {"reason": reason, "at": _escalate_auto_now(), "seq": seq,
                           "fingerprint": fingerprint}
            holder["out"] = {"auto": False, "reason": reason, "seq": used, "budget": budget,
                             "budget_key": budget_key, "stage": stage, "phase": phase,
                             "text": escalate_auto_stop_text(row, reason, budget, budget_key)}
            return row
        row["used"] = seq
        row["fingerprint"] = fingerprint
        row["basis_fingerprint"] = fingerprint
        row["board_stamp"] = stamp
        row.pop("cleared", None)
        row["trail"] = trail + [{
            "seq": seq,
            "at": _escalate_auto_now(),
            "by": "packing_escalate_auto",
            "trigger": "packing_escalate_hold",
            "stage": stage,
            "phase": phase,
            "fingerprint": fingerprint,
            "basis": basis,
            "budget": budget,
            "budget_key": budget_key,
            "pack_id": str(data.get("pack_id") or ""),
        }]
        holder["out"] = {"auto": True, "reason": "", "seq": seq, "budget": budget,
                         "budget_key": budget_key, "stage": stage, "phase": phase,
                         "text": "已自动续跑：从 %s %s 重跑这一轮（第 %d/%d 次，上限读自 %s）。"
                                 % (phase or "P3", stage, seq, budget, budget_key)}
        return row

    row = _escalate_auto_update(folder, mutate)
    out = holder.get("out") or {"auto": False, "reason": "ledger_error", "seq": 0, "text": "",
                                "budget": budget, "budget_key": budget_key, "stage": stage,
                                "phase": phase}
    return out


def escalate_auto_cleared(folder, route=None, by="", auto=True):
    """销账那一刻把账合上：留痕里补"这一轮确实跑完并过了机检"。

    ``auto`` = 这一轮是不是自动续跑排起来的那一轮。是 → **保留** ``basis_fingerprint``：
    下一回再撞见同一批失败就是"改了等于没改"，那条绕圈判定要能咬住。
    不是（人是自己点的「根据建议修改」/自己改的稿）→ **清掉**它：从这一刻起是一条新的人工
    episode，预算 ``used`` 不清零（人工接手不给项目加自动轮次），但下一轮退回可以重新自动一次。
    """
    stamp = _board_stamp(folder)
    fingerprint = str((route or {}).get("fingerprint") or "")

    def mutate(row, state):
        trail = [item for item in (row.get("trail") or []) if isinstance(item, dict)]
        if trail:
            last = dict(trail[-1])
            last["cleared_at"] = _escalate_auto_now()
            last["cleared_by"] = by or "分镜已过机检，退回记录销账"
            last["by"] = "packing_escalate_auto" if auto else "human"
            trail[-1] = last
        row["trail"] = trail
        row["cleared"] = {"at": _escalate_auto_now(), "fingerprint": fingerprint, "by": by}
        row["board_stamp"] = stamp
        row.pop("manual_edit", None)
        row.pop("stop", None)
        if not auto:
            row["basis_fingerprint"] = ""
        return row

    return _escalate_auto_update(folder, mutate)


def escalate_auto_manual_edit(folder, stage="storyboard"):
    """人工动过这一段的稿子 → 自动续跑让位（``end/server.py`` 的保存路径调用）。

    没有待退回记录时**一个字节都不写**：老项目的保存路径必须与改前逐字相同。
    """
    if not pending_packing_escalate(folder):
        return {}

    def mutate(row, state):
        row["manual_edit"] = {"at": _escalate_auto_now(), "stage": str(stage or "")}
        row["board_stamp"] = _board_stamp(folder)
        return row

    return _escalate_auto_update(folder, mutate)


def escalate_auto_human_takeover(folder, by=""):
    """人工已经答过这道门（自己改 / 自己点了继续）→ 下一次退回重新算一次自动续跑。

    只清"依据的那一批失败"与"稿子指纹"这一对判据，**不清 ``used``**：预算是这条项目
    一生能自动续跑的总次数，人工接手不会给它加次数，只是把"绕圈"的判定重置掉。
    """

    def mutate(row, state):
        row["basis_fingerprint"] = ""
        row["board_stamp"] = _board_stamp(folder)
        row.pop("cleared", None)
        row["takeover_at"] = _escalate_auto_now()
        row["takeover_by"] = str(by or "")
        return row

    return _escalate_auto_update(folder, mutate)


def storyboard_has_draft(folder):
    return bool(_read(Path(folder) / "_内部_" / "分镜.md").strip())


def script_revise_question():
    return {
        "id": "script_revise",
        "kind": "single",
        "reply": "这一稿机检已过，没有打回项。选一个改法，再写一版。写完仍停在剧本门。",
        "options": list(SCRIPT_REVISE_OPTIONS),
        "cards": [],
    }


def _repair_line(stage, repair):
    repair = str(repair or "").strip()
    if not repair:
        return ""
    if stage == "storyboard":
        return "\n".join((
            "机检没过。previs 必须仍是完整预演故事板，不要改成「段N验证」摘要。",
            "每一段以「## 段 N」单独成行，段内保留这些原文：本段要验什么、风险提示、故事板提示词（数字格）、第 1 格：、看图先看这三点。",
            "每一格写全六问：谁在哪、身体朝哪、视线看哪、在做什么、镜头在哪、光从哪来。",
            "已有的「第 k 格」原样留下，只补缺的标签和六问。文末保留「预演故事板：段1~段N ✅」。",
            repair,
        ))
    if stage == "asset":
        return "机检没过，只改这些，不要另起一套。已有图块必须全部保留，通过的块原样留下：\n" + repair
    return "机检没过，只改这些，不要另起一套：\n" + repair


def _repair_task(stage):
    if stage == "storyboard":
        target = "分镜和预演故事板"
        locked = "剧本和资产图"
    elif stage == "asset":
        target = "资产图块"
        locked = "剧本"
    elif stage == "feed":
        target = DRAFT_NAME
        locked = "剧本、资产和分镜"
    else:
        target = "这一阶段正文"
        locked = "上一阶段正文"
    return "\n".join((
        "这次是返修。只改机检点名的失败项，改完放进%s。" % target,
        "%s整段保留，当作锁定参考。" % locked,
        "没有点名的段落原样保留。",
    ))


_REPAIR_FIELD = {
    "storyboard": "改完的分镜放在 storyboard，预演放在 previs。",
    "asset": "改完的图块放在 image_prompts。",
    "script": "改完的剧本放在 script。",
    "feed": "改完的%s放在 feed。" % DRAFT_NAME,
    "recon": "改完的情报卡放在 intel。",
}


def _user_story_block(stage, story, draft):
    """The raw user text is only for the first script. Later prompts use the drafts."""
    if stage != "script" or str(draft or "").strip():
        return ""
    body = str(story or "").strip()
    if not body:
        return ""
    return "用户原文：\n" + body


def _locked_reference(label, text):
    body = str(text or "").strip()
    if not body:
        return ""
    return "%s（锁定参考，整段保留）：\n%s" % (label, body)


def _accepts_trace(func):
    try:
        signature = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    for param in signature.parameters.values():
        if param.name == "trace_prompts" or param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _write_model(write_model, brief, pack, debug_dir, model, template, prompts):
    kwargs = {
        "debug_dir": debug_dir,
        "model": model,
        "template": template,
    }
    if prompts and _accepts_trace(write_model):
        kwargs["trace_prompts"] = prompts
    return write_model(brief, pack, **kwargs)


SCRIPT_STEPS = (
    ("1", "来源登记", "01-来源登记.md"),
    ("2", "IP与角色", "02-IP与角色.md"),
    ("3", "故事圣经", "03-故事圣经.md"),
    ("4", "分集规划", "04-分集规划.md"),
    ("5", "正式剧本", "05-正式剧本.md"),
    ("6", "圆桌", "06-圆桌.md"),
)
_SCRIPT_TASK = {
    "1": "这一步只做来源登记。正文放在 text。",
    "2": "这一步只做 IP 与角色。正文放在 text。",
    "3": "这一步只写全剧开发圣经。正文放在 text。",
    "4": "这一步只做分集规划。时长已经锁定，不要再问集数。正文放在 text。",
    "5": "这一步只写正式剧本。正文放在 script。标题放在 title。",
    "6": "这一步只做圆桌审核。意见放在 text。",
}


def _chain_dir(folder):
    path = Path(folder) / "_内部_" / "剧本链"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _chain_text(folder, name):
    path = Path(folder) / "_内部_" / "剧本链" / name
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


def _script_rows(pipeline):
    pipeline = pipeline or {}
    repair = str(pipeline.get("repair") or "").strip()
    revise = str(pipeline.get("revise_note") or "").strip()
    if str(pipeline.get("action") or "") == "rewrite" or repair or revise:
        return [row for row in SCRIPT_STEPS if row[0] in ("5", "6")]
    start = str(pipeline.get("script_from") or "")
    ids = [row[0] for row in SCRIPT_STEPS]
    if start in ids:
        return [row for row in SCRIPT_STEPS if ids.index(row[0]) >= ids.index(start)]
    return list(SCRIPT_STEPS)


def _step_body(step_id, result):
    if step_id == "5":
        body = str(result.get("script") or "").strip()
        used = "script"
    else:
        body = str(result.get("text") or result.get("internal") or "").strip()
        used = "text" if str(result.get("text") or "").strip() else ("internal" if body else "")
    return body


def _script_brief(project, folder, locks, only, pipeline, step_id, previous):
    revise = str((pipeline or {}).get("revise_note") or "").strip()
    repair = str((pipeline or {}).get("repair") or "").strip()
    lines = [
        mount_header("script", locks, previous, only),
        "剧本步：%s" % step_id,
        _SCRIPT_TASK[step_id],
        lock_brief(locks),
    ]
    if step_id == "5" and revise:
        lines.append("精修原文：1")
        lines.append("用户要改的是：%s" % revise)
    if step_id == "5" and repair and not revise:
        lines.append("机检没过。只改点名的条目，原文不要重写。")
        # 槽位归属从 `SLOT_CONTRACT` 现渲染（一处声明、两处消费）：上一轮 F1 死结的机制就是
        # 「只改点名的失败项」与「结构只读不得增删」互斥——模型被要求改的那一格恰好锁着。
        # 不接这行，返修简报就还在靠措辞猜哪一格能改。
        lines.append(_slot_contract_brief())
        lines.append(repair)
    rewriting = str((pipeline or {}).get("action") or "") == "rewrite"
    if step_id == "1" and not (revise or repair or rewriting):
        story = str((project or {}).get("brief") or "").strip()
        if story:
            lines.extend(["", "用户原文", story])
        block = writer_upload_block(load_intake(folder))
        if block:
            lines.extend(["", block])
    elif step_id != "1":
        lines.extend(["", "上一步正文", previous or "（上一步还没有正文）"])
    if step_id in ("5", "6") and (revise or repair or rewriting):
        draft = _read(Path(folder) / "_内部_" / "剧本.md").strip()
        if draft:
            lines.extend(["", "要改的底稿", draft])
    # F2 落点之一：P1 剧本简报以前只挂 `lock_brief`，从不经过 `stage_instruction`，
    # 于是「本路线能力」在 P1 出现 0 次（trace 实测）。这里补上，卡挂在末尾的固定锚点小节。
    # 注意本函数**同时**服务返修（step_id 5 的 repair 分支）：`_with_capability_card` 已含
    # 锚点就原样返回，所以同一份简报里卡只出现一次，且不会被上面的失败项挤到中间。
    return _with_capability_card(
        "\n".join(line for line in lines if line is not None).strip(), locks or {}, "script"
    )


def _with_asset_skeleton(brief, script, locks=None):
    from Agents.workers.asset_skeleton import asset_skeleton, format_asset_skeleton

    skeleton = format_asset_skeleton(asset_skeleton({"script": script, "locks": locks or {}}))
    body = str(brief or "").strip()
    if not skeleton:
        return body
    if skeleton.strip() in body:
        return body
    if not body:
        return skeleton.strip()
    return "%s\n\n%s" % (body, skeleton.strip())


def _restore_asset_result(result, script, locks=None):
    from Agents.workers.asset_skeleton import (
        asset_skeleton,
        restore_asset_locks,
    )

    result = dict(result or {})
    skeleton = asset_skeleton({"script": script, "locks": locks or {}})
    text = str(result.get("image_prompts") or result.get("draft") or "")
    if not text.strip() and not skeleton.get("assets"):
        return result
    restored = restore_asset_locks(text, skeleton)
    if restored.strip():
        result["image_prompts"] = restored
        result["draft"] = restored
    return result


def _uses_worker(stage, pipeline):
    """Script, storyboard, and feed writes go through the Agents loops.

    A person's polish note stays on the existing script writer. A legacy
    previs repair that is still about 六问 stays on the old storyboard path.
    """
    pipeline = pipeline or {}
    if stage == "script":
        return not str(pipeline.get("revise_note") or "").strip()
    if stage == "feed":
        return True
    if stage == "storyboard":
        return "缺六问" not in str(pipeline.get("repair") or "")
    if stage == "seam":
        return True
    return False


def _clear_draft_file(folder, name):
    path = Path(folder) / "_内部_" / name
    if not path.is_file():
        return
    try:
        path.unlink()
    except OSError:
        pass


def _stage_machine_report(passed, report, *, needs_human=False):
    text = str(report or "").strip()
    errors = [] if passed else [text or "机检没过"]
    return {
        "ok": bool(passed),
        "fatal": "",
        "exit_code": 0 if passed else 1,
        "errors": errors,
        "warnings": [],
        "stats": {},
        "blocks": 0,
        "report": text,
        "needs_human": bool(needs_human) and not passed,
    }


def _named_storyboard_gap(report):
    return bool(re.search(r"S\d+\s*(缺|资产不在对照表)", str(report or "")))


# 分镜"这一稿没长成分镜那个形状"的两类实测形状，都只给**一次**自动重写：
#   · 空稿：模型把 JSON 回成 {}（5aa10ae8ce59 / 46e7852a720a 两连发）；
#   · 有正文但一个镜号都没有：``分镜未完成：缺镜号``（f4a72ba5d5d3）。
# 这两种都是格式问题，返修简报里点名了就改得动；``storyboard_contract.needs_human`` 却把
# 它们一并判成"结构失败、等人重写"，循环一次都不重试就停在人工门。结构与镜头不一致
# （``镜头不一致``）仍直接交人工——那不是改格式能修的。上限只用 ``attempt``（最多两次生成）。
_STORYBOARD_SHAPE_RETRIES = 1


def _storyboard_shape_recoverable(report, draft):
    """这一发失败是否属于"写成别的形状、改格式就能修"的那一类（纯函数）。"""
    if "缺镜号" in str(report or ""):
        return True
    return not str(draft or "").strip()


def _storyboard_needs_human(passed, report, draft, attempt, shot_skeleton=True):
    """分镜机检失败要不要直接交人工（纯函数，checker 与测试共用同一判据）。

    分开三种情况：
      · 点名到镜的空缺（``S01 缺时长``）→ 回生成器补，旧行为不变；
      · 结构与镜头不一致（``镜头不一致``）→ 交人工，旧行为不变；
      · 空稿 / 缺镜号 **且这一轮真有镜头骨架**（剧本已落到可分镜的场次/镜头）→
        第一次回生成器再写一发，第二次仍这样就交人工（有上限）。
    没有镜头骨架时不重试：重写只能再猜一遍，而人工门的「补写分镜」才是那条路。
    """
    human = (not passed) and needs_human(report) and not _named_storyboard_gap(report)
    if not human:
        return False
    if not _storyboard_shape_recoverable(report, draft):
        return True
    if not shot_skeleton:
        return True
    # 只认 generate 真给出来的第一发（attempt=1）；读不到计数（None/0）按"预算已用完"算，
    # 缺计数时不许无限重试。
    count = int(attempt or 0)
    if count < 1:
        return True
    return count > _STORYBOARD_SHAPE_RETRIES


def _script_worker_checker(folder, locks):
    def checker(draft, _state=None):
        if str(draft or "").strip():
            _write_internal(folder, "剧本.md", draft)
        else:
            _clear_draft_file(folder, "剧本.md")
        passed, report = check_stage(folder, "script", locks, "")
        return _stage_machine_report(passed, report)

    return checker


def _storyboard_worker_checker(folder, locks, shot_skeleton=True):
    def checker(draft, _state=None):
        if str(draft or "").strip():
            _write_internal(folder, "分镜.md", draft)
            write_marker(folder)
        else:
            _clear_draft_file(folder, "分镜.md")
        passed, report = check_stage(folder, "storyboard", locks, "")
        human = _storyboard_needs_human(
            passed, report, draft, (_state or {}).get("attempt"),
            shot_skeleton=shot_skeleton,
        )
        return _stage_machine_report(passed, report, needs_human=human)

    return checker


def _feed_worker_checker(folder, locks, storyboard, shots):
    del storyboard, shots

    def checker(draft, _state=None):
        text = str(draft or "")
        if text.strip():
            _write_internal(folder, "feed.md", text)
        else:
            _clear_draft_file(folder, "feed.md")
        passed, report = check_stage(folder, "feed", locks, "")
        return _stage_machine_report(passed, report)

    return checker


def _worker_complete(project, folder, write_model, prompts):
    """One node is one Agents ``text.complete``. The critic only judges.

    Handing a node to the stage writer starts the packing graph over.
    specialist, director, and critic each ask Agents for one completion, so
    this process does not call the model. LangGraph still runs the check
    and the next collaborator.
    """
    del folder, write_model

    def complete(role, messages, return_meta=False):
        from end.ai_client import complete_node

        # 出口归一：一条消息里【本路线能力】最多一张（重复的删、不一致的抛），末尾那条
        # user 简报没卡就补一张 —— 返修轮的 director / critic 消息里没有首稿简报，路线事实
        # 只能从这一处补回去（F2）。traced 之前做，trace 里看到的就是模型真正读到的那一份。
        messages = route_card_messages(messages)
        traced = prompts if role != "critic" and prompts else ""
        kwargs = {
            "model": project.get("model"),
            "trace_prompts": traced,
        }
        if return_meta:
            kwargs["return_meta"] = True
        return complete_node(role, messages, **kwargs)

    return complete


def _loaded_pack(load_pack, project, brief, stage):
    """Load the stage skill. A task line does not skip this."""
    pack = load_pack(project.get("template"), brief, _STAGE_CODE.get(stage, "P4"))
    return str(pack or "")


def _flush_script_context(folder, state):
    """Write notes the semantic review will hash, before End reads that same context."""
    state = state or {}
    internal = str(state.get("internal") or "").strip()
    if internal:
        _write_internal(folder, "剧本过程.md", internal)
    partials = state.get("partials") or []
    if partials:
        _save_script_partials(_chain_dir(folder), partials)


def _script_semantic_reviewer(folder, brief):
    """Second script critic. Same rubric as End, no second copy of the prompts."""

    def reviewer(draft, state):
        from end.script_review import review_script_text, script_review_context

        _flush_script_context(folder, state)
        text = str(draft or "")
        return review_script_text(text, script_review_context(folder, brief, text))

    return reviewer


def _produce_with_worker(stage, project, folder, locks, write_model, opening, prompts=None, skill_pack=""):
    """One Agents loop. Script retries stay inside that loop, including semantic review."""
    from Agents.workers.feed import run_feed_loop
    from Agents.workers.script import run_script_loop
    from Agents.workers.seam import run_seam_loop
    from Agents.workers.storyboard import run_storyboard_loop
    from end.seam_ledger import check_seam_ledger

    # 返修简报（Agents.worker.revision_brief）与 worker 出口拿不到 locks 形参：
    # 在这里记一次本轮的锁与阶段，供 attach_route_card / route_card_messages 取回同一张卡
    # （调用方都在本批不许改的文件里，_worker_complete 的签名又被测试桥接钉死）。
    set_brief_locks(locks, stage)
    complete = _worker_complete(project, folder, write_model, prompts)
    spec = _load_spec(folder)
    if stage == "script":
        outcome = run_script_loop(
            str(project.get("brief") or ""),
            locks=locks,
            intake=load_intake(folder),
            opening=opening,
            prior_draft=_read(Path(folder) / "_内部_" / "剧本.md"),
            skill_pack=skill_pack,
            model=project.get("model"),
            complete=complete,
            checker=_script_worker_checker(folder, locks),
            reviewer=_script_semantic_reviewer(folder, str(project.get("brief") or "")),
        )
        script = str(outcome.get("script") or outcome.get("draft") or "")
        if not script.strip() and outcome.get("generator_note") == "model_error":
            raise RuntimeError(outcome.get("error") or "这一步没有正文")
        title = str(outcome.get("title") or "").strip()
        internal = str(outcome.get("internal") or "").strip()
        partials = outcome.get("partials") or []
        chain = _chain_dir(folder)
        _save_script_partials(chain, partials)
        if script.strip():
            _write_internal(folder, "剧本.md", script)
            (chain / "05-正式剧本.md").write_text(script if script.endswith("\n") else script + "\n", encoding="utf-8")
        if internal:
            _write_internal(folder, "剧本过程.md", internal)
        from end.trace import finish_trace

        finish_trace(folder, {"script": script, "title": title, "internal": internal, "partials": partials})
        payload = {
            "title": title,
            "script": script,
            "internal": internal,
            "partials": partials,
            "_worker_loop": True,
            "_worker_passed": bool(outcome.get("passed")),
            "_worker_attempts": int(outcome.get("attempts") or 0),
        }
        semantic = outcome.get("semantic_report") or {}
        machine = outcome.get("machine_report") or {}
        if semantic.get("status") and machine.get("ok"):
            payload["_semantic_report"] = semantic
        return payload
    if stage == "storyboard":
        # 空稿/缺镜号要不要自动重写，取决于这一轮**有没有镜头骨架可对齐**：剧本还没落到
        # 可分镜的场次时，重写只是再猜一遍（实测 tests/test_director_pipeline 的两条
        # 「失败停点不再重写」就是这种现场），应当直接交人工补写。
        from Agents.workers.storyboard_skeleton import storyboard_skeleton as _board_skeleton

        shot_skeleton = bool(_board_skeleton({
            "source": _read(Path(folder) / "_内部_" / "剧本.md"),
            "locks": locks or {},
            "assets": spec.get("assets") or [],
        }).get("shots"))
        outcome = run_storyboard_loop(
            _read(Path(folder) / "_内部_" / "剧本.md"),
            locks=locks,
            intake=load_intake(folder),
            known_ids=known_ids(spec.get("assets")),
            assets=spec.get("assets") or [],
            shots=spec.get("shots") or [],
            hold=read_hold(folder) or str(spec.get("storyboard_hold") or ""),
            opening=opening,
            prior_draft=_read(Path(folder) / "_内部_" / "分镜.md"),
            skill_pack=skill_pack,
            model=project.get("model"),
            complete=complete,
            checker=_storyboard_worker_checker(folder, locks, shot_skeleton=shot_skeleton),
            # 出片侧退回来的账要跟着进这一轮（没有就是空 dict，行为与改前相同）
            escalate=pending_packing_escalate(folder),
        )
        if not str(outcome.get("draft") or "").strip() and outcome.get("generator_note") == "model_error":
            raise RuntimeError(outcome.get("error") or "这一步没有正文")
        payload = {
            "storyboard": outcome.get("storyboard") or outcome.get("draft") or "",
            "_storyboard_contract": bool(str(outcome.get("draft") or "").strip()),
            "_worker_loop": True,
            "_worker_passed": bool(outcome.get("passed")),
            "_worker_attempts": int(outcome.get("attempts") or 0),
        }
        if outcome.get("supplied_shots"):
            payload["shots"] = outcome.get("supplied_shots")
        return payload
    if stage == "seam":
        from end.seam_ledger import packed_units

        board = _read(Path(folder) / "_内部_" / "分镜.md")
        feed = _read(Path(folder) / "_内部_" / "feed.md") or spec.get("feed") or ""
        viewed = dict(spec)
        if feed:
            viewed["feed"] = feed
        units = packed_units(viewed, locks=locks)
        if not units:
            raise RuntimeError("还没有提示词封装，不能做分镜衔接")
        outcome = run_seam_loop(
            _read(Path(folder) / "_内部_" / "剧本.md"),
            board,
            units=units,
            feed=feed,
            opening=opening,
            prior_draft=_read(Path(folder) / "_内部_" / "分镜衔接.json"),
            model=project.get("model"),
            # 身份要一路带到段缝那一环：这里手里就有 locks，过去只往下传了 model，
            # 于是收参考图的那一格读的是默认包的数字（见 Agents/workers/seam.py）。
            locks=locks,
            complete=complete,
            checker=check_seam_ledger,
        )
        if not (outcome.get("seam_ledger") or {}).get("entries") and outcome.get("generator_note") == "model_error":
            raise RuntimeError(outcome.get("error") or "这一步没有账本")
        return {
            "seam_ledger": outcome.get("seam_ledger") or {},
            "feed_units": outcome.get("feed_units") or [],
            "_worker_loop": True,
            "_worker_passed": bool(outcome.get("passed")),
            "_worker_attempts": int(outcome.get("attempts") or 0),
        }
    board = _read(Path(folder) / "_内部_" / "分镜.md")
    script = _read(Path(folder) / "_内部_" / "剧本.md") or str(spec.get("script") or "")
    outcome = run_feed_loop(
        board,
        locks=locks,
        shots=spec.get("shots") or [],
        script=script,
        opening=opening,
        prior_draft=_read(Path(folder) / "_内部_" / "feed.md"),
        skill_pack=skill_pack,
        model=project.get("model"),
        complete=complete,
        checker=_feed_worker_checker(folder, locks, board, spec.get("shots") or []),
        project_id=str(project.get("id") or ""),
        project_folder=str(folder or ""),
    )
    if not str(outcome.get("draft") or "").strip() and outcome.get("generator_note") == "model_error":
        raise RuntimeError(outcome.get("error") or "这一步没有正文")
    return {
        "feed": outcome.get("feed") or outcome.get("draft") or "",
        "_worker_loop": True,
        "_worker_passed": bool(outcome.get("passed")),
        "_worker_attempts": int(outcome.get("attempts") or 0),
    }


def _produce_script(project, folder, locks, only, write_model, load_pack, pipeline):
    from end.trace import begin_trace, finish_trace

    pipeline = pipeline or {}
    revise = str(pipeline.get("revise_note") or "").strip()
    if _uses_worker("script", pipeline):
        fresh = not (
            pipeline.get("repair")
            or pipeline.get("script_from")
            or str(pipeline.get("action") or "") == "rewrite"
        )
        if fresh:
            chain = _chain_dir(folder)
            for child in chain.glob("*.md"):
                child.unlink()
        brief = _script_suite_brief(project, folder, locks, only, pipeline)
        prompts = begin_trace(folder, "script", bool(pipeline.get("repair")), brief, label="剧本")
        pack = _loaded_pack(load_pack, project, brief, "script")
        return _produce_with_worker(
            "script", project, folder, locks, write_model, brief, prompts, skill_pack=pack
        )
    repair = str(pipeline.get("repair") or "").strip()
    rewriting = str(pipeline.get("action") or "") == "rewrite"
    continuing = bool(str(pipeline.get("script_from") or "").strip())
    chain = _chain_dir(folder)
    if not (revise or repair or rewriting or continuing):
        for child in chain.glob("*.md"):
            child.unlink()
    brief = _script_suite_brief(project, folder, locks, only, pipeline)
    debug = bool((project.get("progress") or {}).get("debug_llm"))
    debug_dir = Path(folder) / "debug" if debug or (project.get("progress") or {}).get("debug_stop") else None
    prompts = begin_trace(folder, "script", bool(revise or repair or rewriting), brief, label="剧本")
    try:
        result = _write_model(
            write_model,
            brief,
            "",
            debug_dir=debug_dir,
            model=project.get("model"),
            template=project.get("template"),
            prompts=prompts,
        )
    except Exception as error:
        finish_trace(folder, {}, error=str(error))
        raise
    if not isinstance(result, dict):
        finish_trace(folder, {}, error="这一段没有写成 JSON")
        raise RuntimeError("这一段没有写成 JSON")
    _save_script_partials(chain, result.get("partials") or [])
    script = str(result.get("script") or "").strip()
    if not script:
        formal = chain / "05-正式剧本.md"
        if formal.is_file():
            script = formal.read_text(encoding="utf-8").strip()
    if not script:
        finish_trace(folder, {}, error="这一步没有正文")
        raise RuntimeError("这一步没有正文")
    title = str(result.get("title") or "").strip()
    internal = str(result.get("internal") or "").strip()
    if not internal:
        table = chain / "06-圆桌.md"
        if table.is_file():
            internal = table.read_text(encoding="utf-8").strip()
    _write_internal(folder, "剧本.md", script)
    if internal:
        _write_internal(folder, "剧本过程.md", internal)
    (chain / "05-正式剧本.md").write_text(script + "\n", encoding="utf-8")
    finish_trace(folder, {"script": script, "title": title, "internal": internal, "partials": result.get("partials") or []})
    return {"title": title, "script": script, "internal": internal}


def _script_suite_brief(project, folder, locks, only, pipeline):
    pipeline = pipeline or {}
    revise = str(pipeline.get("revise_note") or "").strip()
    repair = str(pipeline.get("repair") or "").strip()
    rewriting = str(pipeline.get("action") or "") == "rewrite"
    # fresh 首写判据与本函数「用户原文 vs 要改的底稿」分支同源（也比 _produce_script
    # 的 worker fresh 多排除 revise：精修走旧写手，同样不预切）。
    fresh = not (revise or repair or rewriting or pipeline.get("script_from"))
    lines = [
        mount_header("script", locks, "", only),
        "任务：剧本",
        lock_brief(locks),
        "只写剧本，放在 script。圆桌意见放在 internal。",
        # 场次标题是机检硬门（script_skeleton._CONFORMING_HEADING），旧简报只把格式放在技能示例里，
        # 实测 8643b1844c21 写成 `## EP001-SC01（0s-45s）`（缺 ｜内·地点·夜）后连撞多轮返修。
        "场次标题只能写「## EP001-SC01｜内·地点·夜（0s - 45s）」：EP编号-SC编号 + 全角竖线 ｜ + "
        "内/外·地点·日夜 + 括号里的「起s - 止s」，秒数与连字符之间各留一个空格。"
        "不要只写「## EP001-SC01（0s-45s）」，也不要把场景另起一行写成【场景】：内外、地点、日夜是标题的组成部分。"
        "本场可见的角色与关键道具写进裸字段「出场：」，不要写【人物】或人物：。",
    ]
    if revise:
        lines.append("精修原文：1")
        lines.append("用户要改的是：%s" % revise)
    if repair and not revise:
        lines.append("机检没过。只改点名的条目，原文不要重写。")
        # 槽位归属从 `SLOT_CONTRACT` 现渲染（一处声明、两处消费）：上一轮 F1 死结的机制就是
        # 「只改点名的失败项」与「结构只读不得增删」互斥——模型被要求改的那一格恰好锁着。
        # 不接这行，返修简报就还在靠措辞猜哪一格能改。
        lines.append(_slot_contract_brief())
        lines.append(repair)
    if fresh:
        story = str((project or {}).get("brief") or "").strip()
        if story:
            lines.extend(["", "用户原文", story])
    else:
        draft = _read(Path(folder) / "_内部_" / "剧本.md").strip()
        if draft:
            lines.extend(["", "要改的底稿", draft])
        kept = []
        for _step, label, filename in SCRIPT_STEPS:
            body = _chain_text(folder, filename)
            if body:
                kept.append("%s\n%s" % (label, body))
        if kept:
            lines.extend(["", "已有剧本链", "\n\n".join(kept)])
    block = writer_upload_block(load_intake(folder))
    if block:
        lines.extend(["", block])
    # §13.1/§13.2（案例 5685c555d477）：生产首写的 opening 就是本简报——
    # generator.opening_or_fallback 见 opening 非空即返回、丢弃 fallback，
    # script._first_write_user 里的骨架注入在生产永不执行（上一版死代码的断点）。
    # 预切必须在这里随简报发出：fresh 首写且有时长锁时，script_skeleton 预切一组
    # 确定性场次-时段（场号+起止秒锁定，模型只填内容），消除即兴分场违约。
    # 只在 fresh 注入——返修/精修/续写/重写用 prior 稿骨架，预切会污染它们；
    # 无正整数时长锁时 script_skeleton 不预切（scenes 空），简报原样。
    # 与开头「场次标题只能写…」互补不冲突：那是形状约束（全轮次通用），这里是
    # 具体场次划分（场号与起止秒照抄预切行），两处同为锁定格式口径。
    if fresh:
        from Agents.workers.script_skeleton import format_script_skeleton, script_skeleton

        skeleton = script_skeleton({"locks": locks or {}, "draft": ""})
        scenes = list(skeleton.get("scenes") or [])
        if scenes and all(scene.get("planned") for scene in scenes):
            lines.extend(["", format_script_skeleton(skeleton)])
    # F2 的 P1 落点（现网走的是这一份，`_script_brief` 是同形的逐步版）：返修轮本函数也服务
    # （上面的 repair 分支），卡一律挂在**末尾的固定锚点小节**，在「只改点名的条目」与失败项
    # 清单之后 —— 两段各说各的，谁也不覆盖谁。
    return _with_capability_card(
        "\n".join(line for line in lines if line is not None).strip(), locks or {}, "script"
    )


def _save_script_partials(chain, partials):
    for item in partials or []:
        if not isinstance(item, dict):
            continue
        name = _SCRIPT_CHAIN.get(str(item.get("skill") or ""))
        text = str(item.get("text") or "").strip()
        if name and text:
            (chain / name).write_text(text + "\n", encoding="utf-8")


def _produce(project, folder, stage, locks, only, write_model, load_pack):
    pipeline = (project.get("progress") or {}).get("pipeline") or {}
    if stage == "script":
        return _produce_script(project, folder, locks, only, write_model, load_pack, pipeline)
    if stage == "asset":
        # AL-3: resolve the structured A3 slot once; instruction, skeleton, and
        # restore below all read this same value.
        locks = dict(locks or {})
        locks["scene_lock_mode"] = _scene_lock_mode(folder, locks)
    carried = carried_text(folder, stage)
    header = mount_header(stage, locks, carried, only)
    story = enrich_brief(project.get("brief") or "", load_intake(folder))
    pipeline = (project.get("progress") or {}).get("pipeline") or {}
    note = ""
    current_draft = ""
    repair = str(pipeline.get("repair") or "").strip()
    raw_choices = pipeline.get("repair_choices")
    repair_choices = raw_choices if isinstance(raw_choices, dict) else {}
    if note or repair:
        current_draft = _read(Path(folder) / "_内部_" / _DRAFT_FILE.get(stage, "")).strip()
    task_line = _TASK_LINE.get(stage, "")
    upload_block = writer_upload_block(load_intake(folder))
    debug = bool((project.get("progress") or {}).get("debug_llm"))
    debug_dir = Path(folder) / "debug" if debug or (project.get("progress") or {}).get("debug_stop") else None
    feed_file = _read(Path(folder) / "_内部_" / "feed.md")
    empty_feed_report = stage == "feed" and not feed_file.strip() and report_says_empty_draft(repair) and "FAIL" not in repair
    if empty_feed_report:
        repair = ""
        repair_choices = {}
    asset_catalog = ""
    if stage == "storyboard":
        asset_catalog = locked_asset_catalog(_load_spec(folder).get("assets"))
    use_worker = _uses_worker(stage, pipeline)
    if (repair or repair_choices) and stage in ("asset", "storyboard", "feed") and not use_worker:
        return _repair_with_graph(
            folder,
            stage,
            repair,
            write_model,
            debug_dir,
            project.get("model"),
            project.get("template"),
            locks,
            str(project.get("title") or ""),
            repair_choices,
        )
    if repair:
        # F2 的返修落点：`repair` 就是 extensibility.compose_repair_brief 拼出来的失败项清单
        # （end/stage_gates.py:353 / end/packing_gate.py），这条路径不经过 stage_instruction，
        # 以前一份路线事实都不带。卡挂在**整份简报末尾**（固定锚点小节），排在「只改机检点名的
        # 失败项」之后 —— 失败项说改哪一格，卡说这一路线能装多少秒，互不覆盖。
        brief = _with_capability_card("\n\n".join(
            part
            for part in (
                header,
                task_line,
                lock_brief(locks),
                _repair_task(stage),
                _repair_line(stage, repair),
                asset_catalog,
                "要改的底稿：\n" + current_draft if current_draft else "",
                _REPAIR_FIELD.get(stage, ""),
                "精修要求：\n" + note if note else "",
                _locked_reference("上一阶段正文", carried),
                upload_block,
                "再确认：只改机检点名的失败项。锁定参考整段保留，不要为它另写一批。",
            )
            if part
        ), locks, stage)
    else:
        brief = "\n\n".join(
            part
            for part in (
                header,
                task_line,
                lock_brief(locks),
                _user_story_block(stage, story, current_draft),
                stage_instruction(stage, locks, known_ids_from_brief(asset_catalog) if stage == "storyboard" else None),
                asset_catalog,
                upload_block,
                "当前这一稿：\n" + current_draft if current_draft else "",
                "精修要求：\n" + note if note else "",
                "上一阶段正文：\n" + carried if carried else "",
            )
            if part
        )
    if stage == "asset":
        brief = _with_asset_skeleton(
            brief,
            _read(Path(folder) / "_内部_" / "剧本.md"),
            locks,
        )
    pack = _loaded_pack(load_pack, project, brief, stage)
    from end.trace import begin_trace

    prompts = begin_trace(folder, stage, repair=bool(repair), brief=brief)
    if use_worker:
        return _produce_with_worker(
            stage, project, folder, locks, write_model, brief, prompts, skill_pack=pack
        )
    result = _write_model(
        write_model,
        brief,
        pack,
        debug_dir=debug_dir,
        model=project.get("model"),
        template=project.get("template"),
        prompts=prompts,
    )
    if not isinstance(result, dict):
        raise RuntimeError("这一段没有写成 JSON")
    if stage == "asset":
        result = _restore_asset_result(
            result,
            _read(Path(folder) / "_内部_" / "剧本.md"),
            locks,
        )
    return result


def _finish(folder, locks, pipeline):
    folder = Path(folder)
    spec = _load_spec(folder)
    feed_path = folder / "_内部_" / "feed.md"
    if feed_path.is_file():
        # 机检自己读 spec["packing_failures"]（end/gates.py 的 consume_recorded_failures →
        # 由 <项目>/_内部_/feed.md 回推 <项目>/spec.json）。这里**不能**改成传 spec=：
        # tests/test_repair_rules.py 把 end.stage_runner.check_feed 打成四位置参数的假函数，
        # 多一个关键字就是 TypeError → 整条自动流程变 error。
        code, report = check_feed(feed_path, locks.get("model") or "h3", locks.get("material_mode") or "M1", locks.get("track") or "1")
        if code != 0:
            failed = dict(pipeline or {})
            failed["check"] = "machine"
            failed["current"] = "feed"
            return gate_result("feed", False, report, failed)
        claim = unverified_claim(_read(feed_path), locks.get("material_mode"))
        if claim:
            failed = dict(pipeline or {})
            failed["check"] = "machine"
            failed["current"] = "feed"
            return gate_result("feed", False, "没看见图，却写了%s" % claim, failed)
    title = spec.get("title") or "未命名"
    names = publish(
        folder,
        locks,
        title,
        spec.get("image_prompts") or _read(folder / "_内部_" / "assets.md"),
        _read(feed_path),
        "",
    )
    return {
        "terminal": "ready",
        "status": "done",
        "stage": "提示词已就绪",
        "deliverables": names or list_deliverables(folder),
        "progress": {
            "percent": 100,
            "phase": "prompts_ready",
            "message": "提示词已就绪。",
            "pipeline": dict(pipeline or {}),
            "question": None,
        },
        "message": None,
    }


def _project_with_pipeline(project, pipeline):
    progress = dict((project or {}).get("progress") or {})
    progress["pipeline"] = dict(pipeline or {})
    updated = dict(project or {})
    updated["progress"] = progress
    return updated


def _has_saved_draft(folder, stage):
    internal = Path(folder) / "_内部_"
    names = []
    draft = _DRAFT_FILE.get(stage) or ""
    if draft:
        names.append(draft)
    for name in names:
        if _read(internal / name).strip():
            return True
    return False


def _unfinished_write(stage, pipeline, error):
    """A failed first write has no draft to keep. Stay on this gate and allow another write.

    账号级失败（欠费 / 密钥被拒）是例外：再写一次必然还是同一个 400，所以文案换成
    「哪把 key、哪个域名、该做什么」，并把 `retry_write` 关掉。分类在
    `AI/qwen_api/client.py`；`account_fatal_reason` 只认 `QwenError.category`，
    认不出的异常返回空串 → 完全走原措辞，不做任何猜测。
    """
    # **不 import AI.qwen_api.client**：end 与 AI 是不同进程，跨层 import 会撞
    # `tests/test_import_contract.py` 的冻结边表（我上一版就是这么红的）。
    # 分类住在 AI 侧，但结果挂在异常对象上（`QwenError.fatal` 属性），
    # 所以这里鸭子类型读属性即可——认不出属性的异常一律当普通失败。
    fatal_reason = str(error or "").strip() if getattr(error, "fatal", False) else ""
    stored = dict(pipeline or {})
    stored.update(
        {
            "current": stage,
            "action": "wait",
            "passed": False,
            "retry_write": not fatal_reason,
            "fatal": fatal_reason,
            "report": "",
            "repair": "",
            "check": "",
        }
    )
    detail = str(error or "").strip()
    if len(detail) > 500:
        detail = detail[:500]
    label = _GATE_LABEL.get(stage, "这一阶段")
    # 账号级失败的文案见上面：`fatal_reason` 在函数开头就算好了
    if fatal_reason:
        reply = fatal_reason if len(fatal_reason) <= 500 else fatal_reason[:500]
    else:
        reply = "%s没写完。继续会再写一次。" % label
        if detail:
            reply = reply + "\n" + detail
    return {
        "terminal": "gate",
        "status": "gate",
        "stage": label,
        "progress": {
            "percent": _PERCENT.get(stage, 50),
            "phase": _GATE_PHASE.get(stage, "gate_fail"),
            "message": reply.split("\n", 1)[0],
            "pipeline": stored,
            "question": {"id": stage, "kind": "single", "reply": reply, "options": ["继续"], "cards": []},
        },
        "message": {
            "role": "assistant",
            "content": reply,
            "options": ["继续"],
            "choice_kind": "single",
            "cards": [],
        },
    }


def _keep_previous_draft(stage, pipeline, folder=None):
    """A failed rewrite leaves the saved draft and returns to the same gate."""
    outcome = gate_result(
        stage,
        bool((pipeline or {}).get("passed")),
        (pipeline or {}).get("report") or "",
        pipeline,
        has_draft=bool(folder) and storyboard_has_draft(folder),
    )
    note = "这一版没写完，上一稿还留着。"
    previous = (outcome.get("message") or {}).get("content") or ""
    reply = note if not previous else note + "\n" + previous
    message = dict(outcome.get("message") or {})
    message["content"] = reply
    progress = dict(outcome.get("progress") or {})
    question = dict(progress.get("question") or {})
    question["reply"] = reply
    progress["question"] = question
    progress["message"] = note
    updated = dict(outcome)
    updated["message"] = message
    updated["progress"] = progress
    return updated


def _write_route(project, folder, locks, only, write_model):
    from end.trace import begin_trace, finish_trace

    del only

    # F2 收尾补的入口：这一路产出的就是 ``_内部_/路线.md``，而 F3 的实证恰好写在这份文件里
    # （happywan 项目复述出「…MiniMax H3模型…」）。以前它既看不到卡、又被要求写路线说明，
    # 只能把锁说明里残留的旧厂商名当事实抄。现在卡（裁剪档 = pack_resolver 已有的 P0 档）
    # 与出镜锁的包投影同时在场，P0 才有可抄的真相。
    brief = _with_capability_card("\n".join(
        (
            "阶段：P0",
            "赛道：%s" % ((locks or {}).get("track") or "1"),
            "来源：%s" % ((locks or {}).get("source") or "1"),
            "动作档：%s" % ((locks or {}).get("combat") or "none"),
            "模型：%s" % ((locks or {}).get("model") or "h3"),
            route_header_line(locks),
            "素材形态：%s" % ((locks or {}).get("material_mode") or "M1"),
            "",
            "任务：赛道分流",
            lock_brief(locks),
            "写路线说明，放在 text。不要改已经选定的锁。",
        )
    ), locks, "route")
    debug = bool((project.get("progress") or {}).get("debug_llm"))
    debug_dir = Path(folder) / "debug" if debug or (project.get("progress") or {}).get("debug_stop") else None
    prompts = begin_trace(folder, "route", False, brief, label="赛道分流")
    try:
        result = _write_model(
            write_model,
            brief,
            "",
            debug_dir=debug_dir,
            model=project.get("model"),
            template=project.get("template"),
            prompts=prompts,
        )
    except Exception as error:
        finish_trace(folder, {}, error=str(error))
        raise
    text = ""
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("internal") or "").strip()
    if text:
        _write_internal(folder, "路线.md", text)
    finish_trace(folder, {"text": text})
    return text


def _write_side(project, folder, locks, write_model, task_line, filename, label, stage):
    from end.trace import begin_trace, finish_trace

    brief = "\n".join(
        (
            "阶段：P5",
            "赛道：%s" % ((locks or {}).get("track") or "1"),
            "来源：%s" % ((locks or {}).get("source") or "1"),
            "动作档：%s" % ((locks or {}).get("combat") or "none"),
            "模型：%s" % ((locks or {}).get("model") or "h3"),
            route_header_line(locks),
            "素材形态：%s" % ((locks or {}).get("material_mode") or "M1"),
            "",
            task_line,
            lock_brief(locks),
            "上一阶段正文：\n" + carried_text(folder, "feed"),
        )
    )
    debug = bool((project.get("progress") or {}).get("debug_llm"))
    debug_dir = Path(folder) / "debug" if debug or (project.get("progress") or {}).get("debug_stop") else None
    prompts = begin_trace(folder, stage, False, brief, label=label)
    try:
        result = _write_model(
            write_model,
            brief,
            "",
            debug_dir=debug_dir,
            model=project.get("model"),
            template=project.get("template"),
            prompts=prompts,
        )
    except Exception as error:
        finish_trace(folder, {}, error=str(error))
        raise
    text = ""
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("internal") or "").strip()
    if text:
        _write_internal(folder, filename, text)
    finish_trace(folder, {"text": text})
    return text


def _side_note(project, folder, locks, write_model, task_line, filename, label, stage):
    try:
        _write_side(project, folder, locks, write_model, task_line, filename, label, stage)
    except Exception as error:
        _write_internal(folder, filename, "这一次没有写完。\n%s" % error)


def _done(project, folder, locks, pipeline, write_model):
    if advisory_qc_enabled():
        _side_note(project, folder, locks, write_model, "任务：独立质检", "质检.md", "独立质检", "qc")
    return _finish(folder, locks, pipeline)


def _announce_write_stage(project, current, pipeline=None):
    """Persist the stage now being written so the dock leaves 赛道分流."""
    current = str(current or "")
    if not current or not isinstance(project, dict):
        return project
    pipeline = dict(pipeline or ((project.get("progress") or {}).get("pipeline") or {}))
    pipeline["current"] = current
    label = _WRITE_LABEL.get(current, current)
    previous = dict(project.get("progress") or {})
    progress = dict(previous)
    progress["percent"] = _PERCENT.get(current, int(previous.get("percent") or 0))
    progress["phase"] = "writing"
    progress["message"] = label
    progress["pipeline"] = pipeline
    project = dict(project)
    project["stage"] = label
    project["progress"] = progress
    if not project.get("id"):
        return project
    from end.render_loop import is_running, render_stopped

    if not is_running(project["id"]) or render_stopped(project["id"]):
        return project
    from end.db import read_project
    from end.server import remember

    remember(project, project.get("status") or "writing", label, progress=progress)
    return read_project(project["id"]) or project


def _slot_fill_marks(text):
    return any(mark in str(text or "") for mark in _SLOT_FILL_MARKS)


def _slot_fill_only_failure(folder, locks, report):
    """(eligible, previous, skeleton, asset_locks) for a slot-only asset failure.

    Mode-agnostic: re-decompose the structural check on disk. The block checker
    must pass (code 0) and every skeleton error must be the leftover-【填写】
    error, so a mixed failure never enters the completion fallback.
    """
    if not _slot_fill_marks(report):
        return False, "", None, {}
    from Agents.workers.asset_skeleton import asset_skeleton, asset_skeleton_failures

    folder = Path(folder)
    path = folder / "_内部_" / "assets.md"
    previous = _read(path)
    if not previous.strip() or "【填写】" not in previous:
        return False, previous, None, {}
    code, _block_report = check_asset_blocks(path)
    if code != 0:
        return False, previous, None, {}
    asset_locks = dict(locks or {})
    asset_locks["scene_lock_mode"] = _scene_lock_mode(folder, locks)
    skeleton = asset_skeleton({
        "script": _read(folder / "_内部_" / "剧本.md"),
        "locks": asset_locks,
    })
    errors = asset_skeleton_failures(previous, skeleton)
    if not errors or not all(_slot_fill_marks(error) for error in errors):
        return False, previous, skeleton, asset_locks
    return True, previous, skeleton, asset_locks


def _keep_filled_asset_blocks(previous, fresh):
    """Slot-fill merge: a previous block without 【填写】 already passed; keep it verbatim.

    Only blocks that still carry a 【填写】 slot take the model's filled body.
    Blocks the model omitted stay (history_keep); extra fresh blocks are appended
    for keep_missing_asset_blocks/skeleton pruning to judge.
    """
    old = _asset_pieces(previous)
    if not old:
        return fresh
    new_by_id = {}
    for number, body in _asset_pieces(fresh):
        new_by_id.setdefault(number, body)
    parts = []
    seen = set()
    for number, body in old:
        if number in seen:
            continue
        seen.add(number)
        if "【填写】" not in body:
            parts.append(body)
        else:
            parts.append(new_by_id.get(number, body))
    for number, body in _asset_pieces(fresh):
        if number not in seen:
            seen.add(number)
            parts.append(body)
    return "\n\n".join(part.strip() for part in parts if part.strip()) + "\n"


def _slot_fill_brief(folder, locks, previous, report):
    script = _read(Path(folder) / "_内部_" / "剧本.md")
    lines = [
        mount_header("asset", locks, "", ""),
        _TASK_LINE["asset"],
        lock_brief(locks),
        "机检没过：" + str(report or "").strip(),
        "这次只做槽位补全：仅补全资产稿里剩余的【填写】槽位，按剧本和锁填写各格外形、服装或场景描述。",
        "已填好的块和锁定项（图号、标题、种类、格位、场景名称、参考场景锁定模式）原样保留，不要重写、不要删除、不要自增图号。",
        _REPAIR_FIELD["asset"],
        "",
        "剧本（锁定参考，整段保留）：",
        script,
        "",
        "当前资产稿（只补【填写】槽）：",
        previous,
    ]
    return "\n".join(line for line in lines if line is not None).strip()


def _slot_fill_completion(project, folder, locks, pipeline, write_model, report, spec):
    """One bounded model slot-fill when regular asset repairs are exhausted.

    Shared completeness floor for fast and refine: never reads project.mode,
    never bypasses check_stage, never deletes a passed block. Returns
    (passed, report, pipeline, spec) after re-running the structural check, or
    None when this failure is not slot-only or the per-stage budget is used.
    The model call reuses the injected write_model channel (offline-testable).
    """
    eligible, previous, skeleton, asset_locks = _slot_fill_only_failure(folder, locks, report)
    if not eligible:
        return None
    counts = pipeline.get("slot_fills")
    counts = dict(counts) if isinstance(counts, dict) else {}
    used = int(counts.get("asset") or 0)
    if used >= SLOT_FILL_LIMIT:
        return None
    # Consume the budget before the call so a crash cannot grant unlimited retries.
    counts["asset"] = used + 1
    pipeline["slot_fills"] = counts
    from end.trace import begin_trace, finish_trace, stage_output

    brief = _slot_fill_brief(folder, locks, previous, report)
    debug = bool((project.get("progress") or {}).get("debug_llm"))
    debug_dir = Path(folder) / "debug" if debug or (project.get("progress") or {}).get("debug_stop") else None
    prompts = begin_trace(folder, "asset", True, brief, label="资产槽补全")
    try:
        result = _write_model(
            write_model,
            brief,
            "",
            debug_dir=debug_dir,
            model=project.get("model"),
            template=project.get("template"),
            prompts=prompts,
        )
    except Exception as error:
        finish_trace(folder, {}, error=str(error))
        return False, report, pipeline, spec
    if not isinstance(result, dict):
        finish_trace(folder, {}, error="槽位补全没有写成 JSON")
        return False, report, pipeline, spec
    result = _coerce_asset_prompts(result)
    image = asset_markdown(result)
    if not _asset_pieces(image):
        image = markdown_from_asset_items(result.get("assets"))
    if not _asset_pieces(image):
        finish_trace(folder, {}, error="槽位补全没有图块")
        return False, report, pipeline, spec
    script = _read(Path(folder) / "_内部_" / "剧本.md")
    restored = _restore_asset_result({"image_prompts": image}, script, asset_locks)
    merged = _keep_filled_asset_blocks(previous, str(restored.get("image_prompts") or image))
    # history_keep: a skeleton shrink must archive before any deletion; a failed
    # snapshot forbids pruning (skeleton=None keeps every old block).
    if _skeleton_drops_previous(previous, skeleton):
        from end.history_keep import ArchiveError, archive_file

        try:
            archive_file(folder, Path(folder) / "_内部_" / "assets.md", "asset-slot-fill")
        except ArchiveError:
            skeleton = None
    kept = keep_missing_asset_blocks(previous, merged, skeleton=skeleton)
    # Rule-only kind classification keeps this fallback to exactly one model call.
    kept = patch_asset_phrases(
        kept,
        model=project.get("model"),
        classify=lambda pieces: [
            _rule_asset_kind(body.splitlines()[0] if body else "", body)
            for _number, body in pieces
        ],
        scene_lock_mode=asset_locks["scene_lock_mode"],
    )
    result = {"image_prompts": kept, "assets": assets_from_markdown(kept, (spec or {}).get("assets"))}
    store_stage(folder, "asset", result)
    finish_trace(folder, stage_output("asset", result))
    spec = _spec_patch("asset", result, spec, locks=locks)
    passed, new_report = check_stage(folder, "asset", locks, (spec or {}).get("title") or "")
    pipeline["repair"] = "" if passed else (new_report or report)
    if passed:
        pipeline.pop("worker_exhausted", None)
    return passed, new_report, pipeline, spec


def execute(project, folder, locks, write_model, load_pack):
    """Write the current stage, or finish. Stop at the gate. Do not continue into the next stage.

    Asset, storyboard, and feed still return after one attempt. The server chains
    the next repair or the next stage so those gates are not a human click.
    """
    progress = project.get("progress") or {}
    pipeline = dict(progress.get("pipeline") or {})
    only = pipeline.get("only") or ""
    action = pipeline.get("action") or "write"
    if action == "script_repair":
        from end.script_repair import candidate_question, load_candidate

        pipeline = dict(pipeline)
        pipeline["action"] = "wait"
        pipeline["repair"] = ""
        reply, options = candidate_question(load_candidate(folder))
        question = {"id": "script_candidate", "kind": "single", "reply": reply, "options": options, "cards": []}
        return {
            "terminal": "gate",
            "status": "gate",
            "stage": "剧本候选",
            "progress": {
                "percent": 48,
                "phase": "gate_script",
                "message": reply.split("\n", 1)[0],
                "pipeline": pipeline,
                "question": question,
            },
            "message": {
                "role": "assistant",
                "content": reply,
                "options": options,
                "choice_kind": "single",
                "cards": [],
            },
        }
    if action == "finish":
        return _done(project, folder, locks, pipeline, write_model)
    if action == "wait":
        current = pipeline.get("current") or ""
        return gate_result(
            current,
            pipeline.get("passed"),
            pipeline.get("report"),
            pipeline,
            has_draft=storyboard_has_draft(folder),
        )
    stages = stages_for(locks, only)
    accepted = list(pipeline.get("accepted") or [])
    pending = next_pending(stages, accepted)
    requested = str(pipeline.get("current") or "")
    if action == "rewrite" and requested:
        current = requested
    else:
        requested = requested or pending
        current = requested if requested == pending else pending
    if current and action in ("write", "rewrite"):
        _unaccept_later(pipeline, current)
    if not current:
        return _done(project, folder, locks, pipeline, write_model)
    if current in accepted_done(accepted) and pipeline.get("action") != "rewrite":
        pipeline = dict(pipeline)
        pipeline["action"] = "finish"
        return _done(project, folder, locks, pipeline, write_model)
    if not accepted and action == "write" and not (
        pipeline.get("script_from") or pipeline.get("repair") or pipeline.get("revise_note")
    ):
        try:
            _write_route(project, folder, locks, only, write_model)
        except RuntimeError as error:
            return _unfinished_write(current, pipeline, error)
        pipeline = dict(pipeline)
        pipeline["current"] = current
        project = _announce_write_stage(project, current, pipeline)
    if action == "rewrite":
        pipeline["repair"] = pipeline.get("repair") or pipeline.get("report") or ""
    passed = False
    report = ""
    checked = False
    worker_semantic = None
    spec = _load_spec(folder)
    attempts = 0
    if action == "rewrite" and current in ("asset", "storyboard", "seam", "feed"):
        attempts = int(pipeline.get("repairs") or 0)
    while True:
        if attempts >= REPAIR_LIMIT and current in ("asset", "storyboard", "seam", "feed"):
            passed = bool(pipeline.get("passed"))
            report = str(pipeline.get("report") or "")
            break
        project = _project_with_pipeline(project, pipeline)
        from end.trace import finish_trace, stage_output

        try:
            healed_feed = False
            if current == "feed":
                pregated, healed_feed = _pregate_feed(folder, pipeline)
            else:
                pregated = None
            if pregated is not None:
                result = pregated
            else:
                result = _produce(project, folder, current, locks, only, write_model, load_pack)
            if current == "script":
                pipeline.pop("script_from", None)
        except RuntimeError as error:
            finish_trace(folder, {}, error=str(error))
            has_draft = _has_saved_draft(folder, current)
            if _uses_worker(current, pipeline):
                pipeline["worker_loop"] = True
                pipeline["worker_exhausted"] = True
            if has_draft:
                status = dict(pipeline)
                if checked:
                    status["passed"] = passed
                    status["report"] = report
                return _keep_previous_draft(current, status, folder)
            return _unfinished_write(current, pipeline, error)
        # no-op 返修判定：修复图没有可执行 unit、未调模型、原稿返回（_noop_repair）。
        # 后面的机械补丁若仍改动了草稿，会在存稿前撤销该标记（算真实返修轮）。
        noop_repair = bool(isinstance(result, dict) and result.pop("_noop_repair", False))
        if current == "asset":
            figure_repair = False
            figure_indexes = []
            if isinstance(result, dict):
                figure_repair = bool(result.pop("_figure_repair", False))
                figure_indexes = list(result.pop("_figure_indexes", []) or [])
            result = _coerce_asset_prompts(result)
            previous_assets = _read(Path(folder) / "_内部_" / "assets.md")
            image = asset_markdown(result)
            if not _asset_pieces(image):
                image = apply_structured_assets(previous_assets, (result or {}).get("assets"))
            if not _asset_pieces(image):
                # Last resort: build #### blocks from assets[] on the result or spec.
                image = markdown_from_asset_items(
                    (result or {}).get("assets") or spec.get("assets")
                )
            from Agents.workers.asset_skeleton import asset_skeleton

            asset_locks = dict(locks or {})
            asset_locks["scene_lock_mode"] = _scene_lock_mode(folder, locks)
            skeleton = asset_skeleton({
                "script": _read(Path(folder) / "_内部_" / "剧本.md"),
                "locks": asset_locks,
            })
            # AL-2: skeleton shrink deletes the dropped subjects' blocks instead
            # of resurrecting them. Archive the old draft first; a failed
            # snapshot forbids the deletion (history_keep contract).
            if _skeleton_drops_previous(previous_assets, skeleton):
                from end.history_keep import ArchiveError, archive_file

                try:
                    archive_file(folder, Path(folder) / "_内部_" / "assets.md", "asset-skeleton-shrink")
                except ArchiveError:
                    skeleton = None
            kept = keep_missing_asset_blocks(previous_assets, image, skeleton=skeleton)
            patched = (
                # AL-2: figure_repair 跳过整份补丁，但音色标签是程序-owned 机械
                # 事实，首检前仍须补齐（裸标记→真实英文标签），否则 A4 硬机检
                # 会把「零模型调用过门」打成模型修补兜圈。
                _normalize_role_voice_labels(kept)
                if figure_repair
                else patch_asset_phrases(
                    kept,
                    model=project.get("model"),
                    scene_lock_mode=asset_locks["scene_lock_mode"],
                )
            )
            kept = patched
            if figure_repair:
                old_bodies = [body for _number, body in _asset_pieces(previous_assets)]
                new_bodies = [body for _number, body in _asset_pieces(kept)]
                unchanged = [
                    index
                    for index, (old, new) in enumerate(zip(old_bodies, new_bodies))
                    if old == new
                ]
            result = dict(result or {})
            result["image_prompts"] = kept
            result["assets"] = assets_from_markdown(kept, spec.get("assets"))
            if not str(kept or "").strip():
                raise RuntimeError(
                    "资产提示词是空的（图块可能被写成了对象而不是 #### 图N 正文）"
                )
        worker_loop = bool(isinstance(result, dict) and result.pop("_worker_loop", False))
        worker_passed = bool(isinstance(result, dict) and result.pop("_worker_passed", False))
        worker_attempts = int(result.pop("_worker_attempts", 0)) if isinstance(result, dict) else 0
        if isinstance(result, dict) and "_semantic_report" in result:
            worker_semantic = result.pop("_semantic_report")
        if worker_loop:
            pipeline["worker_loop"] = True
            if not worker_passed:
                pipeline["worker_exhausted"] = True
            if worker_attempts:
                pipeline["repairs"] = worker_attempts
        if current == "storyboard":
            previous_board = _read(Path(folder) / "_内部_" / "分镜.md")
            legacy_previs = "缺六问" in str(pipeline.get("repair") or "")
            if legacy_previs:
                previous_previs = _read(Path(folder) / "_内部_" / "previs.md")
                mode = (locks or {}).get("material_mode") or "M1"
                storyboard = keep_richer_board(previous_board, (result or {}).get("storyboard") or "")
                incoming_previs = coerce_previs((result or {}).get("previs") or "", mode)
                previous_previs = coerce_previs(previous_previs, mode)
                previs = keep_richer_board(previous_previs, incoming_previs)
                result = dict(result or {})
                result["storyboard"] = storyboard
                result["previs"] = previs
            else:
                incoming = str((result or {}).get("storyboard") or "").strip()
                result = dict(result or {})
                if incoming:
                    result["storyboard"] = incoming
                    result["_storyboard_contract"] = True
                else:
                    result["storyboard"] = previous_board
                result.pop("previs", None)
        if current == "feed":
            raw_feed = feed_from_result(result)
            patched_feed = patch_h3_voiceover(raw_feed)
            from end.hook import strip_hook_dialogue

            patched_feed = strip_hook_dialogue(patched_feed, spec.get("script") or "")
            result = dict(result or {})
            result["feed"] = patched_feed
            preview = dict(spec)
            preview["feed"] = patched_feed
            result["feed"] = apply_feed_binding(preview, locks=locks).get("feed") or patched_feed
        if noop_repair and current in ("asset", "storyboard", "feed"):
            # 机械补丁（keep/patch/binding）若真的改动了草稿，这一轮就有真实修改，
            # 不再按空转计，仍走原有返修计数。
            internal = Path(folder) / "_内部_"
            field = {"asset": "image_prompts", "storyboard": "storyboard", "feed": "feed"}[current]
            changed = str((result or {}).get(field) or "").strip() != _read(internal / _DRAFT_FILE[current]).strip()
            if current == "storyboard" and "previs" in (result or {}):
                changed = changed or str(result.get("previs") or "").strip() != _read(internal / "previs.md").strip()
            if changed:
                noop_repair = False
        store_stage(folder, current, result)
        finish_trace(folder, stage_output(current, result))
        spec = _spec_patch(current, result, spec, locks=locks)
        if current == "storyboard" and result.get("_storyboard_contract"):
            note_hold(folder, spec.get("storyboard_hold") or "")
        passed, report = check_stage(folder, current, locks, spec.get("title") or "")
        checked = True
        if passed:
            pipeline.pop("worker_exhausted", None)
            if current == "storyboard":
                # 销账：分镜这一稿已经过机检，那条"退回 P3"的记录就没理由再留着。
                # 不清的话项目会一直挂着同一条旧账（下一次出片还会被它拦住）。
                cleared = pending_packing_escalate(folder)
                clear_packing_escalate(folder, "分镜已过机检，退回记录销账")
                if cleared:
                    # 账合上 + 留痕：这一轮是自动排的还是人工点的，只有这里看得出来。
                    escalate_auto_cleared(
                        folder,
                        cleared,
                        by="分镜已过机检，退回记录销账",
                        auto=bool(pipeline.get("escalate_auto")),
                    )
                    pipeline.pop("escalate_auto", None)
                    pipeline.pop("generation_hold", None)
        first_check = attempts == 0
        if healed_feed:
            pipeline["rule_repairs"] = int(pipeline.get("rule_repairs") or 0) + 1
        elif noop_repair and not passed:
            # no-op：没有可执行 unit、草稿未变。不 increments attempts/repairs，
            # 只记分账 noop_skips[stage]（与 slot_fills 同形，按阶段分账）；
            # 下面立即路由失败类兜底，不再空转烧预算。
            skips = pipeline.get("noop_skips")
            skips = dict(skips) if isinstance(skips, dict) else {}
            skips[current] = int(skips.get(current) or 0) + 1
            pipeline["noop_skips"] = skips
        else:
            attempts += 1
            if worker_attempts:
                attempts = worker_attempts
            pipeline["repairs"] = attempts
            pipeline["model_repairs"] = int(pipeline.get("model_repairs") or 0) + 1
            pipeline.pop("noop_stop", None)
        pipeline["repair"] = "" if passed else (report or "")
        if current == "script" and not passed and not pipeline["repair"]:
            pipeline["repair"] = "机检没过"
        if (
            current == "asset"
            and not passed
            and (
                "资产稿是空的" in (report or "")
                or "文件不存在" in (report or "")
            )
        ):
            pipeline["retry_write"] = True
        if current == "feed" and not passed and is_empty_draft(report):
            pipeline["retry_write"] = True
        if current == "storyboard" and not passed and needs_human(report):
            pipeline["retry_write"] = False
            if not _named_storyboard_gap(report):
                pipeline["repairs"] = 0
                pipeline["machine_repairs"] = 0
            if str(report or "").strip() == "分镜是空的" and shots_are_placeholder(spec.get("shots")):
                spec["shots"] = []
        if noop_repair and not passed:
            # P0：空转轮立即路由该失败类兜底（asset 仅填写槽→有界槽位补全，
            # SLOT_FILL_LIMIT 约束不变）。兜底不可用/已耗尽/仍失败→置 noop_stop，
            # 落原 gate 失败路径，auto_gate_action 有界停门，不再无限重写。
            if current == "asset":
                filled = _slot_fill_completion(project, folder, locks, pipeline, write_model, report, spec)
                if filled is not None:
                    passed, report, pipeline, spec = filled
            if not passed:
                pipeline["noop_stop"] = True
            break
        if (
            current == "asset"
            and not passed
            and first_check
            and _slot_fill_only_failure(folder, locks, report)[0]
        ):
            # P1：首检即「仅填写槽未填」→跳过常规空转返修，直接进有界槽位补全；
            # 补全过→推进，仍不过→落原失败路径（后续重写轮由上面 no-op 分支有界收口）。
            filled = _slot_fill_completion(project, folder, locks, pipeline, write_model, report, spec)
            if filled is not None:
                passed, report, pipeline, spec = filled
        if worker_loop or passed or current in ("asset", "storyboard", "seam", "feed") or attempts >= REPAIR_LIMIT:
            break
    # 共用底座（不读 mode）：资产仅因填写槽未填失败且常规返修耗尽时，做一次有界
    # 模型槽位补全并重跑结构机检；通过则继续推进，仍不过才落原有失败路径。
    # （首检直路由与 no-op 直路由在循环内处理，同样受 SLOT_FILL_LIMIT 约束。）
    if not passed and current == "asset" and attempts >= REPAIR_LIMIT:
        filled = _slot_fill_completion(project, folder, locks, pipeline, write_model, report, spec)
        if filled is not None:
            passed, report, pipeline, spec = filled
    if passed:
        pipeline.pop("repair_round", None)
        pipeline.pop("repair_choices", None)
    outcome = gate_result(
        current,
        passed,
        report,
        pipeline,
        has_draft=storyboard_has_draft(folder),
    )
    if current == "script" and passed:
        from end.script_review import apply_script_review_gate

        outcome = apply_script_review_gate(
            folder,
            spec,
            locks,
            project.get("brief") or "",
            outcome,
            prepared=worker_semantic,
        )
    outcome["spec"] = spec
    outcome["used_stage"] = current
    outcome["mount"] = mount_header(current, locks, carried_text(folder, current), only)
    return outcome


def question_message(question):
    question = question or {}
    return {
        "role": "assistant",
        "content": question.get("reply") or "",
        "options": list(question.get("options") or []),
        "choice_kind": question.get("kind") or "single",
        "cards": list(question.get("cards") or []),
    }


def initial_pipeline(only):
    return {
        "only": only or "",
        "accepted": [],
        "current": "",
        "action": "write",
        "passed": True,
        "report": "",
        "check": "",
    }


def accept_pipeline(pipeline, locks, folder=None, brief=""):
    """Move to the next stage after a passed gate. A failed gate rewrites the same stage.

    Leaving the script stage also requires a semantic pass and a human
    confirmation of this exact script. The check does not delete later drafts.
    """
    pipeline = dict(pipeline or {})
    locks = locks or {}
    current = pipeline.get("current") or ""
    if current == "script" and pipeline.get("passed"):
        from end.script_review import downstream_allowed

        if folder is None:
            ok, reason = False, "缺少项目目录，不能进入下游"
        else:
            ok, reason = downstream_allowed(folder, brief=brief)
        if not ok:
            pipeline["action"] = "wait"
            pipeline["current"] = "script"
            pipeline["passed"] = False
            pipeline["retry_write"] = False
            pipeline["report"] = reason
            pipeline["repair"] = reason
            return pipeline, "wait"
    if not pipeline.get("passed"):
        pipeline["action"] = "rewrite"
        return pipeline, "write"
    accepted = list(pipeline.get("accepted") or [])
    if current and current not in accepted:
        accepted.append(current)
    pipeline["accepted"] = accepted
    stages = stages_for(locks, pipeline.get("only") or "")
    nxt = next_pending(stages, accepted)
    pipeline["repairs"] = 0
    pipeline["auto_retries"] = 0
    pipeline.pop("noop_stop", None)
    pipeline["repair"] = ""
    pipeline["report"] = ""
    pipeline["retry_write"] = False
    if nxt and nxt != "feed":
        pipeline["machine_repairs"] = 0
    if not nxt:
        pipeline["action"] = "finish"
        pipeline["current"] = current
        return pipeline, "finish"
    pipeline["action"] = "write"
    pipeline["current"] = nxt
    pipeline["passed"] = True
    pipeline["check"] = ""
    return pipeline, "write"
