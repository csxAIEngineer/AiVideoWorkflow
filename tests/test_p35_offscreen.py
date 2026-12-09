"""P3.5 F1 · 画外音死结（A 案）+ 两条前置（SLOT_CONTRACT 单一真源、审查认识说话人依赖）。

复现的死结（docs/p35-scaffold-repair-deadlock.md §2.4 第 2/3/10 行）：
机检要求「说话人 ∈ 出场」，语义审查的 [阻断] 幽灵角色要求「出场里不许有没出场的角色」，
而两侧**归一化规则不同**（说话人侧剥括号、出场侧裸切不剥），于是「主角（画外音）」
写进出场也永远对不上——改哪边都 FAIL，返修预算烧光。

A 案口径：
- 具名画外音（O.S./VO/画外音/内心）不要求登记进出场；登记了也不算违规；
- **出声**对白仍必须在出场名单里（防「人物凭空说话」的真门，不许放宽）；
- 两侧归一化同规则（`_norm_name`：去加粗 + 剥括号注记 + 括号感知切分）。

    python3 -m unittest tests.test_p35_offscreen
"""

import json
import unittest
from pathlib import Path

from Agents.workers.script_skeleton import (
    FILL_SLOTS,
    LOCK_SLOTS,
    SLOT_CONTRACT,
    cast_names_for,
    cast_speaker_facts,
    format_script_skeleton,
    parse_script_scenes,
    scene_speaker_cast_issues,
    script_skeleton,
    script_skeleton_failures,
    slot_cells,
    slot_contract_brief,
    slot_kind,
    speaker_channel,
)

HEAD = """# 第001集｜水果雨·极限消除

- DURATION_TARGET：45 秒
- ASPECT_RATIO：9:16

## EP001-SC01｜内·卡通游戏世界底部视角·日（0s - 45s）
"""

# ① 具名画外音没登记进出场 —— A 案必须放行（旧代码 FAIL）。
OFFSCREEN_UNLISTED = HEAD + """
出场：巨型水果群、木箱障碍、第一人称操作手
情绪：紧张压迫 -> 极致爽快

▲ 第一人称操作手从画面底部探入，指尖带起流光轨迹。

主角（O.S.）：稳住！左边缺口，补上！

主角（O.S.）：太爽了！全部清空！
"""

# ② 同一角色又登记进出场 —— 登记是合法写法，同样不许判失败（旧代码两侧剥法不对称 → FAIL）。
OFFSCREEN_LISTED = HEAD + """
出场：主角（画外音）、巨型水果群、木箱障碍
情绪：紧张压迫 -> 极致爽快

▲ 第一人称操作手从画面底部探入。

主角（O.S.）：稳住！左边缺口，补上！
"""

# ③ 出声说话人缺席 —— 真门，仍 FAIL。
ONSCREEN_ABSENT = HEAD + """
出场：巨型水果群、木箱障碍
情绪：紧张压迫

▲ 女主站在药膏管旁。

女主：好痒……根本停不下来！
"""

# 括号感知切分：出场名自带「（注记/斜杠）」时不再被 / 切碎（§4.0 前置 bug）。
CAST_WITH_SLASH = HEAD + """
出场：主角（拟人化玩家视角/手部动作）、巨型水果群、木箱障碍
情绪：紧张压迫

▲ 主角的手部动作划过天空。

主角：稳住！
"""


def _errors(script):
    return script_skeleton_failures(script, script_skeleton({"locks": {}, "draft": ""}))


