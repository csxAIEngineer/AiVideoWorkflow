"""judge 拦下的候选给一条「确认放行」路：人工拍板采用，不是自动绕过。

用户策略：动作细化优化直接放行；情节变更人工确认一下就可以继续放行。
此前 judge 拦下（unanchored/unclassified 等）只给「再修一次/查看/保持原稿」，**没有放行选项**，
用户卡死。现在加「确认放行」：显式人的决定，仍过原稿/要求/问题清单三重哈希校验，并留痕。

⚠️ 「动作细化自动放行」（免确认）是另一回事：可靠区分动作 vs 情节是语义判断，
纯关键词启发式会把「镜头拉远定格在主角杀死对手瞬间」这类情节也误放，故未做自动放行。
"""

import json
import tempfile
import unittest
from pathlib import Path

from end.script_repair import (
    _save_candidate,
    candidate_question,
    load_candidate,
    official_script,
    promote_candidate,
)
from end.script_review import content_hash, save_reviews

_ORIGINAL = "【0-8s】阿青丝站在门口。\n音效：风声。"
_CANDIDATE = "【0-8s】阿青丝站在门口，镜头缓缓拉远。\n音效：风声。"
_REQUIREMENTS = "阿青丝出场。"


class JudgeConfirmReleaseTest(unittest.TestCase):
    def _folder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        (folder / "_内部_").mkdir(parents=True)
        (folder / "_内部_" / "剧本.md").write_text(_ORIGINAL + "\n", encoding="utf-8")
        save_reviews(folder, {"script": {"status": "blocked", "issues": [],
                                         "script_hash": content_hash(_ORIGINAL), "context_hash": "x"}})
        return folder

    def _blocked_candidate(self, folder):
        row = {
            "status": "blocked",
            "reason": "无法确定这处改动是动作细化还是情节变更，需要人工确认：镜头缓缓拉远",
            "candidate": _CANDIDATE,
            "validation": {"stage": "judge", "source": "unanchored", "evidence": "镜头缓缓拉远"},
            "source_hash": content_hash(_ORIGINAL),
            "requirements_hash": content_hash(_REQUIREMENTS),
            "issues_hash": content_hash(json.dumps([], ensure_ascii=False, sort_keys=True)),
            "attempts": 1,
        }
        _save_candidate(folder, row)
        return row

    def test_question_offers_confirm_release_when_candidate_exists(self):
        folder = self._folder()
        self._blocked_candidate(folder)
        reply, options = candidate_question(load_candidate(folder))
        self.assertIn("需要人工确认", reply)
        self.assertIn("确认放行", options)
        self.assertIn("保持原稿", options)

    def test_blocked_candidate_not_adopted_without_human_confirm(self):
        folder = self._folder()
        self._blocked_candidate(folder)
        ok, _reason = promote_candidate(folder, _REQUIREMENTS)
        self.assertFalse(ok, "未经人工确认不得采用 blocked 候选")
        self.assertEqual(official_script(folder), _ORIGINAL)

    def test_human_confirm_adopts_and_records(self):
        folder = self._folder()
        self._blocked_candidate(folder)
        ok, reason = promote_candidate(folder, _REQUIREMENTS, human_confirmed=True)
        self.assertTrue(ok, reason)
        self.assertEqual(official_script(folder), _CANDIDATE)
        self.assertTrue(load_candidate(folder).get("human_confirmed"), "人工放行必须留痕")

    def test_human_confirm_still_rejects_stale_original(self):
        folder = self._folder()
        self._blocked_candidate(folder)
        (folder / "_内部_" / "剧本.md").write_text(_ORIGINAL + "原稿变了。\n", encoding="utf-8")
        ok, reason = promote_candidate(folder, _REQUIREMENTS, human_confirmed=True)
        self.assertFalse(ok)
        self.assertIn("原稿已经变了", reason)

    def test_no_candidate_no_confirm_option(self):
        folder = self._folder()
        _save_candidate(folder, {"status": "blocked", "reason": "x",
                                 "validation": {"stage": "judge", "source": "unanchored"}})
        _reply, options = candidate_question(load_candidate(folder))
        self.assertNotIn("确认放行", options, "没有候选就不该给放行选项")

    def test_unanchored_change_auto_passes(self):
        """用户策略：分不清动作细化/情节变更（unanchored）直接放行，不再 block。"""
        from end.script_repair import judge_candidate
        original = "阿青丝站在门口。"
        candidate = "阿青丝站在门口，镜头缓缓拉远。"
        issues = [{"id": "S01", "severity": "block", "evidence": "站在门口", "reason": "x"}]
        added = [{"issue_id": "S01", "before": "这句不在原文", "after": "镜头缓缓拉远",
                  "declaration": "镜头缓缓拉远"}]
        plan = {"changes": [{"issue_id": "S01", "direction": "镜头语言细化，缓缓拉远收尾"}]}
        review = {"passed": True, "theme_ok": True,
                  "resolutions": [{"id": "S01", "resolved": True, "evidence": "镜头缓缓拉远",
                                   "change": "镜头缓缓拉远", "aligned": True}],
                  "unsupported": [], "new_contradictions": []}
        status, reason, _validation = judge_candidate(
            "阿青丝出场", original, candidate, issues, added, review, plan=plan)
        self.assertEqual(status, "passed", reason)


if __name__ == "__main__":
    unittest.main()
