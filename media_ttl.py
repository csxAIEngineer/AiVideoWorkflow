"""素材签名地址的时效判据（**根级共享纯模块**）。

为什么住在仓库根：签名能力在 **end 进程**（`end/image_store` 的 `refresh_url`），
提交发生在 **AI 进程**（`AI/qwen_api/video.submit_video`），而 callable 过不去 JSON-RPC。
`end` 不许 import `AI`、`AI` 也不许 import `end`（`tests/import_contract.py` 钉着），
所以两边共用的只能是**纯函数**——这与 `locks.py` / `pack_resolver.py` / `extensibility.py`
的先例同形：根级、零项目依赖、谁都能读。

本模块**只记账、不报错**：返回 `(items, report)`，要不要因为 `report` 里的未修复项而失败，
由调用方决定（AI 侧抛 `QwenError`，end 侧进 `spec["packing_failures"]`）。
把异常类型放进根级模块会逼两边共享一个异常类，那是更深的耦合。
"""

import time
import urllib.parse

# 提交前要求素材地址**至少**还剩这么多秒。理由（原来写在 AI 侧，随判据一起搬过来）：
#   · 提交 POST 明确不重试（避免重复计费），所以"赌厂商来得及取"是不行的；
#   · 百炼/万相侧参考素材还要过一遍下载/转码；
#   · 重签是本地 HMAC（实测微秒级），代价可以忽略；一次"整步重来"的代价是已计费的那一发白扔。
#   1800 = 180 × 10：一个"提交 + 排队 + 开始拉取"的量级上限。
SUBMIT_MIN_REMAINING_S = 1800

# OSS v1 presign 给绝对 `Expires`；COS/S3 v4 给 `X-Amz-Date` + 相对 `X-Amz-Expires`。
_EXPIRY_KEYS = ("Expires", "expires", "x-oss-expires", "X-Amz-Secured-Expires")


def url_expiry(url):
    """地址里带的到期时刻（epoch 秒）；读不出来返回 ``None``。"""
    text = str(url or "").strip()
    if not text or "?" not in text:
        return None
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(text).query)
    except ValueError:
        return None
    for key in _EXPIRY_KEYS:
        raw = (query.get(key) or [""])[0]
        try:
            value = int(float(str(raw).strip()))
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    stamp = (query.get("X-Amz-Date") or query.get("x-amz-date") or [""])[0]
    span = (query.get("X-Amz-Expires") or query.get("x-amz-expires") or [""])[0]
    if stamp and span:
        try:
            started = time.strptime(str(stamp).strip(), "%Y%m%dT%H%M%SZ")
            seconds = int(float(str(span).strip()))
        except (TypeError, ValueError):
            return None
        return int(time.mktime(started) - time.timezone) + seconds
    return None


def url_remaining_s(url, now=None):
    """还能用多少秒。地址不带到期信息 → ``None``（静态地址 / 公共读桶，本来就没有 TTL）。"""
    expiry = url_expiry(url)
    if expiry is None:
        return None
    return float(expiry) - float(time.time() if now is None else now)


def role_of(item):
    """素材条目里的角色名。`type` 是提交体写法，`role` 是 end 侧写法，两个都要认。"""
    return str((item or {}).get("type") or (item or {}).get("role") or "").strip()


def freshen_urls(items, refresher=None, now=None, min_remaining_s=None):
    """把剩余有效期不够的地址就地换成新签的，返回 ``(items, report)``。**不抛异常。**

    - `refresher` 是 ``url -> 新 url`` 的通道，由调用方注入（生产上是 store 的 `refresh_url`）。
      没给就不重签，只在 report 里记一条 `blocking=False` —— 闸门是加固项，
      不能因为自己没接上就把现网提交变成必然失败。
    - 只接受**确实更耐久**的新地址：有些 store 对不认识/非本桶的地址原样返回，
      拿一个同样快过期的地址冒充"已修好"比不修更危险。
    - 不带到期信息的地址原样放行（静态地址本来没有 TTL）。
    """
    limit = float(SUBMIT_MIN_REMAINING_S if min_remaining_s is None else min_remaining_s)
    list_ = [item for item in (items or []) if isinstance(item, dict)]
    report = []
    for item in list_:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        remaining = url_remaining_s(url, now=now)
        if remaining is None or remaining >= limit:
            continue
        entry = {
            "role": role_of(item),
            "remaining_s": round(remaining, 1),
            "min_remaining_s": limit,
            "resigned": False,
            "expired": remaining <= 0,
        }
        report.append(entry)
        if refresher is None:
            entry["error"] = "没有装素材刷新通道（refresher=None），无法重签"
            entry["blocking"] = False
            continue
        try:
            fresh = str(refresher(url) or "").strip()
        except Exception as error:                                  # noqa: BLE001
            entry["error"] = "重签失败：%s" % (str(error)[:160],)
            continue
        after = url_remaining_s(fresh, now=now) if fresh else None
        if fresh and fresh != url and (after is None or after > remaining):
            item["url"] = fresh
            entry.update({"resigned": True, "new_remaining_s": None if after is None else round(after, 1)})
            continue
        entry["error"] = "重签后剩余有效期仍不足（%s 秒 < %s 秒）" % (
            "unknown" if after is None else round(after, 1), int(limit),
        )
    return list_, report


def broken_entries(report):
    """report 里"没修好且必须拦"的那几条。调用方据此决定抛什么异常/记什么账。"""
    return [entry for entry in (report or [])
            if not entry.get("resigned") and entry.get("blocking", True)]
