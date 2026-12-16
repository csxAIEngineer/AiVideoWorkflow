"""Project locks live in locks.json. The model does not choose them and cannot rewrite them."""

import json
import logging
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

ASPECTS = ("16:9", "9:16", "21:9")
RENDER_COMMANDS = ("出图出片", "生成图片", "跑图", "出片", "出图")
_BLOCKED = ("不出图", "不要出图", "别出图", "先不出图", "不出片", "不要出片", "别出片")

STYLE_RECOMMEND = "按你的推荐走"

# ------------------------------------------------------------------ 路线包事实（WS1 判据迁移）
#
# 单段上限的真源已经不是本文件写死的数字：``config/route_packs.json``（唯一读者
# ``pack_resolver``）里每条包写 ``limits.unit_seconds = [min, max]``，旧锁值由 ``alias_of``
# 落到包；一包两档的路线另有 ``limits.duration_variants`` 按锁值收窄（seedance-prompts 的
# ``2.0`` = 15 秒，而它的 ``unit_seconds`` 并集上界是 30）。下面的字面表因此只剩两个身份：
#
#   1. **读不到包表时的显式 fallback** —— ``_load_route_table()`` 失败会 ``log.warning``
#      一次（``_warn_pack_table_once``），不是静默降级；
#   2. ``tests/test_route_packs.py::segment_limit_keys`` 按字面正则读的「旧锁值族」白名单
#      （那个正则就钉在这一行上，键集必须还是这五个）。
#
# 为什么是 fallback 而不是抛：``config/route_packs.json`` 目前仍是 git 未跟踪文件，而
# ``clip_limit`` / ``pack_limit`` 走在 ``AI/skills/registry.py:616``（``from locks import
# pack_limit``）、``Agents/workers/*``、``end/stages/feed_format.py`` 这些纯函数路径上；
# 抛 = 没带这份 config 的环境连"这一刀多少秒"都答不出来。降级必须留痕，故只 warn 一次。
SEGMENT_LIMITS = {"2.5": 30, "2.0": 15, "h3": 30, "wan3": 30, "wan": 30}
# Video is Wan 3.0 (max 30s). The stored lock "h3" still uses this path;
# MiniMax H3 remains the stills backend. Seedance 2.0 stays 15s.
DEFAULT_CLIP_LIMIT = 30
DEFAULT_PACK_LIMIT = 30

# 下面两个也是 fallback 常数，同名职责：包表可读时由包覆盖（见 _apply_route_table）。
REF_IMAGE_LIMIT = 9                  # 厂商参考图天花板（wan3-30 limits.ref.image）
REFERENCE_VIDEO_TOTAL_LIMIT = 15     # 当前路线参考视频总时长上限（wan3.0-video 官方 15s）

# 生成态表（import 期由 _apply_route_table 填充；空表 = 包表读不到，一律走上面的常数）。
# {旧锁值: (单段上限秒, pack_id, 是否 duration_variants 收窄档)}
_SEGMENT_BY_LOCK = {}
# {pack id: (单段上限秒, pack_id, False)} —— P3 起 pack id 与旧锁值平级：
# ``locks.model`` / ``locks.route.pack`` 直接写 ``happywan-45`` 也问得出数（旧行为是
# 只有 alias_of 里登记过的那五个锁值有数，pack id 一律回默认格 30 —— 于是能力卡写 45、
# 指令行写 30，与刚修掉的「2.0 档提示词说 30 而 DP 按 15 分组」是同一个 bug 的新实例）。
_SEGMENT_BY_PACK = {}
_ROUTE_PACKS = {}            # {pack_id: RuntimePack}（继承已合并）
# {pack_id: label 字典}（``label.short`` / ``label.zh`` / ``label.desc``）。出镜锁说明读它：
# **只取本包自己声明的那一格**，不沿 inherits 链合并——base 的 label 是「通用底座（不可选）」，
# 继承过来会把一条不能选的路线念成当前路线的名字。没声明 → 调用方落包 id，仍不是厂商名。
_ROUTE_LABELS = {}
_ROUTE_DEFAULT_PACK = ""     # 空锁值命中的包 = 现行默认路线
_ROUTE_TABLE_OK = False      # 包表可读？
_PACK_TABLE_WARNED = False

# caps.shell 是包里的产出壳枚举（SHELLS = wan7|h3_en4|seedance7|none）；这里只做粗归类，
# 让 end/ 那三面不再出现模型名字面量（判据普查扫 AI/ Agents/ end/，根级不在扫描面）。
_SHELL_FAMILY = {"wan7": "wan", "h3_en4": "minimax", "seedance7": "seedance", "none": ""}
# 族名的对外常量：消费方比这几个符号，别在自己文件里写字面模型名（普查面 AI/ Agents/ end/）。
ROUTE_FAMILY_WAN = "wan"
ROUTE_FAMILY_MINIMAX = "minimax"
ROUTE_FAMILY_SEEDANCE = "seedance"
# 包表读不到时的出厂衔接档 = 出厂 wan3 路线（与 end/render/prompts.py 的旧默认一致）。
_CONTINUITY_FALLBACK = {"extend": "tail_hint", "reference_video": True, "first_frame": True}


def _warn_pack_table_once(reason):
    """包表读不到 = 必须留痕的显式降级，一次就够（import 期与每次调用都刷同一条没有意义）。"""
    global _PACK_TABLE_WARNED
    if _PACK_TABLE_WARNED:
        return
    _PACK_TABLE_WARNED = True
    log.warning(
        "路线包表读不到（%s）：pack 判据退回 locks.py 的字面 fallback —— SEGMENT_LIMITS=%s、"
        "默认单段上限 %s 秒、参考图天花板 %s 张、参考视频总时长 %s 秒。这是显式降级（只报一次），"
        "不是静默：装 config/route_packs.json 的那台机器请查文件是否缺失或损坏。",
        reason, SEGMENT_LIMITS, DEFAULT_CLIP_LIMIT, REF_IMAGE_LIMIT, REFERENCE_VIDEO_TOTAL_LIMIT,
    )


def _pack_resolver():
    """取解析器模块（根级 import 面，先例：``end/locks.py`` 的 ``import locks``）。"""
    try:
        import pack_resolver
    except Exception as error:                                          # noqa: BLE001
        _warn_pack_table_once("import pack_resolver 失败：%s" % (error,))
        return None
    return pack_resolver


