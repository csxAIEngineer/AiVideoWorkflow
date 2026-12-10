"""L3（格式消歧）——让字段行在语法上就不同于台词行。

根因与三层修法见 docs/script-field-label-ambiguity.md。L1（注册表）+ L2（位置判定）
已落地，但 L2 只覆盖有「对白：」栏的剧本（实测 6 个项目里只有 1 个）。L3 是**简报改动**，
不是解析器重写：

- 标注/说明类字段一律写成「【字段名】内容」——解析器本来就跳过【开头的行
  （【音效】既有约定，storyboard_skeleton._SOUND_LINE）；
- 五个被解析器/门按裸写定位的字段保持裸写：**出场、对白、情节、情绪、钩子**
  （钩子为 lead 裁决补入：end/hook.py:_HOOK_LINE 只认裸「钩子：」，
  【钩子】→「首场缺 钩子： 字段」；裸 钩子： 由 L1 注册表保证不被当说话人）。
- 封装稿（P4）七栏是厂商规定格式，完全不动。

本文件钉四件事（对应 hint_contracts 的存在/正确/安全三问）：
1. 那条规范**真的存在**于 P1/P3 两份简报，并真的接进生成消息；
2. 按规范写的字段行不会被当成说话人（含真实项目改写前后行为逐位不变）；
3. 五个裸写字段行为不变；给它们加【】的后果如实钉住（这正是简报禁止它的原因）；
4. 封装稿七栏仍是裸写，L3 规范没有泄漏进 P4 简报。
"""

import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents.checks import check_script_draft  # noqa: E402
from Agents.workers.script import GENERATOR_SYSTEM as P1_BRIEF  # noqa: E402
from Agents.workers.script import generator_messages as script_messages  # noqa: E402
from Agents.workers.storyboard import GENERATOR_SYSTEM as P3_BRIEF  # noqa: E402
from Agents.workers.storyboard import generator_messages as storyboard_messages  # noqa: E402
from Agents.workers.script_skeleton import (  # noqa: E402
    _dialogue_section_lines,
    _scene_speaker_entries,
    _scene_speakers,
    cast_names_for,
    normalize_script_format,
    parse_script_scenes,
    scene_speaker_cast_issues,
    script_skeleton_failures,
)
from Agents.workers.storyboard_skeleton import _SOUND_LINE  # noqa: E402
from end.hook import check_hook  # noqa: E402
from storyboard_contract import project_shots  # noqa: E402

HEAD = "## EP001-SC01｜内·书房·夜（0s - 15s）\n"
CAST = "李清照（年少）、海棠花枝"


def speakers(body):
    return _scene_speakers(body)


def issue_names(body, cast=CAST):
    scene = {"id": "EP001-SC01", "heading": "EP001-SC01", "cast": cast, "body": body}
    return [item["name"] for item in scene_speaker_cast_issues(scene)]


def project_path(pid):
    return os.path.join(REPO, "data", "web_projects", pid, "_内部_", "剧本.md")


def read_project(pid):
    with open(project_path(pid), encoding="utf-8") as handle:
        return handle.read()


def audit(text):
    """一份剧本的判据快照：每场 cast/说话人/体检条目 + 整稿机检。"""
    rows = []
    for scene in parse_script_scenes(text):
        rows.append((
            scene["id"],
            tuple(cast_names_for(scene)),
            tuple(speakers(scene.get("body") or "")),
            tuple(issue_names(scene.get("body") or "",
                              "、".join(cast_names_for(scene)))),
        ))
    return rows, script_skeleton_failures(text, {"locks": {}, "scenes": []})


