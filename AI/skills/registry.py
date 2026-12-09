"""One template. Each write loads the current stage from manju-laoli-skill via slice_context."""

import importlib.util
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from product_names import DRAFT_NAME, H3_SUBJECT_SOUND_RULE, HEADING_RULE, UNIT_NAME

SKILLS = Path(__file__).resolve().parent
SUITE = SKILLS / "manju-laoli-skill"
HOST = SKILLS / "short-drama-director" / "host"
TEMPLATE_ID = "short-drama-director"
_SLICE = None
_PACK = None
_PACK_ID_CACHE = {}
_PACK_SHELL_CACHE = {}
_PACK_UNIT_CACHE = {}
_ROUTE_CACHE = {}

_HEADER_KEYS = ("阶段", "赛道", "来源", "动作档", "模型", "素材形态", "只加载", "预演",
    "路线",      # P3：机器可读的路线包 id（装配与判据同源）
    )


def _skill_body(path):
    text = Path(path).read_text(encoding="utf-8")
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            text = text[end + 4 :]
    return text.strip()


def _host(name):
    path = HOST / name
    if not path.is_file():
        raise RuntimeError("缺少 skills/short-drama-director/host/%s" % name)
    return _skill_body(path)


def normalize_template(template=None):
    return TEMPLATE_ID


def template_choices():
    return [{"id": TEMPLATE_ID, "label": "漫剧", "policy": "drama_still"}]


def template_label(template=None):
    return "漫剧"


def template_policy(template=None):
    return "drama_still"


def template_files(template=None):
    return [
        "short-drama-director/host/意图分析.md",
        "short-drama-director/host/意图补充.md",
        "short-drama-director/host/成稿.md",
    ]


def template_render(template=None):
    return {
        "image": "",
        "image_from": "",
        "video_lock": "",
        "video_next": "",
        "video_tail": "",
        "video_from": "",
    }


def skill_pack_extra(template=None, context=""):
    return []


def brief_lead(template=None):
    return "漫剧立项"


def repair_lead(template=None):
    return "把下面的正文收成一个 JSON 对象。不要改画幅，不要改锁。"


def drill_system_prompt(template=None, context=""):
    return "\n\n".join([_host("意图分析.md"), _host("意图补充.md")]).strip()


def locked_aspect(text):
    match = re.search(r"(?:画幅|aspect_ratio)\s*[:：=]\s*(21:9|16:9|9:16)", str(text or ""))
    if not match:
        return ""
    return match.group(1)


def locks_ready(text):
    # 交付锁已废止（交付固定为正文+预演板），不再是 ready 的必要条件。
    raw = str(text or "")
    style = re.search(r"画风\s*[:：]\s*(\S+)", raw)
    combat = re.search(r"动作强度\s*[:：]\s*(R[1-3])", raw, re.I)
    model = re.search(r"模型\s*[:：]\s*(Seedance 2\.5|Seedance 2\.0|MiniMax H3)", raw)
    seam = re.search(r"段缝\s*[:：]\s*(?:[①②③④]|单段)", raw)
    return bool(
        re.search(r"赛道\s*[:：]\s*[1-4]", raw)
        and re.search(r"素材来源\s*[:：]\s*[1-4]", raw)
        and locked_aspect(raw)
        and style
        and combat
        and model
        and seam
    )


# Outer reply is always one JSON object. These fields are markdown strings, not nested JSON.
_MARKDOWN_FIELDS = (
    "title、script、storyboard、image_prompts、feed、previs、intel、internal 是字符串。"
    "字符串里是 markdown 正文，禁止再套 JSON 数组或对象。"
    "image_prompts 用「#### 图N · 名称」；previs 用「## 段 N」；feed 用带冒号的分段正文。"
)
_ARRAY_FIELDS = (
    "只有 assets、shots 是数组。"
    "assets 每项含 id、title、prompt、depends_on、references、subject、subject_kind、view。"
    "shots 每项含 id、duration、prompt、images、dialogue、narration。"
)


def json_shape(template=None, brief=""):
    step = script_step_id(brief)
    if step:
        return script_json_shape(step)
    if suite_task_for(brief) == "storyboard":
        from storyboard_contract import known_ids_from_brief, storyboard_instruction

        return "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            storyboard_instruction(known_ids_from_brief(brief)),
            "没有对白则不要写对白行。没有旁白则不要写旁白行。",
            "这一阶段用不到的字段用空字符串或空数组。不要在 JSON 里放 locks。",
        ))
    aspect = locked_aspect(brief)
    if aspect:
        head = "本片画幅以简报为准：%s。角色、场景、道具、九宫格、故事板整板写 16:9。" % aspect
    else:
        head = "不要默认竖屏。画幅未锁定时不要写成固定比例。"
    body = "\n".join(
        [
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            _MARKDOWN_FIELDS,
            _ARRAY_FIELDS,
            "subject_kind 只能是 character、prop、location、other。view 写 single。",
            "全部图片都属于必须的 Image-Node。上传图只是参考，不是资产。",
            "要参考上传图时，references 填上传图 id，不要把上传图 id 写进 depends_on 或镜头 images。",
            "读图是产品、包装、药品或道具时，references 挂到 subject_kind 为 prop 的资产；读图是人物时挂到对应的 character。不要另造和上传图同名的资产，产品图不要写「保持这张图里的人和场景」。references 不要出现简报里没有的上传图 id。",
            "角色是一张脸加三格无脸全身。场景用九宫格。道具四格。",
            "duration 是整数秒。images 只列已经写在 Image-Node 里的生成资产 id。",
            "没有对白则 dialogue 为空字符串。没有旁白则 narration 为空字符串。",
            "提示词里禁止字幕、水印和乱码文字。正文不写人名、工作室名、影片名。",
            "这一阶段用不到的字段用空字符串或空数组。不要在 JSON 里放 locks。",
        ]
    )
    return (head + "\n" + body).strip()


def build_system_prompt(skill_pack, template=None, brief=""):
    shape = json_shape(template, brief)
    pack = (skill_pack or "").strip()
    tail = "再次确认：回复从 { 开始，到 } 结束。"
    if script_step_id(brief):
        return "\n\n".join(part for part in (shape, pack, tail) if part)
    return "\n\n".join(part for part in (drill_system_prompt(template), shape, pack, tail) if part)


def _search(pattern, text):
    match = re.search(pattern, str(text or ""))
    if not match:
        return ""
    return match.group(1)


def _model_code(value):
    text = str(value or "")
    folded = text.lower()
    if "h3" in folded or "minimax" in folded:
        return "h3"
    if "2.5" in text:
        return "2.5"
    if "2.0" in text:
        return "2.0"
    return ""


