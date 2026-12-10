"""单元划分的四道硬门（G1–G4）与四级出口（L1–L4）。

裁决权在**写稿模型**：模型只出切点（镜头号区间）与每一刀的承接手段，秒数一律由程序
``sum`` —— 模型永不写秒数。DP（``end.stages.feed_format.group_shot_durations``）降为
``packing.fallback="dp"`` 的应急旁路，只在 L3 被本模块调用。

纯函数模块：无 IO、无 LLM、不 import ``Agents/``、不读包文件（路线事实只经根 ``locks.py`` 的
``route_pack_id`` / ``route_facts`` / ``route_packing`` / ``route_continuity`` / ``route_caps``）。

四道门（任一红就是「划分不合法」，本模块一个字都不改稿）：

* **G1 时长窗** 每单元 Σ ∈ [``effective_unit_min(facts)``, ``facts.unit_max``]（下界取厂商值与一发最短 4s 的较大者）
* **G2 覆盖完整且顺序不变** 镜头不遗漏、不重复、不乱序
* **G3 接续手段合法** 每刀声明 ``locks.SEAM_OPTIONS`` 四种之一，且与路线
  ``caps.continuity`` / ``caps.frames_vs_reference_mutex`` 相容
* **G4 对白不跨单元截断** 一句台词所在的镜头整体落在同一单元

G3 的真规则（``Agents/workers/seam.py`` 的三情形，程序侧判据 ``end/seam_ledger.py`` 的
``needs_first_frame``）：只有 **连贯动作被拆开（action_continuous）／一镜到底（oner）／
单场超过本路线单段上限被拆开** 这三种位置允许 ``① 末帧定格承接``（首帧接续），
其余切点一律用参考素材锁一致性。``①`` **不是禁区**：它是被程序打上 ``action_continuous``
的那个「该切且必须接续」的位置（撤销的旧说法见 ``docs/p2-packing-migration.md`` §9 R1）。

四级出口：L1 模型划分 → L2 返修（``packing.max_repair`` 按端分档）→ L3 DP 旁路（三处留痕）
→ L4 escalate 回分镜（``packing.escalate_to="storyboard"``）。
"""

import math
import re

import locks as _route_locks
from extensibility import Failure, compose_repair_brief
from hint_contracts import HintContract, register

# ---------------------------------------------------------------- 失败码（P1 口径）
GATE_CODES = {
    "G1": "EXT-PACK-01",            # 时长窗
    "G2": "EXT-PACK-02",            # 覆盖与顺序
    "G3": "EXT-PACK-03",            # 接续手段
    "G4": "EXT-PACK-04",            # 对白跨单元
    "structure": "EXT-PACK-05",     # 切点结构错（解析层）：进 L2 返修
    "facts": "EXT-PACK-06",         # 拿不到路线事实：拒绝裁决，不拿常数硬切
}
OWNER_FEED = "feed"                 # 模型自己改得动的（切点 / 承接手段）
OWNER_BOARD = "storyboard"          # 根因在镜头表 → L4 escalate 的路由键

SEAM_OPTIONS = tuple(_route_locks.SEAM_OPTIONS)           # ①②③④ 四种接续手段
# 手段码沿用段缝台账的 D 锁写法（"1".."4"），落账时直接进 ``feed_units[].d_lock``。
SEAM_BY_CODE = {"1": SEAM_OPTIONS[0], "2": SEAM_OPTIONS[1], "3": SEAM_OPTIONS[2], "4": SEAM_OPTIONS[3]}
CODE_BY_SEAM = {value: key for key, value in SEAM_BY_CODE.items()}
CODE_BY_GLYPH = {value[0]: key for key, value in SEAM_BY_CODE.items()}
FIRST_FRAME_SEAM = "1"                                     # ① 末帧定格承接 = 首帧接续
REFERENCE_SEAMS = ("2", "3", "4")                           # 其余三刀都靠参考素材锁一致性
HARD_CASE_LABELS = ("连贯动作被拆开", "一镜到底", "单场超过本路线单段上限被拆开")

# 路线事实完全读不到时唯一的数字口径：一发请求的最短时长。它是接口下限，
# 是**有效下界**的构成项之一：G1 判 ``max(facts.unit_min, RENDER_MIN_SECONDS)``，见 effective_unit_min()。
RENDER_MIN_SECONDS = 4

SOURCE_MODEL = "model"
SOURCE_DP = "dp_fallback"
OUTCOMES = (SOURCE_MODEL, "repair", SOURCE_DP, "escalate", "route_dp", "unavailable")


# ---------------------------------------------------------------- 异常
class PackingGateError(Exception):
    """带结构化失败条目的划分错误。``failures`` 就是 ``compose_repair_brief`` 的输入。"""

    def __init__(self, failures, message=""):
        if isinstance(failures, Failure):
            failures = [failures]
        self.failures = [f for f in (failures or []) if isinstance(f, Failure)]
        Exception.__init__(self, message or (self.failures[0].line() if self.failures else "单元划分不合法"))


class CutPlanError(PackingGateError):
    """模型交的切点结构不合法（镜号区间/承接手段写错），不是「划分无解」。"""


class PackingFactsError(PackingGateError):
    """拿不到路线事实，或单镜超上限且封装层无处可切 → 报错 / L4，绝不静默钳位。"""


# ---------------------------------------------------------------- 路线事实
def route_context(model=None, locks=None, total_seconds=None):
    """``{pack_id, facts, packing, caps, limits}``；包表读不到 → ``facts`` 为 ``{}``（不抛）。

    这里不抛是把「要不要拒绝裁决」交给 ``facts_for`` / ``evaluate_packing``：一个格式错
    不该伪装成「路线未知」。
    """
    pack_id = str(_call(_route_locks, "route_pack_id", "", model=model, locks=locks) or "")
    facts = dict(_call(_route_locks, "route_facts", {}, pack_id, total_seconds) or {})
    packing = dict(_call(_route_locks, "route_packing", {}, pack_id) or {})
    caps = {"continuity": {}, "frames_vs_reference_mutex": True, "deliver_prompts_only": False}
    raw_caps = dict(_call(_route_locks, "route_caps", {}, pack_id) or {})
    continuity = dict(raw_caps.get("continuity") or {})
    if not continuity:
        continuity = dict(_call(_route_locks, "route_continuity", {}, pack_id) or {})
    caps["continuity"] = continuity
    if "frames_vs_reference_mutex" in raw_caps:
        caps["frames_vs_reference_mutex"] = bool(raw_caps.get("frames_vs_reference_mutex"))
    caps["deliver_prompts_only"] = bool(raw_caps.get("deliver_prompts_only"))
    limits = dict(_call(_route_locks, "route_limits", {}, pack_id) or {})
    return {"pack_id": pack_id, "facts": facts, "packing": packing, "caps": caps, "limits": limits}


def facts_for(model=None, locks=None, total_seconds=None, facts=None):
    """本路线的时长窗 ``{unit_min, unit_max, pack_target, …}``；拿不到 → ``PackingFactsError``。

    「拿不到事实就拒绝裁决」是本轮硬要求：旧写法在这里裸调 ``pack_limit()`` 拿默认包那个数硬切，
    于是 45 秒的路线被静默拆成 30+15（``docs/p2-packing-migration.md`` §3-S1/S2/S5）。
    """
    context = route_context(model=model, locks=locks, total_seconds=total_seconds)
    return _window_of(facts, context, model=model, locks=locks, strict=True)


def unit_window_for(model=None, locks=None, total_seconds=None, facts=None):
    """宽松版 ``facts_for``：读不到路线事实返回 ``{}`` 而不是抛。

    给**格式化/机检文案**这类不能因为包表读不到就整体炸门的路径用（调用方随后自己回落
    ``pack_limit(locks=…)`` —— 关键是**永远带着 locks 去问**，不许裸调默认包）；
    **裁决**路径必须用 ``facts_for``，拿不到就拒绝裁决。
    """
    context = route_context(model=model, locks=locks, total_seconds=total_seconds)
    return _window_of(facts, context, model=model, locks=locks, strict=False)


