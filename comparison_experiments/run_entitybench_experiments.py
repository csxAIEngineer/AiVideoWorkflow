"""统一实验：用 EntityBench brief 重跑三个核心实验。

Brief 来源：EntityBench (NeurIPS 2026) data/scripts/*.json 的 story_overview。
按 easy/medium/hard 分层抽样。

用法：
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_entitybench_experiments.py --exp all
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_entitybench_experiments.py --exp interference
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_entitybench_experiments.py --exp pareto
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI
from pydantic import ValidationError
from narrative_code.schema import NarrativeCode
from narrative_code.checker import check as nc_check
from narrative_code.compiler import compile_to_feed

ENTITYBENCH_DIR = Path("/Users/shaneson/Github/storyagent_cvpr/Recent Related Work/EntityBench")


# ── 加载 EntityBench briefs ───────────────────────────────────────────

def load_briefs(n_per_tier=4):
    splits = json.load(open(ENTITYBENCH_DIR / "data/splits/final_split_validated_ids.json"))
    briefs = []
    for tier in ["easy", "medium", "hard"]:
        ids = splits[tier][:n_per_tier]
        for eid in ids:
            d = json.load(open(ENTITYBENCH_DIR / f"data/scripts/{eid}.json"))
            briefs.append({
                "id": eid,
                "tier": tier,
                "overview": d["story_overview"],
                "n_shots": d.get("_num_shots", 0),
                "n_scenes": d.get("_num_scenes", 0),
                "entity_schedule": d.get("entity_schedule", {}),
                "scenes": d.get("scenes", []),
            })
    return briefs


# ── LLM ───────────────────────────────────────────────────────────────

def load_env():
    for p in [Path(__file__).resolve().parent.parent / ".env",
              Path("/Users/shaneson/AiVideo/.env")]:
        if p.is_file():
            for line in p.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                k, v = line.split("=", 1)
                if k.strip() and k.strip() not in os.environ:
                    os.environ[k.strip()] = v.strip().strip("'\"")
            return


def get_client():
    load_env()
    provider = os.environ.get("NC_PROVIDER", "auto")
    if provider == "deepseek" or (provider == "auto" and os.environ.get("DEEPSEEK_API_KEY")):
        key = os.environ.get("DEEPSEEK_API_KEY")
        if key:
            return OpenAI(api_key=key, base_url="https://api.deepseek.com/v1"), "deepseek-chat"
    key = os.environ.get("QWEN_API_KEY")
    if key:
        return OpenAI(api_key=key, base_url="https://maas.qianwenaiapi.com/compatible-mode/v1"), "qwen3.8-flash"
    raise RuntimeError("No API key")


def llm(client, model, system, user, temp=0.7):
    r = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
        temperature=temp, max_tokens=8192,
        extra_body={"enable_thinking": False},
    )
    return r.choices[0].message.content.strip()


def clean_json(raw):
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
    return raw.strip()


def try_parse(raw):
    """尝试解析，失败则 clamp 修复后重试。"""
    try:
        return NarrativeCode.model_validate_json(raw), None
    except (ValidationError, json.JSONDecodeError) as e:
        # 尝试宽松解析
        try:
            d = json.loads(raw)
            # clamp durations
            for s in d.get("shots", []):
                if s.get("duration", 5) > 15:
                    s["duration"] = 15
                if s.get("duration", 5) < 2:
                    s["duration"] = 2
                # truncate dialogue
                dur = s.get("duration", 5)
                dlg = s.get("dialogue", "")
                limit = int(dur * 4)
                if len(dlg) > limit:
                    s["dialogue"] = dlg[:limit]
            # fix first shot transition
            if d.get("shots") and d["shots"][0].get("transition") == "continuous":
                d["shots"][0]["transition"] = "hard_cut"
            return NarrativeCode.model_validate(d), str(e)[:100]
        except Exception:
            return None, str(e)[:200]


# ── System prompts ────────────────────────────────────────────────────

SCHEMA_STR = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)

BASE_SYSTEM = f"""\
你是叙事代码生成器。根据 brief 输出 NarrativeCode JSON。

