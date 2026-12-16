"""案例 5685c555d477 / d223f252c659 §8：H1 场次标题 → 骨架抽空 → 分镜门误报。

根因：剧本场次标题写成单个 #（`# EP001-SC01｜内·窑坊·夜（0s - 25s）`），
旧 _SCENE_HEAD = ^#{2,6} 抽不到场次 → storyboard_skeleton shots 为空 →
分镜门报「无法从剧本抽出场次骨架，不能校验时长锁」，把剧本格式漂移误报成镜号问题。

修复：_SCENE_HEAD / _CONFORMING_HEADING 放宽到 #{1,6}；「是不是场次」仍由
_is_scene_heading 判（场次 ID 或时间范围），普通文章 H1 不被当场次；legacy
（Segment/时钟）语义不变。

分离的一致性修复（lead 裁决授权）：_SKIP_DIALOGUE 与 extensibility.SCRIPT_FIELD_NAMES
对齐补登记——「情节：」「视觉基调：」等字段行不再被误当对白提取。只补字段名，
不改对白/资产锁的相等/包含语义。

口径评估（修复时实测，报告 lead 在案）：证据分镜**原文**直接机检仍会报两条真锁
差异（资产锁：合成对照表含场景母版图3而分镜只写图1，图2；对白锁：骨架锁整场台词
而分镜只写第 1 句）——这不是 H1 误报。生产路径（Agents/workers/storyboard.py
generate → restore_storyboard_locks 后再机检）回写锁定槽后全绿。本文件把两侧都钉住。

运行：python3 -m pytest tests/test_case_h1_skeleton.py -q
"""

import ast
from pathlib import Path

from Agents.workers.script_skeleton import (
    parse_script_scenes,
    restore_script_locks,
    script_skeleton,
    script_skeleton_failures,
)
from Agents.workers.storyboard_skeleton import (
    restore_storyboard_locks,
    storyboard_skeleton,
    storyboard_skeleton_failures,
)

ROOT = Path(__file__).resolve().parents[1]

# 逐字证据件（案例记录，不许改）：剧本 / 分镜 / 关键锁直接从中切出，避免转录漂移。
EVIDENCE = (ROOT / "docs/reviews/case-d223f252c659-script-storyboard-evidence.md").read_text(
    encoding="utf-8"
)
D223_SCRIPT = EVIDENCE.split("=== 剧本.md（逐字）===")[1].split("=== 分镜.md（逐字）===")[0].strip()
D223_BOARD = EVIDENCE.split("=== 分镜.md（逐字）===")[1].split("=== locks.json 关键锁 ===")[0].strip()
D223_LOCKS = ast.literal_eval(EVIDENCE.split("=== locks.json 关键锁 ===")[1].strip())

# 5685 的 H1 标题（案例 §8.3 描述；完整剧本不在证据件里，标题逐字）。
H1_5685_SCRIPT = (
    "# EP001-SC01｜内·窑坊·夜（0s - 2s）\n"
    "\n"
    "出场：小瓷杯女孩、工匠\n"
    "小瓷杯女孩：……我是谁？\n"
)

# 普通文章 H1：无场次 ID、无时间范围 —— 不得被当场次。
ARTICLE_H1 = (
    "# 我的年度总结\n"
    "\n"
    "这是一篇普通文章，不是剧本。\n"
    "\n"
    "## 回顾\n"
    "\n"
    "正文段落。\n"
)

# ## 合规基线（行为必须与改前一致）；H1 版只把场次标题层级换成 #。
H2_BASELINE = (
    "# 第001集｜皮肤卫士\n"
    "\n"
    "- DURATION_TARGET：60 秒\n"
    "- ASPECT_RATIO：16:9\n"
    "\n"
    "## EP001-SC01｜内·卧室·日（0s - 30s）\n"
    "\n"
    "出场：女主\n"
    "女主：好痒……根本停不下来！\n"
    "\n"
    "## EP001-SC02｜内·卧室·日（30s - 60s）\n"
    "\n"
    "出场：女主\n"
    "女主：真的不痒了……感觉好平静。\n"
)
H1_CONFORMING = H2_BASELINE.replace("## EP001-SC", "# EP001-SC")
LOCKS_60 = {"duration_seconds": 60, "aspect": "16:9"}

