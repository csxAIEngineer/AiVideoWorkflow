# -*- coding: utf-8 -*-
"""A4 残留：``end/board_shots.py`` 与 ``end/intake.py`` 两处静默钳位改成结构化失败。

改前：两处都调 ``_clamp_duration(value, dialogue)``（不传 ``report``）→ 越窗秒数被
``max(4, min(clip_limit, x))`` **静默压掉**，而且**连路线都不问**（拿的是默认包的数），
45 秒路线上一镜 50s 会被压成 30s，下游谁也不知道少了 20 秒。

本文件钉四件事：

    ① 45 秒路线（``route.pack``）上一镜 50s：看板行落 **50**，不是 45、更不是 30；
    ② 同一处产出结构化失败（``owner`` + ``code`` 齐），且看板产物仍可 ``json.dumps``；
    ③ ``intake`` 同口径：旁白量换算出的时长越窗不被压小，失败可见（返回值 + WARNING）；
    ④ 兼容面逐格相同：不传 ``report`` 的旧调用、``_clamp_duration`` 的 ``report=None`` 分支、
       以及**窗内**的一切数字，一格没动。

两条出口都是「看板产物的 ``packing_failures`` 字段 + WARNING」：``spec.json`` 是 ``json.dumps``
直写，所以字段里放的是 JSON-safe 条目（``source`` 分账，board / intake 各刷自己那段），
``Failure`` 对象本身走 ``report`` 出参。顺带钉住一个边界：旁白并进**已有真实行**时 intake
根本不产秒数（既不新增数也不报失败）——那条静默错配留给下游封装门，见 ``test_f_...``。

全程离线，不碰别人名下的文件（判据本体在 ``end/workflow_from_spec.py``，这里只测接线）。

跑法（仓库根）：
    .venv-test/bin/python -m pytest tests/test_p2_clamp.py -q -o addopts= -p no:warnings
"""

import json
import unittest

from end.board_shots import (
    PACKING_FAILURES_KEY,
    PLACEHOLDER_PROMPT,
    apply_storyboard_shots,
    packing_failures,
    shots_from_storyboard,
)
from end.intake import bind_upload_references, merge_intake
from end.locks import clip_limit
from end.packing_gate import unit_window_for
from end.workflow_from_spec import MIN_SECONDS, _clamp_duration

MODEL = "h3"                       # 老项目身份：只为拿路线，判据在路线包里
WIDE = "happywan-45"               # 单段上限 45 的那条：50s 的落点最能证「没被压」
H3_CAP = float(clip_limit(model=MODEL))
WIDE_CAP = float(unit_window_for(locks={"route": {"pack": WIDE}}).get("unit_max") or 0)
LONG_NARRATION = "她在等最后一班车" * 25          # 200 字 → 旁白量 50s


def board(*rows):
    """分镜正文（Python 字面量，``storyboard_rows`` 吃得下）。"""
    return str(list(rows))


def row(number, seconds, **extra):
    item = {
        "shot_id": "镜头 %02d" % number,
        "duration_sec": seconds,
        "camera_spec": "全景",
        "visual_content": "她站在天台边上。",
        "dialogue": "无",
    }
    item.update(extra)
    return item


def upload(**extra):
    item = {"id": "U1", "title": "车站", "narration": "", "reading": "人物：女性，车站"}
    item.update(extra)
    return [item]


