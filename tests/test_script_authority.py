"""Pro P0：确认版本 + 剧情权结构规则 + 归属路由（acceptance §3.5 P1/P2/P3/P6/P8）。

离线纯函数测试，不调模型、不接 PG。诚实边界用例
``test_semantic_rewrite_is_NOT_detected_HONEST_BOUNDARY`` 钉住：结构规则不是语义裁判，
动机改写/情绪基调漂移/因果对调但句子还在 → 必须返回通过。
"""

import tempfile
import unittest
from pathlib import Path

from end import script_authority as sa
from end.script_review import content_hash
from end import tier
from tests.offline_guard import install, uninstall
from tests.test_asset_slot_fill import DRAFT_FILLED


def setUpModule():
    install()


def tearDownModule():
    uninstall()


SCRIPT = "# 第001集｜测试\n\n出场：女主、男主\n\n女主：你好，欢迎来到我家。\n\n▲ 女主走进房间。\n"


class ConfirmVersionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_confirm_records_hash_version_source_time(self):
        rec = sa.confirm(self.folder, "正文", "剧本门")
        self.assertEqual(set(rec), {"hash", "version", "source", "at"})
        self.assertEqual(rec["hash"], content_hash("正文"))
        self.assertEqual(rec["version"], 1)
        self.assertEqual(rec["source"], "剧本门")
        self.assertTrue(rec["at"], "确认时间必须存在")
        # 再次确认 version 递增；来源可换。
        rec2 = sa.confirm(self.folder, "正文2", "revise")
        self.assertEqual(rec2["version"], 2)
        self.assertEqual(rec2["source"], "revise")
        # 来源白名单外的值安全兜底。
        rec3 = sa.confirm(self.folder, "正文3", "其它来源")
        self.assertEqual(rec3["source"], "剧本门")

    def test_text_change_invalidates_until_reconfirm(self):
        sa.confirm(self.folder, "正文", "剧本门")
        self.assertTrue(sa.is_current(self.folder, "正文"))
        self.assertFalse(sa.is_current(self.folder, "正文变了"), "正文变即失效")
        sa.confirm(self.folder, "正文变了", "剧本门")
        self.assertTrue(sa.is_current(self.folder, "正文变了"), "重新确认后恢复")

    def test_current_is_pure_read_and_does_not_write(self):
        self.assertIsNone(sa.current(self.folder), "无确认版本返回 None")
        self.assertFalse(
            (self.folder / "script_version.json").exists(),
            "current() 是纯读，绝不在读取时写盘",
        )

    def test_downstream_carries_version_and_mismatch_is_not_current(self):
        self.assertIsNone(sa.downstream_version(self.folder, "正文"), "未确认 → 不标版本")
        sa.confirm(self.folder, "正文", "剧本门")
        stamp = sa.downstream_version(self.folder, "正文")
        self.assertEqual(stamp["version"], 1)
        self.assertEqual(stamp["hash"], content_hash("正文"))
        self.assertTrue(stamp["current"])
        stale = sa.downstream_version(self.folder, "正文被下游写前又改了")
        self.assertEqual(stale["version"], 1)
        self.assertFalse(stale["current"], "正文已变 → 不标「最新」")


