"""Extensibility layer P1-P4 contracts.

    python3 -m unittest tests.test_extensibility
"""

import unittest
from pathlib import Path

from extensibility import (
    CAPABILITIES,
    Failure,
    SUBCODES,
    classify_upload_subject,
    compose_repair_brief,
    detect_film_type,
    render_subcode_registry,
    upload_target,
    validate_capabilities,
)

ROOT = Path(__file__).resolve().parents[1]


class FailureContractTest(unittest.TestCase):
    def test_compose_groups_by_owner_and_merges_machine_and_semantic(self):
        fails = [
            Failure("script", "M-1", "时长不符", fix_hint="改场头秒数"),
            Failure("script", "EXT-HOOK-01", "缺钩子"),
            Failure("semantic", "S-1", "因果矛盾"),
        ]
        brief = compose_repair_brief(fails)
        self.assertIn("负责：script", brief)
        self.assertIn("负责：semantic", brief)
        self.assertIn("时长不符", brief)
        self.assertIn("缺钩子", brief)
        self.assertIn("因果矛盾", brief)
        self.assertIn("修订：改场头秒数", brief)

    def test_compose_empty_is_empty(self):
        self.assertEqual(compose_repair_brief([]), "")


class ContentTypeRegistryTest(unittest.TestCase):
    def test_scenery_when_no_cast_no_dialogue(self):
        self.assertEqual(detect_film_type([], [], False), "scenery")

    def test_character_when_dialogue_even_if_cast_dropped(self):
        self.assertEqual(detect_film_type([], [], True), "character")

    def test_animal_upload_wires_to_character(self):
        kind = classify_upload_subject("主体种类：猫。这是一只浅色短毛猫。")
        self.assertEqual(kind, "animal")
        self.assertEqual(upload_target(kind), "character")

    def test_product_upload_wires_to_prop(self):
        self.assertEqual(upload_target(classify_upload_subject("产品包装：凝胶药膏管")), "prop")


class SubcodeSingleSourceTest(unittest.TestCase):
    def test_registry_file_matches_generator(self):
        path = ROOT / "docs" / "subcode-registry-ext.md"
        self.assertEqual(path.read_text(encoding="utf-8"), render_subcode_registry())

    def test_hook_subcode_registered(self):
        self.assertIn("EXT-HOOK-01", SUBCODES)


class CapabilityRegistryTest(unittest.TestCase):
    def test_capabilities_validate(self):
        self.assertEqual(validate_capabilities(), [])

    def test_hook_capability_present(self):
        self.assertIn("opening-hook-10s", CAPABILITIES)


if __name__ == "__main__":
    unittest.main()
