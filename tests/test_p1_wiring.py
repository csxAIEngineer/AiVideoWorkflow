# -*- coding: utf-8 -*-
"""P1 接线验收矩阵 · 装配权从「模型名判据」迁到 config/route_packs.json + pack_resolver.py。

被检面（A–G 七组，压三个接线点 + 两条普查 + 一条可用性不变式）：
  A golden 等价   —— slice_context.resolve_files(新) == _resolve_files_legacy(基线) == pack 路线，逐位相等
  B 四条静态清单 —— registry.suite_files(lock|script|board|route) 与 LOCK/SCRIPT/BOARD 常量逐位相等，
                    且不吃 stage 装配的料（防 @host 两份对话稿混进 P0–P5）
  C fail loud     —— 坏状态必须**抛**，不许静默回落旧实现/静默少一条
  D ratchet 普查  —— 全仓「模型名字符串当判据」的命中数只能降不能升（防回潮）
  E CLI/自测面    —— --self-test、--pack 与 --model 等价、包内 test_slice_stability 不破调用形态
  F import 期     —— 换 pack 表判据后，import AI.skills.registry / slice_context 都不许读盘，
                     读不到包表要炸在**调用**上（否则配置缺失 = 整个 AI/api.py 起不来）
  G only 普查     —— 「只加载」分支的新旧差异必须锁在「only 段名 ≠ 当前 stage」这类
                     （mount_header 生产构造不出来），总数写进 _ONLY_DIVERGENCE_BASELINE

纪律（lead 2026-12-09）：AI/skills/registry.py 与 …/scripts/slice_context.py 正在被另两个 agent
接线，**瞬时红是预期**；每条红都在 docstring 或断言消息里点名归因，不许退化成「能跑就行」、
不许把逐位相等放宽成集合相等。

跑法（本文件约 55s：A 组 768 组 × 三方比对 + 两档各 ~153 组抽样；G 组 29952 组比对）：
  .venv-test/bin/python -m pytest tests/test_p1_wiring.py -q -o addopts= -p no:warnings
  加 -s 可以把 D 组的完整命中清单打出来（清单同时进失败消息的 self.maxDiff）。
"""

import ast
import difflib
import importlib.util
import inspect
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = os.path.join(REPO, "AI", "skills")
SKILL_ROOT = os.path.join(SKILLS, "manju-laoli-skill")
SLICE_PATH = os.path.join(SKILL_ROOT, "short-drama-director", "scripts", "slice_context.py")
RESOLVER_PATH = os.path.join(REPO, "pack_resolver.py")      # 真身在仓库根（end/Agents 也要读它）
PACKS_PATH = os.path.join(REPO, "config", "route_packs.json")
STABILITY_DIR = os.path.dirname(SLICE_PATH)

if REPO not in sys.path:
    sys.path.insert(0, REPO)

# ---------------------------------------------------------------- 轴与矩阵
STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")
TRACKS = ("1", "2", "3", "4")
COMBATS = ("none", "R1", "R2", "R3")
SOURCES = ("1", "2", "3", "4")
PREVIS = (False, True)
MODELS = ("h3", "2.5", "2.0")
# 全矩阵 6 stage × 4 track × 4 combat × 4 source × 2 previs = 768 组。
FULL_MATRIX = list(itertools.product(STAGES, TRACKS, COMBATS, SOURCES, PREVIS))
# 旧锁值 → pack（config/route_packs.json 的 alias_of 表；测试里写死，防 alias_of 被顺手改动
# 后 A 组的「三方一致」悄悄变成自证）。
PACK_BY_MODEL = {"h3": "wan3-30", "2.5": "seedance-prompts", "2.0": "seedance-prompts"}

# 抽样规则（lead 要求「每个 model ≥120 组合」且不许只抽 3 例）：
#   FULL_MATRIX 的下标 i（枚举序 = stage 最外、previs 最内），取 i % 5 == RESIDUE[model] 的组。
#   5 与四条轴的长度 6/4/4/4/2 全部互质 ⇒ 任一剩余类必然覆盖每条轴的每个取值
#   （下面再显式断言覆盖，防后来人改了枚举顺序让抽样塌到子空间）。
#   768 // 5 = 153.6 → 每个剩余类 153–154 组 ≥ 120。两档用不同剩余类（1 / 3），
#   免得两档样本落在同一批组合上、把同一条边的错重复掩盖。
#   （h3 档走全矩阵：它是现网默认路线，也是 wan3-30 的等价对象。）
_SAMPLE_STRIDE = 5
_SAMPLE_RESIDUE = {"2.5": 1, "2.0": 3}
_SAMPLE_MIN = 120

WAN_ADAPTER = "short-drama-director/references/wan-adapter.md"   # 旧实现会凭空插进 feed 清单的那份壳原文
# G 组差异基线（2026-12-09 接线后实测）：`只加载` 分支新旧差异的总数，**只能降不能升**。
#   实测 = 6 stage × 13 前缀 × 3 model × 128 轴 = 29952 组比对里的 640 组，
#   全部形状是 `sd-feed-engine/` × stage∈{P0,P1,P2,P3,P5} × model=h3（每条带正好 128 组）。
#   这一类差异被 G1 判为「生产不可达」而放行（mount_header 只在 stage==named_stage(only)
#   时才写「只加载：」，feed 的 named_stage 是 P4，所以现网写不出这行）；
#   降 = 那批凭空插 wan-adapter 的旧行为被删干净（P2 末随 _resolve_files_legacy 一起走）；
#   升 = 有新的「只加载」分叉，或现网可达配对开始不一致（G1/G3 会直接点名）。
_ONLY_DIVERGENCE_BASELINE = 640

# B 组的静态清单身份（现网形态：host/ 前缀走 registry.HOST，其余走 registry.SUITE）。
HOST_INTENT = "host/意图分析.md"
HOST_SUPPLEMENT = "host/意图补充.md"
HOST_DRAFT = "成稿.md"                      # 只属 registry.template_files 的展示清单，任何 task 都不该出它
ROUTE_ONLY = "sd-route-engine/SKILL.md"
# stage 装配独有的原文（B 组用来证明四条静态清单没被 stage 规则污染）。
# 注意 **不要**把 sd-decision-engine 的 references 写进来：那几条同时是 LOCK_FILES 的成员
# （base 的 task:lock 边就是从 P0 清单里转录的），它是「共享门」而不是 stage 独有。
STAGE_ONLY_MARKERS = (
    "sd-feed-engine/SKILL.md",              # P4
    "sd-feed-engine/references/feed-mode-and-gates.md",
    "sd-qc-engine/SKILL.md",                # P5
    "sd-qc-engine/references/machine-check-manual.md",
    "sd-storyboard-engine/SKILL.md",        # P3
    "sd-asset-engine/SKILL.md",             # P2
    "sd-script-engine/SKILL.md",            # P1（SCRIPT_FILES 只取 references 四条，不含 SKILL.md）
    "sd-real-engine/SKILL.md",              # combat R1
    "sd-combat-engine/SKILL.md",            # combat R2
    "sd-xuanhuan-engine/SKILL.md",          # combat R3
    "sd-recon-engine/SKILL.md",             # source 3/4
    "sd-overseas-engine/SKILL.md",          # track 2
    "sd-jieshuo-engine/SKILL.md",           # track 3
)
# B5/防污染：@host 两份对话稿 + 成稿.md 绝不允许出现在任何 stage 装配结果里。
STAGE_FORBIDDEN = (HOST_INTENT, HOST_SUPPLEMENT, HOST_DRAFT)


def norm_ref(rel):
    """规范形 `@host/x.md` 与现网形态 `host/x.md` 归一，便于逐位比对（只吃一个前导 @）。"""
    text = str(rel or "")
    return text[1:] if text.startswith("@") else text


