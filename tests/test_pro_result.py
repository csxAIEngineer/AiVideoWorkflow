"""Pro 结果自动回传 POST /pro/result（docs/pro-result-return.md §1/§2）。

回环测试服务器（沿用 test_feed_package 的 FeedPackageRouteTest 模式）+ tmp_path
合成项目，全程离线：不碰模型、不碰付费生成。

    .venv-test/bin/python -m pytest tests/test_pro_result.py
"""

import base64
import contextlib
import http.client
import io
import json
import os
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from end import server
from tests.test_feed_package import FEED, LOCKS, SPEC

SECRET = "test-pro-result-secret"
PUBLIC_BASE = "http://203.0.113.10:8787"
PID = "b22e0de00002"
CLIP = b"\x00\x00\x00\x18ftypmp42fake-clip"


@pytest.fixture(scope="module", autouse=True)
def _offline():
    from tests.offline_guard import install, uninstall

    install()
    yield
    uninstall()


def big_png():
    """A png whose IHDR claims 300x300: above the 240px floor, so no ffmpeg."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", 300, 300)
        + b"\x00" * 9
    )


class ProResultRouteTest(unittest.TestCase):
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
        self._env = patch.dict(
            os.environ,
            {
                "AIVIDEO_INTROSPECT_TOKEN": SECRET,
                "AIVIDEO_PUBLIC_BASE": PUBLIC_BASE,
                "AIVIDEO_IMAGE_STORE": "local",
            },
        )
        self._env.start()
        db.write_project({
            "id": PID, "brief": "测试", "title": "测试", "status": "rendering",
            "stage": "出片", "script": "剧本", "messages": [], "progress": {},
            "video_file": "", "created_at": "2026-01-01T00:00:00+08:00",
        })
        self.folder = db.project_dir(PID)
        (self.folder / "_内部_").mkdir(parents=True)
        (self.folder / "outputs" / "images").mkdir(parents=True)
        (self.folder / "outputs" / "clips").mkdir(parents=True)
        (self.folder / "spec.json").write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")
        (self.folder / "_内部_" / "feed.md").write_text(FEED, encoding="utf-8")
        (self.folder / "locks.json").write_text(json.dumps(LOCKS, ensure_ascii=False), encoding="utf-8")
        self.write_state({
            "phase": "render",
            "steps": {
                "S01": {"kind": "video", "status": "running", "remote_task_id": "t1",
                        "poll_url": "", "output_file": "", "public_url": "", "error": "旧错误"},
            },
        })
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        import end.db as db

        self.httpd.shutdown()
        self.httpd.server_close()
        self._env.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    # --- helpers -----------------------------------------------------------

    @contextlib.contextmanager
    def _pg_ownership(self, owner):
        """模拟 PG 后端有 owner 列：项目行仍留在 SQLite（本端点只读 owner）。"""
        with patch("end.pg_store.enabled", return_value=True), patch(
            "end.db._pg", return_value=None
        ), patch("end.pg_store.project_owner", return_value=owner):
            yield

    def write_state(self, state):
        (self.folder / "run_state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def read_state(self):
        return json.loads((self.folder / "run_state.json").read_text(encoding="utf-8"))

    def _post(self, payload, token=SECRET):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Introspect-Token"] = token
        body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn.request("POST", "/pro/result", body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        conn.close()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            parsed = {}
        return status, parsed

    def video_payload(self, unit_index=1, media=CLIP, project_id=PID, **extra):
        body = {
            "user_id": 7,
            "project_id": project_id,
            "kind": "video",
            "unit_index": unit_index,
            "media_base64": base64.b64encode(media).decode("ascii"),
            "mime": "video/mp4",
        }
        body.update(extra)
        return body

    def image_payload(self, asset_id="图1", media=None, project_id=PID, **extra):
        body = {
            "user_id": 7,
            "project_id": project_id,
            "kind": "image",
            "asset_id": asset_id,
            "media_base64": base64.b64encode(media if media is not None else big_png()).decode("ascii"),
            "mime": "image/png",
        }
        body.update(extra)
        return body

    # --- 信任边界 ----------------------------------------------------------

    def test_missing_token_is_403(self):
        status, _body = self._post(self.video_payload(), token=None)
        self.assertEqual(status, 403)
        self.assertFalse((self.folder / "outputs" / "clips" / "S01.mp4").exists())

    def test_wrong_token_is_403(self):
        status, _body = self._post(self.video_payload(), token="wrong-secret")
        self.assertEqual(status, 403)
        self.assertEqual(self.read_state()["steps"]["S01"]["status"], "running")

    def test_unset_secret_rejects_everything(self):
        with patch.dict(os.environ):
            os.environ.pop("AIVIDEO_INTROSPECT_TOKEN", None)
            status, _body = self._post(self.video_payload())
        self.assertEqual(status, 403)

    def test_non_loopback_source_is_403(self):
        from end.server import Handler

        handler = Handler.__new__(Handler)
        handler.client_address = ("203.0.113.7", 40000)
        handler.headers = {"X-Introspect-Token": SECRET}
        with patch.object(handler, "_send") as send:
            handler._pro_result()
        self.assertEqual(send.call_args[0][0], 403)

    def test_owner_mismatch_is_403(self):
        with self._pg_ownership(owner=9):
            status, _body = self._post(self.video_payload(user_id=7))
        self.assertEqual(status, 403)
        self.assertFalse((self.folder / "outputs" / "clips" / "S01.mp4").exists())

    def test_owner_match_is_allowed(self):
        with self._pg_ownership(owner=7):
            status, body = self._post(self.video_payload(user_id=7))
        self.assertEqual((status, body["path"]), (200, "clips/S01.mp4"))

    def test_ownerless_project_is_403(self):
        # PG 启用但项目无归属记录：拒绝（对齐账户设计 D3，fail-closed）。
        with self._pg_ownership(owner=None):
            status, _body = self._post(self.video_payload())
        self.assertEqual(status, 403)

    # --- 校验 --------------------------------------------------------------

    def test_unknown_project_is_400(self):
        status, _body = self._post(self.video_payload(project_id="000000000000"))
        self.assertEqual(status, 400)

    def test_malformed_project_id_is_400(self):
        status, _body = self._post(self.video_payload(project_id="../../etc"))
        self.assertEqual(status, 400)

    def test_bad_body_is_400(self):
        status, _body = self._post("not-json")
        self.assertEqual(status, 400)

    def test_bad_kind_is_400(self):
        status, _body = self._post(self.video_payload(kind="audio"))
        self.assertEqual(status, 400)

    def test_unit_index_out_of_range_is_400(self):
        # feed.md 只有 2 个封装单元。
        for unit_index in (0, 3, "1.5", None):
            status, _body = self._post(self.video_payload(unit_index=unit_index))
            self.assertEqual(status, 400, unit_index)
        self.assertFalse((self.folder / "outputs" / "clips" / "S03.mp4").exists())

    def test_unknown_asset_is_400(self):
        status, _body = self._post(self.image_payload(asset_id="图9"))
        self.assertEqual(status, 400)
        self.assertEqual(list((self.folder / "outputs" / "images").iterdir()), [])

    def test_bad_media_base64_is_400(self):
        status, _body = self._post(self.video_payload(media_base64="!!!not-base64!!!"))
        self.assertEqual(status, 400)

    # --- 落盘 --------------------------------------------------------------

    def test_video_writes_clip_by_render_naming_and_marks_run_state(self):
        status, body = self._post(self.video_payload(unit_index=1))
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "path": "clips/S01.mp4"})
        # 单元 1 的 clip 名 = 同序号分镜 id（render_loop.output_paths 的命名）。
        self.assertEqual((self.folder / "outputs" / "clips" / "S01.mp4").read_bytes(), CLIP)
        step = self.read_state()["steps"]["S01"]
        self.assertEqual(step["status"], "done")
        self.assertEqual(step["output_file"], "clips/S01.mp4")
        self.assertEqual(step["error"], "")
        # 没有残留的临时文件（原子替换）。
        self.assertFalse((self.folder / "outputs" / "clips" / "S01.mp4.part").exists())

    def test_second_unit_maps_to_second_shot(self):
        status, body = self._post(self.video_payload(unit_index=2, media=b"clip-2"))
        self.assertEqual((status, body["path"]), (200, "clips/S02.mp4"))
        self.assertEqual((self.folder / "outputs" / "clips" / "S02.mp4").read_bytes(), b"clip-2")
        # 缺 step 时按 blank_step 建 done：回传后 Basic 再出片会跳过，不重复扣费（P1）。
        step = self.read_state()["steps"]["S02"]
        self.assertEqual((step["status"], step["output_file"]), ("done", "clips/S02.mp4"))

    def test_repeat_return_overwrites_same_file(self):
        first, _body = self._post(self.video_payload(media=b"first"))
        second, _body = self._post(self.video_payload(media=b"second"))
        self.assertEqual((first, second), (200, 200))
        clip = self.folder / "outputs" / "clips" / "S01.mp4"
        self.assertEqual(clip.read_bytes(), b"second")
        self.assertEqual(self.read_state()["steps"]["S01"]["status"], "done")

    def test_image_uses_existing_store_channel(self):
        png = big_png()
        status, body = self._post(self.image_payload(asset_id="图1", media=png))
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "path": "images/图1.png"})
        self.assertEqual((self.folder / "outputs" / "images" / "图1.png").read_bytes(), png)

    def test_image_repeat_overwrites(self):
        self.assertEqual(self._post(self.image_payload(asset_id="图2"))[0], 200)
        later = big_png() + b"\x00"
        status, body = self._post(self.image_payload(asset_id="图2", media=later))
        self.assertEqual((status, body["path"]), (200, "images/图2.png"))
        self.assertEqual((self.folder / "outputs" / "images" / "图2.png").read_bytes(), later)

    def test_store_failure_is_500(self):
        with patch.object(server, "save_asset_image", side_effect=RuntimeError("存储不可用")):
            status, body = self._post(self.image_payload())
        self.assertEqual(status, 500)
        self.assertIn("落盘失败", body.get("error", ""))
        self.assertNotIn("存储不可用", body.get("error", ""))

    def test_busy_step_replace_is_409(self):
        with patch.object(server, "save_asset_image", side_effect=RuntimeError("这一步已经提交，完成前不能替换图片")):
            status, body = self._post(self.image_payload())
        self.assertEqual(status, 409)
        self.assertIn("已经提交", body.get("error", ""))

    def test_log_lines_report_path_without_media(self):
        # 日志记 [pro-result] user project kind path，不含媒体内容（契约 §1）。
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status, _body = self._post(self.video_payload(media=b"PRIVATE-FRAME-BYTES"))
        self.assertEqual(status, 200)
        logged = out.getvalue()
        self.assertIn("[pro-result] user=7 project=%s kind=video path=clips/S01.mp4" % PID, logged)
        self.assertNotIn("PRIVATE-FRAME-BYTES", logged)


if __name__ == "__main__":
    unittest.main()
