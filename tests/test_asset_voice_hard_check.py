"""#1 角色音色标签硬机检回归（agent-y）。

机检 A4 音色项从「只查 ≤8 词字样」硬化为「标签行须含真实英文标签
（≥1 个英文单词、≤8 词）」：中文指针句/裸字段名/中文占位 → FAIL；
程序补丁生成的英文标签（含中性兜底 medium pitch, natural voice）→ PASS，
首检不会卡死循环。补丁（stage_runner 音色 helper）在首检前把裸字段名、
中文占位、超长标签确定性补成程序标签行（幂等）。

契约边界（保守）：散落的旧式「≤8 词」字样（无标签字段行）仍按旧规通过
——既有测试夹具（tests/test_p2_asset_loop.py PASS_ROLE 等）是契约；
真实流水线里这类块也会被补丁补上真实英文标签行。

AL-2 回归：figure_repair/shrink 路径跳过整份 patch_asset_phrases，但音色
标签是程序-owned 机械事实，_normalize_role_voice_labels 在首检前仍补齐
（裸标记→真实英文标签），保住「程序化删块/重写后零模型调用过门」契约。

跑法：python3 -m unittest tests.test_asset_voice_hard_check
"""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from end.gates import check_asset_blocks
from end.repair_units import direction_labels, fill_block_gaps
from end.stage_runner import (
    _VOICE_FALLBACK_LABEL,
    _VOICE_LABEL_HEAD,
    _VOICE_PLACEHOLDER,
    _normalize_role_voice_labels,
    _patch_asset_block,
    _voice_label_from_block,
    execute,
    patch_asset_phrases,
)
from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT / "AI" / "skills" / "manju-laoli-skill" / "short-drama-director"
    / "scripts" / "check_asset_blocks.py"
)
# 冻结 fixture（原 real-flow 产物会被 harness 重跑覆盖，导致期望漂移）。
SAMPLE = ROOT / "tests" / "fixtures" / "voice_raw_asset.md"


def _checker():
    spec = importlib.util.spec_from_file_location("check_asset_blocks_hard", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 除音色项外全部合规的角色块：音色是唯一变量。
ROLE_BASE = "\n".join(
    (
        "#### 图1 · 菜花（角色）",
        "种类：角色",
        "格位：四格",
        "格1：浅色短毛猫，巨大圆眼，青绿色虹膜。",
        "16:9",
        "全图共 4 格",
        "五官 10 项锁定",
        "声纹",
        "extra fifth panel, five-panel layout, different face, second face",
    )
)

OVERLONG_LABEL = "deep gravelly lazy confident male voice warm tone steady"  # 9 词


def _check(text):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "assets.md"
        path.write_text(text, encoding="utf-8")
        return check_asset_blocks(path)


def _voice_fail_lines(report):
    return [
        line for line in str(report).splitlines()
        if "FAIL:" in line and "A4" in line and "音色" in line
    ]


class HardCheckPassTest(unittest.TestCase):
    """真实英文标签（含程序兜底）必须过硬机检——首检不死循环。"""

    def test_program_fallback_label_passes(self):
        patched = _patch_asset_block(ROLE_BASE, kind="角色")
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)

    def test_program_label_line_format_passes(self):
        body = ROLE_BASE + "\n" + _VOICE_LABEL_HEAD + "medium pitch, natural voice\n"
        code, report = _check(body)
        self.assertEqual(code, 0, report)

    def test_model_bracket_label_passes(self):
        body = ROLE_BASE + "\n【≤8 词音色速览标签】deep, gravelly voice\n"
        code, report = _check(body)
        self.assertEqual(code, 0, report)

    def test_voice_description_label_field_passes(self):
        body = ROLE_BASE + "\nVoice Description Label: soft female voice\n"
        code, report = _check(body)
        self.assertEqual(code, 0, report)

    def test_renamed_marker_with_english_passes(self):
        body = ROLE_BASE + "\n≤8 词音色速览：soft\n"
        code, report = _check(body)
        self.assertEqual(code, 0, report)

    def test_legacy_bare_mark_without_label_line_still_passes(self):
        # 既有夹具契约（test_p2_asset_loop PASS_ROLE）：散落「≤8 词」字样仍过。
        code, report = _check(ROLE_BASE + "\n≤8 词\n")
        self.assertEqual(code, 0, report)

    def test_valid_label_wins_over_invalid_sibling(self):
        body = (
            ROLE_BASE + "\n音色速览：低沉沙哑\n"
            + _VOICE_LABEL_HEAD + "deep, gravelly voice\n"
        )
        code, report = _check(body)
        self.assertEqual(code, 0, report)

    def test_english_description_extraction_passes_hard_check(self):
        body = ROLE_BASE + "\nVoice Description: A gravelly, lazy middle-aged male voice, medium pitch.\n"
        patched = _patch_asset_block(body, kind="角色")
        code, report = _check(patched)
        self.assertEqual(code, 0, report)
        self.assertIn("gravelly", patched)
        self.assertIn("male", patched)