def _header(context):
    found = {}
    started = False
    for line in str(context or "").splitlines():
        if not line.strip():
            if started:
                break
            continue
        if "：" not in line:
            if started:
                break
            continue
        key, _, value = line.partition("：")
        key = key.strip()
        if key not in _HEADER_KEYS:
            if started:
                break
            continue
        started = True
        found[key] = value.strip()
    return found


def parse_route(context, stage="P4"):
    """简报头部 → 路由轴。返回 legacy 的 ``model`` 标签与 P1 的装配数据源 ``pack``。

    P2.5 新增键 ``total_seconds``：**只**从简报的「成片时长秒：」行取（根 ``locks.lock_brief``
    是它唯一的生产者），认不出 = ``None``。槽位渲染器要靠它算 ``seam_gate`` 这类派生量。
    既有键一个没动。
    """
    header = _header(context)
    # SK-09: 兜底正则同时认简写（模型：2.5/2.0/h3）。简报头部被非路由键（如「素材来源」）
    # 截断时，_header 拿不到模型行，简写也必须能识别，否则会误落兜底。
    model = _model_code(header.get("模型")) or _model_code(
        _search(r"模型\s*[:：]\s*(Seedance 2\.5|Seedance 2\.0|MiniMax H3|2\.5|2\.0|[Hh]3)", context)
    )
    combat = header.get("动作档") or _search(r"动作强度\s*[:：]\s*(R[1-3])", context) or "none"
    lock_model = model or "h3"
    # 模型行直接写 pack id（happywan-45 / minih3-15 这类没进 alias_of 的新路线）时先认它：
    # _model_code 会把这种值折成 ""→h3→wan3-30，于是装配与槽位都拿到默认包的数字。
    # 首选：头部显式带的机器可读路线轴（`路线：happywan-45`）。这是装配与判据同源的**唯一**保证。
    # 为什么不能只靠下面那条从「模型：」反推的路：happywan-45 / minih3-15 没有 alias_of，
    # 它们的锁是 model="h3"（legacy 兜底）+ route.pack="happywan-45"，反推只会得到 wan3-30，
    # 于是 skill 正文把机检 C1 渲染成「≤30s」而能力卡写 45 —— 一条提示词两套路线事实。
    declared = str(header.get("路线") or "").strip().lower()
    direct_pack = ""
    if declared:
        # 只兜「表读不到」。名字写错/类型错必须炸出来：上一版这里用裸 Exception 把
        # NameError 吞了，于是这根轴加了却根本不生效，探针显示「轴在头部里、装配仍是
        # wan3-30」——静默兜底会把修复变成假修复。
        index = _pack_module().pack_index()          # 读不到表会自己抛，这里不兜
        direct_pack = declared if declared in index else ""
    if not direct_pack:
        try:
            from locks import route_pack_id as _route_pack_id

            direct_pack = str(_route_pack_id(str(header.get("模型") or "").strip()) or "")
        except Exception:                                   # noqa: BLE001（认不出就走 legacy 翻译层）
            direct_pack = ""
    route = {
        "stage": (header.get("阶段") or stage or "P4").upper(),
        "track": header.get("赛道") or _search(r"赛道\s*[:：]\s*([1-4])", context) or "1",
        "source": header.get("来源") or _search(r"素材来源\s*[:：]\s*([1-4])", context) or "1",
        "combat": combat or "none",
        # SK-09: 缺模型行时兜底产品默认 h3（locks 默认 h3、mount_header 恒带模型行，
        # 视频走万相 3.0）。旧兜底 "2.5" 会让缺行简报误加载 Seedance 全包并出 [Shot N] At 语法。
        "model": lock_model,
        # P1 接线：装配权在路线包。"model" 从此只是 legacy 标签（翻译层白名单，
        # locks_ready 与槽位的**数字**都还吃它），"pack" 才是数据源；
        # 选壳的判据已经交回包自述的 caps.shell（见 _feed_merge_shape / merge_prompt）。
        # pack 由 model 经 pack_for_locks 的 alias_of 表翻出来（h3 → wan3-30、
        # 2.5/2.0 → seedance-prompts）；_model_code 的既有兜底一字不动，
        # 未知模型仍折成 ""、缺行仍兜 h3，所以默认路线就是 wan3-30（与 locks 默认 h3 一致）。
        "pack": direct_pack or _pack_for_model(lock_model),
        "mode": header.get("素材形态") or "M1",
        "only": header.get("只加载") or "",
        "previs": header.get("预演") in ("1", "true", "是"),
        "total_seconds": _total_seconds(context),
    }
    remember_route(route)
    return route


# 简报里的成片总时长。只认根 locks.lock_brief 生产的那一行「成片时长秒：N」——
# 从散文里猜秒数 = 把猜错的段缝口径灌进原文。
_TOTAL_SECONDS_LINE = re.compile(r"成片时长秒\s*[:：]\s*(\d+(?:\.\d+)?)")


def _total_seconds(context):
    found = _TOTAL_SECONDS_LINE.search(str(context or ""))
    if not found:
        return None
    value = float(found.group(1))
    if value <= 0:
        return None
    return int(value) if value.is_integer() else value


