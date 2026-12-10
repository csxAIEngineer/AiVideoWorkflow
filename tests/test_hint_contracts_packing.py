# -*- coding: utf-8 -*-
"""提示词契约闭环（划分 / 编号 / 封装格式 / 素材配额四层）。

每条会改模型行为的 ``fix_hint`` 都在发出它的文件里 ``register`` 了契约（只记元数据，
正文不搬）。本文件给每条配一组 ``assert_hint_loop``：**failing 必须被 gate 拒，fixed 必须
通过该层的全部门**（不是只断言原来那条 FAIL 消失——那会漏掉两门之间的振荡）。

gate 归一成 ``text -> (passed, detail)``，按层跑全部门：

* 划分门（packing_gate）：``parse_cut_plan`` → ``evaluate_packing`` 跑 G1/G2/G3/G4 四道。
  G2 与 G3 缺手段码在**文本路径**被 parse 的结构层遮蔽，只有程序化 cuts/seams 经
  ``evaluate_packing`` 才出得来——那几道用「区间行 → cuts」的归一，仍跑全四道门。
* 编号对账（board_shots）：``audit_reference_numbering`` 跑 R1/R2/R3/R4 四条。
  实测分叉取自 ``data/web_projects/79e5e6284835``（稿面引 图1…图10，分镜只挂 图1…图9）。
* 封装格式（feed_format）：``_settle_ready_units``（切点越界 + 声明越界）＋
  ``feed_duration_failures``（压缩门）。
* 素材配额（seam_ledger）：``split_reference_quota``（去重 + 守序 + 配额 + 留痕）。

纯函数，不起模型、不联网。

    .venv-test/bin/python -m pytest tests/test_hint_contracts_packing.py -q -o addopts= -p no:warnings
"""

import json
import re
import unittest
from pathlib import Path

# 导入即登记契约（根级 hint_contracts，不产生跨层边）。
import end.packing_gate as pg
import end.board_shots as board
import end.stages.feed_format as ff
import end.seam_ledger as seam
from hint_contracts import all_contracts, assert_hint_loop

ROOT = Path(__file__).resolve().parents[1]

# 一条 35 秒镜头表：SC01 三镜（台词收句）+ SC02 两镜（S04 是预切的连贯动作）。
ROWS = pg.normalize_rows([
    {"id": "S01", "duration": 6, "scene_id": "SC01", "dialogue": "女生：这雨没完没了。"},
    {"id": "S02", "duration": 7, "scene_id": "SC01", "dialogue": "男生：那就站着。"},
    {"id": "S03", "duration": 5, "scene_id": "SC01", "dialogue": ""},
    {"id": "S04", "duration": 9, "scene_id": "SC02", "dialogue": "", "action_continuous": True},
    {"id": "S05", "duration": 8, "scene_id": "SC02", "dialogue": "女生：别改了。"},
])
WAN30 = {"unit_min": 2, "unit_max": 30, "pack_target": 30}
CAPS = {"continuity": {"first_frame": True}, "frames_vs_reference_mutex": True}
# 一份四道门全绿的切点稿（结构 hints 的通用 fixed）。
CLEAN = "单元1: 镜头 1-3\n承接: ①\n单元2: 镜头 4-5\n"


def _detail(failures):
    return "；".join(f.line() for f in failures) or "全绿"


# ---------------------------------------------------------------- 划分门 gate 归一
def plan_gate(rows=ROWS, facts=WAN30, caps=CAPS):
    """文本 → parse_cut_plan（结构层）→ evaluate_packing（G1-G4 全跑）。"""
    def gate(text):
        try:
            cuts, seams = pg.parse_cut_plan(text, len(rows))
        except pg.CutPlanError as error:
            return False, _detail(error.failures)
        failures = pg.evaluate_packing(cuts, seams, rows, facts=facts, caps=caps)
        return not failures, _detail(failures)
    return gate


