# -*- coding: utf-8 -*-
"""案例 5685c555d477 · 路线身份丢失 → 时长钳位错误（docs/reviews/case-5685c555d477-…md §1-§6）。

现象：route_pack=happywan-45 的项目分镜写 2 秒，提交却按 4 秒发出（提交前被我们自己钳位）。
根因有两层：① 提交链路的 collect_steps 调用点丢 locks → clip_limit 落回默认包（30）；
② 旧钳位分支的下界一律 MIN_SECONDS=4，无视 happywan-45 包窗 [2,45] 允许 2 秒。

本文件钉五件事（全程离线，pytest 风格）：

    ① 各修复调用点的 collect_steps 真能拿到 locks/路线身份（间谍断言）；
    ② happywan-45 锁（model=h3、route=happywan-45、duration_seconds=2）：
       分镜 2 秒 → 提交 2 秒，不被钳成 4（旧下界）或 30（默认包上界）；
       整条 run_local_pipeline 真发出去的 duration 也是 2；
    ③ 无锁回落路径行为明确：report=list → 只报 Failure、不改数；
       不传 report 的旧口径（4 秒下界 / 默认包上界）原样保留（兼容面）；
    ④ 越窗**上界**钳位不被本次修复放开（test_accept_duration 钉着的旧账）；
    ⑤ clip_limit 本身的判据语义一格未动（pack id → 45，无身份 → 30）。

跑法（仓库根）：
    python3 -m pytest tests/test_case_route_identity.py -q
"""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from end import comfy_loop as comfy
from end import image_node, rerun, revise
from end import script_review as sr
from end.locks import clip_limit, write_locks
from end.render_loop import find_shot, load_run_state
from end.workflow_from_spec import collect_steps

# 案例项目的锁形状：旧锁值 h3 还在，路线身份已选 happywan-45，总时长锁 2 秒
# （2 秒本身是 §9 的 mm:ss 误读产物，归另一条修复；本文件只钉「锁写 2 就发 2」）。
LOCKS_STR = {"model": "h3", "route": "happywan-45", "duration_seconds": 2}
LOCKS_DICT = {"model": "h3", "route": {"pack": "happywan-45"}, "duration_seconds": 2}

MP4_HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 96
FEED_UNIT = "## 【封装单元 1/1】\nduration: 2\n总体描述:\n窑坊夜色\n"


@pytest.fixture(scope="module", autouse=True)
def _offline():
    from tests.offline_guard import install, uninstall

    install()
    yield
    uninstall()


def _spec(seconds=2, feed=False):
    spec = {
        "title": "EP001-SC01｜内·窑坊·夜",
        "aspect_ratio": "9:16",
        "assets": [{"id": "A1", "title": "人物", "prompt": "一个人站在窑坊里"}],
        "shots": [{"id": "S01", "duration": seconds, "prompt": "她转身离开", "images": ["A1"]}],
    }
    if feed:
        spec["feed"] = FEED_UNIT
    return spec


def _spy_collect(monkeypatch, module):
    """把模块里的 collect_steps 换成记录 kwargs 的间谍（真身照跑）。"""
    real = module.collect_steps
    seen = []

    def spy(spec, locks=None, report=None, stale_notes=None):
        seen.append({"locks": locks, "report": report})
        return real(spec, locks=locks, report=report, stale_notes=stale_notes)

    monkeypatch.setattr(module, "collect_steps", spy)
    return seen


def _route_of(locks):
    route = (locks or {}).get("route")
    if isinstance(route, dict):
        return route.get("pack")
    return route


# ---------------------------------------------------------------- ⑤ clip_limit 判据未动
def test_clip_limit_semantics_untouched():
    assert clip_limit("happywan-45") == 45          # P3：pack id 经 pack_index 直认
    assert clip_limit(locks=LOCKS_STR) == 45
    assert clip_limit(locks=LOCKS_DICT) == 45
    assert clip_limit() == 30                       # 无身份 → 默认包（诊断文案里的那个数）
    assert clip_limit(model="h3") == 30             # 旧锁值经 alias_of → wan3-30


# ---------------------------------------------------------------- ② 分镜 2 秒 → 提交 2 秒
@pytest.mark.parametrize("locks", [LOCKS_STR, LOCKS_DICT], ids=["route-str", "route-dict"])
def test_storyboard_two_seconds_stays_two(locks):
    _assets, shots = collect_steps(_spec(2), locks=locks)
    assert shots[0]["duration"] == 2, "2 秒被钳成 %s" % shots[0]["duration"]
    assert shots[0]["duration"] not in (4, 30)


