"""Program-owned script skeleton extracted before any model write."""

import re

from end.locks import lock_brief

_SCENE_HEAD = re.compile(r"^#{2,6}\s+(.+?)\s*$")
_SCENE_ID = re.compile(r"(EP\d+[-_]?SC\d+|SC\d+|第\d+场|场\s*\d+)", re.I)
_TIME_RANGE = re.compile(
    r"[（(]\s*(\d+(?:\.\d+)?)\s*s?\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*s?\s*[)）]",
    re.I,
)
_TIME_SPAN = re.compile(r"[（(]\s*(\d+(?:\.\d+)?)\s*s\s*[)）]", re.I)
_DURATION_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:DURATION_TARGET|成片时长秒|成片时长)[ \t]*[:=：][ \t]*).+$"
)
_ASPECT_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:ASPECT_RATIO|成片画幅|画幅)[ \t]*[:=：][ \t]*).+$"
)
_STYLE_LINE = re.compile(
    r"(?m)^([ \t]*[-*]?[ \t]*(?:画风正文|STYLE_LOOK|画面风格)[ \t]*[:=：][ \t]*).+$"
)
_END_MARK = re.compile(r"(?m)^#{2,6}\s*本集结束\s*$")
_CONFORMING_HEADING = re.compile(
    r"^#{2,6}\s+(EP\d+-SC\d+)\s*｜\s*.+?"
    r"[（(]\s*\d+(?:\.\d+)?\s*s\s*[-–—~至到]\s*\d+(?:\.\d+)?\s*s\s*[)）]\s*$",
    re.I,
)
_CLOCK_RANGE = re.compile(
    r"[（(]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*[-–—~至到]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*[)）]"
)
_SEGMENT_HEAD = re.compile(r"Segment\s+\d+", re.I)


def script_skeleton(state):
    """User locks plus already confirmed scene structure. No invented scenes."""
    state = state or {}
    locks = dict(state.get("locks") or {})
    prior = str(state.get("draft") or state.get("prior_draft") or "").strip()
    scenes = parse_script_scenes(prior) if prior else []
    return {
        "locks": locks,
        "scenes": scenes,
        "fill": ("情节", "对白", "情绪", "出场"),
    }


def format_script_skeleton(skeleton):
    """Read-only contract text prepended to first-write and repair prompts."""
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    brief = lock_brief(locks)
    lines = [
        "当前剧本骨架如下。锁定槽只读，不要改写。",
        "不要在骨架外另起一篇完整剧本。",
        "只填填写槽：情节、对白、情绪、出场。",
        brief,
    ]
    scenes = list(skeleton.get("scenes") or [])
    if scenes:
        lines.append("已确认结构（只读，不得增删场次、改场号或改已锁定的时段）：")
        for scene in scenes:
            heading = str(scene.get("heading") or "").strip()
            if heading:
                lines.append("- %s" % heading)
                cast = str(scene.get("cast") or "").strip()
                if cast and cast != "【填写】":
                    lines.append("  出场：%s" % cast)
                else:
                    lines.append("  出场：【填写】")
    else:
        lines.append("场次标题必须用锁定格式：## EP001-SC01｜内·地点·日（0s - 15s）。用 EP/SC 场号、中文内外与地点时分、秒为单位的时段。不要写 Segment 1，不要写 (00:00 - 00:15) 这种时钟时段。")
        lines.append("还没有已确认的场次结构。不要虚构一场列表再把它当成锁定项。")
        lines.append("每个场次必须有填写槽「出场：角色、道具」，列出该场可见的角色和关键道具。不要由程序代写姓名。")
    lines.append("填写槽：情节、对白、情绪。每个场次还要填出场：角色、道具。写在已确认的场次里；若还没有场次，可在正文里写出结构，但场次标题必须用上面的锁定格式，且不得改写上面的用户锁。不要虚构出场姓名。")
    return "\n".join(line for line in lines if line)


