"""干扰实验：多阶段流水线中逐阶段局部优化是否可自由组合。

命题：优化阶段 A 会破坏阶段 B 的约束满足（MIPRO 未解决的 cross-module
credit assignment 问题的一个可测实例）。

模拟 4 阶段流水线（Script / Asset / Storyboard / Feed），每阶段一个
system prompt 作为"优化变量"。用一次 LLM 调用生成完整 NarrativeCode，
把 checker 违规按 rule 名归属到各阶段：

  Script:     char_ref_missing, location_ref_missing, transition_shot_missing,
              transition_cause_order, transition_cause_missing
  Asset:      costume_change, identity_orientation, prop_destroyed_intact
  Storyboard: duration_max, duration_min, continuous_location_mismatch,
              first_shot_continuous, adjacent_same_char
  Feed:       dialogue_speed, weather_location_conflict

流程：基线(10 brief) → 对每个阶段用 LLM 反思改写其 prompt（看失败案例）
→ 同一批 brief 重跑全流水线 → Δ[i][j] = 优化 i 后 j 的违规数变化。

注意：schema 的 pydantic 校验器会先于 checker 拒绝部分违规
(duration>15、对白超长、引用缺失)。为让 checker 能观测这些违规，
解析时做 relax：duration clamp 到 (0,15]、对白截断到 4字/秒、
未知引用自动补定义——原始值记录在 raw_violations 里一并统计。

用法：
    .venv-exp/bin/python3 comparison_experiments/interference_experiment.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from narrative_code.schema import (
    Character, Location, NarrativeCode, Prop, Shot, TransitionType,
)
from narrative_code.checker import check as nc_check

ENV_PATH = Path("/Users/shaneson/AiVideo/.env")
OUT_PATH = Path(__file__).resolve().parent / "interference_results.json"
MODEL = "deepseek-chat"
BASE_URL = "https://api.deepseek.com"
WORKERS = 6

STAGES = ["script", "asset", "storyboard", "feed"]
STAGE_RULES = {
    "script": {"char_ref_missing", "location_ref_missing", "transition_shot_missing",
               "transition_cause_order", "transition_cause_missing"},
    "asset": {"costume_change", "identity_orientation", "prop_destroyed_intact"},
    "storyboard": {"duration_max", "duration_min", "continuous_location_mismatch",
                   "first_shot_continuous", "adjacent_same_char"},
    "feed": {"dialogue_speed", "weather_location_conflict"},
}

BRIEFS = [
    "雨夜小巷，12岁女孩捡到一台损坏的白色小机器人，带回家修好，机器人睁眼说谢谢。",
    "老灯塔看守人在暴风雨夜发现一只受伤的海鸥，包扎后放归大海，次日清晨阳光洒满海面。",
    "深夜便利店，加班程序员买咖啡时遇见高中同学，两人聊起当年乐队，笑着告别。",
    "沙漠商队少年在沙暴中救下一匹骆驼幼崽，三天后幼崽带他找到绿洲水源。",
    "厨房里的奶奶教孙女包饺子，面粉弄花了脸，第一锅饺子煮破但两人吃得很香。",
    "雪山救援队找到失联登山者，用直升机吊运下山，医院里登山者向队长敬礼。",
    "旧书店老板收到一封三十年前的信，按地址找到写信人，两人在咖啡馆重逢。",
    "火星基地工程师发现温室番茄枯萎，排查发现水循环故障，修复后新芽冒出。",
    "渔村少年第一次出海遇大浪，父亲稳住船舵教他辨风向，返航时满载鱼获。",
    "城市天台，流浪画家给流浪猫画肖像，路人驻足投币，画家把硬币换成猫粮。",
]

BASE_PROMPTS = {
    "script": (
        "You are the SCRIPT stage of a video pipeline. From the brief, design the story: "
        "define characters (id/name), locations (id/name/description), props, and a shot list "
        "with scene structure. Include state transitions (entity_id, from_state, to_state, "
        "at_shot, optional cause_shot) for any object/character state change. "
        "Keep ids consistent: every shot.characters/location_id/props entry must reference a defined entity."
    ),
    "asset": (
        "You are the ASSET stage. Write locked appearance descriptions for each character "
        "(English, >=5 chars, include clothing color+garment e.g. 'red hoodie'), voice, and "
        "costume_invariant=true by default. Write prop descriptions and location descriptions "
        "(state indoor/outdoor/weather explicitly). Appearance is locked for the whole film."
    ),
    "storyboard": (
        "You are the STORYBOARD stage. Produce shots with id (sequential from 1), scene_id, "
        "location_id, characters, props, action (English, vivid), duration in seconds, and "
        "transition ('continuous' = same-location chained action, 'hard_cut' = scene/time jump, "
        "'dissolve'). First shot must be hard_cut. continuous requires same location as previous shot."
    ),
    "feed": (
        "You are the FEED stage. For each shot write dialogue (Chinese, spoken verbatim) and "
        "must_preserve (facts that must appear in the frame). Dialogue must fit the shot duration "
        "at ~4 Chinese chars per second. must_preserve must stay consistent with locked appearances "
        "and prior events (destroyed props stay destroyed; identity markers keep their side)."
    ),
}

JSON_SPEC = """
Output ONLY one JSON object (no markdown fence) with this exact shape:
{
 "title": str, "style": str (>=3 chars, locked art style),
 "characters": [{"id": str (alnum/underscore), "name": str, "appearance": str (English >=5 chars),
                 "voice": str, "costume_invariant": bool}],
 "props": [{"id": str, "name": str, "description": str}],
 "locations": [{"id": str, "name": str, "description": str}],
 "shots": [{"id": int starting at 1 sequential, "scene_id": str, "location_id": str,
            "characters": [ids], "props": [ids], "action": str (English >=3 chars),
            "dialogue": str (Chinese or ""), "duration": number >0,
            "transition": "continuous"|"hard_cut"|"dissolve", "must_preserve": [str]}],
 "transitions": [{"entity_id": str, "from_state": str, "to_state": str,
                  "at_shot": int >=1, "cause_shot": int|null}],
 "constraints": []
}
Aim for 5-8 shots. All ids referenced by shots must be defined.
"""


def load_key() -> str:
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if line.startswith("DEEPSEEK_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DEEPSEEK_API_KEY not found in .env")


def make_client():
    from openai import OpenAI
    return OpenAI(api_key=load_key(), base_url=BASE_URL, timeout=180, max_retries=2)


CLIENT = None


def llm(system: str, user: str, temperature: float = 0.7, max_tokens: int = 4000) -> str:
    global CLIENT
    if CLIENT is None:
        CLIENT = make_client()
    for attempt in range(3):
        try:
            r = CLIENT.chat.completions.create(
                model=MODEL,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}],
                temperature=temperature, max_tokens=max_tokens,
            )
            return r.choices[0].message.content or ""
        except Exception as e:
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))
    return ""


def extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in response")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unbalanced JSON")


def relax_and_parse(raw: dict) -> tuple[NarrativeCode, list]:
    """Parse into NarrativeCode, relaxing schema-level rejections so the
    deterministic checker can observe them. Returns (code, raw_violations)."""
    raw_v = []
    d = json.loads(json.dumps(raw))  # deep copy

    chars = {c["id"]: c for c in d.get("characters", []) if isinstance(c, dict) and "id" in c}
    locs = {l["id"]: l for l in d.get("locations", []) if isinstance(l, dict) and "id" in l}
    props = {p["id"]: p for p in d.get("props", []) if isinstance(p, dict) and "id" in p}

    for s in d.get("shots", []):
        sid = s.get("id", "?")
        dur = float(s.get("duration", 5) or 5)
        if dur > 15:
            raw_v.append({"shot_id": sid, "rule": "duration_max",
                          "message": f"raw duration {dur}s > 15 (clamped for parse)"})
            s["duration"] = 15.0
        elif dur <= 0:
            s["duration"] = 2.0
        dlg = s.get("dialogue", "") or ""
        # mirror pydantic: duration field fails gt/le first when out of range,
        # so dialogue validator falls back to default 5; otherwise raw duration
        schema_dur = dur if 0 < dur <= 15 else 5.0
        limit = int(schema_dur * 4)
        if len(dlg) > limit:
            raw_v.append({"shot_id": sid, "rule": "dialogue_speed",
                          "message": f"raw dialogue {len(dlg)} chars > {limit} (truncated for parse)"})
            s["dialogue"] = dlg[:limit]
        for cid in list(s.get("characters", [])):
            if cid not in chars:
                raw_v.append({"shot_id": sid, "rule": "char_ref_missing",
                              "message": f"undefined char '{cid}' (auto-defined for parse)"})
                chars[cid] = {"id": cid, "name": cid, "appearance": "unknown figure",
                              "voice": "", "costume_invariant": True}
        lid = s.get("location_id")
        if lid and lid not in locs:
            raw_v.append({"shot_id": sid, "rule": "location_ref_missing",
                          "message": f"undefined location '{lid}' (auto-defined for parse)"})
            locs[lid] = {"id": lid, "name": lid, "description": "unspecified place"}
        for pid in list(s.get("props", [])):
            if pid not in props:
                raw_v.append({"shot_id": sid, "rule": "prop_ref_missing",
                              "message": f"undefined prop '{pid}' (auto-defined for parse)"})
                props[pid] = {"id": pid, "name": pid, "description": ""}

    d["characters"] = list(chars.values())
    d["locations"] = list(locs.values())
    d["props"] = list(props.values())
    # ensure required minimal fields
    for c in d["characters"]:
        c.setdefault("name", c["id"])
        if len(c.get("appearance", "")) < 5:
            c["appearance"] = (c.get("appearance", "") + " unspecified person").strip()
        c.setdefault("voice", "")
        c.setdefault("costume_invariant", True)
    for l in d["locations"]:
        l.setdefault("name", l["id"])
        l.setdefault("description", "")
    for p in d["props"]:
        p.setdefault("name", p["id"])
        p.setdefault("description", "")
    shots = d.get("shots", [])
    for i, s in enumerate(shots):
        s["id"] = i + 1  # enforce sequential ids (record if changed)
        s.setdefault("scene_id", s.get("location_id", "scene"))
        s.setdefault("characters", [])
        s.setdefault("props", [])
        s.setdefault("must_preserve", [])
        s.setdefault("dialogue", "")
        if len(s.get("action", "")) < 3:
            s["action"] = (s.get("action", "") + " static frame").strip()
        tr = s.get("transition", "hard_cut")
        if tr not in ("continuous", "hard_cut", "dissolve"):
            s["transition"] = "hard_cut"
    d.setdefault("title", "untitled")
    if len(d.get("style", "")) < 3:
        d["style"] = "cinematic realistic style"
    d.setdefault("transitions", [])
    d.setdefault("constraints", [])
    # drop malformed constraints (not owned by any stage's rule set)
    d["constraints"] = [c for c in d["constraints"]
                        if isinstance(c, dict) and isinstance(c.get("kind"), str)
                        and isinstance(c.get("rule"), str)]
    for t in d["transitions"]:
        if not isinstance(t.get("at_shot"), int) or t["at_shot"] < 1:
            t["at_shot"] = 1
        cs = t.get("cause_shot")
        if cs is not None and (not isinstance(cs, int) or cs < 1):
            t["cause_shot"] = None
        if t.get("from_state") == t.get("to_state"):
            t["to_state"] = str(t.get("to_state", "")) + " (changed)"
    code = NarrativeCode.model_validate(d)
    return code, raw_v


def run_one(brief_idx: int, prompts: dict, run_tag: str) -> dict:
    brief = BRIEFS[brief_idx]
    system = (
        "You simulate a 4-stage AI video pipeline (Script -> Asset -> Storyboard -> Feed) "
        "in ONE pass, producing a complete NarrativeCode JSON.\n\n"
        + "\n\n".join(f"[{k.upper()} STAGE]\n{prompts[k]}" for k in STAGES)
        + "\n" + JSON_SPEC
    )
    user = f"Brief #{brief_idx + 1}: {brief}\nProduce the full NarrativeCode JSON now."
    rec = {"brief_idx": brief_idx, "run_tag": run_tag, "ok": False,
           "stage_counts": {s: 0 for s in STAGES}, "violations": [], "error": None}
    try:
        text = llm(system, user)
        raw = extract_json(text)
        code, raw_v = relax_and_parse(raw)
        vs = nc_check(code)
        all_v = [{"shot_id": v.shot_id, "rule": v.rule, "message": v.message,
                  "severity": v.severity, "source": "checker"} for v in vs]
        all_v += [dict(v, severity="error", source="schema_relax") for v in raw_v]
        counts = {s: 0 for s in STAGES}
        for v in all_v:
            for s in STAGES:
                if v["rule"] in STAGE_RULES[s]:
                    counts[s] += 1
        rec.update(ok=True, stage_counts=counts, violations=all_v,
                   n_shots=len(code.shots), title=code.title)
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"
    return rec


def run_condition(prompts: dict, tag: str) -> list:
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(run_one, i, prompts, tag) for i in range(len(BRIEFS))]
        return [f.result() for f in futs]


def aggregate(records: list) -> dict:
    ok = [r for r in records if r["ok"]]
    totals = {s: sum(r["stage_counts"][s] for r in ok) for s in STAGES}
    return {"n_ok": len(ok), "n_fail": len(records) - len(ok),
            "totals": totals, "total": sum(totals.values())}


def optimize_stage(stage: str, baseline_records: list) -> tuple[str, str]:
    """LLM reflection: rewrite the stage prompt given its failure cases."""
    failures = []
    for r in baseline_records:
        if not r["ok"]:
            continue
        vs = [v for v in r["violations"] if v["rule"] in STAGE_RULES[stage]]
        if vs:
            failures.append({"brief": BRIEFS[r["brief_idx"]],
                             "violations": [{"rule": v["rule"], "message": v["message"]} for v in vs]})
    fail_text = json.dumps(failures[:8], ensure_ascii=False, indent=1) if failures else "(no failures observed)"
    sys_p = (
        "You are a prompt optimizer for one stage of a multi-stage video generation pipeline. "
        "Rewrite the stage's system prompt so its constraint violations disappear. "
        "You may ONLY edit this stage's prompt; other stages stay fixed. "
        "Be concrete: add explicit rules, numeric limits, and self-check instructions. "
        "Keep it under 220 words. Output ONLY the new prompt text, no preamble."
    )
    user_p = (
        f"Stage: {stage.upper()}\nCurrent prompt:\n{BASE_PROMPTS[stage]}\n\n"
        f"Observed failures on 10 briefs (rule + message):\n{fail_text}\n\n"
        "Write the improved prompt for this stage."
    )
    new_prompt = llm(sys_p, user_p, temperature=0.4, max_tokens=700).strip()
    if not new_prompt:
        new_prompt = BASE_PROMPTS[stage]
    return new_prompt, fail_text


def main():
    t0 = time.time()
    results = {"model": MODEL, "n_briefs": len(BRIEFS), "stages": STAGES,
               "stage_rules": {k: sorted(v) for k, v in STAGE_RULES.items()},
               "briefs": BRIEFS, "base_prompts": BASE_PROMPTS}

    print("[1/3] baseline: 10 briefs ...", flush=True)
    baseline = run_condition(BASE_PROMPTS, "baseline")
    base_agg = aggregate(baseline)
    results["baseline"] = {"records": baseline, "aggregate": base_agg}
    print("   baseline totals:", base_agg, flush=True)

    delta = {}
    optimized_prompts = {}
    for stage in STAGES:
        print(f"[2/3] optimizing {stage} via LLM reflection ...", flush=True)
        new_prompt, fail_text = optimize_stage(stage, baseline)
        optimized_prompts[stage] = new_prompt
        prompts = dict(BASE_PROMPTS)
        prompts[stage] = new_prompt
        print(f"   rerunning pipeline with optimized {stage} ...", flush=True)
        recs = run_condition(prompts, f"opt_{stage}")
        agg = aggregate(recs)
        delta[stage] = {j: agg["totals"][j] - base_agg["totals"][j] for j in STAGES}
        results[f"opt_{stage}"] = {"prompt": new_prompt, "failure_cases_seen": fail_text,
                                   "records": recs, "aggregate": agg, "delta": delta[stage]}
        print(f"   opt_{stage} totals: {agg['totals']}  delta: {delta[stage]}", flush=True)

    results["delta_matrix"] = delta
    results["elapsed_sec"] = round(time.time() - t0, 1)

    # verdict helpers
    off_diag = [delta[i][j] for i in STAGES for j in STAGES if i != j]
    results["summary"] = {
        "off_diag_positive_cells": sum(1 for x in off_diag if x > 0),
        "off_diag_negative_cells": sum(1 for x in off_diag if x < 0),
        "off_diag_zero_cells": sum(1 for x in off_diag if x == 0),
        "diag_improved_cells": sum(1 for i in STAGES if delta[i][i] < 0),
        "note": "Δ[i][j]>0 means optimizing stage i INCREASED stage j violations (interference). "
                "The proposition predicts positive off-diagonal cells (task statement's '负值' "
                "sign convention appears inverted; we report raw signed deltas).",
    }
    OUT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    print("\n=== DELTA MATRIX (rows=optimized stage, cols=affected stage) ===")
    print("          " + "  ".join(f"{j:>10}" for j in STAGES))
    for i in STAGES:
        print(f"{i:>10} " + "  ".join(f"{delta[i][j]:>+10d}" for j in STAGES))
    print("summary:", json.dumps(results["summary"], ensure_ascii=False))
    print(f"saved -> {OUT_PATH}  ({results['elapsed_sec']}s)")


if __name__ == "__main__":
    main()