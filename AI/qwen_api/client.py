"""Shared Qwen HTTP client. Test uses QWEN_API_KEY. Token Plan uses TOKE_PLAN_QWEN_API_KEY.

The 百炼 (bailian) channel reuses this client on a different host and bearer:
resolve_bailian_host reads DASHSCOPE_BASE_URL, or builds the required
workspace domain from HAPPYWAN_WORKSPACE_ID + HAPPYWAN_REGION. It never
falls back to the public dashscope host, which does not serve video jobs.
"""

import hashlib
import json
import os
import re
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
BAILIAN_HOST_SUFFIX = ".maas.aliyuncs.com"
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


# ---------------------------------------------------------------------------
# 账号级错误分类（P3）。
#
# 为什么要分类：欠费（Arrearage）这类失败重试 100% 无用，可它以前和 429 / 超时
# 走同一条路 —— 实测 logs/ai.log:53372 那条 400 Arrearage 一路被当成普通失败
# 烧进返修循环，而且文案不说是哪把 key，用户不知道该充哪边。
#
# 这里的码族只收两处出现过的名字，不猜：
#   1) 实测：logs/ai.log 里网关返回的 "code":"Arrearage"；
#   2) 厂商文档《错误信息》 https://platform.qianwenai.com/docs/api-reference/preparation/error-messages
#      （InvalidApiKey/invalid_api_key、AccessDenied/access_denied、Arrearage、
#       AccountOverdue、PrepaidBillOverdue / PostpaidBillOverdue、isv.OUT_OF_SERVICE、
#       ModelNotFound / NotFound、InvalidParameter、Throttling.*、limit_requests、
#       insufficient_quota、RATE_LIMITED）。
# 认不出来的码与状态一律返回空分类，调用方必须继续走分类上线前的老文案（见 _open）。
# ---------------------------------------------------------------------------
CATEGORY_BILLING = "billing"
CATEGORY_AUTH = "auth"
CATEGORY_THROTTLE = "throttle"
CATEGORY_MODEL_PARAM = "model_param"
# 账号级：重试与返修都修不好，必须停下来找人 —— report["fatal"] 就填这个。
FATAL_CATEGORIES = (CATEGORY_BILLING, CATEGORY_AUTH)
# 重试没有意义（含 model_param：它不可重试，但不是账号问题，所以不是 fatal）。
NON_RETRYABLE_CATEGORIES = FATAL_CATEGORIES + (CATEGORY_MODEL_PARAM,)
# 归一化（小写、去掉 . _ - 与空格）之后按子串认码族，所以 Throttling.RateQuota、
# isv.OUT_OF_SERVICE、PostpaidBillOverdue 这些同族写法都落进同一类。
# 顺序即优先级：先账务、再鉴权、再限流、最后模型/参数。
_ERROR_CODE_FAMILIES = (
    (CATEGORY_BILLING, ("arrearage", "accountoverdue", "billoverdue", "outofservice")),
    (CATEGORY_AUTH, ("invalidapikey", "accessdenied", "invalidauthentication", "unauthorized")),
    # requestlimitexceeded 不在上面那份文档里，是上游点过名的同族写法；放进来只会
    # 让「可重试」判得更宽，与分类上线前的行为一致，不会误杀。
    (
        CATEGORY_THROTTLE,
        (
            "throttling",
            "limitrequests",
            "insufficientquota",
            "toomanyrequests",
            "ratelimited",
            "requestlimitexceeded",
        ),
    ),
    (CATEGORY_MODEL_PARAM, ("modelnotfound", "invalidparameter", "invalidrequesterror")),
)
# 没有厂商码时唯一能信的信息：HTTP 状态。402 按余额/欠费算，沿用
# AI/minimax_api/image.py:_http_message 里 402 = 余额不足 的既有约定。
_STATUS_CATEGORIES = {
    401: CATEGORY_AUTH,
    402: CATEGORY_BILLING,
    403: CATEGORY_AUTH,
    404: CATEGORY_MODEL_PARAM,
    429: CATEGORY_THROTTLE,
}
# 分类命中后怎么说。throttle 不在表里：它可重试，文案保持「千问返回 429：…」原样。
# model_param 的第一句按码分（没有这个模型 / 参数不对），见 QwenClient._error_lead。
_ERROR_LEADS = {
    CATEGORY_BILLING: "千问账号欠费",
    CATEGORY_AUTH: "千问拒绝了这把密钥",
}
_ERROR_ACTIONS = {
    CATEGORY_BILLING: "充值后再重试（余额到账有延迟）。这不是代码问题，重试与返修都修不好它。",
    CATEGORY_AUTH: "先核对这把 key 是否有效、是否与该域名同账号同地域；改配置前重试无用。",
    CATEGORY_MODEL_PARAM: "这是 model 名或参数与厂商不符，与账号余额无关：改模型名或参数才修得出来，照原样重发没有意义。",
}
# 每条通道供什么用。写的是这个仓库现在真实的接线（c02e6a8 起 happywan 出镜也走 qwen 网关）。
_CHANNEL_SCOPES = {
    "QWEN_API_KEY": "这条通道供文本、读图、生图与出镜（wan3.0 与 happywan 都走它）",
    "TOKE_PLAN_QWEN_API_KEY": "这条通道供文本、读图、生图与出镜（Token Plan 生产）",
    "DASHSCOPE_API_KEY": "这条通道是出镜的百炼业务空间备用线路",
}
_CODE_SEPARATORS = re.compile(r"[^0-9a-z]+")
_ERROR_DETAIL_LIMIT = 800