_CAST_LINE = re.compile(r"^出场\s*[:：]\s*(.*)$")
_SPEAKER_LINE = re.compile(r"^(.+?)\s*[：:]\s*\S")
_NARRATION_SPEAKER = re.compile(r"^(旁白|VO|V\.?O\.?|字幕|内心独白|独白|画外音|内心)$", re.I)
_FIELD_LABELS = re.compile(r"^(情节|对白|情绪|出场|道具|角色|场景|音效|动作|画面|时间|地点|备注|钩子)$")
# 技术/视觉指示字段（特写/特效/字幕/气泡特效N/镜头等）不是对白说话人；
# 前缀匹配，带后缀或编号（气泡特效一、特效反转、字幕浮现）也跳过。
_NON_DIALOGUE_FIELD = re.compile(
    r"^(特写|特效|字幕|气泡|镜头|画面|情节|音效|动作|景别|机位|运镜|灯光|剪辑|转场|屏显|标签|视效|动画"
    r"|前景|背景|底部|顶部|左侧|右侧|屏幕|合规|遮挡|小字)"
)


def parse_script_scenes(text, include_legacy=False):
    """Scene headings already present in an accepted script. Empty if none.

    include_legacy reads Segment / clock-range headings so storyboard can
    allocate shots from an older official script. Script machine-check still
    rejects those headings as non-conforming.
    """
    found = []
    for heading, body in _scene_blocks(text, include_legacy=include_legacy):
        scene_id = _scene_id(heading)
        duration = _scene_duration(heading)
        if include_legacy:
            if not scene_id:
                scene_id = _legacy_scene_id(heading)
            if duration is None:
                duration = _clock_duration(heading)
        names, cast = _cast_from_body(body)
        found.append({
            "id": scene_id or heading,
            "heading": heading,
            "duration": duration,
            "body": body,
            "cast": cast,
            "cast_names": names,
        })
    return found


def _scene_blocks(text, include_legacy=False):
    found = []
    current = None
    buf = []
    for line in str(text or "").splitlines():
        match = _SCENE_HEAD.match(line.strip())
        heading = match.group(1).strip() if match else ""
        if heading and _is_scene_heading(heading, include_legacy=include_legacy):
            if current is not None:
                found.append((current, "\n".join(buf)))
            current = heading
            buf = []
            continue
        if current is not None:
            buf.append(line)
    if current is not None:
        found.append((current, "\n".join(buf)))
    return found


def _is_scene_heading(heading, include_legacy=False):
    scene_id = _scene_id(heading)
    if include_legacy and not scene_id:
        scene_id = _legacy_scene_id(heading)
    is_scene = bool(scene_id or _TIME_RANGE.search(heading))
    if include_legacy and (_SEGMENT_HEAD.search(heading) or _CLOCK_RANGE.search(heading)):
        is_scene = True
    return is_scene


def _cast_from_body(body):
    for line in str(body or "").splitlines():
        # 模型常把出场写成 markdown 加粗「**出场**：林遥」；去掉 * 再匹配，
        # 否则 _CAST_LINE(^出场) 匹配不到，误报「场次缺出场」。
        match = _CAST_LINE.match(re.sub(r"\*+", "", line.strip()))
        if not match:
            continue
        raw = match.group(1).strip()
        names = []
        for name in re.split(r"[、,，;；/]+", raw):
            name = name.strip()
            if not name or name == "【填写】":
                continue
            if name not in names:
                names.append(name)
        return names, raw
    return [], ""


def _scene_speakers(body):
    found = []
    for line in str(body or "").splitlines():
        raw = line.strip()
        # 【音效】/【背景乐】等是声音标注，不是对白说话人。
        if not raw or raw.startswith(("#", "▲", "-", "【")):
            continue
        match = _SPEAKER_LINE.match(raw)
        if not match:
            continue
        label = re.sub(r"\*+", "", match.group(1)).strip()
        if label.startswith("出场") or _FIELD_LABELS.match(label) or _NON_DIALOGUE_FIELD.match(label):
            continue
        speaker = re.sub(r"[（(][^）)]*[）)]", "", label).strip()
        if (
            not speaker
            or _NARRATION_SPEAKER.match(speaker)
            or _FIELD_LABELS.match(speaker)
            or _NON_DIALOGUE_FIELD.match(speaker)
        ):
            continue
        # 说话人是短人名/称谓；含句读或过长的是动作描述句（「林遥缩在角落…。屏幕高亮显示：」），
        # 不是对白说话人。
        if re.search(r"[。，！？；、]", speaker) or len(speaker) > 20:
            continue
        found.append(speaker)
    return found


def _speaker_in_cast(speaker, names):
    return speaker in names


