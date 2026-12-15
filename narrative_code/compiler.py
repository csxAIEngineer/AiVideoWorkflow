"""确定性编译器：NarrativeCode → 投喂稿。

无 LLM。纯模板渲染 + 约束传播 + 链切决策。
输出格式对齐现有 Agents/workers/feed 的 H3 四段式。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .schema import (
    NarrativeCode,
    ReferenceMode,
    Shot,
    TransitionType,
)


@dataclass
class FeedUnit:
    """一个投喂单元（对应一次 API 调用）。"""
    index: int
    shots: List[Shot]
    duration: float
    reference_mode: ReferenceMode
    reference_ids: List[str]       # 角色/场景/道具 id
    prompt_text: str               # 编译后的完整 prompt
    tail_frame_from: Optional[int] = None  # 链式：上一单元的 index


@dataclass
class FeedPackage:
    """完整投喂稿包。"""
    title: str
    style: str
    units: List[FeedUnit]
    total_duration: float
    violations: List[str] = field(default_factory=list)


# ── 主入口 ────────────────────────────────────────────────────────────

def compile_to_feed(
    code: NarrativeCode,
    route: str = "h3",
    max_unit_duration: float = 15.0,
) -> FeedPackage:
    """把 NarrativeCode 编译成投喂稿包。

    route: "h3" | "wan3" — 决定输出格式与时长上限。
    max_unit_duration: 单元时长上限（H3=15s, Wan3=30s）。
    """
    # 1. 约束传播：把 must_preserve 展开到每个 shot
    propagated = _propagate_constraints(code)

    # 2. 链切决策：从 transition + location 推导 reference_mode
    decisions = _decide_references(propagated)

    # 3. 单元打包：按 max_unit_duration 分组
    groups = _pack_units(propagated, max_unit_duration)

    # 4. 渲染每个单元的 prompt
    units = []
    for gi, group in enumerate(groups):
        ref_mode, ref_ids, tail_from = decisions[gi]
        prompt = _render_unit(code, group, ref_mode, ref_ids, route)
        units.append(FeedUnit(
            index=gi + 1,
            shots=group,
            duration=sum(s.duration for s in group),
            reference_mode=ref_mode,
            reference_ids=ref_ids,
            prompt_text=prompt,
            tail_frame_from=tail_from,
        ))

    return FeedPackage(
        title=code.title,
        style=code.style,
        units=units,
        total_duration=sum(s.duration for s in code.shots),
    )


# ── 约束传播 ──────────────────────────────────────────────────────────

def _propagate_constraints(code: NarrativeCode) -> NarrativeCode:
    """把角色 appearance、道具描述、地点描述传播到每个 shot 的 must_preserve。

    这是 Cinematic Compiler 的"四源并集"的确定性版本：
    不是让 LLM 记住要写什么，而是编译器自动注入。
    """
    char_map = {c.id: c for c in code.characters}
    prop_map = {p.id: p for p in code.props}
    loc_map = {l.id: l for l in code.locations}

    new_shots = []
    for s in code.shots:
        facts = list(s.must_preserve)  # 保留用户显式声明的

        # 角色外貌（全片不变量）
        for cid in s.characters:
            c = char_map.get(cid)
            if c:
                facts.append(f"{c.name}: {c.appearance}")

        # 道具描述
        for pid in s.props:
            p = prop_map.get(pid)
            if p and p.description:
                facts.append(f"{p.name}: {p.description}")

        # 地点描述
        loc = loc_map.get(s.location_id)
        if loc and loc.description:
            facts.append(f"Location [{loc.name}]: {loc.description}")

        new_shots.append(s.model_copy(update={"must_preserve": facts}))

    return code.model_copy(update={"shots": new_shots})


# ── 链切决策 ──────────────────────────────────────────────────────────

def _decide_references(
    code: NarrativeCode,
) -> List[tuple]:
    """对每个单元决定 reference_mode。

    规则（对齐 continuity-policy.md 决策树）：
    - 第一单元：CHARACTER（角色定妆）
    - CONTINUOUS 转场：TAIL_FRAME（链式续演）
    - HARD_CUT + 换地点：SCENE 或 STANDING_LAYOUT
    - HARD_CUT + 同地点：CHARACTER
    """
    groups = _pack_units(code, 15.0)
    decisions = []
    prev_location = None

    for gi, group in enumerate(groups):
        first_shot = group[0]
        if gi == 0:
            mode = ReferenceMode.CHARACTER
            ref_ids = list(first_shot.characters)
            tail_from = None
        elif first_shot.transition == TransitionType.CONTINUOUS:
            mode = ReferenceMode.TAIL_FRAME
            ref_ids = list(first_shot.characters)
            tail_from = gi  # 上一单元 index (1-based)
        elif first_shot.location_id != prev_location:
            mode = ReferenceMode.SCENE
            ref_ids = [first_shot.location_id] + list(first_shot.characters)
            tail_from = None
        else:
            mode = ReferenceMode.CHARACTER
            ref_ids = list(first_shot.characters)
            tail_from = None

        decisions.append((mode, ref_ids, tail_from))
        prev_location = group[-1].location_id

    return decisions


# ── 单元打包 ──────────────────────────────────────────────────────────

def _pack_units(
    code: NarrativeCode,
    max_duration: float,
) -> List[List[Shot]]:
    """按 max_duration 贪心分组。HARD_CUT 处强制断开。"""
    groups: List[List[Shot]] = []
    current: List[Shot] = []
    current_dur = 0.0

    for i, s in enumerate(code.shots):
        # HARD_CUT 强制新单元
        if i > 0 and s.transition == TransitionType.HARD_CUT and current:
            groups.append(current)
            current = []
            current_dur = 0.0

        if current_dur + s.duration > max_duration and current:
            groups.append(current)
            current = []
            current_dur = 0.0

        current.append(s)
        current_dur += s.duration

    if current:
        groups.append(current)

    return groups


# ── Prompt 渲染 ───────────────────────────────────────────────────────

def _render_unit(
    code: NarrativeCode,
    shots: List[Shot],
    ref_mode: ReferenceMode,
    ref_ids: List[str],
    route: str,
) -> str:
    """渲染一个单元的完整 prompt。H3 四段式。"""
    char_map = {c.id: c for c in code.characters}
    loc_map = {l.id: l for l in code.locations}

    lines = []

    # ── subject_definitions ──
    lines.append("subject_definitions:")
    seen_chars = set()
    for s in shots:
        for cid in s.characters:
            if cid not in seen_chars:
                c = char_map.get(cid)
                if c:
                    lines.append(f"  {c.name}: {c.appearance}")
                    if c.voice:
                        lines.append(f"    voice: {c.voice}")
                    seen_chars.add(cid)
    for s in shots:
        loc = loc_map.get(s.location_id)
        if loc and loc.name not in seen_chars:
            lines.append(f"  {loc.name}: {loc.description or loc.name}")
            seen_chars.add(loc.name)

    # ── detailed_description ──
    lines.append("")
    lines.append("detailed_description:")
    elapsed = 0.0
    for si, s in enumerate(shots, 1):
        start = elapsed
        end = elapsed + s.duration
        lines.append(
            f"  分镜{si}（{_fmt_tc(start)}-{_fmt_tc(end)}）："
        )
        # 画面动作
        lines.append(f"    {s.action}")
        # must_preserve 事实（编译期传播的）
        for fact in s.must_preserve:
            lines.append(f"    [preserve] {fact}")
        # 对白
        if s.dialogue:
            speaker = _find_speaker(s, char_map)
            lines.append(f'    {speaker}说："{s.dialogue}"')
        else:
            lines.append("    无台词")
        elapsed = end

    # ── overall_soundscape ──
    lines.append("")
    lines.append("overall_soundscape:")
    lines.append("  Ambient sound matching the scene environment.")

    # ── non_diegetic_music ──
    lines.append("")
    lines.append("non_diegetic_music:")
    lines.append(f"  {code.style}")

    # ── 参考图绑定指令 ──
    lines.append("")
    lines.append(f"[reference_mode: {ref_mode.value}]")
    if ref_ids:
        lines.append(f"[reference_ids: {', '.join(ref_ids)}]")

    return "\n".join(lines)


def _fmt_tc(seconds: float) -> str:
    """秒 → MM:SS.mmm"""
    total_ms = int(round(seconds * 1000))
    minutes, rem = divmod(total_ms, 60000)
    secs, millis = divmod(rem, 1000)
    return f"{minutes:02d}:{secs:02d}.{millis:03d}"


def _find_speaker(shot: Shot, char_map: dict) -> str:
    """找对白说话人（取第一个出场角色）。"""
    for cid in shot.characters:
        c = char_map.get(cid)
        if c:
            return c.name
    return "旁白"
