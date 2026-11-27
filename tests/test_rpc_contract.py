"""AR-05 RPC contract tests: front-end ⊆ registry, owner metadata, manifest
consistency, and sampled dispatch/gate behavior.

Offline by design (tests/offline_guard.py): no PG, no model calls. The auth
gates are exercised by patching the session helpers, mirroring the HTTP-level
contract in tests/test_auth_rpc.py (which needs PG). conftest keeps
AIVIDEO_PG_DSN / AIVIDEO_REQUIRE_AUTH off for every test.
"""

import contextlib
import importlib.util
import json
import re
import unittest
from pathlib import Path
from unittest.mock import call, patch

import end.render_loop as rl
import end.server as server

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "front"
PID = "a1b2c3d4e5f6"

# Explicit exceptions per current behavior: create mints a fresh id and list
# is the caller's own menu, so neither carries an id-based ownership gate.
# delete IS owner-gated; only AL-4 tracking excludes it (it is the drainer).
OWNERLESS_PROJECT_METHODS = {"projects.create", "projects.list"}
UNTRACKED_PROJECT_METHODS = {"projects.create", "projects.delete"}
MANIFEST_FIELDS = ("audience", "owner_param", "admin_only", "track")


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def front_method_names():
    """Every RPC method name the front end can send, from front/*.js.

    Covers three call shapes:
      * direct literals: rpc("projects.get", ...)
      * private constants: front/script-edit.js's *_METHOD declarations
      * dynamic splice: front/app.js postControl(action) → rpc("projects." + action)
    """
    names = set()
    for path in sorted(FRONT.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        for name in re.findall(r"\brpc\(\s*[\"']([^\"']+)[\"']", text):
            # rpc("projects." + action captures the bare prefix; the real
            # names come from the postControl scan below.
            if not name.endswith("."):
                names.add(name)
        names.update(re.findall(r"\b[A-Z0-9_]*METHOD[A-Z0-9_]*\s*=\s*[\"']([^\"']+)[\"']", text))
        for action in re.findall(r"\bpostControl\(\s*[\"']([^\"']+)[\"']", text):
            names.add("projects." + action)
    return names


class FrontContractTest(unittest.TestCase):
    def test_front_method_set_is_registered(self):
        names = front_method_names()
        self.assertTrue(names, "front scan found nothing; regex is broken")
        self.assertEqual(names - set(server.METHODS), set())

    def test_scan_covers_known_literals(self):
        names = front_method_names()
        expected = {
            "projects.get", "projects.list", "projects.create", "projects.delete",
            "projects.tick", "projects.send_message", "projects.save_content",
            "projects.set_asset_image", "projects.media_urls", "projects.logs",
            "projects.replay", "projects.retouch", "projects.rerun",
            "config.get", "auth.me", "auth.logout",
            "projects.script_revision.get", "projects.script_revision.save",
            "projects.script_revision.retry_review", "projects.script_revision.opinion",
            "projects.script_revision.opinion_retry", "projects.script_revision.accept_as_is",
            "projects.script_revision.accept_retry",
        }
        self.assertTrue(expected <= names, expected - names)

    def test_dynamic_control_actions_are_registered(self):
        text = (FRONT / "app.js").read_text(encoding="utf-8")
        # Pin the dynamic splice so a new indirection cannot escape the scan.
        self.assertIn('rpc("projects." + action', text)
        actions = set(re.findall(r"\bpostControl\(\s*[\"']([^\"']+)[\"']", text))
        self.assertTrue(actions)
        for action in actions:
            self.assertIn("projects." + action, server.METHODS, action)

    def test_rpc_identifier_arguments_are_declared_constants(self):
        for path in sorted(FRONT.glob("*.js")):
            text = path.read_text(encoding="utf-8")
            declared = set(re.findall(r"\b([A-Z0-9_]*METHOD[A-Z0-9_]*)\s*=\s*[\"']", text))
            for ident in re.findall(r"(?<!function )\brpc\(\s*([A-Za-z_][A-Za-z0-9_]*)", text):
                self.assertIn(ident, declared, "%s: rpc(%s) is not a declared constant" % (path.name, ident))


class MethodTableTest(unittest.TestCase):
    def test_entries_have_full_schema(self):
        for name, entry in server.METHODS.items():
            self.assertEqual(set(entry), {"handler", "audience", "owner_param", "admin_only", "track"}, name)
            self.assertTrue(callable(entry["handler"]), name)
            self.assertIn(entry["audience"], ("user", "admin", "any"), name)
            self.assertIsInstance(entry["admin_only"], bool, name)
            self.assertIsInstance(entry["track"], bool, name)

    def test_project_entries_carry_owner_param(self):
        for name, entry in server.METHODS.items():
            if not name.startswith("projects."):
                continue
            if name in OWNERLESS_PROJECT_METHODS:
                self.assertIsNone(entry["owner_param"], name)
            else:
                self.assertEqual(entry["owner_param"], "id", name)

    def test_ownerless_exceptions_are_exact(self):
        got = {
            name for name, entry in server.METHODS.items()
            if name.startswith("projects.") and entry["owner_param"] is None
        }
        self.assertEqual(got, OWNERLESS_PROJECT_METHODS)

    def test_tracking_exceptions_are_exact(self):
        got = {
            name for name, entry in server.METHODS.items()
            if name.startswith("projects.") and not entry["track"]
        }
        self.assertEqual(got, UNTRACKED_PROJECT_METHODS)

    def test_project_surface_is_user_audience(self):
        for name, entry in server.METHODS.items():
            if name.startswith("projects."):
                self.assertEqual(entry["audience"], "user", name)

    def test_debug_surface_is_admin_only(self):
        got = {
            name for name, entry in server.METHODS.items()
            if name.startswith("projects.") and entry["admin_only"]
        }
        self.assertEqual(got, {"projects.logs", "projects.replay"})

    def test_no_project_if_chain_remains(self):
        source = (ROOT / "end" / "server.py").read_text(encoding="utf-8")
        self.assertNotIn('if method == "projects.', source)
        self.assertNotIn("def _dispatch_project_method", source)


class ManifestTest(unittest.TestCase):
    def _manifest_text(self):
        return (FRONT / "methods.js").read_text(encoding="utf-8")

    def _manifest(self):
        match = re.search(r"const RPC_METHODS = (\{.*\});", self._manifest_text(), re.S)
        self.assertIsNotNone(match, "front/methods.js must assign a JSON object to RPC_METHODS")
        return json.loads(match.group(1))

    def test_manifest_matches_method_table(self):
        manifest = self._manifest()
        self.assertEqual(set(manifest), set(server.METHODS))
        for name, entry in server.METHODS.items():
            self.assertEqual(set(manifest[name]), set(MANIFEST_FIELDS), name)
            for field in MANIFEST_FIELDS:
                self.assertEqual(manifest[name][field], entry[field], "%s.%s" % (name, field))

    def test_manifest_is_current_generator_output(self):
        spec = importlib.util.spec_from_file_location(
            "gen_rpc_manifest", ROOT / "scripts" / "gen_rpc_manifest.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.render_manifest(server.METHODS), self._manifest_text())


class DispatchContractTest(unittest.TestCase):
    """auth off (conftest): pure dispatch, tracking, and error-code contract."""

    def setUp(self):
        rl._RPC_COUNTS.pop(PID, None)

    def tearDown(self):
        rl._RPC_COUNTS.pop(PID, None)

    def _error(self, method, params=None):
        with self.assertRaises(server.RpcError) as caught:
            server.rpc_call(method, params or {})
        return caught.exception

    def test_unknown_method_returns_32601(self):
        error = self._error("no.such.method")
        self.assertEqual(error.code, -32601)
        self.assertEqual(error.message, "没有这个接口")

    def test_unknown_project_method_returns_32601(self):
        self.assertEqual(self._error("projects.nope", {"id": PID}).code, -32601)

    def test_unknown_family_names_keep_family_errors(self):
        # Without PG the family routers answer 503, not -32601: the prefix
        # routing for auth./admin. must stay ahead of the table.
        self.assertEqual(self._error("auth.nope").code, 503)
        self.assertEqual(self._error("admin.nope").code, 503)

    def test_auth_me_works_without_pg(self):
        self.assertEqual(server.rpc_call("auth.me", {}), {"user": None, "required": False})

    def test_config_get_dispatches_through_table(self):
        with patch.object(server, "rpc_config", return_value={"ok": "config"}) as stub:
            self.assertEqual(server.rpc_call("config.get", {}), {"ok": "config"})
        stub.assert_called_once_with({})

    def test_control_methods_bind_their_action(self):
        with patch.object(server, "rpc_control", return_value={"ok": "control"}) as stub:
            for action in ("pause", "resume", "reset"):
                self.assertEqual(server.rpc_call("projects." + action, {"id": PID}), {"ok": "control"})
        self.assertEqual(stub.call_args_list, [call(action, {"id": PID}) for action in ("pause", "resume", "reset")])

    def test_id_method_runs_inside_tracking(self):
        seen = {}

        def stub(params):
            seen["in_flight"] = rl.rpc_in_flight(PID)
            return {"ok": True}

        with patch.object(server, "_auth_active", return_value=False), patch.object(
            server, "rpc_set_asset_image", side_effect=stub
        ):
            self.assertEqual(server.rpc_call("projects.set_asset_image", {"id": PID}), {"ok": True})
        self.assertTrue(seen["in_flight"])
        self.assertFalse(rl.rpc_in_flight(PID))

    def test_create_and_delete_do_not_track(self):
        for method, handler in (
            ("projects.create", "rpc_create_project"),
            ("projects.delete", "rpc_delete_project"),
        ):
            seen = {}

            def stub(params, seen=seen):
                seen["in_flight"] = rl.rpc_in_flight(PID)
                return {"ok": True}

            with patch.object(server, "_auth_active", return_value=False), patch.object(
                server, handler, side_effect=stub
            ):
                self.assertEqual(server.rpc_call(method, {"id": PID}), {"ok": True})
            self.assertFalse(seen["in_flight"], method)
            self.assertFalse(rl.rpc_in_flight(PID), method)

    def test_invalid_id_is_not_tracked(self):
        seen = {}

        def stub(params):
            seen["in_flight"] = rl.rpc_in_flight(PID)
            return {"ok": True}

        with patch.object(server, "_auth_active", return_value=False), patch.object(
            server, "rpc_get_project", side_effect=stub
        ):
            server.rpc_call("projects.get", {"id": "short"})
        self.assertFalse(seen["in_flight"])


class GateContractTest(unittest.TestCase):
    """require/log/off gate semantics with faked sessions (no PG)."""

    def setUp(self):
        self.sessions = {"user": None, "admin": None}
        self.owner_id = 7
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(server, "_auth_active", return_value=True))
        self.mode = stack.enter_context(patch.object(server, "auth_mode", return_value="require"))
        stack.enter_context(patch.object(
            server, "_current_session",
            side_effect=lambda audience="user": self.sessions.get(audience),
        ))
        stack.enter_context(patch("end.pg_store.project_owner", return_value=self.owner_id))
        rl._RPC_COUNTS.pop(PID, None)
        self.addCleanup(rl._RPC_COUNTS.pop, PID, None)

    def _login(self, user_id):
        self.sessions["user"] = {"id": user_id, "username": "u%s" % user_id}

    def _login_admin(self):
        self.sessions["admin"] = {"id": 1, "username": "ops"}

    def _error(self, method, params=None):
        with self.assertRaises(server.RpcError) as caught:
            server.rpc_call(method, params if params is not None else {"id": PID})
        return caught.exception

    def test_require_anonymous_gets_401(self):
        for method in ("projects.get", "config.get"):
            error = self._error(method, {} if method == "config.get" else {"id": PID})
            self.assertEqual(error.code, 401, method)
            self.assertEqual(error.message, "需要登录", method)

    def test_require_admin_session_alone_cannot_use_project_surface(self):
        self._login_admin()
        error = self._error("projects.get")
        self.assertEqual(error.code, 401)
        self.assertEqual(error.message, "用户接口需要用户登录")

    def test_require_admin_session_can_read_config(self):
        self._login_admin()
        with patch.object(server, "rpc_config", return_value={"ok": "config"}):
            self.assertEqual(server.rpc_call("config.get", {}), {"ok": "config"})

    def test_require_owner_reads_own_project(self):
        self._login(self.owner_id)
        with patch.object(server, "rpc_get_project", return_value={"ok": "get"}) as stub:
            self.assertEqual(server.rpc_call("projects.get", {"id": PID}), {"ok": "get"})
        stub.assert_called_once_with({"id": PID})

    def test_require_non_owner_gets_404_across_id_methods(self):
        self._login(9)
        for method in (
            "projects.get", "projects.tick", "projects.delete", "projects.media_urls",
            "projects.save_content", "projects.set_asset_image", "projects.script_revision.get",
        ):
            with self.subTest(method=method):
                error = self._error(method)
                self.assertEqual(error.code, 404)
                self.assertEqual(error.message, "没有这个项目")

    def test_delete_is_owner_gated_but_reaches_handler_for_owner(self):
        self._login(self.owner_id)
        with patch.object(server, "rpc_delete_project", return_value={"ok": True, "id": PID}):
            self.assertEqual(server.rpc_call("projects.delete", {"id": PID}), {"ok": True, "id": PID})

    def test_create_and_list_skip_owner_gate(self):
        self._login(9)  # not the owner of PID: must not matter for create/list
        with patch.object(server, "rpc_create_project", return_value={"ok": "create"}) as create:
            self.assertEqual(server.rpc_call("projects.create", {"id": PID, "brief": "x"}), {"ok": "create"})
        create.assert_called_once_with({"id": PID, "brief": "x"})
        with patch.object(server, "rpc_list_projects", return_value=[]) as listing:
            self.assertEqual(server.rpc_call("projects.list", {"id": PID}), [])
        listing.assert_called_once_with({"id": PID})

    def test_debug_methods_need_admin_session_in_require(self):
        self._login(self.owner_id)
        for method, handler in (("projects.logs", "rpc_logs"), ("projects.replay", "rpc_replay")):
            with self.subTest(method=method):
                error = self._error(method)
                self.assertEqual(error.code, 403)
                self.assertEqual(error.message, "仅运营可用")
                self._login_admin()
                with patch.object(server, handler, return_value={"ok": method}):
                    self.assertEqual(server.rpc_call(method, {"id": PID}), {"ok": method})
                self.sessions["admin"] = None

    def test_log_mode_anonymous_passes_gate(self):
        self.mode.return_value = "log"
        with patch.object(server, "rpc_get_project", return_value={"ok": "get"}):
            self.assertEqual(server.rpc_call("projects.get", {"id": PID}), {"ok": "get"})

    def test_log_mode_still_enforces_owner_for_logged_in_user(self):
        self.mode.return_value = "log"
        self._login(9)
        self.assertEqual(self._error("projects.get").code, 404)

    def test_log_mode_debug_methods_do_not_need_admin(self):
        self.mode.return_value = "log"
        self._login(self.owner_id)
        with patch.object(server, "rpc_logs", return_value={"ok": "logs"}):
            self.assertEqual(server.rpc_call("projects.logs", {"id": PID}), {"ok": "logs"})

    def test_off_mode_skips_gates(self):
        with patch.object(server, "_auth_active", return_value=False):
            with patch.object(server, "rpc_get_project", return_value={"ok": "get"}):
                self.assertEqual(server.rpc_call("projects.get", {"id": PID}), {"ok": "get"})
            with patch.object(server, "rpc_logs", return_value={"ok": "logs"}):
                self.assertEqual(server.rpc_call("projects.logs", {"id": PID}), {"ok": "logs"})

    def test_invalid_id_skips_owner_gate(self):
        self._login(9)
        with patch.object(server, "rpc_get_project", return_value={"ok": "get"}) as stub:
            self.assertEqual(server.rpc_call("projects.get", {"id": "short"}), {"ok": "get"})
        stub.assert_called_once_with({"id": "short"})

    def test_unknown_project_name_still_owner_gated(self):
        self._login(9)
        self.assertEqual(self._error("projects.nope").code, 404)
        self._login(self.owner_id)
        self.assertEqual(self._error("projects.nope").code, -32601)

    def test_owner_predicate_is_shared(self):
        self.assertTrue(server._owner_mismatch(PID, {"id": 9}))
        self.assertFalse(server._owner_mismatch(PID, {"id": self.owner_id}))
        self.assertFalse(server._owner_mismatch(PID, None))
        with self.assertRaises(server.RpcError) as caught:
            server._check_owner(PID, {"id": 9})
        self.assertEqual(caught.exception.code, 404)
        server._check_owner(PID, {"id": self.owner_id})  # no raise
        with patch.object(server, "_auth_active", return_value=False):
            self.assertFalse(server._owner_mismatch(PID, {"id": 9}))

    def test_media_guard_uses_same_predicate(self):
        class Sender(object):
            def __init__(self):
                self.sent = []

            def _send(self, code, body, *args, **kwargs):
                self.sent.append((code, body))

        def allowed(path="/media/projects/%s/spec" % PID):
            sender = Sender()
            ok = server.Handler._media_allowed(sender, PID, path)
            return ok, sender.sent

        # require + anonymous → 401; admin session bypasses ownership.
        self.assertEqual(allowed(), (False, [(401, {"error": "需要登录"})]))
        self._login_admin()
        self.assertEqual(allowed(), (True, []))
        self.sessions["admin"] = None
        # log + anonymous → pass-through.
        self.mode.return_value = "log"
        self.assertEqual(allowed(), (True, []))
        self.mode.return_value = "require"
        # user session: owner passes, non-owner 404, /debug/ is admin-only.
        self._login(self.owner_id)
        self.assertEqual(allowed(), (True, []))
        self.assertEqual(
            allowed("/media/projects/%s/debug/x.txt" % PID),
            (False, [(403, {"error": "仅运营可用"})]),
        )
        self._login(9)
        self.assertEqual(allowed(), (False, [(404, {"error": "没有这个项目"})]))


if __name__ == "__main__":
    unittest.main()
