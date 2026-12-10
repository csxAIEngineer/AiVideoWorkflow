"""S4：参考素材的**交付配额**由路线决定，超配额不许静默丢。

钉四件事（分工见 ``end/seam_ledger`` 那格注释）：

① 两条路线给出**不同**配额，且配额就是包 ``ui.ref_slots`` 的数；
② 超配额产出结构化失败（``Failure`` 那一格形状），已交付部分照常交付、被拒的留在数据里；
③ 包表读不到 → 落 ``MAX_MATERIALS`` 并 warning **恰好一次**；
④ 老项目（没记路线）交付的那几条与改前一字不变。

提交侧的厂商天花板归 ``tests/test_p3_reference_chain.py::SubmitCapRouteAwareTest`` 钉，
本文件不碰那一层：两层的数不许互抄（交付 20 / 天花板 50 是两条独立的口径）。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import end.seam_ledger as seam  # noqa: E402
from end.intake import MAX_MATERIALS, OVER_QUOTA_KEY, merge_intake, quota_of  # noqa: E402
from end.packing_gate import GATE_CODES, OWNER_BOARD  # noqa: E402
from extensibility import Failure  # noqa: E402

TWELVE = ["图%d" % index for index in range(1, 13)]
PILL = {"id": "U1", "title": "痛经胶囊", "narration": "", "reading": ""}


def wan_locks():
    return {"route": {"pack": "wan3-30"}}


def _spec(route, images=None):
    shots = [{"id": "S01", "prompt": "一镜十二图", "images": list(images or TWELVE)}]
    spec = {"assets": [], "shots": shots}
    if route:
        spec["locks"] = {"route": {"pack": route}}
    return spec


def _pack_slots(pack_id, kind):
    import locks

    pack = locks.route_pack(pack_id)
    return ((getattr(pack, "ui", None) or {}).get("ref_slots") or {}).get(kind)


class RouteQuotaTest(unittest.TestCase):
    """① 配额随路线变，且数只有一个出处：包 ``ui.ref_slots``。"""

    def setUp(self):
        seam._QUOTA_WARNED = False

    def test_a_two_routes_give_different_numbers(self):
        happy = seam.reference_quota("happywan-45", "image")
        wan = seam.reference_quota("wan3-30", "image")
        self.assertNotEqual(happy, wan, "两条路线同数 = 根本没读包表，只是换了个常数")
        self.assertEqual(20, happy, "happywan-45 的交付位放开到 20（厂商天花板 50 不露）")
        self.assertEqual(8, wan, "wan3-30 保持 8：厂商天花板 9，放开到 9 是素材链路以外的事")

    def test_a_value_comes_from_the_pack_table(self):
        import locks

        for pack_id in ("happywan-45", "wan3-30", "minih3-15", "seedance-prompts"):
            declared = _pack_slots(pack_id, "image")
            self.assertEqual(int(declared), seam.reference_quota(pack_id, "image"), pack_id)
            ceiling = int((locks.route_limits(pack_id).get("ref") or {}).get("image") or 0)
            self.assertLessEqual(seam.reference_quota(pack_id, "image"), ceiling,
                                 "%s: 交付配额不许超厂商天花板" % pack_id)

    def test_a_one_entry_accepts_all_three_identities(self):
        happy = seam.reference_quota("happywan-45", "image")
        self.assertEqual(happy, seam.reference_quota({"route": {"pack": "happywan-45"}}, "image"))
        self.assertEqual(happy, quota_of({"model": "happywan-45"}),
                         "intake 只经 quota_of 问数，别处不许再算一遍")

    def test_b_other_kinds_read_the_same_table(self):
        self.assertEqual(3, seam.reference_quota("happywan-45", "video"))
        self.assertEqual(2, seam.reference_quota("happywan-45", "audio"))
        self.assertEqual(5, seam.reference_quota("wan3-30", "video"))
        self.assertEqual(5, seam.reference_quota(wan_locks(), "audio"))


class FallbackTest(unittest.TestCase):
    """③ 包表读不到 = 显式降级：落 ``MAX_MATERIALS``，warning 恰好一次。"""

    def setUp(self):
        seam._QUOTA_WARNED = False

    def test_c_unreadable_pack_falls_back_and_warns_once(self):
        with self.assertLogs("end.seam_ledger", level="WARNING") as box:
            for _ in range(3):
                self.assertEqual(MAX_MATERIALS, seam.reference_quota("no-such-pack-xyz", "image"))
            self.assertEqual(MAX_MATERIALS, seam.reference_quota("happywan-45", "nonsense"))
        lines = [item for item in box.output if "MAX_MATERIALS" in item]
        self.assertEqual(1, len(lines), "降级必须留痕，但一次就够：%s" % lines)

    def test_c_owner_and_code_stay_in_the_material_chain(self):
        self.assertEqual(OWNER_BOARD, seam.QUOTA_OWNER,
                         "交付溢出的路由键 = L4 escalate 的 storyboard，与看板同源")
        self.assertNotIn(seam.QUOTA_CODES["image"], set(GATE_CODES.values()),
                         "素材链路口径不占 packing_gate 的 G 门码表（别新造第三种）")


class OverflowTest(unittest.TestCase):
    """② 超配额：结构化失败 + 已交付部分完整 + 被拒的留在数据里。"""

    def setUp(self):
        seam._QUOTA_WARNED = False

    def test_d_over_quota_yields_a_failure_not_a_silent_drop(self):
        report = []
        kept, rejected, limit = seam.split_reference_quota(
            TWELVE, route="wan3-30", kind="image", label="S01", report=report
        )
        self.assertEqual(TWELVE[:8], kept)
        self.assertEqual(TWELVE[8:], rejected, "被拒的 id 必须原样带回，一条都不许蒸发")
        self.assertEqual(8, limit)
        self.assertEqual(1, len(report), [item.line() for item in report])
        failure = report[0]
        self.assertIsInstance(failure, Failure)
        self.assertEqual(("storyboard", "EXT-MAT-01"), (failure.owner, failure.code))
        self.assertEqual("S01", failure.scope)
        for token in TWELVE[8:]:
            self.assertIn(token, failure.message)
        self.assertTrue(failure.fix_hint)

    def test_e_intake_keeps_every_image_within_the_route_quota(self):
        spec = merge_intake(_spec("happywan-45"), [PILL])
        self.assertEqual(TWELVE, spec["shots"][0]["images"],
                         "配额 20 的路线上 12 张一张都不该被砍（改前砍到 8）")
        self.assertNotIn(OVER_QUOTA_KEY, spec["shots"][0])
        self.assertNotIn("packing_failures", spec, "没超额就不该凭空留一笔账")

    def test_f_rejected_ones_stay_visible_in_the_data(self):
        spec = merge_intake(_spec("wan3-30"), [PILL])
        self.assertEqual(TWELVE[:8], spec["shots"][0]["images"], "已交付部分照常交付")
        self.assertEqual(TWELVE[8:], spec["shots"][0][OVER_QUOTA_KEY], "被拒的留在镜头上")
        entries = [entry for entry in spec.get("packing_failures", [])
                   if isinstance(entry, dict) and entry.get("source") == "intake"]
        self.assertEqual(1, len(entries), entries)
        self.assertEqual(("storyboard", "EXT-MAT-01"), (entries[0]["owner"], entries[0]["code"]))
        self.assertIn("图9", entries[0]["message"])


class LegacyBehaviourTest(unittest.TestCase):
    """④ 老项目（无 route）：交付的那 8 条与改前**一字不差**。"""

    def setUp(self):
        seam._QUOTA_WARNED = False

    def test_g_no_route_delivers_what_the_old_constant_delivered(self):
        spec = merge_intake(_spec(""), [PILL])
        self.assertEqual(seam.reference_id_cap(), len(spec["shots"][0]["images"]))
        self.assertEqual(seam.cap_reference_ids(TWELVE, "S01"), spec["shots"][0]["images"],
                         "旧算式与新入口在无路线时必须给同一串 id")
        self.assertEqual(MAX_MATERIALS, quota_of(None))
        self.assertEqual(TWELVE[8:], spec["shots"][0][OVER_QUOTA_KEY],
                         "唯一的差别是不再静默：被拒的看得见")

    def test_h_untouched_callers_keep_the_old_return_shape(self):
        self.assertEqual(TWELVE[:8], seam.cap_reference_ids(TWELVE, "S01"))
        self.assertEqual(TWELVE[:8], seam.cap_reference_ids(TWELVE, "S01", report=[]))


class FrontendTest(unittest.TestCase):
    """第三步的前端落点：硬夹与拦死文案都得走。"""

    def test_i_front_end_no_longer_clamps_to_eight(self):
        source = open(os.path.join(REPO, "front", "app.js"), encoding="utf-8").read()
        self.assertNotIn("Math.min(MAX_MATERIALS, Math.floor(declared))", source)
        self.assertNotIn('alert("一次最多', source, "拦死式文案换成不拦死的说明")
        self.assertIn("ref_slots.image", source)


if __name__ == "__main__":
    unittest.main()


class NoSeventhSliceTest(unittest.TestCase):
    """交付上限**只能有一个写法**：`reference_quota` / `_reference_cap`。

    这次修完六处写死的 8，过程里最有价值的结论不是"又找到一处"，而是
    **只要还留着 `[:MAX_SHOT_REFERENCES]` 这种写法，就一定会长出第七处**。
    所以这里钉源码而不是行为：`MAX_SHOT_REFERENCES` 只许出现在
    ① 它自己的定义处 ②兜底常数的读取点（`_reference_cap` 的 fallback、
    `effective_ref_image_cap` 的兼容面），不许出现在任何切片里。
    """

    FILES = ("end/workflow_from_spec.py", "end/board_shots.py", "end/seam_ledger.py",
             "end/intake.py", "end/render/prompts.py", "end/render_loop.py")

    def test_no_direct_slicing_by_the_constant(self):
        offenders = []
        for rel in self.FILES:
            path = os.path.join(REPO, rel)
            if not os.path.isfile(path):
                continue
            for number, line in enumerate(open(path, encoding="utf-8").read().splitlines(), 1):
                code = line.split("#", 1)[0]
                if "MAX_SHOT_REFERENCES" in code and ("[" in code and ":MAX_SHOT_REFERENCES]" in code.replace(" ", "")):
                    offenders.append("%s:%d" % (rel, number))
        self.assertEqual([], offenders,
                         "这些地方还在用常数切片，交付配额会再次被打回 8：%s" % offenders)

    def test_constant_is_still_the_documented_fallback(self):
        """常数本身要留着（包表读不到时用它），但必须只在兜底位出现。"""
        import end.workflow_from_spec as wf

        self.assertEqual(8, int(wf.MAX_SHOT_REFERENCES))
