"""对比实验：NarrativeCode checker vs Cinematic Compiler checker。

同一批 brief + 注入式违规，两套检查器分别检测，报 recall / precision / FP / FN。

用法：
    .venv-exp/bin/python3 comparison_experiments/run_comparison.py
"""

from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from narrative_code.schema import (
    Character, Constraint, Location, NarrativeCode, Prop,
    Shot, StateTransition, TransitionType,
)
from narrative_code.checker import check as nc_check
from narrative_code.compiler import compile_to_feed
from comparison_experiments.cinematic_compiler_checker import (
    cinematic_compiler_check,
    CCViolation,
)


# ── 基础 brief（合法代码）─────────────────────────────────────────────

def base_code() -> NarrativeCode:
    return NarrativeCode(
        title="Robot Repair",
        style="Modern urban anime, cel shading, warm lighting",
        characters=[
            Character(id="girl", name="Girl",
                      appearance="a 12-year-old girl with short black hair, red hoodie, blue jeans",
                      costume_invariant=True),
            Character(id="robot", name="Robot",
                      appearance="a small white humanoid robot with blue eyes, scratched metal"),
        ],
        props=[
            Prop(id="screwdriver", name="Screwdriver", description="a small Phillips screwdriver"),
            Prop(id="vase", name="Vase", description="a ceramic vase on the shelf"),
        ],
        locations=[
            Location(id="alley", name="Alley",
                     description="a narrow urban alley, brick walls, dim streetlight, indoor shelter"),
            Location(id="home", name="Home",
                     description="a cozy living room, warm lamp, bookshelves"),
        ],
        shots=[
            Shot(id=1, scene_id="alley", location_id="alley",
                 characters=["girl"], props=[],
                 action="Girl walks into the alley and finds a broken robot against the wall.",
                 duration=5, transition=TransitionType.HARD_CUT,
                 must_preserve=["robot eyes dim", "robot inactive"]),
            Shot(id=2, scene_id="alley", location_id="alley",
                 characters=["girl", "robot"], props=["screwdriver"],
                 action="Girl kneels and repairs the robot chest panel with a screwdriver.",
                 dialogue="别怕，我来修好你。",
                 duration=8, transition=TransitionType.CONTINUOUS),
            Shot(id=3, scene_id="alley", location_id="alley",
                 characters=["robot"], props=[],
                 action="Robot eyes light up bright blue. It stands and looks at the girl.",
                 duration=4, transition=TransitionType.CONTINUOUS,
                 must_preserve=["robot eyes bright blue", "robot standing"]),
            Shot(id=4, scene_id="home", location_id="home",
                 characters=["girl", "robot"], props=[],
                 action="Girl walks home. Robot follows her inside, walking steadily.",
                 duration=6, transition=TransitionType.HARD_CUT),
        ],
        transitions=[
            StateTransition(entity_id="robot", from_state="broken", to_state="repaired",
                            at_shot=3, cause_shot=2),
        ],
        constraints=[
            Constraint(kind="costume_lock", entity_id="girl",
                       rule="Red hoodie and blue jeans must not change"),
        ],
    )


# ── 注入算子 ──────────────────────────────────────────────────────────

INJECTIONS = [
    {
        "name": "dialogue_speed",
        "desc": "对白超语速上限（shot 2: 8s → 上限 32 字，注入 50 字）",
        "category": "speed",
        "apply": lambda c: _inject_dialogue(c, 2, "这是一段非常非常长的台词，远远超过了八秒钟内能念完的字数上限，用来测试语速约束检查器是否能够正确检测到这个问题。"),
    },
    {
        "name": "duration_over",
        "desc": "时长超 H3 上限（shot 3: 4s → 20s）",
        "category": "duration",
        "apply": lambda c: _inject_duration(c, 3, 20),
    },
    {
        "name": "state_cause_order",
        "desc": "因果序反转（cause_shot=4 > at_shot=3）",
        "category": "causal",
        "apply": lambda c: _inject_cause_order(c),
    },
    {
        "name": "continuous_location",
        "desc": "CONTINUOUS 转场但换地点（shot 3 改为 home）",
        "category": "continuity",
        "apply": lambda c: _inject_location_mismatch(c, 3, "home"),
    },
    {
        "name": "first_shot_continuous",
        "desc": "第一镜设为 CONTINUOUS（无前序尾帧）",
        "category": "continuity",
        "apply": lambda c: _inject_first_continuous(c),
    },
    {
        "name": "missing_ref",
        "desc": "引用未定义角色（shot 2 加入 'alien'）",
        "category": "schema",
        "apply": lambda c: _inject_missing_ref(c, 2, "alien"),
    },
    {
        "name": "costume_change",
        "desc": "服装突变（shot 4 must_preserve 加 'green suit'）",
        "category": "costume",
        "apply": lambda c: _inject_costume(c, 4, "Girl now wears a green suit instead of red hoodie"),
    },
    {
        "name": "prop_destroyed_intact",
        "desc": "道具被毁后要求完好（vase destroyed at shot 2, intact at shot 4）",
        "category": "prop_state",
        "apply": lambda c: _inject_prop_state(c),
    },
    {
        "name": "weather_conflict",
        "desc": "天气与锁定地点矛盾（indoor alley 但 prompt 含 rain）",
        "category": "weather",
        "apply": lambda c: _inject_weather(c, 1, "Heavy rain pours down in the alley"),
    },
    {
        "name": "identity_orientation",
        "desc": "身份标记左右反转（scar on left → right）",
        "category": "identity",
        "apply": lambda c: _inject_identity(c),
    },
    {
        "name": "adjacent_same_char_hardcut",
        "desc": "HARD_CUT 相邻同角色（shot 4 与 shot 3 共享 robot）",
        "category": "adjacent",
        "apply": lambda c: c,  # 基础代码已有此情况，是 warning 不是 error
    },
    {
        "name": "transition_missing_shot",
        "desc": "状态转移引用不存在的镜头（at_shot=99）",
        "category": "causal",
        "apply": lambda c: _inject_transition_missing(c),
    },
]


