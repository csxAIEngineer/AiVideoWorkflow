"""案例 5685c555d477 §10.2 第 4 项：返修文案与机检的标题层级差对齐。

机检 _CONFORMING_HEADING（Agents/workers/script_skeleton.py:33）认 H1～H6 的合规形状
（#{1,6} + EP-SC 场号｜地点时分（起s - 止s））——认形状不认层级（案例 §8 修复）。
旧返修文案（script_skeleton.py:937）却写「须为 ## EP001-SC01｜内·地点·日（0s - 15s）」，
把提示词侧的**推荐层级**（AI/skills/manju-laoli-skill/sd-script-engine/references/
formal-script.md:34 推荐 ##）写成了硬性要求，与机检口径对撞（案例 §8.6 层级差）。

本文件钉住对齐后的口径（只改 :937 文案字符串，判据代码零改动）：
1. 合规形状在 H1～H6 任意层级都不被点名；
2. 坏形状在任意层级仍被点名，且错误文案给出新口径（## 或 # 均可、推荐 ##）；
3. 文案与 _CONFORMING_HEADING 逐层对账：机检放行的不点名，机检拒收的必点名；
4. 提示词/参考示例侧推荐 ## 不变（推荐≠强制，层级差是有意保留的）；
5. Segment 垃圾表的「删掉」分支与混合稿的点名精度不受本次文案改动影响。

运行：.venv-test/bin/python -m pytest tests/test_case_heading_copy.py -o addopts="-p no:cacheprovider" -q
"""

from pathlib import Path

from Agents.workers.script_skeleton import (
    _CONFORMING_HEADING,
    format_script_skeleton,
    script_skeleton,
    script_skeleton_failures,
)

ROOT = Path(__file__).resolve().parents[1]

HEADING_PREFIX = "场次标题不是锁定格式"
# 新文案的可机检标记（与 script_skeleton.py:937 逐字对应；契约 promises[1] 也在其中）。
NEW_COPY_MARKERS = (
    "须为合规形状",
    "机检认形状不认层级",
    "## 或 # 均可",
    "推荐 ##",
    "## EP001-SC01｜内·地点·日（0s - 15s）",
)
# 旧口径把推荐层级写成硬性要求的字面量——新文案不得再出现。
OLD_EXCLUSIVE = "须为 ## EP001-SC01"


def _script(heading_line):
    """单场次最小稿：集标题 H1（非场次）+ 一个场次标题 + 出场/台词各一行。"""
    return (
        "# 第001集｜皮肤卫士\n"
        "\n"
        + heading_line + "\n"
        "\n"
        "出场：女主\n"
        "女主：好痒……根本停不下来！\n"
    )


# ── 要求 1：合规 H1 与 ##（乃至 H3～H6）都不被点名 ─────────────────────────────


def test_conforming_shape_not_flagged_at_any_level():
    for level in range(1, 7):
        heading = "%s EP001-SC01｜内·卧室·日（0s - 30s）" % ("#" * level)
        errors = script_skeleton_failures(
            _script(heading),
            script_skeleton({"locks": {"duration_seconds": 30}, "draft": ""}),
        )
        assert errors == [], (level, errors)


# ── 要求 2：坏形状仍被点名，且新文案出现、旧硬性口径消失 ───────────────────────


def test_bad_shape_flagged_at_any_level_with_new_copy():
    for level in range(1, 7):
        heading = "%s EP001-SC01（0s-30s）" % ("#" * level)
        errors = script_skeleton_failures(
            _script(heading), script_skeleton({"locks": {}, "draft": ""})
        )
        flagged = [e for e in errors if e.startswith(HEADING_PREFIX)]
        assert len(flagged) == 1, (level, errors)
        text = flagged[0]
        assert "EP001-SC01（0s-30s）" in text, (level, text)
        for marker in NEW_COPY_MARKERS:
            assert marker in text, (level, marker, text)
        assert OLD_EXCLUSIVE not in text, (level, text)


# ── 要求 3：文案与 _CONFORMING_HEADING 逐层×逐形状对账 ─────────────────────────