# legacy 官方稿（Segment/时钟标题）：存量 fixture，语义不得回归。
OFFICIAL_LEGACY = (ROOT / "tests/fixtures/official_012e6420539c_script.md").read_text(
    encoding="utf-8"
)


def _d223_skeleton():
    return storyboard_skeleton({"source": D223_SCRIPT, "locks": D223_LOCKS})


# ── 要求 1/2：d223 证据剧本抽出 1 个场次；骨架产出 S01，时长按锁 2 重分配 ──────


def test_d223_h1_script_yields_exactly_one_scene():
    scenes = parse_script_scenes(D223_SCRIPT)
    assert len(scenes) == 1
    assert scenes[0]["id"] == "EP001-SC01"
    assert scenes[0]["heading"] == "EP001-SC01｜内·窑坊·夜（0s - 25s）"
    assert scenes[0]["duration"] == 25  # 标题写 25s；与锁 2s 的对撞是 §9 下游真问题
    # include_legacy 不改变合规 H1 场次的读法
    assert parse_script_scenes(D223_SCRIPT, include_legacy=True) == scenes


def test_d223_skeleton_allocates_s01_by_duration_lock():
    skeleton = _d223_skeleton()
    assert skeleton["duration_lock"] == 2
    shots = skeleton["shots"]
    assert [(shot["id"], shot["duration"]) for shot in shots] == [("S01", 2)]
    assert shots[0]["scene_id"] == "EP001-SC01"
    assert sum(shot["duration"] for shot in shots) == 2


# ── 要求 3：分镜门不再误报「骨架抽空」；生产等价路径（restore 后）全绿 ─────────


def test_d223_gate_no_longer_blames_empty_skeleton():
    errors = storyboard_skeleton_failures(D223_BOARD, _d223_skeleton())
    assert not any("无法从剧本抽出场次骨架" in item for item in errors)
    # 口径评估钉桩（已报告 lead）：原文剩余的是两条真锁差异，不是 H1 误报——
    # 资产：无对照表时骨架合成 图1/图2/图3（含窑坊场景母版），分镜只写 图1，图2；
    # 对白：骨架锁整场台词，分镜只写第 1 句。若未来放宽这两道锁，必须显式改这里。
    assert errors == ["S01 资产锁被改写", "S01 对白原文被改写"]


def test_d223_production_path_restored_board_passes():
    skeleton = _d223_skeleton()
    restored = restore_storyboard_locks(D223_BOARD, skeleton)
    assert "## S01" in restored
    assert "时长：2" in restored
    assert storyboard_skeleton_failures(restored, skeleton) == []


def test_unstructured_prose_still_fails_closed():
    # 放宽只认「合规形状的 H1」，不是把空骨架兜底取消：无场次散文仍需要这道误报保护。
    skeleton = storyboard_skeleton({
        "source": "女主手臂很痒。没有场次标题。",
        "locks": {"duration_seconds": 60},
    })
    assert skeleton["shots"] == []
    errors = storyboard_skeleton_failures(D223_BOARD, skeleton)
    assert errors == ["无法从剧本抽出场次骨架，不能校验时长锁"]


# ── 要求 4：5685 的 H1 剧本同样可解析 ─────────────────────────────────────────


def test_5685_h1_heading_parses_and_allocates():
    scenes = parse_script_scenes(H1_5685_SCRIPT)
    assert len(scenes) == 1
    assert scenes[0]["id"] == "EP001-SC01"
    assert scenes[0]["duration"] == 2
    skeleton = storyboard_skeleton({
        "source": H1_5685_SCRIPT,
        "locks": {"duration_seconds": 2},
    })
    assert [(shot["id"], shot["duration"]) for shot in skeleton["shots"]] == [("S01", 2)]
    assert script_skeleton_failures(
        H1_5685_SCRIPT, script_skeleton({"locks": {"duration_seconds": 2}, "draft": ""})
    ) == []


