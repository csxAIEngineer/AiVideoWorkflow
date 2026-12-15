"""LLM 生成 NarrativeCode 的可靠性实验。

给 LLM 一个 brief + schema，测它能否构造出合法的 NarrativeCode。
指标：schema 通过率、checker 通过率、编译成功率、结构正确率。

用法：
    .venv-exp/bin/python3 narrative_code/llm_experiment.py
    .venv-exp/bin/python3 narrative_code/llm_experiment.py --briefs 5 --runs 3
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI
from pydantic import ValidationError

from narrative_code.schema import NarrativeCode
from narrative_code.checker import check
from narrative_code.compiler import compile_to_feed

# ── 加载 .env ─────────────────────────────────────────────────────────

def load_env():
    """从 AiVideo/.env 或本目录 .env 加载密钥。"""
    candidates = [
        Path(__file__).resolve().parent.parent / ".env",
        Path("/Users/shaneson/AiVideo/.env"),
    ]
    for p in candidates:
        if p.is_file():
            for line in p.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip("'\"")
                if k and k not in os.environ:
                    os.environ[k] = v
            return str(p)
    return None


# ── LLM 客户端 ────────────────────────────────────────────────────────

def get_client():
    env_file = load_env()
    # 优先级：--provider 参数 > 环境变量 > 自动探测
    provider = os.environ.get("NC_PROVIDER", "auto")

    if provider == "deepseek" or (provider == "auto" and os.environ.get("DEEPSEEK_API_KEY")):
        key = os.environ.get("DEEPSEEK_API_KEY")
        if key:
            base = "https://api.deepseek.com/v1"
            model = os.environ.get("NC_MODEL", "deepseek-chat")
            print(f"[config] provider=deepseek, env={env_file}, model={model}")
            return OpenAI(api_key=key, base_url=base), model

    # Qwen test 环境
    key = os.environ.get("QWEN_API_KEY")
    if key:
        base = "https://maas.qianwenaiapi.com/compatible-mode/v1"
        model = os.environ.get("NC_MODEL", "qwen3.8-flash")
        print(f"[config] provider=qwen-test, env={env_file}, model={model}")
        return OpenAI(api_key=key, base_url=base), model

    # Qwen token-plan（可能配额不足）
    key = os.environ.get("TOKE_PLAN_QWEN_API_KEY")
    if key:
        base = "https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1"
        model = os.environ.get("NC_MODEL", "qwen3.8-flash")
        print(f"[config] provider=qwen-prod, env={env_file}, model={model}")
        return OpenAI(api_key=key, base_url=base), model

    raise RuntimeError("未找到任何可用 API key（DEEPSEEK_API_KEY / QWEN_API_KEY / TOKE_PLAN_QWEN_API_KEY）")


# ── Prompt ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """\
你是一个叙事代码生成器。给定一句话故事 brief，你必须输出一个严格符合 JSON Schema 的 NarrativeCode 对象。

规则：
1. 只输出 JSON，不要输出任何解释、markdown 标记或代码块。
2. shot id 从 1 开始连续递增。
3. 每个 shot 的 duration 在 2-15 秒之间。
4. 对白字数 ≤ duration × 4（约 4 字/秒）。
5. characters/props/locations 的 id 只用英文字母数字下划线。
6. appearance 用英文描述，至少 5 个词。
7. 第一镜的 transition 必须是 "hard_cut"。
8. 同场景连续动作用 "continuous"，换场景用 "hard_cut"。
9. must_preserve 列出该镜头画面里必须可见的关键事实。
10. 如果有状态变化（如 broken→repaired），写进 transitions，cause_shot 必须 < at_shot。
11. style 是画风锁定句，用英文。
12. 镜头数 3-6 个，总时长 15-45 秒。
"""

def build_schema_prompt() -> str:
    """把 Pydantic schema 转成 LLM 可读的 JSON Schema 描述。"""
    schema = NarrativeCode.model_json_schema()
    # 精简：去掉 $defs 里的冗余 description，保留结构
    return json.dumps(schema, ensure_ascii=False, indent=2)


def build_user_prompt(brief: str, schema_str: str) -> str:
    return f"""\
Brief: {brief}

请根据以上 brief 生成 NarrativeCode JSON。严格遵循以下 JSON Schema：

{schema_str}

