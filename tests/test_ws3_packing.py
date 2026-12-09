"""WS-3 · 单元划分四道门（G1–G4）、四级出口（L1–L4）与三处消灭静默降级。

纯函数测试：不起模型、不联网。口径见 ``docs/p2-packing-migration.md`` §4/§7。

    .venv-test/bin/python -m pytest tests/test_ws3_packing.py -q -o addopts=
"""

import json
import tempfile
import unittest
from pathlib import Path

from end import packing_gate as pg
from extensibility import Failure

# 一条 35 秒的镜头表：SC01 三镜（台词收句）+ SC02 两镜（S04 是被预切的连贯动作）
ROWS = [
    {"id": "S01", "duration": 6, "scene_id": "SC01", "dialogue": "女生：这雨没完没了。"},
    {"id": "S02", "duration": 7, "scene_id": "SC01", "dialogue": "男生：那就站着。"},
    {"id": "S03", "duration": 5, "scene_id": "SC01", "dialogue": ""},
    {"id": "S04", "duration": 9, "scene_id": "SC02", "dialogue": "", "action_continuous": True},
    {"id": "S05", "duration": 8, "scene_id": "SC02", "dialogue": "女生：别改了。"},
]
WAN30 = {"unit_min": 2, "unit_max": 30, "pack_target": 30}
CAPS = {"continuity": {"extend": "tail_hint", "reference_video": True, "first_frame": True},
        "frames_vs_reference_mutex": True}


class _NoRouteLocks:
    """假装包表读不到的 ``locks`` 替身（route_* 全空）。"""

    SEAM_OPTIONS = pg.SEAM_OPTIONS

    @staticmethod
    def route_pack_id(model=None, locks=None):
        return ""

    @staticmethod
    def route_facts(pack_id=None, total_seconds=None):
        return {}

    @staticmethod
    def route_packing(pack_id=None):
        return {}

    @staticmethod
    def route_caps(pack_id=None):
        return {}

    @staticmethod
    def route_continuity(pack_id=None):
        return {}

    @staticmethod
    def route_limits(pack_id=None):
        return {}


def codes(failures):
    return sorted({failure.code for failure in failures})


class FactsTest(unittest.TestCase):
    """路线窗只有一个出处：包事实（× 锁值收窄档），不是本文件里的常数。"""

    def test_a_window_comes_from_the_pack(self):
        window = pg.unit_window_for(model="h3", total_seconds=35)
        self.assertEqual((window["unit_min"], window["unit_max"]), (2, 30))
        self.assertEqual(window["pack_id"], "wan3-30")

    def test_b_narrowed_lock_value_is_respected(self):
        """旧锁值收窄档（一包两档）：窗取 15，不是并集上界 30。"""
        window = pg.unit_window_for(locks={"model": "2.0"})
        self.assertEqual(window["unit_max"], 15)

    def test_c_missing_facts_refuse_to_adjudicate(self):
        with self.assertRaises(pg.PackingFactsError) as box:
            pg.facts_for(facts={"unit_min": 2})            # 有下限没上限 = 窗不完整
        self.assertEqual(codes(box.exception.failures), ["EXT-PACK-06"])

    def test_c2_no_pack_table_means_no_window_and_no_adjudication(self):
        """包表读不到：窗给空（格式化不炸门），裁决路径照抛。"""
        from unittest import mock

        with mock.patch.object(pg, "_route_locks", _NoRouteLocks()):
            self.assertEqual(pg.unit_window_for(model="h3"), {})
            with self.assertRaises(pg.PackingFactsError):
                pg.facts_for(model="h3")

    def test_c3_window_reads_the_packing_prefer(self):
        self.assertEqual(pg.unit_window_for(model="h3")["prefer"], "fill_target")

    def test_d_policy_reads_packing_block(self):
        self.assertEqual(pg.decider(model="h3"), "model")
        self.assertEqual(pg.fallback_target(model="h3"), "dp")
        self.assertEqual(pg.escalate_target(model="h3"), "storyboard")
        self.assertEqual(pg.repair_budget(model="h3", mode="fast"), 1)
        self.assertEqual(pg.repair_budget(model="h3", mode="refine"), 3)


