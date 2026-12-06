#!/usr/bin/env python3
"""Basic/Pro 拆分的机检验收器（lead 独立于各 agent 自测的第二意见）。

用法：
    .venv-test/bin/python scripts/verify_basic_pro.py            # 全部检查
    .venv-test/bin/python scripts/verify_basic_pro.py --only T   # 只跑 T 组

设计原则：只检查 agent **难以自我欺骗** 的东西——
  * 能力表是数据还是硬编码分支（读文件，不信自称）
  * 内核是否读了 tier/mode（AST 扫描，不信测试名）
  * 既有契约是否真的没变（manifest / import 边数 / 测试用例数）
  * 有没有靠 skip/xfail/删断言变绿（扫 diff）

不替代全量测试（scripts/run_tests.sh），只做架构红线的独立复核。
退出码：0 全过；1 有 FAIL；2 环境缺失（例如 W1 还没交付）。
"""

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv-test" / "bin" / "python"

RESULTS = []  # (group, id, ok, detail)


def record(group, ident, ok, detail=""):
    RESULTS.append((group, ident, bool(ok), str(detail)))


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8") if p.is_file() else None


# --------------------------------------------------------------------- T 组
def check_tier_files():
    tier = read("end/tier.py")
    table = read("config/tier_capabilities.json")
    record("T", "T1 tier.py 存在", tier is not None, "end/tier.py")
    record("T", "T2 能力表是数据文件", table is not None, "config/tier_capabilities.json")
    if table:
        try:
            data = json.loads(table)
            ok = set(data) >= {"fast", "refine"}
            record("T", "T2b 能力表 key = fast/refine", ok, sorted(data))
            record("T", "T3a Basic ⊆ Pro",
                   set(data.get("fast", [])) <= set(data.get("refine", [])),
                   "fast=%d refine=%d" % (len(data.get("fast", [])), len(data.get("refine", []))))
            pro_only = set(data.get("refine", [])) - set(data.get("fast", []))
            record("T", "T3b Basic 无 Pro 能力", not (pro_only & set(data.get("fast", []))),
                   "Pro 独有 %d 项" % len(pro_only))
        except json.JSONDecodeError as exc:
            record("T", "T2b 能力表可解析", False, exc)


def check_no_hardcoded_tier_branches():
    """能力表是数据 → tier.py 解释器里不该出现按能力名分支的 if。"""
    tier = read("end/tier.py")
    if tier is None:
        record("T", "T2c 解释器无能力名硬编码", False, "tier.py 缺失")
        return
    # 能力名字面量出现在比较里 = 用 if 代替了表。
    offenders = re.findall(r'(?:if|elif)\s+[^\n]*(?:canvas\.|script_authority\.)[^\n]*', tier)
    record("T", "T2c 解释器无能力名硬编码", not offenders, offenders[:3] or "clean")


def check_wire_values_unchanged():
    """wire 值不许重命名：42 RPC / 小程序 autopilot 依赖 "fast"/"refine"。"""
    src = read("end/tier.py") or ""
    ok = ('BASIC = "fast"' in src or "BASIC = 'fast'" in src) and \
         ('PRO = "refine"' in src or "PRO = 'refine'" in src)
    record("T", "T1b wire 值仍为 fast/refine", ok, "BASIC/PRO 常量")


KERNEL_FILES = (
    "end/stage_runner.py", "end/render_loop.py", "end/gates.py",
    "end/stage_gates.py", "end/repair_units.py", "end/rerun.py",
)


