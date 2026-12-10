"""P0 测试矩阵 · AI/skills/pack_resolver.py（RoutePack × SkillModule 装配）。

覆盖测试点（任务书编号 + lead 2026-12-09 修订）：
  A 等价性 —— wan3-30 的 resolve_files 与 slice_context.resolve_files(model="h3") 矩阵级相等
  B lint   —— 真实数据基线（未登记壳缺口 0 条）+ 九类注入必须被抓到（tmp 副本 + path=）
  E 数值单源 —— resolve_slots 的三个数与 digest 的稳定性/敏感性
  F fail closed —— 未知 pack、base 不可选、requires 不满足、空结果、未知轴、成环
  G overlay   —— overlay 路径继承 manifest.files 的 shells 标注；壳判定是装配级的
  H 非致命   —— stale_number 告警必须存在（原文写死的数字 vs limits）
  I 能力位   —— first_frame_supported 槽 + 槽值里不许出现模型名
  J 派生事实 —— derive_pack_facts 的边界矩阵（四个派生量已从 pack 数据删除，只由 total 推）
  K 派生残留 —— pack 数据里再出现 caps.seam_gate / caps.unit_is_film / limits.pack_target /
               ui.duration_presets → lint 必须报「派生量残留」
  L packing  —— 块 {prefer,decider,fallback,max_repair,escalate_to,target_override}：
               缺键 / 枚举越界 / model 决策配静默兜底 → 必须红；
               补丁 1：max_repair 是 {fast,refine} 对象——写成标量红，fast 超出 gate_policy 的
               fast-stage-revise.budget.model 也红（数据不许声称跑得到的返修次数）
  M 总时长   —— ui.total_presets（成片总时长）：< unit_seconds[0] 红，> unit_max 只进 hints
  N 能力卡   —— render_capability_card 确定性 / 无模型名 / 无未渲染 {{ / 写出由 total 推的段数与尾段
               （补丁 3：只钉这五条，卡片里「切点/接缝」那套措辞未定，不在断言范围内）
  Q roots    —— 本轮契约：roots 表 + `@<root>/<rel>` 路径语法（Q1 解析 / Q2 fail closed /
               Q4 新 task 边不污染 stage 装配 / Q5 路径存在性一律走 ref_exists / Q6 roots 表进索引）
               Q3（三张静态清单与 task 边的等价）写在 tests/test_route_packs.py

断言以契约为准，不按实现现状放宽；已知会红的用例在 docstring 里写明归因。
风格照 tests/test_clip_limit.py：unittest.TestCase + 模块级常量。
"""

import importlib.util
from pathlib import Path as _TornPath
import inspect
import json
import time
import threading
import os
import re
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKS_PATH = os.path.join(REPO, "config", "route_packs.json")
CATALOG_PATH = os.path.join(REPO, "config", "video_catalog.json")
SKILL_ROOT = os.path.join(REPO, "AI", "skills", "manju-laoli-skill")
RESOLVER = os.path.join(REPO, "pack_resolver.py")
SLICE = os.path.join(SKILL_ROOT, "short-drama-director", "scripts", "slice_context.py")

STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")
TRACKS = ("1", "2", "3")
SOURCES = ("1", "3")
COMBATS = ("none", "R1", "R2", "R3")
PREVIS = (False, True)
# 等价矩阵只跑映射到 stage 的四个 task：lock/script/board/route 是 P1 才转数据的静态清单。
MAPPED_TASKS = ("asset", "storyboard", "feed", "qc")
ALL_TASKS = ("lock", "script", "board", "route") + MAPPED_TASKS
SHELLS = ("wan7", "h3_en4", "seedance7")
WAN_ADAPTER = "short-drama-director/references/wan-adapter.md"
MODEL_ADAPTERS = "short-drama-director/references/model-adapters.md"
OPTIONAL_PACKS = ("wan3-30", "happywan-45", "minih3-15", "seedance-prompts")
# H 组的已知基线（P2.5 之后翻向）：装配面里的路线数字已全部改成槽位或「见本路线能力」，
# **stale_number 必须为 0**。唯一保留的写死秒数是 wan-adapter.md:35 引用万相官方文档的
# 2–30 秒——它行末带 ``<!-- pack:vendor-doc -->``，由解析器显式豁免并出现在 lint_hints 里。
# 写死这两组期望，防后来人把规则删窄（0 条 ≠ 规则没跑）或把豁免当垃圾桶。
EXPECTED_STALE_NUMBER = 0
KNOWN_VENDOR_DOC_EXEMPTION = ("happywan-45", "wan-adapter.md", "35")
STALE_MARKER = "stale_number"

# ---------------------------------------------------------------- 派生量（lead 2026-12-09 契约 1）
# 这四个值**不再是数据**：它们只由 (pack 的 unit_seconds / packing.target_override, total_seconds) 推出来。
# 出处写在键名上，供 K 组逐键注入「残留必须红」。
DERIVED_RESIDUE = (
    ("caps", "seam_gate"),
    ("caps", "unit_is_film"),
    ("limits", "pack_target"),
    ("ui", "duration_presets"),
)
DERIVE_KEYS = ("unit_min", "unit_max", "smart_duration", "pack_target",
               "unit_is_film", "seam_gate", "min_units", "tail_seconds")
SEAM_VALUES = ("none", "multi", "unknown")

# J 组边界矩阵。**期望值是手算出来的字面量**（照契约规则推，不复制实现的表达式）。
# 每行 = (total_seconds, {派生键: 期望值})；unit 边界：wan3-30 = [2,30]，happywan-45 = [2,45]。
#   seam_gate    = none(total<=unit_max) / multi(total>unit_max) / unknown(total 为 None)
#   unit_is_film = total 非 None 且 total<=unit_max
#   min_units    = ceil(total/unit_max)，total 为 None 时不猜
#   pack_target  = target_override ?? min(total, unit_max)（D1）；total 为 None → unit_max。
#                  30 秒片在 45 上限的路线上目标段长必须是 30，写 45 就是教模型给片子注水。
#   tail_seconds = D2：n=min_units；n<=1 → None；total 被 unit_max 整除 → unit_max（两段都是满段）；
#                  否则 total - unit_max*(n-1)。所以 wan3-30@300 是 30（不是旧实现的 270），
#                  happywan-45@90 是 45（不是 0），wan3-30@95 是 5（尾段碎，正是要模型重排的那种）。
DERIVE_MATRIX = {
    "wan3-30": (
        (None, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
                "seam_gate": "unknown", "unit_is_film": False, "min_units": None, "tail_seconds": None}),
        (15, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 15,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        # 回归行：原 pack 把 caps.seam_gate 写死成 "multi"，与「unit_max 就是一条成片」自相矛盾。
        (30, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        (44, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 14}),
        (45, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 15}),
        (46, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 16}),
        # 整除：尾段是满段 30，不是 0。
        (60, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 30}),
        (90, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 3, "tail_seconds": 30}),
        # 尾段只剩 5 秒（< 上限的 1/3）：能力卡必须据此建议重排，而不是把 5 秒的尾巴交出去。
        (95, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 4, "tail_seconds": 5}),
        (300, {"unit_min": 2, "unit_max": 30, "smart_duration": True, "pack_target": 30,
               "seam_gate": "multi", "unit_is_film": False, "min_units": 10, "tail_seconds": 30}),
    ),
    "happywan-45": (
        (None, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
                "seam_gate": "unknown", "unit_is_film": False, "min_units": None, "tail_seconds": None}),
        # D1：30 秒片在 45 上限的路线上，目标段长是 30 而不是 45。
        (15, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 15,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        (30, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 30,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        (44, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 44,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        # 45 == unit_max：一次成片的右端点必须落在 none/True/1（不是 multi）。
        (45, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
              "seam_gate": "none", "unit_is_film": True, "min_units": 1, "tail_seconds": None}),
        # 46 = 越界一格：段数刚跳到 2，尾段只有 1 秒（tail 不是 unit_max 的倍数）。
        (46, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 1}),
        (60, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 15}),
        (90, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 2, "tail_seconds": 45}),
        (95, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
              "seam_gate": "multi", "unit_is_film": False, "min_units": 3, "tail_seconds": 5}),
        (300, {"unit_min": 2, "unit_max": 45, "smart_duration": True, "pack_target": 45,
               "seam_gate": "multi", "unit_is_film": False, "min_units": 7, "tail_seconds": 30}),
    ),
}
# 矩阵里必须出现的 total 取值（契约点名的边界 + D1/D2 的三条实测行）。
DERIVE_TOTALS = (None, 15, 30, 44, 45, 46, 60, 90, 95, 300)

# ---------------------------------------------------------------- packing（lead 契约 5 + 2026-12-09 补丁 1）
PACKING_REQUIRED_KEYS = ("prefer", "decider", "fallback", "max_repair", "escalate_to")
PACKING_ENUMS = {
    "prefer": ("fewest_units", "fill_target", "short_cuts"),
    "decider": ("model", "dp"),
    "fallback": ("dp", "none"),
    "escalate_to": ("storyboard", "feed", "none"),
}
# max_repair 是**对象**不是标量：两个预算各有真源——
#   fast   = config/gate_policy.json 里 fast-stage-revise 的 budget.model（现值 1）
#   refine = end/stage_runner.py 的 REPAIR_LIMIT（现值 3）
# 写成标量就是把「快出改一次」和「返修三轮」混成一个数；fast 超出 gate_policy 给的额度更是说谎。
MAX_REPAIR_KEYS = ("fast", "refine")
MAX_REPAIR_RANGE = (0, 5)
PACKING_TABLE = {
    "base": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
             "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "happywan-45": {"prefer": "fewest_units", "decider": "model", "fallback": "dp",
                    "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "wan3-30": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
                "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "seedance-prompts": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
                         "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "minih3-15": {"prefer": "short_cuts", "decider": "dp", "fallback": "none",
                  "max_repair": {"fast": 0, "refine": 0}, "escalate_to": "none"},
}
GATE_POLICY_PATH = os.path.join(REPO, "config", "gate_policy.json")
# 「会静默改稿」这一类兜底值：decider=model 时不许出现（必须显式升级，不许悄悄夹到上限）。
SILENT_CLAMPS = ("clamp", "truncate", "clip", "pad", "extend")


def gate_policy_fast_budget():
    """config/gate_policy.json 中 id=fast-stage-revise 的 budget.model（不硬编码，真源在数据里）。

    递归找规则 id，位置变了也找得到；找不到就抛——「真源搬家」必须让测试显眼地炸，
    而不是悄悄拿到 None 后把断言放空。
    """
    with open(GATE_POLICY_PATH, encoding="utf-8") as handle:
        policy = json.load(handle)

    def walk(node):
        if isinstance(node, dict):
            if node.get("id") == "fast-stage-revise":
                return node
            for value in node.values():
                found = walk(value)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = walk(value)
                if found is not None:
                    return found
        return None

    rule = walk(policy)
    if rule is None:
        raise AssertionError("config/gate_policy.json 里找不到 id=fast-stage-revise 的规则")
    budget = rule.get("budget") or {}
    if not isinstance(budget.get("model"), int):
        raise AssertionError("fast-stage-revise.budget.model 不是整数：%r" % (budget,))
    return budget["model"]


# ---------------------------------------------------------------- N 能力卡
# 卡片是给大模型读的事实，不许带模型名/厂商名。`max` 单独一条会命中 minimax 与 unit_max_seconds，
# 所以两侧都带 [_a-z0-9] 边界：`minimax` 里的 max 前面是字母 i → 不匹配；`unit_max_seconds` 里的
# max 前面是下划线 → 不匹配；独立的 max / max=30 才算泄漏。
CARD_MODEL_TOKENS = (
    r"(?<![a-z0-9_])h3(?![a-z0-9_])",
    r"(?<![a-z0-9_])h6(?![a-z0-9_])",
    r"(?<![a-z0-9_])wan3(?![a-z0-9_])",
    r"(?<![a-z0-9_])wan(?![a-z0-9_])",
    r"(?<![a-z0-9_])max(?![a-z0-9_])",
    r"minimax",
    r"seedance",
    r"doubao",
    r"(?<![a-z0-9_])qwen(?![a-z0-9_])",
    r"bailian",
    r"happywan",
    r"(?<![a-z0-9_])prime(?![a-z0-9_])",
    r"万相",
    r"即梦",
    r"快乐",
)
# 卡片里「段数」类断言（由 total 推出的 min_units）与「尾段」类断言（tail_seconds）。
# 注意别把「参考视频 ≤10 条」这类素材计数当成段数：段数只认「N 段 / 段数：N / N units」。
CARD_UNIT_COUNT_RES = (
    r"(?<![\d.])(\d{1,3})(?![\d.])\s*(?:段|个段|units?\b)",
    r"(?:段数|最少段数|单元数|拆分段数|需要|至少|预计|拆成|共)\s*[:：=]?\s*(?<![\d.])(\d{1,3})(?![\d.])",
)
CARD_TAIL_RES = (
    r"(?:尾段|尾切片|尾部|剩余|tail)[^\n]{0,40}?(?<![\d.])(\d{1,3})(?![\d.])",
    r"(?<![\d.])(\d{1,3})(?![\d.])[^\n]{0,40}?(?:尾段|尾切片|尾部|剩余|tail)",
)


def _load(name, path):
    """按文件路径加载模块（目录名带连字符，import 不了）。

    Python 3.9 的 @dataclass 在定义时会回查 sys.modules[cls.__module__]，
    所以 exec_module 之前必须登记模块名，否则 RuntimePack 定义直接炸。
    """
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pr = _load("pack_resolver_under_test", RESOLVER)
sc = _load("slice_context_under_test", SLICE)


def _hit(when, axes):
    """契约里的 when 判据：标量=eq、数组=命中即真、空=全轴命中。"""
    if not when:
        return True
    for name, expected in when.items():
        actual = axes.get(name)
        if isinstance(expected, (list, tuple)):
            if actual not in list(expected):
                return False
        elif actual != expected:
            return False
    return True


def _axes(stage, track="1", source="1", combat="none", previs=False, task=None):
    """测试侧的轴归一（与契约同语义）：未知 stage 落 P3，task 缺省由 stage 推。"""
    name = str(stage or "").upper()
    stage_norm = name if name in STAGES else "P3"
    default_task = {"P2": "asset", "P3": "storyboard", "P4": "feed", "P5": "qc"}.get(stage_norm, "")
    return {"stage": stage_norm, "track": str(track), "source": str(source),
            "combat": str(combat or "none").upper(), "previs": bool(previs),
            "client": "pro", "task": str(task) if task else default_task}