def _slice_module():
    global _SLICE
    if _SLICE is not None:
        return _SLICE
    path = SUITE / "short-drama-director" / "scripts" / "slice_context.py"
    spec = importlib.util.spec_from_file_location("slice_context", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("缺少子技能 slice_context.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _SLICE = module
    return module


def script_step_id(brief):
    return _search(r"剧本步\s*[:：]\s*([1-6])", brief or "")


# ------------------------------------------------------------------ P1 路线包入口
# 装配的数据源是 config/route_packs.json（读者 AI/skills/pack_resolver.py），不是本文件的
# 常量表。任何一步读不到 / 装不出 / 与基线不等价都直接抛 RuntimeError——**绝不「取不到就用常量」**。

# `只加载：` 命中 feed 门时，万相壳的本体原文必须与清单同进退。它不在 ``sd-feed-engine/`` 前缀下，
# 而是路线包的 overlay 边挂进来的（wan3-30 的 ``when.stage=[P4,P5]`` prepend），所以旧的
# ``route["model"] == "h3"`` 判据在这里换成「包里有没有」+「包自述的壳是不是万相壳」。
_WAN_ADAPTER = "short-drama-director/references/wan-adapter.md"
_FEED_ONLY_PREFIX = "sd-feed-engine/"
_WAN_SHELLS = ("wan7",)


def _pack_module():
    global _PACK
    if _PACK is not None:
        return _PACK
    existing = sys.modules.get("pack_resolver")
    if existing is not None and Path(str(getattr(existing, "__file__", ""))).name == "pack_resolver.py":
        _PACK = existing
        return existing
    path = SKILLS.parent.parent / "pack_resolver.py"      # 根级真身（end/Agents 同读一份，见 AI/skills/pack_resolver.py 的 shim 说明）
    spec = importlib.util.spec_from_file_location("pack_resolver", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("缺少路线包解析器 pack_resolver.py（仓库根）")
    module = importlib.util.module_from_spec(spec)
    # 先登记再 exec：pack_resolver 用 ``from __future__ import annotations`` + dataclass，
    # py3.9 的 dataclasses 会在 exec 期间按 ``cls.__module__`` 反查 sys.modules，查不到即 AttributeError。
    sys.modules["pack_resolver"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("pack_resolver", None)
        raise
    _PACK = module
    return module


def _pack_for_model(model):
    """旧模型标签 → pack id。认不出来（缺配置、缺 alias）就抛，不兜默认包。"""
    key = str(model or "")
    cached = _PACK_ID_CACHE.get(key)
    if cached:
        return cached
    try:
        pack_id = str(_pack_module().pack_for_locks({"model": key}) or "")
    except Exception as exc:
        raise RuntimeError("路线包翻译失败（模型 %r）：%s" % (key, exc))
    if not pack_id:
        raise RuntimeError("路线包翻译失败（模型 %r）：pack id 为空" % key)
    _PACK_ID_CACHE[key] = pack_id
    return pack_id


def _pack_shell(pack_id):
    """本路线自述的壳（``caps.shell`` 优先，其次 ``validator.key``）。读不到就抛。"""
    key = str(pack_id or "")
    if key in _PACK_SHELL_CACHE:
        return _PACK_SHELL_CACHE[key]
    pr = _pack_module()
    try:
        runtime = pr.resolve_pack(key)
        shell = str(pr.pack_shell({"caps": runtime.caps, "validator": runtime.validator}) or "")
    except Exception as exc:
        raise RuntimeError("路线包 %s 的壳读不到：%s" % (pack_id, exc))
    _PACK_SHELL_CACHE[key] = shell
    return shell


def _pack_unit_ceiling(pack_id):
    """本包自述的单段上限（``limits.unit_seconds[1]`` 的派生口径）。读不到 → None，不猜。"""
    key = str(pack_id or "")
    if key in _PACK_UNIT_CACHE:
        return _PACK_UNIT_CACHE[key]
    pr = _pack_module()
    ceiling = None
    try:
        facts = pr.derive_pack_facts(key)
        value = facts.get("unit_max")
        ceiling = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    except Exception:                                       # noqa: BLE001（base 没 limits 是合法的读不到）
        ceiling = None
    _PACK_UNIT_CACHE[key] = ceiling
    return ceiling


def _route_unit_max(pack_id=None, model=None, lock_limit=None):
    """这一稿生效的单段上限（秒）。两个来源，取**更小**的那个；只有一个就用它。

    * ``locks.pack_limit``：现网 DP/机检真正用的那个数（旧锁值 2.0 的 15 秒记在
      ``limits.duration_variants``，只有它认得）；
    * 路线包 ``limits.unit_seconds[1]``：并集上界（seedance-prompts 一包两档 = 30）。

    锁值本身就是 pack id（``happywan-45`` 这类还没进 ``alias_of`` 的新路线）时
    ``pack_limit`` 认不出、只会回默认 30 —— 那时包值才是唯一事实源。
    """
    ceiling = _pack_unit_ceiling(pack_id)
    key = str(model or "").strip().lower()
    if key and key == str(pack_id or "").strip().lower():
        return ceiling or lock_limit
    values = [v for v in (lock_limit, ceiling) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return min(values) if values else (lock_limit or ceiling)


def _pack_files(pack_id, **axes):
    """按路线包装配 → 现网形态的裸路径（``@host/x.md`` → ``host/x.md``）。

    ``axes`` 要么只给 ``task=``（lock|script|board|route 这四条静态清单——resolver 对它们
    拒绝同时给 stage，会 PackError），要么给 ``stage=`` 走阶段装配。
    """
    pr = _pack_module()
    try:
        return list(pr.to_suite_refs(pr.resolve_files(str(pack_id), **axes)))
    except Exception as exc:
        raise RuntimeError("路线包 %s 装配失败（%s）：%s" % (pack_id, axes, exc))


# ------------------------------------------------------------- 原文槽位渲染器（P2.5）

# 正文里写死的路线数字改成 ``{{slot}}``：装配时由**渲染器**按 ``resolve_slots`` 灌值。
# 于是「一条 md 服务四条路线」不再是双写，``pack_resolver.lint()`` 的 stale_number 也才有出路。
# 规矩（lead 2026-12-09 契约 3）：替换后仍有 ``{{`` / ``}}`` 残留 → **抛**，
# 绝不把没渲染的占位符发给模型（模型会照抄花括号，那比旧数字更难查）。
_MD_SLOT = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_SLOT_TABLE_CACHE = {}
# 没显式给路线时的落点：``suite_files``/``load_skill_pack`` 每次按简报更新它，
# 于是 ``cohort_prompt`` 这类**不带简报**的老入口也仍能拿到本项目的路线（同一进程内
# 装配与读取是紧挨着发生的）。完全没装配过 → 产品默认路线（同 locks 默认 h3 → wan3-30）。
_ROUTE_CONTEXT = {}


def remember_route(route):
    """记住这次装配的路线（pack_id / stage / total_seconds）。只在解析出 pack 时更新。"""
    if not isinstance(route, Mapping):
        return
    pack_id = str(route.get("pack") or "")
    if not pack_id:
        return
    _ROUTE_CONTEXT.clear()
    _ROUTE_CONTEXT["pack_id"] = pack_id
    _ROUTE_CONTEXT["stage"] = str(route.get("stage") or "")
    total = route.get("total_seconds")
    if total:
        _ROUTE_CONTEXT["total_seconds"] = total


def _slot_value(value):
    """槽值写进中文正文的形状：数字去掉 ``.0``，布尔翻成「有/无」，其它一律不猜。"""
    if isinstance(value, bool):
        return "有" if value else "无"
    if isinstance(value, (int, float)):
        number = float(value)
        return str(int(number)) if number.is_integer() else ("%g" % number)
    if isinstance(value, str):
        return value
    raise RuntimeError("原文槽位的值没法写进正文：%r（只接数字/字符串/布尔）" % (value,))


_SLOT_STAGE = re.compile(r"^P[0-5]\b")


def _slot_stage(value):
    """把上下文里的阶段收成 ``P0``–``P5``；认不出（简报正文里的「阶段：P2 资产提示词。」这类）
    就退回 ``None`` = 不给阶段，让解析器用它自己的缺省装配，而不是把整条链路炸掉。"""
    text = str(value or "").strip().upper()
    found = _SLOT_STAGE.match(text)
    return found.group(0) if found else None


def slot_table(pack_id=None, stage=None, total_seconds=None):
    """这一路线这一阶段的槽值表（``pack_resolver.resolve_slots`` 的装配结果，不是常量表）。

    上下文缺失时按 ``_ROUTE_CONTEXT`` → 产品默认路线补齐；槽表取不到就抛（不静默少一张表）。
    """
    context = _ROUTE_CONTEXT
    pack_id = str(pack_id or context.get("pack_id") or "") or _pack_for_model("h3")
    stage = _slot_stage(stage or context.get("stage"))
    if total_seconds is None:
        total_seconds = context.get("total_seconds")
    key = (pack_id, str(stage or ""), str(total_seconds or ""))
    cached = _SLOT_TABLE_CACHE.get(key)
    if cached is not None:
        return cached
    pr = _pack_module()
    try:
        raw = pr.resolve_slots(pack_id, stage=stage, total_seconds=total_seconds)
    except Exception as exc:
        raise RuntimeError("路线包 %s（stage=%s）的槽表取不到：%s" % (pack_id, stage, exc))
    table = {str(name): _slot_value(value) for name, value in raw.items()}
    _SLOT_TABLE_CACHE[key] = table
    return table


def route_context():
    """当前记住的路线上下文（拷贝）。没有装配过 → 空 dict（渲染器落默认包）。"""
    return dict(_ROUTE_CONTEXT)


def route_context_key():
    """上下文的缓存键。带 ``lru_cache`` 的消费方（如机检技能）必须把它并进键里。"""
    return "%s|%s|%s" % (
        _ROUTE_CONTEXT.get("pack_id") or "",
        _slot_stage(_ROUTE_CONTEXT.get("stage")),
        _ROUTE_CONTEXT.get("total_seconds") or "",
    )


def render_md_slots(text, route=None, pack_id=None, stage=None, total_seconds=None, source=""):
    """把 ``{{slot}}`` 换成装配值。正文里连花括号都没有 → 原样返回（零行为变化）。"""
    body = str(text or "")
    if "{{" not in body and "}}" not in body:
        return body
    names = {match.group(1) for match in _MD_SLOT.finditer(body)}
    if route:
        pack_id = pack_id or str(route.get("pack") or "") or None
        stage = stage or str(route.get("stage") or "") or None
        if total_seconds is None:
            total_seconds = route.get("total_seconds")
    table = slot_table(pack_id, stage, total_seconds)
    missing = sorted(name for name in names if name not in table)
    if missing:
        raise RuntimeError(
            "原文 %s 用了槽 %s，但路线包 %s（stage=%s）里没有这些槽的来源"
            % (source or "<md>", "、".join("{{%s}}" % name for name in missing),
               pack_id or _ROUTE_CONTEXT.get("pack_id") or "<默认包>", stage or "-")
        )
    rendered = _MD_SLOT.sub(lambda match: table[match.group(1)], body)
    if "{{" in rendered or "}}" in rendered:
        at = max(rendered.find("{{"), rendered.find("}}"))
        raise RuntimeError("原文 %s 的占位符没渲染干净（残留上下文 %r）——不许把占位符发给模型"
                           % (source or "<md>", rendered[max(0, at - 40):at + 40]))
    return rendered


def _static_task_files(task, pack_id):
    """静态清单走包，并把结果与 P1 基线**逐位**比对。不等即炸——点名 task 与两侧差异。"""
    pr = _pack_module()
    baseline = list(_STATIC_BASELINE[task])
    declared = [str(item) for item in getattr(pr, "STAGELESS_TASKS", ()) or ()]
    if sorted(declared) != sorted(_STATIC_BASELINE):
        raise RuntimeError("静态 task 清单不一致：pack_resolver.STAGELESS_TASKS=%s 而 registry 基线=%s"
                           % (declared, sorted(_STATIC_BASELINE)))
    files = _pack_files(pack_id, task=task)
    if files == baseline:
        return files
    missing = [item for item in baseline if item not in files]
    extra = [item for item in files if item not in baseline]
    detail = "包缺 %s；包多 %s" % (missing, extra) if (missing or extra) else \
        "逐位顺序不同：基线 %s ≠ 包 %s" % (baseline, files)
    raise RuntimeError("路线包 %s 的 task=%s 清单与 P1 基线不等（%s）。基线见 registry 的 %s"
                       % (pack_id, task, detail, _BASELINE_SOURCE[task]))


def _has_adapter(files):
    return _WAN_ADAPTER in files or ("@suite/" + _WAN_ADAPTER) in files


# 「只加载：sd-feed-engine/ 却一条门原文都没命中」这条分支在现网走不到，依据是简报头部的
# 唯一生产者 end/stage_runner.mount_header()：
#   * end/stage_runner.py:1521 `elif only and stage == named_stage(only): prefix = engine_prefix(only, locks)`
#     —— 只有 stage 与 only 对得上才可能发出 `只加载` 行；
#   * end/stage_runner.py:1503-1506 engine_prefix()：`only == "feed"` 才返回 _ENGINE["feed"]，
#     end/stage_runner.py:1342-1346 `_ENGINE["feed"] = "sd-feed-engine/"`；未知 only → 空串；
#   * end/stage_runner.py:1531-1532 `if prefix: lines.append("只加载：%s" % prefix)` —— 空串就不写这行；
#   * end/stage_runner.py:1437-1442 named_stage()：只有 "feed"（和兜底）落 feed；
#   * end/stage_runner.py:1325-1331 `_STAGE_CODE["feed"] = "P4"` → 头部恒为「阶段：P4」。
# 即 `只加载：sd-feed-engine/` ⟹ 阶段：P4，而 P4 清单里 sd-feed-engine/ 必然在位
# （base 的 order 50 边；wan3-30 用 order 55 `mode: replace` 收缩后仍留 `sd-feed-engine/SKILL.md`）。
# 所以本函数里 kept 为空只剩两种成因：手写简报把「阶段」与「只加载」配错，或包边被删。
# 两者都不是「registry 再补一份原文」能修的 —— 旧实现正是这么静默补的，见下面的报错。
def _apply_only(route, files):
    """``只加载：`` 前缀筛选。不补原文，也不挤掉包已经装配好的壳原文。"""
    only = str((route or {}).get("only") or "")
    if not only:
        return list(files)
    kept = [item for item in files if str(item).startswith(only)]
    if not only.startswith(_FEED_ONLY_PREFIX):
        return kept
    pack_id = (route or {}).get("pack")
    if not kept:
        # P1 之前（registry 改前 :382 / :586）这一分支是 `route["model"] == "h3"` 就
        # `files.insert(0, adapter)`——**静默补**：交回一条只有壳原文、没有任何 feed 门正文的清单，
        # 模型没有壳公式可抄也不会报错。接线后判据交给包，这里改成一炸到底。
        if _pack_shell(pack_id) in _WAN_SHELLS:
            raise RuntimeError(
                "只加载=%s 命中 feed 门却零命中（路线包 %s 的壳是 %s，本阶段清单%s挂 %s）。"
                "注意：**P1 之前这一分支是静默插入 %s**（旧 registry 的 model==h3 特例）后返回单条清单；"
                "接线后不再补原文——真踩到就是「阶段」与「只加载」配错，或路线包丢了 feed 门那条边。"
                % (only, pack_id, _pack_shell(pack_id), "仍" if _has_adapter(files) else "没",
                   _WAN_ADAPTER, _WAN_ADAPTER))
        return kept
    if _has_adapter(files):
        # 包把这壳的本体挂进了本阶段清单 → overlay 不带门名前缀，筛选不能把它挤掉；保持在首位。
        return [_WAN_ADAPTER] + [item for item in kept if item != _WAN_ADAPTER]
    shell = _pack_shell(pack_id)
    if shell in _WAN_SHELLS:
        raise RuntimeError("路线包 %s 自述壳为 %s，本阶段清单里却没有 %s（包数据漂了；只加载=%s）"
                           % (pack_id, shell, _WAN_ADAPTER, only))
    return kept


def script_json_shape(step):
    if str(step) == "5":
        lines = [
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "正式剧本放在 script。标题放在 title。",
            "这一步用不到的字段不要写。不要在 JSON 里放 locks。",
        ]
    else:
        lines = [
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "这一步的正文放在 text。",
            "这一步用不到的字段不要写。不要在 JSON 里放 locks。",
        ]
    return "\n".join(lines)


def _read_original(path, route=None):
    path = Path(path)
    if not path.is_file():
        raise RuntimeError("缺少原文 %s" % path.name)
    return render_md_slots(path.read_text(encoding="utf-8").strip(), route=route, source=path.name)


def _between(text, start, end):
    lines = str(text or "").splitlines()
    start_at = None
    end_at = len(lines)
    for index, line in enumerate(lines):
        if start_at is None:
            if line.strip() == start:
                start_at = index
            continue
        if end and line.strip() == end:
            end_at = index
            break
    if start_at is None:
        raise RuntimeError("缺少原文标题：%s" % start)
    return "\n".join(lines[start_at:end_at]).strip()


_SOURCE_BANNER = "> 精编自《灵境AI剧本改编 skill》（6阶段编剧链）"


def _strip_source_banner(text):
    kept = [line for line in str(text or "").splitlines() if line.strip() != _SOURCE_BANNER]
    return "\n".join(kept).strip()


def _is_repair_context(context):
    text = str(context or "")
    return any(mark in text for mark in ("机检没过", "这次是返修", "精修原文", "要改的底稿"))


def script_step_pack(step, refine=False, repair=False, route=None):
    """Original text for one screenwriter step. No summary and no other step."""
    step = str(step or "")
    engine = SUITE / "sd-script-engine" / "references"
    doctor = SUITE / "short-drama-director" / "references" / "dialogue-doctor-7d.md"
    pack = _script_step_body(step, engine, doctor, refine, route)
    if refine or repair:
        return _strip_source_banner(pack)
    return pack


def _script_step_body(step, engine, doctor, refine, route=None):
    if step == "1":
        return _read_original(engine / "source-registration.md", route=route)
    if step == "2":
        return _between(
            _read_original(engine / "story-bible-and-ip.md", route=route),
            "# 上篇 · 阶段② IP 与角色开发",
            "# 下篇 · 阶段③全剧开发圣经",
        )
    if step == "3":
        return _between(
            _read_original(engine / "story-bible-and-ip.md", route=route),
            "# 下篇 · 阶段③全剧开发圣经",
            "",
        )
    if step == "4":
        return _read_original(engine / "episode-planning.md", route=route)
    if step == "5":
        pipeline = _read_original(engine / "six-stage-pipeline.md", route=route)
        parts = [
            _between(
                pipeline,
                "## 六、阶段⑤正式剧本：原作忠实剧本主编",
                "## 七、阶段⑥五席圆桌审核（摘要）",
            ),
            _read_original(engine / "dialogue-naturalization.md", route=route),
            _read_original(doctor, route=route),
        ]
        if refine:
            parts.append(
                _between(
                    pipeline,
                    "## 八、授权后精修或重写（04F）",
                    "## 九、全链禁止越界",
                )
            )
        return "\n\n".join(parts)
    if step == "6":
        # SK-03: 审核机制（第一部分 §1.1–1.11）拆到 roundtable-review-protocol.md；
        # roundtable-review.md 只保留 §1.12 台词七维诊断与第二三四部分写稿规则。
        # 剧本审核步仍挂载全文：两份拼接与拆分前原文逐字一致。
        return "\n\n".join((
            _read_original(engine / "roundtable-review-protocol.md", route=route),
            _read_original(engine / "roundtable-review.md", route=route),
        ))
    raise RuntimeError("没有这一步剧本")


def load_skill_pack(template=None, context="", stage="P4"):
    repair = _is_repair_context(context)
    route = parse_route(context, stage)      # 先解析：脚本步的原文也要按这条路线渲染槽位
    step = script_step_id(context)
    if step:
        refine = bool(_search(r"精修原文\s*[:：]\s*(1)", context))
        return script_step_pack(step, refine=refine, repair=repair, route=route)
    files = _slice_module().resolve_files(
        route["stage"],
        track=str(route["track"]),
        combat=str(route["combat"]),
        model=str(route["model"]),
        source=str(route["source"]),
        previs=bool(route["previs"]),
        pack=str(route.get("pack") or ""),
    )
    only = str(route["only"] or "")
    if only:
        files = _apply_only(route, files)
        if not files:
            raise RuntimeError("缺少子技能 %s" % only)
    chunks = []
    for relative in files:
        path = SUITE / relative
        if not path.is_file():
            raise RuntimeError("缺少子技能 %s" % relative)
        # 走 suite_original 而不是裸 read_text：正文里的 ``{{slot}}`` 必须按**这条路线**渲染，
        # 否则系统提示词里就会出现没换值的花括号（渲染器对残留是抛，不是静默发出去）。
        chunks.append("# %s\n\n%s" % (relative, suite_original(relative, route=route)))
    if not chunks:
        raise RuntimeError("缺少子技能 %s" % route["stage"])
    pack = "\n\n".join(chunks)
    if repair:
        return _strip_source_banner(pack)
    return pack


_DIRECTOR_FILE = "short-drama-director/SKILL.md"
_DIRECTOR_TEXT = ""
# P1 基线，P2 末删；运行期不再作为数据源。
# 这四张表（含下面的 _ROUTE_FILES）现在只是 golden 基线：`suite_files()` 的清单由路线包
# （config/route_packs.json → pack_resolver.resolve_files(task=…)）装配，每张表只在
# `_static_task_files()` 里被逐位比对一次。真正的数据源是包，比对不过就 RuntimeError。
# 保留常量的原因：`AI/api.py`（drill 面的节点表）与 tests/test_route_packs.py 的 Q3 组仍按
# 常量名引用；等 P2 把消费方挪干净后删表。
LOCK_FILES = (
    "host/意图分析.md",
    "host/意图补充.md",
    "sd-decision-engine/SKILL.md",
    "sd-decision-engine/references/context-mapping.md",
    "sd-decision-engine/references/emotion-anchor-table.md",
    "sd-decision-engine/references/forbidden-zone-whitelist.md",
)
# Story bible and episode planning stay in the skill pack. The script
# generator does not dispatch them.
# SK-03: roundtable-review.md 在此只含写稿侧内容（§1.12 台词七维诊断 +
# 第二三四部分连续性/过桥/深读规则）；五席审核机制在 roundtable-review-protocol.md，
# 仅由 script_step_pack("6") 挂载。路径不可改名：end/stage_runner._SCRIPT_CHAIN
# 按此路径落盘 06-圆桌.md，既有测试也钉住该路径。
SCRIPT_FILES = (
    "sd-script-engine/references/formal-script.md",
    "sd-script-engine/references/dialogue-naturalization.md",
    "short-drama-director/references/dialogue-doctor-7d.md",
    "sd-script-engine/references/roundtable-review.md",
)
BOARD_FILES = ("short-drama-director/references/storyboard-board-lite.md",)
# task=route 今天没有常量表（原写在 suite_files 的字面量里）。抽出来当同一条基线。
_ROUTE_FILES = ("sd-route-engine/SKILL.md",)
# P1 基线表：四条不走阶段的静态清单（= pack_resolver.STAGELESS_TASKS）。运行期数据源是路线包。
_STATIC_BASELINE = {
    "lock": LOCK_FILES,
    "script": SCRIPT_FILES,
    "board": BOARD_FILES,
    "route": _ROUTE_FILES,
}
_BASELINE_SOURCE = {
    "lock": "LOCK_FILES",
    "script": "SCRIPT_FILES",
    "board": "BOARD_FILES",
    "route": "_ROUTE_FILES",
}
_TASK_MARKERS = (
    ("任务：建议修补", "repair"),
    ("任务：立项锁定", "lock"),
    ("任务：赛道分流", "route"),
    ("任务：剧本", "script"),
    ("任务：资产锁定", "asset"),
    ("任务：分镜", "storyboard"),
    ("任务：提示词封装", "feed"),
    ("任务：独立质检", "qc"),
    ("任务：离线看板", "board"),
)
from storyboard_contract import ASSET_FIELD_RULES

def _feed_merge_shape(brief=""):
    from locks import pack_limit

    route = parse_route(brief, "P4")
    model = route.get("model")
    pack_id = route.get("pack")
    limit = pack_limit(locks={"model": model} if model else None)
    ceiling = _route_unit_max(pack_id, model, limit)
    if _pack_shell(pack_id) in _WAN_SHELLS:
        shot_rule = (
            "每个%s单独计时。分镜写成「分镜1（00:00.000-00:08.000）：」，"
            "起止秒在本单元内首尾相接，最后一刀不超过 %s 秒。"
            "不要再写成 [Shot 1] 或 At 00:04.000。"
        ) % (UNIT_NAME, ceiling)
    else:
        shot_rule = (
            "每个%s单独计时。[Shot 1] 不要写时间戳。从 [Shot 2] 起写成 [Shot 2] At 00:04.000, the camera cuts to …，"
            "只在本单元内递增，最后一刀不超过 %s 秒。不要写成 At 00:04.000 [Shot 2]。"
        ) % (UNIT_NAME, ceiling)
    return "\n".join((
        "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
        _MARKDOWN_FIELDS,
        "%s放在 feed（字符串）。不要写 segments 对象，不要写接口 JSON。" % DRAFT_NAME,
        "%s。" % HEADING_RULE,
        shot_rule,
        "这一阶段用不到的字段不要写。",
    ))


class _LazyMergeShape(Mapping):
    """dict 外观的惰性表：**首次取用才构造**，构造时才允许读盘。

    为什么要有这一层：``_MERGE_SHAPE`` 的 ``feed`` 那条要吃路线包
    （``_feed_merge_shape()`` → ``parse_route`` → ``_pack_for_model`` → config/route_packs.json）。
    写在模块级就等于「config 缺失/坏 JSON ⇒ ``import AI.skills.registry`` 直接炸 ⇒
    整个 ``AI/api.py`` 起不来」——把一条路线不可用升级成服务起不来，是本仓库吃过的同型亏
    （output/account-system/code-review-dev-server.md:400「缺 catalog 的回退路径实际不可用」）。
    所以 import 期零读盘，读盘挪到 use 期；**取用时读不到仍然抛 RuntimeError**（不硬编码兜底）。
    """

    def __init__(self, builder):
        self._builder = builder
        self._data = None

    def materialize(self):
        if self._data is None:
            self._data = self._builder()
        return self._data

    def __getitem__(self, key):
        return self.materialize()[key]

    def __iter__(self):
        return iter(self.materialize())

    def __len__(self):
        return len(self.materialize())

    def __repr__(self):
        return repr(self.materialize())


def _build_merge_shape():
    """各任务的汇总骨架。``feed`` 那条依赖路线包，所以整张表只在首次取用时构造。"""
    return {
        "lock": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "只交下一问。phase 是 ask 或 ready。reply 是给用户看的话。",
            "options 是这一问的全部选项。ready 时 options 为空数组，brief 写确认后的简报。",
            "不要替用户选定锁。",
        )),
        "route": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "路线说明放在 text。不要改已经选定的赛道、来源、模型、画幅。",
        )),
        "script": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            _MARKDOWN_FIELDS,
            "正式剧本放在 script。标题放在 title。圆桌意见放在 internal。",
            "这一阶段用不到的字段不要写。",
        )),
        "asset": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            _MARKDOWN_FIELDS,
            _ARRAY_FIELDS,
            "资产提示词放在 image_prompts（字符串）。不要把图块写成数组。",
            "九宫格的【参考场景锁定模式】按模式只贴一档，整句原样保留：模式A写「仅允许摄影机移动。」；模式B写「允许按子区域切换机位与视角。」。「允许按子区域切换机位」必须连续出现。禁止意译、近义改写、拆字、加空格。",
            "这一阶段用不到的字段不要写。",
        )),
        "storyboard": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "不要写 previs。完整分镜只放在 storyboard 字符串。",
            "每一镜以「## S01」单独成行，下面写动作、景别机位、时长、资产。",
            "时长是正文里的整数秒。",
            ASSET_FIELD_RULES,
            "对照表在简报里。名称不要写进资产字段。",
            "shots 不是第二份稿。若提交，id、duration、images 必须和同一镜号正文一致。",
            "不要写段、格、六问、九宫格或预演完成标记。",
            "这一阶段用不到的字段不要写。",
        )),
        "feed": _feed_merge_shape(),
        "qc": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "质检意见放在 text。不要改写剧本、资产、分镜或%s。" % DRAFT_NAME,
        )),
        "board": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "看板说明放在 text。不要写 HTML。",
        )),
        "seam": "\n".join((
            "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
            "分镜衔接放在 seam_ledger。对象是已经封装好的单元，不是分镜镜头。",
            "seam_ledger.entries 的条数必须等于封装单元数，顺序与封装单元相同。不要把多个单元收成更少的段。",
            "每条 shot_id 必须原样照抄封装单元 id，形式是封装单元 N/M，例如封装单元 1/3。不要写成封装单元 1，不要改成 1、2、3，也不要写成 S01。",
            "第一条 d_lock 为 none。其后每条恰好是 1、2、3、4 之一。",
            "每条写 shot_id、prev_id、d_lock、reason、scene_relation、action_continuous、plot_continuous、end_size、start_size、camera_change、tail_croppable、crop_plan、transition、enter_exit。",
            "简报里的 entries 骨架已经按封装单元排好。只填或修改这些槽的值，不要另起包装，不要删行，不要改 shot_id。",
            "start_size 和 end_size 是起镜景别和末镜景别，只能用景别阶梯上的词。不在阶梯上的值要改成阶梯里的词。",
            "不要再写 writing_mode。五种写法是封装策略，不是第二套 D 锁。",
            "video_mode 只能是 first_frame 或 reference。第一个封装单元，以及动作和剧情都不连续的单元，用 reference。动作连续或剧情连续用 first_frame，first_frame_source 为 previous_tail，不带参考图，不带 end_image。不要写 text 或 first_last_frame。一次调用不能混用帧和参考图。不要把段内衔接写进 entries。",
        )),
    }


