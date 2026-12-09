"""P3-D：立项必须带路线（后端硬约束 + 机器可读错误），老项目的读取兼容不受影响。

钉住六件事：

  1 ``basic``（投影里两条可见包）**不传** ``route_pack`` → ``400``，错误带稳定标记
    ``ROUTE_PACK_REQUIRED``（``error.data.code`` 与 ``error.message`` 前缀同一个串），
    且错误体里**没有任何兜底路线**——可用包列表的唯一出处仍是 ``video.packs.list``。
  2 ``mini``（投影里**恰好一条**）不传 → 成功，落到那条唯一包。自动选定走的是投影计数，
    不是包名白名单：把表里给 basic 的可见包改到只剩一条，basic 也跟着自动选；
    再把那条换成另一包，落的就是另一包（证明没写死默认包）。
  3 传**不可见**的包 → 仍是 400「这条路线现在不能选」；单包端也不例外（不许把越端请求
    悄悄改成本端那条）。
  4 包表读不到 → 503，**绝不**回落成「用默认包建项目」。
  5 ``happywan-45`` 建项目 → 路线真落盘（``locks.route``，读侧即 ``route.pack`` 那一格）
    且 ``clip_limit`` 问得出 45 —— 跨层回归，防「选了 45 发的是 wan3」。
  6 老项目（只有 ``model:"h3"``、没有 route 格）读取路线仍是 wan3-30，且既有流程
    （answer_lock / 锁值回落）**不触发**新的必选校验。
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.db as db
import end.server as server
import locks as route_locks
import pack_resolver
from end.server import ROUTE_REQUIRED_MARK, RpcError


class RouteRequiredTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = self.root / "projects"
        db.DB_PATH = self.root / "route-required.db"
        db._CONN = None
        db.DATA.mkdir()

    def tearDown(self):
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    # ---- 工具 -------------------------------------------------------------

    def _create(self, params):
        """立项（start_drill 落成写库，不起 worker）。RpcError 原样抛给调用方。"""

        def fake_start(project, user_id=None):
            db.write_project(project)

        with patch.object(server, "start_drill", side_effect=fake_start), \
                patch.object(server, "submit_agent_task", return_value=True):
            return server.rpc_create_project(dict({"brief": "雨夜的窄缝收纳车"}, **params))

    def _locks(self, project_id):
        return route_locks.read_locks(db.project_dir(project_id))

    def _visible(self, client):
        return [row["id"] for row in server.route_pack_rows(client)]

    def _patched_index(self, mutate):
        """把真实包表按 ``mutate(index)`` 改一份再喂给解析层（只动数据，不动判据）。"""
        index = {pid: dict(pack or {}) for pid, pack in pack_resolver.pack_index().items()}
        mutate(index)
        return patch.object(pack_resolver, "pack_index", return_value=index)

    # ---- 1 必选：稳定标记 --------------------------------------------------

    def test_basic_without_route_is_rejected_with_a_stable_mark(self):
        self.assertGreaterEqual(len(self._visible("basic")), 2, "这条前提要求本端确实有多条可选路线")
        with self.assertRaises(RpcError) as caught:
            self._create({"client": "basic"})
        error = caught.exception
        self.assertEqual(400, error.code)
        # 结构化标记（RPC 体里的 error.data.code）
        self.assertEqual(ROUTE_REQUIRED_MARK, (error.data or {}).get("code"))
        self.assertEqual("route_pack", (error.data or {}).get("field"))
        self.assertEqual("basic", (error.data or {}).get("client"))
        # 文案前缀 = 同一个串（只读 message 的客户端也认得）
        self.assertTrue(error.message.startswith(ROUTE_REQUIRED_MARK), error.message)
        # 没有建出项目来
        self.assertEqual([], [row for row in db.list_project_summaries()])

    def test_error_body_carries_no_fallback_route(self):
        with self.assertRaises(RpcError) as caught:
            self._create({"client": "basic"})
        error = caught.exception
        # 错误体只许带标记与端名：包 id / 默认包 / 锁值一个都不出现（第二个真源就是这里的祸根）
        blob = json.dumps({"message": error.message, "data": error.data}, ensure_ascii=False)
        for pack_id in set(self._visible("basic")) | set(self._visible("pro")) | {"minih3-15"}:
            self.assertNotIn(pack_id, blob, "错误体里出现了兜底路线 %r" % pack_id)
        for lock_value in ("h3", "2.5", "2.0", "wan3"):
            self.assertNotIn(lock_value, blob, "错误体里出现了兜底锁值 %r" % lock_value)

    def test_marker_reaches_the_wire_body(self):
        """``_rpc_body`` 真把 data 带出去（前端按字段判，而不是继续猜中文文案）。"""
        with self.assertRaises(RpcError) as caught:
            self._create({"client": "pro"})
        body = server._rpc_body(1, error=caught.exception)
        self.assertEqual(400, body["error"]["code"])
        self.assertEqual(ROUTE_REQUIRED_MARK, body["error"]["data"]["code"])
        self.assertTrue(body["error"]["message"].startswith(ROUTE_REQUIRED_MARK))

    def test_missing_client_still_uses_basic_scope(self):
        """不声明 client = 按 basic 口径（两条可见包）→ 同样必选，不给漏传开后门。"""
        with self.assertRaises(RpcError) as caught:
            self._create({})
        self.assertEqual(400, caught.exception.code)
        self.assertEqual(ROUTE_REQUIRED_MARK, (caught.exception.data or {}).get("code"))
        self.assertEqual(server.PACK_LIST_DEFAULT_CLIENT, (caught.exception.data or {}).get("client"))

    # ---- 2 单包端自动选（从投影推导） --------------------------------------

    def test_mini_without_route_takes_its_only_pack(self):
        visible = self._visible("mini")
        self.assertEqual(1, len(visible), "前提：mini 现在只有一条可见路线（改表就得重看这条）")
        view = self._create({"client": "mini"})
        self.assertEqual(visible[0], view["progress"]["route_pack"])
        self.assertEqual(visible[0], self._locks(view["id"]).get("route"))

    def test_single_pack_rule_follows_the_projection_not_a_pack_name(self):
        """把 basic 的可见包改成只剩 happywan-45：自动选的必须是它，不是默认包。"""

        def mutate(index):
            for pid, pack in index.items():
                if pid != "happywan-45":
                    pack["clients"] = [c for c in (pack.get("clients") or []) if c != "basic"]

        with self._patched_index(mutate):
            self.assertEqual(["happywan-45"], self._visible("basic"))
            view = self._create({"client": "basic"})
        self.assertEqual("happywan-45", view["progress"]["route_pack"])

    def test_second_visible_pack_flips_that_client_back_to_required(self):
        """同一条推导反过来也成立：给 mini 加第二条可见包，它立刻变成必选（无需改代码）。"""

        def mutate(index):
            index.setdefault("happywan-45", {})["clients"] = ["mini"]
            index["happywan-45"]["status"] = "active"

        with self._patched_index(mutate):
            self.assertEqual(2, len(self._visible("mini")))
            with self.assertRaises(RpcError) as caught:
                self._create({"client": "mini"})
        self.assertEqual(400, caught.exception.code)
        self.assertEqual(ROUTE_REQUIRED_MARK, (caught.exception.data or {}).get("code"))

    def test_client_with_no_visible_pack_fails_loud_not_required(self):
        """一条可见包都没有 = 数据问题（报"先选路线"是把人引进死路），不是必选 400。"""

        def mutate(index):
            for pack in index.values():
                pack["status"] = "new"

        with self._patched_index(mutate):
            self.assertEqual([], self._visible("basic"))
            with self.assertRaises(RpcError) as caught:
                self._create({"client": "basic"})
        self.assertEqual(503, caught.exception.code)
        self.assertIn("没有可选路线", caught.exception.message)

    # ---- 3 显式传包：可见性判据不变 ---------------------------------------

    def test_invisible_pack_is_still_rejected(self):
        for pack_id, client in (("minih3-15", "pro"), ("seedance-prompts", "basic"), ("happywan-45", "mini")):
            with self.assertRaises(RpcError) as caught:
                self._create({"route_pack": pack_id, "client": client})
            self.assertEqual(400, caught.exception.code, pack_id)
            self.assertIn("这条路线现在不能选", caught.exception.message)
            self.assertNotEqual(ROUTE_REQUIRED_MARK, (caught.exception.data or {}).get("code"))

    def test_single_pack_client_does_not_swallow_a_foreign_pack(self):
        """mini 只有一条可见包，也不能把越端的 happywan-45 悄悄换成那条。"""
        with self.assertRaises(RpcError) as caught:
            self._create({"client": "mini", "route_pack": "happywan-45"})
        self.assertEqual(400, caught.exception.code)
        self.assertIn("这条路线现在不能选", caught.exception.message)

    def test_selected_visible_pack_still_wins_over_auto_select(self):
        view = self._create({"client": "mini", "route_pack": self._visible("mini")[0]})
        self.assertEqual(self._visible("mini")[0], view["progress"]["route_pack"])

    # ---- 4 包表读不到：不建项目 -------------------------------------------

    def test_unreadable_pack_table_is_503_not_a_default_project(self):
        boom = pack_resolver.PackError("config/route_packs.json 读不到")
        for client in ("basic", "mini"):        # 单包端也一样：读不到表就不许建
            with patch.object(pack_resolver, "pack_index", side_effect=boom):
                with self.assertRaises(RpcError) as caught:
                    self._create({"client": client})
            self.assertEqual(503, caught.exception.code, client)
            self.assertIn("路线表读不到", caught.exception.message)
            self.assertFalse(caught.exception.data, "错误里不许夹一份兜底列表")
        self.assertEqual([], [row for row in db.list_project_summaries()])

    def test_unreadable_pack_table_also_blocks_an_explicit_pack(self):
        boom = pack_resolver.PackError("包坏了")
        with patch.object(pack_resolver, "resolve_pack", side_effect=boom):
            with self.assertRaises(RpcError) as caught:
                self._create({"client": "basic", "route_pack": "wan3-30"})
        self.assertEqual(503, caught.exception.code)

    # ---- 5 happywan-45 跨层：路线真落盘、数按包算 -------------------------

    def test_happywan_lands_on_disk_and_clip_limit_reads_forty_five(self):
        self.assertIn("happywan-45", self._visible("basic"))
        view = self._create({"client": "basic", "route_pack": "happywan-45"})
        self.assertEqual("happywan-45", view["progress"]["route_pack"])
        stored = self._locks(view["id"])
        # 路线身份真进了锁机（locks.route → 读侧 route.pack 那一格，_route_identity 同口径）
        self.assertEqual("happywan-45", route_locks.route_pack_id(locks=stored))
        self.assertEqual(45, route_locks.clip_limit(locks=stored), "选了 45 的路线却按默认格发片")
        self.assertEqual(45, route_locks.route_unit_max(stored, 60))
        self.assertEqual("happywan-45", pack_resolver.pack_for_locks(stored))
        # 没有 alias_of 就不许造假锁值：model 那格保持空，由 prepare_locks 落默认
        self.assertIn(stored.get("model"), ("", None))
        # 重进项目（重新读盘）仍是这条路线 —— 老 bug 是「落一次盘就被洗掉」
        again = self._locks(view["id"])
        self.assertEqual("happywan-45", server.project_route_pack_id(db.read_project(view["id"]), again))

    # ---- 6 老项目：读侧兼容，写侧必选互不越界 -----------------------------

    def _legacy_project(self, project_id, locks):
        folder = db.project_dir(project_id)
        folder.mkdir(parents=True, exist_ok=True)
        route_locks.write_locks(folder, locks)
        project = {"id": project_id, "brief": "老的一条", "messages": [], "events": [], "tasks": [],
                   "status": "drilling",
                   "progress": {"phase": "lock_wait", "lock_machine": True, "route_pack": ""}}
        db.write_project(project)
        return db.read_project(project_id)

    def test_legacy_h3_project_still_reads_the_default_pack(self):
        project = self._legacy_project("legacy-h3", {"model": "h3", "track": "1", "source": "1"})
        stored = self._locks("legacy-h3")
        self.assertNotIn("route", stored, "前提：历史 locks.json 没有 route 格")
        self.assertEqual("", server.project_route_pack_id(project, stored))
        # 读侧按默认包解释（现网 = wan3-30 / 30 秒），一格没动
        self.assertEqual("wan3-30", pack_resolver.pack_for_locks(stored))
        self.assertEqual(30, route_locks.clip_limit(locks=stored))
        self.assertEqual(server.route_pack_default_id("basic"), pack_resolver.pack_for_locks(stored))
        self.assertEqual(server.default_model_lock_value(), "h3")

    def test_legacy_project_flows_never_hit_the_new_required_error(self):
        """读取兼容 ≠ 写入放行：answer_lock 这类既有流程照跑，不被新必选校验拦。"""
        project = self._legacy_project("legacy-flow", {"model": "h3", "track": "1", "source": "1"})
        question = {"id": "model", "kind": "single", "reply": "三选一。",
                    "options": ["Seedance 2.5", "Seedance 2.0", "MiniMax H3"]}
        project["progress"]["question"] = question
        db.write_project(project)
        with patch.object(server, "start_drill", lambda p, **kw: db.write_project(p)):
            view = server.answer_lock(db.read_project("legacy-flow"), "MiniMax H3")
        self.assertEqual("h3", self._locks("legacy-flow").get("model"))
        self.assertEqual("", (view.get("progress") or {}).get("route_pack") or "",
                         "老项目没选过路线，读取兼容不许反写成 route_pack")

    def test_progress_route_pack_history_value_is_still_readable(self):
        """``progress.route_pack`` 这一格的历史值继续算身份（优先级低于 locks.route，高于空）。"""
        project = self._legacy_project("legacy-progress", {"model": "h3"})
        project["progress"]["route_pack"] = "seedance-prompts"
        db.write_project(project)
        saved = db.read_project("legacy-progress")
        self.assertEqual("seedance-prompts", server.project_route_pack_id(saved, self._locks("legacy-progress")))
        self.assertEqual(server.route_lock_value("seedance-prompts"), server._project_route_lock_value(saved))

    def test_write_side_validator_does_not_inherit_the_read_compat(self):
        """``route_pack_for_write`` 仍是「拿定一条才准写」：空串不许被默认包兜住。"""
        with self.assertRaises(RpcError) as caught:
            server.route_pack_for_write("", "basic")
        self.assertEqual(400, caught.exception.code)
        self.assertIn("这条路线现在不能选", caught.exception.message)
        with self.assertRaises(RpcError) as create:
            server.route_pack_for_create("", "basic")
        self.assertEqual(ROUTE_REQUIRED_MARK, (create.exception.data or {}).get("code"))


if __name__ == "__main__":
    unittest.main()