def effective_window(model=None, locks=None, total_seconds=None, facts=None):
    """本**锁值**真正生效的单元窗（包 ``limits.unit_seconds`` × ``limits.duration_variants`` 收窄档）。

    与 ``unit_window_for`` 同一个实现，只是名字点明「按锁值收窄过」：
    ``facts_for`` 用于**裁决**（拿不到就抛），本函数用于**取数**（拿不到给 ``{}``，调用方自己回落
    ``pack_limit(locks=…)``）。为什么不能直接信 ``clip_limit``：锁值没登记进 ``alias_of`` 时它给的是
    默认包那个数（实测 ``clip_limit("happywan-45") == 30``），路线窗就此被悄悄改写。
    """
    return unit_window_for(model=model, locks=locks, total_seconds=total_seconds, facts=facts)


def _window_of(facts, context, model=None, locks=None, strict=False):
    """把包事实洗成一条可用的窗；``duration_variants`` 的收窄档只在这里生效。"""
    window = dict(facts or context.get("facts") or {})
    if not window or _number(window.get("unit_max")) is None:
        if strict:
            raise PackingFactsError(Failure(
                OWNER_FEED, GATE_CODES["facts"],
                "读不到本路线的时长窗（limits.unit_seconds），无法裁决单元划分",
                scope="封装单元",
                fix_hint="确认路线锁落到了一条真实包上；不许退回写死的秒数去切镜头表",
            ))
        return {}
    unit_max = _number(window.get("unit_max"))
    unit_min = _number(window.get("unit_min")) or 0
    target = _number(window.get("pack_target")) or unit_max
    limits = context.get("limits") or {}
    variants = limits.get("duration_variants") if isinstance(limits.get("duration_variants"), dict) else {}
    key = str((locks or {}).get("model") if isinstance(locks, dict) else model or "").strip().lower()
    narrowed = _number(variants.get(key)) if (key and variants) else None
    if narrowed and unit_max and narrowed < unit_max:
        unit_max = narrowed                        # 旧锁值的收窄档（2.0 → 15s）
        target = min(target or unit_max, unit_max)
    out = dict(window)
    out["unit_min"] = unit_min
    out["unit_max"] = unit_max
    out["pack_target"] = target
    out["pack_id"] = context.get("pack_id") or ""
    out["prefer"] = str((context.get("packing") or {}).get("prefer") or "")
    return out


def packing_policy(model=None, locks=None, facts=None):
    """该路线的 ``packing`` 块（prefer/decider/fallback/max_repair/escalate_to/target_override）。"""
    if isinstance(facts, dict) and isinstance(facts.get("packing"), dict):
        return dict(facts["packing"])
    return route_context(model=model, locks=locks)["packing"]


def repair_budget(model=None, locks=None, mode="refine", facts=None):
    """L2 的返修上限 = ``packing.max_repair[mode]``（fast/refine 分档；缺档按 0，不猜数字）。"""
    raw = packing_policy(model=model, locks=locks, facts=facts).get("max_repair")
    if not isinstance(raw, dict):
        return 0
    try:
        return max(0, int(raw.get(str(mode or "refine").strip().lower())))
    except (TypeError, ValueError):
        return 0


def decider(model=None, locks=None, facts=None):
    """``"model"`` 走四道门；``"dp"`` 的路线（即将下线那条）继续走老算法，不进这套。"""
    return str(packing_policy(model=model, locks=locks, facts=facts).get("decider") or "").lower()


def fallback_target(model=None, locks=None, facts=None):
    return str(packing_policy(model=model, locks=locks, facts=facts).get("fallback") or "").lower()


def escalate_target(model=None, locks=None, facts=None):
    return str(packing_policy(model=model, locks=locks, facts=facts).get("escalate_to") or "").lower()


# ---------------------------------------------------------------- 行源归一
def _number(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds != seconds or seconds <= 0:                  # NaN / 非正时长
        return None
    return seconds


def _flag(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "是", "有", "连续")
    return bool(value)


def _first(row, *names):
    for name in names:
        if row.get(name) not in (None, ""):
            return row.get(name)
    return ""


def normalize_rows(shots):
    """镜头表 → 有序行（只留正时长镜）。收 ``[6, 5, …]`` 或 ``[{…}]`` 两种形态。

    行字段：``index``（1 起镜号，下游只认它，见 §9 R3）、``id``、``duration``、``scene_id``、
    ``action_continuous`` / ``oner`` / ``scene_relation``（G3 依据）、
    ``dialogue`` / ``narration``（G4 依据）、``empty_shot``、``assets``。
    """
    rows = []
    for raw in shots or []:
        if isinstance(raw, dict):
            seconds = _number(_first(raw, "duration", "duration_seconds", "seconds", "时长"))
            if seconds is None:
                continue
            row = dict(raw)
        else:
            seconds = _number(raw)
            if seconds is None:
                continue
            row = {"duration": seconds}
        row["duration"] = seconds
        row["id"] = str(_first(row, "id", "shot_id", "镜号") or "S%02d" % (len(rows) + 1)).strip()
        row["scene_id"] = str(_first(row, "scene_id", "scene", "scene_heading", "场景") or "").strip()
        row["dialogue"] = str(_first(row, "dialogue", "台词", "对白") or "")
        row["narration"] = str(_first(row, "narration", "旁白") or "")
        relation = str(_first(row, "scene_relation", "relation") or "").strip().lower()
        row["scene_relation"] = relation
        row["action_continuous"] = _flag(row.get("action_continuous"))
        row["oner"] = _flag(row.get("oner")) or relation == "oner"
        row["plot_continuous"] = _flag(row.get("plot_continuous")) or relation in ("dialogue_split", "oner")
        row["empty_shot"] = row.get("empty_shot") if isinstance(row.get("empty_shot"), bool) else _flag(row.get("empty_shot"))
        row["assets"] = list(raw.get("assets") or []) if isinstance(raw, dict) else []
        rows.append(row)
    for index, row in enumerate(rows, 1):
        row["index"] = index
    return rows


def durations_of(rows):
    return [float(row["duration"]) for row in rows or []]


# ---------------------------------------------------------------- 切点结构
_CUT_LINE = re.compile(
    r"^[ \t]*(?:单元|封装单元|投喂单元)[ \t]*(\d+)[ \t]*[:：][ \t]*镜头[ \t]*"
    r"(\d+)(?:[ \t]*[-–—~][ \t]*(\d+))?[ \t]*$"
)
# 同一行写完全项的紧凑形：「单元1: 镜头 1-7 ／ 承接: ② ／ 切点理由: 场景 A→B」。
_CUT_HEAD = re.compile(
    r"^(?:单元|封装单元|投喂单元)[ \t]*(\d+)[ \t]*[:：][ \t]*镜头[ \t]*"
    r"(\d+)(?:[ \t]*[-–—~][ \t]*(\d+))?[ \t]*$"
)
_CUT_HEAD_TAIL = re.compile(
    r"^[ \t]*(?:单元|封装单元|投喂单元)[ \t]*(\d+)[ \t]*[:：][ \t]*镜头"
)
_SEAM_HEAD = re.compile(r"^(?:承接|接续手段|段缝)[ \t]*[:：][ \t]*([①②③④])[ \t]*[（(]?[^）)]*[）)]?\s*$")
_SEGMENT_SPLIT = re.compile(r"\s*[／|｜/]\s*")
_SEAM_LINE = re.compile(r"^[ \t]*(?:承接|接续手段|段缝)[ \t]*[:：][ \t]*([①②③④])[ \t]*$")
_TIME_NOTE = re.compile(r"\d+(?:\.\d+)?[ \t]*(?:s|秒)\b|\d+(?:\.\d+)?[ \t]*(?:s|秒)$")


def parse_cut_plan(text, shot_count):
    """模型稿 → ``(cuts, seams)``。``cuts`` 是 1 起闭区间 ``[[1, 7], [8, 12]]``。

    两种形态都收（同一份契约，只是换行与否）::

        单元1: 镜头 1-7 ／ 承接: ② ／ 切点理由: 前七镜是雨巷相遇的完整节拍
        单元2: 镜头 8-12 ／ 承接: ① ／ 切点理由: 换到山道，情绪转场
        单元3: 镜头 13-15

        单元1: 镜头 1-7
        切点理由: 前七镜是雨巷相遇的完整节拍
        承接: ①
        单元2: 镜头 8-12

    **模型只交区间与承接手段，不交秒数**：时长一律由程序按镜头表 ``sum``。
    解析层直接拒绝（结构错）：切点行里写秒数、单元号不从 1 起或不连续、首段不从镜头 1 开始、
    末段不到 ``shot_count``、区间倒挂、单元号重复、非末单元缺 ``承接``。单镜单元可写「镜头 9」。
    """
    count = int(shot_count or 0)
    if count <= 0:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"], "镜头表里没有正时长的镜头，无从划分单元",
            scope="封装单元", fix_hint="先过分镜门拿到镜号与时长"))
    cuts = []
    seams = []
    numbers = []
    pending = None
    for line in str(text or "").splitlines():
        stripped = line.rstrip("\r\n")
        unit = _CUT_LINE.match(stripped)
        tail = []
        if unit is None:
            unit, tail = _inline_cut(stripped)
        if unit is not None:
            if pending is not None:
                cuts.append(pending[1])
                seams.append(pending[2])
            number = int(unit.group(1))
            if number in numbers:
                raise CutPlanError(Failure(
                    OWNER_FEED, GATE_CODES["structure"], "单元 %d 出现了两行" % number,
                    scope="单元 %d" % number, fix_hint="一个单元只写一行「单元N: 镜头 a-b」"))
            numbers.append(number)
            start = int(unit.group(2))
            end = int(unit.group(3) or unit.group(2))
            pending = (number, (start, end), "")
            for segment in tail:
                pending = _apply_segment(pending, segment)
            continue
        loose = _CUT_HEAD_TAIL.match(stripped)
        if loose and _TIME_NOTE.search(stripped):
            # 「单元1: 镜头 1-7（28秒）」——模型伸手写了秒数：判格式错，不猜它想切哪。
            raise CutPlanError(_time_note_failure(int(loose.group(1))))
        if _TIME_NOTE.search(line) and pending is not None and re.search(r"^(?:duration|时长)", line.strip()):
            raise CutPlanError(_time_note_failure(pending[0]))
        seam = _SEAM_LINE.match(line)
        if seam and pending is not None:
            pending = _set_seam(pending, seam.group(1))
    if pending is not None:
        cuts.append(pending[1])
        seams.append(pending[2])
    if seams and not seams[-1]:
        seams.pop()                                       # 末单元后面没有刀，不写承接
    if not cuts:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"], "稿子里没有一行「单元N: 镜头 a-b」",
            scope="封装单元",
            fix_hint="只交切点：每单元一行「单元N: 镜头 a-b」，非末单元再补一行「承接: ①②③④」之一"))
    for position, number in enumerate(numbers, 1):
        if number != position:
            raise CutPlanError(Failure(
                OWNER_FEED, GATE_CODES["structure"],
                "单元号不从 1 起或不连续（给出的是 %s）" % "、".join(str(x) for x in numbers),
                scope="单元划分", fix_hint="单元号必须 1、2、3… 连续，单元号就是回传 Pro 的 unit_index"))
    return _checked_shapes(cuts, seams, count)