_NORM_CAST = re.compile(r"^出场\s*[:：]\s*(.*)$")
_NORM_FIELD = re.compile(r"^(画面|音效|情绪|台词)\s*[:：]\s*(.*)$")
_NORM_ROLE_BULLET = re.compile(r"^[-•]\s*(角色|道具)\s*[:：]\s*(.*)$")
_NORM_ROLE_PLAIN = re.compile(r"^(角色|道具)\s*[:：]\s*(.*)$")
_NO_DIALOGUE = re.compile(r"^无(?:对白|解说|台词|旁白)")
_EP_FROM_ID = re.compile(r"(EP\d+)[-_]SC\d+", re.I)
_BARE_SC_ID = re.compile(r"^SC(\d+)$", re.I)
_SC_NUM = re.compile(r"SC(\d+)", re.I)
_ABSENT_NAMES = {"", "无", "没有", "无道具", "暂无", "无角色", "无人物"}


def _strip_bold(line):
    """Remove markdown emphasis markers so field lines are machine-readable."""
    return re.sub(r"\*+", "", str(line or ""))


def _split_cast_raw(raw):
    """Split a cast list on separators that are not inside parentheses."""
    text = str(raw or "").strip()
    if not text:
        return []
    parts, buf, depth = [], [], 0
    for char in text:
        if char in "（(":
            depth += 1
            buf.append(char)
        elif char in "）)":
            depth = max(0, depth - 1)
            buf.append(char)
        elif depth == 0 and char in "、,，;；/":
            name = "".join(buf).strip()
            if name:
                parts.append(name)
            buf = []
        else:
            buf.append(char)
    name = "".join(buf).strip()
    if name:
        parts.append(name)
    return parts


def _clean_cast_name(name):
    """Drop parenthesised appearance notes, keep the主名."""
    return re.sub(r"[（(][^）)]*[）)]", "", str(name or "")).strip()


def _is_absent_name(name):
    return str(name or "").strip() in _ABSENT_NAMES


def _sc_number(scene_id):
    match = _SC_NUM.search(str(scene_id or ""))
    if match:
        return match.group(1)
    match = re.search(r"第(\d+)场|场\s*(\d+)", str(scene_id or ""))
    if match:
        return match.group(1) or match.group(2)
    return ""


def _infer_ep_prefix(skeleton, lines, headings):
    for scene in (skeleton or {}).get("scenes") or []:
        match = _EP_FROM_ID.search(str(scene.get("id") or ""))
        if match:
            return match.group(1).upper()
    for heading in headings:
        match = _EP_FROM_ID.search(heading)
        if match:
            return match.group(1).upper()
    text = "\n".join(lines)
    match = re.search(r"EPISODE_ID\s*[:：]\s*(EP\d+)", text, re.I)
    if match:
        return match.group(1).upper()
    match = re.search(r"(?m)^#\s*(EP\d+)", text)
    if match:
        return match.group(1).upper()
    return "EP001"


def _canonical_heading(heading, ep):
    """EP-prefix a bare SC heading and normalise EP_SC underscores; keep the rest."""
    text = re.sub(r"(EP\d+)[-_](SC\d+)", r"\1-\2", str(heading or ""), flags=re.I)
    if not _EP_FROM_ID.search(text):
        text = re.sub(
            r"\bSC(\d+)",
            lambda m: "%s-SC%s" % (ep, m.group(1)),
            text,
            flags=re.I,
        )
    return text


def _canonicalize_skeleton_scenes(scenes):
    """EP-prefix and dedup confirmed scenes so restore never re-inserts bare heads.

    A prior bad draft can leave both ``EP001-SC01`` and a trailing empty ``SC01``
    in the skeleton; without this, _restore_scene_headings would treat the bare
    id as missing and append it again, re-anchoring the bad format.
    """
    scenes = list(scenes or [])
    ep = "EP001"
    for scene in scenes:
        match = _EP_FROM_ID.search(str(scene.get("id") or ""))
        if match:
            ep = match.group(1).upper()
            break
    out, index = [], {}
    for scene in scenes:
        scene = dict(scene)
        sid = str(scene.get("id") or "")
        heading = str(scene.get("heading") or "")
        num = _sc_number(sid) or _sc_number(heading)
        if not num:
            out.append(scene)
            continue
        match = _EP_FROM_ID.search(sid)
        scene_ep = match.group(1).upper() if match else ep
        if _BARE_SC_ID.match(sid):
            scene["id"] = "%s-SC%s" % (scene_ep, num)
        elif re.match(r"EP\d+_SC", sid, re.I):
            scene["id"] = sid.replace("_", "-")
        if heading:
            scene["heading"] = _canonical_heading(heading, scene_ep)
        key = (scene_ep, num)
        if key in index:
            prev = out[index[key]]
            prev_empty = not (prev.get("cast_names") or str(prev.get("body") or "").strip())
            cur_empty = not (scene.get("cast_names") or str(scene.get("body") or "").strip())
            if prev_empty and not cur_empty:
                out[index[key]] = scene
            continue
        index[key] = len(out)
        out.append(scene)
    return out


