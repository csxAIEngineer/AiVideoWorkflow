"""Packed-unit seam ledger and the official H3 submit fields it writes.

One ledger row per packed feed unit. The row id is that unit's id.
The official id is ``封装单元 N/M``, the same form as the packing heading
``【封装单元 N/M】``. An older stored row that still says ``封装单元 1`` is
the same unit when the heading already has the total.
End submits video_mode, first-frame source, and reference images from the
unit records. D-lock stays on the ledger. Official H3 video generation uses
only ``first_frame`` and ``reference``. Continuity chooses between them.
Packing does not read this ledger.
"""

import logging
import re

from end.product_names import UNIT_NAME, UNIT_TOKEN
from extensibility import Failure
from hint_contracts import HintContract, register
# 参考图张数的单源在路线包：根级 locks.py 读包、end/render/prompts.py 出那一个函数。
# 本文件不再自己写死 9、也不再另算一次 min，免得三处各写各的、哪天漂开。
# H3_MAX_REFERENCE_IMAGES = 厂商天花板（包 limits.ref.image，现值 9）；提交链路的**有效值**
# 是 8（素材链路 MAX_SHOT_REFERENCES 还压着），走 reference_id_cap() / effective_ref_image_cap()。
#
# S5 更新：这个名字**只作为导出面留着**（tests/test_ws1_equivalence.py:368 与
# tests/test_p2_equivalence.py 的基线钉的就是 ``seam_ledger.H3_MAX_REFERENCE_IMAGES == 9``），
# 本文件已经不再拿它做任何收口——从前 ``_listed_ids`` 的 break 与 ``_bound_images`` 的切片都
# 用它（= 第八处路线无关写法），现在两处都改走 ``reference_quota(route)``。
# 守卫：tests/test_stale_records.py::NoRouteBlindSliceTest（切片 / 比较 / min 都不许再出现常数）。
from end.render.prompts import H3_MAX_REFERENCE_IMAGES, effective_ref_image_cap

_LOG = logging.getLogger(__name__)

# Official H3 submit modes. ``text`` and ``first_last_frame`` are not used.
VIDEO_MODES = ("first_frame", "reference")
D_LOCKS = ("none", "1", "2", "3", "4")
FRAME_MODES = ("first_frame",)
# Retired modes still drop reference stills if an older row carries them.
_RETIRED_FRAME_MODES = ("text", "first_last_frame")
# Plot still running across the cut. ``same_scene`` is not in this set:
# 同场景，事件断开 uses that same token. A plot group, a new scene, a time
# or place jump, and an emotion landing are cuts, not continuations.
PLOT_CONTINUOUS_RELATIONS = ("dialogue_split", "oner")
WRITING_MODES = (
    "普通衔接",
    "独立批量强连续",
    "首帧增强",
    "调度增强",
    "视频延长强连续",
)
SIZE_LADDER = (
    "大远景",
    "远景",
    "全景",
    "中全景",
    "中景",
    "中近景",
    "近景",
    "特写",
    "大特写",
)
SCENE_RELATIONS = (
    "opening",
    "same_scene",
    "new_scene",
    "time_jump",
    "place_jump",
    "plot_group",
    "dialogue_split",
    "oner",
    "emotion_landing",
)
# First packed unit has no inbound seam. Later units stay in the same place
# unless the ledger names another relation. 剧情段 default is ②, and most
# cuts in this product do not change place.
FIRST_UNIT_SCENE_RELATION = "opening"
DEFAULT_SCENE_RELATION = "same_scene"
# Longer phrases are listed first. The lookup also sorts by length so a
# short alias cannot claim a more specific phrase.
_SCENE_RELATION_PHRASES = (
    ("同场景，连续", "same_scene"),
    ("同场景，事件断开", "same_scene"),
    ("同场景", "same_scene"),
    ("同场", "same_scene"),
    ("same_scene", "same_scene"),
    ("新场景", "new_scene"),
    ("换场", "new_scene"),
    ("new_scene", "new_scene"),
    ("时间跳跃", "time_jump"),
    ("时间跳", "time_jump"),
    ("换时间", "time_jump"),
    ("time_jump", "time_jump"),
    ("地点跳", "place_jump"),
    ("换地点", "place_jump"),
    ("place_jump", "place_jump"),
    ("剧情段", "plot_group"),
    ("剧情组", "plot_group"),
    ("plot_group", "plot_group"),
    ("一句话被拆开", "dialogue_split"),
    ("对白拆分", "dialogue_split"),
    ("dialogue_split", "dialogue_split"),
    ("一镜到底", "oner"),
    ("oner", "oner"),
    ("情绪落地", "emotion_landing"),
    ("情绪收尾", "emotion_landing"),
    ("emotion_landing", "emotion_landing"),
    ("无入缝", "opening"),
    ("开场", "opening"),
    ("首段", "opening"),
    ("opening", "opening"),
)
CONTINUE_RELATIONS = ("same_scene", "dialogue_split", "oner")
EMPTY_USES = ("情绪空镜", "音效桥", "时空转场")
_EMPTY_ALIAS = {
    "emotion": "情绪空镜",
    "sound_bridge": "音效桥",
    "time_place": "时空转场",
    "情绪": "情绪空镜",
    "音效桥空镜": "音效桥",
    "时空": "时空转场",
}
FREEZE_WORDS = ("定格", "完全静止", "硬定格", "定格尾帧")
SHOT_VIDEO_FIELDS = (
    "video_mode",
    "end_image",
    "first_frame_source",
    "video_images",
    "seam_d_lock",
    "writing_mode",
    "redraw_still",
)
CONTRACT = "shot-prose-v1"


def _text(value):
    return str(value or "").strip()


def _is_extracted_tail(image_id):
    """True for a finished clip's real last frame, such as ``S03_tail``.

    That still is not a designed end frame. Official submit params stay
    ``first_frame`` or ``reference`` with an empty end frame. The render
    loop writes the extracted id onto the unit after the clip is on disk.
    """
    from end.render_loop import is_extracted_tail_id

    return is_extracted_tail_id(image_id)


def _fold_scene_relation(value):
    """Strip, casefold, and read fullwidth punctuation as ASCII."""
    chars = []
    for ch in str(value or ""):
        code = ord(ch)
        if code == 0x3000:
            chars.append(" ")
        elif code == 0x3001:
            chars.append(",")
        elif code == 0x3002:
            chars.append(".")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(ch)
    return "".join(chars).strip().casefold()


def _compile_scene_relation_aliases():
    folded = []
    for phrase, token in _SCENE_RELATION_PHRASES:
        key = _fold_scene_relation(phrase)
        if key and token in SCENE_RELATIONS:
            folded.append((key, token))
    folded.sort(key=lambda item: len(item[0]), reverse=True)
    return tuple(folded)


_SCENE_RELATION_ALIASES = _compile_scene_relation_aliases()


def _relation_alias_at(text, alias):
    if text == alias:
        return True
    if not alias or not text.startswith(alias):
        return False
    nxt = text[len(alias):len(alias) + 1]
    if not nxt:
        return True
    ch = nxt[0]
    if ch == "_" or ch.isalnum():
        return False
    return True


def normalize_scene_relation(value, *, first=False):
    """Return the SCENE_RELATIONS token to store.

    A value already in the closed set is kept. Aliases match after strip,
    casefold, and fullwidth punctuation folded to ASCII. A longer phrase
    wins. Missing or unrecognized text uses FIRST_UNIT_SCENE_RELATION on
    the first packed unit and DEFAULT_SCENE_RELATION on every later unit.
    """
    text = _fold_scene_relation(value)
    if text:
        for token in SCENE_RELATIONS:
            if text == token:
                return token
        for alias, token in _SCENE_RELATION_ALIASES:
            if _relation_alias_at(text, alias):
                return token
    if first:
        return FIRST_UNIT_SCENE_RELATION
    return DEFAULT_SCENE_RELATION


def invalid_scene_relation_error(shot_id):
    return "%s 的场景关系无效。scene_relation 只能是：%s。" % (
        shot_id,
        "、".join(SCENE_RELATIONS),
    )


def _lock(value):
    text = _text(value)
    aliases = {
        "①": "1",
        "②": "2",
        "③": "3",
        "④": "4",
        "none": "none",
        "0": "none",
    }
    if text in aliases:
        return aliases[text]
    lowered = text.lower()
    if lowered in aliases:
        return aliases[lowered]
    if text in ("1", "2", "3", "4"):
        return text
    return text


def _bound_images(shot, route=None):
    """一条镜头行绑上的静帧。收口交给 ``_listed_ids``：**本文件不再自己数 9**。"""
    found = []
    for item in (shot or {}).get("images") or []:
        text = _text(item)
        if text and text not in found:
            found.append(text)
    return _listed_ids(found, route=route)


def _size_class(value):
    text = _text(value)
    if text in SIZE_LADDER:
        return text
    return ""


