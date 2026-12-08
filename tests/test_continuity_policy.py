"""衔接策略动态选择（feat/continuity-policy，docs/continuity-policy.md 硬约束）。

离线、零新依赖：纯函数决策树 + 路由 caps 推导 + temporal/consistency 推导 +
prompt 延长意图句 + 裁尾 cap 覆写 + 提交段策略驱动（store/裁尾打桩，不联网）。

覆盖：
1. 决策树 5 分支 × caps 组合（wan3 全 true / MiniMax-H3·OmniRef extend False / 受限 caps）；
2. 政策验收 6 用例；
3. continuity_caps 从 video_catalog 路由推导；
4. _continuity_temporal / _continuity_consistency 推导；
5. delivery_prompt extend 前置延长意图句；
6. _reference_video_tail tail_seconds 覆写与 force 跳过承接标志；
7. 提交段策略驱动（extend 成功/降级、reference_video 追加、images-only 不追加）。

    .venv-test/bin/python -m pytest tests/test_continuity_policy.py
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from end import render_loop
from end.render import prompts as rp
from end.render.prompts import (
    EXTEND_INTENT,
    choose_continuity,
    continuity_caps,
    delivery_prompt,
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


# caps 组合：wan3 全 true；MiniMax-H3 / OmniRef 仅 extend False；其余受限组合用于逼出各分支。
WAN3 = {"extend": True, "reference_video": True, "first_frame": True}
MINIMAX = {"extend": False, "reference_video": True, "first_frame": True}
NO_RV = {"extend": True, "reference_video": False, "first_frame": True}
NO_EXTEND_NO_RV = {"extend": False, "reference_video": False, "first_frame": True}
ALL_CAPS = (WAN3, MINIMAX, NO_RV, NO_EXTEND_NO_RV)


class DecisionTreeTest(unittest.TestCase):
    """决策树 5 分支 × caps 组合。"""

    def test_branch1_no_prev_is_images_only_for_every_caps(self):
        for caps in ALL_CAPS:
            for temporal in (True, False):
                for consistency in (True, False):
                    for duration in (4, 10, 15, 25, 30, 40):
                        got = choose_continuity(duration, False, temporal, consistency, caps)
                        self.assertEqual(got["strategy"], "images-only", (caps, temporal, consistency, duration))
                        self.assertEqual(got["tail_seconds"], 0)

    def test_branch2_extend_when_temporal_and_extend_and_short(self):
        for caps in (WAN3, NO_RV):  # extend True
            for duration, tail in ((5, 15), (10, 15), (15, 15), (25, 5), (29, 1)):
                got = choose_continuity(duration, True, True, False, caps)
                self.assertEqual(got["strategy"], "extend", (caps, duration))
                self.assertEqual(got["tail_seconds"], tail)
                # tail + D <= 30 恒成立
                self.assertLessEqual(got["tail_seconds"] + duration, 30)
        # consistency 不影响 extend 分支
        self.assertEqual(choose_continuity(10, True, True, True, WAN3)["strategy"], "extend")

    def test_branch3_first_frame_when_temporal_and_no_extend_or_long(self):
        # 无 extend 能力：任意 D 都 first_frame
        for caps in (MINIMAX, NO_EXTEND_NO_RV):
            for duration in (4, 10, 25, 30, 40):
                got = choose_continuity(duration, True, True, False, caps)
                self.assertEqual(got["strategy"], "first_frame", (caps, duration))
                self.assertEqual(got["tail_seconds"], 0)
        # 有 extend 但 D>=30：first_frame
        for caps in (WAN3, NO_RV):
            for duration in (30, 31, 40):
                got = choose_continuity(duration, True, True, False, caps)
                self.assertEqual(got["strategy"], "first_frame", (caps, duration))

    def test_branch4_reference_video_when_consistent_short_and_not_temporal(self):
        for caps in (WAN3, MINIMAX):  # reference_video True
            for duration in (4, 10, 15):
                got = choose_continuity(duration, True, False, True, caps)
                self.assertEqual(got["strategy"], "reference_video", (caps, duration))
                self.assertEqual(got["tail_seconds"], 15)
        # D>15 落到 images-only
        self.assertEqual(choose_continuity(16, True, False, True, WAN3)["strategy"], "images-only")
        # 无 reference_video 能力落到 images-only
        for caps in (NO_RV, NO_EXTEND_NO_RV):
            self.assertEqual(choose_continuity(10, True, False, True, caps)["strategy"], "images-only")

    def test_branch5_else_images_only(self):
        # 非 temporal 且无 consistency
        for caps in ALL_CAPS:
            self.assertEqual(choose_continuity(10, True, False, False, caps)["strategy"], "images-only")
        # 非 temporal、consistency、但 D>15
        self.assertEqual(choose_continuity(20, True, False, True, WAN3)["strategy"], "images-only")

    def test_tree_is_order_sensitive_extend_before_first_frame(self):
        # temporal + extend + D<30 命中 extend，而非 first_frame
        self.assertEqual(choose_continuity(25, True, True, True, WAN3)["strategy"], "extend")
        # 同条件但 D>=30 命中 first_frame
        self.assertEqual(choose_continuity(30, True, True, True, WAN3)["strategy"], "first_frame")

    def test_bad_duration_and_missing_caps_are_safe(self):
        self.assertEqual(choose_continuity(None, True, True, False, WAN3)["strategy"], "extend")
        self.assertEqual(choose_continuity("10", True, True, False, WAN3)["tail_seconds"], 15)
        self.assertEqual(choose_continuity(10, True, True, False, {})["strategy"], "first_frame")
        self.assertEqual(choose_continuity(10, True, False, True, None)["strategy"], "images-only")


class PolicyAcceptanceTest(unittest.TestCase):
    """docs/continuity-policy.md 验收 6 用例。"""

    def test_d30_temporal_wan3_first_frame(self):
        got = choose_continuity(30, True, True, False, WAN3)
        self.assertEqual(got, {"strategy": "first_frame", "tail_seconds": 0})

    def test_d25_temporal_wan3_extend_tail5(self):
        got = choose_continuity(25, True, True, False, WAN3)
        self.assertEqual(got, {"strategy": "extend", "tail_seconds": 5})

    def test_d10_temporal_wan3_extend_tail15(self):
        got = choose_continuity(10, True, True, False, WAN3)
        self.assertEqual(got, {"strategy": "extend", "tail_seconds": 15})

    def test_d10_not_temporal_consistency_wan3_reference_video_tail15(self):
        got = choose_continuity(10, True, False, True, WAN3)
        self.assertEqual(got, {"strategy": "reference_video", "tail_seconds": 15})

    def test_d10_temporal_omniref_first_frame(self):
        with patch("AI.qwen_api.video_catalog.describe_profile", return_value=("generate", {}, {"platform": "omniref", "model": "minimax-h3"})), \
                patch("AI.qwen_api.video_catalog.resolve_model_id", return_value="MiniMax/MiniMax-H3"):
            omniref = continuity_caps()
        self.assertFalse(omniref["extend"])
        got = choose_continuity(10, True, True, False, omniref)
        self.assertEqual(got, {"strategy": "first_frame", "tail_seconds": 0})

    def test_no_prev_images_only(self):
        got = choose_continuity(10, False, True, True, WAN3)
        self.assertEqual(got, {"strategy": "images-only", "tail_seconds": 0})


class ContinuityCapsTest(unittest.TestCase):
    """caps 从 video_catalog 路由推导。"""

    def _caps(self, route, model_id):
        with patch("AI.qwen_api.video_catalog.describe_profile", return_value=("generate", {}, route)), \
                patch("AI.qwen_api.video_catalog.resolve_model_id", return_value=model_id):
            return continuity_caps()

    def test_wan3_all_true(self):
        caps = self._caps({"platform": "qwen", "model": "wan3.0-video"}, "wan3.0-video")
        self.assertEqual(caps, WAN3)

    def test_minimax_h3_extend_false(self):
        caps = self._caps({"platform": "qwen", "model": "minimax-h3"}, "MiniMax/MiniMax-H3")
        self.assertEqual(caps, MINIMAX)

    def test_omniref_platform_extend_false(self):
        caps = self._caps({"platform": "omniref", "model": "wan3.0-video"}, "wan3.0-video")
        # 平台 omniref 优先于模型名：本地 OmniRef 不支持 extend
        self.assertEqual(caps, MINIMAX)

    def test_unreadable_catalog_defaults_wan3(self):
        with patch("AI.qwen_api.video_catalog.describe_profile", side_effect=RuntimeError("boom")):
            self.assertEqual(continuity_caps(), WAN3)

    def test_shipped_route_is_wan3(self):
        # 出厂 config/video_catalog.json：preview/generate 都走 wan3
        self.assertEqual(continuity_caps("generate"), WAN3)
        self.assertEqual(continuity_caps("preview"), WAN3)


class DerivationTest(unittest.TestCase):
    """temporal / consistency 从 seam 条目与镜头字段推导。"""

    def test_temporal_flags_and_source(self):
        f = render_loop._continuity_temporal
        self.assertTrue(f({"action_continuous": True}))
        self.assertTrue(f({"plot_continuous": "yes"}))
        self.assertTrue(f({"first_frame_source": "previous_tail"}))
        self.assertTrue(f({}, {"action_continuous": 1}))
        self.assertTrue(f({}, {"first_frame_source": "previous_tail"}))
        self.assertFalse(f({"action_continuous": False, "plot_continuous": False, "first_frame_source": "none"}))
        self.assertFalse(f({}, {}))

    def test_temporal_prose_keywords(self):
        f = render_loop._continuity_temporal
        for word in ("承接", "延续", "延长"):
            self.assertTrue(f({"prompt": "本镜%s上一段的情绪" % word}), word)
        self.assertFalse(f({"prompt": "她转身离开"}))
        self.assertFalse(f({"prompt": "继续往前走"}))

    def test_consistency_dialogue_narration_spoken(self):
        f = render_loop._continuity_consistency
        self.assertTrue(f({"dialogue": "她：走吧。"}))
        self.assertTrue(f({"narration": "夜色很深"}))
        self.assertTrue(f({}, None, [{"speaker": "她", "line": "走吧"}]))
        self.assertTrue(f({"voice": "音色参考A"}))
        self.assertFalse(f({"dialogue": "无台词"}))
        self.assertFalse(f({"dialogue": "无"}))
        self.assertFalse(f({}))

    def test_consistency_seam_character_continuation(self):
        f = render_loop._continuity_consistency
        for relation in ("same_scene", "dialogue_split", "oner"):
            self.assertTrue(f({}, {"scene_relation": relation}), relation)
        for relation in ("new_scene", "time_jump", "place_jump", "plot_group", "emotion_landing"):
            self.assertFalse(f({}, {"scene_relation": relation}), relation)
        # 缺省关系不算「标明」
        self.assertFalse(f({}, {}))
        self.assertFalse(f({}, {"scene_relation": ""}))


class DeliveryPromptIntentTest(unittest.TestCase):
    """extend 策略前置延长意图句。"""

    def test_extend_prepends_intent(self):
        shot = {"prompt": "她回头", "images": ["A1"]}
        plain = delivery_prompt(shot, [], 1, False, "reference")
        extended = delivery_prompt(shot, [], 1, False, "reference", continuity="extend")
        self.assertTrue(extended.startswith(EXTEND_INTENT))
        self.assertIn(plain, extended)
        self.assertNotIn(EXTEND_INTENT, plain)

    def test_other_continuity_does_not_prepend(self):
        shot = {"prompt": "她回头", "images": ["A1"]}
        for continuity in ("", "first_frame", "reference_video", "images-only"):
            text = delivery_prompt(shot, [], 1, True, "first_frame", continuity=continuity)
            self.assertNotIn(EXTEND_INTENT, text)

    def test_extend_intent_once_on_full_delivery(self):
        body = "subject_definitions: 她\ndetailed_description: 她回头"
        shot = {"prompt": body}
        text = delivery_prompt(shot, [], 1, False, "reference", continuity="extend")
        self.assertTrue(text.startswith(EXTEND_INTENT))
        self.assertEqual(text.count(EXTEND_INTENT), 1)


class ReferenceVideoTailCapTest(unittest.TestCase):
    """_reference_video_tail：tail_seconds 覆写与 force 跳过承接标志（裁尾/store 打桩）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.ctx = render_loop.RenderContext(self.tmp, project_id="proj", sleeper=_noop_sleep)
        self.previous = self.tmp / "prev.mp4"
        self.previous.write_bytes(b"finished film")

    def test_tail_seconds_override_passed_to_trim(self):
        captured = {}

        def fake_trim(source, dest, seconds=15):
            captured["seconds"] = seconds
            Path(dest).write_bytes(b"tail")
            return Path(dest)

        current = {"id": "U2", "action_continuous": True}
        spec = {"seam_ledger": {"entries": [{"shot_id": "U2", "action_continuous": True}]}}
        with patch("end.render_loop.ffmpeg_tail_clip", fake_trim), \
                patch("end.render_loop._clip_geometry", return_value={"duration": 5.0}), \
                patch("end.render_loop.get_image_store") as store:
            store.return_value.ensure_clip.return_value = "https://cdn/ref.mp4"
            store.return_value.refresh_url.return_value = "https://cdn/ref.mp4"
            url = render_loop._reference_video_tail(
                self.ctx, current, self.previous, spec, "U2", 0, tail_seconds=5
            )
        self.assertEqual(captured["seconds"], 5.0)
        self.assertEqual(url, "https://cdn/ref.mp4")

    def test_force_bypasses_continuity_flag(self):
        captured = {}

        def fake_trim(source, dest, seconds=15):
            captured["seconds"] = seconds
            Path(dest).write_bytes(b"tail")
            return Path(dest)

        # 非承接镜头：默认不裁尾；force=True 时裁尾
        current = {"id": "U2", "action_continuous": False, "plot_continuous": False, "first_frame_source": "none"}
        spec = {"seam_ledger": {"entries": [{"shot_id": "U2", "action_continuous": False}]}}
        with patch("end.render_loop.ffmpeg_tail_clip", fake_trim), \
                patch("end.render_loop.get_image_store") as store:
            store.return_value.ensure_clip.return_value = "https://cdn/ref.mp4"
            store.return_value.refresh_url.return_value = "https://cdn/ref.mp4"
            default = render_loop._reference_video_tail(self.ctx, current, self.previous, spec, "U2", 0)
            forced = render_loop._reference_video_tail(
                self.ctx, current, self.previous, spec, "U2", 0, tail_seconds=15, force=True
            )
        self.assertEqual(default, "")
        self.assertEqual(forced, "https://cdn/ref.mp4")
        self.assertEqual(captured["seconds"], 15.0)

    def test_default_tail_is_15(self):
        captured = {}

        def fake_trim(source, dest, seconds=15):
            captured["seconds"] = seconds
            Path(dest).write_bytes(b"tail")
            return Path(dest)

        current = {"id": "U2", "action_continuous": True}
        spec = {"seam_ledger": {"entries": [{"shot_id": "U2", "action_continuous": True}]}}
        with patch("end.render_loop.ffmpeg_tail_clip", fake_trim), \
                patch("end.render_loop.get_image_store") as store:
            store.return_value.ensure_clip.return_value = "https://cdn/ref.mp4"
            store.return_value.refresh_url.return_value = "https://cdn/ref.mp4"
            render_loop._reference_video_tail(self.ctx, current, self.previous, spec, "U2", 0)
        self.assertEqual(captured["seconds"], 15)


