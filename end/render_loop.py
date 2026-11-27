"""Local render: MiniMax stills, video clips, ffmpeg join, optional Qwen narration, then write 字幕.ass."""

import base64
import contextlib
import json
import logging
import math
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from end.soundtrack import lay_soundtrack, normalize_soundtrack, soundtrack_enabled
from end.workflow_from_spec import collect_steps, ordered_assets
from end.image_store import get_image_store, valid_image_filename

log = logging.getLogger(__name__)

ASPECT_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")


def _probe_media_url(url):
    request = urllib.request.Request(str(url), headers={"Range": "bytes=0-15"})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            chunk = response.read(16)
            return {
                "status": getattr(response, "status", 200),
                "type": response.headers.get("Content-Type"),
                "length": response.headers.get("Content-Length"),
                "magic": chunk[:8].hex(),
            }
    except Exception as error:
        body = ""
        reader = getattr(error, "read", None)
        if reader:
            try:
                body = reader(180).decode("utf-8", "replace")
            except Exception:
                body = ""
        return {"status": getattr(error, "code", None), "error": str(error)[:180], "body": body}

MAX_ATTEMPTS = 5
IMAGE_POLL_SEC = 4
VIDEO_POLL_SEC = 10
# Reference stills stay at least 240px on each side before an edit submit.
MIN_REFERENCE_SIDE = 240
FACE_LOCK = "参考图是同一身份的定妆，必须锁定同一张脸和外形，不要换脸。\n"
TRANSIENT_HTTP = {429, 502, 503, 504}
IMAGE_SUCCESS = {"SUCCEEDED"}
IMAGE_FAILURE = {"FAILED", "NOT_FOUND"}
VIDEO_SUCCESS = {"completed"}
VIDEO_FAILURE = {"failed"}

def remote_status_text(kind, status):
    """User-visible poll status for the current MiniMax / Wan path.

    This is not End worker-queue copy, and it does not say 云端排队中.
    """
    name = str(status or "").strip()
    key = name.lower()
    if kind == "image":
        mapping = {
            "pending": "排队生图",
            "queued": "排队生图",
            "allocated": "正在生图",
            "running": "正在生图",
            "executing": "正在生图",
            "in_progress": "正在生图",
        }
    else:
        mapping = {
            "pending": "排队出片",
            "queued": "排队出片",
            "allocated": "正在出片",
            "running": "正在出片",
            "executing": "正在出片",
            "in_progress": "正在出片",
        }
    return mapping.get(key) or name

SUBTITLE_FONT = "Noto Sans CJK SC"
SUBTITLE_FONTS_DIR = "/usr/share/fonts/opentype/noto"
FRAME_WIDTH = 768
FRAME_HEIGHT = 1344
H3_MAX_REFERENCE_IMAGES = 9
FRAME_SIZES = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "21:9": (1792, 768),
}
CAPTION_LIMIT = 12
_INNER_PUNCT = "，。、；："

_GUARD = threading.Lock()
_LOCKS = {}
_GATES = {}
_THREADS = {}
_STOP_EVENTS = {}
# In-flight mutating RPCs per project (AL-4). Long uploads outlive the render
# worker wait; rpc_delete_project must drain these before removing files.
_RPC_COUNTS = {}


class RenderCancelled(RuntimeError):
    """The project was deleted; the worker must unwind and exit without writing."""


class PauseGate(object):
    def __init__(self):
        self._event = threading.Event()
        self._event.set()
        self.blocked = threading.Event()
        self.reason = ""

    def pause(self, reason=""):
        if reason:
            self.reason = reason
        self._event.clear()

    def resume(self):
        self._event.set()

    def is_running(self):
        return self._event.is_set()

    def wait(self):
        if self._event.is_set():
            return
        self.blocked.set()
        self._event.wait()
        self.blocked.clear()


def project_lock(project_id):
    with _GUARD:
        lock = _LOCKS.get(project_id)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[project_id] = lock
        return lock


def gate_for(project_id):
    with _GUARD:
        gate = _GATES.get(project_id)
        if gate is None:
            gate = PauseGate()
            _GATES[project_id] = gate
        return gate


def is_running(project_id):
    with _GUARD:
        gate = _GATES.get(project_id)
    if gate is None:
        return True
    return gate.is_running()


def register_thread(project_id, thread=None):
    if not project_id:
        return
    with _GUARD:
        _THREADS[project_id] = thread or threading.current_thread()


def unregister_thread(project_id):
    """Drop the registration when the registered worker itself unwinds.

    Pool threads live for the whole process, so a registration left behind
    would make thread_alive() forever true and wait_render_exit() useless.
    Only the registered thread may clear its own entry.
    """
    if not project_id:
        return
    with _GUARD:
        thread = _THREADS.get(project_id)
        if thread is not None and thread is threading.current_thread():
            _THREADS.pop(project_id, None)


def forget_project(project_id):
    """Clear every per-project registry entry after a confirmed delete.

    Keeps long-running servers from accumulating gates/locks/events, and a
    reused id (e.g. migration import) from inheriting a stale stop event.
    """
    if not project_id:
        return
    with _GUARD:
        _LOCKS.pop(project_id, None)
        _GATES.pop(project_id, None)
        _THREADS.pop(project_id, None)
        _STOP_EVENTS.pop(project_id, None)
        _RPC_COUNTS.pop(project_id, None)


def thread_alive(project_id):
    with _GUARD:
        thread = _THREADS.get(project_id)
    return thread is not None and thread.is_alive()


def thread_is_current(project_id):
    """True when this thread is the one registered for the project."""
    with _GUARD:
        thread = _THREADS.get(project_id)
    return thread is not None and thread is threading.current_thread()


def stop_event_for(project_id):
    with _GUARD:
        event = _STOP_EVENTS.get(project_id)
        if event is None:
            event = threading.Event()
            _STOP_EVENTS[project_id] = event
        return event


def request_stop(project_id):
    """Ask the registered worker to exit, and unblock a paused gate so it can notice.

    Pausing alone would block the worker forever; the stop flag makes its next
    sleep / pause check raise RenderCancelled so the thread actually terminates.
    """
    stop_event_for(project_id).set()
    gate_for(project_id).resume()


def render_stopped(project_id):
    with _GUARD:
        event = _STOP_EVENTS.get(project_id)
    return bool(event is not None and event.is_set())


def clear_stop(project_id):
    with _GUARD:
        _STOP_EVENTS.pop(project_id, None)


def wait_render_exit(project_id, timeout=10.0):
    """Block until the registered worker thread is gone, or the timeout expires.

    Returns True when no worker is alive. Callers delete files only after this,
    so a winding-down worker cannot recreate the folder behind the delete.
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    while thread_alive(project_id):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


@contextlib.contextmanager
def track_project_rpc(project_id):
    """Count one in-flight mutating RPC so delete can wait for it (AL-4).

    A reference upload's read_upload can run far longer than the delete wait;
    without this count rpc_delete_project could rmtree while the RPC is still
    writing, and the RPC would then recreate the deleted folder.
    """
    if project_id:
        with _GUARD:
            _RPC_COUNTS[project_id] = _RPC_COUNTS.get(project_id, 0) + 1
    try:
        yield
    finally:
        if project_id:
            with _GUARD:
                left = _RPC_COUNTS.get(project_id, 0) - 1
                if left > 0:
                    _RPC_COUNTS[project_id] = left
                else:
                    _RPC_COUNTS.pop(project_id, None)


def rpc_in_flight(project_id):
    with _GUARD:
        return _RPC_COUNTS.get(project_id, 0) > 0


def wait_rpc_exit(project_id, timeout=10.0):
    """Block until no mutating RPC is in flight for the project, or timeout.

    Returns True when the count drained. Same retry contract as
    wait_render_exit: on timeout the caller keeps the tombstone and retries.
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    while rpc_in_flight(project_id):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def normalize_video_submit_mode(value):
    """Parameter profile for a clip submit. Retouch uses preview; a full render uses generate."""
    text = str(value or "").strip().lower()
    if text in ("preview", "generate"):
        return text
    return "generate"


def empty_state():
    return {
        "phase": "",
        "paused": False,
        "pause_reason": "",
        "paused_by": "",
        "current_step": "",
        "steps": {},
    }


def blank_step(kind):
    return {
        "kind": kind,
        "status": "pending",
        "remote_task_id": "",
        "poll_url": "",
        "idempotency_key": "",
        "attempts": 0,
        "epoch": 0,
        "output_file": "",
        "public_url": "",
        "local_override": False,
        "asset_still": False,
        "error": "",
    }


