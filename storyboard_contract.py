"""One storyboard manuscript. shots[] is a projection of the same shot ids.

Previs files stay on disk. This module does not read them and does not invent
a duration or an asset id.
"""

import json
import re
from pathlib import Path

from hint_contracts import HintContract, register

CONTRACT = "shot-prose-v1"
FILL = "补写分镜"
COMPLETE = "补全"
MARKER = "分镜.contract"
HOLD = "分镜.hold"
PLACEHOLDER_PROMPT = "按这张资产图演这一镜"

ASSET_FIELD_EXAMPLE = "资产：图1，图1_3，图2_3"


def asset_field_example(known_ids=None):
    """Format-only example drawn from the live catalog, never invented suffix ids."""
    ids = [str(item).strip() for item in (known_ids or []) if str(item).strip()]
    if not ids:
        return "资产：图1"
    return "资产：" + "，".join(ids[:3])


def asset_field_rules(known_ids=None):
    ids = [str(item).strip() for item in (known_ids or []) if str(item).strip()]
    lines = [
        "资产字段只写对照表里的完整 id，原样照抄，多个用中文逗号「，」分开。",
        "格式示例（只示范格式，对照表里没有的 id 不要用）：%s" % asset_field_example(ids),
        "资产字段不要写括号、名称或说明。名称可以写在动作或站位。",
        "不要按类别重编号，不要靠名称猜 id，不要发明对照表以外的 id。",
    ]
    if any("_" in item for item in ids):
        lines.append("对照表里写了带后缀的 id，就按原样写，不要把图1_3写成图1。")
    else:
        lines.append("对照表没有带后缀的 id 时，不要自造图1_3 这类编号。")
    lines.append("这一镜的人物或场景对不上对照表时，资产字段留空，不要改用别的资产。")
    return "\n".join(lines)


def storyboard_instruction(known_ids=None):
    example = asset_field_example(known_ids)
    return "\n".join((
        "只写一份完整分镜，放在 storyboard 字符串。不要写 previs，不要写预演故事板。",
        "不要写段、格、六问、九宫格或预演完成标记。",
        "每一镜一个标题，标题单独成行。镜号写成 S01、S02：",
        "## S01",
        "动作：这一镜里发生的动作",
        "景别机位：景别和机位",
        "时长：6",
        example,
        "站位、朝向、光线、对白、旁白只有这一镜确实要写才各占一行。",
        "时长必须是这一镜写出的整数秒，不要省略，也不要写区间。",
        asset_field_rules(known_ids),
        "不要另写一份镜头稿。若仍然提交 shots，每一项的 id、duration、images 必须和同一镜号正文一致。",
    ))


ASSET_FIELD_RULES = asset_field_rules()
STORYBOARD_INSTRUCTION = storyboard_instruction()

_CATALOG_LINE = re.compile(r"^(\S+)\s*=\s+\S")


def known_ids_from_brief(brief):
    """Catalog ids from locked-asset lines in a brief, in written order."""
    found = []
    in_catalog = False
    for line in str(brief or "").splitlines():
        text = line.strip()
        if text.startswith("已锁定资产"):
            in_catalog = True
            continue
        if not in_catalog:
            continue
        if not text:
            break
        match = _CATALOG_LINE.match(text)
        if not match:
            break
        asset_id = match.group(1).strip()
        if asset_id and asset_id not in found:
            found.append(asset_id)
    return found

_HEADING = re.compile(r"^##\s*(?:镜号\s*)?(S\d+)\b", re.I)
_FIELD = re.compile(
    r"^(动作|景别机位|时长|资产|站位|朝向|光线|对白|旁白)\s*[:：]\s*(.*)$"
)
_DURATION = re.compile(r"^(\d+)\s*秒?$")


def needs_human(report):
    """Structural storyboard failures wait for an explicit rewrite."""
    text = str(report or "").strip()
    if "分镜是空的" in text or "预演故事板是空的" in text:
        return True
    return text.startswith("分镜未完成") or text.startswith("镜头不一致")


def has_shot_headings(text):
    return any(_HEADING.match(line.strip()) for line in str(text or "").splitlines())


def _canonical_id(raw):
    match = re.search(r"(\d+)", str(raw or ""))
    if not match:
        return str(raw or "").strip().upper()
    return "S%02d" % int(match.group(1))


