"""Regenerate tests/import_baseline.json (R0 freeze baseline).

Run after an intentional, reviewed change to cross-layer dependencies:
    .venv-review/bin/python scripts/scan_import_edges.py
The contract test (tests/test_import_contract.py) fails on any edge not in
the baseline; shrinking the baseline (removing edges) is always allowed.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.import_edges import scan_edges


def main():
    edges, details = scan_edges(ROOT)
    baseline = {
        "edges": sorted([list(edge) for edge in edges]),
        "files": {
            "%s -> %s" % edge: sorted(files) for edge, files in sorted(details.items())
        },
    }
    target = ROOT / "tests" / "import_baseline.json"
    target.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote %s: %d cross-layer edges" % (target, len(edges)))


if __name__ == "__main__":
    main()