class CutPlanParseTest(unittest.TestCase):
    def test_a_parses_units_and_seams(self):
        cuts, seams = pg.parse_cut_plan(
            "单元1: 镜头 1-3\n切点理由: 巷内节拍\n承接: ②\n单元2: 镜头 4-5\n", len(ROWS))
        self.assertEqual(cuts, [[1, 3], [4, 5]])
        self.assertEqual(seams, ["2"])

    def test_b_single_shot_unit_may_omit_the_end(self):
        cuts, seams = pg.parse_cut_plan("单元1: 镜头 1-4\n承接: ②\n单元2: 镜头 5\n", len(ROWS))
        self.assertEqual(cuts, [[1, 4], [5, 5]])
        self.assertEqual(seams, ["2"])

    def test_c_seconds_on_a_cut_line_are_refused(self):
        with self.assertRaises(pg.CutPlanError):
            pg.parse_cut_plan("单元1: 镜头 1-3\n单元2: 镜头 4-5 秒\n", len(ROWS))

    def test_d_gap_between_units_is_a_structure_error(self):
        with self.assertRaises(pg.CutPlanError) as box:
            pg.parse_cut_plan("单元1: 镜头 1-2\n承接: ②\n单元2: 镜头 4-5\n", len(ROWS))
        self.assertEqual(codes(box.exception.failures), ["EXT-PACK-05"])

    def test_e_missing_seam_is_a_structure_error(self):
        with self.assertRaises(pg.CutPlanError) as box:
            pg.parse_cut_plan("单元1: 镜头 1-3\n单元2: 镜头 4-5\n", len(ROWS))
        self.assertIn("承接", box.exception.failures[0].message)

    def test_f_duplicate_unit_number(self):
        with self.assertRaises(pg.CutPlanError):
            pg.parse_cut_plan("单元1: 镜头 1-3\n承接: ②\n单元1: 镜头 4-5\n", len(ROWS))


class GateG1Test(unittest.TestCase):
    def test_a_over_cap_names_the_knife_and_measured_sum(self):
        failures = pg.gate_unit_sums([[1, 5]], ROWS, WAN30)
        self.assertEqual(codes(failures), ["EXT-PACK-01"])
        self.assertEqual(failures[0].owner, "feed")
        self.assertIn("Σ=35s", failures[0].message)
        self.assertIn("超上限 30s", failures[0].message)
        self.assertIn("镜头 1-5", failures[0].scope)

    def test_b_single_shot_over_cap_routes_to_storyboard(self):
        """单镜超上限：封装层无处可切 → owner=storyboard（L4 escalate 的数据来源）。"""
        rows = pg.normalize_rows(ROWS + [{"id": "S06", "duration": 44, "scene_id": "SC03"}])
        failures = pg.gate_unit_sums([[1, 5], [6, 6]], rows, WAN30)
        board = [f for f in failures if f.owner == "storyboard"]
        self.assertEqual(codes(board), ["EXT-PACK-01"])
        self.assertIn("回分镜", board[0].fix_hint)
        self.assertIn("禁止钳成 30s", board[0].fix_hint)

    def test_c_under_min_is_failed_not_raised(self):
        failures = pg.gate_unit_sums([[1, 4], [5, 5]], ROWS, {"unit_min": 10, "unit_max": 30})
        self.assertIn("短于本路线单段下限 10s", "；".join(f.message for f in failures))

    def test_d_vendor_floor_is_not_the_effective_floor(self):
        """D（lead 裁定）：G1 下界 = max(路线 unit_min, RENDER_MIN_SECONDS=4)。

        三条包 ``unit_seconds[0]=2`` 是接口能力，而一发最短实际 4 秒
        （``end/workflow_from_spec.MIN_SECONDS=4``、``group_shot_durations(minimum=4)``）。
        若 G1 按 2 判绿，模型裁一条 3 秒单元会过闸、却在渲染端被静默抬到 4 秒 ——
        又造出一处「门绿但成片时长≠分镜」的静默。所以这里必须判红，不是放行。
        """
        self.assertEqual(4, pg.RENDER_MIN_SECONDS)
        self.assertEqual(4, pg.effective_unit_min({"unit_min": 2}))
        self.assertEqual(10, pg.effective_unit_min({"unit_min": 10}))
        rows = pg.normalize_rows([{"id": "S01", "duration": 3, "scene_id": "SC01"}])
        failures = pg.gate_unit_sums([[1, 1]], rows, {"unit_min": 2, "unit_max": 30})
        self.assertEqual(["EXT-PACK-01"], codes(failures), "3 秒单元被放行了，静默抬升会回到渲染端")
        self.assertIn("短于本路线单段下限 4s", failures[0].message)


