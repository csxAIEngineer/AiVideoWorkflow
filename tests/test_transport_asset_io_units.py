"""Direct unit tests for the AR-02 batch-4 split modules.

end/http_transport.py and end/asset_io.py must work standalone (no top-level
end.server import) while every patch("end.server.X") target keeps resolving
through the old namespace. HTTP-level behavior is already locked by
tests/test_static_cache.py and tests/test_media_range.py; here we pin the
pure helpers directly (gzip LRU, Range parsing, asset guards) and the
facade/patch contract that the move must preserve.
"""

import gzip
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import end.asset_io as asset_io
import end.http_transport as http_transport
import end.server as server


class GzipBodyCacheLRUTest(unittest.TestCase):
    def test_evicts_least_recently_used_by_entries(self):
        cache = http_transport._GzipBodyCache(max_entries=2, max_bytes=1024)
        cache.put("a", b"1")
        cache.put("b", b"2")
        cache.get("a")  # refresh recency of a
        cache.put("c", b"3")
        self.assertIsNone(cache.get("b"))
        self.assertEqual(cache.get("a"), b"1")
        self.assertEqual(cache.get("c"), b"3")
        self.assertEqual(len(cache), 2)
        self.assertEqual(cache.nbytes, 2)

    def test_evicts_by_byte_budget_and_tracks_nbytes(self):
        cache = http_transport._GzipBodyCache(max_entries=10, max_bytes=5)
        cache.put("a", b"123")
        cache.put("b", b"456")
        self.assertIsNone(cache.get("a"))
        self.assertEqual(cache.nbytes, 3)
        cache.put("c", b"78")
        self.assertEqual(cache.nbytes, 5)

    def test_oversized_value_is_rejected(self):
        cache = http_transport._GzipBodyCache(max_entries=10, max_bytes=4)
        cache.put("a", b"1")
        cache.put("big", b"12345")
        self.assertIsNone(cache.get("big"))
        self.assertEqual(cache.get("a"), b"1")
        self.assertEqual(cache.nbytes, 1)

    def test_put_same_key_replaces_without_double_counting(self):
        cache = http_transport._GzipBodyCache(max_entries=2, max_bytes=100)
        cache.put("a", b"123")
        cache.put("a", b"9")
        self.assertEqual(cache.get("a"), b"9")
        self.assertEqual(len(cache), 1)
        self.assertEqual(cache.nbytes, 1)

    def test_clear_resets_items_and_bytes(self):
        cache = http_transport._GzipBodyCache()
        cache.put("a", b"123")
        cache.clear()
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.nbytes, 0)
        self.assertIsNone(cache.get("a"))


class ParseBytesRangeTest(unittest.TestCase):
    def parse(self, header, size):
        return http_transport._parse_bytes_range(header, size)

    def test_absent_and_invalid(self):
        self.assertEqual(self.parse(None, 100), ("none", None))
        self.assertEqual(self.parse("", 100), ("none", None))
        self.assertEqual(self.parse("items=0-1", 100), ("invalid", None))
        self.assertEqual(self.parse("bytes=abc", 100), ("invalid", None))
        self.assertEqual(self.parse("bytes=-", 100), ("invalid", None))
        self.assertEqual(self.parse("bytes=x-2", 100), ("invalid", None))

    def test_multi_range_is_reported_not_parsed(self):
        self.assertEqual(self.parse("bytes=0-1,4-5", 100), ("multi", None))

    def test_closed_open_and_suffix_ranges(self):
        self.assertEqual(self.parse("bytes=0-49", 100), ("range", (0, 49)))
        self.assertEqual(self.parse("bytes=50-", 100), ("range", (50, 99)))
        self.assertEqual(self.parse("bytes=-30", 100), ("range", (70, 99)))
        self.assertEqual(self.parse("bytes=-500", 100), ("range", (0, 99)))

    def test_end_is_clamped_to_size(self):
        self.assertEqual(self.parse("bytes=90-500", 100), ("range", (90, 99)))

    def test_unsatisfiable(self):
        self.assertEqual(self.parse("bytes=100-", 100), ("unsatisfiable", None))
        self.assertEqual(self.parse("bytes=5-4", 100), ("unsatisfiable", None))
        self.assertEqual(self.parse("bytes=-0", 100), ("unsatisfiable", None))
        self.assertEqual(self.parse("bytes=0-1", 0), ("unsatisfiable", None))
        self.assertEqual(self.parse("bytes=-5", 0), ("unsatisfiable", None))