def _quarantine_corrupt_run_state(path, error):
    """Preserve a corrupt run_state.json: it may hold in-flight paid task ids."""
    try:
        target = path.with_name(path.name + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S"))
        path.replace(target)
        log.error(
            "run_state.json 损坏（%s），已隔离到 %s。在途付费任务的 remote_task_id 可能丢失，"
            "重新提交前请先从隔离文件核对，避免重复计费。",
            error,
            target,
        )
    except OSError as rename_error:
        log.error(
            "run_state.json 损坏（%s）且隔离失败（%s）。在途付费任务的 remote_task_id 可能丢失，"
            "重新提交前请先人工核对，避免重复计费。",
            error,
            rename_error,
        )
    return empty_state()


def load_run_state(work_dir):
    path = Path(work_dir) / "run_state.json"
    if not path.is_file():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return _quarantine_corrupt_run_state(path, error)
    if not isinstance(data, dict):
        return _quarantine_corrupt_run_state(path, ValueError("run_state.json 不是 JSON 对象"))
    state = empty_state()
    state.update(data)
    if not isinstance(state.get("steps"), dict):
        state["steps"] = {}
    return state


def _project_id_of_path(path):
    """Project id for a path under the project data root, else ''."""
    from end import db

    try:
        relative = Path(path).resolve().relative_to(Path(db.DATA).resolve())
    except (ValueError, OSError):
        return ""
    return relative.parts[0] if relative.parts else ""


def _project_deleted(project_id):
    """Persistent tombstone check; outlives forget_project's stop-event cleanup."""
    if not project_id:
        return False
    from end import db

    return db.is_deleted(project_id)


def save_run_state(work_dir, state):
    folder = Path(work_dir)
    project_id = _project_id_of_path(folder)
    if render_stopped(project_id) or _project_deleted(project_id):
        # Deleted project: never recreate the folder behind the delete. The
        # tombstone still blocks after forget_project cleared the stop event.
        return
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "run_state.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def output_paths(work_dir, step_id, kind):
    root = Path(work_dir) / "outputs"
    if kind == "image":
        relative = "images/%s.png" % step_id
    elif kind == "video":
        relative = "clips/%s.mp4" % step_id
    elif kind == "audio":
        relative = "mixed.mp4"
    else:
        relative = "joined.mp4"
    return root / relative, relative


def should_resume_project(project, work_dir):
    """True when a rendering project still has an unfinished checkpoint."""
    if not project or project.get("status") != "rendering":
        return False
    if _project_deleted(project.get("id")):
        # Tombstoned (delete confirmed or inside its retry window): a restart
        # must not resume rendering it (AL-5).
        return False
    folder = Path(work_dir)
    if not (folder / "spec.json").is_file():
        return False
    state = load_run_state(folder)
    video = folder / "outputs" / "joined.mp4"
    if state.get("phase") == "done" and video.is_file() and video.stat().st_size > 0:
        return False
    return True


def _output_file(work_dir, relative):
    text = str(relative or "").strip().lstrip("/")
    if not text:
        return None
    path = Path(text)
    if path.is_absolute() or ".." in path.parts:
        return None
    return Path(work_dir) / "outputs" / path


def _unlink_render_output(path, folder=None, reason="retire-output"):
    """Delete one output only after its verified archive exists."""
    if path is None:
        return
    path = Path(path)
    if folder is not None and path.is_file():
        from end.history_keep import ArchiveError, archive_file

        try:
            archived = archive_file(folder, path, reason)
        except ArchiveError:
            return
        if archived is None:
            return
    for candidate in (path, Path(str(path) + ".part")):
        try:
            if candidate.is_file():
                candidate.unlink()
        except OSError:
            pass


def asset_still_locked(step, kind="image"):
    """True when this image step is a user-supplied final still.

    资产图 sets the flag. Invalidate and a later image pass must leave the
    file and public URL alone. 参考图 does not set it.
    """
    return str(kind or "image") == "image" and bool((step or {}).get("asset_still"))


def invalidate_steps(work_dir, project_id, steps):
    """Mark the listed steps pending and delete their outputs. Every other step stays done.

    An asset_still image is kept: file, public URL, and local_override stay.
    """
    folder = Path(work_dir)
    lock = project_lock(project_id or str(folder))
    with lock:
        state = load_run_state(folder)
        stored = state.setdefault("steps", {})
        pending_paths = []
        for step_id, kind in steps:
            kind = str(kind or "image")
            step = stored.get(step_id) or {}
            if asset_still_locked(step, kind):
                continue
            previous = _output_file(folder, step.get("output_file"))
            canonical, _relative = output_paths(folder, step_id, kind)
            pending_paths.extend((previous, canonical))
            if kind == "subtitles":
                pending_paths.append(folder / "outputs" / "字幕.ass")
        relative = []
        for path in pending_paths:
            if path is None:
                continue
            path = Path(path)
            if not path.is_file():
                continue
            try:
                relative.append(str(path.resolve().relative_to(folder.resolve())))
            except ValueError:
                continue
        from end.history_keep import ArchiveError, snapshot_project

        try:
            snapshot_project(folder, "invalidate", relative)
        except ArchiveError:
            return state
        for path in pending_paths:
            _unlink_render_output(path)
        for step_id, kind in steps:
            kind = str(kind or "image")
            if asset_still_locked(stored.get(step_id), kind):
                continue
            step = dict(stored.get(step_id) or blank_step(kind))
            step["kind"] = kind
            step["status"] = "pending"
            step["remote_task_id"] = ""
            step["poll_url"] = ""
            step["idempotency_key"] = ""
            step["attempts"] = 0
            step["epoch"] = int(step.get("epoch") or 0) + 1
            step["output_file"] = ""
            step["public_url"] = ""
            step["local_override"] = False
            step["asset_still"] = False
            step["error"] = ""
            step.pop("video_mode", None)
            step.pop("video_platform", None)
            stored[step_id] = step
        if steps:
            state["current_step"] = steps[0][0]
            state["phase"] = ""
            state["paused"] = False
            state["pause_reason"] = ""
            state["paused_by"] = ""
        save_run_state(folder, state)
        return state


def _reset_target(state):
    steps = state.get("steps") or {}
    current = state.get("current_step") or ""
    if current and current in steps and steps[current].get("status") != "done":
        return current
    for key, step in steps.items():
        if step.get("status") in ("failed", "paused", "error", "retrying", "running", "pending"):
            return key
    return ""


def reset_current_step(work_dir, project_id=None):
    """Clear the current failed or paused step so the next loop submits it again."""
    lock = project_lock(project_id or str(Path(work_dir)))
    with lock:
        state = load_run_state(work_dir)
        step_id = _reset_target(state)
        if not step_id:
            raise RuntimeError("没有可重置的步骤")
        step = state["steps"].get(step_id)
        if not step or step.get("status") == "done":
            raise RuntimeError("没有可重置的步骤")
        path = _output_file(work_dir, step.get("output_file"))
        if path is None:
            kind = step.get("kind") or "image"
            path, relative = output_paths(work_dir, step_id, kind)
            step["output_file"] = relative
        targets = [path, Path(str(path) + ".part"), path.with_suffix(path.suffix + ".part")]
        relative = []
        for candidate in targets:
            if not candidate.is_file():
                continue
            try:
                relative.append(str(candidate.resolve().relative_to(Path(work_dir).resolve())))
            except ValueError:
                continue
        from end.history_keep import ArchiveError, snapshot_project

        try:
            snapshot_project(work_dir, "reset-%s" % step_id, relative)
        except ArchiveError:
            raise RuntimeError("归档失败，这一步没有重置")
        for candidate in targets:
            if candidate.is_file():
                candidate.unlink()
        step["remote_task_id"] = ""
        step["poll_url"] = ""
        step["idempotency_key"] = ""
        step["attempts"] = 0
        step["epoch"] = int(step.get("epoch") or 0) + 1
        step["status"] = "pending"
        step["error"] = ""
        step["public_url"] = ""
        step["local_override"] = False
        step["output_file"] = ""
        step.pop("video_mode", None)
        state["current_step"] = step_id
        state["paused"] = False
        state["pause_reason"] = ""
        state["paused_by"] = ""
        save_run_state(work_dir, state)
        return step_id


def mark_user_pause(work_dir, project_id, reason="已暂停"):
    gate_for(project_id).pause(reason)
    with project_lock(project_id):
        state = load_run_state(work_dir)
        state["paused"] = True
        state["pause_reason"] = reason
        state["paused_by"] = "user"
        current = state.get("current_step") or ""
        step = (state.get("steps") or {}).get(current)
        if step and step.get("status") not in ("done", "failed"):
            step["status"] = "paused"
        save_run_state(work_dir, state)
        return state


def note_local_image(work_dir, project_id, asset_id, public_url=None):
    """Record a user-supplied still and its public URL.

    local_override marks a replaced generated still so a later asset does not
    reuse it through depends_on. An opening upload uses the same flag, and
    Image 2 still reads that public URL when an asset lists it in references.
    A step that already has a remote task keeps that request.

    A file under 240px on either side is enlarged and republished before the
    URL is stored, so a later retry does not keep sending the tiny object.
    """
    with project_lock(project_id or str(Path(work_dir))):
        state = load_run_state(work_dir)
        steps = state.setdefault("steps", {})
        step = steps.get(asset_id) or blank_step("image")
        if step.get("remote_task_id") and step.get("status") in ("running", "retrying"):
            return step
        canonical, _relative = output_paths(work_dir, asset_id, "image")
        hosted = str(public_url or "").strip()
        store = get_image_store()
        if not _http_media_url(hosted):
            source = canonical if canonical.is_file() else None
            hosted = store.ensure_remote(project_id, "%s.png" % asset_id, source=source)
        hosted = store.persistent_url(hosted) or hosted
        hosted, published = ensure_reference_min_side(
            work_dir, project_id, asset_id, hosted, source=canonical
        )
        step["kind"] = "image"
        step["status"] = "done"
        step["output_file"] = published or ("images/%s.png" % asset_id)
        step["public_url"] = hosted
        step["local_override"] = True
        step["error"] = ""
        steps[asset_id] = step
        save_run_state(work_dir, state)
        return step


def lock_asset_still(work_dir, project_id, asset_id):
    """Mark a replaced still so invalidate and image generation leave it in place."""
    with project_lock(project_id or str(Path(work_dir))):
        state = load_run_state(work_dir)
        step = (state.get("steps") or {}).get(asset_id)
        if not step:
            return None
        step["asset_still"] = True
        save_run_state(work_dir, state)
        return step


def release_asset_for_generation(work_dir, project_id, asset_id):
    """Clear a final-still lock so the next image pass can generate this asset."""
    with project_lock(project_id or str(Path(work_dir))):
        state = load_run_state(work_dir)
        steps = state.setdefault("steps", {})
        step = dict(steps.get(asset_id) or blank_step("image"))
        if step.get("remote_task_id") and step.get("status") in ("running", "retrying"):
            return step
        step["kind"] = "image"
        step["status"] = "pending"
        step["remote_task_id"] = ""
        step["poll_url"] = ""
        step["idempotency_key"] = ""
        step["output_file"] = ""
        step["public_url"] = ""
        step["local_override"] = False
        step["asset_still"] = False
        step["error"] = ""
        step["epoch"] = int(step.get("epoch") or 0) + 1
        step.pop("video_mode", None)
        step.pop("video_platform", None)
        steps[asset_id] = step
        save_run_state(work_dir, state)
        return step


def resume_paused(work_dir, project_id):
    """Continue a paused run. A failure pause gets a fresh attempt budget."""
    gate = gate_for(project_id)
    with project_lock(project_id):
        state = load_run_state(work_dir)
        if state.get("paused_by") == "failure":
            current = state.get("current_step") or ""
            step = (state.get("steps") or {}).get(current)
            if step and step.get("status") != "done":
                step["attempts"] = 0
                if step.get("status") in ("failed", "paused", "error"):
                    step["status"] = "pending"
        state["paused"] = False
        state["pause_reason"] = ""
        state["paused_by"] = ""
        save_run_state(work_dir, state)
        gate.resume()
        return state


def _content_rejected(message):
    text = str(message or "").lower()
    return "content safety" in text or "内容安全" in text


def _remember_video_mode(ctx, shot_id, mode, clear_error=False):
    with ctx.lock:
        state = ctx.load_locked()
        step = state["steps"].get(shot_id) or blank_step("video")
        state["steps"][shot_id] = step
        step["video_mode"] = mode
        if clear_error:
            step["error"] = ""
        ctx.write_locked()


def is_transient(error):
    status = getattr(error, "status", None)
    if status in TRANSIENT_HTTP:
        return True
    text = str(error or "")
    lowered = text.lower()
    if "缺少 " in text and "KEY" in text:
        return False
    needles = (
        "网络错误",
        "timeout",
        "timed out",
        "connection",
        "reset by peer",
        "temporarily",
        "unreachable",
    )
    return any(token in text or token in lowered for token in needles)


def backoff_seconds(attempt):
    return min(30, 2 * max(1, int(attempt)))


def _ffmpeg_bin():
    home_bin = str(Path.home() / ".local" / "bin" / "ffmpeg")
    for candidate in (
        shutil.which("ffmpeg"),
        home_bin,
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _clip_geometry(ffmpeg, path):
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    text = proc.stdout or ""
    duration = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", text)
    seconds = None
    if duration:
        hours, minutes, secs = duration.groups()
        seconds = int(hours) * 3600 + int(minutes) * 60 + float(secs)
    return {"duration": seconds, "has_audio": "Audio:" in text}


def frame_size(aspect):
    size = FRAME_SIZES.get(str(aspect or "").strip())
    if not size:
        raise RuntimeError("没有锁定画幅，不能默认竖屏")
    return size


def resolve_aspect(spec, brief=""):
    from end.locks import locked_aspect

    value = str((spec or {}).get("aspect_ratio") or "").strip()
    if value in FRAME_SIZES:
        return value
    return locked_aspect(brief)


def ffmpeg_join(clips, target, aspect):
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    list_path = target.parent / "concat_list.txt"
    lines = []
    geometries = []
    for clip in clips:
        path = Path(clip).resolve()
        geometries.append(_clip_geometry(ffmpeg, path))
        lines.append("file '%s'" % path.as_posix().replace("'", "'\\''"))
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run(
        _normalize_join_command(ffmpeg, clips, geometries, target, aspect),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError("ffmpeg 拼接失败：%s" % ((proc.stdout or "")[-400:]))
    return target


def _normalize_join_command(ffmpeg, clips, geometries, target, aspect):
    """Fit every clip into the locked frame, then concat with fresh timestamps.

    Stream copy keeps each clip's own size and repeats an audio timestamp at
    every cut. Players hold the picture there and replay that sound.
    """
    width, height = frame_size(aspect)
    filters = []
    labels = []
    for index, item in enumerate(geometries):
        filters.append(
            "[%d:v]scale=%d:%d:force_original_aspect_ratio=decrease,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,format=yuv420p[v%d]"
            % (index, width, height, width, height, index)
        )
        if item.get("has_audio"):
            filters.append(
                "[%d:a]aformat=sample_rates=32000:channel_layouts=stereo,"
                "aresample=async=1:first_pts=0,asetpts=PTS-STARTPTS[a%d]"
                % (index, index)
            )
        else:
            duration = item.get("duration") or 5
            filters.append(
                "anullsrc=r=32000:cl=stereo,atrim=0:%s,asetpts=PTS-STARTPTS[a%d]"
                % (duration, index)
            )
        labels.append("[v%d][a%d]" % (index, index))
    filters.append("%sconcat=n=%d:v=1:a=1[v][a]" % ("".join(labels), len(clips)))
    command = [ffmpeg, "-y"]
    for clip in clips:
        command.extend(["-i", str(Path(clip).resolve())])
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(target),
        ]
    )
    return command


def display_caption(text):
    """Show the script line: keep ？ and ！, turn inner pauses into a full-width space."""
    raw = str(text or "").strip().strip("「」\"'")
    while raw and raw[-1] in _INNER_PUNCT:
        raw = raw[:-1].rstrip()
    shown = "".join("\u3000" if char in _INNER_PUNCT else char for char in raw)
    shown = re.sub(r"\u3000+", "\u3000", shown).strip("\u3000")
    return shown.replace("\n", " ").strip()


def split_caption(text, limit=CAPTION_LIMIT):
    """One screen line. Longer sentences break at a pause, then by character count."""
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    parts = [part for part in text.split("\u3000") if part]
    if len(parts) <= 1:
        return [text[index:index + limit] for index in range(0, len(text), limit)]
    lines = []
    current = ""
    for part in parts:
        trial = part if not current else current + "\u3000" + part
        if current and len(trial) > limit:
            lines.append(current)
            current = part
        else:
            current = trial
    if current:
        lines.append(current)
    flattened = []
    for line in lines:
        if len(line) <= limit:
            flattened.append(line)
        else:
            flattened.extend(line[index:index + limit] for index in range(0, len(line), limit))
    return flattened


def subtitle_cues(shots):
    """Time each spoken line across its shot. The words stay the script's words."""
    cursor = 0.0
    cues = []
    for shot in shots or []:
        duration = float(shot.get("duration") or 0)
        narration = str(shot.get("narration") or "").strip()
        pieces = []
        if narration:
            pieces.extend(split_caption(display_caption(narration)))
        else:
            for item in shot.get("spoken") or []:
                pieces.extend(split_caption(display_caption(item.get("line") or "")))
        if pieces and duration > 0:
            weights = [max(1, len(piece.replace("\u3000", ""))) for piece in pieces]
            total = float(sum(weights))
            start = cursor
            for index, (piece, weight) in enumerate(zip(pieces, weights)):
                if index == len(pieces) - 1:
                    end = cursor + duration
                else:
                    end = start + duration * weight / total
                cues.append({"start": start, "end": end, "text": piece})
                start = end
        if duration > 0:
            cursor += duration
    return cues


def _ass_time(seconds):
    hundredths = max(0, int(round(float(seconds) * 100)))
    hours, hundredths = divmod(hundredths, 360000)
    minutes, hundredths = divmod(hundredths, 6000)
    whole, hundredths = divmod(hundredths, 100)
    return "%d:%02d:%02d.%02d" % (hours, minutes, whole, hundredths)


def _ass_text(text):
    return str(text).replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def build_subtitle_ass(cues, width=FRAME_WIDTH, height=FRAME_HEIGHT):
    """ASS in frame pixels: type 4.3% of height, baseline 24% up from the bottom."""
    font_size = max(18, int(round(height * 0.043)))
    outline = max(2, int(round(height * 0.0042)))
    margin_v = max(24, int(round(height * 0.24)))
    margin_h = max(24, int(round(width * 0.06)))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        "PlayResX: %s\n"
        "PlayResY: %s\n"
        "\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        "Style: 正片,%s,%s,&H00FFFFFF,&H00FFFFFF,"
        "&H00120D0B,&H80000000,-1,0,0,0,100,100,0,0,1,%s,1,2,"
        "%s,%s,%s,1\n"
        "\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    ) % (width, height, SUBTITLE_FONT, font_size, outline, margin_h, margin_h, margin_v)
    lines = [
        "Dialogue: 0,%s,%s,正片,,0,0,0,,%s"
        % (_ass_time(cue["start"]), _ass_time(cue["end"]), _ass_text(cue["text"]))
        for cue in cues
    ]
    return header + "\n".join(lines) + "\n"


def write_subtitle_ass(cues, path, width=FRAME_WIDTH, height=FRAME_HEIGHT):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_subtitle_ass(cues, width, height), encoding="utf-8")
    return path


def _ass_filter(path):
    escaped = Path(path).resolve().as_posix().replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'")
    filt = "ass='%s'" % escaped
    if Path(SUBTITLE_FONTS_DIR).is_dir():
        filt += ":fontsdir=%s" % SUBTITLE_FONTS_DIR
    return filt


def _missing_subtitle_glyphs(log):
    return "failed to find any fallback with glyph" in (log or "")