def normalize_shot_size(value):
    """A 景别阶梯 term, or the original text when it is not one.

    ``中景镜头`` is a ladder word plus a suffix. A made-up size is left as
    written so the machine check still fails it. This does not pick a
    different size.
    """
    text = _text(value)
    if not text:
        return ""
    if text in SIZE_LADDER:
        return text
    for suffix in ("镜头", "景别"):
        if text.endswith(suffix):
            stem = text[: -len(suffix)].strip(" ：:")
            if stem in SIZE_LADDER:
                return stem
    return text


def _empty_use(value):
    text = _text(value)
    if text in EMPTY_USES:
        return text
    return _EMPTY_ALIAS.get(text, text)


def _flag(value):
    """True for a real continuity mark. Missing and the string false stay false."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 1
    return _text(value).lower() in ("1", "true", "yes", "y", "是")


def _listed_ids(ids, route=None, kind="image"):
    """去空、去重、保序，并按**这条路线的交付配额**收口。

    S5：这里从前无条件 break 在 ``H3_MAX_REFERENCE_IMAGES``——**第八个写法**（S4 那轮只找了
    七处切片）。9 是 import 期从**默认包**读的厂商天花板：换路线它不变，既不是本路线交付位
    （happywan-45 = 20），也不是无身份口径（8）。实测项目 79e5e6284835 的 10 条稿引正是被它
    砍成 9 条的，而读数路径（``packed_units``）拿到的就是这个 9。

    **选择：没带身份 = 显式降级，不静默。** ``route=None`` 直接走 ``reference_quota(None)``，
    即"读不到路线包"那条既有出口——一次性 WARNING（``_warn_quota_fallback_once``）+ 落
    ``MAX_MATERIALS``。理由三条：
      ① 与 ``cap_reference_ids`` / ``_reference_cap`` **同一条口径**，不再另立第四个数字；
      ② 静默用常数正是这一路在反的暗渠，warning 让"调用方没带身份"在日志里看得见；
      ③ 数值 9→8 只会更保守（少挂一张），不会把配额放大去撞厂商天花板。
    代价是**没带身份的调用方会少一张**——所以 ``packed_units`` 那一族全部加了 ``locks`` 形参，
    带身份才是正解（见 ``stale_submit_records`` 与本文件顶部那格）。
    """
    limit = reference_quota(route, kind)
    images = []
    for item in ids or []:
        text = _text(item)
        if text and text not in images:
            images.append(text)
        if len(images) >= limit:
            break
    return images


def reference_id_cap():
    """Official still cap. Asset refs stop at ``MAX_SHOT_REFERENCES``; the pack's vendor ceiling is 9.

    WS1 起这一格只有一条算式、一个出处：``prompts.effective_ref_image_cap()``（包
    ``limits.ref.image`` × 素材链路 ``MAX_SHOT_REFERENCES``）。现网有效值仍是 8，行为不变；
    P3 素材链路改造后那个 min 由那边一起摘，本文件不用改。

    S4 之后它是**没有路线身份时**的旧口径（未登记路线的项目仍走这一格）；有身份的项目走
    ``reference_quota(route)``。两者今天同为 8（默认包 wan3-30 的 ``ui.ref_slots.image`` = 8），
    所以老项目行为一字不变。
    """
    return effective_ref_image_cap()


# ---------------------------------------------------------------- 交付配额（S4：路线驱动）
#
# 分工（P3 定、S4 沿用，不许并轨）：
#   · **提交侧**截断读厂商天花板 ``limits.ref.image``（``end/render/prompts.assemble_shot_media``
#     用 ``ref_image_limit(pack_id)``）—— 那里管的是「这条 API 吃得下几张」；
#   · **交付墙**读路线包 ``ui.ref_slots[kind]`` —— 这里管的是「这条路线在素材链路上真挂得上几张」。
# 两个数各查各的：9 张的 wan3 项目不许在交付层被压成 8（厂商天花板 9 = 配额 8，取小的那一步
# 由包表自己负责），50 张的 happywan 也不许把厂商天花板当交付能力端上来。
#
# ``ui.ref_slots`` 为什么不是 ``limits.ref``：包解析器的校验（pack_resolver §规则 4 之后那格）
# 就是按「ref_slots 超 limits 即报错」写的 —— 前者是**现网交付位**，后者是**厂商上限**。
# 交付层溢出的根因在分镜资产栏 → 与 ``packing_gate.OWNER_BOARD`` 同值同职责（L4 escalate 的键）。
# 取字面量而不是 import 那个符号：本文件只吃 extensibility 的 Failure，不为一个字符串再拉一条边；
# 两处取值是否漂开由 tests/test_s4_quota.py 钉住。
QUOTA_OWNER = "storyboard"
QUOTA_CODES = {"image": "EXT-MAT-01", "video": "EXT-MAT-02", "audio": "EXT-MAT-03"}
REF_KINDS = ("image", "video", "audio")

# 包表/包格读不到时的显式 fallback。数值口径 = ``end/intake.MAX_MATERIALS``（素材链路改造前
# 那三道硬编码墙里的第一道）。**不在顶层 import intake**：``intake → board_shots`` 这条链迟早
# 会绕回本文件，import 期成环；只在真正落 fallback 的那一格惰性取。
_QUOTA_FALLBACK_ALIAS = "MAX_MATERIALS"
_QUOTA_WARNED = False


def _warn_quota_fallback_once(reason):
    """读不到包表 = 显式降级，一次就够（照 ``locks._warn_pack_table_once`` 的做法）。"""
    global _QUOTA_WARNED
    if _QUOTA_WARNED:
        return
    _QUOTA_WARNED = True
    _LOG.warning(
        "参考素材交付配额读不到路线包（%s）：落回常数 %s=%s 并留这一条痕（只报一次）。"
        "这不是静默降级——装了 config/route_packs.json 的机器请查包表或这条路线的 ui.ref_slots。",
        reason, _QUOTA_FALLBACK_ALIAS, _quota_fallback(),
    )


def _quota_fallback():
    """fallback 常数：``end.intake.MAX_MATERIALS``（惰性 import，见上面那格注释）。"""
    try:
        from end.intake import MAX_MATERIALS

        return int(MAX_MATERIALS)
    except Exception:                                      # noqa: BLE001 - 常数取不到时用出厂值
        return 8


def quota_route(locks_or_pack_id):
    """``locks`` 字典 / pack id / 旧锁值 → pack id；读不到返回 ""（调用方落 fallback）。"""
    import locks as _route_locks

    if isinstance(locks_or_pack_id, dict):
        try:
            return str(_route_locks.route_pack_id(locks=locks_or_pack_id) or "")
        except Exception as error:                         # noqa: BLE001
            _warn_quota_fallback_once("route_pack_id(locks) 抛了 %s" % (type(error).__name__,))
            return ""
    text = str(locks_or_pack_id or "").strip().lower()
    if not text:
        return ""
    try:
        return str(_route_locks.route_pack_id(model=text) or text).strip().lower()
    except Exception:                                      # noqa: BLE001
        return text


def reference_quota(locks_or_pack_id=None, kind="image"):
    """这条路线**当前真能交付**的参考素材条数（包 ``ui.ref_slots[kind]``）。

    参数吃三种身份：``spec["locks"]`` 字典、pack id 字符串、旧锁值（``h3`` / ``2.0`` …）——
    单一入口，调用方不必自己先换算。读不到（没记路线 / 包表缺格 / 值非法）→ 落
    ``end/intake.MAX_MATERIALS`` 并 ``warning`` **恰好一次**（``_QUOTA_WARNED``）。
    """
    name = str(kind or "image").strip().lower()
    if name not in REF_KINDS:
        _warn_quota_fallback_once("不认识的种类 ui.ref_slots.%s" % name)
        return _quota_fallback()
    route = quota_route(locks_or_pack_id)
    if not route:
        _warn_quota_fallback_once("这条项目没记路线，问不出 ui.ref_slots.%s" % name)
        return _quota_fallback()
    import locks as _route_locks

    pack = _route_locks.route_pack(route)
    slots = ((getattr(pack, "ui", None) or {}).get("ref_slots") or {}) if pack else {}
    value = slots.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) <= 0:
        _warn_quota_fallback_once("包 %s 的 ui.ref_slots.%s=%r 不是正整数" % (route, name, value))
        return _quota_fallback()
    return int(value)


def report_reference_overflow(found, overflow, limit, kind="image", label="", report=None):
    """超额的那几条**必须留痕**：WARNING 是老账，``Failure`` 是新账（两者都只在本轮真溢出时出）。

    ``Failure`` 沿用 ``end/packing_gate`` 那一格形状（``owner`` / ``code`` / ``message`` /
    ``scope`` / ``fix_hint``）——素材链路不再造第三种条目。``owner=storyboard`` = L4 escalate
    的既有路由键，``code=EXT-MAT-0x`` 是素材链路口径（时长窗那族 EXT-PACK-01…06 归 packing_gate）。
    """
    if not overflow:
        return found
    prefix = ("%s 的" % label) if label else ""
    _LOG.warning(
        "%s参考%s超过本路线交付配额 %s 条，按分镜顺序保留 %s，被拒 %s",
        prefix, kind, limit, "、".join(found), "、".join(overflow),
    )
    if isinstance(report, list):
        report.append(Failure(
            QUOTA_OWNER,
            QUOTA_CODES.get(kind, QUOTA_CODES["image"]),
            "%s参考%s共 %d 条，超过本路线交付配额 %d 条：已交付 %s，被拒 %s（被拒的没丢，留在镜头数据里）" % (
                prefix or "本单元", kind, len(found) + len(overflow), limit,
                "、".join(found), "、".join(overflow),
            ),
            scope=label,
            fix_hint="把被点名的 %d 条从这一镜的资产栏摘掉，或换一条交付配额更高的路线（当前配额 %d）"
                     % (len(overflow), limit),
        ))
    return found


def split_reference_quota(ids, route=None, kind="image", label="", report=None):
    """按交付配额切成 ``(保留, 被拒, 配额)``。保留侧守原顺序、去重；被拒的一条不丢。

    ``route`` 传 None（调用方没有路线身份）→ 沿用旧的 ``reference_id_cap()`` 口径，行为不变；
    传了字典/包 id/旧锁值 → 走 ``reference_quota(route, kind)``。
    """
    limit = reference_id_cap() if route is None else reference_quota(route, kind)
    found = []
    overflow = []
    for item in ids or []:
        text = _text(item)
        if not text or text in found or text in overflow:
            continue
        if len(found) >= limit:
            overflow.append(text)
        else:
            found.append(text)
    report_reference_overflow(found, overflow, limit, kind=kind, label=label, report=report)
    return found, overflow, limit


def cap_reference_ids(ids, label="", route=None, kind="image", report=None):
    """Keep storyboard order. Drop the tail past the official cap and say which ids went.

    S4：``route`` 给了就按**这条路线的交付配额**收口（``ui.ref_slots``），没给沿用旧算式；
    超出的一律留痕——老调用方看到 WARNING，传了 ``report``（list）的还拿到一条 ``Failure``，
    被拒 id 同时由 ``split_reference_quota`` 的第二格带回，不再静默蒸发。
    """
    found, _overflow, _limit = split_reference_quota(ids, route=route, kind=kind, label=label, report=report)
    return found


# ---------------------------------------------------------- 历史记录的两类事实（S5 规则）
#
# 规则一句话：**历史记录里"派生出来的事实"不许覆盖当场可重算的事实。**
#
# 事故（项目 79e5e6284835，happywan-45）：交付配额已从 8 放开到 20、七处收口点都带上了路线
# 身份，用户那一发**仍然只发 8 张**。根因不在代码里，而在盘上那条旧提交记录——它的
# ``video_images`` / ``images`` 是 bug 期间写进去的 8 条，``workflow_from_spec`` 的
# ``mode == "reference"`` 分支照"记录优先"如实沿用，于是刚修好的 ``_reference_cap(locks)=20``
# 根本没机会被问到。清掉那条记录，同一份 spec 就按稿引算出 10 条。
#
# 通用形态：**"存下来的旧事实"覆盖"当场算出的新事实"**。用户看到的现象是"我明明修好了，
# 怎么还是老行为"——它不是 bug（代码是对的），所以比 bug 难查得多。
# 更早那次（项目 fc88537177c8）是这条规则的**半截**：那回记录里是**空列表**，
# 旧写法 ``kept if kept else 现算`` 侥幸让了位；当时只补了"空才让位"，没把原则立起来，
# 于是记录非空时旧事实照样赢——也就是本格这次的 8 张。现在整格按**类型**判，不看空不空。
#
# 判据不是字段名，而是**换一个时刻重算，答案会不会变**：
#   · **创作决定**（用户/模型当场选的）→ 重算等于程序替用户改主意 → **照实沿用**；
#   · **派生事实**（素材表 + 路线配额算出来的）→ 配置一改答案就变 → **现算优先**，
#     历史记录只做两件事：① 校验（不一致必须留痕，不一致本身就是"配置/素材表动过"的证据）
#     ② 现算拿不出东西时的兜底。
#
# 这张表是**唯一出处**：下一轮进来新字段，改这里，不要把判据散进各个 if。
# 认不出的字段一律按 ``creative`` 处理（宁可沿用旧账，也不让程序悄悄替用户改决定），
# 但 ``submit_field_class`` 把口径摊开了，``tests/test_stale_records.py`` 钉住
# "``SHOT_VIDEO_FIELDS`` 每一格都归过类"——加了字段没归类，测试先红。
SUBMIT_FIELD_KINDS = (
    # 创作决定：只有当事人能改。
    ("video_mode", "creative", "走 reference 还是 first_frame 是连贯性判定 + 用户改过的走法"),
    ("first_frame_source", "creative", "首帧取哪一格（none/previous_tail/指定资产）是当场选的"),
    ("end_image", "creative", "尾帧点的是哪张图，素材表里没有它的出处，重算算不出来"),
    ("seam_d_lock", "creative", "入缝强度是台账行的决定，不随配额变"),
    ("writing_mode", "creative", "写法档位是人选的枚举"),
    ("redraw_still", "creative", "要不要重画那张静帧是人的决定"),
    # 派生事实：素材表 + 路线配额，任何时候都能重算，且重算才是当前真相。
    ("images", "derived", "参考图列表 = 稿引/资产栏 ∩ 素材表，再按本路线交付配额收口"),
    ("video_images", "derived", "提交记录里那串 id 只是 images 的另一张脸，不是新事实"),
)
CREATIVE_SUBMIT_FIELDS = tuple(n for n, k, _w in SUBMIT_FIELD_KINDS if k == "creative")
DERIVED_SUBMIT_FIELDS = tuple(n for n, k, _w in SUBMIT_FIELD_KINDS if k == "derived")
SUBMIT_FIELD_REASON = {name: why for name, _k, why in SUBMIT_FIELD_KINDS}
# 没归类的字段走保守侧：沿用记录，不重算。
UNKNOWN_SUBMIT_FIELD_KIND = "creative"


def submit_field_class(name):
    """这一格属于哪一类：``creative``（沿用）/ ``derived``（重算）。未归类 → ``creative``。"""
    for field_name, kind, _why in SUBMIT_FIELD_KINDS:
        if field_name == _text(name):
            return kind
    return UNKNOWN_SUBMIT_FIELD_KIND


def _plain_ids(ids):
    """去空、去重、保序，**不钳位**。

    这里不套 ``_listed_ids``：那一格会按**配额**再收一次口，而现算的那条路
    （``cap_reference_ids`` / ``_reference_cap``）已经按同一条路线收过口了——重复收口正是
    "同一件事第二个写法"的温床（S4 的七处、S5 的第八处都是这么长出来的）。
    """
    out = []
    for item in ids or []:
        text = _text(item)
        if text and text not in out:
            out.append(text)
    return out


def record_diff_entry(unit_id, field, record_ids, current_ids, route=None, used="current"):
    """一条对账条目（**留痕，不阻断**）。形状固定，CLI / 排障 / 测试都读这一份。

    ``delta`` = 现值条数 - 记录条数，就是人要问的"差几条"（事故那一发：10 - 8 = +2）。
    ``blocking`` 恒为 ``False``：这一层只报事实，能不能出片是 gate 层的职权，
    把"记录过期"升级成暂停等于用旧账否决新配置。
    """
    record = _plain_ids(record_ids)
    current = _plain_ids(current_ids)
    missing = [item for item in current if item not in record]
    extra = [item for item in record if item not in current]
    if not record:
        reason = "record_empty"          # 记录那格是空的（多半写于收口修好之前）
    elif not missing and not extra:
        reason = "record_reordered"      # 同一批 id，顺序不同
    elif not extra:
        reason = "record_shorter"        # 事故那一发：现值比记录长（配额放开 / 素材表加了）
    elif not missing:
        reason = "record_longer"         # 现值比记录短（素材表删了 / 配额收紧）
    else:
        reason = "record_drifted"        # 两侧各有对方没有的 id
    kind = submit_field_class(field)
    quota = reference_quota(route, "image") if route is not None else reference_id_cap()
    detail = "%s 的参考素材：提交记录 %d 条（%s），当前路线算出 %d 条（%s），差 %+d 条，配额 %d；" \
             "这一发按%s，依据 %s" % (
        unit_id or "本单元", len(record), "、".join(record) or "空",
        len(current), "、".join(current) or "空", len(current) - len(record), quota,
        "现算值" if used == "current" else "记录兜底",
        SUBMIT_FIELD_REASON.get(field, "未归类字段按创作决定沿用记录"),
    )
    return {
        "unit_id": _text(unit_id),
        "field": _text(field),
        "kind": kind,                       # creative / derived
        "record": record,
        "current": current,
        "record_count": len(record),
        "current_count": len(current),
        "delta": len(current) - len(record),  # 差几条（正数 = 记录偏少）
        "missing": missing,                 # 现值有、记录没有
        "extra": extra,                     # 记录有、现值没有
        "quota": quota,
        "reason": reason,
        "used": used,
        "blocking": False,
        "detail": detail,
    }


def reconcile_reference_stills(current_ids, record_ids, *, unit_id="", field="video_images",
                              route=None, notes=None, authoritative=True):
    """reference 单元这一发带哪串参考图：**现算优先**，记录只做校验与兜底。

    返回可直接当 ``images`` 的列表；``notes`` 传 list 就追加一条 ``record_diff_entry``
    （不传也照样 WARNING 留痕）。三条口径：
      ① 现算拿得出东西 → 用现算，**记录条数绝不是上限**（旧写法 ``kept or 现算`` 正是把
         记录当成了上限）；
      ② 现算拿不出东西（资产表空、稿引解析不出）→ 回落到记录，行为与改前逐字一致；
      ③ 两侧不一致 → 只留痕，不阻断（``blocking=False``）。

    ``authoritative=False`` = 现算那一路其实没算出东西，只是**按索引抄了相邻镜头行**
    （``storyboard_index_fallback``）。猜来的值没有资格压过既有事实，所以这一格退回旧口径：
    记录优先、记录空才用现值，也不留痕（不一致的是"猜测 vs 记录"，不是新旧事实）。
    """
    current = _plain_ids(current_ids)
    record = _plain_ids(record_ids)
    if not authoritative:
        return record or current
    if not current:
        return record
    if current != record:
        entry = record_diff_entry(unit_id, field, record, current, route=route, used="current")
        _LOG.warning("%s（%s，不阻断出片）", entry["detail"], entry["reason"])
        if isinstance(notes, list):
            notes.append(entry)
    return current


def stale_submit_records(spec, locks=None):
    """排障出口：这个项目**哪些单元**的参考素材记录与当前路线算出的现值不一致、差几条。

    纯函数：只读 ``spec``，**不改写**。不改写的理由是"改写等于程序替用户做决定"——
    记录里混着创作决定（``video_mode`` / ``end_image`` / ``seam_d_lock``），一次静默重写
    会连带把用户改过的走法按现在的素材表重算掉；而且盘上那条旧账本身是证据，抹掉它下次
    排障就再也看不到"当初存的到底是几条"。要落盘，请由人显式发起（CLI 拿到这些条目后自己
    决定改哪几格），这里只提供判断与数据。

    返回 ``[record_diff_entry 形状的 dict]``，只含不一致的单元；一致或没有封装单元 → ``[]``。
    """
    from end.workflow_from_spec import assemble_steps   # 惰性：顶层 import 会与它互指成环

    notes = []
    assemble_steps(spec or {}, locks=locks, stale_notes=notes)
    return list(notes)


def _reference(ids, route=None):
    """Reference mode even when no still is bound yet. Never falls back to text."""
    return {
        "video_mode": "reference",
        "images": _listed_ids(ids, route=route),
        "end_image": "",
        "first_frame_source": "none",
    }


def _first_frame():
    """Previous tail only. No asset refs and no end frame in the same call."""
    return {
        "video_mode": "first_frame",
        "images": [],
        "end_image": "",
        "first_frame_source": "previous_tail",
    }


def continues_from_previous(entry, shot=None, *, first=False):
    """Whether this packed unit continues the previous unit's action or plot.

    The first packed unit has no previous tail, so it is never continuous.
    A later unit from an over-limit split of the same scene is also
    continuous: those shots are marked ``action_continuous`` so they
    stitch with first_frame from the previous tail.

    Action-continuous: ``action_continuous`` is true. The action, camera
    direction, light, or prop state does not reset across the cut (同场景顺延,
    连贯动作被拆开). That is the continuity ``segment-splicing.md`` treats as
    the cut still being the same action.

    Plot-continuous: ``plot_continuous`` is true, or ``scene_relation`` is
    ``dialogue_split`` (一句话被拆开) or ``oner`` (一镜到底). ``same_scene``
    alone is not plot-continuous, because 同场景，事件断开 stores that same
    token. ``plot_group``, ``new_scene``, ``time_jump``, ``place_jump``, and
    ``emotion_landing`` are cuts.

    D-lock is recorded separately. It does not choose the video mode.
    """
    if first:
        return False
    entry = entry or {}
    shot = shot or {}
    if (
        _flag(entry.get("action_continuous"))
        or _flag(entry.get("plot_continuous"))
        or _flag(shot.get("action_continuous"))
        or _flag(shot.get("plot_continuous"))
    ):
        return True
    relation = normalize_scene_relation(entry.get("scene_relation"), first=False)
    return relation in PLOT_CONTINUOUS_RELATIONS


def needs_first_frame(entry, shot=None, *, first=False):
    """角色优先策略：first_frame 只留给真正连续的动作。

    角色一致是底线——reference（带角色立绘锁身份）是默认。只有分镜标明
    「连贯动作被拆开」（action_continuous）或「一镜到底」（oner）才用 first_frame
    保动作衔接；对话拆分（dialogue_split）、剧情连续（plot_continuous）、同场景
    切换等离散镜头一律 reference 锁角色硬切。Wan3.0 首帧与参考图不能同请求，
    故衔接只在分镜明确要求连续动作时让步（fix/seam-character-first）。
    """
    if first:
        return False
    entry = entry or {}
    shot = shot or {}
    if _flag(entry.get("action_continuous")) or _flag(shot.get("action_continuous")):
        return True
    relation = normalize_scene_relation(entry.get("scene_relation"), first=False)
    return relation == "oner"


# Name, index, and the optional total. ``封装单元 1/3`` and ``投喂单元 2/4``.
_UNIT_ID = re.compile(
    r"(%s)\s*(\d+)(?:\s*[/／]\s*(\d+))?" % UNIT_TOKEN
)
_DURATION_LINE = re.compile(
    r"(?m)^(?:duration|duration_seconds)\s*[:=]\s*(\d+(?:\.\d+)?)"
)
_BARE_INDEX = re.compile(r"0*(\d+)$")


def _format_unit_id(name, number, total=None):
    if total:
        return "%s %s/%s" % (name, int(number), int(total))
    return "%s %s" % (name, int(number))


def _parsed_unit_id(value):
    """``(name, index, total or None)`` for an id string. Headings do not match."""
    match = _UNIT_ID.fullmatch(_text(value))
    if not match:
        return None
    total = int(match.group(3)) if match.group(3) else None
    return (match.group(1), int(match.group(2)), total)


def unit_id_from_text(text, index):
    """Official id from the unit heading. ``封装单元 1/3``.

    A heading that already says N/M keeps that total, including ``· 段K``.
    A heading with only the index, and a block with no unit heading, stay
    ``封装单元 1``. New packing always writes the N/M heading.
    """
    heading = ""
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if stripped:
            heading = stripped
            break
    match = _UNIT_ID.search(heading)
    if match:
        total = int(match.group(3)) if match.group(3) else None
        return _format_unit_id(match.group(1), match.group(2), total)
    return "%s %s" % (UNIT_NAME, index)


def _unit_duration(text):
    match = _DURATION_LINE.search(str(text or ""))
    if not match:
        return None
    try:
        return float(match.group(1))
    except (TypeError, ValueError):
        return None


_REFERENCE_CITE = re.compile(r"^参考素材引用\s*[:：]\s*(.*)$")
_REFERENCE_CITE_STOP = re.compile(
    r"^(总体描述|分镜|台词|音效\s*/\s*BGM|风格\s*/\s*情绪|负向清单|duration|资产)\s*[:：]?"
)


def ids_from_reference_cite(text):
    """Ids from a packed unit's ``参考素材引用`` field. ``None`` when the field is absent."""
    lines = str(text or "").splitlines()
    chunks = []
    catching = False
    for line in lines:
        stripped = line.strip()
        match = _REFERENCE_CITE.match(stripped)
        if match:
            catching = True
            if match.group(1).strip():
                chunks.append(match.group(1).strip())
            continue
        if not catching:
            continue
        if not stripped:
            if chunks:
                break
            continue
        if _REFERENCE_CITE_STOP.match(stripped):
            break
        chunks.append(stripped)
        # 这里原来紧跟一个 `break`：只收第一行就停。实测封装稿的引用是**逐行一条**
        # （图1（…）⏎图2（…）⏎…图5（…）），于是 5 条只解析出 1 条，
        # 剩下 4 张参考图在提交时凭空消失（项目 fc88537177c8 就是这条：
        # images 解析成空 → 「参考模式没有可用的参考图」→ 已暂停）。
        # 继续收集，直到遇到停止标记或空行为止。
    if not chunks:
        return None
    found = []
    for part in re.split(r"[、,，\s]+", " ".join(chunks)):
        text = str(part or "").strip()
        # 剥掉厂商/技能写法里的说明后缀：`图1（玩家视角手部资产）` 的 id 是 `图1`。
        # 不剥就和资产 id 空间对不上——资产 id 是 `图1`…`图6`/`A1`，
        # 带括号的字符串永远匹配不到，结果就是"有引用、没参考图"。
        text = re.sub(r"\s*[（(][^）)]*[）)]\s*$", "", text).strip()
        if text and text not in found:
            found.append(text)
    return found or None


