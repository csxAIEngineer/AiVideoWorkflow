"""Extensibility layer (P1-P4): unified failures, content-type registry,
single-source subcodes, and capability modules.

Additive by design: legacy gates keep their (bool, str) API and behaviour; new
checks emit structured Failures and register as capabilities. See
docs/architecture-extensibility.md for the migration path.
"""

from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- P1 failures
@dataclass
class Failure:
    """One structured check failure. owner routes it; fix_hint makes it repairable."""

    owner: str
    code: str
    message: str
    scope: str = ""
    fix_hint: str = ""

    def line(self):
        head = "[%s] %s" % (self.owner, self.code)
        if self.scope:
            head += " · %s" % self.scope
        text = "%s：%s" % (head, self.message)
        if self.fix_hint:
            text += " 修订：%s" % self.fix_hint
        return text


def compose_repair_brief(failures):
    """Group failures by owner into a repair brief. Machine + semantic merge
    automatically, so adding a check never leaves it invisible to repair (RC2)."""
    failures = [f for f in (failures or []) if f is not None]
    if not failures:
        return ""
    owners = []
    for f in failures:
        if f.owner not in owners:
            owners.append(f.owner)
    blocks = []
    for owner in owners:
        lines = [f.line() for f in failures if f.owner == owner]
        blocks.append("负责：%s\n%s" % (owner, "\n".join(lines)))
    return "机检/审查没过。只改点名的条目，原文不要重写。\n" + "\n\n".join(blocks)


# ---------------------------------------------------------------- P2 types
# film type -> skeleton strategy + gate policy. New film type = register here.
FILM_TYPES = {
    "character": {"skeleton": "cast", "require_cast": True},
    "scenery": {"skeleton": "scene", "require_cast": False},
    "product": {"skeleton": "cast", "require_cast": True},
    "vo": {"skeleton": "scene", "require_cast": False},
}


def detect_film_type(characters, props, has_character_dialogue):
    """Classify from parsed signals (no worker imports -> no cycles)."""
    if characters:
        return "character"
    if has_character_dialogue:
        return "character"  # dialogue implies characters even if cast dropped
    if props:
        return "product"
    return "scenery"


# upload reading subject -> wiring target. New subject kind = register here.
UPLOAD_SUBJECTS = {
    "person": {"target": "character", "label": "人物", "keywords": ("人物", "女性", "男性", "女孩", "男孩", "女主", "男主")},
    "animal": {"target": "character", "label": "动物/生物", "keywords": ("猫", "狗", "动物", "生物", "宠物", "怪兽", "拟人")},
    "product": {"target": "prop", "label": "产品/道具", "keywords": ("产品", "包装", "药", "凝胶", "药膏", "瓶", "盒", "载具")},
    "place": {"target": "scene", "label": "场景", "keywords": ("场景", "地点", "风景", "室内", "室外")},
}


def classify_upload_subject(reading):
    text = str(reading or "")
    for kind, spec in UPLOAD_SUBJECTS.items():
        if any(k in text for k in spec["keywords"]):
            return kind
    return "product"


def upload_target(kind):
    return UPLOAD_SUBJECTS.get(kind, UPLOAD_SUBJECTS["product"])["target"]


# ---------------------------------------------------------------- P3 subcodes
# Single source of truth for NEW-layer subcodes. Legacy 99-code block migrates
# later; scripts/gen_subcode_registry.py renders the ext registry from this dict.
SUBCODES = {
    "EXT-HOOK-01": {
        "owner": "script",
        "desc": "前10秒钩子缺失：首场>10s 或缺 钩子： 字段或类型不在库",
    },
}


def render_subcode_registry():
    lines = ["<!-- EXT-SUBCODE-Registry:START（唯一计数口径 · 由 gen_subcode_registry.py 生成）-->"]
    lines.append("共 %d 个扩展子码。" % len(SUBCODES))
    for code, spec in SUBCODES.items():
        lines.append("- %s | %s | %s" % (code, spec["owner"], spec["desc"]))
    lines.append("<!-- EXT-SUBCODE-Registry:END -->")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- P4 capabilities
CAPABILITIES = {
    "opening-hook-10s": {
        "reference": "AI/skills/manju-laoli-skill/sd-script-engine/references/opening-hook-10s.md",
        "subcodes": ["EXT-HOOK-01"],
        "tests": ["tests/test_hook_capability.py"],
        "stage": "script",
    },
}


def validate_capabilities():
    """Every capability must ship reference + tests + registered subcodes."""
    problems = []
    for cid, spec in CAPABILITIES.items():
        ref = ROOT / spec["reference"]
        if not ref.is_file():
            problems.append("%s: reference missing %s" % (cid, spec["reference"]))
        for t in spec["tests"]:
            if not (ROOT / t).is_file():
                problems.append("%s: test missing %s" % (cid, t))
        for code in spec["subcodes"]:
            if code not in SUBCODES:
                problems.append("%s: subcode %s not in SUBCODES" % (cid, code))
    return problems
