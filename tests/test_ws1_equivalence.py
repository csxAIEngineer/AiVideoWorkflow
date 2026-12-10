# -*- coding: utf-8 -*-
"""WS1 · 「写死数字 → 路线包事实」的**等价证据面**（agent ws1-numbers，2026-12-09）。

职责：证明这一轮是**判据迁移**，不是改语义。四个被测文件：

  * ``locks.py``            —— SEGMENT_LIMITS / DEFAULT_CLIP_LIMIT / DEFAULT_PACK_LIMIT 由
                               ``pack_index()`` + ``derive_pack_facts()`` 生成；``pack_limit()``
                               的 30 秒硬顶删除；``seam_needed()`` 改读 ``seam_gate``。
  * ``end/render/prompts.py`` —— ``continuity_caps`` 读包 ``caps.continuity``（不再 substring 猜）；
                               ``_clearly_minimax_h3_only`` 读包 ``protocol.model`` → ``caps.shell``；
                               ``effective_ref_image_cap`` = ``min(包 limits.ref.image, 8)``。
  * ``end/seam_ledger.py``  —— 参考图上限只有一处算式（从 prompts 引）。
  * ``end/render/ffmpeg.py`` —— 截尾秒数改名成「当前路线参考视频总时长上限」，缺省仍 15。

``PRE_*`` 那几张表是**迁移前实测**（2026-12-09 11:11 在改动前的工作区上跑出来的，
逐格抄在这里当基线）；本文件每个测试都是「今天的实现 == 迁移前那一格」。
唯一被允许的例外见 ``test_c_hard_cap_removed_...`` 一组：未登记锁值在删顶后的行为。

跑法：
    .venv-test/bin/python -m pytest tests/test_ws1_equivalence.py -q -o addopts= -p no:warnings
"""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import locks                                                   # noqa: E402
from end import seam_ledger                                    # noqa: E402
from end.render import ffmpeg as rffmpeg                       # noqa: E402
from end.render import prompts as rprompts                     # noqa: E402

# ---------------------------------------------------------------- 迁移前实测基线
# 锁值 → (segment_limit, clip_limit, pack_limit)。迁移前来自 locks.py 的字面表 + DEFAULT_*，
# 现在来自路线包；这一张表就是「判据搬完，数字没搬走」的证据。
PRE_LIMITS = {
    "h3": (30, 30, 30),
    "2.5": (30, 30, 30),
    "2.0": (15, 15, 15),
    "wan3": (30, 30, 30),
    "wan": (30, 30, 30),
    "": (0, 30, 30),
    # 「未知值」列：迁移前 = 未登记 → segment_limit 0 / clip、pack 走 DEFAULT_* 30。
    # 迁移后仍然 30/0：未登记锁值落 DEFAULT_CLIP_LIMIT，而 DEFAULT_CLIP_LIMIT 现在也是
    # 包生成（默认包 wan3-30 的 unit_seconds[1] = 30）→ 同一格没变（见 test_c）。
    "happywan": (0, 30, 30),
    "no-such-model": (0, 30, 30),
}
# 归一化探针（大小写 / 尾空格 / 数字档）也必须一格不动。
PRE_NORMALIZED = {"H3": (30, 30, 30), " h3 ": (30, 30, 30), "2.5 ": (30, 30, 30)}
# 锁值 × 成片总时长 → seam_needed（迁移前实测：limit 为 0 一律 False；否则 seconds/limit > 1）。
PRE_SEAM = {
    "h3": {None: False, 15: False, 30: False, 45: True, 60: True, 300: True},
    "wan3": {None: False, 15: False, 30: False, 45: True, 60: True, 300: True},
    "wan": {None: False, 15: False, 30: False, 45: True, 60: True, 300: True},
    "2.5": {None: False, 15: False, 30: False, 45: True, 60: True, 300: True},
    "2.0": {None: False, 15: False, 30: True, 45: True, 60: True, 300: True},
    "": {None: False, 15: False, 30: False, 45: False, 60: False, 300: False},
    "happywan": {None: False, 15: False, 30: False, 45: False, 60: False, 300: False},
    "no-such-model": {None: False, 15: False, 30: False, 45: False, 60: False, 300: False},
}
WAN3 = {"extend": True, "reference_video": True, "first_frame": True}
MINIMAX = {"extend": False, "reference_video": True, "first_frame": True}
# tests/fixtures/p2_baseline.json 的 locks_matrix 键 → 原始锁值（<float:*> 是 JSON 数字档）。
BASELINE_KEYS = {"<empty>": "", "<None>": None, "<float:2.5>": 2.5, "<float:2.0>": 2.0,
                 "<sp:h3>": " h3 "}


