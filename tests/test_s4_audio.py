"""S4：参考音频的发布通道、按路线包的闸门，以及提交前的地址时效。

不联网：OSS/COS 的 PUT 一律 patch ``urllib.request.urlopen``，音频字节现造。
"""

import json
import os
import shutil
import struct
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
from unittest.mock import patch

from end.asset_io import (
    AUDIO_FORMATS,
    audio_probe,
    audio_ref_limits,
    check_reference_audio,
    publish_reference_audio,
    reference_audio_name,
)
from end.image_store import ImageStoreError, LocalImageStore, OssImageStore
from end.image_store import store as store_module
from end.workflow_from_spec import build_shot_workflow, build_workflow


HOST = "https://demo-bucket.oss-cn-hangzhou.aliyuncs.com"
WAV_NAME = "配音1.wav"
MP3_NAME = "配音2.mp3"


def wav_bytes(seconds=2.0, rate=16000, channels=1):
    frames = int(seconds * rate)
    data = b"\x00\x00" * (frames * channels)
    header = (
        b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * 2, channels * 2, 16)
    )
    return header + b"data" + struct.pack("<I", len(data)) + data


def mp3_bytes(frames=172, bitrate=128, rate=44100, xing=True):
    """能被我自己的解析器读出来的最小 mp3：一串 MPEG1 Layer III 帧 + Xing 帧数表。"""
    bitrate_index = {32: 1, 40: 2, 48: 3, 56: 4, 64: 5, 80: 6, 96: 7, 112: 8, 128: 9,
                     160: 10, 192: 11, 224: 12, 256: 13, 320: 14}[bitrate]
    rate_index = {44100: 0, 48000: 1, 32000: 2}[rate]
    head = bytes([0xFF, 0xFB, (bitrate_index << 4) | (rate_index << 2), 0xC4])  # 单声道
    size = int(144000 * bitrate / rate)
    out = bytearray()
    for index in range(frames):
        frame = bytearray(head) + bytearray(size - len(head))
        if index == 0 and xing:
            offset = 4 + 17  # MPEG1 单声道的 side info 是 17 字节
            frame[offset:offset + 4] = b"Xing"
            frame[offset + 4:offset + 8] = (1).to_bytes(4, "big")       # frames flag
            frame[offset + 8:offset + 12] = frames.to_bytes(4, "big")
        out += frame
    return bytes(out)


def signed_oss_url(key, expires_at):
    return "%s/%s?OSSAccessKeyId=LTAI_DEMO_KEY&Expires=%d&Signature=abc%%3D" % (HOST, key, expires_at)


class _NoNetworkStore(object):
    """任何一次上传都会炸的 store——用来证明判据跑在网络之前。"""

    def __init__(self):
        self.calls = []

    def save_audio(self, project_id, filename, payload):
        self.calls.append(("save_audio", project_id, filename, len(payload)))
        raise AssertionError("判据没通过就不该走到上传")

    def ensure_audio(self, project_id, filename, source=None):
        self.calls.append(("ensure_audio", project_id, filename, source))
        raise AssertionError("判据没通过就不该走到上传")


class _RecordingStore(object):
    def __init__(self, url=None):
        self.calls = []
        self.url = url or "https://demo-bucket.oss/x.wav"

    def save_audio(self, project_id, filename, payload):
        self.calls.append(("save_audio", project_id, filename, len(payload)))
        return self.url

    def ensure_audio(self, project_id, filename, source=None):
        self.calls.append(("ensure_audio", project_id, filename, source))
        return self.url


def _fake_ok_open(calls):
    class _Response(object):
        status = 200

        def read(self, _limit=0):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def opener(request, timeout=None):
        calls.append((request, timeout))
        return _Response()

    return opener