只输出 JSON 对象，不要输出其他内容。"""


# ── 测试 briefs ───────────────────────────────────────────────────────

BRIEFS = [
    "A girl finds a broken robot, repairs it, and the robot follows her home.",
    "A boy finds a key, unlocks a box, and discovers a letter inside.",
    "A dark lamp is switched on, and the room stays bright.",
    "A cat knocks a vase off a table, and the owner cleans up the mess.",
    "A chef cooks a meal, serves it to a customer, and the customer smiles.",
    "A child plants a seed, waters it, and a flower grows.",
    "A woman loses her phone, retraces her steps, and finds it on a bench.",
    "A dog chases a ball into a pond, and the owner laughs.",
]


# ── 单次实验 ──────────────────────────────────────────────────────────

def run_one(client, model, brief: str, schema_str: str, run_id: int) -> dict:
    result = {
        "brief": brief[:60],
        "run": run_id,
        "schema_pass": False,
        "check_errors": -1,
        "check_warnings": -1,
        "compile_pass": False,
        "units": 0,
        "duration": 0,
        "shots": 0,
        "latency_s": 0,
        "error": "",
        "retries": 0,
    }

    t0 = time.time()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_prompt(brief, schema_str)},
    ]

    for attempt in range(3):  # 最多 3 次（1 初始 + 2 修复）
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.7 if attempt == 0 else 0.3,
                max_tokens=4096,
                extra_body={"enable_thinking": False},
            )
            raw = resp.choices[0].message.content.strip()

            # 清理 markdown 代码块
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
                if raw.endswith("```"):
                    raw = raw[:-3]
                raw = raw.strip()

            # 1. Schema 校验
            try:
                code = NarrativeCode.model_validate_json(raw)
                result["schema_pass"] = True
                result["shots"] = len(code.shots)
            except (ValidationError, json.JSONDecodeError) as e:
                err_msg = str(e)[:300]
                if attempt < 2:
                    result["retries"] += 1
                    messages.append({"role": "assistant", "content": raw})
                    messages.append({"role": "user", "content":
                        f"JSON 校验失败：{err_msg}\n请修正后重新输出完整 JSON。只输出 JSON。"})
                    continue
                result["error"] = f"schema: {err_msg}"
                result["latency_s"] = round(time.time() - t0, 2)
                return result

            # 2. 确定性检查
            violations = check(code)
            errors = [v for v in violations if v.severity == "error"]
            warnings = [v for v in violations if v.severity == "warning"]
            result["check_errors"] = len(errors)
            result["check_warnings"] = len(warnings)
            if errors and attempt < 2:
                result["retries"] += 1
                err_text = "; ".join(f"shot {v.shot_id} [{v.rule}]: {v.message}" for v in errors)
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content":
                    f"检查失败：{err_text}\n请修正后重新输出完整 JSON。只输出 JSON。"})
                continue
            if errors:
                result["error"] = "; ".join(f"{v.rule}: {v.message}" for v in errors[:3])

            # 3. 编译
            try:
                pkg = compile_to_feed(code, route="h3")
                result["compile_pass"] = True
                result["units"] = len(pkg.units)
                result["duration"] = pkg.total_duration
            except Exception as e:
                result["error"] = f"compile: {str(e)[:200]}"

            result["latency_s"] = round(time.time() - t0, 2)
            return result

        except Exception as e:
            result["latency_s"] = round(time.time() - t0, 2)
            result["error"] = f"api: {str(e)[:200]}"
            return result

    result["latency_s"] = round(time.time() - t0, 2)
    return result


# ── 主实验 ────────────────────────────────────────────────────────────

def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--briefs", type=int, default=5, help="测试 brief 数量")
    parser.add_argument("--runs", type=int, default=2, help="每个 brief 重复次数")
    args = parser.parse_args()

    client, model = get_client()
    schema_str = build_schema_prompt()
    briefs = BRIEFS[:args.briefs]

    print(f"\n{'='*70}")
    print(f"LLM → NarrativeCode 可靠性实验")
    print(f"briefs={len(briefs)}, runs/brief={args.runs}, model={model}")
    print(f"{'='*70}\n")

    results = []
    for bi, brief in enumerate(briefs):
        for ri in range(args.runs):
            tag = f"[{bi+1}/{len(briefs)} run {ri+1}]"
            print(f"{tag} {brief[:50]}...", end=" ", flush=True)
            r = run_one(client, model, brief, schema_str, ri + 1)
            results.append(r)

            status = "✓" if r["schema_pass"] and r["check_errors"] == 0 and r["compile_pass"] else "✗"
            print(f"{status} schema={'✓' if r['schema_pass'] else '✗'} "
                  f"err={r['check_errors']} warn={r['check_warnings']} "
                  f"compile={'✓' if r['compile_pass'] else '✗'} "
                  f"{r['latency_s']}s"
                  + (f" | {r['error'][:80]}" if r["error"] else ""))

    # 汇总
    n = len(results)
    schema_ok = sum(1 for r in results if r["schema_pass"])
    check_ok = sum(1 for r in results if r["schema_pass"] and r["check_errors"] == 0)
    compile_ok = sum(1 for r in results if r["compile_pass"])
    full_ok = sum(1 for r in results if r["schema_pass"] and r["check_errors"] == 0 and r["compile_pass"])
    avg_lat = sum(r["latency_s"] for r in results) / max(n, 1)

    print(f"\n{'='*70}")
    print(f"汇总 ({n} 次调用)")
    print(f"{'='*70}")
    print(f"  Schema 通过率:   {schema_ok}/{n} = {schema_ok/n*100:.0f}%")
    print(f"  Checker 通过率:  {check_ok}/{n} = {check_ok/n*100:.0f}%")
    print(f"  编译通过率:      {compile_ok}/{n} = {compile_ok/n*100:.0f}%")
    print(f"  全链路通过率:    {full_ok}/{n} = {full_ok/n*100:.0f}%")
    print(f"  平均延迟:        {avg_lat:.1f}s")

    # 错误分类
    err_types = {}
    for r in results:
        if r["error"]:
            kind = r["error"].split(":")[0]
            err_types[kind] = err_types.get(kind, 0) + 1
    if err_types:
        print(f"\n  错误分类:")
        for k, v in sorted(err_types.items(), key=lambda x: -x[1]):
            print(f"    {k}: {v}")

    # 保存
    out = Path(__file__).parent / "llm_experiment_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    main()
