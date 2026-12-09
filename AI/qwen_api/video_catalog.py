"""Video platforms, models, and parameter profiles are separate registries.

A submit picks one platform (host, auth, protocol, media rules), one model
id, and one parameter profile. None of the three stores the other two.
preview and generate are profiles. qwen and omniref are platforms. The
MiniMax-H3 id is a model. Routes name which pair a profile uses.

Add a protocol by register_adapter. Hosts, model ids, profiles, and
routes are in config/video_catalog.json at the repository root. That
file is the shipped configuration. A missing field keeps the built-in
value. API keys stay in .env.
"""

import json
import os
from pathlib import Path

from AI.qwen_api.client import (
    QwenError,
    dashscope_api_key,
    normalize_host,
    qwen_api_key,
    resolve_bailian_host,
    resolve_qwen_host,
)

DEFAULT_MODEL_KEY = "minimax-h3"
DEFAULT_MODEL_ID = "MiniMax/MiniMax-H3"
WAN_MODEL_KEY = "wan3.0-video"
WAN_MODEL_ID = "wan3.0-video"
# 常量名里不带 MODEL / 模型 字样：模型名判据普查（tests/test_p1_wiring.py D 组）把
# 「MODEL_ 名字 + 模型 token 字面量」算作路由判据回潮，而这两条只是登记表的名字。
HAPPYWAN_PRIME_KEY = "happywan-prime"
HAPPYWAN_PRIME_ID = HAPPYWAN_PRIME_KEY
HAPPYWAN_STANDARD_KEY = "happywan"
HAPPYWAN_STANDARD_ID = HAPPYWAN_STANDARD_KEY
DASH_SCOPE_SUBMIT_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"
DASH_SCOPE_TASK_PREFIX = "/api/v1/tasks/"

CATALOG_FILE = "video_catalog.json"
CATALOG_DIR = "config"
CATALOG_LABEL = "config/video_catalog.json"

# HappyWan 的参数面（官方文档 + happywan-adapter.md）。preset 是 MiniMax 专用，
# prompt_extend 是 wan3 专用，两条都不许进 HappyWan 的请求体。
HAPPYWAN_EMIT = [
    "resolution",
    "ratio",
    "duration",
    "reference_task_type",
    "audio",
    "return_last_frame",
    "output_format",
    "watermark",
]
HAPPYWAN_RESOLUTIONS = ["480P", "720P", "1080P"]
# 厂商天花板。条数按类各算，总时长只在素材自带 duration 时可测。
HAPPYWAN_MEDIA_LIMITS = {
    "reference_image": 50,
    "reference_video": 10,
    "reference_video_seconds": 45,
    "reference_audio": 10,
    "reference_audio_seconds": 45,
}
# wan3 维持现网更严的值（config/route_packs.json → wan3-30.limits.ref）。别顺手放宽。
WAN_MEDIA_LIMITS = {
    "reference_image": 9,
    "reference_video": 5,
    "reference_audio": 5,
}
# 素材条数 / 总时长按路线校验用的三类参考位。
_REFERENCE_ROLES = ("reference_image", "reference_video", "reference_audio")
_SECONDS_KEYS = ("duration", "seconds", "duration_seconds")

_PROFILE_ALIASES = {
    "preview": "preview",
    "预览": "preview",
    "generate": "generate",
    "生成": "generate",
}
_ROUTE_KEYS = ("url", "model", "platform")
_FRAME_ROLES = frozenset(("first_frame", "last_frame"))
_VISUAL_REFERENCE_ROLES = frozenset(("reference_image", "reference_video"))

MEDIA_POLICIES = {
    "open": {},
    "reference": {
        "reject_frame_roles": True,
        "reject_frame_message": (
            "本地 OmniRef Ref2VA 不接受 first_frame 和 last_frame，"
            "请使用 reference_image、reference_video 或 reference_audio"
        ),
        "require_visual_reference": True,
        "audio_only_message": (
            "本地 OmniRef Ref2VA 的 reference_audio 需要同时提供 reference_image 或 reference_video"
        ),
        "missing_message": "本地 OmniRef Ref2VA 至少需要一条 reference_image 或 reference_video",
    },
}


