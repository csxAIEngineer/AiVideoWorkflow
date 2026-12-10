# -*- coding: utf-8 -*-
"""P4 机检必须**消费** ``spec["packing_failures"]``（记账必须有消费者）。

触发这件事的实测事故（项目 ``79e5e6284835``，全离线复现）：

    资产有 ``图1…图10`` 共 10 个；分镜只把 ``图1…图9`` 挂进镜头参考素材栏（``图10`` 没被任何
    镜头引用）；封装稿的「参考素材引用」段却写了 ``图1…图10``。厂商按**位置**记编号 → 稿里的
    ``图10`` 指向一个不存在的位置。``apply_feed_binding`` 把这条记进了账（``source=
    board_numbering``、``owner=feed``、``code=EXT-PACK-05``），**但机检一处都没读它** →
    项目带着错误引用一路出片完成。

本文件钉六件事：

    ① 那条账进得了机检：FAIL 行 + 退出码非 0（并用未改动的 ``check_stage`` 证明流水线真停下）；
    ② 只有 warning 的账不抬成失败（沿用「只有警告不算失败」的既有口径）；
    ③ ``owner=storyboard`` 的账**不触发封装返修**：复用 ``gates.packing_gate_lines`` 的既有分级
       ——单元号摘成「本单元」，行尾带 L4 escalate 的路由句，封装层没有可改的那一格；
    ④ 幂等：同一条账连过两轮机检 / 两个来源记到同一格，FAIL 不累加（按 ``(code, scope)`` 去重）；
    ④b 账过期（稿已改掉 / 镜头已挂上）→ 降级成可见的 WARN，不拿旧账空点封装返修环；
    ⑤ 老项目（键不存在 / 空账 / 坏形状）→ 输出与改前**逐字相同**（与改名前的函数体 ``_check_feed_cli`` 比）；
    ⑥ 消费者守卫：``spec["packing_failures"]`` 的每个 source 都必须至少有一个消费者——
       记账处（调 ``record_packing_failures`` 的模块里的 ``*_SOURCE`` 常量）与消费登记表两头扫，
       再逐个 source 走一遍行为（真出 FAIL）。以后新增 source 忘了接线，当场红，而不是等一次真跑。

全程离线：不起服务、不联网、不跑全量。

跑法（仓库根）：
    .venv-test/bin/python -m pytest tests/test_gate_consume.py -q -o addopts= -p no:warnings
"""

import ast
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from end.board_shots import (
    PACKING_FAILURES_KEY as BOARD_KEY,
)
from end.board_shots import (
    apply_feed_binding,
    packing_failures,
)
from end.gates import (
    PACKING_FAILURES_KEY,
    PACKING_FAILURE_SOURCES,
    _check_feed_cli,
    check_feed,
    consume_recorded_failures,
    consume_packing_failures,
    load_project_spec,
    packing_failure_records,
    with_packing_failure_records,
)
from end.packing_gate import GATE_CODES, OWNER_BOARD, OWNER_FEED

ROOT = Path(__file__).resolve().parents[1]
REAL_PROJECT = ROOT / "data" / "web_projects" / "79e5e6284835"
BLOCKING = {str(code) for code in GATE_CODES.values()}

# ---------------------------------------------------------------- 真实案例（79e5e6284835 的忠实副本）
# 10 个资产 / 镜头挂 9 个 / 稿面引用 10 个。文案取自该项目 ``_内部_/feed.md`` 的紧凑版。
FEED_CITES_TEN = """## 【封装单元 1/1】
duration: 45
总体描述:
竖屏9:16游戏广告，玩家手部高速点击消除坠落水果并开启宝箱。
参考素材引用:
图1, 图2, 图3, 图4, 图5, 图6, 图7, 图8, 图9, 图10
分镜:
分镜1（00:00.000-00:08.000）：
全景固定机位，水果如流星雨般坠落，手快速点击三个红苹果，出现连击特效文字。
分镜2（00:08.000-00:16.000）：
中景微推，大量水果密集下落，背景云雾加速流动。
台词:
旁白（画外男声，急切）：“别停！手速拉满！”
音效 / BGM:
快节奏电子鼓点贯穿全程。
风格 / 情绪:
画面风格：次世代国漫3D半写实 · PBR丝绸金玉 · 丁达尔云雾。
负向清单:
不要字幕、不要水印
"""

