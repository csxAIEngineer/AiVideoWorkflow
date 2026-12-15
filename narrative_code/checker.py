"""确定性检查器。纯规则，无 LLM。

检查 NarrativeCode 的结构合法性与跨镜头约束。
返回 Violation 列表；空列表 = 全部通过。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List

from .schema import NarrativeCode, TransitionType


@dataclass
class Violation:
    shot_id: int          # 0 = 全局
    rule: str             # 规则名
    message: str          # 人可读描述
    severity: str = "error"  # error / warning


def check(code: NarrativeCode) -> List[Violation]:
    """对 NarrativeCode 做全部确定性检查。"""
    v: List[Violation] = []
    v += _check_schema_refs(code)
    v += _check_duration(code)
    v += _check_dialogue_speed(code)
    v += _check_adjacent_characters(code)
    v += _check_costume_invariant(code)
    v += _check_state_transitions(code)
    v += _check_transition_continuity(code)
    v += _check_constraints(code)
    v += _check_prop_state(code)
    v += _check_weather(code)
    v += _check_identity_markers(code)
    return v


# ── 各规则 ────────────────────────────────────────────────────────────

def _check_schema_refs(code: NarrativeCode) -> List[Violation]:
    """引用完整性：角色、道具、地点必须已定义。"""
    out = []
    char_ids = {c.id for c in code.characters}
    prop_ids = {p.id for p in code.props}
    loc_ids = {l.id for l in code.locations}
    for s in code.shots:
        for cid in s.characters:
            if cid not in char_ids:
                out.append(Violation(s.id, "char_ref_missing",
                                     f"角色 '{cid}' 未在 characters 中定义"))
        for pid in s.props:
            if pid not in prop_ids:
                out.append(Violation(s.id, "prop_ref_missing",
                                     f"道具 '{pid}' 未在 props 中定义"))
        if s.location_id not in loc_ids:
            out.append(Violation(s.id, "location_ref_missing",
                                 f"地点 '{s.location_id}' 未在 locations 中定义"))
    return out


def _check_duration(code: NarrativeCode) -> List[Violation]:
    """每镜 ≤15s（H3 上限）；总时长合理。"""
    out = []
    for s in code.shots:
        if s.duration > 15:
            out.append(Violation(s.id, "duration_max", f"时长 {s.duration}s 超过 H3 上限 15s"))
        if s.duration < 2:
            out.append(Violation(s.id, "duration_min", f"时长 {s.duration}s 过短（<2s）", "warning"))
    total = sum(s.duration for s in code.shots)
    if total > 120:
        out.append(Violation(0, "total_duration", f"总时长 {total}s 超过 120s", "warning"))
    return out


def _check_dialogue_speed(code: NarrativeCode) -> List[Violation]:
    """对白字数 ≤ duration × 4（约 4 字/秒）。"""
    out = []
    for s in code.shots:
        if not s.dialogue:
            continue
        limit = int(s.duration * 4)
        if len(s.dialogue) > limit:
            out.append(Violation(
                s.id, "dialogue_speed",
                f"对白 {len(s.dialogue)} 字 > {s.duration}s × 4 = {limit} 字上限",
            ))
    return out


def _check_adjacent_characters(code: NarrativeCode) -> List[Violation]:
    """相邻镜头不得出现同一角色（MAViS 硬约束）。
    旁白提到不算；只有 characters 字段算。

    豁免：CONTINUOUS 转场（同场景连续动作）允许同角色——
    这是叙事必需，MAViS 的规则是为 T2I+I2V 背景一致性设计的，
    不适用于链式续演的连续动作序列。
    """
    out = []
    for i in range(1, len(code.shots)):
        prev, cur = code.shots[i - 1], code.shots[i]
        # CONTINUOUS 转场豁免
        if cur.transition == TransitionType.CONTINUOUS:
            continue
        overlap = set(prev.characters) & set(cur.characters)
        if overlap:
            out.append(Violation(
                cur.id, "adjacent_same_char",
                f"与上一镜共享角色 {overlap}（HARD_CUT 相邻镜头同角色，注意背景一致性）",
                severity="warning",
            ))
    return out


def _check_costume_invariant(code: NarrativeCode) -> List[Violation]:
    """标记 costume_invariant=True 的角色，其服装不得在后续镜头被改写。

    检查 must_preserve 和 action 里是否出现与锁定 appearance 矛盾的服装描述。
    方法：提取锁定 appearance 里的颜色+服装词组合，检查后续镜头是否出现不同组合。
    """
    out = []
    # 服装词表
    garment_words = r"(suit|dress|shirt|jacket|hoodie|coat|pants|jeans|skirt|blouse|sweater|uniform)"
    color_words = r"(red|blue|green|yellow|black|white|brown|grey|gray|pink|purple|orange|navy|beige|khaki)"
    pattern = re.compile(rf"\b({color_words})\s+({garment_words})\b", re.IGNORECASE)

    for char in code.characters:
        if not char.costume_invariant:
            continue
        # 提取锁定服装组合
        locked_combos = set()
        for m in pattern.finditer(char.appearance):
            locked_combos.add((m.group(1).lower(), m.group(2).lower()))
        if not locked_combos:
            continue

        for s in code.shots:
            if char.id not in s.characters:
                continue
            text = s.action + " " + " ".join(s.must_preserve)
            for m in pattern.finditer(text):
                combo = (m.group(1).lower(), m.group(2).lower())
                # 同一种服装但颜色不同 → 矛盾
                for lc, lg in locked_combos:
                    if combo[1] == lg and combo[0] != lc:
                        out.append(Violation(
                            s.id, "costume_change",
                            f"角色 {char.name} 服装从 '{lc} {lg}' 变为 '{combo[0]} {combo[1]}'（costume_invariant=True）",
                        ))
                    # 不同服装类型也算矛盾（如 hoodie → suit）
                    elif combo[1] != lg and combo[0] != lc:
                        out.append(Violation(
                            s.id, "costume_change",
                            f"角色 {char.name} 服装从 '{lc} {lg}' 变为 '{combo[0]} {combo[1]}'（costume_invariant=True）",
                        ))
    return out


def _check_state_transitions(code: NarrativeCode) -> List[Violation]:
    """状态转移合法性：
    1. at_shot 必须存在
    2. cause_shot（若有）必须 < at_shot
    3. 同一实体不得在同一镜有两个矛盾转移
    """
    out = []
    shot_ids = {s.id for s in code.shots}
    seen = {}  # (entity_id, at_shot) → transition
    for t in code.transitions:
        if t.at_shot not in shot_ids:
            out.append(Violation(t.at_shot, "transition_shot_missing",
                                 f"状态转移 at_shot={t.at_shot} 不存在"))
        if t.cause_shot is not None:
            if t.cause_shot >= t.at_shot:
                out.append(Violation(t.at_shot, "transition_cause_order",
                                     f"cause_shot={t.cause_shot} 必须 < at_shot={t.at_shot}"))
            if t.cause_shot not in shot_ids:
                out.append(Violation(t.at_shot, "transition_cause_missing",
                                     f"cause_shot={t.cause_shot} 不存在"))
        key = (t.entity_id, t.at_shot)
        if key in seen:
            out.append(Violation(t.at_shot, "transition_conflict",
                                 f"实体 {t.entity_id} 在 shot {t.at_shot} 有重复转移"))
        seen[key] = t
    return out


def _check_transition_continuity(code: NarrativeCode) -> List[Violation]:
    """链/切一致性：
    - CONTINUOUS 转场要求前后镜同 location
    - HARD_CUT 允许换 location
    - 第一镜必须是 HARD_CUT 或 NONE（无前序）
    """
    out = []
    for i, s in enumerate(code.shots):
        if i == 0:
            if s.transition == TransitionType.CONTINUOUS:
                out.append(Violation(s.id, "first_shot_continuous",
                                     "第一镜不能是 CONTINUOUS（无前序尾帧）"))
            continue
        prev = code.shots[i - 1]
        if s.transition == TransitionType.CONTINUOUS:
            if s.location_id != prev.location_id:
                out.append(Violation(
                    s.id, "continuous_location_mismatch",
                    f"CONTINUOUS 转场但地点从 {prev.location_id} 变为 {s.location_id}",
                ))
    return out


def _check_constraints(code: NarrativeCode) -> List[Violation]:
    """用户声明的跨镜头约束。"""
    out = []
    shot_ids = {s.id for s in code.shots}
    for c in code.constraints:
        for sid in c.shots:
            if sid not in shot_ids:
                out.append(Violation(sid, "constraint_shot_missing",
                                     f"约束 {c.kind} 引用了不存在的 shot {sid}"))
    return out


# ── 新增：语义级检查（对齐 Cinematic Compiler Pass 2）─────────────────

_DESTROY_WORDS = re.compile(
    r"\b(shatter|break|destroy|smash|crack|snap|tear|rip|burn|melt|explode|collapse)\w*\b",
    re.IGNORECASE,
)
_INTACT_WORDS = re.compile(
    r"\b(intact|undamaged|whole|pristine|unbroken|完好|无损)\b",
    re.IGNORECASE,
)


def _check_prop_state(code: NarrativeCode) -> List[Violation]:
    """道具被毁后不得要求完好。

    扫描 action 里的破坏动词，记录 destroyed_at_shot；
    后续镜头的 must_preserve / action 里不得出现 intact 类词。
    """
    out = []
    destroyed: dict[str, int] = {}  # prop_id → shot_id

    for s in code.shots:
        # 检测破坏事件
        for pid in s.props:
            if _DESTROY_WORDS.search(s.action):
                if pid not in destroyed:
                    destroyed[pid] = s.id

        # 检测完好要求
        text = s.action + " " + " ".join(s.must_preserve)
        for pid in s.props:
            if pid in destroyed and s.id > destroyed[pid]:
                if _INTACT_WORDS.search(text):
                    out.append(Violation(
                        s.id, "prop_destroyed_intact",
                        f"道具 '{pid}' 在 shot {destroyed[pid]} 已毁，"
                        f"但 shot {s.id} 要求完好",
                    ))
    return out


_WEATHER_CONFLICTS = {
    "indoor": ["rain", "snow", "storm", "outdoor", "downpour"],
    "sunny": ["rain", "storm", "snow", "dark", "overcast"],
    "night": ["sunlight", "bright daylight", "noon", "midday"],
    "rainy": ["sunny", "clear sky", "dry"],
}


def _check_weather(code: NarrativeCode) -> List[Violation]:
    """天气与锁定地点矛盾。

    从 location.description 提取天气/室内外属性，
    检查 shot.action 里是否出现矛盾天气词。
    """
    out = []
    loc_weather: dict[str, str] = {}
    for loc in code.locations:
        desc = loc.description.lower()
        if any(w in desc for w in ["indoor", "shelter", "interior", "inside"]):
            loc_weather[loc.id] = "indoor"
        elif any(w in desc for w in ["sunny", "sunlit", "bright daylight"]):
            loc_weather[loc.id] = "sunny"
        elif any(w in desc for w in ["night", "dark", "moonlit"]):
            loc_weather[loc.id] = "night"
        elif any(w in desc for w in ["rain", "rainy", "wet"]):
            loc_weather[loc.id] = "rainy"

    for s in code.shots:
        weather = loc_weather.get(s.location_id)
        if not weather:
            continue
        conflicts = _WEATHER_CONFLICTS.get(weather, [])
        action_lower = s.action.lower()
        for conflict in conflicts:
            if conflict in action_lower:
                out.append(Violation(
                    s.id, "weather_location_conflict",
                    f"天气 '{conflict}' 与地点 '{s.location_id}' 的锁定属性 '{weather}' 矛盾",
                ))
    return out


_SIDE_PATTERN = re.compile(
    r"\b(scar|mark|tattoo|birthmark|mole|bruise|cut)\s+on\s+(left|right)\s+(\w+)",
    re.IGNORECASE,
)


def _check_identity_markers(code: NarrativeCode) -> List[Violation]:
    """身份标记左右反转。

    从 character.appearance 提取 "scar on left cheek" 类标记，
    检查后续镜头的 must_preserve / action 里是否出现对侧版本。
    """
    out = []
    # 提取每个角色的身份标记
    char_markers: dict[str, list[tuple[str, str, str]]] = {}  # cid → [(type, side, body)]
    for c in code.characters:
        markers = []
        for m in _SIDE_PATTERN.finditer(c.appearance):
            markers.append((m.group(1).lower(), m.group(2).lower(), m.group(3).lower()))
        if markers:
            char_markers[c.id] = markers

    for s in code.shots:
        text = s.action + " " + " ".join(s.must_preserve)
        for cid in s.characters:
            if cid not in char_markers:
                continue
            for mark_type, side, body in char_markers[cid]:
                opposite = "right" if side == "left" else "left"
                # 检查对侧标记是否出现
                opposite_pattern = re.compile(
                    rf"\b{mark_type}\s+on\s+{opposite}\s+{body}\b",
                    re.IGNORECASE,
                )
                if opposite_pattern.search(text):
                    out.append(Violation(
                        s.id, "identity_orientation",
                        f"角色 {cid} 的身份标记 '{mark_type} on {side} {body}' "
                        f"被要求出现在对侧 ({opposite})",
                    ))
    return out
