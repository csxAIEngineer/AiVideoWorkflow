"""端到端实验：EntityBench brief → NarrativeCode → H3 API → EntityBench 评测。

在 GPU 服务器上运行：
    export PATH=/root/miniconda3/bin:$PATH
    cd /root/autodl-tmp/AiVideoWorkflow
    python3 experiments/e2e_entitybench.py --n-episodes 2 --tier easy

流程：
1. 从 EntityBench 取 brief（story_overview）
2. LLM 生成 NarrativeCode
3. 确定性编译 → 投喂稿
4. H3 API 生成视频（每镜一次调用）
5. 按 EntityBench 格式存放 mp4
6. 跑 Pillar 2/3 评测
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

# ── 路径 ──────────────────────────────────────────────────────────────

WORK_DIR = Path("/root/autodl-tmp")
EB_DIR = WORK_DIR / "EntityBench"
OUTPUT_DIR = WORK_DIR / "generated_videos"
RESULTS_DIR = WORK_DIR / "eval_results"

sys.path.insert(0, str(WORK_DIR / "AiVideoWorkflow"))

from narrative_code.schema import NarrativeCode
from narrative_code.checker import check as nc_check
from narrative_code.compiler import compile_to_feed


# ── 环境 ──────────────────────────────────────────────────────────────

def load_env():
    env_path = WORK_DIR / ".env"
    if env_path.is_file():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def get_llm_client():
    from openai import OpenAI
    key = os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("CR_API_KEY")
    if os.environ.get("DEEPSEEK_API_KEY"):
        return OpenAI(api_key=key, base_url="https://api.deepseek.com/v1"), "deepseek-chat"
    # CR proxy
    return OpenAI(api_key=key, base_url="https://api.creative-reasoning.com/v1"), "gpt-5.5"


# ── Step 1: 取 brief ─────────────────────────────────────────────────

def load_episodes(n=2, tier="easy"):
    splits = json.load(open(EB_DIR / "data/splits/final_split_validated_ids.json"))
    ids = splits[tier][:n]
    episodes = []
    for eid in ids:
        d = json.load(open(EB_DIR / f"data/scripts/{eid}.json"))
        episodes.append({"id": eid, "data": d})
    return episodes


# ── Step 2: LLM → NarrativeCode ──────────────────────────────────────

SYSTEM = """\
你是叙事代码生成器。根据 brief 输出 NarrativeCode JSON。
只选取故事中最重要的 3-5 个关键镜头（有状态变化的片段）。
规则：shot id 从 1 连续；duration 4-10s；对白 ≤ duration×2.5 词（英文）；
第一镜 transition="hard_cut"；同场景连续用"continuous"，换场景用"hard_cut"。
appearance 用英文 ≥5 词。角色 id 只用英文字母数字下划线。
只输出 JSON。
"""

def generate_code(client, model, brief: str) -> NarrativeCode | None:
    schema_str = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Brief: {brief}\n\nSchema:\n{schema_str}\n\n只输出 JSON。"},
        ],
        temperature=0.7, max_tokens=4096,
    )
    raw = resp.choices[0].message.content.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()
    try:
        return NarrativeCode.model_validate_json(raw)
    except Exception as e:
        print(f"    Schema fail: {str(e)[:100]}")
        return None


# ── Step 3: 编译 ──────────────────────────────────────────────────────

def compile_code(code: NarrativeCode):
    violations = nc_check(code)
    errors = [v for v in violations if v.severity == "error"]
    pkg = compile_to_feed(code, route="h3", max_unit_duration=15.0)
    return pkg, errors


# ── Step 4: H3 API 生成视频 ──────────────────────────────────────────

def generate_video_h3(prompt: str, duration: float, output_path: Path,
                      reference_image_url: str = None) -> bool:
    """调用 MiniMax H3 API 生成视频。"""
    api_key = os.environ.get("MINIMAX_API_KEY", "")
    base_url = os.environ.get("MINIMAX_H3_BASE_URL", "")

    if not api_key:
        print("    No MINIMAX_API_KEY, skipping video generation")
        return False

    # MiniMax video generation API (async)
    # 使用官方 API: https://api.minimax.chat/v1/video_generation
    url = "https://api.minimax.chat/v1/video_generation"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "MiniMax-Hailuo-02",
        "prompt": prompt[:2000],
        "duration": int(min(duration, 10)),
        "resolution": "768P",
    }
    if reference_image_url:
        payload["first_frame_image"] = reference_image_url

    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read())
        task_id = result.get("task_id")
        if not task_id:
            print(f"    API error: {result}")
            return False
        print(f"    Task submitted: {task_id}")

        # Poll for completion
        for _ in range(60):  # max 5 min
            time.sleep(5)
            poll_url = f"https://api.minimax.chat/v1/query/video_generation?task_id={task_id}"
            req2 = urllib.request.Request(poll_url, headers=headers)
            with urllib.request.urlopen(req2, timeout=30) as resp2:
                status = json.loads(resp2.read())
            state = status.get("status", "")
            if state == "Success":
                video_url = status.get("file_id", "")
                # Download video
                if video_url:
                    dl_url = f"https://api.minimax.chat/v1/files/retrieve?file_id={video_url}"
                    req3 = urllib.request.Request(dl_url, headers=headers)
                    with urllib.request.urlopen(req3, timeout=60) as resp3:
                        file_info = json.loads(resp3.read())
                    download_url = file_info.get("file", {}).get("download_url", "")
                    if download_url:
                        urllib.request.urlretrieve(download_url, str(output_path))
                        print(f"    Video saved: {output_path.name}")
                        return True
                print(f"    Success but no download URL")
                return False
            elif state == "Fail":
                print(f"    Generation failed: {status}")
                return False
        print(f"    Timeout waiting for video")
        return False
    except Exception as e:
        print(f"    API exception: {str(e)[:100]}")
        return False


# ── Step 5: 存放为 EntityBench 格式 ──────────────────────────────────

def save_eb_format(episode_id: str, shots: list, video_paths: list):
    """按 <results_dir>/<episode_id>/<scene>_<shot>.mp4 存放。"""
    ep_dir = OUTPUT_DIR / episode_id
    ep_dir.mkdir(parents=True, exist_ok=True)
    for i, (shot, vpath) in enumerate(zip(shots, video_paths)):
        if vpath and vpath.exists():
            # EntityBench format: scene_shot zero-padded
            scene = shot.get("scene_id", "001")
            fname = f"{i+1:03d}_{i+1:03d}.mp4"
            dest = ep_dir / fname
            if not dest.exists():
                os.link(str(vpath), str(dest))
    return ep_dir


# ── Step 6: EntityBench 评测 ──────────────────────────────────────────

def run_evaluation(episode_ids: list, method_name: str):
    """跑 EntityBench Pillar 2/3。"""
    import subprocess
    env = os.environ.copy()
    env["PATH"] = "/root/miniconda3/bin:" + env.get("PATH", "")
    env["TRANSFORMERS_OFFLINE"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    env["DINO_MODEL_PATH"] = ""  # use cache
    env["CLIP_MODEL_PATH"] = ""
    env["GDINO_CONFIG"] = str(WORK_DIR / "models/GroundingDINO_SwinT_OGC.py")
    env["GDINO_WEIGHTS"] = str(WORK_DIR / "models/groundingdino_swint_ogc.pth")

    cmd = [
        "python3", str(EB_DIR / "eval/evaluate_benchmark.py"),
        "--results_dir", str(OUTPUT_DIR / method_name),
        "--scripts_dir", str(EB_DIR / "data/scripts"),
        "--split_json", str(EB_DIR / "data/splits/final_split_validated_ids.json"),
        "--out_dir", str(RESULTS_DIR / method_name),
        "--method_name", method_name,
        "--pillars", "2,3",
        "--device", "cuda",
        "--limit", str(len(episode_ids)),
    ]
    print(f"\n  Running: {' '.join(cmd[:6])}...")
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=600)
    print(result.stdout[-2000:] if result.stdout else "")
    if result.returncode != 0:
        print(f"  Eval stderr: {result.stderr[-1000:]}")
    return result.returncode == 0


# ── Main ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n-episodes", type=int, default=2)
    parser.add_argument("--tier", default="easy")
    parser.add_argument("--skip-video", action="store_true", help="Skip video gen, use existing")
    parser.add_argument("--skip-eval", action="store_true", help="Skip evaluation")
    args = parser.parse_args()

    load_env()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 70)
    print("E2E: EntityBench → NarrativeCode → H3 → Evaluation")
    print("=" * 70)

    # Step 1
    episodes = load_episodes(args.n_episodes, args.tier)
    print(f"\n[1] Loaded {len(episodes)} episodes ({args.tier})")

    # Step 2-4
    client, model = get_llm_client()
    print(f"[2] LLM: {model}")

    all_video_paths = {}
    for ep in episodes:
        eid = ep["id"]
        overview = ep["data"]["story_overview"]
        print(f"\n  Episode: {eid[:30]}...")
        print(f"  Brief: {overview[:80]}...")

        # Generate code
        code = generate_code(client, model, overview)
        if code is None:
            print("    SKIP: code generation failed")
            continue
        print(f"    Code: {len(code.shots)} shots, {len(code.characters)} chars")

        # Compile
        pkg, errors = compile_code(code)
        print(f"    Compile: {len(pkg.units)} units, {len(errors)} errors")

        # Save code + feed for reference
        ep_work = OUTPUT_DIR / "narrativecode" / eid
        ep_work.mkdir(parents=True, exist_ok=True)
        (ep_work / "code.json").write_text(code.model_dump_json(indent=2))
        (ep_work / "feed.json").write_text(json.dumps(
            [{"index": u.index, "prompt": u.prompt_text, "duration": u.duration,
              "ref_mode": u.reference_mode.value} for u in pkg.units],
            ensure_ascii=False, indent=2))

        # Generate videos
        if not args.skip_video:
            video_paths = []
            for unit in pkg.units:
                for shot in unit.shots:
                    vpath = OUTPUT_DIR / "raw" / eid / f"shot_{shot.id:03d}.mp4"
                    vpath.parent.mkdir(parents=True, exist_ok=True)
                    if vpath.exists():
                        print(f"    Shot {shot.id}: exists, skip")
                        video_paths.append(vpath)
                        continue
                    print(f"    Shot {shot.id}: generating ({shot.duration}s)...")
                    ok = generate_video_h3(unit.prompt_text, shot.duration, vpath)
                    video_paths.append(vpath if ok else None)
                    time.sleep(2)  # rate limit
            all_video_paths[eid] = video_paths

            # Save in EB format
            save_eb_format(eid, [s.model_dump() for s in code.shots], video_paths)
        else:
            print("    Skipping video generation")

    # Step 6
    if not args.skip_eval and all_video_paths:
        print(f"\n[6] Running EntityBench evaluation...")
        # Organize into method dir
        method_dir = OUTPUT_DIR / "narrativecode_h3"
        method_dir.mkdir(parents=True, exist_ok=True)
        for eid in all_video_paths:
            src = OUTPUT_DIR / eid
            dst = method_dir / eid
            if src.exists() and not dst.exists():
                os.symlink(str(src), str(dst))
        run_evaluation(list(all_video_paths.keys()), "narrativecode_h3")

    print("\n=== DONE ===")


if __name__ == "__main__":
    main()
