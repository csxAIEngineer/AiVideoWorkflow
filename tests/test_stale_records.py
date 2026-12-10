"""S5：**存下来的旧记录不许覆盖当场可重算的事实**（项目 79e5e6284835 事故回归）。

事故形状：happywan-45 的交付配额已经从 8 放开到 20、七处收口点都带上了路线身份，
用户那一发**仍然只发 8 张参考图**。根因不在代码，在盘上那条旧提交记录——

    video_images = ['图1'…'图8']   ← bug 期间写进去的
    images       = ['图1'…'图8']

``workflow_from_spec`` 的 ``mode == "reference"`` 分支从前是"记录优先"
（``kept = 记录 ∩ known`` → ``kept if kept else 现算``），于是刚修好的 ``_reference_cap(locks)=20``
根本没机会被问到。这类现象不是 bug：代码是对的，**是旧事实盖住了新事实**，
所以用户看到"我明明修好了，怎么还是老行为"——比 bug 难查。

本文件钉五件事：
① 用真实形状复现事故：10 资产 / 稿引 10 / 记录只有 8 → 修复后发 10（配额 20）；
② 创作决定字段（``video_mode`` / ``first_frame_source`` / ``end_image`` / ``seam_d_lock``）
   照旧如实沿用，不被重算覆盖；
③ 记录与现值不一致 → 有留痕条目，且**不阻断**（不产 ``Failure``、不改条数）；
④ 现值算不出（引用指向已删资产、或只是索引兜底）→ 回落记录，与改前**逐字相同**
   （对照实现 ``_legacy_reference_images`` 就是改前那一格）；
⑤ ``stale_submit_records`` 对这个项目报出"差 2 条"，并且**不改写 spec**（前后深比较）。
"""

import copy
import json
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import end.seam_ledger as seam  # noqa: E402
from end.workflow_from_spec import collect_steps  # noqa: E402

TEN = ["图%d" % index for index in range(1, 11)]
EIGHT = TEN[:8]
HAPPY = {"route": {"pack": "happywan-45"}}     # 交付配额 20（厂商天花板 50 不露）
WAN = {"route": {"pack": "wan3-30"}}           # 交付配额 8：老项目一条都不许多发
UNIT_ID = "封装单元 1/1"


def _feed(cited=EIGHT, total=1, index=1, duration=45):
    """封装稿的一单元，形制与真实项目一致：引用段一行列全，剥得掉说明。"""
    return "\n\n".join((
        "## 【封装单元 %d/%d】" % (index, total),
        "duration: %d" % duration,
        "总体描述:",
        "竖屏 9:16 一镜到底，10 张资产全用。",
        "参考素材引用:",
        ", ".join(cited),
        "分镜:",
        "分镜1（00:00.000-00:%02d.000）：画面一" % duration,
        "台词:",
        "无台词",
        "音效 / BGM:",
        "环境声",
        "风格 / 情绪:",
        "画面风格：测试",
        "负向清单:",
        "不要字幕",
    ))


def _record(images, cited=None, **extra):
    """盘上那条提交记录：派生字段是 bug 期间写的，创作字段是用户/模型选的。"""
    row = {
        "id": UNIT_ID,
        "duration": 45.0,
        "prompt": _feed(cited if cited is not None else images),
        "images": list(images),
        "video_mode": "reference",
        "first_frame_source": "none",
        "seam_d_lock": "2",
        "video_images": list(images),
        "end_image": "S01_tail",
    }
    row.update(extra)
    return row


def _spec(record_row=None, assets=TEN, cited=EIGHT, locks=HAPPY, feed=None, shots=None):
    spec = {
        "assets": [{"id": name, "title": "资产 %s" % name, "prompt": "#### %s\n静止立绘" % name}
                   for name in assets],
        "feed": feed if feed is not None else _feed(cited),
        "feed_units": [] if record_row is None else [record_row],
    }
    if shots:
        spec["shots"] = shots
    if locks is not None:
        spec["locks"] = locks
    return spec