def _split_embedded_speakers(value, cast_names):
    """台词字段里嵌了多个「角色名：台词」时按说话人拆开，各自正确归属。"""
    names = [n for n in cast_names if n and not _is_absent_name(_clean_cast_name(n))]
    if not names:
        return []
    pattern = re.compile(
        "(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\s*[：:]"
    )
    matches = list(pattern.finditer(value))
    if len(matches) < 2:
        return []
    segments = []
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(value)
        text = value[match.end():end].strip()
        if text:
            segments.append("%s：%s" % (match.group(1), text))
    return segments


def _normalize_dialogue(value, characters, cast_names):
    """Map a 台词 field to attributed line(s), or drop a pure无对白说明.

    归属策略（避免错角色对口型）：已带说话人原样保留；嵌多个说话人拆开各归；
    仅一个角色归该角色；多角色歧义或无角色保守回退旁白（VO），不猜具体角色。
    """
    value = str(value or "").strip()
    if not value:
        return ""
    core = re.sub(r"^[（(]\s*", "", value)
    core = re.sub(r"\s*[）)]$", "", core).strip()
    if _is_absent_name(core) or _NO_DIALOGUE.match(core):
        return ""
    for name in cast_names:
        if name and (value.startswith(name + "：") or value.startswith(name + ":")):
            return value
    embedded = _split_embedded_speakers(value, cast_names)
    if embedded:
        return "\n".join(embedded)
    chars = [c for c in (characters or []) if c and not _is_absent_name(c)]
    if len(chars) == 1:
        return "%s：%s" % (chars[0], value)
    return "旁白（VO）：%s" % value


def _normalize_scene_body(body):
    """Normalise one scene body: inline cast, plain fields, ▲/【音效】/情绪/台词."""
    cast_indices, first_cast = set(), None
    inline_value, cast_empty, in_cast = None, False, False
    nested_chars, nested_props = [], []
    for i, line in enumerate(body):
        plain = _strip_bold(line).strip()
        if not plain:
            continue
        cast_match = _NORM_CAST.match(plain)
        if cast_match:
            in_cast = True
            cast_indices.add(i)
            if first_cast is None:
                first_cast = i
            value = cast_match.group(1).strip()
            if value:
                inline_value, cast_empty = value, False
            else:
                cast_empty = True
            continue
        bullet = _NORM_ROLE_BULLET.match(plain)
        plain_role = _NORM_ROLE_PLAIN.match(plain)
        if bullet or (plain_role and in_cast and cast_empty):
            match = bullet or plain_role
            kind, value = match.group(1), match.group(2).strip()
            cast_indices.add(i)
            if first_cast is None:
                first_cast = i
            for name in _split_cast_raw(value):
                cleaned = _clean_cast_name(name)
                if _is_absent_name(cleaned):
                    continue
                bucket = nested_chars if kind == "角色" else nested_props
                if cleaned not in bucket:
                    bucket.append(cleaned)
            continue
        in_cast, cast_empty = False, False

    inline_names = _split_cast_raw(inline_value) if inline_value else []
    inline_chars = [
        n for n in inline_names
        if n != "【填写】" and not _is_absent_name(_clean_cast_name(n))
    ]
    if nested_chars or nested_props:
        names = []
        for name in inline_names + nested_chars + nested_props:
            if name and name not in names:
                names.append(name)
        cast_value = "、".join(names)
    elif inline_value is not None:
        cast_value = inline_value
    else:
        cast_value = None
    first_char = nested_chars[0] if nested_chars else (inline_chars[0] if inline_chars else None)
    cast_names = inline_names + nested_chars + nested_props

    out, cast_emitted = [], False
    for i, line in enumerate(body):
        if i in cast_indices:
            if not cast_emitted and i == first_cast and cast_value:
                out.append("出场：" + cast_value)
                cast_emitted = True
            continue
        plain = _strip_bold(line).strip()
        if not plain:
            out.append(line)
            continue
        field = _NORM_FIELD.match(plain)
        if field:
            label, value = field.group(1), field.group(2).strip()
            if label == "画面":
                if value:
                    out.append("▲ " + value)
            elif label == "音效":
                if value and not _is_absent_name(_clean_cast_name(value)):
                    out.append("【音效】" + value)
            elif label == "情绪":
                if value:
                    out.append("情绪：" + value)
            elif label == "台词":
                spoken = _normalize_dialogue(value, nested_chars or inline_chars, cast_names)
                if spoken:
                    out.append(spoken)
            continue
        out.append(_strip_bold(line))
    return out