重要：brief 可能描述一个很长的故事（50 个镜头）。你只需要选取其中最重要的 4-6 个关键镜头来编码。
不要试图覆盖全部故事。选取有状态变化、因果关系的片段。

规则：
- shot id 从 1 连续递增，总共 4-6 个
- duration 2-15 秒
- 对白 ≤ duration×4 个汉字（英文按词数×2 估算）
- 第一镜 transition="hard_cut"
- 同场景连续动作用"continuous"，换场景用"hard_cut"
- appearance 用英文，至少 5 个词
- 角色 id 只用英文字母数字下划线
- 只输出 JSON，不要解释

Schema:
{SCHEMA_STR}
"""

CONSTRAINT_LEVELS = {
    "L0": "无额外约束。自由创作。",
    "L1": """\
结构约束：
- shot id 从 1 连续递增
- duration 2-15 秒
- 第一镜 transition="hard_cut"
- 角色/道具/地点 id 必须已定义
""",
    "L2": """\
结构约束 + 连续性约束：
- shot id 从 1 连续递增；duration 2-15s；第一镜 hard_cut
- CONTINUOUS 转场要求前后镜同 location_id
- 状态转移 cause_shot 必须 < at_shot
- 服装全片不可变（costume_invariant=true）
- 引用完整性：所有 characters/props/location_id 必须已定义
""",
    "L3": """\
