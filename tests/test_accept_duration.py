"""结果验收：厂商实际给了多少秒（事故 79e5e6284835 的那道门）。

事故形状：提交 ``duration=45`` + 8 张参考图（厂商侧 ``reference_task_type=reference``），
落盘的 ``outputs/clips/S01.mp4`` 与 ``joined.mp4`` 都是 **30.042s**——usage 没人持久化、
下载后没人 ffprobe 对账、机检与 P5 信的是分镜写的 45。于是一条 20 元的 30 秒片子按 45 秒交付。

这里钉六件事（数字用实测值，不用理想值）：

    ① 请求 45 / 实测 30.042 → 拦下，文案带 45、30.042、reference_task_type、参考图条数；
    ② 请求 45 / 实测 45.042 → 通过（+0.042s 是容器固有偏差，不得误报）；
    ③ 厂商没回 usage → 不造值，文案写「未记录」；
    ④ usage 声明 45 而文件 30 → 说「拿到了却没存对（下载/转码丢帧）」，**不是**「云端少给」；
    ⑤ 该测出来却没测出来 → 报错，不静默放行；
    ⑥ 老项目 / 别的平台（没有 usage、字节不是视频容器）→ 行为逐位不变。

    .venv-test/bin/python -m pytest tests/test_accept_duration.py -q -o addopts= -p no:warnings
"""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end.locks import write_locks
from end.remote import RemoteTask, usage_output_claim, usage_record
from end.render.ffmpeg import clip_seconds_ledger, media_container_kind, ffprobe_seconds
from end.render_loop import (
    CLIP_DURATION_ACCEPT_STATUSES,
    CLIP_DURATION_TOLERANCE_SECONDS,
    RenderContext,
    accept_downloaded_clip,
    blank_step,
    clip_seconds_map,
    load_run_state,
    measure_clip_seconds,
    reconcile_clip_duration,
    planned_shot_seconds,
    reference_task_type_of,
    requested_seconds_map,
    save_run_state,
    submit_reference_profile,
    _fmt_seconds as _fmt,
    _remember_submit_profile,
)
from end.script_review import GenerationBlocked

from tests.test_render_loop import FakeCR, FakeICreat, _noop_sleep, run_local_pipeline

# 一条最小但文件头正确的 mp4：容器签名判据只认 ``ftyp``，不看后缀名写了什么。
MP4_HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 96
# 事故当时的真实偏差：容器时长比请求值多 0.042 秒（45→45.042、30→30.042）。
CONTAINER_SLACK = 0.042


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def _profile(images=8, videos=0, task_type="reference", duration=45.0, planned=None):
    return {
        "duration": duration,
        "planned": duration if planned is None else planned,
        "reference_task_type": task_type,
        "reference_images": images,
        "reference_videos": videos,
        "video_mode": "reference",
    }


class ToleranceTest(unittest.TestCase):
    """容差本身：比实测固有偏差大一个量级，比任何一档计费秒数小一个量级。"""

    def test_tolerance_is_half_a_second(self):
        self.assertEqual(CLIP_DURATION_TOLERANCE_SECONDS, 0.5)

    def test_container_slack_alone_never_trips_it(self):
        record = reconcile_clip_duration(requested=45, actual=45 + CONTAINER_SLACK,
                                         usage={"recorded": False}, profile=_profile(),
                                         name="S01.mp4", container="mp4", source="ffprobe")
        self.assertEqual(record["status"], "ok")
        self.assertEqual(record["message"], "")

    def test_one_second_short_still_trips_it(self):
        record = reconcile_clip_duration(requested=45, actual=43.9, usage={"recorded": False},
                                         profile=_profile(), name="S01.mp4",
                                         container="mp4", source="ffprobe")
        self.assertEqual(record["status"], "short")


