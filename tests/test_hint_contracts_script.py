"""提示词契约闭环（剧本/分镜层）：每条改模型行为的提示词，failing 必须被拒、
fixed 必须通过该层**全部**门（不是只过原来抱怨的那一道）。

机制与三条性质（存在/正确/安全）见 docs/hint-contracts.md；契约元数据登记在
提示词发出点（Agents/workers/script_skeleton.py、storyboard_contract.py 末尾）。

gate 的归一化（如实记）：
- 剧本层 = check_script_draft（无图声称 / 虚构上传 / 骨架失败，含说话人体检）
  + check_hook（钩子门）+ 幽灵候选代理（cast_speaker_facts.unmentioned_cast
  相对 failing 基线**不得新增**）。语义审查是模型调用，离线用它的机检事实底座
  做代理；道具名本来就可能未被正文点到（审查口径：道具不算幽灵），所以用
  「不得新增」而不是「必须为空」。
- 分镜层 = check_storyboard_draft（project_shots / 镜号一致性 / hold /
  结构说话人 / 分镜骨架）。骨架门依赖 state 里的剧本与时长锁；实测项目
  3ff5a307a2c2 的旧格式剧本抽不出场次骨架（与本提示词无关的既有失败），
  故该路 state 不带剧本/时长锁，让其余全部门真跑。

failing 样例优先用实测项目原文：
- 707bdc4cf185：尾部 4 个 Segment N 垃圾标题 + SC01/SC02 之间丢 1 秒（真问题）；
- 073527ea50a0：无「对白：」栏的剧本（L2 覆盖不到的 5/6 形态）；
- 段尾接续策略 字段行逐字取自 707bdc4cf185（未登记的新字段名）；
- 3ff5a307a2c2 / abc123abc123：资产栏为空的真实分镜稿。
"""

import json
import os
import sys
import unittest
from pathlib import Path

REPO = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from hint_contracts import HINTS, all_contracts, assert_hint_loop  # noqa: E402
from Agents.checks import check_script_draft, check_storyboard_draft  # noqa: E402
from Agents.workers.script_skeleton import (  # noqa: E402
    cast_speaker_facts,
    format_script_skeleton,
    parse_script_scenes,
    scene_speaker_cast_issues,
    script_skeleton,
    script_skeleton_failures,
)
from end.hook import check_hook  # noqa: E402
import storyboard_contract as sc  # noqa: E402

PROJECTS = REPO / "data" / "web_projects"


def _read(path):
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _locks_of(pid):
    raw = _read(PROJECTS / pid / "locks.json")
    return json.loads(raw) if raw else {}


SCRIPT_707 = _read(PROJECTS / "707bdc4cf185" / "_内部_" / "剧本.md")
LOCKS_707 = _locks_of("707bdc4cf185")
SCRIPT_0735 = _read(PROJECTS / "073527ea50a0" / "_内部_" / "剧本.md")
LOCKS_0735 = _locks_of("073527ea50a0")
BOARD_3FF5 = _read(PROJECTS / "3ff5a307a2c2" / "_内部_" / "分镜.md")
SPEC_3FF5 = _read(PROJECTS / "3ff5a307a2c2" / "spec.json")
BOARD_ABC = _read(PROJECTS / "abc123abc123" / "_内部_" / "分镜.md")

# 逐字取自 707bdc4cf185 SC01 末行：未登记的新字段名（extensibility 注册表里没有）。
FIELD_LINE = "段尾接续策略：技巧型转场（光影冷暖切换与人物年龄叠化），末帧定格在暮年身影初现的模糊状态。"
# 073527ea50a0 SC01 的末行音效（插入锚点）。
ANCHER_0735 = "【音效】风声骤然清晰，伴随花瓣落地细微声响，音乐短暂留白。"

FIXTURE_OFFICIAL = (REPO / "tests" / "fixtures" / "official_012e6420539c_script.md").read_text(
    encoding="utf-8")

