"""Pro P0：确认版本 + 剧情权结构规则 + 归属路由。

控制面模块（L2，docs/basic-pro-architecture.md §2）。内核模块（stage_runner /
stage_gates 等）禁止读 mode/tier；tier 判断收敛在这里——stage_runner 只调用
:func:`route_failure` 拿结果，自己不读 project["mode"]、不 import tier。

职责：

* P1 确认版本 —— :func:`confirm` / :func:`current` / :func:`is_current`。
  「已确认剧本」对象 ``{hash, version, source, at}``；正文变即失效，直到再次确认。
  ``current()`` 是纯读，绝不在读取时写盘。
* P3 剧情权结构规则 —— :func:`check`。纯函数，不调模型，只做能离线断言的表面规则。
* P6 归属路由 —— :func:`classify_owner`（启发式文本分类）+ :func:`route_failure`
  （tier 门控）。「剧情权升级」登记成 Pro 独有能力 ``narrative.escalate``。

诚实边界（P3）—— 本模块是**结构规则，不是语义裁判**。它能抓：

* 台词原文（引号或「角色：」行）被删掉或换成另一句；
* 角色名在下游消失，或下游出现剧本没有的角色名（角色名表来自剧本固定行，不来自模型现编）；
* 非剧本动作越权写 ``script`` 键。

它**抓不住**：动机改写、情绪基调漂移、因果对调但句子还在。
**不得**把「结构检查通过」当作「剧情没变」来宣传；开放式语义判断仍是一次模型调用，
不能当门禁。测试 ``test_semantic_rewrite_is_NOT_detected_HONEST_BOUNDARY`` 钉住这条边界。

P6 归属路由的分层裁决（:func:`route_failure`）：
剧情权升级是 Pro 独有能力（``narrative.escalate``）。**Basic 不强制执行剧情权**——这是
速度与故事保真之间的取舍（快出无人值守，退回剧本重写会烧预算且拖慢），**不是保证**。
未分类（unknown）两种模式都**不停门**，只标注「未分类」供审计：关键词启发式对真实机检
报告覆盖不全，若 unknown 就停门，会让 Pro 退化成「人工逐条点头」，反而淹没真正的剧情信号。
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from end.script_review import content_hash
from end.tier import allows, tier_of

VERSION_FILE = "script_version.json"

# 确认版本来源（docs/basic-pro-architecture.md §4 P1）。
SOURCES = ("剧本门", "画布保存", "revise", "重跑")

# 允许写 script 键的动作（P3 规则 (c) 的白名单）。
SCRIPT_WRITE_SOURCES = {"script", "script_revise", "script_gate_confirm"}

# Pro 独有能力：剧情权升级（把越权/未分类失败退回剧本门而非就地重写）。
NARRATIVE_ESCALATE = "narrative.escalate"

# 下游阶段：落盘带 script_version（P2），且可被归属路由升级/停门（P6）。
DOWNSTREAM_STAGES = ("asset", "storyboard", "feed")

_CAST_LINE = re.compile(r"^\s*(?:出场|人物|角色)\s*[:：]\s*(.+?)\s*$")
_ROLE_PATTERN = re.compile(r"（角色[：:]\s*([^）)]+)）")
_ROLE_BULLET = re.compile(r"[·・]\s*([^\s·・（(]+)\s*（角色）")
_SPEAKER_LINE = re.compile(r"^\s*([^\s：:▲#\-*【|>]{1,20}?)\s*[：:]\s*(.+?)\s*$")
_QUOTE = re.compile(r"[「“]([^」”]*)[」”]")

# 字段标签不是台词说话人（与 script_skeleton._FIELD_LABELS 同口径）。
_FIELD_LABELS = {
    "情节", "对白", "情绪", "出场", "道具", "角色", "场景", "音效", "动作",
    "画面", "时间", "地点", "备注", "钩子", "人物", "时长", "画幅", "画风",
}

# 出场名单里的「无角色」占位词，不当作角色名。
_ABSENT = {"", "无", "没有", "无道具", "暂无", "无角色", "无人物",
           "无具体人物", "无实体角色", "旁白", "VO", "OS"}

# 剧情越权是【否决性】信号：只要命中就归 script，不管报告里还混着别的类别。
# 这里只放强信号，不放「人物」「角色名」这类泛词——它们在资产/分镜报告里也大量出现。
_SCRIPT_VETO = re.compile(
    r"台词被|台词原文|台词.*删|剧本台词|因果|结局|动机|情绪基调|越权|剧情权"
)

# P6 归属分类的启发式关键词表（顺序即优先级：越具体越靠前；script 泛词排最后）。
_OWNER_KEYWORDS = (
    ("feed", ("投喂", "H3", "h3", "时长", "图号绑定", "封装", "字幕", "六段",
              "投喂单元", "Seedance", "seedance")),
    ("storyboard", ("分镜", "预演", "六问", "机位", "景别", "镜头", "故事板", "预演故事板")),
    ("asset", ("图块", "资产", "填写槽", "槽位", "16:9", "9:16", "画幅", "音色",
               "声纹", "五官", "格位", "母版", "九宫格", "图号", "图N", "音色速览")),
    ("script", ("台词", "对白", "说话人", "剧情", "剧本", "人物", "角色名")),
)


# ---------------------------------------------------------------- helpers
def _version_path(folder):
    return Path(folder) / VERSION_FILE


def _normalize(text):
    """规范化：去掉所有引号与空白，再比较（表面规则，宁可漏检不改写过的动机）。"""
    body = str(text or "")
    for quote in "「」『』“”‘’\"'":
        body = body.replace(quote, "")
    return re.sub(r"\s+", "", body)


def _dedupe(items):
    seen = []
    for item in items:
        if item and item not in seen:
            seen.append(item)
    return seen


def _clip(text, limit=40):
    body = str(text or "").strip()
    return body if len(body) <= limit else body[:limit] + "…"


def _text_of(downstream):
    """把下游对象（str 或 dict）折叠成纯文本，供结构规则 (a)(b) 比较。"""
    if isinstance(downstream, dict):
        for key in ("feed", "storyboard", "image_prompts", "previs", "script"):
            value = downstream.get(key)
            if value:
                return str(value)
        return json.dumps(downstream, ensure_ascii=False)
    return str(downstream or "")


def _split_cast(value):
    """拆「出场：角色甲、角色乙」；去掉道具段与占位词。"""
    value = str(value or "").split("；")[0]
    value = re.split(r"道具\s*[：:]", value)[0]
    out = []
    for part in re.split(r"[、,，/]", value):
        part = part.strip().strip("，,、。;；（）()")
        if part and part not in _ABSENT and "道具" not in part and "角色" != part:
            out.append(part)
    return out


def _dialogue_texts(script):
    """抽出确认剧本的台词原文（引号内文本 + 「角色：台词」行）。"""
    texts = []
    for line in str(script or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "▲", "-", "*", "【", ">", "|")):
            continue
        for match in _QUOTE.finditer(stripped):
            texts.append(match.group(1))
        match = _SPEAKER_LINE.match(stripped)
        if not match:
            continue
        speaker = match.group(1).strip()
        if speaker in _FIELD_LABELS or speaker in _ABSENT:
            continue
        body = match.group(2).strip()
        if body:
            texts.append(body)
    return texts


def _character_names(text):
    """角色名表：来自固定行（出场/人物/角色：）或下游「图N·名（角色）/（角色：名）」。

    不来自模型现编的任意名词——这样下游的镜头动作描写不会被误判成新角色。
    """
    body = str(text or "")
    names = []
    for line in body.splitlines():
        match = _CAST_LINE.match(line.strip())
        if match:
            names.extend(_split_cast(match.group(1)))
    for match in _ROLE_PATTERN.finditer(body):
        names.extend(_split_cast(match.group(1)))
    for match in _ROLE_BULLET.finditer(body):
        names.append(match.group(1).strip())
    return _dedupe(name for name in names if name)


# ---------------------------------------------------------------- P1 确认版本
def confirm(folder, script_text, source):
    """落一版「已确认剧本」，version 递增，返回对象。source ∈ SOURCES。"""
    folder = Path(folder)
    source = source if source in SOURCES else "剧本门"
    previous = current(folder)
    record = {
        "hash": content_hash(script_text),
        "version": (int(previous.get("version") or 0) + 1) if previous else 1,
        "source": source,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    path = _version_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def current(folder):
    """纯读：读 script_version.json，不存在返回 None。绝不在读时写盘。"""
    path = _version_path(folder)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def is_current(folder, script_text):
    """正文哈希与已确认版本是否一致；不一致 = 版本失效，需重新确认。"""
    confirmed = current(folder)
    if not confirmed:
        return False
    return content_hash(script_text) == str(confirmed.get("hash") or "")


def downstream_version(folder, script_text):
    """下游落盘带的剧本版本标记；与 current() 不符则不标「最新」（current=False）。"""
    confirmed = current(folder)
    if not confirmed:
        return None
    return {
        "hash": str(confirmed.get("hash") or ""),
        "version": int(confirmed.get("version") or 0),
        "current": is_current(folder, script_text),
    }


# ---------------------------------------------------------------- P3 剧情权结构规则
def check(confirmed_script, downstream, write_source):
    """剧情权结构规则（P3）。纯函数，不调模型。

    downstream 可为 str（下游正文）或 dict（待写对象）。三条规则：
      (a) 台词原文（引号 / 「角色：」行）在下游被删掉或换成另一句 → diff。
      (b) 剧本角色名在下游消失，或下游出现剧本没有的角色名 → diff。
      (c) write_source 不是 script/script_revise/script_gate_confirm，
          但待写对象本身含 ``script`` 键 → diff。

    返回 ``{"ok": bool, "escalate": bool, "diffs": [str]}``。命中（diffs 非空）
    即 ``escalate=True``，由调用方退回剧本门。诚实边界见模块 docstring。

    剧本动作（script / script_revise / script_gate_confirm）是改剧本本身，台词和
    角色名有权变化，不受 (a)(b) 约束，直接放行。
    """
    if write_source in SCRIPT_WRITE_SOURCES:
        return {"ok": True, "escalate": False, "diffs": []}
    diffs = []
    downstream_text = _text_of(downstream)
    norm_down = _normalize(downstream_text)

    for text in _dialogue_texts(confirmed_script):
        if _normalize(text) and _normalize(text) not in norm_down:
            diffs.append("台词原文被删除或替换：%s" % _clip(text))

    script_names = _character_names(confirmed_script)
    for name in script_names:
        if name and _normalize(name) not in norm_down:
            diffs.append("角色名在下游消失：%s" % name)
    for name in _character_names(downstream_text):
        if name and name not in script_names:
            diffs.append("下游出现剧本没有的角色名：%s" % name)

    if write_source not in SCRIPT_WRITE_SOURCES:
        if isinstance(downstream, dict) and "script" in downstream:
            diffs.append("越权改写 script 键（write_source=%s）" % (write_source or ""))

    diffs = _dedupe(diffs)
    return {"ok": not diffs, "escalate": bool(diffs), "diffs": diffs}


# ---------------------------------------------------------------- P6 归属路由
def _report_text(report):
    """把结构化失败（Failure 列表）或文本折叠成可展示文本。"""
    if isinstance(report, (list, tuple)):
        parts = []
        for item in report:
            line = getattr(item, "line", None)
            if callable(line):
                parts.append(line())
            elif isinstance(item, dict):
                parts.append(str(item.get("message") or item))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(report or "")


def classify_owner(report):
    """best-effort 归属分类。返回 script|asset|storyboard|feed|unknown。

    两层判据：
      1. 结构化 ``extensibility.Failure`` 列表 → 优先读 ``Failure.owner``：任何一条
         owner=="script" 就是 script（归属交还给产出失败的那一方，不事后猜）。
      2. 文本 → 先扫剧情越权否决信号（_SCRIPT_VETO），命中即 script；否则按
         feed→storyboard→asset→script(泛词) 顺序做关键词命中。

    抓不住：文本里没有关键词、或关键词跨类别的情形仍会落到 unknown（对 unknown 的
    处理由 tier 决定，见 :func:`route_failure`）；结构化列表里 owner 缺失/为空时也
    回落到 unknown。
    """
    if isinstance(report, (list, tuple)):
        owners = []
        for item in report:
            owner = getattr(item, "owner", None)
            if owner is None and isinstance(item, dict):
                owner = item.get("owner")
            if owner:
                owners.append(str(owner))
        if "script" in owners:
            return "script"
        for owner in owners:
            if owner in ("feed", "storyboard", "asset"):
                return owner
        return "unknown"
    text = str(report or "")
    if _SCRIPT_VETO.search(text):
        return "script"
    for owner, keywords in _OWNER_KEYWORDS:
        for keyword in keywords:
            if keyword in text:
                return owner
    return "unknown"


def route_failure(project, current_stage, report):
    """P6 归属路由：tier 门控。stage_runner 只调用本函数拿结果，自己不读 mode。

    裁决（Pro 能力 ``narrative.escalate``，数据驱动）：

      ====================  ====================  ====================
      情形                    Pro（refine）          Basic（fast）
      ====================  ====================  ====================
      owner==script          escalate + stop      维持现状，不升级
        （当前阶段≠script）   （回剧本门）           （无人值守，见模块doc）
      owner==unknown         stop=False；          同 Pro：stop=False；
                             unclassified=True      unclassified=True
                             （只标注，不停门）       （只标注，不停门）
      owner∈asset/         维持现状               维持现状
        storyboard/feed
      ====================  ====================  ====================

    「剧情权升级」是 P6 的真目标：只有 Pro 且报告明确归因剧本时才退回剧本门。
    unknown 不停门——关键词启发式覆盖不全，停门会淹没剧情信号、把 Pro 退化成人工逐条点头。

    返回 ``{"escalate", "stop", "unclassified", "owner", "message"}``。
    """
    owner = classify_owner(report)
    report_text = _report_text(report)
    tier_value = tier_of(project)
    # Pro 独有：剧情类失败退回剧本门（P6 真目标）。Basic 无此能力，不升级。
    if (
        allows(tier_value, NARRATIVE_ESCALATE)
        and owner == "script"
        and current_stage not in ("script",)
    ):
        return {
            "escalate": True, "stop": True, "unclassified": False, "owner": owner,
            "message": (
                "剧情权升级：机检报告归因剧本（%s）。当前 %s 门不就地返修，退回剧本门确认。\n%s"
                % (owner, current_stage, report_text)
            ),
        }
    # 其余（Basic 全部 / Pro 的 asset|storyboard|feed / 两种模式的 unknown）：
    # 维持现状；unknown 只标注「未分类」供审计，不升级、不停门。
    if owner == "unknown":
        return {
            "escalate": False, "stop": False, "unclassified": True, "owner": owner,
            "message": "%s\n[未分类] 归属路由无法判定，维持现有就地返修。" % report_text,
        }
    return {
        "escalate": False, "stop": False, "unclassified": False, "owner": owner,
        "message": report_text,
    }
