"""#5 upload reference coverage: every uploaded still must hang on a generated asset.

The brief enrichment promises 每张上传图都要被一张要生成的资产引用. The asset gate
must fail when an upload is referenced neither by the draft nor by spec.assets.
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


class CoverageHelperTest(unittest.TestCase):
    def test_no_uploads_is_never_checked(self):
        self.assertEqual(uncovered_upload_refs(DRAFT, []), [])
        self.assertEqual(uncovered_upload_refs("", None), [])
        self.assertEqual(uncovered_upload_claim(DRAFT, []), "")

    def test_unreferenced_upload_is_listed_with_title(self):
        self.assertEqual(uncovered_upload_refs(DRAFT, [U1]), ["U1"])
        claim = uncovered_upload_claim(DRAFT, [U1])
        self.assertIn("U1", claim)
        self.assertIn("菜花", claim)
        self.assertIn("references", claim)

    def test_draft_citation_covers_the_upload(self):
        self.assertEqual(uncovered_upload_refs(DRAFT + "参考图：U1\n", [U1]), [])
        # A citation glued to Chinese prose still covers the upload.
        self.assertEqual(uncovered_upload_refs("参考U1", [U1]), [])

    def test_spec_references_cover_the_upload(self):
        assets = [{"id": "图1", "title": "菜花（角色）", "references": ["U1"]}]
        self.assertEqual(uncovered_upload_refs(DRAFT, [U1], assets=assets), [])

    def test_depends_on_and_standin_cover_the_upload(self):
        # bind_upload_references turns both into a generated asset's reference.
        self.assertEqual(
            uncovered_upload_refs(DRAFT, [U1], assets=[{"id": "图2", "depends_on": "U1"}]),
            [],
        )
        self.assertEqual(
            uncovered_upload_refs(DRAFT, [U1], assets=[{"id": "U1", "title": "菜花"}]),
            [],
        )

    def test_longer_token_does_not_cover_a_shorter_id(self):
        self.assertEqual(uncovered_upload_refs("参考图：U10", [U1]), ["U1"])
        self.assertEqual(uncovered_upload_refs("AU1", [U1]), ["U1"])

    def test_each_upload_is_checked_separately(self):
        assets = [{"id": "图1", "references": ["U2"]}]
        self.assertEqual(uncovered_upload_refs(DRAFT, [U1, U2], assets=assets), ["U1"])
        # issue #5：覆盖收紧到引用语义位置。裸 prose id（旧 "U2"）不再算覆盖，
        # 改用合法引用 "参考U2" 保留本断言原意（U2 被引用→覆盖，U1 未引用→缺挂）。
        self.assertEqual(uncovered_upload_refs(DRAFT + "参考U2", [U1, U2]), ["U1"])


class AssetGateCoverageTest(unittest.TestCase):
    def test_gate_fails_when_an_upload_is_not_referenced(self):
        folder = _folder(
            items=[U1],
            assets=[{"id": "图1", "title": "菜花（角色）", "references": []}],
        )
        ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertFalse(ok)
        self.assertIn("U1", report)
        self.assertIn("菜花", report)
        self.assertIn("references", report)

    def test_gate_fails_in_m1_too_when_uploads_exist(self):
        folder = _folder(items=[U1])
        ok, report = check_stage(folder, "asset", {"material_mode": "M1"})
        self.assertFalse(ok)
        self.assertIn("U1", report)

    def test_gate_passes_when_the_draft_cites_the_upload(self):
        folder = _folder(items=[U1], draft=DRAFT + "参考图：U1\n")
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertTrue(ok, report)

    def test_gate_passes_when_spec_references_cover_the_upload(self):
        folder = _folder(items=[U1], assets=[{"id": "图1", "references": ["U1"]}])
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M2"})
        self.assertTrue(ok, report)

    def test_gate_without_uploads_does_not_check_coverage(self):
        folder = _folder(items=None)
        first, second = _pass_downstream()
        with first, second:
            ok, report = check_stage(folder, "asset", {"material_mode": "M1"})
        self.assertTrue(ok, report)


class RealSampleCoverageTest(unittest.TestCase):
    def test_real_sample_upload_is_uncovered(self):
        if not (REAL / "intake.json").is_file() or not (REAL / "asset.md").is_file():
            self.skipTest("real-flow sample not present")
        from end.intake import load_intake

        items = load_intake(REAL)
        text = (REAL / "asset.md").read_text(encoding="utf-8")
        spec = json.loads((REAL / "spec.json").read_text(encoding="utf-8"))
        self.assertEqual(
            uncovered_upload_refs(text, items, assets=spec.get("assets")), ["U1"]
        )


if __name__ == "__main__":
    unittest.main()