def ffmpeg_burn_subtitles(video, ass_path, target):
    """Burn 字幕.ass into a copy of the joined film. The source file stays intact."""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg")
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    video_filter = _ass_filter(ass_path)
    base = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "warning",
        "-y",
        "-i",
        str(video),
        "-vf",
        video_filter,
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
    ]
    proc = subprocess.run(
        base + ["-c:a", "copy", str(target)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0:
        proc = subprocess.run(
            base + ["-c:a", "aac", "-b:a", "192k", str(target)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    log = proc.stdout or ""
    if proc.returncode != 0 or not target.is_file() or target.stat().st_size <= 0:
        raise RuntimeError("ffmpeg 烧录字幕失败：%s" % log[-400:])
    if _missing_subtitle_glyphs(log):
        target.unlink(missing_ok=True)
        raise RuntimeError("字幕字体没有中文字形，成片没有烧上字")
    return target


def burn_joined_subtitles(joined, ass_path, burner=None, source=None):
    """Keep the unsubtitled concat, then replace the deliverable with the burned film.

    source is the mixed master when a soundtrack is on, so a later burn does not
    replace that mix with the quiet concat.
    """
    joined = Path(joined)
    if source:
        raw = Path(source)
        if not raw.is_file():
            raise RuntimeError("混音母带不存在，不能烧字幕")
    else:
        raw = joined.with_name("concat.mp4")
        if not raw.is_file():
            raw.write_bytes(joined.read_bytes())
    burned = joined.with_name("joined.burn.mp4")
    if burner:
        burner(raw, ass_path, burned)
    else:
        ffmpeg_burn_subtitles(raw, ass_path, burned)
    if not burned.is_file() or burned.stat().st_size <= 0:
        raise RuntimeError("烧录字幕没有写出成片")
    burned.replace(joined)
    return joined


def join_clips(clips, target, joiner=None, aspect=""):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Same clip path twice means the same generated file plays twice in a row.
    unique = []
    seen = set()
    for clip in clips or []:
        key = str(Path(clip).resolve()) if Path(clip).exists() else str(clip)
        if key in seen:
            continue
        seen.add(key)
        unique.append(clip)
    clips = unique
    if len(clips) == 1:
        source = Path(clips[0])
        if source.resolve() != target.resolve():
            target.write_bytes(source.read_bytes())
        return target
    if joiner:
        return joiner(clips, target)
    return ffmpeg_join(clips, target, aspect)


def data_url(path):
    file_path = Path(path)
    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(file_path.suffix.lower(), "image/png")
    encoded = base64.b64encode(file_path.read_bytes()).decode("ascii")
    return "data:%s;base64,%s" % (mime, encoded)


def compact_data_url(path):
    """JPEG at the video frame size. Full PNGs time out while uploading to CR."""
    ffmpeg = _ffmpeg_bin()
    source = Path(path)
    if ffmpeg and source.is_file():
        proc = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-vf",
                "scale=768:1344:force_original_aspect_ratio=decrease",
                "-q:v",
                "4",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if proc.returncode == 0 and proc.stdout:
            encoded = base64.b64encode(proc.stdout).decode("ascii")
            return "data:image/jpeg;base64," + encoded
    return data_url(source)


def image_prompt(asset, reference=False, template=None):
    from end.ai_client import template_render

    prompt = (asset.get("prompt") or "").strip()
    suffix = template_render(template)["image"]
    if suffix and suffix not in prompt:
        prompt = prompt + "\n" + suffix
    if reference:
        prompt = FACE_LOCK + prompt
    return prompt


_DIALOGUE_MARK = re.compile(
    r"==\s*([^：:\n＝]{1,16}?)(?:（[^）]{0,24}）)?[：:]\s*([^＝\n]+?)\s*=="
)


def spoken_lines(script):
    lines = []
    for match in _DIALOGUE_MARK.finditer(script or ""):
        speaker = match.group(1).strip()
        line = match.group(2).strip()
        if speaker in ("场景", "人物外形锁定", "车辆锁定", "司机锁定", "路面", "配比", "镜头机位", "风格"):
            continue
        if "岁" in line or len(line) > 40:
            continue
        lines.append({"speaker": speaker, "line": line})
    return lines


def _norm_line(text):
    return re.sub(r"[。！？!?…\s]+$", "", (text or "").strip())


def _contains_line(blob, line):
    text = blob or ""
    if line and line in text:
        return True
    bare = _norm_line(line)
    if bare and len(bare) >= 4 and bare in text:
        return True
    for quote in re.findall(r"[「“\"]([^」”\"]{1,40})[」”\"]", text):
        if bare and _norm_line(quote) == bare:
            return True
    return False


def _numbered_blocks(text):
    blocks = []
    current = []
    for line in (text or "").splitlines():
        if re.match(r"\d+\.\s", line):
            if current:
                blocks.append("\n".join(current))
            current = [line]
        elif current:
            current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _explicit_lines(text):
    items = []
    for raw in (text or "").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        match = re.match(r"^([^：:]{1,16})(?:（[^）]{0,24}）)?[：:](.+)$", raw)
        if match:
            items.append({"speaker": match.group(1).strip(), "line": match.group(2).strip()})
        else:
            items.append({"speaker": "角色", "line": raw})
    return items


def assign_dialogues(spec, shots):
    """Pair each shot with the spoken lines the script already wrote."""
    lines = spoken_lines((spec or {}).get("script") or "")
    blocks = _numbered_blocks((spec or {}).get("storyboard") or "")
    beats = _numbered_blocks((spec or {}).get("script") or "")
    used = set()
    assigned = [[] for _ in shots]
    for index, shot in enumerate(shots):
        explicit = _explicit_lines(shot.get("dialogue") or "")
        if explicit:
            assigned[index] = explicit
            for item in explicit:
                used.add(item["line"])
            continue
        blob = shot.get("prompt") or ""
        if index < len(blocks):
            blob += "\n" + blocks[index]
        found = [item for item in lines if item["line"] not in used and _contains_line(blob, item["line"])]
        assigned[index] = found
        for item in found:
            used.add(item["line"])
    for beat_index, beat in enumerate(beats):
        if beat_index >= len(assigned):
            break
        extra = [item for item in lines if item["line"] not in used and _contains_line(beat, item["line"])]
        assigned[beat_index].extend(extra)
        for item in extra:
            used.add(item["line"])
    order = {item["line"]: index for index, item in enumerate(lines)}
    for group in assigned:
        group.sort(key=lambda item: order.get(item["line"], 10**6))
    return assigned


VIDEO_MODES = ("text", "first_frame", "first_last_frame", "reference")
VIDEO_MODEL = "MiniMax/MiniMax-H3"
VIDEO_MODE_MODELS = {mode: VIDEO_MODEL for mode in VIDEO_MODES}
FRAME_OPENING = "从这张首帧的可见内容开始，主体、材质和构图保持一致，只做本镜写的光影和轻微运镜。"
# Official Wan 3.0 负向清单. The three phrases are written once.
# Spoken lines stay; this lock does not drop dialogue.
NO_ONSCREEN_CAPTION = "负向清单：不要字幕，不要水印，不要复杂文字。"
WAN_REFERENCE_SHEET_GUIDE = (
    "参考图只用于人物外形、道具与场景的空间、光影和陈设。"
    "若参考图是母版、九宫格或故事板，使用故事板作为分镜指导，禁止将故事板作为单张图像生成视频，"
    "不要把图上的标题、印章、边框、图注或任何可读文字生成进画面。"
)
# Six-section H3 copy is English. This sentence stays as an extra reminder.
# Wan submits still get the official Chinese 负向清单 after it.
H3_NO_ONSCREEN_CAPTION = (
    "The frame shows the scene and the performers. "
    "No readable on-screen subtitles, captions, or overlaid dialogue text. "
    "Spoken lines are audio only and must not be painted into the frame "
    "as Chinese caption glyphs, bottom white text, or any other burned-in dialogue."
)
_SPOKEN_D_TAG = re.compile(r"(?is)<d\b[^>]*>(.*?)</d>")
_CHINESE_LANG_TAG = re.compile(r"\[Chinese\][ \t]*")
_MINIMAX_MODEL_NAMES = frozenset(("minimax-h3", "MiniMax/MiniMax-H3"))


def image_size(path):
    """Width and height from a PNG or JPEG. Unreadable files return None."""
    if not path:
        return None
    try:
        with Path(path).open("rb") as handle:
            header = handle.read(32)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24 and header[12:16] == b"IHDR":
                width, height = struct.unpack(">II", header[16:24])
                if width and height:
                    return width, height
            if header[:2] == b"\xff\xd8":
                found = _jpeg_size(header + handle.read())
                if found:
                    return found
    except OSError:
        return None
    return None


def _jpeg_size(data):
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    sof = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
    index = 2
    while index + 1 < len(data):
        if data[index] != 0xFF:
            return None
        marker = data[index + 1]
        index += 2
        while marker == 0xFF and index < len(data):
            marker = data[index]
            index += 1
        if marker in (0xD8, 0xD9):
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > len(data):
            return None
        length = struct.unpack(">H", data[index : index + 2])[0]
        if length < 2 or index + length > len(data):
            return None
        if marker in sof and length >= 7:
            height, width = struct.unpack(">HH", data[index + 3 : index + 7])
            if width and height:
                return width, height
        index += length
    return None


def nearest_aspect_ratio(width, height):
    """Legal H3 ratio closest to width/height. 2160×2880 is 3:4."""
    if not width or not height:
        return "9:16"
    ratio = float(width) / float(height)
    best = "9:16"
    best_gap = None
    for label in ASPECT_RATIOS:
        wide, tall = label.split(":")
        target = float(wide) / float(tall)
        gap = abs(math.log(ratio) - math.log(target))
        if best_gap is None or gap < best_gap:
            best = label
            best_gap = gap
    return best


def aspect_for_image(path):
    size = image_size(path)
    if not size:
        return "9:16"
    return nearest_aspect_ratio(size[0], size[1])


def choose_video_mode(shot, user_image_ids=(), continues=False):
    """Return the mode End will submit.

    A written video_mode is the mode. A previous clip does not choose it.
    Shots the seam stage never wrote still pick a mode from their own stills:
    one replaced still is a first frame, a still plus end_image is both
    frames, other stills are reference, and a pictureless shot is text.
    An extracted tail id such as ``S03_tail`` is the finished clip's last
    frame, so it does not select ``first_last_frame``.
    ``continues`` is ignored so a finished neighbour cannot change the mode.
    """
    del continues
    explicit = str((shot or {}).get("video_mode") or "").strip()
    if explicit:
        if explicit not in VIDEO_MODES:
            raise RuntimeError("未知的 video_mode：%s" % explicit)
        return explicit
    source = str((shot or {}).get("first_frame_source") or "").strip()
    if source and source != "none":
        raise RuntimeError("镜头 %s 写了首帧来源，但没有 video_mode" % ((shot or {}).get("id") or ""))
    images = list((shot or {}).get("images") or [])
    end_image = str((shot or {}).get("end_image") or "").strip()
    # A finished clip's extracted tail lives on end_image. It is not a
    # designed end frame, so it must not flip this shot to first_last_frame.
    if is_extracted_tail_id(end_image):
        end_image = ""
    user_ids = {str(item) for item in user_image_ids}
    if len(images) == 1 and images[0] in user_ids and not end_image:
        return "first_frame"
    if images and end_image:
        return "first_last_frame"
    if images:
        return "reference"
    return "text"


def _resolve_first_frame(shot, url_for, tail_url):
    """First frame from the written source. Reference stills are not sent along."""
    shot_id = (shot or {}).get("id") or ""
    source = str((shot or {}).get("first_frame_source") or "").strip()
    if source == "previous_tail":
        if not tail_url:
            raise RuntimeError("镜头 %s 的首帧要等上一段真实尾帧" % shot_id)
        return tail_url, None
    if source and source != "none":
        url, path = url_for(source)
        if not url:
            raise RuntimeError("镜头 %s 缺少首帧 %s" % (shot_id, source))
        return url, path
    images = list((shot or {}).get("images") or [])
    if not images:
        raise RuntimeError("首帧模式需要一张起始图")
    url, path = url_for(images[0])
    if not url:
        raise RuntimeError("镜头 %s 缺少参考图 %s" % (shot_id, images[0]))
    return url, path


def assemble_shot_media(shot, mode, url_for, tail_url=None):
    """Roles and aspect for one H3 request. The previous clip's mp4 is never sent.

    Reference mode sends only this shot's stills. The previous clip's tail is
    a first_frame, and only when the seam ledger said previous_tail.
    """
    images = list((shot or {}).get("images") or [])
    shot_id = (shot or {}).get("id") or ""
    if mode == "text":
        return "", []
    if mode in ("first_frame", "first_last_frame"):
        start_url, start_path = _resolve_first_frame(shot, url_for, tail_url)
        media = [{"role": "first_frame", "url": start_url}]
        aspect = aspect_for_image(start_path) if start_path else ""
        if mode == "first_frame":
            return aspect, media
        end_id = str((shot or {}).get("end_image") or "").strip()
        if not end_id:
            raise RuntimeError("首尾帧模式需要结束帧")
        end_url, _end_path = url_for(end_id)
        if not end_url:
            raise RuntimeError("镜头 %s 缺少结束帧 %s" % (shot_id, end_id))
        media.append({"role": "last_frame", "url": end_url})
        return aspect, media
    if mode != "reference":
        raise RuntimeError("未知的 video_mode：%s" % mode)
    images = images[:H3_MAX_REFERENCE_IMAGES]
    media = []
    for asset_id in images:
        url, _path = url_for(asset_id)
        if not url:
            raise RuntimeError("镜头 %s 缺少参考图 %s" % (shot_id, asset_id))
        media.append({"role": "reference_image", "url": url})
    if not media:
        raise RuntimeError("参考模式没有可用的参考图")
    return "", media


def _h3_shaped(text):
    """Packed unit body: both H3 section names are present."""
    raw = str(text or "")
    return "subject_definitions" in raw and "detailed_description" in raw


def _clearly_minimax_h3_only():
    """True when preview and generate both name MiniMax-H3 and neither is Wan.

    The official Chinese 负向清单 is required on Wan. An H3-shaped body may
    keep only the English reminder when every current submit route is MiniMax.
    A catalog that cannot be read is treated as Wan, which is the shipped route.
    """
    try:
        from AI.qwen_api.video_catalog import describe_profile, resolve_model_id
    except Exception:
        return False
    rows = []
    try:
        for profile in ("preview", "generate"):
            _name, _params, route = describe_profile(profile)
            token = str((route or {}).get("model") or "").strip()
            try:
                model_id = str(resolve_model_id(token) or "").strip()
            except Exception:
                model_id = token
            rows.append((token, model_id))
    except Exception:
        return False
    if not rows:
        return False

    def is_wan(token, model_id):
        blob = "%s %s" % (token, model_id)
        return "wan3" in blob.lower()

    def is_minimax(token, model_id):
        return token in _MINIMAX_MODEL_NAMES or model_id in _MINIMAX_MODEL_NAMES

    if any(is_wan(token, model_id) for token, model_id in rows):
        return False
    return all(is_minimax(token, model_id) for token, model_id in rows)


def _unwrap_spoken_d_tags(text):
    """Keep spoken line text and drop ``<d>`` wrappers and ``[Chinese]`` markers.

    Wan 3.0 paints garbled on-screen captions when those tags are in the
    submit. The words inside the tag still drive spoken audio. ``[Chinese]``
    is a MiniMax H3 language marker and is not used by Wan.
    """
    body = _SPOKEN_D_TAG.sub(lambda match: match.group(1), str(text or ""))
    return _CHINESE_LANG_TAG.sub("", body)


_WAN_DIALOGUE_FIELD = re.compile(r"^对白（([^）]+)）：(.*)$")
_WAN_NAMED_FIELD = re.compile(r"^([^：]{1,30})：(.*)$")
_WAN_SAYS = re.compile(r"^(.+?)说[道]?：[「\"\u201c](.*?)[」\"\u201d]$")
_WAN_HAS_SPEECH = re.compile(
    r"台词：(?!无台词)|"
    r"\bsays(?:\s+at[^:]*)?[:：]?\s*\S|"
    r"说[道]?[：:「\"\u201c]"
)
_WAN_SLOT_LABELS = {
    "情绪": "mood",
    "风格/情绪": "mood",
    "风格情绪": "mood",
    "风格": "mood",
    "情节": "plot",
    "台词": "line_raw",
    "旁白": "vo",
}
_WAN_META_SPEAKERS = frozenset((
    "资产", "时长", "镜号", "画面", "景别", "运镜", "出场", "道具", "地点",
    "场景", "备注", "负向清单", "音效", "BGM", "对白",
    "总体描述", "参考素材引用", "分镜", "风格 / 情绪", "风格/情绪",
    "音效 / BGM", "音效/BGM",
))


def _reshape_wan_delivery(text):
    """Move leftover 情绪/情节/对白/「无」 into official Wan 3.0 slots.

    The content is kept. Mood goes to 风格/情绪, plot stays in the description,
    and spoken lines become ``角色说："原文"``. A bare 「无」 is not a line.
    """
    moods, plots, spoken = [], [], []
    kept = []
    saw_wu = False
    for raw in str(text or "").splitlines():
        stripped = raw.strip()
        fields = _wan_dump_fields(stripped)
        if fields is None:
            kept.append(raw)
            continue
        if stripped == "无":
            saw_wu = True
        for kind, speaker, value in fields:
            value = (value or "").strip()
            if kind == "mood" and value:
                moods.append(value)
            elif kind == "plot" and value:
                plots.append(value)
            elif kind == "vo":
                if value and value != "无":
                    spoken.append(("画外音", value))
            elif kind in ("line", "line_raw"):
                if not value or value in ("无", "无台词", "No dialogue.", "No dialogue"):
                    continue
                if kind == "line_raw":
                    spoken.extend(_wan_official_lines(value, speaker))
                else:
                    spoken.append((speaker, value))
    body = "\n".join(kept).strip()
    extras = []
    seen_plot = set()
    for plot in plots:
        if plot and plot not in body and plot not in seen_plot:
            extras.append("情节：%s" % plot)
            seen_plot.add(plot)
    seen_line = set()
    for speaker, line in spoken:
        line = (line or "").strip()
        if not line or line == "无":
            continue
        key = (speaker, line)
        if key in seen_line:
            continue
        seen_line.add(key)
        if speaker == "画外音":
            extras.append('台词：画外音："%s"' % line)
        elif speaker:
            extras.append('台词：%s说："%s"' % (speaker, line))
        else:
            extras.append('台词："%s"' % line)
    blob = body + "\n" + "\n".join(extras)
    has_line = any(
        (item[1] or "").strip() not in ("", "无", "无台词", "No dialogue.", "No dialogue")
        for item in spoken
    )
    if "台词：无台词" not in blob and not has_line and not _WAN_HAS_SPEECH.search(blob):
        if saw_wu or _h3_shaped(body):
            extras.append("台词：无台词")
    seen_mood = set()
    for mood in moods:
        if mood and mood not in seen_mood:
            extras.append("风格/情绪：%s" % mood)
            seen_mood.add(mood)
    if not extras:
        return body
    if not body:
        return "\n".join(extras)
    return body + "\n" + "\n".join(extras)


def _wan_dump_fields(line):
    """Parse a leftover packing dump line, or return None if it should stay."""
    if not line:
        return None
    if line == "无":
        return []
    from Agents.workers.feed.wan_format import is_wan_shell_line
    if is_wan_shell_line(line):
        return None
    if "：" not in line:
        return None
    fields = []
    for part in re.split(r"\s*/\s*", line):
        part = part.strip()
        if not part:
            continue
        parsed = _wan_dump_part(part)
        if parsed is None:
            return None
        fields.append(parsed)
    return fields or None


def _wan_dump_part(part):
    match = _WAN_DIALOGUE_FIELD.match(part)
    if match:
        return ("line", match.group(1).strip(), match.group(2).strip())
    match = _WAN_NAMED_FIELD.match(part)
    if not match:
        return None
    label, value = match.group(1).strip(), match.group(2).strip()
    if label in _WAN_SLOT_LABELS:
        return (_WAN_SLOT_LABELS[label], "", value)
    if label in _WAN_META_SPEAKERS:
        return None
    return ("line", label, value)


def _wan_official_lines(value, speaker=""):
    match = _WAN_SAYS.match(value)
    if match:
        return [(match.group(1).strip(), match.group(2).strip())]
    match = re.match(r"^画外音：[「\"\u201c](.*?)[」\"\u201d]$", value)
    if match:
        return [("画外音", match.group(1).strip())]
    if speaker:
        return [(speaker, value)]
    return [("", value)]


def _append_lock(body, lock):
    """Append ``lock`` once. An exact copy already in the text is left alone."""
    text = str(body or "").strip()
    if not lock or lock in text:
        return text
    if not text:
        return lock
    return text + "\n" + lock


def _with_reference_sheet_guide(text, shot=None):
    """Tell Wan not to treat 母版/九宫格/故事板 reference images as the frame."""
    if not (shot or {}).get("images"):
        return str(text or "").strip()
    body = str(text or "").strip()
    if WAN_REFERENCE_SHEET_GUIDE in body:
        return body
    suffix = []
    if body.endswith(NO_ONSCREEN_CAPTION):
        body = body[: -len(NO_ONSCREEN_CAPTION)].rstrip()
        suffix.append(NO_ONSCREEN_CAPTION)
    if body.endswith(H3_NO_ONSCREEN_CAPTION):
        body = body[: -len(H3_NO_ONSCREEN_CAPTION)].rstrip()
        suffix.insert(0, H3_NO_ONSCREEN_CAPTION)
    parts = [body, WAN_REFERENCE_SHEET_GUIDE] if body else [WAN_REFERENCE_SHEET_GUIDE]
    return "\n".join(parts + suffix)


def _with_caption_lock(text, shot=None):
    """Put caption locks at the end of a full H3 or Seedance unit.

    Wan-bound H3 bodies keep the English reminder, then the official Chinese
    负向清单 once. On Wan, ``<d>`` wrappers and ``[Chinese]`` markers are stripped,
    leftover 情绪/情节/对白 are placed in official slots, and the spoken line stays.
    A MiniMax-H3-only route keeps the official ``<d>`` tags.
    """
    body = str(text or "").strip()
    h3 = _h3_shaped(body)
    need_chinese = (not h3) or not _clearly_minimax_h3_only()
    if not _clearly_minimax_h3_only():
        body = _unwrap_spoken_d_tags(body)
        body = _reshape_wan_delivery(body)
        body = _with_reference_sheet_guide(body, shot)
    if h3 and H3_NO_ONSCREEN_CAPTION not in body:
        if need_chinese and body.endswith(NO_ONSCREEN_CAPTION):
            head = body[: -len(NO_ONSCREEN_CAPTION)].rstrip()
            english = H3_NO_ONSCREEN_CAPTION
            if head:
                body = head + "\n" + english + "\n" + NO_ONSCREEN_CAPTION
            else:
                body = english + "\n" + NO_ONSCREEN_CAPTION
        else:
            body = _append_lock(body, H3_NO_ONSCREEN_CAPTION)
    if need_chinese:
        body = _append_lock(body, NO_ONSCREEN_CAPTION)
    return body


def delivery_prompt(shot, spoken, index, has_tail, mode="reference", soundtrack="off", template=None):
    """Prompt sent with the clip. Vehicle lines come only from the active template's skills.

    Music or narration is mixed after the join, so those shots keep only room tone.
    A full H3 or Seedance unit is sent as written, except a Wan submit unwraps
    ``<d>`` and ``[Chinese]``, keeps the spoken line, and places leftover 情绪/情节/对白
    in official slots. Reference images get a 母版/故事板 guidance line. The official
    Chinese 负向清单 is last, once. Burned 字幕.ass is a later ffmpeg step and still
    reads only shot dialogue and narration.
    """
    from end.ai_client import template_render
    from end.prompt_gate import is_full_delivery

    base = (shot.get("prompt") or "").strip()
    wan = not _clearly_minimax_h3_only()
    had_dialogue = "<d>" in base
    if wan:
        base = _unwrap_spoken_d_tags(base)
    if is_full_delivery(base):
        return _with_caption_lock(base, shot)
    render = template_render(template)
    if mode in ("first_frame", "first_last_frame"):
        parts = [base, FRAME_OPENING]
    else:
        parts = [base]
        if render["video_lock"]:
            parts.append(render["video_lock"])
        if index > 0 and render["video_next"]:
            parts.append(render["video_next"])
        if has_tail and render["video_tail"]:
            parts.append(render["video_tail"])
    post = soundtrack_enabled(soundtrack)
    narration = str(shot.get("narration") or "").strip()
    if narration and narration not in base and not post:
        if wan:
            parts.append("画外旁白，人物不要对口型，嘴保持自然闭合：[Chinese] %s" % narration)
        else:
            parts.append("画外旁白，人物不要对口型，嘴保持自然闭合：<d>[Chinese] %s</d>" % narration)
    elif not had_dialogue:
        if spoken and not post:
            for item in spoken:
                if wan:
                    parts.append(
                        "%s在画内开口，口型只跟这一句，其他人嘴唇保持闭合，不要额外人声，不要外语开场：[Chinese] %s"
                        % (item["speaker"], item["line"])
                    )
                else:
                    parts.append(
                        "%s在画内开口，口型只跟这一句，其他人嘴唇保持闭合，不要额外人声，不要外语开场：<d>[Chinese] %s</d>"
                        % (item["speaker"], item["line"])
                    )
        else:
            parts.append("本镜无对白。保留环境声和音效，不要凭空说话。")
    if "non_diegetic_music" not in base:
        parts.append("non_diegetic_music: N/A")
    text = "\n".join(parts)
    if wan:
        text = _with_reference_sheet_guide(text, shot)
    return _append_lock(text, NO_ONSCREEN_CAPTION)


def _tail_frame(clip_path, dest):
    """Last frame of a clip. H3 rejects a local data: URI, so this is not submitted."""
    ffmpeg = _ffmpeg_bin()
    source = Path(clip_path)
    if not ffmpeg or not source.is_file():
        return None
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [ffmpeg, "-y", "-sseof", "-0.12", "-i", str(source), "-frames:v", "1", "-q:v", "3", str(dest)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size <= 0:
        return None
    return dest


def continuation_tail_name(shot_id):
    """File stem and name for the tail of the unit that just finished.

    The stem is that unit's id, not the next unit's. Read-only callers use
    this so a GET can find an existing tail without extracting or uploading.
    """
    stem = "".join(
        ch if ch.isalnum() or ch in "-_" else "_" for ch in str(shot_id or "tail")
    )[:40] or "tail"
    return stem, "%s_tail.jpg" % stem


def extracted_tail_id(shot_id):
    """Still id stored on the finished unit, such as ``S03_tail``."""
    stem, _filename = continuation_tail_name(shot_id)
    return "%s_tail" % stem


def is_extracted_tail_id(image_id):
    """True when this id is an extracted clip tail, not a designed end frame."""
    text = str(image_id or "").strip()
    if not text.endswith("_tail"):
        return False
    stem = text[: -len("_tail")]
    if not stem:
        return False
    return extracted_tail_id(stem) == text


def tail_still_filename(image_or_shot_id):
    """``S03_tail.jpg`` for either the still id or the unit id ``S03``."""
    text = str(image_or_shot_id or "").strip()
    if is_extracted_tail_id(text):
        return "%s.jpg" % text
    _stem, filename = continuation_tail_name(text)
    return filename


def _clip_on_disk(path):
    if not path:
        return False
    try:
        path = Path(path)
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _still_on_disk(path):
    return _clip_on_disk(path)


def _tail_still_path(work_dir, image_id):
    return Path(work_dir) / "outputs" / "images" / tail_still_filename(image_id)


def _state_tail(ctx, shot_id):
    """``(image_id, public_url)`` already stored for this finished unit."""
    if ctx is None or not shot_id:
        return "", ""
    with ctx.lock:
        state = ctx.load_locked()
        step = (state.get("steps") or {}).get(shot_id) or {}
    image_id = str(step.get("end_image") or "").strip()
    if not is_extracted_tail_id(image_id):
        return "", ""
    return image_id, _http_media_url(step.get("end_image_url"))


def _spec_tail(work_dir, shot_id, unit_index=None):
    """Extracted tail id already written on a feed unit or ledger entry."""
    spec = read_spec_file(work_dir)
    if not isinstance(spec, dict) or not shot_id:
        return ""
    targets = {str(shot_id)}
    targets.update(_packed_ids(spec, unit_index))
    found = []
    rows = spec.get("feed_units")
    if isinstance(rows, list):
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            row_id = str(row.get("id") or "")
            if row_id in targets or (unit_index is not None and index == unit_index and (not row_id or row_id in targets)):
                found.append(str(row.get("end_image") or "").strip())
    ledger = spec.get("seam_ledger")
    entries = ledger.get("entries") if isinstance(ledger, dict) else None
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("shot_id") or "")
            if entry_id in targets or (
                unit_index is not None and index == unit_index and (not entry_id or entry_id in targets)
            ):
                found.append(str(entry.get("end_image") or "").strip())
    for image_id in found:
        if is_extracted_tail_id(image_id):
            return image_id
    return ""


def _packed_ids(spec, unit_index):
    if unit_index is None or not str((spec or {}).get("feed") or "").strip():
        return []
    try:
        from end.seam_ledger import units_from_feed
    except ImportError:
        return []
    derived = units_from_feed(spec.get("feed") or "")
    if unit_index < 0 or unit_index >= len(derived):
        return []
    text = str((derived[unit_index] or {}).get("id") or "").strip()
    return [text] if text else []


def _remembered_tail(ctx, previous_shot, prev_id, unit_index=None):
    """The previous unit's extracted tail id, plus a URL when publish already worked."""
    image_id = ""
    if isinstance(previous_shot, dict):
        candidate = str(previous_shot.get("end_image") or "").strip()
        if is_extracted_tail_id(candidate):
            image_id = candidate
    state_id, url = _state_tail(ctx, prev_id)
    if not image_id and state_id:
        image_id = state_id
    if not image_id and ctx is not None:
        image_id = _spec_tail(ctx.work_dir, prev_id, unit_index)
    if not image_id:
        image_id = extracted_tail_id(prev_id or "tail")
    if state_id and state_id != image_id:
        url = ""
    return image_id, url


def _publish_tail_still(ctx, image_id, path):
    """Upload one extracted tail. Callers distinguish a missing clip from this failure."""
    if not ctx or not ctx.project_id:
        raise RuntimeError("尾帧已抽出，但没有项目编号，上传失败，可以重试")
    path = Path(path)
    payload = path.read_bytes() if path.is_file() else b""
    if not payload:
        raise RuntimeError("尾帧已抽出，但文件是空的，上传失败，可以重试")
    filename = tail_still_filename(image_id)
    return get_image_store().publish(ctx.project_id, filename, payload)


def _stamp_tail_row(row, image_id, row_id, targets, index, unit_index):
    if not isinstance(row, dict):
        return False
    if row_id in targets or (unit_index is not None and index == unit_index and (not row_id or row_id in targets)):
        if str(row.get("end_image") or "") != image_id:
            row["end_image"] = image_id
            return True
        return False
    return False


def _write_spec_tail(work_dir, shot_id, image_id, unit_index=None):
    """Store the tail on the feed unit and the ledger entry.

    Spec shots stay untouched. Their bytes are part of the submit source
    hash, and rewriting them would block the next clip.
    """
    path = Path(work_dir) / "spec.json"
    if not path.is_file() or not shot_id or not image_id:
        return
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(spec, dict):
        return
    targets = {str(shot_id)}
    packed_ids = _packed_ids(spec, unit_index)
    targets.update(packed_ids)
    changed = False
    rows = spec.get("feed_units")
    if not isinstance(rows, list):
        rows = []
    matched = False
    for index, row in enumerate(rows):
        row_id = str((row or {}).get("id") or "") if isinstance(row, dict) else ""
        if _stamp_tail_row(row, image_id, row_id, targets, index, unit_index):
            changed = True
            matched = True
        elif isinstance(row, dict) and (
            row_id in targets or (unit_index is not None and index == unit_index and (not row_id or row_id in targets))
        ):
            matched = True
    if not matched and packed_ids:
        rows.append({"id": packed_ids[0], "end_image": image_id})
        spec["feed_units"] = rows
        changed = True
    elif changed:
        spec["feed_units"] = rows
    ledger = spec.get("seam_ledger")
    entries = ledger.get("entries") if isinstance(ledger, dict) else None
    if isinstance(entries, list):
        for index, entry in enumerate(entries):
            entry_id = str((entry or {}).get("shot_id") or "") if isinstance(entry, dict) else ""
            if _stamp_tail_row(entry, image_id, entry_id, targets, index, unit_index):
                changed = True
    if not changed:
        return
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _persist_extracted_tail(ctx, shot, image_id, url, unit_index=None):
    """Remember the finished unit's tail where a resume can read it."""
    if isinstance(shot, dict) and image_id:
        shot["end_image"] = image_id
    shot_id = str((shot or {}).get("id") or "")
    if ctx is None or not shot_id or not image_id:
        return
    with ctx.lock:
        state = ctx.load_locked()
        step = state["steps"].get(shot_id)
        if not isinstance(step, dict):
            step = blank_step("video")
            state["steps"][shot_id] = step
        step["end_image"] = image_id
        if url:
            step["end_image_url"] = url
        ctx.write_locked()
        _write_spec_tail(ctx.work_dir, shot_id, image_id, unit_index)


def _extract_tail_still(ctx, clip_path, image_id):
    """Write the clip's last frame. None when ffmpeg cannot read the file."""
    dest = _tail_still_path(ctx.work_dir, image_id)
    if _still_on_disk(dest):
        return dest
    return _tail_frame(clip_path, dest)


def _capture_finished_tail(ctx, shot, clip_path, unit_index=None):
    """After a clip is on disk, extract its last frame and store it on that unit.

    A publish failure leaves the local still and the end_image id. The next
    previous_tail shot retries the upload instead of waiting for a clip.
    """
    if not _clip_on_disk(clip_path):
        return ""
    shot_id = str((shot or {}).get("id") or "")
    if not shot_id:
        return ""
    image_id, url = _remembered_tail(ctx, shot, shot_id, unit_index)
    if url:
        _persist_extracted_tail(ctx, shot, image_id, url, unit_index)
        return url
    frame = _extract_tail_still(ctx, clip_path, image_id)
    if frame is None:
        ctx.note("镜头 %s 尾帧抽帧失败，可以重试" % shot_id)
        return ""
    _persist_extracted_tail(ctx, shot, image_id, "", unit_index)
    try:
        url = _publish_tail_still(ctx, image_id, frame)
    except Exception as error:
        ctx.note("镜头 %s 尾帧已抽出，上传失败，可以重试：%s" % (shot_id, error))
        return ""
    _persist_extracted_tail(ctx, shot, image_id, url, unit_index)
    ctx.note("镜头 %s 尾帧已写入 %s" % (shot_id, image_id))
    return url


def _require_previous_tail(ctx, current, previous_shot, previous_clip, unit_index=None):
    """Public URL of the previous unit's extracted tail.

    The wait-for-tail error is only for a clip that is not finished or not
    on disk. A clip that is already on disk raises a retryable 抽帧 or 上传
    error instead.
    """
    current_id = str((current or {}).get("id") or "")
    if not _clip_on_disk(previous_clip):
        raise RuntimeError("镜头 %s 的首帧要等上一段真实尾帧" % current_id)
    prev_id = str((previous_shot or {}).get("id") or "") or Path(previous_clip).stem
    image_id, url = _remembered_tail(ctx, previous_shot, prev_id, unit_index)
    if url:
        _persist_extracted_tail(ctx, previous_shot, image_id, url, unit_index)
        return url
    local = _tail_still_path(ctx.work_dir, image_id)
    if not _still_on_disk(local):
        frame = _tail_frame(previous_clip, local)
        if frame is None:
            raise RuntimeError(
                "镜头 %s 的上一段 %s 已经在盘上，但尾帧抽帧失败，可以重试" % (current_id, prev_id)
            )
    else:
        frame = local
    _persist_extracted_tail(ctx, previous_shot, image_id, "", unit_index)
    try:
        url = _publish_tail_still(ctx, image_id, frame)
    except Exception as error:
        raise RuntimeError(
            "镜头 %s 的上一段 %s 尾帧已抽出，上传失败，可以重试：%s" % (current_id, prev_id, error)
        )
    _persist_extracted_tail(ctx, previous_shot, image_id, url, unit_index)
    return url


def _continuation_tail_url(ctx, previous_clip, shot_id):
    """Publish ``shot_id``'s last frame. Empty when that still has no public URL.

    ``shot_id`` is the unit that owns the clip. The returned string is only
    a convenience for older callers. Submit uses ``_require_previous_tail``
    so a failed upload is not reported as a missing clip.
    """
    if not _clip_on_disk(previous_clip):
        return ""
    image_id = extracted_tail_id(shot_id)
    frame = _extract_tail_still(ctx, previous_clip, image_id)
    if frame is None:
        return ""
    try:
        return _publish_tail_still(ctx, image_id, frame) or ""
    except Exception as error:
        ctx.note("尾帧没有公开地址：%s" % error)
        return ""


def _should_skip(step, path):
    """A file left by a rejected download is not a finished result."""
    if (step or {}).get("unaccepted"):
        return False
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    return step.get("status") in ("done", "running")


class RenderContext(object):
    def __init__(
        self,
        work_dir,
        on_progress=None,
        project_id="",
        icreat=None,
        cr=None,
        sleeper=None,
        joiner=None,
        burner=None,
        soundtrack="off",
        brief="",
        minimax=None,
        mixer=None,
        duration_of=None,
        template=None,
        aspect="",
        video_submit_mode="generate",
    ):
        self.work_dir = Path(work_dir)
        self.template = template
        self.aspect = aspect or ""
        self.video_submit_mode = normalize_video_submit_mode(video_submit_mode)
        self.on_progress = on_progress
        self.project_id = project_id or ""
        self.icreat = icreat
        self.cr = cr
        self.sleeper = sleeper
        self.joiner = joiner
        self.burner = burner
        self.soundtrack = normalize_soundtrack(soundtrack)
        self.brief = brief or ""
        self.minimax = minimax
        self.mixer = mixer
        self.duration_of = duration_of
        self.soundtrack_note = None
        self.lock = project_lock(self.project_id) if self.project_id else threading.RLock()
        self.gate = gate_for(self.project_id) if self.project_id else PauseGate()
        self.state = load_run_state(self.work_dir)
        self.done_steps = 0
        self.total_steps = 1
        self.last_remote_id = ""
        self.log_path = self.work_dir / "outputs" / "render.log"

    def note(self, text):
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(text)
            if not str(text).endswith("\n"):
                handle.write("\n")

    def percent(self):
        if self.total_steps <= 0:
            return 0
        return max(0, min(99, int(100 * self.done_steps / self.total_steps)))

    def emit(self, message, phase, task_id, task_state, project_status="rendering", current=None, total=None, percent=None):
        self.note(message)
        if not self.on_progress:
            return
        payload = {
            "message": message,
            "percent": self.percent() if percent is None else percent,
            "phase": phase,
            "task_id": task_id,
            "task_state": task_state,
            "project_status": project_status,
        }
        if current is not None:
            payload["current"] = current
        if total is not None:
            payload["total"] = total
        if soundtrack_enabled(self.soundtrack):
            payload["soundtrack"] = self.soundtrack
        if self.soundtrack_note is not None:
            payload["soundtrack_note"] = self.soundtrack_note
        self.on_progress(payload)

    def load_locked(self):
        self.state = load_run_state(self.work_dir)
        return self.state

    def write_locked(self):
        save_run_state(self.work_dir, self.state)

    def reload_step(self, step_id, kind):
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id)
            if step is None:
                step = blank_step(kind)
                state["steps"][step_id] = step
                self.write_locked()
            elif not step.get("kind"):
                step["kind"] = kind
            return step

    def _check_stopped(self):
        if render_stopped(self.project_id):
            raise RenderCancelled("项目已删除，停止出片")

    def block_while_paused(self):
        self._check_stopped()
        if self.gate.is_running():
            return
        self.gate.wait()
        self._check_stopped()
        with self.lock:
            self.load_locked()

    def sleep(self, seconds):
        self._check_stopped()
        if self.sleeper:
            self.sleeper(seconds)
            self.block_while_paused()
            return
        deadline = time.monotonic() + max(0, float(seconds))
        while time.monotonic() < deadline:
            self._check_stopped()
            if not self.gate.is_running():
                self.block_while_paused()
                return
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))

    def pause_for_failure(self, step_id, kind, reason):
        reason = str(reason or "失败")
        self.gate.pause(reason)
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            step["kind"] = kind
            step["status"] = "failed"
            step["error"] = reason
            state["paused"] = True
            state["pause_reason"] = reason
            state["paused_by"] = "failure"
            state["current_step"] = step_id
            state["phase"] = "paused"
            self.write_locked()
        self.emit(
            "已暂停：" + reason,
            "paused",
            step_id,
            "error",
            project_status="paused",
        )
        self.block_while_paused()

    def _attempts(self, step):
        try:
            return int(step.get("attempts") or 0)
        except (TypeError, ValueError):
            return 0

    def submit_once(self, step_id, kind, submit):
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            if step.get("remote_task_id"):
                return dict(step)
            if not step.get("idempotency_key"):
                step["idempotency_key"] = "step-%s-%s" % (step_id, uuid.uuid4().hex)
            step["attempts"] = self._attempts(step) + 1
            step["status"] = "running"
            step["kind"] = kind
            state["current_step"] = step_id
            state["phase"] = "images" if kind == "image" else "videos" if kind == "video" else kind
            self.write_locked()
            key = step["idempotency_key"]
            epoch = int(step.get("epoch") or 0)
        task = submit(key)
        remote_id = str(getattr(task, "id", "") or "")
        if not remote_id:
            raise RuntimeError("提交成功了，但没有任务号")
        poll_url = str(getattr(task, "poll_url", "") or "")
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            epoch_now = int(step.get("epoch") or 0)
            reset_during_submit = epoch_now != epoch or (
                step.get("status") == "pending" and not step.get("remote_task_id") and self._attempts(step) == 0
            )
            if reset_during_submit:
                return dict(step)
            step["remote_task_id"] = remote_id
            if kind == "image":
                source_url = str(getattr(task, "url", "") or "").strip()
                if source_url.startswith("http://") or source_url.startswith("https://"):
                    step["source_url"] = source_url
            if poll_url:
                step["poll_url"] = poll_url
            platform = str(getattr(task, "platform", "") or "").strip()
            if platform:
                step["video_platform"] = platform
            step["status"] = "running"
            step["kind"] = kind
            self.write_locked()
            self.last_remote_id = remote_id
            return dict(step)

    def on_submit_error(self, step_id, kind, label, error):
        with self.lock:
            step = (self.load_locked().get("steps") or {}).get(step_id) or blank_step(kind)
            attempts = self._attempts(step)
        # A still request is not idempotent. Only a refused 429 is safe to send again.
        if kind == "image" and getattr(error, "status", None) != 429:
            with self.lock:
                state = self.load_locked()
                step = state["steps"].get(step_id) or blank_step(kind)
                state["steps"][step_id] = step
                step["idempotency_key"] = ""
                self.write_locked()
            self.pause_for_failure(step_id, kind, str(error))
            return
        if is_transient(error):
            self.emit(
                "重新连接：%s，第 %s/%s 次" % (label, attempts, MAX_ATTEMPTS),
                "reconnect",
                step_id,
                "retrying",
            )
            if attempts >= MAX_ATTEMPTS:
                self.pause_for_failure(step_id, kind, "重新连接失败：" + str(error))
            else:
                self.sleep(backoff_seconds(attempts))
            return
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            step["idempotency_key"] = ""
            self.write_locked()
        self.pause_for_failure(step_id, kind, str(error))

    def on_poll_error(self, step_id, kind, label, error):
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            if is_transient(error):
                step["attempts"] = self._attempts(step) + 1
                step["status"] = "retrying"
                step["error"] = str(error)
                self.write_locked()
                attempts = self._attempts(step)
                transient = True
            else:
                step["error"] = str(error)
                self.write_locked()
                attempts = self._attempts(step)
                transient = False
        if not transient:
            self.pause_for_failure(step_id, kind, str(error))
            return
        self.emit(
            "重新连接：%s，第 %s/%s 次" % (label, attempts, MAX_ATTEMPTS),
            "reconnect",
            step_id,
            "retrying",
        )
        if attempts >= MAX_ATTEMPTS:
            self.pause_for_failure(step_id, kind, "重新连接失败：" + str(error))
            return
        self.sleep(backoff_seconds(attempts))

    def on_remote_failure(self, step_id, kind, label, message):
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            step["remote_task_id"] = ""
            step["poll_url"] = ""
            step["idempotency_key"] = ""
            step["status"] = "failed"
            step["error"] = message
            step["kind"] = kind
            state["current_step"] = step_id
            self.write_locked()
            attempts = self._attempts(step)
        if attempts >= MAX_ATTEMPTS:
            self.pause_for_failure(step_id, kind, message)
            return
        self.emit(
            "重试：%s，第 %s/%s 次（重新提交）" % (label, attempts, MAX_ATTEMPTS),
            "retry",
            step_id,
            "retrying",
        )
        self.sleep(backoff_seconds(attempts))

    def mark_done(self, step_id, kind, relative, public_url, generated=False):
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            if step.get("unaccepted"):
                from end.script_review import GenerationBlocked

                raise GenerationBlocked(
                    "未验收的下载不能记成完成",
                    {"ok": False, "status": "failed", "owner": "feed", "reason": "未验收的下载不能记成完成"},
                )
            if step.get("asset_still") and kind == "image":
                generated = False
                if step.get("public_url"):
                    public_url = step.get("public_url")
                if step.get("output_file"):
                    relative = step.get("output_file")
            state["steps"][step_id] = step
            step["kind"] = kind
            step["status"] = "done"
            step["output_file"] = relative
            step["error"] = ""
            if public_url:
                # Persist the canonical address, never a time-limited presigned
                # URL: run_state outlives signatures (same rule as images).
                step["public_url"] = get_image_store().persistent_url(public_url) or public_url
            if generated:
                step["local_override"] = False
                step["asset_still"] = False
            self.write_locked()
            return dict(step)

    def run_remote(self, step_id, kind, label, phase, submit, poll, download, interval, index, group_total):
        from end.script_review import GenerationBlocked

        path, relative = output_paths(self.work_dir, step_id, kind)
        success = IMAGE_SUCCESS if kind == "image" else VIDEO_SUCCESS
        failure = IMAGE_FAILURE if kind == "image" else VIDEO_FAILURE
        seen = None
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, kind)
            if step.get("unaccepted"):
                removed = False
                if path.is_file():
                    from end.script_review import quarantine_stale_download

                    removed = quarantine_stale_download(self.work_dir, path)
                    self._note_unaccepted(step_id, kind, relative, cleared=removed or not path.is_file())
                if path.is_file():
                    raise GenerationBlocked(
                        "归档仍未成功，活动文件保留并继续标记为不可接纳，不会当成当前结果，也不会重新提交",
                        {"ok": False, "status": "failed", "owner": "feed", "reason": "归档仍未成功"},
                    )
                if removed:
                    raise GenerationBlocked(
                        "重试归档已经成功，活动残留已清除，不会当成当前结果，也不会重新提交",
                        {"ok": False, "status": "failed", "owner": "feed", "reason": "活动残留已清除"},
                    )
                raise GenerationBlocked(
                    "这份下载未被接受，不会当成当前结果，也不会重新提交",
                    {"ok": False, "status": "failed", "owner": "feed", "reason": "下载未被接受"},
                )
            if (
                not step.get("remote_task_id")
                and step.get("video_mode") == "text"
                and _content_rejected(step.get("error"))
            ):
                self.pause_for_failure(step_id, kind, "内容安全拒绝了这一镜的文字提交，不再自动重试")
                seen = None
                continue
            if asset_still_locked(step, kind):
                kept = str(step.get("output_file") or relative)
                fresh = self.mark_done(step_id, kind, kept, step.get("public_url") or "")
                self.done_steps += 1
                self.emit(
                    "%s 已完成：%s" % (label, step_id),
                    phase,
                    step_id,
                    "done",
                    current=index,
                    total=group_total,
                )
                return fresh
            if _should_skip(step, path):
                fresh = self.mark_done(step_id, kind, relative, step.get("public_url") or "")
                self.done_steps += 1
                self.emit(
                    "%s 已完成：%s" % (label, step_id),
                    phase,
                    step_id,
                    "done",
                    current=index,
                    total=group_total,
                )
                return fresh
            if not step.get("remote_task_id") and self._attempts(step) >= MAX_ATTEMPTS:
                self.pause_for_failure(step_id, kind, step.get("error") or "失败次数已用完")
                seen = None
                continue
            if not step.get("remote_task_id"):
                self.emit(
                    label,
                    phase,
                    step_id,
                    "running",
                    current=index,
                    total=group_total,
                )
            try:
                step = self.submit_once(step_id, kind, submit)
            except GenerationBlocked:
                raise
            except (OSError, RuntimeError) as error:
                self.on_submit_error(step_id, kind, label, error)
                seen = None
                continue
            if not step.get("remote_task_id"):
                seen = None
                continue
            seen = None
            try:
                current = poll(step["remote_task_id"])
            except (OSError, RuntimeError) as error:
                self.on_poll_error(step_id, kind, label, error)
                continue
            fresh = self.reload_step(step_id, kind)
            if fresh.get("remote_task_id") != step.get("remote_task_id"):
                seen = None
                continue
            if int(fresh.get("epoch") or 0) != int(step.get("epoch") or 0):
                seen = None
                continue
            status = str(getattr(current, "status", "") or "")
            if kind == "image":
                status = status.upper()
            if status and status != seen:
                seen = status
                self.emit(
                    "%s：%s" % (label, remote_status_text(kind, status)),
                    phase,
                    step_id,
                    "running",
                    current=index,
                    total=group_total,
                )
            if status in success:
                try:
                    public_url = download(current, path) or ""
                except (OSError, RuntimeError) as error:
                    self.on_poll_error(step_id, kind, label, error)
                    continue
                from end.script_review import lease_still_current, quarantine_stale_download

                if not lease_still_current(self.work_dir, kind, step_id):
                    removed = quarantine_stale_download(self.work_dir, path)
                    self._note_unaccepted(step_id, kind, relative, cleared=removed)
                    if removed:
                        reason = "下载与当前审查不一致，已归档并移出活动路径，不会当成当前结果，也不会重新提交"
                    else:
                        reason = "下载与当前审查不一致，归档没有成功，活动文件保留并标记为不可接纳，不会当成当前结果，也不会重新提交"
                    raise GenerationBlocked(
                        reason,
                        {"ok": False, "status": "failed", "owner": "feed", "reason": reason},
                    )
                self.mark_done(step_id, kind, relative, public_url, generated=True)
                self.done_steps += 1
                self.emit(
                    "%s 完成" % label,
                    phase,
                    step_id,
                    "done",
                    current=index,
                    total=group_total,
                )
                return self.reload_step(step_id, kind)
            if status in failure:
                message = getattr(current, "error", "") or status
                self.on_remote_failure(step_id, kind, label, str(message or status))
                seen = None
                continue
            self.sleep(interval)

    def _note_unaccepted(self, step_id, kind, relative, cleared):
        """Persist a rejected download. Restart reads this from run_state."""
        with self.lock:
            state = self.load_locked()
            step = dict(state["steps"].get(step_id) or blank_step(kind))
            step["kind"] = kind
            step["status"] = "held"
            step["unaccepted"] = True
            step["output_file"] = "" if cleared else relative
            step["error"] = "未验收，不重新提交"
            state["steps"][step_id] = step
            state["current_step"] = step_id
            self.write_locked()

    def _unaccepted_clip(self, clip):
        clip = Path(clip)
        state = self.load_locked()
        try:
            target = clip.resolve()
        except OSError:
            target = clip
        for step_id, step in (state.get("steps") or {}).items():
            if not isinstance(step, dict) or not step.get("unaccepted"):
                continue
            named = _output_file(self.work_dir, step.get("output_file") or "")
            kind = step.get("kind") or "video"
            canonical, _relative = output_paths(self.work_dir, step_id, kind if kind in ("image", "video", "join") else "video")
            for candidate in (named, canonical):
                if candidate is None:
                    continue
                try:
                    if Path(candidate).resolve() == target:
                        return True
                except OSError:
                    if Path(candidate) == clip:
                        return True
        return False

    def run_join(self, clips):
        step_id = "join"
        path, relative = output_paths(self.work_dir, step_id, "join")
        from end.script_review import GenerationBlocked

        for clip in clips or []:
            if self._unaccepted_clip(clip):
                raise GenerationBlocked(
                    "未验收的下载不能拼进成片",
                    {"ok": False, "status": "failed", "owner": "feed", "reason": "未验收的下载不能拼进成片"},
                )
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "join")
            if _should_skip(step, path):
                self.mark_done(step_id, "join", relative, "")
                self.done_steps += 1
                self.emit("镜头已拼接", "join", step_id, "done")
                return path
            if self._attempts(step) >= MAX_ATTEMPTS and step.get("status") == "failed":
                self.pause_for_failure(step_id, "join", step.get("error") or "拼接失败")
                continue
            self.emit("正在拼接成片", "join", step_id, "running")
            try:
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("join")
                    state["steps"][step_id] = step
                    step["attempts"] = self._attempts(step) + 1
                    step["status"] = "running"
                    step["kind"] = "join"
                    state["current_step"] = step_id
                    state["phase"] = "join"
                    self.write_locked()
                join_clips(clips, path, self.joiner, self.aspect)
            except (OSError, RuntimeError) as error:
                reason = str(error)
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("join")
                    state["steps"][step_id] = step
                    step["status"] = "failed"
                    step["error"] = reason
                    self.write_locked()
                    attempts = self._attempts(step)
                if is_transient(error) and attempts < MAX_ATTEMPTS:
                    self.emit(
                        "重新连接：拼接成片，第 %s/%s 次" % (attempts, MAX_ATTEMPTS),
                        "reconnect",
                        step_id,
                        "retrying",
                    )
                    self.sleep(backoff_seconds(attempts))
                    continue
                self.pause_for_failure(step_id, "join", reason)
                continue
            self.mark_done(step_id, "join", relative, "")
            self.done_steps += 1
            with self.lock:
                state = self.load_locked()
                state["phase"] = "audio" if soundtrack_enabled(self.soundtrack) else "subtitles"
                self.write_locked()
            self.emit("镜头已拼接", "join", step_id, "done")
            return path

    def _media_seconds(self, path):
        if self.duration_of:
            return float(self.duration_of(path))
        ffmpeg = _ffmpeg_bin()
        if not ffmpeg:
            raise RuntimeError("本机没有 ffmpeg")
        seconds = (_clip_geometry(ffmpeg, path) or {}).get("duration")
        if not seconds or seconds <= 0:
            raise RuntimeError("读不到镜头时长：%s" % path)
        return float(seconds)

    def _invalidate_subtitles(self):
        """A fresh mix has to be burned again, or the deliverable keeps the old sound."""
        with self.lock:
            state = self.load_locked()
            step = (state.get("steps") or {}).get("subtitles")
            if not step or step.get("status") != "done":
                return
            step["status"] = "pending"
            step["output_file"] = ""
            self.write_locked()

    def run_audio(self, joined, clips, shots, spec=None):
        """After the join: music, and narration when that option is on. concat.mp4 stays unmixed."""
        step_id = "audio"
        path, relative = output_paths(self.work_dir, step_id, "audio")
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "audio")
            if _should_skip(step, path):
                self.mark_done(step_id, "audio", relative, "")
                self.done_steps += 1
                self.emit("声轨已铺好", "audio", step_id, "done")
                return path
            if self._attempts(step) >= MAX_ATTEMPTS and step.get("status") == "failed":
                self.pause_for_failure(step_id, "audio", step.get("error") or "声轨失败")
                continue
            self.emit("正在铺声轨", "audio", step_id, "running")
            try:
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("audio")
                    state["steps"][step_id] = step
                    step["attempts"] = self._attempts(step) + 1
                    step["status"] = "running"
                    step["kind"] = "audio"
                    step["output_file"] = relative
                    state["current_step"] = step_id
                    state["phase"] = "audio"
                    self.write_locked()
                concat = Path(joined).with_name("concat.mp4")
                if not concat.is_file() or concat.stat().st_size <= 0:
                    concat.write_bytes(Path(joined).read_bytes())
                fresh = read_spec_file(self.work_dir, spec)
                by_id = {}
                title = ""
                if fresh:
                    from end.locks import read_locks
                    _assets, fresh_shots = collect_steps(fresh, locks=read_locks(self.work_dir) if getattr(self, "work_dir", None) else None)
                    by_id = {shot["id"]: shot for shot in fresh_shots}
                    title = str(fresh.get("title") or "")
                current_shots = [by_id.get(shot["id"], shot) for shot in shots]
                durations = [self._media_seconds(clip) for clip in clips]
                result = lay_soundtrack(
                    self.work_dir,
                    current_shots,
                    durations,
                    self.soundtrack,
                    concat,
                    brief=self.brief,
                    client=self.minimax,
                    mixer=self.mixer,
                    duration_of=self.duration_of,
                    title=title,
                    target=path,
                )
                self.soundtrack_note = result.get("note") or ""
            except (OSError, RuntimeError) as error:
                reason = str(error)
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("audio")
                    state["steps"][step_id] = step
                    step["status"] = "failed"
                    step["error"] = reason
                    self.write_locked()
                    attempts = self._attempts(step)
                if is_transient(error) and attempts < MAX_ATTEMPTS:
                    self.emit(
                        "重新连接：铺声轨，第 %s/%s 次" % (attempts, MAX_ATTEMPTS),
                        "reconnect",
                        step_id,
                        "retrying",
                    )
                    self.sleep(backoff_seconds(attempts))
                    continue
                self.pause_for_failure(step_id, "audio", reason)
                continue
            self._invalidate_subtitles()
            self.mark_done(step_id, "audio", relative, "")
            self.done_steps += 1
            with self.lock:
                state = self.load_locked()
                state["phase"] = "subtitles"
                self.write_locked()
            if self.soundtrack_note:
                message = "没有旁白，保留镜头原声"
            else:
                message = "声轨已铺好"
            self.emit(message, "audio", step_id, "done")
            return path

    def _mark_film_done(self):
        with self.lock:
            state = self.load_locked()
            state["phase"] = "done"
            state["paused"] = False
            state["pause_reason"] = ""
            state["paused_by"] = ""
            self.write_locked()

    def run_subtitles(self, joined, shots, spec=None):
        """Last step: write 字幕.ass beside the film. The picture is not burned."""
        step_id = "subtitles"
        ass_path = self.work_dir / "outputs" / "字幕.ass"
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "subtitles")
            if step.get("status") == "done":
                self.done_steps += 1
                self._mark_film_done()
                self.emit("成片已生成，可以下载", "done", step_id, "done", percent=100)
                return joined
            if self._attempts(step) >= MAX_ATTEMPTS and step.get("status") == "failed":
                self.pause_for_failure(step_id, "subtitles", step.get("error") or "写出字幕失败")
                continue
            shots = shots_for_subtitles(self.work_dir, shots, spec)
            for shot in shots:
                clip, _relative = output_paths(self.work_dir, shot["id"], "video")
                if clip.is_file() and clip.stat().st_size > 0:
                    try:
                        shot["duration"] = self._media_seconds(clip)
                    except RuntimeError:
                        if not shot.get("duration"):
                            raise
            cues = subtitle_cues(shots)
            mixed = None
            if soundtrack_enabled(self.soundtrack):
                mixed, _relative = output_paths(self.work_dir, "audio", "audio")
            if mixed is not None and mixed.is_file() and mixed.resolve() != Path(joined).resolve():
                Path(joined).write_bytes(mixed.read_bytes())
            if not cues:
                self.mark_done(step_id, "subtitles", "", "")
                self.done_steps += 1
                self._mark_film_done()
                self.emit("这一集没有对白，成片不烧字幕", "done", step_id, "done", percent=100)
                return joined
            self.emit("正在写出字幕文件", "subtitles", step_id, "running")
            try:
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("subtitles")
                    state["steps"][step_id] = step
                    step["attempts"] = self._attempts(step) + 1
                    step["status"] = "running"
                    step["kind"] = "subtitles"
                    state["current_step"] = step_id
                    state["phase"] = "subtitles"
                    self.write_locked()
                width, height = frame_size(self.aspect)
                write_subtitle_ass(cues, ass_path, width, height)
            except (OSError, RuntimeError) as error:
                reason = str(error)
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("subtitles")
                    state["steps"][step_id] = step
                    step["status"] = "failed"
                    step["error"] = reason
                    self.write_locked()
                    attempts = self._attempts(step)
                if is_transient(error) and attempts < MAX_ATTEMPTS:
                    self.emit(
                        "重新连接：写出字幕，第 %s/%s 次" % (attempts, MAX_ATTEMPTS),
                        "reconnect",
                        step_id,
                        "retrying",
                    )
                    self.sleep(backoff_seconds(attempts))
                    continue
                self.pause_for_failure(step_id, "subtitles", reason)
                continue
            self.mark_done(step_id, "subtitles", "字幕.ass", "")
            self.done_steps += 1
            self._mark_film_done()
            self.emit("字幕已另存，成片不烧字幕", "done", step_id, "done", percent=100)
            return joined


