"""P3 集成的三条接缝：route 落盘、pack 身份统一、包档名映射。

这三条都是并行迁移时真实漏掉的口子，红一次就是一次线上「选了路线但发的是别的模型」。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import locks as route_locks


class RouteSlotTest(unittest.TestCase):
    def test_route_survives_write_locks(self):
        """`route` 必须在 `_LOCK_KEYS` 白名单里。

        `end/server.py` 选路线时写 `lk["route"]={"pack": ...}`，而 `write_locks` 只保留白名单键——
        此前没有 "route"，所以选中的路线**落一次盘就被洗掉**，重进项目又变回默认路线。
        """
        self.assertIn("route", route_locks._LOCK_KEYS)
        cleaned = route_locks.copy_locks({"route": {"pack": "happywan-45"}, "bogus": 1})
        self.assertEqual({"pack": "happywan-45"}, cleaned.get("route"))
        self.assertNotIn("bogus", cleaned)


class RouteIdentityTest(unittest.TestCase):
    def test_pack_identity_wins_over_legacy_label(self):
        """同一份 locks 只能有一个答案：`route.pack` 优先于旧标签 `model`。

        旧写法 `route_pack_id` 只读 `locks["model"]`，于是 model 还是 "h3" 而 route.pack 已选
        happywan-45 的项目，`clip_limit` 给 45（走 _route_identity）而 `route_pack_id` 给
        wan3-30 —— 一处两个答案，正是「卡说 45、指令说 30」那类打架的根。
        """
        both = {"model": "h3", "route": {"pack": "happywan-45"}}
        self.assertEqual("happywan-45", route_locks.route_pack_id(locks=both))
        self.assertEqual(45, route_locks.clip_limit(locks=both))
        self.assertEqual(45, route_locks.route_unit_max(both, 60))

    def test_empty_slot_is_not_a_route(self):
        self.assertEqual("", route_locks.route_pack_id(locks={}))
        self.assertEqual("", route_locks.route_pack_id(locks={"model": ""}))


class SubmitProfileTest(unittest.TestCase):
    def test_pack_profiles_drive_submit_mode(self):
        """包写了 `protocol.profiles` 就用它，没写就按语义档（不是猜）。"""
        from end.render_loop import normalize_video_submit_mode as mode

        happy = {"route": {"pack": "happywan-45"}}
        # 1637dae 把 happywan 的 generate 档从 generate-720 降到 preview-480
        # （prime 720P 0.9元/秒 → 45 秒一发约 40 元；480P 0.45元/秒 → 约 20 元）。
        # 两档现在同指 480P；`generate-720` 仍留在 catalog 里但没包挂它。
        self.assertEqual("preview-480", mode("generate", happy))
        self.assertEqual("preview-480", mode("preview", happy))
        self.assertEqual("preview-480", mode("draft", happy), "非法语义档仍落 generate 语义")
        plain = {"route": {"pack": "wan3-30"}}
        self.assertEqual(("generate", "preview"), (mode("generate", plain), mode("preview", plain)))
        # 没有 locks / 没有包 → 语义档原样；非法语义档（"junk"）落 generate
        self.assertEqual(("generate", "generate"), (mode("generate", None), mode("junk", {})))
        self.assertEqual("preview", mode("preview", None))

    def test_mapped_profile_exists_in_catalog(self):
        """映射出来的档名必须真在 catalog 里 —— 否则发出去会落「route 没写 model 就用默认模型」的老回退。"""
        import json

        from end.render_loop import normalize_video_submit_mode as mode

        catalog = json.load(open(os.path.join(REPO, "config", "video_catalog.json"), encoding="utf-8"))
        profiles = {k for k in catalog["profiles"] if not k.startswith("_")}
        for pack_id in ("happywan-45", "wan3-30", "minih3-15"):
            locks = {"route": {"pack": pack_id}}
            for kind in ("generate", "preview"):
                got = mode(kind, locks)
                self.assertIn(got, profiles, "%s/%s → %r 不在 catalog.profiles" % (pack_id, kind, got))


if __name__ == "__main__":
    unittest.main()
