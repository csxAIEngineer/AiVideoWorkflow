"""AR-04 R2：end/render/ 纯工艺模块独立单测 + 旧模块门面兼容。

覆盖三件事：
1. ffmpeg 命令构造 / ASS 字幕生成 / 提示词拼装的纯函数行为（新模块直测）；
2. render_loop re-export 门面：移走的符号仍是同一对象；
3. 门面纪律：被 tests patch 的符号（ffmpeg_burn_subtitles 等）在移走代码
   内部经旧模块命名空间解析，patch("end.render_loop.X") 依旧生效。

既有 tests/test_render_loop.py 已覆盖 choose_video_mode / assemble_shot_media /
delivery_prompt / subtitle_cues 与成片不烧字幕的管线行为；本文件补新模块直测
与门面回归守卫，不重复管线级用例。
"""

import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end import render_loop
from end.render import ffmpeg as rffmpeg
from end.render import prompts as rprompts


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


def _png(width, height):
    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\rIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x06\x00\x00\x00"
    )


def _jpeg(width, height):
    payload = b"\x08" + struct.pack(">HH", height, width) + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8\xff\xc0" + struct.pack(">H", len(payload) + 2) + payload


class FacadeContractTest(unittest.TestCase):
    """移走的符号必须经 render_loop 旧命名空间可达且是同一对象。"""

    FFMPEG_NAMES = (
        "CAPTION_LIMIT", "FRAME_HEIGHT", "FRAME_SIZES", "FRAME_WIDTH",
        "SUBTITLE_FONT", "SUBTITLE_FONTS_DIR", "_INNER_PUNCT",
        "_ass_filter", "_ass_text", "_ass_time", "_clip_geometry", "_ffmpeg_bin",
        "_missing_subtitle_glyphs", "_normalize_join_command",
        "build_subtitle_ass", "burn_joined_subtitles", "display_caption",
        "ffmpeg_burn_subtitles", "ffmpeg_join", "frame_size", "join_clips",
        "resolve_aspect", "split_caption", "subtitle_cues", "write_subtitle_ass",
    )
    PROMPTS_NAMES = (
        "ASPECT_RATIOS", "FACE_LOCK", "H3_MAX_REFERENCE_IMAGES",
        "FRAME_OPENING", "H3_NO_ONSCREEN_CAPTION", "NO_ONSCREEN_CAPTION",
        "VIDEO_MODEL", "VIDEO_MODES", "VIDEO_MODE_MODELS", "WAN_REFERENCE_SHEET_GUIDE",
        "_CHINESE_LANG_TAG", "_DIALOGUE_MARK", "_MINIMAX_MODEL_NAMES",
        "_SPOKEN_D_TAG", "_WAN_DIALOGUE_FIELD", "_WAN_HAS_SPEECH",
        "_WAN_META_SPEAKERS", "_WAN_NAMED_FIELD", "_WAN_SAYS", "_WAN_SLOT_LABELS",
        "_append_lock", "_clearly_minimax_h3_only", "_contains_line",
        "_explicit_lines", "_h3_shaped", "_jpeg_size", "_norm_line",
        "_numbered_blocks", "_reshape_wan_delivery", "_resolve_first_frame",
        "_unwrap_spoken_d_tags", "_wan_dump_fields", "_wan_dump_part",
        "_wan_official_lines", "_with_caption_lock", "_with_reference_sheet_guide",
        "aspect_for_image", "assemble_shot_media", "assign_dialogues",
        "choose_video_mode", "compact_data_url", "data_url", "delivery_prompt",
        "image_prompt", "image_size", "nearest_aspect_ratio", "spoken_lines",
    )

    def test_reexports_are_the_same_objects(self):
        for name in self.FFMPEG_NAMES:
            self.assertIs(getattr(render_loop, name), getattr(rffmpeg, name), name)
        for name in self.PROMPTS_NAMES:
            self.assertIs(getattr(render_loop, name), getattr(rprompts, name), name)

    def test_singletons_stay_in_render_loop(self):
        for name in ("_LOCKS", "_GATES", "_THREADS", "_STOP_EVENTS", "_RPC_COUNTS"):
            self.assertIsInstance(getattr(render_loop, name), dict, name)
        self.assertFalse(hasattr(rffmpeg, "_LOCKS"))
        self.assertFalse(hasattr(rprompts, "_LOCKS"))

    def test_patch_burn_subtitles_is_honored_inside_moved_burn_joined(self):
        """burn_joined_subtitles 已移走，但内部烧录仍经 render_loop 命名空间。"""
        with tempfile.TemporaryDirectory() as tmp:
            joined = Path(tmp) / "joined.mp4"
            joined.write_bytes(b"joined")
            ass = Path(tmp) / "字幕.ass"
            ass.write_text("[Script Info]\n", encoding="utf-8")
            seen = []

            def fake_burn(raw, ass_path, burned):
                seen.append((Path(raw), Path(ass_path), Path(burned)))
                Path(burned).write_bytes(b"burned")

            with patch("end.render_loop.ffmpeg_burn_subtitles", fake_burn):
                out = rffmpeg.burn_joined_subtitles(joined, ass)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], Path(tmp) / "concat.mp4")
            self.assertEqual(out, joined)
            self.assertEqual(joined.read_bytes(), b"burned")
            self.assertEqual((Path(tmp) / "concat.mp4").read_bytes(), b"joined")

    def test_patch_burn_joined_replaces_old_module_attribute(self):
        sentinel = object()
        with patch("end.render_loop.burn_joined_subtitles", sentinel):
            self.assertIs(render_loop.burn_joined_subtitles, sentinel)

    def test_patch_tail_id_guard_is_honored_inside_moved_choose_video_mode(self):
        shot = {"images": ["A1"], "end_image": "S03_tail"}
        self.assertEqual(rprompts.choose_video_mode(shot), "reference")
        with patch("end.render_loop.is_extracted_tail_id", lambda _id: True):
            designed = {"images": ["A1"], "end_image": "U2"}
            self.assertEqual(rprompts.choose_video_mode(designed), "reference")
        self.assertEqual(rprompts.choose_video_mode({"images": ["A1"], "end_image": "U2"}), "first_last_frame")