# ── 边界：普通文章 H1 不被当场次；合规 H1 与 ## 同口径；坏 H1 仍被机检点名 ─────


def test_plain_article_h1_is_not_a_scene():
    assert parse_script_scenes(ARTICLE_H1) == []
    assert parse_script_scenes(ARTICLE_H1, include_legacy=True) == []
    # 集标题 H1（第001集）不是场次；其下的 ## 场次照常抽取。
    scenes = parse_script_scenes(H2_BASELINE)
    assert [scene["id"] for scene in scenes] == ["EP001-SC01", "EP001-SC02"]


def test_h1_conforming_headings_pass_script_gate_like_h2():
    skeleton = script_skeleton({"locks": LOCKS_60, "draft": ""})
    assert script_skeleton_failures(H2_BASELINE, skeleton) == []
    assert script_skeleton_failures(H1_CONFORMING, skeleton) == []
    # 合规 H1 标题够格当锁：restore 原样保留层级，不强行改成 ##。
    h1_skeleton = script_skeleton({"locks": LOCKS_60, "draft": H1_CONFORMING})
    restored = restore_script_locks(H1_CONFORMING, h1_skeleton)
    assert "# EP001-SC01｜内·卧室·日（0s - 30s）" in restored
    assert "## EP001-SC01" not in restored
    assert script_skeleton_failures(restored, h1_skeleton) == []


def test_nonconforming_h1_scene_heading_still_flagged():
    # 有场次 ID + 时间范围 → 被当场次（可抽骨架）；但形状不合规 → 机检仍点名。
    bad = H1_CONFORMING.replace("# EP001-SC01｜内·卧室·日（0s - 30s）", "# EP001-SC01（0s-30s）")
    scenes = parse_script_scenes(bad)
    assert [scene["id"] for scene in scenes] == ["EP001-SC01", "EP001-SC02"]
    errors = script_skeleton_failures(bad, script_skeleton({"locks": LOCKS_60, "draft": ""}))
    assert any("场次标题不是锁定格式" in item and "EP001-SC01（0s-30s）" in item for item in errors)


def test_h2_bad_heading_behavior_unchanged():
    bad = H2_BASELINE.replace("## EP001-SC01｜内·卧室·日（0s - 30s）", "## EP001-SC01（0s-30s）")
    errors = script_skeleton_failures(bad, script_skeleton({"locks": LOCKS_60, "draft": ""}))
    assert any("场次标题不是锁定格式" in item for item in errors)


def test_d223_script_gate_surfaces_real_duration_mismatch():
    # 修复后剧本门看得见 H1 场次，于是暴露 §9 的真问题：标题合计 25s ≠ 锁 2s。
    # 这是锁源头误读（2:55→2）的下游，属 locks.py 所有权外，本轮不修，只钉住可见性。
    skeleton = script_skeleton({"locks": D223_LOCKS, "draft": D223_SCRIPT})
    errors = script_skeleton_failures(D223_SCRIPT, skeleton)
    assert any("场次时段合计是 25 秒，锁定为 2 秒" in item for item in errors)


# ── legacy（Segment/时钟范围）语义不回归 ──────────────────────────────────────


def test_legacy_segment_clock_semantics_unchanged():
    # 默认解析仍不认 legacy 标题（剧本机检口径不变）。
    assert parse_script_scenes(OFFICIAL_LEGACY) == []
    scenes = parse_script_scenes(OFFICIAL_LEGACY, include_legacy=True)
    assert [scene["id"] for scene in scenes] == ["SEGMENT-1", "SEGMENT-2", "SEGMENT-3", "SEGMENT-4"]
    assert [scene["duration"] for scene in scenes] == [15, 20, 15, 10]
    # 分镜骨架仍能从 legacy 官方稿按锁分配镜头。
    skeleton = storyboard_skeleton({
        "source": OFFICIAL_LEGACY,
        "locks": {"duration_seconds": 60, "aspect": "16:9"},
    })
    assert skeleton["shots"]
    assert sum(shot["duration"] for shot in skeleton["shots"]) == 60
    # 剧本机检仍把 Segment/时钟标题判为不合规。
    errors = script_skeleton_failures(
        OFFICIAL_LEGACY, script_skeleton({"locks": LOCKS_60, "draft": ""})
    )
    assert any("场次标题不是锁定格式" in item and "Segment" in item for item in errors)