class ConditionalHeaderTest(unittest.TestCase):
    def test_if_none_match(self):
        etag = '"abc"'
        self.assertFalse(http_transport._if_none_match(None, etag))
        self.assertTrue(http_transport._if_none_match("*", etag))
        self.assertTrue(http_transport._if_none_match('"abc"', etag))
        self.assertTrue(http_transport._if_none_match('W/"abc"', etag))
        self.assertTrue(http_transport._if_none_match('"x", "abc"', etag))
        self.assertFalse(http_transport._if_none_match('"x", "y"', etag))

    def test_if_range(self):
        etag = '"10-123"'
        self.assertTrue(http_transport._if_range_allows(None, etag, 100))
        self.assertTrue(http_transport._if_range_allows("", etag, 100))
        self.assertFalse(http_transport._if_range_allows('W/"10-123"', etag, 100))
        self.assertTrue(http_transport._if_range_allows('"10-123"', etag, 100))
        self.assertFalse(http_transport._if_range_allows('"other"', etag, 100))
        self.assertFalse(http_transport._if_range_allows("not a date", etag, 100))

    def test_etag_shape(self):
        self.assertEqual(http_transport._etag_for("d", False), '"d"')
        self.assertEqual(http_transport._etag_for("d", True), '"d-gzip"')


class NegotiateGzipTest(unittest.TestCase):
    def test_non_compressible_type_stays_raw(self):
        raw = b"x" * 5000
        body, gzipped, digest = http_transport.negotiate_gzip(raw, "image/png", "gzip")
        self.assertEqual(body, raw)
        self.assertFalse(gzipped)
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_tiny_body_stays_raw(self):
        body, gzipped, _ = http_transport.negotiate_gzip(b"hi", "text/plain", "gzip")
        self.assertEqual(body, b"hi")
        self.assertFalse(gzipped)

    def test_compressible_accepted_body_is_gzipped(self):
        raw = ("hello world " * 200).encode("utf-8")
        body, gzipped, _ = http_transport.negotiate_gzip(raw, "application/json", "gzip")
        self.assertTrue(gzipped)
        self.assertEqual(gzip.decompress(body), raw)

    def test_incompressible_payload_stays_raw_even_when_accepted(self):
        raw = os.urandom(4096)
        body, gzipped, _ = http_transport.negotiate_gzip(raw, "text/plain", "gzip")
        self.assertEqual(body, raw)
        self.assertFalse(gzipped)

    def test_gzip_body_uses_server_owned_singleton(self):
        # tests rebind server._STATIC_GZIP_CACHE; _gzip_body must follow it.
        sentinel = http_transport._GzipBodyCache(max_entries=1, max_bytes=1024)
        with patch.object(server, "_STATIC_GZIP_CACHE", sentinel):
            raw = b"y" * 100
            digest = hashlib.sha256(raw).hexdigest()
            body = http_transport._gzip_body(raw, digest)
            self.assertEqual(sentinel.get(digest), body)
            self.assertEqual(http_transport._gzip_body(raw, digest), body)


class StaticCachePolicyTest(unittest.TestCase):
    def test_html_always_revalidates(self):
        got = http_transport.cache_control_for_static(Path("index.html"), "text/html", "", b"<html>")
        self.assertEqual(got, "no-cache")

    def test_matching_hash_is_immutable_and_stale_hash_is_not(self):
        raw = b"body{}"
        token = http_transport.content_hash_for_bytes(raw)
        self.assertEqual(len(token), http_transport._CONTENT_HASH_LENGTH)
        good = http_transport.cache_control_for_static(Path("app.js"), "text/javascript", "h=" + token, raw)
        self.assertIn("immutable", good)
        bad = http_transport.cache_control_for_static(Path("app.js"), "text/javascript", "h=stale", raw)
        self.assertEqual(bad, "no-cache")
        missing = http_transport.cache_control_for_static(Path("app.js"), "text/javascript", "", raw)
        self.assertEqual(missing, "no-cache")

    def test_requested_content_hash(self):
        self.assertEqual(http_transport.requested_content_hash("h=abc"), "abc")
        self.assertEqual(http_transport.requested_content_hash(""), "")
        self.assertFalse(http_transport.content_hash_matches_file("", b"x"))


