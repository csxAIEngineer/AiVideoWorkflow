# -*- coding: utf-8 -*-
"""案例 5685c555d477 §13.2 返工：预切骨架接进**生产首写简报**（stage_runner 接线验收）。

上一版 fix-scene-skeleton 把预切做进 Agents/workers/script_skeleton.py（单元全绿），
但生产首写根本没把它发给模型——死代码。断点（lead 核实）：
  generator.opening_or_fallback（generator.py:188）opening 非空即返回、丢弃 fallback；
  生产 _produce_script → _script_suite_brief（恒非空）作 opening 传 run_script_loop
  → script._first_write_user 里的骨架注入永不执行。
返工注入点（lead 已定）：_script_suite_brief 的 fresh 首写分支。本文件钉的是
**生产接线**，不是单元函数（单元面由 tests/test_case_scene_skeleton.py 钉）：

  A fresh 首写＋正整数时长锁 → 简报含预切，且与 format_script_skeleton 产物逐字一致
    （单一真源，不是第二份手抄文案）；形状约束文案/用户原文互补共存；
  B repair / rewrite / script_from / revise → 不含预切；无锁/非正/非整数 → 不含；
  C _produce_script 两条生产路径真的把简报传出去：worker 路 opening=简报（含预切），
    精修路 _write_model 收到的简报不含预切；_script_brief（逐步版）无生产调用方；
  D 离线确定性探针（complete 桩，不触网）：run_script_loop 以**生产形状 opening**
    驱动 → 首写 specialist user 消息含预切且恰一次（上一版 probe_wiring 的
    「opening 非空→无骨架」现已反转）；opening 空的回退形状同样含预切；
  E 循环内返修轮（attempt>1）的返修段用 prior 稿骨架，不含预切标记；
  F 折叠惰性：新简报不触发 skeleton_fold 的已确认场次折叠（生产合并行为不变）；
  G 能力卡仍恰好一张、挂末尾固定锚点小节（F2 不回归）。

运行：.venv-test/bin/python -m pytest tests/test_case_scene_wiring.py -o addopts="-p no:cacheprovider" -q
"""

import inspect
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import end.stage_runner as sr  # noqa: E402
from Agents.workers.script import run_script_loop  # noqa: E402
from Agents.workers.script_skeleton import (  # noqa: E402
    format_script_skeleton,
    script_skeleton,
)

PLAN_MARKER = "首写预切场次骨架"
SKELETON_MARKER = "当前剧本骨架如下"

# 与现网 locks.json 同形（route 是裸字符串）；60s → 预切 4 场×15s。
LOCKS_60 = {"model": "h3", "route": "wan3-30", "track": "1", "source": "1",
            "aspect": "9:16", "duration_seconds": 60, "seams": [],
            "material_mode": "M1", "combat": "none"}
PROJECT = {"brief": "林浅在雨夜车站等一班车，手里攥着一盒药。",
           "model": "qwen3.8-flash", "template": "short-drama-director", "progress": {}}

# 按预切骨架填好的 60s 稿（4 场×15s）：探针里 director 的返回值。
FILLED_60 = """# 第001集｜雨夜车站

- DURATION_TARGET：60 秒
- ASPECT_RATIO：9:16

## EP001-SC01｜内·候车室·夜（0s - 15s）

出场：林浅
▲ 林浅攥着药盒望向窗外。
林浅：车怎么还不来……

## EP001-SC02｜内·候车室·夜（15s - 30s）

出场：林浅、站长
▲ 站长递来一杯热水。
站长：慢一点，会到的。

## EP001-SC03｜外·站台·夜（30s - 45s）

出场：林浅
▲ 车灯划破雨幕。
林浅：终于来了。

## EP001-SC04｜内·车厢·夜（45s - 60s）

出场：林浅
▲ 林浅靠窗坐下，药盒放在膝上。
旁白（VO）：每一程等待，都有抵达。
"""

# prior 稿（2 场 0-30/30-60）：与预切（4×15）结构不同——返修必须用它、不是预切。
PRIOR_2_SCENES = """# 第001集｜雨夜车站

- DURATION_TARGET：60 秒

## EP001-SC01｜内·候车室·夜（0s - 30s）

出场：林浅
林浅：车怎么还不来……

## EP001-SC02｜外·站台·夜（30s - 60s）

出场：林浅
▲ 车灯划破雨幕。
"""


def setUpModule():
    from tests import offline_guard

    offline_guard.install()


def tearDownModule():
    from tests import offline_guard

    offline_guard.uninstall()