def read_spec_file(work_dir, fallback=None):
    """Prefer spec.json so edits made after the loop started are visible."""
    path = Path(work_dir) / "spec.json"
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            return data
    return fallback if isinstance(fallback, dict) else None


def find_asset(spec, asset_id, fallback):
    if spec:
        assets, _shots = collect_steps(spec)
        for item in assets:
            if item["id"] == asset_id:
                return item
    return fallback


def find_shot(spec, shot_id, fallback):
    shots = []
    if spec:
        _assets, shots = collect_steps(spec)
        for index, item in enumerate(shots):
            if item["id"] == shot_id:
                return item, shots, index
    if fallback:
        return fallback, [fallback], 0
    return None, [], 0


def shots_for_subtitles(work_dir, shots, spec=None):
    """Burn the script currently on disk. Finished runs never reach this."""
    fresh = read_spec_file(work_dir, spec)
    if not fresh:
        return shots
    _assets, fresh_shots = collect_steps(fresh)
    if not fresh_shots:
        return shots
    groups = assign_dialogues(fresh, fresh_shots)
    for shot, lines in zip(fresh_shots, groups):
        shot["spoken"] = lines
    return fresh_shots


def dependent_image_url(ctx, asset):
    """Public URL of a generated parent. A replaced still is not reused."""
    parent_id = (asset or {}).get("depends_on") or ""
    if not parent_id:
        return None
    step = ctx.reload_step(parent_id, "image")
    if step.get("unaccepted"):
        raise RuntimeError("资产 %s 依赖的 %s 还不能当作当前图" % (asset.get("id") or "", parent_id))
    if step.get("local_override"):
        return None
    url = str(step.get("public_url") or "")
    if not url:
        raise RuntimeError("资产 %s 依赖的 %s 没有公网地址" % (asset["id"], parent_id))
    return get_image_store().refresh_url(url) or url