def partition_gate(rows=ROWS, facts=WAN30, caps=CAPS):
    """区间行「a-b」→ cuts，外加一行「seams: …」声明手段码，直接跑 evaluate_packing 全四道。

    G2 / G3 缺手段码在文本路径被 parse 结构层遮蔽，程序化 cuts/seams 才是它们真正的出口
    （DP 兜底 / decide_packing(cuts=…) 走的就是这条）。seams 缺省按 ② 补齐（合法参考缝）。
    """
    def gate(text):
        cuts, seams = [], None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            match = re.match(r"^seams:\s*(.*)$", stripped)
            if match:
                seams = [code.strip() for code in match.group(1).split(",") if code.strip()]
                continue
            start, _, end = stripped.partition("-")
            cuts.append([int(start), int(end or start)])
        if seams is None:
            seams = ["2"] * max(0, len(cuts) - 1)
        failures = pg.evaluate_packing(cuts, seams, rows, facts=facts, caps=caps)
        return not failures, _detail(failures)
    return gate


_SHOT_LINE = re.compile(r"^(\S+)\s+(\d+(?:\.\d+)?)(.*)$")


def _split_board(text):
    rows, plan, in_plan = [], [], False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("单元", "承接", "切点理由")):
            in_plan = True
        if in_plan:
            plan.append(line)
            continue
        match = _SHOT_LINE.match(stripped)
        if match:
            row = {"id": match.group(1), "duration": float(match.group(2))}
            if "action_continuous" in match.group(3):
                row["action_continuous"] = True
            if "oner" in match.group(3):
                row["oner"] = True
            rows.append(row)
    return pg.normalize_rows(rows), "\n".join(plan)


def board_plan_gate(mode="parse", facts=WAN30, caps=CAPS):
    """文本 = 镜头表行（S01 6 …）+ 切点稿。拆镜 / 空表这类上游动作要在镜头表上表达。"""
    def gate(text):
        rows, plan = _split_board(text)
        if mode == "decide":
            result = pg.decide_packing(rows, text=plan, model="h3",
                                       total_seconds=sum(pg.durations_of(rows)) or None,
                                       facts=facts, caps=caps)
            return result["outcome"] == "model", (result["reason"] or result["outcome"])
        if not rows:
            failures = pg.evaluate_packing([[1, 1]], [], [], facts=facts, caps=caps)
            return not failures, _detail(failures)
        try:
            cuts, seams = pg.parse_cut_plan(plan, len(rows))
        except pg.CutPlanError as error:
            return False, _detail(error.failures)
        failures = pg.evaluate_packing(cuts, seams, rows, facts=facts, caps=caps)
        return not failures, _detail(failures)
    return gate


def facts_gate():
    """文本 = 路线锁声明「route: <pack>」→ decide_packing 全裁定（含拒绝拿不到事实）。"""
    def gate(text):
        route = text.split(":", 1)[1].strip()
        result = pg.decide_packing(ROWS, text=CLEAN, model=route, total_seconds=35)
        return result["outcome"] == "model", (result["reason"] or result["outcome"])
    return gate


# ---------------------------------------------------------------- 编号对账 gate 归一
def numbering_gate(assets=None, route=None, ceilings=None, scope="封装单元 1/1"):
    """文本 = 稿面引用 + 一行「media: …」（提交数组序）。跑 audit_reference_numbering R1-R4。

    R2 的出路在 media/接线单侧，所以 media 也进文本：fixed 可以重排 media（提示词承诺的动作）。
    """
    def gate(text):
        media, draft = [], []
        for line in text.splitlines():
            match = re.match(r"^media:\s*(.*)$", line.strip())
            if match:
                media = [item.strip() for item in match.group(1).replace("，", ",").split(",")
                         if item.strip()]
            else:
                draft.append(line)
        draft_text = "\n".join(draft)
        failures = board.audit_reference_numbering(
            draft_text, media, scope=scope, assets=assets, route=route,
            ceilings=ceilings, context=draft_text)
        return not failures, _detail(failures)
    return gate


