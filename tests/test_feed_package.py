"""投喂稿包导出器（docs/feed-to-pro-workflow.md P1）：离线、tmp_path 合成最小项目。

覆盖三种 media_scope、结构校验失败路径、zip 内容清单与 schema 字段对齐。

    python3 -m pytest tests/test_feed_package.py
"""

import http.client
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from end.feed_package import FeedPackageError, build_feed_package
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "docs" / "schema" / "feed-package.schema.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "feed-package.manifest.json").read_text(encoding="utf-8"))

SPEC = {
    "title": "第001集｜测试",
    "script": (
        "# 第001集｜测试\n\n"
        "## EP001-SC01｜内·考场·日（0s - 10s）\n\n"
        "出场：林萧\n▲ 林萧盯着试卷。\n\n"
        "## EP001-SC02｜内·考场·日（10s - 14s）\n\n"
        "▲ 林萧答对了题目。\n"
    ),
    "assets": [
        {"id": "图1", "title": "林萧（角色）", "prompt": "#### 图1 · 林萧", "subject_kind": "character",
         "subject": "林萧", "view": "single", "references": [], "depends_on": ""},
        {"id": "图2", "title": "考场（母版）", "prompt": "#### 图2 · 考场", "subject_kind": "场景",
         "subject": "考场", "view": "single", "references": [], "depends_on": ""},
    ],
    "shots": [
        {"id": "S01", "duration": 5, "prompt": "全景，固定机位", "images": ["图1", "图2"],
         "dialogue": "林萧（OS）：完了！", "narration": "无"},
        {"id": "S02", "duration": 5, "prompt": "特写，推进", "images": ["图1"],
         "dialogue": "无", "narration": "无"},
        {"id": "S03", "duration": 4, "prompt": "中景，平视", "images": ["图1"],
         "dialogue": "无", "narration": "无"},
    ],
}

FEED = "\n".join((
    "## 【封装单元 1/2】",
    "duration: 10",
    "资产：图1，图2",
    "总体描述:",
    "考场里林萧觉醒金手指。",
    "参考素材引用:",
    "图1（林萧外貌服装）、图2（考场场景）",
    "分镜:",
    "分镜1（00:00.000-00:05.000）：",
    "全景。林萧盯着试卷。",
    "分镜2（00:05.000-00:10.000）：",
    "特写。林萧额头冒汗。",
    "台词:",
    "林萧说：\"林萧（OS）：完了！\"",
    "画外音：\"系统（VO）：已激活。\"",
    "钩子：冲突前置",
    "音效 / BGM:",
    "心跳声",
    "风格 / 情绪:",
    "画面风格：国漫3D",
    "负向清单:",
    "不要字幕、不要水印、不要复杂文字",
    "",
    "## 【封装单元 2/2】",
    "duration: 4",
    "资产：图1",
    "总体描述:",
    "林萧答对题目。",
    "分镜:",
    "分镜1（00:00.000-00:04.000）：",
    "中景。林萧挥毫。",
    "台词:",
    "无",
    "音效 / BGM:",
    "欢呼声",
    "风格 / 情绪:",
    "画面风格：国漫3D",
    "负向清单:",
    "不要字幕、不要水印、不要复杂文字",
    "",
))

SEAMS = {
    "seam_ledger": {
        "entries": [
            {"shot_id": "封装单元 1/2", "prev_id": "", "video_mode": "reference",
             "first_frame_source": "none", "end_image": "", "scene_relation": "opening",
             "action_continuous": False, "plot_continuous": False, "transition": ""},
            {"shot_id": "封装单元 2/2", "prev_id": "封装单元 1/2", "video_mode": "reference",
             "first_frame_source": "none", "end_image": "", "scene_relation": "same_scene",
             "action_continuous": False, "plot_continuous": False, "transition": ""},
        ]
    }
}

LOCKS = {"aspect": "9:16", "style": "国漫3D", "track": "1"}


@pytest.fixture(scope="module", autouse=True)
def _offline():
    from tests.offline_guard import install, uninstall

    install()
    yield
    uninstall()


