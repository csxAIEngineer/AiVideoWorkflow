"""MiniMax H3 video via DashScope async video-synthesis.

One model covers text, first frame, first-and-last, and reference.
Submit with X-DashScope-Async: enable.
SUCCEEDED becomes completed. FAILED becomes failed.
Frame roles and reference roles stay in separate requests.

Cloud uses the current Qwen host. Local uses MINIMAX_H3_BASE_URL
(default http://127.0.0.1:8765) when config/video_catalog.json default_video is local.
This deployment sets that variable to OmniRef Ref2VA (FastH3-Omni-FP8).
Submit, poll, and download stay on the same DashScope paths. Bearer may be
a dummy; the local server ignores it.

Local OmniRef requires at least one reference_image or reference_video.
reference_audio may ride along with those. first_frame, last_frame, and
text-only submits are rejected before the request. Cloud still accepts
text, frames, and references.

Platform, model id, and parameter profile are separate registries in
AI.qwen_api.video_catalog. preview and generate are profiles. qwen and
omniref are platforms. MiniMax/MiniMax-H3 is a model id. A route binds
one profile to one platform and one model. Omitting the profile selects
generate. An empty route keeps this client's host and MiniMax/MiniMax-H3.

bailian 是第三个平台：同一套 DashScope async video-synthesis 协议，换的是
域名（百炼业务空间专属域名，AI.qwen_api.client.resolve_bailian_host）和密钥
（DASHSCOPE_API_KEY），以及 happywan 那条模型的参数面——reference_task_type /
audio / return_last_frame / output_format 发，MiniMax 专用的 preset 绝不发。
return_last_frame=true 时结果在 ``output.last_frame_url``（一张 JPEG）：它与 ``video_url``
是两个位，VideoTask 分开解析（``tail_frame_url`` / ``url``），``usage`` 也原样留着。
参考素材的条数与总时长按模型的 media_limits 在发出前拦。

The shipped routes are config/video_catalog.json. A missing field keeps
the built-in value. API keys stay in .env.
"""

import os
import time
import urllib.parse
from pathlib import Path

from AI.qwen_api.client import (
    QwenClient,
    QwenError,
    error_text,
    extract_media_url,
    load_dotenv,
    qwen_api_key,
    resolve_qwen_host,
)
from AI.qwen_api.video_catalog import (
    DEFAULT_MODEL_ID,
    DASH_SCOPE_SUBMIT_PATH,
    describe_profile,
    enforce_media,
    enforce_media_limits,
    media_role,
    platform_credentials,
    resolve_model_id,
    resolve_plan,
)