@pytest.mark.parametrize("locks", [LOCKS_STR, LOCKS_DICT], ids=["route-str", "route-dict"])
def test_feed_unit_two_seconds_stays_two(locks):
    _assets, shots = collect_steps(_spec(2, feed=True), locks=locks)
    assert shots[0]["duration"] == 2
    assert shots[0]["planned_duration"] == 2        # 稿面值与请求值同源，对账不再报 clamped


def test_report_mode_keeps_value_with_identity():
    report = []
    _assets, shots = collect_steps(_spec(2), locks=LOCKS_STR, report=report)
    assert shots[0]["duration"] == 2                # strict：窗内原样，越窗也只报不压


def test_find_shot_reread_keeps_two_seconds():
    """render_loop 提交前重读 spec 的那一步（find_shot）同样不许把 2 抬成 4。"""
    current, _shots, _index = find_shot(_spec(2, feed=True), "S01", None, locks=LOCKS_STR)
    assert current["duration"] == 2


# ---------------------------------------------------------------- ③ 无锁回落：只报不静默错钳
def test_no_lock_report_path_reports_and_keeps_value():
    report = []
    _assets, shots = collect_steps(_spec(2), locks=None, report=report)
    assert shots[0]["duration"] == 2, "无锁 + report 也不许静默改数"
    assert report, "越窗必须留下结构化失败，不能无声"
    assert report[0].code == "EXT-PACK-01"
    assert report[0].owner in ("storyboard", "feed")


def test_no_lock_legacy_fallback_is_explicit():
    """不传 report 的旧口径原样保留（兼容面，test_p2_clamp / test_render_loop 钉着）。"""
    _assets, shots = collect_steps(_spec(2))
    assert shots[0]["duration"] == 4                # 旧下界 MIN_SECONDS，明写在此不是暗钳
    _assets, shots = collect_steps(_spec(45))
    assert shots[0]["duration"] == 30               # 无身份 → 默认包上界
    _assets, shots = collect_steps(_spec(2), locks={"model": "h3"})
    assert shots[0]["duration"] == 4                # 旧锁值（无显式路线）保持旧口径


# ---------------------------------------------------------------- ④ 越窗上界钳位不放开
def test_over_window_upper_clamp_preserved():
    _assets, shots = collect_steps(_spec(45), locks={"route": {"pack": "wan3-30"}})
    assert shots[0]["duration"] == 30               # test_accept_duration 钉着的判定
    _assets, shots = collect_steps(_spec(45), locks={"route": {"pack": "happywan-45"}})
    assert shots[0]["duration"] == 45               # 窗内一律不动


