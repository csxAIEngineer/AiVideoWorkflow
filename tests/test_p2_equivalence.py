# -*- coding: utf-8 -*-
"""P2 第一批 · 「模型名当判据」迁移的**行为等价证据面**。

职责边界（lead 2026-12-09）：本文件**只做证据，不改行为**。生产代码一行不碰；
`locks.py` / `end/render/*`（agent A）与 `end/gates.py` / `end/server.py`（agent B）
正在被并行迁移，所以本文件的每条断言都是「当前实现 == 迁移前基线」：

  * 红了 = 行为变了。要么是他们把判据搬的时候改坏了（这正是本文件存在的意义），
    要么是一次**有意**的行为变更 → 由 lead 读差异清单后重新生成基线。
  * **不许为了让它绿而放宽断言**（不许把逐项相等改成总数相等、不许改成"存在即可"）。

被固定的可观测面（`tests/fixtures/p2_baseline.json` 的每一节）：
  1. locks_matrix        —— clip_limit / pack_limit / segment_limit / seam_needed
                            锁值 12 档 × duration_seconds 6 档（含调用形态 model= / locks=）
  2. validator_model     —— end/gates.py:272 推导结果（拦 run_script 取真实 argv）
  3. continuity          —— continuity_caps(preview/generate/缺省) + choose_continuity
                            D 9 档 × caps 2 组 × 决策树变体 5 组
  4. reference_caps      —— seam_ledger.reference_id_cap / prompts.H3_MAX_REFERENCE_IMAGES
                            + cap_reference_ids 的截断结果
  5. feed_instruction    —— stage_runner feed 指令块「最后一刀不超过 N 秒」的 N、选壳结果
  6. prompt_numbers      —— 三段提示词原文里被写死的秒数（凑满 N / 最长 N / 最后一刀 N）
  7. packing_groups      —— group_shot_durations 在同样锁值下的分组（锁值→分组的唯一通路）
  8. clamp               —— workflow_from_spec._clamp_duration 的钳位上界
  9. ratchet_census      —— D 组普查命中数（总数 / 待收口 / 分文件），只许降不许升
 10. pack_resolver_purity—— pack_resolver.py 里模型名判据 grep 必须为 0
 11. structure_guard     —— end/ Agents/ 的 pack 读取必须走 pack_resolver 公开 API

跑法：
  .venv-test/bin/python -m pytest tests/test_p2_equivalence.py -q -o addopts= -p no:warnings
  .venv-test/bin/python tests/test_p2_equivalence.py --report     # 只看当前实测（含矛盾清单）
重新生成基线（**只在 lead 评审完差异之后**）：
  P2_WRITE_BASELINE=1 .venv-test/bin/python tests/test_p2_equivalence.py

提示词原文快照（第 2 节交付）在 `tests/fixtures/prompts/`：那是 **P2.5 行为变更的审阅面**，
本轮**只采集不比对**（内容必然随 prose 清理而变），只断言"文件存在且非空"。
"""

import ast
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FIXTURES = os.path.join(ROOT, "tests", "fixtures")
BASELINE_PATH = os.path.join(FIXTURES, "p2_baseline.json")
PROMPTS_DIR = os.path.join(FIXTURES, "prompts")
WRITE_BASELINE = bool(os.environ.get("P2_WRITE_BASELINE"))

# ---------------------------------------------------------------- 输入面（固定，别随手加档）
# 锁值 7 档是任务指定的；另外 5 档是把「锁值到底被归一化到什么」钉住：
# 浮点档（JSON 里 2.5 存成 number 完全可能）、大小写、带空格、None。
LOCK_VALUES = ("h3", "2.5", "2.0", "wan3", "wan", "", "unknown-model",
               2.5, 2.0, "H3", " h3 ", None)
DURATIONS = (None, 15, 30, 45, 60, 300)
CAPS_SETS = {
    "wan3_all_true": {"extend": True, "reference_video": True, "first_frame": True},
    "extend_false": {"extend": False, "reference_video": True, "first_frame": True},
}
CONTINUITY_DURATIONS = (4, 10, 15, 25, 29, 30, 35, 45, 60)
# choose_continuity 的五条分支：(prev_exists, temporal, consistency)
CONTINUITY_VARIANTS = (
    ("prev_temporal", (True, True, True)),
    ("no_prev", (False, True, True)),
    ("temporal_no_consistency", (True, True, False)),
    ("static_consistency", (True, False, True)),
    ("static_bare", (True, False, False)),
)
# 封装分组的样本镜表：一组跨 30 秒、一组刚好踩线、一组短镜头碎片
SHOT_SETS = {
    "s56": (6, 5, 5, 6, 6, 4, 6, 7, 5, 6),
    "s36": (12, 12, 12),
    "s21": (7, 7, 7),
}
REFERENCE_IDS = tuple("图%d" % index for index in range(1, 13))   # 12 张，必然越过任何上限

# pack_resolver 允许被 end/ Agents/ 直接调用的公开 API（**函数/类级**，不含路径常量）。
# 白名单是"评审过"的清单，不是"从模块里自动抓"的：新增一条要显式写在这里，
# test_structure_guard 会同时校验它仍是 pack_resolver 里真实存在的公开名。
PACK_RESOLVER_PUBLIC_API = (
    "PackError", "RuntimePack",
    "alias_map", "binding_edges", "derive_pack_facts", "digest",
    "gap_report", "is_legacy_ref", "load_manifests", "pack_index",
    "pack_for_locks", "pack_shell", "ref_abs", "ref_display",
    "ref_exists", "ref_owner", "ref_path", "ref_text",
    "manifest_files", "render_capability_card", "resolve_files",
    "resolve_pack", "resolve_slots", "reverse_index",
    "roots_problems", "shell_gap_items", "shell_key", "skill_dirs",
    "sort_bindings", "split_ref", "stale_number_items", "stale_number_lines",
    "to_display_refs", "to_suite_refs",
)
# 结构守卫的扫描面与"直接读包文件"的形态
_GUARD_DIRS = ("end", "Agents")
_GUARD_SKIP_DIRS = {"__pycache__", "migrations", "repair_rules"}
# 第 3 节那条 grep 的等价正则：`model == "h3"` / `"wan3" in` / `in ("h3"`
_PACK_RESOLVER_PREDICATE_RE = re.compile(r'model == "h3"|"wan3" in|in \("h3"')
_LAST_CUT_RE = re.compile(r"最后一刀不超过\s*([0-9.]+)\s*秒")
_FILL_RE = re.compile(r"每段尽量凑满\s*([0-9.]+)\s*秒")
_SHOT_MAX_RE = re.compile(r"单镜最长\s*([0-9.]+)\s*秒")
_MODEL_LINE_RE = re.compile(r"(?m)^模型：(.*)$")


