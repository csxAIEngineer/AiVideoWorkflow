"""装配与判据必须取同一个路线身份（跨层不变量）。

这条测试是补出来的：HappyWan 项目里 `AI/skills/registry.parse_route()` 只能从简报头部的
「模型：」行**反推**包，而 happywan-45 没有 alias_of，它的锁是 `model="h3"`（legacy 兜底）
+ `route.pack="happywan-45"` → 反推得到 wan3-30。于是同一条提示词里两套路线事实：
判据/四道门/能力卡按 45，skill 正文（连机检 C1 自己）按 30。模型写 40 秒的单元
按判据合法、按正文是 P0 致命缺陷；分镜"超上限"就是这么来的。
"""

import glob
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from AI.skills import registry                      # noqa: E402
from end.stage_runner import mount_header           # noqa: E402
from locks import lock_brief, route_pack_id         # noqa: E402
import pack_resolver                                # noqa: E402

CASES = (
    ("happywan-45 无 alias_of", {"model": "h3", "route": "happywan-45", "duration_seconds": 45}),
    ("wan3-30 legacy 锁值", {"model": "h3", "duration_seconds": 30}),
    ("seedance 2.0 收窄档", {"model": "2.0", "duration_seconds": 60}),
    ("minih3-15 无 alias_of", {"model": "h3", "route": "minih3-15", "duration_seconds": 15}),
    ("裸 pack id 当锁值", {"model": "happywan-45", "duration_seconds": 45}),
    ("空锁 = 默认路线", {}),
)


def _context(locks, stage="P3"):
    return mount_header(stage, locks, "", "") + "\n" + lock_brief(locks)


class RouteAxisTest(unittest.TestCase):
    def test_a_assembly_pack_equals_judgement_pack(self):
        """核心不变量：装配拿到的包 == 判据拿到的包。"""
        for name, locks in CASES:
            with self.subTest(case=name):
                expected = route_pack_id(locks=locks) or "wan3-30"      # 空锁 = 默认路线
                got = registry.parse_route(_context(locks), stage="P3").get("pack")
                self.assertEqual(expected, got,
                                 "%s：装配解析成 %r，判据要的是 %r —— 提示词会出现两套路线事实"
                                 % (name, got, expected))

    def test_b_axis_line_is_present_and_machine_readable(self):
        """头部必须带机器可读的 `路线：<pack_id>`，不是给人看的 label。"""
        head = mount_header("P3", {"model": "h3", "route": "happywan-45", "duration_seconds": 45}, "", "")
        self.assertIn("路线：happywan-45", head)
        # 「出镜路线：HappyWan 45秒」是人读的那一行，不能被拿去当身份反推
        self.assertNotIn("路线：HappyWan", head)

    def test_c_unknown_pack_falls_back_without_crashing(self):
        """轴写了却不存在的包 → 回落 legacy 反推，不许崩，也不许当成真身份。"""
        ctx = mount_header("P3", {"model": "h3"}, "", "").replace("路线：wan3-30", "路线：no-such-pack")
        got = registry.parse_route(ctx, stage="P3").get("pack")
        self.assertEqual("wan3-30", got, "不存在的包 id 不该被采纳")

    def test_d_prose_slots_match_the_card(self):
        """**原本带 `{{unit_max_seconds}}` 的每一行**，渲染后必须等于路线上限。

        只比卡片与指令行是不够的（这次就是这么躲过自检的）；但也不能按"这行提到了单段上限"
        来抓——正文里有一句「2.5：…单段官方上限 30s」讲的是**别的厂商档位的事实**，
        与当前路线无关，抓它会误报。所以判据钉在"槽位所在行"上：槽是派生值，
        渲染后只能有一个答案。
        """
        locks = {"model": "h3", "route": "happywan-45", "duration_seconds": 45}
        route = registry.parse_route(_context(locks), stage="P3")
        cap = pack_resolver.resolve_pack("happywan-45").limits["unit_seconds"][1]
        checked = 0
        for path in glob.glob(os.path.join(REPO, "AI/skills/manju-laoli-skill/**/*.md"), recursive=True):
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            if "{{unit_max_seconds}}" not in text:
                continue
            rendered = registry.render_md_slots(text, route=route)
            self.assertNotIn("{{", rendered, "%s 还有没渲染的槽" % os.path.basename(path))
            origin = text.splitlines()
            after = rendered.splitlines()
            self.assertEqual(len(origin), len(after), os.path.basename(path))
            for before, line in zip(origin, after):
                if "{{unit_max_seconds}}" not in before:
                    continue
                checked += 1
                numbers = [int(x) for x in re.findall(r"(\d+)\s*(?:秒|s(?![A-Za-z]))", line)]
                self.assertIn(cap, numbers,
                              "%s 槽位行渲染成 %s，路线上限是 %s —— 装配与判据又分家了：\n    %s"
                              % (os.path.basename(path), numbers, cap, line.strip()[:110]))
        self.assertGreaterEqual(checked, 5,
                                "至少该有 5 行真的带槽，否则这条断言是空的（实测 %d 行）" % checked)



class StageAssemblyTest(unittest.TestCase):
    """同一根轴必须管到 **stage 文件装配**，不只管 parse_route。

    第一版只修了 `parse_route`，而 `slice_context.resolve_files()` 内部仍走
    `pack_for_model(model)`（model 是 legacy 锁值 "h3"）→ happywan-45 被翻成 wan3-30，
    包里那条 `happywan-adapter.md` 的 overlay 边从来没被加载过。
    """

    def test_stage_files_follow_the_declared_pack(self):
        for stage, needle in (("P4", "happywan-adapter.md"), ("P5", "happywan-adapter.md")):
            locks = {"model": "h3", "route": "happywan-45", "duration_seconds": 45, "track": "1"}
            route = registry.parse_route(_context(locks, stage), stage=stage)
            files = [str(x).split("/")[-1] for x in registry._slice_module().resolve_files(
                route["stage"], track=str(route["track"]), combat=str(route["combat"]),
                model=str(route["model"]), source=str(route["source"]),
                previs=bool(route.get("previs", False)), pack=str(route.get("pack") or ""))]
            self.assertIn(needle, files, "%s 没加载 %s（装配又退回 legacy 包了）" % (stage, needle))
            self.assertIn("wan-adapter.md", files,
                          "%s 的万相壳本体必须一起挂：差异说明不复述纪律，缺壳就没壳可写" % stage)

    def test_legacy_call_shape_still_works(self):
        """位置参数老形态不能破（`test_slice_stability.py` 与包内脚本都这么调）。"""
        sc = registry._slice_module()
        self.assertTrue(sc.resolve_files("P0"))
        self.assertTrue(sc.resolve_files("P4", model="h3"))
        self.assertTrue(sc.resolve_files("P4", source="1", previs=True))

if __name__ == "__main__":
    unittest.main()