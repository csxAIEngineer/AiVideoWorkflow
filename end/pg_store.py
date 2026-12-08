"""PostgreSQL store for the account system (phase 1).

Enabled by AIVIDEO_PG_DSN. end/db.py stays the public facade: when a DSN is
configured it delegates to PgStore here; otherwise the legacy SQLite path is
untouched. Schema and migrations live only in this repo (end/migrations).

AR-06: row mapping comes from end/store_rows.py (pure shared layer), so this
module no longer imports end.db for COLUMNS/_row_values/row_to_*. The only
remaining lazy end.db reference is project_dir (directory layout owned by the
facade; tests rebind db.DATA).

Media bytes, spec.json/run_state.json and OSS object keys do NOT move; rows
only carry metadata. Timestamps are timestamptz here and ISO strings at the
API boundary, so existing row mappings keep working.
"""

import os
import threading
from datetime import datetime
from pathlib import Path

from end.store_rows import (
    COLUMNS,
    LIST_SUMMARY_COLUMNS,
    TICK_COLUMNS,
    ProjectStore,
    _row_values,
    content_revision_from_project,
    row_to_project,
    row_to_summary,
    row_to_tick,
)

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = Path(__file__).resolve().parent / "migrations"

_POOL = None
_POOL_LOCK = threading.Lock()
# Fast-path tombstones for ids marked before their row exists (same semantics
# as the SQLite layer's in-memory set, but backed by projects.deleted_at).
_TOMBSTONES = set()


def load_env():
    # Only allowlisted keys: injecting the whole .env into os.environ here would
    # leak unrelated config into later callers (and tests) in this process.
    wanted = {"AIVIDEO_PG_DSN", "AIVIDEO_INTROSPECT_TOKEN"}
    if wanted <= os.environ.keys():
        return
    path = ROOT / ".env"
    if not path.is_file():
        return
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key in wanted and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass


def _load_dotenv():
    load_env()


def dsn():
    _load_dotenv()
    return str(os.environ.get("AIVIDEO_PG_DSN") or "").strip()


def enabled():
    return bool(dsn())


def pool():
    """Lazy connection pool; runs migrations on first use."""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            target = dsn()
            if not target:
                raise RuntimeError("账户系统需要 PostgreSQL：请配置 AIVIDEO_PG_DSN")
            _POOL = ConnectionPool(
                target,
                min_size=1,
                max_size=8,
                kwargs={"row_factory": dict_row, "autocommit": True},
                open=True,
            )
            with _POOL.connection() as conn:
                migrate(conn)
        return _POOL


def reset_pool():
    """Close the pool (tests / DSN change)."""
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            try:
                _POOL.close()
            except Exception:
                pass
            _POOL = None


def migrate(conn):
    """Apply numbered SQL migrations once, in order, each in its own transaction."""
    with conn.cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        cur.execute("SELECT version FROM schema_migrations")
        applied = {row["version"] for row in cur.fetchall()}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        version = path.name
        if version in applied:
            continue
        sql = path.read_text(encoding="utf-8")
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute("INSERT INTO schema_migrations(version) VALUES (%s)", (version,))


