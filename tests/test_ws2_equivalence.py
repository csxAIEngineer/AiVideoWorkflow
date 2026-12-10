# -*- coding: utf-8 -*-
"""WS2 · 「模型名当逻辑开关」→ 路线包判据的**行为等价证据面**。

覆盖本轮迁移的九个判定位（lead 2026-12-09 清单）：

  A 面 —— helper 逐位对照：`end/gates.py` 的 route_pack / uses_wan_shell / validator_cli_model /
          legacy_model_flag / ref_image_max / render_allowed / prompts_only_locks，对 12 档锁值
          逐个等于**旧那一行**（旧表达式在本文件里原样重写，作为基线定义，不是从生产代码抄回来的）。
  B 面 —— 四条包的 caps 取值表：`style_lock_required` / `skeleton_gate_required` / `render_allowed`
          与该包 alias_of 登记的旧锁值下的旧判定逐格对齐（对不上的格必须显式列出来，别静默）。
  C 面 —— 命令行拼装：拦 `run_script` 取真实 argv，证明**旧的 --model/--mode/--track 一位没动**，
          路线包事实是**追加**（双写），不是替换。
  D 面 —— 真跑 CLI 子进程：同一份稿子，老参数 vs 双写参数，exit code + stdout **逐字节相等**。
          同时钉住「不传 --pack 时 CLI 不变严」（闸门5 的 2.5 仍是 30 张、h3 仍是 9 张）。

跑法：
  .venv-test/bin/python -m pytest tests/test_ws2_equivalence.py -q -o addopts= -p no:warnings
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

GATE_CHECK = os.path.join(ROOT, "AI", "skills", "manju-laoli-skill",
                          "sd-feed-engine", "scripts", "gate_check.py")
VALIDATOR = os.path.join(ROOT, "AI", "skills", "manju-laoli-skill",
                         "short-drama-director", "scripts", "validate_prompt.py")

# 12 档锁值：4 档生产值（"" / h3 / 2.5 / 2.0 来自 locks.py:_MODEL_VALUE）+ 2 档 alias_of 里
# 登记的 wan 拼法 + 6 档脏值/归一化探针（把「旧口径把锁值归一化到什么」钉住）。
LOCK_VALUES = ("h3", "2.5", "2.0", "wan3", "wan", "", "unknown-model",
               2.5, 2.0, "H3", " h3 ", None)
PACKAGES = ("wan3-30", "happywan-45", "minih3-15", "seedance-prompts")


# ---------------------------------------------------------------- 旧那一行（基线定义）
def old_feed_uses_h3(model):
    """旧 end/gates.py:75 + :267 —— `(model or "h3") == "h3"`。"""
    return (model or "h3") == "h3"


def old_validator_model(model):
    """旧 end/gates.py:272。"""
    return "wan" if (model or "h3") in ("h3", "wan", "wan3") else (model or "h3")


def old_gate_cli_model(model):
    """旧 end/gates.py:50 —— `model or "h3"`（gate_check 的 --model 值）。"""
    return model or "h3"


def old_style_lock(model):
    """旧 end/stage_gates.py:471 / Agents/checks.py:178-179 —— 大小写不敏感的 h3 比较。"""
    return str(model or "h3").strip().lower() == "h3"


def old_render_blocked(model):
    """旧 end/server.py:2119 / end/rerun.py:421 —— `locks.get("model") not in ("", "h3")`。"""
    return model not in ("", "h3")


def old_prompts_only(model):
    """旧 end/server.py:1555 —— `(locks.get("model") or "") != "h3"`。"""
    return (model or "") != "h3"


def old_img_limit(model, override=0):
    """旧 gate_check.py:48/:52 —— IMG_LIMIT_BY_MODEL 分档表。"""
    table = {"2.5": 30, "2.0": 9, "h3": 9, "jimeng": 9}
    return override or table.get(model, 9)


def key(value):
    """锁值 → 表键（与 tests/test_p2_equivalence.py 同形，便于对照）。"""
    if value is None:
        return "<None>"
    if isinstance(value, float):
        return "<float:%s>" % value
    if isinstance(value, str) and value == "":
        return "<empty>"
    if isinstance(value, str) and value.strip() != value:
        return "<sp:%s>" % value.strip()
    return str(value)


class HelperTableTest(unittest.TestCase):
    """A 面：helper == 旧那一行，一格不差。"""

    @classmethod
    def setUpClass(cls):
        from end import gates
        cls.gates = gates

    def test_a_uses_wan_shell_equals_old_feed_uses_h3(self):
        for value in LOCK_VALUES:
            if value in ("wan3", "wan"):
                continue          # 唯一有意分歧：见 divergences_are_declared
            self.assertEqual(self.gates.uses_wan_shell(value), old_feed_uses_h3(value),
                             "uses_wan_shell(%r) != 旧 `(model or \"h3\") == \"h3\"`" % (value,))

    def test_a_validator_cli_model_equals_old(self):
        for value in LOCK_VALUES:
            self.assertEqual(str(self.gates.validator_cli_model(value)), str(old_validator_model(value)),
                             "validator_cli_model(%r) 改了旧 --model 推导结果" % (value,))

    def test_a_legacy_model_flag_equals_old_or_default(self):
        for value in LOCK_VALUES:
            self.assertEqual(str(self.gates.legacy_model_flag(value)), str(old_gate_cli_model(value)),
                             "legacy_model_flag(%r) 改了 gate_check 的 --model 值" % (value,))

    def test_a_render_allowed_equals_old_switch(self):
        for value in LOCK_VALUES:
            if value in ("wan3", "wan"):
                continue          # 唯一有意分歧：见 divergences_are_declared
            self.assertEqual(self.gates.render_allowed({"model": value}), not old_render_blocked(value),
                             "render_allowed(model=%r) != 旧 `not in (\"\", \"h3\")` 取反" % (value,))

    def test_a_prompts_only_equals_old_copy_switch(self):
        for value in LOCK_VALUES:
            if value in ("wan3", "wan"):
                continue
            self.assertEqual(self.gates.prompts_only_locks({"model": value}), old_prompts_only(value),
                             "prompts_only_locks(model=%r) != 旧 `(model or \"\") != \"h3\"" % (value,))

    def test_a_missing_model_key_keeps_old_semantics(self):
        # 旧 :2119 用 locks.get("model")（无兜底）→ 缺键算「不出片」；闸门侧 `or "h3"` → 算 h3。
        self.assertFalse(self.gates.render_allowed({}))
        self.assertFalse(self.gates.render_allowed({"model": None}))
        self.assertTrue(self.gates.prompts_only_locks({}))
        self.assertTrue(self.gates.uses_wan_shell(None))
        self.assertEqual(str(self.gates.validator_cli_model(None)), "wan")

    def test_a_style_and_skeleton_caps_equal_old_h3_predicate(self):
        """能被旧锁值命中的每一档，caps 判定都必须等于旧那一行（含大小写 / 空格脏值）。"""
        for value in ("h3", "2.5", "2.0", "", "H3", " h3 ", None, "unknown-model", 2.5, 2.0,
                      "  ", "MiniMax H3", "wan "):
            if value in ("wan", "wan "):
                continue          # 唯一有意分歧，见 test_b_divergences_are_declared
            legacy = old_style_lock(value)
            self.assertEqual(self.gates.style_lock_required(value), legacy,
                             "style_lock_required(%r) 与旧判定不符" % (value,))
            self.assertEqual(self.gates.skeleton_gate_required(value), legacy,
                             "skeleton_gate_required(%r) 与旧判定不符" % (value,))

    def test_a_ref_image_max_equals_old_gate_check_table(self):
        for value in ("h3", "2.5", "2.0", "wan3", "wan", ""):
            self.assertEqual(self.gates.ref_image_max(value), old_img_limit(value),
                             "ref_image_max(%r) != 旧 IMG_LIMIT_BY_MODEL" % (value,))
        # 认不出路线包 → None（调用方不追加参数，CLI 走自己的老默认表，不因为换判据变严）
        for value in ("unknown-model", "H3", " h3 ", None):
            if value is None:
                continue
            self.assertIsNone(self.gates.ref_image_max(value), "--max-refs 不该为认不出的锁值生成")

    def test_a_numeric_lock_value_matches_its_string_form(self):
        """老 locks.json 把模型写成数字（2.5 而非 "2.5"）时：旧代码把 float 直接塞进 argv，
        subprocess 抛 TypeError 崩在闸门外；新代码先字符串化，判定与字符串形态完全一致。
        这是「崩溃 → 有判定」的变化，不是收紧或放宽（差分 182 例里除 wan3/wan 外只剩这一档）。
        """
        for raw, text in ((2.5, "2.5"), (2.0, "2.0")):
            self.assertEqual(self.gates.pack_args(raw), self.gates.pack_args(text))
            self.assertEqual(str(self.gates.validator_cli_model(raw)), self.gates.validator_cli_model(text))
            self.assertEqual(self.gates.style_lock_required(raw), self.gates.style_lock_required(text))
            self.assertEqual(self.gates.render_allowed({"model": raw}),
                             self.gates.render_allowed({"model": text}))

    def test_a_pack_args_are_appended_facts_only(self):
        args = self.gates.pack_args("h3")
        self.assertEqual(args[:2], ["--pack", "wan3-30"])
        self.assertIn("--max-refs", args)
        self.assertEqual(args[args.index("--max-refs") + 1], "9")
        self.assertEqual(self.gates.pack_args("unknown-model"), [])


class PackCapsTableTest(unittest.TestCase):
    """B 面：四条包的 caps 取值 + 与旧判定的对照（分歧显式列出来）。"""

    @classmethod
    def setUpClass(cls):
        import pack_resolver
        cls.pr = pack_resolver

    def _pack(self, pack_id):
        return self.pr.resolve_pack(pack_id)

    def test_b_caps_values_are_pinned(self):
        want = {
            "wan3-30": {"shell": "wan7", "style_lock_required": True,
                        "skeleton_gate_required": True, "render_allowed": True,
                        "deliver_prompts_only": False},
            "happywan-45": {"shell": "wan7", "style_lock_required": True,
                            "skeleton_gate_required": True, "render_allowed": True,
                            "deliver_prompts_only": False},
            "minih3-15": {"shell": "h3_en4", "style_lock_required": True,
                          "skeleton_gate_required": False, "render_allowed": True,
                          "deliver_prompts_only": False},
            "seedance-prompts": {"shell": "seedance7", "style_lock_required": False,
                                 "skeleton_gate_required": False, "render_allowed": False,
                                 "deliver_prompts_only": True},
        }
        for pack_id, cells in want.items():
            caps = self._pack(pack_id).caps
            for name, value in cells.items():
                self.assertEqual(caps.get(name), value, "%s.caps.%s" % (pack_id, name))

    def test_b_caps_agree_with_old_predicate_for_reachable_lock_values(self):
        """每条包用 alias_of 登记的旧锁值反查：caps 必须等于那一档的旧判定。

        minih3-15 / happywan-45 没有旧锁值（本轮旧代码里根本命不中）→ 不进对照，
        它们的取值是「新路线接上闸门」的预设，不是对旧行为的改动。
        """
        index = self.pr.pack_index()
        checked = []
        for pack_id in PACKAGES:
            aliases = (index.get(pack_id) or {}).get("alias_of") or {}
            for old in aliases:
                if not str(old):
                    continue              # 空锁值走默认路线，单独在 test_a 里钉
                checked.append((pack_id, old))
                if pack_id == "wan3-30" and old in ("wan3", "wan"):
                    continue              # 见 divergences_are_declared
                self.assertEqual(self._pack(pack_id).caps.get("style_lock_required"),
                                 old_style_lock(old), "%s ← %s 画风锁" % (pack_id, old))
                self.assertEqual(self._pack(pack_id).caps.get("skeleton_gate_required"),
                                 old_style_lock(old), "%s ← %s 镜号骨架" % (pack_id, old))
                self.assertEqual(not old_render_blocked(old),
                                 self._pack(pack_id).caps.get("render_allowed") is True,
                                 "%s ← %s 出片开关" % (pack_id, old))
        self.assertEqual(sorted(checked), sorted([
            ("wan3-30", "h3"), ("wan3-30", "wan3"), ("wan3-30", "wan"),
            ("seedance-prompts", "2.5"), ("seedance-prompts", "2.0"),
        ]), "alias_of 表变了：对照面要跟着重列")

    def test_b_divergences_are_declared(self):
        """本轮唯一的旧新分歧：锁值写成 wan3 / wan 时，旧代码按名字判「非 h3」，
        而它们在 alias_of 里就登记为 wan3-30 —— 换包判据后与 h3 同路。显式钉住，别当没看见。
        """
        from end import gates
        for value in ("wan3", "wan"):
            self.assertFalse(old_feed_uses_h3(value))
            self.assertTrue(gates.uses_wan_shell(value))
            self.assertFalse(old_render_blocked(value) is False)      # 旧：算「非 h3」→ 不出片
            self.assertTrue(gates.render_allowed({"model": value}))   # 新：wan3-30 → 可出片
            self.assertTrue(old_prompts_only(value))                  # 旧：Seedance 文案
            self.assertFalse(gates.prompts_only_locks({"model": value}))
            self.assertEqual(str(gates.validator_cli_model(value)), str(old_validator_model(value)))

    def test_b_facts_windows(self):
        wan = self.pr.derive_pack_facts("wan3-30")
        mini = self.pr.derive_pack_facts("minih3-15")
        self.assertEqual((wan["unit_min"], wan["unit_max"]), (2, 30))     # = 旧 --model wan 窗
        self.assertEqual((mini["unit_min"], mini["unit_max"]), (4, 15))   # = 旧 H3_MIN/MAX_DUR
        self.assertEqual(self._pack("wan3-30").validator.get("key"), "wan7")
        self.assertEqual(self._pack("minih3-15").validator.get("key"), "h3_en4")


class CliArgvTest(unittest.TestCase):
    """C 面：闸门拼命令行时旧参数原样保留，包事实只做追加（双写）。"""

    def setUp(self):
        from end import gates
        self.gates = gates

    def _argv(self, func, *args):
        seen = {}

        def fake_run_script(script, argv, timeout=90):
            seen["script"] = os.path.basename(str(script))
            seen["args"] = [str(item) for item in argv]
            return 0, ""

        with mock.patch.object(self.gates, "run_script", fake_run_script):
            func(*args)
        return seen

    def test_c_check_gate_dual_writes(self):
        seen = self._argv(self.gates.check_gate, "/tmp/x.md", "2.5", "M1")
        argv = seen["args"]
        self.assertEqual(argv[:6], ["/tmp/x.md", "--model", "2.5", "--mode", "M1", "--pack",
                                    "seedance-prompts"][:6])
        self.assertEqual(argv[argv.index("--model") + 1], str(old_gate_cli_model("2.5")))
        self.assertIn("--max-refs", argv)
        self.assertEqual(argv[argv.index("--max-refs") + 1], "30")   # 一包两档：2.5 仍是 30，没收紧

    def test_c_check_prompt_dual_writes(self):
        for value in LOCK_VALUES:
            tmp = tempfile.mkdtemp(prefix="ws2-argv-")
            path = Path(tmp) / "feed.md"
            path.write_text("总体描述:\n一个镜头。\n", encoding="utf-8")   # 不触发写盘分支
            seen = self._argv(self.gates.check_prompt, path, value, "1")
            argv = seen["args"]
            self.assertEqual(argv[argv.index("--model") + 1], str(old_validator_model(value)),
                             "--model 兼容位被改：锁值 %r" % (value,))
            self.assertEqual(argv[:4], [str(path), "--model", argv[argv.index("--model") + 1],
                                        "--track"])
            self.assertEqual(argv[argv.index("--track") + 1], "1")
            if self.gates.route_pack(value):
                self.assertIn("--pack", argv)
                self.assertIn("--max-seconds", argv)
                self.assertIn("--max-refs", argv)
            else:
                self.assertNotIn("--pack", argv, "认不出路线包时不该追加参数（CLI 走老默认值）")

    def test_c_empty_lock_still_says_h3_to_the_cli(self):
        """老数据 138/194 份 locks.json 的 model 是空串：CLI 侧必须仍收到 --model h3。"""
        tmp = tempfile.mkdtemp(prefix="ws2-argv-")
        path = Path(tmp) / "feed.md"
        path.write_text("总体描述:\n一个镜头。\n", encoding="utf-8")
        seen = self._argv(self.gates.check_gate, path, "", "M1")
        self.assertEqual(seen["args"][seen["args"].index("--model") + 1], "h3")
        self.assertEqual(seen["args"][seen["args"].index("--pack") + 1], "wan3-30")


class SkillCliEquivalenceTest(unittest.TestCase):
    """D 面：真跑两个机检 CLI —— 老参数 vs 双写参数，逐字节相等。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="ws2-cli-")
        cls.wan = cls._write("wan-feed.md", "\n".join((
            "## 【封装单元 1/1】",
            "总体描述：夜雨回廊，两人对坐。",
            "参考素材：@图1 女主，@图2 男主",
            "分镜：",
            "00:00-00:05 [镜头1] 中景 · 平视 · 固定。@图1 说话。",
            "台词：【女主（低哑）：你迟了半刻。】",
            "音效/BGM：雨声；古琴单音。",
            "风格/情绪：冷青色调，克制。",
            "负向清单：无字幕，无水印。",
            "",
        )))
        figs = "、".join("@图%d" % number for number in range(1, 13))
        cls.seed = cls._write("seed-feed.md", "\n".join((
            "## 【封装单元 1/1】",
            "【画幅风格】16:9 横屏",
            "【场景资产】房间 %s" % figs,
            "【核心人物】甲",
            "【站位声明】甲在门内。",
            "【时间轴分镜】",
            "00:00-00:04 [镜头1] 中景 · 平视 · 固定。甲站着。声音：无。台词：无。",
            "【音效】无",
            "【强制禁止项】无字幕",
            "",
        )))
        cls.h3 = cls._write("h3-feed.md", "\n".join((
            "subject_definitions:",
            "<Subject 1> 为 <Picture 1> 中的年轻女子：长发挽低髻。",
            "",
            "detailed_description:",
            "[Shot 1] 全景确立回廊。<Subject 1> 立于木栏旁，说：<d>[Chinese] 你迟了。</d>",
            "",
            "overall_soundscape:",
            "雨打石板。",
            "",
            "non_diegetic_music:",
            "古琴单音。",
            '"duration_seconds": 20',
            "",
        )))

    @classmethod
    def _write(cls, name, text):
        path = os.path.join(cls.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def _run(self, script, args):
        proc = subprocess.run([sys.executable, script] + list(args),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, cwd=ROOT)
        return proc.returncode, proc.stdout

    def _same(self, script, old_args, new_args):
        """老 CLI 拼法与 `--pack` 拼法必须**逐字**等价（含来源行、WARN 条数、退出码）。

        S4 中途这里放宽过一次「来源行」：`--model h3` 那侧读旧表、`--pack wan3-30` 那侧读包，
        数一样但出处不同，还多一条 WARN。正解不是放宽断言，而是让 `--model` 也经
        `alias_of` 翻到同一条包（`gate_check.resolve_pack_id`）——
        接线缺口不该变成用户的额外噪音，更不该被一条豁免悄悄盖过去。
        """
        before = self._run(script, old_args)
        after = self._run(script, new_args)
        self.assertEqual(before[0], after[0],
                         "exit code 变了：%s\n老 %s\n新 %s" % (script, old_args, new_args))
        self.assertEqual(before[1], after[1],
                         "stdout 变了：%s\n--- 老 ---\n%s\n--- 新 ---\n%s"
                         % (script, before[1], after[1]))
        return before

    def test_d_gate_check_wan_noise_branch_identical(self):
        self._same(GATE_CHECK, [self.wan, "--model", "h3"],
                   [self.wan, "--model", "h3", "--pack", "wan3-30", "--max-refs", "9"])

    def test_d_gate_check_seedance_25_keeps_30_images(self):
        code, out = self._same(GATE_CHECK,
                               [self.seed, "--model", "2.5", "--mode", "M1"],
                               [self.seed, "--model", "2.5", "--mode", "M1",
                                "--pack", "seedance-prompts", "--max-refs", "30"])
        self.assertIn("model=2.5", out)          # 既有测试钉这句回显

    def test_d_gate_check_wan_route_still_tightens_to_nine(self):
        self._same(GATE_CHECK,
                   [self.seed, "--model", "h3", "--mode", "M1"],
                   [self.seed, "--model", "h3", "--mode", "M1",
                    "--pack", "wan3-30", "--max-refs", "9"])

    def test_d_gate_check_without_pack_uses_old_table(self):
        # 红线：没传 --pack 就按今天的老表，不许变严（2.5 挂 12 张仍应合规）。
        sys.path.insert(0, os.path.dirname(GATE_CHECK))
        try:
            import gate_check
        finally:
            sys.path.pop(0)
        self.assertEqual(gate_check.img_limit("2.5"), 30)
        self.assertEqual(gate_check.img_limit("h3"), 9)
        self.assertEqual(gate_check.img_limit("bogus"), 9)
        self.assertEqual(gate_check.img_limit("2.5", 0, None, ""), 30)      # 无 --pack → 老表
        self.assertEqual(gate_check.img_limit("2.5", 0, None, "seedance-prompts"), 30)
        self.assertEqual(gate_check.img_limit("2.0", 0, None, "seedance-prompts"), 9)
        self.assertEqual(gate_check.img_limit("2.5", 0, 7, "seedance-prompts"), 7)   # --max-refs 优先
        self.assertEqual(gate_check.img_limit("2.5", 40, 7), 40)                    # --img-limit 最优先
        self.assertEqual(gate_check.pack_shell("wan3-30"), "wan7")
        self.assertEqual(gate_check.pack_shell(""), "")                             # 没给 → 老判据

    def test_d_validate_prompt_wan_window_identical(self):
        self._same(VALIDATOR, [self.wan, "--model", "wan", "--track", "1"],
                   [self.wan, "--model", "wan", "--track", "1",
                    "--pack", "wan3-30", "--min-seconds", "2", "--max-seconds", "30",
                    "--max-refs", "9"])

    def test_d_validate_prompt_h3_default_window_identical(self):
        # prompt_gate 那处硬写的等价路线：minih3-15 = 4–15s（今天 --model h3 的原生窗），
        # 所以 20s 的稿在两串参数下都必须报 H3 越界。
        code, out = self._same(VALIDATOR, [self.h3, "--model", "h3", "--track", "1"],
                               [self.h3, "--model", "h3", "--track", "1",
                                "--pack", "minih3-15", "--min-seconds", "4", "--max-seconds", "15",
                                "--max-refs", "9"])
        self.assertEqual(code, 1)
        self.assertIn("越界", out)

    def test_d_validate_prompt_wan_window_accepts_20s(self):
        code, out = self._run(VALIDATOR, [self.h3, "--model", "wan", "--track", "1"])
        self.assertNotIn("越界", out)
        self.assertEqual(code, self._run(VALIDATOR, [self.h3, "--model", "wan", "--track", "1",
                                                     "--pack", "wan3-30", "--min-seconds", "2",
                                                     "--max-seconds", "30", "--max-refs", "9"])[0])

    def test_d_validate_prompt_seedance_branch_identical(self):
        self._same(VALIDATOR, [self.seed, "--model", "2.5", "--track", "1"],
                   [self.seed, "--model", "2.5", "--track", "1",
                    "--pack", "seedance-prompts", "--min-seconds", "2", "--max-seconds", "30",
                    "--max-refs", "30"])

    def test_d_illegal_model_still_exits_two(self):
        self.assertEqual(self._run(VALIDATOR, [self.wan, "--model", "bogus"])[0], 2)

    def test_d_unknown_pack_falls_back_without_changing_the_verdict(self):
        """坏 --pack：只告警一行，判定仍按 --model 的老口径（exit code 不变，不把机检炸掉）。"""
        base_code, base_out = self._run(VALIDATOR, [self.wan, "--model", "wan", "--track", "1"])
        code, out = self._run(VALIDATOR, [self.wan, "--model", "wan", "--track", "1",
                                          "--pack", "no-such-pack"])
        self.assertIn("--pack no-such-pack 不在 config/route_packs.json 里", out)
        self.assertEqual(code, base_code)
        self.assertEqual(out.split("\n", 1)[1] if out.startswith("[!]") else out, base_out)

    def test_d_self_tests_still_green(self):
        self.assertEqual(self._run(GATE_CHECK, ["--self-test"])[0], 0)
        self.assertEqual(self._run(VALIDATOR, ["--self-test"])[0], 0)


class StyleAndRenderCallSiteTest(unittest.TestCase):
    """C/B 面的调用点：stage_gates 与 Agents/checks 走的是同一套 caps 位。"""

    def test_check_feed_draft_follows_caps(self):
        """调用点只剩包判定这一条路：没有任何「认不出包就退回旧判据」的分支。"""
        from Agents import checks
        from end import gates
        for value in ("h3", "", "2.5", "2.0", "H3", " h3 ", "  ", None, "unknown-model"):
            legacy = old_style_lock(value)
            self.assertEqual(gates.style_lock_required(value), legacy,
                             "锁值 %r：画风锁附加位与旧口径不符" % (value,))
            self.assertEqual(gates.skeleton_gate_required(value), legacy,
                             "锁值 %r：镜号骨架附加位与旧口径不符" % (value,))
        # 能被包识别的锁值一律以 caps 为准：wan3 旧口径按名字算「非 h3」不附加，换包判据后与
        # h3 同包 → 附加。这条是本轮声明过的唯一分歧，见 test_b_divergences_are_declared。
        self.assertTrue(gates.style_lock_required("wan3"))
        self.assertTrue(gates.skeleton_gate_required("wan3"))
        self.assertTrue(callable(checks.check_feed_draft))

    def test_no_legacy_predicate_left_at_the_call_sites(self):
        """本轮拆干净：Python 侧的闸门判据里不许再出现「退回旧判据」的字面量分支。

        留在 CLI 侧的是另一类东西——**没传 --pack 时 CLI 自己的老表接管**（gate_check 的
        IMG_LIMIT_BY_MODEL / validate_prompt 的 --model 分档）：删掉它会让老命令行变严，
        那是 lead 定下的等价红线，不是旧判据兜底。
        """
        import inspect
        for path in ("end/gates.py", "end/stage_gates.py", "Agents/checks.py",
                     "end/rerun.py", "end/prompt_gate.py", "end/server.py"):
            text = Path(ROOT, path).read_text(encoding="utf-8")
            for line in text.splitlines():
                code = line.split("#", 1)[0]
                if line.strip().startswith("#"):
                    continue
                self.assertNotIn('== "h3"', code, "%s 还留着旧判据：%s" % (path, line.strip()))
                self.assertNotIn('in ("h3"', code, "%s 还留着旧判据：%s" % (path, line.strip()))
                self.assertNotIn('or "h3"', code, "%s 还留着旧判据：%s" % (path, line.strip()))

    def test_stage_gates_imports_the_caps_helpers(self):
        from end import stage_gates
        self.assertTrue(callable(stage_gates.style_lock_required))
        self.assertTrue(callable(stage_gates.skeleton_gate_required))

    def test_prompt_gate_hardcoded_route_is_data_driven(self):
        """旧 prompt_gate.py:182 硬写 --model h3 → 4–15s/9 图；等价包 = minih3-15，取值不变。"""
        from end import prompt_gate
        flags = prompt_gate.pack_flags(prompt_gate.LEGACY_FEED_PACK)
        self.assertEqual(flags, ["--pack", "minih3-15", "--min-seconds", "4",
                                 "--max-seconds", "15", "--max-refs", "9"])
        # --model 的老拼法从包里的 validator.key 反查，不再写死名字
        self.assertEqual(prompt_gate.validator_flag(prompt_gate.LEGACY_FEED_PACK), "h3")
        self.assertEqual(prompt_gate.validator_flag("wan3-30"), "wan")
        self.assertEqual(prompt_gate.validator_flag("no-such-pack"), "")
        self.assertEqual(prompt_gate.pack_flags("no-such-pack"), [])


if __name__ == "__main__":
    unittest.main()