# ================================================================ 采集工具
def _lock_key(value):
    """把锁值映射成稳定可排序的 JSON 键。"""
    if value is None:
        return "<None>"
    if isinstance(value, (int, float)):
        return "<float:%s>" % value
    text = str(value)
    if text == "":
        return "<empty>"
    if text != text.strip():
        return "<sp:%s>" % text.strip()
    return text


def _safe(call, *args, **kwargs):
    """探针包一层：API 被改名/删掉时记成 __error__，让差异清单点名归因，而不是炸采集。"""
    try:
        return call(*args, **kwargs)
    except Exception as exc:                      # noqa: BLE001  ← 采集面必须兜住
        return "__error__:%s: %s" % (type(exc).__name__, exc)


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _numbers(pattern, text):
    found = []
    for match in pattern.finditer(str(text or "")):
        found.append(match.group(1))
    return found


# ---------------------------------------------------------------- 面 1：locks 矩阵
def collect_locks_matrix():
    import locks

    matrix = {}
    for value in LOCK_VALUES:
        key = _lock_key(value)
        row = {
            "segment_limit": _safe(locks.segment_limit, value),
            "clip_limit_model": _safe(locks.clip_limit, model=value),
            "clip_limit_locks": _safe(locks.clip_limit, locks={"model": value}),
            "pack_limit_model": _safe(locks.pack_limit, model=value),
            "pack_limit_locks": _safe(locks.pack_limit, locks={"model": value}),
            "seam_needed": {},
            "flags": {},
        }
        pack = row["pack_limit_model"]
        for seconds in DURATIONS:
            probe = {"model": value, "duration_seconds": seconds}
            row["seam_needed"][str(seconds)] = _safe(locks.seam_needed, probe)
            # 矛盾位：pack_limit 说"这一刀最多 N 秒"，seam_needed 却说"不用段缝"。
            # D=300 / 未知模型 时现在就是自相矛盾的（见 --report 输出）。
            if isinstance(pack, int) and seconds:
                row["flags"][str(seconds)] = bool(float(seconds) > float(pack)
                                                  and row["seam_needed"][str(seconds)] is False)
        # prepare_locks 的默认补锁：空模型在入口处就被写成 h3，等于"锁值即路线"的另一半。
        # _seams 那一格钉的是"300 秒的片会不会问段缝"：未知模型 → seam_needed False → 直接置
        # seams=[]（当成单段），而 pack_limit 仍按 30 拆成 10 个单元 —— 现在就是矛盾的。
        row["prepare_locks_model"] = _safe(lambda v=value: locks.prepare_locks(
            {"model": v, "duration_seconds": 300, "aspect": "9:16",
             "track": "1", "source": "1", "seams": None}).get("model"))
        row["prepare_locks_seams_300"] = _safe(lambda v=value: locks.prepare_locks(
            {"model": v, "duration_seconds": 300, "aspect": "9:16",
             "track": "1", "source": "1", "seams": None}).get("seams"))
        row["pending_question_300"] = _safe(lambda v=value: (locks.pending_question(
            {"model": v, "duration_seconds": 300, "aspect": "9:16", "track": "1",
             "source": "1", "style_look": "x", "combat": "R1", "seams": None}) or {}).get("id"))
        matrix[key] = row
    return matrix


def collect_contradictions(matrix):
    """把矩阵里已经自相矛盾的格子单独列一份，供 --report 直接念出来。"""
    out = []
    for key, row in sorted(matrix.items()):
        pack = row.get("pack_limit_model")
        for seconds, flagged in sorted(row.get("flags", {}).items()):
            if flagged:
                out.append("%s: pack_limit=%s, duration=%s, seam_needed=False"
                           % (key, pack, seconds))
    return out


# ---------------------------------------------------------------- 面 2：gates.validator_model
def collect_validator_model():
    """拦 run_script 取真实 argv —— 观测的是 end/gates.py:272 那一行的**产物**，
    不是在测试里重抄一遍表达式（重抄的话他们改了推导，本条永远绿）。"""
    from end import gates

    observed = {}
    tmp = tempfile.mkdtemp(prefix="p2-gates-")     # 每次都建，退出必删（别让普查留一地临时目录）
    path = os.path.join(tmp, "07-feed.md")
    # 不含 subject_definitions → 不触发 _prepare_h3_feed 的写盘分支；
    # 不含「镜头N」 → segment_count=0，--by-segment 不参与，隔离出 validator_model。
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("总体描述:\n一个镜头。\n")

    def _probe(model):
        seen = {}

        def fake_run_script(script, args, timeout=90):
            seen["script"] = os.path.basename(str(script))
            seen["args"] = [str(item) for item in args]
            return 0, ""

        with mock.patch.object(gates, "run_script", fake_run_script):
            code, report = gates.check_prompt(path, model, "1")
        argv = seen.get("args") or []
        validator_model = argv[argv.index("--model") + 1] if "--model" in argv else "<none>"
        return {
            "validator_model": validator_model,
            "by_segment": "--by-segment" in argv,
            "track": argv[argv.index("--track") + 1] if "--track" in argv else "<none>",
            "code": code,
            "report_empty": not str(report or "").strip(),
        }

    try:
        for value in LOCK_VALUES:
            observed[_lock_key(value)] = _safe(_probe, value)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return observed