def _ok_checker(_text, _state=None):
    return {"ok": True, "errors": [], "warnings": []}


def _semantic_pass(_draft, _state):
    return {"status": "passed", "issues": [], "reason": ""}


def _expected_plan(locks):
    return format_script_skeleton(script_skeleton({"locks": locks, "draft": ""}))


_UNSET = object()


class _Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="scene-wiring-")
        # 与 test_p25_brief_facts 同口径：隔离路线卡的全局锁状态。
        sr.set_brief_locks({}, "feed")

    def tearDown(self):
        sr.set_brief_locks({}, "feed")

    def brief(self, locks=_UNSET, pipeline=None):
        # 哨兵默认：locks=None 是**被测输入**（无锁），不能被当成「缺省用 LOCKS_60」。
        return sr._script_suite_brief(
            PROJECT, self.tmp, LOCKS_60 if locks is _UNSET else locks, "", pipeline or {})

    def write_prior(self, text=PRIOR_2_SCENES):
        internal = Path(self.tmp) / "_内部_"
        internal.mkdir(parents=True, exist_ok=True)
        (internal / "剧本.md").write_text(text, encoding="utf-8")


class FreshBriefInjectionTest(_Tmp):
    """A：fresh 首写＋正整数时长锁 → 生产简报真的带预切（§13.2 断点的反面）。"""

    def test_fresh_first_write_brief_carries_the_planned_skeleton(self):
        brief = self.brief()
        self.assertIn(PLAN_MARKER, brief, "生产首写简报没有预切骨架——接线又断了")
        self.assertIn(SKELETON_MARKER, brief)
        # 逐字等于 script_skeleton 的产物：单一真源，简报不是第二份手抄文案。
        self.assertIn(_expected_plan(LOCKS_60), brief)
        self.assertEqual(brief.count(PLAN_MARKER), 1, "预切被注入了多份")
        # 具体划分：场号＋起止秒＋划分契约。
        self.assertIn("共 4 场", brief)
        self.assertIn("EP001-SC01（0s - 15s）", brief)
        self.assertIn("EP001-SC04（45s - 60s）", brief)
        self.assertIn("时段连续、不重叠，起于 0s、止于 60s", brief)
        self.assertIn("逐场时长相加恰=总时长 60 秒", brief)
        # 互补共存：形状约束文案与用户原文都还在，预切排在能力卡之前。
        self.assertIn("场次标题只能写", brief)
        self.assertIn("用户原文", brief)
        self.assertIn(PROJECT["brief"], brief)
        self.assertLess(brief.index(PLAN_MARKER), brief.index(sr.CAPABILITY_ANCHOR))

    def test_named_locks_render_their_actual_partition(self):
        cases = {
            120: ("共 8 场", "EP001-SC08（105s - 120s）"),
            45: ("共 3 场", "EP001-SC03（30s - 45s）"),
            23: ("共 2 场", "EP001-SC02（12s - 23s）"),
            1: ("共 1 场", "EP001-SC01（0s - 1s）"),
        }
        for seconds, tokens in cases.items():
            with self.subTest(seconds=seconds):
                locks = dict(LOCKS_60, duration_seconds=seconds)
                brief = self.brief(locks=locks)
                self.assertIn(PLAN_MARKER, brief)
                self.assertIn(_expected_plan(locks), brief)
                for token in tokens:
                    self.assertIn(token, brief)

    def test_integer_like_lock_values_follow_the_module_caliber(self):
        """接线把「正整数时长」判定完全委托给 script_skeleton（_planned_duration），
        不自造第二套：整数值 float / 数字字符串与 int 同口径（上一轮单元已钉）。"""
        for value in ("60", 60.0):
            with self.subTest(value=value):
                locks = dict(LOCKS_60, duration_seconds=value)
                brief = self.brief(locks=locks)
                self.assertIn(PLAN_MARKER, brief)
                self.assertIn(_expected_plan(locks), brief)


