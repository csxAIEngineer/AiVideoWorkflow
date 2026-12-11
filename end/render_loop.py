"""Local render: MiniMax stills, video clips, ffmpeg join, optional Qwen narration, then write 字幕.ass."""

import base64
import contextlib
import hashlib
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

# AR-04 R2：ffmpeg 工艺与提示词构造已移入 end/render/（纯移动）。
# 此处 re-export 保住 tests 与兄弟模块的 patch("end.render_loop.X") /
# from end.render_loop import X 门面；单例与线程管理仍在本模块。
from end.render.ffmpeg import (
    CAPTION_LIMIT,
    CLIP_DURATION_TOLERANCE_SECONDS,
    FRAME_HEIGHT,
    FRAME_SIZES,
    FRAME_WIDTH,
    REFERENCE_VIDEO_TAIL_SECONDS,
    SUBTITLE_FONT,
    SUBTITLE_FONTS_DIR,
    _INNER_PUNCT,
    _ass_filter,
    _ass_text,
    _ass_time,
    _clip_geometry,
    _ffmpeg_bin,
    _ffprobe_bin,
    _missing_subtitle_glyphs,
    _normalize_join_command,
    build_subtitle_ass,
    burn_joined_subtitles,
    clip_seconds_ledger,
    display_caption,
    ffmpeg_burn_subtitles,
    ffmpeg_join,
    ffmpeg_tail_clip,
    frame_size,
    ffprobe_seconds,
    join_clips,
    media_container_kind,
    resolve_aspect,
    split_caption,
    subtitle_cues,
    write_subtitle_ass,
)
from end.render.prompts import (
    ASPECT_RATIOS,
    FACE_LOCK,
    FRAME_OPENING,
    FRAME_VIDEO_EXTS,
    H3_MAX_REFERENCE_IMAGES,
    H3_NO_ONSCREEN_CAPTION,
    NO_ONSCREEN_CAPTION,
    TAIL_SOURCE_VENDOR,
    VIDEO_MODEL,
    VIDEO_MODES,
    VIDEO_MODE_MODELS,
    WAN_REFERENCE_SHEET_GUIDE,
    _CHINESE_LANG_TAG,
    _DIALOGUE_MARK,
    _MINIMAX_MODEL_NAMES,
    _SPOKEN_D_TAG,
    _WAN_DIALOGUE_FIELD,
    _WAN_HAS_SPEECH,
    _WAN_META_SPEAKERS,
    _WAN_NAMED_FIELD,
    _WAN_SAYS,
    _WAN_SLOT_LABELS,
    _append_lock,
    _clearly_minimax_h3_only,
    _contains_line,
    _explicit_lines,
    _h3_shaped,
    _jpeg_size,
    _norm_line,
    _numbered_blocks,
    _reshape_wan_delivery,
    _resolve_first_frame,
    _unwrap_spoken_d_tags,
    _wan_dump_fields,
    _wan_dump_part,
    _wan_official_lines,
    _with_caption_lock,
    _with_reference_sheet_guide,
    aspect_for_image,
    assemble_shot_media,
    assign_dialogues,
    choose_continuity,
    choose_video_mode,
    compact_data_url,
    continuity_caps,
    data_url,
    delivery_prompt,
    image_prompt,
    image_size,
    media_extension,
    nearest_aspect_ratio,
    spoken_lines,
    tail_source,
)

log = logging.getLogger(__name__)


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


SUBMIT_MEDIA_SOURCE = "submit_media"


def _record_media_failures(spec, failures):
    from end.board_shots import record_packing_failures

    record_packing_failures(spec, failures, SUBMIT_MEDIA_SOURCE)


def freshen_media_entries(entries):
    """提交前重签快过期的素材地址（判据在根级 `media_ttl`，store 在本进程）。

    没接 store 的测试路径原样放行——闸门是加固项，不该因为环境缺件把提交变成必然失败。
    """
    try:
        from end.asset_io import freshen_media_entries as _fresh

        return _fresh(entries or [])
    except (ImportError, OSError, AttributeError) as error:
        # 只兜"环境缺件"这一类（没有 store、路径不可用、老平台对象没这个方法）。
        # **SyntaxError / NameError / TypeError 一律照原样抛**：那是代码坏了。
        # 上一版用裸 Exception 兜住了一次瞬时语法错误，表现是一行 warning 然后**放行**——
        # 一道会因为代码写坏而静默通过的闸门，比没有闸门更危险：它让人以为防住了。
        if not entries:
            return entries, []
        log.warning("素材时效闸门没跑起来（环境缺件，留痕放行）：%s", str(error)[:120])
        return entries, []


def audit_reference_numbering(prompt, media, scope="", context="", assets=None, route=None):
    """编号 ↔ media 顺序对账。取不到实现时返回 ``[]``（不假装通过，也不误伤提交）。"""
    try:
        from end.board_shots import audit_reference_numbering as _audit
        from end.board_shots import OWNER_FEED

        # `assets` / `route` 必须传：不传时生产层问不出图册与配额，
        # 三条话术只能降级成"未挂"这一种说法，**"被上限截断"永远说不出口**——
        # 而这两种的修法完全不同（删引用/回 P3 挂 vs 减引用或换路线）。
        return _audit(prompt, media, scope=scope, owner=OWNER_FEED, context=context,
                      assets=assets, route=route)
    except (ImportError, OSError, AttributeError) as error:
        # 同上：只兜环境缺件。代码坏了必须抛——不能让"对账没跑"看起来像"对账通过"。
        log.warning("编号对账没跑起来（环境缺件，本次不记账）：%s", str(error)[:120])
        return []


def normalize_video_submit_mode(value, locks=None):
    """提交参数档。`preview`/`generate` 是**语义档**，真正发出去的档名由路线包决定。

    P3 补的断链：`config/route_packs.json` 的 `protocol.profiles` 写着这条包用哪个
    `config/video_catalog.json` 参数档（happywan-45 → `preview-480` / `generate-720`，
    绑 bailian + happywan-prime），而这里过去只认两个字面，所以包选了、发出去还是 wan3。
    包没登记特殊档 → 按原语义档走（是"这条包没有特殊档"，不是猜）。
    """
    text = str(value or "").strip().lower()
    kind = text if text in ("preview", "generate") else "generate"
    try:
        from end.locks import route_submit_profile

        profile = route_submit_profile(locks, kind)
    except Exception:          # 包表读不到：退回语义档，行为与改前一致（不是拿常数冒充路线）
        profile = ""
    return str(profile or "").strip() or kind


def empty_state():
    return {
        "phase": "",
        "paused": False,
        "pause_reason": "",
        "paused_by": "",
        "current_step": "",
        "steps": {},
        # WS-3：单元划分的裁决来源（``packing_gate.packing_record`` 的三键形状）。
        # 老 run_state.json 没这一格 → load_run_state 的 ``state.update(data)`` 天然补上。
        "packing": {},
    }


def record_packing(work_dir, record=None, *, merge=True):
    """落 ``run_state.packing``（留痕第①处）。兜底必须可观测：非 model 一律 WARNING。

    ``record`` 来自 ``end.packing_gate.packing_record``：``{source, repairs_used, reason}``。
    ``source`` 只认 ``model`` / ``dp_fallback``（``docs/p2-packing-migration.md`` §7.2）；
    其余取值（含空表 = 该路线 ``decider=dp`` 的老算法）不落盘、不告警。
    """
    data = record if isinstance(record, dict) else {}
    source = str(data.get("source") or "").strip()
    if source not in ("model", "dp_fallback"):
        return None
    entry = {
        "source": source,
        "repairs_used": int(data.get("repairs_used") or 0),
        "reason": str(data.get("reason") or ""),
    }
    for key in ("pack_id", "units"):
        if data.get(key) not in (None, ""):
            entry[key] = data[key]
    if source == "dp_fallback":
        log.warning(
            "单元划分走了 DP 应急兜底（source=dp_fallback，返修已用 %s 轮）：%s",
            entry["repairs_used"],
            entry["reason"] or "（未记录原因）",
        )
    folder = Path(work_dir)
    with project_lock(_project_id_of_path(folder) or ""):
        state = load_run_state(folder)
        previous = state.get("packing") if isinstance(state.get("packing"), dict) else {}
        state["packing"] = dict(previous, **entry) if merge else entry
        save_run_state(folder, state)
    return state["packing"]


# ---------------------------------------------------------------- P2 · A2：出片前的单元裁决
def packing_shot_rows(spec, locks=None):
    """出片侧的镜头表行（镜号 / 秒数 / 场景 / 对白 / ``action_continuous``）。

    行源与提交侧同源：``end.seam_ledger._board_rows``（画布 shot 优先，缺时长才回稿纸）。
    ``action_continuous`` / ``oner`` / ``scene_relation`` 从段缝台账条目按镜号补回来——
    那是拆镜时程序打的标（``Agents/workers/storyboard_skeleton.py``），G3 靠它判首帧接续。
    """
    from end import packing_gate as gate

    spec = spec if isinstance(spec, dict) else {}
    try:
        from end.seam_ledger import _board_rows

        raw = [row for row in (_board_rows(spec) or []) if isinstance(row, dict)]
    except Exception:                                   # noqa: BLE001（读不到稿纸就用画布）
        raw = [row for row in (spec.get("shots") or []) if isinstance(row, dict)]
    ledger = spec.get("seam_ledger") if isinstance(spec.get("seam_ledger"), dict) else {}
    entries = ledger.get("entries") if isinstance(ledger.get("entries"), list) else []
    by_id = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("shot_id"):
            by_id.setdefault(str(entry["shot_id"]).strip(), entry)
    rows = []
    for shot in raw:
        ident = str(shot.get("id") or "").strip()
        if not ident or "单元" in ident:                # 封装单元不是镜头
            continue
        item = dict(shot)
        entry = by_id.get(ident) or {}
        for key in ("action_continuous", "plot_continuous", "oner",
                    "scene_relation", "scene_id", "scene_heading"):
            if item.get(key) in (None, "") and entry.get(key) not in (None, ""):
                item[key] = entry.get(key)
        rows.append(item)
    return gate.normalize_rows(rows)


def packing_cut_plan_from_spec(spec, rows):
    """模型裁决在盘上的三个出处 → ``(cuts, seams, origin, failures)``。

    ``spec.cut_plan``（worker 侧落账的裁定，首选）→ 封装正文里还留着的切点行 → 都不就没有：
    本函数**不拿 DP 结果冒充模型交的东西**，交不出切点就是没裁决（``origin`` 空，现行为）。
    """
    from end import packing_gate as gate

    count = len(rows or [])
    if count <= 0:
        return [], [], "", []
    spec = spec if isinstance(spec, dict) else {}
    carried = spec.get("cut_plan")
    if isinstance(carried, dict):
        cuts = []
        for pair in carried.get("cuts") or []:
            if isinstance(pair, (list, tuple)) and len(pair) in (1, 2):
                try:
                    start = int(pair[0])
                    end = int(pair[1]) if len(pair) == 2 else start
                except (TypeError, ValueError):
                    continue
                cuts.append([start, end])
        if cuts:
            seams = gate.normalize_seams(carried.get("seams") or [], len(cuts))
            return cuts, seams, "spec", []
        carried = str(carried.get("text") or "")
    elif isinstance(carried, str):
        pass
    else:
        carried = ""
    for text in (carried, str(spec.get("feed") or "")):
        if not text or not gate.has_cut_plan_lines(text):
            continue
        try:
            cuts, seams = gate.parse_cut_plan(text, count)
        except gate.PackingGateError as error:          # 结构错 = EXT-PACK-05，进 L2 返修
            return [], [], "feed", list(error.failures)
        return [list(pair) for pair in cuts], list(seams), "feed", []
    return [], [], "", []


def packing_handoff(decision, origin=""):
    """返修/升级的交接结构（``Agents/worker.py`` 侧要接的就是这一份，见回报）。"""
    failures = [item for item in (decision or {}).get("failures") or []]
    owners = []
    for failure in failures:
        owner = getattr(failure, "owner", "") or ""
        if owner and owner not in owners:
            owners.append(owner)
    outcome = str((decision or {}).get("outcome") or "")
    return {
        "kind": "packing_escalate" if outcome == "escalate" else "packing_repair",
        "outcome": outcome,
        "origin": str(origin or (decision or {}).get("origin") or ""),
        "stage": "feed",
        "owner": owners[0] if owners else "feed",
        "escalate_to": str((decision or {}).get("escalate_to") or ""),
        "codes": sorted({getattr(f, "code", "") for f in failures if getattr(f, "code", "")}),
        "failures": [_failure_entry(f) for f in failures],
        "brief": str((decision or {}).get("brief") or ""),
        "reason": str((decision or {}).get("reason") or ""),
        "repairs_used": int((decision or {}).get("repairs_used") or 0),
        "budget": int((decision or {}).get("budget") or 0),
        "pack_id": str((decision or {}).get("pack_id") or ""),
        "cuts": [list(pair) for pair in (decision or {}).get("cuts") or []],
        "seams": list((decision or {}).get("seams") or []),
        "groups": [list(group) for group in (decision or {}).get("groups") or []],
        "packing": dict((decision or {}).get("record") or {}),
        # 升级那一份要能被**分镜侧**直接读懂：这一镜现在多长、本路线单段上限多少、该切几段。
        # 数字来自裁决已经拿到的路线窗（``facts`` / ``units``），不在这里再问一次包表。
        "unit_max": _plain_seconds((decision or {}).get("facts")),
        "units": _handoff_units(decision),
        # 只要失败里有 owner=storyboard 的条目就摊开：P4 还在返修预算内时这份明细也要
        # 能被人读到（返修简报与出片侧的退回判定共用同一批数字）。
        "escalate_items": escalate_items(decision),
    }


def _plain_seconds(window):
    """路线窗里的 ``unit_max``（洗成能进 JSON 的数；读不到就 0，不拿常数冒充）。"""
    data = window if isinstance(window, dict) else {}
    for key in ("unit_max", "unit_limit", "clip_limit"):
        value = data.get(key)
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return int(number) if number == int(number) else round(number, 3)
    return 0


def _handoff_units(decision):
    """``unit_windows`` → run_state 里那一小份单元表（镜号区间 + 程序累加的秒数）。"""
    rows = []
    for unit in (decision or {}).get("units") or []:
        if not isinstance(unit, dict):
            continue
        seconds = unit.get("seconds")
        try:
            span = round(float(seconds), 3)
        except (TypeError, ValueError):
            span = 0
        rows.append({
            "index": unit.get("index"),
            "id": str(unit.get("id") or ""),
            "shot_from": unit.get("shot_from"),
            "shot_to": unit.get("shot_to"),
            "shots": [str(item) for item in (unit.get("shots") or [])],
            "seconds": span,
            "seam": str(unit.get("seam") or ""),
            "d_lock": str(unit.get("d_lock") or ""),
        })
    return rows


_ESCALATE_SHOTS = re.compile(r"镜头\s*(\d+)\s*[-–~]\s*(\d+)")
_ESCALATE_LABEL = re.compile(r"镜头\s*([^\s，。：:（）]+)")
_ESCALATE_SECONDS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:s|秒)")