# ---------------------------------------------------------------- 面 3：continuity
def collect_continuity():
    from end.render import prompts

    caps_observed = {}
    for mode in ("preview", "generate", None):
        caps_observed[str(mode)] = _safe(prompts.continuity_caps, mode)
    # 把 caps 的来源（video_catalog 路由）也记下来：caps 变了要能归因是路由变了还是推导变了
    route = {}
    try:
        from AI.qwen_api.video_catalog import describe_profile
        for mode in ("preview", "generate"):
            name, _params, prof = describe_profile(mode)
            route[mode] = {"profile": name,
                           "platform": str((prof or {}).get("platform") or ""),
                           "model": str((prof or {}).get("model") or "")}
    except Exception as exc:                      # noqa: BLE001
        route["__error__"] = "%s: %s" % (type(exc).__name__, exc)

    grid = {}
    for caps_name, caps in sorted(CAPS_SETS.items()):
        grid[caps_name] = {}
        for variant, (prev, temporal, consistency) in CONTINUITY_VARIANTS:
            cells = {}
            for duration in CONTINUITY_DURATIONS:
                cells[str(duration)] = _safe(prompts.choose_continuity, duration, prev,
                                             temporal, consistency, caps)
            grid[caps_name][variant] = cells
    edge = {}
    for duration in (None, "30", 15.5, -1, 0):
        edge[str(duration)] = _safe(prompts.choose_continuity, duration, True, True, True,
                                    CAPS_SETS["wan3_all_true"])
    return {"caps": caps_observed, "caps_route": route, "choose": grid,
            "choose_edge": edge,
            "h3_max_reference_images": _safe(lambda: prompts.H3_MAX_REFERENCE_IMAGES)}


# ---------------------------------------------------------------- 面 4：参考图上限
def collect_reference_caps():
    from end import seam_ledger
    from end.render import prompts

    return {
        "reference_id_cap": _safe(seam_ledger.reference_id_cap),
        "cap_reference_ids_12": _safe(lambda: list(seam_ledger.cap_reference_ids(REFERENCE_IDS))),
        "seam_ledger_H3_MAX": _safe(lambda: seam_ledger.H3_MAX_REFERENCE_IMAGES),
        "prompts_H3_MAX": _safe(lambda: prompts.H3_MAX_REFERENCE_IMAGES),
        "MAX_SHOT_REFERENCES": _safe(lambda: _load_max_shot_references()),
    }


def _load_max_shot_references():
    from end.workflow_from_spec import MAX_SHOT_REFERENCES
    return int(MAX_SHOT_REFERENCES)


# ---------------------------------------------------------------- 面 5：feed 指令块
def collect_feed_instruction():
    from end import stage_runner

    feed = str(stage_runner._INSTRUCTION.get("feed") or "")
    seedance = str(getattr(stage_runner, "_FEED_SEEDANCE", "") or "")

    wan_shell = str(stage_runner._INSTRUCTION["feed"])
    seedance_shell = str(getattr(stage_runner, "_FEED_SEEDANCE", "") or "")

    def _shell(model_value):
        text = str(stage_runner.stage_instruction("feed", {"model": model_value}) or "")
        head = text.splitlines()[0] if text else ""
        if text.startswith(wan_shell):
            which = "wan_h3_shell"
        elif text.startswith(seedance_shell):
            which = "seedance_shell"
        else:
            which = "unknown"
        return {
            "shell": which,
            "last_cut": _numbers(_LAST_CUT_RE, text),
            "heading_first_line": head[:40],
            "length": len(text),
            "sha": _sha(text),
        }

    shells = {}
    for value in LOCK_VALUES:
        shells[_lock_key(value)] = _safe(_shell, value)

    header = {}
    for value in LOCK_VALUES:
        key = _lock_key(value)
        header[key] = _safe(lambda v=value: _numbers(
            _MODEL_LINE_RE,
            stage_runner.mount_header("feed", {"model": v}, "", "")))

    return {
        "last_cut_N": _numbers(_LAST_CUT_RE, feed),
        "bare_pack_limit": _safe(lambda: _bare_pack_limit()),
        "INSTRUCTION_feed_sha": _sha(feed),
        "INSTRUCTION_feed_length": len(feed),
        "FEED_SEEDANCE_sha": _sha(seedance),
        "FEED_SEEDANCE_last_cut": _numbers(_LAST_CUT_RE, seedance),
        "stage_instruction_shell": shells,
        "mount_header_model_line": header,
    }


def _bare_pack_limit():
    from end.locks import pack_limit
    return pack_limit()


# ---------------------------------------------------------------- 面 6：提示词数字 + 原文采集
def _plan_state(model):
    shots = list(SHOT_SETS["s56"])
    rows = []
    for index, seconds in enumerate(shots, 1):
        rows.append("## S%02d" % index)
        rows.append("时长：%s" % seconds)
    return {"storyboard": "\n".join(rows),
            "shots": [{"duration": seconds} for seconds in shots],
            "locks": ({"model": model} if model is not None else {})}


def capture_prompt_text(kind, locks):
    """把一条提示词的**原文**取出来（P2.5 的审阅面对象）。

    kind 决定取哪一处产物；``locks`` 是喂给它的锁值（与基线同一档）。
    返回字符串；取不到时抛（调用方按 __error__ 记账）。
    """
    from end import stage_runner
    if kind == "stage_runner.INSTRUCTION_feed":
        return str(stage_runner._INSTRUCTION["feed"])
    if kind == "stage_runner.stage_instruction_feed":
        return str(stage_runner.stage_instruction("feed", {"model": locks}))
    if kind == "registry._H3_FEED_CONTRACT":
        from AI.skills import registry
        return str(registry._H3_FEED_CONTRACT)
    if kind == "feed.plan.packing_plan_note":
        from Agents.workers.feed.plan import packing_plan_note
        return str(packing_plan_note(_plan_state(locks)))
    if kind == "feed.plan.generator_system":
        from Agents.workers.feed import generator_messages
        state = _plan_state(locks)
        messages = generator_messages(dict(state, attempt=0, source=state["storyboard"]))
        return str(messages[0]["content"])
    raise KeyError("未知的提示词 kind：%s" % kind)