def _legacy_reference_images(chosen, known, fresh, cap):
    """**改前那一格**，逐字搬来当对照组（第④条用，不是实现）。"""
    listed = chosen.get("video_images")
    if not isinstance(listed, list):
        listed = chosen.get("images") or []
    kept = [
        name
        for name in listed
        if name in known or re.fullmatch(r"U\d+", str(name or ""))
    ][:cap]
    return kept if kept else fresh


class IncidentShapeTest(unittest.TestCase):
    """① 事故复现：记录 8 条，现算 10 条，配额 20 → 这一发必须带 10 条。"""

    def test_a_the_stale_record_no_longer_wins(self):
        spec = _spec(_record(EIGHT), assets=TEN, cited=TEN)
        notes = []
        _assets, shots = collect_steps(spec, locks=HAPPY, stale_notes=notes)
        self.assertEqual(["reference"], [shot.get("video_mode") for shot in shots])
        self.assertEqual(TEN, shots[0]["images"],
                         "稿引 10 张、配额 20 —— 记录里那 8 条不是上限，也不许当赢家")
        self.assertEqual(1, len(notes), notes)

    def test_b_the_real_incident_project_is_the_same_shape(self):
        """记录里 ``images`` 与 ``video_images`` 两格都被写歪时也一样（实测就是这种）。"""
        row = _record(EIGHT)
        self.assertEqual(row["images"], row["video_images"], "复刻事故记录的两格")
        _assets, shots = collect_steps(_spec(row, cited=TEN), locks=HAPPY)
        self.assertEqual(TEN, shots[0]["images"])

    def test_c_a_route_with_quota_eight_delivers_exactly_eight(self):
        """老口径不许被"重算"顺手放大：配额 8 的路线上现算就是 8，与记录一致、无留痕。"""
        spec = _spec(_record(EIGHT), assets=TEN, cited=TEN, locks=WAN)
        notes = []
        _assets, shots = collect_steps(spec, locks=WAN, stale_notes=notes)
        self.assertEqual(EIGHT, shots[0]["images"])
        self.assertEqual([], notes, "没不一致就别凭空造一条账")

    def test_d_record_longer_than_the_quota_is_not_an_extension(self):
        """反向也不许：记录写了 12 条、配额 8 → 现算 8 条，记录不许把配额撑大。"""
        twelve = ["图%d" % index for index in range(1, 13)]
        spec = _spec(_record(twelve), assets=twelve, cited=twelve, locks=WAN)
        _assets, shots = collect_steps(spec, locks=WAN)
        self.assertEqual(twelve[:8], shots[0]["images"])


