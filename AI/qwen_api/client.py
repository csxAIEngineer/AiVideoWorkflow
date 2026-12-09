"""Shared Qwen HTTP client. Test uses QWEN_API_KEY. Token Plan uses TOKE_PLAN_QWEN_API_KEY.

The 百炼 (bailian) channel reuses this client on a different host and bearer:
resolve_bailian_host reads DASHSCOPE_BASE_URL, or builds the required
workspace domain from HAPPYWAN_WORKSPACE_ID + HAPPYWAN_REGION. It never
falls back to the public dashscope host, which does not serve video jobs.
"""

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF_SECONDS = (0.5, 1.5)


def is_transient_download_error(error):
    """Network-level failures of an idempotent GET. HTTP status errors are not retried."""
    if isinstance(error, urllib.error.HTTPError):
        return False
    return isinstance(error, (urllib.error.URLError, TimeoutError, ConnectionError, OSError))


def retry_download(fetch, sleep=None):
    """Bounded retries with backoff for idempotent downloads only.

    Generation POSTs must never use this: they are not idempotent and a retry
    double-bills. Download retries stay inside this helper and do not consume
    the render step-level retry budget.
    """
    wait = sleep if sleep is not None else time.sleep
    for attempt in range(DOWNLOAD_ATTEMPTS):
        try:
            return fetch()
        except Exception as error:
            if not is_transient_download_error(error) or attempt == DOWNLOAD_ATTEMPTS - 1:
                raise
            wait(DOWNLOAD_BACKOFF_SECONDS[attempt])

QWEN_ENVS = {
    "test": "https://maas.qianwenaiapi.com",
    "prod": "https://token-plan.maas.qianwenaiapi.com",
}
DEFAULT_QWEN_ENV = "test"
DEFAULT_BASE_URL = QWEN_ENVS[DEFAULT_QWEN_ENV]
QWEN_KEY_VARS = {
    "test": "QWEN_API_KEY",
    "prod": "TOKE_PLAN_QWEN_API_KEY",
}
_HOST_SUFFIXES = ("/compatible-mode/v1", "/api/v1")
# 百炼（bailian）业务空间通道。官方只认 {WorkspaceId}.{region}.maas.aliyuncs.com
# 这一种域名：公共 dashscope.aliyuncs.com 不支持出镜模型，且模型 / Endpoint /
# API Key 必须同地域。所以这里宁可乐观报错，也不回落到公共域名。
BAILIAN_API_KEY_VAR = "DASHSCOPE_API_KEY"
BAILIAN_BASE_URL_VAR = "DASHSCOPE_BASE_URL"
BAILIAN_WORKSPACE_VAR = "HAPPYWAN_WORKSPACE_ID"
BAILIAN_REGION_VAR = "HAPPYWAN_REGION"
BAILIAN_DOMAIN_TEMPLATE = "https://%s.%s.maas.aliyuncs.com"
BAILIAN_CHAT_SUFFIX = "/compatible-mode/v1"
# 公共域名（含国际站）一律拒绝：它们看起来能用，实际会在提交时被拒。
BAILIAN_PUBLIC_HOSTS = ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com")
_ENV_ALIASES = {
    "test": "test",
    "testing": "test",
    "测试": "test",
    "prod": "prod",
    "production": "prod",
    "生产": "prod",
}


class QwenError(RuntimeError):
    def __init__(self, message, status=None, body=""):
        super().__init__(message)
        self.status = status
        self.body = body


def load_dotenv(path=None, override=False):
    """Read KEY=VALUE lines into the process environment. Existing values stay unless override."""
    env_path = Path(path) if path else _find_env()
    if env_path is None or not env_path.is_file():
        return None
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if not key:
            continue
        if not override and os.environ.get(key):
            continue
        os.environ[key] = value
    return env_path


def _find_env():
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / ".env"
        if candidate.is_file():
            return candidate
        if (parent / ".git").exists():
            break
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        return cwd_env
    return None


def repo_root():
    """Repository root. This file lives in AI/qwen_api/."""
    return Path(__file__).resolve().parents[2]


def normalize_qwen_env(value):
    """test or prod. Empty when the value is not one of those names."""
    return _ENV_ALIASES.get(str(value or "").strip().lower(), "")


def _project_root(env_path):
    """Directory that holds config/. A missing explicit path does not use the repo."""
    if env_path is None:
        return repo_root()
    candidate = Path(env_path)
    if candidate.is_file():
        return candidate.parent
    if candidate.is_dir():
        return candidate
    return None


def qwen_config_path(env_path=None):
    """config/qwen.json for this project. None when an explicit root does not exist."""
    root = _project_root(env_path)
    if root is None:
        return None
    return root / "config" / "qwen.json"


def saved_qwen_env(env_path=None):
    """env field from config/qwen.json. Empty when the file or field is absent."""
    path = qwen_config_path(env_path)
    if path is None or not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return normalize_qwen_env(data.get("env"))