def _ts(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


def _iso(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


_TIME_FIELDS = ("created_at", "started_at", "updated_at", "finished_at")


def _row_out(row):
    if row is None:
        return None
    data = dict(row)
    for field in _TIME_FIELDS:
        if field in data:
            data[field] = _iso(data[field])
    return data


def _project_values(project):
    values = list(_row_values(project))
    # _row_values follows COLUMNS order; timestamps sit at known positions.
    index = {name: i for i, name in enumerate(COLUMNS)}
    for field in _TIME_FIELDS:
        values[index[field]] = _ts(values[index[field]])
    return values


class PgStore(ProjectStore):
    """PostgreSQL implementation of the shared ProjectStore contract (AR-06).

    Stateless: pool/_TOMBSTONES stay module-level so tests can reset_pool()
    and clear the fast-path tombstone set exactly as before.
    """

    def read_project(self, project_id):
        with pool().connection() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = %s AND deleted_at IS NULL", (project_id,)
            ).fetchone()
        return row_to_project(_row_out(row)) if row else None

    def read_project_tick(self, project_id):
        with pool().connection() as conn:
            row = conn.execute(
                "SELECT %s FROM projects WHERE id = %%s AND deleted_at IS NULL" % ", ".join(TICK_COLUMNS),
                (project_id,),
            ).fetchone()
        return row_to_tick(_row_out(row)) if row else None

    def list_projects(self, user_id=None):
        sql = "SELECT * FROM projects WHERE deleted_at IS NULL"
        params = []
        if user_id is not None:
            sql += " AND user_id = %s"
            params.append(user_id)
        sql += " ORDER BY created_at DESC"
        with pool().connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [row_to_project(_row_out(row)) for row in rows]

    def list_project_summaries(self, user_id=None):
        sql = "SELECT %s FROM projects WHERE deleted_at IS NULL" % ", ".join(LIST_SUMMARY_COLUMNS)
        params = []
        if user_id is not None:
            sql += " AND user_id = %s"
            params.append(user_id)
        sql += " ORDER BY created_at DESC"
        with pool().connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [row_to_summary(_row_out(row)) for row in rows]

    def mark_deleted(self, project_id):
        _TOMBSTONES.add(str(project_id))
        with pool().connection() as conn:
            conn.execute(
                "UPDATE projects SET deleted_at = now() WHERE id = %s AND deleted_at IS NULL",
                (project_id,),
            )

    def clear_deleted(self, project_id):
        _TOMBSTONES.discard(str(project_id))
        with pool().connection() as conn:
            conn.execute("UPDATE projects SET deleted_at = NULL WHERE id = %s", (project_id,))

    def is_deleted(self, project_id):
        if str(project_id) in _TOMBSTONES:
            return True
        with pool().connection() as conn:
            row = conn.execute(
                "SELECT deleted_at FROM projects WHERE id = %s", (project_id,)
            ).fetchone()
        return bool(row and row["deleted_at"] is not None)

    def write_project(self, project, user_id=None):
        """Upsert with the tombstone re-check inside the same transaction.

        user_id=None keeps the existing owner (workers upsert without a session);
        an explicit user_id sets it (create path).
        """
        # Directory layout belongs to the facade (tests rebind db.DATA).
        from end.db import project_dir

        if not project or not project.get("id"):
            raise ValueError("project.id 不能为空")
        project["content_revision"] = content_revision_from_project(project)
        values = _project_values(project)
        placeholders = ", ".join(["%s"] * len(COLUMNS))
        assignments = ", ".join("%s = EXCLUDED.%s" % (name, name) for name in COLUMNS if name != "id")
        sql = (
            "INSERT INTO projects (%s, user_id) VALUES (%s, %%s) "
            "ON CONFLICT(id) DO UPDATE SET %s, user_id = COALESCE(EXCLUDED.user_id, projects.user_id)"
            % (", ".join(COLUMNS), placeholders, assignments)
        )
        with pool().connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT deleted_at FROM projects WHERE id = %s FOR UPDATE", (project["id"],)
                ).fetchone()
                if str(project["id"]) in _TOMBSTONES or (row and row["deleted_at"] is not None):
                    return project
                conn.execute(sql, values + [user_id])
        folder = project_dir(project["id"])
        folder.mkdir(parents=True, exist_ok=True)
        return project

    def delete_project(self, project_id):
        """Soft delete: keep the row as a persistent tombstone; files are removed
        by the caller only after workers have exited (same protocol as SQLite)."""
        from end.db import project_dir

        self.mark_deleted(project_id)
        with pool().connection() as conn:
            row = conn.execute("SELECT 1 FROM projects WHERE id = %s", (project_id,)).fetchone()
        folder = project_dir(project_id)
        deleted_files = False
        if folder.is_dir():
            import shutil

            root = project_dir("").resolve()
            target = folder.resolve()
            if root in target.parents:
                shutil.rmtree(target)
                deleted_files = True
        return bool(row) or deleted_files

    def project_owner(self, project_id):
        with pool().connection() as conn:
            row = conn.execute(
                "SELECT user_id FROM projects WHERE id = %s AND deleted_at IS NULL", (project_id,)
            ).fetchone()
        return row["user_id"] if row else None

    def user_project_ids(self, user_id):
        """Id set for filtering cross-project surfaces (queue snapshot) per user."""
        with pool().connection() as conn:
            rows = conn.execute(
                "SELECT id FROM projects WHERE user_id = %s AND deleted_at IS NULL", (user_id,)
            ).fetchall()
        return {row["id"] for row in rows}


_STORE = PgStore()


def store():
    """Shared PgStore instance used by the end.db facade (AR-06)."""
    return _STORE


# Module-level API kept for existing callers (auth, migrate_sqlite_to_pg,
# tests); each delegates to the shared PgStore instance.


def read_project(project_id):
    return _STORE.read_project(project_id)


def read_project_tick(project_id):
    return _STORE.read_project_tick(project_id)


def list_projects(user_id=None):
    return _STORE.list_projects(user_id=user_id)


def list_project_summaries(user_id=None):
    return _STORE.list_project_summaries(user_id=user_id)


def mark_deleted(project_id):
    _STORE.mark_deleted(project_id)


def clear_deleted(project_id):
    _STORE.clear_deleted(project_id)


def is_deleted(project_id):
    return _STORE.is_deleted(project_id)


def write_project(project, user_id=None):
    return _STORE.write_project(project, user_id=user_id)


def delete_project(project_id):
    return _STORE.delete_project(project_id)


def project_owner(project_id):
    return _STORE.project_owner(project_id)


def user_project_ids(user_id):
    return _STORE.user_project_ids(user_id)