# 真实已确认稿（tests/test_script_skeleton.py CONFIRMED 同形）。
CONFIRMED = """# 第001集｜皮肤卫士

- DURATION_TARGET：60 秒
- ASPECT_RATIO：16:9

## EP001-SC01｜内·卧室·日（0s - 15s）

出场：女主
女主：好痒……根本停不下来！

## EP001-SC02｜内·卧室·日（15s - 35s）

出场：女主、芙美松卫士
芙美松卫士：别慌，我来平复局面。

## EP001-SC03｜内·卧室·日（35s - 50s）

出场：女主
女主：真的不痒了……感觉好平静。

## EP001-SC04｜内·产品展示区·无背景（50s - 60s）

出场：精芙美松凝胶
旁白（VO）：精芙美松凝胶，温和平复，安心之选。
"""
LOCKS_60 = {"duration_seconds": 60, "aspect": "16:9"}

# 真实卡死稿形态（tests/test_p35_offscreen.py ①②③，取自 e2dd8f5027f8 卡死稿）。
HEAD45 = """# 第001集｜水果雨·极限消除

- DURATION_TARGET：45 秒
- ASPECT_RATIO：9:16

## EP001-SC01｜内·卡通游戏世界底部视角·日（0s - 45s）
"""
OFFSCREEN_UNLISTED = HEAD45 + """
出场：巨型水果群、木箱障碍、第一人称操作手
情绪：紧张压迫 -> 极致爽快

▲ 第一人称操作手从画面底部探入，指尖带起流光轨迹。

主角（O.S.）：稳住！左边缺口，补上！

主角（O.S.）：太爽了！全部清空！
"""
OFFSCREEN_LISTED = HEAD45 + """
出场：主角（画外音）、巨型水果群、木箱障碍
情绪：紧张压迫 -> 极致爽快

▲ 第一人称操作手从画面底部探入。

主角（O.S.）：稳住！左边缺口，补上！
"""
ONSCREEN_ABSENT = HEAD45 + """
出场：巨型水果群、木箱障碍
情绪：紧张压迫

▲ 女主站在药膏管旁。

女主：好痒……根本停不下来！
"""


# ── gate 归一化 ──────────────────────────────────────────────────────────────

def script_gate(failing, locks=None, strict_offscreen=False):
    """剧本层全部门 → (passed, detail)。幽灵候选相对 failing 基线不得新增。"""
    locks = locks or {}
    state = {"locks": locks, "draft": ""}
    baseline = set()
    for fact in cast_speaker_facts(failing):
        baseline.update(fact["unmentioned_cast"])

    def gate(text):
        errors = list(check_script_draft(text, state)["errors"])
        errors.extend(f.line() for f in check_hook(text, locks))
        if strict_offscreen:
            for scene in parse_script_scenes(text):
                errors.extend(
                    item["text"]
                    for item in scene_speaker_cast_issues(scene, strict_offscreen=True)
                    if item["blocking"]
                )
        ghosts = set()
        for fact in cast_speaker_facts(text):
            ghosts.update(fact["unmentioned_cast"])
        new = sorted(ghosts - baseline)
        if new:
            errors.append("语义审查幽灵候选（新增）：%s" % "、".join(new))
        return (not errors, "\n".join(errors))

    return gate


def board_gate(state):
    """分镜层全部门 → (passed, detail)。"""
    def gate(text):
        rep = check_storyboard_draft(text, state)
        return (rep["ok"], rep["report"] or "\n".join(rep["errors"]))
    return gate


def _delete_segment_tables(text):
    """删掉尾部 Segment 分段表（标题 + 名下残留），真场次一字不动。"""
    lines = text.splitlines()
    keep = []
    for line in lines:
        if line.strip().startswith("## Segment"):
            break
        keep.append(line)
    return "\n".join(keep).rstrip() + "\n"


# ── 契约登记与「承诺/禁止 markers 真的在正文里」──────────────────────────────

