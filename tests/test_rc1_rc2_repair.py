"""RC1 + RC2: repair-deadlock root causes.

RC1 (upload wiring taxonomy): the binding note only routed 产品→道具 and
人物→角色, so an animal / creature upload (cat = 菜花, case 58a8ad3c2c77) had no
legal target and the upload-coverage gate was unsatisfiable -> repair deadlock.
The note must also route animal / non-human characters to their character asset.

RC2 (repair information flow): when the semantic review failed it OVERWROTE
pipeline["repair"] (which carried the machine-check failures: duration lock,
missing cast), so the repair brief said "only fix named items" but never named
the machine items -> they could never be repaired (case 962f81776136). The
semantic failure must COMBINE with the existing machine repair, not replace it.

    python3 -m unittest tests.test_rc1_rc2_repair
"""

import json
import tempfile
import unittest
from pathlib import Path

from end.intake import upload_binding_note
from end.script_review import apply_script_review_gate


class RC1UploadWiringTest(unittest.TestCase):
    def test_binding_note_routes_animal_character_to_character_asset(self):
        note = upload_binding_note([{"id": "U1", "title": "菜花"}])
        self.assertIn("动物", note)
        self.assertIn("拟人化", note)
        self.assertIn("角色资产的 references", note)

    def test_product_clause_still_forbids_character_slot_for_products(self):
        note = upload_binding_note([{"id": "U1", "title": "凝胶"}])
        self.assertIn("不要写进角色图", note)


class RC2RepairCombinesTest(unittest.TestCase):
    def test_semantic_failure_keeps_machine_check_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = (
                "# 第001集｜测试\n\n## EP001-SC01｜内·卧室·日（0s - 60s）\n\n"
                "出场：女主\n\n女主：好痒。\n"
            )
            (folder / "_内部_").mkdir(parents=True, exist_ok=True)
            (folder / "_内部_" / "剧本.md").write_text(script, encoding="utf-8")
            spec = {"script": script}
            (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            machine = "场次时段合计是 75 秒，锁定为 60 秒；场次缺出场：EP001-SC04 必须有「出场：」"
            outcome = {
                "progress": {"pipeline": {"repair": machine, "report": machine}},
                "message": {},
            }
            prepared = {"status": "failed", "reason": "[阻断] EP001-SC02 · causal · 语义矛盾X"}
            result = apply_script_review_gate(folder, spec, {}, "", outcome, prepared=prepared)
            repair = result["progress"]["pipeline"]["repair"]
            self.assertIn("75 秒", repair)
            self.assertIn("场次缺出场", repair)
            self.assertIn("语义矛盾X", repair)

    def test_semantic_failure_without_machine_repair_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            script = "# 第001集｜测试\n\n## EP001-SC01｜内·卧室·日（0s - 60s）\n\n出场：女主\n\n女主：好痒。\n"
            (folder / "_内部_").mkdir(parents=True, exist_ok=True)
            (folder / "_内部_" / "剧本.md").write_text(script, encoding="utf-8")
            spec = {"script": script}
            outcome = {"progress": {"pipeline": {}}, "message": {}}
            prepared = {"status": "failed", "reason": "[阻断] 语义Y"}
            result = apply_script_review_gate(folder, spec, {}, "", outcome, prepared=prepared)
            self.assertEqual(result["progress"]["pipeline"]["repair"], "[阻断] 语义Y")


if __name__ == "__main__":
    unittest.main()
