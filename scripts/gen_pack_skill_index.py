#!/usr/bin/env python3
"""Render the RoutePack × SkillModule reverse index from config/route_packs.json (P0).

Single source of truth: 改 `config/route_packs.json`（或 14 份 `SKILL.json`）→ 跑这个 → 提交产物。
`pack_resolver.lint()` 会断言本文件与数据一致（过期即红），所以手写这份 Markdown 没有意义。
生成物：docs/schema/pack-skill-index.md
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pack_resolver import render_index

OUT = ROOT / "docs" / "schema" / "pack-skill-index.md"


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(render_index(), encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
