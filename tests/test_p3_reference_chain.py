"""封装稿的「参考素材引用」必须真的变成提交时的 reference_image。

实测项目 fc88537177c8（happywan-45，45 秒 1 单元）报「已暂停：参考模式没有可用的参考图」，
而 7 张资产图全部生成成功、封装稿里明写 图1…图5。三个缺陷叠在一起才断的：

1. `ids_from_reference_cite` 收完第一条就 `break`，且不剥 `（说明）` 后缀
   → 5 行只解析出 1 条，且那条还是匹配不上资产 id 的 `图1（玩家视角手部资产）`。
2. `_feed_shot_images` 根本不读引用段（只认分镜格式的 `资产：` 行），
   1 单元 = 整片时 `unit_storyboard_images` 给的是空列表，而旧代码写
   `if board_images is not None` → 空列表也算"有数据"，直接返回空 images。
3. 存下来的提交记录声明 `video_mode="reference"` 但 images 为空（第 1 条时期写的），
   `mode == "reference"` 分支用这个空列表**覆盖**刚算出来的 5 张。

任何一条单独修都不够，所以三条分别钉住。
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from end.seam_ledger import ids_from_reference_cite  # noqa: E402
from end.workflow_from_spec import _feed_shot_images, collect_steps  # noqa: E402

UNIT = """## 【封装单元 1/1】
duration: 45
总体描述:
一段测试画面。
参考素材引用:
图1（玩家视角手部资产）
图2（水果堆资产）
图3（底部房屋资产）
图4（操作按钮资产）
图5（游戏界面母版场景）
分镜:
分镜1（00:00.000-00:07.000）：画面一
台词:
无台词
音效 / BGM:
环境声
风格 / 情绪:
画面风格：测试
负向清单:
不要字幕
"""
KNOWN = {"图1", "图2", "图3", "图4", "图5", "图6", "A1"}


class CiteParserTest(unittest.TestCase):
    def test_a_every_cited_line_becomes_an_id(self):
        self.assertEqual(
            ["图1", "图2", "图3", "图4", "图5"], ids_from_reference_cite(UNIT),
            "逐行引用必须全收到，且 `（说明）` 后缀要剥掉才能对上资产 id")

    def test_b_absent_field_returns_none(self):
        self.assertIsNone(ids_from_reference_cite("## 【封装单元 1/1】\nduration: 45\n"))


class FeedImagesSourceTest(unittest.TestCase):
    def test_c_reference_cite_is_a_real_source(self):
        images, kind = _feed_shot_images(UNIT, KNOWN, None, None)
        self.assertEqual(["图1", "图2", "图3", "图4", "图5"], images)
        self.assertEqual("feed_reference_cite", kind)

    def test_d_empty_board_images_does_not_short_circuit(self):
        """空的分镜资产列表 = 这一路没数据，不等于"这单元不该有参考图"。"""
        images, kind = _feed_shot_images(UNIT, KNOWN, None, [])
        self.assertEqual(["图1", "图2", "图3", "图4", "图5"], images,
                         "board_images 为 [] 时旧代码直接返回空（is not None 判据）")
        self.assertNotEqual("storyboard_assets", kind)


class RealProjectRegressionTest(unittest.TestCase):
    """用真实失败项目 fc88537177c8 的盘上数据回归（不在就跳过，不造合成形状）。

    合成 spec 复现不了这条链：`units_for_submit` / `unit_storyboard_images` 读的键
    与真实 spec 有差异，凑出来的 fixture 只会证明我写的形状自洽，证明不了真问题。
    """

    PROJECT = os.path.join(REPO, "data", "web_projects", "fc88537177c8")

    def test_e_collect_steps_carries_the_five_cited_images(self):
        import json

        spec_path = os.path.join(self.PROJECT, "spec.json")
        locks_path = os.path.join(self.PROJECT, "locks.json")
        if not (os.path.isfile(spec_path) and os.path.isfile(locks_path)):
            self.skipTest("回归样本项目不在盘上")
        with open(spec_path, encoding="utf-8") as handle:
            spec = json.load(handle)
        with open(locks_path, encoding="utf-8") as handle:
            locks = json.load(handle)
        _assets, shots = collect_steps(spec, locks=locks)
        self.assertEqual(1, len(shots), "1 单元 = 整片")
        self.assertEqual(["图1", "图2", "图3", "图4", "图5"], shots[0].get("images"),
                         "封装稿引用了 5 张，提交单位就必须带 5 张（空的历史记录不许抹掉它）")


class SubmitCapRouteAwareTest(unittest.TestCase):
    """提交截断必须读**这条路线**的厂商天花板，不是默认包的。

    旧写法 `ref_image_limit()`（无身份）对 happywan-45 也返回 wan3-30 的 9：
    那个数既不是这条路线的天花板（50），也不是现网交付能力（8），
    而是"另一条路线的天花板"冒充本路线事实——暗渠的第四处实例。
    """

    def _media(self, count, pack_id):
        from end.render.prompts import assemble_shot_media

        shot = {"id": "S01", "images": ["图%d" % i for i in range(1, count + 1)]}

        def url_for(asset_id):
            return "https://signed.invalid/%s" % asset_id, None

        _aspect, media = assemble_shot_media(shot, "reference", url_for, pack_id=pack_id)
        return [m["url"] for m in media]

    def test_f_existing_nine_image_shots_lose_nothing(self):
        """真实盘上有 9 张挂图的镜头，wan3-30 天花板也是 9 —— 一个都不许被静默压掉。

        这一条故意反对"顺手改成 effective_ref_image_cap(=8)"：那等于修 bug 时丢素材，
        与之前拒绝把 `--max-refs` 夹到 8 是同一条纪律。交付能力那道墙留在素材链路
        （`MAX_SHOT_REFERENCES` / `cap_reference_ids`）自己那一层。
        """
        self.assertEqual(9, len(self._media(9, "wan3-30")))
        self.assertEqual(9, len(self._media(9, "happywan-45")))

    def test_g_the_route_value_is_actually_consulted(self):
        """两条路线必须给出**不同**答案——否则说明根本没读包值，只是又一个常数。"""
        self.assertEqual(50, len(self._media(55, "happywan-45")), "happywan 厂商天花板 50")
        self.assertEqual(9, len(self._media(55, "wan3-30")), "wan3 厂商天花板 9")

    def test_h_unknown_route_does_not_silently_use_a_number(self):
        """包表里没有这条路线 → 报错，不拿某个常数冒充本路线上限。"""
        with self.assertRaises(ValueError):
            self._media(9, "no-such-pack")


if __name__ == "__main__":
    unittest.main()