class ContractRegistryTest(unittest.TestCase):
    EXPECTED = {
        "script.onscreen_speaker_absent",
        "script.offscreen_unregistered",
        "script.scene_heading_nonconforming",
        "script.first_write_heading_format",
        "script.scene_cast_required",
        "storyboard.asset_empty_with_picture",
    }

    def test_all_six_contracts_registered_with_metadata(self):
        self.assertTrue(self.EXPECTED <= set(HINTS), sorted(set(HINTS)))
        for contract in all_contracts():
            if contract.id not in self.EXPECTED:
                continue
            self.assertTrue(contract.where, contract.id)
            self.assertIn(":", contract.where, contract.id)
            self.assertTrue(contract.promises, contract.id)
            self.assertTrue(contract.note, contract.id)

    def test_onscreen_hint_text_carries_promises_and_forbid(self):
        scene = {"id": "EP001-SC01", "heading": "EP001-SC01",
                 "cast": "林萧", "body": "新字段名：随便写点什么"}
        text = scene_speaker_cast_issues(scene)[0]["text"]
        contract = HINTS["script.onscreen_speaker_absent"]
        for marker in contract.promises + contract.forbids:
            self.assertIn(marker, text, marker)
        self.assertIn("【新字段名】", text, "逃生口必须给出可执行形式")

    def test_offscreen_hint_text_carries_promises(self):
        scene = {"id": "EP001-SC01", "heading": "EP001-SC01",
                 "cast": "巨型水果群", "body": "主角（O.S.）：稳住！"}
        text = scene_speaker_cast_issues(scene, strict_offscreen=True)[0]["text"]
        for marker in HINTS["script.offscreen_unregistered"].promises:
            self.assertIn(marker, text, marker)

    def test_heading_hint_delete_branch_carries_promises_and_forbid(self):
        if SCRIPT_707 is None:
            self.skipTest("实测项目 707bdc4cf185 不在盘上")
        errors = script_skeleton_failures(SCRIPT_707, script_skeleton({"locks": LOCKS_707, "draft": ""}))
        heading_errors = [e for e in errors if e.startswith("场次标题不是锁定格式")]
        self.assertEqual(4, len(heading_errors), errors)
        contract = HINTS["script.scene_heading_nonconforming"]
        for text in heading_errors:
            self.assertIn("删掉这行标题和它名下的残留内容", text)
            self.assertIn(contract.forbids[0], text)

    def test_heading_hint_reformat_branch_keeps_locked_format(self):
        # 旧官方稿只有 Segment 结构（没有真场次）→ 仍指向锁定格式改写。
        # 案例 §10.2 第 4 项：文案与机检层级口径对齐——认形状不认层级（## 或 # 均可，
        # 推荐 ##），不再把 ## 写成硬性要求；契约承诺的格式示例（promises[1]）仍逐字在正文里。
        errors = script_skeleton_failures(FIXTURE_OFFICIAL, script_skeleton({"locks": {}, "draft": ""}))
        heading_errors = [e for e in errors if e.startswith("场次标题不是锁定格式")]
        self.assertTrue(heading_errors, errors)
        contract = HINTS["script.scene_heading_nonconforming"]
        for text in heading_errors:
            self.assertIn("须为合规形状", text)
            self.assertIn("## 或 # 均可", text)
            self.assertIn(contract.promises[1], text)
            self.assertNotIn("须为 ## EP001-SC01", text)
            self.assertNotIn("删掉这行标题", text)

    def test_first_write_and_cast_hint_text_carries_markers(self):
        text = format_script_skeleton(script_skeleton({"locks": {}, "draft": ""}))
        for cid in ("script.first_write_heading_format", "script.scene_cast_required"):
            contract = HINTS[cid]
            for marker in contract.promises + contract.forbids:
                self.assertIn(marker, text, "%s: %s" % (cid, marker))

    def test_asset_hint_text_carries_promises_and_forbid(self):
        board = "## S01\n动作：林萧推门。\n景别机位：中景 / 平视\n时长：4\n资产："
        _shots, report = sc.project_shots(board, ["图1"])
        contract = HINTS["storyboard.asset_empty_with_picture"]
        for marker in contract.promises + contract.forbids:
            self.assertIn(marker, report, marker)


# ── ① 出声说话人缺席：三条出路各一组闭环 ────────────────────────────────────

