"""AR-06 / AL-5: one tombstone + ownership contract across both store backends.

The shared cases drive the public facade (end.db) so they also verify the
facade delegates to the right ProjectStore. SQLite runs everywhere; PG cases
reuse tests.test_account_pg's TEST_DSN / PG_OK / SKIP and skip without a
reachable PostgreSQL. Use a dedicated database so parallel agents do not
clash on the shared aivideo_test library:

    AIVIDEO_TEST_PG_DSN=postgres://aivideo:aivideo_dev_local@127.0.0.1:5433/aivideo_test_store \
        .venv-review/bin/python -m pytest tests/test_store_contract.py -q
"""

import ast
import inspect
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import end.db as db
from end.store_rows import ProjectStore
from tests.offline_guard import install, uninstall
from tests.test_account_pg import PG_OK, SKIP, TEST_DSN  # noqa: F401


def setUpModule():
    install()


def tearDownModule():
    uninstall()


def _make_project(pid, title="original"):
    created = "2026-01-01T00:00:00+08:00"
    return {
        "id": pid,
        "brief": "b",
        "title": title,
        "status": "writing",
        "stage": "",
        "messages": [],
        "events": [],
        "tasks": [],
        "progress": {},
        "created_at": created,
        "started_at": created,
        "updated_at": created,
        "finished_at": None,
    }


class _TombstoneContract:
    """Backend-neutral cases. Subclasses provide setUp/tearDown and _restart."""

    def _project(self, title="original"):
        pid = uuid.uuid4().hex[:12]
        self._pids.append(pid)
        return _make_project(pid, title)

    def test_mark_deleted_blocks_write_and_clear_restores(self):
        project = self._project("original")
        db.write_project(project)
        db.mark_deleted(project["id"])
        self.assertTrue(db.is_deleted(project["id"]))
        # A winding-down worker upsert must not resurrect the row.
        db.write_project(dict(project, title="resurrected"))
        db.clear_deleted(project["id"])
        self.assertFalse(db.is_deleted(project["id"]))
        self.assertEqual(db.read_project(project["id"])["title"], "original")
        # After clear, a fresh write goes through again.
        db.write_project(dict(project, title="fresh"))
        self.assertEqual(db.read_project(project["id"])["title"], "fresh")

    def test_tombstone_survives_restart(self):
        project = self._project("original")
        db.write_project(project)
        db.mark_deleted(project["id"])
        self._restart()
        self.assertTrue(db.is_deleted(project["id"]))
        db.write_project(dict(project, title="resurrected"))
        db.clear_deleted(project["id"])
        self.assertEqual(db.read_project(project["id"])["title"], "original")

    def test_delete_survives_restart_and_blocks_resurrection(self):
        project = self._project()
        db.write_project(project)
        folder = db.project_dir(project["id"])
        self.assertTrue(folder.is_dir())
        self.assertTrue(db.delete_project(project["id"]))
        self.assertFalse(folder.exists())
        self._restart()
        self.assertTrue(db.is_deleted(project["id"]))
        db.write_project(project)
        self.assertIsNone(db.read_project(project["id"]))
        self.assertFalse(folder.exists())

    def test_clear_deleted_survives_restart(self):
        project = self._project()
        db.mark_deleted(project["id"])
        db.clear_deleted(project["id"])
        self._restart()
        self.assertFalse(db.is_deleted(project["id"]))
        db.write_project(project)
        self.assertIsNotNone(db.read_project(project["id"]))

    def test_lists_hide_deleted_project(self):
        project = self._project()
        db.write_project(project)
        db.delete_project(project["id"])
        self.assertNotIn(project["id"], [p["id"] for p in db.list_projects()])
        self.assertNotIn(project["id"], [p["id"] for p in db.list_project_summaries()])


