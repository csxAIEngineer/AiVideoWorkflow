"""HTTP transport split out of end/server.py (AR-02, batch 4).

Pure move, behavior unchanged: gzip negotiation, static-file caching, media
Range streaming, and the request Handler. Business entry points (rpc_call,
_REQUEST_CTX, _build_request_ctx, the auth guards, STATIC, DEBUG_FILES, ...)
stay owned by end.server and are resolved through it at call time so every
patch("end.server.X") keeps working. main() stays in server.py.
"""

import email.utils
import gzip
import hashlib
import ipaddress
import json
import mimetypes
import os
import re
import threading
import traceback
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse, urlunparse


_COMPRESSIBLE_TYPES = frozenset(
    {
        "text/html",
        "text/css",
        "text/javascript",
        "text/plain",
        "text/xml",
        "text/markdown",
        "application/javascript",
        "application/json",
        "application/xml",
        "application/xhtml+xml",
        "image/svg+xml",
    }
)
_MIN_GZIP_BYTES = 32
_MAX_GZIP_SOURCE_BYTES = 2 * 1024 * 1024
_GZIP_CACHE_MAX_ENTRIES = 32
_GZIP_CACHE_MAX_BYTES = 2 * 1024 * 1024


class _GzipBodyCache:
    """Bounded LRU cache of gzip bodies, keyed by content digest, not the query string."""

    def __init__(self, max_entries=_GZIP_CACHE_MAX_ENTRIES, max_bytes=_GZIP_CACHE_MAX_BYTES):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._items = OrderedDict()
        self._nbytes = 0

    def clear(self):
        with self._lock:
            self._items.clear()
            self._nbytes = 0

    def get(self, key):
        with self._lock:
            value = self._items.get(key)
            if value is not None:
                self._items.move_to_end(key)
            return value

    def put(self, key, value):
        with self._lock:
            existing = self._items.pop(key, None)
            if existing is not None:
                self._nbytes -= len(existing)
            if len(value) > self.max_bytes:
                return
            while self._items and (
                len(self._items) >= self.max_entries or self._nbytes + len(value) > self.max_bytes
            ):
                _, evicted = self._items.popitem(last=False)
                self._nbytes -= len(evicted)
            self._items[key] = value
            self._nbytes += len(value)

    def __len__(self):
        with self._lock:
            return len(self._items)

    @property
    def nbytes(self):
        with self._lock:
            return self._nbytes



def _pro_origin_allowed(url):
    """允许回跳配置的 Pro 公网来源（同机不同端口，登录后回 Pro 画布）。"""
    for key in ("AIVIDEO_PRO_URL", "AIVIDEO_PRO_ORIGIN"):
        base = urlparse(os.environ.get(key) or "")
        if base.scheme == url.scheme and base.netloc == url.netloc:
            return True
    return False


def _safe_next(raw):
    """登录/登出回跳地址：仅允许回环或配置的 Pro 来源 http(s)，防开放重定向与响应头注入；其余回首页。"""
    text = str(raw or "")
    if any(ch in text for ch in "\r\n\t\0"):
        return "/"
    try:
        url = urlparse(text)
    except ValueError:
        return "/"
    if url.scheme in ("http", "https") and (url.hostname in ("127.0.0.1", "localhost", "::1") or _pro_origin_allowed(url)):
        return urlunparse((url.scheme, url.netloc, url.path or "/", url.params, url.query, url.fragment))
    return "/"


def _media_type(content_type):
    return (content_type or "").split(";", 1)[0].strip().lower()


def _is_compressible(content_type):
    return _media_type(content_type) in _COMPRESSIBLE_TYPES


def _accepts_gzip(header):
    """Whether gzip is an acceptable content-coding, including q=0, case, and *."""
    if header is None:
        return False
    text = header.strip()
    if not text:
        return False
    coding_q = {}
    for raw in text.split(","):
        item = raw.strip()
        if not item:
            continue
        parts = [part.strip() for part in item.split(";")]
        coding = parts[0].strip().lower()
        if not coding:
            continue
        q = 1.0
        for param in parts[1:]:
            if not param:
                continue
            name, _, value = param.partition("=")
            if name.strip().lower() != "q":
                continue
            raw_q = value.strip()
            if len(raw_q) >= 2 and raw_q[0] == raw_q[-1] and raw_q[0] in "\"\"'":
                raw_q = raw_q[1:-1].strip()
            try:
                q = float(raw_q)
            except ValueError:
                q = 0.0
            if q < 0:
                q = 0.0
            elif q > 1:
                q = 1.0
        coding_q[coding] = q
    if "gzip" in coding_q:
        return coding_q["gzip"] > 0
    if "*" in coding_q:
        return coding_q["*"] > 0
    return False


