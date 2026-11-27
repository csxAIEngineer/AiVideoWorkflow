"""Previs markdown normalization (moved from end/stage_runner.py, AR-03 batch 4).

Pure text/board helpers; end/stage_runner.py re-exports all public names.
"""

import json
import re
from pathlib import Path

from end.gates import check_p45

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