def units_from_feed(feed):

    """One record per packed feed unit, in heading order. No video fields yet."""
    from end.prompt_gate import delivery_units

    rows = []
    for index, text in enumerate(delivery_units(feed), 1):
        rows.append({
            "id": unit_id_from_text(text, index),
            "duration": _unit_duration(text),
            "prompt": text,
            "images": [],
        })
    return rows


def _stored_row(stored, by_id, unit_id):
    """Stored submit fields for this official id.

    An older row may still say ``封装单元 1`` while the heading says
    ``封装单元 1/3``. That row is the same unit. Its video fields stay.
    A different token, or two rows for the same index, is not guessed.
    """
    saved = by_id.get(unit_id)
    if isinstance(saved, dict):
        return saved
    parsed = _parsed_unit_id(unit_id)
    if parsed is None:
        return None
    found = []
    for item in stored:
        other = _parsed_unit_id(item.get("id"))
        if other is not None and other[0] == parsed[0] and other[1] == parsed[1]:
            found.append(item)
    if len(found) == 1:
        return found[0]
    return None


def _duration_usable(shot):
    try:
        seconds = float((shot or {}).get("duration"))
    except (TypeError, ValueError):
        return False
    return seconds > 0


def _can_group_rows(rows):
    return bool(rows) and all(_duration_usable(shot) for shot in rows)


