"""SK-03 measurement: per-route skill pack characters before/after pruning.

Uses registry.suite_prompt_chars (the report's acceptance metric). Run before
and after content changes and diff the JSON:

    .venv-review/bin/python scripts/measure_skill_packs.py <output.json>

Routes covered: asset/storyboard/feed x model(h3, 2.5) x track(1-4) x
combat(none,R1,R2,R3), source 1, M1, no previs; plus the static script/board/
lock packs. Per-file sizes identify the pruning targets.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from AI.skills.registry import suite_files, suite_original, suite_prompt_chars

TASKS = ("asset", "storyboard", "feed")
MODELS = ("MiniMax H3", "Seedance 2.5")
TRACKS = ("1", "2", "3", "4")
COMBATS = ("none", "R1", "R2", "R3")


def _brief(model, track, combat):
    return "模型：%s\n赛道：%s\n动作档：%s\n素材来源：1\n素材形态：M1\n" % (model, track, combat)


def measure():
    rows = []
    for task in TASKS:
        for model in MODELS:
            for track in TRACKS:
                for combat in COMBATS:
                    brief = _brief(model, track, combat)
                    try:
                        stats = suite_prompt_chars(task, brief)
                        files = suite_files(task, brief)
                    except RuntimeError as error:
                        rows.append({"task": task, "model": model, "track": track, "combat": combat, "error": str(error)})
                        continue
                    sizes = sorted(
                        ((rel, len(suite_original(rel))) for rel in files),
                        key=lambda item: -item[1],
                    )
                    rows.append({
                        "task": task, "model": model, "track": track, "combat": combat,
                        **stats,
                        "top_files": [{"file": rel, "chars": size} for rel, size in sizes[:6]],
                    })
    for task in ("script", "board", "lock"):
        stats = suite_prompt_chars(task, "")
        files = suite_files(task, "")
        sizes = sorted(((rel, len(suite_original(rel))) for rel in files), key=lambda item: -item[1])
        rows.append({"task": task, "model": "", "track": "", "combat": "", **stats,
                     "top_files": [{"file": rel, "chars": size} for rel, size in sizes[:6]]})
    return rows


def main():
    rows = measure()
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "docs" / "reviews" / "sk03-baseline.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    ok = [row for row in rows if "error" not in row]
    print("wrote %s: %d routes (%d errors)" % (target, len(ok), len(rows) - len(ok)))
    worst = sorted(ok, key=lambda row: -row["packed_chars"])[:10]
    print("\nTop 10 packs by packed_chars:")
    for row in worst:
        print("  %-10s %-12s track%s %-4s files=%2d cohorts=%d skill=%7d packed=%7d" % (
            row["task"], row["model"], row["track"], row["combat"],
            row["files"], row["cohorts"], row["skill_chars"], row["packed_chars"],
        ))
    agg = {}
    for row in ok:
        for item in row["top_files"]:
            agg[item["file"]] = max(agg.get(item["file"], 0), item["chars"])
    print("\nLargest routed files (max chars across routes):")
    for rel, size in sorted(agg.items(), key=lambda item: -item[1])[:12]:
        print("  %7d  %s" % (size, rel))


if __name__ == "__main__":
    main()
