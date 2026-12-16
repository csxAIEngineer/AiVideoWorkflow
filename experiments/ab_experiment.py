"""A/B 实验：约束执行层对像素级跨镜头一致性的影响。

A 组：brief → LLM 直接写 H3 prompt → H3 生成（无 NarrativeCode）
B 组：brief → LLM 写 NarrativeCode → 确定性编译 → H3 生成

同一批 EntityBench brief，同一个 H3 API，唯一区别是有没有代码化约束执行层。
评测：EntityBench Pillar 2/3（DINOv2 跨镜头一致性）。

用法（GPU 服务器）：
    export PATH=/root/miniconda3/bin:$PATH
    cd /root/autodl-tmp/AiVideoWorkflow
    python3 experiments/ab_experiment.py --n-episodes 5 --tier easy
    python3 experiments/ab_experiment.py --n-episodes 5 --tier easy --group A  # 只跑 A
    python3 experiments/ab_experiment.py --eval-only  # 只跑评测
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

WORK_DIR = Path("/root/autodl-tmp")
EB_DIR = WORK_DIR / "EntityBench"
OUTPUT_BASE = WORK_DIR / "ab_results"

sys.path.insert(0, str(WORK_DIR / "AiVideoWorkflow"))
from narrative_code.schema import NarrativeCode
from narrative_code.checker import check as nc_check
from narrative_code.compiler import compile_to_feed


def load_env():
    for line in (WORK_DIR / ".env").read_text().splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def get_client():
    from openai import OpenAI
    key = os.environ.get("DEEPSEEK_API_KEY")
    return OpenAI(api_key=key, base_url="https://api.deepseek.com/v1"), "deepseek-chat"


def llm(client, model, system, user, temp=1.0):
    r = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
        temperature=temp, max_tokens=4096,
    )
    raw = r.choices[0].message.content.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
    return raw.strip()


# ── Episode loading ───────────────────────────────────────────────────

def load_episodes(n, tier):
    splits = json.load(open(EB_DIR / "data/splits/final_split_validated_ids.json"))
    ids = splits[tier][:n]
    eps = []
    for eid in ids:
        d = json.load(open(EB_DIR / f"data/scripts/{eid}.json"))
        eps.append({"id": eid, "data": d, "overview": d["story_overview"]})
    return eps


# ── Group A: LLM directly writes H3 prompts ──────────────────────────

SYSTEM_A = """\
你是视频生成提示词专家。根据故事 brief，为每个镜头写一段英文视频生成 prompt。
要求：
- 选取故事中 4-5 个关键镜头
- 每镜 prompt 包含：画面描述、角色外貌（保持一致）、动作、环境
- 角色外貌在所有镜头里必须完全一致（同一个人穿同样的衣服）
- 每镜 6 秒或 10 秒
- 输出 JSON 数组：[{"shot_id": 1, "prompt": "...", "duration": 6}, ...]
- 只输出 JSON
"""

def generate_group_a(client, model, overview):
    raw = llm(client, model, SYSTEM_A, f"Brief: {overview}")
    try:
        shots = json.loads(raw)
        if isinstance(shots, dict):
            shots = shots.get("shots", shots.get("prompts", [shots]))
        return shots
    except json.JSONDecodeError:
        return None


# ── Group B: NarrativeCode → compile ─────────────────────────────────

SYSTEM_B = """\
你是叙事代码生成器。根据 brief 输出 NarrativeCode JSON。
选取 4-5 个关键镜头（有状态变化的片段）。
规则：shot id 从 1 连续；duration 6 或 10s；对白 ≤ duration×2.5 词（英文）；
第一镜 transition="hard_cut"；同场景连续用"continuous"，换场景用"hard_cut"。
appearance 用英文 ≥5 词，全片锁定。角色 id 只用英文字母数字下划线。
只输出 JSON。
"""

def generate_group_b(client, model, overview):
    schema_str = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)
    raw = llm(client, model, SYSTEM_B, f"Brief: {overview}\n\nSchema:\n{schema_str}\n\n只输出 JSON。")
    try:
        code = NarrativeCode.model_validate_json(raw)
        pkg = compile_to_feed(code, route="h3", max_unit_duration=15.0)
        shots = []
        for unit in pkg.units:
            for s in unit.shots:
                shots.append({
                    "shot_id": s.id,
                    "prompt": unit.prompt_text,
                    "duration": 6 if s.duration <= 7 else 10,
                })
        return shots, code
    except Exception as e:
        print(f"    B parse fail: {str(e)[:80]}")
        return None, None


# ── H3 video generation ──────────────────────────────────────────────

def gen_video(prompt, duration, output_path):
    api_key = os.environ.get("MINIMAX_API_KEY", "")
    url = "https://api.minimax.chat/v1/video_generation"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": "MiniMax-Hailuo-02",
        "prompt": prompt[:2000],
        "duration": 6 if duration <= 7 else 10,
        "resolution": "768P",
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
        task_id = result.get("task_id")
        if not task_id:
            return False
        for _ in range(90):
            time.sleep(5)
            poll_url = f"https://api.minimax.chat/v1/query/video_generation?task_id={task_id}"
            req2 = urllib.request.Request(poll_url, headers=headers)
            with urllib.request.urlopen(req2, timeout=30) as resp2:
                status = json.loads(resp2.read())
            if status.get("status") == "Success":
                file_id = status.get("file_id", "")
                if file_id:
                    dl_url = f"https://api.minimax.chat/v1/files/retrieve?file_id={file_id}"
                    req3 = urllib.request.Request(dl_url, headers=headers)
                    with urllib.request.urlopen(req3, timeout=60) as resp3:
                        info = json.loads(resp3.read())
                    download_url = info.get("file", {}).get("download_url", "")
                    if download_url:
                        output_path.parent.mkdir(parents=True, exist_ok=True)
                        urllib.request.urlretrieve(download_url, str(output_path))
                        return True
                return False
            elif status.get("status") == "Fail":
                return False
        return False
    except Exception as e:
        print(f"      API err: {str(e)[:60]}")
        return False


# ── Main ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n-episodes", type=int, default=5)
    parser.add_argument("--tier", default="easy")
    parser.add_argument("--group", choices=["A", "B", "both"], default="both")
    parser.add_argument("--skip-video", action="store_true")
    parser.add_argument("--eval-only", action="store_true")
    args = parser.parse_args()

    load_env()
    client, model = get_client()
    episodes = load_episodes(args.n_episodes, args.tier)

    print("=" * 70)
    print(f"A/B EXPERIMENT: {len(episodes)} episodes ({args.tier})")
    print(f"  A = LLM direct prompt | B = NarrativeCode + compile")
    print("=" * 70)

    groups = ["A", "B"] if args.group == "both" else [args.group]
    manifest = {"episodes": [], "config": {"model": model, "tier": args.tier}}

    for ep in episodes:
        eid = ep["id"]
        overview = ep["overview"]
        print(f"\n{'─' * 60}")
        print(f"Episode: {eid[:40]}...")
        print(f"  {overview[:80]}...")
        ep_record = {"id": eid, "groups": {}}

        for group in groups:
            print(f"\n  [{group}] Generating prompts...")
            if group == "A":
                shots = generate_group_a(client, model, overview)
                code = None
            else:
                shots, code = generate_group_b(client, model, overview)

            if not shots:
                print(f"    FAILED to generate prompts")
                ep_record["groups"][group] = {"ok": False}
                continue

            print(f"    {len(shots)} shots")
            # Save prompts
            prompt_dir = OUTPUT_BASE / group / "prompts" / eid
            prompt_dir.mkdir(parents=True, exist_ok=True)
            (prompt_dir / "shots.json").write_text(json.dumps(shots, ensure_ascii=False, indent=2))
            if code:
                (prompt_dir / "code.json").write_text(code.model_dump_json(indent=2))

            # Generate videos
            video_dir = OUTPUT_BASE / group / "videos" / eid
            video_dir.mkdir(parents=True, exist_ok=True)
            n_ok = 0
            if not args.skip_video:
                for s in shots:
                    sid = s.get("shot_id", 0)
                    vpath = video_dir / f"{sid:03d}_{sid:03d}.mp4"
                    if vpath.exists():
                        n_ok += 1
                        continue
                    print(f"    Shot {sid}: generating...", end=" ", flush=True)
                    ok = gen_video(s["prompt"], s.get("duration", 6), vpath)
                    print("OK" if ok else "FAIL")
                    if ok:
                        n_ok += 1
                    time.sleep(2)
            else:
                n_ok = len(list(video_dir.glob("*.mp4")))

            print(f"    Videos: {n_ok}/{len(shots)}")
            ep_record["groups"][group] = {"ok": True, "n_shots": len(shots), "n_videos": n_ok}

        manifest["episodes"].append(ep_record)

    # Save manifest
    OUTPUT_BASE.mkdir(parents=True, exist_ok=True)
    (OUTPUT_BASE / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(f"\nManifest saved: {OUTPUT_BASE / 'manifest.json'}")

    # Summary
    print(f"\n{'=' * 70}")
    print("SUMMARY")
    for g in groups:
        total_shots = sum(r["groups"].get(g, {}).get("n_shots", 0) for r in manifest["episodes"])
        total_videos = sum(r["groups"].get(g, {}).get("n_videos", 0) for r in manifest["episodes"])
        print(f"  {g}: {total_videos}/{total_shots} videos generated")
    print(f"\nNext: run EntityBench eval on {OUTPUT_BASE}/A/videos and {OUTPUT_BASE}/B/videos")


if __name__ == "__main__":
    main()