def escalate_items(decision):
    """升级交接里的**分镜侧可执行明细**：哪一镜 / 当前跨度 / 单段上限 / 建议切成几段。

    只有 ``owner=storyboard`` 那几条失败进得来（封装层自己改切点的问题不是分镜的事）。
    秒数优先读裁决手上的路线窗与单元表，读不到才从失败原文里抓数字——**抓不到就留 0**，
    宁可文案少一个数，也不拿默认包的 30 秒冒充本路线上限（§3-S1 那条硬账）。
    """
    data = decision if isinstance(decision, dict) else {}
    window = _plain_seconds(data.get("facts")) or _plain_seconds(data)
    units = _handoff_units(data)
    rows = [row for row in (data.get("rows") or []) if isinstance(row, dict)]
    by_shot = {}
    for row in rows:
        ident = str(row.get("id") or "")
        try:
            by_shot[ident] = float(row.get("duration") or 0)
        except (TypeError, ValueError):
            by_shot[ident] = 0.0
    items = []
    for failure in data.get("failures") or []:
        owner = getattr(failure, "owner", "") or (
            failure.get("owner") if isinstance(failure, dict) else "")
        if owner != "storyboard":
            continue
        entry = _failure_entry(failure)
        scope = str(entry.get("scope") or "")
        message = str(entry.get("message") or "")
        match = _ESCALATE_SHOTS.search(scope) or _ESCALATE_SHOTS.search(message)
        ids = []
        span = 0.0
        if match:
            first, last = int(match.group(1)), int(match.group(2))
            for row in units:
                if row.get("shot_from") == first and row.get("shot_to") == last:
                    ids = list(row.get("shots") or [])
                    span = float(row.get("seconds") or 0)
                    break
            if not ids and rows:
                # 单元表没落进来（L3 兜底也造不出划分那条路）→ 按镜号从镜头表认 id。
                ids = [str(rows[index - 1].get("id") or "")
                       for index in range(first, last + 1) if 1 <= index <= len(rows)]
                ids = [item for item in ids if item]
                span = sum(by_shot.get(ident, 0.0) for ident in ids)
        if not ids:
            named = _ESCALATE_LABEL.search(message) or _ESCALATE_LABEL.search(scope)
            if named:
                ids = [named.group(1)]
        if not span:
            numbers = _ESCALATE_SECONDS.search(message)
            span = float(numbers.group(1)) if numbers else 0.0
        parts = 0
        ceiling = float(window or 0)
        if ceiling > 0 and span > ceiling:
            parts = max(2, int(math.ceil(span / ceiling)))
        items.append({
            "code": str(entry.get("code") or ""),
            "scope": scope,
            "shots": ids,
            "shot_ids": ids,
            "span_seconds": round(span, 3),
            "unit_max": window,
            "suggest_parts": parts,
            "fix_hint": str(entry.get("fix_hint") or ""),
            "message": message,
            "line": str(entry.get("line") or ""),
        })
    return items


def _failure_entry(failure):
    """``Failure`` → 能进 ``run_state.json`` 的条目（owner/code 路由，fix_hint 返修输入）。"""
    if not isinstance(failure, dict) and hasattr(failure, "line"):
        return {
            "owner": failure.owner,
            "code": failure.code,
            "message": failure.message,
            "scope": failure.scope,
            "fix_hint": failure.fix_hint,
            "line": failure.line(),
        }
    return {"line": str(failure or "")}


def record_packing_repair(work_dir, handoff=None):
    """留痕第②处：``run_state.packing_repair`` —— 返修/升级的输入原文都在里面。

    这一份只是**留痕**（裁决输入长什么样、烧了几轮返修）。真路由在同一个文件的
    ``record_packing_escalate``：``repair`` 交回封装层返修（预算走 ``Agents/worker.py`` 的
    ``decide``），``escalate`` 退回 P3 分镜并停在这里等人改结构。
    """
    data = handoff if isinstance(handoff, dict) else {}
    if not data.get("outcome"):
        return None
    folder = Path(work_dir)
    with project_lock(_project_id_of_path(folder) or ""):
        state = load_run_state(folder)
        state["packing_repair"] = data
        save_run_state(folder, state)
    return state.get("packing_repair")


def pending_packing_repair(work_dir):
    """读出待返修/待升级的交接结构（没有就返回 ``{}``）。"""
    state = load_run_state(Path(work_dir))
    data = state.get("packing_repair")
    return dict(data) if isinstance(data, dict) else {}


# ---------------------------------------------------------------- P2 · A4：升级 = 退回 P3 的路由
#
# 留痕（``packing_repair``）与路由（``packing_escalate``）是两件事：前者是"这一轮裁决输入是
# 什么"，后者是"项目接下来该在哪个阶段被人改"。``Agents/worker.py`` 侧的 ``decide`` 只负责
# **停下来**（``fail/packing_escalate``，不再 ping-pong 烧 attempt），真正把项目交回分镜的是这里。
PACKING_ESCALATE_KEY = "packing_escalate"
# 升级目标 → ``(阶段, 阶段号, 人话名)``。``none`` 折回 storyboard：escalate 的语义就是
# "这一刀在封装层无处可下"，除了分镜没有第二个能拆镜的地方。
PACKING_ESCALATE_TARGETS = {
    "storyboard": ("storyboard", "P3", "分镜"),
    "feed": ("feed", "P4", "封装稿"),
}


def _escalate_target(handoff):
    """``escalate_to`` → ``(stage, phase, label)``（认不出就按 P3 分镜，不猜别的段）。"""
    key = str((handoff or {}).get("escalate_to") or (handoff or {}).get("owner") or "").strip().lower()
    return PACKING_ESCALATE_TARGETS.get(key) or PACKING_ESCALATE_TARGETS["storyboard"]


