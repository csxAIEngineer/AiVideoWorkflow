"""AR-03 (batch 4): stage_runner split facade contract.

The gate cluster moved to end/stage_gates.py and the stateless craft clusters
to end/stages/{feed_format,voiceover,previs}.py. end/stage_runner.py must stay
a faithful facade:

- every moved symbol is re-exported as the same object;
- symbols patched as "end.stage_runner.X" are still seen by moved code
  (check_feed inside check_stage) and by remaining orchestration (check_stage
  inside the worker checkers);
- the moved pure functions work when imported from their new modules.

Feed duration formatting and voiceover rewriting already have broad coverage
(test_clip_limit, test_feed_packing_plan, test_feed_packing_collapse,
test_duration_choices, test_director_pipeline, test_feed_style_lock, ...);
this file only pins the split contract plus a few direct-module smoke checks.
"""

import ast
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.stage_gates as stage_gates
import end.stage_runner as stage_runner
import end.stages.feed_format as feed_format
import end.stages.previs as previs
import end.stages.voiceover as voiceover

MOVED_MODULES = (stage_gates, feed_format, previs, voiceover)


def _defined_names(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.append(target.id)
    return names


class FacadeReexportTest(unittest.TestCase):
    def test_every_moved_symbol_is_reexported_identically(self):
        for module in MOVED_MODULES:
            for name in _defined_names(module):
                self.assertTrue(
                    hasattr(stage_runner, name),
                    "end.stage_runner lost moved symbol %s (from %s)" % (name, module.__name__),
                )
                self.assertIs(
                    getattr(stage_runner, name),
                    getattr(module, name),
                    "end.stage_runner.%s is not the %s object" % (name, module.__name__),
                )

    def test_server_private_gate_imports_still_resolve(self):
        # end/server.py imports these four from end.stage_runner directly.
        from end.stage_runner import _GATE_LABEL, _GATE_PHASE, _PERCENT, _gate_copy

        self.assertIs(_GATE_LABEL, stage_gates._GATE_LABEL)
        self.assertIs(_GATE_PHASE, stage_gates._GATE_PHASE)
        self.assertIs(_PERCENT, stage_gates._PERCENT)
        self.assertIs(_gate_copy, stage_gates._gate_copy)
        self.assertEqual(_GATE_PHASE["feed"], "gate_feed")
        self.assertEqual(_PERCENT["asset"], 46)

    def test_check_feed_stays_importable_from_stage_runner(self):
        from end.gates import check_feed as gates_check_feed
        from end.stage_runner import check_feed

        self.assertIs(check_feed, gates_check_feed)


class PatchPropagationTest(unittest.TestCase):
    def test_check_feed_patch_is_seen_by_moved_check_stage(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "feed.md").write_text(
            "## 【封装单元 1/1】\n"
            "duration: 8\n"
            "subject_definitions:\n"
            "<Subject 1>: a woman.\n"
            "detailed_description:\n"
            "[Shot 1] <Subject 1> stays in the room.\n"
            "overall_soundscape:\n"
            "Room tone.\n"
            "non_diegetic_music:\n"
            "N/A\n",
            encoding="utf-8",
        )
        locks = {"model": "seedance", "material_mode": "M1", "track": "1"}
        with patch("end.stage_runner.check_feed", return_value=(0, "")) as mock:
            stage_gates.check_stage(folder, "feed", locks)
            self.assertTrue(mock.called, "moved check_stage bypassed end.stage_runner.check_feed")
            self.assertEqual(mock.call_args[0][0], internal / "feed.md")
        with patch("end.stage_runner.check_feed", return_value=(0, "")) as mock:
            stage_runner.check_stage(folder, "feed", locks)
            self.assertTrue(mock.called)

    def test_check_stage_patch_is_seen_by_remaining_worker_checker(self):
        folder = Path(tempfile.mkdtemp())
        with patch("end.stage_runner.check_stage", return_value=(True, "")) as mock:
            checker = stage_runner._script_worker_checker(folder, {})
            report = checker("")
        self.assertTrue(report["ok"])
        mock.assert_called_once_with(folder, "script", {}, "")


class MovedPureFunctionTest(unittest.TestCase):
    def test_format_seconds_from_new_module(self):
        self.assertEqual(feed_format.format_seconds(8), "8")
        self.assertEqual(feed_format.format_seconds(7.0), "7")
        self.assertEqual(feed_format.format_seconds(7.5), "7.5")

    def test_previs_is_blank_from_new_module(self):
        self.assertTrue(previs.previs_is_blank(""))
        self.assertTrue(previs.previs_is_blank("   \n"))
        self.assertFalse(previs.previs_is_blank("## 段1\n内容"))
        self.assertFalse(previs.previs_is_blank("第1格：她推门进屋。"))

    def test_coerce_previs_from_new_module(self):
        self.assertEqual(previs.coerce_previs(""), "")
        rendered = previs.coerce_previs("## 段1\n第1格：她推门进屋。")
        self.assertTrue(rendered.startswith("素材形态：M1\n\n"))
        self.assertIn("段1", rendered)

    def test_patch_h3_voiceover_passthrough_from_new_module(self):
        plain = "[Shot 1] <Subject 1> stays in the room."
        self.assertEqual(voiceover.patch_h3_voiceover(plain), plain)

    def test_gate_copy_script_pass_from_new_module(self):
        reply, options = stage_gates._gate_copy("script", True, "")
        self.assertEqual(options, ["继续", "精修"])
        self.assertIn("剧本门", reply)

    def test_gate_result_machine_phase_from_new_module(self):
        outcome = stage_gates.gate_result(
            "asset", False, "缺图2", {"check": "machine", "repairs": 1}
        )
        self.assertEqual(outcome["terminal"], "gate")
        self.assertEqual(outcome["progress"]["phase"], "gate_machine")
        self.assertEqual(outcome["progress"]["percent"], 46)
        self.assertIn("已自动改了1次", outcome["message"]["content"])
        self.assertEqual(outcome["progress"]["pipeline"]["current"], "asset")


if __name__ == "__main__":
    unittest.main()