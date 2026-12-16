"""对比实验：MAViS 的 LLM Reviewer vs NarrativeCode 确定性 checker。

MAViS (EACL 2026) 把 18 条剧本硬约束交给 3 个 GPT-4o Reviewer 审。
本实验测：LLM 共识通过后，确定性 checker 还能抓到多少违规？

流程：
1. LLM 生成剧本（模拟 MAViS Scriptwriter）
2. LLM 审（模拟 3 Reviewer 共识）
3. 确定性 checker 检查"审完的剧本"
4. 报：LLM 漏检率

用法：
    NC_PROVIDER=deepseek .venv-exp/bin/python3 comparison_experiments/run_mavis_comparison.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI
from narrative_code.schema import NarrativeCode
from narrative_code.checker import check as nc_check


# ── MAViS 的 18 条硬约束（从 system message 提取）─────────────────────

MAVIS_RULES = """\
你是剧本审查员。以下是必须遵守的硬约束，逐条检查：

1. 每镜只有一个 primary action（禁止链式动作如"开门+看见+眼眶变红"）
2. 字幕/旁白必须在 5 秒内念完（约 ≤20 汉字）
3. 字幕禁用破折号"—"，用省略号"..."替代
4. 人物名只用单名（如"Ethan"），禁止全名（如"Ethan Carter"）
5. 人物名必须与角色定义完全一致，不得缩写
6. 相邻镜头不得出现同一角色（旁白提到不算，只有 Character 字段算）
7. 非相邻镜头允许同角色
8. 不可识别身体部位特写记为 "None"
9. 服装全片不可变
10. 每个有角色的镜头必须有轻动态动作（禁止完全静态）
11. 相邻镜头避免强空间关联（如门外→门内）
12. 不展示具体文字内容（除非特写）
13. 静物特写必须写清背景，禁止虚化
14. ≥10 个镜头
15. 末镜命名为 "Ending"
16. 人物互动要简单（拥抱、牵手），禁止复杂物理交互
17. 每镜约 5 秒
18. 角色定义含年龄/族裔/外貌/穿着/特征