def normalize_error_code(value):
    """厂商错误码归一化：Throttling.RateQuota → throttlingratequota。空值返回空串。"""
    return _CODE_SEPARATORS.sub("", str(value or "").strip().lower())


def key_fingerprint(value):
    """密钥指纹（sha256 前 8 位），只用来对齐是哪一把 key。绝不返回密钥本身。"""
    text = str(value or "").strip()
    if not text:
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _host_authority(value):
    """域名（无协议、无路径）。_is_public_bailian_host 与报错文案共用一份解析。"""
    return str(value or "").strip().lower().split("://")[-1].split("/")[0]


def is_bailian_host(value):
    """这个域名是不是百炼（业务空间专属域名或公共域名）—— 它用 DASHSCOPE_API_KEY。"""
    authority = _host_authority(value)
    if not authority:
        return False
    if authority.endswith(BAILIAN_HOST_SUFFIX) or authority.endswith(".aliyuncs.com"):
        return True
    return any(
        authority == public or authority.endswith("." + public)
        for public in BAILIAN_PUBLIC_HOSTS
    )


def _body_fields(body):
    """响应体里的 (厂商码, request_id)。解析不出来就是两个空串，不猜。"""
    if isinstance(body, dict):
        data = body
    else:
        text = str(body or "").strip()
        if not text:
            return "", ""
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return "", ""
        if not isinstance(data, dict):
            return "", ""
    error = data.get("error")
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        error = {}
    code = ""
    for value in (data.get("code"), error.get("code"), error.get("type")):
        if isinstance(value, str) and value.strip():
            code = value
            break
    request_id = str(data.get("request_id") or data.get("requestId") or "").strip()
    return code, request_id


def vendor_error_code(body):
    """响应体里的厂商错误码（顶层 code，其次 error.code / error.type）。取不到返回空串。"""
    return _body_fields(body)[0]


def classify_qwen_error(status=None, body="", code=""):
    """把一次厂商失败归到 billing / auth / throttle / model_param。

    先看厂商码（最可靠），没有码才退到 HTTP 状态。认不出来返回空串：上层拿到空串
    时必须保持分类上线前的行为，这里不给任何兜底默认值。
    """
    raw, _ = _body_fields(body)
    normalized = normalize_error_code(code) or normalize_error_code(raw)
    if normalized:
        for category, needles in _ERROR_CODE_FAMILIES:
            for needle in needles:
                if needle in normalized:
                    return category
    try:
        number = int(status)
    except (TypeError, ValueError):
        return ""
    return _STATUS_CATEGORIES.get(number, "")


def account_fatal_reason(error):
    """给上层填 report["fatal"] 用：账号级错误返回这行文案，其余返回空串。

    只认 QwenError.category（或调用方显式塞进来的同名属性），所以别的异常一律
    返回空串 —— 这里不做任何猜测，未分类的失败继续走老路。
    """
    if getattr(error, "category", "") in FATAL_CATEGORIES:
        return str(error or "")
    return ""