def _inline_cut(stripped):
    """紧凑形一行 → ``(单元号匹配, 尾随段清单)``；不是切点行就返回 ``(None, [])``。"""
    if not stripped.strip():
        return None, []
    parts = [part.strip() for part in _SEGMENT_SPLIT.split(stripped.strip())]
    head = _CUT_HEAD.match(parts[0]) if parts else None
    if head is None:
        return None, []
    return head, [part for part in parts[1:] if part]


def _set_seam(pending, glyph):
    """给「这一刀」记承接手段；写重了、写了不在四项里的，都是结构错。"""
    code = CODE_BY_GLYPH.get(glyph, "")
    if not code:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"], "承接手段「%s」不在四项里" % glyph,
            scope="单元 %d 之后那一刀" % pending[0],
            fix_hint="只能写 %s 之一" % "、".join(SEAM_OPTIONS)))
    if pending[2]:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"], "单元 %d 之后写了两条承接" % pending[0],
            scope="单元 %d" % pending[0], fix_hint="每一刀只有一种接续手段"))
    return (pending[0], pending[1], code)


def _apply_segment(pending, segment):
    """切点行 ／ 后面的那一段：只认承接与理由，出现秒数就是伸手改了程序该算的账。"""
    seam = _SEAM_HEAD.match(segment)
    if seam:
        return _set_seam(pending, seam.group(1))
    if _REASON_LINE.match(segment):
        return pending                                    # 理由随它写，程序不进裁决
    if _TIME_NOTE.search(segment):
        raise CutPlanError(_time_note_failure(pending[0]))
    return pending


def _time_note_failure(number):
    return Failure(
        OWNER_FEED, GATE_CODES["structure"], "单元 %d 的切点里写了秒数" % number,
        scope="单元 %d" % number, fix_hint="只写镜头号区间；时长由程序按镜头表累加，模型不写秒数")


_REASON_LINE = re.compile(r"^[ \t]*(?:切点理由|切点说明|理由)[ \t]*[:：][ \t]*")


def cut_line_head(line):
    """这一行是不是「单元N: 镜头 …」开头（含写歪了的那类：带秒数、带多余尾巴）。"""
    return bool(_CUT_HEAD_TAIL.match(str(line or "").rstrip("\r\n")))


def has_cut_plan_lines(text):
    """稿子里有没有切点行（简报与解析共用这一个判据）。"""
    for line in str(text or "").splitlines():
        stripped = line.rstrip("\r\n")
        if _CUT_LINE.match(stripped) or cut_line_head(stripped):
            return True
    return False


def strip_cut_plan(text):
    """把切点契约那几行从正文里剥掉：它们是给程序读的裁决，不是发给厂商的提示词。"""
    kept = []
    for raw in str(text or "").splitlines(True):
        line = raw.rstrip("\r\n")
        if _SEAM_LINE.match(line) or _REASON_LINE.match(line) or cut_line_head(line):
            continue
        kept.append(raw)
    body = "".join(kept)
    while "\n\n\n" in body:
        body = body.replace("\n\n\n", "\n\n")
    return body


def _checked_shapes(cuts, seams, count):
    shapes = []
    for position, (start, end) in enumerate(cuts or [], 1):
        if start > end:
            raise CutPlanError(Failure(
                OWNER_FEED, GATE_CODES["structure"], "单元 %d 的镜头区间倒挂（%d-%d）" % (position, start, end),
                scope="单元 %d" % position,
                fix_hint="写成「镜头 起-止」且起 ≤ 止；时间码按镜头顺序累加，倒挂会把全片时码打乱"))
        shapes.append([int(start), int(end)])
    if len(seams) > len(shapes) - 1:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"],
            "承接手段有 %d 条，切点只有 %d 处" % (len(seams), max(0, len(shapes) - 1)),
            scope="单元划分", fix_hint="每一刀一条承接；末单元后面没有刀，不要写"))
    seams = list(seams[:max(0, len(shapes) - 1)])
    if shapes[0][0] != 1:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"], "第一个单元从镜头 %d 开始，而镜头表从 1 起" % shapes[0][0],
            scope="单元 1", fix_hint="首段的起镜必须是 1，否则前面的镜头没人渲染"))
    if shapes[-1][1] != count:
        raise CutPlanError(Failure(
            OWNER_FEED, GATE_CODES["structure"],
            "最后一个单元止于镜头 %d，镜头表共 %d 镜" % (shapes[-1][1], count),
            scope="单元 %d" % len(shapes),
            fix_hint="末段的止镜必须是 %d；漏掉的镜头不会进任何一发请求" % count))
    for index in range(1, len(shapes)):
        if shapes[index][0] != shapes[index - 1][1] + 1:
            raise CutPlanError(Failure(
                OWNER_FEED, GATE_CODES["structure"],
                "单元 %d 从镜头 %d 起，上一单元止于镜头 %d（漏镜或重镜）" % (
                    index + 1, shapes[index][0], shapes[index - 1][1]),
                scope="单元 %d/%d 边界" % (index, index + 1),
                fix_hint="单元必须首尾相接：下一段从上一段止镜的下一镜开始"))
    if len(shapes) > 1:
        for index, code in enumerate(seams, 1):
            if not code:
                raise CutPlanError(Failure(
                    OWNER_FEED, GATE_CODES["structure"], "单元 %d 之后那一刀没有声明承接手段" % index,
                    scope="单元 %d" % index,
                    fix_hint="补一行「承接: ①②③④」之一；拿不准就选 ②（换机位硬切，用参考素材锁一致性）"))
    return shapes, seams


