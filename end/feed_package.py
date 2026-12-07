"""投喂稿包导出器（docs/feed-to-pro-workflow.md 第 3 节 P1，纯数据序列化）。

spec + _内部_/feed.md + _内部_/分镜衔接.json + locks + outputs → manifest.json
+ 可选媒体的 zip。唯一跨仓库共享物是数据契约 docs/schema/feed-package.schema.json
（视为数据），不引入 Pro 任何代码。feed.md 切分复用 end/stages/feed_format.py，
镜头→单元分组复用 end/seam_ledger.py 的封装分组；本模块只被 end/server.py 调用。
"""

import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from end.intake import _asset_kind
from end.locks import read_locks
from end.seam_ledger import (
    SCENE_RELATIONS,
    VIDEO_MODES,
    _board_rows,
    _parsed_unit_id,
    _shot_slices,
)
from end.stages.feed_format import _feed_units, _format_clock, _unit_declared_seconds

MEDIA_SCOPES = ("images-only", "with-clips", "full")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
PACKAGE_NAME = "feed-package.zip"


class FeedPackageError(ValueError):
    """结构校验失败：资产引用闭合 / seams 链 / shots.unitId 闭合。"""


# 封装单元内的中文字段头（万相公式）；值可同行或换行。
# 「画外音：」是台词段内的行，不是字段头，交给 _spoken_lines 分流。
_UNIT_FIELD = re.compile(
    r"^(资产|总体描述|参考素材引用|分镜|台词|钩子|音效\s*/\s*BGM|风格\s*/\s*情绪|负向清单|duration)\s*[:：]\s*(.*)$"
)
_SCENE_ID = re.compile(r"SC\d+")
_SCENE_SPAN = re.compile(r"[（(]\s*(\d+(?:\.\d+)?)s\s*[-–—~]\s*(\d+(?:\.\d+)?)s\s*[）)]")
_SAYS = re.compile(r"^(.+?)说[道]?\s*[:：]\s*(.+)$")
_VO_LINE = re.compile(r"^画外音(?:说[道]?)?\s*[:：]\s*(.+)$")
_ASPECT = re.compile(r"^\d+:\d+$")
# 资产/镜头 id 会拼进媒体路径与 zip 条目名，只允许字母数字下划线连字符（含中文），防路径穿越。
_SAFE_ID = re.compile(r"^[\w\-]+$")


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise FeedPackageError("读不了 %s：%s" % (path.name, error))


def _unit_sections(block):
    """一个封装单元块 → {字段名: 文本}。字段名归一（去掉 / 两侧空格）。"""
    sections = {}
    current = None
    buf = []
    for line in str(block or "").splitlines():
        match = _UNIT_FIELD.match(line.strip())
        if match:
            if current:
                sections[current] = "\n".join(buf).strip()
            current = re.sub(r"\s*/\s*", "/", match.group(1))
            buf = [match.group(2)] if match.group(2).strip() else []
        elif current:
            buf.append(line)
    if current:
        sections[current] = "\n".join(buf).strip()
    return sections


def _unquote(text):
    return str(text or "").strip().strip("「」\"“”'").strip()


def _spoken_lines(sections):
    """台词段 → (台词行, 画外音行)，按 feed.md 原顺序，去掉「X说：」包装。"""
    dialogue, narration = [], []
    for line in str(sections.get("台词") or "").splitlines():
        line = line.strip()
        if not line or line in ("无", "无台词"):
            continue
        vo = _VO_LINE.match(line)
        if vo:
            narration.append(_unquote(vo.group(1)))
            continue
        says = _SAYS.match(line)
        dialogue.append(_unquote(says.group(2)) if says else line)
    return dialogue, narration