class CreativeFieldsTest(unittest.TestCase):
    """② 创作决定照实沿用——重算只碰派生字段，不许碰这些。"""

    def _fields(self, shot):
        return {key: shot.get(key) for key in
                ("video_mode", "first_frame_source", "end_image", "seam_d_lock")}

    def test_e_creative_fields_survive_the_recompute(self):
        row = _record(EIGHT, video_mode="reference", first_frame_source="none",
                      seam_d_lock="2", end_image="S01_tail")
        _assets, shots = collect_steps(_spec(row, cited=TEN), locks=HAPPY)
        self.assertEqual({"video_mode": "reference", "first_frame_source": "none",
                          "end_image": "S01_tail", "seam_d_lock": "2"}, self._fields(shots[0]))
        self.assertEqual(TEN, shots[0]["images"], "同一行里派生那格被重算了，创作那四格没动")

    def test_f_first_frame_record_still_drops_the_stills(self):
        """走法本身是决定：记录说 first_frame，就一发都不带参考图，哪怕现算算得出 10 张。"""
        row = _record([], video_mode="first_frame", video_images=[],
                      first_frame_source="previous_tail", end_image="")
        _assets, shots = collect_steps(_spec(row, cited=TEN), locks=HAPPY)
        self.assertEqual("first_frame", shots[0]["video_mode"])
        self.assertEqual([], shots[0]["images"])

    def test_g_the_field_inventory_covers_every_submit_field(self):
        """新字段必须在这张表里归过类，否则下一轮又会长出散在 if 里的判据。"""
        inventoried = {name for name, _kind, _why in seam.SUBMIT_FIELD_KINDS}
        for name in seam.SHOT_VIDEO_FIELDS:
            self.assertIn(name, inventoried, "%s 没归类" % name)
        self.assertIn("video_images", seam.DERIVED_SUBMIT_FIELDS)
        self.assertIn("images", seam.DERIVED_SUBMIT_FIELDS)
        for name in ("video_mode", "first_frame_source", "end_image", "seam_d_lock"):
            self.assertIn(name, seam.CREATIVE_SUBMIT_FIELDS)
            self.assertEqual("creative", seam.submit_field_class(name))
        for name in seam.DERIVED_SUBMIT_FIELDS:
            self.assertEqual("derived", seam.submit_field_class(name))

    def test_h_an_unlisted_field_is_treated_as_a_creative_decision(self):
        """认不出来就保守：沿用记录，绝不让程序悄悄替用户改决定。"""
        self.assertEqual("creative", seam.submit_field_class("brand_new_field"))
        self.assertEqual("creative", seam.submit_field_class(""))
        self.assertEqual(seam.UNKNOWN_SUBMIT_FIELD_KIND, seam.submit_field_class("?"))