class OnscreenAbsentLoopTest(unittest.TestCase):
    def setUp(self):
        if SCRIPT_0735 is None:
            self.skipTest("实测项目 073527ea50a0 不在盘上")
        self.failing = SCRIPT_0735.replace(ANCHER_0735, ANCHER_0735 + "\n" + FIELD_LINE)
        self.gate = script_gate(self.failing, LOCKS_0735)

    def test_field_line_bracket_escape_loop(self):
        # 真实形状：无「对白：」栏的实测稿 + 逐字取自另一实测项目的未登记字段行。
        fixed = self.failing.replace("段尾接续策略：", "【段尾接续策略】")
        assert_hint_loop("script.onscreen_speaker_absent",
                         failing=self.failing, fixed=fixed, gate=self.gate,
                         where=HINTS["script.onscreen_speaker_absent"].where)

    def test_real_dialogue_write_into_cast_loop(self):
        failing = ONSCREEN_ABSENT
        fixed = failing.replace("出场：巨型水果群、木箱障碍", "出场：女主、巨型水果群、木箱障碍")
        assert_hint_loop("script.onscreen_speaker_absent",
                         failing=failing, fixed=fixed, gate=script_gate(failing),
                         where=HINTS["script.onscreen_speaker_absent"].where)

    def test_offscreen_marker_loop(self):
        failing = ONSCREEN_ABSENT
        fixed = failing.replace("女主：好痒", "女主（O.S.）：好痒")
        assert_hint_loop("script.onscreen_speaker_absent",
                         failing=failing, fixed=fixed, gate=script_gate(failing),
                         where=HINTS["script.onscreen_speaker_absent"].where)

    def test_forbidden_fix_feeds_a_fake_character_to_review(self):
        # 振荡机制钉：把字段名写进出场名单，机检是过了——但它是靠喂给解析器
        # 一个假角色过的（字段行仍被当成台词）。语义审查认得它是字段不是角色，
        # 会报幽灵→删掉→撞回机检。正确修法（【】）从源头消掉这个假说话人。
        wrong = self.failing.replace(
            "出场：李清照（年少）、海棠花枝",
            "出场：李清照（年少）、段尾接续策略、海棠花枝")
        self.assertTrue(check_script_draft(wrong, {"locks": LOCKS_0735, "draft": ""})["ok"],
                        "错误修法恰好能过机检——这正是它危险的地方")
        wrong_facts = cast_speaker_facts(wrong)[0]
        self.assertIn("段尾接续策略", wrong_facts["onscreen"])
        self.assertIn("段尾接续策略", wrong_facts["cast"])
        fixed = self.failing.replace("段尾接续策略：", "【段尾接续策略】")
        fixed_facts = cast_speaker_facts(fixed)[0]
        self.assertNotIn("段尾接续策略", fixed_facts["onscreen"])
        self.assertNotIn("段尾接续策略", fixed_facts["cast"])

    def test_loop_rejects_a_fix_that_trips_another_gate(self):
        # 「全部」的语义：修好了说话人、却撞了时长锁，闭环必须拒绝。
        failing = ONSCREEN_ABSENT
        bad_fix = failing.replace("出场：巨型水果群、木箱障碍", "出场：女主、巨型水果群、木箱障碍")
        gate = script_gate(failing, {"duration_seconds": 60})
        with self.assertRaises(AssertionError):
            assert_hint_loop("script.onscreen_speaker_absent",
                             failing=failing, fixed=bad_fix, gate=gate)


class BoldBracketAnnotationTest(unittest.TestCase):
    """l3-format-2 实测缺口回归钉：**【音效】**：雨声 不是说话人。"""

    def _issues(self, body, cast="林萧"):
        scene = {"id": "EP001-SC01", "heading": "EP001-SC01", "cast": cast, "body": body}
        return scene_speaker_cast_issues(scene)

    def test_bold_bracket_colon_is_not_a_speaker(self):
        self.assertEqual([], self._issues("林萧：走。\n**【音效】**：雨声"))

    def test_bold_bracket_escape_hatch_also_works(self):
        self.assertEqual([], self._issues("林萧：走。\n**【新字段名】**：随便写点什么"))

    def test_bare_forms_unchanged_and_real_speakers_still_caught(self):
        self.assertEqual([], self._issues("林萧：走。\n【音效】雨声"))
        self.assertEqual([], self._issues("林萧：走。\n【新字段名】随便写点什么"))
        got = [i["name"] for i in self._issues("林萧：走。\n女主：来了。")]
        self.assertEqual(["女主"], got)