def _script_scenes(script):
    """剧本 markdown → [{id, heading, text}]，场景头形如 ## EP001-SC01｜…。"""
    scenes = []
    current = None
    buf = []
    for line in str(script or "").splitlines():
        if line.startswith("## ") and _SCENE_ID.search(line):
            if current:
                current["text"] = "\n".join(buf).strip()
            heading = line[3:].strip()
            current = {"id": _SCENE_ID.search(heading).group(0), "heading": heading}
            scenes.append(current)
            buf = []
        elif line.startswith("## "):
            if current:
                current["text"] = "\n".join(buf).strip()
            current = None
            buf = []
        elif current:
            buf.append(line)
    if current:
        current["text"] = "\n".join(buf).strip()
    return scenes


def _scene_span(scene):
    match = _SCENE_SPAN.search(scene["heading"])
    if not match:
        return None
    return float(match.group(1)), float(match.group(2))


def _main_scene(scenes, start, end, index):
    """主场景 = 时间覆盖最多的场景（并列取靠前）；无时间码时按顺序兜底。"""
    if not scenes:
        return ""
    best, best_overlap = None, 0.0
    for scene in scenes:
        span = _scene_span(scene)
        if not span:
            continue
        overlap = max(0.0, min(end, span[1]) - max(start, span[0]))
        if overlap > best_overlap:
            best, best_overlap = scene, overlap
    if best is None:
        best = scenes[min(index - 1, len(scenes) - 1)]
    return best["id"]


def _asset_media(folder, asset_id):
    for suffix in IMAGE_SUFFIXES:
        path = folder / "outputs" / "images" / (asset_id + suffix)
        if path.is_file():
            return path, "media/assets/%s%s" % (asset_id, suffix)
    return None, None


def _unit_clip(folder, index, spec_shots):
    # 出片命名：clips/<step_id>.mp4，单元 step_id 取同序号分镜 id（render_loop
    # output_paths / workflow_from_spec 的 template 命名）；也认 U<index>.mp4。
    names = ["U%d.mp4" % index]
    if index <= len(spec_shots):
        names.append("%s.mp4" % spec_shots[index - 1].get("id"))
    for name in names:
        path = folder / "outputs" / "clips" / name
        if path.is_file():
            return path
    return None


def _shot_unit_slices(spec, units):
    """镜头按封装分组落进单元；分组对不上时按声明时长顺序填装。"""
    slices = _shot_slices(_board_rows(spec), len(units))
    if any(slices):
        return slices
    shots = [item for item in spec.get("shots") or [] if isinstance(item, dict)]
    slices = [[] for _ in units]
    cursor = 0
    for index, unit in enumerate(units):
        remaining = unit["duration"]
        while cursor < len(shots):
            try:
                seconds = float(shots[cursor].get("duration"))
            except (TypeError, ValueError):
                seconds = 0.0
            if slices[index] and seconds > remaining + 0.05:
                break
            slices[index].append(shots[cursor])
            remaining -= seconds
            cursor += 1
            if remaining <= 0.05:
                break
    for shot in shots[cursor:]:
        slices[-1].append(shot)
    return slices


def _seams(folder, units):
    ledger = _read_json(folder / "_内部_" / "分镜衔接.json")
    entries = ((ledger or {}).get("seam_ledger") or {}).get("entries") or []

    def unit_of(value):
        parsed = _parsed_unit_id(value)
        if parsed is None:
            raise FeedPackageError("分镜衔接 id 对不上封装单元：%s" % value)
        return "U%d" % parsed[1]

    by_unit = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        uid = unit_of(entry.get("shot_id"))
        if uid in by_unit:
            raise FeedPackageError("单元 %s 有多条分镜衔接" % uid)
        mode = str(entry.get("video_mode") or "reference")
        source = str(entry.get("first_frame_source") or "none")
        relation = str(entry.get("scene_relation") or "opening")
        if mode not in VIDEO_MODES or source not in ("none", "previous_tail") or relation not in SCENE_RELATIONS:
            raise FeedPackageError("单元 %s 的分镜衔接字段不合法" % uid)
        prev = str(entry.get("prev_id") or "")
        by_unit[uid] = {
            "from": unit_of(prev) if prev else "",
            "to": uid,
            "videoMode": mode,
            "firstFrameSource": source,
            "endImage": str(entry.get("end_image") or ""),
            "sceneRelation": relation,
            "actionContinuous": bool(entry.get("action_continuous")),
            "plotContinuous": bool(entry.get("plot_continuous")),
            "transition": str(entry.get("transition") or ""),
        }
    seams = []
    previous = ""
    for unit in units:
        seam = by_unit.get(unit["id"])
        if seam is None:
            raise FeedPackageError("单元 %s 缺少分镜衔接" % unit["id"])
        if seam["from"] != previous:
            raise FeedPackageError("seams 不构成链：%s 的 from 应为 %r" % (unit["id"], previous))
        seams.append(seam)
        previous = unit["id"]
    return seams


