"""帕累托前沿实验：叙事约束强度 vs 生成多样性。

命题：约束越强，合规率越高，但同一 brief 的多次生成越同质化。
自变量：L0(无约束) / L1(结构) / L2(+连续性) / L3(+全部 checker 规则)。
因变量：checker 合规率、结构熵、语义距离(SequenceMatcher)、角色 Jaccard、事实覆盖率。

用法：.venv-exp/bin/python3 comparison_experiments/pareto_experiment.py
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from openai import OpenAI
from pydantic import ValidationError

from narrative_code.schema import NarrativeCode
from narrative_code.checker import check
from narrative_code.compiler import compile_to_feed
from narrative_code.llm_experiment import BRIEFS, load_env

RUNS = 5
LEVELS = ["L0", "L1", "L2", "L3"]

BASE_RULES = """\
你是一个叙事代码生成器。给定一句话故事 brief，输出一个 NarrativeCode JSON 对象。
只输出 JSON，不要输出任何解释、markdown 标记或代码块。
JSON 顶层字段：title(str), style(str, 英文画风锁定句), characters(list), props(list), locations(list), shots(list), transitions(list), constraints(list)。
character: {id, name, appearance(英文外貌描述), voice, costume_invariant(bool)}
prop: {id, name, description}; location: {id, name, description}
shot: {id(int), scene_id, location_id, characters(id列表), props(id列表), action(画面动作描述), dialogue(对白,可为空串), duration(秒,float), transition("continuous"|"hard_cut"|"dissolve"), must_preserve(该镜头必须可见的事实字符串列表)}
transition(状态转移): {entity_id, from_state, to_state, at_shot, cause_shot}
constraint: {kind, entity_id, shots(镜头id列表), rule}
"""

CONSTRAINTS = {
    "L0": [],
    "L1": [
        "镜头数必须在 3-6 个之间。",
        "每个 shot 的 duration 必须在 2-15 秒之间。",
        "第一镜的 transition 必须是 \"hard_cut\"。",
        "shot id 从 1 开始连续递增；所有引用的角色/道具/地点 id 必须已在对应列表中定义；id 只用英文字母数字下划线。",
    ],
    "L2": [
        "transition 为 \"continuous\" 的镜头必须与上一镜同 location_id（同场景连续动作）；换场景用 \"hard_cut\"。",
        "状态转移 transitions 中 cause_shot 必须 < at_shot，且两个镜头都必须存在；from_state 与 to_state 不能相同。",
        "角色服装全片不变：costume_invariant=true 的角色，后续镜头的 action/must_preserve 不得出现与其 appearance 矛盾的服装颜色或款式。",
    ],
    "L3": [
        "对白字数 ≤ duration × 4（约 4 字/秒），超限就删减对白或加长 duration。",
        "相邻镜头若用 hard_cut/dissolve 转场，不得共享同一角色 id（continuous 豁免）。",
        "道具被破坏（break/shatter/smash 等）后，后续镜头不得再要求它 intact/undamaged/完好。",
        "天气全片一致：不要在后续镜头改变已建立的天气。",
        "角色身份标记（appearance 里的显著特征）在各镜头保持一致，不要改写。",
        "must_preserve 列出该镜头画面里必须可见的关键事实（角色外貌、道具状态、地点特征）。",
    ],
}


def system_prompt(level: str) -> str:
    rules = []
    for lv in LEVELS[: LEVELS.index(level) + 1]:
        rules += CONSTRAINTS[lv]
    if not rules:
        return BASE_RULES + "\n没有任何额外约束，自由创作。\n"
    listed = "\n".join(f"{i+1}. {r}" for i, r in enumerate(rules))
    return BASE_RULES + f"\n必须严格遵守以下约束清单：\n{listed}\n"


SCHEMA_STR = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)


def user_prompt(brief: str, level: str) -> str:
    p = f"Brief: {brief}\n\n请根据以上 brief 生成 NarrativeCode JSON。只输出 JSON 对象。"
    if level != "L0":
        p += f"\n\n参考 JSON Schema：\n{SCHEMA_STR}"
    return p


def extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object found")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError("unbalanced JSON")


def run_one(client, model, brief_idx: int, level: str, run_id: int) -> dict:
    brief = BRIEFS[brief_idx]
    rec = {"brief_idx": brief_idx, "level": level, "run": run_id,
           "schema_pass": False, "check_pass": False, "errors": -1,
           "warnings": -1, "fact_coverage": None, "code": None, "error": None}
    for attempt in range(3):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system_prompt(level)},
                          {"role": "user", "content": user_prompt(brief, level)}],
                temperature=1.0,
                max_tokens=4096,
            )
            raw = resp.choices[0].message.content or ""
            data = extract_json(raw)
            code = NarrativeCode.model_validate(data)
            rec["schema_pass"] = True
            rec["code"] = data
            violations = check(code)
            errs = [v for v in violations if v.severity == "error"]
            warns = [v for v in violations if v.severity == "warning"]
            rec["errors"] = len(errs)
            rec["warnings"] = len(warns)
            rec["check_pass"] = len(errs) == 0
            rec["violation_rules"] = sorted({v.rule for v in violations})
            # 事实覆盖率：编译器传播后每镜 must_preserve 非空的比例
            pkg = compile_to_feed(code)
            shots = [s for u in pkg.units for s in u.shots]
            rec["fact_coverage"] = (sum(1 for s in shots if s.must_preserve) / len(shots)) if shots else 0.0
            rec["facts_total"] = sum(len(s.must_preserve) for s in shots)
            return rec
        except ValidationError as e:
            rec["error"] = f"schema: {str(e)[:300]}"
            rec["raw_json"] = data  # 保留原始 JSON 供离线敏感性分析
            return rec  # schema 失败是真实结果，不重试
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            time.sleep(2 * (attempt + 1))
    return rec


# ── 多样性指标 ────────────────────────────────────────────────────────

def entropy(counter: Counter) -> float:
    total = sum(counter.values())
    if total == 0:
        return 0.0
    return -sum((c / total) * math.log2(c / total) for c in counter.values() if c)


def structural_diversity(codes: list[dict]) -> dict:
    n_shots, durations, transitions = Counter(), Counter(), Counter()
    for c in codes:
        shots = c.get("shots", [])
        n_shots[len(shots)] += 1
        for s in shots:
            durations[round(float(s.get("duration", 0)))] += 1
            transitions[s.get("transition", "?")] += 1
    h_n, h_d, h_t = entropy(n_shots), entropy(durations), entropy(transitions)
    return {"entropy_shots": h_n, "entropy_duration": h_d,
            "entropy_transition": h_t, "structural_entropy_mean": (h_n + h_d + h_t) / 3}


def semantic_distance(codes: list[dict]) -> float | None:
    texts = [" ".join(s.get("action", "") for s in c.get("shots", [])) for c in codes]
    texts = [t for t in texts if t.strip()]
    if len(texts) < 2:
        return None
    dists = [1 - SequenceMatcher(None, a, b).ratio() for a, b in combinations(texts, 2)]
    return sum(dists) / len(dists)


def char_jaccard(codes: list[dict]) -> float | None:
    sets = []
    for c in codes:
        toks = set()
        for ch in c.get("characters", []):
            toks.add(ch.get("name", "").lower())
            toks.update(re.findall(r"[a-z]+", ch.get("appearance", "").lower()))
        sets.append(toks)
    pairs = [(a, b) for a, b in combinations(sets, 2) if a or b]
    if not pairs:
        return None
    ds = [1 - len(a & b) / len(a | b) for a, b in pairs]
    return sum(ds) / len(ds)


def main():
    load_env()
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY not found")
    client = OpenAI(api_key=key, base_url="https://api.deepseek.com/v1")
    model = "deepseek-chat"
    print(f"[config] model={model}, briefs={len(BRIEFS)}, levels={LEVELS}, runs={RUNS}, "
          f"total={len(BRIEFS)*len(LEVELS)*RUNS}")

    tasks = [(b, lv, r) for b in range(len(BRIEFS)) for lv in LEVELS for r in range(RUNS)]
    records = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(run_one, client, model, b, lv, r): (b, lv, r) for b, lv, r in tasks}
        done = 0
        for f in as_completed(futs):
            rec = f.result()
            records.append(rec)
            done += 1
            if done % 20 == 0 or done == len(tasks):
                print(f"[progress] {done}/{len(tasks)} elapsed={time.time()-t0:.0f}s", flush=True)

    # ── 汇总 ──
    summary = {}
    for lv in LEVELS:
        recs = [r for r in records if r["level"] == lv]
        valid = [r for r in recs if r["schema_pass"] and r["code"]]
        per_brief_struct, per_brief_sem, per_brief_jac = [], [], []
        for b in range(len(BRIEFS)):
            codes = [r["code"] for r in valid if r["brief_idx"] == b]
            if len(codes) >= 2:
                per_brief_struct.append(structural_diversity(codes)["structural_entropy_mean"])
                sd = semantic_distance(codes)
                cj = char_jaccard(codes)
                if sd is not None:
                    per_brief_sem.append(sd)
                if cj is not None:
                    per_brief_jac.append(cj)
        covs = [r["fact_coverage"] for r in valid if r["fact_coverage"] is not None]
        summary[lv] = {
            "n_calls": len(recs),
            "schema_pass_rate": sum(r["schema_pass"] for r in recs) / len(recs),
            "compliance_rate": sum(r["check_pass"] for r in recs) / len(recs),
            "compliance_rate_valid_only": (sum(r["check_pass"] for r in valid) / len(valid)) if valid else None,
            "mean_errors": sum(r["errors"] for r in valid) / len(valid) if valid else None,
            "structural_entropy": sum(per_brief_struct) / len(per_brief_struct) if per_brief_struct else None,
            "semantic_distance": sum(per_brief_sem) / len(per_brief_sem) if per_brief_sem else None,
            "char_jaccard_distance": sum(per_brief_jac) / len(per_brief_jac) if per_brief_jac else None,
            "fact_coverage": sum(covs) / len(covs) if covs else None,
        }

    out = {"config": {"model": model, "runs_per_cell": RUNS, "levels": LEVELS,
                      "n_briefs": len(BRIEFS), "temperature": 1.0,
                      "elapsed_sec": round(time.time() - t0, 1)},
           "summary": summary, "records": records}
    out_path = Path(__file__).resolve().parent / "pareto_results.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2))

    print("\n===== 帕累托实验汇总 =====")
    hdr = f"{'level':<5} {'schema%':>8} {'合规%':>7} {'结构熵':>8} {'语义距离':>9} {'角色Jaccard':>11} {'事实覆盖':>9}"
    print(hdr)
    for lv in LEVELS:
        s = summary[lv]
        fmt = lambda x: f"{x:.3f}" if isinstance(x, float) else "-"
        print(f"{lv:<5} {s['schema_pass_rate']*100:>7.1f}% {s['compliance_rate']*100:>6.1f}% "
              f"{fmt(s['structural_entropy']):>8} {fmt(s['semantic_distance']):>9} "
              f"{fmt(s['char_jaccard_distance']):>11} {fmt(s['fact_coverage']):>9}")
    print(f"\n结果已保存: {out_path}")


if __name__ == "__main__":
    main()