class ShortfallTextTest(unittest.TestCase):
    """①/③/④：三种"短了"的文案必须分开，数字要写全。"""

    def test_short_clip_is_blocked_with_the_real_numbers(self):
        """① 请求 45 / 实测 30.042：拦下，文案带请求秒数、实测秒数、路线与参考图条数。"""
        usage = {"recorded": True, "output_video_duration": 30, "input_video_duration": 0,
                 "fps": 24, "SR": 720, "ratio": "16:9"}
        record = reconcile_clip_duration(requested=45, actual=30.042, usage=usage,
                                         profile=_profile(), name="S01.mp4", container="mp4")
        self.assertEqual(record["status"], "short")
        self.assertEqual(record["kind"], "provider")          # 厂商自己就写了只给 30
        self.assertEqual(record["declared"], 30.0)
        self.assertEqual(record["delta"], -14.958)
        text = record["message"]
        self.assertIn("45", text)
        self.assertIn("30.042", text)
        self.assertIn("reference_task_type=reference", text)
        self.assertIn("参考图 8 张", text)
        self.assertIn("厂商 usage：声明 output_video_duration=30 秒", text)
        self.assertIn("判定：云端少给", text)
        self.assertNotIn("没有存对", text)                     # ④ 那一类不能混进来
        self.assertIn("已停在拼接之前", text)
        self.assertIn("不自动重试", text)

    def test_missing_usage_is_recorded_as_unrecorded(self):
        """③ 厂商没给 usage：不造值，文案写「未记录」，判定照落盘文件下。"""
        self.assertEqual(usage_record(RemoteTask({"id": "t"})), {"recorded": False})
        self.assertEqual(usage_record(object()), {"recorded": False})   # 老任务对象没这个属性
        self.assertEqual(usage_output_claim({"recorded": False}), ("", None))
        record = reconcile_clip_duration(requested=45, actual=30.042,
                                        usage=usage_record(RemoteTask({"id": "t"})),
                                        profile=_profile(), name="S01.mp4", container="mp4")
        self.assertEqual(record["usage"], {"recorded": False})
        self.assertIsNone(record["declared"])
        self.assertEqual(record["kind"], "provider")
        self.assertIn("厂商 usage：未记录", record["message"])
        self.assertIn("30.042", record["message"])
        self.assertIn("参考图 8 张", record["message"])
        for invented in ("SR=0", "fps=0", "output_video_duration=0", "output_video_duration=45"):
            self.assertNotIn(invented, record["message"])     # 没给的就是没给，一个字都不补

    def test_declared_full_but_file_short_is_our_side(self):
        """④ 厂商声明 45、文件 30：是"拿到了却没存对"，不能写成"云端少给"。"""
        usage = {"recorded": True, "output_video_duration": 45, "input_video_duration": 0,
                 "fps": 24, "SR": 720, "ratio": "16:9"}
        record = reconcile_clip_duration(requested=45, actual=30.042, usage=usage,
                                         profile=_profile(), name="S01.mp4", container="mp4")
        self.assertEqual(record["status"], "short")
        self.assertEqual(record["kind"], "storage")
        text = record["message"]
        self.assertIn("我们拿到了却没有存对", text)
        self.assertIn("半截下载、转码或封装丢帧", text)
        self.assertNotIn("判定：云端少给", text)
        self.assertIn("厂商 usage：声明 output_video_duration=45 秒", text)
        self.assertIn("30.042", text)

    def test_overrun_is_a_separate_sentence(self):
        """方向不同文案不同：多给不能套少给的词，也要落进文案里可读。"""
        record = reconcile_clip_duration(requested=45, actual=60.0, usage={"recorded": False},
                                         profile=_profile(), name="S01.mp4", container="mp4")
        self.assertEqual(record["status"], "over")
        self.assertIn("这一发成片长了", record["message"])
        self.assertIn("判定：云端多给", record["message"])
        self.assertIn("60", record["message"])
        self.assertIn("字幕与口型错位", record["message"])
        self.assertNotIn("判定：云端少给", record["message"])


class UsageRecordShapeTest(unittest.TestCase):
    """usage 落盘形状：厂商写了什么就存什么，表外的键也留着（事后要查的就是这一份）。"""

    def test_known_keys_and_extra_keys_survive(self):
        task = RemoteTask({"id": "v1", "status": "completed",
                           "usage": {"duration": 45, "output_video_duration": 45,
                                     "input_video_duration": 15, "fps": 24, "SR": 720,
                                     "ratio": "16:9", "video_count": 1}})
        record = usage_record(task)
        self.assertTrue(record["recorded"])
        self.assertEqual(record["output_video_duration"], 45)
        self.assertEqual(record["input_video_duration"], 15)
        self.assertEqual(record["fps"], 24)
        self.assertEqual(record["SR"], 720)
        self.assertEqual(record["ratio"], "16:9")
        self.assertEqual(record["video_count"], 1)
        self.assertEqual(usage_output_claim(record), ("output_video_duration", 45.0))

    def test_input_video_duration_is_never_taken_as_the_output(self):
        # extend 那一支：参考视频 15 秒，成片 45 秒。拿 input 当声明值会把对账对反。
        record = usage_record({"usage": {"input_video_duration": 15}})
        self.assertEqual(usage_output_claim(record), ("", None))

    def test_planned_seconds_are_read_from_the_raw_spec(self):
        """钳位的自我抹平是这条路最难查的一环：计划秒数必须读**稿面**那一行。

        ``collect_steps`` 拿不到路线身份时会把 45 压成 30，若 ``planned`` 也读钳后的镜头，
        就会得到"计划 30 = 请求 30"，事故正好藏进发生它的那一步。
        """
        from end.workflow_from_spec import collect_steps

        spec = {"assets": [{"id": "A1", "title": "人", "prompt": "一个人"}],
                "shots": [{"id": "S01", "duration": 45, "prompt": "她回头", "images": ["A1"]}]}
        _assets, shots = collect_steps(spec)                    # 无锁：落默认包 30
        self.assertEqual(shots[0]["duration"], 30)              # 钳后值
        self.assertEqual(planned_shot_seconds(spec, "S01"), 45.0)   # 稿面值才是计划
        self.assertEqual(planned_shot_seconds(spec, "S99", 12), 12.0)
        self.assertIsNone(planned_shot_seconds({}, "S01"))

    def test_reference_task_type_follows_the_media_shape(self):
        media = [{"role": "reference_image", "url": "u"}] * 8
        self.assertEqual(reference_task_type_of(media), "reference")
        self.assertEqual(reference_task_type_of([{"role": "first_frame", "url": "u"}]), "auto")
        self.assertEqual(reference_task_type_of([]), "auto")
        profile = submit_reference_profile(media=media + [{"role": "reference_video", "url": "v"}],
                                          mode="reference", continuity="", duration=45)
        self.assertEqual(profile["duration"], 45.0)
        self.assertEqual(profile["reference_task_type"], "reference")
        self.assertEqual(profile["reference_images"], 8)
        self.assertEqual(profile["reference_videos"], 1)