class NonFreshAndNoLockTest(_Tmp):
    """B：返修/重写/续写/精修不注入；无正整数时长锁不注入。"""

    def test_repair_rewrite_continue_revise_briefs_have_no_plan(self):
        self.write_prior()
        cases = (
            {"repair": "FAIL: 场次时段合计 75 锁定 60"},
            {"action": "rewrite"},
            {"action": "rewrite", "repair": "FAIL: 场次时段合计 75 锁定 60"},
            {"script_from": "5"},
            {"revise_note": "开头收紧一点"},
        )
        for pipeline in cases:
            with self.subTest(pipeline=pipeline):
                brief = self.brief(pipeline=pipeline)
                self.assertNotIn(PLAN_MARKER, brief, "非首写路径被预切污染了")
                self.assertNotIn(SKELETON_MARKER, brief)
                # prior 稿照常进简报（这些路径用 prior 稿骨架，不是预切）。
                self.assertIn("要改的底稿", brief)
                self.assertIn("## EP001-SC01｜内·候车室·夜（0s - 30s）", brief)
        repair_brief = self.brief(pipeline={"repair": "FAIL: 场次时段合计 75 锁定 60"})
        self.assertIn("机检没过。只改点名的条目，原文不要重写。", repair_brief)
        revise_brief = self.brief(pipeline={"revise_note": "开头收紧一点"})
        self.assertIn("精修原文：1", revise_brief)

    def test_no_positive_integer_duration_lock_keeps_brief_plan_free(self):
        for locks in ({}, None, {"duration_seconds": None}, {"duration_seconds": ""},
                      {"duration_seconds": 0}, {"duration_seconds": -5},
                      {"duration_seconds": 2.5}, {"duration_seconds": "2:55"},
                      {"duration_seconds": True}):
            with self.subTest(locks=locks):
                brief = self.brief(locks=locks)
                self.assertNotIn(PLAN_MARKER, brief)
                self.assertNotIn(SKELETON_MARKER, brief)
                # 旧首写简报形状不变：任务行与形状约束文案还在。
                self.assertIn("任务：剧本", brief)
                self.assertIn("场次标题只能写", brief)


class ProduceScriptWiringTest(_Tmp):
    """C：_produce_script 真的把这份简报传进生产首写路径（brief→opening→loop）。"""

    def test_worker_path_passes_brief_with_plan_as_opening(self):
        captured = {}

        def fake_worker(stage, project, folder, locks, write_model, opening,
                        prompts=None, skill_pack=""):
            captured.update(stage=stage, opening=opening, skill_pack=skill_pack)
            return {"title": "", "script": FILLED_60, "internal": "", "partials": []}

        with mock.patch.object(sr, "_produce_with_worker", fake_worker):
            sr._produce_script(PROJECT, self.tmp, LOCKS_60, "", None,
                               lambda *a, **k: "PACK", {})
        self.assertEqual(captured["stage"], "script")
        self.assertTrue(str(captured["opening"]).strip(), "opening 恒非空正是断点成因")
        self.assertIn(PLAN_MARKER, captured["opening"],
                      "_produce_script 传给 run_script_loop 的 opening 没有预切")
        self.assertEqual(captured["opening"], self.brief())

    def test_worker_repair_opening_has_no_plan(self):
        self.write_prior()
        captured = {}

        def fake_worker(stage, project, folder, locks, write_model, opening,
                        prompts=None, skill_pack=""):
            captured["opening"] = opening
            return {"title": "", "script": FILLED_60, "internal": "", "partials": []}

        with mock.patch.object(sr, "_produce_with_worker", fake_worker):
            sr._produce_script(PROJECT, self.tmp, LOCKS_60, "", None,
                               lambda *a, **k: "PACK", {"repair": "FAIL: 合计 75 锁定 60"})
        self.assertNotIn(PLAN_MARKER, captured["opening"])
        self.assertIn("机检没过。只改点名的条目", captured["opening"])

    def test_revise_path_writer_brief_has_no_plan(self):
        self.write_prior()
        captured = {}

        def fake_writer(write_model, brief, pack, **kwargs):
            del write_model, pack, kwargs
            captured["brief"] = brief
            return {"script": FILLED_60, "title": "", "internal": ""}

        with mock.patch.object(sr, "_write_model", fake_writer):
            sr._produce_script(PROJECT, self.tmp, LOCKS_60, "", None,
                               lambda *a, **k: "PACK", {"revise_note": "开头收紧一点"})
        self.assertIn("精修原文：1", captured["brief"])
        self.assertNotIn(PLAN_MARKER, captured["brief"])
        self.assertNotIn(SKELETON_MARKER, captured["brief"])

    def test_suite_brief_is_the_only_production_script_brief_builder(self):
        """_script_brief（逐步版）没有任何生产调用方（全仓 grep 核实）；
        生产首写简报只走 _script_suite_brief。防止返工接进死代码的重演。"""
        source = inspect.getsource(sr._produce_script)
        self.assertIn("_script_suite_brief(", source)
        self.assertNotIn("_script_brief(", source)