def test_h1_legacy_heading_readable_with_include_legacy():
    # 层级放宽对 legacy 一视同仁：H1 的 Segment/时钟标题在 include_legacy 下同样可读，
    # 默认口径仍不认（与 ##/### legacy 完全一致）。
    text = "# Segment 1：痛点爆发 (00:00 - 00:15)\n\n正文A\n"
    assert parse_script_scenes(text) == []
    scenes = parse_script_scenes(text, include_legacy=True)
    assert [(scene["id"], scene["duration"]) for scene in scenes] == [("SEGMENT-1", 15)]


# ── 分离一致性修复：注册表字段行不入对白槽（只补字段名，不改锁语义）──────────


FIELD_SCRIPT = (
    "# EP001-SC01｜内·窑坊·夜（0s - 30s）\n"
    "\n"
    "出场：小瓷杯女孩、工匠\n"
    "情节：窑火余温未散，女孩缓缓睁眼。\n"
    "视觉基调：次世代国漫3D半写实，暖色调窑火光影。\n"
    "备注：本场无道具特写。\n"
    "钩子：悬念缺口：她是谁？\n"
    "段缝衔接：末帧定格承接。\n"
    "风格：PBR丝绸质感。\n"
    "\n"
    "对白：\n"
    "小瓷杯女孩：……我是谁？这里又是哪里？\n"
    "工匠：醒啦？你是一只瓷杯。\n"
    "\n"
    "情绪：静谧苏醒、好奇\n"
)


def test_registered_field_lines_do_not_enter_dialogue_slot():
    skeleton = storyboard_skeleton({
        "source": FIELD_SCRIPT,
        "locks": {"duration_seconds": 30},
    })
    assert skeleton["shots"]
    for shot in skeleton["shots"]:
        dialogue = shot.get("dialogue") or ""
        for label in ("情节", "视觉基调", "备注", "钩子", "段缝衔接", "风格", "情绪", "出场"):
            assert ("%s：" % label) not in dialogue, (label, dialogue)
        # 真台词照常提取，不受补登记影响。
        assert "小瓷杯女孩：……我是谁？这里又是哪里？" in dialogue
        assert "工匠：醒啦？你是一只瓷杯。" in dialogue
    # 字段行只是改归动作要点，内容不丢。
    joined_beats = " ".join(
        " ".join(shot.get("action_beats") or []) for shot in skeleton["shots"]
    )
    assert "窑火余温未散" in joined_beats
    assert "次世代国漫3D半写实" in joined_beats


def test_d223_skeleton_dialogue_excludes_field_lines():
    skeleton = _d223_skeleton()
    dialogue = skeleton["shots"][0]["dialogue"]
    assert "情节：" not in dialogue
    assert "视觉基调：" not in dialogue
    assert "小瓷杯女孩：……我是谁？这里又是哪里？" in dialogue
    assert "瓷杯自述：那时我还不知道远方是什么模样" in dialogue
    restored = restore_storyboard_locks(D223_BOARD, skeleton)
    assert "情节：" not in restored
    assert storyboard_skeleton_failures(restored, skeleton) == []


def test_skip_dialogue_covers_registered_script_fields():
    # 单一真源对账：注册表新增剧本字段而这里漏同步时，本测试红，逼着补登记。
    from extensibility import SCRIPT_FIELD_NAMES
    from Agents.workers.storyboard_skeleton import _SKIP_DIALOGUE

    missing = [name for name in SCRIPT_FIELD_NAMES if name not in _SKIP_DIALOGUE]
    assert missing == []
