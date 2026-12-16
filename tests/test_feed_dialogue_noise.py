"""Issue #3: Wan feed 台词转义重复/孤行「无」 + 音效 / BGM 栏空。

确定性清理（end/board_shots.py 绑定路径，幂等）+ 机检拦截
（sd-feed-engine/scripts/gate_check.py 万相噪声闸门）。
契约依据：short-drama-director/references/wan-adapter.md §一（栏名必须保留，
无内容写「无」）、§二（无对白必须显式写「无台词」）。
"""

import importlib.util
import json
import unittest
from pathlib import Path

from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


from end.board_shots import (  # noqa: E402
    _clean_wan_dialogue,
    _clean_wan_sound,
    _is_dialogue_line,
    _utterance_key,
    bind_feed_document,
    bind_feed_unit,
)

ROOT = Path(__file__).resolve().parents[1]
GATE_CHECK = (
    ROOT / "AI" / "skills" / "manju-laoli-skill" / "sd-feed-engine" / "scripts" / "gate_check.py"
)


def _gate():
    spec = importlib.util.spec_from_file_location("gate_check_noise", GATE_CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _unit(dialogue, sound="雨声。"):
    return "\n".join((
        "## 【封装单元 1/1】",
        "duration: 8",
        "总体描述:",
        "雨夜客厅。",
        "参考素材引用:",
        "图1（角色-女主）",
        "分镜:",
        "分镜1（00:00.000-00:08.000）：女主坐在客厅里。",
        "台词:",
        dialogue,
        "音效 / BGM:",
        sound,
        "风格 / 情绪:",
        "冷色写实",
        "负向清单:",
        "不要字幕、不要水印、不要复杂文字",
    ))


def _dialogue_of(bound):
    return bound.split("台词:", 1)[1].split("音效 / BGM:", 1)[0].strip()


def _sound_of(bound):
    return bound.split("音效 / BGM:", 1)[1].split("风格 / 情绪:", 1)[0].strip()


ASSETS = [{"id": "图1", "title": "女主角色四格", "subject_kind": "character", "prompt": "女主"}]


class DialogueCleanupTest(unittest.TestCase):
    def test_escaped_duplicate_and_stray_none_are_removed_clean_line_kept(self):
        # 真实样本 962f81776136 单元2 的三行并存。
        dialogue = '\n'.join((
            '男主说：\\"男主：今晚，眼睛先下班。\\"',
            '男主说："今晚，眼睛先下班。"',
            '无',
        ))
        out = _clean_wan_dialogue(dialogue)
        self.assertEqual(out, '男主说："今晚，眼睛先下班。"')

    def test_escaped_line_without_clean_twin_is_unescaped_not_dropped(self):
        dialogue = '男主说：\\"男主：今晚，眼睛先下班。\\"'
        out = _clean_wan_dialogue(dialogue)
        self.assertEqual(out, '男主说："男主：今晚，眼睛先下班。"')
        self.assertIn("今晚，眼睛先下班。", out)
        self.assertNotIn('\\"', out)

    def test_only_none_section_becomes_canonical_no_dialogue(self):
        self.assertEqual(_clean_wan_dialogue("无"), "无台词")
        self.assertEqual(_clean_wan_dialogue("无。\n无"), "无台词")

    def test_legit_no_dialogue_and_single_line_are_untouched(self):
        self.assertEqual(_clean_wan_dialogue("无台词"), "无台词")
        self.assertEqual(_clean_wan_dialogue('女主说："等我。"'), '女主说："等我。"')

    def test_nested_speaker_only_line_without_twin_is_preserved(self):
        # 真实样本 93874d8761e6 单元1：嵌套说话人但无干净孪生行、无转义 → 不动。
        line = '顾母说："顾母（O.S.）：这婚，撑不过三天。"'
        self.assertEqual(_clean_wan_dialogue(line), line)

    def test_stray_none_dropped_only_when_real_dialogue_present(self):
        dialogue = '\n'.join((
            '顾母说："顾母（O.S.）：这婚，撑不过三天。"',
            "情绪：压抑、冷峻、审视",
            "无",
        ))
        out = _clean_wan_dialogue(dialogue)
        self.assertNotIn("\n无", out)
        self.assertIn("情绪：压抑、冷峻、审视", out)  # 情绪标签不在本议题范围，保留
        self.assertIn("这婚，撑不过三天。", out)

    def test_metadata_label_alone_does_not_license_dropping_none(self):
        # 只有「情绪：」标签 + 无 → 无实对白，保守起见保留「无」（不误删）。
        dialogue = "情绪：压抑\n无"
        out = _clean_wan_dialogue(dialogue)
        self.assertIn("无", out.splitlines())

    def test_colon_inside_utterance_is_not_merged_with_another_line(self):
        # 「记住：今晚别回去。」与「今晚别回去。」是不同台词，不得因归一化而误删。
        dialogue = '\n'.join((
            '男主说：\\"记住：今晚别回去。\\"',
            '男主说："今晚别回去。"',
        ))
        out = _clean_wan_dialogue(dialogue)
        self.assertIn("记住：今晚别回去。", out)
        self.assertIn('男主说："今晚别回去。"', out)

    def test_non_escaped_nested_duplicate_deduped_to_clean_twin(self):
        # 全角冒号嵌套（无转义）+ 干净孪生：机检判同句重复，清理去重保留干净版。
        # （旧行为保留两行→机检 FAIL→修补卡死；现按 utterance 去重根治。）
        dialogue = '\n'.join((
            '孩子说："孩子（轻声，稚嫩）：妈妈……"',
            '孩子说："妈妈……"',
        ))
        out = _clean_wan_dialogue(dialogue)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertEqual(out.strip(), '孩子说："妈妈……"')

    def test_empty_slot_left_for_fill_path(self):
        self.assertEqual(_clean_wan_dialogue(""), "")
        self.assertEqual(_clean_wan_dialogue("   \n  "), "   \n  ")

    def test_cleanup_is_idempotent(self):
        dialogue = '\n'.join((
            '男主说：\\"男主：今晚，眼睛先下班。\\"',
            '男主说："今晚，眼睛先下班。"',
            "无",
        ))
        once = _clean_wan_dialogue(dialogue)
        self.assertEqual(_clean_wan_dialogue(once), once)

    def test_utterance_key_strips_only_same_speaker_nested_label(self):
        self.assertEqual(
            _utterance_key('男主说：\\"男主：今晚，眼睛先下班。\\"'),
            _utterance_key('男主说："今晚，眼睛先下班。"'),
        )
        self.assertNotEqual(
            _utterance_key('男主说："记住：今晚别回去。"'),
            _utterance_key('男主说："今晚别回去。"'),
        )

    def test_is_dialogue_line_classification(self):
        self.assertTrue(_is_dialogue_line('男主说："你好。"'))
        self.assertTrue(_is_dialogue_line("沈棠（低声，温柔却坚定）：别碰他。"))
        self.assertFalse(_is_dialogue_line("无台词"))
        self.assertFalse(_is_dialogue_line("无"))
        self.assertFalse(_is_dialogue_line("情绪：压抑、冷峻"))


class SoundCleanupTest(unittest.TestCase):
    def test_empty_sound_becomes_none_marker(self):
        self.assertEqual(_clean_wan_sound(""), "无")
        self.assertEqual(_clean_wan_sound("   \n "), "无")

    def test_non_empty_sound_untouched(self):
        self.assertEqual(_clean_wan_sound("雨声。"), "雨声。")
        self.assertEqual(_clean_wan_sound("无"), "无")


class BindIntegrationTest(unittest.TestCase):
    def test_bind_unit_cleans_dialogue_and_sound_and_is_idempotent(self):
        unit = _unit(
            '\n'.join((
                '男主说：\\"男主：今晚，眼睛先下班。\\"',
                '男主说："今晚，眼睛先下班。"',
                "无",
            )),
            sound="",
        )
        out, _ids = bind_feed_unit(unit, ASSETS)
        self.assertEqual(_dialogue_of(out), '男主说："今晚，眼睛先下班。"')
        self.assertEqual(_sound_of(out), "无")
        again, _ = bind_feed_unit(out, ASSETS)
        self.assertEqual(again, out)

    def test_bind_unit_keeps_clean_single_line(self):
        unit = _unit('女主说："等我。"')
        out, _ = bind_feed_unit(unit, [])
        self.assertEqual(_dialogue_of(out), '女主说："等我。"')

    def test_real_sample_962_full_document(self):
        # F-C：改用稳定 fixture（真实 962 三单元成稿快照），不再读可变的
        # output/real-flow-check harness 输出——真实重跑会重写该目录（单元数/内容漂移）导致误失败。
        folder = ROOT / "tests" / "fixtures" / "962f81776136-feed-dialogue"
        feed = (folder / "feed.md").read_text(encoding="utf-8")
        spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
        bound, _groups = bind_feed_document(feed, spec.get("assets") or [])
        unit2 = bound.split("## 【封装单元 2/3】")[1].split("## 【封装单元 3/3】")[0]
        self.assertEqual(_dialogue_of(unit2), '男主说："今晚，眼睛先下班。"')
        unit1 = bound.split("## 【封装单元 1/3】")[1].split("## 【封装单元 2/3】")[0]
        self.assertEqual(_sound_of(unit1), "无")
        self.assertNotIn('\\"', bound)
        self.assertEqual(bind_feed_document(bound, spec.get("assets") or [])[0], bound)


class GateCheckNoiseTest(unittest.TestCase):
    def test_self_test_passes(self):
        self.assertEqual(_gate().self_test(), 0)

    def test_noisy_wan_unit_fails_and_empty_sound_warns(self):
        gate = _gate()
        noisy = _unit(
            '\n'.join((
                '男主说：\\"男主：今晚，眼睛先下班。\\"',
                '男主说："今晚，眼睛先下班。"',
                "无",
            )),
            sound="",
        )
        units = gate.parse_wan_units(noisy)
        self.assertEqual(len(units), 1)
        fails, warns = [], []
        gate.wan_noise_failures(units[0][0], units[0][1], fails, warns)
        self.assertTrue(any("转义残留" in x for x in fails))
        self.assertTrue(any("重复" in x for x in fails))
        self.assertTrue(any("孤行" in x for x in fails))
        self.assertTrue(any("音效" in x for x in warns))

    def test_clean_wan_unit_passes(self):
        gate = _gate()
        clean = _unit('男主说："今晚，眼睛先下班。"')
        title, body = gate.parse_wan_units(clean)[0]
        fails, warns = [], []
        gate.wan_noise_failures(title, body, fails, warns)
        self.assertEqual(fails, [])
        self.assertEqual(warns, [])

    def test_legit_silent_unit_passes(self):
        gate = _gate()
        silent = _unit("无台词", sound="环境底噪。")
        title, body = gate.parse_wan_units(silent)[0]
        fails, warns = [], []
        gate.wan_noise_failures(title, body, fails, warns)
        self.assertEqual(fails, [])

    def test_non_escaped_duplicate_is_flagged_by_gate(self):
        gate = _gate()
        dup = _unit('\n'.join((
            '孩子说："孩子（轻声，稚嫩）：妈妈……"',
            '孩子说："妈妈……"',
        )))
        title, body = gate.parse_wan_units(dup)[0]
        fails, _warns = [], []
        gate.wan_noise_failures(title, body, fails, _warns)
        self.assertTrue(any("重复" in x for x in fails))

    def test_seven_section_feed_still_uses_legacy_gates(self):
        gate = _gate()
        # 七段式稿不被万相噪声闸门接管：parse_units 仍切得出单元。
        body = (
            "```text\n【画幅风格】16:9\n【场景资产】门\n【核心人物】甲\n"
            "【站位声明】甲在门内\n【时间轴分镜】\n00:00-00:04 [镜头1] 甲。\n```\n"
        )
        text = "## 【封装单元 1/1 · 段1】\n" + body
        self.assertEqual(len(gate.parse_units(text)), 1)


class NestedNoEscapeDuplicateTest(unittest.TestCase):
    """真实活项目 5e47adfb8e9b 卡死场景：全角冒号嵌套说话人（无 \\\" 转义）+ 干净同句重复。

    旧清理只删带转义的重复，这种无转义嵌套+干净孪生共存→机检「台词行重复」
    FAIL→修补 3 次仍卡。修复后按 utterance 去重，保留干净版，机检通过。
    """

    NESTED_DUP = "\n".join((
        '朋友丙说："朋友丙：你怎么了？脸色不太好，是不是过敏了？"',
        '林遥说："没事，就是有点烦。"',
        '画外音："生活可以随性，但我的皮肤不能再盲目将就了。"',
        '朋友丙说："你怎么了？脸色不太好，是不是过敏了？"',
        '林遥说："没事，就是有点烦。"',
        '林遥（VO）说："生活可以随性，但我的皮肤不能再盲目将就了。"',
    ))

    def test_dedup_keeps_one_canonical_line_per_utterance(self):
        cleaned = _clean_wan_dialogue(self.NESTED_DUP)
        self.assertEqual(cleaned.count("你怎么了？脸色不太好，是不是过敏了？"), 1)
        self.assertEqual(cleaned.count("没事，就是有点烦。"), 1)
        self.assertEqual(cleaned.count("生活可以随性，但我的皮肤不能再盲目将就了。"), 1)
        # 保留的是干净版（无嵌套说话人）
        self.assertNotIn('朋友丙说："朋友丙：', cleaned)
        self.assertIn('朋友丙说："你怎么了？', cleaned)

    def test_gate_passes_after_cleanup(self):
        gate = _gate()
        cleaned = _clean_wan_dialogue(self.NESTED_DUP)
        unit = _unit(cleaned)
        title, body = gate.parse_wan_units(unit)[0]
        fails, warns = [], []
        gate.wan_noise_failures(title, body, fails, warns)
        self.assertEqual(fails, [], fails)

    def test_gate_flags_before_cleanup(self):
        gate = _gate()
        unit = _unit(self.NESTED_DUP)
        title, body = gate.parse_wan_units(unit)[0]
        fails, _warns = [], []
        gate.wan_noise_failures(title, body, fails, [])
        self.assertTrue(any("重复" in f for f in fails), fails)

    def test_idempotent(self):
        once = _clean_wan_dialogue(self.NESTED_DUP)
        self.assertEqual(_clean_wan_dialogue(once), once)

    def test_distinct_utterances_not_merged(self):
        body = "\n".join((
            '林遥说："今天天气不错。"',
            '林遥说："我们出去走走吧。"',
        ))
        cleaned = _clean_wan_dialogue(body)
        self.assertIn("今天天气不错", cleaned)
        self.assertIn("我们出去走走", cleaned)


if __name__ == "__main__":
    unittest.main()