# ---------------------------------------------------------------- ①②：看板行
class BoardClampTest(unittest.TestCase):
    def test_a_fifty_second_row_stays_fifty(self):
        """① 核心断言：50s 的镜头跨度在 45 秒路线上**还是 50**。"""
        self.assertEqual(WIDE_CAP, 45.0, "路线包读不到，这条测试失去意义")
        report = []
        shots = shots_from_storyboard(board(row(7, 50)), [], locks={"route": {"pack": WIDE}},
                                      report=report)
        self.assertEqual([shot["duration"] for shot in shots], [50], shots)
        self.assertEqual(shots[0]["duration"], 50)
        self.assertNotEqual(shots[0]["duration"], WIDE_CAP, "还在压数就不叫去 clamp")
        self.assertNotEqual(shots[0]["duration"], H3_CAP, "按默认包压掉了才更糟")
        self.assertEqual(len(shots), 1, "不许把行丢掉")

    def test_b_failure_is_structured_and_routed_to_storyboard(self):
        """② 越窗产出 ``Failure``：owner（L4 escalate 的路由键）+ code（G1 时长窗）齐。"""
        report = []
        shots_from_storyboard(board(row(7, 50)), [], locks={"route": {"pack": WIDE}}, report=report)
        self.assertEqual(len(report), 1, [f.line() for f in report])
        failure = report[0]
        self.assertEqual(failure.owner, "storyboard", failure.line())
        self.assertEqual(failure.code, "EXT-PACK-01", failure.line())
        self.assertEqual(failure.scope, "镜头 S07", failure.line())
        self.assertIn("50", failure.message)
        self.assertIn("45", failure.fix_hint)

    def test_c_board_product_carries_the_failures(self):
        """看板产物的 ``packing_failures`` 字段（``skeleton[...]`` 的同款命名）＝给人看的那一份。"""
        spec = apply_storyboard_shots({
            "storyboard": board(row(7, 50), row(8, 12)),
            "assets": [],
            "shots": [],
            "locks": {"route": {"pack": WIDE}},
        })
        self.assertEqual([shot["id"] for shot in spec["shots"]], ["S07", "S08"])
        self.assertEqual([shot["duration"] for shot in spec["shots"]], [50, 12],
                         "越窗的那行不压，窗内的那行一律不动")
        listed = packing_failures(spec)
        self.assertEqual([(e["source"], e["owner"], e["code"]) for e in listed],
                         [("board", "storyboard", "EXT-PACK-01")], listed)
        self.assertEqual(listed[0]["scope"], "镜头 S07", listed)
        # spec.json 是 json.dumps 直写：字段必须是 JSON-safe 的，不能塞 dataclass 对象。
        json.dumps(spec, ensure_ascii=False)

    def test_d_clean_board_writes_no_field(self):
        """窗内的看板不凭空多一个字段——健康项目产物形状不变。"""
        spec = apply_storyboard_shots({
            "storyboard": board(row(1, 20)), "assets": [], "shots": [],
            "locks": {"route": {"pack": WIDE}},
        })
        self.assertEqual(spec["shots"][0]["duration"], 20)
        self.assertNotIn(PACKING_FAILURES_KEY, spec)

    def test_e_stale_board_ledger_dies_with_the_rows_it_described(self):
        """画布换成用户真实行后，本层旧账跟着撤掉——不留下一次运行还挂着上一次的红灯。"""
        dirty = apply_storyboard_shots({
            "storyboard": board(row(7, 50)), "assets": [], "shots": [],
            "locks": {"route": {"pack": WIDE}},
        })
        self.assertTrue(packing_failures(dirty))
        real = dict(dirty)
        real["shots"] = [{"id": "S07", "duration": 50, "prompt": "用户自己写的镜头正文",
                          "images": [], "dialogue": ""}]
        clean = apply_storyboard_shots(real)
        self.assertEqual(packing_failures(clean), [])
        self.assertNotIn(PACKING_FAILURES_KEY, clean)

    def test_f_placeholder_canvas_is_still_rewritten(self):
        """去钳位没动既有语义：占位画布仍旧被分镜行重写，窗内的数一字不改。"""
        spec = apply_storyboard_shots({
            "storyboard": board(row(1, 12)), "assets": [],
            "shots": [{"id": "S01", "prompt": PLACEHOLDER_PROMPT, "images": ["U1"]}],
            "locks": {"route": {"pack": WIDE}},
        })
        self.assertEqual([shot["duration"] for shot in spec["shots"]], [12])
        self.assertIn("她站在天台边上", spec["shots"][0]["prompt"])
        self.assertNotIn(PACKING_FAILURES_KEY, spec)


