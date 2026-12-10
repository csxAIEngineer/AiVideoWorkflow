"""Opening-hook capability (first 10s psychological hook), opt-in per project.

Structure is machine-checked here (Failure + EXT-HOOK-01); whether the hook
actually grabs attention is a semantic-review dimension, not a machine check.
Enabled only when locks["hook_required"] is truthy, so legacy projects/tests
are unaffected. See references/opening-hook-10s.md for the type library.
"""

import re

from extensibility import Failure, is_feed_section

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
# 分隔符与上界前缀都要宽松：模型写 `[0s-≤10s]`、`[0–10s]`、`[0s~10s]` 都是同一个意思。
# 过去这里只认纯数字，`≤` 一出现就当成"没标 beat"，于是"首场 45 秒且未标钩子 beat"
# 与"类型不在库"两条误报**同时**落下（实测 813f56c83fe6）。
_BEAT_RANGE = re.compile(
    r"\[\s*(\d+(?:\.\d+)?)\s*s?\s*[-–—~至到]\s*(?:≤|<|约|大约)?\s*(\d+(?:\.\d+)?)\s*s\s*\]",
    re.I,
)
HOOK_MAX_SECONDS = 10


def hook_enabled(locks):
    return bool((locks or {}).get("hook_required"))


def hook_field_value(script):
    """The 钩子： field value of the opening scene, or '' when absent."""
    first = _first_scene(script)
    if not first:
        return ""
    match = _HOOK_LINE.search(str(first.get("body") or ""))
    return match.group(1).strip() if match else ""


_SPEAKER_QUOTE = re.compile(r"^([^：:]{1,24})[：:]\s*[\"“](.+)[\"”]\s*$")
# 无引号的台词行（模型照抄 钩子： 字段时最常写的形状）：「钩子：悬念：深夜雨打竹窗，少女为何独坐?」。
# 上一版只认带引号的那一种，于是这行原样留在台词栏，机检判 EXT-HOOK-02「结构标记被当成
# 说话人」，三轮返修都改不掉（装载的正是 分镜.md 的 对白 栏那一行）。实测 5af224c6b063。
_SPEAKER_PLAIN = re.compile(r"^([^：:]{1,24})[：:]\s*(.+?)\s*$")


def strip_hook_dialogue(feed, script):
    """Remove hook metadata that leaked into 台词/画外音 (it must never be spoken).

    The feed writer sometimes copies the 钩子： field into 画外音/钩子说 lines; the
    video/narration then reads the hook aloud. Drop those lines; keep real dialogue.

    判据两条，缺一不可：① 说话人是结构标记（``钩子``/``钩子说``…，即
    ``extensibility.is_structural_speaker`` 认的那一族）；② 整行正文就是钩子原文
    （或「钩子：<原文>」）。带不带引号都要判——带引号的是上一版唯一认得的形状。
    """
    value = hook_field_value(script)
    if not value:
        return feed
    variants = {value, "钩子：" + value, value.split("：", 1)[-1].strip()}
    variants = {v for v in variants if v}
    out = []
    in_dlg = False
    removed = 0
    for line in str(feed or "").splitlines():
        stripped = line.strip()
        if re.match(r"^台词\s*[:：]", stripped):
            in_dlg = True
            out.append(line)
            continue
        if in_dlg and (is_feed_section(stripped) or stripped.startswith("#")):
            in_dlg = False
        if in_dlg:
            match = _SPEAKER_QUOTE.match(stripped)
            if match:
                speaker, quoted = match.group(1).strip(), match.group(2).strip()
                if speaker.startswith("钩子") or quoted in variants or quoted.startswith("钩子："):
                    removed += 1
                    continue
            else:
                plain = _SPEAKER_PLAIN.match(stripped)
                if plain:
                    speaker, body = plain.group(1).strip(), plain.group(2).strip()
                    if (speaker.startswith("钩子") or body in variants
                            or "钩子：" + body in variants
                            or body.split("：", 1)[-1].strip() in variants):
                        removed += 1
                        continue
        out.append(line)
    text = "\n".join(out)
    if removed:
        # keep the 台词 field non-empty for downstream format checks
        text = re.sub(r"(^台词\s*[:：]\s*)\n(?=\S*[:：]|\Z)", r"\1无\n", text, flags=re.M)
    return text


def check_hook(script, locks):
    """Return structured Failures for the opening hook; [] when disabled/pass."""
    if not hook_enabled(locks):
        return []
    first = _first_scene(script)
    if first is None:
        return [Failure("script", "EXT-HOOK-01", "没有场次，无法校验前10秒钩子",
                        fix_hint="写 SC01 并加 钩子： 字段，钩子 beat 标 [0s-≤10s]")]
    failures = []
    duration = first.get("duration")
    # The hook must LAND in the first 10s; the first scene may run longer as long
    # as its opening hook beat is annotated [0s-Xs] with X <= 10. Requiring the
    # whole scene <= 10s over-constrains pacing and false-flags valid scripts.
    beat = _BEAT_RANGE.search(str(first.get("body") or ""))
    if beat:
        hook_end = float(beat.group(2))
        if hook_end > HOOK_MAX_SECONDS:
            failures.append(Failure(
                "script", "EXT-HOOK-01",
                "钩子 beat [%ss-%ss] 超出前 %d 秒" % (beat.group(1), beat.group(2), HOOK_MAX_SECONDS),
                scope=str(first.get("id") or ""),
                fix_hint="把钩子 beat 收进 [0s-10s]",
            ))
    elif duration is None or float(duration) > HOOK_MAX_SECONDS:
        failures.append(Failure(
            "script", "EXT-HOOK-01",
            "首场时长 %s 秒且未标钩子 beat，钩子必须落在前 %d 秒" % (duration, HOOK_MAX_SECONDS),
            scope=str(first.get("id") or ""),
            fix_hint="给钩子戏标 [0s-≤10s] beat，或把首场缩到 10s 内",
        ))
    match = _HOOK_LINE.search(str(first.get("body") or ""))
    if not match:
        failures.append(Failure(
            "script", "EXT-HOOK-01", "首场缺 钩子： 字段",
            scope=str(first.get("id") or ""),
            fix_hint="加一行 钩子：<类型>：<一句抓点>，类型取自钩子类型库",
        ))
    else:
        # 先剥行首的 beat 标记（`[0s-≤10s]`、`【前3秒】`），否则整个前缀会被当成"类型"，
        # 于是报「钩子类型『[0s-≤10s] 视觉奇观』不在类型库」——实测同一个项目连烧 3 轮。
        head = re.sub(r"^\s*(?:\[[^\]]*\]|【[^】]*】|（[^）]*）|\([^)]*\))*\s*",
                      "", match.group(1).strip())
        kind = re.split(r"[:：]", head)[0].strip()
        if kind not in HOOK_TYPES:
            failures.append(Failure(
                "script", "EXT-HOOK-01", "钩子类型「%s」不在类型库" % kind,
                scope=str(first.get("id") or ""),
                fix_hint="类型改用：%s" % "、".join(HOOK_TYPES),
            ))
    return failures