class NoteAndFallbackTest(unittest.TestCase):
    """③ 不一致要留痕且不阻断；④ 现值算不出时回落记录，行为与改前逐字相同。"""

    def test_i_mismatch_leaves_a_note_but_blocks_nothing(self):
        spec = _spec(_record(EIGHT), cited=TEN)
        notes, report = [], []
        _assets, shots = collect_steps(spec, locks=HAPPY, report=report, stale_notes=notes)
        self.assertEqual(1, len(notes), notes)
        entry = notes[0]
        self.assertEqual(
            {"unit_id", "field", "kind", "record", "current", "record_count", "current_count",
             "delta", "missing", "extra", "quota", "reason", "used", "blocking", "detail"},
            set(entry), "留痕条目的形状是 CLI 的读接口，钉住")
        self.assertEqual((UNIT_ID, "video_images", "derived"),
                         (entry["unit_id"], entry["field"], entry["kind"]))
        self.assertEqual((8, 10, 2),
                         (entry["record_count"], entry["current_count"], entry["delta"]))
        self.assertEqual((TEN[8:], []), (entry["missing"], entry["extra"]))
        self.assertEqual((20, "record_shorter", "current", False),
                         (entry["quota"], entry["reason"], entry["used"], entry["blocking"]))
        self.assertIn("差 +2 条", entry["detail"])
        self.assertIn("不阻断", seam.reconcile_reference_stills.__doc__)
        self.assertEqual([], report, "过期记录不是暂停的理由：门在别的层")
        self.assertEqual(TEN, shots[0]["images"], "留痕之后照常出片")

    def test_j_the_note_is_logged_even_without_a_collector(self):
        with self.assertLogs("end.seam_ledger", level="WARNING") as box:
            collect_steps(_spec(_record(EIGHT), cited=TEN), locks=HAPPY)
        self.assertTrue(any("提交记录 8 条" in line and "当前路线算出 10 条" in line
                            for line in box.output), box.output)

    def test_k_empty_current_falls_back_to_the_record(self):
        """引用段指向已删资产 → 现算交不出东西 → 记录兜底，与改前一字不差。"""
        row = _record(EIGHT)
        spec = _spec(row, cited=["图21", "图22"])
        notes = []
        _assets, shots = collect_steps(spec, locks=HAPPY, stale_notes=notes)
        known = set(TEN)
        from end.board_shots import _reference_cap

        self.assertEqual(
            _legacy_reference_images(row, known, [], _reference_cap(HAPPY)),
            shots[0]["images"], "现值算不出时的行为必须与改前相同")
        self.assertEqual(EIGHT, shots[0]["images"])
        self.assertEqual([], notes, "兜底不是新旧事实打架，别拿它冒充过期")

    def test_l_an_index_guess_does_not_outvote_the_record(self):
        """``storyboard_index_fallback`` 只是按索引抄了相邻镜头行——猜测不是重算。"""
        row = _record(EIGHT)
        spec = _spec(row, feed="\n\n".join((
            "## 【%s】" % UNIT_ID,
            "duration: 45",
            "总体描述:",
            "没有引用段、也没有资产行的封装稿。",
        )), shots=[
            {"id": "S01", "prompt": "邻镜", "images": ["图1"]},
            {"id": "S02", "prompt": "次镜", "images": ["图2"]},
            {"id": "S03", "prompt": "末镜", "images": ["图3"]},
        ])   # 三条无时长的镜头对不上一个单元 → 现算只剩"按索引抄"，没有素材表依据
        _assets, shots = collect_steps(spec, locks=HAPPY)
        self.assertEqual(EIGHT, shots[0]["images"],
                         "索引兜底那一格保持旧口径：记录优先，记录空才用现值")
        self.assertEqual([], seam.stale_submit_records(spec, HAPPY),
                         "现值只是猜测时不算「过期」，别拿它污染 CLI 的读数")

    def test_m_the_rule_lives_in_one_helper(self):
        """纯函数面：CLI/别处要复用同一条判据，不要各自再写一个 if。"""
        self.assertEqual(["图1"], seam.reconcile_reference_stills(["图1"], [], unit_id="U"))
        self.assertEqual(["图1"], seam.reconcile_reference_stills([], ["图1"], unit_id="U"))
        self.assertEqual(["图1"], seam.reconcile_reference_stills(
            ["图1", "图2"], ["图1"], notes=[], authoritative=False),
            "索引兜底不许压过记录")
        self.assertEqual(["图1", "图2"], seam.reconcile_reference_stills(
            ["图1", "图2"], [], notes=[], authoritative=False),
            "记录才是空的那一侧时才用现值")
        self.assertEqual(["图1"], seam.reconcile_reference_stills(["图1", "图1", ""], ["图1"]))


class StaleSubmitRecordsTest(unittest.TestCase):
    """⑤ 可见出口：报出"差几条"，并且**绝不改写 spec**。"""

    def test_n_it_reports_the_incident_as_a_two_row_gap(self):
        spec = _spec(_record(EIGHT), cited=TEN)
        rows = seam.stale_submit_records(spec, HAPPY)
        self.assertEqual(1, len(rows), rows)
        row = rows[0]
        self.assertEqual((UNIT_ID, 8, 10, 2, 20),
                         (row["unit_id"], row["record_count"], row["current_count"],
                          row["delta"], row["quota"]))
        self.assertEqual(TEN[8:], row["missing"])
        self.assertFalse(row["blocking"])
        self.assertTrue(row["detail"].startswith(UNIT_ID + " 的参考素材"), row["detail"])
        self.assertIn("差 +2 条", row["detail"], "CLI 要的那句「差几条」就在这行里")
        self.assertIn("配额 20", row["detail"])

    def test_o_it_never_rewrites_the_spec(self):
        spec = _spec(_record(EIGHT), cited=TEN)
        spec["seam_ledger"] = {"entries": [
            {"shot_id": UNIT_ID, "d_lock": "2", "video_mode": "reference", "images": list(EIGHT)}]}
        before = copy.deepcopy(spec)
        seam.stale_submit_records(spec, HAPPY)
        self.assertEqual(before, spec, "改写要人显式发起：这里只给判断与数据")

    def test_p_a_clean_project_reports_nothing(self):
        spec = _spec(_record(TEN), cited=TEN)
        self.assertEqual([], seam.stale_submit_records(spec, HAPPY))
        self.assertEqual([], seam.stale_submit_records({}, HAPPY))
        self.assertEqual([], seam.stale_submit_records(_spec(None, cited=TEN), HAPPY),
                         "没有历史记录 = 没有过期可言")

    def test_q_locks_may_be_read_from_the_spec(self):
        spec = _spec(_record(EIGHT), cited=TEN)
        rows = seam.stale_submit_records(spec)      # 不传 locks → 吃 spec["locks"]
        self.assertEqual(1, len(rows))
        self.assertEqual(2, rows[0]["delta"])