def _load_module(name, path):
    """by-path 加载（目录名带连字符，import 不了），照 registry._slice_module() 的写法：

    Python 3.9 的 @dataclass 在定义类时会回查 sys.modules[cls.__module__]，
    所以 exec_module 之前必须登记模块名（pack_resolver 里的 RuntimePack 需要）。
    """
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("加载不了 %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_SLICER = None
_RESOLVER = None


def slicer():
    """切片器模块（模块名就叫 slice_context，与 registry._slice_module() 同名同法）。"""
    global _SLICER
    if _SLICER is None:
        _SLICER = _load_module("slice_context", SLICE_PATH)
    return _SLICER


def resolver():
    """pack_resolver 实例。名字用 `pack_resolver`：slice_context._pack_resolver() 会优先复用
    sys.modules["pack_resolver"]，所以 C 组的注入点与生产走的是同一个对象（不会测到一份假副本）。
    """
    global _RESOLVER
    if _RESOLVER is None:
        _RESOLVER = slicer()._pack_resolver() if hasattr(slicer(), "_pack_resolver") else \
            _load_module("pack_resolver", RESOLVER_PATH)
    return _RESOLVER


def registry_mod():
    from AI.skills import registry
    return registry


def resolver_instances():
    """所有**就是** pack_resolver.py 真身（仓库根，或根级 shim）的已加载模块对象，供 C 组注入。

    两个坑：
      * 只按 `sys.modules` 的名字后缀挑，会把 `tests/test_pack_resolver.py` 自己捞进来
        （模块名也叫 …pack_resolver）——所以必须比 `__file__`；
      * tmp 副本（C2 的复刻面）不在这儿：它天生自带脏数据，注入它等于自己测自己。
    """
    want = os.path.realpath(RESOLVER_PATH)
    candidates = []
    try:
        candidates.append(resolver())
    except Exception:
        pass
    try:
        candidates.append(slicer()._pack_resolver())
    except Exception:
        pass
    try:
        from AI.skills import pack_resolver as pkg_mod
        candidates.append(pkg_mod)
    except Exception:
        pass
    for name, mod in list(sys.modules.items()):
        if str(name).endswith("pack_resolver") and not str(name).startswith("test_"):
            candidates.append(mod)
    out = []
    seen = set()
    for mod in candidates:
        if mod is None or not all(hasattr(mod, attr) for attr in ("PACKS_PATH", "PackError", "resolve_files")):
            continue
        if os.path.realpath(str(getattr(mod, "__file__", ""))) != want:
            continue
        if id(mod) in seen:
            continue
        seen.add(id(mod))
        out.append(mod)
    return out


class _PatchCleaner(unittest.TestCase):
    """把「脏掉的 route_packs.json」喂给所有已加载的 pack_resolver 实例，并登记清理。

    双保险：(1) 落一份 tmp 副本、把各实例的 PACKS_PATH 指过去；(2) 包一层 load_packs，
    让显式传 path= 的调用也吃到同一份脏数据（否则注入会被绕开、判成「没抛」）。
    只改内存与 tmp，绝不写 config/route_packs.json。
    """

    def apply_packs_patch(self, mutate, why):
        data = json.loads(open(PACKS_PATH, encoding="utf-8").read())
        changed = mutate(data)
        self.assertTrue(changed, "注入没改动任何数据（%s）：归因——config 形状与测试预期不符，"
                                "该不变式当前无法验证" % why)
        tmp = tempfile.mkdtemp(prefix="p1wiring-")
        tmp_config = os.path.join(tmp, "route_packs.json")
        with open(tmp_config, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        self.addCleanup(shutil.rmtree, tmp, True)
        mods = resolver_instances()
        self.assertTrue(mods, "归因：找不到已加载的 pack_resolver 实例，%s 无从注入" % why)
        for mod in mods:
            p1 = mock.patch.object(mod, "PACKS_PATH", tmp_config)
            p1.start()
            self.addCleanup(p1.stop)
            real = mod.load_packs

            def fake(path=None, _real=real, _tmp=tmp_config, _mutate=mutate):
                payload = _real(path) if path else _real(_tmp)
                return _mutate(payload)

            p2 = mock.patch.object(mod, "load_packs", fake)
            p2.start()
            self.addCleanup(p2.stop)
        return changed


# ================================================================ D 组：模型名判据普查
# 扫描面：AI/、Agents/、end/ 下的 *.py；排除 pack_resolver.py（它按契约就是模型 id 的读者）、
# tests/（本仓测试自己写死基线是合规用法）、_archive、output、各类缓存/虚拟环境目录。
_SCAN_DIRS = ("AI", "Agents", "end")
_SCAN_EXCLUDE_DIRS = {"_archive", "output", "tests", "__pycache__", "node_modules",
                      ".venv-test", ".venv-review", ".git", ".downloads", "fixtures"}
_SCAN_EXCLUDE_FILES = {"pack_resolver.py"}

# 「模型名字符串当判据用」的判据：字符串字面量里出现模型 token，**并且**它落在
# 比较 / 成员测试 / 集合字面量 / 正则 / 默认值 这五种判定位置之一（纯 prose 报错文本不算）。
_MODEL_TOKEN_RE = re.compile(r"(?i)(?<![A-Za-z0-9])(h3|wan3|wan7|wan|happywan|seedance|minimax|"
                             r"万相|即梦|海螺)(?![A-Za-z0-9])")
_STR_LIT_RE = re.compile(r"(['\"])([^'\"\n]*(?:\\.[^'\"\n]*)*)\1")
_RE_CALL_RE = re.compile(r"\bre\.(match|search|fullmatch|sub|subn|findall|finditer|split|compile)\s*\(")
_RE_META_RE = re.compile(r"\\[sdwDSWB]|\[\^?]|\(\?|(?<!\\)\|")
_MODEL_KEY_RE = re.compile(r"(--model|model\s*=|['\"]model['\"]|_MODEL|MODEL_|模型|PROFILE)")
_COLLECTION_OPEN_RE = re.compile(r"(?:\b(?:not\s+)?in\b|choices\s*=|frozenset\s*\(|\bset\s*\(|"
                                 r"\btuple\s*\()\s*[\(\[\{]")


def _classify_line(line):
    """返回该行里所有「模型 token 字面量 + 判定位置」的规则名；空列表 = 不算判据。"""
    rules = []
    for match in _STR_LIT_RE.finditer(line):
        body = match.group(2)
        if not body or not _MODEL_TOKEN_RE.search(body):
            continue
        start, end = match.start(), match.end()
        before, after = line[:start], line[end:]
        hit = []
        if re.match(r"^\s*(==|!=)", after) or re.search(r"(==|!=)\s*$", before):
            hit.append("compare")                       # model == "h3" / "h3" != x
        if re.match(r"^\s*\b(?:in|not\s+in)\b", after):
            hit.append("membership")                    # "h3" in folded / "wan3" in blob
        opener = _COLLECTION_OPEN_RE.search(line)
        if opener and opener.end() <= start:
            hit.append("collection")                    # in ("h3","wan") / choices=[...] / frozenset((...))
        if re.search(r"\bor\s+$", before):
            hit.append("or-default")                    # model or "h3"  ← 兜默认路线，最典型的静默降级
        if re.search(r"\.get\s*\([^()]*,\s*$", before) or re.search(r"default\s*=\s*$", before):
            hit.append("fallback")                      # locks.get("model", "h3")
        if _RE_CALL_RE.search(before) or (_RE_META_RE.search(body) and
                                          (_RE_CALL_RE.search(line) or
                                           re.search(r"(_RE\b|_PATTERN|REGEX)", line))):
            hit.append("regex")                         # re.search(r"模型\s*[:：]\s*(…|MiniMax H3)")
        if len(body) <= 24 and _MODEL_KEY_RE.search(before + after):
            hit.append("model-key")                     # "model": "h3" / IMG_LIMIT_BY_MODEL = {'h3': 9}
        if hit:
            rules.extend(hit)
    return sorted(set(rules))


def scan_model_predicates():
    """扫全仓 → (扫到的相对路径列表, [(相对路径, 行号, 行首 110 字), ...])。"""
    files = []
    for top in _SCAN_DIRS:
        base = os.path.join(REPO, top)
        for dir_path, dir_names, file_names in os.walk(base):
            dir_names[:] = [d for d in dir_names if d not in _SCAN_EXCLUDE_DIRS]
            for name in sorted(file_names):
                if name.endswith(".py") and name not in _SCAN_EXCLUDE_FILES:
                    files.append(os.path.join(dir_path, name))
    hits = []
    for path in files:
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):        # 纯注释不算判据
                continue
            if _classify_line(stripped):
                hits.append((os.path.relpath(path, REPO), number, stripped[:110]))
    return [os.path.relpath(path, REPO) for path in files], hits


# 例外白名单（**显式列出 + 理由**）。命中 = 文件相对路径子串 + 该行含此标记；这些位置按契约是
# 合规的，不计入「待收口」计数（_RATCHET_MAX_OPEN），但仍计进总数（_RATCHET_MAX_TOTAL）。
# 标记用行内子串而不是行号：两个生产文件正在被改，行号会漂。D3 会另报「白名单里已失效」的条目。
_MODEL_TOKEN_ALLOWLIST = (
    # 1) legacy 锁值标签翻译层：把旧 label（h3/2.5/2.0/空）译成模型码/pack，是兼容入口本身。
    #    `_MODEL_VALUE` 在**根目录** locks.py:33，而本测试只扫 AI/、Agents/、end/ 三面，所以这条是
    #    预备登记（将来把根目录纳入扫描面时直接生效）；D3 会把"白名单未命中"单列报出不判红。
    #    注：`_model_code()` 不在 locks.py，它在 AI/skills/registry.py:181，由下面 "in folded" 那条覆盖。
    ("locks.py", "_MODEL_VALUE", "legacy 锁值→模型标签翻译层（P1 兼容入口，删不得；当前不在扫描面）"),
    # 2) registry 里的同一层：_model_code 的头部标签正则 + parse_route 往外吐 legacy "model" 标签
    #    （locks_ready / merge_prompt / _feed_merge_shape 都还吃它；数据源已是 route["pack"]）。
    ("AI/skills/registry.py", "in folded", "registry._model_code()：人类标签→legacy 模型码的翻译层"),
    ("AI/skills/registry.py", "MiniMax H3)", "parse_route 的头部标签兜底正则（同一翻译层，不是路由判据）"),
    ("AI/skills/registry.py", "lock_model = model or", "legacy model 键兼容输出（同表已并带 pack 键）"),
    # 3) golden 基线体 + 接线自检：_resolve_files_legacy 的 h3 分支**必须原样留着**，否则逐位对照
    #    失去基准；check_wiring/check_baseline_matrix 遍历三档 choices 是抽样序，不是判据。
    ("slice_context.py", 'model.lower() == "h3" and stage.upper()', "golden 基线体内（P2 末整块删除）"),
    ("slice_context.py", "for model in (", "接线自检遍历 legacy 三档 choices（非路由判据）"),
    # 4) CLI choices：--model 的老三档是对外兼容面（设计稿 §7 末行：--pack 是新增，不是替换）。
    ("slice_context.py", 'choices=["2.5", "2.0", "h3"]', "CLI --model 兼容位（P2 之后才谈摘）"),
    ("validate_prompt.py", 'not in ("2.5", "2.0", "h3", "wan")', "vendored 机检 CLI choices"),
    ("validate_prompt.py", 'any("H3" in i', "机检自检：按**报错文本**断言，不是按路线判据"),
    # 5) 厂商契约层：这些位置的工作对象就是「某个厂商模型」，模型名是契约值/环境变量名，
    #    不是「选哪条路线」的判据。
    ("validate_seedance_segment_map.py", "pname", "Seedance 专用机检：校验 payload.target_profile.name（厂商契约）"),
    ("build_board_lite.py", "Seedance\\s*", "看板解析镜表单元数据里的旧模型标签（展示用）"),
    ("AI/qwen_api/video_catalog.py", "", "厂商能力目录：模型 id 的单源表（§11 纪律「不复制值」的另一端）"),
    ("AI/minimax_api/", "", "MiniMax 客户端本身，模型名是 API 参数"),
    ("end/minimax_video.py", "MINIMAX_H3_BASE_URL", "环境变量名（宿主覆盖开关），不是路线判据"),
    ("end/remote.py", 'model="MiniMax/MiniMax-H3"', "提交给 ComfyUI 的节点参数（厂商 id 字面量）"),
    ("end/build_workflows.py", '"model": "MiniMax H3"', "ComfyUI 节点标签/工作流模板文本"),
    ("end/render/prompts.py", "VIDEO_MODEL = ", "出片请求的厂商模型常量（单源定义）"),
    ("end/server.py", '"minimax_base_url"', "环境变量/配置键名枚举，不是路线判据"),
    # 6) 包内测试：test_validator_stability 用 "--model" "h3" 钉 CLI 形态，正是 E 组要保的兼容面。
    ("test_validator_stability.py", '"--model", "h3"', "包内测试钉 CLI 形态（随 --model 一起退役）"),
)

# 运行时装配函数：这些函数体里**一律不许再出现模型名字符串常量**（D4，比按行计数更硬）。
# 判据 = 短字符串常量（不含 `/`、不以 .md 结尾 → 排除 `…/wan-adapter.md` 这类路径名）里出现模型 token。
_ASSEMBLY_FUNCTIONS = ("_pack_resolver", "_stage_axis", "pack_for_model",
                       "resolve_files", "resolve_files_from_pack", "mounted_files")


def _string_constants_in(func):
    """函数体里的字符串常量（跳过 docstring；注释与装饰器天然不在 AST 常量里）。"""
    source = inspect.getsource(func)
    tree = ast.parse(textwrap.dedent(source))
    definition = tree.body[0]
    body = list(definition.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    values = []
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            values.append(node.value)
    return values


def allow_for(path, text):
    """命中位置是否落在白名单里；返回命中的那条 (file, marker, why) 或 None。"""
    for entry in _MODEL_TOKEN_ALLOWLIST:
        if entry[0] in path and entry[1] in text:
            return entry
    return None


# ratchet 基线（2026-12-09 P1 接线后实测，见本组 docstring）：
#   _RATCHET_MAX_TOTAL = 扫描面内全部命中数（含下面白名单解释过的位置）
#   _RATCHET_MAX_OPEN  = 去掉白名单后的命中数 ← 这个才是「待收口的路由判据」
# 此后**只能降不能升**：接线期间新增一条 `model == "xxx"` 判据就是红，要么把它接进 pack 数据，
# 要么在 P2 把等量的旧判据删掉；降了要同步把这两个数字改小（数字变大 = 回潮）。
_RATCHET_MAX_TOTAL = 45   # P2 第二批实测（WS2 拆掉旧判据兜底后；4 个文件命中归零）；71 = 迁移前基线，只能降
_RATCHET_MAX_OPEN = 16   # P2 第二批实测（同上）；42 = 迁移前基线，只能降

# 白名单永远不许覆盖的路由面（P1/P2 的收口对象；它们出现在开放清单里是**期望**，
# 哪天被塞进白名单 = 用「例外」把判据合法化，本条判红）。
_MUST_REMAIN_OPEN = (
    "end/gates.py",                     # check_feed/validator_model 的 h3 分支
    "end/stage_runner.py",              # 简报头部 模型：%s 与 feed 指令选壳
    "Agents/checks.py",                 # == "h3" 才附加硬门（§7 换成 caps.style_lock_required）
    "Agents/workers/feed/plan.py",      # DP 先算 groups 的那条锁值
    "AI/skills/manju-laoli-skill/short-drama-director/scripts/validate_prompt.py",
    "AI/skills/manju-laoli-skill/sd-feed-engine/scripts/gate_check.py",
)


# ================================================================ A 组：golden 等价
class GoldenEquivalenceTest(unittest.TestCase):
    """A 组：新 resolve_files 与 golden 基线 `_resolve_files_legacy` 逐位相等（list，不是 set）。"""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.sc = slicer()
        cls.pr = resolver()

    # ---- 断言 1–6：接线形状
    def test_a1_wiring_shape(self):
        """A1 接线形状：新旧两套实现都在、公开签名与位置参数序不变（两个 agent 都在动这两个文件）。"""
        self.assertTrue(os.path.isfile(SLICE_PATH), "切片器路径不存在：%s" % SLICE_PATH)
        self.assertTrue(callable(getattr(self.sc, "resolve_files", None)),
                        "归因（P1 接线未落地）：slice_context 没有 callable resolve_files")
        self.assertTrue(callable(getattr(self.sc, "_resolve_files_legacy", None)),
                        "归因（P1 接线未落地）：slice_context 没保留 _resolve_files_legacy golden 基线")
        self.assertIsNot(self.sc.resolve_files, self.sc._resolve_files_legacy,
                         "resolve_files 就是旧实现的原体 = 装配权没交出去")
        names = list(inspect.signature(self.sc.resolve_files).parameters)
        # P3 之前钉死六个参数；`pack` 是有意加的第七个（末尾、带关键字默认值），因为
        # stage 装配此前只能从 legacy 锁值反推包 → happywan-adapter.md 从未被加载过。
        # 真正不能破的是**前六个的位置顺序**（registry 用关键字调、包内脚本用位置调），
        # 所以这里既钉全集，也单独钉前缀。
        self.assertEqual(["stage", "track", "combat", "model", "source", "previs", "pack"], names)
        self.assertEqual(["stage", "track", "combat", "model", "source", "previs"], names[:6],
                         "前六个位置参数顺序变了会静默打穿包内脚本的位置调用")
        # （原来这里钉的是"全集必须恰好六个"，已被上面两条取代：全集含有意新增的
        #  第七个 `pack`，位序由 names[:6] 单独钉住。保护目标没变，只是不再拒绝末尾加参。）
        # 旧数据表仍在：包内测试读 STAGE_FILES 遍历阶段（test_slice_stability.py:66）
        self.assertEqual(tuple(self.sc.STAGE_FILES), STAGES, "STAGE_FILES 的阶段键变了，包内测试会读不到")
        self.assertEqual(tuple(self.sc.COMBAT_FILES), ("R1", "R2", "R3"), "COMBAT_FILES 的档位变了")
        self.assertTrue(callable(getattr(self.sc, "_pack_resolver", None)),
                        "归因（P1 接线未落地）：没有 _pack_resolver() 加载入口，装配权不在 resolver")

    # ---- 断言 7：h3 全矩阵 768 组逐位
    def test_a2_golden_full_matrix_h3(self):
        """A2｜model=h3 全矩阵 768 组（6 stage × 4 track × 4 combat × 4 source × 2 previs）逐位相等。"""
        bad = []
        for stage, track, combat, source, previs in FULL_MATRIX:
            args = (stage, track, combat, "h3", source, previs)
            try:
                baseline = self.sc._resolve_files_legacy(*args)
            except Exception as exc:                        # noqa: BLE001
                bad.append("基线本身抛了 %s(%s) @ %s" % (type(exc).__name__, exc, args[:3]))
                continue
            try:
                got = self.sc.resolve_files(*args)
            except Exception as exc:                        # noqa: BLE001
                bad.append("%s(%s) @ stage=%s track=%s combat=%s source=%s previs=%s"
                           % (type(exc).__name__, exc, stage, track, combat, source, previs))
                continue
            if got != baseline:
                bad.append("stage=%s track=%s combat=%s source=%s previs=%s\n      legacy=%s\n      new   =%s"
                           % (stage, track, combat, source, previs, baseline, got))
        self.assertFalse(bad,
                         "model=h3 全矩阵 %d 组里 %d 组与 golden 基线不等价（前 8 条）：\n%s"
                         % (len(FULL_MATRIX), len(bad), "\n".join(bad[:8])))

    # ---- 断言 8：2.5 / 2.0 分层抽样（每档 ≥120 组）+ 抽样覆盖自检
    def test_a3_golden_sampled_other_models(self):
        """A3｜model=2.5 / 2.0 按 `i % 5 == RESIDUE[model]` 抽样（768//5≈153 组/档）逐位相等。

        分层理由：全矩阵只有 768 组，两档各跑全量 = 1536 组 × 三方比对，跑得起但没必要——
        （只有 h3 分支会改清单），风险集中在「legacy model 参数被原样喂进 pack 映射」这条路上，
        抽样足以覆盖。抽样规则与互质论证在模块常量 `_SAMPLE_STRIDE` 处；下面显式断言样本
        对每条轴的覆盖，防规则被改成塌缩样本。
        """
        for model in ("2.5", "2.0"):
            residue = _SAMPLE_RESIDUE[model]
            sample = [(i, combo) for i, combo in enumerate(FULL_MATRIX) if i % _SAMPLE_STRIDE == residue]
            self.assertGreaterEqual(len(sample), _SAMPLE_MIN,
                                    "%s 档样本只有 %d 组（<%d），抽样规则失效" % (model, len(sample), _SAMPLE_MIN))
            axes = [set() for _ in range(5)]
            for _i, combo in sample:
                for slot, value in enumerate(combo):
                    axes[slot].add(value)
            self.assertEqual(axes[0], set(STAGES), "%s 档样本没覆盖全部 stage" % model)
            self.assertEqual(axes[1], set(TRACKS), "%s 档样本没覆盖全部 track" % model)
            self.assertEqual(axes[2], set(COMBATS), "%s 档样本没覆盖全部 combat" % model)
            self.assertEqual(axes[3], set(SOURCES), "%s 档样本没覆盖全部 source" % model)
            self.assertEqual(axes[4], set(PREVIS), "%s 档样本没覆盖 previs 两值" % model)
            bad = []
            for _i, (stage, track, combat, source, previs) in sample:
                args = (stage, track, combat, model, source, previs)
                try:
                    if self.sc.resolve_files(*args) != self.sc._resolve_files_legacy(*args):
                        bad.append("%s -> legacy=%s new=%s" % (args, self.sc._resolve_files_legacy(*args),
                                                               self.sc.resolve_files(*args)))
                except Exception as exc:                    # noqa: BLE001
                    bad.append("%s(%s) @ %s" % (type(exc).__name__, exc, args))
            self.assertFalse(bad, "model=%s 抽样 %d 组里 %d 组不等价（前 6 条）：\n%s"
                             % (model, len(sample), len(bad), "\n".join(bad[:6])))

    # ---- 断言 9：三方一致（legacy == slice 新实现 == to_suite_refs(pr.resolve_files(pack, …))）
    def test_a4_three_way_full_matrix_h3(self):
        """A4｜model=h3 全矩阵：legacy == 新实现 == pack 路线（wan3-30），三者逐位一致。"""
        pack_id = PACK_BY_MODEL["h3"]
        self.assertEqual(self.pr.pack_for_locks({"model": "h3"}), pack_id,
                         "alias_of 变了：h3 不再映射到 %s（A 组基准失效，先改数据/测试再谈等价）" % pack_id)
        bad = []
        for stage, track, combat, source, previs in FULL_MATRIX:
            legacy = self.sc._resolve_files_legacy(stage, track, combat, "h3", source, previs)
            packed = self.pr.to_suite_refs(self.pr.resolve_files(pack_id, stage=stage, track=track,
                                                                 combat=combat, source=source,
                                                                 previs=previs))
            try:
                got = self.sc.resolve_files(stage, track, combat, "h3", source, previs)
            except Exception as exc:                        # noqa: BLE001
                bad.append("slice 抛 %s(%s) @ %s" % (type(exc).__name__, exc, stage))
                continue
            if not (legacy == got == packed):
                bad.append("stage=%s track=%s combat=%s source=%s previs=%s\n"
                           "      legacy=%s\n      new   =%s\n      pack  =%s"
                           % (stage, track, combat, source, previs, legacy, got, packed))
        self.assertFalse(bad, "h3 全矩阵三方比对 %d 组里 %d 组不一致（前 6 条）：\n%s"
                         % (len(FULL_MATRIX), len(bad), "\n".join(bad[:6])))

    def test_a5_three_way_sampled_other_models(self):
        """A5｜2.5 / 2.0 档（→ seedance-prompts）同样三方一致，用 A3 的同一批样本。"""
        bad = []
        for model in ("2.5", "2.0"):
            pack_id = PACK_BY_MODEL[model]
            self.assertEqual(self.pr.pack_for_locks({"model": model}), pack_id,
                             "alias_of 变了：%s 不再映射到 %s" % (model, pack_id))
            residue = _SAMPLE_RESIDUE[model]
            for i, (stage, track, combat, source, previs) in enumerate(FULL_MATRIX):
                if i % _SAMPLE_STRIDE != residue:
                    continue
                legacy = self.sc._resolve_files_legacy(stage, track, combat, model, source, previs)
                new = self.sc.resolve_files(stage, track, combat, model, source, previs)
                packed = self.pr.to_suite_refs(self.pr.resolve_files(pack_id, stage=stage, track=track,
                                                                     combat=combat, source=source,
                                                                     previs=previs))
                if not (legacy == new == packed):
                    bad.append("model=%s stage=%s track=%s combat=%s source=%s previs=%s\n"
                               "      legacy=%s\n      new   =%s\n      pack  =%s"
                               % (model, stage, track, combat, source, previs, legacy, new, packed))
        self.assertFalse(bad, "2.5/2.0 抽样三方比对有 %d 组不一致（前 6 条）：\n%s"
                         % (len(bad), "\n".join(bad[:6])))

    def test_a6_axis_rules_survive(self):
        """A6｜四条轴规则（source 3/4→recon、track 2/3→overseas|jieshuo、combat R1–R3、previs）
        在新实现里逐位等于基线：只挑每轴的边界样本，A2/A4 的矩阵是全量兜底。"""
        for stage in STAGES:
            for source in ("3", "4"):
                for previs in PREVIS:
                    args = (stage, "1", "none", "h3", source, previs)
                    self.assertEqual(self.sc.resolve_files(*args), self.sc._resolve_files_legacy(*args),
                                     "source=%s 轴在 stage=%s 变了形" % (source, stage))
            for combat in ("R1", "R2", "R3"):
                args = (stage, "1", combat, "h3", "1", False)
                self.assertEqual(self.sc.resolve_files(*args), self.sc._resolve_files_legacy(*args),
                                 "combat=%s 轴在 stage=%s 变了形" % (combat, stage))
            for track in TRACKS:
                args = (stage, track, "R1", "h3", "2", True)
                self.assertEqual(self.sc.resolve_files(*args), self.sc._resolve_files_legacy(*args),
                                 "track=%s 轴在 stage=%s 变了形" % (track, stage))


# ================================================================ B 组：四条静态清单
class StaticTaskListsTest(_PatchCleaner):
    """B 组：registry.suite_files 的四条不走 stage 的静态清单 == 基线常量 == pack 的 task 边。"""

    maxDiff = None
    TASKS = ("lock", "script", "board", "route")

    @classmethod
    def setUpClass(cls):
        cls.registry = registry_mod()
        cls.pr = resolver()
        cls.sc = slicer()
        cls.BASELINE = {
            "lock": list(cls.registry.LOCK_FILES),
            "script": list(cls.registry.SCRIPT_FILES),
            "board": list(cls.registry.BOARD_FILES),
            "route": [ROUTE_ONLY],
        }

    def test_b1_lists_match_baseline_elementwise(self):
        """B1｜四条清单逐位等于 LOCK_FILES/SCRIPT_FILES/BOARD_FILES 与 route 那一条（顺序就是 cohort 分组序）。"""
        for task in self.TASKS:
            with self.subTest(task=task):
                got = registry_mod().suite_files(task, "")
                self.assertEqual(got, self.BASELINE[task],
                                 "suite_files(%r) 与基线常量不再逐位相等（顺序敏感：registry.pack_cohorts "
                                 "按路径首段分组，换序 = 对话侧分组变）" % task)
        # 基线常量自身仍是 P1 的 golden 形状（长度与头两条 @host；P2 末删基线时这条一起删）
        self.assertEqual(len(self.BASELINE["lock"]), 6, "LOCK_FILES 基线形状变了")
        self.assertEqual(self.BASELINE["lock"][:2], [HOST_INTENT, HOST_SUPPLEMENT],
                         "LOCK_FILES 头两条不再是 host 两份对话稿（prepend 边的对照基准失效）")
        self.assertEqual(len(self.BASELINE["script"]), 4, "SCRIPT_FILES 基线形状变了")
        self.assertEqual(self.BASELINE["board"], ["short-drama-director/references/storyboard-board-lite.md"],
                         "BOARD_FILES 基线形状变了")

    def test_b2_no_stage_only_originals(self):
        """B2｜四条静态清单里不许出现任何 stage 装配独有的原文。"""
        for task in self.TASKS:
            got = [norm_ref(item) for item in self.registry.suite_files(task, "")]
            for marker in STAGE_ONLY_MARKERS:
                with self.subTest(task=task, marker=marker):
                    self.assertNotIn(marker, got,
                                     "task=%s 混进了 stage 装配原文 %s（§11.23 的漏装/漏挂形态）" % (task, marker))
            self.assertNotIn("short-drama-director/references/wan-adapter.md", got,
                             "task=%s 混进了 P4/P5 的 wan-adapter 前置" % task)
            self.assertNotIn("sd-storyboard-engine/references/p45-previs-storyboard.md", got,
                             "task=%s 混进了 previs 才挂的预演稿" % task)

    def test_b3_host_files_only_in_lock(self):
        """B3｜host/ 两份只在 lock 里；成稿.md 永不出现在任何一处（它是 template_files 的展示清单）。"""
        for task in self.TASKS:
            got = [norm_ref(item) for item in self.registry.suite_files(task, "")]
            for host_ref in STAGE_FORBIDDEN[:2]:
                with self.subTest(task=task, ref=host_ref):
                    self.assertEqual(host_ref in got, task == "lock",
                                     "%s 出现在 task=%s：对话侧稿混进了别的任务" % (host_ref, task))
            for item in got:
                self.assertNotIn(HOST_DRAFT, item,
                                 "task=%s 出现了 %s——它只属 registry.template_files（相对 SKILLS 的展示清单），"
                                 "任何 task 拿到它都是「顺手补全」" % (task, HOST_DRAFT))
            for item in got:
                self.assertFalse(item.startswith("short-drama-director/host/"),
                                 "task=%s 出现了 `short-drama-director/host/…` 全形：现网 _suite_path 只认 "
                                 "`host/` 前缀，这种形态会被拼成 SUITE 下的假路径" % task)

    def test_b4_pack_task_edges_equal_baseline(self):
        """B4｜同一份真值再从数据侧验一次：to_suite_refs(pr.resolve_files(pid, task=t)) == 常量。"""
        pack_id = self.pr.pack_for_locks({"model": "h3"})
        for task in self.TASKS:
            with self.subTest(task=task):
                got = self.pr.to_suite_refs(self.pr.resolve_files(pack_id, task=task))
                self.assertEqual(got, self.BASELINE[task],
                                 "pack 的 task:%s 边与 registry 基线不再逐位相等（pid=%s）" % (task, pack_id))
            # 静态清单不许带 stage：给了 stage 必须炸（§11.23 的混合装配现网无此形态）
            with self.assertRaises(Exception):
                self.pr.resolve_files(pack_id, task=task, stage="P4")

    def test_b5_stage_assembly_never_mounts_static_lists(self):
        """B5｜防污染：任何 stage 装配（含 model=h3/2.5、previs、四赛道）都不得挂出那两条对话稿。"""
        sampled = [combo for i, combo in enumerate(FULL_MATRIX) if i % 8 == 3]
        self.assertGreaterEqual(len(sampled), 90, "B5 样本量塌了，防污染面没跑到")
        for stage, track, combat, source, previs in sampled:
            for model in ("h3", "2.5"):
                got = [norm_ref(item) for item in self.sc.resolve_files(stage, track, combat, model,
                                                                        source, previs)]
                for forbidden in STAGE_FORBIDDEN:
                    if forbidden in got:
                        self.fail("stage=%s track=%s combat=%s source=%s previs=%s model=%s 装配出了 %s"
                                  % (stage, track, combat, source, previs, model, forbidden))


# ================================================================ C 组：fail loud 不变式
class FailLoudTest(_PatchCleaner):
    """C 组：坏状态必须**抛**。任何一条变成「安静返回了一份不一样的清单」都是红。"""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.sc = slicer()
        cls.pr = resolver()

    def test_c1_resolver_unreadable_must_raise(self):
        """C1｜pack_resolver.py 读不到 → resolve_files 抛（不回落 _resolve_files_legacy）。"""
        self.assertTrue(hasattr(self.sc, "PACK_RESOLVER_PATH"),
                        "归因（P1 接线未落地）：slice_context 没有 PACK_RESOLVER_PATH/_pack_resolver()，"
                        "无法注入「resolver 读不到」这种坏状态")
        cached = self.sc._pack_resolver()
        self.assertIsNotNone(cached, "归因：_pack_resolver() 当前返回 None")
        tmp = tempfile.mkdtemp(prefix="p1wiring-c1-")
        self.addCleanup(shutil.rmtree, tmp, True)
        missing = os.path.join(tmp, "definitely_not_here", "pack_resolver.py")
        saved_module = sys.modules.pop("pack_resolver", None)
        self.addCleanup(lambda: sys.modules.__setitem__("pack_resolver", saved_module)
                        if saved_module is not None else None)
        with mock.patch.object(self.sc, "PACK_RESOLVER_PATH", missing), \
                mock.patch.object(self.sc, "_PACK_RESOLVER", None):
            with self.assertRaises(Exception) as ctx:
                self.sc.resolve_files("P4", "1", "none", "h3", "1", False)
            message = str(ctx.exception)
            self.assertIn("pack_resolver", message,
                          "抛了但没点名（消息里没有 pack_resolver），线上看不出是接线断了：%r" % message)
            # 关键：不许退回基线
            self.assertNotEqual(message, "", "异常消息为空")
        # 复原后仍能装配（证明上面炸的是注入，不是实现本身坏了）
        self.assertEqual(self.sc.resolve_files("P4", "1", "none", "h3", "1", False),
                         self.sc._resolve_files_legacy("P4", "1", "none", "h3", "1", False))

    def test_c2_missing_roots_table_must_raise(self):
        """C2｜config 里删掉 `roots` 表 → 装 @host/ 引用的 task:lock 清单必须 PackError（不许静默用内置回落）。"""
        tmp = tempfile.mkdtemp(prefix="p1wiring-c2-")
        self.addCleanup(shutil.rmtree, tmp, True)
        skills_dir = os.path.join(tmp, "AI", "skills")
        os.makedirs(skills_dir)
        # 复刻 pack_resolver 的目录假设（搬家后：HERE=仓库根，SKILL_ROOT=HERE/AI/skills/manju-laoli-skill）
        shutil.copyfile(RESOLVER_PATH, os.path.join(tmp, "pack_resolver.py"))
        try:
            os.symlink(SKILL_ROOT, os.path.join(skills_dir, "manju-laoli-skill"))
        except (OSError, NotImplementedError):
            self.skipTest("本机不支持 symlink，C2 的复刻面改用直接 patch 那条（见下一条断言）")
        data = json.loads(open(PACKS_PATH, encoding="utf-8").read())
        self.assertIn("roots", data, "归因：config 顶层没有 roots 表，这条不变式无从验证")
        data.pop("roots")
        os.makedirs(os.path.join(tmp, "config"))
        with open(os.path.join(tmp, "config", "route_packs.json"), "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        pr2 = _load_module("pack_resolver_c2_probe", os.path.join(tmp, "pack_resolver.py"))
        self.addCleanup(sys.modules.pop, "pack_resolver_c2_probe", None)
        self.assertNotIn("host", pr2.ROOTS,
                         "归因（静默降级）：删掉 roots 表后 ROOTS 仍带着 host —— _roots_table 的内置回落"
                         "把坏配置洗白了（DEFAULT_ROOTS 该只兜 suite，host 缺失就该在装配时炸）")
        with self.assertRaises(pr2.PackError) as ctx:
            pr2.resolve_files("wan3-30", task="lock")
        self.assertIn("根", str(ctx.exception), "抛了但没说是根表的问题：%s" % ctx.exception)

    def test_c2b_live_roots_missing_host_must_raise(self):
        """C2b｜同一件事在现网实例上验：ROOTS 里没有 host 时，lock 清单装配必须 PackError。"""
        pr = self.pr
        saved = pr.ROOTS.pop("host", None)
        self.addCleanup(lambda: pr.ROOTS.__setitem__("host", saved) if saved is not None else None)
        if saved is None:
            self.skipTest("现网 ROOTS 本来就没有 host 根（roots 表未落），本条不适用")
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", task="lock")

    def test_c3_broken_lock_edge_must_raise_not_shrink(self):
        """C3｜base 的 lock 边被改掉（删掉 @host/意图补充.md）→ registry.suite_files("lock") 必须抛。

        归因（lead 要我盯着的那条）：如果实现只是「照 pack 表出清单」而没有对基线做断言，
        它会**安静地返回一份少一条的清单**——线上表现是 lock 任务少读一份意图稿、不报错。
        那种形态本条判红（这正是 P1 该拦的静默降级），不许改成 assertIn/子集断言蒙过去。
        现状（2026-12-09 接线落地后实测）：**已 fail loud**，抛
        `RuntimeError: 路线包 wan3-30 的 task=lock 清单与 P1 基线不等（包缺
        ['host/意图补充.md']；包多 []）。基线见 registry 的 LOCK_FILES`——缺哪条、往哪边差，
        都点名了。本条再红 = 那段基线断言被摘掉，或 suite_files 退回直接 return 常量。
        """
        victim = norm_ref(HOST_SUPPLEMENT)          # host/意图补充.md（数据里写 @host/意图补充.md）

        def mutate(payload):
            removed = 0
            for pack in payload.get("packs") or []:
                if str(pack.get("id")) != "base":
                    continue
                for binding in pack.get("bindings") or []:
                    when = binding.get("when") if isinstance(binding.get("when"), dict) else {}
                    if str(when.get("task")) != "lock":
                        continue
                    for key in ("files", "overlay"):
                        values = binding.get(key)
                        if isinstance(values, list):
                            keep = [v for v in values if norm_ref(v) != victim]
                            removed += len(values) - len(keep)
                            binding[key] = keep
            return removed

        changed = self.apply_packs_patch(mutate, "C3 删 lock 边的 @host/意图补充.md")
        self.assertEqual(changed, 1, "注入了 %d 条（预期恰好 1 条）：base 的 task:lock 边形状与预期不符" % changed)
        try:
            got = registry_mod().suite_files("lock", "")
        except Exception:                           # noqa: BLE001  ← 这就是要的形状
            return
        wired = bool(re.search(r"pack|resolve_files", "".join(
            line for line in open(os.path.join(SKILLS, "registry.py"), encoding="utf-8").read().splitlines()
            if not line.strip().startswith("#"))[2000:]))
        self.fail("坏 pack 数据下 suite_files('lock') 没抛，返回了 %r（改动生效=%s）。归因：%s"
                  % (got, changed,
                     "registry.suite_files 仍在直接 return list(LOCK_FILES)，压根没吃 pack 表 —— "
                     "P1 接线点 3 未落，pack 改了线上无感" if not wired else
                     "接线了但没做基线断言：返回缺一条/不同的清单 = 静默降级，正是 fail-loud 要拦的形态"))

    def test_c4_unknown_model_must_not_default(self):
        """C4｜未知模型值当 legacy model 传进 resolve_files → 抛，不兜默认包（不静默当 wan3-30）。"""
        for bogus in ("happywan", "seedance-9", "gpt-5"):
            with self.subTest(model=bogus):
                with self.assertRaises(Exception) as ctx:
                    self.sc.resolve_files("P4", "1", "none", bogus, "1", False)
                self.assertNotIn("legacy", str(ctx.exception).lower())
        # 反过来：真 pack id 走 pack 入口要装得出清单（证明 C4 炸在「认不出锁值」，不是入口整个坏了）
        packed = self.sc.resolve_files_from_pack(PACK_BY_MODEL["h3"], "P4", "1", "none", "1", False)
        self.assertEqual(packed, self.sc._resolve_files_legacy("P4", "1", "none", "h3", "1", False))

    def test_c5_legacy_is_not_a_runtime_fallback(self):
        """C5｜运行时不许调用 golden 基线：把 _resolve_files_legacy 打成炸弹，新实现仍要正常出清单。"""
        registry = registry_mod()
        bomb = mock.Mock(side_effect=AssertionError("golden 基线被当成运行时兜底调用了"))
        with mock.patch.object(self.sc, "_resolve_files_legacy", bomb):
            for stage in STAGES:
                self.assertEqual(len(self.sc.resolve_files(stage, "1", "none", "h3", "1", False)) > 0, True,
                                 "stage=%s 在新实现下出空清单" % stage)
            self.assertEqual(bomb.call_count, 0,
                             "resolve_files 在运行时调了 _resolve_files_legacy（%d 次）：静默回落"
                             % bomb.call_count)
        # registry 自己那份切片器副本（_slice_module 又 exec 了一遍）同样不许吃基线
        reg_slice = registry._slice_module()
        with mock.patch.object(reg_slice, "_resolve_files_legacy",
                               mock.Mock(side_effect=AssertionError("registry 路径回落了基线"))):
            files = reg_slice.resolve_files("P4", "1", "none", "h3", "1", False)
            self.assertTrue(files, "registry 的切片器副本在新实现下出空清单")

    def test_c6_unknown_stage_must_not_silently_become_p3(self):
        """C6｜未知 stage 必须炸，不许「留个 stderr 就落 P3」。

        归因（实测 2026-12-09 09:0x）：接线后的 slice_context 对未知阶段只 print 一行
        `[slice_context] 未知阶段 'P7'：走 pack_resolver 的历史兼容位落 P3 基础清单…` 然后
        **照常返回 P3 的 7 条**。留痕 ≠ fail loud：简报头部写错阶段时现网照挂 P3 原文继续跑，
        正是 P1 要堵的静默回落（文件里那句注释自己写了「该兼容位按设计稿 §11 第 23 条 (c) 在
        P1 收口时删除」）。本条保持红，直到它变成抛异常。
        """
        silent = []
        for bogus in ("P7", "p9", "", "feed", "P9"):
            try:
                got = self.sc.resolve_files(bogus, "1", "none", "h3", "1", False)
            except Exception:                           # noqa: BLE001  ← 期望形态
                continue
            silent.append("%r -> %d 条（P3 基础清单 = %s）"
                          % (bogus, len(got), got == self.sc.resolve_files("P3", "1", "none", "h3", "1", False)))
        self.assertFalse(silent,
                         "未知 stage 没抛，静默落到了 P3：%s" % "; ".join(silent))

    def test_c7_bogus_pack_id_must_raise(self):
        """C7｜pack id 喂错必须炸；**直接点名 base 也算错**（底座不可选）。

        归因（实测）：`no-such-pack` / `wan3` / 空串都会 `PackError("未知 pack…")`——已 fail loud；
        但 `resolve_files_from_pack("base", …)` 装得出 6 条清单。pack_resolver 的守卫写成
        `status=="base" and pack_id != "base"`（为了继承链能读底座数据），于是**外部入口直接选
        base 就绕过了「底座不可选」**：拿到的是没有 wan3-30 replace/prepend 边的裸清单，
        现网表现为「换路线不报错、少挂 P4 的替换原文」。P1 收口要在消费侧入口挡掉 base。
        """
        bad = []
        for bogus in ("base", "no-such-pack", "wan3", ""):
            try:
                got = self.sc.resolve_files_from_pack(bogus, "P4", "1", "none", "1", False)
            except Exception:                           # noqa: BLE001
                continue
            bad.append("%r -> %r" % (bogus, got))
        self.assertFalse(bad, "这些坏 pack id 没炸：%s" % "; ".join(bad))


# ================================================================ D 组：ratchet 普查
class ModelPredicateRatchetTest(unittest.TestCase):
    """D 组：模型名字符串当判据用的命中数 —— 这是防回潮的那道闸。

    跑 `-s` 可以直接看清单；超基线时整张表进断言消息。
    基线在模块常量 `_RATCHET_MAX_TOTAL` / `_RATCHET_MAX_OPEN`，**只能降不能升**，
    降了要同步改这两个数字（改小 = 收口有进展；变大 = 回潮，本条判红）。

    实测口径（2026-12-09 接线落地后）：扫描面 136 个 py 文件；含模型名**字符串字面量**的行
    208 行 / 40 个文件；其中落在判定位置（比较 / 成员测试 / 集合字面量 / 正则 / 默认值 /
    model 键）的是 **71 处 / 22 个文件** = `_RATCHET_MAX_TOTAL`；再去掉本文件白名单
    （legacy 标签翻译层、golden 基线体、CLI choices、厂商契约层）后 **42 处**待收口
    = `_RATCHET_MAX_OPEN`。所以「26 个 py 文件带模型 token」这个旧估数两头都不对：
    字面量面 40 个文件、判据面 22 个文件。
    接线期间抓到的一次真实回潮：slice_context 新增 `MODEL_CHOICES = ["2.5","2.0","h3"]`，
    但 `add_argument("--model", …)` 那行仍写着自己的字面量列表——同一份值域抄了两遍，
    命中数一度从 72 抬到 73。修法：让 add_argument 吃 MODEL_CHOICES，然后把这个数字改成 72。
    """

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.sc = slicer()

    def test_d1_classifier_canary(self):
        """D1｜扫描器自检：五种判定形都要认得，prose 不能误报（规则一旦被改窄，ratchet 会假绿）。"""
        must_hit = (
            'if model == "h3":',
            'if model != "h3":',
            'if model in ("h3", "wan3"):',
            'if pname not in ("SEEDANCE_2_5", "SEEDANCE_2"):',
            'if "wan3" in blob:',
            'm = re.search(r"模型\\s*[:：]\\s*(MiniMax H3)", raw)',
            'model = locks.get("model") or "h3"',
            'IMG_LIMIT_BY_MODEL = {"h3": 9}',
        )
        must_miss = (
            'print("FAIL self-test: 合规 H3 Ref2VA 样例不应报错", iss)',
            'raise RuntimeError("封装稿必须按万相 3.0 官方公式写（总体描述、参考素材引用、分镜、台词）")',
            'lines.append("出镜路线：MiniMax H3 15秒（单段最长 15 秒）")',
            'lines.append("出镜路线：未选定")',
            'lines.append("静帧后端仍是 MiniMax-H3-Image")',
            'ap.add_argument("--path", help="待校验的 H3 稿件")',
        )
        for line in must_hit:
            with self.subTest(line=line[:40]):
                self.assertTrue(_classify_line(line), "该命中的判定形没命中：%s" % line)
        for line in must_miss:
            with self.subTest(line=line[:40]):
                self.assertFalse(_classify_line(line), "prose 被误判成判据：%s" % line)

    def test_d2_ratchet_total(self):
        """D2｜命中总数 ≤ _RATCHET_MAX_TOTAL（含白名单位置）。整张清单进消息，方便直接看。"""
        scanned, hits = scan_model_predicates()
        report = "\n".join("%s:%d  %s" % (path, number, text) for path, number, text in hits)
        sys.stdout.write("\n[D ratchet] 扫描 %d 个 py 文件，模型名判据命中 %d 处（上限 %d），涉及 %d 个文件\n%s\n"
                         % (len(scanned), len(hits), _RATCHET_MAX_TOTAL,
                            len(set(h[0] for h in hits)), report))
        self.assertGreaterEqual(len(scanned), 120,
                                "扫描面塌了（只扫到 %d 个文件）：目录规则被改坏，ratchet 会假绿" % len(scanned))
        self.assertLessEqual(len(hits), _RATCHET_MAX_TOTAL,
                             "模型名判据命中数 %d > 基线 %d —— 回潮。整张清单：\n%s"
                             % (len(hits), _RATCHET_MAX_TOTAL, report))

    def test_d3_ratchet_open_after_allowlist(self):
        """D3｜去掉显式白名单后的「待收口」命中数 ≤ _RATCHET_MAX_OPEN，并报告白名单里的失效项。"""
        scanned, hits = scan_model_predicates()
        open_hits = []
        used = set()
        for path, number, text in hits:
            entry = allow_for(path, text)
            if entry is None:
                open_hits.append((path, number, text))
            else:
                used.add(entry)
        stale = []
        for entry in _MODEL_TOKEN_ALLOWLIST:
            if entry not in used:
                stale.append("%s|%s" % (entry[0], entry[1] or "<整文件>"))
        report = "\n".join("%s:%d  %s" % h for h in open_hits)
        sys.stdout.write("[D ratchet] 白名单外待收口 %d 处（上限 %d）；白名单未命中 %d 条"
                         "（先登记的位或该行已改写，只报不红）：%s\n%s\n"
                         % (len(open_hits), _RATCHET_MAX_OPEN, len(stale), "; ".join(stale), report))
        self.assertLessEqual(len(open_hits), _RATCHET_MAX_OPEN,
                             "白名单外的模型名判据 %d > 基线 %d —— 新长出来的路由判据必须进 pack 数据。清单：\n%s"
                             % (len(open_hits), _RATCHET_MAX_OPEN, report))
        # 路由最该收口的位置必须仍在普查里（D1 的 canary 只验语法，这条验扫描面没被绕开）。
        # 守卫的对象是**扫描面**，不是命中数：文件迁干净后命中归零是成功，上一版按 faces 断言
        # 等于惩罚迁移（接线 agent 因此在各文件留了「认不出路线包就退回旧判据」的兜底）。
        # 口径与 tests/test_p2_equivalence.py::test_h 的 cleaned 分支一致（lead 2026-12-09）。
        faces = {path for path, _n, _t in hits}
        scanned_set = set(scanned)
        for name in ("end/gates.py", "Agents/checks.py", "AI/skills/registry.py"):
            self.assertIn(name, scanned_set, "扫描面不再包含 %s：D 组会假绿" % name)
            if name not in faces:
                sys.stdout.write("[D ratchet] %s 已迁干净（命中归零，文件仍在扫描面）\n" % name)
        # 白名单不许把路由面整个吞掉：这几处**只要还有命中**，就必须以「待收口」形态出现。
        # 命中归零（迁干净）不是洗白，是迁移完成——上一版把「不在开放清单里」一律判红，等于
        # 逼迁移方在每个文件留一行旧判据兜底；口径与 test_h 的 cleaned 分支一致（lead 2026-12-09）。
        open_faces = {path for path, _n, _t in open_hits}
        hit_faces = {path for path, _n, _t in hits}
        for name in _MUST_REMAIN_OPEN:
            if name in hit_faces:
                self.assertIn(name, open_faces,
                              "%s 的模型名判据被白名单吃掉了——白名单正在把待收口的路由面洗白" % name)
            else:
                sys.stdout.write("[D ratchet] %s 已迁干净（无命中，无需留在开放清单）\n" % name)

    def test_d4_assembly_functions_carry_no_model_literal(self):
        """D4｜运行时装配函数的**函数体**里不许出现模型名常量（比按行计数更硬的防回潮）。

        按 AST 取常量、跳过 docstring：`pack_for_model` 的 docstring 里写「h3 / 2.5 / 2.0」不算违规，
        但 `if model == "h3":` 算。路径型字面量（`…/wan-adapter.md`）不吃这条——它是文件名不是判据。
        归因：装配权交出后，这条函数链上任何模型名比较都意味着判据又长回了代码里。
        """
        sc = self.sc
        offenders = []
        for name in _ASSEMBLY_FUNCTIONS:
            func = getattr(sc, name, None)
            if func is None:
                offenders.append("%s（归因：接线未落地，函数不存在）" % name)
                continue
            for value in _string_constants_in(func):
                if "/" in value or value.endswith(".md"):
                    continue
                if _MODEL_TOKEN_RE.search(value):
                    offenders.append("%s() 里的字符串常量 %r" % (name, value))
        self.assertFalse(offenders, "运行时装配链上出现模型名常量：%s" % "; ".join(offenders))


# ================================================================ E 组：CLI 与自测面
class CliSurfaceTest(unittest.TestCase):
    """E 组：CLI、包内自测、以及 build_slice → resolve_files 的调用形态都不能破。"""

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.sc = slicer()

    def run_cli(self, *args):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, SLICE_PATH, *args], capture_output=True,
                              text=True, encoding="utf-8", env=env, cwd=REPO)

    def test_e1_self_test_exit_zero(self):
        """E1｜`--self-test` 必须 exit 0（它现在自带接线自检 + 768 组基线逐位）。"""
        result = self.run_cli("--self-test")
        self.assertEqual(result.returncode, 0, "self-test 非 0：%s\n%s" % (result.stdout[-800:], result.stderr[-2000:]))
        self.assertIn("PASSED", result.stdout)

    def test_e2_pack_flag_equals_model_flag(self):
        """E2｜`--stage P4 --model h3` 与 `--stage P4 --pack wan3-30` 两条 stdout 必须一致。

        装配部分（coverage 清单 + 原文）已经等价；差异只会在**续页回显那一行**——
        `--pack` 生效时 CLI 仍把默认 `--model 2.5` 一起回显，等于给用户一条自相矛盾的续页命令。
        这条按 lead 的契约保留为红/绿判据，红了会直接把差集打在消息里。
        """
        legacy = self.run_cli("--stage", "P4", "--model", "h3")
        packed = self.run_cli("--stage", "P4", "--pack", "wan3-30")
        self.assertEqual(legacy.returncode, 0, "--model h3 失败：%s" % legacy.stderr[-1500:])
        self.assertEqual(packed.returncode, 0,
                         "--pack wan3-30 失败（归因：CLI 还没有 --pack 位，P1 接线点未落）：%s"
                         % packed.stderr[-1500:])
        # 先验装配等价（把「原文挂载」与「命令回显」分开归因）
        def mounted(text):
            return [line for line in (text or "").splitlines()
                    if line.startswith("- `") or line.startswith("## 原文 `")]
        self.assertEqual(mounted(legacy.stdout), mounted(packed.stdout),
                         "--pack 与 --model 装配出的原文清单不同（这才是真问题，回显差异另算）")
        self.assertEqual(legacy.stdout, packed.stdout,
                         "两条 stdout 不一致。装配行相同，差异只在：\n%s"
                         % "\n".join(line for line in
                                     difflib.unified_diff(legacy.stdout.splitlines(),
                                                          packed.stdout.splitlines(),
                                                          lineterm="", n=0)))

    def test_e3_package_stability_test_still_green(self):
        """E3｜包内 test_slice_stability 必须仍 exit 0：它 patch.object(slicer, "resolve_files")，
        并用 `resolve_files(stage, source=…, previs=True)` 与 `resolve_files('P0')` 两种形态调用。"""
        result = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", STABILITY_DIR, "-p", "test_slice_stability.py"],
            capture_output=True, text=True, encoding="utf-8", cwd=REPO)
        self.assertEqual(result.returncode, 0,
                         "包内稳定性测试红了（接线破了它的调用形态）：\n%s\n%s"
                         % (result.stdout[-1500:], result.stderr[-3000:]))

    def test_e4_build_slice_calls_module_global_resolve_files(self):
        """E4｜build_slice/build_estimate 必须走**模块全局** resolve_files（late binding）。

        接线时若改成直接调 `resolve_files_from_pack(...)` 或存成局部别名，包内测试的
        `patch.object(slicer, "resolve_files", return_value=[...])` 就失效了——那是 E3 的隐式契约。
        """
        recorded = []
        original = self.sc.resolve_files

        def spy(*args, **kwargs):
            recorded.append((args, kwargs))
            return original(*args, **kwargs)

        with mock.patch.object(self.sc, "resolve_files", spy):
            out = self.sc.build_slice("P3", source="3", previs=True, max_lines_per_file=5)
        self.assertTrue(recorded, "build_slice 没有调用模块全局 resolve_files：patch 点断了")
        first_args, first_kwargs = recorded[0]
        self.assertEqual(first_args[0] if first_args else first_kwargs.get("stage"), "P3",
                         "第一个位置参数不再是 stage（位序变了）")
        self.assertTrue(any(kwargs.get("source") == "3" or (len(args) > 4 and args[4] == "3")
                            for args, kwargs in recorded),
                        "source 轴不再进 resolve_files（包内测试的 resolve_files(stage, source=…, previs=True) 会落空）")
        for stage in ("P0", "P1"):
            self.assertIn("sd-recon-engine/references/intel-card.md",
                          self.sc.resolve_files(stage, source="3", previs=True),
                          "source=3 的 recon 轴在 stage=%s 丢了（包内测试钉的就是这两档）" % stage)
        self.assertFalse(any("p45-previs" in p for p in self.sc.resolve_files("P0")),
                         "resolve_files('P0') 单参形态不再成立（包内测试就是这么调的）")
        self.assertIn("sd-storyboard-engine/references/p45-previs-storyboard.md",
                      self.sc.resolve_files("P0", source="3", previs=True),
                      "previs 轴不再追加预演稿")
        self.assertIn("coverage / 未加载清单", out)

    def test_e5_registry_consumers_still_mount(self):
        """E5｜registry 的两个真实消费点仍出得来东西（接线后不能把现网挂载面打断）。"""
        registry = registry_mod()
        brief = ("任务：提示词封装\n阶段：P4\n赛道：1\n素材来源：1\n动作强度：none\n模型：h3\n素材形态：M1\n")
        route = registry.parse_route(brief, "P4")
        self.assertEqual(route["stage"], "P4")
        self.assertEqual(route["model"], "h3", "legacy model 标签都不对了，pack 键更无从谈起")
        self.assertEqual(route.get("pack"), PACK_BY_MODEL["h3"],
                         "归因（P1 接线未落地）：parse_route 还不吐 pack 键（装配数据源没接到路由结果里）")
        files = registry.suite_files("feed", brief)
        self.assertEqual(files, self.sc.resolve_files("P4", "1", "none", "h3", "1", False),
                         "suite_files('feed') 与切片器不再同一份清单（两个入口分叉）")
        self.assertTrue(files[0].startswith(("short-drama-director/", "sd-")), "feed 清单形状变了：%r" % files[:2])
        pack_text = registry.load_skill_pack(None, brief, "P4")
        self.assertIn("sd-feed-engine/SKILL.md", pack_text, "load_skill_pack 没挂上 feed 门")

    def test_e6_pack_flag_smoke_for_every_pack(self):
        """E6｜每个可选 pack 都能从 CLI 装出 P4 清单（--pack 不是只对着 wan3-30 写死的）。"""
        pr = resolver()
        for pack_id in ("wan3-30", "happywan-45", "seedance-prompts", "minih3-15"):
            with self.subTest(pack=pack_id):
                refs = pr.to_suite_refs(pr.resolve_files(pack_id, stage="P4"))
                self.assertTrue(refs, "pack %s 的 P4 装配为空" % pack_id)
                self.assertEqual(len(refs), len(set(refs)), "pack %s 的清单有重复项" % pack_id)