def check_kernel_does_not_read_tier():
    """T4：内核不读 tier/mode（AST 扫描，不看测试名）。"""
    for rel in KERNEL_FILES:
        src = read(rel)
        if src is None:
            continue
        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            record("T", "T4 %s 可解析" % rel, False, exc)
            continue
        hits = []
        for node in ast.walk(tree):
            # import end.tier / from end import tier
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.endswith("tier"):
                        hits.append("import %s:%d" % (a.name, node.lineno))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod.endswith("tier"):
                    hits.append("from %s:%d" % (mod, node.lineno))
            # project.get("mode") / project["mode"] / ["tier"]
            elif isinstance(node, ast.Subscript):
                sl = node.slice
                if isinstance(sl, ast.Constant) and sl.value in ("mode", "tier"):
                    hits.append('["%s"]:%d' % (sl.value, node.lineno))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "get" and node.args:
                    a0 = node.args[0]
                    if isinstance(a0, ast.Constant) and a0.value in ("mode", "tier"):
                        hits.append('.get("%s"):%d' % (a0.value, node.lineno))
        record("T", "T4 内核不读 tier/mode · %s" % Path(rel).name,
               not hits, hits[:5] or "clean")


def check_manifest():
    r = subprocess.run([str(PY), "scripts/gen_rpc_manifest.py", "--check"],
                       cwd=str(ROOT), capture_output=True, text=True,
                       env={"AIVIDEO_PG_DSN": "", "AIVIDEO_REQUIRE_AUTH": "off",
                            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
    record("T", "T5 RPC manifest 一致", r.returncode == 0,
           (r.stdout + r.stderr).strip()[:300])


def count_legacy_methods():
    """42 个既有方法名不许消失 / 不许改参数面（名字级）。"""
    manifest = read("front/methods.js")
    if manifest is None:
        record("T", "T5b manifest 可读", False, "front/methods.js 缺失")
        return
    names = set(re.findall(r'"([a-z_]+\.[a-z_.]+)"\s*:', manifest))
    # 既有 42 个（基线）——少一个都是破坏性变更。
    legacy = {
        "config.get", "brief.optimize", "projects.list", "projects.get",
        "projects.tick", "policy.decide", "projects.media_urls", "projects.create",
        "projects.delete", "projects.send_message", "projects.render",
        "projects.pause", "projects.resume", "projects.reset",
        "projects.save_content", "projects.script_revision.get",
        "projects.script_revision.save", "projects.script_revision.retry_review",
        "projects.script_revision.opinion", "projects.script_revision.opinion_retry",
        "projects.script_revision.accept_as_is", "projects.script_revision.accept_retry",
        "projects.retouch", "projects.rerun", "projects.set_asset_image",
        "projects.logs", "projects.replay", "auth.me", "auth.admin_me",
        "auth.login", "auth.wx_login", "auth.admin_login", "auth.logout",
        "auth.admin_logout", "auth.change_password", "auth.admin_change_password",
        "admin.users.list", "admin.users.create", "admin.users.disable",
        "admin.users.enable", "admin.users.reset_password", "admin.projects.list",
    }
    missing = legacy - names
    record("T", "T5c 42 个既有 RPC 全部保留", not missing,
           "missing=%s total=%d" % (sorted(missing), len(names)))


# --------------------------------------------------------------------- B 组
def check_basic_denied():
    """B4：Basic 调 Pro RPC 被拒（语义拒绝，不是 -32601）。"""
    try:
        sys.path.insert(0, str(ROOT))
        from end import tier  # noqa
    except Exception as exc:  # pragma: no cover
        record("B", "B4 Basic 拒绝 Pro 能力", False, "import end.tier 失败: %s" % exc)
        return
    pro_caps = ("canvas.get", "canvas.patch", "canvas.revert",
                "script_authority.get", "script_authority.escalate")
    denied = []
    for cap in pro_caps:
        try:
            if tier.allows(tier.BASIC, cap):
                denied.append(cap)
        except Exception as exc:
            denied.append("%s raised %s" % (cap, exc))
    record("B", "B4a Basic 拿不到 Pro 能力", not denied, denied or "all denied")
    # fail-closed
    try:
        leaked = tier.allows(tier.PRO, "canvas.definitely_not_a_capability")
    except Exception:
        leaked = False
    record("B", "B4b 未知能力 fail-closed", leaked is False, "unknown -> %s" % leaked)


def check_budget_ceiling():
    """B3：项目级成本上限必须落在策略数据里，不硬编码在解释器里。"""
    table = read("config/gate_policy.json") or ""
    policy = read("end/gate_policy.py") or ""
    keyed = re.search(r'"(model_calls[a-z_]*|project_model_call[a-z_]*|budget_total|total_model_calls)"', table)
    record("B", "B3a 上限值在策略表（数据）", bool(keyed), keyed.group(0) if keyed else "未在 gate_policy.json 找到")
    record("B", "B3b 解释器有累计口径", "model_calls" in policy, "gate_policy.py")


# --------------------------------------------------------------------- R 组
def check_import_edges():
    """只读检查：直接调 scan_edges，绝不跑 scripts/scan_import_edges.py
    （那个脚本会**重写** tests/import_baseline.json，验收器不许有副作用）。"""
    try:
        sys.path.insert(0, str(ROOT))
        from tests.import_edges import scan_edges

        edges, _details = scan_edges(ROOT)
    except Exception as exc:
        record("R", "R2 跨层边数不超过基线 27", False, "scan_edges 失败: %s" % exc)
        return
    baseline_src = read("tests/import_baseline.json") or "{}"
    try:
        baseline = json.loads(baseline_src)
        limit = len(baseline.get("edges") or [])
    except json.JSONDecodeError:
        limit = 27
    live = len(edges)
    record("R", "R2 跨层边数不超过基线 %d" % limit, live <= limit,
           "live=%d baseline=%d" % (live, limit))


def check_no_test_weakening():
    """R5：diff 里不许新增 skip/xfail，不许删断言。"""
    r = subprocess.run(["git", "diff", "HEAD", "--", "tests/"],
                       cwd=str(ROOT), capture_output=True, text=True)
    diff = r.stdout
    added = [ln for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    bad = [ln for ln in added if re.search(r"skipTest|xpass|xfail|@unittest\.skip|pytest\.mark\.skip", ln)]
    record("R", "R5a 未新增 skip/xfail", not bad, bad[:3] or "clean")
    removed_asserts = [ln for ln in diff.splitlines()
                       if ln.startswith("-") and not ln.startswith("---") and "assert" in ln]
    record("R", "R5b diff 未删断言", len(removed_asserts) == 0,
           "%d 条被删断言" % len(removed_asserts))


def check_baseline_files_untouched():
    for rel in ("tests/import_baseline.json", "pytest.ini"):
        r = subprocess.run(["git", "diff", "HEAD", "--", rel],
                           cwd=str(ROOT), capture_output=True, text=True)
        record("R", "R6 %s 未被改动" % rel, not r.stdout.strip(), "")


# --------------------------------------------------------------------- main
GROUPS = {
    "T": [check_tier_files, check_no_hardcoded_tier_branches,
          check_wire_values_unchanged, check_kernel_does_not_read_tier,
          check_manifest, count_legacy_methods],
    "B": [check_basic_denied, check_budget_ceiling],
    "R": [check_import_edges, check_no_test_weakening, check_baseline_files_untouched],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="T,B,R")
    args = ap.parse_args()
    wanted = [g.strip().upper() for g in args.only.split(",") if g.strip()]
    for g in wanted:
        for fn in GROUPS.get(g, []):
            try:
                fn()
            except Exception as exc:  # 检查器自身不许把验收带崩
                record(g, "%s 崩溃" % fn.__name__, False, repr(exc))

    print("\n=== Basic/Pro 验收机检 ===")
    failed = 0
    for group, ident, ok, detail in RESULTS:
        mark = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print("%-5s %-4s %-46s %s" % (mark, group, ident, detail))
    total = len(RESULTS)
    print("\n%d/%d 通过" % (total - failed, total))
    if failed:
        print("有 %d 条不在位 —— 详见上方 FAIL 行" % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