def _escalate_fingerprint(handoff):
    """同一批失败的稳定指纹：重复上报只用来判幂等，不用来数次数。

    只取**语义字段**（code / scope / message / fix_hint），排序后哈希：单元序号在不同轮次里
    本来就该一致，而 ``repairs_used`` 这类计数进指纹会让同一批失败每轮都"像新的"。
    """
    parts = []
    for item in (handoff or {}).get("failures") or []:
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        parts.append("|".join([
            str(item.get("owner") or ""),
            str(item.get("code") or ""),
            str(item.get("scope") or ""),
            str(item.get("message") or ""),
            str(item.get("fix_hint") or ""),
        ]))
    parts.sort()
    seed = "%s\u0000%s\u0000%s" % (
        str((handoff or {}).get("pack_id") or ""),
        str(_plain_seconds(handoff) or ""),
        "\u0001".join(parts),
    )
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _fmt_seconds(value):
    """秒数写成"人话"：整数不带小数点，读不到就返回空串（文案里宁可不写这个数）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    if number <= 0:
        return ""
    return "%d" % number if number == int(number) else ("%.1f" % number)


def escalate_pause_text(handoff):
    """升级的**人话停点**：哪一镜、当前跨度、本路线单段上限、建议切成几段。

    数字全部来自 ``packing_handoff`` 那份结构化明细（``escalate_items``）。任何一格读不到就
    少写那一格，不拿写死的秒数补位——文案宁可短，也不能给分镜一个别的路线的上限。
    """
    data = handoff if isinstance(handoff, dict) else {}
    stage, phase, label = _escalate_target(data)
    items = [item for item in (data.get("escalate_items") or []) if isinstance(item, dict)]
    lines = ["单元划分退回 %s %s：这一刀在封装层无处可下，要改的是%s的镜头表"
             % (phase, label, label)]
    for item in items[:6]:
        names = "、".join(str(name) for name in (item.get("shots") or []) if name)
        if not names:
            names = str(item.get("scope") or "").strip() or "点名的那一镜"
        span = _fmt_seconds(item.get("span_seconds"))
        cap = _fmt_seconds(item.get("unit_max"))
        parts = int(item.get("suggest_parts") or 0)
        detail = "镜头 %s" % names
        if span and cap:
            detail += "：%ss 装不进单段上限 %ss" % (span, cap)
        elif span:
            detail += "：%ss" % span
        if parts:
            detail += " → 拆成 %d 段" % parts
            if cap:
                detail += "（每段 ≤ %ss）" % cap
        lines.append("· " + detail)
        hint = str(item.get("fix_hint") or "").strip()
        if hint:
            lines.append("  修订：%s" % hint)
    if len(items) > 6:
        lines.append("· 另有 %d 条同类明细，见 run_state.%s.failures" % (len(items) - 6, PACKING_ESCALATE_KEY))
    if not items:
        reason = str(data.get("reason") or data.get("brief") or "").strip()
        lines.append("· " + (reason or "单元划分不合法，而封装层没有拆镜的权"))
    lines.append("%s改完镜头表后从 %s 重跑；封装稿没有被代改，这一轮也不会自动重跑。" % (label, phase))
    return "\n".join(lines)


def packing_escalate_route(handoff=None):
    """``packing_handoff`` 那一份升级交接 → 可执行的**退回路由**（纯构造，不读盘不写盘）。

    ``auto_rerun=False`` + ``budget=0``：升级的预算语义是"上游改结构"，不是"下游重试"，
    所以这里绝不给任何重试次数——多一次出片就是多一次付费。
    """
    data = handoff if isinstance(handoff, dict) else {}
    stage, phase, label = _escalate_target(data)
    items = [item for item in (data.get("escalate_items") or []) if isinstance(item, dict)]
    failures = [item for item in (data.get("failures") or []) if isinstance(item, dict)]
    hints = []
    for item in items or failures:
        hint = str(item.get("fix_hint") or "").strip()
        if hint and hint not in hints:
            hints.append(hint)
    return {
        "kind": "packing_escalate",
        "fingerprint": _escalate_fingerprint(data),
        "pending": True,
        "owner": str(data.get("owner") or stage),
        "return_to": {"kind": "stage", "stage": stage, "phase": phase, "label": label},
        "failures": failures,
        "items": items,
        "fix_hint": "；".join(hints),
        "brief": str(data.get("brief") or ""),
        "reason": escalate_pause_text(data),
        "pack_id": str(data.get("pack_id") or ""),
        "unit_max": _plain_seconds(data),
        "codes": list(data.get("codes") or []),
        "repairs_used": int(data.get("repairs_used") or 0),
        "budget": 0,
        "auto_rerun": False,
    }


def packing_needs_storyboard(packing=None):
    """这一轮的账是不是**封装层自己改不动**的那些（要退回上游，而不是原地再试一轮）。

    ``outcome=="escalate"`` 当然是。``repair`` 里那条也算：出片侧**没有 L2 返修环**，
    ``adjudicate_packing`` 在这儿是最后一道门，"再返修一轮"在这个位置永远不会有人执行；
    只要失败里有 ``owner=storyboard`` 的明细（单镜超上限），继续发就是拿真金白银换一个
    装不下的跨度。P4 那一侧不受影响：它的账本与环都在 ``Agents/worker.py`` 里。
    """
    data = packing if isinstance(packing, dict) else {}
    if str(data.get("outcome") or "") == "escalate":
        return True
    handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
    return str(data.get("outcome") or "") == "repair" and bool(handoff.get("escalate_items"))


def record_packing_escalate(work_dir, handoff=None, pause=True):
    """把升级落成 run_state 里**唯一一条**待退回记录（幂等，同一批失败第二次调用不改盘）。

    同指纹已挂着 → 直接返回那一条并标 ``duplicate``（不新增 pending、不重复踢回 P3、
    也不再改一次暂停字段）；换了另一批失败（改完分镜又超上限）→ 顶掉旧的那条，仍然只有一条。
    """
    data = handoff if isinstance(handoff, dict) else {}
    if not packing_needs_storyboard({"outcome": str(data.get("outcome") or ""), "handoff": data}):
        return {}
    route = packing_escalate_route(data)
    folder = Path(work_dir)
    with project_lock(_project_id_of_path(folder) or ""):
        state = load_run_state(folder)
        current = state.get(PACKING_ESCALATE_KEY)
        if isinstance(current, dict) and current.get("fingerprint") == route["fingerprint"]:
            return dict(current, duplicate=True)
        state[PACKING_ESCALATE_KEY] = route
        if pause:
            # 停点是**人话 + 可操作**：这一串原样进 project.progress.pause_reason 与出片日志。
            state["paused"] = True
            state["pause_reason"] = route["reason"]
            state["paused_by"] = "packing_escalate"
            state["phase"] = "paused"
        save_run_state(folder, state)
    return route


def pending_packing_escalate(work_dir):
    """待退回 P3 的那一条（没有 → ``{}``）。P3 那一环的输入就在 ``items`` / ``failures`` 里。"""
    state = load_run_state(Path(work_dir))
    data = state.get(PACKING_ESCALATE_KEY)
    return dict(data) if isinstance(data, dict) else {}


def clear_packing_escalate(work_dir, reason=""):
    """分镜改完/人工接手后销账。没有待退记录时不写盘（幂等）。"""
    folder = Path(work_dir)
    with project_lock(_project_id_of_path(folder) or ""):
        state = load_run_state(folder)
        if not isinstance(state.get(PACKING_ESCALATE_KEY), dict):
            return {}
        state.pop(PACKING_ESCALATE_KEY, None)
        if str(state.get("paused_by") or "") == "packing_escalate":
            state["paused"] = False
            state["pause_reason"] = ""
            state["paused_by"] = ""
        if reason:
            state["packing_escalate_cleared"] = str(reason)
        save_run_state(folder, state)
        return {}


def packing_escalate_block(packing=None, work_dir=None):
    """``adjudicate_packing`` 的升级出口 → ``GenerationBlocked``（``end/server.py`` 已认这个）。

    ``_hold_technical`` 按 ``decision.owner`` 把 ``pipeline.current`` 写成 ``storyboard``、
    ``action="wait"``：项目真的回到 P3 那一环等改，不重跑、不改稿、也不再往下烧一次出片。
    """
    from end.script_review import GenerationBlocked

    data = packing if isinstance(packing, dict) else {}
    handoff = data.get("handoff") if isinstance(data.get("handoff"), dict) else {}
    route = data.get("escalation") if isinstance(data.get("escalation"), dict) else {}
    if not route:
        route = record_packing_escalate(work_dir, handoff) if work_dir else packing_escalate_route(handoff)
    reason = str((route or {}).get("reason") or escalate_pause_text(handoff) or "单元划分要退回分镜")
    stage = str(((route or {}).get("return_to") or {}).get("stage") or "storyboard")
    decision = {
        "ok": False,
        "status": "paused",
        "owner": stage,
        "reason": reason,
        "technical": True,
        "packing_escalate": route or {},
        "failures": (route or {}).get("failures") or handoff.get("failures") or [],
    }
    return GenerationBlocked(reason, decision)



def adjudicate_packing(spec, work_dir=None, locks=None, mode=None, repairs_used=0,
                       rows=None, persist=True, strict=False):
    """出片前的四道门裁决 + 四级出口分流（P2 · A2）。

    返回 ``decide_packing`` 的结果并补 ``handoff`` / ``origin`` / ``rows`` 三键：

    * ``model`` → 采纳：落 ``run_state.packing``（``source="model"``），继续出片；
    * ``repair`` → 交回返修：只落 ``run_state.packing_repair``（``failures`` 带 owner/fix_hint），
      本模块**不静默改稿、也不路由**（路由在 ``Agents/worker.py``，见回报的交接结构）；
    * ``dp_fallback`` → 用 ``dp_fallback_groups`` 的结果留痕出片 + WARNING（三处留痕之一）；
    * ``escalate`` → 不静默拆镜：落 ``packing_repair``（``owner=storyboard``）**并且真的挂上
      退回路由** ``run_state.packing_escalate``（退回目标 + 失败明细 + 人话停点，见
      ``record_packing_escalate``）。本函数自己不抛：默认 ``strict=False``，停不停由调用方决定
      ——``run_local_pipeline`` 用 ``packing_needs_storyboard`` + ``packing_escalate_block``
      停在提交之前（``end/server.py`` 的 ``_hold_technical`` 把 ``pipeline.current`` 写成
      ``storyboard``），``strict=True`` 才抛 ``PackingBlocked``；
    * ``route_dp``（该路线 ``packing.decider="dp"``，即即将下线的 minih3-15）→ 现行为不变；
    * ``""``（这份稿子没交切点，也没从单元秒数还原出划分）→ 不裁决、不留痕，现行为不变。
    """
    from end import packing_gate as gate

    spec = spec if isinstance(spec, dict) else {}
    route_locks = locks if isinstance(locks, dict) else {}
    if not route_locks and isinstance(spec.get("locks"), dict):
        route_locks = spec["locks"]
    model = route_locks.get("model")
    total_seconds = route_locks.get("duration_seconds")
    rows = list(rows) if rows is not None else packing_shot_rows(spec, route_locks)
    result = {"outcome": "", "origin": "", "cuts": [], "seams": [], "groups": [], "units": [],
              "failures": [], "record": None, "handoff": None, "rows": rows, "brief": "",
              "reason": "", "pack_id": "", "budget": 0, "repairs_used": int(repairs_used or 0)}
    if not rows:
        return result
    if gate.decider(model=model, locks=route_locks) != "model":
        result["outcome"] = "route_dp"
        result["reason"] = "本路线 packing.decider 不是 model：老算法原样跑"
        return result
    cuts, seams, origin, parse_failures = packing_cut_plan_from_spec(spec, rows)
    result["origin"] = origin
    if parse_failures:
        result.update({"outcome": "repair", "failures": parse_failures,
                       "brief": gate.compose_repair_brief(parse_failures),
                       "reason": parse_failures[0].line()})
    elif not cuts:
        return result
    else:
        decided = gate.decide_packing(
            rows,
            cuts=cuts,
            seams=seams,
            model=model,
            locks=route_locks,
            mode=mode or _packing_mode_for(route_locks, spec),
            repairs_used=repairs_used,
            total_seconds=total_seconds,
            gates=("G1", "G2", "G4") if origin == "units" else None,
        )
        result.update({key: value for key, value in decided.items() if key != "rows"})
        result["rows"] = rows
    outcome = str(result.get("outcome") or "")
    if outcome in ("model", "dp_fallback") and result.get("record"):
        if persist and work_dir:
            record_packing(work_dir, result["record"])
    if outcome in ("repair", "escalate"):
        handoff = packing_handoff(result, origin)
        result["handoff"] = handoff
        log.warning(
            "单元划分没过四道门（outcome=%s，owner=%s，返修已用 %s/%s 轮）：%s",
            outcome, handoff["owner"], handoff["repairs_used"], handoff["budget"],
            handoff["reason"] or "（无失败条目）",
        )
        if persist and work_dir:
            record_packing_repair(work_dir, handoff)
            if outcome == "escalate":
                # 留痕之外再落一条**路由**：run_state.packing_escalate = 退回目标 + 失败明细。
                # 幂等在这里：同一批失败重复裁决只会被读回来，不会重复挂 pending。
                result["escalation"] = record_packing_escalate(work_dir, handoff)
                log.warning("已退回 %s：%s",
                            ((result["escalation"] or {}).get("return_to") or {}).get("label") or "分镜",
                            ((result["escalation"] or {}).get("reason") or "").replace("\n", " ⏎ "))
        elif outcome == "escalate":
            result["escalation"] = packing_escalate_route(handoff)
        if strict and outcome == "escalate":
            raise PackingBlocked(handoff)
    return result


class PackingBlocked(RuntimeError):
    """``strict=True`` 且裁决要求退回 P3 分镜时抛出（默认不抛：路由在 worker 侧接）。"""

    def __init__(self, handoff):
        RuntimeError.__init__(self, "%s：%s" % (
            (handoff or {}).get("kind", "packing"), (handoff or {}).get("reason") or "单元划分不合法"))
        self.handoff = handoff if isinstance(handoff, dict) else {}
        self.failures = self.handoff.get("failures") or []
        self.escalate_to = self.handoff.get("escalate_to") or "storyboard"


def _packing_mode_for(locks, spec=None):
    for source in (locks, spec):
        for key in ("packing_mode", "mode", "gate_mode"):
            value = str(((source or {}).get(key)) or "").strip().lower()
            if value in ("fast", "refine"):
                return value
    return "refine"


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


def expired_task_reason(state):
    """重启续跑前的最后一道闸：任务号还在、但厂商 24h 查询期已过 → 不许自动续。

    为什么必须有这一格（这是**钱**的问题，不是整洁问题）：
    `task_expires_at` 过去只用来在停牌文案里显示"还剩几小时"，没有任何地方据此做决策。
    于是进程死掉超过 24 小时再启动时，链路是——
        resume_rendering_projects → should_resume_project=True → 起线程
        → poll 厂商：任务查不到 → on_remote_failure **清掉任务号并重算这一发**
        → **再计一次费**。
    看门狗刻意不清任务号（已付费的任务号既是证据也是续跑本钱），
    但"不清"必须配"过期就别自动去碰它"，否则省下来的钱会在重启那天被花第二次。

    返回人话理由；不需要拦时返回空串。没写过 `task_expires_at` 的老项目一律放行
    （行为与改前相同——不能因为新字段缺失就把人卡死）。
    """
    steps = (state or {}).get("steps") or {}
    now_ts = time.time()
    for step_id, row in sorted(steps.items()):
        if not isinstance(row, dict):
            continue
        if not row.get("remote_task_id"):
            continue
        expires = row.get("task_expires_at")
        try:
            value = float(expires)
        except (TypeError, ValueError):
            continue                      # 没这个键 / 不是数 = 老项目，放行
        if value and value <= now_ts:
            return ("任务 %s 已超过厂商 24 小时查询期（%s）。"
                    "自动续跑会走到「查不到 → 清任务号 → 重发」，那一发要再计一次费。"
                    "请人工确认后再继续：确认这一发不要了，就重跑这一步；"
                    "还想要它，就得在厂商侧凭任务号取件（本仓库不替你决定丢件）。"
                    % (step_id, row.get("remote_task_id")))
    return ""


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


# ------------------------------------------------------------------ 渲染看门狗
#
# 为什么要有这一块（两条都是事实，不是猜的）：
#   * **实测**（真发过，有 request_id）：happywan-prime @480P 一发 5 秒成片 = 92 秒完成，
#     45 秒成片 = 260 秒完成。等待秒数对单段秒数**不成正比**（18.4×/秒 vs 5.8×/秒），
#     所以"这条路线最多等多久"推不出来，只能按路线登记 —— 见 config/route_packs.json 的
#     ``runtime.render_max_wait_s`` 与其 _comment 的推导（260×3.5 ≈ 900）。
#   * **官方**：并发 5、排队上限 500、查询接口 RPS 20，另有动态限流灰度；任务号 24 小时后过期。
#
# 原状：三处 ``while True:`` 没有任何总时限。一条任务只要停在 ``PENDING``（排队 500 里），
# 这一镜就永远转圈：页面只有"进行中"，看不见"在排队"，也没有任何一处读得到"已经卡了多久"；
# 24 小时过去任务号过期，连"接着查这一发"的可能性都没了。
#
# 看门狗做三件事：
#   ① 总时限从**路线包**读，不写死；包读不到 → 显式 fallback + 一次性 WARNING
#      （仓库纪律：默认值不许冒充路线事实，所以来源一起落进 run_state 的
#      ``wait_limit_source``，排障时能看出这个数是包里来的还是兜底来的）；
#   ② 到点**停牌**，不是失败：``remote_task_id`` / ``poll_url`` / 已等秒数 / 最后状态
#      一律留在 run_state，恢复就是接着查同一发（``submit_once`` 见到任务号就原样返回，
#      所以**不会重发**，不会二次计费）；
#   ③ 排队（PENDING）/ 在跑但慢（RUNNING）/ 厂商没回状态 三种情况给三种不同的话——
#      这三件事用户该做的动作完全不同。子码见 extensibility.SUBCODES 的 EXT-WAIT-*。
RENDER_WAIT_FALLBACK_S = 1800          # 与 base 包同值同出处：end/gate_policy.py:58 PROJECT_WALL_S
RENDER_WAIT_KEY = "render_max_wait_s"
QUERY_RPS_KEY = "query_rps"
RENDER_WAIT_FROM_PACK = "pack"         # 数字来自路线包（含 base 继承档）
RENDER_WAIT_FROM_FALLBACK = "fallback"  # 包表读不到：显式降级，必须 WARNING 一次
# 查询频率只取厂商声明值的一半：同一网关上还走着生图/读图/文本与人工排错的查询，
# 留一半比贴着上限跑便宜得多（限流退避的代价就是本来不需要付的那段等待）。
POLL_RPS_HEADROOM = 2
# 心跳：只在**真正在等**的时候刷，60 秒一条。状态没变也要让人看见"第几次查询 / 已等多久"，
# 否则页面在 PENDING 期间一个字都不动，看起来像死了。
WATCH_HEARTBEAT_S = 60
# 查了这么多次还没有结果 = 直接停牌。这一条与秒数无关，是给"时钟被冻住的进程"（测试、
# 挂起的机器、被 patch 掉的 monotonic）兜底用的：看门狗不能自己也变成无限循环。
WATCH_MAX_POLLS = 2000
QUEUE_WAIT_STATUSES = frozenset((
    "pending", "queued", "queuing", "waiting", "scheduled", "created", "enqueued", "prepared",
))
RUNNING_WAIT_STATUSES = frozenset((
    "running", "executing", "processing", "in_progress", "allocated", "submitted", "generating",
))
WATCH_STATES = ("queue", "running", "blind")
# 三种停牌形状 + 一种限流注脚，登记在 extensibility.SUBCODES（同一形状，不自造第三种）。
WATCH_SUBCODES = {
    "queue": "EXT-WAIT-01",
    "running": "EXT-WAIT-02",
    "blind": "EXT-WAIT-03",
    "throttle": "EXT-WAIT-04",
}
_LOCAL_WAIT_SUBCODE = "EXT-WAIT-05"
# 看门狗账本的全部键名。换了任务号（重新提交 / 重置单步 / 作废重出）就必须整本清零，
# 否则上一发的秒数会把这一发的预算提前烧光 —— 那正是"用旧事实判新任务"的错误。
WAIT_LEDGER_KEYS = (
    "waited_seconds", "poll_count", "throttle_count", "wait_windows", "wait_timed_out",
    "vendor_status", "wait_state", "waiting_since", "wait_subcode", "resume_action",
    "wait_limit_s", "wait_limit_source", "wait_limit_pack", "task_expires_at",
)


def clear_wait_ledger(step):
    """就地清掉看门狗账本（**删除键**而不是写 0：老 run_state 里没有这些键，删除才等于"没发生过"）。"""
    for key in WAIT_LEDGER_KEYS:
        step.pop(key, None)
    return step


# 限流码族：与 AI/qwen_api/client.py 的 _ERROR_CODE_FAMILIES 同一批写法。**这里不 import AI/**
# （front/end/AI 三面互不 import，README:5、docs/architecture-deps.md），所以按鸭子类型读
# ``error.category``——上一轮已经把 Throttling/429 族分类成 retryable，我们只复用那个结论。
_THROTTLE_NEEDLES = (
    "throttl", "too many requests", "rate limit", "ratelimit", "限流",
    "limit_requests", "insufficient_quota", "requests throttling",
)
# 跨进程那一跳（Agents/server.py:62 → end/ai_client.py:_post）只带 HTTP 状态、不带 category，
# 所以文案里的"返回 429"这类**固定句式**也要认。写死句式而不是匹配裸 429：
# 任务号 / URL 里出现 429 不该被当成限流。
_THROTTLE_PHRASES = (
    "千问返回 429", "接口返回 429", "下载失败 429", "minimax 返回 429", "返回状态 429",
)


def _positive_seconds(value):
    """正数秒 → float；别的（含 bool、字符串、None、0、负数）一律 None。**不猜**。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value <= 0:
        return None
    return float(value)


def _runtime_block(locks=None, pack_id=None):
    """这条路线的 ``runtime`` 块 → ``(dict, pack_id, 错误)``。

    只走公开面：根级 ``locks.py`` 的 ``route_pack_id`` / ``route_pack``（它自己读 pack_resolver），
    与 end/render/prompts.py 的 tail_source / continuity_caps 是同一读法。**不 import pack_resolver**：
    包表能不能读、读不到怎么留痕，纪律已经在 locks.py 里落过一次，别再开第二条路。
    """
    try:
        import locks as route_locks                                  # noqa: PLC0415（根级零依赖模块）
    except Exception as error:                                        # noqa: BLE001（读包不能炸出片）
        return {}, "", "import locks 失败：%s" % (error,)
    try:
        pid = str(pack_id or "").strip()
        if not pid:
            pid = str(route_locks.route_pack_id(locks=locks) or "")
        pack = route_locks.route_pack(pid) if pid else route_locks.route_pack()
    except Exception as error:                                        # noqa: BLE001
        return {}, "", "路线包解析失败：%s" % (error,)
    if pack is None:
        return {}, str(pack_id or ""), "包表里没有这条路线（或包表没加载起来）"
    runtime = getattr(pack, "runtime", None)
    if not isinstance(runtime, dict):
        return {}, str(getattr(pack, "id", pid) or ""), "这条包没有 runtime 块（解析器版本过旧？）"
    return dict(runtime), str(getattr(pack, "id", pid) or ""), ""


_WATCH_WARNED = {}
_WATCH_WARN_LOCK = threading.Lock()


def _warn_watch_once(key, reason, extra=""):
    """包读不到 = 必须留痕的显式降级，一次就够（先例：locks._warn_pack_table_once）。

    ``key`` 分开两类（"wait" / "rps"），因为它们可能一个读到一个没读到；同一类反复刷同一条
    没有意义，所以每个进程只报一次。tests 用 reset_watch_warning() 复位。
    """
    with _WATCH_WARN_LOCK:
        if _WATCH_WARNED.get(key):
            return False
        _WATCH_WARNED[key] = True
    log.warning(
        "渲染看门狗读不到路线事实（%s）%s：退回显式兜底 render_max_wait_s=%s 秒。"
        "这是**降级**不是路线事实——来源已写进 run_state 的 wait_limit_source=%r，"
        "装 config/route_packs.json 的机器请查文件是否缺失或损坏。",
        reason, extra, RENDER_WAIT_FALLBACK_S, RENDER_WAIT_FROM_FALLBACK,
    )
    return True


def reset_watch_warning():
    """复位一次性 WARNING（只给测试用：一条纪律要能被证明"恰好一次"）。"""
    with _WATCH_WARN_LOCK:
        _WATCH_WARNED.clear()


def watch_warning_armed():
    """一次性 WARNING 是否已经报过（测试断言"恰好一次"用这个，不去抓 logging）。"""
    with _WATCH_WARN_LOCK:
        return dict(_WATCH_WARNED)


def route_render_wait(locks=None, pack_id=None):
    """这条路线的总时限 → ``(秒, 来源, pack_id)``。来源只有两个：pack / fallback。

    ``fallback`` 一定伴随一次 WARNING 与 run_state 里的 ``wait_limit_source="fallback"``：
    数字照样有（不能没有时限就出片），但它**不许冒充路线事实**。
    """
    runtime, pid, error = _runtime_block(locks=locks, pack_id=pack_id)
    seconds = _positive_seconds(runtime.get(RENDER_WAIT_KEY))
    if seconds is None:
        _warn_watch_once(
            "wait",
            error or ("包 %s 没登记 runtime.%s" % (pid or "默认包", RENDER_WAIT_KEY)),
        )
        return float(RENDER_WAIT_FALLBACK_S), RENDER_WAIT_FROM_FALLBACK, pid
    return seconds, RENDER_WAIT_FROM_PACK, pid


def route_query_rps(locks=None, pack_id=None):
    """厂商声明的查询接口 RPS；**没登记就返回 0 = 不加闸**（不拿猜的数字拦自己的请求）。"""
    runtime, _pid, _error = _runtime_block(locks=locks, pack_id=pack_id)
    rate = runtime.get(QUERY_RPS_KEY)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
        return 0.0
    return float(rate)