def active_qwen_env(env_path=None):
    """The named environment, or custom when only QWEN_BASE_URL is set."""
    saved = saved_qwen_env(env_path)
    if saved:
        return saved
    if str(os.environ.get("QWEN_BASE_URL") or "").strip():
        return "custom"
    return DEFAULT_QWEN_ENV


def resolve_qwen_host(env_path=None):
    """Host for this process. config/qwen.json wins, then QWEN_BASE_URL."""
    saved = saved_qwen_env(env_path)
    if saved:
        return QWEN_ENVS[saved]
    explicit = str(os.environ.get("QWEN_BASE_URL") or "").strip()
    if explicit:
        return normalize_host(explicit)
    return DEFAULT_BASE_URL


def describe_qwen_target(env_path=None):
    labels = {"test": "测试", "prod": "生产", "custom": "自定义"}
    name = active_qwen_env(env_path)
    return "千问 %s %s/compatible-mode/v1" % (labels.get(name, name), resolve_qwen_host(env_path))


def bailian_workspace_host(workspace, region):
    """业务空间专属域名（不含后缀）。两个值任一为空就报错，不猜公共域名。"""
    space = str(workspace or "").strip().rstrip("/")
    zone = str(region or "").strip().rstrip("/")
    missing = []
    if not space:
        missing.append(BAILIAN_WORKSPACE_VAR)
    if not zone:
        missing.append(BAILIAN_REGION_VAR)
    if missing:
        raise QwenError(
            "百炼出镜缺业务空间信息：%s 未配置。配好这两个变量，或直接写 "
            "%s=https://<{workspaceId}>.<{region}>.maas.aliyuncs.com%s。"
            "公共 dashscope.aliyuncs.com 不出 happywan 的片，所以不会回落。"
            % (
                "、".join(missing),
                BAILIAN_BASE_URL_VAR,
                BAILIAN_CHAT_SUFFIX,
            )
        )
    for name, value in ((BAILIAN_WORKSPACE_VAR, space), (BAILIAN_REGION_VAR, zone)):
        if any(ch in value for ch in ("/", " ", "@", ":")):
            raise QwenError("%s 只能是业务空间 ID 或地域名本身，不要带协议和路径（实测 %r）" % (name, value))
    return BAILIAN_DOMAIN_TEMPLATE % (space.lower(), zone.lower())


def _is_public_bailian_host(host):
    lowered = str(host or "").strip().lower()
    authority = lowered.split("://")[-1].split("/")[0]
    return any(
        authority == public or authority.endswith("." + public)
        for public in BAILIAN_PUBLIC_HOSTS
    )


def resolve_bailian_host(env_path=None):
    """百炼主机（host only）。DASHSCOPE_BASE_URL 优先，其次业务空间 ID + 地域拼域名。

    与 resolve_qwen_host 同一套剥后缀规则（normalize_host 剥掉
    /compatible-mode/v1 与 /api/v1），调用方再拼 /api/v1/services/... 与
    /api/v1/tasks/{id}，两条路径共用一个 host。读不到配置就报错：
    公共域名不出片，回落到它只会把失败推迟到厂商侧。
    """
    del env_path
    explicit = str(os.environ.get(BAILIAN_BASE_URL_VAR) or "").strip()
    if explicit:
        if _is_public_bailian_host(explicit):
            raise QwenError(
                "%s 指向了公共域名（%s）。百炼出镜只认业务空间专属域名 "
                "https://<{workspaceId}>.<{region}>.maas.aliyuncs.com%s，"
                "且 API Key 必须与它同地域。"
                % (BAILIAN_BASE_URL_VAR, explicit, BAILIAN_CHAT_SUFFIX)
            )
        host = normalize_host(explicit)
        if host == DEFAULT_BASE_URL and DEFAULT_BASE_URL not in explicit:
            raise QwenError(
                "%s 只写了路径后缀，没有域名（实测 %r）。要写完整的业务空间地址。"
                % (BAILIAN_BASE_URL_VAR, explicit)
            )
        if _is_public_bailian_host(host):
            raise QwenError("%s 指向了公共域名（%s），换掉它。" % (BAILIAN_BASE_URL_VAR, host))
        return host
    return bailian_workspace_host(
        os.environ.get(BAILIAN_WORKSPACE_VAR),
        os.environ.get(BAILIAN_REGION_VAR),
    )


def describe_bailian_target(env_path=None):
    """人话版百炼落点，与 describe_qwen_target 同形。"""
    return "百炼 %s%s" % (resolve_bailian_host(env_path), BAILIAN_CHAT_SUFFIX)


def dashscope_api_key(env_path=None, api_key=None):
    """百炼出镜的密钥与它读的变量名。del env_path: 与 qwen_api_key 一样只读进程环境。"""
    del env_path
    if api_key is not None:
        return str(api_key).strip(), BAILIAN_API_KEY_VAR
    return str(os.environ.get(BAILIAN_API_KEY_VAR) or "").strip(), BAILIAN_API_KEY_VAR