class HardCheckFailTest(unittest.TestCase):
    """中文指针句/裸字段名/中文占位/超长标签 → FAIL。"""

    def test_chinese_pointer_fails(self):
        code, report = _check(ROLE_BASE + "\n" + _VOICE_PLACEHOLDER + "\n")
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)
        self.assertIn("英文", _voice_fail_lines(report)[0])

    def test_bare_label_field_name_fails(self):
        code, report = _check(ROLE_BASE + "\n≤8 词音色速览标签\n")
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)

    def test_chinese_only_payload_fails(self):
        code, report = _check(ROLE_BASE + "\n音色速览：低沉沙哑\n")
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)

    def test_overlong_english_label_fails(self):
        body = ROLE_BASE + "\n【≤8 词音色速览标签】" + OVERLONG_LABEL + "\n"
        code, report = _check(body)
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)

    def test_pointer_with_english_description_still_fails_raw(self):
        # 有英文 Voice Description 也救不了中文指针标签行：标签行本身须带标签。
        body = (
            ROLE_BASE + "\nVoice Description: A female voice, medium pitch, soft and gentle.\n"
            + _VOICE_PLACEHOLDER + "\n"
        )
        code, report = _check(body)
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)
        patched = _patch_asset_block(body, kind="角色")
        self.assertNotIn(_VOICE_PLACEHOLDER, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)
        self.assertIn("female", patched)

    def test_missing_voice_entirely_fails_with_actionable_message(self):
        code, report = _check(ROLE_BASE)
        self.assertNotEqual(code, 0)
        lines = _voice_fail_lines(report)
        self.assertTrue(lines, report)
        # 修复链路契约：「」里是合规整行，fill_block_gaps 原样插入即过检。
        self.assertIn(
            "「【≤8 词音色速览标签】图底唯一入图文字（英文 ≤8 词）：medium pitch, natural voice」",
            lines[0],
        )


class PatchUpgradeTest(unittest.TestCase):
    """补丁在首检前把不合规标签行补成程序标签行（幂等）。"""

    def test_patch_upgrades_bare_marker(self):
        body = ROLE_BASE + "\n≤8 词音色速览标签\n"
        patched = _patch_asset_block(body, kind="角色")
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)
        self.assertEqual(_patch_asset_block(patched, kind="角色"), patched)

    def test_patch_upgrades_overlong_label(self):
        body = ROLE_BASE + "\n【≤8 词音色速览标签】" + OVERLONG_LABEL + "\n"
        patched = _patch_asset_block(body, kind="角色")
        code, report = _check(patched)
        self.assertEqual(code, 0, report)
        self.assertEqual(_patch_asset_block(patched, kind="角色"), patched)

    def test_patch_idempotent_for_pointer_and_chinese_payload(self):
        for body in (
            ROLE_BASE + "\n" + _VOICE_PLACEHOLDER + "\n",
            ROLE_BASE + "\n音色速览：低沉沙哑\n",
        ):
            once = _patch_asset_block(body, kind="角色")
            twice = _patch_asset_block(once, kind="角色")
            self.assertEqual(once, twice, body)
            code, report = _check(once)
            self.assertEqual(code, 0, report)

    def test_gap_fill_alone_inserts_a_real_label_and_passes(self):
        # 修复链路根治：fill_block_gaps 现在插入的是合规整行（真实英文标签），
        # 不再插裸字段名 → 本地短语修补独立过检，无需叫模型（既有契约）。
        filled = fill_block_gaps(ROLE_BASE)
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, filled)
        code, report = _check(filled)
        self.assertEqual(code, 0, report)
        patched = _patch_asset_block(filled, kind="角色")
        self.assertEqual(patched, filled)  # 已合规，补丁不再加行（幂等）

    def test_pointer_block_offers_compliant_line_insert_not_chinese_phrase(self):
        # 修复按钮给的插入短语是合规整行（真实英文标签），本地插入即过检，
        # 不插中文短语兜圈；模型改写仍是备选。
        body = ROLE_BASE + "\n" + _VOICE_PLACEHOLDER + "\n"
        labels = direction_labels(body)
        self.assertIn("补上「" + _VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL + "」", labels)
        self.assertIn("交给模型改这一块", labels)
        filled = fill_block_gaps(body)
        code, report = _check(filled)
        self.assertEqual(code, 0, report)


