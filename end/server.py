#!/usr/bin/env python3
"""Project site. The browser talks to this process over JSON-RPC.

Model work is Front -> End -> AI. End keeps the queue and the render loop.
AI is a separate process: LangGraph, the agent, and the provider clients.
"""

import base64
import contextvars
import email.utils
import gzip
import hashlib
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, urlunparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from end.product_names import (
    DRAFT_NAME,
    EMPTY_DRAFT,
    MACHINE_BLOCKED,
    MACHINE_GATE,
    STAGE_NAME,
    report_says_empty_draft,
)

from end.ai_client import (
    default_model,
    job_message,
    load_skill_pack,
    model_choices,
    model_label,
    normalize_model,
    normalize_template,
    read_upload,
    set_status_hook,
    template_choices,
    template_label,
    template_policy,
    drill as ai_drill,
    write as ai_write,
)
from end.crew import attach_crew
from end.db import DATA, connect, content_revision_from_project, delete_project, list_project_summaries, list_projects, project_dir, read_project, read_project_tick, write_project
from end.image_store import get_image_store
from end.render_loop import (
    RenderCancelled,
    _ffmpeg_bin,
    _unlink_render_output,
    clear_stop,
    gate_for,
    is_running,
    load_run_state,
    lock_asset_still,
    mark_user_pause,
    note_local_image,
    output_paths,
    pending_packing_escalate,
    project_lock,
    register_thread,
    release_asset_for_generation,
    render_stopped,
    request_stop,
    rpc_in_flight,
    track_project_rpc,
    reset_current_step,
    resume_paused,
    run_local_pipeline,
    save_run_state,
    should_resume_project,
    thread_alive,
    thread_is_current,
    unregister_thread,
    forget_project,
    wait_render_exit,
    wait_rpc_exit,
)
from end.intake import (
    MAX_MATERIALS,
    enrich_brief,
    intake_note,
    load_intake,
    merge_intake,
    new_material,
    rewrite_brief_material_tokens,
    save_intake,
)
from end.image_node import prepare_image_node, video_nodes
from end.delivery import list_deliverables
from end.locks import (
    absorb_model_output,
    apply_selection,
    copy_locks,
    corpus,
    load_style_cards,
    locked_aspect,
    locks_ready,
    pending_question,
    prepare_locks,
    read_locks,
    ready_to_write,
    style_question,
    wants_render,
    write_locks,
)
from end.prompt_gate import feed_text, project_markdown, validate_feed
from end.repair_units import choice_action, next_asset_question
from end.stage_runner import (
    _PERCENT,
    accept_pipeline,
    auto_gate_action,
    detect_only,
    escalate_auto_arm,
    escalate_auto_human_takeover,
    escalate_auto_manual_edit,
    escalate_auto_unarm,
    execute,
    initial_pipeline,
    question_message,
    ASSET_REVISE,
    STORYBOARD_KEEP,
    script_revise_question,
    storyboard_has_draft,
)
from end.soundtrack import normalize_soundtrack, project_soundtrack, soundtrack_enabled
from end.workflow_from_spec import _safe_id, task_plan
from end.task_queue import Task, TaskQueue
# Declarative gate policy (docs/gate-policy.md): interpreter + project mode.
from end import gate_policy
from end.gates import prompts_only_locks, render_allowed
from end.gate_policy import normalize_mode
# 路线包真源（config/route_packs.json）。根级零依赖模块，直接 import 的先例：
# end/gates.py:21、end/prompt_gate.py:14（tests/import_edges.py 把根级中性模块算作目标方向，
# 不算新增跨层边）。这里只用公开 API：pack_index / resolve_pack / pack_for_locks / alias_map。
import pack_resolver                    # noqa: E402

STATIC = ROOT / "front"
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8787"))
PAUSABLE_STATUSES = ("writing", "building", "rendering")
MAX_CONTENT_BYTES = 1_000_000
MAX_ASSET_IMAGE_BYTES = 8 * 1024 * 1024
MAX_CREATE_BYTES = MAX_MATERIALS * MAX_ASSET_IMAGE_BYTES + MAX_CONTENT_BYTES
# JSON-RPC bodies carry base64, which is four characters for every three bytes.
MAX_RPC_BYTES = ((MAX_CREATE_BYTES + 2) // 3) * 4 + 2_000_000
LOG_TAIL_CHARS = 16000
# writer: a queue worker is inside the script call. render: the render thread owns 出片.
# yielded: the writer stopped before 出片, so resume must start it.
_PIPELINE_HANDOFF = {}
DEBUG_FILES = {
    "skill_pack": "skill_pack.txt",
    "system_prompt": "system_prompt.txt",
    "json_shape": "json_shape.txt",
    "raw_response": "raw_response.txt",
    "raw_response_repaired": "raw_response_repaired.txt",
    "user_brief": "user_brief.txt",
    "drill_skill": "drill_skill.txt",
    "drill_response": "drill_response.txt",
    "drill_response_repaired": "drill_response_repaired.txt",
}


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def valid_id(project_id):
    return bool(project_id) and len(project_id) == 12 and all(ch in "0123456789abcdef" for ch in project_id)


def env_debug_llm():
    value = (os.environ.get("AIVIDEO_DEBUG_LLM") or "").strip().lower()
    return value in ("1", "true", "yes", "on")


def want_debug_llm(flag=False):
    return env_debug_llm() or bool(flag)


def load_spec(project_id):
    path = project_dir(project_id) / "spec.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def apply_spec_shots(spec):
    """Fill placeholder shots in memory. Does not write the spec file."""
    if not isinstance(spec, dict):
        return spec, False
    from end.board_shots import apply_storyboard_shots

    filled = apply_storyboard_shots(spec)
    if filled.get("shots") == spec.get("shots"):
        return spec, False
    return filled, True


def persist_spec_shots_for_render(project_id, spec=None):
    """Fill placeholder shots at the explicit render boundary and persist if needed."""
    spec = spec if spec is not None else load_spec(project_id)
    filled, changed = apply_spec_shots(spec)
    if not changed:
        return filled
    folder = project_dir(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "spec.json").write_text(
        json.dumps(filled, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return filled


_MEDIA_STAT_LIMIT = 200


def media_revision(project_id, video_file=""):
    """Identity of spec and output media from name, size, and mtime. Not a directory mtime."""
    folder = project_dir(project_id)
    items = []

    def add(path, rel):
        try:
            stat = path.stat()
        except OSError:
            return
        if not path.is_file():
            return
        mtime = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9))
        items.append("%s:%s:%s" % (rel, stat.st_size, mtime))

    add(folder / "spec.json", "spec.json")
    name = str(video_file or "")
    if name and name == Path(name).name:
        add(folder / "outputs" / name, "outputs/%s" % name)
    for parts in (("outputs", "images"), ("outputs", "clips")):
        directory = folder.joinpath(*parts)
        if not directory.is_dir():
            continue
        try:
            children = sorted(directory.iterdir(), key=lambda path: path.name)
        except OSError:
            continue
        # Cheap whole-directory fingerprint: any add/remove/modify beyond the
        # per-file stat limit must still change the revision (large projects).
        count = 0
        total_size = 0
        max_mtime = 0
        for path in children:
            try:
                stat = path.stat()
            except OSError:
                continue
            count += 1
            total_size += stat.st_size
            mtime = getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9))
            if mtime > max_mtime:
                max_mtime = mtime
        items.append("%s:#%d:%d:%d" % ("/".join(parts), count, total_size, max_mtime))
        for path in children[:_MEDIA_STAT_LIMIT]:
            add(path, "/".join(parts + (path.name,)))
    items.sort()
    return hashlib.sha256("\n".join(items).encode("utf-8")).hexdigest()


def compose_content_revision(project_id, project=None):
    project = project or {}
    token = project.get("content_revision") or content_revision_from_project(project)
    media = media_revision(project_id, project.get("video_file") or "")
    return hashlib.sha256(("%s:%s" % (token, media)).encode("utf-8")).hexdigest()


def _phase(project):
    return (project.get("progress") or {}).get("phase") or ""


def _public_semantic(project, spec):
    from end.script_review import public_semantic

    try:
        return public_semantic(project_dir(project["id"]), spec, project.get("brief") or "")
    except Exception as error:
        return {"script_status": "failed", "script_reason": str(error), "confirmed": False, "delivery_status": "failed"}


def prompts_ready(project):
    return bool(project) and project.get("status") == "done" and _phase(project) == "prompts_ready"


def can_reply(project):
    if not project:
        return False
    phase = _phase(project)
    if project.get("status") == "drilling":
        return phase in ("drill_wait", "aspect_wait", "lock_wait")
    if project.get("status") == "gate":
        return phase.startswith("gate_")
    return prompts_ready(project)


def normalize_debug_stop(value):
    name = str(value or "").strip().lower()
    if name in ("intent", "意图", "意图解析"):
        return "intent"
    if name in ("prompts", "prompt", "提示词"):
        return "prompts"
    if name in ("images", "image", "生图"):
        return "images"
    return ""


def project_debug_llm(project):
    if not project:
        return False
    if project.get("debug_llm"):
        return True
    progress = project.get("progress") or {}
    return bool(progress.get("debug_llm")) or progress.get("phase") in ("llm_debug", "image_debug")


def project_stops_at_intent(project):
    if not project:
        return False
    progress = project.get("progress") or {}
    if normalize_debug_stop(progress.get("debug_stop") or project.get("debug_stop")) == "intent":
        return True
    return progress.get("phase") == "intent_debug"


def project_stops_at_prompts(project):
    if not project:
        return False
    progress = project.get("progress") or {}
    if normalize_debug_stop(progress.get("debug_stop") or project.get("debug_stop")) == "prompts":
        return True
    return progress.get("phase") == "prompt_debug"


def remember(project, status, stage, progress=None):
    with project_lock(project["id"]):
        if status in ("rendering", "writing", "building") and not is_running(project["id"]):
            fresh = read_project(project["id"])
            if fresh:
                project["status"] = fresh.get("status")
                project["stage"] = fresh.get("stage")
                project["progress"] = fresh.get("progress") or project.get("progress")
                project["error"] = fresh.get("error")
                if fresh.get("tasks"):
                    project["tasks"] = fresh["tasks"]
            return
        project["updated_at"] = now()
        events = project.setdefault("events", [])
        same = events and events[-1].get("message") == stage and project.get("status") == status
        project["status"] = status
        project["stage"] = stage
        if progress:
            stored = dict(progress)
            stored.pop("project_status", None)
            prev = project.get("progress") or {}
            debug_flag = stored["debug_llm"] if "debug_llm" in stored else prev.get("debug_llm")
            if "debug_stop" in stored:
                debug_stop = normalize_debug_stop(stored.get("debug_stop"))
            else:
                debug_stop = normalize_debug_stop(prev.get("debug_stop"))
            soundtrack = stored["soundtrack"] if "soundtrack" in stored else prev.get("soundtrack")
            project["progress"] = {
                "percent": int(stored.get("percent") or prev.get("percent") or 0),
                "phase": stored.get("phase") or prev.get("phase") or "",
                "current": stored["current"] if "current" in stored else prev.get("current"),
                "total": stored["total"] if "total" in stored else prev.get("total"),
                "message": stored.get("message") or stage,
                "debug_llm": bool(debug_flag),
                "debug_stop": debug_stop,
                "soundtrack": normalize_soundtrack(soundtrack),
            }
            if "soundtrack_note" in stored:
                note = str(stored.get("soundtrack_note") or "").strip()
                if note:
                    project["progress"]["soundtrack_note"] = note
            elif prev.get("soundtrack_note"):
                project["progress"]["soundtrack_note"] = prev.get("soundtrack_note")
            if "lock_machine" in stored:
                project["progress"]["lock_machine"] = bool(stored.get("lock_machine"))
            elif prev.get("lock_machine"):
                project["progress"]["lock_machine"] = True
            if "pipeline" in stored:
                project["progress"]["pipeline"] = stored.get("pipeline") or {}
            elif prev.get("pipeline"):
                project["progress"]["pipeline"] = prev.get("pipeline")
            if "question" in stored:
                project["progress"]["question"] = stored.get("question") or None
            elif prev.get("question"):
                project["progress"]["question"] = prev.get("question")
            for key in ("prompt_diff", "retouching", "retouch_error", "video_submit_mode", "route_pack"):
                if key in stored:
                    if stored.get(key):
                        project["progress"][key] = stored.get(key)
                elif prev.get(key):
                    project["progress"][key] = prev.get(key)
            if "calls" in stored:
                calls = stored.get("calls") or []
                project["progress"]["calls"] = list(calls) if isinstance(calls, list) else []
            if status == "paused":
                paused_from = stored.get("paused_from") or prev.get("paused_from") or ""
                if paused_from:
                    project["progress"]["paused_from"] = paused_from
            task_id = stored.get("task_id")
            task_state = stored.get("task_state")
            if task_id and task_state:
                for task in project.get("tasks") or []:
                    if task.get("id") == task_id:
                        task["state"] = task_state
                        if task_state == "done":
                            task["detail"] = "已完成"
                        elif stored.get("message"):
                            task["detail"] = stored["message"]
                        break
        if not same:
            events.append({"at": project["updated_at"], "message": stage})
        write_project(project)


def load_tasks(project):
    """Fill the task list from the saved spec when older rows have none."""
    if project.get("status") == "done" and project.get("stage") == "工作流已生成，可以下载":
        project["stage"] = "提示词已写好。出片改为 MiniMax 生图 / MiniMax H3 出镜 / 本机拼接 / ffmpeg 烧字幕"
        write_project(project)
    if project.get("tasks"):
        return
    spec = load_spec(project["id"])
    if not spec:
        return
    tasks = task_plan(spec, soundtrack=project_soundtrack(project), locks=read_locks(project_dir(project["id"])))
    if not tasks:
        return
    project["tasks"] = tasks
    write_project(project)


def _storyboard_question(project):
    """Expose 补写分镜 or 补全 on the existing question. Does not write or call a model."""
    question = (project.get("progress") or {}).get("question") or None
    if not isinstance(question, dict):
        return question
    progress = project.get("progress") or {}
    pipeline = progress.get("pipeline") or {}
    if project.get("status") != "gate" or pipeline.get("passed"):
        return question
    if pipeline.get("current") != "storyboard":
        return question
    from end.storyboard_contract import COMPLETE, FILL, needs_human

    report = str(pipeline.get("report") or "")
    if not needs_human(report):
        return question
    shown = dict(question)
    folder = project_dir(project["id"])
    if report.strip() == "分镜是空的" or not storyboard_has_draft(folder):
        shown["options"] = [FILL]
    else:
        shown["options"] = [COMPLETE]
    return shown


def _shown_messages(project):
    """A failed machine check offers one revision from the report, even if an older reply still says 继续."""
    messages = [dict(item) if isinstance(item, dict) else item for item in (project.get("messages") or [])]
    progress = project.get("progress") or {}
    pipeline = progress.get("pipeline") or {}
    if project.get("status") != "gate" or pipeline.get("passed"):
        return messages
    if not messages or not isinstance(messages[-1], dict) or messages[-1].get("role") != "assistant":
        return messages
    options = list(messages[-1].get("options") or [])
    if options == ["继续"]:
        options = [ASSET_REVISE]
    from end.storyboard_contract import COMPLETE, FILL, needs_human

    report = str(pipeline.get("report") or "")
    if pipeline.get("current") == "storyboard" and needs_human(report):
        folder = project_dir(project["id"])
        if report.strip() == "分镜是空的" or not storyboard_has_draft(folder):
            options = [FILL]
        else:
            options = [COMPLETE]
    elif (
        pipeline.get("current") == "storyboard"
        and options == [ASSET_REVISE]
        and storyboard_has_draft(project_dir(project["id"]))
    ):
        options = [ASSET_REVISE, STORYBOARD_KEEP]
    if options != list(messages[-1].get("options") or []):
        messages[-1]["options"] = options
    return messages


def worker_state_fields(project_id):
    """Live End TaskQueue state. Does not start the pool as a side effect."""
    queue = _AGENT_QUEUE
    if queue is None:
        return {"worker_state": "", "worker_kind": ""}
    return queue.state_for(project_id)


def worker_queue_snapshot():
    """Every waiting or running task, so the history list can stay in sync."""
    queue = _AGENT_QUEUE
    if queue is None:
        return []
    rows = queue.snapshot()
    user = _current_session("user") if _auth_active() else None
    if user is not None:
        from end import pg_store

        allowed = pg_store.user_project_ids(user["id"])
        rows = [row for row in rows if row.get("id") in allowed]
    return rows


def attach_worker_state(view, project_id=None):
    """Copy waiting/running fields onto a project view already built for the UI."""
    view = dict(view or {})
    view.update(worker_state_fields(project_id or view.get("id")))
    return view


def menu_view(project):
    """History menu row only. Does not load clips, film, or assemble the project."""
    return attach_worker_state({
        "id": project["id"],
        "brief": project.get("brief", ""),
        "title": project.get("title") or project.get("brief", "")[:24],
        "status": project.get("status"),
        "stage": project.get("stage", ""),
        "error": project.get("error"),
        "created_at": project.get("created_at"),
        "started_at": project.get("started_at") or project.get("created_at"),
        "updated_at": project.get("updated_at"),
        "finished_at": project.get("finished_at"),
        "debug_llm": project_debug_llm(project),
        "debug_stop": normalize_debug_stop((project.get("progress") or {}).get("debug_stop")),
        "mode": project.get("mode") or gate_policy.read_mode(project_dir(project["id"])),
        "progress": attach_crew(project),
    }, project["id"])


def public_view(project):
    from end.trace import list_traces, trace_enabled

    load_tasks(project)
    folder = project_dir(project["id"])
    video_url, video_download_url = _public_film_urls(project)
    spec = load_spec(project["id"])
    assets, shots = ([], [])
    if spec:
        spec, _changed = apply_spec_shots(spec)
        from end.shot_contract import annotate_shots
        from end.workflow_from_spec import assemble_steps

        assets, shots, sources = assemble_steps(spec, locks=read_locks(folder))
        shots = annotate_shots(shots, sources, folder, project["id"])
    debug_dir = folder / "debug"
    debug_files = [
        key for key, name in DEBUG_FILES.items() if (debug_dir / name).is_file()
    ]
    debug = project_debug_llm(project)
    return attach_worker_state({
        "id": project["id"],
        "brief": project.get("brief", ""),
        "messages": _shown_messages(project),
        "can_reply": can_reply(project),
        "title": project.get("title") or project.get("brief", "")[:24],
        "status": project.get("status"),
        "stage": project.get("stage", ""),
        "script": project.get("script", ""),
        "storyboard": project.get("storyboard", ""),
        "image_prompts": project.get("image_prompts", ""),
        "assets": assets,
        "shots": shots,
        "error": project.get("error"),
        "events": project.get("events") or [],
        "tasks": project.get("tasks") or [],
        "created_at": project.get("created_at"),
        "started_at": project.get("started_at") or project.get("created_at"),
        "updated_at": project.get("updated_at"),
        "finished_at": project.get("finished_at"),
        "has_workflow": (folder / "workflow.json").is_file(),
        "has_spec": (folder / "spec.json").is_file(),
        "has_board": (folder / "board.html").is_file(),
        "feed_ready": (folder / "_内部_" / "feed.md").is_file(),
        "board_url": (
            "/media/projects/%s/board" % project["id"]
            if (folder / "board.html").is_file()
            else ""
        ),
        "has_video": bool(project.get("video_file"))
        and (folder / "outputs" / str(project.get("video_file"))).is_file(),
        "video_url": video_url,
        "video_download_url": video_download_url,
        "prompt_id": project.get("prompt_id") or "",
        "model": normalize_model(project.get("model")),
        "model_label": model_label(project.get("model")),
        "template": normalize_template(project.get("template")),
        "template_label": template_label(project.get("template")),
        "mode": project.get("mode") or gate_policy.read_mode(folder),
        "debug_llm": debug,
        "debug_stop": normalize_debug_stop((project.get("progress") or {}).get("debug_stop")),
        "debug_files": debug_files,
        "debug_trace": trace_enabled(),
        "traces": list_traces(folder),
        "nodes": video_nodes(spec, soundtrack=project_soundtrack(project)),
        "images": list_output_images(project["id"]),
        "clips": list_output_clips(project["id"]),
        "materials": public_materials(project["id"]),
        "semantic": _public_semantic(project, spec),
        "progress": attach_crew(project),
        "question": _storyboard_question(project),
        "semantic_scope": str(((project.get("progress") or {}).get("pipeline") or {}).get("semantic_scope") or ""),
        "semantic_status": str(((project.get("progress") or {}).get("pipeline") or {}).get("semantic_status") or ""),
        "delivery_semantic_review": "retired",
        "delivery_blocks_render": False,
        "generation_hold": _generation_hold(project),
        "render_recovery": "projects.render" if _explicit_render_recovery(project) else "",
        "option_effects": _option_effects(project),
        "deliverables": list_deliverables(folder),
        "content_revision": compose_content_revision(project["id"], project),
    }, project["id"])


_JOB_PROJECT = contextvars.ContextVar("aivideo_job_project", default="")
_CALL_LABEL = {
    "script": "剧本",
    "asset": "资产锁定",
    "storyboard": "分镜",
    "feed": "提示词封装",
    "seam": "分镜衔接",
    "recon": "对标",
    "qc": "独立质检",
    "board": "离线看板",
    "route": "赛道分流",
}


def _bind_job(project_id):
    return _JOB_PROJECT.set(str(project_id or ""))


def _call_label(project, calls):
    names = [item.get("name") for item in calls or []]
    if names == ["读图"]:
        return "读图"
    if names == ["旁白"]:
        return "旁白"
    current = ((project.get("progress") or {}).get("pipeline") or {}).get("current") or ""
    if current in _CALL_LABEL:
        return _CALL_LABEL[current]
    if project.get("status") == "drilling":
        return "立项锁定"
    return project.get("stage") or "写稿"


def _publish_job(snap):
    project_id = _JOB_PROJECT.get()
    if not project_id or not isinstance(snap, dict):
        return
    project = read_project(project_id)
    if project is None:
        return
    calls = []
    for item in snap.get("nodes") or []:
        if not isinstance(item, dict):
            continue
        calls.append(
            {
                "name": item.get("name") or item.get("id") or "",
                "status": item.get("status") or "",
            }
        )
    label = _call_label(project, calls)
    progress = dict(project.get("progress") or {})
    progress["calls"] = calls
    progress["message"] = job_message(label, calls)
    remember(
        project,
        project.get("status") or "writing",
        project.get("stage") or label,
        progress=progress,
    )


set_status_hook(_publish_job)


