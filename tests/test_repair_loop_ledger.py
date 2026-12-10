"""返修环必须看得见已记账的失败（`check_feed_draft` 走临时文件，回推 spec 必然失效）。

实测事故（79e5e6284835）：编号对账把「稿面引用 图10、media 只有 9 槽」记进了
`spec["packing_failures"]`，但 P4 的**返修环**用临时文件跑机检，
`gates.load_project_spec` 从临时路径回推不到项目 spec.json → 四本账在返修时全部隐形，
模型只看到"机检没过"却看不到为什么没过，只能凭上一稿措辞猜（F1 那类振荡的燃料）。
"""

import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from Agents import checks  # noqa: E402

# 真实形状：gate-consume 消费的就是这一条（source=board_numbering，owner=feed）
LEDGER = [{
    "source": "board_numbering",
    "owner": "feed",
    "code": "EXT-PACK-05",
    "message": "封装单元 1/1：提示词引用 图10（本单元 media 只有 9 个 reference_image 槽）"
               "→ 厂商按位置会把别的素材当成它",
    "scope": "封装单元 1/1",
    "fix_hint": "二选一：① 回 P3 分镜把 图10 挂进那一镜；② 把稿面引用改成实际挂上的 图1…图9",
}]

FEED = """## 【封装单元 1/1】
duration: 45
总体描述:
测试画面。
参考素材引用:
图1, 图2, 图10
分镜:
分镜1（00:00.000-00:45.000）：测试画面
台词:
无台词
音效 / BGM:
环境声
风格 / 情绪:
画面风格：测试画风
负向清单:
不要字幕
"""


class RepairLoopLedgerTest(unittest.TestCase):
    def _state(self, folder, with_ledger):
        if with_ledger:
            with open(os.path.join(folder, "spec.json"), "w", encoding="utf-8") as handle:
                json.dump({"packing_failures": LEDGER}, handle)
        return {"locks": {"model": "h3", "route": "happywan-45", "material_mode": "M1",
                          "track": "1", "duration_seconds": 45},
                "project_folder": folder,
                "storyboard": "", "shots": []}

    def test_a_the_loop_sees_the_recorded_failure(self):
        """稿面**真的**引用 图10 时，账本条目才是活的。

        夹具不能随便写：消费者（`gates.consume_recorded_failures`）会拿现稿复核每一条账，
        稿面已经不引 图10、或镜头已经挂上它 → 降级成 `PACK-BOOK-STALE` 的 WARN 不拦人。
        这个设计是对的（陈旧账不该继续拦着出片），所以测试必须构造"分叉仍在"的形状。
        """
        with tempfile.TemporaryDirectory() as folder:
            report = checks.check_feed_draft(FEED, self._state(folder, True))
        text = json.dumps(report, ensure_ascii=False)
        self.assertIn("图10", text, "返修环里必须出现已记账的那条：%s" % text[:300])
        self.assertIn("EXT-PACK-05", text)
        self.assertTrue(report.get("errors"), "已记账的 FAIL 必须让这一环判失败，不能只留痕")

    def test_b_no_ledger_is_unchanged(self):
        """没有账（老项目 / 还没落盘）→ 与改前同一条路径，不许凭空报错。"""
        with tempfile.TemporaryDirectory() as folder:
            report = checks.check_feed_draft(FEED, self._state(folder, False))
        text = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("图10", text)
        self.assertNotIn("EXT-PACK-05", text)

    def test_c_missing_folder_does_not_crash(self):
        state = {"locks": {"model": "h3", "material_mode": "M1", "track": "1"}}
        report = checks.check_feed_draft(FEED, state)
        self.assertIsInstance(report, dict)

    def test_d_no_cross_layer_import_added(self):
        """`Agents → end` 是冻结边：账本必须用 stdlib 读，不许为它加 import。"""
        source = open(os.path.join(REPO, "Agents", "checks.py"), encoding="utf-8").read()
        body = source[source.index("def _project_spec("):source.index("def check_feed_draft(")]
        self.assertNotIn("from end.", body)
        self.assertNotIn("import end.", body)


if __name__ == "__main__":
    unittest.main()
