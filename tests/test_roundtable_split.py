"""SK-03 A: roundtable-review.md 按消费步骤拆分挂载的契约测试。

拆分边界（2026-11-28）：
- roundtable-review-protocol.md = 原文第 1–499 行：标题/banner/引言 + 第一部分
  §1.1–1.11（五席/权重/评分/硬门/市场基准/BATCH_REVIEW_MANIFEST/防捧杀）。
- roundtable-review.md = 原文第 500–932 行：§1.12 台词七维诊断 + 第二三四部分
  写稿规则。§1.12 留在写稿侧，因为同包的 dialogue-naturalization.md §0.2 两次
  交叉引用它（dialogue-doctor-7d.md + roundtable-review.md §1.12）。

挂载契约：
- suite script 协作写稿（SCRIPT_FILES）只挂 roundtable-review.md（写稿侧），
  不挂审核机制；路径保持不变（end/stage_runner._SCRIPT_CHAIN 与既有测试钉住它）。
- script_step_pack("6") 剧本审核步仍挂全文：protocol + 写稿侧拼接 == 拆分前原文。

运行：.venv-review/bin/python -m unittest tests.test_roundtable_split
"""

import hashlib
import unittest
from pathlib import Path

from AI.skills.registry import (
    SCRIPT_FILES,
    load_skill_pack,
    merge_prompt,
    script_step_pack,
    suite_files,
    suite_original,
    suite_prompt_chars,
)

REFERENCES = (
    Path(__file__).resolve().parents[1]
    / "AI" / "skills" / "manju-laoli-skill" / "sd-script-engine" / "references"
)
PROTOCOL = "sd-script-engine/references/roundtable-review-protocol.md"
WRITING = "sd-script-engine/references/roundtable-review.md"

# 拆分前原文（26,679 字符）的指纹与规模，钉住「拆分不丢字」。
ORIGINAL_CHARS = 26679
ORIGINAL_SHA256 = "41282cb61d4fa19b07d7f1d262cfc795091d7af41ea9ed49236e5e439172fc3d"
BANNER = "> 精编自《灵境AI剧本改编 skill》（6阶段编剧链）"

# 审核机制标记：只允许出现在 protocol / step6 全文，不允许出现在 script 包。
MECHANISM_MARKERS = (
    "# 第一部分 · 五席圆桌审核制",
    "## 1.3 固定五席",
    "## 1.6 评分、等级与返修门禁",
    "### 席位权重与综合分",
    "## 1.7 市场基准",
    "### BATCH_REVIEW_MANIFEST 合同",
    "## 1.11 防捧杀硬规则与「会诊一致度过高」警报",
)
# 写稿侧标记：script 包与 step6 全文都必须有。
WRITING_MARKERS = (
    "## 1.12 台词七维诊断框架",
    "# 第二部分 · 叙事连续性与反碎片化",
    "# 第三部分 · 单集独立开场与相邻集过桥契约",
    "# 第四部分 · 全上下文深读与权威顺序",
    "## 2.11 锁稿质量合同",
    "## 3.5 结构化合同",
    "## 4.1 固定阅读顺序",
)
# 原文全部 ## 级章节（34 个），拆分后两份文件合计必须恰好各出现一次。
SECTION_HEADINGS = (
    ["## 1.%d " % i for i in range(1, 13)]
    + ["## 2.%d " % i for i in range(1, 13)]
    + ["## 3.%d " % i for i in range(1, 7)]
    + ["## 4.%d " % i for i in range(1, 5)]
)


def _read(relative):
    return (REFERENCES.parent.parent / relative).read_text(encoding="utf-8")


