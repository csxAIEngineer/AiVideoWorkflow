# -*- coding: utf-8 -*-
"""P2 · A2/A3 —— 裁决权真的交出去了：模型只交切点，出片前按四道门分流四级出口。

口径见 ``docs/p2-packing-migration.md`` §4.4 / §5 / §7.2 与本轮任务书：

* **A2** 简报请模型提切点（只交区间与承接手段，**不交秒数**）→ ``extract`` 解析切点
  （解析失败 = ``EXT-PACK-05`` 结构化失败，绝不退回「用 DP 覆盖模型」）→
  骨架/落章按**采纳后的划分**走 → 出片前 ``end/render_loop.adjudicate_packing`` 按
  outcome 分流（``model`` / ``repair`` / ``dp_fallback`` / ``route_dp`` / ``escalate``）。
* **A3** ``_split_overlong_shots`` 默认不再静默拆镜，只有路线显式开了应急档
  （``packing.fallback=="dp"`` / 老算法路线 ``decider=="dp"``）才由程序代拆，且命中留痕。

纯函数 + 临时目录，不起模型、不联网。

    .venv-test/bin/python -m pytest tests/test_p2_decide.py -q -o addopts= -p no:warnings
"""

import logging
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from Agents.workers.feed.common import packing_groups
from Agents.workers.feed.extract import cut_plan_from_draft, strip_cut_plan_lines
from Agents.workers.feed.plan import apply_packing_plan, packing_plan_note
from Agents.workers.feed.skeleton import (
    adopted_packing,
    packing_shot_skeleton,
    parse_model_cut_plan,
)
from end.product_names import unit_heading
from end.render_loop import adjudicate_packing, load_run_state

OLD_SENTENCE = "这些单元的 duration 已经算好，按这个写，不要自己另分组，也不要把时长写短："
CUT_HEAD = "单元划分由你裁定：只交切点，不交秒数。"

# 一镜十秒三镜：DP 把整片塞进一个 30 秒单元，模型若切 1 ｜ 2-3 就必须照模型的走。
THREE = [10, 10, 10]
# 六镜 40 秒（S04 是拆镜时程序打的 action_continuous）；DP 分成 18 + 22。
SIX = [6, 7, 5, 9, 8, 5]


def board_of(rows):
    return "\n".join("## S%02d\n时长：%s" % (index, seconds)
                     for index, seconds in enumerate(rows, 1))


def feed_state(rows, model="h3", total=None, extra=None):
    state = {
        "storyboard": board_of(rows),
        "shots": [{"id": "S%02d" % index, "duration": seconds}
                  for index, seconds in enumerate(rows, 1)],
        "locks": {"model": model, "duration_seconds": total if total is not None else sum(rows)},
    }
    state.update(extra or {})
    return state


def spec_of(rows, cuts, seams, model="h3", total=None):
    return {
        "storyboard": board_of(rows),
        "shots": [{"id": "S%02d" % index, "duration": seconds}
                  for index, seconds in enumerate(rows, 1)],
        "feed": "## 【封装单元 1/2】\nduration: 10\n",
        "cut_plan": {"cuts": cuts, "seams": seams},
        "locks": {"model": model, "duration_seconds": total if total is not None else sum(rows)},
    }


def draft_with(cut_lines, rows, durations=None):
    """模型稿：切点契约 + 每单元正文（正文里的 ``duration`` 是模型自己写的数，不该被采信）。
    """
    units = durations or [sum(rows)] * (len(cut_lines.splitlines()) or 1)
    total = max(1, len(units))
    blocks = [cut_lines, ""]
    for index, seconds in enumerate(units, 1):
        blocks.extend((
            unit_heading(index, total),
            "duration: %s" % seconds,
            "subject_definitions:",
            "<Subject 1>: a woman in the rain.",
            "detailed_description:",
            "[Shot 1] she stands.",
            "overall_soundscape:",
            "Rain on stone.",
            "non_diegetic_music:",
            "N/A",
            "",
        ))
    return "\n".join(blocks)


def declared(text):
    return [float(item) for item in re.findall(r"(?m)^duration\s*[:：]\s*(\d+(?:\.\d+)?)", text)]


def codes(failures):
    return sorted({getattr(failure, "code", "") for failure in failures or []})


