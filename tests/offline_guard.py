"""Fail closed if a test reaches a provider call or a non-local socket."""

import urllib.parse
import urllib.request
from unittest.mock import patch

_PATCHES = []
_URL_OPEN = urllib.request.urlopen


def _boom(*_args, **_kwargs):
    raise AssertionError("offline guard: 禁止真实模型调用")


def _offline_responses_client(api_key=None, base_url=None, client=None):
    """Text-client factory guard, same caliber as the ask_text guard.

    Mirrors responses_client's own ``client=`` pass-through (graph.py:97-98):
    a caller that injects a self-stubbed client gets it back untouched — no
    .env key is read and no real client is built, so the inner stub wins.
    Without an injected client the factory would load_dotenv the untracked
    .env key and build a real OpenAI/httpx client: that request boundary
    fails closed.
    """
    if client is not None:
        return client
    raise AssertionError("offline: no text client")


def _urlopen(request, *args, **kwargs):
    url = getattr(request, "full_url", None) or str(request)
    host = urllib.parse.urlparse(url).hostname
    if host not in ("127.0.0.1", "localhost", None):
        raise AssertionError("offline guard: 禁止访问 %s" % host)
    return _URL_OPEN(request, *args, **kwargs)


def install():
    if _PATCHES:
        return
    from tests.worker_model import install_worker_bridge

    install_worker_bridge()
    targets = (
        patch("end.ai_client.ask_text", _boom),
        # 桥接把 critic 交给真实 complete_text→invoke_text；responses_client 是
        # 读 .env key、建 OpenAI/httpx 客户端的请求边界，与 ask_text 守卫同口径：
        # 未注入 client 即抛 "offline: no text client"。注入 client 的自桩
        # （LLMModel(client=…) / invoke_text(client=…)）按工厂原样直通，内层生效；
        # 消费方在测试内层 patch complete_text/responses_client 同样后启动优先，
        # uninstall 按 LIFO 恢复。
        patch("AI.qwen_api.graph.responses_client", _offline_responses_client),
        patch("urllib.request.urlopen", _urlopen),
    )
    for item in targets:
        item.start()
        _PATCHES.append(item)


def uninstall():
    from tests.worker_model import uninstall_worker_bridge

    while _PATCHES:
        _PATCHES.pop().stop()
    uninstall_worker_bridge()
