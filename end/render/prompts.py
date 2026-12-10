"""提示词构造（AR-04 R2，自 end/render_loop.py 纯移动）。

image_prompt / delivery_prompt、对白归属、H3 媒体角色与 Wan 负向清单。
无状态纯工艺；状态与尾帧承接仍留在 end/render_loop.py。旧模块保留
re-export 门面，tests 的 patch("end.render_loop.X") 目标不变。
"""

import base64
import math
import re
import struct
import subprocess
from pathlib import Path

from extensibility import is_script_field, is_structural_speaker
from end.soundtrack import soundtrack_enabled
from end.render.ffmpeg import _ffmpeg_bin
# 路线包判据的单源读者是根级 locks.py（它自己读 pack_resolver）。本文件不再自己猜模型名。
from end.locks import (
    ROUTE_FAMILY_MINIMAX,
    route_caps,
    route_continuity,
    route_model_family,
    route_pack_hits,
    route_pack_id,
    ref_image_limit,
)

ASPECT_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")

FACE_LOCK = "参考图是同一身份的定妆，必须锁定同一张脸和外形，不要换脸。\n"

# 厂商参考图天花板，取自当前路线包的 ``limits.ref.image``（wan3-30 = 9）。这是**厂商上限**，
# 不是现网有效值：素材链路还压在 8 张，有效值走 effective_ref_image_cap()（下面）。
# 名字保留是给 end/render_loop.py、end/shot_contract.py 这些旧 import 面的；包表读不到时
# ref_image_limit() 返回根 locks.py 的显式 fallback 9，与迁移前一字不差。
H3_MAX_REFERENCE_IMAGES = ref_image_limit() or 9


def effective_ref_image_cap(pack_id=None):
    """这条路线**生效**的参考图张数 = ``min(厂商天花板, 本路线交付配额)``。

    S4 之前这里是 `min(天花板, MAX_SHOT_REFERENCES=8)`——那个 8 是素材链路的硬编码常数，
    与路线无关，于是 happywan-45 明明登记了 20 个交付位也只能挂 8 张。
    现在配额从包读（`ui.ref_slots.image`）：

    * wan3-30 = min(9, 8) = **8** → 老路线行为一字不变（这是刻意的等价）；
    * happywan-45 = min(50, 20) = **20** → 20 是交付能力、50 是厂商天花板，各归各位；
    * 包表读不到 → `reference_quota` 落 `MAX_MATERIALS` 常数并 warning 恰好一次。

    为什么还留着 min：配额是"我们真能交付几张"，天花板是"厂商最多收几张"，
    两个都满足才发得出去。日后把配额提到 50，这一格自然变 50，不用再改代码。
    """
    ceiling = int(ref_image_limit(pack_id) or 0)
    if not ceiling:
        raise ValueError(
            "路线包 %r 没登记 limits.ref.image：参考图上限没有可信来源，先补包数据"
            % (pack_id or route_pack_id() or "<默认包>")
        )
    from end.seam_ledger import reference_quota      # 同层；延迟 import 避开模块级环

    quota = int(reference_quota(pack_id, "image") or 0)
    return min(ceiling, quota) if quota > 0 else ceiling


CONTINUITY_KEYS = ("extend", "reference_video", "first_frame")


def data_url(path):
    file_path = Path(path)
    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(file_path.suffix.lower(), "image/png")
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return "data:%s;base64,%s" % (mime, encoded)


def compact_data_url(path):
    """JPEG at the video frame size. Full PNGs time out while uploading to CR."""
    ffmpeg = _ffmpeg_bin()
    source = Path(path)
    if ffmpeg and source.is_file():
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-vf",
                "scale=768:1344:force_original_aspect_ratio=decrease",
                "-q:v",
                "4",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if proc.returncode == 0 and proc.stdout:
            encoded = base64.b64encode(proc.stdout).decode("ascii")
            return "data:image/jpeg;base64," + encoded
    return data_url(source)


# 资产骨架的结构元数据（图号标题/种类/格位/场景名称/整板固定/格数）是程序锁定项，
# 不是画面内容。喂给生图模型会被画成标签框/编号/图注（如「图6·…母版」「Asset Grid 06」），
# 再被视频模型抄进成片帧。生图前剥掉这些行，只留视觉描述（整板：/格N：）。
_ASSET_META_LINE = re.compile(
    r"(?m)^(?:#{1,6}\s*图\s*\d+[^\n]*|种类\s*[:：][^\n]*|格位\s*[:：][^\n]*"
    r"|场景名称\s*[:：][^\n]*|整板固定[^\n]*|全图共\s*\d+\s*格[^\n]*)$"
)
ASSET_NO_TEXT = (
    "画面只呈现角色/道具/场景本身，不要画任何标题、编号框、标签、图注、文字、印章、边框或水印。"
)