_MERGE_SHAPE = _LazyMergeShape(_build_merge_shape)


def _merge_shape():
    """``_MERGE_SHAPE`` 的取用入口：拿到那张 dict，同时把读盘留在**首次取用**这一刻。"""
    return _MERGE_SHAPE.materialize()


_H3_FEED_CONTRACT = "\n".join((
    "当前视频模型走万相 3.0。feed 按万相官方公式写，不要再写成 H3 四段英文字段。",
    "feed 字符串必须是简报里的那份骨架，不要在 feed 里面再套一层 JSON，也不要把字段写成 JSON 键。",
    "不要写 summary 或 retention_analysis。",
    "字段名必须单独成行并带冒号，顺序固定：总体描述:、参考素材引用:、分镜:、台词:、音效 / BGM:、风格 / 情绪:、负向清单:。",
    "不要改这些栏名，不要写回 subject_definitions、detailed_description、overall_soundscape、non_diegetic_music。",
    "不要只交第一个单元。缺的单元留着标题、duration、栏名、锁定句和分镜起止秒，正文可以先空着。",
    "只填或修改骨架里的正文。不要改单元标题、duration、栏名、画面风格锁定句或分镜起止秒。",
    "不要使用七段式栏名，也不要写 <d> 或 [Chinese]。台词写成角色说：\"原文\"，无对白写无台词。不要把情绪或情节写进台词行。",
    "负向清单只写官方已有的项，以及用户或锁已经提出的排除：不要字幕、不要水印、不要复杂文字。",
))
_NODE_SHAPE = "\n".join((
    "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
    "只写这些原文要求落到本阶段产物里的内容，放在 text。",
    "有多份原文时，text 里用「## 」加文件路径分节，路径必须与上面的原文路径一致。",
    "不要复述简报，不要照抄原文，不要写这一节点没有的规格。",
))
# One cohort stays within the size of a single large original we already send whole.
COHORT_CHAR_BUDGET = 28000
# A smaller file would cost another full copy of the brief if it opened its own call.
COHORT_TINY_CHARS = 4500
_ORIGINAL_CACHE = {}
_MERGE_DIRECTOR = ""