class ProbeTest(unittest.TestCase):
    """探针：测不出来就返回原因，绝不信口开河给一个数。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_container_kind_reads_the_header_not_the_suffix(self):
        good = self.work / "S01.mp4"
        good.write_bytes(MP4_HEAD)
        fake = self.work / "S02.mp4"
        fake.write_bytes(b"mp4")
        self.assertEqual(media_container_kind(good), "mp4")
        self.assertEqual(media_container_kind(fake), "")
        self.assertEqual(media_container_kind(self.work / "missing.mp4"), "")

    def test_ffprobe_on_garbage_returns_none(self):
        broken = self.work / "broken.mp4"
        broken.write_bytes(b"mp4")
        self.assertIsNone(ffprobe_seconds(broken))          # 不抛，也不编
        self.assertIsNone(ffprobe_seconds(self.work / "nope.mp4"))
        self.assertIsNone(ffprobe_seconds(broken, ffprobe=""))   # 明确没有工具

    @unittest.skipIf(not (shutil.which("ffmpeg") or Path.home().joinpath(".local/bin/ffmpeg").is_file()),
                     "本机没有 ffmpeg")
    @unittest.skipIf(not (shutil.which("ffprobe") or Path.home().joinpath(".local/bin/ffprobe").is_file()),
                     "本机没有 ffprobe")
    def test_ffprobe_measures_a_real_clip(self):
        """真容器 + 真 ffprobe：整条探针链（不只是 mock）能读出秒数。"""
        ffmpeg = shutil.which("ffmpeg") or str(Path.home() / ".local" / "bin" / "ffmpeg")
        target = self.work / "real.mp4"
        proc = __import__("subprocess").run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "testsrc=size=128x72:rate=25", "-t", "2", "-pix_fmt", "yuv420p", str(target)],
            stdout=__import__("subprocess").PIPE, stderr=__import__("subprocess").STDOUT, text=True)
        if proc.returncode != 0 or not target.is_file():
            self.skipTest("ffmpeg 没能生成测试片：%s" % (proc.stdout or "")[-200:])
        self.assertEqual(media_container_kind(target), "mp4")
        seconds = ffprobe_seconds(target)
        self.assertIsNotNone(seconds)
        self.assertAlmostEqual(seconds, 2.0, delta=0.25)
        got, reason, source = measure_clip_seconds(target)
        self.assertEqual(reason, "")
        self.assertEqual(source, "ffprobe")
        self.assertAlmostEqual(got, seconds, delta=0.001)
        # 真文件 + 请求 2 秒 → 过；请求 5 秒 → 短了 3 秒，必须响。
        usage = {"recorded": False}
        ok = reconcile_clip_duration(requested=2, actual=got, usage=usage, profile=_profile(
            duration=2.0), name=target.name, container="mp4")
        self.assertEqual(ok["status"], "ok")
        bad = reconcile_clip_duration(requested=5, actual=got, usage=usage,
                                      profile=_profile(duration=5.0), name=target.name,
                                      container="mp4")
        self.assertEqual(bad["status"], "short")


class AcceptHookTest(unittest.TestCase):
    """接在 ``download`` 那一格上的动作：落盘 usage、量实测、写 run_state、该停就停。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        (self.work / "outputs" / "clips").mkdir(parents=True)
        self.clip = self.work / "outputs" / "clips" / "S01.mp4"

    def tearDown(self):
        self.tmp.cleanup()

    def _ctx(self, **kwargs):
        return RenderContext(self.work, project_id="accept-%s" % id(self),
                            sleeper=_noop_sleep, **kwargs)

    def _task(self, usage=None):
        payload = {"id": "vid-1", "status": "completed", "url": "https://cdn/x.mp4"}
        if usage is not None:
            payload["usage"] = usage
        return RemoteTask(payload)

    def test_blocked_case_persists_usage_and_pauses(self):
        """① + 落盘：请求 45 / 实测 30.042 → 拦下，且 usage 与判定事后查得到。"""
        self.clip.write_bytes(MP4_HEAD)
        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", _profile())
        state = ctx.load_locked()
        state["steps"]["S01"]["remote_task_id"] = "vid-1"
        ctx.write_locked()
        usage = {"duration": 30, "output_video_duration": 30, "input_video_duration": 0,
                 "fps": 24, "SR": 720, "ratio": "16:9"}
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 30.042):
            with self.assertRaises(GenerationBlocked) as box:
                accept_downloaded_clip(ctx, "S01", self._task(usage), self.clip)
        text = str(box.exception)
        self.assertIn("45", text)
        self.assertIn("30.042", text)
        self.assertIn("reference_task_type=reference", text)
        self.assertIn("参考图 8 张", text)
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["usage"]["output_video_duration"], 30)
        self.assertEqual(step["usage"]["fps"], 24)
        self.assertEqual(step["measured_seconds"], 30.042)
        self.assertEqual(step["duration_check"]["status"], "short")
        self.assertEqual(step["duration_check"]["kind"], "provider")
        self.assertEqual(step["duration_check"]["reference_images"], 8)
        self.assertEqual(step["status"], "failed")
        state = load_run_state(self.work)
        self.assertTrue(state["paused"])
        self.assertEqual(state["clip_seconds"], {"S01": 30.042})
        # 不重发的底气：那一发的任务号还在，续跑只会查同一个任务，不会再提交一次。
        self.assertEqual(step["remote_task_id"], "vid-1")
        self.assertTrue(step["submit_profile"]["duration"] == 45.0)

    def test_within_container_slack_passes_and_is_recorded(self):
        """② 45 / 45.042 → 放行，但实测值仍然落盘给下游。"""
        self.clip.write_bytes(MP4_HEAD)
        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", _profile())
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 45.042):
            record = accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        self.assertEqual(record["status"], "ok")
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["measured_seconds"], 45.042)
        self.assertEqual(step["duration_check"]["status"], "ok")
        self.assertEqual(step["status"], "pending")            # 没被改成 failed
        self.assertFalse(load_run_state(self.work).get("paused"))
        self.assertIn("秒数对账通过", (self.work / "outputs" / "render.log").read_text(encoding="utf-8"))

    def test_unmeasurable_video_file_is_an_error(self):
        """⑤ 有容器签名却读不出时长 → 报错，不静默放行。"""
        self.clip.write_bytes(MP4_HEAD)
        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", _profile())
        with patch("end.render_loop._ffprobe_bin", lambda: ""), \
                patch("end.render_loop._ffmpeg_bin", lambda: None):
            with self.assertRaises(GenerationBlocked) as box:
                accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        self.assertIn("测不出这一发成片的实际秒数", str(box.exception))
        self.assertIn("本机没有 ffprobe", str(box.exception))
        check = load_run_state(self.work)["steps"]["S01"]["duration_check"]
        self.assertEqual(check["status"], "unmeasured")
        self.assertEqual(check["kind"], "probe")
        self.assertIsNone(check["actual"])
        self.assertEqual(load_run_state(self.work)["clip_seconds"], {"S01": None})

    def test_missing_download_file_is_not_passed_quietly(self):
        """厂商说成功了、本地却没有文件：也是"测不出"这一类，不能默默当成一条成片。"""
        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", _profile())
        with patch("end.render_loop._ffprobe_bin", lambda: ""), \
                patch("end.render_loop._ffmpeg_bin", lambda: None):
            with self.assertRaises(GenerationBlocked):
                accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        check = load_run_state(self.work)["steps"]["S01"]["duration_check"]
        self.assertEqual(check["status"], "unmeasured")
        self.assertIn("落盘文件不存在", check["probe_reason"])

    def test_legacy_task_without_usage_attribute_is_unchanged(self):
        """⑥ 老项目 / 别的平台：没有 usage 属性、字节不是视频容器 → 不拦、不造值，只留痕。"""
        self.clip.write_bytes(b"mp4")                    # 老夹具与占位下载就是这个形状

        class Legacy(object):                            # 老 RemoteTask / 别的平台的任务对象
            id = "vid-old"
            status = "completed"
            url = "https://other/y.mp4"

        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", _profile(duration=5.0))
        with patch("end.render_loop._ffprobe_bin", lambda: ""), \
                patch("end.render_loop._ffmpeg_bin", lambda: None):
            record = accept_downloaded_clip(ctx, "S01", Legacy(), self.clip)
        self.assertEqual(record["status"], "skipped")
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["usage"], {"recorded": False})
        self.assertIsNone(step["measured_seconds"])
        self.assertEqual(step["status"], "pending")            # 行为不变：没被标失败
        self.assertFalse(load_run_state(self.work).get("paused"))
        self.assertIn("这一发没有对账", (self.work / "outputs" / "render.log").read_text(encoding="utf-8"))

    def test_injected_probe_is_used_and_fabrication_stays_out(self):
        """注入钩子（``duration_of``）优先；没有的字段一律「未记录」而不是 0。"""
        self.clip.write_bytes(MP4_HEAD)
        ctx = self._ctx(duration_of=lambda path: 30.042)
        _remember_submit_profile(ctx, "S01", _profile())
        with self.assertRaises(GenerationBlocked) as box:
            accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        record = box.exception.decision["duration_check"]
        self.assertEqual(record["actual"], 30.042)
        self.assertEqual(record["source"], "injected")
        self.assertEqual(record["status"], "short")
        self.assertIn("reference_task_type=reference", record["message"])
        self.assertIn("参考图 8 张", record["message"])
        self.assertIn("厂商 usage：未记录", record["message"])
        for invented in ("SR=0", "fps=0", "output_video_duration=0", "output_video_duration=45"):
            self.assertNotIn(invented, record["message"])

    def test_probe_number_without_a_video_container_is_not_trusted(self):
        """老夹具 / 外部探针给一个数、字节却不是视频容器 → 只留痕，不报"云端少给"。"""
        self.clip.write_bytes(b"mp4")
        ctx = self._ctx(duration_of=lambda path: 30.042)
        _remember_submit_profile(ctx, "S01", _profile())
        record = accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        self.assertEqual(record["status"], "skipped")
        self.assertEqual(load_run_state(self.work)["steps"]["S01"]["status"], "pending")
        self.assertFalse(load_run_state(self.work).get("paused"))

    def test_declared_and_planned_clamp_are_both_spelled_out(self):
        """分镜 45 / 提交 30 / 实测 15.042：钳位那一段必须写在同一条文案里。"""
        self.clip.write_bytes(MP4_HEAD)
        ctx = self._ctx()
        _remember_submit_profile(ctx, "S01", dict(_profile(duration=30.0), planned=45.0))
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 15.042):
            with self.assertRaises(GenerationBlocked) as box:
                accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        text = str(box.exception)
        self.assertIn("请求 30 秒", text)
        self.assertIn("15.042", text)
        self.assertIn("分镜写的是 45 秒", text)
        self.assertIn("提交前被钳位", text)
        check = load_run_state(self.work)["steps"]["S01"]["duration_check"]
        self.assertEqual(check["planned"], 45.0)
        self.assertEqual(check["requested"], 30.0)

    def test_requested_seconds_fall_back_to_the_spec(self):
        """断点续跑没重走 submit：请求秒数从 spec 取（与提交同源），门照样能响。"""
        self.clip.write_bytes(MP4_HEAD)
        spec = {"title": "t", "assets": [{"id": "A1", "title": "人", "prompt": "一个人"}],
                "shots": [{"id": "S01", "duration": 45, "prompt": "她回头", "images": ["A1"]}]}
        (self.work / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        ctx = self._ctx()
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 15.042):
            with self.assertRaises(GenerationBlocked) as box:
                accept_downloaded_clip(ctx, "S01", self._task(), self.clip)
        text = str(box.exception)
        # 没带路线锁的 collect_steps 会把 45 钳成 30：请求秒数取的是**真发出去**那一份，
        # 稿面 45 也不能丢，两条都写在文案里。
        self.assertIn("请求 30 秒", text)
        self.assertIn("15.042", text)
        self.assertIn("分镜写的是 45 秒", text)
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertIn("reference_task_type=未记录", step["error"])   # 没记就是没记，不猜 auto


