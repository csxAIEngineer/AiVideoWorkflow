"""B (enforce early): cast consistency is caught at the SCRIPT gate, not asset.

Case 2f666ecb4f77 slipped through the script gate because ``cast_names`` kept the
literal 「无」 as a name, so the 「场次缺出场」 rule never fired; the empty cast only
exploded later at the asset gate where repair cannot add characters. These tests
pin that an empty cast with character dialogue (or mixed with a casted scene) now
fails the script machine check, while a genuinely character-less scenery film
(A') still passes.

    python3 -m unittest tests.test_script_cast_gate
"""

import unittest
from pathlib import Path

from Agents.workers.script_skeleton import script_skeleton, script_skeleton_failures

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "silvroad_2f666ecb4f77_no_cast.md"

DIALOGUE_NO_CAST = """# 第001集｜丢角色

- DURATION_TARGET：60 秒

## EP001-SC01｜内·卧室·日（0s - 15s）

出场：无

▲ 女主坐在床边，手臂上冒出红色小怪兽。

女主：好痒……根本停不下来！

## EP001-SC02｜内·卧室·日（15s - 60s）

出场：无

▲ 女主撞倒药膏管。

女主：别慌，我来平复局面。
"""

MIXED_CAST = """# 第001集｜混合

- DURATION_TARGET：60 秒

## EP001-SC01｜内·卧室·日（0s - 15s）

出场：女主

▲ 女主坐在床边。

女主：好痒……

## EP001-SC02｜内·卧室·日（15s - 60s）

出场：无

▲ 空镜，药膏管滚落。
"""


def _errors(script):
    return script_skeleton_failures(script, script_skeleton({"locks": {}, "draft": ""}))


class ScriptGateCastTest(unittest.TestCase):
    def test_empty_cast_with_character_dialogue_fails_at_script_gate(self):
        errors = _errors(DIALOGUE_NO_CAST)
        self.assertTrue(any("场次缺出场" in e for e in errors), errors)

    def test_characterless_scenery_fixture_passes_script_gate(self):
        errors = _errors(FIXTURE.read_text(encoding="utf-8"))
        self.assertFalse(any("场次缺出场" in e for e in errors), errors)

    def test_mixed_cast_empty_scene_fails_at_script_gate(self):
        errors = _errors(MIXED_CAST)
        missing = [e for e in errors if "场次缺出场" in e]
        self.assertTrue(missing, errors)
        self.assertTrue(any("SC02" in e for e in missing), missing)

    def test_absent_marker_alone_is_not_a_cast_name(self):
        # 「出场：无」 with only narration is a scenery film, not a cast of 「无」.
        errors = _errors(FIXTURE.read_text(encoding="utf-8"))
        self.assertFalse(any("无" in e and "说话人" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