PROMPT_CAPTURES = (
    # (kind, 文件名后缀用的锁值)
    ("stage_runner.INSTRUCTION_feed", "<any>"),
    ("registry._H3_FEED_CONTRACT", "<any>"),
    ("stage_runner.stage_instruction_feed", "h3"),
    ("stage_runner.stage_instruction_feed", "2.0"),
    ("stage_runner.stage_instruction_feed", "wan3"),
    ("stage_runner.stage_instruction_feed", "<empty>"),
    ("feed.plan.packing_plan_note", "h3"),
    ("feed.plan.packing_plan_note", "2.0"),
    ("feed.plan.packing_plan_note", "2.5"),
    ("feed.plan.packing_plan_note", "wan3"),
    ("feed.plan.packing_plan_note", "<empty>"),
    ("feed.plan.generator_system", "h3"),
    ("feed.plan.generator_system", "2.0"),
)


def _prompt_lock_value(key):
    return {"<empty>": "", "<any>": "h3"}.get(key, key)


def prompt_path(kind, lock_key):
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", kind)
    return os.path.join(PROMPTS_DIR, "%s__%s.txt" % (slug, _lock_key_file(lock_key)))


def _lock_key_file(lock_key):
    return {"<any>": "any", "<empty>": "empty", "<None>": "none",
            "<float:2.5>": "f2.5", "<float:2.0>": "f2.0",
            "<sp:h3>": "sp_h3", "unknown-model": "unknown"}.get(lock_key, lock_key)


def collect_prompt_numbers():
    """原文里的秒数是**行为**（模型照它写分镜），所以进基线；原文本身只落盘不比对。"""
    out = {}
    for kind, lock_key in PROMPT_CAPTURES:
        value = _prompt_lock_value(lock_key)
        text = _safe(capture_prompt_text, kind, value)
        if isinstance(text, str):
            out["%s|%s" % (kind, lock_key)] = {
                "fill_seconds": _numbers(_FILL_RE, text),
                "shot_max_seconds": _numbers(_SHOT_MAX_RE, text),
                "last_cut_seconds": _numbers(_LAST_CUT_RE, text),
                "length": len(text),
                "sha": _sha(text),
            }
        else:
            out["%s|%s" % (kind, lock_key)] = text
    return out


def write_prompt_files():
    """落盘原文快照；返回 (kind, lock_key, path, text)。"""
    os.makedirs(PROMPTS_DIR, exist_ok=True)
    rows = []
    for kind, lock_key in PROMPT_CAPTURES:
        value = _prompt_lock_value(lock_key)
        text = _safe(capture_prompt_text, kind, value)
        path = prompt_path(kind, lock_key)
        if isinstance(text, str):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text.rstrip("\n") + "\n")
        rows.append((kind, lock_key, path, text))
    return rows


# ---------------------------------------------------------------- 面 7/8：分组与钳位
def collect_packing_and_clamp():
    from end.stages.feed_format import group_shot_durations
    from end.workflow_from_spec import _clamp_duration

    groups = {}
    for value in LOCK_VALUES:
        key = _lock_key(value)
        row = {}
        for name, shots in sorted(SHOT_SETS.items()):
            row[name] = _safe(lambda s=shots, v=value: group_shot_durations(list(s), locks={"model": v}))
        groups[key] = row

    clamp = {}
    for value in LOCK_VALUES:
        key = _lock_key(value)
        clamp[key] = {
            "long": _safe(lambda v=value: _clamp_duration(999, "", model=v)),
            "dialogue": _safe(lambda v=value: _clamp_duration(None, "这是一段相当长的中文台词用来测试钳位上界", model=v)),
            "empty": _safe(lambda v=value: _clamp_duration(None, "", model=v)),
        }
    return {"group_shot_durations": groups, "clamp_duration": clamp}