class GateG2Test(unittest.TestCase):
    def test_a_missing_shot_is_reported(self):
        failures = pg.gate_shot_coverage([[1, 2], [4, 5]], ROWS)
        self.assertIn("EXT-PACK-02", codes(failures))
        self.assertIn("S03", "；".join(f.message + f.fix_hint for f in failures))

    def test_b_duplicate_shot_is_reported(self):
        failures = pg.gate_shot_coverage([[1, 3], [3, 5]], ROWS)
        self.assertIn("EXT-PACK-02", codes(failures))

    def test_c_inverted_range_is_reported(self):
        failures = pg.gate_shot_coverage([[3, 1], [2, 5]], ROWS)
        self.assertIn("倒挂", "；".join(f.message for f in failures))


class GateG3Test(unittest.TestCase):
    def test_a_first_frame_at_a_discrete_cut_fails(self):
        failures = pg.gate_seam_choice([[1, 2], [3, 5]], ["1"], ROWS, WAN30, CAPS)
        self.assertEqual(codes(failures), ["EXT-PACK-03"])
        self.assertIn("离散镜头一律用参考素材锁一致性", failures[0].fix_hint)

    def test_b_action_continuous_cut_may_use_first_frame(self):
        """撤销的旧说法：``①`` 处**不是**禁区——action_continuous 正是该切且必须接续的位置。"""
        self.assertEqual(pg.gate_seam_choice([[1, 3], [4, 5]], ["1"], ROWS, WAN30, CAPS), [])

    def test_c_scene_over_cap_is_the_third_allowed_case(self):
        rows = pg.normalize_rows([
            {"id": "S01", "duration": 20, "scene_id": "SC01"},
            {"id": "S02", "duration": 20, "scene_id": "SC01"},
        ])
        self.assertIn("单场超过本路线单段上限被拆开", pg.first_frame_cases(rows, 1, WAN30))
        self.assertEqual(pg.gate_seam_choice([[1, 1], [2, 2]], ["1"], rows, WAN30, CAPS), [])

    def test_d_route_without_first_frame_refuses_it(self):
        caps = {"continuity": {"first_frame": False}, "frames_vs_reference_mutex": True}
        failures = pg.gate_seam_choice([[1, 3], [4, 5]], ["① 末帧定格承接"], ROWS, WAN30, caps)
        self.assertIn("不支持首帧接续", failures[0].message)

    def test_e_missing_or_unknown_seam(self):
        failures = pg.gate_seam_choice([[1, 3], [4, 5]], [""], ROWS, WAN30, CAPS)
        self.assertEqual(codes(failures), ["EXT-PACK-03"])

    def test_f_options_advertise_the_legal_seams(self):
        self.assertEqual(pg.seam_options_for(ROWS, 3, WAN30, CAPS), ["1", "2", "3", "4"])
        self.assertEqual(pg.seam_options_for(ROWS, 1, WAN30, CAPS), ["2", "3", "4"])


class GateG4Test(unittest.TestCase):
    def test_a_cut_inside_a_spoken_line_fails(self):
        rows = pg.normalize_rows([
            {"id": "S01", "duration": 6, "scene_id": "SC01", "dialogue": "女生：这雨"},
            {"id": "S02", "duration": 7, "scene_id": "SC01", "dialogue": "没完没了。"},
        ])
        failures = pg.gate_dialogue_whole([[1, 1], [2, 2]], rows)
        self.assertEqual(codes(failures), ["EXT-PACK-04"])

    def test_b_dialogue_split_relation_fails(self):
        rows = pg.normalize_rows([
            {"id": "S01", "duration": 6, "scene_id": "SC01", "scene_relation": "dialogue_split"},
            {"id": "S02", "duration": 7, "scene_id": "SC01"},
        ])
        self.assertEqual(codes(pg.gate_dialogue_whole([[1, 1], [2, 2]], rows)), ["EXT-PACK-04"])

    def test_c_cut_at_a_sentence_end_is_fine(self):
        self.assertEqual(pg.gate_dialogue_whole([[1, 2], [3, 5]], ROWS), [])


