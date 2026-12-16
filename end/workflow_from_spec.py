"""ComfyUI graphs for the web site: downloadable full graph, plus split cloud jobs."""

import logging
import math
import re
from pathlib import Path

from end.build_workflows import gemini_node, save_image_node
# P2/A4：越窗时长的失败形状与四道门同源（owner 路由键、EXT-PACK 码都在门模块里定义）。
from end.packing_gate import OWNER_BOARD, OWNER_FEED

from end.soundtrack import normalize_soundtrack

_LOG = logging.getLogger(__name__)

MIN_SECONDS = 4
# One H3 call accepts 9 reference images. The previous shot's tail frame uses one slot.
MAX_SHOT_REFERENCES = 8
CHARS_PER_SECOND = 4.1


def _spoken_chars(text):
    return len(re.sub(r"[\s，。！？、…—\-：:（）()「」\"“”]", "", text or ""))


def _route_duration_window(model=None, locks=None):
    """本路线的时长窗 ``(low, high)``，数字只从路线包取（``limits.unit_seconds``）。

    包表读不到 → ``{}``：这时回落 ``clip_limit(model=…, locks=…)``，与
    ``end/stages/feed_format.py`` 同一口径（**永远带身份去问**，不裸调默认包）。这里不抛：
    出图构图期炸门等于打断整条出片，越界由调用方按 ``Failure`` 处置。
    """
    from end.locks import clip_limit
    from end.packing_gate import unit_window_for

    window = unit_window_for(model=model, locks=locks) or {}
    try:
        high = float(window.get("unit_max"))
    except (TypeError, ValueError):
        high = 0.0
    if not high:
        high = float(clip_limit(model=model, locks=locks) or MIN_SECONDS)
    try:
        low = float(window.get("unit_min"))
    except (TypeError, ValueError):
        low = 0.0
    return max(low, float(MIN_SECONDS)), high


def _explicit_route_pack(model=None, locks=None):
    """locks 里**显式**的路线身份（``route.pack`` / ``route`` / ``pack``）或 model 直给的 pack id。

    与 ``locks.route_pack_id`` 的差别：那边会把 ``h3`` 这类旧锁值经 ``alias_of`` 翻成 wan3-30；
    这里只认**包表里登记的 pack id**（``route_pack`` 命中才算）。旧锁值的一发最短 4 秒是兼容
    口径（tests/test_p2_clamp.py、tests/test_p2_wire.py 钉着），不许被 alias 翻译顺手放开。
    认不出 → ""（调用方回落旧口径，不猜路线）。
    """
    identity = None
    if isinstance(locks, dict):
        route = locks.get("route")
        if isinstance(route, dict):
            identity = route.get("pack")
        elif route:
            identity = route
        if not identity:
            identity = locks.get("pack")
    if not identity:
        identity = model
    identity = str(identity or "").strip().lower()
    if not identity:
        return ""
    from end.locks import route_pack

    return identity if route_pack(identity) is not None else ""


def _submit_min_seconds(model=None, locks=None):
    """旧钳位分支（``report=None``）的**下界**：显式路线身份 → 该包自己的 ``unit_min``。

    案例 5685c555d477（route_pack=happywan-45）：包窗是 [2,45]，分镜写 2 秒，旧口径
    ``max(4, min(limit, x))`` 却一律抬到 ``MIN_SECONDS=4``——路线明明允许 2 秒，提交链路
    自己把它抬成 4 秒（闸门报告里那句「提交前被钳位」）。下界从此回到包事实：
    **有显式路线身份按包，无身份 / 旧锁值保持 4 秒**（兼容面一格不动）；上界仍走
    ``clip_limit``（判据语义不改）。包表读不到 → 回落 4 秒（显式降级，不猜数）。
    strict（``report`` 是 list）那条路不受影响：越窗只报失败、原样返回。
    """
    pack_id = _explicit_route_pack(model=model, locks=locks)
    if pack_id:
        from end.packing_gate import unit_window_for

        window = unit_window_for(model=model, locks=locks) or {}
        try:
            low = float(window.get("unit_min"))
        except (TypeError, ValueError):
            low = 0.0
        if low > 0:
            return int(low) if low.is_integer() else low
    return MIN_SECONDS


def _report_duration_failure(report, wanted, low, high, scope, owner):
    """越窗 → 一条 ``packing_gate`` 形状的 ``Failure``（``EXT-PACK-01`` = G1 时长窗）。

    只登记，**不改数**：数值照原样交回调用方，返修还是 paused 由调用方决定。
    """
    from end.packing_gate import GATE_CODES
    from extensibility import Failure

    code = GATE_CODES["G1"]              # 时长窗 = EXT-PACK-01，码表只有一个出处
    label = str(scope or "时长")
    if wanted > high:
        if owner == OWNER_BOARD:
            message = "%s 单镜 %ss 就超过本路线单段上限 %ss，封装层这一刀无处可下" % (
                label, _fmt_seconds(wanted), _fmt_seconds(high))
            hint = "回分镜把这一镜拆成两段以上（每段 ≤ %ss）并打 action_continuous 让下一段承接；" \
                   "禁止把 %ss 压成 %ss，程序也不替你压" % (_fmt_seconds(high), _fmt_seconds(wanted),
                                                        _fmt_seconds(high))
        else:
            message = "%s 声明 %ss，超过本路线单段上限 %ss" % (
                label, _fmt_seconds(wanted), _fmt_seconds(high))
            hint = "把这一单元的镜头往回收一刀（每单元 ≤ %ss），多出的镜头另起一个封装单元" % _fmt_seconds(high)
    else:
        message = "%s 只有 %ss，短于本路线一发下限 %ss" % (
            label, _fmt_seconds(wanted), _fmt_seconds(low))
        hint = "把这一单元并进相邻单元，或回分镜把这一镜写实到 %ss 以上；程序不替你抬到 %ss" % (
            _fmt_seconds(low), _fmt_seconds(low))
    report.append(Failure(owner or OWNER_FEED, code, message, scope=label, fix_hint=hint))


