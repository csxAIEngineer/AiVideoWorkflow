#!/usr/bin/env python3
"""Render the ext-layer subcode registry from extensibility.SUBCODES (P3).

Single source of truth: add a subcode to SUBCODES, run this, commit the file.
The legacy 99-code block in machine-check-manual.md migrates later.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from extensibility import render_subcode_registry

OUT = ROOT / "docs" / "subcode-registry-ext.md"


def main():
    OUT.write_text(render_subcode_registry(), encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