class _PacksFixture(unittest.TestCase):
    """把 config/route_packs.json 复制进 tmp 再注入坏数据：load_packs/lint/resolve_* 都支持 path=。"""

    def setUp(self):
        with open(PACKS_PATH, encoding="utf-8") as handle:
            self.real = json.load(handle)
        self.tmp = tempfile.mkdtemp(prefix="route_packs_p0_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real_manifests = json.loads(json.dumps(pr.load_manifests()))
        self.real_load_manifests = pr.load_manifests
        self.addCleanup(setattr, pr, "load_manifests", self.real_load_manifests)

    def clone(self):
        return json.loads(json.dumps(self.real))

    def write(self, doc, name="route_packs.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False)
        return path

    def pack(self, doc, pack_id):
        for item in doc["packs"]:
            if item.get("id") == pack_id:
                return item
        raise AssertionError("route_packs.json 缺 pack：%s" % pack_id)

    def patch_manifests(self, mutate):
        """load_manifests → 「真 manifest 深拷贝 + mutate」，用于注入 requires / files 形态。"""
        table = json.loads(json.dumps(self.real_manifests))
        mutate(table)
        pr.load_manifests = lambda root=None: table
        return table

    @staticmethod
    def unregistered(problems):
        """lint 里「未登记的原文级壳缺口」这一类（stale 是另一类，文案含「已不成立」）。"""
        return [p for p in problems if "shell_gap" in p and "已不成立" not in p]

    @staticmethod
    def stale(problems):
        return [p for p in problems if "shell_gap" in p and "已不成立" in p]

    @staticmethod
    def stale_number(problems):
        """H 组：非致命的「原文写死了会过期的数字」告警。"""
        return [p for p in problems if STALE_MARKER in p]

    @staticmethod
    def red(problems):
        """绿的标准：除 stale_number 之外的一切红项。"""
        return [p for p in problems if STALE_MARKER not in p]

    @staticmethod
    def focus(problems):
        """断言消息里只留红项（上百条 stale_number 噪声会把有用信息冲掉）。"""
        return [p for p in problems if STALE_MARKER not in p]

    @staticmethod
    def residue(problems):
        """K 组：lint 清单里的「派生量残留」这一类。

        文案按契约含「派生」二字（英文实现算 derived），并必须点出键名——所以调用方一律
        再按具体键过滤，避免「有一句派生」就误判成绿。
        """
        return [p for p in problems if "派生" in p or "derived" in p.lower()]

    @staticmethod
    def named(problems, pid, tokens):
        """按包名 + 任一关键字过滤红项（tokens 为候选子串元组）。"""
        out = []
        for problem in problems:
            if pid and pid not in problem:
                continue
            if any(token in problem for token in tokens):
                out.append(problem)
        return out

    def derive(self, pid, total=None, path=None):
        """契约 1 的纯函数。缺失/签名不符都算红，不静默跳过。"""
        if not callable(getattr(pr, "derive_pack_facts", None)):
            self.fail("契约 1：pack_resolver.derive_pack_facts 还没有实现（resolver 未完成）")
        return pr.derive_pack_facts(pid, total_seconds=total, path=path)

    def card(self, pid, total=None, stage="P4", path=None):
        if not callable(getattr(pr, "render_capability_card", None)):
            self.fail("契约 2：pack_resolver.render_capability_card 还没有实现（resolver 未完成）")
        text = pr.render_capability_card(pid, total_seconds=total, stage=stage, path=path)
        self.assertIsInstance(text, str, "%s: 能力卡必须是字符串" % pid)
        return text

    def declared_packing(self, doc, pid, _seen=None):
        """测试侧读「声明态 + inherits 链」的 packing 块（桶内逐键覆写，与 limits 同一合并语义）。

        只用于构造注入，不拿来替代 resolver 的判定。
        """
        seen = _seen or set()
        pack = self.pack(doc, pid)
        parent = pack.get("inherits")
        merged = {}
        if parent and parent not in seen:
            merged.update(self.declared_packing(doc, parent, seen | {pid}))
        merged.update(pack.get("packing") or {})
        return merged

    def gap_stages(self, pack, skill):
        used = set()
        for gap in pack.get("gaps") or []:
            if gap.get("skill") != skill:
                continue
            stage = gap.get("stage")
            if stage is None:
                return set(STAGES)
            used |= set(stage) if isinstance(stage, (list, tuple)) else {str(stage)}
        return used


# ==================================================================== A 等价性


class PackResolverEquivalenceTest(_PacksFixture):

    def slice_files(self, stage, track, source, combat, previs):
        return sc.resolve_files(stage, track=track, combat=combat, model="h3",
                                source=source, previs=previs)

    def modes_fired(self, axes):
        """该轴组合下是否命中 prepend/replace 边——顺序差异唯一被允许的出处。"""
        if not hasattr(self, "_wan_bindings"):
            self._wan_bindings = pr.resolve_pack("wan3-30").bindings
        fired = set()
        for binding in self._wan_bindings:
            mode = str(binding.get("mode") or "append")
            if mode in ("prepend", "replace") and _hit(binding.get("when"), axes):
                fired.add(mode)
        return fired

    def matrix(self):
        for stage in STAGES:
            for track in TRACKS:
                for combat in COMBATS:
                    for source in SOURCES:
                        for previs in PREVIS:
                            yield stage, track, source, combat, previs

    def test_a_equivalence_matrix_set_equality(self):
        """A（最重要）：全轴矩阵 × task → 与 slice_context(h3) 集合相等。"""
        diffs = []
        for stage, track, combat, source, previs in self.matrix():
            want = set(self.slice_files(stage, track, source, combat, previs))
            for task in (None,) + MAPPED_TASKS:
                got = set(pr.resolve_files("wan3-30", stage=stage, track=track, source=source,
                                          combat=combat, previs=previs, task=task))
                if got != want:
                    diffs.append("stage=%s track=%s combat=%s source=%s previs=%s task=%s "
                                 "只出现在 pack=%s / 只出现在 slice=%s"
                                 % (stage, track, source, combat, previs, task,
                                    sorted(got - want), sorted(want - got)))
        self.assertEqual([], diffs, "A 组集合相等被破坏（%d 例）：\n%s" % (len(diffs), "\n".join(diffs[:8])))

    def test_a_equivalence_matrix_order_only_at_prepend_replace(self):
        """A：顺序差异单独收集——只允许出现在 prepend/replace 命中的轴上；其余必须逐位相等。

        task 只决定 route 边挂不挂（不影响既有边的先后），所以顺序矩阵跑 task 缺省值；
        task 的等价性在集合矩阵 test_a_equivalence_matrix_set_equality 里跑。
        """
        drift = []
        for stage, track, combat, source, previs in self.matrix():
            axes = _axes(stage, track, source, combat, previs)
            want = self.slice_files(stage, track, source, combat, previs)
            got = pr.resolve_files("wan3-30", stage=stage, track=track, source=source,
                                   combat=combat, previs=previs)
            if got == want or set(got) != set(want):
                continue          # 集合差由上一个测试负责，这里只看顺序
            if not self.modes_fired(axes):
                drift.append("轴 stage=%s track=%s combat=%s source=%s previs=%s 无 "
                             "prepend/replace 命中：pack=%s slice=%s"
                             % (stage, track, combat, source, previs, got, want))
        self.assertEqual([], drift, "顺序在无 prepend/replace 命中处漂移：\n%s" % "\n".join(drift[:5]))

    def test_a_resolved_paths_exist_under_skill_root(self):
        """A：产物一律是能落到磁盘的原文（非空串、非悬空）。

        Q5 连带改动：存在性走 resolver 的 `ref_exists`，不再自己拼 `SKILL_ROOT/<rel>`——
        roots 语法落地后 `@host/…` 形态的条目只有 API 知道该去哪个根找。裸路径语义不变。
        """
        for stage, track, combat, _source, previs in self.matrix():
            files = pr.resolve_files("wan3-30", stage=stage, track=track, combat=combat, previs=previs)
            self.assertTrue(files, "%s/%s: 空清单" % (stage, combat))
            for rel in files:
                self.assertTrue(rel, "%s: 空串路径" % stage)
                self.assertTrue(ref_exists(rel), "%s %s: 原文不存在 %s" % (stage, combat, rel))

    def test_a_p4_replace_shrinks_the_stage_list(self):
        """A：replace 吞掉同 stage 已装配项 —— P4 的 feed 三件套 + director 三件套只剩引擎 SKILL。"""
        files = pr.resolve_files("wan3-30", stage="P4")
        self.assertEqual(files, self.slice_files("P4", "1", "1", "none", False))
        self.assertEqual(files, [WAN_ADAPTER, "sd-feed-engine/SKILL.md"])

    def test_a_prepend_overlay_only_where_it_hits(self):
        """A：prepend 把路线私有 overlay 置首，且只出现在 when 命中的 stage。"""
        for stage in ("P4", "P5"):
            self.assertEqual(pr.resolve_files("wan3-30", stage=stage)[0], WAN_ADAPTER, stage)
        for stage in ("P0", "P1", "P2", "P3"):
            self.assertNotIn(WAN_ADAPTER, pr.resolve_files("wan3-30", stage=stage), stage)

    def test_a_replace_does_not_eat_later_stages(self):
        """A：replace 只管「同 stage」——order 更大的轴边（70）必须留在收缩之后。"""
        files = pr.resolve_files("wan3-30", stage="P4", combat="R2", track="3")
        self.assertEqual(files[0], WAN_ADAPTER)
        self.assertEqual(files[1], "sd-feed-engine/SKILL.md")
        self.assertIn("sd-combat-engine/SKILL.md", files)
        self.assertIn("sd-jieshuo-engine/SKILL.md", files)
        self.assertLess(files.index("sd-jieshuo-engine/SKILL.md"), files.index("sd-combat-engine/SKILL.md"))

    def test_a_skip_mode_removes_the_gate(self):
        """A：mode=skip 显式下线该门，含它已装配的原文。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-decision-engine", "order": 65, "mode": "skip", "when": {"stage": "P0"}})
        path = self.write(doc)
        files = pr.resolve_files("wan3-30", stage="P0", path=path)
        self.assertEqual([], [f for f in files if f.startswith("sd-decision-engine/")], files)
        self.assertTrue([f for f in files if f.startswith("short-drama-director/")], files)

    def test_a_unknown_stage_fails_loud_instead_of_normalizing(self):
        """A（P1 裁定）：未知 stage 必须**炸**，不再静默落 P3。

        旧行为是 `slice_context.STAGE_FILES.get(stage, P3)` —— 用户从 RPC 传错 stage
        （`AI/api.py:76/126/432` 直接把 `params["stage"]` 传进来）就会被悄悄换成 P3 的原文集，
        这正是本轮要消灭的静默降级族（同 `_clamp_duration` 钳 30、读不到 catalog 就当 Wan）。
        旧行为只在 `_resolve_files_legacy` 里保留，作为 golden 基线与"改了什么"的证据。
        """
        for raw in ("p9", "P7", "P9", "stage-x"):
            with self.subTest(stage=raw):
                self.assertRaises(pr.PackError, pr.resolve_files, "wan3-30", stage=raw)
        # 空值 = 未给，仍走历史兼容位（P1 收口时才随 resolver 一起移除）
        self.assertEqual(self.slice_files("P3", "1", "1", "none", False),
                         list(pr.resolve_files("wan3-30", stage="")))
        # 合法值不受影响（大小写由调用方 normalize，解析器只认 P0–P5）
        self.assertEqual(self.slice_files("P3", "1", "1", "none", False),
                         list(pr.resolve_files("wan3-30", stage="P3")))

    def test_a_extra_axis_values_stay_equivalent(self):
        """A 边界：track 4 / source 2 / combat 小写，两侧都应是「无专属边」。"""
        for track, source, combat in (("4", "2", "none"), ("4", "2", "r1"),
                                      ("1", "2", "R2"), ("2", "4", "none")):
            for stage in ("P0", "P3", "P4"):
                self.assertEqual(
                    set(pr.resolve_files("wan3-30", stage=stage, track=track, source=source, combat=combat)),
                    set(self.slice_files(stage, track, source, combat, False)), (stage, track, combat))

    def test_a_task_axis_is_accepted_for_all_contract_values(self):
        """A：task 轴必须是 resolve_files 的公开参数（缺省由 stage 推）。

        ``lock|script|board|route`` 是不走阶段的静态清单（registry.suite_files 直接返回、
        从不与 stage 合并），所以它们**不接受 stage**：给了必须 PackError，静默混装比炸更坏。
        """
        params = inspect.signature(pr.resolve_files).parameters
        self.assertIn("task", params, "resolve_files 未暴露 task 轴：%s" % list(params))
        self.assertIsNone(params["task"].default)
        for task in ALL_TASKS:
            with self.subTest(task=task):
                if task in pr.STAGELESS_TASKS:
                    self.assertIsInstance(pr.resolve_files("wan3-30", task=task), list)
                    with self.assertRaises(pr.PackError):
                        pr.resolve_files("wan3-30", stage="P0", task=task)
                else:
                    self.assertIsInstance(pr.resolve_files("wan3-30", stage="P0", task=task), list)
        # sd-route-engine 通过 when.task=route 的边挂上（漏挂反馈的回归）
        self.assertIn("sd-route-engine/SKILL.md", pr.resolve_files("wan3-30", task="route"))
        self.assertNotIn("sd-route-engine/SKILL.md", pr.resolve_files("wan3-30", stage="P0"))

    def test_a_inherits_shallow_merge_child_overrides_parent(self):
        """A：inherits 浅合并——子包覆写父包同名字段，父包边仍在前面。"""
        base = pr.resolve_pack("base")
        child = pr.resolve_pack("wan3-30")
        self.assertGreater(len(child.bindings), len(base.bindings))
        self.assertEqual(child.bindings[:len(base.bindings)], base.bindings)
        self.assertEqual(child.limits["unit_seconds"], [2, 30])
        self.assertEqual(base.limits, {})                       # 底座 limits 故意为空
        # O①（契约 1）：原来断言 child.caps["seam_gate"] == "multi"——seam_gate 已从 pack 数据删除，
        # 再读常量就是把派生量当数据。改成验「派生结果 + 数据里确实没有那个键」。
        for bucket, key in (("caps", "seam_gate"), ("caps", "unit_is_film"),
                            ("limits", "pack_target")):
            self.assertNotIn(key, getattr(child, bucket) or {},
                             "%s.%s 是派生量，不该再出现在 pack 数据里" % ("wan3-30", key))
        self.assertEqual("multi", self.derive("wan3-30", 60)["seam_gate"])
        self.assertEqual("none", self.derive("wan3-30", 30)["seam_gate"])

        # base.slots 的 char_* / file_char_max / body_char_max 继承下来（契约的 RuntimePack 不含
        # slots 字段，所以从 resolve_slots 的产物验）
        slots = pr.resolve_slots("wan3-30", stage="P5")
        for name in ("char_soft", "char_hard", "file_char_max", "body_char_max"):
            self.assertIn(name, slots, "底座槽没继承下来：%s" % slots)
        # 子包 limits 覆写父包同名键
        self.assertEqual(pr.resolve_pack("minih3-15").limits["unit_seconds"], [4, 15])

    def test_a_files_key_reference_equals_literal_path(self):
        """A：files 写 manifest 键名与写它指向的字面路径必须产出同一批原文（键名是 P1 的正写）。"""
        table = {}
        for key, value in (self.real_manifests["sd-qc-engine"].get("files") or {}).items():
            table[key] = value["path"] if isinstance(value, dict) else value
        keys = [k for k in ("core", "manual", "ledger") if k in table]
        self.assertEqual(["core", "manual", "ledger"], keys, table)
        by_mode = {}
        for label, entries in (("keys", keys), ("literal", [table[k] for k in keys])):
            doc = self.clone()
            self.pack(doc, "wan3-30")["bindings"].append(
                {"skill": "sd-qc-engine", "order": 61, "when": {"stage": "P4"}, "files": entries})
            by_mode[label] = pr.resolve_files("wan3-30", stage="P4", path=self.write(doc, label + ".json"))
        self.assertEqual(by_mode["literal"], by_mode["keys"])
        self.assertIn("sd-qc-engine/references/machine-check-manual.md", by_mode["keys"])


# ==================================================================== B lint


class PackResolverLintTest(_PacksFixture):

    def test_b_lint_baseline_no_unregistered_shell_gap(self):
        """B②（lead 修订后的绿标准）：未登记壳缺口 0、缺 manifest 0、路径不存在 0，其余只允许 stale_number。

        stale_number 是 H 组的非致命告警（P4 text slot 改造的工作量清单），不计入红项；
        生成的索引是否同步另由 test_b_generated_index_in_sync 管。
        """
        problems = pr.lint()
        import collections

        classes = collections.Counter(p.split(":")[0] for p in problems)
        print("\n[lint] %d 条，分类：%s" % (len(problems), dict(classes)))
        print("[lint] 非 stale_number 项：%s" % (self.red(problems) or "无"))
        self.assertEqual([], self.unregistered(problems), "未登记的 shell_gap：%s" % self.unregistered(problems))
        self.assertEqual([], self.stale(problems), "已失效的缺口登记：%s" % self.stale(problems))
        self.assertEqual([], [p for p in problems if "缺 manifest" in p], "仍有门缺 manifest")
        self.assertEqual([], [p for p in problems if "悬空" in p or "不属于该门" in p],
                         "仍有原文路径不存在")
        self.assertEqual([], [p for p in problems if "装配失败" in p or "槽渲染失败" in p],
                         "仍有装配/槽错误")
        if hasattr(pr, "gap_report"):
            report = pr.gap_report()
            self.assertEqual([], report.get("unregistered"), "gap_report.unregistered 非空")
            self.assertEqual([], report.get("stale"), "gap_report.stale 非空")
        # P2.5 之后：装配面的写死数字已清零（这一条是 P3 上 happywan-45 的准入门）。
        # 唯一被保留的写死秒数是 pack:vendor-doc 豁免的厂商文档引用，必须出现在 hints 里。
        self.assertEqual(EXPECTED_STALE_NUMBER, len(self.stale_number(problems)),
                         "stale_number 不再是 0：%s" % (self.stale_number(problems)[:6],))
        self.assertTrue([h for h in pr.lint_hints() if "pack:vendor-doc" in h],
                        "豁免行没进 lint_hints（口子不许悄悄生效）")
        self.assertEqual([], [p for p in self.red(problems) if "pack-skill-index" not in p],
                         "lint 全量清单：%s" % self.focus(problems))

    def test_b_generated_index_in_sync(self):
        """B 收尾项：docs/schema/pack-skill-index.md 必须由 scripts/gen_pack_skill_index.py 与数据同步。"""
        self.assertEqual([], [p for p in pr.lint() if "pack-skill-index" in p],
                         "生成的索引与数据不同步（跑 python3 scripts/gen_pack_skill_index.py）")

    def test_b_lint_catches_ghost_skill(self):
        """B①：binding 指向不存在的技能门。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-ghost-engine", "order": 45, "when": {"stage": "P4"}, "files": []})
        problems = pr.lint(self.write(doc))
        self.assertTrue([p for p in problems if "sd-ghost-engine" in p], self.focus(problems))

    def test_b_lint_catches_gap_skill_not_path_head(self):
        """B⑩（lead 定契约）：gaps.skill 必须等于 gaps.file 的路径首段。

        缺口主键是 (pack, stage, file)；skill 只是可读性字段。写错成一个没挂该原文的门，
        看起来登记了、其实没消缺口——所以必须红，而不是静默放行。
        """
        doc = self.clone()
        gaps = self.pack(doc, "wan3-30").get("gaps") or []
        self.assertTrue(gaps, "wan3-30 应至少有一条已登记缺口（sd-qc-engine × wan7）")
        gaps[0]["skill"] = "sd-feed-engine"          # file 仍是 sd-qc-engine/... 首段
        problems = pr.lint(self.write(doc))
        self.assertTrue([p for p in problems if "归属门" in p], self.focus(problems))

        doc2 = self.clone()
        del self.pack(doc2, "wan3-30")["gaps"][0]["skill"]
        self.assertTrue([p for p in pr.lint(self.write(doc2)) if "缺 skill" in p],
                        self.focus(pr.lint(self.write(doc2))))

    def test_b_gap_owner_always_path_head_even_for_overlay_files(self):
        """B⑪（lead 定契约）：overlay 挂载的原文，归属门仍取路径首段，与哪条边挂的无关。

        这正是 happywan-45 × short-drama-director/references/wan-adapter.md 的情形——
        它由不带 skill 的 overlay 边挂上，登记缺口时 skill 必须写 short-drama-director。
        """
        for pack_id in ("wan3-30", "happywan-45", "minih3-15", "seedance-prompts"):
            for item in pr.shell_gap_items(pack_id):
                self.assertEqual(item["file"].split("/", 1)[0], item["skill"],
                                 "%s: 缺口归属应取路径首段，实际 %s" % (pack_id, item))
        merged = pr.resolve_pack("happywan-45")
        self.assertTrue(merged.gaps, "happywan-45 应有已登记缺口")
        for gap in merged.gaps:
            self.assertEqual(gap["file"].split("/", 1)[0], gap["skill"],
                             "happywan-45 的缺口登记与归属门不符 %r" % (gap,))

    def test_b_lint_catches_unknown_files_key(self):
        """B②：files 键在该门 manifest 里不存在 → lint 红 + 装配抛。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-feed-engine", "order": 45, "when": {"stage": "P4"}, "files": ["nope_key"]})
        path = self.write(doc)
        self.assertTrue([p for p in pr.lint(path) if "nope_key" in p],
                        self.focus(pr.lint(path)))
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", stage="P4", path=path)

    def test_b_lint_catches_missing_overlay(self):
        """B③：overlay 路径不存在（原文悬空）。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "short-drama-director", "order": 45, "when": {"stage": "P4"}, "files": [],
             "overlay": ["short-drama-director/references/ghost-overlay.md"]})
        problems = pr.lint(self.write(doc))
        self.assertTrue([p for p in problems if "ghost-overlay.md" in p], self.focus(problems))

    def test_b_lint_catches_unsatisfied_requires(self):
        """B④：requires 不满足 → 装配抛 + lint 点名。

        这条同时钉住「lint 必须把 path 透传给内层装配」——否则 tmp 副本里的 requires
        不满足只会以「未知 pack」出现，注入测试就变成假绿（P0 收尾时踩过，已修）。
        """
        doc = self.clone()
        pack = self.pack(doc, "wan3-30")
        pack["limits"]["unit_seconds"] = [2, 3]
        pack["slots"]["unit_max_seconds"] = 3
        path = self.write(doc)
        with self.assertRaises(pr.PackError) as ctx:
            pr.resolve_files("wan3-30", stage="P4", path=path)
        self.assertIn("requires", str(ctx.exception))
        self.assertIn("sd-feed-engine", str(ctx.exception))
        problems = pr.lint(path)
        self.assertTrue([p for p in problems if "requires" in p],
                        "lint 没抓到 tmp 包里的 requires 不满足：%s" % self.focus(problems))

    def test_b_lint_catches_injected_requires_gte_999(self):
        """B④（lead 原样构造）：manifest 注入 requires.unit_max_seconds={gte: 999} → 装不上。"""
        self.patch_manifests(lambda m: m["sd-feed-engine"].__setitem__(
            "requires", {"unit_max_seconds": {"gte": 999}}))
        with self.assertRaises(pr.PackError) as ctx:
            pr.resolve_files("wan3-30", stage="P4")
        self.assertIn("requires", str(ctx.exception))
        self.assertTrue([p for p in pr.lint() if "sd-feed-engine" in p], pr.lint())

    def gap_case(self):
        """挑一条真实的「原文级 shells 与本路线壳不符」的边做注入对象。

        返回 (pack_id, skill, files_key, stage, shell, shells)。找不到原文级 shells 时
        注入一份（sd-qc-engine 的 machine-check-manual），保证这条测试不依赖数据进度。
        """
        for skill, manifest in sorted(self.real_manifests.items()):
            for key, value in sorted((manifest.get("files") or {}).items()):
                if not (isinstance(value, dict) and (value.get("shells") or [])):
                    continue
                shells = [str(s) for s in value["shells"]]
                for pid in OPTIONAL_PACKS:
                    merged = pr.resolve_pack(pid)
                    shell = str(merged.caps.get("shell") or merged.validator.get("key") or "")
                    if shell and shell not in shells:
                        pack = self.pack(self.real, pid)
                        used = self.gap_stages(pack, skill)
                        stage = next((s for s in STAGES if s not in used), None)
                        if stage:
                            return pid, skill, key, stage, shell, shells
        self.patch_manifests(lambda m: m["sd-qc-engine"]["files"].__setitem__(
            "manual", {"path": "sd-qc-engine/references/machine-check-manual.md",
                       "shells": ["seedance7"]}))
        return "wan3-30", "sd-qc-engine", "manual", "P1", "wan7", ["seedance7"]

    def inject_gap_edge(self, doc, pid, skill, key, stage):
        self.pack(doc, pid)["bindings"].append(
            {"skill": skill, "order": 45, "when": {"stage": stage}, "files": [key]})

    def test_b_lint_catches_unregistered_shell_gap(self):
        """B⑤：挂上 shells 不含本路线壳的原文、又没登记 → lint 报 shell_gap。"""
        pid, skill, key, stage, shell, shells = self.gap_case()
        doc = self.clone()
        self.inject_gap_edge(doc, pid, skill, key, stage)
        problems = pr.lint(self.write(doc))
        hits = [p for p in self.unregistered(problems) if skill in p and stage in p and pid in p]
        self.assertTrue(hits, "未登记的原文级壳缺口没被抓到（pack=%s shell=%s ∉ %s=%s stage=%s）：%s"
                        % (pid, shell, key, shells, stage, self.focus(problems)))

    def test_b_lint_shell_gap_clears_after_registration(self):
        """B⑥：同一缺口写进 pack.gaps 后归零（且不会反向变成 stale）。"""
        pid, skill, key, stage, shell, shells = self.gap_case()
        before = self.clone()
        self.inject_gap_edge(before, pid, skill, key, stage)
        self.assertTrue([p for p in self.unregistered(pr.lint(self.write(before, "before.json")))
                         if skill in p and stage in p], "前提不成立：注入后 lint 本来就没报缺口")
        after = json.loads(json.dumps(before))
        self.pack(after, pid).setdefault("gaps", []).append(
            {"skill": skill, "stage": stage, "file": key, "kind": "shell_uncovered",
             "note": "P0 测试注入：验证登记后归零"})
        problems = pr.lint(self.write(after, "after.json"))
        self.assertEqual([], [p for p in self.unregistered(problems) if skill in p and stage in p],
                         "登记后仍报未登记缺口：%s" % self.focus(problems))
        self.assertEqual([], [p for p in self.stale(problems) if skill in p and pid in p],
                         "登记反向造出 stale 过期登记：%s" % self.focus(problems))

    def test_b_lint_catalog_duration_mismatch(self):
        """B⑦ 两条真源一致性：limits.unit_seconds[1] == catalog models[model].duration_max。

        wan3-30 → wan3.0-video = 30；minih3-15 → minimax-h3 = 15。改动任一侧都必须报。
        注：现实现把 catalog 校验挂在 lint(check_catalog=True) 上，默认 lint() 不查——
        这条含糊点已在回报里列出（契约冻结签名只写了 lint(path=None)）。
        """
        catalog = json.load(open(CATALOG_PATH, encoding="utf-8"))
        models = catalog.get("models") or {}
        self.assertEqual(models["wan3.0-video"]["duration_max"], 30)
        self.assertEqual(models["minimax-h3"]["duration_max"], 15)
        for pid, model, high in (("wan3-30", "wan3.0-video", 30), ("minih3-15", "minimax-h3", 15)):
            pack = self.pack(self.real, pid)
            self.assertEqual(pack["protocol"]["model"], model, pid)
            self.assertEqual(pack["limits"]["unit_seconds"][1], high, pid)
            self.assertEqual(models[model]["duration_min"], pack["limits"]["unit_seconds"][0], pid)
        drift = [x for x in pr.lint(check_catalog=True) if "不同源" in x]
        self.assertEqual([], drift, "真实数据里 limits 与 catalog 出现不同源：%s" % drift)

        doc = self.clone()
        pack = self.pack(doc, "wan3-30")
        pack["limits"]["unit_seconds"] = [2, 25]
        pack["slots"]["unit_max_seconds"] = 25
        problems = pr.lint(self.write(doc), check_catalog=True)
        self.assertTrue([p for p in problems if "wan3-30" in p and "duration_max" in p], self.focus(problems))

    def test_b_lint_catalog_missing_entry_is_not_silent(self):
        """B⑦（happywan-45）：catalog 少一条 model → lint 必须点名「未注册」，不许静默通过。

        P3 已把 happywan-45 的 protocol 四条键（bailian / happywan-prime / preview-480 /
        generate-720）注册进 config/video_catalog.json，所以这里先正向确认真实 catalog
        不再报该项，再用**临时 catalog 副本删掉 model** 来验「缺条目一定被抓到」。
        断言强度没降：验的是注入缺陷的捕获能力，不是 catalog 的缺失状态（那条已过时）。
        """
        catalog = json.load(open(CATALOG_PATH, encoding="utf-8"))
        model = self.pack(self.real, "happywan-45")["protocol"]["model"]
        self.assertIn(model, catalog.get("models") or {}, "P3 起 catalog 应当已注册 %r" % model)
        self.assertEqual([], [p for p in pr.lint(check_catalog=True) if "happywan-45" in p],
                         "真实 catalog 仍对 happywan-45 报协议项：%s" % self.focus(pr.lint(check_catalog=True)))

        root = tempfile.mkdtemp(prefix="pack-catalog-")
        self.addCleanup(shutil.rmtree, root, True)
        mutated = json.loads(json.dumps(catalog))
        (mutated.get("models") or {}).pop(model, None)
        path = os.path.join(root, "video_catalog.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(mutated, handle, ensure_ascii=False)

        original = pr.CATALOG_PATH
        pr.CATALOG_PATH = original.__class__(path)          # 同类型构造，不额外引 pathlib
        try:
            problems = pr.lint(check_catalog=True)
        finally:
            pr.CATALOG_PATH = original
        named = [p for p in problems if "happywan-45" in p and model in p]
        self.assertTrue(named, "删掉 catalog 里的 %r 后 lint 没点名：%s" % (model, self.focus(problems)))
        self.assertTrue([p for p in named if "未注册" in p], named)
        self.assertEqual([], [p for p in problems if "不同源" in p and "happywan-45" in p],
                         "缺条目却被当成不同源：%s" % self.focus(problems))

    def test_b_lint_catches_total_preset_below_floor(self):
        """B⑧（O② 改写：契约 4 把 ui.duration_presets 换成「成片总时长」ui.total_presets）。

        原断言是 duration_presets=[30,60] 对 unit_seconds=[2,45] 越界即红——那是「单段上限」语义。
        新语义下 60 完全合法（两条 45 的总长），只有**低于单段下限**才是硬错，所以这里注入 1 秒。
        上界只进 hints，由 M 组 test_m_preset_above_unit_max_is_hint_only 单独钉。
        """
        doc = self.clone()
        pack = self.pack(doc, "happywan-45")
        self.assertEqual(pack["limits"]["unit_seconds"], [2, 45])
        pack.setdefault("ui", {})["total_presets"] = [1, 45]
        problems = pr.lint(self.write(doc))
        self.assertTrue(self.named(self.red(problems), "happywan-45", ("total_presets",)),
                        "低于单段下限的总时长预设没被点名：%s" % self.focus(problems))
        self.assertEqual([], self.named(self.red(pr.lint(self.write(self.clone()))), "",
                                        ("total_presets",)),
                        "真实数据基线不该有 total_presets 红项")

    def test_b_lint_catches_duplicate_pack_id(self):
        """B⑨：pack id 重复 → lint 红，pack_index 直接抛。"""
        doc = self.clone()
        doc["packs"].append(json.loads(json.dumps(self.pack(doc, "wan3-30"))))
        path = self.write(doc)
        dup = [p for p in pr.lint(path) if "重复" in p]
        self.assertTrue(dup, "重复 pack id 未被点名：%s" % self.focus(pr.lint(path)))
        with self.assertRaises(pr.PackError):
            pr.pack_index(path)

    def test_b_manifest_file_object_must_carry_path(self):
        """B（lead 新增）：files 的对象形态缺 path → lint 红，且 resolve_files 不许漏出空串。

        实现侧配套：manifest_files 若把缺 path 的条目读成 ""，就会既不进 gap 判定也不报红；
        这条守住「对象形态必须有 path」的契约（P0 收尾时曾漏，现已修）。
        """
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-qc-engine", "order": 61, "when": {"stage": "P4"}, "files": ["ledger"]})
        path = self.write(doc)
        healthy = pr.resolve_files("wan3-30", stage="P4", path=path)
        self.patch_manifests(lambda m: m["sd-qc-engine"]["files"].__setitem__(
            "ledger", {"shells": ["seedance7"]}))                       # 缺 path
        problems = pr.lint(path)
        self.assertTrue([p for p in problems if "sd-qc-engine" in p and ("path" in p or "ledger" in p)],
                        "manifest.files 对象缺 path 却没让 lint 变红：%s" % self.focus(problems))
        ledger = "sd-qc-engine/references/continuity-ledger.md"
        files = pr.resolve_files("wan3-30", stage="P4", path=path)
        self.assertNotIn("", files, "缺 path 的条目漏成空串：%s" % files)
        self.assertEqual([f for f in healthy if f != ledger], files,
                         "缺 path 的条目应当「装不出原文」，而不是换个路径装：%s vs %s" % (files, healthy))

    def test_b_manifest_file_shells_must_be_enum_array(self):
        """B（lead 新增）：files[*].shells 写成非数组 / 枚举外的值 → lint 必须给出红项。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-qc-engine", "order": 61, "when": {"stage": "P4"}, "files": ["ledger"]})
        path = self.write(doc)
        self.patch_manifests(lambda m: m["sd-qc-engine"]["files"].__setitem__(
            "ledger", {"path": "sd-qc-engine/references/continuity-ledger.md", "shells": "seedance99"}))
        problems = pr.lint(path)
        self.assertTrue([p for p in problems if "seedance99" in p],
                        "shells 写成枚举外的字符串却没有红项：%s" % self.focus(problems))

    def test_b_lint_catches_out_of_gate_literal_path(self):
        """B：binding 用字面路径越过门自述取原文 → 红（门是原文的边界）。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-feed-engine", "order": 61, "when": {"stage": "P4"},
             "files": ["sd-qc-engine/references/continuity-ledger.md"]})
        problems = pr.lint(self.write(doc))
        self.assertTrue([p for p in problems if "不属于该门" in p or "continuity-ledger" in p], self.focus(problems))

    def test_b_lint_hints_are_advisory_not_red(self):
        """B：lint_hints 是提示（如「门级 provides.shells 仅描述」），不得与红项混同。"""
        if not hasattr(pr, "lint_hints"):
            self.skipTest("本版本 pack_resolver 无 lint_hints")
        hints = pr.lint_hints()
        self.assertIsInstance(hints, list)
        self.assertEqual([], [p for p in pr.lint() if p in hints],
                         "提示项被当成红项：%s" % hints)

    def test_b_render_index_lists_packs_and_gates(self):
        """B 附带：render_index 应覆盖每个 pack 与每个门（lint 的 index 校验依赖它）。"""
        text = pr.render_index()
        self.assertIsInstance(text, str)
        for pid in pr.pack_index():
            self.assertIn(pid, text)
        for skill in ("sd-route-engine", "short-drama-director", "sd-qc-engine"):
            self.assertIn(skill, text)


