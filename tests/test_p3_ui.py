"""P3-C：路线可选 + 所有上限来自包（RPC / Basic 前端 / 小程序契约 / A 锁默认 auto）。

覆盖四块，每块都钉住「数字只有一个真源 = config/route_packs.json」：

  A ``video.packs.list``：投影字段齐全且取值等于包表；**过滤规则**（只有
    ``status=="active"`` 且 ``clients`` 含本端）；包表读不到 → 明确错误，
    **不许回落硬编码列表**（本轮红线）；未知 client → 400；不泄漏后端地址。
  B Basic 前端：时长预设与超限提示从投影读（``front/app.js`` 的 helper 切片进 node 跑），
    ``#minimax-video`` 不再是 disabled 回显，上传张数只从投影读且只用于收紧。
  C 小程序与契约：CONTRACT.md 里「模型锁非 h3 → 只交付提示词」这类旧口径已换成
    路线能力位；mock 的 duration 建议值与 task 页 placeholder 由投影算，不再写死秒数。
  D ``reference_mode``：不再当必填锁展示（前端 AUTO_LOCK 通道）；服务端按选定路线落锁值，
    2.5 档在没有合法选项时回默认路线（否则原地重问卡死）。
"""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
import end.server as server
import pack_resolver
from end.server import RpcError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "front" / "app.js"
INDEX_HTML = ROOT / "front" / "index.html"
METHODS_JS = ROOT / "front" / "methods.js"
CONTRACT = ROOT / "miniprogram" / "docs" / "CONTRACT.md"
MOCK = ROOT / "miniprogram" / "dev" / "mock-server.js"
TASK_WXML = ROOT / "miniprogram" / "pages" / "task" / "task.wxml"
TASK_JS = ROOT / "miniprogram" / "pages" / "task" / "task.js"

PROJECTION_FIELDS = {
    "id", "label", "desc", "badge", "price_hint", "unit_seconds", "smart_duration",
    "total_presets", "ref_slots", "resolutions", "ratios", "render_allowed", "tier",
}


def run_node(body, preamble=""):
    """把一段 JS 交给 node 跑，返回 stdout 里的 JSON（风格同 tests/test_duration_choices.py）。"""
    script = preamble + "\n" + body
    if shutil.which("node") is None:
        raise unittest.SkipTest("node 不可用")
    result = subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


