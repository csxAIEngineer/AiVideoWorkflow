# -*- coding: utf-8 -*-
"""P2 交接「挂载」半边：A1 四道门进机检、A4 去 clamp、A5 回传留痕。

只测**接线**，不重测门本身（判据在 ``tests/test_ws3_packing.py``）。全程离线。

    .venv-test/bin/python -m pytest tests/test_p2_wire.py -q -o addopts= -p no:warnings
"""

import base64
import contextlib
import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import pytest

from end import gates
from end.packing_gate import Failure, unit_window_for
from end.workflow_from_spec import _clamp_duration, assemble_steps

MODEL = "h3"                                  # 只为拿路线身份；判据全在路线包里
CAP = float(unit_window_for(model=MODEL).get("unit_max") or 30)
WIDE = "happywan-45"                          # 单段上限 45 的那条：50s 落点最能证「没被压」
WIDE_CAP = float(unit_window_for(model=WIDE).get("unit_max") or 45)
SECRET = "test-p2-wire-secret"
PID = "b22e0de00009"
CLIP = b"\x00\x00\x00\x18ftypmp42fake-clip"


@pytest.fixture(scope="module", autouse=True)
def _offline():
    from tests.offline_guard import install, uninstall

    install()
    yield
    uninstall()


# ---------------------------------------------------------------- fixtures
def h3_unit(number, total, duration, cuts):
    """一个 H3 封装单元。``cuts`` = ``[(镜号, At 时间或 None, 正文), …]``。

    ``duration`` 传 ``None`` 就不写声明行（只看时间码那条路）。
    """
    lines = ["## 【封装单元 %d/%d】" % (number, total)]
    if duration is not None:
        lines.append("duration: %d" % duration)
    lines += ["subject_definitions:", "<Subject %d> 林萧" % number, "detailed_description:"]
    for index, (shot, at, prose) in enumerate(cuts, 1):
        if index == 1 or at is None:
            lines.append("[Shot %d] %s" % (shot, prose))
        else:
            lines.append("[Shot %d] At %s, %s" % (shot, at, prose))
    lines += ["overall_soundscape:", "环境音。", "non_diegetic_music:", "无。"]
    return "\n".join(lines)


def join_units(units):
    return "\n\n".join(units) + "\n"


OVER_CUT = join_units([                              # 切点越上限：划分问题 → owner=feed
    h3_unit(1, 2, int(CAP + 10), [(1, None, "全景。"), (2, "00:%02d.000" % int(CAP + 5), "特写。")]),
    h3_unit(2, 2, 6, [(3, None, "中景。"), (4, "00:03.000", "近景。")]),
])
OVER_SINGLE = join_units([                           # 单镜超上限：根因在镜头表 → owner=storyboard
    h3_unit(1, 1, int(CAP + 15), [(1, None, "一镜到底的全景。")]),
])
CLEAN = join_units([
    h3_unit(1, 2, 6, [(1, None, "全景。"), (2, "00:03.000", "特写。")]),
    h3_unit(2, 2, 6, [(3, None, "中景。"), (4, "00:03.000", "近景。")]),
])


def collect(text, model=MODEL):
    """走 A1 的接线点：``_prepare_h3_feed`` → ``normalize_h3_shot_cuts(report=…)``。"""
    handle = tempfile.NamedTemporaryFile("w", suffix=".md", prefix="p2-wire-", encoding="utf-8",
                                         delete=False)
    path = Path(handle.name)
    handle.write(text)
    handle.close()
    failures = []
    try:
        gates._prepare_h3_feed(path, text, model=model, failures=failures)
    finally:
        path.unlink(missing_ok=True)
    return failures