class OffscreenMachineCheckTest(unittest.TestCase):
    def test_unregistered_named_offscreen_speaker_passes(self):
        # ①
        self.assertEqual(_errors(OFFSCREEN_UNLISTED), [])

    def test_registered_offscreen_speaker_also_passes(self):
        # ②（旧代码 FAIL：出场侧不剥括号、说话人侧剥）
        self.assertEqual(_errors(OFFSCREEN_LISTED), [])

    def test_slash_inside_cast_note_no_longer_splits_the_name(self):
        self.assertEqual(_errors(CAST_WITH_SLASH), [])
        scene = parse_script_scenes(CAST_WITH_SLASH)[0]
        self.assertEqual(cast_names_for(scene), ["主角", "巨型水果群", "木箱障碍"])

    def test_onscreen_speaker_outside_cast_still_fails(self):
        # ③ 这条不许放宽。
        errors = _errors(ONSCREEN_ABSENT)
        self.assertTrue(errors, errors)
        self.assertTrue(any("女主" in item and "出场" in item for item in errors), errors)
        # 失败文案点明是哪一种，不是只贴名字。
        self.assertTrue(any("出声说话人" in item for item in errors), errors)
        self.assertIn("O.S.", errors[0])

    def test_offscreen_and_onscreen_failures_are_labelled_differently(self):
        script = HEAD + """
出场：巨型水果群
情绪：紧张

▲ 甲站在原地。

主角（VO）：我在画外。
女主：我在画里，但没进出场。
"""
        scene = parse_script_scenes(script)[0]
        issues = scene_speaker_cast_issues(scene)
        kinds = {item["kind"]: item for item in issues}
        self.assertIn("画外音未登记", kinds, issues)
        self.assertIn("出声说话人缺席", kinds, issues)
        self.assertFalse(kinds["画外音未登记"]["blocking"], "A 案：具名画外音缺席不阻断")
        self.assertTrue(kinds["出声说话人缺席"]["blocking"], "出声说话人缺席必须阻断")
        errors = _errors(script)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("出声说话人", errors[0])
        self.assertNotIn("画外音未登记", errors[0])       # 只贴真门那一种，不混分类
        self.assertTrue(all("未登记" not in item for item in errors), errors)

    def test_strict_mode_can_upgrade_offscreen_absence(self):
        script = HEAD + """
出场：巨型水果群
情绪：紧张

主角（O.S.）：稳住！
"""
        scene = parse_script_scenes(script)[0]
        loose = scene_speaker_cast_issues(scene)
        strict = scene_speaker_cast_issues(scene, strict_offscreen=True)
        self.assertFalse(any(item["blocking"] for item in loose), loose)
        self.assertTrue(all(item["blocking"] for item in strict), strict)

    def test_repeated_line_of_same_speaker_is_reported_once(self):
        # 旧代码逐行 append：两句「主角（O.S.）」= 同一条 FAIL 贴两遍。
        script = ONSCREEN_ABSENT + "\n女主：还有一句。\n"
        errors = _errors(script)
        self.assertEqual(len([e for e in errors if "女主" in e]), 1, errors)

    def test_delivery_note_parenthesis_is_not_an_offscreen_marker(self):
        # 「（低声）」是神态，不是画外音 —— 真门不许被括号里的字绕过。
        script = HEAD + """
出场：巨型水果群
情绪：紧张

▲ 女主低头。

女主（低声）：好痒。
"""
        self.assertEqual(speaker_channel("女主（低声）"), ("女主", "onscreen"))
        errors = _errors(script)
        self.assertTrue(any("出声说话人「女主」" in item for item in errors), errors)

    def test_same_name_both_offscreen_and_onscreen_still_fails(self):
        # 去重按「通道+名字」，不是只按名字：同一个角色一句画外一句出声，出声那句仍必须登记。
        script = HEAD + """
出场：巨型水果群
情绪：紧张

▲ 女主在画外，也在画里。

女主（O.S.）：我在画外。
女主：这句没标注。
"""
        errors = _errors(script)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("出声说话人「女主」", errors[0])

    def test_narration_words_keep_their_existing_exemption(self):
        script = HEAD + """
出场：巨型水果群
情绪：紧张

旁白（VO）：水果雨来了。
内心独白（冷峻）：跑。
字幕：守住机会。
"""
        self.assertEqual(_errors(script), [])


