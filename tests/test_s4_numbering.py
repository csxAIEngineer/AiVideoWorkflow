"""S4 之三：参考素材编号 ↔ media 顺序同源 ＋ 机检消费字数预算槽。

钉五件事：
① 图 / 视频 / 音频三类各自从 1 起，且与 media 数组同类第 k 项一致（合规稿不误伤）；
② 跨类连号（"图5、视频6"）被拒（提交侧对账 + 稿面机检 + 真 CLI 三处）；
③ 编号与顺序分叉时**只报错、不自动重排**用户的素材顺序；
④ 闸门3 字数预算随路线包变（happywan-45 与 wan3-30 必须给出不同答案 = 真读了包）；
⑤ 包表读不到时不静默用旧常数（来源位 + WARN 可见）。

失败条目形状沿用既有的那一份（``extensibility.Failure`` → ``_failure_entry`` 的六个键），
本文件同时钉住「码名已登记进 ``packing_gate.GATE_CODES``（才会被 ``gates.packing_gate_lines``
判 FAIL）」——这就是"别新造第三种形状"的可执行版本。
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from end.board_shots import (
    NUMBERING_SOURCE,
    REFERENCE_FAILURE_CODE,
    REFERENCE_ORDER_HINT_CODE,
    apply_feed_binding,
    audit_feed_numbering,
    audit_reference_numbering,
    feed_media_ledgers,
    media_reference_ledger,
    packing_failures,
    parse_reference_numbers,
)

ROOT = Path(__file__).resolve().parents[1]
GATE_CHECK = (ROOT / "AI" / "skills" / "manju-laoli-skill" / "sd-feed-engine"
              / "scripts" / "gate_check.py")


def gate_module():
    spec = importlib.util.spec_from_file_location("gate_check_s4", str(GATE_CHECK))
    module = importlib.util.module_from_spec(spec)
    sys.modules["gate_check_s4"] = module
    spec.loader.exec_module(module)
    return module


def run_cli(md_path, *args):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, str(GATE_CHECK), str(md_path)] + list(args),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, cwd=str(ROOT), env=env)
    return proc.returncode, proc.stdout or ""


class NumberingLedgerTest(unittest.TestCase):
    """① 三类各自从 1 起、与 media 数组同类第 k 项一致。"""

    def test_three_classes_each_start_at_one(self):
        prompt = ("参考素材引用:\n图1：客厅母版\n图2：女主\n"
                  "视频1：上一段动作参考\n音频1：环境底噪")
        media = [{"role": "reference_image", "url": "u1", "asset_id": "图1"},
                 {"role": "reference_image", "url": "u2", "asset_id": "图2"},
                 {"role": "reference_video", "url": "v1", "asset_id": "视频1"},
                 {"role": "reference_audio", "url": "a1", "asset_id": "音频1"}]
        self.assertEqual(parse_reference_numbers(prompt),
                         {"图": [1, 2], "视频": [1], "音频": [1]})
        self.assertEqual(media_reference_ledger(media),
                         {"图": ["图1", "图2"], "视频": ["视频1"], "音频": ["音频1"]})
        self.assertEqual(audit_reference_numbering(prompt, media), [])

    def test_ledger_accepts_board_shape_and_skips_frame_roles(self):
        # 看板行上的 images = 全算图类；first_frame/last_frame 不占参考编号位。
        self.assertEqual(media_reference_ledger(["图1", "视频2"]),
                         {"图": ["图1"], "视频": ["视频2"], "音频": []})
        self.assertEqual(media_reference_ledger([{"role": "first_frame", "url": "f"},
                                                 {"role": "last_frame", "url": "l"},
                                                 {"role": "reference_image", "url": "r"}]),
                         {"图": ["r"], "视频": [], "音频": []})

    def test_prose_words_are_not_asset_numbers(self):
        # 「延长意图3 / 配图4 / 截图5」里的图不是素材编号（守卫挡掉，别把正文判成越界）。
        self.assertEqual(parse_reference_numbers("延长意图3；配图4；截图5；图1 是场景"),
                         {"图": [1]})


class CrossClassNumberingTest(unittest.TestCase):
    """② 跨类连号（"图5、视频6"）被拒。"""

    CONTINUOUS = "参考素材引用:\n图1：场景\n图2：女主\n图3：道具\n图4：角度\n图5：调度\n视频6：上一段"
    LEDGER = {"reference_image": ["图1", "图2", "图3", "图4", "图5"],
              "reference_video": ["视频1"]}

    def test_board_audit_rejects_continuous_numbering(self):
        failures = audit_reference_numbering(self.CONTINUOUS, self.LEDGER, scope="封装单元 1/1")
        self.assertEqual(len(failures), 1)
        self.assertIn("跨类连号", failures[0].message)
        self.assertEqual(failures[0].owner, "feed")
        self.assertEqual(failures[0].scope, "封装单元 1/1")

    def test_gate_check_doc_side_rejects_continuous_numbering(self):
        gc = gate_module()
        fails, _warns = gc.ref_numbering_failures(self.CONTINUOUS, "", 1)
        self.assertTrue(any("跨类连号" in line for line in fails), fails)

    def test_legal_per_class_numbering_is_not_flagged(self):
        gc = gate_module()
        wiring = "图1 场景\n图2 女主\n图3 道具\n图4 角度\n图5 调度\n视频1 上一段\n音频1 底噪"
        body = "00:00-00:05 [镜头1] 用 图1 与 视频1 锁空间与动作。"
        fails, warns = gc.ref_numbering_failures(body, wiring, 1, doc=body + wiring)
        self.assertEqual(fails, [])
        self.assertEqual(warns, [])

    def test_cli_reports_continuous_numbering_as_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "feed.md")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(FEED_CONTINUOUS)
            code, out = run_cli(path, "--model", "2.5", "--mode", "M1", "--assets", "9")
        self.assertEqual(code, 1, out)
        self.assertIn("跨类连号", out)


class DivergenceTest(unittest.TestCase):
    """③ 编号与 media 顺序分叉：报错，且**不重排素材、不改正文**。"""

    def test_audit_names_the_position_ledger(self):
        failures = audit_reference_numbering("图1 是客厅、图2 是女主", ["图2", "图1"])
        self.assertEqual(len(failures), 1)
        self.assertIn("顺序分叉", failures[0].message)
        self.assertIn("1=图2、2=图1", failures[0].fix_hint)   # 位置账交给人，不替他改
        self.assertIn("不自动重排素材", failures[0].fix_hint)

    def test_apply_feed_binding_records_failure_without_reordering(self):
        spec = {
            "assets": [
                {"id": "图1", "title": "女主·林浅", "subject": "林浅", "prompt": "林浅"},
                {"id": "图2", "title": "昏暗客厅", "subject": "客厅", "prompt": "客厅"},
            ],
            "feed": FEED_TWO_ASSETS,
            # 真实画布行（非占位）：images 是用户/上游挂定的顺序，本层一个字都不动。
            "shots": [{"id": "S01", "duration": 8, "prompt": "用户自己改过这一镜",
                       "images": ["图2", "图1"], "dialogue": "", "narration": ""}],
        }
        after = apply_feed_binding(spec)
        self.assertEqual(after["shots"][0]["images"], ["图2", "图1"])       # 没被重排
        self.assertEqual(after["feed"], spec["feed"])                        # 正文编号没被改写
        listed = packing_failures(after)
        self.assertEqual([entry["source"] for entry in listed], [NUMBERING_SOURCE])
        entry = listed[0]
        self.assertEqual(entry["owner"], "feed")
        self.assertEqual(entry["code"], REFERENCE_FAILURE_CODE)
        self.assertIn("顺序分叉", entry["message"])
        # 失败条目就是看板既有的那六个键，没新造第三种形状
        self.assertEqual(set(entry), {"source", "owner", "code", "message", "scope", "fix_hint"})
        # 幂等：同一份稿子再跑一次不翻倍（分账名互不覆盖）
        again = packing_failures(apply_feed_binding(after))
        self.assertEqual(len(again), 1)

    def test_unmounted_and_truncated_are_two_different_words(self):
        """R1 分话术：没挂上（回 P3 挂 / 改稿面）≠ 被配额截断（减引用 / 换路线）。"""
        from end.board_shots import (
            REFERENCE_NOT_FIXED_BY_RENUMBER,
            REFERENCE_TRUNCATED_MARK,
            REFERENCE_UNKNOWN_ASSET_MARK,
            REFERENCE_UNMOUNTED_MARK,
        )

        assets = [{"id": "图%d" % n, "title": "资产%d" % n} for n in range(1, 11)]
        mounted = ["图%d" % n for n in range(1, 10)]
        draft = "图1、图2、图3、图4、图5、图6、图7、图8、图9 锁空间人物，图10 锁成年形态"

        unmounted = audit_reference_numbering(draft, mounted, scope="封装单元 1/3",
                                             assets=assets)[0]
        self.assertTrue(unmounted.message.startswith(REFERENCE_UNMOUNTED_MARK), unmounted.message)
        self.assertIn("P3 分镜没有任何镜头把它挂进参考素材栏", unmounted.message)
        self.assertIn("二选一：① 回 P3 分镜把它挂进那一镜的参考素材栏", unmounted.fix_hint)
        self.assertIn("② 把 P4 稿面「参考素材引用」改成实际挂上的 图1…图9", unmounted.fix_hint)
        self.assertTrue(unmounted.fix_hint.endswith(REFERENCE_NOT_FIXED_BY_RENUMBER))

        truncated = audit_reference_numbering(draft, mounted, scope="封装单元 1/3",
                                             assets=assets, ceilings={"图": 9})[0]
        self.assertTrue(truncated.message.startswith(REFERENCE_TRUNCATED_MARK), truncated.message)
        self.assertIn("本路线交付配额只留 9 个 reference_image 位", truncated.message)
        self.assertIn("① 把稿面引用减到 9 个以内", truncated.fix_hint)
        self.assertIn("② 由用户显式换配额更高的路线/抬配额", truncated.fix_hint)
        self.assertNotIn("回 P3 分镜把它挂进", truncated.fix_hint)   # 两种修法不许混着说

        unknown = audit_reference_numbering("图1、图12 一起用", ["图1", "图2"],
                                           scope="封装单元 2/3", assets=assets)[0]
        self.assertTrue(unknown.message.startswith(REFERENCE_UNKNOWN_ASSET_MARK), unknown.message)
        self.assertIn("二选一：① 回 P3 补这张资产", unknown.fix_hint)

        # 三话术同一个**已登记**的码（EXT-PACK-05 才拦得住人；新码要进 GATE_CODES，
        # 那张表被 test_ws3_packing 逐字典钉成 WS4 契约，不在本轮所有权内）
        self.assertEqual({item.code for item in (unmounted, truncated, unknown)},
                         {REFERENCE_FAILURE_CODE})
        self.assertEqual(unmounted.scope, "封装单元 1/3")
        self.assertEqual(unknown.scope, "封装单元 2/3")

    def test_no_quota_evidence_falls_back_to_unmounted_wording(self):
        """问不出配额 / 图册时只降级措辞：不宣称「被截断」，也不编「图册里有」。"""
        from end.board_shots import REFERENCE_TRUNCATED_MARK, REFERENCE_UNMOUNTED_MARK

        entry = audit_reference_numbering("图1、图2、图3 一起锁一致性", ["图1", "图2"])[0]
        self.assertTrue(entry.message.startswith(REFERENCE_UNMOUNTED_MARK))
        self.assertNotIn(REFERENCE_TRUNCATED_MARK, entry.message)
        self.assertNotIn("图册里有", entry.message)

    def test_ceilings_come_from_the_quota_entry_not_a_second_table(self):
        """配额判据只问 ``seam_ledger.reference_quota``，本层不写第二套；问不出身份 → {}。"""
        from end import seam_ledger as seam

        from end.board_shots import reference_ceilings

        self.assertEqual(reference_ceilings(None), {})
        self.assertEqual(reference_ceilings(""), {})
        self.assertEqual(reference_ceilings({"no": "route"}), {})   # 认不出路线 → 不猜
        for route in ("happywan-45", "wan3-30"):
            ceilings = reference_ceilings(route)
            self.assertEqual(ceilings.get("图"), seam.reference_quota(route, "image"), route)
            self.assertEqual(ceilings.get("视频"), seam.reference_quota(route, "video"), route)

    def test_failure_code_is_the_registered_one(self):
        """码名必须在 ``packing_gate.GATE_CODES`` 里，否则 ``gates.packing_gate_lines`` 降成 WARN。"""
        from end.packing_gate import GATE_CODES, OWNER_FEED

        self.assertIn(REFERENCE_FAILURE_CODE, set(GATE_CODES.values()))
        self.assertNotIn(REFERENCE_ORDER_HINT_CODE, set(GATE_CODES.values()))  # 倒挂只出 WARN
        audits = audit_reference_numbering("图2、图1", ["图1", "图2"])
        self.assertEqual([f.owner for f in audits], [OWNER_FEED])
        self.assertEqual([f.code for f in audits], [REFERENCE_ORDER_HINT_CODE])

    def test_empty_media_is_skipped(self):
        self.assertEqual(audit_reference_numbering("图1、图2", []), [])
        self.assertEqual(audit_feed_numbering(["图1"], [None]), [])

    def test_media_ledger_per_unit_prefers_the_row(self):
        units = ["段一", "段二"]
        groups = [["图1", "图2"], ["图3"]]
        shots = [{"images": ["图2", "图1"]}, {}]
        self.assertEqual(feed_media_ledgers(units, groups, shots),
                         [["图2", "图1"], ["图3"]])

    def test_media_ledger_uses_feed_unit_images_when_units_ne_shots(self):
        """封装单元≠分镜镜头：按索引拿分镜镜头会错位，必须用每单元 feed_unit 的 images。

        实测 4b7d1f1bc667：11 个分镜镜头、2 个封装单元。单元2/2 若被映到第 2 个分镜镜头
        （挂的是单元1/2 的图）就拿错 media。feed_units 的每单元 images 才是对的。
        """
        units = ["单元1/2", "单元2/2"]
        groups = [[], []]
        # 11 个分镜镜头：前两个挂的都是单元1/2 的图（索引错位陷阱）
        shots = [{"images": ["图1", "图2", "图11"]}] * 11
        feed_units = [
            {"id": "单元1/2", "images": ["图1", "图2", "图11"]},
            {"id": "单元2/2", "images": ["图7", "图8", "图13"]},
        ]
        self.assertEqual(feed_media_ledgers(units, groups, shots, feed_units=feed_units),
                         [["图1", "图2", "图11"], ["图7", "图8", "图13"]])


class CharBudgetFromPackTest(unittest.TestCase):
    """④ 字数预算随路线包变（读的是包）；⑤ 包读不到时不静默。"""

    @classmethod
    def setUpClass(cls):
        cls.gc = gate_module()

    def test_budget_differs_by_route(self):
        happy = self.gc.char_budget("2.5", "happywan-45")
        wan = self.gc.char_budget("2.5", "wan3-30")
        self.assertEqual(happy[2], "pack")
        self.assertEqual(wan[2], "pack")
        self.assertEqual(happy[:2], (2800, 3000))
        self.assertEqual(wan[:2], (1900, 2000))
        self.assertNotEqual(happy[:2], wan[:2], "两条路线读出同一组数 = 根本没读包")
        self.assertEqual(self.gc.char_budget("2.5", "minih3-15")[:2], (1900, 2000))

    def test_variants_narrow_one_pack_two_bands(self):
        self.assertEqual(self.gc.char_budget("2.5", "seedance-prompts")[:2], (2600, 3000))
        self.assertEqual(self.gc.char_budget("2.0", "seedance-prompts")[:2], (1900, 2000))

    def test_unreadable_pack_is_marked_not_silent(self):
        """翻不出包的两格必须留痕；而"没传 --pack"已不属于这一类（S4 之后经 alias 可翻）。

        目标一个字没松：**值不因缺包而变严变松**，且**翻不出包时必须有出处位**。
        变化只在于：`--model 2.5` 本身就是路线身份（alias_of → seedance-prompts），
        所以它现在和显式 `--pack` 读同一份数据，不再需要那条 WARN。
        """
        for model, pack, want_source, want in (
                ("2.5", "no-such-pack-xyz", "no-data", (2600, 3000)),   # 显式给了坏包名
                ("9.9-不存在", "", "no-data", (1900, 2000)),            # 锁值翻不出包 → 出厂档
                ("2.5", "", "pack", (2600, 3000)),                     # alias 命中：出处是包
                ("2.5", "seedance-prompts", "pack", (2600, 3000))):
            soft, hard, source = self.gc.char_budget(model, pack)
            self.assertEqual(source, want_source, "%s/%s" % (model, pack))
            self.assertEqual((soft, hard), want, "%s/%s 值漂了" % (model, pack))

    def test_pack_without_char_budget_says_so(self):
        original = self.gc.pack_data
        try:
            self.gc.pack_data = lambda pack_id: ({}, {"ref": {"image": 9}})
            self.assertEqual(self.gc.char_budget("2.5", "any-pack")[2], "no-key")
            self.gc.pack_data = lambda pack_id: ({}, {})
            self.assertEqual(self.gc.char_budget("2.5", "any-pack")[2], "no-data")
        finally:
            self.gc.pack_data = original

    def test_cli_budget_line_follows_the_pack(self):
        doc = self._long_feed(2300)
        units = self.gc.parse_units(doc)
        self.assertEqual(len(units), 1, "夹具必须切出 1 个封装单元，否则字数判据没跑")
        self.assertTrue(2000 < len(units[0][1]) < 2800,
                        "夹具正文字数要卡在两档之间：%d" % len(units[0][1]))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "feed.md")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(doc)
            happy_code, happy = run_cli(path, "--model", "2.5", "--mode", "M1", "--assets", "9",
                                        "--pack", "happywan-45")
            wan_code, wan = run_cli(path, "--model", "2.5", "--mode", "M1", "--assets", "9",
                                    "--pack", "wan3-30")
            bare_code, bare = run_cli(path, "--model", "2.5", "--mode", "M1", "--assets", "9")
        self.assertIn("软 2800 / 硬 3000", happy)
        self.assertIn("软 1900 / 硬 2000", wan)
        self.assertIn("闸门3", wan)                      # 同一条稿：换包就从未超限变成必压
        self.assertNotIn("闸门3 段1：字数", happy)
        # ⑤ 老拼法（不传 --pack）现在经 alias_of 读同一份包 → 与显式 seedance-prompts 逐字同数，
        #   也不再需要那条"未与路线包同源"WARN（接线缺口不该变成用户的噪音）。
        self.assertIn("软 2600 / 硬 3000", bare)
        self.assertNotIn("未与路线包同源", bare)
        self.assertIn("路线包 seedance-prompts · limits.char_budget", bare)
        self.assertEqual(wan_code, 1)

    def test_cli_override_and_self_test(self):
        doc = self._long_feed(2300)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "feed.md")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(doc)
            _code, out = run_cli(path, "--model", "2.5", "--mode", "M1", "--assets", "9",
                                 "--pack", "wan3-30", "--char-soft", "2200", "--char-hard", "2400")
        self.assertIn("--char-soft/--char-hard 覆盖", out)
        self.assertIn("字数 2305 落在 2201~2400", out)      # 覆盖生效：只软超限 → WARN 不是 FAIL
        self.assertNotIn("必须压缩", out)
        self.assertEqual(self.gc.self_test(), 0)

    @staticmethod
    def _long_feed(target):
        """结构合规、**代码框正文**长度 ≥ target 的投喂稿（闸门3 量的就是这段字符数）。"""
        filler = "她把呼吸放得很轻，眼睛盯着窗外那盏忽明忽暗的路灯。"
        shots = ["00:00-00:04 [镜头1] 中景 · 平视 · 固定。",
                 "00:04-00:08 [镜头2] 近景 · 缓推。声音：无。台词：【女主（低哑）：“喝一口。”】",
                 "【音效】无", "【强制禁止项】无字幕"]
        head = ["【画幅风格】9:16 竖屏 写实短剧", "【场景资产】图1 客厅", "【核心人物】图2 女主",
                "【站位声明】女主朝南坐在沙发上，男主在门口。", "【时间轴分镜】"]
        body = "\n".join(head + shots)
        while len(body) < target:
            body = body.replace("【时间轴分镜】", "【时间轴分镜】\n" + filler, 1)
        return "\n".join(("素材形态：M1", "", "## 【封装单元 1/1 · 段1】", "```text",
                          body, "```", ""))


FEED_TWO_ASSETS = "\n".join((
    "素材形态：M1",
    "",
    "## 【封装单元 1/1 · 段1】",
    "总体描述:",
    "夜里客厅，两人对坐。",
    "参考素材引用:",
    "图1：客厅母版，只锁空间与光。",
    "图2：女主，只锁外貌与服装。",
    "分镜:",
    "00:00-00:05 [镜头1] 中景 · 平视 · 固定。女主坐着。声音：无。台词：无。",
    "台词:",
    "无台词",
    "音效 / BGM:",
    "无",
    "风格 / 情绪:",
    "冷调",
    "负向清单:",
    "无字幕，无水印。",
    "",
))

FEED_CONTINUOUS = "\n".join((
    "素材形态：M1",
    "",
    "## 【封装单元 1/1 · 段1】",
    "```text",
    "【画幅风格】9:16 竖屏 写实短剧",
    "【场景资产】图1 客厅",
    "【核心人物】图2 女主",
    "【站位声明】女主朝南。",
    "【时间轴分镜】",
    "00:00-00:05 [镜头1] 中景 · 平视 · 固定。"
    "图1、图2、图3、图4、图5 之后再接 视频6 锁动作。声音：无。台词：无。",
    "【音效】无",
    "【强制禁止项】无字幕",
    "```",
    "",
))


class SkeletonLedgerSourceTest(unittest.TestCase):
    """③ ``skeleton["packing_failures"]`` 是对象且没有 source → 消费者整条跳过。"""

    def test_skeleton_entries_carry_a_registered_source(self):
        from Agents.workers.storyboard_skeleton import PACKING_SOURCE, packing_failure_entries
        from end.gates import PACKING_FAILURE_SOURCES, packing_failure_records
        from extensibility import Failure

        self.assertIn(PACKING_SOURCE, PACKING_FAILURE_SOURCES,
                      "分账名必须先登记，否则守卫（test_gate_consume::test_a）当场红")
        rows = packing_failure_entries([
            Failure("storyboard", "EXT-PACK-01", "单镜 50 秒越本路线单段窗",
                    scope="镜头 S07", fix_hint="回 P3 拆短"),
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(sorted(rows[0]),
                         ["code", "fix_hint", "message", "owner", "scope", "source"])
        self.assertEqual(rows[0]["source"], PACKING_SOURCE)
        self.assertEqual(rows[0]["owner"], "storyboard")
        # 消费者认得它（六键 + 已登记 source 才过得去这道读取口）
        self.assertEqual(len(packing_failure_records({"packing_failures": rows})), 1)
        self.assertEqual(packing_failure_records({"packing_failures": [
            {"owner": "storyboard", "code": "EXT-PACK-01", "message": "没有 source"}]}), [])

    def test_skeleton_keeps_the_object_ledger_too(self):
        """老契约不破：``packing_failures`` 仍交对象（test_p2_decide 读 ``.owner``）。"""
        from Agents.workers.storyboard_skeleton import PACKING_SOURCE, storyboard_skeleton

        skeleton = storyboard_skeleton({
            "source": "场次1\n出场：甲\n▲甲在客厅里来回走，把话说完。\n",
            "locks": {},
        })
        self.assertIn("packing_failures", skeleton)
        self.assertIn("packing_failure_entries", skeleton)
        self.assertIsInstance(skeleton["packing_failure_entries"], list)
        for row in skeleton["packing_failure_entries"]:
            self.assertEqual(row["source"], PACKING_SOURCE)


class NonContiguousSelectionTest(unittest.TestCase):
    """#3 修复：参考清单用图册号取图，非连续选取（图1-6+图11）合法，R1/R2 不该误伤。

    实测 4b7d1f1bc667：单元用 图1-6+图11（跳过图7-10），media 同序 [图1…图6,图11]。
    旧 R2 按"第7位=图11≠7"报分叉、旧 R1 按"图11>7个"报越界——模型改无可改
    （把图11改成图7会 url_for(图7) 取到别的素材）。修法：
    R2 只判"清单顺序≠media顺序"（真重排）；R1 只查正文真写出的号（清单是取图清单）。
    """

    def _unit(self, ref_line, prose):
        return "\n".join((
            "## 【封装单元 1/1】", "总体描述:", "夜里客厅。",
            "参考素材引用:", ref_line,
            "分镜:", prose,
            "台词:", "无台词", "音效 / BGM:", "无",
            "风格 / 情绪:", "冷调", "负向清单:", "无字幕。", "",
        ))

    def _audit(self, ref_line, prose, images):
        from end.board_shots import audit_reference_numbering
        prompt = self._unit(ref_line, prose)
        media = [{"role": "reference_image", "url": "https://x/%s" % i} for i in images]
        return audit_reference_numbering(prompt, media, scope="封装单元 1/1", context=prompt)

    def test_noncontiguous_in_media_order_with_name_prose_passes(self):
        fails = self._audit("图1, 图2, 图11", "女主坐着，窗外庭院空寂。", ["图1", "图2", "图11"])
        self.assertEqual([], fails, "非连续同序选取 + 正文用名字，不该报：%s" % [f.message for f in fails])

    def test_real_reorder_still_caught(self):
        # 清单 图1,图2 但 media 重排成 [图2,图1] → 清单顺序≠media顺序 → R2 仍报
        fails = self._audit("图1, 图2", "女主坐着。", ["图2", "图1"])
        self.assertTrue(any("顺序分叉" in f.message for f in fails),
                        "真重排必须仍被抓：%s" % [f.message for f in fails])

    def test_prose_out_of_range_number_still_caught(self):
        # 正文真写了 图11 但 media 只有 2 个 → R1 越界仍报（这是真问题，不是清单图册号）
        fails = self._audit("图1, 图2", "镜头推向 图11 的庭院。", ["图1", "图2"])
        self.assertTrue(any(f.code == REFERENCE_FAILURE_CODE for f in fails),
                        "正文越界引用必须仍被抓：%s" % [f.message for f in fails])

    def test_contiguous_selection_unchanged(self):
        fails = self._audit("图1, 图2, 图3", "图1 女主，图2 客厅，图3 海棠。", ["图1", "图2", "图3"])
        self.assertEqual([], fails, "连续选取行为不变：%s" % [f.message for f in fails])


if __name__ == "__main__":
    unittest.main()