def _validate(manifest):
    assets = {item["id"] for item in manifest["assets"]}
    shots = {item["id"]: item for item in manifest["shots"]}
    units = {item["id"]: item for item in manifest["units"]}
    for asset in manifest["assets"]:
        if asset["depends_on"] and asset["depends_on"] not in assets:
            raise FeedPackageError("资产 %s 的 depends_on 不存在：%s" % (asset["id"], asset["depends_on"]))
    for shot in manifest["shots"]:
        if shot["unitId"] not in units:
            raise FeedPackageError("镜头 %s 的 unitId 不存在：%s" % (shot["id"], shot["unitId"]))
        for name in shot["images"]:
            if name not in assets:
                raise FeedPackageError("镜头 %s 引用了不存在的资产：%s" % (shot["id"], name))
    for unit in manifest["units"]:
        for name in unit["assetIds"]:
            if name not in assets:
                raise FeedPackageError("单元 %s 引用了不存在的资产：%s" % (unit["id"], name))
        for sid in unit["shotIds"]:
            if sid not in shots or shots[sid]["unitId"] != unit["id"]:
                raise FeedPackageError("单元 %s 的 shotIds 对不上镜头：%s" % (unit["id"], sid))
    for index, seam in enumerate(manifest["seams"]):
        expected_from = manifest["units"][index - 1]["id"] if index else ""
        if seam["to"] != manifest["units"][index]["id"] or seam["from"] != expected_from:
            raise FeedPackageError("seams 不构成链（第 %d 条）" % (index + 1))