class RealStuckDraftsTest(unittest.TestCase):
    """⑤ 那两份真实卡死稿（0003/output/script=V3、0004/output/script=V5）归零。"""

    # V5 全文逐字（取自 data/web_projects/e2dd8f5027f8/debug/trace/0004.json）。
    V5_SCRIPT = """# 第001集｜水果雨·极限消除

- EPISODE_ID：EP001
- SCRIPT_VERSION：SCRIPT-V5
- DURATION_TARGET：45 秒
- ASPECT_RATIO：9:16

## EP001-SC01｜内·卡通游戏世界底部视角·日（0s - 45s）

出场：巨型水果群、木箱障碍、第一人称操作手
情绪：紧张压迫 -> 极致爽快 -> 胜利狂欢

▲ 镜头从地面极低角度仰拍，透过两座米色砖墙建筑的缝隙向上看。天空被密密麻麻的卡通水果遮蔽，红色的苹果、黄色的香蕉、紫色的葡萄堆叠在一起，压迫感极强。

【音效】低沉的引擎轰鸣声混合着水果挤压的嘎吱声，营造即将崩塌的压力。

▲ 一个巨大的红色苹果突然松动，带着残影垂直坠落，砸向画面中央的木箱结构。木箱剧烈震动，灰尘飞扬。

▲ 紧接着，连锁反应开始。蓝色的蓝莓如子弹般射出，橙色的橙子像保龄球一样滚落。一只戴着白色手套的第一人称操作手从画面底部边缘快速探入，指尖带起流光轨迹，在空中划出引导线，指挥掉落的水果精准匹配。

主角（O.S.）：稳住！左边缺口，补上！

▲ 三颗同色的绿色西瓜在空中碰撞，瞬间爆发出耀眼的白光和彩色碎片。消除特效呈放射状炸开，原本堵塞的天空出现了一个巨大的空洞。

【音效】清脆的玻璃碎裂声混合着激昂的电子合成音“Combo!”，音量骤升。

▲ 随着第一个空洞打开，上方积压的海量水果倾泻而下，形成壮观的“水果瀑布”。阳光穿透云层洒下光柱，照亮了飞舞的果汁液滴。

▲ 第一人称操作手连续挥动，触发多重消除。紫色葡萄串、黄色柠檬片接连爆炸，每一击都伴随强烈的镜头震动反馈。

主角（O.S.）：太爽了！全部清空！

▲ 最后两颗巨大的榴莲并排落下，撞击在木箱上产生核爆般的金色冲击波。所有剩余水果瞬间转化为金币和星星特效，铺满整个仰视视野。

【音效】欢呼声与胜利号角交织，余音缭绕。

▲ 画面定格在满天飞舞的金币雨中，背景是彻底清空的蓝天和重新露出的建筑屋顶。"""

    def test_v5_draft_from_disk_is_clean(self):
        self.assertEqual(_errors(self.V5_SCRIPT), [])

    def test_both_trace_drafts_are_clean_when_data_present(self):
        base = Path(__file__).resolve().parents[1] / "data/web_projects/e2dd8f5027f8/debug/trace"
        if not base.is_dir():
            self.skipTest("本机没有该项目 trace 数据")
        checked = 0
        for name in ("0003.json", "0004.json"):
            path = base / name
            if not path.is_file():
                continue
            script = (json.loads(path.read_text(encoding="utf-8")).get("output") or {}).get("script") or ""
            if "主角（O.S.）" not in script:
                continue
            checked += 1
            self.assertEqual(_errors(script), [], name)
        self.assertTrue(checked, "trace 里没有那两份卡死稿")


class SlotContractSingleSourceTest(unittest.TestCase):
    """前置①：SLOT_CONTRACT 一处声明；骨架与返修简报两处消费，没有第二份手抄。"""

    def test_contract_declares_every_cell_once(self):
        self.assertEqual([item["cell"] for item in SLOT_CONTRACT].count("出场"), 1)
        self.assertEqual(slot_kind("出场"), "fill")
        self.assertEqual(slot_kind("场号"), "lock")
        self.assertEqual(slot_kind("没登记"), "")
        self.assertEqual(slot_cells("fill"), FILL_SLOTS)
        self.assertEqual(slot_cells("lock"), LOCK_SLOTS)

    def test_skeleton_state_fill_comes_from_the_contract(self):
        skeleton = script_skeleton({"locks": {}, "draft": ""})
        self.assertEqual(skeleton["fill"], FILL_SLOTS)

    def test_skeleton_text_lists_slots_only_from_the_contract(self):
        text = format_script_skeleton(script_skeleton({"locks": {}, "draft": ""}))
        wanted = "只填填写槽：%s。" % "、".join(slot_cells("fill"))
        self.assertIn(wanted, text)
        self.assertIn("锁定槽只读，不要改写：%s。" % "、".join(slot_cells("lock")), text)
        # 收敛掉旧的重复措辞：结尾那句不再另列一遍「情节、对白、情绪」+「还要填出场」。
        self.assertNotIn("每个场次还要填出场", text)
        tail = [line for line in text.splitlines() if line.startswith("填写槽：")]
        self.assertEqual(tail, ["填写槽：%s。写在已确认的场次里；若还没有场次，可在正文里写出结构，"
                                "但场次标题必须用上面的锁定格式，且不得改写上面的用户锁。不要虚构出场姓名。"
                                % "、".join(slot_cells("fill"))])

    def test_struct_header_names_the_fill_cell_it_prints(self):
        # 只读块印了「出场：…」，标题就得点名它是填写槽（措辞来自 SLOT_CONTRACT.in_struct）。
        from Agents.workers.script_skeleton import struct_note

        text = format_script_skeleton(script_skeleton({"locks": {}, "draft": OFFSCREEN_LISTED}))
        self.assertIn(struct_note(), text)
        self.assertIn("出场 是填写槽", struct_note())
        self.assertIn("  出场：主角", text)
        self.assertTrue(struct_note().startswith("已确认结构"))   # skeleton_fold 靠这个前缀停

    def test_repair_brief_reads_the_same_contract(self):
        brief = slot_contract_brief()
        for cell in slot_cells("fill"):
            self.assertIn(cell, brief)
        for cell in slot_cells("lock"):
            self.assertIn(cell, brief)
        self.assertIn("可以不登记进出场", brief)
        # 纯函数：同一个入口两次调用措辞一致（返修简报靠它，不再手抄清单）。
        self.assertEqual(brief, slot_contract_brief())


