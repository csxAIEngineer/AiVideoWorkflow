"""MAViS 对比 v2：LLM Reviewer 修完后，确定性 checker 还能抓到多少？

流程：
1. LLM 生成 NarrativeCode JSON
2. NC checker 找出所有违规
3. 把违规交给 LLM "Reviewer" 修（模拟 MAViS 3E 的 Examine→Enhance）
4. NC checker 再检查"修完的"
5. 报：LLM 修完后仍残留的违规数 = LLM 漏检率

用法：
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_mavis_v2.py
"""

from __future__ import annotations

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
        temperature=temp, max_tokens=4096,
        extra_body={"enable_thinking": False},
    )
    return r.choices[0].message.content.strip()


def clean_json(raw):
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
    return raw.strip()


SYSTEM_GEN = """\
你是叙事代码生成器。输出严格符合 NarrativeCode JSON Schema 的 JSON。
规则：shot id 从 1 连续；duration 2-15s；对白 ≤ duration×4 字；
第一镜 transition="hard_cut"；同场景连续用"continuous"，换场景用"hard_cut"；
镜头 3-6 个，总时长 15-45s。只输出 JSON。
"""

SYSTEM_REVIEW = """\
你是剧本审查员（模拟 MAViS 的 Structure/Content/Style Reviewer）。
你会收到一个 NarrativeCode JSON 和一份违规报告。
你的任务：修复所有报告的违规，输出修正后的完整 JSON。
不要改变故事内容，只修正结构/约束问题。只输出 JSON。
"""

BRIEFS = [
    "A girl finds a broken robot, repairs it, and the robot follows her home.",
    "A boy finds a key, unlocks a box, and discovers a letter inside.",
    "A cat knocks a vase off a table, and the owner cleans up the mess.",
    "A chef cooks a meal, serves it to a customer, and the customer smiles.",
    "A child plants a seed, waters it, and a flower grows.",
    "A woman loses her phone, retraces her steps, and finds it on a bench.",
    "A dog chases a ball into a pond, and the owner laughs.",
    "A dark lamp is switched on, and the room stays bright.",
]


def run():
    client, model = get_client()
    schema_str = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)
    print(f"[config] model={model}")
    print("=" * 70)
    print("MAViS 对比 v2：LLM Reviewer 修完后，NC checker 残留违规")
    print("=" * 70)

    results = []
    for bi, brief in enumerate(BRIEFS):
        print(f"\n[{bi+1}/{len(BRIEFS)}] {brief[:50]}")

        # Step 1: 生成
        raw = clean_json(llm(client, model, SYSTEM_GEN,
                             f"Brief: {brief}\n\nSchema:\n{schema_str}\n\n只输出 JSON。"))
        try:
            code = NarrativeCode.model_validate_json(raw)
        except (ValidationError, json.JSONDecodeError) as e:
            print(f"  生成失败: {str(e)[:80]}")
            results.append({"brief": brief[:50], "gen_ok": False})
            continue

        # Step 2: 初始检查
        v0 = nc_check(code)
        e0 = [v for v in v0 if v.severity == "error"]
        w0 = [v for v in v0 if v.severity == "warning"]
        print(f"  初始: {len(e0)} errors, {len(w0)} warnings")

        if not e0:
            print(f"  无 error，跳过修复")
            results.append({"brief": brief[:50], "gen_ok": True,
                            "initial_errors": 0, "after_review_errors": 0,
                            "llm_fixed": 0, "llm_missed": 0, "rounds": 0})
            continue

        # Step 3: LLM Reviewer 修（最多 3 轮，模拟 MAViS T_max=4）
        current_raw = raw
        current_errors = e0
        rounds = 0
        for round_i in range(3):
            rounds += 1
            err_text = "\n".join(f"- shot {v.shot_id} [{v.rule}]: {v.message}" for v in current_errors)
            fixed_raw = clean_json(llm(client, model, SYSTEM_REVIEW,
                                       f"原始 JSON:\n{current_raw}\n\n违规报告:\n{err_text}\n\n请修复后输出完整 JSON。",
                                       temp=0.3))
            try:
                code2 = NarrativeCode.model_validate_json(fixed_raw)
            except (ValidationError, json.JSONDecodeError):
                print(f"  Round {round_i+1}: LLM 输出不合法，停止")
                break

            v1 = nc_check(code2)
            e1 = [v for v in v1 if v.severity == "error"]
            print(f"  Round {round_i+1}: {len(e0)} → {len(e1)} errors")

            if len(e1) == 0:
                current_errors = []
                current_raw = fixed_raw
                break
            if len(e1) >= len(current_errors):
                # 没改善，停止
                current_errors = e1
                current_raw = fixed_raw
                break
            current_errors = e1
            current_raw = fixed_raw
            e0 = e1  # for next round comparison

        # Step 4: 最终读数
        initial_count = len([v for v in nc_check(NarrativeCode.model_validate_json(raw))
                             if v.severity == "error"])
        residual = len(current_errors)
        fixed = initial_count - residual

        print(f"  结果: 初始 {initial_count} → 残留 {residual} (LLM 修了 {fixed}, 漏了 {residual})")
        for v in current_errors[:3]:
            print(f"    ✗ [{v.rule}] {v.message[:60]}")

        results.append({
            "brief": brief[:50],
            "gen_ok": True,
            "initial_errors": initial_count,
            "after_review_errors": residual,
            "llm_fixed": fixed,
            "llm_missed": residual,
            "rounds": rounds,
            "residual_rules": [v.rule for v in current_errors],
        })

    # 汇总
    print(f"\n{'=' * 70}")
    print("汇总")
    print(f"{'=' * 70}")
    valid = [r for r in results if r.get("gen_ok")]
    n = len(valid)
    total_initial = sum(r["initial_errors"] for r in valid)
    total_residual = sum(r["after_review_errors"] for r in valid)
    total_fixed = sum(r["llm_fixed"] for r in valid)
    has_residual = sum(1 for r in valid if r["after_review_errors"] > 0)

    print(f"  有效样本: {n}")
    print(f"  初始总违规: {total_initial}")
    print(f"  LLM 修好: {total_fixed} ({total_fixed/max(total_initial,1)*100:.0f}%)")
    print(f"  LLM 漏检（残留）: {total_residual} ({total_residual/max(total_initial,1)*100:.0f}%)")
    print(f"  有残留的样本: {has_residual}/{n}")

    rule_counts = {}
    for r in valid:
        for rule in r.get("residual_rules", []):
            rule_counts[rule] = rule_counts.get(rule, 0) + 1
    if rule_counts:
        print(f"\n  LLM 修不掉的违规类型:")
        for rule, cnt in sorted(rule_counts.items(), key=lambda x: -x[1]):
            print(f"    {rule}: {cnt}")

    out = Path(__file__).parent / "mavis_v2_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    run()