class QwenError(RuntimeError):
    """厂商调用失败。

    category 是账号级分类（认不出为空串），fatal / retryable 是给上层读的可重试性
    判据：fatal 为真就不要进返修循环，直接 fail 并找人。没分类出来的错误 retryable
    为真，保持分类上线前的行为（老代码从来没有因为文案而停过重试）。
    """

    def __init__(self, message, status=None, body="", category=""):
        super().__init__(message)
        self.status = status
        self.body = body
        # 显式给的 category 优先；没给就按 status/body 现认一次。认不出仍是空串，
        # 不猜。这样 video.py / image.py 里那些只带 body 的老 raise 也自动带上分类，
        # 而它们的文案一个字都不动。
        self.category = str(category or "") or classify_qwen_error(status, body)

    @property
    def fatal(self):
        """账号级失败：重试无用，必须标出去。"""
        return self.category in FATAL_CATEGORIES

    @property
    def retryable(self):
        """重试有没有意义。未分类返回 True（= 分类上线前的老行为），不猜。"""
        return self.category not in NON_RETRYABLE_CATEGORIES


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
    authority = _host_authority(lowered)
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
        self.key_var = key_var
        if base_url is not None:
            self.base_url = normalize_host(base_url)
        else:
            self.base_url = resolve_qwen_host(env_path)
        self._opener = opener

    def error_target(self):
        """这把请求实际用的是哪个变量、哪个域名（脱敏）。

        百炼那条通道复同一个客户端，只是换了域名与 bearer（见模块 docstring），
        所以变量名按域名认，不按构造时读到的 qwen 变量认。
        """
        var = BAILIAN_API_KEY_VAR if is_bailian_host(self.base_url) else self.key_var
        return var, _host_authority(self.base_url) or self.base_url

    def account_error_text(self, category, status, detail):
        """分类命中后的文案：说清是哪把 key、哪个域名、这条通道干什么用。

        密钥只以 sha8= 指纹出现，永远不回显内容。厂商原文照旧截到 800 字
        （与分类上线前的 detail[:800] 一致）。认不出的分类（含 throttle）返回
        改动前那句「千问返回 %s：%s」。
        """
        code, request_id = _body_fields(detail)
        text = detail if isinstance(detail, str) else json.dumps(detail or {}, ensure_ascii=False)
        lead = self._error_lead(category, status, code)
        action = _ERROR_ACTIONS.get(category) or ""
        if not lead:
            return "千问返回 %s：%s" % (status, str(detail or "")[:_ERROR_DETAIL_LIMIT])
        var, host = self.error_target()
        fingerprint = key_fingerprint(self.api_key)
        if var and host:
            target = "%s → %s" % (var, host)
        else:
            target = var or host
        if fingerprint:
            target = "%s，sha8=%s" % (target, fingerprint)
        parts = ["%s（%s）。" % (lead, target)]
        scope = _CHANNEL_SCOPES.get(var) or ""
        if scope:
            parts.append("%s。" % scope)
        if action:
            parts.append(action)
        tail = "厂商返回"
        if status not in (None, ""):
            tail = "%s %s" % (tail, status)
        if code:
            tail = "%s %s" % (tail, code)
        if request_id:
            tail = "%s（request_id=%s）" % (tail, request_id)
        body = text[:_ERROR_DETAIL_LIMIT]
        if body:
            tail = "%s：%s" % (tail, body)
        parts.append(tail)
        return "".join(parts)

    @staticmethod
    def _error_lead(category, status, code):
        """这一类错误的第一句。模型名不对与参数不对分开说；账号问题只有前两类。"""
        if category == CATEGORY_MODEL_PARAM:
            normalized = normalize_error_code(code)
            try:
                number = int(status or 0)
            except (TypeError, ValueError):
                number = 0
            if "modelnotfound" in normalized or number == 404:
                return "千问没有这个模型"
            return "千问拒了这个请求的参数"
        return _ERROR_LEADS.get(category) or ""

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
            message = str(data.get("message") or data.get("code"))
            category = classify_qwen_error(None, data, str(data.get("code") or ""))
            if category and category != CATEGORY_THROTTLE:
                # HTTP 200 里夹带的账务/鉴权/参数错误同样是账号级失败，
                # 不能因为它没走 HTTPError 就退回「千问返回」那条普通失败。
                message = self.account_error_text(category, None, data)
            raise QwenError(message, category=category)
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
            category = classify_qwen_error(error.code, detail)
            # 认不出（含 throttle）时 account_error_text 原样返回旧那句「千问返回 %s：%s」，
            # 所以这条老路径逐字不变；只有账号级/参数级才改写文案并带上 category。
            message = self.account_error_text(category, error.code, detail)
            raise QwenError(message, error.code, detail, category=category)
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
