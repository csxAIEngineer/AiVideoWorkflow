"""最小原型实验：brief → NarrativeCode → compile → check → feed。

用法：
    .venv-exp/bin/python3 narrative_code/experiment.py

不需要 API key（先用手工构造的 NarrativeCode 验证编译器）。
加 --llm 参数后走 LLM 生成代码（需要 .env 里的 QWEN_API_KEY）。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

# 确保能 import 本模块
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from narrative_code.schema import (
    Character, Constraint, Location, NarrativeCode, Prop,
    Shot, StateTransition, TransitionType,
)
from narrative_code.checker import check
from narrative_code.compiler import compile_to_feed


# ── 3 个测试 brief ────────────────────────────────────────────────────

BRIEFS = [
    {
        "name": "robot_repair",
        "text": "A girl finds a broken robot, repairs it, and the robot follows her home.",
        "code": NarrativeCode(
            title="Robot Repair",
            style="Modern Chinese urban anime style, semi-realistic cel shading, warm lighting",
            characters=[
                Character(id="girl", name="Girl",
                          appearance="a 12-year-old Chinese girl with short black hair, wearing a red hoodie and blue jeans"),
                Character(id="robot", name="Robot",
                          appearance="a small white humanoid robot with dim blue eyes, scratched metal surface"),
            ],
            props=[Prop(id="screwdriver", name="Screwdriver", description="a small Phillips screwdriver")],
            locations=[
                Location(id="alley", name="Alley", description="a narrow urban alley with brick walls and dim streetlight"),
                Location(id="home", name="Home", description="a cozy apartment living room with warm lamp light"),
            ],
            shots=[
                Shot(id=1, scene_id="alley", location_id="alley",
                     characters=["girl"], props=[],
                     action="Girl walks into the alley and discovers a broken robot sitting against the wall, eyes dim.",
                     duration=5, transition=TransitionType.HARD_CUT,
                     must_preserve=["robot eyes are dim", "robot is inactive"]),
                Shot(id=2, scene_id="alley", location_id="alley",
                     characters=["girl", "robot"], props=["screwdriver"],
                     action="Girl kneels beside the robot and uses a screwdriver to repair its chest panel.",
                     dialogue="别怕，我来修好你。",
                     duration=8, transition=TransitionType.CONTINUOUS),
                Shot(id=3, scene_id="alley", location_id="alley",
                     characters=["robot"], props=[],
                     action="The robot's eyes light up bright blue. It stands up and looks at the girl.",
                     duration=4, transition=TransitionType.CONTINUOUS,
                     must_preserve=["robot eyes now bright blue", "robot is standing"]),
                Shot(id=4, scene_id="home", location_id="home",
                     characters=["girl", "robot"], props=[],
                     action="Girl walks home through the door. The robot follows her inside, walking steadily.",
                     duration=6, transition=TransitionType.HARD_CUT),
            ],
            transitions=[
                StateTransition(entity_id="robot", from_state="broken", to_state="repaired",
                                at_shot=3, cause_shot=2),
            ],
            constraints=[
                Constraint(kind="costume_lock", entity_id="girl",
                           rule="Girl's red hoodie and blue jeans must not change"),
            ],
        ),
    },
    {
        "name": "key_box",
        "text": "A boy finds a key, unlocks a box, and discovers a letter inside.",
        "code": NarrativeCode(
            title="Key and Box",
            style="Watercolor illustration style, soft pastel tones, gentle lighting",
            characters=[
                Character(id="boy", name="Boy",
                          appearance="a 10-year-old boy with messy brown hair, wearing a green t-shirt and khaki shorts"),
            ],
            props=[
                Prop(id="key", name="Key", description="a small brass key with an ornate bow"),
                Prop(id="box", name="Box", description="a wooden box with a brass lock"),
                Prop(id="letter", name="Letter", description="a folded yellowed letter"),
            ],
            locations=[
                Location(id="garden", name="Garden", description="a sunlit garden with stone path and flower beds"),
                Location(id="desk", name="Desk", description="a wooden desk by a window with afternoon light"),
            ],
            shots=[
                Shot(id=1, scene_id="garden", location_id="garden",
                     characters=["boy"], props=["key"],
                     action="Boy spots a brass key half-buried in the soil beside the stone path. He picks it up.",
                     duration=5, transition=TransitionType.HARD_CUT),
                Shot(id=2, scene_id="desk", location_id="desk",
                     characters=["boy"], props=["key", "box"],
                     action="Boy sits at the desk. He inserts the key into the box's brass lock and turns it. The lid opens.",
                     dialogue="这是什么……",
                     duration=7, transition=TransitionType.HARD_CUT),
                Shot(id=3, scene_id="desk", location_id="desk",
                     characters=["boy"], props=["letter"],
                     action="Boy lifts a folded yellowed letter from the open box. He unfolds it and reads, eyes widening.",
                     duration=6, transition=TransitionType.CONTINUOUS),
            ],
            transitions=[
                StateTransition(entity_id="box", from_state="locked", to_state="open",
                                at_shot=2, cause_shot=1),
            ],
            constraints=[],
        ),
    },
    {
        "name": "lamp_room",
        "text": "A dark lamp is switched on, and the room stays bright.",
        "code": NarrativeCode(
            title="Lamp",
            style="Minimalist interior photography style, clean lines, neutral palette",
            characters=[
                Character(id="woman", name="Woman",
                          appearance="a 30-year-old woman with shoulder-length dark hair, wearing a white blouse"),
            ],
            props=[Prop(id="lamp", name="Lamp", description="a brass desk lamp with a fabric shade")],
            locations=[
                Location(id="room", name="Room", description="a tidy study room with bookshelves and a wooden desk"),
            ],
            shots=[
                Shot(id=1, scene_id="room", location_id="room",
                     characters=["woman"], props=["lamp"],
                     action="The room is dark. Woman reaches for the brass desk lamp and clicks the switch.",
                     duration=4, transition=TransitionType.HARD_CUT,
                     must_preserve=["room is dark", "lamp is off"]),
                Shot(id=2, scene_id="room", location_id="room",
                     characters=["woman"], props=["lamp"],
                     action="The lamp lights up. Warm light fills the room. Woman smiles and sits down to read.",
                     duration=6, transition=TransitionType.CONTINUOUS,
                     must_preserve=["lamp is on", "room is bright"]),
            ],
            transitions=[
                StateTransition(entity_id="lamp", from_state="off", to_state="on",
                                at_shot=2, cause_shot=1),
            ],
            constraints=[],
        ),
    },
]


def run_experiment(use_llm: bool = False):
    print("=" * 70)
    print("NarrativeCode 最小原型实验")
    print("=" * 70)

    results = []
    for brief in BRIEFS:
        name = brief["name"]
        code = brief["code"]
        print(f"\n{'─' * 60}")
        print(f"Brief: {name}")
        print(f"  「{brief['text']}」")
        print(f"  shots={len(code.shots)}, chars={len(code.characters)}, "
              f"transitions={len(code.transitions)}")

        # 1. 确定性检查
        t0 = time.time()
        violations = check(code)
        t_check = time.time() - t0
        errors = [v for v in violations if v.severity == "error"]
        warnings = [v for v in violations if v.severity == "warning"]
        print(f"\n  [CHECK] {len(errors)} errors, {len(warnings)} warnings ({t_check*1000:.1f}ms)")
        for v in violations:
            print(f"    {'✗' if v.severity=='error' else '⚠'} shot {v.shot_id}: [{v.rule}] {v.message}")

        # 2. 确定性编译
        t0 = time.time()
        pkg = compile_to_feed(code, route="h3", max_unit_duration=15.0)
        t_compile = time.time() - t0
        print(f"\n  [COMPILE] {len(pkg.units)} units, total {pkg.total_duration}s ({t_compile*1000:.1f}ms)")
        for u in pkg.units:
            shot_ids = [s.id for s in u.shots]
            print(f"    Unit {u.index}: shots {shot_ids}, {u.duration}s, "
                  f"ref={u.reference_mode.value}, tail_from={u.tail_frame_from}")

        # 3. 输出第一个单元的 prompt
        if pkg.units:
            full = "--full" in sys.argv
            text = pkg.units[0].prompt_text
            if full:
                print(f"\n  [FEED PROMPT] Unit 1 (完整, {len(text)} chars):")
                for line in text.split("\n"):
                    print(f"    {line}")
            else:
                print(f"\n  [FEED PROMPT] Unit 1 (前 500 字, 加 --full 看完整):")
                preview = text[:500]
                for line in preview.split("\n"):
                    print(f"    {line}")
                if len(text) > 500:
                    print(f"    ... ({len(text)} chars total)")

        results.append({
            "name": name,
            "errors": len(errors),
            "warnings": len(warnings),
            "units": len(pkg.units),
            "total_duration": pkg.total_duration,
            "check_ms": round(t_check * 1000, 1),
            "compile_ms": round(t_compile * 1000, 1),
            "pass": len(errors) == 0,
        })

    # 汇总
    print(f"\n{'=' * 70}")
    print("汇总")
    print(f"{'=' * 70}")
    print(f"{'Brief':<20} {'Errors':>6} {'Warn':>5} {'Units':>6} {'Dur(s)':>7} {'Check':>8} {'Compile':>8} {'Pass':>5}")
    for r in results:
        print(f"{r['name']:<20} {r['errors']:>6} {r['warnings']:>5} {r['units']:>6} "
              f"{r['total_duration']:>7.1f} {r['check_ms']:>7.1f}ms {r['compile_ms']:>7.1f}ms "
              f"{'✓' if r['pass'] else '✗':>5}")

    all_pass = all(r["pass"] for r in results)
    print(f"\n{'全部通过 ✓' if all_pass else '存在错误 ✗'}")

    # 保存结果
    out = Path(__file__).parent / "experiment_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")

    return results


if __name__ == "__main__":
    use_llm = "--llm" in sys.argv
    run_experiment(use_llm=use_llm)