class RealSampleTest(unittest.TestCase):
    """真实样本 output/real-flow-check/58a8ad3c2c77/asset.md（菜花块）。

    盘上样本是补丁前草稿：菜花块带中文指针句 → 硬机检必须 FAIL；
    经过程序补丁（agent-a 原位替换 + 兜底英文标签）后必须 PASS。
    """

    @unittest.skipUnless(SAMPLE.is_file(), "真实样本不在工作区")
    def test_real_sample_raw_fails_patched_passes(self):
        raw = SAMPLE.read_text(encoding="utf-8")
        self.assertIn(_VOICE_PLACEHOLDER, raw)
        code, report = _check(raw)
        self.assertNotEqual(code, 0)
        self.assertTrue(_voice_fail_lines(report), report)

        patched = patch_asset_phrases(
            raw, classify=lambda pieces: ["角色", "场景母版", "九宫格"][: len(pieces)]
        )
        self.assertNotIn(_VOICE_PLACEHOLDER, patched)
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, patched)
        code, report = _check(patched)
        self.assertEqual(code, 0, report)


class CheckerHelperTest(unittest.TestCase):
    """标签行提取与判定的单元契约（与 stage_runner 镜像同源）。"""

    def test_payload_extraction(self):
        checker = _checker()
        self.assertEqual(
            checker.voice_label_payload(_VOICE_LABEL_HEAD + "medium pitch, natural voice"),
            "medium pitch, natural voice",
        )
        self.assertEqual(
            checker.voice_label_payload("【≤8 词音色速览标签】deep, gravelly voice"),
            "deep, gravelly voice",
        )
        self.assertEqual(
            checker.voice_label_payload("Voice Description Label: soft female voice"),
            "soft female voice",
        )
        self.assertEqual(
            checker.voice_label_payload(_VOICE_PLACEHOLDER),
            "沿用本块已写的音色描述。",
        )
        self.assertEqual(checker.voice_label_payload("≤8 词音色速览标签"), "")
        self.assertIsNone(checker.voice_label_payload("格1：正面。"))
        self.assertIsNone(checker.voice_label_payload("≤8 词"))

    def test_is_real_voice_label(self):
        checker = _checker()
        self.assertTrue(checker.is_real_voice_label("medium pitch, natural voice"))
        self.assertTrue(checker.is_real_voice_label("soft"))
        self.assertTrue(checker.is_real_voice_label("deep, gravelly, feigned-weak voice"))
        self.assertTrue(checker.is_real_voice_label("deep voice（低沉）"))  # 保守：混排也认
        self.assertFalse(checker.is_real_voice_label("沿用本块已写的音色描述。"))
        self.assertFalse(checker.is_real_voice_label(""))
        self.assertFalse(checker.is_real_voice_label(OVERLONG_LABEL))