# ---------------------------------------------------------------- 封装格式 gate 归一
def feed_gate(locks, shots):
    """文本 → _settle_ready_units（切点越界 + 声明越界）＋ feed_duration_failures（压缩门）。"""
    def gate(text):
        report = []
        ff._settle_ready_units(text, locks=locks, report=report)
        errors = ff.feed_duration_failures(text, storyboard="", shots=shots, locks=locks)
        ok = not report and not errors
        return ok, ("；".join([f.line() for f in report] + errors) or "全绿")
    return gate


# ---------------------------------------------------------------- 素材配额 gate 归一
def quota_gate(route="wan3-30", kind="image", label="S01"):
    """文本 = 逗号分隔的资产 id → split_reference_quota（去重 + 守序 + 配额 + 留痕全跑）。"""
    def gate(text):
        ids = [item.strip() for item in text.replace("，", ",").split(",") if item.strip()]
        report = []
        _found, overflow, limit = seam.split_reference_quota(
            ids, route=route, kind=kind, label=label, report=report)
        return not overflow, (_detail(report) if report else "配额内（%d 条）" % limit)
    return gate


# ================================================================ 登记完整性
# 只数本路四个文件登记的契约：hint_contracts 是共享寄存器，另一路（script 层）也会往里登记，
# 全量同进程跑时全局总数会含它们的条目，所以按 where 文件收窄到本路所有权。
OWNED_FILES = ("end/packing_gate.py", "end/board_shots.py",
               "end/stages/feed_format.py", "end/seam_ledger.py")


def _owned_contracts():
    return [c for c in all_contracts() if c.where.split(":")[0] in OWNED_FILES]


class RegistryTest(unittest.TestCase):
    def test_contracts_each_with_id_and_where(self):
        contracts = _owned_contracts()
        # 原 40 条；packing.parse.seam_glyph 是永不触发的死提示词，经 lead 裁决删除 → 39。
        self.assertEqual(len(contracts), 39)
        for contract in contracts:
            self.assertTrue(contract.id, contract)
            self.assertTrue(contract.where, contract.id)
            self.assertIn(":", contract.where, contract.id)

    def test_per_file_counts(self):
        counts = {}
        for contract in _owned_contracts():
            key = contract.where.split(":")[0]
            counts[key] = counts.get(key, 0) + 1
        self.assertEqual(counts, {
            "end/packing_gate.py": 29,
            "end/board_shots.py": 6,
            "end/stages/feed_format.py": 3,
            "end/seam_ledger.py": 1,
        })

    def test_gate_codes_table_untouched(self):
        # 只加契约与测试，不改判据与 code 登记表（被 test_ws3_packing 逐字典钉成契约）。
        self.assertEqual(pg.GATE_CODES, {
            "G1": "EXT-PACK-01", "G2": "EXT-PACK-02", "G3": "EXT-PACK-03",
            "G4": "EXT-PACK-04", "structure": "EXT-PACK-05", "facts": "EXT-PACK-06",
        })


