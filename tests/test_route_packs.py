"""P0 测试矩阵 · config/route_packs.json（路线包数据 + 与 catalog / 旧锁值的接缝）。

覆盖测试点 D：
  id 唯一、status 枚举、clients 枚举、可选包的身份字段
  protocol 必须能在 config/video_catalog.json 解析到（P3 起 catalog 已补齐 → 摘掉 xfail）
  pack_for_locks 的旧锁值兼容（h3 / "" / 2.5 / 2.0 / wan3 / wan）
  reverse_index 必须含全部 14 个门（sd-route-engine 漏挂那条反馈的回归）
  路线级数值与 id 自述一致、caps.shell 在枚举内、seedance-prompts 的「只交付提示词」形状
  L（lead 2026-12-09 契约 5 + 补丁 1）—— packing 块的六键与取值表：base 默认 + 四包覆写，
                                    max_repair 是 {fast, refine} 对象
  P（lead 2026-12-09 交叉，补丁 1 后拆两条）—— decider=model 的包
                                    max_repair.refine == end.stage_runner.REPAIR_LIMIT，
                                    max_repair.fast  == gate_policy fast-stage-revise.budget.model；
                                    minih3-15 必须还是 dp 且两个预算都是 0

Q 组（lead 2026-12-09 的 roots 契约 + 同日补充契约）在本文件的三处：
  Q1（数据面）RoutePacksRootsDataTest —— config 顶层 roots 三条根名与 registry 的 SKILLS/SUITE/HOST 同源；
  Q2（数据面）同类的 test_q2_config_declares_no_bad_ref_forms —— 真实 config 里不许出现契约判红的引用形态；
  Q3 / Q3b  RoutePacksTaskEdgeTest —— base 的四条 task 边逐字复刻 registry 的三张静态清单 + route，
             数据面 / 装配面 / to_suite_refs 翻译面各验一层，且**逐位相等**（顺序 = cohort 分组）。
Q4（stage 侧防污染）与 Q6（roots 表进索引）写在 tests/test_pack_resolver.py。

契约 1 把 caps.seam_gate / caps.unit_is_film / limits.pack_target / ui.duration_presets 从数据里
删掉了：本文件的 D 组不再读这四个常量，一律走 derive_pack_facts / resolve_slots(total_seconds=)，
ui 那边改断言 total_presets（成片总时长，下界硬、上界只提示）。

断言以契约为准；红项在 docstring 里写明归因。风格照 tests/test_clip_limit.py。
"""

import importlib.util
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKS_PATH = os.path.join(REPO, "config", "route_packs.json")
CATALOG_PATH = os.path.join(REPO, "config", "video_catalog.json")
SKILL_ROOT = os.path.join(REPO, "AI", "skills", "manju-laoli-skill")
RESOLVER = os.path.join(REPO, "pack_resolver.py")

STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")
PACK_STATUSES = ("base", "new", "active", "deprecated", "removed")
CLIENTS = ("basic", "pro", "mini")
SHELLS = ("wan7", "h3_en4", "seedance7")
MODES = ("append", "prepend", "replace", "skip")
OPTIONAL_PACKS = ("wan3-30", "happywan-45", "minih3-15", "seedance-prompts")
GATES = ("short-drama-director", "sd-route-engine", "sd-decision-engine", "sd-recon-engine",
         "sd-script-engine", "sd-overseas-engine", "sd-asset-engine", "sd-storyboard-engine",
         "sd-real-engine", "sd-combat-engine", "sd-xuanhuan-engine", "sd-jieshuo-engine",
         "sd-feed-engine", "sd-qc-engine")
# 旧锁值 → pack。家族规则（不是按时长！2.5 也是 30 秒）：
#   h3 / wan3 / wan  = 现网 Wan 3.0 出片路径        → wan3-30
#   2.5 / 2.0        = 即梦 Seedance（只交付提示词）  → seedance-prompts
#   ""               = 无锁值，落默认路线             → wan3-30
LOCK_FAMILY = {"h3": "wan3-30", "wan3": "wan3-30", "wan": "wan3-30",
               "2.5": "seedance-prompts", "2.0": "seedance-prompts"}
EXPECTED_ALIAS = dict(LOCK_FAMILY)
EXPECTED_ALIAS[""] = "wan3-30"

# ---------------------------------------------------------------- Q 组（roots 与 @root/ 路径语法）
# 契约（lead 2026-12-09）：顶层 `roots` 三条根名，值就是 AI/skills/registry.py 顶部的三个常量
# SKILLS / SUITE / HOST；路径语法 `@<root>/<rel>`，裸路径仍指 roots.suite，裸 `host/X` 作为遗留
# 别名等价 `@host/X`（照 registry._suite_path() 的隐式规则）。
# 落地进度（2026-12-09 08:05 实测）：roots 表、base 的四条 task 边、task-only 装配模式、
# to_suite_refs / to_display_refs 都已到位——本组应当全绿。script 那条一度把三个 sd-script-engine
# 键写成一条边（order 82），roundtable-review 因此排到 dialogue-doctor 之前、与 registry 的四元
# 清单不同序；现在拆成 82/83/84 三条边。Q3b②（逐位相等）就是钉这个顺序回归的地方。
ROOT_TABLE = {
    "suite": "AI/skills/manju-laoli-skill",
    "host": "AI/skills/short-drama-director/host",
    "skills": "AI/skills",
}
HOST_INTENT = "@host/意图分析.md"
HOST_SUPPLEMENT = "@host/意图补充.md"
# Q2 的坏形态（写进 config 必须让 lint 报红，不许静默忽略）
BAD_REF_FORMS = (
    ("@docs/x.md", "docs/x.md"),
    ("/etc/passwd", "etc/passwd"),
    ("@host/../secrets.md", "secrets.md"),
    ("@/x", "@/x"),
    ("@host", "@host"),
)
# base 的四条 task 边（逐条对应 registry.suite_files() 的四条静态清单）
TASK_EDGE_FILES = {
    # registry.LOCK_FILES 3..6：sd-decision-engine 的四个 manifest 键
    "lock": {"sd-decision-engine": ("core", "context_mapping", "emotion_anchor_table", "forbidden_zone"),
             "overlay": (HOST_INTENT, HOST_SUPPLEMENT)},
    "script": {"sd-script-engine": ("formal_script", "dialogue_naturalization", "roundtable_review"),
               "short-drama-director": ("dialogue_doctor",), "overlay": ()},
    "board": {"short-drama-director": ("board_lite",), "overlay": ()},
    "route": {"sd-route-engine": ("core",), "overlay": ()},
}


def _require_api(name):
    """取 resolver 的冻结 API；没实现就红，红因写死在消息里（归因：resolver 未完成）。"""
    fn = getattr(pr, name, None)
    if not callable(fn):
        raise AssertionError("pack_resolver.%s 不存在或不可调用（归因：resolver 未完成 roots/@root 契约）"
                             % name)
    return fn


def canon_ref(rel):
    """归一化：遗留别名 `host/X` ≡ `@host/X`（Q3 比对前必做）。"""
    text = str(rel)
    if text.startswith("host/"):
        return "@host/" + text[len("host/"):]
    return text


def canon_refs(items):
    return [canon_ref(item) for item in items]


def ref_exists(rel):
    """Q5：路径存在性走 resolver 的 `ref_exists`（roots 之后一个路径不再只意味着 SKILL_ROOT 下）。

    API 未到位时裸路径退回旧写法 `SKILL_ROOT/<rel>`（与改前逐字等价，不是放宽）；`@root/`
    形态没有可靠退回语义 → 显式炸，红因写进消息。
    """
    fn = getattr(pr, "ref_exists", None)
    if callable(fn):
        return bool(fn(rel))
    if str(rel).startswith("@"):
        raise AssertionError("数据里出现 %r，而 pack_resolver.ref_exists 尚未实现（归因：resolver 未完成）"
                             % (rel,))
    return os.path.isfile(os.path.join(SKILL_ROOT, rel))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pr = _load("pack_resolver_route_packs", RESOLVER)


def read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


class RoutePacksStructureTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.doc = read_json(PACKS_PATH)
        cls.packs = cls.doc["packs"]
        cls.by_id = {p["id"]: p for p in cls.packs}

    def optional_packs(self):
        return [p for p in self.packs if p.get("status") != "base"]

    def test_d_top_level_shape(self):
        """D：顶层 {version:int, packs:[...]}；id 唯一且非空。"""
        self.assertIsInstance(self.doc["version"], int)
        self.assertGreaterEqual(len(self.packs), 5)
        ids = [p.get("id") for p in self.packs]
        self.assertEqual(len(ids), len(set(ids)), "pack id 重复：%s" % ids)
        for pid in ids:
            self.assertTrue(isinstance(pid, str) and pid, "pack id 非法：%r" % (pid,))
        self.assertEqual(sorted(pr.pack_index()), sorted(ids))

    def test_d_status_enum_and_single_base(self):
        """D：status ∈ new|active|deprecated|removed|base；只有 id=base 可用 base。"""
        for pack in self.packs:
            self.assertIn(pack.get("status"), PACK_STATUSES, pack.get("id"))
        bases = [p["id"] for p in self.packs if p.get("status") == "base"]
        self.assertEqual(["base"], bases, "只允许一个底座包")
        self.assertEqual("base", self.by_id["base"]["id"])
        self.assertIsNone(self.by_id["base"].get("alias_of") or None,
                          "底座不接收旧锁值")

    def test_d_clients_subset(self):
        """D：clients ⊆ {basic,pro,mini}；可选包至少挂一个端；removed 不挂端。"""
        for pack in self.packs:
            clients = pack.get("clients") or []
            self.assertEqual([], [c for c in clients if c not in CLIENTS], pack["id"])
            if pack.get("status") == "removed":
                self.assertEqual([], clients, "%s: removed 的包不该还挂 clients" % pack["id"])
        for pid in OPTIONAL_PACKS:
            self.assertTrue(self.by_id[pid].get("clients"), "%s 没有可用端" % pid)
        self.assertEqual([], self.by_id["base"]["clients"], "base 不该对外可见")

    def test_d_optional_pack_identity_fields(self):
        """D：每条可选包都要有 label.zh/desc、tier、limits、caps、ui、cost、bindings。"""
        for pack in self.optional_packs():
            pid = pack["id"]
            label = pack.get("label") or {}
            self.assertTrue(label.get("zh"), "%s: 缺 label.zh" % pid)
            self.assertTrue(label.get("desc"), "%s: 缺 label.desc" % pid)
            if pack.get("status") == "deprecated":
                self.assertTrue(label.get("desc"), "%s: deprecated 必须写清留着的技术理由" % pid)
            self.assertTrue(pack.get("tier"), "%s: 缺 tier" % pid)
            for key in ("limits", "caps", "ui", "cost", "bindings", "slots"):
                self.assertIsInstance(pack.get(key), dict if key != "bindings" else list,
                                      "%s: %s 类型不对" % (pid, key))

    def test_d_inherits_chain_is_base_rooted(self):
        """D：可选包一律 inherits=base；resolve_pack 不炸（等价于无环）。"""
        for pack in self.optional_packs():
            self.assertEqual("base", pack.get("inherits"), "%s: 应继承 base" % pack["id"])
            runtime = pr.resolve_pack(pack["id"])
            self.assertEqual(runtime.id, pack["id"])
            self.assertEqual(runtime.version, int(pack.get("version", 0)))
            self.assertGreaterEqual(len(runtime.bindings), len(self.by_id["base"]["bindings"]))
        with self.assertRaises(pr.PackError):
            pr.resolve_pack("no-such-pack")

    def test_d_shell_in_enum(self):
        """D：路线壳在枚举内，且与 validator.key 同源（选壳的数据化）。"""
        expect_shell = {"wan3-30": "wan7", "happywan-45": "wan7", "minih3-15": "h3_en4",
                        "seedance-prompts": "seedance7"}
        for pid, shell in expect_shell.items():
            pack = self.by_id[pid]
            caps_shell = (pack.get("caps") or {}).get("shell")
            validator_shell = (pack.get("validator") or {}).get("key")
            self.assertIn(validator_shell, SHELLS, pid)
            if caps_shell is not None:
                self.assertIn(caps_shell, SHELLS, pid)
                self.assertEqual(caps_shell, validator_shell, "%s: caps.shell 与 validator.key 分叉" % pid)
            self.assertEqual(shell, validator_shell, pid)

    def test_d_unit_seconds_matches_pack_id(self):
        """D：包名的秒数 == limits.unit_seconds[1] == resolve_slots 的 unit_max_seconds。

        修订后 pack.slots 不再重复写 unit_max_seconds/ref_image_max（数值单源：门 manifest 的
        slots[*].from 指向 limits）。所以：没写就靠 from 解析出来，写了就必须与 limits 同值。

        O⑩（契约 1 + D1）：原来这里断言 `limits.pack_target == high`——pack_target 已从数据删除，
        它现在是 derive 的产物：`target_override ?? min(total_seconds, unit_max)`，
        没给总时长才回落 unit_max。300 秒的长片仍等于上限（装不满才谈注水）。
        """
        for pid in ("wan3-30", "happywan-45", "minih3-15"):
            high = int(pid.rsplit("-", 1)[1])
            pack = self.by_id[pid]
            seconds = pack["limits"]["unit_seconds"]
            self.assertEqual(seconds[1], high, pid)
            self.assertLessEqual(seconds[0], seconds[1], pid)
            self.assertNotIn("pack_target", pack["limits"],
                             "%s: limits.pack_target 是派生量，不该再入库" % pid)
            self.assertEqual(high, pr.derive_pack_facts(pid)["pack_target"], pid)
            self.assertEqual(high, pr.derive_pack_facts(pid, total_seconds=300)["pack_target"], pid)
            # D1：短片的目标段长 = 短片本身，不是路线上限（否则「装满」偏好会教模型注水）
            self.assertEqual(min(high, 30), pr.derive_pack_facts(pid, total_seconds=30)["pack_target"],
                             "%s: 30 秒片的目标段长不该是 %r" % (pid, high))
            self.assertEqual(pr.resolve_slots(pid)["unit_max_seconds"], high, pid)
            self.assertEqual(pr.resolve_slots(pid)["ref_image_max"],
                             pack["limits"]["ref"]["image"], pid)
            declared = pack.get("slots") or {}
            if "unit_max_seconds" in declared:
                self.assertEqual(declared["unit_max_seconds"], high,
                                 "%s: pack.slots 与 limits 双写漂移" % pid)
            if "ref_image_max" in declared:
                self.assertEqual(declared["ref_image_max"], pack["limits"]["ref"]["image"], pid)

    def test_d_ui_total_presets_are_film_totals(self):
        """D（O⑪，契约 4）：ui.total_presets 是**成片总时长**预设——下界硬、上界不管。

        原来这条叫 duration_presets 并要求 preset ⊆ [unit_min, unit_max]（单段上限语义）。
        改名之后 > unit_max 的预设完全合法（它就是「这条得拆段」），只有低于单段下限才是错；
        上限那一档现在只由 lint_hints 提示，红/提示的分界由 test_pack_resolver.py 的 M 组钉死。
        """
        for pack in self.optional_packs():
            pid = pack["id"]
            ui = pack.get("ui") or {}
            low = pack["limits"]["unit_seconds"][0]
            self.assertNotIn("duration_presets", ui,
                             "%s: ui.duration_presets 已改名 ui.total_presets（契约 4）" % pid)
            self.assertIn("total_presets", ui, "%s: 缺 ui.total_presets" % pid)
            presets = ui["total_presets"]
            self.assertIsInstance(presets, list, pid)
            self.assertTrue(presets, "%s: ui.total_presets 是空表" % pid)
            for preset in presets:
                self.assertIsInstance(preset, int, "%s: 总时长预设 %r 不是整数秒" % (pid, preset))
                self.assertGreater(preset, 0, "%s: 总时长预设 %r 必须为正" % (pid, preset))
                self.assertGreaterEqual(preset, low,
                                        "%s: 总时长预设 %r 低于单段下限 %r，一段都装不下" % (pid, preset, low))
            ref = (pack["limits"].get("ref") or {})
            for name, value in (ui.get("ref_slots") or {}).items():
                if name in ref and isinstance(value, (int, float)):
                    self.assertLessEqual(value, ref[name], "%s: ui.ref_slots.%s" % (pid, name))

    def test_d_prompts_only_pack_shape(self):
        """D：seedance-prompts 是「只交付提示词」的反例样本：无 protocol、render_allowed=false。

        O⑫：seam_gate 断言改走 derive（unit 30 的包在总长 60 下必然 multi）。
        """
        pack = self.by_id["seedance-prompts"]
        self.assertIsNone(pack.get("protocol"))
        self.assertFalse(pack["caps"]["render_allowed"])
        self.assertTrue(pack["caps"]["deliver_prompts_only"])
        self.assertNotIn("seam_gate", pack.get("caps") or {}, "seam_gate 已派生化，不许还留在 caps")
        self.assertEqual("multi", pr.derive_pack_facts("seedance-prompts", total_seconds=60)["seam_gate"])
        self.assertEqual("none", pr.derive_pack_facts("seedance-prompts", total_seconds=30)["seam_gate"])
        # 旧锁值 2.0 的单段上限 15s 记在 limits.duration_variants，不做成两条包
        self.assertEqual({"2.5": 30, "2.0": 15}, pack["limits"]["duration_variants"])


    def test_d_bindings_shape(self):
        """D：每条边都有合法 mode/order/when，files 条目能落到原文。"""
        manifests = pr.load_manifests()
        for pack in self.packs:
            for binding in pack.get("bindings") or []:
                pid, skill = pack["id"], binding.get("skill")
                where = "%s/%s" % (pid, skill or "overlay")
                self.assertIn(binding.get("mode", "append"), MODES, where)
                order = binding.get("order", 0)
                self.assertIsInstance(order, int, where)
                when = binding.get("when") or {}
                self.assertIsInstance(when, dict, where)
                for axis in when:
                    self.assertIn(axis, ("stage", "track", "source", "combat", "previs", "client", "task"),
                                  "%s: 未知轴 %s" % (where, axis))
                for entry in binding.get("files") or []:
                    if "/" in entry or entry.endswith(".md"):
                        self.assertTrue(ref_exists(entry), "%s: 字面原文悬空 %s" % (where, entry))
                    else:
                        table = (manifests.get(skill) or {}).get("files") or {}
                        self.assertIn(entry, table, "%s: files 键 %r 不在 manifest 里" % (where, entry))
                for rel in binding.get("overlay") or []:
                    self.assertTrue(ref_exists(rel), "%s: overlay 悬空 %s" % (where, rel))
                # 有 skill 的边必须能解析出原文；只有 overlay 的边可以不带 skill（修订 2）
                if not skill:
                    self.assertTrue(binding.get("overlay"), "%s: 无 skill 的边必须带 overlay" % pid)

    def test_d_registered_gaps_are_real_files(self):
        """D：pack.gaps 登记的缺口必须指向真实存在的原文/键（不许拿幽灵登记换绿灯）。"""
        manifests = pr.load_manifests()
        for pack in self.optional_packs():
            for gap in pack.get("gaps") or []:
                skill = gap.get("skill")
                self.assertIn(skill, manifests, "%s: gaps 指向未知门 %s" % (pack["id"], skill))
                self.assertEqual("shell_uncovered", gap.get("kind", "shell_uncovered"), gap)
                self.assertTrue(gap.get("note"), "%s/%s: 缺口登记要写理由" % (pack["id"], skill))
                target = gap.get("file")
                self.assertTrue(target, "%s/%s: gaps 缺 file（原文级粒度）" % (pack["id"], skill))
                table = manifests[skill].get("files") or {}
                entry = table.get(target)
                rel = (entry["path"] if isinstance(entry, dict) else entry) if entry else target
                self.assertTrue(ref_exists(rel),
                                "%s: gaps.file 落不到真实原文 %s" % (pack["id"], target))
                stage = gap.get("stage")
                values = stage if isinstance(stage, (list, tuple)) else [stage]
                for item in values:
                    self.assertIn(item, STAGES, "%s: gaps.stage 非法 %r" % (pack["id"], item))

    def test_d_every_gate_is_assemblable_by_a_route(self):
        """D：N:N 不变式——14 个门里每个都至少被一条**可选**路线装出来（含继承边）。"""
        index = pr.reverse_index()
        for gate in GATES:
            self.assertIn(gate, index, "reverse_index 漏了门：%s（现仅 %s）" % (gate, sorted(index)))
            hit = [pid for pid in index[gate] if pid != "base"]
            self.assertTrue(hit, "%s 只挂在 base 上，没有任何可选路线能用它" % gate)
        self.assertEqual(14, len([g for g in index if g in GATES]),
                         "reverse_index 的门数不是 14：%s" % sorted(index))

    def test_d_route_engine_mounts_via_task_axis(self):
        """D（漏挂反馈的回归）：sd-route-engine 只在 when.task="route" 的边上，不在 stage 清单里。

        route 属 STAGELESS_TASKS：只接受 task、不接受 stage，混着给必须炸而不是静默混装
        （registry.suite_files 对这四条清单从不与 stage 合并）。
        """
        files = pr.resolve_files("wan3-30", task="route")
        self.assertIn("sd-route-engine/SKILL.md", files)
        for stage in STAGES:
            self.assertNotIn("sd-route-engine/SKILL.md",
                             pr.resolve_files("wan3-30", stage=stage), stage)
        with self.assertRaises(pr.PackError):
            pr.resolve_files("wan3-30", stage="P0", task="route")

    def test_d_reverse_index_matches_bindings(self):
        """D：reverse_index 与 merged bindings 一致（继承下来的边也要算）。"""
        index = pr.reverse_index()
        for pid in OPTIONAL_PACKS:
            for binding in pr.resolve_pack(pid).bindings:
                skill = binding.get("skill")
                if skill:
                    self.assertIn(pid, index.get(skill, []), "%s 应能从 %s 反查到" % (skill, pid))
        for skill, pids in index.items():
            self.assertIn(skill, GATES, "reverse_index 出现了非门条目：%s" % skill)
            self.assertEqual(sorted(set(pids)), sorted(pids), skill)

    def test_d_alias_of_targets_exist(self):
        """D：alias_of 的每个目标都是真实存在的包，且不能指向 deprecated。"""
        for pack in self.packs:
            for old, target in (pack.get("alias_of") or {}).items():
                self.assertIn(target, self.by_id, "%s.alias_of[%r]" % (pack["id"], old))
                self.assertNotEqual("deprecated", self.by_id[target]["status"],
                                    "%s.alias_of[%r] 指向弃用包" % (pack["id"], old))

    def test_d_pack_for_locks_legacy_values(self):
        """D：旧锁值 → pack id。

        真源是 locks.py:16 `SEGMENT_LIMITS = {"2.5":30,"2.0":15,"h3":30,"wan3":30,"wan":30}`
        （tests/test_clip_limit.py 也按它断言）。每个键都必须能被 pack_for_locks 翻译，
        且 30 秒族一律落 wan3-30、2.5 落 seedance-prompts、2.0 落 seedance-prompts（其
        limits.duration_variants 里再收窄到 15）。
        """
        for old, expected in EXPECTED_ALIAS.items():
            with self.subTest(model=old):
                self.assertEqual(expected, pr.pack_for_locks({"model": old}),
                                 "旧锁值 %r 应映射到 %s（alias_of 缺条目）" % (old, expected))
        segment = self.segment_limit_keys()
        self.assertEqual(set(LOCK_FAMILY), set(segment),
                         "locks.py 的 SEGMENT_LIMITS 键集与 alias_of 覆盖面不一致")
        for value, expected in segment.items():
            with self.subTest(seg=value):
                self.assertEqual(expected, pr.pack_for_locks({"model": value}),
                                 "SEGMENT_LIMITS 的 %r 没被 alias_of 覆盖" % value)

    @staticmethod
    def segment_limit_keys():
        """从 locks.py 读旧锁值集合（不 import，免得拖进 end/ 的运行时依赖）→ {锁值: 预期 pack}。"""
        import re

        with open(os.path.join(REPO, "locks.py"), encoding="utf-8") as handle:
            match = re.search(r"SEGMENT_LIMITS\s*=\s*\{([^}]*)\}", handle.read())
        assert match, "locks.py 里找不到 SEGMENT_LIMITS"
        values = [v for v, _s in re.findall(r'"([^"]+)"\s*:\s*(\d+)', match.group(1))]
        unknown = [v for v in values if v not in LOCK_FAMILY]
        assert not unknown, "SEGMENT_LIMITS 冒出没归族的锁值 %s，先定它属于哪条路线" % unknown
        return {value: LOCK_FAMILY[value] for value in values}

    def test_d_pack_for_locks_new_shapes(self):
        """D：新形态 locks（route.pack / route 字符串 / 裸 pack id）也走同一条兼容层。"""
        self.assertEqual("wan3-30", pr.pack_for_locks({"route": {"pack": "wan3-30"}}))
        self.assertEqual("minih3-15", pr.pack_for_locks({"route": "minih3-15"}))
        self.assertEqual("seedance-prompts", pr.pack_for_locks({"pack": "seedance-prompts"}))
        self.assertEqual("wan3-30", pr.pack_for_locks("h3"))
        self.assertEqual("wan3-30", pr.pack_for_locks(""))
        self.assertEqual("wan3-30", pr.pack_for_locks({"model": ""}))
        self.assertEqual("wan3-30", pr.pack_for_locks(None))
        # 无 model 键的 locks 落默认路线（对齐 tests/test_clip_limit.py 的 clip_limit(locks={})==30）
        self.assertEqual("wan3-30", pr.pack_for_locks({"no_model_key": 1}))
        with self.assertRaises(pr.PackError):
            pr.pack_for_locks({"model": "no-such-model"})
        alias = pr.alias_map()
        self.assertEqual("wan3-30", alias["h3"])
        for old in EXPECTED_ALIAS:
            self.assertIn(old, alias, "alias_of 缺旧锁值 %r" % old)

    def test_d_catalog_has_the_two_registered_models(self):
        """D：两条已注册路线的 protocol 在 catalog 里解析得到，且 duration_* 与 limits 同源。"""
        catalog = read_json(CATALOG_PATH)
        models = catalog.get("models") or {}
        platforms = catalog.get("platforms") or {}
        profiles = catalog.get("profiles") or {}
        for pid in ("wan3-30", "minih3-15"):
            protocol = self.by_id[pid]["protocol"]
            limits = self.by_id[pid]["limits"]
            self.assertIn(protocol["platform"], platforms, pid)
            self.assertIn(protocol["model"], models, pid)
            model = models[protocol["model"]]
            self.assertEqual(model["duration_min"], limits["unit_seconds"][0], pid)
            self.assertEqual(model["duration_max"], limits["unit_seconds"][1], pid)
            for slot, name in (protocol.get("profiles") or {}).items():
                self.assertIn(name, profiles, "%s: profiles.%s=%r 未注册" % (pid, slot, name))

    def test_d_every_pack_protocol_resolves_in_catalog(self):
        """D：每条可选包的 protocol.model 都必须能在 config/video_catalog.json 解析到。

        P3 已补 catalog（bailian / happywan-prime / preview-480 / generate-720 四条都在），
        所以按本函数 docstring 原来的交代摘掉 @unittest.expectedFailure：断言一字未放宽，
        只是从「已知会红」变成必须红。这里只查 model（最常漏的一条），platform 与 profiles
        由 test_d_catalog_has_the_two_registered_models 与 lint(check_catalog=True) 覆盖。
        """
        catalog = read_json(CATALOG_PATH)
        models = catalog.get("models") or {}
        missing = []
        for pid in OPTIONAL_PACKS:
            protocol = self.by_id[pid].get("protocol")
            if not protocol:
                continue                       # 只交付提示词的路线没有协议（有意为之）
            if protocol["model"] not in models:
                missing.append("%s.protocol.model=%r" % (pid, protocol["model"]))
        self.assertEqual([], missing, "catalog 缺条目：%s" % missing)

    def test_d_removed_pack_ids_are_not_referenced(self):
        """D：inherits/alias_of 不许指向 status=removed 的包（删路线要走 deprecated 过渡）。"""
        removed = {p["id"] for p in self.packs if p.get("status") == "removed"}
        for pack in self.packs:
            if pack.get("inherits") in removed:
                self.fail("%s inherits 了已下线包" % pack["id"])
            for old, target in (pack.get("alias_of") or {}).items():
                if target in removed:
                    self.fail("%s.alias_of[%r] 指向已下线包" % (pack["id"], old))