class BriefRuleExistsTest(unittest.TestCase):
    """第 1 件事：规范真的在简报里，且真的送达模型（不是只测解析器）。"""

    def test_a_p1_brief_mandates_the_bracket_form(self):
        for token in ("字段写法硬规范", "【字段名】内容", "标注/说明类字段",
                      "音效", "视觉基调", "段缝处理", "段缝衔接", "自造", "【音效】"):
            self.assertIn(token, P1_BRIEF, "P1 简报缺关键约束：%s" % token)

    def test_b_p1_brief_names_the_five_bare_fields_with_reason(self):
        self.assertIn("五个字段必须裸写、禁止加【】", P1_BRIEF)
        for field in ("出场：", "对白：", "情节：", "情绪：", "钩子："):
            self.assertIn(field, P1_BRIEF, "裸写字段必须点名：%s" % field)
        self.assertIn("按裸写定位", P1_BRIEF, "必须说明原因，不能只说「结构字段」")
        self.assertIn("场次缺出场", P1_BRIEF, "必须说清【出场】的后果")

    def test_c_p1_brief_gives_positive_and_real_negative_examples(self):
        self.assertIn("正例：【段缝衔接】", P1_BRIEF)
        # 反例用真实踩过的两个（docs §2 的第 3/4 实例）
        self.assertIn("段缝衔接：末帧定格承接", P1_BRIEF)
        self.assertIn("视觉基调：", P1_BRIEF)

    def test_d_p1_hook_clause_is_conditional_and_bare(self):
        self.assertIn("hook_required", P1_BRIEF)
        self.assertIn("出现就必须裸写", P1_BRIEF)
        self.assertIn("首场缺 钩子： 字段", P1_BRIEF)

    def test_e_p1_brief_guards_the_bold_bracket_gap(self):
        # 曾实测缺口：**【音效】**：雨声 被读成说话人「【音效】」（解析器已由另一路修）。
        # 简报仍让模型避开这个形状：纵深防御，其他消费者未必都剥加粗。
        self.assertIn("整行不加粗", P1_BRIEF)
        self.assertIn("字段名后不写冒号", P1_BRIEF)

    def test_f_p3_brief_mandates_the_bracket_form(self):
        for token in ("字段写法硬规范", "【字段名】内容", "音效", "视觉基调",
                      "段缝处理", "段缝衔接", "自造", "【音效】", "整行不加粗"):
            self.assertIn(token, P3_BRIEF, "P3 简报缺关键约束：%s" % token)

    def test_g_p3_brief_protects_the_contract_fields_by_name(self):
        self.assertIn("禁止加【】", P3_BRIEF)
        for field in ("动作：", "景别机位：", "时长：", "资产：",
                      "站位：", "朝向：", "光线：", "对白：", "旁白："):
            self.assertIn(field, P3_BRIEF, "机检字段必须点名：%s" % field)
        self.assertIn("缺动作", P3_BRIEF)
        self.assertIn("对白整句丢掉", P3_BRIEF)

    def test_h_p3_brief_gives_positive_and_real_negative_examples(self):
        self.assertIn("正例：【音效】", P3_BRIEF)
        self.assertIn("视觉基调：暖黄转冷", P3_BRIEF)
        self.assertIn("段缝衔接：末帧定格承接", P3_BRIEF)

    def test_i_p3_brief_promises_no_hook_column(self):
        """分镜格式没有钩子栏（上一轮「写进钩子栏」的谎不许再犯）。"""
        self.assertNotIn("钩子", P3_BRIEF)

    def test_j_the_rule_reaches_the_generator_messages(self):
        p1 = script_messages({"attempt": 0, "opening": "任务：剧本\n\n用户原文\n写一个15秒的剧本"})
        self.assertIn("字段写法硬规范", p1[0]["content"])
        p3 = storyboard_messages({"attempt": 0, "source": ""})
        self.assertIn("字段写法硬规范", p3[0]["content"])