def make_project(tmp_path):
    folder = tmp_path / "abc123def456"
    (folder / "_内部_").mkdir(parents=True)
    (folder / "outputs" / "images").mkdir(parents=True)
    (folder / "outputs" / "clips").mkdir(parents=True)
    (folder / "spec.json").write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")
    (folder / "_内部_" / "feed.md").write_text(FEED, encoding="utf-8")
    (folder / "_内部_" / "分镜衔接.json").write_text(json.dumps(SEAMS, ensure_ascii=False), encoding="utf-8")
    (folder / "locks.json").write_text(json.dumps(LOCKS, ensure_ascii=False), encoding="utf-8")
    (folder / "outputs" / "images" / "图1.png").write_bytes(b"\x89PNG-fake-1")
    (folder / "outputs" / "images" / "图2.png").write_bytes(b"\x89PNG-fake-2")
    # 出片命名：单元 1 的 step_id 是同序号分镜 S01（render_loop output_paths）。
    (folder / "outputs" / "clips" / "S01.mp4").write_bytes(b"fake-clip-1")
    (folder / "outputs" / "joined.mp4").write_bytes(b"fake-final")
    (folder / "outputs" / "字幕.ass").write_text("[Script Info]\n", encoding="utf-8")
    return folder


def build_manifest(folder, scope="images-only"):
    path = build_feed_package(folder, scope)
    assert path == folder / "feed-package.zip"
    with zipfile.ZipFile(path) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        files = {name: bundle.read(name) for name in bundle.namelist()}
    return manifest, list(files), files


def test_images_only_default(tmp_path):
    folder = make_project(tmp_path)
    manifest, names, files = build_manifest(folder)
    assert set(names) == {"manifest.json", "media/assets/图1.png", "media/assets/图2.png"}
    assert files["media/assets/图1.png"] == b"\x89PNG-fake-1"
    assert manifest["schema"] == "aivideo-feed-package"
    assert manifest["version"] == 1
    assert manifest["project"]["id"] == folder.name
    assert manifest["project"]["title"] == "第001集｜测试"
    assert manifest["locks"] == {"aspect": "9:16", "style": "国漫3D", "track": "1", "readonly": True}
    assert [scene["id"] for scene in manifest["script"]["scenes"]] == ["SC01", "SC02"]
    assert manifest["assets"][1]["kind"] == "location"  # subject_kind 别名归一
    assert manifest["assets"][0]["media"] == {"file": "media/assets/图1.png"}
    units = manifest["units"]
    assert [unit["id"] for unit in units] == ["U1", "U2"]
    assert units[0]["assetIds"] == ["图1", "图2"]
    assert units[0]["shotIds"] == ["S01", "S02"]
    assert units[1]["shotIds"] == ["S03"]
    assert units[0]["dialogue"] == ["林萧（OS）：完了！"]
    assert units[0]["narration"] == ["系统（VO）：已激活。"]
    assert units[0]["hook"] == "冲突前置"
    assert units[0]["style"] == "国漫3D"
    assert units[0]["sceneId"] == "SC01"
    assert units[1]["sceneId"] == "SC02"
    assert all(unit["media"] is None and unit["status"] == "pending" for unit in units)
    shots = {shot["id"]: shot for shot in manifest["shots"]}
    assert shots["S01"]["unitId"] == "U1"
    assert shots["S01"]["timecode"] == "00:00.000-00:05.000"
    assert shots["S02"]["timecode"] == "00:05.000-00:10.000"
    assert shots["S03"]["unitId"] == "U2"
    assert shots["S03"]["timecode"] == "00:00.000-00:04.000"
    assert manifest["seams"] == [
        {"from": "", "to": "U1", "videoMode": "reference", "firstFrameSource": "none",
         "endImage": "", "sceneRelation": "opening", "actionContinuous": False,
         "plotContinuous": False, "transition": ""},
        {"from": "U1", "to": "U2", "videoMode": "reference", "firstFrameSource": "none",
         "endImage": "", "sceneRelation": "same_scene", "actionContinuous": False,
         "plotContinuous": False, "transition": ""},
    ]
    assert manifest["outputs"] == {"final": None, "subtitles": None}


def test_with_clips(tmp_path):
    folder = make_project(tmp_path)
    manifest, names, files = build_manifest(folder, "with-clips")
    assert set(names) == {
        "manifest.json", "media/assets/图1.png", "media/assets/图2.png", "media/units/U1.mp4",
    }
    assert files["media/units/U1.mp4"] == b"fake-clip-1"
    assert manifest["units"][0]["media"] == {"file": "media/units/U1.mp4"}
    assert manifest["units"][0]["status"] == "done"
    assert manifest["units"][1]["media"] is None  # 没有 clips/S02.mp4
    assert manifest["units"][1]["status"] == "pending"
    assert manifest["outputs"] == {"final": None, "subtitles": None}