def _rows_from_manuscript(spec):
    """Shot rows from 时长 and 资产栏, even when 动作 or 景别机位 are missing."""
    text = (spec or {}).get("storyboard") or ""
    if not _text(text):
        return []
    try:
        from end.storyboard_contract import _blocks, _duration, storyboard_asset_ids
    except ImportError:
        return []
    assets = storyboard_asset_ids(text)
    rows = []
    for block in _blocks(text):
        shot_id = _text(block.get("id"))
        if not shot_id:
            continue
        fields = block.get("fields") or {}
        rows.append({
            "id": shot_id,
            "duration": _duration(fields.get("时长")),
            "images": list(assets.get(shot_id) or []),
        })
    return rows


def _board_rows(spec):
    """Storyboard shots packed into feed units. Unit ids are not shots."""
    rows = []
    for shot in (spec or {}).get("shots") or []:
        if not isinstance(shot, dict) or not _text(shot.get("id")):
            continue
        if _parsed_unit_id(shot.get("id")) is not None:
            continue
        rows.append(shot)
    manuscript = _rows_from_manuscript(spec)
    if _can_group_rows(manuscript) and (
        not _can_group_rows(rows) or len(rows) != len(manuscript)
    ):
        return manuscript
    # 这里只探「这一行有没有素材/时长」，**不数配额**：走 _bound_images 会在没有路线身份时
    # 落 reference_quota(None) —— 每次 apply_feed_binding 都留一条「读不到路线包」的 WARNING，
    # 并按默认包的 8 张悄悄截断一条 20 张配额路线的分镜行。
    if any(shot.get("images") or shot.get("duration") not in (None, "") for shot in rows):
        return rows
    text = (spec or {}).get("storyboard") or ""
    if not _text(text):
        return rows
    try:
        from end.storyboard_contract import known_ids, project_shots
    except ImportError:
        return rows
    projected, report = project_shots(text, known_ids((spec or {}).get("assets")))
    if projected and not report:
        return projected
    return manuscript or rows