def _blocks(text):
    found = []
    current = None
    for line in str(text or "").splitlines():
        heading = _HEADING.match(line.strip())
        if heading:
            if current is not None:
                found.append(current)
            current = {"id": _canonical_id(heading.group(1)), "fields": {}}
            continue
        if current is None:
            continue
        field = _FIELD.match(line.strip())
        if field and field.group(1) not in current["fields"]:
            current["fields"][field.group(1)] = field.group(2).strip()
    if current is not None:
        found.append(current)
    return found


def _duration(text):
    match = _DURATION.match(str(text or "").strip())
    if not match:
        return None
    value = int(match.group(1))
    if value <= 0:
        return None
    return value


# 声明自己**没有画面**的镜头：黑场 / 纯声音尾声。
# 实测项目 3ff5a307a2c2 的 S07（景别机位「黑场 / 无」，16 秒纯声音）资产栏留空，
# 被判「缺资产」→ 3 轮自动返修都改不过。根因是**简报与机检互相矛盾**：
#   简报（trace 0004）：这一镜的人物或场景对不上对照表时，资产字段留空，不要改用别的资产。
#   机检（本文件 _assets）：资产栏为空 → 缺资产 → 拦住。
# 模型照简报做了却被拦，而它没有合法走法：填资产 = 简报明令禁止的「改用别的资产」，
# 留空 = 机检 FAIL。所以这不是模型能力问题，是规格自相矛盾。
# 只认**景别机位**里的黑场词，不认裸「无」——「远景 / 无」这种有画面的不能混进来。
_PICTURELESS = re.compile(r"黑场|黑屏|纯黑|全黑|无画面")


def is_pictureless(fields):
    """这一镜是否声明自己没有画面（黑场 / 纯声音）。"""
    return bool(_PICTURELESS.search(str((fields or {}).get("景别机位") or "")))


def _assets(text, known):
    parts = [part for part in re.split(r"[、,，\s]+", str(text or "").strip()) if part]
    if not parts:
        return None, "资产"
    unknown = [part for part in parts if part not in known]
    if unknown:
        return None, "资产不在对照表：" + "，".join(unknown)
    return parts, ""


_ASSET_LINE = re.compile(r"^[ \t]*资产[ \t]*[:：][ \t]*(.*)$")


def parse_asset_line(line):
    """Ids on one ``资产：`` line, in the order written. ``None`` when it is not that line."""
    match = _ASSET_LINE.match(str(line or "").strip())
    if not match:
        return None
    found = []
    for part in re.split(r"[、,，\s]+", match.group(1).strip()):
        if part and part not in found:
            found.append(part)
    return found


def format_asset_line(ids):
    """``资产：图1，图4``. An empty list is an empty string, not a blank field."""
    cleaned = []
    for item in ids or []:
        text = str(item or "").strip()
        if text and text not in cleaned:
            cleaned.append(text)
    if not cleaned:
        return ""
    return "资产：" + "，".join(cleaned)


def asset_ids_from_text(text):
    """Ids from the first ``资产：`` line in a shot or a packed unit. ``None`` when absent."""
    for line in str(text or "").splitlines():
        parsed = parse_asset_line(line)
        if parsed is not None:
            return parsed
    return None


def storyboard_asset_ids(text):
    """``{shot_id: [ids]}`` copied from each 资产栏. Titles are not matched to ids."""
    found = {}
    for block in _blocks(text):
        if "资产" not in block["fields"]:
            found.setdefault(block["id"], [])
            continue
        found[block["id"]] = parse_asset_line("资产：" + block["fields"]["资产"]) or []
    return found


def _prompt(fields):
    chunks = [fields.get("动作") or "", fields.get("景别机位") or ""]
    for label in ("站位", "朝向", "光线"):
        value = fields.get(label) or ""
        if value:
            chunks.append("%s：%s" % (label, value))
    return "\n".join(chunk for chunk in chunks if chunk)