# ==================================================================== E 数值单源 + digest


class PackResolverSlotsDigestTest(_PacksFixture):

    EXPECT_REF_IMAGE = {"wan3-30": 9, "happywan-45": 50, "minih3-15": 9}
    EXPECT_UNIT_MAX = {"wan3-30": 30, "happywan-45": 45, "minih3-15": 15}
    EXPECT_SEAM_MULTI = {"wan3-30": 45, "happywan-45": 60, "minih3-15": 30}

    def test_e_slot_numbers(self):
        """E：三个数值槽的真源值锁死（改一位就该红）；seam_gate 改为走 derive（契约 3）。"""
        for pid in self.EXPECT_REF_IMAGE:
            slots = pr.resolve_slots(pid)
            self.assertEqual(slots["ref_image_max"], self.EXPECT_REF_IMAGE[pid], pid)
            self.assertEqual(slots["unit_max_seconds"], self.EXPECT_UNIT_MAX[pid], pid)
            self.assertEqual(slots["seam_gate"], self.derive(pid, None)["seam_gate"], pid)
            self.assertEqual("unknown", slots["seam_gate"],
                             "%s: 没给 total 时槽里出现了猜出来的段缝判定" % pid)

    def test_e_slot_values_equal_limits_and_caps(self):
        """E：槽值 == limits/caps 原值；binding.slots 覆写也必须同值（杜绝双写漂移）。

        O④（契约 1）：原来还断言 slots.seam_gate == merged.caps.seam_gate；那个键已从数据里删除，
        所以改成「槽值 == derive」+「caps 里不许再留着个键」。
        """
        for pid in self.EXPECT_REF_IMAGE:
            merged = pr.resolve_pack(pid)
            slots = pr.resolve_slots(pid, total_seconds=60)
            self.assertEqual(slots["unit_max_seconds"], merged.limits["unit_seconds"][1], pid)
            self.assertEqual(slots["unit_min_seconds"], merged.limits["unit_seconds"][0], pid)
            self.assertEqual(slots["ref_image_max"], merged.limits["ref"]["image"], pid)
            self.assertNotIn("seam_gate", merged.caps or {}, "%s: caps 里还留着派生量" % pid)
            self.assertEqual(slots["seam_gate"], self.derive(pid, 60)["seam_gate"], pid)
            for stage in STAGES:
                self.assertEqual(pr.resolve_slots(pid, stage)["unit_max_seconds"],
                                 self.EXPECT_UNIT_MAX[pid], (pid, stage))

    def test_e_route_slots_do_not_drift_with_stage(self):
        """E：路线级槽不随 stage 变（seam_gate 只随 total 变，同一 total 下跨 stage 必须恒定）。"""
        for pid in self.EXPECT_REF_IMAGE:
            for name, want in (("ref_image_max", self.EXPECT_REF_IMAGE[pid]),
                               ("unit_max_seconds", self.EXPECT_UNIT_MAX[pid])):
                values = {pr.resolve_slots(pid, stage).get(name) for stage in STAGES}
                self.assertEqual({want}, values, "%s.%s 随 stage 漂移：%s" % (pid, name, values))
            for total in (None, self.EXPECT_SEAM_MULTI[pid]):
                want = self.derive(pid, total)["seam_gate"]
                self.assertIn(want, SEAM_VALUES, "%s: derive 给出了枚举外的 seam_gate" % pid)
                values = {pr.resolve_slots(pid, stage, total_seconds=total).get("seam_gate")
                          for stage in STAGES}
                self.assertEqual({want}, values,
                                 "%s: seam_gate(total=%r) 随 stage 漂移：%s" % (pid, total, values))


    def test_e_validator_args_template_from_same_source(self):
        """E：validator.args 用模板指回 limits，不复制数值。"""
        for pid in self.EXPECT_UNIT_MAX:
            args = self.pack(self.real, pid)["validator"]["args"]
            self.assertEqual(args["min_seconds"], "{{limits.unit_seconds[0]}}", pid)
            self.assertEqual(args["max_seconds"], "{{limits.unit_seconds[1]}}", pid)
            self.assertEqual(args["ref_image_max"], "{{limits.ref.image}}", pid)
            self.assertEqual(args["shell"], "{{validator.key}}", pid)

    def test_e_slot_priority_binding_then_pack_then_manifest(self):
        """E：槽优先级 binding.slots > pack.slots > manifest.from > default。"""
        # 1) binding.slots 覆写 pack.slots（order 61 在 replace(55) 之后，边不会被吞）
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-qc-engine", "order": 61, "when": {"stage": "P4"}, "files": ["core"],
             "slots": {"ref_image_max": 7}})
        self.assertEqual(pr.resolve_slots("wan3-30", path=self.write(doc))["ref_image_max"], 7)
        # 2) 只有 pack.slots
        doc2 = self.clone()
        self.pack(doc2, "wan3-30")["slots"]["ref_image_max"] = 8
        self.assertEqual(pr.resolve_slots("wan3-30", path=self.write(doc2))["ref_image_max"], 8)
        # 3) pack.slots 也拿掉 → 退到 manifest.slots[*].from（limits.ref.image）
        doc3 = self.clone()
        for pack in doc3["packs"]:
            (pack.get("slots") or {}).pop("ref_image_max", None)
            for binding in pack.get("bindings") or []:
                (binding.get("slots") or {}).pop("ref_image_max", None)
        self.assertEqual(pr.resolve_slots("wan3-30", path=self.write(doc3))["ref_image_max"], 9)

    def test_e_slot_without_source_fails_closed(self):
        """E：槽三处来源全断（binding.slots / pack.slots / manifest.from|default 均无）→ PackError。

        O⑥（契约 1/3）：原来这条拿 seam_gate 开刀（抽掉 caps.seam_gate 让它无处可取）。seam_gate
        现在是 total 的派生量，删数据删不掉它，所以改拿真正由数据供养的 unit 槽开刀：它们唯一来源是
        manifest.slots[*].from = limits.unit_seconds[0|1]（pack.slots 只留 unit_min_seconds）。
        抽掉 limits.unit_seconds 必须炸，而不是静默少一个槽。取 P5：该阶段挂着 short-drama-director。
        """
        self.assertIn("unit_max_seconds", pr.resolve_slots("wan3-30", "P5"))   # 前提：正常态有这个槽
        doc = self.clone()
        for pack in doc["packs"]:
            (pack.get("slots") or {}).pop("unit_max_seconds", None)
            (pack.get("limits") or {}).pop("unit_seconds", None)
            for binding in pack.get("bindings") or []:
                (binding.get("slots") or {}).pop("unit_max_seconds", None)
        path = self.write(doc)
        with self.assertRaises(pr.PackError) as ctx:
            pr.resolve_slots("wan3-30", "P5", path=path)
        self.assertRegex(str(ctx.exception), r"unit_(max|min)_seconds", str(ctx.exception))
        # 派生量与数据脱钩：数据里没有 seam_gate 那个键（契约 1 已删），derive/槽 照样给得出。
        clean = self.write(self.clone(), "clean.json")
        self.assertEqual("multi", self.derive("wan3-30", 60, path=clean)["seam_gate"])
        self.assertEqual("multi", pr.resolve_slots("wan3-30", "P5", path=clean,
                                                   total_seconds=60)["seam_gate"])



    def test_e_digest_stable(self):
        """E：同一内容 → 同一 digest；resolve_pack 与 pack_index 两条入口必须相等。"""
        for pid in OPTIONAL_PACKS + ("base",):
            runtime = pr.resolve_pack(pid)
            self.assertEqual(len(runtime.digest), 64, pid)
            self.assertEqual(runtime.digest, pr.digest(runtime), pid)
            self.assertEqual(runtime.digest, pr.digest(pr.pack_index()[pid]), pid)
            self.assertEqual(runtime.digest, pr.resolve_pack(pid).digest, pid)

    def test_e_digest_sensitive_to_bindings(self):
        """E：改 bindings → digest 变；改 status → 不该变（digest = version+bindings+limits+caps）。"""
        import copy as _copy

        for pid in ("wan3-30", "happywan-45"):
            runtime = pr.resolve_pack(pid)
            before = runtime.digest
            probe = _copy.deepcopy(runtime)
            first = dict(probe.bindings[0])
            first["files"] = list(first.get("files") or []) + ["__ghost__.md"]
            probe.bindings[0] = first
            self.assertNotEqual(before, pr.digest(probe), pid)
            untouched = _copy.deepcopy(runtime)
            untouched.status = "deprecated"
            untouched.tier = "free"
            untouched.protocol = {"model": "whatever"}
            self.assertEqual(before, pr.digest(untouched), "%s: digest 混进了边/上限之外的字段" % pid)

    def test_e_digest_sensitive_to_declared_edit(self):
        """E：声明态 dict（带 inherits）就地改 bindings，digest 也必须变。

        归因：实现的 digest 看到 inherits 会按 id 回读磁盘重合并，内存副本的改动被丢弃。
        契约要求「对 bindings 改动敏感」——这条按契约留着，等 resolver 侧定夺。
        """
        declared = json.loads(json.dumps(pr.pack_index()["wan3-30"]))
        before = pr.digest(declared)
        declared["bindings"][0]["files"] = ["sd-feed-engine/SKILL.md",
                                           "short-drama-director/references/segment-splicing.md"]
        self.assertNotEqual(before, pr.digest(declared),
                            "改了 bindings 却 digest 不变：digest 按 id 回读了磁盘文件")

    def test_e_digest_covers_packing(self):
        """E②（lead 第 5 条）：packing 进摘要——改 decider / max_repair 必须翻 digest。

        那块装的是裁决权、兜底、返修预算、升级目标；它们变了，同一条路线的分段行为就变了，
        而 locks.route.digest 是唯一复现抓手。不盖住 = 「同一 digest 跑出两种分法」。
        """
        import copy as _copy

        for pid in ("wan3-30", "happywan-45", "minih3-15"):
            declared = json.loads(json.dumps(pr.pack_index()[pid]))
            before = pr.digest(declared)
            block = declared.get("packing") or {}

            def flip(key, pool):
                return lambda b: b.__setitem__(key, next(v for v in pool if v != block.get(key)))

            def bump_repair(b):
                current = b.get("max_repair") or {}
                b["max_repair"] = {"fast": ((current.get("fast") or 0) + 1) % 6,
                                   "refine": ((current.get("refine") or 0) + 1) % 6}

            mutations = [flip("decider", ("model", "dp")), bump_repair,
                         flip("prefer", ("fewest_units", "fill_target", "short_cuts")),
                         flip("escalate_to", ("storyboard", "feed", "none")),
                         lambda b: b.__setitem__("target_override", 7)]
            for mutate in mutations:
                probe = _copy.deepcopy(declared)
                mutate(probe.setdefault("packing", {}))
                self.assertNotEqual(before, pr.digest(probe),
                                    "%s: 改了 packing（%s）却 digest 不变，摘要没盖住裁决层"
                                    % (pid, json.dumps(probe["packing"], sort_keys=True,
                                                       ensure_ascii=False)[:120]))
            self.assertEqual(before, pr.digest(json.loads(json.dumps(declared))), "%s: 摘要不稳定" % pid)

    def test_e_digest_ignores_project_total(self):
        """E③（lead 第 5 条的「同包必须稳定」）：带 total 的调用不许翻 digest。

        派生层按 total=None 的规范态进摘要，否则同一条路线会因为某次调用手上有没有项目时长
        而给出两个 digest，locks.route.digest 就失去意义。
        """
        base = pr.digest(pr.pack_index()["happywan-45"])
        for total in (None, 30, 60, 300):
            self.assertEqual(base, pr.digest(pr._merged_pack("happywan-45", None, total)),
                             "total=%r 把 digest 翻面了" % total)
        self.assertEqual(base, pr.resolve_pack("happywan-45").digest)

    def test_e_digest_covers_version_limits_caps(self):
        """E：version / limits / caps 变更都要翻 digest（base 无 inherits，直接验声明态）。"""
        declared = json.loads(json.dumps(pr.pack_index()["base"]))
        before = pr.digest(declared)
        self.assertEqual(before, pr.digest(json.loads(json.dumps(declared))))
        for key, value in (("version", 99), ("limits", {"unit_seconds": [1, 1]}),
                           # O⑦：探针载荷原来写 {"seam_gate": "none"}，那是已删除的派生量，
                           # 换成数据自有的能力位，digest 敏感性断言不变。
                           ("caps", {"render_allowed": False}), ("bindings", [])):
            mutated = json.loads(json.dumps(declared))
            mutated[key] = value
            self.assertNotEqual(before, pr.digest(mutated), key)