def suite_task_for(brief):
    """Which collaborative task this brief belongs to. Empty when it stays a single call."""
    text = str(brief or "")
    found = []
    for marker, task in _TASK_MARKERS:
        index = text.find(marker)
        if index >= 0:
            found.append((index, task))
    if not found:
        return ""
    found.sort()
    return found[0][1]


def suite_files(task, brief=""):
    """Originals this task mounts. The director file is not in this list.

    P1 接线：清单的数据源是路线包。``lock|script|board|route`` 这四条静态清单走
    ``pack_resolver.resolve_files(pack, task=…)``（**不传 stage**——静态 task 与 stage 轴互斥，
    resolver 会 PackError），再经 ``to_suite_refs`` 翻回现网形态，结果必须与 P1 基线逐位相等，
    不等即 RuntimeError。``asset|storyboard|feed|qc`` 仍走 ``slice_context.resolve_files``
    （那条路已经由另一处接给 resolver），本函数只负责 pack 与 ``只加载`` 的翻译。
    """
    task = str(task or "")
    if task in _STATIC_BASELINE:
        # 静态清单与 stage / 只加载 无关——照旧直接返回，不看 brief 里的阶段行。
        # brief 只用来取模型行 → pack；没有模型行就走默认路线（wan3-30，同 locks 默认 h3）。
        return _static_task_files(task, parse_route(brief, "")["pack"])
    stage = {"asset": "P2", "storyboard": "P3", "feed": "P4", "qc": "P5"}.get(task)
    if not stage:
        raise RuntimeError("没有这个任务")
    route = parse_route(brief, stage)
    files = _slice_module().resolve_files(
        stage,
        track=str(route["track"]),
        combat=str(route["combat"]),
        model=str(route["model"]),
        source=str(route["source"]),
        previs=bool(route["previs"]),
        pack=str(route.get("pack") or ""),
    )
    only = str(route["only"] or "")
    if only:
        files = _apply_only(route, files)
    if not files:
        raise RuntimeError("这个任务没有原文")
    return files


