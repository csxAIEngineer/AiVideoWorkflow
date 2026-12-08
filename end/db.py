"""SQLite store for AiVideo web projects. Artifacts stay on disk under data/web_projects/<id>/.

AR-06: row mapping and the ProjectStore protocol live in end/store_rows.py
(pure, shared with pg_store). This module remains the public facade: it picks
SQLiteStore (below) or pg_store.PgStore by AIVIDEO_PG_DSN and re-exports the
legacy row-mapping symbols for existing callers. Module globals
(DATA/DB_PATH/_CONN/_DELETED) stay here because tests rebind them directly.
"""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from end.store_rows import (  # noqa: F401 -- re-export: legacy end.db symbols
    COLUMNS,
    JSON_FIELDS,
    LIST_SUMMARY_COLUMNS,
    LIST_SUMMARY_SQL,
    TICK_COLUMNS,
    TICK_SQL,
    ProjectStore,
    _dumps,
    _loads,
    _row_values,
    content_revision_from_project,
    row_to_project,
    row_to_summary,
    row_to_tick,
)

ROOT = Path(__file__).resolve().parents[1]
# AIVIDEO_DATA_DIR：隔离验证/多实例时替换数据根目录（默认 <repo>/data）。
DATA_ROOT = Path(os.environ.get("AIVIDEO_DATA_DIR") or ROOT / "data")
DATA = DATA_ROOT / "web_projects"
DB_PATH = DATA_ROOT / "aivideo.db"

_LOCK = threading.RLock()
_CONN = None
# In-process cache of the persistent tombstone table (deleted_projects). A
# worker that is still winding down must not re-INSERT a deleted row
# (write_project is an upsert) nor recreate its folder. The table survives
# restarts, matching pg_store's projects.deleted_at soft delete (AL-5).
_DELETED = set()


def project_dir(project_id):
    return DATA / project_id


def _pg():
    """PostgreSQL backend when AIVIDEO_PG_DSN is configured; else None (SQLite)."""
    from end import pg_store

    return pg_store if pg_store.enabled() else None


def _store():
    """ProjectStore implementation selected by AIVIDEO_PG_DSN (AR-06)."""
    pg = _pg()
    return pg.store() if pg is not None else _SQLITE


def connect(db_path=None):
    global _CONN
    path = Path(db_path) if db_path else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        if _CONN is not None and not db_path:
            return _CONN
        conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _init_schema(conn)
        if db_path is None:
            _CONN = conn
            # Restart: reload persistent tombstones before any worker can write,
            # so a crash inside the delete retry window cannot resurrect rows.
            _DELETED.clear()
            _DELETED.update(row[0] for row in conn.execute("SELECT id FROM deleted_projects"))
            # PG mode: legacy JSON auto-import must not write into the new store.
            if _pg() is None:
                migrate_json_projects(conn)
        return conn