class LoopProbeTest(_Tmp):
    """D：离线确定性探针——生产形状 opening 驱动 run_script_loop（complete 桩不触网）。

    上一版 probe_wiring：opening 非空（生产形状）→ 首写无骨架；opening 空（回退）→ 有。
    本版反转：两条形状的首写 user 消息都必须含预切。
    """

    def probe(self, opening, locks, checker=None, max_attempts=1):
        seen = []

        def complete(role, messages):
            seen.append((role, [dict(item) for item in messages]))
            if role == "critic":
                return json.dumps({"verdict": "accept", "issues": []}, ensure_ascii=False)
            if role == "specialist":
                return "节点正文"
            return json.dumps({"script": FILLED_60, "title": "雨夜"}, ensure_ascii=False)

        outcome = run_script_loop(
            PROJECT["brief"], locks=locks, opening=opening,
            max_attempts=max_attempts, complete=complete,
            checker=checker or _ok_checker, reviewer=_semantic_pass)
        return seen, outcome

    def first_specialist_user(self, seen):
        for role, messages in seen:
            if role == "specialist":
                users = [item["content"] for item in messages if item.get("role") == "user"]
                self.assertTrue(users, "specialist 消息里没有 user 简报")
                return users[-1]
        self.fail("回路一次 specialist 都没调用（首写装配没跑）")

    def test_production_opening_first_write_user_carries_plan(self):
        opening = self.brief()
        self.assertTrue(opening.strip())
        seen, outcome = self.probe(opening, LOCKS_60)
        user = self.first_specialist_user(seen)
        self.assertIn(PLAN_MARKER, user,
                      "生产形状 opening 的首写 user 消息没有预切——§13.2 断点未修复")
        self.assertIn("EP001-SC01（0s - 15s）", user)
        self.assertIn("EP001-SC04（45s - 60s）", user)
        self.assertIn("逐场时长相加恰=总时长 60 秒", user)
        self.assertEqual(user.count(PLAN_MARKER), 1, "预切在首写消息里叠了多份")
        self.assertIn("用户原文", user)
        self.assertEqual(outcome["status"], "pass", outcome.get("stop_reason"))

    def test_empty_opening_fallback_still_carries_plan(self):
        """对照组：opening 空 → _first_write_user 回退形状（上一版唯一通的路）仍含预切。"""
        seen, outcome = self.probe("", LOCKS_60)
        user = self.first_specialist_user(seen)
        self.assertIn(PLAN_MARKER, user)
        self.assertIn("EP001-SC04（45s - 60s）", user)
        self.assertEqual(outcome["status"], "pass")

    def test_no_lock_opening_has_no_plan_in_loop(self):
        opening = self.brief(locks={})
        seen, _outcome = self.probe(opening, {})
        user = self.first_specialist_user(seen)
        self.assertNotIn(PLAN_MARKER, user)
        self.assertNotIn(SKELETON_MARKER, user)

    def test_generator_messages_with_production_opening_does_not_duplicate(self):
        """generator_messages（单元 API）吃生产 opening：_with_skeleton 见骨架已在
        简报里就原样返回——预切恰好一份，不叠第二份。"""
        from Agents.workers.script import generator_messages

        opening = self.brief()
        messages = generator_messages({
            "opening": opening, "locks": LOCKS_60, "draft": "", "attempt": 0,
            "source": PROJECT["brief"],
        })
        user = messages[-1]["content"]
        self.assertIn(PLAN_MARKER, user)
        self.assertEqual(user.count(PLAN_MARKER), 1)
        self.assertEqual(user, opening.strip())


