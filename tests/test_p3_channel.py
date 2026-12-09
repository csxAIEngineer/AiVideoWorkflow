"""P3 通道：happywan 参数面 + 按路线的素材闸 + 业务空间域名解析（备用通道）。

> 路由现状：happywan 的 `preview-480` / `generate-720` 走 **qwen 平台**（`maas.qianwenaiapi.com` + `QWEN_API_KEY`），与 wan3-30 同网关同 Key，只差 `model` 字段——这是用户 2026-12-10 的决定。`platforms.bailian` 与业务空间域名解析、公共域名拒绝逻辑**全部保留**：厂商官方文档写的是只认 `{WorkspaceId}.{region}.maas.aliyuncs.com`，所以网关侧一旦不认 `happywan-prime`，把两条 route 的 platform 改回 `bailian` 即可，包、参数体、素材闸都不用动。

覆盖四件事，全部离网（opener 只记录请求，不发）：
1. DASHSCOPE 那项 base url 末尾的 /compatible-mode/v1 被剥掉后，合成与查询两条
   路径共用同一个业务空间 host；缺配置时报错而不是回落公共域名。
2. config/video_catalog.json 里 bailian / happywan-prime / happywan / preview-480 /
   generate-720 已注册（route_packs.json 的 happywan-45 protocol 逐键解析得到），
   且 preview / generate 两条默认路线仍指 wan3.0-video。
3. 请求体只带 HappyWan 的参数面（无 MiniMax 专用 preset、无 wan3 专用 prompt_extend），
   duration 边界是 2–45 或 -1，报错文案写的是这条模型自己的窗口。
4. 素材条数与总时长在发出前按路线拦：happywan 50/10/10 与 45 秒总量，
   wan3 维持现网更严的 9/5/5；首尾帧与参考素材互斥照旧全局硬拒。

env_path 一律指向临时项目里的空 .env：开发机真 .env 的密钥与域名不参与判定。
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from AI.qwen_api.client import (
    QwenClient,
    QwenError,
    describe_bailian_target,
    resolve_bailian_host,
)
from AI.qwen_api.video import (
    VIDEO_PATH,
    QwenVideoClient,
    resolve_reference_task_type,
    video_duration,
    wire_parameters,
)
from AI.qwen_api.video_catalog import (
    platform_credentials,
    platforms,
    resolve_plan,
    routes,
    video_registry,
)

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = "ws-8evxvt491lthrh43"
REGION = "cn-beijing"
BAILIAN_HOST = "https://%s.%s.maas.aliyuncs.com" % (WORKSPACE, REGION)
BAILIAN_BASE_URL = BAILIAN_HOST + "/compatible-mode/v1"
TASK_PREFIX = "/api/v1/tasks/"
QWEN_HOST = "https://maas.qianwenapi.test"

# happywan-45 路线包声明的四个 catalog 键（只读值，不改这两个 json）。
# 这份快照跟着 `config/route_packs.json` 走：1637dae 把 happywan 的 generate 档
# 从 generate-720 降到 preview-480（45 秒一发 40 元 → 20 元），改包就要改这里。
PACK_PROTOCOL = {
    "platform": "qwen",
    "model": "happywan-prime",
    "profiles": {"preview": "preview-480", "generate": "preview-480"},
}


class _Body(object):
    def __init__(self, payload):
        self.payload = payload if isinstance(payload, bytes) else payload.encode("utf-8")

    def read(self):
        return self.payload

    def close(self):
        return None


def _capture(payload):
    """记录最后一条请求的 opener。URL / Bearer / 请求体都是断言对象。"""
    captured = {}

    def opener(request, timeout=None):
        captured["url"] = request.full_url
        captured["authorization"] = request.get_header("Authorization")
        captured["async"] = request.get_header("X-dashscope-async")
        if request.data:
            captured["body"] = json.loads(request.data.decode("utf-8"))
        return _Body(json.dumps(payload))

    return captured, opener


def _env(**values):
    """百炼三件 + 千问两把，测试里显式给全，避免继承开发机 .env。"""
    base = {
        "QWEN_API_KEY": "qwen-key",
        "TOKE_PLAN_QWEN_API_KEY": "plan-key",
        "QWEN_BASE_URL": "",
        "QWEN_ENV": "",
        "DASHSCOPE_API_KEY": "sk-bailian-secret",
        "DASHSCOPE_BASE_URL": BAILIAN_BASE_URL,
        "HAPPYWAN_WORKSPACE_ID": "",
        "HAPPYWAN_REGION": "",
        "MINIMAX_H3_BASE_URL": "",
        "MINIMAX_H3_API_KEY": "",
    }
    base.update(values)
    return base


def _images(role, count, **extra):
    items = []
    for index in range(count):
        item = {"role": role, "url": "https://cdn.example/%s-%d" % (role, index)}
        item.update(extra)
        items.append(item)
    return items


class BailianHostTest(unittest.TestCase):
    """域名解析：剥后缀 + 业务空间组装 + 公共域名一律拒绝。"""

    def test_compatible_mode_suffix_is_stripped_for_both_paths(self):
        with patch.dict(os.environ, _env()):
            self.assertEqual(resolve_bailian_host(), BAILIAN_HOST)
            self.assertEqual(describe_bailian_target(), "百炼 " + BAILIAN_BASE_URL)

    def test_an_api_v1_suffix_is_stripped_too(self):
        with patch.dict(os.environ, _env(DASHSCOPE_BASE_URL=BAILIAN_HOST + "/api/v1")):
            self.assertEqual(resolve_bailian_host(), BAILIAN_HOST)

    def test_workspace_and_region_assemble_the_same_domain(self):
        with patch.dict(
            os.environ,
            _env(DASHSCOPE_BASE_URL="", HAPPYWAN_WORKSPACE_ID=WORKSPACE, HAPPYWAN_REGION=REGION),
        ):
            self.assertEqual(resolve_bailian_host(), BAILIAN_HOST)

    def test_missing_workspace_or_region_raises_instead_of_falling_back(self):
        for missing in ("HAPPYWAN_WORKSPACE_ID", "HAPPYWAN_REGION"):
            with self.subTest(missing=missing):
                with patch.dict(os.environ, _env(DASHSCOPE_BASE_URL="", **{missing: ""})):
                    with self.assertRaises(QwenError) as caught:
                        resolve_bailian_host()
                text = str(caught.exception)
                self.assertIn(missing, text)
                self.assertNotIn(QWEN_HOST, text)
                self.assertFalse(text.endswith("dashscope.aliyuncs.com"))

    def test_a_workspace_id_carrying_a_path_is_not_blindly_concatenated(self):
        with patch.dict(
            os.environ,
            _env(
                DASHSCOPE_BASE_URL="",
                HAPPYWAN_WORKSPACE_ID="ws-1/cn-beijing.maas.aliyuncs.com",
                HAPPYWAN_REGION=REGION,
            ),
        ):
            with self.assertRaises(QwenError) as caught:
                resolve_bailian_host()
        self.assertIn("不要带协议和路径", str(caught.exception))

    def test_public_dashscope_domain_is_refused(self):
        for url in ("https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com"):
            with self.subTest(url=url):
                with patch.dict(os.environ, _env(DASHSCOPE_BASE_URL=url)):
                    with self.assertRaises(QwenError) as caught:
                        resolve_bailian_host()
                self.assertIn("公共域名", str(caught.exception))

    def test_a_suffix_only_base_url_is_not_silently_the_qwen_host(self):
        with patch.dict(os.environ, _env(DASHSCOPE_BASE_URL="/compatible-mode/v1")):
            with self.assertRaises(QwenError) as caught:
                resolve_bailian_host()
        self.assertIn("没有域名", str(caught.exception))

    def test_qwen_default_client_still_ignores_the_dashscope_pair(self):
        # 既有的隔离点：qwen 侧不许因为 .env 里多了百炼变量就换域名/换密钥。
        with patch.dict(os.environ, _env(QWEN_API_KEY="", QWEN_BASE_URL="")):
            with self.assertRaises(QwenError) as caught:
                QwenClient(api_key=None, env_path=ROOT / "no-such-env-file")
        self.assertIn("QWEN_API_KEY", str(caught.exception))

    def test_platform_credentials_read_the_bailian_pair(self):
        with patch.dict(os.environ, _env()):
            host, key = platform_credentials("bailian")
            self.assertEqual(host, BAILIAN_HOST)
            self.assertEqual(key, "sk-bailian-secret")
        with patch.dict(os.environ, _env(DASHSCOPE_API_KEY="")):
            with self.assertRaises(QwenError) as caught:
                platform_credentials("bailian")
        self.assertIn("DASHSCOPE_API_KEY", str(caught.exception))


class ShippedCatalogTest(unittest.TestCase):
    """config/video_catalog.json 的注册面，以及 route_packs.json protocol 的逐键解析。"""

    def test_pack_protocol_keys_all_resolve_in_the_catalog(self):
        registry = video_registry()
        self.assertIn(PACK_PROTOCOL["platform"], registry["platforms"])
        self.assertIn(PACK_PROTOCOL["model"], registry["models"])
        for slot, name in PACK_PROTOCOL["profiles"].items():
            self.assertIn(name, registry["profiles"], slot)
        pack = json.loads((ROOT / "config" / "route_packs.json").read_text(encoding="utf-8"))
        happywan = [item for item in pack["packs"] if item.get("id") == "happywan-45"]
        self.assertEqual(1, len(happywan))
        self.assertEqual(PACK_PROTOCOL, happywan[0]["protocol"])
        seconds = happywan[0]["limits"]["unit_seconds"]
        model = registry["models"][PACK_PROTOCOL["model"]]
        self.assertEqual(seconds[0], model["duration_min"])
        self.assertEqual(seconds[1], model["duration_max"])
        self.assertEqual(happywan[0]["limits"]["resolutions"], model["resolutions"])

    def test_bailian_platform_shape(self):
        platform = platforms()["bailian"]
        self.assertEqual("dashscope", platform["adapter"])
        self.assertEqual("bailian", platform["host"])
        self.assertEqual("dashscope", platform["auth"])
        self.assertEqual("open", platform["media"])
        self.assertFalse(platform["emit_local_defaults"])

    def test_default_routes_still_land_on_wan3(self):
        table = routes()
        self.assertEqual("qwen", table["preview"]["platform"])
        self.assertEqual("wan3.0-video", table["preview"]["model"])
        self.assertEqual("qwen", table["generate"]["platform"])
        self.assertEqual("wan3.0-video", table["generate"]["model"])
        # 新开的两档才落百炼，且不能把 MiniMax 当回退模型带走。
        # 用户 2026-12-10 决定：happywan 与 wan3 同网关同 Key，只差 model 字段。
        # 原值是 "bailian"（业务空间域名），改回 bailian 只需动这两条 route。
        self.assertEqual("qwen", table["preview-480"]["platform"])
        self.assertEqual("happywan-prime", table["generate-720"]["model"])

    def test_happywan_models_emit_the_real_parameter_surface_and_no_minimax_preset(self):
        registry = video_registry()
        for key in ("happywan-prime", "happywan"):
            model = registry["models"][key]
            with self.subTest(model=key):
                self.assertEqual(2, model["duration_min"])
                self.assertEqual(45, model["duration_max"])
                self.assertEqual([-1], model["duration_extra"])
                self.assertEqual(["480P", "720P", "1080P"], model["resolutions"])
                for field in ("resolution", "ratio", "duration", "reference_task_type",
                              "audio", "return_last_frame", "output_format", "watermark"):
                    self.assertIn(field, model["emit"], field)
                self.assertNotIn("preset", model["emit"])
                self.assertNotIn("prompt_extend", model["emit"])
        self.assertEqual(50, registry["models"]["happywan-prime"]["media_limits"]["reference_image"])
        self.assertEqual(9, registry["models"]["wan3.0-video"]["media_limits"]["reference_image"])


class HappyWanSubmitTest(unittest.TestCase):
    """真·发体：用仓库里那份 catalog 的副本跑一次 happywan 提交。"""

    def setUp(self):
        root = Path(tempfile.mkdtemp())
        (root / "config").mkdir()
        shutil_copy = ROOT / "config" / "video_catalog.json"
        (root / "config" / "video_catalog.json").write_text(
            shutil_copy.read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.env_path = root / ".env"
        self.env_path.write_text("", encoding="utf-8")

    def _client(self, payload=None):
        captured, opener = _capture(payload or {"output": {"task_id": "hw-1", "task_status": "PENDING"}})
        inner = QwenClient(api_key="qwen-key", base_url=QWEN_HOST, opener=opener, env_path=self.env_path)
        client = QwenVideoClient(client=inner, env_path=self.env_path)
        return captured, client

    def test_generate_720_shares_the_qwen_gateway_and_key_with_wan3(self):
        """happywan 与 wan3 同网关同 Key（用户 2026-12-10 决定），请求体仍按 happywan 参数面。

        原测试名/断言钉的是「业务空间域名 + bailian bearer」；路由改了之后那两条断言
        必须翻过来，但**请求体的断言一条没动**——这次切换只该动 host/auth，
        不该动参数面。这正是把 platform 的 adapter/media/emit_local_defaults
        配成完全一致的原因。
        """
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            task = client.submit_video(
                "整片一次出",
                duration=45,
                aspect_ratio="9:16",
                images=_images("reference_image", 3),
                mode="generate-720",
            )
        # 不写死 host：直接和 **wan3 那条路线**解析出来的端点比——"同网关同 Key"
        # 就该这样钉，写死字符串的话以后改网关又会红一次。
        with patch.dict(os.environ, _env()):
            wan3 = resolve_plan("generate", local=False, fallback_url=QWEN_HOST,
                                fallback_key="qwen-key", env_path=None)
        self.assertEqual(wan3.base_url + VIDEO_PATH, captured["url"])
        self.assertNotIn(WORKSPACE, captured["url"], "happywan 不该再走业务空间域名")
        self.assertEqual("Bearer qwen-key", captured["authorization"])
        self.assertEqual(wan3.api_key, "qwen-key")
        self.assertEqual(captured["async"], "enable")
        body = captured["body"]
        self.assertEqual("happywan-prime", body["model"])
        self.assertEqual("720P", body["parameters"]["resolution"])
        self.assertEqual("9:16", body["parameters"]["ratio"])
        self.assertEqual(45, body["parameters"]["duration"])
        self.assertEqual("reference", body["parameters"]["reference_task_type"])
        self.assertIs(True, body["parameters"]["audio"])
        self.assertIs(True, body["parameters"]["return_last_frame"])
        self.assertEqual("mp4", body["parameters"]["output_format"])
        self.assertIs(False, body["parameters"]["watermark"])
        self.assertNotIn("preset", body["parameters"])
        self.assertNotIn("prompt_extend", body["parameters"])
        self.assertEqual(3, len(body["input"]["media"]))
        # 查询走**提交时那个 host** 的 /api/v1/tasks/{id}：路由改了 qwen 网关之后，
        # poll_url 必须跟着换，否则任务查不到（下面那条显式 platform_name="bailian"
        # 的仍解析到业务空间域名，证明 `platform_credentials` 这条路没坏）。
        with patch.dict(os.environ, _env()):
            _wan3 = resolve_plan("generate", local=False, fallback_url=QWEN_HOST,
                                 fallback_key="qwen-key", env_path=None)
        self.assertEqual(task.poll_url, _wan3.base_url + TASK_PREFIX + "hw-1")
        self.assertEqual("qwen", task.platform)
        with patch.dict(os.environ, _env()):
            client.poll("hw-1", platform_name="bailian")
        self.assertEqual(captured["url"], BAILIAN_HOST + TASK_PREFIX + "hw-1")
        self.assertEqual(captured["authorization"], "Bearer sk-bailian-secret")

    def test_preview_480_is_the_cheap_tier_of_the_same_route(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            client.submit_video("先看构图", duration=8, aspect_ratio="16:9", mode="preview-480")
        parameters = captured["body"]["parameters"]
        self.assertEqual("480P", parameters["resolution"])
        self.assertIs(False, parameters["return_last_frame"])
        self.assertEqual("auto", parameters["reference_task_type"])

    def test_duration_window_is_the_models_own_and_says_so(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            client.submit_video("智能时长", duration=-1, aspect_ratio="16:9", mode="generate-720")
            self.assertEqual(-1, captured["body"]["parameters"]["duration"])
            with self.assertRaises(QwenError) as too_long:
                client.submit_video("太长了", duration=46, mode="generate-720")
            with self.assertRaises(QwenError) as too_short:
                client.submit_video("太短了", duration=1, mode="generate-720")
        self.assertIn("2 到 45", str(too_long.exception))
        self.assertIn("-1", str(too_long.exception))
        self.assertIn("2 到 45", str(too_short.exception))
        # 46 秒在 wan3 上是「31 秒也超」，但文案不许冒充 happywan 的窗口，反之亦然。
        with self.assertRaises(QwenError) as minimax:
            video_duration(20, {"id": "MiniMax/MiniMax-H3", "duration_min": 4, "duration_max": 15})
        self.assertIn("4 到 15", str(minimax.exception))

    def test_unregistered_model_says_it_is_unregistered(self):
        with self.assertRaises(QwenError) as caught:
            video_duration(31, {"id": "some-new-model"})
        text = str(caught.exception)
        self.assertIn("没有登记 duration 区间", text)
        self.assertIn("some-new-model", text)
        self.assertNotIn("必须是 2 到 30 的整数", text)

    def test_resolution_tier_is_checked_before_the_request(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as caught:
                client.submit_video("糊", duration=10, mode="generate-720", parameters={"resolution": "768P"})
        self.assertIn("480P/720P/1080P", str(caught.exception))
        self.assertIn("768P", str(caught.exception))
        self.assertNotIn("url", captured)

    def test_media_counts_are_cut_per_route_with_measured_numbers(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as images:
                client.submit_video("图太多", duration=30, images=_images("reference_image", 51), mode="generate-720")
            with self.assertRaises(QwenError) as videos:
                client.submit_video("视频太多", duration=30, images=_images("reference_video", 11), mode="generate-720")
            with self.assertRaises(QwenError) as audio:
                client.submit_video(
                    "音频太长",
                    duration=30,
                    images=_images("reference_audio", 3, duration=20),
                    mode="generate-720",
                )
            # 50 张正好压线，发得出去。
            client.submit_video("压线", duration=30, images=_images("reference_image", 50), mode="generate-720")
        self.assertIn("reference_image 最多 50 条，实测 51 条", str(images.exception))
        self.assertIn("reference_video 最多 10 条，实测 11 条", str(videos.exception))
        self.assertIn("reference_audio 总时长上限 45 秒，实测 60 秒", str(audio.exception))
        self.assertEqual(50, len(captured["body"]["input"]["media"]))

    def test_wan3_keeps_the_stricter_caps_it_already_had(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as images:
                client.submit_video("参考图超了", duration=20, images=_images("reference_image", 10), mode="generate")
            with self.assertRaises(QwenError) as videos:
                client.submit_video("参考视频超了", duration=20, images=_images("reference_video", 6), mode="generate")
            # 同一条 10 段参考视频在 happywan 上合法（上限 10）——拦的是超量，不是新路线。
            client.submit_video("换路线就过", duration=30, images=_images("reference_video", 10), mode="generate-720")
        self.assertIn("wan3.0-video 的 reference_image 最多 9 条，实测 10 条", str(images.exception))
        self.assertIn("reference_video 最多 5 条，实测 6 条", str(videos.exception))
        self.assertEqual(10, len(captured["body"]["input"]["media"]))

    def test_frames_and_references_stay_mutually_exclusive_on_happywan(self):
        _captured, client = self._client()
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as caught:
                client.submit_video(
                    "混发",
                    duration=30,
                    images=[{"role": "first_frame", "url": "https://cdn.example/a.png"}]
                    + _images("reference_image", 1),
                    mode="generate-720",
                )
        self.assertIn("同一次提交不能同时使用首尾帧和参考素材", str(caught.exception))

    def test_reference_task_type_defaults_to_the_media_shape(self):
        self.assertEqual("auto", resolve_reference_task_type([]))
        self.assertEqual("auto", resolve_reference_task_type([{"type": "first_frame"}]))
        self.assertEqual("reference", resolve_reference_task_type([{"type": "reference_image"}]))
        self.assertEqual("extend", resolve_reference_task_type(None, "  Extend "))
        with self.assertRaises(QwenError) as caught:
            resolve_reference_task_type([], "clone")
        self.assertIn("auto、reference、edit、extend", str(caught.exception))

    def test_edit_and_extend_hard_rules_are_enforced_before_sending(self):
        _captured, client = self._client()
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as edit:
                client.submit_video(
                    "改写法", duration=45, mode="generate-720", parameters={"reference_task_type": "edit"}
                )
            with self.assertRaises(QwenError) as extend:
                client.submit_video(
                    "续写",
                    duration=10,
                    aspect_ratio="16:9",
                    images=_images("reference_video", 1),
                    mode="generate-720",
                    parameters={"reference_task_type": "extend"},
                )
            with self.assertRaises(QwenError) as mixed:
                client.submit_video(
                    "续写带了图",
                    duration=10,
                    images=_images("reference_image", 1),
                    mode="generate-720",
                    parameters={"reference_task_type": "extend"},
                )
            captured_ok, ok_client = self._client()
            ok_client.submit_video(
                "合法续写",
                duration=10,
                images=_images("reference_video", 1),
                mode="generate-720",
                parameters={"reference_task_type": "extend"},
            )
        self.assertIn("ratio=adaptive 且 duration=-1", str(edit.exception))
        self.assertIn("extend 必须 ratio=adaptive", str(extend.exception))
        self.assertIn("extend 只能带 reference_video", str(mixed.exception))
        self.assertEqual("extend", captured_ok["body"]["parameters"]["reference_task_type"])
        self.assertEqual("adaptive", captured_ok["body"]["parameters"]["ratio"])

    def test_a_text_only_happywan_submit_routes_to_the_qwen_gateway(self):
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            client.submit_video("纯文生视频", duration=12, aspect_ratio="1:1", mode="preview-480")
        with patch.dict(os.environ, _env()):
            wan3 = resolve_plan("generate", local=False, fallback_url=QWEN_HOST,
                                fallback_key="qwen-key", env_path=None)
        self.assertEqual(wan3.base_url + VIDEO_PATH, captured["url"], "与 wan3 同网关")
        self.assertNotIn("media", captured["body"]["input"])
        self.assertEqual("auto", captured["body"]["parameters"]["reference_task_type"])

    def test_rollback_to_bailian_needs_only_the_route_platform(self):
        """把 route 的 platform 改回 `bailian` 就能切回业务空间域名——不用动包/参数体。

        这条是**回滚安全网**：厂商官方文档写的是 happywan 只认
        `{WorkspaceId}.{region}.maas.aliyuncs.com`。现在走 qwen 网关是用户决定，
        前提是该网关会转发。一旦网关侧不认 `happywan-prime`，只改
        `config/video_catalog.json` 里两条 route 的 platform 就得能回去，
        `config/route_packs.json`、参数体、素材闸都不该跟着改。
        """
        fake_routes = {"preview-480": {"platform": "bailian", "model": "happywan-prime"}}
        with patch.dict(os.environ, _env()), \
                patch("AI.qwen_api.video_catalog.routes", return_value=fake_routes):
            plan = resolve_plan("preview-480", local=False, fallback_url=QWEN_HOST,
                                fallback_key="qwen-key", env_path=None)
        self.assertEqual("bailian", plan.platform)
        self.assertEqual(BAILIAN_HOST, plan.base_url)
        self.assertEqual("sk-bailian-secret", plan.api_key)
        self.assertEqual("happywan-prime", plan.model_id)

    def test_the_bailian_plan_never_leaks_a_minimax_preset(self):
        with patch.dict(os.environ, _env()):
            plan = resolve_plan("generate-720", local=False, fallback_url=QWEN_HOST, fallback_key="qwen-key")
            self.assertEqual("qwen", plan.platform)
            self.assertFalse(plan.emit_local_defaults)
            body = wire_parameters(
                plan.parameters,
                plan.emit_local_defaults,
                "16:9",
                20,
                allowed=plan.model.get("emit"),
                model=plan.model,
            )
        self.assertNotIn("preset", body)
        self.assertEqual("720P", body["resolution"])

    def test_an_override_cannot_smuggle_a_foreign_field_into_the_body(self):
        """参数覆盖通道只放行这条模型 emit 过的键：preset / prompt_extend / steps 直接报，不发。"""
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            for field in ("preset", "prompt_extend", "steps"):
                with self.assertRaises(QwenError) as caught:
                    client.submit_video("带私货", duration=20, mode="generate-720", parameters={field: "fast"})
                self.assertIn(field, str(caught.exception))
            self.assertNotIn("url", captured, "越界参数必须在发出前就拦住")
            client.submit_video("合法覆盖", duration=20, mode="generate-720", parameters={"output_format": "mov"})
        parameters = captured["body"]["parameters"]
        self.assertEqual("mov", parameters["output_format"])
        self.assertNotIn("preset", parameters)
        self.assertNotIn("prompt_extend", parameters)

    def test_total_seconds_are_only_judged_when_the_media_carry_them(self):
        """素材没标时长时不编造总时长：条数照判，总量留给人回填（不静默放行也不假报错）。"""
        captured, client = self._client()
        with patch.dict(os.environ, _env()):
            client.submit_video("没标时长", duration=30, images=_images("reference_video", 2), mode="generate-720")
        self.assertEqual(2, len(captured["body"]["input"]["media"]))
        self.assertNotIn("duration", captured["body"]["input"]["media"][0])
        with patch.dict(os.environ, _env()):
            with self.assertRaises(QwenError) as caught:
                client.submit_video(
                    "标了才拦",
                    duration=30,
                    images=_images("reference_video", 2, duration=30),
                    mode="generate-720",
                )
        self.assertIn("reference_video 总时长上限 45 秒，实测 60 秒", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
