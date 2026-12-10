#!/usr/bin/env python3
"""真实循环驱动：brief → 指定 pack 的完整管线 → prompts_ready（出图出片之前）。

用法:  .venv-test/bin/python scripts/run_pack_feed_test.py <pack_id> [brief_file]
例:    .venv-test/bin/python scripts/run_pack_feed_test.py happywan-45 .om-tmp/brief_lvfei.txt

流程: 建项目(选 pack) → drill/剧本生成 → 剧本停点接受 → 自动链 asset→storyboard→feed→seam
      → prompts_ready。全程真实模型调用 + 真实机检，不 mock。到 prompts_ready 即停，不出图不出片。

输出: 项目 id、最终状态、feed.md 路径、以及任何机检阻塞/停点原因。供 Agents Team 循环排查。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)


def main():
    pack = sys.argv[1] if len(sys.argv) > 1 else "happywan-45"
    brief_file = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, ".om-tmp", "brief_lvfei.txt")
    brief = open(brief_file, encoding="utf-8").read().strip()

    import end.server as server
    from end.db import read_project, project_dir

    server.start_agent_workers()
    q = server.agent_queue()

    view = server.rpc_create_project({
        "brief": brief, "route_pack": pack, "aspect": "16:9", "client": "basic",
    })
    pid = view["id"]
    print("[create] id=%s pack=%s status=%s" % (pid, pack, view.get("status")), flush=True)

    # 设全 intake 锁（李清照古风=国内剧/原创/16:9/60s/无打斗），免得卡在逐道锁问话。
    from locks import read_locks, write_locks
    from end.db import project_dir as _pdir
    folder = _pdir(pid)
    lk = read_locks(folder)
    lk.update({
        "track": "1", "source": "1", "aspect": "16:9", "duration_seconds": 60,
        "combat": "R1", "seams": ["① 末帧定格承接", "③ 空镜过渡"],
        "style_look": "自然光，写实肤色，浅景深", "style": "自然光，写实肤色，浅景深",
        "style_choice": "按你的推荐走",
    })
    write_locks(folder, lk)
    server.run_lock_turn(pid)
    print("[locks] 已设锁并 run_lock_turn", flush=True)

    # 等 drill/剧本生成到剧本停点（或出错/就绪）。
    deadline = time.time() + 600
    while time.time() < deadline:
        q.wait_until_idle(15)
        p = read_project(pid)
        if p is None:
            print("[gone] 项目消失"); return
        status, phase = p.get("status"), (p.get("progress") or {}).get("phase")
        print("[wait] status=%s phase=%s msg=%s" % (status, phase, str((p.get("progress") or {}).get("message"))[:60]), flush=True)
        if status in ("done",) or phase == "prompts_ready":
            break
        if status == "gate":
            # 剧本停点：接受这一稿，触发自动链。其它门（机器门/人工）先报告。
            qid = ((p.get("progress") or {}).get("question") or {}).get("id")
            if qid in ("script", "script_revise"):
                try:
                    got = server.rpc_script_revision_get({"id": pid})
                    # 优先正式稿；正式稿不可接受时退到未采用候选（同一套 accept 参数）。
                    by_source = {s.get("source"): s for s in got.get("accept_sources", []) if s.get("can_accept")}
                    src = by_source.get("official") or by_source.get("draft")
                    if src:
                        # accept_as_is 的 _validate 要求 idempotency_key（缺了报「没有保存编号」）；
                        # 用 项目id+所选稿摘要 做稳定键，重试同一稿不会重复落盘。
                        key = "drive-accept-%s-%s" % (pid, (src.get("text_hash") or "")[:12])
                        server.rpc_script_accept({
                            "id": pid, "acknowledge_risk": True, "source": src.get("source"),
                            "base_token": got.get("base_token"), "text_hash": src.get("text_hash"),
                            "idempotency_key": key,
                        })
                        print("[accept] 已接受剧本，触发自动链", flush=True)
                        continue
                except Exception as e:
                    print("[accept-fail] %s: %s" % (type(e).__name__, str(e)[:160]), flush=True)
            print("[gate] 停在门 question=%s，需排查" % qid, flush=True)
            break
        if status in ("error", "paused"):
            print("[stop] status=%s error=%s" % (status, str(p.get("error"))[:200]), flush=True)
            break
        time.sleep(2)

    p = read_project(pid) or {}
    folder = project_dir(pid)
    feed = folder / "_内部_" / "feed.md"
    print("\n=== 结果 ===", flush=True)
    print("id=%s status=%s phase=%s" % (pid, p.get("status"), (p.get("progress") or {}).get("phase")), flush=True)
    print("feed.md 存在=%s 路径=%s" % (feed.is_file(), feed), flush=True)
    if feed.is_file():
        print("--- feed.md ---\n" + feed.read_text(encoding="utf-8"), flush=True)
    else:
        print("message=%s" % str((p.get("progress") or {}).get("message"))[:300], flush=True)
        print("error=%s" % str(p.get("error"))[:300], flush=True)


if __name__ == "__main__":
    main()