class BriefContractTest(unittest.TestCase):
    """A2-1｜简报把「已经算好」换成「请交切点」，并接进 ``format_gate_facts`` 的三段。"""

    def test_a_model_route_asks_for_cut_points(self):
        note = packing_plan_note(feed_state(THREE))
        self.assertIn(CUT_HEAD, note)
        self.assertIn("单元1: 镜头 1-7 ／ 承接: ② ／ 切点理由: 场景 A→B", note)
        self.assertIn("EXT-PACK-05", note)                   # 写秒数会被判什么，说在明处
        self.assertIn("① 末帧定格承接只留给", note)          # G3 的三情形，不是「① 是禁区」
        self.assertNotIn(OLD_SENTENCE, note)                 # 那句「不要自己另分组」已下线

    def test_b_gate_facts_three_blocks_are_injected(self):
        note = packing_plan_note(feed_state(THREE))
        self.assertIn("单段时长窗：", note)                   # ①窗
        self.assertIn("镜头表（镜号与时长由程序锁定，你不要写秒数）：", note)   # ②镜头表
        self.assertIn("可下刀位置", note)                     # ③可下刀位置 + 每刀允许的承接
        self.assertIn("边界 1|2", note)
        self.assertIn("承接可选", note)

    def test_c_dp_route_keeps_the_old_wording_and_old_behaviour(self):
        note = packing_plan_note(feed_state([5, 5, 5], model="minih3-15", total=15))
        self.assertIn(OLD_SENTENCE, note)
        self.assertNotIn(CUT_HEAD, note)
        self.assertNotIn("可下刀位置", note)

    def test_d_brief_names_no_model_literal(self):
        """简报里不出现模型名字面量（ratchet 只降不升：判据在路线数据，不在文案）。"""
        for model in ("h3", "2.0", "2.5", "wan3", "minih3-15"):
            note = packing_plan_note(feed_state(THREE, model=model))
            for token in ("minih3", "wan3", "seedance", "happywan"):
                self.assertNotIn(token, note, "%s 的简报漏出了路线名" % model)


class ModelCutsAdoptedTest(unittest.TestCase):
    """A2 验收①｜模型切点过了四道门 → ``packing.source == "model"``，秒数由程序 ``sum``。"""

    def test_a_adopted_partition_drives_groups_and_skeleton(self):
        state = feed_state(THREE)
        draft = draft_with("单元1: 镜头 1 ／ 承接: ② ／ 切点理由: 首镜独立成段\n单元2: 镜头 2-3",
                           THREE, [30, 30])
        decision = adopted_packing(state, draft)
        self.assertEqual(decision["outcome"], "model")
        self.assertEqual(decision["origin"], "cut_plan")
        self.assertEqual(decision["cuts"], [[1, 1], [2, 3]])
        self.assertEqual(decision["seams"], ["2"])
        # 秒数来自程序累加，不是模型写的那两个 30：
        self.assertEqual([sum(group) for group in decision["groups"]], [10, 20])
        self.assertEqual(decision["record"]["source"], "model")
        self.assertEqual(decision["record"]["pack_id"], "wan3-30")
        # DP 会把三镜塞成一单元；采纳后骨架必须跟模型的两段走。
        self.assertEqual([len(group) for group in packing_groups(state)], [3])
        self.assertEqual([[shot["id"] for shot in unit] for unit in packing_shot_skeleton(state)],
                         [["S01"], ["S02", "S03"]])

    def test_b_materialised_units_follow_the_adopted_cuts(self):
        state = feed_state(THREE)
        draft = draft_with("单元1: 镜头 1 ／ 承接: ②\n单元2: 镜头 2-3", THREE, [30, 30])
        meta = {}
        out = apply_packing_plan(draft, state, meta=meta)
        self.assertEqual(declared(out), [10, 20])
        self.assertEqual(out.count("## 【封装单元"), 2)
        self.assertNotIn("单元1: 镜头", out)                 # 切点行不进厂商提示词
        self.assertEqual(meta["packing"]["source"], "model")
        self.assertEqual(meta["packing"]["origin"], "cut_plan")

    def test_c_cut_lines_are_stripped_from_prose(self):
        raw = "单元1: 镜头 1-2 ／ 承接: ②\n单元2: 镜头 3\n\n正文保留\n"
        stripped = strip_cut_plan_lines(raw)
        self.assertNotIn("单元1: 镜头", stripped)
        self.assertIn("正文保留", stripped)
        self.assertEqual(cut_plan_from_draft(raw, feed_state(THREE))[0], [[1, 2], [3, 3]])

    def test_d_single_line_compact_form_parses(self):
        raw = ("单元1: 镜头 1-2 ／ 承接: ② ／ 切点理由: 前两句同场\n"
               "单元2: 镜头 3 ／ 切点理由: 收尾")
        cuts, seams, failures = cut_plan_from_draft(raw, feed_state(THREE))
        self.assertEqual(failures, [])
        self.assertEqual(cuts, [[1, 2], [3, 3]])
        self.assertEqual(seams, ["2"])