class RoutePackIsTheSourceTest(unittest.TestCase):
    """A｜数字确实是从包表生成的（不是把常数抄了一遍）。"""

    def test_a_pack_table_loaded_and_constants_match(self):
        self.assertTrue(locks._ROUTE_TABLE_OK,
                        "归因：路线包表没读进来（_ROUTE_TABLE_OK=False）——下面的断言就退化成"
                        "「常数等于常数」，本轮迁移没有证据")
        self.assertEqual(locks._ROUTE_DEFAULT_PACK, "wan3-30")
        # 锁值族 = alias_of 的键集去掉空槽 ""。
        self.assertEqual(set(locks.SEGMENT_LIMITS), {"h3", "wan3", "wan", "2.5", "2.0"})
        self.assertEqual(locks.SEGMENT_LIMITS, {"2.5": 30, "2.0": 15, "h3": 30, "wan3": 30, "wan": 30})
        self.assertEqual(locks.DEFAULT_CLIP_LIMIT, 30)
        self.assertEqual(locks.DEFAULT_PACK_LIMIT, 30)

    def test_b_each_lock_value_resolves_to_the_declared_pack(self):
        """每个锁值命中的包必须是 ``pack_for_locks`` 的 alias_of 结果，上限必须是包自己的数字。"""
        import pack_resolver

        for value, (seconds, pack_id, narrowed) in sorted(locks._SEGMENT_BY_LOCK.items()):
            with self.subTest(model=value):
                self.assertEqual(pack_id, pack_resolver.pack_for_locks({"model": value}))
                facts = pack_resolver.derive_pack_facts(pack_id)
                variants = (pack_resolver.resolve_pack(pack_id).limits or {}).get("duration_variants") or {}
                if value in variants:
                    self.assertTrue(narrowed, "%s 是 duration_variants 收窄档" % value)
                    self.assertEqual(seconds, variants[value])
                else:
                    self.assertFalse(narrowed)
                    self.assertEqual(seconds, facts["unit_max"])

    def test_c_default_pack_is_the_empty_slot_target(self):
        """空锁值不是一条路线：它只挑默认包，用来生成 DEFAULT_*。"""
        import pack_resolver

        self.assertEqual(pack_resolver.pack_for_locks({"model": ""}), locks._ROUTE_DEFAULT_PACK)
        self.assertEqual(locks._SEGMENT_BY_LOCK.get(""), None,
                         "归因：空锁值被登记成了路线 → segment_limit('') 会从 0 变成包值，"
                         "未选模型的项目就会凭空弹段缝")
        self.assertEqual(locks.segment_limit(""), 0)