# ---------------------------------------------------------------- 面 9：ratchet 普查
def load_p1_wiring():
    path = os.path.join(ROOT, "tests", "test_p1_wiring.py")
    spec = importlib.util.spec_from_file_location("p1_wiring_for_p2", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["p1_wiring_for_p2"] = module
    spec.loader.exec_module(module)
    return module


def collect_ratchet_census():
    """复用 D 组的扫描器（同一套判据，不在这里重抄规则，否则两边会各自漂）。"""
    try:
        p1 = load_p1_wiring()
    except Exception as exc:                      # noqa: BLE001
        return {"__error__": "%s: %s" % (type(exc).__name__, exc)}
    scanned, hits = p1.scan_model_predicates()
    open_hits = []
    for path, number, text in hits:
        if p1.allow_for(path, text) is None:
            open_hits.append((path, number, text))
    per_file = {}
    per_file_open = {}
    for path, _number, _text in hits:
        per_file[path] = per_file.get(path, 0) + 1
    for path, _number, _text in open_hits:
        per_file_open[path] = per_file_open.get(path, 0) + 1
    return {
        "scanned_files": len(scanned),
        "total": len(hits),
        "open": len(open_hits),
        "p1_max_total": p1._RATCHET_MAX_TOTAL,
        "p1_max_open": p1._RATCHET_MAX_OPEN,
        "per_file": dict(sorted(per_file.items())),
        "per_file_open": dict(sorted(per_file_open.items())),
    }


# ---------------------------------------------------------------- 面 10/11：解析器纯度与结构守卫
def collect_pack_resolver_purity():
    path = os.path.join(ROOT, "pack_resolver.py")
    with open(path, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    hits = [number for number, line in enumerate(lines, 1) if _PACK_RESOLVER_PREDICATE_RE.search(line)]
    return {"predicate_lines": hits, "predicate_count": len(hits)}


def _pack_resolver_names():
    path = os.path.join(ROOT, "pack_resolver.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    public, private = set(), set()
    for node in tree.body:
        name = None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.Assign):
            name = next((t.id for t in node.targets if isinstance(t, ast.Name)), None)
        if not name:
            continue
        (private if name.startswith("_") else public).add(name)
    return public, private


def _string_constants_without_docstrings(tree):
    doc_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                doc_nodes.add(id(body[0].value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_nodes:
            yield node.value


def collect_structure_guard():
    """end/ Agents/ 里新增的 pack 读取必须走 pack_resolver 公开 API。

    三类违规：
      bypass      —— 直接把 config/route_packs.json 当路径读（json.load(open(...)) 之类）
      private     —— 调 pack_resolver 的下划线私有成员（把解析器内部当契约）
      unlisted    —— 用了公开名但不在评审白名单里（含 PACKS_PATH 这类"绕过解析器读原始文件"的入口）
    违规清单进基线：本轮 = 空集；迁移中出现新的绕过 = 红。
    """
    public, private = _pack_resolver_names()
    violations = []
    touched = []
    for top in _GUARD_DIRS:
        base = os.path.join(ROOT, top)
        for dir_path, dir_names, file_names in os.walk(base):
            dir_names[:] = [d for d in sorted(dir_names) if d not in _GUARD_SKIP_DIRS]
            for name in sorted(file_names):
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dir_path, name)
                rel = os.path.relpath(path, ROOT)
                try:
                    with open(path, encoding="utf-8") as handle:
                        tree = ast.parse(handle.read())
                except (OSError, SyntaxError):
                    continue
                uses_resolver = False
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name.split(".")[0] == "pack_resolver":
                                uses_resolver = True
                    elif isinstance(node, ast.ImportFrom):
                        if str(node.module or "").split(".")[0] == "pack_resolver":
                            uses_resolver = True
                            for alias in node.names:
                                if alias.name.startswith("_"):
                                    violations.append({"file": rel, "kind": "private",
                                                       "member": alias.name})
                    elif isinstance(node, ast.Attribute):
                        if node.attr in private:
                            violations.append({"file": rel, "kind": "private", "member": node.attr})
                        if node.attr in ("PACKS_PATH", "CATALOG_PATH", "GATE_POLICY_PATH"):
                            # 拿解析器的路径常量自己去读文件 = 绕过解析器
                            violations.append({"file": rel, "kind": "unlisted", "member": node.attr})
                        if isinstance(node.value, ast.Name) and node.value.id == "pack_resolver" \
                                and node.attr in public:
                            uses_resolver = True
                    elif isinstance(node, ast.Call):
                        func = node.func
                        if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) >= 2:
                            arg = node.args[1]
                            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                                    and arg.value in private:
                                violations.append({"file": rel, "kind": "private", "member": arg.value})
                for text in _string_constants_without_docstrings(tree):
                    if text in ("pack_resolver", "AI/skills/pack_resolver.py") or \
                            text.endswith(("pack_resolver.py",)):
                        uses_resolver = True          # by-path 装载（spec_from_file_location）
                    if re.search(r"route_packs\.json['\"]?\s*$", text) or \
                            re.search(r"(^|[/\"'])config/route_packs\.json", text):
                        violations.append({"file": rel, "kind": "bypass", "member": text[-60:]})
                if uses_resolver:
                    touched.append(rel)
    dedup = sorted({(item["file"], item["kind"], item["member"]) for item in violations})
    return {
        "scanned_dirs": list(_GUARD_DIRS),
        "resolver_touching_files": sorted(touched),
        "violations": ["%s|%s|%s" % row for row in dedup],
        "whitelist_known": sorted(name for name in PACK_RESOLVER_PUBLIC_API if name in public),
        "whitelist_missing": sorted(name for name in PACK_RESOLVER_PUBLIC_API if name not in public),
        "public_names_now": sorted(public),
    }


# ---------------------------------------------------------------- 汇总
def collect_snapshot():
    matrix = collect_locks_matrix()
    continuity = collect_continuity()
    return {
        "schema": "p2-equivalence/1",
        "lock_values": [_lock_key(value) for value in LOCK_VALUES],
        "durations": [str(value) for value in DURATIONS],
        "locks_matrix": matrix,
        "locks_contradictions": collect_contradictions(matrix),
        "validator_model": collect_validator_model(),
        "continuity": continuity,
        "reference_caps": collect_reference_caps(),
        "feed_instruction": collect_feed_instruction(),
        "prompt_numbers": collect_prompt_numbers(),
        "packing_and_clamp": collect_packing_and_clamp(),
        "ratchet_census": collect_ratchet_census(),
        "pack_resolver_purity": collect_pack_resolver_purity(),
        "structure_guard": collect_structure_guard(),
    }


def flatten(value, prefix=""):
    """dict/list → 可逐项比对的扁平表（列表按下标，保证"逐项相等"而不是"总数相等"）。"""
    items = []
    if isinstance(value, dict):
        for key in value:
            items.extend(flatten(value[key], "%s.%s" % (prefix, key) if prefix else str(key)))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            items.extend(flatten(item, "%s[%d]" % (prefix, index)))
    else:
        items.append((prefix, value))
    return items


def diff_cells(baseline, current, prefix=""):
    """两份嵌套表 → 逐项差异清单（`+` 新增格 / `-` 丢失格 / `!` 值变了）。

    列表按下标比，所以是「逐项相等」，不是「总数相等」；整节被删会逐项念出来。
    """
    left = dict(("%s%s" % (prefix, path), value) for path, value in flatten(baseline))
    right = dict(("%s%s" % (prefix, path), value) for path, value in flatten(current))
    lines = []
    for path in sorted(set(left) | set(right)):
        if path not in left:
            lines.append("+ %s = %r（基线里没有这一格）" % (path, right[path]))
        elif path not in right:
            lines.append("- %s = %r（这一格没了）" % (path, left[path]))
        elif left[path] != right[path]:
            lines.append("! %s: %r -> %r" % (path, left[path], right[path]))
    return lines


# ================================================================ 断言
class P2EquivalenceTest(unittest.TestCase):
    """迁移前后必须逐格相等；不等就把差异一项项念出来。"""

    maxDiff = None
    BASELINE = None

    @classmethod
    def setUpClass(cls):
        os.makedirs(PROMPTS_DIR, exist_ok=True)
        if WRITE_BASELINE:
            snapshot = collect_snapshot()
            write_prompt_files()
            with open(BASELINE_PATH, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
            cls.BASELINE = snapshot
            return
        if cls.BASELINE is not None:
            return
        if not os.path.isfile(BASELINE_PATH):
            raise RuntimeError(
                "缺少基线 %s：先跑 P2_WRITE_BASELINE=1 .venv-test/bin/python tests/test_p2_equivalence.py"
                % os.path.relpath(BASELINE_PATH, ROOT))
        with open(BASELINE_PATH, encoding="utf-8") as handle:
            cls.BASELINE = json.load(handle)

    def assert_section(self, name, current):
        baseline = self.BASELINE.get(name)
        if baseline is None:
            self.fail("基线里没有 %s 这一节 —— 采集面被删了还是键名改了？（现有节：%s）"
                      % (name, ", ".join(sorted(self.BASELINE))))
        delta = diff_cells({name: baseline}, {name: current})
        cells = len(dict(flatten({name: baseline})))
        self.assertEqual(
            delta, [],
            "【等价性破裂】%s 有 %d 格与基线不符（该节共 %d 格）。逐项差异：\n%s"
            % (name, len(delta), cells, "\n".join(delta[:120]) +
               ("\n…（其余 %d 条同类）" % (len(delta) - 120) if len(delta) > 120 else "")))

    # --- 面 1
    def test_a_locks_matrix_is_unchanged(self):
        """clip/pack/segment_limit × seam_needed：7 档锁值 + 5 档归一化探针 × 6 档时长。"""
        self.assert_section("locks_matrix", collect_locks_matrix())

    def test_a2_contradictions_are_pinned(self):
        """seam_needed 与 pack_limit 现在互相矛盾的那几格，也必须一格一格钉住（修它=有意变更）。"""
        self.assertEqual(collect_contradictions(collect_locks_matrix()),
                         self.BASELINE.get("locks_contradictions"),
                         "【等价性破裂】pack_limit/seam_needed 的矛盾格集合变了（修之前先读这里）")

    # --- 面 2
    def test_b_validator_model_is_unchanged(self):
        """end/gates.py:272 的 validator_model（含 --by-segment / --track 装配）。"""
        self.assert_section("validator_model", collect_validator_model())

    # --- 面 3
    def test_c_continuity_is_unchanged(self):
        """continuity_caps 推导 + choose_continuity 决策树（D × caps × 五条分支）。"""
        self.assert_section("continuity", collect_continuity())

    # --- 面 4
    def test_d_reference_caps_are_unchanged(self):
        """reference_id_cap / H3_MAX_REFERENCE_IMAGES / 12 张参考图的截断结果。"""
        self.assert_section("reference_caps", collect_reference_caps())

    # --- 面 5 + 6
    def test_e_feed_instruction_is_unchanged(self):
        """「最后一刀不超过 N 秒」的 N、裸 pack_limit()、按锁值选的那条壳。"""
        self.assert_section("feed_instruction", collect_feed_instruction())

    def test_f_prompt_numbers_are_unchanged(self):
        """提示词原文里写死的秒数（凑满 N / 最长 N / 最后一刀 N）。原文本身只落盘不比对。"""
        self.assert_section("prompt_numbers", collect_prompt_numbers())

    # --- 面 7/8
    def test_g_packing_and_clamp_are_unchanged(self):
        """group_shot_durations 分组 + _clamp_duration 钳位：锁值影响成片切法的唯一通路。"""
        self.assert_section("packing_and_clamp", collect_packing_and_clamp())

    # --- 面 9：普查只许降
    def test_h_ratchet_census_does_not_grow(self):
        """普查只在本文件里**打印 + 不许升**；下调常量是集成时的动作，不在这里做。

        TODO（lead，两个 agent 完工后再执行）：
            用 `.venv-test/bin/python tests/tools/ratchet_report.py` 的实测值，把
            tests/test_p1_wiring.py 里
                _RATCHET_MAX_TOTAL = 71   →  降到实测总数
                _RATCHET_MAX_OPEN  = 42   →  降到实测待收口
            基线（2026-12-09 迁移前实测）：71 / 42，命中分布在 22 个文件（白名单外 13 个：
            end/ 7 个 24 处、Agents/ 3 个 6 处、AI/ 3 个 12 处）。
            本轮**不动**那两个数：并行改动给的是中间态，中间态定终值会定出一个假低的闸。
            另注意：根目录 `locks.py` 的 5 处 "h3" 字面量**不在 D 组扫描面**
            （`_SCAN_DIRS = ("AI","Agents","end")`），所以 agent A 迁移 locks.py
            本身不会让 42 下降；会降的是上面那 13 个文件里的命中。
        """
        census = collect_ratchet_census()
        self.assertNotIn("__error__", census, "D 组普查跑不起来：%s" % census.get("__error__"))
        sys.stdout.write("\n[P2 ratchet] 扫描 %d 文件：命中总数 %d（上限 %d）／待收口 %d（上限 %d）\n"
                         % (census["scanned_files"], census["total"], census["p1_max_total"],
                            census["open"], census["p1_max_open"]))
        self.assertGreaterEqual(census["scanned_files"], 120,
                                "扫描面塌了（%d 个文件）：D 组会假绿" % census["scanned_files"])
        self.assertLessEqual(census["total"], census["p1_max_total"],
                             "模型名判据命中总数 %d > 上限 %d —— 回潮" % (census["total"], census["p1_max_total"]))
        self.assertLessEqual(census["open"], census["p1_max_open"],
                             "白名单外待收口 %d > 上限 %d —— 新长出来的判据必须进 pack 数据"
                             % (census["open"], census["p1_max_open"]))
        # 区分两种"从普查里消失"：**迁干净了**（文件还在、命中归零）是成功，
        # 文件被改名/删掉才是记账问题。上一版只看"不在 per_file 里"就红，等于惩罚迁移——
        # 结果接线 agent 为了不红，在 7 个文件里各留了一行"认不出路线包就退回旧判据"的兜底。
        import os as _os

        gone = [path for path in self.BASELINE["ratchet_census"]["per_file"]
                if path not in census["per_file"]
                and not _os.path.isfile(_os.path.join(ROOT, path))]
        self.assertEqual(gone, [], "这些基线文件已不存在（改名/删除要同步基线，别让命中数凭空少）：%s" % gone)
        cleaned = [path for path in self.BASELINE["ratchet_census"]["per_file"]
                   if path not in census["per_file"]
                   and _os.path.isfile(_os.path.join(ROOT, path))]
        if cleaned:
            sys.stdout.write("[P2 ratchet] 已迁干净（命中归零，文件仍在）：%s\n" % ", ".join(sorted(cleaned)))

    # --- 面 10
    def test_i_pack_resolver_has_no_model_predicate(self):
        """防「把判据搬进解析器」：grep 'model == "h3"' / '"wan3" in' / 'in ("h3"' 必须 0。"""
        purity = collect_pack_resolver_purity()
        self.assertEqual(purity["predicate_count"], 0,
                         "pack_resolver.py 里出现了模型名判据（行号 %s）——解析器只读包数据，不做路线判断"
                         % purity["predicate_lines"])

    # --- 面 11
    def test_j_pack_reads_go_through_public_api(self):
        guard = collect_structure_guard()
        self.assertEqual(guard["whitelist_missing"], [],
                         "白名单里有 pack_resolver 已不存在的名字：%s —— 白名单要同步瘦身"
                         % guard["whitelist_missing"])
        baseline = self.BASELINE["structure_guard"]["violations"]
        fresh = [item for item in guard["violations"] if item not in baseline]
        self.assertEqual(fresh, [],
                         "新增的 pack 读取没走 pack_resolver 公开 API（file|kind|member）：\n%s\n"
                         "kind=bypass 是绕开解析器直接读 config/route_packs.json；"
                         "private 是吃解析器的内部成员；unlisted 是没进白名单的名字。"
                         % "\n".join(fresh))


class P2PromptSnapshotTest(unittest.TestCase):
    """第 2 节交付：**本轮只采集不比对** —— 提示词原文是 P2.5 的行为变更审阅面。

    `write_prompt_files()` 负责落盘；本类只断言"文件存在且非空"。
    原文漂移（`assert_matches_or_missing` 的 mismatch 分支）**只报告不判红**，
    到 P2.5 再把它换成逐字比对，那时 prose 清理的每一句改动都必须在这里过一遍。
    """

    maxDiff = None

    @classmethod
    def setUpClass(cls):
        os.makedirs(PROMPTS_DIR, exist_ok=True)
        cls.DRIFT = []
        for kind, lock_key in PROMPT_CAPTURES:
            value = _prompt_lock_value(lock_key)
            current = _safe(capture_prompt_text, kind, value)
            path = prompt_path(kind, lock_key)
            if WRITE_BASELINE or not os.path.isfile(path) or os.path.getsize(path) == 0:
                if isinstance(current, str):
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(current.rstrip("\n") + "\n")
            elif isinstance(current, str):
                with open(path, encoding="utf-8") as handle:
                    stored = handle.read()
                if stored.rstrip("\n") != current.rstrip("\n"):
                    cls.DRIFT.append((kind, lock_key, path))

    def assert_matches_or_missing(self, kind, lock_key, current):
        """快照缺失 → 采集补齐；快照存在 → 本轮只校验非空，漂移记进 DRIFT 供 P2.5 审阅。

        ``lock_key`` 与 `PROMPT_CAPTURES` / `prompt_path` 用同一套键（"h3"、"<empty>"…）。
        P2.5 要把这里换成逐字比对（`self.assertEqual(stored, current)`），
        并把 test_k 的名字改成「原文必须等于快照」。现在**不许**提前放宽成"不报告"。
        """
        path = prompt_path(kind, lock_key)
        self.assertTrue(os.path.isfile(path), "提示词快照没落盘：%s" % os.path.relpath(path, ROOT))
        with open(path, encoding="utf-8") as handle:
            stored = handle.read()
        self.assertTrue(stored.strip(), "提示词快照是空文件：%s" % os.path.relpath(path, ROOT))
        if isinstance(current, str) and stored.rstrip("\n") != current.rstrip("\n"):
            self.DRIFT.append((kind, lock_key, path))
        return stored

    def test_k_prompt_snapshots_exist_and_are_nonempty(self):
        empty = []
        for kind, lock_key in PROMPT_CAPTURES:
            current = _safe(capture_prompt_text, kind, _prompt_lock_value(lock_key))
            stored = self.assert_matches_or_missing(kind, lock_key, current)
            if not stored.strip():
                empty.append("%s|%s" % (kind, lock_key))
        self.assertEqual(empty, [], "这些提示词快照空了：%s" % empty)
        sys.stdout.write("[P2 prompts] 落盘 %d 份原文（tests/fixtures/prompts/）；与上次采集漂移 %d 份：%s\n"
                         % (len(PROMPT_CAPTURES), len(self.DRIFT),
                            ", ".join(sorted("%s|%s" % (kind, lock) for kind, lock, _p in self.DRIFT))
                            or "无"))

    def test_l_prompt_files_are_named_and_readable(self):
        """文件名规则稳定（P2.5 逐字比对要按同一套键找文件），并且每份都能原样读回。"""
        bad = []
        for kind, lock_key in PROMPT_CAPTURES:
            path = prompt_path(kind, lock_key)
            if not os.path.basename(path).startswith(re.sub(r"[^0-9A-Za-z._-]+", "_", kind)):
                bad.append("%s -> %s" % (kind, os.path.basename(path)))
            elif isinstance(_safe(capture_prompt_text, kind, _prompt_lock_value(lock_key)), str) \
                    and not os.path.isfile(path):
                bad.append("missing %s" % path)
        self.assertEqual(bad, [], "快照命名/落盘不一致：%s" % bad)


# ================================================================ 直接跑
def _report():
    snapshot = collect_snapshot()
    print(json.dumps({
        "locks_contradictions": snapshot["locks_contradictions"],
        "validator_model": snapshot["validator_model"],
        "continuity_caps": snapshot["continuity"]["caps"],
        "continuity_route": snapshot["continuity"]["caps_route"],
        "reference_caps": snapshot["reference_caps"],
        "feed_last_cut_N": snapshot["feed_instruction"]["last_cut_N"],
        "bare_pack_limit": snapshot["feed_instruction"]["bare_pack_limit"],
        "prompt_numbers": snapshot["prompt_numbers"],
        "ratchet_census": {key: value for key, value in snapshot["ratchet_census"].items()
                           if key not in ("per_file", "per_file_open")},
        "pack_resolver_purity": snapshot["pack_resolver_purity"],
        "structure_guard_violations": snapshot["structure_guard"]["violations"],
    }, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    if "--report" in sys.argv:
        write_prompt_files()
        _report()
    else:
        print("writing %s" % BASELINE_PATH)
        snapshot = collect_snapshot()
        write_prompt_files()
        with open(BASELINE_PATH, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        print(json.dumps({"locks_contradictions": snapshot["locks_contradictions"],
                          "ratchet": {key: snapshot["ratchet_census"][key]
                                      for key in ("total", "open", "p1_max_total", "p1_max_open")
                                      if key in snapshot["ratchet_census"]},
                          "cells": len(dict(flatten(snapshot)))},
                         ensure_ascii=False, indent=2))


class P2RefCeilingGuardTest(unittest.TestCase):
    """厂商天花板 vs 素材链路有效值（P3 守卫）。

    背景：`end/gates.py:ref_image_max()` 现在发的值与旧 `IMG_LIMIT_BY_MODEL` 逐档相同
    （2.5→30、2.0→9、h3→9），所以**本轮不能 clamp**：把值压到素材链路有效值 8
    （`MAX_SHOT_REFERENCES` / `intake.py:12` / `asset_io.py:241` / `front/app.js:70`）
    会把 2.5 的 30 张收紧成 8 张 —— 那是变严，违反等价红线。

    真正的风险在 P3：`happywan-45.limits.ref.image = 50`，而链路只能给 8 张。
    所以这里钉两条：① 逐档等于旧表；② 任何旧锁值都**不能**解析到厂商天花板高于交付能力的包。
    将来 S4（素材链路改造）落地时，第 ② 条要连同 gaps 一起改，而不是悄悄删。
    """

    LEGACY_IMG_LIMIT = {"2.5": 30, "2.0": 9, "h3": 9, "jimeng": 9}
    DELIVERY_CEILING = 8                       # 现网一次能交付的参考图条数

    def test_max_refs_cli_matches_legacy_table(self):
        from end.gates import pack_args, ref_image_max

        # 有路线包可解的锁值：逐档等于旧表
        for lock in ("2.5", "2.0", "h3", ""):
            want = self.LEGACY_IMG_LIMIT[lock if lock else "h3"]   # 空锁值 = wan3-30 = h3 同包
            self.assertEqual(want, ref_image_max(lock), "--max-refs 偏离旧表：%r" % (lock,))
        # 认不出包的标签（如 jimeng）必须**不追加参数**，让 CLI 自己的老表接管（jimeng=9 不变）
        # ——这是等价的关键：返回 None 而不是猜一个值，也不发一个更严的值
        self.assertIsNone(ref_image_max("jimeng"), "jimeng 无对应路线包，应交由 CLI 老表兜底")
        args = pack_args("jimeng", with_window=False)
        self.assertNotIn("--max-refs", args, "给 CLI 发了它兜不住的值：%s" % (args,))

    def test_no_legacy_lock_resolves_to_an_unreachable_ceiling(self):
        import pack_resolver as pr

        for lock in list(self.LEGACY_IMG_LIMIT) + ["", "h3", "wan3", "wan", None]:
            try:
                pack_id = pr.pack_for_locks({"model": lock})
            except pr.PackError:
                continue
            limits = pr.resolve_pack(pack_id).limits or {}
            ceiling = ((limits.get("ref") or {}).get("image")) or 0
            self.assertLessEqual(
                ceiling, max(self.LEGACY_IMG_LIMIT.values()),
                "锁值 %r 解析到 %s，其厂商天花板 %s 高于旧机检口径最大值 %s —— "
                "P3 前要么先做素材链路改造（S4），要么在 pack 里登记 gaps"
                % (lock, pack_id, ceiling, max(self.LEGACY_IMG_LIMIT.values())))

    def test_happywan_45_is_still_unreachable_from_lock_values(self):
        """happywan-45 现在必须还不可达（alias_of 不接旧锁值）——这是 P3 的准入门而非缺陷。"""
        import pack_resolver as pr

        with self.assertRaises(pr.PackError):
            pr.pack_for_locks({"model": "happywan"})
        self.assertNotEqual("happywan-45", pr.pack_for_locks({}))
        limits = pr.resolve_pack("happywan-45").limits or {}
        self.assertEqual(50, ((limits.get("ref") or {}).get("image")),
                         "厂商天花板变了要同步改本测试与 S4 的改造清单")