# ================================================================ F 组：import 期不得读盘
class ImportTimeDiskTest(unittest.TestCase):
    """F 组：装配数据源换成 pack 表后，**import 期不许碰磁盘**。

    归因背景（lead 2026-12-09）：registry 曾在 import 期构造 `_MERGE_SHAPE`，把
    「config/route_packs.json 读不到」放大成整个 `AI/api.py` 起不来（配置缺失 = 服务不可用）。
    另一个 agent 正把它改成惰性（`_LazyMergeShape.materialize()` 在首次取用时才读盘）；
    本组就是钉这个不变式的：读盘可以，但只能读在**调用**上。
    跑法：这三条各起一个子进程（约 0.5s/条），不污染本进程的模块缓存。
    """

    maxDiff = None

    def _run(self, body):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
                   PYTHONPATH=REPO + os.pathsep + env_pythonpath())
        return subprocess.run([sys.executable, "-c", body], capture_output=True,
                              text=True, encoding="utf-8", env=env, cwd=REPO)

    def test_f1_import_registry_exit_zero(self):
        """F1｜正常态：`import AI.skills.registry` 子进程必须 exit 0（现网 api.py 的起法）。"""
        result = self._run("import AI.skills.registry as r; print('OK', bool(r.suite_files))")
        self.assertEqual(result.returncode, 0,
                         "import registry 失败（AI/api.py 会整块起不来）：\n%s\n%s"
                         % (result.stdout[-800:], result.stderr[-1500:]))
        self.assertIn("OK", result.stdout)

    def test_f2_broken_pack_table_defers_to_call(self):
        """F2｜把 pack 表读口打坏：**import 仍不抛**，而 `suite_files("lock","")` **必须抛**。

        两半都算不变式：前半红了 = 接线又在 import 期读盘（配置缺失放大成服务起不来）；
        后半红了 = 惰性被实现成「读不到就用 LOCK_FILES 兜底」，那正是本文件 C 组要拦的静默降级。
        异常类型按实现给（RuntimeError 或 pack_resolver.PackError 之一），但必须抛。
        """
        body = r"""
import importlib.util, sys, os
REPO = sys.argv[1]
sys.path.insert(0, REPO)
spec = importlib.util.spec_from_file_location("pack_resolver",
                                             os.path.join(REPO, "pack_resolver.py"))
pr = importlib.util.module_from_spec(spec)
sys.modules["pack_resolver"] = pr          # slice_context._pack_resolver() 会复用这份（realpath 相同）
spec.loader.exec_module(pr)

def boom(*a, **k):
    raise RuntimeError("IMPORT_TIME_PACK_READ")

pr.load_packs = boom
pr.PACKS_PATH = os.path.join(REPO, "config", "definitely_missing_route_packs.json")
try:
    from AI.skills import registry
except BaseException as exc:
    print("IMPORT_FAIL %s %s" % (type(exc).__name__, str(exc)[:300]))
    raise SystemExit(3)
print("IMPORT_OK")
try:
    got = registry.suite_files("lock", "")
except BaseException as exc:
    print("CALL_RAISED %s %s" % (type(exc).__name__, str(exc)[:300]))
    raise SystemExit(0)
print("CALL_RETURNED %r" % (list(got),))
raise SystemExit(4)
"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-c", body, REPO], capture_output=True,
                                text=True, encoding="utf-8", env=env, cwd=REPO)
        outcome = (result.stdout or "").strip().splitlines()
        detail = "%s\n%s" % ("\n".join(outcome)[-600:], (result.stderr or "")[-1200:])
        if result.returncode == 3:
            self.fail("归因：registry 在 import 期就读路线包（惰性化没落/又被改回模块级求值），"
                      "config 缺失会变成 AI/api.py 起不来。子进程输出：\n%s" % detail)
        self.assertEqual(result.returncode, 0,
                         "子进程没按预期收口（期望 rc=0：import 成功 + 调用抛）。\n%s" % detail)
        self.assertIn("IMPORT_OK", result.stdout)
        self.assertIn("CALL_RAISED", result.stdout,
                      "归因：suite_files('lock') 在 pack 表读不到时**返回了清单**（多半是回落 "
                      "LOCK_FILES 常量）——静默降级。\n%s" % detail)
        kind = [line for line in outcome if line.startswith("CALL_RAISED")][0].split()[1]
        self.assertIn(kind, ("RuntimeError", "PackError"),
                      "抛了，但类型是 %s：按契约该是 RuntimeError 或 pack_resolver.PackError" % kind)

    def test_f3_baseline_constants_still_the_source(self):
        """F3｜三张基线常量仍在 registry 模块里，且 pack 表可用时与 suite_files 逐位相等。

        这条专门防「把惰性做成用常量兜底」：常量**只能当对照基准**（P2 末删），
        不能当读不到包表时的答案——后半句由 F2 管，前半句在这里钉住。
        """
        registry = registry_mod()
        for name in ("LOCK_FILES", "SCRIPT_FILES", "BOARD_FILES"):
            value = getattr(registry, name, None)
            self.assertIsNotNone(value, "归因：registry.%s 被提前删了（golden 基线要留到 P2 末）" % name)
            self.assertTrue(isinstance(value, (tuple, list)) and value, "%s 不是非空序列" % name)
        self.assertEqual(list(registry.suite_files("lock", "")), list(registry.LOCK_FILES))
        self.assertEqual(list(registry.suite_files("script", "")), list(registry.SCRIPT_FILES))
        self.assertEqual(list(registry.suite_files("board", "")), list(registry.BOARD_FILES))
        # 惰性化后 _MERGE_SHAPE 必须是「取用才读盘」的对象，而不是 import 期就算好的 dict
        merge = getattr(registry, "_MERGE_SHAPE", None)
        self.assertIsNotNone(merge, "registry 不再有 _MERGE_SHAPE：接线改了结构，本条要跟着改写（先看归因）")
        self.assertFalse(isinstance(merge, dict),
                         "_MERGE_SHAPE 又是 import 期算好的 dict（%r）：F2 那条不变式会被退回"
                         % type(merge).__name__)

    def test_f4_importing_slicer_does_not_read_disk(self):
        """F4｜切片器自己也一样：import 不读 pack 表，调用才读（`--help`/`--self-test` 要能起）。"""
        body = r"""