class LimitsEquivalenceTest(unittest.TestCase):
    """B｜七个锁值逐个对比（任务「例外」那节要的表）。"""

    def _row(self, value):
        return (
            locks.segment_limit(value),
            locks.clip_limit(model=value),
            locks.pack_limit(model=value),
        )

    def test_a_registered_and_unknown_lock_values_are_unchanged(self):
        for value, expected in sorted(PRE_LIMITS.items()):
            with self.subTest(model=value):
                self.assertEqual(self._row(value), expected)
            self.assertEqual(locks.clip_limit(locks={"model": value}), expected[1])
            self.assertEqual(locks.pack_limit(locks={"model": value}), expected[2])

    def test_b_normalized_lock_shapes_are_unchanged(self):
        for value, expected in sorted(PRE_NORMALIZED.items()):
            with self.subTest(model=value):
                self.assertEqual(self._row(value), expected)

    def test_c_hard_cap_removed_is_observable_but_changes_nothing_registered(self):
        """``min(DEFAULT_PACK_LIMIT, …)`` 删除的证据。

        已登记锁值全部 ≤30 → 删顶后逐格相同（上面两个测试已钉）；证据在合成档：往生效表里
        塞一条 45 秒的路线，旧实现会被 30 顶死，新实现必须原样交出 45。
        """
        table = dict(locks._SEGMENT_BY_LOCK)
        table["synthetic-45"] = (45, "happywan-45", False)
        with mock.patch.object(locks, "_SEGMENT_BY_LOCK", table):
            self.assertEqual(locks.clip_limit("synthetic-45"), 45)
            self.assertEqual(locks.pack_limit("synthetic-45"), 45,
                             "归因：pack_limit 还在套硬顶，说明 min(DEFAULT_PACK_LIMIT, …) 没删干净")
        self.assertEqual(locks.pack_limit("h3"), 30)
        self.assertEqual(locks.pack_limit("2.0"), 15)

    def test_d_seam_needed_matches_the_pre_migration_grid(self):
        for value, grid in sorted(PRE_SEAM.items()):
            for seconds, expected in sorted(grid.items(), key=lambda kv: str(kv[0])):
                with self.subTest(model=value, seconds=seconds):
                    probe = {"model": value, "duration_seconds": seconds}
                    self.assertEqual(locks.seam_needed(probe), expected,
                                     "归因：seam_needed 换了 pack 判据（seam_gate），这一格不该动")

    def test_e_seam_gate_really_comes_from_derive_pack_facts(self):
        """已登记非收窄档：判据必须过 ``derive_pack_facts``。掐掉它 → 必须落回本地算式而不是抛。"""
        seen = []
        real = locks._pack_seam_gate

        def spy(pack_id, total):
            seen.append((pack_id, total))
            return real(pack_id, total)

        with mock.patch.object(locks, "_pack_seam_gate", spy):
            self.assertTrue(locks.seam_needed({"model": "h3", "duration_seconds": 45}))
        self.assertIn(("wan3-30", 45), seen, "归因：seam_needed 没走包判据（derive_pack_facts）")
        # 收窄档（2.0 → 15）不能拿包的并集上界 [2,30] 判：30 秒项目必须仍然要缝。
        self.assertTrue(locks.seam_needed({"model": "2.0", "duration_seconds": 30}))
        with mock.patch.object(locks, "_pack_seam_gate", lambda *_a, **_k: ""):
            self.assertTrue(locks.seam_needed({"model": "h3", "duration_seconds": 45}))
            self.assertFalse(locks.seam_needed({"model": "h3", "duration_seconds": 30}))

    def test_f_full_grid_against_the_frozen_pre_migration_snapshot(self):
        """12 档锁值 × 6 档时长的全格对比，基线是**迁移前**那份冻结快照。

        ``tests/fixtures/p2_baseline.json`` 由 P2 证据面在迁移前生成（
        ``P2_WRITE_BASELINE`` 之后没人重写：谁改了行为，那个文件会先红）。这里只读不比文件，
        所以它既是「等价」的第二份独立证据，也提醒后人：动了 locks 判据就要过那两个面。
        """
        path = os.path.join(ROOT, "tests", "fixtures", "p2_baseline.json")
        if not os.path.isfile(path):
            self.skipTest("缺少 %s（P2 证据面的基线），本测试只在本仓有冻结快照时生效" % path)
        with open(path, encoding="utf-8") as handle:
            matrix = json.load(handle)["locks_matrix"]
        for key, row in sorted(matrix.items()):
            value = BASELINE_KEYS.get(key, key)
            with self.subTest(lock=key):
                self.assertEqual(locks.segment_limit(value), row["segment_limit"])
                self.assertEqual(locks.clip_limit(model=value), row["clip_limit_model"])
                self.assertEqual(locks.clip_limit(locks={"model": value}), row["clip_limit_locks"])
                self.assertEqual(locks.pack_limit(model=value), row["pack_limit_model"])
                self.assertEqual(locks.pack_limit(locks={"model": value}), row["pack_limit_locks"])
                for seconds, expected in sorted(row["seam_needed"].items(), key=lambda kv: str(kv[0])):
                    probe = {"model": value,
                             "duration_seconds": None if seconds == "None" else int(seconds)}
                    self.assertEqual(locks.seam_needed(probe), expected,
                                     "seam_needed[%s][%s] 变了" % (key, seconds))
                base = {"model": value, "duration_seconds": 300, "aspect": "9:16",
                        "track": "1", "source": "1", "seams": None}
                prepared = locks.prepare_locks(dict(base))
                self.assertEqual(prepared.get("model"), row["prepare_locks_model"])
                self.assertEqual(prepared.get("seams"), row["prepare_locks_seams_300"])
                question = locks.pending_question({
                    "model": value, "duration_seconds": 300, "aspect": "9:16",
                    "track": "1", "source": "1", "style_look": "x", "combat": "R1",
                    "seams": None,
                }) or {}
                self.assertEqual(question.get("id"), row["pending_question_300"],
                                 "pending_question(300s) 的 %s 档变了：seam_needed 一动，"
                                 "待问清单就跟着动" % key)


