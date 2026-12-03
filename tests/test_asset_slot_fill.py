"""Mode-agnostic asset slot-fill fallback (shared completeness floor for fast/refine).

Reproduces the reviewed defect: the asset structural check fails ONLY because a
fill slot is still 【填写】, the regular repair budget (REPAIR_LIMIT) is exhausted,
and the gate used to dead-end into a fast error card. The fallback now does one
bounded model completion through the injected write_model channel, keeps passed
blocks, re-runs the structural check, and only then advances or falls back to the
original failure path. It never reads project.mode.
"""

import tempfile
import unittest
from pathlib import Path

from tests.offline_guard import install, uninstall


def setUpModule():
    install()


def tearDownModule():
    uninstall()


from end.stage_runner import (
    REPAIR_LIMIT,
    SLOT_FILL_LIMIT,
    execute,
    patch_asset_phrases,
)

SLOT_REPORT = "填写槽仍是【填写】，资产稿未填完"
SCRIPT = "# 第001集｜皮肤卫士\n\n出场：女主、小怪兽\n\n▲ 女主坐在床边。\n"
SCRIPT_THREE = "# 第001集｜皮肤卫士\n\n出场：女主、小怪兽、旧角色\n\n▲ 女主坐在床边。\n"


def _role_block(number, title, unfilled=False):
    grid3 = "格3：【填写】" if unfilled else "格3：背面。"
    return "\n".join((
        "#### 图%d · %s（角色）" % (number, title),
        "种类：角色",
        "格位：四格",
        "16:9",
        "全图共 4 格",
        "五官 10 项锁定",
        "声纹",
        "≤8 词音色速览标签",
        "fifth panel",
        "different face",
        "格1：正面。",
        "格2：侧面。",
        grid3,
        "格4：特写。",
    ))


def _roles(pieces):
    return ["角色"] * len(pieces)


# On-disk drafts are the mechanically patched text (what execute stores before the
# first check), so the block checker passes and the ONLY failure is the fill slot.
RAW_UNFILLED = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽", unfilled=True))) + "\n"
DRAFT_UNFILLED = patch_asset_phrases(RAW_UNFILLED, classify=_roles)
RAW_FILLED = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽"))) + "\n"
DRAFT_FILLED = patch_asset_phrases(RAW_FILLED, classify=_roles)


def _locks():
    return {
        "track": "1",
        "source": "1",
        "model": "h3",
        "aspect": "16:9",
        "duration_seconds": 15,
        "material_mode": "M1",
    }


def _exhausted_pipeline(report=SLOT_REPORT, repairs=REPAIR_LIMIT):
    return {
        "current": "asset",
        "accepted": ["script"],
        "action": "rewrite",
        "passed": False,
        "only": "",
        "repair": report,
        "report": report,
        "repairs": repairs,
    }


def _project(pipeline, mode=None):
    project = {
        "template": "short-drama-director",
        "model": "qwen3.8-flash",
        "brief": "女主手臂很痒。",
        "progress": {"pipeline": dict(pipeline)},
    }
    if mode is not None:
        project["mode"] = mode
    return project


def _folder(script, assets):
    folder = Path(tempfile.mkdtemp())
    internal = folder / "_内部_"
    internal.mkdir()
    (internal / "剧本.md").write_text(script + "\n", encoding="utf-8")
    (internal / "assets.md").write_text(assets, encoding="utf-8")
    return folder


class _NoModeProject(dict):
    """Fails closed if any code on the execute path reads project.mode."""

    def get(self, key, default=None):
        if key == "mode":
            raise AssertionError("slot-fill fallback must not read project.mode")
        return super().get(key, default)

    def __getitem__(self, key):
        if key == "mode":
            raise AssertionError("slot-fill fallback must not read project.mode")
        return super().__getitem__(key)


