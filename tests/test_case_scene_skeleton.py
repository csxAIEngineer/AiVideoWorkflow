"""案例 5685c555d477 §13.1（用户裁决 option a）：首写预切场次-时长骨架。

根因：剧本机检把场次当总时长的精确划分（逐场 sum=锁，隐含连续不重叠；每场须有
「出场：」；出声说话人⊆出场），但旧首写提示词只给格式示例＋总时长，没给场次数/
每场时长预算/划分契约——模型即兴分场必然违约（962 重叠时段 sum75≠60、2f666 多EP
混乱＋漏出场、93874 出场-正文不一致），而返修「只改点名项/结构只读」修不动结构。

修复（option a）：首写且无已确认场次、有时长锁时，script_skeleton 注入确定性预切
场次（_planned_scenes：N=max(1,round(时长/15))，秒数复用 storyboard_skeleton
._distribute，连续不重叠、起 0 止锁、整数秒、sum=锁），format_script_skeleton
渲染「场号+时段锁定、地点/日夜/出场/动作/台词填写槽」契约，模型只填内容。

硬边界（本文件逐条钉住）：
- 机检 :940-966 的 sum/出场/cast 判据零改动、不弱化：重叠/缺出场/说话人缺席照常 FAIL。
- planned 场次**不进机检当锁**：stage_gates/script_opinion 用 draft:"" 建骨架检现成稿，
  不得凭空报「锁定场次缺失」（预切只是首写提示词脚手架）。
- 有 prior 的分支、返修路径、无时长锁的 scenes-空分支文案一律不变。
- 预切渲染不走「坏标题必须改写」分支、不用折叠可抽取的形状（skeleton_fold 维持惰性），
  restore 不回写/不插入占位标题。

运行：.venv-test/bin/python -m pytest tests/test_case_scene_skeleton.py -o addopts="-p no:cacheprovider" -q
"""

import os
import sys
import unittest
from pathlib import Path

REPO = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from Agents.checks import check_script_draft  # noqa: E402
from Agents.workers.script_skeleton import (  # noqa: E402
    _CONFORMING_HEADING,
    _locked_heading,
    _planned_scenes,
    _scene_duration,
    _scene_id,
    format_script_skeleton,
    parse_script_scenes,
    restore_script_locks,
    script_skeleton,
    script_skeleton_failures,
    struct_note,
)
from Agents.workers.storyboard_skeleton import _distribute  # noqa: E402

LOCKS_60 = {"duration_seconds": 60, "aspect": "16:9"}
LOCKS_120 = {"duration_seconds": 120, "aspect": "16:9"}

# 旧「首写无场次」分支的三行文案＋结尾行（无时长锁时必须逐字不变）。
OLD_EMPTY_LINES = (
    "场次标题必须用锁定格式：## EP001-SC01｜内·地点·日（0s - 15s）。用 EP/SC 场号、中文内外与地点时分、秒为单位的时段。不要写 Segment 1，不要写 (00:00 - 00:15) 这种时钟时段。",
    "还没有已确认的场次结构。不要虚构一场列表再把它当成锁定项。",
    "每个场次必须有填写槽「出场：角色、道具」，列出该场可见的角色和关键道具。不要由程序代写姓名。",
)
OLD_TAIL = (
    "填写槽：情节、对白、情绪、出场。写在已确认的场次里；若还没有场次，可在正文里写出结构，"
    "但场次标题必须用上面的锁定格式，且不得改写上面的用户锁。不要虚构出场姓名。"
)

# 按预切骨架填好的 60s 稿（4 场×15s）：地点/日夜/出场/动作/台词都填了真实值。
FILLED_60 = """# 第001集｜皮肤卫士

- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜内·卧室·日（0s - 15s）

出场：女主
▲ 女主坐在床边抓挠手臂。
女主：好痒……根本停不下来！

## EP001-SC02｜内·卧室·日（15s - 30s）

出场：女主、芙美松卫士
▲ 芙美松卫士递上凝胶。
芙美松卫士：别慌，我来平复局面。

## EP001-SC03｜内·卧室·日（30s - 45s）

出场：女主
▲ 女主涂抹后舒展眉头。
女主：真的不痒了……感觉好平静。

## EP001-SC04｜内·产品展示区·无背景（45s - 60s）

出场：精芙美松凝胶
▲ 产品居中定格。
旁白（VO）：精芙美松凝胶，温和平复，安心之选。
"""