# (标题形状, 机检是否合规)。全是「像场次」的标题（有场号或时间范围），
# 保证 _nonconforming_scene_headings 会看见它们；普通文章 H1 不在此列。
SHAPES = (
    ("EP001-SC01｜内·卧室·日（0s - 30s）", True),
    ("EP001-SC01｜内·卧室·夜 (0s - 30s)", True),        # 半角括号+空格同样合规
    ("EP001-SC01（0s-30s）", False),                    # 缺｜地点时分
    ("EP001-SC01｜内·卧室·日（00:00 - 00:30）", False),  # 时钟时段不合规
    ("Segment 1 (0s - 30s)", False),                    # legacy 分段表不合规
)


def test_copy_caliber_reconciles_with_conforming_heading():
    for level in range(1, 7):
        for shape, conforming in SHAPES:
            raw = "%s %s" % ("#" * level, shape)
            # 判据侧：机检正则怎么说。
            assert bool(_CONFORMING_HEADING.match(raw)) == conforming, raw
            # 文案侧：机检放行的不点名；机检拒收的必点名，且给的是新口径。
            errors = script_skeleton_failures(
                _script(raw), script_skeleton({"locks": {}, "draft": ""})
            )
            flagged = [e for e in errors if e.startswith(HEADING_PREFIX)]
            if conforming:
                assert flagged == [], (raw, errors)
            else:
                assert len(flagged) == 1, (raw, errors)
                for marker in NEW_COPY_MARKERS:
                    assert marker in flagged[0], (raw, marker, flagged[0])
                assert OLD_EXCLUSIVE not in flagged[0], raw


# ── 要求 4：提示词/参考示例推荐 ## 不变（推荐≠强制）────────────────────────────


def test_prompt_side_still_recommends_h2():
    text = format_script_skeleton(script_skeleton({"locks": {}, "draft": ""}))
    assert "场次标题必须用锁定格式：## EP001-SC01｜内·地点·日（0s - 15s）" in text
    reference = (
        ROOT / "AI/skills/manju-laoli-skill/sd-script-engine/references/formal-script.md"
    ).read_text(encoding="utf-8")
    assert "## EP001-SC01｜内·地点·夜（0s - 15s）" in reference


# ── 要求 5：相邻分支与点名精度不回归 ───────────────────────────────────────────


def test_segment_delete_branch_unchanged():
    # 稿里已有合规真场次 → 多写的 Segment 垃圾表走「删掉」分支，不吃本次新文案。
    text = (
        "# 第001集｜皮肤卫士\n"
        "\n"
        "## EP001-SC01｜内·卧室·日（0s - 30s）\n"
        "\n"
        "出场：女主\n"
        "女主：好痒……根本停不下来！\n"
        "\n"
        "## Segment 2 (30s - 60s)\n"
        "残留内容。\n"
    )
    errors = script_skeleton_failures(
        text, script_skeleton({"locks": {"duration_seconds": 30}, "draft": ""})
    )
    flagged = [e for e in errors if e.startswith(HEADING_PREFIX)]
    assert len(flagged) == 1, errors
    assert "删掉这行标题和它名下的残留内容" in flagged[0]
    assert "不要把它改写成 ## EP001-SC01 这样的真场次" in flagged[0]
    assert "须为合规形状" not in flagged[0]


def test_only_bad_heading_named_when_good_h1_coexists():
    # 合规 H1 与坏形状 H1 同稿：只点名坏的那条；合规 H1 也算「锁定格式真场次」
    # （分支判定与机检同口径），但坏标题不是 Segment → 仍走改格式分支。
    text = (
        "# EP001-SC01｜内·卧室·日（0s - 30s）\n"
        "\n"
        "出场：女主\n"
        "女主：好痒……根本停不下来！\n"
        "\n"
        "# EP001-SC02（30s-60s）\n"
        "\n"
        "出场：女主\n"
        "女主：真的不痒了……感觉好平静。\n"
    )
    errors = script_skeleton_failures(text, script_skeleton({"locks": {}, "draft": ""}))
    flagged = [e for e in errors if e.startswith(HEADING_PREFIX)]
    assert len(flagged) == 1, errors
    assert "EP001-SC02（30s-60s）" in flagged[0]
    assert "EP001-SC01｜内·卧室·日" not in flagged[0]
    for marker in NEW_COPY_MARKERS:
        assert marker in flagged[0], (marker, flagged[0])
