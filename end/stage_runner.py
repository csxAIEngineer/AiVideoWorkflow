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
from end.locks import clip_limit, lock_brief, pack_limit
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
            return {"image_prompts": asset, "_figure_repair": True, "_figure_indexes": indexes}
    elif stage == "asset" and units:
        asset, indexes, units = prepare_asset_repair(asset, units, mode=mode, skeleton=skeleton)
        if not units:
            return {"image_prompts": asset, "_figure_repair": True, "_figure_indexes": indexes}
    if not units:
        return _saved_stage(stage, asset, previs, storyboard, feed)
    brief = repair_brief(stage, units)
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
_HAND_MARK = re.compile(r"禁止手持|不得手持|不出现手")
_SECOND_FACE = ("different face", "second face", "second recognizable face", "another face")
_ROLE_TITLE = re.compile(r"女主|男主|主角|反派|立绘|角色")
_ASSET_KINDS = ("角色", "道具", "九宫格", "场景母版", "未知")
_ROLE_NEGATIVES = (
    "extra fifth panel, five-panel layout, different face, second face"
)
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


def _patch_asset_block(body, kind="", mode=""):
    text = str(body or "")
    heading = text.splitlines()[0] if text else ""
    kind = kind or _rule_asset_kind(heading, text)
    is_role = kind == "角色"
    is_prop = kind == "道具"
    is_grid = kind == "九宫格"
    if is_grid:
        return _patch_grid_block(text, mode)
    if is_role and not _VOICE_MARK.search(text):
        if "音色速览" in text:
            text = text.replace("音色速览", "≤8 词音色速览", 1)
        else:
            text += "\n【≤8 词音色速览标签】沿用本块已写的音色描述。\n"
    if is_role and "五官 10 项锁定" not in text and "五官10项锁定" not in text:
        text += "\n【五官 10 项锁定】面部结构以本块已写的头部与脸部描述为准。\n"
    if is_role and "fifth panel" not in text.lower():
        text += "\n%s\n" % _ROLE_NEGATIVES
    elif is_role and not any(token in text.lower() for token in _SECOND_FACE):
        text += "\ndifferent face, second face\n"
    if is_prop and not _HAND_MARK.search(text):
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
    "feed": "\n".join((
        "只写%s，放在 feed。feed 必须是字符串。" % DRAFT_NAME,
        "%s。当前视频模型走万相 3.0，按万相官方公式写，不要再写成 H3 四段英文字段。" % HEADING_RULE,
        "不要使用七段式栏名（【画幅风格】【场景资产】【核心人物】【站位声明】【时间轴分镜】【音效】【强制禁止项】）。",
        "不要写 summary 或 retention_analysis。",
        "字段名必须单独成行并带冒号，顺序固定：总体描述:、参考素材引用:、分镜:、台词:、音效 / BGM:、风格 / 情绪:、负向清单:。",
        "不要改这些栏名，不要写回 subject_definitions、detailed_description、overall_soundscape、non_diegetic_music。",
        "不要使用 <d> 或 [Chinese]。台词写成角色说：\"原文\"，无对白写无台词。不要把情绪或情节写进台词行。",
        "每个%s单独计时。分镜写成「分镜1（00:00.000-00:08.000）：」，起止秒在本单元内首尾相接，最后一刀不超过 %s 秒。不要再写成 [Shot 1] 或 At 00:04.000。下一段不要再从上一单元的时钟接着写。" % (UNIT_NAME, pack_limit()),
        "负向清单只写官方已有的项，以及用户或锁已经提出的排除：不要字幕、不要水印、不要复杂文字。",
        "参考素材必须对应 assets.md 里已经有的图。没有关键帧资产就不要编造。",
        "不要写接口 JSON，不要写 segments 对象。画面写正面有什么。",
    )),
}

_FEED_SEEDANCE = "\n".join((
    "只写%s，放在 feed。feed 必须是字符串。" % DRAFT_NAME,
    "%s，下面写七段：【画幅风格】【场景资产】【核心人物】【站位声明】【时间轴分镜】【音效】【强制禁止项】。" % HEADING_RULE,
    "每个%s单独计时，单段不超过该模型上限。" % UNIT_NAME,
    "不要写接口 JSON，不要写 segments 对象。画面写正面有什么。",
))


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
        "素材形态：%s" % (locks.get("material_mode") or "M1"),
    ]
    if prefix:
        lines.append("只加载：%s" % prefix)
    return "\n".join(lines)


def stage_instruction(stage, locks=None, known_ids=None):
    """Wan 3.0 feed uses the official formula. Seedance keeps the seven-section sheet."""
    if stage == "storyboard":
        return storyboard_instruction(known_ids)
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
        return _INSTRUCTION.get(stage, "")
    model = str((locks or {}).get("model") or "h3").lower()
    if model == "h3":
        return _INSTRUCTION["feed"]
    return _FEED_SEEDANCE