# ---------------------------------------------------------------- ① 各修复调用点拿到身份
def test_comfy_loop_reads_project_locks(tmp_path, monkeypatch):
    """comfy_loop.run_cloud_pipeline：从项目目录读锁传进 collect_steps（候选丢失点修复）。"""
    write_locks(tmp_path, LOCKS_STR)
    seen = _spy_collect(monkeypatch, comfy)
    accepted = []

    class _FakeLoop(comfy.CloudLoop):
        def run_job(self, workflow_path, label, timeout=1):
            stem = Path(workflow_path).name.rsplit(".json", 1)[0]
            suffix = ".png" if stem.startswith("workflow0") else ".mp4"
            target = self.workflow_dir / (stem + suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(MP4_HEAD)
            return [{"path": str(target)}]

    def fake_accept(loop, shot, path, spec=None):
        accepted.append(dict(shot))
        return {"actual": 2.042, "status": "ok"}

    joined = []
    stack = [
        patch.object(comfy, "CloudLoop", _FakeLoop),
        patch.object(comfy, "accept_clip_duration", fake_accept),
        patch.object(comfy, "_join_clips",
                     lambda loop, clips: (joined.append(list(clips)), Path("joined.mp4"))[1]),
        patch.object(comfy, "_comfy_bin", lambda: "comfy"),
        patch.object(comfy, "_require_cloud_login", lambda *a, **k: None),
        patch.object(comfy.CloudLoop, "upload_files", lambda self, paths: {}),
        patch.object(comfy.CloudLoop, "ensure_login", lambda self: None),
        patch.object(comfy.CloudLoop, "wait_gap", lambda self, seconds, reason: None),
    ]
    for item in stack:
        item.start()
    try:
        result = comfy.run_cloud_pipeline(_spec(2), tmp_path)
    finally:
        for item in stack:
            item.stop()
    assert seen and _route_of(seen[0]["locks"]) == "happywan-45"
    assert accepted and accepted[0]["duration"] == 2, "云提交链把 2 秒钳成了 %s" % accepted[0]["duration"]
    assert result["clip_seconds"] == {"S01": 2.042}
    assert len(joined) == 1


def test_comfy_loop_missing_locks_degrades_explicitly(tmp_path, monkeypatch):
    """锁文件缺失（老项目/半路夹具）：显式降级走旧口径，不在出片中途炸。"""
    seen = _spy_collect(monkeypatch, comfy)
    accepted = []

    class _FakeLoop(comfy.CloudLoop):
        def run_job(self, workflow_path, label, timeout=1):
            stem = Path(workflow_path).name.rsplit(".json", 1)[0]
            suffix = ".png" if stem.startswith("workflow0") else ".mp4"
            target = self.workflow_dir / (stem + suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(MP4_HEAD)
            return [{"path": str(target)}]

    def fake_accept(loop, shot, path, spec=None):
        accepted.append(dict(shot))
        return {"actual": 4.042, "status": "ok"}

    stack = [
        patch.object(comfy, "CloudLoop", _FakeLoop),
        patch.object(comfy, "accept_clip_duration", fake_accept),
        patch.object(comfy, "_join_clips", lambda loop, clips: Path("joined.mp4")),
        patch.object(comfy, "_comfy_bin", lambda: "comfy"),
        patch.object(comfy, "_require_cloud_login", lambda *a, **k: None),
        patch.object(comfy.CloudLoop, "upload_files", lambda self, paths: {}),
        patch.object(comfy.CloudLoop, "ensure_login", lambda self: None),
        patch.object(comfy.CloudLoop, "wait_gap", lambda self, seconds, reason: None),
    ]
    for item in stack:
        item.start()
    try:
        comfy.run_cloud_pipeline(_spec(2), tmp_path)
    finally:
        for item in stack:
            item.stop()
    assert seen and not _route_of(seen[0]["locks"])   # 读不到锁 = 没有路线身份，不猜
    assert accepted[0]["duration"] == 4               # 回落旧口径（明写，不是暗钳）


def test_image_node_passes_locks(monkeypatch):
    seen = _spy_collect(monkeypatch, image_node)
    nodes = image_node.video_nodes(_spec(2), locks=LOCKS_STR)
    assert any(node["id"] == "S01" for node in nodes)
    assert seen and _route_of(seen[0]["locks"]) == "happywan-45"


def test_rerun_call_sites_pass_locks(monkeypatch):
    seen = _spy_collect(monkeypatch, rerun)
    steps = rerun.steps_to_invalidate(_spec(2), "storyboard", locks=LOCKS_STR)
    assert ("S01", "video") in steps
    assert _route_of(seen[-1]["locks"]) == "happywan-45"

    seen.clear()
    rerun._require_text(_spec(2), "shot", "S01", locks=LOCKS_STR)
    assert _route_of(seen[-1]["locks"]) == "happywan-45"

    seen.clear()
    updated = rerun.apply_saved_content(
        _spec(2), {"shots": [{"id": "S01", "prompt": "新正文"}]}, locks=LOCKS_STR)
    assert updated["shots"][0]["prompt"] == "新正文"
    assert _route_of(seen[-1]["locks"]) == "happywan-45"


def test_revise_call_sites_pass_locks(monkeypatch):
    seen = _spy_collect(monkeypatch, revise)
    text = revise._require_current(_spec(2), "shot", "S01", locks=LOCKS_STR)
    assert text == "她转身离开"
    assert _route_of(seen[-1]["locks"]) == "happywan-45"

    seen.clear()
    monkeypatch.setattr(revise, "run_block_call", lambda *a, **k: "新提示词")
    new_text, previs = revise.generate_revision("shot", _spec(2), "S01", "改一下", "qwen",
                                                locks=LOCKS_STR)
    assert new_text == "新提示词"
    assert _route_of(seen[-1]["locks"]) == "happywan-45"


def test_script_review_generation_bundle_passes_locks(monkeypatch):
    """script_review._assets_shots 是函数内 import，间谍打在真源上。"""
    import end.workflow_from_spec as wfs

    real = wfs.collect_steps
    seen = []

    def spy(spec, locks=None, report=None, stale_notes=None):
        seen.append(locks)
        return real(spec, locks=locks, report=report, stale_notes=stale_notes)

    monkeypatch.setattr(wfs, "collect_steps", spy)
    items, _manuscript = sr.generation_bundle(_spec(2), locks=LOCKS_STR)
    assert items
    assert seen and _route_of(seen[0]) == "happywan-45"


def test_script_review_folder_entries_read_locks(tmp_path, monkeypatch):
    """带 folder 的审查入口自己读锁：server/render_loop 调用方一个字不改也拿到身份。"""
    write_locks(tmp_path, LOCKS_STR)
    spec = _spec(2)
    (tmp_path / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    seen = []
    real = sr.generation_bundle

    def spy(spec, template=None, soundtrack="off", user_ids_for=None, locks=None):
        seen.append(locks)
        return real(spec, template, soundtrack, user_ids_for, locks=locks)

    monkeypatch.setattr(sr, "generation_bundle", spy)
    record = sr.record_generation_technical(tmp_path, spec)
    assert record["prompt_hashes"]
    assert seen and _route_of(seen[-1]) == "happywan-45"

    seen.clear()
    monkeypatch.setattr(sr, "downstream_allowed", lambda folder, spec=None, brief="": (True, ""))
    assert sr.technical_generation_block(tmp_path, spec) is None
    assert seen and _route_of(seen[-1]) == "happywan-45"


def test_authorize_video_submit_same_identity_as_snapshot(tmp_path, monkeypatch):
    """提交授权门与快照侧同口径：两侧都带路线身份，提示词哈希对得上（不误拦）。"""
    import end.workflow_from_spec as wfs

    write_locks(tmp_path, LOCKS_STR)
    spec = _spec(2)
    (tmp_path / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    sr.record_generation_technical(tmp_path, spec)

    real = wfs.collect_steps
    seen = []

    def spy(spec, locks=None, report=None, stale_notes=None):
        seen.append(locks)
        return real(spec, locks=locks, report=report, stale_notes=stale_notes)

    monkeypatch.setattr(wfs, "collect_steps", spy)
    text = sr.authorize_video_submit(tmp_path, "S01", False)
    assert str(text or "").strip()
    assert seen and all(_route_of(locks) == "happywan-45" for locks in seen)


# ---------------------------------------------------------------- ② 整条生产提交链：真发 2 秒
def test_local_pipeline_submits_storyboard_seconds(tmp_path, monkeypatch):
    """server._execute_render 走的 run_local_pipeline：分镜 2 秒 → cr.submit_video(duration=2)。"""
    from tests.test_render_loop import FakeCR, FakeICreat, _noop_sleep, run_local_pipeline

    monkeypatch.setenv("AIVIDEO_PUBLIC_BASE", "http://203.0.113.10:8787")
    monkeypatch.setenv("AIVIDEO_IMAGE_STORE", "local")
    write_locks(tmp_path, dict(LOCKS_STR, aspect="9:16"))

    class CR(FakeCR):
        def download_video(self, task, dest, timeout=300):
            path = Path(dest)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(MP4_HEAD)
            return path

    cr = CR()

    def fake_join(clips, target, joiner=None, aspect="", measured=None, report=None):
        Path(target).write_bytes(b"joined")

    with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
            patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 2.042), \
            patch("end.render_loop.join_clips", fake_join):
        result = run_local_pipeline(_spec(2), tmp_path, icreat=FakeICreat(), cr=cr,
                                    sleeper=_noop_sleep)
    assert cr.submits[0]["duration"] == 2, "生产提交链把 2 秒发成了 %s" % cr.submits[0]["duration"]
    assert result["video_file"] == "joined.mp4"
    state = load_run_state(tmp_path)
    step = state["steps"]["S01"]
    assert step["duration_check"]["status"] == "ok"      # 计划=请求=2，对账不再报 clamped
    assert step["submit_profile"]["planned"] == 2.0
    assert step["submit_profile"]["duration"] == 2.0
    assert not state.get("paused")
