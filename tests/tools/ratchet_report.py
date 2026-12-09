# -*- coding: utf-8 -*-
"""P2 收口用：打印「模型名当判据」普查的**分文件计数**，供集成时定 `_RATCHET_MAX_*` 终值。

跑法（仓库根）：
  .venv-test/bin/python tests/tools/ratchet_report.py            # 分文件表 + 建议终值
  .venv-test/bin/python tests/tools/ratchet_report.py --json     # 机器可读（贴进 commit message）
  .venv-test/bin/python tests/tools/ratchet_report.py --list     # 顺带打印每个文件的开放命中行

判据与计数**全部复用 tests/test_p1_wiring.py 的 D 组扫描器**（同一个 `_classify_line`、
同一份 `_MODEL_TOKEN_ALLOWLIST`），这里只负责汇总；不要在本文件里重抄规则——两边各自漂
就等于 ratchet 假绿。

退出码：命中数比 `tests/fixtures/p2_baseline.json` 里记的基线**多** → 1（回潮）；否则 0。
本脚本只读不写，不改任何生产代码，也不改 test_p1_wiring.py 的常量。
"""

import argparse
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
P1_PATH = os.path.join(ROOT, "tests", "test_p1_wiring.py")
BASELINE_PATH = os.path.join(ROOT, "tests", "fixtures", "p2_baseline.json")


def load_p1():
    spec = importlib.util.spec_from_file_location("p1_wiring_for_report", P1_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["p1_wiring_for_report"] = module
    spec.loader.exec_module(module)
    return module


def census(p1):
    scanned, hits = p1.scan_model_predicates()
    rows = {}
    used = set()
    for path, number, text in hits:
        entry = p1.allow_for(path, text)
        row = rows.setdefault(path, {"total": 0, "open": 0, "allow": 0, "open_lines": []})
        row["total"] += 1
        if entry is None:
            row["open"] += 1
            row["open_lines"].append((number, text))
        else:
            row["allow"] += 1
            used.add(entry)
    stale = ["%s|%s" % (entry[0], entry[1] or "<整文件>")
             for entry in p1._MODEL_TOKEN_ALLOWLIST if entry not in used]
    return scanned, rows, stale


def read_baseline_counts():
    if not os.path.isfile(BASELINE_PATH):
        return None
    with open(BASELINE_PATH, encoding="utf-8") as handle:
        data = json.load(handle)
    return data.get("ratchet_census") or None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--list", action="store_true", help="附每个文件的开放命中行")
    args = parser.parse_args(argv)

    p1 = load_p1()
    scanned, rows, stale = census(p1)
    total = sum(row["total"] for row in rows.values())
    open_total = sum(row["open"] for row in rows.values())
    baseline = read_baseline_counts()

    if args.json:
        print(json.dumps({
            "scanned_files": len(scanned),
            "total": total,
            "open": open_total,
            "p1_max_total": p1._RATCHET_MAX_TOTAL,
            "p1_max_open": p1._RATCHET_MAX_OPEN,
            "per_file": {path: {"total": row["total"], "open": row["open"], "allow": row["allow"]}
                         for path, row in sorted(rows.items())},
            "baseline": ({key: baseline[key] for key in ("total", "open") if key in baseline}
                         if baseline else None),
            "allowlist_stale": sorted(stale),
        }, ensure_ascii=False, sort_keys=True, indent=2))
    else:
        print("扫描面 %d 个 py 文件（_SCAN_DIRS = %s，排除 pack_resolver.py）"
              % (len(scanned), "/".join(p1._SCAN_DIRS)))
        print("命中总数 %d（test_p1_wiring 上限 %d）／白名单外待收口 %d（上限 %d）"
              % (total, p1._RATCHET_MAX_TOTAL, open_total, p1._RATCHET_MAX_OPEN))
        if baseline:
            print("P2 迁移前基线：总数 %d／待收口 %d → 现在 %d／%d（降 %d／%d）"
                  % (baseline.get("total", -1), baseline.get("open", -1), total, open_total,
                     baseline.get("total", 0) - total, baseline.get("open", 0) - open_total))
        else:
            print("（没找到 %s：先跑 P2_WRITE_BASELINE=1 .venv-test/bin/python tests/test_p2_equivalence.py）"
                  % os.path.relpath(BASELINE_PATH, ROOT))
        print("")
        print("%-72s %5s %5s %5s" % ("文件", "总", "待收口", "白名单"))
        for path, row in sorted(rows.items(), key=lambda item: (-item[1]["open"], item[0])):
            print("%-72s %5d %5d %5d" % (path, row["total"], row["open"], row["allow"]))
        if args.list:
            for path, row in sorted(rows.items(), key=lambda item: (-item[1]["open"], item[0])):
                if not row["open_lines"]:
                    continue
                print("\n## %s" % path)
                for number, text in row["open_lines"]:
                    print("  %4d  %s" % (number, text))
        if stale:
            print("\n白名单里已失效（该行被改写/删除）的登记项：\n  %s" % "\n  ".join(sorted(stale)))
        print("\n收口建议（**由 lead 在两个 agent 完工后执行**）：")
        print("  待两个 agent 完工后，把 tests/test_p1_wiring.py 的常量降到本表实测值：")
        print("      _RATCHET_MAX_TOTAL = %d      # 现 %d" % (total, p1._RATCHET_MAX_TOTAL))
        print("      _RATCHET_MAX_OPEN  = %d      # 现 %d" % (open_total, p1._RATCHET_MAX_OPEN))
        print("  只能降不能升；中途别看这里定终值（并行改动会给出中间态的假低数字）。")

    if baseline and (total > baseline.get("total", total) or open_total > baseline.get("open", open_total)):
        sys.stderr.write("\n[ratchet_report] 命中数比迁移前基线多了：总数 %s→%d，待收口 %s→%d\n"
                         % (baseline.get("total"), total, baseline.get("open"), open_total))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