class _SqliteIsolated(unittest.TestCase):
    """Temp DATA/DB_PATH, same rebinding contract as test_delete_safety."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "contract.db"
        db._CONN = None
        db.DATA.mkdir()
        self._pids = []

    def tearDown(self):
        for pid in self._pids:
            db.clear_deleted(pid)
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()


class SqliteStoreContractTest(_TombstoneContract, _SqliteIsolated):
    def _restart(self):
        conn = db._CONN
        db._CONN = None
        db._DELETED.clear()
        if conn is not None:
            conn.close()
        db.connect()


@SKIP
class PgStoreContractTest(_TombstoneContract, unittest.TestCase):
    def setUp(self):
        from end import pg_store

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old_data = db.DATA
        db.DATA = root / "projects"
        db.DATA.mkdir()
        self._env = patch.dict(os.environ, {"AIVIDEO_PG_DSN": TEST_DSN})
        self._env.start()
        pg_store.reset_pool()
        pg_store._TOMBSTONES.clear()
        self._pids = []
        pg_store.pool()  # runs migrations

    def tearDown(self):
        from end import pg_store

        try:
            with pg_store.pool().connection() as conn:
                for pid in self._pids:
                    conn.execute("DELETE FROM projects WHERE id = %s", (pid,))
        except Exception:
            pass
        pg_store.reset_pool()
        pg_store._TOMBSTONES.clear()
        self._env.stop()
        db.DATA = self._old_data
        self.tmp.cleanup()

    def _restart(self):
        from end import pg_store

        pg_store._TOMBSTONES.clear()  # simulate process restart
        pg_store.reset_pool()

    def _drop_user(self, username):
        from end import pg_store

        try:
            with pg_store.pool().connection() as conn:
                row = conn.execute(
                    "SELECT id FROM users WHERE username = %s", (username,)
                ).fetchone()
                if row:
                    conn.execute("DELETE FROM projects WHERE user_id = %s", (row["id"],))
                    conn.execute("DELETE FROM users WHERE id = %s", (row["id"],))
        except Exception:
            pass

    def test_facade_delegates_to_pg_and_filters_by_user(self):
        from end import auth, pg_store

        alice = auth.create_user("a_%s" % uuid.uuid4().hex[:8], "password-123")
        bob = auth.create_user("b_%s" % uuid.uuid4().hex[:8], "password-123")
        self.addCleanup(self._drop_user, alice["username"])
        self.addCleanup(self._drop_user, bob["username"])
        mine = self._project()
        other = self._project()
        db.write_project(mine, user_id=alice["id"])
        db.write_project(other, user_id=bob["id"])
        # The facade really wrote through PG (owner lives only in PG).
        self.assertEqual(pg_store.project_owner(mine["id"]), alice["id"])
        self.assertEqual(
            [r["id"] for r in db.list_project_summaries(user_id=alice["id"])], [mine["id"]]
        )
        self.assertEqual([r["id"] for r in db.list_projects(user_id=alice["id"])], [mine["id"]])
        # Worker upsert without a session keeps the owner.
        db.write_project(dict(mine, title="worker 更新"))
        self.assertEqual(pg_store.project_owner(mine["id"]), alice["id"])
        self.assertEqual(pg_store.read_project(mine["id"])["title"], "worker 更新")


class SqliteOwnershipGuardTest(_SqliteIsolated):
    """AR-06: SQLite must raise on user_id, never silently drop the filter."""

    def test_write_project_rejects_user_id_without_side_effects(self):
        project = _make_project("guard0000001")
        with self.assertRaises(ValueError):
            db.write_project(project, user_id=1)
        self.assertEqual(db.list_projects(), [])
        self.assertFalse(db.project_dir(project["id"]).exists())

    def test_list_projects_rejects_user_id(self):
        with self.assertRaises(ValueError):
            db.list_projects(user_id=1)

    def test_list_project_summaries_rejects_user_id(self):
        with self.assertRaises(ValueError):
            db.list_project_summaries(user_id=1)

    def test_user_id_none_still_works(self):
        project = _make_project("guard0000002")
        self._pids.append(project["id"])
        db.write_project(project, user_id=None)
        self.assertEqual([p["id"] for p in db.list_projects(user_id=None)], [project["id"]])
        self.assertEqual(
            [p["id"] for p in db.list_project_summaries(user_id=None)], [project["id"]]
        )


class StoreProtocolTest(unittest.TestCase):
    def test_backends_satisfy_project_store_protocol(self):
        from end.pg_store import PgStore

        self.assertIsInstance(db.SQLiteStore(), ProjectStore)
        self.assertIsInstance(PgStore(), ProjectStore)

    def test_legacy_row_symbols_are_shared_reexports(self):
        from end import store_rows

        self.assertIs(db.COLUMNS, store_rows.COLUMNS)
        self.assertIs(db._row_values, store_rows._row_values)
        self.assertIs(db.row_to_project, store_rows.row_to_project)
        self.assertIs(db.row_to_summary, store_rows.row_to_summary)
        self.assertIs(db.row_to_tick, store_rows.row_to_tick)
        self.assertIs(db.content_revision_from_project, store_rows.content_revision_from_project)
        self.assertIs(db.LIST_SUMMARY_SQL, store_rows.LIST_SUMMARY_SQL)
        self.assertIs(db.TICK_SQL, store_rows.TICK_SQL)

    def test_store_rows_stays_pure_no_end_imports(self):
        from end import store_rows

        tree = ast.parse(inspect.getsource(store_rows))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertFalse((node.module or "").startswith("end"), node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("end"), alias.name)


if __name__ == "__main__":
    unittest.main()