# ---------------------------------------------------------------- A1：四道门进机检
class GateReportWiringTest(unittest.TestCase):
    def test_a_report_channel_reaches_the_caller(self):
        """``report`` 传进去就收得到东西——这条钉的是**接线点**，不是判据本身。"""
        failures = collect(OVER_CUT)
        self.assertTrue(failures, "越界单元没被收进 failures，说明 gates.py:normalize_h3_shot_cuts 没传出容器")
        for failure in failures:
            self.assertIsInstance(failure, Failure)
            self.assertIn(failure.owner, ("feed", "storyboard"), failure.line())
            self.assertEqual(failure.code, "EXT-PACK-01", failure.line())
            self.assertTrue(failure.fix_hint.strip(), "返修简报要点得名：fix_hint 不能空")

    def test_b_clean_feed_reports_nothing(self):
        self.assertEqual(collect(CLEAN), [])
        self.assertEqual(gates.packing_gate_lines([]), [])

    def test_c_gate_lines_carry_owner_and_hint_as_fail(self):
        lines = gates.packing_gate_lines(collect(OVER_CUT))
        self.assertTrue(lines)
        for line in lines:
            self.assertIn("[-] FAIL:", line, line)
            self.assertIn("owner=", line, line)
            self.assertIn("修订：", line, line)
        self.assertTrue(any("owner=feed" in line for line in lines), lines)

    def test_d_storyboard_entry_does_not_name_a_packing_unit(self):
        """单镜超上限：如实上报（FAIL），但**不触发封装返修循环**（不点单元号）。"""
        failures = collect(OVER_SINGLE)
        board = [f for f in failures if f.owner == "storyboard"]
        self.assertTrue(board, failures)
        lines = gates.packing_gate_lines(failures)
        joined = "\n".join(lines)
        self.assertIn("owner=storyboard", joined, lines)
        self.assertIn("[-] FAIL:", joined, lines)                 # 如实上报：仍然拦得住
        self.assertEqual(named_units(joined), [], "storyboard 条目把封装单元号写进了机检 → 会空点封装返修")
        self.assertEqual(named_units_and_target(joined), [], "storyboard 条目点起了封装写稿节点的返修")

    def test_e_feed_entry_does_name_the_unit(self):
        """>对照面：划分问题（owner=feed）就该点得出单元号，返修才有的放矢。"""
        joined = "\n".join(gates.packing_gate_lines(collect(OVER_CUT)))
        self.assertIn(1, named_units(joined), joined)

    def test_f_warning_only_does_not_block(self):
        """现网口径：FAIL 才拦。认不出的 owner/code 降级成 WARN，抬不动退出码。"""
        odd = Failure("nobody", "EXT-XX-99", "只是提示", scope="封装单元 1/2", fix_hint="顺手看看")
        lines = gates.packing_gate_lines([odd])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("[-] WARN:", lines[0], lines[0])
        self.assertNotIn("FAIL", lines[0])
        self.assertEqual(gates.with_packing_gate_lines((0, "原有输出"), [odd])[0], 0)
        self.assertEqual(gates.with_packing_gate_lines((0, ""), [])[0], 0)

    def test_g_check_feed_blocks_and_carries_the_gate_line(self):
        """端到端：机检返回码 1，报告里带 owner=feed 的门侧行。"""
        handle = tempfile.NamedTemporaryFile("w", suffix=".md", prefix="p2-wire-feed-",
                                             encoding="utf-8", delete=False)
        path = Path(handle.name)
        handle.write(OVER_CUT)
        handle.close()
        try:
            code, report = gates.check_feed(path, MODEL, "M1", "1")
        finally:
            path.unlink(missing_ok=True)
        self.assertEqual(code, 1)
        self.assertIn("[EXT-PACK-01] owner=feed", report, report)

    def test_h_the_text_is_still_not_rewritten(self):
        """挂载不许把「不拆单元」改回去：段数与镜号不动，只出失败。"""
        from end.stage_runner import normalize_h3_shot_cuts

        settled = normalize_h3_shot_cuts(OVER_CUT, locks=gates.route_locks_for(MODEL), report=[])
        self.assertEqual(settled.count("封装单元"), OVER_CUT.count("封装单元"), settled)
        self.assertIn("[Shot %d] At 00:%02d.000" % (2, int(CAP + 5)), settled, settled)

    def test_i_contradictory_headings_still_renumber(self):
        """钉住 ``_settle_ready_units`` 重排后的既有行为（归一化是格式，不是划分）。"""
        from end.stage_runner import normalize_h3_shot_cuts

        text = join_units([
            h3_unit(7, 9, int(CAP + 8),
                    [(1, None, "全景。"), (2, "00:%02d.000" % int(CAP + 5), "特写。")]),
            h3_unit(8, 9, 6, [(3, None, "中景。"), (4, "00:03.000", "近景。")]),
        ])
        settled = normalize_h3_shot_cuts(text, locks=gates.route_locks_for(MODEL))
        self.assertIn("封装单元 1/2", settled, settled)
        self.assertIn("封装单元 2/2", settled, settled)

    def test_j_no_route_model_name_literals_in_the_new_wiring(self):
        """路线事实从包取：helper 只搬身份，认不出也照原样交下去，不写死名字。"""
        self.assertIsNone(gates.route_locks_for(""))
        self.assertEqual(gates.route_locks_for("2.5"), {"model": "2.5"})
        self.assertEqual(gates.route_locks_for({"route": {"pack": WIDE}}), {"route": {"pack": WIDE}})
        self.assertEqual(unit_window_for(model=MODEL).get("pack_id"), "wan3-30")


def named_units(text):
    from Agents.workers.feed.repair import named_repair_units

    return named_repair_units({"errors": [text]})


def named_units_and_target(text):
    from Agents.workers.feed.plan import packing_repair_targets

    return packing_repair_targets({"errors": [text]}, h3=True)