def _fmt_seconds(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if abs(number - int(number)) < 1e-9 else ("%.3f" % number).rstrip("0")


# TODO(P2/A4, lead 与另两路 agent)：``report`` 没给的调用方仍走旧钳位分支，因为**本文件之外**的
# 路径接不住失败，改它们要动别人名下的文件：
#   * ``end/board_shots.py``  ``shots_from_storyboard`` 非 strict 分支 —— 分镜行落库，
#     拿到失败无处上报（该侧 owner=storyboard 的路由归裁决那一路）；
#   * ``end/intake.py``  ``_clamp_duration(None, narration)`` —— 立项占位（还没有分镜），
#     docs/p2-packing-migration.md §3-S1 明确要求**保留 4s 占位**，只该改名 placeholder_duration()；
#   * ``end/render_loop.py``（经 ``collect_steps``）—— 出片构图期，门已跑完，没有环能返修；
#     这里拿到失败的正当出口是 ``paused_by="failure"``，属于另一路 agent 的活。
# 案例 5685c555d477 之后：旧分支的**下界**已按显式路线身份回到包 ``unit_min``
# （``_submit_min_seconds``，happywan-45 的 2 秒不再被抬成 4 秒）；**上界**钳位与
# 无身份/旧锁值的 4 秒下界原样保留（tests/test_accept_duration.py、test_p2_clamp.py 钉着）。
# 这些路径接住失败之后，把 ``report=None`` 的旧钳位分支整块删掉。
def _clamp_duration(value, dialogue="", model=None, locks=None, report=None, scope="", owner=None,
                    min_seconds=None):
    """Keep a beat's own length. One call follows the model's clip limit.

    ``report`` 是 list → **不再钳位**：窗内原样，越窗原样返回并把一条结构化失败落进 ``report``
    （owner 默认 ``feed``；单镜那条由调用方传 ``storyboard``）。``min_seconds`` 只换**下界口径**：
    单元跨度按包 ``unit_min``，单镜按一发最短 ``MIN_SECONDS``（把每镜都抬到 unit_min 是错的——
    几个短镜合成一个单元本来就合法）。``report=None`` → 旧行为
    （``max(下界, min(clip_limit, x))`` 静默压）：下界在**显式路线身份**下取该包 ``unit_min``
    （``_submit_min_seconds``，案例 5685c555d477），无身份/旧锁值仍是 ``MIN_SECONDS``；
    上界判据不变。只为上面那些还没接住失败的路径保命，见上面 TODO。
    """
    from end.locks import clip_limit

    limit = clip_limit(model=model, locks=locks)
    strict = isinstance(report, list)
    if strict:
        low, high = _route_duration_window(model=model, locks=locks)
        if min_seconds is not None:
            low = max(float(min_seconds), float(MIN_SECONDS))
    else:
        low, high = 0.0, float(limit)
    if value not in (None, ""):
        try:
            wanted = int(value)
        except (TypeError, ValueError):
            wanted = None
        if wanted is not None:
            if not strict:
                return max(_submit_min_seconds(model=model, locks=locks), min(limit, wanted))
            if not low <= wanted <= high:
                _report_duration_failure(report, wanted, low, high, scope, owner)
            return wanted
    chars = _spoken_chars(dialogue)
    if chars:
        needed = int(round(chars / CHARS_PER_SECOND)) + 1
        if not strict:
            return max(_submit_min_seconds(model=model, locks=locks), min(limit, needed))
        if not low <= needed <= high:
            _report_duration_failure(report, needed, low, high, scope, owner)
        return needed
    return MIN_SECONDS


_FEED_CUT = re.compile(
    r"\[Shot\s+\d+\][^\n]{0,40}?(?:At|在)\s*(\d{1,2}):(\d{2})\.(\d{3})"
)


def feed_declared_seconds(prompt):
    """封装单元**自己声明**的秒数（`duration: N` 那一行），**不钳位、不兜底**。

    为什么单独要这一格：`_duration_from_feed` 会按路线窗钳位，所以它的返回值
    既可能是稿面原值也可能是钳后的值——拿它当"计划"去和"请求"比，
    钳位就在比较发生之前被抹平了（这正是上一版 `planned` 的错）。
    这里只回答一个问题：**稿子上写的是几秒**。读不到 → None（不编）。
    """
    match = re.search(r"(?m)^duration\s*:\s*(\d+)\s*$", str(prompt or ""))
    if not match:
        return None
    try:
        value = int(match.group(1))
    except (TypeError, ValueError):
        return None
    return float(value) if value > 0 else None


def _duration_from_feed(prompt, model=None, locks=None, report=None):
    """H3 feed units declare length as ``duration: N``. One unit = one API call.

    The machine check stamps ``duration:`` onto feed.md only. spec.json keeps the
    same unit without that line, so a missing stamp falls back to the last cut.

    ``report`` 是 list → 越窗只出 ``Failure``（owner=feed：跨度是封装稿自己声明的，模型收一刀
    就能修），**不再把 45 静默压成 30**。不传 = 旧钳位，见 ``_clamp_duration`` 上面那张 TODO 表。
    """
    text = str(prompt or "")
    label = "封装单元"
    if isinstance(report, list):
        from end.product_names import UNIT_HEAD_LINE

        head = UNIT_HEAD_LINE.search(text)
        if head:
            label = head.group(0).lstrip("#").strip()
    match = re.search(r"(?m)^duration\s*:\s*(\d+)\s*$", text)
    if match:
        try:
            return _clamp_duration(int(match.group(1)), model=model, locks=locks, report=report,
                                   scope="%s 声明时长" % label)
        except (TypeError, ValueError):
            return None
    clocks = list(_FEED_CUT.finditer(text))
    if not clocks:
        return None
    last = clocks[-1]
    seconds = int(last.group(1)) * 60 + int(last.group(2)) + int(last.group(3)) / 1000.0
    return _clamp_duration(int(math.ceil(seconds)), model=model, locks=locks, report=report,
                           scope="%s 最后切点" % label)


def _safe_id(value, fallback):
    text = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(value or ""))
    return text[:40] or fallback