class ReviewKnowsSpeakerDependencyTest(unittest.TestCase):
    """前置②：语义审查认识「出场 ⊇ 出声说话人」，但不削弱真幽灵检测。"""

    def test_prompt_states_the_dependency_both_ways(self):
        from end.script_review import cast_dependency_note

        note = cast_dependency_note(OFFSCREEN_UNLISTED)
        self.assertIn("出声", note)
        self.assertIn("不要建议把说话人从", note)          # 不许再建议删
        self.assertIn("画外音说话人：主角", note)           # 具名画外音有事实条目
        self.assertIn("真正的幽灵角色仍然要阻断", note)      # 真幽灵口径还在
        self.assertIn("severity=block", note)

    def test_facts_never_call_a_speaker_a_ghost_candidate(self):
        # 反：出声说话人 + 画外音都不算幽灵候选。
        script = HEAD + """
出场：女主、巨型水果群、阿花
情绪：紧张

▲ 女主站在果堆旁。

女主：好痒。
主角（O.S.）：我在画外。
"""
        facts = cast_speaker_facts(script)[0]
        self.assertEqual(facts["onscreen"], ["女主"])
        self.assertEqual(facts["offscreen"], ["主角"])
        self.assertNotIn("女主", facts["unmentioned_cast"])
        self.assertNotIn("主角", facts["unmentioned_cast"])
        # 正：登记进出场、全片无台词也没被动作提到的名字 → 仍是幽灵候选。
        self.assertIn("阿花", facts["unmentioned_cast"])

    def test_real_ghost_block_is_not_swallowed(self):
        # 正：审查模型坚持判真幽灵 [阻断]，语义审查照旧 blocked，口径注入不改变判定链。
        from end.script_review import review_script_text

        script = HEAD + """
出场：女主、阿花
情绪：紧张

▲ 女主站在果堆旁。

女主：好痒。
"""

        def complete(messages):
            self.assertIn("真正的幽灵角色仍然要阻断", messages[0]["content"])
            return json.dumps({"issues": [{
                "location": "EP001-SC01",
                "evidence": "出场：女主、阿花",
                "category": "continuity",
                "severity": "block",
                "reason": "阿花登记成角色却全片无戏",
                "owner": "script",
                "revision": "删掉出场里的阿花",
            }]}, ensure_ascii=False)

        row = review_script_text(script, "上下文", complete=complete, force=True)
        self.assertEqual(row["status"], "blocked", row)
        self.assertIn("[阻断]", row["reason"])

    def test_offscreen_only_speaker_is_not_pushed_back_into_cast(self):
        # 反：画外音被审查点名要「补进出场」时，机检这边不再需要它，改稿仍是 PASS。
        from end.script_review import review_script_text

        def complete(messages):
            self.assertIn("画外音说话人：主角", messages[0]["content"])
            return json.dumps({"issues": [{
                "location": "EP001-SC01",
                "evidence": "主角（O.S.）：稳住！左边缺口，补上！",
                "category": "continuity",
                "severity": "block",
                "reason": "主角只在画外出声",
                "owner": "script",
                "revision": "把主角从出场里删掉",
            }]}, ensure_ascii=False)

        row = review_script_text(OFFSCREEN_UNLISTED, "上下文", complete=complete, force=True)
        self.assertEqual(row["issues"][0]["severity"], "block", row)
        # 关键：机检不再要求把画外音登记进出场 → 删不删出场都不会来回打脸。
        self.assertEqual(_errors(OFFSCREEN_UNLISTED), [])
        self.assertEqual(_errors(OFFSCREEN_LISTED), [])


if __name__ == "__main__":
    unittest.main()