def _positive_number(value):
    """limits 表里的正数（bool 不算）→ 整数化；不是正数返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return int(value) if float(value).is_integer() else value


def _pack_unit_seconds(runtime, facts, lock_value=""):
    """某包在某个旧锁值下的单段上限 = ``duration_variants[锁值]`` 优先，否则 ``unit_seconds[1]``。

    返回 ``(秒, 是否收窄档)``；``秒`` 为 None 表示这条包没写可用上限。收窄档必须带出来：
    包的 ``unit_seconds`` 是一包两档的**并集上界**，直接拿它判段缝会把 2.0 档 30 秒项目
    从「要拆两段」读成「不用缝」。
    """
    limits = getattr(runtime, "limits", None) or {}
    variants = limits.get("duration_variants")
    if isinstance(variants, dict) and lock_value:
        narrowed = _positive_number(variants.get(lock_value))
        if narrowed is not None:
            return narrowed, True
    return _positive_number((facts or {}).get("unit_max")), False


def _load_route_table():
    """路线包 → ``{segments, default, packs, aliases}``；任何一步失败返回 None（→ 字面 fallback）。"""
    resolver = _pack_resolver()
    if resolver is None:
        return None
    try:
        index = resolver.pack_index()
        aliases = resolver.alias_map()
        packs = {pack_id: resolver.resolve_pack(pack_id) for pack_id in index}
        facts = {pack_id: resolver.derive_pack_facts(pack_id) for pack_id in index}
    except Exception as error:                                          # noqa: BLE001
        _warn_pack_table_once("%s: %s" % (type(error).__name__, error))
        return None
    if not packs:
        _warn_pack_table_once("packs 表为空")
        return None
    segments = {}
    for lock_value, pack_id in aliases.items():
        if not lock_value:
            # "" 是「还没选模型」的空槽，不是一条路线：segment_limit("") 今天返回 0，
            # 把它登记成一条锁值会让 60 秒的未选项目凭空弹段缝（prepare_locks 的补锁在 :380）。
            continue
        if pack_id not in packs:
            continue
        seconds, narrowed = _pack_unit_seconds(packs[pack_id], facts.get(pack_id), lock_value)
        if seconds is not None:
            segments[lock_value] = (seconds, pack_id, narrowed)
    default = None
    default_id = str(aliases.get("") or "")
    if default_id in packs:
        seconds, _narrowed = _pack_unit_seconds(packs[default_id], facts.get(default_id))
        if seconds is not None:
            default = (seconds, default_id)
    # pack id 一格一格的数：与 alias 表同源，只是键是包身份而不是旧锁值。
    by_pack = {}
    for pack_id in packs:
        seconds, _narrowed = _pack_unit_seconds(packs[pack_id], facts.get(pack_id))
        if seconds is not None:
            by_pack[pack_id] = (seconds, pack_id, False)
    # 声明原样（未合并继承）的那一份才有 label；resolve_pack 的 RuntimePack 不带这个字段。
    labels = {}
    for pack_id, pack in index.items():
        label = pack.get("label") if isinstance(pack, dict) else None
        labels[pack_id] = dict(label) if isinstance(label, dict) else {}
    return {"segments": segments, "default": default, "packs": packs,
            "aliases": dict(aliases), "by_pack": by_pack, "labels": labels}


def _apply_route_table():
    """把模块级判据换成包生成的值；读不到包表就原样保留今天的常数（已告警）。"""
    global _SEGMENT_BY_LOCK, _SEGMENT_BY_PACK, _ROUTE_PACKS, _ROUTE_DEFAULT_PACK
    global _ROUTE_LABELS
    global _ROUTE_TABLE_OK
    global SEGMENT_LIMITS, DEFAULT_CLIP_LIMIT, DEFAULT_PACK_LIMIT
    global REF_IMAGE_LIMIT, REFERENCE_VIDEO_TOTAL_LIMIT
    table = _load_route_table()
    if table is None:
        return False
    _SEGMENT_BY_LOCK = dict(table["segments"])
    _SEGMENT_BY_PACK = dict(table["by_pack"])
    _ROUTE_PACKS = dict(table["packs"])
    _ROUTE_LABELS = dict(table.get("labels") or {})
    _ROUTE_TABLE_OK = True
    # 键集必须仍是 alias_of 登记过的那几个旧锁值（"" 除外，见 _load_route_table 的注释）。
    SEGMENT_LIMITS = {value: entry[0] for value, entry in _SEGMENT_BY_LOCK.items()}
    if table["default"]:
        DEFAULT_CLIP_LIMIT = DEFAULT_PACK_LIMIT = table["default"][0]
        _ROUTE_DEFAULT_PACK = table["default"][1]
    else:
        _warn_pack_table_once("alias_of 没写空锁值，默认单段上限退回 %s 秒" % DEFAULT_CLIP_LIMIT)
    ceiling = ref_image_limit()
    if ceiling:
        REF_IMAGE_LIMIT = ceiling
    total = reference_video_total_limit()
    if total:
        REFERENCE_VIDEO_TOTAL_LIMIT = total
    return True


def route_pack_id(model=None, locks=None):
    """旧锁值 / pack id → pack id；空锁值与未登记值返回 ""。

    "" 返回 "" 是有意的：那是「还没选模型」的空槽（prepare_locks 会在入口处补成 legacy
    标签），不是一条路线，所以它既不参与段缝判定，也不该被翻译成某条包的数字。

    身份走 ``_route_identity`` —— ``locks.route.pack`` 优先于 ``locks.model``。此前这里只读
    ``locks["model"]``，于是「model 还是旧标签 h3、route.pack 已选 happywan-45」的项目
    在 pack 侧拿到 45、在这里却被认成 wan3-30：同一份 locks 两种答案。
    """
    key = _route_identity(model=model, locks=locks)
    if not key:
        return ""
    entry = _SEGMENT_BY_LOCK.get(key)
    if entry:
        return entry[1]
    return key if key in _ROUTE_PACKS else ""


def route_pack(pack_id=None):
    """pack_id → RuntimePack（合并态）。缺省取现行默认包；读不到返回 None。"""
    pid = str(pack_id or _ROUTE_DEFAULT_PACK or "").strip().lower()
    return _ROUTE_PACKS.get(pid) if pid else None


def route_limits(pack_id=None):
    pack = route_pack(pack_id)
    return dict(getattr(pack, "limits", None) or {})


def route_caps(pack_id=None):
    pack = route_pack(pack_id)
    return dict(getattr(pack, "caps", None) or {})


def route_protocol(pack_id=None):
    pack = route_pack(pack_id)
    return dict(getattr(pack, "protocol", None) or {})


def route_packing(pack_id=None):
    """该包的切分裁决偏好（``packing.*``：prefer/decider/fallback/max_repair/escalate_to）。

    这是下一轮（划分裁决）的入口：base 的继承已经合并，包没写的键就是缺省（不猜数字）。
    包表读不到 → ``{}``：调用方自己决定是报错还是走旧算法，别在这里静默兜底。
    """
    pack = route_pack(pack_id)
    return dict(getattr(pack, "packing", None) or {})


def route_facts(pack_id=None, total_seconds=None):
    """``pack_resolver.derive_pack_facts`` 的薄壳：单段上下界 / pack_target / seam_gate /
    min_units / tail_seconds。``pack_id`` 不给就用现行默认包。

    读不到包表或这条包不存在 → ``{}``（划分裁决拿不到事实就该拒绝裁决，而不是拿常数硬切）。
    """
    resolver = _pack_resolver()
    pid = str(pack_id or _ROUTE_DEFAULT_PACK or "").strip().lower()
    if resolver is None or not pid or pid not in _ROUTE_PACKS:
        return {}
    try:
        return dict(resolver.derive_pack_facts(pid, total_seconds))
    except Exception:                                                   # noqa: BLE001
        return {}


def route_label(pack_id=None):
    """包的人读名：``label.short`` → ``label.zh`` → 包 id 本身。认不出包 → ``""``。

    **不**沿 ``inherits`` 链合并（见 ``_ROUTE_LABELS`` 的注释）：base 那一格写的是
    「通用底座（不可选）」，继承过来就把一条不可选的底座念成了当前路线的名字。
    也**不**回落默认包：``pack_id`` 空 = 还没选路线，替用户猜一条正是 §14 要消灭的行为。
    """
    pid = str(pack_id or "").strip().lower()
    if not pid or pid not in _ROUTE_LABELS:
        return ""
    label = _ROUTE_LABELS.get(pid) or {}
    for key in ("short", "zh"):
        text = str(label.get(key) or "").strip()
        if text:
            return text
    return pid


def _seconds_text(value):
    """秒数写进中文的形状：整数去掉 ``.0``（``2.0`` 档收窄后是 15，不是 15.0）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return str(int(number)) if number.is_integer() else ("%g" % number)


