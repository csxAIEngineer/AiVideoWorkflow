#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pack_resolver.py · RoutePack × SkillModule 解析器（P0：只读不接线）。

设计稿：``docs/route-pack-skill-schema.md``（schema、解析算法、lint 规则、分期均以其为准）。

P0 契约
------
* **只新增，不接线**：本模块不被 ``slice_context.py`` / ``AI/skills/registry.py`` / ``end/*``
  引用，仓库行为零变化；它是后续分期（P1 起）的替换目标。
* **零项目依赖**：只用标准库；不 import ``end``/``AI``/``locks``，避免成环。
* **优雅降级**：14 份 ``SKILL.json`` 由并行 agent 编写中。缺 manifest 时
  ``load_manifests()`` 跳过该门、``lint()`` 报「缺 manifest」而不是抛异常。

派生量不入库（本期改动）
-----------------------
``caps.seam_gate`` / ``caps.unit_is_film`` / ``limits.pack_target`` / ``ui.duration_presets``
（连同 ``slots.seam_gate`` 这类复制品）已从 ``config/route_packs.json`` 删除：它们是
「路线单段上限 × 项目成片总时长」的函数，写死就会与现网推导打架（实测 wan3-30 原写
``seam_gate=multi``，而 ``locks.py:257-262`` 的 ``seam_needed`` 对 30 秒项目算 ``30/30=1``，
本不该弹段缝锁）。唯一读者是 ``derive_pack_facts()``；它的输出挂在合并态的 ``facts``
命名空间下，所以 ``from: "facts.seam_gate"`` 与 ``limits.*`` / ``caps.*`` 走同一个
``_lookup`` 路径解析，旧死路径 ``caps.seam_gate`` 则按尾段名回落到派生值——都没有特例分支。
``resolve_slots()`` 因此多了 ``total_seconds`` 形参；``render_capability_card()`` 用它渲染
给大模型读的事实卡。数据里再出现这四个键名 = ``lint()`` 报「派生量残留」。

公开 API（签名已冻结）
---------------------
``PackError`` / ``SKILL_ROOT`` / ``PACKS_PATH`` / ``ROOTS`` / ``split_ref`` / ``ref_path`` /
``ref_abs`` / ``ref_exists`` / ``ref_text`` / ``ref_owner`` / ``ref_display`` /
``to_suite_refs`` / ``to_display_refs`` / ``load_packs`` / ``pack_index`` /
``load_manifests`` / ``resolve_pack`` / ``resolve_files`` / ``resolve_slots`` /
``derive_pack_facts`` / ``render_capability_card`` /
``pack_for_locks`` / ``reverse_index`` / ``lint`` / ``render_index`` / ``digest``

路径引用与根表（roots）
----------------------
``config/route_packs.json`` 顶层的 ``roots`` 把「路径前缀 → 实际目录」做成数据，因为
``registry.LOCK_FILES`` 的 ``host/意图分析.md`` 这类原文**不在** ``SKILL_ROOT`` 下
（实体在 ``AI/skills/short-drama-director/host/``；设计稿 §12 第 1 条）。解析规则四条：

* **裸路径 = ``roots.suite``**（= ``SKILL_ROOT`` = ``registry.SUITE``）：现有 14 份
  ``SKILL.json`` 与 config 里全部路径原样可读，一个字都不必改。
* ``@<root>/<rel>`` → ``roots[<root>] / rel``；根名不在表里 → ``PackError``（未知根）。
* 遗留别名：裸 ``host/…`` ≡ ``@host/…``（与 ``registry._suite_path()`` 的隐式规则同形），
  不报错，但 ``lint_hints()`` 出提示建议改写规范形，便于以后收敛成一种拼法。
* 拒绝：绝对路径、含 ``..`` 的逃逸、``@/x``（空根名）、``@host``（无斜杠）→ ``PackError``。
  ``ref_exists()`` 同样**抛**，不把坏形态吞成 ``False``（否则越界引用会被洗白成一句「文件不存在」）；
  脏数据上要安全读就走 ``ref_text()``（它把 ``PackError`` 收成 ``None``）。

``resolve_files()`` 返回**规范形**（含 ``@host/`` 前缀，自描述、供 lint 与索引反查）；翻译是显式的一步：
接线 ``registry`` 用 ``to_suite_refs()``（``@host/x.md`` → ``host/x.md``、``@suite/x.md`` → 裸路径），
要把落点给人看用 ``to_display_refs()``（→ ``AI/skills/…``）。解析器不猜消费方的形态，
消费方也别指望解析器替它改。

两种装配模式（对齐 ``registry.suite_files()`` 的两副面孔）
---------------------------------------------------------
* **task-only**：``task ∈ lock|script|board|route`` 且**未显式给 stage** → 只装配 ``when`` 里带
  ``task`` 的边，任何带 stage 谓词的边（含没写 stage 的全阶段边）一律不命中。于是
  ``resolve_files("wan3-30", task="lock")`` 装出来就是 ``LOCK_FILES`` 那六条。
* **stage 装配**：给了 ``stage``（显式，或由 ``asset|storyboard|feed|qc`` 反推）→ 走阶段/轴边，
  task 边只在 ``task`` 显式相等时命中——**这是四条 task 边不打破 P0 等价矩阵的唯一保证**。
* 两者都不给 → 落 ``P3``（历史兼容位，等价现状 ``STAGE_FILES.get(stage, P3)``，P1 接线后应移除）。

装配语义速查
------------
* ``when``：值可为标量（eq）或数组（命中即真）；未写的轴 = 不限制；写了未知轴 → 抛
  （防拼错导致静默死边）。
* ``files``：条目含 ``/`` 或以 ``.md`` 结尾 → 相对 ``SKILL_ROOT`` 的字面路径（P0 写法，
  保证与 ``slice_context`` 逐条等价、可验证）；否则视为该门 manifest 的 ``files`` 键名。
  ``files: []`` = 该边只出 overlay；缺省不写 = 取该门 manifest 的全部原文。
* ``mode``：``append`` 追加 / ``prepend`` 置首（等价 ``files.insert(0, adapter)``）/
  ``replace`` 丢弃**同 stage** 已装配项（等价 ``slice_context.py:108-111`` 的 P4 收缩）/
  ``skip`` 显式下线并撤掉该门已装配项。
* 继承 ``inherits``：bindings 追加（父包在前、子包在后，同 ``order`` 亦然），
  ``limits/caps/ui/validator/slots`` 浅合并（子覆盖父）。
* 槽优先级：``binding.slots`` > ``pack.slots`` > ``manifest.slots[*].default`` > ``PackError``。
* ``requires``：任一被装上的门，其 ``requires`` 必须由 pack 的 ``limits/caps``（或 slots）
  满足，否则抛 ``PackError``——装不上，不静默降级。
"""

from __future__ import annotations

import hashlib
import json
import time
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent                    # 仓库根（真身在根级，理由同 root locks.py）
SKILL_ROOT = HERE / "AI" / "skills" / "manju-laoli-skill"  # 技能门的根目录（= roots 的默认根）
_REPO_ROOT = HERE
PACKS_PATH = _REPO_ROOT / "config" / "route_packs.json"
CATALOG_PATH = _REPO_ROOT / "config" / "video_catalog.json"
GATE_POLICY_PATH = _REPO_ROOT / "config" / "gate_policy.json"
INDEX_PATH = _REPO_ROOT / "docs" / "schema" / "pack-skill-index.md"

# ------------------------------------------------------------------ 根表（roots）
# 路径引用的落点从「一个写死的 SKILL_ROOT」变成 config 里的**表**。存在的理由（设计稿 §12 第 1 条）：
# ``registry.LOCK_FILES`` 里的 ``host/意图分析.md``、``host/意图补充.md`` 实体在
# ``AI/skills/short-drama-director/host/``，**不在 SKILL_ROOT 下**——没有第二第三个根，
# 这三张静态清单就根本表达不出来（要么改路径约定、要么把文件搬家，两条都会动现网）。
#
# 默认根必须是 ``suite``（= SKILL_ROOT = registry.SUITE）：现有 14 份 ``SKILL.json`` 与
# config 里全部裸路径因此**一个字都不改**（裸路径 = 默认根，见 ``split_ref``）。
SUITE_ROOT = "suite"                                      # 裸路径落点（= SKILL_ROOT）
LEGACY_HOST_ALIAS = "host"                                # 裸 ``host/…`` ≡ ``@host/…``
DEFAULT_ROOTS: Dict[str, Path] = {SUITE_ROOT: SKILL_ROOT}  # 缺表/坏表时的回落（不崩导入）
# 索引 §0 的自述表：根键 →（等价 registry 常量, 用法）。只影响文档渲染，不参与解析。
ROOTS_NOTES: Dict[str, Tuple[str, str]] = {
    SUITE_ROOT: ("``registry.SUITE``", "默认根：裸路径与 14 份 `SKILL.json` 的原文都落这里（`<gate>/…`）"),
    LEGACY_HOST_ALIAS: ("``registry.HOST``",
                        "`registry.LOCK_FILES` 的对话侧稿（`意图分析/意图补充/成稿.md`），不是技能门 → 走 overlay"),
    "skills": ("``registry.SKILLS``",
               "备用：跨门整路径写法（`AI/api.py` 里 `template_files()` 用的 `short-drama-director/host/意图分析.md`）"),
}
ABSOLUTE_REF_RE = re.compile(r"^[A-Za-z]:[\\/]")           # Windows 盘符形绝对路径

MANIFEST_NAME = "SKILL.json"
STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")
AXES = ("stage", "track", "source", "combat", "previs", "client", "task")
TASKS = ("lock", "script", "board", "route", "asset", "storyboard", "feed", "qc")
# AI/skills/registry.py:559-575：只有这四个 task 走 stage 切片，其余三条是静态清单。
TASK_BY_STAGE = {"P2": "asset", "P3": "storyboard", "P4": "feed", "P5": "qc"}
STAGE_BY_TASK = {v: k for k, v in TASK_BY_STAGE.items()}
# ``registry.suite_files()`` 的两副面孔：``lock|script|board|route`` **直接返回静态清单、完全不走
# stage**（``asset|storyboard|feed|qc`` 才反推 stage 去切片）。resolver 用同一个开关表达这件事：
# 只给 ``task``（不给 ``stage``）且 task 在这张表里 → **task-only 模式**，此时任何带 stage 谓词的边
# 都不命中（含没写 stage 的「全 stage 边」），装出来的就是那张清单本身。
STAGELESS_TASKS = ("lock", "script", "board", "route")
CLIENTS = ("basic", "pro", "mini")
MODES = ("append", "prepend", "replace", "skip")
PACK_STATUSES = ("base", "new", "active", "deprecated", "removed")
SHELLS = ("wan7", "h3_en4", "seedance7", "none")   # 设计稿 §3 的产出壳枚举
MERGE_KEYS = ("limits", "caps", "packing", "runtime", "ui", "validator", "slots", "cost", "protocol")
COPY_KEYS = ("version", "status", "clients", "tier", "alias_of", "notes")
SLOT_TOKEN_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
MD_SLOT_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_INDEXED_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)\[(\d+)\]$")
_DEPTH_KEY = "_inherit_depth"
_FROM_KEY = "_from_pack"

# ---- 派生量（derive_pack_facts）：这些数字**不入库**，由「路线单段上限 × 成片总时长」现推。
# 数据里再出现右边的旧键名（caps.seam_gate / caps.unit_is_film / limits.pack_target /
# ui.duration_presets，以及 slots.seam_gate 这类复制品）就是 lint 的「派生量残留」。
# 实测教训：wan3-30 原写 seam_gate=multi，而 locks.py:257-262 的 seam_needed 对 30 秒项目
# 算 30/30=1，本不该弹段缝锁——常量与现网推导打架，且永远是常量这一边静默骗人。
FACTS_NS = "facts"
DERIVED_KEYS = ("unit_min", "unit_max", "smart_duration", "pack_target",
                "unit_is_film", "seam_gate", "min_units", "tail_seconds")
REMOVED_DERIVED_FIELDS = ("seam_gate", "unit_is_film", "pack_target", "duration_presets")
SEAM_GATES = ("none", "single", "multi", "unknown")
# seam_gate 只有三种取值来自推导；"single" 是历史枚举，保留给 lint 判合法性用。
# derive 里**只把 seam_gate 灌进槽表**（P4 被 replace 后总控门不在场，程序侧仍要读它）；
# 其余派生键走 derive_pack_facts / render_capability_card 取，不塞进槽表——槽表形状一变，
# 现网读槽的代码就要跟着猜哪些键是新来的。
DERIVED_SLOT_NAMES = ("seam_gate",)

# ---- packing 块（切分裁决）：裁决权在写稿模型，DP 只是应急旁路。
PACKING_KEYS = ("prefer", "decider", "fallback", "max_repair", "escalate_to", "target_override")
PACKING_PREFER = ("fewest_units", "fill_target", "short_cuts")
PACKING_DECIDERS = ("model", "dp")
PACKING_FALLBACKS = ("dp", "none")          # decider=model 时的合法兜底；**没有 clamp/静默重切这一档**
PACKING_ESCALATIONS = ("storyboard", "feed", "none")
PACKING_REPAIR_RANGE = (0, 5)
# 返修上限**按端分档**：快出（fast）与精修（refine）不是一个数，写成标量就是给 Basic 纸面预算。
PACKING_REPAIR_SLOTS = ("fast", "refine")
# end/stage_runner.py:1352 的 REPAIR_LIMIT。本模块零项目依赖（不 import end/），所以在此放
# 一份带出处的常数，由测试侧 import end 交叉断言真值；改那边不改这里 = 测试红。
REPAIR_LIMIT_REFINE = 3
# config/gate_policy.json 里快出通道给自动返修的额度所在（fast[] → id=fast-stage-revise → budget.model）
GATE_REPAIR_RULE_ID = "fast-stage-revise"

# ---- runtime 块（运维事实）：见 config/route_packs.json 顶部 _comment 第 16 条。
# 为什么单开一块、不放 limits / caps / packing：
#   * ``limits.*`` 的读法是「厂商天花板 → 有效值 = min(天花板, 现网约束)」，读者是**提交前**的
#     校验与能力卡（docs/schema/route_packs.schema.md §7.1）。``render_max_wait_s`` 不是提交参数
#     的上限，拿它当 ceiling 校验就会去拦「45 秒的请求」这种荒谬结论；
#   * ``caps.*`` 是布尔/枚举**能力位**（能不能做），而"我们愿意替厂商盯着这一发多久"是策略数值，
#     把它塞进 caps 会让"能力"与"耐心"混在一张表里；
#   * ``packing.*`` 管的是**单元怎么切**（提交之前），这块管提交之后怎么等。
#   * 它也不是派生量：实测 5 秒 @480P = 92 秒、45 秒 @480P = 260 秒，等待时间对单段秒数**不成正比**
#     （92/5=18.4、260/45=5.8），任何 ``unit_max × 常数`` 的公式都会算错——派生层推导不出来，
#     所以必须按包登记（对照 §12 第 12 条那四个"派生量不入库"的键，理由正好相反）。
# 未登记的包 = 没有这条事实 = 继承 base 的默认档；**读不到包表**才由调用方落显式 fallback 并 WARNING。
RUNTIME_KEYS = ("render_max_wait_s", "query_rps")
RUNTIME_WAIT_KEY = "render_max_wait_s"
RUNTIME_RPS_KEY = "query_rps"

# ---- 切分手艺（能力卡用）：现网判据的常量副本，同样零 import、由测试交叉断言。
# locks.py:27 SEAM_OPTIONS（段缝四种接续手段）。
SEAM_OPTIONS = ("① 末帧定格承接", "② 换机位硬切", "③ 空镜过渡", "④ 技巧型转场")
# end/seam_ledger.py:393-395 needs_first_frame + Agents/workers/seam.py:62 对模型的原始指令：
# action_continuous 是 storyboard_skeleton.py:123 拆镜时由程序亲手造的标记，恰恰**批准**缝合，
# 不是「不可切的定格处」。除此之外一律用参考素材锁一致性。
FIRST_FRAME_CASES = ("连贯动作被拆开（action_continuous）", "一镜到底（oner）",
                     "单场超过本路线单段上限被拆开")

# ---- 能力卡（render_capability_card）：给大模型读的事实文本，禁止出现模型名 token。
CARD_MODEL_TOKENS = (r"(?<![a-z0-9])h3(?![a-z0-9])", r"(?<![a-z0-9])wan3(?![a-z0-9])",
                     r"(?<![a-z0-9])wan(?![a-z0-9])", r"(?<![a-z0-9])h6(?![a-z0-9])",
                     r"minimax", r"seedance", r"happywan", r"omniref", r"qwen", r"bailian",
                     r"jimeng", r"doubao", r"万相", r"即梦", r"快乐", r"豆包")
CARD_ALL_SECTIONS = (1, 2, 3, 4, 5, 6, 7)
CARD_SLIM_SECTIONS = (1, 2, 7)              # P1/P3 这类写稿阶段只要时长窗 + 配额 + 切分偏好
CARD_SECTIONS_BY_STAGE = {"P0": CARD_SLIM_SECTIONS, "P1": CARD_SLIM_SECTIONS,
                          "P2": CARD_SLIM_SECTIONS, "P3": CARD_SLIM_SECTIONS,
                          "P4": CARD_ALL_SECTIONS, "P5": CARD_ALL_SECTIONS}
# 卡片正文只讲「怎么写」：decider/fallback/escalate_to 这些系统名不进卡（它们是工程侧的兜底
# 路径，模型读到了也不会去调，只会学着在自己的正文里写这些词）。这三项改渲染进索引的「包外信息」。
CARD_PREFER_TEXT = {
    "fewest_units": "优先减少接缝：在能断的地方尽量少切",
    "fill_target": "优先把每段写满到目标长度，装不下再另起一段",
    "short_cuts": "宁可多切几段，也不要把一段顶到上限",
}
# 尾段短到什么程度算「该重排」：短于单段上限的三分之一（wan3-30 → 10 秒，95 秒片算出的 5 秒就中招）。
CARD_TAIL_SHORT_DIVISOR = 3
CARD_TAIL_SOURCE_TEXT = {
    "return_last_frame": "可取回本段尾帧图（无需本地抽帧），用作下一段首帧",
    "ffmpeg_extract": "尾帧要自己抽帧取（从上一段成片末帧截一张），用作下一段首帧",
}
CARD_EXTEND_TEXT = {
    "protocol_extend": "协议级续写（ratio 强制 adaptive、media 只能给参考视频、输入与输出都计费）",
    "tail_hint": "尾帧提示衔接（无协议级续写，靠上一段末帧写进下一段提示词）",
    "none": "没有续写手段：每段都是独立请求，只能靠参考素材维持一致性",
}
CARD_SAMPLE_TOTALS = (None, 45, 60)         # lint 抽样：能力卡必须在这三个总时长下都干净


class PackError(Exception):
    """路线包数据/装配错误。一律 fail closed，不静默降级。"""


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()


# --------------------------------------------------------------------- 载入

def _load_json(path: Path) -> Any:
    """读 JSON，坏一次就重读一次。

    为什么不是直接抛：活服务可能读到**别人正在写的半截文件**（实测：项目 813f56c83fe6
    在 agent 编辑 `config/route_packs.json` 的几百毫秒窗口里读到截断内容，
    报 `Expecting ',' delimiter: line 553` 并**把项目卡住**——而那份文件从头到尾是好的，
    git 与 HEAD 一字不差、事后 json.load 也正常）。

    这不是"容错掩盖错误"：真坏了（人或工具写坏了文件）重读一次照样坏，
    于是仍然抛同一句原话。只有**瞬时撕裂**会被这道重试吃掉。
    写侧的正解是原子替换（tmp + `os.replace`），但本仓库没有任何生产代码写这个文件，
    写它的是编辑器/agent，所以只能在读侧兜一手。
    """
    if not path.is_file():
        raise PackError("缺文件：%s" % path)
    last: ValueError | None = None
    for attempt in range(2):
        try:
            with path.open(encoding="utf-8") as handle:
                return json.load(handle)
        except ValueError as exc:
            last = exc
            if attempt == 0:
                time.sleep(0.2)          # 只等一次，够跨过一次编辑器落盘
    raise PackError("%s 不是合法 JSON：%s" % (path, last))


def load_packs(path: Optional[str] = None) -> Dict[str, Any]:
    """读 route_packs.json → ``{"_comment", "version": int, "packs": [pack, ...]}``。"""
    raw = _load_json(Path(path) if path else PACKS_PATH)
    if not isinstance(raw, dict):
        raise PackError("route_packs.json 顶层必须是对象")
    packs = raw.get("packs")
    if not isinstance(packs, list):
        raise PackError("route_packs.json 缺 packs 数组")
    try:
        version = int(raw.get("version", 0))
    except (TypeError, ValueError):
        raise PackError("route_packs.json 顶层 version 必须是整数")
    out = dict(raw)
    out["packs"] = [p for p in packs if isinstance(p, dict)]
    out["version"] = version
    return out


# ------------------------------------------------------------- 根表与路径引用

def _safe_rel(value: str) -> bool:
    """根表的一项是否可用作目录（非空、不含 ``..``）。绝对路径由 lint 单独判形状。"""
    parts = [p for p in str(value).replace("\\", "/").split("/") if p]
    return bool(parts) and not any(p == ".." for p in parts)


def _roots_table(raw: Any) -> Dict[str, Path]:
    """config 顶层 ``roots`` → ``{根键: 目录}``；坏项跳过、缺 ``suite`` 回落 ``SKILL_ROOT``。

    这里**不抛**：``ROOTS`` 在导入期求值，一颗坏数据不该把整个解析器带崩。
    形状问题由 ``lint()`` 点名（roots 段），解析时未知根仍然是 ``PackError``（fail closed）。
    """
    out: Dict[str, Path] = dict(DEFAULT_ROOTS)
    table = raw.get("roots") if isinstance(raw, dict) else None
    if not isinstance(table, dict):
        return out
    for name, value in table.items():
        key = str(name or "").strip()
        if not key or key.startswith("_") or not isinstance(value, str) or not value.strip():
            continue
        rel = value.strip().replace("\\", "/")
        if not _safe_rel(rel):
            continue
        path = Path(rel)
        out[key] = path if path.is_absolute() else _REPO_ROOT / rel
    out.setdefault(SUITE_ROOT, SKILL_ROOT)               # 默认根恒在：裸路径必须有落点
    return out


def _config_roots(path: Optional[str] = None) -> Dict[str, Path]:
    try:
        raw = _load_json(Path(path) if path else PACKS_PATH)
    except PackError:
        return dict(DEFAULT_ROOTS)
    return _roots_table(raw)


def _declared_roots(path: Optional[str] = None) -> Any:
    """config 里声明的 roots 原样（给 lint 判形状用）；读不到返回 None。"""
    try:
        raw = _load_json(Path(path) if path else PACKS_PATH)
    except PackError:
        return None
    return raw.get("roots") if isinstance(raw, dict) else None


# 从**随包发布**的 config 解析（导入期一次）。``ref_path`` 每次调用都读这个对象，
# 所以测试要换根表就改 ``pr.ROOTS[...]``（或整体替换），不必重装模块。
ROOTS: Dict[str, Path] = _config_roots()


def split_ref(rel: str) -> Tuple[str, str]:
    """路径引用 → ``(根键, 根内相对路径)``；纯语法切分，**不查根表**（查表在 ``ref_path``）。

    * ``@host/意图分析.md`` → ``("host", "意图分析.md")``
    * ``host/意图分析.md``  → ``("host", "意图分析.md")``（遗留别名，与 ``registry._suite_path()``
      的隐式规则同形；``lint_hints()`` 出提示建议改写规范形，不报错）
    * ``sd-a/b.md``         → ``("suite", "sd-a/b.md")``（裸路径 = 默认根，现有数据一字不改）

    ``PackError``：绝对路径、含 ``..`` 的逃逸、``@/x``（空根名）、``@host``（无斜杠）、空串。
    """
    text = "" if rel is None else str(rel)
    if not text.strip():
        raise PackError("空路径引用（要写 `<gate>/<file>.md` 或 `@<root>/<file>.md`）")
    if text.startswith("@"):
        head, sep, tail = text[1:].partition("/")
        if not head.strip():
            raise PackError("引用缺根名：%r（写法是 @<root>/<rel>）" % rel)
        if not sep:
            raise PackError("引用缺斜杠：%r（写法是 @<root>/<rel>；裸根名不是引用）" % rel)
        root, rest = head.strip(), tail
    else:
        head, sep, tail = text.partition("/")
        if sep and head == LEGACY_HOST_ALIAS:
            root, rest = LEGACY_HOST_ALIAS, tail          # 遗留别名 ≡ @host/…
        else:
            root, rest = SUITE_ROOT, text
    flat = rest.replace("\\", "/")
    if flat.startswith("/"):
        raise PackError("绝对路径不允许：%r（引用一律相对某个根）" % rel)
    if ABSOLUTE_REF_RE.match(flat):
        raise PackError("绝对路径不允许（盘符形）：%r" % rel)
    parts = [p for p in flat.split("/") if p not in ("", ".")]
    if not parts:
        raise PackError("引用缺相对路径：%r" % rel)
    if any(p == ".." for p in parts):
        raise PackError("路径逃逸（含 ..）：%r（不许越过根目录）" % rel)
    return root, "/".join(parts)


def ref_path(rel: str) -> Path:
    """引用 → 绝对路径。未知根 / 逃逸 / 非法形 → ``PackError``（不静默回落默认根）。"""
    root, rest = _ref_parts(rel)
    return ROOTS[root] / rest


def ref_exists(rel: str) -> bool:
    """引用是否落在一个真实文件上（存在性判据的唯一入口，lint 与索引都走它）。

    **坏形态一律抛 ``PackError``，不吞成 ``False``**：绝对路径 / ``..`` 逃逸 / ``@/x`` /
    ``@host``（无斜杠）/ 未知根都是数据写错了，把它们判成「文件不存在」会把越界引用洗白成
    一条悬空告警。真正的「根对、文件没落地」才返回 ``False``（如 ``@host/ghost.md``）。
    要在脏数据上安全读取，用 ``ref_text``（它把 ``PackError`` 收成 ``None``）。
    """
    return ref_path(rel).is_file()


def ref_abs(rel: str) -> Path:
    """``ref_path`` 的别名（给消费方读的直觉名字）：引用 → 绝对路径，坏形态抛 ``PackError``。"""
    return ref_path(rel)


def _ref_parts(rel: str) -> Tuple[str, str]:
    """(根键, 根内路径)，并把「根名不在表里」一起判掉（装配侧的 fail closed 靠它）。"""
    root, rest = split_ref(rel)
    if root not in ROOTS:
        raise PackError("未知根 %r（roots 表里有：%s）：%s"
                        % (root, " ".join(sorted(ROOTS)) or "（空）", rel))
    return root, rest


def to_suite_refs(paths: Sequence[str]) -> List[str]:
    """规范形 → **现网 ``registry._suite_path()`` 能直接吃的形态**（P1 接线的翻译入口）。

    ``resolve_files()`` 返回的是自描述的规范形 ``@host/意图分析.md``（lint 与索引按它反查落点），
    而现网读清单的那一侧认的是 ``host/意图分析.md``（``host/`` 前缀走 HOST，其余走 SUITE）。
    **所以 P1 接线 registry 时把这一层套上去，不要改 ``resolve_files`` 的返回形态**：

    * ``@host/x.md``  → ``host/x.md``
    * ``@suite/x.md`` → ``x.md``（裸路径 = 默认根，与改前逐字相同）
    * 裸路径 / 遗留 ``host/x.md`` → 原样
    * 其它根（如 ``@skills/…``）→ 原样带前缀返回：``_suite_path()`` 吃不下它，
      调用方要么先改数据要么自己处理——这里不猜，免得把越界路径静默塞进现网。
    """
    if isinstance(paths, str):
        paths = [paths]
    out: List[str] = []
    for item in paths:
        text = str(item)
        try:
            root, rest = split_ref(text)
        except PackError:
            out.append(text)
            continue
        if root == SUITE_ROOT:
            out.append(rest)                                  # 裸路径 = 现网的默认根
        elif root == LEGACY_HOST_ALIAS:
            out.append("%s/%s" % (root, rest))                # host/… → _suite_path 走 HOST
        else:
            out.append(text)   # 其它根（如 @skills/…）_suite_path 吃不下：原样返回，让 @ 留在眼前
    return out


def to_display_refs(paths: Sequence[str]) -> List[str]:
    """引用 → 仓内相对路径（``AI/skills/...``），给人看、给索引渲染。坏形态原样返回。"""
    if isinstance(paths, str):
        paths = [paths]
    out: List[str] = []
    for item in paths:
        text = str(item)
        try:
            target = ref_path(text)
        except PackError:
            out.append(text)
            continue
        try:
            out.append(str(target.relative_to(_REPO_ROOT)))
        except ValueError:
            out.append(str(target))
    return out


def ref_display(rel: str) -> str:
    """单条引用的展示形态（仓内相对路径；解析不了就原样）。"""
    return to_display_refs([rel])[0]


def ref_text(rel: str) -> Optional[str]:
    """按根表读原文；不存在 / 非法 / 读不动返回 ``None``（红项由 lint 的悬空检查点名）。"""
    try:
        target = ref_path(rel)
    except PackError:
        return None
    if not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8")
    except OSError:
        return None


def ref_owner(rel: str) -> str:
    """原文的归属门：默认根取路径首段，具名根取根键（``@host/x.md`` → ``host``）。

    归属必须唯一真源（``gaps[*].skill`` 与 shell 缺口都取它），否则同一条原文会因
    「由哪条边挂上来」得到不同归属，登记就没法稳定。
    """
    try:
        root, rest = split_ref(rel)
    except PackError:
        return str(rel or "").split("/", 1)[0]
    return rest.split("/", 1)[0] if root == SUITE_ROOT else root


def is_legacy_ref(rel: str) -> bool:
    """裸 ``host/…``（遗留别名）判定——等价 ``@host/…``，只出 hint。"""
    return str(rel or "").startswith(LEGACY_HOST_ALIAS + "/")


def shell_key(rel: str) -> str:
    """原文的壳标注反查键：``根键/根内路径``（裸路径与 ``@suite/…`` 写法同键）。

    14 份 manifest 的 ``files[*].path`` 写的都是裸路径（默认根），而 binding 可以写
    ``@suite/…``，也可能沿用遗留形 ``host/…``——不统一成同一个键，同一份原文就会因为写法
    不同丢掉 ``shells`` 标注，壳隔离在 overlay 这条路上失效。
    """
    try:
        root, rest = split_ref(rel)
    except PackError:
        return str(rel or "")
    return "%s/%s" % (root, rest)


def roots_problems(path: Optional[str] = None) -> List[str]:
    """顶层 ``roots`` 表的形状检查（lint 用；坏项在解析期被 ``_roots_table`` 丢弃，必须在这里点名）。"""
    declared = _declared_roots(path)
    if declared is None:
        return []                                     # 没有表 = 只有默认根 suite，合法（回落）
    problems: List[str] = []
    if not isinstance(declared, dict):
        return ["顶层 roots 必须是对象（根键 → 仓库内相对目录），现为 %r" % (declared,)]
    for name, value in sorted(declared.items(), key=lambda kv: str(kv[0])):
        key = str(name)
        if key.startswith("_"):
            continue
        if not isinstance(value, str) or not value.strip():
            problems.append("roots.%s=%r 必须是非空字符串（仓库内相对目录）" % (key, value))
            continue
        rel = value.strip().replace("\\", "/")
        if not _safe_rel(rel):
            problems.append("roots.%s=%r 含 .. 或为空段（根必须落在仓库内，不许越过工作区）" % (key, value))
        elif Path(rel).is_absolute():
            problems.append("roots.%s=%r 是绝对路径（应写相对仓库根的路径，否则换机器就指到别处）" % (key, value))
        elif not (_REPO_ROOT / rel).is_dir():
            problems.append("roots.%s=%r 指向不存在的目录（该根下的引用一律按原文悬空判）" % (key, value))
    suite = declared.get(SUITE_ROOT)
    if isinstance(suite, str) and suite.strip() and ROOTS.get(SUITE_ROOT) != SKILL_ROOT:
        problems.append("roots.%s=%r 不是 SKILL_ROOT=%s（默认根必须与 tests/索引同址，否则裸路径全改语义）"
                        % (SUITE_ROOT, suite, SKILL_ROOT.relative_to(_REPO_ROOT)))
    return problems


def pack_index(path: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """``{pack_id: pack}``（声明原样，未合并继承）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for pack in load_packs(path)["packs"]:
        pid = pack.get("id")
        if not isinstance(pid, str) or not pid:
            raise PackError("pack 缺 id：%r" % (pid,))
        if pid in out:
            raise PackError("重复 pack id：%s" % pid)
        out[pid] = pack
    return out


def skill_dirs(root: Optional[str] = None) -> List[str]:
    """SKILL_ROOT 下的技能门目录（含 ``SKILL.md`` 或 ``SKILL.json`` 的才算门，排除 ``assets``）。"""
    base = Path(root) if root else SKILL_ROOT
    if not base.is_dir():
        return []
    return sorted(p.name for p in base.iterdir()
                  if p.is_dir() and not p.name.startswith((".", "_"))
                  and ((p / "SKILL.md").is_file() or (p / MANIFEST_NAME).is_file()))


def load_manifests(root: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """``{skill_id: manifest}``。缺 ``SKILL.json`` 的目录跳过；坏 JSON 跳过（lint 负责点名）。"""
    base = Path(root) if root else SKILL_ROOT
    out: Dict[str, Dict[str, Any]] = {}
    if not base.is_dir():
        return out
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        manifest = child / MANIFEST_NAME
        if not manifest.is_file():
            continue
        try:
            data = _load_json(manifest)
        except PackError:
            continue
        if isinstance(data, dict):
            out[str(data.get("id") or child.name)] = data
    return out


# --------------------------------------------------------------------- 谓词/取值

def _check_when_keys(when: Any) -> None:
    if isinstance(when, dict):
        for name in when:
            if name not in AXES:
                raise PackError("when 引用未知轴 %r（合法轴：%s）" % (name, " ".join(AXES)))


def _hit(when: Any, axes: Dict[str, Any]) -> bool:
    """``when`` 各键 AND；标量=eq，数组=命中即真。空/缺 when = 全轴生效。"""
    if not when:
        return True
    if not isinstance(when, dict):
        raise PackError("when 必须是对象：%r" % (when,))
    _check_when_keys(when)
    for name, expected in when.items():
        actual = axes.get(name)
        if isinstance(expected, (list, tuple)):
            if actual not in list(expected):
                return False
        elif actual != expected:
            return False
    return True


def _stages_of(when: Any, axes: Dict[str, Any]) -> Tuple[str, ...]:
    """该边服务的 stage 集（replace 的「同 stage」判据用）。"""
    requested = axes.get("stage")
    if not isinstance(when, dict) or when.get("stage") is None:
        return (requested,)
    declared = when["stage"]
    values = list(declared) if isinstance(declared, (list, tuple)) else [declared]
    return tuple(v for v in values if v is not None)


def _flat(blob: Any, prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not isinstance(blob, dict):
        return out
    for key, value in blob.items():
        name = "%s.%s" % (prefix, key) if prefix else str(key)
        out[name] = value
        out.update(_flat(value, name))
    return out


def _pack_facts(merged: Dict[str, Any]) -> Dict[str, Any]:
    """``requires`` 与模板取值的事实表：点路径 + 展平别名 + slots + validator.key。"""
    limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
    caps = merged.get("caps") if isinstance(merged.get("caps"), dict) else {}
    packing = merged.get("packing") if isinstance(merged.get("packing"), dict) else {}
    slots = merged.get("slots") if isinstance(merged.get("slots"), dict) else {}
    validator = merged.get("validator") if isinstance(merged.get("validator"), dict) else {}
    facts: Dict[str, Any] = {}
    # 顺序即优先级：派生层（facts）与切分偏好（packing）放最后，只补 limits/caps 里没有的别名。
    # 于是删掉的旧路径 caps.seam_gate 会自动回落到 derive 的 seam_gate（见 _lookup 的取头名兜法）。
    for prefix, blob in (("limits", limits), ("caps", caps), ("slots", slots),
                         ("validator", validator), ("packing", packing), (FACTS_NS, merged.get(FACTS_NS))):
        for name, value in _flat(blob if isinstance(blob, dict) else {}, prefix).items():
            facts[name] = value
            if name.count(".") == 1:
                facts.setdefault(name.split(".", 1)[1], value)
    seconds = limits.get("unit_seconds")
    if isinstance(seconds, (list, tuple)) and len(seconds) == 2:
        facts.setdefault("unit_min_seconds", seconds[0])
        facts.setdefault("unit_max_seconds", seconds[1])
    ref = limits.get("ref") if isinstance(limits.get("ref"), dict) else {}
    for alias, key in (("ref_image_max", "image"), ("ref_video_max", "video"), ("ref_audio_max", "audio")):
        if key in ref:
            facts.setdefault(alias, ref[key])
    if validator.get("key"):
        facts.setdefault("shell", validator["key"])
        facts.setdefault("provides.shell", validator["key"])
    facts.setdefault("smart_duration", bool(limits.get("smart_duration")))
    return facts


def _split_index(token: str) -> Tuple[str, Optional[int]]:
    match = _INDEXED_RE.match(token.strip())
    if match:
        return match.group(1), int(match.group(2))
    return token.strip(), None


def _walk(blob: Any, parts: Sequence[str]) -> Any:
    cursor = blob
    for token in parts:
        name, index = _split_index(token)
        if isinstance(cursor, dict) and name in cursor:
            cursor = cursor[name]
        else:
            return _MISSING
        if index is not None:
            if isinstance(cursor, (list, tuple)) and 0 <= index < len(cursor):
                cursor = cursor[index]
            else:
                return _MISSING
    return cursor


def _lookup(merged: Dict[str, Any], expression: str) -> Any:
    """``limits.unit_seconds[1]`` / ``validator.key`` / ``seam_gate`` / ``shell`` → 值；找不到 → ``_MISSING``。"""
    expr = str(expression).strip()
    if not expr:
        return _MISSING
    got = _walk(merged, expr.split("."))
    if got is not _MISSING:
        return got
    facts = _pack_facts(merged)
    if expr in facts:
        return facts[expr]
    head = expr.split(".", 1)[1] if "." in expr else expr
    name, index = _split_index(head)
    if name in facts:
        value = facts[name]
        if index is None:
            return value
        if isinstance(value, (list, tuple)) and 0 <= index < len(value):
            return value[index]
    return _MISSING


def _render_value(value: Any, merged: Dict[str, Any]) -> Any:
    """渲染 ``"{{limits.unit_seconds[1]}}"`` 这类模板：整串是占位符 → 返回真值；否则就地替换。"""
    if not isinstance(value, str):
        return value
    whole = SLOT_TOKEN_RE.fullmatch(value.strip())
    if whole:
        got = _lookup(merged, whole.group(1))
        return value if got is _MISSING else got

    def sub(match):
        got = _lookup(merged, match.group(1))
        return match.group(0) if got is _MISSING else str(got)

    return SLOT_TOKEN_RE.sub(sub, value)


def _eval_condition(facts: Dict[str, Any], name: str, cond: Any) -> bool:
    """复用 end/gate_policy.py 的谓词词汇并补 gte/lte；未知 op fail closed。"""
    if isinstance(cond, dict):
        ok = True
        for op, arg in cond.items():
            if op == "eq":
                ok = ok and facts.get(name) == arg
            elif op == "in":
                ok = ok and facts.get(name) in list(arg or [])
            elif op in ("gt", "gte", "lt", "lte"):
                value = facts.get(name)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return False
                ok = ok and (value > arg if op == "gt" else value >= arg if op == "gte"
                             else value < arg if op == "lt" else value <= arg)
            elif op == "exists":
                present = name in facts and facts.get(name) is not None
                ok = ok and present == bool(arg)
            elif op == "not":
                ok = ok and not _eval_condition(facts, name, arg)
            else:
                return False
        return bool(ok)
    if isinstance(cond, (list, tuple)):
        return facts.get(name) in list(cond)
    return facts.get(name) == cond


# --------------------------------------------------------------------- 合并

def _shallow_merge(parent: Any, child: Any) -> Dict[str, Any]:
    out = dict(parent) if isinstance(parent, dict) else {}
    if isinstance(child, dict):
        out.update({k: v for k, v in child.items() if not str(k).startswith("_")})
    return out


def _merge_chain(chain: List[Dict[str, Any]], pack_id: Optional[str] = None) -> Dict[str, Any]:
    """把「父→子」顺序的 pack 序列合并成一份。`_merged_pack` 与 `digest` 共用。"""
    merged: Dict[str, Any] = {"id": pack_id or (chain[-1].get("id") if chain else "")}
    bindings: List[Dict[str, Any]] = []
    for depth, pack in enumerate(chain):
        for key in MERGE_KEYS:
            if key not in pack:
                continue
            value = pack.get(key)
            if isinstance(value, dict):
                merged[key] = _shallow_merge(merged.get(key), value)   # 子覆盖父
            elif value is None and key == "protocol":
                merged[key] = None                                     # 只交付提示词的路线：无协议
            else:
                merged[key] = value
        for key in COPY_KEYS:
            if key in pack:
                merged[key] = pack[key]
        if "label" in pack:
            merged["label"] = _shallow_merge(merged.get("label"), pack.get("label"))
        for binding in pack.get("bindings") or []:
            if not isinstance(binding, dict):
                raise PackError("pack %s 的 bindings 含非对象条目" % pack.get("id"))
            tagged = dict(binding)
            tagged[_DEPTH_KEY] = depth
            tagged[_FROM_KEY] = pack.get("id")
            bindings.append(tagged)
    merged["bindings"] = bindings
    gaps: List[Dict[str, Any]] = []
    for pack in chain:
        for gap in pack.get("gaps") or []:
            if not isinstance(gap, dict):
                continue
            item = dict(gap)
            item.setdefault("kind", "shell_uncovered")
            item[_FROM_KEY] = pack.get("id")
            key = (item.get("skill"), item.get("kind"), _stage_key(item.get("stage")))
            if not any((g.get("skill"), g.get("kind"), _stage_key(g.get("stage"))) == key for g in gaps):
                gaps.append(item)
    merged["gaps"] = gaps
    merged["alias_of"] = _shallow_merge({}, merged.get("alias_of"))
    merged["_chain"] = [p.get("id") for p in chain]
    merged["_declared"] = chain[-1] if chain else {}
    return merged


def _merged_pack(pack_id: str, path: Optional[str] = None,
                 total_seconds: Any = None) -> Dict[str, Any]:
    """沿 ``inherits`` 链自根向下合并成一份可用 pack 字典（含 _chain 与带标记的 bindings）。

    末尾挂一份 ``facts``＝派生量（见 ``derive_pack_facts``）：它让 ``from: "facts.seam_gate"``
    与 ``limits.*`` / ``caps.*`` 走同一条点路径解析，而不是在取值函数里开第二条分支。
    """
    merged = _merge_chain(_chain_of(pack_id, path), pack_id)
    merged["facts"] = _facts_of(merged, total_seconds)
    return merged


def _chain_of(pack_id: str, path: Optional[str] = None) -> List[Dict[str, Any]]:
    index = pack_index(path)
    if pack_id not in index:
        raise PackError("未知 pack：%s" % pack_id)
    chain: List[Dict[str, Any]] = []
    seen: List[str] = []
    cursor: Optional[str] = pack_id
    while cursor:
        if cursor in seen:
            raise PackError("inherits 成环：%s" % " -> ".join(seen + [cursor]))
        seen.append(cursor)
        pack = index.get(cursor)
        if pack is None:
            raise PackError("未知 inherits 目标：%s" % cursor)
        chain.append(pack)
        cursor = pack.get("inherits")
    chain.reverse()
    return chain


def sort_bindings(bindings: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """装配序：``order`` 小者先；同 order 时父包在前、子包在后；再按声明序（稳定）。"""

    def key(item: Tuple[int, Dict[str, Any]]) -> Tuple[int, int, int]:
        seq, binding = item
        order = binding.get("order", 0)
        if isinstance(order, bool) or not isinstance(order, int):
            try:
                order = int(order)
            except (TypeError, ValueError):
                raise PackError("binding.order 必须是整数：%r" % (order,))
        return (order, int(binding.get(_DEPTH_KEY, 0)), seq)

    return [b for _, b in sorted(enumerate(list(bindings)), key=key)]


def digest(pack: Any) -> str:
    """``sha256(version + bindings + limits + caps + packing + 无项目的派生层)``。

    参数可以是声明态 dict、合并态 dict 或 ``RuntimePack``；含 ``inherits`` 的 dict 会先做
    继承合并，使 ``resolve_pack(id).digest == digest(pack_index()[id])`` 恒成立。

    为什么 ``packing`` 也进摘要（lead 第 5 条）：那块装的是**裁决权、兜底、返修预算、升级目标**，
    改了它产出的分段行为就变了，而 ``locks.route.digest`` 是我们唯一的复现抓手——不进摘要
    等于「同一 digest 跑出两种分法」。派生层按 ``total=None`` 取**规范态**再进摘要：
    于是同一个 pack 永远得到同一个 digest（不会因为某次调用带了项目时长就翻面），
    而 `limits`/`packing` 里真正决定派生结果的字段一变，摘要就变。
    """
    if isinstance(pack, RuntimePack):
        body: Dict[str, Any] = {"version": pack.version, "bindings": pack.bindings,
                                "limits": pack.limits, "caps": pack.caps, "packing": pack.packing}
    elif isinstance(pack, dict) and pack.get("inherits") and not pack.get("_chain"):
        # 声明态 dict：父链按 id 从磁盘取，**本层用传入的 dict**——这样内存里改 bindings
        # 也会翻 digest（契约 E：digest 对 version/bindings/limits/caps 的改动必须敏感）。
        body = dict(pack)
        try:
            ancestors = _chain_of(str(pack.get("id") or ""))[:-1]
            body = _merge_chain(list(ancestors) + [pack], pack.get("id"))
        except PackError:
            body = dict(pack)
    else:
        body = pack if isinstance(pack, dict) else {}
    bindings = []
    for binding in body.get("bindings") or []:
        if isinstance(binding, dict):
            bindings.append({k: v for k, v in sorted(binding.items()) if not str(k).startswith("_")})
        else:
            bindings.append(binding)
    # 注释键（`_comment`）不进摘要：声明态 dict 带着它、合并态已被 _shallow_merge 剥掉，
    # 两边不归一会让 digest(pack_index()[id]) != resolve_pack(id).digest（base 无 inherits 时必现）。
    packing = {k: v for k, v in ((body.get("packing") or {}) if isinstance(body.get("packing"), dict)
                                else {}).items() if not str(k).startswith("_")}
    payload = json.dumps({"version": body.get("version", 0), "bindings": bindings,
                          "limits": body.get("limits") or {}, "caps": body.get("caps") or {},
                          "packing": packing,
                          "facts": _facts_of(body, None)},
                         sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class RuntimePack:
    """解析产物。缺字段一律空容器/None，不抛。"""

    id: str = ""
    version: int = 0
    status: str = ""
    clients: List[str] = field(default_factory=list)
    tier: str = ""
    limits: Dict[str, Any] = field(default_factory=dict)
    caps: Dict[str, Any] = field(default_factory=dict)
    protocol: Dict[str, Any] = field(default_factory=dict)
    validator: Dict[str, Any] = field(default_factory=dict)
    ui: Dict[str, Any] = field(default_factory=dict)
    cost: Dict[str, Any] = field(default_factory=dict)
    bindings: List[Dict[str, Any]] = field(default_factory=list)
    digest: str = ""
    gaps: List[Dict[str, Any]] = field(default_factory=list)
    packing: Dict[str, Any] = field(default_factory=dict)
    # 运维事实（runtime.*：看门狗时限、查询 RPS）。**不进 digest 载荷**：digest 是"提示词装配身份"
    # （version+bindings+limits+caps+packing+facts），改一个等待时限不该让路线身份变、
    # 更不该让历史项目的包指纹对不上（tests/test_pack_resolver.py 的 E 组契约）。
    runtime: Dict[str, Any] = field(default_factory=dict)
    facts: Dict[str, Any] = field(default_factory=dict)


def resolve_pack(pack_id: str, path: Optional[str] = None) -> RuntimePack:
    """pack_id → RuntimePack（继承已合并、digest 已算；不判轴，纯身份+能力+边表）。"""
    merged = _merged_pack(pack_id, path)

    def as_list(value: Any) -> List[Any]:
        if isinstance(value, (list, tuple)):
            return list(value)
        return [] if value is None else [value]

    def as_dict(value: Any) -> Dict[str, Any]:
        return dict(value) if isinstance(value, dict) else {}

    try:
        version = int(merged.get("version", 0))
    except (TypeError, ValueError):
        version = 0
    body = {"id": str(merged.get("id") or ""), "version": version,
            "status": str(merged.get("status") or ""),
            "clients": [str(c) for c in as_list(merged.get("clients"))],
            "tier": str(merged.get("tier") or ""),
            "limits": as_dict(merged.get("limits")), "caps": as_dict(merged.get("caps")),
            "packing": as_dict(merged.get("packing")),
            "protocol": as_dict(merged.get("protocol")), "validator": as_dict(merged.get("validator")),
            "ui": as_dict(merged.get("ui")), "cost": as_dict(merged.get("cost")),
            "runtime": as_dict(merged.get("runtime")),
            "bindings": [dict(b) for b in merged.get("bindings") or []],
            "gaps": [{k: v for k, v in g.items() if not str(k).startswith("_")}
                     for g in merged.get("gaps") or []],
            "facts": as_dict(_facts_of(merged, None))}
    body["digest"] = digest(dict(body))
    return RuntimePack(**body)


# --------------------------------------------------------------------- 装配

def _binding_paths(binding: Dict[str, Any], manifests: Dict[str, Dict[str, Any]]) -> List[str]:
    """files 条目 → 原文引用（**原样返回，不展平**）。字面路径原样；键名查 manifest，查不到抛。

    字面形 = 含 ``/`` 或以 ``.md`` 结尾（``_is_literal``），因此 ``@host/意图分析.md`` 与
    ``sd-a/b.md`` 都算字面路径：前者由 ``roots.host`` 承接（见 ``ref_path``），后者落默认根
    ``roots.suite``。键名形（``core``）取 manifest 里登记的裸路径。
    """
    skill = str(binding.get("skill") or "")
    files = binding.get("files")
    manifest = manifests.get(skill)
    table = manifest_files(manifest)
    if files is None:
        if not table:
            raise PackError("%s: 缺 manifest 时不可省略 files（无法确定「全部原文」清单）" % skill)
        return [path for _key, (path, _sh) in sorted(table.items())]
    if isinstance(files, str):
        files = [files]
    out: List[str] = []
    for entry in files:
        entry = str(entry)
        if not entry:
            continue
        if "/" in entry or entry.endswith(".md"):
            out.append(entry)
            continue
        if entry not in table:
            raise PackError("%s: files 键 %r 无法解析（缺 manifest 或键不存在）" % (skill, entry))
        path = table[entry][0]
        if path:                                           # 对象形态缺 path → 不漏空串，交给 lint 报红
            out.append(path)
    return out


def _overlay_paths(binding: Dict[str, Any]) -> List[str]:
    overlay = binding.get("overlay") or []
    if isinstance(overlay, str):
        overlay = [overlay]
    return [str(p) for p in overlay if str(p)]


def _stage_key(stage: Any) -> Tuple[str, ...]:
    """``gaps[*].stage`` 可为标量 / 数组 / 缺省（缺省 = 全阶段），统一成 tuple 便于比对。"""
    if stage is None:
        return STAGES
    values = list(stage) if isinstance(stage, (list, tuple)) else [stage]
    return tuple(str(s) for s in values)


def _binding_stages(binding: Dict[str, Any]) -> Tuple[str, ...]:
    """该边可能在哪些 stage 挂上（when.stage 缺省 = 全阶段）。"""
    when = binding.get("when") if isinstance(binding.get("when"), dict) else {}
    return _stage_key(when.get("stage"))


def pack_shell(merged: Dict[str, Any]) -> str:
    """路线要的壳：``caps.shell`` 优先，其次 ``validator.key``（§7「选壳」的数据化）。"""
    caps = merged.get("caps") if isinstance(merged.get("caps"), dict) else {}
    if caps.get("shell"):
        return str(caps["shell"])
    validator = merged.get("validator") if isinstance(merged.get("validator"), dict) else {}
    if validator.get("key"):
        return str(validator["key"])
    slots = merged.get("slots") if isinstance(merged.get("slots"), dict) else {}
    return str(slots.get("shell") or "")


# ---------------------------------------------------------------- 派生量（derive）

def _is_pos_number(value: Any) -> bool:
    return bool(isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0)


def _as_total(value: Any) -> Optional[float]:
    """成片总时长：只接正数（含前端传来的数字字符串）；其它一律按「没给」处理，不猜。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
        return number if number > 0 else None
    return None


def _int_if_whole(value: Any) -> Any:
    """秒数尽量还成 int（前端/locks 传来的是浮点，卡表与断言都要整数形状）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    number = float(value)
    return int(number) if number.is_integer() else number


def _facts_of(merged: Dict[str, Any], total_seconds: Any = None) -> Dict[str, Any]:
    """从「本包 limits/packing × 成片总时长」现推派生量。契约冻结，键固定 8 个。

    三条口径（lead 定死，勿改）：
    * ``pack_target``（D1）= ``target_override`` 优先，否则 ``min(total_seconds, unit_max)``；
      没给总时长才回落 ``unit_max``。**不能直接取 unit_max**——30 秒的片子在 45 上限的路线上
      目标段长就是 30，否则「装满」这个偏好会诱导模型给一支 30 秒的片子注水到 45，
      而那正是本轮要消灭的 DP 病灶。
    * ``tail_seconds``（D2）= 尾段真实长度：``n=min_units``；``n<=1`` → None；
      ``total`` 被 ``unit_max`` 整除 → ``unit_max``（两段都是满段，不是 0）；
      否则 ``total - unit_max * (n - 1)``。所以 ``wan3-30 @ 300`` 是 30 而不是 270。
    * ``total_seconds`` 缺失或 ≤0（D3）：**照常返回**，依赖总时长的三项给保守值
      （``unknown`` / ``False`` / ``None``），**不抛 PackError**。理由：``lint()`` 与
      ``render_index()`` 必须在没有项目上下文时也能渲染卡片（抽样就是 ``total ∈ {None,45,60}``）；
      段缝判定该由调用方带总时长来问，而不是把渲染路径炸掉。
    """
    limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
    packing = merged.get("packing") if isinstance(merged.get("packing"), dict) else {}
    seconds = limits.get("unit_seconds")
    unit_min = unit_max = None
    if isinstance(seconds, (list, tuple)) and len(seconds) == 2:
        unit_min, unit_max = seconds[0], seconds[1]
    if not isinstance(unit_min, (int, float)) or isinstance(unit_min, bool):
        unit_min = None
    if not isinstance(unit_max, (int, float)) or isinstance(unit_max, bool):
        unit_max = None
    total = _as_total(total_seconds)
    override = packing.get("target_override")
    if _is_pos_number(override):
        pack_target = _int_if_whole(override)
    elif total is not None and unit_max is not None:
        pack_target = _int_if_whole(min(total, unit_max))
    else:
        pack_target = unit_max
    facts: Dict[str, Any] = {
        "unit_min": unit_min,
        "unit_max": unit_max,
        "smart_duration": bool(limits.get("smart_duration")),
        "pack_target": pack_target,
        "unit_is_film": bool(total is not None and unit_max is not None and total <= unit_max),
        "seam_gate": "unknown",
        "min_units": None,
        "tail_seconds": None,
    }
    if total is None or unit_max is None or unit_max <= 0:
        return facts
    facts["seam_gate"] = "none" if total <= unit_max else "multi"
    units = int(math.ceil(total / float(unit_max)))
    facts["min_units"] = units
    if units > 1:                                     # 一段就装得下 → 没有「尾段」这个概念
        remainder = total - math.floor(total / float(unit_max)) * float(unit_max)
        if abs(remainder) < 1e-9:                    # 整除：最后一段同样是满段
            facts["tail_seconds"] = _int_if_whole(unit_max)
        else:
            facts["tail_seconds"] = _int_if_whole(total - float(unit_max) * (units - 1))
    return facts


def derive_pack_facts(pack_id: str, total_seconds: Any = None,
                      path: Optional[str] = None) -> Dict[str, Any]:
    """``pack_id``（继承已合并）+ 成片总时长 → 派生事实表（8 键，顺序稳定）。

    取代原先写死的 ``caps.seam_gate`` / ``caps.unit_is_film`` / ``limits.pack_target``：
    它们是「单段上限 × 总时长」的函数，入库就会与现网推导（``locks.py`` 的 ``seam_needed`` /
    ``pack_limit``）两头漂。返回值同时挂进合并态的 ``facts`` 命名空间，
    于是 ``from: "facts.seam_gate"``、``{{facts.seam_gate}}``、裸别名 ``seam_gate``
    与旧的 ``caps.seam_gate`` 死路径全部走同一个 ``_lookup`` 取到值（无特例分支）。

    未知 pack 抛 ``PackError``；``total_seconds`` 缺失 / ≤0 **不抛**（D3，理由见 ``_facts_of``
    的三条口径）：``lint()`` 与 ``render_index()`` 必须在没有项目上下文时也能渲染能力卡，
    抽样用的就是 ``total ∈ {None, 45, 60}``。下一个人若把它改成抛错，这两处会直接红。
    """
    return _facts_of(_merged_pack(pack_id, path), total_seconds)


def _pack_shell_declared_alias(manifest: Any) -> Optional[List[str]]:
    """旧名转发（等价 ``_pack_shells_declared``）：门级壳只作描述，不参与判缺。"""
    return _pack_shells_declared(manifest)


def manifest_files(manifest: Any) -> Dict[str, Tuple[str, List[str]]]:
    """``SKILL.json.files`` → ``{key: (相对路径, 该原文声明的 shells)}``。

    两种形态都吃（修订 3）：字符串 = 壳中立；``{"path":…, "shells":[…]}`` = 壳专属原文。
    门级 ``provides.shells`` 只作描述，不参与 gap 判定。
    """
    out: Dict[str, Tuple[str, List[str]]] = {}
    if not isinstance(manifest, dict):
        return out
    files = manifest.get("files")
    if not isinstance(files, dict):
        return out
    for key, value in files.items():
        if isinstance(value, str):
            out[str(key)] = (value, [])
        elif isinstance(value, dict):
            path = str(value.get("path") or "")
            raw = value.get("shells")
            if raw is None:
                raw = value.get("shell")
            shells = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else ([str(raw)] if raw else [])
            out[str(key)] = (path, shells)
    return out


def _path_shell_index(manifests: Dict[str, Dict[str, Any]]) -> Dict[str, List[str]]:
    """全局「路径 → 原文级 shells」反查表（缺陷 1 修复）。

    overlay 条目按修订 2 不带 skill，但它的 `shells` 标注仍然存在于某个门的 manifest 里
    （`wan-adapter.md` 标 ["wan7"]、`machine-check-manual.md` 标 ["seedance7","h3_en4"]）。
    不反查的话，「只通过 overlay 挂载」的壳本体文档就永远不参与壳隔离——壳隔离在这条路上失效。
    """
    index: Dict[str, List[str]] = {}
    for manifest in manifests.values():
        for _key, (path, shells) in manifest_files(manifest).items():
            if path and shells:
                here = shell_key(path)
                merged = list(index.get(here) or [])
                merged.extend(s for s in shells if s not in merged)
                index[here] = merged
    return index


def _binding_file_info(binding: Dict[str, Any], manifests: Dict[str, Dict[str, Any]],
                       path_shells: Optional[Dict[str, List[str]]] = None
                       ) -> List[Tuple[str, str, List[str]]]:
    """该边实际挂上的原文：``[(key|'', 路径, shells)]``（overlay 条目按路径反查继承 shells）。"""
    skill = str(binding.get("skill") or "")
    files = binding.get("files")
    info: List[Tuple[str, str, List[str]]] = []
    table = manifest_files(manifests.get(skill))
    by_path = {shell_key(path): (key, shells) for key, (path, shells) in table.items() if path}
    index = _path_shell_index(manifests) if path_shells is None else path_shells

    def overlay_info(rel: str) -> Tuple[str, str, List[str]]:
        return ("", rel, list(index.get(shell_key(rel)) or []))

    if files is None:
        info.extend((key, path, shells) for key, (path, shells) in sorted(table.items()) if path)
        info.extend(overlay_info(p) for p in _overlay_paths(binding))
        return info
    if isinstance(files, str):
        files = [files]
    for entry in files:
        entry = str(entry)
        if not entry:
            continue
        if _is_literal(entry):
            here = shell_key(entry)
            key, shells = by_path.get(here, ("", list(index.get(here) or [])))
            info.append((key, entry, shells))
        elif entry in table:
            path, shells = table[entry]
            if path:
                info.append((entry, path, shells))
    info.extend(overlay_info(p) for p in _overlay_paths(binding))
    return info


def _pack_shells_declared(manifest: Any) -> Optional[List[str]]:
    """门级 provides.shells——**仅描述用**（修订 3 第 3 条），不参与 gap 判定。"""
    if not isinstance(manifest, dict):
        return None
    provides = manifest.get("provides") if isinstance(manifest.get("provides"), dict) else {}
    raw = provides.get("shells")
    if raw is None:
        raw = provides.get("shell")
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        return [str(x) for x in raw]
    return [str(raw)]


def shell_gap_items(pack_id: str, path: Optional[str] = None,
                    manifests: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """**装配后**的原文级缺口（修订 3）。

    必须按真实装配算：`replace` 会把 base 的 P4 清单整表丢掉，若只看声明过的边就会把
    已被收缩掉的原文（如 model-adapters.md）误报成缺口。轴组合取代表性覆盖：
    combat R1/R2/R3、track 2/3、source 3、previs、以及 4 条不走 stage 的 task。
    """
    merged = _merged_pack(pack_id, path)
    if merged.get("status") == "base":
        return []
    shell = pack_shell(merged)
    if not shell:
        return []
    manifests = load_manifests() if manifests is None else manifests
    out: List[Dict[str, Any]] = []
    seen = set()
    for stage, axes_kw in _GAP_AXIS_COMBOS:
        try:
            _m, records = _resolve_records(pack_id, _axes(**dict(axes_kw, stage=stage)), path,
                                           manifests=manifests)
        except PackError:
            continue
        for record in records:
            for key, rel, declared in record.get("file_info") or ():
                if not rel or not declared or shell in declared:
                    continue
                # 归属门**恒取原文路径首段**（lead 定契约）：overlay 边不带 skill，而
                # SKILL_ROOT 的布局就是「一门一目录」，路径首段即唯一真源。
                # 具名根取根键（`@host/意图分析.md` → `host`）——`@host` 不是门名，登记进 gaps
                # 会把缺口挂到一个不存在的门上，看起来绿、其实没消缺口。
                # 不按 record["skill"] 优先——否则同一条原文会因为"由哪条边挂上来"
                # 得到不同归属，`gaps` 就没法稳定登记（P0 实测三种写法才归零）。
                skill = ref_owner(rel)
                ident = (skill, stage, rel)
                if ident in seen:
                    continue
                seen.add(ident)
                out.append({"pack": pack_id, "shell": shell, "skill": skill, "stage": stage,
                            "file": rel, "key": key, "provides_shells": list(declared)})
    return out


# (stage, 其余轴) —— 覆盖所有带轴谓词的边
_GAP_AXIS_COMBOS: List[Tuple[str, Dict[str, Any]]] = [
    (stage, {"track": "1", "source": "1", "combat": combat, "previs": previs, "client": "pro", "task": task})
    for stage in STAGES
    for combat in ("none", "R1", "R2", "R3")
    for previs in (False,)
    for track in ("1",)
    for task in (None,)
] + [
    ("P0", {"track": track, "source": "1", "combat": "none", "previs": False, "client": "pro", "task": None})
    for track in ("2", "3")
] + [
    ("P0", {"track": "1", "source": "3", "combat": "none", "previs": False, "client": "pro", "task": None}),
    ("P1", {"track": "1", "source": "4", "combat": "none", "previs": False, "client": "pro", "task": None}),
    ("P3", {"track": "1", "source": "1", "combat": "none", "previs": True, "client": "pro", "task": None}),
] + [
    ("P0", {"track": "1", "source": "1", "combat": "none", "previs": False, "client": "pro", "task": task})
    for task in ("route", "lock", "script", "board")
]


def _gap_covers(gap: Dict[str, Any], skill: str, stage: str, path: str, key: str) -> bool:
    if str(gap.get("skill") or "") != skill:
        return False
    if str(gap.get("kind") or "shell_uncovered") != "shell_uncovered":
        return False
    if stage not in _stage_key(gap.get("stage")):
        return False
    target = gap.get("file")
    if target in (None, "", "*"):
        return True
    target = str(target)
    return target in (path, key) or target.endswith(path) or path.endswith(target)


def gap_report(path: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """``{"registered", "unregistered", "stale"}``——壳覆盖缺口成为可查询数据（修订 1/3）。"""
    manifests = load_manifests()
    registered: List[Dict[str, Any]] = []
    unregistered: List[Dict[str, Any]] = []
    stale: List[Dict[str, Any]] = []
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") == "base":
            continue
        shell = pack_shell(merged)
        hit_gaps = set()
        for item in shell_gap_items(pid, path, manifests):
            match = None
            for index, gap in enumerate(merged.get("gaps") or []):
                if _gap_covers(gap, item["skill"], item["stage"], item["file"], item["key"]):
                    match = index
                    break
            entry = dict(item)
            if match is None:
                unregistered.append(entry)
            else:
                entry["note"] = (merged["gaps"][match] or {}).get("note") or ""
                hit_gaps.add(match)
                registered.append(entry)
        for index, gap in enumerate(merged.get("gaps") or []):
            if index not in hit_gaps:
                stale.append({"pack": pid, "skill": gap.get("skill"), "file": gap.get("file"),
                              "stage": list(_stage_key(gap.get("stage"))),
                              "kind": str(gap.get("kind") or "shell_uncovered"),
                              "note": (gap or {}).get("note") or ""})
    return {"registered": registered, "unregistered": unregistered, "stale": stale}


def _resolve_records(pack_id: str, axes: Dict[str, Any], path: Optional[str] = None,
                     root: Optional[str] = None,
                     manifests: Optional[Dict[str, Dict[str, Any]]] = None,
                     total_seconds: Any = None, task_only: bool = False
                     ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """§6 算法 1–5 步：返回 (合并后的 pack, 边级装配记录)。

    ``task_only``：装配「不走 stage 的静态清单」（判据见 ``STAGELESS_TASKS``）。
    只有 ``when`` 里显式写了 ``task`` 的边参与，带 stage 谓词的边（包括没写 stage 的全阶段边）
    一律不命中——``registry.suite_files()`` 对 lock/script/board/route 就是这个语义。
    """
    merged = _merged_pack(pack_id, path, total_seconds)
    if merged.get("status") == "base" and pack_id != "base":
        raise PackError("status=base 的包不可被选：%s" % pack_id)
    manifests = load_manifests(root) if manifests is None else manifests
    path_shells = _path_shell_index(manifests)
    records: List[Dict[str, Any]] = []
    front = 0
    for binding in sort_bindings(merged.get("bindings") or []):
        when = binding.get("when") if isinstance(binding.get("when"), dict) else {}
        if task_only and "task" not in when:
            continue
        if not _hit(when, axes):
            continue
        mode = str(binding.get("mode") or "append")
        if mode not in MODES:
            raise PackError("pack %s: 未知 mode %r" % (pack_id, mode))
        skill = str(binding.get("skill") or "")
        stages = _stages_of(binding.get("when"), axes)
        if mode == "skip":
            records = [r for r in records if r["skill"] != skill]
            continue
        if mode == "replace":
            drop = set(stages)
            records = [r for r in records if not (set(r["stages"]) & drop)]
        paths = _binding_paths(binding, manifests) + _overlay_paths(binding)
        # 装配即校验：绝对路径 / `..` 逃逸 / 空根名 / 无斜杠 / 未知根都必须**抛**，
        # 不能静默拼成 SKILL_ROOT 下的路径（`/etc/passwd` 拼出来甚至 is_file() 为真）。
        for ref in paths:
            _ref_parts(ref)
        record = {"skill": skill, "paths": paths,
                  "file_info": _binding_file_info(binding, manifests, path_shells),
                  "mode": mode, "stages": stages, "binding": binding,
                  "order": int(binding.get("order", 0) or 0)}
        if mode == "prepend":
            records.insert(front, record)
            front += 1
        else:
            records.append(record)
    # status=base 是「待继承的片段」：limits 故意为空，requires 只在完整路线上判。
    if merged.get("status") != "base":
        _check_requires(merged, records, manifests, pack_id)
    return merged, records


def _check_requires(merged: Dict[str, Any], records: List[Dict[str, Any]],
                    manifests: Dict[str, Dict[str, Any]], pack_id: str) -> None:
    """§6 第 6 步：requires 不被 pack 满足 → 抛（装不上，不静默降级）。"""
    facts = _pack_facts(merged)
    for skill in dict.fromkeys(r["skill"] for r in records):
        manifest = manifests.get(skill)
        if not isinstance(manifest, dict):
            continue
        requires = manifest.get("requires")
        if not isinstance(requires, dict):
            continue
        for name, cond in requires.items():
            if name not in facts:
                raise PackError("pack %s 挂不起技能 %s：requires.%s 在 limits/caps/slots 里没有对应事实"
                                % (pack_id, skill, name))
            if not _eval_condition(facts, name, cond):
                raise PackError("pack %s 挂不起技能 %s：requires.%s=%r 不满足（实际 %r）"
                                % (pack_id, skill, name, cond, facts.get(name)))


def resolve_files(pack_id: str, stage: Optional[str] = None, track: str = "1", source: str = "1",
                  combat: str = "none", previs: bool = False, client: str = "pro",
                  path: Optional[str] = None, task: Optional[str] = None) -> List[str]:
    """该路线要读的原文引用，去重保序（**返回规范形原样**，含 ``@host/`` 前缀，不展平）。

    裸引用相对 ``roots.suite``（= ``SKILL_ROOT``），``@<root>/<rel>`` 相对 ``roots.<root>``。
    翻译给现网消费方是显式的一步：**接线 ``registry.suite_files()`` 时用 ``to_suite_refs()``**
    （``@host/x.md`` → ``host/x.md``），别改本函数的返回形态——规范形是 lint 与索引反查落点的基础。

    两种装配模式（对齐 ``registry.suite_files()`` 的两副面孔）：

    1. **task-only**：``task`` ∈ ``lock|script|board|route`` 且**没有显式给 stage** →
       只装配 ``when`` 里带 ``task`` 的边；任何带 stage 谓词的边一律不命中（连没写 stage 的
       全阶段边也不给，除非它显式带这个 task）。所以 ``resolve_files("wan3-30", task="lock")``
       装出来的就是 ``registry.LOCK_FILES`` 那六条，不会混进 P4 的 feed 原文。
    2. **stage 装配**：给了 ``stage``（显式，或由 ``asset|storyboard|feed|qc`` 反推）→ 走阶段/轴边，
       此时 ``when:{task: …}`` 的边只在 ``task`` 显式相等时命中（P0 等价矩阵靠的就是这一点：
       不给 task 时四条 task 边全部不命中）。

    历史兼容位：``stage`` 与 ``task`` **都不给** → 落 ``P3``（``_normalize_stage`` 的既有兜底，
    等价于现状 ``STAGE_FILES.get(stage, P3)``）。这是为了让坏调用不静默拿到 P4；**P1 接线后应移除**，
    调用方一律显式写 ``stage=`` 或 ``task=``。
    """
    stageless = str(task or "") in STAGELESS_TASKS
    if stageless and stage is not None:
        # registry.suite_files() 对这四条清单是直接返回、从不与 stage 合并；静默混合会让
        # 调用方以为自己拿到了静态清单，实际混进了阶段原文。宁可炸。
        raise PackError("task=%s 是不走阶段的静态清单，不接受 stage=%s；二选一" % (task, stage))
    task_only = stageless
    axes = _axes(stage, track, source, combat, previs, client, task)
    if task_only:
        # 无 stage 可匹配：把 stage 轴置空，带 stage 谓词的边在 _hit 里就必然落空。
        axes["stage"] = ""
    records = _resolve_records(pack_id, axes, path, task_only=task_only)[1]
    out: List[str] = []
    seen = set()
    for record in records:
        for rel in record["paths"]:
            if rel not in seen:
                seen.add(rel)
                out.append(rel)
    return out


def resolve_slots(pack_id: str, stage: Optional[str] = None, path: Optional[str] = None,
                  total_seconds: Any = None, task: Optional[str] = None) -> Dict[str, Any]:
    """装配后该阶段的槽值表（program slot）。无来源即 ``PackError``（fail closed）。

    ``total_seconds`` 是**成片总时长**：只影响派生层（``facts.*``），尤其是 ``seam_gate``——
    该槽的值现在来自 ``derive_pack_facts``，不再来自 ``caps``。不给总时长就得到
    ``"unknown"``（保守值，不猜），要真值得由调用方把项目时长传进来。

    装配模式与 ``resolve_files`` **同规则**（否则同一个 task 在两个入口拿到不同的东西）：
    ``task`` ∈ ``STAGELESS_TASKS`` → task-only，且**不许同时给 ``stage``**（给就 ``PackError``）；
    其余情况 ``stage`` 缺省仍是 ``P4``（历史缺省，被 E/M/N 组测试依赖）。
    """
    stageless = str(task or "") in STAGELESS_TASKS
    if stageless and stage is not None:
        raise PackError("task=%s 是不走阶段的静态清单，不接受 stage=%s；二选一" % (task, stage))
    axes = _axes("" if stageless else (stage or "P4"), "1", "1", "none", False, "pro", task)
    merged, records = _resolve_records(pack_id, axes, path, total_seconds=total_seconds,
                                       task_only=stageless)
    manifests = load_manifests()
    values: Dict[str, Any] = {}
    pack_slots = merged.get("slots") if isinstance(merged.get("slots"), dict) else {}
    partial = merged.get("status") == "base"          # base 无 limits：槽只尽量填，不 fail closed
    names = set(pack_slots)
    froms: Dict[str, str] = {}
    defaults: Dict[str, Any] = {}
    for record in records:
        slots = record["binding"].get("slots")
        if isinstance(slots, dict):
            values.update(slots)                       # 1. binding.slots（装配序，后者覆盖前者）
            names |= set(slots)
        manifest = manifests.get(record["skill"])
        if isinstance(manifest, dict) and isinstance(manifest.get("slots"), dict):
            for name, spec in manifest["slots"].items():
                names.add(name)
                if isinstance(spec, dict):
                    if isinstance(spec.get("from"), str) and spec["from"] not in froms:
                        froms[name] = spec["from"]     # 3. manifest 指名的 pack 路径（§3 slots.from）
                    if "default" in spec and name not in defaults:
                        defaults[name] = spec["default"]

    for name in sorted(names):
        if name in values:
            continue
        if name in pack_slots:                         # 2. pack.slots
            values[name] = pack_slots[name]
            continue
        if name in froms:                              # 3a. manifest 的 from 路径
            got = _lookup(merged, froms[name])
            if got is not _MISSING:
                values[name] = got
                continue
            if partial:
                continue
            raise PackError("pack %s stage %s：槽 %r 的 from=%r 在该包取不到值"
                            % (pack_id, axes["stage"], name, froms[name]))
        if name in defaults:                           # 3b. manifest 默认值
            values[name] = defaults[name]
            continue
        if partial:
            continue
        raise PackError("pack %s stage %s：槽 %r 无来源"
                        "（binding.slots / pack.slots / manifest.slots[*].from|.default 均无）"
                        % (pack_id, axes["stage"], name))
    # seam_gate 由派生层兜住（数据里已无此常量）：happywan-45/wan3-30 的 P4 被 replace 收缩后
    # 总控门不在场、没有任何 manifest 声明这个槽名，但程序侧（段缝锁判据）照样要读它。
    # 只在别处都没给值时灌，槽优先级不变（binding.slots > pack.slots > from > default）。
    derived = merged.get("facts") if isinstance(merged.get("facts"), dict) else {}
    if not partial:
        for name in DERIVED_SLOT_NAMES:
            if name not in values and derived.get(name) is not None:
                values[name] = derived[name]
    return {name: _render_value(values[name], merged) for name in sorted(values)}


# --------------------------------------------------------------------- 能力卡

def _card_num(value: Any) -> str:
    """秒数/字数一律去掉多余的 .0，保证卡片逐字节确定（45.0 → 45）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value if value is not None else "-")
    number = float(value)
    return str(int(number)) if number.is_integer() else ("%g" % number)


def _card_sections(stage: Any) -> Tuple[int, ...]:
    """stage **只用来裁剪内容**：P1/P3 这类写稿阶段给 1、2、7；P4/P5 给全部。未知 stage 落 P3。"""
    name = _normalize_stage(stage)
    return CARD_SECTIONS_BY_STAGE.get(name, CARD_SLIM_SECTIONS)


def render_capability_card(pack_id: str, total_seconds: Any = None, stage: str = "P4",
                           path: Optional[str] = None) -> str:
    """给大模型读的**事实卡**：纯数据渲染、确定性强、不含模型名、不留未渲染占位符。

    数字一律来自三处——``limits``（能力上限）、``derive_pack_facts``（派生量）、
    ``packing``（切分偏好）。不写壳字段名、不写协议键：那属于另一件事（装配层）。
    ``total_seconds`` 缺席时凡依赖总时长的一句话都不写（宁可少写，不许编）。
    """
    merged = _merged_pack(pack_id, path, total_seconds)
    limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
    caps = merged.get("caps") if isinstance(merged.get("caps"), dict) else {}
    packing = merged.get("packing") if isinstance(merged.get("packing"), dict) else {}
    continuity = caps.get("continuity") if isinstance(caps.get("continuity"), dict) else {}
    facts = merged.get("facts") if isinstance(merged.get("facts"), dict) else _facts_of(merged, total_seconds)
    want = set(_card_sections(stage))
    unit_min, unit_max = facts.get("unit_min"), facts.get("unit_max")
    total = _as_total(total_seconds)
    lines: List[str] = []

    if 1 in want:
        if unit_max is None:
            lines.append("- 单段时长窗：本包未声明 limits.unit_seconds，按单段上限处理不了任何时长。")
        else:
            span = "单段时长窗 %s–%s 秒" % (_card_num(unit_min), _card_num(unit_max))
            if facts.get("smart_duration"):
                lines.append("- %s；支持智能时长（秒数可交给模型按内容定，但仍不得超 %s 秒）。"
                             % (span, _card_num(unit_max)))
            else:
                lines.append("- %s；不支持智能时长，每段秒数必须显式给定。" % span)
            if total is not None:
                if facts.get("seam_gate") == "none":
                    lines.append("- 本片 %s 秒 → 一段就够（单段上限 %s 秒可覆盖全片），可一次成片，不涉及段缝。"
                                 % (_card_num(total), _card_num(unit_max)))
                else:
                    extra = ""
                    if facts.get("tail_seconds") is not None:
                        extra = "，尾段 %s 秒" % _card_num(facts["tail_seconds"])
                    lines.append("- 本片 %s 秒 → 至少 %s 段（单段上限 %s 秒%s）；必须走段缝衔接，"
                                 "每段结尾要为下一段留可接续的画面状态。"
                                 % (_card_num(total), _card_num(facts.get("min_units")),
                                    _card_num(unit_max), extra))
    if 2 in want:
        ref = limits.get("ref") if isinstance(limits.get("ref"), dict) else {}
        quota = []
        for key, label, cmp, unit in (("image", "参考图", "≤", "张"),
                                      ("video", "参考视频", "≤", "条"),
                                      ("audio", "参考音频", "≤", "条"),
                                      ("video_total_s", "参考视频总时长", "≤", "秒"),
                                      ("audio_total_s", "参考音频总时长", "≤", "秒"),
                                      ("video_file_mb", "单个视频文件", "≤", "MB"),
                                      ("audio_file_mb", "单个音频文件", "≤", "MB"),
                                      ("video_fps_min", "参考视频帧率下限", "≥", "fps"),
                                      ("video_fps_max", "参考视频帧率上限", "≤", "fps")):
            if key in ref:
                value = ref[key]
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value <= 0:
                    quota.append("无%s" % label)      # 0 = 这条路线根本没有该通道，别写成「≤0 条」
                elif cmp == "≤":
                    quota.append("%s ≤%s %s" % (label, _card_num(value), unit))
                else:
                    quota.append("%s ≥%s %s" % (label, _card_num(value), unit))
        lines.append("- 素材配额：%s。" % ("；".join(quota) if quota else "本包未声明 limits.ref"))
    if 3 in want:
        if caps.get("frames_vs_reference_mutex"):
            lines.append("- 通道约束：首尾帧与参考素材互斥——选了首尾帧就没有参考素材位，"
                         "要图就得放弃首尾帧，二者不可兼得。")
        else:
            lines.append("- 通道约束：首尾帧与参考素材可同用，不互斥。")
    if 4 in want:
        extend = str(continuity.get("extend") or "none")
        means = ["- 衔接手段：%s" % CARD_EXTEND_TEXT.get(extend, "续写方式未声明（extend=%s）" % extend)]
        means.append("可用参考视频续接" if continuity.get("reference_video") else "无参考视频通道")
        means.append("可用首帧锚定" if continuity.get("first_frame") else "不支持首帧锚定")
        if caps.get("tail_source"):
            means.append(CARD_TAIL_SOURCE_TEXT.get(str(caps["tail_source"]),
                                                   "尾帧来源 %s" % caps["tail_source"]))
        lines.append(means[0] + "；" + "；".join(means[1:]) + "。")
    if 5 in want:
        specs = ["帧率 %s" % _card_num(limits["fps"])] if "fps" in limits else []
        if limits.get("resolutions"):
            specs.append("分辨率 %s" % "/".join(str(x) for x in limits["resolutions"]))
        if limits.get("ratios"):
            specs.append("画幅 %s" % "/".join(str(x) for x in limits["ratios"]))
        lines.append("- 输出规格：%s。" % ("；".join(specs) if specs else "本包未声明输出规格（只交付文本）"))
    if 6 in want:
        budget = limits.get("char_budget")
        budget = list(budget) if isinstance(budget, (list, tuple)) and len(budget) == 2 else [None, None]
        soft, hard = budget
        if hard is None:
            lines.append("- 正文预算：本包未声明 limits.char_budget。")
        else:
            lines.append("- 正文预算：软上限 %s 字、硬上限 %s 字（超软上限要压缩，超硬上限直接判不合格）。"
                         % (_card_num(soft), _card_num(hard)))
    if 7 in want:
        prefer = str(packing.get("prefer") or "")
        text = CARD_PREFER_TEXT.get(prefer, "切分偏好未声明（prefer=%s）" % (prefer or "空"))
        target = facts.get("pack_target")
        floor = facts.get("unit_min")
        if target is None:
            lines.append("- 切分偏好：%s。" % text)
        else:
            lines.append("- 切分偏好：%s；每段目标 %s 秒，最后一段允许短于目标但不短于 %s 秒。"
                         % (text, _card_num(target), _card_num(floor)))
        # 尾段过短是切分质量信号：模型自己能改的就是「换个切点、把两段写均衡」，所以这句要进卡。
        tail = facts.get("tail_seconds")
        if (tail is not None and unit_max is not None
                and tail < math.ceil(float(unit_max) / CARD_TAIL_SHORT_DIVISOR)):
            lines.append("- 尾段只剩 %s 秒（单段上限 %s 秒），太短了：建议改切点，重排成更均衡的两段，"
                         "别留一条几秒的尾巴。" % (_card_num(tail), _card_num(unit_max)))
        # 段缝上的接续规程（出处见常量注释）：四种手段、首帧只在三种情形被批准。
        # action_continuous 是程序拆镜时亲手造的标记、正是**批准**缝合的位置，不是「不可切的定格处」。
        lines.append("- 段缝可选的接续手段只有四种：%s。" % "、".join(SEAM_OPTIONS))
        lines.append("- 只有这三种切点允许用首帧接续：%s；其余切点（对话拆分、剧情连续、同场景切换"
                     "这类离散镜头）一律改用参考素材锁角色一致性，别把首帧当默认。"
                     % "、".join(FIRST_FRAME_CASES))
        if caps.get("frames_vs_reference_mutex"):
            lines.append("- 本路线首帧与参考素材互斥：选了首帧接续就没有参考素材位，一次只能要一样。")
        extend = str(continuity.get("extend") or "none")
        if extend == "protocol_extend":
            lines.append("- 用 extend 续写时：ratio 强制 adaptive、media 只能是参考视频、输入与输出都计费。")
        elif extend == "none":
            lines.append("- 本路线不支持延长（无协议级 extend），跨段一致只能靠首帧或参考素材。")
    body = "\n".join(lines)
    return body if not body or body.endswith("\n") else body + "\n"


# --------------------------------------------------------------------- 兼容层

def _lock_value(locks: Any) -> str:
    """从旧 locks 里取模型身份值：dict 支持 route/pack/model，字符串原样。"""
    if locks is None:
        return ""
    if isinstance(locks, str):
        return locks
    if isinstance(locks, dict):
        route = locks.get("route")
        if isinstance(route, dict) and route.get("pack"):
            return str(route["pack"])
        if route:
            return str(route)
        for key in ("pack", "model"):
            if locks.get(key) is not None:
                return str(locks[key])
        return ""
    return str(locks)


def alias_map(path: Optional[str] = None) -> Dict[str, str]:
    """所有 pack 的 ``alias_of`` 合成旧锁值表。"""
    out: Dict[str, str] = {}
    for pid, pack in sorted(pack_index(path).items()):
        aliases = pack.get("alias_of")
        if not isinstance(aliases, dict):
            continue
        for old, target in aliases.items():
            out[str(old)] = str(target or pid)
    return out


def pack_for_locks(locks: Any) -> str:
    """旧锁值（``h3`` / ``2.5`` / ``2.0`` / ``""``）或新 pack id → pack id。"""
    value = _lock_value(locks)
    index = pack_index()
    aliases = alias_map()
    current = value
    walked = [value]
    for _ in range(len(index) + len(aliases) + 2):
        if current in index:
            return current
        if current in aliases:
            current = aliases[current]
            if current in walked:
                raise PackError("alias_of 成环：%s" % " -> ".join(walked + [current]))
            walked.append(current)
            continue
        raise PackError("无法把旧锁值 %r 翻译成路线包：既不是 pack id，也不在任何 alias_of 表里" % value)
    raise PackError("alias_of 解析超限：%s" % value)


def reverse_index(path: Optional[str] = None) -> Dict[str, List[str]]:
    """``{skill_id: [pack_id, ...]}``，含继承来的边（§1 不变式 4）。"""
    out: Dict[str, List[str]] = {}
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        for binding in merged.get("bindings") or []:
            skill = str(binding.get("skill") or "")
            if skill and pid not in out.setdefault(skill, []):
                out[skill].append(pid)
    return {k: out[k] for k in sorted(out)}


def binding_edges(path: Optional[str] = None) -> Dict[str, List[Tuple[str, Dict[str, Any]]]]:
    """``{skill_id: [(pack_id, binding), ...]}``（含继承），供 lint 与索引复用。"""
    out: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        for binding in merged.get("bindings") or []:
            out.setdefault(str(binding.get("skill") or ""), []).append((pid, binding))
    return out


# --------------------------------------------------------------------- lint

def _normalize_stage(stage: Any) -> str:
    """阶段名归一。`None`/空 = 未给（走调用方的历史兼容分支）；**给了但不认识 = PackError**。

    旧行为是 `slice_context.STAGE_FILES.get(stage.upper(), STAGE_FILES["P3"])`：用户从 RPC 传错
    stage（`AI/api.py:76/126/432` 直接把 `params["stage"]` 传进来）会被悄悄换成 P3 的原文集。
    这类静默替代正是 P1 要消灭的对象，所以不再对齐它——未知阶段一律炸，错误里带上合法值。
    """
    name = str(stage or "").upper()
    if not name:
        return "P3"
    if name not in STAGES:
        raise PackError("未知阶段 %r，合法值是 %s（不给阶段请用 task= 或留空）"
                        % (stage, ",".join(STAGES)))
    return name


def _axes(stage: Any, track: Any, source: Any, combat: Any, previs: Any, client: Any,
          task: Any = None) -> Dict[str, Any]:
    """task 轴缺省由 stage 推（registry.py:571 的 asset→P2 … qc→P5）；不走 stage 的 task 需显式传。"""
    name = _normalize_stage(stage)
    resolved = str(task) if task else TASK_BY_STAGE.get(name, "")
    return {"stage": name, "track": str(track), "source": str(source),
            "combat": str(combat or "none").upper(), "previs": bool(previs),
            "client": str(client), "task": resolved}


def _is_literal(entry: str) -> bool:
    return "/" in entry or entry.endswith(".md")


def _lint_limits(pid: str, pack: Dict[str, Any], problems: List[str]) -> None:
    """§8 规则 4（改）：``ui.total_presets`` 是**成片总时长**预设——
    只要求「正整数且 ≥ limits.unit_seconds[0]」（红）；大于单段上限的项**不算违规**，
    它只是在说「这条预设必然多段」，交给 ``lint_hints`` 提示（单段上限本身已进派生层）。
    """
    limits = pack.get("limits") if isinstance(pack.get("limits"), dict) else {}
    seconds = limits.get("unit_seconds")
    if seconds is None:
        if pack.get("status") != "base":
            problems.append("%s: 缺 limits.unit_seconds" % pid)
        return
    if not (isinstance(seconds, (list, tuple)) and len(seconds) == 2):
        problems.append("%s: limits.unit_seconds 必须是 [min, max]" % pid)
        return
    low, high = seconds[0], seconds[1]
    if not (isinstance(low, (int, float)) and isinstance(high, (int, float)) and low <= high):
        problems.append("%s: limits.unit_seconds 区间非法 %r" % (pid, list(seconds)))
        return
    ui = pack.get("ui") if isinstance(pack.get("ui"), dict) else {}
    for preset in ui.get("total_presets") or []:
        if isinstance(preset, bool) or not isinstance(preset, int) or preset <= 0:
            problems.append("%s: ui.total_presets 含 %r，必须是**正整数**秒（成片总时长）" % (pid, preset))
            continue
        if isinstance(low, (int, float)) and preset < low:
            problems.append("%s: ui.total_presets 含 %r，低于本包单段下限 %r（一段都装不下）"
                            % (pid, preset, low))
    ref = limits.get("ref") if isinstance(limits.get("ref"), dict) else {}
    for name, value in (ui.get("ref_slots") or {}).items():
        if name in ref and isinstance(value, (int, float)) and value > ref[name]:
            problems.append("%s: ui.ref_slots.%s=%r 超 limits.ref.%s=%r" % (pid, name, value, name, ref[name]))
    validator = pack.get("validator") if isinstance(pack.get("validator"), dict) else {}
    args = validator.get("args") if isinstance(validator.get("args"), dict) else {}
    for name, want in (("min_seconds", low), ("max_seconds", high)):
        if name in args:
            got = _render_value(args[name], pack)
            if got != want:
                problems.append("%s: validator.args.%s=%r 与 limits.unit_seconds 不同源（应为 %r）"
                                % (pid, name, got, want))


def _lint_runtime(pid: str, merged: Dict[str, Any], problems: List[str]) -> None:
    """``runtime`` 块（运维事实）：只认 RUNTIME_KEYS 里登记过的键名。

    为什么要有这条红：看门狗读的是 ``runtime.render_max_wait_s``，一个拼错的键名
    （``render_max_wait`` / ``max_wait_s``）不会抛、只会静默落回 base 的默认档——
    现象是"改了包没生效"，与 P2 之前那条「静默降级」老毛病同型。
    """
    runtime = merged.get("runtime") if isinstance(merged.get("runtime"), dict) else {}
    for name, value in runtime.items():
        if str(name).startswith("_"):
            continue
        if name not in RUNTIME_KEYS:
            problems.append("%s: runtime 含未登记的键 %r（合法键：%s）—— 拼错的键不会生效，"
                            "只会静默落回 base 默认档" % (pid, name, " ".join(RUNTIME_KEYS)))
            continue
        if value is None:
            continue                                   # null = 有意声明"这条包没有这个事实"
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            problems.append("%s: runtime.%s=%r 必须是**正数秒/次**（或 null 表示未登记）"
                            % (pid, name, value))
    wait = runtime.get(RUNTIME_WAIT_KEY)
    if isinstance(wait, (int, float)) and not isinstance(wait, bool) and wait < 60:
        problems.append("%s: runtime.render_max_wait_s=%r 小于一分钟——厂商侧并发 5、排队上限 500，"
                        "比一次排队抖动还短的时限只会把正常任务判成超时" % (pid, wait))


def _lint_when_values(where: str, when: Dict[str, Any]) -> List[str]:
    """轴值拼写检查：拼错的值不会报错、只会让边静默不命中——这比报错更坏。"""
    problems: List[str] = []
    allowed = {"stage": set(STAGES), "client": set(CLIENTS), "task": set(TASKS),
               "track": {"1", "2", "3", "4"}, "source": {"1", "2", "3", "4"},
               "combat": {"none", "R1", "R2", "R3"}}
    for name, expected in (when or {}).items():
        domain = allowed.get(name)
        if domain is None:
            continue
        values = list(expected) if isinstance(expected, (list, tuple)) else [expected]
        for value in values:
            if name == "previs":
                continue
            if not isinstance(value, bool) and str(value) not in domain and str(value).upper() not in domain:
                problems.append("%s: when.%s=%r 不在取值域 %s（拼错=静默不命中）"
                                % (where, name, value, " ".join(sorted(domain))))
    return problems


def _derived_residue(blob: Any, prefix: str = "") -> List[str]:
    """数据里再出现的**派生量数据键**（不看散文：只匹配 dict 的键名，值与注释一律放过）。

    这四个数是「单段上限 × 成片总时长」的函数，写回常量就会与 ``locks.py`` 的现网推导打架
    （wan3-30 当年的 seam_gate=multi 就是活例），所以残留必须判红。
    """
    out: List[str] = []
    if isinstance(blob, dict):
        for key, value in blob.items():
            name = str(key)
            if name.startswith("_"):
                continue
            here = "%s.%s" % (prefix, name) if prefix else name
            if name in REMOVED_DERIVED_FIELDS:
                out.append(here)
            out.extend(_derived_residue(value, here))
    elif isinstance(blob, (list, tuple)):
        for index, value in enumerate(blob):
            out.extend(_derived_residue(value, "%s[%d]" % (prefix, index)))
    return out


def _gate_repair_budget():
    """``config/gate_policy.json`` 里快出通道给自动返修的额度（``fast-stage-revise.budget.model``）。

    读的是**数据文件**（不是 Python 模块），所以不违反本模块的零项目依赖纪律。
    读不到就返回 None：lint 跳过这条交叉校验，而不是拿一个猜的数去判红。
    """
    try:
        policy = _load_json(GATE_POLICY_PATH)
    except PackError:
        return None
    if not isinstance(policy, dict):
        return None
    for rule in policy.get("fast") or []:
        if isinstance(rule, dict) and str(rule.get("id")) == GATE_REPAIR_RULE_ID:
            budget = rule.get("budget")
            if isinstance(budget, dict) and _is_pos_number(budget.get("model")):
                return int(budget["model"])
            return None
    return None


def _lint_packing(pid: str, declared: Dict[str, Any], merged: Dict[str, Any],
                  problems: List[str]) -> None:
    """``packing`` 块：每条包必给（继承也算给过），枚举/区间/裁决-兜底搭配不合法即红。

    ``decider=model`` 时 ``fallback`` 只能是 ``dp`` 或 ``none`` ——**不许出现 clamp/静默重切**：
    把切分失败的兜底藏进数据值里，等于给静默降级又开一条路（本仓库的老毛病）。
    """
    if not isinstance(declared.get("packing"), dict):
        problems.append("%s: 缺 packing 块（切分裁决权必须显式写进路线包，不许靠默认）" % pid)
    packing = merged.get("packing") if isinstance(merged.get("packing"), dict) else {}
    if not packing:
        return
    for key in PACKING_KEYS:
        if key not in packing:
            problems.append("%s: packing 缺必填键 %s（必填：%s）" % (pid, key, " ".join(PACKING_KEYS)))
    for key, domain, want in (("prefer", PACKING_PREFER, "prefer"),
                              ("decider", PACKING_DECIDERS, "decider"),
                              ("fallback", PACKING_FALLBACKS, "fallback"),
                              ("escalate_to", PACKING_ESCALATIONS, "escalate_to")):
        if key not in packing:
            continue
        value = packing.get(key)
        if not isinstance(value, str) or value not in domain:
            problems.append("%s: packing.%s=%r 不在枚举 %s" % (pid, want, value, " ".join(domain)))
    if "max_repair" not in packing:
        pass                                   # 缺键已在上面报过
    elif not isinstance(packing.get("max_repair"), dict):
        problems.append("%s: packing.max_repair=%r 必须是**按端分档**的对象 {fast, refine}"
                        "（快出与精修的返修额度不同，标量就是给 Basic 纸面预算）"
                        % (pid, packing.get("max_repair")))
    else:
        repair = packing["max_repair"]
        for slot in PACKING_REPAIR_SLOTS:
            if slot not in repair:
                problems.append("%s: packing.max_repair 缺 %r 档（必填：%s）"
                                % (pid, slot, " ".join(PACKING_REPAIR_SLOTS)))
                continue
            value = repair[slot]
            if isinstance(value, bool) or not isinstance(value, int) or not (
                    PACKING_REPAIR_RANGE[0] <= value <= PACKING_REPAIR_RANGE[1]):
                problems.append("%s: packing.max_repair.%s=%r 必须是 %d..%d 的整数"
                                % (pid, slot, value, PACKING_REPAIR_RANGE[0], PACKING_REPAIR_RANGE[1]))
        # 数据声称的返修次数比门真给的额度多 = 假承诺（快出只有 1 次，超了直接 error 卡住）。
        budget = _gate_repair_budget()
        fast = repair.get("fast")
        if budget is not None and isinstance(fast, int) and not isinstance(fast, bool) and fast > budget:
            problems.append("%s: packing.max_repair.fast=%r 超 config/gate_policy.json 的 "
                            "%s.budget.model=%r（门给不了这么多自动返修，数据在许假承诺）"
                            % (pid, fast, GATE_REPAIR_RULE_ID, budget))
        refine = repair.get("refine")
        if isinstance(refine, int) and not isinstance(refine, bool) and refine > REPAIR_LIMIT_REFINE:
            problems.append("%s: packing.max_repair.refine=%r 超现网精修返修上限 %d"
                            "（end/stage_runner.py 的 REPAIR_LIMIT）" % (pid, refine, REPAIR_LIMIT_REFINE))
    if packing.get("decider") == "model" and packing.get("fallback") not in PACKING_FALLBACKS:
        problems.append("%s: decider=model 时 fallback 只能是 dp 或 none（现为 %r）——"
                        "clamp/静默重切这类兜底禁止出现在数据里" % (pid, packing.get("fallback")))
    # model+none 是**合法**组合（这条路线没有算术兜底，L3 直接 escalate），别判红。
    if packing.get("decider") == "dp" and packing.get("fallback") == "dp":
        problems.append("%s: packing decider=dp 又拿 dp 当 fallback —— 自己兜自己，等于没兜底；"
                        "老算法路线写 fallback=none（minih3-15 就是）" % pid)
    # 第 8 条（防漂移）：首尾帧与参考素材互斥是**客户端全局硬拒**，不是厂商特性——
    # AI/qwen_api/video.py:347-348 拼 media 时直接 raise（与平台无关），
    # end/seam_ledger.py:1087-1088 同判、:336-344 的 _first_frame() 把 images 写死为空。
    # 模型裁决的路线若声明 mutex=false，P2 的 G3 会比现网**更松**，放过今天直接 FAIL 的段缝账。
    if merged.get("status") != "base" and packing.get("decider") == "model":
        caps_blob = merged.get("caps") if isinstance(merged.get("caps"), dict) else {}
        if caps_blob.get("frames_vs_reference_mutex") is not True:
            problems.append("%s: decider=model 却把 caps.frames_vs_reference_mutex 写成 %r —— "
                            "首尾帧与参考素材互斥是客户端全局硬拒（AI/qwen_api/video.py:347-348、"
                            "end/seam_ledger.py:1087-1088），声明 false 会让段缝机检比生产更松"
                            % (pid, caps_blob.get("frames_vs_reference_mutex")))
    override = packing.get("target_override")
    if override is not None and not _is_pos_number(override):
        problems.append("%s: packing.target_override=%r 必须是 null 或正整数秒" % (pid, override))
    elif override is not None:
        limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
        seconds = limits.get("unit_seconds")
        high = seconds[1] if isinstance(seconds, (list, tuple)) and len(seconds) == 2 else None
        if isinstance(high, (int, float)) and override > high:
            problems.append("%s: packing.target_override=%r 大于 limits.unit_seconds[1]=%r —— "
                            "目标段长不可能超过单段硬上限（derive 的 pack_target 会被上限夹住，"
                            "数据自相矛盾）" % (pid, override, high))


def _lint_capability_cards(path: Optional[str] = None) -> List[str]:
    """能力卡抽样：每条**可选**包 × total ∈ {None, 45, 60} 渲染一遍，脏了就红。

    判据两条——出现模型名 token（等于把耦合从 ``if`` 搬进正文）、出现未渲染的 ``{{``
    （槽没接上就让模型读字面占位符，是 P2.5 最怕的静默事故）。
    """
    problems: List[str] = []
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") == "base":
            continue
        for total in CARD_SAMPLE_TOTALS:
            try:
                card = render_capability_card(pid, total, "P4", path)
            except PackError as exc:
                problems.append("能力卡渲染失败: %s total=%r → %s" % (pid, total, exc))
                continue
            if "{{" in card or "}}" in card:
                problems.append("能力卡残留未渲染占位符: %s total=%r" % (pid, total))
            lowered = card.lower()
            for token in CARD_MODEL_TOKENS:
                if re.search(token, lowered):
                    problems.append("能力卡含模型名 token: %s total=%r 命中 /%s/" % (pid, total, token))
    return problems


def lint_hints(path: Optional[str] = None) -> List[str]:
    """不判失败、但 lead 该看见的提示（已登记缺口是否命中、base 上被跳过的 requires 等）。"""
    hints: List[str] = []
    # 遗留别名：裸 `host/…` 等价 `@host/…`（与 registry._suite_path() 同形，不报错），
    # 但两种拼法长期并存 = 每次 grep 都要写两个模式、也分不清哪个是权威。只提示不改数据。
    legacy: Dict[str, List[str]] = {}
    for pid, pack in sorted(pack_index(path).items()):
        for binding in pack.get("bindings") or []:
            refs = ([str(e) for e in (binding.get("files") or []) if _is_literal(str(e))]
                    + _overlay_paths(binding))
            hits = sorted({r for r in refs if is_legacy_ref(r)})
            if hits:
                legacy[pid] = hits
    if legacy:
        hints.append("这些边写的是遗留裸 %s/…（等价 @%s/…；根表落地后建议改用规范形，便于以后删掉别名）：%s"
                     % (LEGACY_HOST_ALIAS, LEGACY_HOST_ALIAS,
                        "; ".join("%s: %s" % (pid, " ".join(refs)) for pid, refs in sorted(legacy.items()))))
    # 成片总时长预设 > 单段上限：不是违规，是在说「按这条预设拍，必然要多段」。
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") == "base":
            continue
        limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
        seconds = limits.get("unit_seconds")
        high = seconds[1] if isinstance(seconds, (list, tuple)) and len(seconds) == 2 else None
        ui = merged.get("ui") if isinstance(merged.get("ui"), dict) else {}
        over = [p for p in (ui.get("total_presets") or [])
                if isinstance(p, int) and not isinstance(p, bool) and high is not None and p > high]
        if over:
            hints.append("%s: ui.total_presets 的 %s 大于单段上限 %s —— 选这些总时长必然多段，"
                         "seam_gate 由 derive 现推为 multi" % (pid, "/".join(str(x) for x in over), high))
    manifests = load_manifests()
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") != "base":
            continue
        skipped = []
        for binding in merged.get("bindings") or []:
            skill = str(binding.get("skill") or "")
            manifest = manifests.get(skill)
            if isinstance(manifest, dict) and (manifest.get("requires") or {}):
                skipped.append("%s requires=%s" % (skill, json.dumps(manifest["requires"], ensure_ascii=False,
                                                                      sort_keys=True)))
        if skipped:
            hints.append("base 不判 requires（limits 为空），继承到具体路线后才求值：%s" % "; ".join(skipped))
    for item in gap_report(path)["stale"]:
        hints.append("已登记缺口当前未命中：%s ← %s %s %s（登记可留待标注落地，或删）" % (
            item["pack"], item["skill"], item.get("file") or "", ",".join(item["stage"])))
    vague: Dict[str, set] = {}
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        shell = pack_shell(merged)
        if merged.get("status") == "base" or not shell:
            continue
        for binding in merged.get("bindings") or []:
            skill = str(binding.get("skill") or "")
            gate_shells = _pack_shells_declared(manifests.get(skill))
            if gate_shells and shell not in gate_shells:
                vague.setdefault(pid, set()).add("`%s`→%s" % (skill, ",".join(gate_shells)))
    for pid, items in sorted(vague.items()):
        hints.append("%s: 这些门的门级 provides.shells 不含本路线壳（仅描述性字段，判缺看原文级 shells）：%s"
                     % (pid, " ".join(sorted(items))))
    try:
        marks = vendor_doc_lines(path)
    except PackError:
        marks = []
    if marks:
        hints.append("pack:vendor-doc 豁免：%s 这些行引用的是**厂商文档原值**，stale_number 已跳过"
                     "（路线实际能用多久以 render_capability_card 为准，别把这里的数当上限抄进正文）：%s"
                     % (len(marks), ", ".join("%s:%d" % (m["file"], m["line"]) for m in marks)))
    return hints


# --------------------------------------------------------------------- 写死数字

# 显式豁免：**厂商文档原值**的引用行（在行末写 ``<!-- pack:vendor-doc -->``）。
# 引用官方手册里的数字（例：wan-adapter.md 的「万相单段 2–30 秒」）不是「把路线上限写死」，
# 同句已经明写「这一稿以简报『本路线能力』为准」。扫描器分不出「引用」与「断言」，
# 所以给它一个显式标记：``stale_number_items`` 遇到该行直接跳过，``lint_hints`` 出提示
# （提示而不是沉默——豁免了什么必须看得见，否则这个口子会被当垃圾桶）。
_VENDOR_DOC_RE = re.compile(r"<!--[\s]*pack:vendor[-_]doc[\s]*-->")


def _is_vendor_doc(line: str) -> bool:
    return bool(_VENDOR_DOC_RE.search(line))


def vendor_doc_lines(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """装配进任一路线包的原文里，被声明为厂商文档值的行（``stale_number`` 跳过的那些）。

    名字不带下划线是给 ``lint_hints`` 之外的人读用；不新增公开 API 契约（``__all__`` 未列），
    红/提示的分界仍然只在 ``lint()`` 与 ``lint_hints()`` 两处。
    """
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") == "base":
            continue
        for stage in STAGES:
            for axes_kw in ({"track": "1", "source": "1", "combat": "none"},
                            {"track": "3", "source": "3", "combat": "R1"},
                            {"track": "2", "source": "4", "combat": "R2"},
                            {"track": "4", "source": "1", "combat": "R3", "previs": True}):
                try:
                    refs = resolve_files(pid, path=path, **dict(axes_kw, stage=stage))
                except PackError:
                    continue
                for rel in refs:
                    text = ref_text(rel)
                    if text is None:
                        continue
                    for number, line in enumerate(text.splitlines(), 1):
                        if not _is_vendor_doc(line):
                            continue
                        key = (rel, number)
                        if key in seen:
                            continue
                        seen.add(key)
                        out.append({"pack": pid, "file": rel, "line": number,
                                    "text": line.strip()[:90]})
    return out


# 只在「段/单元时长上限」语义的行上取值：镜头级秒数（0.5 秒、8-10 秒/镜）不是路线值，不算债务。
_UNIT_CONTEXT = re.compile(r"单段|每段|一段|段长|段时长|单元|整片|时长上限|上限|不超过|封顶|智能时长|拆成|切分")
_UNIT_RANGE = re.compile(r"\d{1,2}\s*(?:[-~－—–]|至|到)\s*(\d{1,3})\s*(?:秒|s(?![A-Za-z0-9]))")
_UNIT_MAX = re.compile(r"(?:不超过|上限|最长|封顶|最多|最高)\s*(?:为|是|[:：=≤<])?\s*(\d{1,3})\s*(?:秒|s(?![A-Za-z0-9]))")
_UNIT_BARE = re.compile(r"(?<![\d.])(\d{2,3})\s*(?:秒|s(?![A-Za-z0-9]))")
# 路线档位集合（各包 unit_seconds 端点）：只有长得像「段上限」的数才值得报，镜头秒数不在内。
_UNIT_CAPS = (15, 20, 25, 30, 45, 60)
# 参考图张数：必须带「张」或明确写「参考图 N 张」，否则会把 C202/C22 这类子码号当成图数。
_REF_RANGE = re.compile(r"(?:最多|不超过|≤|<=|上限)\s*(\d{1,3})\s*张|(\d{1,3})\s*张(?:参考)?(?:图|素材)|"
                        r"参考图\s*(?:上限|最多|数)?\s*(?:为|是|[:：=≤<])?\s*(\d{1,3})\s*(?:张|个)")
_REF_MIN = 5
# 字数闸门：行内要有「字数/字符/预算」语义，且排除 `1/2000s 快门`、`约 1900 行` 这类同数不同义。
_CHAR_KEYWORD = re.compile(r"字数|字符|文长|正文|预算|闸门|软上限|硬上限|超限")
_CHAR_RANGE = re.compile(r"(?<![/\d.])(1900|2000|2400|2600|3000)(?![\d.])")


def _unit_claims(line: str) -> List[int]:
    """一行里的「单段时长上限」类断言（lead 给的口径：2~30 / 4~15 / 不超过 30 / 30 秒 / 15 秒）。"""
    if not _UNIT_CONTEXT.search(line):
        return []
    found: List[int] = []
    for match in _UNIT_MAX.finditer(line):
        found.append(int(match.group(1)))
    for match in _UNIT_RANGE.finditer(line):
        value = int(match.group(1))
        if value in _UNIT_CAPS:            # 「16~24s」是碎段口径，不是路线段上限
            found.append(value)
    for match in _UNIT_BARE.finditer(line):
        value = int(match.group(1))
        if value in _UNIT_CAPS:
            found.append(value)
    return sorted({n for n in found if n >= _UNIT_CAPS[0]})


def _ref_claims(line: str) -> List[int]:
    out = []
    for groups in _REF_RANGE.findall(line):
        value = next((int(g) for g in groups if g), None)
        if value is not None and value >= _REF_MIN:
            out.append(value)
    return sorted(set(out))


def _char_claims(line: str) -> List[int]:
    if not _CHAR_KEYWORD.search(line):
        return []
    out = []
    for match in _CHAR_RANGE.finditer(line):
        tail = line[match.end():match.end() + 2].lstrip()
        if tail.startswith(("行", "列", "字节")):
            continue
        out.append(int(match.group(1)))
    return sorted(set(out))


def stale_number_items(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """装配进去的原文里，写死数字与本包 ``limits`` 冲突的地方（= P4 text-slot 改造清单）。

    这是 P0 program-slot 方案的已知盲区：注入给大模型的是 **md 正文**，代码读 limits 改不了正文。
    不显性化就会静默上线（例：`wan-adapter.md:35` 写死「2–30 秒」挂到 `unit_seconds=[2,45]` 的包上）。
    """
    out: List[Dict[str, Any]] = []
    for pid in sorted(pack_index(path)):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        if merged.get("status") == "base":
            continue
        limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
        seconds = limits.get("unit_seconds")
        unit_max = seconds[1] if isinstance(seconds, (list, tuple)) and len(seconds) == 2 else None
        ref_image = (limits.get("ref") or {}).get("image") if isinstance(limits.get("ref"), dict) else None
        budget = limits.get("char_budget")
        budget = list(budget) if isinstance(budget, (list, tuple)) else []
        targets: Dict[str, None] = {}
        for stage in STAGES:
            for axes_kw in ({"track": "1", "source": "1", "combat": "none"},
                            {"track": "3", "source": "3", "combat": "R1"},
                            {"track": "2", "source": "4", "combat": "R2"},
                            {"track": "4", "source": "1", "combat": "R3", "previs": True}):
                try:
                    for rel in resolve_files(pid, path=path, **dict(axes_kw, stage=stage)):
                        targets.setdefault(rel, None)
                except PackError:
                    continue
        for rel in sorted(targets):
            text = ref_text(rel)          # 按 roots 解析：裸路径 = suite，`@host/…` 也扫得到
            if text is None:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if _is_vendor_doc(line):      # 厂商文档引用值：不判 stale，交给 lint_hints 可见
                    continue
                claims = _unit_claims(line)
                if unit_max is not None:
                    bad = [v for v in claims if v != unit_max]
                    if bad:
                        out.append({"pack": pid, "file": rel, "line": number, "kind": "unit_seconds",
                                    "written": bad if len(bad) > 1 else bad[0],
                                    "limits": list(seconds), "text": line.strip()[:90]})
                claims = _ref_claims(line)
                if ref_image is not None:
                    bad = [v for v in claims if v != ref_image]
                    if bad:
                        out.append({"pack": pid, "file": rel, "line": number, "kind": "ref_image",
                                    "written": bad if len(bad) > 1 else bad[0],
                                    "limits": ref_image, "text": line.strip()[:90]})
                claims = _char_claims(line)
                if budget:
                    bad = [v for v in claims if v not in budget]
                    if bad:
                        out.append({"pack": pid, "file": rel, "line": number, "kind": "char_budget",
                                    "written": bad if len(bad) > 1 else bad[0],
                                    "limits": budget, "text": line.strip()[:90]})
    return out


def stale_number_lines(items: Optional[List[Dict[str, Any]]] = None,
                       path: Optional[str] = None) -> List[str]:
    """按 lead 给的格式渲染：``stale_number: <pack> × <file>:<line> 写着 X，本包 limits 是 Y``。"""
    items = stale_number_items(path) if items is None else items
    out: List[str] = []
    for item in items:
        out.append("stale_number: %s × %s:%d 写着 %r，本包 limits 是 %r（%s）" % (
            item["pack"], item["file"], item["line"], item["written"], item["limits"], item["kind"]))
    return out


def _lint_catalog(index: Dict[str, Any]) -> List[str]:
    """§8 规则 3（可选开）：protocol 的 catalog 键必须已注册且 duration_* 与 limits 同源。"""
    if not CATALOG_PATH.is_file():
        return ["lint(check_catalog=True): 缺 config/video_catalog.json"]
    try:
        catalog = _load_json(CATALOG_PATH)
    except PackError as exc:
        return ["lint(check_catalog=True): %s" % exc]
    models = catalog.get("models") if isinstance(catalog.get("models"), dict) else {}
    problems: List[str] = []
    for pid, pack in sorted(index.items()):
        protocol = pack.get("protocol")
        if not isinstance(protocol, dict) or not protocol:
            continue
        for key, bucket in (("platform", "platforms"), ("model", "models")):
            name = protocol.get(key)
            if name and str(name) not in (catalog.get(bucket) or {}):
                problems.append("%s: protocol.%s=%r 未注册进 config/video_catalog.json" % (pid, key, name))
        for slot, name in (protocol.get("profiles") or {}).items():
            if name and str(name) not in (catalog.get("profiles") or {}):
                problems.append("%s: protocol.profiles.%s=%r 未注册" % (pid, slot, name))
        model = models.get(str(protocol.get("model") or ""))
        limits = pack.get("limits") if isinstance(pack.get("limits"), dict) else {}
        seconds = limits.get("unit_seconds")
        if isinstance(model, dict) and isinstance(seconds, (list, tuple)) and len(seconds) == 2:
            for field_name, axis in (("duration_min", 0), ("duration_max", 1)):
                if model.get(field_name) is not None and model[field_name] != seconds[axis]:
                    problems.append("%s: catalog %s.%s=%r 与 limits.unit_seconds=%r 不同源"
                                    % (pid, protocol.get("model"), field_name, model[field_name], list(seconds)))
    return problems


def lint(path: Optional[str] = None, check_catalog: bool = True, index_check: bool = True) -> List[str]:
    """问题清单，空 = 通过（风格照 ``extensibility.validate_capabilities``：只收集不抛）。

    ``check_catalog`` **默认开**（P3）：§8 规则 3 —— ``protocol.platform`` / ``protocol.model`` /
    ``protocol.profiles.*`` 必须已注册进 ``config/video_catalog.json``，且该 model 的
    ``duration_min/max`` 与包 ``limits.unit_seconds`` 同源。这条互校是「只改一边」老病的唯一
    闸口：只改 catalog → 包还按 30 打包；只改包 → 提交被 API 拒。
    ``False`` 是**显式逃生门**，只留给 catalog 不在盘上的打包形态（``_lint_catalog`` 在默认路径
    下撞不到文件会报「缺 config/video_catalog.json」，而不是静默放行）。
    ``index_check`` 内部使用：``render_index`` 渲染时关掉它以避免自递归。
    """
    problems: List[str] = []
    try:
        index = pack_index(path)
    except PackError as exc:
        return [str(exc)]

    known = set(skill_dirs())
    manifests = load_manifests()

    # 数据形状：非对象条目被 load_packs 优雅过滤掉，但必须在这里点名（静默丢包 = 一条路线凭空消失）。
    try:
        raw = _load_json(Path(path) if path else PACKS_PATH)
        raw_packs = raw.get("packs") if isinstance(raw, dict) else None
        if isinstance(raw_packs, list):
            for item in raw_packs:
                if not isinstance(item, dict):
                    problems.append("packs 含非对象条目，load_packs 已忽略它（一条路线会凭空消失）：%r" % (item,))
                elif not item.get("id"):
                    problems.append("packs 含缺 id 的条目：%r" % (sorted(item)[:4],))
    except PackError as exc:
        problems.append(str(exc))

    # 顶层 roots：形状坏 / 指向不存在的目录 / 默认根漂到别处——refs 解析在导入期就定了，
    # 坏表会被 _roots_table 静默丢掉那一项，只有这里能把它点名（否则现象是「凭空悬空」）。
    problems.extend(roots_problems(path))

    # manifest 侧形状（技能作者的产物，P0 也要能点名问题，不能让它把包带崩）
    for skill, manifest in sorted(manifests.items()):
        files = manifest.get("files")
        if not isinstance(files, dict):
            continue
        for key, value in sorted(files.items()):
            if not isinstance(value, dict):
                continue
            if not str(value.get("path") or ""):
                problems.append("%s: manifest.files.%s 是对象形态却缺 path（该条原文会被跳过）" % (skill, key))
            raw_shells = value.get("shells")
            if raw_shells is None:
                continue
            if not isinstance(raw_shells, (list, tuple)):
                problems.append("%s: manifest.files.%s.shells 必须是数组，现为 %r" % (skill, key, raw_shells))
                continue
            for shell in raw_shells:
                if str(shell) not in SHELLS:
                    problems.append("%s: manifest.files.%s.shells 含枚举外的值 %r（枚举：%s）"
                                    % (skill, key, shell, " ".join(SHELLS)))
        requires = manifest.get("requires")
        if requires is not None and not isinstance(requires, dict):
            problems.append("%s: manifest.requires 必须是对象" % skill)

    known = set(skill_dirs())
    manifests = load_manifests()
    slot_names: set = set()
    referenced: Dict[str, List[str]] = {}

    for pid, pack in sorted(index.items()):
        try:
            merged = _merged_pack(pid, path)
        except PackError as exc:
            problems.append("%s: 继承合并失败 %s" % (pid, exc))
            merged = pack
        try:
            int(pack.get("version", 0))
        except (TypeError, ValueError):
            problems.append("%s: version 必须是整数" % pid)
        if pack.get("status") not in PACK_STATUSES:
            problems.append("%s: status=%r 不在 %s" % (pid, pack.get("status"), " ".join(PACK_STATUSES)))
        if pack.get("status") == "base" and pid != "base":
            problems.append("%s: 只有底座包可用 status=base" % pid)
        if pack.get("status") == "removed" and (pack.get("clients") or []):
            problems.append("%s: status=removed 的包不应还挂 clients" % pid)
        for client in pack.get("clients") or []:
            if client not in CLIENTS:
                problems.append("%s: clients 含未知端 %r" % (pid, client))
        parent = pack.get("inherits")
        if parent is not None and parent not in index:
            problems.append("%s: inherits 指向未知包 %r" % (pid, parent))
        for old, target in (pack.get("alias_of") or {}).items():
            if str(target or pid) not in index:
                problems.append("%s: alias_of[%r] 指向未知包 %r" % (pid, old, target))
            elif (index[str(target or pid)].get("status")) == "deprecated":
                problems.append("%s: alias_of[%r] 指向已弃用包 %s（新项目不该落到弃用路线）" % (pid, old, target))
        if pack.get("status") == "deprecated" and not (pack.get("label") or {}).get("desc"):
            problems.append("%s: deprecated 包必须写 label.desc 说明留着的技术理由" % pid)
        for key in MERGE_KEYS:
            value = pack.get(key)
            if value is not None and key != "protocol" and not isinstance(value, dict):
                problems.append("%s: %s 必须是对象（protocol 可为 null）" % (pid, key))
        _lint_limits(pid, merged, problems)
        _lint_runtime(pid, merged, problems)
        _lint_packing(pid, pack, merged, problems)
        # 派生量不许写回数据：merged 已剔除 facts 这一层（它是解析器自己挂的派生视图）。
        residue = {k: v for k, v in merged.items() if k != FACTS_NS}
        for where in _derived_residue(residue):
            problems.append("派生量残留: %s.%s —— 由 derive_pack_facts 现推，不许当常量写回数据" % (pid, where))
        # facts 的键不是槽名（只有 derive 明确灌进槽表的 seam_gate 算），别把占位符校验放宽。
        slot_names |= set(merged.get("slots") or {}) | set(DERIVED_SLOT_NAMES)

        for binding in pack.get("bindings") or []:
            skill = str(binding.get("skill") or "")
            where = "%s.binding[%s]" % (pid, skill or "overlay")
            if not skill:
                # 修订 2：路线私有 overlay 可以不带 skill（adapter 不是门）
                if not _overlay_paths(binding):
                    problems.append("%s: binding 既无 skill 也无 overlay" % pid)
            else:
                if skill not in known:
                    problems.append("%s: 技能门不在 SKILL_ROOT 下：%s" % (where, skill))
                if skill not in manifests:
                    referenced.setdefault(skill, [])
                if skill in manifests:
                    table = manifest_files(manifests[skill])
                    slot_names |= set((manifests[skill].get("slots") or {}) if isinstance(
                        manifests[skill].get("slots"), dict) else {})
                    owned = set(path for path, _s in table.values() if path)
                    for entry in binding.get("files") or []:
                        entry = str(entry)
                        if not _is_literal(entry):
                            if entry not in table:
                                problems.append("%s: files 键 %r 在 manifest 里不存在" % (where, entry))
                        elif owned and entry not in owned:
                            problems.append("%s: 字面路径 %s 不属于该门 manifest.files（越过门自述取原文）"
                                            % (where, entry))
            mode = binding.get("mode") or "append"
            if mode not in MODES:
                problems.append("%s: 未知 mode %r" % (where, mode))
            order = binding.get("order", 0)
            if isinstance(order, bool) or not isinstance(order, int):
                problems.append("%s: order 必须是整数（%r）" % (where, order))
            when = binding.get("when")
            if when is not None and not isinstance(when, dict):
                problems.append("%s: when 必须是对象" % where)
            else:
                try:
                    _check_when_keys(when or {})
                except PackError as exc:
                    problems.append("%s: %s" % (where, exc))
                problems.extend(_lint_when_values(where, when or {}))
            for rel in [str(e) for e in (binding.get("files") or []) if _is_literal(str(e))]:
                referenced.setdefault("@" + rel, []).append(where)
            for rel in _overlay_paths(binding):
                referenced.setdefault("@" + rel, []).append(where)

        # base 是待继承的片段（limits 故意为空）：装得出原文即可，槽/requires 在完整路线上判。
        partial = merged.get("status") == "base"
        for stage in STAGES:
            try:
                if not resolve_files(pid, stage, path=path):
                    problems.append("%s %s: 装不出任何原文" % (pid, stage))
            except PackError as exc:
                problems.append("%s %s: 装配失败 %s" % (pid, stage, exc))
        if not partial:
            for stage in ("P4", "P5"):
                try:
                    resolve_slots(pid, stage, path=path)
                except PackError as exc:
                    problems.append("%s: 槽渲染失败 %s" % (pid, exc))
            # 派生槽专项：seam_gate 必须仍在槽表里（数据已删、由 derive 灌），且取值合法。
            for total in CARD_SAMPLE_TOTALS:
                try:
                    gate = resolve_slots(pid, "P4", path=path, total_seconds=total).get("seam_gate")
                except PackError as exc:
                    problems.append("%s: seam_gate 槽取不到（total=%r）%s" % (pid, total, exc))
                    continue
                if gate not in SEAM_GATES:
                    problems.append("%s: seam_gate 槽=%r 不在派生取值域 %s（该槽现由 derive_pack_facts 给）"
                                    % (pid, gate, " ".join(SEAM_GATES)))

    for skill in sorted(referenced):
        if not skill.startswith("@"):
            problems.append("缺 manifest: %s/%s（14 份并行编写中，P0 允许缺席）" % (skill, MANIFEST_NAME))
    for rel, wheres in sorted(referenced.items()):
        if not rel.startswith("@"):
            continue
        ref = rel[1:]
        try:
            ok = ref_exists(ref)
        except PackError as exc:
            # 坏形态（绝对路径 / `..` / 空根名 / 无斜杠 / 未知根）：不是「文件没落地」，是引用写错了。
            problems.append("%s: 原文引用非法 %s（%s）" % (", ".join(sorted(set(wheres))), ref, exc))
            continue
        if not ok:
            problems.append("%s: 原文悬空 %s" % (", ".join(sorted(set(wheres))), ref))

    if slot_names:
        for rel in sorted(r[1:] for r in referenced if r.startswith("@")):
            text = ref_text(rel)          # 同上：按 roots 读，具名根的原文也要参与占位符校验
            if text is None:
                continue
            for name in sorted({m.group(1) for m in MD_SLOT_RE.finditer(text)}):
                if name not in slot_names:
                    problems.append("%s: 槽占位符 {{%s}} 无来源" % (rel, name))
    for pid in sorted(index):
        try:
            merged = _merged_pack(pid, path)
        except PackError:
            continue
        for name, spec in (merged.get("slots") or {}).items():
            if isinstance(spec, dict) and isinstance(spec.get("from"), str):
                if _lookup(merged, spec["from"]) is _MISSING:
                    problems.append("%s: slots.%s.from 路径不存在 %r" % (pid, name, spec["from"]))
        # pack.slots 与门声明的 from 路径同时存在时必须同值，否则「数值单源」失守
        # （槽优先级 binding > pack > from，pack 会静默盖掉 from）。
        if merged.get("status") == "base":
            continue
        pack_slots = merged.get("slots") if isinstance(merged.get("slots"), dict) else {}
        derived: Dict[str, str] = {}
        for binding in merged.get("bindings") or []:
            spec = manifests.get(str(binding.get("skill") or ""))
            for name, item in ((spec.get("slots") or {}) if isinstance(spec, dict)
                               and isinstance(spec.get("slots"), dict) else {}).items():
                if isinstance(item, dict) and isinstance(item.get("from"), str):
                    derived.setdefault(name, item["from"])
        for name, expr in derived.items():
            if name not in pack_slots:
                continue
            got = _lookup(merged, expr)
            if got is not _MISSING and got != pack_slots[name]:
                problems.append("%s: slots.%s=%r 与门声明的 from=%r 解析值 %r 不一致（数值单源失守）"
                                % (pid, name, pack_slots[name], expr, got))

    # 修订 1：壳覆盖缺口——已登记的进索引不算失败，未登记的算红；登记但已不存在 = 陈旧登记。
    try:
        gaps = gap_report(path)
    except PackError as exc:
        gaps = {"registered": [], "unregistered": [], "stale": []}
        problems.append("shell 覆盖检查失败：%s" % exc)
    for item in gaps["unregistered"]:
        problems.append("shell_gap: %s 在 %s 挂 %s 的原文 %s，但路线壳 %s ∉ 该原文 shells=%s —— 补进 pack.gaps 或撤边"
                        % (item["pack"], item["stage"], item["skill"], item["file"], item["shell"],
                           ",".join(item["provides_shells"])))

    # 缺口登记的主键是 (pack, stage, file)；`skill` 只是可读性字段，但**必须等于 file 的路径首段**，
    # 否则登记会指向一个挂不到该原文的门上，看起来绿、其实没消缺口（契约见 docs §5）。
    for pid in sorted(index):
        try:
            merged_gaps = (_merged_pack(pid, path) or {}).get("gaps") or []
        except PackError:
            continue
        for gap in merged_gaps:
            if not isinstance(gap, dict):
                problems.append("%s: gaps 条目必须是对象" % pid)
                continue
            owner = str(gap.get("skill") or "").strip()
            target = str(gap.get("file") or "").strip()
            if not owner or not target:
                problems.append("%s: gaps 缺 skill 或 file（原文级粒度，不许用 * 兜整门）" % pid)
                continue
            head = ref_owner(target)     # 具名根取根键（@host/x.md → host），裸路径取首段
            if owner != head:
                problems.append("%s: gaps.skill=%s 与 gaps.file 的归属门 %s 不符（归属恒取路径首段）"
                                % (pid, owner, head))

    # 缺陷 2（lead 新增 lint 规则）：注入正文里写死的数字与本包 limits 冲突。
    # P0 的 program-slot 只保证代码侧读数正确，md 正文的数字要等 P4 槽化，所以这批条目
    # 就是 P4 的工作量清单——必须可见（stale_number 清零是 P3 上线 happywan 的准入门）。
    try:
        problems.extend(stale_number_lines(path=path))
    except PackError as exc:
        problems.append("stale_number 扫描失败：%s" % exc)

    # 能力卡抽样（每条可选包 × total ∈ {None,45,60}）：脏 token / 未渲染占位符 = 红。
    try:
        problems.extend(_lint_capability_cards(path))
    except PackError as exc:
        problems.append("能力卡抽样失败：%s" % exc)

    if index_check:
        try:
            expected = render_index(path, problems=list(problems))
        except PackError as exc:
            problems.append("render_index 失败：%s" % exc)
            expected = None
        if expected is not None:
            if not INDEX_PATH.is_file():
                problems.append("缺 %s（跑 scripts/gen_pack_skill_index.py）" % INDEX_PATH.relative_to(_REPO_ROOT))
            elif INDEX_PATH.read_text(encoding="utf-8").strip() != expected.strip():
                problems.append("docs/schema/pack-skill-index.md 已过期，请重跑 scripts/gen_pack_skill_index.py")

    if check_catalog:
        problems.extend(_lint_catalog(index))
    return problems


# --------------------------------------------------------------------- 渲染

def _when_label(when: Any) -> str:
    """把 ``when`` 压成一句人话。stage 缺省时别写「全阶段」——task 边压根不走 stage。"""
    if not isinstance(when, dict) or not when:
        return "全轴"
    parts: List[str] = []
    for axis in ("stage", "task", "track", "source", "combat", "client", "previs"):
        if axis not in when:
            continue
        value = when[axis]
        shown = ",".join(str(v) for v in value) if isinstance(value, (list, tuple)) else str(value)
        parts.append("%s=%s" % (axis, shown))
    return " ".join(parts) or "全轴"


def _roots_rows() -> List[Tuple[str, str, str, str]]:
    """索引 §0 的四列：根键 / 实际目录 / 等价 registry 常量 / 用法。"""
    rows: List[Tuple[str, str, str, str]] = []
    for name in sorted(ROOTS):
        target = ROOTS[name]
        try:
            shown = str(target.relative_to(_REPO_ROOT))
        except ValueError:
            shown = str(target)
        equiv, usage = ROOTS_NOTES.get(name, ("—（config 自加的根，registry 无常量对应）",
                                              "`@%s/<rel>` 显式前缀才命中" % name))
        rows.append((name, shown, equiv, usage))
    return rows


def _summary_row(pid: str, merged: Dict[str, Any]) -> str:
    limits = merged.get("limits") if isinstance(merged.get("limits"), dict) else {}
    caps = merged.get("caps") if isinstance(merged.get("caps"), dict) else {}
    facts = merged.get("facts") if isinstance(merged.get("facts"), dict) else _facts_of(merged, None)
    packing = merged.get("packing") if isinstance(merged.get("packing"), dict) else {}
    ref = limits.get("ref") if isinstance(limits.get("ref"), dict) else {}
    continuity = caps.get("continuity") if isinstance(caps.get("continuity"), dict) else {}
    seconds = limits.get("unit_seconds")
    unit = "-"
    if isinstance(seconds, (list, tuple)) and len(seconds) == 2:
        unit = "%s–%s%s" % (seconds[0], seconds[1], " / -1" if limits.get("smart_duration") else "")
    protocol = merged.get("protocol") if isinstance(merged.get("protocol"), dict) else {}
    return "| `%s` | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %d | `%s` |" % (
        pid,
        merged.get("status") or "-",
        ",".join(merged.get("clients") or []) or "-",
        pack_shell(merged) or "-",
        unit,
        "%s/%s/%s" % (ref.get("image", "-"), ref.get("video", "-"), ref.get("audio", "-")),
        protocol.get("model") or "-",
        facts.get("seam_gate", "-"),
        continuity.get("extend", "-"),
        "%s/%s" % (packing.get("prefer", "-"), packing.get("decider", "-")),
        "✓" if caps.get("render_allowed", True) else "✗",
        ",".join(("''" if k == "" else str(k)) for k in merged.get("alias_of") or []) or "-",
        len(merged.get("bindings") or []),
        digest(merged)[:12],
    )


def render_index(path: Optional[str] = None, problems: Optional[List[str]] = None) -> str:
    """``docs/schema/pack-skill-index.md`` 全文。

    ``problems`` 为 None 时自行调用 ``lint(path, index_check=False, check_catalog=False)``：
    索引里的 lint 段永远不含「索引过期」这一条自身（否则自递归），也不含 catalog 互校项——
    ``lint()`` 的 index_check 是**在 extend catalog 之前**渲染期望全文比对的（见 :func:`lint`
    末尾两段顺序），生成物若把这些条目写进去就会与期望永远不同步，变成「改了 catalog 就既红
    互校又红索引」的死循环。盘上没有 catalog 的那条打包形态同理：索引只报数据形状。
    """
    packs = load_packs(path)
    index = pack_index(path)
    manifests = load_manifests()
    edges = binding_edges(path)
    reverse = reverse_index(path)
    if problems is None:
        problems = lint(path, index_check=False, check_catalog=False)

    lines: List[str] = []
    lines.append("<!-- PACK-SKILL-Index:START（生成物，勿手改 · scripts/gen_pack_skill_index.py）-->")
    lines.append("")
    lines.append("# 路线包 × 技能门 反查索引")
    lines.append("")
    lines.append("数据源 `config/route_packs.json`（version=%s，packs=%d）· 解析器 `pack_resolver.py`（仓库根） · "
                 "设计稿 `docs/route-pack-skill-schema.md`。" % (packs.get("version"), len(packs["packs"])))
    lines.append("")
    lines.append("P0 期只新增不接线：本文件与 resolver 都不被 `slice_context.py` / `registry.py` / `end/*` 读取，"
                 "现网行为零变化。")
    lines.append("")

    lines.append("## 0. roots（路径前缀 → 实际目录）")
    lines.append("")
    lines.append("`binding.files` 的字面路径与 `binding.overlay` 一律按顶层 `roots` 表解析，四条规则：")
    lines.append("")
    lines.append("1. **裸路径（不含 `@`）= `roots.%s`** —— 现有 14 份 `SKILL.json` 与本文件里全部路径一个字都不改；"
                 % SUITE_ROOT)
    lines.append("2. **`@<root>/<rel>` = `roots.<root>/<rel>`**；`<root>` 不在表里 → `PackError`（未知根，不静默回落）；")
    lines.append("3. **遗留别名**：裸 `host/…` 等价 `@host/…`（照 `AI/skills/registry.py` 里 `_suite_path()` "
                 "的隐式规则），不报错，但 `lint_hints()` 出提示建议改写 `@host/` 规范形，便于以后收敛成一种拼法；")
    lines.append("4. **拒绝**（`PackError`）：绝对路径、含 `..` 的逃逸、`@/x`（空根名）、`@host`（无斜杠）——"
                 "`ref_exists()` 也照此抛，不把坏形态洗成一句「文件不存在」。")
    lines.append("")
    lines.append("加这张表的唯一理由：`registry.LOCK_FILES:403-404` 的 `host/意图分析.md`、`host/意图补充.md` "
                 "实体在 `AI/skills/short-drama-director/host/`，**不在 `SKILL_ROOT` 下**——单一根表达不了它们，"
                 "而 P1 转录 LOCK/SCRIPT/BOARD 三张静态清单必须能写下来（设计稿 §12 第 1 条）。")
    lines.append("")
    lines.append("| 根键 | 实际目录（相对仓库根） | 等价 registry 常量 | 用法 |")
    lines.append("|---|---|---|---|")
    for name, shown, equiv, usage in _roots_rows():
        lines.append("| `%s` | `%s/` | %s | %s |" % (name, shown, equiv, usage))
    lines.append("")
    lines.append("`resolve_files()` 返回的是**规范形**（含 `@host/` 前缀，自描述、可被 lint 与索引反查）；"
                 "翻译是显式的一步：接线 `registry` 用 `to_suite_refs()`（`@host/x.md` → `host/x.md`、"
                 "`@suite/x.md` → 裸路径），要落点给人看用 `to_display_refs()`（→ `AI/skills/...`）。"
                 "**别改 `resolve_files` 的返回形态**——现网 `_suite_path()` 吃 `host/X.md`，"
                 "这层差异由消费方翻译，不由解析器猜。")
    lines.append("")
    lines.append("装配模式两条（对齐 `registry.suite_files()`）：只给 `task=lock|script|board|route` 不给 `stage` → "
                 "**task-only**，只装显式带该 task 的边（`resolve_files(\"wan3-30\", task=\"lock\")` 就等于 "
                 "`LOCK_FILES` 六条）；给了 `stage`（显式或由 asset/storyboard/feed/qc 反推）→ 阶段装配，"
                 "task 边只在 `task` 显式相等时命中，所以 P0–P5 的等价矩阵不受这四条边影响。")
    lines.append("")

    lines.append("## 1. skill → packs 反查表")
    lines.append("")
    lines.append("改这份原文会波及哪些路线（含 `inherits` 继承来的边）。")
    lines.append("")
    lines.append("| 技能门 | 路线包 | 边数 | SKILL.json |")
    lines.append("|---|---|---|---|")
    for skill, pack_ids in reverse.items():
        lines.append("| `%s` | %s | %d | %s |" % (
            skill, ", ".join("`%s`" % pid for pid in pack_ids), len(edges.get(skill) or []),
            "✓" if skill in manifests else "缺"))
    lines.append("")
    unused = [s for s in skill_dirs() if s not in reverse]
    if unused:
        lines.append("没有任何 binding 引用的技能目录：%s" % ", ".join("`%s`" % s for s in unused))
        lines.append("")

    lines.append("## 2. pack → 关键 limits/caps 摘要")
    lines.append("")
    lines.append("| pack | status | clients | 壳(caps.shell) | unit_seconds | ref i/v/a | protocol.model "
                 "| seam_gate(derive) | continuity.extend | packing(prefer/decider) | render | alias_of "
                 "| bindings | digest |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for pid in sorted(index):
        try:
            merged = _merged_pack(pid, path)
        except PackError as exc:
            lines.append("| `%s` | 合并失败：%s | %s |" % (pid, exc, " | ".join(["-"] * 12)))
            continue
        lines.append(_summary_row(pid, merged))
    lines.append("")
    lines.append("> `seam_gate` / `unit_is_film` / `pack_target` 已不是数据字段：它们由 "
                 "`derive_pack_facts(pack_id, total_seconds)` 现推（＝单段上限 × 成片总时长）。"
                 "本表不带项目时长，所以 `seam_gate` 一律是 `unknown`——**没给总时长就不猜**；"
                 "要看到真值看 §9 的样例卡。")
    lines.append("")
    lines.append("> `base` 的 `status=base` 只用于 `inherits`，不作为用户可选项；"
                 "可选路线 = `status in (new, active)` 且命中 `clients`（`deprecated` 需显式指定）。")
    lines.append("")

    lines.append("## 3. overlay（路线专属补充原文，不属于任何门的正文）")
    lines.append("")
    lines.append("原文列写的是**数据里的规范形引用**，`✓（…）` 里是它按 `roots` 解析出的仓内落点"
                 "（裸路径 = `roots.suite`，`@<root>/<rel>` = `roots.<root>/<rel>`）。overlay 边不带 skill，"
                 "所以 host 侧稿这类不在 `SKILL_ROOT` 下的原文只能走这一列——归属它们的是**根**，不是门。")
    lines.append("")
    lines.append("| pack | 命中轴 | mode | 原文（按 roots 解析） |")
    lines.append("|---|---|---|---|")
    for pid in sorted(index):
        for binding in index[pid].get("bindings") or []:
            for rel in _overlay_paths(binding):
                when = binding.get("when") if isinstance(binding.get("when"), dict) else {}
                try:
                    mark = ("✓（`%s`）" % ref_display(rel)) if ref_exists(rel) else "悬空"
                except PackError as exc:
                    mark = "坏引用（%s）" % exc
                lines.append("| `%s` | %s | %s | `%s` %s |"
                             % (pid, _when_label(when), binding.get("mode") or "append", rel, mark))
    lines.append("")

    lines.append("## 4. 壳覆盖缺口（**原文级**：`SKILL.json.files[k].shells` × `caps.shell`）")
    lines.append("")
    lines.append("修订 3：门级 `provides.shells` 只作描述（UI/文档用），不参与判缺；只有带非空 `shells` 的**单份原文**"
                 "挂到不匹配壳的路线上才算缺口。")
    lines.append("")
    try:
        gaps = gap_report(path)
    except PackError as exc:
        gaps = {"registered": [], "unregistered": [], "stale": []}
        lines.append("缺口检查失败：%s" % exc)
        lines.append("")
    if gaps["registered"]:
        lines.append("已登记（`pack.gaps`，P0 保持等价挂载，不作为 lint 失败）：")
        lines.append("")
        lines.append("| pack | 路线壳 | 技能门 | 原文 | stage | 该原文 shells | note |")
        lines.append("|---|---|---|---|---|---|---|")
        for item in gaps["registered"]:
            note = (item.get("note") or "-")
            if len(note) > 140:
                note = note[:140] + "…"
            lines.append("| `%s` | %s | `%s` | `%s` | %s | %s | %s |" % (
                item["pack"], item["shell"], item["skill"],
                (item.get("file") or "-").split("/")[-1], item["stage"],
                ",".join(item["provides_shells"]) or "-", note.replace("|", "\\|")))
        lines.append("")
    else:
        lines.append("已登记缺口：无。")
        lines.append("")
    if gaps["unregistered"]:
        lines.append("**未登记（lint 红）：**")
        for item in gaps["unregistered"]:
            lines.append("- `%s` %s 挂 `%s` 的 `%s`：壳 %s ∉ %s" % (
                item["pack"], item["stage"], item["skill"], (item.get("file") or "").split("/")[-1],
                item["shell"], ",".join(item["provides_shells"])))
        lines.append("")
    else:
        lines.append("未登记缺口：无。所有原文级 shell 不匹配都已进 `pack.gaps`。")
        lines.append("")
    try:
        hints = lint_hints(path)
    except PackError as exc:
        hints = ["lint_hints 失败：%s" % exc]
    if hints:
        lines.append("提示（不判失败）：")
        for item in hints:
            lines.append("- %s" % item)
        lines.append("")

    stale = []
    try:
        stale = stale_number_items(path)
    except PackError as exc:
        lines.append("stale_number 扫描失败：%s" % exc)
    lines.append("## 5. 写死数字 × limits 冲突（`stale_number` · P4 text-slot 工作量清单）")
    lines.append("")
    lines.append("P0 的 program-slot 只让**代码**读对 limits；注入给大模型的 md 正文数字仍是写死的。"
                 "下表是装配进去的原文里与本包 limits 打架的地方，必须可见：`stale_number` 清零是 P3 上 "
                 "`happywan-45` 的准入门（本期不改 md——它还在生产路径上被 `registry.py:381-383` 注入）。")
    lines.append("")
    if stale:
        counter: Dict[Tuple[str, str], int] = {}
        for item in stale:
            counter[(item["pack"], item["kind"])] = counter.get((item["pack"], item["kind"]), 0) + 1
        lines.append("| pack | 类型 | 条数 |")
        lines.append("|---|---|---|")
        for (pid, kind), count in sorted(counter.items()):
            lines.append("| `%s` | %s | %d |" % (pid, kind, count))
        lines.append("")
        lines.append("逐条（`文件:行 写着 X → 本包 limits 是 Y`）：")
        lines.append("")
        for item in stale:
            lines.append("- `%s` × `%s:%d` 写着 **%s**，本包 limits 是 **%s**（%s）" % (
                item["pack"], item["file"], item["line"], item["written"], item["limits"], item["kind"]))
        lines.append("")
    else:
        lines.append("无冲突条目。")
        lines.append("")

    lines.append("## 6. 旧锁值兼容（`pack_for_locks`）")
    lines.append("")
    lines.append("| 旧锁值 | pack |")
    lines.append("|---|---|")
    for old, target in sorted(alias_map(path).items()):
        lines.append("| %s | `%s` |" % ("`%s`" % old if old else "（空串）", target))
    lines.append("")

    lines.append("## 7. lint 结论")
    lines.append("")
    stale_items = [p for p in problems if p.startswith("stale_number:")]
    other = [p for p in problems if not p.startswith("stale_number:")]
    if problems:
        if other:
            lines.append("**%d 项问题**（空 = 通过）：`stale_number` %d 项已在 §5 展开，其余 %d 项红项："
                         % (len(problems), len(stale_items), len(other)))
            for item in other:
                lines.append("- %s" % item)
        else:
            lines.append("**%d 项，全部是 §5 的 `stale_number` 告警（非致命）**；其余红项 0 条 —— "
                         "未登记壳缺口 0、缺 manifest 0、悬空路径 0、装配/槽失败 0、索引同步 ✓。" % len(problems))
    else:
        lines.append("**通过**（0 项问题）。")
    lines.append("")
    lines.append("## 8. 分期")
    lines.append("")
    lines.append("- **P0（本期）**：`route_packs.json` + `pack_resolver.py` + `lint()` + 本索引；只新增不接线。")
    lines.append("- P1：`slice_context.resolve_files` / `registry.load_skill_pack` 内部切 resolver；CLI 加 `--pack`。")
    lines.append("- P2：换判据 `caps.render_allowed` / `pack.validator` / `limits.ref` / `caps.continuity`。")
    lines.append("- P3：上 `happywan-45`（`video_catalog` 补 `bailian` / `happywan-prime`，届时可开 "
                 "`lint(check_catalog=True)`）。")
    lines.append("- P4：md 正文数字改槽位（当前 md 里的 `{{slot}}` 命中数 = 0，见 lint 段）。")
    lines.append("- P5：独立 PR 删 `minih3-15`（它是 `shell=h3_en4` 与 `continuity.extend=none` 的唯一反例）。")
    lines.append("")

    lines.append("## 9. 能力卡样例（`render_capability_card`）")
    lines.append("")
    lines.append("两段都是脚本现渲染的（不是手写文案）：同一张卡就是要注入给写稿模型读的事实段，"
                 "数字只来自 `limits` / `derive_pack_facts` / `packing`，卡里不出现模型名、不出现未渲染占位符。"
                 "对比点在 `total_seconds`：45 秒一片做完（无段缝），60 秒就必然多段——"
                 "`seam_gate`/`min_units`/`tail_seconds` 全是「单段上限 × 成片总时长」的派生量，"
                 "这正是它们从数据里删掉的理由。")
    lines.append("")
    for total in (45, 60):
        lines.append("### `happywan-45` · 成片总时长 %d 秒 · stage=P4" % total)
        lines.append("")
        lines.append("```text")
        try:
            lines.append(render_capability_card("happywan-45", total, "P4", path).rstrip("\n"))
        except PackError as exc:
            lines.append("渲染失败：%s" % exc)
        lines.append("```")
        lines.append("")
    # 兜底/返修/升级这三项从卡正文移到这里：模型不需要知道系统名，人需要知道数据说了什么。
    try:
        packing = _merged_pack("happywan-45", path).get("packing") or {}
        if isinstance(packing, dict) and packing:
            lines.append("> 包外信息（工程侧口径，**刻意不写进卡正文**）：`happywan-45` 的 "
                         "`packing` = `prefer=%s · decider=%s · fallback=%s · max_repair=%s · "
                         "escalate_to=%s · target_override=%s`。卡里只留「怎么写」，"
                         "不出现 `dp` / `storyboard` 这类系统名——模型读到也不会去调，"
                         "只会学着把内部词抄进正文。" % (
                             packing.get("prefer"), packing.get("decider"), packing.get("fallback"),
                             json.dumps(packing.get("max_repair"), ensure_ascii=False, sort_keys=True),
                             packing.get("escalate_to"),
                             "null" if packing.get("target_override") is None
                             else packing.get("target_override")))
            lines.append("")
    except PackError as exc:
        lines.append("> 包外信息：渲染失败 %s" % exc)
        lines.append("")

    lines.append("<!-- PACK-SKILL-Index:END -->")
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    """人工抽查入口：``python3 pack_resolver.py files --pack wan3-30 --stage P4``；
    清单轴用 ``files --pack wan3-30 --task lock``（不给 ``--stage`` 即 task-only，装出 LOCK_FILES）。"""
    import argparse

    parser = argparse.ArgumentParser(description="RoutePack 解析器（P0 · 只读）")
    parser.add_argument("cmd", nargs="?", default="lint",
                        choices=["lint", "files", "slots", "alias", "pack", "index", "card", "derive"])
    parser.add_argument("--pack", default="wan3-30")
    parser.add_argument("--stage", default="P4")
    parser.add_argument("--total", default=None, help="成片总时长（秒），derive/card/slots 用")
    parser.add_argument("--track", default="1")
    parser.add_argument("--source", default="1")
    parser.add_argument("--combat", default="none")
    parser.add_argument("--previs", action="store_true")
    parser.add_argument("--client", default="pro")
    parser.add_argument("--lock", default=None)
    parser.add_argument("--task", default=None,
                        help="静态清单轴：lock|script|board|route（给了它就默认走 task-only，不带 stage 边）")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "lint":
        problems = lint()
        for item in problems:
            print("- %s" % item)
        print("lint: %d 项" % len(problems))
    elif args.cmd == "files":
        # 只给 --task 不给 --stage → task-only（等价 registry.suite_files 的四张静态清单）。
        stage = None if (args.task and args.stage == "P4") else args.stage
        for rel in resolve_files(args.pack, stage, args.track, args.source,
                                 args.combat, args.previs, args.client, task=args.task):
            print(rel)
    elif args.cmd == "slots":
        print(json.dumps(resolve_slots(args.pack, args.stage, total_seconds=args.total),
                         ensure_ascii=False, indent=2, sort_keys=True))
    elif args.cmd == "derive":
        print(json.dumps(derive_pack_facts(args.pack, args.total), ensure_ascii=False, indent=2,
                         sort_keys=True))
    elif args.cmd == "card":
        print(render_capability_card(args.pack, args.total, args.stage).rstrip("\n"))
    elif args.cmd == "alias":
        print(pack_for_locks(args.lock or ""))
    elif args.cmd == "pack":
        rp = resolve_pack(args.pack)
        print(json.dumps({k: getattr(rp, k) for k in
                          ("id", "version", "status", "clients", "tier", "digest")}, ensure_ascii=False))
        print("bindings=%d limits=%d caps=%d" % (len(rp.bindings), len(rp.limits), len(rp.caps)))
    else:
        print(render_index())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