def route_result_ttl_hours(locks=None, pack_id=None):
    """厂商那侧"这一发的结果/状态还能查多久"（小时）；**没登记就返回 None**，不编一个 24 出来。

    数字躺在 ``limits.result_url_ttl_h``，此前是文档值（docs/schema/route_packs.schema.md §7.1
    点名它零消费点）。看门狗是它天然的读者：超时之后给用户的方案是"接着查同一发"，
    而那一发有保质期——不写这一格，文案里的"24 小时"就是 folklore。
    """
    try:
        import locks as route_locks                                  # noqa: PLC0415
        pid = str(pack_id or "").strip() or str(route_locks.route_pack_id(locks=locks) or "")
        pack = route_locks.route_pack(pid) if pid else route_locks.route_pack()
        limits = dict(getattr(pack, "limits", None) or {})
    except Exception:                                                # noqa: BLE001（读包不能炸出片）
        return None
    hours = limits.get("result_url_ttl_h")
    if isinstance(hours, bool) or not isinstance(hours, (int, float)) or hours <= 0:
        return None
    return float(hours)


class QueryRateGate(object):
    """进程内的查询频率闸门。

    为什么需要：一个项目内部**不会**狂查——``run_local_pipeline`` 对资产与镜头都是**串行** for
    循环，每一步的 ``run_remote`` 也只在自己那一发上轮询（间隔 VIDEO_POLL_SEC=10 / IMAGE_POLL_SEC=4），
    单项目 ≲0.25 RPS。但 ``start_render_thread`` 可以为**多个项目**各起一条线程，同一进程里没有
    任何跨项目的查询闸：N 个项目同时出片就是 N×(1/10 + 生图期 1/4)。20 RPS 的厂商上限要 80 个
    并发视频项目才撞得上（生图期 4 秒一发才是更近的那条线），所以这不是"现在就在烧限流"，
    而是"多项目并发时没有闸"这个洞——按包声明的 RPS 折半收口，成本只是查询之间多等几毫秒。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._next = {}

    def reserve(self, key, rate, now):
        """预约下一个查询位 → 还要等几秒（0 = 现在就能发）。

        **一次算清、不循环重试**：返回的秒数由调用方 sleep 掉。做成自旋的话，
        一个假的 sleeper（测试里到处都是）会让它永远出不来。
        """
        if not rate or rate <= 0:
            return 0.0
        step = 1.0 / float(rate)
        with self._lock:
            nxt = float(self._next.get(key) or 0.0)
            delay = max(0.0, nxt - float(now))
            self._next[key] = (float(now) if float(now) > nxt else nxt) + step
            return delay

    def reset(self):
        with self._lock:
            self._next.clear()


_QUERY_GATE = QueryRateGate()


def reset_query_gate():
    """清掉频率闸门的历史（测试隔离用）。"""
    _QUERY_GATE.reset()


def is_throttle_error(error):
    """这次失败是不是厂商在限流（429 / Throttling 族）。

    判据顺序照 AI/qwen_api/client.py：先认它已经分好的 ``category``（上一轮的产物，
    同一把尺子），再退到 HTTP 429，最后才看文案里的码族字样。认不出就是 False——
    限流这一支只负责"不把它算成失败"，不负责识别新的错误形状。
    """
    if str(getattr(error, "category", "") or "").strip().lower() == "throttle":
        return True
    if getattr(error, "status", None) == 429:
        return True
    text = str(error or "").lower()
    if any(token in text for token in _THROTTLE_NEEDLES):
        return True
    raw = str(error or "")
    return any(token in raw for token in _THROTTLE_PHRASES)


def _expires_in_hours(value):
    """``task_expires_at`` → 还剩几小时（负数收成 0）。没这个键 = None = 文案里不提保质期。"""
    try:
        seconds = float(value) - time.time()
    except (TypeError, ValueError):
        return None
    return max(0.0, seconds / 3600.0)


def vendor_wait_state(status):
    """厂商状态 → 等待形状（queue / running / blind）。

    ``blind`` 说的是"我们不知道它在干什么"：空串、或一个不在两份清单里的写法
    （厂商加新状态是常态）。**不猜**：把未知当排队会让用户白等，把未知当在跑会让他以为稳了。
    """
    key = str(status or "").strip().lower()
    if not key:
        return "blind"
    if key in QUEUE_WAIT_STATUSES:
        return "queue"
    if key in RUNNING_WAIT_STATUSES:
        return "running"
    return "blind"


def local_wait_text(label, waited, limit, attempts, source=""):
    """本机那几步（拼接 / 声轨 / 字幕）的超时文案：没有任务号，也没有厂商队列可甩锅。"""
    from_src = "（时限来源：%s）" % (source or "未知")
    return (
        "本机「%s」已耗 %s 秒仍未完成（这一步试过 %s 次），到看门狗时限 %s 秒停牌。"
        "这一步不发厂商任务、不占厂商并发、也不再计费，卡住的是本机：ffmpeg 是否在跑、"
        "磁盘是否满、素材是否还在%s。点「继续」= 重跑这一步，不涉及任何厂商任务号。"
        % (label, _fmt_wait(waited), attempts, _fmt_wait(limit), from_src)
    )


def _fmt_wait(seconds):
    try:
        return "%d" % int(round(float(seconds)))
    except (TypeError, ValueError):
        return "0"


def wait_timeout_text(state, waited, limit, polls, status, throttles=0, task_id="", expires_in_h=None):
    """三种停牌文案（+ 限流注脚）。文案的分工：**动作不同才配分三种**，同一种动作不拆。"""
    shown = str(status or "").strip() or "没有状态"
    head = "已等 %s 秒（查询 %s 次）" % (_fmt_wait(waited), polls)
    budget = "本路线的看门狗时限（%s 秒）" % _fmt_wait(limit)
    if state == "queue":
        body = (
            "厂商还在排队：%s，最后查到的状态是 %s（还停在排队里，没轮到渲染）。"
            "厂商侧并发 5、排队上限 500，这一发多半排在队尾——不是你的片子有问题。%s已到。"
            % (head, shown, budget)
        )
        action = (
            "可以做的：等一会儿点「继续」（接着查同一发，不重新提交、不再计一次费）；"
            "或换一条不那么堵的路线重开这一镜（重开就是另计一次费，先想清楚）。"
        )
    elif state == "running":
        body = (
            "厂商说在渲染，但比实测慢得多：%s，最后状态是 %s。%s已到。"
            "参照：happywan-prime @480P 45 秒一发实测 260 秒完成（5 秒一发 92 秒），"
            "时限按这条实测的 3.5 倍取（推导见 config/route_packs.json 的 runtime 注释）——"
            "所以到点还停在渲染，通常是这条路线此刻拥塞，不是你的片子有问题。"
            % (head, shown, budget)
        )
        action = (
            "可以做的：先确认厂商侧这一发是不是真在跑（任务号在 run_state 里，可以直接查）；"
            "点「继续」接着等同一发。**不要改提示词或参数重发**——那是另计一次费，"
            "而这一发可能还在出。"
        )
    else:
        body = (
            "厂商一直没回状态：%s，每次查询都没拿到可判断的状态（最后一次：%s）。%s已到。"
            "这既不是说你的片子有问题，也不能当成它还在正常排队——是我们读不到它。"
            % (head, shown, budget)
        )
        action = (
            "可以做的：查这把 key / 域名 / 网关这条查询链路（提交是成功的，任务号在 run_state 里）；"
            "确认能查到状态后点「继续」接着查同一发，不会重新提交、不再计费。"
        )
    tail = ""
    if throttles:
        tail = (
            " 其间有 %s 次查询被厂商限流（429 / Throttling 族）：那是厂商在限流，"
            "不是你的片子有问题；退避的秒数已计入上面这 %s 秒，没有算成失败，也没有重发。"
            % (throttles, _fmt_wait(waited))
        )
    shelf = ""
    if expires_in_h is not None:
        shelf = "按本路线登记的 result_url_ttl_h，这一发大约还能查到 %s 小时，别拖过它。" % _fmt_wait(expires_in_h)
    if task_id:
        kept = ("任务号 %s 与查询地址都留在 run_state（remote_task_id / poll_url），没有清掉。%s"
                % (task_id, shelf))
    else:
        kept = "run_state 里没有任务号（这一发没提交成功过），所以没有可续查的号。"
    return "%s%s %s %s" % (body, tail, kept, action)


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


# ---------------------------------------------------------------- 厂商尾帧（caps.tail_source）
# ``return_last_frame=true`` 那一发回来的 ``output.last_frame_url`` 是一张 JPEG，位置与
# ``output.video_url`` 是分开的两位（见 AI/qwen_api/video.VideoTask）。本地的尾帧素材位也是
# JPEG（``_tail_frame`` 写 ``<镜号>_tail.jpg``），所以跨格式只有一处要处理：**厂商给的不是图
# 就得丢掉**——首帧素材位塞一个 mp4 进去，厂商只会回一句 parameter invalid。
_TAIL_FRAME_LIMIT = 12 * 1024 * 1024
_TAIL_JPEG_MAGIC = b"\xff\xd8\xff"
_TAIL_MAGIC_NAMES = {
    b"\xff\xd8\xff": "jpeg", b"\x89PNG": "png", b"RIFF": "webp/riff",
    b"GIF8": "gif", b"\x1aE\xdf\xa3": "matroska", b"OggS": "ogg",
}


def _tail_magic_name(data):
    for magic, name in _TAIL_MAGIC_NAMES.items():
        if data[:len(magic)] == magic:
            return name
    return "未知（%s…）" % bytes(data[:4]).hex()


def _tail_frame_bytes(data):
    """这份字节是不是首尾帧素材要的 JPEG。只认文件头，不认 URL 上写的扩展名。"""
    return bool(data) and bytes(data[:3]) == _TAIL_JPEG_MAGIC


def provider_tail_frame(task):
    """这一发出镜任务带的厂商尾帧地址。没有 → ``""``。"""
    url = str(getattr(task, "tail_frame_url", "") or "").strip()
    if url:
        return url
    raw = getattr(task, "raw", None)
    output = raw.get("output") if isinstance(raw, dict) else None
    if isinstance(output, dict):
        for key in ("last_frame_url", "tail_frame_url"):
            value = str(output.get(key) or "").strip()
            if value:
                return value
    return ""


# ------------------------------------------------------- 成片秒数验收（结果门，接在 download 之后）
#
# 事故 79e5e6284835：提交 ``duration=45`` + 8 张参考图（厂商侧 ``reference_task_type=reference``），
# 落盘的 ``outputs/clips/S01.mp4`` 与 ``joined.mp4`` 都是 **30.042s**，没有任何一层发现：
# ``VideoTask.usage`` 已经跨到 end（``end/remote.py``、``AI/api.py:_video``）却没人持久化，
# 下载后没有 ffprobe 对账，机检与 P5 信的是分镜写的秒数。代价：一次 20 元的 30 秒片子按 45 秒交付。
# 下面这组函数把"厂商实际给了多少秒"变成一条会响的门：
#   * ``submit`` 侧记下这一发**请求**了几秒、带了几个参考素材（``submit_profile``）；
#   * ``download`` 之后量**实测**秒数并与厂商声明（usage）三方对齐，落进 run_state 的 step；
#   * 短了 / 长了 / 该测出来却没测出来 → 停在拼接之前并 pause，**不重发**（同参数重发必然还是同一个秒数）。
# 判据里唯一的常数是 0.5s 的容器容差：实测同一参数的容器时长比请求值多 **+0.042s**
# （45→45.042、30→30.042，封装写进去的），真事故（45→30）差 15 秒，两个数量级的距离不会误伤。

CLIP_USAGE_SECONDS_KEYS = ("input_video_duration", "fps", "SR", "ratio")
# 拦下出片的四种判定。``unmeasured`` 只在**这份字节带视频容器签名**（或压根没落盘）时出现：
# 没有容器签名 = 这本来就不是厂商回的成片（占位 / 非媒体附件），归下载完整性那一层，只留痕
# 不拦也不编数——老项目与别的平台因此逐位不变。``clamped`` 是**我们自己的账不平**：
# 稿面秒数与真发出去的秒数不等（提交链路丢了路线身份），云端给得再准也是事故，照拦。
CLIP_DURATION_ACCEPT_STATUSES = ("short", "over", "unmeasured", "clamped")
# 落进 ``run_state.steps[镜号].duration_check`` 的固定键位（``skipped`` 也写，值缺就是 ``null``）。
CLIP_DURATION_CHECK_KEYS = (
    "status", "kind", "requested", "planned", "actual", "declared", "declared_key", "delta",
    "tolerance", "reference_task_type", "reference_images", "reference_videos", "video_mode",
    "file", "container", "present", "size_bytes", "source", "probe_reason")


def _fmt_seconds(value):
    """秒数写成人话：``45.0`` → ``45``、``30.042`` → ``30.042``、没测出来 → ``未记录``。"""
    if value is None:
        return "未记录"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "未记录"
    text = "%.3f" % number
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def clip_usage_record(task):
    """这一发出镜任务的厂商 ``usage`` → 落盘形状。没给 = ``{"recorded": False}``，不造值。"""
    from end.remote import usage_record

    return usage_record(task)


def _usage_clause(usage, declared, declared_key):
    """文案里"厂商 usage 声明的秒数（若有）"那一句。"""
    if not isinstance(usage, dict) or not usage.get("recorded"):
        return "厂商 usage：未记录（这一发没有回 usage，不造值）"
    others = []
    for key in CLIP_USAGE_SECONDS_KEYS:
        if usage.get(key) not in (None, ""):
            others.append("%s=%s" % (key, usage.get(key)))
    extras = [str(key) for key in usage
              if key != "recorded" and key not in CLIP_USAGE_SECONDS_KEYS
              and key not in ("duration", "output_video_duration", "video_duration")]
    if declared is None:
        return "厂商 usage：已记录但没写成片秒数（写了 %s）" % (
            "、".join(others + extras) if (others or extras) else "空")
    clause = "厂商 usage：声明 %s=%s 秒" % (declared_key or "output_video_duration",
                                          _fmt_seconds(declared))
    if others:
        clause = "%s（其余 %s）" % (clause, "、".join(others))
    if extras:
        clause = "%s，另外写了 %s" % (clause, "、".join(sorted(extras)))
    return clause


def reference_task_type_of(media=None, requested=None):
    """这一发在厂商侧的 ``reference_task_type``（end 侧读法）。

    真源是 ``AI/qwen_api/video.py:resolve_reference_task_type``——出片链没有显式传这一位，
    厂商参数由 media 组成推出来：带任一 ``reference_*`` 就是 ``reference``，否则 ``auto``。
    end 与 AI 是两个进程（``end/minimax_video.py``、``end/trace.py`` 都写着「end must not
    import AI」），所以这里按同一形状复述一遍，只用于**留痕与文案**，不参与发出去的参数。
    """
    text = str(requested or "").strip().lower()
    if text:
        return text
    for item in media or []:
        role = str((item or {}).get("role") or (item or {}).get("type") or "")
        if role in ("reference_image", "reference_video", "reference_audio"):
            return "reference"
    return "auto"


def guard_planned_vs_requested(current, locks, shot_id):
    """只拦一种签名：**同一份封装单元、同一套代码，只因为拿没拿到路线身份而算出不同秒数**。

    判据是"用正确身份重算一遍"：`_duration_from_feed(unit_prompt, locks=真 locks)`
    与本次要发的 `current["duration"]` 不等 → 说明那个值是某条**没带 locks** 的路径
    算出来的（实测就是 `find_shot` 里的 `collect_steps(spec)`），于是这一发会把
    稿面 45 秒按 30 秒发出去。这不是厂商行为，是我们自己减的，而且**发之前就知道**，
    所以没有任何理由花一发 45 秒的钱去证明它。

    为什么不用"稿面值 vs 请求值"直接比：稿面本身超窗（上游 P3 写错）时，
    请求值就该是窗内值，那种不等是**四道门与 `feed_duration_failures` 的职责**，
    在这里拦等于越权，还会把大量合法夹具打成假事故（实测 25 条红）。
    """
    prompt = str((current or {}).get("prompt") or "")
    asked = (current or {}).get("duration")
    if not prompt or asked in (None, ""):
        return
    from end.script_review import GenerationBlocked
    from end.workflow_from_spec import _duration_from_feed

    try:
        expected = _duration_from_feed(prompt, locks=locks or {})
    except Exception:      # noqa: BLE001（算不出就没有基准，不凭空拦；下载后那道门仍在）
        return
    if expected is None:
        return
    if abs(float(expected) - float(asked)) <= CLIP_DURATION_TOLERANCE_SECONDS:
        return
    raise GenerationBlocked({
        "ok": False,
        "status": "paused",
        "owner": "feed",
        "technical": True,
        "clip_duration": True,
        "reason": (
            "这一发在提交前就被拦下：同一份封装单元，带路线身份重算是 %s 秒，"
            "这次要按 %s 秒发（差 %s 秒）。这不是厂商行为，是提交链路里有一步"
            "没把 locks 传给 `collect_steps`，`clip_limit` 因此落回默认包。"
            "先修调用方再重跑——发出去也只是花一发钱证明同一个不等式。" % (
                _fmt_seconds(expected), _fmt_seconds(asked),
                _fmt_seconds(abs(float(expected) - float(asked)))))
    })



    """稿面秒数 ≠ 本次请求秒数（超容差）→ 不发这一发。

    为什么必须在提交前：钳位是**我们这边**的问题（`collect_steps` 拿不到路线身份时
    `clip_limit` 落回默认包），下载后的对账只能告知"钱已经花了"。
    而 `profile` 里的 `planned` 读的是 `spec.json` 原始那一行（不是钳后的镜头值），
    所以这里看得见钳位本身，不会像上一版那样在发生那一步自我抹平。

    只拦这一类（计划与请求不等）。稿面本身超窗是上游 P3/P4 的事，由四道门与
    `feed_duration_failures` 判，这里不越权——但文案会指出去哪查。
    """
    planned = (profile or {}).get("planned")
    asked = (profile or {}).get("duration")
    # 两者必须同粒度：**封装单元**的稿面值 vs 本次请求值。
    # 从前这里读 `spec["shots"]` 里同名第一条——那是**分镜单镜**的秒数（如 7 秒），
    # 而提交单位是一个单元（45 秒），粒度不同会在真实项目上大面积误报
    # （实测 25 条既有测试红就是这个原因，不是它们钉着旧行为）。
    if planned is None or asked is None:
        return
    if abs(float(planned) - float(asked)) <= CLIP_DURATION_TOLERANCE_SECONDS:
        return
    raise GenerationBlocked({
        "ok": False,
        "status": "paused",
        "owner": "feed",
        "technical": True,
        "clip_duration": True,
        "reason": (
            "这一发在提交前就被拦下：稿面写 %s 秒，这次要按 %s 秒发（差 %s 秒）。"
            "这不是厂商行为，是我们自己在提交链路里减掉了这一截——"
            "`collect_steps` 拿不到路线身份时 `clip_limit` 会落回默认包。"
            "先查调用方有没有把 locks 传进来；没修好之前不发，"
            "因为发出去也只是花一发钱证明同一个不等式。" % (
                _fmt_seconds(planned), _fmt_seconds(asked),
                _fmt_seconds(abs(float(planned) - float(asked)))))
    })


def planned_shot_seconds(spec, shot_id, fallback=None):
    """稿面秒数：``spec.json`` 上这一镜**写着**几秒。

    必须读原始那一行，不能读 ``collect_steps`` 出来的镜头——``collect_steps`` 没拿到路线身份时
    会把 45 钳成 30，钳位就此在对比里自我抹平（"计划 30 = 请求 30"），事故恰好被藏进它发生
    的那一步。读不到才退回调用方给的 ``fallback``。
    """
    for row in ((spec or {}).get("shots") or []):
        if isinstance(row, dict) and str(row.get("id") or "") == str(shot_id):
            value = row.get("duration")
            if _is_number(value) and float(value) > 0:
                return float(value)
            break
    if _is_number(fallback) and float(fallback) > 0:
        return float(fallback)
    return None


def submit_reference_profile(media=None, mode="", continuity="", duration=None, planned=None):
    """这一发**请求**的形状：请求秒数 + reference_task_type + 参考素材条数。

    秒数只记真发出去的那一份（``current["duration"]``），参考素材条数只记截断之后
    真进 media 的那一份——``assemble_shot_media`` 之后才是厂商看到的编号顺序。
    """
    entries = [item for item in (media or []) if isinstance(item, dict)]
    images = [item for item in entries if str(item.get("role") or "") == "reference_image"]
    videos = [item for item in entries if str(item.get("role") or "") == "reference_video"]
    try:
        asked = float(duration) if duration not in (None, "") else None
    except (TypeError, ValueError):
        asked = None
    if asked is not None and asked <= 0:
        asked = None
    try:
        want = float(planned) if planned not in (None, "") else None
    except (TypeError, ValueError):
        want = None
    return {
        "duration": asked,
        "planned": want if want and want > 0 else asked,
        "reference_task_type": reference_task_type_of(entries),
        "reference_images": len(images),
        "reference_videos": len(videos),
        "video_mode": mode or "",
        "continuity": continuity or "",
    }


def _remember_submit_profile(ctx, shot_id, profile):
    """把这一发的请求形状钉在 step 上：断点续跑（不重走 ``submit``）也查得到。"""
    with ctx.lock:
        state = ctx.load_locked()
        step = state["steps"].get(shot_id) or blank_step("video")
        state["steps"][shot_id] = step
        step["submit_profile"] = profile
        ctx.write_locked()


def measure_clip_seconds(path, duration_of=None):
    """落盘成片的**实测**秒数 → ``(秒数 or None, 测不出的原因, 信源)``。

    顺序：注入的 ``RenderContext.duration_of`` 钩子（``source="injected"``，测试与外部探针走这一位）
    → ffprobe ``format=duration``（``"ffprobe"``）→ ffmpeg ``-i`` 的 ``Duration:``（``"ffmpeg"``）。
    信源要带出去：``reconcile_clip_duration`` 只信"真工具从真容器里读出来的秒数"，
    注入钩子给一个数而文件却不是视频容器时（老夹具、别的探针实现），这条对账不可信 → 只留痕。

    三样都拿不到数就返回原因，由 ``reconcile_clip_duration`` 按"该测出来却没测出来 = 不能验收"
    处置（同 ``end/asset_io.py`` 那句「测不出来的才不能发」的口径）。
    """
    target = Path(path)
    if duration_of:
        try:
            seconds = float(duration_of(target))
        except Exception as error:                              # noqa: BLE001 探针失败就是测不出
            return None, "时长探针失败：%s：%s" % (type(error).__name__, error), "injected"
        if seconds and seconds > 0:
            return seconds, "", "injected"
        return None, "时长探针给出了 %r" % (seconds,), "injected"
    if not target.is_file():
        return None, "落盘文件不存在：%s" % target.name, ""
    if target.stat().st_size <= 0:
        return None, "落盘文件是 0 字节：%s" % target.name, ""
    probe = _ffprobe_bin()
    if probe:
        seconds = ffprobe_seconds(target, ffprobe=probe)
        if seconds:
            return seconds, "", "ffprobe"
    ffmpeg = _ffmpeg_bin()
    if ffmpeg:
        seconds = (_clip_geometry(ffmpeg, target) or {}).get("duration")
        if seconds:
            return seconds, "", "ffmpeg"
    missing = []
    if not probe:
        missing.append("本机没有 ffprobe")
    if not ffmpeg:
        missing.append("本机没有 ffmpeg")
    if missing:
        return None, "、".join(missing) + "，读不出 %s 的时长" % target.name, ""
    return None, "ffprobe 与 ffmpeg 都读不出这条视频的时长（文件 %s 字节）" % (
        target.stat().st_size if target.is_file() else 0), ""


def reconcile_clip_duration(requested=None, actual=None, usage=None, profile=None,
                            probe_reason="", name="", container="", present=True, source="",
                            size_bytes=None):
    """三方对账（请求 / 实测 / 厂商声明）→ 一条判定记录 + 文案。纯函数，不碰盘不碰网络。

    ``status``：``ok``（含容器固有偏差）/ ``short``（少给）/ ``over``（多给）/
    ``unmeasured``（该测出来却没测出来，拦）/ ``skipped``（没有可比基准，只留痕）。
    ``short`` 再分两类，这是这条门最要紧的一刀：
      * ``kind="provider"``——厂商自己就声明只给了这么秒（或没声明，无从翻案）：**云端少给**；
      * ``kind="storage"``——厂商声明的就是请求值，文件却短了一截：**我们拿到了但没存对**
        （半截下载 / 转码丢帧 / 写坏文件）。两类修法完全不同，混成一句就等于没查。

    ``container`` / ``present`` 决定"该不该测得出来"：落盘文件带视频容器签名（或压根没落盘，
    那就是事故）→ 测不出秒数是 ``unmeasured``，拦。字节没有容器签名（占位 / 非媒体附件，
    老项目与别的平台也落在这里）→ 只留痕，不凭空报错、也不编一个秒数：这一类归下载完整性，
    报成"秒数事故"只会把真的两条（云端少给 / 没有存对）盖掉。
    """
    tolerance = CLIP_DURATION_TOLERANCE_SECONDS
    data = profile if isinstance(profile, dict) else {}
    declared_key, declared = (("", None))
    if isinstance(usage, dict) and usage.get("recorded"):
        from end.remote import usage_output_claim

        declared_key, declared = usage_output_claim(usage)
    record = {
        "requested": None if requested is None else float(requested) if _is_number(requested) else None,
        "actual": float(actual) if actual is not None and _is_number(actual) else None,
        "declared": declared,
        "declared_key": declared_key,
        "usage": usage if isinstance(usage, dict) else {"recorded": False},
        "reference_task_type": str(data.get("reference_task_type") or "") or None,
        "reference_images": data.get("reference_images"),
        "reference_videos": data.get("reference_videos"),
        "video_mode": data.get("video_mode") or "",
        "tolerance": tolerance,
        "file": name or "",
        "container": container or "",
        "present": bool(present),
        "source": source or "",
        "size_bytes": size_bytes,
        "planned": float(data["planned"]) if _is_number(data.get("planned")) else None,
    }
    asked = record["requested"]
    got = record["actual"]
    shape = "这一发：reference_task_type=%s、参考图 %s 张、参考视频 %s 条" % (
        record["reference_task_type"] or "未记录",
        record["reference_images"] if record["reference_images"] is not None else "未记录",
        record["reference_videos"] if record["reference_videos"] is not None else "未记录",
    )
    usage_clause = _usage_clause(record["usage"], declared, declared_key)
    planned = record["planned"]
    # 分镜写的秒数 vs 真发出去的秒数：两者不等说明这一发在提交前被钳过位。这条门只管"发出去
    # 的请求 vs 落盘的成片"，但钳位必须写在同一条文案里——否则一次 45 秒的分镜被按 30 秒提交、
    # 厂商给回 30.042 秒，对账显示"通过"，交付侧却仍以为自己拿到了一条 45 秒的片子。
    clamp = ""
    if planned is not None and asked is not None and abs(planned - asked) > tolerance:
        clamp = ("**分镜写的是 %s 秒，这一发实际按 %s 秒提交（提交前被钳位，是我们自己减掉的）。**"
                 "短掉的 %s 秒不是云端减的：提交链路拿不到路线身份时 `clip_limit` 会落回默认包，"
                 "于是 45 秒的稿子按 30 秒发出去，厂商给回 30 秒、按它的口径完全正确。"
                 "先查调用方有没有把 locks 传进 `collect_steps`，再谈云端。"
                 % (_fmt_seconds(planned), _fmt_seconds(asked),
                    _fmt_seconds(abs(float(planned) - float(asked)))))
    # 可信信源 = 容器签名（真工具能在真容器上读数），或真工具（ffprobe / ffmpeg）给出的数。
    # 注入钩子给一个数、字节却不是视频容器（老夹具、外部探针）时这条对账不可信：只留痕不拦，
    # 免得把"探针说法"当成厂商行为。老项目与别的平台因此逐位不变。
    trusted = bool(container) or source in ("ffprobe", "ffmpeg")
    if got is None:
        if present and not container:
            record.update({
                "status": "skipped",
                "kind": "",
                "delta": None,
                "message": (
                    "这一发没有对账：%s 不是可解析的视频容器（容器签名 无），%s。实测 %s。%s。"
                    "已按未记录留痕，不当成已验收的秒数，也不在这里编一个数。"
                    % (record["file"] or "这份字节", probe_reason or "读不出时长",
                       (_fmt_seconds(got) + " 秒") if got is not None else "未记录", usage_clause)
                ),
            })
            return record
        record["status"] = "unmeasured"
        record["kind"] = "probe"
        record["delta"] = None
        record["message"] = (
            "测不出这一发成片的实际秒数：%s。文件 %s（%s，%s 字节）。%s。%s%s"
            "测不出秒数就不能当已验收交付——停在拼接之前，既不重发也不放行。"
            % (probe_reason or "ffprobe 与 ffmpeg 都没有读出时长",
               record["file"] or "未命名",
               ("容器签名 " + container) if container else "没有视频容器签名",
               size_bytes if size_bytes is not None else 0,
               shape, usage_clause + "。", clamp + " " if clamp else "")
        )
        return record
    if not trusted:
        record.update({
            "status": "skipped",
            "kind": "",
            "delta": None,
            "message": (
                "这一发没有对账：实测 %s 秒来自注入探针（%s），而 %s 没有视频容器签名，"
                "这条数不能当厂商行为。%s。已按未记录留痕。"
                % (_fmt_seconds(got), source or "unknown", record["file"] or "这份字节", usage_clause)
            ),
        })
        return record
    if asked is None or asked <= 0:
        record.update({"status": "skipped", "kind": "", "delta": None,
                       "message": "这一发没有可比基准（请求秒数未记录），实测 %s 秒只留痕。%s。%s"
                                  % (_fmt_seconds(got), shape, usage_clause)})
        return record
    delta = round(got - asked, 3)
    record["delta"] = delta
    gap = "差 %+.3f 秒（容差 ±%s 秒）" % (delta, _fmt_seconds(tolerance))
    if abs(delta) <= tolerance:
        # 请求与成片相符，但**稿面秒数与请求不符** → 是我们自己减的，不是云端少给。
        # 这一格从前只把 clamp 写进 message 然后算"通过"，于是交付侧仍以为拿到 45 秒。
        # 现在它是一条独立的判定（``clamped`` / ``local``）并计入拦下集：计划值 ≠ 请求值
        # 本身就是事故，云端给得再准也不能放行一份"我们以为自己发了 45"的成片。
        record.update({"status": "clamped" if clamp else "ok",
                       "kind": "local" if clamp else "",
                       "message": ("" if not clamp else (
                           "这一发成片对不上稿：请求 %s 秒，落盘成片实测 %s 秒，%s。%s。%s。%s "
                           "已停在拼接之前并暂停出片：先把路线身份补回提交链路再重跑——"
                           "没修好之前重发也只会再被钳一次。"
                           % (_fmt_seconds(asked), _fmt_seconds(got), gap, shape, usage_clause,
                              clamp)))})
        return record
    if delta < 0:
        if declared is not None and declared >= asked - tolerance:
            kind = "storage"
            verdict = (
                "判定：「不是云端少给，而是我们拿到了却没有存对」——厂商声明这一发给的就是请求的 %s 秒，"
                "短掉的这一截丢在我们这一侧：半截下载、转码或封装丢帧、写坏文件，都归这一类。"
                "查下载与转码链，不要重发这一发请求。" % _fmt_seconds(declared)
            )
        else:
            kind = "provider"
            if declared is not None:
                verdict = (
                    "判定：云端少给——厂商 usage 自己就写着这一发只出了 %s 秒，落盘文件与厂商声明相符。"
                    "短的这一截在云端：提交参数与厂商行为不一致，不是我们存坏了文件。"
                    % _fmt_seconds(declared)
                )
            else:
                verdict = (
                    "判定：按落盘文件算云端少给——文件就是厂商给的那一份，短的这一截在云端。"
                    "usage 没有记录，无法核对厂商当时声明了几秒；要重做就得改参数或换路线，"
                    "同参数重发只会再拿到 %s 秒。" % _fmt_seconds(got)
                )
        record.update({
            "status": "short",
            "kind": kind,
            "message": (
                "这一发成片短了：请求 %s 秒，落盘成片实测 %s 秒，%s。%s。%s。%s%s"
                "已停在拼接之前并暂停出片：不自动重试——同样参数再发一次只会拿到同一个秒数，白烧一发。"
                % (_fmt_seconds(asked), _fmt_seconds(got), gap, shape, usage_clause, verdict,
                   (" " + clamp) if clamp else "")
            ),
        })
        return record
    kind = "over"
    verdict = (
        "判定：云端多给——比请求的多了这一段。分镜、字幕与 P5 都按 %s 秒排时间轴，"
        "多出来这一段会让字幕与口型错位，也要核对这一发按几秒计了费。%s"
        % (_fmt_seconds(asked),
           ("厂商声明 %s 秒与请求相符，多出来的这一段产生在我们这一侧（转码 / 拼接）。"
            % _fmt_seconds(declared))
           if declared is not None and abs(declared - asked) <= tolerance else "")
    )
    record.update({
        "status": "over",
        "kind": kind,
        "message": (
            "这一发成片长了：请求 %s 秒，落盘成片实测 %s 秒，%s。%s。%s。%s%s"
            "已停在拼接之前并暂停出片：不自动重试——同样参数再发一次只会拿到同一个秒数，白烧一发。"
            % (_fmt_seconds(asked), _fmt_seconds(got), gap, shape, usage_clause, verdict,
               (" " + clamp) if clamp else "")
        ),
    })
    return record


def _is_number(value):
    try:
        return float(value) == float(value)
    except (TypeError, ValueError):
        return False


def record_clip_acceptance(ctx, step_id, record):
    """把这条判定落到 ``run_state.steps[<镜号>]``：``usage`` + ``duration_check`` + 实测秒数。

    ``run_state.clip_seconds`` 是给下游（字幕 / P5 / 机检）的一眼可读的那一份：
    ``{"S01": 30.042}``，测不出来的是 ``null``——缺就是缺，不写请求值冒充。
    """
    with ctx.lock:
        state = ctx.load_locked()
        step = state["steps"].get(step_id) or blank_step("video")
        state["steps"][step_id] = step
        step["usage"] = record.get("usage") or {"recorded": False}
        step["measured_seconds"] = record.get("actual")
        # 键位固定、缺值写 ``null``：下游要能分清"测出来是 null"和"这一格根本没跑过"。
        step["duration_check"] = {key: record.get(key) for key in CLIP_DURATION_CHECK_KEYS}
        if record.get("status") in CLIP_DURATION_ACCEPT_STATUSES:
            step["status"] = "failed"
            step["error"] = record.get("message") or ""
            state["paused"] = True
            state["pause_reason"] = record.get("message") or ""
            state["paused_by"] = "failure"
            state["current_step"] = step_id
        seconds = state.get("clip_seconds")
        if not isinstance(seconds, dict):
            seconds = {}
            state["clip_seconds"] = seconds
        seconds[step_id] = record.get("actual")
        ctx.write_locked()
    return state


def accept_downloaded_clip(ctx, step_id, task, path, captured=None):
    """下载完成后这一格的验收：记 usage → 量实测秒数 → 对账 → 该停就停。

    拦下时抛 ``GenerationBlocked``（``run_remote`` 已为它让路，不走 ``on_poll_error`` 的
    重连重试），并把 ``remote_task_id`` 原样留在 step 上：**绝不重新提交**，那一发已经计过费。
    """
    from end.script_review import GenerationBlocked

    usage = clip_usage_record(task)
    step = ctx.reload_step(step_id, "video") or {}
    profile = dict(step.get("submit_profile") or {})
    if captured:
        for key in ("duration", "reference_task_type", "reference_images",
                    "reference_videos", "video_mode", "continuity"):
            if captured.get(key) is not None:
                profile.setdefault(key, captured.get(key))
    target = Path(path)
    requested = profile.get("duration")
    if requested is None:
        # 断点续跑没有重走 submit（``submit_once`` 见任务号就返回）：请求秒数退回 spec 上这一镜，
        # 取法与提交侧同源（``find_shot`` → ``collect_steps``，钳位照样生效）。稿面写的秒数
        # 另外记一份到 ``planned``，钳过位就会出现在文案里。
        fresh = read_spec_file(ctx.work_dir)
        if fresh:
            current, _shots, _index = find_shot(fresh, step_id, None, locks=_read_locks_safe(ctx.work_dir))
            if current:
                requested = current.get("duration")
            profile.setdefault("planned", planned_shot_seconds(fresh, step_id))
    actual, reason, source = measure_clip_seconds(target, getattr(ctx, "duration_of", None))
    try:
        size = target.stat().st_size if target.is_file() else 0
    except OSError:
        size = 0
    container = media_container_kind(target) if size > 0 else ""
    record = reconcile_clip_duration(
        requested=requested,
        actual=actual,
        usage=usage,
        profile=profile,
        probe_reason=reason,
        name=target.name,
        container=container,
        present=bool(size),
        source=source,
        size_bytes=size,
    )
    record["probe_reason"] = reason or ""
    record["path"] = str(target)
    record_clip_acceptance(ctx, step_id, record)
    if record["status"] == "ok":
        ctx.note("秒数对账通过：%s 请求 %s 秒 / 实测 %s 秒（容差 ±%s 秒）%s" % (
            step_id, _fmt_seconds(record.get("requested")), _fmt_seconds(record.get("actual")),
            _fmt_seconds(record.get("tolerance")),
            ("。" + record["message"]) if record.get("message") else ""))
        return record
    if record["status"] in CLIP_DURATION_ACCEPT_STATUSES:
        ctx.emit("成片秒数对账没过：%s" % step_id, "videos", step_id, "error")
        ctx.note(record.get("message") or "")
        raise GenerationBlocked(
            record.get("message") or "成片秒数对账没过",
            {"ok": False, "status": "paused", "owner": "feed", "technical": True,
             "reason": record.get("message") or "", "duration_check": record},
        )
    ctx.note("秒数对账留痕（未拦）：%s：%s" % (step_id, record.get("message") or record.get("status")))
    return record


def requested_seconds_map(ctx, clips=None):
    """拼接前用的 ``{clip 路径: 这一发请求的秒数}``（``submit_profile``，断点续跑也在）。"""
    state = ctx.load_locked()
    out = {}
    for step_id, step in (state.get("steps") or {}).items():
        if not isinstance(step, dict) or step.get("kind") not in (None, "video"):
            continue
        profile = step.get("submit_profile")
        seconds = (profile or {}).get("duration") if isinstance(profile, dict) else None
        if seconds is None:
            seconds = (step.get("duration_check") or {}).get("requested") \
                if isinstance(step.get("duration_check"), dict) else None
        if seconds is None:
            continue
        canonical, _relative = output_paths(ctx.work_dir, step_id, "video")
        out[str(canonical)] = seconds
        out[canonical.name] = seconds
    for clip in clips or []:
        name = Path(clip).name
        if str(clip) not in out and name in out:
            out[str(clip)] = out[name]
    return out


def clip_seconds_map(ctx, clips=None):
    """拼接前用的 ``{clip 路径: 实测秒数}``（从 run_state 读，只认真秒数）。"""
    state = ctx.load_locked()
    steps = state.get("steps") or {}
    out = {}
    for step_id, step in steps.items():
        if not isinstance(step, dict) or step.get("kind") not in (None, "video"):
            continue
        seconds = step.get("measured_seconds")
        if seconds is None:
            continue
        canonical, _relative = output_paths(ctx.work_dir, step_id, "video")
        out[str(canonical)] = seconds
        out[canonical.name] = seconds
    for clip in clips or []:
        name = Path(clip).name
        if str(clip) not in out and name in out:
            out[str(clip)] = out[name]
    return out


def measured_clip_seconds(work_dir, step_id=None):
    """事后查询入口：``run_state.clip_seconds``（或某一镜的实测秒数，缺 → ``None``）。"""
    state = load_run_state(Path(work_dir))
    table = state.get("clip_seconds")
    if not isinstance(table, dict):
        table = {}
    if step_id is None:
        return dict(table)
    return table.get(step_id)


def _fetch_media_bytes(url, limit=_TAIL_FRAME_LIMIT, timeout=20):
    """GET 一张厂商素材 → ``(bytes, 失败原因)``。超上限算失败：半截 JPEG 不进素材位。"""
    request = urllib.request.Request(str(url), headers={"User-Agent": "AiVideo/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(int(limit) + 1)
    except Exception as error:                              # noqa: BLE001（回退本地抽帧，不打断出片）
        return b"", "%s：%s" % (type(error).__name__, error)
    if not data:
        return b"", "空响应"
    if len(data) > int(limit):
        return b"", "超过 %s 字节上限" % limit
    return data, ""


def _vendor_tail_still(ctx, image_id, url):
    """厂商 JPEG 尾帧 → 本地尾帧素材位 ``<镜号>_tail.jpg``（回存，厂商 URL 24h 过期）。

    返回 ``(path, 回退原因)``：
    * ``(path, "")`` —— 用上了；
    * ``(None, 原因)`` —— 问过厂商但没拿到可用的图，调用方回退本地抽帧并把这行原因写进日志；
    * ``(None, "")`` —— 这条路线（``caps.tail_source``）本来就不问厂商要尾帧，不该刷日志。
    """
    locks = getattr(ctx, "locks", None)
    if tail_source(locks=locks if isinstance(locks, dict) else None) != TAIL_SOURCE_VENDOR:
        return None, ""
    if not str(url or "").strip():
        # 没返回，或返回了但没跨过进程边界带回来（AI/api.py::_video 与 end/remote.py::RemoteTask
        # 目前没有这个键）——两种都在这一行显形，不静默换路径。
        return None, "厂商这一发没带 output.last_frame_url（没返回，或跨进程没回传）"
    ext = media_extension(url)
    if ext in FRAME_VIDEO_EXTS:
        return None, "厂商尾帧是 .%s，首帧素材要的是图片，不能塞" % ext
    data, error = _fetch_media_bytes(url)
    if not data:
        return None, "厂商尾帧取不到（%s）" % error
    if not _tail_frame_bytes(data):
        return None, "厂商尾帧不是 JPEG（实测文件头 %s）" % _tail_magic_name(data)
    dest = _tail_still_path(ctx.work_dir, image_id)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    except OSError as error:
        return None, "厂商尾帧落盘失败（%s）" % error
    return dest, ""


def _capture_finished_tail(ctx, shot, clip_path, unit_index=None, provider_tail=""):
    """After a clip is on disk, extract its last frame and store it on that unit.

    尾帧有两个来源，优先级是数据不是玄学：路线包 ``caps.tail_source`` 写了
    ``return_last_frame`` 的（happywan-45），厂商在这一发的 ``output.last_frame_url`` 里
    已经给了那张 JPEG——**回存**它（厂商 URL 24h 过期，不存下来下一段就没了），不再
    跑一次 ffmpeg 抽帧。没有 / 不可用就回退本地抽帧，**并且留一行日志**：静默换路径等于
    让"多花的那次网络往返"永远查不出来。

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
    still, why = _vendor_tail_still(ctx, image_id, provider_tail)
    if still is not None:
        _persist_extracted_tail(ctx, shot, image_id, "", unit_index)
        try:
            published = _publish_tail_still(ctx, image_id, still)
        except Exception as error:
            ctx.note("镜头 %s 的厂商尾帧已回存，上传失败，可以重试：%s" % (shot_id, error))
            return ""
        _persist_extracted_tail(ctx, shot, image_id, published, unit_index)
        ctx.note("镜头 %s 的尾帧用厂商返回的 JPEG（output.last_frame_url），已存 %s"
                 % (shot_id, image_id))
        return published
    if why:
        ctx.note("镜头 %s 的尾帧回退本地抽帧：%s" % (shot_id, why))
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


