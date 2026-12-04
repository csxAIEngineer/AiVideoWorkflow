"""Confirm-stale context drift heal: an acknowledged accept of the EXACT current
script body must not dead-end renders when mutable process/chain logs drift the
context hash after the accept. Script-body change still blocks.
"""

import json
import tempfile
import unittest
from pathlib import Path

from end.script_review import content_hash, current_script, downstream_allowed, load_reviews, story_context


def setUpModule():
    from tests.offline_guard import install

    install()


def tearDownModule():
    from tests.offline_guard import uninstall

    uninstall()


class ConfirmDriftTest(unittest.TestCase):
    def _folder(self, script="## S01\n动作：她捡起手机。"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "_内部_").mkdir(parents=True)
        (folder / "_内部_" / "剧本.md").write_text(script, encoding="utf-8")
        return folder

    def _accept(self, folder, script_hash, context_hash="stale-context", brief_hash=None, brief_norm=None):
        row = {"acknowledged": True, "script_hash": script_hash, "context_hash": context_hash}
        if brief_hash is not None:
            row["brief_hash"] = brief_hash
        if brief_norm is not None:
            row["brief_norm"] = brief_norm
        (folder / "reviews.json").write_text(json.dumps({"human_accept": row}), encoding="utf-8")

    def test_brief_change_blocks_heal(self):
        from end.script_review import brief_fingerprint
        folder = self._folder()
        script, _ = current_script(folder)
        self._accept(folder, content_hash(script), brief_hash=brief_fingerprint("立项原文"), brief_norm=2)
        ok, _reason = downstream_allowed(folder, brief="换成另一条要求")
        self.assertFalse(ok)

    def test_machine_appended_brief_still_heals(self):
        from end.script_review import brief_fingerprint
        folder = self._folder()
        script, _ = current_script(folder)
        core = "立项原文"
        self._accept(folder, content_hash(script), brief_hash=brief_fingerprint(core), brief_norm=2)
        appended = core + " 画幅：16:9\n已上传图素材：\n- U1\n  素材读图：主体。"
        ok, reason = downstream_allowed(folder, brief=appended)
        self.assertTrue(ok, reason)

    def test_stale_context_heals_when_script_unchanged(self):
        folder = self._folder()
        script, clash = current_script(folder)
        self.assertFalse(clash)
        self._accept(folder, content_hash(script))
        ok, reason = downstream_allowed(folder, brief="立项原文")
        self.assertTrue(ok, reason)
        state = load_reviews(folder)
        self.assertEqual(state["human_accept"]["context_hash"], content_hash(story_context(folder, "立项原文")))

    def test_script_change_still_blocks(self):
        folder = self._folder()
        self._accept(folder, content_hash("旧稿不一样"))
        ok, reason = downstream_allowed(folder, brief="立项原文")
        self.assertFalse(ok)

    def test_no_accept_still_blocks(self):
        folder = self._folder()
        ok, reason = downstream_allowed(folder, brief="立项原文")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()