class RepairExitTest(unittest.TestCase):
    """A2 验收②｜违规切点走 L2 返修，``failures`` 带 owner 与 fix_hint。"""

    def test_a_overlong_unit_returns_repairs_with_owner_and_hint(self):
        state = feed_state(SIX, total=40)
        draft = draft_with("单元1: 镜头 1-5 ／ 承接: ②\n单元2: 镜头 6", SIX, [35, 5])
        decision = adopted_packing(state, draft)
        self.assertEqual(decision["outcome"], "repair")
        failures = decision["failures"]
        self.assertTrue(failures)
        self.assertEqual(codes(failures), ["EXT-PACK-01"])
        self.assertEqual(failures[0].owner, "feed")          # 模型自己改得动的才进 L2
        self.assertTrue(failures[0].fix_hint.strip())
        self.assertIn("Σ=35", failures[0].message)
        self.assertIsNone(decision["record"])                # 没采纳就不落划分
        self.assertIn("机检/审查没过", decision["brief"])     # compose_repair_brief 的三件必带

    def test_b_bad_seam_choice_is_l2_not_silently_fixed(self):
        """G3 判据不写反：① 只许落在那三种位置，其它位置写 ① = 返修。"""
        state = feed_state(SIX, total=40)
        draft = draft_with("单元1: 镜头 1-3 ／ 承接: ①\n单元2: 镜头 4-6", SIX, [18, 22])
        decision = adopted_packing(state, draft)
        self.assertEqual(decision["outcome"], "repair")
        self.assertEqual(codes(decision["failures"]), ["EXT-PACK-03"])
        self.assertIn("末帧定格承接", decision["failures"][0].message)

    def test_c_legal_first_frame_seam_on_action_continuous_is_adopted(self):
        """同一把刀换了合法的 ②，或者位置真有 action_continuous，就该放行（别把 ① 当禁区）。"""
        rows = [dict(id="S04", duration=9, scene_id="SC02", action_continuous=True)]
        state = feed_state([6, 7, 5, 9, 8, 5], total=40)
        state["shots"][3]["action_continuous"] = True
        state["shots"][3]["scene_id"] = "SC02"
        self.assertTrue(rows)
        draft = draft_with("单元1: 镜头 1-3 ／ 承接: ②\n单元2: 镜头 4-6", [6, 7, 5, 9, 8, 5], [18, 22])
        decision = adopted_packing(state, draft)
        self.assertEqual(decision["outcome"], "model")
        self.assertEqual(decision["seams"], ["2"])


class SecondsRejectedTest(unittest.TestCase):
    """A2 验收⑤｜模型伸手写秒数 = 格式错 ``EXT-PACK-05``，不退回 DP 覆盖。"""

    def test_a_seconds_in_cut_line_are_rejected(self):
        state = feed_state(THREE)
        draft = draft_with("单元1: 镜头 1-2（20秒） ／ 承接: ②\n单元2: 镜头 3", THREE, [20, 10])
        plan = parse_model_cut_plan(state, draft)
        self.assertTrue(plan["found"])
        self.assertEqual(plan["cuts"], [])
        self.assertEqual(codes(plan["failures"]), ["EXT-PACK-05"])
        self.assertEqual(plan["failures"][0].owner, "feed")
        self.assertIn("模型不写秒数", plan["failures"][0].fix_hint)

    def test_b_structural_failure_does_not_get_overwritten_by_dp(self):
        state = feed_state(THREE)
        draft = draft_with("单元1: 镜头 1-2（20秒）\n单元2: 镜头 3", THREE, [20, 10])
        meta = {}
        out = apply_packing_plan(draft, state, meta=meta)
        self.assertEqual(meta["packing"]["outcome"], "repair")
        self.assertEqual(meta["packing"]["failures"][0]["code"], "EXT-PACK-05")
        self.assertEqual(declared(out), [20, 10])            # 模型的数原样留着，等它自己改
        self.assertNotIn("镜头 1-2（20秒）", out)             # 但那几行不进正文
        self.assertEqual([len(group) for group in packing_groups(state)], [3])  # DP 是另一套切法

    def test_c_missing_seam_declaration_is_structural(self):
        state = feed_state(THREE)
        draft = draft_with("单元1: 镜头 1\n单元2: 镜头 2-3", THREE, [10, 20])
        _cuts, _seams, failures = cut_plan_from_draft(draft, state)
        self.assertEqual(codes(failures), ["EXT-PACK-05"])
        self.assertIn("承接", failures[0].fix_hint)