class BracketFieldsAreNotSpeakersTest(unittest.TestCase):
    """第 2 件事：按规范写的字段行不被当说话人（存在 + 正确）。"""

    def test_k_bracket_lines_are_skipped_with_or_without_inner_colon(self):
        for body in ("【视觉基调】暖黄转冷。",
                     "【段缝处理】末帧定格：承接下一段。",
                     "【没人登记的新字段】内容：带冒号也行。",
                     "【音效】环境音：微风拂过草地声。"):
            self.assertEqual([], _scene_speaker_entries(body), body)
            self.assertEqual([], speakers(body), body)

    def test_l_bracket_lines_are_skipped_inside_and_outside_the_dialogue_section(self):
        inside = "对白：\n林萧：完了！\n【段缝处理】末帧定格：承接。"
        outside = "林萧：完了！\n【视觉基调】暖黄转冷。"
        self.assertEqual(["林萧"], speakers(inside))
        self.assertEqual(["林萧"], speakers(outside))
        self.assertEqual([], issue_names(inside, "林萧"))
        self.assertEqual([], issue_names(outside, "林萧"))

    def test_m_closed_loop_bare_unregistered_field_fails_bracket_passes_all_gates(self):
        """闭环：failing 必须被拒，fixed 必须过**全部**机检（不只原来那条）。"""
        failing = HEAD + "出场：林萧\n林萧：完了！\n没人登记的新字段：随便写点什么\n"
        fixed = HEAD + "出场：林萧\n林萧：完了！\n【没人登记的新字段】随便写点什么\n"
        before = check_script_draft(failing, {"locks": {}})
        after = check_script_draft(fixed, {"locks": {}})
        self.assertFalse(before["ok"], "失败样例没触发门，闭环测的是空话")
        self.assertTrue(any("没人登记的新字段" in e for e in before["errors"]))
        self.assertTrue(after["ok"], "照规范改完必须全绿：%s" % after["errors"])
        self.assertEqual(["林萧"], speakers("出场：林萧\n林萧：完了！\n【没人登记的新字段】随便写点什么"))

    def test_n_the_sound_line_convention_is_unchanged(self):
        self.assertTrue(_SOUND_LINE.match("【音效】雨声渐强"))
        self.assertIsNone(_SOUND_LINE.match("音效：雨声渐强"))

    @unittest.skipUnless(os.path.isfile(project_path("073527ea50a0"))
                         and os.path.isfile(project_path("3d2f7dc06aa7")),
                         "真实项目剧本不在本检出里")
    def test_o_real_projects_l3_rewrite_is_behavior_neutral(self):
        """两个真实项目：标注字段加【】前后，cast/说话人/体检/机检逐位不变。"""
        for pid in ("073527ea50a0", "3d2f7dc06aa7"):
            text = read_project(pid)
            rewritten = re.sub(r"(?m)^(视觉基调|段缝处理|段缝衔接)：", r"【\1】", text)
            self.assertNotEqual(text, rewritten, "%s 应含可改写的标注字段" % pid)
            self.assertEqual(audit(text), audit(rewritten),
                             "%s：L3 改写不许改变任何既有判据" % pid)