def advisory_qc_enabled():
    """P5 质检.md is advisory. Render never reads it. Default off so prompts_ready skips that suite."""
    import os

    raw = (os.environ.get("AIVIDEO_ADVISORY_QC") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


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


def _gate_copy(stage, passed, report, tries=0, has_draft=False):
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
        return EMPTY_DRAFT_REPLY, [ASSET_REVISE]
    if stage == "storyboard" and needs_human(report):
        if str(report or "").strip() == "分镜是空的" or not has_draft:
            reply = "分镜没写出来。预演稿不能当作分镜。"
            options = [STORYBOARD_FILL]
        elif tries:
            reply = "已自动改了%d次，还是没过。分镜还缺字段。" % tries
            options = [STORYBOARD_COMPLETE]
        else:
            reply = "分镜还缺字段，没有自动改写。"
            options = [STORYBOARD_COMPLETE]
        if tail:
            reply = reply + "\n" + tail
        return reply, options
    if stage in ("asset", "storyboard", "feed"):
        if stage == "feed":
            reply = MACHINE_FAIL
        else:
            reply = "机检没过。根据建议修改会按下面这些项改。"
        if tries:
            reply = "已自动改了%d次，还是没过。%s" % (tries, reply)
        if tail:
            reply = reply + "\n" + tail
        options = [ASSET_REVISE]
        if stage == "storyboard" and has_draft:
            options.append(STORYBOARD_KEEP)
        return reply, options
    if stage == "script":
        keep = "通过的部分留下"
    else:
        keep = "通过的部分留下"
    if tries:
        reply = "机检没过。已按检查结果自动改了%d次，还剩这些。根据建议修改会按这些项改上一稿，%s。" % (tries, keep)
    else:
        reply = "机检没过。下面是还要改的地方。根据建议修改会按这些项改上一稿，%s。" % keep
    if tail:
        reply = reply + "\n" + tail
    return reply, [ASSET_REVISE]


def gate_result(stage, passed, report, pipeline, has_draft=False):
    tries = int((pipeline or {}).get("repairs") or 0)
    reply, options = _gate_copy(stage, passed, report, tries, has_draft=has_draft)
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
        if needs_retry and not pipeline.get("worker_exhausted") and retries < REPAIR_LIMIT - 1:
            return "retry_write"
        return "stop"
    if current not in ("recon", "asset", "storyboard", "seam", "feed"):
        return "stop"
    if current == "storyboard" and not passed and needs_human(pipeline.get("report")):
        return "stop"
    if pipeline.get("worker_exhausted") and current in ("storyboard", "seam", "feed") and not passed:
        return "stop"
    if needs_retry:
        if retries >= REPAIR_LIMIT - 1:
            return "stop"
        return "retry_write"
    if not passed:
        if str(pipeline.get("check") or "") == "machine":
            if int(pipeline.get("machine_repairs") or 0) >= REPAIR_LIMIT:
                return "stop"
            return "rewrite"
        if repairs >= REPAIR_LIMIT:
            return "stop"
        return "rewrite"
    return "advance"


def _spec_patch(stage, result, previous):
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
            merged = apply_feed_binding(merged)
            merged = lock_projected_shots(before, merged)
        else:
            incoming = result.get("shots")
            if isinstance(incoming, list) and incoming and not shots_are_placeholder(incoming):
                merged["shots"] = incoming
            merged = apply_storyboard_shots(merged)
            merged = apply_feed_binding(merged)
        merged["feed_units"] = packed_units(merged)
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
    folder = Path(folder)
    internal = folder / "_内部_"
    mode = (locks or {}).get("material_mode") or "M1"
    if stage == "recon":
        text = _read(internal / "对标情报卡.md")
        if not text.strip():
            return False, "对标情报卡是空的"
        return True, ""
    if stage == "script":
        text = _read(internal / "剧本.md")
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
        if skeleton_errors:
            return False, "；".join(skeleton_errors)
        return True, ""
    if stage == "asset":
        path = internal / "assets.md"
        text = _read(path)
        if not path.is_file() or not text.strip():
            return False, "资产稿是空的，继续会再写一次。"
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        invented = invented_upload_claim(text, load_intake(folder))
        if invented:
            return False, invented
        code, report = check_asset_blocks(path)
        from Agents.workers.asset_skeleton import asset_skeleton, asset_skeleton_failures

        asset_locks = dict(locks or {})
        asset_locks["scene_lock_mode"] = _scene_lock_mode(folder, locks)
        skeleton_errors = asset_skeleton_failures(
            text,
            asset_skeleton({"script": _read(internal / "剧本.md"), "locks": asset_locks}),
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
        text = _read(internal / "分镜.md")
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
        from Agents.workers.storyboard_skeleton import (
            storyboard_skeleton,
            storyboard_skeleton_failures,
        )

        skeleton = storyboard_skeleton({
            "source": _read(internal / "剧本.md") or str(spec.get("script") or ""),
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
        feed_text = _read(internal / "feed.md") or spec.get("feed") or ""
        spec = dict(spec)
        if feed_text:
            spec["feed"] = feed_text
        units = packed_units(spec)
        if not units:
            return False, "还没有提示词封装，不能做分镜衔接"
        path = internal / "分镜衔接.json"
        text = _read(path)
        if not text.strip():
            return False, "分镜衔接是空的"
        try:
            saved = json.loads(text)
        except json.JSONDecodeError:
            return False, "分镜衔接不是账本"
        body = saved.get("seam_ledger") if isinstance(saved, dict) else {}
        produced = check_seam_ledger(body or {}, units)
        if produced.get("ok"):
            return True, ""
        return False, produced.get("report") or "分镜衔接没过"
    if stage == "feed":
        from end.repair_rules.feed_unit_headers import recover_feed_units

        path = internal / "feed.md"
        text = recover_feed_units(_read(path))
        bound, _groups = bind_feed_document(text, _load_spec(folder).get("assets") or [])
        if bound.strip():
            text = bound
        if text.strip() and text.strip() != _read(path).strip():
            text = patch_h3_voiceover(text)
            _write_internal(folder, "feed.md", text)
        if not text.strip():
            return False, EMPTY_DRAFT
        claim = unverified_claim(text, mode)
        if claim:
            return False, "没看见图，却写了%s" % claim
        code, report = check_feed(path, locks.get("model") or "h3", mode, locks.get("track") or "1")
        spec_now = _load_spec(folder)
        extras = feed_duration_failures(text, _read(internal / "分镜.md"), spec_now.get("shots"), locks=locks)
        if str((locks or {}).get("model") or "h3").strip().lower() == "h3":
            from Agents.workers.feed import (
                agreed_style,
                shot_skeleton_failures,
                style_lock_failures,
            )

            script = _read(internal / "剧本.md") or str(spec_now.get("script") or "")
            extras.extend(style_lock_failures(text, agreed_style({"script": script, "locks": locks or {}})))
            extras.extend(shot_skeleton_failures(text, {
                "storyboard": _read(internal / "分镜.md"),
                "shots": spec_now.get("shots") or [],
                "source": str(spec_now.get("source") or ""),
            }))
        if code != 0:
            if extras:
                return False, (report or "").rstrip() + "\n" + "\n".join(extras)
            return False, report
        if extras:
            return False, "\n".join(extras)
        return True, ""
    return True, ""


_HEADING_SEGMENT = re.compile(r"(?m)^#{1,6}\s*\**\s*段\s*\d+")
_PANEL_MARK = re.compile(r"第\s*\d+\s*格")


def previs_is_blank(text):
    """No segment heading and no panel line. Whitespace and summary stubs count as empty."""
    raw = str(text or "").strip()
    if not raw:
        return True
    if _HEADING_SEGMENT.search(raw):
        return False
    if _PANEL_MARK.search(raw):
        return False
    return True


def _promote_inline_segments(text):
    """Turn inline 段N into the heading the previs checker recognizes.

    Never split JSON/list previs — segment_id values like「段 1」would shred it.
    """
    text = str(text or "").strip()
    if not text or _HEADING_SEGMENT.search(text):
        return text
    stripped = text.lstrip()
    if stripped[:1] in "[{":
        return text
    chunks = []
    for part in re.split(r"(?=段\s*\d+)", text):
        match = re.match(r"段\s*(\d+)\s*", part)
        if not match:
            continue
        rest = part[match.end() :].strip()
        chunks.append("## 段 %s\n%s" % (match.group(1), rest))
    if not chunks:
        return text
    return "\n\n".join(chunks)


def _previs_segment_rows(data):
    """Normalize a parsed object into segment dicts, or None."""
    if isinstance(data, dict):
        for key in ("segments", "previs", "boards"):
            rows = data.get(key)
            if isinstance(rows, list) and rows:
                data = rows
                break
        else:
            return None
    if not isinstance(data, list) or not data:
        return None
    first = data[0] if isinstance(data[0], dict) else {}
    markers = ("check_focus", "risk_alert", "grids", "segment_id", "本段要验什么", "风险提示")
    if not any(key in first for key in markers):
        return None
    return [item for item in data if isinstance(item, dict)]


def _previs_payload(value):
    """Parse structured previs (list/dict/JSON/Python-literal). Empty → markdown path."""
    if isinstance(value, (list, dict)):
        return _previs_segment_rows(value)
    text = str(value or "").strip()
    if text.startswith("素材形态："):
        text = re.sub(r"^素材形态：[^\n]*\n+", "", text).strip()
    if not text or text[:1] not in "[{":
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        try:
            import ast

            data = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return None
    return _previs_segment_rows(data)


def _panel_prompt_lines(grid, index):
    row = grid if isinstance(grid, dict) else {}
    prompt = str(row.get("prompt") or "").strip()
    number = int(row.get("grid_index") or index)
    if prompt and not re.match(r"第\s*\d+\s*格", prompt):
        prompt = "第 %d 格：%s" % (number, prompt)
    if not prompt:
        prompt = "第 %d 格：待补画面。" % number
    lines = [prompt]
    if "看图先看这三点" not in prompt:
        six = row.get("six_questions") if isinstance(row.get("six_questions"), dict) else {}
        tip = "、".join(
            str(six.get(key) or "").strip()
            for key in ("who_where", "facing", "looking", "doing", "camera_pos", "light_dir")
            if str(six.get(key) or "").strip()
        )
        if tip:
            lines.append("看图先看这三点：%s" % tip)
        else:
            lines.append("看图先看这三点：人、位、光")
    return lines


def _render_previs_segments(payload, mode="M1"):
    blocks = []
    for index, segment in enumerate(payload, 1):
        sid = str(segment.get("segment_id") or "段 %d" % index)
        match = re.search(r"\d+", sid)
        number = int(match.group()) if match else index
        focus = str(
            segment.get("check_focus")
            or segment.get("本段要验什么")
            or "这一段要保住的站位"
        ).strip()
        risk = str(
            segment.get("risk_alert") or segment.get("风险提示") or "人物左右不要对调"
        ).strip()
        grids = segment.get("grids") if isinstance(segment.get("grids"), list) else []
        count = int(segment.get("grid_count") or len(grids) or 1)
        if count < 1:
            count = 1
        lines = [
            "## 段 %d" % number,
            "**本段要验什么**：%s" % focus,
            "**风险提示**：%s" % risk,
            "### 故事板提示词（%d 格）" % count,
        ]
        if grids:
            for grid_index, grid in enumerate(grids, 1):
                lines.extend(_panel_prompt_lines(grid, grid_index))
        else:
            lines.append("第 1 格：待补画面。")
            lines.append("看图先看这三点：人、位、光")
        blocks.append("\n".join(lines))
    total = len(blocks) or 1
    body = "\n\n".join(blocks) + "\n\n预演故事板：段1~段%d ✅" % total
    if not body.startswith("素材形态："):
        body = "素材形态：%s\n\n%s" % (mode or "M1", body.lstrip())
    if not body.endswith("\n"):
        body += "\n"
    return body


def render_previs_markdown(previs, mode="M1"):
    """Turn JSON/list previs into the P45 markdown shape; leave real markdown alone."""
    if previs is None or previs == "":
        return ""
    incoming = type(previs).__name__
    payload = _previs_payload(previs)
    source = "markdown"
    if payload is not None:
        source = "structured"
        body = _render_previs_segments(payload, mode)
    else:
        text = str(previs or "").strip()
        if not text:
            return ""
        if "本段要验什么" in text and _HEADING_SEGMENT.search(text):
            body = text
        else:
            body = _promote_inline_segments(text)
            source = "promoted"
        if not body.startswith("素材形态："):
            body = "素材形态：%s\n\n%s" % (mode or "M1", body.lstrip())
        if not body.endswith("\n"):
            body += "\n"
    return body


def coerce_previs(value, mode="M1"):
    """Write-path gate: never persist list/dict/JSON previs as str(list)."""
    rendered = render_previs_markdown(value, mode)
    return rendered


_PANEL_LINE = re.compile(r"第\s*\d+\s*格\s*[：:]")
_BOARD_LABELS = ("本段要验什么", "风险提示", "故事板提示词", "看图")


def _board_rank(text):
    raw = str(text or "")
    panels = len(_PANEL_LINE.findall(raw))
    labels = sum(1 for label in _BOARD_LABELS if label in raw)
    headings = len(_HEADING_SEGMENT.findall(raw))
    return (panels, labels, headings, len(raw.strip()))


def _board_fail_count(text):
    """P45 error rows. None when the checker cannot be run."""
    import tempfile

    handle = tempfile.NamedTemporaryFile(
        "w", suffix="-预演故事板.md", encoding="utf-8", delete=False
    )
    name = handle.name
    try:
        body = str(text or "")
        handle.write(body if body.endswith("\n") else body + "\n")
        handle.close()
        _code, report = check_p45(name)
    except (OSError, RuntimeError):
        return None
    finally:
        try:
            Path(name).unlink()
        except OSError:
            pass
    return sum(1 for line in (report or "").splitlines() if "FAIL:" in line)


def keep_richer_board(previous, new):
    """Keep a real panel board when a later rewrite comes back as a summary.

    A shorter repair that clears machine-check FAILs replaces the longer board.
    """
    previous = str(previous or "").strip()
    new = str(new or "").strip()
    if not previous:
        return new
    if not new:
        return previous
    old_fails = _board_fail_count(previous)
    new_fails = _board_fail_count(new)
    if old_fails is not None and new_fails is not None and new_fails != old_fails:
        return new if new_fails < old_fails else previous
    old_panels, old_labels, old_headings, old_len = _board_rank(previous)
    new_panels, new_labels, new_headings, new_len = _board_rank(new)
    if new_panels > old_panels:
        return new
    if new_panels == old_panels and new_panels > 0 and new_labels >= old_labels:
        return new
    if new_panels == old_panels and new_labels > old_labels:
        return new
    if old_panels == 0 and new_panels == 0 and new_labels == old_labels and new_headings >= old_headings and new_len >= old_len:
        return new
    return previous


def _board_candidates(storyboard, previs):
    found = []
    for raw in (previs, storyboard):
        text = str(raw or "").strip()
        if not text:
            continue
        found.append(text)
        promoted = _promote_inline_segments(text)
        if promoted != text:
            found.append(promoted)
    return found


def previs_check_text(storyboard, previs, mode):
    """Check the text that actually contains the panels.

    Structured JSON previs is rendered to P45 markdown first. Promoting a JSON
    blob is forbidden — it only manufactures empty「## 段 N」shells.
    """
    rendered = render_previs_markdown(previs, mode)
    if "本段要验什么" in rendered and _HEADING_SEGMENT.search(rendered):
        return rendered
    candidates = _board_candidates(storyboard, previs)
    body = max(candidates, key=_board_rank) if candidates else ""
    if not str(body or "").strip():
        return rendered if rendered.strip() else ""
    body = str(body).strip()
    if body.startswith("素材形态："):
        return body if body.endswith("\n") else body + "\n"
    return "素材形态：%s\n\n%s\n" % (mode or "M1", body)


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


def _expand_overlong_unit(block, limit=None):
    """Move shots whose cut is past the clip limit into a following unit and rebase that unit."""
    if limit is None:
        limit = pack_limit()
    cap = float(limit) + 0.001
    lines = str(block or "").splitlines()
    start, end = _detail_span(lines)
    if start is None:
        return [str(block or "").strip()]
    pieces = _shot_pieces("\n".join(lines[start + 1:end]))
    stay = []
    move = []
    origin = None
    for _number, seconds, chunk in pieces:
        moment = _cut_moment(seconds)
        if origin is None and moment is not None and moment > cap:
            origin = moment
        if origin is None:
            stay.append(chunk.strip())
        else:
            local = 0.0 if moment is None else moment - origin
            move.append((local, chunk))
    if not move:
        return [str(block or "").strip()]
    stayed = "\n".join(lines[:start + 1] + stay + lines[end:]).strip()
    moved_lines = []
    for index, (local, chunk) in enumerate(move, 1):
        moved_lines.append(_restamp_shot(chunk, index, local, index == 1))
    spawned = "\n".join(lines[:start + 1] + moved_lines + lines[end:]).strip()
    return [stayed] + _expand_overlong_unit(spawned, limit=limit)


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


def _unit_over_cap(text):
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
            if seconds > float(pack_limit()) + 0.001:
                return True
    return False


def _settle_ready_units(raw):
    """Drop Shot 1 clocks. Split a unit whose later cuts pass the clip limit."""
    stripped = _SHOT1_CLOCK.sub(r"\1 ", str(raw or ""))
    if not _unit_over_cap(stripped):
        return stripped
    heads = list(_UNIT_HEAD_LINE.finditer(stripped))
    if not heads:
        return stripped
    prefix = stripped[:heads[0].start()]
    blocks = []
    tail = ""
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(stripped)
        block = stripped[match.start():end].strip()
        if index == len(heads) - 1:
            block, tail = _peel_feed_tail(block)
        if _unit_over_cap(block):
            blocks.extend(_expand_overlong_unit(block))
        else:
            blocks.append(block)
    out = prefix.rstrip() + "\n\n" + "\n\n".join(block for block in blocks if block.strip())
    if tail:
        out = out.rstrip() + "\n\n" + tail
    if not out.endswith("\n"):
        out += "\n"
    return _renumber_feed_heads(out)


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
    return _pack_shot_durations(shots, limit, minimum, target_min, target_max, merge_limit)


def _pack_shot_durations(shots, limit, minimum, target_min, target_max, merge_limit=None):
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
        if spoken:
            found.append(spoken)
    return found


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
        groups = group_shot_durations(durations, limit)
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
        for spoken in storyboard_spoken_lines(storyboard):
            if spoken not in str(feed or ""):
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


def normalize_h3_shot_cuts(text):
    """Turn ``[Shot N] [start-end]`` ranges into H2 ``At MM:SS.mmm`` cuts.

    Shot 1 drops the clock. Later shots keep the range start as the cut point.
    A headed unit whose cut passes the clip limit is split, and the next unit
    starts again with an untimed Shot 1.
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
    settled = _fill_missing_h3_duration(_settle_ready_units(raw))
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


def _shot_groups(pieces):
    groups = []
    current = []
    origin = 0
    last = 0
    for number, seconds, chunk in pieces:
        if seconds is None:
            seconds = last
        last = seconds
        cap = pack_limit()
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


def _normalize_loose_h3(text):
    """Turn bare H3 field names into line-oriented sections the checker can see."""
    raw = _coerce_h3_field_heads(str(text or ""))
    ready = bool(re.search(r"(?m)^subject_definitions\s*[:：]", raw)) and has_unit_heading(raw)
    sections = {} if ready else _loose_h3_sections(raw)
    bare = len(re.findall(
        r"(?m)^(?:%s)\s*$" % "|".join(_H3_SECTION_FIELDS),
        raw,
    ))
    if ready:
        return normalize_h3_shot_cuts(_reorder_ready_h3(raw))
    if "subject_definitions" not in sections or "detailed_description" not in sections:
        return normalize_h3_shot_cuts(raw)
    pieces = _shot_pieces(sections.get("detailed_description") or "")
    groups = _shot_groups(pieces) or [(0, [])]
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
    return normalize_h3_shot_cuts("\n\n".join(blocks).strip())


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
    from end.prompt_gate import delivery_units
    from end.repair_rules.feed_unit_headers import feed_has_unit_head, recover_feed_units

    stored = _read(Path(folder) / "_内部_" / "feed.md")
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
        _write_internal(folder, "feed.md", recovered)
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


def render_feed_text(value):
    """Write an H3 segment object as one six-section block per segment.

    A ``duration:`` line wrapped around ``{"feed": "<markdown>"}`` is unwrapped
    first, so unit heads land at line start. The gate still requires those heads.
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
            return _normalize_loose_h3(inner)
        return _normalize_loose_h3(str(value or ""))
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
    return normalize_h3_shot_cuts("\n\n".join(blocks).strip())


_LIPS_RE = re.compile(r"lips\s+(?:remain|stay)\s+(?:completely\s+)?closed", re.I)
_LIPS_CLAUSE = " while his/her lips remain completely closed"
_VO_CUE = re.compile(r"voice[- ]?over|画外音|旁白|内心独白", re.I)
_OFFICIAL_VO = re.compile(
    r"says\s+in\s+an\s+off[- ]screen\s+voiceover\s*:\s*<d>.*?</d>",
    re.I | re.S,
)
_UNOFFICIAL_VO = re.compile(
    r"(?P<head>[^\n]{0,180}?(?:voice[- ]?over|画外音|旁白|内心独白)[^\n<]{0,80}?)"
    r"(?P<dialog><d>.*?</d>)",
    re.I | re.S,
)
_NARRATE_LINE = re.compile(
    r"(?P<head>[^\n]{0,80}?voice[- ]?over[^\n]{0,40}?narrates\s*:\s*)(?P<rest>[^\n]+)",
    re.I,
)


_SHORT_SUBJECT = re.compile(r"<(?:s|S)\s*(\d+)\s*>")
_D_BLOCK = re.compile(r"<d\b[^>]*>.*?</d>", re.I | re.S)
_CJK_NAME = re.compile(r"[\u4e00-\u9fff]{2,8}")
_EN_NAME = re.compile(r"\b[A-Z][a-zA-Z]{1,}(?:\s+[A-Z][a-zA-Z]+)*\b")
_NAME_STOP = {
    "subject", "picture", "video", "audio", "she", "he", "her", "his", "the",
    "and", "with", "from", "this", "that", "woman", "man", "girl", "boy",
    "standing", "indoors", "fully", "preserved", "room", "tone", "none",
    "shot", "chinese", "english", "says", "voice", "voiceover", "off",
    "screen", "while", "lips", "remain", "completely", "closed", "narrator",
    "calm", "soft", "named", "reference", "character", "person", "female",
    "male", "young", "old",
}
_FILLER_WORDS = {
    "a", "an", "the", "calm", "soft", "quiet", "low", "male", "female",
    "narrator", "narrates", "his", "her", "their", "off", "screen",
    "off-screen", "and", "with", "says", "in", "to", "of",
}
_FILLER_CJK = {"一声", "低声", "轻声"}
_SUBJECT_LEAD = re.compile(
    r"(?:<Subject\s+\d+>\s*(?:\(\s*S\d+\s*\)\s*)?|\(\s*S\d+\s*\)\s*)$"
)
_OFFICIAL_LEAD = re.compile(
    r"(?:<Subject\s+\d+>\s*(?:\(\s*S\d+\s*\)\s*)?)?"
    r"says\s+in\s+an\s+off[- ]screen\s+voiceover\s*:\s*$",
    re.I,
)


def _defined_numbers(definitions):
    return list(dict.fromkeys(re.findall(r"<Subject\s+(\d+)>", definitions or "")))


def _subject_names(definitions):
    found = []
    for line in str(definitions or "").splitlines():
        match = re.search(r"<Subject\s+(\d+)>", line)
        if not match:
            continue
        number = match.group(1)
        plain = re.sub(r"<[^>\n]+>", " ", line)
        for token in _CJK_NAME.findall(plain):
            found.append((number, token))
        for token in _EN_NAME.findall(plain):
            if token.lower() not in _NAME_STOP:
                found.append((number, token))
    return found


def _name_at(hint, name):
    if re.search(r"[\u4e00-\u9fff]", name):
        return hint.rfind(name)
    matches = list(re.finditer(r"(?<![A-Za-z])%s(?![A-Za-z])" % re.escape(name), hint))
    if not matches:
        return -1
    return matches[-1].start()


def _match_subject(definitions, hint, defined):
    """Pick a defined subject from a nearby tag, ``<sN>``, or definition name."""
    defined_set = set(defined)
    hint = hint or ""
    best = None

    def consider(position, priority, number):
        nonlocal best
        if number not in defined_set or position < 0:
            return
        rank = (position, priority)
        if best is None or rank > best[0]:
            best = (rank, number)

    for match in re.finditer(r"<Subject\s+(\d+)>", hint):
        consider(match.start(), 2, match.group(1))
    for match in _SHORT_SUBJECT.finditer(hint):
        consider(match.start(), 2, match.group(1))
    for number, name in _subject_names(definitions):
        consider(_name_at(hint, name), 3, number)
    if best:
        return best[1]
    return defined[0]


def _subject_voice(definitions, hint=""):
    """Official speaker tag for a voiceover, or empty when none is defined."""
    defined = _defined_numbers(definitions)
    if not defined:
        return ""
    number = _match_subject(definitions, hint, defined)
    return "<Subject %s> (S%s)" % (number, number)


def _lips_follow(text, end):
    return bool(_LIPS_RE.search(text[end : end + 90]))


def _drop_orphan_lips(text):
    """Remove a closed-lips clause that is not attached to a voiceover ``</d>``."""
    pattern = re.compile(
        r"[ \t]*while\s+(?:their|his/her|his|her)\s+lips\s+remain\s+completely\s+closed\.?[ \t]*$",
        re.I | re.M,
    )

    def keep(match):
        before = text[: match.start()]
        if re.search(r"</d>\s*$", before):
            return match.group(0)
        return ""

    return pattern.sub(keep, text)


def _content_offset(core, name, line_start, line_len):
    patterns = (
        r"^[ \t]*(?:【[ \t]*)?%s(?:[ \t]*】)?[ \t]*[:：][ \t]*",
        r"^[ \t]*【[ \t]*%s[ \t]*】[ \t]*",
    )
    for pattern in patterns:
        matched = re.match(pattern % re.escape(name), core)
        if matched and matched.end() < len(core):
            return line_start + matched.end()
    return line_start + line_len


def _section_spans(unit):
    """Body offsets for Ref2VA fields. The header line itself stays put."""
    headers = []
    offset = 0
    for line in str(unit or "").splitlines(keepends=True):
        newline = len(line) - len(line.rstrip("\r\n"))
        core = line[: len(line) - newline]
        found = _h3_field_header(core)
        if found:
            name, kind = found
            if kind == "close":
                headers.append((None, offset))
            else:
                headers.append((name, offset, _content_offset(core, name, offset, len(line))))
        offset += len(line)
    spans = {}
    for index, item in enumerate(headers):
        name = item[0]
        if not name or name in spans:
            continue
        end = headers[index + 1][1] if index + 1 < len(headers) else len(unit)
        content_start = item[2]
        if content_start > end:
            content_start = end
        spans[name] = (content_start, end)
    return spans


def _normalize_short_subjects(unit):
    """Rewrite ``<s1>`` / ``<s2>`` to ``<Subject 1>`` / ``<Subject 2>`` when defined.

    The same number is kept. A short tag that is not in this unit's
    subject_definitions, and is not already a ``<Subject N>`` there, stays
    as written so the patch does not invent an undefined subject.
    """
    spans = _section_spans(unit)
    if "subject_definitions" not in spans:
        return unit
    start, end = spans["subject_definitions"]
    definitions = unit[start:end]
    allowed = set(re.findall(r"<Subject\s+(\d+)>", definitions))
    allowed.update(_SHORT_SUBJECT.findall(definitions))
    if not allowed:
        return unit

    def repl(match):
        number = match.group(1)
        if number not in allowed:
            return match.group(0)
        return "<Subject %s>" % number

    return _SHORT_SUBJECT.sub(repl, unit)


def _eat_filler_backward(text, start):
    cursor = start
    while cursor > 0:
        trimmed = cursor
        while trimmed > 0 and text[trimmed - 1] in " \t":
            trimmed -= 1
        if trimmed == 0 or text[trimmed - 1] in ".。!！?？\n;；":
            break
        word = re.search(r"([A-Za-z]+(?:-[A-Za-z]+)?|[\u4e00-\u9fff]{1,4})$", text[:trimmed])
        if not word:
            break
        token = word.group(1)
        if token.lower() not in _FILLER_WORDS and token not in _FILLER_CJK:
            break
        cursor = word.start()
    return cursor


def _cue_start(before):
    official = _OFFICIAL_LEAD.search(before)
    if official:
        return official.start()
    cues = list(re.finditer(r"voice[- ]?over|画外音|旁白|内心独白", before, re.I))
    if not cues:
        return len(before)
    start = _eat_filler_backward(before, cues[-1].start())
    subject = _SUBJECT_LEAD.search(before[:start])
    if subject:
        return subject.start()
    return start


def _span_end(text, index):
    match = re.match(
        r"\s*while\s+(?:their|his/her|his|her)\s+lips\s+remain\s+completely\s+closed\.?",
        text[index:],
        re.I,
    )
    if not match:
        return index
    return index + match.end()


def _merge_spans(spans):
    merged = []
    for start, end in sorted(spans):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            continue
        merged.append((start, end))
    return merged


def _dialogue_key(tag):
    inner = re.search(r"<d\b[^>]*>(.*?)</d>", tag, re.I | re.S)
    body = (inner.group(1) if inner else "").strip()
    body = re.sub(r"^\[[^\]\n]+\]\s*", "", body).strip()
    return body.strip(" \"'“”")


def _dialogue_present(tag, detailed):
    if not detailed or not tag:
        return False
    if tag in detailed:
        return True
    key = _dialogue_key(tag)
    return bool(key) and key in detailed


def _drop_undefined_subjects(text, definitions):
    defined = set(_defined_numbers(definitions))

    def repl(match):
        if match.group(1) in defined:
            return match.group(0)
        return ""

    return re.sub(r"<Subject\s+(\d+)>", repl, text or "")


def _prepare_move(clause, definitions):
    cleaned = _drop_undefined_subjects(clause, definitions)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    return cleaned


def _spoken_span(sound, start, end):
    """Expand a dialogue match back over its voiceover lead-in, not the ambience."""
    cue = _cue_start(sound[:start])
    return cue, _span_end(sound, end)


def _clauses_to_move(sound, detailed, definitions):
    if not sound:
        return []
    moves = []
    covered = []
    for match in _D_BLOCK.finditer(sound):
        tag = match.group(0)
        if _dialogue_present(tag, detailed):
            continue
        start, end = _spoken_span(sound, match.start(), match.end())
        prepared = _prepare_move(sound[start:end], definitions)
        if not prepared:
            continue
        moves.append(prepared)
        covered.append((start, end))
    for match in _NARRATE_LINE.finditer(sound):
        rest = (match.group("rest") or "").strip()
        if not rest or rest.startswith("<d>"):
            continue
        key = rest.strip(" \"'“”")
        if key and key in (detailed or ""):
            continue
        if any(start <= match.start() < end for start, end in covered):
            continue
        cue = re.search(r"voice[- ]?over|画外音|旁白|内心独白", match.group(0), re.I)
        cue_at = match.start() + (cue.start() if cue else 0)
        start = _eat_filler_backward(sound[:cue_at], cue_at)
        subject = _SUBJECT_LEAD.search(sound[:start])
        if subject:
            start = subject.start()
        prepared = _prepare_move(sound[start:match.end()], definitions)
        if prepared:
            moves.append(prepared)
    return moves


def _append_moves(body, moves):
    extra = []
    for item in moves:
        text = str(item or "").strip()
        if not text or text in (body or ""):
            continue
        extra.append(text)
    if not extra:
        return body
    block = "\n".join(extra)
    if not str(body or "").strip():
        return block
    if body.endswith("\n"):
        return body + block
    return body + "\n" + block


def _finish_body(original, updated, at_end):
    if updated == original:
        return original
    if updated and not updated.endswith("\n") and ((not at_end) or str(original or "").endswith("\n")):
        return updated + "\n"
    return updated


def _splice(text, replacements):
    updated = text
    for start, end, new in sorted(replacements, key=lambda item: item[0], reverse=True):
        updated = updated[:start] + new + updated[end:]
    return updated


def _with_lips(phrase, text, end):
    """Closed lips on a voiceover that has no defined subject to name."""
    if _LIPS_RE.search(phrase) or _lips_follow(text, end):
        return phrase
    return phrase + _LIPS_CLAUSE


def _shot_prefix(head):
    """Keep the shot sentence that sits in front of a voiceover cue on the same line."""
    cue = re.search(r"voice[- ]?over|画外音|旁白|内心独白", head or "", re.I)
    if not cue or cue.start() <= 0:
        return ""
    prefix = head[: _eat_filler_backward(head[: cue.start()], cue.start())].rstrip()
    if not prefix:
        return ""
    return prefix + " "


def _add_lips(match, text):
    phrase = match.group(0)
    if _LIPS_RE.search(phrase) or _lips_follow(text, match.end()):
        return phrase
    return phrase + _LIPS_CLAUSE


def _rewrite_unofficial(text, definitions):
    def rewrite(match):
        head = match.group("head") or ""
        dialog = match.group("dialog") or ""
        tail = head.rstrip()
        before = text[max(0, match.start() - 90) : match.start()]
        hint = before + head + dialog
        if re.search(r"says\s+in\s+an\s+off[- ]screen\s*$", before, re.I):
            return match.group(0)
        voice = _subject_voice(definitions, hint)
        official = re.search(r"says\s+in\s+an\s+off[- ]screen\s+voiceover", head, re.I)
        if official and re.search(r"<Subject\s+\d+>", before + match.group(0)):
            return match.group(0)
        if (not official) and re.search(r"\bsays\s*:\s*$", tail, re.I) and not _VO_CUE.search(tail[-48:]):
            return match.group(0)
        if not voice:
            return _with_lips(match.group(0), text, match.end())
        return _shot_prefix(head) + "%s says in an off-screen voiceover: %s" % (voice, dialog)

    return _UNOFFICIAL_VO.sub(rewrite, text)


def _rewrite_narration(text, definitions):
    def narrate(match):
        rest = (match.group("rest") or "").strip()
        if rest.startswith("<d>") or _OFFICIAL_VO.search(match.group(0)):
            return match.group(0)
        hint = text[max(0, match.start() - 80) : match.start()] + (match.group(0) or "")
        voice = _subject_voice(definitions, hint)
        if not voice:
            return _with_lips(match.group(0), text, match.end())
        language = "Chinese" if re.search(r"[\u4e00-\u9fff]", rest) else "English"
        spoken = rest.strip(" \"'“”")
        return _shot_prefix(match.group("head") or "") + (
            "%s says in an off-screen voiceover: <d>[%s] %s</d>"
            % (voice, language, spoken)
        )

    return _NARRATE_LINE.sub(narrate, text)


def _rewrite_detailed_vo(body, definitions):
    """Official voiceover formula inside detailed_description only."""
    if not body or not _VO_CUE.search(body):
        return body
    patched = _rewrite_narration(_rewrite_unofficial(body, definitions), definitions)
    patched = _OFFICIAL_VO.sub(lambda match: _add_lips(match, patched), patched)
    return _drop_orphan_lips(patched)


def _clean_sound(text, original):
    lines = []
    for line in str(text or "").splitlines():
        line = re.sub(r"[ \t]{2,}", " ", line).strip()
        line = re.sub(r"\s+([,.;:。，、])", r"\1", line)
        line = re.sub(r"^[,;:，、]+\s*", "", line)
        line = line.strip(" \t-—")
        if not line or re.fullmatch(r"[.。,，;；:：]+", line):
            continue
        lines.append(line)
    ending = ""
    if str(original or "").endswith("\r\n"):
        ending = "\r\n"
    elif str(original or "").endswith("\n"):
        ending = "\n"
    if not lines:
        return ending
    return "\n".join(lines) + ending


def _strip_soundscape(sound, detailed):
    """Drop dialogue that detailed_description already carries. Leave ambience."""
    if not sound:
        return sound
    spans = []
    for match in _D_BLOCK.finditer(sound):
        if not _dialogue_present(match.group(0), detailed):
            continue
        spans.append(_spoken_span(sound, match.start(), match.end()))
    for match in _NARRATE_LINE.finditer(sound):
        rest = (match.group("rest") or "").strip()
        if not rest or rest.startswith("<d>"):
            continue
        key = rest.strip(" \"'“”")
        if not key or key not in (detailed or ""):
            continue
        cue = re.search(r"voice[- ]?over|画外音|旁白|内心独白", match.group(0), re.I)
        cue_at = match.start() + (cue.start() if cue else 0)
        start = _eat_filler_backward(sound[:cue_at], cue_at)
        subject = _SUBJECT_LEAD.search(sound[:start])
        if subject:
            start = subject.start()
        spans.append((start, match.end()))
    keys = []
    for match in _D_BLOCK.finditer(detailed or ""):
        key = _dialogue_key(match.group(0))
        if key and key not in keys:
            keys.append(key)
    if not spans and not any(key and key in sound for key in keys):
        return sound
    text = sound
    for start, end in reversed(_merge_spans(spans)):
        text = text[:start] + text[end:]
    for key in sorted(keys, key=len, reverse=True):
        if len(key) < 2:
            continue
        text = re.sub(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(key), "", text)
    return _clean_sound(text, sound)


def _patch_vo_unit(unit):
    normalized = _normalize_short_subjects(unit)
    spans = _section_spans(normalized)
    if "detailed_description" not in spans:
        if "overall_soundscape" in spans or not _VO_CUE.search(normalized):
            return normalized
        return _rewrite_detailed_vo(normalized, normalized)
    d0, d1 = spans["detailed_description"]
    detailed = normalized[d0:d1]
    sound_span = spans.get("overall_soundscape")
    if sound_span:
        s0, s1 = sound_span
        sound = normalized[s0:s1]
    else:
        s0 = s1 = None
        sound = ""
    definitions = ""
    if "subject_definitions" in spans:
        a, b = spans["subject_definitions"]
        definitions = normalized[a:b]
    moves = _clauses_to_move(sound, detailed, definitions) if sound else []
    detailed_out = _rewrite_detailed_vo(_append_moves(detailed, moves), definitions)
    detailed_out = _finish_body(detailed, detailed_out, d1 == len(normalized))
    sound_out = sound
    if sound:
        sound_out = _strip_soundscape(sound, detailed_out)
        sound_out = _finish_body(sound, sound_out, s1 == len(normalized))
    if detailed_out == detailed and sound_out == sound:
        return normalized
    replacements = []
    if detailed_out != detailed:
        replacements.append((d0, d1, detailed_out))
    if sound_span and sound_out != sound:
        replacements.append((s0, s1, sound_out))
    return _splice(normalized, replacements)


def patch_h3_voiceover(text):
    """Put official voiceover in detailed_description, never in overall_soundscape.

    Unofficial voiceover in detailed_description becomes
    ``<Subject N> (SN) says in an off-screen voiceover: <d>…</d>`` with closed
    lips. N is a subject already defined in that unit. ``<s1>`` / ``<s2>`` in
    the unit's subject_definitions are rewritten to ``<Subject 1>`` /
    ``<Subject 2>`` with the same number. No undefined ``<Subject 1>`` is inserted.

    overall_soundscape stays ambient. A ``<d>`` or spoken line already in
    detailed_description is removed from the soundscape. A spoken line that
    exists only in the soundscape is copied into detailed_description first
    (as the official voiceover sentence when it is voiceover) and then removed.
    Lips attach to that voiceover's ``</d>``. They are not appended at the end
    of the feed, and they are not added to on-screen speech.
    """
    raw = str(text or "")
    if "subject_definitions" not in raw:
        return raw
    hears_dialogue = bool(re.search(r"<d\b", raw, re.I))
    if not (_VO_CUE.search(raw) or _SHORT_SUBJECT.search(raw) or ("overall_soundscape" in raw and hears_dialogue)):
        return raw
    heads = list(_UNIT_HEAD_LINE.finditer(raw))
    if not heads:
        return _patch_vo_unit(raw)
    parts = [raw[: heads[0].start()]]
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
        parts.append(_patch_vo_unit(raw[match.start() : end]))
    return "".join(parts)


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
    return "\n".join(line for line in lines if line is not None).strip()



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


def _script_worker_checker(folder, locks):
    def checker(draft, _state=None):
        if str(draft or "").strip():
            _write_internal(folder, "剧本.md", draft)
        else:
            _clear_draft_file(folder, "剧本.md")
        passed, report = check_stage(folder, "script", locks, "")
        return _stage_machine_report(passed, report)

    return checker


def _storyboard_worker_checker(folder, locks):
    def checker(draft, _state=None):
        if str(draft or "").strip():
            _write_internal(folder, "分镜.md", draft)
            write_marker(folder)
        else:
            _clear_draft_file(folder, "分镜.md")
        passed, report = check_stage(folder, "storyboard", locks, "")
        human = (not passed) and needs_human(report) and not _named_storyboard_gap(report)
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
            checker=_storyboard_worker_checker(folder, locks),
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
        units = packed_units(viewed)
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
    lines = [
        mount_header("script", locks, "", only),
        "任务：剧本",
        lock_brief(locks),
        "只写剧本，放在 script。圆桌意见放在 internal。",
    ]
    if revise:
        lines.append("精修原文：1")
        lines.append("用户要改的是：%s" % revise)
    if repair and not revise:
        lines.append("机检没过。只改点名的条目，原文不要重写。")
        lines.append(repair)
    if not (revise or repair or rewriting or pipeline.get("script_from")):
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
    return "\n".join(line for line in lines if line is not None).strip()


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
        brief = "\n\n".join(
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
        )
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
    """A failed first write has no draft to keep. Stay on this gate and allow another write."""
    stored = dict(pipeline or {})
    stored.update(
        {
            "current": stage,
            "action": "wait",
            "passed": False,
            "retry_write": True,
            "report": "",
            "repair": "",
            "check": "",
        }
    )
    detail = str(error or "").strip()
    if len(detail) > 500:
        detail = detail[:500]
    label = _GATE_LABEL.get(stage, "这一阶段")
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

    brief = "\n".join(
        (
            "阶段：P0",
            "赛道：%s" % ((locks or {}).get("track") or "1"),
            "来源：%s" % ((locks or {}).get("source") or "1"),
            "动作档：%s" % ((locks or {}).get("combat") or "none"),
            "模型：%s" % ((locks or {}).get("model") or "h3"),
            "素材形态：%s" % ((locks or {}).get("material_mode") or "M1"),
            "",
            "任务：赛道分流",
            lock_brief(locks),
            "写路线说明，放在 text。不要改已经选定的锁。",
        )
    )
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
                kept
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
            result = dict(result or {})
            result["feed"] = patched_feed
            preview = dict(spec)
            preview["feed"] = patched_feed
            result["feed"] = apply_feed_binding(preview).get("feed") or patched_feed
        store_stage(folder, current, result)
        finish_trace(folder, stage_output(current, result))
        spec = _spec_patch(current, result, spec)
        if current == "storyboard" and result.get("_storyboard_contract"):
            note_hold(folder, spec.get("storyboard_hold") or "")
        passed, report = check_stage(folder, current, locks, spec.get("title") or "")
        checked = True
        if passed:
            pipeline.pop("worker_exhausted", None)
        if healed_feed:
            pipeline["rule_repairs"] = int(pipeline.get("rule_repairs") or 0) + 1
        else:
            attempts += 1
            if worker_attempts:
                attempts = worker_attempts
            pipeline["repairs"] = attempts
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
        if worker_loop or passed or current in ("asset", "storyboard", "seam", "feed") or attempts >= REPAIR_LIMIT:
            break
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