def normalize_seams(seams, units):
    """把承接手段洗成 ``"1".."4"``（收 ``①`` / ``"① 末帧定格承接"`` / ``"1"`` 三种写法）。"""
    want = max(0, int(units or 0) - 1)
    out = [_seam_code(raw) for raw in list(seams or [])[:want]]
    while len(out) < want:
        out.append("")
    return out


def _seam_code(value):
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if text in SEAM_BY_CODE:
        return text
    if text in CODE_BY_SEAM:
        return CODE_BY_SEAM[text]
    for option, code in CODE_BY_SEAM.items():
        if text.replace(" ", "") == option.replace(" ", ""):
            return code
    if text[0] in CODE_BY_GLYPH:
        return CODE_BY_GLYPH[text[0]]
    return ""


def groups_from_cuts(rows, cuts):
    """切点 → 每单元时长组。秒数由程序 ``sum``，模型写来的秒数一律不信。"""
    seconds = durations_of(rows)
    groups = []
    for start, end in cuts or []:
        left = max(0, int(start) - 1)
        right = max(0, int(end))
        groups.append(seconds[left:right])
    return groups


def cuts_from_groups(groups):
    """时长组（DP 产物）→ 切点区间，好让兜底结果也过同一套门。"""
    cuts = []
    cursor = 1
    for group in groups or []:
        length = len(group or [])
        if not length:
            continue
        cuts.append([cursor, cursor + length - 1])
        cursor += length
    return cuts


def unit_id(index, total=1):
    if total and total > 1:
        return "封装单元 %s/%s" % (index, total)
    return "封装单元 %s" % index


def unit_windows(rows, cuts, seams=None, caps=None):
    """切点 + 承接 → 单元表：镜号区间、程序算出的秒数、``d_lock``、首帧义务。

    ``video_mode`` 由承接手段推导（``①`` → ``first_frame``，其余 → ``reference``）；
    ``no_reference`` 是提交侧义务：首帧与参考素材在同一次请求里互斥（客户端硬拒），
    用 ① 的那一发不带参考图。
    """
    seconds = durations_of(rows)
    prefix = [0.0]
    for value in seconds:
        prefix.append(prefix[-1] + value)
    total = len(cuts or [])
    codes = normalize_seams(seams, total) if seams is not None else [""] * max(0, total - 1)
    mutex = True if caps is None else bool((caps or {}).get("frames_vs_reference_mutex", True))
    units = []
    for position, (start, end) in enumerate(cuts or [], 1):
        left = max(0, int(start) - 1)
        member = rows[left:max(0, int(end))]
        code = codes[position - 1] if position - 1 < len(codes) else ""
        inbound = codes[position - 2] if position >= 2 and position - 2 < len(codes) else ""
        units.append({
            "index": position,
            "total": total,
            "id": unit_id(position, total),
            "shots": [row["id"] for row in member],
            "shot_from": int(start),
            "shot_to": int(end),
            "seconds": round(prefix[min(max(0, int(end)), len(seconds))] - prefix[min(left, len(seconds))], 3),
            "scene_ids": _ordered(row["scene_id"] for row in member if row["scene_id"]),
            # ``seam`` 是本单元**之后**那一刀的接续手段（末单元为空）；
            # ``d_lock`` 是段缝台账口径的**入缝**锁（首单元恒为 none）。
            "seam": code,
            "in_seam": inbound,
            "d_lock": "none" if position == 1 else (inbound or "none"),
            "video_mode": "first_frame" if inbound == FIRST_FRAME_SEAM else ("reference" if inbound else ""),
            "no_reference": bool(mutex and inbound == FIRST_FRAME_SEAM),
            "dialogue": [row["dialogue"] for row in member if row["dialogue"]],
        })
    return units


def d_lock_values(units):
    """单元 → D 锁序列（``["none", "1", …]``），原样可落 ``spec.feed_units[].d_lock``。"""
    return [str(unit.get("d_lock") or "none") for unit in units or []]


def seam_obligations(rows, cuts, seams, facts=None, caps=None):
    """G3 不是失败、但必须让模型与下游知道的事实（互斥义务 + 每刀可用的手段）。"""
    out = []
    for position, (start, end) in enumerate(cuts or [], 1):
        if position >= len(cuts or []):
            break
        code = normalize_seams(seams, len(cuts))[position - 1]
        mutex = True if caps is None else bool((caps or {}).get("frames_vs_reference_mutex", True))
        out.append({
            "after_unit": position,
            "boundary": "%d|%d" % (end, end + 1),
            "seam": code,
            "no_reference": bool(mutex and code == FIRST_FRAME_SEAM),
            "cases": first_frame_cases(rows, end, facts),
            "allowed_seams": seam_options_for(rows, end, facts, caps),
        })
    return out


# ---------------------------------------------------------------- 边界事实（简报输入）
def boundary_is_first_frame_ok(rows, index):
    """边界 ``index|index+1`` 是否属于「连贯动作被拆开 / 一镜到底」。返回 ``(bool, 依据)``。

    ``index`` 是切点**前一镜**的镜号（1 起）。第三条（单场超上限）见 ``boundary_scene_over_cap``。
    """
    left, right = _boundary_pair(rows, index)
    if left is None or right is None:
        return False, ""
    if right.get("action_continuous") or left.get("action_continuous"):
        return True, HARD_CASE_LABELS[0]
    if right.get("oner") or left.get("oner"):
        return True, HARD_CASE_LABELS[1]
    return False, ""


def boundary_scene_over_cap(rows, index, facts=None):
    """单场是否超过路线单段上限而被拆开（G3 三情形里的第三条）。"""
    left, right = _boundary_pair(rows, index)
    if left is None or right is None:
        return False
    scene = left.get("scene_id") or ""
    if not scene or scene != (right.get("scene_id") or ""):
        return False
    high = _number((facts or {}).get("unit_max"))
    if not high:
        return False
    total = sum(float(row["duration"]) for row in rows if row.get("scene_id") == scene)
    return total > high + 1e-6


def first_frame_cases(rows, index, facts=None):
    """该边界成立的首帧接续情形（可能多条；空表 = 这一刀不许用 ①）。"""
    cases = []
    allowed, reason = boundary_is_first_frame_ok(rows, index)
    if allowed:
        cases.append(reason)
    if boundary_scene_over_cap(rows, index, facts):
        cases.append(HARD_CASE_LABELS[2])
    return _ordered(cases)


def seam_options_for(rows, index, facts=None, caps=None):
    """该边界**合法可选**的承接手段码清单（G3 的输入口径，简报与返修提示共用）。"""
    continuity = ((caps or {}).get("continuity") or {})
    options = list(REFERENCE_SEAMS)
    allowed = bool(first_frame_cases(rows, index, facts))
    if allowed and continuity.get("first_frame", True):
        options = [FIRST_FRAME_SEAM] + options
    return options


def cut_positions(rows, facts=None, caps=None):
    """每个可下刀位置的**事实**（位置全都可切；G3 判的是手段，不是位置）。"""
    out = []
    for index in range(1, len(rows or [])):
        left, right = _boundary_pair(rows, index)
        if right is None:
            continue
        out.append({
            "after": index,
            "boundary": "%d|%d" % (index, index + 1),
            "shot_before": left["id"],
            "shot_after": right["id"],
            "seconds_left": round(sum(durations_of(rows[:index])), 3),
            "crosses_scene": bool(left.get("scene_id") and left.get("scene_id") != right.get("scene_id")),
            "scene_over_cap": bool(boundary_scene_over_cap(rows, index, facts)),
            "continuity": first_frame_cases(rows, index, facts),
            "dialogue_split": _split_line_at(rows, index),
            "allowed_seams": seam_options_for(rows, index, facts, caps),
        })
    return out