def _init_schema(conn):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY,
            brief TEXT NOT NULL,
            messages_json TEXT NOT NULL DEFAULT '[]',
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL,
            stage TEXT NOT NULL DEFAULT '',
            script TEXT NOT NULL DEFAULT '',
            storyboard TEXT NOT NULL DEFAULT '',
            image_prompts TEXT NOT NULL DEFAULT '',
            error TEXT,
            events_json TEXT NOT NULL DEFAULT '[]',
            tasks_json TEXT NOT NULL DEFAULT '[]',
            progress_json TEXT NOT NULL DEFAULT '{}',
            cloud_log TEXT NOT NULL DEFAULT '',
            prompt_id TEXT NOT NULL DEFAULT '',
            video_file TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT 'qwen3.8-flash',
            template TEXT NOT NULL DEFAULT 'short-drama-director',
            created_at TEXT NOT NULL,
            started_at TEXT,
            updated_at TEXT NOT NULL,
            finished_at TEXT,
            content_revision TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_projects_created_at ON projects(created_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_projects_status ON projects(status)"
    )
    # Persistent tombstones (AL-5). Kept in _init_schema like the other SQLite
    # migrations: end/migrations/*.sql runs on PostgreSQL only (pg_store.migrate).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS deleted_projects (
            id TEXT PRIMARY KEY,
            deleted_at TEXT NOT NULL
        )
        """
    )
    columns = [row[1] for row in conn.execute("PRAGMA table_info(projects)")]
    if "messages_json" not in columns:
        conn.execute(
            "ALTER TABLE projects ADD COLUMN messages_json TEXT NOT NULL DEFAULT '[]'"
        )
    if "model" not in columns:
        conn.execute(
            "ALTER TABLE projects ADD COLUMN model TEXT NOT NULL DEFAULT 'qwen3.8-flash'"
        )
    if "template" not in columns:
        conn.execute(
            "ALTER TABLE projects ADD COLUMN template TEXT NOT NULL DEFAULT 'short-drama-director'"
        )
    if "content_revision" not in columns:
        conn.execute(
            "ALTER TABLE projects ADD COLUMN content_revision TEXT NOT NULL DEFAULT ''"
        )
    conn.commit()


def _reject_user_id(user_id):
    """SQLite has no user_id column: fail loudly instead of silently dropping
    the ownership filter (AR-06 guard rail; the account system requires PG)."""
    if user_id is not None:
        raise ValueError("SQLite 后端不支持 user_id 归属过滤：账户系统需要配置 AIVIDEO_PG_DSN")


class SQLiteStore(ProjectStore):
    """SQLite implementation of the shared ProjectStore contract (AR-06).

    Stateless by design: methods read the module globals (DATA, DB_PATH,
    _CONN, _DELETED, _LOCK) at call time because tests rebind them directly.
    """

    def read_project(self, project_id, conn=None):
        db = conn or connect()
        with _LOCK:
            row = db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return row_to_project(row)

    def read_project_tick(self, project_id, conn=None):
        """Progress tick row. Does not SELECT script, storyboard, or messages."""
        db = conn or connect()
        with _LOCK:
            row = db.execute(TICK_SQL, (project_id,)).fetchone()
        return row_to_tick(row)

    def write_project(self, project, conn=None, user_id=None):
        _reject_user_id(user_id)
        if not project or not project.get("id"):
            raise ValueError("project.id 不能为空")
        db = conn or connect()
        project["content_revision"] = content_revision_from_project(project)
        values = _row_values(project)
        placeholders = ", ".join("?" for _ in COLUMNS)
        assignments = ", ".join("%s = excluded.%s" % (name, name) for name in COLUMNS if name != "id")
        sql = (
            "INSERT INTO projects (%s) VALUES (%s) "
            "ON CONFLICT(id) DO UPDATE SET %s"
            % (", ".join(COLUMNS), placeholders, assignments)
        )
        # Tombstone re-check, folder creation and upsert share one critical section
        # with mark_deleted/DELETE, so a winding-down worker cannot resurrect the
        # row or the folder between the check and the write.
        with _LOCK:
            tombstoned = str(project["id"]) in _DELETED or db.execute(
                "SELECT 1 FROM deleted_projects WHERE id = ?", (project["id"],)
            ).fetchone()
            if tombstoned:
                return project
            folder = project_dir(project["id"])
            folder.mkdir(parents=True, exist_ok=True)
            db.execute(sql, values)
            db.commit()
        return project

    def list_projects(self, conn=None, user_id=None):
        """Full project rows for resume and other in-process work."""
        _reject_user_id(user_id)
        db = conn or connect()
        with _LOCK:
            rows = db.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
        return [row_to_project(row) for row in rows]

    def list_project_summaries(self, conn=None, user_id=None):
        """History menu rows. Does not load scripts, messages, or other heavy columns."""
        _reject_user_id(user_id)
        db = conn or connect()
        with _LOCK:
            rows = db.execute(LIST_SUMMARY_SQL).fetchall()
        return [row_to_summary(row) for row in rows]

    def mark_deleted(self, project_id):
        pid = str(project_id)
        with _LOCK:
            db = connect()
            db.execute(
                "INSERT OR IGNORE INTO deleted_projects (id, deleted_at) VALUES (?, ?)",
                (pid, datetime.now(timezone.utc).isoformat()),
            )
            db.commit()
            _DELETED.add(pid)

    def clear_deleted(self, project_id):
        pid = str(project_id)
        with _LOCK:
            db = connect()
            db.execute("DELETE FROM deleted_projects WHERE id = ?", (pid,))
            db.commit()
            _DELETED.discard(pid)

    def is_deleted(self, project_id):
        pid = str(project_id)
        if not pid:
            return False
        with _LOCK:
            if pid in _DELETED:
                return True
            # Read-only path (hot write guards call this): never force a connect.
            # The cache is loaded from the table on connect; the SELECT also sees
            # tombstones another connection committed after this one opened.
            if _CONN is None:
                return False
            row = _CONN.execute(
                "SELECT 1 FROM deleted_projects WHERE id = ?", (pid,)
            ).fetchone()
            return row is not None

    def delete_project(self, project_id, conn=None):
        # Tombstone first: a worker still winding down must not upsert the row back.
        self.mark_deleted(project_id)
        db = conn or connect()
        folder = project_dir(project_id)
        with _LOCK:
            cur = db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            db.commit()
            deleted_row = cur.rowcount > 0
        deleted_files = False
        if folder.is_dir():
            root = DATA.resolve()
            target = folder.resolve()
            if root in target.parents:
                import shutil

                shutil.rmtree(target)
                deleted_files = True
        return deleted_row or deleted_files


_SQLITE = SQLiteStore()


# --- Public facade: signatures and behavior unchanged (existing tests are the
# contract). Backend logic lives in the store classes; `conn=` is a SQLite-only
# hook that PG ignores, exactly as the old per-function branches did.


def read_project(project_id, conn=None):
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.read_project(project_id, conn=conn)
    return store.read_project(project_id)


def mark_deleted(project_id):
    """Tombstone a project so in-flight workers cannot resurrect it.

    Persisted in deleted_projects (same contract as pg_store's deleted_at):
    a restart must not clear the tombstone while rows/files still exist.
    """
    _store().mark_deleted(project_id)


def clear_deleted(project_id):
    """Drop a tombstone. Only a brand-new project id should ever need this."""
    _store().clear_deleted(project_id)


def is_deleted(project_id):
    return _store().is_deleted(project_id)


def write_project(project, conn=None, user_id=None):
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.write_project(project, conn=conn, user_id=user_id)
    return store.write_project(project, user_id=user_id)


def list_project_summaries(conn=None, user_id=None):
    """History menu rows. Does not load scripts, messages, or other heavy columns."""
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.list_project_summaries(conn=conn, user_id=user_id)
    return store.list_project_summaries(user_id=user_id)


def read_project_tick(project_id, conn=None):
    """Progress tick row. Does not SELECT script, storyboard, or messages."""
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.read_project_tick(project_id, conn=conn)
    return store.read_project_tick(project_id)


def list_projects(conn=None, user_id=None):
    """Full project rows for resume and other in-process work."""
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.list_projects(conn=conn, user_id=user_id)
    return store.list_projects(user_id=user_id)


def delete_project(project_id, conn=None):
    store = _store()
    if isinstance(store, SQLiteStore):
        return store.delete_project(project_id, conn=conn)
    return store.delete_project(project_id)


def migrate_json_projects(conn=None):
    """One-time import of legacy data/web_projects/<id>/project.json files."""
    db = conn or connect()
    if not DATA.is_dir():
        return 0
    imported = 0
    for folder in DATA.iterdir():
        if not folder.is_dir():
            continue
        path = folder / "project.json"
        if not path.is_file():
            continue
        try:
            project = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        project_id = str(project.get("id") or folder.name)
        if not project_id:
            continue
        project["id"] = project_id
        with _LOCK:
            exists = db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone()
        if exists:
            continue
        write_project(project, conn=db)
        imported += 1
    return imported