class InLoopRepairTest(_Tmp):
    """E：循环内返修轮用 prior 稿骨架，不注入预切（别污染返修）。"""

    def test_repair_segment_uses_prior_skeleton_not_plan(self):
        from Agents.worker import revision_brief
        from Agents.workers.script import _with_skeleton

        # generate attempt>1 的原样接缝：_with_skeleton(revision_brief(...), state)。
        state = {"locks": LOCKS_60, "draft": PRIOR_2_SCENES}
        repair_text = _with_skeleton(revision_brief(
            "script", "任务：剧本", PRIOR_2_SCENES,
            {"verdict": "revise", "issues": []},
            {"ok": False, "errors": ["FAIL: 场次时段合计 75 锁定 60"]},
        ), state)
        self.assertNotIn(PLAN_MARKER, repair_text, "返修段被预切污染")
        self.assertIn(SKELETON_MARKER, repair_text)
        # prior 稿的已确认场次形状（- 列表行），不是预切的 4×15。
        self.assertIn("- EP001-SC01｜内·候车室·夜（0s - 30s）", repair_text)
        self.assertIn("- EP001-SC02｜外·站台·夜（30s - 60s）", repair_text)
        self.assertNotIn("EP001-SC04", repair_text)

    def test_loop_repair_round_specialist_tail_has_no_plan(self):
        """整回路探针：第 1 轮机检 FAIL（点名 formal-script 节点）→ 第 2 轮返修。
        返修 specialist 消息的返修段（「只改点到本节点原文的失败项」之后）必须
        是 prior 稿骨架、无预切标记。opening 简报随轮次保留是 opening_or_fallback
        的既定行为（本轮不改），返修段自身不许再带预切。"""
        calls = {"n": 0}

        def checker(text, state=None):
            del text, state
            calls["n"] += 1
            if calls["n"] == 1:
                return {"ok": False, "warnings": [], "exit_code": 1,
                        "errors": ["FAIL: sd-script-engine/references/formal-script.md "
                                   "场次时段合计 75 锁定 60"]}
            return {"ok": True, "errors": [], "warnings": []}

        seen, outcome = LoopProbeTest.probe(
            self, self.brief(), LOCKS_60, checker=checker, max_attempts=2)
        self.assertEqual(outcome["status"], "pass", outcome.get("stop_reason"))
        self.assertEqual(calls["n"], 2, "没跑到返修轮，这条断言就成了空壳")
        specialists = [messages for role, messages in seen if role == "specialist"]
        self.assertGreaterEqual(len(specialists), 5, "返修轮没有重跑点名节点")
        repair_user = [item["content"] for item in specialists[-1]
                       if item.get("role") == "user"][-1]
        self.assertIn("只改点到本节点原文的失败项", repair_user)
        tail = repair_user.split("只改点到本节点原文的失败项", 1)[1]
        self.assertNotIn(PLAN_MARKER, tail, "返修段被预切污染")
        self.assertIn(SKELETON_MARKER, tail)
        self.assertIn("- EP001-SC01｜内·候车室·夜（0s - 15s）", tail)
        # 首写轮（第 1 条 specialist）仍带预切——接线没有因为返修探针而退化。
        first_user = [item["content"] for item in specialists[0]
                      if item.get("role") == "user"][-1]
        self.assertIn(PLAN_MARKER, first_user)


class FoldInertnessTest(_Tmp):
    """F：预切进简报后，skeleton_fold 仍抽不到「已确认场次」→ 生产合并行为不变。

    简报尾部还有能力卡（- 列表行），_skeleton_from_brief 会把它一并圈进骨架区——
    必须证明卡行也不会被误认成锁定场次。
    """

    def test_production_brief_does_not_activate_script_fold(self):
        from Agents.workers.skeleton_fold import (
            _locked_script_scenes,
            _skeleton_from_brief,
            fold_stage_draft,
        )

        for locks in (LOCKS_60, dict(LOCKS_60, route="happywan-45", duration_seconds=45),
                      dict(LOCKS_60, model="2.0", route="seedance-prompts")):
            with self.subTest(locks=locks):
                brief = self.brief(locks=locks)
                region = _skeleton_from_brief(brief, SKELETON_MARKER + "。")
                self.assertTrue(region.strip(), "简报里没有骨架区（接线断了）")
                self.assertEqual(_locked_script_scenes(region), [],
                                 "预切/能力卡被误认成已确认场次，折叠会改变生产行为")
                folded = fold_stage_draft("script", brief, [
                    {"skill": "sd-script-engine/references/formal-script.md",
                     "text": FILLED_60},
                ])
                self.assertEqual(folded, "", "首写折叠被激活了（应当维持 director 合并）")


class CapabilityCardCoexistenceTest(_Tmp):
    """G：预切与能力卡共存——卡仍恰好一张、挂末尾（F2 不回归）。"""

    def test_card_still_single_and_last_with_plan_present(self):
        brief = self.brief()
        self.assertIn(PLAN_MARKER, brief)
        self.assertEqual(brief.count(sr.CAPABILITY_ANCHOR), 1)
        sections = sr.capability_card_sections(brief)
        self.assertEqual(len(sections), 1)
        head = brief.split(sr.CAPABILITY_ANCHOR, 1)[0]
        self.assertTrue(head.endswith("\n\n"), "卡不是独立小节（前面没空行）")
        self.assertIn("单段时长窗 2–30 秒", brief)
        happy = self.brief(locks=dict(LOCKS_60, route="happywan-45", duration_seconds=45))
        self.assertIn(PLAN_MARKER, happy)
        self.assertIn("单段时长窗 2–45 秒", happy)
        self.assertEqual(happy.count(sr.CAPABILITY_ANCHOR), 1)


if __name__ == "__main__":
    unittest.main()