def format_gate_facts(rows, facts=None, caps=None, model=None, locks=None, total_seconds=None):
    """三段输入块：时长窗 + 镜头表 + 可下刀位置及该刀可用的接续手段。数值全来自派生层。"""
    window = facts or facts_for(model=model, locks=locks, total_seconds=total_seconds)
    context = caps or {}
    lines = ["单段时长窗：%s–%s 秒（装满目标 %s 秒）" % (
        _fmt(effective_unit_min(window)), _fmt(window.get("unit_max")), _fmt(window.get("pack_target")))]
    lines.append("镜头表（镜号与时长由程序锁定，你不要写秒数）：")
    for row in rows or []:
        marks = []
        if row.get("action_continuous"):
            marks.append(HARD_CASE_LABELS[0])
        if row.get("oner"):
            marks.append(HARD_CASE_LABELS[1])
        lines.append("镜头 %d ｜ %s ｜ %ss ｜ 场景 %s ｜ 对白 %s ｜ 连续 %s" % (
            row["index"], row["id"], _fmt(row["duration"]), row.get("scene_id") or "—",
            "有" if (row.get("dialogue") or row.get("narration")) else "无",
            "、".join(marks) if marks else "否"))
    lines.append("可下刀位置（位置都能切，括号里是这一刀允许的接续手段）：")
    for spot in cut_positions(rows, window, context):
        note = "承接可选 %s" % "、".join(SEAM_BY_CODE[code] for code in spot["allowed_seams"])
        if spot["continuity"]:
            note = "此处允许 %s（%s），首帧接续这一发不带参考图；也可 %s" % (
                SEAM_OPTIONS[0], "／".join(spot["continuity"]),
                "、".join(SEAM_BY_CODE[code] for code in REFERENCE_SEAMS))
        elif spot["dialogue_split"]:
            note = "此处正把一句台词拆开，切在这里会被门打回；%s" % note
        reason = "跨场景 %s→%s" % (spot["shot_before"], spot["shot_after"]) if spot["crosses_scene"] else "同场景顺延"
        lines.append("边界 %s：%s · 左侧累计 %ss · %s" % (
            spot["boundary"], reason, _fmt(spot["seconds_left"]), note))
    return "\n".join(lines)


# ---------------------------------------------------------------- 四道门
def effective_unit_min(facts):
    """G1 下界 = ``max(路线 unit_min, RENDER_MIN_SECONDS)``（lead 裁定，取代"窗=包 2 秒"）。

    为什么不能直接用厂商下界：三条包 ``unit_seconds[0]=2`` 是**接口能力**，而一发请求的实际
    最短是 4 秒（``end/workflow_from_spec.MIN_SECONDS=4``、``group_shot_durations(minimum=4)``）。
    若 G1 按 2 判绿，模型裁出一条 3 秒单元会通过闸门，却在渲染端被静默抬到 4 秒——
    又造出一处「门绿了但成片时长≠分镜」的静默，正是本轮要消灭的对象。
    厂商事实保持纯净（``limits.unit_seconds`` 不改），有效下限放在消费侧，
    与 ``end/render/prompts.effective_ref_image_cap`` 同一套路。
    """
    low = _number((facts or {}).get("unit_min")) or 0
    return max(low, RENDER_MIN_SECONDS) if low else RENDER_MIN_SECONDS


def gate_unit_sums(cuts, rows, facts):
    """G1 时长窗：每单元 Σ ∈ [unit_min, unit_max]。

    单镜自己就超上限 → ``owner=storyboard``（这就是 L4 的数据来源，封装层无权默默拆镜）。
    """
    window = facts or {}
    low = effective_unit_min(window)
    high = _number(window.get("unit_max")) or 0
    failures = []
    units = unit_windows(rows, cuts)
    for unit in units:
        scope = "%s · 镜头 %s-%s" % (unit["id"], unit["shot_from"], unit["shot_to"])
        seconds = unit["seconds"]
        if high and seconds > high + 1e-6:
            if unit["shot_to"] - unit["shot_from"] == 0:
                label = unit["shots"][0] if unit["shots"] else unit["id"]
                parts = _ceil_ratio(seconds, high)
                failures.append(Failure(
                    OWNER_BOARD, GATE_CODES["G1"],
                    "镜头 %s 单镜 %ss 就超过本路线单段上限 %ss，封装层这一刀无处可下" % (
                        label, _fmt(seconds), _fmt(high)),
                    scope=scope,
                    fix_hint="回分镜把这一镜拆成 %d 段（每段 ≤ %ss）并打 action_continuous 让下一段承接；"
                             "禁止钳成 %ss，也禁止程序替你默默拆" % (parts, _fmt(high), _fmt(high))))
            else:
                failures.append(Failure(
                    OWNER_FEED, GATE_CODES["G1"],
                    "%s Σ=%ss 超上限 %ss（多装了 %ss）" % (unit["id"], _fmt(seconds), _fmt(high),
                                                     _fmt(seconds - high)),
                    scope=scope,
                    fix_hint="把镜头 %s 及其后的镜头并入下一单元，这一刀收早一点（每单元 ≤ %ss）" % (
                        _shot_label(rows, unit["shot_to"]), _fmt(high))))
        elif low and seconds + 1e-6 < low:
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G1"],
                "%s Σ=%ss 短于本路线单段下限 %ss" % (unit["id"], _fmt(seconds), _fmt(low)),
                scope=scope,
                fix_hint="把这一单元并进相邻单元（%s），别留一条装不满一发请求的单元" % (
                    _neighbour_hint(units, unit["index"]))))
    return failures


def gate_shot_coverage(cuts, rows):
    """G2 覆盖完整且顺序不变：不漏、不重、不乱序、首尾相接。

    顺序错会让时码全乱（时间码由程序按镜头表顺序累加），所以这里判的是**序列结构**，
    不是「切得好不好」。
    """
    count = len(rows or [])
    if not count:
        return []
    failures = []
    owner = {}
    previous_end = 0
    for position, (start, end) in enumerate(cuts or [], 1):
        scope = "单元 %d 覆盖镜头 %s-%s" % (position, start, end)
        if start > end:
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G2"], "单元 %d 的区间倒挂（%d-%d）" % (position, start, end),
                scope=scope, fix_hint="区间必须按镜头表顺序递增：写成「镜头 起-止」，起 ≤ 止"))
            continue
        if start < 1 or end > count:
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G2"],
                "单元 %d 覆盖镜头 %d-%d，越出镜头表 1-%d" % (position, start, end, count),
                scope=scope, fix_hint="只能切真实存在的镜头（共 %d 镜）" % count))
        if start <= previous_end:
            clashes = sorted(index for index in range(max(1, start), min(count, end) + 1) if index in owner)
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G2"],
                "单元 %d 与上一单元重叠（镜头 %s 已归单元 %s）" % (
                    position, "、".join(str(x) for x in clashes[:6]) or "%d" % start,
                    "、".join(str(owner[x]) for x in clashes[:6]) or str(position - 1)),
                scope=scope, fix_hint="一个镜头只能进一个单元：同一段画面不会被渲染两遍"))
        elif start > previous_end + 1:
            gaps = [index for index in range(previous_end + 1, start) if index not in owner]
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G2"],
                "镜头 %s 没有任何单元覆盖" % "、".join(_shot_label(rows, index) for index in gaps[:8]),
                scope=scope,
                fix_hint="单元必须首尾相接、覆盖 1-%d 的每一镜（漏镜 = 这段戏没有画面）" % count))
        for index in range(max(1, start), min(count, end) + 1):
            owner.setdefault(index, position)
        previous_end = max(previous_end, end)
    missing = [index for index in range(1, count + 1) if index not in owner]
    if missing:
        failures.append(Failure(
            OWNER_FEED, GATE_CODES["G2"],
            "漏了 %d 镜：%s" % (len(missing), "、".join(_shot_label(rows, index) for index in missing[:8])),
            scope="封装单元（共 %d 镜）" % count,
            fix_hint="把 %s 补进最近的单元；漏掉的镜头不会进任何一发提交" % (
                "、".join(_shot_label(rows, index) for index in missing[:8]))))
    return failures