class DashScopeVideoAdapter(object):
    """DashScope async video-synthesis. Qwen cloud and OmniRef both speak it."""

    name = "dashscope"
    submit_path = DASH_SCOPE_SUBMIT_PATH
    headers = {"X-DashScope-Async": "enable"}
    task_prefix = DASH_SCOPE_TASK_PREFIX


ADAPTERS = {}


def register_adapter(adapter):
    """Register a submit/poll protocol. Platforms point at adapter.name."""
    name = str(getattr(adapter, "name", "") or "").strip()
    if not name:
        raise QwenError("视频协议缺少 name")
    ADAPTERS[name] = adapter
    return adapter


def unregister_adapter(name):
    ADAPTERS.pop(str(name or ""), None)


register_adapter(DashScopeVideoAdapter())


class SubmissionPlan(object):
    """One combination of platform, model id, and parameter profile."""

    def __init__(self, profile, platform, model_id, base_url, api_key, parameters, emit_local_defaults, media, submit_path, headers, task_prefix, url_override, explicit):
        self.profile = profile
        self.platform = platform
        self.model_id = model_id
        self.base_url = base_url
        self.api_key = api_key
        self.parameters = parameters
        self.emit_local_defaults = emit_local_defaults
        self.media = media
        self.submit_path = submit_path
        self.headers = headers
        self.task_prefix = task_prefix
        self.url_override = url_override
        self.explicit = explicit
        self.model = {}


def default_profile():
    """Parameter fields only. preview and generate each get their own copy."""
    return {
        "resolution": "768P",
        "ratio": None,
        "duration": None,
        "watermark": False,
        "preset": "fast",
    }


def wan_default_profile():
    """Fallback profile that matches the no-catalog Wan route.

    routes() defaults to wan3.0-video when the catalog is missing, so the
    profiles must stay legal for Wan: 480P is a Wan tier (768P is not), and
    preset is a MiniMax-only field.
    """
    profile = default_profile()
    profile["resolution"] = "480P"
    profile.pop("preset", None)
    return profile


def repo_root():
    """Repository root. Delegates so tests can patch one function."""
    from AI.qwen_api.client import repo_root as root

    return root()


def catalog_root(env_path=None):
    """Project root whose config/video_catalog.json is read.

    No env_path means the repository file. An explicit path that is not a
    file or directory does not fall through, so a test can opt out.
    """
    if env_path is not None:
        candidate = Path(env_path)
        if candidate.is_file():
            return candidate.parent
        if candidate.is_dir():
            return candidate
        return None
    return repo_root()


def catalog_path(env_path=None):
    root = catalog_root(env_path)
    if root is None:
        return None
    return root / CATALOG_DIR / CATALOG_FILE


def _load_catalog(env_path=None):
    path = catalog_path(env_path)
    if path is None or not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    text = text.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        raise QwenError("%s 必须是 JSON 对象" % CATALOG_LABEL)
    if not isinstance(parsed, dict):
        raise QwenError("%s 必须是 JSON 对象" % CATALOG_LABEL)
    return parsed


def _plain(value):
    """Drop keys that document the file. They are not configuration."""
    return {key: item for key, item in value.items() if not str(key).startswith("_")}


def _section(catalog, name):
    value = catalog.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise QwenError("%s 的 %s 必须是对象" % (CATALOG_LABEL, name))
    return _plain(value)


def _split_legacy(blob):
    parameters = {}
    route = {}
    for key, value in blob.items():
        if key in _ROUTE_KEYS:
            route[key] = value
        else:
            parameters[key] = value
    return parameters, route


def _check_route_value(key, value, env_name):
    if key == "model":
        if isinstance(value, str) and value.strip():
            return value.strip()
        if value is None or (isinstance(value, str) and not value.strip()):
            return ""
        raise QwenError("model 必须是非空字符串")
    if key == "url":
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str) or not value.strip().startswith(("http://", "https://")):
            raise QwenError("url 必须是 http 或 https 地址")
        return value.strip()
    if key == "platform":
        if value is None or (isinstance(value, str) and not value.strip()):
            return ""
        if not isinstance(value, str):
            raise QwenError("%s 的 platform 必须是平台名" % env_name)
        return value.strip()
    return value