def project_shots(text, known_ids):
    """Return ``(shots, report)``. ``shots`` is empty when the manuscript is not usable.

    A missing duration stays missing. Asset names are not matched to ids.
    """
    known = {str(item).strip() for item in (known_ids or []) if str(item).strip()}
    blocks = _blocks(text)
    if not blocks:
        return [], "分镜未完成：缺镜号"
    shots = []
    gaps = []
    notes = []
    seen = set()
    for block in blocks:
        shot_id = block["id"]
        fields = block["fields"]
        missing = []
        if shot_id in seen:
            missing.append("镜号重复")
        seen.add(shot_id)
        if not fields.get("动作"):
            missing.append("动作")
        if not fields.get("景别机位"):
            missing.append("景别机位")
        duration = _duration(fields.get("时长") or "")
        if duration is None:
            missing.append("时长")
        images, asset_gap = _assets(fields.get("资产") or "", known)
        if images is None:
            if asset_gap == "资产":
                if is_pictureless(fields):
                    # 无画面镜头没有可挂的素材：留空是**唯一正确**的写法，放行。
                    images = []
                else:
                    missing.append("资产")
                    # 文案必须说清这不是"忘了填"：模型一旦以为漏了字段，就会随便挂一个
                    # 资产去过机检——而那正是简报明令禁止的「改用别的资产」。
                    notes.append("资产栏为空但这一镜有画面：图册里没有它要的素材。"
                                 "要么回 P2 补资产，要么改写这一镜让它只用图册里的素材；"
                                 "不要为了过机检随便挂一个资产。")
            else:
                missing.append(asset_gap)
        if missing:
            # Keep a leading 缺 only for absent fields; unknown ids keep their own label.
            labels = []
            unknown = []
            for item in missing:
                if item.startswith("资产不在对照表"):
                    unknown.append(item)
                else:
                    labels.append(item)
            parts = []
            if labels:
                parts.append("缺%s" % "、".join(labels))
            parts.extend(unknown)
            gaps.append("%s %s" % (shot_id, "，".join(parts)))
            continue
        shots.append(
            {
                "id": shot_id,
                "duration": duration,
                "prompt": _prompt(fields),
                "images": images,
                "dialogue": fields.get("对白") or "",
                "narration": fields.get("旁白") or "",
            }
        )
    if gaps:
        text = "分镜未完成：" + "；".join(gaps)
        if notes:
            text += "。" + "".join(dict.fromkeys(notes))
        return [], text
    return shots, ""


def _is_placeholder(shots):
    if not isinstance(shots, list) or not shots:
        return True
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        prompt = str(shot.get("prompt") or "").strip()
        if prompt and prompt != PLACEHOLDER_PROMPT:
            return False
    return True


def _same_images(left, right):
    return [str(item) for item in (left or [])] == [str(item) for item in (right or [])]


def shots_conflict(projected, supplied):
    """Reject a second shot list that disagrees. A placeholder list is not a manuscript."""
    if not isinstance(supplied, list) or not supplied or _is_placeholder(supplied):
        return ""
    rows = [item for item in supplied if isinstance(item, dict)]
    if not rows:
        return ""
    got = [_canonical_id(item.get("id") or item.get("shot_id") or "") for item in rows]
    want = [item["id"] for item in projected]
    if got != want:
        return "镜头不一致：正文镜号 %s，shots 镜号 %s" % ("、".join(want), "、".join(got))
    for shot, row in zip(projected, rows):
        raw = row.get("duration")
        if raw in (None, ""):
            raw = row.get("duration_sec")
        try:
            duration = int(raw)
        except (TypeError, ValueError):
            return "镜头不一致：%s 的 shots 没有时长" % shot["id"]
        if duration != int(shot["duration"]):
            return "镜头不一致：%s 时长正文 %s，shots 为 %s" % (shot["id"], shot["duration"], duration)
        images = row.get("images")
        if images is None:
            images = []
        if not isinstance(images, list):
            images = [images]
        if not _same_images(shot["images"], images):
            return "镜头不一致：%s 资产正文 %s，shots 为 %s" % (
                shot["id"],
                "、".join(shot["images"]),
                "、".join(str(item) for item in images),
            )
    return ""


def locked_asset_catalog(assets):
    """Final asset ids already stored on the spec. Names stay labels, not a second catalog."""
    lines = ["已锁定资产 id 对照（资产字段只写等号左边的 id）："]
    seen = set()
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        asset_id = str(asset.get("id") or "").strip()
        if not asset_id or asset_id in seen:
            continue
        seen.add(asset_id)
        name = str(asset.get("title") or asset.get("subject") or "").strip() or "名称未写"
        lines.append("%s = %s" % (asset_id, name))
    if len(lines) == 1:
        return "已锁定资产 id 对照：空。资产字段留空，不要编造 id。"
    return "\n".join(lines)


