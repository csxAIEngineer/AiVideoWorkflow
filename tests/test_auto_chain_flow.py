"""按稿继续（accept_as_is / human_release）后的自动链契约。

剧本确认后，asset→storyboard→feed→seam 中间阶段全自动推进到出片前
（prompts_ready/done），中间不再停「继续」；render 仍是独立的 projects.render。
本文件钉住两件事：
  1. 正面：按稿继续后只排 1 个 write task，writer 被多阶段调用，链跑完中间阶段
     直达 prompts_ready，中间无 gate 停点，不出图。
  2. 失败仍停：资产机检失败时仍停在资产门修复预算内，只排 1 个 write task。

setUp/tearDown 与 fixture 复用 tests/test_script_accept.py 的 HumanReleaseWorkerTest
（真实队列、离线 guard、stage-aware writer），这里只新增契约测试，不重复跑既有套件。
"""

import unittest
from unittest.mock import patch

from end.db import read_project
from end.script_repair import official_script
from end.script_review import content_hash, load_reviews
from end.server import resume_agent_tasks
from end.stage_runner import REPAIR_LIMIT

# 只导入模块、以属性引用 fixture 基类，不把 TestCase 子类绑到本模块命名空间，
# 避免 HumanReleaseWorkerTest 被 pytest 在本文件里重复收集执行。
from tests import test_script_accept as _accept_mod

_SCRIPT = _accept_mod._SCRIPT


class AutoChainFlowTest(unittest.TestCase):
    def setUp(self):
        _accept_mod.HumanReleaseWorkerTest.setUp(self)

    def tearDown(self):
        _accept_mod.HumanReleaseWorkerTest.tearDown(self)

    _project = _accept_mod.HumanReleaseWorkerTest._project
    _get = _accept_mod.HumanReleaseWorkerTest._get
    _accept = _accept_mod.HumanReleaseWorkerTest._accept
    _writer = _accept_mod.HumanReleaseWorkerTest._writer
    _wait = _accept_mod.HumanReleaseWorkerTest._wait

    def _counting_submit(self):
        import end.server as server

        real_submit = server.submit_agent_task
        submits = []

        def submit(task):
            submits.append((task.kind, task.project_id))
            return real_submit(task)

        return patch("end.server.submit_agent_task", side_effect=submit), submits

    def test_accept_as_is_chains_to_prompts_ready_with_one_write_task(self):
        self._writer(True)
        folder = self._project()
        token = self._get()["base_token"]
        sub_patch, submits = self._counting_submit()
        with sub_patch:
            view = self._accept(
                base_token=token,
                idempotency_key="flow-pass",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
            self.assertEqual(view["continue_stage"], "asset")
            self.assertFalse(view["continue_paid"])
            self._wait()
        # 排队安全：整条自动链只排了 1 个 write task（链是 run_project_gated 内部循环）。
        self.assertEqual(submits, [("write", "a1b2c3d4e511")])
        # writer 被多阶段调用（区别于 submit 次数）：资产/分镜/封装/衔接都写到。
        joined = "\n".join(self.calls)
        self.assertGreater(len(self.calls), 1)
        self.assertIn("任务：资产锁定", self.calls[0])
        for marker in ("任务：分镜", "任务：提示词封装", "任务：分镜衔接"):
            self.assertIn(marker, joined)
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "prompts_ready")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(pipeline["action"], "finish")
        self.assertNotIn("human_release", pipeline)
        for stage in ("script", "asset", "storyboard", "feed", "seam"):
            self.assertIn(stage, pipeline["accepted"])
        # 中间无「继续」gate 停点：终态没有问题卡，末条消息是提示词就绪（出片前停）。
        self.assertIsNone(saved["progress"].get("question"))
        self.assertTrue(saved["messages"][-1]["content"].startswith("提示词已就绪"))
        # 安全语义：正式稿未被 accept 改写，blocked 审稿未被标记通过，链完不再排 task。
        self.assertEqual(official_script(folder), _SCRIPT)
        self.assertEqual(load_reviews(folder)["script"]["status"], "blocked")
        self.assertEqual(resume_agent_tasks(), 0)
        # render 独立：setUp 已把 start_render_thread/_start_explicit_render 钉成报错，
        # 链跑到 prompts_ready 全程没有触发它们（否则测试早已失败）。

    def test_failing_asset_still_stops_on_the_asset_gate_with_one_write_task(self):
        self._writer(False)
        folder = self._project()
        token = self._get()["base_token"]
        sub_patch, submits = self._counting_submit()
        with sub_patch:
            self._accept(
                base_token=token,
                idempotency_key="flow-fail",
                source="official",
                text_hash=content_hash(_SCRIPT),
            )
            self._wait()
        # 失败仍停：只排 1 个 write task，停在资产门修复预算内，不进入分镜/封装。
        self.assertEqual(submits, [("write", "a1b2c3d4e511")])
        saved = read_project("a1b2c3d4e511")
        self.assertEqual(saved["status"], "gate", saved.get("error"))
        self.assertEqual(saved["progress"]["phase"], "gate_asset")
        pipeline = saved["progress"]["pipeline"]
        self.assertEqual(pipeline["current"], "asset")
        self.assertFalse(pipeline.get("passed"))
        # no-op 分账：只有首写是真实模型轮（repairs=1）；其后无可执行 unit 的
        # 空转轮记 noop_skips、不烧预算，noop_stop 有界停门（旧口径把空转算成 3）。
        self.assertEqual(pipeline.get("repairs"), 1)
        self.assertLessEqual(pipeline.get("repairs"), REPAIR_LIMIT)
        self.assertEqual(pipeline.get("noop_skips"), {"asset": 1})
        self.assertTrue(pipeline.get("noop_stop"))
        self.assertNotIn("human_release", pipeline)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("任务：资产锁定", self.calls[0])
        self.assertTrue(all("任务：分镜" not in c and "任务：提示词封装" not in c for c in self.calls))
        self.assertEqual(official_script(folder), _SCRIPT)
        self.assertEqual(resume_agent_tasks(), 0)


if __name__ == "__main__":
    unittest.main()
