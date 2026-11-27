"""SF-01: review rows carry two context hashes; confirm compares the story basis.

The review ``context_hash`` includes a confirmed user intent; confirm/accept
paths compare the plain ``story_context`` basis stored as ``base_context_hash``.
Legacy rows without the field fall back to ``context_hash``.
"""

import json
import tempfile
import unittest
from pathlib import Path

from end.script_accept import _review_for
from end.script_opinion import attach_confirmed_intent
from end.script_review import (
    confirm_script,
    content_hash,
    downstream_allowed,
    load_reviews,
    public_semantic,
    review_script,
    save_reviews,
    script_review_context,
    set_reviewer,
    store_prepared_script_review,
    story_context,
)
from tests.offline_guard import install, uninstall

SCRIPT = "她留在镇上教书。"
BRIEF = "原来她留在镇上。"
INTENT = {
    "opinion_id": "op",
    "opinion_revision": 1,
    "opinion": "让她离开小镇。",
    "intent": "user_directed",
    "requirements_hash": "r",
    "base": "official",
    "base_hash": "b",
}
SUSPECT = json.dumps({"issues": [{
    "location": "第1场",
    "evidence": "她留在镇上教书",
    "category": "motivation",
    "severity": "suspect",
    "reason": "动机不明",
    "owner": "script",
    "revision": "补一句动机",
}]}, ensure_ascii=False)


def setUpModule():
    install()


def tearDownModule():
    uninstall()


class ConfirmContextHashTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        (self.folder / "_内部_").mkdir(parents=True)
        (self.folder / "_内部_" / "剧本.md").write_text(SCRIPT + "\n", encoding="utf-8")
        self.calls = []
        self.response = '{"issues":[]}'
        set_reviewer(self._review)

    def tearDown(self):
        set_reviewer(None)
        self.tmp.cleanup()

    def _review(self, messages):
        self.calls.append(messages)
        return self.response

    def _base(self):
        return content_hash(story_context(self.folder, BRIEF))

    def test_intent_review_confirms_and_opens_downstream(self):
        attach_confirmed_intent(self.folder, SCRIPT, INTENT)
        row = review_script(self.folder, brief=BRIEF)
        self.assertEqual(row["status"], "passed")
        self.assertIn("让她离开小镇", self.calls[-1][-1]["content"])
        base = self._base()
        self.assertNotEqual(row["context_hash"], base)
        self.assertEqual(row["base_context_hash"], base)
        ok, reason = confirm_script(self.folder, brief=BRIEF)
        self.assertTrue(ok, reason)
        allowed, why = downstream_allowed(self.folder, brief=BRIEF)
        self.assertTrue(allowed, why)
        semantic = public_semantic(self.folder, None, BRIEF)
        self.assertTrue(semantic["confirmed"])
        self.assertEqual(semantic["script_status"], "passed")
        mapped, status, _issues = _review_for(self.folder, content_hash(SCRIPT), base)
        self.assertEqual((mapped, status), ("match", "passed"))

    def test_suspect_accept_with_intent(self):
        attach_confirmed_intent(self.folder, SCRIPT, INTENT)
        self.response = SUSPECT
        row = review_script(self.folder, brief=BRIEF)
        self.assertEqual(row["status"], "suspect")
        self.assertFalse(confirm_script(self.folder, brief=BRIEF)[0])
        ok, reason = confirm_script(self.folder, accept_suspects=True, brief=BRIEF)
        self.assertTrue(ok, reason)
        allowed, why = downstream_allowed(self.folder, brief=BRIEF)
        self.assertTrue(allowed, why)

    def test_legacy_row_without_base_field_still_confirms(self):
        save_reviews(self.folder, {"script": {
            "status": "passed",
            "reason": "",
            "issues": [],
            "script_hash": content_hash(SCRIPT),
            "context_hash": self._base(),
        }})
        ok, reason = confirm_script(self.folder, brief=BRIEF)
        self.assertTrue(ok, reason)

    def test_brief_change_still_invalidates(self):
        attach_confirmed_intent(self.folder, SCRIPT, INTENT)
        review_script(self.folder, brief=BRIEF)
        ok, reason = confirm_script(self.folder, brief="改成另一个要求。")
        self.assertFalse(ok)
        self.assertIn("重新审查", reason)

    def test_prepared_row_confirms(self):
        attach_confirmed_intent(self.folder, SCRIPT, INTENT)
        context = script_review_context(self.folder, BRIEF, SCRIPT)
        prepared = {
            "status": "passed",
            "reason": "",
            "issues": [],
            "script_hash": content_hash(SCRIPT),
            "context_hash": content_hash(context),
        }
        row = store_prepared_script_review(self.folder, None, BRIEF, prepared)
        self.assertIsNotNone(row)
        self.assertEqual(row["base_context_hash"], self._base())
        ok, reason = confirm_script(self.folder, brief=BRIEF)
        self.assertTrue(ok, reason)

    def test_prepared_snapshot_survives_chain_overwrite(self):
        """SF-02: the worker hashed 05 while it held the specialist partial.

        End stores the report after 05 became the merged draft. A matching
        script_hash means the prepared context snapshot is trusted, not
        recomputed; the base hash stays the current story-context basis.
        """
        chain = self.folder / "_内部_" / "剧本链"
        chain.mkdir(parents=True)
        partial = "专员稿：她留在镇上教书。"
        (chain / "05-正式剧本.md").write_text(partial + "\n", encoding="utf-8")
        worker_context = script_review_context(self.folder, BRIEF, SCRIPT)
        snapshot_hash = content_hash(worker_context)
        (chain / "05-正式剧本.md").write_text(SCRIPT + "\n", encoding="utf-8")
        base = self._base()
        self.assertNotEqual(snapshot_hash, content_hash(script_review_context(self.folder, BRIEF, SCRIPT)))
        prepared = {
            "status": "passed",
            "reason": "",
            "issues": [],
            "script_hash": content_hash(SCRIPT),
            "context_hash": snapshot_hash,
        }
        row = store_prepared_script_review(self.folder, None, BRIEF, prepared)
        self.assertIsNotNone(row)
        self.assertEqual(row["context_hash"], snapshot_hash)
        self.assertEqual(row["base_context_hash"], base)
        self.assertEqual(self.calls, [])
        ok, reason = confirm_script(self.folder, brief=BRIEF)
        self.assertTrue(ok, reason)
        allowed, why = downstream_allowed(self.folder, brief=BRIEF)
        self.assertTrue(allowed, why)
        semantic = public_semantic(self.folder, None, BRIEF)
        self.assertTrue(semantic["confirmed"])
        self.assertEqual(semantic["script_status"], "passed")

    def test_prepared_script_hash_mismatch_is_still_rejected(self):
        from end.script_review import _row_for_gate

        prepared = {
            "status": "passed",
            "reason": "",
            "issues": [],
            "script_hash": content_hash("另一份完全不同的剧本。"),
            "context_hash": self._base(),
        }
        self.assertIsNone(store_prepared_script_review(self.folder, None, BRIEF, prepared))
        row = _row_for_gate(self.folder, None, BRIEF, prepared, False, None)
        self.assertEqual(row["status"], "passed")
        self.assertEqual(len(self.calls), 1)

    def test_settled_skip_row_still_confirms_with_intent_attached(self):
        base = self._base()
        save_reviews(self.folder, {
            "human_accept": {
                "acknowledged": True,
                "script_hash": content_hash(SCRIPT),
                "context_hash": base,
                "issues": [],
            },
            "script": {
                "status": "passed",
                "reason": "",
                "issues": [],
                "script_hash": content_hash(SCRIPT),
                "context_hash": base,
            },
        })
        attach_confirmed_intent(self.folder, SCRIPT, INTENT)
        row = review_script(self.folder, brief=BRIEF)
        self.assertTrue(row.get("skipped_repeat"))
        ok, reason = confirm_script(self.folder, brief=BRIEF)
        self.assertTrue(ok, reason)
        allowed, why = downstream_allowed(self.folder, brief=BRIEF)
        self.assertTrue(allowed, why)


if __name__ == "__main__":
    unittest.main()