def _strip_asset_labels(prompt):
    """剥掉会被画成标签框的结构元数据，但保留构图语义（网格/空场景）为自然指令。

    图号标题/种类：/格位：/场景名称：/整板固定 这些「表单行」会被生图模型画成
    标签框（图6·…母版 / Asset Grid 06），再被视频模型抄进帧——剥掉。
    但「场景母版=无人空场景」「九宫格/四格=网格构图」是有用的生图指导，
    转成自然语言指令保留，避免伤生图效果。
    """
    text = str(prompt or "")
    instructions = []
    count = re.search(r"全图共\s*(\d+)\s*格", text)
    grid = re.search(r"格位\s*[:：]\s*([^\n]+)", text)
    kind = re.search(r"种类\s*[:：]\s*([^\n]+)", text)
    if count:
        n = int(count.group(1))
        layout = {9: "3×3 九宫格", 4: "2×2 四格"}.get(n, "%d 格" % n)
        instructions.append("画成%s，共 %d 格，每格内容见下方描述。" % (layout, n))
    elif grid and "四格" in grid.group(1):
        instructions.append("画成 2×2 四格，每格内容见下方描述。")
    if kind and "母版" in kind.group(1):
        instructions.append("无人空场景，只呈现环境本身，不要出现人物。")
    cleaned = _ASSET_META_LINE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if instructions:
        cleaned = "\n".join(instructions) + "\n" + cleaned
    return cleaned


def image_prompt(asset, reference=False, template=None):
    from end.ai_client import template_render

    prompt = (asset.get("prompt") or "").strip()
    stripped = _strip_asset_labels(prompt)
    if stripped != prompt:
        # 含结构标签：剥掉并明禁渲染文字，避免母版标注被画进图再抄进视频。
        prompt = (stripped + "\n" + ASSET_NO_TEXT).strip()
    suffix = template_render(template)["image"]
    if suffix and suffix not in prompt:
        prompt = prompt + "\n" + suffix
    if reference:
        prompt = FACE_LOCK + prompt
    return prompt


_DIALOGUE_MARK = re.compile(
    r"==\s*([^：:\n＝]{1,16}?)(?:（[^）]{0,24}）)?[：:]\s*([^＝\n]+?)\s*=="
)


def spoken_lines(script):
    lines = []
    for match in _DIALOGUE_MARK.finditer(script or ""):
        speaker = match.group(1).strip()
        line = match.group(2).strip()
        if is_script_field(speaker):
            continue                      # 字段名不是说话人（注册表 L1 单一真源）
        if is_structural_speaker(speaker):
            continue                      # 同上：钩子不是角色，不许从剧本侧混进台词
        if "岁" in line or len(line) > 40:
            continue
        lines.append({"speaker": speaker, "line": line})
    return lines


def _norm_line(text):
    return re.sub(r"[。！？!?…\s]+$", "", (text or "").strip())


def _contains_line(blob, line):
    text = blob or ""
    if line and line in text:
        return True
    bare = _norm_line(line)
    if bare and len(bare) >= 4 and bare in text:
        return True
    for quote in re.findall(r"[「“\"]([^」”\"]{1,40})[」”\"]", text):
        if bare and _norm_line(quote) == bare:
            return True
    return False