# ── ② 画外音未登记：strict 门下闭环 + 默认口径不回归 ─────────────────────────

class OffscreenUnregisteredLoopTest(unittest.TestCase):
    def test_strict_registration_loop(self):
        gate = script_gate(OFFSCREEN_UNLISTED, strict_offscreen=True)
        assert_hint_loop("script.offscreen_unregistered",
                         failing=OFFSCREEN_UNLISTED, fixed=OFFSCREEN_LISTED, gate=gate,
                         where=HINTS["script.offscreen_unregistered"].where)

    def test_strict_show_face_loop(self):
        # 提示词承诺的「露脸」路：同时写进出场和动作行（真实形状①的最小派生）。
        fixed = OFFSCREEN_UNLISTED.replace(
            "出场：巨型水果群、木箱障碍、第一人称操作手",
            "出场：主角、巨型水果群、木箱障碍、第一人称操作手",
        ).replace(
            "▲ 第一人称操作手从画面底部探入，指尖带起流光轨迹。",
            "▲ 主角的第一人称操作手从画面底部探入，指尖带起流光轨迹。",
        )
        gate = script_gate(OFFSCREEN_UNLISTED, strict_offscreen=True)
        assert_hint_loop("script.offscreen_unregistered",
                         failing=OFFSCREEN_UNLISTED, fixed=fixed, gate=gate,
                         where=HINTS["script.offscreen_unregistered"].where)

    def test_default_policy_stays_nonblocking(self):
        self.assertTrue(check_script_draft(OFFSCREEN_UNLISTED, {"locks": {}, "draft": ""})["ok"])
        scene = parse_script_scenes(OFFSCREEN_UNLISTED)[0]
        loose = scene_speaker_cast_issues(scene)
        strict = scene_speaker_cast_issues(scene, strict_offscreen=True)
        self.assertTrue(loose and all(not i["blocking"] for i in loose))
        self.assertTrue(strict and all(i["blocking"] for i in strict))


# ── ③ 场次标题不是锁定格式：Segment 垃圾表 → 删掉之后通过 ───────────────────

