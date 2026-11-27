"""Shared parsing of one JSON object out of a model reply. Pure stdlib only.

AI, Agents, and end all parse model JSON here so fence stripping, first-brace
location, control-character repair, and truncation classification behave the
same everywhere. This module imports nothing from AI, Agents, or end and has
no import-time side effects, so any layer may import it directly.

Callers pick their semantics explicitly:

- ``parse_json_object(raw)`` is lenient: it locates the first ``{`` and decodes
  one object, ignoring trailing text (the worker/critic contract).
- ``parse_json_object(raw, strict=True)`` requires the whole fence-stripped
  reply to be that one object (the review/repair contract).
- ``repair_controls=True`` retries once with raw newlines/quotes inside JSON
  strings escaped, the repair the spec parser has always done.

Bad model output returns None; these helpers never raise for it.
``json_failure_kind`` classifies a failure for diagnostics and retry decisions.
"""

import json
import re

_FENCE_HEAD = re.compile(r"^```[a-zA-Z0-9_-]*[ \t]*\n?")
_FENCE_TAIL = re.compile(r"\n?[ \t]*```[ \t]*$")


def strip_fence(text):
    """Remove one leading and one trailing Markdown fence, inline or on its own line."""
    cleaned = str(text or "").strip()
    if not cleaned.startswith("```"):
        return cleaned
    cleaned = _FENCE_HEAD.sub("", cleaned, count=1)
    cleaned = _FENCE_TAIL.sub("", cleaned, count=1)
    return cleaned.strip()


def quote_closes_string(text, index):
    """A quote ends the string when the next token is a JSON delimiter."""
    cursor = index + 1
    size = len(text)
    while cursor < size and text[cursor] in " \t\r\n":
        cursor += 1
    return cursor >= size or text[cursor] in ",}]:"


def escape_controls_in_strings(text):
    """Escape raw quotes and newlines that appear inside JSON strings."""
    text = str(text or "")
    pieces = []
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if not in_string:
            pieces.append(char)
            if char == '"':
                in_string = True
            continue
        if escaped:
            pieces.append(char)
            escaped = False
            continue
        if char == "\\":
            pieces.append(char)
            escaped = True
            continue
        if char == '"':
            if quote_closes_string(text, index):
                pieces.append(char)
                in_string = False
            else:
                pieces.append('\\"')
            continue
        if char == "\n":
            pieces.append("\\n")
            continue
        if char == "\r":
            pieces.append("\\r")
            continue
        pieces.append(char)
    return "".join(pieces)


def decode_was_cut(error, blob):
    """A cut-off object is incomplete. A trailing comma or an extra brace is not."""
    message = str(getattr(error, "msg", "") or "")
    position = int(getattr(error, "pos", 0) or 0)
    at_end = position >= max(0, len(blob) - 1)
    if "Unterminated string" in message:
        return True
    return message.startswith("Expecting value") and at_end


def _loads_object(text, repair_controls):
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        if not repair_controls:
            return None
        repaired = escape_controls_in_strings(text)
        if repaired == text:
            return None
        try:
            data = json.loads(repaired)
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def parse_json_object(raw, *, strict=False, repair_controls=False):
    """One JSON object from a model reply, or None. A dict passes through.

    Lenient mode decodes the first object after the first ``{`` and ignores
    trailing text. Strict mode requires the whole fence-stripped reply to be
    one object. ``repair_controls`` retries once with raw control characters
    inside strings escaped.
    """
    if isinstance(raw, dict):
        return raw
    text = strip_fence(raw)
    if not text:
        return None
    if strict:
        return _loads_object(text, repair_controls)
    start = text.find("{")
    if start < 0:
        return None
    blob = text[start:]
    try:
        data, _end = json.JSONDecoder().raw_decode(blob)
    except json.JSONDecodeError:
        if not repair_controls:
            return None
        repaired = escape_controls_in_strings(blob)
        if repaired == blob:
            return None
        try:
            data, _end = json.JSONDecoder().raw_decode(repaired)
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def json_failure_kind(raw):
    """Classify a reply: ok / empty / no_object / truncated / invalid.

    Uses the same cut heuristic as the spec parser: an unterminated string,
    or a value expected right at the end, is a truncation; other syntax
    errors are not. Diagnostics and retry decisions only, never a pass.
    """
    text = strip_fence(raw)
    if not text:
        return "empty"
    start = text.find("{")
    if start < 0:
        return "no_object"
    end = text.rfind("}")
    if end <= start:
        return "truncated"
    blob = text[start : end + 1]
    try:
        data = json.loads(blob)
    except json.JSONDecodeError as error:
        return "truncated" if decode_was_cut(error, blob) else "invalid"
    return "ok" if isinstance(data, dict) else "invalid"
