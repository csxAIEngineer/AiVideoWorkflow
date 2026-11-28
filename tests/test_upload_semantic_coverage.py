"""#5 residual：上传参考覆盖收紧到「引用语义位置」。

uncovered_upload_refs 旧口径把资产稿任意位置出现的 U\\d+ 都算覆盖（偏宽）。
收紧后：只有引用行（含 参考/引用/reference）或「图N（…）」资产关联括号里的 id
才算文本覆盖；无关 prose 里的孤立 id 不算。spec.assets.references/depends_on/
stand-in 硬挂仍算覆盖，bind_upload_references 出图兜底不变。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end.gates import uncovered_upload_claim, uncovered_upload_refs
from end.stage_gates import check_stage

ROOT = Path(__file__).resolve().parents[1]
REAL = ROOT / "output" / "real-flow-check" / "58a8ad3c2c77"

U1 = {"id": "U1", "title": "菜花", "narration": "", "reading": "主体种类：猫。"}
U2 = {"id": "U2", "title": "药盒", "narration": "", "reading": "主体种类：产品。"}

DRAFT = "#### 图1 · 菜花（角色）\n种类：角色\n格位：四格\n格1：猫的面部特写。\n"


def _folder(items=None, draft=DRAFT, assets=None):
    folder = Path(tempfile.mkdtemp())
    internal = folder / "_内部_"
    internal.mkdir()
    (internal / "assets.md").write_text(draft, encoding="utf-8")
    (internal / "剧本.md").write_text(
        "## EP001-SC01｜内·卧室·日\n\n出场：菜花\n", encoding="utf-8"
    )
    if items is not None:
        (folder / "intake.json").write_text(
            json.dumps(items, ensure_ascii=False), encoding="utf-8"
        )
    if assets is not None:
        (folder / "spec.json").write_text(
            json.dumps({"assets": assets}, ensure_ascii=False), encoding="utf-8"
        )
    return folder


def _pass_downstream():
    return (
        patch("end.stage_gates.check_asset_blocks", return_value=(0, "")),
        patch("Agents.workers.asset_skeleton.asset_skeleton_failures", return_value=[]),
    )


class ProseOnlyIdIsUncoveredTest(unittest.TestCase):
    """无关 prose 里的孤立 id 不算覆盖 → 缺挂。"""

    def test_upload_material_prose_is_uncovered(self):
        self.assertEqual(
            uncovered_upload_refs(DRAFT + "上传素材U1的特征很明显\n", [U1]), ["U1"]
        )

    def test_bare_id_line_is_uncovered(self):
        self.assertEqual(uncovered_upload_refs(DRAFT + "U1\n", [U1]), ["U1"])

    def test_id_in_sentence_is_uncovered(self):
        for prose in ("U1是一只猫\n", "主角拿着U1\n", "画面里出现了U1\n"):
            self.assertEqual(uncovered_upload_refs(DRAFT + prose, [U1]), ["U1"], prose)

    def test_id_outside_association_parens_is_uncovered(self):
        # 图N（…）关联行，但 id 在括号外的 prose 部分 → 不算覆盖。
        self.assertEqual(
            uncovered_upload_refs(DRAFT + "图1（菜花）顺便提到U1\n", [U1]), ["U1"]
        )

    def test_claim_lists_uncovered_upload(self):
        claim = uncovered_upload_claim(DRAFT + "上传素材U1\n", [U1])
        self.assertIn("U1", claim)
        self.assertIn("菜花", claim)
        self.assertIn("references", claim)


class SemanticReferenceCoversTest(unittest.TestCase):
    """引用语义位置仍算覆盖 → PASS。"""

    def test_reference_keyword_lines_cover(self):
        for line in (
            "参考图：U1\n",
            "参考U1",
            "引用U1\n",
            "reference: U1\n",
            "REFERENCE U1\n",
            "参考素材引用:图1（菜花，U1）\n",
        ):
            self.assertEqual(uncovered_upload_refs(DRAFT + line, [U1]), [], line)

    def test_asset_association_parens_cover(self):
        for line in (
            "图1（角色：菜花，U1）\n",
            "图6（药盒 U1）\n",
            "图1（U1）\n",
            "图6(药盒 U1)\n",
            "图1（参考U1）\n",
        ):
            self.assertEqual(uncovered_upload_refs(DRAFT + line, [U1]), [], line)

    def test_multiple_associations_cover_only_named_id(self):
        self.assertEqual(
            uncovered_upload_refs(DRAFT + "图1（菜花）、图2（U2）\n", [U1, U2]), ["U1"]
        )

    def test_spec_references_cover(self):
        assets = [{"id": "图1", "title": "菜花（角色）", "references": ["U1"]}]
        self.assertEqual(uncovered_upload_refs(DRAFT, [U1], assets=assets), [])

    def test_spec_references_dict_form_covers(self):
        assets = [{"id": "图1", "references": [{"id": "U1"}]}]
        self.assertEqual(uncovered_upload_refs(DRAFT, [U1], assets=assets), [])

    def test_depends_on_and_standin_cover(self):
        self.assertEqual(
            uncovered_upload_refs(DRAFT, [U1], assets=[{"id": "图2", "depends_on": "U1"}]),
            [],
        )
        self.assertEqual(
            uncovered_upload_refs(DRAFT, [U1], assets=[{"id": "U1", "title": "菜花"}]),
            [],
        )


class TokenBoundaryTest(unittest.TestCase):
    def test_longer_token_does_not_cover_shorter_id(self):
        self.assertEqual(uncovered_upload_refs(DRAFT + "参考图：U10\n", [U1]), ["U1"])
        self.assertEqual(uncovered_upload_refs(DRAFT + "图1（U10）\n", [U1]), ["U1"])

    def test_glued_latin_prefix_does_not_cover(self):
        self.assertEqual(uncovered_upload_refs(DRAFT + "参考AU1\n", [U1]), ["U1"])

    def test_each_upload_checked_separately(self):
        self.assertEqual(uncovered_upload_refs(DRAFT + "参考U2\n", [U1, U2]), ["U1"])

    def test_mixed_prose_and_reference_on_separate_lines(self):
        text = DRAFT + "U1是猫。\n参考图：U2\n"
        self.assertEqual(uncovered_upload_refs(text, [U1, U2]), ["U1"])

    def test_no_uploads_never_checked(self):
        self.assertEqual(uncovered_upload_refs(DRAFT, []), [])
        self.assertEqual(uncovered_upload_refs("", None), [])
        self.assertEqual(uncovered_upload_claim(DRAFT, []), "")


class AssetGateSemanticCoverageTest(unittest.TestCase):
    def test_gate_fails_on_prose_only_id(self):
        folder = _folder(
            items=[U1],
            draft=DRAFT + "上传素材U1的特征很明显\n",
            assets=[{"id": "图1", "title": "菜花（角色）", "references": []}],
        )
        ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertFalse(ok)
        self.assertIn("U1", report)
        self.assertIn("references", report)

    def test_gate_passes_on_reference_line(self):
        folder = _folder(items=[U1], draft=DRAFT + "参考图：U1\n")
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertTrue(ok, report)

    def test_gate_passes_on_asset_association(self):
        folder = _folder(items=[U1], draft=DRAFT + "图6（道具：药盒 U1）\n")
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertTrue(ok, report)

    def test_gate_passes_on_spec_references(self):
        folder = _folder(items=[U1], assets=[{"id": "图1", "references": ["U1"]}])
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertTrue(ok, report)


class RealSampleSemanticCoverageTest(unittest.TestCase):
    def test_real_sample_upload_still_uncovered(self):
        if not (REAL / "intake.json").is_file() or not (REAL / "asset.md").is_file():
            self.skipTest("real-flow sample not present")
        from end.intake import load_intake

        items = load_intake(REAL)
        text = (REAL / "asset.md").read_text(encoding="utf-8")
        spec = json.loads((REAL / "spec.json").read_text(encoding="utf-8"))
        self.assertEqual(
            uncovered_upload_refs(text, items, assets=spec.get("assets")), ["U1"]
        )

    def test_real_sample_covered_once_reference_added(self):
        if not (REAL / "intake.json").is_file() or not (REAL / "asset.md").is_file():
            self.skipTest("real-flow sample not present")
        from end.intake import load_intake

        items = load_intake(REAL)
        text = (REAL / "asset.md").read_text(encoding="utf-8")
        spec = json.loads((REAL / "spec.json").read_text(encoding="utf-8"))
        self.assertEqual(
            uncovered_upload_refs(text + "\n参考图：U1\n", items, assets=spec.get("assets")),
            [],
        )


if __name__ == "__main__":
    unittest.main()