def _numbered_blocks(text):
    blocks = []
    current = []
    for line in (text or "").splitlines():
        if re.match(r"\d+\.\s", line):
            if current:
                blocks.append("\n".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _explicit_lines(text):
    items = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        match = re.match(r"^([^：:]{1,16})(?:（[^）]{0,24}）)?[：:](.+)$", raw)
        if match:
            speaker = match.group(1).strip()
            if is_structural_speaker(speaker):
                # 钩子行不是台词：不进 spoken，渲染层就不会让它"在画内开口"。
                # 想让这句话出声，得写成「<角色名>：<台词原文>」——对白栏有保全门保护它。
                continue
            items.append({"speaker": speaker, "line": match.group(2).strip()})
        else:
            items.append({"speaker": "角色", "line": raw})
    return items


def assign_dialogues(spec, shots):
    """Pair each shot with the spoken lines the script already wrote."""
    lines = spoken_lines((spec or {}).get("script") or "")
    blocks = _numbered_blocks((spec or {}).get("storyboard") or "")
    beats = _numbered_blocks((spec or {}).get("script") or "")
    used = set()
    assigned = [[] for _ in shots]
    for index, shot in enumerate(shots):
        explicit = _explicit_lines(shot.get("dialogue") or "")
        if explicit:
            assigned[index] = explicit
            for item in explicit:
                used.add(item["line"])
            continue
        blob = shot.get("prompt") or ""
        if index < len(blocks):
            blob += "\n" + blocks[index]
        found = [item for item in lines if item["line"] not in used and _contains_line(blob, item["line"])]
        assigned[index] = found
        for item in found:
            used.add(item["line"])
    for beat_index, beat in enumerate(beats):
        if beat_index >= len(assigned):
            break
        extra = [item for item in lines if item["line"] not in used and _contains_line(beat, item["line"])]
        assigned[beat_index].extend(extra)
        for item in extra:
            used.add(item["line"])
    order = {item["line"]: index for index, item in enumerate(lines)}
    for group in assigned:
        group.sort(key=lambda item: order.get(item["line"], 10**6))
    return assigned


VIDEO_MODES = ("text", "first_frame", "first_last_frame", "reference")
VIDEO_MODEL = "MiniMax/MiniMax-H3"
VIDEO_MODE_MODELS = {mode: VIDEO_MODEL for mode in VIDEO_MODES}
FRAME_OPENING = "从这张首帧的可见内容开始，主体、材质和构图保持一致，只做本镜写的光影和轻微运镜。"
# 衔接策略 extend：prompt 前置的延长意图句（docs/continuity-policy.md 决策树分支 2）。
EXTEND_INTENT = "承接上一段尾帧向后延长，保持角色与音色连贯："
# Official Wan 3.0 负向清单. The three phrases are written once.
# Spoken lines stay; this lock does not drop dialogue.
NO_ONSCREEN_CAPTION = "负向清单：不要字幕，不要水印，不要复杂文字。"
WAN_REFERENCE_SHEET_GUIDE = (
    "参考图只用于人物外形、道具与场景的空间、光影和陈设。"
    "若参考图是母版、九宫格或故事板，使用故事板作为分镜指导，禁止将故事板作为单张图像生成视频，"
    "不要把图上的标题、印章、边框、图注或任何可读文字生成进画面。"
)
# Six-section H3 copy is English. This sentence stays as an extra reminder.
# Wan submits still get the official Chinese 负向清单 after it.
H3_NO_ONSCREEN_CAPTION = (
    "The frame shows the scene and the performers. "
    "No readable on-screen subtitles, captions, or overlaid dialogue text. "
    "Spoken lines are audio only and must not be painted into the frame "
    "as Chinese caption glyphs, bottom white text, or any other burned-in dialogue."
)
_SPOKEN_D_TAG = re.compile(r"(?is)<d\b[^>]*>(.*?)</d>")
_CHINESE_LANG_TAG = re.compile(r"\[Chinese\][ \t]*")
_MINIMAX_MODEL_NAMES = frozenset(("minimax-h3", "MiniMax/MiniMax-H3"))
# WS1：这条 frozenset 只剩**协议层**用途（提交体里的厂商模型名字面集合、旧 import 门面）。
# 路由判定一律走路线包：continuity_caps / _clearly_minimax_h3_only 现在读的是包的
# protocol.model 与 caps.shell，不再拿名字猜路线（tests/test_p1_wiring.py 的判据普查计数已降）。


def image_size(path):
    """Width and height from a PNG or JPEG. Unreadable files return None."""
    if not path:
        return None
    try:
        with Path(path).open("rb") as handle:
            header = handle.read(32)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24 and header[12:16] == b"IHDR":
                width, height = struct.unpack(">II", header[16:24])
                if width and height:
                    return width, height
            if header[:2] == b"\xff\xd8":
                found = _jpeg_size(header + handle.read())
                if found:
                    return found
    except OSError:
        return None
    return None


def _jpeg_size(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    index = 2
    while index + 1 < len(data):
        if data[index] != 0xFF:
            return None
        marker = data[index + 1]
        index += 2
        while marker == 0xFF and index < len(data):
            marker = data[index]
            index += 1
        if marker in (0xD8, 0xD9):
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            return None
        length = struct.unpack(">H", data[index : index + 2])[0]
        if length < 2 or index + length > len(data):
            return None
        if marker in sof and length >= 7:
            height, width = struct.unpack(">HH", data[index + 3 : index + 7])
            if width and height:
                return width, height
        index += length
    return None


def nearest_aspect_ratio(width, height):
    """Legal H3 ratio closest to width/height. 2160×2880 is 3:4."""
    if not width or not height:
        return "9:16"
    ratio = float(width) / float(height)
    best = "9:16"
    best_gap = None
    for label in ASPECT_RATIOS:
        wide, tall = label.split(":")
        target = float(wide) / float(tall)
        gap = abs(math.log(ratio) - math.log(target))
        if best_gap is None or gap < best_gap:
            best = label
            best_gap = gap
    return best


def aspect_for_image(path):
    size = image_size(path)
    if not size:
        return "9:16"
    return nearest_aspect_ratio(size[0], size[1])


def choose_video_mode(shot, user_image_ids=(), continues=False):
    """Return the mode End will submit.

    A written video_mode is the mode. A previous clip does not choose it.
    Shots the seam stage never wrote still pick a mode from their own stills:
    one replaced still is a first frame, a still plus end_image is both
    frames, other stills are reference, and a pictureless shot is text.
    An extracted tail id such as ``S03_tail`` is the finished clip's last
    frame, so it does not select ``first_last_frame``.
    ``continues`` is ignored so a finished neighbour cannot change the mode.
    """
    del continues
    explicit = str((shot or {}).get("video_mode") or "").strip()
    if explicit:
        if explicit not in VIDEO_MODES:
            raise RuntimeError("未知的 video_mode：%s" % explicit)
        return explicit
    source = str((shot or {}).get("first_frame_source") or "").strip()
    if source and source != "none":
        raise RuntimeError("镜头 %s 写了首帧来源，但没有 video_mode" % ((shot or {}).get("id") or ""))
    images = list((shot or {}).get("images") or [])
    end_image = str((shot or {}).get("end_image") or "").strip()
    # A finished clip's extracted tail lives on end_image. It is not a
    # designed end frame, so it must not flip this shot to first_last_frame.
    # 尾帧承接簇留在 render_loop（R5）；经旧模块命名空间解析，避免环。
    from end import render_loop
    if render_loop.is_extracted_tail_id(end_image):
        end_image = ""
    user_ids = {str(item) for item in user_image_ids}
    if len(images) == 1 and images[0] in user_ids and not end_image:
        return "first_frame"
    if images and end_image:
        return "first_last_frame"
    if images:
        return "reference"
    return "text"


def choose_continuity(duration, prev_exists, temporal, consistency, caps):
    """衔接策略决策树（docs/continuity-policy.md，硬约束）。纯函数，按序命中即停。

    返回 ``{"strategy", "tail_seconds"}``：
    1. 无上一成片 → images-only；
    2. temporal 且路由支持 extend 且 D<30 → extend，尾段 min(15, 30-D)；
    3. temporal 且（不支持 extend 或 D>=30）→ first_frame；
    4. 非 temporal 且需一致且支持 reference_video 且 D<=15 → reference_video，尾 15s；
    5. 其余 → images-only。
    ``caps`` 为 ``{extend, reference_video, first_frame}``（dict/TypedDict 均可）。
    """
    caps = caps or {}
    extend = bool(caps.get("extend"))
    reference_video = bool(caps.get("reference_video"))
    try:
        seconds = float(duration)
    except (TypeError, ValueError):
        seconds = 0.0
    if not prev_exists:
        return {"strategy": "images-only", "tail_seconds": 0}
    if temporal and extend and seconds < 30:
        return {"strategy": "extend", "tail_seconds": min(15, 30 - seconds)}
    if temporal and (not extend or seconds >= 30):
        return {"strategy": "first_frame", "tail_seconds": 0}
    if (not temporal) and consistency and reference_video and seconds <= 15:
        return {"strategy": "reference_video", "tail_seconds": 15}
    return {"strategy": "images-only", "tail_seconds": 0}


def _submit_route(mode=None):
    """提交档 ``mode`` 在 video_catalog 里的路由 → ``(platform, token, model_id)``。

    只用来**认路线包**（认完就用包的 protocol/caps，不再按模型名猜）。目录读不到返回 None；
    ``resolve_model_id`` 读不到时按旧行为把 token 当 id（token 已经参与匹配，不改变结果）。
    """
    try:
        from AI.qwen_api.video_catalog import describe_profile
    except Exception:
        return None
    try:
        _name, _params, route = describe_profile(mode)
    except Exception:
        return None
    route = route if isinstance(route, dict) else {}
    platform = str(route.get("platform") or "").strip()
    token = str(route.get("model") or "").strip()
    try:
        from AI.qwen_api.video_catalog import resolve_model_id
        model_id = str(resolve_model_id(token) or "").strip()
    except Exception:
        model_id = token
    return platform, token, model_id


def _route_pack_ids(route):
    """路由命中的路线包（数据对数据：包 ``protocol.platform`` / ``protocol.model``）。"""
    if not route:
        return ()
    platform, token, model_id = route
    return route_pack_hits(platform, token) or route_pack_hits(platform, model_id)


def _continuity_shape(pack_id=None):
    """路线包 ``caps.continuity`` → 现网那副三键布尔形状。

    ``extend`` 在包里是三态串（``none`` | ``tail_hint`` | ``protocol_extend``），决策树只问
    「能不能延长」，所以归一成 ``bool(!= "none")``。``first_frame`` 原样取包值。

    ``reference_video`` 这一位**本轮不接包值**：minih3-15 与 seedance-prompts 写 false，而现网
    所有提交路径一直是 true，同一份 minih3-15 里 ``limits.ref.video`` 又是 1 —— 包数据与现网、
    包数据自身两头矛盾（已报 lead 裁定）。WS1 是判据迁移不是改语义，所以这里保持现网恒 true；
    裁定之后把该行换成 ``bool(raw.get("reference_video"))`` 即可（tests/test_continuity_policy.py
    的 MINIMAX 断言与 tests/fixtures/p2_baseline.json 的 continuity 节同时要跟着改）。
    """
    raw = route_continuity(pack_id)
    extend = str(raw.get("extend") or "none").strip().lower()
    return {
        "extend": extend != "none",
        "reference_video": True,
        "first_frame": bool(raw.get("first_frame", True)),
    }


# ------------------------------------------------------------------ 尾帧来源（caps.tail_source）
# 路线包里 ``caps.tail_source`` 是数据：``return_last_frame`` = 出镜那一发开了
# ``parameters.return_last_frame``，厂商在 ``output.last_frame_url`` 直接给一张 JPEG 尾帧；
# ``ffmpeg_extract``（其余包）= 没有这个位，本地从 mp4 抽帧。这里只**读**，不拿模型名猜。
TAIL_SOURCE_VENDOR = "return_last_frame"
TAIL_SOURCE_LOCAL = "ffmpeg_extract"
_TAIL_SOURCE_FALLBACK = TAIL_SOURCE_LOCAL
# 厂商尾帧的可用格式：首帧素材要的是**图**，不是视频。我们的尾帧素材位是 ``S03_tail.jpg``
# （``continuation_tail_name``），厂商那一发实测也是 jpg —— 但扩展名只作快速判断，
# 真正落盘前还要看文件头（见 ``end.render_loop._tail_frame_bytes``）。
FRAME_IMAGE_EXTS = ("jpg", "jpeg", "png", "webp")
FRAME_VIDEO_EXTS = ("mp4", "mov", "webm", "m4v")


def media_extension(url):
    """URL 路径上的小写扩展名。签名串（``?Expires=…&Signature=…``）先丢掉再取。"""
    text = str(url or "").strip()
    if not text:
        return ""
    path = re.split(r"[?#]", text, 1)[0]
    tail = path.rsplit("/", 1)[-1]
    return tail.rsplit(".", 1)[-1].lower() if "." in tail else ""


def is_frame_image_url(url):
    """能当首帧素材的 URL：图片扩展名，或没有扩展名（厂商签名串常这样）。"""
    ext = media_extension(url)
    return (not ext) or ext in FRAME_IMAGE_EXTS


def tail_source(locks=None, pack_id=None):
    """本路线声明的尾帧来源。包表读不到 / 没登记 → ``ffmpeg_extract``（现行为，不新增假设）。"""
    try:
        pid = str(pack_id or "").strip() or route_pack_id(locks=locks)
        caps = route_caps(pid) or {}
    except Exception:                                       # noqa: BLE001（读包不能炸提交）
        return _TAIL_SOURCE_FALLBACK
    value = str(caps.get("tail_source") or "").strip().lower()
    return value if value in (TAIL_SOURCE_VENDOR, TAIL_SOURCE_LOCAL) else _TAIL_SOURCE_FALLBACK


def continuity_caps(mode=None, pack_id=None):
    """衔接能力 caps：真源是路线包 ``caps.continuity``（WS1 判据迁移）。

    * 显式给 ``pack_id`` → 就用那条包。
    * 缺省按提交参数档 ``mode``（preview/generate）去 video_catalog 拿路由，再用路由的
      platform / model token 去包的 ``protocol.*`` 里认包（**不再 substring 猜模型名**）。
      一条路由可能同时命中两条包（platform 指一条、model 指另一条）→ 能力取交集：这就是
      「OmniRef 是本地 MiniMax 平台，无论模型 token 写什么都不能延长」的数据化版本。
    * 认不出包 / 目录读不到 → 落 ``pack_for_locks`` 的现行默认包（空锁值那条），与迁移前
      「目录不可读按出厂 wan3 路线处理（全 true）」一致。
    """
    if pack_id:
        return _continuity_shape(pack_id)
    shapes = [_continuity_shape(pid) for pid in _route_pack_ids(_submit_route(mode))]
    if not shapes:
        return _continuity_shape(None)
    return {key: all(shape[key] for shape in shapes) for key in CONTINUITY_KEYS}


def _with_extend_intent(text, continuity):
    """extend 策略把延长意图句前置到提示词最前；其余策略原样返回。"""
    body = str(text or "")
    if continuity == "extend" and EXTEND_INTENT not in body:
        return EXTEND_INTENT + "\n" + body
    return body


def _resolve_first_frame(shot, url_for, tail_url):
    """First frame from the written source. Reference stills are not sent along."""
    shot_id = (shot or {}).get("id") or ""
    source = str((shot or {}).get("first_frame_source") or "").strip()
    if source == "previous_tail":
        if not tail_url:
            raise RuntimeError("镜头 %s 的首帧要等上一段真实尾帧" % shot_id)
        return tail_url, None
    if source and source != "none":
        url, path = url_for(source)
        if not url:
            raise RuntimeError("镜头 %s 缺少首帧 %s" % (shot_id, source))
        return url, path
    images = list((shot or {}).get("images") or [])
    if not images:
        raise RuntimeError("首帧模式需要一张起始图")
    url, path = url_for(images[0])
    if not url:
        raise RuntimeError("镜头 %s 缺少参考图 %s" % (shot_id, images[0]))
    return url, path


def assemble_shot_media(shot, mode, url_for, tail_url=None, pack_id=None):
    """Roles and aspect for one H3 request. The previous clip's mp4 is never sent.

    Reference mode sends only this shot's stills. The previous clip's tail is
    a first_frame, and only when the seam ledger said previous_tail.
    """
    images = list((shot or {}).get("images") or [])
    shot_id = (shot or {}).get("id") or ""
    if mode == "text":
        return "", []
    if mode in ("first_frame", "first_last_frame"):
        start_url, start_path = _resolve_first_frame(shot, url_for, tail_url)
        media = [{"role": "first_frame", "url": start_url}]
        aspect = aspect_for_image(start_path) if start_path else ""
        if mode == "first_frame":
            return aspect, media
        end_id = str((shot or {}).get("end_image") or "").strip()
        if not end_id:
            raise RuntimeError("首尾帧模式需要结束帧")
        end_url, _end_path = url_for(end_id)
        if not end_url:
            raise RuntimeError("镜头 %s 缺少结束帧 %s" % (shot_id, end_id))
        media.append({"role": "last_frame", "url": end_url})
        return aspect, media
    if mode != "reference":
        raise RuntimeError("未知的 video_mode：%s" % mode)
    # 截断按**当前路线包的厂商天花板**（limits.ref.image，wan3-30 = 9）；素材链路的有效值
    # 是 8，走 effective_ref_image_cap()。包表读不到 → 落 H3_MAX_REFERENCE_IMAGES 常数（同为 9）。
    # 暗渠第四处（前三处：parse_route 反推、stage 装配、机检 caps）。
    # 旧写法 `ref_image_limit()` 不带身份 → 永远拿**默认包**（wan3-30）的厂商天花板 9，
    # 于是 happywan-45（limits.ref.image=50）在这里被按 9 截断：数字既不是这条路线的
    # 天花板，也不是现网有效值，是"另一条路线的天花板"冒充。
    # 这里用**本路线的厂商天花板**（`ref_image_limit(pack_id)`），不是
    # `effective_ref_image_cap`（= min(天花板, 素材链路 8)）。理由有实测：
    # 真实盘上 9 个项目的镜头挂着 9 张参考图，而 wan3-30 的天花板正好是 9 ——
    # 换成有效值会把它们静默压成 8，等于"修 bug 顺手丢素材"，与之前拒绝把
    # `--max-refs` 夹到 8 是同一条纪律。交付能力那道墙留在素材链路自己那一层
    # （`MAX_SHOT_REFERENCES` / `cap_reference_ids`），S4 改造时改那一处，不改这里。
    ceiling = int(ref_image_limit(pack_id) or 0)
    if not ceiling:
        # 认不出这条路线 / 包没登记这一格 → 报错，不拿某个常数冒充本路线上限。
        raise ValueError(
            "路线 %s 没有登记 limits.ref.image，不能确定提交时的参考图上限"
            % (pack_id or "(未选定)")
        )
    images = images[:ceiling]
    media = []
    for asset_id in images:
        url, _path = url_for(asset_id)
        if not url:
            raise RuntimeError("镜头 %s 缺少参考图 %s" % (shot_id, asset_id))
        media.append({"role": "reference_image", "url": url})
    if not media:
        raise RuntimeError("参考模式没有可用的参考图")
    return "", media


def _h3_shaped(text):
    """Packed unit body: both H3 section names are present."""
    raw = str(text or "")
    return "subject_definitions" in raw and "detailed_description" in raw


def _clearly_minimax_h3_only():
    """True when every current submit route lands on the MiniMax output shell.

    The official Chinese 负向清单 is required on Wan. An H3-shaped body may
    keep only the English reminder when every current submit route is MiniMax.
    A catalog that cannot be read is treated as Wan, which is the shipped route.

    WS1 判据迁移：路线身份来自路线包（路由的 model token → 包 ``protocol.model`` →
    ``caps.shell`` 族），不再拿模型名子串猜。认不出包 = 不是 MiniMax 路线 → 照旧出中文
    负向清单，与迁移前 ``all(is_minimax)`` 的保守方向一致。
    """
    families = []
    for mode in ("preview", "generate"):
        route = _submit_route(mode)
        if route is None:
            return False                        # 目录读不到：当作出厂 Wan 路线
        _platform, token, model_id = route
        families.append(route_model_family(token) or route_model_family(model_id))
    if not families:
        return False
    return all(family == ROUTE_FAMILY_MINIMAX for family in families)


def _unwrap_spoken_d_tags(text):
    """Keep spoken line text and drop ``<d>`` wrappers and ``[Chinese]`` markers.

    Wan 3.0 paints garbled on-screen captions when those tags are in the
    submit. The words inside the tag still drive spoken audio. ``[Chinese]``
    is a MiniMax H3 language marker and is not used by Wan.
    """
    body = _SPOKEN_D_TAG.sub(lambda match: match.group(1), str(text or ""))
    return _CHINESE_LANG_TAG.sub("", body)


_WAN_DIALOGUE_FIELD = re.compile(r"^对白（([^）]+)）：(.*)$")
_WAN_NAMED_FIELD = re.compile(r"^([^：]{1,30})：(.*)$")
_WAN_SAYS = re.compile(r"^(.+?)说[道]?：[「\"\u201c](.*?)[」\"\u201d]$")
_WAN_HAS_SPEECH = re.compile(
    r"台词：(?!无台词)|"
    r"\bsays(?:\s+at[^:]*)?[:：]?\s*\S|"
    r"说[道]?[：:「\"\u201c]"
)
_WAN_SLOT_LABELS = {
    "情绪": "mood",
    "风格/情绪": "mood",
    "风格情绪": "mood",
    "风格": "mood",
    "情节": "plot",
    "台词": "line_raw",
    "旁白": "vo",
}
_WAN_META_SPEAKERS = frozenset((
    "资产", "时长", "镜号", "画面", "景别", "运镜", "出场", "道具", "地点",
    "场景", "备注", "负向清单", "音效", "BGM", "对白",
    "总体描述", "参考素材引用", "分镜", "风格 / 情绪", "风格/情绪",
    "音效 / BGM", "音效/BGM",
))


def _reshape_wan_delivery(text):
    """Move leftover 情绪/情节/对白/「无」 into official Wan 3.0 slots.

    The content is kept. Mood goes to 风格/情绪, plot stays in the description,
    and spoken lines become ``角色说："原文"``. A bare 「无」 is not a line.
    """
    moods, plots, spoken = [], [], []
    kept = []
    saw_wu = False
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        fields = _wan_dump_fields(stripped)
        if fields is None:
            kept.append(raw)
            continue
        if stripped == "无":
            saw_wu = True
        for kind, speaker, value in fields:
            value = (value or "").strip()
            if kind == "mood" and value:
                moods.append(value)
            elif kind == "plot" and value:
                plots.append(value)
            elif kind == "vo":
                if value and value != "无":
                    spoken.append(("画外音", value))
            elif kind in ("line", "line_raw"):
                if not value or value in ("无", "无台词", "No dialogue.", "No dialogue"):
                    continue
                if kind == "line_raw":
                    spoken.extend(_wan_official_lines(value, speaker))
                else:
                    spoken.append((speaker, value))
    body = "\n".join(kept).strip()
    extras = []
    seen_plot = set()
    for plot in plots:
        if plot and plot not in body and plot not in seen_plot:
            extras.append("情节：%s" % plot)
            seen_plot.add(plot)
    seen_line = set()
    for speaker, line in spoken:
        line = (line or "").strip()
        if not line or line == "无":
            continue
        key = (speaker, line)
        if key in seen_line:
            continue
        seen_line.add(key)
        if speaker == "画外音":
            extras.append('台词：画外音："%s"' % line)
        elif speaker:
            extras.append('台词：%s说："%s"' % (speaker, line))
        else:
            extras.append('台词："%s"' % line)
    blob = body + "\n" + "\n".join(extras)
    has_line = any(
        (item[1] or "").strip() not in ("", "无", "无台词", "No dialogue.", "No dialogue")
        for item in spoken
    )
    if "台词：无台词" not in blob and not has_line and not _WAN_HAS_SPEECH.search(blob):
        if saw_wu or _h3_shaped(body):
            extras.append("台词：无台词")
    seen_mood = set()
    for mood in moods:
        if mood and mood not in seen_mood:
            extras.append("风格/情绪：%s" % mood)
            seen_mood.add(mood)
    if not extras:
        return body
    if not body:
        return "\n".join(extras)
    return body + "\n" + "\n".join(extras)


def _wan_dump_fields(line):
    """Parse a leftover packing dump line, or return None if it should stay."""
    if not line:
        return None
    if line == "无":
        return []
    from Agents.workers.feed.wan_format import is_wan_shell_line
    if is_wan_shell_line(line):
        return None
    if "：" not in line:
        return None
    fields = []
    for part in re.split(r"\s*/\s*", line):
        part = part.strip()
        if not part:
            continue
        parsed = _wan_dump_part(part)
        if parsed is None:
            return None
        fields.append(parsed)
    return fields or None


def _wan_dump_part(part):
    match = _WAN_DIALOGUE_FIELD.match(part)
    if match:
        return ("line", match.group(1).strip(), match.group(2).strip())
    match = _WAN_NAMED_FIELD.match(part)
    if not match:
        return None
    label, value = match.group(1).strip(), match.group(2).strip()
    if label in _WAN_SLOT_LABELS:
        return (_WAN_SLOT_LABELS[label], "", value)
    if label in _WAN_META_SPEAKERS:
        return None
    return ("line", label, value)


def _wan_official_lines(value, speaker=""):
    match = _WAN_SAYS.match(value)
    if match:
        return [(match.group(1).strip(), match.group(2).strip())]
    match = re.match(r"^画外音：[「\"\u201c](.*?)[」\"\u201d]$", value)
    if match:
        return [("画外音", match.group(1).strip())]
    if speaker:
        return [(speaker, value)]
    return [("", value)]


def _append_lock(body, lock):
    """Append ``lock`` once. An exact copy already in the text is left alone."""
    text = str(body or "").strip()
    if not lock or lock in text:
        return text
    if not text:
        return lock
    return text + "\n" + lock


def _with_reference_sheet_guide(text, shot=None):
    """Tell Wan not to treat 母版/九宫格/故事板 reference images as the frame."""
    if not (shot or {}).get("images"):
        return str(text or "").strip()
    body = str(text or "").strip()
    if WAN_REFERENCE_SHEET_GUIDE in body:
        return body
    suffix = []
    if body.endswith(NO_ONSCREEN_CAPTION):
        body = body[: -len(NO_ONSCREEN_CAPTION)].rstrip()
        suffix.append(NO_ONSCREEN_CAPTION)
    if body.endswith(H3_NO_ONSCREEN_CAPTION):
        body = body[: -len(H3_NO_ONSCREEN_CAPTION)].rstrip()
        suffix.insert(0, H3_NO_ONSCREEN_CAPTION)
    parts = [body, WAN_REFERENCE_SHEET_GUIDE] if body else [WAN_REFERENCE_SHEET_GUIDE]
    return "\n".join(parts + suffix)


def _with_caption_lock(text, shot=None):
    """Put caption locks at the end of a full H3 or Seedance unit.

    Wan-bound H3 bodies keep the English reminder, then the official Chinese
    负向清单 once. On Wan, ``<d>`` wrappers and ``[Chinese]`` markers are stripped,
    leftover 情绪/情节/对白 are placed in official slots, and the spoken line stays.
    A MiniMax-H3-only route keeps the official ``<d>`` tags.
    """
    body = str(text or "").strip()
    h3 = _h3_shaped(body)
    need_chinese = (not h3) or not _clearly_minimax_h3_only()
    if not _clearly_minimax_h3_only():
        body = _unwrap_spoken_d_tags(body)
        body = _reshape_wan_delivery(body)
        body = _with_reference_sheet_guide(body, shot)
    if h3 and H3_NO_ONSCREEN_CAPTION not in body:
        if need_chinese and body.endswith(NO_ONSCREEN_CAPTION):
            head = body[: -len(NO_ONSCREEN_CAPTION)].rstrip()
            english = H3_NO_ONSCREEN_CAPTION
            if head:
                body = head + "\n" + english + "\n" + NO_ONSCREEN_CAPTION
            else:
                body = english + "\n" + NO_ONSCREEN_CAPTION
        else:
            body = _append_lock(body, H3_NO_ONSCREEN_CAPTION)
    if need_chinese:
        body = _append_lock(body, NO_ONSCREEN_CAPTION)
    return body


def delivery_prompt(shot, spoken, index, has_tail, mode="reference", soundtrack="off", template=None, continuity=""):
    """Prompt sent with the clip. Vehicle lines come only from the active template's skills.

    Music or narration is mixed after the join, so those shots keep only room tone.
    A full H3 or Seedance unit is sent as written, except a Wan submit unwraps
    ``<d>`` and ``[Chinese]``, keeps the spoken line, and places leftover 情绪/情节/对白
    in official slots. Reference images get a 母版/故事板 guidance line. The official
    Chinese 负向清单 is last, once. Burned 字幕.ass is a later ffmpeg step and still
    reads only shot dialogue and narration. ``continuity="extend"`` prepends the
    延长意图句 (EXTEND_INTENT) so the clip extends the previous tail.
    """
    from end.ai_client import template_render
    from end.prompt_gate import is_full_delivery

    base = (shot.get("prompt") or "").strip()
    wan = not _clearly_minimax_h3_only()
    had_dialogue = "<d>" in base
    if wan:
        base = _unwrap_spoken_d_tags(base)
    if is_full_delivery(base):
        return _with_extend_intent(_with_caption_lock(base, shot), continuity)
    render = template_render(template)
    if mode in ("first_frame", "first_last_frame"):
        parts = [base, FRAME_OPENING]
    else:
        parts = [base]
        if render["video_lock"]:
            parts.append(render["video_lock"])
        if index > 0 and render["video_next"]:
            parts.append(render["video_next"])
        if has_tail and render["video_tail"]:
            parts.append(render["video_tail"])
    post = soundtrack_enabled(soundtrack)
    narration = str(shot.get("narration") or "").strip()
    if narration and narration not in base and not post:
        if wan:
            parts.append("画外旁白，人物不要对口型，嘴保持自然闭合：[Chinese] %s" % narration)
        else:
            parts.append("画外旁白，人物不要对口型，嘴保持自然闭合：<d>[Chinese] %s</d>" % narration)
    elif not had_dialogue:
        if spoken and not post:
            for item in spoken:
                if wan:
                    parts.append(
                        "%s在画内开口，口型只跟这一句，其他人嘴唇保持闭合，不要额外人声，不要外语开场：[Chinese] %s"
                        % (item["speaker"], item["line"])
                    )
                else:
                    parts.append(
                        "%s在画内开口，口型只跟这一句，其他人嘴唇保持闭合，不要额外人声，不要外语开场：<d>[Chinese] %s</d>"
                        % (item["speaker"], item["line"])
                    )
        else:
            parts.append("本镜无对白。保留环境声和音效，不要凭空说话。")
    if "non_diegetic_music" not in base:
        parts.append("non_diegetic_music: N/A")
    text = "\n".join(parts)
    if wan:
        text = _with_reference_sheet_guide(text, shot)
    return _with_extend_intent(_append_lock(text, NO_ONSCREEN_CAPTION), continuity)
