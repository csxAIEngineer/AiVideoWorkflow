"""Basic 是 Pro 的能力子集；未知能力 fail-closed（架构 §2）。"""
import json
import unittest
from pathlib import Path

from end import tier

ROOT = Path(__file__).resolve().parents[1]

# integration（W2）已注册这 5 个 Pro RPC；集合清空，见
# test_every_gated_rpc_is_a_registered_method_or_declared_pure 里的硬断言。
PENDING_REGISTRATION = set()


class TierCapabilityTest(unittest.TestCase):
    def test_wire_values_unchanged(self):
        # 不许重命名 wire 值：42 RPC / 小程序 autopilot 依赖它。
        self.assertEqual(tier.BASIC, "fast")
        self.assertEqual(tier.PRO, "refine")

    def test_basic_is_subset_of_pro(self):
        self.assertTrue(tier.capabilities(tier.BASIC) <= tier.capabilities(tier.PRO))

    def test_basic_has_no_pro_capabilities(self):
        for cap in ("canvas.patch", "canvas.get", "canvas.revert",
                    "script_authority.get", "script_authority.escalate"):
            self.assertFalse(tier.allows(tier.BASIC, cap), cap)
            self.assertTrue(tier.allows(tier.PRO, cap), cap)

    def test_unknown_capability_denied(self):
        # fail-closed：拼错的能力名不能因为「没找到」变成放行。
        self.assertFalse(tier.allows(tier.PRO, "canvas.nonexistent"))
        self.assertFalse(tier.allows(tier.BASIC, ""))

    def test_unknown_mode_is_pro(self):
        # 与 gate_policy.normalize_mode 同口径：未知/None → refine（安全默认）。
        self.assertEqual(tier.tier_of({"mode": None}), tier.PRO)
        self.assertEqual(tier.tier_of({}), tier.PRO)
        self.assertEqual(tier.tier_of({"mode": "FAST"}), tier.BASIC)

    def test_tier_of_accepts_raw_mode(self):
        # 服务端 RPC 门控会把 read_mode(folder) 的字符串直接喂进来。
        self.assertEqual(tier.tier_of("fast"), tier.BASIC)
        self.assertEqual(tier.tier_of("refine"), tier.PRO)
        self.assertEqual(tier.tier_of(None), tier.PRO)

    def test_require_raises_tier_denied(self):
        # require() 是公开面（T1）：Pro 调 Pro 能力静默通过，Basic 调则抛 TierDenied。
        self.assertIsNone(tier.require(tier.PRO, "canvas.get"))
        with self.assertRaises(tier.TierDenied):
            tier.require(tier.BASIC, "canvas.get")

    def test_capability_table_is_data(self):
        path = ROOT / "config" / "tier_capabilities.json"
        self.assertTrue(path.is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {tier.BASIC, tier.PRO, "pure"})

    def test_gated_rpcs_are_pro_only(self):
        gated = tier.gated_rpcs()
        self.assertTrue(gated, "gated_rpcs() 非空")
        for name in gated:
            self.assertFalse(tier.allows(tier.BASIC, name), name)
            self.assertTrue(tier.allows(tier.PRO, name), name)

    def test_no_pro_namespace_method_ungated(self):
        # 任何 canvas./script_authority. 的已注册 RPC 都必须在门控集里，
        # 否则「忘了登记能力表」会让 Pro 独占接口对 Basic fail-open。
        from end import server

        for name in server.METHODS:
            if name.startswith(("canvas.", "script_authority.")):
                self.assertIn(name, tier.gated_rpcs(), name)

    def test_pure_capabilities_are_not_gated_rpcs(self):
        pure = tier.pure_capabilities()
        self.assertTrue(pure, "pure_capabilities() 非空")
        self.assertFalse(pure & tier.gated_rpcs(), "pure 与 gated_rpcs 无交集")
        for name in pure:
            self.assertTrue(tier.allows(tier.PRO, name), name)
            self.assertFalse(tier.allows(tier.BASIC, name), name)

    def test_every_gated_rpc_is_a_registered_method_or_declared_pure(self):
        from end import server

        for name in tier.gated_capabilities():
            self.assertTrue(
                name in server.METHODS or name in tier.pure_capabilities() or name in PENDING_REGISTRATION,
                name,
            )
        # integration 注册这 5 个 Pro RPC 后必须清空 PENDING_REGISTRATION：
        # 一旦它们进了 METHODS 而集合未清空，下面这行会红（自动变成「必须为空」的硬断言）。
        self.assertEqual(
            PENDING_REGISTRATION & set(server.METHODS),
            set(),
            "integration 注册后必须清空 PENDING_REGISTRATION",
        )


if __name__ == "__main__":
    unittest.main()