对每条规则输出 PASS 或 FAIL + 原因。最后输出总结：ALL_PASS 或 HAS_FAILURES。
"""

SCRIPTWRITER_PROMPT = """\
你是 AI 短剧编剧。根据 brief 写一个逐镜剧本。
格式：每镜包含 Character（角色名或 None）、Action（画面动作）、Subtitle（字幕/旁白）、Duration（秒）。
至少 10 个镜头，末镜命名为 Ending。每镜约 5 秒。
人物名用单名。服装全片不变。相邻镜头不要出现同一角色。
只输出剧本，不要解释。
"""

BRIEFS = [
    "A girl finds a broken robot, repairs it, and the robot follows her home.",
    "A boy finds a key, unlocks a box, and discovers a letter inside.",
    "A cat knocks a vase off a table, and the owner cleans up the mess.",
    "A chef cooks a meal, serves it to a customer, and the customer smiles.",
    "A child plants a seed, waters it, and a flower grows.",
]


# ── LLM 客户端 ────────────────────────────────────────────────────────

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
    key = os.environ.get("TOKE_PLAN_QWEN_API_KEY")
    if key:
        return OpenAI(api_key=key, base_url="https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1"), "qwen3.8-flash"
    raise RuntimeError("No API key found")


def llm_call(client, model, system, user, temperature=0.7):
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system},
                  {"role": "user", "content": user}],
        temperature=temperature,
        max_tokens=4096,
        extra_body={"enable_thinking": False},
    )
    return resp.choices[0].message.content.strip()


# ── 剧本 → NarrativeCode 适配器 ──────────────────────────────────────

def script_to_code(script_text: str, brief: str) -> NarrativeCode | None:
    """把 LLM 生成的自由文本剧本解析成 NarrativeCode。
    用 LLM 做结构化提取（第二次调用）。
    """
    # 简化：直接用正则提取镜头结构
    # 实际论文里应该用 LLM 做结构化，这里先用规则提取测试 checker
    shots = []
    characters_seen = {}
    locations_seen = {}

    # 按镜头分割
    shot_blocks = re.split(r"(?:Shot|镜头|镜)\s*\d+", script_text, flags=re.IGNORECASE)
    if len(shot_blocks) < 2:
        # 尝试按数字编号分割
        shot_blocks = re.split(r"\n\s*\d+[\.\)]\s*", script_text)

    for i, block in enumerate(shot_blocks[1:], 1):  # 跳过第一段（可能是标题）
        block = block.strip()
        if not block:
            continue

        # 提取角色
        char_match = re.search(r"Character[s]?\s*[:：]\s*(.+?)(?:\n|$)", block, re.IGNORECASE)
        chars = []
        if char_match:
            raw = char_match.group(1).strip()
            if raw.lower() not in ("none", "无", ""):
                for name in re.split(r"[,，、]", raw):
                    name = name.strip()
                    if name:
                        cid = re.sub(r"[^a-zA-Z0-9]", "", name).lower()[:20] or f"char{i}"
                        chars.append(cid)
                        if cid not in characters_seen:
                            characters_seen[cid] = name

        # 提取动作
        action_match = re.search(r"Action\s*[:：]\s*(.+?)(?:\n|$)", block, re.IGNORECASE)
        action = action_match.group(1).strip() if action_match else block[:100]

        # 提取字幕
        sub_match = re.search(r"(?:Subtitle|Voice|旁白|字幕)\s*[:：]\s*(.+?)(?:\n|$)", block, re.IGNORECASE)
        dialogue = sub_match.group(1).strip() if sub_match else ""

        # 提取时长
        dur_match = re.search(r"(?:Duration|时长)\s*[:：]\s*(\d+)", block, re.IGNORECASE)
        duration = float(dur_match.group(1)) if dur_match else 5.0

        # 地点
        loc_id = "loc1"
        if loc_id not in locations_seen:
            locations_seen[loc_id] = "Scene"

        shots.append({
            "id": i,
            "scene_id": loc_id,
            "location_id": loc_id,
            "characters": chars,
            "props": [],
            "action": action,
            "dialogue": dialogue,
            "duration": min(duration, 15),
            "transition": "hard_cut" if i == 1 else "continuous",
            "must_preserve": [],
        })

    if not shots:
        return None

    from narrative_code.schema import Character, Location, Shot, TransitionType
    try:
        code = NarrativeCode(
            title=brief[:30],
            style="Anime style, cel shading",
            characters=[Character(id=cid, name=name, appearance=f"a person named {name}")
                        for cid, name in characters_seen.items()] or
                       [Character(id="protagonist", name="Protagonist", appearance="a young person")],
            locations=[Location(id=lid, name=name) for lid, name in locations_seen.items()],
            shots=[Shot(**s) for s in shots],
        )
        return code
    except Exception:
        return None


# ── 主实验 ────────────────────────────────────────────────────────────

def run():
    client, model = get_client()
    print(f"[config] model={model}")
    print("=" * 70)
    print("MAViS 对比：LLM Reviewer 共识后，确定性 checker 还能抓到多少违规？")
    print("=" * 70)

    results = []

    for bi, brief in enumerate(BRIEFS):
        print(f"\n{'─' * 60}")
        print(f"[{bi+1}/{len(BRIEFS)}] {brief[:50]}")

        # Step 1: LLM 生成剧本
        t0 = time.time()
        script = llm_call(client, model, SCRIPTWRITER_PROMPT, f"Brief: {brief}")
        t_gen = time.time() - t0
        print(f"  生成剧本: {len(script)} chars, {t_gen:.1f}s")

        # Step 2: LLM 审（模拟 3 Reviewer 共识）
        t0 = time.time()
        review = llm_call(client, model, MAVIS_RULES,
                          f"审查以下剧本：\n\n{script}", temperature=0.3)
        t_review = time.time() - t0
        llm_pass = "ALL_PASS" in review.upper()
        print(f"  LLM 审查: {'ALL_PASS' if llm_pass else 'HAS_FAILURES'}, {t_review:.1f}s")

        # 提取 LLM 报的 FAIL 数
        fail_count = len(re.findall(r"\bFAIL\b", review, re.IGNORECASE))
        print(f"  LLM 报 FAIL: {fail_count} 条")

        # Step 3: 确定性 checker
        code = script_to_code(script, brief)
        if code is None:
            print(f"  ⚠ 无法解析为 NarrativeCode，跳过")
            results.append({"brief": brief[:50], "parse_ok": False})
            continue

        violations = nc_check(code)
        errors = [v for v in violations if v.severity == "error"]
        warnings = [v for v in violations if v.severity == "warning"]
        print(f"  NC checker: {len(errors)} errors, {len(warnings)} warnings")
        for v in errors[:5]:
            print(f"    ✗ [{v.rule}] shot {v.shot_id}: {v.message[:60]}")

        # 核心读数
        llm_missed = len(errors)  # LLM 说 PASS 但 checker 抓到的
        results.append({
            "brief": brief[:50],
            "parse_ok": True,
            "llm_pass": llm_pass,
            "llm_fail_count": fail_count,
            "nc_errors": len(errors),
            "nc_warnings": len(warnings),
            "nc_rules": [v.rule for v in errors],
            "shots": len(code.shots),
            "t_gen": round(t_gen, 1),
            "t_review": round(t_review, 1),
        })

    # 汇总
    print(f"\n{'=' * 70}")
    print("汇总")
    print(f"{'=' * 70}")
    parsed = [r for r in results if r.get("parse_ok")]
    n = len(parsed)
    if n == 0:
        print("无有效结果")
        return

    llm_all_pass = sum(1 for r in parsed if r["llm_pass"])
    nc_has_errors = sum(1 for r in parsed if r["nc_errors"] > 0)
    llm_pass_but_nc_fail = sum(1 for r in parsed if r["llm_pass"] and r["nc_errors"] > 0)
    total_nc_errors = sum(r["nc_errors"] for r in parsed)

    print(f"  有效样本: {n}")
    print(f"  LLM 判 ALL_PASS: {llm_all_pass}/{n}")
    print(f"  NC 有 error: {nc_has_errors}/{n}")
    print(f"  LLM 说 PASS 但 NC 抓到错误: {llm_pass_but_nc_fail}/{n}")
    print(f"  NC 总 error 数: {total_nc_errors}")
    print(f"  平均每个剧本 NC error: {total_nc_errors/n:.1f}")

    # 按规则统计
    rule_counts = {}
    for r in parsed:
        for rule in r.get("nc_rules", []):
            rule_counts[rule] = rule_counts.get(rule, 0) + 1
    if rule_counts:
        print(f"\n  NC 抓到的违规类型:")
        for rule, cnt in sorted(rule_counts.items(), key=lambda x: -x[1]):
            print(f"    {rule}: {cnt}")

    out = Path(__file__).parent / "mavis_comparison_results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    run()