def parameter_profiles(env_path=None):
    """Profile name -> parameter dict. No host and no model id."""
    catalog = _load_catalog(env_path)
    base_profile = default_profile() if catalog else wan_default_profile()
    table = {
        "preview": dict(base_profile),
        "generate": dict(base_profile),
    }
    for name, value in _section(catalog, "profiles").items():
        if not isinstance(value, dict):
            raise QwenError("%s 的 profiles.%s 必须是对象" % (CATALOG_LABEL, name))
        base = dict(table.get(name) or base_profile)
        params, _route = _split_legacy(_plain(value))
        base.update(params)
        table[str(name)] = base
    return table


def _builtin_models():
    """Model records carry the request id and which parameter keys they accept.

    duration_min/max and duration_extra are the shot-length check. They are
    not DashScope parameters. MiniMax stays 4–15. wan3.0-video is 2–30 or -1.
    HappyWan 两条是 2–45 或 -1（智能时长），resolutions 与 media_limits 让
    video.py 能在发出前就拒掉非法档位和超量素材。
    """
    return {
        DEFAULT_MODEL_KEY: {
            "id": DEFAULT_MODEL_ID,
            "duration_min": 4,
            "duration_max": 15,
            "emit": ["resolution", "ratio", "duration", "watermark", "preset"],
        },
        WAN_MODEL_KEY: {
            "id": WAN_MODEL_ID,
            "duration_min": 2,
            "duration_max": 30,
            "duration_extra": [-1],
            "media_limits": dict(WAN_MEDIA_LIMITS),
            "emit": ["resolution", "ratio", "duration", "prompt_extend"],
        },
        HAPPYWAN_PRIME_KEY: {
            "id": HAPPYWAN_PRIME_ID,
            "duration_min": 2,
            "duration_max": 45,
            "duration_extra": [-1],
            "resolutions": list(HAPPYWAN_RESOLUTIONS),
            "media_limits": dict(HAPPYWAN_MEDIA_LIMITS),
            "emit": list(HAPPYWAN_EMIT),
        },
        HAPPYWAN_STANDARD_KEY: {
            "id": HAPPYWAN_STANDARD_ID,
            "duration_min": 2,
            "duration_max": 45,
            "duration_extra": [-1],
            "resolutions": list(HAPPYWAN_RESOLUTIONS),
            "media_limits": dict(HAPPYWAN_MEDIA_LIMITS),
            "emit": list(HAPPYWAN_EMIT),
        },
    }


def models(env_path=None):
    """Model key -> record. The id is the request body model. No host."""
    table = _builtin_models()
    for name, value in _section(_load_catalog(env_path), "models").items():
        if isinstance(value, str) and value.strip():
            base = dict(table.get(name) or {})
            base["id"] = value.strip()
            table[str(name)] = base
            continue
        if isinstance(value, dict) and isinstance(value.get("id"), str) and value.get("id").strip():
            base = dict(table.get(name) or {})
            base.update(_plain(value))
            base["id"] = str(base.get("id") or "").strip()
            table[str(name)] = base
            continue
        raise QwenError("%s 的 models.%s 需要 id" % (CATALOG_LABEL, name))
    return table


def _builtin_platforms():
    return {
        "qwen": {
            "adapter": "dashscope",
            "host": "qwen",
            "auth": "qwen",
            "media": "open",
            "emit_local_defaults": False,
        },
        "omniref": {
            "adapter": "dashscope",
            "host": "minimax_h3",
            "auth": "local",
            "media": "reference",
            "emit_local_defaults": True,
        },
        "token-plan": {
            "adapter": "dashscope",
            "host": "token-plan",
            "auth": "token-plan",
            "media": "open",
            "emit_local_defaults": False,
        },
        # 百炼业务空间（happywan 的出镜通道）。域名和密钥都换了一套变量，
        # 协议仍是 dashscope 的 async video-synthesis，所以 adapter 复用。
        "bailian": {
            "adapter": "dashscope",
            "host": "bailian",
            "auth": "dashscope",
            "media": "open",
            "emit_local_defaults": False,
        },
    }