def _capture_warnings(name):
    """``assertNoLogs`` 是 3.10+ 的；本仓跑 3.9，自己挂个 handler 数 WARNING。"""
    logger = logging.getLogger(name)
    seen = []

    class _Catch(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                seen.append(record.getMessage())

    handler = _Catch()
    logger.addHandler(handler)
    return seen, handler


class RenderAdjudicationTest(unittest.TestCase):
    """A2-3｜出片前 ``adjudicate_packing``：采纳 / 兜底留痕 / 老路线不动。"""

    def setUp(self):
        self.work_dir = Path(tempfile.mkdtemp())

    def _records(self):
        state = load_run_state(self.work_dir)
        return state.get("packing") or {}, state.get("packing_repair") or {}

    def test_a_model_partition_is_recorded(self):
        spec = spec_of(THREE, [[1], [2, 3]], ["2"])
        decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"])
        self.assertEqual(decision["outcome"], "model")
        self.assertEqual(decision["groups"], [[10.0], [10.0, 10.0]])
        packing, repair = self._records()
        self.assertEqual(packing["source"], "model")
        self.assertEqual(packing["units"], 2)
        self.assertEqual(repair, {})

    def test_b_dp_fallback_records_and_warns(self):
        """验收③｜返修用满 → ``dp_fallback``：DP 分组 + ``record_packing`` 留痕 + WARNING。"""
        spec = spec_of(SIX, [[1, 5], [6, 6]], ["2"], total=40)
        with self.assertLogs("end.render_loop", level="WARNING") as box:
            decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"],
                                          repairs_used=3)
        self.assertEqual(decision["outcome"], "dp_fallback")
        self.assertEqual([sum(group) for group in decision["groups"]], [18, 22])
        packing, _repair = self._records()
        self.assertEqual(packing["source"], "dp_fallback")
        self.assertEqual(packing["repairs_used"], 3)
        self.assertIn("回退 DP", packing["reason"])
        self.assertIn("DP 应急兜底", "\n".join(box.output))

    def test_c_repair_outcome_hands_off_without_routing(self):
        spec = spec_of(SIX, [[1, 5], [6, 6]], ["2"], total=40)
        decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"], repairs_used=0)
        self.assertEqual(decision["outcome"], "repair")
        handoff = decision["handoff"]
        self.assertEqual(handoff["kind"], "packing_repair")
        self.assertEqual(handoff["owner"], "feed")
        self.assertEqual(handoff["codes"], ["EXT-PACK-01"])
        self.assertTrue(all(item["fix_hint"] for item in handoff["failures"]))
        _packing, repair = self._records()
        self.assertEqual(repair["kind"], "packing_repair")   # 落盘了，等 worker 侧接路由
        self.assertEqual(load_run_state(self.work_dir).get("packing"), {})

    def test_d_escalate_asks_for_storyboard(self):
        """A3 的另一半：根因在镜头表 → 只上报「退回 P3 分镜」，本模块不静默拆镜。"""
        spec = spec_of([40, 8], [[1], [2]], ["2"], total=48)
        decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"], repairs_used=3)
        self.assertEqual(decision["outcome"], "escalate")
        handoff = decision["handoff"]
        self.assertEqual(handoff["kind"], "packing_escalate")
        self.assertEqual(handoff["owner"], "storyboard")
        self.assertEqual(handoff["escalate_to"], "storyboard")
        self.assertTrue(decision["groups"] == [])            # 没兜底、没改稿
        _packing, repair = self._records()
        self.assertEqual(repair["kind"], "packing_escalate")

    def test_e_strict_escalate_raises_blocked(self):
        spec = spec_of([40, 8], [[1], [2]], ["2"], total=48)
        from end.render_loop import PackingBlocked
        with self.assertRaises(PackingBlocked) as box:
            adjudicate_packing(spec, self.work_dir, locks=spec["locks"], repairs_used=3,
                               strict=True)
        self.assertEqual(box.exception.escalate_to, "storyboard")

    def test_f_minih3_15_stays_on_the_old_algorithm(self):
        """验收④｜``minih3-15``（``decider="dp"``）完全走旧路径：不裁决、不留痕、不告警。"""
        spec = spec_of(THREE, [[1], [2, 3]], ["2"], model="minih3-15", total=30)
        seen, handler = _capture_warnings("end.render_loop")
        try:
            decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"], repairs_used=9)
        finally:
            logging.getLogger("end.render_loop").removeHandler(handler)
        self.assertEqual(decision["outcome"], "route_dp")
        self.assertEqual(seen, [])                           # 老算法不是降级，不告警
        self.assertIsNone(decision["record"])
        self.assertIsNone(decision["handoff"])
        packing, repair = self._records()
        self.assertEqual(packing, {})
        self.assertEqual(repair, {})
        state = feed_state(THREE, model="minih3-15")
        feed = adopted_packing(state, "单元1: 镜头 1 ／ 承接: ②\n单元2: 镜头 2-3\n")
        self.assertEqual(feed["outcome"], "route_dp")
        # 老算法原样分组：与 ``packing_groups`` 逐位相同，模型交的切点根本不进这套。
        self.assertEqual(feed["groups"], packing_groups(state))
        self.assertEqual([len(group) for group in feed["groups"]], [1, 1, 1])
        self.assertIsNone(feed["record"])

    def test_g_no_cut_plan_changes_nothing(self):
        """A2 之前的稿子（没交切点）不在本轮分流里：不裁决、不落盘。"""
        spec = spec_of(THREE, [], [], total=30)
        spec.pop("cut_plan")
        decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"])
        self.assertEqual(decision["outcome"], "")
        self.assertEqual(self._records(), ({}, {}))

    def test_h_cut_lines_in_the_feed_are_the_adjudication_input(self):
        spec = {"storyboard": board_of(THREE),
                "shots": [{"id": "S%02d" % index, "duration": seconds}
                          for index, seconds in enumerate(THREE, 1)],
                "feed": "单元1: 镜头 1 ／ 承接: ②\n单元2: 镜头 2-3\n\n## 【封装单元 1/2】\nduration: 10\n",
                "locks": {"model": "h3", "duration_seconds": 30}}
        decision = adjudicate_packing(spec, self.work_dir, locks=spec["locks"])
        self.assertEqual(decision["outcome"], "model")
        self.assertEqual(decision["origin"], "feed")
        self.assertEqual(decision["cuts"], [[1, 1], [2, 3]])


