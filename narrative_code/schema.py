"""类型化叙事代码 schema。

LLM 的职责收窄为：构造一个 NarrativeCode 对象。
所有约束传播、状态检查、链切决策、骨架渲染都是确定性函数。
"""

from __future__ import annotations

from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


# ── 枚举 ──────────────────────────────────────────────────────────────

class TransitionType(str, Enum):
    """镜头间的转场类型。决定链/切策略。"""
    CONTINUOUS = "continuous"      # 同场景连续动作 → tail-frame 链式
    HARD_CUT = "hard_cut"          # 换场景/时间跳跃 → 硬切 + 参考图
    DISSOLVE = "dissolve"          # 叠化（情绪过渡）


class ReferenceMode(str, Enum):
    """投喂稿的参考图绑定模式。"""
    TAIL_FRAME = "tail_frame"      # 上一镜尾帧作首帧（链式续演）
    CHARACTER = "character"        # 角色定妆图
    SCENE = "scene"                # 场景全景图
    STANDING_LAYOUT = "standing_layout"  # 站位图（空间重锚定）
    NONE = "none"                  # 纯文本


# ── 实体 ──────────────────────────────────────────────────────────────

class Character(BaseModel):
    """角色定义。appearance 是全片不变量。"""
    id: str = Field(..., pattern=r"^[A-Za-z0-9_]{1,40}$")
    name: str
    appearance: str = Field(..., min_length=5, description="英文外貌描述，全片锁定")
    voice: str = Field("", description="英文声线描述")
    costume_invariant: bool = Field(True, description="服装是否全片不可变")


class Prop(BaseModel):
    """关键道具。"""
    id: str = Field(..., pattern=r"^[A-Za-z0-9_]{1,40}$")
    name: str
    description: str = ""


class Location(BaseModel):
    """场景地点。"""
    id: str = Field(..., pattern=r"^[A-Za-z0-9_]{1,40}$")
    name: str
    description: str = ""


# ── 状态转移 ──────────────────────────────────────────────────────────

class StateTransition(BaseModel):
    """实体状态变化。编译期可判定合法性。"""
    entity_id: str
    from_state: str
    to_state: str
    at_shot: int = Field(..., ge=1, description="在第几镜发生")
    cause_shot: Optional[int] = Field(None, ge=1, description="因果前置镜头")

    @field_validator("to_state")
    @classmethod
    def states_differ(cls, v: str, info) -> str:
        if v == info.data.get("from_state"):
            raise ValueError("from_state 与 to_state 不能相同")
        return v


# ── 镜头 ──────────────────────────────────────────────────────────────

class Shot(BaseModel):
    """单个镜头。duration 单位秒。"""
    id: int = Field(..., ge=1)
    scene_id: str
    location_id: str
    characters: List[str] = Field(default_factory=list, description="出场角色 id")
    props: List[str] = Field(default_factory=list, description="出场道具 id")
    action: str = Field(..., min_length=3, description="画面动作描述")
    dialogue: str = Field("", description="对白原文（逐字保留）")
    duration: float = Field(..., gt=0, le=15, description="秒，H3 上限 15")
    transition: TransitionType = TransitionType.CONTINUOUS
    must_preserve: List[str] = Field(
        default_factory=list,
        description="必须出现在画面里的事实（编译期传播到 prompt）",
    )

    @field_validator("dialogue")
    @classmethod
    def dialogue_length(cls, v: str, info) -> str:
        if not v:
            return v
        dur = info.data.get("duration", 5)
        # 中文按字数（~4字/秒），英文按词数（~2.5词/秒）
        cjk_count = sum(1 for c in v if '\u4e00' <= c <= '\u9fff')
        if cjk_count > len(v) * 0.3:
            # 主要是中文
            limit = int(dur * 4)
            if len(v) > limit:
                raise ValueError(f"对白 {len(v)} 字超过 {dur}s 的语速上限 {limit} 字")
        else:
            # 主要是英文：按词数
            word_count = len(v.split())
            limit = int(dur * 2.5)
            if word_count > limit:
                raise ValueError(f"对白 {word_count} 词超过 {dur}s 的语速上限 {limit} 词")
        return v


# ── 跨镜头约束 ────────────────────────────────────────────────────────

class Constraint(BaseModel):
    """跨镜头不变量。编译期检查。"""
    kind: str = Field(..., description="约束类型：costume_lock / prop_ownership / no_adjacent_same_char / ...")
    entity_id: str = ""
    shots: List[int] = Field(default_factory=list, description="涉及的镜头 id")
    rule: str = Field(..., description="约束的自然语言描述（供审计）")


# ── 顶层 ──────────────────────────────────────────────────────────────

class NarrativeCode(BaseModel):
    """可执行叙事代码。LLM 生成此对象，编译器消费此对象。"""
    title: str
    style: str = Field(..., min_length=3, description="画风锁定句")
    characters: List[Character]
    props: List[Prop] = Field(default_factory=list)
    locations: List[Location]
    shots: List[Shot]
    transitions: List[StateTransition] = Field(default_factory=list)
    constraints: List[Constraint] = Field(default_factory=list)

    @field_validator("shots")
    @classmethod
    def shots_sequential(cls, v: List[Shot]) -> List[Shot]:
        ids = [s.id for s in v]
        if ids != list(range(1, len(v) + 1)):
            raise ValueError("shot id 必须从 1 开始连续递增")
        return v

    @field_validator("shots")
    @classmethod
    def refs_exist(cls, v: List[Shot], info) -> List[Shot]:
        chars = {c.id for c in info.data.get("characters", [])}
        locs = {l.id for l in info.data.get("locations", [])}
        props = {p.id for p in info.data.get("props", [])}
        for s in v:
            for cid in s.characters:
                if cid not in chars:
                    raise ValueError(f"shot {s.id}: 角色 {cid} 未定义")
            if s.location_id not in locs:
                raise ValueError(f"shot {s.id}: 地点 {s.location_id} 未定义")
            for pid in s.props:
                if pid not in props:
                    raise ValueError(f"shot {s.id}: 道具 {pid} 未定义")
        return v
