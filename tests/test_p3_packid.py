# -*- coding: utf-8 -*-
"""P3 · pack id 成为一等判据 + catalog 互校默认化。

本轮清的是上一轮有意留下的两处接缝（都在 docstring 里留了 TODO）：

  A **pack id 进判据**：``locks.clip_limit`` / ``pack_limit`` / ``segment_limit`` 过去只认
    ``alias_of`` 里那五个旧锁值，于是 ``locks.model = "happywan-45"`` 这条路线上能力卡写 45、
    指令行写 30——与刚修掉的「2.0 档提示词说 30 而 DP 按 15 分组」是同一个 bug 的新实例。
    查表序：先 ``pack_index()``（命中即按包）→ 再 ``alias_of`` 翻译 → 都不中才落 fallback。
    显式入口 ``locks.route_unit_max(pack_id_or_lock, total_seconds)`` 供
    ``end/stage_runner.effective_unit_max`` 用；注入点加了**指令行 vs 能力卡**的一致性断言
    （``RouteNumberConflict``），不一致即抛，不再静默发给模型。

  B **catalog 互校默认开**：``lint()`` 的 ``check_catalog`` 默认 True，路线包与
    ``config/video_catalog.json`` 的时长边界从此互校（只改一边必红）。``False`` 是留给
    「catalog 不在盘上」的打包形态的逃生门，本文件把这个门也钉住。

纪律（lead 2026-12-09）：不改 ``config/video_catalog.json``、不改 ``config/route_packs.json``、
不改 DP 语义（``minih3-15`` 的 ``decider="dp"`` 原样）。catalog 那条真实缺口只**报**不修。

跑法：
  .venv-test/bin/python -m pytest tests/test_p3_packid.py -q -o addopts= -p no:warnings
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import locks as locks_mod                                              # noqa: E402
import pack_resolver as pr                                             # noqa: E402
from end import stage_runner as sr                                     # noqa: E402

CATALOG_PATH = os.path.join(REPO, "config", "video_catalog.json")
PACKS_PATH = os.path.join(REPO, "config", "route_packs.json")
# 旧锁值那一格一个都不许动（tests/test_ws1_equivalence.py 的 PRE_LIMITS 同样钉这张表）。
LEGACY_LOCKS = {"h3": 30, "wan3": 30, "wan": 30, "2.5": 30, "2.0": 15, "": 30}
# pack id 直接进判据（本文件的主案）：包 limits.unit_seconds[1]。
PACK_IDS = {"happywan-45": 45, "wan3-30": 30, "minih3-15": 15, "seedance-prompts": 30}
# 未登记的写法：pack id 打错 / 只写族名，一律不许被「就近」翻译成某条包（那是新的静默降级）。
UNREGISTERED = ("happywan", "no-such-model", "wan3-45", "seedance")


class PackIdIsFirstClassTest(unittest.TestCase):
    """A1｜三个函数都吃 pack id，旧锁值一格没动。"""

    def test_a_clip_limit_accepts_pack_ids(self):
        for pack_id, want in sorted(PACK_IDS.items()):
            with self.subTest(pack=pack_id):
                self.assertEqual(want, locks_mod.clip_limit(pack_id),
                                 "clip_limit(%r) 没按包算（旧行为恒回默认格 30）" % pack_id)
                self.assertEqual(want, locks_mod.pack_limit(pack_id),
                                 "pack_limit(%r) 同上：分组用的就是这个数" % pack_id)
                self.assertEqual(want, locks_mod.segment_limit(pack_id),
                                 "segment_limit(%r) 未登记 → 0，段缝判定就此失效" % pack_id)

    def test_b_legacy_lock_values_are_untouched(self):
        """旧锁值族（含空槽）必须一格不动：本轮只放开 pack id，不重算已登记的路线。"""
        for value, want in sorted(LEGACY_LOCKS.items()):
            with self.subTest(model=value):
                self.assertEqual(want, locks_mod.clip_limit(value), "clip_limit(%r) 漂了" % value)
                self.assertEqual(want, locks_mod.pack_limit(value), "pack_limit(%r) 漂了" % value)
            self.assertEqual(want, locks_mod.clip_limit(locks={"model": value}))
        self.assertEqual({"2.5": 30, "2.0": 15, "h3": 30, "wan3": 30, "wan": 30},
                         locks_mod.SEGMENT_LIMITS,
                         "SEGMENT_LIMITS 的键集/值是 tests/test_route_packs.py 按字面正则读的白名单")
        self.assertEqual(0, locks_mod.segment_limit(""), "空锁值不是一条路线（否则未选模型就凭空弹缝）")

    def test_c_unregistered_identity_keeps_the_fallback(self):
        """打错的 pack id 不许被就近翻译：clip/pack 落默认格，segment 落 0。"""
        for value in UNREGISTERED:
            with self.subTest(identity=value):
                self.assertEqual(30, locks_mod.clip_limit(value), "%r 被就近认成了某条包" % value)
                self.assertEqual(30, locks_mod.pack_limit(value))
                self.assertEqual(0, locks_mod.segment_limit(value))
                self.assertEqual(0, locks_mod.route_unit_max(value, 60))

    def test_d_locks_dict_identity_precedence(self):
        """locks dict：``route.pack`` 优先于 legacy 锁值；锁值只在**同包**内做 duration_variants 收窄。"""
        self.assertEqual(45, locks_mod.clip_limit(locks={"route": {"pack": "happywan-45"}, "model": "h3"}),
                         "route.pack 是路线身份（同 end/stage_runner.route_pack 的优先级）")
        self.assertEqual(15, locks_mod.clip_limit(
            locks={"route": {"pack": "seedance-prompts"}, "model": "2.0"}),
            "同包的 duration_variants 收窄档压过包的并集上界（30），否则 2.0 档又开始撒谎")
        self.assertEqual(15, locks_mod.clip_limit(locks={"model": "minih3-15"}))
        self.assertEqual(30, locks_mod.clip_limit(locks={}), "无锁值 = 默认包那一格")

    def test_e_route_unit_max_is_the_explicit_entry(self):
        """``route_unit_max`` = 该路线该总时长下的有效单段上限；认不出路线 → 0（不编数）。"""
        for pack_id, want in sorted(PACK_IDS.items()):
            with self.subTest(pack=pack_id):
                self.assertEqual(want, locks_mod.route_unit_max(pack_id))
                self.assertEqual(want, locks_mod.route_unit_max(pack_id, 30))
                self.assertEqual(want, locks_mod.route_unit_max(pack_id, 300))
        for value, want in sorted(LEGACY_LOCKS.items()):
            if not value:
                self.assertEqual(0, locks_mod.route_unit_max(value), '空槽没有路线事实 → 0，不是 30')
                continue
            with self.subTest(model=value):
                self.assertEqual(want, locks_mod.route_unit_max(value, 60))
        self.assertEqual(45, locks_mod.route_unit_max({"route": {"pack": "happywan-45"}}, 60))
        self.assertEqual(0, locks_mod.route_unit_max({}, 60))
        self.assertEqual(0, locks_mod.route_unit_max(None))
        # 与 clip_limit 同源：同一个身份两个函数不许给两个数
        for identity in sorted(PACK_IDS) + sorted(k for k in LEGACY_LOCKS if k):
            self.assertEqual(locks_mod.route_unit_max(identity, 60), locks_mod.clip_limit(identity))

    def test_f_seam_needed_follows_the_pack(self):
        """45 秒路线的段缝判定跟着包走：装得下就不弹缝，装不下才弹（旧行为恒不弹）。"""
        cases = ((30, False), (45, False), (60, True), (300, True))
        for total, want in cases:
            with self.subTest(total=total):
                self.assertEqual(want, locks_mod.seam_needed({"model": "happywan-45", "duration_seconds": total}))
        self.assertTrue(locks_mod.seam_needed({"route": {"pack": "minih3-15"}, "duration_seconds": 60}),
                        "pack id 写进 route 也要问得出段缝（否则 60 秒的 15 秒路线当单段）")
        self.assertTrue(locks_mod.seam_needed({"model": "2.0", "duration_seconds": 30}),
                        "旧锁值 2.0 的收窄档（15）不许被并集 30 顶掉")


class InstructionCardAgreementTest(unittest.TestCase):
    """A2｜注入点的一致性断言：指令行秒数 == 同一 total 下能力卡的 unit_max。"""

    def _card_cap(self, locks):
        return sr.card_unit_max(sr.route_card_block(locks, "feed"))

    def test_a_numbers_agree_per_route(self):
        for locks in ({"model": "h3"}, {"model": "2.0"}, {"model": "2.5"}, {"model": "2.0", "duration_seconds": 60},
                      {"model": "happywan-45"}, {"model": "happywan-45", "duration_seconds": 60},
                      {"model": "minih3-15", "duration_seconds": 60},
                      {"route": {"pack": "happywan-45"}, "model": "h3", "duration_seconds": 40}, {}):
            with self.subTest(locks=locks):
                effective = sr.effective_unit_max(locks)
                self.assertEqual(effective, self._card_cap(locks),
                                 "指令行/effective 与能力卡不同源：%r → effective=%s card=%s"
                                 % (locks, effective, self._card_cap(locks)))

    def test_b_feed_instruction_states_the_route_number(self):
        """旧洞的原样复现检查：45 路线上指令行必须写 45（旧行为写 30，卡写 45）。

        带秒数的那一行只在**万相壳**的 feed 指令里（``_feed_wan_instruction`` → ``feed_last_cut_line``）；
        壳按 ``model`` 选，路线按 ``route.pack`` 定，所以这里用 ``{"model": "h3", "route": {"pack": …}}``
        这条真实组合（``locks.route.pack`` 优先于 legacy 锁值，与 ``route_pack`` 同口径）。
        """
        locks = {"model": "h3", "route": {"pack": "happywan-45"}, "duration_seconds": 60}
        text = sr.stage_instruction("feed", locks)
        self.assertIn("最后一刀不超过 45 秒", text, text[-600:])
        self.assertIn("单段时长窗 2–45 秒", text)
        self.assertEqual(45, sr.effective_unit_max({"model": "happywan-45"}))
        self.assertEqual(15, sr.effective_unit_max({"route": {"pack": "minih3-15"}}))
        self.assertEqual(15, sr.effective_unit_max({"model": "2.0"}), "2.0 档收窄档没退化")
        self.assertEqual(30, sr.effective_unit_max(), "空锁值 = 默认包那一格，不是 0")
        # 壳不带数（即梦壳那句指向能力卡）：两侧仍要同口径，否则注入点抛
        seedance = sr.stage_instruction("feed", {"model": "2.0", "duration_seconds": 60})
        self.assertIn("秒数就在下面「本路线能力」那一节", seedance)
        self.assertIn("一律按 15 秒执行", seedance)

    def test_c_assertion_raises_on_a_one_sided_change(self):
        """核心防回归：两侧不同源必须**抛**，不是发一稿自相矛盾的提示词。"""
        original = sr.effective_unit_max
        try:
            sr.effective_unit_max = lambda locks=None: 30        # 模拟「clip_limit 又不认包了」
            with self.assertRaises(sr.RouteNumberConflict) as ctx:
                sr.stage_instruction("feed", {"model": "happywan-45", "duration_seconds": 60})
            self.assertIn("45", str(ctx.exception))
            self.assertIn("30", str(ctx.exception))
        finally:
            sr.effective_unit_max = original

    def test_d_card_without_a_number_is_not_a_conflict(self):
        """包没写 limits.unit_seconds（base）：卡里没数可比，放行而不是编一个数炸门。"""
        self.assertIsNone(sr.card_unit_max("- 单段时长窗：本包未声明 limits.unit_seconds。"))
        self.assertIsNone(sr.assert_card_matches_instruction({"route": {"pack": "base"}},
                                                            "最后一刀不超过 30 秒", "随便两句没有数的话"))

    def test_e_narrowing_note_is_the_effective_cap(self):
        """seedance 2.0 档：卡按包口径写 30，靠同节的收窄补注落到 15——补注就是生效值。"""
        locks = {"model": "2.0", "duration_seconds": 60}
        block = sr.route_card_block(locks, "feed")
        self.assertIn("单段时长窗 2–30 秒", block)
        self.assertIn("收窄到单段上限 15 秒", block)
        self.assertEqual(15.0, sr.card_unit_max(block))
        self.assertIn("最后一刀不超过 15 秒", sr.feed_last_cut_line(locks))
        self.assertIn("一律按 15 秒执行", block)
        # 同一件事在 route.pack 真源形态下也一样：包给并集 30、锁值收窄到 15，两侧同数
        routed = {"model": "2.0", "route": {"pack": "seedance-prompts"}, "duration_seconds": 60}
        self.assertEqual(15, sr.effective_unit_max(routed))
        self.assertEqual(15.0, sr.card_unit_max(sr.route_card_block(routed, "feed")))
        self.assertIn("最后一刀不超过 15 秒", sr.feed_last_cut_line(routed))


class DpWindowForMiniH3Test(unittest.TestCase):
    """A3｜``minih3-15`` 的 ``packing.decider = "dp"``：DP 实际用的窗（只报现状，不改语义）。"""

    def test_a_dp_groups_on_the_pack_window(self):
        self.assertEqual("dp", pr.resolve_pack("minih3-15").packing.get("decider"))
        shots = [5.0] * 8                                     # 40 秒镜头表
        groups = sr.group_shot_durations(shots, locks={"model": "minih3-15"})
        sums = [sum(g) for g in groups]
        self.assertEqual([10.0, 15.0, 15.0], sums,
                         "DP 窗变了：本条记录的是现状（改判属 PR-6），动它必须写明理由")
        self.assertTrue(all(total <= 15 for total in sums), "DP 按 15 分组（不是旧行为的 30）")

    def test_b_the_plan_note_and_dp_agree(self):
        from Agents.workers.feed.plan import _packing_numbers

        numbers = _packing_numbers({"locks": {"model": "minih3-15", "duration_seconds": 60},
                                    "shots": [{"id": "S%02d" % i, "duration": 5} for i in range(1, 9)]})
        self.assertEqual(15, numbers["unit_max"])
        self.assertEqual(15, numbers["target"])
        self.assertEqual(sr.effective_unit_max({"model": "minih3-15"}), numbers["unit_max"],
                        "note 说的数与 DP 分组用的数必须同一格（旧行为：note 15 / DP 30）")


class LintCatalogByDefaultTest(unittest.TestCase):
    """B｜``lint()`` 默认互校 catalog：默认开 + ``False`` 逃生门 + 缺陷必被抓。"""

    def test_a_signature_default(self):
        import inspect

        default = inspect.signature(pr.lint).parameters["check_catalog"].default
        self.assertIs(True, default, "catalog 互校必须默认开（只改一边不被发现 = 老病复发）")

    def test_b_real_data_is_clean_under_the_default(self):
        """真实数据在默认口径下的红项清单（本条是**现状记录**，不是理想值）。

        p3-channel 已把 bailian / happywan-prime / preview-480 / generate-720 注册进 catalog，
        所以 happywan-45 的协议四条键现在都齐了。哪天有人「只改一边」，这里就会红。
        """
        catalog = json.load(open(CATALOG_PATH, encoding="utf-8"))
        pack = pr.pack_index()["happywan-45"]
        protocol = pack.get("protocol") or {}
        self.assertIn(protocol.get("platform"), catalog.get("platforms") or {})
        self.assertIn(protocol.get("model"), catalog.get("models") or {})
        for slot, name in (protocol.get("profiles") or {}).items():
            self.assertIn(name, catalog.get("profiles") or {}, "profiles.%s=%r 未注册" % (slot, name))
        model = (catalog.get("models") or {}).get(protocol["model"]) or {}
        self.assertEqual([model.get("duration_min"), model.get("duration_max")],
                         list((pack.get("limits") or {}).get("unit_seconds") or []),
                         "catalog 的时长边界与包 limits.unit_seconds 不同源")
        drift = [x for x in pr.lint() if "未注册" in x or "不同源" in x]
        self.assertEqual([], drift, "默认 lint 的 catalog 互校报红：%s" % (drift,))
        self.assertEqual([], [x for x in drift if "happywan-45" in x])

    def test_c_a_one_sided_catalog_change_is_red_by_default(self):
        """只改 catalog（删掉 model 条目）→ 默认 lint() 必红；不需要调用方记得传 check_catalog。"""
        catalog = json.load(open(CATALOG_PATH, encoding="utf-8"))
        model = (pr.pack_index()["happywan-45"].get("protocol") or {}).get("model")
        root = tempfile.mkdtemp(prefix="p3-catalog-")
        self.addCleanup(shutil.rmtree, root, True)
        mutated = json.loads(json.dumps(catalog))
        (mutated.get("models") or {}).pop(model, None)
        path = os.path.join(root, "video_catalog.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(mutated, handle, ensure_ascii=False)
        original = pr.CATALOG_PATH
        pr.CATALOG_PATH = original.__class__(path)
        try:
            named = [p for p in pr.lint() if "happywan-45" in p and model in p]
            self.assertTrue(named, "删掉 catalog 里的 %r 后默认 lint 没点名" % model)
            self.assertTrue([p for p in named if "未注册" in p], named)
            self.assertEqual([], [p for p in pr.lint(check_catalog=False)
                                  if "happywan-45" in p and model in p],
                             "逃生门失效：check_catalog=False 仍在校 catalog")
        finally:
            pr.CATALOG_PATH = original

    def test_d_a_one_sided_pack_change_is_red_by_default(self):
        """只改包（unit_seconds 上界漂到 25）→ 默认 lint() 报「不同源」；改 catalog 那一侧同一条抓。"""
        doc = json.load(open(PACKS_PATH, encoding="utf-8"))
        pack = next(item for item in doc["packs"] if item.get("id") == "wan3-30")
        pack["limits"]["unit_seconds"] = [2, 25]
        for slot in ("unit_max_seconds",):
            if isinstance(pack.get("slots"), dict) and slot in pack["slots"]:
                pack["slots"][slot] = 25
        root = tempfile.mkdtemp(prefix="p3-packs-")
        self.addCleanup(shutil.rmtree, root, True)
        path = os.path.join(root, "route_packs.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False)
        named = [p for p in pr.lint(path) if "不同源" in p and "wan3-30" in p]
        self.assertTrue(named, "包的 unit_seconds 漂了却没与 catalog 对账：%s" % (pr.lint(path)[:4],))
        self.assertTrue([p for p in named if "duration_max" in p], named)

    def test_e_missing_catalog_is_named_not_silent(self):
        """默认口径下 catalog 不在盘上 = 点名红项（打包形态请显式 check_catalog=False）。"""
        root = tempfile.mkdtemp(prefix="p3-nocatalog-")
        self.addCleanup(shutil.rmtree, root, True)
        original = pr.CATALOG_PATH
        pr.CATALOG_PATH = original.__class__(os.path.join(root, "video_catalog.json"))
        try:
            self.assertTrue([p for p in pr.lint() if "video_catalog" in p],
                            "缺 catalog 被静默放行：默认口径下必须点名")
            self.assertEqual([], [p for p in pr.lint(check_catalog=False) if "video_catalog" in p])
        finally:
            pr.CATALOG_PATH = original

    def test_f_generated_index_does_not_chase_the_catalog(self):
        """生成索引不吃 catalog：否则改一边会同时红「互校」+「索引过期」，成了死循环。

        ``lint()`` 的 index_check 在 extend catalog **之前**渲染期望全文，所以
        ``render_index()`` 自取问题清单时必须显式 ``check_catalog=False``（本轮配套改动）。
        """
        index_path = os.path.join(REPO, "docs", "schema", "pack-skill-index.md")
        self.assertEqual(pr.render_index(), open(index_path, encoding="utf-8").read(),
                         "docs/schema/pack-skill-index.md 与 render_index() 不再逐字节相同")
        catalog = json.load(open(CATALOG_PATH, encoding="utf-8"))
        model = (pr.pack_index()["happywan-45"].get("protocol") or {}).get("model")
        mutated = json.loads(json.dumps(catalog))
        (mutated.get("models") or {}).pop(model, None)
        root = tempfile.mkdtemp(prefix="p3-index-")
        self.addCleanup(shutil.rmtree, root, True)
        path = os.path.join(root, "video_catalog.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(mutated, handle, ensure_ascii=False)
        original = pr.CATALOG_PATH
        pr.CATALOG_PATH = original.__class__(path)
        try:
            problems = pr.lint()
            self.assertTrue([p for p in problems if "未注册" in p], "注入的 catalog 缺陷没进红项")
            rendered = pr.render_index()
            self.assertNotIn("未注册", rendered,
                            "catalog 互校项被写进了生成索引：索引会随 catalog 漂移一起过期")
            self.assertNotIn("与 limits.unit_seconds 不同源", rendered, rendered[:200])
            self.assertEqual([], [p for p in problems if "pack-skill-index" in p],
                             "catalog 漂移顺带把索引也判过期（两条红互相纠缠）")
        finally:
            pr.CATALOG_PATH = original


class NoSecondTruthSourceTest(unittest.TestCase):
    """收尾｜本轮不留第二个真源：TODO 已删，装配函数体里也没长出模型名判据。"""

    def test_a_the_p2_todo_is_gone(self):
        text = open(os.path.join(REPO, "end", "stage_runner.py"), encoding="utf-8").read()
        self.assertNotIn("TODO(P2-划分裁决)", text,
                         "接缝还挂着 TODO：effective_unit_max 已经改读 route_unit_max 了")

    def test_b_locks_exports_the_new_entry(self):
        self.assertTrue(callable(getattr(locks_mod, "route_unit_max", None)))

    def test_c_end_locks_reexports(self):
        from end import locks as end_locks

        self.assertEqual(45, end_locks.clip_limit("happywan-45"))
        self.assertEqual(15, end_locks.pack_limit(locks={"route": {"pack": "minih3-15"}}))


if __name__ == "__main__":
    unittest.main()