_TITLES = (
    "玩家手部（角色）", "红苹果（角色）", "香蕉（角色）", "橙子（角色）", "葡萄（角色）",
    "金色宝箱（角色）", "金币（角色）", "钻石（角色）", "游戏界面视角·无时间（母版）",
    "游戏界面视角·无时间（九宫格）",
)


def assets_ten():
    return [{"id": "图%d" % n, "title": _TITLES[n - 1], "subject": _TITLES[n - 1],
             "prompt": _TITLES[n - 1], "references": []} for n in range(1, 11)]


def shots_mount(nth, feed=FEED_CITES_TEN):
    """六镜，每镜只挂 ``图1…图nth``（= 事故现场：挂 9 引 10）。"""
    return [{"id": "S%02d" % i, "duration": 8, "prompt": "镜头正文 %d" % i, "dialogue": "",
             "images": ["图%d" % n for n in range(1, nth + 1)]} for i in range(1, 7)]


def real_case_spec():
    """走**记账处**产账，不手搓条目：这样测的是「写了有人读」整条链。"""
    return apply_feed_binding({"assets": assets_ten(), "shots": shots_mount(9), "feed": FEED_CITES_TEN})


def project(feed_text=FEED_CITES_TEN, spec=None):
    """造一个 ``<项目>/_内部_/feed.md`` + ``<项目>/spec.json`` 的项目目录形状。"""
    folder = Path(tempfile.mkdtemp(prefix="gate-consume-"))
    internal = folder / "_内部_"
    internal.mkdir(parents=True)
    path = internal / "feed.md"
    path.write_text(feed_text, encoding="utf-8")
    if spec is not None:
        (folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return folder, path


def book(spec, source="board_numbering", owner=OWNER_FEED, code="EXT-PACK-05",
         scope="封装单元 1/1", message=None, fix_hint="按 media 顺序改引用行"):
    """直接搓一本账（②③④⑥ 只测消费，不重走记账处）。"""
    return {PACKING_FAILURES_KEY: [{"source": source, "owner": owner, "code": code,
                                    "message": message or "提示词引用 图10（本单元 media 只有 9 个 "
                                    "reference_image 槽）→ 厂商按位置会把别的素材当成它",
                                    "scope": scope, "fix_hint": fix_hint}]}


def fail_lines(report):
    return [line for line in str(report or "").splitlines() if "[-] FAIL" in line]


# ================================================================ ①：那条账进得了机检
class BlocksTheRealCaseTest(unittest.TestCase):
    def test_a_the_book_records_the_divergence(self):
        """先钉住记账处确实在记（本文件测的是消费，别把两件事混在一起红）。"""
        spec = real_case_spec()
        listed = packing_failures(spec)
        self.assertEqual([(e["source"], e["owner"], e["code"]) for e in listed],
                         [("board_numbering", "feed", "EXT-PACK-05")], listed)

    def test_b_machine_check_now_fails(self):
        spec = real_case_spec()
        _folder, path = project(spec=spec)
        code, report = check_feed(path, "h3", "M1", "1")
        self.assertNotEqual(code, 0, report)
        self.assertEqual(len(fail_lines(report)), 1, report)
        line = fail_lines(report)[0]
        self.assertIn("[EXT-PACK-05] owner=feed", line)
        self.assertIn("图10", line)
        self.assertIn("修订：", line)                     # fix_hint 必须在行上

    def test_c_the_fail_line_names_the_cell_to_edit(self):
        """不许只说「编号不对」：行里要点得到「改哪一格」与两条正解。"""
        spec = real_case_spec()
        _folder, path = project(spec=spec)
        _code, report = check_feed(path, "h3", "M1", "1")
        self.assertIn("落点：", report)
        self.assertIn("图10「游戏界面视角·无时间（九宫格）」", report)   # 指名是哪个资产
        self.assertIn("没有任何镜头把它挂进参考素材栏", report)
        self.assertIn("回 P3 分镜", report)                              # 正解 ①
        self.assertIn("参考素材引用", report)                            # 正解 ②（改稿面引用）
        self.assertIn("图1…图9", report)                                 # 实际存在的是 9 张

    def test_d_stage_gate_actually_stops(self):
        """未改动的 ``check_stage`` 走的是 ``stage_runner.check_feed``：拦截必须在门的结果里。"""
        from end.stage_gates import check_stage

        spec = real_case_spec()
        folder, _path = project(spec=spec)
        passed, report = check_stage(folder, "feed", {"model": "h3", "material_mode": "M1",
                                                      "track": "1"}, "测试项目")
        self.assertFalse(passed, report)
        self.assertIn("图10", report)
        self.assertIn("落点：", report)

    def test_e_spec_can_be_handed_in_explicitly(self):
        """调用方手上有账时直接交账（``stage_runner._finish`` 那条路径）。"""
        spec = real_case_spec()
        _folder, path = project()                        # 目录里不写 spec.json
        code, report = check_feed(path, "h3", "M1", "1", spec=spec)
        self.assertNotEqual(code, 0, report)
        self.assertIn("[-] FAIL: [EXT-PACK-05] owner=feed", report)

    @unittest.skipUnless((REAL_PROJECT / "_内部_" / "feed.md").is_file(),
                         "依赖本机未跟踪的实盘项目 79e5e6284835")
    def test_f_the_live_project_copies_fail(self):
        target = Path(tempfile.mkdtemp(prefix="gate-consume-live-")) / "proj"
        shutil.copytree(REAL_PROJECT, target, ignore=shutil.ignore_patterns("debug", "outputs"))
        path = target / "_内部_" / "feed.md"
        self.assertEqual(_check_feed_cli(path, "h3", "M1", "1")[0], 0, "改前它本该放行（事故本体）")
        code, report = check_feed(path, "h3", "M1", "1")
        self.assertNotEqual(code, 0, report)
        self.assertIn("图10", report)


# ================================================================ ②：只有 warning 不算失败
class WarningsAreNotFailuresTest(unittest.TestCase):
    def test_a_unregistered_code_stays_a_warning(self):
        """``REF-ORDER`` 没登记进 ``GATE_CODES``：可见，但不拦人（既有分级，不许抬成 FAIL）。"""
        from end.board_shots import REFERENCE_ORDER_HINT_CODE

        spec = book(real_case_spec(), code=REFERENCE_ORDER_HINT_CODE,
                    message="图 类编号的出现顺序与 media 数组不一致：图2、图1")
        merged = with_packing_failure_records((0, "PASSED"), spec, text=FEED_CITES_TEN)
        self.assertEqual(merged[0], 0, merged)
        self.assertEqual(fail_lines(merged[1]), [], merged[1])
        self.assertIn("[-] WARN: [%s] owner=feed" % REFERENCE_ORDER_HINT_CODE, merged[1])

    def test_b_unknown_owner_stays_a_warning(self):
        spec = book(real_case_spec(), owner="semantic", code="EXT-PACK-05")
        merged = with_packing_failure_records((0, "PASSED"), spec, text=FEED_CITES_TEN)
        self.assertEqual(merged[0], 0, merged)
        self.assertIn("[-] WARN: [EXT-PACK-05] owner=semantic", merged[1])

    def test_c_a_clean_draft_with_nothing_on_the_book_passes(self):
        """10 资产 / 挂 10 / 引 10：记账处不产账，机检也不凭空多行。"""
        spec = apply_feed_binding({"assets": assets_ten(), "shots": shots_mount(10),
                                   "feed": FEED_CITES_TEN})
        self.assertEqual(packing_failures(spec), [])
        _folder, path = project(spec=spec)
        code, report = check_feed(path, "h3", "M1", "1")
        self.assertEqual((code, report), _check_feed_cli(path, "h3", "M1", "1"))
        self.assertEqual(fail_lines(report), [])


# ================================================================ ③：storyboard 的账不点封装返修
class StoryboardRoutingTest(unittest.TestCase):
    def test_a_no_packing_unit_target(self):
        """既有分级：owner=storyboard 摘掉单元号 + 带 L4 路由句——封装层没有可改的那一格。"""
        spec = book(real_case_spec(), source="intake", owner=OWNER_BOARD, code="EXT-PACK-01",
                    scope="镜头 S07", message="单镜 50s 越本路线单段上限 45s（封装单元 2/3 里装不下）",
                    fix_hint="把这一镜拆成两镜，或压旁白；应急档没开，本层不代拆")
        merged = with_packing_failure_records((0, ""), spec, text=FEED_CITES_TEN)
        line = merged[1]
        self.assertIn("路由：storyboard（L4 escalate，封装层不重试）", line)
        self.assertIn("修订：把这一镜拆成两镜，或压旁白", line)   # 既有 fix_hint 原样带上
        self.assertIn("本单元", line)                       # 单元号被摘成「本单元」
        self.assertNotRegex(line, r"(?:封装单元|投喂单元)\s*\d+\s*/\s*\d+")
        self.assertNotRegex(line, r"\[\s*段\s*\d+\s*\]")   # 不指封装单元格 → 不点封装返修循环

    def test_b_the_cell_named_is_the_storyboard_duration(self):
        spec = book(real_case_spec(), source="board_numbering", owner=OWNER_BOARD,
                    code="EXT-PACK-01", scope="镜头 S07", message="单镜 50s 越窗")
        _code, report = with_packing_failure_records((0, ""), spec, text=FEED_CITES_TEN)
        self.assertIn("落点：镜头 S07 的时长格越了本路线单段窗", report)
        self.assertIn("封装层不替你改秒数", report)

    def test_c_feed_owned_entries_are_the_ones_merged_into_the_fail_list(self):
        """同一份账里两类并存：feed 的那条进 FAIL，storyboard 的那条只带路由句。"""
        spec = {PACKING_FAILURES_KEY: [
            {"source": "board_numbering", "owner": OWNER_FEED, "code": "EXT-PACK-05",
             "message": "提示词引用 图10（本单元 media 只有 9 个 reference_image 槽）",
             "scope": "封装单元 1/1", "fix_hint": "删掉没挂上的引用"},
            {"source": "intake", "owner": OWNER_BOARD, "code": "EXT-PACK-01",
             "message": "旁白量 50s 越窗", "scope": "素材 U1 旁白占位", "fix_hint": "压旁白"},
        ]}
        _code, report = with_packing_failure_records((0, ""), spec, text=FEED_CITES_TEN)
        self.assertEqual(len(fail_lines(report)), 2, report)   # 两条都在（各自分级），没有第三条
        self.assertIn("[EXT-PACK-05] owner=feed", report)
        self.assertIn("[EXT-PACK-01] owner=storyboard", report)


# ================================================================ ④：幂等
class IdempotencyTest(unittest.TestCase):
    def test_a_two_rounds_do_not_accumulate(self):
        spec = real_case_spec()
        _folder, path = project(spec=spec)
        first = check_feed(path, "h3", "M1", "1")
        second = check_feed(path, "h3", "M1", "1")
        self.assertEqual(first, second)
        self.assertEqual(len(fail_lines(first[1])), 1, first[1])

    def test_b_merging_the_same_book_twice_changes_nothing(self):
        spec = real_case_spec()
        once = with_packing_failure_records((0, "PASSED"), spec, text=FEED_CITES_TEN)
        twice = with_packing_failure_records(once, spec, text=FEED_CITES_TEN)
        self.assertEqual(once, twice)
        self.assertEqual(len(fail_lines(twice[1])), 1, twice[1])

    def test_c_two_sources_naming_the_same_cell_yield_one_fail(self):
        """``board_numbering`` 与 ``submit_media`` 对同一格各记一笔 → 只出一条 FAIL。"""
        entry = {"source": "submit_media", "owner": OWNER_FEED, "code": "EXT-PACK-05",
                 "message": "提示词引用 图10（本单元 media 只有 9 个 reference_image 槽）→ "
                            "厂商按位置会把别的素材当成它",
                 "scope": "封装单元 1/1", "fix_hint": "先减引用再提交"}
        spec = real_case_spec()
        spec[PACKING_FAILURES_KEY] = list(spec[PACKING_FAILURES_KEY]) + [entry]
        _folder, path = project(spec=spec)
        code, report = check_feed(path, "h3", "M1", "1")
        self.assertNotEqual(code, 0, report)
        self.assertEqual(len([line for line in fail_lines(report) if "[EXT-PACK-05]" in line]), 1,
                         report)
        self.assertEqual(len(consume_packing_failures(spec, text=FEED_CITES_TEN)), 1)

    def test_d_an_already_printed_cell_is_not_printed_again(self):
        """CLI 自己已经印过同一格（同头）时不重复追加——去重键是 code+scope 那一段头。"""
        spec = real_case_spec()
        printed = with_packing_failure_records((1, "[-] 其它 FAIL"), spec, text=FEED_CITES_TEN)
        again = with_packing_failure_records(printed, spec, text=FEED_CITES_TEN)
        self.assertEqual(printed, again)
        head = printed[1].splitlines()[1].split("：", 1)[0]
        self.assertEqual(sum(1 for line in printed[1].splitlines() if line.startswith(head)), 1,
                         printed[1])


# ================================================================ ④b：账过期不空点返修环
class StaleBookTest(unittest.TestCase):
    """账在 ``store_stage`` 时才刷新；模型已经把 图10 改掉了，拿旧账接着拦 = 白烧调用。"""

    def test_a_draft_that_stopped_citing_it_is_not_blocked(self):
        spec = real_case_spec()
        clean = FEED_CITES_TEN.replace(", 图10", "")
        code, report = with_packing_failure_records((0, "PASSED"), spec, text=clean)
        self.assertEqual(code, 0, report)
        self.assertEqual(fail_lines(report), [], report)
        self.assertIn("[PACK-BOOK-STALE]", report)      # 降级成可见的 WARN，不是静默吞账
        self.assertIn("图10", report)

    def test_b_mounted_asset_is_not_blocked(self):
        spec = real_case_spec()
        spec["shots"] = shots_mount(10)                 # 用户回 P3 把 图10 挂上了
        code, report = with_packing_failure_records((0, "PASSED"), spec, text=FEED_CITES_TEN)
        self.assertEqual(code, 0, report)
        self.assertEqual(fail_lines(report), [], report)
        self.assertIn("下一次 store 会重跑看板对账自动销账", report)

    def test_c_the_loop_passes_once_the_draft_is_fixed(self):
        """端到端：改掉稿面引用后 ``check_feed`` 交回 CLI 的原判（0），不拖着多烧一轮。"""
        spec = real_case_spec()
        clean = FEED_CITES_TEN.replace(", 图10", "")
        _folder, path = project(feed_text=clean, spec=spec)
        self.assertEqual(_check_feed_cli(path, "h3", "M1", "1")[0], 0)
        self.assertEqual(check_feed(path, "h3", "M1", "1")[0], 0)

    def test_d_unnamable_records_still_block(self):
        """账里点不出编号（顺序分叉那类）→ 复核不了，照账拦：宁可拦，不放过。"""
        spec = book({}, source="board_numbering", owner=OWNER_FEED, code="EXT-PACK-05",
                    message="参考素材编号与 media 顺序分叉：第 2 位 = 图1——厂商按位置记编号",
                    fix_hint="按 media 顺序改写引用行")
        code, report = with_packing_failure_records((0, "PASSED"), spec, text=FEED_CITES_TEN)
        self.assertEqual(code, 1, report)
        self.assertIn("[EXT-PACK-05] owner=feed", report)


# ================================================================ ⑤：老项目逐字不变
class LegacyProjectTest(unittest.TestCase):
    def _assert_verbatim(self, spec):
        _folder, path = project(spec=spec)
        baseline = _check_feed_cli(path, "h3", "M1", "1")     # 改名前的那份函数体 = 改前行为
        self.assertEqual(check_feed(path, "h3", "M1", "1"), baseline)
        self.assertEqual(consume_recorded_failures(baseline, path), baseline)

    def test_a_missing_key_is_verbatim(self):
        self._assert_verbatim({"assets": assets_ten(), "shots": shots_mount(9),
                               "feed": FEED_CITES_TEN})

    def test_b_absent_spec_file_is_verbatim(self):
        folder = Path(tempfile.mkdtemp(prefix="gate-consume-"))
        internal = folder / "_内部_"
        internal.mkdir()
        path = internal / "feed.md"
        path.write_text(FEED_CITES_TEN, encoding="utf-8")
        self.assertEqual(load_project_spec(path), {})
        self.assertEqual(check_feed(path, "h3", "M1", "1"), _check_feed_cli(path, "h3", "M1", "1"))

    def test_c_empty_book_is_verbatim(self):
        self._assert_verbatim({PACKING_FAILURES_KEY: []})

    def test_d_malformed_entries_are_verbatim(self):
        self._assert_verbatim({PACKING_FAILURES_KEY: ["不是 dict", {"owner": "feed"},
                                                     {"source": "brand_new_source",
                                                      "owner": "feed", "code": "EXT-PACK-05",
                                                      "message": "没人接线的账", "scope": "",
                                                      "fix_hint": ""}]})
        self.assertEqual(packing_failure_records(
            {PACKING_FAILURES_KEY: [{"source": "brand_new_source", "owner": "feed",
                                     "code": "EXT-PACK-05", "message": "没人接线的账"}]}), [])


# ================================================================ ⑥：记账必须有消费者
def recorded_sources():
    """扫全仓：凡是调 ``record_packing_failures`` 的模块里声明的 ``*_SOURCE`` 常量。"""
    found = {}
    for base in (ROOT / "end", ROOT / "Agents", ROOT):
        targets = [base] if base == ROOT else list(base.rglob("*.py"))
        for path in targets:
            if path.name.startswith("test_") or path.is_dir():
                continue
            text = path.read_text(encoding="utf-8")
            if "record_packing_failures" not in text:
                continue
            for node in ast.parse(text).body:
                if not isinstance(node, ast.Assign):
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.endswith("_SOURCE"):
                        if isinstance(node.value, ast.Str):
                            found.setdefault(node.value.s, []).append(
                                path.relative_to(ROOT).as_posix())
    return found


class ConsumerGuardTest(unittest.TestCase):
    """根因是**写了数据没人读**：新增 source 却忘了接线，当场红。"""

    def test_a_every_source_that_books_has_a_consumer(self):
        sources = recorded_sources()
        self.assertTrue(sources, "扫不到任何 *_SOURCE：守卫本身失效了")
        self.assertIn("board_numbering", sources)
        self.assertIn("intake", sources)
        self.assertIn("submit_media", sources)
        missing = sorted(source for source in sources if source not in PACKING_FAILURE_SOURCES)
        self.assertEqual(missing, [], "这些记账来源没有消费者：%s（在 end/gates.py 的 "
                                      "PACKING_FAILURE_SOURCES 里登记并接进 check_feed）"
                         % ", ".join("%s ← %s" % (s, "/".join(sources[s])) for s in missing))

    def test_b_no_dead_registry_entries(self):
        stale = sorted(source for source in PACKING_FAILURE_SOURCES if source not in recorded_sources())
        self.assertEqual(stale, [], "登记表里有没人记的 source：%s" % ", ".join(stale))

    def test_c_each_source_really_blocks(self):
        """被登记不等于被消费：每个 source 单独走一遍，必须出 FAIL、退出码非 0。"""
        for source in sorted(PACKING_FAILURE_SOURCES):
            spec = book({}, source=source, owner=OWNER_FEED, code="EXT-PACK-05")
            code, report = with_packing_failure_records((0, ""), spec, text=FEED_CITES_TEN)
            self.assertNotEqual(code, 0, "%s 的账没有拦住人：%s" % (source, report))
            self.assertTrue(fail_lines(report), "%s 的账没有 FAIL 行：%s" % (source, report))

    def test_d_the_consumer_is_wired_into_check_feed(self):
        """消费点不许哪天被摘掉：``check_feed`` 的函数体里必须真的调它。"""
        import inspect

        body = inspect.getsource(check_feed)
        self.assertIn("consume_recorded_failures", body)

    def test_e_the_key_name_is_the_same_single_source(self):
        """账本键与记账处同名（两张账 = 又一次「记了没人读」）。"""
        self.assertEqual(BOARD_KEY, PACKING_FAILURES_KEY)

    def test_f_blocking_codes_come_from_the_existing_registry(self):
        """本文件用的码必须是既有的 FAIL 集合里的，别新造一套 severity。"""
        self.assertIn("EXT-PACK-05", BLOCKING)
        self.assertIn("EXT-PACK-01", BLOCKING)
        self.assertNotIn("REF-ORDER", BLOCKING)


if __name__ == "__main__":
    unittest.main()


class DedupByClassTest(unittest.TestCase):
    """去重键必须含"素材类"：同单元的图类账与视频类账是**两个问题**。"""

    def _entry(self, message, scope="封装单元 1/1", source="board_numbering"):
        return {"source": source, "owner": "feed", "code": "EXT-PACK-05",
                "message": message, "scope": scope, "fix_hint": "修订"}

    def test_a_two_classes_in_one_unit_both_reach_the_report(self):
        from end.gates import consume_packing_failures

        failures = consume_packing_failures({
            "packing_failures": [
                self._entry("参考素材未挂：提示词引用 图10（图册有、镜头没挂）"),
                self._entry("参考素材未挂：提示词引用 视频3（图册有、镜头没挂）"),
            ]}, "")
        self.assertEqual(2, len(failures),
                         "两类各一条，吞掉任何一条都是漏报：%s" % [f.message for f in failures])

    def test_b_same_class_from_two_sources_still_collapses(self):
        """幂等不能因为加了类就被放宽：同一个问题被两处记下只留一条。"""
        from end.gates import consume_packing_failures

        same = "参考素材未挂：提示词引用 图10（图册有、镜头没挂）"
        failures = consume_packing_failures({
            "packing_failures": [self._entry(same, source="board_numbering"),
                                 self._entry(same, source="submit_media")]}, "")
        self.assertEqual(1, len(failures))

    def test_c_duration_entries_are_unchanged_by_the_class_key(self):
        """时长类账认不出类 → 键里是空串，行为与改前逐字相同（不许顺手分条）。"""
        from end.gates import consume_packing_failures

        entries = [self._entry("旁白占位时长越窗", source="intake"),
                   self._entry("旁白占位时长越窗", source="intake")]
        self.assertEqual(1, len(consume_packing_failures({"packing_failures": entries}, "")))
