# -*- coding: utf-8 -*-
"""空稿分镜：第一发回生成器重写，第二发仍空才交人工。

实测两连发（项目 5aa10ae8ce59 / 46e7852a720a）：分镜模型这一发把 JSON 回成了 ``{}``，
``storyboard_contract.needs_human`` 认「分镜是空的」→ ``Agents/worker.py:decide`` 立刻
fail/needs_human，自动轮**一次都不重试**就把项目停在 gate_storyboard。

这里钉三件事：
  ① 空稿且 attempt=1 → 不交人工（自动轮再落一次笔）；
  ② 空稿且 attempt≥2 → 交人工（有上限，不会无限烧模型）；
  ③ 其它判据一个字没动：点名到镜的空缺回生成器补；镜头不一致仍直接交人工。

跑法（仓库根）：
    .venv-test/bin/python -m pytest tests/test_storyboard_empty_retry.py -q
"""

import unittest

from end.stage_runner import _STORYBOARD_SHAPE_RETRIES, _storyboard_needs_human


class EmptyStoryboardRetryTest(unittest.TestCase):
    def test_first_empty_board_goes_back_to_the_generator(self):
        self.assertEqual(1, _STORYBOARD_SHAPE_RETRIES)
        self.assertFalse(_storyboard_needs_human(False, "分镜是空的", "", 1))
        self.assertFalse(_storyboard_needs_human(False, "分镜未完成：缺镜号", "   ", 1))

    def test_second_empty_board_stops_for_a_person(self):
        self.assertTrue(_storyboard_needs_human(False, "分镜是空的", "", 2))
        self.assertTrue(_storyboard_needs_human(False, "分镜未完成：缺镜号", "", 3))

    def test_a_missing_attempt_counter_never_retries_forever(self):
        """attempt 读不到（None/0）按"已经用过预算"算：交人工，不靠缺字段换无限重试。"""
        self.assertTrue(_storyboard_needs_human(False, "分镜是空的", "", None))
        self.assertTrue(_storyboard_needs_human(False, "分镜是空的", "", 0))

    def test_a_board_without_shot_ids_also_gets_one_rewrite(self):
        """有正文但一个镜号都没有：格式问题，第一发回生成器，第二发才交人工。"""
        self.assertFalse(_storyboard_needs_human(False, "分镜未完成：缺镜号", "第 1 镜：她进门。", 1))
        self.assertTrue(_storyboard_needs_human(False, "分镜未完成：缺镜号", "第 1 镜：她进门。", 2))

    def test_without_a_shot_skeleton_the_same_shape_stops_for_a_person(self):
        """没有镜头骨架（剧本还没落到可分镜的场次）：重写只是再猜一遍，直接交人工。

        钉住 tests/test_director_pipeline 那两条「失败停点不再重写」：它们的工作目录里
        没有剧本，骨架给不出镜头，所以即便回的是「缺镜号」也不许自动再写一发。
        """
        self.assertTrue(_storyboard_needs_human(
            False, "分镜未完成：缺镜号", "段1她进门。", 1, shot_skeleton=False))
        self.assertTrue(_storyboard_needs_human(
            False, "分镜是空的", "", 1, shot_skeleton=False))

    def test_shot_relation_mismatch_still_stops_for_a_person(self):
        """结构/镜头对不上不是改格式能修的：一发都不重试，直接交人工。"""
        self.assertTrue(_storyboard_needs_human(False, "镜头不一致：分镜有 3 镜，剧本有 2 场", "## S01\n", 1))

    def test_named_gap_and_non_empty_board_keep_the_old_policy(self):
        # 点名到镜的空缺：回生成器补，与 attempt 无关
        self.assertFalse(_storyboard_needs_human(False, "分镜未完成：S01 缺时长", "## S01\n", 1))
        self.assertFalse(_storyboard_needs_human(False, "分镜未完成：S01 缺时长", "", 1))
        # 非空稿的结构失败：第二发起交人工（缺镜号第一发回生成器，见上面那条）
        self.assertTrue(_storyboard_needs_human(False, "分镜未完成：缺镜号", "一段没有镜号的正文", 2))
        # 机检通过不交人工
        self.assertFalse(_storyboard_needs_human(True, "", "", 1))
        # 非 human 类失败（普通机检 FAIL）走返修，不受本补丁影响
        self.assertFalse(_storyboard_needs_human(False, "机检没过：时长合计 55", "", 1))


if __name__ == "__main__":
    unittest.main()
