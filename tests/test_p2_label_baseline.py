# -*- coding: utf-8 -*-
"""P2 标签基线：出镜锁说明 = **路线包投影**，与厂商名 / 内部路由键 / 静帧通道彻底分家。

p25-close 把根 ``locks.route_lock_line`` 的旧 legacy 标签（``model in ("", "h3") →
「出镜：」＋厂商名那一格）换成包投影。旧标签每一阶段简报都带，模型会当路线事实复述——
实测 happywan-45 项目的 ``_内部_/路线.md`` 写着「严格沿用已锁定的只读参数（…MiniMax H3
模型…45 秒时长、单段…）」，锁已经翻成包了、说明还在喊厂商名。本文件是这件事的**回归基线**：

  ① 穷举 锁值 × 路线 组合，逐条算出**期望标签**（期望值从 ``config/route_packs.json`` 现取，
     不写死厂商名也不写死秒数：包表改了、断言跟着改，写死的数字才是真泄漏）；
  ② 认得出包 → 出现该包自己声明的 ``label.short``；行里的厂商名**只许**来自这一格；
     旧的裸标签「出镜：」＋厂商名（无包、无数字）在任何组合下都不许再现；
  ③ 认不出 / 没选 → 恰好「出镜路线：未选定」，且一个厂商字面都没有（MiniMax / Seedance /
     万相 / wan / 海螺 / 即梦 / H3，含大小写）——不许回落成任何"默认厂商"；
  ④ 内部路由键「模型：%s」不掺进来：它的读者是 ``AI/skills.registry.parse_route``，
     喂的是 ``stage_runner.mount_header`` 那份头部；
  ⑤ 静帧通道（``AI/minimax_api.image``）单独钉一条：出镜标签怎么改都不许动它——
     静帧与出镜是两条通道，「顺手把 MiniMax 全删了」会把静帧一起改坏。

纯本地：不联网、不打模型、不写任何生产文件。
"""

import importlib
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PACKS_PATH = os.path.join(ROOT, "config", "route_packs.json")
PREFIX = "出镜路线："

# 出镜说明里**只许**从包 label 那一格出现的厂商字面。静帧通道不在 ban 面内（见
# StillsChannelUntouchedTest），这里只管「给人和模型看的出镜那一行」。
VENDOR_TOKENS = ("MiniMax", "minimax", "海螺", "万相", "即梦", "Seedance", "seedance", "wan", "H3")
# 旧 legacy 标签：包名 + 单段上限 + 段数一格都没有，正是 p25-close 消灭的形状。
LEGACY_BARE_LABEL = re.compile(r"出镜\s*[:：]\s*(MiniMax|海螺|H3)", re.IGNORECASE)
# 标签形状：包名（单段最长 N 秒；本片 M 秒 → K 段）；没时长时只到「单段最长 N 秒」。
LINE_SHAPE = re.compile(
    r"^出镜路线：(?P<name>[^（]+?)（单段最长 (?P<cap>\d+(?:\.\d+)?) 秒"
    r"(?:；本片 (?P<total>\d+(?:\.\d+)?) 秒 → (?P<units>\d+) 段)?）$"
)


def _pack_table():
    with open(PACKS_PATH, encoding="utf-8") as handle:
        raw = json.load(handle)
    return {pack["id"]: pack for pack in raw.get("packs") or []}


PACKS = _pack_table()


def _declared_label(pack_id):
    """包**自己声明**的 label.short（没有则 zh）；不沿 inherits 合并——与 locks.route_label 同一口径。"""
    pack = PACKS.get(pack_id) or {}
    label = pack.get("label") or {}
    return str(label.get("short") or label.get("zh") or "").strip()


