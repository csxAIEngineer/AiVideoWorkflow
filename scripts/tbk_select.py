# -*- coding: utf-8 -*-
"""淘宝联盟开放平台 Agent 通道：选品搜索 + 官方转链。

用法：
  python3 scripts/tbk_select.py search "夹缝收纳柜" --min-rate 12 --max-price 60
  python3 scripts/tbk_select.py convert <item_id>

凭证从项目 .env 读取：TBK_APP_KEY / TBK_APP_SECRET / TBK_ADZONE_ID。
接口：taobao.tbk.dg.material.optional（物料搜索）、taobao.tbk.privilege.get（转链）。
签名：TOP md5 协议（secret + 排序参数串 + secret）。
注意：尚未用真实 key 联调；首次运行如字段名有出入，按 error_response 与开放平台文档修正。
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from AI.qwen_api.client import load_dotenv

GATEWAY = "https://eco.taobao.com/router/rest"


def creds():
    load_dotenv(str(ROOT / ".env"))
    key = os.environ.get("TBK_APP_KEY", "").strip()
    secret = os.environ.get("TBK_APP_SECRET", "").strip()
    adzone = os.environ.get("TBK_ADZONE_ID", "").strip()
    if not (key and secret and adzone):
        print("未配置淘宝联盟凭证。请在项目 .env 填写：")
        print("  TBK_APP_KEY=...      # open.taobao.com 应用 app key")
        print("  TBK_APP_SECRET=...   # 应用 secret（不要发进对话）")
        print("  TBK_ADZONE_ID=...    # 联盟后台推广位 ID（纯数字）")
        print("注册路径：pub.alimama.com 媒体备案 → open.taobao.com 创建应用 →")
        print("申请 taobao.tbk.dg.material.optional 与 taobao.tbk.privilege.get 权限。")
        sys.exit(1)
    return key, secret, adzone


def call(method, biz, key, secret):
    params = {
        "method": method,
        "app_key": key,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "format": "json",
        "v": "2.0",
        "sign_method": "md5",
    }
    params.update({k: str(v) for k, v in biz.items() if v is not None})
    joined = "".join(k + params[k] for k in sorted(params))
    params["sign"] = hashlib.md5((secret + joined + secret).encode("utf-8")).hexdigest().upper()
    body = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(GATEWAY, data=body, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "error_response" in data:
        err = data["error_response"]
        raise RuntimeError("TOP 错误 %s：%s %s" % (
            err.get("code"), err.get("msg"), err.get("sub_msg", "")))
    return data


def search(args):
    key, secret, adzone = creds()
    biz = {
        "adzone_id": adzone,
        "q": args.keyword,
        "page_no": args.page,
        "page_size": args.size,
        "sort": args.sort,
    }
    data = call("taobao.tbk.dg.material.optional", biz, key, secret)
    resp = data.get("tbk_dg_material_optional_response", {})
    items = (resp.get("result_list") or {}).get("map_data") or []
    rows = []
    for it in items:
        try:
            price = float(it.get("zk_final_price") or 0)
            rate = float(it.get("tk_rate") or 0)
        except (TypeError, ValueError):
            continue
        if rate < args.min_rate or (args.max_price and price > args.max_price):
            continue
        rows.append({
            "item_id": it.get("item_id"),
            "title": it.get("title"),
            "price": price,
            "tk_rate": rate,
            "volume_30d": it.get("volume"),
            "shop": it.get("shop_title") or it.get("nick"),
            "coupon": it.get("coupon_amount"),
        })
    rows.sort(key=lambda r: -r["tk_rate"])
    print("关键词「%s」命中 %d 条（过滤后 %d 条，按佣金率降序）：" % (args.keyword, len(items), len(rows)))
    for r in rows:
        print("  [%s] ¥%.2f 佣%.1f%% 月销%s 券%s | %s | %s" % (
            r["item_id"], r["price"], r["tk_rate"], r["volume_30d"],
            r["coupon"] or "-", r["shop"], r["title"]))
    out = ROOT / "output" / ("tbk_search_%s.json" % args.keyword)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已存:", out)


def convert(args):
    key, secret, adzone = creds()
    data = call("taobao.tbk.privilege.get",
                {"adzone_id": adzone, "item_id": args.item_id}, key, secret)
    info = data.get("tbk_privilege_get_response", {}).get("data", {})
    print(json.dumps(info, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description="淘宝联盟选品+转链")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("keyword")
    s.add_argument("--min-rate", type=float, default=12.0)
    s.add_argument("--max-price", type=float, default=0.0)
    s.add_argument("--page", type=int, default=1)
    s.add_argument("--size", type=int, default=50)
    s.add_argument("--sort", default="tk_rate_des",
                   choices=["tk_rate_des", "total_sales_des", "price_des", "price_asc"])
    s.set_defaults(fn=search)
    c = sub.add_parser("convert")
    c.add_argument("item_id")
    c.set_defaults(fn=convert)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()