def qwen_key_var(env_path=None):
    """Env var for the active host. Token Plan is production."""
    name = active_qwen_env(env_path)
    return QWEN_KEY_VARS.get(name, "QWEN_API_KEY")


def qwen_api_key(env_path=None, api_key=None):
    """The key for this environment, plus the variable name used when it is missing."""
    var = qwen_key_var(env_path)
    if api_key is not None:
        return str(api_key).strip(), var
    return str(os.environ.get(var) or "").strip(), var


def normalize_host(value):
    """Host only. A compatible-mode or /api/v1 suffix is stripped so callers can append one path."""
    root = str(value or "").strip().rstrip("/")
    if not root:
        return DEFAULT_BASE_URL
    for suffix in _HOST_SUFFIXES:
        if root.endswith(suffix):
            root = root[: -len(suffix)].rstrip("/")
    return root or DEFAULT_BASE_URL


def extract_media_url(payload):
    """First http(s) URL in a task payload, including DashScope results and message content."""
    if isinstance(payload, str) and payload.startswith(("http://", "https://")):
        return payload
    if isinstance(payload, list):
        for item in payload:
            found = extract_media_url(item)
            if found:
                return found
        return ""
    if not isinstance(payload, dict):
        return ""
    for key in ("url", "video_url", "download_url"):
        value = payload.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value
    image = payload.get("image")
    if isinstance(image, str) and image.startswith(("http://", "https://")):
        return image
    for key in ("audio", "results", "data", "choices", "content", "message", "output"):
        if key in payload:
            found = extract_media_url(payload.get(key))
            if found:
                return found
    return ""


def error_text(payload):
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or "")
    if isinstance(error, str):
        return error
    output = payload.get("output") if isinstance(payload.get("output"), dict) else {}
    status = str(output.get("task_status") or payload.get("task_status") or "").upper()
    if status in ("FAILED", "CANCELED", "UNKNOWN"):
        return str(output.get("message") or payload.get("message") or output.get("code") or "")
    return ""


class QwenClient(object):
    """Bearer auth against one MaaS host. Async jobs are GET /api/v1/tasks/{task_id}."""

    def __init__(self, api_key=None, env_path=None, base_url=None, opener=None):
        load_dotenv(env_path)
        self.api_key, key_var = qwen_api_key(env_path, api_key)
        if not self.api_key:
            raise QwenError("未配置 %s" % key_var)
        if base_url is not None:
            self.base_url = normalize_host(base_url)
        else:
            self.base_url = resolve_qwen_host(env_path)
        self._opener = opener

    @property
    def compatible_base(self):
        return self.base_url + "/compatible-mode/v1"

    def get_task(self, task_id, timeout=60):
        if not str(task_id or "").strip():
            raise QwenError("缺少 task_id")
        return self.request("GET", "/api/v1/tasks/%s" % task_id, None, timeout=timeout)

    def request(self, method, path, body=None, timeout=60, headers=None):
        response = self._open(method, path, body, timeout, headers or {}, auth=True)
        try:
            raw = response.read().decode("utf-8")
        finally:
            self._close(response)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise QwenError("千问没有返回 JSON")
        if isinstance(data, dict) and data.get("code") and not data.get("output"):
            raise QwenError(str(data.get("message") or data.get("code")))
        return data if isinstance(data, dict) else {"data": data}

    def download(self, url, dest, timeout=120):
        if not url:
            raise QwenError("没有可下载的地址")
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".part")
        request = urllib.request.Request(str(url), method="GET")

        def fetch():
            response = self._open_request(request, timeout)
            try:
                return response.read()
            finally:
                self._close(response)

        try:
            payload = retry_download(fetch)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise QwenError("下载失败 %s：%s" % (error.code, detail[:500]), error.code, detail)
        except urllib.error.URLError as error:
            raise QwenError("下载网络错误：%s" % error.reason)
        except TimeoutError as error:
            raise QwenError("下载网络错误：%s" % error)
        temporary.write_bytes(payload)
        temporary.replace(target)
        return target

    def _open(self, method, path, body, timeout, headers, auth):
        url = path if str(path).startswith("http") else self.base_url + "/" + str(path).lstrip("/")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request_headers = {}
        if auth:
            request_headers["Authorization"] = "Bearer " + self.api_key
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        try:
            return self._open_request(request, timeout)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise QwenError("千问返回 %s：%s" % (error.code, detail[:800]), error.code, detail)
        except urllib.error.URLError as error:
            raise QwenError("千问网络错误：%s" % error.reason)
        except TimeoutError as error:
            raise QwenError("千问网络错误：%s" % error)

    def _open_request(self, request, timeout):
        opener = self._opener or urllib.request.urlopen
        return opener(request, timeout=timeout)

    @staticmethod
    def _close(response):
        close = getattr(response, "close", None)
        if close:
            close()