import importlib.util, sys, os
REPO = sys.argv[1]
sys.path.insert(0, REPO)
spec = importlib.util.spec_from_file_location("pack_resolver",
                                             os.path.join(REPO, "pack_resolver.py"))
pr = importlib.util.module_from_spec(spec)
sys.modules["pack_resolver"] = pr
spec.loader.exec_module(pr)

def boom(*a, **k):
    raise RuntimeError("PACK_TABLE_READ_AT_IMPORT")

pr.load_packs = boom
spec2 = importlib.util.spec_from_file_location(
    "slice_context", os.path.join(REPO, "AI/skills/manju-laoli-skill/short-drama-director/scripts/slice_context.py"))
sc = importlib.util.module_from_spec(spec2)
sys.modules["slice_context"] = sc
try:
    spec2.loader.exec_module(sc)
except BaseException as exc:
    print("IMPORT_FAIL %s %s" % (type(exc).__name__, str(exc)[:200]))
    raise SystemExit(3)
print("IMPORT_OK")
try:
    got = sc.resolve_files("P4", "1", "none", "h3", "1", False)
except BaseException as exc:
    print("CALL_RAISED %s" % type(exc).__name__)
    raise SystemExit(0)
print("CALL_RETURNED %d 条" % len(got))
raise SystemExit(4)
"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-c", body, REPO], capture_output=True,
                                text=True, encoding="utf-8", env=env, cwd=REPO)
        detail = "%s\n%s" % ((result.stdout or "").strip()[-600:], (result.stderr or "")[-1200:])
        if result.returncode == 3:
            self.fail("归因：import slice_context 就读盘（CLI 在坏配置下连 --help 都起不来）：\n%s" % detail)
        self.assertEqual(result.returncode, 0, "子进程没按预期收口：\n%s" % detail)
        self.assertIn("IMPORT_OK", result.stdout)
        self.assertIn("CALL_RAISED", result.stdout,
                      "归因：pack 表读不到时 slice_context.resolve_files 仍返回了清单 = 静默回落\n%s" % detail)