def _shot_slices(board, unit_count):
    """Shots packed into each unit, using the same packed groups as feed packing."""
    empty = [[] for _ in range(unit_count)]
    if not board or unit_count <= 0:
        return empty
    durations = []
    usable = True
    for shot in board:
        try:
            seconds = float(shot.get("duration"))
        except (TypeError, ValueError):
            usable = False
            break
        if seconds <= 0:
            usable = False
            break
        durations.append(seconds)
    if not usable:
        if len(board) == unit_count:
            return [[shot] for shot in board]
        return empty
    from end.stage_runner import group_shot_durations

    groups = group_shot_durations(durations)
    if len(groups) != unit_count:
        if len(board) == unit_count:
            return [[shot] for shot in board]
        # 失配从前在这里静默返回空切片：下游 _unit_spoken_fields 只能走兜底，
        # case 4a9655ea0716 的重复旁白正是这一格触发的（贪心 5 组 ≠ 3 单元）。
        # 只留痕，不改分组/返回逻辑。
        _LOG.warning(
            "分镜分组与封装单元数失配：贪心分组 %s 组 ≠ %s 个单元（%s 行分镜），"
            "返回空切片；单元台词/旁白聚合将拿不到覆盖行（case 4a9655ea0716 重复旁白的触发点）。",
            len(groups), unit_count, len(board),
        )
        return empty
    slices = []
    cursor = 0
    for group in groups:
        count = len(group)
        slices.append(board[cursor:cursor + count])
        cursor += count
    return slices


def _ids_for_board_shot(shot, text_ids):
    """Storyboard 资产栏 for one shot. A stored ``images`` list wins over the manuscript."""
    if isinstance(shot, dict) and isinstance(shot.get("images"), list):
        ordered = []
        for item in shot.get("images") or []:
            text = _text(item)
            if text and text not in ordered:
                ordered.append(text)
        return ordered
    return list((text_ids or {}).get(_text((shot or {}).get("id"))) or [])


def _union_shot_images(shots, text_ids, label="", route=None, capped=True):
    """Union of 资产栏, storyboard order, first appearance wins. No extra ids.

    ``capped=False`` 交**没被交付配额收口过**的那一份：编号对账要的是"镜头挂上了什么"，
    配额截断是另一本账（``cap_reference_ids`` 自己记的 ``EXT-MAT-01``）。
    """
    ordered = []
    for shot in shots or []:
        for asset_id in _ids_for_board_shot(shot, text_ids):
            if asset_id not in ordered:
                ordered.append(asset_id)
    return cap_reference_ids(ordered, label, route=route) if capped else ordered


def spec_route(spec, locks=None):
    """这一族函数的路线身份从哪儿来：**调用方给的优先**，其次才吃 ``spec["locks"]``。

    盘上的事实（实测 304 个项目）：``spec.json`` **从不含** ``locks`` 这一格——
    ``end/stage_gates._spec_patch`` 在落盘前 ``merged.pop("locks", None)``，身份住在
    ``locks.json`` 里。所以只拿得到 spec 的读数路径**永远**是路线无关的：
    ``spec.get("locks")`` 一律 None → 落默认包口径（实测 79e5e6284835 读出 8 条，
    而这条路线的配额是 20）。修法不是往 spec 里塞一份 locks 快照（那等于把派生事实
    复制成第二个真源，正是这一路在反的东西），而是**让调用方把身份带进来**——
    于是有了这个形参。
    """
    if locks is not None:
        return locks
    value = (spec or {}).get("locks")
    return value if isinstance(value, dict) and value else None


def unit_storyboard_images(spec, unit_count, locks=None, capped=True):
    """One id list per packed unit, or ``None`` when shots cannot be placed on those units.

    The list is the storyboard 资产栏 of the shots that unit covers. Prompt
    aliases are not consulted.

    ``locks`` = 这条项目的路线身份（``locks.json`` 那份字典、pack id、旧锁值都吃）。
    不给就退 ``spec["locks"]``；两处都没有 → 无身份口径（``reference_quota`` 显式降级：
    一次性 WARNING + ``MAX_MATERIALS``）。

    ``capped=False`` = 按交付配额收口**之前**的那一份（``_union_shot_images`` 同一格）。
    提交路径要收口后的，编号对账要收口前的：稿面引用了第 9 张而镜头真挂了 9 张，
    那是"配额该拦"而不是"编号分叉/未挂"，两件事各归各的账。
    """
    route = spec_route(spec, locks)
    board = _board_rows(spec)
    slices = _shot_slices(board, unit_count)
    if not any(slices):
        return None
    from end.storyboard_contract import storyboard_asset_ids

    text_ids = storyboard_asset_ids((spec or {}).get("storyboard") or "")
    rows = []
    for shots in slices:
        label = "、".join(
            _text(shot.get("id")) for shot in shots if isinstance(shot, dict) and _text(shot.get("id"))
        )
        # 身份必须一路带到收口那一格；这里漏传就会让 happywan-45 的 20 个交付位
        # 在「分镜资产并集」这条来源上重新变回 8（同一类暗渠）。
        rows.append(_union_shot_images(shots, text_ids, label, route=route, capped=capped))
    return rows