class JoinLedgerTest(unittest.TestCase):
    """③：拼接前拿到的数据结构（每发实测秒数 + 台账），字幕与 P5 读同一份。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.clips = [self.work / "outputs" / "clips" / name for name in ("S01.mp4", "S02.mp4")]
        for clip in self.clips:
            clip.parent.mkdir(parents=True, exist_ok=True)
            clip.write_bytes(MP4_HEAD)
        self.ctx = RenderContext(self.work, project_id="ledger-1", sleeper=_noop_sleep)
        save_run_state(self.work, {"phase": "videos", "steps": {
            "S01": dict(blank_step("video"), status="done", measured_seconds=30.042,
                        submit_profile=_profile(duration=45.0),
                        duration_check={"status": "short", "requested": 45.0, "actual": 30.042}),
            "S02": dict(blank_step("video"), status="done", measured_seconds=15.042,
                        submit_profile={"duration": 15.0, "reference_task_type": "auto",
                                        "reference_images": 1, "reference_videos": 0}),
        }, "clip_seconds": {"S01": 30.042, "S02": 15.042}})

    def tearDown(self):
        self.tmp.cleanup()

    def test_maps_key_both_paths_and_names(self):
        measured = clip_seconds_map(self.ctx, self.clips)
        self.assertEqual(measured[str(self.clips[0])], 30.042)
        self.assertEqual(measured["S02.mp4"], 15.042)
        self.assertEqual(requested_seconds_map(self.ctx, self.clips)[str(self.clips[1])], 15.0)

    def test_ledger_shape_before_join(self):
        measured = clip_seconds_map(self.ctx, self.clips)
        asked = requested_seconds_map(self.ctx, self.clips)
        ledger = clip_seconds_ledger(self.clips, measured, requested=asked)
        self.assertEqual(ledger["clip_count"], 2)
        self.assertEqual(ledger["measured_total"], 45.084)       # 两条拼起来的真实成片时长
        self.assertEqual(ledger["requested_total"], 60.0)
        self.assertEqual(ledger["missing"], [])
        self.assertEqual([row["seconds"] for row in ledger["per_clip"]], [30.042, 15.042])
        self.assertEqual([row["requested"] for row in ledger["per_clip"]], [45.0, 15.0])
        self.assertEqual(ledger["tolerance"], 0.5)

    def test_ledger_never_invents_a_missing_measurement(self):
        measured = {str(self.clips[0]): 30.042}                  # S02 没测出来
        ledger = clip_seconds_ledger(self.clips, measured, requested={"S02.mp4": 15.0})
        self.assertIsNone(ledger["measured_total"])               # 缺一发就不假装知道总长
        self.assertEqual(ledger["missing"], ["S02.mp4"])
        self.assertEqual(ledger["per_clip"][1]["seconds"], None)
        self.assertEqual(ledger["per_clip"][1]["requested"], 15.0)

    def test_join_clips_reports_the_ledger_after_dedupe(self):
        target = self.work / "outputs" / "joined.mp4"
        rows = []
        measured = clip_seconds_map(self.ctx, self.clips)
        with patch("end.render.ffmpeg.ffmpeg_join", lambda clips, path, aspect: Path(path).write_bytes(b"joined")):
            from end.render import ffmpeg as rffmpeg
            rffmpeg.join_clips(self.clips + [self.clips[0]], target, aspect="9:16",
                              measured=measured, report=rows)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["clip_count"], 2)                # 同一路径不会算两遍
        self.assertEqual(rows[0]["measured_total"], 45.084)
        self.assertTrue(target.is_file())


class PipelineTest(unittest.TestCase):
    """整条出片链：门真的响在拼接之前，而且不重发那一发已计费的请求。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self._env = {"AIVIDEO_PUBLIC_BASE": os.environ.get("AIVIDEO_PUBLIC_BASE"),
                     "AIVIDEO_IMAGE_STORE": os.environ.get("AIVIDEO_IMAGE_STORE")}
        os.environ["AIVIDEO_PUBLIC_BASE"] = "http://203.0.113.10:8787"
        os.environ["AIVIDEO_IMAGE_STORE"] = "local"
        write_locks(self.work, {"route": {"pack": "happywan-45"}, "aspect": "9:16"})

    def tearDown(self):
        self.tmp.cleanup()
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _spec(self, seconds=45):
        assets = [{"id": "A%s" % index, "title": "参考%s" % index, "prompt": "参考图%s" % index}
                  for index in range(1, 9)]
        return {"title": "带货", "aspect_ratio": "9:16", "assets": assets,
                "shots": [{"id": "S01", "duration": seconds, "prompt": "她把盒子打开",
                           "images": [asset["id"] for asset in assets]}]}

    def _cr(self, usage):
        class CR(FakeCR):
            def poll_video(self, task, timeout=60):
                return RemoteTask({"id": task.id, "status": "completed",
                                   "url": "https://cdn.example/%s.mp4" % task.id,
                                   "usage": usage}) if usage is not None else RemoteTask(
                    {"id": task.id, "status": "completed",
                     "url": "https://cdn.example/%s.mp4" % task.id})

            def download_video(self, task, dest, timeout=300):
                path = Path(dest)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(MP4_HEAD)
                return path
        return CR()

    def _locks(self, pack):
        """显式声明路线身份：**没有身份**与**有身份**是两条不同的判定，不靠缺文件意外落默认包。"""
        write_locks(self.work, {"route": {"pack": pack}, "aspect": "9:16"})

    def _identity_free(self):
        from end.locks import locks_path

        path = locks_path(self.work)
        if path.is_file():
            path.unlink()

    # ---------------- 有身份：happywan-45，稿面 45 = 请求 45 ----------------

    def test_identity_present_full_length_reaches_the_join(self):
        """有身份（happywan-45）：稿面 45 → 请求 45 → 成片 45.042 → ``ok`` 并走到 join。"""
        cr = self._cr({"duration": 45, "output_video_duration": 45, "input_video_duration": 0,
                       "fps": 24, "SR": 720, "ratio": "16:9"})
        calls = []

        def fake_join(clips, target, joiner=None, aspect="", measured=None, report=None):
            calls.append({"clips": [Path(clip).name for clip in clips],
                          "measured": dict(measured or {}),
                          "requested": len(clips)})
            if report is not None:
                report.append(clip_seconds_ledger(
                    clips, measured, requested=requested_seconds_map_of(clips)))

        def requested_seconds_map_of(clips):
            return {str(clip): 45.0 for clip in clips}

        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 45.042), \
                patch("end.render_loop.join_clips", fake_join):
            result = run_local_pipeline(self._spec(), self.work, icreat=FakeICreat(), cr=cr,
                                        sleeper=_noop_sleep)
        self.assertEqual(result["video_file"], "joined.mp4")
        self.assertEqual(cr.submits[0]["duration"], 45)              # 身份传进来了，没被钳
        state = load_run_state(self.work)
        step = state["steps"]["S01"]
        self.assertEqual(step["duration_check"]["status"], "ok")
        self.assertEqual(step["duration_check"]["kind"], "")
        self.assertEqual(step["measured_seconds"], 45.042)
        self.assertEqual(step["submit_profile"]["planned"], 45.0)
        self.assertEqual(step["submit_profile"]["duration"], 45.0)
        self.assertEqual(state["clip_seconds"], {"S01": 45.042})
        self.assertFalse(state.get("paused"))
        self.assertEqual(calls[0]["clips"], ["S01.mp4"])             # 拼接前就拿到真秒数
        self.assertEqual(calls[0]["measured"]["S01.mp4"], 45.042)
        ledger = state["steps"]["join"]["duration_ledger"]
        self.assertEqual(ledger["measured_total"], 45.042)
        self.assertEqual(ledger["requested_total"], 45.0)
        self.assertEqual(ledger["missing"], [])

    def test_short_delivery_stops_before_the_join(self):
        """① 的整链形状（有身份）：请求 45 / 实测 15.042 → 拦在拼接之前，只发过一发。"""
        cr = self._cr({"duration": 15, "output_video_duration": 15, "input_video_duration": 0,
                       "fps": 24, "SR": 720, "ratio": "16:9"})
        joined = self.work / "outputs" / "joined.mp4"
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 15.042):
            with self.assertRaises(GenerationBlocked) as box:
                run_local_pipeline(self._spec(), self.work, icreat=FakeICreat(), cr=cr,
                                   sleeper=_noop_sleep)
        text = str(box.exception)
        self.assertEqual(len(cr.submits), 1)                       # 不重试：只发过一发
        self.assertEqual(cr.submits[0]["duration"], 45)
        self.assertFalse(joined.exists())                          # 停在拼接之前
        self.assertIn("请求 45 秒", text)
        self.assertIn("15.042", text)
        self.assertIn("差 -29.958 秒", text)
        self.assertIn("reference_task_type=reference", text)
        self.assertIn("参考图 %d 张" % len(cr.submits[0]["images"]), text)
        self.assertIn("厂商 usage：声明 output_video_duration=15 秒", text)
        self.assertIn("判定：云端少给", text)
        self.assertNotIn("提交前被钳位", text)                      # 有身份 → 不该出现钳位归因
        state = load_run_state(self.work)
        self.assertTrue(state["paused"])
        self.assertEqual(state["clip_seconds"], {"S01": 15.042})
        step = state["steps"]["S01"]
        self.assertEqual(step["duration_check"]["status"], "short")
        self.assertEqual(step["duration_check"]["kind"], "provider")
        self.assertEqual(step["usage"]["output_video_duration"], 15)
        self.assertTrue(step["remote_task_id"])                    # 任务号留着 = 续跑不再提交
        self.assertNotIn("join", state.get("steps") or {})

    def test_thirty_second_pack_agrees_plan_and_request(self):
        """路线 30 + 稿面也写 30：计划与请求同源，45 秒那条门不会误伤在窗内的正常项目。"""
        self._locks("wan3-30")
        cr = self._cr({"duration": 30, "output_video_duration": 30, "input_video_duration": 0,
                       "fps": 24, "SR": 720, "ratio": "16:9"})
        joined = self.work / "outputs" / "joined.mp4"
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 30.042):
            result = run_local_pipeline(self._spec(30), self.work, icreat=FakeICreat(), cr=cr,
                                        sleeper=_noop_sleep)
        self.assertEqual(result["video_file"], "joined.mp4")
        self.assertTrue(joined.exists())
        self.assertEqual(cr.submits[0]["duration"], 30)
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["duration_check"]["status"], "ok")
        self.assertEqual(step["submit_profile"]["planned"], step["submit_profile"]["duration"])

    def test_over_window_plan_is_clamped_even_with_an_identity(self):
        """有身份也一样：稿面 45 落在 30 路线上被钳 → 计划 ≠ 请求，这条门照样拦。"""
        self._locks("wan3-30")
        cr = self._cr({"duration": 30, "output_video_duration": 30, "input_video_duration": 0,
                       "fps": 24, "SR": 720, "ratio": "16:9"})
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 30.042):
            with self.assertRaises(GenerationBlocked) as box:
                run_local_pipeline(self._spec(45), self.work, icreat=FakeICreat(), cr=cr,
                                   sleeper=_noop_sleep)
        self.assertIn("分镜写的是 45 秒", str(box.exception))
        self.assertIn("提交前被钳位", str(box.exception))
        self.assertEqual(load_run_state(self.work)["steps"]["S01"]["duration_check"]["status"],
                         "clamped")
        self.assertFalse((self.work / "outputs" / "joined.mp4").exists())

    # ---------------- 没有身份：计划 ≠ 请求 = 自己的账不平，照拦 ----------------

    def test_missing_identity_blocks_as_clamped(self):
        """无身份（没有 locks.json）：稿面 45 被默认包钳成 30 提交、厂商给 30.042 → ``clamped`` 拦。"""
        self._identity_free()
        cr = self._cr({"duration": 30, "output_video_duration": 30, "input_video_duration": 0,
                       "fps": 24, "SR": 720, "ratio": "16:9"})
        joined = self.work / "outputs" / "joined.mp4"
        with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 30.042):
            with self.assertRaises(GenerationBlocked) as box:
                run_local_pipeline(self._spec(), self.work, icreat=FakeICreat(), cr=cr,
                                   sleeper=_noop_sleep)
        text = str(box.exception)
        # 这道门**不该**在提交前响：夹具全程没有身份，守卫两侧重算都落默认包、算出同一个 30，
        # 没有不等式可抓。此时唯一还能发现"稿面 45 / 实际 30"的地方就是下载后对账
        # （`planned_duration` 是钳位前的稿面值）。两道门是互补，不是重复。
        self.assertEqual(cr.submits[0]["duration"], 30)
        self.assertIn("提交前被钳位", text)
        self.assertIn("分镜写的是 45 秒", text)
        self.assertIn("先查调用方有没有把 locks 传进 `collect_steps`", text)
        self.assertNotIn("判定：云端少给", text)
        self.assertFalse(joined.exists())
        step = load_run_state(self.work)["steps"]["S01"]
        self.assertEqual(step["duration_check"]["status"], "clamped")
        self.assertEqual(step["duration_check"]["kind"], "local")

    def test_guard_fires_only_when_identity_is_lost_midway(self):
        """守卫单测：ctx 有身份、镜头值却没带身份算出来 → 提交前就拦（一分钱不花）。

        这才是 79e5e6284835 的真实形状：`run_local_pipeline` 手里有 `project_locks`，
        而 `find_shot` 里的 `collect_steps(spec)` 没传，于是稿面 45 被压成 30。
        守卫两侧用的是**不同**的 locks，所以看得见这个不等式。
        """
        from end.render_loop import guard_planned_vs_requested

        unit = "## 【封装单元 1/1】\nduration: 45\n总体描述:\n测试\n"
        current = {"id": "S01", "duration": 30, "prompt": unit}
        with self.assertRaises(GenerationBlocked) as box:
            guard_planned_vs_requested(current, {"route": "happywan-45"}, "S01")
        text = str(box.exception)
        self.assertIn("提交前就被拦下", text)
        self.assertIn("带路线身份重算是 45 秒", text)
        self.assertIn("这次要按 30 秒发", text)
        self.assertIn("没把 locks 传给 `collect_steps`", text)

    def test_guard_stays_silent_when_identity_is_uniformly_absent(self):
        """两侧都没身份 → 没有不等式可抓，守卫不许凭空拦（那是下载后那道门的活）。"""
        from end.render_loop import guard_planned_vs_requested

        unit = "## 【封装单元 1/1】\nduration: 45\n总体描述:\n测试\n"
        guard_planned_vs_requested({"id": "S01", "duration": 30, "prompt": unit}, {}, "S01")

    def test_guard_does_not_override_the_four_doors_on_over_window_plans(self):
        """稿面本身超窗是四道门与 `feed_duration_failures` 的职责，守卫不越权。"""
        from end.render_loop import guard_planned_vs_requested

        unit = "## 【封装单元 1/1】\nduration: 45\n总体描述:\n测试\n"
        guard_planned_vs_requested({"id": "S01", "duration": 30, "prompt": unit},
                                   {"route": "wan3-30"}, "S01")