class StoryboardSplitDefaultTest(unittest.TestCase):
    """A3｜``_split_overlong_shots`` 默认只报不切；程序代拆要有路线的显式应急档。"""

    SCRIPT = (
        "## EP001-SC01｜外·场地·日（0s - 40s）\n\n"
        "出场：大侠\n"
        "情节：一场四十秒的戏。\n"
        "对白：大侠：到此为止。\n"
    )

    def _skeleton(self, model="h3", policy=None):
        from Agents.workers.storyboard_skeleton import storyboard_skeleton
        locks = {"duration_seconds": 40, "aspect": "16:9"}
        if model:
            locks["model"] = model
        if policy is None:
            return storyboard_skeleton({"source": self.SCRIPT, "locks": locks})
        with mock.patch("Agents.workers.storyboard_skeleton.route_packing", return_value=policy):
            return storyboard_skeleton({"source": self.SCRIPT, "locks": locks})

    def test_a_no_emergency_slot_means_no_program_split(self):
        skeleton = self._skeleton(policy={"decider": "model", "fallback": "none"})
        self.assertEqual([shot["duration"] for shot in skeleton["shots"]], [40])
        self.assertFalse(skeleton["auto_split"])
        failures = skeleton["packing_failures"]
        self.assertEqual(codes(failures), ["EXT-PACK-01"])
        self.assertEqual(failures[0].owner, "storyboard")     # L4 的路由键
        self.assertIn("没有代你拆镜", failures[0].fix_hint)
        self.assertTrue(all("action_continuous" not in shot or not shot["action_continuous"]
                            for shot in skeleton["shots"]))

    def test_b_hit_without_split_is_still_loud(self):
        from Agents.workers.storyboard_skeleton import storyboard_skeleton
        with mock.patch("Agents.workers.storyboard_skeleton.route_packing",
                        return_value={"decider": "model", "fallback": "none"}):
            with self.assertLogs("Agents.workers.storyboard_skeleton", level="WARNING") as box:
                storyboard_skeleton({"source": self.SCRIPT,
                                     "locks": {"duration_seconds": 40, "model": "h3",
                                               "aspect": "16:9"}})
        text = "\n".join(box.output)
        self.assertIn("EXT-PACK-01", text)
        self.assertIn("未预切", text)

    def test_c_emergency_dp_slot_still_splits_and_leaves_a_trace(self):
        skeleton = self._skeleton()                          # 现网三档都是 fallback=dp
        self.assertTrue(skeleton["auto_split"])
        self.assertEqual([shot["duration"] for shot in skeleton["shots"]], [30, 10])
        self.assertEqual(skeleton["packing_failures"][0].owner, "storyboard")
        self.assertIn("应急档", skeleton["packing_failures"][0].fix_hint)

    def test_d_allocate_shot_durations_honours_explicit_flag(self):
        from Agents.workers.storyboard_skeleton import allocate_shot_durations, _scene_units
        scenes = _scene_units(self.SCRIPT)
        failures = []
        shots = allocate_shot_durations(scenes, 40, max_shot_seconds=30, report=failures,
                                        allow_split=False)
        self.assertEqual([shot["duration"] for shot in shots], [40])
        self.assertEqual(codes(failures), ["EXT-PACK-01"])

    def test_e_emergency_slot_comes_from_route_data_not_a_name(self):
        from Agents.workers.storyboard_skeleton import _program_split_allowed
        cases = (
            ({"decider": "model", "fallback": "dp"}, True),
            ({"decider": "dp", "fallback": "none"}, True),      # 即将下线那条：老算法照旧
            ({"decider": "model", "fallback": "none"}, False),
            ({}, False),
        )
        for policy, want in cases:
            with mock.patch("Agents.workers.storyboard_skeleton.route_packing",
                            return_value=policy):
                self.assertEqual(_program_split_allowed({"model": "h3"}), want, policy)