def gate_seam_choice(cuts, seams, rows, facts=None, caps=None):
    """G3 接续手段合法：每刀声明四种之一，且与路线 ``caps.continuity`` 相容。

    ``① 末帧定格承接`` 只允许出现在三种位置（连贯动作被拆开 / 一镜到底 / 单场超上限被拆开）；
    其余位置写 ① = 红。路线不支持首帧（``continuity.first_frame`` 为假）时 ① 处处不可选。
    """
    total = len(cuts or [])
    if total <= 1:
        return []
    codes = normalize_seams(seams, total)
    continuity = (caps or {}).get("continuity") or {}
    failures = []
    for position, code in enumerate(codes, 1):
        index = cuts[position - 1][1]
        scope = "%s → %s 的切点（镜头 %s）" % (
            unit_id(position, total), unit_id(position + 1, total), "%s|%s" % (
                _shot_label(rows, index), _shot_label(rows, index + 1)))
        if code not in SEAM_BY_CODE:
            message = ("%s 刀没有声明接续手段" % ("第 %d" % position)) if not code else (
                "第 %d 刀的接续手段「%s」不在四项里" % (position, code))
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G3"], message,
                scope=scope,
                fix_hint="只能写 %s 之一；离散镜头默认 ②（换机位硬切，用参考素材锁一致性）" % "、".join(SEAM_OPTIONS)))
            continue
        label = SEAM_BY_CODE[code]
        if code != FIRST_FRAME_SEAM:
            continue
        cases = first_frame_cases(rows, index, facts)
        if not continuity.get("first_frame", True):
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G3"],
                "本路线不支持首帧接续（caps.continuity.first_frame=false），第 %d 刀却写了 %s" % (position, label),
                scope=scope, fix_hint="这一刀改用 %s，靠参考素材锁一致性" % SEAM_OPTIONS[1]))
        elif not cases:
            failures.append(Failure(
                OWNER_FEED, GATE_CODES["G3"],
                "第 %d 刀写 %s，但这一刀既不是%s、不是%s、也不是%s" % (
                    position, label, HARD_CASE_LABELS[0], HARD_CASE_LABELS[1], HARD_CASE_LABELS[2]),
                scope=scope,
                fix_hint="离散镜头一律用参考素材锁一致性：这一刀改 %s；%s 只留给那三种位置" % (
                    SEAM_OPTIONS[1], SEAM_OPTIONS[0])))
    return failures


def gate_dialogue_whole(cuts, rows):
    """G4 对白不跨单元截断：一句台词所在的镜头整体留在同一单元。"""
    total = len(cuts or [])
    failures = []
    for position, (start, end) in enumerate(cuts or [], 1):
        if position >= total:
            continue
        note = _split_line_at(rows, end)
        if not note:
            continue
        failures.append(Failure(
            OWNER_FEED, GATE_CODES["G4"],
            "第 %d 刀（镜头 %s）会把台词截断：%s" % (
                position, "%s|%s" % (_shot_label(rows, end), _shot_label(rows, end + 1)), note),
            scope="%s → %s" % (unit_id(position, total), unit_id(position + 1, total)),
            fix_hint="把这一刀挪到台词收句处（简报「可下刀位置」里给了每一刀的实测累计秒数），"
                     "或回分镜把这句话整句挪到下一镜；不要为了压时长删台词"))
    return failures


def evaluate_packing(cuts, seams=None, rows=None, facts=None, model=None, locks=None,
                     total_seconds=None, caps=None, gates=None):
    """四道门全跑一遍 → ``list[Failure]``（空表 = L1 采纳）。

    ``gates`` 可只跑子集（``("G1", "G2")``）：L3 的 DP 旁路只保证时长与覆盖，
    它不产承接手段（那是分镜衔接阶段落的账），拿 G3 去判兜底结果会把应急旁路打死。
    """
    rows = normalize_rows(rows or [])
    if not rows:
        return [Failure(
            OWNER_FEED, GATE_CODES["facts"], "镜头表是空的，没有可划分的镜头",
            scope="封装单元", fix_hint="先过分镜门拿到镜号与时长")]
    if not cuts:
        return [Failure(
            OWNER_FEED, GATE_CODES["structure"], "模型没有交出任何单元划分",
            scope="封装单元",
            fix_hint="每单元一行「单元N: 镜头 a-b」，非末单元再写一行「承接: ①②③④」之一")]
    window = facts or facts_for(model=model, locks=locks, total_seconds=total_seconds)
    if caps is None:
        caps = route_context(model=model, locks=locks)["caps"]
    wanted = set(gates or ("G1", "G2", "G3", "G4"))
    failures = []
    if "G2" in wanted:
        failures.extend(gate_shot_coverage(cuts, rows))                   # 区间错就别谈时长
    if "G1" in wanted:
        failures.extend(gate_unit_sums(cuts, rows, window))
    if "G3" in wanted:
        failures.extend(gate_seam_choice(cuts, seams, rows, window, caps))
    if "G4" in wanted:
        failures.extend(gate_dialogue_whole(cuts, rows))
    return failures


# ---------------------------------------------------------------- L3 兜底（DP 旁路）
def dp_fallback_groups(rows, facts=None, model=None, locks=None, total_seconds=None):
    """只在 ``packing.fallback == "dp"`` 时调用（L3）：老算法继续出片，但窗显式来自路线事实。

    **必须显式传窗**（``limit`` / ``target_max`` / ``merge_limit`` / ``minimum``）：``clip_limit``
    只在锁值登记进 ``alias_of`` 时才落到包上，而 ``happywan-45`` 的 ``alias_of`` 是空表
    （``locks.clip_limit("happywan-45") == 30`` 实测），只透传 ``locks`` 兜不住这条路线。
    ``locks`` 同时传下去：空槽 ``""`` 经 ``alias_of`` 命中 ``wan3-30`` = 30，不改变现网行为。
    """
    seconds = durations_of(normalize_rows(rows or []))
    if not seconds:
        return []
    window = facts or effective_window(model=model, locks=locks, total_seconds=total_seconds)
    high = _number(window.get("unit_max"))
    target = _number(window.get("pack_target")) or high
    # 兜底产物要同时满足路线窗与「一发请求最短」，否则会造出一条 G1 合法、
    # 渲染端却被最短时长悄悄抬上去的单元——那又是一处静默改稿。
    low = max(_number(window.get("unit_min")) or 0, RENDER_MIN_SECONDS)
    from end.stages.feed_format import group_shot_durations              # 延迟 import，避免成环

    route_locks = locks if isinstance(locks, dict) else ({"model": model} if model else None)
    return group_shot_durations(
        seconds,
        limit=high,
        locks=route_locks,
        minimum=low,
        target_max=target,
        merge_limit=high,
    )


# ---------------------------------------------------------------- L1–L4 总裁定
def decide_packing(shots, cuts=None, seams=None, text=None, model=None, locks=None,
                   facts=None, caps=None, mode="refine", repairs_used=0, total_seconds=None,
                   gates=None):
    """四级出口的纯裁定（不读写盘、不调模型）。

    返回 ``dict``：``outcome`` ∈ ``model``（L1 采纳）/ ``repair``（L2 返修）/
    ``dp_fallback``（L3 兜底出片）/ ``escalate``（L4 退回分镜）/ ``route_dp``
    （该路线 ``decider="dp"``，老算法原样跑，不留痕）/ ``unavailable``（拿不到路线事实）。
    其余键：``cuts`` ``seams`` ``groups`` ``units`` ``failures`` ``brief`` ``record``
    ``repairs_used`` ``budget`` ``reason`` ``pack_id`` ``facts`` ``escalate_to``。
    ``record`` 只在真拿到划分时有值，且 ``source`` 只有 ``model`` / ``dp_fallback`` 两个取值。
    ``gates`` 只收窄**采纳**那一步跑哪几道门：还原出来的划分（调用方从已落章的单元秒数反推）
    没有新的承接声明可比，口径同 L3 兜底；返修与兜底分支照旧全跑四道门。
    """
    rows = normalize_rows(shots or [])
    context = route_context(model=model, locks=locks, total_seconds=total_seconds)
    used = int(repairs_used or 0)
    result = {
        "outcome": "unavailable", "cuts": [], "seams": [], "groups": [], "units": [],
        "failures": [], "brief": "", "record": None, "repairs_used": used,
        "budget": repair_budget(model=model, locks=locks, mode=mode, facts=context["packing"]),
        "reason": "", "pack_id": context["pack_id"], "facts": facts or context["facts"],
        "escalate_to": str(context["packing"].get("escalate_to") or "").lower(),
    }
    if caps is None:
        caps = context["caps"]

    if not rows:
        return _finish(result, "unavailable", [Failure(
            OWNER_FEED, GATE_CODES["facts"], "镜头表里没有正时长的镜头，无从划分单元",
            scope="封装单元", fix_hint="先过分镜门拿到镜号与时长")], rows, None)

    if str(context["packing"].get("decider") or "").lower() != "model":
        # 即将下线的路线继续走老算法：这不是降级，所以不写 packing 留痕。
        groups = dp_fallback_groups(rows, result["facts"] or None, model=model, locks=locks,
                                    total_seconds=total_seconds)
        result["outcome"] = "route_dp"
        result["groups"] = groups
        result["cuts"] = cuts_from_groups(groups)
        result["units"] = unit_windows(rows, result["cuts"], [])
        return result

    try:
        window = facts or facts_for(model=model, locks=locks, total_seconds=total_seconds,
                                    facts=context["facts"])
    except PackingFactsError as error:
        return _finish(result, "unavailable", error.failures, rows, window=None)
    result["facts"] = window

    structural = []
    if cuts is None and text is not None:
        try:
            cuts, seams = parse_cut_plan(text, len(rows))
        except CutPlanError as error:
            cuts, seams = [], []
            structural = list(error.failures)
    if structural or not cuts:
        return _route_after_repair(result, rows, [], [], structural or [Failure(
            OWNER_FEED, GATE_CODES["structure"], "模型没有交出任何单元划分",
            scope="封装单元",
            fix_hint="每单元一行「单元N: 镜头 a-b」，非末单元再写一行「承接: ①②③④」之一")],
            window, caps, model, locks, total_seconds)

    seams = normalize_seams(seams, len(cuts))
    failures = evaluate_packing(cuts, seams, rows, facts=window, caps=caps, gates=gates)
    if not failures:
        units = unit_windows(rows, cuts, seams, caps)
        result["outcome"] = SOURCE_MODEL
        result["cuts"] = [list(pair) for pair in cuts]
        result["seams"] = seams
        result["groups"] = groups_from_cuts(rows, cuts)
        result["units"] = units
        result["record"] = packing_record(SOURCE_MODEL, used, "", cuts=result["cuts"], seams=seams,
                                          pack_id=result["pack_id"], units=units)
        return result
    return _route_after_repair(result, rows, cuts, seams, failures, window, caps, model, locks,
                               total_seconds)


