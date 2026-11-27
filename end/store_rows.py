"""Pure row mapping shared by both project stores (AR-06).

No I/O and no imports from end.*: end/db.py re-exports these symbols for
legacy callers and end/pg_store.py imports them directly, so the old
pg_store -> db reverse dependency cycle is gone. The ProjectStore protocol
lives here too — it is a pure typing contract, not a backend.
"""

import hashlib
import json
from typing import Protocol, runtime_checkable

JSON_FIELDS = ("events", "tasks", "progress")
COLUMNS = (
    "id",
    "brief",
    "messages_json",
    "title",
    "status",
    "stage",
    "script",
    "storyboard",
    "image_prompts",
    "error",
    "events_json",
    "tasks_json",
    "progress_json",
    "cloud_log",
    "prompt_id",
    "video_file",
    "model",
    "template",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
    "content_revision",
)

# History menu only. Full rows still go through COLUMNS / list_projects.
LIST_SUMMARY_COLUMNS = (
    "id",
    "brief",
    "title",
    "status",
    "stage",
    "error",
    "progress_json",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
)
LIST_SUMMARY_SQL = "SELECT %s FROM projects ORDER BY created_at DESC" % ", ".join(
    LIST_SUMMARY_COLUMNS
)

TICK_COLUMNS = (
    "id",
    "brief",
    "title",
    "status",
    "stage",
    "error",
    "events_json",
    "tasks_json",
    "progress_json",
    "prompt_id",
    "video_file",
    "model",
    "template",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
    "content_revision",
)
TICK_SQL = "SELECT %s FROM projects WHERE id = ?" % ", ".join(TICK_COLUMNS)


def _dumps(value, fallback):
    if value is None:
        return fallback
    return json.dumps(value, ensure_ascii=False)


def _loads(text, fallback):
    if not text:
        return fallback
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return fallback


def row_to_project(row):
    if row is None:
        return None
    data = dict(row)
    return {
        "id": data["id"],
        "brief": data.get("brief") or "",
        "messages": _loads(data.get("messages_json"), []),
        "title": data.get("title") or "",
        "status": data.get("status") or "",
        "stage": data.get("stage") or "",
        "script": data.get("script") or "",
        "storyboard": data.get("storyboard") or "",
        "image_prompts": data.get("image_prompts") or "",
        "error": data.get("error"),
        "events": _loads(data.get("events_json"), []),
        "tasks": _loads(data.get("tasks_json"), []),
        "progress": _loads(data.get("progress_json"), {}),
        "cloud_log": data.get("cloud_log") or "",
        "prompt_id": data.get("prompt_id") or "",
        "video_file": data.get("video_file") or "",
        "model": data.get("model") or "qwen3.8-flash",
        "template": data.get("template") or "short-drama-director",
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at") or data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "finished_at": data.get("finished_at"),
        "content_revision": data.get("content_revision") or "",
    }


def _row_values(project):
    return (
        project["id"],
        project.get("brief") or "",
        _dumps(project.get("messages") or [], "[]"),
        project.get("title") or "",
        project.get("status") or "",
        project.get("stage") or "",
        project.get("script") or "",
        project.get("storyboard") or "",
        project.get("image_prompts") or "",
        project.get("error"),
        _dumps(project.get("events") or [], "[]"),
        _dumps(project.get("tasks") or [], "[]"),
        _dumps(project.get("progress") or {}, "{}"),
        project.get("cloud_log") or "",
        project.get("prompt_id") or "",
        project.get("video_file") or "",
        project.get("model") or "qwen3.8-flash",
        project.get("template") or "short-drama-director",
        project.get("created_at") or "",
        project.get("started_at"),
        project.get("updated_at") or "",
        project.get("finished_at"),
        project.get("content_revision") or "",
    )


def row_to_summary(row):
    """Build a menu row from LIST_SUMMARY_COLUMNS. Do not use row_to_project."""
    if row is None:
        return None
    data = dict(row)
    return {
        "id": data["id"],
        "brief": data.get("brief") or "",
        "title": data.get("title") or "",
        "status": data.get("status") or "",
        "stage": data.get("stage") or "",
        "error": data.get("error"),
        "progress": _loads(data.get("progress_json"), {}),
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at") or data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "finished_at": data.get("finished_at"),
    }


def row_to_tick(row):
    """Lightweight project row for progress polling. Does not load script or messages."""
    if row is None:
        return None
    data = dict(row)
    return {
        "id": data["id"],
        "brief": data.get("brief") or "",
        "title": data.get("title") or "",
        "status": data.get("status") or "",
        "stage": data.get("stage") or "",
        "error": data.get("error"),
        "events": _loads(data.get("events_json"), []),
        "tasks": _loads(data.get("tasks_json"), []),
        "progress": _loads(data.get("progress_json"), {}),
        "prompt_id": data.get("prompt_id") or "",
        "video_file": data.get("video_file") or "",
        "model": data.get("model") or "qwen3.8-flash",
        "template": data.get("template") or "short-drama-director",
        "created_at": data.get("created_at"),
        "started_at": data.get("started_at") or data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "finished_at": data.get("finished_at"),
        "content_revision": data.get("content_revision") or "",
    }


def content_revision_from_project(project):
    """Stable token for script, storyboard, messages, and film name. Not media files."""
    project = project or {}
    payload = json.dumps(
        [
            project.get("script") or "",
            project.get("storyboard") or "",
            project.get("image_prompts") or "",
            project.get("messages") or [],
            project.get("video_file") or "",
            project.get("prompt_id") or "",
        ],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@runtime_checkable
class ProjectStore(Protocol):
    """Backend-neutral project storage contract (AR-06).

    Implementations: end.db.SQLiteStore and end.pg_store.PgStore. The facade
    (end/db.py) picks one by AIVIDEO_PG_DSN. SQLite-only `conn=` hooks stay on
    the facade / SQLiteStore signatures, not on this contract.

    Tombstone contract (AL-5, both backends): mark_deleted persists across
    restarts; write_project must not resurrect a tombstoned row or folder;
    clear_deleted re-allows writes; delete_project tombstones first.
    """

    def read_project(self, project_id):
        ...

    def read_project_tick(self, project_id):
        ...

    def write_project(self, project, user_id=None):
        ...

    def list_projects(self, user_id=None):
        ...

    def list_project_summaries(self, user_id=None):
        ...

    def mark_deleted(self, project_id):
        ...

    def clear_deleted(self, project_id):
        ...

    def is_deleted(self, project_id):
        ...

    def delete_project(self, project_id):
        ...