def _seam_entry_for(spec, shot_id, shot_index=None):
    """当前单元对应的 seam 台账条目：先按 id（含封装 id）匹配，再按序号兜底。"""
    ledger = (spec or {}).get("seam_ledger")
    entries = ledger.get("entries") if isinstance(ledger, dict) else None
    if not isinstance(entries, list):
        return None
    targets = {str(shot_id)}
    targets.update(_packed_ids(spec, shot_index))
    for entry in entries:
        if isinstance(entry, dict) and str(entry.get("shot_id") or "") in targets:
            return entry
    if shot_index is not None and 0 <= shot_index < len(entries):
        entry = entries[shot_index]
        if isinstance(entry, dict):
            return entry
    return None


def _reference_tail_continues(current, entry=None):
    """seam 是否标明本 reference 单元承接上一单元（纯标志判断）。

    action_continuous / plot_continuous 落在镜头或台账条目上为真，或首帧来源
    写了 previous_tail，都算承接。上一段成片是否在盘由调用方单独把关。
    """
    from end.seam_ledger import _flag

    current = current or {}
    entry = entry or {}
    if str(current.get("first_frame_source") or "").strip() == "previous_tail":
        return True
    for row in (current, entry):
        if _flag(row.get("action_continuous")) or _flag(row.get("plot_continuous")):
            return True
    return False


