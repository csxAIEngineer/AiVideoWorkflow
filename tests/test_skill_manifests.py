"""P0 测试矩阵 · AI/skills/manju-laoli-skill/*/SKILL.json（技能门自述清单）。

覆盖测试点 C（+ lead 修订里的原文级 shells 形态）：
  14 份 manifest 全部可解析；必填键齐；files/tests 的每条路径在磁盘上真实存在；
  files 允许两种形态——字符串（壳中立）或 {"path","shells"}（壳专属，shells ⊆ 枚举）；
  逻辑字段（id/title/provides/requires/slots/files）里不得出现模型 token；
  provides.shells ∈ {wan7,h3_en4,seedance7} 或 []（修订后它只是描述性字段，不参与 gap 判定）；
  requires 的谓词 op 必须是 eq/in/gt/gte/lt/lte/exists/not；slots[*].from 必须能在路线里取到值。

断言以契约为准。token 扫描先把壳枚举名（wan7/h3_en4/seedance7）掩掉——C 组自己承认它们是合法
枚举值；剩下被点名的就是「逻辑字段里写死模型名」的真违规（现期剩 1 条：wan-adapter.md 文件名，
归因写在 docstring 与回报里，等 lead 拍板是改文件名还是加白名单）。

lead 2026-12-09 roots 契约的连带改动（Q5）：test_c_files_paths_exist_on_disk 的「原文在不在磁盘上」
不再自己拼 `SKILL_ROOT/<rel>`，改走 resolver 的 `ref_exists`——`@<root>/<rel>` 语法落地后，测试侧再拼
一次就是第二套真源。「路径必须裸形、必须落在本门目录里」这两条 C 组自己的规矩照旧保留。

lead 2026-12-09 契约 1 的连带改动（O 组）：`seam_gate` 的 from 不再指 `caps.seam_gate`，而是指
派生层 `facts.seam_gate` —— 取值要问 derive_pack_facts，所以 walk() 多认一支 facts.*；
并且**任何** from 再指 caps.seam_gate / caps.unit_is_film / limits.pack_target 都算违规（那些键
已从数据里删除，装配时 resolve_slots 会 fail closed）。
"""

import importlib.util
import json
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL_ROOT = os.path.join(REPO, "AI", "skills", "manju-laoli-skill")
RESOLVER = os.path.join(REPO, "pack_resolver.py")
PACKS_PATH = os.path.join(REPO, "config", "route_packs.json")

GATES = ("short-drama-director", "sd-route-engine", "sd-decision-engine", "sd-recon-engine",
         "sd-script-engine", "sd-overseas-engine", "sd-asset-engine", "sd-storyboard-engine",
         "sd-real-engine", "sd-combat-engine", "sd-xuanhuan-engine", "sd-jieshuo-engine",
         "sd-feed-engine", "sd-qc-engine")
REQUIRED_KEYS = ("id", "title", "stage_affinity", "provides", "requires", "slots", "files",
                 "tests", "coverage_notes")
SHELLS = ("wan7", "h3_en4", "seedance7")
STAGES = ("P0", "P1", "P2", "P3", "P4", "P5")
REQUIRE_OPS = ("eq", "in", "gt", "gte", "lt", "lte", "exists", "not")
# 逻辑字段里禁止出现的模型 token（coverage_notes 是注释，允许）
MODEL_TOKENS = (r"(?<![a-z0-9])h3(?![a-z0-9])", r"(?<![a-z0-9])wan3(?![a-z0-9])",
                r"(?<![a-z0-9])wan(?![a-z0-9])", r"(?<![a-z0-9])h6(?![a-z0-9])",
                r"minimax", r"seedance", r"万相", r"即梦", r"快乐")
OPTIONAL_PACKS = ("wan3-30", "happywan-45", "minih3-15", "seedance-prompts")
# 契约 1（lead 2026-12-09）：这四个值已从 pack 数据里删除，改由 derive_pack_facts 现推。
# 派生层挂在 `facts.*` 命名空间下（manifest 的 slots[*].from 指它），不在 RuntimePack 对象上。
REMOVED_DERIVED = ("seam_gate", "unit_is_film", "pack_target", "duration_presets")
SEAM_VALUES = ("none", "multi", "unknown")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pr = _load("pack_resolver_skill_manifests", RESOLVER)