class EvaluateTest(unittest.TestCase):
    def test_a_clean_division_passes_all_four(self):
        self.assertEqual(pg.evaluate_packing([[1, 3], [4, 5]], ["1"], ROWS, facts=WAN30, caps=CAPS), [])

    def test_b_empty_rows_refuse(self):
        failures = pg.evaluate_packing([[1, 1]], [], [], facts=WAN30, caps=CAPS)
        self.assertEqual(codes(failures), ["EXT-PACK-06"])

    def test_c_gates_subset_skips_seams_for_dp_products(self):
        failures = pg.evaluate_packing([[1, 3], [4, 5]], None, ROWS, facts=WAN30, caps=CAPS,
                                       gates=("G1", "G2"))
        self.assertEqual(failures, [])


class LadderTest(unittest.TestCase):
    """L1 → L2 → L3 → L4（``minih3-15`` 的 ``decider:"dp"`` 原样走老算法）。"""

    def test_a_L1_adopts_the_model(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-3\n承接: ①\n单元2: 镜头 4-5\n",
                                     model="h3", total_seconds=35)
        self.assertEqual(decision["outcome"], "model")
        self.assertEqual(decision["record"]["source"], "model")
        self.assertEqual(decision["cuts"], [[1, 3], [4, 5]])
        self.assertEqual(pg.d_lock_values(decision["units"]), ["none", "1"])
        self.assertTrue(decision["units"][1]["no_reference"])
        self.assertEqual([unit["seconds"] for unit in decision["units"]], [18.0, 17.0])

    def test_b_L2_brief_carries_gate_knife_and_measured_values(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-5\n", model="h3", total_seconds=35)
        self.assertEqual(decision["outcome"], "repair")
        self.assertEqual(decision["repairs_used"], 0)
        self.assertEqual(decision["budget"], 3)
        brief = decision["brief"]
        self.assertIn("EXT-PACK-01", brief)             # 哪道门
        self.assertIn("单元 1 镜头 1-5 Σ=35s", brief)    # 哪一刀 + 实测
        self.assertIn("可下刀位置", brief)               # 可下刀位置清单
        self.assertIn("边界 3|4", brief)

    def test_c_fast_budget_is_one(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-5\n", model="h3",
                                     total_seconds=35, mode="fast", repairs_used=1)
        self.assertEqual(decision["outcome"], "dp_fallback")   # 用满 → L3，不再返修

    def test_d_L3_dp_fallback_keeps_working_and_leaves_a_trace(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-5\n", model="h3",
                                     total_seconds=35, repairs_used=3)
        self.assertEqual(decision["outcome"], "dp_fallback")
        record = decision["record"]
        self.assertEqual(record["source"], "dp_fallback")
        self.assertEqual(record["repairs_used"], 3)
        self.assertIn("EXT-PACK-01", record["reason"])
        # 兜底产物仍然过 G1/G2，且秒数由程序 sum
        self.assertEqual(pg.evaluate_packing(decision["cuts"], None, ROWS, facts=WAN30, caps=CAPS,
                                             gates=("G1", "G2")), [])
        self.assertEqual(sum(sum(g) for g in decision["groups"]), 35.0)

    def test_e_L4_escalates_instead_of_splitting_silently(self):
        rows = ROWS + [{"id": "S06", "duration": 44, "scene_id": "SC03"}]
        decision = pg.decide_packing(rows, text="单元1: 镜头 1-6\n", model="h3", total_seconds=79,
                                     repairs_used=3)
        self.assertEqual(decision["outcome"], "escalate")
        self.assertEqual(decision["escalate_to"], "storyboard")
        self.assertIsNone(decision["record"])           # 没有划分，也就没有"来源"可记
        self.assertTrue(all(f.owner == "storyboard" for f in decision["failures"]))

    def test_f_decider_dp_route_stays_on_the_old_algorithm(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-5\n", model="minih3-15")
        self.assertEqual(decision["outcome"], "route_dp")
        self.assertIsNone(decision["record"])
        self.assertEqual(decision["budget"], 0)

    def test_g_structure_error_goes_to_repair_not_dp(self):
        decision = pg.decide_packing(ROWS, text="单元1: 镜头 1-2\n承接: ②\n单元2: 镜头 4-5\n",
                                     model="h3", total_seconds=35)
        self.assertEqual(decision["outcome"], "repair")
        self.assertEqual(codes(decision["failures"]), ["EXT-PACK-05"])

    def test_h_dp_fallback_window_follows_the_pack(self):
        groups = pg.dp_fallback_groups(ROWS, model="happywan-45")
        self.assertEqual([sum(g) for g in groups], [35.0])      # 45 的窗：一装就下
        narrow = pg.dp_fallback_groups(ROWS, model="2.0")
        self.assertEqual([sum(g) for g in narrow], [13.0, 14.0, 8.0])
        self.assertTrue(all(sum(g) <= 15 for g in narrow), "收窄档 15s 必须进兜底分组")

    def test_i_packing_record_shape(self):
        record = pg.packing_record("dp_fallback", 2, "红在 G1")
        self.assertEqual(sorted(record)[:3], ["reason", "repairs_used", "source"])
        self.assertEqual(record["source"], "dp_fallback")
        self.assertEqual(pg.packing_record("dp_fallback")["reason"], "DP 兜底：模型划分未过四道门（未记录原因）")


class FeedFormatNoSilentSplitTest(unittest.TestCase):
    """S2：``_expand_overlong_unit`` 只报不切；单元窗按锁值取路线数。"""

    RAW = "\n".join((
        "## 【封装单元 1/1】",
        "subject_definitions:",
        "A woman.",
        "detailed_description:",
        "[Shot 1] 全景，她坐着。",
        "[Shot 2] At 00:18.000, 她抬头。",
        "overall_soundscape:",
        "Room tone.",
        "non_diegetic_music:",
        "none.",
    ))

    def _module(self):
        from end.stages import feed_format
        return feed_format

    def test_a_over_cap_reports_instead_of_recutting(self):
        feed_format = self._module()
        report = []
        out = feed_format.normalize_h3_shot_cuts(self.RAW, locks={"model": "2.0"}, report=report)
        self.assertEqual(len(report), 1)
        self.assertIsInstance(report[0], Failure)
        self.assertEqual(report[0].code, "EXT-PACK-01")
        self.assertIn("18", report[0].message)
        self.assertIn("[Shot 2] At 00:18.000", out)          # 时间码没被重写
        self.assertEqual(out.count("## 【封装单元"), 1)        # 单元没被拆成两段

    def test_b_the_same_feed_is_legal_on_the_wider_route(self):
        feed_format = self._module()
        report = []
        feed_format.normalize_h3_shot_cuts(self.RAW, locks={"model": "h3"}, report=report)
        self.assertEqual(report, [])                          # 30 秒的窗：18 秒切点合法

    def test_c_dp_entry_keeps_its_public_signature(self):
        import inspect

        from end.stages import feed_format
        params = list(inspect.signature(feed_format.group_shot_durations).parameters)
        self.assertEqual(params, ["durations", "limit", "locks", "minimum", "target_min",
                                  "target_max", "merge_limit"])
        self.assertNotIn("target_min", inspect.signature(feed_format._pack_shot_durations).parameters)

    def test_d_grouping_results_are_unchanged_for_registered_locks(self):
        from end.stages.feed_format import group_shot_durations
        self.assertEqual(group_shot_durations([25], locks={"model": "h3"}), [[25]])
        self.assertEqual(group_shot_durations([30, 10], locks={"model": "h3"}), [[30], [10]])


class StoryboardSplitIsVisibleTest(unittest.TestCase):
    """S3：预切行为保留（分镜层职权），但命中必须出结构化失败 + 日志。"""

    SCRIPT = (
        "## EP001-SC01｜外·场地·日（0s - 40s）\n\n"
        "出场：大侠\n"
        "情节：一场四十秒的戏。\n"
        "对白：大侠：到此为止。\n"
    )

    def _skeleton(self):
        from Agents.workers.storyboard_skeleton import storyboard_skeleton
        return storyboard_skeleton({
            "source": self.SCRIPT,
            "locks": {"duration_seconds": 40, "model": "h3", "aspect": "16:9"},
        })

    def test_a_split_still_happens_but_leaves_a_trace(self):
        skeleton = self._skeleton()
        self.assertEqual([shot["duration"] for shot in skeleton["shots"]], [30, 10])
        failures = skeleton["packing_failures"]
        self.assertEqual(codes(failures), ["EXT-PACK-01"])
        self.assertEqual(failures[0].owner, "storyboard")       # L4 的路由键
        self.assertIn("应急档", failures[0].fix_hint)

    def test_b_scene_within_the_route_is_silent_because_it_is_clean(self):
        skeleton = self._skeleton()
        self.assertTrue(skeleton["packing_failures"])
        from Agents.workers.storyboard_skeleton import storyboard_skeleton
        clean = storyboard_skeleton({
            "source": "## EP001-SC01｜外·场地·日（0s - 25s）\n\n出场：大侠\n情节：短。\n",
            "locks": {"duration_seconds": 25, "model": "h3", "aspect": "16:9"},
        })
        self.assertEqual(clean["packing_failures"], [])

    def test_c_warning_is_emitted(self):
        import logging

        from Agents.workers.storyboard_skeleton import storyboard_skeleton
        with self.assertLogs("Agents.workers.storyboard_skeleton", level="WARNING") as box:
            storyboard_skeleton({
                "source": self.SCRIPT,
                "locks": {"duration_seconds": 40, "model": "h3", "aspect": "16:9"},
            })
        self.assertIn("EXT-PACK-01", "\n".join(box.output))


class RunStateTraceTest(unittest.TestCase):
    """留痕第①处：``run_state.packing``；第③处（本轮）：兜底必发 WARNING。"""

    def _dir(self):
        return Path(tempfile.mkdtemp(prefix="ws3-packing-"))

    def test_a_empty_state_carries_the_key(self):
        from end.render_loop import empty_state
        self.assertEqual(empty_state()["packing"], {})

    def test_b_dp_fallback_persists_and_warns(self):
        from end.render_loop import load_run_state, record_packing
        folder = self._dir()
        with self.assertLogs("end.render_loop", level="WARNING") as box:
            record = record_packing(folder, pg.packing_record("dp_fallback", 3, "红在 G1 第 2 刀"))
        self.assertEqual(record["source"], "dp_fallback")
        self.assertEqual(record["repairs_used"], 3)
        self.assertIn("DP 应急兜底", "\n".join(box.output))
        self.assertEqual(load_run_state(folder)["packing"]["source"], "dp_fallback")
        stored = json.loads((folder / "run_state.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["packing"]["source"], "dp_fallback")

    def test_c_model_source_persistssilently(self):
        import logging

        from end.render_loop import load_run_state, record_packing
        folder = self._dir()
        logger = logging.getLogger("end.render_loop")
        handler = logging.Handler()
        emitted = []
        handler.emit = lambda record: emitted.append(record.getMessage())
        logger.addHandler(handler)
        try:
            record_packing(folder, pg.packing_record("model", 1, ""))
        finally:
            logger.removeHandler(handler)
        self.assertEqual([line for line in emitted if "DP 应急兜底" in line], [])
        self.assertEqual(load_run_state(folder)["packing"]["source"], "model")

    def test_d_dp_route_is_not_recorded(self):
        """``decider:"dp"`` 的老算法不是降级，不落 packing。"""
        from end.render_loop import load_run_state, record_packing
        folder = self._dir()
        self.assertIsNone(record_packing(folder, {"source": "dp_route", "repairs_used": 0}))
        self.assertEqual(load_run_state(folder)["packing"], {})


class GateCodesTest(unittest.TestCase):
    def test_codes_and_owners_are_the_contract_ws4_reads(self):
        self.assertEqual(pg.GATE_CODES, {
            "G1": "EXT-PACK-01", "G2": "EXT-PACK-02", "G3": "EXT-PACK-03", "G4": "EXT-PACK-04",
            "structure": "EXT-PACK-05", "facts": "EXT-PACK-06",
        })
        self.assertEqual(pg.OUTCOMES, ("model", "repair", "dp_fallback", "escalate",
                                       "route_dp", "unavailable"))
        self.assertEqual(len(pg.SEAM_OPTIONS), 4)
        self.assertEqual(pg.SEAM_BY_CODE["1"], pg.SEAM_OPTIONS[0])

    def test_repair_brief_is_the_existing_extensibility_loop(self):
        failures = pg.gate_unit_sums([[1, 5]], ROWS, WAN30)
        brief = pg._route_after_repair(
            {"repairs_used": 0, "budget": 3, "record": None, "outcome": "", "failures": [],
             "brief": "", "reason": "", "pack_id": "", "escalate_to": ""},
            ROWS, [[1, 5]], [], failures, WAN30, CAPS, "h3", {"model": "h3"}, 35)
        self.assertIn("负责：feed", brief["brief"])
        self.assertEqual(brief["outcome"], "repair")


if __name__ == "__main__":
    unittest.main()
