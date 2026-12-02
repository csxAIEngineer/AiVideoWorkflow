"""Opening-hook capability (first 10s psychological hook), opt-in per project.

Structure is machine-checked here (Failure + EXT-HOOK-01); whether the hook
actually grabs attention is a semantic-review dimension, not a machine check.
Enabled only when locks["hook_required"] is truthy, so legacy projects/tests
are unaffected. See references/opening-hook-10s.md for the type library.
"""

import re

from extensibility import Failure

# Self-contained first-scene parse: keeps this module free of cross-layer
# imports (import contract R0). Only the opening scene matters for the hook.
_HEADING = re.compile(
    r"^#{2,6}\s*(EP\d+-SC\d+)\s*｜\s*.+?"
    r"[（(]\s*(\d+(?:\.\d+)?)\s*s\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*s\s*[)）]\s*$",
    re.M,
)


def _first_scene(script):
    match = _HEADING.search(str(script or ""))
    if not match:
        return None
    rest = str(script)[match.end():]
    nxt = re.search(r"^#{2,6}\s", rest, re.M)
    body = rest[: nxt.start()] if nxt else rest
    return {
        "id": match.group(1),
        "duration": float(match.group(3)) - float(match.group(2)),
        "body": body,
    }

HOOK_TYPES = (
    "冲突前置",
    "悬念缺口",
    "情绪峰值",
    "利益承诺",
    "反差",
    "身份代入",
    "视觉奇观",
    "声音锚",
)

_HOOK_LINE = re.compile(r"^钩子\s*[:：]\s*(.+)$", re.M)
HOOK_MAX_SECONDS = 10


def hook_enabled(locks):
    return bool((locks or {}).get("hook_required"))


def check_hook(script, locks):
    """Return structured Failures for the opening hook; [] when disabled/pass."""
    if not hook_enabled(locks):
        return []
    first = _first_scene(script)
    if first is None:
        return [Failure("script", "EXT-HOOK-01", "没有场次，无法校验前10秒钩子",
                        fix_hint="写 SC01（0s - 10s）并加 钩子： 字段")]
    failures = []
    duration = first.get("duration")
    if duration is None or float(duration) > HOOK_MAX_SECONDS:
        failures.append(Failure(
            "script", "EXT-HOOK-01",
            "首场时长 %s 秒，钩子必须落在前 %d 秒" % (duration, HOOK_MAX_SECONDS),
            scope=str(first.get("id") or ""),
            fix_hint="把钩子戏放进 SC01 且起止秒不超过 10s",
        ))
    match = _HOOK_LINE.search(str(first.get("body") or ""))
    if not match:
        failures.append(Failure(
            "script", "EXT-HOOK-01", "首场缺 钩子： 字段",
            scope=str(first.get("id") or ""),
            fix_hint="加一行 钩子：<类型>：<一句抓点>，类型取自钩子类型库",
        ))
    else:
        kind = re.split(r"[:：]", match.group(1).strip())[0].strip()
        if kind not in HOOK_TYPES:
            failures.append(Failure(
                "script", "EXT-HOOK-01", "钩子类型「%s」不在类型库" % kind,
                scope=str(first.get("id") or ""),
                fix_hint="类型改用：%s" % "、".join(HOOK_TYPES),
            ))
    return failures