class RouteAwareReadTest(unittest.TestCase):
    """①② 读数路径的身份：``_listed_ids`` 不再数 9；只拿得到 spec 的函数一律接 ``locks``。

    没有身份时的策略是**显式降级**（``reference_quota(None)`` = 一次性 WARNING + MAX_MATERIALS），
    不是静默用 9 —— 这一条也钉住，免得下一个人又把它改回"顺手一个常数"。
    """

    def setUp(self):
        seam._QUOTA_WARNED = False

    def _twelve(self):
        return ["图%d" % index for index in range(1, 13)]

    def test_u_listed_ids_follows_the_route(self):
        ids = self._twelve()
        self.assertEqual(ids[:12], seam._listed_ids(ids, route=HAPPY), "配额 20 的路线一条不砍")
        self.assertEqual(ids[:8], seam._listed_ids(ids), "没身份 = 显式降级到 MAX_MATERIALS=8")

    def test_v_no_identity_warns_once(self):
        with self.assertLogs("end.seam_ledger", level="WARNING") as box:
            seam._listed_ids(self._twelve())
            seam._listed_ids(self._twelve())
        self.assertTrue(any("读不到路线包" in line and "MAX_MATERIALS" in line
                            for line in box.output), box.output)
        seam._QUOTA_WARNED = False
        self.assertEqual(self._twelve()[:12], seam._listed_ids(self._twelve(), route=HAPPY))
        self.assertFalse(seam._QUOTA_WARNED,
                         "带了身份就不许翻降级标志——翻了就说明这一格又变成无身份收口")
        seam._QUOTA_WARNED = False

    def test_w_bound_images_is_route_aware_too(self):
        shot = {"id": "S01", "images": self._twelve()}
        self.assertEqual(12, len(seam._bound_images(shot, route=HAPPY)))
        self.assertEqual(8, len(seam._bound_images(shot)))
        self.assertNotIn("H3_MAX_REFERENCE_IMAGES",
                         seam._bound_images.__code__.co_names,
                         "_bound_images 不许再自己数 9（旧写法 found[:H3_MAX]）")

    def test_x_packed_units_needs_the_caller_identity(self):
        twelve = self._twelve()
        shots = [{"id": "S01", "prompt": "一镜十二图", "duration": 45, "images": twelve}]
        feed = _feed(cited=twelve)
        spec = {"assets": [{"id": name, "title": name, "prompt": name} for name in twelve],
                "feed": feed, "feed_units": [], "shots": shots}
        self.assertEqual(twelve, seam.packed_units(spec, locks=HAPPY)[0]["images"],
                         "带身份：20 个交付位，12 条一条不砍")
        self.assertEqual(twelve[:8], seam.packed_units(spec)[0]["images"],
                         "不带身份：显式降级（warning + 8），不是 9")
        self.assertEqual(twelve, seam.packed_units({**spec, "locks": HAPPY})[0]["images"],
                         "spec 里带 locks 也算身份（旧调用方仍可走这条路）")

    def test_y_unit_storyboard_images_carries_the_route(self):
        twelve = self._twelve()
        spec = {"assets": [{"id": n, "title": n, "prompt": n} for n in twelve],
                "shots": [{"id": "S01", "prompt": "一镜", "duration": 45, "images": twelve}]}
        self.assertEqual([twelve], seam.unit_storyboard_images(spec, 1, locks=HAPPY))
        self.assertEqual([twelve[:8]], seam.unit_storyboard_images(spec, 1))

    def test_z_the_read_helpers_all_accept_locks(self):
        """签名面：只拿得到 spec 的那一族都得有身份入口（漏一个就还有一处默认包口径）。"""
        import inspect

        for name in ("packed_units", "unit_storyboard_images", "units_for_submit",
                     "seam_blocks_render", "write_unit_fields", "apply_submit_params",
                     "map_submit_params", "fold_seam_entries", "_listed_ids", "_bound_images",
                     "spec_route"):
            sig = inspect.signature(getattr(seam, name))
            self.assertTrue({"locks", "route"} & set(sig.parameters), "%s 没有身份入口" % name)


