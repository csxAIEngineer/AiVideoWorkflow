"""Locks, stage gates, machine checks, and the public delivery package."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.db import project_dir, read_project, write_project
from end.script_review import set_reviewer
from end.delivery import list_deliverables, publish
from end.gates import check_feed, check_prompt, feed_uses_h3
def setUpModule():
    from tests.offline_guard import install

    install()
    set_reviewer(lambda _messages: '{"issues":[]}')


def tearDownModule():
    from tests.offline_guard import uninstall

    set_reviewer(None)
    uninstall()


from end.locks import (
    SEAM_OPTIONS,
    TRACK_OPTIONS,
    absorb_model_output,
    apply_selection,
    blank_locks,
    load_style_cards,
    lock_brief,
    pending_question,
    prepare_locks,
    read_locks,
    style_question,
    write_locks,
)
from end.server import answer_gate, answer_lock, run_lock_turn, run_project
from end.stage_runner import (
    _produce,
    apply_structured_assets,
    asset_markdown,
    assets_from_markdown,
    detect_only,
    execute,
    keep_missing_asset_blocks,
    keep_richer_board,
    patch_h3_voiceover,
    render_feed_text,
    previs_check_text,
    _INSTRUCTION,
    mount_header,
    next_pending,
    patch_asset_phrases,
    stages_for,
)

ROOT = Path(__file__).resolve().parents[1]


def _voice_block():
    return "\n".join((
        "#### 图3 · 黑鳞怪物设定板",
        "16:9",
        "全图共 4 格",
        "五官 10 项锁定",
        "≤8 词",
        "fifth panel",
        "different face",
    ))


def _passing_voice():
    return _voice_block() + "\n声纹"


def _mode_block():
    return "\n".join((
        "#### 图5 · 客厅九宫格机位调度图",
        "16:9",
        "【场景定位】客厅",
        "【九宫格内容分配】逐格",
        "【参考场景锁定模式】模式B，按子区域",
        "全图共 9 格",
        "格内编号 1~9，图外对照表",
    ))


def _base_locks(**extra):
    locks = blank_locks()
    locks.update(
        {
            "track": "1",
            "source": "1",
            "model": "h3",
            "aspect": "16:9",
            "delivery": "3",
            "combat": "R1",
            "material_mode": "M1",
        }
    )
    locks.update(extra)
    return locks


def make_project(project_id, **extra):
    created = "2026-01-01T00:00:00+08:00"
    project = {
        "id": project_id,
        "brief": extra.pop("brief", "雨夜"),
        "messages": [{"role": "user", "content": "雨夜的方向"}],
        "title": "雨夜",
        "status": extra.pop("status", "writing"),
        "stage": "立项锁定",
        "script": "",
        "storyboard": "",
        "image_prompts": "",
        "error": None,
        "events": [],
        "tasks": [],
        "progress": extra.pop(
            "progress",
            {"percent": 0, "phase": "writing", "message": "立项锁定", "lock_machine": True},
        ),
        "cloud_log": "",
        "prompt_id": "",
        "video_file": "",
        "model": "deepseek-v4-pro",
        "template": "short-drama-director",
        "created_at": created,
        "started_at": created,
        "updated_at": created,
        "finished_at": None,
    }
    project.update(extra)
    write_project(project)
    return project


class LockMachineTest(unittest.TestCase):
    def test_genre_words_do_not_choose_a_lock(self):
        locks = prepare_locks(blank_locks(), "海外剧 玄幻打斗 王家卫")
        self.assertEqual(locks["track"], "")
        self.assertEqual(locks["source"], "")
        self.assertEqual(locks["model"], "h3")
        self.assertEqual(locks["combat"], "")
        self.assertEqual(locks["style_look"], "")
        question = pending_question(locks)
        self.assertEqual(question["id"], "track")
        self.assertEqual(tuple(question["options"]), TRACK_OPTIONS)

    def test_duration_decides_whether_seam_is_asked(self):
        short = prepare_locks(_base_locks(), "时长：10秒")
        self.assertEqual(short["duration_seconds"], 10)
        self.assertEqual(short["seams"], [])
        self.assertEqual(pending_question(short)["id"], "style")

        # The stored h3 lock follows Wan 3.0's 30s clip limit (cc9f410).
        edge = prepare_locks(_base_locks(), "30秒")
        self.assertEqual(pending_question(edge)["id"], "style")

        long = prepare_locks(_base_locks(), "31秒")
        self.assertIsNone(long["seams"])
        seam = pending_question(long)
        self.assertEqual(seam["id"], "seam")
        self.assertEqual(seam["kind"], "multi")
        self.assertEqual(tuple(seam["options"]), SEAM_OPTIONS)

        seedance = prepare_locks(_base_locks(model="2.5", reference_mode="① 全能参考"), "30秒")
        self.assertEqual(pending_question(seedance)["id"], "style")
        over = prepare_locks(_base_locks(model="2.5", reference_mode="① 全能参考"), "31秒")
        self.assertEqual(pending_question(over)["id"], "seam")

        missing = prepare_locks(_base_locks(), "雨夜")
        self.assertEqual(pending_question(missing)["id"], "duration")

    def test_delivery_format_is_not_a_lock(self):
        locks = _base_locks()
        locks["delivery"] = ""
        self.assertEqual(pending_question(locks)["id"], "duration")
        filled = prepare_locks(locks, "时长：10秒")
        self.assertEqual(filled["duration_seconds"], 10)
        self.assertEqual(pending_question(filled)["id"], "style")
        self.assertNotIn("交付：", lock_brief(filled))

    def test_empty_video_model_is_wan_and_the_next_question_is_aspect(self):
        chosen = blank_locks()
        chosen["track"] = "1"
        chosen["source"] = "1"
        locks = prepare_locks(chosen, "雨夜")
        self.assertEqual(locks["model"], "h3")
        self.assertEqual(locks["reference_mode"], "")
        question = pending_question(locks)
        self.assertEqual(question["id"], "aspect")
        self.assertNotIn("Seedance 2.5", question["options"])
        brief = lock_brief(locks)
        # 出镜说明是**路线包投影**（p25-close F3）：锁值 h3 补的是默认包 wan3-30，
        # 说明就写包 label，绝不再回落成 legacy 厂商名（旧那一格与所选路线无关，每一
        # 阶段简报都带，模型会当路线事实复述）。时长还没选 → 只报单段上限、不报段数。
        self.assertIn("出镜路线：", brief)
        self.assertIn("出镜路线：Wan 3.0 30秒（单段最长 30 秒）", brief)
        for leak in ("出镜：", "MiniMax", "minimax", "海螺", "H3"):
            self.assertNotIn(leak, brief, "出镜说明里还留着旧标签/厂商名 %r" % leak)
        # 「模型：」是内部路由键，读者是 parse_route：h3 / 空锁值不往正文写，mount_header 那份恒带。
        self.assertNotIn("模型：h3", brief)
        self.assertIn("模型：h3", mount_header("script", locks, "", ""))
        # 换包必须换说明：同一条 h3 锁值 + route.pack=happywan-45，旧实现照喊 MiniMax H3。
        happy = dict(locks)
        happy["route"] = {"pack": "happywan-45"}
        happy["duration_seconds"] = 45
        happy_brief = lock_brief(happy)
        self.assertIn("出镜路线：HappyWan 45秒（单段最长 45 秒；本片 45 秒 → 1 段）", happy_brief)
        for leak in ("出镜：", "MiniMax", "minimax", "海螺", "H3"):
            self.assertNotIn(leak, happy_brief, "happywan 项目的简报还在喊 %r" % leak)
        kept = prepare_locks(_base_locks(model="2.0"), "12秒")
        self.assertEqual(kept["model"], "2.0")
        self.assertIn("模型：2.0", lock_brief(kept))
        self.assertIn("Seedance 2.0 不写首尾帧。", lock_brief(kept))

    def test_style_card_includes_the_recommendation_and_hides_the_name(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        question = style_question([{"title": "王家卫", "look": "王家卫，霓虹暖黄，狭窄空间"}])
        self.assertIn("按你的推荐走", question["options"])
        updated, error = apply_selection(locks, question, "按你的推荐走", cards=question["cards"])
        self.assertEqual(error, "")
        self.assertEqual(updated["style_look"], "霓虹暖黄 狭窄空间")
        self.assertNotIn("王家卫", updated["style"])
        self.assertNotIn("王家卫", updated["style_look"])
        self.assertEqual(updated["style_source"], "王家卫")
        self.assertNotIn("王家卫", lock_brief(updated))
        self.assertIn("霓虹暖黄", lock_brief(updated))

    def test_style_dropdown_lists_the_catalog_and_keeps_the_genre_pick(self):
        from end.locks import _catalog_cards, _match_catalog_card, _recommend_module

        cards = load_style_cards("都市情感，无打斗")
        titles = [card["title"] for card in cards]
        self.assertEqual(len(cards), 74)
        for name in ("张艺谋", "徐克", "国漫3D仙侠（玄机/凡人/仙逆系）", "皮克斯（工作室）"):
            self.assertIn(name, titles)
        self.assertEqual(sum(1 for card in cards if card.get("recommended")), 1)
        self.assertEqual(cards[0]["title"], "张艺谋")
        self.assertFalse(cards[0]["recommended"])
        question = style_question(cards)
        self.assertEqual(question["options"][0], "按你的推荐走")
        locks = prepare_locks(_base_locks(), "时长：12秒")
        updated, error = apply_selection(locks, question, "按你的推荐走", cards=question["cards"])
        self.assertEqual(error, "")
        self.assertEqual(updated["style_source"], "王家卫")
        self.assertIn("抽帧残影", updated["style_look"])
        self.assertNotIn("王家卫", updated["style_look"])
        self.assertNotIn("王家卫", lock_brief(updated))
        chosen, error = apply_selection(locks, question, "张艺谋", cards=question["cards"])
        self.assertEqual(error, "")
        self.assertEqual(chosen["style_source"], "张艺谋")
        self.assertIn("极高饱和色块", chosen["style_look"])
        self.assertNotIn("张艺谋", chosen["style_look"])
        xianxia = load_style_cards("15秒玄幻仙侠打斗对决，有法术特效")
        marked = [card for card in xianxia if card.get("recommended")]
        self.assertEqual(len(marked), 1)
        self.assertIn("国漫3D仙侠", marked[0]["title"])
        module = _recommend_module()
        catalog = _catalog_cards()
        missing = [
            name
            for _num, name, _fight, _fx, _native, _look, _warn in module.STYLES
            if _match_catalog_card(name, catalog) is None
        ]
        self.assertEqual(missing, [])

    def test_model_payload_cannot_rewrite_locks(self):
        folder = Path(tempfile.mkdtemp())
        locks = _base_locks()
        write_locks(folder, locks)
        absorb_model_output(folder, {"locks": {"track": "2", "model": "2.0"}})
        saved = read_locks(folder)
        self.assertEqual(saved["track"], "1")
        self.assertEqual(saved["model"], "h3")


class DirectorDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "pipeline.db"
        db._CONN = None
        db.DATA.mkdir()

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def test_blank_previs_revise_asks_for_a_full_write(self):
        make_project(
            "p-empty-previs",
            status="gate",
            progress={
                "percent": 62,
                "phase": "gate_storyboard",
                "message": "预演故事板没写出来。",
                "lock_machine": True,
                "pipeline": {
                    "only": "",
                    "accepted": ["script", "asset"],
                    "current": "storyboard",
                    "action": "wait",
                    "passed": False,
                    "report": "预演故事板是空的",
                    "repair": "预演故事板是空的",
                    "check": "",
                },
                "question": {
                    "id": "storyboard",
                    "kind": "single",
                    "reply": "预演故事板是空的",
                    "options": ["根据建议修改"],
                    "cards": [],
                },
            },
        )
        seen = {}

        def capture(_project, pipeline, _label):
            seen["pipeline"] = dict(pipeline)

        with patch("end.server._enqueue_stage", capture):
            answer_gate(read_project("p-empty-previs"), "根据建议修改")
        self.assertEqual(seen["pipeline"]["action"], "write")
        self.assertFalse(seen["pipeline"].get("repair"))

    def test_empty_feed_revise_asks_for_a_full_write(self):
        make_project(
            "p-empty-feed",
            status="gate",
            progress={
                "percent": 76,
                "phase": "gate_feed",
                "message": "投喂机检没过。根据建议修改会按下面这些项改。",
                "lock_machine": True,
                "pipeline": {
                    "only": "",
                    "accepted": ["script", "asset", "storyboard", "seam"],
                    "current": "feed",
                    "action": "wait",
                    "passed": False,
                    "report": "封装稿是空的",
                    "repair": "封装稿是空的",
                    "check": "",
                },
                "question": {
                    "id": "feed",
                    "kind": "single",
                    "reply": "投喂机检没过。根据建议修改会按下面这些项改。\n封装稿是空的",
                    "options": ["根据建议修改"],
                    "cards": [],
                },
            },
        )
        seen = {}

        def capture(_project, pipeline, label):
            seen["pipeline"] = dict(pipeline)
            seen["label"] = label

        with patch("end.server._enqueue_stage", capture):
            answer_gate(read_project("p-empty-feed"), "根据建议修改")
        self.assertEqual(seen["pipeline"]["action"], "write")
        self.assertFalse(seen["pipeline"].get("repair"))
        self.assertNotEqual(seen["pipeline"].get("action"), "rewrite")

    def test_first_question_is_the_track_options(self):
        make_project("p-lock", brief="海外剧 玄幻打斗", status="drilling")
        run_lock_turn("p-lock")
        saved = read_project("p-lock")
        self.assertEqual(read_locks(project_dir("p-lock"))["track"], "")
        message = saved["messages"][-1]
        self.assertEqual(message["options"], list(TRACK_OPTIONS))
        self.assertEqual(message["choice_kind"], "single")
        self.assertEqual(saved["progress"]["phase"], "lock_wait")

    def test_a_shown_model_choice_stays_on_wan(self):
        make_project(
            "p-wan",
            brief="雨夜",
            status="drilling",
            progress={
                "percent": 0,
                "phase": "lock_wait",
                "message": "立项锁定",
                "lock_machine": True,
                "question": {
                    "id": "model",
                    "kind": "single",
                    "reply": "三选一。",
                    "options": ["Seedance 2.5", "Seedance 2.0", "MiniMax H3"],
                },
            },
        )
        folder = project_dir("p-wan")
        locks = blank_locks()
        locks["track"] = "1"
        locks["source"] = "1"
        write_locks(folder, locks)
        answer_lock(read_project("p-wan"), "Seedance 2.5")
        saved = read_locks(folder)
        self.assertEqual(saved["model"], "h3")
        self.assertEqual(saved["reference_mode"], "")
        shown = read_project("p-wan")
        self.assertEqual(shown["progress"]["question"]["id"], "aspect")
        self.assertEqual(shown["messages"][-1]["options"], ["16:9", "9:16", "21:9"])

    def test_a_shown_reference_mode_choice_returns_to_wan(self):
        make_project(
            "p-ref",
            brief="雨夜",
            status="drilling",
            progress={
                "percent": 0,
                "phase": "lock_wait",
                "message": "立项锁定",
                "lock_machine": True,
                "question": {
                    "id": "reference_mode",
                    "kind": "single",
                    "reply": "参考模式。",
                    "options": ["① 全能参考", "② 首尾帧"],
                },
            },
        )
        folder = project_dir("p-ref")
        locks = _base_locks(model="2.5", reference_mode="")
        locks["aspect"] = ""
        write_locks(folder, locks)
        answer_lock(read_project("p-ref"), "① 全能参考")
        saved = read_locks(folder)
        self.assertEqual(saved["model"], "h3")
        self.assertEqual(saved["reference_mode"], "")
        self.assertEqual(read_project("p-ref")["progress"]["question"]["id"], "aspect")

    def test_stages_stop_at_each_gate_and_cannot_skip(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光，写实肤色"
        locks["style"] = locks["style_look"]
        locks["seams"] = []
        self.assertEqual(stages_for(locks, ""), ["script", "asset", "storyboard", "feed", "seam"])
        self.assertEqual(next_pending(stages_for(locks, ""), []), "script")
        self.assertEqual(stages_for(locks, detect_only("只要打戏")), ["script", "asset", "storyboard"])
        self.assertNotIn("feed", stages_for(locks, detect_only("只要打戏")))

        make_project(
            "p-gate",
            progress={"percent": 8, "phase": "writing", "message": "剧本", "lock_machine": True, "pipeline": {"current": "feed", "accepted": [], "action": "write"}},
        )
        write_locks(project_dir("p-gate"), locks)
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            if "任务：赛道分流" in brief:
                return {"text": "路线"}
            if "任务：剧本" in brief:
                return {"title": "雨夜", "script": "她在雨里等车。"}
            if "只写资产" in brief or "机检没过" in brief or "任务：建议修补" in brief:
                return {"image_prompts": "#### 图1 · 女（角色）\n同上"}
            if "你是汇总节点" in brief and "sd-script-engine/" in brief:
                return {"title": "雨夜", "script": "她在雨里等车。"}
            if "你是汇总节点" in brief and "sd-route-engine/" in brief:
                return {"text": "路线"}
            raise AssertionError("跳到了后面的阶段")

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"):
            run_project("p-gate")
            self.assertIn("任务：赛道分流", calls[0])
            self.assertTrue(any("任务：剧本" in call for call in calls))
            self.assertEqual(sum("各节点正文" in call for call in calls), 1)
            script_n = len(calls)
            saved = read_project("p-gate")
            self.assertEqual(saved["status"], "gate")
            self.assertEqual(saved["progress"]["phase"], "gate_script")
            self.assertIn("继续", saved["messages"][-1]["options"])
            with patch("end.server.submit_agent_task"):
                answer_gate(read_project("p-gate"), "继续")
            run_project("p-gate")
            self.assertGreater(len(calls), script_n)
            asset_calls = calls[script_n:]
            self.assertIn("任务：资产锁定", asset_calls[0])
            self.assertIn("只写资产", asset_calls[0])
            self.assertTrue(any("任务：建议修补" in call for call in asset_calls))
            self.assertNotIn("任务：分镜", "\n".join(calls))
            saved = read_project("p-gate")
            self.assertEqual(saved["status"], "gate")
            self.assertEqual(saved["progress"]["phase"], "gate_asset")
            self.assertFalse(saved["progress"]["pipeline"]["passed"])
            self.assertGreaterEqual(saved["progress"]["pipeline"]["repairs"], 3)
            self.assertIn("根据建议修改会按下面这些项改", saved["messages"][-1]["content"])
            self.assertNotIn("已按检查结果自动改了", saved["messages"][-1]["content"])
            self.assertEqual(saved["messages"][-1]["options"], ["根据建议修改"])
            self.assertNotEqual(saved["progress"]["question"]["id"], "asset_repair_choice")
            held = len(calls)
            run_project("p-gate")
            self.assertEqual(len(calls), held)

    def test_failed_continue_rewrites_only_the_current_stage(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光"
        locks["style"] = "自然光"
        locks["seams"] = []
        make_project(
            "p-rewrite",
            progress={
                "percent": 40,
                "phase": "gate_asset",
                "message": "资产门",
                "lock_machine": True,
                "pipeline": {
                    "current": "asset",
                    "accepted": ["script"],
                    "action": "wait",
                    "passed": False,
                    "only": "",
                    "report": "\n".join((
                        "[+] 图1   角色    PASS  林浅",
                        "[x] 图8   场景母版 FAIL  预演（场景母版）",
                        "[-] FAIL: A1 图8 出现跨条引用「同上」",
                    )),
                },
            },
            status="gate",
        )
        folder = project_dir("p-rewrite")
        write_locks(folder, locks)
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "assets.md").write_text(
            "\n\n".join((
                "#### 图1 · 林浅\n通过块不要动\n16:9\n全图共 4 格\n五官 10 项锁定\n声纹\n≤8 词\nfifth panel\ndifferent face",
                "#### 图8 · 预演（场景母版）\n旧失败块\n同上\n16:9",
            )) + "\n",
            encoding="utf-8",
        )
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": "#### 图8 · 预演\n改过的块\n同上\n"}

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"), patch("end.server.submit_agent_task"):
            answer_gate(read_project("p-rewrite"), "继续")
            run_project("p-rewrite")
        self.assertGreaterEqual(len(calls), 1)
        self.assertLessEqual(len(calls), 3)
        self.assertTrue(all("任务：建议修补" in call for call in calls))
        self.assertIn("任务：建议修补", calls[0])
        self.assertIn("旧失败块", calls[0])
        self.assertNotIn("通过块不要动", calls[0])
        self.assertNotIn("任务：分镜", calls[0])
        self.assertNotIn("任务：资产锁定", calls[0])
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("通过块不要动", stored)
        self.assertIn("改过的块", stored)
        saved = read_project("p-rewrite")
        self.assertEqual(saved["progress"]["pipeline"]["current"], "asset")
        self.assertFalse(saved["progress"]["pipeline"]["passed"])

    def test_failed_asset_gate_revises_from_the_check(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光"
        locks["style"] = "自然光"
        locks["seams"] = []
        make_project(
            "p-asset-revise",
            status="gate",
            messages=[{"role": "assistant", "content": "机检没过。", "options": ["继续"]}],
            progress={
                "percent": 40,
                "phase": "gate_asset",
                "message": "资产门",
                "lock_machine": True,
                "pipeline": {
                    "current": "asset",
                    "accepted": ["script"],
                    "action": "wait",
                    "passed": False,
                    "only": "",
                    "report": "FAIL: A4 图1 角色缺五官 10 项锁定",
                },
                "question": {"id": "asset", "options": ["继续"], "reply": "机检没过。"},
            },
        )
        folder = project_dir("p-asset-revise")
        write_locks(folder, locks)
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "assets.md").write_text("#### 图1 · 女主\n旧稿\n", encoding="utf-8")
        shown = read_project("p-asset-revise")
        from end.server import public_view

        self.assertEqual(public_view(shown)["messages"][-1]["options"], ["根据建议修改"])
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": "#### 图1 · 女主\n不该叫模型\n"}

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"), patch("end.server.submit_agent_task") as submit:
            view = answer_gate(read_project("p-asset-revise"), "根据建议修改")
        submit.assert_called_once()
        self.assertEqual(calls, [])
        self.assertEqual(view["status"], "writing")
        self.assertEqual(view["progress"]["pipeline"]["action"], "rewrite")
        self.assertNotEqual((view["progress"].get("question") or {}).get("id"), "asset_repair_choice")
        self.assertNotIn("交给模型改这一块", view["messages"][-1].get("options") or [])
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("旧稿", stored)
        saved = read_project("p-asset-revise")
        self.assertEqual(saved["status"], "writing")
        self.assertFalse(saved["progress"]["pipeline"]["passed"])

    def _open_asset(self, project_id, draft):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光"
        locks["style"] = "自然光"
        locks["seams"] = []
        make_project(
            project_id,
            status="gate",
            messages=[{"role": "assistant", "content": "机检没过。", "options": ["继续"]}],
            progress={
                "percent": 40,
                "phase": "gate_asset",
                "message": "资产门",
                "lock_machine": True,
                "pipeline": {
                    "current": "asset",
                    "accepted": ["script"],
                    "action": "wait",
                    "passed": False,
                    "only": "",
                    "report": "",
                },
                "question": {"id": "asset", "options": ["继续"], "reply": "机检没过。"},
            },
        )
        folder = project_dir(project_id)
        write_locks(folder, locks)
        internal = folder / "_内部_"
        internal.mkdir()
        text = draft if str(draft).endswith("\n") else draft + "\n"
        (internal / "assets.md").write_text(text, encoding="utf-8")
        return internal

    def test_mode_choice_is_not_asked_before_the_rewrite(self):
        internal = self._open_asset("p-mode-choice", _mode_block())
        with patch("end.server.submit_agent_task") as submit, patch("end.server.call_deepseek") as writer:
            view = answer_gate(read_project("p-mode-choice"), "根据建议修改")
        submit.assert_called_once()
        writer.assert_not_called()
        self.assertEqual(view["status"], "writing")
        self.assertNotIn("仅允许摄影机移动", view["messages"][-1].get("options") or [])
        self.assertNotEqual((view["progress"].get("question") or {}).get("id"), "asset_repair_choice")
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("模式B", stored)
        self.assertNotIn("仅允许摄影机移动", stored)
        self.assertNotIn("允许按子区域切换机位", stored)

    def test_voice_phrase_fills_without_calling_the_model(self):
        internal = self._open_asset("p-voice-choice", _voice_block())
        project = read_project("p-voice-choice")
        project["status"] = "writing"
        pipeline = project["progress"]["pipeline"]
        pipeline["only"] = "asset"
        pipeline["action"] = "rewrite"
        pipeline["passed"] = False
        pipeline["repair"] = "FAIL: 图3 缺图底声纹锚"
        pipeline["report"] = pipeline["repair"]
        write_project(project)
        locks = read_locks(project_dir("p-voice-choice"))
        locks["delivery"] = "2"
        write_locks(project_dir("p-voice-choice"), locks)
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": "#### 图3 · 黑鳞怪物设定板\n不该叫模型\n"}

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"):
            run_project("p-voice-choice")
        self.assertEqual(calls, [])
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("声纹", stored)
        saved = read_project("p-voice-choice")
        # The phrase fill itself still happens without a model call. The flow
        # then stops at the asset gate. Since A' (character-less scenery films
        # are legal), the empty-cast fixture gets a scene-only skeleton and the
        # written character/prop blocks are off-skeleton ("不在骨架里"), rather
        # than the old fail-closed "剧本缺出场".
        self.assertEqual(saved["status"], "gate")
        self.assertEqual(saved["progress"]["phase"], "gate_asset")
        self.assertIn("不在骨架里", str(saved["progress"]["pipeline"].get("repair") or ""))
        self.assertNotEqual((saved["progress"].get("question") or {}).get("id"), "asset_repair_choice")

    def test_model_text_that_still_fails_stops_without_a_block_choice(self):
        internal = self._open_asset("p-model-again", _voice_block())
        with patch("end.server.submit_agent_task"):
            answer_gate(read_project("p-model-again"), "根据建议修改")
        calls = []
        rewritten = "\n".join((
            "#### 图3 · 黑鳞怪物设定板",
            "改过的正文",
            "同上",
            "16:9",
            "全图共 4 格",
            "五官 10 项锁定",
            "≤8 词",
            "fifth panel",
            "different face",
        ))

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"partials": [{"skill": "图-0", "text": rewritten}]}

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"):
            run_project("p-model-again")
        self.assertGreaterEqual(len(calls), 1)
        self.assertLessEqual(len(calls), 3)
        self.assertNotIn("交给模型改这一块", "\n".join(calls))
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        self.assertIn("改过的正文", stored)
        saved = read_project("p-model-again")
        self.assertFalse(saved["progress"]["pipeline"]["passed"])
        question = saved["progress"]["question"]
        self.assertEqual(question["id"], "asset")
        self.assertNotEqual(question["id"], "asset_repair_choice")
        self.assertIn("根据建议修改", question["options"])
        self.assertNotIn("交给模型改这一块", question["options"])

    def test_failed_storyboard_gate_revises_from_the_check(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光"
        locks["style"] = "自然光"
        locks["seams"] = []
        make_project(
            "p-board-revise",
            status="gate",
            messages=[{"role": "assistant", "content": "机检没过。", "options": ["继续"]}],
            progress={
                "percent": 62,
                "phase": "gate_storyboard",
                "message": "分镜门",
                "lock_machine": True,
                "pipeline": {
                    "current": "storyboard",
                    "accepted": ["script", "asset"],
                    "action": "wait",
                    "passed": False,
                    "only": "",
                    "report": "FAIL: 段1 缺六问",
                },
                "question": {"id": "storyboard", "options": ["继续"], "reply": "机检没过。"},
            },
        )
        folder = project_dir("p-board-revise")
        write_locks(folder, locks)
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "分镜.md").write_text("第 1 格：她站在门内。\n", encoding="utf-8")
        (internal / "previs.md").write_text(
            "## 段 1\n第 1 格：她站在门内。\n\n## 段 2\n通过的段不要动\n",
            encoding="utf-8",
        )
        shown = read_project("p-board-revise")
        from end.server import public_view

        self.assertEqual(
            public_view(shown)["messages"][-1]["options"],
            ["根据建议修改", "先用这一稿继续"],
        )
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"storyboard": "第 1 格：她站在门内。", "previs": "## 段 1\n第 1 格：她站在门内，身体朝门。"}

        with patch("end.server.call_deepseek", writer), patch("end.server.load_skill_pack", return_value="pack"), patch("end.server.submit_agent_task"):
            answer_gate(read_project("p-board-revise"), "根据建议修改")
        from end.stage_runner import execute

        outcome = execute(
            read_project("p-board-revise"),
            folder,
            locks,
            writer,
            lambda *_a, **_k: "pack",
        )
        self.assertEqual(calls, [])
        self.assertTrue(outcome["progress"]["pipeline"]["passed"], outcome["progress"]["pipeline"].get("report"))
        stored = (internal / "previs.md").read_text(encoding="utf-8")
        self.assertIn("通过的段不要动", stored)
        self.assertEqual((internal / "分镜.md").read_text(encoding="utf-8"), "第 1 格：她站在门内。\n")

    def test_failed_storyboard_can_keep_the_draft_and_write_the_feed(self):
        locks = prepare_locks(_base_locks(), "时长：12秒")
        locks["style_look"] = "自然光"
        locks["style"] = "自然光"
        locks["seams"] = []
        make_project(
            "p-board-keep",
            status="gate",
            messages=[{"role": "assistant", "content": "机检没过。", "options": ["继续"]}],
            progress={
                "percent": 62,
                "phase": "gate_storyboard",
                "message": "分镜门",
                "lock_machine": True,
                "pipeline": {
                    "current": "storyboard",
                    "accepted": ["script", "asset"],
                    "action": "wait",
                    "passed": False,
                    "only": "",
                    "report": "FAIL: 段1 缺六问",
                    "repair": "FAIL: 段1 缺六问",
                },
                "question": {"id": "storyboard", "options": ["继续"], "reply": "机检没过。"},
            },
        )
        folder = project_dir("p-board-keep")
        write_locks(folder, locks)
        internal = folder / "_内部_"
        internal.mkdir()
        from end.server import public_view

        self.assertEqual(public_view(read_project("p-board-keep"))["messages"][-1]["options"], ["根据建议修改"])
        board = "第 1 格：她站在门内。\n"
        previs = "## 段 1\n第 1 格：她站在门内。\n"
        (internal / "分镜.md").write_text(board, encoding="utf-8")
        (internal / "previs.md").write_text(previs, encoding="utf-8")
        self.assertEqual(
            public_view(read_project("p-board-keep"))["messages"][-1]["options"],
            ["根据建议修改", "先用这一稿继续"],
        )
        calls = []

        def writer(*_args, **_kwargs):
            calls.append(True)
            return {}

        with patch("end.server.call_deepseek", writer), patch("end.server.submit_agent_task"):
            answer_gate(read_project("p-board-keep"), "先用这一稿继续")
        self.assertEqual(calls, [])
        self.assertEqual((internal / "分镜.md").read_text(encoding="utf-8"), board)
        self.assertEqual((internal / "previs.md").read_text(encoding="utf-8"), previs)
        saved = read_project("p-board-keep")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(pipeline["current"], "feed")
        self.assertEqual(pipeline["action"], "write")
        self.assertIn("storyboard", pipeline["accepted"])
        self.assertEqual(pipeline.get("repair") or "", "")
        self.assertNotIn("缺六问", saved["messages"][-1]["content"])

    def test_script_polish_asks_how_to_change_before_rewriting(self):
        make_project(
            "p-polish",
            status="gate",
            script="她在雨里等车。",
            progress={
                "percent": 20,
                "phase": "gate_script",
                "message": "剧本门",
                "lock_machine": True,
                "pipeline": {
                    "current": "script",
                    "accepted": [],
                    "action": "wait",
                    "passed": True,
                    "report": "",
                },
                "question": {"id": "script", "reply": "剧本门", "options": ["继续", "精修"]},
            },
        )
        with patch("end.server.submit_agent_task") as submit:
            view = answer_gate(read_project("p-polish"), "精修")
        submit.assert_not_called()
        self.assertEqual(view["status"], "gate")
        self.assertIn("更贴我写的故事", view["messages"][-1]["options"])
        self.assertIn("其他", view["messages"][-1]["options"])
        with patch("end.server.submit_agent_task") as submit:
            answer_gate(read_project("p-polish"), "产品信息写清楚")
        submit.assert_called_once()
        saved = read_project("p-polish")
        self.assertEqual(saved["progress"]["pipeline"]["action"], "rewrite")
        self.assertEqual(saved["progress"]["pipeline"]["revise_note"], "产品信息写清楚")
        self.assertEqual(saved["status"], "writing")


class MachineAndMountTest(unittest.TestCase):
    def test_revise_note_is_given_with_the_current_draft(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text("旧稿里有女主和胶囊。\n", encoding="utf-8")
        captured = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            captured.append(brief)
            return {"script": "新稿", "title": "题", "internal": "圆桌"}

        _produce(
            {
                "brief": "雨夜",
                "template": "short-drama-director",
                "model": "deepseek-v4-pro",
                "progress": {"pipeline": {"revise_note": "产品信息写清楚"}},
            },
            folder,
            "script",
            _base_locks(),
            "",
            writer,
            lambda *args, **kwargs: "pack",
        )
        self.assertEqual(len(captured), 1)
        self.assertIn("任务：剧本", captured[0])
        self.assertIn("产品信息写清楚", captured[0])
        self.assertIn("旧稿里有女主和胶囊", captured[0])
        self.assertIn("精修原文：1", captured[0])

    def test_multi_segment_validation_uses_by_segment(self):
        folder = Path(tempfile.mkdtemp())
        path = folder / "feed.md"
        path.write_text("段1\n段2\n", encoding="utf-8")
        with patch("end.gates.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="PASSED")
            check_prompt(path, "h3", "1")
        args = run.call_args.args[0]
        self.assertIn("--by-segment", args)
        self.assertIn("--model", args)
        self.assertIn("wan", args)
        path.write_text("段1\n", encoding="utf-8")
        with patch("end.gates.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="PASSED")
            check_prompt(path, "2.5", "2")
        self.assertNotIn("--by-segment", run.call_args.args[0])

    def test_named_combat_loads_only_that_engine(self):
        from AI.skills.registry import load_skill_pack

        locks = _base_locks(combat="R1")
        header = mount_header("storyboard", locks, "两人打斗", "combat")
        self.assertIn("只加载：sd-real-engine/", header)
        self.assertNotIn("sd-storyboard-engine/", header)
        pack = load_skill_pack(context=header, stage="P3")
        self.assertIn("# sd-real-engine/", pack)
        self.assertNotIn("# sd-storyboard-engine/", pack)
        self.assertNotIn("# sd-combat-engine/", pack)
        self.assertNotIn("# sd-xuanhuan-engine/", pack)

        feed = mount_header("feed", _base_locks(model="h3"), "", "feed")
        feed_pack = load_skill_pack(context=feed, stage="P4")
        self.assertIn("# sd-feed-engine/", feed_pack)
        self.assertIn("# short-drama-director/references/wan-adapter.md", feed_pack)
        self.assertNotIn("# short-drama-director/references/h3-adapter.md", feed_pack)
        self.assertNotIn("# sd-storyboard-engine/", feed_pack)
        self.assertNotIn("# short-drama-director/SKILL.md", feed_pack)

    def test_asset_failure_rewrites_until_the_limit(self):
        folder = Path(tempfile.mkdtemp())
        locks = _base_locks()
        project = {"template": "short-drama-director", "model": "deepseek-v4-pro", "progress": {"pipeline": {"action": "write", "current": "asset", "accepted": ["script"], "only": ""}}}
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"image_prompts": "#### 图1 · 女（角色）\n同上"}

        outcome = execute(project, folder, locks, writer, lambda *args, **kwargs: "pack")
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertEqual(outcome["progress"]["pipeline"]["action"], "wait")
        self.assertEqual(len(calls), 1)
        self.assertIn("根据建议修改会按下面这些项改", outcome["message"]["content"])
        again = execute(
            {"template": "short-drama-director", "progress": outcome["progress"]},
            folder,
            locks,
            writer,
            lambda *args, **kwargs: "pack",
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(again["progress"]["pipeline"]["action"], "wait")

    def test_failed_rewrite_keeps_the_previous_draft_and_returns_to_the_gate(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text("上一稿还在\n", encoding="utf-8")
        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "brief": "雨夜",
            "progress": {
                "pipeline": {
                    "action": "rewrite",
                    "current": "script",
                    "accepted": ["recon"],
                    "only": "",
                    "passed": True,
                    "report": "",
                    "revise_note": "产品信息写清楚",
                }
            },
        }
        calls = []

        def writer(*_args, **_kwargs):
            calls.append(1)
            raise RuntimeError("模型没有返回 JSON")

        outcome = execute(project, folder, _base_locks(), writer, lambda *_args, **_kwargs: "pack")
        self.assertEqual(len(calls), 1)
        self.assertEqual((internal / "剧本.md").read_text(encoding="utf-8").strip(), "上一稿还在")
        self.assertEqual(outcome["status"], "gate")
        self.assertEqual(outcome["progress"]["phase"], "gate_script")
        self.assertEqual(outcome["progress"]["pipeline"]["action"], "wait")
        self.assertTrue(outcome["progress"]["pipeline"]["passed"])
        self.assertIn("这一版没写完", outcome["message"]["content"])
        self.assertIn("精修", outcome["message"]["options"])
        self.assertIn("继续", outcome["message"]["options"])

    def test_retry_failure_after_a_bad_draft_stays_on_the_failed_gate(self):
        folder = Path(tempfile.mkdtemp())
        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "brief": "药盒",
            "progress": {
                "pipeline": {
                    "action": "write",
                    "current": "asset",
                    "accepted": ["script"],
                    "only": "",
                    "passed": True,
                    "report": "",
                }
            },
        }
        calls = []

        def writer(*_args, **_kwargs):
            calls.append(1)
            if len(calls) == 1:
                return {"image_prompts": "#### 图1 · 女（角色）\n同上"}
            raise RuntimeError("模型没有返回 JSON")

        outcome = execute(project, folder, _base_locks(), writer, lambda *_args, **_kwargs: "pack")
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertEqual(len(calls), 1)
        self.assertIn("同上", stored)
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertEqual(outcome["progress"]["pipeline"]["action"], "wait")
        self.assertIn("根据建议修改会按下面这些项改", outcome["message"]["content"])
        self.assertEqual(outcome["message"]["options"], ["根据建议修改"])

    def test_write_failure_without_a_draft_stays_on_the_gate(self):
        folder = Path(tempfile.mkdtemp())
        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "brief": "雨夜",
            "progress": {"pipeline": {"action": "write", "current": "feed", "accepted": ["script", "asset", "storyboard", "seam"], "only": ""}},
        }

        def writer(*_args, **_kwargs):
            raise RuntimeError("模型没有返回 JSON")

        outcome = execute(project, folder, _base_locks(), writer, lambda *_args, **_kwargs: "pack")
        self.assertEqual(outcome["status"], "gate")
        self.assertEqual(outcome["progress"]["phase"], "gate_feed")
        self.assertTrue(outcome["progress"]["pipeline"]["retry_write"])
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertEqual(outcome["message"]["options"], ["继续"])
        self.assertIn("没写完", outcome["message"]["content"])

    def test_feed_text_field_is_kept_and_an_empty_feed_is_rewritten(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "分镜.md").write_text("分镜正文 L01 她拿起药盒。\n", encoding="utf-8")
        (internal / "previs.md").write_text("## 段 1\n预演正文\n", encoding="utf-8")
        (internal / "assets.md").write_text("#### 图1 · 药盒\n16:9\n", encoding="utf-8")
        draft = "\n".join((
            "## 【投喂单元 1/1】",
            "subject_definitions:",
            "<Subject 1> is a medicine box on a table.",
            "summary:",
            "The box sits in warm light.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "detailed_description:",
            "[Shot 1] <Subject 1> rests on the table.",
            "overall_soundscape:",
            "Quiet room tone.",
            "non_diegetic_music:",
            "A soft pulse.",
        ))
        project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "brief": "药盒",
            "progress": {
                "pipeline": {
                    "action": "write",
                    "current": "feed",
                    "accepted": ["script", "asset", "storyboard", "seam"],
                    "only": "",
                }
            },
        }

        def writer(brief, *_args, **_kwargs):
            return {"text": draft}

        kept = execute(project, folder, _base_locks(), writer, lambda *_a, **_k: "pack")
        stored = (internal / "feed.md").read_text(encoding="utf-8")
        self.assertIn("subject_definitions", stored)
        self.assertNotEqual(kept["progress"]["pipeline"].get("report"), "封装稿是空的")

        empty_dir = Path(tempfile.mkdtemp())
        empty_internal = empty_dir / "_内部_"
        empty_internal.mkdir()
        (empty_internal / "分镜.md").write_text("分镜正文\n", encoding="utf-8")
        (empty_internal / "previs.md").write_text("预演正文\n", encoding="utf-8")
        empty = execute(
            project,
            empty_dir,
            _base_locks(),
            lambda *_a, **_k: {},
            lambda *_a, **_k: "pack",
        )
        self.assertEqual(empty["progress"]["pipeline"]["report"], "封装稿是空的")
        self.assertTrue(empty["progress"]["pipeline"]["retry_write"])
        self.assertIn("再写一版", empty["message"]["content"])
        self.assertFalse((empty_internal / "feed.md").is_file())

        calls = []

        def rewrite(brief, *_args, **_kwargs):
            calls.append(brief)
            return {"feed": draft}

        again_project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "brief": "药盒",
            "progress": {
                "pipeline": {
                    "action": "rewrite",
                    "current": "feed",
                    "accepted": ["script", "asset", "storyboard", "seam"],
                    "passed": False,
                    "report": "封装稿是空的",
                    "repair": "封装稿是空的",
                    "only": "",
                }
            },
        }
        execute(again_project, empty_dir, _base_locks(), rewrite, lambda *_a, **_k: "pack")
        self.assertTrue(calls)
        self.assertIn("任务：提示词封装", calls[0])
        self.assertNotIn("任务：建议修补", calls[0])
        self.assertIn("分镜正文", calls[0])
        self.assertNotIn("预演正文", calls[0])
        self.assertIn("subject_definitions", (empty_internal / "feed.md").read_text(encoding="utf-8"))

    def test_blank_previs_fails_the_storyboard_gate_and_rewrites_from_the_board(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "分镜.md").write_text("分镜正文 L01 她进门。\n", encoding="utf-8")
        project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "brief": "药盒",
            "progress": {
                "pipeline": {
                    "action": "write",
                    "current": "storyboard",
                    "accepted": ["script", "asset"],
                    "only": "",
                }
            },
        }
        empty = execute(
            project,
            folder,
            _base_locks(),
            lambda *_a, **_k: {"storyboard": "分镜正文 L01 她进门。", "previs": "没有段"},
            lambda *_a, **_k: "pack",
        )
        self.assertFalse(empty["progress"]["pipeline"]["passed"])
        self.assertIn("缺镜号", empty["progress"]["pipeline"]["report"])
        self.assertEqual(empty["progress"]["pipeline"]["repairs"], 0)
        self.assertFalse(empty["progress"]["pipeline"].get("retry_write"))
        self.assertIn("补全", empty["message"]["options"])
        self.assertNotIn("先用这一稿继续", empty["message"]["options"])
        self.assertFalse((internal / "previs.md").is_file())

        calls = []
        board = "\n".join((
            "## S01",
            "动作：她进门",
            "景别机位：中景，门口平视",
            "时长：6",
            "资产：A1",
        ))

        def rewrite(brief, *_args, **_kwargs):
            calls.append(brief)
            return {"storyboard": board, "previs": "## 段 1\n第 1 格：不要把这段写成预演稿"}

        (folder / "spec.json").write_text(
            '{"assets":[{"id":"A1","title":"门"}],"shots":[{"id":"S01","duration":4,"prompt":"按这张资产图演这一镜","images":["A1"]}]}',
            encoding="utf-8",
        )
        filled = execute(
            {
                "template": "short-drama-director",
                "model": "qwen3.8-flash",
                "brief": "药盒",
                "progress": {
                    "pipeline": {
                        "action": "write",
                        "current": "storyboard",
                        "accepted": ["script", "asset"],
                        "passed": True,
                        "report": "",
                        "repair": "",
                        "only": "",
                    }
                },
            },
            folder,
            _base_locks(),
            rewrite,
            lambda *_a, **_k: "pack",
        )
        self.assertTrue(calls)
        self.assertIn("任务：分镜", calls[0])
        self.assertNotIn("预演：1", calls[0])
        self.assertNotIn("任务：建议修补", calls[0])
        self.assertTrue(filled["progress"]["pipeline"]["passed"], filled["progress"]["pipeline"].get("report"))
        self.assertEqual(filled["spec"]["shots"][0]["id"], "S01")
        self.assertEqual(filled["spec"]["shots"][0]["duration"], 6)
        self.assertEqual(filled["spec"]["shots"][0]["images"], ["A1"])
        self.assertFalse((internal / "previs.md").is_file())

    def test_asset_repair_keeps_blocks_the_model_left_out(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "assets.md").write_text(
            "#### 图1 · 胶囊（道具）\n旧的药盒\n\n#### 图2 · 客厅（场景母版）\n16:9\n旧的客厅\n",
            encoding="utf-8",
        )
        locks = _base_locks()
        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "brief": "药盒广告",
            "progress": {
                "pipeline": {
                    "action": "rewrite",
                    "current": "asset",
                    "accepted": ["script"],
                    "only": "",
                    "repair": "[-] FAIL: A6 图1 道具未禁手持",
                    "passed": False,
                }
            },
        }

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            return {"image_prompts": "#### 图1 · 胶囊（道具）\n禁止手持，16:9，道具设定图"}

        outcome = execute(project, folder, locks, writer, lambda *args, **kwargs: "pack")
        stored = (internal / "assets.md").read_text(encoding="utf-8")
        # Since A' (character-less scenery films are legal) the empty-cast
        # fixture gets a scene-only skeleton; the written blocks are
        # off-skeleton so the gate blocks and stored blocks stay untouched.
        # The keep-missing-blocks property itself is asserted directly below.
        self.assertIn("图2 · 客厅", stored)
        self.assertIn("旧的客厅", stored)
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertIn("不在骨架里", str(outcome["progress"]["pipeline"].get("repair") or ""))
        merged = keep_missing_asset_blocks(
            "#### 图1 · 甲\nA\n\n#### 图2 · 乙\nB\n",
            "#### 图1 · 甲\n新\n",
        )
        self.assertIn("图2 · 乙", merged)
        self.assertIn("新", merged)
        moved = asset_markdown({"image_prompts": "", "script": "#### 图1 · 甲\n新\n\n#### 图2 · 乙\nB\n"})
        self.assertIn("图2 · 乙", moved)
        folded = apply_structured_assets(
            "#### 图1 · 胶囊道具\n旧药盒\n\n#### 图2 · 客厅场景母版\n旧客厅\n",
            [{"title": "胶囊道具", "prompt": "禁止手持。16:9。道具设定图。"}],
        )
        self.assertIn("禁止手持", folded)
        self.assertIn("旧客厅", folded)
        kept = apply_structured_assets(
            "#### 图1 · 胶囊道具设定图\n道具设定图。16:9。正面视图。45° 侧视图。顶部俯视图。关键细节特写。禁止手持。\n",
            [{"title": "图1 · 胶囊道具设定图", "prompt": "短提示，没有禁手持。"}],
        )
        self.assertIn("禁止手持", kept)
        self.assertNotIn("短提示", kept)
        voiced = patch_asset_phrases(
            "#### 图4 · 女主角色四格纯图板\n全图共 4 格。音色速览：soft\n",
            classify=lambda pieces: ["未知"] * len(pieces),
        )
        self.assertIn("≤8 词音色速览", voiced)
        self.assertIn("fifth panel", voiced.lower())
        rebuilt = assets_from_markdown(
            "#### 图1 · 胶囊道具设定图\n甲\n\n#### 图2 · 客厅场景母版\n乙\n",
            [{"id": "图1", "references": ["U1"], "title": "胶囊道具设定图"}],
        )
        self.assertEqual([item["id"] for item in rebuilt], ["图1", "图2"])
        self.assertEqual(rebuilt[0]["references"], ["U1"])

    def test_feed_and_previs_failures_stop_without_a_rewrite(self):
        folder = Path(tempfile.mkdtemp())
        locks = _base_locks()
        calls = []

        def feed_writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"feed": "只有一段文字"}

        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "progress": {"pipeline": {"action": "write", "current": "feed", "accepted": ["script", "asset", "storyboard", "seam"], "only": ""}},
        }
        outcome = execute(project, folder, locks, feed_writer, lambda *args, **kwargs: "pack")
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        after_feed = len(calls)
        self.assertEqual(sum("各节点正文" in call for call in calls), 3)
        execute({"template": "short-drama-director", "progress": outcome["progress"]}, folder, locks, feed_writer, lambda *args, **kwargs: "pack")
        self.assertEqual(len(calls), after_feed)
        self.assertIn("根据建议修改会按下面这些项改", outcome["message"]["content"])
        self.assertNotIn("已按检查结果自动改了", outcome["message"]["content"])

        def board_writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            return {"storyboard": "她进门。", "previs": "没有段"}

        board = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "progress": {"pipeline": {"action": "write", "current": "storyboard", "accepted": ["script", "asset"], "only": ""}},
        }
        before_board = len(calls)
        stopped = execute(board, folder, locks, board_writer, lambda *args, **kwargs: "pack")
        self.assertFalse(stopped["progress"]["pipeline"]["passed"])
        self.assertEqual(stopped["progress"]["phase"], "gate_storyboard")
        self.assertFalse(any(path.name.endswith("-预演故事板.md") for path in folder.iterdir()))
        self.assertEqual(sum("各节点正文" in call for call in calls[before_board:]), 1)

    def test_storyboard_repair_keeps_panels_and_asks_for_real_grids(self):
        rich = "\n".join((
            "## 段 1",
            "**本段要验什么**：她站在门内",
            "**风险提示**：左右别换",
            "### 故事板提示词（1 格）",
            "第 1 格：她站在门内，身体朝门，手抬在门把前，镜头在侧面中景。",
            "看图先看这三点：门、人、手",
            "预演故事板：段1~段1 ✅",
        ))
        summary = "段1验证客厅。段2验证门口。"
        self.assertEqual(keep_richer_board(rich, summary), rich)
        self.assertIn("第 1 格", keep_richer_board(summary, rich))
        longer = "## 段 1\n第 1 格：她站着。\n" + ("多余说明，没有六问。\n" * 30)
        shorter = "\n".join((
            "## 段 1",
            "**本段要验什么**：站位",
            "**风险提示**：左右别换",
            "### 故事板提示词（1 格）",
            "第 1 格：她站在门内，身体朝门，视线看向门外，手抬着，镜头在侧面，光从门内照来。",
            "看图先看这三点：人、门、光",
            "预演故事板：段1~段1 ✅",
        ))
        self.assertLess(len(shorter), len(longer))
        self.assertEqual(keep_richer_board(longer, shorter), shorter)
        checked = previs_check_text(summary, "段 1\n" + rich, "M2")
        self.assertIn("第 1 格", checked)
        self.assertNotIn("验证客厅", checked)
        self.assertIn("景别机位", _INSTRUCTION["storyboard"])
        self.assertIn("不要写段、格、六问", _INSTRUCTION["storyboard"])
        self.assertNotIn("第 1 格：", _INSTRUCTION["storyboard"])

        from end.stage_runner import coerce_previs, render_previs_markdown

        json_previs = "[{'segment_id': '段 1', 'check_focus': '站位', 'risk_alert': '勿对调', 'grid_count': 1, 'grids': [{'grid_index': 1, 'prompt': '第 1 格：人在门内。看图先看这三点：人、门、光'}]}]"
        rendered = render_previs_markdown(json_previs, "M1")
        self.assertIn("**本段要验什么**：站位", rendered)
        self.assertIn("### 故事板提示词（1 格）", rendered)
        self.assertNotIn("'check_focus'", rendered)
        as_list = [
            {
                "segment_id": "段 1",
                "check_focus": "站位",
                "risk_alert": "勿对调",
                "grid_count": 1,
                "grids": [
                    {
                        "grid_index": 1,
                        "prompt": "第 1 格：人在门内。看图先看这三点：人、门、光",
                    }
                ],
            }
        ]
        coerced = coerce_previs(as_list, "M1")
        self.assertIn("**本段要验什么**：站位", coerced)
        self.assertNotIn("check_focus", coerced)
        # The old bug: str(list) must never be what we persist.
        self.assertNotEqual(coerced.strip(), str(as_list).strip())

        folder = Path(tempfile.mkdtemp())
        locks = _base_locks()
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None):
            calls.append(brief)
            if len(calls) == 1:
                return {"storyboard": "段1她进门。", "previs": rich}
            return {"storyboard": summary, "previs": summary}

        project = {
            "template": "short-drama-director",
            "model": "deepseek-v4-pro",
            "progress": {"pipeline": {"action": "write", "current": "storyboard", "accepted": ["script", "asset"], "only": ""}},
        }
        stopped = execute(project, folder, locks, writer, lambda *args, **kwargs: "pack")
        self.assertFalse(stopped["progress"]["pipeline"]["passed"])
        self.assertEqual(sum("各节点正文" in call for call in calls), 1)
        self.assertGreater(len(calls), 1)
        self.assertEqual(stopped["progress"]["pipeline"]["repairs"], 0)
        self.assertIn("缺镜号", stopped["progress"]["pipeline"]["report"])
        self.assertFalse((folder / "_内部_" / "previs.md").is_file())

    def test_c31_alone_does_not_keep_a_failing_exit_once_its_lines_are_hidden(self):
        from end.repair_units import units_for

        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(
            "## 【投喂单元 1/1】\nsubject_definitions:\n<Subject 1> a woman.\n",
            encoding="utf-8",
        )
        only_c31 = "\n".join((
            "[+] 时长4s | model=h3",
            "[-] FAIL: C31 CT6-WIR 缺失 M1《素材接线单》",
            "[-] 1 error(s)",
        ))
        with patch("end.gates.run_script", return_value=(1, only_c31)):
            code, shown = check_feed(path, "h3", "M1", "1")
        self.assertEqual(code, 0)
        self.assertNotIn("C31", shown)
        self.assertEqual(units_for("feed", shown, feed=path.read_text(encoding="utf-8")), [])
        mixed = only_c31 + "\n[-] FAIL: H1 Ref2VA 缺段"
        with patch("end.gates.run_script", return_value=(1, mixed)):
            code, shown = check_feed(path, "h3", "M1", "1")
        self.assertEqual(code, 1)
        self.assertIn("H1", shown)
        self.assertNotIn("C31", shown)
        self.assertTrue(units_for("feed", shown, feed=path.read_text(encoding="utf-8")))
        with patch("end.gates.run_script", return_value=(1, only_c31)):
            code, shown = check_prompt(path, "h3", "1")
        self.assertEqual(code, 0)
        self.assertNotIn("C31", shown)

    def test_h3_feed_is_not_rejected_for_missing_seven_section_units(self):
        folder = Path(tempfile.mkdtemp())
        body = "\n".join((
            "## 【投喂单元 1/1】",
            "duration 15s",
            "subject_definitions:",
            "<Subject 1> is a woman standing indoors.",
            "summary:",
            "She waits by the door.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved for the woman.",
            "detailed_description:",
            "[Shot 1] She stands inside. A narrator (S1) says in an off-screen voiceover: <d>[Chinese] 留下。</d>",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
        ))
        path = folder / "feed.md"
        path.write_text(body, encoding="utf-8")
        code, report = check_feed(path, "h3", "M2", "1")
        self.assertNotIn("未找到投喂单元", report)
        self.assertIn("H9", report)
        self.assertNotEqual(code, 0)
        patched = patch_h3_voiceover(body)
        self.assertIn("lips remain completely closed", patched)
        path.write_text(patched, encoding="utf-8")
        again, again_report = check_feed(path, "h3", "M2", "1")
        self.assertNotIn("未找到投喂单元", again_report)
        self.assertNotIn("H9 画外声缺闭口证据", again_report)
        self.assertEqual(again, 0)

    def test_h3_lock_rejects_prose_units_without_calling_the_seedance_gate(self):
        import importlib.util

        from end.gates import GATE_CHECK, H3_STRUCTURE_MARK, VALIDATOR
        from end.product_names import MISSING_UNITS
        from end.repair_units import units_for

        checks_spec = importlib.util.spec_from_file_location(
            "feed_checks_for_h3_route",
            ROOT / "Agents" / "checks.py",
        )
        checks = importlib.util.module_from_spec(checks_spec)
        checks_spec.loader.exec_module(checks)

        prose = "\n\n".join((
            "\n".join((
                "## 【封装单元 %s/5】" % index,
                "duration: %s" % duration,
                "A woman waits in the doorway and speaks. <d>[Chinese] 留下。</d>",
            ))
            for index, duration in ((1, 11), (2, 11), (3, 10), (4, 13), (5, 11))
        )) + "\n"
        self.assertNotIn("subject_definitions", prose)
        self.assertTrue(feed_uses_h3(prose, "h3"))
        self.assertFalse(feed_uses_h3(prose, "2.5"))
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(prose, encoding="utf-8")
        with patch("end.gates.run_script") as run:
            code, report = check_feed(path, "h3", "M1", "1")
        run.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn(H3_STRUCTURE_MARK, report)
        self.assertIn("subject_definitions", report)
        self.assertNotIn(MISSING_UNITS, report)
        self.assertNotIn("未找到封装单元", report)
        self.assertNotIn("六道闸门", report)
        for number in range(1, 6):
            self.assertIn("[段%s]" % number, report)
        units = units_for("feed", report, feed=prose)
        self.assertEqual([unit["number"] for unit in units], [1, 2, 3, 4, 5])
        self.assertTrue(all("不是 H3 结构" in unit["suggestion"] for unit in units))
        checked = checks.check_feed_draft(prose, {"locks": {"model": "h3", "material_mode": "M1", "track": "1"}})
        self.assertFalse(checked["ok"])
        shown = "\n".join(checked["errors"])
        self.assertIn(H3_STRUCTURE_MARK, shown)
        self.assertNotIn("未找到封装单元", shown)

        seedance_body = "\n".join((
            "## 【封装单元 1/1】",
            "【画幅风格】16:9 横屏",
            "【场景资产】房间",
            "【核心人物】甲",
            "【站位声明】甲在门内。",
            "【时间轴分镜】",
            "00:00-00:04 [镜头1] 中景 · 平视 · 固定。甲站着。声音：无。台词：无。",
        ))
        path.write_text(seedance_body, encoding="utf-8")
        with patch("end.gates.run_script") as run:
            code, report = check_feed(path, "h3", "M1", "1")
        run.assert_not_called()
        self.assertEqual(code, 1)
        self.assertIn(H3_STRUCTURE_MARK, report)
        self.assertNotIn(MISSING_UNITS, report)
        self.assertNotIn("六道闸门", report)
        self.assertNotIn(str(GATE_CHECK), report)
        self.assertNotIn(str(VALIDATOR), report)

    def test_structured_h3_draft_still_uses_the_h3_checker(self):
        from end.gates import GATE_CHECK, H3_STRUCTURE_MARK, VALIDATOR

        body = "\n".join((
            "## 【封装单元 1/1】",
            "duration: 20",
            "subject_definitions:",
            "<Subject 1> is a woman standing indoors.",
            "summary:",
            "She waits by the door.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved for the woman.",
            "detailed_description:",
            "[Shot 1] She stands inside. A narrator (S1) says in an off-screen voiceover: <d>[Chinese] 留下。</d>",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
        ))
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(body, encoding="utf-8")
        seen = []
        real_run = __import__("end.gates", fromlist=["run_script"]).run_script

        def spy(script, args, timeout=90):
            seen.append(Path(script).name)
            return real_run(script, args, timeout)

        with patch("end.gates.run_script", side_effect=spy):
            code, report = check_feed(path, "h3", "M1", "1")
        self.assertNotEqual(code, 0)
        self.assertEqual(seen, ["validate_prompt.py"])
        self.assertNotIn("gate_check.py", seen)
        self.assertIn("H9", report)
        # Duration copy moved from 「声明时长」 to 「时长Ns」 in the Wan-era
        # validator output; the check is that the declared duration was parsed.
        self.assertIn("时长", report)
        self.assertNotIn(H3_STRUCTURE_MARK, report)
        self.assertNotIn("未找到封装单元", report)
        self.assertNotIn("六道闸门", report)
        self.assertNotIn(str(GATE_CHECK), report)
        # The stored h3 lock validates through the Wan channel (cc9f410).
        self.assertIn("model=wan", report)
        self.assertNotIn(str(VALIDATOR), report)
        import importlib.util

        checks_spec = importlib.util.spec_from_file_location(
            "feed_checks_for_h3_duration",
            ROOT / "Agents" / "checks.py",
        )
        checks = importlib.util.module_from_spec(checks_spec)
        checks_spec.loader.exec_module(checks)
        spoken = checks.check_feed_draft(body, {
            "locks": {"model": "h3", "material_mode": "M1", "track": "1"},
            "storyboard": "时长：20\n对白：甲：这句必须原样留下。",
        })
        self.assertFalse(spoken["ok"])
        self.assertIn("对白被压缩", spoken["report"])
        self.assertIn("H9", spoken["report"])

    def test_non_h3_model_still_uses_the_seedance_gate(self):
        from end.gates import H3_STRUCTURE_MARK
        from end.product_names import MISSING_UNITS

        prose = "\n".join((
            "## 【封装单元 1/2】",
            "A woman waits.",
            "",
            "## 【封装单元 2/2】",
            "She leaves.",
        ))
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(prose, encoding="utf-8")
        for model in ("2.5", "2.0"):
            code, report = check_feed(path, model, "M1", "1")
            self.assertNotEqual(code, 0, model)
            self.assertIn(MISSING_UNITS, report, model)
            self.assertNotIn(H3_STRUCTURE_MARK, report, model)
            self.assertNotIn("H9", report, model)
        sheet = "\n".join((
            "## 【封装单元 1/1】",
            "【画幅风格】16:9 横屏",
            "【场景资产】房间",
            "【核心人物】甲",
            "【站位声明】甲在门内。",
            "【时间轴分镜】",
            "00:00-00:04 [镜头1] 中景 · 平视 · 固定。甲站着。声音：无。台词：无。",
        ))
        path.write_text(sheet, encoding="utf-8")
        code, report = check_feed(path, "2.5", "M1", "1")
        self.assertIn("六道闸门", report)
        self.assertIn("model=2.5", report)
        self.assertNotIn(H3_STRUCTURE_MARK, report)
        self.assertNotIn(MISSING_UNITS, report)

    def test_h3_segment_object_is_written_as_six_section_text(self):
        payload = {
            "model": "MiniMax H3",
            "segments": [{
                "time_range": "0:00-0:15",
                "format": "Ref2VA (Six-section)",
                "content": {
                    "subject_definitions": "<Subject 1> is a woman standing indoors.",
                    "summary": "She waits by the door.",
                    "retention_analysis": "<Subject 1>: fully_preserved for the woman.",
                    "detailed_description": "[Shot 1] She stands inside.",
                    "overall_soundscape": "Room tone.",
                    "non_diegetic_music": "none.",
                },
            }],
        }
        text = render_feed_text(payload)
        self.assertEqual(render_feed_text(str(payload)), text)
        self.assertTrue(text.startswith("## 【封装单元 1/1 · 段1】"))
        self.assertIn("\nsubject_definitions:\n", text)
        self.assertIn("duration: 15", text)
        self.assertTrue(feed_uses_h3(text, "h3"))
        self.assertEqual(render_feed_text(text), text)
        later = render_feed_text({"segments": [{
            "time_range": "0:15-0:30",
            "content": {"detailed_description": "[Shot 6] At 00:18.000 she turns."},
        }]})
        self.assertIn("[Shot 6] At 00:03.000", later)
        self.assertNotIn("00:18.000", later)
        bare = "\n".join((
            "subject_definitions",
            "<Subject 1> is a woman standing indoors.",
            "summary",
            "She waits.",
            "retention_analysis",
            "<Subject 1>: fully_preserved for the woman.",
            "non_diegetic_music",
            "none.",
            "overall_soundscape",
            "Room tone.",
            "detailed_description",
            "[Shot 1] At 00:00.000, she stands inside.",
            "[Shot 2] At 00:04.000, the camera cuts closer.",
            "[Shot 3] At 00:16.000, the camera cuts to the door.",
        ))
        self.assertTrue(feed_uses_h3(bare, "h3"))
        loose = render_feed_text(bare)
        self.assertIn("\nsubject_definitions:\n", loose)
        self.assertNotIn("[Shot 1] At", loose)
        # The stored h3 lock follows Wan 3.0's 30s cap (cc9f410): shots at
        # 0/4/16s now pack into a single unit instead of splitting at 15s.
        self.assertEqual(loose.count("## 【封装单元"), 1)
        loose_path = Path(tempfile.mkdtemp()) / "feed.md"
        loose_path.write_text(loose, encoding="utf-8")
        _loose_code, loose_report = check_feed(loose_path, "h3", "M2", "1")
        self.assertNotIn("未找到投喂单元", loose_report)
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(text, encoding="utf-8")
        _code, report = check_feed(path, "h3", "M2", "1")
        self.assertNotIn("未找到投喂单元", report)

    def test_h3_sections_are_reordered_before_the_check(self):
        swapped = "\n".join((
            "## 【投喂单元 1/1】",
            "subject_definitions:",
            "<Subject 1> is a woman.",
            "summary:",
            "She waits.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
            "detailed_description:",
            "[Shot 1] She stands inside.",
            "",
            "强制禁止项：禁字幕。",
        ))
        text = render_feed_text(swapped)
        detailed = text.index("detailed_description:")
        sound = text.index("overall_soundscape:")
        music = text.index("non_diegetic_music:")
        self.assertLess(detailed, sound)
        self.assertLess(sound, music)
        self.assertIn("[Shot 1] She stands inside.", text)
        self.assertTrue(text.rstrip().endswith("强制禁止项：禁字幕。"))
        self.assertEqual(render_feed_text(text), text)

    def test_h3_units_do_not_share_a_clock(self):
        from end.gates import check_feed
        from end.stage_runner import normalize_h3_shot_cuts

        raw = "\n".join((
            "## 【投喂单元 1/2】",
            "subject_definitions:",
            "<Subject 1> is a woman.",
            "summary:",
            "She waits.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "detailed_description:",
            "[Shot 1] At 00:00.000, she sits on the sofa.",
            "[Shot 2] At 00:05.000, the camera cuts to her face.",
            "[Shot 3] At 00:08.000, the shot transitions to the door.",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
            "",
            "## 【投喂单元 2/2】",
            "subject_definitions:",
            "<Subject 1> is a woman.",
            "summary:",
            "She stands.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "detailed_description:",
            "[Shot 1] At 00:00.000, she stands up.",
            "[Shot 2] At 00:04.000, the camera cuts closer.",
            "[Shot 3] At 00:22.000, the shot changes to the window.",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
        ))
        settled = normalize_h3_shot_cuts(raw)
        self.assertNotIn("[Shot 1] At", settled)
        # With the h3 lock on Wan 3.0's 30s cap (cc9f410), unit 2's 22s cut
        # no longer forces a split: two units stay two.
        self.assertEqual(settled.count("## 【投喂单元"), 2)
        self.assertIn("## 【投喂单元 1/2】", settled)
        self.assertIn("## 【投喂单元 2/2】", settled)
        self.assertIn("00:22.000", settled)
        self.assertIn("[Shot 2] At 00:05.000", settled)
        self.assertIn("[Shot 3] At 00:08.000", settled)
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(raw, encoding="utf-8")
        _code, report = check_feed(path, "h3", "M2", "1")
        self.assertNotIn("未严格递增", report)
        self.assertNotIn("不得带时间戳", report)
        self.assertNotIn("最后切点", report)
        stored = path.read_text(encoding="utf-8")
        self.assertNotIn("[Shot 1] At", stored)
        self.assertEqual(stored.count("## 【投喂单元"), 2)

    def test_leading_clock_moves_behind_the_shot_tag(self):
        raw = "\n".join((
            "## 【投喂单元 1/1】",
            "subject_definitions:",
            "<Subject 1> is a woman.",
            "summary:",
            "She waits.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "detailed_description:",
            "At 00:00.000 [Shot 1] 全景，她坐着。",
            "At 00:04.000 [Shot 2] 中景，她抬头。",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
        ))
        from end.stage_runner import normalize_h3_shot_cuts
        settled = normalize_h3_shot_cuts(raw)
        self.assertIn("[Shot 1] 全景，她坐着。", settled)
        self.assertNotIn("At 00:00.000", settled)
        self.assertIn("[Shot 2] At 00:04.000, 中景，她抬头。", settled)
        self.assertNotIn("At 00:04.000 [Shot 2]", settled)

    def test_h3_angle_and_bare_fields_are_colons_before_the_ready_shortcut(self):
        raw = "\n".join((
            "## 【投喂单元 1/2】",
            "subject_definitions:",
            "<Subject 1> is a woman standing indoors.",
            "summary: She waits by the door.",
            "retention_analysis:",
            "<Subject 1>: fully_preserved.",
            "detailed_description:",
            "[Shot 1] <Subject 1> stands inside.",
            "[Shot 2] At 00:04.000, the camera cuts closer.",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "Soft pulse. " * 150,
            "",
            "## 【投喂单元 2/2】",
            "subject_definitions:",
            "<Subject 1> is a woman standing indoors.",
            "【summary】",
            "She leaves.",
            "<retention_analysis>",
            "<Subject 1>: fully_preserved.",
            "</retention_analysis>",
            "<detailed_description>",
            "[Shot 1] <Subject 1> turns toward the door. The sign reads \"门\".",
            "She says: <d>[Chinese] 走。</d>",
            "[Shot 2] At 00:06.000, the camera cuts to the door.",
            "</detailed_description>",
            "【overall_soundscape】",
            "Room tone.",
            "non_diegetic_music",
            "none.",
        ))
        text = render_feed_text(raw)
        self.assertIn("summary: She waits by the door.", text)
        self.assertIn("[Shot 2] At 00:06.000, the camera cuts to the door.", text)
        self.assertIn("[Shot 1] <Subject 1> turns toward the door.", text)
        self.assertIn("\nsummary:\nShe leaves.", text)
        self.assertIn("\nretention_analysis:\n", text)
        self.assertIn("\ndetailed_description:\n", text)
        self.assertIn("\noverall_soundscape:\n", text)
        self.assertIn("\nnon_diegetic_music:\n", text)
        self.assertNotIn("<detailed_description>", text)
        self.assertNotIn("</detailed_description>", text)
        self.assertNotIn("<retention_analysis>", text)
        self.assertNotIn("【summary】", text)
        self.assertNotIn("【overall_soundscape】", text)
        self.assertNotRegex(text, r"(?m)^non_diegetic_music$")
        self.assertIn("duration: 4", text)
        self.assertIn("duration: 6", text)
        self.assertEqual(render_feed_text(text), text)
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(raw, encoding="utf-8")
        code, report = check_prompt(path, "h3", "1")
        self.assertEqual(code, 0, report)
        self.assertNotIn("C31", report)
        self.assertNotIn("H4 正文出现中文", report)
        self.assertNotIn("情绪锚点", report)
        self.assertNotIn("九宫格", report)
        self.assertNotIn("接线单", report)
        stored = path.read_text(encoding="utf-8")
        self.assertNotIn("<detailed_description>", stored)
        self.assertIn("duration: 6", stored)

    @unittest.skipUnless(
        (ROOT / "data" / "web_projects" / "6c2ee3338c22" / "_内部_" / "feed.md").is_file(),
        "依赖本机未跟踪的实盘 feed.md 数据，仓库检出中不存在",
    )
    def test_live_h3_feed_has_no_hard_failures(self):
        source = ROOT / "data" / "web_projects" / "6c2ee3338c22" / "_内部_" / "feed.md"
        path = Path(tempfile.mkdtemp()) / "feed.md"
        path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        code, report = check_prompt(path, "h3", "1")
        self.assertEqual(code, 0, report)
        self.assertNotIn("C31", report)
        self.assertNotIn("情绪锚点", report)
        self.assertNotIn("九宫格", report)
        self.assertNotIn("接线单", report)
        self.assertNotIn("H4 正文出现中文", report)
        stored = path.read_text(encoding="utf-8")
        self.assertNotIn("<detailed_description>", stored)
        self.assertIn("[Shot 3] At 00:08.000, the shot transitions to an extreme close-up", stored)
        for shown in ("duration: 5", "duration: 7", "duration: 8", "duration: 12"):
            self.assertIn(shown, stored)

    def test_h3_duration_follows_the_last_cut_and_skips_the_footer(self):
        from end.stage_runner import normalize_h3_shot_cuts

        raw = "\n".join((
            "## 【投喂单元 1/1】",
            "subject_definitions:",
            "<Subject 1> is a woman.",
            "detailed_description:",
            "[Shot 1] [00:00.000-00:03.000] <Subject 1> sits.",
            "[Shot 2] At 00:08.000, the camera cuts closer.",
            "[Shot 3] At 00:04.500, the camera cuts to the door.",
            "overall_soundscape:",
            "Room tone.",
            "non_diegetic_music:",
            "none.",
            "",
            "---",
            "[Shot 9] At 00:12.000, ignore this footer.",
            "duration: 20",
        ))
        text = normalize_h3_shot_cuts(raw)
        self.assertIn("duration: 5", text)
        self.assertNotIn("duration: 4", text)
        self.assertLess(text.index("duration: 5"), text.index("---"))
        self.assertIn("duration: 20", text)
        self.assertIn("[Shot 2] At 00:08.000", text)
        self.assertIn("[Shot 3] At 00:04.500", text)
        self.assertNotIn("[00:00.000-00:03.000]", text)
        wrapped = "<summary>summary</summary>\n【detailed_description】detailed_description\n"
        once = render_feed_text(wrapped)
        self.assertIn("summary: summary", once)
        self.assertIn("detailed_description: detailed_description", once)
        self.assertEqual(render_feed_text(once), once)

    def test_h3_feed_contract_and_advisory_qc_stay_off_the_ready_path(self):
        from end.stage_runner import advisory_qc_enabled, stage_instruction

        h3 = stage_instruction("feed", {"model": "h3"})
        self.assertNotIn("写七段", h3)
        self.assertIn("总体描述:", h3)
        self.assertIn("万相官方公式", h3)
        self.assertIn("不要写 summary 或 retention_analysis", h3)
        from end.product_names import H3_SUBJECT_SOUND_RULE

        self.assertNotIn(H3_SUBJECT_SOUND_RULE, h3)
        self.assertNotIn("retention_analysis:", h3)
        self.assertNotIn("<d>[Chinese]", h3)
        self.assertIn("不要字幕、不要水印、不要复杂文字", h3)
        seedance = stage_instruction("feed", {"model": "2.5"})
        self.assertIn("下面写七段", seedance)
        self.assertNotIn("<d>[Chinese]", seedance)
        self.assertNotIn(H3_SUBJECT_SOUND_RULE, seedance)

        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "feed.md").write_text("subject_definitions:\nhello\n", encoding="utf-8")
        locks = _base_locks(delivery="2")
        project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "title": "雨夜",
            "progress": {
                "pipeline": {
                    "action": "finish",
                    "current": "feed",
                    "accepted": ["script", "asset", "storyboard", "feed"],
                }
            },
        }
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None):
            calls.append(brief or "")
            return {"text": "质检意见"}

        with patch("end.stage_runner.check_feed", return_value=(0, "PASSED")):
            ready = execute(project, folder, locks, writer, lambda *args, **kwargs: "")
        self.assertEqual(ready["progress"]["phase"], "prompts_ready")
        self.assertFalse(any("任务：独立质检" in call for call in calls))
        self.assertFalse((internal / "质检.md").is_file())

        calls.clear()
        with patch.dict("os.environ", {"AIVIDEO_ADVISORY_QC": "1"}):
            self.assertTrue(advisory_qc_enabled())
            with patch("end.stage_runner.check_feed", return_value=(0, "PASSED")):
                execute(project, folder, locks, writer, lambda *args, **kwargs: "")
        self.assertTrue(any("任务：独立质检" in call for call in calls))
        self.assertIn("质检意见", (internal / "质检.md").read_text(encoding="utf-8"))

        with patch("end.stage_runner.check_feed", return_value=(1, "[-] FAIL: H1 缺段")):
            failed = execute(project, folder, locks, writer, lambda *args, **kwargs: "")
        self.assertEqual(failed["stage"], "投喂机检")
        self.assertEqual(failed["progress"]["phase"], "gate_machine")
        self.assertIn("投喂机检没过", failed["message"]["content"])
        self.assertNotIn("独立质检", failed["stage"])
        self.assertNotIn("独立质检", failed["message"]["content"])

    def test_finish_does_not_ask_for_an_offline_board(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "_内部_").mkdir()
        locks = _base_locks(delivery="1")
        project = {
            "template": "short-drama-director",
            "model": "qwen3.8-flash",
            "title": "雨夜",
            "progress": {
                "pipeline": {
                    "action": "finish",
                    "current": "seam",
                    "accepted": ["script", "asset", "storyboard", "feed", "seam"],
                    "passed": True,
                }
            },
        }
        calls = []

        def writer(brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None):
            calls.append(brief or "")
            return {"text": "看板说明"}

        with patch("end.stage_runner.check_feed", return_value=(0, "PASSED")):
            ready = execute(project, folder, locks, writer, lambda *args, **kwargs: "")
        self.assertEqual(ready["progress"]["phase"], "prompts_ready")
        self.assertFalse(any("任务：离线看板" in call for call in calls))
        self.assertFalse((folder / "_内部_" / "看板说明.md").is_file())
        self.assertFalse((folder / "board.html").is_file())


class DeliveryTest(unittest.TestCase):
    def test_public_package_is_at_most_three_and_skips_internal(self):
        folder = Path(tempfile.mkdtemp())
        internal = folder / "_内部_"
        internal.mkdir()
        (internal / "剧本.md").write_text("内部剧本不能进交付包", encoding="utf-8")
        locks = _base_locks(delivery="3", material_mode="M1")
        names = publish(folder, locks, "雨夜", "资产提示", "分镜提示", "素材形态：M1\n\n## 段1\n故事板提示词（1 格）\n第 1 格：人在门口\n")
        self.assertLessEqual(len(names), 3)
        self.assertEqual(names, ["project.md", "雨夜-预演故事板.md"])
        self.assertFalse((folder / "board.html").is_file())
        self.assertEqual(list_deliverables(folder), names)
        self.assertTrue(all("_内部_" not in name for name in names))
        text = (folder / "project.md").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("素材形态：M1"))
        self.assertIn("资产提示", text)
        self.assertNotIn("内部剧本不能进交付包", text)

        board = folder / "board.html"
        locks["delivery"] = "2"
        markdown_only = publish(folder, locks, "雨夜", "资产提示", "分镜提示", "")
        self.assertEqual(markdown_only, ["project.md"])
        self.assertFalse(board.is_file())
        self.assertNotIn("_内部_", "".join(list_deliverables(folder)))


class PageTest(unittest.TestCase):
    def test_page_stops_on_gates_and_renders_seam_and_style(self):
        app = (ROOT / "front" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "front" / "styles.css").read_text(encoding="utf-8")
        self.assertIn('["立项锁定", "赛道分流", "剧本", "资产锁定", "分镜", "提示词封装", "投喂机检", "分镜衔接"]', app)
        self.assertNotIn("离线看板", app)
        self.assertIn('kind === "multi"', app)
        self.assertIn('type = "checkbox"', app)
        self.assertIn('kind === "cards"', app)
        self.assertIn("style-select", app)
        self.assertIn("按你的推荐走", app)
        self.assertIn('current.status === "gate"', app)
        self.assertIn('sendText("继续")', app)
        self.assertIn("function chatHome(project)", app)
        self.assertIn("function canvasHome(project)", app)
        self.assertIn('status === "drilling" || status === "gate" || status === "writing"', app)
        self.assertIn('status === "done" && phase === "prompts_ready"', app)
        self.assertIn('status === "rendering" || status === "building"', app)
        self.assertIn('from === "rendering" || from === "building"', app)
        self.assertIn('(progress.paused_from || "") === "writing"', app)
        self.assertIn("surfaceLock", app)
        self.assertIn("if (chatHome(current))", app)
        self.assertIn("seam-option", css)
        self.assertIn("style-card", css)
        self.assertIn("function syncCrew", app)
        composer = app.split("function syncComposer()", 1)[1].split("\nfunction workflowMode", 1)[0]
        self.assertIn("if (current) syncControlButtons(current);", composer)
        send = app.split("async function sendText(", 1)[1].split("\nasync function ", 1)[0]
        self.assertIn("sending = false", send)
        self.assertIn("syncComposer()", send)
        self.assertIn("active_role", app)
        self.assertIn("正在自动写资产…", app)
        self.assertIn("正在自动写分镜…", app)
        self.assertIn("正在自动写提示词封装…", app)
        self.assertIn("正在机检…", app)
        self.assertIn("自动返修第 ", app)
        self.assertIn("继续才进入资产", app)
        self.assertIn("function autoRun", app)
        self.assertIn("stage-strip", css)
        self.assertIn("crew-role", css)
        self.assertIn("crew-breathe", css)


if __name__ == "__main__":
    unittest.main()
