"""A packed unit speaks the lines of the shots it covers, not templates[index].

Real bug (project 5f651ad3a329): 13 storyboard shots pack into 3 feed units,
but assemble_steps copied dialogue/narration from the shot at the same index.
Unit 2 was handed S02's 「不对劲」 and the video model voiced it in the wrong
clip. These tests pin the aggregation against the same packed groups feed
packing uses.

    .venv-review/bin/python -m pytest tests/test_feed_unit_dialogue.py
"""

import unittest

from end.render.prompts import assign_dialogues
from end.workflow_from_spec import collect_steps

DURATIONS = [6, 6, 6, 6, 4, 4, 4, 5, 5, 4, 4, 3, 3]
LINES = {
    2: "年轻女生（画外音/内心独白）：有点……不对劲。",
    4: "年轻女生（画外音/内心独白）：不敢乱试。",
    7: "年轻女生（画外音/内心独白）：该换思路了。",
    10: "旁白（女声，温柔坚定）：温和对症，科学维稳。",
}
NARRATIONS = {13: "找回你的光。"}


def _shots(with_durations=True):
    rows = []
    for index, seconds in enumerate(DURATIONS, 1):
        row = {
            "id": "S%02d" % index,
            "prompt": "画面 %s" % index,
            "dialogue": LINES.get(index, "无"),
            "narration": NARRATIONS.get(index, "无"),
        }
        if with_durations:
            row["duration"] = seconds
        rows.append(row)
    return rows


def _feed():
    blocks = []
    for index, seconds in enumerate((18, 23, 19), 1):
        blocks.append("\n".join((
            "## 【封装单元 %s/3】" % index,
            "duration: %s" % seconds,
            "detailed_description:",
            "[Shot 1] Unit %s beats." % index,
        )))
    return "\n\n".join(blocks)


def _spec(**extra):
    spec = {"shots": _shots(), "feed": _feed()}
    spec.update(extra)
    return spec


class UnitDialogueTest(unittest.TestCase):
    def test_each_unit_aggregates_the_dialogue_of_its_covered_shots(self):
        _assets, shots = collect_steps(_spec())
        self.assertEqual(len(shots), 3)
        first, second, third = shots
        self.assertEqual(first["dialogue"], LINES[2])
        self.assertEqual(
            second["dialogue"], LINES[4] + "\n" + LINES[7]
        )
        self.assertEqual(third["dialogue"], LINES[10])
        # The misassigned neighbour line must not leak into unit 2.
        self.assertNotIn("不对劲", second["dialogue"])
        self.assertNotIn("不对劲", third["dialogue"])
        self.assertNotIn("不敢乱试", first["dialogue"])

    def test_narration_follows_the_covered_shots_too(self):
        _assets, shots = collect_steps(_spec())
        self.assertEqual(shots[0]["narration"], "")
        self.assertEqual(shots[1]["narration"], "")
        self.assertEqual(shots[2]["narration"], "找回你的光。")

    def test_spoken_lines_land_on_the_unit_that_covers_the_shot(self):
        spec = _spec()
        _assets, shots = collect_steps(spec)
        groups = assign_dialogues(spec, shots)
        spoken = [[item["line"] for item in group] for group in groups]
        self.assertEqual(spoken[0], ["有点……不对劲。"])
        self.assertEqual(spoken[1], ["不敢乱试。", "该换思路了。"])
        self.assertEqual(spoken[2], ["温和对症，科学维稳。"])
        self.assertNotIn("有点……不对劲。", spoken[1])

    def test_bare_no_line_markers_do_not_become_a_neighbours_line(self):
        shots = _shots()
        for row in shots:
            row["dialogue"] = "无"
            row["narration"] = "无"
        shots[1]["dialogue"] = LINES[2]
        _assets, rebuilt = collect_steps({"shots": shots, "feed": _feed()})
        self.assertEqual(rebuilt[0]["dialogue"], LINES[2])
        # Units 2 and 3 cover only 「无」 shots: empty, not S02/S03's text.
        self.assertEqual(rebuilt[1]["dialogue"], "")
        self.assertEqual(rebuilt[2]["dialogue"], "")
        self.assertEqual(rebuilt[1]["narration"], "")

    def test_duplicate_lines_are_kept_once_in_shot_order(self):
        shots = _shots()
        shots[3]["dialogue"] = LINES[2]  # S04 repeats S02's line
        _assets, rebuilt = collect_steps({"shots": shots, "feed": _feed()})
        self.assertEqual(rebuilt[0]["dialogue"], LINES[2])
        self.assertEqual(
            rebuilt[1]["dialogue"], LINES[2] + "\n" + LINES[7]
        )

    def test_manuscript_rows_read_dialogue_from_the_stored_shots(self):
        # Shots without duration force _board_rows onto the manuscript path;
        # those rows carry no dialogue, so the stored shot by id supplies it.
        board = []
        for index, seconds in enumerate(DURATIONS, 1):
            board.append("## S%02d" % index)
            board.append("时长：%s" % seconds)
        spec = {
            "shots": _shots(with_durations=False),
            "storyboard": "\n".join(board),
            "feed": _feed(),
        }
        _assets, shots = collect_steps(spec)
        self.assertEqual(len(shots), 3)
        self.assertEqual(shots[0]["dialogue"], LINES[2])
        self.assertEqual(shots[1]["dialogue"], LINES[4] + "\n" + LINES[7])
        self.assertEqual(shots[2]["dialogue"], LINES[10])
        self.assertEqual(shots[2]["narration"], "找回你的光。")

    def test_unplaceable_shots_return_empty_without_crashing(self):
        # Two shots, three units, no usable durations: _shot_slices returns
        # empty groups. The old fallback borrowed templates[index]'s line —
        # rebuilt[2] speaking S02's line was the same neighbour borrow that
        # made case 4a9655ea0716 read the opening VO twice. Empty slices now
        # yield empty spoken fields (dialogue AND narration) plus a WARNING,
        # and nothing raises.
        shots = [
            {"id": "S01", "prompt": "p1", "dialogue": LINES[2], "narration": "无"},
            {"id": "S02", "prompt": "p2", "dialogue": LINES[4], "narration": "无"},
        ]
        with self.assertLogs("end.workflow_from_spec", level="WARNING"):
            _assets, rebuilt = collect_steps({"shots": shots, "feed": _feed()})
        self.assertEqual(len(rebuilt), 3)
        for unit in rebuilt:
            self.assertEqual(unit["dialogue"], "")
            self.assertEqual(unit["narration"], "")


if __name__ == "__main__":
    unittest.main()