def _route_after_repair(result, rows, cuts, seams, failures, window, caps, model, locks, total_seconds):
    """L2（返修）→ L3（DP 旁路）→ L4（escalate 回分镜）。"""
    result["failures"] = failures
    result["brief"] = compose_repair_brief(failures) + "\n" + measured_values(rows, window, cuts, caps)
    result["reason"] = failures[0].line() if failures else ""
    board = [f for f in failures if f.owner == OWNER_BOARD]
    if result["repairs_used"] < result["budget"]:
        result["outcome"] = "repair"
        return result
    if board:
        # 根因在镜头表：模型怎么切都无解，直接 L4，不浪费一次 DP 兜底。
        result["escalate_to"] = escalate_target(model=model, locks=locks) or OWNER_BOARD
        result["outcome"] = "escalate"
        return result
    if fallback_target(model=model, locks=locks) != "dp":
        result["outcome"] = "escalate" if result["escalate_to"] else "unavailable"
        return result
    groups = dp_fallback_groups(rows, window, model=model, locks=locks, total_seconds=total_seconds)
    dp_cuts = cuts_from_groups(groups)
    dp_failures = evaluate_packing(dp_cuts, None, rows, facts=window, caps=caps, gates=("G1", "G2"))
    soft = [f for f in evaluate_packing(dp_cuts, None, rows, facts=window, caps=caps, gates=("G4",))
            if isinstance(f, Failure)]
    hard = [f for f in dp_failures if f.owner == OWNER_BOARD]
    if hard or dp_failures:
        # DP 也造不出合法划分（单镜超上限 / 覆盖不全）→ L4 escalate，而不是程序默默拆镜。
        result["outcome"] = "escalate"
        result["failures"] = hard or dp_failures
        result["brief"] = compose_repair_brief(hard or dp_failures) + "\n" + measured_values(
            rows, window, dp_cuts, caps)
        result["reason"] = (hard or dp_failures)[0].line()
        result["escalate_to"] = escalate_target(model=model, locks=locks) or OWNER_BOARD
        return result
    units = unit_windows(rows, dp_cuts, [], caps)
    reason = "模型划分用满 %d 轮返修仍未过四道门，回退 DP：最近一刀 %s" % (
        result["repairs_used"], failures[0].line() if failures else "（无失败记录）")
    if soft:
        reason += "；兜底划分另有 %d 条台词/承接问题：%s" % (len(soft), soft[0].line())
    result["outcome"] = SOURCE_DP
    result["cuts"] = dp_cuts
    result["seams"] = []
    result["groups"] = groups
    result["units"] = units
    result["record"] = packing_record(SOURCE_DP, result["repairs_used"], reason, cuts=dp_cuts,
                                      seams=[], pack_id=result["pack_id"], units=units)
    return result


def _finish(result, outcome, failures, rows, window=None):
    result["outcome"] = outcome
    result["failures"] = failures
    result["brief"] = compose_repair_brief(failures) + "\n" + measured_values(rows, window, [], {})
    result["reason"] = failures[0].line() if failures else ""
    return result


def packing_record(source, repairs_used=0, reason="", cuts=None, seams=None, pack_id="", units=None):
    """``run_state.packing`` 的形状（一次性事实，照 ``end/shot_contract.py`` 的提交租约形态）。

    只有 ``model`` / ``dp_fallback`` 两个来源；兜底时 ``reason`` 必填（红在哪道门、哪一刀、几轮）。
    """
    text = str(reason or "")
    if source == SOURCE_DP and not text:
        text = "DP 兜底：模型划分未过四道门（未记录原因）"
    record = {"source": str(source or ""), "repairs_used": int(repairs_used or 0), "reason": text}
    if pack_id:
        record["pack_id"] = pack_id
    if units:
        record["units"] = len(units)
    return record


def measured_values(rows, facts=None, cuts=None, caps=None):
    """简报第二件必带物：实测值（每单元 Σ、上下限、可下刀位置清单）。"""
    window = facts or {}
    lines = ["实测：单段窗 %s–%ss，装满目标 %ss，镜头合计 %ss。" % (
        _fmt(window.get("unit_min")), _fmt(window.get("unit_max")), _fmt(window.get("pack_target")),
        _fmt(sum(durations_of(rows))))]
    if cuts:
        for unit in unit_windows(rows, cuts, None, caps):
            lines.append("单元 %d 镜头 %s-%s Σ=%ss 承接=%s" % (
                unit["index"], unit["shot_from"], unit["shot_to"], _fmt(unit["seconds"]),
                SEAM_BY_CODE.get(unit["seam"], "（缺）")))
    spots = ["边界 %s（%s）" % (spot["boundary"], "、".join(SEAM_BY_CODE[code] for code in spot["allowed_seams"]))
             for spot in cut_positions(rows, window, caps)[:20]]
    if spots:
        lines.append("可下刀位置：" + "、".join(spots))
    return "\n".join(lines)


def raise_for_failures(failures, message=""):
    """非空失败表 → 异常（交给现有返修回路 ``compose_repair_brief`` 接管）。"""
    picked = [f for f in (failures or []) if isinstance(f, Failure)]
    if not picked:
        return None
    return PackingGateError(picked, message)


# ---------------------------------------------------------------- 小工具
def _call(module, name, fallback=None, *args, **kwargs):
    getter = getattr(module, name, None)
    if not callable(getter):
        return fallback
    try:
        return getter(*args, **kwargs)
    except Exception:                                                    # noqa: BLE001
        return fallback


def _boundary_pair(rows, index):
    if not rows:
        return None, None
    left = rows[index - 1] if 1 <= index <= len(rows) else None
    right = rows[index] if 0 <= index < len(rows) else None
    return left, right


_SENTENCE_END = ("。", "！", "？", "”", "…", "~", "～", ".", "!", "?", "\"")


def _split_line_at(rows, index):
    """边界 ``index|index+1`` 是否正好把一句话拆开；返回人话说明或 ``""``。

    两种实证形态：① 镜头表标了 ``scene_relation=dialogue_split``（一句话被拆开）；
    ② 左镜台词没收句、右镜又带着台词 —— 这句话正被切进两个单元。
    """
    left, right = _boundary_pair(rows, index)
    if left is None or right is None:
        return ""
    if left.get("scene_relation") == "dialogue_split" or right.get("scene_relation") == "dialogue_split":
        return "该边界标注 dialogue_split（一句话被拆开）"
    spoken = (left.get("dialogue") or left.get("narration") or "").strip()
    next_line = (right.get("dialogue") or right.get("narration") or "").strip()
    if spoken and next_line and not spoken.endswith(_SENTENCE_END):
        return "上镜台词「%s」未收句，下镜又接了台词" % _clip(spoken, 24)
    return ""


