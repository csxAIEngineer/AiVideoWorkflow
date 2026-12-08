"""reference 承接尾段裁剪（feat/ref-video-tail）：离线、ffmpeg lavfi 合成源。

wan3.0-video 的 reference_video 输入总时长 ≤15s，而承接的上一单元成片可达
30s。覆盖：
1. ffmpeg_tail_clip 产物时长 ≤15.0，且尾帧与源尾帧一致（灰度像素近似）；
2. 常量 REFERENCE_VIDEO_TAIL_SECONDS == 15；
3. 承接标志为假时不追加（_reference_video_tail 返回 "" 且不落尾段文件）；
4. 承接标志为真时截尾并经 image store 拿到公网 URL（store 打桩，不联网）；
5. 幂等复用、裁剪失败/无 ffmpeg 返回 None 不抛。

    .venv-test/bin/python -m pytest tests/test_tail_clip.py
"""

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from end import render_loop
from end.render import ffmpeg as rffmpeg


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def _ffmpeg():
    return rffmpeg._ffmpeg_bin()


def _run(command):
    proc = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    if proc.returncode != 0:
        raise AssertionError("ffmpeg 失败：%s" % ((proc.stdout or "")[-400:]))
    return proc


def _make_source(ffmpeg, path, seconds=20):
    """lavfi testsrc 合成一段带音轨的测试成片。"""
    _run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=%d:size=320x240:rate=25" % seconds,
        "-f", "lavfi", "-i", "sine=frequency=440:duration=%d" % seconds,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-movflags", "+faststart", str(path),
    ])
    return path


def _last_frame_gray(ffmpeg, video, folder, tag):
    """抽真实尾帧（-sseof + -update 1 逐帧覆盖），转灰度 raw 便于像素比较。"""
    png = Path(folder) / ("%s_last.png" % tag)
    raw = Path(folder) / ("%s_last.gray" % tag)
    _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
          "-sseof", "-1", "-i", str(video), "-update", "1", str(png)])
    _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
          "-i", str(png), "-vf", "format=gray", "-f", "rawvideo", str(raw)])
    return raw.read_bytes()


class _FakeStore(object):
    """打桩 image store：ensure_clip 返回一个可公网打开的 HTTPS 地址。"""

    def ensure_clip(self, project_id, filename, source=None):
        return "https://cdn.example.com/clips/%s" % filename

    def refresh_url(self, url):
        return url


class TailClipCraftTest(unittest.TestCase):
    """依赖本机 ffmpeg；缺失则 skipTest。"""

    def setUp(self):
        self.ffmpeg = _ffmpeg()
        if not self.ffmpeg:
            self.skipTest("本机没有 ffmpeg")
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_tail_clip_duration_and_last_frame(self):
        source = _make_source(self.ffmpeg, self.tmp / "src.mp4", seconds=20)
        dest = self.tmp / "tail.mp4"
        out = rffmpeg.ffmpeg_tail_clip(source, dest)
        self.assertEqual(out, dest)
        self.assertTrue(dest.is_file() and dest.stat().st_size > 0)
        # 产物时长 ≤15.0（用 ffmpeg 解析 Duration，不依赖 ffprobe）
        duration = (rffmpeg._clip_geometry(self.ffmpeg, dest) or {}).get("duration")
        self.assertIsNotNone(duration)
        self.assertGreater(duration, 0)
        self.assertLessEqual(duration, 15.0)
        # 尾帧与源尾帧一致：灰度像素平均绝对差很小（仅重编码压缩噪声）
        src_gray = _last_frame_gray(self.ffmpeg, source, self.tmp, "src")
        tail_gray = _last_frame_gray(self.ffmpeg, dest, self.tmp, "tail")
        self.assertEqual(len(src_gray), len(tail_gray))
        self.assertGreater(len(src_gray), 0)
        diff = sum(abs(a - b) for a, b in zip(src_gray, tail_gray)) / len(src_gray)
        self.assertLess(diff, 5.0, "尾帧与源尾帧像素差异过大：%s" % diff)

    def test_tail_clip_missing_source_returns_none(self):
        out = rffmpeg.ffmpeg_tail_clip(self.tmp / "nope.mp4", self.tmp / "tail.mp4")
        self.assertIsNone(out)
        self.assertFalse((self.tmp / "tail.mp4").exists())

    def test_append_when_continuous(self):
        source = _make_source(self.ffmpeg, self.tmp / "prev.mp4", seconds=20)
        ctx = SimpleNamespace(work_dir=str(self.tmp), project_id="proj")
        current = {"id": "U2", "first_frame_source": "none"}
        spec = {"seam_ledger": {"entries": [
            {"shot_id": "U1", "plot_continuous": False},
            {"shot_id": "U2", "plot_continuous": True},
        ]}}
        with patch("end.render_loop.get_image_store", return_value=_FakeStore()):
            url = render_loop._reference_video_tail(ctx, current, source, spec, "U2", 1)
        self.assertEqual(url, "https://cdn.example.com/clips/U2_ref_tail.mp4")
        tail = self.tmp / "U2_ref_tail.mp4"
        self.assertTrue(tail.is_file())
        duration = (rffmpeg._clip_geometry(self.ffmpeg, tail) or {}).get("duration")
        self.assertLessEqual(duration, 15.0)

    def test_idempotent_reuse(self):
        source = _make_source(self.ffmpeg, self.tmp / "prev.mp4", seconds=20)
        ctx = SimpleNamespace(work_dir=str(self.tmp), project_id="proj")
        current = {"id": "U2", "action_continuous": True}
        spec = {"seam_ledger": {"entries": [{"shot_id": "U2", "action_continuous": True}]}}
        with patch("end.render_loop.get_image_store", return_value=_FakeStore()):
            first = render_loop._reference_video_tail(ctx, current, source, spec, "U2", 0)
        self.assertTrue(first)
        tail = self.tmp / "U2_ref_tail.mp4"
        self.assertTrue(tail.is_file())
        # 第二次：即便裁剪函数被禁用，已存在且时长合规的尾段仍被复用
        with patch("end.render_loop.get_image_store", return_value=_FakeStore()), \
                patch("end.render_loop.ffmpeg_tail_clip", return_value=None) as trim:
            second = render_loop._reference_video_tail(ctx, current, source, spec, "U2", 0)
        self.assertEqual(second, first)
        trim.assert_not_called()