_CONTINUITY_PROSE = re.compile(r"承接|延续|延长")


def _continuity_temporal(current, entry=None):
    """政策 temporal：seam/镜头标明时间承接，或投喂稿 prose 含承接/延续/延长。

    复用 ``_reference_tail_continues``（action_continuous / plot_continuous /
    first_frame_source=previous_tail），并补上台账条目的 previous_tail 与 prose 关键词。
    """
    current = current or {}
    entry = entry or {}
    if _reference_tail_continues(current, entry):
        return True
    if str(entry.get("first_frame_source") or "").strip() == "previous_tail":
        return True
    return bool(_CONTINUITY_PROSE.search(str(current.get("prompt") or "")))


def _continuity_consistency(current, entry=None, spoken=()):
    """政策 consistency：有台词/旁白/音色参考，或 seam 标角色延续。

    角色延续以 seam 显式标出的 scene_relation（same_scene/dialogue_split/oner）为准；
    缺省关系不算「标明」，避免把每个镜头都判成需要一致。
    """
    from end.seam_ledger import CONTINUE_RELATIONS, normalize_scene_relation

    current = current or {}
    entry = entry or {}
    dialogue = str(current.get("dialogue") or "").strip()
    if dialogue and dialogue not in ("无", "无台词"):
        return True
    if str(current.get("narration") or "").strip():
        return True
    if str(current.get("voice") or current.get("voice_reference") or "").strip():
        return True
    if spoken:
        return True
    for row in (entry, current):
        raw = row.get("scene_relation")
        if raw is None or not str(raw).strip():
            continue
        if normalize_scene_relation(raw, first=False) in CONTINUE_RELATIONS:
            return True
    return False


