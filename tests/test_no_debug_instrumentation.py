"""ER-01 gate: no ad-hoc debug instrumentation may re-enter production code.

The reviewed defect: 46 "region agent log" blocks wrote to hardcoded personal
paths on every model call / COS upload, silently failing inside containers and
growing unbounded logs. This test fails the suite if such code comes back.
Use standard logging with an explicit switch and rotation instead.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS = ("end", "Agents", "AI")
FORBIDDEN = (
    ("region agent log", re.compile(r"region agent log")),
    ("hardcoded personal path", re.compile(r"/Users/[A-Za-z0-9_.-]+/")),
    ("ad-hoc debug log file", re.compile(r"\.cursor/debug-")),
)


class NoDebugInstrumentationTest(unittest.TestCase):
    def test_production_code_has_no_ad_hoc_debug_writes(self):
        offenders = []
        for directory in SCAN_DIRS:
            for path in sorted((ROOT / directory).rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8")
                for label, pattern in FORBIDDEN:
                    for match in pattern.finditer(text):
                        line = text.count("\n", 0, match.start()) + 1
                        offenders.append("%s:%d %s" % (path.relative_to(ROOT), line, label))
        self.assertEqual(offenders, [], "发现调试插桩残留：\n" + "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
