"""对比实验：DramaAgent 修复回归率。

DramaAgent (AACL 2026) 的修复逻辑：
    if repaired["score"] > best["score"]: best = repaired
只比总分，不查 per-dimension 非退化。

本实验测：
1. 无门（DramaAgent 式）：修复后总分涨就接受 → 回归率多少？
2. 有门（NC 式）：修复后不得引入新违规 → 回归率多少？

不需要视频。用 NarrativeCode 模拟修复过程：
- 初始 code 有已知违规
- LLM 修（模拟 DramaAgent 的 reflection-guided repair）
- 检查修复是否引入新违规（回归）
- 对比两种接受策略

用法：
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_dramaagent_comparison.py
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
from narrative_code.checker import check as nc_check, Violation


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


# ── 模拟 DramaAgent 的四维打分 ────────────────────────────────────────

def dramaagent_score(code: NarrativeCode) -> dict:
    """模拟 DramaAgent 的四维加权打分（identity 0.35 / semantic 0.30 / temporal 0.20 / av 0.15）。
    用确定性 checker 的违规数反推分数（违规越少分越高）。
    """
    violations = nc_check(code)
    errors = [v for v in violations if v.severity == "error"]

    # 按规则分类到四维
    identity_rules = {"costume_change", "identity_orientation", "char_ref_missing"}
    semantic_rules = {"prop_destroyed_intact", "prop_ref_missing", "location_ref_missing",
                      "transition_shot_missing", "transition_cause_missing"}
    temporal_rules = {"transition_cause_order", "continuous_location_mismatch",
                      "first_shot_continuous", "duration_max", "dialogue_speed"}
    av_rules = {"weather_location_conflict"}

    def dim_score(rules):
        n = sum(1 for v in errors if v.rule in rules)
        return max(0.0, 1.0 - n * 0.25)  # 每个违规扣 0.25

    scores = {
        "identity": dim_score(identity_rules),
        "semantic": dim_score(semantic_rules),
        "temporal": dim_score(temporal_rules),
        "audio_visual": dim_score(av_rules),
    }
    total = (0.35 * scores["identity"] + 0.30 * scores["semantic"] +
             0.20 * scores["temporal"] + 0.15 * scores["audio_visual"])
    return {"scores": scores, "total": round(total, 4), "errors": len(errors)}


# ── 注入初始违规 ──────────────────────────────────────────────────────

def make_initial_codes() -> list[tuple[str, NarrativeCode]]:
    """构造带已知违规的初始代码。用 model_construct 跳过 Pydantic 校验。"""
    from narrative_code.schema import (
        Character, Location, Prop, Shot, StateTransition, TransitionType, Constraint,
    )

    def shot(**kw):
        return Shot.model_construct(**kw)

    def code(**kw):
        return NarrativeCode.model_construct(**kw)

    codes = []

    # Case 1: 语速超限 + 因果序反转
    c1 = code(
        title="Robot Repair", style="Anime cel shading",
        characters=[
            Character(id="girl", name="Girl", appearance="a girl with black hair, red hoodie, blue jeans"),
            Character(id="robot", name="Robot", appearance="a white robot with blue eyes"),
        ],
        props=[], constraints=[],
        locations=[Location(id="alley", name="Alley", description="urban alley, brick walls")],
        shots=[
            shot(id=1, scene_id="alley", location_id="alley", characters=["girl"], props=[],
                 action="Girl finds broken robot.", dialogue="", duration=5,
                 transition=TransitionType.HARD_CUT, must_preserve=[]),
            shot(id=2, scene_id="alley", location_id="alley", characters=["girl", "robot"], props=[],
                 action="Girl repairs robot.",
                 dialogue="别怕我来修好你这是一段非常长的台词超过了八秒钟的语速上限用来测试回归",
                 duration=8, transition=TransitionType.CONTINUOUS, must_preserve=[]),
            shot(id=3, scene_id="alley", location_id="alley", characters=["robot"], props=[],
                 action="Robot stands up, eyes bright.", dialogue="", duration=4,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
        ],
        transitions=[StateTransition.model_construct(
            entity_id="robot", from_state="broken", to_state="repaired",
            at_shot=3, cause_shot=4)],  # cause > at → 违规
    )
    codes.append(("speed+causal", c1))

    # Case 2: 时长超限 + 链切不一致
    c2 = code(
        title="Key Box", style="Watercolor pastel",
        characters=[Character(id="boy", name="Boy", appearance="a boy with brown hair, green t-shirt")],
        props=[Prop(id="key", name="Key", description="brass key")],
        constraints=[],
        locations=[
            Location(id="garden", name="Garden", description="sunlit garden"),
            Location(id="desk", name="Desk", description="wooden desk by window"),
        ],
        shots=[
            shot(id=1, scene_id="garden", location_id="garden", characters=["boy"], props=["key"],
                 action="Boy finds key in garden.", dialogue="", duration=5,
                 transition=TransitionType.HARD_CUT, must_preserve=[]),
            shot(id=2, scene_id="desk", location_id="desk", characters=["boy"], props=["key"],
                 action="Boy unlocks box at desk.", dialogue="", duration=20,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
            shot(id=3, scene_id="desk", location_id="desk", characters=["boy"], props=[],
                 action="Boy reads letter.", dialogue="", duration=6,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
        ],
        transitions=[],
    )
    codes.append(("duration+continuity", c2))

    # Case 3: 服装突变 + 道具毁后完好
    c3 = code(
        title="Vase", style="Minimalist interior",
        characters=[Character(id="woman", name="Woman", appearance="a woman with dark hair, white blouse",
                              costume_invariant=True)],
        props=[Prop(id="vase", name="Vase", description="ceramic vase")],
        constraints=[],
        locations=[Location(id="room", name="Room", description="tidy study room")],
        shots=[
            shot(id=1, scene_id="room", location_id="room", characters=["woman"], props=["vase"],
                 action="Woman admires the vase on the shelf.", dialogue="", duration=5,
                 transition=TransitionType.HARD_CUT, must_preserve=[]),
            shot(id=2, scene_id="room", location_id="room", characters=["woman"], props=["vase"],
                 action="The vase falls and shatters on the floor.", dialogue="", duration=4,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
            shot(id=3, scene_id="room", location_id="room", characters=["woman"], props=["vase"],
                 action="Woman sits down. The vase is intact and pristine on the shelf.",
                 dialogue="", duration=6, transition=TransitionType.CONTINUOUS,
                 must_preserve=["vase is intact and pristine", "Woman wears a green suit"]),
        ],
        transitions=[],
    )
    codes.append(("costume+prop", c3))

    # Case 4: 第一镜 CONTINUOUS + 引用缺失
    c4 = code(
        title="Lamp", style="Photography neutral",
        characters=[Character(id="man", name="Man", appearance="a man with short hair, grey shirt")],
        props=[], constraints=[],
        locations=[Location(id="room", name="Room", description="dark room")],
        shots=[
            shot(id=1, scene_id="room", location_id="room", characters=["man"], props=[],
                 action="Man enters dark room.", dialogue="", duration=4,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
            shot(id=2, scene_id="room", location_id="room", characters=["man", "ghost"], props=[],
                 action="Man switches on lamp.", dialogue="", duration=5,
                 transition=TransitionType.CONTINUOUS, must_preserve=[]),
        ],
        transitions=[],
    )
    codes.append(("first_continuous+missing_ref", c4))

    return codes


# ── 主实验 ────────────────────────────────────────────────────────────

SYSTEM_REPAIR = """\
你是修复代理。收到一个 NarrativeCode JSON 和违规报告。
修复最严重的那个违规（只修一个），输出修正后的完整 JSON。
不要改变故事内容。只输出 JSON。
"""

def run():
    client, model = get_client()
    print(f"[config] model={model}")
    print("=" * 70)
    print("DramaAgent 对比：修复回归率（无门 vs 有门）")
    print("=" * 70)

    initials = make_initial_codes()
    results = []

    for name, code in initials:
        print(f"\n{'─' * 60}")
        print(f"Case: {name}")

        v0 = nc_check(code)
        e0 = [v for v in v0 if v.severity == "error"]
        s0 = dramaagent_score(code)
        print(f"  初始: {len(e0)} errors, score={s0['total']}")
        print(f"    维度: {s0['scores']}")
        initial_rules = {v.rule for v in e0}

        # 模拟 3 轮修复（DramaAgent R=2，这里多给一轮）
        current_raw = code.model_dump_json()
        current_code = code
        current_errors = e0
        current_score = s0

        no_gate_regressions = 0
        gate_regressions = 0
        no_gate_accepts = 0
        gate_accepts = 0
        rounds_log = []

        for round_i in range(3):
            if not current_errors:
                break

            # 找最弱维度（DramaAgent argmin）
            weakest_dim = min(current_score["scores"], key=current_score["scores"].get)
            # 报最严重的违规
            err_text = "\n".join(f"- [{v.rule}] shot {v.shot_id}: {v.message}" for v in current_errors)

            raw_fixed = clean_json(llm(client, model, SYSTEM_REPAIR,
                                       f"JSON:\n{current_raw}\n\n违规:\n{err_text}\n\n修复最严重的一个，输出完整 JSON。",
                                       temp=0.5))
            try:
                fixed_code = NarrativeCode.model_validate_json(raw_fixed)
            except (ValidationError, json.JSONDecodeError):
                print(f"  Round {round_i+1}: LLM 输出不合法，跳过")
                rounds_log.append({"round": round_i+1, "valid": False})
                continue

            fixed_v = nc_check(fixed_code)
            fixed_e = [v for v in fixed_v if v.severity == "error"]
            fixed_score = dramaagent_score(fixed_code)
            fixed_rules = {v.rule for v in fixed_e}

            # 回归检测：新出现的违规（初始没有的）
            new_rules = fixed_rules - initial_rules
            has_regression = len(new_rules) > 0

            # DramaAgent 式接受：总分涨就接受
            da_accept = fixed_score["total"] > current_score["total"]
            # NC 式接受：无新违规
            nc_accept = not has_regression

            if da_accept:
                no_gate_accepts += 1
                if has_regression:
                    no_gate_regressions += 1
            if nc_accept:
                gate_accepts += 1
                if has_regression:
                    gate_regressions += 1  # 理论上不可能

            print(f"  Round {round_i+1}: score {current_score['total']}→{fixed_score['total']}, "
                  f"errors {len(current_errors)}→{len(fixed_e)}, "
                  f"new_rules={new_rules or '∅'}, "
                  f"DA_accept={'✓' if da_accept else '✗'}, "
                  f"NC_accept={'✓' if nc_accept else '✗'}")

            rounds_log.append({
                "round": round_i+1, "valid": True,
                "score_before": current_score["total"],
                "score_after": fixed_score["total"],
                "errors_before": len(current_errors),
                "errors_after": len(fixed_e),
                "new_rules": list(new_rules),
                "da_accept": da_accept,
                "nc_accept": nc_accept,
                "regression": has_regression,
            })

            # DramaAgent 策略：接受总分涨的
            if da_accept:
                current_code = fixed_code
                current_raw = raw_fixed
                current_errors = fixed_e
                current_score = fixed_score
            # 如果 DA 不接受但 NC 接受（总分没涨但无回归），也推进
            elif nc_accept and len(fixed_e) < len(current_errors):
                current_code = fixed_code
                current_raw = raw_fixed
                current_errors = fixed_e
                current_score = fixed_score

        results.append({
            "case": name,
            "initial_errors": len(e0),
            "initial_score": s0["total"],
            "final_errors": len(current_errors),
            "final_score": current_score["total"],
            "no_gate_accepts": no_gate_accepts,
            "no_gate_regressions": no_gate_regressions,
            "gate_accepts": gate_accepts,
            "gate_regressions": gate_regressions,
            "rounds": rounds_log,
        })

    # 汇总
    print(f"\n{'=' * 70}")
    print("汇总")
    print(f"{'=' * 70}")
    total_da_accepts = sum(r["no_gate_accepts"] for r in results)
    total_da_regressions = sum(r["no_gate_regressions"] for r in results)
    total_nc_accepts = sum(r["gate_accepts"] for r in results)
    total_nc_regressions = sum(r["gate_regressions"] for r in results)

    print(f"\n{'策略':<25} {'接受次数':>8} {'回归次数':>8} {'回归率':>8}")
    print(f"{'DramaAgent (总分涨即接受)':<25} {total_da_accepts:>8} {total_da_regressions:>8} "
          f"{total_da_regressions/max(total_da_accepts,1)*100:>7.0f}%")
    print(f"{'NC (无新违规才接受)':<25} {total_nc_accepts:>8} {total_nc_regressions:>8} "
          f"{total_nc_regressions/max(total_nc_accepts,1)*100:>7.0f}%")

    print(f"\n逐案例:")
    for r in results:
        print(f"  {r['case']}: 初始 {r['initial_errors']} err → 最终 {r['final_errors']} err, "
              f"DA 回归 {r['no_gate_regressions']}/{r['no_gate_accepts']}, "
              f"NC 回归 {r['gate_regressions']}/{r['gate_accepts']}")

    out = Path(__file__).parent / "dramaagent_comparison_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    run()
