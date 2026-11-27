"""R0 freeze (AR-01): no NEW cross-layer import edges may appear.

Target architecture is one-way end -> Agents -> AI with shared pure modules
at the repo root (locks, json_object, ...). The current reality has 27 frozen
exception edges (see tests/import_baseline.json and docs/architecture-deps.md);
they may shrink but never grow. Batch-4 module splits move code within a
layer, which this contract allows; any new cross-layer dependency fails here.

After an intentional, reviewed dependency change, regenerate the baseline:
    .venv-review/bin/python scripts/scan_import_edges.py
"""

import json
import unittest
from pathlib import Path

from tests.import_edges import scan_edges

ROOT = Path(__file__).resolve().parents[1]


class ImportContractTest(unittest.TestCase):
    def test_no_new_cross_layer_edges(self):
        baseline = json.loads((ROOT / "tests" / "import_baseline.json").read_text(encoding="utf-8"))
        frozen = {tuple(edge) for edge in baseline["edges"]}
        current, details = scan_edges(ROOT)
        added = current - frozen
        lines = []
        for edge in sorted(added):
            files = ", ".join(sorted(details.get(edge, [])))
            lines.append("%s -> %s  (%s)" % (edge[0], edge[1], files))
        self.assertEqual(
            sorted(added), [],
            "新增跨层 import 边（目标方向 end→Agents→AI，冻结基线只减不增）：\n" + "\n".join(lines),
        )

    def test_baseline_is_current_or_shrinking(self):
        """Removed edges are progress; the baseline file may lag but never lie about new ones."""
        baseline = json.loads((ROOT / "tests" / "import_baseline.json").read_text(encoding="utf-8"))
        frozen = {tuple(edge) for edge in baseline["edges"]}
        current, _details = scan_edges(ROOT)
        self.assertTrue(current <= frozen)


if __name__ == "__main__":
    unittest.main()