# ==================================================================== F fail closed


class PackResolverFailClosedTest(_PacksFixture):

    def test_f_unknown_pack_id(self):
        """F：未知 pack id → PackError（不许返回空表糊弄过去）。"""
        for name, call in (("resolve_files", lambda: pr.resolve_files("no-such-pack")),
                           ("resolve_slots", lambda: pr.resolve_slots("no-such-pack")),
                           ("resolve_pack", lambda: pr.resolve_pack("no-such-pack")),
                           ("pack_for_locks", lambda: pr.pack_for_locks({"model": "no-such-pack"}))):
            with self.assertRaises(pr.PackError, msg=name):
                call()

    def test_f_status_base_pack_not_selectable(self):
        """F：status=base 的包不可被选、requires 不求值。

        用 tmp 注入第二个 base 包验通用规则。底座自身（id=="base"）实现留了例外给 lint 装配
        边表用——契约没写明它算不算「可选」，这条含糊点已进回报。
        """
        doc = self.clone()
        shadow = json.loads(json.dumps(self.pack(doc, "wan3-30")))
        shadow["id"] = "shadow-base"
        shadow["status"] = "base"
        shadow["inherits"] = "base"
        doc["packs"].append(shadow)
        path = self.write(doc)
        with self.assertRaises(pr.PackError) as ctx:
            pr.resolve_files("shadow-base", stage="P4", path=path)
        self.assertIn("base", str(ctx.exception))
        with self.assertRaises(pr.PackError) as ctx2:
            pr.resolve_slots("shadow-base", path=path)
        self.assertIn("base", str(ctx2.exception))

    def test_f_base_requires_are_not_evaluated(self):
        """F：base 的 limits 故意为空，requires 只在完整路线上判（不许把底座判死）。"""
        self.patch_manifests(lambda m: m["sd-feed-engine"].__setitem__(
            "requires", {"unit_max_seconds": {"gte": 999}}))
        files = pr.resolve_files("base", stage="P4")
        self.assertTrue([f for f in files if f.startswith("sd-feed-engine/")], files)
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", stage="P4")

    def test_f_requires_unknown_fact_key(self):
        """F：requires 引用了 pack 里不存在的事实名 → PackError（不是「当不满足」，更不是跳过）。"""
        self.patch_manifests(lambda m: m["sd-feed-engine"].__setitem__(
            "requires", {"no_such_capability": {"exists": True}}))
        with self.assertRaises(pr.PackError) as ctx:
            pr.resolve_files("wan3-30", stage="P4")
        self.assertIn("no_such_capability", str(ctx.exception))

    def test_f_requires_operator_set(self):
        """F：requires 谓词 op ∈ eq/in/gt/gte/lt/lte/exists/not；未知 op 一律不满足（fail closed）。"""
        cases = (({"eq": 30}, True), ({"eq": 31}, False), ({"in": [15, 30]}, True),
                 ({"in": [15]}, False), ({"gt": 20}, True), ({"gt": 30}, False),
                 ({"gte": 30}, True), ({"lt": 30}, False), ({"lte": 30}, True),
                 ({"exists": True}, True), ({"exists": False}, False),
                 ({"not": {"lt": 30}}, True), ({"not": {"gte": 30}}, False),
                 ({"between": [1, 2]}, False))
        for cond, ok in cases:
            with self.subTest(cond=cond):
                self.patch_manifests(lambda m, c=cond: m["sd-feed-engine"].__setitem__(
                    "requires", {"unit_max_seconds": c}))
                if ok:
                    self.assertTrue(pr.resolve_files("wan3-30", stage="P4"))
                else:
                    with self.assertRaises(pr.PackError):
                        pr.resolve_files("wan3-30", stage="P4")

    def test_f_unknown_axis_in_when(self):
        """F：when 写未知轴 → 抛（拼错的边比报错更坏：静默不命中）。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-feed-engine", "order": 61, "when": {"model": "h3"}, "files": ["core"]})
        path = self.write(doc)
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", stage="P4", path=path)
        self.assertTrue([p for p in pr.lint(path) if "model" in p], pr.lint(path))

    def test_f_bad_when_value_domain_is_red(self):
        """F：when 值拼错（stage P9 / combat R9 / task nofeed）→ lint 红，不许静默死边。"""
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"skill": "sd-feed-engine", "order": 61, "when": {"stage": "P9"}, "files": ["core"]})
        doc2 = self.clone()
        self.pack(doc2, "wan3-30")["bindings"].append(
            {"skill": "sd-feed-engine", "order": 61, "when": {"task": "nofeed"}, "files": ["core"]})
        for doc_bad, token in ((doc, "P9"), (doc2, "nofeed")):
            problems = pr.lint(self.write(doc_bad, "%s.json" % token))
            self.assertTrue([p for p in problems if token in p], (token, self.focus(problems)))

    def test_f_empty_result_is_a_design_choice(self):
        """F：一边都不命中时 resolve_files 返回空列表（不抛）。

        实现约定：装配层不做非空断言，空清单交给 lint 的「装不出任何原文」兜住真实路线。
        TODO(P2)：接线后决定空清单是否升级为 PackError——AI/skills/registry.suite_files
        现在会把空清单直接投喂出去，届时这个测试应改成 assertRaises。
        """
        doc = self.clone()
        self.pack(doc, "base")["bindings"] = []
        doc["packs"].append({"id": "empty-pack", "version": 1, "status": "active",
                             "inherits": "base", "clients": ["pro"], "tier": "paid",
                             "limits": {"unit_seconds": [2, 30], "ref": {"image": 9}},
                             # O⑧（契约 1）：合成包不再写 caps.seam_gate / slots.seam_gate——
                             # 那两个键是派生量，写进数据就会撞上 K 组的「派生量残留」。
                             "caps": {"shell": "wan7"},
                             "slots": {"unit_max_seconds": 30, "unit_min_seconds": 2,
                                       "ref_image_max": 9},
                             "packing": json.loads(json.dumps(PACKING_TABLE["wan3-30"])),
                             "protocol": {"platform": "qwen", "model": "wan3.0-video"},
                             "validator": {"key": "wan7"}, "ui": {}, "cost": {},
                             "bindings": [{"skill": "sd-feed-engine", "order": 5,
                                           "when": {"stage": "P0"}, "files": ["core"]}]})
        path = self.write(doc)
        self.assertEqual([], pr.resolve_files("empty-pack", stage="P4", path=path))
        self.assertIsInstance(pr.resolve_slots("empty-pack", path=path), dict)
        # lint 必须是装配级扫描（且把 path 透传给内层 resolve_files），否则这条只会以
        # 「未知 pack」出现，注入测试就成了假绿——所以「装不出任何原文」这句要单独钉。
        problems = pr.lint(path)
        self.assertTrue([p for p in problems if "empty-pack" in p and "装不出任何原文" in p],
                        "空清单没被 lint 点名：%s" % self.focus(problems))

    def test_f_unreadable_data_fails_closed(self):
        """F：数据源缺失/坏 JSON → 抛，不返回空表。"""
        missing = os.path.join(self.tmp, "nope.json")
        with self.assertRaises(pr.PackError):
            pr.load_packs(missing)
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        with self.assertRaises(pr.PackError):
            pr.load_packs(bad)
        problems = pr.lint(bad)
        self.assertEqual(1, len(problems), self.focus(problems))
        self.assertIn("合法 JSON", problems[0])

    def test_f_inherit_cycle_and_unknown_parent(self):
        """F：inherits 成环 / 指向未知包 → PackError。"""
        doc = self.clone()
        a = json.loads(json.dumps(self.pack(doc, "wan3-30")))
        a["id"], a["inherits"] = "pack-a", "pack-b"
        b = json.loads(json.dumps(a))
        b["id"], b["inherits"] = "pack-b", "pack-a"
        doc["packs"].extend([a, b])
        path = self.write(doc)
        with self.assertRaises(pr.PackError):
            pr.resolve_files("pack-a", stage="P4", path=path)
        doc2 = self.clone()
        self.pack(doc2, "wan3-30")["inherits"] = "no-such-parent"
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", stage="P4", path=self.write(doc2))

    def test_f_rejects_non_dict_pack_entry(self):
        """F：packs 里混进非对象条目 → 必须被点名（load_packs 抛 或 lint 红，二者其一）。

        机制不限定：`load_packs` 现在选择「过滤掉非对象条目」的优雅降级，那 lint 就得把
        少掉的包报出来——静默吞掉等于让一条路线凭空消失。
        """
        doc = self.clone()
        doc["packs"].append("just-a-string")
        path = self.write(doc)
        try:
            problems = [p for p in pr.lint(path) if "pack-skill-index" not in p]
        except pr.PackError:
            return
        self.assertTrue(problems, "非对象 pack 条目被静默丢弃：lint=%s" % pr.lint(path))


# ==================================================================== G overlay 壳标注


class PackResolverOverlayShellTest(_PacksFixture):
    """G（lead 新增）：overlay 路径也参与原文级壳判定——它在 manifest.files 里被标过 shells，
    装配时就继承那份标注；同时壳判定必须是装配级的（被 replace 吞掉的边不再判）。
    """

    def point_overlay_at(self, doc, pid, rel, key="wan7"):
        pack = self.pack(doc, pid)
        for binding in pack.get("bindings") or []:
            if binding.get("mode") == "prepend":
                binding["overlay"] = [rel]
                return binding
        binding = {"order": 90, "mode": "prepend", "when": {"stage": ["P4", "P5"]},
                   "files": [], "overlay": [rel]}
        pack.setdefault("bindings", []).append(binding)
        return binding

    def test_g_matching_shell_overlay_is_quiet(self):
        """G 反向：wan7 路线挂标了 ["wan7"] 的 wan-adapter.md → 不报缺口。"""
        rel = (self.real_manifests["short-drama-director"]["files"].get("wan7") or {})
        shells = [str(s) for s in (rel.get("shells") or [])] if isinstance(rel, dict) else []
        self.assertEqual(["wan7"], shells, "前提不成立：manifest 没给 wan-adapter.md 标 shells")
        doc = self.clone()
        self.point_overlay_at(doc, "happywan-45", WAN_ADAPTER)
        problems = pr.lint(self.write(doc, "match.json"))
        self.assertEqual([], [p for p in self.unregistered(problems) if "wan-adapter" in p], self.focus(problems))

    def test_g_foreign_shell_overlay_reports_gap(self):
        """G：同一份 overlay 挂到壳不符的路线（seedance-prompts=seedance7）→ 必须报 shell_gap。"""
        doc = self.clone()
        self.point_overlay_at(doc, "seedance-prompts", WAN_ADAPTER)
        problems = pr.lint(self.write(doc, "foreign.json"))
        hits = [p for p in self.unregistered(problems)
                if "seedance-prompts" in p and "wan-adapter" in p]
        self.assertTrue(hits, "overlay 没继承 manifest 的 shells 标注（红项：%s）" % self.focus(problems))
        self.assertTrue([p for p in hits if "shells=wan7" in p and "seedance7" in p],
                        "缺口文案没带上原文 shells 与路线壳：%s" % hits)
        # 登记之后归零（与 B⑥ 同一口径）。overlay 边不带 skill，登记键的 skill 该填门名还是空串
        # 契约没写——三种写法都试，能归零即可（含糊点已回报）。
        cleared = None
        for index, variant in enumerate(({"skill": "short-drama-director"}, {"skill": ""}, {})):
            probe = json.loads(json.dumps(doc))
            entry = {"stage": ["P4", "P5"], "file": WAN_ADAPTER, "kind": "shell_uncovered",
                     "note": "P0 测试注入：overlay 缺口登记"}
            entry.update(variant)
            self.pack(probe, "seedance-prompts").setdefault("gaps", []).append(entry)
            after = pr.lint(self.write(probe, "registered-%d.json" % index))
            if not [p for p in self.unregistered(after)
                    if "seedance-prompts" in p and "wan-adapter" in p]:
                cleared = variant
                self.assertEqual([], [p for p in self.stale(after) if "wan-adapter" in p],
                                 "登记反而变成过期登记：%s" % self.focus(after))
                break
        self.assertIsNotNone(cleared, "三种登记写法都消不掉 overlay 缺口（skill=门名 / 空串 / 不带 skill）")

    def test_g_gap_scan_is_assembly_level(self):
        """G（lead 回归项）：被 replace 吞掉的边不该再判壳——model-adapters.md 只标 seedance7。"""
        files = pr.resolve_files("wan3-30", stage="P4")
        self.assertNotIn(MODEL_ADAPTERS, files, "replace 没吞掉 model-adapters.md：%s" % files)
        problems = pr.lint()
        self.assertEqual([], [p for p in self.unregistered(problems) if "model-adapters" in p],
                         "lint 对已被收缩的边报了壳缺口：%s" % self.focus(problems))

    def test_g_manifest_shell_annotation_present_on_two_adapter_files(self):
        """G 前提：两份适配层原文的 shells 标注是真实数据（壳判定有料可判）。"""
        table = self.real_manifests["short-drama-director"]["files"]
        forms = {key: value for key, value in table.items() if isinstance(value, dict)}
        self.assertIn("wan7", forms)
        self.assertIn("adapters", forms)
        self.assertEqual(["wan7"], [str(s) for s in forms["wan7"]["shells"]])
        self.assertEqual(["seedance7"], [str(s) for s in forms["adapters"]["shells"]])


# ==================================================================== H stale_number


class PackResolverStaleNumberTest(_PacksFixture):
    """H（P2.5 翻向）：装配面的写死数字必须清零；唯一残留是显式豁免的厂商文档引用值。

    本组原来是 P4「text slot 改造」的工作量清单（现网报过 124 条）。改造完成后
    **清零是 P3 上线 happywan-45 的准入门**，所以这里反过来钉：
      * 真实数据 stale_number = 0（正文要么删了双写、要么用 ``{{slot}}``）；
      * 规则本身没被删窄（用注入的原文证明它还在抓、且读的是 limits）；
      * 被 ``pack:vendor-doc`` 豁免的行必须出现在 ``lint_hints``，不能悄悄消失。
    """

    def test_h_stale_number_is_clean_after_the_slot_migration(self):
        """H：装配面 stale_number 必须为 0（这是 P3 准入门，不是理想值）。"""
        problems = pr.lint()
        stale = self.stale_number(problems)
        print("\n[stale_number] 共 %d 条（期望 %d）" % (len(stale), EXPECTED_STALE_NUMBER))
        self.assertEqual(EXPECTED_STALE_NUMBER, len(stale),
                         "装配进去的原文又出现了与本包 limits 打架的写死数字：%s" % (stale[:8],))

    def test_h_vendor_doc_exemption_is_skipped_but_visible(self):
        """H：wan-adapter.md:35 的厂商文档值不再算 stale，但必须在 hints 里点名。"""
        pid, needle, at = KNOWN_VENDOR_DOC_EXEMPTION
        marks = pr.vendor_doc_lines()
        hit = [m for m in marks
               if m["pack"] == pid and needle in m["file"] and m["line"] == int(at)]
        self.assertTrue(hit, "豁免行没被登记（stale 归零可能是假绿）：%s" % (marks,))
        hint = [h for h in pr.lint_hints() if "pack:vendor-doc" in h]
        self.assertTrue(hint, "lint_hints 里没有豁免提示（口子必须看得见）：%s" % pr.lint_hints())
        self.assertIn("%s:%s" % (hit[0]["file"], at), hint[0])
        self.assertEqual([], self.stale_number(pr.lint()))

    def test_h_rule_still_catches_a_hardcoded_number(self):
        """H：规则没被删窄——现网形态的写死断言照样取值，豁免标记精确到行。"""
        line = "| 时长 | 单段不超过 77 秒 |"
        self.assertEqual([77], pr._unit_claims(line), "扫描器不再认「单段不超过 N 秒」")
        self.assertFalse(pr._is_vendor_doc(line), "没标记的行被误豁免")
        self.assertTrue(pr._is_vendor_doc(line + " <!-- pack:vendor-doc -->"), "豁免标记没被认")

    def test_h_stale_number_follows_limits_change(self):
        """H：改成 [2,60] 之后告警文案里的数字要跟着变（规则读的是 limits，不是写死 30/45）。

        载体就是那条被豁免的厂商引用行：**豁免只关那一行、不关规则**——把标记摘掉后，
        同一个 2–30 秒在 [2,60] 的包上必须重新变成 stale，且文案里的 limits 跟着变成 [2, 60]。
        """
        doc = self.clone()
        pack = self.pack(doc, "happywan-45")
        pack["limits"]["unit_seconds"] = [2, 60]
        pack["slots"]["unit_max_seconds"] = 60
        # O⑨：原来这里顺手写 pack["ui"]["duration_presets"]=[45,60]；那个键已改名成
        # ui.total_presets（成片总时长），留着就会撞 K 组的残留红项，与 H 组无关，删。
        path = self.write(doc)
        line = pr.ref_text(WAN_ADAPTER).splitlines()[34]
        self.assertTrue(pr._is_vendor_doc(line), "前提不成立：wan-adapter.md:35 已不带豁免标记")
        # ① 带标记：整条包扫不到 wan-adapter 的 stale（豁免生效）
        self.assertEqual([], [x for x in pr.stale_number_items(path) if WAN_ADAPTER in x["file"]],
                         "豁免行仍被扫出来（口子没生效）")
        # ② 摘掉标记：同一条必须重新报警，且报的是新 limits
        real = pr._is_vendor_doc
        pr._is_vendor_doc = lambda line: False
        try:
            hits = [x for x in pr.stale_number_items(path) if WAN_ADAPTER in x["file"]]
        finally:
            pr._is_vendor_doc = real
        self.assertTrue(hits, "limits 改了告警却没跟着变（或规则被删窄）：%s"
                        % [x["file"] for x in pr.stale_number_items(path)])
        self.assertEqual([2, 60], list(hits[0]["limits"]), "告警文案里的 limits 不是新包值：%r" % hits[0])
        self.assertTrue(30 in (hits[0]["written"] if isinstance(hits[0]["written"], list)
                               else [hits[0]["written"]]), "被点名的写死秒数不是 30：%r" % hits[0])


# ==================================================================== I 布尔槽与槽值纯净


class PackResolverCapabilitySlotTest(_PacksFixture):
    """I（lead 新增）：first_frame_supported 是能力位，值来自 caps.continuity.first_frame；
    任何槽值都不许存模型名/路线名（伪解耦的常见形态）。
    """

    EXPECT_FIRST_FRAME = {"wan3-30": True, "happywan-45": True, "minih3-15": True}
    MODEL_TOKENS = (r"(?<![a-z0-9])h3(?![a-z0-9])", r"(?<![a-z0-9])wan3(?![a-z0-9])",
                    r"(?<![a-z0-9])wan(?![a-z0-9])", r"minimax", r"seedance", r"万相", r"即梦")

    def test_i_first_frame_supported_slot(self):
        """I：路线级能力位 first_frame_supported 存在且等于 caps.continuity.first_frame。"""
        for pid in OPTIONAL_PACKS:
            with self.subTest(pack=pid):
                slots = pr.resolve_slots(pid)
                self.assertIn("first_frame_supported", slots,
                              "槽表缺能力位 first_frame_supported：%s" % sorted(slots))
                want = bool(pr.resolve_pack(pid).caps["continuity"]["first_frame"])
                value = slots["first_frame_supported"]
                self.assertIsInstance(value, bool, "%s: 能力位必须是布尔，实际 %r" % (pid, value))
                self.assertEqual(want, value, pid)
                if pid in self.EXPECT_FIRST_FRAME:
                    self.assertEqual(self.EXPECT_FIRST_FRAME[pid], value, pid)

    def test_i_no_slot_value_carries_model_token(self):
        """I：任何包的任何槽值里都不出现模型名（能力位存路线名 = 伪解耦）。"""
        import re as _re

        offenders = []
        for pid in OPTIONAL_PACKS + ("base",):
            for stage in STAGES:
                for name, value in pr.resolve_slots(pid, stage).items():
                    text = ("%s %s" % (name, value)).lower()
                    for token in self.MODEL_TOKENS:
                        if _re.search(token, text):
                            offenders.append("%s/%s slot %s=%r 命中 %s" % (pid, stage, name, value, token))
        self.assertEqual([], offenders, "槽里混进模型名：%s" % offenders)

    def test_i_slot_table_is_typed_scalars(self):
        """I：槽表只放标量（int/str/bool），别把 dict/list 塞进 prompt 模板。"""
        for pid in OPTIONAL_PACKS:
            for stage in STAGES:
                for name, value in pr.resolve_slots(pid, stage).items():
                    self.assertIsInstance(value, (int, str, bool, float),
                                          "%s/%s: 槽 %s 类型 %r" % (pid, stage, name, type(value)))
                    if isinstance(value, str):
                        self.assertTrue(value.strip(), "%s/%s: 槽 %s 是空串" % (pid, stage, name))


# ==================================================================== J 派生事实边界矩阵


class PackResolverDerivedFactsTest(_PacksFixture):
    """J（本轮最重要）：四个派生量的唯一出处是 derive_pack_facts，边界一格不差。

    期望值是我按契约规则**手算后写死**在模块级 DERIVE_MATRIX 里的表（不是把实现的表达式抄一遍），
    所以「先照实现改断言」这条路在这张表上走不通。归因：本组全红 = resolver 未完成契约 1。
    """

    def test_j_derive_signature_and_key_set(self):
        """J0（契约 1/2/3）：函数名、参数名与默认值、返回键集都要照契约，不是照实现顺手起名。"""
        for name in ("derive_pack_facts", "render_capability_card"):
            self.assertTrue(callable(getattr(pr, name, None)),
                            "契约缺函数 %s（resolver 未完成）" % name)
        spec = inspect.signature(pr.derive_pack_facts)
        self.assertEqual(["pack_id", "total_seconds", "path"], list(spec.parameters), str(spec))
        self.assertIsNone(spec.parameters["total_seconds"].default, str(spec))
        self.assertIsNone(spec.parameters["path"].default, str(spec))
        card = inspect.signature(pr.render_capability_card)
        self.assertEqual(["pack_id", "total_seconds", "stage", "path"], list(card.parameters), str(card))
        self.assertEqual("P4", card.parameters["stage"].default, str(card))
        slots = inspect.signature(pr.resolve_slots)
        self.assertIn("total_seconds", slots.parameters,
                      "契约 3：resolve_slots 要多一个 total_seconds 参数，实际 %s" % slots)
        self.assertIsNone(slots.parameters["total_seconds"].default, str(slots))
        self.assertEqual(set(DERIVE_KEYS), set(self.derive("wan3-30", 30)),
                         "derive_pack_facts 的键集与契约不符")

    def test_j_derive_boundary_matrix(self):
        """J①：wan3-30 [2,30] 与 happywan-45 [2,45] × total ∈ {None,15,30,44,45,46,60,300} 全表逐键断言。"""
        for pid in ("wan3-30", "happywan-45"):
            rows = DERIVE_MATRIX[pid]
            self.assertEqual(list(DERIVE_TOTALS), [row[0] for row in rows],
                             "%s: 边界表缺 total 行" % pid)
            for total, want in rows:
                for key in DERIVE_KEYS:
                    with self.subTest(pack=pid, total=total, key=key):
                        facts = self.derive(pid, total)
                        self.assertIn(key, facts, "%s @ %r 缺键 %s" % (pid, total, key))
                        got = facts[key]
                        expected = want[key]
                        if isinstance(expected, bool):
                            self.assertIs(expected, got, "%s @ %r: %s=%r（bool 必须严格）"
                                          % (pid, total, key, got))
                        else:
                            self.assertEqual(expected, got, "%s @ %r: %s=%r，应为 %r"
                                             % (pid, total, key, got, expected))
                        if isinstance(expected, int) and not isinstance(expected, bool):
                            self.assertIsInstance(got, int, "%s @ %r: %s 类型应为 int，实为 %r"
                                                  % (pid, total, key, type(got)))
                self.assertIn(facts["seam_gate"], SEAM_VALUES, "%s @ %r" % (pid, total))

    def test_j_total_none_never_guesses(self):
        """J②（契约里的「不许猜」）：total=None 时三个依赖 total 的键必须是 False / unknown / None。"""
        for pid in OPTIONAL_PACKS:
            with self.subTest(pack=pid):
                facts = self.derive(pid, None)
                self.assertIs(False, facts["unit_is_film"], "%s: 没总长却声称一次成片" % pid)
                self.assertEqual("unknown", facts["seam_gate"], "%s: 没总长却给了段缝判定" % pid)
                self.assertIsNone(facts["min_units"], "%s: 没总长却编出了段数" % pid)
                self.assertIsNone(facts["tail_seconds"], "%s: 没总长却编出了尾段" % pid)
                # 不依赖 total 的三位仍要给出（它们只读 limits / packing）
                self.assertEqual(pr.resolve_pack(pid).limits["unit_seconds"][1], facts["unit_max"], pid)
                self.assertIsInstance(facts["pack_target"], int, pid)

    def test_j_wan3_30_at_unit_max_is_not_multi(self):
        """J③（回归，本轮要修的那个矛盾）：wan3-30 @ total=30 → none / True / 1。

        原 pack 数据把 caps.seam_gate 写死成 "multi"，与「unit_max 之内就是一条成片」直接冲突；
        派生化之后 total 正好等于 unit_max 必须落 none，且数据里不许再留那个写死的键。
        """
        facts = self.derive("wan3-30", 30)
        self.assertEqual("none", facts["seam_gate"], facts)
        self.assertIs(True, facts["unit_is_film"], facts)
        self.assertEqual(1, facts["min_units"], facts)
        self.assertIsNone(facts["tail_seconds"], facts)
        self.assertNotIn("seam_gate", self.pack(self.real, "wan3-30").get("caps") or {},
                         "config 数据里还写着 caps.seam_gate（config 侧未完成）")
        self.assertNotIn("unit_is_film", self.pack(self.real, "wan3-30").get("caps") or {})
        slots = pr.resolve_slots("wan3-30", "P4", total_seconds=30)
        self.assertEqual("none", slots["seam_gate"],
                         "槽值没跟着 derive 走（契约 3）：%s" % sorted(slots))
        self.assertEqual([], self.residue(pr.lint()), "lint 未报出数据里的派生量残留")

    def test_j_pack_target_follows_target_override(self):
        """J④（契约 1 末行 + 契约 5 + D1）：pack_target = target_override ?? min(total, unit_max)。

        total 为 None 才回落 unit_max。**不是** `override or unit_max`：30 秒的片子挂在
        45 上限的路线上，目标段长必须是 30——写 45 就是在教模型给一支短片注水，
        而那正是本轮要把裁决权从 DP 手里拿走的原因。
        """
        base = self.derive("wan3-30", 46)
        self.assertEqual(30, base["pack_target"], base)          # 无 override → min(46,30)=30
        self.assertEqual(30, base["unit_max"], "target_override 不该改动 unit_max")
        short = self.derive("happywan-45", 30)                   # D1 的正题：短片不被顶到上限
        self.assertEqual(30, short["pack_target"], short)
        self.assertEqual(45, short["unit_max"], short)
        self.assertEqual(15, self.derive("happywan-45", 15)["pack_target"], "15 秒片的目标段长")
        self.assertEqual(44, self.derive("happywan-45", 44)["pack_target"], "44 秒片的目标段长")
        self.assertEqual(45, self.derive("happywan-45", 300)["pack_target"], "长片目标段长回到上限")
        self.assertEqual(45, self.derive("happywan-45", None)["pack_target"], "无总长才回落 unit_max")
        doc = self.clone()
        pack = self.pack(doc, "wan3-30")
        pack["packing"] = json.loads(json.dumps(PACKING_TABLE["wan3-30"]))
        pack["packing"]["target_override"] = 25
        path = self.write(doc)
        facts = self.derive("wan3-30", 46, path=path)
        self.assertEqual(25, facts["pack_target"], facts)        # override 优先于 min(total, unit_max)
        self.assertEqual(30, facts["unit_max"], facts)
        # seam_gate / min_units / tail 仍按 unit_max 推，不按 target_override
        self.assertEqual("multi", facts["seam_gate"], facts)
        self.assertEqual(2, facts["min_units"], facts)
        self.assertEqual(16, facts["tail_seconds"], facts)

    def test_j_tail_seconds_formula(self):
        """J⑥（D2）：尾段是**最后一段的真实长度**，不是 total-unit_max。

        整除 → 满段（happywan@90=45、wan3@300=30、wan3@60=30）；不整除 → total-unit_max*(n-1)
        （wan3@95=5、happywan@95=5、happywan@300=30）；n==1 → None（一次成片没有尾段）。
        """
        probes = (("happywan-45", 60, 15), ("happywan-45", 46, 1), ("happywan-45", 90, 45),
                  ("happywan-45", 95, 5), ("happywan-45", 300, 30),
                  ("wan3-30", 300, 30), ("wan3-30", 95, 5), ("wan3-30", 60, 30),
                  ("wan3-30", 31, 1), ("wan3-30", 30, None), ("wan3-30", None, None),
                  # n==1 一律没有尾段（第 6 条：旧实现在这里返回了 total）
                  ("happywan-45", 30, None), ("happywan-45", 45, None), ("happywan-45", 44, None))
        for pid, total, want in probes:
            with self.subTest(pack=pid, total=total):
                facts = self.derive(pid, total)
                self.assertEqual(want, facts["tail_seconds"], facts)
                if want is not None:
                    self.assertLessEqual(want, facts["unit_max"],
                                         "%s@%r: 尾段比单段上限还长，说明它不是「最后一段」" % (pid, total))

    def test_j_target_override_above_unit_max_is_red(self):
        """J⑦（D1 配套 lint）：target_override > limits.unit_seconds[1] → 红（目标不可能超硬上限）；
        非正数同红；等于 unit_max 与 null 都合法。"""
        for bad in (46, 90, 0, -5, "25"):
            doc = self.clone()
            pack = self.pack(doc, "happywan-45")
            pack["packing"] = json.loads(json.dumps(PACKING_TABLE["happywan-45"]))
            pack["packing"]["target_override"] = bad
            problems = pr.lint(self.write(doc, "override-bad-%s.json" % bad))
            hits = self.named(self.red(problems), "happywan-45", ("target_override", "packing"))
            self.assertTrue(hits, "target_override=%r 没被点名（红项：%s）" % (bad, self.focus(problems)))
        doc = self.clone()
        pack = self.pack(doc, "happywan-45")
        pack["packing"] = json.loads(json.dumps(PACKING_TABLE["happywan-45"]))
        pack["packing"]["target_override"] = 45                  # 等于上限：合法
        problems = pr.lint(self.write(doc, "override-ok.json"))
        self.assertEqual([], self.named(self.red(problems), "happywan-45", ("target_override",)),
                         "合法的 target_override 被误判：%s" % self.focus(problems))

    def test_j_derive_is_pure(self):
        """J⑤：纯函数——重复调用给出同一结果，且不改写它读到的数据。"""
        before = json.dumps(pr.load_packs(), ensure_ascii=False, sort_keys=True)
        first = self.derive("happywan-45", 60)
        second = self.derive("happywan-45", 60)
        self.assertEqual(first, second)
        self.assertEqual(before, json.dumps(pr.load_packs(), ensure_ascii=False, sort_keys=True),
                         "derive_pack_facts 改了内存里的包数据")
        self.assertEqual(first, self.derive("happywan-45", 60), "第三次调用结果漂移")


# ==================================================================== K 派生量残留


class PackResolverDerivedResidueTest(_PacksFixture):
    """K（契约 1）：派生量一旦从 pack 数据里删掉，任何回填都必须被 lint 抓到。

    红标准同 B 组：只看非 stale_number 项。归因：K①红 = config 侧四个键还没删；
    K②红 = resolver 还没有派生量残留这条规则。
    """

    def test_k_real_data_carries_no_derived_quantity(self):
        problems = pr.lint()
        self.assertEqual([], self.residue(problems),
                         "真实数据的 lint 里已有派生量相关项：%s" % self.residue(problems))
        for pack in self.real["packs"]:
            pid = pack["id"]
            for bucket, key in DERIVED_RESIDUE:
                with self.subTest(pack=pid, key="%s.%s" % (bucket, key)):
                    self.assertNotIn(key, (pack.get(bucket) or {}),
                                     "%s.%s 是派生量，不该留在 config/route_packs.json 里" % (pid, key))

    def test_k_lint_flags_injected_residue(self):
        """K②：往 tmp 副本里塞回四个派生量中的任何一个 → lint 必须报「派生量残留」并点出键名。"""
        for bucket, key in DERIVED_RESIDUE:
            with self.subTest(key="%s.%s" % (bucket, key)):
                doc = self.clone()
                pack = self.pack(doc, "wan3-30")
                value = {"seam_gate": "multi", "unit_is_film": False,
                         "pack_target": 30, "duration_presets": [15, 30]}[key]
                pack.setdefault(bucket, {})[key] = value
                problems = pr.lint(self.write(doc, "residue-%s.json" % key))
                hits = [p for p in self.residue(self.red(problems))
                        if "wan3-30" in p and key in p]
                self.assertTrue(hits, "塞回 %s.%s=%r 却没有派生量残留红项（红项：%s）"
                                % (bucket, key, value, self.focus(problems)))

    def test_k_residue_lands_in_lint_not_only_in_hints(self):
        """K③：残留是硬错（进 lint），不许只在 hints 里提一句。"""
        doc = self.clone()
        self.pack(doc, "wan3-30").setdefault("caps", {})["seam_gate"] = "multi"
        path = self.write(doc, "residue-hint.json")
        problems = pr.lint(path)
        hints = pr.lint_hints(path) if hasattr(pr, "lint_hints") else []
        self.assertTrue([p for p in self.residue(self.red(problems)) if "wan3-30" in p],
                        "派生量残留只出现在 hints / 根本没报（lint=%s hints=%s）"
                        % (self.focus(problems), [h for h in hints if "派生" in h]))


# ==================================================================== L packing 契约


class PackResolverPackingTest(_PacksFixture):
    """L（契约 5 + 补丁 1）：packing 块——五必填键 + 四个枚举 + max_repair 的 {fast,refine} 形态
    （fast 不得超出 gate_policy 的快出额度）+ decider=model 不许配静默改稿类兜底。
    """

    def set_packing(self, doc, pid, **changes):
        pack = self.pack(doc, pid)
        block = json.loads(json.dumps(PACKING_TABLE[pid]))
        block.update(changes)
        pack["packing"] = block
        return block

    def test_l_packing_block_is_complete_on_real_data(self):
        """L①：真实数据里 base 与四条包的 packing 五键齐、取值在枚举内（红 = config 未到位）。"""
        problems = pr.lint()
        self.assertEqual([], self.named(self.red(problems), "", ("packing", "prefer", "decider",
                                                                "fallback", "max_repair", "escalate_to")),
                         "真实数据的 packing 有红项：%s" % self.focus(problems))
        for pid in ("base",) + OPTIONAL_PACKS:
            block = self.declared_packing(self.real, pid)
            with self.subTest(pack=pid):
                self.assertEqual([], [k for k in PACKING_REQUIRED_KEYS if k not in block],
                                 "%s: packing 缺键（现值 %s）" % (pid, sorted(block)))
                for name, domain in PACKING_ENUMS.items():
                    if name in block:
                        self.assertIn(block[name], domain, "%s: packing.%s=%r 不在枚举 %s"
                                      % (pid, name, block[name], " ".join(domain)))
                # 补丁 1：max_repair 是 {fast, refine} 两个预算，各自有自己的真源
                repair = block.get("max_repair")
                self.assertIsInstance(repair, dict,
                                      "%s: packing.max_repair=%r 必须是 {fast, refine} 对象（补丁 1）"
                                      % (pid, repair))
                if isinstance(repair, dict):
                    self.assertEqual([], [k for k in MAX_REPAIR_KEYS if k not in repair],
                                     "%s: max_repair 缺子键（现值 %s）" % (pid, sorted(repair)))
                    for key, value in repair.items():
                        self.assertIsInstance(value, int, "%s: max_repair.%s=%r 不是整数" % (pid, key, value))
                        self.assertTrue(MAX_REPAIR_RANGE[0] <= value <= MAX_REPAIR_RANGE[1],
                                        "%s: max_repair.%s=%r 越界 %d..%d"
                                        % (pid, key, value, MAX_REPAIR_RANGE[0], MAX_REPAIR_RANGE[1]))

    def test_l_missing_packing_key_is_red(self):
        """L②：缺键必须红（从 base 与每条包一起抽走，否则继承会把它补回来）。"""
        for key in PACKING_REQUIRED_KEYS:
            doc = self.clone()
            for pack in doc["packs"]:
                (pack.get("packing") or {}).pop(key, None)
            problems = pr.lint(self.write(doc, "packing-missing-%s.json" % key))
            hits = self.named(self.red(problems), "wan3-30", (key, "packing"))
            self.assertTrue(hits, "packing 缺 %r 却没被点名（红项：%s）" % (key, self.focus(problems)))

    def test_l_enum_violation_is_red(self):
        """L③：四个枚举各给一个越界值 → 各自必须红（拼错的枚举不会静默降级）。"""
        probes = {"prefer": "fewest_target_units", "decider": "both",
                  "fallback": "clamp", "escalate_to": "timeline"}
        for key, bad in probes.items():
            doc = self.clone()
            self.set_packing(doc, "wan3-30", **{key: bad})
            problems = pr.lint(self.write(doc, "packing-enum-%s.json" % key))
            hits = self.named(self.red(problems), "wan3-30", (key, bad, "packing"))
            self.assertTrue(hits, "packing.%s=%r 越界却没红（红项：%s）" % (key, bad, self.focus(problems)))

    def test_l_scalar_max_repair_is_red(self):
        """L④（补丁 1）：max_repair 写成标量（含 9/-1/"3"）一律红——两个预算不许再合成一个数。

        对象形态的子键越界同样红：refine 超出 0..5、fast 非整数、缺 refine。
        归因：本条红 = resolver 还在按标量校验 max_repair（补丁 1 未落）。
        """
        for bad in (3, 9, -1, "3", {"fast": 1}, {"fast": 1, "refine": 9}, {"fast": "1", "refine": 3}):
            doc = self.clone()
            self.set_packing(doc, "happywan-45", max_repair=bad)
            problems = pr.lint(self.write(doc, "packing-repair-%s.json" % bad))
            hits = self.named(self.red(problems), "happywan-45", ("max_repair", "packing"))
            self.assertTrue(hits, "max_repair=%r 这种形态却没被点名（红项：%s）" % (bad, self.focus(problems)))

    def test_l_fast_budget_must_not_exceed_gate_policy(self):
        """L⑤（补丁 1）：max_repair.fast 大于 gate_policy 给快出的额度 → 红。

        真源是 config/gate_policy.json 的 `fast-stage-revise.budget.model`（现读，值应为 1）。
        数据声称「快出失败我能改 2 次」而门只放行 1 次，等于包上写了个跑不到的预算——
        大模型按卡上的数字安排返修，实际第 2 次直接被门挡掉，这是最坏的那种说谎。
        """
        budget = gate_policy_fast_budget()
        self.assertEqual(1, budget, "gate_policy 的快出额度变了（现值 %r），先复核 P 组再改这条" % budget)
        for bad in (budget + 1, 9):
            doc = self.clone()
            self.set_packing(doc, "wan3-30", max_repair={"fast": bad, "refine": 3})
            problems = pr.lint(self.write(doc, "packing-fast-%s.json" % bad))
            hits = self.named(self.red(problems), "wan3-30", ("max_repair", "fast", "packing"))
            self.assertTrue(hits, "max_repair.fast=%r 超过 gate_policy 的 %r 却没红（红项：%s）"
                            % (bad, budget, self.focus(problems)))
        # 反向：正好等于额度不许被误杀
        doc = self.clone()
        self.set_packing(doc, "wan3-30", max_repair={"fast": budget, "refine": 3})
        clean = self.red(pr.lint(self.write(doc, "packing-fast-ok.json")))
        self.assertEqual([], self.named(clean, "wan3-30", ("max_repair", "fast")),
                         "合法的 max_repair 被误判成红项：%s" % self.focus(clean))


    def test_l_model_decider_must_not_fall_back_to_silent_clamp(self):
        """L⑥：decider=model 时 fallback 只许 dp/none——clamp 这类静默改稿兜底必须红。

        这条抓的是最坏的一种「看起来兜住了」：模型决定切几段，兜底却悄悄把稿夹到上限，
        用户拿到一条被无声截短的片子，日志里一个错都没有。
        """
        for bad in SILENT_CLAMPS[:2]:
            doc = self.clone()
            self.set_packing(doc, "seedance-prompts", decider="model", fallback=bad)
            problems = pr.lint(self.write(doc, "packing-clamp-%s.json" % bad))
            hits = self.named(self.red(problems), "seedance-prompts", (bad, "fallback", "packing"))
            self.assertTrue(hits, "decider=model + fallback=%r 竟然不红（红项：%s）"
                            % (bad, self.focus(problems)))
        # 反向：合法的 dp / none 兜底不许被误杀
        doc = self.clone()
        for pid, block in (("wan3-30", {"decider": "model", "fallback": "dp"}),
                           ("minih3-15", {"decider": "dp", "fallback": "none"})):
            self.set_packing(doc, pid, **block)
        clean = self.red(pr.lint(self.write(doc, "packing-ok.json")))
        self.assertEqual([], self.named(clean, "", ("fallback", "clamp")),
                         "合法兜底被误判成红项：%s" % self.focus(clean))

    def test_l_dp_decider_must_not_fall_back_to_dp(self):
        """L⑦（lead 第 7 条）：`decider=dp` 又拿 `dp` 当 fallback → 红（自己兜自己）。

        反向也要钉住：`model+none` **合法**（这条路线就是没有算术兜底，L3 直接 escalate），
        `dp+none` 也合法（minih3-15 就是这个形状）。把这两格判红等于把契约里允许的
        「不兜底」说成错误，会逼出假兜底。
        """
        doc = self.clone()
        self.set_packing(doc, "happywan-45", decider="dp", fallback="dp")
        problems = pr.lint(self.write(doc, "packing-self-fallback.json"))
        hits = self.named(self.red(problems), "happywan-45", ("fallback", "decider", "packing"))
        self.assertTrue(hits, "decider=dp + fallback=dp 竟然不红（红项：%s）" % self.focus(problems))
        doc = self.clone()
        self.set_packing(doc, "wan3-30", decider="model", fallback="none")
        self.set_packing(doc, "minih3-15", decider="dp", fallback="none")
        clean = self.red(pr.lint(self.write(doc, "packing-no-fallback.json")))
        self.assertEqual([], self.named(clean, "", ("fallback",)),
                         "model+none / dp+none 这两种合法组合被误判成红：%s" % self.focus(clean))
        # 真实数据自检：minih3-15 现网就是 dp + none，lint 必须一个红都不给它
        self.assertEqual([], self.named(self.red(pr.lint()), "minih3-15", ("fallback", "decider")),
                         "minih3-15 的 dp+none 被判红（真实数据基线）")

    def test_l_model_route_must_declare_frame_reference_mutex(self):
        """L⑧（lead 第 8 条）：`decider=model` 的包必须声明 mutex=true，否则红。

        依据不是厂商文档而是**我们客户端的全局硬拒**：AI/qwen_api/video.py:347-348 拼 media 时
        `FRAME_ROLES ∩ seen and REFERENCE_ROLES ∩ seen` 直接 raise，与平台无关；
        end/seam_ledger.py:1087-1088 同判、:336-344 的 `_first_frame()` 把 `images` 写死为空。
        写成 false 就是让 P2 的 G3 比生产更松——会放过今天直接 FAIL 的段缝账。
        """
        for pid in OPTIONAL_PACKS:
            with self.subTest(pack=pid):
                caps = next(p.get("caps") or {} for p in self.real["packs"] if p["id"] == pid)
                self.assertIs(True, caps.get("frames_vs_reference_mutex"),
                              "%s: 客户端全局硬拒，caps.frames_vs_reference_mutex 必须是 true" % pid)
        for pid in ("wan3-30", "happywan-45", "seedance-prompts"):   # 三条 decider=model
            for bad in (False, None):
                doc = self.clone()
                self.pack(doc, pid)["caps"]["frames_vs_reference_mutex"] = bad
                problems = pr.lint(self.write(doc, "mutex-%s-%r.json" % (pid, bad)))
                hits = self.named(self.red(problems), pid, ("frames_vs_reference_mutex",))
                self.assertTrue(hits, "%s 的 mutex=%r 竟不红（红项：%s）" % (pid, bad, self.focus(problems)))
        # dp 路线不受这条约束（它不进 G3 的模型裁决路径），别顺手误杀
        doc = self.clone()
        self.pack(doc, "minih3-15")["caps"]["frames_vs_reference_mutex"] = False
        self.assertEqual([], self.named(self.red(pr.lint(self.write(doc, "mutex-dp.json"))),
                                        "minih3-15", ("frames_vs_reference_mutex",)),
                         "dp 路线的 mutex 取值被误判成红")


# ==================================================================== M ui.total_presets


class PackResolverTotalPresetsTest(_PacksFixture):
    """M（契约 4）：ui.total_presets 是**成片总时长**预设，不再是单段上限。

    下界是硬错（低于单段下限的总长出不了片），上界只是提示（>unit_max 正是要拆段的正常形态）。
    """

    def test_m_real_data_uses_total_presets(self):
        """M①：数据里是 total_presets（旧名 duration_presets 归 K 组管），且每项 ≥ unit_min。"""
        for pack in self.real["packs"]:
            pid = pack["id"]
            ui = pack.get("ui") or {}
            if "total_presets" not in ui:
                continue                                   # base 无 ui 预设（缺预设由数据面 D 组判）
            low = (pack.get("limits") or {}).get("unit_seconds", [0, 0])[0]
            presets = ui["total_presets"]
            with self.subTest(pack=pid):
                self.assertIsInstance(presets, list, "%s: ui.total_presets 类型" % pid)
                self.assertTrue(presets, "%s: ui.total_presets 是空表" % pid)
                for preset in presets:
                    self.assertIsInstance(preset, int, "%s: 预设 %r 不是整数秒" % (pid, preset))
                    self.assertGreaterEqual(preset, low, "%s: 总时长预设 %r 低于单段下限 %r"
                                            % (pid, preset, low))

    def test_m_preset_below_unit_floor_is_red(self):
        """M②：含 < limits.unit_seconds[0] 的项 → lint 红。"""
        doc = self.clone()
        pack = self.pack(doc, "wan3-30")
        self.assertEqual([2, 30], pack["limits"]["unit_seconds"])
        pack.setdefault("ui", {})["total_presets"] = [1, 30, 60]
        problems = pr.lint(self.write(doc, "presets-floor.json"))
        hits = self.named(self.red(problems), "wan3-30", ("total_presets",))
        self.assertTrue(hits, "总时长预设 1 秒（低于单段下限 2）却没红（红项：%s）" % self.focus(problems))

    def test_m_preset_above_unit_max_is_hint_only(self):
        """M③：含 > unit_max 的项**不红**（成片本来就要多段），但要在 hints 里看得见。"""
        doc = self.clone()
        self.pack(doc, "wan3-30").setdefault("ui", {})["total_presets"] = [30, 90, 300]
        path = self.write(doc, "presets-above-max.json")
        problems = pr.lint(path)
        self.assertEqual([], self.named(self.red(problems), "wan3-30", ("total_presets",)),
                         "超过单段上限的总时长预设被误判成红项：%s" % self.focus(problems))
        hints = pr.lint_hints(path) if hasattr(pr, "lint_hints") else []
        self.assertTrue(self.named(hints, "wan3-30", ("total_presets",)),
                        "拆段总长没进 hints（大模型/人都看不见）：%s" % hints)


# ==================================================================== N 能力卡


class PackResolverCapabilityCardTest(_PacksFixture):
    """N（契约 2）：render_capability_card 是给大模型读的事实卡。

    四条硬要求：确定性、不含模型名、没有未渲染的 {{、把由 total 推出的段数/尾段写出来；
    外加一条「total=None 不许编段数」。归因：本组全红 = resolver 还没实现契约 2。

    补丁 3（lead 2026-12-09）：**不**断言卡里出现「切点/接缝」相关字样——那段措辞正在改，
    现在钉死会挡住修正。上面五条之外一律不写。
    """

    def claims(self, text, patterns):
        """卡片里出现的「段数 / 尾段」断言值（按候选文案式提取）。"""
        found = set()
        for pattern in patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                found.add(int(match.group(1)))
        return found

    def test_n_card_is_deterministic(self):
        """N①：同参数两次调用字节相同（不许塞时间戳/随机序/dict 序）。"""
        for pid, total in (("wan3-30", 60), ("happywan-45", None), ("minih3-15", 15),
                           ("seedance-prompts", 300)):
            first = self.card(pid, total)
            second = self.card(pid, total)
            with self.subTest(pack=pid, total=total):
                self.assertTrue(first.strip(), "%s: 空卡" % pid)
                self.assertEqual(first, second, "%s @ %r: 两次渲染不是同一串字节" % (pid, total))
        self.assertEqual(self.card("happywan-45", 60, stage="P4"),
                         self.card("happywan-45", 60, stage="P4"),
                         "stage 相同却两次不同")

    def test_n_card_has_no_model_tokens(self):
        """N②：卡里不许出现模型名/厂商名（包名是路线 id，掩掉后再扫）。"""
        for pid in OPTIONAL_PACKS:
            for total in (None, 60):
                text = self.card(pid, total)
                masked = text.replace(pid, "")
                for token in CARD_MODEL_TOKENS:
                    hit = re.search(token, masked, re.IGNORECASE)
                    with self.subTest(pack=pid, total=total, token=token):
                        self.assertIsNone(hit, "%s @ %r: 卡片里出现模型名 %r（上下文：%r）"
                                          % (pid, total, token,
                                             masked[max(0, hit.start() - 40):hit.end() + 40] if hit else ""))
                # 厂商/协议串一个都不许出现在卡片里（模型名的硬证据）
                protocol = (self.pack(self.real, pid).get("protocol") or {}) if pid != "base" else {}
                for name in (protocol.get("model"), protocol.get("platform")):
                    if name:
                        self.assertNotIn(str(name).lower(), masked.lower(),
                                         "%s: 卡片把协议/模型名 %r 交给了大模型" % (pid, name))

    def test_n_card_has_no_unrendered_slots(self):
        """N③：不许有未渲染的 {{ }}（text-slot 没接上就把花括号喂给大模型）。"""
        for pid in OPTIONAL_PACKS:
            for total in (None, 30, 300):
                for stage in ("P4", "P5"):
                    text = self.card(pid, total, stage)
                    with self.subTest(pack=pid, total=total, stage=stage):
                        self.assertNotIn("{{", text, "%s/%s @ %r: %r" % (pid, stage, total,
                                                                        [ln for ln in text.splitlines()
                                                                         if "{{" in ln][:3]))
                        self.assertNotIn("}}", text, "%s/%s @ %r" % (pid, stage, total))

    def test_n_card_states_derived_facts_for_total_60(self):
        """N④：happywan-45 @ total=60 的卡里必须写出「2 段 / 尾段 15」这类由 60 推出来的字样。"""
        text = self.card("happywan-45", 60)
        facts = self.derive("happywan-45", 60)
        self.assertEqual({"min_units": 2, "tail_seconds": 15, "unit_max": 45, "seam_gate": "multi"},
                         {k: facts[k] for k in ("min_units", "tail_seconds", "unit_max", "seam_gate")})
        self.assertIn("60", text, "卡里没写总时长 60：%s" % text[:400])
        self.assertIn("45", text, "卡里没写单段上限 45：%s" % text[:400])
        self.assertTrue(self.claims(text, CARD_UNIT_COUNT_RES) & {2},
                        "卡里没有「2 段」这一断言（段数没被渲染出来）：%s" % text[:600])
        self.assertTrue(self.claims(text, CARD_TAIL_RES) & {15},
                        "卡里没有「尾段 15 秒」这一断言：%s" % text[:600])

    def test_n_card_without_total_fabricates_no_unit_count(self):
        """N⑤：total=None 的卡里不得出现编造的段数/尾段（unknown 要如实留着）。"""
        for pid in OPTIONAL_PACKS:
            text = self.card(pid, None)
            with self.subTest(pack=pid):
                self.assertEqual(set(), self.claims(text, CARD_UNIT_COUNT_RES),
                                 "%s: 没有总时长却写出了段数：%r" % (pid, text[:600]))
                self.assertEqual(set(), self.claims(text, CARD_TAIL_RES),
                                 "%s: 没有总时长却写出了尾段：%r" % (pid, text[:600]))

    def test_n_card_keeps_internal_words_out(self):
        """N⑥（措辞清理 2）：卡是给模型读的正文——兜底/返修/升级那些**系统名**不许漏进去。

        模型看到 `dp` / `storyboard` / `clamp` 只会学着抄进稿子，换不来任何可执行动作；
        这三项改由索引的「包外信息」行承载。
        """
        for pid in OPTIONAL_PACKS:
            for total in (None, 46, 60, 95, 300):
                text = self.card(pid, total)
                masked = text.replace(pid, "")
                with self.subTest(pack=pid, total=total):
                    for word in ("dp", "storyboard", "clamp", "decider", "fallback",
                                 "escalate", "max_repair", "返修", "旁路", "升级"):
                        self.assertNotIn(word, masked,
                                         "%s @ %r: 卡里漏了内部词 %r：%s" % (pid, total, word,
                                                                             masked[:400]))

    def test_n_card_target_follows_total(self):
        """N⑦（D1 落到卡上）：短片的目标段长写的是总长，不是路线上限。"""
        short = self.card("happywan-45", 30)
        self.assertIn("每段目标 30 秒", short, "30 秒片在 45 上限路线上仍写目标 45 → 注水：%s" % short)
        self.assertNotIn("每段目标 45 秒", short, short[:400])
        self.assertIn("每段目标 45 秒", self.card("happywan-45", 60))
        self.assertIn("不短于 2 秒", self.card("happywan-45", 60), "末段下限要用 unit_min，卡里得有")

    def test_n_card_warns_on_stubby_tail(self):
        """N⑧（措辞清理 3）：尾段短于 unit_max/3 时卡里必须劝重排；均衡的两段不许瞎劝。

        wan3-30 @ 95 → 尾段 5 秒（ceil(30/3)=10 的分界线以下）必须点名；
        happywan-45 @ 60 → 尾段 15 秒（=45/3）不该被说成过短。
        """
        stub = self.card("wan3-30", 95)
        self.assertIn("尾段只剩 5 秒", stub, "尾段 5 秒没触发重排建议：%s" % stub)
        self.assertIn("重排", stub)
        self.assertNotIn("尾段只剩", self.card("happywan-45", 60),
                         "60 秒拆成 45+15 是均衡两段，不该被说成尾段过短")
        self.assertNotIn("尾段只剩", self.card("wan3-30", None))
        self.assertIn("尾段只剩 1 秒", self.card("happywan-45", 46), "45+1 的尾巴必须点名")

    def test_n_card_says_tail_source_in_plain_words(self):
        """N⑨（措辞清理 1）：尾帧来源写成人话，不写 `return_last_frame` 这种字段值。"""
        self.assertIn("可取回本段尾帧图（无需本地抽帧），用作下一段首帧", self.card("happywan-45", 60))
        self.assertIn("抽帧", self.card("wan3-30", 60), "ffmpeg_extract 档要说清得自己抽帧")
        for pid in OPTIONAL_PACKS:
            text = self.card(pid, 60)
            self.assertNotIn("return_last_frame", text, pid)
            self.assertNotIn("ffmpeg_extract", text, pid)


# ==================================================================== Q roots 与 @root/ 路径语法
#
# 契约（lead 2026-12-09）：`config/route_packs.json` 顶层新增 `roots`，把「原文住在哪个根」写进
# 数据；真源是 AI/skills/registry.py 顶部的三个常量 SKILLS / SUITE / HOST。四条规则：
#   1) 裸路径            → roots.suite/<rel>            （现有 14 份 manifest + 全部 config 路径不变）
#   2) @<root>/<rel>     → roots.<root>/<rel>，未知根 → PackError
#   3) 遗留别名 host/X   ≡ @host/X（对齐 registry._suite_path() / registry._cohort_engine()
#      对 host/ 前缀的隐式处理），不报错但要出规范形提示
#   4) 绝对路径 / 含 .. 的逃逸 / @/x（空根名）/ @host（无斜杠）→ PackError
# 冻结 API：ROOTS、split_ref(rel)->(root_key, rel)、ref_path(rel)->Path、ref_exists(rel)->bool。
#
# 落地进度（2026-12-09 08:05 实测）：ROOTS/split_ref/ref_path/ref_exists、roots 表、base 的
# lock/script/board 三条 task 边、task-only 装配模式、to_suite_refs / to_display_refs 都已到位；
# 装配侧也对坏引用 fail closed（`_ref_parts` 在装配期查根表）。本组现在应当全绿——留着的红线只有一条：
# Q2③ `ref_exists` 对坏形态到底抛还是返 False（曾有一版返回 False，现为抛；这条按契约文本钉死，
# 谁把它改回吞 False 就会在这里红）。

# 三条根名 + 仓库相对路径（与 registry 顶部 SKILLS/SUITE/HOST 三个常量逐字对应）。
ROOT_TABLE = {
    "suite": "AI/skills/manju-laoli-skill",
    "host": "AI/skills/short-drama-director/host",
    "skills": "AI/skills",
}
HOST_INTENT = "@host/意图分析.md"
HOST_SUPPLEMENT = "@host/意图补充.md"
HOST_ALIAS_INTENT = "host/意图分析.md"          # 规则 3 的遗留别名（registry.LOCK_FILES 的写法）
GHOST_HOST_REF = "@host/ghost.md"              # 已知根下的不存在文件（该 False，不该抛）
# Q2 的五种坏形态：(构造, lint 必须点名的过滤字)
BAD_REF_FORMS = (
    ("@docs/x.md", "docs/x.md"),               # 规则 2 未知根
    ("/etc/passwd", "etc/passwd"),             # 规则 4 绝对路径
    ("@host/../secrets.md", "secrets.md"),     # 规则 4 上跳逃逸
    ("@/x", "@/x"),                            # 规则 4 空根名
    ("@host", "@host"),                        # 规则 4 无斜杠
)
# 规则 4 的四种纯语法坏形态：词法阶段（split_ref）就该拒。未知根 @docs 不在这里要求抛——
# 查表是 ref_path 的职责（契约规则 2 的落点），那样切分/解析分工才算说得清。
BAD_SPLIT_FORMS = ("/etc/passwd", "@host/../secrets.md", "@/x", "@host")
# Q4 的泄漏标记：这几条只该由 task 边装出来。
# board_lite / context-mapping / dialogue-naturalization 是 stage 边与 task 边**共用**的原文
# （实测 wan3-30 的 P0–P5 全轴并集里就有它们），拿它们当泄漏标记会是假红，故不入列。
HOST_DRAFT = "@host/成稿.md"        # host 目录下的第三份稿：只供 chat 侧列表（registry.template_files），
                                   # 不在 registry.LOCK_FILES 里——任何 task 结果出现它都算「顺手补全」
LEAK_REFS = (HOST_INTENT, HOST_SUPPLEMENT, HOST_DRAFT, "sd-route-engine/SKILL.md",
             "sd-script-engine/references/formal-script.md",
             "sd-script-engine/references/roundtable-review.md")


def _require_api(name):
    """取 resolver 的冻结 API。没实现就红，并把红因写死在消息里（归因：resolver 未完成 roots）。"""
    fn = getattr(pr, name, None)
    if not callable(fn):
        raise AssertionError("pack_resolver.%s 不存在或不可调用（归因：resolver 未完成 roots/@root 契约）"
                             % name)
    return fn


def canon_ref(rel):
    """归一化（Q3 比对前必做）：遗留别名 `host/X` ≡ `@host/X`；其余形态原样。"""
    text = str(rel)
    if text.startswith("host/"):
        return "@host/" + text[len("host/"):]
    return text


def canon_refs(items):
    return [canon_ref(item) for item in items]


def ref_exists(rel):
    """Q5：路径存在性一律走 resolver 的冻结 API `ref_exists`。

    API 还没到位时，裸路径退回旧写法 `SKILL_ROOT/<rel>`——那与改前的 `os.path.isfile(join(
    SKILL_ROOT, rel))` 逐字等价，不是放宽断言；`@root/` 形态没有可靠的退回语义，所以显式炸，
    免得把「算不出来」当成「文件不存在」把真问题糊过去。
    """
    fn = getattr(pr, "ref_exists", None)
    if callable(fn):
        return bool(fn(rel))
    if str(rel).startswith("@"):
        raise AssertionError("数据里出现 %r，而 pack_resolver.ref_exists 尚未实现（归因：resolver 未完成）"
                             % (rel,))
    return os.path.isfile(os.path.join(SKILL_ROOT, rel))


def structural(problems):
    """tmp 副本 lint 的两类噪声：stale_number（H 组）与「索引过期」（副本必然与生成物不一致）。"""
    return [p for p in problems if STALE_MARKER not in p and "pack-skill-index" not in p]


class PackResolverRootsTest(_PacksFixture):
    """Q1 · roots 表 + 三种路径形态的解析（契约规则 1/2/3）。"""

    def test_q1_roots_table_shape(self):
        """Q1：`ROOTS` 是 dict[str, Path]，三条根名与 registry 的三个常量同源。

        归因：resolver 未完成（当前无 ROOTS）。
        """
        roots = getattr(pr, "ROOTS", None)
        self.assertIsInstance(roots, dict, "ROOTS 必须是 dict[str, Path]，实际 %r（归因：resolver 未完成 roots）"
                              % (roots,))
        self.assertEqual(set(ROOT_TABLE), set(roots), "根名不是 suite/host/skills：%s" % sorted(roots or {}))
        for key, rel in ROOT_TABLE.items():
            target = str(roots[key])
            self.assertTrue(os.path.isdir(target), "%s: 根目录不存在 %s" % (key, target))
            self.assertEqual(os.path.realpath(os.path.join(REPO, rel)), os.path.realpath(target),
                             "%s: ROOTS 指向的不是 %s" % (key, rel))

    def test_q1_split_ref(self):
        """Q1：split_ref 对三种形态给出 (root_key, rel)——裸路径落 suite，@host/ 与 host/ 落 host。"""
        split_ref = _require_api("split_ref")
        self.assertEqual(("suite", "sd-x/y.md"), tuple(split_ref("sd-x/y.md")))
        self.assertEqual(("host", "意图分析.md"), tuple(split_ref(HOST_INTENT)))
        self.assertEqual(("host", "意图分析.md"), tuple(split_ref(HOST_ALIAS_INTENT)))
        self.assertEqual(("suite", "sd-decision-engine/SKILL.md"),
                         tuple(split_ref("sd-decision-engine/SKILL.md")))
        self.assertEqual(("skills", "pack_resolver.py"), tuple(split_ref("@skills/pack_resolver.py")))

    def test_q1_ref_path_follows_the_roots_table(self):
        """Q1：ref_path 把三种形态落到各自的根目录下（裸路径 = 旧 SKILL_ROOT 语义不变）。"""
        ref_path = _require_api("ref_path")
        rel = "sd-decision-engine/SKILL.md"
        self.assertEqual(os.path.realpath(os.path.join(SKILL_ROOT, rel)),
                         os.path.realpath(str(ref_path(rel))), "裸路径必须仍等于 SKILL_ROOT/<rel>")
        self.assertEqual(os.path.realpath(os.path.join(REPO, ROOT_TABLE["host"], "意图分析.md")),
                         os.path.realpath(str(ref_path(HOST_INTENT))))
        self.assertEqual(os.path.realpath(str(ref_path(HOST_INTENT))),
                         os.path.realpath(str(ref_path(HOST_ALIAS_INTENT))),
                         "规则 3：host/X 与 @host/X 必须指到同一个文件")
        self.assertTrue(os.path.isfile(str(ref_path(HOST_INTENT))),
                        "@host/意图分析.md 的实体（AI/skills/short-drama-director/host/）解析不到")

    def test_q1_ref_exists(self):
        """Q1：ref_exists——@host 的两份稿真、@host/ghost.md 假、裸路径仍真。"""
        api = _require_api("ref_exists")
        self.assertTrue(api(HOST_INTENT), "%s 应当存在" % HOST_INTENT)
        self.assertTrue(api(HOST_SUPPLEMENT), "%s 应当存在" % HOST_SUPPLEMENT)
        self.assertFalse(api(GHOST_HOST_REF), "%s 不该被判成存在（假阳性会把悬空引用洗白）" % GHOST_HOST_REF)
        self.assertTrue(api("sd-decision-engine/SKILL.md"), "裸路径必须仍然可用（规则 1）")
        self.assertTrue(api(HOST_ALIAS_INTENT), "遗留别名必须解析成功且真存在（规则 3 不报错）")
        self.assertTrue(api("@skills/pack_resolver.py"), "@skills 根也得解析得到 AI/skills/pack_resolver.py")

    def test_q1_rule1_existing_paths_still_resolve(self):
        """Q1（规则 1 回归）：现有 config 的全部字面路径 + 14 份 manifest 的原文，一条不改仍解析得到。

        这条现在就该绿（加 roots 不能把裸路径判死）；若它变红，是 resolver 把裸路径的缺省根改了。
        """
        refs = []
        for pack in pr.load_packs()["packs"]:
            for binding in pack.get("bindings") or []:
                refs += [str(e) for e in (binding.get("files") or [])
                         if "/" in str(e) or str(e).endswith(".md")]
                refs += [str(e) for e in (binding.get("overlay") or [])]
        for gate, entry in pr.load_manifests().items():
            for key, value in (entry.get("files") or {}).items():
                path = value.get("path") if isinstance(value, dict) else value
                if path:
                    refs.append(str(path))
        self.assertTrue(refs, "前提不成立：config/manifest 里一个路径引用都没抓到")
        self.assertEqual([], [rel for rel in refs if not ref_exists(rel)],
                         "规则 1 被破坏：这些既有路径解析不到原文 %s"
                         % sorted({rel for rel in refs if not ref_exists(rel)}))

    def test_q1_legacy_alias_is_legal_but_advised(self):
        """Q1（规则 3）：裸 `host/X` 装得上、不判红，但 lint_hints 要给一条「写规范形 @host/X」的建议。

        注入的边放在 order 95（P4 的 replace=55 / prepend=90 之后）——放在 55 之前会被
        `replace` 收缩掉，那是装配语义不是引用语法（契约注释 10）。
        归因：`split_ref` 已认 host/ 别名；红点应在 lint_hints 的规范形提示上。
        """
        doc = self.clone()
        self.pack(doc, "wan3-30")["bindings"].append(
            {"order": 95, "when": {"stage": "P4"}, "files": [], "overlay": [HOST_ALIAS_INTENT]})
        path = self.write(doc)
        files = pr.resolve_files("wan3-30", stage="P4", path=path)
        self.assertIn(canon_ref(HOST_ALIAS_INTENT), canon_refs(files),
                      "别名没挂上清单：%s" % files)
        self.assertTrue(pr.ref_exists(HOST_ALIAS_INTENT), "别名解析不到实体（规则 3 与 @host 等价）")
        problems = pr.lint(path)
        self.assertEqual([], [p for p in structural(problems) if "意图分析" in p],
                         "别名被当悬空判红（规则 3 要求不报错）：%s" % structural(problems))
        hints = pr.lint_hints(path)
        self.assertTrue([h for h in hints if "@host/意图分析.md" in h or "规范" in h],
                        "lint_hints 没建议把 %r 写成规范形：%s" % (HOST_ALIAS_INTENT, hints))


class PackResolverRootsFailClosedTest(_PacksFixture):
    """Q2 · fail closed：五种坏形态必须抛 PackError，写进 config 必须让 lint 报红。"""

    def test_q2_ref_path_rejects_bad_forms(self):
        """Q2①：`ref_path` 对未知根、绝对路径、上跳、空根名、无斜杠一律 PackError（规则 2/4）。

        已绿——这是 roots 契约的主干：未知根不许回落默认根，`/etc/passwd` 不许被
        `SKILL_ROOT / 绝对路径` 拼成仓库外的文件。
        """
        ref_path = _require_api("ref_path")
        for form, _token in BAD_REF_FORMS:
            with self.subTest(form=form):
                with self.assertRaises(pr.PackError, msg="ref_path(%r) 没抛" % form):
                    ref_path(form)

    def test_q2_split_ref_rejects_illegal_syntax(self):
        """Q2②：纯语法坏的四种形态（绝对 / 上跳 / `@/x` / `@host`）在 `split_ref` 就得拒。

        未知根 `@docs/x.md` 不在这里要求抛——`split_ref` 是词法切分，查表在 `ref_path`
        （见上面那条）。这条钉的是「词法阶段放过 = 后面全都当合法路径」。
        """
        split_ref = _require_api("split_ref")
        for form in BAD_SPLIT_FORMS:
            with self.subTest(form=form):
                with self.assertRaises(pr.PackError, msg="split_ref(%r) 没抛" % form):
                    split_ref(form)

    def test_q2_ref_exists_must_not_swallow_bad_forms(self):
        """Q2③：坏形态走 `ref_exists` 也必须 PackError，不许吞成 False。

        契约规则 4 写的是「→ PackError」。曾经有一版实现把非法形与缺文件一并返回 False（为了让
        lint 的悬空检查抓得住拼错的根名），现在的实现改成抛——「读不出」与「数据里不该有」是两件事，
        这条按契约文本钉死：未知根、绝对路径、上跳、空根名、无斜杠一律抛，缺文件才返回 False。
        """
        api = _require_api("ref_exists")
        for form, _token in BAD_REF_FORMS:
            with self.subTest(form=form):
                try:
                    value = repr(api(form))
                except pr.PackError:
                    value = "<PackError>"
                with self.assertRaises(pr.PackError,
                                       msg="ref_exists(%r) 没抛（现值 %s）" % (form, value)):
                    api(form)
        self.assertFalse(api(GHOST_HOST_REF), "已知根下的缺文件必须是 False，不是抛（lint 靠它报悬空）")

    def test_q2_lint_reports_bad_refs_from_overlay(self):
        """Q2④：坏形态写进 tmp 副本的 overlay → lint 点名 + 装配 fail closed（不许静默忽略）。

        注入的边放在 order 96（P4 的 replace=55 / prepend=90 之后）——放在 55 之前会被 `replace`
        收缩掉，那是装配语义不是引用语法（契约注释 10），会让这条变成假绿。
        """
        ref_path = _require_api("ref_path")
        for form, token in BAD_REF_FORMS:
            with self.subTest(form=form):
                doc = self.clone()
                self.pack(doc, "wan3-30")["bindings"].append(
                    {"order": 96, "when": {"stage": "P4"}, "files": [], "overlay": [form]})
                path = self.write(doc, "overlay.json")
                problems = pr.lint(path)
                self.assertTrue([p for p in structural(problems) if token in p],
                                "lint 对 overlay 里的 %r 沉默：%s" % (form, structural(problems)))
                with self.assertRaises(pr.PackError, msg="overlay %r 竟然解析得出" % form):
                    ref_path(form)
                with self.assertRaises(pr.PackError,
                                       msg="resolve_files 对 overlay %r 没 fail closed" % form):
                    pr.resolve_files("wan3-30", stage="P4", path=path)

    def test_q2_lint_reports_bad_refs_from_files(self):
        """Q2⑤：同一批坏形态写进 binding.files 也必须 lint 点名 + 装配抛。"""
        ref_path = _require_api("ref_path")
        for form, token in BAD_REF_FORMS:
            with self.subTest(form=form):
                doc = self.clone()
                self.pack(doc, "wan3-30")["bindings"].append(
                    {"skill": "short-drama-director", "order": 97, "when": {"stage": "P4"},
                     "files": [form]})
                path = self.write(doc, "files.json")
                problems = pr.lint(path)
                self.assertTrue([p for p in structural(problems) if token in p],
                                "lint 对 files 里的 %r 沉默：%s" % (form, structural(problems)))
                with self.assertRaises(pr.PackError, msg="files %r 竟然解析得出" % form):
                    ref_path(form)
                with self.assertRaises(pr.PackError,
                                       msg="resolve_files 对 files %r 没 fail closed" % form):
                    pr.resolve_files("wan3-30", stage="P4", path=path)


class PackResolverTaskEdgeIsolationTest(_PacksFixture):
    """Q4 · 防回归：新加的 task 边不得渗进 stage 装配（P0 等价是这一轮唯一的门槛证明）。

    与 lead 补充契约的 (b) 面互为正反面：给了 stage（含 asset/storyboard/feed/qc 反推出的 task）
    就是阶段装配，`when.task` 的静态边一律不命中；只有「显式 task 且不给 stage」才走 task-only
    模式。这里验的是正面——stage 侧必须与改动前逐条等价。
    """

    def slice_files(self, stage, track, source, combat, previs):
        return sc.resolve_files(stage, track=track, combat=combat, model="h3",
                                source=source, previs=previs)

    def test_q4_stage_matrix_still_equals_slice_context(self):
        """Q4①：6 stage × 3 track × 4 combat × 2 source × 2 previs（不给 task）→ 与 slice_context 集合相等。

        这是「加四条 task 边没打破 P0 等价」的唯一证明。归因：若红，是 task 边的 `when` 没被
        当排他谓词（stage 装配时也命中了 task 边），属 resolver 未完成/语义错位。
        """
        diffs = []
        checked = 0
        for stage in STAGES:
            for track in TRACKS:
                for combat in COMBATS:
                    for source in SOURCES:
                        for previs in PREVIS:
                            want = set(self.slice_files(stage, track, source, combat, previs))
                            got = set(pr.resolve_files("wan3-30", stage=stage, track=track, source=source,
                                                       combat=combat, previs=previs))
                            checked += 1
                            if got != want:
                                diffs.append("stage=%s track=%s combat=%s source=%s previs=%s "
                                             "只出现在 pack=%s / 只出现在 slice=%s"
                                             % (stage, track, source, combat, previs,
                                                sorted(got - want), sorted(want - got)))
        self.assertEqual(288, checked, "矩阵被缩小了：只比了 %d 个轴组合" % checked)
        self.assertEqual([], diffs, "Q4：stage 装配与 slice_context 出现差异（%d/%d 例）：\n%s"
                         % (len(diffs), checked, "\n".join(diffs[:8])))

    def test_q4_stage_results_carry_no_task_only_refs(self):
        """Q4②：stage 装配的结果里不许出现 `@host/`、`意图`、`成稿.md` 或任何只在 task 清单里的原文。"""
        polluted = []
        scanned = 0
        for stage in STAGES:
            for track in TRACKS:
                for combat in ("none", "R3"):
                    for source in SOURCES:
                        for rel in pr.resolve_files("wan3-30", stage=stage, track=track,
                                                    source=source, combat=combat):
                            scanned += 1
                            text = str(rel)
                            if (text.startswith("@") or text.startswith("host/") or "意图" in text
                                    or canon_ref(text) in LEAK_REFS):
                                polluted.append("%s/%s/%s: %s" % (stage, track, combat, text))
        self.assertGreater(scanned, 200, "只扫了 %d 条原文，样本不足以证明没污染" % scanned)
        self.assertEqual([], polluted, "task 专属原文渗进了 stage 装配（共扫 %d 条）：%s"
                         % (scanned, polluted[:10]))

    def test_q4_default_task_axis_still_stage_derived(self):
        """Q4③：task 缺省仍由 stage 反推（P2→asset…P5→qc），静态 task 边不认 stage 派生值。

        红因只会是「task 轴被并进 stage 装配」：显式 `task=feed` 与 stage=P4 的缺省必须同解，
        而 P0/P1 的缺省 task 是空——那里若挂出了 route/lock 的边，就是 stage 侧被污染。
        """
        for stage, task in (("P2", "asset"), ("P3", "storyboard"), ("P4", "feed"), ("P5", "qc")):
            self.assertEqual(
                set(pr.resolve_files("wan3-30", stage=stage)),
                set(pr.resolve_files("wan3-30", stage=stage, task=task)), stage)
        for stage in ("P0", "P1"):
            self.assertEqual(set(pr.resolve_files("wan3-30", stage=stage)),
                             set(pr.resolve_files("wan3-30", stage=stage, task=None)), stage)
            self.assertNotIn("sd-route-engine/SKILL.md", pr.resolve_files("wan3-30", stage=stage), stage)


class PackResolverRootsIndexTest(unittest.TestCase):
    """Q6 · roots 表必须进 `render_index()`（索引是人读 roots 的唯一地方）。"""

    def test_q6_render_index_carries_roots_table(self):
        """Q6：索引里有 roots 段，且三条根名 + 各自目录都在表行里。

        归因：另一个 agent 还没在 render_index 里加 roots 表——这条允许红，不改实现。
        """
        text = pr.render_index()
        self.assertIn("roots", text, "render_index() 里没有 roots 段（归因：索引生成未完成）")
        rows = [line for line in text.splitlines() if line.strip().startswith("|")]
        for key, rel in ROOT_TABLE.items():
            hit = [line for line in rows if ("`%s`" % key) in line and rel in line]
            self.assertTrue(hit, "roots 表缺 `%s` → %s 这一行（现有表行样本：%s）" % (key, rel, rows[:3]))
        self.assertIn("@" + "host/", text, "索引要写清 @<root>/<rel> 语法，否则读者不知道新根怎么用")


# ==================================================================== API 面


class PackResolverApiTest(unittest.TestCase):

    PUBLIC = ("PackError", "SKILL_ROOT", "PACKS_PATH", "load_packs", "pack_index",
              "load_manifests", "resolve_pack", "resolve_files", "resolve_slots",
              "pack_for_locks", "reverse_index", "lint", "render_index", "digest",
              # 契约 1/2 新增的两个入口（派生事实 + 能力卡）
              "derive_pack_facts", "render_capability_card",
              # Q 组（lead 2026-12-09 roots 契约）冻结的四个名字：ROOTS 是表，其余三个是入口。
              # 逐条语义在 PackResolverRootsTest 里验，这里只钉「名字在不在公开面上」。
              "ROOTS", "split_ref", "ref_path", "ref_exists")

    def test_public_api_present(self):
        for name in self.PUBLIC:
            self.assertTrue(hasattr(pr, name), "公开 API 缺 %s" % name)
        self.assertTrue(callable(pr.lint))
        self.assertTrue(issubclass(pr.PackError, Exception))
        self.assertTrue(os.path.isdir(str(pr.SKILL_ROOT)), str(pr.SKILL_ROOT))
        self.assertTrue(os.path.isfile(str(pr.PACKS_PATH)), str(pr.PACKS_PATH))

    def test_load_packs_shape(self):
        doc = pr.load_packs()
        self.assertIsInstance(doc["version"], int)
        self.assertIsInstance(doc["packs"], list)
        index = pr.pack_index()
        self.assertIn("wan3-30", index)
        self.assertEqual(sorted(index), sorted(p["id"] for p in doc["packs"]))

    def test_resolve_pack_fields(self):
        """契约：RuntimePack 的 13 个字段都要在（缺字段给空容器，不抛）。"""
        runtime = pr.resolve_pack("wan3-30")
        for name in ("id", "version", "status", "clients", "tier", "limits", "caps", "protocol",
                     "validator", "ui", "cost", "bindings", "gaps", "digest"):
            self.assertTrue(hasattr(runtime, name), name)
        self.assertEqual(runtime.id, "wan3-30")
        self.assertEqual(runtime.status, "active")
        self.assertIsInstance(runtime.gaps, list)

    def test_zero_project_dependencies(self):
        """契约：零项目依赖——只用标准库（不 import end/AI/locks，避免成环）。"""
        import ast

        with open(RESOLVER, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
        allowed = {"__future__", "argparse", "collections", "dataclasses", "datetime", "functools",
                   "hashlib", "io", "itertools", "json", "math", "os", "pathlib", "re", "stat",
                   "string", "sys", "textwrap", "typing",
                   # `time` 也是标准库：`_load_json` 的撕裂读重试用它 sleep 一次。
                   # 这条契约断的是"只用标准库、不 import end/AI/locks 以免成环"，不是穷举模块。
                   "time"}
        self.assertEqual([], sorted(roots - allowed),
                         "pack_resolver 引入了非标准库/项目内模块：%s" % sorted(roots - allowed))


if __name__ == "__main__":
    unittest.main()


class TornReadTest(unittest.TestCase):
    """活服务读到"别人正在写的半截 JSON"时不该把项目卡死。

    实测：项目 813f56c83fe6 在 agent 编辑 config/route_packs.json 的几百毫秒窗口里
    读到截断内容，报 `Expecting ',' delimiter: line 553` 并停住——
    而那份文件事后 json.load 正常、与 HEAD 一字不差。
    """

    def test_a_a_genuinely_broken_file_still_raises(self):
        with tempfile.TemporaryDirectory() as folder:
            path = _TornPath(folder) / "broken.json"
            path.write_text('{"a": 1,}', encoding="utf-8")
            with self.assertRaises(pr.PackError) as box:
                pr._load_json(path)
            self.assertIn("不是合法 JSON", str(box.exception))

    def test_b_a_torn_read_self_heals_on_the_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = _TornPath(folder) / "packs.json"
            path.write_text('{"a": 1,', encoding="utf-8")        # 半截

            def finish():
                time.sleep(0.1)
                path.write_text('{"a": 1}', encoding="utf-8")    # 写完整

            threading.Thread(target=finish).start()
            self.assertEqual({"a": 1}, pr._load_json(path))