def director_text():
    global _DIRECTOR_TEXT
    if not _DIRECTOR_TEXT:
        _DIRECTOR_TEXT = _read_original(SUITE / _DIRECTOR_FILE)
    return _DIRECTOR_TEXT


def _director_body_lines():
    text = director_text()
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            text = text[end + 4 :]
    return text.strip().splitlines()


def director_for_merge():
    """Verbatim director chapters. The merge node does not receive this text.

    Specialists already hold the stage originals. The merge node only gets the
    short instruction in ``merge_prompt``. This excerpt stays available for
    measurement: lock rules, the budget law, and the industrial laws, without
    the index tables that only say which file to open.
    """
    global _MERGE_DIRECTOR
    if _MERGE_DIRECTOR:
        return _MERGE_DIRECTOR
    kept = []
    mode = "preamble"
    for line in _director_body_lines():
        if line.startswith("## "):
            if (
                line.startswith("## ★ 使用入口")
                or line.startswith("## 〇、")
                or line.startswith("## 三、")
            ):
                mode = "keep"
            else:
                mode = "skip"
        if mode == "keep" and line.startswith("### 机检维度分组"):
            mode = "table"
            continue
        if mode == "table":
            if line.startswith("**分级处置"):
                mode = "keep"
            else:
                continue
        if mode == "skip":
            continue
        kept.append(line)
    _MERGE_DIRECTOR = "\n".join(kept).strip()
    return _MERGE_DIRECTOR