class PackTableFallbackTest(unittest.TestCase):
    """C｜读不到包表 = 今天的常数 + 一次告警（**显式**降级，不是静默）。"""

    def test_a_loader_returns_none_when_the_table_cannot_be_read(self):
        import pack_resolver

        with mock.patch.object(pack_resolver, "pack_index",
                               side_effect=pack_resolver.PackError("缺文件")):
            self.assertIsNone(locks._load_route_table())
        with mock.patch.object(pack_resolver, "load_packs", side_effect=RuntimeError("boom")):
            self.assertIsNone(locks._load_route_table())

    def test_b_fallback_keeps_todays_numbers_and_warns_once(self):
        """子进程里把包表指到不存在的文件再 import locks：数字必须是今天的，告警必须只有一条。"""
        body = r"""
import importlib.util, json, logging, sys, os
logging.basicConfig(level=logging.INFO, format="LOG:%(levelname)s:%(message)s")
sys.path.insert(0, sys.argv[1])
spec = importlib.util.spec_from_file_location("pack_resolver",
                                             os.path.join(sys.argv[1], "pack_resolver.py"))
pr = importlib.util.module_from_spec(spec)
sys.modules["pack_resolver"] = pr
spec.loader.exec_module(pr)
pr.PACKS_PATH = os.path.join(sys.argv[1], "config", "definitely_missing_route_packs.json")
pr.load_packs = lambda *a, **k: (_ for _ in ()).throw(
    __import__("pack_resolver").PackError("缺文件"))
import locks
print("JSON", json.dumps({
    "table_ok": locks._ROUTE_TABLE_OK,
    "segment_limits": locks.SEGMENT_LIMITS,
    "default_clip": locks.DEFAULT_CLIP_LIMIT,
    "default_pack": locks.DEFAULT_PACK_LIMIT,
    "clip": [locks.clip_limit(v) for v in ("h3", "2.0", "", "happywan")],
    "pack": [locks.pack_limit(v) for v in ("h3", "2.0", "", "happywan")],
    "segment": [locks.segment_limit(v) for v in ("h3", "2.0", "", "happywan")],
    "seam": [locks.seam_needed({"model": v, "duration_seconds": s})
             for v in ("h3", "2.0", "", "happywan") for s in (30, 45)],
    "ref": [locks.REF_IMAGE_LIMIT, locks.ref_image_limit("wan3-30")],
    "video_total": [locks.REFERENCE_VIDEO_TOTAL_LIMIT,
                    locks.reference_video_total_limit("wan3-30")],
    "continuity": locks.route_continuity("wan3-30"),
}, sort_keys=True))
"""
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, "-c", body, ROOT], capture_output=True,
                              text=True, encoding="utf-8", env=env, cwd=ROOT, timeout=120)
        self.assertEqual(proc.returncode, 0, "子进程 import locks 失败（降级必须不抛）：\n%s"
                         % (proc.stderr or "")[-1500:])
        lines = [line for line in proc.stdout.splitlines() if line.startswith("JSON ")]
        self.assertTrue(lines, "子进程没打出 JSON：\n%s\n%s" % (proc.stdout[-400:], proc.stderr[-800:]))
        got = json.loads(lines[-1][5:])
        warns = [line for line in (proc.stderr + proc.stdout).splitlines() if "LOG:WARNING" in line]
        self.assertEqual(len(warns), 1,
                         "归因：包表读不到时告警条数是 %d（必须正好一条——降级要留痕，但不能刷屏）"
                         % len(warns))
        self.assertIn("路线包表读不到", warns[0])
        self.assertFalse(got["table_ok"])
        self.assertEqual(got["segment_limits"], {"2.5": 30, "2.0": 15, "h3": 30, "wan3": 30, "wan": 30})
        self.assertEqual(got["default_clip"], 30)
        self.assertEqual(got["default_pack"], 30)
        self.assertEqual(got["clip"], [30, 15, 30, 30])
        self.assertEqual(got["pack"], [30, 15, 30, 30])
        self.assertEqual(got["segment"], [30, 15, 0, 0])
        # 顺序 = ("h3","2.0","","happywan") × (30,45)。与迁移前逐格相同：2.0 档 30 秒就要缝，
        # 空锁值与未登记锁值一律不弹缝。
        self.assertEqual(got["seam"], [False, True, True, True, False, False, False, False])
        self.assertEqual(got["ref"], [9, 9])
        self.assertEqual(got["video_total"], [15, 15])
        self.assertEqual(got["continuity"],
                         {"extend": "tail_hint", "reference_video": True, "first_frame": True},
                         "归因：包表读不到时衔接档没有退回出厂默认（_CONTINUITY_FALLBACK）")