class FigureRepairNormalizationTest(unittest.TestCase):
    """AL-2 回归：figure_repair/shrink 路径首检前也做音色标签程序化补齐。

    execute 在 figure_repair 时跳过整份 patch_asset_phrases，kept 块里的
    裸标记「≤8 词音色速览标签」曾被 A4 硬机检判 FAIL → 触发模型修补，
    打破「程序化删块/重写后零模型调用过门」契约（test_asset_gate_escape）。
    现在 _normalize_role_voice_labels 只补角色块音色行（规则分类、零 LLM）。
    """

    def test_normalizer_upgrades_bare_marker_and_is_idempotent(self):
        body = ROLE_BASE + "\n≤8 词音色速览标签\n"
        normalized = _normalize_role_voice_labels(body)
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, normalized)
        code, report = _check(normalized)
        self.assertEqual(code, 0, report)
        self.assertEqual(_normalize_role_voice_labels(normalized), normalized)

    def test_normalizer_replaces_pointer_in_place(self):
        body = ROLE_BASE + "\n" + _VOICE_PLACEHOLDER + "\n"
        normalized = _normalize_role_voice_labels(body)
        self.assertNotIn(_VOICE_PLACEHOLDER, normalized)
        self.assertEqual(normalized.count(_VOICE_LABEL_HEAD), 1)
        code, report = _check(normalized)
        self.assertEqual(code, 0, report)

    def test_normalizer_leaves_valid_role_and_prop_blocks_untouched(self):
        role = ROLE_BASE + "\n" + _VOICE_LABEL_HEAD + "deep, gravelly voice\n"
        prop = (
            "#### 图2 · 滴眼液（道具）\n道具设定图\n16:9\n全图共 4 格\n"
            "正面视图\n45° 侧视图\n顶部俯视图\n关键细节特写\n禁止手持，不出现手。\n"
        )
        text = role + "\n" + prop
        self.assertEqual(_normalize_role_voice_labels(text), text)

    def test_shrink_passes_the_gate_without_a_model_call(self):
        # 复刻 AL-2 契约：骨架收缩程序化删块后，资产门零模型调用通过。
        script = "# 第001集｜皮肤卫士\n\n出场：女主、小怪兽\n\n▲ 女主坐在床边。\n"
        assets = "\n\n".join(
            _bare_role_block(n, t) for n, t in ((1, "女主"), (2, "小怪兽"), (3, "旧角色"))
        ) + "\n"
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text(script, encoding="utf-8")
        (internal / "assets.md").write_text(assets, encoding="utf-8")
        report = "自增图号：图3 不在骨架里"
        project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "brief": "女主手臂很痒。",
            "progress": {"pipeline": {
                "current": "asset", "accepted": ["script"], "action": "rewrite",
                "passed": False, "only": "", "repair": report, "report": report,
                "repairs": 0,
            }},
        }
        locks = {
            "track": "1", "source": "1", "model": "h3", "aspect": "16:9",
            "duration_seconds": 15, "material_mode": "M1",
        }
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": assets}

        outcome = execute(project, folder, locks, writer, lambda *a, **k: "pack")
        self.assertEqual(calls, [])
        pipeline = outcome["progress"]["pipeline"]
        self.assertTrue(pipeline["passed"], pipeline.get("report"))
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("图1 · 女主", stored)
        self.assertIn("图2 · 小怪兽", stored)
        self.assertNotIn("图3", stored)
        self.assertNotIn("旧角色", stored)
        # kept 块的裸标记已被程序补成真实英文标签行。
        self.assertIn(_VOICE_LABEL_HEAD + _VOICE_FALLBACK_LABEL, stored)
        archives = list((folder / "history").glob("*-asset-skeleton-shrink"))
        self.assertEqual(len(archives), 1)
        manifest = json.loads((archives[0] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["reason"], "asset-skeleton-shrink")


def _bare_role_block(number, title):
    # 与 test_asset_gate_escape._role_block 同形：裸标记行，无英文 payload。
    return "\n".join(
        (
            "#### 图%d · %s（角色）" % (number, title),
            "种类：角色",
            "格位：四格",
            "16:9",
            "全图共 4 格",
            "五官 10 项锁定",
            "声纹",
            "≤8 词音色速览标签",
            "fifth panel",
            "different face",
            "格1：正面。",
            "格2：侧面。",
            "格3：背面。",
            "格4：特写。",
        )
    )


class FallbackCoverageTest(unittest.TestCase):
    """兜底改进：扩大中文映射后更少落中性兜底；无音色时仍中性英文兜底。"""

    def test_expanded_chinese_mapping(self):
        label = _voice_label_from_block("音色：磁性烟嗓，沧桑男声。")
        for word in ("resonant", "gravelly", "aged", "male"):
            self.assertIn(word, label)
        self.assertNotEqual(label, _VOICE_FALLBACK_LABEL)

    def test_neutral_fallback_when_no_voice_description(self):
        self.assertEqual(_voice_label_from_block("格1：一只猫。"), _VOICE_FALLBACK_LABEL)
        self.assertEqual(
            _voice_label_from_block("图底声纹锚：波形非文字。"), _VOICE_FALLBACK_LABEL
        )


if __name__ == "__main__":
    unittest.main()