def route_lock_line(locks=None):
    """**给人看的**出镜锁说明（F3 的落点）：包 label + 单段上限 + 本片要几段。

    取代旧的 legacy 标签翻译（``model in ("", "h3") → "出镜：MiniMax H3"``）。为什么宁可写
    「未选定」也不许回落成任何厂商名：这条线是**每一阶段简报都带**的，模型会把它当路线事实
    复述——实测 happywan-45 项目的 ``_内部_/路线.md`` 写着「严格沿用已锁定的只读参数
    （…MiniMax H3模型…45秒时长、单段…）」。锁已经翻成包了，说明还在喊旧厂商名 = 标签泄漏。

    数据源全部是包投影（没有一处写死的数字）：
      * 身份 ``route_pack_id(locks=locks)``（``locks.route.pack`` 优先于旧锁值）；
      * 名字 ``route_label(pack_id)``（``config/route_packs.json`` 的 ``label.short``）；
      * 单段上限 ``_unit_entry(locks)`` —— 与 ``clip_limit`` / ``seam_needed`` 同一个入口，
        所以 ``limits.duration_variants`` 收窄档（``2.0`` = 15 秒）不会被包的并集上界（30）冒充；
      * 段数 = ``ceil(总时长 / 单段上限)``，与 ``derive_pack_facts.min_units`` 同值
        （非收窄档 ``unit_max`` 就是这个上限），又与 ``seam_needed`` 的本地除法同源。

    内部路由用的键不在这儿：那是 ``stage_runner.mount_header`` 的「模型：%s」一行，
    读者是 ``AI/skills/registry.parse_route``；本函数这一行读者是模型与人。
    """
    locks = locks if isinstance(locks, dict) else {}
    pack_id = str(route_pack_id(locks=locks) or "").strip()
    name = route_label(pack_id)
    if not pack_id or not name:
        return "出镜路线：未选定"
    entry = _unit_entry(locks=locks)
    cap = entry[0] if entry else 0
    if not cap:
        return "出镜路线：%s" % name
    try:
        total = float(locks.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        total = 0.0
    if total <= 0:
        return "出镜路线：%s（单段最长 %s 秒）" % (name, _seconds_text(cap))
    units = int(-(-total // float(cap)))
    return "出镜路线：%s（单段最长 %s 秒；本片 %s 秒 → %s 段）" % (
        name, _seconds_text(cap), _seconds_text(total), units)


def route_header_line(locks=None):
    """简报头部的**机器可读**路线轴：`路线：<pack_id>`；认不出包 → 空串（不写这一行）。

    为什么必须有这一行（实测过的暗渠）：`AI/skills/registry.parse_route()` 过去只能从
    「模型：」那行**反推**包，而 `happywan-45` 没有 `alias_of`，它的锁是
    `model="h3"`（legacy 兜底）+ `route.pack="happywan-45"` —— 于是反推得到 `wan3-30`。
    结果是同一条提示词里两套路线事实：判据/四道门/能力卡按 45，而 skill 正文槽位按 30，
    连机检口径 C1 自己都被渲染成「段时长 ≤ 30s」。装配与判据必须取同一个身份，
    所以身份要**显式传**，不能从一个人读的标签反推。

    这一行给人看的是 `lock_brief` 的「出镜路线：HappyWan 45秒…」，给机器读的是这里。
    """
    pack_id = str(route_pack_id(locks=locks) or "").strip()
    return "路线：%s" % pack_id if pack_id else ""


def seam_lock_line(locks=None):
    """段缝那一格的措辞：已经选了就报所选，没选就说**这一路线要不要**（别一律写「单段」）。

    旧措辞无条件写「段缝：单段」，于是 90 秒的 wan3-30 项目同一份锁说明里，出镜锁说
    「本片 90 秒 → 3 段」、段缝却说「单段」——模型读到的是一句自相矛盾的锁。判据不新造：
    走 ``seam_needed``（它已经按 ``derive_pack_facts.seam_gate`` 派生，收窄档另有本地除法）。
    """
    locks = locks if isinstance(locks, dict) else {}
    chosen = "、".join(str(item) for item in (locks.get("seams") or []) if str(item or "").strip())
    if chosen:
        return "段缝：%s" % chosen
    if locks.get("duration_seconds") and seam_needed(locks):
        return "段缝：本片要分段，段缝还没选（段数见「出镜路线」那一行）"
    return "段缝：单段"


def route_shell(pack_id=None):
    """``caps.shell``（产出壳枚举）。没登记 = ""。"""
    return str(route_caps(pack_id).get("shell") or "").strip().lower()


def route_family(pack_id=None):
    """``caps.shell`` → "wan" | "minimax" | "seedance" | ""。

    模型名的字面量只留在这里（根级，不在判据普查的 AI/ Agents/ end/ 三面），end/ 只问结果。
    """
    return _SHELL_FAMILY.get(route_shell(pack_id), "")


def route_pack_hits(platform=None, model=None):
    """提交路由的 (platform, model token) → 命中的 pack id 有序组（数据对数据，不比片段）。

    一条路由可能同时命中两条包（platform 指一条、model 指另一条），能力位要取交集：
    这正是「omniref 是本地 MiniMax 平台，无论模型 token 写什么都不支持延长」的数据化版本。
    """
    want_platform = str(platform or "").strip().lower()
    want_model = str(model or "").strip().lower()
    if not want_platform and not want_model:
        return ()
    hits = []
    for pack_id in sorted(_ROUTE_PACKS):
        protocol = route_protocol(pack_id)
        token = str(protocol.get("model") or "").strip().lower()
        host = str(protocol.get("platform") or "").strip().lower()
        if (want_model and token and token == want_model) or (want_platform and host and host == want_platform):
            hits.append(pack_id)
    return tuple(hits)


def route_model_family(model=None):
    """路由里的模型 token → 路线族（"wan"/"minimax"/"seedance"）；认不出 = ""。"""
    key = str(model or "").strip().lower()
    if not key:
        return ""
    for pack_id in sorted(_ROUTE_PACKS):
        token = str(route_protocol(pack_id).get("model") or "").strip().lower()
        if token == key:
            return route_family(pack_id)
    return ""


def route_continuity(pack_id=None):
    """``caps.continuity`` 原样（``extend`` 是三态串）。包表读不到 → 出厂 wan3 档。"""
    raw = route_caps(pack_id).get("continuity")
    if not isinstance(raw, dict) or not raw:
        return dict(_CONTINUITY_FALLBACK)
    return dict(raw)


def ref_image_limit(pack_id=None):
    """该路线的**厂商**参考图天花板 ``limits.ref.image``（张）。

    这不是现网有效值——有效值走 ``end/render/prompts.effective_ref_image_cap()``（素材链路
    还压在 8 张）。包表读不到 → ``REF_IMAGE_LIMIT`` 常数；表可读而这条包没写这个键 → 0
    （调用方按「没登记就报错」处理，不再悄悄用 9）。
    """
    limits = route_limits(pack_id)
    if not _ROUTE_TABLE_OK:
        return int(REF_IMAGE_LIMIT)
    if not limits:
        return 0
    ref = limits.get("ref")
    value = _positive_number(ref.get("image")) if isinstance(ref, dict) else None
    return int(value) if value else 0


def reference_video_total_limit(pack_id=None):
    """当前路线的**参考视频总时长上限**（秒）= ``limits.ref.video_total_s``。

    wan3-30 没登记这个键（它的 15 秒来自 wan3.0-video 官方文档，不在包里）→ 返回常数 15；
    happywan-45 登记了 45。包表读不到 → 同样回常数 15。
    """
    if not _ROUTE_TABLE_OK:
        return int(REFERENCE_VIDEO_TOTAL_LIMIT)
    limits = route_limits(pack_id)
    if not limits:
        return int(REFERENCE_VIDEO_TOTAL_LIMIT)
    ref = limits.get("ref")
    value = _positive_number(ref.get("video_total_s")) if isinstance(ref, dict) else None
    return int(value) if value else int(REFERENCE_VIDEO_TOTAL_LIMIT)


def _pack_seam_gate(pack_id, total_seconds):
    """``derive_pack_facts`` 的 seam_gate；读不到 / unknown → ""（调用方回落本地算式）。"""
    resolver = _pack_resolver()
    if resolver is None or not pack_id:
        return ""
    try:
        gate = str(resolver.derive_pack_facts(pack_id, total_seconds).get("seam_gate") or "")
    except Exception:                                                   # noqa: BLE001
        return ""
    return "" if gate in ("", "unknown") else gate


def _segment_entry(key):
    """生效的单段上限条目 ``(秒, pack_id, 收窄档)``；未登记返回 None。

    查表序（P3 起 pack id 是一等身份，与旧锁值平级）：
      1. ``_SEGMENT_BY_PACK`` —— 键就是 pack id（``happywan-45`` / ``minih3-15``）→ 按包；
      2. ``_SEGMENT_BY_LOCK`` —— ``alias_of`` 把旧锁值翻到包上（含 ``duration_variants`` 收窄档）；
      3. ``SEGMENT_LIMITS`` —— 包表读不到时的字面 fallback。
    """
    entry = _SEGMENT_BY_PACK.get(key)
    if entry:
        return entry
    entry = _SEGMENT_BY_LOCK.get(key)
    if entry:
        return entry
    limit = SEGMENT_LIMITS.get(key)
    return (limit, "", False) if limit else None


# 路线包 → 本文件判据（上面所有读函数就位之后才求值）。读不到包表 = 保留字面 fallback + 一次告警。
_ROUTE_TABLE_OK = _apply_route_table()


TRACK_OPTIONS = ("① 国内剧", "② 海外剧", "③ 解说叙事", "④ 其他")
SOURCE_OPTIONS = ("① 原创", "② 改编", "③ 对标爆款", "④ 热点速成")
NARRATION_OPTIONS = ("历史人物志", "历史事件战役", "科普知识解说")
REFERENCE_OPTIONS = ("① 全能参考", "② 首尾帧")
DELIVERY_OPTIONS = ("① 只要离线看板", "② 只要 markdown", "③ 两者都要")
SEAM_OPTIONS = ("① 末帧定格承接", "② 换机位硬切", "③ 空镜过渡", "④ 技巧型转场")
COMBAT_OPTIONS = ("R1 写实克制", "R2 商业高燃", "R3 玄幻大招")
LANDED_OPTIONS = ("① 原创", "③ 对标爆款")

_TRACK_VALUE = {"① 国内剧": "1", "② 海外剧": "2", "③ 解说叙事": "3", "④ 其他": "4"}
_SOURCE_VALUE = {"① 原创": "1", "② 改编": "2", "③ 对标爆款": "3", "④ 热点速成": "4"}
_MODEL_VALUE = {"Seedance 2.5": "2.5", "Seedance 2.0": "2.0", "MiniMax H3": "h3"}
_DELIVERY_VALUE = {"① 只要离线看板": "1", "② 只要 markdown": "2", "③ 两者都要": "3"}
_COMBAT_VALUE = {"R1 写实克制": "R1", "R2 商业高燃": "R2", "R3 玄幻大招": "R3"}
_LANDED_VALUE = {"① 原创": "1", "③ 对标爆款": "3"}

_LOCK_KEYS = (
    "track",
    "narration_kind",
    "source",
    "source_was",
    "source_landed",
    "model",
    "reference_mode",
    "aspect",
    "delivery",
    "duration_seconds",
    "seams",
    "style",
    "style_look",
    "style_source",
    "style_choice",
    "combat",
    "material_mode",
    "intel_confirmed",
    "scene_lock_mode",
    "hook_required",
    # P3：路线包槽。`end/server.py` 选路线时写 `lk["route"] = {"pack": ...}`，而这个元组才是
    # `write_locks` 的白名单——此前没有 "route"，所以选中的路线**落一次盘就被洗掉**，
    # 于是 happywan-45 只在内存里活着、重进项目又变回默认路线。加进来才算真存住。
    "route",
)

# AL-3: the A3 参考场景锁定模式 is one program-owned slot. "" means unselected;
# skeleton/restore/stage_instruction/checker all resolve through this slot.
SCENE_LOCK_MODES = ("A", "B")
SCENE_LOCK_PHRASES = {"A": "仅允许摄影机移动", "B": "允许按子区域切换机位"}
SCENE_LOCK_SENTENCES = {"A": "仅允许摄影机移动。", "B": "允许按子区域切换机位与视角。"}


def normalize_scene_lock_mode(value):
    """Only A/B are valid. Anything else (including None) is the unselected slot."""
    text = str(value or "").strip().upper()
    return text if text in SCENE_LOCK_MODES else ""


def infer_scene_lock_mode(text):
    """Rule fallback for old locks.json without the slot. Never contradicts a choice.

    One canonical lock phrase wins; otherwise a lone 模式A/模式B marker decides.
    Ambiguous text (both modes, or neither) stays unselected.
    """
    body = str(text or "")
    present = [mode for mode, phrase in SCENE_LOCK_PHRASES.items() if phrase in body]
    if len(present) == 1:
        return present[0]
    if not present:
        has_a = bool(re.search(r"模式\s*A", body))
        has_b = bool(re.search(r"模式\s*B", body))
        if has_a and not has_b:
            return "A"
        if has_b and not has_a:
            return "B"
    return ""


def resolve_scene_lock_mode(locks, text=""):
    """The single source of truth: the structured slot first, rule inference second."""
    mode = normalize_scene_lock_mode((locks or {}).get("scene_lock_mode"))
    return mode or infer_scene_lock_mode(text)


def locked_aspect(text):
    match = re.search(r"(?:画幅|aspect_ratio)\s*[:：=]\s*(21:9|16:9|9:16)", str(text or ""))
    if not match:
        return ""
    return match.group(1)


def locks_ready(text):
    """Legacy brief scan. New projects use locks.json and do not infer these fields."""
    raw = str(text or "")
    style = re.search(r"画风\s*[:：]\s*(\S+)", raw)
    combat = re.search(r"动作强度\s*[:：]\s*(R[1-3])", raw, re.I)
    model = re.search(r"模型\s*[:：]\s*(Seedance 2\.5|Seedance 2\.0|MiniMax H3)", raw)
    seam = re.search(r"段缝\s*[:：]\s*(?:[①②③④]|单段)", raw)
    # 交付形态锁已废止（f680b3d）：不再作为 ready 的必要条件。
    return bool(
        re.search(r"赛道\s*[:：]\s*[1-4]", raw)
        and re.search(r"素材来源\s*[:：]\s*[1-4]", raw)
        and locked_aspect(raw)
        and style
        and combat
        and model
        and seam
    )


def wants_render(text):
    body = "".join(str(text or "").split())
    if not body or any(token in body for token in _BLOCKED):
        return False
    return any(token in body for token in RENDER_COMMANDS)


def blank_locks():
    return {
        "track": "",
        "narration_kind": "",
        "source": "",
        "source_was": "",
        "source_landed": "",
        "model": "",
        "reference_mode": "",
        "aspect": "",
        "delivery": "",
        "duration_seconds": None,
        "seams": None,
        "style": "",
        "style_look": "",
        "style_source": "",
        "style_choice": "",
        "combat": "",
        "material_mode": "M1",
        "intel_confirmed": False,
        "scene_lock_mode": "",
        # 前10秒心理钩子（opening-hook-10s 能力）：用户创建时可选，默认关。
        # 广告/短剧建议开；风景/宣传片可不勾。
        "hook_required": False,
    }


def copy_locks(locks):
    copied = blank_locks()
    source = locks or {}
    for key in _LOCK_KEYS:
        if key in source:
            copied[key] = source[key]
    if isinstance(copied["seams"], list):
        copied["seams"] = list(copied["seams"])
    return copied


def locks_path(folder):
    return Path(folder) / "locks.json"


def _quarantine_corrupt_locks(path, error):
    """Preserve a corrupt locks.json for recovery; never silently reset user locks."""
    try:
        target = path.with_name(path.name + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S"))
        path.replace(target)
        log.error(
            "locks.json 损坏（%s），已隔离到 %s。本次按空锁继续，用户已确认的锁定项需要重新选择；"
            "原文件保留可供恢复。",
            error,
            target,
        )
    except OSError as rename_error:
        log.error(
            "locks.json 损坏（%s）且隔离失败（%s）。本次按空锁继续，用户已确认的锁定项需要重新选择。",
            error,
            rename_error,
        )
    return blank_locks()


def read_locks(folder):
    path = locks_path(folder)
    if not path.is_file():
        return blank_locks()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return _quarantine_corrupt_locks(path, error)
    if not isinstance(data, dict):
        return _quarantine_corrupt_locks(path, ValueError("locks.json 不是 JSON 对象"))
    return copy_locks(data)


def write_locks(folder, locks):
    """Persist locks chosen by the user. Callers must not pass model output here.

    Atomic tmp+rename: a crash mid-write must not truncate the user's locks.
    """
    path = locks_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = copy_locks(locks)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return read_locks(folder)


def absorb_model_output(folder, _payload):
    """A model payload never replaces locks.json."""
    return read_locks(folder)


def _route_identity(model=None, locks=None):
    """(model, locks) → 路线身份串（小写去空格）：pack 身份优先于旧锁值标签。

    顺序 = ``locks.route.pack`` → ``locks.route`` → ``locks.pack`` → ``locks.model`` → ``model``
    参数，与 ``pack_resolver._lock_value`` 同一口径（`route` 写成裸字符串也算身份）。两个来源
    都没有 → ``""`` = 还没选模型的空槽，**不替调用方编一条路线**。
    """
    if isinstance(locks, dict):
        route = locks.get("route")
        if isinstance(route, dict):
            if route.get("pack"):
                return str(route["pack"]).strip().lower()
        elif route:
            return str(route).strip().lower()
        if locks.get("pack"):
            return str(locks["pack"]).strip().lower()
        if locks.get("model"):
            # locks 里有 model 键就用它；没有才轮到显式的 model 参数（调用方没选路线时的兜底）。
            return str(locks["model"]).strip().lower()
    return str(model or "").strip().lower()


def _unit_entry(model=None, locks=None):
    """路线身份 → 生效的单段上限条目 ``(秒, pack_id, 是否 duration_variants 收窄档)``；认不出 → None。

    pack id 与旧锁值**平级**（P3）：先查 ``pack_index()`` 生成的包表，命中即按包；否则走
    ``pack_for_locks`` 那条 ``alias_of`` 翻译；都不中才由调用方落 fallback（本函数不兜）。

    ``locks`` 同时给了 route.pack 与旧锁值时，同包内的 ``duration_variants`` 收窄档压过包的
    并集上界：``{"route": {"pack": "seedance-prompts"}, "model": "2.0"}`` 生效值是 15 而不是
    ``unit_seconds`` 的 30。跨包不收窄（route.pack 指 happywan-45 而 model 还留着 h3 = 30，
    以路线身份那条包为准），否则一条自相矛盾的锁就能把 45 秒路线压回 30。
    """
    primary = _route_identity(model, locks)
    entry = _segment_entry(primary) if primary else None
    if not isinstance(locks, dict):
        return entry
    lock_key = str(locks.get("model") or "").strip().lower()
    if not lock_key or lock_key == primary:
        return entry
    lock_entry = _segment_entry(lock_key)
    if lock_entry is None:
        return entry
    if entry is None:
        return lock_entry
    if lock_entry[2] and lock_entry[1] and lock_entry[1] == entry[1]:
        return lock_entry
    return entry


def segment_limit(model):
    """该路线的单段上限（秒）：pack id 与旧锁值都认。空 / 未登记 → 0（"没有上限可除"，seam_needed 据此不弹缝）。

    数字来自路线包：pack id 直接按包（``pack_index()`` 命中），旧锁值由 ``alias_of`` 落到包；
    包内写了 ``limits.duration_variants[锁值]`` 就按锁值收窄。包表读不到 → SEGMENT_LIMITS 常数。
    """
    entry = _unit_entry(model=model)
    return entry[0] if entry else 0


def clip_limit(model=None, locks=None):
    """Hard max seconds for one rendered clip.

    The number is a route-pack fact now (``limits.unit_seconds[1]``, narrowed per legacy
    lock value by ``duration_variants``), not a constant in this file. P3: the identity may
    be a **pack id** (``happywan-45`` -> 45, ``minih3-15`` -> 15) as well as a legacy lock
    value (``h3`` -> 30, ``2.5`` -> 30, ``2.0`` -> 15) — lookup order is pack_index() first,
    then the ``alias_of`` translation, and only then the fallback. Wan 3.0 allows 30 seconds,
    the stored ``h3`` lock follows that video path, Seedance 2.0 stays 15 — all of them come
    out of ``config/route_packs.json``. An unregistered identity (and the missing model lock)
    keeps ``DEFAULT_CLIP_LIMIT``, which is the default pack's own unit ceiling; when the pack
    table cannot be read it is the literal fallback above.
    """
    entry = _unit_entry(model=model, locks=locks)
    return entry[0] if entry else DEFAULT_CLIP_LIMIT


def pack_limit(model=None, locks=None):
    """Preferred max seconds for one packed unit or storyboard shot = the route pack's unit.

    WS1 删掉了原来的 ``min(DEFAULT_PACK_LIMIT, clip_limit(...))`` 硬顶：那个 30 是本文件对
    「路线到底能装多久」的改写，happywan-45 这类 45 秒一次成片的路线永远进不来。**P3 起这条
    路线真的进来了**：``clip_limit`` 现在先查 pack id（``pack_index()``），
    ``pack_limit("happywan-45")`` = 45、``pack_limit("minih3-15")`` = 15，不再回默认那一格 30；
    旧锁值（wan3-30=30、seedance 2.5=30 / 2.0=15）一格没动，所以删顶仍然只放开未登记的路线。
    上限从此只由包决定（``DEFAULT_PACK_LIMIT`` 只剩「默认包/无包表」这一格的用途）。
    """
    return clip_limit(model=model, locks=locks)


def route_unit_max(pack_id_or_lock=None, total_seconds=None):
    """这条路线在该成片总时长下的**有效单段上限**（秒）；认不出路线 → 0。

    显式入口，给 ``end/stage_runner.effective_unit_max`` 与提示词数值槽用：身份既可以是
    pack id（``happywan-45``），也可以是旧锁值（``h3`` / ``2.5`` / ``2.0`` / ``wan3`` / ``wan``），
    或直接给 locks dict（``route.pack`` 优先）。判定顺序与 ``clip_limit`` 完全同源
    （``_unit_entry``：先包、后 alias、再同包收窄档），差别只在这里**不接受**「没数就回默认格」：
    返回 0 = 这条身份压根不是路线，调用方自己决定是报错还是回落，不再让兜底常数冒充路线上限。

    ``total_seconds`` 只用来按总时长向包再要一次 ``unit_max``（``derive_pack_facts`` 的派生层），
    让「包改了这里就跟着改」；段数/尾段那几个派生量不归本函数管（``route_facts``）。
    """
    entry = _unit_entry(locks=pack_id_or_lock) if isinstance(pack_id_or_lock, dict) \
        else _unit_entry(model=pack_id_or_lock)
    if entry is None:
        return 0
    seconds, pack_id, narrowed = entry
    if not seconds:
        return 0
    if pack_id and not narrowed:
        facts = route_facts(pack_id, total_seconds)
        from_facts = _positive_number(facts.get("unit_max")) if facts else None
        if from_facts is not None:
            return int(from_facts)
    return seconds


def route_submit_profile(pack_id_or_lock=None, kind="generate"):
    """这条路线在 ``kind``（``preview`` / ``generate``）下实际用的**提交参数档名**。

    P3 补的断链：`config/video_catalog.json` 已经给 happywan 绑了 `preview-480` /
    `generate-720` 两个档（platform=bailian、model=happywan-prime），而
    `end/render_loop.normalize_video_submit_mode()` 过去只认 `preview`/`generate` 两个字面，
    于是路线包里的 `protocol.profiles` 根本没人读——选了 happywan-45，发出去的还是 wan3。
    包没写这个档、或认不出包 → 返回 ""，调用方按旧档名走（不是猜，是"这条包没有特殊档"）。
    """
    pack_id = route_pack_id(locks=pack_id_or_lock if isinstance(pack_id_or_lock, dict) else None,
                            model=None if isinstance(pack_id_or_lock, dict) else pack_id_or_lock)
    pack = _ROUTE_PACKS.get(pack_id)
    if not pack:
        return ""
    protocol = getattr(pack, "protocol", None) or {}
    profiles = protocol.get("profiles") if isinstance(protocol, dict) else None
    name = str((profiles or {}).get(str(kind or "").strip().lower()) or "").strip()
    return name


def seam_needed(locks):
    """要不要段缝：成片总时长装不进当前路线的单段上限。

    判据 = ``pack_resolver.derive_pack_facts(pack_id, total)["seam_gate"] != "none"``
    （与 ``min_units >= 2`` 同义），本地除法只留两处、都是为了**不改变行为**：

      * ``duration_variants`` 收窄档（旧锁值 ``2.0``）：包 ``unit_seconds`` 是一包两档的并集
        上界 ``[2,30]``，derive 会说 30 秒项目「不用缝」，而现网 2.0 档 30 秒就是要拆两段；
      * 包表读不到 / 身份未登记（含空锁值）：沿用迁移前的算式与「没有上限就不弹缝」的语义。

    身份与 ``clip_limit`` 同一个入口（``_unit_entry``）：pack id 写进 ``locks.model`` 或
    ``locks.route`` 都按那条包算（``happywan-45`` 的 60 秒要缝、45 秒不要），不再恒判「不弹缝」。
    """
    seconds = locks.get("duration_seconds")
    if not seconds:
        return False
    entry = _unit_entry(locks=locks)
    if not entry:
        return False
    limit, pack_id, narrowed = entry
    if not limit:
        return False
    if pack_id and not narrowed:
        gate = _pack_seam_gate(pack_id, seconds)
        if gate:
            return gate != "none"
    return (float(seconds) / float(limit)) > 1


def judge_material_mode(text, has_images=False):
    raw = str(text or "")
    if any(token in raw for token in ("不要图号", "不写图号", "无图号")):
        return "M0"
    if has_images or any(token in raw for token in ("交回图", "已回传图", "图已交回")):
        return "M2"
    return "M1"


def _as_seconds(number, unit):
    value = float(number)
    if value <= 0:
        return None
    if unit in ("分钟", "分"):
        value *= 60
    if value == int(value):
        return int(value)
    return value


def _norm_unit(unit):
    value = str(unit or "秒").strip()
    return "秒" if value.lower() == "s" else value


def _clock_seconds(first, second, third=None):
    """mm:ss, or h:mm:ss when a third part is present. Zero is not a duration."""
    if third is not None:
        value = int(first) * 3600 + int(second) * 60 + int(third)
    else:
        value = int(first) * 60 + int(second)
    return value or None


def _compound_seconds(minutes, seconds):
    """「N分M秒」/「N分钟M秒」: the seconds add to the minutes, not replace them."""
    value = float(minutes) * 60 + float(seconds)
    if value <= 0:
        return None
    if value == int(value):
        return int(value)
    return value


# A shot span like 「镜头1（0-4秒）」 is a range, not a total. The old bare
# match took the first 「N秒」 it saw, so a 0-4/4-8/… timeline locked 4 seconds.
_DURATION_RANGE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*(分钟|分|秒|s)?",
    re.I,
)
# An explicit total wins over everything. Three forms are recognised: a clock
# 「总时长 2:55」 (mm:ss, optionally h:mm:ss), a compound 「总时长 2分55秒」
# (minutes + seconds; the seconds unit may be 秒 or s, 「2分55s」), and a number
# whose unit is mandatory, so 「共4个」 (a count, not a duration) can never be
# read as seconds. The clock form only matches right after a total label, so
# an aspect ratio like 9:16 elsewhere in the brief is never a duration. A
# trailing digit or colon (e.g. 「2:55:99」, 「2:5599」, 「2:55:」) makes the
# whole clock invalid instead of reading the mm:ss prefix.
_TOTAL_LABEL = re.compile(
    r"(?:总时长|全长|总计|共)\s*[:：]?\s*"
    r"(?:(\d{1,3}):([0-5]\d)(?::([0-5]\d))?(?![\d:：])"
    r"|(\d+(?:\.\d+)?)\s*(?:分钟|分)\s*(\d+(?:\.\d+)?)\s*(?:秒|s)"
    r"|(\d+(?:\.\d+)?)\s*(分钟|分|秒|s))",
    re.I,
)


def _duration_ranges(raw):
    spans = []
    for match in _DURATION_RANGE.finditer(str(raw or "")):
        unit = _norm_unit(match.group(3))
        # A timeline may start at 0; _as_seconds rejects zero, so parse the
        # start directly and only require the end to be positive.
        start = float(match.group(1))
        if unit in ("分钟", "分"):
            start *= 60
        end = _as_seconds(match.group(2), unit)
        if end is None or end <= start:
            continue
        spans.append((start, end))
    return spans


def _segment_total(spans):
    """Contiguous shot timeline starting at 0: the last end is the total."""
    if len(spans) < 2 or spans[0][0] != 0:
        return None
    for previous, current in zip(spans, spans[1:]):
        if current[0] != previous[1]:
            return None
    return spans[-1][1]


def explicit_duration_seconds(text):
    """Read a duration the user actually wrote. Genre words are not a duration.

    Priority: explicit total label (unit, compound or mm:ss clock) > 时长 label >
    contiguous shot timeline > a lone shot span > bare 「N秒」/「N分M秒」 outside any
    span. Unrecognised text returns None so the duration question still gets
    asked.
    """
    raw = str(text or "")
    total = _TOTAL_LABEL.search(raw)
    if total:
        if total.group(1) is not None:
            # Clock total: mm:ss, or h:mm:ss when the third part is present.
            return _clock_seconds(total.group(1), total.group(2), total.group(3))
        if total.group(4) is not None:
            # Compound total: 「2分55秒」 = 2*60 + 55, not the minutes alone.
            return _compound_seconds(total.group(4), total.group(5))
        return _as_seconds(total.group(6), _norm_unit(total.group(7)))
    # The loose fallback must not match inside 「总时长」 (the total label above
    # owns it), and a number followed by a colon is a clock, not bare seconds.
    labeled = re.search(r"(?<!总)时长\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(分钟|分|秒|s)?", raw, re.I)
    if labeled:
        unit = _norm_unit(labeled.group(2))
        if unit in ("分钟", "分"):
            tail = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:秒|s)", raw[labeled.end():])
            if tail:
                # 「时长 2分55秒」: the seconds tail adds to the minutes.
                return _compound_seconds(labeled.group(1), tail.group(1))
        if labeled.group(2) is None and re.match(r"\s*[:：]", raw[labeled.end(1):]):
            # 「时长 2:55」 without a total label: a clock we refuse to guess at.
            return None
        return _as_seconds(labeled.group(1), unit)
    spans = _duration_ranges(raw)
    segment = _segment_total(spans)
    if segment is not None:
        return segment
    if len(spans) == 1:
        return spans[0][1]
    stripped = _DURATION_RANGE.sub(" ", raw)
    # A bare compound 「2分55秒」 reads minutes + seconds; try it before the
    # single-unit form at each position so the leftmost duration still wins.
    found = re.search(
        r"(?<![\d:.])(?:(\d+(?:\.\d+)?)\s*(?:分钟|分)\s*(\d+(?:\.\d+)?)\s*(?:秒|s)"
        r"|(\d+(?:\.\d+)?)\s*(分钟|秒))",
        stripped,
    )
    if not found:
        return None
    if found.group(1) is not None:
        return _compound_seconds(found.group(1), found.group(2))
    return _as_seconds(found.group(3), found.group(4))


def parse_duration_answer(text):
    seconds = explicit_duration_seconds(text)
    if seconds:
        return seconds
    answer = str(text or "").strip()
    # A duration question may be answered with a bare clock 「2:55」/「1:02:55」.
    # fullmatch rejects a malformed third segment (「2:55:99」) and single-digit
    # seconds (「2:5」) outright, so an invalid clock falls back to None.
    clock = re.fullmatch(r"(\d{1,3}):([0-5]\d)(?::([0-5]\d))?", answer)
    if clock:
        return _clock_seconds(clock.group(1), clock.group(2), clock.group(3))
    bare = re.fullmatch(r"\d+(?:\.\d+)?", answer)
    if not bare:
        return None
    return _as_seconds(bare.group(0), "秒")


def _ready_for_duration(locks):
    if not locks.get("track") or not locks.get("source") or not locks.get("model"):
        return False
    if locks.get("track") == "3" and not locks.get("narration_kind"):
        return False
    if locks.get("model") == "2.5" and not locks.get("reference_mode"):
        return False
    return bool(locks.get("aspect"))


def prepare_locks(locks, demand="", material_text="", has_images=False):
    """Fill a duration the user already wrote, and whether seam applies.

    An empty video model becomes the fixed Wan lock. Other locks are never inferred.
    """
    updated = copy_locks(locks)
    if not updated.get("model"):
        updated["model"] = "h3"
    updated["material_mode"] = judge_material_mode(material_text or demand, has_images)
    if _ready_for_duration(updated) and not updated.get("duration_seconds"):
        seconds = explicit_duration_seconds(demand)
        if seconds:
            updated["duration_seconds"] = seconds
    if (
        updated.get("duration_seconds")
        and updated.get("model")
        and updated.get("seams") is None
        and not seam_needed(updated)
    ):
        updated["seams"] = []
    return updated


def _question(name, kind, reply, options, cards=None):
    return {
        "id": name,
        "kind": kind,
        "reply": reply,
        "options": list(options),
        "cards": list(cards or []),
    }


def style_question(cards):
    cards = [card for card in (cards or []) if card.get("title")]
    options = [STYLE_RECOMMEND]
    for card in cards:
        if card["title"] not in options:
            options.append(card["title"])
    return _question(
        "style",
        "cards",
        "导演风格卡锁定，选定即冻结。下拉里可以选择全部导演。交给视频模型的正文不写人名、工作室名、影片名。",
        options,
        cards,
    )


def pending_question(locks, cards=None):
    """The next lock still missing. Options are the lock's own choices, with no inferred default."""
    locks = locks or blank_locks()
    if not locks.get("track"):
        return _question(
            "track",
            "single",
            "这是第零道锁，先于后面所有问题。选②走海外剧规则。选③走解说规则，并再选子类型。",
            TRACK_OPTIONS,
        )
    if locks.get("track") == "3" and locks.get("narration_kind") not in NARRATION_OPTIONS:
        return _question(
            "narration_kind",
            "single",
            "解说叙事要再选子类型。历史人物志、历史事件战役、科普知识解说，三选一。",
            NARRATION_OPTIONS,
        )
    if not locks.get("source"):
        return _question(
            "source",
            "single",
            "来源和赛道分开存。选③或④，先出对标情报卡，确认后才写剧本。",
            SOURCE_OPTIONS,
        )
    if locks.get("model") == "2.5" and locks.get("reference_mode") not in REFERENCE_OPTIONS:
        return _question(
            "reference_mode",
            "single",
            "Seedance 2.5 的参考模式。①全能参考，②首尾帧。不默认。",
            REFERENCE_OPTIONS,
        )
    if locks.get("aspect") not in ASPECTS:
        return _question(
            "aspect",
            "single",
            "只锁成片。角色、场景、道具、九宫格、故事板整板写 16:9。不要默认竖屏。",
            ASPECTS,
        )
    if not locks.get("duration_seconds"):
        return _question(
            "duration",
            "number",
            "先写这支片子的成片时长，单位用秒。没写时长，不能判断要不要段缝。",
            [],
        )
    if seam_needed(locks) and not locks.get("seams"):
        return _question(
            "seam",
            "multi",
            "成片要比单段上限长。四项分开勾，各自独立，不要并成一项。",
            SEAM_OPTIONS,
        )
    if not locks.get("style_look"):
        return style_question(cards)
    if locks.get("combat") not in ("R1", "R2", "R3"):
        return _question(
            "combat",
            "single",
            "R1 写实克制，R2 商业高燃，R3 玄幻大招。有打斗时按这个档读对应引擎，总控不编招式。",
            COMBAT_OPTIONS,
        )
    if locks.get("source") == "4" and locks.get("intel_confirmed") and not locks.get("source_landed"):
        return _question(
            "source_landed",
            "single",
            "热点选题已经选定。落到①原创，或③对标爆款。不从题材推断。",
            LANDED_OPTIONS,
        )
    return None


def ready_to_write(locks):
    question = pending_question(locks)
    if question is None:
        return True
    return question["id"] == "source_landed" and not locks.get("intel_confirmed")


def _exact(text, options):
    body = " ".join(str(text or "").split())
    for option in options:
        if body == " ".join(str(option).split()):
            return option
    return ""


def _visual_phrase(card):
    look = " ".join(str((card or {}).get("look") or "").split())
    title = " ".join(str((card or {}).get("title") or "").split())
    if title and title in look:
        look = " ".join(part.strip() for part in look.replace(title, "").split("，") if part.strip())
    return look


_BRIGHT_BRIEF = ("明亮", "光线充足", "充足光线", "高亮度", "亮调", "规避暗部", "避免暗部", "暗部噪点")
_DARK_BRIEF = ("极暗", "暗调", "昏暗", "低照度", "极低照度", "低光", "弱光", "黑暗")
_DARK_LOOK = ("极低照度", "低照度", "极暗", "暗调", "昏暗", "低光", "弱光")
_BRIGHT_LOOK = ("柔和日光", "自然光", "明亮", "日光", "淡曝光")
_NEON_BRIEF = ("赛博", "霓虹")
_WATER_BRIEF = ("水彩", "手绘", "吉卜力")
_WATER_LOOK = ("水彩", "手绘", "柔和日光")
_NEON_LOOK = ("霓虹", "冷金属", "玻璃幕墙", "冷青")


def brief_style_constraints(text):
    """Lighting / medium constraints the user wrote in the brief.

    Conservative: a direction is only set when its words appear without the
    opposite direction, so mixed or silent briefs stay unconstrained.
    """
    raw = str(text or "")
    bright = any(word in raw for word in _BRIGHT_BRIEF)
    dark = any(word in raw for word in _DARK_BRIEF)
    neon = any(word in raw for word in _NEON_BRIEF)
    water = any(word in raw for word in _WATER_BRIEF)
    return {
        "lighting": "bright" if bright and not dark else ("dark" if dark and not bright else ""),
        "medium": "neon" if neon and not water else ("water" if water and not neon else ""),
    }


def style_look_conflict(look, constraints):
    """Why a card look fights the brief, or '' when it does not."""
    look = str(look or "")
    constraints = constraints or {}
    if constraints.get("lighting") == "bright" and any(word in look for word in _DARK_LOOK):
        return "原文明亮、光线充足，这张卡是低照度暗调"
    if constraints.get("lighting") == "dark" and any(word in look for word in _BRIGHT_LOOK):
        return "原文要求暗调，这张卡是明亮自然光"
    if constraints.get("medium") == "neon" and any(word in look for word in _WATER_LOOK):
        return "原文赛博霓虹，这张卡是手绘水彩"
    if constraints.get("medium") == "water" and any(word in look for word in _NEON_LOOK):
        return "原文手绘水彩，这张卡是赛博霓虹"
    return ""


def apply_selection(locks, question, text, cards=None, brief=""):
    """Accept only an option that was shown. Anything else stays on the same question.

    A style card that fights the brief's lighting/medium constraints is refused
    with a re-ask unless the answer carries the explicit 「确认覆盖：<卡名>」
    prefix, so an override is always a deliberate user act.
    """
    updated = copy_locks(locks)
    question = question or {}
    name = question.get("id") or ""
    options = list(question.get("options") or [])
    if name == "style":
        options = list(style_question(cards if cards is not None else question.get("cards")).get("options") or [])
    style_confirm = False
    if name == "style":
        body = " ".join(str(text or "").split())
        for prefix in ("确认覆盖：", "确认覆盖:"):
            if body.startswith(prefix):
                style_confirm = True
                text = body[len(prefix):].strip()
                break
    picked = _exact(text, options) if name != "seam" else ""
    if name == "duration":
        seconds = parse_duration_answer(text)
        if not seconds:
            return updated, "时长要写成秒，例如 45秒。"
        updated["duration_seconds"] = seconds
        return updated, ""
    if name == "seam":
        parts = [part for part in re.split(r"[、,，;；\n]+", str(text or "")) if part.strip()]
        chosen = []
        for part in parts:
            option = _exact(part, SEAM_OPTIONS)
            if not option or option in chosen:
                return updated, "段缝要按给出的四项分开选。"
            chosen.append(option)
        if not chosen:
            return updated, "段缝至少勾一项。"
        updated["seams"] = [_seam_code(option) for option in chosen]
        return updated, ""
    if not picked:
        return updated, "这一问要选给出的选项。"
    if name == "track":
        updated["track"] = _TRACK_VALUE[picked]
    elif name == "narration_kind":
        updated["narration_kind"] = picked
    elif name == "source":
        updated["source"] = _SOURCE_VALUE[picked]
    elif name == "model":
        updated["model"] = _MODEL_VALUE[picked]
        if updated["model"] != "2.5":
            updated["reference_mode"] = ""
    elif name == "reference_mode":
        updated["reference_mode"] = picked
    elif name == "aspect":
        updated["aspect"] = picked
    elif name == "delivery":
        updated["delivery"] = _DELIVERY_VALUE[picked]
    elif name == "combat":
        updated["combat"] = _COMBAT_VALUE[picked]
    elif name == "source_landed":
        updated["source_was"] = "4"
        updated["source_landed"] = _LANDED_VALUE[picked]
        updated["source"] = updated["source_landed"]
    elif name == "style":
        style_cards = cards if cards is not None else question.get("cards")
        if picked == STYLE_RECOMMEND:
            target = _recommend_card(style_cards)
        else:
            target = next((item for item in (style_cards or []) if item.get("title") == picked), None)
        look = _visual_phrase(target) if target else ("" if picked == STYLE_RECOMMEND else picked)
        reason = style_look_conflict(look, brief_style_constraints(brief))
        if reason and not style_confirm:
            return updated, (
                "画风与原文冲突：%s。确认覆盖原文约束请回复「确认覆盖：%s」；否则换一张，或选「按你的推荐走」。"
                % (reason, picked)
            )
        _apply_style(updated, picked, style_cards)
    else:
        return updated, "这一问要选给出的选项。"
    return updated, ""


def _seam_code(option):
    return {"① 末帧定格承接": "1", "② 换机位硬切": "2", "③ 空镜过渡": "3", "④ 技巧型转场": "4"}[option]


def _recommend_card(cards):
    cards = list(cards or [])
    if any("recommended" in item for item in cards):
        marked = [item for item in cards if item.get("recommended")]
        return marked[0] if marked else None
    return cards[0] if cards else None


def _apply_style(updated, picked, cards):
    cards = list(cards or [])
    if picked == STYLE_RECOMMEND:
        card = _recommend_card(cards)
        look = _visual_phrase(card) if card else ""
        if not look:
            look = "自然光，写实肤色，浅景深"
        updated["style_choice"] = STYLE_RECOMMEND
        updated["style_source"] = card.get("title") if card else ""
        updated["style_look"] = look
        updated["style"] = look
        return
    card = next((item for item in cards if item.get("title") == picked), None)
    look = _visual_phrase(card) if card else picked
    updated["style_choice"] = picked
    updated["style_source"] = picked
    updated["style_look"] = look
    updated["style"] = look


def lock_brief(locks):
    """Text the writer may read. Director names stay out of this brief."""
    locks = locks or {}
    model = str(locks.get("model") or "")
    # 两类键分开（F3）：
    #   * ``模型：%s`` = **内部路由键**。读者是 ``AI/skills/registry.parse_route``（它按这一行
    #     选装配的原文集与壳），不是人。空锁值与 ``h3`` 都不写它——``mount_header`` 那一份
    #     头部恒带「模型：」，简报正文里再写一遍是给解析器多一个可匹配的串，没有读者。
    #   * ``route_lock_line(locks)`` = **给人和模型看的出镜说明**，一律从路线包投影
    #     （label + 单段上限 + 本片段数），绝不再翻译回厂商名。
    lines = [
        "以下锁已由用户选定，只读。不要改写，也不要写进正文里的人名、工作室名、影片名。",
        "赛道：%s" % (locks.get("track") or ""),
        "来源：%s" % (locks.get("source") or ""),
        route_lock_line(locks),
    ]
    if model not in ("", "h3"):
        # 内部路由键：老项目/新包 id 都把值写在这里，parse_route 的兜底正则才认得「模型：2.0」
        # 这种没进 alias_of 的锁值。它**不是**出镜说明——出镜说明是上面那一行 route_lock_line。
        lines.append("模型：%s" % model)
    lines.extend([
        "成片画幅：%s" % (locks.get("aspect") or ""),
        "成片时长秒：%s" % (locks.get("duration_seconds") or ""),
        seam_lock_line(locks),
        "画风正文：%s" % (locks.get("style_look") or ""),
        "动作强度：%s" % (locks.get("combat") or ""),
        "素材形态：%s" % (locks.get("material_mode") or "M1"),
        "角色、场景、道具、九宫格、故事板整板写 16:9。",
    ])
    if locks.get("narration_kind"):
        lines.append("解说子类型：%s" % locks["narration_kind"])
    if locks.get("reference_mode"):
        lines.append("参考模式：%s" % locks["reference_mode"])
    if locks.get("model") == "2.0":
        lines.append("Seedance 2.0 不写首尾帧。")
    if locks.get("material_mode") != "M2":
        lines.append("没有看见图。正文不要写已核验，也不要写与资产图册一致。")
    return "\n".join(lines)


def corpus(brief, messages):
    parts = [str(brief or "")]
    for item in messages or []:
        if isinstance(item, dict) and item.get("role") == "user":
            parts.append(str(item.get("content") or ""))
    return "\n".join(part for part in parts if part)


_GRADE_LABEL = {
    "A": "落地度 A，可以直接用",
    "B": "落地度 B，需要特定写法",
    "C": "落地度 C，视频模型难稳定呈现",
}
_CATALOG_HEADING = re.compile(r"^##\s*(?:[一二三四五六七八九十]+、)?(.+?)(?:（\d+）)?\s*$")


def _skill_root():
    # This module lives at the repo root (moved out of end/ for the
    # process-split boundary); parents[0] is the repo root.
    return (
        Path(__file__).resolve().parents[0]
        / "AI"
        / "skills"
        / "manju-laoli-skill"
        / "short-drama-director"
    )


def _catalog_cards():
    path = _skill_root() / "references" / "style-bible" / "director-style-catalog-74.md"
    if not path.is_file():
        return []
    group = ""
    cards = []
    for line in path.read_text(encoding="utf-8").splitlines():
        heading = _CATALOG_HEADING.match(line)
        if heading:
            group = heading.group(1).strip()
            continue
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        title = cells[1].replace("**", "").strip()
        grade = cells[3]
        cards.append(
            {
                "id": str(int(cells[0])),
                "title": title,
                "group": group,
                "blurb": cells[2],
                "grade": grade,
                "grade_label": _GRADE_LABEL.get(grade, grade),
                "look": cells[4],
                "recommended": False,
            }
        )
    return cards


def _style_head(title):
    return re.sub(r"（[^）]*）", "", str(title or "")).strip()


def _match_catalog_card(name, cards):
    raw = " ".join(re.sub(r"⚠️C", "", str(name or "")).split())
    if not raw:
        return None
    for card in cards:
        if card.get("title") == raw:
            return card
    heads = [card for card in cards if _style_head(card.get("title")) == raw]
    if len(heads) == 1:
        return heads[0]
    if raw.endswith("动画向"):
        base = raw[: -len("动画向")]
        hits = [
            card
            for card in cards
            if "动画向" in str(card.get("title")) and _style_head(card.get("title")) == base
        ]
        if len(hits) == 1:
            return hits[0]
    tail = [card for card in cards if _style_head(card.get("title")).endswith("·" + raw)]
    if len(tail) == 1:
        return tail[0]
    prefix = [card for card in cards if _style_head(card.get("title")).startswith(raw + "·")]
    if len(prefix) == 1:
        return prefix[0]
    return None


def _recommend_module():
    path = _skill_root() / "scripts" / "style-lock-recommend.py"
    if not path.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location("style_lock_recommend", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_style_cards(text, limit=None):
    """Every catalog style, with the genre recommendation marked separately."""
    del limit
    cards = _catalog_cards()
    module = _recommend_module()
    if module is None or not cards:
        return cards
    _combat, _why, _vfx, pool, _excluded, _route = module.recommend(str(text or ""))
    if not pool:
        return cards
    raw = str(text or "")
    constraints = brief_style_constraints(raw)
    matched = None
    # A studio/director the user named in the brief outranks the genre route.
    for card in cards:
        head = _style_head(card.get("title"))
        if head and head in raw:
            matched = card
            break
    if matched is None:
        # Genre order, but skip cards whose look fights the brief constraints,
        # so 「按你的推荐走」 can never silently lock the opposite lighting.
        for _num, name, _fight, _fx, _native, _look, _warn in pool:
            card = _match_catalog_card(name, cards)
            if card is not None and not style_look_conflict(card.get("look"), constraints):
                matched = card
                break
    if matched is None:
        matched = _match_catalog_card(pool[0][1], cards)
    if matched is None:
        return cards
    return [
        dict(card, recommended=card["title"] == matched["title"])
        for card in cards
    ]