# 962 同形的违约稿：SC03/SC04 时段重叠（均 45-60s），逐场 sum=15+30+15+15=75≠60。
OVERLAP_75 = FILLED_60.replace(
    "## EP001-SC02｜内·卧室·日（15s - 30s）",
    "## EP001-SC02｜内·卧室·日（15s - 45s）",
).replace(
    "## EP001-SC03｜内·卧室·日（30s - 45s）",
    "## EP001-SC03｜内·卧室·日（45s - 60s）",
)

# 2f666 同形的违约稿：部分场漏写「出场：」（有角色对白 → 非 characterless）。
MISSING_CAST = FILLED_60.replace("出场：女主\n▲ 女主涂抹后舒展眉头。", "▲ 女主涂抹后舒展眉头。")

# 93874 同形的违约稿：出声说话人不在出场名单。
SPEAKER_OUTSIDE_CAST = FILLED_60.replace("出场：女主、芙美松卫士", "出场：女主")

# 无角色片（2f666 题材）：按预切骨架填景物动作，无出场名单、无角色对白 → characterless 豁免。
CHARACTERLESS_60 = """# 第001集｜丝路新通

- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜外·沙漠·日（0s - 15s）

▲ 驼队剪影掠过沙丘。

## EP001-SC02｜外·绿洲·日（15s - 30s）

▲ 泉水映出胡杨。

## EP001-SC03｜外·集市·日（30s - 45s）

▲ 丝绸与瓷器在摊位上闪光。

## EP001-SC04｜外·城门·夜（45s - 60s）

▲ 灯笼次第亮起，商队入城。
"""

# 已确认稿（prior 分支基线）：3 场、合计 60，但场次数/时段与预切（4×15）不同。
CONFIRMED_2_SCENES = """# 第001集｜皮肤卫士

- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜内·卧室·日（0s - 30s）

出场：女主
女主：好痒……根本停不下来！

## EP001-SC02｜内·卧室·日（30s - 60s）

出场：女主
女主：真的不痒了……感觉好平静。
"""