class NarrativeAuthorityTest(unittest.TestCase):
    def test_downstream_cannot_write_script(self):
        confirmed = "# 第001集\n\n出场：女主\n"
        result = sa.check(confirmed, {"script": "被改写的剧本"}, "storyboard")
        self.assertFalse(result["ok"])
        self.assertTrue(result["escalate"])
        self.assertTrue(any("script" in d for d in result["diffs"]))

    def test_script_sources_may_write_script(self):
        confirmed = "# 第001集\n\n出场：女主\n"
        for source in ("script", "script_revise", "script_gate_confirm"):
            result = sa.check(confirmed, {"script": "新一版"}, source)
            self.assertTrue(result["ok"], source)

    def test_quoted_dialogue_removed_is_flagged(self):
        confirmed = "# 第001集\n\n出场：女主\n\n女主：「把灯关掉。」\n"
        removed = sa.check(confirmed, "女主走进房间，什么都没说。\n", "storyboard")
        self.assertFalse(removed["ok"])
        self.assertTrue(removed["escalate"])
        self.assertTrue(any("台词" in d for d in removed["diffs"]))
        # 换成另一句同样命中。
        replaced = sa.check(confirmed, "女主：「把灯打开。」\n", "storyboard")
        self.assertFalse(replaced["ok"])
        self.assertTrue(any("把灯关掉" in d for d in replaced["diffs"]))

    def test_dialogue_kept_is_not_flagged(self):
        confirmed = "# 第001集\n\n出场：女主\n\n女主：你好。\n"
        result = sa.check(confirmed, "女主推门说：你好。\n", "storyboard")
        self.assertTrue(result["ok"], result["diffs"])
        self.assertEqual(result["diffs"], [])

    def test_character_name_added_or_removed_is_flagged(self):
        confirmed = "# 第001集\n\n出场：女主、男主\n\n▲ 女主看着男主。\n"
        removed = sa.check(confirmed, "女主走进房间。\n", "asset")
        self.assertFalse(removed["ok"])
        self.assertTrue(any("男主" in d and "消失" in d for d in removed["diffs"]))
        added = sa.check(confirmed, "出场：女配\n▲ 女主走进房间。\n", "asset")
        self.assertFalse(added["ok"])
        self.assertTrue(any("女配" in d and "没有" in d for d in added["diffs"]))

    def test_semantic_rewrite_is_NOT_detected_HONEST_BOUNDARY(self):
        # 诚实边界：台词原文还在，但动机/情绪被改写（恨→原谅）——结构规则抓不住，
        # 必须返回通过。这条测试的作用是【禁止】把结构规则宣传成语义保证。
        confirmed = "# 第001集\n\n出场：女主\n\n女主：我恨他。\n"
        downstream = "女主表面说「我恨他。」，实则早已原谅他。\n"
        result = sa.check(confirmed, downstream, "storyboard")
        self.assertTrue(result["ok"], "动机改写但句子还在 → 结构规则不得误报")
        self.assertEqual(result["diffs"], [])


class OwnershipRoutingTest(unittest.TestCase):
    def test_classify_owner_heuristic_table(self):
        cases = {
            "分镜是空的": "storyboard",
            "填写槽仍是【填写】，资产稿未填完": "asset",
            "FAIL: A1 图1 缺16:9": "asset",
            "分镜还缺字段，缺六问": "storyboard",
            "H3 字段缺失，时长没写": "feed",
            "台词原文被替换": "script",
            "机检没过：无法定位可改项": "unknown",
            "": "unknown",
        }
        for report, owner in cases.items():
            self.assertEqual(sa.classify_owner(report), owner, report)

    def test_mixed_report_with_narrative_breach_routes_to_script(self):
        # 剧情越权是否决性信号：报告里混着分镜结构问题，也必须归 script。
        report = "分镜六问缺失；剧本台词第3句在分镜中被删除"
        self.assertEqual(sa.classify_owner(report), "script")

    def test_asset_report_mentioning_role_name_stays_asset(self):
        # 反向误报防线：资产报告提到「角色名」，仍是 asset，不是 script。
        report = "资产图块缺「五官」字段，图3 角色名缺失"
        self.assertEqual(sa.classify_owner(report), "asset")

    def test_storyboard_report_mentioning_character_stays_storyboard(self):
        # 反向误报防线：分镜报告提到「人物」，仍是 storyboard，不是 script。
        report = "分镜第2段缺镜头，人物站位不清"
        self.assertEqual(sa.classify_owner(report), "storyboard")

    def test_structured_failure_owner_wins_over_text(self):
        from extensibility import Failure

        mixed = [
            Failure("storyboard", "SB-1", "分镜缺六问"),
            Failure("script", "SCRIPT-1", "台词第3句被删"),
        ]
        self.assertEqual(sa.classify_owner(mixed), "script")
        only_downstream = [Failure("storyboard", "SB-1", "分镜缺六问")]
        self.assertEqual(sa.classify_owner(only_downstream), "storyboard")

    def test_failure_owner_routes_to_right_stage(self):
        pro = {"mode": "refine"}
        script_route = sa.route_failure(pro, "storyboard", "台词原文缺失，剧本被改写")
        self.assertTrue(script_route["escalate"])
        self.assertEqual(script_route["owner"], "script")
        asset_route = sa.route_failure(pro, "storyboard", "图块缺失：图3 缺16:9")
        self.assertFalse(asset_route["escalate"])
        self.assertFalse(asset_route["stop"])
        self.assertEqual(asset_route["owner"], "asset")

    def test_script_owner_at_script_stage_does_not_escalate(self):
        # 已经在剧本阶段 → 不再「升级到剧本」。
        route = sa.route_failure({"mode": "refine"}, "script", "台词原文缺失")
        self.assertFalse(route["escalate"])
        self.assertEqual(route["owner"], "script")

    def test_unclassified_keeps_in_place_repair_and_annotates(self):
        # 裁决：unknown 不停门——关键词启发式覆盖不全，停门会淹没剧情信号。
        route = sa.route_failure({"mode": "refine"}, "asset", "机检没过：无法定位可改项")
        self.assertFalse(route["stop"], "Pro 未分类不停门，维持既有就地返修")
        self.assertFalse(route["escalate"])
        self.assertTrue(route["unclassified"])
        self.assertIn("未分类", route["message"])

    def test_basic_unknown_keeps_existing_behavior_and_annotates(self):
        route = sa.route_failure({"mode": "fast"}, "asset", "机检没过：无法定位可改项")
        self.assertFalse(route["stop"], "Basic 不因 unknown 停（保 I1/I2/B2/B5）")
        self.assertFalse(route["escalate"])
        self.assertTrue(route["unclassified"])
        self.assertIn("[未分类]", route["message"])

    def test_basic_script_owner_does_not_escalate(self):
        route = sa.route_failure({"mode": "fast"}, "storyboard", "台词原文缺失")
        self.assertFalse(route["escalate"], "Basic 无 narrative.escalate 能力")
        self.assertFalse(route["stop"])

    def test_basic_never_escalates_narrative(self):
        # Basic 是无人值守一条龙：即使报告归因剧本，也不退回剧本门（速度取舍，非保证）。
        route = sa.route_failure({"mode": "fast"}, "storyboard", "剧本台词第3句在分镜中被删除")
        self.assertEqual(route["owner"], "script")
        self.assertFalse(route["escalate"], "Basic 不升级剧情权")
        self.assertFalse(route["stop"])

    def test_narrative_escalate_is_pro_only_capability(self):
        self.assertFalse(tier.allows(tier.BASIC, sa.NARRATIVE_ESCALATE))
        self.assertTrue(tier.allows(tier.PRO, sa.NARRATIVE_ESCALATE))
        self.assertFalse(tier.allows(tier.PRO, "narrative.nonexistent"), "未知能力 fail-closed")


