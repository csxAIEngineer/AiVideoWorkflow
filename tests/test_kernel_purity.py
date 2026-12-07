"""内核不读 tier/mode。先例：tests/test_asset_slot_fill.py:261。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 内核模块：禁止 import tier、禁止读
# project["mode"] / project.get("mode") / project["tier"] / project.get("tier")。
# tier 层虽已随 Pro 删除，本不变式保留：防止分层判断再次下沉到内核。
KERNEL_MODULES = (
    "end/stage_runner.py",
    "end/render_loop.py",
    "end/gates.py",
    "end/stage_gates.py",
    "end/repair_units.py",
)

# 覆盖三种 tier import 形态：`import tier`、`from end import tier`（含于前者）、
# `from end.tier import ...`、`import end.tier`。
_TIER_IMPORT = re.compile(
    r"\bimport\s+tier\b"
    r"|\bimport\s+end\.tier\b"
    r"|\bfrom\s+end\.tier\b"
)
# 精确到「mode / tier」这两个键的读取；不误伤 scene_lock_mode / material_mode /
# video_submit_mode 等结构化槽位键。
_MODE_TIER_KEY_READ = re.compile(
    r"\[[\"']mode[\"']\]"
    r"|\.get\([\"']mode[\"']\)"
    r"|\[[\"']tier[\"']\]"
    r"|\.get\([\"']tier[\"']\)"
)


class PoisonedProject(dict):
    """读 mode/tier 即抛：内核若真的读，测试会红而不是静默通过。"""

    def __getitem__(self, key):
        if key in ("mode", "tier"):
            raise AssertionError("内核不许读 %r" % key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key in ("mode", "tier"):
            raise AssertionError("内核不许读 %r" % key)
        return super().get(key, default)


class KernelPurityTest(unittest.TestCase):
    def test_kernel_modules_never_import_tier(self):
        for rel in KERNEL_MODULES:
            source = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(_TIER_IMPORT.search(source), rel)

    def test_kernel_modules_never_read_mode_or_tier_key(self):
        for rel in KERNEL_MODULES:
            source = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIsNone(_MODE_TIER_KEY_READ.search(source), rel)

    def test_auto_gate_action_never_reads_mode(self):
        # 停点决策是内核纯函数：喂 PoisonedProject，读 mode 即抛。
        from end import stage_gates

        outcome = PoisonedProject({
            "terminal": "gate",
            "progress": {
                "pipeline": {"current": "asset", "passed": False, "check": "machine"},
                "question": {},
            },
        })
        action = stage_gates.auto_gate_action(outcome)
        self.assertIn(action, ("rewrite", "retry_write", "advance", "stop"))

    def test_gate_result_never_reads_tier(self):
        from end import stage_gates

        pipeline = PoisonedProject({"current": "asset", "passed": False, "repairs": 0, "check": "machine"})
        result = stage_gates.gate_result("asset", False, "机检报告", pipeline)
        self.assertEqual(result["terminal"], "gate")

    def test_gate_policy_table_read_is_not_kernel(self):
        # 策略层【允许】读 mode；这条是反面锚点，防止有人把 tier 判断下沉到内核。
        from end import gate_policy as g

        self.assertEqual(g.normalize_mode("fast"), "fast")
        self.assertEqual(g.normalize_mode(None), "refine")


if __name__ == "__main__":
    unittest.main()
