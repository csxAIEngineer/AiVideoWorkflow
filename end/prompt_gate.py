"""Write the H3 feed and the offline board, then run the vendored checker."""

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import pack_resolver                       # noqa: E402  根级零依赖模块（先例：end/locks.py 的 import locks）

from end.gates import validator_flag                   # noqa: E402  包 → 老 --model 拼法

from end.locks import locked_aspect
from end.product_names import (
    STAGE_NAME,
    UNIT_CLAIM,
    UNIT_HEAD_ANY,
    UNIT_NAME,
    unit_heading,
)

SUITE = ROOT / "AI" / "skills" / "manju-laoli-skill"
VALIDATOR = SUITE / "short-drama-director" / "scripts" / "validate_prompt.py"
BOARD = SUITE / "short-drama-director" / "scripts" / "build_board_lite.py"


_UNIT_HEAD = UNIT_HEAD_ANY
_UNIT_CLAIM = UNIT_CLAIM
_SUBJECT = re.compile(r"(?m)^subject_definitions\s*[:：]")


def delivery_units(feed):
    """H3 or Seedance blocks in order. Empty when ``feed`` is not a delivery."""
    raw = str(feed or "").strip()
    if not raw:
        return []
    heads = list(_UNIT_HEAD.finditer(raw))
    if heads:
        units = []
        for index, head in enumerate(heads):
            end = heads[index + 1].start() if index + 1 < len(heads) else len(raw)
            chunk = raw[head.start():end].strip()
            if chunk:
                units.append(chunk)
        return units
    subjects = list(_SUBJECT.finditer(raw))
    if len(subjects) > 1:
        units = []
        for index, mark in enumerate(subjects):
            start = 0 if index == 0 else mark.start()
            end = subjects[index + 1].start() if index + 1 < len(subjects) else len(raw)
            chunk = raw[start:end].strip()
            if chunk:
                units.append(chunk)
        return units
    if subjects or "【画幅风格】" in raw or "【时间轴分镜】" in raw:
        return [raw]
    return []


def feed_unit_claim(feed):
    """``(actual_units, max_claimed_total)`` from packing-unit ``N/M`` heads."""
    units = delivery_units(feed)
    claimed = 0
    for match in _UNIT_CLAIM.finditer(str(feed or "")):
        claimed = max(claimed, int(match.group(3)))
    return len(units), claimed


def feed_unit_mismatch(feed):
    """Fail text when the heading promises more units than the body has."""
    actual, claimed = feed_unit_claim(feed)
    if claimed > actual >= 1:
        return (
            "[-] FAIL: %s标题写成 */%s，但正文只有 %s 个单元——"
            "缺的段不要用分镜短句顶替；请补全六个字段的 H3 单元，"
            "或把标题改成 %s/%s 后再出片"
            % (UNIT_NAME, claimed, actual, actual, actual)
        )
    return ""


def align_feed_unit_headers(feed):
    """Rewrite each unit head so N/M matches the blocks that are actually present."""
    raw = str(feed or "")
    units = delivery_units(raw)
    if not units:
        return raw
    total = len(units)
    blocks = []
    for index, unit in enumerate(units, 1):
        lines = unit.splitlines() or [""]
        if _UNIT_HEAD.match(lines[0]):
            match = _UNIT_CLAIM.match(lines[0])
            if match:
                lines[0] = "%s%s/%s%s" % (match.group(1), index, total, match.group(4))
            else:
                lines[0] = unit_heading(index, total)
        else:
            lines.insert(0, unit_heading(index, total))
        blocks.append("\n".join(lines).strip())
    out = "\n\n".join(blocks)
    if raw.endswith("\n"):
        out += "\n"
    return out


def is_full_delivery(text):
    """A six-section H3 unit or a Seedance unit. Render must not add room-tone lines.

    ``delivery_prompt`` still appends a caption lock. On Wan, ``<d>`` is unwrapped and the spoken line stays.
    """
    raw = str(text or "")
    if "subject_definitions" in raw and "detailed_description" in raw:
        return True
    return "【画幅风格】" in raw or "【时间轴分镜】" in raw


def feed_text(spec):
    """Prepared ``feed`` wins so a short shot list cannot replace feed.md."""
    spec = spec or {}
    raw = spec.get("feed")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    parts = []
    for shot in spec.get("shots") or []:
        if not isinstance(shot, dict):
            continue
        prompt = str(shot.get("prompt") or "").strip()
        if prompt:
            parts.append(prompt)
    return "\n\n".join(parts).strip()