def _etag_for(digest, gzipped):
    return '"%s%s"' % (digest, "-gzip" if gzipped else "")


def _if_none_match(header, etag):
    if not header:
        return False
    text = header.strip()
    if text == "*":
        return True
    wanted = etag.strip()
    for raw in text.split(","):
        item = raw.strip()
        if item[:2].lower() == "w/":
            item = item[2:].strip()
        if item == "*" or item == wanted:
            return True
    return False


def _gzip_body(raw, digest):
    from end import server
    cached = server._STATIC_GZIP_CACHE.get(digest)
    if cached is not None:
        return cached
    compressed = gzip.compress(raw, compresslevel=6)
    server._STATIC_GZIP_CACHE.put(digest, compressed)
    return compressed


def negotiate_gzip(raw, content_type, accept_encoding):
    """Return (body, gzipped, digest). Compress only when accepted, in range, and smaller."""
    digest = hashlib.sha256(raw).hexdigest()
    use_gzip = (
        _is_compressible(content_type)
        and _accepts_gzip(accept_encoding)
        and _MIN_GZIP_BYTES <= len(raw) <= _MAX_GZIP_SOURCE_BYTES
    )
    if not use_gzip:
        return raw, False, digest
    compressed = _gzip_body(raw, digest)
    if len(compressed) < len(raw):
        return compressed, True, digest
    return raw, False, digest


_CONTENT_HASH_QUERY = "h"
_CONTENT_HASH_LENGTH = 16
_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
_REVALIDATE_CACHE = "no-cache"
_HASHABLE_ASSET_SUFFIXES = (".css", ".js", ".mjs")
_ASSET_REF_RE = re.compile(
    r'(?P<attr>src|href)(?P<eq>\s*=\s*)(?P<quote>["\'])(?P<url>[^"\']+)(?P=quote)',
    re.IGNORECASE,
)


def content_hash_for_bytes(raw):
    """Short sha256 of the file bytes, used as the public ?h= cache token."""
    return hashlib.sha256(raw).hexdigest()[:_CONTENT_HASH_LENGTH]


def requested_content_hash(query):
    """The ?h= token from a request URL, or empty if the client did not send one."""
    values = parse_qs(query or "", keep_blank_values=True).get(_CONTENT_HASH_QUERY) or []
    return values[0] if values else ""


def content_hash_matches_file(query, raw):
    """True only when ?h= is present and equals a hash of the current file bytes."""
    token = requested_content_hash(query)
    return bool(token) and token == content_hash_for_bytes(raw)


def cache_control_for_static(file_path, content_type, query, raw):
    """HTML always revalidates so a new deploy can point at new hashes.

    CSS and JS may be cached immutably only when the request ?h= matches
    the current file. Manual ?v= tokens, missing hashes, and stale hashes
    must not be treated as immutable: the client still gets the current file.
    """
    if _media_type(content_type) in ("text/html", "application/xhtml+xml"):
        return _REVALIDATE_CACHE
    suffix = file_path.suffix.lower()
    if suffix in _HASHABLE_ASSET_SUFFIXES and content_hash_matches_file(query, raw):
        return _IMMUTABLE_CACHE
    return _REVALIDATE_CACHE


def _local_static_asset_path(url, html_dir, static_root):
    raw_url = (url or "").strip()
    if not raw_url or raw_url.startswith(("#", "data:", "mailto:", "javascript:")):
        return None
    parsed = urlparse(raw_url)
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path
    if not path.lower().endswith(_HASHABLE_ASSET_SUFFIXES):
        return None
    static_root = static_root.resolve()
    if path.startswith("/"):
        candidate = (static_root / path.lstrip("/")).resolve()
    else:
        candidate = (html_dir / path).resolve()
    try:
        candidate.relative_to(static_root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _url_with_content_hash(url, digest):
    parsed = urlparse(url)
    return urlunparse(parsed._replace(query="%s=%s" % (_CONTENT_HASH_QUERY, digest)))


def rewrite_html_asset_urls(html, html_path, static_root):
    """Rewrite local CSS/JS refs in served HTML to ?h=<content hash>."""
    try:
        text = html.decode("utf-8")
    except UnicodeDecodeError:
        return html

    html_dir = html_path.parent

    def replace(match):
        url = match.group("url")
        resolved = _local_static_asset_path(url, html_dir, static_root)
        if resolved is None:
            return match.group(0)
        try:
            raw = resolved.read_bytes()
        except OSError:
            return match.group(0)
        hashed = _url_with_content_hash(url, content_hash_for_bytes(raw))
        return "%s%s%s%s%s" % (
            match.group("attr"),
            match.group("eq"),
            match.group("quote"),
            hashed,
            match.group("quote"),
        )

    return _ASSET_REF_RE.sub(replace, text).encode("utf-8")





_MEDIA_CHUNK = 64 * 1024


def _file_etag(stat):
    mtime = int(getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9)))
    return '"%s-%s"' % (stat.st_size, mtime)