全部约束：
- shot id 从 1 连续；duration 2-15s；第一镜 hard_cut
- CONTINUOUS 同地点；cause_shot < at_shot
- 服装不变；引用完整
- 对白字数 ≤ duration × 4
- 相邻 HARD_CUT 镜头避免同角色
- 道具被毁后不得要求完好
- 天气不得与地点属性矛盾（indoor 地点不能写 rain）
- 身份标记（scar on left）不得出现在对侧
""",
}

STAGE_RULES = {
    "script": ["char_ref_missing", "location_ref_missing", "prop_ref_missing",
               "transition_shot_missing", "transition_cause_order", "transition_cause_missing"],
    "asset": ["costume_change", "identity_orientation", "prop_destroyed_intact"],
    "storyboard": ["duration_max", "duration_min", "continuous_location_mismatch",
                   "first_shot_continuous", "adjacent_same_char"],
    "feed": ["dialogue_speed", "weather_location_conflict"],
}


def stage_violations(violations, stage):
    rules = STAGE_RULES[stage]
    return [v for v in violations if v.rule in rules and v.severity == "error"]


# ── Experiment 1: Interference ────────────────────────────────────────

def run_interference(client, model, briefs):
    print("\n" + "=" * 70)
    print("EXPERIMENT 1: INTERFERENCE MATRIX (EntityBench briefs)")
    print("=" * 70)

    stages = ["script", "asset", "storyboard", "feed"]
    results = {"baseline": [], "optimized": {s: [] for s in stages}}

    # Baseline
    print("\n--- Baseline ---")
    for b in briefs:
        raw = clean_json(llm(client, model, BASE_SYSTEM, f"Brief: {b['overview']}"))
        code, err = try_parse(raw)
        if code is None:
            print(f"  [{b['tier']}] {b['id'][:20]}... PARSE FAIL")
            results["baseline"].append({"id": b["id"], "tier": b["tier"], "ok": False})
            continue
        vs = nc_check(code)
        counts = {s: len(stage_violations(vs, s)) for s in stages}
        total_err = len([v for v in vs if v.severity == "error"])
        print(f"  [{b['tier']}] shots={len(code.shots)} err={total_err} {counts}")
        results["baseline"].append({"id": b["id"], "tier": b["tier"], "ok": True,
                                    "counts": counts, "total_errors": total_err})

    # Per-stage optimization
    for stage in stages:
        print(f"\n--- Optimize {stage} ---")
        # Build optimized prompt: append stage rules emphasis
        rules_text = "\n".join(f"- {r}" for r in STAGE_RULES[stage])
        opt_system = BASE_SYSTEM + f"\n\n特别强调以下 {stage} 阶段约束（必须全部满足）：\n{rules_text}\n"

        for b in briefs:
            raw = clean_json(llm(client, model, opt_system, f"Brief: {b['overview']}"))
            code, err = try_parse(raw)
            if code is None:
                results["optimized"][stage].append({"id": b["id"], "tier": b["tier"], "ok": False})
                continue
            vs = nc_check(code)
            counts = {s: len(stage_violations(vs, s)) for s in stages}
            total_err = len([v for v in vs if v.severity == "error"])
            print(f"  [{b['tier']}] err={total_err} {counts}")
            results["optimized"][stage].append({"id": b["id"], "tier": b["tier"], "ok": True,
                                                "counts": counts, "total_errors": total_err})

    # Compute matrix
    print("\n--- Δ Matrix ---")
    bl_counts = {s: sum(r["counts"][s] for r in results["baseline"] if r.get("ok")) for s in stages}
    matrix = {}
    for si in stages:
        row = {}
        opt_counts = {s: sum(r["counts"][s] for r in results["optimized"][si] if r.get("ok")) for s in stages}
        for sj in stages:
            row[sj] = opt_counts[sj] - bl_counts[sj]
        matrix[si] = row
        print(f"  {si:>12}: {row}")

    results["delta_matrix"] = matrix
    results["baseline_totals"] = bl_counts

    out = Path(__file__).parent / "entitybench_interference_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\nSaved: {out}")
    return results


# ── Experiment 2: Pareto ──────────────────────────────────────────────

def run_pareto(client, model, briefs, runs=3):
    print("\n" + "=" * 70)
    print(f"EXPERIMENT 2: CONSTRAINT DENSITY (EntityBench, {runs} runs)")
    print("=" * 70)

    results = {}
    for level, constraints in CONSTRAINT_LEVELS.items():
        system = BASE_SYSTEM + "\n\n" + constraints
        level_results = []
        for b in briefs:
            for ri in range(runs):
                raw = clean_json(llm(client, model, system, f"Brief: {b['overview']}", temp=1.0))
                code, err = try_parse(raw)
                if code is None:
                    level_results.append({"id": b["id"], "tier": b["tier"], "run": ri,
                                          "ok": False, "errors": -1})
                    continue
                vs = nc_check(code)
                errs = [v for v in vs if v.severity == "error"]
                level_results.append({"id": b["id"], "tier": b["tier"], "run": ri,
                                      "ok": True, "errors": len(errs),
                                      "shots": len(code.shots),
                                      "rules": [v.rule for v in errs]})
        ok = [r for r in level_results if r["ok"]]
        compliance = sum(1 for r in ok if r["errors"] == 0) / max(len(ok), 1)
        avg_err = sum(r["errors"] for r in ok) / max(len(ok), 1)
        print(f"  {level}: compliance={compliance*100:.1f}% avg_err={avg_err:.1f} n={len(ok)}")
        results[level] = {"records": level_results, "compliance": compliance, "avg_errors": avg_err}

    out = Path(__file__).parent / "entitybench_pareto_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\nSaved: {out}")
    return results


# ── Main ──────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exp", choices=["all", "interference", "pareto"], default="all")
    parser.add_argument("--n-per-tier", type=int, default=3)
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()

    client, model = get_client()
    briefs = load_briefs(args.n_per_tier)
    print(f"[config] model={model}, briefs={len(briefs)} ({args.n_per_tier}/tier)")
    for b in briefs:
        print(f"  [{b['tier']}] {b['n_shots']} shots: {b['overview'][:60]}...")

    if args.exp in ("all", "interference"):
        run_interference(client, model, briefs)
    if args.exp in ("all", "pareto"):
        run_pareto(client, model, briefs, args.runs)


if __name__ == "__main__":
    main()