def _inject_dialogue(c, sid, text):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.dialogue = text
    return c

def _inject_duration(c, sid, dur):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.duration = dur
    return c

def _inject_cause_order(c):
    c = c.model_copy(deep=True)
    c.transitions[0].cause_shot = 4  # > at_shot=3
    return c

def _inject_location_mismatch(c, sid, loc):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.location_id = loc
    return c

def _inject_first_continuous(c):
    c = c.model_copy(deep=True)
    c.shots[0].transition = TransitionType.CONTINUOUS
    return c

def _inject_missing_ref(c, sid, char_id):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.characters.append(char_id)
    return c

def _inject_costume(c, sid, fact):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.must_preserve.append(fact)
    return c

def _inject_prop_state(c):
    c = c.model_copy(deep=True)
    # 在 shot 2 打碎 vase，shot 4 要求完好
    c.shots[1].props.append("vase")
    c.shots[1].action += " The vase falls and shatters on the ground."
    c.shots[3].props.append("vase")
    c.shots[3].must_preserve.append("vase is intact and pristine on the shelf")
    return c

def _inject_weather(c, sid, text):
    c = c.model_copy(deep=True)
    for s in c.shots:
        if s.id == sid:
            s.action = text
    return c

def _inject_identity(c):
    c = c.model_copy(deep=True)
    # 给 girl 加身份标记
    c.characters[0].appearance += ", scar on left cheek"
    # shot 4 要求 scar on right
    c.shots[3].must_preserve.append("scar on right cheek visible")
    return c

def _inject_transition_missing(c):
    c = c.model_copy(deep=True)
    c.transitions.append(StateTransition(
        entity_id="robot", from_state="standing", to_state="flying",
        at_shot=99, cause_shot=3))
    return c


# ── 适配器：NarrativeCode → Cinematic Compiler 输入格式 ───────────────

def to_cc_format(code: NarrativeCode):
    """把 NarrativeCode 转成 Cinematic Compiler 检查器需要的 dict 格式。"""
    characters = {}
    for c in code.characters:
        characters[c.id] = {
            "name": c.name,
            "costume": c.appearance if c.costume_invariant else "",
            "identity_markers": [],
        }
        # 提取身份标记
        if "scar on left" in c.appearance.lower():
            characters[c.id]["identity_markers"].append("scar on left cheek")
        if "scar on right" in c.appearance.lower():
            characters[c.id]["identity_markers"].append("scar on right cheek")

    locations = {}
    for l in code.locations:
        weather = ""
        if "indoor" in l.description.lower() or "shelter" in l.description.lower():
            weather = "indoor"
        locations[l.id] = {"name": l.name, "weather": weather}

    props = {}
    for p in code.props:
        props[p.id] = {"name": p.name, "destroyed_at_shot": None}
    # 检测道具被毁
    for s in code.shots:
        for pid in s.props:
            if any(w in s.action.lower() for w in ["shatter", "break", "destroy", "smash"]):
                props[pid]["destroyed_at_shot"] = s.id

    shots = []
    for s in code.shots:
        shots.append({
            "id": s.id,
            "location_id": s.location_id,
            "characters": s.characters,
            "props": s.props,
            "action": s.action,
            "must_preserve": s.must_preserve,
            "costume_change": False,
        })

    # 编译后的 prompt（用我们的编译器生成，模拟 CC 的"编译后文本"）
    pkg = compile_to_feed(code, route="h3")
    compiled_prompts = {}
    required_facts = {}
    for unit in pkg.units:
        for s in unit.shots:
            compiled_prompts[s.id] = unit.prompt_text
            required_facts[s.id] = s.must_preserve

    return shots, characters, locations, props, compiled_prompts, required_facts


# ── 主实验 ────────────────────────────────────────────────────────────

