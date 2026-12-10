"""收尾杂项的三条纪律：归档**能减**、收口**带路线身份**、出片**过秒数门**。

覆盖四件事里能被钉住的那三条（④ 只回报不改，见 ``end/shot_contract._recorded_reference``
的判读，本文件不替别人的逻辑链钉行为）：

① ``end/history_keep.py`` 从前只有复制、没有任何删除 —— 45 秒 @480P 一发约 15 MB，
   ``invalidate`` / ``reset-*`` 重试几轮就是一份几十 MB 的副本，盘只增不减（实测见该文件
   顶部那段：``data`` 1.5G，全部 ``history/`` 39.6 MB / 19 份，单份最大 39.2 MB）。
   保留策略的三条硬要求在这里逐条钉：**只删自己归档出来的副本**（活动文件、
   ``spec.json`` / ``locks.json`` 一份都不许动）、**超限才删且留痕**、**幂等**。
② ``end/shot_contract.py`` 那一格 ``[:H3_MAX_REFERENCE_IMAGES]`` 是路线无关的 9：
   同一份 12 条参考图，happywan-45（配额 20）与 wan3-30（配额 8）必须给出**不同答案**，
   读不到身份时是显式降级的 8（+ 一次性 WARNING），不是静默的 9。
③ ``end/comfy_loop.py`` 这条链**有**"下载成片 → 拼接"（``comfy download`` 落盘
   ``outputs/clips/`` 再 ``_join_clips``），所以秒数可对；接的是 ``render_loop`` 同一套判定，
   键名与 ``measured_seconds`` / ``duration_check`` / ``usage`` 一致，拦下就停在拼接之前。
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import end.comfy_loop as comfy  # noqa: E402
import end.history_keep as keep  # noqa: E402
import end.seam_ledger as seam  # noqa: E402
import end.shot_contract as shot_contract  # noqa: E402

HAPPY = {"route": {"pack": "happywan-45"}}   # 交付配额 20
WAN = {"route": {"pack": "wan3-30"}}         # 交付配额 8
TWELVE = ["图%d" % index for index in range(1, 13)]


def _stamp(index):
    """与 ``snapshot_project`` 同形状的 UTC 微秒时间戳；序号越大越新。"""
    return "20261201T000000%06dZ" % index


def _make_archive(folder, index, reason, size=1024, manifest=True):
    """一份"归档出来的副本"：目录 + 内容 + manifest.json，形状与 ``snapshot_project`` 一致。"""
    dest = Path(folder) / "history" / ("%s-%s" % (_stamp(index), reason))
    (dest / "outputs" / "clips").mkdir(parents=True, exist_ok=True)
    payload = bytes([index % 251]) * size
    (dest / "outputs" / "clips" / ("S%02d.mp4" % index)).write_bytes(payload)
    if manifest:
        digest = __import__("hashlib").sha256(payload).hexdigest()
        (dest / "manifest.json").write_text(json.dumps({
            "reason": reason,
            "files": [{"path": "outputs/clips/S%02d.mp4" % index, "bytes": size, "sha256": digest}],
        }, ensure_ascii=False), encoding="utf-8")
    return dest


class _FolderCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="hygiene-")
        self.folder = Path(self._tmp) / "proj0000001"
        (self.folder / "outputs" / "clips").mkdir(parents=True)
        (self.folder / "outputs" / "joined.mp4").write_bytes(b"x" * 2048)
        (self.folder / "outputs" / "clips" / "S01.mp4").write_bytes(b"y" * 2048)
        (self.folder / "spec.json").write_text(json.dumps({"assets": [], "shots": []}), encoding="utf-8")
        (self.folder / "locks.json").write_text(json.dumps(HAPPY), encoding="utf-8")
        (self.folder / "run_state.json").write_text(json.dumps({"steps": {}}), encoding="utf-8")
        self.active = {}
        for path in (self.folder / "outputs" / "joined.mp4",
                     self.folder / "outputs" / "clips" / "S01.mp4",
                     self.folder / "spec.json", self.folder / "locks.json",
                     self.folder / "run_state.json"):
            self.active[path] = path.read_bytes()

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _assert_active_untouched(self):
        for path, payload in self.active.items():
            self.assertTrue(path.is_file(), "活动文件被删了：%s" % path)
            self.assertEqual(payload, path.read_bytes(), "活动文件被改了：%s" % path)

    def _history_dirs(self):
        """``history/`` 里的归档目录（``_retention.log`` 是留痕文件，不是候选）。"""
        history = self.folder / "history"
        return sorted(child.name for child in history.iterdir() if child.is_dir()) \
            if history.is_dir() else []


class RetentionPolicyTest(_FolderCase):
    """① 保留上限：在限制内一个字节都不动；超限才删，删的只有归档副本。"""

    def test_a_within_limits_deletes_nothing(self):
        for index in range(1, 4):
            _make_archive(self.folder, index, "invalidate")
        plan = keep.plan_retention(self.folder, keep_per_reason=5, max_bytes=keep.MAX_HISTORY_BYTES)
        self.assertEqual(3, plan["archives"], plan)
        self.assertEqual([], plan["delete"], "没超限就别凭空造一次删除")
        result = keep.prune_history(self.folder, keep_per_reason=5)
        self.assertEqual([], result["delete"])
        self.assertEqual(3, len([name for name in self._history_dirs() if "invalidate" in name]))

    def test_b_only_the_oldest_over_the_cap_goes(self):
        for index in range(1, 8):                      # 7 份同 reason，上限 5
            _make_archive(self.folder, index, "invalidate")
        result = keep.prune_history(self.folder, keep_per_reason=5, apply=True)
        self.assertEqual(2, len(result["delete"]), result["delete"])
        self.assertTrue(all(row["rule"] == "per_reason" for row in result["delete"]))
        kept = sorted(name for name in self._history_dirs() if "invalidate" in name)
        self.assertEqual(["20261201T000000000003Z-invalidate",
                          "20261201T000000000004Z-invalidate",
                          "20261201T000000000005Z-invalidate",
                          "20261201T000000000006Z-invalidate",
                          "20261201T000000000007Z-invalidate"], kept)
        self.assertEqual([name for name in ("history/20261201T000000000001Z-invalidate",
                                           "history/20261201T000000000002Z-invalidate")],
                         [row["archive"] for row in result["delete"]], "删的必须是更旧的那两份")
        for row in result["delete"]:
            self.assertFalse(Path(row["path"]).exists(), "计划里说删了，盘上就得没了：%s" % row["archive"])
        self.assertEqual(sum(row["bytes"] for row in result["delete"]), result["freed_bytes"])
        self.assertGreater(result["freed_bytes"], 2047, result)

    def test_c_groups_are_counted_per_reason(self):
        for index in range(1, 4):
            _make_archive(self.folder, index, "invalidate")
        for index in range(4, 7):
            _make_archive(self.folder, index, "human-script")
        result = keep.prune_history(self.folder, keep_per_reason=2, apply=True)
        self.assertEqual(2, len(result["delete"]), result["delete"])
        self.assertEqual({"invalidate", "human-script"}, {row["group"] for row in result["delete"]},
                         "分组上限：一类删一类，不许互相顶")

    def test_d_active_files_spec_and_locks_are_never_deleted(self):
        for index in range(1, 7):
            _make_archive(self.folder, index, "invalidate")
        keep.prune_history(self.folder, keep_per_reason=1, apply=True)
        self._assert_active_untouched()
        self.assertTrue((self.folder / "outputs" / "clips" / "S01.mp4").is_file())
        self.assertTrue((self.folder / "spec.json").is_file())
        self.assertTrue((self.folder / "locks.json").is_file())

    def test_e_only_our_own_copies_are_candidates(self):
        """不是"我们归档出来的副本"的东西一律不删：没有清单 / 名字不成形 / 在 history 之外。"""
        newest = _make_archive(self.folder, 2, "invalidate")
        oldest = _make_archive(self.folder, 1, "invalidate")
        alien = _make_archive(self.folder, 3, "invalidate", manifest=False)   # 没有清单
        foreign = self.folder / "history" / "not-an-archive-shape"            # 名字不成形
        foreign.mkdir(parents=True)
        (foreign / "data.bin").write_bytes(b"z" * 4096)
        outside = self.folder / "outputs" / "keepme"
        outside.mkdir(parents=True)
        (outside / "clip.mp4").write_bytes(b"w" * 4096)
        result = keep.prune_history(self.folder, keep_per_reason=1, apply=True)
        self.assertEqual([str(oldest.relative_to(self.folder))],
                         [row["archive"] for row in result["delete"]],
                         "候选只有「带清单的归档副本」这一族：%s" % result["delete"])
        self.assertFalse(oldest.exists())
        self.assertTrue(newest.is_dir(), "同类里最近一份永远留着")
        self.assertTrue(alien.is_dir(), "没有 manifest.json = 不是本模块的副本，不许删")
        self.assertTrue(foreign.is_dir(), "目录名不是 <时间戳>-<reason> = 不是归档，不许删")
        self.assertTrue((outside / "clip.mp4").is_file(), "history/ 之外的东西永远不是候选")
        self.assertIn(alien.name, {row["archive"] for row in result["skipped"]}, result["skipped"])
        self.assertIn(foreign.name, {row["archive"] for row in result["skipped"]}, result["skipped"])
        self._assert_active_untouched()

    def test_f_symlink_inside_an_archive_blocks_the_whole_dir(self):
        """归档目录里出现符号链接 → 整格不删：跟链接删出去就可能落到活动文件上。"""
        archive = _make_archive(self.folder, 1, "invalidate")
        (archive / "outputs" / "link.mp4").symlink_to(self.folder / "outputs" / "joined.mp4")
        plan = keep.plan_retention(self.folder, keep_per_reason=1)
        self.assertEqual([], plan["delete"], plan["delete"])
        self.assertTrue(any("符号链接" in row["why"] for row in plan["skipped"]), plan["skipped"])
        self.assertTrue(archive.is_dir())
        self._assert_active_untouched()

    def test_g_deletion_leaves_an_audit_trail(self):
        for index in range(1, 7):
            _make_archive(self.folder, index, "invalidate")
        expected = {row["archive"]: row["bytes"]
                    for row in keep.plan_retention(self.folder, keep_per_reason=2)["delete"]}
        result = keep.prune_history(self.folder, keep_per_reason=2, apply=True)
        log = self.folder / "history" / "_retention.log"
        self.assertTrue(log.is_file(), "删了东西却没有留痕 = 不可逆操作没人能审计")
        rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        deleted = [row for row in rows if row["action"] == "delete"]
        self.assertEqual(len(result["delete"]), len(deleted), rows)
        self.assertEqual(4, len(deleted), rows)
        for row in deleted:
            self.assertTrue(row["at"].endswith("Z"), row)
            self.assertIn("第", row["why"], "为什么删要写在痕里")
            self.assertEqual("invalidate", row["group"])
            self.assertEqual(expected[row["archive"]], row["bytes"], "释放多少要写清楚")
            self.assertEqual(2, len(row["files"]), row)     # 内容 + manifest.json，一份都不少
            self.assertTrue(any(entry["path"].startswith("outputs/clips/S") and entry["path"].endswith(".mp4")
                                for entry in row["files"]), row)
            for entry in row["files"]:
                self.assertEqual(64, len(entry["sha256"] or ""), entry)
            self.assertLessEqual(sum(entry["bytes"] for entry in row["files"]), row["bytes"])
            self.assertTrue(keep._split_archive_name(row["archive"].split("/", 1)[1]))
        self.assertEqual(sum(expected.values()), result["freed_bytes"])

    def test_h_dry_run_is_the_default(self):
        """默认不自动执行：不加 ``apply`` 就一个字节都不动，但计划照样留痕。"""
        for index in range(1, 7):
            _make_archive(self.folder, index, "invalidate")
        before = self._history_dirs()
        result = keep.prune_history(self.folder, keep_per_reason=2)
        self.assertEqual(4, len(result["delete"]))
        self.assertEqual(0, result["freed_bytes"], "没执行就别报告说释放了多少")
        self.assertEqual(before, self._history_dirs(), "默认必须不动盘")
        self._assert_active_untouched()
        rows = [json.loads(line) for line in
                (self.folder / "history" / "_retention.log").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(4, len([row for row in rows if row["action"] == "plan"]), rows)
        self.assertEqual([], [row for row in rows if row["action"] == "delete"])

    def test_i_pruning_is_idempotent(self):
        for index in range(1, 9):
            _make_archive(self.folder, index, "invalidate")
        first = keep.prune_history(self.folder, keep_per_reason=3, apply=True)
        dirs_after_first = self._history_dirs()
        second = keep.prune_history(self.folder, keep_per_reason=3, apply=True)
        self.assertEqual(5, len(first["delete"]), first["delete"])
        self.assertEqual([], second["delete"], "跑两次结果必须相同：第二次没东西可删")
        self.assertEqual(0, second["freed_bytes"])
        self.assertEqual(dirs_after_first, self._history_dirs())
        self._assert_active_untouched()

    def test_j_total_budget_is_the_second_gate(self):
        """份数没超但体积超了：按总量上限从旧到新收，最近的一份永远留着。"""
        for index in range(1, 5):
            _make_archive(self.folder, index, "invalidate", size=1024)   # 每份 1 KB 出头
        result = keep.prune_history(self.folder, keep_per_reason=10, max_bytes=2048, apply=True)
        self.assertTrue(result["delete"], result)
        self.assertTrue(all(row["rule"] == "total_bytes" for row in result["delete"]), result["delete"])
        self.assertTrue(any(name.endswith("-invalidate") for name in self._history_dirs()),
                        "总量再紧也要留最近一份证据")

    def test_k_never_leaves_zero_archives(self):
        """单份就超预算时也不清空：一条归档都不删，用 ``over_budget`` 说人话。"""
        _make_archive(self.folder, 1, "invalidate", size=8192)
        result = keep.plan_retention(self.folder, keep_per_reason=5, max_bytes=1024)
        self.assertEqual([], result["delete"], result)
        self.assertTrue(result["over_budget"], result)

    def test_l_cli_defaults_never_delete(self):
        """人工入口：不带 ``--apply`` 就是看计划；带了才动。"""
        for index in range(1, 7):
            _make_archive(self.folder, index, "invalidate")
        before = self._history_dirs()
        keep.main(["--root", str(self.folder.parent), "--project", self.folder.name, "--keep", "2"])
        self.assertEqual(before, self._history_dirs(), "CLI 不带 --apply 绝不能删")
        keep.main(["--root", str(self.folder.parent), "--project", self.folder.name,
                   "--keep", "2", "--apply"])
        self.assertEqual(2, len([name for name in self._history_dirs() if "invalidate" in name]))
        self._assert_active_untouched()

    def test_m_snapshot_still_never_deletes(self):
        """归档动作本身照旧一个字节都不删：保留策略只有显式入口，没有被挂回 ``snapshot_project``。"""
        source = self.folder / "outputs" / "clips" / "S01.mp4"
        dest_dir = keep.snapshot_project(self.folder, "reset-S01", ["outputs/clips/S01.mp4"])
        self.assertTrue(dest_dir.is_dir())
        self.assertTrue(source.is_file(), "复制完就把源删掉 = 这一路的事故形状")
        for index in range(2, 9):
            _make_archive(self.folder, index, "reset-S01")
        self.assertEqual(8, len([name for name in self._history_dirs() if "reset-S01" in name]),
                         "没调 prune 就不许有任何删除")
        self._assert_active_untouched()


class ArchiveGuardTest(unittest.TestCase):
    """``prune_history`` 删前逐条再判一次：候选只能是 ``<项目>/history/<stamp>-<reason>/``。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="hygiene-guard-")
        self.folder = Path(self._tmp) / "p"
        (self.folder / "outputs" / "clips").mkdir(parents=True)
        (self.folder / "spec.json").write_text("{}", encoding="utf-8")
        (self.folder / "locks.json").write_text("{}", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_the_destructive_guard_rejects_every_other_shape(self):
        good = self.folder / "history" / "20261201T000000000001Z-good"
        good.mkdir(parents=True)
        (good / "manifest.json").write_text('{"reason": "x", "files": []}', encoding="utf-8")
        deep = self.folder / "history" / "backup" / "20261201T000000000002Z-deep"
        deep.mkdir(parents=True)
        (deep / "manifest.json").write_text('{"reason": "x", "files": []}', encoding="utf-8")
        naked = self.folder / "history" / "20261201T000000000003Z-nomanifest"
        naked.mkdir()
        for candidate in (self.folder / "outputs", self.folder / "outputs" / "clips",
                          self.folder / "spec.json", self.folder / "locks.json",
                          self.folder / "history" / "not-an-archive-shape",
                          self.folder / "history" / "backup", deep, naked):
            with self.assertRaises(keep.RetentionError, msg=str(candidate)):
                keep._assert_archive_only(self.folder, candidate)

    def test_archive_name_shape_is_the_gate(self):
        self.assertEqual(("20261201T000000000001Z", "invalidate"),
                         keep._split_archive_name("20261201T000000000001Z-invalidate"))
        self.assertIsNone(keep._split_archive_name("not-an-archive-shape"))
        self.assertIsNone(keep._split_archive_name("_retention.log"))
        self.assertIsNone(keep._split_archive_name("20261201T000000000001Z"))


class ShotContractRouteTest(unittest.TestCase):
    """② 那一格现在带路线身份：同 12 条参考图，两条路线给两个答案。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="hygiene-route-")
        self.work = Path(self._tmp)
        (self.work / "run_state.json").write_text(json.dumps({"steps": {
            "S01": {"kind": "video", "status": "done", "video_mode": "reference",
                    "output_file": "", "public_url": ""},
        }}), encoding="utf-8")
        self._warned = seam._QUOTA_WARNED
        seam._QUOTA_WARNED = False

    def tearDown(self):
        seam._QUOTA_WARNED = self._warned
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _rows(self, locks):
        path = self.work / "locks.json"
        if locks is None:
            if path.is_file():
                path.unlink()
        else:
            path.write_text(json.dumps(locks), encoding="utf-8")
        shot = {"id": "S01", "prompt": "一镜十二图", "duration": 45,
                "images": list(TWELVE), "video_mode": "reference"}
        return shot_contract.annotate_shots([shot], [], self.work, "proj")

    def test_a_the_route_decides_the_count(self):
        happy = self._rows(HAPPY)[0]["reference"]
        wan = self._rows(WAN)[0]["reference"]
        self.assertEqual(12, len(happy), "配额 20 的路线：12 条一条不砍，不该停在 9")
        self.assertEqual(8, len(wan), "配额 8 的路线：老口径不许被读数顺手放大")
        self.assertNotEqual(len(happy), len(wan), "同输入两路线同答案 = 这一格又变成路线无关")
        self.assertEqual(TWELVE[:8], [item["id"] for item in wan])

    def test_b_no_identity_is_an_explicit_fallback(self):
        with self.assertLogs("end.seam_ledger", level="WARNING") as box:
            rows = self._rows(None)
        self.assertEqual(8, len(rows[0]["reference"]), "没身份 = 8（MAX_MATERIALS），不是静默的 9")
        self.assertTrue(any("读不到路线包" in line for line in box.output), box.output)

    def test_c_the_constant_is_gone_from_the_slice(self):
        """源码面：这一格不许再拿路线无关常数收口（与 ``NoRouteBlindSliceTest`` 同一判据，
        但不依赖别人的豁免清单——豁免删掉之前和之后都要绿）。"""
        import ast

        tree = ast.parse((Path(REPO) / "end" / "shot_contract.py").read_text(encoding="utf-8"))
        offenders = []
        for node in ast.walk(tree):
            scope = node.slice if isinstance(node, ast.Subscript) else (
                node if isinstance(node, ast.Compare) else None)
            if scope is None:
                continue
            for inner in ast.walk(scope):
                if isinstance(inner, ast.Name) and inner.id in (
                        "MAX_SHOT_REFERENCES", "H3_MAX_REFERENCE_IMAGES", "MAX_MATERIALS"):
                    offenders.append("%d %s" % (node.lineno, inner.id))
        self.assertEqual([], offenders, offenders)
        self.assertNotIn("H3_MAX_REFERENCE_IMAGES",
                         shot_contract._reference_items.__code__.co_names)

    def test_d_the_limit_helper_is_the_single_quota_entry(self):
        """不许在面板里再写第二套配额：数只能从 ``seam_ledger.reference_quota`` 来。"""
        self.assertEqual(20, shot_contract._reference_limit(self._locks_dir(HAPPY)))
        self.assertEqual(8, shot_contract._reference_limit(self._locks_dir(WAN)))
        self.assertIn("reference_quota", shot_contract._reference_limit.__code__.co_names)

    def _locks_dir(self, locks):
        folder = Path(tempfile.mkdtemp(prefix="hygiene-locks-"))
        (folder / "locks.json").write_text(json.dumps(locks), encoding="utf-8")
        self.addCleanup(shutil.rmtree, folder, True)
        return folder


class _FakeLoop(comfy.CloudLoop):
    """跑 ``run_cloud_pipeline`` 用的假驱动：每次 ``run_job`` 落一个真存在的产物文件。"""

    def run_job(self, workflow_path, label, timeout=1):
        stem = Path(workflow_path).name.rsplit(".json", 1)[0]
        suffix = ".png" if stem.startswith("workflow0") else ".mp4"
        target = self.workflow_dir / (stem + suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
        return [{"path": str(target)}]


class ComfyDurationChainTest(unittest.TestCase):
    """③ 这条链**有**落盘秒数可对，接的是 render_loop 同一套判定，拦下就停在拼接之前。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="hygiene-comfy-")
        self.work = Path(self._tmp)
        self.clip = self.work / "S01.mp4"
        self.clip.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        self.loop = comfy.CloudLoop.__new__(comfy.CloudLoop)   # 不起目录、不找 comfy 二进制
        self.loop.work_dir = self.work
        self.loop.output_dir = self.work / "outputs"
        self.loop.clip_dir = self.work / "outputs" / "clips"
        self.loop.log_path = self.work / "outputs" / "comfy.log"
        self.loop.last_usage = None
        self.notes = []
        self.loop.note = self.notes.append
        self.loop.progress = lambda text, **kwargs: None
        self.shot = {"id": "S01", "duration": 45, "planned_duration": 45,
                     "images": ["图1", "图2"], "video_mode": "reference", "prompt": "一镜"}

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _accept(self, actual, reason="", source="ffprobe", container="mp4", shot=None):
        with patch("end.render_loop.measure_clip_seconds", return_value=(actual, reason, source)), \
                patch("end.render_loop.media_container_kind", return_value=container):
            return comfy.accept_clip_duration(self.loop, shot or self.shot, self.clip,
                                              {"shots": [shot or self.shot]})

    def test_a_short_clip_blocks_before_the_join(self):
        from end.script_review import GenerationBlocked

        with self.assertRaises(GenerationBlocked) as box:
            self._accept(30.042)
        record = box.exception.decision["duration_check"]
        self.assertEqual("short", record["status"])
        self.assertEqual("provider", record["kind"])
        self.assertIn("已停在拼接之前", record["message"], "文案来自 render_loop，不另写一套")

    def test_b_the_run_state_keys_match_render_loop(self):
        self._accept(45.042)
        state = json.loads((self.work / "run_state.json").read_text(encoding="utf-8"))
        step = state["steps"]["S01"]
        self.assertEqual(45.042, step["measured_seconds"])
        self.assertEqual({"recorded": False}, step["usage"], "厂商没回 usage 就不造值")
        self.assertEqual("ok", step["duration_check"]["status"])
        for key in ("requested", "actual", "declared", "tolerance", "reference_images", "video_mode"):
            self.assertIn(key, step["duration_check"], key)
        self.assertEqual(2, step["duration_check"]["reference_images"])
        self.assertEqual({"S01": 45.042}, state["clip_seconds"])
        self.assertFalse(state.get("paused"), "过了就别暂停")

    def test_c_a_blocked_clip_pauses_the_state(self):
        from end.script_review import GenerationBlocked

        with self.assertRaises(GenerationBlocked):
            self._accept(30.042)
        state = json.loads((self.work / "run_state.json").read_text(encoding="utf-8"))
        self.assertTrue(state["paused"])
        self.assertEqual("failed", state["steps"]["S01"]["status"])
        self.assertEqual({"S01": 30.042}, state["clip_seconds"], "缺就是缺，也别拿请求值冒充")

    def test_d_a_clamped_submit_is_caught_here_too(self):
        """分镜写 45、按 30 发出去（``collect_steps`` 没拿到路线身份就会这样）：``clamped`` 照拦。"""
        from end.script_review import GenerationBlocked

        with self.assertRaises(GenerationBlocked) as box:
            self._accept(30.042, shot=dict(self.shot, duration=30, planned_duration=45))
        self.assertEqual("clamped", box.exception.decision["duration_check"]["status"])

    def test_e_unmeasurable_seconds_still_block_a_real_container(self):
        with self.assertRaises(__import__("end.script_review", fromlist=["x"]).GenerationBlocked) as box:
            self._accept(None, reason="本机没有 ffprobe")
        self.assertEqual("unmeasured", box.exception.decision["duration_check"]["status"])

    def test_f_the_judgment_is_reused_not_rewritten(self):
        self.assertIn("reconcile_clip_duration", comfy.accept_clip_duration.__code__.co_names)
        text = (Path(REPO) / "end" / "comfy_loop.py").read_text(encoding="utf-8")
        for phrase in ("这一发成片短了", "这一发成片长了", "测不出这一发成片"):
            self.assertNotIn(phrase, text, "同一条判定在 comfy 里被抄了第二遍：%s" % phrase)

    def test_g_the_chain_does_land_clips_on_disk(self):
        """这条链"适用"的事实依据：``comfy download`` 落到 ``outputs/``，再复制进 clips 拼接。"""
        text = (Path(REPO) / "end" / "comfy_loop.py").read_text(encoding="utf-8")
        self.assertIn('"download"', text, "没有 download 这一步 = 这条链没有落盘秒数可对")
        self.assertIn("loop.clip_dir", text)
        self.assertIn("_join_clips(loop, clip_files)", text)
        self.assertIn("accept_clip_duration(loop, shot, saved, spec)", text)

    def _spec(self):
        assets = [{"id": "图%d" % i, "title": "资产 %d" % i, "prompt": "#### 图%d\n静止立绘" % i}
                  for i in (1, 2)]
        shots = [{"id": "S%02d" % i, "prompt": "镜头 %d" % i, "duration": 45, "images": ["图1", "图2"]}
                 for i in (1, 2)]
        return {"assets": assets, "shots": shots}

    def _drive(self, accept, joined):
        return [
            patch.object(comfy, "CloudLoop", _FakeLoop),
            patch.object(comfy, "accept_clip_duration", accept),
            patch.object(comfy, "_join_clips",
                         lambda loop, clips: (joined.append(list(clips)), Path("joined.mp4"))[1]),
            patch.object(comfy, "_comfy_bin", lambda: "comfy"),
            patch.object(comfy, "_require_cloud_login", lambda *args, **kwargs: None),
            patch.object(comfy.CloudLoop, "upload_files", lambda self, paths: {}),
            patch.object(comfy.CloudLoop, "ensure_login", lambda self: None),
            patch.object(comfy.CloudLoop, "wait_gap", lambda self, seconds, reason: None),
        ]

    def test_h_pipeline_accepts_every_downloaded_clip(self):
        calls = []

        def fake_accept(loop, shot, path, spec=None):
            calls.append((shot["id"], Path(path).name, Path(path).is_file()))
            return {"actual": 45.042, "status": "ok"}

        joined = []
        stack = self._drive(fake_accept, joined)
        for item in stack:
            item.start()
        try:
            result = comfy.run_cloud_pipeline(self._spec(), self.work)
        finally:
            for item in stack:
                item.stop()
        self.assertEqual([("S01", "S01.mp4", True), ("S02", "S02.mp4", True)], calls,
                         "每一发下载到盘就先对账，再谈拼接")
        self.assertEqual(1, len(joined), "拼接只跑一次")
        self.assertEqual(2, len(joined[0]))
        self.assertEqual({"S01": 45.042, "S02": 45.042}, result["clip_seconds"])

    def test_i_blocked_clip_never_reaches_the_join(self):
        from end.script_review import GenerationBlocked

        def boom(loop, shot, path, spec=None):
            raise GenerationBlocked("这一发成片短了", {"duration_check": {"status": "short"}})

        joined = []
        stack = self._drive(boom, joined)
        for item in stack:
            item.start()
        try:
            with self.assertRaises(GenerationBlocked):
                comfy.run_cloud_pipeline(self._spec(), self.work)
        finally:
            for item in stack:
                item.stop()
        self.assertEqual([], joined, "没过对账的片子不配拼进 joined.mp4")


if __name__ == "__main__":
    unittest.main()