# ================================================================ G 组：only 分支差异普查
def env_pythonpath():
    return os.environ.get("PYTHONPATH", "")


# 旧实现（git HEAD 的 registry.suite_files / load_skill_pack 同一段）对「只加载」的处理：
#   先按前缀筛，再把 wan-adapter **无条件插到首位**——筛空了也插，于是旧实现能在
#   「本阶段根本没有 feed 门原文」的阶段凭空交出一份壳原文。新实现改成按包判定并报错。
def legacy_apply_only(files, only, model):
    if not only:
        return list(files)
    kept = [item for item in files if str(item).startswith(only)]
    if only.startswith("sd-feed-engine/") and str(model).lower() == "h3" and WAN_ADAPTER not in kept:
        kept.insert(0, WAN_ADAPTER)
    return kept


def only_reachability():
    """`{前缀: 唯一可能在现网出现的阶段}`，取自 end/stage_runner 的三张真表。

    机理（stage_runner.py:1509 `mount_header`）：`只加载：` 那一行**只在
    `stage == named_stage(only)` 时才写**；不在 `_ENGINE` 表里的前缀（sd-decision-engine/ 等）
    连 prefix 都取不到 → 任何阶段都不会出现。现网 import 不了 end 时退回本地镜像表，
    并在 G1 里比对镜像与真表（分叉就红，免得镜像悄悄过期）。
    """
    try:
        from end import stage_runner as sr
    except Exception:                                       # noqa: BLE001
        sr = None
    mirror_engine = {
        "script": "sd-script-engine/", "asset": "sd-asset-engine/",
        "storyboard": "sd-storyboard-engine/", "feed": "sd-feed-engine/",
        "recon": "sd-recon-engine/", "R1": "sd-real-engine/",
        "R2": "sd-combat-engine/", "R3": "sd-xuanhuan-engine/",
    }
    mirror_codes = {"recon": "P1", "script": "P1", "asset": "P2", "storyboard": "P3",
                    "seam": "P3", "feed": "P4"}

    def named_stage(token):
        if token == "combat":
            return "storyboard"
        return token if token in ("recon", "script", "asset", "storyboard", "feed") else "feed"

    engine = dict(mirror_engine) if sr is None else dict(getattr(sr, "_ENGINE", mirror_engine))
    codes = dict(mirror_codes) if sr is None else dict(getattr(sr, "_STAGE_CODE", mirror_codes))
    out = {}
    for token, prefix in engine.items():
        name = named_stage("combat" if token in ("R1", "R2", "R3") else token)
        if sr is not None:
            name = sr.named_stage("combat" if token in ("R1", "R2", "R3") else token)
        out[prefix] = codes.get(name, "P4")
    return out, engine, codes, sr