def _cover_min_side(width, height, minimum=MIN_REFERENCE_SIDE):
    """Scale by max(minimum/w, minimum/h) and ceil so both sides are >= minimum."""
    width = int(width)
    height = int(height)
    if width <= 0 or height <= 0:
        raise RuntimeError("参考图尺寸无效")
    if width >= minimum and height >= minimum:
        return width, height
    if width <= height:
        new_width = minimum
        new_height = (height * minimum + width - 1) // width
    else:
        new_height = minimum
        new_width = (width * minimum + height - 1) // height
    if new_width < minimum:
        new_width = minimum
    if new_height < minimum:
        new_height = minimum
    return new_width, new_height


def _reference_publish_name(source_name):
    """Stable new object name. U2.png becomes U2_ref.png, matching the manual fix."""
    source = Path(str(source_name or "still.png"))
    suffix = source.suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
        suffix = ".png"
    candidate = "%s_ref%s" % (source.stem or "still", suffix)
    if valid_image_filename(candidate):
        return candidate
    if valid_image_filename(source.name):
        return source.name
    return ""


def _cache_bust(url, previous):
    """Same object key as the URL that already failed gets a fresh query."""

    def bare(value):
        return str(value or "").split("#", 1)[0].split("?", 1)[0]

    if not url or bare(url) != bare(previous):
        return url
    joiner = "&" if "?" in str(url) else "?"
    return "%s%sv=%d" % (url, joiner, int(time.time() * 1000))