class HeadingNonconformingLoopTest(unittest.TestCase):
    def setUp(self):
        if SCRIPT_707 is None:
            self.skipTest("实测项目 707bdc4cf185 不在盘上")
        # 实测稿另有真问题：SC01 0-45s、SC02 46-60s，丢 1 秒（59≠60）。
        # 闭环样例先把这 1 秒补上，孤立出标题提示词；真问题不被掩盖另有测试钉。
        self.failing = SCRIPT_707.replace("（46s - 60s）", "（45s - 60s）")
        self.gate = script_gate(self.failing, LOCKS_707)

    def test_delete_segment_table_loop(self):
        fixed = _delete_segment_tables(self.failing)
        self.assertNotIn("Segment", fixed)
        assert_hint_loop("script.scene_heading_nonconforming",
                         failing=self.failing, fixed=fixed, gate=self.gate,
                         where=HINTS["script.scene_heading_nonconforming"].where)
        # 删掉之后仍是原来那两场——没有凭空多出场次。
        self.assertEqual(["EP001-SC01", "EP001-SC02"],
                         [s["id"] for s in parse_script_scenes(fixed)])

    def test_deletion_does_not_mask_the_real_duration_gap(self):
        # 原文（46s 起）只删标题：59≠60 的真问题必须仍在，且标题错误消失。
        deleted = _delete_segment_tables(SCRIPT_707)
        passed, detail = self.gate(deleted)
        self.assertFalse(passed)
        self.assertIn("场次时段合计是 59 秒，锁定为 60 秒", detail)
        self.assertNotIn("场次标题不是锁定格式", detail)

    def test_old_advice_rewrite_creates_phantom_scenes(self):
        # 旧文案的错误修法：把 4 个垃圾标题改写成真场次 → 凭空多 4 场，
        # 时长合计门立刻拦住。闭环证明这条路走不通。
        wrong = self.failing
        for old, new in (
            ("## Segment 1 (0s - 45s)\n出场：李清照（年少）、青瓷盏、竹纸窗、海棠花枝、线装词稿、桐油灯\n",
             "## EP001-SC03｜内·宋式庭院书房·夜（0s - 45s）\n出场：李清照（年少）、青瓷盏、竹纸窗、海棠花枝、线装词稿、桐油灯\n"),
            ("## Segment 2 (46s - 60s)\n出场：李清照（暮年）、素色素褙子、旧词残稿、孤灯\n",
             "## EP001-SC04｜内·宋式庭院书房·夜（45s - 60s）\n出场：李清照（暮年）、素色素褙子、旧词残稿、孤灯\n"),
            ("## Segment 1 (0s - 45s)\n", "## EP001-SC05｜内·宋式庭院书房·夜（0s - 45s）\n"),
            ("## Segment 2 (46s - 60s)", "## EP001-SC06｜内·宋式庭院书房·夜（45s - 60s）"),
        ):
            wrong = wrong.replace(old, new, 1)
        self.assertEqual(6, len(parse_script_scenes(wrong)), "旧修法凭空多出 4 场")
        passed, detail = self.gate(wrong)
        self.assertFalse(passed)
        self.assertIn("场次时段合计", detail)

    def test_verbatim_real_project_reports_both_problems(self):
        errors = script_skeleton_failures(SCRIPT_707, script_skeleton({"locks": LOCKS_707, "draft": ""}))
        self.assertEqual(4, len([e for e in errors if e.startswith("场次标题不是锁定格式")]))
        self.assertIn("场次时段合计是 59 秒，锁定为 60 秒", errors)


# ── ④ 首写骨架的锁定格式承诺：出口真的存在 ──────────────────────────────────

class FirstWriteFormatLoopTest(unittest.TestCase):
    def test_clock_range_headings_fail_and_locked_format_passes(self):
        failing = CONFIRMED
        for a, b in (("（0s - 15s）", "（00:00 - 00:15）"),
                     ("（15s - 35s）", "（00:15 - 00:35）"),
                     ("（35s - 50s）", "（00:35 - 00:50）"),
                     ("（50s - 60s）", "（00:50 - 01:00）")):
            failing = failing.replace(a, b)
        assert_hint_loop("script.first_write_heading_format",
                         failing=failing, fixed=CONFIRMED,
                         gate=script_gate(failing, LOCKS_60),
                         where=HINTS["script.first_write_heading_format"].where)

    def test_segment_headings_fail_and_locked_format_passes(self):
        # Segment + 秒时段（707bdc4cf185 垃圾标题的同形）：标题仍可被解析成场次，
        # 幽灵候选基线与 fixed 可比。
        import re
        n = [0]

        def seg(match):
            n[0] += 1
            return "## Segment %d (%ss - %ss)" % (n[0], match.group(1), match.group(2))

        failing = re.sub(r"## EP001-SC\d+｜[^（]*（(\d+)s - (\d+)s）", seg, CONFIRMED)
        self.assertIn("## Segment 1 (0s - 15s)", failing)
        assert_hint_loop("script.first_write_heading_format",
                         failing=failing, fixed=CONFIRMED,
                         gate=script_gate(failing, LOCKS_60),
                         where=HINTS["script.first_write_heading_format"].where)


# ── ⑤ 每场必须有出场槽 ──────────────────────────────────────────────────────

class CastRequiredLoopTest(unittest.TestCase):
    def test_missing_cast_line_loop(self):
        failing = CONFIRMED.replace("出场：女主\n女主：真的不痒了", "女主：真的不痒了", 1)
        assert_hint_loop("script.scene_cast_required",
                         failing=failing, fixed=CONFIRMED,
                         gate=script_gate(failing, LOCKS_60),
                         where=HINTS["script.scene_cast_required"].where)


# ── ⑥ 资产栏为空但这一镜有画面：两条真路各一组闭环 ──────────────────────────