class PlannedScenesInvariantTest(unittest.TestCase):
    """_planned_scenes：连续、不重叠、起 0 止锁、整数秒、sum=锁、N 合理。"""

    DURATIONS = (60, 120, 45, 2, 1, 30, 23, 80, 7, 90, 300, 15, 16, 44, 46)

    def test_partition_invariants_for_many_locks(self):
        for total in self.DURATIONS:
            scenes = _planned_scenes({"duration_seconds": total})
            self.assertTrue(scenes, total)
            # N 的选择：目标每场约 15s，N=max(1,round(total/15))，且不超过 total
            # （_distribute 在 total<count 时会退化成全 1、sum>total，必须避开）。
            expected_n = max(1, min(int(round(total / 15.0)), total))
            self.assertEqual(len(scenes), expected_n, total)
            self.assertEqual([s["id"] for s in scenes],
                             ["EP001-SC%02d" % i for i in range(1, expected_n + 1)], total)
            self.assertEqual(scenes[0]["start"], 0, total)
            self.assertEqual(scenes[-1]["end"], total, total)
            self.assertEqual(sum(s["duration"] for s in scenes), total, total)
            cursor = 0
            for scene in scenes:
                self.assertIsInstance(scene["duration"], int, (total, scene))
                self.assertIsInstance(scene["start"], int, (total, scene))
                self.assertIsInstance(scene["end"], int, (total, scene))
                self.assertGreater(scene["duration"], 0, (total, scene))
                self.assertEqual(scene["start"], cursor, (total, scene))  # 连续、不重叠
                self.assertEqual(scene["end"] - scene["start"], scene["duration"], (total, scene))
                self.assertTrue(scene["planned"], (total, scene))
                self.assertEqual(scene["cast"], "", (total, scene))
                self.assertEqual(scene["body"], "", (total, scene))
                # heading 可被同一套解析器读回场号与时长。
                self.assertEqual(_scene_id(scene["heading"]), scene["id"], (total, scene))
                self.assertEqual(_scene_duration(scene["heading"]), scene["duration"], (total, scene))
                cursor = scene["end"]

    def test_seconds_allocation_reuses_storyboard_distribute(self):
        """秒数分配必须复用 _distribute，不自造第二份逻辑（逐值相等钉住）。"""
        for total in self.DURATIONS:
            scenes = _planned_scenes({"duration_seconds": total})
            self.assertEqual([s["duration"] for s in scenes],
                             _distribute(total, len(scenes)), total)

    def test_named_locks_give_expected_scene_counts(self):
        self.assertEqual(len(_planned_scenes({"duration_seconds": 60})), 4)
        self.assertEqual(len(_planned_scenes({"duration_seconds": 120})), 8)
        self.assertEqual(len(_planned_scenes({"duration_seconds": 45})), 3)
        self.assertEqual(len(_planned_scenes({"duration_seconds": 2})), 1)
        self.assertEqual(len(_planned_scenes({"duration_seconds": 1})), 1)
        self.assertEqual([(s["start"], s["end"]) for s in _planned_scenes({"duration_seconds": 23})],
                         [(0, 12), (12, 23)])

    def test_no_plan_without_positive_integer_lock(self):
        for locks in ({}, {"duration_seconds": None}, {"duration_seconds": ""},
                      {"duration_seconds": 0}, {"duration_seconds": -5},
                      {"duration_seconds": 2.5}, {"duration_seconds": "2:55"},
                      {"duration_seconds": True}, None):
            self.assertEqual(_planned_scenes(locks), [], locks)
        # 整数值的 float / 数字字符串与 int 同口径（锁值经 JSON 往返的防御）。
        self.assertEqual(_planned_scenes({"duration_seconds": 60.0}),
                         _planned_scenes({"duration_seconds": 60}))
        self.assertEqual(_planned_scenes({"duration_seconds": "60"}),
                         _planned_scenes({"duration_seconds": 60}))

    def test_planned_heading_is_not_a_verbatim_heading_lock(self):
        """heading 只含场号+时段（无｜地点）→ _locked_heading 判非锁：
        restore 不会把占位标题回写进稿，也不会插缺失的占位场。"""
        for scene in _planned_scenes(LOCKS_60):
            self.assertEqual(_locked_heading(scene), "")
            self.assertIsNone(_CONFORMING_HEADING.match("## %s" % scene["heading"]))