def _append_render_log(work_dir, text):
    project_id = _project_id_of_path(work_dir)
    if render_stopped(project_id) or _project_deleted(project_id):
        # Deleted project: do not recreate outputs/ just to log a failure.
        return
    path = Path(work_dir) / "outputs" / "render.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = str(text)
    if not line.endswith("\n"):
        line += "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


def _ffmpeg_cover_still(source, dest, width, height):
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError(
            "本机没有 ffmpeg，不能把参考图放大到 %d×%d" % (MIN_REFERENCE_SIDE, MIN_REFERENCE_SIDE)
        )
    dest = Path(dest)
    dest_project = _project_id_of_path(dest)
    if render_stopped(dest_project) or _project_deleted(dest_project):
        raise RenderCancelled("项目已删除，停止出片")
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(dest.stem + ".part" + dest.suffix)
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vf",
            "scale=%d:%d:flags=lanczos" % (width, height),
            "-frames:v",
            "1",
            str(temporary),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
        try:
            if temporary.is_file():
                temporary.unlink()
        except OSError:
            pass
        detail = (proc.stdout or "").strip()
        raise RuntimeError("参考图放大失败：%s" % (detail[-300:] or "ffmpeg 没有写出图片"))
    temporary.replace(dest)
    return dest


def ensure_reference_min_side(work_dir, project_id, asset_id, public_url="", source=None):
    """Enlarge a reference still below the 240px floor.

    Returns (url, output_file). output_file is relative to outputs/ and empty
    when this file is already large enough or not a readable image. The url is
    the one a later image= submit should send.
    """
    public_url = str(public_url or "").strip()
    path = Path(source) if source else None
    if path is None or not path.is_file():
        return public_url, ""
    size = image_size(path)
    if not size:
        return public_url, ""
    width, height = size
    if width >= MIN_REFERENCE_SIDE and height >= MIN_REFERENCE_SIDE:
        return public_url, ""
    if not project_id:
        raise RuntimeError(
            "参考图 %s 小于 %d×%d，没有项目编号，不能重新发布"
            % (asset_id, MIN_REFERENCE_SIDE, MIN_REFERENCE_SIDE)
        )
    filename = _reference_publish_name(path.name)
    if not filename:
        raise RuntimeError("参考图 %s 的文件名无法重新发布" % asset_id)
    target_w, target_h = _cover_min_side(width, height, MIN_REFERENCE_SIDE)
    dest = path.with_name(filename)
    same_file = dest.resolve() == path.resolve()
    written = path.with_name(path.stem + "_upscaled" + (path.suffix or ".png")) if same_file else dest
    _ffmpeg_cover_still(path, written, target_w, target_h)
    measured = image_size(written)
    if not measured or measured[0] < MIN_REFERENCE_SIDE or measured[1] < MIN_REFERENCE_SIDE:
        raise RuntimeError(
            "参考图 %s 放大后仍小于 %d×%d（%s）"
            % (asset_id, MIN_REFERENCE_SIDE, MIN_REFERENCE_SIDE, measured)
        )
    if same_file:
        written.replace(path)
        written = path
    hosted = get_image_store().publish(project_id, filename, written.read_bytes())
    hosted = _cache_bust(hosted, hosted if same_file else public_url)
    _append_render_log(
        work_dir,
        "参考图 %s 小于 %d×%d（%d×%d），已放大到 %d×%d 并重新发布 %s"
        % (
            asset_id,
            MIN_REFERENCE_SIDE,
            MIN_REFERENCE_SIDE,
            width,
            height,
            measured[0],
            measured[1],
            hosted,
        ),
    )
    return hosted, "images/%s" % filename