# ================================================================ 划分门 · 结构层
class PackingStructureLoopTest(unittest.TestCase):
    def setUp(self):
        self.gate = plan_gate()

    def test_duplicate_unit(self):
        assert_hint_loop("packing.parse.duplicate_unit",
                         failing="单元1: 镜头 1-3\n承接: ②\n单元1: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_no_cut_lines(self):
        assert_hint_loop("packing.parse.no_cut_lines",
                         failing="这是一段散文，没有一行切点。\n", fixed=CLEAN, gate=self.gate)

    def test_unit_numbers(self):
        assert_hint_loop("packing.parse.unit_numbers",
                         failing="单元2: 镜头 1-3\n承接: ①\n单元3: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_double_seam(self):
        assert_hint_loop("packing.parse.double_seam",
                         failing="单元1: 镜头 1-3\n承接: ①\n承接: ②\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_seconds_written(self):
        assert_hint_loop("packing.parse.seconds_written",
                         failing="单元1: 镜头 1-3（18秒）\n承接: ①\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_inverted_range(self):
        assert_hint_loop("packing.parse.inverted_range",
                         failing="单元1: 镜头 3-1\n承接: ①\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_seam_count(self):
        # 单单元却写了一条承接（末单元后面没有刀）。
        assert_hint_loop("packing.parse.seam_count",
                         failing="单元1: 镜头 1-5\n承接: ①\n", fixed=CLEAN, gate=self.gate)

    def test_first_start(self):
        assert_hint_loop("packing.parse.first_start",
                         failing="单元1: 镜头 2-3\n承接: ①\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_last_end(self):
        assert_hint_loop("packing.parse.last_end",
                         failing="单元1: 镜头 1-3\n承接: ①\n单元2: 镜头 4-4\n",
                         fixed=CLEAN, gate=self.gate)

    def test_boundary_gap(self):
        assert_hint_loop("packing.parse.boundary_gap",
                         failing="单元1: 镜头 1-2\n承接: ①\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)

    def test_seam_missing(self):
        assert_hint_loop("packing.parse.seam_missing",
                         failing="单元1: 镜头 1-3\n单元2: 镜头 4-5\n",
                         fixed=CLEAN, gate=self.gate)


class IllegalGlyphBecomesMissingSeamTest(unittest.TestCase):
    """非法承接 glyph 落成「缺承接」，而不是某条「不在四项里」提示词。

    原 ``packing.parse.seam_glyph`` 契约（_set_seam「不在四项里」）经 parse_cut_plan
    **不可达**：_SEAM_LINE / _SEAM_HEAD 正则只收 ①②③④，非法 glyph（⑤/A/1）进不了
    _set_seam，静默落成 seam_missing。那条死提示词与其契约已删（lead 裁决），
    _set_seam 不再设「不在四项里」分支。这里钉住删除后的解析器行为不变：
    非法 glyph 仍落「缺承接」，程序化路径的非法 code 检查另在 evaluate_packing（G3）。
    """
    def test_invalid_glyph_is_shadowed_into_missing_seam(self):
        for glyph in ("⑤", "A", "1", "末帧"):
            with self.assertRaises(pg.CutPlanError) as box:
                pg.parse_cut_plan("单元1: 镜头 1-3\n承接: %s\n单元2: 镜头 4-5\n" % glyph, len(ROWS))
            hint = box.exception.failures[0].fix_hint
            self.assertIn("补一行", hint, glyph)          # 落的是 seam_missing
            self.assertNotIn("不在四项里", hint, glyph)     # 死分支已删，不会冒这条


# ================================================================ 划分门 · G1 时长窗
class PackingG1LoopTest(unittest.TestCase):
    def test_unit_over_cap(self):
        # 35s 塞进一个 30s 单元 → 收早一点，拆成 18+17（① 落在 action_continuous 的 3|4）。
        assert_hint_loop("packing.g1.unit_over_cap",
                         failing="单元1: 镜头 1-5\n", fixed=CLEAN, gate=plan_gate())

    def test_unit_under_min_rebalance_not_literal_merge(self):
        # 下限 10：8s 单元太短。提示词说「并进相邻单元」，但 35>30 字面合并会撞 over_cap（振荡）。
        # 安全修法 = 重平衡切点成 13+22，fixed 必须过全四道门。
        facts = {"unit_min": 10, "unit_max": 30}
        assert_hint_loop("packing.g1.unit_under_min",
                         failing="单元1: 镜头 1-4\n承接: ②\n单元2: 镜头 5\n",
                         fixed="单元1: 镜头 1-2\n承接: ②\n单元2: 镜头 3-5\n",
                         gate=plan_gate(facts=facts))

    def test_under_min_literal_merge_oscillates(self):
        # 钉住振荡本身：照提示词字面合并 → 从 under_min 翻到 over_cap。
        facts = {"unit_min": 10, "unit_max": 30}
        gate = plan_gate(facts=facts)
        merged_ok, merged_detail = gate("单元1: 镜头 1-5\n")
        self.assertFalse(merged_ok)
        self.assertIn("超上限", merged_detail)

    def test_single_shot_over_cap_split_at_storyboard(self):
        # 单镜 44s 超 30s 上限，owner=storyboard。fixed = 回分镜拆成 22+22 并打 action_continuous，
        # 封装层随之重划单元（① 落在拆镜边界）。这是模型/分镜真能做的动作，不是程序夹数。
        board6 = "S01 6\nS02 7\nS03 5\nS04 9 action_continuous\nS05 8\nS06 44\n"
        plan6 = "单元1: 镜头 1-3\n承接: ①\n单元2: 镜头 4-5\n承接: ②\n单元3: 镜头 6\n"
        board7 = "S01 6\nS02 7\nS03 5\nS04 9 action_continuous\nS05 8\nS06 22\nS07 22 action_continuous\n"
        plan7 = ("单元1: 镜头 1-3\n承接: ①\n单元2: 镜头 4-5\n承接: ②\n"
                 "单元3: 镜头 6\n承接: ①\n单元4: 镜头 7\n")
        assert_hint_loop("packing.g1.single_shot_over_cap",
                         failing=board6 + plan6, fixed=board7 + plan7, gate=board_plan_gate())


# ================================================================ 划分门 · G2 覆盖与顺序
class PackingG2LoopTest(unittest.TestCase):
    """G2 在文本路径被 parse 结构层遮蔽；程序化 cuts 经 evaluate_packing 全四道才是真出口。"""
    def setUp(self):
        self.gate = partition_gate()

    def test_inverted_range(self):
        assert_hint_loop("packing.g2.inverted_range",
                         failing="3-1\n2-5\n", fixed="1-3\n4-5\n", gate=self.gate)

    def test_out_of_board(self):
        assert_hint_loop("packing.g2.out_of_board",
                         failing="1-3\n4-6\n", fixed="1-3\n4-5\n", gate=self.gate)

    def test_overlap(self):
        assert_hint_loop("packing.g2.overlap",
                         failing="1-3\n3-5\n", fixed="1-3\n4-5\n", gate=self.gate)

    def test_gap(self):
        assert_hint_loop("packing.g2.gap",
                         failing="1-2\n4-5\n", fixed="1-3\n4-5\n", gate=self.gate)

    def test_missing_shots(self):
        assert_hint_loop("packing.g2.missing_shots",
                         failing="1-2\n4-5\n", fixed="1-3\n4-5\n", gate=self.gate)


# ================================================================ 划分门 · G3 接续手段
class PackingG3LoopTest(unittest.TestCase):
    def test_first_frame_discrete(self):
        # 离散边界 2|3 写 ① → 改 ②（参考素材锁一致性）。
        assert_hint_loop("packing.g3.first_frame_discrete",
                         failing="单元1: 镜头 1-2\n承接: ①\n单元2: 镜头 3-5\n",
                         fixed="单元1: 镜头 1-2\n承接: ②\n单元2: 镜头 3-5\n", gate=plan_gate())

    def test_first_frame_unsupported(self):
        caps = {"continuity": {"first_frame": False}, "frames_vs_reference_mutex": True}
        assert_hint_loop("packing.g3.first_frame_unsupported",
                         failing=CLEAN, fixed="单元1: 镜头 1-3\n承接: ②\n单元2: 镜头 4-5\n",
                         gate=plan_gate(caps=caps))

    def test_seam_invalid_code(self):
        # 缺/非法手段码：文本路径被 parse seam_missing 遮蔽，程序化 seams 经 evaluate_packing 可达。
        # failing 声明非法码 9（normalize 成空 → 缺手段），fixed 改合法 ②；同一 gate 全四道。
        assert_hint_loop("packing.g3.seam_invalid",
                         failing="1-3\n4-5\nseams: 9\n", fixed="1-3\n4-5\nseams: 2\n",
                         gate=partition_gate())


# ================================================================ 划分门 · G4 对白
class PackingG4LoopTest(unittest.TestCase):
    def test_dialogue_split_move_knife_to_sentence_end(self):
        rows = pg.normalize_rows([
            {"id": "S01", "duration": 6, "scene_id": "SC01", "dialogue": "女生：这雨"},
            {"id": "S02", "duration": 7, "scene_id": "SC01", "dialogue": "没完没了。"},
            {"id": "S03", "duration": 5, "scene_id": "SC01"},
        ])
        # 刀落在 1|2 把一句话拆开 → 挪到收句处 2|3（S02 台词收句）。
        assert_hint_loop("packing.g4.dialogue_split",
                         failing="单元1: 镜头 1\n承接: ②\n单元2: 镜头 2-3\n",
                         fixed="单元1: 镜头 1-2\n承接: ②\n单元2: 镜头 3\n",
                         gate=plan_gate(rows=rows))


# ================================================================ 划分门 · 路线事实
class PackingFactsLoopTest(unittest.TestCase):
    def test_window_missing_route_must_land_on_real_pack(self):
        # base 是「通用底座（不可选）」：route_pack_id 认得它，却derive不出时长窗 → 拒绝裁决。
        # fixed = 把路线锁落到一条真实包（happywan-45）。全裁定路径（含四道门）跑通。
        assert_hint_loop("packing.facts.window_missing",
                         failing="route: base", fixed="route: happywan-45", gate=facts_gate())


# ================================================================ 划分门 · 空表 / 无切点
class PackingEmptyInputLoopTest(unittest.TestCase):
    BOARD = "S01 6\nS02 7\nS03 5\nS04 9 action_continuous\nS05 8\n"

    def test_parse_no_shots(self):
        assert_hint_loop("packing.parse.no_shots",
                         failing=CLEAN, fixed=self.BOARD + CLEAN, gate=board_plan_gate("parse"))

    def test_evaluate_no_shots(self):
        assert_hint_loop("packing.evaluate.no_shots",
                         failing=CLEAN, fixed=self.BOARD + CLEAN, gate=board_plan_gate("evaluate"))

    def test_decide_no_shots(self):
        assert_hint_loop("packing.decide.no_shots",
                         failing=CLEAN, fixed=self.BOARD + CLEAN, gate=board_plan_gate("decide"))

    def test_evaluate_no_cuts(self):
        def gate(text):
            if pg.has_cut_plan_lines(text):
                try:
                    cuts, seams = pg.parse_cut_plan(text, len(ROWS))
                except pg.CutPlanError as error:
                    return False, _detail(error.failures)
            else:
                cuts, seams = [], []
            failures = pg.evaluate_packing(cuts, seams, ROWS, facts=WAN30, caps=CAPS)
            return not failures, _detail(failures)
        assert_hint_loop("packing.evaluate.no_cuts",
                         failing="一段没有切点的散文。\n", fixed=CLEAN, gate=gate)

    def test_decide_no_cuts(self):
        def gate(text):
            if pg.has_cut_plan_lines(text):
                result = pg.decide_packing(ROWS, text=text, model="h3", total_seconds=35)
            else:
                result = pg.decide_packing(ROWS, cuts=[], model="h3", total_seconds=35)
            return result["outcome"] == "model", (result["reason"] or result["outcome"])
        assert_hint_loop("packing.decide.no_cuts",
                         failing="一段没有切点的散文。\n", fixed=CLEAN, gate=gate)


# ================================================================ 编号对账（board_shots）
class BoardNumberingLoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 实测项目 79e5e6284835：稿面引 图1…图10，分镜只挂 图1…图9，路线 happywan-45（配额 20）。
        path = ROOT / "data" / "web_projects" / "79e5e6284835" / "spec.json"
        if path.is_file():
            spec = json.loads(path.read_text(encoding="utf-8"))
            match = re.search(r"参考素材引用:\s*\n(.+)", spec.get("feed") or "")
            cls.real_draft = match.group(1).strip() if match else \
                "图1, 图2, 图3, 图4, 图5, 图6, 图7, 图8, 图9, 图10"
            cls.real_media = list(spec["shots"][0]["images"])
            cls.real_assets = [a for a in spec.get("assets", []) if isinstance(a, dict)]
        else:
            cls.real_draft = "图1, 图2, 图3, 图4, 图5, 图6, 图7, 图8, 图9, 图10"
            cls.real_media = ["图%d" % n for n in range(1, 10)]
            cls.real_assets = [{"id": "图%d" % n, "title": "资产%d" % n} for n in range(1, 11)]
        cls.nine = "图1, 图2, 图3, 图4, 图5, 图6, 图7, 图8, 图9"

    def _media_line(self, media):
        return "media: " + ", ".join(media)

    def test_unmounted_real_project_fork(self):
        # 真分叉：图10 在图册里、没挂上 → 改稿面引用成实际挂上的 图1…图9（减引用）。
        gate = numbering_gate(assets=self.real_assets, route="happywan-45")
        assert_hint_loop("board.numbering.unmounted",
                         failing=self.real_draft + "\n" + self._media_line(self.real_media),
                         fixed=self.nine + "\n" + self._media_line(self.real_media),
                         gate=gate)

    def test_truncated_reduce_references(self):
        gate = numbering_gate(assets=self.real_assets, ceilings={"图": 9})
        assert_hint_loop("board.numbering.truncated",
                         failing=self.real_draft + "\n" + self._media_line(self.real_media),
                         fixed=self.nine + "\n" + self._media_line(self.real_media),
                         gate=gate)

    def test_unknown_asset_drop_invented_reference(self):
        assets = [{"id": "图%d" % n, "title": "资产%d" % n} for n in range(1, 11)]
        gate = numbering_gate(assets=assets)
        assert_hint_loop("board.numbering.unknown_asset",
                         failing="图1、图12 一起用\nmedia: 图1, 图2",
                         fixed="图1、图2 一起用\nmedia: 图1, 图2", gate=gate)

    def test_cross_class_restart_at_one(self):
        gate = numbering_gate()
        failing = ("参考素材引用:\n图1：场景\n图2：女主\n图3：道具\n图4：角度\n图5：调度\n视频6：上一段\n"
                   "media: 图1, 图2, 图3, 图4, 图5, 视频1")
        fixed = ("参考素材引用:\n图1：场景\n图2：女主\n图3：道具\n图4：角度\n图5：调度\n视频1：上一段\n"
                 "media: 图1, 图2, 图3, 图4, 图5, 视频1")
        assert_hint_loop("board.numbering.cross_class", failing=failing, fixed=fixed, gate=gate)

    def test_divergence_reorder_media_not_draft_prose(self):
        # R2 出路在 media/接线单侧：重排 media 成位置序才清；只改稿面散文不清（见回报）。
        gate = numbering_gate()
        assert_hint_loop("board.numbering.divergence",
                         failing="图1 是客厅、图2 是女主\nmedia: 图2, 图1",
                         fixed="图1 是客厅、图2 是女主\nmedia: 图1, 图2", gate=gate)

    def test_divergence_draft_prose_alone_does_not_clear(self):
        gate = numbering_gate()
        ok, detail = gate("图2 是女主、图1 是客厅\nmedia: 图2, 图1")
        self.assertFalse(ok, "只改稿面散文应当仍被 R2 拒：%s" % detail)
        self.assertIn("顺序分叉", detail)

    def test_order_rewrite_reference_lines(self):
        gate = numbering_gate()
        assert_hint_loop("board.numbering.order",
                         failing="图2、图1\nmedia: 图1, 图2",
                         fixed="图1、图2\nmedia: 图1, 图2", gate=gate)


# ================================================================ 封装格式（feed_format）
class FeedFormatLoopTest(unittest.TestCase):
    LOCKS = {"model": "2.0"}   # 收窄档：单段上限 15s

    def test_cut_over_cap_split_unit(self):
        gate = feed_gate(self.LOCKS, [{"duration": 8}, {"duration": 12}])
        failing = "\n".join(["## 【封装单元 1/1】", "duration: 20", "detailed_description:",
                             "[Shot 1] 全景，她坐着。", "[Shot 2] At 00:18.000, 她抬头。"])
        fixed = "\n".join(["## 【封装单元 1/2】", "duration: 8", "detailed_description:",
                           "[Shot 1] 全景，她坐着。",
                           "## 【封装单元 2/2】", "duration: 12", "detailed_description:",
                           "[Shot 2] 她抬头。"])
        assert_hint_loop("feed.format.cut_over_cap", failing=failing, fixed=fixed, gate=gate)

    def test_single_shot_over_cap_split_and_repartition(self):
        # 单镜 20s 超 15s。拆镜成 10+10 后，单元仍声明 20s 会撞 declared_over_cap；
        # fixed 必须同时重划成两个 ≤15s 单元（跨层振荡，见回报）。
        gate_fail = feed_gate(self.LOCKS, [{"duration": 20}])
        failing = "\n".join(["## 【封装单元 1/1】", "duration: 20", "detailed_description:",
                             "[Shot 1] 她坐着。"])
        fixed = "\n".join(["## 【封装单元 1/2】", "duration: 10", "detailed_description:",
                           "[Shot 1] 她坐着。",
                           "## 【封装单元 2/2】", "duration: 10", "detailed_description:",
                           "[Shot 2] 她抬头。"])
        # failing 与 fixed 的镜头表不同（拆镜是上游动作），用同一 gate 跑：shots 取拆后表。
        gate = feed_gate(self.LOCKS, [{"duration": 10}, {"duration": 10}])
        assert_hint_loop("feed.format.single_shot_over_cap", failing=failing, fixed=fixed, gate=gate)
        self.assertFalse(gate_fail(failing)[0])

    def test_declared_over_cap_move_tail_to_next_unit(self):
        gate = feed_gate(self.LOCKS, [{"duration": 10}, {"duration": 10}])
        failing = "\n".join(["## 【封装单元 1/1】", "duration: 20", "detailed_description:",
                             "[Shot 1] 她坐着。", "[Shot 2] At 00:10.000, 她抬头。"])
        fixed = "\n".join(["## 【封装单元 1/2】", "duration: 10", "detailed_description:",
                           "[Shot 1] 她坐着。",
                           "## 【封装单元 2/2】", "duration: 10", "detailed_description:",
                           "[Shot 2] 她抬头。"])
        assert_hint_loop("feed.format.declared_over_cap", failing=failing, fixed=fixed, gate=gate)


# ================================================================ 素材配额（seam_ledger）
class SeamQuotaLoopTest(unittest.TestCase):
    def setUp(self):
        seam._QUOTA_WARNED = False

    def test_reference_overflow_drop_named_excess(self):
        # wan3-30 交付配额 8：12 条超额 → 把被点名的 4 条摘掉（减引用），留 8 条。
        gate = quota_gate(route="wan3-30")
        failing = ",".join("图%d" % n for n in range(1, 13))
        fixed = ",".join("图%d" % n for n in range(1, 9))
        assert_hint_loop("seam.quota.reference_overflow", failing=failing, fixed=fixed, gate=gate)


if __name__ == "__main__":
    unittest.main()