# -*- coding: utf-8 -*-
"""P3 尾巴：``return_last_frame`` 那张 JPEG 尾帧真的接进衔接链路。

真发实测的形状（``parameters.return_last_frame=true``）：

    {"output": {"task_status": "SUCCEEDED",
                "video_url": "https://…/a.mp4?Expires=…",
                "last_frame_url": "https://…/a.jpg?Expires=…"},
     "usage": {"video_duration": 15, "video_ratio": "1280*720", "video_count": 1}}

钉四件事（任务书验收口径）：

  ① 有 ``last_frame_url`` → 衔接用厂商尾帧（回存进我们自己的尾帧素材位），**不跑本地抽帧**；
  ② 没有 → 回退本地抽帧，并留下一行日志（不许静默换路径）；
  ③ 尾帧 URL **永远不会**被当成视频 URL（防回归到「取第一条 URL」）；
  ④ 用尾帧做下一段首帧那一发**不带参考图**（``first_frame``/``last_frame`` 与 ``reference_*``
     的客户端全局互斥没有在这里被放宽）。

跨格式只有一条纪律：首尾帧素材位要的是**图片**。厂商那一位实测是 JPEG，我们的本地尾帧也叫
``<镜号>_tail.jpg``；扩展名像视频或文件头不是 JPEG 的一律丢掉，回退本地抽帧。

    .venv-test/bin/python -m pytest tests/test_p3_tail_frame.py -q -o addopts= -p no:warnings
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from AI.qwen_api.client import QwenError
from AI.qwen_api.video import (
    VideoTask,
    extract_media_url,
    extract_tail_frame_url,
    extract_video_url,
    is_image_media,
    media_extension,
)
from end import render_loop
from end.render_loop import (
    _capture_finished_tail,
    _vendor_tail_still,
    provider_tail_frame,
    tail_still_filename,
)
from end.render.prompts import (
    assemble_shot_media,
    is_frame_image_url,
    media_extension as ext_of,
    tail_source,
)

from tests.test_render_loop import (
    PUBLIC_BASE,
    FakeCR,
    FakeICreat,
    _noop_sleep,
    run_local_pipeline,
)

def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


VIDEO_URL = "https://dashscope.example/out/a.mp4?Expires=1700000000&Signature=x"
TAIL_URL = "https://dashscope.example/out/a.jpg?Expires=1700000000&Signature=y"
# 一张最小但文件头正确的 JPEG：厂商尾帧按 JPEG 认，不看 URL 上写了什么。
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def happywan_payload(video_url=VIDEO_URL, tail_url=TAIL_URL):
    output = {"task_id": "vid-1", "task_status": "SUCCEEDED", "video_url": video_url}
    if tail_url:
        output["last_frame_url"] = tail_url
    return {"output": output, "usage": {"video_duration": 15, "video_ratio": "1280*720",
                                        "video_count": 1}}


class TailFrameParsingTest(unittest.TestCase):
    """①/③｜解析层：两位分开，usage 不丢。"""

    def test_last_frame_url_lands_in_its_own_slot(self):
        task = VideoTask(happywan_payload())
        self.assertEqual(task.url, VIDEO_URL)
        self.assertEqual(task.tail_frame_url, TAIL_URL)
        self.assertEqual(task.status, "completed")
        self.assertEqual(task.usage["video_duration"], 15)
        self.assertEqual(task.usage["video_ratio"], "1280*720")

    def test_tail_url_is_never_the_video_url(self):
        # 旧解析「第一条 URL」的回归面：``url`` 写着尾帧、``video_url`` 才是成片。
        payload = {"output": {"task_status": "SUCCEEDED", "url": TAIL_URL,
                              "video_url": VIDEO_URL, "last_frame_url": TAIL_URL}}
        task = VideoTask(payload)
        self.assertEqual(task.url, VIDEO_URL)
        self.assertEqual(task.tail_frame_url, TAIL_URL)
        self.assertNotEqual(task.url, task.tail_frame_url)

    def test_tail_only_payload_has_no_video_url(self):
        task = VideoTask({"output": {"task_status": "SUCCEEDED", "last_frame_url": TAIL_URL}})
        self.assertEqual(task.tail_frame_url, TAIL_URL)
        self.assertEqual(task.url, "", "尾帧不能冒充成片被下载成 mp4")

    def test_extract_media_url_would_have_taken_the_tail(self):
        """对照：老函数确实会把尾帧当成「第一条 URL」——这正是本改动补上的洞。"""
        payload = {"output": {"url": TAIL_URL, "video_url": VIDEO_URL}}
        self.assertEqual(extract_media_url(payload["output"]), TAIL_URL)
        self.assertEqual(extract_video_url(payload["output"], tail=TAIL_URL), VIDEO_URL)
        self.assertEqual(extract_tail_frame_url(payload), "")   # 没有尾帧位就是空，不猜

    def test_nested_results_keep_the_two_apart(self):
        payload = {"output": {"results": [{"url": TAIL_URL, "video_url": VIDEO_URL,
                                           "last_frame_url": TAIL_URL}]}}
        self.assertEqual(extract_tail_frame_url(payload), TAIL_URL)
        self.assertEqual(extract_video_url(payload, tail=TAIL_URL), VIDEO_URL)
        self.assertEqual(VideoTask(payload).url, VIDEO_URL)

    def test_old_payload_shapes_still_work(self):
        self.assertEqual(VideoTask({"id": "v", "status": "completed",
                                   "data": [{"url": "https://cdn.example/old.mp4"}]}).url,
                         "https://cdn.example/old.mp4")
        self.assertEqual(VideoTask({"id": "v", "status": "completed",
                                    "data": [{"url": "https://cdn.example/old.mp4"}]}).tail_frame_url,
                         "")

    def test_extension_helpers_ignore_the_signature_query(self):
        self.assertEqual(media_extension(TAIL_URL), "jpg")
        self.assertEqual(ext_of("https://cdn/a.PNG"), "png")
        self.assertTrue(is_image_media(TAIL_URL))
        self.assertTrue(is_frame_image_url(TAIL_URL))
        self.assertFalse(is_frame_image_url("https://cdn/a.mp4"))
        self.assertTrue(is_frame_image_url("https://cdn/sign/noext"))


class VendorTailSeamTest(unittest.TestCase):
    """②/④｜衔接层：厂商尾帧优先、拿不到回退本地并留日志、首帧那一发不带参考图。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self._env = {
            "AIVIDEO_PUBLIC_BASE": os.environ.get("AIVIDEO_PUBLIC_BASE"),
            "AIVIDEO_IMAGE_STORE": os.environ.get("AIVIDEO_IMAGE_STORE"),
        }
        os.environ["AIVIDEO_PUBLIC_BASE"] = PUBLIC_BASE
        os.environ["AIVIDEO_IMAGE_STORE"] = "local"
        self.ctx = render_loop.RenderContext(self.work, project_id="tailcase",
                                             icreat=FakeICreat(), cr=FakeCR(),
                                             sleeper=_noop_sleep, locks={})

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _notes(self):
        log = self.work / "outputs" / "render.log"
        return log.read_text(encoding="utf-8") if log.is_file() else ""

    def _clip(self, name="S01"):
        clip = self.work / "outputs" / "clips" / ("%s.mp4" % name)
        clip.parent.mkdir(parents=True, exist_ok=True)
        clip.write_bytes(b"mp4")
        return clip

    def test_route_declares_vendor_tail_from_the_pack(self):
        """``caps.tail_source`` 是数据：happywan-45 = 问厂商要尾帧，wan3-30 = 本地抽帧。"""
        self.assertEqual(tail_source(locks={"model": "h3", "route": {"pack": "happywan-45"}}),
                         "return_last_frame")
        self.assertEqual(tail_source(locks={"model": "h3", "route": {"pack": "wan3-30"}}),
                         "ffmpeg_extract")

    def test_vendor_tail_is_rehosted_instead_of_extracting(self):
        clip = self._clip()
        calls = []

        def boom(*_a, **_k):
            calls.append(1)
            return None

        with patch("end.render_loop.tail_source", return_value="return_last_frame"), \
                patch("end.render_loop._fetch_media_bytes", return_value=(JPEG_BYTES, "")), \
                patch("end.render_loop._tail_frame", boom):
            url = _capture_finished_tail(self.ctx, {"id": "S01"}, clip,
                                         provider_tail=TAIL_URL)
        self.assertEqual(calls, [], "厂商给了尾帧就不该再跑本地抽帧")
        self.assertTrue(url and url.startswith(PUBLIC_BASE), url)
        still = self.work / "outputs" / "images" / tail_still_filename("S01")
        self.assertTrue(still.is_file())
        self.assertEqual(still.read_bytes(), JPEG_BYTES)
        self.assertIn("厂商返回的 JPEG", self._notes())
        step = render_loop.load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["end_image"], "S01_tail")
        self.assertTrue(str(step["end_image_url"]).startswith(PUBLIC_BASE))

    def test_missing_vendor_tail_falls_back_to_local_with_one_log_line(self):
        clip = self._clip()
        seen = []

        def fake_extract(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(JPEG_BYTES)
            seen.append(dest)
            return dest

        with patch("end.render_loop.tail_source", return_value="return_last_frame"), \
                patch("end.render_loop._tail_frame", fake_extract):
            url = _capture_finished_tail(self.ctx, {"id": "S01"}, clip, provider_tail="")
        self.assertTrue(seen, "回退了就该真的本地抽帧")
        self.assertTrue(url and url.startswith(PUBLIC_BASE))
        note = self._notes()
        self.assertIn("镜头 S01 的尾帧回退本地抽帧：厂商这一发没带 output.last_frame_url", note)

    def test_video_shaped_vendor_tail_is_refused_before_it_reaches_the_still_slot(self):
        clip = self._clip()
        seen = []

        def fake_extract(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(JPEG_BYTES)
            seen.append(dest)
            return dest

        mp4_tail = "https://dashscope.example/out/last.mp4?Expires=1"
        with patch("end.render_loop.tail_source", return_value="return_last_frame"), \
                patch("end.render_loop._tail_frame", fake_extract), \
                patch("end.render_loop._fetch_media_bytes") as fetch:
            url = _capture_finished_tail(self.ctx, {"id": "S01"}, clip, provider_tail=mp4_tail)
        fetch.assert_not_called()                      # 连下载都不该发生
        self.assertTrue(seen, "扩展名是视频 → 回退本地抽帧")
        self.assertTrue(url)
        self.assertIn("首帧素材要的是图片", self._notes())

    def test_non_jpeg_bytes_fall_back_even_when_url_says_jpg(self):
        with patch("end.render_loop.tail_source", return_value="return_last_frame"), \
                patch("end.render_loop._fetch_media_bytes", return_value=(PNG_BYTES, "")):
            still, why = _vendor_tail_still(self.ctx, "S01_tail", TAIL_URL)
        self.assertIsNone(still)
        self.assertIn("不是 JPEG", why)

    def test_route_without_vendor_tail_stays_silent_and_local(self):
        """``ffmpeg_extract`` 路线：不问厂商要尾帧，也就不该为它刷一行回退日志。"""
        clip = self._clip()

        def fake_extract(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(JPEG_BYTES)
            return dest

        with patch("end.render_loop.tail_source", return_value="ffmpeg_extract"), \
                patch("end.render_loop._tail_frame", fake_extract), \
                patch("end.render_loop._fetch_media_bytes") as fetch:
            url = _capture_finished_tail(self.ctx, {"id": "S01"}, clip, provider_tail="")
        fetch.assert_not_called()
        self.assertTrue(url)
        self.assertNotIn("回退本地抽帧", self._notes())

    def test_pack_locks_wire_the_vendor_tail_without_any_patch(self):
        """真数据：``ctx.locks`` 指 happywan-45 → 问厂商要尾帧；wan3-30 → 不问、不刷日志。"""
        ctx = render_loop.RenderContext(self.work, project_id="tailcase", locks={
            "model": "h3", "route": {"pack": "happywan-45"}})
        with patch("end.render_loop._fetch_media_bytes", return_value=(JPEG_BYTES, "")):
            still, why = _vendor_tail_still(ctx, "S01_tail", TAIL_URL)
        self.assertIsNotNone(still, why)
        self.assertEqual(why, "")
        other = render_loop.RenderContext(self.work, project_id="tailcase", locks={
            "model": "h3", "route": {"pack": "wan3-30"}})
        with patch("end.render_loop._fetch_media_bytes") as fetch:
            still, why = _vendor_tail_still(other, "S01_tail", TAIL_URL)
        fetch.assert_not_called()
        self.assertIsNone(still)
        self.assertEqual(why, "")

    def test_provider_tail_frame_reads_the_task_slot(self):
        task = VideoTask(happywan_payload())
        self.assertEqual(provider_tail_frame(task), TAIL_URL)
        self.assertEqual(provider_tail_frame(object()), "")
        blank = VideoTask({"output": {"task_status": "RUNNING"}})
        self.assertEqual(provider_tail_frame(blank), "")


class FirstFrameSubmitTest(unittest.TestCase):
    """④｜真出片链：厂商尾帧做完下一段首帧，那一发不能再带参考图。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self._env = {
            "AIVIDEO_PUBLIC_BASE": os.environ.get("AIVIDEO_PUBLIC_BASE"),
            "AIVIDEO_IMAGE_STORE": os.environ.get("AIVIDEO_IMAGE_STORE"),
        }
        os.environ["AIVIDEO_PUBLIC_BASE"] = PUBLIC_BASE
        os.environ["AIVIDEO_IMAGE_STORE"] = "local"

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _spec(self):
        return {
            "title": "厂商尾帧",
            "aspect_ratio": "9:16",
            "assets": [{"id": "A1", "title": "主角", "prompt": "一个女人站在车站"}],
            "shots": [
                {"id": "S01", "duration": 5, "prompt": "她转身", "images": ["A1"]},
                # 镜头自己挂着参考图：首帧那一发必须把它们丢掉（客户端全局互斥）。
                {"id": "S02", "duration": 6, "prompt": "接上一段", "images": ["A1"],
                 "video_mode": "first_frame", "first_frame_source": "previous_tail"},
            ],
            "seam_ledger": {"entries": [
                {"shot_id": "S01", "video_mode": "reference", "first_frame_source": "none"},
                {"shot_id": "S02", "video_mode": "first_frame", "action_continuous": True,
                 "first_frame_source": "previous_tail", "images": []},
            ]},
        }

    def _run(self, cr, tail_url=TAIL_URL, vendor=True):
        def joiner(_clips, target):
            Path(target).write_bytes(b"joined")
            return target

        def burner(_raw, _ass, target):
            Path(target).write_bytes(b"burned")
            return target

        fetched = []

        def fake_fetch(url, limit=None, timeout=None):
            fetched.append(url)
            return JPEG_BYTES, ""

        def fake_tail(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(JPEG_BYTES)
            return dest

        caps = {"extend": False, "reference_video": True, "first_frame": True}
        with patch("end.render_loop.continuity_caps", return_value=caps), \
                patch("end.render_loop.tail_source",
                      return_value="return_last_frame" if vendor else "ffmpeg_extract"), \
                patch("end.render_loop._fetch_media_bytes", fake_fetch), \
                patch("end.render_loop._tail_frame", fake_tail):
            run_local_pipeline(
                self._spec(), self.work, project_id="tailflow",
                icreat=FakeICreat(), cr=cr, sleeper=_noop_sleep,
                joiner=joiner, burner=burner,
            )
        return fetched

    def test_second_shot_starts_from_the_vendor_tail_without_references(self):
        cr = _TailCR(tail_url=TAIL_URL)
        fetched = self._run(cr)
        self.assertEqual(fetched, [tail for tail in cr.tails if tail],
                         "每一发自己的尾帧各被取用一次")
        opened = cr.submits[1]
        roles = [item["role"] for item in opened["images"]]
        self.assertEqual(roles, ["first_frame"], "首帧那一发不能再带参考图：%s" % roles)
        first = opened["images"][0]["url"]
        self.assertTrue(first.startswith(PUBLIC_BASE), first)
        self.assertIn("S01_tail", first)
        # 本地抽帧那条路没走：_tail_frame 只在回退时跑
        self.assertNotIn("回退本地抽帧", (self.work / "outputs" / "render.log").read_text(encoding="utf-8"))
        # 成片下载走的永远是视频位：两发都下载 mp4 那个地址，尾帧位一次都没被当成视频
        self.assertEqual(len(cr.downloaded), 2, cr.downloaded)
        self.assertEqual(set(cr.downloaded), {VIDEO_URL})
        for tail in cr.tails:
            self.assertNotIn(tail, cr.downloaded)

    def test_without_vendor_tail_the_first_frame_still_comes_from_local_extraction(self):
        cr = _TailCR(tail_url="")
        fetched = self._run(cr)
        self.assertEqual(fetched, [])
        opened = cr.submits[1]
        roles = [item["role"] for item in opened["images"]]
        self.assertEqual(roles, ["first_frame"])
        log = (self.work / "outputs" / "render.log").read_text(encoding="utf-8")
        self.assertIn("镜头 S01 的尾帧回退本地抽帧", log)

    def test_route_without_vendor_tail_uses_local_extraction(self):
        cr = _TailCR(tail_url=TAIL_URL)
        fetched = self._run(cr, vendor=False)
        self.assertEqual(fetched, [], "包上写 ffmpeg_extract 就不去问厂商要尾帧")
        self.assertIn("镜头 S01 尾帧已写入", (self.work / "outputs" / "render.log").read_text(encoding="utf-8"))
        self.assertEqual([item["role"] for item in cr.submits[1]["images"]], ["first_frame"])


def tail_url_for(task_id):
    """每一发都有自己的尾帧位：跨段串了就该被这组断言抓住。"""
    return "https://dashscope.example/out/%s_last.jpg?Expires=1700000000" % task_id


class _TailCR(FakeCR):
    """带 ``output.last_frame_url`` 的出镜假客户端，同时记下下载用了哪个地址。"""

    def __init__(self, tail_url=TAIL_URL):
        FakeCR.__init__(self)
        self.tail_url = tail_url
        self.downloaded = []
        self.tails = []

    def poll_video(self, task, timeout=60):
        self.polls.append({"id": task.id, "poll_url": task.poll_url})
        tail = self.tail_url if self.tail_url else ""
        if self.tail_url == TAIL_URL:
            tail = tail_url_for(task.id)          # 默认：每一发带自己的那张 JPEG 尾帧
        payload = happywan_payload(tail_url=tail)
        payload["output"]["task_id"] = task.id
        self.tails.append(tail)
        return VideoTask(payload)

    def download_video(self, task, dest, timeout=300):
        self.downloaded.append(getattr(task, "url", "") or "")
        path = Path(dest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mp4")
        return path


class FrameReferenceMutexTest(unittest.TestCase):
    """互斥铁则没被放宽：首尾帧与 reference_* 永远不同请求。"""

    def test_submit_with_frame_and_reference_is_refused(self):
        from AI.qwen_api.video import _media

        with self.assertRaises(QwenError):
            _media([{"role": "first_frame", "url": TAIL_URL},
                    {"role": "reference_image", "url": "https://cdn/a.png"}])

    def test_first_frame_assembly_drops_shot_images(self):
        url, path = "https://cdn/tail.jpg", None

        def url_for(asset_id):
            if asset_id == "TAIL":
                return url, path
            return "https://cdn/%s.png" % asset_id, None

        shot = {"id": "S02", "images": ["A1", "A2"], "first_frame_source": "previous_tail"}
        _aspect, media = assemble_shot_media(shot, "first_frame", url_for, url)
        self.assertEqual([item["role"] for item in media], ["first_frame"])
        self.assertEqual(media[0]["url"], url)


if __name__ == "__main__":
    unittest.main()