class AudioChannelShapeTest(unittest.TestCase):
    """① wav / mp3 发得出去；m4a 被拒且理由说清。"""

    def _store(self, root="."):
        return OssImageStore(
            bucket="demo-bucket",
            domain=HOST + "/",
            root=root,
            access_key_id="LTAI_DEMO_KEY",
            access_key_secret="demoSecret",
        )

    def test_wav_and_mp3_publish_under_the_audio_prefix(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        store = self._store(root)
        calls = []
        with patch("end.image_store.store.urllib.request.urlopen", _fake_ok_open(calls)):
            signed = store.save_audio("fffdd6d6b188", WAV_NAME, wav_bytes(1.0))
            mp3 = store.save_audio("fffdd6d6b188", MP3_NAME, mp3_bytes(43))
        self.assertEqual(len(calls), 2)
        request, _timeout = calls[0]
        self.assertEqual(request.get_method(), "PUT")
        # 命名与图片/视频同形：projects/<pid>/<folder>/<name>
        encoded = quote(WAV_NAME, safe="")
        self.assertEqual(request.full_url.split("?")[0],
                         HOST + "/projects/fffdd6d6b188/audio/" + encoded)
        self.assertEqual(request.get_header("Content-type"), "audio/x-wav")
        self.assertEqual(calls[1][0].get_header("Content-type"), "audio/mpeg")
        # save_audio 回的是**当下就能打开**的地址（私有桶 = presign 过的），不是裸规范地址。
        params = {name: values[0] for name, values in parse_qs(urlparse(signed).query).items()}
        self.assertEqual(params.get("OSSAccessKeyId"), "LTAI_DEMO_KEY")
        self.assertTrue(params.get("Signature"))
        self.assertGreater(int(params["Expires"]), int(time.time()))
        self.assertEqual(store.persistent_url(signed), HOST + "/projects/fffdd6d6b188/audio/" + encoded)
        self.assertEqual(store.persistent_url(mp3),
                         HOST + "/projects/fffdd6d6b188/audio/" + quote(MP3_NAME, safe=""))

    def test_publish_writes_the_local_file_and_the_sidecar_marker(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        store = self._store(root)
        payload = wav_bytes(1.0)
        with patch("end.image_store.store.urllib.request.urlopen", _fake_ok_open([])):
            store.save_audio("fffdd6d6b188", "voice.wav", payload)
        path = root / "fffdd6d6b188" / "outputs" / "audio" / "voice.wav"
        marker = path.with_name(path.name + ".oss.json")
        self.assertEqual(path.read_bytes(), payload)
        self.assertTrue(marker.is_file(), "发布凭据侧车必须落在同名 .oss.json")
        body = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(body["url"], HOST + "/projects/fffdd6d6b188/audio/voice.wav")
        self.assertEqual(body["size"], len(payload))

    def test_second_ensure_resigns_without_a_second_put(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        store = self._store(root)
        source = root / "fffdd6d6b188" / "outputs" / "audio" / "voice.wav"
        source.parent.mkdir(parents=True)
        source.write_bytes(wav_bytes(1.0))
        calls = []
        with patch("end.image_store.store.urllib.request.urlopen", _fake_ok_open(calls)):
            first = store.ensure_audio("fffdd6d6b188", "voice.wav", source=str(source))
            again = store.ensure_audio("fffdd6d6b188", "voice.wav", source=str(source))
        self.assertEqual(len(calls), 1, "凭据对得上就只重签，不再 PUT 一次")
        canonical = HOST + "/projects/fffdd6d6b188/audio/voice.wav"
        self.assertEqual(store.persistent_url(first), canonical)
        self.assertEqual(store.persistent_url(again), canonical)
        self.assertIn("Signature=", again)  # 同秒内 presign 是确定的：判据是"没有第二次 PUT"

    def test_m4a_is_refused_with_an_audio_specific_reason(self):
        store = self._store(Path("."))
        with self.assertRaises(ImageStoreError) as raised:
            store.publish_audio("fffdd6d6b188", "voice.m4a", b"fake")
        message = str(raised.exception)
        self.assertIn("音频", message)
        self.assertIn("wav", message)
        self.assertIn("mp3", message)
        self.assertNotIn("图片", message)
        for name in ("voice.aac", "voice.flac", "voice.ogg"):
            with self.assertRaises(ImageStoreError):
                store.publish_audio("fffdd6d6b188", name, b"fake")
        self.assertEqual(AUDIO_FORMATS, ("wav", "mp3"))

    def test_image_channel_stops_calling_audio_a_picture(self):
        """改前：x.mp3 走 publish() 报的是「图片文件名无效」——文案按类型说话。"""
        store = self._store(Path("."))
        with self.assertRaises(ImageStoreError) as raised:
            store.publish("fffdd6d6b188", "x.mp3", b"\xff\xf3")
        message = str(raised.exception)
        self.assertIn("音频", message)
        self.assertIn("publish_audio", message)
        with self.assertRaises(ImageStoreError) as video:
            store.publish("fffdd6d6b188", "x.mp4", b"\x00")
        self.assertIn("视频", str(video.exception))
        with self.assertRaises(ImageStoreError) as clip:
            store.publish_clip("fffdd6d6b188", "x.wav", b"RIFF")
        self.assertIn("音频", str(clip.exception))

    def test_local_store_audio_lands_in_its_own_folder(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        store = LocalImageStore(base="http://43.132.225.71:8787/", root=root)
        url = store.save_audio("fffdd6d6b188", "voice.wav", wav_bytes(0.5))
        self.assertEqual(url, "http://43.132.225.71:8787/media/projects/fffdd6d6b188/audio/voice.wav")
        self.assertEqual((root / "fffdd6d6b188" / "outputs" / "audio" / "voice.wav").read_bytes(),
                         wav_bytes(0.5))
        self.assertTrue(store.owns_url(url))
        # 本地/公共读桶没有 TTL：refresh 原样返回，时效判据据此放行。
        self.assertEqual(store.refresh_url(url), url)
        self.assertIsNone(_remaining(url))

    def test_invalid_stems_still_rejected_on_audio_channel(self):
        store = self._store(Path("."))
        for name in ("../x.wav", "sub/x.wav", "_x.wav", ""):
            with self.assertRaises(ImageStoreError):
                store.publish_audio("fffdd6d6b188", name, b"RIFF")


def _remaining(url):
    from AI.qwen_api.video import url_remaining_s

    return url_remaining_s(url)


class RoutePackCapsTest(unittest.TestCase):
    """③④ 条数与总时长只认路线包；包读不到 = 报错，不是回落常数。"""

    def happywan(self):
        return audio_ref_limits("happywan-45")

    def wan3(self):
        return audio_ref_limits("wan3-30")

    def test_caps_come_from_the_pack_not_a_constant(self):
        happy, wan = self.happywan(), self.wan3()
        self.assertEqual((happy["pack_id"], happy["count"], happy["total_s"]), ("happywan-45", 10, 45.0))
        self.assertEqual(happy["file_bytes"], 15 * 1024 * 1024)
        self.assertEqual((wan["pack_id"], wan["count"]), ("wan3-30", 5))
        # wan3-30 的包里没登记音频总时长与单文件上限 → None + undeclared，绝不编一个数。
        self.assertIsNone(wan["total_s"])
        self.assertIsNone(wan["file_bytes"])
        self.assertEqual(sorted(wan["undeclared"]), ["audio_file_mb", "audio_total_s"])
        # 同一串输入，两条路线答不同的数 → 证明读的是包。
        self.assertNotEqual(happy["count"], wan["count"])

    def test_count_cap_differs_by_pack(self):
        probe = {"format": "wav", "size_bytes": 4096, "duration_s": 1.0}
        for name in ("lock-value-wan3", "wan3"):
            caps = audio_ref_limits(name) if name == "wan3" else None
            if caps:
                self.assertEqual(caps["pack_id"], "wan3-30")
        happy = self.happywan()
        wan = self.wan3()
        five = [{"duration_s": 1.0} for _ in range(5)]
        ten = [{"duration_s": 1.0} for _ in range(10)]
        # 第 6 条：happywan 还有余量（包 = 10），wan3 已经到顶（包 = 5）。
        self.assertTrue(check_reference_audio(probe, happy, existing=five)["ok"])
        sixth = check_reference_audio(probe, wan, existing=five)
        self.assertFalse(sixth["ok"])
        self.assertIn("最多 5 条", sixth["reason"])
        self.assertIn("wan3-30", sixth["reason"])
        eleventh = check_reference_audio(probe, happy, existing=ten)
        self.assertFalse(eleventh["ok"])
        self.assertIn("最多 10 条", eleventh["reason"])

    def test_total_seconds_cap_comes_from_the_pack(self):
        caps = self.happywan()
        existing = [{"duration_s": 20.0}, {"duration_s": 20.0}]
        over = check_reference_audio({"format": "mp3", "size_bytes": 4096, "duration_s": 10.0},
                                     caps, existing=existing)
        self.assertFalse(over["ok"])
        self.assertIn("总时长上限 45 秒", over["reason"])
        self.assertIn("50.0 秒", over["reason"])
        fits = check_reference_audio({"format": "mp3", "size_bytes": 4096, "duration_s": 4.0},
                                     caps, existing=existing)
        self.assertTrue(fits["ok"], fits.get("reason"))

    def test_zero_audio_route_is_refused_by_name(self):
        caps = audio_ref_limits("2.5")          # seedance-prompts: limits.ref.audio = 0
        self.assertEqual(caps["pack_id"], "seedance-prompts")
        self.assertEqual(caps["count"], 0)
        verdict = check_reference_audio({"format": "wav", "size_bytes": 4096, "duration_s": 1.0}, caps)
        self.assertFalse(verdict["ok"])
        self.assertIn("不收参考音频", verdict["reason"])

    def test_unreadable_pack_raises_instead_of_falling_back(self):
        with self.assertRaises(ValueError) as raised:
            audio_ref_limits("no-such-lock-value")
        self.assertIn("认不出路线", str(raised.exception))
        with self.assertRaises(ValueError):
            audio_ref_limits(None)
        with self.assertRaises(ValueError):
            audio_ref_limits("")

    def test_publish_on_a_pack_missing_audio_cells_never_uploads(self):
        store = _NoNetworkStore()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        source = root / "voice.wav"
        source.write_bytes(wav_bytes(1.0))
        with self.assertRaises(ValueError) as raised:
            publish_reference_audio("fffdd6d6b188", source, route="wan3-30", store=store)
        self.assertIn("未登记", str(raised.exception))
        self.assertIn("audio", str(raised.exception))
        self.assertEqual(store.calls, [])

    def test_unrecognised_pack_blocks_publish_before_network(self):
        store = _NoNetworkStore()
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        source = root / "voice.wav"
        source.write_bytes(wav_bytes(1.0))
        with self.assertRaises(ValueError) as raised:
            publish_reference_audio("fffdd6d6b188", source, route="nonsense", store=store)
        self.assertIn("认不出路线", str(raised.exception))
        self.assertEqual(store.calls, [])


class AudioGateNumbersTest(unittest.TestCase):
    """② 单文件 >15MB 被拒（数值取自 happywan-45 的 limits.ref.audio_file_mb）。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.caps = audio_ref_limits("happywan-45")

    def test_oversize_file_rejected_before_network(self):
        store = _NoNetworkStore()
        source = self.root / "big.wav"
        source.write_bytes(wav_bytes(1.0))
        with source.open("ab") as handle:          # 头部合法，体积撑到 15MB 以上
            handle.truncate(15 * 1024 * 1024 + 1024)
        with self.assertRaises(ValueError) as raised:
            publish_reference_audio("fffdd6d6b188", source, route="happywan-45", store=store)
        message = str(raised.exception)
        self.assertIn("单个音频文件上限 15.0 MB", message)
        self.assertIn("happywan-45", message)
        self.assertEqual(store.calls, [])

    def test_oversize_probe_is_measured_not_assumed(self):
        verdict = check_reference_audio(
            {"format": "wav", "size_bytes": 20 * 1024 * 1024, "duration_s": 2.0}, self.caps
        )
        self.assertFalse(verdict["ok"])
        self.assertIn("20.0 MB", verdict["reason"])
        under = check_reference_audio(
            {"format": "wav", "size_bytes": 15 * 1024 * 1024, "duration_s": 2.0}, self.caps
        )
        self.assertTrue(under["ok"], under.get("reason"))

    def test_m4a_never_reaches_the_store(self):
        store = _NoNetworkStore()
        source = self.root / "voice.m4a"
        source.write_bytes(b"FTYP" + b"\x00" * 64)
        with self.assertRaises(ValueError) as raised:
            publish_reference_audio("fffdd6d6b188", source, route="happywan-45", store=store)
        self.assertIn("wav", str(raised.exception))
        self.assertEqual(store.calls, [])


class AudioProbeTest(unittest.TestCase):
    def test_wav_and_mp3_durations(self):
        probe = audio_probe(_Named(wav_bytes(2.5), "voice.wav"))
        self.assertEqual(probe["format"], "wav")
        self.assertAlmostEqual(probe["duration_s"], 2.5, places=3)
        self.assertEqual(probe["duration_source"], "wave")
        mp3 = audio_probe(_Named(mp3_bytes(frames=172), "voice.mp3"))
        self.assertEqual(mp3["format"], "mp3")
        self.assertAlmostEqual(mp3["duration_s"], 172 * 1152 / 44100.0, places=2)
        self.assertEqual(mp3["duration_source"], "xing/vbri")

    def test_caller_supplied_duration_wins(self):
        probe = audio_probe(_Named(wav_bytes(2.5), "voice.wav"), duration_s=7.25)
        self.assertEqual(probe["duration_s"], 7.25)
        self.assertEqual(probe["duration_source"], "caller")

    def test_other_containers_have_no_duration_to_trust(self):
        with self.assertRaises(ValueError) as raised:
            audio_probe(_Named(b"OggS\x00\x00", "voice.ogg"))
        self.assertIn("wav", str(raised.exception))
        self.assertIn("mp3", str(raised.exception))

    def test_generated_names_match_the_slot_shape(self):
        self.assertEqual(reference_audio_name(index=3, source="/tmp/x.wav"), "audio_3.wav")
        self.assertEqual(reference_audio_name(index=1, source="/tmp/x.mp3"), "audio_1.mp3")
        self.assertEqual(reference_audio_name(name="配音1"), "配音1.wav")

    def test_publish_returns_a_reference_audio_entry(self):
        store = _RecordingStore(url=signed_oss_url("projects/p/audio/audio_1.wav",
                                                   int(time.time()) + 14400))
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        source = root / "voice.wav"
        source.write_bytes(wav_bytes(3.0))
        entry = publish_reference_audio("p", source, route="happywan-45", index=1, store=store)
        self.assertEqual(store.calls[0][:3], ("ensure_audio", "p", "audio_1.wav"))
        self.assertEqual(entry["role"], "reference_audio")
        self.assertEqual(entry["name"], "audio_1.wav")
        self.assertEqual(entry["pack_id"], "happywan-45")
        self.assertAlmostEqual(entry["duration"], 3.0, places=2)
        # duration 这个名字是 video_catalog._item_seconds 认的那一个，提交侧才量得到总时长
        self.assertEqual(entry["duration"], entry["duration_s"])
        self.assertAlmostEqual(entry["url_remaining_s"], 14400, delta=5)
        self.assertGreater(entry["url_expires_at"], int(time.time()))


class _Named(object):
    def __init__(self, data, name):
        self._data = bytes(data)
        self.name = name

    def read(self, *_args):
        return self._data


class PresignTtlTest(unittest.TestCase):
    """③ 的实测：TTL 是多少、在哪定义、什么时候被调。"""

    def test_ttl_default_is_four_hours_and_clamped(self):
        saved = os.environ.pop("AIVIDEO_OSS_URL_EXPIRES", None)
        try:
            with patch.object(store_module, "_load_dotenv", lambda: None):
                self.assertEqual(store_module._oss_url_expires(), 14400)   # 出厂 4 小时
                os.environ["AIVIDEO_OSS_URL_EXPIRES"] = "30"
                self.assertEqual(store_module._oss_url_expires(), 60)      # 下限 60 秒
                os.environ["AIVIDEO_OSS_URL_EXPIRES"] = "999999999"
                self.assertEqual(store_module._oss_url_expires(), 7 * 24 * 3600)
        finally:
            os.environ.pop("AIVIDEO_OSS_URL_EXPIRES", None)
            if saved is not None:
                os.environ["AIVIDEO_OSS_URL_EXPIRES"] = saved

    def test_signed_url_carries_absolute_expiry_the_gate_can_read(self):
        store = OssImageStore(bucket="demo-bucket", domain=HOST + "/", root=".",
                              access_key_id="LTAI_DEMO_KEY", access_key_secret="demoSecret")
        signed = store.refresh_url(HOST + "/projects/p/audio/voice.wav")
        self.assertAlmostEqual(_remaining(signed), store_module._oss_url_expires(), delta=5)
        self.assertEqual(store.persistent_url(signed), HOST + "/projects/p/audio/voice.wav")
        # 已经过期的地址量得出负数，不装作"看不出来"
        self.assertLess(_remaining(signed_oss_url("projects/p/audio/voice.wav", 1700000000)), 0)


class SubmitTimelinessGateTest(unittest.TestCase):
    MIN = 0  #  replaced per test

    def test_threshold_is_documented_and_positive(self):
        from AI.qwen_api import video

        self.assertEqual(video.SUBMIT_MIN_REMAINING_S, 1800)
        self.assertGreater(video.SUBMIT_MIN_REMAINING_S, 180, "必须盖得住提交 POST 自身的超时")

    def test_short_lived_urls_get_resigned_long_lived_ones_stay(self):
        from AI.qwen_api import video

        now = 1700000000
        media = [
            {"type": "reference_image", "url": signed_oss_url("projects/p/images/A.png", now + 60)},
            {"type": "reference_audio", "url": signed_oss_url("projects/p/audio/A.wav", now + 14400)},
            {"type": "reference_video", "url": "https://cdn.example/a.mp4"},
        ]
        seen = []

        def refresher(url):
            seen.append(url)
            return signed_oss_url(urlparse(url).path.lstrip("/"), now + 14400)

        original = [item["url"] for item in media]
        fresh, report = video.freshen_media_urls(media, refresher=refresher, now=now)
        self.assertEqual(seen, [original[0]])                # 只重签发不够用的那一条
        self.assertIn("Expires=%d" % (now + 14400), fresh[0]["url"])
        self.assertEqual(fresh[1]["url"], original[1])       # 够用的不动
        self.assertEqual(fresh[2]["url"], original[2])       # 不带 TTL 的地址原样放行
        self.assertEqual([entry["role"] for entry in report], ["reference_image"])
        self.assertTrue(report[0]["resigned"])

    def test_unfixable_refresh_raises_instead_of_sending_a_dead_url(self):
        from AI.qwen_api import video

        now = 1700000000
        media = [{"type": "reference_audio", "url": signed_oss_url("projects/p/audio/A.wav", now - 10)}]
        with self.assertRaises(video.QwenError) as raised:
            video.freshen_media_urls(media, refresher=lambda url: url, now=now)
        self.assertIn("剩余有效期", str(raised.exception))
        # strict=False 是 preflight 那一路：只报不炸
        same, report = video.freshen_media_urls(media, refresher=lambda url: url, now=now, strict=False)
        self.assertEqual(same, media)
        self.assertTrue(report[0]["expired"])

    def test_no_refresher_installed_means_gate_is_inert(self):
        """闸门是加出来的，不能因为钩子没接上就把现网提交炸掉。"""
        from AI.qwen_api import video

        now = 1700000000
        media = [{"type": "reference_image", "url": signed_oss_url("projects/p/images/A.png", now - 10)}]
        with patch.object(video, "_MEDIA_REFRESHER", None):
            same, report = video.freshen_media_urls(media, now=now)
        self.assertEqual(same, media)
        self.assertIn("没有装素材刷新通道", report[0]["error"])

    def test_submit_video_resigns_before_the_post(self):
        from AI.qwen_api.client import QwenClient
        from AI.qwen_api.video import QwenVideoClient

        now = int(time.time())
        captured = {}

        def opener(request, timeout=None):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode("utf-8"))
            return _Body(json.dumps({"output": {"task_id": "vid-s4", "task_status": "PENDING"}}))

        stale_image = signed_oss_url("projects/p/images/A.png", now + 30)
        good_audio = signed_oss_url("projects/p/audio/A.wav", now + 14400)
        client = QwenVideoClient(client=QwenClient(api_key="test-key",
                                                   base_url="https://dashscope.example",
                                                   opener=opener,
                                                   env_path=str(Path(tempfile.mkdtemp()) / ".env")))

        def refresher(url):
            stamp = int(float(parse_qs(urlparse(url).query)["Expires"][0]))
            if stamp - now < 1800:                # 不够这一发 → 重签成满 TTL
                return signed_oss_url(urlparse(url).path.lstrip("/"), now + 14400)
            return url

        with patch.dict(os.environ, {"QWEN_API_KEY": "test-key", "MINIMAX_VIDEO": "cloud"}):
            task = client.submit_video(
                "海面亮起来",
                duration=6,
                images=[{"role": "reference_image", "url": stale_image},
                        {"role": "reference_audio", "url": good_audio, "duration": 3}],
                refresh_media=refresher,
            )
        media = captured["body"]["input"]["media"]
        self.assertEqual(media[0]["url"], signed_oss_url("projects/p/images/A.png", now + 14400))
        self.assertEqual(media[1]["url"], good_audio)
        self.assertEqual(media[1]["type"], "reference_audio")
        self.assertEqual([entry["role"] for entry in task.media_refresh], ["reference_image"])
        self.assertTrue(task.media_refresh[0]["resigned"])

    def test_submit_refuses_when_resigning_cannot_fix_the_url(self):
        from AI.qwen_api.client import QwenClient
        from AI.qwen_api.video import QwenVideoClient

        now = int(time.time())
        calls = []

        def opener(request, timeout=None):
            calls.append(request.full_url)
            return _Body("{}")

        client = QwenVideoClient(client=QwenClient(api_key="test-key",
                                                   base_url="https://dashscope.example",
                                                   opener=opener,
                                                   env_path=str(Path(tempfile.mkdtemp()) / ".env")))
        dead = signed_oss_url("projects/p/images/A.png", now - 60)
        with patch.dict(os.environ, {"QWEN_API_KEY": "test-key", "MINIMAX_VIDEO": "cloud"}):
            with self.assertRaises(Exception) as raised:
                client.submit_video("海面", duration=6,
                                    images=[{"role": "reference_image", "url": dead}],
                                    refresh_media=lambda url: url)
        self.assertIn("剩余有效期", str(raised.exception))
        self.assertEqual(calls, [], "修不好的地址不该走到那次不可重试的 POST")



class _Body(object):
    def __init__(self, payload):
        self.payload = payload.encode("utf-8") if isinstance(payload, str) else payload

    def read(self, *_args):
        return self.payload

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class AudioInputSocketTest(unittest.TestCase):
    """⑤ audio_1 的处置 = **删掉**。这条断言就是钉子的位置。"""

    def _shot(self):
        return {"id": "S1", "images": ["图1"], "prompt": "海边", "duration": 6}

    def test_workflow1_has_no_audio_socket(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        image = root / "图1.png"
        image.write_bytes(b"\x89PNG")
        graph = build_shot_workflow(self._shot(), {"图1": "图1.png"})
        node = next(n for n in graph["nodes"] if n["id"] == 200)
        names = [item.get("name") for item in node["inputs"]]
        self.assertNotIn("model.reference_audios.audio_1", names)
        self.assertNotIn("audio_1", [item.get("label") for item in node["inputs"]])
        self.assertEqual(
            [item["label"] for item in node["inputs"]],
            ["image_1", "video_1"],
            "参考图与参考视频槽照旧，只有恒空的音频槽被摘掉",
        )
        # 摘掉之后不许留下悬空 link
        link_ids = {row[0] for row in graph["links"]}
        for item in node["inputs"]:
            if item.get("link") is not None:
                self.assertIn(item["link"], link_ids)

    def test_downloadable_graph_has_no_audio_socket(self):
        spec = {
            "assets": [
                {"id": "图1", "title": "主角", "prompt": "定妆", "kind": "image"},
                {"id": "S1", "title": "镜头", "prompt": "海边", "kind": "video", "images": ["图1"],
                 "duration": 6},
            ],
            "shots": [{"id": "S1", "images": ["图1"], "prompt": "海边", "duration": 6}],
        }
        graph = build_workflow(spec)
        dumped = json.dumps(graph, ensure_ascii=False)
        self.assertNotIn("reference_audios", dumped)
        self.assertNotIn('"audio_1"', dumped)

    def test_build_workflows_output_has_no_audio_socket(self):
        from end import build_workflows

        graph = build_workflows.asset_workflow()
        dumped = json.dumps(graph, ensure_ascii=False)
        self.assertNotIn("reference_audios", dumped)

    def test_vendor_side_still_declares_audio(self):
        """删的是**画布上那个接不上的槽**，不是厂商能力：目录里 reference_audio 仍然是 10 条 / 45 秒。"""
        from AI.qwen_api.video_catalog import HAPPYWAN_MEDIA_LIMITS

        self.assertEqual(HAPPYWAN_MEDIA_LIMITS["reference_audio"], 10)
        self.assertEqual(HAPPYWAN_MEDIA_LIMITS["reference_audio_seconds"], 45)


if __name__ == "__main__":
    unittest.main()