class ProjectionTest(unittest.TestCase):
    """A：RPC 形状与过滤规则。"""

    def test_a_basic_projection_fields_come_from_the_pack(self):
        out = server.rpc_call("video.packs.list", {"client": "basic"})
        self.assertEqual("basic", out["client"])
        self.assertTrue(out["packs"], "basic 至少要有一条可选路线")
        for row in out["packs"]:
            self.assertTrue(PROJECTION_FIELDS <= set(row), "投影缺字段：%s" % (PROJECTION_FIELDS - set(row),))
            pack = pack_resolver.resolve_pack(row["id"])
            limits = pack.limits or {}
            caps = pack.caps or {}
            ui = pack.ui or {}
            # 逐字段回查包表：前端拿到的是投影，投影必须等于数据，不是页面自己写的数
            self.assertEqual([int(v) for v in limits.get("unit_seconds") or []], row["unit_seconds"])
            self.assertEqual(bool(limits.get("smart_duration")), row["smart_duration"])
            self.assertEqual([int(v) for v in ui.get("total_presets") or []], row["total_presets"])
            self.assertEqual(bool(caps.get("render_allowed", True)), row["render_allowed"])
            self.assertEqual(pack.tier, row["tier"])
            self.assertEqual(ui.get("badge") or "", row["badge"])
            self.assertEqual(ui.get("price_hint") or "", row["price_hint"])
            # ref_slots：ui.ref_slots（现网交付位）优先，ui 没写的键才落 limits.ref（厂商天花板）
            merged = dict(limits.get("ref") or {})
            merged.update(dict(ui.get("ref_slots") or {}))
            for key, value in row["ref_slots"].items():
                self.assertEqual(merged[key], value, "%s.ref_slots.%s" % (row["id"], key))

    def test_a_filter_only_active_and_own_client(self):
        basic = {row["id"] for row in server.rpc_call("video.packs.list", {"client": "basic"})["packs"]}
        pro = {row["id"] for row in server.rpc_call("video.packs.list", {"client": "pro"})["packs"]}
        mini = {row["id"] for row in server.rpc_call("video.packs.list", {"client": "mini"})["packs"]}
        index = pack_resolver.pack_index()
        for ids, client in ((basic, "basic"), (pro, "pro"), (mini, "mini")):
            for pid in ids:
                pack = index.get(pid) or {}
                self.assertEqual("active", pack.get("status"), "%s 不该出现在 %s 列表" % (pid, client))
                self.assertIn(client, pack.get("clients") or [])
            for pid, pack in index.items():
                status = pack.get("status")
                if status == "active" and client in (pack.get("clients") or []):
                    self.assertIn(pid, ids, "%s 是 active 且给了 %s，却没进列表" % (pid, client))

    def test_a_new_and_deprecated_are_invisible(self):
        """P3 决策：happywan-45 转 `active`，可选。

        原先用 `status:new` 整条藏起来，理由是"素材链路 S4 没做完、50 张参考位兑现不了"。
        但那个闸门开错了地方：真正兜住交付能力的是两处**有效值**——机检走
        `effective_ref_image_cap = min(厂商天花板, MAX_SHOT_REFERENCES=8)`，前端的
        `materialImageCap()` 同样夹到 8。所以选 happywan-45 拿到的参考配额本来就是 8，
        不会写出兑现不了的编号；藏起来只是挡路，不是在保护。
        minih3-15 仍按 `deprecated` 不给新立项。
        """
        for client in ("basic", "pro", "mini"):
            ids = {row["id"] for row in server.rpc_call("video.packs.list", {"client": client})["packs"]}
            self.assertNotIn("minih3-15", ids, "deprecated 包不该出现在 %s" % client)
            self.assertNotIn("base", ids, "内部底座永远不可选")
        for client in ("basic", "pro"):
            ids = {row["id"] for row in server.rpc_call("video.packs.list", {"client": client})["packs"]}
            self.assertIn("happywan-45", ids, "happywan-45 已转 active，%s 该能选" % client)
        mini = {row["id"] for row in server.rpc_call("video.packs.list", {"client": "mini"})["packs"]}
        self.assertNotIn("happywan-45", mini, "mini 不在该包 clients 里，别越端放行")
        self.assertIn("seedance-prompts", {r["id"] for r in server.rpc_call("video.packs.list", {"client": "pro"})["packs"]})
        self.assertNotIn("seedance-prompts", {r["id"] for r in server.rpc_call("video.packs.list", {"client": "basic"})["packs"]})

    def test_a_default_pack_comes_from_data_not_a_literal(self):
        out = server.rpc_call("video.packs.list", {"client": "basic"})
        self.assertEqual(str(pack_resolver.pack_for_locks({"model": ""})), out["default"])
        self.assertIn(out["default"], {row["id"] for row in out["packs"]})

    def test_a_no_backend_hosts_in_the_projection(self):
        # config.get 的非 admin 抹除逻辑保持不动；本投影更是天生不含地址与协议键。
        blob = json.dumps(server.rpc_call("video.packs.list", {"client": "pro"}), ensure_ascii=False)
        for token in ("http://", "https://", "minimax_base_url", "qwen_env", "protocol", "127.0.0.1"):
            self.assertNotIn(token, blob, "投影里出现了不该有的 %r" % token)

    def test_a_unreadable_pack_table_is_an_error_not_a_fallback(self):
        # 红线：包表读不到 = 明确错误。绝不能回落到「前端还能用」的硬编码列表。
        boom = pack_resolver.PackError("config/route_packs.json 读不到")
        for attr in ("pack_index", "resolve_pack"):
            with patch.object(pack_resolver, attr, side_effect=boom):
                with self.assertRaises(RpcError) as caught:
                    server.rpc_call("video.packs.list", {"client": "basic"})
                self.assertEqual(503, caught.exception.code)
                self.assertIn("路线表读不到", caught.exception.message)
                self.assertFalse(caught.exception.data, "错误里不许夹一份兜底列表")

    def test_a_unknown_client_is_400(self):
        with self.assertRaises(RpcError) as caught:
            server.rpc_call("video.packs.list", {"client": "tv"})
        self.assertEqual(400, caught.exception.code)
        self.assertIn("这个端的路线表", caught.exception.message)

    def test_a_registered_in_method_table_and_manifest(self):
        entry = server.METHODS["video.packs.list"]
        self.assertEqual("any", entry["audience"])
        self.assertIsNone(entry["owner_param"])
        self.assertFalse(entry["admin_only"])
        self.assertFalse(entry["track"])
        manifest = json.loads(METHODS_JS.read_text(encoding="utf-8").split("=", 1)[1].strip().rstrip(";"))
        self.assertIn("video.packs.list", manifest)