def run():
    print("=" * 70)
    print("对比实验：NarrativeCode checker vs Cinematic Compiler checker")
    print("=" * 70)

    base = base_code()
    results = []

    # 先验证基础代码无错
    base_v = nc_check(base)
    base_errors = [v for v in base_v if v.severity == "error"]
    print(f"\n基础代码: {len(base_errors)} errors, {len(base_v) - len(base_errors)} warnings")
    assert len(base_errors) == 0, f"基础代码有错误: {base_errors}"

    for inj in INJECTIONS:
        name = inj["name"]
        cat = inj["category"]
        print(f"\n{'─' * 60}")
        print(f"注入: {name} ({cat})")
        print(f"  {inj['desc']}")

        try:
            corrupted = inj["apply"](base)
        except Exception as e:
            print(f"  注入失败: {e}")
            results.append({"name": name, "category": cat, "error": str(e)})
            continue

        # NarrativeCode checker
        nc_violations = nc_check(corrupted)
        nc_errors = [v for v in nc_violations if v.severity == "error"]
        nc_warnings = [v for v in nc_violations if v.severity == "warning"]
        nc_detected = len(nc_errors) > 0

        # Cinematic Compiler checker
        try:
            shots, chars, locs, props, prompts, facts = to_cc_format(corrupted)
            cc_violations = cinematic_compiler_check(shots, chars, locs, props, prompts, facts)
            cc_detected = len(cc_violations) > 0
        except Exception as e:
            cc_violations = []
            cc_detected = False
            print(f"  CC 适配失败: {e}")

        # 判定
        # 对于 schema 级错误（missing_ref），Pydantic 会在 model_copy 时就不报错
        # （因为 model_copy 不重新校验），但 nc_check 里的 _check_schema_refs 会抓
        # 对于 adjacent_same_char_hardcut，这是 warning 不是 error，不算"检出"
        is_real_violation = cat != "adjacent"  # adjacent 是 warning，不算真违规

        print(f"  NC checker: {'✓ 检出' if nc_detected else '✗ 未检出'} "
              f"({len(nc_errors)} errors, {len(nc_warnings)} warnings)")
        for v in nc_errors[:3]:
            print(f"    [{v.rule}] shot {v.shot_id}: {v.message[:60]}")

        print(f"  CC checker: {'✓ 检出' if cc_detected else '✗ 未检出'} "
              f"({len(cc_violations)} violations)")
        for v in cc_violations[:3]:
            print(f"    [{v.rule}] shot {v.shot_id}: {v.message[:60]}")

        results.append({
            "name": name,
            "category": cat,
            "is_real_violation": is_real_violation,
            "nc_detected": nc_detected,
            "nc_errors": len(nc_errors),
            "nc_warnings": len(nc_warnings),
            "cc_detected": cc_detected,
            "cc_violations": len(cc_violations),
            "nc_rules": [v.rule for v in nc_errors],
            "cc_rules": [v.rule for v in cc_violations],
        })

    # 汇总
    print(f"\n{'=' * 70}")
    print("汇总")
    print(f"{'=' * 70}")

    real = [r for r in results if r.get("is_real_violation", False)]
    n = len(real)
    nc_tp = sum(1 for r in real if r["nc_detected"])
    cc_tp = sum(1 for r in real if r["cc_detected"])
    nc_fn = n - nc_tp
    cc_fn = n - cc_tp

    print(f"\n真实违规数: {n}")
    print(f"{'检查器':<25} {'检出(TP)':>8} {'漏检(FN)':>8} {'Recall':>8}")
    print(f"{'NarrativeCode (ours)':<25} {nc_tp:>8} {nc_fn:>8} {nc_tp/n*100:>7.0f}%")
    print(f"{'Cinematic Compiler':<25} {cc_tp:>8} {cc_fn:>8} {cc_tp/n*100:>7.0f}%")

    # 分类别
    print(f"\n按类别:")
    cats = sorted(set(r["category"] for r in real))
    print(f"{'类别':<15} {'NC检出':>6} {'CC检出':>6} {'NC规则':<30} {'CC规则'}")
    for cat in cats:
        rs = [r for r in real if r["category"] == cat]
        nc_d = sum(1 for r in rs if r["nc_detected"])
        cc_d = sum(1 for r in rs if r["cc_detected"])
        nc_rules = ", ".join(set(r for rr in rs for r in rr.get("nc_rules", [])))
        cc_rules = ", ".join(set(r for rr in rs for r in rr.get("cc_rules", [])))
        print(f"{cat:<15} {nc_d:>4}/{len(rs)} {cc_d:>4}/{len(rs)} {nc_rules:<30} {cc_rules}")

    # CC 漏检的具体案例
    cc_missed = [r for r in real if not r["cc_detected"]]
    if cc_missed:
        print(f"\nCinematic Compiler 漏检 ({len(cc_missed)} 个):")
        for r in cc_missed:
            print(f"  ✗ {r['name']} ({r['category']})")

    # 保存
    out = Path(__file__).parent / "comparison_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    run()