def _reference_still_path(work_dir, asset_id, step):
    """Prefer the file this step already publishes. Fall back to images/{id}.png."""
    saved = _output_file(work_dir, (step or {}).get("output_file") or "")
    if saved is not None and saved.is_file():
        return saved
    canonical, _relative = output_paths(work_dir, asset_id, "image")
    if canonical.is_file():
        return canonical
    return None


def _remember_published_reference(work_dir, project_id, asset_id, url, output_file):
    with project_lock(project_id or str(Path(work_dir))):
        state = load_run_state(work_dir)
        steps = state.setdefault("steps", {})
        step = steps.get(asset_id)
        if not step:
            step = blank_step("image")
            steps[asset_id] = step
        if url:
            step["public_url"] = url
        if output_file:
            step["output_file"] = output_file
        save_run_state(work_dir, state)


def _prepare_reference_still(ctx, asset_id, step):
    """Safety net: a stored tiny URL is replaced before submit, including retries."""
    source = _reference_still_path(ctx.work_dir, asset_id, step)
    hosted, relative = ensure_reference_min_side(
        ctx.work_dir,
        ctx.project_id,
        asset_id,
        str((step or {}).get("public_url") or ""),
        source=source,
    )
    if not relative:
        return step
    _remember_published_reference(ctx.work_dir, ctx.project_id, asset_id, hosted, relative)
    return ctx.reload_step(asset_id, "image")


def image_input_urls(ctx, asset):
    """Image 2 `image` urls for one generated asset.

    references: the upload public URLs, even when that step is local_override.
    depends_on, and no references: the previous generated still.
    neither: no image is sent.

    A reference file under 240×240 is enlarged and republished first, so
    the edit request does not receive the tiny URL.
    """
    asset = asset or {}
    refs = [str(ref).strip() for ref in (asset.get("references") or []) if str(ref).strip()]
    if refs:
        urls = []
        for ref_id in refs:
            step = ctx.reload_step(ref_id, "image")
            step = _prepare_reference_still(ctx, ref_id, step)
            url = _publish_step_url(ctx, ref_id, step)
            if not _http_media_url(url):
                raise RuntimeError("资产 %s 的参考图 %s 没有公网地址" % (asset.get("id") or "", ref_id))
            urls.append(url)
        return urls
    url = dependent_image_url(ctx, asset)
    return [url] if url else []


def _publish_step_url(ctx, asset_id, step):
    """Replace a URL on our own media host with the address remote workers can open."""
    current = str((step or {}).get("public_url") or "").strip()
    filename = "%s.png" % asset_id
    output = str((step or {}).get("output_file") or "")
    if output:
        name = Path(output).name
        if name:
            filename = name
    source = _output_file(ctx.work_dir, output) if output else None
    if source is None:
        source, _relative = output_paths(ctx.work_dir, asset_id, "image")
    store = get_image_store()
    if current and not store.owns_url(current):
        return current
    if not ctx.project_id:
        return current
    hosted = store.ensure_remote(ctx.project_id, filename, current, source=source)
    if hosted and hosted != current:
        _remember_public_url(ctx.work_dir, ctx.project_id, asset_id, hosted)
    return hosted


def _remember_public_url(work_dir, project_id, asset_id, url):
    url = get_image_store().persistent_url(url) or str(url or "").strip()
    with project_lock(project_id or str(Path(work_dir))):
        state = load_run_state(work_dir)
        step = (state.get("steps") or {}).get(asset_id)
        if not step or step.get("public_url") == url:
            return
        step["public_url"] = url
        save_run_state(work_dir, state)


def _http_media_url(value):
    text = str(value or "").strip()
    lowered = text.lower()
    if lowered.startswith("https://") or lowered.startswith("http://"):
        return text
    return ""


def _saved_image(ctx, asset_id):
    """A still that is already on disk but was not part of this run's image tasks."""
    with ctx.lock:
        state = ctx.load_locked()
        step = dict((state.get("steps") or {}).get(asset_id) or {})
    if not step or step.get("unaccepted"):
        return None
    path, _relative = output_paths(ctx.work_dir, asset_id, "image")
    saved = _output_file(ctx.work_dir, step.get("output_file") or "")
    if saved is not None:
        path = saved
    if not path.is_file() and not _http_media_url(step.get("public_url")):
        return None
    return {
        "path": path,
        "url": step.get("public_url") or "",
        "local_override": bool(step.get("local_override")),
    }


def _reference_url(info, project_id=""):
    """图生视频和参考图生视频只接受能打开的 HTTP(S) 网址。

    An existing http(s) address wins. A still that only has this service's
    /media address is published to COS first.
    """
    url = _http_media_url((info or {}).get("url"))
    filename = Path(str((info or {}).get("path") or "")).name
    store = get_image_store()
    if (info or {}).get("local_override") and project_id and filename:
        hosted = store.ensure_remote(project_id, filename, url, source=(info or {}).get("path"))
        return store.refresh_url(hosted) or hosted
    if url and not store.owns_url(url):
        return store.refresh_url(url) or url
    if url:
        return store.refresh_url(url) or url
    raise RuntimeError("参考图没有公网地址，出镜只接受 HTTP(S) 网址")


class _VideoHandle(object):
    def __init__(self, task_id, poll_url, platform=""):
        self.id = task_id
        self.poll_url = poll_url or ""
        self.platform = platform or ""
        self.status = "submitted"


def _video_handle(task_id, poll_url, platform=""):
    return _VideoHandle(task_id, poll_url, platform)


class LayoutAudio(object):
    """Speech goes through the Qwen layout. Music is refused by that layout."""

    def __init__(self, layout=None):
        self.layout = layout

    def _layout(self):
        if self.layout is None:
            from end.remote import LayoutClient

            self.layout = LayoutClient()
        return self.layout

    def synthesize(self, text, dest, voice_id=None):
        return self._layout().speak(text, dest, voice_id=voice_id)

    def generate_music(self, prompt, dest):
        return self._layout().compose(prompt, dest)