class ClampedVerdictTest(unittest.TestCase):
    """计划值 ≠ 请求值本身就是事故（与云端给得对不对无关）。"""

    def test_matching_delivery_but_clamped_request_is_still_blocked(self):
        record = reconcile_clip_duration(requested=30, actual=30.042, usage={"recorded": False},
                                         profile=_profile(duration=30.0, planned=45.0),
                                         name="S01.mp4", container="mp4", source="ffprobe")
        self.assertEqual(record["status"], "clamped")
        self.assertEqual(record["kind"], "local")
        self.assertIn("提交前被钳位", record["message"])
        self.assertIn("先查调用方有没有把 locks 传进 `collect_steps`", record["message"])
        self.assertIn("请求 30 秒", record["message"])
        self.assertIn("30.042", record["message"])
        self.assertIn("参考图 8 张", record["message"])
        self.assertNotIn("判定：云端少给", record["message"])

    def test_plan_equal_to_request_stays_ok(self):
        record = reconcile_clip_duration(requested=45, actual=45.042, usage={"recorded": False},
                                         profile=_profile(duration=45.0, planned=45.0),
                                         name="S01.mp4", container="mp4", source="ffprobe")
        self.assertEqual(record["status"], "ok")
        self.assertEqual(record["message"], "")

    def test_clamped_is_in_the_blocking_set(self):
        """这条被拦下的判定不能只是文案好看：它必须在拦下集里。"""
        self.assertIn("clamped", CLIP_DURATION_ACCEPT_STATUSES)
        self.assertIn("short", CLIP_DURATION_ACCEPT_STATUSES)
        self.assertNotIn("skipped", CLIP_DURATION_ACCEPT_STATUSES)

    def test_hook_raises_for_a_clamped_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "outputs" / "clips").mkdir(parents=True)
            clip = work / "outputs" / "clips" / "S01.mp4"
            clip.write_bytes(MP4_HEAD)
            ctx = RenderContext(work, project_id="clamp-hook", sleeper=_noop_sleep)
            _remember_submit_profile(ctx, "S01", _profile(duration=30.0, planned=45.0))
            task = RemoteTask({"id": "v1", "status": "completed",
                               "usage": {"output_video_duration": 30}})
            with patch("end.render_loop._ffprobe_bin", lambda: "/usr/bin/ffprobe"), \
                    patch("end.render_loop.ffprobe_seconds", lambda path, ffprobe=None: 30.042):
                with self.assertRaises(GenerationBlocked) as box:
                    accept_downloaded_clip(ctx, "S01", task, clip)
            state = load_run_state(work)
            self.assertEqual(state["steps"]["S01"]["status"], "failed")
            self.assertTrue(state["paused"])
            self.assertEqual(state["steps"]["S01"]["duration_check"]["status"], "clamped")
            self.assertIn("提交前被钳位", str(box.exception))


if __name__ == "__main__":
    unittest.main()