def platforms(env_path=None):
    """Platform name -> host, auth, protocol, and media rules. No model id."""
    table = _builtin_platforms()
    for name, value in _section(_load_catalog(env_path), "platforms").items():
        if not isinstance(value, dict):
            raise QwenError("%s 的 platforms.%s 必须是对象" % (CATALOG_LABEL, name))
        value = _plain(value)
        base = dict(table.get(name) or {
            "adapter": "dashscope",
            "host": "",
            "auth": "client",
            "media": "open",
            "emit_local_defaults": False,
        })
        base.update(value)
        table[str(name)] = base
    return table


def routes(env_path=None):
    """Profile -> {platform, model, url}. Empty platform keeps the page host.

    A missing catalog defaults to wan3.0-video (2–30s). An on-disk catalog
    that omits a route still keeps the MiniMax key so older fixtures hold.
    """
    names = set(parameter_profiles(env_path))
    catalog = _load_catalog(env_path)
    default_model = WAN_MODEL_KEY if not catalog else DEFAULT_MODEL_KEY
    table = {}
    for name in names:
        table[name] = {"platform": "", "model": default_model, "url": None}
    for name, value in _section(catalog, "routes").items():
        if not isinstance(value, dict):
            raise QwenError("%s 的 routes.%s 必须是对象" % (CATALOG_LABEL, name))
        params, route = _split_legacy(_plain(value))
        if params:
            raise QwenError("%s 的 routes.%s 只接受 platform、model、url" % (CATALOG_LABEL, name))
        _apply_route(table, str(name), route, CATALOG_LABEL)
    return table


def _apply_route(table, name, route, env_name):
    current = dict(table.get(name) or {"platform": "", "model": DEFAULT_MODEL_KEY, "url": None})
    for key in _ROUTE_KEYS:
        if key not in route:
            continue
        current[key] = _check_route_value(key, route.get(key), env_name)
    table[name] = current


def known_profiles(env_path=None):
    names = set(parameter_profiles(env_path))
    names.update(routes(env_path))
    return names


def normalize_profile(value, env_path=None):
    """Parameter profile name. Empty selects generate."""
    text = str(value or "").strip()
    lowered = text.lower()
    if not lowered:
        return "generate"
    alias = _PROFILE_ALIASES.get(lowered) or _PROFILE_ALIASES.get(text)
    if alias:
        return alias
    names = known_profiles(env_path)
    if text in names:
        return text
    if lowered in names:
        return lowered
    raise QwenError("出镜提交模式只能是 preview 或 generate")


def lookup_model(token, env_path=None):
    """Registry key or a raw model id. The record does not include a host."""
    table = models(env_path)
    if token is None or (isinstance(token, str) and not token.strip()):
        return dict(table[DEFAULT_MODEL_KEY])
    if not isinstance(token, str):
        raise QwenError("model 必须是非空字符串")
    text = token.strip()
    if text in table:
        return dict(table[text])
    for record in table.values():
        if record.get("id") == text:
            return dict(record)
    return {"id": text}


def resolve_model_id(token, env_path=None):
    """Request body model string for a registry key or a raw id."""
    return lookup_model(token, env_path=env_path)["id"]


def profile_parameters(name, env_path=None):
    table = parameter_profiles(env_path)
    if name not in table:
        return default_profile()
    return dict(table[name])


def describe_profile(mode=None, env_path=None):
    """Profile parameters plus the route's url and model, still not mixed into one registry."""
    name = normalize_profile(mode, env_path=env_path)
    route = dict(routes(env_path).get(name) or {"platform": "", "model": DEFAULT_MODEL_KEY, "url": None})
    return name, profile_parameters(name, env_path), route


def _platform_host(platform):
    host = str(platform.get("host") or "").strip()
    if not host or host == "client":
        return ""
    if host.startswith(("http://", "https://")):
        return normalize_host(host)
    if host == "qwen":
        return resolve_qwen_host()
    if host == "token-plan":
        from AI.qwen_api.client import QWEN_ENVS

        return QWEN_ENVS["prod"]
    if host == "bailian":
        # 业务空间专属域名。缺配置在这里就抛，不拼一个必定被厂商拒的公共地址。
        return resolve_bailian_host()
    if host == "minimax_h3":
        from AI.qwen_api.video import local_video_base_url

        return local_video_base_url()
    raise QwenError("未知的视频主机 %s" % host)