class _RememberedStill(object):
    def __init__(self, task_id, url):
        self.id = task_id
        self.status = "SUCCEEDED"
        self.url = url
        self.error = ""
        self.revised_prompt = ""


def _remembered_still(task_id, url):
    return _RememberedStill(task_id, url)


def _png_still_bytes(data):
    """Keep png. jpeg and webp become png, matching the replace-image upload path."""
    if not data:
        raise RuntimeError("生图没有图片数据")
    if data.startswith(b"\x89PNG"):
        return data
    if data.startswith(b"\xff\xd8\xff"):
        suffix = ".jpg"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        suffix = ".webp"
    else:
        return data
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        raise RuntimeError("本机没有 ffmpeg，不能把生图结果转成 png")
    folder = Path(tempfile.mkdtemp(prefix="aivideo-still-"))
    source = folder / ("source" + suffix)
    temporary = folder / "out.png"
    try:
        source.write_bytes(data)
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(source), str(temporary)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if proc.returncode != 0 or not temporary.is_file() or temporary.stat().st_size <= 0:
            raise RuntimeError("ffmpeg 转 png 失败：%s" % ((proc.stdout or "")[-300:]))
        return temporary.read_bytes()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _publish_generated_still(ctx, asset_id, path, provider_url):
    """Download already wrote the file. Publish those bytes and do not keep the 24h URL."""
    path = Path(path)
    payload = path.read_bytes()
    png = _png_still_bytes(payload)
    if png != payload:
        temporary = path.with_name(path.name + ".part")
        temporary.write_bytes(png)
        temporary.replace(path)
    if not ctx.project_id:
        return provider_url
    filename = "%s.png" % asset_id
    if not valid_image_filename(filename):
        filename = path.name
    hosted = get_image_store().publish(ctx.project_id, filename, png)
    if hosted and hosted != provider_url:
        _append_render_log(ctx.work_dir, "生图已写入图片库 %s" % hosted)
    return hosted


def _publish_generated_clip(ctx, path, provider_url=""):
    """Local file is already written. Upload it and prefer that address over a 24h URL."""
    path = Path(path)
    if not getattr(ctx, "project_id", None) or not path.is_file():
        return provider_url
    try:
        hosted = get_image_store().ensure_clip(ctx.project_id, path.name, source=path)
    except Exception as error:
        _append_render_log(ctx.work_dir, "片段上传失败：%s" % error)
        return provider_url
    if hosted and hosted != provider_url:
        _append_render_log(ctx.work_dir, "片段已写入对象存储 %s" % (get_image_store().persistent_url(hosted) or hosted))
    return hosted or provider_url


def _publish_generated_film(ctx, path):
    path = Path(path)
    if not getattr(ctx, "project_id", None) or not path.is_file():
        return ""
    try:
        hosted = get_image_store().ensure_video(ctx.project_id, path.name, source=path)
    except Exception as error:
        _append_render_log(ctx.work_dir, "成片上传失败：%s" % error)
        return ""
    if hosted:
        _append_render_log(ctx.work_dir, "成片已写入对象存储 %s" % (get_image_store().persistent_url(hosted) or hosted))
    return hosted


def run_local_pipeline(
    spec,
    work_dir,
    on_progress=None,
    project_id=None,
    icreat=None,
    cr=None,
    sleeper=None,
    joiner=None,
    burner=None,
    images_only=False,
    soundtrack="off",
    brief="",
    minimax=None,
    mixer=None,
    duration_of=None,
    template=None,
    aspect="",
    video_submit_mode="generate",
    reviewer=None,
):
    """Generate stills, then clips, join them, optionally mix a soundtrack, then write 字幕.ass.

    images_only stops after the stills. Video, join, soundtrack, and subtitles are left for a later run.
    """
    from end.locks import read_locks

    assets, shots = collect_steps(spec, locks=read_locks(work_dir) if work_dir else None)
    from end.seam_ledger import seam_blocks_render

    blocked = seam_blocks_render(spec, shots)
    if blocked:
        raise RuntimeError(blocked)
    aspect = aspect or resolve_aspect(spec, brief)
    if not images_only and not aspect:
        raise RuntimeError("没有锁定画幅，不能默认竖屏")
    if images_only:
        if not assets:
            raise ValueError("没有可用的资产图")
    elif not assets or not shots:
        raise ValueError("没有可用的资产图或镜头")
    assets = ordered_assets(assets)
    if icreat is None:
        from end.remote import RemoteImageClient

        icreat = RemoteImageClient()
    if not images_only and cr is None:
        from end.remote import RemoteVideoClient

        cr = RemoteVideoClient()
    mode = normalize_soundtrack(soundtrack)
    if soundtrack_enabled(mode) and not images_only and minimax is None:
        from end.remote import RemoteAudio

        minimax = RemoteAudio()
    ctx = RenderContext(
        work_dir,
        on_progress=on_progress,
        project_id=project_id or "",
        icreat=icreat,
        cr=cr,
        sleeper=sleeper,
        joiner=joiner,
        burner=burner,
        soundtrack=mode,
        brief=brief or "",
        minimax=minimax,
        mixer=mixer,
        duration_of=duration_of,
        template=template,
        aspect=aspect,
        video_submit_mode=video_submit_mode,
    )
    if project_id:
        register_thread(project_id)
    if render_stopped(project_id):
        raise RenderCancelled("项目已删除，停止出片")
    from end.script_review import (
        GenerationBlocked,
        authorize_image_submit,
        authorize_video_submit,
        record_generation_technical,
        technical_generation_block,
        user_image_ids,
    )

    def ids_for(shot, _index):
        return user_image_ids(ctx.work_dir, shot)

    del reviewer
    block = technical_generation_block(
        ctx.work_dir,
        spec,
        brief=ctx.brief,
        template=ctx.template,
        soundtrack=ctx.soundtrack,
        user_ids_for=ids_for,
    )
    if block:
        raise GenerationBlocked(block["reason"], block)
    record_generation_technical(
        ctx.work_dir,
        spec,
        brief=ctx.brief,
        template=ctx.template,
        soundtrack=ctx.soundtrack,
        user_ids_for=ids_for,
    )
    ctx.work_dir.mkdir(parents=True, exist_ok=True)
    (ctx.work_dir / "outputs" / "images").mkdir(parents=True, exist_ok=True)
    (ctx.work_dir / "outputs" / "clips").mkdir(parents=True, exist_ok=True)
    tail_steps = 3 if soundtrack_enabled(mode) else 2
    ctx.total_steps = len(assets) if images_only else len(assets) + len(shots) + tail_steps
    if images_only:
        ctx.emit("Debug：开始生图", "images", assets[0]["id"], "running")
    else:
        steps = "MiniMax 生图 / MiniMax H3 出镜 / 本机拼接"
        if soundtrack_enabled(mode):
            steps += " / 千问旁白"
        steps += " / 字幕另存"
        ctx.emit(
            "开始出片：" + steps,
            "images",
            assets[0]["id"],
            "running",
        )

    images = {}
    for index, asset in enumerate(assets, start=1):
        label = "生图 %s/%s：%s %s" % (index, len(assets), asset["id"], asset["title"])

        def submit(key, asset_id=asset["id"], fallback=asset):
            del key
            current = find_asset(read_spec_file(ctx.work_dir, spec), asset_id, fallback)
            urls = image_input_urls(ctx, current)
            image = urls or None
            size = None
            if ctx.aspect in FRAME_SIZES:
                width, height = FRAME_SIZES[ctx.aspect]
                size = "%d*%d" % (width, height)
            text = authorize_image_submit(
                ctx.work_dir,
                current["id"],
                bool(urls),
                template=ctx.template,
                brief=ctx.brief,
                project_id=ctx.project_id,
            )
            return icreat.submit_image(
                text,
                image=image,
                size=size,
            )

        def poll(task_id, asset_id=asset["id"]):
            try:
                current = icreat.query_status(task_id)
            except (OSError, RuntimeError):
                saved = str(ctx.reload_step(asset_id, "image").get("source_url") or "")
                if not saved:
                    raise
                return _remembered_still(task_id, saved)
            if str(getattr(current, "status", "") or "").upper() == "SUCCEEDED" and not getattr(current, "url", ""):
                saved = str(ctx.reload_step(asset_id, "image").get("source_url") or "")
                if saved:
                    current.url = saved
            return current

        def download(task, path, asset_id=asset["id"]):
            url = str(getattr(task, "url", "") or "")
            revised = str(getattr(task, "revised_prompt", "") or "")
            if not url:
                result = icreat.get_result(getattr(task, "id", "") or "")
                url = str(getattr(result, "url", "") or "")
                if not revised:
                    revised = str(getattr(result, "revised_prompt", "") or "")
            if not url:
                raise RuntimeError("生图没有返回图片地址")
            icreat.download_image(url, path)
            if revised:
                _append_render_log(ctx.work_dir, "生图提示词已增强：%s" % revised[:500])
            return _publish_generated_still(ctx, asset_id, path, url)

        fresh = ctx.run_remote(
            asset["id"],
            "image",
            label,
            "images",
            submit,
            poll,
            download,
            IMAGE_POLL_SEC,
            index,
            len(assets),
        )
        saved_path, _relative = output_paths(ctx.work_dir, asset["id"], "image")
        images[asset["id"]] = {
            "path": saved_path,
            "url": fresh.get("public_url") or "",
            "local_override": bool(fresh.get("local_override")),
        }

    if images_only:
        with ctx.lock:
            state = ctx.load_locked()
            state["phase"] = "images"
            state["paused"] = False
            state["pause_reason"] = ""
            state["paused_by"] = ""
            ctx.write_locked()
        ctx.emit(
            "Debug：图片已生成，视频、拼接和字幕暂不执行",
            "image_debug",
            assets[-1]["id"],
            "done",
            percent=100,
        )
        return {
            "prompt_id": ctx.last_remote_id,
            "video_file": "",
            "image_files": {key: Path(value["path"]).name for key, value in images.items()},
            "clip_files": [],
            "stopped_after": "images",
        }

    for shot, spoken in zip(shots, assign_dialogues(spec, shots)):
        shot["spoken"] = spoken

    clips = []

    for index, shot in enumerate(shots, start=1):
        label = "视频 %s/%s：%s" % (index, len(shots), shot["id"])
        shot_id = shot["id"]

        def submit(key, shot_id=shot["id"], fallback=shot, index=index):
            fresh = read_spec_file(ctx.work_dir, spec)
            current, fresh_shots, shot_index = find_shot(fresh, shot_id, fallback)
            if fresh and fresh_shots:
                spoken_groups = assign_dialogues(fresh, fresh_shots)
                spoken = spoken_groups[shot_index] if shot_index < len(spoken_groups) else []
                prompt_index = shot_index
            else:
                spoken = list(fallback.get("spoken") or [])
                prompt_index = index - 1
            asset_ids = list(current.get("images") or [])
            user_ids = [
                asset_id
                for asset_id in asset_ids
                if ctx.reload_step(asset_id, "image").get("local_override")
            ]
            previous_shot = fresh_shots[shot_index - 1] if shot_index > 0 else None
            previous = clips[-1] if clips else None
            if previous_shot is not None and not _clip_on_disk(previous):
                candidate, _candidate_relative = output_paths(ctx.work_dir, previous_shot.get("id"), "video")
                if _clip_on_disk(candidate):
                    previous = candidate
            mode = choose_video_mode(current, user_image_ids=user_ids)
            source = str(current.get("first_frame_source") or "")
            use_tail = mode in ("first_frame", "first_last_frame") and source == "previous_tail"
            tail_url = ""
            if use_tail:
                tail_url = _require_previous_tail(
                    ctx,
                    current,
                    previous_shot,
                    previous,
                    unit_index=shot_index - 1 if shot_index else None,
                )
                if tail_url:
                    tail_url = get_image_store().refresh_url(tail_url) or tail_url

            def url_for(asset_id):
                info = images.get(asset_id) or _saved_image(ctx, asset_id)
                if not info:
                    raise RuntimeError("镜头 %s 缺少参考图 %s" % (current["id"], asset_id))
                images[asset_id] = info
                url = _reference_url(info, project_id=ctx.project_id)
                if url and url != (info.get("url") or ""):
                    info["url"] = url
                    _remember_public_url(ctx.work_dir, ctx.project_id, asset_id, url)
                return url, info.get("path")

            _aspect, media = assemble_shot_media(current, mode, url_for, tail_url)
            text = authorize_video_submit(
                ctx.work_dir,
                shot_id,
                bool(tail_url),
                user_image_ids=user_ids,
                template=ctx.template,
                soundtrack=ctx.soundtrack,
                brief=ctx.brief,
                project_id=ctx.project_id,
            )
            _remember_video_mode(ctx, shot_id, mode)
            # Only text-to-video accepts aspect_ratio. Image and reference follow the input image.
            if mode == "text" and not ctx.aspect:
                raise RuntimeError("没有锁定画幅，不能默认竖屏")
            ratio = ctx.aspect if mode == "text" else None
            # Shot media mode is text, frames, or reference. Parameter mode
            # is separate: a full render uses generate; a retouch rerun uses preview.
            ctx._check_stopped()
            return cr.submit_video(
                text,
                model=VIDEO_MODE_MODELS[mode],
                duration=current["duration"],
                aspect_ratio=ratio,
                images=media or None,
                idempotency_key=key,
                timeout=180,
                mode=ctx.video_submit_mode,
            )

        def poll(task_id, shot_id=shot_id):
            step = ctx.reload_step(shot_id, "video")
            return cr.poll_video(
                _video_handle(task_id, step.get("poll_url") or "", step.get("video_platform") or "")
            )

        def download(task, path):
            temporary = Path(str(path) + ".part")
            cr.download_video(task, temporary)
            ctx._check_stopped()
            if temporary.is_file():
                temporary.replace(path)
            provider_url = getattr(task, "url", "") or ""
            return _publish_generated_clip(ctx, path, provider_url)

        ctx.run_remote(
            shot_id,
            "video",
            label,
            "videos",
            submit,
            poll,
            download,
            VIDEO_POLL_SEC,
            index,
            len(shots),
        )
        clip_path, _relative = output_paths(ctx.work_dir, shot_id, "video")
        clips.append(clip_path)
        _capture_finished_tail(ctx, shot, clip_path, unit_index=index - 1)

    joined = ctx.run_join(clips)
    if soundtrack_enabled(ctx.soundtrack):
        ctx.run_audio(joined, clips, shots, spec)
    joined = ctx.run_subtitles(joined, shots, spec)
    _publish_generated_film(ctx, joined)
    return {
        "prompt_id": ctx.last_remote_id,
        "video_file": joined.name,
        "image_files": {key: Path(value["path"]).name for key, value in images.items()},
        "clip_files": [path.name for path in clips],
    }