class OnlyDivergenceCensusTest(unittest.TestCase):
    """G 组：registry 接线后「只加载」分支的新旧差异，必须锁在生产构造不出来的那类里。

    矩阵（**全量、不抽样**，所以数字与 lead 手算的 640 对得上）：
        6 stage × 13 个 `只加载` 前缀 × 3 个 legacy model（h3 / 2.5 / 2.0）× 128 条轴组合
        （track 4 × source 4 × combat 4 × previs 2 = 128）= 29952 组比对，约 45s。
        差异只出自 h3 档（2.5/2.0 在旧实现里没有模型分支），但它们同样要跑：
        防的是「新实现给非 h3 档也长出 only 分叉」。
    为什么不抽样：差异是「整条 (stage, only) 带」形状的（每条带 128 组齐涨齐落），
    抽样只会把同一个前提变成假设，省下的时间不值得。
    """

    maxDiff = None
    _SWEEP = None

    STAGES = STAGES
    EXTRA_ONLY = ("sd-decision-engine/", "sd-jieshuo-engine/", "sd-overseas-engine/",
                  "sd-qc-engine/", "short-drama-director/references/")

    @classmethod
    def setUpClass(cls):
        cls.sc = slicer()
        cls.registry = registry_mod()
        cls.reachable, cls.engine, cls.codes, cls.sr = only_reachability()
        cls.only_values = sorted(set(cls.engine.values())) + list(cls.EXTRA_ONLY)

    @classmethod
    def sweep(cls):
        if cls._SWEEP is not None:
            return cls._SWEEP
        if not hasattr(cls.registry, "_apply_only"):
            raise AssertionError("归因（等 registry 接线落地）：registry 没有 _apply_only()，"
                                 "「只加载」分支还没成形，G 组无从比对")
        divergent = []
        identical = 0
        for stage in cls.STAGES:
            for only in cls.only_values:
                for model in MODELS:
                    for track, source, combat, previs in itertools.product(
                            TRACKS, SOURCES, COMBATS, PREVIS):
                        legacy = cls.sc._resolve_files_legacy(stage, track, combat, model,
                                                              source, previs)
                        old = legacy_apply_only(legacy, only, model)
                        brief = ("阶段：%s\n赛道：%s\n来源：%s\n动作档：%s\n模型：%s\n"
                                 "素材形态：M1\n只加载：%s\n" % (stage, track, source, combat,
                                                                 model, only))
                        route = cls.registry.parse_route(brief, stage)
                        try:
                            new = cls.registry._apply_only(
                                route, cls.sc.resolve_files(stage, track, combat, model, source,
                                                            previs))
                            error = None
                        except Exception as exc:            # noqa: BLE001  ← 新实现抛是「差异」的一类
                            new = None
                            error = "%s: %s" % (type(exc).__name__, str(exc)[:80])
                        if error is not None or (new or None) != (old or None):
                            divergent.append((stage, only, model, track, source, combat, previs,
                                              error, tuple(old), tuple(new or ())))
                        else:
                            identical += 1
        cls._SWEEP = (divergent, identical)
        return cls._SWEEP

    def test_g1_divergences_are_unreachable_in_production(self):
        """G1｜每条差异都必须满足「only 的段名 ≠ 当前 stage」（= mount_header 写不出这行）。"""
        divergent, identical = self.sweep()
        reachable_hits = [d for d in divergent if self.reachable.get(d[1]) == d[0]]
        shapes = sorted({"%s × %s × model=%s" % (d[0], d[1], d[2]) for d in divergent})
        sys.stdout.write("[G only 普查] 比对 %d 组：等 %d、差 %d；差异形状：%s\n"
                         % (len(divergent) + identical, identical, len(divergent), "; ".join(shapes)))
        self.assertFalse(reachable_hits,
                         "真回归：%d 组差异发生在**生产可达**的 (stage, only) 配对上"
                         "（mount_header 会写出这一行）。前 3 组：\n%s"
                         % (len(reachable_hits),
                            "\n".join("%s only=%s model=%s err=%s old=%s new=%s"
                                       % (d[0], d[1], d[2], d[7], d[8][:2], d[9][:2])
                                       for d in reachable_hits[:3])))

    def test_g2_divergence_total_ratchet(self):
        """G2｜差异总数 ≤ `_ONLY_DIVERGENCE_BASELINE`，且差异**只允许**是已知那一类。

        已知类 = `only == "sd-feed-engine/"` 且 stage ≠ P4 且 model == "h3"：
        旧实现凭空插 wan-adapter 交出一份壳原文，新实现按包判定「本阶段没有 feed 门原文」→ 抛。
        出现别的形状（别的段名、别的 model、或 P4 自己）就是新问题，判红而不是放宽。
        """
        divergent, _identical = self.sweep()
        unknown = [d for d in divergent
                   if not (d[1] == "sd-feed-engine/" and d[0] != "P4" and d[2] == "h3")]
        self.assertLessEqual(len(divergent), _ONLY_DIVERGENCE_BASELINE,
                             "「只加载」差异 %d > 基线 %d —— 回潮（旧实现又赢了，或新实现多炸了一批）"
                             % (len(divergent), _ONLY_DIVERGENCE_BASELINE))
        self.assertFalse(unknown,
                         "差异里冒出未知形状 %d 组（前 3）：\n%s"
                         % (len(unknown), "\n".join("%s only=%s model=%s err=%s"
                                                     % (d[0], d[1], d[2], d[7]) for d in unknown[:3])))

    def test_g3_reachable_pairs_are_bitwise_equal(self):
        """G3｜生产可达的 (stage, only) 配对逐位相等：现网真会走的那几条，一条都不许差。"""
        divergent, _identical = self.sweep()
        checked = [prefix for prefix, stage in self.reachable.items()
                   if stage in self.STAGES and prefix in self.only_values]
        self.assertGreaterEqual(len(checked), 8, "可达表空了，G3 会假绿：%r" % self.reachable)
        hits = [d for d in divergent if d[1] in self.reachable and self.reachable[d[1]] == d[0]]
        self.assertFalse(hits, "现网可达的只加载配对出现差异：%s" % sorted({(d[0], d[1]) for d in hits}))

    def test_g4_reachability_table_matches_production(self):
        """G4｜可达性表与 end/stage_runner 的真表同源（镜像过期就红，别让 G1 靠假表绿）。"""
        self.assertEqual(sorted(set(self.engine.values())), sorted(self.only_values[:8]),
                         "_ENGINE 的前缀集合变了：G 组的 only 取值面要跟着改")
        if self.sr is None:
            self.skipTest("本进程 import 不到 end.stage_runner，只能信本地镜像表")
        for token in ("combat", "feed", "recon", "script"):
            self.assertEqual(self.sr.named_stage(token),
                             {"combat": "storyboard", "feed": "feed", "recon": "recon",
                              "script": "script"}[token],
                             "named_stage 变了，可达表要重算")



if __name__ == "__main__":
    unittest.main(verbosity=2)