def normalize_script_format(text, skeleton=None):
    """Normalise a non-standard script to the formal-script format. Idempotent.

    Fixes the repair-loop anchoring bug: bold/nested fields, bare ``## SC0N``
    heads and trailing empty duplicate heads are rewritten to the standard
    inline-cast / ▲ / 【音效】 / 情绪 / 角色名：台词 shape, while standard
    content, the episode title and lock lines are preserved verbatim.
    """
    raw = str(text or "")
    if not raw.strip():
        return raw
    lines = raw.split("\n")
    scene_idx, end_idx = [], None
    for i, line in enumerate(lines):
        stripped = line.strip()
        match = _SCENE_HEAD.match(stripped)
        if match and _is_scene_heading(match.group(1).strip()):
            scene_idx.append(i)
        elif end_idx is None and _END_MARK.match(stripped):
            end_idx = i
    if not scene_idx:
        return raw
    limit = end_idx if end_idx is not None else len(lines)
    scene_idx = [i for i in scene_idx if i < limit]
    if not scene_idx:
        return raw
    headings = [_SCENE_HEAD.match(lines[i].strip()).group(1).strip() for i in scene_idx]
    ep = _infer_ep_prefix(skeleton, lines, headings)

    blocks = []
    for k, i in enumerate(scene_idx):
        body_end = scene_idx[k + 1] if k + 1 < len(scene_idx) else limit
        blocks.append({
            "idx": i,
            "heading": headings[k],
            "body": lines[i + 1:body_end],
            "drop": False,
        })
    seen = {}
    for block in blocks:
        hid = _scene_id(block["heading"])
        num = _sc_number(hid)
        if not num:
            continue
        match = _EP_FROM_ID.search(hid)
        block_ep = match.group(1).upper() if match else ep
        key = (block_ep, num)
        has_content = any(line.strip() for line in block["body"])
        if key in seen:
            prev = seen[key]
            prev_content = any(line.strip() for line in prev["body"])
            if has_content and not prev_content:
                prev["drop"] = True
                seen[key] = block
            elif not has_content:
                block["drop"] = True
            # both have content: keep both rather than lose story text
        else:
            seen[key] = block

    out = lines[:scene_idx[0]]
    for block in blocks:
        if block["drop"]:
            continue
        orig = lines[block["idx"]]
        prefix = orig[: len(orig) - len(orig.lstrip())]
        hashes = re.match(r"#+", orig.strip())
        mark = hashes.group(0) if hashes else "##"
        out.append("%s%s %s" % (prefix, mark, _canonical_heading(block["heading"], ep)))
        out.extend(_normalize_scene_body(block["body"]))
    if end_idx is not None:
        out.extend(lines[end_idx:])
    return "\n".join(out)


def restore_script_locks(text, skeleton):
    """Write user locks and confirmed scene headings back if the model tampered.

    Normalise the draft first so the stored/repair-fed script is standard format,
    then restore lock values and confirmed headings. Skeleton scenes are
    canonicalised so a bad prior draft cannot re-insert bare duplicate heads.
    """
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    raw = str(text or "")
    raw = normalize_script_format(raw, skeleton)
    raw = _restore_lock_lines(raw, locks)
    scenes = _canonicalize_skeleton_scenes(skeleton.get("scenes") or [])
    return _restore_scene_headings(raw, scenes)


