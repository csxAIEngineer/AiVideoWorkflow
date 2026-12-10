"""Extensibility layer (P1-P4): unified failures, content-type registry,
single-source subcodes, and capability modules.

Additive by design: legacy gates keep their (bool, str) API and behaviour; new
checks emit structured Failures and register as capabilities. See
docs/architecture-extensibility.md for the migration path.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent


# ---------------------------------------------------------------- P1 failures
@dataclass
class Failure:
    """One structured check failure. owner routes it; fix_hint makes it repairable."""

    owner: str
    code: str
    message: str
    scope: str = ""
    fix_hint: str = ""

    def line(self):
        head = "[%s] %s" % (self.owner, self.code)
        if self.scope:
            head += " · %s" % self.scope
        text = "%s：%s" % (head, self.message)
        if self.fix_hint:
            text += " 修订：%s" % self.fix_hint
        return text


def compose_repair_brief(failures):
    """Group failures by owner into a repair brief. Machine + semantic merge
    automatically, so adding a check never leaves it invisible to repair (RC2)."""
    failures = [f for f in (failures or []) if f is not None]
    if not failures:
        return ""
    owners = []
    for f in failures:
        if f.owner not in owners:
            owners.append(f.owner)
    blocks = []
    for owner in owners:
        lines = [f.line() for f in failures if f.owner == owner]
        blocks.append("负责：%s\n%s" % (owner, "\n".join(lines)))
    return "机检/审查没过。只改点名的条目，原文不要重写。\n" + "\n\n".join(blocks)


# ---------------------------------------------------------------- P2 types
# film type -> skeleton strategy + gate policy. New film type = register here.
FILM_TYPES = {
    "character": {"skeleton": "cast", "require_cast": True},
    "scenery": {"skeleton": "scene", "require_cast": False},
    "product": {"skeleton": "cast", "require_cast": True},
    "vo": {"skeleton": "scene", "require_cast": False},
}


def detect_film_type(characters, props, has_character_dialogue):
    """Classify from parsed signals (no worker imports -> no cycles)."""
    if characters:
        return "character"
    if has_character_dialogue:
        return "character"  # dialogue implies characters even if cast dropped
    if props:
        return "product"
    return "scenery"


# upload reading subject -> wiring target. New subject kind = register here.
UPLOAD_SUBJECTS = {
    "person": {"target": "character", "label": "人物", "keywords": ("人物", "女性", "男性", "女孩", "男孩", "女主", "男主")},
    "animal": {"target": "character", "label": "动物/生物", "keywords": ("猫", "狗", "动物", "生物", "宠物", "怪兽", "拟人")},
    "product": {"target": "prop", "label": "产品/道具", "keywords": ("产品", "包装", "药", "凝胶", "药膏", "瓶", "盒", "载具")},
    "place": {"target": "scene", "label": "场景", "keywords": ("场景", "地点", "风景", "室内", "室外")},
}


def classify_upload_subject(reading):
    text = str(reading or "")
    for kind, spec in UPLOAD_SUBJECTS.items():
        if any(k in text for k in spec["keywords"]):
            return kind
    return "product"


def upload_target(kind):
    return UPLOAD_SUBJECTS.get(kind, UPLOAD_SUBJECTS["product"])["target"]


# ---------------------------------------------------------------- P3 subcodes
# Single source of truth for NEW-layer subcodes. Legacy 99-code block migrates
# later; scripts/gen_subcode_registry.py renders the ext registry from this dict.
# ───────────────────────── 字段名注册表（L1 · 单一真源）─────────────────────────
# 根因见 docs/script-field-label-ambiguity.md：`X：Y` 这一个语法承载四种含义
# （字段行 / 台词 / 旁白画外音 / 时间码 beat），而消歧长期靠**五张各自维护的词表**，
# 内容互不一致（连"封装稿栏名"都写了两遍且各漏一半）。
# 这里把它们收成一份；**匹配语义保持原样**（精确 / 前缀），只统一来源，
# 所以切换到这里的消费者行为不变。
#
# ⚠️ 注册表**不是**这一类误报的修法：字段名是开放集合（简报、锁、技能、模型自己
# 都会引入新的），黑名单在结构上补不完。真正的防线是**位置判定**（L2：台词只在
# 对白栏/台词栏内才算）。新增字段名请登记在这里，但别以为登记就修好了。
#
# ⚠️ 重叠是**如实记录**的，不是笔误：`字幕` 同时是 tech_field 与 narration
# （剧本里它是字幕字段，旁白族里它是合法说话人）。旧代码靠求值顺序才没打架，
# 现在两个谓词都返回 True，调用方自己决定先问哪个——**别再靠顺序隐式消歧**。

# 剧本层字段名：**精确匹配**，永远不是说话人。
SCRIPT_FIELD_NAMES = (
    "情节", "对白", "情绪", "出场", "道具", "角色", "场景", "音效", "动作", "画面",
    "时间", "地点", "备注", "钩子",
    # 资产侧字段（原先只存在于 end/render/prompts.py 的 spoken_lines 跳过表）
    "人物外形锁定", "车辆锁定", "司机锁定", "路面", "配比", "镜头机位", "风格",
    # 简报新引入的字段（实测项目 3d2f7dc06aa7 的简报明文要求写）
    "段缝衔接",
    # 实测项目 073527ea50a0 的两个字段名。注意模型会**改写**字段名
    # （段缝衔接 → 段缝处理），所以登记只是止血，真正的防线是位置判定与 A 案的提示词。
    "段缝处理",
    "视觉基调",
)

# 技术 / 视觉指示字段：**前缀匹配**（带后缀或编号也跳过，如「气泡特效一」「字幕浮现」）。
TECH_FIELD_PREFIXES = (
    "特写", "特效", "字幕", "气泡", "镜头", "画面", "情节", "音效", "动作", "景别",
    "机位", "运镜", "灯光", "剪辑", "转场", "屏显", "标签", "视效", "动画",
    "前景", "背景", "底部", "顶部", "左侧", "右侧", "屏幕", "合规", "遮挡", "小字",
)

# 旁白 / 画外音族：**精确匹配、忽略大小写**，是**合法说话人**（不是字段）。
NARRATION_SPEAKER_NAMES = (
    "旁白", "VO", "V.O.", "字幕", "内心独白", "独白", "画外音", "内心",
)

# 封装稿栏名：**前缀 + 冒号**。原先 hook.py 与 gates.py 各写一份且各漏一半，
# 这里取并集——多认几个栏名只会让"台词栏在哪结束"判得更准，不会吞掉台词
# （台词的说话人不可能叫「时长」「资产」）。
FEED_SECTION_NAMES = (
    "总体描述", "参考素材引用", "分镜", "台词", "音效", "风格", "负向清单",
    "duration", "时长", "资产", "情绪", "出场",
)

# 结构标记不是角色，**不能当说话人**。
# 实测项目 837bddcff9dd：分镜把钩子塞进对白栏写成「对白：钩子：暴雨中，…」，
# 台词解析给出 speaker="钩子"，渲染层于是拼出「钩子在画内开口，口型只跟这一句…[Chinese] …」，
# 一句**场景描述**被当成角色台词念了出来——用户听到的就是一段凭空冒出来的旁白。
STRUCTURAL_SPEAKERS = ("钩子",)

_SCRIPT_FIELD_RE = re.compile(r"^(%s)$" % "|".join(re.escape(n) for n in SCRIPT_FIELD_NAMES))
_TECH_FIELD_RE = re.compile(r"^(%s)" % "|".join(re.escape(n) for n in TECH_FIELD_PREFIXES))
_NARRATION_RE = re.compile(r"^(%s)$" % "|".join(re.escape(n) for n in NARRATION_SPEAKER_NAMES), re.I)
_FEED_SECTION_RE = re.compile(
    r"^(%s)\s*[:：/]" % "|".join(re.escape(n) for n in FEED_SECTION_NAMES), re.I)


def is_script_field(name):
    """剧本层字段名（精确）。是 → 这一行不是台词。"""
    return bool(_SCRIPT_FIELD_RE.match(str(name or "").strip()))


def is_tech_field(name):
    """技术 / 视觉指示字段（前缀）。是 → 这一行不是台词。"""
    return bool(_TECH_FIELD_RE.match(str(name or "").strip()))


def is_narration_speaker(name):
    """旁白 / 画外音族（精确、忽略大小写）。是 → 合法说话人，走 narration 通道。"""
    return bool(_NARRATION_RE.match(str(name or "").strip()))


def is_feed_section(line):
    """这一行是不是封装稿的栏名行（前缀 + 冒号）。"""
    return bool(_FEED_SECTION_RE.match(str(line or "").strip()))


def is_structural_speaker(name):
    """说话人是不是结构标记（钩子）。是 → 这一行不该被当成台词，也不该过机检。"""
    return str(name or "").strip() in STRUCTURAL_SPEAKERS


SUBCODES = {
    "EXT-HOOK-01": {
        "owner": "script",
        "desc": "前10秒钩子缺失：首场>10s 或缺 钩子： 字段或类型不在库",
    },
    "EXT-HOOK-02": {
        "owner": "script",
        "desc": "结构标记被当成说话人：钩子写进了对白栏/台词栏（speaker=钩子），"
                "渲染层会拼出「钩子在画内开口…」，一句场景描述被当台词念成旁白",
    },
    # 封装单元划分四道门（end/packing_gate.py）。owner=feed 是模型自己能改的（下刀位置、
    # 承接手段）；owner=storyboard 是根因在镜头表 —— 那是 L4 escalate 的路由键，
    # 不能由封装层默默拆镜（旧 _split_overlong_shots / _expand_overlong_unit 就是这么做错的）。
    "EXT-PACK-01": {
        "owner": "feed",
        "desc": "G1 时长窗越界：单元Σ不在 [max(路线unit_min,4), 路线unit_max]；单镜自身超上限则转 owner=storyboard",
    },
    "EXT-PACK-02": {
        "owner": "feed",
        "desc": "G2 覆盖与顺序：漏镜/重镜/乱序/越界（顺序错会让时码全乱，故必须整表判红不局部修）",
    },
    "EXT-PACK-03": {
        "owner": "feed",
        "desc": "G3 接续手段：切点未声明①②③④，或在不该用首帧接续处用①（与 caps.continuity/互斥位不相容）",
    },
    "EXT-PACK-04": {
        "owner": "feed",
        "desc": "G4 对白跨单元：一刀把整句台词截成两段",
    },
    "EXT-PACK-05": {
        "owner": "feed",
        "desc": "划分结构错：单元号重复/区间断裂/在切点行写秒数（模型输出契约违规，走 L2 返修）",
    },
    "EXT-PACK-06": {
        "owner": "feed",
        "desc": "路线事实读不到：拒绝裁决并 escalate，绝不用写死常数硬切（那是 P0 前的老行为）",
    },
    # 渲染看门狗（end/render_loop.py 的三处/四处 while True 总时限）。owner=render 是有意的：
    # 这五条码**不路由给任何写稿 worker 返修**——排队、慢渲染、限流、查询链路都不是模型能改的，
    # 能改的只有"再等一轮 / 换路线 / 查网关"这三个人做得了的动作。所以它们进的是停牌文案与
    # run_state 的 wait_subcode，不进 compose_repair_brief 的返修简报。
    "EXT-WAIT-01": {
        "owner": "render",
        "desc": "出片超总时限·厂商还在排队（PENDING/queued）：停牌并留任务号与 poll_url，不重发（时限=路线包 runtime.render_max_wait_s）",
    },
    "EXT-WAIT-02": {
        "owner": "render",
        "desc": "出片超总时限·厂商说在渲染但远慢于实测（happywan-prime @480P 实测 45 秒=260 秒/5 秒=92 秒）：停牌留任务号，提示查厂商侧拥塞，不重发",
    },
    "EXT-WAIT-03": {
        "owner": "render",
        "desc": "出片超总时限·查询拿不到可判断的状态（空/未知，或查询次数触顶）：停牌留任务号与 poll_url，指向查询链路而不是片子本身",
    },
    "EXT-WAIT-04": {
        "owner": "render",
        "desc": "查询被厂商限流（429 / Throttling 族）：退避计入总时限、不烧重试额度、不判失败；文案必须说清是厂商在挡请求，不是内容问题",
    },
    "EXT-WAIT-05": {
        "owner": "render",
        "desc": "本机那几步（拼接/声轨/字幕）超总时限：这一步没有任务号也不再计费，停牌后重跑本机这一步即可",
    },
}


def render_subcode_registry():
    lines = ["<!-- EXT-SUBCODE-Registry:START（唯一计数口径 · 由 gen_subcode_registry.py 生成）-->"]
    lines.append("共 %d 个扩展子码。" % len(SUBCODES))
    for code, spec in SUBCODES.items():
        lines.append("- %s | %s | %s" % (code, spec["owner"], spec["desc"]))
    lines.append("<!-- EXT-SUBCODE-Registry:END -->")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- P4 capabilities
CAPABILITIES = {
    "opening-hook-10s": {
        "reference": "AI/skills/manju-laoli-skill/sd-script-engine/references/opening-hook-10s.md",
        "subcodes": ["EXT-HOOK-01"],
        "tests": ["tests/test_hook_capability.py"],
        "stage": "script",
    },
    # 单元划分裁决权已从 DP 移到写稿模型（P2）：模型只交切点、不交秒数，四道门校验，
    # 四级出口 模型→返修→DP 兜底(留痕)→退回分镜。政策原文见设计稿 §13。
    "packing-four-gates": {
        "reference": "docs/route-pack-skill-schema.md",
        "subcodes": ["EXT-PACK-01", "EXT-PACK-02", "EXT-PACK-03",
                     "EXT-PACK-04", "EXT-PACK-05", "EXT-PACK-06"],
        "tests": ["tests/test_ws3_packing.py", "tests/test_p2_equivalence.py"],
        "stage": "feed",
    },
    # 渲染看门狗（end/render_loop.py）：三处轮询 while True 的总时限来自路线包的
    # ``runtime.render_max_wait_s``；到点是**停牌 + 留任务号**，不是失败、不是重发。
    "render-watchdog": {
        "reference": "docs/route-pack-skill-schema.md",
        "subcodes": ["EXT-WAIT-01", "EXT-WAIT-02", "EXT-WAIT-03",
                     "EXT-WAIT-04", "EXT-WAIT-05"],
        "tests": ["tests/test_watchdog.py"],
        "stage": "render",
    },
}


def validate_capabilities():
    """Every capability must ship reference + tests + registered subcodes."""
    problems = []
    for cid, spec in CAPABILITIES.items():
        ref = ROOT / spec["reference"]
        if not ref.is_file():
            problems.append("%s: reference missing %s" % (cid, spec["reference"]))
        for t in spec["tests"]:
            if not (ROOT / t).is_file():
                problems.append("%s: test missing %s" % (cid, t))
        for code in spec["subcodes"]:
            if code not in SUBCODES:
                problems.append("%s: subcode %s not in SUBCODES" % (cid, code))
    return problems