def _cohort_engine(relative):
    text = str(relative)
    if text.startswith("host/"):
        return "host"
    head, sep, _tail = text.partition("/")
    return head if sep else text


def pack_cohorts(files, budget=COHORT_CHAR_BUDGET):
    """Group originals that share one model call.

    File order stays put. A call breaks when the next original would pass the
    character budget, or when a large original belongs to another engine.
    A short original rides along, because its own call would repeat the brief.
    """
    cohorts = []
    current = []
    size = 0
    engine = ""
    for relative in files:
        body_len = len(suite_original(relative))
        this_engine = _cohort_engine(relative)
        crosses = bool(current) and this_engine != engine and body_len >= COHORT_TINY_CHARS
        overflows = bool(current) and size + body_len > budget
        if crosses or overflows:
            cohorts.append(list(current))
            current = []
            size = 0
        current.append(relative)
        size += body_len
        engine = this_engine
        if size >= budget:
            cohorts.append(list(current))
            current = []
            size = 0
            engine = ""
    if current:
        cohorts.append(list(current))
    return cohorts


def suite_prompt_chars(task, brief):
    """Input characters before and after cohort packing. Partials are not included."""
    files = suite_files(task, brief)
    cohorts = pack_cohorts(files)
    skill = sum(len(suite_original(relative)) for relative in files)
    brief_chars = len(str(brief or ""))
    full_director = len(director_text())
    # The merge node no longer carries the director skill.
    merge_director = 0
    unpacked = skill + brief_chars * (len(files) + 1) + full_director
    packed = skill + brief_chars * (len(cohorts) + 1) + merge_director
    return {
        "files": len(files),
        "cohorts": len(cohorts),
        "calls_before": len(files) + 1,
        "calls_after": len(cohorts) + 1,
        "skill_chars": skill,
        "brief_chars": brief_chars,
        "director_chars": full_director,
        "merge_director_chars": merge_director,
        "unpacked_chars": unpacked,
        "packed_chars": packed,
    }