class AssetPureHelperTest(unittest.TestCase):
    def test_image_kind(self):
        self.assertEqual(asset_io._image_kind(b"\x89PNG\r\n\x1a\nrest"), "png")
        self.assertEqual(asset_io._image_kind(b"\xff\xd8\xffrest"), "jpeg")
        self.assertEqual(asset_io._image_kind(b"RIFF\x00\x00\x00\x00WEBPrest"), "webp")
        self.assertEqual(asset_io._image_kind(b"GIF89a"), "")

    def test_replace_mode(self):
        for value in (None, "", "asset", "资产图"):
            self.assertEqual(asset_io._replace_mode(value), "asset")
        for value in ("reference", "参考图"):
            self.assertEqual(asset_io._replace_mode(value), "reference")
        with self.assertRaises(ValueError):
            asset_io._replace_mode("video")

    def test_reference_still_id_is_bounded(self):
        self.assertEqual(asset_io._reference_still_id("图1"), "图1_upload")
        long_id = "a" * 80
        got = asset_io._reference_still_id(long_id)
        self.assertLessEqual(len(got), 64)
        self.assertTrue(got.endswith("_upload"))

    def test_asset_id_ok_rejects_traversal(self):
        self.assertTrue(asset_io._asset_id_ok("图1"))
        self.assertTrue(asset_io._asset_id_ok("A-1_b"))
        self.assertFalse(asset_io._asset_id_ok(""))
        self.assertFalse(asset_io._asset_id_ok("../x"))
        self.assertFalse(asset_io._asset_id_ok("a/b"))
        self.assertFalse(asset_io._asset_id_ok("a b"))

    def test_attach_asset_reference_dedupes_and_writes_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            spec = {"assets": [{"id": "A1", "references": ["R0", "A1", "R0"]}]}
            (folder / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
            got = asset_io._attach_asset_reference(folder, "A1", "A1_upload")
            self.assertEqual(got["assets"][0]["references"], ["R0", "A1_upload"])
            on_disk = json.loads((folder / "spec.json").read_text(encoding="utf-8"))
            self.assertEqual(on_disk["assets"][0]["references"], ["R0", "A1_upload"])
            # attaching twice does not duplicate
            got = asset_io._attach_asset_reference(folder, "A1", "A1_upload")
            self.assertEqual(got["assets"][0]["references"], ["R0", "A1_upload"])
            with self.assertRaises(ValueError):
                asset_io._attach_asset_reference(folder, "NOPE", "x")


class FacadeAndPatchContractTest(unittest.TestCase):
    def test_server_reexports_are_the_same_objects(self):
        for name in (
            "Handler", "_GzipBodyCache", "_accepts_gzip", "_etag_for", "_if_none_match",
            "_gzip_body", "negotiate_gzip", "content_hash_for_bytes", "requested_content_hash",
            "content_hash_matches_file", "cache_control_for_static", "rewrite_html_asset_urls",
            "_file_etag", "_parse_bytes_range", "_if_range_allows", "_send_media_file",
            "_COMPRESSIBLE_TYPES", "_CONTENT_HASH_LENGTH", "_MEDIA_CHUNK",
        ):
            self.assertIs(getattr(server, name), getattr(http_transport, name), name)
        for name in (
            "save_asset_image", "store_materials", "public_materials", "_png_bytes",
            "_image_kind", "_ffmpeg_png_bytes", "_replace_mode", "_reference_still_id",
            "_asset_id_ok", "_reject_busy_replace", "_attach_asset_reference",
            "_note_reference_reading", "_retire_asset_file", "_save_direct_asset",
            "_save_reference_image",
        ):
            self.assertIs(getattr(server, name), getattr(asset_io, name), name)

    def test_singletons_stay_owned_by_server(self):
        for name in ("_REQUEST_CTX", "_AGENT_QUEUE", "_JOB_PROJECT", "_STATIC_GZIP_CACHE"):
            self.assertTrue(hasattr(server, name), name)
            self.assertFalse(hasattr(asset_io, name), name)
            self.assertFalse(hasattr(http_transport, name), name)

    def test_patched_png_bytes_resolves_through_server(self):
        # tests/test_delete_safety.py patches server._png_bytes before calling
        # rpc_set_asset_image -> save_asset_image; the moved code must see it.
        with patch.object(server, "_png_bytes", return_value=b"PNG") as png, patch.object(
            asset_io, "_save_direct_asset", return_value={"ok": True}
        ) as direct:
            got = asset_io.save_asset_image("p1", "A1", b"raw", None)
        self.assertEqual(got, {"ok": True})
        png.assert_called_once_with(b"raw")
        direct.assert_called_once_with("p1", "A1", b"PNG")

    def test_patched_read_upload_resolves_through_server(self):
        # tests/test_project_api.py patches end.server.read_upload; the moved
        # reference-upload path must call the patched symbol, not a fresh binding.
        import inspect

        for fn in (asset_io._save_reference_image, asset_io.store_materials):
            source = inspect.getsource(fn)
            self.assertIn("server.read_upload(", source)
            self.assertNotIn("from end.ai_client import", source)

    def test_new_modules_have_no_top_level_end_imports(self):
        import ast

        for module in (asset_io, http_transport):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, ast.ImportFrom):
                    self.assertFalse((node.module or "").startswith("end"), module.__name__)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("end"), module.__name__)


if __name__ == "__main__":
    unittest.main()