class LoopHandoffTest(unittest.TestCase):
    """交接面：裁决结构（worker 侧要接的键）在封装图这一侧也拿得到。"""

    def test_decision_note_carries_routing_keys(self):
        from Agents.workers.feed.plan import packing_decision_note
        state = feed_state(SIX, total=40)
        adopted_packing(state, "单元1: 镜头 1-5 ／ 承接: ②\n单元2: 镜头 6\n")
        note = packing_decision_note(state)
        self.assertEqual(note["outcome"], "repair")
        self.assertEqual(note["origin"], "cut_plan")
        self.assertEqual(note["budget"], 3)                   # refine 档：packing.max_repair.refine
        self.assertEqual(note["escalate_to"], "storyboard")
        self.assertEqual(note["failures"][0]["owner"], "feed")
        self.assertEqual(note["failures"][0]["code"], "EXT-PACK-01")
        self.assertTrue(note["failures"][0]["fix_hint"])
        self.assertTrue(note["brief"])

    def test_repair_budget_is_per_endpoint(self):
        state = feed_state(SIX, total=40, extra={"locks": {"model": "h3", "duration_seconds": 40,
                                                           "packing_mode": "fast"}})
        fast = adopted_packing(state, "单元1: 镜头 1-5 ／ 承接: ②\n单元2: 镜头 6\n")
        self.assertEqual(fast["budget"], 1)
        state_fast = feed_state(SIX, total=40)
        spent = adopted_packing(state_fast, "单元1: 镜头 1-5 ／ 承接: ②\n单元2: 镜头 6\n",
                                mode="fast", repairs_used=1)
        self.assertEqual(spent["outcome"], "dp_fallback")


if __name__ == "__main__":
    unittest.main()