def script_skeleton_failures(text, skeleton):
    """Slot-fidelity failures after a write. Empty when locks still match."""
    skeleton = skeleton or {}
    locks = skeleton.get("locks") or {}
    raw = str(text or "")
    errors = []
    seconds = locks.get("duration_seconds")
    if seconds not in (None, ""):
        found = _header_value(_DURATION_LINE, raw)
        if found is not None and not _same_duration(found, seconds):
            errors.append("时长锁被改写：正文是 %s，锁定为 %s 秒" % (found, seconds))
    aspect = str(locks.get("aspect") or "").strip()
    if aspect:
        found = _header_value(_ASPECT_LINE, raw)
        if found is not None and _normalize_aspect(found) != _normalize_aspect(aspect):
            errors.append("画幅锁被改写：正文是 %s，锁定为 %s" % (found, aspect))
    style = str(locks.get("style_look") or locks.get("style") or "").strip()
    if style:
        found = _header_value(_STYLE_LINE, raw)
        if found is not None and found != style:
            errors.append("画风锁被改写：正文不是锁定的画风正文")
    written = {scene["id"]: scene for scene in parse_script_scenes(raw) if scene.get("id")}
    # 与 restore 一致：先规范化 skeleton 场次（EP 前缀+去重），避免坏上一稿带来的
    # 裸 SC id 被误报「锁定场次缺失」，触发多余修补。
    for scene in _canonicalize_skeleton_scenes(skeleton.get("scenes") or []):
        scene_id = scene.get("id")
        if not scene_id:
            continue
        current = written.get(scene_id)
        if current is None:
            errors.append("锁定场次缺失：%s" % scene_id)
            continue
        if scene.get("heading") and current.get("heading") != scene.get("heading"):
            errors.append("锁定场次被改写：%s" % scene_id)
    for heading in _nonconforming_scene_headings(raw):
        errors.append(
            "场次标题不是锁定格式：%s。须为 ## EP001-SC01｜内·地点·日（0s - 15s）" % heading
        )
    if seconds not in (None, ""):
        durations = [
            scene.get("duration")
            for scene in parse_script_scenes(raw)
            if _CONFORMING_HEADING.match("## %s" % (scene.get("heading") or ""))
        ]
        if durations and all(item is not None for item in durations):
            total = sum(float(item) for item in durations)
            target = float(seconds)
            if total != target:
                display = int(total) if float(total).is_integer() else total
                errors.append("场次时段合计是 %s 秒，锁定为 %s 秒" % (display, seconds))
    scenes = parse_script_scenes(raw)

    def _real_names(names):
        return [
            n for n in (names or [])
            if n and n != "【填写】" and not _is_absent_name(_clean_cast_name(n))
        ]

    # B (enforce early): an empty cast is only legal for a genuinely character-less
    # scenery/VO film (no real cast anywhere AND no character dialogue). Otherwise
    # catch it here at the script gate, where repair can still add the cast.
    any_real_cast = any(_real_names(s.get("cast_names")) for s in scenes)
    any_character_speech = any(_scene_speakers(s.get("body") or "") for s in scenes)
    characterless = not any_real_cast and not any_character_speech
    for scene in scenes:
        if not _CONFORMING_HEADING.match("## %s" % (scene.get("heading") or "")):
            continue
        names = _real_names(scene.get("cast_names"))
        scene_id = scene.get("id") or scene.get("heading")
        if not names:
            if not characterless:
                errors.append("场次缺出场：%s 必须有「出场：」并列出至少一个角色或道具" % scene_id)
            continue
        for speaker in _scene_speakers(scene.get("body") or ""):
            if not _speaker_in_cast(speaker, names):
                errors.append("对白说话人「%s」未出现在 %s 的出场名单里" % (speaker, scene_id))
    return errors



def _nonconforming_scene_headings(text):
    found = []
    for line in str(text or "").splitlines():
        raw = line.strip()
        match = _SCENE_HEAD.match(raw)
        if not match:
            continue
        heading = match.group(1).strip()
        if not _is_scene_like_heading(heading):
            continue
        if _CONFORMING_HEADING.match(raw):
            continue
        found.append(heading)
    return found


def _is_scene_like_heading(heading):
    if _SEGMENT_HEAD.search(heading) or _CLOCK_RANGE.search(heading):
        return True
    if _TIME_RANGE.search(heading) or _TIME_SPAN.search(heading):
        return True
    return bool(_scene_id(heading))