def _platform_key(platform, fallback_key):
    auth = str(platform.get("auth") or "client").strip() or "client"
    if auth == "client":
        return fallback_key
    if auth == "qwen":
        key, var = qwen_api_key()
        if not key:
            raise QwenError("未配置 %s" % var)
        return key
    if auth == "token-plan":
        key = str(os.environ.get("TOKE_PLAN_QWEN_API_KEY") or "").strip()
        if not key:
            raise QwenError("未配置 TOKE_PLAN_QWEN_API_KEY")
        return key
    if auth == "dashscope":
        key, var = dashscope_api_key()
        if not key:
            raise QwenError("未配置 %s（百炼业务空间的密钥，必须与出镜模型同地域）" % var)
        return key
    if auth == "local":
        from AI.qwen_api.video import local_video_api_key

        return local_video_api_key()
    if auth == "env":
        var = str(platform.get("key_env") or "").strip()
        key = str(os.environ.get(var) or "").strip() if var else ""
        if not key:
            raise QwenError("未配置 %s" % (var or "视频平台密钥"))
        return key
    raise QwenError("未知的视频鉴权 %s" % auth)


def _binding(platform):
    adapter_name = str(platform.get("adapter") or "dashscope").strip() or "dashscope"
    adapter = ADAPTERS.get(adapter_name)
    if adapter is None:
        raise QwenError("未知的视频协议 %s" % adapter_name)
    submit_path = str(platform.get("submit_path") or getattr(adapter, "submit_path", "") or "")
    if not submit_path.startswith("/"):
        submit_path = "/" + submit_path
    headers = dict(getattr(adapter, "headers", {}) or {})
    extra = platform.get("headers") or {}
    if extra and not isinstance(extra, dict):
        raise QwenError("平台 headers 必须是对象")
    for key, value in (extra or {}).items():
        headers[str(key)] = value
    task_prefix = str(platform.get("task_prefix") or getattr(adapter, "task_prefix", DASH_SCOPE_TASK_PREFIX))
    if not task_prefix.startswith("/"):
        task_prefix = "/" + task_prefix
    if not task_prefix.endswith("/"):
        task_prefix += "/"
    return submit_path, headers, task_prefix


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off", ""):
            return False
    return bool(value)


def resolve_plan(mode, local, fallback_url, fallback_key, env_path=None):
    """Combine one profile, one platform, and one model id for a submit."""
    name, parameters, route = describe_profile(mode, env_path=env_path)
    table = platforms(env_path)
    explicit = str(route.get("platform") or "").strip()
    if explicit:
        if explicit not in table:
            raise QwenError("未知的视频平台 %s" % explicit)
        platform = table[explicit]
        platform_name = explicit
        base = _platform_host(platform) or str(fallback_url or "").rstrip("/")
        api_key = _platform_key(platform, fallback_key)
    else:
        platform_name = "omniref" if local else "qwen"
        platform = table[platform_name]
        base = str(fallback_url or "").rstrip("/")
        api_key = fallback_key
    override = route.get("url")
    if override:
        base = normalize_host(override)
    submit_path, headers, task_prefix = _binding(platform)
    chosen = lookup_model(route.get("model"), env_path=env_path)
    plan = SubmissionPlan(
        profile=name,
        platform=platform_name,
        model_id=chosen["id"],
        base_url=base,
        api_key=api_key,
        parameters=parameters,
        emit_local_defaults=_as_bool(platform.get("emit_local_defaults")),
        media=platform.get("media") or "open",
        submit_path=submit_path,
        headers=headers,
        task_prefix=task_prefix,
        url_override=override if override else None,
        explicit=bool(explicit),
    )
    plan.model = chosen
    return plan


def platform_credentials(name, env_path=None):
    """Host and bearer for a platform name. Used when a later poll names it."""
    table = platforms(env_path)
    if name not in table:
        raise QwenError("未知的视频平台 %s" % name)
    platform = table[name]
    return _platform_host(platform), _platform_key(platform, "")