def _parse_bytes_range(header, size):
    """Parse a single byte range. Multi-range is ignored so the caller can send 200."""
    value = str(header or "").strip()
    if not value:
        return "none", None
    lowered = value.lower()
    if not lowered.startswith("bytes="):
        return "invalid", None
    spec = value.split("=", 1)[1].strip()
    if "," in spec:
        return "multi", None
    if "-" not in spec:
        return "invalid", None
    start_text, end_text = spec.split("-", 1)
    start_text = start_text.strip()
    end_text = end_text.strip()
    if not start_text and not end_text:
        return "invalid", None
    try:
        if not start_text:
            suffix = int(end_text)
            if suffix <= 0 or size <= 0:
                return "unsatisfiable", None
            length = min(suffix, size)
            return "range", (size - length, size - 1)
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    except ValueError:
        return "invalid", None
    if start < 0 or (end_text and end < start):
        return "unsatisfiable", None
    if size <= 0 or start >= size:
        return "unsatisfiable", None
    if not end_text:
        end = size - 1
    end = min(end, size - 1)
    return "range", (start, end)


def _if_range_allows(header, etag, mtime):
    value = str(header or "").strip()
    if not value:
        return True
    if value[:2].lower() == "w/":
        return False
    if value.startswith('"'):
        return value == etag
    try:
        stamp = email.utils.parsedate_to_datetime(value)
        if stamp is None:
            return False
        return int(stamp.timestamp()) >= int(mtime)
    except (TypeError, ValueError, OverflowError, OSError):
        return False