def test_full(tmp_path):
    folder = make_project(tmp_path)
    manifest, names, files = build_manifest(folder, "full")
    assert set(names) == {
        "manifest.json", "media/assets/图1.png", "media/assets/图2.png",
        "media/units/U1.mp4", "media/final.mp4", "media/subtitles.ass",
    }
    assert files["media/final.mp4"] == b"fake-final"
    assert manifest["outputs"] == {
        "final": {"file": "media/final.mp4"},
        "subtitles": {"file": "media/subtitles.ass"},
    }


def test_manifest_fields_align_schema_and_fixture():
    folder_keys = set(SCHEMA["properties"])
    assert set(FIXTURE) == folder_keys
    defs = SCHEMA["$defs"]
    for key, def_name in (("assets", "asset"), ("shots", "shot"), ("units", "unit")):
        item_schema = defs[def_name]
        assert item_schema["additionalProperties"] is False
        for item in FIXTURE[key]:
            assert set(item) <= set(item_schema["properties"]), key
            assert set(item_schema["required"]) <= set(item), key
    assert set(defs["scene"]["properties"]) == {"id", "heading", "text"}
    assert set(FIXTURE["script"]["scenes"][0]) == {"id", "heading", "text"}


def test_generated_manifest_keys_align_schema(tmp_path):
    folder = make_project(tmp_path)
    manifest, _names, _files = build_manifest(folder, "full")
    assert set(manifest) == set(SCHEMA["properties"])
    defs = SCHEMA["$defs"]
    for key, def_name in (("assets", "asset"), ("shots", "shot"), ("units", "unit")):
        item_schema = defs[def_name]
        for item in manifest[key]:
            assert set(item) <= set(item_schema["properties"]), key
            assert set(item_schema["required"]) <= set(item), key
    for scene in manifest["script"]["scenes"]:
        assert set(scene) == {"id", "heading", "text"}
    for seam in manifest["seams"]:
        assert set(defs["seam"]["required"]) <= set(seam)


def test_packing_groups_match_render_slices(tmp_path):
    # 时长 [20,10,10] 走 group_shot_durations 封装分组（与出片一致），不是贪心兜底。
    folder = make_project(tmp_path)
    spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
    for shot, seconds in zip(spec["shots"], (20, 10, 10)):
        shot["duration"] = seconds
    (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    feed = FEED.replace("duration: 10", "duration: 30").replace("duration: 4", "duration: 10")
    (folder / "_内部_" / "feed.md").write_text(feed, encoding="utf-8")
    manifest, _names, _files = build_manifest(folder)
    # group_shot_durations([20,10,10]) = [[20],[10,10]]（与出片封装同一 DP）。
    assert manifest["units"][0]["shotIds"] == ["S01"]
    assert manifest["units"][1]["shotIds"] == ["S02", "S03"]
    assert manifest["units"][0]["duration"] == 30
    assert manifest["units"][1]["duration"] == 10
    shots = {shot["id"]: shot for shot in manifest["shots"]}
    assert shots["S02"]["timecode"] == "00:00.000-00:10.000"
    assert shots["S03"]["timecode"] == "00:10.000-00:20.000"


def test_bad_scope_rejected(tmp_path):
    folder = make_project(tmp_path)
    with pytest.raises(FeedPackageError):
        build_feed_package(folder, "everything")


def test_unsafe_id_rejected(tmp_path):
    folder = make_project(tmp_path)
    spec_path = folder / "spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["assets"][0]["id"] = "../evil"
    spec_path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FeedPackageError):
        build_feed_package(folder)


def test_missing_feed_rejected(tmp_path):
    folder = make_project(tmp_path)
    (folder / "_内部_" / "feed.md").unlink()
    with pytest.raises(FeedPackageError):
        build_feed_package(folder)


def test_unit_unknown_asset_rejected(tmp_path):
    folder = make_project(tmp_path)
    feed_path = folder / "_内部_" / "feed.md"
    feed_path.write_text(FEED.replace("资产：图1，图2", "资产：图1，图9"), encoding="utf-8")
    with pytest.raises(FeedPackageError, match="图9"):
        build_feed_package(folder)