def call_drill(messages, debug_dir=None, model=None, template=None):
    return ai_drill(messages, debug_dir=debug_dir, model=model, template=template)


def call_deepseek(brief, skill_pack, debug_dir=None, model=None, template=None, trace_prompts=None):
    return ai_write(
        brief,
        skill_pack,
        debug_dir=debug_dir,
        model=model,
        template=template,
        trace_prompts=trace_prompts,
    )


def _lock_inputs(project):
    folder = project_dir(project["id"])
    brief = project.get("brief") or ""
    return folder, prepare_locks(
        read_locks(folder),
        brief,
        material_text=corpus(brief, project.get("messages")),
        has_images=bool(load_intake(folder)),
    )


def _open_question(locks, brief):
    question = pending_question(locks)
    if question and question.get("id") == "style":
        question = style_question(load_style_cards(brief))
    return question


def _ask_lock(project, question):
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    remember(
        project,
        "drilling",
        "立项锁定",
        progress={
            "percent": 0,
            "phase": "lock_wait",
            "message": (question or {}).get("reply") or "立项锁定",
            "lock_machine": True,
            "question": question,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _begin_writing(project):
    if project_stops_at_intent(project):
        project["finished_at"] = now()
        remember(
            project,
            "done",
            "Debug：已停在意图解析",
            progress={
                "percent": 100,
                "phase": "intent_debug",
                "message": "Debug：已停在意图解析。不写提示词，不生图。",
                "debug_llm": False,
                "debug_stop": "intent",
                "lock_machine": True,
                "question": None,
            },
        )
        return public_view(read_project(project["id"]) or project)
    progress = project.get("progress") or {}
    pipeline = dict(progress.get("pipeline") or {})
    if pipeline.get("accepted"):
        folder = project_dir(project["id"])
        pipeline, _action = accept_pipeline(
            pipeline,
            read_locks(folder),
            folder=folder,
            brief=project.get("brief") or "",
        )
        label = MACHINE_GATE if pipeline.get("action") == "finish" else "下一段"
        _enqueue_stage(project, pipeline, label)
        return public_view(read_project(project["id"]) or project)
    pipeline = initial_pipeline(detect_only(project.get("brief") or ""))
    remember(
        project,
        "writing",
        "赛道分流",
        progress={
            "percent": 8,
            "phase": "writing",
            "message": "赛道分流",
            "lock_machine": True,
            "pipeline": pipeline,
            "question": None,
        },
    )
    submit_agent_task(Task("write", project["id"], {"debug_llm": bool(progress.get("debug_llm"))}))
    return public_view(read_project(project["id"]) or project)


def _enqueue_script_repair(project, pipeline):
    """Semantic script revision. Not the generic full-stage rewrite."""
    remember(
        project,
        "writing",
        "剧本修订",
        progress={
            "percent": int((project.get("progress") or {}).get("percent") or 40),
            "phase": "writing",
            "message": "剧本修订",
            "lock_machine": True,
            "pipeline": pipeline,
            "question": None,
        },
    )
    submit_agent_task(Task("script_repair", project["id"], {"model": project.get("model") or ""}))


def _present_script_candidate(project, row):
    from end.script_repair import candidate_question

    reply, options = candidate_question(row)
    question = {"id": "script_candidate", "kind": "single", "reply": reply, "options": options, "cards": []}
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline["action"] = "wait"
    pipeline["current"] = "script"
    pipeline["repair"] = ""
    remember(
        project,
        "gate",
        "剧本候选",
        progress={
            "percent": 48,
            "phase": "gate_script",
            "message": reply.split("\n", 1)[0],
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _answer_script_candidate(project, body, brief):
    from end.script_repair import MAX_ATTEMPTS, load_candidate, promote_candidate

    folder = project_dir(project["id"])
    if body == "确认放行":
        # judge 拦下的候选由人工拍板采用（动作细化/情节变更都可）。显式人的决定，留痕。
        ok, reason = promote_candidate(folder, brief or project.get("brief") or "",
                                       project_id=project["id"], human_confirmed=True)
        if not ok:
            return _repeat_gate(project, reason)
        fresh = read_project(project["id"]) or project
        return _present_script_gate(fresh, force=True)
    if body == "采用这版剧本":
        ok, reason = promote_candidate(folder, brief or project.get("brief") or "", project_id=project["id"])
        if not ok:
            return _repeat_gate(project, reason)
        fresh = read_project(project["id"]) or project
        return _present_script_gate(fresh, force=True)
    if body == "再修一次":
        from end.script_repair import repair_budget_open

        if not repair_budget_open(folder, brief or project.get("brief") or ""):
            return _repeat_gate(project, "同一原稿和问题的修订已到上限，正式剧本没有改")
        pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
        pipeline["action"] = "script_repair"
        pipeline["current"] = "script"
        pipeline["repair"] = ""
        _enqueue_script_repair(project, pipeline)
        return public_view(read_project(project["id"]) or project)
    if body == "保持原稿":
        from end.script_repair import repair_budget_open

        reply = "保持原稿。正式剧本没有改。"
        options = ["根据建议修改"]
        if not repair_budget_open(folder, brief or project.get("brief") or ""):
            reply += "这一原稿和问题的模型修订次数已用完，不会因此清零。"
            saved = str((load_candidate(folder) or {}).get("rejected_text") or "").strip()
            options = ["查看未采用候选"] if saved else []
            if saved:
                reply += "未采用的候选还在，可以查看。"
        question = {
            "id": "script",
            "kind": "single",
            "reply": reply,
            "options": options,
            "cards": [],
        }
        messages = list(project.get("messages") or [])
        messages.append(question_message(question))
        project["messages"] = messages
        pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
        pipeline["action"] = "wait"
        pipeline["current"] = "script"
        pipeline["repair"] = ""
        remember(
            project,
            "gate",
            "剧本",
            progress={
                "percent": 48,
                "phase": "gate_script",
                "message": reply.split("\n", 1)[0],
                "lock_machine": True,
                "pipeline": pipeline,
                "question": question,
            },
        )
        return public_view(read_project(project["id"]) or project)
    return _repeat_gate(project, "这一步只接受采用候选或保持原稿")


def run_script_repair(project_id):
    """Semantic repair entry. It stores a candidate and does not render."""
    from end.script_repair import default_complete, run_script_repair as propose

    project = read_project(project_id)
    if project is None:
        return
    folder = project_dir(project_id)
    try:
        row = propose(
            folder,
            project.get("brief") or "",
            default_complete(project.get("model") or ""),
            model=project.get("model") or "",
        )
    except Exception as error:
        fail_project(project_id, error)
        return
    fresh = read_project(project_id) or project
    _present_script_candidate(fresh, row)


def _enqueue_stage(project, pipeline, label):
    progress = project.get("progress") or {}
    remember(
        project,
        "writing",
        label,
        progress={
            "percent": int(progress.get("percent") or 12),
            "phase": "writing",
            "message": label,
            "lock_machine": True,
            "pipeline": pipeline,
            "question": None,
        },
    )
    submit_agent_task(Task("write", project["id"], {"debug_llm": bool(progress.get("debug_llm"))}))


def run_lock_turn(project_id):
    project = read_project(project_id)
    if project is None:
        return
    # Read-modify-write of locks.json must be serialized with other lock writers.
    with project_lock(project_id):
        folder, locks = _lock_inputs(project)
        write_locks(folder, locks)
        if not ready_to_write(locks):
            _ask_lock(project, _open_question(locks, project.get("brief") or ""))
            return
        _begin_writing(project)


def answer_lock(project, text):
    # A double-clicked answer must not interleave read-modify-write on locks.json.
    with project_lock(project["id"]):
        folder, locks = _lock_inputs(project)
        question = (project.get("progress") or {}).get("question") or pending_question(locks)
        if question and question.get("id") == "style" and not question.get("cards"):
            question = style_question(load_style_cards(project.get("brief") or ""))
        brief = project.get("brief") or ""
        if (question or {}).get("id") in ("model", "reference_mode"):
            updated = copy_locks(locks)
            # 兼容写入，不是路线判据：锁机页面从不问模型，闸门侧仍按 legacy 锁值查路线包。
            # 真源已是 config/route_packs.json（pack_resolver.pack_for_locks）——
            # P2 后续才把 locks.route.pack 落盘（本轮不动 locks 的结构），届时这一行随
            # 判据一起退场。所有闸门判据现在都读包 caps，不再比较这个名字。
            # P3-C：这里不再无条件写死默认锁值，改成「立项选定那条包的旧锁值」；没选定才落
            # 默认包翻出来的那一格（现网 = h3，与改造前逐位相同）。
            pack_value = _project_route_lock_value(project, locks)
            picked = _reference_mode_pick(question, text) if (question or {}).get("id") == "reference_mode" else ""
            if pack_value == "2.5" and not picked:
                # 2.5 档的参考模式在 locks.py 里仍是必填锁（pending_question 的 model=="2.5" 分支），
                # 而这一格默认要落 auto（空串）。两者凑一起会让这道锁原地重问、项目卡死，
                # 所以没拿到合法选项时整格回默认路线。**后端收尾项**：把参考模式从必填锁里摘掉
                # （它不是模型档位，是每次生成的取舍——AI/qwen_api/video.py:347-348 全局互斥），
                # 摘掉后这条 if 连同下一行的回落一起删。
                pack_value = ""
            updated["model"] = pack_value or default_model_lock_value()
            # 参考模式：默认 auto（空串 = 由段缝账与素材决定），用户真在这道锁上选了才落值。
            # 页面侧同步不再把它当必填展示（front/app.js 的 AUTO_LOCK_QUESTIONS）；
            # 契约见 miniprogram/docs/CONTRACT.md §3.5。
            updated["reference_mode"] = picked if pack_value == "2.5" else ""
            error = ""
        else:
            updated, error = apply_selection(
                locks, question, text, cards=(question or {}).get("cards"), brief=brief
            )
        if error:
            refused = dict(question or {})
            refused["reply"] = error
            return _ask_lock(project, refused)
        updated = prepare_locks(
            updated,
            brief,
            material_text=corpus(brief, project.get("messages")),
            has_images=bool(load_intake(folder)),
        )
        write_locks(folder, updated)
        absorb_model_output(folder, {"ignored": True})
        project = read_project(project["id"]) or project
        if not ready_to_write(updated):
            return _ask_lock(project, _open_question(updated, brief))
        return _begin_writing(project)


def _ask_script_revise(project, pipeline):
    question = script_revise_question()
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    remember(
        project,
        "gate",
        "剧本门",
        progress={
            "percent": int((project.get("progress") or {}).get("percent") or 20),
            "phase": "gate_script",
            "message": "选一个改法",
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _asset_text(project):
    path = project_dir(project["id"]) / "_内部_" / "assets.md"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def _ask_asset_choice(project, pipeline, question):
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    pipeline = dict(pipeline or {})
    pipeline["action"] = "wait"
    remember(
        project,
        "gate",
        "资产门",
        progress={
            "percent": int((project.get("progress") or {}).get("percent") or 40),
            "phase": "gate_asset",
            "message": "选一个改法",
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _take_asset_choice(project, pipeline, body, question):
    picked = choice_action(body)
    options = list((question or {}).get("options") or [])
    if picked is None or body not in options:
        return _ask_asset_choice(project, pipeline, question)
    choices = dict(pipeline.get("repair_choices") or {})
    choices[str(question.get("unit_id") or "")] = picked
    pipeline = dict(pipeline or {})
    pipeline["repair_choices"] = choices
    nxt = next_asset_question(_asset_text(project), choices)
    if nxt:
        return _ask_asset_choice(project, pipeline, nxt)
    pipeline["action"] = "rewrite"
    pipeline["repair_round"] = True
    pipeline["repair"] = pipeline.get("report") or pipeline.get("repair") or "按块修补"
    _enqueue_stage(project, pipeline, "资产门")
    return public_view(read_project(project["id"]) or project)


def _repeat_gate(project, reason):
    """Show the current gate again. Does not delete drafts or media."""
    progress = dict(project.get("progress") or {})
    question = dict(progress.get("question") or {})
    reply = str(reason or "还不能继续")
    if question.get("reply"):
        reply = reply + "\n" + question["reply"]
    question["reply"] = reply
    message = question_message(question)
    messages = list(project.get("messages") or [])
    messages.append(message)
    project["messages"] = messages
    progress["question"] = question
    progress["message"] = reply.split("\n", 1)[0]
    phase = progress.get("phase") or "gate_script"
    if not str(phase).startswith("gate_"):
        phase = "gate_script"
    progress["phase"] = phase
    remember(project, "gate", project.get("stage") or "停在门上", progress=progress)
    return public_view(read_project(project["id"]) or project)


def _present_script_gate(project, force=False):
    """Format gate plus semantic review. The script text is not rewritten."""
    from end.script_review import apply_script_review_gate
    from end.stage_runner import gate_result

    project = read_project(project["id"]) or project
    folder = project_dir(project["id"])
    spec = load_spec(project["id"]) or {}
    text = str(spec.get("script") or project.get("script") or "").strip()
    script_path = folder / "_内部_" / "剧本.md"
    if text and not script_path.is_file():
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(text + "\n", encoding="utf-8")
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline.setdefault("only", "")
    pipeline.setdefault("accepted", [])
    pipeline["current"] = "script"
    pipeline["action"] = "wait"
    pipeline["passed"] = True
    outcome = gate_result("script", True, "", pipeline)
    outcome = apply_script_review_gate(
        folder,
        spec,
        read_locks(folder),
        project.get("brief") or "",
        outcome,
        force=force,
    )
    previous = project.get("progress") or {}
    outcome["progress"]["lock_machine"] = True
    outcome["progress"]["pipeline"]["semantic_scope"] = "script"
    if previous.get("debug_stop"):
        outcome["progress"]["debug_stop"] = previous.get("debug_stop")
    outcome["progress"]["debug_llm"] = bool(previous.get("debug_llm"))
    _settle_writer_outcome(project, outcome)
    return read_project(project["id"]) or project


def _hold_technical(project, decision):
    """Stop an explicit render on a file or prompt check. No semantic model and no new render."""
    from end.script_review import public_semantic

    project = read_project(project["id"]) or project
    folder = project_dir(project["id"])
    owner = decision.get("owner") or "feed"
    if owner not in ("script", "asset", "storyboard", "feed"):
        owner = "feed"
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline.pop("semantic_scope", None)
    pipeline["current"] = owner
    pipeline["action"] = "wait"
    pipeline["passed"] = False
    pipeline["retry_write"] = False
    pipeline["check"] = "machine"
    pipeline["generation_hold"] = "technical"
    pipeline["semantic_status"] = "failed"
    pipeline["semantic_owner"] = owner
    pipeline["report"] = decision.get("reason") or ""
    pipeline["repair"] = pipeline["report"]
    # 前缀必须按"停在哪一步"分三类，混成一句就会把人指去错误的方向：
    #   · `packing_escalate` —— 分镜里有一镜超上限、封装层无处下刀。这是**结构问题**，
    #     说成"技术校验没过"，用户就会点「根据建议修改」（那是封装层返修），而该改的是 P3 镜头表。
    #   · `clip_duration` —— 已经提交、也下载回来了，才发现秒数不对。**钱已经花了**，
    #     说"没有继续出图"会让人以为重试能解决，而重试只会再拿到同一个秒数。
    #   · 其余 —— 出图前的文件/提示词校验失败，确实还没花出片的钱。
    if decision.get("packing_escalate"):
        reply = str(decision.get("reason") or "").strip() or "单元划分退回 P3 分镜。"
    elif decision.get("clip_duration"):
        reply = ("成片秒数对账没过：这一发已经提交并下载回来了，钱已花，"
                 "问题在秒数而不是参数格式。\n" + (decision.get("reason") or ""))
    else:
        reply = ("出图前的技术校验没过。没有调用出片语义审查，也没有继续出图。\n"
                 + (decision.get("reason") or ""))
    options = ["根据建议修改"]
    question = {"id": owner, "kind": "single", "reply": reply, "options": options, "cards": []}
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    project["finished_at"] = None
    project["error"] = None
    progress = dict(project.get("progress") or {})
    progress.pop("semantic_scope", None)
    remember(
        project,
        "gate",
        "技术校验",
        progress={
            "percent": int(progress.get("percent") or 80),
            "phase": "gate_machine",
            "message": reply.split("\n", 1)[0],
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
            "semantic": public_semantic(folder, load_spec(project["id"]), project.get("brief") or ""),
        },
    )
    if decision.get("packing_escalate"):
        # 退回已经落进文案与闸门，这一格只补后面那一跳：**改完自动接着跑**。
        # 这一跳坏了绝不能反过来影响停点本身——闸门与那句人话文案已经写完了。
        try:
            _auto_continue_escalate(project, folder, decision.get("packing_escalate") or {})
        except Exception:                    # noqa: BLE001 - 停点优先，续跑失败就退回"等人点"
            pass
    return public_view(read_project(project["id"]) or project)


def _auto_continue_escalate(project, folder, route):
    """``escalate`` 退回 P3 之后自动续跑那一跳（判定与留痕在 ``end/stage_runner.py``）。

    这一跳只排 **一个 write task**：跑退回目标那一轮（分镜 / 封装稿），后面 asset→feed→seam
    由既有自动链一路带到 ``prompts_ready``。出片这一步**一次都不发** —— 既不动"已计费的
    提交不重试"这条纪律，也不需要谁来再点一次「出片」；要出片，仍然是人点 ``projects.render``。

    不自动的四种情况（暂停 / 人工改过 / 预算用满 / 失败集合变了）由
    ``escalate_auto_arm`` 判，判完把原因落到 ``run_state.packing_escalate_auto``，
    项目状态一字不改（仍旧停在 ``action=wait`` 等人），所以"没自己动"也可回答。
    """
    project_id = project["id"]
    if project.get("status") in ("writing", "building", "rendering"):
        blocked = "busy"                     # 已经有线程在跑：不插队，不排第二个 task
    elif project.get("status") == "paused" or render_stopped(project_id) or not is_running(project_id):
        blocked = "paused"                   # 用户显式暂停 / 已叫停
    else:
        blocked = ""
    plan = escalate_auto_arm(project, folder, read_locks(folder), route, blocked=blocked)
    if not plan.get("auto"):
        return plan
    fresh = read_project(project_id) or project
    stage = plan.get("stage") or "storyboard"
    pipeline = dict((fresh.get("progress") or {}).get("pipeline") or {})
    pipeline["current"] = stage
    pipeline["action"] = "rewrite"
    pipeline["passed"] = False
    pipeline["check"] = ""
    pipeline["retry_write"] = False
    pipeline["repairs"] = 0
    pipeline["auto_retries"] = 0
    pipeline["machine_repairs"] = 0
    pipeline.pop("worker_exhausted", None)
    # 停点标记要跟着撤：这一轮不再是"等你处理的失败"，而是"系统自己接着跑"。
    pipeline.pop("generation_hold", None)
    pipeline["report"] = str(route.get("reason") or pipeline.get("report") or "")
    pipeline["repair"] = pipeline["report"]
    pipeline["escalate_auto"] = {
        "seq": int(plan.get("seq") or 0),
        "budget": int(plan.get("budget") or 0),
        "budget_key": str(plan.get("budget_key") or ""),
        "at": now(),
        "fingerprint": str(route.get("fingerprint") or ""),
        "basis": [[item.get("scope") or "", "/".join(item.get("shots") or [])]
                  for item in (route.get("items") or [])[:6] if isinstance(item, dict)],
    }
    label = "%s（自动续跑 %d/%d）" % (
        _AUTO_LABEL.get(stage, "退回的那一段"), int(plan.get("seq") or 0), int(plan.get("budget") or 0))
    # 排队之前先把 writer 那一侧要用的模块引一遍。主线程这时还在 ``public_view`` 里做惰性
    # import，两个线程同时**首次**导入同一批模块会撞 CPython 的 per-module import lock
    # （实测 ``_DeadlockError: Agents.workers.feed.wan_format`` —— 整条自动链在第一轮就炸，
    # 项目停在分镜门上，看起来倒像"自动续跑没生效"）。不是新跨层边：这两条在
    # ``tests/import_baseline.json`` 里早就有（end → Agents.workers.*）。
    import Agents.workers.feed                # noqa: F401  预热
    import Agents.workers.storyboard          # noqa: F401  预热
    try:
        _enqueue_stage(fresh, pipeline, label)
    except Exception as error:                # noqa: BLE001 - 排不上队就把刚才那一轮退回去
        escalate_auto_unarm(folder, "%s: %s" % (type(error).__name__, error))
        return dict(plan, auto=False, reason="queue_failed")
    return plan


def _pipeline_of(project, pipeline=None):
    if pipeline is not None:
        return pipeline
    return (project.get("progress") or {}).get("pipeline") or {}


def _retired_delivery_gate(project, pipeline=None):
    pipeline = _pipeline_of(project, pipeline)
    scope = str(pipeline.get("semantic_scope") or (project.get("progress") or {}).get("semantic_scope") or "")
    if scope != "delivery":
        return False
    if str(pipeline.get("check") or "") == "machine":
        return False
    if (project.get("progress") or {}).get("phase") == "gate_machine":
        return False
    if str(pipeline.get("generation_hold") or "") == "technical":
        return False
    return project.get("status") == "gate"


def _technical_generation_hold(project, pipeline=None):
    pipeline = _pipeline_of(project, pipeline)
    if project.get("status") != "gate":
        return False
    return str(pipeline.get("generation_hold") or "") == "technical"


def _generation_hold(project):
    if _technical_generation_hold(project):
        return "technical"
    return ""


def _explicit_render_recovery(project):
    return _retired_delivery_gate(project) or _technical_generation_hold(project)


def _message_options(project):
    labels = []
    for message in project.get("messages") or []:
        if not isinstance(message, dict):
            continue
        for option in message.get("options") or []:
            text = " ".join(str(option or "").split())
            if text and text not in labels:
                labels.append(text)
    question = (project.get("progress") or {}).get("question") or {}
    if isinstance(question, dict):
        for option in question.get("options") or []:
            text = " ".join(str(option or "").split())
            if text and text not in labels:
                labels.append(text)
    return labels


def _option_effects(project):
    reject = {
        "effect": "reject",
        "reason": "delivery_review_retired",
        "render": False,
        "recovery": "projects.render",
    }
    if _retired_delivery_gate(project):
        effects = {}
        for label in _message_options(project) + ["再审一次", "接受可疑项并出片", "根据建议修改", "继续", "接受", "确认"]:
            effects.setdefault(label, dict(reject))
        effects["*"] = dict(reject)
        return effects
    pipeline = _pipeline_of(project)
    scope = str(pipeline.get("semantic_scope") or (project.get("progress") or {}).get("semantic_scope") or "")
    if _technical_generation_hold(project):
        return {
            "再审一次": {
                "effect": "reject",
                "reason": "technical_hold",
                "render": False,
                "recovery": "projects.render",
            },
            "接受可疑项并出片": dict(reject),
            "根据建议修改": {"effect": "technical_rewrite", "render": False},
        }
    if project.get("status") == "gate" and (
        str(pipeline.get("check") or "") == "machine"
        or (project.get("progress") or {}).get("phase") == "gate_machine"
    ):
        effects = {"根据建议修改": {"effect": "technical_rewrite", "render": False}}
        if scope == "delivery":
            effects["再审一次"] = dict(reject)
            effects["接受可疑项并出片"] = dict(reject)
        return effects
    return {}


def _reject_retired_delivery(project, label):
    raise RpcError(
        409,
        "出图前的语义审查已经取消。「%s」不会再审，也不会出图。要生成请明确调用 projects.render。" % label,
        {
            "reason": "delivery_review_retired",
            "semantic_scope": "delivery",
            "render": False,
            "recovery": "projects.render",
            "option": label,
        },
    )


def _rereview_semantic(project, pipeline):
    scope = str((pipeline or {}).get("semantic_scope") or (project.get("progress") or {}).get("semantic_scope") or "script")
    if scope == "delivery":
        return _reject_retired_delivery(project, "再审一次")
    from end.script_review import content_hash, script_is_settled, story_context
    from end.script_repair import official_script

    folder = project_dir(project["id"])
    official = official_script(folder)
    if official and script_is_settled(folder, content_hash(official), content_hash(story_context(folder, project.get("brief") or ""))):
        return _repeat_gate(project, "正文和原要求没变，不再审这一稿。")
    return _present_script_gate(project, force=True)


def answer_gate(project, text):
    progress = project.get("progress") or {}
    pipeline = dict(progress.get("pipeline") or {})
    current = pipeline.get("current") or ""
    body = " ".join(str(text or "").split())
    passed = bool(pipeline.get("passed"))
    question = progress.get("question") or {}
    if _retired_delivery_gate(project, pipeline):
        return _reject_retired_delivery(project, body)
    if str(pipeline.get("generation_hold") or "") == "technical":
        # 人工在这道退回门上答了一次（自己改稿、或点了「根据建议修改」）：这条退回 episode
        # 就此归人工——账上"依据哪一批失败"清掉，下一次再退回可以重新自动一轮。
        # 总次数 ``used`` 不清零：人工接手不给项目加自动轮次（判定在 end/stage_runner.py）。
        escalate_auto_human_takeover(project_dir(project["id"]), "人工答了这道退回门")
    if question.get("id") == "script_revise" and body not in ("继续", "接受", "确认"):
        note = "" if body == "其他" else body
        if not note:
            return _ask_script_revise(project, pipeline)
        pipeline["revise_note"] = note
        pipeline["action"] = "rewrite"
        pipeline["current"] = "script"
        pipeline["repairs"] = 0
        pipeline["auto_retries"] = 0
        _enqueue_stage(project, pipeline, "剧本")
        return public_view(read_project(project["id"]) or project)
    folder = project_dir(project["id"])
    brief = project.get("brief") or ""
    if body == "查看未采用候选":
        from end.script_repair import load_candidate

        return _present_script_candidate(project, load_candidate(folder))
    if body == "再审一次":
        if _retired_delivery_gate(project, pipeline):
            return _reject_retired_delivery(project, "再审一次")
        if _technical_generation_hold(project, pipeline):
            raise RpcError(
                409,
                "这是技术校验停点。「再审一次」不会调用语义审查，也不会出图。",
                {"reason": "technical_hold", "render": False, "technical": True, "recovery": "projects.render", "option": "再审一次"},
            )
        return _rereview_semantic(project, pipeline)
    explicit_script_accept = False
    if body == "接受可疑项并继续" and current == "script":
        from end.script_review import confirm_script

        ok, reason = confirm_script(folder, accept_suspects=True, brief=brief)
        if not ok:
            return _repeat_gate(project, reason)
        explicit_script_accept = True
        body = "继续"
        passed = True
    if (
        body == ASSET_REVISE
        and current == "script"
        and pipeline.get("semantic_scope") == "script"
        and pipeline.get("semantic_status") in ("suspect", "blocked", "failed")
    ):
        from end.script_review import load_reviews, save_reviews

        state = load_reviews(folder)
        state.pop("confirmed_script_hash", None)
        state.pop("confirmed_context_hash", None)
        row = dict(state.get("script") or {})
        for key in ("accepted_suspects", "accepted_by", "accepted_script_hash", "accepted_context_hash"):
            row.pop(key, None)
        if row:
            state["script"] = row
        from end.script_repair import repair_budget_open

        if not str(brief or "").strip():
            return _repeat_gate(project, "缺少创作要求，不能判断主旨，需要人工确认")
        if not repair_budget_open(folder, brief):
            return _repeat_gate(project, "同一原稿和问题的修订已到上限。正式剧本没有改。")
        save_reviews(folder, state)
        pipeline["passed"] = False
        pipeline["action"] = "script_repair"
        pipeline["current"] = "script"
        pipeline["retry_write"] = False
        pipeline["repairs"] = 0
        pipeline["auto_retries"] = 0
        pipeline["machine_repairs"] = 0
        pipeline["report"] = str(pipeline.get("report") or (question.get("reply") if isinstance(question, dict) else "") or "")
        pipeline["repair"] = ""
        _enqueue_script_repair(project, pipeline)
        return public_view(read_project(project["id"]) or project)
    if question.get("id") == "script_candidate":
        return _answer_script_candidate(project, body, brief)
    if body == "接受可疑项并出片":
        return _reject_retired_delivery(project, "接受可疑项并出片")
    if body == ASSET_REVISE and _retired_delivery_gate(project, pipeline):
        return _reject_retired_delivery(project, ASSET_REVISE)
    if question.get("id") == "asset_repair_choice":
        return _take_asset_choice(project, pipeline, body, question)
    if body == "精修" and current == "script" and passed:
        pipeline["action"] = "wait"
        return _ask_script_revise(project, pipeline)
    from end.storyboard_contract import needs_human

    if (
        current == "storyboard"
        and not passed
        and body in ("补写分镜", "补全", ASSET_REVISE)
        and needs_human(str(pipeline.get("report") or ""))
    ):
        report = str(pipeline.get("report") or "")
        named = bool(re.search(r"S\d+\s*缺", report))
        pipeline["retry_write"] = False
        pipeline["repairs"] = 0
        pipeline["auto_retries"] = 0
        pipeline["machine_repairs"] = 0
        pipeline.pop("worker_exhausted", None)
        if named and body in ("补全", ASSET_REVISE):
            pipeline["action"] = "rewrite"
            pipeline["passed"] = False
            pipeline["repair"] = report
            pipeline["report"] = report
            _enqueue_stage(project, pipeline, "补全分镜")
            return public_view(read_project(project["id"]) or project)
        pipeline["action"] = "write"
        pipeline["passed"] = True
        pipeline["repair"] = ""
        pipeline["report"] = ""
        _enqueue_stage(project, pipeline, body if body in ("补写分镜", "补全") else "补写分镜")
        return public_view(read_project(project["id"]) or project)
    if body == ASSET_REVISE and (passed or not current):
        question = progress.get("question") or {}
        if question:
            messages = list(project.get("messages") or [])
            messages.append(question_message(question))
            project["messages"] = messages
            write_project(project)
        return public_view(read_project(project["id"]) or project)
    if body not in ("继续", "接受", "确认", ASSET_REVISE, STORYBOARD_KEEP):
        question = progress.get("question") or {}
        if question:
            messages = list(project.get("messages") or [])
            messages.append(question_message(question))
            project["messages"] = messages
            write_project(project)
        return public_view(read_project(project["id"]) or project)
    report_text = str(pipeline.get("report") or pipeline.get("repair") or "")
    if not passed and (
        "文件不存在" in report_text
        or "资产稿是空的" in report_text
        or "资产提示词是空的" in report_text
        or report_says_empty_draft(report_text)
        or "预演故事板是空的" in report_text
    ):
        # Missing assets.md cannot be figure-repaired; rewrite the whole stage.
        pipeline["retry_write"] = True
    if not passed and pipeline.get("retry_write"):
        pipeline["action"] = "write"
        pipeline["retry_write"] = False
        pipeline["passed"] = True
        pipeline["repair"] = ""
        pipeline["report"] = ""
        pipeline["repairs"] = 0
        pipeline["auto_retries"] = 0
        pipeline["machine_repairs"] = 0
        _enqueue_stage(project, pipeline, project.get("stage") or "再写这一段")
        return public_view(read_project(project["id"]) or project)
    if body == STORYBOARD_KEEP and current == "storyboard" and not passed:
        folder = project_dir(project["id"])
        if not storyboard_has_draft(folder):
            question = progress.get("question") or {}
            if question:
                messages = list(project.get("messages") or [])
                messages.append(question_message(question))
                project["messages"] = messages
                write_project(project)
            return public_view(read_project(project["id"]) or project)
        pipeline["passed"] = True
        pipeline["repair"] = ""
        pipeline["report"] = ""
        passed = True
    if not passed:
        pipeline["repairs"] = 0
        pipeline["auto_retries"] = 0
        pipeline["machine_repairs"] = 0
        pipeline.pop("repair_choices", None)
        pipeline.pop("repair_round", None)
        pipeline["action"] = "rewrite"
        pipeline["repair"] = pipeline.get("report") or pipeline.get("repair") or ""
        _enqueue_stage(project, pipeline, project.get("stage") or "重写这一段")
        return public_view(read_project(project["id"]) or project)
    folder, locks = _lock_inputs(project)
    if (
        current == "script"
        and pipeline.get("semantic_scope") == "script"
        and pipeline.get("semantic_status") == "suspect"
        and body in ("继续", "接受", "确认")
        and not explicit_script_accept
    ):
        return _repeat_gate(project, "有可疑项。普通继续不能代替「接受可疑项并继续」。")
    if current == "script" and passed and body in ("继续", "接受", "确认") and not explicit_script_accept:
        from end.script_review import confirm_script

        ok, reason = confirm_script(folder, accept_suspects=False, brief=brief)
        if not ok:
            return _repeat_gate(project, reason)
    if current == "recon":
        locks["intel_confirmed"] = True
        locks = prepare_locks(
            locks,
            project.get("brief") or "",
            material_text=corpus(project.get("brief") or "", project.get("messages")),
            has_images=bool(load_intake(folder)),
        )
        write_locks(folder, locks)
        accepted = list(pipeline.get("accepted") or [])
        if current not in accepted:
            accepted.append(current)
        pipeline["accepted"] = accepted
        pipeline["action"] = "wait"
        progress["pipeline"] = pipeline
        if not ready_to_write(locks):
            project = read_project(project["id"]) or project
            project["progress"] = progress
            return _ask_lock(project, _open_question(locks, project.get("brief") or ""))
    pipeline, _action = accept_pipeline(pipeline, locks, folder=folder, brief=brief)
    if pipeline.get("action") == "wait" and pipeline.get("current") == "script":
        return _repeat_gate(project, pipeline.get("report") or "剧本还不能进入下游")
    label = MACHINE_GATE if pipeline.get("action") == "finish" else "下一段"
    _enqueue_stage(project, pipeline, label)
    return public_view(read_project(project["id"]) or project)


_AUTO_LABEL = {
    "recon": "对标情报",
    "script": "剧本",
    "asset": "资产锁定",
    "storyboard": "分镜",
    "feed": "提示词封装",
    "seam": "分镜衔接",
}
_AUTO_CHAIN_LIMIT = 24


def _mark_writing(project, pipeline, label):
    previous = project.get("progress") or {}
    progress = {
        "percent": _PERCENT.get(pipeline.get("current") or "", int(previous.get("percent") or 12)),
        "phase": "writing",
        "message": label,
        "lock_machine": True,
        "pipeline": pipeline,
        "question": None,
        "debug_llm": bool(previous.get("debug_llm")),
        "debug_stop": previous.get("debug_stop") or "",
    }
    remember(project, "writing", label, progress=progress)
    return read_project(project["id"]) or project


def _settle_writer_outcome(project, outcome):
    project = read_project(project["id"]) or project
    folder = project_dir(project["id"])
    if outcome.get("terminal") == "ready":
        if prompts_only_locks(read_locks(folder)):      # 路线包 caps.render_allowed（空锁值同旧口径）
            note = "提示词已就绪。Seedance 只交付提示词。"
        else:
            note = "提示词已就绪。要出图出片，点按钮或发送「出图」。"
        messages = list(project.get("messages") or [])
        messages.append({"role": "assistant", "content": note})
        project["messages"] = messages
        write_project(project)
        if project_stops_at_prompts(project):
            finish_prompt_debug(project)
            return
        finish_prompts_ready(project)
        return
    if outcome.get("message"):
        messages = list(project.get("messages") or [])
        messages.append(outcome["message"])
        project["messages"] = messages
    progress = dict(outcome.get("progress") or {})
    progress["lock_machine"] = True
    remember(
        project,
        outcome.get("status") or "gate",
        outcome.get("stage") or "停在门上",
        progress=progress,
    )


_DRAFT_NAME = {"asset": "assets.md", "storyboard": "分镜.md", "feed": "feed.md"}
_SPEC_FIELD = {"asset": "image_prompts", "storyboard": "storyboard", "feed": "feed"}


def _draft_path(folder, stage):
    name = _DRAFT_NAME.get(stage)
    if not name:
        return None
    return Path(folder) / "_内部_" / name


def _sync_spec_field(folder, stage, text):
    key = _SPEC_FIELD.get(stage)
    path = Path(folder) / "spec.json"
    if not key or not path.is_file():
        return
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(spec, dict):
        return
    spec[key] = str(text or "").strip()
    path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")


def _recheck_after_rules(folder, locks, pipeline, path, title):
    stage = str(pipeline.get("current") or "")
    if str(pipeline.get("check") or "") == "machine" and stage == "feed":
        from end.stage_runner import check_feed

        code, report = check_feed(
            path,
            (locks or {}).get("model"),
            (locks or {}).get("material_mode") or "M1",
            (locks or {}).get("track") or "1",
        )
        return code == 0, report or ""
    from end.stage_runner import check_stage

    return check_stage(folder, stage, locks, title or "")


def _rule_repair(project, folder, locks, pipeline):
    """Apply matching rules and re-check. None when no rule changed the draft.

    A rule that clears the failure does not increment ``repairs``. A rule that
    leaves a failure updates the report and still leaves the AI attempt unused.
    """
    stage = str(pipeline.get("current") or "")
    if stage not in _DRAFT_NAME or pipeline.get("passed"):
        return None
    report = str(pipeline.get("report") or pipeline.get("repair") or "")
    path = _draft_path(folder, stage)
    if path is None or not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    from end.repair_rules import run_rules

    updated, applied = run_rules(
        stage,
        report,
        text,
        {"folder": str(folder), "locks": locks or {}, "stage": stage, "report": report},
    )
    if not applied:
        return None
    body = updated if updated.endswith("\n") else updated + "\n"
    path.write_text(body, encoding="utf-8")
    _sync_spec_field(folder, stage, body)
    pipeline = dict(pipeline)
    pipeline["rule_repairs"] = int(pipeline.get("rule_repairs") or 0) + len(applied)
    passed, new_report = _recheck_after_rules(folder, locks, pipeline, path, project.get("title") or "")
    if passed:
        pipeline["passed"] = True
        pipeline["report"] = ""
        pipeline["repair"] = ""
        pipeline["check"] = ""
        return pipeline
    pipeline["passed"] = False
    pipeline["report"] = new_report or report
    pipeline["repair"] = pipeline["report"]
    return pipeline


def _follow_auto_gate(project, folder, locks, outcome):
    """Chain the next write for automatic stages. None leaves the human gate in place.

    A human acceptance (按稿继续, ``human_release``) queues one write task. That
    task auto-chains the intermediate stages (asset/storyboard/feed/seam) all the
    way to prompts_ready without another 「继续」 click, matching the script-gate
    「继续」 main path. It still stops on a failed or needs-human gate
    (``action == "stop"``), inside the existing repair budget. Render stays a
    separate projects.render step; the chain never starts it.
    """
    action = auto_gate_action(outcome)
    pipeline = dict(((outcome.get("progress") or {}).get("pipeline")) or {})
    if pipeline.get("human_release"):
        pipeline.pop("human_release", None)
        progress = dict(outcome.get("progress") or {})
        progress["pipeline"] = pipeline
        outcome["progress"] = progress
        if action == "stop":
            return None
        # 按稿继续（human_release）后，资产/分镜/封装/衔接等中间阶段全自动推进到
        # 出片前（prompts_ready），不再逐阶段停「继续」；与剧本门「继续」主路径一致。
        # 仅失败/需人工（action == "stop"）才停。advance 落到下方继续自动链。
    if action == "stop":
        return None
    current = str(pipeline.get("current") or "")
    if action == "retry_write":
        pipeline["auto_retries"] = int(pipeline.get("auto_retries") or 0) + 1
        pipeline["action"] = "write"
        pipeline["retry_write"] = False
        pipeline["passed"] = True
        pipeline["repair"] = ""
        pipeline["report"] = ""
        pipeline["check"] = ""
        pipeline["repairs"] = 0
        return _mark_writing(project, pipeline, _AUTO_LABEL.get(current, "再写这一段"))
    if action == "rewrite":
        ruled = _rule_repair(project, folder, locks, pipeline)
        if ruled is not None:
            pipeline = ruled
            if ruled.get("passed"):
                action = "advance"
        if action == "rewrite":
            if str(pipeline.get("check") or "") == "machine":
                pipeline["machine_repairs"] = int(pipeline.get("machine_repairs") or 0) + 1
                pipeline["repairs"] = 0
            pipeline["action"] = "rewrite"
            pipeline["repair"] = pipeline.get("report") or pipeline.get("repair") or ""
            pipeline["check"] = ""
            pipeline["retry_write"] = False
            pipeline.pop("repair_choices", None)
            pipeline.pop("repair_round", None)
            return _mark_writing(project, pipeline, _AUTO_LABEL.get(current, "重写这一段"))
    if current == "recon":
        locks = copy_locks(locks)
        locks["intel_confirmed"] = True
        brief = project.get("brief") or ""
        locks = prepare_locks(
            locks,
            brief,
            material_text=corpus(brief, project.get("messages")),
            has_images=bool(load_intake(folder)),
        )
        write_locks(folder, locks)
        accepted = list(pipeline.get("accepted") or [])
        if current not in accepted:
            accepted.append(current)
        pipeline["accepted"] = accepted
        pipeline["passed"] = True
        pipeline["current"] = current
        if not ready_to_write(locks):
            progress = dict(project.get("progress") or {})
            progress["pipeline"] = pipeline
            progress["lock_machine"] = True
            project = read_project(project["id"]) or project
            project["progress"] = progress
            _ask_lock(project, _open_question(locks, brief))
            return "lock"
        messages = list(project.get("messages") or [])
        messages.append({"role": "assistant", "content": "对标情报已确认，开始写剧本。"})
        project["messages"] = messages
    pipeline, step = accept_pipeline(pipeline, locks, folder=folder, brief=project.get("brief") or "")
    if step == "wait":
        return None
    label = MACHINE_GATE if step == "finish" else _AUTO_LABEL.get(pipeline.get("current") or "", "下一段")
    return _mark_writing(project, pipeline, label)


def run_project_gated(project_id, debug_llm=False):
    register_thread(project_id)
    with project_lock(project_id):
        _PIPELINE_HANDOFF[project_id] = "writer"
    try:
        project = read_project(project_id)
        if project is None or not is_running(project_id) or render_stopped(project_id):
            return
        outcome = None
        for _step in range(_AUTO_CHAIN_LIMIT):
            if project is None or not is_running(project_id) or render_stopped(project_id):
                return
            folder = project_dir(project_id)
            locks = read_locks(folder)
            outcome = execute(
                project,
                folder,
                locks,
                write_model=call_deepseek,
                load_pack=load_skill_pack,
            )
            if render_stopped(project_id):
                return
            absorb_model_output(folder, outcome.get("spec") or {})
            if outcome.get("spec"):
                saved = _save_written_spec(project_id, outcome["spec"])
                if saved is None or not is_running(project_id):
                    return
                project = saved
            if not is_running(project_id) or render_stopped(project_id):
                return
            # A deleted row must end the loop, not fall back to the stale dict.
            project = read_project(project_id)
            if project is None:
                return
            if outcome.get("terminal") == "ready":
                _settle_writer_outcome(project, outcome)
                return
            follow = _follow_auto_gate(project, folder, locks, outcome)
            if follow == "lock":
                return
            if not isinstance(follow, dict):
                _settle_writer_outcome(project, outcome)
                return
            project = follow
        if outcome is not None:
            fresh = read_project(project_id)
            if fresh is not None:
                _settle_writer_outcome(fresh, outcome)
    except Exception as error:
        fail_project(project_id, error)
    finally:
        unregister_thread(project_id)
        with project_lock(project_id):
            if _PIPELINE_HANDOFF.get(project_id) == "writer":
                _PIPELINE_HANDOFF[project_id] = "yielded"


def run_drill(project_id):
    token = _bind_job(project_id)
    try:
        _run_drill(project_id)
    finally:
        _JOB_PROJECT.reset(token)


def _run_drill(project_id):
    project = read_project(project_id)
    if project and (project.get("progress") or {}).get("lock_machine"):
        run_lock_turn(project_id)
        return
    folder = project_dir(project_id)
    debug = project_debug_llm(project)
    intent_stop = project_stops_at_intent(project)
    prompt_stop = project_stops_at_prompts(project)
    try:
        result = call_drill(
            project.get("messages") or [],
            debug_dir=folder / "debug" if (debug or intent_stop or prompt_stop) else None,
            model=project.get("model"),
            template=project.get("template"),
        )
        project = read_project(project_id) or project
        messages = list(project.get("messages") or [])
        turn = {"role": "assistant", "content": result["reply"]}
        if result.get("options"):
            turn["options"] = result["options"]
        messages.append(turn)
        project["messages"] = messages
        if result["phase"] == "ready" and (
            template_policy(project.get("template")) != "drama_still"
            or locks_ready(result.get("brief") or "")
        ):
            project["brief"] = result["brief"]
            if project_stops_at_intent(project):
                project["finished_at"] = now()
                remember(
                    project,
                    "done",
                    "Debug：已停在意图解析",
                    progress={
                        "percent": 100,
                        "phase": "intent_debug",
                        "message": "Debug：已停在意图解析。不写提示词，不生图。",
                        "debug_llm": False,
                        "debug_stop": "intent",
                    },
                )
                return
            remember(
                project,
                "writing",
                "已经问清，开始写提示词",
                progress={
                    "percent": 8,
                    "phase": "writing",
                    "message": "已经问清，开始写提示词",
                    "debug_llm": debug,
                },
            )
            submit_agent_task(Task("write", project_id, {"debug_llm": debug}))
            return
        remember(
            project,
            "drilling",
            "选一个方向",
            progress={
                "percent": 0,
                "phase": "drill_wait",
                "message": "选一个方向",
                "debug_llm": debug,
            },
        )
    except Exception as error:
        project = read_project(project_id) or project
        project["error"] = str(error)
        project["finished_at"] = now()
        trace = traceback.format_exc()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "error.log").write_text(trace, encoding="utf-8")
        remember(project, "error", "没问成")


def start_drill(project, user_id=None):
    progress = project.get("progress") or {}
    progress["phase"] = "drill_think"
    progress["message"] = "正在想方向"
    project["progress"] = progress
    project["status"] = "drilling"
    project["stage"] = "正在想方向"
    write_project(project, user_id=user_id)
    submit_agent_task(Task("drill", project["id"]))


def _save_written_spec(project_id, spec):
    """Persist the script the model just returned without touching pause state."""
    from end.db import is_deleted

    if is_deleted(project_id) or render_stopped(project_id):
        return None
    folder = project_dir(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    items = load_intake(folder)
    stored = read_project(project_id)
    policy = template_policy((stored or {}).get("template"))
    spec = prepare_image_node(
        spec,
        locked_ids=[item["id"] for item in items],
        items=items,
        policy=policy,
    )
    spec = merge_intake(spec, items)
    aspect = ""
    if stored:
        aspect = read_locks(folder).get("aspect") or ""
    if aspect not in ("16:9", "9:16", "21:9"):
        aspect = locked_aspect((stored or {}).get("brief") or "")
    if aspect:
        spec = dict(spec)
        spec["aspect_ratio"] = aspect
    if is_deleted(project_id) or render_stopped(project_id):
        return None
    (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    with project_lock(project_id):
        fresh = read_project(project_id)
        if fresh is None:
            return None
        fresh["title"] = str(spec.get("title") or fresh.get("title") or "")
        fresh["script"] = str(spec.get("script") or "")
        fresh["storyboard"] = str(spec.get("storyboard") or "")
        fresh["image_prompts"] = str(spec.get("image_prompts") or "")
        fresh["tasks"] = task_plan(spec, soundtrack=project_soundtrack(fresh), locks=read_locks(project_dir(project_id)))
        fresh["updated_at"] = now()
        write_project(fresh)
        return fresh


def _yield_if_paused(project_id):
    """Stop before 出片. The writer thread will not call execute_render."""
    with project_lock(project_id):
        if is_running(project_id):
            return False
        if _PIPELINE_HANDOFF.get(project_id) != "render":
            _PIPELINE_HANDOFF[project_id] = "yielded"
        return True


def finish_prompt_debug(project):
    project = read_project(project["id"]) or project
    project["finished_at"] = now()
    project["error"] = None
    for task in project.get("tasks") or []:
        task["state"] = "muted"
        task["detail"] = "Debug：不生图"
    remember(
        project,
        "done",
        "Debug：已停在提示词",
        progress={
            "percent": 100,
            "phase": "prompt_debug",
            "message": "Debug：已停在提示词。不生图。",
            "debug_llm": False,
            "debug_stop": "prompts",
        },
    )


WRITE_STAGES = (
    ("P1", "写剧本", 20),
    ("P2", "资产提示词", 36),
    ("P3", "分镜", 52),
    ("P4", STAGE_NAME, 68),
)


def _merge_spec(base, incoming):
    merged = dict(base or {})
    incoming = incoming or {}
    for key in ("title", "script", "storyboard", "image_prompts", "feed", "previs"):
        if str(incoming.get(key) or "").strip():
            merged[key] = incoming.get(key)
    if incoming.get("assets"):
        merged["assets"] = incoming["assets"]
    if incoming.get("shots"):
        merged["shots"] = incoming["shots"]
    return merged


def _stage_brief(base, stage, label, carried):
    lines = [str(base or "").strip(), "", "当前阶段：%s %s" % (stage, label)]
    if carried:
        lines.extend(["", "上一阶段正文：", carried])
    return "\n".join(lines).strip()


def _carried_text(spec):
    spec = spec or {}
    chunks = [
        str(spec.get("script") or "").strip(),
        str(spec.get("image_prompts") or "").strip(),
        str(spec.get("storyboard") or "").strip(),
        feed_text(spec),
    ]
    return "\n\n".join(chunk for chunk in chunks if chunk)


def _write_prompt_files(project_id, spec, brief):
    folder = project_dir(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    feed = feed_text(spec)
    if not feed:
        raise RuntimeError(EMPTY_DRAFT)
    (folder / "feed.md").write_text(feed + "\n", encoding="utf-8")
    (folder / "project.md").write_text(project_markdown(spec, brief), encoding="utf-8")
    return folder / "feed.md", folder / "project.md"


def finish_prompts_ready(project):
    project = read_project(project["id"]) or project
    project["finished_at"] = now()
    project["error"] = None
    for task in project.get("tasks") or []:
        task["state"] = "muted"
        task["detail"] = "停在提示词"
    remember(
        project,
        "done",
        "提示词已就绪",
        progress={
            "percent": 100,
            "phase": "prompts_ready",
            "message": "提示词已就绪。要出图出片，点按钮或发送「出图」。",
            "debug_llm": False,
        },
    )


def _store_aspect(project, aspect):
    brief = str(project.get("brief") or "")
    if re.search(r"画幅\s*[:：]", brief):
        brief = re.sub(
            r"(画幅\s*[:：]\s*)(?:21:9|16:9|9:16)",
            lambda match: match.group(1) + aspect,
            brief,
            count=1,
        )
    else:
        brief = (brief.rstrip() + "\n画幅：" + aspect).strip()
    project["brief"] = brief
    write_project(project)
    spec = load_spec(project["id"]) or {}
    spec["aspect_ratio"] = aspect
    folder = project_dir(project["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def _ask_aspect(project):
    messages = list(project.get("messages") or [])
    messages.append(
        {
            "role": "assistant",
            "content": "这支片子还没有锁定画幅。选 16:9、9:16 或 21:9。没有锁定之前不会默认竖屏，也不会出图。",
            "options": ["16:9", "9:16", "21:9", "其他"],
        }
    )
    project["messages"] = messages
    project["finished_at"] = None
    project["error"] = None
    remember(
        project,
        "drilling",
        "先锁定画幅",
        progress={
            "percent": 100,
            "phase": "aspect_wait",
            "message": "先锁定画幅",
            "debug_llm": False,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _seedance_only(project):
    messages = list(project.get("messages") or [])
    messages.append({"role": "assistant", "content": "Seedance 只交付提示词。不出图。"})
    project["messages"] = messages
    write_project(project)
    return public_view(read_project(project["id"]) or project)


def _start_explicit_render(project, keep_done=None, video_submit_mode="generate"):
    from end.render_loop import normalize_video_submit_mode

    project_id = project["id"]
    spec = load_spec(project_id)
    if not isinstance(spec, dict):
        raise RpcError(409, "还没有提示词")
    locks = read_locks(project_dir(project_id))
    # 档名要等 locks 读到才定得出来（路线包 protocol.profiles 决定发哪个参数档）
    mode = normalize_video_submit_mode(video_submit_mode, locks)
    # 不出片总开关：真源是路线包 caps.render_allowed / caps.deliver_prompts_only
    # （旧写法 `locks.get("model") not in ("", "h3")`；空锁值放行、认不出的锁值拦下，
    # 这两条兼容分支由 end.gates.render_allowed 逐位承接）。
    if (project.get("progress") or {}).get("lock_machine") and not render_allowed(locks):
        return _seedance_only(project)
    aspect = locks.get("aspect") or locked_aspect(project.get("brief") or "") or locked_aspect(str(spec.get("aspect_ratio") or ""))
    if not aspect:
        return _ask_aspect(project)
    from end.script_review import record_generation_technical, technical_generation_block, user_image_ids

    def ids_for(shot, _index):
        return user_image_ids(project_dir(project_id), shot)

    block = technical_generation_block(
        project_dir(project_id),
        spec,
        brief=project.get("brief") or "",
        template=project.get("template"),
        soundtrack=project_soundtrack(project),
        user_ids_for=ids_for,
    )
    if block:
        data = {"reason": "technical_block", "owner": block["owner"], "render": False, "technical": True}
        if block.get("reason") == "提示词是空的":
            _hold_technical(read_project(project_id) or project, block)
            data["generation_hold"] = "technical"
            data["recovery"] = "projects.render"
        raise RpcError(409, block["reason"], data)
    record_generation_technical(
        project_dir(project_id),
        spec,
        brief=project.get("brief") or "",
        template=project.get("template"),
        soundtrack=project_soundtrack(project),
        user_ids_for=ids_for,
    )
    _store_aspect(project, aspect)
    project = read_project(project_id) or project
    tasks = task_plan(spec, soundtrack=project_soundtrack(project), locks=read_locks(project_dir(project_id)))
    kept = {str(step_id) for step_id in (keep_done or ())}
    for task in tasks:
        if str(task.get("id") or "") in kept:
            task["state"] = "done"
            task["detail"] = "已完成"
    project["tasks"] = tasks
    project["error"] = None
    project["finished_at"] = None
    write_project(project)
    remember(
        project,
        "building",
        "出图出片",
        progress={
            "percent": 12,
            "phase": "building",
            "message": "出图出片",
            "debug_llm": project_debug_llm(project),
            "video_submit_mode": mode,
        },
    )
    if _yield_if_paused(project_id):
        return public_view(read_project(project_id) or project)
    with project_lock(project_id):
        if not is_running(project_id):
            _PIPELINE_HANDOFF[project_id] = "yielded"
            return public_view(read_project(project_id) or project)
        _PIPELINE_HANDOFF[project_id] = "render"
    if mode == "preview":
        start_render_thread(project_id, replace=True, video_submit_mode="preview")
    else:
        start_render_thread(project_id, replace=True)
    return public_view(read_project(project_id) or project)


def run_project(project_id, debug_llm=False):
    token = _bind_job(project_id)
    try:
        _run_project(project_id, debug_llm=debug_llm)
    finally:
        _JOB_PROJECT.reset(token)


def _run_project(project_id, debug_llm=False):
    with project_lock(project_id):
        project = read_project(project_id)
        gated = bool(project and (project.get("progress") or {}).get("lock_machine"))
    if gated:
        run_project_gated(project_id, debug_llm=debug_llm)
        return
    register_thread(project_id)
    with project_lock(project_id):
        _PIPELINE_HANDOFF[project_id] = "writer"
    project = read_project(project_id)
    folder = project_dir(project_id)
    prompt_stop = project_stops_at_prompts(project)
    debug = False if prompt_stop else want_debug_llm(debug_llm or project_debug_llm(project))
    try:
        writing = model_label(project.get("model")) + " 正在写剧本"
        if prompt_stop:
            writing += "（Debug：只到提示词）"
        progress = {
            "percent": 8,
            "phase": "writing",
            "message": writing,
            "debug_llm": debug,
        }
        if prompt_stop:
            progress["debug_stop"] = "prompts"
        remember(project, "writing", writing, progress=progress)
        template = project.get("template")
        brief = enrich_brief(project["brief"], load_intake(folder))
        debug_dir = folder / "debug" if (debug or prompt_stop) else None
        spec = {}
        for stage, label, percent in WRITE_STAGES:
            stage_brief = _stage_brief("" if stage != "P1" else brief, stage, label, _carried_text(spec))
            remember(
                read_project(project_id) or project,
                "writing",
                label,
                progress={
                    "percent": percent,
                    "phase": "writing",
                    "message": label,
                    "debug_llm": debug,
                    "debug_stop": "prompts" if prompt_stop else "",
                },
            )
            pack = load_skill_pack(template, stage_brief, stage=stage)
            written = call_deepseek(
                stage_brief,
                pack,
                debug_dir=debug_dir,
                model=project.get("model"),
                template=template,
            )
            spec = _merge_spec(spec, written)
            fresh = _save_written_spec(project_id, spec)
            if fresh is None or _yield_if_paused(project_id):
                return
            if stage == "P1":
                _present_script_gate(fresh)
                return
        feed_path, markdown_path = _write_prompt_files(project_id, spec, brief)
        aspect = locked_aspect(brief)
        code, report = validate_feed(feed_path, aspect)
        if code != 0:
            remember(
                read_project(project_id) or project,
                "writing",
                "机检",
                progress={"percent": 82, "phase": "writing", "message": "机检", "debug_llm": debug},
            )
            repair_brief = _stage_brief("", "P4", DRAFT_NAME, _carried_text(spec))
            repair_brief += "\n\n机检报告，按它重修一次，画幅和模型不要改：\n" + (report or "")[-8000:]
            pack = load_skill_pack(template, repair_brief, stage="P4")
            spec = _merge_spec(
                spec,
                call_deepseek(
                    repair_brief,
                    pack,
                    debug_dir=debug_dir,
                    model=project.get("model"),
                    template=template,
                ),
            )
            fresh = _save_written_spec(project_id, spec)
            if fresh is None or _yield_if_paused(project_id):
                return
            feed_path, markdown_path = _write_prompt_files(project_id, spec, brief)
            code, report = validate_feed(feed_path, aspect)
            if code != 0:
                raise RuntimeError("%s：%s" % (MACHINE_BLOCKED, (report or "")[-800:]))
        fresh = read_project(project_id)
        if fresh is None or _yield_if_paused(project_id):
            return
        if prompt_stop or project_stops_at_prompts(fresh):
            finish_prompt_debug(fresh)
            return
        finish_prompts_ready(fresh)
    except Exception as error:
        fail_project(project_id, error)
    finally:
        unregister_thread(project_id)
        with project_lock(project_id):
            if _PIPELINE_HANDOFF.get(project_id) == "writer":
                _PIPELINE_HANDOFF[project_id] = "yielded"


def handle_agent_task(task):
    from end.db import is_deleted

    if is_deleted(task.project_id):
        return
    if task.kind == "drill":
        run_drill(task.project_id)
        return
    if task.kind == "write":
        run_project(task.project_id, debug_llm=bool((task.payload or {}).get("debug_llm")))
        return
    if task.kind == "script_repair":
        run_script_repair(task.project_id)
        return
    if task.kind == "script_review":
        run_script_revision_review(task.project_id)
        return
    if task.kind == "opinion_revise":
        from end.script_opinion import run_opinion_task

        run_opinion_task(task.project_id, (task.payload or {}).get("opinion_id"), (task.payload or {}).get("generation"))
        return
    if task.kind == "revise":
        from end.revise import perform_revise

        perform_revise(task.project_id)
        return
    if task.kind == "retouch":
        from end.retouch import perform_retouch

        perform_retouch(task.project_id)
        return


_AGENT_QUEUE = None


def agent_queue():
    global _AGENT_QUEUE
    if _AGENT_QUEUE is None:
        _AGENT_QUEUE = TaskQueue(handle_agent_task)
    return _AGENT_QUEUE


def submit_agent_task(task):
    return agent_queue().submit(task)


def start_agent_workers():
    agent_queue().start()


def fail_project(project_id, error):
    from end.db import is_deleted

    if is_deleted(project_id):
        # Deleted: do not recreate the folder just to write an error log.
        return
    project = read_project(project_id)
    if project is None:
        return
    if project.get("status") == "paused":
        return
    project["error"] = str(error)
    project["finished_at"] = now()
    folder = project_dir(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
    progress = None
    if MACHINE_BLOCKED in str(error) or "投喂稿机检未通过" in str(error):
        progress = {"phase": "error", "message": "机检未通过"}
    job = (project.get("progress") or {}).get("retouching") or {}
    if job:
        from end.retouch import retouch_failure

        progress = dict(progress or {})
        progress.setdefault("phase", "error")
        progress.setdefault("message", "重修失败")
        progress["retouching"] = None
        progress["retouch_error"] = retouch_failure(job, error, now())
    remember(project, "error", "失败", progress=progress)


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".webm", ".mov"}


def list_output_images(project_id):
    folder = project_dir(project_id) / "outputs" / "images"
    if not folder.is_dir():
        return []
    images = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        images.append(
            {
                "name": path.name,
                "url": "/media/projects/%s/images/%s?v=%s" % (project_id, path.name, int(path.stat().st_mtime)),
            }
        )
    return images


def list_output_clips(project_id):
    folder = project_dir(project_id) / "outputs" / "clips"
    if not folder.is_dir():
        return []
    store = get_image_store()
    clips = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix.lower() not in VIDEO_SUFFIXES:
            continue
        url = _public_clip_url(store, project_id, path)
        download = url if url.startswith("http") else url + "?download=1"
        clips.append(
            {
                "id": path.stem,
                "name": path.name,
                "url": url,
                "download_url": download,
            }
        )
    return clips


def _public_clip_url(store, project_id, path):
    fallback = "/media/projects/%s/clips/%s" % (project_id, path.name)
    try:
        access = getattr(store, "access_clip", None)
        url = access(project_id, path.name, source=path) if access else ""
        if url and str(url).startswith("http"):
            return url
    except Exception:
        pass
    return fallback


def _public_film_urls(project):
    project_id = project["id"]
    name = str(project.get("video_file") or "")
    video = project_dir(project_id) / "outputs" / name
    if not name or name != Path(name).name or not video.is_file():
        return "", ""
    local = "/media/projects/%s/video" % project_id
    local_download = local + "?download=1"
    try:
        store = get_image_store()
        access = getattr(store, "access_video", None)
        url = access(project_id, name, source=video) if access else ""
    except Exception:
        url = ""
    if url and str(url).startswith("http"):
        return url, url
    return local, local_download


def finish_image_debug(project, result):
    project = read_project(project["id"]) or project
    project["prompt_id"] = result.get("prompt_id") or ""
    project["video_file"] = ""
    project["finished_at"] = now()
    project["error"] = None
    for task in project.get("tasks") or []:
        if task.get("kind") in ("video", "join", "audio", "subtitles"):
            task["state"] = "muted"
            task["detail"] = "Debug：暂不执行"
    remember(
        project,
        "done",
        "Debug：已生成图片，视频、拼接和字幕暂不执行",
        progress={
            "percent": 100,
            "phase": "image_debug",
            "message": "Debug：已停在生图。视频、拼接和字幕暂不执行",
            "debug_llm": True,
        },
    )


def execute_render(project_id, project=None, video_submit_mode="generate"):
    token = _bind_job(project_id)
    try:
        _execute_render(project_id, project=project, video_submit_mode=video_submit_mode)
    finally:
        _JOB_PROJECT.reset(token)


def _execute_render(project_id, project=None, video_submit_mode="generate"):
    from end.render_loop import register_thread

    register_thread(project_id)
    project = project or read_project(project_id)
    folder = project_dir(project_id)
    spec = load_spec(project_id)
    if not isinstance(spec, dict):
        raise RuntimeError("没有 spec，不能出片")
    spec = persist_spec_shots_for_render(project_id, spec)
    images_only = project_debug_llm(project)
    if not project.get("tasks"):
        project["tasks"] = task_plan(spec, soundtrack=project_soundtrack(project), locks=read_locks(folder))
        write_project(project)

    def on_progress(payload):
        status = payload.get("project_status") or "rendering"
        message = payload.get("message") or "出片中"
        if "debug_llm" not in payload and images_only:
            payload = dict(payload)
            payload["debug_llm"] = True
        remember(project, status, message, progress=payload)

    from end.render_loop import normalize_video_submit_mode

    mode = normalize_video_submit_mode(
        video_submit_mode or (project.get("progress") or {}).get("video_submit_mode")
    )
    from end.script_review import GenerationBlocked

    try:
        result = run_local_pipeline(
            spec,
            folder,
            on_progress=on_progress,
            project_id=project_id,
            images_only=images_only,
            soundtrack=project_soundtrack(project),
            brief=project.get("brief") or "",
            template=project.get("template"),
            video_submit_mode=mode,
        )
    except RenderCancelled:
        # Project deleted mid-render: exit quietly. No fail_project, no remember,
        # so nothing recreates the row or the folder.
        return
    except GenerationBlocked as blocked:
        _hold_technical(read_project(project_id) or project, blocked.decision or {"reason": str(blocked), "owner": "feed", "technical": True})
        return
    if result.get("stopped_after") == "images":
        finish_image_debug(project, result)
        return
    project = read_project(project_id) or project
    project["prompt_id"] = result.get("prompt_id") or ""
    project["video_file"] = result["video_file"]
    project["finished_at"] = now()
    project["error"] = None
    remember(
        project,
        "done",
        "成片已生成，可以下载",
        progress={
            "percent": 100,
            "phase": "done",
            "message": "成片已生成，可以下载",
            "task_id": "subtitles",
            "task_state": "done",
            "retouching": None,
            "retouch_error": None,
        },
    )


def start_render_thread(project_id, replace=False, video_submit_mode="generate"):
    from end.db import is_deleted

    if is_deleted(project_id):
        # Deleted project: a new worker must not resurrect it (AL-4).
        return False
    mode = video_submit_mode

    def target():
        try:
            execute_render(project_id, video_submit_mode=mode)
        except Exception as error:
            fail_project(project_id, error)
        finally:
            unregister_thread(project_id)

    # The handoff owner may replace its own registration (rerun continues
    # into a fresh render, see end/rerun.py _worker_busy). Never stop-and-wait
    # on the calling thread itself: it would deadlock and then kill the owner.
    self_handoff = replace and thread_is_current(project_id)
    if replace and thread_alive(project_id) and not self_handoff:
        # Stop the old worker and wait for it to exit BEFORE overwriting the
        # registration: an overwritten thread keeps rendering untracked and
        # can resurrect a deleted project (AL-4). Wait outside project_lock —
        # the winding-down worker may still need it (remember/note_local_image).
        request_stop(project_id)
        if not wait_render_exit(project_id, timeout=10.0):
            return False
    with project_lock(project_id):
        if is_deleted(project_id):
            return False
        alive = thread_alive(project_id)
        if alive and not (replace and thread_is_current(project_id)):
            return False
        if replace and not alive:
            # The old worker exited on our stop signal; the fresh render must
            # not inherit it. The persistent tombstone still guards writes.
            clear_stop(project_id)
        thread = threading.Thread(target=target, daemon=True)
        register_thread(project_id, thread)
        thread.start()
    return True


def pause_render(project):
    status = project.get("status")
    if status == "paused":
        return project
    if status not in PAUSABLE_STATUSES:
        raise RuntimeError("现在还不能暂停")
    state = mark_user_pause(project_dir(project["id"]), project["id"], "已暂停")
    current = state.get("current_step") or ""
    prev = project.get("progress") or {}
    progress = {
        "phase": "paused",
        "message": "已暂停",
        "project_status": "paused",
        "paused_from": status,
        "percent": prev.get("percent") or 0,
        "debug_llm": bool(prev.get("debug_llm")),
    }
    if current:
        progress["task_id"] = current
        progress["task_state"] = "paused"
    remember(project, "paused", "已暂停", progress=progress)
    return project


def _resume_in_place(project, paused_from):
    """The original thread is still in the script call or blocked in the render loop."""
    if paused_from in ("writing", "building") and _PIPELINE_HANDOFF.get(project["id"]) == "writer":
        status = paused_from
    else:
        status = "rendering"
    message = {
        "writing": "继续写提示词",
        "building": "继续准备出片",
    }.get(status, "继续出片")
    phase = status if status in ("writing", "building") else "images"
    project["error"] = None
    remember(
        project,
        status,
        message,
        progress={
            "phase": phase,
            "message": message,
            "project_status": status,
            "percent": (project.get("progress") or {}).get("percent") or 0,
        },
    )
    return read_project(project["id"]) or project


def resume_render(project):
    if project.get("status") != "paused":
        raise RuntimeError("现在没有暂停")
    project_id = project["id"]
    folder = project_dir(project_id)
    with project_lock(project_id):
        fresh = read_project(project_id) or project
        if fresh.get("status") != "paused":
            raise RuntimeError("现在没有暂停")
        paused_from = (fresh.get("progress") or {}).get("paused_from") or ""
        handoff = _PIPELINE_HANDOFF.get(project_id)
        alive = thread_alive(project_id)
        from end.storyboard_contract import rendering_conflict

        conflict = rendering_conflict(folder)
        if conflict:
            raise RuntimeError(conflict)
        resume_paused(folder, project_id)
        if alive and handoff in ("writer", "render"):
            return _resume_in_place(fresh, paused_from if handoff == "writer" else "rendering")
        spec = load_spec(project_id)
        prompts_ready = bool(spec)
        explicit = paused_from in ("rendering", "building")
        action = "render"
        if not explicit:
            action = "ready" if prompts_ready else "rewrite"
        elif not spec:
            mark_user_pause(folder, project_id, "已暂停")
            raise RuntimeError("提示词还没写完，不能继续出片")
        else:
            aspect = locked_aspect(fresh.get("brief") or "") or locked_aspect(str(spec.get("aspect_ratio") or ""))
            if not aspect:
                action = "aspect"
            else:
                _PIPELINE_HANDOFF[project_id] = "render"
                fresh["error"] = None
    if action == "ready":
        return finish_prompts_ready(fresh)
    if action == "rewrite":
        submit_agent_task(Task("write", project_id, {"debug_llm": project_debug_llm(fresh)}))
        return read_project(project_id) or fresh
    if action == "aspect":
        return _ask_aspect(fresh)
    kept_mode = (fresh.get("progress") or {}).get("video_submit_mode") or "generate"
    remember(
        fresh,
        "rendering",
        "继续出片",
        progress={"phase": "images", "message": "继续出片", "project_status": "rendering"},
    )
    start_render_thread(project_id, replace=True, video_submit_mode=kept_mode)
    return read_project(project_id) or fresh


def reset_render(project):
    if project.get("status") not in ("paused", "error"):
        raise RuntimeError("只有暂停或失败的步骤可以重置")
    step_id = reset_current_step(project_dir(project["id"]), project["id"])
    gate_for(project["id"]).resume()
    project["error"] = None
    project["finished_at"] = None
    remember(
        project,
        "rendering",
        "重置当前步骤：" + step_id,
        progress={
            "phase": "images",
            "message": "重置当前步骤：" + step_id,
            "task_id": step_id,
            "task_state": "pending",
            "project_status": "rendering",
        },
    )
    if not thread_alive(project["id"]):
        start_render_thread(project["id"])
    return project


def _spec_asset(spec, asset_id):
    for item in spec.get("assets") or []:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("id") or "")
        if raw == asset_id or _safe_id(raw, "") == asset_id:
            return item
    return None


def save_project_content(project_id, body):
    """Write canvas text through the rerun persist path, including one shot unit."""
    from end.rerun import apply_saved_content, persist_edits

    if not isinstance(body, dict):
        raise ValueError("内容格式不对")
    with project_lock(project_id):
        from end.db import is_deleted

        project = read_project(project_id)
        if project is None or is_deleted(project_id):
            raise KeyError("没有这个项目")
        spec = apply_saved_content(load_spec(project_id) or {}, body)
        folder = project_dir(project_id)
        folder.mkdir(parents=True, exist_ok=True)
        from end.script_repair import official_script

        previous_script = official_script(folder) if "script" in body else ""
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        persist_edits(folder, spec, body)
        if "script" in body:
            project["script"] = spec.get("script") or ""
        if "storyboard" in body:
            project["storyboard"] = spec.get("storyboard") or ""
        if "assets" in body:
            project["image_prompts"] = spec.get("image_prompts") or ""
        project["updated_at"] = now()
        write_project(project)
        if "script" in body:
            _refresh_gate_after_script_save(project, previous_script, spec.get("script") or "")
        if "storyboard" in body and pending_packing_escalate(folder):
            # 有人在画布上手改了镜头表 —— 这一条退回记录就归人工了。
            # 自动续跑不许再排一轮模型去盖掉手改的稿子（判定在 end/stage_runner.py）。
            escalate_auto_manual_edit(folder, "storyboard")
        return read_project(project_id) or project


def _refresh_gate_after_script_save(project, previous_script, new_script):
    """A real manuscript edit leaves the repair gate. It does not adopt the old candidate or add attempts."""
    from end.script_repair import load_candidate
    from end.script_review import content_hash

    if str(previous_script or "").strip() == str(new_script or "").strip():
        return
    row = load_candidate(project_dir(project["id"]))
    if not row:
        return
    if row.get("source_hash") == content_hash(str(new_script or "").strip()):
        return
    question = (project.get("progress") or {}).get("question") or {}
    if question.get("id") not in ("script_candidate", "script"):
        return
    reply = "稿件已保存。上一版修订候选没有采用，修订次数也没有清零。新稿要先重新审查，确认后才能继续。保存本身不会再给模型修订次数。"
    fresh = {"id": "script", "kind": "single", "reply": reply, "options": ["再审一次"], "cards": []}
    messages = list(project.get("messages") or [])
    messages.append(question_message(fresh))
    project["messages"] = messages
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline["action"] = "wait"
    pipeline["current"] = "script"
    pipeline["repair"] = ""
    pipeline["passed"] = False
    remember(
        project,
        "gate",
        "剧本",
        progress={
            "percent": int((project.get("progress") or {}).get("percent") or 48),
            "phase": "gate_script",
            "message": reply.split("\n", 1)[0],
            "lock_machine": True,
            "pipeline": pipeline,
            "question": fresh,
        },
    )


# Asset IO moved to end/asset_io.py (AR-02, batch 4). Re-exported so every
# patch("end.server.X") target and `from end.server import X` keeps working.
from end.asset_io import (
    _asset_id_ok,
    _attach_asset_reference,
    _ffmpeg_png_bytes,
    _image_kind,
    _note_reference_reading,
    _png_bytes,
    _reference_still_id,
    _reject_busy_replace,
    _replace_mode,
    _retire_asset_file,
    _save_direct_asset,
    _save_reference_image,
    public_materials,
    save_asset_image,
    store_materials,
)


def read_log_tail(path, limit=LOG_TAIL_CHARS):
    file_path = Path(path)
    if not file_path.is_file():
        return ""
    try:
        text = file_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) <= limit:
        return text
    return text[-limit:]


def project_logs(project_id):
    project = read_project(project_id)
    if project is None:
        raise KeyError("没有这个项目")
    folder = project_dir(project_id)
    return {
        "error": project.get("error") or "",
        "error_log": read_log_tail(folder / "error.log"),
        "render_log": read_log_tail(folder / "outputs" / "render.log"),
    }


def _present_missing_repair_context(project, row):
    """An empty brief is not a new repair. Do not queue the model or clear the saved rejection."""
    saved = str((row or {}).get("rejected_text") or "").strip()
    reply = "缺少创作要求，不能判断主旨，需要人工确认。正式剧本没有改。没有因此重新排队修订。"
    options = ["查看未采用候选", "保持原稿"] if saved else ["保持原稿"]
    if (row or {}).get("reason") and not str(row.get("reason")).startswith("缺少创作要求"):
        reply += "\n先前的记录还在：" + str(row.get("reason"))
    question = {"id": "script_candidate", "kind": "single", "reply": reply, "options": options, "cards": []}
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline["action"] = "wait"
    pipeline["current"] = "script"
    pipeline["repair"] = ""
    remember(
        project,
        "gate",
        "剧本候选",
        progress={
            "percent": 48,
            "phase": "gate_script",
            "message": reply.split("\n", 1)[0],
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
        },
    )
    return public_view(read_project(project["id"]) or project)


def _present_stale_manual_review(project):
    """The manuscript no longer matches the manual save. Do not queue or rewrite it."""
    reply = "正式稿已经变了，上次保存对应的审稿不能自动继续。没有改这一稿，也没有重排审稿。请重新审查。"
    question = {"id": "script", "kind": "single", "reply": reply, "options": ["再审一次"], "cards": []}
    messages = list(project.get("messages") or [])
    messages.append(question_message(question))
    project["messages"] = messages
    pipeline = dict((project.get("progress") or {}).get("pipeline") or {})
    pipeline["action"] = "wait"
    pipeline["current"] = "script"
    pipeline["repair"] = ""
    remember(
        project,
        "gate",
        "剧本",
        progress={
            "percent": int((project.get("progress") or {}).get("percent") or 48),
            "phase": "gate_script",
            "message": reply.split("\n", 1)[0],
            "lock_machine": True,
            "pipeline": pipeline,
            "question": question,
        },
    )
    return read_project(project["id"]) or project


def resume_agent_tasks():
    """Put interrupted drill and script calls back on the queue after a restart."""
    from end.db import is_deleted

    started = 0
    for project in list_projects():
        if is_deleted(project["id"]):
            continue
        status = project.get("status")
        phase = (project.get("progress") or {}).get("phase") or ""
        if status == "drilling" and phase == "drill_think":
            if submit_agent_task(Task("drill", project["id"])):
                started += 1
            continue
        if status == "writing":
            pipeline = (project.get("progress") or {}).get("pipeline") or {}
            if pipeline.get("action") == "script_review":
                from end.script_revision import manual_resume_decision

                # list_projects can go stale before submit. The handler writes
                # the gate under this lock and only then drops the queue key,
                # so hold the lock from the fresh read through submit.
                with project_lock(project["id"]):
                    fresh = read_project(project["id"]) or project
                    fresh_pipeline = (fresh.get("progress") or {}).get("pipeline") or {}
                    if fresh.get("status") != "writing" or fresh_pipeline.get("action") != "script_review":
                        continue
                    if manual_resume_decision(fresh) == "hold":
                        _present_stale_manual_review(fresh)
                        started += 1
                        continue
                    if submit_agent_task(Task("script_review", fresh["id"], {})):
                        started += 1
                continue
            if pipeline.get("action") == "script_repair":
                from end.script_repair import budget_identity, issue_rows, load_candidate, official_script, same_budget

                folder = project_dir(project["id"])
                row = load_candidate(folder)
                if not str(project.get("brief") or "").strip():
                    _present_missing_repair_context(project, row or {})
                    started += 1
                    continue
                identity = budget_identity(
                    official_script(folder),
                    project.get("brief") or "",
                    issue_rows(folder),
                )
                if row and same_budget(row, identity) and row.get("status") in ("passed", "blocked", "error"):
                    _present_script_candidate(project, row)
                    started += 1
                    continue
                if submit_agent_task(Task("script_repair", project["id"], {"model": project.get("model") or ""})):
                    started += 1
                continue
            if pipeline.get("human_release"):
                with project_lock(project["id"]):
                    fresh = read_project(project["id"]) or project
                    fresh_pipeline = (fresh.get("progress") or {}).get("pipeline") or {}
                    if fresh.get("status") != "writing" or fresh_pipeline.get("action") != "write":
                        continue
                    from end.script_accept import confirmed_continue
                    from end.script_repair import official_script
                    from end.script_review import content_hash

                    folder = project_dir(fresh["id"])
                    if not confirmed_continue(folder, content_hash(official_script(folder))):
                        continue
                    if submit_agent_task(Task("write", fresh["id"], {"debug_llm": project_debug_llm(fresh)})):
                        started += 1
                continue
            if submit_agent_task(
                Task("write", project["id"], {"debug_llm": project_debug_llm(project)})
            ):
                started += 1
    return started


def _machine_gate_block(pipeline, progress):
    """这一格停点是不是"机器门拦下"（可启动重评），而非人工/语义停点。

    两条识别通道，缺一会漏：
      · ``pipeline.check == "machine"`` —— ``_finish``/``_hold_technical`` 那条路显式打的标；
      · ``phase`` 落在写稿机器门（gate_feed/gate_asset/gate_storyboard/gate_machine）——
        写任务流 ``gate_result`` 那条路**不打 check 标**，只落 phase（实测 e7b78834d2da
        check 为空、phase=gate_feed，只认 check 会把它漏掉、继续攥着旧 FAIL 干卡）。
    调用方仍须另排人工停点（question.id）与 generation_hold，这里只认"机器门"这一维。
    """
    if str((pipeline or {}).get("check") or "") == "machine":
        return True
    return str((progress or {}).get("phase") or "") in (
        "gate_feed", "gate_asset", "gate_storyboard", "gate_machine")


def resume_machine_gate_projects():
    """门规则修好后，被**机器门**拦下的旧项目在启动时重新评估；现在能过就推进。

    背景：修门只改"往后怎么判"，不会回头重评已被拦下的项目，于是它们攥着修复前的旧
    "没过"状态干卡（实测 4b7d1f1bc667 / 92270c485eac / e7b78834d2da 三例）。这里在启动时补那一跳。

    只重评**机器门**（``_machine_gate_block``：check=="machine" 或写稿机器门 phase）的
    写稿阶段（asset/storyboard/feed）。明确不碰：
      · script —— 带语义审查，等人拍板，不能自动放；
      · 人工停点（script_revise / asset_repair_choice / script_candidate）；
      · 出片技术停点（``generation_hold``，可能已付费）；
      · 用户暂停 / 已有线程在跑的项目。
    重评只读门（``check_stage``），**不调模型、不生图、不出片**；过了才 ``accept_pipeline``
    推进到下一段（仍是文本阶段，付费的出图依旧要人点 ``projects.render``）。仍不过则原样不动。
    """
    from end.db import is_deleted
    from end.stage_runner import check_stage

    started = 0
    for project in list_projects():
        project_id = project["id"]
        if is_deleted(project_id):
            continue
        if project.get("status") != "gate":
            continue
        progress = project.get("progress") or {}
        pipeline = progress.get("pipeline") or {}
        current = str(pipeline.get("current") or "")
        if current not in ("asset", "storyboard", "feed"):
            continue
        if not _machine_gate_block(pipeline, progress):
            continue
        if pipeline.get("generation_hold"):
            continue
        question = progress.get("question") or {}
        if question.get("id") in ("script_revise", "asset_repair_choice", "script_candidate"):
            continue
        if project.get("status") == "paused" or render_stopped(project_id) or thread_alive(project_id):
            continue
        try:
            with project_lock(project_id):
                fresh = read_project(project_id) or project
                if fresh.get("status") != "gate":
                    continue
                fresh_progress = fresh.get("progress") or {}
                fresh_pipeline = fresh_progress.get("pipeline") or {}
                if not _machine_gate_block(fresh_pipeline, fresh_progress):
                    continue
                if str(fresh_pipeline.get("current") or "") != current:
                    continue
                folder, locks = _lock_inputs(fresh)
                spec = load_spec(project_id) or {}
                passed, _report = check_stage(folder, current, locks, spec.get("title") or "")
                if not passed:
                    continue                      # 门仍没过：原样不动，不推进
                pipe = dict(fresh_pipeline)
                pipe["current"] = current
                pipe["passed"] = True
                pipe["repair"] = ""
                pipe["report"] = ""
                pipe["repairs"] = 0
                newpipe, _action = accept_pipeline(
                    pipe, locks, folder=folder, brief=fresh.get("brief") or "")
                _enqueue_stage(fresh, newpipe, "门已修复，自动重评通过")
                started += 1
        except Exception:                          # noqa: BLE001 - 重评失败就退回"等人点"，不影响启动
            continue
    return started


def resume_rendering_projects():
    from end.db import is_deleted

    started = 0
    for project in list_projects():
        if is_deleted(project["id"]):
            continue
        folder = project_dir(project["id"])
        from end.storyboard_contract import rendering_conflict

        conflict = rendering_conflict(folder)
        if conflict:
            if project.get("error") != conflict:
                project["error"] = conflict
                remember(
                    project,
                    "paused",
                    conflict,
                    progress={
                        "phase": "paused",
                        "message": conflict,
                        "project_status": "paused",
                        "paused_from": "rendering",
                        "percent": (project.get("progress") or {}).get("percent") or 0,
                    },
                )
            continue
        if project.get("status") == "rendering" and not should_resume_project(project, folder):
            video = folder / "outputs" / "joined.mp4"
            state = load_run_state(folder)
            if state.get("phase") == "done" and video.is_file() and video.stat().st_size > 0:
                project["video_file"] = video.name
                project["error"] = None
                project["finished_at"] = project.get("finished_at") or now()
                finished_task = "join"
                if any(task.get("id") == "subtitles" for task in project.get("tasks") or []):
                    finished_task = "subtitles"
                remember(
                    project,
                    "done",
                    "成片已生成，可以下载",
                    progress={
                        "percent": 100,
                        "phase": "done",
                        "message": "成片已生成，可以下载",
                        "task_id": finished_task,
                        "task_state": "done",
                    },
                )
            continue
        if not should_resume_project(project, folder):
            continue
        # 任务号过期就别自动去碰它：见 `expired_task_reason` 的注释——
        # 那条路径的终点是「清任务号 + 重发」，也就是**再计一次费**。
        from end.render_loop import expired_task_reason, load_run_state as _load_rs

        reason = expired_task_reason(_load_rs(folder))
        if reason:
            remember(
                project,
                "paused",
                reason,
                progress={
                    "phase": "paused",
                    "message": reason.split("。")[0] + "。",
                    "project_status": "paused",
                    "paused_from": "rendering",
                    "percent": (project.get("progress") or {}).get("percent") or 0,
                },
            )
            continue
        if start_render_thread(project["id"]):
            started += 1
    return started


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


def _rpc_body(request_id, result=None, error=None):
    if error is not None:
        body = {"code": error.code, "message": error.message}
        if getattr(error, "data", None):
            body["data"] = error.data
        return {
            "jsonrpc": "2.0",
            "error": body,
            "id": request_id,
        }
    return {"jsonrpc": "2.0", "result": result, "id": request_id}


def decode_image_b64(value):
    text = str(value or "").strip()
    if text.startswith("data:"):
        marker = text.find(",")
        if marker < 0:
            raise ValueError("图片格式不对")
        text = text[marker + 1 :].strip()
    if not text:
        raise ValueError("没有图片")
    try:
        return base64.b64decode(text, validate=True)
    except ValueError:
        raise ValueError("图片格式不对")


def _request_project(params):
    from end.db import is_deleted

    project_id = str((params or {}).get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    if is_deleted(project_id):
        # Tombstoned (delete confirmed or inside its retry window): same 404
        # as PG's deleted_at read filter, so no RPC keeps working on it.
        raise RpcError(404, "没有这个项目")
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目")
    return project


# --------------------------------------------------------------------- 路线包投影
#
# 「这条路线单段能多久 / 有几个参考位 / 出不出片」的唯一真源是 config/route_packs.json
# （读端 pack_resolver，先例 end/gates.py:21）。本段只做**投影与过滤**，一个路线常量都不写：
# 前端一旦自己写死数字，包表改了前端不会跟着改（正是本轮要拆掉的那套第三口径）。
#
# **红线**：包表读不到 = 明确报错，绝不回落到「前端能凑合用」的硬编码列表。回落的结果是
# 用户选到一条包表里根本没有的路线、后端按另一条路线跑，比页面直接坏掉更难查。

# status 语义（枚举真源 pack_resolver.PACK_STATUSES）——**只有 active 进列表**：
#   base        内部底座，只参与 inherits（clients 也为空），永不出现；
#   new         已上架但**未对终端开放**：happywan-45 就是。素材链路（S4）改造前不能让用户
#               选到「一次挂 50 张参考」的路线（已定案），所以 new 一律不出——它的用途是
#               让 P3 上线时把状态改成 active 即可放行，前端零改动；
#   active      可选，进列表（现网 = wan3-30 / seedance-prompts）；
#   deprecated  已弃用：**任何端都不出现**（含 minih3-15，它虽写 clients=["pro"]）。理由是新立项
#               不该再添一条正在收缩的路线；pro 侧历史项目仍能跑，因为「锁值 → 包」的翻译走
#               pack_resolver.pack_for_locks，与本列表无关（下线一条路线不等于读不到旧锁值）；
#   removed     已下线，同上不出现。
PACK_VISIBLE_STATUSES = ("active",)
PACK_LIST_DEFAULT_CLIENT = "basic"          # Basic 前端不传 client 时的口径
PACK_REF_SLOT_KEYS = ("image", "video", "audio")


def _pack_projection_error(exc):
    """把「包表读不到」翻成一条 RPC 错误（不抛裸异常、不静默给假列表）。"""
    return RpcError(503, "路线表读不到，暂时不能选路线（%s）" % (str(exc) or exc.__class__.__name__))


def _pack_label(index, pack_id):
    declared = index.get(pack_id) or {}
    label = declared.get("label") if isinstance(declared.get("label"), dict) else {}
    zh = str(label.get("zh") or "").strip()
    desc = str(label.get("desc") or "").strip()
    return (zh or str(pack_id)), desc


def _pack_row(pack_resolver_module, index, pack_id):
    """单条包 → 用户可见投影。字段全部取自包，缺字段就缺（前端按缺省回落，不在此补数）。"""
    pack = pack_resolver_module.resolve_pack(pack_id)
    limits = dict(pack.limits or {})
    caps = dict(pack.caps or {})
    ui = dict(pack.ui or {})
    label_zh, label_desc = _pack_label(index, pack_id)
    seconds = limits.get("unit_seconds")
    seconds = [int(v) for v in seconds if isinstance(v, (int, float)) and not isinstance(v, bool)] \
        if isinstance(seconds, (list, tuple)) else []
    vendor = limits.get("ref") if isinstance(limits.get("ref"), dict) else {}
    declared_slots = ui.get("ref_slots") if isinstance(ui.get("ref_slots"), dict) else {}
    ref_slots = {}
    for key in PACK_REF_SLOT_KEYS:
        # ui.ref_slots = 现网交付能力（本端真能挂上几个位），limits.ref = 厂商天花板。
        # 两者不是一回事：happywan-45 厂商 50 张、UI 只给 20 个位。ui 没写的键才落厂商值。
        value = declared_slots.get(key, vendor.get(key))
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            ref_slots[key] = int(value)
    presets = [int(v) for v in (ui.get("total_presets") or [])
               if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return {
        "id": str(pack.id or pack_id),
        # short = 下拉里的选项文字（名字 + 秒数）。完整信息在 desc/badge/price_hint/unit_seconds，
        # 前端把它们放进 hover title，不在选项行里堆——堆出来会出现「单段 ≤45 秒 · 单段 ≤45s」这种重复。
        "short": str(((index.get(pack_id) or {}).get("label") or {}).get("short") or "") or label_zh,
        "label": label_zh,
        "desc": label_desc,
        "badge": str(ui.get("badge") or ""),
        "price_hint": str(ui.get("price_hint") or ""),
        "unit_seconds": seconds[:2],
        "smart_duration": bool(limits.get("smart_duration")),
        "total_presets": presets,
        "ref_slots": ref_slots,
        "resolutions": [str(v) for v in (limits.get("resolutions") or [])],
        "ratios": [str(v) for v in (limits.get("ratios") or [])],
        "render_allowed": bool(caps.get("render_allowed", True)),
        "deliver_prompts_only": bool(caps.get("deliver_prompts_only", False)),
        "tier": str(pack.tier or ""),
    }


def route_pack_rows(client):
    """本端**用户可见**的路线投影（按 id 稳定排序）。包表坏 → RpcError。"""
    try:
        index = pack_resolver.pack_index()
        visible_clients = tuple(str(c) for c in pack_resolver.CLIENTS)
    except pack_resolver.PackError as error:
        raise _pack_projection_error(error)
    except (OSError, ValueError) as error:
        raise _pack_projection_error(error)
    if client not in visible_clients:
        raise RpcError(400, "没有「%s」这个端的路线表（可用：%s）" % (client, " / ".join(visible_clients)))
    rows = []
    for pack_id in sorted(index):
        declared = index.get(pack_id) or {}
        # 过滤先看声明态（status/clients 每条包都自己写，不依赖继承），可见的那几条才解析；
        # 不可见的坏包（比如已登记的 base 边写错）不该把整个列表拖崩。
        if str(declared.get("status") or "") not in PACK_VISIBLE_STATUSES:
            continue
        if client not in [str(c) for c in (declared.get("clients") or [])]:
            continue
        try:
            rows.append(_pack_row(pack_resolver, index, pack_id))
        except pack_resolver.PackError as error:
            # **本应可见**的包解析不出来 = 表坏，不能悄悄少给一条路线（用户会以为产品只有别的几条）。
            raise _pack_projection_error("%s 解析失败：%s" % (pack_id, error))
    return rows


def route_pack_default_id(client):
    """本端默认选中的路线 = 空锁值翻译出来的那一条（数据侧 alias_of 的 "" 键，不在这写死包名）。

    **只读口径**：它是 ``video.packs.list`` 的 ``default``、以及老项目「没选路线时按哪条跑」的出处。
    立项不从这里取默认值（``route_pack_for_create`` 才是写入口径）——把这里的兼容当放行，
    就等于让前端漏传路线静默落到另一条路线上。
    """
    rows = route_pack_rows(client)
    try:
        fallback = str(pack_resolver.pack_for_locks({"model": ""}) or "")
    except pack_resolver.PackError:
        fallback = ""
    for row in rows:
        if row["id"] == fallback:
            return row["id"]
    return rows[0]["id"] if rows else ""


def route_pack_for_write(pack_id, client, rows=None):
    """校验用户**显式选的**包在本端可见，返回投影行；不可见/读不到 → RpcError（前端不许猜包名）。

    这是「已经拿定一条包来写」的口径：空串 = 没拿定，落不进任何一行 → 400。
    立项要的是另一套（缺路线时自动选唯一包 / 否则报必选），见 ``route_pack_for_create``。
    ``rows`` 只是给同一请求复用一份投影（免得读两遍包表），不改变判据。
    """
    wanted = str(pack_id or "").strip()
    for row in (route_pack_rows(client) if rows is None else rows):
        if row["id"] == wanted:
            return row
    raise RpcError(400, "这条路线现在不能选：%s" % (wanted or "(空)"))


# 立项缺路线的稳定机器可读标记：**同时**写进 error.data.code 与 error.message 前缀。
# 为什么要两遍：RPC 通道 ``_rpc_body`` 确实带 data（结构化、前端按字段判），但小程序/web 的
# rpc() 只把 error.message 抛给界面（历史如此，且 503/400 的既有文案判据都落在 message 上）。
# 只给 data 会让「只读 message 的客户端」继续靠猜中文文案；只给前缀就又回到文案即协议。
# 字符串本身是契约（见 miniprogram/docs/CONTRACT.md §2.1 与 §2.6），改它 = 破坏前端。
ROUTE_REQUIRED_MARK = "ROUTE_PACK_REQUIRED"


def route_required_error(client):
    """缺路线且本端不止一条可见包 → 400 带稳定标记。

    错误体里**只有标记与端名**：没有可用包列表，也没有任何「不然就用这条」的兜底路线。
    包列表的唯一出处仍是 ``video.packs.list`` 的投影——把列表塞进报错等于开出第二个真源。
    """
    return RpcError(
        400,
        "%s: 先选一条路线再立项（本端 %s）" % (ROUTE_REQUIRED_MARK, client),
        {"code": ROUTE_REQUIRED_MARK, "field": "route_pack", "client": client},
    )


def route_pack_for_create(pack_id, client):
    """**立项**口径：新项目必须落在本端一条可见路线上，不再回落默认包。

    与读取口径（``route_pack_default_id`` / ``project_route_pack_id`` / ``default_model_lock_value``）
    刻意分开：老项目没 ``locks.route`` 也没 ``progress.route_pack`` 时，读侧照旧按「空锁值翻出来的
    那条默认包」解释，好让 194 份历史 locks 照常跑；**这套兼容绝不构成写入侧的放行**——立项时
    缺路线不能理解成「那就是默认包」，否则前端漏传一次就把用户静默落到另一条路线上。

    规则（全部从投影推导，一个包名都不写死）：
      * 包表读不到 → 503（先于任何放行，绝不「没选就用默认包」）；未知端 → 400；
      * 该端一条可见包都没有 → 503（数据问题，不是用户没选，报必选只会把人引进死路）；
      * 没传路线且可见投影**恰好一条** → 自动取那一条（mini 今天只有默认包，不该被"必选"卡死；
        哪天表里给它加第二条，这条规则自动翻转成必选，无需改代码）；
      * 没传路线且可见投影 ≥2 条 → 400 + ``ROUTE_PACK_REQUIRED``；
      * 传了包 → 走 ``route_pack_for_write`` 的可见性判据（不在投影里 → 400「这条路线现在不能选」）。
    """
    rows = route_pack_rows(client)          # 表坏 → 503；未知 client → 400，都在放行之前
    wanted = str(pack_id or "").strip()
    if not wanted:
        if not rows:
            raise RpcError(503, "这个端现在没有可选路线（%s）" % client)
        if len(rows) == 1:
            wanted = rows[0]["id"]
        else:
            raise route_required_error(client)
    return route_pack_for_write(wanted, client, rows)


def route_lock_value(pack_id):
    """pack id → 可写进 locks.model 的旧锁值（该包 alias_of 里的一条）。

    ``locks.py`` 的判据（segment_limit / seam_needed / clip_limit）认的是**旧锁值**，
    直接把 pack id 写进 model 会被判成「未登记锁值」而落默认档——所以立项时必须翻译。
    挑哪条 alias 要确定性，且只用包里的数据：
      1. 空串候选不要（写进锁等于没写，``prepare_locks`` 自己会补默认值）；
      2. 有数字档就取**最高**数字（seedance-prompts → ``2.5`` 而不是 ``2.0``，
         对齐现状 ``--model`` 默认 2.5 与该包 ``caps.continuity.first_frame`` 取的那一档）；
      3. 没有数字档按字典序取最小（wan3-30 → ``h3``，而不是 ``wan`` / ``wan3``：
         ``h3`` 是现网锁机真在用的那格，见 ``_MODEL_VALUE`` 与既有测试）。
    包没有 alias_of（happywan-45 / minih3-15）→ 返回 ``""``：这条路线今天还不能靠锁值表达，
    调用方据此只写 ``locks.route``，不硬造一个假锁值。
    """
    try:
        aliases = pack_resolver.alias_map()
    except pack_resolver.PackError:
        return ""
    wanted = str(pack_id or "")
    candidates = [str(old) for old, target in aliases.items()
                  if str(target or "") == wanted and str(old) != ""]
    numeric = [c for c in candidates if re.match(r"^\d+(?:\.\d+)?$", c)]
    picked = sorted(numeric, key=float)[-1] if numeric else (sorted(candidates)[0] if candidates else "")
    if not picked:
        return ""
    try:
        # 回读一次：翻出来的锁值必须还能翻回同一条包。alias_of 写歪（两条包抢同一个锁值）时
        # 宁可退回「不写 model」，也不要把项目静默落到别的路线上。
        if str(pack_resolver.pack_for_locks({"model": picked}) or "") != wanted:
            return ""
    except pack_resolver.PackError:
        return ""
    return picked


def project_route_pack_id(project, locks=None):
    """这个项目选定的是哪条包：``locks.route`` → ``progress.route_pack`` → 空（没选定）。

    ``locks.route`` 排第一是因为它是真源形态（``pack_resolver._lock_value`` 认 route / route.pack /
    pack / model）；等并行那路把 ``route`` 加进 ``locks.py`` 的 ``_LOCK_KEYS`` 后，
    ``progress.route_pack`` 这一格就只是「locks 还没落盘时的暂存」，可以退场。
    """
    route = (locks or {}).get("route") if isinstance(locks, dict) else None
    if isinstance(route, dict):
        pack_id = str(route.get("pack") or "").strip()
    else:
        pack_id = str(route or "").strip()
    if not pack_id:
        pack_id = str(((project or {}).get("progress") or {}).get("route_pack") or "").strip()
    return pack_id


def default_model_lock_value():
    """默认路线对应写进 locks.model 的旧锁值——完全由数据算，这里不留任何字面锁值。

    默认路线 = 空锁值翻译出来的那条包（现网 = ``wan3-30``，它的 ``alias_of`` 里有空串那一格），
    翻出来的锁值就是现网默认那一格，所以没选路线的项目与改造前逐位相同。
    包表读不到 / 该包没有 alias_of → 返回**空串**：``answer_lock`` 紧接着调 ``prepare_locks``，
    空锁值由它落默认锁。本函数不自己留字面兜底——留了一条就是 ratchet 上的
    「模型名当判据」命中（``tests/test_p1_wiring.py`` D 组），而数据侧本来就给得出这个值。
    """
    try:
        pack_id = str(pack_resolver.pack_for_locks({}) or "")
    except pack_resolver.PackError:
        return ""
    return route_lock_value(pack_id)


def _project_route_lock_value(project, locks=None):
    """选定路线 → 旧锁值；没选定 / 该包没有 alias_of / 回读不一致 → ``""``（调用方决定回落）。"""
    pack_id = project_route_pack_id(project, locks)
    return route_lock_value(pack_id) if pack_id else ""


def _reference_mode_pick(question, text):
    """参考模式锁的合法答案原文（不合法 → ``""``）。

    这道锁的锁值就是选项原文（``locks.py`` 的 ``REFERENCE_OPTIONS``），所以「照实落」不需要
    翻译表。本轮把它当**每次生成的取舍**而不是模型档位：默认 auto（空串），用户真选了才落值。
    """
    body = "".join(str(text or "").split())
    if not body:
        return ""
    for option in (question or {}).get("options") or []:
        if "".join(str(option or "").split()) == body:
            return str(option)
    return ""


def rpc_video_packs(params):
    """`video.packs.list` — 本端可选路线的用户可见投影。

    参数：``{client: "basic"|"pro"|"mini"}``（缺省 basic）。返回 ``{client, default, packs:[…]}``。
    读不到包表 → 503 明确错误（无硬编码回落）；未知 client → 400。
    """
    client = str((params or {}).get("client") or PACK_LIST_DEFAULT_CLIENT).strip().lower()
    rows = route_pack_rows(client)
    return {"client": client, "default": route_pack_default_id(client), "packs": rows}


def rpc_config(_params):
    from end.minimax_video import local_base_url, read_minimax_video
    from end.qwen_env import read_qwen_env
    from end.trace import trace_enabled

    result = {
        "debug_llm": env_debug_llm(),
        "debug_llm_env": "AIVIDEO_DEBUG_LLM",
        "debug_trace": trace_enabled(),
        "debug_trace_env": "AIVIDEO_DEBUG_TRACE",
        "qwen_env": read_qwen_env(),
        "minimax_video": read_minimax_video(),
        "minimax_base_url": local_base_url(),
        "pro_url": os.environ.get("AIVIDEO_PRO_URL", "http://127.0.0.1:3000"),
        "model": default_model(),
        "models": model_choices(),
        "template": normalize_template(None),
        "templates": template_choices(),
    }
    if _auth_active() and _current_session("admin") is None:
        # Internal hosts/env stay admin-only (design D8).
        for key in ("minimax_base_url", "qwen_env", "debug_llm_env", "debug_trace_env"):
            result.pop(key, None)
    return result


# brief.optimize: one short sync LLM turn before any project exists. Budget
# and timeout stay under the front-end's 20s RPC cap (front/rpc.js). The model
# is resolved by the AI backend from config (AI/script.DEFAULT_MODEL via
# normalize_model, honoring AIVIDEO_TEXT_MODEL) — never hardcode a name here.
_BRIEF_OPTIMIZE_TOKENS = 2000
_BRIEF_OPTIMIZE_TIMEOUT = 14

# basic prompt：可行性主轴，所有视频类型共用——避开 AI 视频难以稳定兑现的风格与调度。
_BRIEF_OPTIMIZE_BASE = (
    "你是短视频提示词优化师。任务：把用户 brief 改写成 AI 视频能稳定兑现的版本——"
    "核心是避开 AI 视频拍不好的风格与调度，换成它能稳定拍好的写法，并保留用户核心诉求。\n"
    "避开或改写 AI 视频难以稳定兑现的：极长/长连续镜头（易漂移形变）、水雾烟雾弥漫、极暗调/低光、"
    "精确走位与视线调度（如「站在讲台侧」「视线在课桌与黑板间游移」，模型常文不对图）、"
    "复杂物理交互与多人群像精确控制、快速复杂运镜、让 AI 直接生成画面内文字"
    "（字幕/对白/slogan 一律走后期叠加，不靠 AI 渲染）。"
    "这些换成 AI 视频能稳定控制的：短镜、明亮清晰光线、明确主体与大动作、简单稳定构图、主体特写、景别与情绪氛围。\n"
    "保留用户原意：明确写出的时长、题材、情节、结尾、slogan 一律保留，不改变核心诉求；"
    "没写的身份与场景可补全。brief 中「【图1：xxx】」这类图素材标记原样保留，不改写不删除。\n"
    "只输出优化后的 brief 正文，一段可直接使用的中文文本，不要解释、不要前后缀、不要 markdown 围栏或标题。"
)

# type-specific 补充：拼接在 basic 之后。新增视频类型只需加条目。
_BRIEF_OPTIMIZE_TYPES = {
    "commercial": (
        "本片是商业广告。在可行性基础上补充：\n"
        "- 整体明亮清透、干净通透的画风，节奏明快、短镜快切。\n"
        "- 安排产品英雄镜头：产品特写、质感、使用瞬间，让产品成为视觉主角之一。\n"
        "- 关键镜头写明产品/人物的明确位置与构图（如「产品居中特写，背景虚化」"
        "「人物在画面右侧三分线，左侧留白放 slogan」），便于参考帧兑现。\n"
        "- 补全贴合商业广告语境，突出卖点与品牌记忆点。"
    ),
    "comic": (
        "本片是漫剧（漫画/动漫风格剧）。在可行性基础上补充：\n"
        "- 画风锁定漫画/动漫质感（2D 赛璐璐/厚涂/国漫等，按用户指定），全片风格统一。\n"
        "- 角色一致性优先：同一角色跨镜用同一参考图，写明固定外貌/服装特征，避免变脸变装。\n"
        "- 用动态漫画语言：镜头推拉摇移 + 简单口型与小幅动作驱动，避免复杂连续肢体动作与打斗长镜头。\n"
        "- 漫画分格感构图，主体突出、线条清晰；对白/旁白/对话框文字走后期叠加。\n"
        "- 对话驱动节奏，镜头切换配合台词与情绪节点。"
    ),
    "short_drama": (
        "本片是短剧（真人写实风格）。在可行性基础上补充：\n"
        "- 真人写实画风，角色跨镜/跨集一致：同一角色用同一参考图，写明固定外貌/服装特征，避免变脸。\n"
        "- 强情节与情绪张力：突出冲突、反转、爽点，用情绪特写（眼神/表情）承载戏点。\n"
        "- 对话驱动：台词简洁有力，镜头以正反打/近景特写为主，避免复杂多人调度与长镜头。\n"
        "- 画幅按用户指定（短剧常用竖屏 9:16），构图主体居中偏上、留出字幕空间。\n"
        "- 对白/字幕走后期叠加。"
    ),
}


def _clean_optimized_brief(text):
    """Strip markdown fences and a leading 「优化后…：」 label; keep the body."""
    body = str(text or "").strip()
    if body.startswith("```"):
        lines = body.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        body = "\n".join(lines).strip()
    body = re.sub(r"^(?:优化后(?:的)?(?:brief|提示词|文案|文本)?|优化结果)\s*[:：]\s*", "", body, flags=re.IGNORECASE)
    return body.strip()


def rpc_optimize_brief(params):
    text = str((params or {}).get("text") or "").strip()
    if not text:
        raise RpcError(400, "先写几句想拍什么")
    kind = str((params or {}).get("type") or "").strip() or "commercial"
    if kind == "other":
        # 其他：只用可行性 basic prompt，不拼接 type-specific 补充。
        system = _BRIEF_OPTIMIZE_BASE
    else:
        supplement = _BRIEF_OPTIMIZE_TYPES.get(kind)
        if supplement is None:
            raise RpcError(400, "暂不支持这个视频类型：%s" % kind)
        system = _BRIEF_OPTIMIZE_BASE + "\n\n" + supplement
    from end.ai_client import ask_text

    try:
        raw = ask_text(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": text},
            ],
            model="",
            timeout=_BRIEF_OPTIMIZE_TIMEOUT,
            max_output_tokens=_BRIEF_OPTIMIZE_TOKENS,
        )
    except Exception as error:
        raise RpcError(502, "优化失败：%s" % (str(error) or "大模型没有响应"))
    optimized = _clean_optimized_brief(raw)
    if not optimized:
        raise RpcError(502, "优化失败：大模型没有返回内容")
    return {"text": optimized, "type": kind}


def rpc_list_projects(_params):
    user = _current_session("user") if _auth_active() else None
    rows = list_project_summaries(user_id=user["id"] if user else None)
    return [menu_view(item) for item in rows]


def rpc_get_project(params):
    return public_view(_request_project(params))


def rpc_tick_project(params):
    """Lightweight progress poll. Does not assemble the canvas or publish media."""
    project_id = str((params or {}).get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    project = read_project_tick(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目")
    folder = project_dir(project_id)
    video_name = str(project.get("video_file") or "")
    has_video = (
        bool(video_name)
        and video_name == Path(video_name).name
        and (folder / "outputs" / video_name).is_file()
    )
    return attach_worker_state({
        "id": project["id"],
        "brief": project.get("brief", ""),
        "title": project.get("title") or project.get("brief", "")[:24],
        "status": project.get("status"),
        "stage": project.get("stage", ""),
        "error": project.get("error"),
        "events": project.get("events") or [],
        "tasks": project.get("tasks") or [],
        "created_at": project.get("created_at"),
        "started_at": project.get("started_at") or project.get("created_at"),
        "updated_at": project.get("updated_at"),
        "finished_at": project.get("finished_at"),
        "prompt_id": project.get("prompt_id") or "",
        "video_file": video_name,
        "has_video": has_video,
        "has_spec": (folder / "spec.json").is_file(),
        "model": normalize_model(project.get("model")),
        "model_label": model_label(project.get("model")),
        "template": normalize_template(project.get("template")),
        "template_label": template_label(project.get("template")),
        "mode": project.get("mode") or gate_policy.read_mode(folder),
        "debug_llm": project_debug_llm(project),
        "debug_stop": normalize_debug_stop((project.get("progress") or {}).get("debug_stop")),
        "progress": attach_crew(project),
        "can_reply": can_reply(project),
        "question": _storyboard_question(project),
        "generation_hold": _generation_hold(project),
        "render_recovery": "projects.render" if _explicit_render_recovery(project) else "",
        # Lightweight flag for fast clients (web driver): the render loop paused on a
        # step failure (vs user pause). Authoritative source: run_state.paused_by.
        "render_failed": gate_policy.render_failed(project, folder),
        "option_effects": _option_effects(project),
        "content_revision": compose_content_revision(project_id, project),
        "worker_queue": worker_queue_snapshot(),
    }, project_id)


def rpc_policy_decide(params):
    """Declarative gate policy decision (docs/gate-policy.md §2).

    Ownership is enforced by the METHODS entry (owner_param id). Reads the
    lightweight tick view + locks, resolves the project mode, and returns a
    directive the thin client executes with existing public RPCs (adds id).
    """
    project = _request_project(params)
    project_id = project["id"]
    view = read_project_tick(project_id)
    if view is None:
        raise RpcError(404, "没有这个项目")
    folder = project_dir(project_id)
    locks = read_locks(folder)
    project["mode"] = project.get("mode") or gate_policy.read_mode(folder)
    return gate_policy.decide(project, view, locks)


def rpc_media_urls(params):
    """Resign published media. Never uploads."""
    project = _request_project(params)
    video_url, video_download_url = _public_film_urls(project)
    return {
        "id": project["id"],
        "video_url": video_url,
        "video_download_url": video_download_url,
        "has_video": bool(video_url),
        "clips": list_output_clips(project["id"]),
    }


def rpc_feed_package(params):
    """导出投喂稿包（docs/feed-to-pro-workflow.md P1）。下载走 /media/ 鉴权路由。"""
    from end.feed_package import MEDIA_SCOPES, FeedPackageError, build_feed_package

    project_id = str((params or {}).get("projectId") or "")
    if not valid_id(project_id) or read_project(project_id) is None:
        raise RpcError(404, "没有这个项目")
    scope = str((params or {}).get("mediaScope") or "images-only")
    if scope not in MEDIA_SCOPES:
        raise RpcError(400, "媒体范围不对")
    folder = project_dir(project_id)
    if not (folder / "_内部_" / "feed.md").is_file():
        raise RpcError(400, "投喂稿还没完成")
    try:
        path = build_feed_package(folder, scope)
    except FeedPackageError as error:
        raise RpcError(400, str(error))
    return {
        "id": project_id,
        "mediaScope": scope,
        "url": "/media/projects/%s/feed-package?download=1" % project_id,
        "bytes": path.stat().st_size,
    }


def _materials_from_params(params):
    raw = params.get("materials") or []
    if not raw:
        return []
    if not isinstance(raw, list):
        raise RpcError(400, "内容格式不对")
    files = []
    for item in raw:
        if not isinstance(item, dict):
            raise RpcError(400, "内容格式不对")
        try:
            data = decode_image_b64(item.get("data_base64"))
        except ValueError as error:
            raise RpcError(400, str(error))
        if len(data) > MAX_ASSET_IMAGE_BYTES:
            raise RpcError(413, "图片太大")
        files.append(
            {
                "filename": str(item.get("filename") or ""),
                "narration": "" if item.get("narration") is None else str(item.get("narration")),
                "data": data,
            }
        )
    return files


# --- 案例 §7：幂等立项 -----------------------------------------------------------
# 前端看门狗 abort ≠ 服务器没执行：大 payload 超时后用户重发同一份 brief，没有幂等键
# 就会重复立项（线上同一 brief 4 个项目）。协议：params.client_nonce（别名 request_id）
# 是客户端为「这一次提交」生成的一次性键；同键（同一登录身份）返回已建项目，不新建。
# 缺键 → 完全走旧行为（旧客户端 / 小程序不受影响）。注册表是进程内存：
# ThreadingHTTPServer 单进程多线程，一把锁足够；重启即失（重复提交都发生在同一运行期，
# 跨重启去重不在本次最小修复范围，见案例修复报告残留风险）。
_CREATE_NONCE_LOCK = threading.Lock()
_CREATE_NONCES = OrderedDict()  # (owner_id, nonce) -> {"event": Event, "id": project_id|None}
_CREATE_NONCE_MAX = 4096
_CREATE_NONCE_WAIT_SECONDS = 120.0
_CREATE_NONCE_MAX_LEN = 128


def _create_nonce_key(params):
    nonce = str(params.get("client_nonce") or params.get("request_id") or "").strip()
    if not nonce:
        return None
    if len(nonce) > _CREATE_NONCE_MAX_LEN:
        raise RpcError(400, "client_nonce 太长")
    # 按登录身份隔离：A 的键不能命中 B 的项目（鉴权关闭时 owner 恒 None，与旧行为同格）。
    owner = (_current_session("user") or {}).get("id") if _auth_active() else None
    return (owner, nonce)


def rpc_create_project(params):
    key = _create_nonce_key(params)
    if key is None:
        return _create_project_once(params)
    while True:
        with _CREATE_NONCE_LOCK:
            entry = _CREATE_NONCES.get(key)
            first = entry is None
            if first:
                entry = {"event": threading.Event(), "id": None}
                _CREATE_NONCES[key] = entry
                # 有界注册表：只淘汰最旧的**已完成**条目，在飞条目不动。
                while len(_CREATE_NONCES) > _CREATE_NONCE_MAX:
                    for old_key, old in _CREATE_NONCES.items():
                        if old is not entry and old["event"].is_set():
                            del _CREATE_NONCES[old_key]
                            break
                    else:
                        break
        if first:
            try:
                view = _create_project_once(params)
            except BaseException:
                # 失败不毒化键：清掉条目并唤醒等待者，让同键重试能真正再建。
                with _CREATE_NONCE_LOCK:
                    if _CREATE_NONCES.get(key) is entry:
                        del _CREATE_NONCES[key]
                entry["event"].set()
                raise
            entry["id"] = view["id"]
            entry["event"].set()
            return view
        # 同键后来者：首发还在做就等它做完（正是「前端 abort 后服务器继续做」的场景），
        # 等到头拿同一个项目；等超时报 409 请用户稍后刷新确认，绝不另建一个。
        if not entry["event"].wait(_CREATE_NONCE_WAIT_SECONDS):
            raise RpcError(409, "同一次提交还在处理中，请稍后刷新列表确认")
        project = read_project(entry["id"]) if entry["id"] else None
        if project is not None:
            return public_view(project)
        # 首发失败（条目已被清）或项目已删除：清掉陈旧条目，回到循环重新立项。
        with _CREATE_NONCE_LOCK:
            if _CREATE_NONCES.get(key) is entry:
                del _CREATE_NONCES[key]


def _create_project_once(params):
    """单次立项实现（原 rpc_create_project 主体，未改）；幂等包装见 rpc_create_project。"""
    brief = str(params.get("brief") or "").strip()
    if not brief and not params.get("start"):
        raise RpcError(400, "先选一个方向")
    flag = params.get("debug_llm")
    if isinstance(flag, str):
        flag = flag.strip().lower() in ("1", "true", "yes", "on")
    stop = normalize_debug_stop(params.get("debug_stop"))
    debug = want_debug_llm(flag)
    if stop in ("intent", "prompts"):
        debug = False
    elif debug:
        stop = "images"
    soundtrack = normalize_soundtrack(params.get("soundtrack"))
    mode = normalize_mode(params.get("mode"))
    files = _materials_from_params(params)
    created = now()
    project_id = uuid.uuid4().hex[:12]
    from end.db import clear_deleted

    # A fresh id must never inherit a tombstone or stop flag (uuid reuse is
    # practically impossible, but keep the registries clean).
    clear_deleted(project_id)
    clear_stop(project_id)
    # 钩子是创建时的可选项（默认关）：广告/短剧勾，风景/宣传片可不勾。
    hook = params.get("hook_required")
    if isinstance(hook, str):
        hook = hook.strip().lower() in ("1", "true", "yes", "on")
    # 路线包（P3-C）：立项页下拉选的那条路线。校验放在写盘之前——不可见的包（deprecated /
    # 别的端专属）在这里就 400，不会留下一个「界面显示 A 路线、后端按默认路线跑」的项目。
    # client 由前端声明（basic / pro / mini），缺省按 Basic 口径。
    # P3-D 硬约束：立项**必须**带路线（``route_pack_for_create``）。缺 route_pack 时不再回落
    # 默认包——该端可见投影恰好一条才自动选定（mini 今天只有默认包，不该被"必选"卡死），
    # 多条则 400 + ``ROUTE_PACK_REQUIRED``。老项目的读取兼容走另一条路（见
    # ``project_route_pack_id`` / ``default_model_lock_value``），它不构成这里的放行。
    route_client = str(params.get("client") or PACK_LIST_DEFAULT_CLIENT).strip().lower()
    requested_route = str(params.get("route_pack") or "").strip()
    route_pack_id = route_pack_for_create(requested_route, route_client)["id"]
    route_lock = route_lock_value(route_pack_id)
    if hook or route_pack_id:
        from locks import read_locks, write_locks

        lk = read_locks(project_dir(project_id))
        if hook:
            lk["hook_required"] = True
        if route_pack_id:
            # 双写，两条都是既有通道，不新增文件也不新增表列：
            #   locks.route = pack id（真源形态，pack_resolver._lock_value 认 route / route.pack /
            #     pack / model；locks.py 的 _LOCK_KEYS 今天还会把它洗掉——那是并行那路 agent 的收尾）；
            #   locks.model = 该包 alias_of 里的旧锁值，让**今天**的 segment_limit / seam_needed /
            #     clip_limit 立刻按这条路线算（写 pack id 反而会被判成「未登记锁值」落默认档）。
            lk["route"] = route_pack_id
            if route_lock:
                lk["model"] = route_lock
        write_locks(project_dir(project_id), lk)
    try:
        materials = store_materials(project_id, files) if files else []
    except (ValueError, RuntimeError) as error:
        folder = project_dir(project_id)
        if folder.is_dir():
            shutil.rmtree(folder)
        raise RpcError(400, str(error))
    brief = rewrite_brief_material_tokens(brief, materials, files)
    note = intake_note(materials)
    content = brief if not note else brief + "\n\n" + note
    project = {
        "id": project_id,
        "brief": brief,
        "messages": [{"role": "user", "content": content}] if content else [],
        "title": (brief[:24] if brief else "新的一条"),
        "status": "drilling",
        "stage": "正在想方向",
        "script": "",
        "storyboard": "",
        "image_prompts": "",
        "error": None,
        "events": [{"at": created, "message": "正在想方向"}],
        "tasks": [],
        "progress": {
            "percent": 0,
            "phase": "drill_think",
            "message": "正在想方向",
            "debug_llm": debug,
            "debug_stop": stop,
            "soundtrack": soundtrack,
            "lock_machine": True,
            # 立项选定的路线（pack id）。progress 是既有持久通道（progress_json 整块入库，
            # store_rows.COLUMNS 不认的顶层键不会落，所以路线记在这里而不是 project 顶层）。
            # 新项目恒非空（P3-D 硬约束：单包端由服务端自动选定）；读到的空值只可能来自
            # 历史项目，那时按默认包解释（``default_model_lock_value``），不追溯改写。
            "route_pack": route_pack_id,
        },
        "cloud_log": "",
        "prompt_id": "",
        "video_file": "",
        "model": normalize_model(params.get("model")),
        "template": normalize_template(params.get("template")),
        "mode": mode,
        "created_at": created,
        "started_at": created,
        "updated_at": created,
        "finished_at": None,
    }
    owner = (_current_session("user") or {}).get("id") if _auth_active() else None
    # Persist the project mode: store_rows COLUMNS drops unknown project keys,
    # so a sidecar keeps it readable by tick/get/list/decide (docs §1).
    gate_policy.write_mode(project_dir(project_id), mode)
    # Honor the client's UI aspect choice (mini program / web) by locking it at
    # create, so the fast intake aspect stop answers the user's value, not a default.
    aspect_hint = str(params.get("aspect") or "").strip()
    if aspect_hint in ("16:9", "9:16", "21:9"):
        from locks import read_locks, write_locks

        lk = read_locks(project_dir(project_id))
        lk["aspect"] = aspect_hint
        write_locks(project_dir(project_id), lk)
    if owner is not None:
        start_drill(project, user_id=owner)
    else:
        start_drill(project)
    return public_view(read_project(project["id"]))


def rpc_delete_project(params):
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    if read_project(project_id) is None and not project_dir(project_id).is_dir():
        raise RpcError(404, "没有这个项目")
    from end.db import mark_deleted

    # Tombstone first: an in-flight worker upsert must not resurrect the row.
    mark_deleted(project_id)
    # Pause the gate, then signal stop and unblock it so the worker unwinds and
    # exits instead of blocking forever on a paused gate.
    gate_for(project_id).pause("项目已删除")
    request_stop(project_id)
    # Wait for the worker thread to exit AND the queue to drain this project
    # before removing files. A timeout must not rmtree under a live worker:
    # keep the tombstone and ask the caller to retry shortly.
    exited = wait_render_exit(project_id, timeout=10.0)
    queued = agent_queue().state_for(project_id).get("worker_state")
    # In-flight mutating RPCs (e.g. a reference upload's long read_upload) must
    # drain before rmtree; they re-check the tombstone and abort (AL-4).
    rpcs_drained = wait_rpc_exit(project_id, timeout=10.0)
    if not exited or queued or not rpcs_drained:
        raise RpcError(409, "项目正在停止出片，请稍后重试删除")
    with project_lock(project_id):
        # Re-check under the lock: an RPC/worker that slipped in after the
        # drain must force a retry, never a rmtree under a live writer.
        if (
            thread_alive(project_id)
            or rpc_in_flight(project_id)
            or agent_queue().state_for(project_id).get("worker_state")
        ):
            raise RpcError(409, "项目正在停止出片，请稍后重试删除")
        if not delete_project(project_id):
            raise RpcError(404, "没有这个项目")
        forget_project(project_id)
    return {"ok": True, "id": project_id}


def rpc_send_message(params):
    project = _request_project(params)
    if not can_reply(project):
        raise RpcError(409, "还在想上一句，或这条片子已经开始做了")
    text = str(params.get("text") or "").strip()
    if not text:
        raise RpcError(400, "先回答这一个问题")
    messages = list(project.get("messages") or [])
    messages.append({"role": "user", "content": text})
    project["messages"] = messages
    if not project.get("title") or project.get("title") == "新的一条":
        project["title"] = text[:24]
    if params.get("model"):
        project["model"] = normalize_model(params.get("model"))
    project["error"] = None
    write_project(project)
    project = read_project(project["id"]) or project
    if _phase(project) == "lock_wait":
        return answer_lock(project, text)
    if project.get("status") == "gate":
        return answer_gate(project, text)
    if _phase(project) == "aspect_wait":
        picked = text if text in ("16:9", "9:16", "21:9") else locked_aspect(text)
        if not picked:
            messages.append(
                {
                    "role": "assistant",
                    "content": "先选一个画幅：16:9、9:16 或 21:9。",
                    "options": ["16:9", "9:16", "21:9", "其他"],
                }
            )
            project["messages"] = messages
            write_project(project)
            return public_view(project)
        _store_aspect(project, picked)
        project = read_project(project["id"]) or project
        if wants_render(text):
            return _start_explicit_render(project)
        finish_prompts_ready(project)
        return public_view(read_project(project["id"]))
    if prompts_ready(project):
        if wants_render(text):
            return _start_explicit_render(project)
        messages.append(
            {
                "role": "assistant",
                "content": "提示词已经就绪。要出图出片，点按钮或发送「出图」。",
            }
        )
        project["messages"] = messages
        write_project(project)
        return public_view(project)
    start_drill(project)
    return public_view(read_project(project["id"]))


def rpc_render(params):
    project = _request_project(params)
    if not prompts_ready(project) and not (
        project.get("status") == "drilling" and _phase(project) == "aspect_wait"
    ) and not _explicit_render_recovery(project):
        raise RpcError(409, "提示词还没就绪")
    return _start_explicit_render(project)


def rpc_control(action, params):
    project = _request_project(params)
    try:
        if action == "pause":
            pause_render(project)
        elif action == "resume":
            resume_render(project)
        else:
            reset_render(project)
    except RuntimeError as error:
        raise RpcError(409, str(error))
    return public_view(read_project(project["id"]))


def rpc_retouch(params):
    """Revise one rendered still or shot from a feeling, then preview the affected steps."""
    from end.retouch import accept_retouch

    project_id = str((params or {}).get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    try:
        project = accept_retouch(
            project_id,
            (params or {}).get("node"),
            (params or {}).get("target_id"),
            (params or {}).get("suggestion"),
        )
    except KeyError as error:
        raise RpcError(404, str(error))
    except ValueError as error:
        raise RpcError(400, str(error))
    except RuntimeError as error:
        raise RpcError(409, str(error))
    return public_view(project or read_project(project_id))


def rpc_rerun(params):
    """Rerun one still or shot. Omitted grade is preview; 出成片档 sends generate."""
    from end.retouch import rerun_selected

    project_id = str((params or {}).get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    try:
        view = rerun_selected(
            project_id,
            (params or {}).get("node"),
            (params or {}).get("target_id"),
            (params or {}).get("grade") if "grade" in (params or {}) else None,
        )
    except KeyError as error:
        raise RpcError(404, str(error))
    except ValueError as error:
        raise RpcError(400, str(error))
    except RuntimeError as error:
        raise RpcError(409, str(error))
    if view is None:
        return public_view(read_project(project_id))
    return view


def _revision_call(fn):
    from end.script_revision import RevisionError

    try:
        return fn()
    except RevisionError as error:
        data = {
            "reason": error.reason,
            "retryable": error.retryable,
            "saved": error.saved,
            "retry_same_key": error.retry_same_key,
            "official_saved": error.official_saved,
        }
        if getattr(error, "model_remaining", None) is not None:
            data["model_remaining"] = error.model_remaining
        raise RpcError(error.code, error.message, data)


def rpc_script_revision_get(params):
    project_id = str((params or {}).get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    from end.script_revision import revision_get

    return revision_get(project)


def rpc_script_revision_save(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    from end.script_revision import revision_save

    return _revision_call(lambda: revision_save(
        project,
        params.get("text"),
        params.get("base_token"),
        params.get("idempotency_key"),
        params.get("source") or "",
        params.get("opinion_id"),
        params.get("opinion_revision"),
    ))


def rpc_script_revision_retry(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    from end.script_revision import revision_retry

    return _revision_call(lambda: revision_retry(project, params.get("base_token")))


def rpc_script_opinion(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    from end.script_opinion import submit_opinion

    return _revision_call(lambda: submit_opinion(
        project, params.get("base"), params.get("opinion"), params.get("base_token"), params.get("idempotency_key"),
    ))


def rpc_script_opinion_retry(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False})
    from end.script_opinion import retry_opinion

    return _revision_call(lambda: retry_opinion(project, params.get("base_token")))


def _continue_accepted_script(project):
    """Queue the next prompt stage. Does not render and does not mark the review passed."""
    from end.script_revision import RevisionError
    from end.stage_runner import accept_pipeline

    project = read_project(project["id"]) or project
    folder, locks = _lock_inputs(project)
    progress = project.get("progress") or {}
    pipeline = dict(progress.get("pipeline") or {})
    semantic = pipeline.get("semantic_status")
    pipeline["human_release"] = True
    pipeline["passed"] = True
    pipeline["current"] = "script"
    pipeline["action"] = "wait"
    pipeline["retry_write"] = False
    if semantic:
        pipeline["semantic_status"] = semantic
    pipeline, _action = accept_pipeline(pipeline, locks, folder=folder, brief=project.get("brief") or "")
    if pipeline.get("action") == "wait" and pipeline.get("current") == "script":
        raise RevisionError(409, "这一稿还不能进入下一段", "continue_not_queued", True, True, True, False)
    stage = "finish" if pipeline.get("action") == "finish" else str(pipeline.get("current") or "")
    label = MACHINE_GATE if pipeline.get("action") == "finish" else "下一段"
    remember(
        project,
        "writing",
        label,
        progress={
            "percent": int(progress.get("percent") or 48),
            "phase": "writing",
            "message": label,
            "lock_machine": True,
            "pipeline": pipeline,
            "question": None,
        },
    )
    queued = submit_agent_task(Task("write", project["id"], {"debug_llm": bool(progress.get("debug_llm"))}))
    if not queued:
        return {"continue_stage": stage, "continue_paid": False, "queued": False, "already": True}
    return {"continue_stage": stage, "continue_paid": False, "queued": True, "already": False}


def rpc_script_accept(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False, "official_saved": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False, "official_saved": False})
    from end.script_accept import accept_as_is

    return _revision_call(lambda: accept_as_is(project, params, _continue_accepted_script))


def rpc_script_accept_retry(params):
    params = params or {}
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False, "official_saved": False})
    project = read_project(project_id)
    if project is None:
        raise RpcError(404, "没有这个项目", {"reason": "not_found", "retryable": False, "saved": False, "retry_same_key": False, "official_saved": False})
    from end.script_accept import accept_retry

    return _revision_call(lambda: accept_retry(project, params.get("base_token"), _continue_accepted_script))


def run_script_revision_review(project_id):
    """Full script review for a human manuscript. Does not repair or generate."""
    project = read_project(project_id)
    if project is None:
        return
    try:
        _present_script_gate(read_project(project_id) or project, force=True)
    except Exception as error:
        fail_project(project_id, error)


def rpc_save_content(params):
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    body = {}
    for key in ("script", "storyboard", "assets"):
        if key in params:
            body[key] = params[key]
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_CONTENT_BYTES:
        raise RpcError(413, "内容太大")
    try:
        save_project_content(project_id, body)
    except KeyError as error:
        raise RpcError(404, str(error))
    except ValueError as error:
        raise RpcError(400, str(error))
    return public_view(read_project(project_id))


def rpc_set_asset_image(params):
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    try:
        data = decode_image_b64(params.get("data_base64"))
    except ValueError as error:
        raise RpcError(400, str(error))
    if len(data) > MAX_ASSET_IMAGE_BYTES:
        raise RpcError(413, "图片太大")
    try:
        save_asset_image(
            project_id,
            str(params.get("asset_id") or ""),
            data,
            params.get("mode"),
        )
    except KeyError as error:
        raise RpcError(404, str(error))
    except (ValueError, RuntimeError) as error:
        raise RpcError(400, str(error))
    return public_view(read_project(project_id))


def rpc_replay(params):
    """Restore one saved process and start the next stage."""
    from end.stage_runner import _GATE_LABEL, _GATE_PHASE, _PERCENT, _gate_copy
    from end.trace import restore_trace

    project = _request_project(params)
    if project.get("status") in ("writing", "building", "rendering"):
        raise RpcError(409, "这一步还在写，完成后再重放")
    trace_id = str((params or {}).get("trace_id") or "")
    folder = project_dir(project["id"])
    with project_lock(project["id"]):
        fresh = read_project(project["id"])
        if fresh is None:
            raise RpcError(404, "没有这个项目")
        if fresh.get("status") in ("writing", "building", "rendering"):
            raise RpcError(409, "这一步还在写，完成后再重放")
        locks = read_locks(folder)
        pipeline = dict((fresh.get("progress") or {}).get("pipeline") or {})
        try:
            plan = restore_trace(folder, trace_id, locks, pipeline.get("only") or "")
        except ValueError as error:
            raise RpcError(400, str(error))
        spec = load_spec(fresh["id"]) or {}
        fresh["script"] = str(spec.get("script") or "")
        fresh["storyboard"] = str(spec.get("storyboard") or "")
        fresh["image_prompts"] = str(spec.get("image_prompts") or "")
        if spec.get("title"):
            fresh["title"] = str(spec.get("title"))
        fresh["error"] = None
        fresh["finished_at"] = None
        messages = list(fresh.get("messages") or [])
        pipeline["accepted"] = list(plan.get("accepted") or [])
        pipeline["current"] = plan.get("current") or ""
        pipeline["action"] = plan.get("action") or "wait"
        if plan.get("script_from"):
            pipeline["script_from"] = plan["script_from"]
        else:
            pipeline.pop("script_from", None)
        passed = bool(plan.get("passed", True))
        report = str(plan.get("report") or "")
        pipeline["passed"] = passed
        pipeline["report"] = "" if passed else report
        pipeline["repair"] = "" if passed else report
        pipeline["retry_write"] = False
        pipeline["repairs"] = 0
        pipeline["check"] = "" if passed else "machine"
        pipeline["revise_note"] = ""
        kept_progress = fresh.get("progress") or {}
        if plan.get("action") == "write":
            messages.append(
                {
                    "role": "assistant",
                    "content": "已恢复「%s」。接下来%s。" % (plan.get("label") or "这一次", plan.get("write_label") or "写下一段"),
                }
            )
            fresh["messages"] = messages
            gate_for(fresh["id"]).resume()
            remember(
                fresh,
                "writing",
                plan.get("write_label") or "下一段",
                progress={
                    "percent": _PERCENT.get(plan.get("next") or "", 50),
                    "phase": "writing",
                    "message": plan.get("write_label") or "下一段",
                    "lock_machine": True,
                    "pipeline": pipeline,
                    "question": None,
                    "debug_llm": bool(kept_progress.get("debug_llm")),
                    "debug_stop": kept_progress.get("debug_stop") or "",
                },
            )
            submit_agent_task(Task("write", fresh["id"], {"debug_llm": bool(kept_progress.get("debug_llm"))}))
        else:
            gate_stage = plan.get("stage") if plan.get("stage") in _GATE_PHASE else "script"
            reply, options = _gate_copy(gate_stage, passed, report, 0, has_draft=True)
            messages.append(
                {
                    "role": "assistant",
                    "content": "已恢复「%s」。%s" % (plan.get("label") or "这一次", reply),
                    "options": list(options or []),
                }
            )
            fresh["messages"] = messages
            remember(
                fresh,
                "gate",
                _GATE_LABEL.get(gate_stage, "停在门上"),
                progress={
                    "percent": _PERCENT.get(gate_stage, 76),
                    "phase": _GATE_PHASE.get(gate_stage, "gate_fail"),
                    "message": reply,
                    "lock_machine": True,
                    "pipeline": pipeline,
                    "question": None,
                    "debug_llm": bool(kept_progress.get("debug_llm")),
                    "debug_stop": kept_progress.get("debug_stop") or "",
                },
            )
    return public_view(read_project(project["id"]) or project)


def rpc_logs(params):
    project_id = str(params.get("id") or "")
    if not valid_id(project_id):
        raise RpcError(404, "没有这个项目")
    try:
        return project_logs(project_id)
    except KeyError as error:
        raise RpcError(404, str(error))


# --- Account system (phase 1) ---------------------------------------------
# Sessions ride in HttpOnly cookies (user product) or a Bearer token (admin
# BFF). Enforcement is gated by AIVIDEO_REQUIRE_AUTH=off|log|require and only
# active when PostgreSQL is configured; SQLite mode keeps the legacy behavior.

USER_COOKIE = "aivideo_user"
ADMIN_COOKIE = "aivideo_admin"
_REQUEST_CTX = contextvars.ContextVar("aivideo_request", default=None)


def auth_mode():
    mode = str(os.environ.get("AIVIDEO_REQUIRE_AUTH") or "off").strip().lower()
    return mode if mode in ("off", "log", "require") else "off"


def _auth_active():
    from end import pg_store

    return pg_store.enabled() and auth_mode() != "off"


def _session_from_request(request, audience):
    from end import auth

    if not request:
        return None
    token = ""
    if audience == "admin":
        header = str(request.get("authorization") or "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
        if not token:
            token = (request.get("cookies") or {}).get(ADMIN_COOKIE, "")
    else:
        token = (request.get("cookies") or {}).get(USER_COOKIE, "")
    if not token:
        return None
    try:
        return auth.session_user(token, audience)
    except Exception:
        return None


def _current_session(audience="user"):
    return _session_from_request(_REQUEST_CTX.get(), audience)


def _owner_mismatch(project_id, user):
    """Single owner predicate shared by the RPC gate and the /media/ guard.

    Legacy ownerless rows are admin-only (design D3): no user session matches
    them. Inactive auth or a missing user session never mismatches here; each
    caller decides what that means (RPC pass-through vs media admin bypass).
    """
    if user is None or not _auth_active():
        return False
    from end import pg_store

    return pg_store.project_owner(project_id) != user["id"]


def _check_owner(project_id, user):
    """Owner enforcement. Legacy ownerless rows are admin-only (design D3)."""
    if _owner_mismatch(project_id, user):
        raise RpcError(404, "没有这个项目")


def _cookie_header(name, token, max_age, secure=False):
    parts = ["%s=%s" % (name, token), "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=%d" % int(max_age)]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


WX_CODE2SESSION_URL = "https://api.weixin.qq.com/sns/jscode2session"
WX_DEV_WXID_RE = re.compile(r"^[a-f0-9]{24}$")


def _wx_dev_login_allowed():
    """The unverified wxid fallback is opt-in; require mode stays closed by default."""
    flag = str(os.environ.get("AIVIDEO_WX_DEV_LOGIN") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    return auth_mode() != "require"


def _resolve_wx_openid(params):
    """code2Session when WX_APPID/WX_SECRET are set; controlled dev wxid otherwise."""
    import urllib.parse
    import urllib.request

    params = params or {}
    code = str(params.get("code") or "").strip()
    wxid = str(params.get("wxid") or "").strip().lower()
    appid = str(os.environ.get("WX_APPID") or "").strip()
    secret = str(os.environ.get("WX_SECRET") or "").strip()
    if appid and secret:
        if not code:
            raise RpcError(400, "缺少微信登录 code")
        query = urllib.parse.urlencode(
            {"appid": appid, "secret": secret, "js_code": code, "grant_type": "authorization_code"}
        )
        try:
            with urllib.request.urlopen(WX_CODE2SESSION_URL + "?" + query, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except RpcError:
            raise
        except Exception as error:
            raise RpcError(502, "微信登录接口异常：%s" % error)
        openid = str(body.get("openid") or "")
        if not openid:
            raise RpcError(401, "微信登录失败：%s" % (body.get("errmsg") or "code 无效"))
        return openid
    if not _wx_dev_login_allowed():
        raise RpcError(503, "微信登录未配置（需 WX_APPID/WX_SECRET，或本地开启 AIVIDEO_WX_DEV_LOGIN）")
    if not WX_DEV_WXID_RE.match(wxid):
        raise RpcError(400, "微信身份标识不合法")
    return wxid


def _auth_rpc(method, params):
    from end import auth, pg_store

    ctx = _REQUEST_CTX.get()
    ctx = ctx if ctx is not None else {}
    if method == "auth.me":
        user = _current_session("user") if pg_store.enabled() else None
        return {"user": user, "required": bool(pg_store.enabled() and auth_mode() == "require")}
    if method == "auth.admin_me":
        return {"user": _current_session("admin") if pg_store.enabled() else None}
    if not pg_store.enabled():
        raise RpcError(503, "账户系统未启用（需要 PostgreSQL）")
    try:
        if method == "auth.login":
            token, user = auth.login(
                params.get("username"), params.get("password"),
                audience="user", ip=ctx.get("ip", ""), user_agent=ctx.get("ua", ""),
            )
            ctx.setdefault("set_cookies", []).append(
                _cookie_header(USER_COOKIE, token, auth.USER_SESSION_TTL.total_seconds(), ctx.get("secure"))
            )
            return user
        if method == "auth.wx_login":
            openid = _resolve_wx_openid(params)
            token, user = auth.wx_login(
                openid, ip=ctx.get("ip", ""), user_agent=ctx.get("ua", ""),
            )
            ctx.setdefault("set_cookies", []).append(
                _cookie_header(USER_COOKIE, token, auth.USER_SESSION_TTL.total_seconds(), ctx.get("secure"))
            )
            return user
        if method == "auth.admin_login":
            token, user = auth.login(
                params.get("username"), params.get("password"),
                audience="admin", ip=ctx.get("ip", ""), user_agent=ctx.get("ua", ""),
            )
            ctx.setdefault("set_cookies", []).append(
                _cookie_header(ADMIN_COOKIE, token, auth.ADMIN_SESSION_TTL.total_seconds(), ctx.get("secure"))
            )
            return user
        if method == "auth.logout":
            auth.logout((ctx.get("cookies") or {}).get(USER_COOKIE, ""), "user")
            ctx.setdefault("set_cookies", []).append(_cookie_header(USER_COOKIE, "", 0, ctx.get("secure")))
            return {"ok": True}
        if method == "auth.admin_logout":
            auth.logout((ctx.get("cookies") or {}).get(ADMIN_COOKIE, ""), "admin")
            ctx.setdefault("set_cookies", []).append(_cookie_header(ADMIN_COOKIE, "", 0, ctx.get("secure")))
            return {"ok": True}
        if method == "auth.admin_change_password":
            admin = _current_session("admin")
            if admin is None:
                raise RpcError(401, "需要运营登录")
            auth.change_password(admin["id"], params.get("old_password"), params.get("new_password"))
            ctx.setdefault("set_cookies", []).append(_cookie_header(ADMIN_COOKIE, "", 0, ctx.get("secure")))
            return {"ok": True}
        if method == "auth.change_password":
            user = _current_session("user")
            if user is None:
                raise RpcError(401, "需要登录")
            auth.change_password(user["id"], params.get("old_password"), params.get("new_password"))
            ctx.setdefault("set_cookies", []).append(_cookie_header(USER_COOKIE, "", 0, ctx.get("secure")))
            return {"ok": True}
    except auth.AuthError as error:
        raise RpcError(error.code, str(error))
    raise RpcError(-32601, "没有这个接口")


def _admin_rpc(method, params):
    from end import auth, pg_store

    if not pg_store.enabled():
        raise RpcError(503, "账户系统未启用（需要 PostgreSQL）")
    admin = _current_session("admin")
    if admin is None:
        raise RpcError(401, "需要运营登录")
    try:
        if method == "admin.users.list":
            return auth.list_users()
        if method == "admin.users.create":
            return auth.create_user(
                params.get("username"), params.get("password"),
                role=params.get("role") or "user",
            )
        if method == "admin.users.disable":
            auth.set_disabled(int(params.get("id")), True)
            return {"ok": True}
        if method == "admin.users.enable":
            auth.set_disabled(int(params.get("id")), False)
            return {"ok": True}
        if method == "admin.users.reset_password":
            auth.reset_password(int(params.get("id")), params.get("password"))
            return {"ok": True}
        if method == "admin.projects.list":
            user_id = params.get("user_id")
            rows = list_project_summaries(user_id=int(user_id) if user_id is not None else None)
            for row in rows:
                row["user_id"] = pg_store.project_owner(row["id"])
            return rows
    except auth.AuthError as error:
        raise RpcError(error.code, str(error))
    except (TypeError, ValueError):
        raise RpcError(400, "参数不对")
    raise RpcError(-32601, "没有这个接口")


def _build_request_ctx(handler):
    cookies = SimpleCookie()
    try:
        cookies.load(handler.headers.get("Cookie") or "")
    except Exception:
        pass
    return {
        "cookies": {key: morsel.value for key, morsel in cookies.items()},
        "authorization": handler.headers.get("Authorization") or "",
        "ip": handler.client_address[0] if handler.client_address else "",
        "ua": handler.headers.get("User-Agent") or "",
        "secure": handler.headers.get("X-Forwarded-Proto") == "https"
        or os.environ.get("AIVIDEO_SECURE_COOKIES") == "1",
        "set_cookies": [],
    }


# AR-05: declarative RPC registry. rpc_call dispatches the project/config
# surface by table lookup, and the ownership/admin gates derive from the
# entries instead of method-name prefixes. front/methods.js is generated
# from this table (scripts/gen_rpc_manifest.py); tests/test_rpc_contract.py
# pins the front-end, the table, and the manifest together.
#
# Fields per entry:
#   handler      callable(params). Lambdas resolve module globals at call
#                time so patch("end.server.rpc_*") keeps working in tests.
#   audience     auth surface: "user" = user product surface (in require
#                mode an admin session alone is rejected, design §4);
#                "any" = any session passes (config.get); "admin" = admin
#                BFF surface. auth.* entries list the surface they serve.
#   owner_param  params key carrying the project id for the central
#                ownership gate; None = no id-based gate.
#   admin_only   require mode additionally demands an admin session (D8).
#   track        AL-4 in-flight counting so projects.delete can drain long
#                uploads. create mints a fresh id; delete is the drainer
#                itself — neither tracks.
#
# auth./admin. names are registered for the manifest but dispatched by their
# family routers (_auth_rpc/_admin_rpc): those keep the 503/401/AuthError
# semantics even for unknown family names.
METHODS = {
    "config.get": {"handler": lambda p: rpc_config(p), "audience": "any", "owner_param": None, "admin_only": False, "track": False},
    # 路线投影（P3-C）：立项页的路线下拉。无项目 id、无内部地址（后端主机仍只在 config.get 的
    # admin 分支里出，见 rpc_config 的抹除），所以与 config.get 同格 audience=any。
    "video.packs.list": {"handler": lambda p: rpc_video_packs(p), "audience": "any", "owner_param": None, "admin_only": False, "track": False},
    "brief.optimize": {"handler": lambda p: rpc_optimize_brief(p), "audience": "any", "owner_param": None, "admin_only": False, "track": False},
    "projects.list": {"handler": lambda p: rpc_list_projects(p), "audience": "user", "owner_param": None, "admin_only": False, "track": True},
    "projects.get": {"handler": lambda p: rpc_get_project(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.tick": {"handler": lambda p: rpc_tick_project(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "policy.decide": {"handler": lambda p: rpc_policy_decide(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.media_urls": {"handler": lambda p: rpc_media_urls(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "feed.package": {"handler": lambda p: rpc_feed_package(p), "audience": "user", "owner_param": "projectId", "admin_only": False, "track": True},
    "projects.create": {"handler": lambda p: rpc_create_project(p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "projects.delete": {"handler": lambda p: rpc_delete_project(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": False},
    "projects.send_message": {"handler": lambda p: rpc_send_message(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.render": {"handler": lambda p: rpc_render(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.pause": {"handler": lambda p: rpc_control("pause", p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.resume": {"handler": lambda p: rpc_control("resume", p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.reset": {"handler": lambda p: rpc_control("reset", p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.save_content": {"handler": lambda p: rpc_save_content(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.get": {"handler": lambda p: rpc_script_revision_get(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.save": {"handler": lambda p: rpc_script_revision_save(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.retry_review": {"handler": lambda p: rpc_script_revision_retry(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.opinion": {"handler": lambda p: rpc_script_opinion(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.opinion_retry": {"handler": lambda p: rpc_script_opinion_retry(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.accept_as_is": {"handler": lambda p: rpc_script_accept(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.script_revision.accept_retry": {"handler": lambda p: rpc_script_accept_retry(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.retouch": {"handler": lambda p: rpc_retouch(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.rerun": {"handler": lambda p: rpc_rerun(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.set_asset_image": {"handler": lambda p: rpc_set_asset_image(p), "audience": "user", "owner_param": "id", "admin_only": False, "track": True},
    "projects.logs": {"handler": lambda p: rpc_logs(p), "audience": "user", "owner_param": "id", "admin_only": True, "track": True},
    "projects.replay": {"handler": lambda p: rpc_replay(p), "audience": "user", "owner_param": "id", "admin_only": True, "track": True},
    "auth.me": {"handler": lambda p: _auth_rpc("auth.me", p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "auth.admin_me": {"handler": lambda p: _auth_rpc("auth.admin_me", p), "audience": "admin", "owner_param": None, "admin_only": False, "track": False},
    "auth.login": {"handler": lambda p: _auth_rpc("auth.login", p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "auth.wx_login": {"handler": lambda p: _auth_rpc("auth.wx_login", p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "auth.admin_login": {"handler": lambda p: _auth_rpc("auth.admin_login", p), "audience": "admin", "owner_param": None, "admin_only": False, "track": False},
    "auth.logout": {"handler": lambda p: _auth_rpc("auth.logout", p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "auth.admin_logout": {"handler": lambda p: _auth_rpc("auth.admin_logout", p), "audience": "admin", "owner_param": None, "admin_only": False, "track": False},
    "auth.change_password": {"handler": lambda p: _auth_rpc("auth.change_password", p), "audience": "user", "owner_param": None, "admin_only": False, "track": False},
    "auth.admin_change_password": {"handler": lambda p: _auth_rpc("auth.admin_change_password", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.users.list": {"handler": lambda p: _admin_rpc("admin.users.list", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.users.create": {"handler": lambda p: _admin_rpc("admin.users.create", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.users.disable": {"handler": lambda p: _admin_rpc("admin.users.disable", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.users.enable": {"handler": lambda p: _admin_rpc("admin.users.enable", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.users.reset_password": {"handler": lambda p: _admin_rpc("admin.users.reset_password", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
    "admin.projects.list": {"handler": lambda p: _admin_rpc("admin.projects.list", p), "audience": "admin", "owner_param": None, "admin_only": True, "track": False},
}

# Fail-closed gate spec for unregistered projects.* names: they must pass the
# same ownership gate before -32601, so a missing table row can never become
# an ownership bypass (legacy prefix behavior, kept deliberately).
_UNKNOWN_PROJECT_ENTRY = {"handler": None, "audience": "user", "owner_param": "id", "admin_only": False, "track": True}

def rpc_call(method, params):
    # Session families keep their own routers (and their 503/401 semantics
    # for unknown family names); every other method is table-dispatched.
    if method.startswith("auth."):
        return _auth_rpc(method, params)
    if method.startswith("admin."):
        return _admin_rpc(method, params)
    entry = METHODS.get(method)
    if entry is None and method.startswith("projects."):
        entry = _UNKNOWN_PROJECT_ENTRY
    if _auth_active():
        user = _current_session("user")
        if user is None and auth_mode() == "require":
            admin = _current_session("admin")
            if admin is None:
                raise RpcError(401, "需要登录")
            # Admin sessions use admin.* for cross-user reads; the user
            # project surface stays user-only (design §4).
            if entry is not None and entry["audience"] == "user":
                raise RpcError(401, "用户接口需要用户登录")
        # Debug/process surfaces are admin-only (design D8).
        if entry is not None and entry["admin_only"] and auth_mode() == "require":
            if _current_session("admin") is None:
                raise RpcError(403, "仅运营可用")
        # Central ownership gate for every id-based project method.
        if entry is not None and entry["owner_param"]:
            project_id = str((params or {}).get(entry["owner_param"]) or "")
            if valid_id(project_id):
                _check_owner(project_id, user)
    if entry is None:
        raise RpcError(-32601, "没有这个接口")
    handler = entry["handler"]
    if entry["track"]:
        # AL-4: count every in-flight id-based project RPC so projects.delete
        # can wait for long uploads (read_upload) before removing files.
        # create mints a fresh id; delete is the drainer itself — neither tracks.
        project_id = str((params or {}).get(entry["owner_param"] or "id") or "")
        with track_project_rpc(project_id if valid_id(project_id) else ""):
            if handler is None:
                raise RpcError(-32601, "没有这个接口")
            return handler(params)
    if handler is None:
        raise RpcError(-32601, "没有这个接口")
    return handler(params)



# HTTP transport moved to end/http_transport.py (AR-02, batch 4). Re-exported
# for the same patch targets; main() stays below. _STATIC_GZIP_CACHE keeps
# single ownership here (tests rebind server._STATIC_GZIP_CACHE).
from end.http_transport import (
    Handler,
    _ASSET_REF_RE,
    _COMPRESSIBLE_TYPES,
    _CONTENT_HASH_LENGTH,
    _CONTENT_HASH_QUERY,
    _GZIP_CACHE_MAX_BYTES,
    _GZIP_CACHE_MAX_ENTRIES,
    _GzipBodyCache,
    _HASHABLE_ASSET_SUFFIXES,
    _IMMUTABLE_CACHE,
    _MAX_GZIP_SOURCE_BYTES,
    _MEDIA_CHUNK,
    _MIN_GZIP_BYTES,
    _REVALIDATE_CACHE,
    _accepts_gzip,
    _etag_for,
    _file_etag,
    _gzip_body,
    _if_none_match,
    _if_range_allows,
    _is_compressible,
    _local_static_asset_path,
    _media_type,
    _parse_bytes_range,
    _send_media_file,
    _url_with_content_hash,
    cache_control_for_static,
    content_hash_for_bytes,
    content_hash_matches_file,
    negotiate_gzip,
    requested_content_hash,
    rewrite_html_asset_urls,
)

_STATIC_GZIP_CACHE = _GzipBodyCache()


def _load_env_file():
    """Local runs (nohup/restart.sh) don't get .env injected like compose does.
    Load it once at startup without overriding real environment variables."""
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
            if key and key not in os.environ:
                os.environ[key] = value.strip().strip('"').strip("'")
    except OSError:
        pass


def main():
    from end.ai_client import endpoint
    from end import pg_store

    _load_env_file()
    if auth_mode() == "require" and not pg_store.enabled():
        raise SystemExit("AIVIDEO_REQUIRE_AUTH=require 需要配置 AIVIDEO_PG_DSN（账户系统依赖 PostgreSQL）")
    if pg_store.enabled():
        pg_store.pool()  # run migrations before serving
    connect()
    DATA.mkdir(parents=True, exist_ok=True)
    ai_url = endpoint()
    start_agent_workers()
    resumed = resume_rendering_projects()
    agent_resumed = resume_agent_tasks()
    gate_resumed = resume_machine_gate_projects()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    note = ""
    if env_debug_llm():
        note += "  DEBUG_LLM=on"
    if resumed:
        note += "  resumed=%s" % resumed
    if agent_resumed:
        note += "  agent_resumed=%s" % agent_resumed
    if gate_resumed:
        note += "  gate_resumed=%s" % gate_resumed
    print(
        "AiVideo http://%s:%s  (%s)  ai=%s  agent_workers=%s%s"
        % (HOST, PORT, "pg" if pg_store.enabled() else "sqlite %s" % (ROOT / "data" / "aivideo.db"), ai_url, agent_queue().workers, note)
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