# ---------------------------------------------------------------- ③：intake
class IntakeClampTest(unittest.TestCase):
    def test_a_narration_span_is_not_shrunk(self):
        """③ 旁白量越窗：占位那一镜保留 50，不再被压成 45／30。"""
        self.assertEqual(WIDE_CAP, 45.0, "路线包读不到，这条测试失去意义")
        report = []
        spec = bind_upload_references({"assets": [], "shots": [], "locks": {"route": {"pack": WIDE}}},
                                      upload(narration=LONG_NARRATION), report=report)
        self.assertEqual([shot["duration"] for shot in spec["shots"]], [50], spec["shots"])
        self.assertGreater(spec["shots"][0]["duration"], WIDE_CAP)

    def test_b_failure_reaches_the_return_value(self):
        """失败跟着返回值出来：``report`` 里是 ``Failure``，spec 上是 JSON-safe 的账。"""
        report = []
        spec = bind_upload_references({"assets": [], "shots": [], "locks": {"route": {"pack": WIDE}}},
                                      upload(narration=LONG_NARRATION), report=report)
        self.assertEqual([(f.owner, f.code, f.scope) for f in report],
                         [("storyboard", "EXT-PACK-01", "素材 U1 旁白占位")], [f.line() for f in report])
        listed = packing_failures(spec)
        self.assertEqual([(e["source"], e["owner"], e["code"]) for e in listed],
                         [("intake", "storyboard", "EXT-PACK-01")], listed)
        self.assertIn("50", listed[0]["message"])
        json.dumps(spec, ensure_ascii=False)

    def test_c_intake_and_board_ledgers_do_not_clobber_each_other(self):
        """同一份 spec 上两段账各写各的：谁刷新都不抹掉别人那一段。"""
        stamped = apply_storyboard_shots({
            "storyboard": board(row(7, 50)), "assets": [], "shots": [],
            "locks": {"route": {"pack": WIDE}},
        })
        spec = dict(stamped)
        # 画布空着（还没有行），intake 才会自己补那一镜；有真实行时这条路径压根不跑。
        spec["shots"] = []
        merged = merge_intake(spec, upload(narration=LONG_NARRATION))
        self.assertEqual([e["source"] for e in packing_failures(merged)], ["board", "intake"],
                         merged.get(PACKING_FAILURES_KEY))
        self.assertEqual([e["code"] for e in packing_failures(merged)],
                         ["EXT-PACK-01", "EXT-PACK-01"], merged.get(PACKING_FAILURES_KEY))
        # 反向：本层这次没命中 → 只撤自己那段，看板那段还在。
        again = bind_upload_references(dict(merged), upload(narration="她在等车"))
        self.assertEqual([e["source"] for e in packing_failures(again)], ["board"],
                         again.get(PACKING_FAILURES_KEY))
        json.dumps(again, ensure_ascii=False)

    def test_d_no_uploads_clears_the_intake_section_only(self):
        spec = merge_intake({"assets": [], "shots": [], "locks": {"route": {"pack": WIDE}}},
                            upload(narration=LONG_NARRATION))
        self.assertEqual([e["source"] for e in packing_failures(spec)], ["intake"])
        cleared = bind_upload_references(dict(spec), [], extra_ids=None)
        self.assertEqual(packing_failures(cleared), [])
        self.assertNotIn(PACKING_FAILURES_KEY, cleared)

    def test_e_placeholder_still_four_seconds_when_there_is_nothing_to_measure(self):
        """立项占位的 4s 口径留着（docs/p2-packing-migration.md §3-S1）：没旁白就没得换算。"""
        empty = merge_intake({"assets": [], "shots": []}, upload(narration=""))
        self.assertEqual([shot["duration"] for shot in empty["shots"]], [MIN_SECONDS])
        self.assertEqual(packing_failures(empty), [])

    def test_f_narration_on_a_real_row_owns_no_duration(self):
        """边界（写进回报，交 lead 裁定要不要跟进）：旁白并进**已有真实行**时 intake 不产秒数，
        也就既不新增数、也不报失败——这一镜的「台词量装不装得下」由下游封装门去看。"""
        report = []
        spec = bind_upload_references({
            "assets": [], "shots": [{"id": "S01", "prompt": "用户写的镜头正文", "images": []}],
            "locks": {"route": {"pack": WIDE}},
        }, upload(narration=LONG_NARRATION), report=report)
        self.assertEqual(report, [])
        self.assertNotIn(PACKING_FAILURES_KEY, spec)
        self.assertEqual(spec["shots"][0]["narration"], LONG_NARRATION)
        self.assertIsNone(spec["shots"][0].get("duration"))