# ---------------------------------------------------------------- A4：_clamp_duration 去 clamp
class ClampRemovedTest(unittest.TestCase):
    def test_a_fifty_seconds_stays_fifty(self):
        """给一个 50s 镜头：返回**不是** 45（也不是 30），越窗只出结构化失败。"""
        self.assertGreater(WIDE_CAP, 40, "路线包读不到，这条测试失去意义")
        report = []
        value = _clamp_duration(50, locks={"model": WIDE}, report=report)
        self.assertEqual(value, 50, "还在压数就不叫去 clamp")
        self.assertNotEqual(value, 45)
        self.assertTrue(report and report[0].code == "EXT-PACK-01", [f.line() for f in report])
        self.assertEqual(report[0].owner, "feed", report[0].line())

    def test_b_never_shrinks_across_routes(self):
        for identity in (MODEL, WIDE, "2.0", ""):
            report = []
            self.assertEqual(_clamp_duration(500, locks={"model": identity}, report=report), 500,
                             identity)
            self.assertEqual(len(report), 1, identity)

    def test_c_below_floor_is_reported_not_lifted(self):
        report = []
        value = _clamp_duration(2, locks={"model": MODEL}, report=report, scope="镜头 S09",
                                owner="storyboard")
        self.assertEqual(value, 2, "上抬到 4 也是一次静默改稿")
        self.assertEqual([f.owner for f in report], ["storyboard"], [f.line() for f in report])
        self.assertIn("EXT-PACK-01", report[0].code)

    def test_d_in_window_is_untouched_and_silent(self):
        report = []
        self.assertEqual(_clamp_duration(20, locks={"model": MODEL}, report=report), 20)
        self.assertEqual(report, [])

    def test_e_legacy_callers_still_get_the_old_number(self):
        """没接住失败的调用方（board_shots / intake / render_loop）行为逐字节不变——见源文件 TODO。"""
        from end.locks import clip_limit

        limit = clip_limit(model=MODEL)
        self.assertEqual(_clamp_duration(500, locks={"model": MODEL}), limit)
        self.assertEqual(_clamp_duration(2, locks={"model": MODEL}), 4)
        self.assertEqual(_clamp_duration(None, "", locks={"model": MODEL}), 4)

    def test_f_dialogue_only_estimate_is_not_clamped(self):
        report = []
        long_line = "这是一段相当长的中文台词用来把推算时长顶到本路线单段上限之外" * 8
        value = _clamp_duration(None, long_line, locks={"model": MODEL}, report=report)
        self.assertGreater(value, CAP, value)
        self.assertEqual(len(report), 1, [f.line() for f in report])

    def test_g_assemble_steps_shot_row_routes_to_storyboard(self):
        spec = {"shots": [{"id": "S01", "duration": 50, "prompt": "全景", "dialogue": "无"}],
                "assets": [{"id": "图1", "prompt": "角色图", "title": "林萧"}]}
        report = []
        _assets, shots, _sources = assemble_steps(spec, locks={"model": WIDE}, report=report)
        self.assertEqual(shots[0]["duration"], 50, shots)
        self.assertEqual({f.owner for f in report}, {"storyboard"}, [f.line() for f in report])
        _assets, legacy, _rows = assemble_steps(spec, locks={"model": WIDE})
        self.assertLessEqual(legacy[0]["duration"], WIDE_CAP, legacy)


# ---------------------------------------------------------------- A5：/pro/result 带留痕
# 复用投喂包测试那套现成 fixture（2 个封装单元 / 3 条分镜），免得两份口径各自漂。
from tests.test_feed_package import FEED as PACKAGE_FEED
from tests.test_feed_package import SPEC as PACKAGE_SPEC

SPEC = json.loads(json.dumps(PACKAGE_SPEC, ensure_ascii=False))
FEED = PACKAGE_FEED