class ContinuityCapsEquivalenceTest(unittest.TestCase):
    """D｜``continuity_caps`` 从「substring 猜」搬进包 ``caps.continuity``。"""

    def _with_route(self, route, model_id, call):
        with mock.patch("AI.qwen_api.video_catalog.describe_profile",
                        return_value=("generate", {}, route)), \
                mock.patch("AI.qwen_api.video_catalog.resolve_model_id", return_value=model_id):
            return call()

    def test_a_shipped_route_and_modes_unchanged(self):
        self.assertEqual(rprompts.continuity_caps(), WAN3)
        self.assertEqual(rprompts.continuity_caps("generate"), WAN3)
        self.assertEqual(rprompts.continuity_caps("preview"), WAN3)

    def test_b_catalog_derivation_unchanged(self):
        cases = (
            ({"platform": "qwen", "model": "wan3.0-video"}, "wan3.0-video", WAN3),
            ({"platform": "qwen", "model": "minimax-h3"}, "MiniMax/MiniMax-H3", MINIMAX),
            ({"platform": "omniref", "model": "wan3.0-video"}, "wan3.0-video", MINIMAX),
            ({"platform": "omniref", "model": "minimax-h3"}, "MiniMax/MiniMax-H3", MINIMAX),
            ({"model": "minimax-h3"}, "MiniMax/MiniMax-H3", MINIMAX),
            ({"platform": "qwen", "model": "no-such-model"}, "no-such-model", WAN3),
        )
        for route, model_id, expected in cases:
            with self.subTest(route=route):
                got = self._with_route(route, model_id, lambda: rprompts.continuity_caps())
                self.assertEqual(got, expected,
                                 "归因：路由认包（protocol.platform/model）或三键归一变了")

    def test_c_unreadable_catalog_still_ships_wan3(self):
        with mock.patch("AI.qwen_api.video_catalog.describe_profile",
                        side_effect=RuntimeError("boom")):
            self.assertEqual(rprompts.continuity_caps(), WAN3)
            self.assertFalse(rprompts._clearly_minimax_h3_only())

    def test_d_explicit_pack_id_and_extend_tristate(self):
        """显式 pack_id：``extend`` 三态 → 布尔 ``bool(!= "none")``；只有这一条路读包。"""
        self.assertEqual(rprompts.continuity_caps(pack_id="wan3-30"), WAN3)
        self.assertEqual(rprompts.continuity_caps(pack_id="happywan-45"), WAN3)
        self.assertEqual(rprompts.continuity_caps(pack_id="minih3-15")["extend"], False)
        self.assertEqual(rprompts._continuity_shape("seedance-prompts")["extend"], True)
        self.assertEqual(rprompts._continuity_shape("minih3-15")["extend"], False)
        self.assertEqual(set(rprompts.CONTINUITY_KEYS),
                         set(rprompts.continuity_caps(pack_id="wan3-30")))

    def test_e_no_more_substring_guessing_in_prompts(self):
        source = open(os.path.join(ROOT, "end", "render", "prompts.py"), encoding="utf-8").read()
        for needle in ('"wan3" in blob', '"minimax" in blob', "in blob.lower()"):
            self.assertNotIn(needle, source,
                             "归因：prompts.py 里又出现按模型名子串猜路线的判据 %r" % needle)

    def test_f_clearly_minimax_only_matches_pre_migration(self):
        def both(route):
            def describe(profile, env_path=None):
                del env_path, profile
                return "generate", {}, route

            def resolve(token, env_path=None):
                del env_path
                return "MiniMax/MiniMax-H3" if "minimax" in str(token) else str(token)

            with mock.patch("AI.qwen_api.video_catalog.describe_profile", describe), \
                    mock.patch("AI.qwen_api.video_catalog.resolve_model_id", resolve):
                return rprompts._clearly_minimax_h3_only()

        self.assertTrue(both({"model": "minimax-h3"}))
        self.assertFalse(both({"model": "wan3.0-video"}))
        self.assertFalse(both({"model": "no-such-model"}))
        self.assertFalse(both({"platform": "omniref", "model": "wan3.0-video"}))