def packed_units(spec, locks=None):
    """Packed feed units, with stills and any video fields already stored on them.

    ``locks`` = 路线身份，**读数的条数全靠它**：不给就退 ``spec["locks"]``，两处都没有就落
    无身份口径（显式降级 + 一次性 WARNING）。盘上的 spec 从不带 ``locks``（见
    ``spec_route``），所以 ``packed_units(spec)`` 这种单参调用在 79e5e6284835 上读出 8 条，
    而带身份读出 10 条——生产提交路径带身份（``collect_steps`` 一路传 ``locks``），
    读数/门禁路径**必须**由调用方把 ``locks.json`` 那份传进来。

    The id is the heading form ``封装单元 N/M``. A stored row whose id is that
    unit without the total is read as the heading id. D-lock and the other
    submit fields on that row are copied, not rewritten. Storyboard shot ids
    are not units.

    Reference stills are the storyboard 资产栏 of the shots this unit covers,
    in storyboard order. A ``资产：`` line on the unit is that same list. Prompt
    aliases do not replace it. A stored image list is used only when those
    shots cannot be placed on the units.
    """
    spec = spec or {}
    derived = units_from_feed(spec.get("feed") or "")
    stored = [
        item for item in (spec.get("feed_units") or [])
        if isinstance(item, dict) and _text(item.get("id"))
    ]
    by_id = {str(item.get("id")): item for item in stored}
    if not derived:
        return [dict(item) for item in stored]
    route = spec_route(spec, locks)
    unions = unit_storyboard_images(spec, len(derived), locks=route)
    from end.storyboard_contract import asset_ids_from_text

    slices = _shot_slices(_board_rows(spec), len(derived))
    rows = []
    for index, unit in enumerate(derived):
        row = dict(unit)
        saved = _stored_row(stored, by_id, row["id"])
        if saved is None and index < len(stored) and not by_id:
            saved = stored[index]
        if unions is not None and index < len(unions):
            images = list(unions[index])
        else:
            listed = asset_ids_from_text(row.get("prompt") or "")
            if listed is None:
                listed = ids_from_reference_cite(row.get("prompt") or "")
            if listed is not None:
                images = cap_reference_ids(listed, row["id"], route=route)
            elif isinstance(saved, dict):
                images = list(saved.get("images") or [])
            else:
                images = []
        row["images"] = _listed_ids(images, route=route)
        if isinstance(saved, dict):
            for key in SHOT_VIDEO_FIELDS:
                if key in saved and saved.get(key) not in (None, ""):
                    row[key] = saved.get(key)
            if isinstance(saved.get("video_images"), list):
                row["video_images"] = list(saved.get("video_images") or [])
        if not _flag(row.get("action_continuous")):
            members = slices[index] if index < len(slices) else []
            if any(isinstance(member, dict) and _flag(member.get("action_continuous")) for member in members or []):
                row["action_continuous"] = True
        rows.append(row)
    return rows


def _bare_index(value):
    text = _text(value)
    match = _BARE_INDEX.fullmatch(text)
    if not match:
        return None
    number = int(match.group(1))
    if number < 1:
        return None
    return number


def normalize_entry_ids(entries, units):
    """Map ``1``..``N`` onto unit ids only when that mapping is one-to-one.

    Anything else, including ``S01``, is left for the exact-id check to reject.
    """
    rows = [unit for unit in units or [] if isinstance(unit, dict) and _text(unit.get("id"))]
    items = [item for item in entries or [] if isinstance(item, dict)]
    if not rows or len(items) != len(entries or []) or len(items) != len(rows):
        return list(entries or [])
    ids = [str(unit.get("id")) for unit in rows]
    raw = [_text(item.get("shot_id")) for item in items]
    if raw == ids:
        return items
    numbers = [_bare_index(item) for item in raw]
    if any(number is None for number in numbers):
        return items
    if numbers != list(range(1, len(ids) + 1)):
        return items
    aligned = []
    for item, unit_id in zip(items, ids):
        row = dict(item)
        row["shot_id"] = unit_id
        aligned.append(row)
    return aligned


def units_for_submit(spec, locks=None):
    """Unit records End submits. A ledger that does not match is not copied on.

    ``locks`` 一路带到 ``packed_units`` 与 ``apply_submit_params``：这一格是**提交**读的那份记录，
    身份不给就等于用默认包的条数当本路线的事实（S4 那七处暗渠的同族）。
    """
    route = spec_route(spec, locks)
    units = packed_units(spec, locks=route)
    ledger = spec.get("seam_ledger") if isinstance(spec.get("seam_ledger"), dict) else {}
    entries = ledger.get("entries") if isinstance(ledger.get("entries"), list) else []
    if not units or not entries:
        return units
    aligned = normalize_entry_ids(entries, units)
    report = check_seam_ledger({"entries": aligned}, units, route=route)
    if not report.get("ok"):
        return units
    return write_unit_fields(units, apply_submit_params(aligned, units, route=route),
                             route=route)


def _reference_ids(entry, shot, route=None):
    """Stills for reference mode. An empty unit list does not become text.

    Prompt tags and storyboard bindings are already on the packed unit.
    ``scene_images`` fills a unit that is still empty, such as an empty shot
    that named its scene still on the ledger.
    """
    bound = _bound_images(shot, route=route)
    if bound:
        return bound
    return _listed_ids((entry or {}).get("scene_images"), route=route)


def map_submit_params(entry, shot=None, *, first=False, route=None):
    """Official H3 fields for one packed unit.

    The first unit is always ``reference``. 角色一致是底线：只有分镜标明连贯动作
    （action_continuous）或一镜到底（oner）的后续单元才用 ``first_frame`` 接尾帧
    （无参考图）；对话拆分/剧情连续/同场景切换等离散镜头一律 ``reference`` 带角色
    立绘锁身份。``text`` 与 ``first_last_frame`` 从不选。D-lock 不是选择器。
    """
    entry = entry or {}
    if first or not needs_first_frame(entry, shot, first=False):
        return _reference(_reference_ids(entry, shot, route=route), route=route)
    return _first_frame()


def apply_submit_params(entries, shots, route=None):
    """Copy official fields onto each entry. Bound stills stay on bound_images.

    scene_relation is stored as a SCENE_RELATIONS token. The first packed
    unit defaults to FIRST_UNIT_SCENE_RELATION. Every later unit defaults
    to DEFAULT_SCENE_RELATION. A recognized alias or enum token is kept.
    """
    by_id = {}
    first_id = ""
    for shot in shots or []:
        if isinstance(shot, dict) and shot.get("id"):
            by_id[str(shot.get("id"))] = shot
            if not first_id:
                first_id = _text(shot.get("id"))
    applied = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        row = dict(entry)
        row["d_lock"] = _lock(row.get("d_lock"))
        row["shot_id"] = _text(row.get("shot_id"))
        if first_id:
            is_first = row["shot_id"] == first_id
        else:
            is_first = not applied
        row["scene_relation"] = normalize_scene_relation(
            row.get("scene_relation"),
            first=is_first,
        )
        shot = by_id.get(row["shot_id"]) or {}
        row["bound_images"] = _bound_images(shot, route=route)
        row["empty_use"] = _empty_use(row.get("empty_use"))
        official = map_submit_params(row, shot, first=is_first, route=route)
        row.update(official)
        applied.append(row)
    return applied


# Slots the seam machine check reads. Every packed unit keeps these names
# after a model write. Empty strings are not invented prose.
SEAM_SLOT_KEYS = (
    "shot_id",
    "prev_id",
    "d_lock",
    "reason",
    "scene_relation",
    "action_continuous",
    "plot_continuous",
    "video_mode",
    "first_frame_source",
    "images",
    "end_image",
    "start_size",
    "end_size",
    "camera_from",
    "camera_to",
    "camera_change",
    "tail_croppable",
    "crop_plan",
    "transition",
    "enter_exit",
    "empty_use",
)
_SEAM_FLAGS = ("action_continuous", "plot_continuous", "camera_change", "tail_croppable")
_SEAM_TEXT = (
    "reason",
    "crop_plan",
    "transition",
    "enter_exit",
    "camera_from",
    "camera_to",
    "empty_use",
)


def _align_seam_entries(entries, rows):
    """One model dict per packed unit. A matching id wins, else order.

    An entry that names unit 2 stays on unit 2. A single object with no id
    fills unit 1. Units the model skipped stay None so the skeleton can
    open their slots without copying another unit's prose.
    """
    items = [item for item in entries or [] if isinstance(item, dict)]
    if items and len(items) == len(rows):
        items = normalize_entry_ids(items, rows)
    by_id = {}
    for item in items:
        shot_id = _text(item.get("shot_id"))
        if shot_id and shot_id not in by_id:
            by_id[shot_id] = item
    ids = [str(unit.get("id")) for unit in rows]
    matched = [None] * len(rows)
    used = set()
    if any(unit_id in by_id for unit_id in ids):
        for index, unit_id in enumerate(ids):
            item = by_id.get(unit_id)
            if item is None:
                continue
            matched[index] = item
            used.add(id(item))
        leftovers = [item for item in items if id(item) not in used]
        for index, item in enumerate(matched):
            if item is None and leftovers:
                matched[index] = leftovers.pop(0)
        return matched
    for index in range(len(rows)):
        if index < len(items):
            matched[index] = items[index]
    return matched