def _neighbour_hint(units, index):
    names = [str(other["index"]) for other in units
             if other["index"] in (index - 1, index + 1)]
    return "、".join("单元 %s" % name for name in names) or "相邻单元都装不下：改把相邻单元的镜头挪过来"


def _ceil_ratio(seconds, high):
    if not high:
        return 2
    return max(2, int(math.ceil(float(seconds) / float(high))))


def _shot_label(rows, index):
    row = rows[index - 1] if rows and 1 <= index <= len(rows) else None
    if not row:
        return "L%d" % index
    return "%s" % (row.get("id") or "L%d" % index)


def _ordered(values):
    seen = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen


def _clip(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def _fmt(value):
    if value in (None, ""):
        return "?"
    number = float(value)
    return str(int(number)) if abs(number - round(number)) < 1e-6 else ("%.1f" % number)


# ---------------------------------------------------------------- 提示词契约登记
# 只登记元数据（id / where / promises / forbids / note），正文留在上面各判据处不搬。
# 闭环测试在 tests/test_hint_contracts_packing.py。根级导入，不产生跨层边。
_WHERE = "end/packing_gate.py"
for _contract in (
    HintContract("packing.facts.window_missing", _WHERE + ":_window_of",
                 promises=("limits.unit_seconds", "route_pack_id"),
                 forbids=("退回写死的秒数",),
                 note="拿不到路线窗就拒绝裁决，不拿默认包常数硬切（docs/p2-packing-migration.md §3-S1/S2/S5）。"),
    HintContract("packing.parse.no_shots", _WHERE + ":parse_cut_plan",
                 promises=("分镜门", "镜号", "时长"),
                 note="镜头表无正时长镜 → 出路在上游分镜门，不是改切点。"),
    HintContract("packing.parse.duplicate_unit", _WHERE + ":parse_cut_plan",
                 promises=("单元N: 镜头 a-b",), forbids=("一个单元写两行",),
                 note="单元号重复 = 结构错。"),
    HintContract("packing.parse.no_cut_lines", _WHERE + ":parse_cut_plan",
                 promises=("单元N: 镜头 a-b", "承接: ①②③④"),
                 note="稿子里没有切点行 → 请模型只交切点。"),
    HintContract("packing.parse.unit_numbers", _WHERE + ":parse_cut_plan",
                 promises=("unit_index",),
                 note="单元号 1 起连续，就是回传 Pro 的 unit_index。"),
    HintContract("packing.parse.seam_glyph", _WHERE + ":_set_seam",
                 promises=("①", "②", "③", "④"),
                 note="经 parse_cut_plan 不可达：_SEAM_LINE/_SEAM_HEAD 正则只收 ①②③④，非法 glyph 静默落成「缺承接」(seam_missing)，本条永不触发。见回报。"),
    HintContract("packing.parse.double_seam", _WHERE + ":_set_seam",
                 forbids=("一刀写两条承接",), note="每一刀只有一种接续手段。"),
    HintContract("packing.parse.seconds_written", _WHERE + ":_time_note_failure",
                 promises=("镜头号区间",), forbids=("模型写秒数",),
                 note="时长由程序按镜头表 sum，模型伸手写秒数 = 结构错。"),
    HintContract("packing.parse.inverted_range", _WHERE + ":_checked_shapes",
                 promises=("起 ≤ 止",), note="区间倒挂会把全片时码打乱。"),
    HintContract("packing.parse.seam_count", _WHERE + ":_checked_shapes",
                 forbids=("末单元后面写承接",), note="末单元后面没有刀。"),
    HintContract("packing.parse.first_start", _WHERE + ":_checked_shapes",
                 promises=("首段起镜必须是 1",), note="否则前面的镜头没人渲染。"),
    HintContract("packing.parse.last_end", _WHERE + ":_checked_shapes",
                 promises=("末段止镜",), note="漏掉的镜头不会进任何一发请求。"),
    HintContract("packing.parse.boundary_gap", _WHERE + ":_checked_shapes",
                 promises=("首尾相接",), note="下一段从上一段止镜的下一镜开始。"),
    HintContract("packing.parse.seam_missing", _WHERE + ":_checked_shapes",
                 promises=("承接: ①②③④", "②"), note="拿不准默认 ②（参考素材锁一致性）。"),
    HintContract("packing.g1.single_shot_over_cap", _WHERE + ":gate_unit_sums",
                 promises=("action_continuous", "拆成"), forbids=("钳成", "程序替你默默拆"),
                 note="单镜超上限 owner=storyboard（L4）；拆镜后封装层仍需重划单元，否则撞 declared_over_cap。"),
    HintContract("packing.g1.unit_over_cap", _WHERE + ":gate_unit_sums",
                 promises=("收早一点",), note="多镜单元超上限 → 这一刀收早，多出的并入下一单元。"),
    HintContract("packing.g1.unit_under_min", _WHERE + ":gate_unit_sums",
                 promises=("并进相邻单元",),
                 note="「并进相邻单元」在合计 > unit_max 时会撞 over_cap（振荡）；安全修法是重平衡切点而非字面合并。见回报。"),
    HintContract("packing.g2.inverted_range", _WHERE + ":gate_shot_coverage",
                 promises=("起 ≤ 止",),
                 note="文本路径被 parse 结构层(_checked_shapes)遮蔽，仅程序化 cuts 经 evaluate_packing 可达。"),
    HintContract("packing.g2.out_of_board", _WHERE + ":gate_shot_coverage",
                 promises=("真实存在的镜头",), note="只能切镜头表里有的镜；文本路径被 parse 遮蔽。"),
    HintContract("packing.g2.overlap", _WHERE + ":gate_shot_coverage",
                 forbids=("一个镜头进两个单元",), note="同一段画面不会被渲染两遍；文本路径被 parse 遮蔽。"),
    HintContract("packing.g2.gap", _WHERE + ":gate_shot_coverage",
                 promises=("首尾相接", "覆盖"), note="漏镜 = 这段戏没有画面；文本路径被 parse 遮蔽。"),
    HintContract("packing.g2.missing_shots", _WHERE + ":gate_shot_coverage",
                 promises=("补进最近的单元",), note="漏掉的镜头不会进任何一发提交；文本路径被 parse 遮蔽。"),
    HintContract("packing.g3.seam_invalid", _WHERE + ":gate_seam_choice",
                 promises=("①②③④", "②"),
                 note="缺/非法手段码；文本路径缺承接被 parse seam_missing 遮蔽，程序化 seams 经 evaluate_packing 可达。"),
    HintContract("packing.g3.first_frame_unsupported", _WHERE + ":gate_seam_choice",
                 promises=("②", "参考素材锁一致性"), note="路线 continuity.first_frame=false 时 ① 处处不可选。"),
    HintContract("packing.g3.first_frame_discrete", _WHERE + ":gate_seam_choice",
                 promises=("②", "参考素材锁一致性"), forbids=("离散镜头用 ①",),
                 note="① 只留给连贯动作被拆开/一镜到底/单场超上限三种位置。"),
    HintContract("packing.g4.dialogue_split", _WHERE + ":gate_dialogue_whole",
                 promises=("台词收句处", "可下刀位置"), forbids=("为了压时长删台词",),
                 note="把刀挪到收句处，或回分镜整句挪到下一镜。"),
    HintContract("packing.evaluate.no_shots", _WHERE + ":evaluate_packing",
                 promises=("分镜门", "镜号", "时长"), note="空镜头表 → 先过分镜门。"),
    HintContract("packing.evaluate.no_cuts", _WHERE + ":evaluate_packing",
                 promises=("单元N: 镜头 a-b", "承接: ①②③④"), note="cuts=[] 程序化路径才出本条。"),
    HintContract("packing.decide.no_shots", _WHERE + ":decide_packing",
                 promises=("分镜门", "镜号", "时长"), note="空镜头表 → outcome=unavailable。"),
    HintContract("packing.decide.no_cuts", _WHERE + ":decide_packing",
                 promises=("单元N: 镜头 a-b", "承接: ①②③④"),
                 note="cuts=[] 程序化路径才出本条；文本无切点行出的是 parse.no_cut_lines。"),
):
    register(_contract)
del _contract