# ---------------------------------------------------------------- ④：兼容面
class LegacyCompatTest(unittest.TestCase):
    """老项目（``model="h3"``、无 route）一格不许变：兼容分支是别人路径的保命阀。"""

    GRID = (0, 1, 3, 4, 12, 20, 29, 30, 31, 45, 50, 60, 300)

    def test_a_legacy_call_shape_still_returns_the_old_number(self):
        """不传 ``report`` 的旧调用（``shots_from_storyboard(board, assets)``）逐格相同。"""
        cap = float(clip_limit())                      # 旧代码根本没问路线 → 默认包
        for seconds in self.GRID:
            shots = shots_from_storyboard(board(row(1, seconds)), [])
            self.assertEqual(shots[0]["duration"], max(MIN_SECONDS, min(cap, int(seconds))),
                             "改前公式 = max(4, min(clip_limit, x))，落点 %ss" % seconds)
            self.assertNotIn(PACKING_FAILURES_KEY, shots[0])

    def test_b_report_none_branch_of_the_helper_is_untouched(self):
        """``_clamp_duration`` 的 ``report=None`` 分支一个字没删（h3 与无锁两种取数）。"""
        for model in (MODEL, None):
            cap = float(clip_limit(model=model))
            report = []
            self.assertEqual(_clamp_duration(500, locks={"model": model}), cap)
            self.assertEqual(_clamp_duration(2, locks={"model": model}), MIN_SECONDS)
            self.assertEqual(_clamp_duration(None, "", locks={"model": model}), MIN_SECONDS)
            self.assertEqual(_clamp_duration(500, locks={"model": model}, report=report), 500)
            self.assertEqual(len(report), 1, [f.line() for f in report])

    def test_c_in_window_rows_are_identical_on_both_paths(self):
        """窗内的数字两条路径一模一样：去钳位只影响越窗，不动健康项目。"""
        for seconds in (4, 12, 20, 29, 30):
            old = shots_from_storyboard(board(row(1, seconds)), [])[0]["duration"]
            report = []
            new = shots_from_storyboard(board(row(1, seconds)), [], locks={"model": MODEL},
                                        report=report)[0]["duration"]
            self.assertEqual(new, old, seconds)
            self.assertEqual(report, [], [f.line() for f in report])

    def test_d_legacy_dialogue_estimate_still_lifts_and_shrinks(self):
        """台词量那条换算（行没写秒数时）：旧调用仍旧上抬到 4／下压到上限，一格未改。"""
        long_line = "这是一段相当长的中文台词用来测试钳位上界" * 12
        cap = float(clip_limit())
        estimate = shots_from_storyboard(board(row(1, None, dialogue=long_line)), [])[0]["duration"]
        self.assertEqual(estimate, cap, "旧口径：台词量越上限照压")
        self.assertGreater(
            _clamp_duration(None, long_line, locks={"model": MODEL}, report=[]), cap,
            "同一句台词在严格口径下不再被压（对照，证明旧数字确实是压出来的）",
        )
        self.assertEqual(shots_from_storyboard(board(row(1, 1, dialogue="短")), [])[0]["duration"],
                         MIN_SECONDS)
        self.assertEqual(shots_from_storyboard(board(row(1, None, dialogue="短")), [])[0]["duration"],
                         MIN_SECONDS)

    def test_e_h3_project_in_window_writes_no_field(self):
        """h3、无 route 的老项目在窗内：spec 形状与改前完全一致（不多不少一个键）。"""
        before = {"storyboard": board(row(1, 12), row(2, 8)), "assets": [], "shots": [],
                  "locks": {"model": MODEL}}
        after = apply_storyboard_shots(before)
        self.assertEqual([shot["duration"] for shot in after["shots"]], [12, 8])
        self.assertEqual(sorted(after), sorted(before))


if __name__ == "__main__":
    unittest.main()