def _feed_package_cors(handler):
    """精修握手：仅白名单 Pro origin 可带凭据跨域读包（本机同 host，cookie 可达）。"""
    origin = handler.headers.get("Origin") or ""
    allowed = os.environ.get("AIVIDEO_PRO_ORIGIN", "http://127.0.0.1:3000")
    if origin and origin == allowed:
        return {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true", "Vary": "Origin"}
    return None


def _send_media_file(handler, path, mime, disposition=None, head_only=False, extra_headers=None):
    """Stream a local media file. Never reads the whole body into memory."""
    try:
        stat = path.stat()
    except OSError:
        handler._send(404, {"error": "没有这个文件"})
        return
    size = stat.st_size
    etag = _file_etag(stat)
    last_modified = email.utils.formatdate(stat.st_mtime, usegmt=True)
    kind, span = _parse_bytes_range(handler.headers.get("Range"), size)
    use_range = False
    start = 0
    length = size
    status = 200
    if kind == "unsatisfiable":
        handler.send_response(416)
        handler.send_header("Content-Range", "bytes */%s" % size)
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("ETag", etag)
        handler.send_header("Last-Modified", last_modified)
        handler.send_header("Content-Type", mime)
        handler.send_header("Content-Length", "0")
        for key, value in (extra_headers or {}).items():
            handler.send_header(key, value)
        handler.end_headers()
        return
    if kind == "range" and _if_range_allows(handler.headers.get("If-Range"), etag, stat.st_mtime):
        start, end = span
        length = end - start + 1
        use_range = True
        status = 206
    handler.send_response(status)
    handler.send_header("Content-Type", mime)
    handler.send_header("Content-Length", str(length))
    handler.send_header("Accept-Ranges", "bytes")
    handler.send_header("ETag", etag)
    handler.send_header("Last-Modified", last_modified)
    if use_range:
        handler.send_header("Content-Range", "bytes %s-%s/%s" % (start, start + length - 1, size))
    if disposition:
        handler.send_header("Content-Disposition", disposition)
    for key, value in (extra_headers or {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    if head_only or length <= 0:
        return
    try:
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(_MEDIA_CHUNK, remaining))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        handler.close_connection = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, body, content_type="application/json; charset=utf-8", disposition=None, extra_headers=None, header_pairs=None):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        gzipped = False
        # RPC JSON can gzip; attachments and media stay on the uncompressed path.
        json_body = (not disposition) and _media_type(content_type) == "application/json"
        if json_body:
            data, gzipped, _digest = negotiate_gzip(
                data, content_type, self.headers.get("Accept-Encoding")
            )
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if json_body:
            self.send_header("Vary", "Accept-Encoding")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        for header in extra_headers or []:
            self.send_header("Set-Cookie", header)
        for key, value in (header_pairs or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(data)

    def _send_static(self, file_path, content_type):
        from end import server
        try:
            raw = file_path.read_bytes()
        except OSError:
            self._send(404, {"error": "没有这个页面"})
            return
        mime = content_type or "application/octet-stream"
        if _media_type(mime) in ("text/html", "application/xhtml+xml"):
            raw = rewrite_html_asset_urls(raw, file_path, server.STATIC)
        query = urlparse(self.path).query
        cache_control = cache_control_for_static(file_path, mime, query, raw)
        compressible = _is_compressible(mime)
        body, gzipped, digest = negotiate_gzip(
            raw, mime, self.headers.get("Accept-Encoding")
        )
        etag = _etag_for(digest, gzipped)
        if _if_none_match(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Type", mime)
            if compressible:
                self.send_header("Vary", "Accept-Encoding")
            if gzipped:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_control)
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if gzipped:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        if not getattr(self, "_head_only", False):
            self.wfile.write(body)

    def _read_limited(self, limit):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            self.close_connection = True
            return None
        if length <= 0:
            return b""
        return self.rfile.read(length)

    @staticmethod
    def _host_name(value):
        value = str(value or "").strip()
        if value.startswith("["):
            return value[1:value.find("]")] if "]" in value else ""
        return value.rsplit(":", 1)[0] if ":" in value else value

    def _host_allowed(self, hostname):
        """Loopback and IP-literal hosts are always fine; named hosts need an
        explicit AIVIDEO_ALLOWED_HOSTS entry. Blocks DNS-rebinding reads."""
        host = str(hostname or "").strip().lower().rstrip(".")
        if not host:
            return False
        if host in ("localhost", "127.0.0.1", "::1"):
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            pass
        allowed = os.environ.get("AIVIDEO_ALLOWED_HOSTS", "")
        return host in {item.strip().lower() for item in allowed.split(",") if item.strip()}

    def _request_origin_allowed(self):
        host_header = str(self.headers.get("Host") or "").strip()
        # HTTP/1.0-style clients without Host cannot drive DNS rebinding.
        if host_header and not self._host_allowed(self._host_name(host_header)):
            return False
        origin = str(self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        hostname = urlparse(origin).hostname
        return bool(hostname) and self._host_allowed(hostname)

    def _media_allowed(self, project_id, path):
        """Session + ownership guard for /media/. Runs before any 200/304."""
        from end import server
        if not server._auth_active():
            return True
        if server._current_session("admin") is not None:
            return True
        user = server._current_session("user")
        if user is None:
            if server.auth_mode() == "require":
                self._send(401, {"error": "需要登录"})
                return False
            return True
        if "/debug/" in path:
            self._send(403, {"error": "仅运营可用"})
            return False
        if server._owner_mismatch(project_id, user):
            self._send(404, {"error": "没有这个项目"})
            return False
        return True

    def _logout(self):
        """Pro 共享账户登出（docs/pro-shared-auth.md §3）：清用户会话后回跳 next（仅回环）。"""
        from end import auth, server
        ctx = server._build_request_ctx(self)
        auth.logout((ctx.get("cookies") or {}).get(server.USER_COOKIE, ""), "user")
        location = _safe_next(parse_qs(urlparse(self.path).query).get("next", [""])[0])
        self._send(302, b"", "text/plain; charset=utf-8",
                   extra_headers=[server._cookie_header(server.USER_COOKIE, "", 0, ctx.get("secure"))],
                   header_pairs={"Location": location})

    def _introspect_allowed(self):
        """服务端到服务端的信任边界（docs/pro-shared-auth.md §0）：回环或本机容器私网来源 + 共享密钥。

        密钥未配置时一律拒绝：不开无鉴权路由。
        """
        from end import pg_store
        pg_store.load_env()
        secret = os.environ.get("AIVIDEO_INTROSPECT_TOKEN") or ""
        ip = self.client_address[0] if self.client_address else ""
        try:
            address = ipaddress.ip_address(ip)
            local_source = address.is_loopback or address.is_private
        except ValueError:
            local_source = False
        return bool(secret) and local_source and self.headers.get("X-Introspect-Token") == secret

    def _pro_owner_allowed(self, project_id, user_id):
        """归属判定（docs/pro-result-return.md §1）：沿用现有机制 pg_store.project_owner。

        账户后端（PG）启用时项目必须能对上 owner：无归属记录的老行拒绝（对齐 D3）。
        未启用账户后端时是单机形态，放行。
        """
        from end import pg_store
        if not pg_store.enabled():
            return True
        owner = pg_store.project_owner(project_id)
        if owner is None:
            print("[pro-result] 项目无归属记录，拒绝 user=%s project=%s" % (user_id, project_id))
            return False
        return str(owner) == str(user_id if user_id is not None else "")

    def _pro_packing_trace(self, folder):
        """``/pro/result`` 的留痕（P2/A5）：把 ``run_state.packing.source`` 如实回传。

        来源只有一个 = ``run_state.packing``（``end/render_loop.record_packing`` 落的那格）。
        老项目没这一格 / 值不在 ``model|dp_fallback`` 两档里 → **不造值**：``source`` 给空串、
        ``recorded`` 给 False，由消费侧显示成「未记录」。同一纪律见前端 ``ROUTE_UNRECORDED_TEXT``：
        宁可说不知道，也不拿默认路线冒充——这里冒充一次，兜底出片的项目就跟正常出片混在一起了。
        """
        packing = {}
        try:
            from end import server

            raw = server.load_run_state(folder).get("packing")
            packing = raw if isinstance(raw, dict) else {}
        except Exception:                                       # noqa: BLE001 - 留痕读不到不等于回传失败
            packing = {}
        source = str(packing.get("source") or "").strip()
        if source not in ("model", "dp_fallback"):
            return {"recorded": False, "source": ""}
        trace = {"recorded": True, "source": source}
        for key in ("repairs_used", "reason", "pack_id", "units"):
            if packing.get(key) not in (None, ""):
                trace[key] = packing[key]
        return trace

    def _pro_store_clip(self, project_id, folder, payload, data):
        """单元 index -> 同序号分镜 id -> clips/<step_id>.mp4（命名权威在 End）。

        分镜 id 取自 render 的同一条路径（workflow_from_spec.assemble_steps /
        render_loop.output_paths），临时文件 + rename 原子替换，run_state 里
        已存在的这一步置为 done。返回项目内相对路径。
        """
        from end import server
        from end.stages.feed_format import _feed_units
        from end.workflow_from_spec import assemble_steps

        try:
            unit_index = int(payload.get("unit_index"))
        except (TypeError, ValueError):
            raise ValueError("unit_index 必须是封装单元序号")
        feed_path = folder / "_内部_" / "feed.md"
        if not feed_path.is_file():
            raise ValueError("投喂稿还没完成（缺少 feed.md）")
        # 单元计数与导出侧同源（feed_package 用 _feed_units 生成 unit.index），
        # Pro 只会发送包内存在的序号；命名则走 render 自己的 assemble_steps。
        units = _feed_units(feed_path.read_text(encoding="utf-8"))
        if not 1 <= unit_index <= len(units):
            raise ValueError("封装单元序号越界（共 %s 个）" % len(units))
        # P2/A4：越窗时长在这里**不再被静默压**（report 接住了失败）。回传这一步已经落盘，
        # 没有环能返修，所以只记一条日志 + 回传体带出，不改 200 的判定，也不抛。
        duration_failures = []
        _assets, shots, _sources = assemble_steps(
            server.load_spec(project_id) or {}, locks=server.read_locks(folder),
            report=duration_failures,
        )
        for failure in duration_failures:
            print("[pro-result] 越窗时长未钳位（交回调用侧处置）project=%s unit=%s %s"
                  % (project_id, unit_index, failure.line()))
        step_id = str(shots[unit_index - 1].get("id") or "") if unit_index <= len(shots) else ""
        if not step_id:
            raise ValueError("这一单元没有对应的分镜命名")
        path, relative = server.output_paths(folder, step_id, "video")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        try:
            temporary.write_bytes(data)
            temporary.replace(path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        packing_trace = self._pro_packing_trace(folder)
        with server.project_lock(project_id):
            state = server.load_run_state(folder)
            steps = state.setdefault("steps", {})
            from end.render_loop import blank_step
            step = steps.get(step_id) or blank_step("video")
            step["kind"] = "video"
            step["status"] = "done"
            step["output_file"] = relative
            step["error"] = ""
            # P2/A5 留痕第④处：这一格 clip 出自哪条划分来源，钉在 step 上（run_state.packing 会被
            # 下一个单元的裁定覆盖，回传是按单元发生的既成事实）。没记就是没记——写空串，
            # 不拿 "model" 冒充（同一纪律见前端 ROUTE_UNRECORDED_TEXT「宁可说未记录」）。
            step["packing_source"] = packing_trace.get("source", "")
            steps[step_id] = step
            server.save_run_state(folder, state)
        return relative

    def _pro_store_image(self, project_id, folder, payload, data):
        """资产图走现成图片存储通道落 outputs/images/<asset_id>.<ext>（幂等覆盖）。"""
        from end import server
        asset_id = str(payload.get("asset_id") or "")
        if server._spec_asset(server.load_spec(project_id) or {}, asset_id) is None:
            raise ValueError("没有这个资产")
        server.save_asset_image(project_id, asset_id, data, "asset")
        path, relative = server.output_paths(folder, asset_id, "image")
        if not path.is_file():
            raise OSError("图片没有落进 outputs/images")
        return relative

    def _pro_result(self):
        """Pro 结果自动回传（docs/pro-result-return.md §1）：回环 + token，落盘与状态由 End 算。"""
        from end import server
        if not self._introspect_allowed():
            self._send(403, {"error": "来源不被允许"})
            return
        raw = self._read_limited(server.MAX_RPC_BYTES)
        if raw is None:
            self._send(413, {"error": "内容太大"})
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send(400, {"error": "需要 JSON body"})
            return
        if not isinstance(payload, dict):
            self._send(400, {"error": "需要 JSON 对象"})
            return
        project_id = str(payload.get("project_id") or "")
        kind = str(payload.get("kind") or "")
        if kind not in ("video", "image"):
            self._send(400, {"error": "kind 只能是 video 或 image"})
            return
        from end import db
        if not server.valid_id(project_id) or server.read_project(project_id) is None or db.is_deleted(project_id):
            self._send(400, {"error": "没有这个项目"})
            return
        if not self._pro_owner_allowed(project_id, payload.get("user_id")):
            self._send(403, {"error": "这个项目不属于该用户"})
            return
        mime = str(payload.get("mime") or "").split(";", 1)[0].strip().lower()
        if mime and not mime.startswith(kind + "/"):
            self._send(400, {"error": "mime 与 kind 不符"})
            return
        try:
            data = server.decode_image_b64(payload.get("media_base64"))
        except ValueError as error:
            self._send(400, {"error": str(error)})
            return
        folder = server.project_dir(project_id)
        try:
            relative = (
                self._pro_store_clip(project_id, folder, payload, data)
                if kind == "video"
                else self._pro_store_image(project_id, folder, payload, data)
            )
        except ValueError as error:
            self._send(400, {"error": str(error)})
            return
        except RuntimeError as error:
            # busy 替换拒绝（asset_io 自有文案）是 409 可重试；其余（ffmpeg 等）是落盘故障。
            if "已经提交" in str(error):
                self._send(409, {"error": str(error)})
                return
            traceback.print_exc()
            self._send(500, {"error": "落盘失败，详情见服务端日志"})
            return
        except Exception:
            traceback.print_exc()
            self._send(500, {"error": "落盘失败，详情见服务端日志"})
            return
        packing = self._pro_packing_trace(folder)
        body = {"ok": True, "path": relative}
        if packing.get("recorded"):
            body["packing"] = packing       # 没记过就不带这个字段：老项目回传体与迁移前逐字节一致
        print("[pro-result] user=%s project=%s kind=%s path=%s packing_source=%s"
              % (payload.get("user_id"), project_id, kind, relative, packing.get("source") or "未记录"))
        self._send(200, body)

    def _introspect(self):
        """Pro 共享账户内省（docs/pro-shared-auth.md §0）：仅回环来源 + 共享密钥。"""
        from end import server
        if not self._introspect_allowed():
            self._send(403, {"error": "来源不被允许"})
            return
        user = server._session_from_request(server._build_request_ctx(self), "user")
        if user is None:
            self._send(401, {"error": "会话无效或已过期"})
            return
        self._send(200, {"user_id": user["id"], "username": user["username"], "role": user.get("role", "user"), "expires_at": user.get("expires_at")})

    def do_GET(self):
        from end import server
        host_header = str(self.headers.get("Host") or "").strip()
        if host_header and not self._host_allowed(self._host_name(host_header)):
            self._send(403, {"error": "来源不被允许"})
            return
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/auth/introspect":
            self._introspect()
            return
        if path == "/auth/logout":
            self._logout()
            return
        if path.startswith("/media/projects/"):
            # Per-request thread: set the account context for the media guard.
            server._REQUEST_CTX.set(server._build_request_ctx(self))
            parts = path.split("/")
            project_id = parts[3] if len(parts) > 3 else ""
            if server.valid_id(project_id) and not self._media_allowed(project_id, path):
                return
        if path.startswith("/media/projects/") and path.endswith("/board"):
            project_id = path.split("/")[3]
            board = server.project_dir(project_id) / "board.html"
            if not server.valid_id(project_id) or not board.is_file():
                self._send(404, {"error": "还没有看板"})
                return
            self._send(200, board.read_bytes(), "text/html; charset=utf-8")
            return
        if path.startswith("/media/projects/") and path.endswith("/video"):
            project_id = path.split("/")[3]
            if not server.valid_id(project_id):
                self._send(404, {"error": "还没有成片"})
                return
            project = server.read_project(project_id)
            name = str((project or {}).get("video_file") or "")
            video = server.project_dir(project_id) / "outputs" / name
            if (
                project is None
                or not name
                or name != Path(name).name
                or not video.is_file()
            ):
                self._send(404, {"error": "还没有成片"})
                return
            mime = mimetypes.guess_type(video.name)[0] or "video/mp4"
            disposition = None
            if "download" in parse_qs(parsed.query):
                disposition = 'attachment; filename="%s"' % video.name
            _send_media_file(self, video, mime, disposition, head_only=getattr(self, "_head_only", False))
            return
        if path.startswith("/media/projects/") and path.endswith("/workflow"):
            project_id = path.split("/")[3]
            if not server.valid_id(project_id):
                self._send(404, {"error": "还没有工作流"})
                return
            workflow = server.project_dir(project_id) / "workflow.json"
            if not workflow.is_file():
                self._send(404, {"error": "还没有工作流"})
                return
            filename = "workflow-%s.json" % project_id
            self._send(
                200,
                workflow.read_bytes(),
                "application/json; charset=utf-8",
                'attachment; filename="%s"' % filename,
            )
            return
        if path.startswith("/media/projects/") and path.endswith("/spec"):
            project_id = path.split("/")[3]
            if not server.valid_id(project_id):
                self._send(404, {"error": "还没有 spec"})
                return
            spec_path = server.project_dir(project_id) / "spec.json"
            if not spec_path.is_file():
                self._send(404, {"error": "还没有 spec"})
                return
            self._send(
                200,
                spec_path.read_bytes(),
                "application/json; charset=utf-8",
                'attachment; filename="spec-%s.json"' % project_id,
            )
            return
        if path.startswith("/media/projects/") and path.endswith("/feed-package"):
            project_id = path.split("/")[3]
            package = server.project_dir(project_id) / "feed-package.zip"
            cors = _feed_package_cors(self)
            if not server.valid_id(project_id) or not package.is_file():
                self._send(404, {"error": "还没有投喂稿包"}, header_pairs=cors)
                return
            disposition = 'attachment; filename="feed-package-%s.zip"' % project_id
            _send_media_file(self, package, "application/zip", disposition, head_only=getattr(self, "_head_only", False), extra_headers=cors)
            return
        parts = [part for part in path.split("/") if part]
        if (
            len(parts) == 5
            and parts[0] == "media"
            and parts[1] == "projects"
            and parts[3] == "clips"
        ):
            project_id = parts[2]
            name = parts[4]
            suffix = Path(name).suffix.lower()
            clip = server.project_dir(project_id) / "outputs" / "clips" / name
            if (
                not server.valid_id(project_id)
                or name != Path(name).name
                or suffix not in server.VIDEO_SUFFIXES
                or not clip.is_file()
            ):
                self._send(404, {"error": "没有这段视频"})
                return
            mime = mimetypes.guess_type(clip.name)[0] or "video/mp4"
            disposition = None
            if "download" in parse_qs(parsed.query):
                disposition = 'attachment; filename="%s"' % clip.name
            _send_media_file(self, clip, mime, disposition, head_only=getattr(self, "_head_only", False))
            return
        if (
            len(parts) == 5
            and parts[0] == "media"
            and parts[1] == "projects"
            and parts[3] == "images"
        ):
            project_id = parts[2]
            raw_name = parts[4]
            name = unquote(raw_name)
            suffix = Path(name).suffix.lower()
            image = server.project_dir(project_id) / "outputs" / "images" / name
            if (
                not server.valid_id(project_id)
                or name != Path(name).name
                or suffix not in server.IMAGE_SUFFIXES
                or not image.is_file()
            ):
                self._send(404, {"error": "没有这张图"})
                return
            mime = mimetypes.guess_type(image.name)[0] or "application/octet-stream"
            _send_media_file(self, image, mime, head_only=getattr(self, "_head_only", False))
            return
        if (
            len(parts) == 5
            and parts[0] == "media"
            and parts[1] == "projects"
            and parts[3] == "debug"
        ):
            project_id = parts[2]
            key = parts[4]
            if not server.valid_id(project_id) or key not in server.DEBUG_FILES:
                self._send(404, {"error": "没有这个调试文件"})
                return
            file_path = server.project_dir(project_id) / "debug" / server.DEBUG_FILES[key]
            if not file_path.is_file():
                self._send(404, {"error": "没有这个调试文件"})
                return
            self._send(
                200,
                file_path.read_bytes(),
                "text/plain; charset=utf-8",
                'attachment; filename="%s"' % server.DEBUG_FILES[key],
            )
            return
        relative = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (server.STATIC / relative).resolve()
        try:
            file_path.relative_to(server.STATIC.resolve())
        except ValueError:
            self._send(404, {"error": "没有这个页面"})
            return
        if not file_path.is_file():
            self._send(404, {"error": "没有这个页面"})
            return
        mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        self._send_static(file_path, mime)

    def do_HEAD(self):
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/pro/result":
            self._pro_result()
            return
        if path != "/rpc":
            self._send(404, {"error": "没有这个接口"})
            return
        self._post_rpc()

    def _post_rpc(self):
        from end import server
        request_id = None
        # Interim hardening before the account system: require a JSON
        # Content-Type (blocks no-cors text/plain CSRF) and reject foreign
        # Origin / non-allowlisted Host (blocks DNS rebinding).
        ctype = str(self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send(200, server._rpc_body(None, error=server.RpcError(415, "需要 application/json")))
            return
        if not self._request_origin_allowed():
            self._send(200, server._rpc_body(None, error=server.RpcError(403, "来源不被允许")))
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(200, server._rpc_body(None, error=server.RpcError(-32700, "Parse error")))
            return
        if length > server.MAX_RPC_BYTES:
            self._send(200, server._rpc_body(None, error=server.RpcError(413, "内容太大")))
            return
        raw = self._read_limited(server.MAX_RPC_BYTES)
        if raw is None:
            self._send(200, server._rpc_body(None, error=server.RpcError(413, "内容太大")))
            return
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send(200, server._rpc_body(None, error=server.RpcError(-32700, "Parse error")))
            return
        if (
            not isinstance(payload, dict)
            or payload.get("jsonrpc") != "2.0"
            or not isinstance(payload.get("method"), str)
            or "id" not in payload
        ):
            if isinstance(payload, dict) and "id" in payload:
                request_id = payload.get("id")
            self._send(200, server._rpc_body(request_id, error=server.RpcError(-32600, "Invalid Request")))
            return
        request_id = payload.get("id")
        if isinstance(request_id, bool) or not isinstance(request_id, (str, int, float, type(None))):
            self._send(200, server._rpc_body(None, error=server.RpcError(-32600, "Invalid Request")))
            return
        params = payload.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            self._send(200, server._rpc_body(request_id, error=server.RpcError(-32602, "Invalid params")))
            return
        ctx = server._build_request_ctx(self)
        ctx_token = server._REQUEST_CTX.set(ctx)
        try:
            try:
                result = server.rpc_call(payload["method"], params)
            except server.RpcError as error:
                self._send(200, server._rpc_body(request_id, error=error), extra_headers=ctx["set_cookies"])
                return
            except Exception:
                traceback.print_exc()
                self._send(200, server._rpc_body(request_id, error=server.RpcError(-32603, "Internal error")), extra_headers=ctx["set_cookies"])
                return
            self._send(200, server._rpc_body(request_id, result=result), extra_headers=ctx["set_cookies"])
        finally:
            server._REQUEST_CTX.reset(ctx_token)