class RealProjectTest(unittest.TestCase):
    """盘上有就回归真数据（不在就跳过）：合成形状可能自洽得像个假事故。"""

    PROJECT = os.path.join(REPO, "data", "web_projects", "79e5e6284835")

    def _load(self):
        spec_path = os.path.join(self.PROJECT, "spec.json")
        locks_path = os.path.join(self.PROJECT, "locks.json")
        if not (os.path.isfile(spec_path) and os.path.isfile(locks_path)):
            self.skipTest("事故项目不在盘上")
        with open(spec_path, encoding="utf-8") as handle:
            spec = json.load(handle)
        with open(locks_path, encoding="utf-8") as handle:
            locks = json.load(handle)
        return spec, locks

    def test_r_packed_units_needs_ten_rows_with_identity(self):
        """lead 的硬要求：**真 spec + 身份 → packed_units 给 10 条**。"""
        spec, locks = self._load()
        self.assertNotIn("locks", spec, "盘上的 spec 就是没有这一格（这就是事故的另一半）")
        self.assertEqual(TEN, seam.packed_units(spec, locks=locks)[0]["images"])
        spec["locks"] = locks
        self.assertEqual(TEN, seam.packed_units(spec)[0]["images"],
                         "spec 里带上身份也走同一条路（两条入口同一口径）")

    def test_s_packed_units_without_identity_is_the_explicit_fallback(self):
        """没身份时的策略钉住：**8 条 + 那条只报一次的 warning**，不是静默 9。"""
        spec, _locks = self._load()
        seam._QUOTA_WARNED = False
        with self.assertLogs("end.seam_ledger", level="WARNING") as box:
            rows = seam.packed_units(spec)
        self.assertEqual(EIGHT, rows[0]["images"])
        self.assertNotEqual(9, len(rows[0]["images"]),
                            "旧写法会在这里给出 9——路线无关常数，正是本轮要拆的第八处")
        self.assertTrue(any("读不到路线包" in line for line in box.output), box.output)

    def test_t_the_incident_project_now_sends_ten(self):
        spec, locks = self._load()
        spec["locks"] = locks
        record = (spec.get("feed_units") or [{}])[0].get("video_images") or []
        before = copy.deepcopy(spec)
        _assets, shots = collect_steps(spec, locks=locks)
        sent = shots[0].get("images") or []
        self.assertEqual(EIGHT, record, "样本记录里那 8 条旧清单")
        self.assertEqual(TEN, sent, "提交路径带身份后：这一发发满 10 条")
        self.assertEqual(before, spec, "只读：不改写历史账")

    def test_u_the_visible_exit_on_real_data(self):
        """把台账那层自愈去掉（只留盘上那条记录）→ 出口必须报出「差 2 条、配额 20」。"""
        spec, locks = self._load()
        spec.pop("seam_ledger", None)
        spec["locks"] = locks
        rows = seam.stale_submit_records(spec, locks)
        self.assertEqual(1, len(rows), rows)
        self.assertEqual((8, 10, 2, 20),
                         (rows[0]["record_count"], rows[0]["current_count"],
                          rows[0]["delta"], rows[0]["quota"]))
        self.assertFalse(rows[0]["blocking"])