def fold_seam_entries(entries, units, route=None):
    """One skeleton row per packed unit, with every required slot name.

    ``shot_id``, ``prev_id``, ``scene_relation``, and the official submit
    fields are program-owned. The first unit's ``d_lock`` is ``none``.
    A later ``d_lock`` is kept only when it is 1–4. A later unit that
    is not itself 1–2 seconds defaults to ②, and an illegal ③ on it
    is rewritten to ②. A ① or ④ on a long unit is kept. A ① row's
    ``start_size`` is locked to the previous unit's ``end_size`` when that
    end sits on the ladder. 景别 values that sit on the ladder (or a
    ladder word plus 镜头/景别) are kept; any other size is left so the
    machine check can still fail it. Reason text and other prose are not
    invented.
    """
    rows = [unit for unit in units or [] if isinstance(unit, dict) and _text(unit.get("id"))]
    if not rows:
        return apply_submit_params(
            [item for item in entries or [] if isinstance(item, dict)],
            units,
        )
    aligned = _align_seam_entries(entries, rows)
    built = []
    for index, unit in enumerate(rows):
        model = aligned[index] or {}
        row = {}
        for key in SEAM_SLOT_KEYS:
            if key in model:
                row[key] = model.get(key)
        for key, value in model.items():
            if key not in row:
                row[key] = value
        row["shot_id"] = str(unit.get("id"))
        row["prev_id"] = "" if index == 0 else str(rows[index - 1].get("id"))
        lock = _lock(row.get("d_lock"))
        if index == 0 or lock not in ("1", "2", "3", "4"):
            row["d_lock"] = "none" if index == 0 else ""
        else:
            row["d_lock"] = lock
        row["start_size"] = normalize_shot_size(row.get("start_size"))
        row["end_size"] = normalize_shot_size(row.get("end_size"))
        for flag in _SEAM_FLAGS:
            if flag not in model:
                row[flag] = False
            else:
                row[flag] = _flag(model.get(flag))
        for key in _SEAM_TEXT:
            if key not in model or model.get(key) is None:
                row[key] = ""
            elif isinstance(model.get(key), str):
                row[key] = model.get(key)
            else:
                row[key] = _text(model.get(key))
        if index > 0 and not _allows_empty_lock(unit):
            if row["d_lock"] == "3":
                row["empty_use"] = ""
            if row["d_lock"] in ("", "3"):
                row["d_lock"] = "2"
        built.append(row)
    applied = apply_submit_params(built, rows, route=route)
    for index, row in enumerate(applied):
        for key in SEAM_SLOT_KEYS:
            if key not in row:
                row[key] = [] if key == "images" else ""
        if not isinstance(row.get("images"), list):
            row["images"] = _listed_ids(row.get("images"), route=route)
        if index > 0 and _lock(row.get("d_lock")) == "1":
            prev_end = _size_class(applied[index - 1].get("end_size"))
            if prev_end:
                row["start_size"] = prev_end
    return applied


def _shot_rows(shots):
    return [shot for shot in shots or [] if isinstance(shot, dict) and _text(shot.get("id"))]


def _duration(shot):
    try:
        return float(shot.get("duration"))
    except (TypeError, ValueError):
        return None


def _allows_empty_lock(unit):
    """③ is only for a packed unit whose own duration is 1–2 seconds."""
    duration = _duration(unit)
    return duration is not None and 1 <= duration <= 2


def check_seam_ledger(ledger, units, route=None):
    """Hard gate. One row per packed unit, then the official parameter rules.

    ``units`` are the packed feed units. Storyboard shot ids do not satisfy it.

    ``route`` = 路线身份（``locks.json`` 那份）。官方提交参数里的参考图要按**这条路线**的
    交付配额收口：不给就落 ``reference_quota(None)`` —— 每次都留一条「读不到路线包」的
    WARNING，并按默认包的 8 张去判一条 20 张配额路线的单元（判据与出片走两个数）。
    """
    errors = []
    rows = _shot_rows(units)
    ledger = ledger if isinstance(ledger, dict) else {}
    raw_entries = ledger.get("entries") if isinstance(ledger.get("entries"), list) else []
    entries = [item for item in raw_entries if isinstance(item, dict)]
    if len(entries) != len(raw_entries):
        errors.append("分镜衔接里有无法读取的条目")
    entries = normalize_entry_ids(entries, rows)
    expected = "、".join(str(unit.get("id")) for unit in rows)
    if len(entries) != len(rows):
        errors.append(
            "分镜衔接有 %s 条，封装单元有 %s 个。一条封装单元必须恰好一条段缝，不能把多个单元收成更少的段。封装单元 id：%s。"
            % (len(entries), len(rows), expected or "（没有）")
        )
    by_id = {}
    for entry in entries:
        shot_id = _text(entry.get("shot_id"))
        if not shot_id:
            errors.append("有一条段缝没有封装单元 id")
            continue
        if shot_id in by_id:
            errors.append("%s 有多于一条段缝" % shot_id)
        by_id[shot_id] = entry
    if not rows:
        errors.append("没有封装单元，不能做分镜衔接")
    ordered = []
    known = {str(unit.get("id")) for unit in rows}
    for index, unit in enumerate(rows):
        shot_id = str(unit.get("id"))
        entry = by_id.get(shot_id)
        if entry is None:
            errors.append("%s 没有段缝" % shot_id)
            continue
        ordered.append((index, unit, entry))
    for shot_id in by_id:
        if shot_id not in known:
            errors.append("段缝 %s 对不上封装单元。要原样照抄这些 id：%s。" % (shot_id, expected or "（没有）"))
    locks = []
    for index, shot, entry in ordered:
        shot_id = str(shot.get("id"))
        lock = _lock(entry.get("d_lock"))
        if lock not in D_LOCKS:
            errors.append("%s 的 D 锁无效" % shot_id)
            continue
        locks.append(lock)
        if index == 0 and lock != "none":
            errors.append("第一个封装单元没有入缝，D 锁要写 none")
        if index > 0 and lock == "none":
            errors.append("%s 缺少 D 锁" % shot_id)
        if index > 0 and lock not in ("1", "2", "3", "4"):
            errors.append("%s 的相邻段缝必须恰好是 ①②③④ 之一" % shot_id)
        relation = normalize_scene_relation(
            entry.get("scene_relation"),
            first=(index == 0),
        )
        if relation not in SCENE_RELATIONS:
            errors.append(invalid_scene_relation_error(shot_id))
        writing = _text(entry.get("writing_mode"))
        if writing and writing not in WRITING_MODES:
            errors.append("%s 的写法建议无效" % shot_id)
        if writing == "视频延长强连续" and lock != "1":
            errors.append("%s 的视频延长只能配 ①" % shot_id)
        mode = _text(entry.get("video_mode"))
        if mode not in VIDEO_MODES:
            errors.append("%s 的 video_mode 只能是 first_frame 或 reference" % shot_id)
        elif mode in FRAME_MODES and list(entry.get("images") or []):
            errors.append("%s 的首帧不能再带参考图" % shot_id)
        official = map_submit_params(entry, shot, first=(index == 0), route=route)
        stored_end = _text(entry.get("end_image"))
        official_end = official["end_image"]
        # The extracted tail is stored on the finished unit. It is not the
        # designed end frame the official params leave empty.
        if _is_extracted_tail(stored_end) and not official_end:
            stored_end = ""
        stored_images = list(entry.get("images") or [])
        official_images = list(official.get("images") or [])
        if mode in VIDEO_MODES and stored_images != official_images:
            expected = "、".join(official_images) or "（空）"
            got = "、".join(stored_images) or "（空）"
            errors.append(
                "%s 的参考图应绑定本单元分镜资产栏的 %s，不能写成 %s"
                % (shot_id, expected, got)
            )
        elif mode in VIDEO_MODES and (
            mode != official["video_mode"]
            or stored_end != official_end
            or _text(entry.get("first_frame_source") or "none") != official["first_frame_source"]
        ):
            errors.append("%s 的提交参数和连续关系不一致" % shot_id)
        end_size = _size_class(entry.get("end_size"))
        start_size = _size_class(entry.get("start_size"))
        # ① reads the previous unit's end_size by aligned id, never by the
        # model's raw entry order. A missing previous entry is already reported
        # above; here it only leaves prev_end_size empty instead of crashing.
        prev_entry = by_id.get(str(rows[index - 1].get("id"))) if index > 0 else None
        prev_end_size = _size_class(prev_entry.get("end_size")) if prev_entry else ""
        if _text(entry.get("end_size")) and not end_size:
            errors.append("%s 的末镜景别不在景别阶梯上" % shot_id)
        if _text(entry.get("start_size")) and not start_size:
            errors.append("%s 的起镜景别不在景别阶梯上" % shot_id)
        camera_from = _text(entry.get("camera_from"))
        camera_to = _text(entry.get("camera_to"))
        same_camera = bool(camera_from and camera_to and camera_from == camera_to)
        same_size = bool(end_size and start_size and end_size == start_size)
        if index > 0 and same_camera and same_size:
            errors.append("%s 段缝两侧同机位同景别" % shot_id)
        if lock == "1":
            if not entry.get("action_continuous") or relation not in CONTINUE_RELATIONS:
                errors.append("%s 标了 ①，但动作、对白或一镜到底并没有接上" % shot_id)
            if not entry.get("tail_croppable") or not _text(entry.get("crop_plan")):
                errors.append("%s 的 ① 缺少可截计划" % shot_id)
            if not (prev_end_size and start_size and prev_end_size == start_size):
                errors.append("%s 的 ① 两侧景别必须同档" % shot_id)
            if not entry.get("camera_change") or same_camera:
                errors.append("%s 的 ① 必须换机位" % shot_id)
            if entry.get("redraw_still") and not (
                _text(entry.get("designed_still")) and _text(entry.get("still_prompt"))
            ):
                errors.append("%s 要重绘尾帧，但没有静帧和提示词" % shot_id)
        if lock == "2":
            blob = " ".join((
                _text(entry.get("reason")),
                _text(entry.get("crop_plan")),
                _text(entry.get("enter_exit")),
            ))
            if any(word in blob for word in FREEZE_WORDS):
                errors.append("%s 的 ② 不能写定格" % shot_id)
            if not entry.get("camera_change") or same_camera:
                errors.append("%s 的 ② 必须换机位" % shot_id)
            if _text(entry.get("end_image")) and not _is_extracted_tail(entry.get("end_image")):
                errors.append("%s 的 ② 不能带结束帧" % shot_id)
            if (
                not continues_from_previous(entry, first=(index == 0))
                and _text(entry.get("first_frame_source")) not in ("", "none")
            ):
                errors.append("%s 的 ② 不能带上一段尾巴" % shot_id)
        if lock == "3":
            if _empty_use(entry.get("empty_use")) not in EMPTY_USES:
                errors.append("%s 的空镜要标明情绪、音效桥或时空转场" % shot_id)
            duration = _duration(shot)
            if duration is None or duration < 1 or duration > 2:
                errors.append("%s 的空镜时长要在 1 到 2 秒" % shot_id)
        if lock == "4" and not _text(entry.get("transition")):
            errors.append("%s 的 ④ 要写明转场手法" % shot_id)
        if entry.get("lock_t0") and not (
            _text(entry.get("designed_still")) and _text(entry.get("still_prompt"))
        ):
            errors.append("%s 锁了 t=0，但没有对应静帧" % shot_id)
    if locks.count("3") > 3:
        errors.append("空镜一集不能超过 3 处")
    if locks.count("4") > 3:
        errors.append("技巧型转场一集不能超过 3 处")
    report = "\n".join(errors)
    return {
        "ok": not errors,
        "fatal": "",
        "exit_code": 0 if not errors else 1,
        "errors": errors,
        "warnings": [],
        "stats": {"seams": len(ordered), "locks": locks},
        "blocks": len(ordered),
        "report": report,
        "needs_human": False,
    }


