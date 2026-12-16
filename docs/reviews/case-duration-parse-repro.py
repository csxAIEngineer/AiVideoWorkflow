"""复现：locks.explicit_duration_seconds 把「总时长 2:55」误读成 2 秒。

用法（仓库根目录）：python3 docs/reviews/case-duration-parse-repro.py
只读：读 §6 存档的逐字 brief，不联网、不写任何文件、不碰服务器。
案例：docs/reviews/case-5685c555d477-route-identity-clamp-2026-12-16.md §9
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 仓库根目录

import locks

BRIEF = Path(__file__).with_name("case-5685c555d477-original-brief.txt")


def main():
    text = BRIEF.read_text(encoding="utf-8")
    print("explicit_duration_seconds =", locks.explicit_duration_seconds(text))
    print("_TOTAL_LABEL match =", locks._TOTAL_LABEL.search(text))
    loose = re.search(r"时长\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(分钟|分|秒|s)?", text, re.I)
    print("loose fallback match =", repr(loose.group(0)) if loose else None)
    prepared = locks.prepare_locks(
        {"track": "1", "source": "1", "model": "h3", "aspect": "9:16"},
        demand=text,
    )
    print("prepare_locks duration_seconds =", prepared.get("duration_seconds"))


if __name__ == "__main__":
    main()