class NoRouteBlindSliceTest(unittest.TestCase):
    """③ 守卫扩面：**路线无关的常数**不许出现在任何切片 / break / 比较里。

    ``tests/test_s4_quota.py::NoSeventhSliceTest`` 只盯 ``MAX_SHOT_REFERENCES`` 的**切片**写法，
    于是 ``_listed_ids`` 里那句 ``if len(images) >= H3_MAX_REFERENCE_IMAGES: break`` 一路漏过——
    它就是第八个写法：9 是 import 期从**默认包**读的厂商天花板，换路线不变，
    实测把 79e5e6284835 的 10 条稿引悄悄砍成 9 条（这条路线的交付配额是 20）。

    三个常数（``MAX_SHOT_REFERENCES`` / ``H3_MAX_REFERENCE_IMAGES`` / ``MAX_MATERIALS``）
    只许出现在**定义处**与**显式兜底位**。判定走 ``ast`` 而不是文本匹配：老守卫的
    ``line.split("#")`` 把 ``end/render/prompts.py`` 的 docstring 当成了代码（假阳性），
    而"注释里提到常数"与"这一格真在拿常数收口"必须分得开；``CONST = …`` 落在
    ``ast.Assign`` 的 target 上，天然不进被检的三种节点。
    """

    FILES = ("end/workflow_from_spec.py", "end/board_shots.py", "end/seam_ledger.py",
             "end/intake.py", "end/render/prompts.py", "end/render_loop.py",
             "end/shot_contract.py")
    CONSTANTS = ("MAX_SHOT_REFERENCES", "H3_MAX_REFERENCE_IMAGES", "MAX_MATERIALS")
    # 豁免只能是"别人正在改"的**临时账**。这一条已经兑现：
    # `end/shot_contract.py` 那格切片现在走 `seam_ledger.reference_quota(locks)`，
    # 路线无关常数不再出现在切片里，所以豁免清空。`test_t` 仍保留——
    # 它现在的职责是"豁免表若非空，每一条必须还活着"，防止未来又变成永久盲点。
    EXEMPT = {}

    def _sites(self):
        """``[(文件, 行号, 常数)]``：``[a:CONST]`` 切片、``x >= CONST`` 比较、``min/max(CONST, …)``。"""
        import ast

        hits = []
        for rel in self.FILES:
            path = os.path.join(REPO, rel)
            if not os.path.isfile(path):
                continue
            try:
                tree = ast.parse(open(path, encoding="utf-8").read())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Subscript):
                    scope = node.slice
                elif isinstance(node, ast.Compare):
                    scope = node
                elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("min", "max"):
                    scope = node
                else:
                    continue
                for inner in ast.walk(scope):
                    if isinstance(inner, ast.Name) and inner.id in self.CONSTANTS:
                        hits.append((rel, node.lineno, inner.id))
        return hits

    def test_s_no_route_blind_limits(self):
        offenders = ["%s:%d %s" % site for site in self._sites()
                     if (site[0], site[2]) not in self.EXEMPT]
        self.assertEqual([], offenders,
                         "这些地方还在用路线无关常数当上限，交付配额会被打回默认包：%s" % offenders)

    def test_t_the_exemption_list_is_still_true(self):
        """豁免只能是"别人正在改"的临时账：那格已经不在了，就把这一条删掉。"""
        alive = {(rel, const) for rel, _line, const in self._sites()}
        for pair, note in sorted(self.EXEMPT.items()):
            self.assertIn(pair, alive, "豁免过期（%s）：这一格已经不在 %s 里了" % (note, pair[0]))


if __name__ == "__main__":
    unittest.main()