def _suite_path(relative):
    if str(relative).startswith("host/"):
        return HOST / str(relative)[len("host/") :]
    return SUITE / relative


def suite_original(relative, repair=False, route=None):
    key = (str(relative), bool(repair), _route_key(route))
    cached = _ORIGINAL_CACHE.get(key)
    if cached is not None:
        return cached
    body = _read_original(_suite_path(relative), route=route)
    if repair:
        body = _strip_source_banner(body)
    _ORIGINAL_CACHE[key] = body
    return body


def _route_key(route):
    """缓存键：同一条原文在不同路线下渲染出的数字不是同一份东西。

    不给 route 时用**当前记住的路线**（不是空串）——否则第一条路线渲染出来的槽值会被
    缓存复用到第二条路线上，槽位改造就白做了。
    """
    if not isinstance(route, Mapping):
        return route_context_key()
    return "%s|%s|%s" % (route.get("pack") or "", _slot_stage(route.get("stage")),
                         route.get("total_seconds") or "")


def cohort_prompt(relatives, repair=False, route=None):
    """Full originals for one specialist call. No director and no other cohort."""
    parts = []
    for relative in relatives:
        parts.append("# 本节点原文 %s" % relative)
        parts.append(suite_original(relative, repair=repair, route=route))
    parts.append(_NODE_SHAPE)
    return "\n\n".join(parts)


def skill_node_prompt(relative, repair=False, route=None):
    """Exactly one original. The merge node does not receive this original."""
    return cohort_prompt([relative], repair=repair, route=route)


def _storyboard_merge_shape(brief=""):
    from storyboard_contract import asset_field_rules, known_ids_from_brief

    return "\n".join((
        "整段回复只能是一个 JSON 对象，不要 Markdown 围栏。",
        "不要写 previs。完整分镜只放在 storyboard 字符串。",
        "每一镜以「## S01」单独成行，下面写动作、景别机位、时长、资产。",
        "时长是正文里的整数秒。",
        asset_field_rules(known_ids_from_brief(brief)),
        "对照表在简报里。名称不要写进资产字段。",
        "shots 不是第二份稿。若提交，id、duration、images 必须和同一镜号正文一致。",
        "不要写段、格、六问、九宫格或预演完成标记。",
        "这一阶段用不到的字段不要写。",
    ))


def merge_prompt(task, brief=""):
    """Short merge instruction plus the task's JSON shape. No skill originals."""
    if task == "storyboard":
        shape = _storyboard_merge_shape(brief)
    elif task == "feed":
        shape = _feed_merge_shape(brief)
    else:
        shape = _merge_shape().get(task) or _merge_shape()["script"]
    if task == "feed" and _pack_shell(parse_route(brief, "P4").get("pack")) in _WAN_SHELLS:
        shape = shape + "\n" + _H3_FEED_CONTRACT
    return "\n\n".join((
        "你是汇总节点。各节点已经读过本阶段原文。只根据各节点正文和简报交出这一任务的结果。不要再展开其他原文。",
        shape,
    ))