def _first_shots_by_id(shots):
    """One render/join entry per clip id.

    Storyboard rows like S01-01 / S01-02 collapse to the same ``S01`` file path.
    Keeping every row would concat the same mp4 multiple times in the final cut.
    """
    seen = set()
    out = []
    for shot in shots or []:
        if not isinstance(shot, dict):
            continue
        shot_id = str(shot.get("id") or "")
        if not shot_id or shot_id in seen:
            continue
        seen.add(shot_id)
        out.append(shot)
    return out


def _is_upload_id(value):
    """Opening uploads are U1, U2, … They are references, not generated stills."""
    return bool(re.fullmatch(r"U\d+", str(value or "")))


def _reference_ids(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    refs = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("id")
        text = _safe_id(item, "")
        if text and text not in refs:
            refs.append(text)
    return refs


def _figure_blocks(text):
    from end.repair_units import asset_pieces

    return {number: body.strip() for number, body in asset_pieces(text)}


def _image_prompt(item, blocks):
    """Use the 图 block when the asset line is shorter than that block.

    A canvas edit sets prompt_edited and that text wins, even when the old
    block in image_prompts is longer.
    """
    prompt = str(item.get("prompt") or "").strip()
    if item.get("prompt_edited") and prompt:
        return prompt
    match = re.search(r"图\s*(\d+)", str(item.get("id") or ""))
    if not match:
        return prompt
    block = blocks.get(int(match.group(1))) or ""
    if block and (not prompt or len(prompt) < len(block)):
        return block
    return prompt


def _feed_shot_images(unit, known, template, board_images=None, locks=None):
    """Images collect_steps binds for one packed unit, and why.

    ``board_images`` is the storyboard 资产栏 of the shots this unit covers.
    A ``资产：`` line on the unit is that same list. Prompt aliases do not
    replace it. When the shots cannot be placed, an empty line stays empty,
    and a unit with no line copies the storyboard shot at the same index.
    This does not read or write run state.
    """
    # `is not None` 会把**空列表**也当成"分镜给了数据"，于是直接返回空 images，
    # 后面两条来源根本没机会跑。实测项目 fc88537177c8：1 单元 = 整片时
    # `unit_storyboard_images` 对该单元算出的是 `[]`（不是 None），封装稿里明明
    # 引了 图1…图5，提交时却是「参考模式没有可用的参考图」→ 已暂停。
    # 空列表按"这一路没有可用资产"处理，继续往下走。
    if board_images:
        names = [
            name
            for name in board_images
            if name in known or _is_upload_id(name)
        ]
        if names:
            from end.board_shots import _reference_cap

            return names[:_reference_cap(locks)], "storyboard_assets"
    from end.seam_ledger import cap_reference_ids
    from end.storyboard_contract import asset_ids_from_text

    listed = asset_ids_from_text(unit)
    if listed is not None:
        names = [
            name
            for name in listed
            if name in known or _is_upload_id(name)
        ]
        # `route=locks` 必须带上：不给就落 `cap_reference_ids` 的旧算式 8，于是
        # happywan-45 的 20 个交付位在「资产：」这条来源上又被打回 8。
        # 这是同一类暗渠的第五处（前四处：parse_route、stage 装配、机检 caps、提交截断）。
        return cap_reference_ids(names, "资产", route=locks), "storyboard_assets"
    # 封装稿自己的 `参考素材引用：` 段是**第三个合法来源**，此前完全没读：
    # `资产：` 行是分镜格式，投喂稿写的是万相七栏的引用段。1 单元 = 整片时
    # （happywan-45 的 45 秒正是这种形态）单元与分镜的索引映射给不出 board_images，
    # 于是直接落到 template 兜底、images 为空 → 提交时报「参考模式没有可用的参考图」。
    from end.seam_ledger import ids_from_reference_cite

    cited = ids_from_reference_cite(unit)
    if cited:
        names = [name for name in cited if name in known or _is_upload_id(name)]
        if names:
            return cap_reference_ids(names, "参考素材引用", route=locks), "feed_reference_cite"
    return list((template or {}).get("images") or []), "storyboard_index_fallback"


_NO_LINE_MARKERS = ("无", "无。", "无台词", "无对白")


def _unit_spoken_fields(covered, template, shots_by_id):
    """Dialogue/narration of the storyboard shots a packed unit actually covers.

    A unit spans several shots; copying ``templates[index]`` handed the unit
    its neighbour's line. Aggregate the covered rows instead, keeping the
    speaker format and dropping bare 「无」 markers. Manuscript rows carry no
    spoken fields, so a row falls back to the stored shot with the same id.
    When the shots cannot be placed on the units (empty slice, or no spoken
    data at all), return empty fields and leave a WARNING: keeping the
    template line here was the same neighbour borrow in disguise — case
    4a9655ea0716 handed unit 2 the opening VO of shots[1] and the vendor read
    it twice. The packed unit's own manuscript is the fact, not the
    neighbouring storyboard row.
    """
    dialogue, narration = [], []
    has_data = False
    for row in covered or []:
        if not isinstance(row, dict):
            continue
        stored = shots_by_id.get(str(row.get("id") or "")) or {}
        for key, bucket in (("dialogue", dialogue), ("narration", narration)):
            text = str(row.get(key) or "").strip()
            if not text:
                text = str(stored.get(key) or "").strip()
            if not text:
                continue
            has_data = True
            if text in _NO_LINE_MARKERS:
                continue
            if text not in bucket:
                bucket.append(text)
    if not has_data:
        # 案例 4a9655ea0716：贪心分组 5 组 ≠ 3 单元 → _shot_slices 交回空切片，
        # 旧兜底在这里把相邻分镜行（template=shots[index]）的旁白借给单元，
        # delivery_prompt 追加后厂商二次朗读。覆盖映射不出来时，借台词与借旁白
        # 同样不可靠：一律返回空并留痕，封装稿单元自身 prompt 已承载内容。
        _LOG.warning(
            "封装单元覆盖不到分镜台词数据（covered 为空或行内无台词字段）："
            "不借相邻分镜行（template=%s）的 dialogue/narration，返回空并留痕"
            "（case 4a9655ea0716 的重复旁白即旧兜底借出）。",
            str((template or {}).get("id") or "?"),
        )
        return "", ""
    return "\n".join(dialogue), "\n".join(narration)


def assemble_steps(spec, locks=None, report=None, stale_notes=None):
    """Assets, shots, and how each shot's images were chosen.

    The shot dicts match ``collect_steps``. Image-source rows are for the
    read-only project view and are not part of the render contract.

    ``report`` 是 list → 走「不钳位」那条路：镜头行越窗出 ``owner=storyboard`` 的失败（根因在
    镜头表，L4 的对象），封装单元跨度越窗出 ``owner=feed`` 的失败（模型收一刀就能修）。
    不传 = 旧静默钳位，行为与迁移前逐字节一致。

    ``stale_notes`` 是 list → 收集「提交记录与现算值不一致」的对账条目（见
    ``end.seam_ledger.reconcile_reference_stills``）。不传也照样 WARNING 留痕；
    这一格**永不阻断**，条目只是给人看/给 ``stale_submit_records`` 用的证据。
    """
    from end.prompt_gate import delivery_units

    spec = spec or {}
    if locks is None:
        maybe = spec.get("locks")
        locks = maybe if isinstance(maybe, dict) else None
    blocks = _figure_blocks(spec.get("image_prompts") or "")
    units = delivery_units(spec.get("feed"))
    assets = []
    pending_refs = []
    for index, item in enumerate(spec.get("assets") or []):
        asset = {
            "id": _safe_id(item.get("id"), "A%s" % (index + 1)),
            "title": str(item.get("title") or "资产"),
            "prompt": _image_prompt(item, blocks),
            "depends_on": _safe_id(item.get("depends_on"), "") if item.get("depends_on") else "",
        }
        for key in ("subject", "subject_kind", "view"):
            text = str(item.get(key) or "").strip()
            if text:
                asset[key] = text
        assets.append(asset)
        pending_refs.append(_reference_ids(item.get("references")))
    kept = [
        (item, refs)
        for item, refs in zip(assets, pending_refs)
        if item["prompt"] and not _is_upload_id(item["id"])
    ]
    assets = [item for item, _refs in kept]
    pending_refs = [refs for _item, refs in kept]
    known = {item["id"] for item in assets}
    for item, refs in zip(assets, pending_refs):
        if item["depends_on"] not in known or item["depends_on"] == item["id"]:
            item["depends_on"] = ""
        cleaned = []
        for ref in refs:
            if ref and ref not in known and ref != item["id"] and ref not in cleaned:
                cleaned.append(ref)
        if cleaned:
            item["references"] = cleaned
    from end.seam_ledger import designed_still_assets

    for extra in designed_still_assets(spec):
        if extra["id"] in known:
            continue
        assets.append(extra)
        known.add(extra["id"])

    shots = []
    sources = []
    for index, item in enumerate(spec.get("shots") or []):
        if item.get("images") is None:
            images = [assets[0]["id"]] if assets else []
        else:
            images = [_safe_id(name, "") for name in (item.get("images") or [])]
            from end.board_shots import _reference_cap

            images = [name for name in images if name in known or _is_upload_id(name)][:_reference_cap(locks)]
            # ↑ 这是**第七处**写死 8：前六处修完、全量也绿了，源码守卫还是把它揪出来。
            #   结论不是"再找一处"，而是这种切片写法本身就该消失——守卫见
            #   tests/test_s4_quota.py::NoSeventhSliceTest。
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            continue
        dialogue = str(item.get("dialogue") or "").strip()
        narration = str(item.get("narration") or "").strip()
        shot_label = "镜头 %s" % _safe_id(item.get("id"), "S%02d" % (index + 1))
        duration = _clamp_duration(item.get("duration"), dialogue, locks=locks, report=report,
                                   scope=shot_label, owner=OWNER_BOARD, min_seconds=MIN_SECONDS)
        if narration:
            spoken = _clamp_duration(None, narration, locks=locks, report=report,
                                     scope="%s 台词量" % shot_label, owner=OWNER_BOARD,
                                     min_seconds=MIN_SECONDS)
            duration = max(duration, spoken)
        shot = {
            "id": _safe_id(item.get("id"), "S%02d" % (index + 1)),
            "duration": duration,
            "prompt": prompt,
            "dialogue": dialogue,
            "narration": narration,
            "images": images,
        }
        end_image = _safe_id(item.get("end_image"), "") if item.get("end_image") else ""
        if end_image:
            shot["end_image"] = end_image
        video_mode = str(item.get("video_mode") or "").strip()
        if video_mode:
            shot["video_mode"] = video_mode
        source = str(item.get("first_frame_source") or "").strip()
        if source:
            shot["first_frame_source"] = source
        shots.append(shot)
        sources.append({"value": "storyboard", "index": None})
    # Clip files are keyed by id (clips/S01.mp4). Duplicate ids must not become
    # duplicate concat inputs, or each segment plays back-to-back several times.
    before_ids = [shot["id"] for shot in shots]
    ordered = _first_shots_by_id(shots)
    source_by_shot = {id(shot): source for shot, source in zip(shots, sources)}
    shots = ordered
    sources = [source_by_shot[id(shot)] for shot in ordered]
    if units:
        # H3: one API call per feed unit. Never pad missing units with storyboard
        # Chinese rows — that is what made MiniMax ignore the Ref2VA contract.
        templates = shots
        from end.seam_ledger import (
            _board_rows,
            _shot_slices,
            unit_storyboard_images,
            units_for_submit,
        )

        # 身份从这一格往下走：``units_for_submit`` / ``unit_storyboard_images`` 从前只吃
        # ``spec.get("locks")``，而盘上的 spec **从不含** locks（``stage_gates._spec_patch``
        # 落盘前 pop 掉，身份住在 locks.json）→ 读数与并集全按默认包收口，happywan-45 的
        # 20 个交付位在这两格又变回 8/9。生产提交路径手里就有 locks，必须带上。
        packed = units_for_submit(spec, locks=locks)
        unions = unit_storyboard_images(spec, len(units), locks=locks)
        # Same packed groups as feed packing: which shots each unit covers.
        covered_shots = _shot_slices(_board_rows(spec), len(units))
        shots_by_id = {}
        for item in spec.get("shots") or []:
            if isinstance(item, dict) and item.get("id"):
                shots_by_id.setdefault(str(item["id"]), item)
        rebuilt = []
        sources = []
        for index, unit in enumerate(units):
            template = templates[index] if index < len(templates) else (
                templates[-1] if templates else {}
            )
            if index < len(templates):
                template_index = index
            elif templates:
                template_index = len(templates) - 1
            else:
                template_index = index
            board_images = unions[index] if unions is not None and index < len(unions) else None
            images, image_kind = _feed_shot_images(unit, known, template, board_images, locks=locks)
            source = {"value": image_kind, "index": None}
            if image_kind == "storyboard_index_fallback":
                source["index"] = template_index
            sources.append(source)
            feed_duration = _duration_from_feed(unit, locks=locks, report=report)
            covered = covered_shots[index] if index < len(covered_shots) else []
            unit_dialogue, unit_narration = _unit_spoken_fields(
                covered, template, shots_by_id
            )
            rebuilt.append(
                {
                    "id": _safe_id(
                        (template or {}).get("id"),
                        "S%02d" % (index + 1),
                    ),
                    "duration": feed_duration
                    if feed_duration is not None
                    else int((template or {}).get("duration") or MIN_SECONDS),
                    # 钳位前的稿面值。提交前拦截与下载后对账都吃这一格——
                    # 用 `duration` 自己比自己是看不出钳位的。
                    "planned_duration": feed_declared_seconds(unit),
                    "prompt": unit,
                    "dialogue": unit_dialogue,
                    "narration": unit_narration,
                    "images": images,
                }
            )
            chosen = packed[index] if index < len(packed) else None
            mode = str((chosen or {}).get("video_mode") or "").strip()
            if mode:
                rebuilt[-1]["video_mode"] = mode
                source = str(chosen.get("first_frame_source") or "").strip()
                if source:
                    rebuilt[-1]["first_frame_source"] = source
                if chosen.get("end_image"):
                    rebuilt[-1]["end_image"] = chosen["end_image"]
                else:
                    rebuilt[-1].pop("end_image", None)
                if chosen.get("seam_d_lock"):
                    rebuilt[-1]["seam_d_lock"] = chosen["seam_d_lock"]
                if mode in ("first_frame", "first_last_frame"):
                    rebuilt[-1]["images"] = []
                elif mode == "reference":
                    # 这一格从前是"**记录优先**"：`kept = 记录 ∩ known`，然后 `kept if kept else 现算`。
                    # 于是 happywan-45 那次（项目 79e5e6284835）配额已经放开到 20、七处收口点都带了
                    # 路线身份，这一发仍然只发 8 张——因为盘上那条提交记录的 ``video_images`` 是 bug
                    # 期间写的 8 条，它把刚按稿引算出的现值**当成候选之外的事实**盖了回去。
                    # 现在按 ``end.seam_ledger.SUBMIT_FIELD_KINDS`` 的分工走：
                    #   ``images`` / ``video_images`` 是**派生事实** → 现算优先，记录只用于
                    #   ① 对账留痕（``stale_notes`` + WARNING，``blocking=False``，不阻断出片）
                    #   ② 现算拿不出东西时的兜底（行为与改前逐字一致）；
                    #   ``video_mode`` / ``first_frame_source`` / ``end_image`` / ``seam_d_lock``
                    #   是**创作决定** → 上面那几行照实沿用，不被重算覆盖。
                    # 记录里那串 id 从此**不是上限**，也不再是无声的赢家。
                    from end.board_shots import _reference_cap
                    from end.seam_ledger import reconcile_reference_stills

                    listed = chosen.get("video_images")
                    field = "video_images"
                    if not isinstance(listed, list):
                        listed = chosen.get("images") or []
                        field = "images"
                    record = [
                        name
                        for name in listed
                        if name in known or _is_upload_id(name)
                    ][:_reference_cap(locks)]
                    # ↑ 兜底侧才用这条切片：它钳的是**本路线的交付位**（``_reference_cap``），
                    #   不是记录自己的条数。现算那一路早在 ``_feed_shot_images`` 里按同一条路线
                    #   收过口，所以这里不需要、也绝不能再钳第二次（守卫见
                    #   tests/test_s4_quota.py::NoSeventhSliceTest）。
                    rebuilt[-1]["images"] = reconcile_reference_stills(
                        rebuilt[-1].get("images") or [], record,
                        unit_id=str(chosen.get("id") or rebuilt[-1].get("id") or ""),
                        field=field, route=locks, notes=stale_notes,
                        # 现值真是「素材表 + 配额」算出来的才算数。`storyboard_index_fallback`
                        # 只是按索引抄了相邻镜头行，那是猜测不是重算，不许压过记录。
                        authoritative=image_kind != "storyboard_index_fallback",
                    )
        shots = rebuilt
    return assets, shots, sources


def collect_steps(spec, locks=None, report=None, stale_notes=None):
    """Assets and shots that actually become nodes, in run order.

    ``report`` 是 list → 越窗时长不钳位，改成把 ``Failure`` 交回调用方（见 ``_clamp_duration``）。
    ``stale_notes`` 是 list → 收集参考素材的「记录 vs 现算」对账条目（见 ``assemble_steps``）。
    """
    assets, shots, _sources = assemble_steps(spec, locks=locks, report=report,
                                             stale_notes=stale_notes)
    return assets, shots


def ordered_assets(assets):
    """Parents before children so depends_on can load an already finished still."""
    remaining = list(assets)
    done = set()
    ordered = []
    while remaining:
        progress = False
        for item in list(remaining):
            parent = item["depends_on"]
            if parent and parent not in done:
                continue
            ordered.append(item)
            done.add(item["id"])
            remaining.remove(item)
            progress = True
        if not progress:
            ordered.extend(remaining)
            break
    return ordered


def task_plan(spec, soundtrack="off", locks=None):
    """Local render rows: MiniMax stills, video clips, ffmpeg join, optional narration, then write 字幕.ass."""
    assets, shots = collect_steps(spec, locks=locks)
    if not assets or not shots:
        return []
    tasks = []
    total = 0
    for asset in ordered_assets(assets):
        tasks.append(
            {
                "id": asset["id"],
                "kind": "image",
                "title": asset["title"],
                "duration": None,
                "state": "pending",
                "detail": "MiniMax 生图",
            }
        )
    for shot in shots:
        total += shot["duration"]
        tasks.append(
            {
                "id": shot["id"],
                "kind": "video",
                "title": shot["id"],
                "duration": shot["duration"],
                "state": "pending",
                "detail": "MiniMax H3 出镜",
            }
        )
    tasks.append(
        {
            "id": "join",
            "kind": "join",
            "title": "按镜头顺序拼接",
            "duration": total,
            "state": "pending",
            "detail": "本机拼接",
        }
    )
    mode = normalize_soundtrack(soundtrack)
    if mode != "off":
        tasks.append(
            {
                "id": "audio",
                "kind": "audio",
                "title": "声轨",
                "duration": total,
                "state": "pending",
                "detail": "千问旁白",
            }
        )
    tasks.append(
        {
            "id": "subtitles",
            "kind": "subtitles",
            "title": "字幕文件",
            "duration": total,
            "state": "pending",
            "detail": "写出 字幕.ass",
        }
    )
    return tasks


def _shell(nodes, links, graph_id="aivideo"):
    return {
        "id": graph_id,
        "revision": 0,
        "last_node_id": max((node["id"] for node in nodes), default=1),
        "last_link_id": max((link[0] for link in links), default=0),
        "nodes": nodes,
        "links": links,
        "groups": [],
        "config": {},
        "extra": {"frontendVersion": "1.47.11", "ds": {"scale": 0.7, "offset": [0, 0]}},
        "version": 0.4,
    }


def load_image_node(nid, title, filename, x, y):
    return {
        "id": nid,
        "type": "LoadImage",
        "pos": [x, y],
        "size": [320, 314],
        "flags": {},
        "order": nid,
        "mode": 0,
        "inputs": [],
        "outputs": [
            {"name": "IMAGE", "type": "IMAGE", "links": []},
            {"name": "MASK", "type": "MASK", "links": None},
        ],
        "title": title,
        "properties": {"cnr_id": "comfy-core", "ver": "0.20.1", "Node name for S&R": "LoadImage"},
        "widgets_values": [filename, "image"],
    }


def build_image_workflow(asset, reference_filename=None):
    """workflow0: exactly one Gemini still (+ optional LoadImage for depends_on)."""
    nodes = []
    links = []
    link_id = 1
    gen_id = 10
    save_id = 11
    y = 40
    image_link = None
    prompt = asset["prompt"]
    if reference_filename:
        load_id = 9
        nodes.append(load_image_node(load_id, "参考 " + (asset["depends_on"] or "图"), reference_filename, 40, y))
        image_link = link_id
        links.append([link_id, load_id, 0, gen_id, 0, "IMAGE"])
        nodes[0]["outputs"][0]["links"] = [link_id]
        link_id += 1
        prompt = "参考图是同一身份的定妆，必须锁定同一张脸和外形，不要换脸。\n" + prompt
        gen_x = 420
    else:
        gen_x = 40
    nodes.append(
        gemini_node(
            gen_id,
            "%s %s · workflow0" % (asset["id"], asset["title"]),
            prompt,
            gen_x,
            y,
            image_link,
        )
    )
    save_link = link_id
    links.append([save_link, gen_id, 0, save_id, 0, "IMAGE"])
    link_id += 1
    gen = next(node for node in nodes if node["id"] == gen_id)
    gen["outputs"][0]["links"] = list(gen["outputs"][0].get("links") or []) + [save_link]
    nodes.append(save_image_node(save_id, "保存 " + asset["id"], asset["id"], gen_x + 480, y, save_link))
    return _shell(nodes, links, "aivideo-workflow0-" + asset["id"])


def build_shot_workflow(shot, image_files):
    """workflow1: LoadImage refs + one MiniMax clip + SaveVideo."""
    nodes = []
    links = []
    link_id = 1
    inputs = []
    for slot, asset_id in enumerate(shot["images"]):
        filename = image_files.get(asset_id)
        if not filename:
            continue
        load_id = 20 + slot
        nodes.append(load_image_node(load_id, "加载 " + asset_id, filename, 40, 40 + slot * 360))
        lid = link_id
        links.append([lid, load_id, 0, 200, slot, "IMAGE"])
        load = next(node for node in nodes if node["id"] == load_id)
        load["outputs"][0]["links"] = [lid]
        link_id += 1
        inputs.append(
            {
                "label": "image_%s" % (slot + 1),
                "name": "model.reference_images.image_%s" % (slot + 1),
                "shape": 7,
                "type": "IMAGE",
                "link": lid,
            }
        )
    if not inputs:
        raise ValueError("镜头 %s 没有可用的参考图" % shot["id"])
    inputs.append({"label": "video_1", "name": "model.reference_videos.video_1", "shape": 7, "type": "VIDEO", "link": None})
    # 参考音频槽 **删掉**，不是"还没接上"（S4 的处置，三处同一条理由）：
    #   · 画布侧这条路线的 call script 一见 audio 就抛——
    #     research/infinite-canvas/.../call-scripts/hailuo.ts：
    #     `if (videos.length || audios.length || images.length > 2) throw "SCRIPT_VIDEO_REFERENCES_UNSUPPORTED"`，
    #     接上了不是"能用"，是必然失败；
    #   · 这两个构造器和 front/ 里没有任何能产出 AUDIO 的节点（一个 LoadAudio 都没有），
    #     link 恒为 null，本来也接不上；
    #   · 留着就是**假接口**：导出的图上看得到一个音频参考位，而这条路线一条音频都发不出去
    #     ——比缺功能更坏，它让人以为音频可用。
    # 真发得出去的音频走 API 侧：end/asset_io.py:publish_reference_audio 发布出可访问地址，
    # 再进 AI/qwen_api/video.py 的 media {"type": "reference_audio"}（happywan 收，MiniMax 不收）。
    # video_1 是同一形状的另一个槽，但参考视频在提交侧是真在发的
    # （end/render_loop.py 会 append {"role": "reference_video"}），归它自己的议题，本轮只了断音频。
    video_link = link_id
    links.append([video_link, 200, 0, 201, 0, "VIDEO"])
    link_id += 1
    nodes.append(
        {
            "id": 200,
            "type": "MinimaxHailuo03ReferenceNode",
            "pos": [520, 40],
            "size": [460, 520],
            "flags": {},
            "order": 200,
            "mode": 0,
            "inputs": inputs,
            "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": [video_link]}],
            "title": "%s · MiniMax H3 · %s秒 · workflow1" % (shot["id"], shot["duration"]),
            "properties": {"Node name for S&R": "MinimaxHailuo03ReferenceNode"},
            "widgets_values": ["MiniMax H3", shot["prompt"], "768P", "9:16", shot["duration"], 42, "fixed", False],
            "color": "#432",
            "bgcolor": "#653",
        }
    )
    nodes.append(
        {
            "id": 201,
            "type": "SaveVideo",
            "pos": [1040, 40],
            "size": [400, 140],
            "flags": {},
            "order": 201,
            "mode": 0,
            "inputs": [{"name": "video", "type": "VIDEO", "link": video_link}],
            "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
            "title": "保存 " + shot["id"],
            "properties": {},
            "widgets_values": ["video/" + shot["id"], "auto", "auto"],
        }
    )
    return _shell(nodes, links, "aivideo-workflow1-" + shot["id"])