class AssetEmptyWithPictureLoopTest(unittest.TestCase):
    def test_p2_restock_loop_real_project(self):
        # abc123abc123：盘上唯一真实触发这条文案的稿（spec.storyboard_hold 在案）。
        # 它的图册是空的——「回 P2 补资产」是唯一真路。gate 的 state 用补资产后
        # 的图册：failing（资产栏空）在新图册下仍 FAIL，fixed（写上补来的 id）全绿。
        if BOARD_ABC is None:
            self.skipTest("实测项目 abc123abc123 不在盘上")
        post_p2 = {"locks": {}, "assets": [{"id": "图1", "title": "人物静立（角色）"}]}
        fixed = BOARD_ABC.replace("资产：", "资产：图1")
        assert_hint_loop("storyboard.asset_empty_with_picture",
                         failing=BOARD_ABC, fixed=fixed, gate=board_gate(post_p2),
                         where=HINTS["storyboard.asset_empty_with_picture"].where)

    def test_rewrite_to_catalog_loop_real_project(self):
        # 3ff5a307a2c2：真实分镜稿 + 真实图册。S03 资产栏清空模拟模型「对不上
        # 对照表就留空」的真实行为（该项目在 S07 上确实这么做过）；fixed 是原文
        # ——这一镜演的就是图册里的图3（高压输电塔），挂回对应 id 即全绿。
        if BOARD_3FF5 is None or SPEC_3FF5 is None:
            self.skipTest("实测项目 3ff5a307a2c2 不在盘上")
        catalog = json.loads(SPEC_3FF5).get("assets") or []
        failing = BOARD_3FF5.replace(
            "景别机位：全景 / 仰拍\n时长：4\n资产：图3",
            "景别机位：全景 / 仰拍\n时长：4\n资产：")
        self.assertNotEqual(failing, BOARD_3FF5)
        assert_hint_loop("storyboard.asset_empty_with_picture",
                         failing=failing, fixed=BOARD_3FF5,
                         gate=board_gate({"locks": {}, "assets": catalog}),
                         where=HINTS["storyboard.asset_empty_with_picture"].where)

    def test_pictureless_exemption_is_kept(self):
        if BOARD_3FF5 is None or SPEC_3FF5 is None:
            self.skipTest("实测项目 3ff5a307a2c2 不在盘上")
        catalog = json.loads(SPEC_3FF5).get("assets") or []
        _shots, report = sc.project_shots(BOARD_3FF5, sc.known_ids(catalog))
        self.assertEqual("", report)
        self.assertNotIn("资产栏为空但这一镜有画面", report)

    def test_unknown_id_is_still_rejected(self):
        board = "## S01\n动作：林萧推门。\n景别机位：中景 / 平视\n时长：4\n资产：图9"
        _shots, report = sc.project_shots(board, ["图1", "图2"])
        self.assertIn("资产不在对照表", report)

    def test_machine_cannot_judge_semantic_match(self):
        # 如实记：给输电塔镜头挂一个对照表里**不相关**的 id（图1 驼队），机检放行。
        # 「不要随便挂一个资产」只能靠文案禁令 + 语义审查兜底，机检够不着。
        if BOARD_3FF5 is None or SPEC_3FF5 is None:
            self.skipTest("实测项目 3ff5a307a2c2 不在盘上")
        catalog = json.loads(SPEC_3FF5).get("assets") or []
        wrong = BOARD_3FF5.replace(
            "景别机位：全景 / 仰拍\n时长：4\n资产：图3",
            "景别机位：全景 / 仰拍\n时长：4\n资产：图1")
        rep = check_storyboard_draft(wrong, {"locks": {}, "assets": catalog})
        self.assertTrue(rep["ok"], "机检判不了语义匹配——这是机制的边界，不是放宽")
        _shots, report = sc.project_shots(
            "## S01\n动作：林萧推门。\n景别机位：中景 / 平视\n时长：4\n资产：", ["图1"])
        self.assertIn("不要为了过机检随便挂一个资产", report)


if __name__ == "__main__":
    unittest.main()