def build_feed_package(project_dir, media_scope="images-only"):
    """组装 manifest + 可选媒体，写出项目目录下 feed-package.zip，返回 zip 路径。"""
    folder = Path(project_dir)
    if media_scope not in MEDIA_SCOPES:
        raise FeedPackageError("媒体范围不对：%s" % media_scope)
    spec_path = folder / "spec.json"
    feed_path = folder / "_内部_" / "feed.md"
    if not spec_path.is_file():
        raise FeedPackageError("缺少 spec.json")
    if not feed_path.is_file():
        raise FeedPackageError("投喂稿还没完成（缺少 feed.md）")
    spec = _read_json(spec_path)
    feed = feed_path.read_text(encoding="utf-8")
    blocks = _feed_units(feed)
    if not blocks:
        raise FeedPackageError("feed.md 没有封装单元")
    locks = read_locks(folder)
    aspect = str(locks.get("aspect") or "")
    if not _ASPECT.match(aspect):
        raise FeedPackageError("locks 缺少合法画幅：%r" % aspect)

    scenes = _script_scenes(spec.get("script"))
    spec_shots = [item for item in spec.get("shots") or [] if isinstance(item, dict)]
    for item in list(spec.get("assets") or []) + spec_shots:
        if isinstance(item, dict) and item.get("id") and not _SAFE_ID.match(str(item["id"])):
            raise FeedPackageError("资产/镜头 id 含非法字符：%r" % item["id"])
    assets = []
    media = []
    for item in spec.get("assets") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        asset_id = str(item["id"])
        path, arcname = _asset_media(folder, asset_id)
        if path:
            media.append((path, arcname))
        assets.append({
            "id": asset_id,
            "title": str(item.get("title") or ""),
            "kind": _asset_kind(item.get("subject_kind")) or "other",
            "prompt": str(item.get("prompt") or ""),
            "subject": str(item.get("subject") or ""),
            "view": str(item.get("view") or ""),
            "references": [str(name) for name in item.get("references") or []],
            "depends_on": str(item.get("depends_on") or ""),
            "media": {"file": arcname} if path else None,
        })

    units = []
    for index, block in enumerate(blocks, 1):
        sections = _unit_sections(block)
        declared = _unit_declared_seconds(block)
        asset_ids = [name for name in re.split(r"[、,，\s]+", sections.get("资产") or "") if name]
        dialogue, narration = _spoken_lines(sections)
        style = re.sub(r"^画面风格\s*[:：]\s*", "", sections.get("风格/情绪") or "")
        units.append({
            "id": "U%d" % index,
            "index": index,
            "duration": float(declared) if declared else 0.0,
            "summary": sections.get("总体描述") or "",
            "style": style,
            "negative": sections.get("负向清单") or "",
            "sfx": sections.get("音效/BGM") or "",
            "hook": sections.get("钩子") or "",
            "dialogue": dialogue,
            "narration": narration,
            "assetIds": asset_ids,
            "shotIds": [],
            "sceneId": "",
            "media": None,
            "status": "pending",
        })
    slices = _shot_unit_slices(spec, units)
    shots = []
    cursor = 0.0
    for index, unit in enumerate(units):
        covered = slices[index] if index < len(slices) else []
        if not unit["duration"]:
            unit["duration"] = sum(float(item.get("duration") or 0) for item in covered)
        if unit["duration"] <= 0:
            raise FeedPackageError("单元 %s 没有时长" % unit["id"])
        local = 0.0
        for item in covered:
            try:
                seconds = float(item.get("duration"))
            except (TypeError, ValueError):
                raise FeedPackageError("镜头 %s 时长不合法" % item.get("id"))
            if seconds <= 0:
                raise FeedPackageError("镜头 %s 时长不合法" % item.get("id"))
            shots.append({
                "id": str(item.get("id")),
                "unitId": unit["id"],
                "timecode": "%s-%s" % (_format_clock(local), _format_clock(local + seconds)),
                "duration": seconds,
                "prompt": str(item.get("prompt") or ""),
                "images": [str(name) for name in item.get("images") or []],
                "dialogue": str(item.get("dialogue") or ""),
                "narration": str(item.get("narration") or ""),
            })
            unit["shotIds"].append(str(item.get("id")))
            local += seconds
        unit["sceneId"] = _main_scene(scenes, cursor, cursor + unit["duration"], index + 1)
        cursor += unit["duration"]
        if media_scope in ("with-clips", "full"):
            clip = _unit_clip(folder, index + 1, spec_shots)
            if clip:
                arcname = "media/units/%s.mp4" % unit["id"]
                unit["media"] = {"file": arcname}
                unit["status"] = "done"
                media.append((clip, arcname))

    manifest = {
        "schema": "aivideo-feed-package",
        "version": 1,
        "project": {
            "id": folder.name,
            "title": str(spec.get("title") or ""),
            "exportedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "locks": {
            "aspect": aspect,
            "style": str(locks.get("style") or locks.get("style_look") or ""),
            "track": str(locks.get("track") or ""),
            "readonly": True,
        },
        "script": {"scenes": scenes},
        "assets": assets,
        "shots": shots,
        "units": units,
        "seams": _seams(folder, units),
        "outputs": {"final": None, "subtitles": None},
    }
    if media_scope == "full":
        final = folder / "outputs" / "joined.mp4"
        if final.is_file():
            manifest["outputs"]["final"] = {"file": "media/final.mp4"}
            media.append((final, "media/final.mp4"))
        subtitles = folder / "outputs" / "字幕.ass"
        if subtitles.is_file():
            manifest["outputs"]["subtitles"] = {"file": "media/subtitles.ass"}
            media.append((subtitles, "media/subtitles.ass"))
    _validate(manifest)

    dest = folder / PACKAGE_NAME
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for path, arcname in media:
            bundle.write(path, arcname)
    return dest
