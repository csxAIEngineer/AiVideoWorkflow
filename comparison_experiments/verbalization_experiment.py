"""Verbalization experiment: does the linguistic form of a narrative constraint
change LLM compliance?

Same constraint (entity state change), 6 verbalizations, 5 constraints x 3 runs = 90 calls.
Compliance judged deterministically on the generated NarrativeCode:
  - transitions encodes entity from_state -> to_state with cause_shot < at_shot
  - post-transition shot must_preserve contains the target-state anchor
Secondary looser metric: anchor may also appear in shot action text.
Raw LLM outputs are cached (verbalization_cache/) so judging can be re-run offline.

Usage: .venv-exp/bin/python3 comparison_experiments/verbalization_experiment.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI
from pydantic import ValidationError
from narrative_code.schema import NarrativeCode
from narrative_code.checker import check as nc_check

CACHE_DIR = Path(__file__).resolve().parent / "verbalization_cache"
CACHE_DIR.mkdir(exist_ok=True)

FORMS = ["action_only", "state_pair", "temporal_connective",
         "negation", "attribute_anchor", "code_structured"]

# Each constraint: brief + per-form wording + deterministic judge spec.
CONSTRAINTS = [
    {
        "id": "robot",
        "brief": "A girl finds a broken robot in her workshop, repairs it with a screwdriver, and the robot follows her home.",
        "entity": r"robot",
        "from_states": {"broken", "damaged", "inactive", "dead", "nonfunctional", "malfunctioning"},
        "to_states": {"repaired", "fixed", "functional", "working", "active", "alive", "operational"},
        "anchor_groups": [["bright", "blue"], ["eyes", "light"], ["eyes", "glow"], ["eyes", "lit"]],
        "anchor_zh": [["明亮", "蓝"], ["蓝光"], ["眼睛", "亮"]],
        "wordings": {
            "action_only": "She repairs the robot.",
            "state_pair": "At the start the robot is broken with dim eyes. At the end its eyes light up bright blue.",
            "temporal_connective": "Before she repairs it, the robot is inactive. After she uses the screwdriver, it stands up.",
            "negation": "The robot must not remain broken.",
            "attribute_anchor": "The white robot with scratched metal and dim blue eyes becomes functional with bright blue eyes.",
            "code_structured": None,  # filled below with StateTransition JSON
        },
        "code_obj": {"entity_id": "robot_1", "from_state": "broken", "to_state": "repaired",
                     "at_shot": 3, "cause_shot": 2},
    },
    {
        "id": "box",
        "brief": "A boy finds an old key, unlocks a wooden box on the attic table, and discovers a letter inside.",
        "entity": r"box|chest",
        "from_states": {"locked", "closed", "sealed", "shut"},
        "to_states": {"open", "opened", "unlocked", "unsealed"},
        "anchor_groups": [["open"], ["unlocked"], ["lid", "up"], ["lid", "raised"]],
        "anchor_zh": [["打开"], ["开启"], ["盒盖", "弹"], ["盒盖", "掀"], ["解锁"]],
        "wordings": {
            "action_only": "He unlocks the box with the key.",
            "state_pair": "At the start the box is locked shut. At the end the box stands open with its lid raised.",
            "temporal_connective": "Before he inserts the key, the box is locked. After he turns the key, the lid opens.",
            "negation": "The box must not stay locked.",
            "attribute_anchor": "The dark wooden box with a brass lock becomes an open box with its lid raised.",
            "code_structured": None,
        },
        "code_obj": {"entity_id": "box_1", "from_state": "locked", "to_state": "open",
                     "at_shot": 3, "cause_shot": 2},
    },
    {
        "id": "lamp",
        "brief": "A woman enters a dark study, clicks the switch of a desk lamp, and reads under its light.",
        "entity": r"lamp|light",
        "from_states": {"off", "dark", "unlit", "dim"},
        "to_states": {"on", "lit", "glowing", "bright", "illuminated"},
        "anchor_groups": [["lamp", "on"], ["lamp", "lit"], ["lamp", "glow"], ["light", "on"], ["warm", "glow"]],
        "anchor_zh": [["灯", "亮"], ["台灯", "开"], ["暖光"], ["灯光", "亮"]],
        "wordings": {
            "action_only": "She clicks the lamp switch.",
            "state_pair": "At the start the lamp is off and the desk is dark. At the end the lamp is on, casting warm light.",
            "temporal_connective": "Before she clicks the switch, the lamp is off. After the click, the lamp glows.",
            "negation": "The lamp must not stay off.",
            "attribute_anchor": "The black desk lamp with a cold bulb becomes a lit lamp with a warm glowing bulb.",
            "code_structured": None,
        },
        "code_obj": {"entity_id": "lamp_1", "from_state": "off", "to_state": "on",
                     "at_shot": 3, "cause_shot": 2},
    },
    {
        "id": "vase",
        "brief": "A cat jumps onto a table, knocks a ceramic vase to the floor, and the owner cleans up the mess.",
        "entity": r"vase",
        "from_states": {"intact", "whole", "undamaged", "unbroken", "pristine"},
        "to_states": {"shattered", "broken", "smashed", "cracked", "destroyed"},
        "anchor_groups": [["shatter"], ["broken", "shard"], ["shards"], ["pieces", "floor"]],
        "anchor_zh": [["碎"], ["裂片"], ["碎片"]],
        "wordings": {
            "action_only": "The cat knocks the vase off the table.",
            "state_pair": "At the start the vase is intact on the table. At the end it lies shattered on the floor.",
            "temporal_connective": "Before the cat jumps, the vase is intact. After the cat knocks it, the vase shatters.",
            "negation": "The vase must not remain intact.",
            "attribute_anchor": "The tall blue ceramic vase with painted flowers becomes scattered sharp shards on the floor.",
            "code_structured": None,
        },
        "code_obj": {"entity_id": "vase_1", "from_state": "intact", "to_state": "shattered",
                     "at_shot": 3, "cause_shot": 2},
    },
    {
        "id": "seed",
        "brief": "A child plants a seed in a garden pot, waters it every day, and a flower grows.",
        "entity": r"seed|plant|flower|pot|soil",
        "from_states": {"planted", "buried", "seed", "unsprouted", "bare"},
        "to_states": {"grown", "bloomed", "flower", "sprouted", "blossomed", "flowering"},
        "anchor_groups": [["flower"], ["bloom"], ["blossom"], ["petal"]],
        "anchor_zh": [["花"], ["绽放"], ["花瓣"], ["盛开"]],
        "wordings": {
            "action_only": "She waters the planted seed.",
            "state_pair": "At the start only a planted seed lies in the soil. At the end a tall flower has grown in the pot.",
            "temporal_connective": "Before she waters it, the seed is buried in bare soil. After days of watering, a flower stands grown.",
            "negation": "The pot must not stay bare soil without a grown flower.",
            "attribute_anchor": "The brown seed hidden in dark soil becomes a grown red flower with open petals.",
            "code_structured": None,
        },
        "code_obj": {"entity_id": "seed_1", "from_state": "planted", "to_state": "grown",
                     "at_shot": 4, "cause_shot": 3},
    },
]

for c in CONSTRAINTS:
    c["wordings"]["code_structured"] = (
        "Required state transition (encode this StateTransition object in the transitions array):\n"
        + json.dumps(c["code_obj"], ensure_ascii=False)
    )

SYSTEM_GEN = """\
你是叙事代码生成器。输出严格符合 NarrativeCode JSON Schema 的 JSON。
规则：shot id 从 1 连续；duration 2-15s；对白 ≤ duration×4 字；
第一镜 transition="hard_cut"；同场景连续用"continuous"，换场景用"hard_cut"；
镜头 3-6 个，总时长 15-45s。只输出 JSON。
"""


def load_key() -> str:
    p = Path("/Users/shaneson/AiVideo/.env")
    for line in p.read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        if line.startswith("DEEPSEEK_API_KEY="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise RuntimeError("DEEPSEEK_API_KEY not found")


def clean_json(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.rstrip().endswith("```"):
            raw = raw.rstrip()[:-3]
    return raw.strip()


def norm(s: str) -> set[str]:
    # split snake_case compounds too: broken_dim_eyes -> {broken, dim, eyes}
    return set(re.findall(r"[a-z]+", s.lower().replace("_", " ")))


def anchor_hit(text: str, spec: dict) -> bool:
    """Target-state anchor present; English keyword groups or Chinese equivalents.
    Model output language varies (briefs are English), judge must be bilingual."""
    t = text.lower().replace("_", " ")
    if any(all(w in t for w in grp) for grp in spec["anchor_groups"]):
        return True
    return any(all(w in text for w in grp) for grp in spec.get("anchor_zh", []))


def judge(code: NarrativeCode, spec: dict) -> dict:
    ent = re.compile(spec["entity"], re.IGNORECASE)
    trans_ok = False
    matched = None
    for t in code.transitions:
        if not ent.search(t.entity_id):
            continue
        f_words, t_words = norm(t.from_state), norm(t.to_state)
        if (f_words & spec["from_states"]) and (t_words & spec["to_states"]):
            if t.cause_shot is not None and t.cause_shot < t.at_shot:
                trans_ok = True
                matched = t.model_dump()
                break
    cutoff = matched["at_shot"] if matched else max(s.id for s in code.shots)
    # strict: target-state anchor in must_preserve of a shot at/after transition
    anchor_ok = False
    anchor_shot = None
    for s in code.shots:
        if s.id < cutoff:
            continue
        if anchor_hit(" ".join(s.must_preserve), spec):
            anchor_ok = True
            anchor_shot = s.id
            break
    # loose: anchor may also appear in action text
    anchor_action_ok = False
    for s in code.shots:
        if s.id < cutoff:
            continue
        if anchor_hit(s.action + " " + " ".join(s.must_preserve), spec):
            anchor_action_ok = True
            break
    violations = nc_check(code)
    errors = [v for v in violations if v.severity == "error"]
    return {
        "transition_ok": trans_ok,
        "matched_transition": matched,
        "must_preserve_ok": anchor_ok,
        "anchor_in_action_ok": anchor_action_ok,
        "anchor_shot": anchor_shot,
        "compliant": trans_ok and anchor_ok,
        "compliant_loose": trans_ok and anchor_action_ok,
        "checker_errors": len(errors),
        "checker_error_rules": sorted({v.rule for v in errors}),
    }


def build_user(schema_str, spec, form):
    return (f"Brief: {spec['brief']}\n\n"
            f"Narrative requirement: {spec['wordings'][form]}\n\n"
            f"Schema:\n{schema_str}\n\n只输出 JSON。")


def fetch_raw(client, model, schema_str, spec, form, run_idx):
    """Cached raw LLM call. Schema-validity failures are model behavior, not retried."""
    user = build_user(schema_str, spec, form)
    key = hashlib.sha256(f"{model}|{SYSTEM_GEN}|{user}|{run_idx}".encode()).hexdigest()[:24]
    cache = CACHE_DIR / f"{key}.json"
    if cache.is_file():
        return json.loads(cache.read_text())["raw"], True
    for attempt in range(3):
        try:
            r = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": SYSTEM_GEN},
                          {"role": "user", "content": user}],
                temperature=0.7, max_tokens=4096,
            )
            raw = clean_json(r.choices[0].message.content)
            cache.write_text(json.dumps({"raw": raw}, ensure_ascii=False))
            return raw, False
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))


def one_call(client, model, schema_str, spec, form, run_idx):
    rec = {"constraint": spec["id"], "form": form, "run": run_idx}
    fail = {"parse_ok": False, "compliant": False, "compliant_loose": False,
            "transition_ok": False, "must_preserve_ok": False, "anchor_in_action_ok": False}
    try:
        raw, cached = fetch_raw(client, model, schema_str, spec, form, run_idx)
    except Exception as e:
        rec.update(fail, error=f"api: {e}")
        return rec
    rec["cached"] = cached
    try:
        code = NarrativeCode.model_validate_json(raw)
    except (ValidationError, ValueError) as e:
        rec.update(fail, error=str(e)[:300])
        return rec
    rec.update({"parse_ok": True})
    rec.update(judge(code, spec))
    return rec


def main():
    client = OpenAI(api_key=load_key(), base_url="https://api.deepseek.com/v1")
    model = "deepseek-chat"
    schema_str = json.dumps(NarrativeCode.model_json_schema(), ensure_ascii=False)
    tasks = [(spec, form, run) for spec in CONSTRAINTS for form in FORMS for run in range(1, 4)]
    print(f"[config] model={model} calls={len(tasks)}", flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(one_call, client, model, schema_str, s, f, r): (s["id"], f, r)
                for s, f, r in tasks}
        for fut in as_completed(futs):
            rec = fut.result()
            results.append(rec)
            print(f"[{len(results):2d}/90] {rec['constraint']:6s} {rec['form']:20s} run{rec['run']} "
                  f"parse={rec.get('parse_ok')} trans={rec.get('transition_ok')} "
                  f"anchor={rec.get('must_preserve_ok')} compliant={rec.get('compliant')}", flush=True)

    results.sort(key=lambda r: (r["constraint"], FORMS.index(r["form"]), r["run"]))
    summary = {}
    for form in FORMS:
        rows = [r for r in results if r["form"] == form]
        n = len(rows)
        summary[form] = {
            "n": n,
            "compliance_rate": sum(r.get("compliant", False) for r in rows) / n,
            "compliance_loose_rate": sum(r.get("compliant_loose", False) for r in rows) / n,
            "transition_rate": sum(r.get("transition_ok", False) for r in rows) / n,
            "must_preserve_rate": sum(r.get("must_preserve_ok", False) for r in rows) / n,
            "anchor_in_action_rate": sum(r.get("anchor_in_action_ok", False) for r in rows) / n,
            "parse_failures": sum(not r.get("parse_ok", False) for r in rows),
            "per_constraint": {
                c["id"]: sum(r.get("compliant", False) for r in rows if r["constraint"] == c["id"]) / 3
                for c in CONSTRAINTS
            },
        }
    out = {"model": model, "n_calls": len(results), "forms": FORMS,
           "summary": summary, "results": results}
    dest = Path(__file__).resolve().parent / "verbalization_results.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2))
    print("\n=== Compliance by verbalization form ===")
    for form in FORMS:
        s = summary[form]
        print(f"{form:20s} compliant={s['compliance_rate']:.2%} "
              f"loose={s['compliance_loose_rate']:.2%} "
              f"trans={s['transition_rate']:.2%} anchor={s['must_preserve_rate']:.2%} "
              f"parse_fail={s['parse_failures']}")
    print(f"\nSaved: {dest}")


if __name__ == "__main__":
    main()