class ProResultTraceTest(unittest.TestCase):
    """/pro/result：老项目没有 packing 格不炸、不造值；有则回传体与 step 都带上。"""

    def setUp(self):
        import end.db as db
        from end.server import Handler

        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = (db.DATA, db.DB_PATH, db._CONN)
        db.DATA = root / "projects"
        db.DB_PATH = root / "media.db"
        db._CONN = None
        db.DATA.mkdir()
        self._env = patch.dict(os.environ, {
            "AIVIDEO_INTROSPECT_TOKEN": SECRET,
            "AIVIDEO_PUBLIC_BASE": "http://203.0.113.10:8787",
            "AIVIDEO_IMAGE_STORE": "local",
        })
        self._env.start()
        db.write_project({
            "id": PID, "brief": "测试", "title": "测试", "status": "rendering", "stage": "出片",
            "script": "剧本", "messages": [], "progress": {}, "video_file": "",
            "created_at": "2026-01-01T00:00:00+08:00",
        })
        self.folder = db.project_dir(PID)
        (self.folder / "_内部_").mkdir(parents=True)
        (self.folder / "outputs" / "images").mkdir(parents=True)
        (self.folder / "outputs" / "clips").mkdir(parents=True)
        (self.folder / "spec.json").write_text(json.dumps(SPEC, ensure_ascii=False), encoding="utf-8")
        (self.folder / "_内部_" / "feed.md").write_text(FEED, encoding="utf-8")
        (self.folder / "locks.json").write_text(json.dumps({"aspect": "9:16", "track": "1"}),
                                                encoding="utf-8")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        import end.db as db

        self.httpd.shutdown()
        self.httpd.server_close()
        self._env.stop()
        conn = db._CONN
        db.DATA, db.DB_PATH, db._CONN = self._old
        if conn is not None and conn is not self._old[2]:
            conn.close()
        self.tmp.cleanup()

    def write_state(self, state):
        (self.folder / "run_state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_state(self):
        return json.loads((self.folder / "run_state.json").read_text(encoding="utf-8"))

    def post(self, unit_index=1):
        body = {
            "user_id": 7, "project_id": PID, "kind": "video", "unit_index": unit_index,
            "media_base64": base64.b64encode(CLIP).decode("ascii"), "mime": "video/mp4",
        }
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/pro/result",
                     body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                     headers={"Content-Type": "application/json", "X-Introspect-Token": SECRET})
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        conn.close()
        with contextlib.suppress(ValueError, UnicodeDecodeError):
            return status, json.loads(raw.decode("utf-8"))
        return status, {}

    def test_a_old_project_without_packing_cell(self):
        """④ 老项目没这格：200 照给，**不造值**，也不因缺字段报错。"""
        self.write_state({"phase": "render", "steps": {}})          # 整格都没有
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "path": "clips/S01.mp4"}, body)
        self.assertEqual(self.read_state()["steps"]["S01"]["packing_source"], "", body)

    def test_b_recorded_dp_fallback_is_returned(self):
        self.write_state({"phase": "render", "steps": {},
                          "packing": {"source": "dp_fallback", "repairs_used": 2,
                                      "reason": "模型划分用满返修仍未过四道门"}})
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertEqual(body.get("packing", {}).get("source"), "dp_fallback", body)
        self.assertEqual(body["packing"]["repairs_used"], 2, body)
        self.assertEqual(self.read_state()["steps"]["S01"]["packing_source"], "dp_fallback")

    def test_c_recorded_model_source(self):
        self.write_state({"phase": "render", "steps": {}, "packing": {"source": "model"}})
        _status, body = self.post()
        self.assertEqual(body.get("packing", {}).get("source"), "model", body)
        self.assertNotIn("clamp", json.dumps(body, ensure_ascii=False))

    def test_d_bogus_source_reads_as_unrecorded(self):
        """``clamp`` 不是合法来源（§4.4：fallback 只允许 dp|none）——这里也不替它圆场。"""
        self.write_state({"phase": "render", "steps": {}, "packing": {"source": "clamp"}})
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertNotIn("packing", body, body)
        self.assertEqual(self.read_state()["steps"]["S01"]["packing_source"], "")

        self.write_state({"phase": "render", "steps": {}, "packing": "dp"})   # 整格类型都不对
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertNotIn("packing", body, body)

    def test_e_unit_index_out_of_range_is_unchanged(self):
        """既有报错行为不变：越界仍是 400 + 同一句话，与 packing 留痕无关。"""
        self.write_state({"phase": "render", "steps": {}, "packing": {"source": "model"}})
        for unit_index in (0, 3):                       # 越界：原那句话一个字没动
            status, body = self.post(unit_index=unit_index)
            self.assertEqual((status, unit_index), (400, unit_index))
            self.assertEqual(body.get("error", ""), "封装单元序号越界（共 2 个）", body)
        for unit_index in ("1.5", None):                # 不是整数：仍是原来那句解析错
            status, body = self.post(unit_index=unit_index)
            self.assertEqual((status, unit_index), (400, unit_index))
            self.assertEqual(body.get("error", ""), "unit_index 必须是封装单元序号", body)
        self.assertFalse((self.folder / "outputs" / "clips" / "S03.mp4").exists())

    def test_f_duration_failures_do_not_break_the_return(self):
        """A4：spec 里越窗时长在回传这一步只记不炸（200 判定不变、clip 照落）。"""
        spec = json.loads(json.dumps(SPEC))
        spec["shots"][0]["duration"] = int(WIDE_CAP + 20)
        (self.folder / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        self.write_state({"phase": "render", "steps": {}, "packing": {"source": "model"}})
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertEqual((self.folder / "outputs" / "clips" / "S01.mp4").read_bytes(), CLIP)


if __name__ == "__main__":
    unittest.main()