class ScriptSuiteMountContract(unittest.TestCase):
    def test_script_pack_mounts_writing_side_only(self):
        files = suite_files("script", "任务：剧本")
        self.assertEqual(list(SCRIPT_FILES), files)
        self.assertIn(WRITING, files)
        self.assertNotIn(PROTOCOL, files)
        body = suite_original(WRITING)
        for marker in MECHANISM_MARKERS:
            self.assertNotIn(marker, body)
        for marker in WRITING_MARKERS:
            self.assertIn(marker, body)

    def test_script_pack_chars_drop_by_the_protocol_size(self):
        stats = suite_prompt_chars("script", "")
        files = suite_files("script", "")
        self.assertEqual(
            stats["skill_chars"],
            sum(len(suite_original(relative)) for relative in files),
        )
        # 基线 42,816（2026-12 加入 opening-hook 字段/参考后重测；原 42,014/42,678）；
        # 审核机制 ~13,000 字符不再进 script 包。契约是"降幅≈协议体积"，基线随技能增长更新。
        self.assertLessEqual(stats["skill_chars"], 42816 - 13000)
        # 降幅恰来自 roundtable 拆分（其余文件的小幅编辑不影响该契约）；
        # step6 以 "\n\n" 拼接两份，拼接完整性另由 sha256 测试钉住。
        self.assertEqual(
            len(suite_original(WRITING)) + len(suite_original(PROTOCOL)) + 2,
            ORIGINAL_CHARS,
        )

    def test_merge_shape_still_places_roundtable_notes_in_internal(self):
        prompt = merge_prompt("script", "任务：剧本")
        self.assertIn("圆桌意见放在 internal", prompt)
        # merge 短指令不依赖审核机制格式：无席位/评分/MANIFEST 字样。
        self.assertNotIn("BATCH_REVIEW_MANIFEST", prompt)
        self.assertNotIn("席位权重", prompt)


class StepSixFullTextContract(unittest.TestCase):
    def test_step_six_still_mounts_the_whole_original(self):
        pack = script_step_pack("6")
        self.assertTrue(pack.startswith("# 五席圆桌审核制与叙事连续性"))
        for marker in MECHANISM_MARKERS + WRITING_MARKERS:
            self.assertIn(marker, pack)
        self.assertEqual(pack, _read(PROTOCOL).strip() + "\n\n" + _read(WRITING).strip())

    def test_step_six_via_brief_and_repair(self):
        self.assertEqual(load_skill_pack(context="剧本步：6", stage="P1"), script_step_pack("6"))
        repaired = script_step_pack("6", repair=True)
        self.assertNotIn(BANNER, repaired)
        self.assertIn("# 第一部分 · 五席圆桌审核制", repaired)
        self.assertIn("# 第四部分 · 全上下文深读与权威顺序", repaired)


class SplitIntegrity(unittest.TestCase):
    def test_parts_concatenate_to_the_original(self):
        protocol = _read(PROTOCOL).strip()
        writing = _read(WRITING).strip()
        rebuilt = protocol + "\n\n" + writing
        self.assertEqual(len(rebuilt), ORIGINAL_CHARS)
        self.assertEqual(
            hashlib.sha256(rebuilt.encode("utf-8")).hexdigest(),
            ORIGINAL_SHA256,
        )

    def test_split_boundary_is_clean(self):
        protocol = _read(PROTOCOL).strip()
        writing = _read(WRITING).strip()
        # protocol 收在 §1.11.4 末行；写稿侧从 §1.12 起，第二三四部分齐全。
        self.assertTrue(protocol.endswith("是否已记录处理？"))
        self.assertTrue(writing.startswith("## 1.12 台词七维诊断框架"))
        self.assertIn(BANNER, protocol)
        self.assertNotIn(BANNER, writing)

    def test_every_section_survives_exactly_once(self):
        combined = _read(PROTOCOL) + "\n" + _read(WRITING)
        for heading in SECTION_HEADINGS:
            matches = [line for line in combined.splitlines() if line.startswith(heading)]
            self.assertEqual(len(matches), 1, heading)
        for part in (
            "# 第一部分 · 五席圆桌审核制",
            "# 第二部分 · 叙事连续性与反碎片化",
            "# 第三部分 · 单集独立开场与相邻集过桥契约",
            "# 第四部分 · 全上下文深读与权威顺序",
        ):
            self.assertEqual(combined.splitlines().count(part), 1, part)


if __name__ == "__main__":
    unittest.main()