class AssetSlotFillTest(unittest.TestCase):
    def _writer(self, calls, reply):
        def writer(brief, skill_pack="", debug_dir=None, model=None, template=None, **kwargs):
            calls.append(brief)
            return dict(reply)
        return writer

    def test_exhausted_slot_only_failure_triggers_one_completion_and_passes(self):
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        outcome = execute(
            _project(_exhausted_pipeline()),
            folder,
            _locks(),
            self._writer(calls, {"image_prompts": DRAFT_FILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1, "exactly one bounded completion call")
        # The completion brief carries script + locks + current draft and the fill-only instruction.
        self.assertIn("槽位补全", calls[0])
        self.assertIn("【填写】", calls[0])
        self.assertIn("女主", calls[0])
        self.assertIn("当前资产稿", calls[0])
        pipeline = outcome["progress"]["pipeline"]
        self.assertTrue(pipeline["passed"], pipeline.get("report"))
        self.assertEqual(pipeline["slot_fills"], {"asset": 1})
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertNotIn("【填写】", stored)
        self.assertIn("图1 · 女主", stored)
        self.assertIn("图2 · 小怪兽", stored)
        self.assertNotIn("【填写】", outcome["spec"].get("image_prompts") or "")

    def test_completion_still_failing_falls_back_to_original_failure_path(self):
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        outcome = execute(
            _project(_exhausted_pipeline()),
            folder,
            _locks(),
            # Model hands back a draft that still has the unfilled slot.
            self._writer(calls, {"image_prompts": DRAFT_UNFILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1)
        pipeline = outcome["progress"]["pipeline"]
        self.assertFalse(pipeline["passed"])
        self.assertEqual(outcome["terminal"], "gate")
        self.assertIn("填写槽", pipeline["report"])
        self.assertEqual(pipeline["slot_fills"], {"asset": 1})
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        self.assertIn("【填写】", stored)

    def test_completion_budget_is_bounded_and_not_repeated(self):
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        writer = self._writer(calls, {"image_prompts": DRAFT_UNFILLED})
        first = execute(
            _project(_exhausted_pipeline()), folder, _locks(), writer, lambda *a, **k: "pack"
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(first["progress"]["pipeline"]["slot_fills"], {"asset": 1})
        # Re-enter the exhausted gate (next rewrite round): budget already used.
        again = dict(first["progress"]["pipeline"])
        again.update({"action": "rewrite", "passed": False, "report": SLOT_REPORT,
                      "repair": SLOT_REPORT, "repairs": REPAIR_LIMIT})
        second = execute(
            _project(again), folder, _locks(), writer, lambda *a, **k: "pack"
        )
        self.assertEqual(len(calls), 1, "no second completion once the budget is consumed")
        self.assertEqual(second["progress"]["pipeline"]["slot_fills"], {"asset": 1})
        self.assertFalse(second["progress"]["pipeline"]["passed"])
        self.assertEqual(SLOT_FILL_LIMIT, 1)

    def test_passed_blocks_are_kept_verbatim_even_if_model_rewrites_them(self):
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        # Model tries to rewrite the already-passed 图1 body; the merge must keep it.
        tampered = DRAFT_FILLED.replace("格1：正面。", "格1：被模型改写的正面。", 1)
        outcome = execute(
            _project(_exhausted_pipeline()),
            folder,
            _locks(),
            self._writer(calls, {"image_prompts": tampered}),
            lambda *a, **k: "pack",
        )
        self.assertTrue(outcome["progress"]["pipeline"]["passed"], outcome["progress"]["pipeline"].get("report"))
        stored = (folder / "_内部_" / "assets.md").read_text(encoding="utf-8")
        fig1 = stored.split("#### 图1 · 女主", 1)[1].split("#### 图2", 1)[0]
        self.assertIn("格1：正面。", fig1)
        self.assertNotIn("被模型改写的正面", fig1)
        self.assertNotIn("【填写】", stored)

    def test_mixed_failure_is_not_slot_only_and_does_not_trigger_completion(self):
        # Script locks three subjects but the draft has two (one unfilled): the
        # skeleton reports 锁定图号缺失 alongside the slot error -> not slot-only.
        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽", unfilled=True))) + "\n"
        folder = _folder(SCRIPT_THREE, patch_asset_phrases(assets, classify=_roles))
        calls = []
        outcome = execute(
            _project(_exhausted_pipeline(report="锁定图号缺失：图3；" + SLOT_REPORT)),
            folder,
            _locks(),
            self._writer(calls, {"image_prompts": DRAFT_FILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(calls, [], "mixed structural failure must not enter the fill fallback")
        self.assertFalse(outcome["progress"]["pipeline"]["passed"])
        self.assertNotIn("slot_fills", outcome["progress"]["pipeline"])

    def test_completion_does_not_fire_while_regular_repair_can_progress(self):
        # 原场景（repairs=1 + 仅填写槽报告）是无可执行 unit 的空转轮：按 no-op
        # 分账修复，现在立即直路由有界补全（见 tests/test_noop_repair_accounting.py）。
        # 本用例保留原不变量：常规返修仍可执行（缺锁定图3，有 append unit）且预算
        # 未尽时，走真实返修，不触发槽位补全兜底。
        assets = "\n\n".join((_role_block(1, "女主"), _role_block(2, "小怪兽", unfilled=True))) + "\n"
        folder = _folder(SCRIPT_THREE, patch_asset_phrases(assets, classify=_roles))
        calls = []
        outcome = execute(
            _project(_exhausted_pipeline(report="锁定图号缺失：图3；" + SLOT_REPORT, repairs=1)),
            folder,
            _locks(),
            self._writer(calls, {"image_prompts": _role_block(3, "旧角色", unfilled=True)}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1, "regular repair runs while its budget has room")
        self.assertIn("建议修补", calls[0])
        pipeline = outcome["progress"]["pipeline"]
        self.assertFalse(pipeline["passed"])
        self.assertNotIn("slot_fills", pipeline)
        self.assertEqual(pipeline["repairs"], 2, "a real repair round still counts")
        self.assertNotIn("noop_skips", pipeline)

    def test_fast_and_refine_behave_identically_and_never_read_mode(self):
        results = {}
        for mode in ("fast", "refine"):
            folder = _folder(SCRIPT, DRAFT_UNFILLED)
            calls = []
            outcome = execute(
                _project(_exhausted_pipeline(), mode=mode),
                folder,
                _locks(),
                self._writer(calls, {"image_prompts": DRAFT_FILLED}),
                lambda *a, **k: "pack",
            )
            results[mode] = (
                len(calls),
                outcome["progress"]["pipeline"]["passed"],
                (folder / "_内部_" / "assets.md").read_text(encoding="utf-8"),
            )
        self.assertEqual(results["fast"], results["refine"])
        self.assertEqual(results["fast"][0], 1)
        self.assertTrue(results["fast"][1])
        # A project that fails closed on any mode read still completes: the
        # mechanism is a shared floor, independent of the gate_policy mode table.
        folder = _folder(SCRIPT, DRAFT_UNFILLED)
        calls = []
        guarded = _NoModeProject(_project(_exhausted_pipeline()))
        outcome = execute(
            guarded, folder, _locks(),
            self._writer(calls, {"image_prompts": DRAFT_FILLED}),
            lambda *a, **k: "pack",
        )
        self.assertEqual(len(calls), 1)
        self.assertTrue(outcome["progress"]["pipeline"]["passed"])


if __name__ == "__main__":
    unittest.main()