def test_shot_unknown_asset_rejected(tmp_path):
    folder = make_project(tmp_path)
    spec = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
    spec["shots"][0]["images"].append("图9")
    (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FeedPackageError, match="图9"):
        build_feed_package(folder)


def test_broken_seam_chain_rejected(tmp_path):
    folder = make_project(tmp_path)
    seams = json.loads((folder / "_内部_" / "分镜衔接.json").read_text(encoding="utf-8"))
    seams["seam_ledger"]["entries"][1]["prev_id"] = ""
    (folder / "_内部_" / "分镜衔接.json").write_text(json.dumps(seams, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FeedPackageError, match="链"):
        build_feed_package(folder)


def test_missing_seam_entry_rejected(tmp_path):
    folder = make_project(tmp_path)
    seams = json.loads((folder / "_内部_" / "分镜衔接.json").read_text(encoding="utf-8"))
    seams["seam_ledger"]["entries"].pop()
    (folder / "_内部_" / "分镜衔接.json").write_text(json.dumps(seams, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FeedPackageError, match="缺少分镜衔接"):
        build_feed_package(folder)


def test_rpc_registered_with_owner_gate():
    from end import server

    entry = server.METHODS["feed.package"]
    assert entry["audience"] == "user"
    assert entry["owner_param"] == "projectId"
    assert entry["track"] is True


class FeedPackageRouteTest(unittest.TestCase):
    """下载复用 /media/ 受鉴权路由（回环测试服务器，沿用 test_media_range 模式）。"""

    def setUp(self):
        import end.db as db
        from end.server import Handler

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "media.db"
        db._CONN = None
        db.DATA.mkdir()
        self.pid = "b22e0de00002"
        db.write_project({
            "id": self.pid, "brief": "测试", "title": "测试", "status": "done",
            "stage": "完成", "script": "剧本", "messages": [], "progress": {},
            "video_file": "", "created_at": "2026-01-01T00:00:00+08:00",
        })
        self.folder = db.project_dir(self.pid)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        import end.db as db

        self.httpd.shutdown()
        self.httpd.server_close()
        db.DATA, db.DB_PATH, db._CONN = self._old
        self.tmp.cleanup()

    def _get(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/media/projects/%s/feed-package" % self.pid)
        response = conn.getresponse()
        status, headers, body = response.status, dict(response.getheaders()), response.read()
        conn.close()
        return status, headers, body

    def test_zip_download_is_attachment(self):
        (self.folder / "feed-package.zip").write_bytes(b"PK-fake")
        status, headers, body = self._get()
        self.assertEqual(status, 200)
        self.assertEqual(body, b"PK-fake")
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertIn("attachment", headers["Content-Disposition"])

    def test_public_view_feed_ready_follows_feed_file(self):
        import end.db as db
        from end import server

        project = db.read_project(self.pid)
        self.assertFalse(server.public_view(project)["feed_ready"])
        (self.folder / "_内部_").mkdir(exist_ok=True)
        (self.folder / "_内部_" / "feed.md").write_text("## 【封装单元 1/1】\n", encoding="utf-8")
        self.assertTrue(server.public_view(project)["feed_ready"])

    def test_cors_only_for_whitelisted_pro_origin(self):
        (self.folder / "feed-package.zip").write_bytes(b"PK-fake")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/media/projects/%s/feed-package" % self.pid,
                     headers={"Origin": "http://127.0.0.1:3000"})
        response = conn.getresponse()
        headers = dict(response.getheaders())
        response.read()
        conn.close()
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1:3000")
        self.assertEqual(headers.get("Access-Control-Allow-Credentials"), "true")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/media/projects/%s/feed-package" % self.pid,
                     headers={"Origin": "http://evil.example"})
        response = conn.getresponse()
        headers = dict(response.getheaders())
        response.read()
        conn.close()
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_missing_zip_is_404(self):
        status, _headers, _body = self._get()
        self.assertEqual(status, 404)

    def test_require_mode_without_session_is_401(self):
        from end import server

        (self.folder / "feed-package.zip").write_bytes(b"PK-fake")
        with patch.object(server, "_auth_active", return_value=True), patch.object(
            server, "auth_mode", return_value="require"
        ):
            status, _headers, _body = self._get()
        self.assertEqual(status, 401)