class FfmpegCraftTest(unittest.TestCase):
    def test_frame_size_requires_a_locked_aspect(self):
        self.assertEqual(rffmpeg.frame_size("9:16"), (768, 1344))
        self.assertEqual(rffmpeg.frame_size("16:9"), (1344, 768))
        self.assertEqual(rffmpeg.frame_size("21:9"), (1792, 768))
        for bad in ("", None, "4:3"):
            with self.assertRaises(RuntimeError):
                rffmpeg.frame_size(bad)

    def test_resolve_aspect_prefers_spec_then_brief_lock(self):
        self.assertEqual(rffmpeg.resolve_aspect({"aspect_ratio": "16:9"}), "16:9")
        with patch("end.locks.locked_aspect", return_value="9:16") as locked:
            self.assertEqual(rffmpeg.resolve_aspect({"aspect_ratio": "bogus"}, "竖屏简报"), "9:16")
            locked.assert_called_once_with("竖屏简报")

    def test_normalize_join_command_fits_frame_and_rebuilds_audio(self):
        clips = ["/tmp/a.mp4", "/tmp/b.mp4"]
        geometries = [
            {"duration": 2.0, "has_audio": True},
            {"duration": 3.0, "has_audio": False},
        ]
        command = rffmpeg._normalize_join_command("ffmpeg", clips, geometries, "/tmp/out.mp4", "9:16")
        self.assertEqual(command[0], "ffmpeg")
        self.assertEqual(command[-1], "/tmp/out.mp4")
        self.assertEqual(command.count("-i"), 2)
        blob = command[command.index("-filter_complex") + 1]
        self.assertIn("scale=768:1344:force_original_aspect_ratio=decrease", blob)
        self.assertIn("pad=768:1344:(ow-iw)/2:(oh-ih)/2", blob)
        self.assertIn("concat=n=2:v=1:a=1[v][a]", blob)
        self.assertIn("aformat=sample_rates=32000", blob)          # 有声轨重采样
        self.assertIn("anullsrc=r=32000:cl=stereo,atrim=0:3.0", blob)  # 无声轨补静音
        self.assertIn("libx264", command)
        self.assertIn("+faststart", command)

    def test_ass_time_and_text_escaping(self):
        self.assertEqual(rffmpeg._ass_time(0), "0:00:00.00")
        self.assertEqual(rffmpeg._ass_time(3661.5), "1:01:01.50")
        self.assertEqual(rffmpeg._ass_time(-2), "0:00:00.00")
        self.assertEqual(rffmpeg._ass_text("a{b}c\\d"), "a\\{b\\}c\\\\d")

    def test_build_subtitle_ass_uses_frame_pixels(self):
        cues = [{"start": 0.0, "end": 1.5, "text": "你好"}]
        ass = rffmpeg.build_subtitle_ass(cues)
        self.assertIn("PlayResX: 768", ass)
        self.assertIn("PlayResY: 1344", ass)
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:01.50,正片,,0,0,0,,你好", ass)
        wide = rffmpeg.build_subtitle_ass(cues, width=1344, height=768)
        self.assertIn("PlayResX: 1344", wide)
        self.assertIn("PlayResY: 768", wide)

    def test_write_subtitle_ass_roundtrip(self):
        cues = [{"start": 0.0, "end": 1.0, "text": "世界"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "字幕.ass"
            out = rffmpeg.write_subtitle_ass(cues, path)
            self.assertEqual(out, path)
            self.assertEqual(path.read_text(encoding="utf-8"), rffmpeg.build_subtitle_ass(cues))

    def test_subtitle_cues_time_the_script_words(self):
        shots = [
            {"duration": 2.0, "narration": "第一句。第二句。"},
            {"duration": 1.0, "spoken": [{"line": "台词"}]},
        ]
        cues = rffmpeg.subtitle_cues(shots)
        self.assertEqual(cues[0]["start"], 0.0)
        self.assertAlmostEqual(cues[-1]["end"], 3.0)
        self.assertEqual(cues[-1]["text"], "台词")
        for left, right in zip(cues, cues[1:]):
            self.assertAlmostEqual(left["end"], right["start"])

    def test_display_caption_and_split_caption(self):
        self.assertEqual(rffmpeg.display_caption("你好，世界。"), "你好　世界")
        self.assertEqual(rffmpeg.display_caption("「走吧！」"), "走吧！")
        self.assertEqual(rffmpeg.split_caption("短句"), ["短句"])
        self.assertEqual(rffmpeg.split_caption(""), [])
        long_no_pause = "一二三四五六七八九十甲乙丙丁"
        self.assertEqual(rffmpeg.split_caption(long_no_pause, limit=12), ["一二三四五六七八九十甲乙", "丙丁"])
        self.assertEqual(rffmpeg.split_caption("前半句　后半句", limit=4), ["前半句", "后半句"])

    def test_join_clips_single_copy_dedup_and_joiner(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = Path(tmp) / "a.mp4"
            one.write_bytes(b"clip")
            target = Path(tmp) / "out.mp4"
            self.assertEqual(rffmpeg.join_clips([one], target), target)
            self.assertEqual(target.read_bytes(), b"clip")
            seen = []

            def joiner(clips, dest):
                seen.append(list(clips))
                Path(dest).write_bytes(b"joined")
                return Path(dest)

            rffmpeg.join_clips([one, one], target, joiner=joiner)
            self.assertEqual(seen, [])  # 去重后只剩一段，直接拷贝
            two = Path(tmp) / "b.mp4"
            two.write_bytes(b"clip2")
            rffmpeg.join_clips([one, two, one], target, joiner=joiner)
            self.assertEqual(seen, [[one, two]])

    def test_missing_glyph_detection_and_ass_filter_escape(self):
        self.assertTrue(rffmpeg._missing_subtitle_glyphs("fontselect: failed to find any fallback with glyph 0x65E9"))
        self.assertFalse(rffmpeg._missing_subtitle_glyphs(""))
        filt = rffmpeg._ass_filter("/tmp/a:b'c.ass")
        self.assertTrue(filt.startswith("ass='"))
        self.assertIn("\\:", filt)


class PromptsCraftTest(unittest.TestCase):
    def test_data_url_mime_and_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "x.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\n")
            self.assertEqual(rprompts.data_url(png), "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode())
            jpg = Path(tmp) / "x.jpg"
            jpg.write_bytes(b"\xff\xd8")
            self.assertTrue(rprompts.data_url(jpg).startswith("data:image/jpeg;base64,"))
            other = Path(tmp) / "x.bin"
            other.write_bytes(b"z")
            self.assertTrue(rprompts.data_url(other).startswith("data:image/png;base64,"))

    def test_image_prompt_appends_template_suffix_and_face_lock(self):
        with patch("end.ai_client.template_render", lambda _t: {"image": "影棚后缀"}):
            plain = rprompts.image_prompt({"prompt": "主体"})
            self.assertEqual(plain, "主体\n影棚后缀")
            again = rprompts.image_prompt({"prompt": "主体\n影棚后缀"})
            self.assertEqual(again, "主体\n影棚后缀")  # 后缀不重复
            locked = rprompts.image_prompt({"prompt": "主体"}, reference=True)
            self.assertTrue(locked.startswith(rprompts.FACE_LOCK))

    def test_spoken_lines_skips_meta_and_long_lines(self):
        script = "==阿明：你好。==\n==场景：雨夜街头==\n==阿明：%s==" % ("长" * 41)
        self.assertEqual(rprompts.spoken_lines(script), [{"speaker": "阿明", "line": "你好。"}])

    def test_assign_dialogues_explicit_wins_then_script_match(self):
        spec = {"script": "==阿明：走吧。==", "storyboard": "1. 阿明回头\n2. 走吧。"}
        shots = [{"dialogue": "阿明： explicit 台词"}, {"prompt": "阿明回头"}]
        assigned = rprompts.assign_dialogues(spec, shots)
        self.assertEqual(assigned[0], [{"speaker": "阿明", "line": "explicit 台词"}])
        self.assertEqual(assigned[1], [{"speaker": "阿明", "line": "走吧。"}])

    def test_choose_video_mode_guards(self):
        self.assertEqual(rprompts.choose_video_mode({"video_mode": "text"}), "text")
        with self.assertRaises(RuntimeError):
            rprompts.choose_video_mode({"video_mode": "clip"})
        with self.assertRaises(RuntimeError):
            rprompts.choose_video_mode({"first_frame_source": "A1"})
        self.assertEqual(rprompts.choose_video_mode({"images": ["U1"]}, user_image_ids=["U1"]), "first_frame")
        self.assertEqual(rprompts.choose_video_mode({"images": []}), "text")

    def test_assemble_shot_media_roles_and_caps(self):
        def url_for(asset_id):
            return "https://cdn/%s.png" % asset_id, None

        self.assertEqual(rprompts.assemble_shot_media({}, "text", url_for), ("", []))
        many = {"id": "S01", "images": ["A%d" % i for i in range(12)]}
        _aspect, media = rprompts.assemble_shot_media(many, "reference", url_for)
        self.assertEqual(len(media), rprompts.H3_MAX_REFERENCE_IMAGES)
        self.assertTrue(all(item["role"] == "reference_image" for item in media))
        with self.assertRaises(RuntimeError):
            rprompts.assemble_shot_media({"id": "S01"}, "first_last_frame", url_for)
        with self.assertRaises(RuntimeError):
            rprompts.assemble_shot_media({}, "bogus", url_for)
        with self.assertRaises(RuntimeError):
            rprompts.assemble_shot_media({"id": "S01", "first_frame_source": "previous_tail"}, "first_frame", url_for)

    def test_image_size_and_nearest_aspect(self):
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "p.png"
            png.write_bytes(_png(30, 40))
            self.assertEqual(rprompts.image_size(png), (30, 40))
            jpg = Path(tmp) / "p.jpg"
            jpg.write_bytes(_jpeg(64, 32))
            self.assertEqual(rprompts.image_size(jpg), (64, 32))
            self.assertIsNone(rprompts.image_size(Path(tmp) / "missing.png"))
        self.assertEqual(rprompts.nearest_aspect_ratio(2160, 2880), "3:4")
        self.assertEqual(rprompts.nearest_aspect_ratio(1344, 768), "16:9")
        self.assertEqual(rprompts.nearest_aspect_ratio(0, 0), "9:16")

    def test_append_lock_and_reference_sheet_guide(self):
        self.assertEqual(rprompts._append_lock("正文", "锁"), "正文\n锁")
        self.assertEqual(rprompts._append_lock("正文\n锁", "锁"), "正文\n锁")
        self.assertEqual(rprompts._with_reference_sheet_guide("正文", {"images": []}), "正文")
        guided = rprompts._with_reference_sheet_guide("正文", {"images": ["A1"]})
        self.assertIn(rprompts.WAN_REFERENCE_SHEET_GUIDE, guided)

    def test_unwrap_spoken_d_tags(self):
        self.assertEqual(rprompts._unwrap_spoken_d_tags("<d>[Chinese] 你好</d>"), "你好")

    def test_reshape_wan_delivery_moves_leftovers_to_official_slots(self):
        out = rprompts._reshape_wan_delivery("情绪：紧张\n对白（阿明）：你好。")
        self.assertIn("风格/情绪：紧张", out)
        self.assertIn('台词：阿明说："你好。"', out)

    def test_delivery_prompt_caption_lock_last_and_narration_rules(self):
        base = rprompts.delivery_prompt({"prompt": "她回头"}, [], 1, True, "reference")
        self.assertTrue(base.endswith(rprompts.NO_ONSCREEN_CAPTION))
        self.assertEqual(base.count(rprompts.NO_ONSCREEN_CAPTION), 1)
        self.assertIn("本镜无对白", base)
        voiced = rprompts.delivery_prompt({"prompt": "她回头", "narration": "旁白"}, [], 0, False, "reference")
        self.assertIn("旁白", voiced)
        mixed = rprompts.delivery_prompt({"prompt": "她回头", "narration": "旁白"}, [], 0, False, "reference", soundtrack="music_narration")
        self.assertNotIn("旁白", mixed)
        opened = rprompts.delivery_prompt({"prompt": "光扫过"}, [], 0, False, "first_frame")
        self.assertIn(rprompts.FRAME_OPENING, opened)


if __name__ == "__main__":
    unittest.main()