class DownstreamVersionCarryTest(unittest.TestCase):
    """P2 接线：下游（asset）落盘时把 script_version 记进 spec 与 progress。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_execute_stamps_script_version_on_downstream_asset(self):
        from unittest.mock import patch

        from end.stage_runner import execute

        script = "# 第001集｜皮肤卫士\n\n出场：女主、小怪兽\n\n▲ 女主坐在床边。\n"
        internal = self.folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text(script + "\n", encoding="utf-8")
        (internal / "assets.md").write_text("", encoding="utf-8")
        sa.confirm(self.folder, script, "剧本门")

        project = {
            "brief": "女主手臂很痒。",
            "model": "qwen3.8-flash",
            "template": "short-drama-director",
            "progress": {"pipeline": {
                "current": "asset", "accepted": ["script"], "action": "write",
                "passed": True, "only": "",
            }},
        }
        locks = {"track": "1", "source": "1", "model": "h3", "aspect": "16:9",
                 "duration_seconds": 15, "material_mode": "M1"}

        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            return {"image_prompts": DRAFT_FILLED}

        with patch("end.stage_runner.check_stage", return_value=(True, "")):
            outcome = execute(project, self.folder, locks, writer, lambda *a, **k: "pack")

        stamp = outcome["spec"].get("script_version")
        self.assertIsNotNone(stamp, "下游落盘带 script_version")
        self.assertEqual(stamp["version"], 1)
        self.assertEqual(stamp["hash"], content_hash(script))
        self.assertTrue(stamp["current"])
        progress_stamp = outcome["progress"]["pipeline"].get("script_version")
        self.assertEqual(progress_stamp["version"], 1, "progress 也带上 script_version")

    def test_execute_without_confirmed_version_leaves_no_stamp(self):
        from unittest.mock import patch

        from end.stage_runner import execute

        script = "# 第001集｜皮肤卫士\n\n出场：女主、小怪兽\n\n▲ 女主坐在床边。\n"
        internal = self.folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text(script + "\n", encoding="utf-8")
        (internal / "assets.md").write_text("", encoding="utf-8")

        project = {
            "brief": "女主手臂很痒。", "model": "qwen3.8-flash",
            "template": "short-drama-director",
            "progress": {"pipeline": {
                "current": "asset", "accepted": ["script"], "action": "write",
                "passed": True, "only": "",
            }},
        }
        locks = {"track": "1", "source": "1", "model": "h3", "aspect": "16:9",
                 "duration_seconds": 15, "material_mode": "M1"}

        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            return {"image_prompts": DRAFT_FILLED}

        with patch("end.stage_runner.check_stage", return_value=(True, "")):
            outcome = execute(project, self.folder, locks, writer, lambda *a, **k: "pack")

        self.assertNotIn("script_version", outcome["spec"], "无确认版本 → 不追加，老项目零行为变化")


if __name__ == "__main__":
    unittest.main()