def _pack_cap(pack_id, model=None):
    """该包生效的单段上限：``limits.unit_seconds[1]``，旧锁值另看 ``duration_variants`` 收窄档。

    收窄只在**没跨包**时成立（route 指了别的包就以那条包为准），与
    ``locks._unit_entry`` 的口径一致；这里独立算一遍是为了让期望值不来自被测函数本身。
    """
    limits = (PACKS.get(pack_id) or {}).get("limits") or {}
    variants = limits.get("duration_variants") or {}
    key = str(model or "").strip()
    if key in variants:
        return variants[key]
    unit = limits.get("unit_seconds") or []
    return unit[1] if len(unit) == 2 else None


def _text(value):
    number = float(value)
    return str(int(number)) if number.is_integer() else ("%g" % number)


def expect_line(model=None, route=None, total=None):
    """期望标签：包身份 → label → 上限 → 段数（``ceil(总时长 / 上限)``）。认不出 = 未选定。"""
    pack_id = _pack_id_of(model, route)
    name = _declared_label(pack_id) if pack_id else ""
    if not pack_id or not name:
        return PREFIX + "未选定"
    lock_identity = _pack_from_route(route)
    cap = _pack_cap(pack_id, None if lock_identity else model)   # 跨包不收窄（与 _unit_entry 同口径）
    if not cap or not total:
        return PREFIX + name + ("（单段最长 %s 秒）" % _text(cap) if cap else "")
    return "%s%s（单段最长 %s 秒；本片 %s 秒 → %d 段）" % (
        PREFIX, name, _text(cap), _text(total), int(-(-float(total) // float(cap))))


def _pack_from_route(route):
    if isinstance(route, dict):
        return str(route.get("pack") or "").strip().lower()
    return str(route or "").strip().lower()


def _pack_id_of(model, route):
    """期望的包身份：``route.pack`` / 裸 route 优先，其次锁值查 alias_of，再次锁值本身就是包 id。"""
    alias = {}
    for pack_id, pack in PACKS.items():
        for key, value in ((pack.get("alias_of") or {}).items()):
            alias[str(key).strip().lower()] = value
    want = _pack_from_route(route) or str(model or "").strip().lower()
    if not want:
        return ""
    packed = alias.get(want, want)
    return packed if packed in PACKS else ""


def _locks(model=None, route=None, total=None):
    locks = {"model": model, "track": "1", "source": "1", "aspect": "9:16",
             "duration_seconds": total, "seams": [], "material_mode": "M1", "combat": "none"}
    if route is not None:
        locks["route"] = route
    return locks


# --------------------------------------------------------------------------- 组合表
# (说明, 锁值, route, 本片时长, 期望包 id)  —— 认得出包 = 非 None；认不出 / 没选 = ""。
COMBOS = (
    # 旧锁值族
    ("锁值 h3", "h3", None, 30, "wan3-30"),
    ("锁值 h3 · 45 秒（跨档要分段）", "h3", None, 45, "wan3-30"),
    ("锁值 h3 · 90 秒", "h3", None, 90, "wan3-30"),
    ("锁值 H3（大写脏值）", "H3", None, 30, "wan3-30"),
    ("锁值 h3 · 没填时长", "h3", None, None, "wan3-30"),
    ("锁值 2.5", "2.5", None, 30, "seedance-prompts"),
    ("锁值 2.0（duration_variants 收窄到 15）", "2.0", None, 60, "seedance-prompts"),
    ("锁值 2.0 · 45 秒", "2.0", None, 45, "seedance-prompts"),
    ("空锁值 = 还没选", "", None, 45, ""),
    ("锁值缺键", None, None, 45, ""),
    # route.pack 优先于旧锁值
    ("route.pack=happywan-45 + 锁值 h3", "h3", {"pack": "happywan-45"}, 45, "happywan-45"),
    ("route.pack=happywan-45 + 空锁值", "", {"pack": "happywan-45"}, 45, "happywan-45"),
    ("route.pack=happywan-45 + 锁值 2.5", "2.5", {"pack": "happywan-45"}, 45, "happywan-45"),
    ("route.pack=happywan-45 · 90 秒 → 2 段", "h3", {"pack": "happywan-45"}, 90, "happywan-45"),
    ("route 写成裸字符串（现网 locks.json 形状）", "h3", "happywan-45", 45, "happywan-45"),
    ("route.pack=minih3-15（label 自带厂商名）", "h3", {"pack": "minih3-15"}, 45, "minih3-15"),
    ("route.pack=minih3-15 · 30 秒", "h3", {"pack": "minih3-15"}, 30, "minih3-15"),
    ("route.pack=wan3-30（大写脏值）", "h3", {"pack": "WAN3-30"}, 45, "wan3-30"),
    ("route.pack=seedance-prompts", "h3", {"pack": "seedance-prompts"}, 30, "seedance-prompts"),
    ("route 空格 → 回锁值身份", "h3", {"pack": ""}, 30, "wan3-30"),
    # 锁值直接写包 id（P3 起 pack id 与旧锁值平级）
    ("锁值写成 pack id：happywan-45", "happywan-45", None, 45, "happywan-45"),
    ("锁值写成 pack id：minih3-15", "minih3-15", None, 45, "minih3-15"),
    # 认不出 / 未登记
    ("未登记包名", "h3", {"pack": "route-does-not-exist"}, 45, ""),
    ("未登记包名 + 空锁值", "", {"pack": "happywan"}, 45, ""),
    ("没登记的锁值", "gpt-video-9", None, 45, ""),
)


class RouteLabelProjectionTest(unittest.TestCase):
    """①②③：穷举组合的标签投影正确、厂商名只从包 label 来、认不出不回落。"""

    @classmethod
    def setUpClass(cls):
        cls.locks = importlib.import_module("locks")

    def _line(self, locks):
        for row in self.locks.lock_brief(dict(locks)).splitlines():
            if row.startswith(PREFIX) or LEGACY_BARE_LABEL.search(row):
                return row
        return ""

    def test_combo_table_covers_the_declared_packs(self):
        """组合表本身不许空转：四条可选项 + 空槽 + 未登记都得到过。"""
        hits = {pack_id for _d, _m, _r, _t, pack_id in COMBOS}
        for pack_id in ("happywan-45", "wan3-30", "seedance-prompts", "minih3-15", ""):
            self.assertIn(pack_id, hits, "组合表漏了 %r" % pack_id)

    def test_every_combo_projects_the_pack(self):
        for desc, model, route, total, pack_id in COMBOS:
            with self.subTest(combo=desc):
                locks = _locks(model, route, total)
                line = self._line(locks)
                self.assertEqual(line, expect_line(model, route, total))
                self.assertTrue(line.startswith(PREFIX), "标签前缀被改：「%s」" % line)
                self.assertFalse(LEGACY_BARE_LABEL.search(line),
                                 "旧裸标签回潮（与所选路线无关的那一型）：%s" % line)
                if pack_id:
                    # 认得出包 → 包自己声明的 label 出现在说明里
                    self.assertIn(_declared_label(pack_id), line)
                else:
                    # 认不出 → 恰好「未选定」，没有"默认厂商"回落
                    self.assertEqual(line, PREFIX + "未选定")

    def test_vendor_names_only_survive_inside_the_pack_label(self):
        """行里出现厂商字面，只允许是那一格包 label 自带的（minih3-15），不是翻译回legacy 名。"""
        for desc, model, route, total, pack_id in COMBOS:
            with self.subTest(combo=desc):
                line = self._line(_locks(model, route, total))
                body = line[len(PREFIX):]
                label = _declared_label(pack_id) if pack_id else ""
                allowed = body.replace(label, "")      # 把包自述那一格摘掉
                for token in VENDOR_TOKENS:
                    self.assertNotIn(token, allowed,
                                     "摘掉包 label 后还留着厂商名 %r：%s" % (token, line))
                    self.assertNotIn(token.lower(), allowed.lower(),
                                     "摘掉包 label 后还留着厂商名 %r（小写形）：%s" % (token, line))

    def test_unselected_line_has_no_vendor_literal(self):
        """认不出 / 没选：整条**简报**（不止那一行）一个厂商字面都没有。"""
        for desc, model, route, total, pack_id in COMBOS:
            if pack_id:
                continue
            with self.subTest(combo=desc):
                brief = self.locks.lock_brief(_locks(model, route, total))
                for token in VENDOR_TOKENS:
                    self.assertNotIn(token, brief, "未选定路线的简报里还有 %r" % token)
                    self.assertNotIn(token.lower(), brief.lower())
                self.assertNotIn("出镜：", brief)
                self.assertIn(PREFIX + "未选定", brief)

    def test_numbers_come_from_the_pack_not_a_constant(self):
        """段数 = ceil(总时长 / 包上限)：同一锁值换包，数字必须跟着换（旧标签恒写厂商名）。"""
        cases = (
            ("happywan-45", 45, "45 秒", "1 段"),
            ("happywan-45", 90, "45 秒", "2 段"),
            ("wan3-30", 45, "30 秒", "2 段"),
            ("wan3-30", 90, "30 秒", "3 段"),
            ("minih3-15", 45, "15 秒", "3 段"),
            ("seedance-prompts", 60, "30 秒", "2 段"),
        )
        for pack_id, total, cap_text, unit_text in cases:
            with self.subTest(pack=pack_id, total=total):
                line = self._line(_locks("h3", {"pack": pack_id}, total))
                self.assertIn("单段最长 %s" % cap_text, line, line)
                self.assertIn("→ %s" % unit_text, line, line)
                shape = LINE_SHAPE.match(line)
                self.assertTrue(shape, "标签形状不再可解析（别把给人看的那一格改成散文）：%s" % line)
                self.assertEqual(int(shape.group("units")),
                                 int(-(-float(total) // float(shape.group("cap")))),
                                 "段数与「总时长 / 单段上限」对不上：%s" % line)


class RoutingKeyStaysSeparateTest(unittest.TestCase):
    """④：内部路由键「模型：%s」与出镜说明分家，改标签不许顺手改键。"""

    @classmethod
    def setUpClass(cls):
        cls.locks = importlib.import_module("locks")

    def test_route_lock_line_never_writes_the_routing_key(self):
        for desc, model, route, total, _pack in COMBOS:
            with self.subTest(combo=desc):
                line = self.locks.route_lock_line(_locks(model, route, total))
                self.assertNotIn("模型：", line)
                self.assertTrue(line.startswith(PREFIX), line)

    def test_brief_writes_the_routing_key_only_for_non_h3_lock_values(self):
        for model, want in (("h3", False), ("", False), ("2.5", True), ("2.0", True)):
            with self.subTest(model=model):
                brief = self.locks.lock_brief(_locks(model, None, 45))
                self.assertEqual("模型：%s" % model in brief, want,
                                 "「模型：」键的写入条件被改（parse_route 靠它选装配集）")


class StillsChannelUntouchedTest(unittest.TestCase):
    """⑤：静帧是另一条通道。出镜标签改成包投影，不许把静帧侧的厂商名一起「顺手清掉」。"""

    def test_stills_backend_still_names_minimax(self):
        image = importlib.import_module("AI.minimax_api.image")
        self.assertEqual(image.IMAGE_MODEL, "MiniMax-H3-Image",
                         "静帧后端被出镜标签的改动带走了（两条通道，别一起改）")
        self.assertEqual(image.KEY_VAR, "MINIMAX_API_KEY")
        self.assertIn("minimax", image.DEFAULT_BASE_URL.lower())

    def test_outfit_line_never_leaks_into_stills_wording(self):
        """反方向也钉住：出镜那一行不写静帧模型名，出镜标签不是静帧的取值处。"""
        locks = importlib.import_module("locks")
        for desc, model, route, total, _pack in COMBOS:
            with self.subTest(combo=desc):
                line = locks.route_lock_line(_locks(model, route, total))
                self.assertNotIn("Image", line)
                self.assertNotIn("静帧", line)


if __name__ == "__main__":
    unittest.main()