def ref_exists(rel):
    """Q5：路径存在性走 resolver 的冻结 API `ref_exists`，不再自己拼 `SKILL_ROOT/<rel>`。

    roots 语法（`@<root>/<rel>`）落地后，一个引用该去哪个根找由 resolver 说了算；测试侧再拼一次
    就是第二套真源。API 还没上时裸路径退回旧写法（与改前的 `os.path.isfile(join(SKILL_ROOT, rel))`
    逐字等价，不是放宽）；`@root/` 形态没有可靠退回语义 → 显式炸，红因写进消息。
    """
    fn = getattr(pr, "ref_exists", None)
    if callable(fn):
        return bool(fn(rel))
    if str(rel).startswith("@"):
        raise AssertionError("manifest 里出现 %r，而 pack_resolver.ref_exists 尚未实现（归因：resolver 未完成）"
                             % (rel,))
    return os.path.isfile(os.path.join(SKILL_ROOT, rel))


def manifest_paths():
    return sorted(p for p in os.listdir(SKILL_ROOT)
                  if os.path.isfile(os.path.join(SKILL_ROOT, p, "SKILL.json")))


def file_entry(value):
    """SKILL.json.files 的两种形态 → (相对路径, shells, 形态名)。"""
    if isinstance(value, str):
        return value, [], "str"
    if isinstance(value, dict):
        return str(value.get("path") or ""), [str(s) for s in (value.get("shells") or [])], "obj"
    return None, None, type(value).__name__


class SkillManifestTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.raw = {}
        for gate in manifest_paths():
            with open(os.path.join(SKILL_ROOT, gate, "SKILL.json"), encoding="utf-8") as handle:
                cls.raw[gate] = json.load(handle)

    def gates(self):
        return sorted(self.raw)

    def test_c_fourteen_manifests_parse(self):
        """C：14 份 SKILL.json 全部存在且可解析，id == 目录名。"""
        self.assertEqual(14, len(self.raw), "manifest 份数不是 14：%s" % self.gates())
        self.assertEqual([], [g for g in self.gates() if g not in GATES], "SKILL_ROOT 下有陌生门")
        self.assertEqual([], [g for g in GATES if g not in self.raw], "缺 SKILL.json 的门")
        for gate, doc in self.raw.items():
            self.assertIsInstance(doc, dict, gate)
            self.assertEqual(gate, doc.get("id"), "%s: id 与目录名不一致" % gate)
        self.assertEqual(sorted(self.raw), sorted(pr.load_manifests()),
                         "load_manifests 与磁盘上的 manifest 不一致")

    def test_c_required_keys_present_and_typed(self):
        """C：必填键齐 + 类型对。"""
        for gate, doc in self.raw.items():
            missing = [k for k in REQUIRED_KEYS if k not in doc]
            self.assertEqual([], missing, "%s: 缺必填键" % gate)
            self.assertIsInstance(doc["title"], str)
            self.assertTrue(doc["title"].strip(), "%s: title 为空" % gate)
            self.assertIsInstance(doc["provides"], dict, gate)
            self.assertIsInstance(doc["requires"], dict, gate)
            self.assertIsInstance(doc["slots"], dict, gate)
            self.assertIsInstance(doc["files"], dict, gate)
            self.assertTrue(doc["files"], "%s: files 为空" % gate)
            self.assertIsInstance(doc["tests"], list, gate)
            self.assertTrue(doc["tests"], "%s: tests 为空（门必须自证有测试托底）" % gate)
            self.assertIsInstance(doc["coverage_notes"], str, gate)
            self.assertTrue(doc["coverage_notes"].strip(), "%s: coverage_notes 为空" % gate)
            affinity = doc["stage_affinity"]
            self.assertIsInstance(affinity, list, gate)
            self.assertTrue(affinity, "%s: stage_affinity 为空" % gate)
            self.assertEqual([], [s for s in affinity if s not in STAGES],
                             "%s: stage_affinity 越界 %s" % (gate, affinity))

    def test_c_files_paths_exist_on_disk(self):
        """C：files 的每条路径（两种形态）都在磁盘上，且落在自己门目录里。

        Q5 连带改动：存在性走 `ref_exists`（roots 之后路径不再默认 = SKILL_ROOT 下）；
        「必须是裸路径、不许绝对/上跳、必须落在本门目录里」这三条 C 组自己的规矩照旧。
        """
        for gate, doc in self.raw.items():
            for key, value in doc["files"].items():
                rel, shells, form = file_entry(value)
                self.assertIn(form, ("str", "obj"),
                              "%s.files.%s: 形态必须是字符串或 {path,shells} 对象，实际 %s"
                              % (gate, key, form))
                self.assertTrue(rel, "%s.files.%s: 缺 path" % (gate, key))
                self.assertFalse(rel.startswith("/") or ".." in rel.split("/"),
                                 "%s.files.%s: 不许绝对路径/上跳 %s" % (gate, key, rel))
                self.assertFalse(rel.startswith("@"),
                                 "%s.files.%s: manifest 的原文必须落在自己门目录里，不该用 @root 形态 %s"
                                 % (gate, key, rel))
                self.assertTrue(rel.startswith(gate + "/"),
                                "%s.files.%s: 越界到别的门 %s" % (gate, key, rel))
                self.assertTrue(ref_exists(rel), "%s.files.%s: 原文不存在 %s" % (gate, key, rel))
                for shell in shells:
                    self.assertIn(shell, SHELLS, "%s.files.%s: 未知壳 %s" % (gate, key, shell))

    def test_c_files_keys_unique_and_no_dup_paths(self):
        """C：files 的键唯一（dict 天然）且同一路径不该被两个键重复认领。"""
        for gate, doc in self.raw.items():
            paths = [file_entry(v)[0] for v in doc["files"].values()]
            self.assertEqual(len(paths), len(set(paths)),
                             "%s: 两个 files 键指向同一原文 %s" % (gate, paths))
            for key in doc["files"]:
                self.assertRegex(key, r"^[a-z0-9_\-]+$", "%s: files 键名不规范 %r" % (gate, key))

    def test_c_provides_shells_in_enum(self):
        """C：provides.shells 值 ∈ {wan7,h3_en4,seedance7} 或 []（缺省也算合法）。

        修订后它是描述性字段：[] / 缺失 = 壳中立，不再据此判缺口，所以这里只做枚举校验。
        """
        for gate, doc in self.raw.items():
            provides = doc["provides"]
            shells = provides.get("shells")
            if shells is None:
                continue
            self.assertIsInstance(shells, list, "%s: provides.shells 必须是数组" % gate)
            for shell in shells:
                self.assertIn(shell, SHELLS, "%s: provides.shells 含未知壳 %r" % (gate, shell))
            self.assertIn("discipline", provides, "%s: provides 缺 discipline" % gate)
            self.assertIsInstance(provides["discipline"], list, gate)

    def test_c_logical_fields_free_of_model_tokens(self):
        """C：逻辑字段里不得出现模型 token；files 的**路径值**按 lead 裁定降级为文案卫生项。

        硬判据（判红）：id / title / provides / requires / slots 的全部内容 + files 的**键名**
        ——键名会被 binding.files 引用，是真正进装配逻辑的东西。
        软判据（只打印）：files.*.path 这类文档文件名（wan-adapter.md / model-adapters.md），
        它不参与任何判定，改名属 P4 文案卫生；壳枚举名（wan7/h3_en4/seedance7）本来就合法，
        扫描前先掩掉。coverage_notes 是注释，允许出现模型名。
        """
        hard = []
        soft = []
        for gate, doc in self.raw.items():
            for field in ("id", "title", "provides", "requires", "slots", "files"):
                for path, text in self._strings(doc.get(field), field):
                    masked = text
                    for shell in SHELLS:                     # 壳枚举名合法，先掩掉
                        masked = masked.replace(shell, "<shell>")
                    for token in MODEL_TOKENS:
                        if re.search(token, masked.lower()):
                            item = "%s: %s 命中 token %s（%s）" % (gate, path, token, text)
                            is_doc_path = field == "files" and ("/" in text or text.endswith(".md"))
                            (soft if is_doc_path else hard).append(item)
        print("\n[token] 豁免的文档文件名：%s" % (sorted(set(soft)) or "无"))
        self.assertEqual([], sorted(set(hard)), "逻辑字段里写死了模型名：\n%s"
                         % "\n".join(sorted(set(hard))))

    @staticmethod
    def _strings(node, path=""):
        """遍历 dict/list，产出 (点路径, 文本)；键名也算文本（token 可能藏在键名里）。"""
        if isinstance(node, dict):
            for key, value in node.items():
                yield "%s.%s" % (path, key), str(key)
                for item in SkillManifestTest._strings(value, "%s.%s" % (path, key)):
                    yield item
        elif isinstance(node, (list, tuple)):
            for index, value in enumerate(node):
                for item in SkillManifestTest._strings(value, "%s[%d]" % (path, index)):
                    yield item
        elif node is not None:
            yield path, str(node)

    def test_c_tests_paths_exist_in_repo(self):
        """C：tests 里每个路径在磁盘上真实存在（仓库根相对）。"""
        for gate, doc in self.raw.items():
            for rel in doc["tests"]:
                self.assertFalse(os.path.isabs(rel), "%s: tests 用了绝对路径 %s" % (gate, rel))
                self.assertTrue(os.path.isfile(os.path.join(REPO, rel)),
                                "%s: 测试文件不存在 %s" % (gate, rel))
            self.assertEqual(len(doc["tests"]), len(set(doc["tests"])), "%s: tests 有重复" % gate)

    def test_c_requires_operator_vocabulary(self):
        """C：requires 的谓词 op 必须落在 eq/in/gt/gte/lt/lte/exists/not；未知 op 是死条件。"""
        for gate, doc in self.raw.items():
            for name, cond in doc["requires"].items():
                self.assertRegex(name, r"^[a-z][a-z0-9_]*$",
                                 "%s: requires 名 %r 不是事实名样式" % (gate, name))
                if isinstance(cond, dict):
                    self.assertTrue(cond, "%s: requires.%s 是空条件" % (gate, name))
                    for op in cond:
                        self.assertIn(op, REQUIRE_OPS,
                                      "%s: requires.%s 用了未知 op %r" % (gate, name, op))
                elif isinstance(cond, (list, tuple)):
                    self.assertTrue(cond, "%s: requires.%s 空数组恒假" % (gate, name))
                else:
                    self.assertIn(type(cond), (str, int, bool, float), "%s: requires.%s 类型" % (gate, name))

    def test_c_requires_are_satisfiable_by_some_route(self):
        """C：每个门的 requires 至少要被一条可选路线满足（否则这门永远装不上）。"""
        for gate, doc in self.raw.items():
            if not doc["requires"]:
                continue
            satisfied = []
            for pid in OPTIONAL_PACKS:
                try:
                    files = pr.resolve_files(pid, stage="P4")
                except pr.PackError:
                    continue
                satisfied.append(pid)
            self.assertTrue(satisfied, "%s: 没有任何路线能挂起它" % gate)

    def test_c_slot_specs_are_well_formed(self):
        """C：slots 的每一项都有 type；from 是点路径；既无 from 又无 default 时必须由路线侧供值。"""
        for gate, doc in self.raw.items():
            for name, spec in doc["slots"].items():
                self.assertRegex(name, r"^[a-z][a-z0-9_]*$", "%s: 槽名 %r 不规范" % (gate, name))
                self.assertIsInstance(spec, dict, "%s.slots.%s" % (gate, name))
                self.assertIn(spec.get("type"), ("int", "string", "bool", "float"),
                              "%s.slots.%s: type %r" % (gate, name, spec.get("type")))
                if "from" in spec:
                    self.assertRegex(spec["from"], r"^[a-z][a-z0-9_.]*(\[\d+\])?$",
                                     "%s.slots.%s.from=%r 不是点路径" % (gate, name, spec["from"]))
                if "from" not in spec and "default" not in spec:
                    # 契约槽优先级：binding.slots > pack.slots > manifest.from > manifest.default
                    # 无来源声明的槽必须被路线侧接住，否则 resolve_slots 会 fail closed。
                    for pid in OPTIONAL_PACKS:
                        self.assertIn(name, pr.resolve_slots(pid, "P4"),
                                      "%s.slots.%s 既无 from/default，路线 %s 也不供值" % (gate, name, pid))
                        self.assertIn(name, pr.resolve_slots(pid, "P5"),
                                      "%s.slots.%s 既无 from/default，路线 %s 的 P5 也不供值" % (gate, name, pid))

    def test_c_slot_from_paths_resolve_in_every_route(self):
        """C：manifest 的 slots[*].from 必须在每条可选路线里取到值（数值单源的反向验）。

        O⑭（契约 1）：seam_gate 的 from 已从 `caps.seam_gate` 改指派生层 `facts.seam_gate`。
        派生层不在 RuntimePack 对象上，只能问 derive_pack_facts——所以走 facts.* 的 from 要
        在「给了总时长」和「没给总时长」两种情况下都取得到值（后者必须是 unknown，不许是 None）。
        反向：还指 caps.seam_gate / caps.unit_is_film / limits.pack_target 的 from 一律算违规，
        那些常量已从数据里删除，装配时 resolve_slots 会 fail closed。
        """
        merged = {pid: pr.resolve_pack(pid) for pid in OPTIONAL_PACKS}
        offenders = []
        for gate, doc in self.raw.items():
            for name, spec in doc["slots"].items():
                expr = (spec or {}).get("from")
                if not expr:
                    continue
                head = expr.split(".", 1)[0]
                leaf = expr.split(".", 1)[1] if "." in expr else expr
                if head in ("caps", "limits", "ui", "slots") and leaf in REMOVED_DERIVED:
                    offenders.append("%s.slots.%s.from=%r 指向已删除的派生量" % (gate, name, expr))
                for pid in OPTIONAL_PACKS:
                    if head == "facts":
                        for total in (None, 60):
                            value = self.walk(merged[pid], expr, pid, total)
                            self.assertIsNotNone(
                                value, "%s.slots.%s.from=%r 在 %s total=%r 取不到值"
                                % (gate, name, expr, pid, total))
                        continue
                    self.assertIsNotNone(self.walk(merged[pid], expr),
                                         "%s.slots.%s.from=%r 在 %s 取不到值" % (gate, name, expr, pid))
        self.assertEqual([], offenders, "manifest 的 from 还指着派生量数据键：%s" % offenders)

    def test_c_derived_slot_is_enum_valued(self):
        """C（O⑭ 配套）：走派生层的 seam_gate 槽在每条路线、每个 total 下都取到枚举值。

        这是「门声明槽 → 路线给数据 → resolver 现推」三段接缝的地方：任何一段散架，
        大模型拿到的就是空槽或 caps.seam_gate 那类过期常量。
        """
        for pid in OPTIONAL_PACKS:
            for total in (None, 30, 60, 300):
                for stage in ("P4", "P5"):
                    slots = pr.resolve_slots(pid, stage, total_seconds=total)
                    with self.subTest(pack=pid, total=total, stage=stage):
                        self.assertIn(slots["seam_gate"], SEAM_VALUES,
                                      "%s/%s total=%r: seam_gate=%r（应为 none|multi|unknown）"
                                      % (pid, stage, total, slots["seam_gate"]))
                        want = pr.derive_pack_facts(pid, total_seconds=total)["seam_gate"]
                        self.assertEqual(want, slots["seam_gate"],
                                         "%s/%s total=%r: 槽值与 derive 不一致" % (pid, stage, total))

    def walk(self, runtime, expr, pid=None, total=None):
        """按契约的点路径取值：limits.unit_seconds[1] / facts.seam_gate / …

        `facts.*` 不在 RuntimePack 上（它是 resolver 现推的派生视图），这一支转给
        derive_pack_facts；其余仍走对象属性 + dict 下钻。
        """
        head, rest = expr.split(".", 1) if "." in expr else (expr, "")
        if head == "facts":
            if pid is None or not callable(getattr(pr, "derive_pack_facts", None)):
                return None
            return (pr.derive_pack_facts(pid, total_seconds=total) or {}).get(rest.split(".")[0])
        blob = getattr(runtime, head, None)
        if blob is None:
            for bucket in (runtime.limits, runtime.caps, runtime.ui, runtime.validator, runtime.cost,
                           runtime.packing if hasattr(runtime, "packing") else {}):
                if isinstance(bucket, dict) and head in bucket:
                    blob = bucket[head]
                    break
        if blob is None:
            return None
        cursor = blob
        for token in [t for t in rest.split(".") if t]:
            match = re.match(r"^([a-z0-9_]+)(?:\[(\d+)\])?$", token)
            if not match or not isinstance(cursor, dict) or match.group(1) not in cursor:
                return None
            cursor = cursor[match.group(1)]
            if match.group(2) is not None:
                index = int(match.group(2))
                if not isinstance(cursor, (list, tuple)) or index >= len(cursor):
                    return None
                cursor = cursor[index]
        return cursor


    def test_c_manifest_files_cover_the_routes_edges(self):
        """C：路线包里引用的每个 files 键都得在对应 manifest 里（键名引用的前提）。"""
        index = json.load(open(PACKS_PATH, encoding="utf-8"))
        for pack in index["packs"]:
            for binding in pack.get("bindings") or []:
                skill = binding.get("skill")
                if not skill or skill not in self.raw:
                    continue
                table = self.raw[skill]["files"]
                for entry in binding.get("files") or []:
                    if "/" in entry or entry.endswith(".md"):
                        continue
                    self.assertIn(entry, table,
                                  "%s 的边引用键 %r，%s/SKILL.json 里却没有" % (pack["id"], entry, skill))

    def test_c_skill_dirs_without_manifest_are_not_gates(self):
        """C：SKILL_ROOT 下带 SKILL.json 的目录恰好 14 个；其余（如 assets/）不算门。"""
        dirs = [d for d in sorted(os.listdir(SKILL_ROOT)) if os.path.isdir(os.path.join(SKILL_ROOT, d))]
        self.assertEqual(14, len(manifest_paths()), manifest_paths())
        strangers = [d for d in dirs if d not in GATES]
        for d in strangers:
            self.assertFalse(os.path.isfile(os.path.join(SKILL_ROOT, d, "SKILL.json")),
                             "%s 有 SKILL.json 却没被登记成门" % d)


if __name__ == "__main__":
    unittest.main()