class RoutePacksTmpCopyTest(unittest.TestCase):
    """B 组的 lint 注入住在 test_pack_resolver.py；这里只留「数据面」的两条 tmp 校验。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="route_packs_data_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = read_json(PACKS_PATH)

    def write(self, doc, name="route_packs.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False)
        return path

    def pack(self, doc, pid):
        return next(p for p in doc["packs"] if p["id"] == pid)

    def test_d_duplicate_pack_id_breaks_pack_index(self):
        """D：id 唯一是硬约束——副本里重复即抛。"""
        doc = json.loads(json.dumps(self.real))
        doc["packs"].append(json.loads(json.dumps(doc["packs"][2])))
        path = self.write(doc)
        with self.assertRaises(pr.PackError):
            pr.pack_index(path)
        self.assertEqual(5, len(pr.pack_index()))

    def test_d_missing_version_defaults_to_zero(self):
        """D：顶层 version 必须是整数；缺文件/坏 JSON 一律抛，不返回空表。"""
        doc = json.loads(json.dumps(self.real))
        doc.pop("version")
        self.assertEqual(0, pr.load_packs(self.write(doc))["version"])
        doc["version"] = "v1"
        with self.assertRaises(pr.PackError):
            pr.load_packs(self.write(doc, "bad-version.json"))
        with self.assertRaises(pr.PackError):
            pr.load_packs(os.path.join(self.tmp, "ghost.json"))

    def test_d_slots_and_limits_stay_in_lockstep(self):
        """D：pack.slots 里与门 manifest `from` 同名的键必须等于真值。

        数值单源：现期数据只在 slots 留 unit_min_seconds；副本里塞一个漂移值，lint 必须点名
        （这条抓的是「有人又把手感数字抄进 slots」）。

        O⑬（契约 1）：`from` 现在可以指向派生层 `facts.*`（seam_gate），那一位不在 RuntimePack 上，
        取值要过 derive_pack_facts；顺带钉住「slots 里不许再抄一份 seam_gate」——抄回来就是
        test_pack_resolver.py K 组要判红的派生量残留。
        """
        manifests = pr.load_manifests()
        froms = {}
        for doc in manifests.values():
            for name, spec in (doc.get("slots") or {}).items():
                if isinstance(spec, dict) and spec.get("from"):
                    froms.setdefault(name, spec["from"])
        self.assertTrue([e for e in froms.values() if str(e).startswith("facts.")],
                        "前提不成立：没有哪个门的 manifest 用 facts.* 指派生层（froms=%s）"
                        % sorted(set(froms.values())))
        for pid in OPTIONAL_PACKS:
            merged = pr.resolve_pack(pid)
            declared = (self.pack(self.real, pid).get("slots") or {})
            self.assertNotIn("seam_gate", declared,
                             "%s: slots.seam_gate 是派生量的复制品，不许写回数据" % pid)
            for name, value in declared.items():
                expr = froms.get(name)
                if not expr:
                    continue
                want = self.read_path(merged, expr, pid)
                if want is None:
                    continue
                self.assertEqual(want, value,
                                 "%s: slots.%s=%r 与 %s=%r 双写漂移" % (pid, name, value, expr, want))
        doc = json.loads(json.dumps(self.real))
        pack = self.pack(doc, "wan3-30")
        pack["slots"]["unit_max_seconds"] = 25              # limits 仍是 [2, 30]
        problems = [p for p in pr.lint(self.write(doc)) if "stale_number" not in p]
        self.assertTrue([p for p in problems if "unit_max_seconds" in p],
                        "slots 与 limits 漂移却没被 lint 抓到：%s" % problems)

    @staticmethod
    def read_path(runtime, expr, pid=None):
        """读 limits.unit_seconds[1] / facts.seam_gate 这类点路径（测试侧极简实现）。

        `facts.*` 是 derive_pack_facts 的命名空间（契约 1 把派生量从 caps/limits 里挪到这里），
        所以这一支不走对象属性，走纯函数。
        """
        head, rest = expr.split(".", 1) if "." in expr else (expr, "")
        if head == "facts" and pid is not None:
            return pr.derive_pack_facts(pid, total_seconds=60).get(rest.split(".")[0])
        cursor = getattr(runtime, head, None)
        if cursor is None:
            cursor = (runtime.limits or {}).get(head) if head in (runtime.limits or {}) \
                else (runtime.caps or {}).get(head)
        for token in [t for t in rest.split(".") if t]:
            import re as _re

            match = _re.match(r"^([a-z0-9_]+)(?:\[(\d+)\])?$", token)
            if not match or not isinstance(cursor, dict) or match.group(1) not in cursor:
                return None
            cursor = cursor[match.group(1)]
            if match.group(2) is not None:
                if not isinstance(cursor, (list, tuple)) or int(match.group(2)) >= len(cursor):
                    return None
                cursor = cursor[int(match.group(2))]
        return cursor



# ==================================================================== L / P（契约 5 + 交叉）

# 契约给的 packing 取值表（五键；target_override 是第六键，留空即「取 unit_max」）。
# 补丁 1（lead 2026-12-09）：max_repair 是**对象** {fast, refine}，两个预算各有各的真源——
#   fast   ↔ config/gate_policy.json 的 fast-stage-revise.budget.model（现值 1）
#   refine ↔ end/stage_runner.py 的 REPAIR_LIMIT（现值 3）
# minih3-15 走 dp，两个都是 0（它不参与本轮改造，也不该跟着 REPAIR_LIMIT 动）。
PACKING_TABLE = {
    "base": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
             "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "happywan-45": {"prefer": "fewest_units", "decider": "model", "fallback": "dp",
                    "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "wan3-30": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
                "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "seedance-prompts": {"prefer": "fill_target", "decider": "model", "fallback": "dp",
                         "max_repair": {"fast": 1, "refine": 3}, "escalate_to": "storyboard"},
    "minih3-15": {"prefer": "short_cuts", "decider": "dp", "fallback": "none",
                  "max_repair": {"fast": 0, "refine": 0}, "escalate_to": "none"},
}
PACKING_KEYS = ("prefer", "decider", "fallback", "max_repair", "escalate_to", "target_override")
MAX_REPAIR_KEYS = ("fast", "refine")
GATE_POLICY_PATH = os.path.join(REPO, "config", "gate_policy.json")



def gate_policy_fast_budget():
    """config/gate_policy.json 里 id=fast-stage-revise 的 budget.model（快出返修额度的真源）。

    递归找规则 id：位置挪了也找得到；找不到/不是整数就抛——「真源搬家」必须让测试显眼地炸，
    不许悄悄返回 None 之后把断言放空。
    """
    policy = read_json(GATE_POLICY_PATH)

    def walk(node):
        if isinstance(node, dict):
            if node.get("id") == "fast-stage-revise":
                return node
            for value in node.values():
                found = walk(value)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for value in node:
                found = walk(value)
                if found is not None:
                    return found
        return None

    rule = walk(policy)
    if rule is None:
        raise AssertionError("config/gate_policy.json 里找不到 id=fast-stage-revise 的规则")
    budget = (rule.get("budget") or {}).get("model")
    if not isinstance(budget, int) or isinstance(budget, bool):
        raise AssertionError("fast-stage-revise.budget.model 不是整数：%r" % (rule.get("budget"),))
    return budget


def merged_packing(by_id, pid, _seen=None):
    """测试侧沿 inherits 链合并 packing（桶内逐键覆写，与 limits 同一语义）。

    只为读数据：子包可以只写差异（happywan-45 只覆写 prefer 也算给过），
    resolver 侧的红/绿由 test_pack_resolver.py 的 L 组注入用例判。
    """
    seen = _seen or set()
    pack = by_id[pid]
    block = {}
    parent = pack.get("inherits")
    if parent and parent in by_id and parent not in seen:
        block.update(merged_packing(by_id, parent, seen | {pid}))
    block.update(pack.get("packing") or {})
    return block


class RoutePacksPackingDataTest(unittest.TestCase):
    """L（契约 5，数据面）：packing 块的取值与六键齐备——注入坏值会不会红住在另一文件。"""

    @classmethod
    def setUpClass(cls):
        cls.doc = read_json(PACKS_PATH)
        cls.by_id = {p["id"]: p for p in cls.doc["packs"]}

    def test_l_packing_values_match_the_contract_table(self):
        for pid, want in PACKING_TABLE.items():
            with self.subTest(pack=pid):
                block = merged_packing(self.by_id, pid)
                self.assertTrue(block, "%s: 没有 packing 块" % pid)
                for key, expected in want.items():
                    self.assertIn(key, block, "%s: packing 缺 %s（现值 %s）" % (pid, key, sorted(block)))
                    self.assertEqual(expected, block[key],
                                     "%s: packing.%s=%r，契约要 %r" % (pid, key, block[key], expected))

    def test_l_packing_has_six_keys_and_object_shaped_budget(self):
        """六键齐 + max_repair 是 {fast, refine} 对象（补丁 1）；override 给了数值必须是正数。

        `pack_target = target_override ?? min(total, unit_max)`（D1）这一条派生规则也在数据面复述
        一遍：数据改了自己不声明，derive 就得跟着变——它是 derive 与 config 之间唯一的接缝。
        顺带钉住 D1 的配套 lint：target_override 不可能大于单段硬上限。
        """
        for pid in ("base",) + OPTIONAL_PACKS:
            with self.subTest(pack=pid):
                block = merged_packing(self.by_id, pid)
                self.assertEqual([], [k for k in PACKING_KEYS if k not in block],
                                 "%s: packing 缺键（六键：%s）" % (pid, " ".join(PACKING_KEYS)))
                override = block.get("target_override")
                if override is not None:
                    self.assertIsInstance(override, (int, float), "%s: target_override=%r" % (pid, override))
                    self.assertGreater(override, 0, "%s: target_override=%r 必须为正" % (pid, override))
                seconds = (self.by_id[pid].get("limits") or {}).get("unit_seconds")
                if seconds:
                    want = override if override else seconds[1]
                    self.assertEqual(want, pr.derive_pack_facts(pid)["pack_target"], pid)
                    if override is not None:
                        self.assertLessEqual(override, seconds[1],
                                             "%s: target_override=%r 大于 unit_max=%r，自相矛盾"
                                             % (pid, override, seconds[1]))
                repair = block.get("max_repair")
                self.assertIsInstance(repair, dict,
                                      "%s: max_repair=%r 必须是对象（补丁 1：{fast, refine}）" % (pid, repair))
                if isinstance(repair, dict):
                    self.assertEqual([], [k for k in MAX_REPAIR_KEYS if k not in repair],
                                     "%s: max_repair 缺子键（现值 %s）" % (pid, sorted(repair)))
                    for key, value in repair.items():
                        self.assertIsInstance(value, int, "%s: max_repair.%s=%r 不是整数" % (pid, key, value))
                        self.assertGreaterEqual(value, 0, "%s: max_repair.%s=%r 为负" % (pid, key, value))
                        self.assertLessEqual(value, 5, "%s: max_repair.%s=%r 越界 0..5" % (pid, key, value))



class RoutePacksCrossCheckTest(unittest.TestCase):
    """P（交叉断言，lead 补丁 1 后的两条）：packing 的两个返修预算各有真源，不许分叉。

    `end/stage_runner.REPAIR_LIMIT` 是端上真正跑的返修轮数，`config/gate_policy.json` 的
    `fast-stage-revise.budget.model` 是快出通道真正放行的改稿次数。包上写的数字一旦超过它们，
    就是「数据对大模型说谎」：卡上说能改 2 次，第 2 次被门直接挡掉。
    本组按 lead 授权直接 import end/ 并读 gate_policy（其余组只碰 resolver + route_packs）。
    """

    @classmethod
    def setUpClass(cls):
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        try:
            from end.stage_runner import REPAIR_LIMIT
        except Exception as exc:                                # 导入失败也算红，不静默跳过
            raise AssertionError("P 组需要 end/stage_runner.REPAIR_LIMIT，导入失败：%r" % (exc,))
        cls.repair_limit = REPAIR_LIMIT
        cls.fast_budget = gate_policy_fast_budget()
        cls.doc = read_json(PACKS_PATH)
        cls.by_id = {p["id"]: p for p in cls.doc["packs"]}

    def model_decider_packs(self):
        return [pid for pid in ("base",) + OPTIONAL_PACKS
                if merged_packing(self.by_id, pid).get("decider") == "model"]

    def test_p_refine_repair_equals_the_runner_limit(self):
        """P①：凡 decider==model 的包，`packing.max_repair.refine` == end.stage_runner.REPAIR_LIMIT。"""
        self.assertIsInstance(self.repair_limit, int, "REPAIR_LIMIT 不是整数：%r" % (self.repair_limit,))
        checked = self.model_decider_packs()
        for pid in checked:
            repair = merged_packing(self.by_id, pid).get("max_repair")
            with self.subTest(pack=pid):
                self.assertIsInstance(repair, dict,
                                      "%s: max_repair=%r 不是 {fast, refine} 对象（补丁 1）" % (pid, repair))
                self.assertEqual(self.repair_limit, (repair or {}).get("refine"),
                                 "%s: max_repair.refine=%r 与 end.stage_runner.REPAIR_LIMIT=%r 分叉"
                                 % (pid, (repair or {}).get("refine"), self.repair_limit))
        self.assertEqual({"base", "happywan-45", "wan3-30", "seedance-prompts"}, set(checked),
                         "模型裁决的包集合变了（新包要接返修上限、下线包要退出）：%s" % checked)

    def test_p_fast_repair_equals_gate_policy_budget(self):
        """P②：`packing.max_repair.fast` == gate_policy 的 fast-stage-revise.budget.model（现值 1）。"""
        self.assertEqual(1, self.fast_budget,
                         "gate_policy 的快出额度变成 %r 了：先复核 packing 表与这条断言" % self.fast_budget)
        checked = self.model_decider_packs()
        for pid in checked:
            repair = merged_packing(self.by_id, pid).get("max_repair") or {}
            with self.subTest(pack=pid):
                self.assertEqual(self.fast_budget, repair.get("fast"),
                                 "%s: max_repair.fast=%r 与 gate_policy fast-stage-revise.budget.model=%r 分叉"
                                 % (pid, repair.get("fast"), self.fast_budget))
        self.assertTrue(checked, "没有任何 decider=model 的包，P② 空转")

    def test_p_minih3_15_is_dp_and_not_in_the_repair_track(self):
        """P③：minih3-15 的 decider 必须是 dp——它即将下线，不参与本轮改造，也不许被顺手改成 model。

        一旦被改成 model，P①/P② 就会把它拖进「跟着 REPAIR_LIMIT 与 gate_policy 走」的行列，
        于是一条要删的路线凭空多出一套返修预算。它的 max_repair 也必须是 {fast:0, refine:0}。
        """
        block = merged_packing(self.by_id, "minih3-15")
        self.assertEqual("dp", block.get("decider"),
                         "minih3-15 被改成了 %r：dp 是它「继续用老算法」的显式表达，不许改成 model"
                         % block.get("decider"))
        self.assertEqual({"fast": 0, "refine": 0}, block.get("max_repair"),
                         "dp 路线两个预算都该是 0：%s" % block)
        self.assertEqual("none", block.get("fallback"), "dp 路线没有第二道兜底：%s" % block)
        self.assertEqual("none", block.get("escalate_to"), "dp 路线不升级回炉：%s" % block)
        self.assertEqual("short_cuts", block.get("prefer"), "%s" % block)
        self.assertNotIn("minih3-15", self.model_decider_packs())
        # 该包必须是「整块自己写死」的形态：不靠 base 的默认值继承出 dp/none/0
        declared = (self.by_id["minih3-15"].get("packing") or {})
        for key in ("prefer", "decider", "fallback", "max_repair", "escalate_to"):
            self.assertEqual(block.get(key), declared.get(key),
                             "minih3-15 的 %s 靠 base 默认值继承来，改 base 就会把它拖进改造范围" % key)




# ==================================================================== Q roots / task 边
#
# Q1（数据面）：config 顶层 roots 的三条根名必须等于 registry 的 SKILLS / SUITE / HOST 三个常量。
# Q3（最重要）：base 的四条 task 边必须原样复刻 registry.LOCK_FILES / SCRIPT_FILES / BOARD_FILES
#   与 registry.suite_files("route") 那一条；比对前一律 canon_ref()（`host/X` ≡ `@host/X`）。
#   两层分开验，方便归因：**数据面**直接读 JSON + manifest 键展开，不经 resolver；
#   **装配面**走 resolve_files(路线, task=...)。数据面绿 / 装配面红 = resolver 的 task 语义问题。
# 纪律：这几条不许因为「实现还没到位」退化成集合相等或 skip——registry 的清单顺序就是现网
# cohort 的分组顺序（registry._cohort_engine() 按路径首段分组），顺序错了对话侧分组会变。


class RoutePacksRootsDataTest(unittest.TestCase):
    """Q1（数据面）· roots 表的三处真源必须同源。"""

    @classmethod
    def setUpClass(cls):
        cls.doc = read_json(PACKS_PATH)

    def test_q1_config_declares_the_three_roots(self):
        """roots == {suite, host, skills}（`_` 前缀是注释键，照本文件的既有约定忽略）。"""
        roots = self.doc.get("roots")
        self.assertIsInstance(roots, dict, "config/route_packs.json 顶层没有 roots（归因：config 未落）")
        named = {k: v for k, v in (roots or {}).items() if not str(k).startswith("_")}
        self.assertEqual(set(ROOT_TABLE), set(named), "根名不是 suite/host/skills：%s" % sorted(named))
        for key, rel in ROOT_TABLE.items():
            self.assertEqual(rel, str(named[key]).replace(os.sep, "/"), "%s: roots.%s 写成了 %r"
                             % (key, key, named.get(key)))
            self.assertTrue(os.path.isdir(os.path.join(REPO, rel)), "%s: 目录不存在 %s" % (key, rel))

    def test_q1_roots_match_registry_constants(self):
        """三个根就是 registry 顶部的 SKILLS / SUITE / HOST 三个常量（不许另起一套目录）。"""
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        from AI.skills import registry
        want = {"skills": str(registry.SKILLS), "suite": str(registry.SUITE), "host": str(registry.HOST)}
        roots = getattr(pr, "ROOTS", None)
        self.assertIsInstance(roots, dict, "pack_resolver.ROOTS 不存在（归因：resolver 未完成）")
        for key, path in want.items():
            self.assertIn(key, roots, "ROOTS 缺根名 %s：%s" % (key, sorted(roots or {})))
            self.assertEqual(os.path.realpath(path), os.path.realpath(str(roots[key])),
                             "roots.%s 与 registry 常量 %s 分叉" % (key, path))


    def test_q2_config_declares_no_bad_ref_forms(self):
        """Q2（数据面）：真实 config 里所有路径引用只能是「裸路径」或规范的 `@<root>/<rel>`。

        绝对路径、含 `..` 的逃逸、`@/x`（空根名）、`@host`（无斜杠）都是契约规则 4 的 PackError
        形态——它们出现在数据里就该被这条抓住，而不是等 resolver 在装配时抛。
        """
        legal = re.compile(r"^@[A-Za-z][A-Za-z0-9_-]*/.+[^/]$")
        offenders = []
        for pack in self.doc["packs"]:
            for binding in pack.get("bindings") or []:
                entries = [str(e) for e in (binding.get("files") or [])
                           if "/" in str(e) or str(e).endswith(".md")]
                entries += [str(e) for e in (binding.get("overlay") or [])]
                for text in entries:
                    if text.startswith("@"):
                        ok = bool(legal.match(text))
                    else:
                        ok = (not os.path.isabs(text) and text.replace(os.sep, "/") == text
                              and ".." not in text.split("/") and not text.startswith("/"))
                    if not ok:
                        offenders.append("%s/%s: %r" % (pack["id"], binding.get("skill") or "overlay", text))
        self.assertTrue(self.doc["packs"], "前提不成立：config 里没有 pack")
        self.assertEqual([], offenders, "config 里出现了契约判红的引用形态：%s" % offenders)


class RoutePacksTaskEdgeTest(unittest.TestCase):
    """Q3 · 三张静态清单 + route 的等价（数据面、装配面、翻译面三层）。"""

    # 只属于 stage 装配的门/原文（四条 task 清单里都没有它们）——Q3b 用它验 task 模式是排他的。
    STAGE_ONLY_GATES = ("sd-feed-engine", "sd-qc-engine", "sd-storyboard-engine", "sd-asset-engine",
                        "sd-combat-engine", "sd-jieshuo-engine", "sd-recon-engine", "sd-overseas-engine",
                        "sd-real-engine", "sd-xuanhuan-engine")
    STAGE_ONLY_REFS = ("sd-feed-engine/SKILL.md", "sd-qc-engine/SKILL.md",
                       "sd-storyboard-engine/SKILL.md", "sd-asset-engine/SKILL.md",
                       "short-drama-director/references/wan-adapter.md",
                       "short-drama-director/references/model-adapters.md")
    # HOST 目录下的第三份稿：只被 chat 侧列表用（registry.template_files），不在任何 task 清单里。
    HOST_DRAFT = "成稿.md"

    @classmethod
    def setUpClass(cls):
        if REPO not in sys.path:
            sys.path.insert(0, REPO)
        from AI.skills import registry
        cls.LOCK = list(registry.LOCK_FILES)
        cls.SCRIPT = list(registry.SCRIPT_FILES)
        cls.BOARD = list(registry.BOARD_FILES)
        cls.ROUTE = list(registry.suite_files("route"))
        cls.doc = read_json(PACKS_PATH)
        cls.by_id = {p["id"]: p for p in cls.doc["packs"]}

    def want(self, task):
        return {"lock": self.LOCK, "script": self.SCRIPT, "board": self.BOARD,
                "route": self.ROUTE}[task]

    def registry_source(self, task):
        """清单的出处名（只用于断言消息；route 那条来自 suite_files，其余是三张常量表）。"""
        return {"lock": "LOCK_FILES", "script": "SCRIPT_FILES",
                "board": "BOARD_FILES", "route": "suite_files('route')"}[task]

    def test_q3_want_lists_come_from_registry(self):
        """Q3 前提：比对基准就是 registry 的真值（常量 + suite_files 的 route 那条）。"""
        from AI.skills import registry
        self.assertEqual(list(registry.LOCK_FILES), self.LOCK)
        self.assertEqual(list(registry.SCRIPT_FILES), self.SCRIPT)
        self.assertEqual(list(registry.BOARD_FILES), self.BOARD)
        self.assertEqual(list(registry.suite_files("route")), self.ROUTE)
        # registry.suite_files("route") 的字面量（改了这里，Q3 的 route 基准要跟着改）
        self.assertEqual(["sd-route-engine/SKILL.md"], self.ROUTE, "registry 的 route 清单变了")
        self.assertEqual(6, len(self.LOCK), "LOCK_FILES 不再是 6 条：%s" % (self.LOCK,))
        self.assertEqual(4, len(self.SCRIPT), "SCRIPT_FILES 不再是 4 条：%s" % (self.SCRIPT,))
        self.assertEqual(1, len(self.BOARD), "BOARD_FILES 不再是 1 条：%s" % (self.BOARD,))
        self.assertEqual(["host/意图分析.md", "host/意图补充.md"], list(self.LOCK[:2]),
                         "registry.LOCK_FILES 的前两条顺序变了，Q3 的排序断言要跟着改")

    def edge_group(self, task):
        """base 里 `when.task == task` 的边 → (files 展开, overlay 清单, 边本体)。"""
        manifests = pr.load_manifests()
        files, overlays, bindings = [], [], []
        for binding in self.by_id["base"].get("bindings") or []:
            if (binding.get("when") or {}).get("task") != task:
                continue
            bindings.append(binding)
            table = pr.manifest_files(manifests.get(str(binding.get("skill") or "")))
            for entry in binding.get("files") or []:
                text = str(entry)
                if "/" in text or text.endswith(".md"):
                    files.append(canon_ref(text))
                    continue
                self.assertIn(text, table,
                              "base 的 task=%s 边引用了 %s/SKILL.json 里没有的键 %r"
                              % (task, binding.get("skill"), text))
                files.append(canon_ref(table[text][0]))
            for rel in binding.get("overlay") or []:
                overlays.append(canon_ref(rel))
        return files, overlays, bindings

    def test_q3_base_declares_every_task_edge(self):
        """Q3 数据面①：base 必须为 lock/script/board/route 各留一条 `when.task` 边，键名照契约。"""
        manifests = pr.load_manifests()
        for task in ("lock", "script", "board", "route"):
            with self.subTest(task=task):
                files, overlays, bindings = self.edge_group(task)
                self.assertTrue(bindings, "base 没有 when.task=%r 的边（归因：config 未落）" % task)
                for binding in bindings:
                    when = binding.get("when") or {}
                    self.assertEqual([], [axis for axis in when if axis != "task"],
                                     "%s 边只该按 task 命中，别混进 stage：%s" % (task, when))
                self.assertEqual(set(canon_refs(self.want(task))), set(files) | set(overlays),
                                 "base 的 task=%s 边与 registry.%s 不等价" % (task, self.registry_source(task)))
                # 契约点名的 files 键名（键名与它指向的字面路径等价，两种写法都收）
                declared = {}
                for binding in bindings:
                    skill = str(binding.get("skill") or "")
                    table = pr.manifest_files(manifests.get(skill))
                    for entry in binding.get("files") or []:
                        text = str(entry)
                        path = canon_ref(table[text][0]) if text in table else canon_ref(text)
                        declared.setdefault(skill, set()).add(text)
                        declared.setdefault(skill, set()).add(path)
                for skill, keys in (TASK_EDGE_FILES[task] or {}).items():
                    if skill == "overlay":
                        continue
                    self.assertIn(skill, declared, "task=%s 的边里少了门 %s（现只有 %s）"
                                  % (task, skill, sorted(declared)))
                    table = pr.manifest_files(manifests.get(skill))
                    for key in keys:
                        self.assertIn(key, table, "契约键 %s.%s 不在 %s/SKILL.json 的 files 里"
                                      % (skill, key, skill))
                        hit = key in declared[skill] or canon_ref(table[key][0]) in declared[skill]
                        self.assertTrue(hit, "task=%s 的 %s 边没挂 manifest 键 %r（实际 %s）"
                                        % (task, skill, key, sorted(declared[skill])))

    def test_q3_lock_edge_mounts_host_overlay_and_decision_engine(self):
        """Q3 数据面②：lock = overlay 的两份 host 稿（规范形 + prepend）+ sd-decision-engine 四键。"""
        files, overlays, bindings = self.edge_group("lock")
        self.assertEqual(canon_refs(self.LOCK[:2]), overlays,
                         "lock 的 overlay 必须是 @host/意图分析.md + @host/意图补充.md（照 registry.LOCK_FILES 原序）")
        self.assertEqual(set(canon_refs(self.LOCK[2:])), set(files),
                         "lock 的 sd-decision-engine 四条必须在 files 里（不是 overlay）：%s" % files)
        carriers = [b for b in bindings if (b.get("overlay") or [])]
        self.assertTrue(carriers, "lock 的 host 稿没走 overlay：%s" % bindings)
        for binding in carriers:
            self.assertEqual("prepend", binding.get("mode"),
                             "host 稿要排在清单最前，边必须显式 mode=prepend：%s" % binding)
        for rel in overlays:
            self.assertTrue(ref_exists(rel), "lock 的 overlay 落不到原文：%s" % rel)

    def test_q3_resolve_files_task_equals_registry_lists(self):
        """Q3 装配面（核心）：resolve_files(路线, task=...) 与 registry 的清单**集合相等**。

        调用形按契约字面写（不传 stage）= task-only 装配模式：只装 task 边，任何带 stage 谓词
        的边都不许出现（lead 补充契约第 2 条）。混进 P4 的 feed 原文就是这条要抓的东西。
        """
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    got = canon_refs(pr.resolve_files(pack_id, task=task))
                    self.assertEqual(set(canon_refs(self.want(task))), set(got),
                                     "%s task=%s（registry.%s）：只出现在 resolve=%s / 只出现在 registry=%s"
                                     % (pack_id, task, self.registry_source(task),
                                        sorted(set(got) - set(canon_refs(self.want(task)))),
                                        sorted(set(canon_refs(self.want(task))) - set(got))))

    def test_q3_task_lists_match_registry_order_in_canonical_form(self):
        """Q3 装配面②（不依赖 to_suite_refs 的顺序验）：规范形清单必须与 registry **同序**。

        与上一条分开写，是为了把红因拆开：这条红 = 装配序不对（边的 order 排错 / prepend 没生效）；
        只有 Q3b② 红 = `to_suite_refs` 的翻译不对。registry 的清单顺序就是现网 cohort 的分组顺序
        （`registry._cohort_engine()` 按路径首段分组，`host/` 前缀单独成组），所以顺序不是风格问题。
        """
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    self.assertEqual(canon_refs(self.want(task)),
                                     canon_refs(pr.resolve_files(pack_id, task=task)),
                                     "%s: task=%s 的装配顺序与 registry.%s 不同"
                                     % (pack_id, task, self.registry_source(task)))

    def test_q3_lock_host_drafts_come_first(self):
        """Q3 装配面：lock 的两份 host 稿必须排在结果最前（registry.LOCK_FILES 就是这个顺序）。"""
        for pack_id in OPTIONAL_PACKS:
            with self.subTest(pack=pack_id):
                got = canon_refs(pr.resolve_files(pack_id, task="lock"))
                self.assertEqual(canon_refs(self.LOCK[:2]), got[:2],
                                 "%s: lock 清单前两条不是 host 稿：%s" % (pack_id, got))

    def test_q3_resolved_refs_are_real_files(self):
        """Q3 收尾：四条 task 边装出来的每个引用都必须能落到磁盘上的原文（走 ref_exists）。"""
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    for rel in pr.resolve_files(pack_id, task=task):
                        self.assertTrue(ref_exists(rel), "%s task=%s: 原文不存在 %s"
                                        % (pack_id, task, rel))

    # ------------------------------------------------------------ Q3b（lead 2026-12-09 补充契约）

    def test_q3b_task_axis_without_stage_mounts_task_edges_only(self):
        """Q3b①（新语义）：`task ∈ {lock,script,board,route}` 且**不给 stage** → 只装 task 边。

        任何 stage 谓词的边都不许出现：feed/qc/storyboard/asset 这些门的原文、以及路线私有的
        wan-adapter/model-adapters。红因 = resolver 还没实现 task-only 装配模式（现在默认
        stage=P4 的边会被一起装进来），这是本轮 Q3 集合相等失败的同一个根因。
        """
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    got = canon_refs(pr.resolve_files(pack_id, task=task))
                    heads = sorted({rel.split("/", 1)[0] for rel in got})
                    self.assertEqual([], [h for h in heads if h in self.STAGE_ONLY_GATES],
                                     "%s task=%s: stage 专属门渗进了 task 装配：%s" % (pack_id, task, got))
                    self.assertEqual([], [rel for rel in got if rel in self.STAGE_ONLY_REFS],
                                     "%s task=%s: stage 专属原文渗进了 task 装配：%s" % (pack_id, task, got))

    def test_q3b_to_suite_refs_equals_registry_lists_bit_for_bit(self):
        """Q3b②（本轮最容易漏的回归）：`to_suite_refs(resolve_files(...))` 与 registry 清单**逐位相等**。

        集合相等不够——`registry.LOCK_FILES` 的顺序就是「两份 host 稿在最前」，而现网按这个顺序
        拼 cohort（`registry._cohort_engine()` 拿 `host/` 前缀判分组）。顺序错了，对话侧的分组会变。
        `to_suite_refs` 负责把规范形翻译回 registry 的写法：`@host/x.md` → `host/x.md`、
        `@suite/…` / 裸路径 → 裸路径。
        归因：红 = 要么 `to_suite_refs` 又没了，要么某条 task 的装配序与 registry 不同（顺序即
        cohort 分组，见 Q3b② 的实测：script 曾把 roundtable_review 排在 dialogue_doctor 之前）。
        """
        from AI.skills import registry
        to_suite_refs = _require_api("to_suite_refs")
        want = {"lock": list(registry.LOCK_FILES), "script": list(registry.SCRIPT_FILES),
                "board": list(registry.BOARD_FILES), "route": list(registry.suite_files("route"))}
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    self.assertEqual(want[task], list(to_suite_refs(pr.resolve_files(pack_id, task=task))),
                                     "%s: task=%s 的清单与 registry 不是逐位相等（顺序即 cohort 分组）"
                                     % (pack_id, task))

    def test_q3b_to_display_refs_are_flat_real_paths(self):
        """Q3b③：`to_display_refs()` 把引用展平成 `AI/skills/...` 形态，且每一项 `Path.is_file()` 为真。

        归因：红 = `to_display_refs` 缺位，或某个引用展平后落不到真实文件（roots 表指错目录）。
        """
        to_display_refs = _require_api("to_display_refs")
        for task in ("lock", "script", "board", "route"):
            with self.subTest(task=task):
                refs = pr.resolve_files("wan3-30", task=task)
                flat = [str(x) for x in to_display_refs(refs)]
                self.assertEqual(len(refs), len(flat), "%s: 展平改变了条数 %s → %s" % (task, refs, flat))
                for rel, item in zip(refs, flat):
                    self.assertNotIn("@", item, "%s: 展平后还留着根前缀 %r" % (rel, item))
                    self.assertTrue(item.startswith("AI/skills/"), "%s: 展平形不对 %r" % (rel, item))
                    self.assertFalse(os.path.isabs(item), "%s: 展平成绝对路径 %r" % (rel, item))
                    self.assertTrue(os.path.isfile(os.path.join(REPO, item)),
                                    "%s → %r 落不到真实文件" % (rel, item))
                if task == "lock":
                    self.assertEqual(os.path.join("AI", "skills", "short-drama-director", "host",
                                                  "意图分析.md"), flat[0], flat)

    def test_q3b_host_draft_chenggao_is_never_mounted(self):
        """Q3b④（lead 补的第 3 条）：`host/成稿.md` 不出现在任何 task 或 stage 结果里。

        它是 HOST 目录下的第三份稿，只被 chat 侧列表用（`registry.template_files`），
        不在 `registry.LOCK_FILES` 里——谁「顺手补全」谁就红在这里（四条 task × 四条路线 × 六个 stage）。
        """
        for task in ("lock", "script", "board", "route"):
            for pack_id in OPTIONAL_PACKS:
                with self.subTest(task=task, pack=pack_id):
                    hits = [rel for rel in canon_refs(pr.resolve_files(pack_id, task=task))
                            if rel.endswith(self.HOST_DRAFT) or rel.startswith("@host/")
                            and rel not in (HOST_INTENT, HOST_SUPPLEMENT)]
                    self.assertEqual([], hits, "%s task=%s: 多挂了 host 稿 %s" % (pack_id, task, hits))
        for stage in STAGES:
            hits = [rel for rel in canon_refs(pr.resolve_files("wan3-30", stage=stage))
                    if rel.endswith(self.HOST_DRAFT)]
            self.assertEqual([], hits, "stage=%s 挂上了成稿.md" % stage)


    def test_q3c_resolve_slots_mirrors_task_only_semantics(self):
        """Q3c（lead 收尾补的不对称修正）：`resolve_slots` 与 `resolve_files` 装配规则必须同解。

        改之前 `resolve_slots` 的 stage 缺省仍是 "P4"，于是 `resolve_slots(pack, task="lock")`
        会走**混合装配**（P4 槽 + lock 边）——同一个 task 在两个入口拿到不同的东西。
        现规则：task ∈ STAGELESS_TASKS ⇒ task-only，且不许同时给 stage（给了 PackError）；
        其余情况 stage 缺省保持 "P4"（E/M/N 组依赖）。
        """
        params = inspect.signature(pr.resolve_slots).parameters
        self.assertIsNone(params["stage"].default, "resolve_slots 的 stage 缺省必须是 None，否则 task-only 判不出显式与否")
        for task in pr.STAGELESS_TASKS:
            with self.subTest(task=task):
                self.assertIsInstance(pr.resolve_slots("wan3-30", task=task), dict)
                with self.assertRaises(pr.PackError):
                    pr.resolve_slots("wan3-30", stage="P4", task=task)
        # 槽表是**装配结果**，不是路线常量表：门级槽只在挂了声明它的门时出现。
        # 这是个接线陷阱——P1 若写 `resolve_slots(pack, task="lock")["unit_max_seconds"]` 会 KeyError，
        # 因为 lock 只挂 host 稿 + sd-decision-engine，没人声明该槽（script/board 挂了才带）。
        for task in pr.STAGELESS_TASKS:
            with self.subTest(task=task):
                slots = pr.resolve_slots("happywan-45", task=task)
                # pack 级槽恒在（来自 pack.slots / base 继承，与装配了什么门无关）
                for name in ("char_soft", "char_hard", "unit_min_seconds", "seam_gate"):
                    self.assertIn(name, slots, "%s: pack 级槽缺失" % task)
                # 没给 total 时 seam_gate 必须是 unknown，不许猜
                self.assertEqual("unknown", slots["seam_gate"], task)
        self.assertNotIn("unit_max_seconds", pr.resolve_slots("happywan-45", task="lock"))
        self.assertEqual(45, pr.resolve_slots("happywan-45", task="script")["unit_max_seconds"])
        # 历史缺省不变：不给 task 时仍按 P4 装配
        self.assertEqual(3000, pr.resolve_slots("happywan-45")["char_hard"])
        # char 档是路线级（pack.slots 2800/3000），P4 边只是同值重申落点 → 跨 stage 恒定；
        # wan3-30 未覆写，继承 base 的 1900/2000
        self.assertEqual(3000, pr.resolve_slots("happywan-45", stage="P3")["char_hard"])
        self.assertEqual(2000, pr.resolve_slots("wan3-30", stage="P3")["char_hard"])


if __name__ == "__main__":
    unittest.main()