class BareStructuralFieldsUnchangedTest(unittest.TestCase):
    """第 3 件事：五个裸写字段行为不变；加【】的后果如实钉住（安全）。"""

    def test_p_bare_cast_is_still_read_including_bold(self):
        for line in ("出场：%s" % CAST, "**出场**：%s" % CAST):
            scene = parse_script_scenes(HEAD + line + "\n")[0]
            self.assertEqual(["李清照", "海棠花枝"], cast_names_for(scene), line)

    def test_q_bare_dialogue_section_still_located_and_still_has_teeth(self):
        body = "对白：\n林萧：完了！\n情绪：紧张"
        self.assertEqual(["林萧：完了！"], _dialogue_section_lines(body))
        self.assertEqual(["女主"], issue_names("对白：\n林萧：完了！\n女主：走。", "林萧"),
                         "栏内说话人不在出场这道门必须仍有牙齿")

    def test_r_bare_emotion_and_plot_are_fields_not_speakers(self):
        body = "情节：深夜雨打竹纸。\n情绪：温婉怅然\n林萧：完了！"
        self.assertEqual(["林萧"], speakers(body))
        self.assertIn("情绪：温婉怅然", normalize_script_format(HEAD + "出场：林萧\n" + body))

    def test_s_bare_hook_passes_the_hook_gate_and_is_not_a_speaker(self):
        text = HEAD + "出场：林萧\n钩子：视觉奇观：暴雨中两人对峙 [0s-8s]\n林萧：完了！\n"
        self.assertEqual([], check_hook(text, {"hook_required": True}))
        self.assertEqual([], issue_names("钩子：视觉奇观：暴雨中两人对峙", "林萧"))

    def test_t_bracket_cast_breaks_the_gate_and_normalize_cannot_rescue(self):
        """最大风险点钉住：【出场】→ 名单读空 → FAIL「场次缺出场」。"""
        for line in ("【出场】林萧", "【出场】：林萧"):
            text = HEAD + line + "\n林萧：完了！\n"
            scene = parse_script_scenes(text)[0]
            self.assertEqual([], cast_names_for(scene), line)
            errors = script_skeleton_failures(text, {"locks": {}, "scenes": []})
            self.assertTrue(any("场次缺出场" in e for e in errors), line)
            self.assertNotIn("出场：林萧", normalize_script_format(text), line)
            self.assertFalse(check_script_draft(text, {"locks": {}})["ok"], line)

    def test_u_bracket_dialogue_loses_l2_position_protection(self):
        body = "【对白】\n林萧：完了！\n没人登记的新字段：随便写"
        self.assertIsNone(_dialogue_section_lines(body), "【对白】不被认作对白栏")
        self.assertEqual(["林萧", "没人登记的新字段"], speakers(body),
                         "退回全文扫描后，未登记字段又会被误读——L2 免疫失效")

    def test_v_bracket_hook_fails_the_hook_gate(self):
        text = HEAD + "出场：林萧\n【钩子】视觉奇观：暴雨中两人对峙 [0s-8s]\n林萧：完了！\n"
        failures = check_hook(text, {"hook_required": True})
        self.assertTrue(any("首场缺 钩子： 字段" in f.message for f in failures))

    def test_w_bracket_storyboard_fields_break_the_contract(self):
        board = ("## S01\n动作：她推开门。\n景别机位：中近景/平视\n时长：6\n"
                 "资产：图1\n对白：林萧：完了！\n")
        shots, report = project_shots(board, ["图1"])
        self.assertEqual(1, len(shots))
        self.assertEqual("", report)
        shots, report = project_shots(board.replace("动作：", "【动作】"), ["图1"])
        self.assertIn("缺动作", report)
        shots, _ = project_shots(board.replace("对白：", "【对白】"), ["图1"])
        self.assertEqual("", shots[0]["dialogue"], "【对白】把对白静默丢空——比 FAIL 更糟")

    def test_x_bold_bracket_with_colon_is_skipped_after_gap_fix(self):
        """曾实测的缺口：加粗包【】再带冒号（**【音效】**：雨声），行首不是【，
        startswith 跳不掉，被读成说话人「【音效】」。script_skeleton.py 的所有者
        （另一路）已修：剥完加粗再判一次【开头。这里钉住修后行为。
        简报的「整行不加粗」仍保留——纵深防御，其他消费者未必都剥加粗。"""
        self.assertEqual([], speakers("**【音效】**：雨声。"))
        self.assertEqual([], issue_names("**【音效】**：雨声。"))


class FeedFormatUntouchedTest(unittest.TestCase):
    """第 4 件事：封装稿（P4）七栏仍是裸写，L3 没有碰它。"""

    def test_y_wan_sections_are_the_bare_seven(self):
        from Agents.workers.feed.wan_format import WAN_SECTIONS
        self.assertEqual(("总体描述", "参考素材引用", "分镜", "台词",
                          "音效 / BGM", "风格 / 情绪", "负向清单"), WAN_SECTIONS)

    def test_z_p4_brief_still_mandates_bare_colon_columns(self):
        with open(os.path.join(REPO, "end", "stage_runner.py"), encoding="utf-8") as handle:
            src = handle.read()
        self.assertIn("字段名必须单独成行并带冒号，顺序固定：总体描述:、参考素材引用:、"
                      "分镜:、台词:、音效 / BGM:、风格 / 情绪:、负向清单:。", src)

    def test_aa_feed_gate_message_still_names_the_bare_seven(self):
        with open(os.path.join(REPO, "end", "gates.py"), encoding="utf-8") as handle:
            src = handle.read()
        self.assertIn("封装稿必须按万相 3.0 官方公式写（总体描述、参考素材引用、分镜、台词、"
                      "音效 / BGM、风格 / 情绪、负向清单）", src)

    def test_ab_l3_rule_did_not_leak_into_the_p4_brief(self):
        from Agents.workers.feed import GENERATOR_SYSTEM as P4_BRIEF
        self.assertNotIn("字段写法硬规范", P4_BRIEF)
        self.assertNotIn("【字段名】内容", P4_BRIEF)


if __name__ == "__main__":
    unittest.main()