def write_unit_fields(units, entries, route=None):
    """Stamp official submit fields onto packed feed units.

    Reference mode keeps the bound stills on ``images`` and ``video_images``.
    A first-frame unit keeps neither, so the call does not also send asset refs.

    ``route`` 只是把身份带到下面那格 ``_listed_ids``：台账条目里的 ``images`` 是**派生事实**，
    收几条由本路线配额说了算，不是由 import 期那个默认包常数（旧写法 ``[:H3_MAX]`` = 9）。
    """
    by_id = {}
    for entry in entries or []:
        if isinstance(entry, dict) and entry.get("shot_id"):
            by_id[str(entry.get("shot_id"))] = entry
    updated = []
    for unit in units or []:
        if not isinstance(unit, dict):
            continue
        row = dict(unit)
        kept_tail = _text(row.get("end_image"))
        entry = by_id.get(str(row.get("id") or ""))
        if entry is None:
            for key in SHOT_VIDEO_FIELDS:
                row.pop(key, None)
            if _is_extracted_tail(kept_tail):
                row["end_image"] = kept_tail
            updated.append(row)
            continue
        row["video_mode"] = entry.get("video_mode") or ""
        row["first_frame_source"] = entry.get("first_frame_source") or "none"
        row["seam_d_lock"] = entry.get("d_lock") or "none"
        row["video_images"] = list(entry.get("images") or [])
        # A first-frame call cannot also carry asset refs.
        if row["video_mode"] == "reference":
            row["images"] = list(row["video_images"])
        else:
            row["images"] = []
        if _text(entry.get("writing_mode")):
            row["writing_mode"] = _text(entry.get("writing_mode"))
        entry_end = _text(entry.get("end_image"))
        if entry_end and not _is_extracted_tail(entry_end):
            row["end_image"] = entry_end
        elif _is_extracted_tail(kept_tail):
            row["end_image"] = kept_tail
        elif _is_extracted_tail(entry_end):
            row["end_image"] = entry_end
        else:
            row.pop("end_image", None)
        if entry.get("redraw_still"):
            row["redraw_still"] = True
        else:
            row.pop("redraw_still", None)
        updated.append(row)
    return updated


def write_shot_fields(shots, entries, route=None):
    """Stamp official submit fields onto records keyed by id. Units use this too."""
    return write_unit_fields(shots, entries, route=route)


def _strip_video_rows(rows):
    cleaned = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        for key in SHOT_VIDEO_FIELDS:
            row.pop(key, None)
        cleaned.append(row)
    return cleaned


def strip_seam(spec):
    """Drop the ledger and the video fields written onto shots and packed units."""
    spec = dict(spec or {})
    spec.pop("seam_ledger", None)
    if "shots" in spec:
        spec["shots"] = _strip_video_rows(spec.get("shots"))
    if "feed_units" in spec:
        spec["feed_units"] = _strip_video_rows(spec.get("feed_units"))
    return spec


def drop_packing(spec):
    """A new storyboard invalidates packing and the unit ledger."""
    spec = strip_seam(spec)
    spec.pop("feed", None)
    spec.pop("feed_units", None)
    return spec


def render_images_for(shot):
    """Images a render shot may send. Frame calls, and retired modes, send none."""
    mode = _text((shot or {}).get("video_mode"))
    if mode in FRAME_MODES or mode in _RETIRED_FRAME_MODES:
        return []
    if mode == "reference" and isinstance((shot or {}).get("video_images"), list):
        return _bound_images({"images": shot.get("video_images")})
    return None


def designed_still_assets(spec):
    """Stills that 出图 should actually make: a redraw, or an explicit t=0 lock."""
    spec = spec or {}
    ledger = spec.get("seam_ledger") if isinstance(spec.get("seam_ledger"), dict) else {}
    known = set()
    for asset in spec.get("assets") or []:
        if isinstance(asset, dict) and asset.get("id"):
            known.add(str(asset.get("id")))
    extra = []
    for entry in ledger.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        if not (entry.get("redraw_still") or entry.get("lock_t0")):
            continue
        asset_id = _text(entry.get("designed_still"))
        prompt = _text(entry.get("still_prompt"))
        if not asset_id or not prompt or asset_id in known:
            continue
        known.add(asset_id)
        extra.append({"id": asset_id, "title": "衔接静帧", "prompt": prompt})
    return extra


def seam_blocks_render(spec, shots=None, locks=None):
    """Locked storyboards cannot 出图 or 出片 until a unit-level ledger passes.

    Packing may already exist. A shot-level ledger, or a ledger shorter than
    the packed units, does not open stills or video.

    ``locks``：这道门自己也要带身份——它拿 ``packed_units`` 的条数当判据，无身份时那份读数是
    默认包口径（实测少一张），门就会对着**根本没打算交付**的那几条报越界。
    """
    spec = spec or {}
    if spec.get("storyboard_contract") != CONTRACT:
        return ""
    if not _text(spec.get("storyboard")):
        return ""
    units = packed_units(spec, locks=locks)
    if not units:
        return "分镜已锁定，还没有提示词封装，不能出图或出片。"
    ledger = spec.get("seam_ledger") if isinstance(spec.get("seam_ledger"), dict) else {}
    if not ledger.get("entries"):
        return "提示词封装已锁定，还没有分镜衔接，不能出图或出片。"
    # 身份必须一路传到判据：units 用 locks 算了，check_seam_ledger 里的 map_submit_params
    # 也要按同一路线算 official_images/配额，否则无身份落默认包（8张/30s），对着本路线
    # 真实挂的参考图报"应绑定…不能写成…"，出图被稳定误拦（实测 f47b62877cc2）。
    report = check_seam_ledger(ledger, units, route=locks)
    if not report.get("ok"):
        detail = str(report.get("report") or "").strip()
        if detail:
            return "分镜衔接还没通过，不能出图或出片。\n%s" % detail
        return "分镜衔接还没通过，不能出图或出片。"
    rows = shots if shots is not None else units
    missing = []
    for shot in rows or []:
        if not isinstance(shot, dict) or not shot.get("id"):
            continue
        if _text(shot.get("video_mode")) not in VIDEO_MODES:
            missing.append(str(shot.get("id")))
    if missing:
        return "这些封装单元还没有 video_mode：%s。不能出图或出片。" % "、".join(missing)
    return ""


# ---------------------------------------------------------------- 提示词契约登记（素材交付配额）
# 正文留在 report_reference_overflow；闭环测试在 tests/test_hint_contracts_packing.py。
register(HintContract(
    "seam.quota.reference_overflow", "end/seam_ledger.py:report_reference_overflow",
    promises=("摘掉", "换一条交付配额更高的路线"),
    note="参考素材超交付配额 owner=storyboard、code=EXT-MAT-0x（不占 GATE_CODES）；被拒的留在镜头数据里不丢。",
))