def _header_value(pattern, text):
    match = pattern.search(str(text or ""))
    if not match:
        return None
    line = match.group(0)
    parts = re.split(r"[:=：]", line, maxsplit=1)
    if len(parts) < 2:
        return ""
    return parts[1].strip()


def _same_duration(found, seconds):
    match = re.search(r"(\d+(?:\.\d+)?)", str(found or ""))
    if not match:
        return False
    value = float(match.group(1))
    target = float(seconds)
    return value == target


def _normalize_aspect(value):
    return re.sub(r"\s+", "", str(value or "")).replace("：", ":")


def _scene_id(heading):
    match = _SCENE_ID.search(heading)
    if not match:
        return ""
    raw = re.sub(r"\s+", "", match.group(1))
    raw = raw.replace("_", "-")
    if raw.upper().startswith("EP") or raw.upper().startswith("SC"):
        return raw.upper()
    return raw


def _legacy_scene_id(heading):
    match = _SEGMENT_HEAD.search(heading)
    if not match:
        return ""
    number = re.search(r"\d+", match.group(0))
    if not number:
        return ""
    return "SEGMENT-%s" % number.group(0)


def _clock_seconds(hours_or_minutes, minutes_or_seconds, maybe_seconds):
    if maybe_seconds is None:
        return int(hours_or_minutes) * 60 + int(minutes_or_seconds)
    return int(hours_or_minutes) * 3600 + int(minutes_or_seconds) * 60 + int(maybe_seconds)


def _clock_duration(heading):
    match = _CLOCK_RANGE.search(heading)
    if not match:
        return None
    start = _clock_seconds(match.group(1), match.group(2), match.group(3))
    end = _clock_seconds(match.group(4), match.group(5), match.group(6))
    seconds = end - start
    if seconds <= 0:
        return None
    return int(seconds)


def _scene_duration(heading):
    span = _TIME_RANGE.search(heading)
    if span:
        start = float(span.group(1))
        end = float(span.group(2))
        seconds = end - start
        if seconds <= 0:
            return None
        return int(seconds) if seconds.is_integer() else seconds
    single = _TIME_SPAN.search(heading)
    if not single:
        return None
    seconds = float(single.group(1))
    if seconds <= 0:
        return None
    return int(seconds) if seconds.is_integer() else seconds


def _restore_lock_lines(text, locks):
    seconds = locks.get("duration_seconds")
    aspect = str(locks.get("aspect") or "").strip()
    style = str(locks.get("style_look") or locks.get("style") or "").strip()
    raw = str(text or "")
    # Replacement functions keep user text out of the re.sub replacement template,
    # so a backslash in aspect/style is literal, not a bad escape.
    if seconds not in (None, "") and _DURATION_LINE.search(raw):
        raw = _DURATION_LINE.sub(lambda m: m.group(1) + "%s 秒" % seconds, raw, count=1)
    if aspect and _ASPECT_LINE.search(raw):
        raw = _ASPECT_LINE.sub(lambda m: m.group(1) + aspect, raw, count=1)
    if style and _STYLE_LINE.search(raw):
        raw = _STYLE_LINE.sub(lambda m: m.group(1) + style, raw, count=1)
    return raw


def _restore_scene_headings(text, scenes):
    if not scenes:
        return str(text or "")
    lines = str(text or "").splitlines()
    seen = set()
    for index, line in enumerate(lines):
        match = _SCENE_HEAD.match(line.strip())
        if not match:
            continue
        scene_id = _scene_id(match.group(1).strip())
        for scene in scenes:
            if scene_id and scene_id == scene.get("id"):
                prefix = line[: len(line) - len(line.lstrip())]
                hashes = re.match(r"#+", line.strip())
                mark = hashes.group(0) if hashes else "##"
                lines[index] = "%s%s %s" % (prefix, mark, scene.get("heading") or match.group(1).strip())
                seen.add(scene["id"])
                break
    missing = [scene for scene in scenes if scene.get("id") and scene["id"] not in seen]
    if missing:
        insert_at = len(lines)
        for index, line in enumerate(lines):
            if _END_MARK.match(line.strip()):
                insert_at = index
                break
        block = []
        for scene in missing:
            if block:
                block.append("")
            block.append("## %s" % (scene.get("heading") or scene["id"]))
        lines[insert_at:insert_at] = block if insert_at == len(lines) else block + [""]
    return "\n".join(lines)