def _reference_video_tail(ctx, current, previous_clip, spec, shot_id, shot_index=None, tail_seconds=None, force=False):
    """承接尾段的公网 URL，拿不到返回 ""。

    默认（``force=False``）仅在 seam 标明承接时截尾 ``REFERENCE_VIDEO_TAIL_SECONDS``
    （15s）；策略驱动调用可传 ``tail_seconds`` 覆写裁尾秒数（extend 按 min(15,30-D)），
    或 ``force=True`` 跳过承接标志检查（reference_video 策略只参考不接续，由策略本身把关）。
    裁剪幂等：``<shot_id>_ref_tail.mp4`` 已存在且时长 ≤ 目标秒数则复用。裁剪失败、
    上传失败或拿不到 HTTP(S) 公网地址都只记日志并返回 ""，绝不阻断提交。
    """
    if not force and not _reference_tail_continues(current, _seam_entry_for(spec, shot_id, shot_index)):
        return ""
    if not _clip_on_disk(previous_clip):
        return ""
    if not getattr(ctx, "project_id", None):
        _append_render_log(ctx.work_dir, "镜头 %s 没有项目编号，跳过 reference_video 承接尾段" % shot_id)
        return ""
    ffmpeg = _ffmpeg_bin()
    if not ffmpeg:
        _append_render_log(ctx.work_dir, "镜头 %s 本机没有 ffmpeg，跳过 reference_video 承接尾段" % shot_id)
        return ""
    seconds = REFERENCE_VIDEO_TAIL_SECONDS if tail_seconds is None else float(tail_seconds)
    if seconds <= 0:
        return ""
    dest = Path(ctx.work_dir) / ("%s_ref_tail.mp4" % shot_id)
    tail_path = None
    if _clip_on_disk(dest):
        duration = (_clip_geometry(ffmpeg, dest) or {}).get("duration")
        if duration is not None and 0 < duration <= seconds + 0.1:
            tail_path = dest
    if tail_path is None:
        tail_path = ffmpeg_tail_clip(previous_clip, dest, seconds=seconds)
    if not tail_path or not _clip_on_disk(tail_path):
        _append_render_log(ctx.work_dir, "镜头 %s 承接尾段裁剪失败，跳过 reference_video" % shot_id)
        return ""
    try:
        store = get_image_store()
        hosted = store.ensure_clip(ctx.project_id, Path(tail_path).name, source=tail_path)
        url = store.refresh_url(hosted) or hosted
    except Exception as error:
        _append_render_log(ctx.work_dir, "镜头 %s 承接尾段上传失败，跳过 reference_video：%s" % (shot_id, error))
        return ""
    url = _http_media_url(url)
    if not url:
        _append_render_log(ctx.work_dir, "镜头 %s 承接尾段没有公网地址，跳过 reference_video" % shot_id)
        return ""
    return url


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
        locks=None,
        clock=None,
        render_max_wait_s=None,
    ):
        self.work_dir = Path(work_dir)
        self.template = template
        self.aspect = aspect or ""
        # locks 进来是为了让路线包决定档名（happywan-45 → generate-720），见 normalize_video_submit_mode
        self.locks = locks if isinstance(locks, dict) else {}
        self.video_submit_mode = normalize_video_submit_mode(video_submit_mode, self.locks)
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
        # ---- 渲染看门狗（见上面「渲染看门狗」那段注释）----
        # clock 是可注入的秒表：默认 time.monotonic，测试给一个随 sleeper 走的假钟。
        # 只用 monotonic，**不用墙上时间判超时**——系统时钟被调过就会把正常任务判成超时。
        self._clock = clock if callable(clock) else time.monotonic
        # run_state 里累计的已等秒数（跨重启）。墙上时间只用来**留痕**（waiting_since）。
        if render_max_wait_s is None:
            self.render_max_wait_s, self.wait_limit_source, self.wait_limit_pack = route_render_wait(
                locks=self.locks
            )
        else:
            self.render_max_wait_s = _positive_seconds(render_max_wait_s) or float(RENDER_WAIT_FALLBACK_S)
            self.wait_limit_source = "injected"   # 显式注入（测试/运维），不冒充路线事实
            self.wait_limit_pack = ""
        # 停牌等人（gate 关着）的时间**不计入**已等秒数：那是一段人在想的空档，
        # 不是"任务卡了多久"。把它算进去，用户吃个饭回来就会发现看门狗替他把预算烧光了。
        self._paused_seconds = 0.0
        self._poll_rps = None
        self._heartbeat_at = {}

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
        started = self._clock()
        self.gate.wait()
        # 停牌等人那一段不算"卡了多久"：见 __init__ 里 _paused_seconds 的说明。
        self._paused_seconds += max(0.0, self._clock() - started)
        self._check_stopped()
        with self.lock:
            self.load_locked()

    # -------------------------------------------------------- 看门狗（等待会计）
    def wait_window(self, base=0.0):
        """开一段观察窗 → ``(t0, paused0, base)``。base = run_state 里已累计的秒数。"""
        return (self._clock(), self._paused_seconds, float(base or 0.0))

    def window_seconds(self, window):
        """这一段窗已经**在等**的秒数（停牌等人 / 暂停的秒数被扣掉）。"""
        t0, paused0, base = window
        return max(0.0, base + (self._clock() - t0) - (self._paused_seconds - paused0))

    def wait_facts(self, window, status="", polls=0, throttles=0):
        """落进 run_state 的那一份等待账目：页面与排障读它，不用重算。"""
        return {
            "waited_seconds": int(round(self.window_seconds(window))),
            "poll_count": int(polls),
            "vendor_status": str(status or ""),
            "wait_state": vendor_wait_state(status),
            "throttle_count": int(throttles),
            "wait_limit_s": int(round(float(self.render_max_wait_s))),
            "wait_limit_source": self.wait_limit_source,
            "wait_limit_pack": self.wait_limit_pack,
        }

    def poll_rate(self):
        """这条路线允许我们查多快（厂商声明值 ÷ POLL_RPS_HEADROOM）。没登记 → 0 = 不加闸。"""
        if self._poll_rps is None:
            self._poll_rps = route_query_rps(locks=self.locks) / max(1, POLL_RPS_HEADROOM)
        return self._poll_rps

    def poll_slot(self):
        """发查询前拿一个进程内的频控位；要等就等（等的秒数自然计入观察窗）。"""
        rate = self.poll_rate()
        if rate <= 0:
            return 0.0
        # 键 = 包 id：同一路线的多个项目线程共用一个闸（厂商那侧按账号限，不按项目限）。
        key = self.wait_limit_pack or "default"
        delay = _QUERY_GATE.reserve(key, rate, self._clock())
        if delay > 0:
            self.note(
                "查询频控：等 %s 秒（包声明 RPS 折半 = %s 次/秒，闸 %s）"
                % (_fmt_wait(delay), _fmt_wait(rate), key)
            )
            self.sleep(delay)
        return delay

    def heartbeat(self, step_id, kind, window, label, phase, index, group_total, status, polls):
        """状态没变也要每 60 秒说一句话：在等 ≠ 死了。"""
        waited = self.window_seconds(window)
        last = float(self._heartbeat_at.get(step_id) or 0.0)
        if waited - last < WATCH_HEARTBEAT_S:
            return
        self._heartbeat_at[step_id] = waited
        shown = remote_status_text(kind, status) or "厂商没回状态"
        self.emit(
            "%s：还在等厂商，已等 %s 秒（第 %s 次查询，%s）"
            % (label, _fmt_wait(waited), polls, shown),
            phase,
            step_id,
            "running",
            current=index,
            total=group_total,
        )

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

    def record_wait(self, step_id, kind, window, status="", polls=0, throttles=0, subcode=""):
        """把"第几次查询 / 已等秒数 / 厂商状态 / 时限与来源"落到 step（每次查询一次）。

        这是给**页面与排障**用的那一格：以前任务停在 PENDING，run_state 里除了 attempts
        什么都没有，谁也说不出"卡了多久、卡在哪个状态、时限是多少"。
        ``waiting_since`` 是墙上时间（给人看"从什么时候开始卡的"），
        判定一律走 monotonic 的 ``waited_seconds``，两者不混用。
        """
        facts = self.wait_facts(window, status, polls, throttles)
        if subcode:
            facts["wait_subcode"] = subcode
        with self.lock:
            state = self.load_locked()
            step = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = step
            for key, value in facts.items():
                step[key] = value
            if step.get("remote_task_id") and not step.get("waiting_since"):
                step["waiting_since"] = time.time()
            self.write_locked()
        return facts

    def wait_expired(self, step, window):
        """这一发是否超过了看门狗时限。

        阈值 = ``时限 × (已停牌次数 + 1)``：用户点「继续」表达的是"再替我盯一轮"，
        所以累计秒数不清零（"总共卡了多久"始终可读），但下一次停牌要等到**再一整段**时限。
        写成 ``waited >= 时限`` 的话，恢复后的第一次循环就再次判红，停牌变成死循环。
        """
        windows = int((step or {}).get("wait_windows") or 0)
        return self.window_seconds(window) >= float(self.render_max_wait_s) * (windows + 1)

    def _pause_watchdog(self, step_id, kind, text, facts, subcode, resume_action="poll_only"):
        """看门狗停牌的唯一写盘点：**任务号相关字段一个都不清**。

        与 ``pause_for_failure`` / ``on_remote_failure`` 的刻意差别，每一处都是要求：
        1. ``remote_task_id`` / ``poll_url`` / ``idempotency_key`` 原样留着
           （``on_remote_failure`` 会清那三样并把这一发重算一次 —— 这里不能：厂商 24 小时内
           还查得到就是还有救，清空等于把已经付过费的任务号扔掉）。
           恢复时 ``submit_once`` 见到任务号就原样返回，所以**接着查、不重发**；
        2. ``status="paused"`` 而不是 ``"failed"``，``paused_by="watchdog"`` 而不是 ``"failure"``：
           ``end/gate_policy.py:233`` 的 ``render_failed`` 只认 ``paused_by=="failure"``，
           于是快出表**不会**自动 ``projects.reset`` —— 自动重置就是自动重发、就是再计一次费；
        3. 时限、来源、第几次查询、已等秒数、最后状态与子码一起落盘，页面与排障都读这一格。
        """
        self.gate.pause(text)
        with self.lock:
            state = self.load_locked()
            row = state["steps"].get(step_id) or blank_step(kind)
            state["steps"][step_id] = row
            row["kind"] = kind
            row["status"] = "paused"
            row["error"] = text
            row["wait_timed_out"] = True
            for key, value in (facts or {}).items():
                row[key] = value
            # 停牌那一条码说的是"为什么停"，所以**盖掉**账本里那条限流注脚印的子码
            # （限流是这段等待里发生过什么，超时才是现在该让用户做什么）。
            row["wait_subcode"] = subcode
            row["resume_action"] = resume_action
            if row.get("remote_task_id") and not row.get("waiting_since"):
                row["waiting_since"] = time.time()
            row["wait_windows"] = int(row.get("wait_windows") or 0) + 1
            state["paused"] = True
            state["pause_reason"] = text
            state["paused_by"] = "watchdog"
            state["current_step"] = step_id
            state["phase"] = "paused"
            self.write_locked()
        self.emit(
            "已暂停：" + text,
            "paused",
            step_id,
            "paused",
            project_status="paused",
        )
        self.block_while_paused()

    def pause_for_wait_timeout(self, step_id, kind, step, facts, label=""):
        """厂商那侧到总时限：按排队 / 在跑 / 查不到三种形状各说一句，然后停牌。"""
        status = facts.get("vendor_status") or ""
        state_kind = facts.get("wait_state") or vendor_wait_state(status)
        text = wait_timeout_text(
            state_kind,
            facts.get("waited_seconds") or 0,
            facts.get("wait_limit_s") or self.render_max_wait_s,
            facts.get("poll_count") or 0,
            status,
            throttles=facts.get("throttle_count") or 0,
            task_id=(step or {}).get("remote_task_id") or "",
            expires_in_h=_expires_in_hours((step or {}).get("task_expires_at")),
        )
        # 一个项目十几镜，停牌文案里不写是哪一镜，用户就只能猜。
        label = str(label or "").strip()
        if label and label not in text:
            text = "%s：%s" % (label, text)
        self._pause_watchdog(step_id, kind, text, facts, WATCH_SUBCODES.get(state_kind, WATCH_SUBCODES["blind"]))

    def local_wait_expired(self, step_id, kind, label, step, window):
        """本机那几步（拼接 / 声轨 / 字幕）的总时限。

        这一支不发厂商任务、没有任务号，所以**只有两种话**：到点就是"本机这一步耗尽了时限"，
        与排队/在跑/查不到那三种无关（那三种说的是厂商）。它也不计费，重跑这一步没有钱的代价。
        """
        if not self.wait_expired(step, window):
            return False
        facts = self.wait_facts(window, "", int((step or {}).get("poll_count") or 0), 0)
        text = local_wait_text(
            label,
            facts["waited_seconds"],
            facts["wait_limit_s"],
            self._attempts(step),
            facts["wait_limit_source"],
        )
        self._pause_watchdog(step_id, kind, text, facts, _LOCAL_WAIT_SUBCODE, resume_action="rerun_local")
        return True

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
            # 这一发是**新的**（没有任务号才会走到这里）：看门狗账本清零，别拿上一发的秒数判它。
            clear_wait_ledger(step)
            step["waiting_since"] = time.time()
            ttl_hours = route_result_ttl_hours(locks=self.locks)
            if ttl_hours:
                # 厂商那侧的保质期：超时文案要说"还能查多久"，靠的是这条包里的数字，不是 folklore。
                step["task_expires_at"] = time.time() + ttl_hours * 3600.0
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
        # ---- 看门狗状态（三处 while True 的第一处；见文件里「渲染看门狗」那段注释）----
        # 续跑的项目从 run_state 里的 waited_seconds 接着算：重启不等于"刚开始卡"。
        head = self.reload_step(step_id, kind)
        window = self.wait_window(head.get("waited_seconds") if head.get("remote_task_id") else 0.0)
        polls = int(head.get("poll_count") or 0) if head.get("remote_task_id") else 0
        throttles = int(head.get("throttle_count") or 0) if head.get("remote_task_id") else 0
        vendor_status = str(head.get("vendor_status") or "") if head.get("remote_task_id") else ""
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
            # 看门狗：这一发已经交过钱了，就不许再无限转圈。到点停牌，**任务号留着**。
            # 没任务号的那一支不归这里管：那是「提交失败」，由上面的 MAX_ATTEMPTS 阶梯处理，
            # 而那一支的纪律本来就是**不自动重发**（见 on_submit_error）。
            if step.get("remote_task_id") and (
                self.wait_expired(step, window) or polls >= WATCH_MAX_POLLS
            ):
                facts = self.record_wait(step_id, kind, window, vendor_status, polls, throttles)
                self.pause_for_wait_timeout(step_id, kind, step, facts, label)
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
            # 查询频率：包登记了 runtime.query_rps 才上闸（按 1/POLL_RPS_HEADROOM 用）。
            # 这一步在**发出去之前**等，所以等待的秒数天然计入观察窗——限流时不会白等两轮。
            self.poll_slot()
            try:
                current = poll(step["remote_task_id"])
                polls += 1
            except (OSError, RuntimeError) as error:
                polls += 1
                if is_throttle_error(error):
                    # 厂商在限流：退避、留痕，**不烧重试额度、不判失败**（总时限就是它的上限）。
                    throttles += 1
                    facts = self.record_wait(step_id, kind, window, vendor_status, polls, throttles,
                                             subcode=WATCH_SUBCODES["throttle"])
                    self.emit(
                        "厂商在限流（429/Throttling），退避后接着查同一发：第 %s 次退让，已等 %s 秒。"
                        "这是厂商在挡请求，不是你的片子有问题，也不会重新提交。"
                        % (throttles, _fmt_wait(facts["waited_seconds"])),
                        "reconnect",
                        step_id,
                        "running",
                        current=index,
                        total=group_total,
                    )
                    self.sleep(min(60, backoff_seconds(throttles)))
                    continue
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
            if status:
                vendor_status = status
            # 每次查询都把账目落盘：这一步"第几次查 / 已等多久 / 厂商什么状态"从此可查。
            self.record_wait(step_id, kind, window, vendor_status, polls, throttles)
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
                except GenerationBlocked:
                    # 结果门（成片秒数对账）拦下来的：不重连、不重试、也不再提交那一发。
                    raise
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
            # 状态没变也要出声：PENDING 期间一个字都不动，页面看起来就是死了。
            self.heartbeat(step_id, kind, window, label, phase, index, group_total, vendor_status, polls)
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
        window = None
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "join")
            if window is None:
                window = self.wait_window(step.get("waited_seconds") or 0.0)
            # 看门狗第二处：本机拼接的 while True 也受同一条总时限约束（这一步没有任务号）。
            if self.local_wait_expired(step_id, "join", "拼接成片", step, window):
                continue
            if _should_skip(step, path):
                self.mark_done(step_id, "join", relative, "")
                self.done_steps += 1
                self.emit("镜头已拼接", "join", step_id, "done")
                return path
            if self._attempts(step) >= MAX_ATTEMPTS and step.get("status") == "failed":
                self.pause_for_failure(step_id, "join", step.get("error") or "拼接失败")
                continue
            self.emit("正在拼接成片", "join", step_id, "running")
            # 拼接前这一格拿得到每一发的**实测**秒数（download 之后量出来的，见
            # ``accept_downloaded_clip``）。台账随分镜 id 落进 run_state，字幕与 P5 从此
            # 读真秒数；请求秒数同源，缺就是缺，不拿分镜值冒充实测值。
            measured = clip_seconds_map(self, clips)
            asked = requested_seconds_map(self, clips)
            ledger = clip_seconds_ledger(clips, measured, requested=asked)
            try:
                with self.lock:
                    state = self.load_locked()
                    step = state["steps"].get(step_id) or blank_step("join")
                    state["steps"][step_id] = step
                    step["attempts"] = self._attempts(step) + 1
                    step["status"] = "running"
                    step["kind"] = "join"
                    step["duration_ledger"] = ledger
                    state["current_step"] = step_id
                    state["phase"] = "join"
                    self.write_locked()
                rows = []
                join_clips(clips, path, self.joiner, self.aspect, measured=measured, report=rows)
                if rows:
                    # 去重之后真正进 concat 的那一份列表为准（同一路径不会拼两遍）。
                    with self.lock:
                        state = self.load_locked()
                        step = state["steps"].get(step_id) or blank_step("join")
                        state["steps"][step_id] = step
                        step["duration_ledger"] = rows[0]
                        self.write_locked()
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
        window = None
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "audio")
            if window is None:
                window = self.wait_window(step.get("waited_seconds") or 0.0)
            # 看门狗第三处：铺声轨同样不许无限转圈（旁白是千问同步接口，卡住就是卡在这）。
            if self.local_wait_expired(step_id, "audio", "铺声轨", step, window):
                continue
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
                    _assets, fresh_shots = collect_steps(fresh, locks=_read_locks_safe(self.work_dir) if getattr(self, "work_dir", None) else None)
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
        window = None
        while True:
            self.block_while_paused()
            step = self.reload_step(step_id, "subtitles")
            if window is None:
                window = self.wait_window(step.get("waited_seconds") or 0.0)
            # 第四处 while True（任务说的是三处：3083/3279/3375；字幕这条是同一形状的第四条，
            # 一起接上，否则"渲染态没有看门狗"在这一步仍然成立）。
            if self.local_wait_expired(step_id, "subtitles", "写字幕", step, window):
                continue
            if step.get("status") == "done":
                self.done_steps += 1
                self._mark_film_done()
                self.emit("成片已生成，可以下载", "done", step_id, "done", percent=100)
                return joined
            if self._attempts(step) >= MAX_ATTEMPTS and step.get("status") == "failed":
                self.pause_for_failure(step_id, "subtitles", step.get("error") or "写出字幕失败")
                continue
            shots = shots_for_subtitles(self.work_dir, shots, spec, locks=_read_locks_safe(self.work_dir))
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