class SubmitStrategyTest(unittest.TestCase):
    """提交段策略驱动（离线，裁尾/store 打桩）。"""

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

    def _spec(self, shot2):
        return {
            "title": "衔接策略",
            "aspect_ratio": "9:16",
            "assets": [{"id": "A1", "title": "主角", "prompt": "一个女人站在车站"}],
            "shots": [
                {"id": "S01", "duration": 5, "prompt": "她转身离开", "images": ["A1"]},
                shot2,
            ],
        }

    def _run(self, spec, cr):
        def joiner(_clips, target):
            Path(target).write_bytes(b"joined")
            return target

        def burner(_raw, _ass, target):
            Path(target).write_bytes(b"burned")
            return target

        run_local_pipeline(
            spec, self.work, project_id="contpolicy",
            icreat=FakeICreat(), cr=cr, sleeper=_noop_sleep,
            joiner=joiner, burner=burner,
        )

    def test_extend_success_appends_reference_video_and_intent(self):
        spec = self._spec({
            "id": "S02", "duration": 10, "prompt": "她继续往前走",
            "images": ["A1"], "video_mode": "reference",
        })
        # 承接标志落在 seam 台账条目上（collect_steps 的镜头行不携带 action_continuous）。
        spec["seam_ledger"] = {"entries": [
            {"shot_id": "S01", "video_mode": "reference", "first_frame_source": "none"},
            {"shot_id": "S02", "video_mode": "reference", "action_continuous": True},
        ]}
        cr = FakeCR()
        with patch("end.render_loop._reference_video_tail", return_value="https://cdn.example/ref_tail.mp4"):
            self._run(spec, cr)
        opened = cr.submits[1]
        roles = [item["role"] for item in opened["images"]]
        self.assertEqual(roles, ["reference_image", "reference_video"])
        self.assertEqual(opened["images"][-1]["url"], "https://cdn.example/ref_tail.mp4")
        self.assertTrue(opened["text"].startswith(EXTEND_INTENT))
        self.assertEqual(opened["duration"], 10)

    def test_extend_degrades_to_first_frame_without_tail(self):
        # 上一成片是假 mp4，裁尾失败 → extend 降级 first_frame（尾帧首帧路径）
        spec = self._spec({
            "id": "S02", "duration": 4, "prompt": "接上一段", "images": [],
            "video_mode": "first_frame", "first_frame_source": "previous_tail",
        })
        cr = FakeCR()

        def fake_tail(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"\xff\xd8\xff\xd9")
            return dest

        with patch("end.render_loop._tail_frame", fake_tail):
            self._run(spec, cr)
        opened = cr.submits[1]
        self.assertEqual([item["role"] for item in opened["images"]], ["first_frame"])
        self.assertNotIn(EXTEND_INTENT, opened["text"])

    def test_reference_video_strategy_appends_tail15(self):
        spec = self._spec({
            "id": "S02", "duration": 10, "prompt": "她坐下",
            "images": ["A1"], "video_mode": "reference", "narration": "夜色很深",
        })
        cr = FakeCR()
        calls = []

        def fake_tail(ctx, current, previous_clip, spec_, shot_id, shot_index=None, tail_seconds=None, force=False):
            calls.append({"tail_seconds": tail_seconds, "force": force})
            return "https://cdn.example/ref_tail.mp4"

        with patch("end.render_loop._reference_video_tail", fake_tail):
            self._run(spec, cr)
        opened = cr.submits[1]
        roles = [item["role"] for item in opened["images"]]
        self.assertEqual(roles, ["reference_image", "reference_video"])
        self.assertNotIn(EXTEND_INTENT, opened["text"])
        self.assertTrue(calls and calls[-1]["force"] is True)
        self.assertEqual(calls[-1]["tail_seconds"], 15)

    def test_images_only_does_not_append(self):
        # 非 temporal、无 consistency → images-only，不追加 reference_video
        spec = self._spec({
            "id": "S02", "duration": 10, "prompt": "她坐下",
            "images": ["A1"], "video_mode": "reference",
        })
        cr = FakeCR()
        with patch("end.render_loop._reference_video_tail", return_value="https://cdn.example/ref_tail.mp4") as tail:
            self._run(spec, cr)
        opened = cr.submits[1]
        self.assertEqual([item["role"] for item in opened["images"]], ["reference_image"])
        tail.assert_not_called()

    def test_long_temporal_unit_uses_first_frame(self):
        # D=30 temporal wan3 → first_frame（现状 U2 行为不变）
        spec = self._spec({
            "id": "S02", "duration": 30, "prompt": "接上一段", "images": [],
            "video_mode": "first_frame", "first_frame_source": "previous_tail",
        })
        cr = FakeCR()

        def fake_tail(_clip_path, dest):
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"\xff\xd8\xff\xd9")
            return dest

        with patch("end.render_loop._tail_frame", fake_tail), \
                patch("end.render_loop._reference_video_tail", return_value="https://cdn.example/ref_tail.mp4") as tail:
            self._run(spec, cr)
        opened = cr.submits[1]
        self.assertEqual([item["role"] for item in opened["images"]], ["first_frame"])
        self.assertNotIn(EXTEND_INTENT, opened["text"])
        tail.assert_not_called()


if __name__ == "__main__":
    unittest.main()