"""Provider proxies. Render keeps the retry loop; the HTTP calls stay in AI."""

from end.ai_client import RemoteError, await_job, call

# 厂商 ``usage`` 里按秒计费要用的那几位（原样存，不换算、不补默认值）。
# 名字照厂商回体：``duration`` / ``output_video_duration`` / ``input_video_duration`` /
# ``fps`` / ``SR`` / ``ratio``。表外的键也一并留着——事后要查的就是"它当时到底写了什么"。
USAGE_FIELDS = ("duration", "output_video_duration", "input_video_duration", "fps", "SR", "ratio")
# usage 里"这一发**成片**给了几秒"的候选键，按优先级。``input_video_duration`` 不在列：
# 那是参考视频的秒数，拿它当成片秒数会把 extend 那一支对账对反。
USAGE_OUTPUT_KEYS = ("output_video_duration", "duration", "video_duration")


def usage_record(task):
    """把这一发出镜任务的 ``usage`` 落成可查的形状。

    厂商没给（老项目 / 别的平台 / 老 ``VideoTask`` 根本没有这个属性）→ ``{"recorded": False}``，
    **一个字段都不编**：与前端 ``ROUTE_UNRECORDED_TEXT`` 同一纪律，宁可说未记录，
    也不拿 0 或请求秒数冒充厂商声明值——冒充一次，"厂商真给了 45"和"我们不知道给没给"就混了。
    """
    raw = getattr(task, "usage", None)
    if raw is None and isinstance(task, dict):
        raw = task.get("usage")
    if not isinstance(raw, dict) or not raw:
        return {"recorded": False}
    record = {"recorded": True}
    for key in USAGE_FIELDS:
        if raw.get(key) not in (None, ""):
            record[key] = raw.get(key)
    for key, value in raw.items():
        name = str(key)
        if name not in record and value not in (None, ""):
            record[name] = value
    return record


def usage_output_claim(usage):
    """``(键名, 秒数)``：厂商在 usage 里用哪一位声明了成片秒数。没声明 → ``("", None)``。"""
    if not isinstance(usage, dict) or not usage.get("recorded"):
        return "", None
    for key in USAGE_OUTPUT_KEYS:
        try:
            seconds = float(usage.get(key))
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return str(key), seconds
    return "", None


def usage_output_seconds(usage):
    """厂商在 usage 里声明的**成片**秒数。没声明 → ``None``（不猜、不按请求值补）。"""
    return usage_output_claim(usage)[1]


class RemoteTask(object):
    def __init__(self, payload):
        data = payload or {}
        self.id = str(data.get("id") or "")
        self.status = data.get("status") or ""
        self.url = data.get("url") or ""
        self.error = data.get("error") or ""
        self.poll_url = data.get("poll_url") or ""
        self.platform = data.get("platform") or ""
        self.revised_prompt = data.get("revised_prompt") or ""
        # 与 AI/api.py:_video 对称：这两个键少一个，尾帧就出不了 AI 进程。
        self.tail_frame_url = str(data.get("tail_frame_url") or "")
        self.usage = data.get("usage") or {}


class RemoteImageClient(object):
    def submit_image(self, prompt, size=None, quality=None, image=None, timeout=60):
        del quality
        # The still call is synchronous and can run for 600s. A shorter RPC
        # timeout would look like a failure and submit a second billed image.
        wait = 660
        try:
            asked = int(timeout or 0)
        except (TypeError, ValueError):
            asked = 0
        if asked > wait:
            wait = asked
        return RemoteTask(
            call(
                "image.submit",
                {"prompt": prompt or "", "image": image, "size": size or ""},
                timeout=wait,
            )
        )

    def query_status(self, task_id, timeout=60):
        del timeout
        return RemoteTask(call("image.query", {"task_id": task_id}, timeout=90))

    def get_result(self, task_id, timeout=60):
        del timeout
        return RemoteTask(call("image.result", {"task_id": task_id}, timeout=90))

    def download_image(self, url, dest, timeout=120):
        del timeout
        result = call("image.download", {"url": url or "", "dest": str(dest)}, timeout=180)
        return result.get("path") or str(dest)


class RemoteVideoClient(object):
    def submit_video(
        self,
        text,
        model="MiniMax/MiniMax-H3",
        duration=4,
        aspect_ratio="",
        images=None,
        idempotency_key=None,
        timeout=180,
        mode="generate",
    ):
        return RemoteTask(
            call(
                "video.submit",
                {
                    "text": text or "",
                    "model": model,
                    "duration": duration,
                    "aspect_ratio": aspect_ratio,
                    "images": images,
                    "idempotency_key": idempotency_key,
                    "timeout": timeout,
                    "mode": mode or "generate",
                },
                timeout=int(timeout or 180) + 30,
            )
        )

    def poll_video(self, task, timeout=60):
        payload = {
            "task_id": getattr(task, "id", "") or "",
            "poll_url": getattr(task, "poll_url", "") or "",
            "timeout": timeout,
        }
        platform = str(getattr(task, "platform", "") or "").strip()
        if platform:
            payload["platform"] = platform
        return RemoteTask(call("video.poll", payload, timeout=int(timeout or 60) + 30))

    def download_video(self, task, dest, timeout=300):
        result = call(
            "video.download",
            {
                "task_id": getattr(task, "id", "") or "",
                "poll_url": getattr(task, "poll_url", "") or "",
                "url": getattr(task, "url", "") or "",
                "status": getattr(task, "status", "") or "",
                "dest": str(dest),
                "timeout": timeout,
            },
            timeout=int(timeout or 300) + 30,
        )
        return result.get("path") or str(dest)


class RemoteAudio(object):
    """Qwen speech. Music is refused. The render loop still decides when to ask."""

    def synthesize(self, text, dest, voice_id=None):
        result = await_job(
            "audio.speak",
            {"text": text or "", "dest": str(dest), "voice_id": voice_id or ""},
        )
        return (result or {}).get("path") or str(dest)

    def generate_music(self, prompt, dest):
        result = call(
            "audio.compose",
            {"prompt": prompt or "", "dest": str(dest)},
            timeout=360,
        )
        return result.get("path") or str(dest)


class LayoutClient(object):
    """Speech and music through the agent layout, for callers that pass no layout."""

    def speak(self, text, dest, voice_id=None):
        result = await_job(
            "layout.speak",
            {"text": text or "", "dest": str(dest), "voice_id": voice_id or ""},
        )
        return (result or {}).get("path") or str(dest)

    def compose(self, prompt, dest):
        result = call("layout.compose", {"prompt": prompt or "", "dest": str(dest)}, timeout=150)
        return result.get("path") or str(dest)


__all__ = [
    "LayoutClient",
    "RemoteAudio",
    "RemoteError",
    "RemoteImageClient",
    "RemoteTask",
    "RemoteVideoClient",
    "USAGE_FIELDS",
    "USAGE_OUTPUT_KEYS",
    "usage_output_claim",
    "usage_output_seconds",
    "usage_record",
]