def find_asset(spec, asset_id, fallback, locks=None):
    if spec:
        assets, _shots = collect_steps(spec, locks=locks)
        for item in assets:
            if item["id"] == asset_id:
                return item
    return fallback


def _read_locks_safe(work_dir):
    """读项目锁（拿不到就返回 {}）。

    为什么要包一层：`collect_steps` 缺身份时会把 45 秒钳成 30（实测事故 79e5e6284835），
    所以这些"重新读一遍 spec 再算"的路径**必须**带身份；而锁文件本身可能不存在
    （老项目、半路夹具），那种情况宁可走显式降级 + 一次性 warning，
    也不要在出片中途炸一个 NameError/ImportError。
    """
    try:
        from end.locks import read_locks

        return read_locks(work_dir) or {}
    except Exception:      # noqa: BLE001（读不到锁 = 显式降级，由配额那侧发一次性 warning）
        return {}


def find_shot(spec, shot_id, fallback, locks=None):
    shots = []
    if spec:
        _assets, shots = collect_steps(spec, locks=locks)
        for index, item in enumerate(shots):
            if item["id"] == shot_id:
                return item, shots, index
    if fallback:
        return fallback, [fallback], 0
    return None, [], 0


def shots_for_subtitles(work_dir, shots, spec=None, locks=None):
    """Burn the script currently on disk. Finished runs never reach this."""
    fresh = read_spec_file(work_dir, spec)
    if not fresh:
        return shots
    _assets, fresh_shots = collect_steps(fresh, locks=locks)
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

    project_locks = read_locks(work_dir) if work_dir else {}
    assets, shots = collect_steps(spec, locks=project_locks)
    from end.seam_ledger import seam_blocks_render

    blocked = seam_blocks_render(spec, shots, locks=project_locks)
    if blocked:
        raise RuntimeError(blocked)
    # P2 · A2：出片前把**模型交上来的划分**再过一遍四道门。没交切点、或本路线 decider=dp
    # 的老算法，都在这里原样放行（现行为不变）；采纳/兜底/返修/升级各按 outcome 分流。
    packing = adjudicate_packing(spec, work_dir or None, locks=project_locks)
    if packing.get("outcome") == "dp_fallback":
        log.warning("本次出片按 DP 兜底划分继续（留痕见 run_state.packing）：%s",
                    (packing.get("record") or {}).get("reason") or "")
    if packing_needs_storyboard(packing):
        # P2 · A4：升级不是失败，是退回 P3。停在这儿——图与片段一张都不发，
        # run_state.packing_escalate 里已经挂着「退回哪一段 + 哪一镜超了多少」那一条。
        raise packing_escalate_block(packing, work_dir=work_dir)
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
        locks=project_locks,
    )
    # 裁决随上下文带走：出片侧任何一处要复用「采纳后的划分」（含 DP 兜底那一份）都不必重算。
    ctx.packing_decision = {key: packing.get(key) for key in
                            ("outcome", "origin", "cuts", "seams", "groups", "units",
                             "record", "handoff", "pack_id")}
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
            current = find_asset(read_spec_file(ctx.work_dir, spec), asset_id, fallback,
                                  locks=_read_locks_safe(ctx.work_dir))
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
        # 这一发出镜带回的厂商尾帧（``output.last_frame_url``）先在 ``download`` 里落到这个
        # 盒子，出片完成后交给 ``_capture_finished_tail`` 当尾帧素材，不再本地抽帧。
        captured = {}

        def submit(key, shot_id=shot["id"], fallback=shot, index=index):
            fresh = read_spec_file(ctx.work_dir, spec)
            current, fresh_shots, shot_index = find_shot(fresh, shot_id, fallback,
                                                 locks=project_locks)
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
            # 提交截断要看这条路线：身份在这里算一次，交给 assemble_shot_media
            # （`effective_ref_image_cap` 内部 = min(包 limits.ref.image, MAX_SHOT_REFERENCES)）。
            from end.locks import route_pack_id as _route_pack_id

            submit_pack_id = _route_pack_id(locks=project_locks)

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

            # 衔接策略动态选择（docs/continuity-policy.md）：temporal/consistency 从 seam
            # 条目与镜头字段推导，caps 从提交路由推导，决策树返回 strategy/tail_seconds。
            written_mode = choose_video_mode(current, user_image_ids=user_ids)
            source = str(current.get("first_frame_source") or "")
            entry = _seam_entry_for(fresh, shot_id, shot_index)
            temporal = _continuity_temporal(current, entry)
            consistency = _continuity_consistency(current, entry, spoken)
            caps = continuity_caps(ctx.video_submit_mode)
            prev_exists = _clip_on_disk(previous)
            duration = float(current.get("duration") or 0)
            decision = choose_continuity(duration, prev_exists, temporal, consistency, caps)
            strategy = decision["strategy"]
            ref_tail_url = ""
            if strategy == "extend":
                ref_tail_url = _reference_video_tail(
                    ctx, current, previous, fresh, shot_id, shot_index,
                    tail_seconds=decision["tail_seconds"],
                )
                if not ref_tail_url:
                    # 拿不到尾段不阻断提交：退回无 extend 能力的次优策略（temporal→first_frame）。
                    decision = choose_continuity(
                        duration, prev_exists, temporal, consistency, dict(caps, extend=False)
                    )
                    strategy = decision["strategy"]
            if strategy == "reference_video":
                # 只参考不接续：策略本身已把关，跳过 seam 承接标志检查，尾 15s。
                ref_tail_url = _reference_video_tail(
                    ctx, current, previous, fresh, shot_id, shot_index,
                    tail_seconds=REFERENCE_VIDEO_TAIL_SECONDS, force=True,
                )

            continuity = ""
            tail_url = ""
            if strategy == "extend":
                mode = "reference"
                continuity = "extend"
                if list(current.get("images") or []):
                    _aspect, media = assemble_shot_media(current, "reference", url_for, "",
                                                       pack_id=submit_pack_id)
                else:
                    media = []
                media.append({"role": "reference_video", "url": ref_tail_url})
            elif strategy == "first_frame":
                mode = "first_frame"
                continuity = "first_frame"
                tail_url = _require_previous_tail(
                    ctx, current, previous_shot, previous,
                    unit_index=shot_index - 1 if shot_index else None,
                )
                if tail_url:
                    tail_url = get_image_store().refresh_url(tail_url) or tail_url
                effective = dict(current)
                effective["video_mode"] = "first_frame"
                effective["first_frame_source"] = "previous_tail"
                _aspect, media = assemble_shot_media(effective, "first_frame", url_for, tail_url,
                                                       pack_id=submit_pack_id)
            else:
                # reference_video / images-only：沿用镜头写定的 mode 与尾帧首帧路径。
                mode = written_mode
                use_tail = mode in ("first_frame", "first_last_frame") and source == "previous_tail"
                if use_tail:
                    tail_url = _require_previous_tail(
                        ctx, current, previous_shot, previous,
                        unit_index=shot_index - 1 if shot_index else None,
                    )
                    if tail_url:
                        tail_url = get_image_store().refresh_url(tail_url) or tail_url
                _aspect, media = assemble_shot_media(current, mode, url_for, tail_url,
                                                       pack_id=submit_pack_id)
                if ref_tail_url:
                    media.append({"role": "reference_video", "url": ref_tail_url})
            text = authorize_video_submit(
                ctx.work_dir,
                shot_id,
                bool(tail_url),
                user_image_ids=user_ids,
                template=ctx.template,
                soundtrack=ctx.soundtrack,
                brief=ctx.brief,
                project_id=ctx.project_id,
                continuity=continuity,
            )
            _remember_video_mode(ctx, shot_id, mode)
            # Only text-to-video accepts aspect_ratio. Image and reference follow the input image.
            if mode == "text" and not ctx.aspect:
                raise RuntimeError("没有锁定画幅，不能默认竖屏")
            ratio = ctx.aspect if mode == "text" else None
            # Shot media mode is text, frames, or reference. Parameter mode
            # is separate: a full render uses generate; a retouch rerun uses preview.
            ctx._check_stopped()
            # 提交前两道闸门（都只在这条链**真要发出去**的位置，因为这里拿得到最终 media）：
            # ① 时效：POST 不重试，地址过期就是白扔一发已计费的请求；签名能力在 end 进程，
            #    所以闸门必须在 RPC 之前，AI 侧那道在生产里拿不到 refresher（callable 过不去）。
            # ② 编号：厂商按**位置**记 图N/视频N/音频N，而提示词里的编号是稿面写的。
            #    看板那一次对账（board_shots）用的是它自己算的 media；这里用的是**真要发的那一份**，
            #    截断或重签之后若有分叉，只有这一处看得见。只记账，不重排、不改正文。
            media, ttl_report = freshen_media_entries(media)
            if ttl_report:
                log.warning("素材地址时效闸门（镜头 %s）：%s", shot_id, ttl_report)
            numbering = audit_reference_numbering(
                text, media, scope="镜头 %s" % shot_id, context="提交前对账",
                assets=(spec or {}).get("assets"),
                route=project_locks or (spec or {}).get("locks"))
            if numbering:
                _record_media_failures(spec, numbering)
                log.warning("参考素材编号与 media 分叉（%s）：%s", shot_id,
                            "；".join(str(item.line())[:120] for item in numbering[:2]))
            # 结果门的输入：这一发**请求**了几秒、真带出去几个参考素材。写在截断与重签之后，
            # 所以记的就是厂商看到的那一份；``captured`` 让同一轮 download 不必回读 run_state，
            # 落进 step 的 ``submit_profile`` 让断点续跑（``submit`` 不再走）也查得到。
            profile = submit_reference_profile(
                media=media, mode=mode, continuity=continuity, duration=current["duration"],
                planned=(current or {}).get("planned_duration")
                or planned_shot_seconds(fresh, shot_id, fallback.get("duration")))
            captured.update(profile)
            _remember_submit_profile(ctx, shot_id, profile)
            # **提交前**就把钳位拦下来。下载后那道对账是对的，但它发现得太晚：
            # 稿面 45 被压成 30 发出去、厂商给回 30、钱已经花了才发现"对不上稿"。
            # 这里 planned 与请求值都是刚算出来的现成数，没有任何理由花一发 45 秒的钱
            # 去证明同一个不等式。下载后那道门保留（它管"云端真给了几秒"，这里管不到）。
            guard_planned_vs_requested(current, project_locks, shot_id)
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
            # 厂商尾帧随这一发一起记下来：本地抽帧用的是它，不是 24h 之后就过期的厂商地址。
            captured["tail_frame"] = provider_tail_frame(task)
            # 结果门（**在上传之前**）：usage 落盘 + 实测秒数对账。没过就不上传、不记 done，
            # 也不重发——停在拼接之前等人改参数或换路线。
            accept_downloaded_clip(ctx, shot_id, task, path, captured)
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
        _capture_finished_tail(
            ctx, shot, clip_path,
            unit_index=index - 1,
            provider_tail=captured.get("tail_frame") or "",
        )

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