def build_join_workflow(clip_names):
    """Cloud fallback: LoadVideo clips into ConcatenateVideo + SaveVideo."""
    nodes = []
    links = []
    link_id = 1
    concat_inputs = []
    for index, name in enumerate(clip_names):
        load_id = 40 + index
        nodes.append(
            {
                "id": load_id,
                "type": "LoadVideo",
                "pos": [40, 40 + index * 220],
                "size": [320, 180],
                "flags": {},
                "order": load_id,
                "mode": 0,
                "inputs": [],
                "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": []}],
                "title": "加载 " + Path(name).stem,
                "properties": {"cnr_id": "comfy-core", "ver": "0.20.1", "Node name for S&R": "LoadVideo"},
                "widgets_values": [name],
            }
        )
        lid = link_id
        links.append([lid, load_id, 0, 300, index, "VIDEO"])
        nodes[-1]["outputs"][0]["links"] = [lid]
        link_id += 1
        concat_inputs.append(
            {
                "label": "video%s" % index,
                "name": "videos.video%s" % index,
                "shape": 7,
                "type": "VIDEO",
                "link": lid,
            }
        )
    joined = link_id
    links.append([joined, 300, 0, 301, 0, "VIDEO"])
    link_id += 1
    nodes.append(
        {
            "id": 300,
            "type": "ConcatenateVideo",
            "pos": [520, 40],
            "size": [420, 480],
            "flags": {},
            "order": 300,
            "mode": 0,
            "inputs": concat_inputs,
            "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": [joined]}],
            "title": "按镜头顺序拼接",
            "properties": {"cnr_id": "comfy-core", "ver": "0.20.1", "Node name for S&R": "ConcatenateVideo"},
            "widgets_values": ["auto"],
            "color": "#432",
            "bgcolor": "#653",
        }
    )
    nodes.append(
        {
            "id": 301,
            "type": "SaveVideo",
            "pos": [1040, 40],
            "size": [420, 150],
            "flags": {},
            "order": 301,
            "mode": 0,
            "inputs": [{"name": "video", "type": "VIDEO", "link": joined}],
            "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
            "title": "保存整段",
            "properties": {},
            "widgets_values": ["video/joined", "auto", "auto"],
        }
    )
    return _shell(nodes, links, "aivideo-join")