VIDEO_MODEL = DEFAULT_MODEL_ID
VIDEO_PATH = DASH_SCOPE_SUBMIT_PATH
ASYNC_HEADER = {"X-DashScope-Async": "enable"}
VIDEO_RESOLUTION = "768P"
# MiniMax H3 documents these ratios. Anything else stays adaptive.
DOCUMENTED_RATIOS = {"adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
FRAME_ROLES = frozenset(("first_frame", "last_frame"))
REFERENCE_ROLES = frozenset(("reference_image", "reference_video", "reference_audio"))
MEDIA_ROLES = FRAME_ROLES | REFERENCE_ROLES


# --- 素材地址的时效闸门（S4）---------------------------------------------------
# 我们自己桶上的地址是 presign 出来的：TTL 在 end/image_store/store.py 的 `_oss_url_expires`
# （实测出厂 14400 秒 = 4 小时，env AIVIDEO_OSS_URL_EXPIRES 可覆盖，钳在 60 秒..7 天）。
# 而提交 POST 明确**不重试**（AI/qwen_api/client.py 里 retry_download 的注释：生成类 POST
# 不幂等，重试就是重复计费）。happywan 允许 50 图 + 10 视频 + 10 音频，"上传/签发 → 提交"
# 之间攒够几十条时窗口会被拉长，地址在厂商真正去拉之前先过期，这一发就只能整步重来。
# 所以发出前最后看一眼每条素材地址的剩余有效期，不够就**重新签发**，而不是带着过期地址发。
#
# 阈值 1800 秒的算法（写死在这儿，理由跟着数字走）：
#   · 提交 POST 自身超时 timeout=180 秒 → 受理阶段最坏吃掉 3 分钟；
#   · DashScope 是异步任务：受理 ≠ 拉素材。URL 真正被取走发生在排队之后，队列可达几分钟，
#     百炼侧参考素材还要过一遍下载/转码；
#   · 几十条地址串行重签是本地 HMAC（实测微秒级），但一次"整步重来"的代价是**已计费的这一发**
#     白扔 + 重跑整步，所以宁可多签一次，也别省这一下。
#   1800 = 180 × 10：一个"提交 + 排队 + 开始拉取"的量级上限。剩余不足就重签，重签后必然
#   又回到满 4 小时——同一步里不会反复触发。
# 判据本体在仓库根 `media_ttl.py`（纯函数，end 与 AI 共读；签名能力在 end 进程、
# 提交在 AI 进程，callable 过不去 RPC —— 这与 locks.py / pack_resolver.py 的先例同形）。
# 这里只留两样：进程内的重签注入点，以及"未修复要不要失败"的决定（AI 抛 QwenError）。
import media_ttl as _ttl

SUBMIT_MIN_REMAINING_S = _ttl.SUBMIT_MIN_REMAINING_S

# 谁来重签：生产上是 end 侧把自己的 store 通道装进来（同进程调用/测试用），
# 跨进程提交那条路由 end 在拼 media 时自己刷（end.asset_io.freshen_media_entries）。
# 没装 = 闸门不动作（保持接入前的行为），不把"忘了装钩子"变成线上一条必然的报错。
_MEDIA_REFRESHER = None


def set_media_refresher(refresher):
    """装一个 ``url -> 新 url`` 的刷新通道（同进程调用方与测试用）。"""
    global _MEDIA_REFRESHER
    _MEDIA_REFRESHER = refresher
    return _MEDIA_REFRESHER


url_expiry = _ttl.url_expiry
url_remaining_s = _ttl.url_remaining_s


def freshen_media_urls(media, refresher=None, now=None, min_remaining_s=None, strict=True):
    """提交前把剩余有效期不够的素材地址换成新签的。返回 ``(media, report)``。

    判据在 `media_ttl.freshen_urls`（**不抛异常**）；本函数只多做一件事：
    ``strict`` 且存在"没修好且必须拦"的条目时抛 `QwenError`。preflight 那一路传
    ``strict=False``，要的是"只看不炸"。
    """
    hook = refresher if refresher is not None else _MEDIA_REFRESHER
    items, report = _ttl.freshen_urls(
        media, refresher=hook, now=now, min_remaining_s=min_remaining_s
    )
    if strict:
        broken = _ttl.broken_entries(report)
        if broken:
            raise QwenError(
                "%d 条素材地址的剩余有效期不够这一发提交，且重签没有修好它：%s"
                % (len(broken), "; ".join(
                    "%s(%s)" % (entry["role"] or "media", entry.get("error") or "") for entry in broken[:3]
                ))
            )
    return items, report


DEFAULT_LOCAL_VIDEO_URL = "http://127.0.0.1:8765"
# Visual roles OmniRef will start a job from. Audio alone is not enough.
LOCAL_VISUAL_REFERENCE_ROLES = frozenset(("reference_image", "reference_video"))
# OmniRef accepts preset and does not switch step count because of it.
# Leave width and height unset. An explicit pair replaces the default canvas
# (short edge 480; 16:9 is 832×480). Frames stay unset. resolution stays "768P".
LOCAL_DEFAULT_PARAMETERS = {
    "preset": "fast",
}
# Alias kept for call sites that still name LOCAL_FAST_PARAMETERS.
LOCAL_FAST_PARAMETERS = dict(LOCAL_DEFAULT_PARAMETERS)
# Parameter profiles share this shape. url and model are route fields, not
# DashScope parameters. The legacy view below still shows them so older
# callers can read one dict per profile.
SUBMIT_PARAMETER_KEYS = ("resolution", "ratio", "duration", "watermark", "preset")
MODE_TARGET_KEYS = ("url", "model")
MODE_CONFIG_KEYS = SUBMIT_PARAMETER_KEYS + MODE_TARGET_KEYS
_REQUEST_SKIP_KEYS = frozenset(SUBMIT_PARAMETER_KEYS) | frozenset(("url", "model", "platform"))


def _legacy_profile_view():
    """Parameter profile plus empty route fields. preview and generate start equal."""
    from AI.qwen_api.video_catalog import default_profile

    view = default_profile()
    view["preset"] = LOCAL_DEFAULT_PARAMETERS["preset"]
    view["url"] = None
    view["model"] = VIDEO_MODEL
    return view


PREVIEW_PARAMETERS = _legacy_profile_view()
GENERATE_PARAMETERS = _legacy_profile_view()
LOCAL_DUMMY_KEY = "local"
_HOST_SUFFIXES = ("/compatible-mode/v1", "/api/v1")
_MODE_ALIASES = {
    "cloud": "cloud",
    "qwen": "cloud",
    "dashscope": "cloud",
    "云端": "cloud",
    "local": "local",
    "localhost": "local",
    "本地": "local",
}


def normalize_minimax_video(value):
    """cloud or local. Empty when the value is not one of those names."""
    return _MODE_ALIASES.get(str(value or "").strip().lower(), "")


def active_minimax_video(env_path=None):
    """cloud or local from config/video_catalog.json default_video."""
    from AI.qwen_api.video_catalog import _load_catalog

    saved = normalize_minimax_video(_load_catalog(env_path).get("default_video"))
    return saved or "cloud"


def local_video_base_url():
    """Local H3 host. MINIMAX_H3_BASE_URL overrides the localhost default."""
    explicit = str(os.environ.get("MINIMAX_H3_BASE_URL") or "").strip().rstrip("/")
    if not explicit:
        return DEFAULT_LOCAL_VIDEO_URL
    for suffix in _HOST_SUFFIXES:
        if explicit.endswith(suffix):
            explicit = explicit[: -len(suffix)].rstrip("/")
    return explicit or DEFAULT_LOCAL_VIDEO_URL


def local_video_api_key():
    """Bearer for the local server. Unset sends a dummy the server may ignore."""
    explicit = str(os.environ.get("MINIMAX_H3_API_KEY") or "").strip()
    return explicit or LOCAL_DUMMY_KEY


def video_client_identity(env_path=None):
    """Host and bearer the default QwenVideoClient would use."""
    load_dotenv(env_path)
    if active_minimax_video(env_path) == "local":
        return local_video_base_url(), local_video_api_key()
    key, _var = qwen_api_key(env_path)
    return resolve_qwen_host(env_path), key


def map_video_status(status):
    name = str(status or "")
    upper = name.upper()
    if upper == "SUCCEEDED" or name == "completed":
        return "completed"
    if upper in ("FAILED", "CANCELED", "UNKNOWN") or name == "failed":
        return "failed"
    return name


def video_ratio(aspect):
    value = str(aspect or "").strip() or "adaptive"
    if value in DOCUMENTED_RATIOS:
        return value
    return "adaptive"


def video_duration(duration, model=None):
    """Shot length for the selected model.

    A model record may set duration_min, duration_max, and duration_extra
    (wan3.0-video is 2–30 or -1, happywan-prime is 2–45 or -1). MiniMax stays
    4–15 when that record is selected.

    没登记 duration_* 的模型（裸 model id）落 2–30 的收口，但文案不再冒充某条
    Wan 区间：它写清楚「未登记」，否则报错会把人引到 config/video_catalog.json
    里根本没写过的那条路线上。已登记的新模型一律带自己的边界，走不到这里。
    """
    record = model or {}
    has_bounds = "duration_min" in record or "duration_max" in record
    lo = int(record.get("duration_min", 4))
    hi = int(record.get("duration_max", 15))
    extra = []
    for item in record.get("duration_extra") or []:
        try:
            extra.append(int(item))
        except (TypeError, ValueError):
            continue
    if extra:
        message = "duration 必须是 %s 到 %s 的整数，或 %s" % (
            lo,
            hi,
            "、".join(str(item) for item in extra),
        )
    else:
        message = "duration 必须是 %s 到 %s 的整数" % (lo, hi)
    if not has_bounds and not extra:
        name = str(record.get("id") or "").strip() or "未登记模型"
        message = (
            "%s 没有登记 duration 区间，先按 2 到 30 的整数收口"
            "（请在 config/video_catalog.json 的 models 里补 duration_min / duration_max）" % name
        )
        lo, hi = 2, 30
    try:
        seconds = int(duration)
    except (TypeError, ValueError):
        raise QwenError(message)
    if seconds in extra:
        return seconds
    if seconds < lo or seconds > hi:
        raise QwenError(message)
    return seconds


def normalize_video_submit_mode(value, env_path=None):
    """Profile name. Empty selects generate, the historical submit."""
    from AI.qwen_api.video_catalog import normalize_profile

    return normalize_profile(value, env_path=env_path)


def video_mode_parameters(mode=None, env_path=None):
    """Legacy combined view: profile fields plus that profile's route url and model."""
    _name, parameters, route = describe_profile(mode, env_path=env_path)
    spec = dict(parameters)
    spec["url"] = route.get("url") if route.get("url") else None
    spec["model"] = resolve_model_id(route.get("model"), env_path=env_path)
    return spec


def _text_parameter(field, value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise QwenError("parameters.%s 必须是非空字符串" % field)


def video_submit_target(mode, fallback_url, local=False, fallback_key="", env_path=None):
    """Host and model id for one submit. The parameter profile is chosen separately."""
    plan = resolve_plan(
        mode,
        local=local,
        fallback_url=fallback_url,
        fallback_key=fallback_key,
        env_path=env_path,
    )
    return plan.base_url, plan.model_id


def _poll_host(url):
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    return "%s://%s" % (parsed.scheme, parsed.netloc)


def _watermark(value):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("false", "0", "no", "off"):
        return False
    if text in ("true", "1", "yes", "on"):
        return True
    raise QwenError("parameters.watermark 必须是布尔值")


def build_video_parameters(mode, aspect_ratio, duration, local, env_path=None):
    """Wire parameters for one profile. The model decides which keys are sent."""
    plan = resolve_plan(mode, local=local, fallback_url="", fallback_key="", env_path=env_path)
    return wire_parameters(
        plan.parameters,
        plan.emit_local_defaults,
        aspect_ratio,
        duration,
        allowed=plan.model.get("emit"),
        model=plan.model,
    )


# Keys the model emit list can turn on or off. Other profile fields still pass through.
# 后四个是 HappyWan 的参数面：模型 emit 没写就绝不能进请求体（MiniMax / wan3 都不认）。
_EMIT_KEYS = frozenset((
    "resolution",
    "ratio",
    "duration",
    "watermark",
    "preset",
    "prompt_extend",
    "reference_task_type",
    "audio",
    "return_last_frame",
    "output_format",
))
# HappyWan 的 reference_task_type 四态（官方表）。
REFERENCE_TASK_TYPES = ("auto", "reference", "edit", "extend")
OUTPUT_FORMATS = ("mp4", "mov")
# 只收布尔的 HappyWan 参数。写 1/0 之外的字符串按「参数写错了」报，不静默转真。
_BOOLEAN_EMIT_KEYS = frozenset(("audio", "return_last_frame"))


def _flag(field, value):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("false", "0", "no", "off"):
        return False
    if text in ("true", "1", "yes", "on"):
        return True
    raise QwenError("parameters.%s 必须是布尔值（实测 %r）" % (field, value))


def _media_types(media):
    """素材类名列表。原始 role 与规范化后的 type 都认，两条调用路径共用。"""
    return [media_role(item) for item in media or [] if isinstance(item, dict)]


def resolve_reference_task_type(media=None, requested=None):
    """谁定 reference_task_type：调用方显式给就用，没给就按本次 media 组成推。

    官方四态里 auto 只管文生 / 图生视频，参考生视频必须写 reference——所以
    「带不带 reference_*」就能把两者分开，不需要在参数档里替每条路线写死。
    edit / extend 是成本与输入形态的决定，属于上层（段缝账 / P4）的授权，
    只能由调用方显式传，这里不替它推。
    """
    text = str(requested or "").strip().lower()
    if text:
        if text not in REFERENCE_TASK_TYPES:
            raise QwenError(
                "parameters.reference_task_type 只能是 auto、reference、edit、extend（实测 %r）" % (requested,)
            )
        return text
    return "reference" if REFERENCE_ROLES.intersection(_media_types(media)) else "auto"


def enforce_reference_task_type(task_type, parameters, media=None, model_id=None):
    """四态各自的硬约束，发出前判（官方：edit 锁 adaptive/-1，extend 只吃 reference_video）。"""
    name = str(model_id or "该模型").strip() or "该模型"
    types = _media_types(media)
    if task_type == "edit":
        if parameters.get("ratio") != "adaptive" or parameters.get("duration") != -1:
            raise QwenError(
                "%s 的 reference_task_type=edit 必须 ratio=adaptive 且 duration=-1，"
                "实测 ratio=%r、duration=%r" % (name, parameters.get("ratio"), parameters.get("duration"))
            )
        return task_type
    if task_type == "extend":
        if parameters.get("ratio") != "adaptive":
            raise QwenError(
                "%s 的 reference_task_type=extend 必须 ratio=adaptive，实测 ratio=%r"
                % (name, parameters.get("ratio"))
            )
        extra = sorted(set(types) - {"reference_video"})
        if not types or extra:
            shown = "、".join(sorted(set(types))) if types else "（无素材）"
            raise QwenError(
                "%s 的 reference_task_type=extend 只能带 reference_video，实测 %s" % (name, shown)
            )
        return task_type
    if task_type == "auto":
        mixed = sorted(set(types) & set(REFERENCE_ROLES))
        if mixed:
            raise QwenError(
                "%s 的 reference_task_type=auto 只用于文生 / 图生视频，实测带了 %s，应改 reference"
                % (name, "、".join(mixed))
            )
    return task_type


def _check_resolution_tier(resolution, model):
    """模型登记了 resolutions 就按它拦；没登记 = 不检查（沿用旧行为）。"""
    tiers = (model or {}).get("resolutions")
    if not tiers:
        return resolution
    allowed = [str(item) for item in tiers]
    if resolution not in allowed:
        raise QwenError("resolution 只能是 %s 之一，实测 %s" % ("/".join(allowed), resolution))
    return resolution


def _allows(allowed, key):
    if allowed is None or key in allowed:
        return True
    return key not in _EMIT_KEYS


def wire_parameters(spec, emit_local_defaults, aspect_ratio, duration, allowed=None, model=None, media=None):
    """Fill ratio and duration from the shot. Route fields never enter the body.

    allowed is the model emit list. MiniMax sends watermark and, on OmniRef,
    preset. wan3.0-video sends resolution, ratio, duration, and prompt_extend
    only when that field is present on the profile. HappyWan sends its own
    surface (reference_task_type / audio / return_last_frame / output_format /
    watermark) and never preset.
    """
    if spec.get("ratio") is None:
        ratio = video_ratio(aspect_ratio)
    else:
        ratio = video_ratio(spec.get("ratio"))
    if spec.get("duration") is None:
        seconds = video_duration(duration, model)
    else:
        seconds = video_duration(spec.get("duration"), model)
    parameters = {}
    if _allows(allowed, "resolution"):
        parameters["resolution"] = _check_resolution_tier(
            _text_parameter("resolution", spec.get("resolution")),
            model,
        )
    if _allows(allowed, "ratio"):
        parameters["ratio"] = ratio
    if _allows(allowed, "duration"):
        parameters["duration"] = seconds
    if _allows(allowed, "watermark") and spec.get("watermark") is not None:
        parameters["watermark"] = _watermark(spec.get("watermark"))
    if emit_local_defaults:
        parameters.update(LOCAL_DEFAULT_PARAMETERS)
        parameters["preset"] = _text_parameter("preset", spec.get("preset"))
    for key, value in spec.items():
        if key in _REQUEST_SKIP_KEYS or value is None:
            continue
        if not _allows(allowed, key):
            continue
        if key == "output_format":
            parameters[key] = _output_format(value)
            continue
        if key in _BOOLEAN_EMIT_KEYS:
            parameters[key] = _flag(key, value)
            continue
        if key == "reference_task_type":
            continue          # 由本次 media 组成统一定，见下
        parameters[key] = value
    if allowed is not None and "reference_task_type" in allowed:
        task_type = resolve_reference_task_type(media, spec.get("reference_task_type"))
        parameters["reference_task_type"] = task_type
        if media is not None:
            enforce_reference_task_type(task_type, parameters, media, (model or {}).get("id"))
    return parameters


def _output_format(value):
    text = str(value or "").strip().lower()
    if text not in OUTPUT_FORMATS:
        raise QwenError("parameters.output_format 只能是 mp4 或 mov（实测 %r）" % (value,))
    return text


# ------------------------------------------------------------------ 结果解析
# 视频本体与厂商尾帧是**两个位**：官方把尾帧放在 ``output.last_frame_url``（一张 JPEG），
# 视频在 ``output.video_url``。``client.extract_media_url`` 只回"第一条 URL"（先 ``url``
# 后 ``video_url``），所以它既可能把尾帧当成视频交出去，也让尾帧位永远拿不到自己那份。
TAIL_FRAME_KEYS = frozenset(("last_frame_url", "tail_frame_url"))
VIDEO_URL_KEYS = ("video_url", "url", "download_url")
IMAGE_MEDIA_EXTS = frozenset(("jpg", "jpeg", "png", "webp", "gif", "bmp"))
VIDEO_MEDIA_EXTS = frozenset(("mp4", "mov", "webm", "m4v", "mkv", "avi"))
_HTTP_PREFIXES = ("http://", "https://")


def media_extension(url):
    """URL 路径上的小写扩展名。查询串（``?Expires=…``）先丢掉，别把它算进扩展名。"""
    text = str(url or "").strip()
    if not text:
        return ""
    path = urllib.parse.urlsplit(text).path
    return path.rsplit(".", 1)[-1].lower() if "." in path else ""


def is_image_media(url):
    return media_extension(url) in IMAGE_MEDIA_EXTS


def is_video_media(url):
    return media_extension(url) in VIDEO_MEDIA_EXTS


def _iter_media_pairs(node, depth=0):
    """``(键名, url)`` 平铺。键名用来分位（尾帧 vs 视频）；裸串的键名是空串。"""
    if depth > 6:
        return
    if isinstance(node, str):
        if node.startswith(_HTTP_PREFIXES):
            yield "", node
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            for pair in _iter_media_pairs(item, depth + 1):
                yield pair
        return
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if isinstance(value, str):
            if value.startswith(_HTTP_PREFIXES):
                yield str(key).strip().lower(), value
        elif isinstance(value, (dict, list, tuple)):
            for pair in _iter_media_pairs(value, depth + 1):
                yield pair


def extract_tail_frame_url(payload):
    """厂商尾帧位（``output.last_frame_url``）。**只在尾帧键上找**，绝不回落成"第一条 URL"。"""
    for key, url in _iter_media_pairs(payload):
        if key in TAIL_FRAME_KEYS:
            return url
    return ""


def extract_video_url(payload, tail=""):
    """视频本体的 URL：跳过尾帧位，也跳过图片扩展名的素材（首尾帧是 JPEG，不是成片）。

    认不出来的形状返回空串，由调用方决定兜底（``VideoTask`` 会退回旧解析但仍然丢掉尾帧）。
    """
    drop = str(tail or "")
    pairs = list(_iter_media_pairs(payload))
    for key, url in pairs:
        if key in TAIL_FRAME_KEYS or (drop and url == drop):
            continue
        if key in VIDEO_URL_KEYS and media_extension(url) not in IMAGE_MEDIA_EXTS:
            return url
    for key, url in pairs:
        if key in TAIL_FRAME_KEYS or not key or (drop and url == drop):
            continue
        if is_video_media(url):
            return url
    return ""


def extract_usage(payload):
    """厂商的 ``usage`` 节原样留着（按秒计费的链路要靠它对账）。没有就 ``{}``。"""
    node = payload if isinstance(payload, dict) else {}
    for source in (node, node.get("output") if isinstance(node.get("output"), dict) else None):
        usage = (source or {}).get("usage")
        if isinstance(usage, dict) and usage:
            return dict(usage)
    return {}


class VideoTask(object):
    """一次出镜任务。视频本体与**厂商尾帧**是两个位，永远不互相当对方。

    ``parameters.return_last_frame=true`` 时官方在 ``output.last_frame_url`` 多给一张 JPEG 尾帧
    （真发实测 has_tail_frame=true / tail_ext=jpg）。``extract_media_url`` 只回"第一条 URL"
    （它先查 ``url`` 再查 ``video_url``），所以尾帧既进不了视频位、也拿不到自己那一位——
    这里分开解析：``url`` 永远是视频本体，``tail_frame_url`` 永远是尾帧位，``usage`` 原样留着。
    """

    def __init__(self, payload=None):
        data = payload if isinstance(payload, dict) else {}
        output = data.get("output") if isinstance(data.get("output"), dict) else {}
        source = output or data
        self.raw = payload
        self.id = str(source.get("task_id") or data.get("id") or data.get("task_id") or "")
        raw_status = source.get("task_status") or data.get("status") or source.get("status") or ""
        self.status = map_video_status(raw_status)
        self.poll_url = str(data.get("poll_url") or "")
        self.tail_frame_url = extract_tail_frame_url(source) or extract_tail_frame_url(data)
        self.url = self._video_url(source, data)
        self.usage = extract_usage(source) or extract_usage(data)
        error = data.get("error")
        if isinstance(error, dict):
            self.error = error.get("message")
        elif isinstance(error, str) and error:
            self.error = error
        else:
            self.error = error_text(data) or None

    def _video_url(self, source, data):
        """视频本体。尾帧位与图片类素材永远不算数。"""
        tail = self.tail_frame_url
        for node in (source, data):
            found = extract_video_url(node, tail=tail)
            if found:
                return found
        # 兜底沿用旧解析（老 payload 形状各种各样），但结果等于尾帧时丢掉：
        # 把一张 JPEG 当 mp4 下载下来，落盘的就是一个装着图片的 .mp4。
        for node in (source, data):
            found = extract_media_url(node)
            if found and found != tail and media_extension(found) not in IMAGE_MEDIA_EXTS:
                return found
        return ""


def _media(images):
    seen = []
    media = []
    for image in images or []:
        if not isinstance(image, dict):
            raise QwenError("素材需要 role（first_frame、last_frame、reference_image、reference_video、reference_audio）和 url")
        role = image.get("role")
        url = image.get("url")
        if role not in MEDIA_ROLES or not url:
            raise QwenError("素材需要 role（first_frame、last_frame、reference_image、reference_video、reference_audio）和 url")
        seen.append(role)
        media.append({"type": role, "url": url})
    if FRAME_ROLES.intersection(seen) and REFERENCE_ROLES.intersection(seen):
        raise QwenError("同一次提交不能同时使用首尾帧和参考素材")
    return media


def _require_local_references(media):
    """OmniRef Ref2VA media rules. The reference policy owns the message text."""
    return enforce_media(media, "reference")


class QwenVideoClient(object):
    def __init__(self, client=None, api_key=None, opener=None, base_url=None, env_path=None):
        self.env_path = env_path
        self.local = False
        if client is not None:
            self.client = client
            return
        load_dotenv(env_path)
        if active_minimax_video(env_path) == "local":
            self.local = True
            self.client = QwenClient(
                api_key=local_video_api_key() if api_key is None else api_key,
                opener=opener,
                base_url=local_video_base_url() if base_url is None else base_url,
                env_path=env_path,
            )
            return
        self.client = QwenClient(api_key=api_key, opener=opener, base_url=base_url, env_path=env_path)

    def submit_video(
        self,
        text,
        model=None,
        duration=4,
        aspect_ratio=None,
        images=None,
        idempotency_key=None,
        timeout=180,
        mode=None,
        parameters=None,
        refresh_media=None,
    ):
        """Submit one clip. mode selects a parameter profile. Omitted mode is generate.

        The caller model is ignored. The route supplies the model id and the
        platform supplies the host, bearer, and protocol.

        ``parameters`` is the per-submit override channel: only the keys the
        selected model emits survive, so it cannot smuggle MiniMax's preset
        into a HappyWan body. reference_task_type 走这里显式指定（edit / extend
        是成本决策，必须由上层授权，程序不替它推）。

        ``refresh_media`` 是这一发的重签通道（``url -> 新 url``）。给了就用它，没给就用
        模块级的 set_media_refresher。提交 POST 不重试，素材地址又带着 TTL，
        所以"剩余够不够这一发"必须在这里、请求发出之前判。
        """
        del model, idempotency_key
        prompt = str(text or "").strip()
        if not prompt:
            raise QwenError("出镜提示词是空的")
        media = _media(images)
        plan = resolve_plan(
            mode,
            local=self.local,
            fallback_url=self.client.base_url,
            fallback_key=self.client.api_key,
            env_path=self.env_path,
        )
        if parameters:
            if not isinstance(parameters, dict):
                raise QwenError("parameters 覆盖必须是对象")
            # 覆盖通道只走这条模型 emit 过的键。参数档的自定义字段照旧透传，
            # 但一次调用不该能把 MiniMax 的 preset 塞进 happywan 的请求体。
            emit = [str(item) for item in (plan.model.get("emit") or [])]
            foreign = [str(key) for key in parameters if str(key) not in emit]
            if foreign:
                raise QwenError(
                    "%s 不接受参数 %s（这条模型只发 %s）"
                    % (plan.model_id, "、".join(foreign), "、".join(emit) or "无")
                )
            plan.parameters = dict(plan.parameters)
            plan.parameters.update(parameters)
        enforce_media(media, plan.media)
        # 条数 / 总时长按这条路线的 media_limits 判。传原始素材表：_media() 只留
        # type 和 url，本地知道的素材时长（reference_video 的秒数）进不了请求体。
        enforce_media_limits(images, plan.model.get("media_limits"), plan.model_id)
        # 时效闸门：POST 不重试，地址又带 TTL，剩余不够这一发就**就地重签**再发，
        # 而不是赌厂商来得及取。report 挂在 task 上给上层记账/排障看。
        media, refreshed = freshen_media_urls(media, refresher=refresh_media)
        parameters = wire_parameters(
            plan.parameters,
            plan.emit_local_defaults,
            aspect_ratio,
            duration,
            allowed=plan.model.get("emit"),
            model=plan.model,
            media=media,
        )
        body = {
            "model": plan.model_id,
            "input": {"prompt": prompt},
            "parameters": parameters,
        }
        if media:
            body["input"]["media"] = media
        transport = self._transport(plan.api_key, plan.base_url)
        data = transport.request(
            "POST",
            plan.base_url + plan.submit_path,
            body,
            timeout=timeout,
            headers=plan.headers,
        )
        task = self._finish(VideoTask(data), "", plan.base_url, plan.task_prefix)
        task.media_refresh = refreshed
        if plan.explicit:
            task.platform = plan.platform
        if not task.id:
            raise QwenError("千问出镜没有返回任务号")
        return task

    def poll_video(self, task, timeout=60):
        task_id = getattr(task, "id", "") or ""
        return self.poll(task_id, timeout=timeout, previous=task)

    def poll(self, task_id, timeout=60, previous=None, poll_url=None, platform_name=None):
        url = str(poll_url or "").strip()
        if not url and previous is not None:
            url = str(getattr(previous, "poll_url", "") or "").strip()
        platform = str(platform_name or "").strip()
        if not platform and previous is not None:
            platform = str(getattr(previous, "platform", "") or "")
        client = self.for_platform(platform).client if platform else self.client
        if url.startswith(("http://", "https://")):
            data = client.request("GET", url, None, timeout=timeout)
            host = _poll_host(url) or client.base_url
        else:
            data = client.get_task(task_id, timeout=timeout)
            host = client.base_url
        updated = self._finish(VideoTask(data), task_id, host)
        if url.startswith(("http://", "https://")) and not str((data or {}).get("poll_url") or ""):
            updated.poll_url = url
        elif previous is not None and not updated.poll_url:
            updated.poll_url = getattr(previous, "poll_url", "") or updated.poll_url
        if platform:
            updated.platform = platform
        return updated

    def for_platform(self, name):
        """A client whose bearer matches that platform. The same client when it already does."""
        if not str(name or "").strip():
            return self
        host, key = platform_credentials(name, self.env_path)
        if not key or key == self.client.api_key:
            return self
        other = QwenVideoClient(
            client=QwenClient(
                api_key=key,
                base_url=host or self.client.base_url,
                opener=getattr(self.client, "_opener", None),
            )
        )
        other.local = self.local
        return other

    def _transport(self, api_key, base_url):
        if not api_key or api_key == self.client.api_key:
            return self.client
        return QwenClient(
            api_key=api_key,
            base_url=base_url or self.client.base_url,
            opener=getattr(self.client, "_opener", None),
        )

    def download_video(self, task, dest, timeout=300):
        url = task if isinstance(task, str) else (getattr(task, "url", "") or "")
        return self.client.download(url, dest, timeout=timeout)

    def _finish(self, task, task_id, base_url=None, task_prefix=None):
        if not task.id:
            task.id = str(task_id or "")
        host = str(base_url or self.client.base_url).rstrip("/")
        prefix = task_prefix or "/api/v1/tasks/"
        if not prefix.startswith("/"):
            prefix = "/" + prefix
        if not prefix.endswith("/"):
            prefix += "/"
        if task.id and not task.poll_url:
            task.poll_url = host + prefix + task.id
        return task