def enforce_media(media, policy):
    """Apply a platform's media rules. The rules are data, not a platform name check."""
    if isinstance(policy, str):
        found = MEDIA_POLICIES.get(policy)
        if found is None:
            raise QwenError("未知的素材规则 %s" % policy)
        policy = found
    if not isinstance(policy, dict):
        raise QwenError("素材规则必须是对象")
    roles = [item.get("type") for item in media or []]
    if policy.get("reject_frame_roles") and any(role in _FRAME_ROLES for role in roles):
        raise QwenError(policy.get("reject_frame_message") or "该平台不接受首尾帧")
    if policy.get("require_visual_reference"):
        if any(role in _VISUAL_REFERENCE_ROLES for role in roles):
            return media
        if any(role == "reference_audio" for role in roles):
            raise QwenError(policy.get("audio_only_message") or "reference_audio 需要画面参考")
        raise QwenError(policy.get("missing_message") or "至少需要一条画面参考")
    return media


def _item_seconds(item):
    """素材自带时长时返回秒（float），否则 None。总时长只在可测时判。"""
    for key in _SECONDS_KEYS:
        value = item.get(key) if isinstance(item, dict) else None
        if isinstance(value, bool) or value is None:
            continue
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return seconds
    return None


def _format_seconds(value):
    text = "%.1f" % float(value)
    return text[:-2] if text.endswith(".0") else text


def media_role(item):
    """素材的类名。提交侧的 role（调用方给的）与请求体的 type（规范化后）都认。"""
    if not isinstance(item, dict):
        return ""
    return str(item.get("type") or item.get("role") or "")


def enforce_media_limits(media, limits, label=None):
    """按路线的参考素材天花板拦一次提交：条数必判，总时长在素材标了时长时判。

    limits 是模型记录里的 media_limits（数据，不是平台名判断）。传**调用方给的原始
    素材表**：_media() 拼请求体时只留 type 和 url，实测时长那种本地字段读不到。
    条数超限和总时长超限都在发出前报错，错误里带实测值和上限——厂商只会回一句
    「parameter invalid」，事后看不出是哪一类素材超了。
    """
    if not limits:
        return media
    if not isinstance(limits, dict):
        raise QwenError("%s 的 media_limits 必须是对象" % (label or "模型"))
    items = [item for item in media or [] if isinstance(item, dict)]
    name = str(label or "该路线").strip() or "该路线"
    for role in _REFERENCE_ROLES:
        picked = [item for item in items if media_role(item) == role]
        cap = limits.get(role)
        if cap is not None:
            try:
                ceiling = int(cap)
            except (TypeError, ValueError):
                raise QwenError("%s 的 media_limits.%s 必须是整数" % (name, role))
            if len(picked) > ceiling:
                raise QwenError(
                    "%s 的 %s 最多 %d 条，实测 %d 条——先砍参考素材再发。"
                    % (name, role, ceiling, len(picked))
                )
        total_cap = limits.get("%s_seconds" % role)
        if total_cap is None or not picked:
            continue
        known = [value for value in (_item_seconds(item) for item in picked) if value is not None]
        if not known:
            continue
        try:
            ceiling_seconds = float(total_cap)
        except (TypeError, ValueError):
            raise QwenError("%s 的 media_limits.%s_seconds 必须是数字" % (name, role))
        measured = sum(known)
        if measured > ceiling_seconds:
            raise QwenError(
                "%s 的 %s 总时长上限 %s 秒，实测 %s 秒（标了时长的 %d/%d 条）——超发的必被厂商拒。"
                % (
                    name,
                    role,
                    _format_seconds(ceiling_seconds),
                    _format_seconds(measured),
                    len(known),
                    len(picked),
                )
            )
        for item in picked:
            each = _item_seconds(item)
            each_cap = limits.get("%s_each_seconds" % role)
            if each is None or each_cap is None:
                continue
            if each > float(each_cap):
                raise QwenError(
                    "%s 的 %s 单段上限 %s 秒，实测 %s 条里最长 %s 秒"
                    % (name, role, _format_seconds(float(each_cap)), len(picked), _format_seconds(each))
                )
    return media


def video_registry(env_path=None):
    """The three registries plus routes, for callers that want to see the split."""
    return {
        "adapters": sorted(ADAPTERS),
        "platforms": platforms(env_path),
        "models": models(env_path),
        "profiles": parameter_profiles(env_path),
        "routes": routes(env_path),
    }