def build_workflow(spec, locks=None):
    """Downloadable review graph. Cloud runner uses split workflow0 / workflow1 instead.

    ``locks``：这张图是按**同一批提交单位**画的，条数就得按同一条路线收口。不带身份时
    ``collect_steps`` 走显式降级（一次性 WARNING + ``MAX_MATERIALS``），于是"下载下来看图"
    的条数可能与真发出去的那一发不一致——排障时这是最容易被误读成"图错了"的地方。
    """
    assets, shots = collect_steps(spec, locks=locks)
    if not assets or not shots:
        raise ValueError("生成结果里没有可用的资产图或镜头")

    nodes = []
    links = []
    link_id = 1

    def add_link(origin, origin_slot, target, target_slot, link_type):
        nonlocal link_id
        current = link_id
        links.append([current, origin, origin_slot, target, target_slot, link_type])
        link_id += 1
        return current

    layout = {}
    for index, asset in enumerate(assets):
        layout[asset["id"]] = {"gen": 10 + index * 2, "save": 11 + index * 2, "y": 40 + index * 560}

    for asset in assets:
        place = layout[asset["id"]]
        kind = "参考 " + asset["depends_on"] if asset["depends_on"] else "文生图"
        nodes.append(
            gemini_node(
                place["gen"],
                "%s %s · %s" % (asset["id"], asset["title"], kind),
                asset["prompt"],
                40,
                place["y"],
                None,
            )
        )

    for asset in assets:
        if not asset["depends_on"]:
            continue
        place = layout[asset["id"]]
        parent = layout[asset["depends_on"]]
        ref = add_link(parent["gen"], 0, place["gen"], 0, "IMAGE")
        parent_node = next(node for node in nodes if node["id"] == parent["gen"])
        parent_node["outputs"][0]["links"].append(ref)
        gen = next(node for node in nodes if node["id"] == place["gen"])
        gen["inputs"] = [
            {
                "label": "image_1",
                "name": "model.images.image_1",
                "shape": 7,
                "type": "IMAGE",
                "link": ref,
            }
        ]

    for asset in assets:
        place = layout[asset["id"]]
        save_link = add_link(place["gen"], 0, place["save"], 0, "IMAGE")
        gen = next(node for node in nodes if node["id"] == place["gen"])
        gen["outputs"][0]["links"].append(save_link)
        nodes.append(save_image_node(place["save"], "保存 " + asset["id"], asset["id"], 520, place["y"], save_link))

    concat_inputs = []
    for index, shot in enumerate(shots):
        nid = 1000 + index * 2
        save_id = nid + 1
        inputs = []
        for slot, asset_id in enumerate(shot["images"]):
            origin = layout[asset_id]["gen"]
            lid = add_link(origin, 0, nid, slot, "IMAGE")
            origin_node = next(node for node in nodes if node["id"] == origin)
            origin_node["outputs"][0]["links"].append(lid)
            inputs.append(
                {
                    "label": "image_%s" % (slot + 1),
                    "name": "model.reference_images.image_%s" % (slot + 1),
                    "shape": 7,
                    "type": "IMAGE",
                    "link": lid,
                }
            )
        inputs.append({"label": "video_1", "name": "model.reference_videos.video_1", "shape": 7, "type": "VIDEO", "link": None})
        # audio_1 已删，理由见同文件 build_shot_workflow 里那条（MiniMax H3 的 call script
        # 见 audio 就抛，图里也没有能产出 AUDIO 的节点——留着就是假接口）。
        video_link = add_link(nid, 0, save_id, 0, "VIDEO")
        concat_link = add_link(nid, 0, 300, index, "VIDEO")
        y = 40 + index * 620
        nodes.append(
            {
                "id": nid,
                "type": "MinimaxHailuo03ReferenceNode",
                "pos": [1100, y],
                "size": [460, 520],
                "flags": {},
                "order": nid,
                "mode": 0,
                "inputs": inputs,
                "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": [video_link, concat_link]}],
                "title": "%s · MiniMax H3 · %s秒" % (shot["id"], shot["duration"]),
                "properties": {"Node name for S&R": "MinimaxHailuo03ReferenceNode"},
                "widgets_values": ["MiniMax H3", shot["prompt"], "768P", "9:16", shot["duration"], 42, "fixed", False],
                "color": "#432",
                "bgcolor": "#653",
            }
        )
        nodes.append(
            {
                "id": save_id,
                "type": "SaveVideo",
                "pos": [1620, y],
                "size": [400, 140],
                "flags": {},
                "order": save_id,
                "mode": 0,
                "inputs": [{"name": "video", "type": "VIDEO", "link": video_link}],
                "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
                "title": "保存 " + shot["id"],
                "properties": {},
                "widgets_values": ["video/" + shot["id"], "auto", "auto"],
            }
        )
        concat_inputs.append(
            {
                "label": "video%s" % index,
                "name": "videos.video%s" % index,
                "shape": 7,
                "type": "VIDEO",
                "link": concat_link,
            }
        )

    joined = add_link(300, 0, 301, 0, "VIDEO")
    nodes.append(
        {
            "id": 300,
            "type": "ConcatenateVideo",
            "pos": [2100, 40],
            "size": [420, 480],
            "flags": {},
            "order": 300,
            "mode": 0,
            "inputs": concat_inputs,
            "outputs": [{"name": "VIDEO", "type": "VIDEO", "links": [joined]}],
            "title": "按镜头顺序拼接",
            "properties": {"cnr_id": "comfy-core", "ver": "0.20.1", "Node name for S&R": "ConcatenateVideo"},
            "widgets_values": ["auto"],
            "color": "#432",
            "bgcolor": "#653",
        }
    )
    nodes.append(
        {
            "id": 301,
            "type": "SaveVideo",
            "pos": [2580, 40],
            "size": [420, 150],
            "flags": {},
            "order": 301,
            "mode": 0,
            "inputs": [{"name": "video", "type": "VIDEO", "link": joined}],
            "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
            "title": "保存整段",
            "properties": {},
            "widgets_values": ["video/joined", "auto", "auto"],
        }
    )
    for node in nodes:
        node["mode"] = 2
        node["title"] = str(node.get("title") or "") + " · 云端分批"
    nodes.insert(
        0,
        {
            "id": 1,
            "type": "Note",
            "pos": [40, -220],
            "size": [520, 180],
            "flags": {},
            "order": 0,
            "mode": 0,
            "inputs": [],
            "outputs": [],
            "title": "云端运行方式",
            "properties": {"cnr_id": "comfy-core", "ver": "0.20.1", "Node name for S&R": "Note"},
            "widgets_values": [
                "网站不会把整图一次提交。\n"
                "workflow0：每张资产图单独上传，跑完后稍等再跑下一张。\n"
                "workflow1：每镜视频单独上传，用已下载的图作参考。\n"
                "最后在本机拼接，字幕另存为 字幕.ass，不烧进成片。"
            ],
        },
    )
    return _shell(nodes, links, "aivideo-project")