class ContinuityFlagTest(unittest.TestCase):
    """纯函数 / 打桩，不依赖 ffmpeg。"""

    def test_constant(self):
        self.assertEqual(rffmpeg.REFERENCE_VIDEO_TAIL_SECONDS, 15)
        self.assertIs(render_loop.REFERENCE_VIDEO_TAIL_SECONDS, rffmpeg.REFERENCE_VIDEO_TAIL_SECONDS)
        self.assertIs(render_loop.ffmpeg_tail_clip, rffmpeg.ffmpeg_tail_clip)

    def test_reference_tail_continues_variants(self):
        f = render_loop._reference_tail_continues
        self.assertTrue(f({"first_frame_source": "previous_tail"}))
        self.assertTrue(f({"action_continuous": True}))
        self.assertTrue(f({"plot_continuous": "yes"}))
        self.assertTrue(f({}, {"action_continuous": 1}))
        self.assertTrue(f({}, {"plot_continuous": True}))
        self.assertFalse(f({"action_continuous": False, "plot_continuous": False,
                            "first_frame_source": "none"}))
        self.assertFalse(f({}, {}))
        self.assertFalse(f(None, None))

    def test_no_append_when_not_continuous(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(work_dir=tmp, project_id="proj")
            previous = Path(tmp) / "prev.mp4"
            previous.write_bytes(b"finished film")
            current = {"id": "U2", "action_continuous": False,
                       "plot_continuous": False, "first_frame_source": "none"}
            spec = {"seam_ledger": {"entries": [
                {"shot_id": "U2", "action_continuous": False, "plot_continuous": False},
            ]}}
            url = render_loop._reference_video_tail(ctx, current, previous, spec, "U2", 0)
            self.assertEqual(url, "")
            # 标志为假：既不裁剪也不落尾段文件
            self.assertFalse((Path(tmp) / "U2_ref_tail.mp4").exists())

    def test_no_append_without_previous_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(work_dir=tmp, project_id="proj")
            current = {"id": "U2", "action_continuous": True}
            spec = {"seam_ledger": {"entries": [{"shot_id": "U2", "action_continuous": True}]}}
            # 上一段成片不在盘
            url = render_loop._reference_video_tail(
                ctx, current, Path(tmp) / "missing.mp4", spec, "U2", 0
            )
            self.assertEqual(url, "")
            self.assertFalse((Path(tmp) / "U2_ref_tail.mp4").exists())

    def test_tail_clip_no_ffmpeg_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "src.mp4"
            source.write_bytes(b"not really a video")
            with patch("end.render.ffmpeg._ffmpeg_bin", return_value=None):
                out = rffmpeg.ffmpeg_tail_clip(source, Path(tmp) / "tail.mp4")
            self.assertIsNone(out)


if __name__ == "__main__":
    unittest.main()