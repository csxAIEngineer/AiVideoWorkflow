"""LLM model. Every completion goes through the Qwen text graph."""


class ChatResult(object):
    def __init__(self, content, reasoning_content, model, raw=None, incomplete_reason=""):
        self.content = content or ""
        self.reasoning_content = reasoning_content or ""
        self.model = model
        raw = dict(raw) if isinstance(raw, dict) else {}
        reason = str(incomplete_reason or raw.get("incompleteReason") or "")
        if reason:
            raw["incompleteReason"] = reason
        self.raw = raw
        self.incomplete_reason = reason


class LLMModel(object):
    def __init__(self, client=None):
        self.client = client

    def complete(self, messages, model, max_tokens, timeout, kind=None, effort=None):
        from AI.qwen_api.client import QwenError
        from AI.qwen_api.graph import invoke_text
        from AI.script import normalize_model

        name = normalize_model(model)
        options = {
            "model": name,
            "max_output_tokens": max_tokens,
            "timeout": timeout,
            "client": self.client,
        }
        if effort and kind != "drill":
            options["effort"] = effort
        kind_name = "understand" if kind == "drill" else "generate"
        try:
            turned = invoke_text(kind_name, messages, **options)
        except QwenError:
            # 原样抛，不转成 RuntimeError(str(error))：那句文案本来就来自 QwenError，
            # 转一次只会在上层留下一个字符串，把 status / category / fatal / retryable
            # 全磨掉 —— 于是「千问账号欠费」这种重试 100% 无用的失败又被塞进返修循环。
            # QwenError 本身就是 RuntimeError 的子类，所以 end/stage_runner.py 与
            # Agents/workers/*.py 里那些 `except RuntimeError` 一行都不用改，照常接住；
            # 想分流的人读 getattr(error, "fatal", "") 与 error.retryable（或
            # AI.qwen_api.client.account_fatal_reason(error)）。
            raise
        except RuntimeError:
            raise
        except Exception as error:
            raise RuntimeError("文本请求失败：%s" % error)
        return _chat_result(name, turned)


def _chat_result(name, turned):
    reason = turned.get("incomplete_reason") or ""
    finish = turned.get("finish_reason") or ""
    raw = {
        "status": turned.get("status") or "",
        "outputTokens": turned.get("output_tokens") or 0,
        "inputTokens": turned.get("input_tokens") or 0,
        "reasoningTokens": turned.get("reasoning_tokens") or 0,
        "items": turned.get("items") or [],
        "error": turned.get("error") or "",
    }
    if reason:
        raw["incompleteReason"] = reason
    if finish:
        raw["finishReason"] = finish
    return ChatResult(turned.get("output") or "", "", name, raw, incomplete_reason=reason)
