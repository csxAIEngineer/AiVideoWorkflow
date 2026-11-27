"""ER-03: idempotent downloads retry transient network errors with backoff.

Generation POSTs stay single-attempt (not idempotent, retry double-bills).
Download retries live inside the API helper and do not consume the render
step-level retry budget.
"""

import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from AI.minimax_api.image import MiniMaxImageClient, MiniMaxImageError
from AI.qwen_api.client import (
    DOWNLOAD_ATTEMPTS,
    DOWNLOAD_BACKOFF_SECONDS,
    QwenClient,
    QwenError,
    is_transient_download_error,
    retry_download,
)


class _Body(object):
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return self.payload

    def close(self):
        return None


def _reset_error():
    return urllib.error.URLError(ConnectionResetError(54, "Connection reset by peer"))


def _http_error(code=404):
    return urllib.error.HTTPError("https://cdn.example/a.png", code, "not found", {}, io.BytesIO(b"not found"))


class RetryHelperTest(unittest.TestCase):
    def test_transient_classification(self):
        self.assertTrue(is_transient_download_error(_reset_error()))
        self.assertTrue(is_transient_download_error(TimeoutError("timed out")))
        self.assertTrue(is_transient_download_error(ConnectionResetError(54, "reset")))
        self.assertFalse(is_transient_download_error(_http_error()))
        self.assertFalse(is_transient_download_error(ValueError("bad")))

    def test_bounded_attempts_and_backoff(self):
        calls = []
        waits = []

        def fetch():
            calls.append(1)
            if len(calls) < DOWNLOAD_ATTEMPTS:
                raise _reset_error()
            return b"ok"

        self.assertEqual(retry_download(fetch, sleep=waits.append), b"ok")
        self.assertEqual(len(calls), DOWNLOAD_ATTEMPTS)
        self.assertEqual(waits, list(DOWNLOAD_BACKOFF_SECONDS))

    def test_persistent_failure_raises_after_the_cap(self):
        calls = []

        def fetch():
            calls.append(1)
            raise _reset_error()

        with self.assertRaises(urllib.error.URLError):
            retry_download(fetch, sleep=lambda _s: None)
        self.assertEqual(len(calls), DOWNLOAD_ATTEMPTS)

    def test_http_error_is_not_retried(self):
        calls = []

        def fetch():
            calls.append(1)
            raise _http_error()

        with self.assertRaises(urllib.error.HTTPError):
            retry_download(fetch, sleep=lambda _s: None)
        self.assertEqual(len(calls), 1)


class QwenDownloadRetryTest(unittest.TestCase):
    def _client(self, opener):
        return QwenClient(api_key="test-key", base_url="https://api.example", opener=opener, env_path="/tmp/aivideo-no-env")

    def test_connection_reset_then_success(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(request.full_url)
            if len(calls) < 3:
                raise _reset_error()
            return _Body(b"mp4")

        dest = Path(tempfile.mkdtemp()) / "clip.mp4"
        with patch("AI.qwen_api.client.time.sleep") as sleep:
            saved = self._client(opener).download("https://cdn.example/a.mp4", dest)
        self.assertEqual(saved.read_bytes(), b"mp4")
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertFalse(dest.with_suffix(".mp4.part").exists())

    def test_persistent_reset_raises_qwen_error_after_cap(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(1)
            raise _reset_error()

        dest = Path(tempfile.mkdtemp()) / "clip.mp4"
        with patch("AI.qwen_api.client.time.sleep"):
            with self.assertRaises(QwenError) as caught:
                self._client(opener).download("https://cdn.example/a.mp4", dest)
        self.assertIn("下载网络错误", str(caught.exception))
        self.assertEqual(len(calls), DOWNLOAD_ATTEMPTS)

    def test_http_404_is_not_retried(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(1)
            raise _http_error()

        dest = Path(tempfile.mkdtemp()) / "clip.mp4"
        with self.assertRaises(QwenError) as caught:
            self._client(opener).download("https://cdn.example/a.mp4", dest)
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(len(calls), 1)


class MiniMaxDownloadRetryTest(unittest.TestCase):
    def _client(self, opener):
        return MiniMaxImageClient(api_key="still-key", opener=opener, base_url="https://api.example", env_path="/tmp/aivideo-no-env")

    def test_connection_reset_then_success(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(request.get_method())
            if len(calls) < 3:
                raise _reset_error()
            return _Body(b"\x89PNGstill")

        dest = Path(tempfile.mkdtemp()) / "hero.png"
        with patch("AI.qwen_api.client.time.sleep") as sleep:
            saved = self._client(opener).download_image("https://cdn.example/a.png", dest)
        self.assertEqual(saved.read_bytes(), b"\x89PNGstill")
        self.assertEqual(calls, ["GET", "GET", "GET"])
        self.assertEqual(sleep.call_count, 2)

    def test_generation_post_stays_single_attempt(self):
        calls = []

        def opener(request, data=None, timeout=None):
            calls.append(request.get_method())
            raise _reset_error()

        with self.assertRaises(MiniMaxImageError):
            self._client(opener).submit_image("雨夜", size="16:9")
        self.assertEqual(calls, ["POST"])

    def test_read_timeout_is_retried(self):
        calls = []

        class _TimeoutBody(object):
            def read(self):
                raise TimeoutError("read timed out")

            def close(self):
                return None

        def opener(request, timeout=None):
            calls.append(1)
            if len(calls) < 2:
                return _TimeoutBody()
            return _Body(b"png")

        dest = Path(tempfile.mkdtemp()) / "hero.png"
        with patch("AI.qwen_api.client.time.sleep"):
            saved = self._client(opener).download_image("https://cdn.example/a.png", dest)
        self.assertEqual(saved.read_bytes(), b"png")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