class ReferenceImageCapTest(unittest.TestCase):
    """E｜参考图张数：包值单源，有效值仍 8/9（``ref.image=50`` 不许接进现网）。"""

    def test_a_vendor_ceiling_is_the_pack_value(self):
        self.assertEqual(rprompts.H3_MAX_REFERENCE_IMAGES, 9)
        self.assertEqual(seam_ledger.H3_MAX_REFERENCE_IMAGES, 9)
        self.assertEqual(rprompts.ref_image_limit("wan3-30"), 9)
        self.assertEqual(rprompts.ref_image_limit("minih3-15"), 9)
        self.assertEqual(rprompts.ref_image_limit("happywan-45"), 50)

    def test_b_effective_cap_is_the_delivery_quota_not_the_ceiling(self):
        """S4 之后：有效值 = `min(厂商天花板, 本路线交付配额)`，**不是**恒等于 8。

        这条原来叫 "stays eight for every route"，钉的是 WS1 那句"不许把 50 接进现网"。
        S4 把交付配额改成路线驱动，断言要跟着换，但保护目标一个字没松：
        厂商天花板 50 仍然不许漏进提交链路——它只能被 `ui.ref_slots.image`（现值 20）夹住。

        三条路线逐位不变是刻意的：wan3-30 / minih3-15 / seedance-prompts 仍是 8，
        S4 的 delta 只落在 happywan-45（8 → 20）。
        """
        pids = ("wan3-30", "minih3-15", "happywan-45", "seedance-prompts")
        self.assertEqual(rprompts.effective_ref_image_cap(), 8, "没路线身份 = 默认包 = 8")
        self.assertEqual([rprompts.effective_ref_image_cap(x) for x in ("wan3-30", "minih3-15",
                          "seedance-prompts")], [8, 8, 8], "S4 不该动这三条路线")
        self.assertEqual(rprompts.effective_ref_image_cap("happywan-45"), 20,
                         "happywan-45 的交付位是 20（包 ui.ref_slots.image），不是 8 也不是 50")
        self.assertEqual(seam_ledger.reference_id_cap(), 8)
        caps = [rprompts.effective_ref_image_cap(x) for x in pids]
        self.assertNotIn(50, caps, "归因：厂商天花板 50 漏进提交链路（交付配额那一层被摘早了）")
        from locks import ref_image_limit
        for cap, pid in zip(caps, pids):
            self.assertLessEqual(cap, int(ref_image_limit(pid)),
                                 "%s 有效值 %s 超过厂商天花板，厂商会拒" % (pid, cap))

    def test_c_single_source_one_formula(self):
        """三处只有一处算式：seam_ledger.reference_id_cap 必须是 prompts 那个函数的薄壳。"""
        self.assertEqual(seam_ledger.reference_id_cap(), rprompts.effective_ref_image_cap())
        source = open(os.path.join(ROOT, "end", "seam_ledger.py"), encoding="utf-8").read()
        self.assertNotIn("min(int(MAX_SHOT_REFERENCES)", source,
                         "归因：seam_ledger 里还留着自己算的 min（三处各写）")
        self.assertNotIn("H3_MAX_REFERENCE_IMAGES = 9", source,
                         "归因：seam_ledger 又写了一份字面 9")
        ids = ["图%d" % index for index in range(1, 13)]
        self.assertEqual(len(seam_ledger.cap_reference_ids(ids)), 8)

    def test_d_unregistered_pack_reports_instead_of_silently_using_9(self):
        with self.assertRaises(ValueError):
            rprompts.effective_ref_image_cap("base")