def known_ids(assets):
    found = []
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        asset_id = str(asset.get("id") or "").strip()
        if asset_id and asset_id not in found:
            found.append(asset_id)
    return found


def project_into_spec(spec, result):
    """Project a new storyboard. Do not copy previs and do not keep a placeholder shot."""
    from end.seam_ledger import drop_packing

    spec = drop_packing(dict(spec or {}))
    result = result or {}
    text = str(result.get("storyboard") or "").strip()
    if text:
        spec["storyboard"] = text
    shots, report = project_shots(text, known_ids(spec.get("assets")))
    if not report:
        report = shots_conflict(shots, result.get("shots"))
    spec["storyboard_contract"] = CONTRACT
    if report:
        spec["storyboard_hold"] = report
        if _is_placeholder(spec.get("shots")):
            spec["shots"] = []
        return spec
    spec["shots"] = shots
    spec.pop("storyboard_hold", None)
    return spec


def lock_projected_shots(before, after):
    """Feed may rewrite prompt text. It may not renumber shots or invent duration or assets."""
    if (before or {}).get("storyboard_contract") != CONTRACT:
        return after
    after = dict(after or {})
    locked = [dict(item) for item in (before.get("shots") or []) if isinstance(item, dict)]
    prompts = {}
    for item in after.get("shots") or []:
        if isinstance(item, dict) and item.get("id"):
            prompts[item.get("id")] = item.get("prompt")
    restored = []
    for src in locked:
        row = dict(src)
        prompt = prompts.get(src.get("id"))
        if str(prompt or "").strip():
            row["prompt"] = prompt
        restored.append(row)
    after["shots"] = restored
    after["storyboard_contract"] = CONTRACT
    return after


def _internal(folder):
    return Path(folder) / "_内部_"


def write_marker(folder):
    path = _internal(folder)
    path.mkdir(parents=True, exist_ok=True)
    (path / MARKER).write_text(CONTRACT + "\n", encoding="utf-8")


def marker_present(folder):
    path = _internal(folder) / MARKER
    if not path.is_file():
        return False
    try:
        return path.read_text(encoding="utf-8").strip() == CONTRACT
    except OSError:
        return False


def note_hold(folder, message):
    path = _internal(folder) / HOLD
    text = str(message or "").strip()
    if not text:
        if path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")


def read_hold(folder):
    path = _internal(folder) / HOLD
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def rendering_conflict(folder):
    """Stop a paid resume when a contracted board no longer matches video steps.

    Projects without the new contract keep the existing resume behavior.
    """
    path = Path(folder) / "spec.json"
    if not path.is_file():
        return ""
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(spec, dict) or spec.get("storyboard_contract") != CONTRACT:
        return ""
    shot_ids = [
        str(item.get("id"))
        for item in (spec.get("shots") or [])
        if isinstance(item, dict) and item.get("id")
    ]
    if not shot_ids:
        return ""
    from end.render_loop import load_run_state

    steps = (load_run_state(folder).get("steps") or {})
    video_ids = [
        str(step_id)
        for step_id, step in steps.items()
        if isinstance(step, dict) and step.get("kind") == "video"
    ]
    extra = [step_id for step_id in video_ids if step_id not in shot_ids]
    if not extra:
        return ""
    return "分镜镜号与已开始的出片不一致（%s）。已暂停，不会从预演稿重建，也不会继续出片。" % "、".join(extra)


# ── 提示词契约（只记元数据，正文留在 project_shots 的发出点）──────────────────
# 闭环测试：tests/test_hint_contracts_script.py；机制说明：docs/hint-contracts.md。

register(HintContract(
    id="storyboard.asset_empty_with_picture",
    where="storyboard_contract.py:project_shots",
    promises=("图册里没有它要的素材", "回 P2 补资产", "改写这一镜让它只用图册里的素材"),
    forbids=("为了过机检随便挂一个资产",),
    note="实测 3ff5a307a2c2：简报「对不上对照表就留空」与机检「空=缺资产」互相矛盾，烧 3 轮。"
         "现无画面镜头（景别机位含黑场词）留空放行；有画面仍拦，文案指两条真路。"
         "「不要随便挂一个资产」是语义约束：机检只认 id 在对照表，判不了挂得对不对（docs 如实记）。",
))