def project_markdown(spec, brief=""):
    spec = spec or {}
    aspect = locked_aspect(brief) or locked_aspect(str(spec.get("aspect_ratio") or "")) or "未锁定"
    title = str(spec.get("title") or "未命名").strip() or "未命名"
    return "\n".join(
        [
            "# %s" % title,
            "【画幅】：%s        【模型版本】：h3" % aspect,
            "",
            "## P1 · 剧本",
            str(spec.get("script") or ""),
            "",
            "## P2.5 · 资产出图提示词",
            str(spec.get("image_prompts") or ""),
            "",
            "## P3 · 分镜",
            str(spec.get("storyboard") or ""),
            "",
            "## P4 · %s" % STAGE_NAME,
            "### 段1",
            "```text",
            feed_text(spec),
            "```",
            "",
        ]
    )


def _feed_segments(text):
    lines = text.splitlines()
    starts = [
        index
        for index, line in enumerate(lines)
        if line.lstrip().startswith("subject_definitions:")
    ]
    if len(starts) <= 1:
        body = text.strip()
        return [body] if body else []
    segments = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(lines)
        segment = "\n".join(lines[start:end]).strip()
        if segment:
            segments.append(segment)
    return segments


# 今天这条路径硬写 --model h3 → validate_prompt 走 H 判据 + MiniMax 原生 4–15s 窗 + 9 图上限。
# 数据里同形的那条路线是 minih3-15（unit_seconds=[4,15]、ref.image=9、validator.key=h3_en4），
# 所以窗口与配额都从包取，--model 的老拼法由 validator.key 反查（validate_prompt 的老测试钉着它）。
# 注意：这一处**不是**项目路线包。改成按 locks 取会把窗口放宽到项目的 2–30s（行为变更，P2 另议）。
LEGACY_FEED_PACK = "minih3-15"


def pack_flags(pack_id):
    """路线包事实 → 追加给 validate_prompt.py 的参数。包读不到就一个都不加。

    红线：CLI 不能因为换判据就变严或变松——参数值必须与该包今天的判定逐位相等，
    读不到数据时宁可让 CLI 走它自己的老默认值。
    """
    pack_id = str(pack_id or "")
    if not pack_id:
        return []
    try:
        pack = pack_resolver.resolve_pack(pack_id)
    except pack_resolver.PackError:
        return []
    except (OSError, ValueError):
        return []
    args = ["--pack", pack_id]
    seconds = (pack.limits or {}).get("unit_seconds")
    if isinstance(seconds, (list, tuple)) and len(seconds) == 2:
        args.extend(["--min-seconds", str(seconds[0]), "--max-seconds", str(seconds[1])])
    ref = (pack.limits or {}).get("ref")
    if isinstance(ref, dict) and ref.get("image") is not None:
        args.extend(["--max-refs", str(ref["image"])])
    return args


def _run_validator(path, aspect):
    command = [sys.executable, str(VALIDATOR), str(path), "--model",
               validator_flag(LEGACY_FEED_PACK)]
    command += pack_flags(LEGACY_FEED_PACK)
    if aspect in ("16:9", "9:16", "21:9"):
        command.extend(["--aspect", aspect])
    try:
        proc = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return 1, str(error)
    return proc.returncode, proc.stdout or ""


def validate_feed(path, aspect=""):
    text = Path(path).read_text(encoding="utf-8")
    segments = _feed_segments(text)
    if len(segments) <= 1:
        code, report = _run_validator(path, aspect)
        return code, report
    folder = Path(tempfile.mkdtemp(prefix="h3-feed-"))
    codes = []
    failures = []
    try:
        for index, segment in enumerate(segments, 1):
            target = folder / ("segment-%02d.md" % index)
            target.write_text(segment + "\n", encoding="utf-8")
            code, report = _run_validator(target, aspect)
            codes.append(code)
            if code != 0:
                failures.append("段 %s\n%s" % (index, report))
    finally:
        for target in folder.glob("*.md"):
            target.unlink()
        folder.rmdir()
    if failures:
        return 1, "\n".join(failures)
    return 0, ""




def build_board(markdown_path, html_path):
    try:
        proc = subprocess.run(
            [sys.executable, str(BOARD), str(markdown_path), "--out", str(html_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("看板没有生成：%s" % error)
    if proc.returncode != 0 or not Path(html_path).is_file():
        raise RuntimeError("看板没有生成：%s" % ((proc.stdout or "")[-800:]))
    return proc.stdout or ""