class ReferenceVideoTotalTest(unittest.TestCase):
    """F｜截尾秒数：改名 + 取值来自包，缺省仍 15。"""

    def test_a_default_is_still_fifteen(self):
        self.assertEqual(rffmpeg.REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS, 15)
        self.assertEqual(rffmpeg.REFERENCE_VIDEO_TAIL_SECONDS, 15)
        self.assertIs(rffmpeg.REFERENCE_VIDEO_TAIL_SECONDS,
                      rffmpeg.REFERENCE_VIDEO_TOTAL_LIMIT_SECONDS)
        self.assertEqual(rffmpeg.reference_video_total_limit("happywan-45"), 45)
        self.assertEqual(rffmpeg.reference_video_total_limit("wan3-30"), 15)

    def test_b_signature_default_and_explicit_argument(self):
        import inspect

        params = inspect.signature(rffmpeg.ffmpeg_tail_clip).parameters
        self.assertEqual(params["seconds"].default, 15)
        self.assertIsNone(rffmpeg.ffmpeg_tail_clip("/definitely/not/here.mp4",
                                                   "/tmp/ws1-tail-none.mp4"))
        self.assertIsNone(rffmpeg.ffmpeg_tail_clip("/definitely/not/here.mp4",
                                                   "/tmp/ws1-tail-none.mp4", seconds=45))
        self.assertFalse(os.path.exists("/tmp/ws1-tail-none.mp4"))