class ScriptSkeletonInjectionTest(unittest.TestCase):
    def test_first_write_with_lock_injects_planned_scenes(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": "", "source": "女主手臂很痒。"})
        self.assertEqual(skeleton["scenes"], _planned_scenes(LOCKS_60))
        self.assertTrue(all(s["planned"] for s in skeleton["scenes"]))
        self.assertEqual(skeleton["locks"], LOCKS_60)

    def test_first_write_without_lock_keeps_empty_scenes(self):
        skeleton = script_skeleton({"locks": {"aspect": "16:9"}, "draft": ""})
        self.assertEqual(skeleton["scenes"], [])

    def test_prior_draft_keeps_parse_behavior_no_injection(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": CONFIRMED_2_SCENES})
        self.assertEqual(skeleton["scenes"], parse_script_scenes(CONFIRMED_2_SCENES))
        self.assertFalse(any(s.get("planned") for s in skeleton["scenes"]))
        # prior_draft 键同口径。
        alt = script_skeleton({"locks": LOCKS_60, "prior_draft": CONFIRMED_2_SCENES})
        self.assertEqual(alt["scenes"], skeleton["scenes"])

    def test_prior_with_bad_headings_still_not_replaced_by_plan(self):
        bad = CONFIRMED_2_SCENES.replace("｜内·卧室·日（0s - 30s）", "（0s-30s）", 1)
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": bad})
        self.assertEqual(skeleton["scenes"], parse_script_scenes(bad))
        self.assertFalse(any(s.get("planned") for s in skeleton["scenes"]))


class FormatPlannedSkeletonTest(unittest.TestCase):
    def test_first_write_with_lock_renders_locked_scene_contract(self):
        text = format_script_skeleton(script_skeleton({"locks": LOCKS_60, "draft": ""}))
        # 划分契约：场次数、连续不重叠、起 0 止锁、sum=总时长。
        self.assertIn("首写预切场次骨架", text)
        self.assertIn("共 4 场", text)
        self.assertIn("场号与每场起止秒已锁定", text)
        self.assertIn("时段连续、不重叠，起于 0s、止于 60s", text)
        self.assertIn("逐场时长相加恰=总时长 60 秒", text)
        self.assertIn("不要增删场次、不要改场号、不要改每场起止秒、不要让时段重叠", text)
        # 每场一行：场号+时段锁定，地点/日夜/出场/动作/台词为填写槽。
        for scene in _planned_scenes(LOCKS_60):
            self.assertIn(
                "%s（%ds - %ds）：标题写成 ## %s｜【内/外】·【地点】·【日/夜】（%ds - %ds）；"
                "出场：【填写】；正文填情节/动作与对白。"
                % (scene["id"], scene["start"], scene["end"],
                   scene["id"], scene["start"], scene["end"]),
                text)
        # 对齐机检②③：每场出场槽＋说话人⊆出场。
        self.assertIn("出场：角色、道具", text)
        self.assertIn("出声说话人必须在该场「出场：」名单里", text)
        # 锁定格式示例与旧契约标记保留（hint contracts 的 promises/forbids）。
        self.assertIn("## EP001-SC01｜内·地点·日（0s - 15s）", text)
        self.assertIn("不要写 Segment 1", text)
        self.assertIn("不要由程序代写姓名", text)
        self.assertIn("不要虚构出场姓名", text)
        # 与「锁定槽只读」协调，不自相矛盾。
        self.assertIn("锁定槽只读，不要改写：场号、时段、用户锁", text)
        self.assertNotIn("已确认结构", text)
        self.assertNotIn("若还没有场次，可在正文里写出结构", text)
        self.assertNotIn("还没有已确认的场次结构", text)
        # lead 护栏：planned 不走「坏标题必须改写」分支。
        self.assertNotIn("这一行标题不是锁定格式", text)
        self.assertNotIn("必须改写成", text)
        # 不虚构故事内容。
        self.assertNotIn("卧室", text)
        self.assertNotIn("女主", text)

    def test_planned_render_is_invisible_to_fold_and_scene_parse(self):
        """渲染不用「- 列表行」/独立 # 标题行 → skeleton_fold 与 parse 都抽不到
        「已确认场次」，折叠路径维持首写原样（不折叠）。"""
        from Agents.workers.skeleton_fold import _locked_script_scenes, fold_stage_draft

        text = format_script_skeleton(script_skeleton({"locks": LOCKS_60, "draft": ""}))
        self.assertEqual(_locked_script_scenes(text), [])
        self.assertEqual(parse_script_scenes(text), [])
        brief = "任务：剧本\n\n" + text
        self.assertEqual(fold_stage_draft("script", brief, [{"skill": "x/SKILL.md", "text": FILLED_60}]), "")

    def test_small_and_uneven_locks_render_their_actual_ranges(self):
        text2 = format_script_skeleton(script_skeleton({"locks": {"duration_seconds": 2}, "draft": ""}))
        self.assertIn("共 1 场", text2)
        self.assertIn("EP001-SC01（0s - 2s）", text2)
        self.assertIn("止于 2s", text2)
        text23 = format_script_skeleton(script_skeleton({"locks": {"duration_seconds": 23}, "draft": ""}))
        self.assertIn("EP001-SC01（0s - 12s）", text23)
        self.assertIn("EP001-SC02（12s - 23s）", text23)
        text120 = format_script_skeleton(script_skeleton({"locks": LOCKS_120, "draft": ""}))
        self.assertIn("共 8 场", text120)
        self.assertIn("EP001-SC08（105s - 120s）", text120)

    def test_no_lock_keeps_old_empty_branch_verbatim(self):
        text = format_script_skeleton(script_skeleton({"locks": {}, "draft": ""}))
        for line in OLD_EMPTY_LINES:
            self.assertIn(line, text)
        self.assertIn(OLD_TAIL, text)
        self.assertNotIn("预切", text)

    def test_prior_branch_unchanged(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": CONFIRMED_2_SCENES})
        text = format_script_skeleton(skeleton)
        self.assertIn(struct_note(), text)
        self.assertIn("- EP001-SC01｜内·卧室·日（0s - 30s）", text)
        self.assertIn("- EP001-SC02｜内·卧室·日（30s - 60s）", text)
        self.assertIn(OLD_TAIL, text)
        self.assertNotIn("预切", text)


class MachineCheckCompatibilityTest(unittest.TestCase):
    """planned 不进机检当锁；:940-966 的 sum/出场/cast 判据零弱化。"""

    def test_empty_draft_gate_does_not_invent_missing_scene_locks(self):
        # stage_gates.py:344 / script_opinion.py:472 的形状：draft:"" 建骨架检现成稿。
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        self.assertTrue(any(s.get("planned") for s in skeleton["scenes"]))
        # 2 场×30s 的合法稿：预切是 4×15，但不得报「锁定场次缺失」。
        self.assertEqual(script_skeleton_failures(CONFIRMED_2_SCENES, skeleton), [])
        # checks.py:58 同形（state 无 draft）。
        self.assertTrue(check_script_draft(CONFIRMED_2_SCENES, {"locks": LOCKS_60, "draft": ""})["ok"])

    def test_filled_plan_passes_both_skeleton_shapes(self):
        planned = script_skeleton({"locks": LOCKS_60, "draft": ""})
        self.assertEqual(script_skeleton_failures(FILLED_60, planned), [])
        # worker 机检时 state 已含 draft → 骨架从稿解析（生产路径）。
        from_draft = script_skeleton({"locks": LOCKS_60, "draft": FILLED_60})
        self.assertEqual(script_skeleton_failures(FILLED_60, from_draft), [])
        self.assertTrue(check_script_draft(FILLED_60, {"locks": LOCKS_60, "draft": FILLED_60})["ok"])

    def test_sum_gate_still_fails_overlap_and_short(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        errors = script_skeleton_failures(OVERLAP_75, skeleton)
        self.assertIn("场次时段合计是 75 秒，锁定为 60 秒", errors)
        short = FILLED_60.replace("（45s - 60s）", "（45s - 55s）")
        self.assertTrue(any("合计" in e for e in script_skeleton_failures(short, skeleton)))

    def test_cast_gate_still_fails_missing_cast(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        errors = script_skeleton_failures(MISSING_CAST, skeleton)
        self.assertTrue(any("场次缺出场" in e and "EP001-SC03" in e for e in errors), errors)

    def test_speaker_cast_gate_still_fails_outside_speaker(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        errors = script_skeleton_failures(SPEAKER_OUTSIDE_CAST, skeleton)
        self.assertTrue(any("芙美松卫士" in e and "出场" in e for e in errors), errors)

    def test_characterless_exemption_unchanged(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        self.assertEqual(script_skeleton_failures(CHARACTERLESS_60, skeleton), [])

    def test_confirmed_scene_locks_still_enforced(self):
        """护栏只豁免 planned；已确认场次的缺失/被改写核对不弱化。"""
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": FILLED_60})
        missing = FILLED_60.split("## EP001-SC04")[0]
        errors = script_skeleton_failures(missing, skeleton)
        self.assertIn("锁定场次缺失：EP001-SC04", errors)
        tampered = FILLED_60.replace("（0s - 15s）", "（0s - 10s）")
        self.assertTrue(any("锁定场次被改写" in e for e in script_skeleton_failures(tampered, skeleton)))

    def test_legacy_segment_script_errors_unchanged(self):
        fixture = REPO / "tests" / "fixtures" / "official_012e6420539c_script.md"
        legacy = fixture.read_text(encoding="utf-8")
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        errors = script_skeleton_failures(legacy, skeleton)
        self.assertTrue(any("场次标题不是锁定格式" in e for e in errors))
        self.assertFalse(any("锁定场次缺失" in e for e in errors), errors)


class RestoreAndRepairCompatibilityTest(unittest.TestCase):
    def test_restore_does_not_write_or_insert_placeholder_headings(self):
        skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
        restored = restore_script_locks(CONFIRMED_2_SCENES, skeleton)
        self.assertNotIn("【地点】", restored)
        self.assertNotIn("【内/外】", restored)
        self.assertIn("## EP001-SC01｜内·卧室·日（0s - 30s）", restored)
        # 缺失的预切场不会被当「锁定场次」插进稿里。
        self.assertNotIn("EP001-SC03", restored)
        self.assertNotIn("EP001-SC04", restored)
        # 填好的稿：标题原样保留，不被占位标题覆盖。
        kept = restore_script_locks(FILLED_60, skeleton)
        self.assertIn("## EP001-SC01｜内·卧室·日（0s - 15s）", kept)
        self.assertNotIn("【地点】", kept)

    def test_repair_prompt_has_no_planned_injection(self):
        from Agents.workers.script import generator_messages

        repair = {
            "attempt": 1,
            "locks": LOCKS_60,
            "draft": FILLED_60,
            "source": "女主手臂很痒。",
            "opening": "任务：剧本",
            "critic_report": {"verdict": "revise", "issues": []},
            "machine_report": {"errors": ["对白缺结尾"], "warnings": []},
        }
        user = generator_messages(repair)[-1]["content"]
        self.assertIn(struct_note(), user)
        self.assertNotIn("预切", user)
        # 首写简报则带预切骨架。
        first = dict(repair, attempt=0, draft="")
        self.assertIn("首写预切场次骨架", generator_messages(first)[-1]["content"])


class CaseShapedClosedLoopTest(unittest.TestCase):
    """§13 三案例同形：照预切骨架填 → 过全部门；旧违约形态 → 仍被拦（不弱化）。"""

    def test_962_shape_filled_plan_passes_full_gate(self):
        state = {"locks": LOCKS_60, "draft": ""}
        self.assertTrue(check_script_draft(FILLED_60, state)["ok"])
        self.assertFalse(check_script_draft(OVERLAP_75, state)["ok"])

    def test_2f666_shape_characterless_plan_passes_and_missing_cast_fails(self):
        state = {"locks": LOCKS_60, "draft": ""}
        self.assertTrue(check_script_draft(CHARACTERLESS_60, state)["ok"])
        report = check_script_draft(MISSING_CAST, state)
        self.assertFalse(report["ok"])
        self.assertTrue(any("出场" in e for e in report["errors"]))

    def test_93874_shape_120s_plan_passes_and_speaker_violation_fails(self):
        planned = _planned_scenes(LOCKS_120)
        blocks = ["# 第001集｜红白喜事", "", "- DURATION_TARGET：120 秒", "- ASPECT_RATIO：16:9", ""]
        for scene in planned:
            blocks.append("## %s｜内·礼堂·日（%ds - %ds）" % (scene["id"], scene["start"], scene["end"]))
            blocks.append("")
            blocks.append("出场：管家")
            blocks.append("▲ 管家安排席位。")
            blocks.append("管家：按礼单办。")
            blocks.append("")
        draft = "\n".join(blocks)
        state = {"locks": LOCKS_120, "draft": ""}
        self.assertTrue(check_script_draft(draft, state)["ok"])
        bad = draft.replace("出场：管家", "出场：律师", 1)  # 管家出声却不在出场
        report = check_script_draft(bad, state)
        self.assertFalse(report["ok"])
        self.assertTrue(any("管家" in e and "出场" in e for e in report["errors"]))


if __name__ == "__main__":
    unittest.main()
