"""Cinematic Compiler 的确定性检查器复现。

来源：AACL-IJCNLP 2026 demo (2026.aacl-demo.3)
论文 §3 Pass 1 / Pass 2 + §5.2 冲突检测。

Pass 1（约束满足）：四源并集 → 检查是否出现在 shot prompt 文本里。
Pass 2（冲突检测）：4 条枚举规则。

本文件精确复现这两层，用于对比实验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Set


@dataclass
class CCViolation:
    shot_id: int
    rule: str
    message: str
    pass_name: str  # "pass1" | "pass2"


# ── Pass 1: 约束满足（四源并集 → 文本成员判定）────────────────────────

def cc_pass1_check(shot_prompt: str, required_facts: List[str]) -> List[CCViolation]:
    """Cinematic Compiler Pass 1：required_facts 必须出现在 shot_prompt 里。

    论文原文："these must appear in the compiled shot prompt text;
    missing ones are propagated in."
    匹配方式：子串包含（论文未指定归一化，按最宽松的子串匹配）。
    """
    violations = []
    prompt_lower = shot_prompt.lower()
    for fact in required_facts:
        if fact.lower() not in prompt_lower:
            violations.append(CCViolation(
                shot_id=0,  # 由调用方填
                rule="pass1_missing_fact",
                message=f"必需事实未出现在 prompt 中: {fact[:60]}",
                pass_name="pass1",
            ))
    return violations


# ── Pass 2: 冲突检测（4 条枚举规则）──────────────────────────────────

def cc_pass2_check(
    shots: List[dict],
    characters: Dict[str, dict],
    locations: Dict[str, dict],
    props: Dict[str, dict],
) -> List[CCViolation]:
    """Cinematic Compiler Pass 2：4 条手写冲突规则。

    规则来源（论文 §3 + §5.2）：
    1. weather vs locked location
    2. costume vs locked wardrobe with no change beat
    3. identity-orientation（固定身份标记被要求出现在对侧）
    4. prop-state（道具被毁后又被要求完好）

    注意：论文承认 "7 briefs bounds rather than eliminates the risk
    that our taxonomy misses classes"。
    """
    violations = []

    for i, shot in enumerate(shots):
        sid = shot.get("id", i + 1)
        loc_id = shot.get("location_id", "")
        loc = locations.get(loc_id, {})
        prompt = shot.get("action", "") + " " + " ".join(shot.get("must_preserve", []))
        prompt_lower = prompt.lower()

        # Rule 1: weather vs locked location
        # 如果地点锁定了天气（如 "indoor"），prompt 里不得出现矛盾天气
        locked_weather = loc.get("weather", "")
        if locked_weather:
            weather_conflicts = {
                "indoor": ["rain", "snow", "storm", "outdoor"],
                "sunny": ["rain", "storm", "snow", "dark"],
                "night": ["sunlight", "bright daylight", "noon"],
            }
            for conflict in weather_conflicts.get(locked_weather.lower(), []):
                if conflict in prompt_lower:
                    violations.append(CCViolation(
                        sid, "pass2_weather_location",
                        f"天气 '{conflict}' 与锁定地点天气 '{locked_weather}' 矛盾",
                        "pass2",
                    ))

        # Rule 2: costume vs locked wardrobe (no change beat)
        # 如果角色服装锁定，prompt 里不得出现不同服装描述
        for cid in shot.get("characters", []):
            char = characters.get(cid, {})
            locked_costume = char.get("costume", "")
            if locked_costume and not shot.get("costume_change", False):
                # 简单检查：prompt 里是否出现了与锁定服装矛盾的颜色/款式词
                # （Cinematic Compiler 用的是子串匹配，这里复现同样的粒度）
                costume_words = set(locked_costume.lower().split())
                # 检查是否有明显矛盾（如 locked="red dress" 但 prompt 含 "blue suit"）
                conflict_patterns = [
                    (r"\b(blue|green|yellow|black|white)\s+(suit|dress|shirt|jacket)\b",
                     lambda m: m.group(0) not in locked_costume.lower()),
                ]
                for pat, cond in conflict_patterns:
                    for m in re.finditer(pat, prompt_lower):
                        if cond(m):
                            violations.append(CCViolation(
                                sid, "pass2_costume_wardrobe",
                                f"服装 '{m.group(0)}' 与锁定服装 '{locked_costume}' 矛盾（无换装 beat）",
                                "pass2",
                            ))

        # Rule 3: identity-orientation
        # 固定身份标记（如 "scar on left cheek"）不得被要求出现在对侧
        for cid in shot.get("characters", []):
            char = characters.get(cid, {})
            markers = char.get("identity_markers", [])
            for marker in markers:
                # 检查左右矛盾
                if "left" in marker.lower():
                    opposite = marker.lower().replace("left", "right")
                    if opposite in prompt_lower:
                        violations.append(CCViolation(
                            sid, "pass2_identity_orientation",
                            f"身份标记 '{marker}' 被要求出现在对侧",
                            "pass2",
                        ))
                elif "right" in marker.lower():
                    opposite = marker.lower().replace("right", "left")
                    if opposite in prompt_lower:
                        violations.append(CCViolation(
                            sid, "pass2_identity_orientation",
                            f"身份标记 '{marker}' 被要求出现在对侧",
                            "pass2",
                        ))

        # Rule 4: prop-state (destroyed then intact)
        # 如果道具在前序镜头被毁，后续不得要求完好
        for pid in shot.get("props", []):
            prop = props.get(pid, {})
            destroyed_at = prop.get("destroyed_at_shot")
            if destroyed_at is not None and sid > destroyed_at:
                intact_words = ["intact", "undamaged", "whole", "pristine", "完好"]
                for w in intact_words:
                    if w in prompt_lower:
                        violations.append(CCViolation(
                            sid, "pass2_prop_state",
                            f"道具 {pid} 在 shot {destroyed_at} 已毁，但 shot {sid} 要求 '{w}'",
                            "pass2",
                        ))

    return violations


# ── 组合入口 ──────────────────────────────────────────────────────────

def cinematic_compiler_check(
    shots: List[dict],
    characters: Dict[str, dict],
    locations: Dict[str, dict],
    props: Dict[str, dict],
    compiled_prompts: Dict[int, str],
    required_facts: Dict[int, List[str]],
) -> List[CCViolation]:
    """完整的 Cinematic Compiler 检查（Pass 1 + Pass 2）。"""
    all_v = []

    # Pass 1
    for sid, facts in required_facts.items():
        prompt = compiled_prompts.get(sid, "")
        vs = cc_pass1_check(prompt, facts)
        for v in vs:
            v.shot_id = sid
        all_v.extend(vs)

    # Pass 2
    all_v.extend(cc_pass2_check(shots, characters, locations, props))

    return all_v