class ImportFaceTest(unittest.TestCase):
    """G｜门面与边界：end/locks 镜像、shim、以及 end/ 不出现模型名路由判据。"""

    def test_a_end_locks_mirror(self):
        from end import locks as end_locks

        for name in ("SEGMENT_LIMITS", "DEFAULT_CLIP_LIMIT", "clip_limit", "pack_limit",
                     "segment_limit", "seam_needed", "ref_image_limit",
                     "reference_video_total_limit", "route_pack_id", "route_continuity"):
            self.assertTrue(hasattr(end_locks, name), "end/locks.py 门面少了 %s" % name)
        self.assertEqual(end_locks.SEGMENT_LIMITS, locks.SEGMENT_LIMITS)
        self.assertEqual(end_locks.pack_limit("2.0"), 15)

    def test_b_render_loop_facade_still_same_objects(self):
        from end import render_loop

        self.assertIs(render_loop.H3_MAX_REFERENCE_IMAGES, rprompts.H3_MAX_REFERENCE_IMAGES)
        self.assertIs(render_loop.REFERENCE_VIDEO_TAIL_SECONDS, rffmpeg.REFERENCE_VIDEO_TAIL_SECONDS)
        self.assertIs(render_loop.ffmpeg_tail_clip, rffmpeg.ffmpeg_tail_clip)
        self.assertIs(render_loop.continuity_caps, rprompts.continuity_caps)

    def test_c_pack_reads_in_end_go_through_the_root_single_source(self):
        """本轮把包读取收在根级 locks.py：end/ 三面不直接 import 解析器（普查/守卫都靠这个）。"""
        for rel in ("end/render/prompts.py", "end/seam_ledger.py", "end/render/ffmpeg.py"):
            text = open(os.path.join(ROOT, rel), encoding="utf-8").read()
            self.assertNotIn("import pack_resolver", text, "%s 绕过 locks.py 直接读解析器" % rel)


class NextRoundInterfaceTest(unittest.TestCase):
    """H｜下一轮（划分裁决）要从我这里接走的接口，先钉住形状。

    这些是本轮新开的唯一出口：包的 packing 偏好与派生事实都从根级 locks.py 出去，
    end/ 三面不再自己 import 解析器（tests/test_p2_equivalence.py 的结构守卫也认这一条）。
    """

    def test_a_route_packing_is_the_merged_packing_block(self):
        import pack_resolver

        self.assertEqual(set(locks.route_packing("wan3-30")),
                         set(pack_resolver.resolve_pack("wan3-30").packing))
        self.assertEqual(locks.route_packing("wan3-30")["prefer"], "fill_target")
        self.assertEqual(locks.route_packing("happywan-45")["prefer"], "fewest_units")
        self.assertEqual(locks.route_packing("minih3-15")["decider"], "dp")
        self.assertEqual(locks.route_packing("minih3-15")["fallback"], "none")
        self.assertEqual(locks.route_packing("no-such-pack"), {})

    def test_b_route_facts_carries_the_derived_grid(self):
        facts = locks.route_facts("wan3-30", 300)
        self.assertEqual((facts["unit_min"], facts["unit_max"], facts["min_units"]), (2, 30, 10))
        self.assertEqual(facts["seam_gate"], "multi")
        self.assertEqual(facts["tail_seconds"], 30)
        self.assertEqual(locks.route_facts("wan3-30", 30)["seam_gate"], "none")
        self.assertEqual(locks.route_facts("no-such-pack", 30), {})

    def test_c_default_pack_when_nothing_is_passed(self):
        self.assertEqual(locks.route_facts(total_seconds=45)["seam_gate"], "multi")
        self.assertEqual(locks.route_pack_id(locks={"model": "2.0"}), "seedance-prompts")
        self.assertEqual(locks.route_pack_id(model=""), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