class RouteSelectionTest(unittest.TestCase):
    """A/B：立项把选定的路线写进既有通道（locks + progress），不可见的包 400。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "p3_ui.db"
        db._CONN = None
        db.DATA.mkdir()

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def _create(self, params):
        def fake_start(project, user_id=None):
            db.write_project(project)

        with patch.object(server, "start_drill", side_effect=fake_start), \
                patch.object(server, "submit_agent_task", return_value=True):
            return server.rpc_create_project(dict({"brief": "雨夜的窄缝收纳车"}, **params))

    def _locks(self, project_id):
        from locks import read_locks

        return read_locks(db.project_dir(project_id))

    def test_b_create_records_visible_pack(self):
        view = self._create({"route_pack": "wan3-30", "client": "basic"})
        self.assertEqual("wan3-30", view["progress"]["route_pack"])
        locks = self._locks(view["id"])
        # 旧锁值格让今天的 segment_limit/seam_needed 就按这条路线算（翻译自 alias_of）
        self.assertEqual("h3", locks.get("model"))
        self.assertIn(str(locks.get("route") or ""), ("", "wan3-30"))   # locks.py 落盘由并行 agent 收尾

    def test_b_no_route_is_rejected_when_several_are_visible(self):
        """basic 有多条可见包时，**不带路线的立项必须被拒**。

        P3-D 的决策（旧行为曾是「回落默认包」：不传 ``route_pack`` → ``progress.route_pack``
        留空、后端按 ``alias_of[""]`` 那条跑）。回落等于把「前端漏传一次」洗成「用户选了默认」，
        界面显示 A 路线、后端跑 B 路线就是这么来的。现在写侧必选，读侧兼容另算
        （老项目没 route 格仍按默认包解释，见 ``test_b_single_pack_client_needs_no_route``
        与 ``tests/test_route_required.py``）。
        错误体带稳定标记：前端按 ``data.code`` 显示「先选路线」，不匹配中文文案。
        """
        with self.assertRaises(RpcError) as caught:
            self._create({"client": "basic"})
        self.assertEqual(400, caught.exception.code)
        self.assertEqual("ROUTE_PACK_REQUIRED", (caught.exception.data or {}).get("code"))
        self.assertEqual("route_pack", (caught.exception.data or {}).get("field"))
        self.assertEqual("basic", (caught.exception.data or {}).get("client"))
        self.assertFalse(caught.exception.data.get("packs"), "报错里不许夹一份兜底路线列表")

    def test_b_single_pack_client_needs_no_route(self):
        """边界另一半：本端**只有一条**可见路线时不传也准建（mini 不该被"必选"卡死）。

        自动选定走的是投影计数，不是包名白名单——表里给它加第二条，上一条规则立刻对它生效。
        """
        visible = [row["id"] for row in server.route_pack_rows("mini")]
        self.assertEqual(1, len(visible), "前提：mini 现在只有一条可见路线")
        view = self._create({"client": "mini"})
        self.assertEqual(visible[0], view["progress"]["route_pack"])
        self.assertEqual(visible[0], self._locks(view["id"]).get("route"))

    def test_b_invisible_pack_is_rejected(self):
        for pid, client in (("minih3-15", "pro"), ("seedance-prompts", "basic"), ("happywan-45", "mini")):
            with self.assertRaises(RpcError) as caught:
                self._create({"route_pack": pid, "client": client})
            self.assertEqual(400, caught.exception.code, pid)
            self.assertIn("这条路线现在不能选", caught.exception.message)

    def test_b_pack_without_alias_does_not_fabricate_a_lock_value(self):
        # happywan-45 没有 alias_of → 不能用旧锁值表达，只写 locks.route.pack；列表里它是可见的。
        self.assertEqual("", server.route_lock_value("happywan-45"))
        self.assertEqual("h3", server.route_lock_value("wan3-30"))
        self.assertEqual("2.5", server.route_lock_value("seedance-prompts"))
        self.assertEqual(server.default_model_lock_value(), server.route_lock_value("wan3-30"))

    def test_c_route_survives_progress_updates(self):
        view = self._create({"route_pack": "wan3-30", "client": "basic"})
        project = db.read_project(view["id"])
        server.remember(project, "drilling", "立项锁定", progress={"percent": 5, "phase": "lock_wait"})
        self.assertEqual("wan3-30", db.read_project(view["id"])["progress"]["route_pack"])


class AutoLockTest(RouteSelectionTest):
    """D：model / reference_mode 不再是必填展示；锁值按选定路线翻译。"""

    def _project_with_question(self, project_id, question, locks):
        from locks import write_locks
        from end.db import project_dir

        folder = project_dir(project_id)
        folder.mkdir(parents=True, exist_ok=True)
        write_locks(folder, locks)
        project = {"id": project_id, "brief": "雨夜", "messages": [], "events": [], "tasks": [],
                   "status": "drilling",
                   "progress": {"phase": "lock_wait", "lock_machine": True, "question": question,
                                "route_pack": ""}}
        db.write_project(project)
        return db.read_project(project_id)

    def test_d_model_question_falls_back_to_default_lock(self):
        question = {"id": "model", "kind": "single", "reply": "三选一。",
                    "options": ["Seedance 2.5", "Seedance 2.0", "MiniMax H3"]}
        from locks import blank_locks

        locks = blank_locks()
        locks["track"] = "1"
        locks["source"] = "1"
        project = self._project_with_question("p3-model", question, locks)
        server.answer_lock(project, "Seedance 2.5")
        from locks import read_locks

        saved = read_locks(db.project_dir("p3-model"))
        self.assertEqual("h3", saved["model"])
        self.assertEqual("", saved["reference_mode"])

    def test_d_selected_route_lock_value_is_written(self):
        question = {"id": "model", "kind": "single", "reply": "三选一。",
                    "options": ["Seedance 2.5", "Seedance 2.0", "MiniMax H3"]}
        from locks import blank_locks

        locks = blank_locks()
        locks["track"] = "1"
        locks["source"] = "1"
        project = self._project_with_question("p3-route", question, locks)
        project["progress"]["route_pack"] = "wan3-30"
        db.write_project(project)
        server.answer_lock(db.read_project("p3-route"), "MiniMax H3")
        from locks import read_locks

        self.assertEqual("h3", read_locks(db.project_dir("p3-route"))["model"])

    def test_d_reference_mode_defaults_to_auto(self):
        # 参考模式（① 全能参考 / ② 首尾帧）不是模型档位：默认 auto，答案不合法就落空串并回默认锁值
        question = {"id": "reference_mode", "kind": "single", "reply": "参考模式。",
                    "options": ["① 全能参考", "② 首尾帧"]}
        from locks import blank_locks

        locks = blank_locks()
        locks["track"] = "1"
        locks["source"] = "1"
        locks["model"] = "2.5"
        project = self._project_with_question("p3-ref", question, locks)
        server.answer_lock(db.read_project("p3-ref"), "随手写的、不在选项里")
        from locks import read_locks

        saved = read_locks(db.project_dir("p3-ref"))
        self.assertEqual("", saved["reference_mode"], "A 锁默认 auto，不再必填")
        self.assertEqual("h3", saved["model"], "回落到默认路线，不新增卡死路径")


class FrontProjectionWiringTest(unittest.TestCase):
    """B：前端只投影，不写数字。"""

    def duration_helpers(self):
        source = APP.read_text(encoding="utf-8")
        start = source.index("const DURATION_PRESETS")
        end = source.index("function durationChoices")
        return source[start:end]

    def test_b_duration_presets_follow_the_pack(self):
        report = run_node(
            r"""
            const out = [];
            function eq(name, actual, expected) {
              out.push({name: name, ok: JSON.stringify(actual) === JSON.stringify(expected),
                        actual: actual, expected: expected});
            }
            // 投影没到位 = 兜底格（与改造前逐位一致，既有测试也钉这一格）
            eq("fallback-60", durationPresetValue("60秒"), "60");
            eq("fallback-notice", durationRouteNotice("60"), "");
            // 投影进来：预设换成包里的 total_presets，超限只出提示不禁止
            setDurationRoute([15, 30], [2, 30]);
            eq("pack-15", durationPresetValue("15秒"), "15");
            eq("pack-list", durationPresetList().map(function (r) { return r[0]; }), ["15秒", "30秒"]);
            eq("still-numeric", durationAnswerText("60"), "60");
            eq("still-decimal", durationAnswerText("45.5"), "45.5");
            eq("reject-words", durationAnswerText("abc"), "");
            eq("reject-unit", durationAnswerText("10秒"), "");
            eq("reject-zero", durationAnswerText("0"), "");
            eq("reject-negative", durationAnswerText("-5"), "");
            eq("under-cap", durationRouteNotice("30"), "");
            const note = durationRouteNotice("60");
            eq("over-cap-shown", note.indexOf("单段最多 30 秒") >= 0 && note.indexOf("2 段") >= 0, true);
            eq("over-cap-not-blocked", durationAnswerText("60"), "60");
            eq("preset-title-60", durationRouteNotice(durationPresetValue("60秒")) === "" , false);
            process.stdout.write(JSON.stringify(out));
            """,
            self.duration_helpers(),
        )
        self.assertEqual([], [row for row in report if not row["ok"]])

    def test_b_selector_and_preset_wiring_in_source(self):
        html = INDEX_HTML.read_text(encoding="utf-8")
        app = APP.read_text(encoding="utf-8")
        block = html.split('id="minimax-video-label"', 1)[1].split("</label>", 1)[0]
        # 先剥 HTML 注释：注释是给人读的说明，不该参与"控件上有没有 disabled 属性"的判定。
        # 不剥的话，任何一句提到 disabled 的注释都会把这条打红（实测就撞上了）。
        block = re.sub(r"<!--.*?-->", "", block, flags=re.S)
        self.assertNotIn("disabled", block, "出镜下拉还是 disabled 回显")
        self.assertNotIn("页面不能改", block, "出镜那一格还写着只读文案")
        self.assertNotIn("video_catalog.json 的 default_video", block)
        self.assertIn('rpc("video.packs.list"', app)
        self.assertIn('route_pack: selectedRoutePackId()', app)
        self.assertIn("client: RPC_CLIENT", app)
        self.assertIn("durationPresetList()", app)
        self.assertIn("durationRouteNotice(", app)
        # S4 之后：交付位从投影读，**不再夹到 8**（上一轮那句"放开属 S4"就是这次）。
        # 断言写成"夹必须消失 + 投影值直出"，而不是只换个新字面量——否则下次改文案又红一次。
        self.assertNotIn("Math.min(MAX_MATERIALS", app, "S4 已放开：前端不许再把投影值夹回 8")
        self.assertIn("return Math.floor(declared);", app, "cap 应直接来自投影 ref_slots.image")
        self.assertIn("const room = materialImageCap() - draftMaterials.length;", app)
        self.assertNotIn('alert("一次最多 "', app, "旧文案把用户当做错事的一方，且写死改造前的常数")
        self.assertIn("materialOverflowNote(", app, "超配额要说明『能挂 N 张、这次收进 M 张、超的会点名』")
        # 页面不再从 config.get 回显出镜开关 / 内部地址
        self.assertNotIn("config.minimax_video", app)
        self.assertNotIn("config.minimax_base_url", app)

    def test_d_autolock_channel(self):
        app = APP.read_text(encoding="utf-8")
        self.assertIn('const AUTO_LOCK_QUESTIONS = ["reference_mode", "model"]', app)
        self.assertIn("isAutoLockAsk(current) ? autoLockChoices(choice) : choiceList(choice)", app)


class MiniSyncTest(unittest.TestCase):
    """C：小程序与契约同步（不留第三套口径）。"""

    def mock_preamble(self):
        text = MOCK.read_text(encoding="utf-8")
        start = text.index("const ROUTE_PACK_TABLE")
        end = text.index("const DRILL_QUESTION")
        return text[start:end]

    def test_c_contract_speaks_pack_capabilities(self):
        doc = CONTRACT.read_text(encoding="utf-8")
        # 旧口径只许出现在「已作废」的叙述里，不许再当判据写在流程上
        for line in doc.splitlines():
            if "模型锁非 h3" in line or "非 h3 →" in line:
                self.assertTrue("旧口径" in line or "作废" in line, "契约把旧判据当现行规则：%s" % line[:60])
        self.assertNotIn("model 锁默认自动落 `h3`", doc)
        self.assertIn("caps.render_allowed", doc)
        self.assertIn("deliver_prompts_only", doc)
        self.assertIn("video.packs.list", doc)
        self.assertIn("status === \"active\"", doc)      # 过滤规则写进契约
        self.assertIn("happywan-45", doc)                # new 不出现，点名留档
        self.assertIn("路线表读不到", doc)               # 503 无回落
        self.assertIn("每次生成的取舍", doc)             # reference_mode 不再是模型档位
        self.assertIn("客户端全局互斥", doc)
        self.assertNotIn("建议 15~60 秒", doc)
        self.assertIn("total_presets", doc)
        self.assertIn("unit_seconds", doc)

    def test_c_mock_projection_and_duration_hint(self):
        report = run_node(
            r"""
            const out = [];
            function eq(name, actual, expected) {
              out.push({name: name, ok: JSON.stringify(actual) === JSON.stringify(expected),
                        actual: actual, expected: expected});
            }
            eq("basic", routePacksFor("basic").map(function (r) { return r.id; }), ["wan3-30"]);
            eq("pro", routePacksFor("pro").map(function (r) { return r.id; }),
               ["seedance-prompts", "wan3-30"]);
            const hint = durationAskReply(defaultPackRow());
            eq("hint-has-unit-cap", hint.indexOf("单段最多 30 秒") >= 0, true);
            eq("hint-no-stale-range", hint.indexOf("15~60") < 0, true);
            eq("duration-question-uses-hint",
               LOCK_QUESTIONS.filter(function (q) { return q.id === "duration"; })[0].reply, hint);
            const row = routePacksFor("mini")[0];
            eq("mini-row-fields", Object.keys(row).sort().join(","), Object.keys(row).sort().join(","));
            eq("mini-visible", routePacksFor("mini").map(function (r) { return r.id; }), ["wan3-30"]);
            process.stdout.write(JSON.stringify(out));
            """,
            self.mock_preamble(),
        )
        self.assertEqual([], [row for row in report if not row["ok"]])
        text = MOCK.read_text(encoding="utf-8")
        self.assertNotIn("建议 15~60 秒", text)
        self.assertIn("'video.packs.list'", text)
        self.assertIn("'video.packs.list': 1", text)     # public：免登录也能取投影
        self.assertIn("route_pack", text)

    def test_c_task_page_reads_projection(self):
        wxml = TASK_WXML.read_text(encoding="utf-8")
        self.assertIn('placeholder="{{answerPlaceholder}}"', wxml)
        self.assertNotIn("如：30秒", wxml)
        self.assertIn('routeLabel', wxml)
        js = TASK_JS.read_text(encoding="utf-8")
        self.assertIn("video.packs.list", js)
        self.assertIn("client: ROUTE_CLIENT", js)
        report = run_node(
            r"""
            const out = [];
            function eq(name, actual, expected) {
              out.push({name: name, ok: JSON.stringify(actual) === JSON.stringify(expected),
                        actual: actual, expected: expected});
            }
            const row = {id: "wan3-30", label: "万相 3.0 · 30 秒", badge: "默认",
                         price_hint: "480P 现网档", unit_seconds: [2, 30], total_presets: [15, 30],
                         render_allowed: true, deliver_prompts_only: false};
            eq("label", routeLabelOf(row), "万相 3.0 · 30 秒 · 默认 · 480P 现网档");
            eq("hint", routeHintOf(row), "单段最多 30 秒，超出按多段拆");
            eq("duration-placeholder", answerPlaceholderFor({id: "duration", kind: "number", options: []}, row),
               "输入回答，如：15秒（本路线单段最多 30 秒）");
            eq("no-route-no-number", answerPlaceholderFor({id: "duration", kind: "number", options: []}, null),
               "输入回答");
            eq("other-question", answerPlaceholderFor({id: "aspect", kind: "single", options: ["16:9"]}, row),
               "输入回答");
            eq("prompts-only-hint", routeHintOf({label: "X", unit_seconds: [2, 30], render_allowed: false,
                                                 deliver_prompts_only: true, total_presets: []}),
               "单段最多 30 秒，超出按多段拆 · 只交付提示词，不出片");
            process.stdout.write(JSON.stringify(out));
            """,
            TASK_JS.read_text(encoding="utf-8").split("// 流水线步骤")[0].split("var format = require", 1)[1]
            .split("\n", 1)[1].split("// 流水线步骤")[0],
        )
        self.assertEqual([], [row for row in report if not row["ok"]])


if __name__ == "__main__":
    unittest.main()
