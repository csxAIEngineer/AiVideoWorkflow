"""Pro P0 node-graph tests (acceptance doc §3.6): P4 id stability / patch
idempotency / provenance, P5 dirty-set + unaddressed-artifact isolation, P7
revert. Fully offline: end.canvas imports only the stdlib, so no model call or
backend is touched.
"""

import json
import tempfile
import unittest
from pathlib import Path

from end.canvas import (
    build_groups,
    find_by_spec_ref,
    get_node,
    load_canvas,
    new_node,
    patch,
    revert,
    save_canvas,
    seed_from_spec,
)


class CanvasNodeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _canvas():
        return {"nodes": {}, "history": []}

    def test_node_ids_are_stable_across_reads(self):
        canvas = self._canvas()
        brief = new_node(canvas, "brief", "一句话")
        script = new_node(canvas, "script", "剧本正文")
        # The sequence is a monotonic counter, not a list index: first-appearance
        # order across kinds, and never derived from dict position.
        self.assertEqual(brief["id"], "brief:1")
        self.assertEqual(script["id"], "script:2")

        save_canvas(self.folder, canvas)
        reloaded = load_canvas(self.folder)
        self.assertEqual(set(reloaded["nodes"]), {"brief:1", "script:2"})
        self.assertEqual(reloaded["nodes"]["brief:1"]["id"], brief["id"])
        self.assertEqual(reloaded["nodes"]["script:2"]["id"], script["id"])

    def test_ids_not_reused_after_delete(self):
        canvas = self._canvas()
        first = new_node(canvas, "shot", "a")
        self.assertEqual(first["id"], "shot:1")
        del canvas["nodes"][first["id"]]
        second = new_node(canvas, "shot", "b")
        self.assertEqual(second["id"], "shot:2")
        self.assertNotEqual(second["id"], first["id"])

    def test_next_seq_migrates_from_legacy_file(self):
        legacy = {
            "nodes": {
                "shot:5": {
                    "id": "shot:5",
                    "kind": "shot",
                    "text": "old",
                    "revision": 0,
                    "provenance": {},
                    "status": "draft",
                    "params": {},
                }
            },
            "history": [],
        }
        (self.folder / "canvas.json").write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
        )
        canvas = load_canvas(self.folder)
        self.assertEqual(canvas["next_seq"], 6)  # migrated to max(seq)+1
        node = new_node(canvas, "shot", "new")
        self.assertEqual(node["id"], "shot:6")  # never collides with shot:5

    def test_patch_is_idempotent(self):
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0")
        canvas, dirty1 = patch(canvas, node["id"], text="v1")
        self.assertEqual(get_node(canvas, node["id"])["revision"], 1)
        self.assertTrue(dirty1)

        canvas, dirty2 = patch(canvas, node["id"], text="v1")  # same value again
        self.assertEqual(get_node(canvas, node["id"])["revision"], 1)  # no bump
        self.assertEqual(dirty2, set())
        self.assertEqual(len(canvas["history"]), 1)  # no second record

    def test_patch_different_value_increments_revision(self):
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0")
        self.assertEqual(get_node(canvas, node["id"])["revision"], 0)
        canvas, _ = patch(canvas, node["id"], text="v1")
        self.assertEqual(get_node(canvas, node["id"])["revision"], 1)
        canvas, _ = patch(canvas, node["id"], text="v2")
        self.assertEqual(get_node(canvas, node["id"])["revision"], 2)

    def test_patch_stores_before_after_in_history(self):
        canvas = self._canvas()
        node = new_node(canvas, "asset", "图1旧", params={"seed": 1})
        canvas, _ = patch(canvas, node["id"], text="图1新", params={"seed": 2})
        self.assertEqual(len(canvas["history"]), 1)
        rec = canvas["history"][0]
        self.assertEqual(rec["node_id"], node["id"])
        self.assertEqual(rec["before"]["text"], "图1旧")
        self.assertEqual(rec["before"]["params"], {"seed": 1})
        self.assertEqual(rec["before"]["revision"], 0)
        self.assertEqual(rec["after"]["text"], "图1新")
        self.assertEqual(rec["after"]["params"], {"seed": 2})
        self.assertEqual(rec["after"]["revision"], 1)

    def test_revert_restores_before_snapshot(self):
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0")
        patch(canvas, node["id"], text="v1")
        patch(canvas, node["id"], text="v2")
        self.assertEqual(get_node(canvas, node["id"])["revision"], 2)

        canvas, ok = revert(canvas, node["id"])
        self.assertTrue(ok)
        got = get_node(canvas, node["id"])
        self.assertEqual(got["text"], "v1")  # most recent before
        self.assertEqual(got["revision"], 1)

    def test_revert_is_traceable(self):
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0")
        patch(canvas, node["id"], text="v1")
        canvas, ok = revert(canvas, node["id"])
        self.assertTrue(ok)
        self.assertEqual(get_node(canvas, node["id"])["text"], "v0")
        self.assertTrue(any(r.get("op") == "revert" for r in canvas["history"]))
        # the undo is itself undoable: a second revert flips back to v1
        canvas, ok2 = revert(canvas, node["id"])
        self.assertTrue(ok2)
        self.assertEqual(get_node(canvas, node["id"])["text"], "v1")

    def test_revert_nonexistent_returns_false(self):
        canvas = self._canvas()
        new_node(canvas, "script", "v0")
        canvas, ok = revert(canvas, "script:99")
        self.assertFalse(ok)

    def test_unaddressed_artifacts_keep_revision(self):
        # P5 core assertion: editing one artifact must not bump another's
        # revision. The script is not addressed, so its revision stays put.
        canvas = self._canvas()
        script = new_node(canvas, "script", "剧本v0")
        shot = new_node(canvas, "shot", "镜头v0")
        rev_before = get_node(canvas, script["id"])["revision"]
        patch(canvas, shot["id"], text="镜头v1")
        rev_after = get_node(canvas, script["id"])["revision"]
        self.assertEqual(rev_before, rev_after)
        self.assertEqual(rev_after, 0)

    def test_dirty_set_covers_downstream(self):
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0")
        _, dirty = patch(canvas, node["id"], text="v1")
        self.assertIn("asset", dirty)
        self.assertIn("storyboard", dirty)
        self.assertIn("feed", dirty)

    def test_dirty_set_unknown_kind_is_empty(self):
        canvas = self._canvas()
        node = new_node(canvas, "mystery", "v0")
        _, dirty = patch(canvas, node["id"], text="v1")
        self.assertEqual(dirty, set())

    def test_corrupt_canvas_returns_empty(self):
        (self.folder / "canvas.json").write_text("{not valid json", encoding="utf-8")
        canvas = load_canvas(self.folder)  # must not raise
        self.assertEqual(canvas, {"nodes": {}, "history": [], "next_seq": 1})

    def test_node_provenance_stored(self):
        canvas = self._canvas()
        node = new_node(
            canvas, "script", "v0",
            provenance={"source": "user", "model": "", "based_on_version": ""},
        )
        canvas, _ = patch(
            canvas, node["id"], text="v1",
            provenance={
                "source": "agent",
                "model": "qwen-max",
                "based_on_version": "script:1",
            },
        )
        prov = get_node(canvas, node["id"])["provenance"]
        self.assertEqual(prov["source"], "agent")
        self.assertEqual(prov["model"], "qwen-max")
        self.assertEqual(prov["based_on_version"], "script:1")

    def test_provenance_only_patch_is_applied(self):
        # P4 lineage: content unchanged but a new agent/model/input version
        # must still be recorded -- never silently dropped.
        canvas = self._canvas()
        node = new_node(canvas, "script", "v0", provenance={"source": "user"})
        canvas, dirty = patch(
            canvas, node["id"],
            provenance={"source": "agent", "model": "qwen-max"},
        )
        got = get_node(canvas, node["id"])
        self.assertEqual(got["provenance"]["source"], "agent")
        self.assertEqual(got["provenance"]["model"], "qwen-max")
        self.assertEqual(got["revision"], 0)  # content version unchanged
        self.assertEqual(dirty, set())

    def test_seed_from_spec_creates_nodes_with_spec_ref(self):
        canvas = self._canvas()
        spec = {
            "script": "剧本正文",
            "assets": [{"id": "图1", "prompt": "资产一"}, {"id": "图2", "prompt": "资产二"}],
            "shots": [{"id": "S01", "prompt": "镜头一"}, {"id": "S02", "prompt": "镜头二"}],
        }
        seed_from_spec(canvas, spec)
        nodes = canvas["nodes"]
        self.assertEqual(len(nodes), 5)
        by_ref = {node["params"]["spec_ref"]: node for node in nodes.values()}
        self.assertEqual(set(by_ref), {"script", "图1", "图2", "S01", "S02"})
        self.assertEqual(by_ref["script"]["kind"], "script")
        self.assertEqual(by_ref["script"]["text"], "剧本正文")
        self.assertEqual(by_ref["图1"]["kind"], "asset")
        self.assertEqual(by_ref["图1"]["text"], "资产一")
        self.assertEqual(by_ref["S01"]["kind"], "shot")
        self.assertEqual(by_ref["S01"]["text"], "镜头一")

    def test_seed_is_idempotent_no_duplicates(self):
        canvas = self._canvas()
        spec = {
            "script": "剧本",
            "assets": [{"id": "图1", "prompt": "资产一"}],
            "shots": [{"id": "S01", "prompt": "镜头一"}],
        }
        seed_from_spec(canvas, spec)
        ids_before = set(canvas["nodes"])
        seed_from_spec(canvas, spec)
        seed_from_spec(canvas, spec)
        self.assertEqual(set(canvas["nodes"]), ids_before)
        self.assertEqual(len(canvas["nodes"]), 3)

    def test_seed_preserves_user_patched_text(self):
        canvas = self._canvas()
        spec = {"script": "剧本", "assets": [{"id": "图1", "prompt": "资产一"}]}
        seed_from_spec(canvas, spec)
        node = find_by_spec_ref(canvas, "图1")
        patch(canvas, node["id"], text="用户改过")
        seed_from_spec(canvas, spec)
        got = find_by_spec_ref(canvas, "图1")
        self.assertEqual(got["text"], "用户改过")  # 不被 spec 覆盖
        self.assertEqual(got["revision"], 1)  # revision 不被重写

    def test_seed_adds_only_new_spec_items(self):
        canvas = self._canvas()
        spec = {
            "script": "剧本",
            "assets": [{"id": "图1", "prompt": "资产一"}],
            "shots": [{"id": "S01", "prompt": "镜头一"}],
        }
        seed_from_spec(canvas, spec)
        asset1_id = find_by_spec_ref(canvas, "图1")["id"]
        shot1_id = find_by_spec_ref(canvas, "S01")["id"]

        spec["assets"].append({"id": "图2", "prompt": "资产二"})
        spec["shots"].append({"id": "S02", "prompt": "镜头二"})
        seed_from_spec(canvas, spec)

        self.assertEqual(len(canvas["nodes"]), 5)
        self.assertEqual(find_by_spec_ref(canvas, "图1")["id"], asset1_id)  # 老节点不动
        self.assertEqual(find_by_spec_ref(canvas, "S01")["id"], shot1_id)
        self.assertEqual(find_by_spec_ref(canvas, "图2")["kind"], "asset")
        self.assertEqual(find_by_spec_ref(canvas, "S02")["kind"], "shot")

    @staticmethod
    def _rich_spec():
        """真实多组 spec 形状：3 feed / 8 shot / 6 asset（对齐 12032e13b36e）。"""
        return {
            "script": "剧本正文",
            "assets": [
                {"id": "图1", "prompt": "女主"},
                {"id": "图2", "prompt": "红色小怪兽"},
                {"id": "图3", "prompt": "芙美松卫士"},
                {"id": "图4", "prompt": "卧室"},
                {"id": "图5", "prompt": "药膏软管"},
                {"id": "图6", "prompt": "未入组的资产"},
            ],
            "shots": [
                {"id": "S01", "duration": 8, "images": ["图1", "图2", "图5"]},
                {"id": "S02", "duration": 7, "images": ["图1", "图2", "图5"]},
                {"id": "S03", "duration": 7, "images": ["图1", "图3", "图2", "图5"]},
                {"id": "S04", "duration": 7, "images": ["图1", "图3", "图2", "图5"]},
                {"id": "S05", "duration": 6, "images": ["图1", "图3", "图2", "图5"]},
                {"id": "S06", "duration": 9, "images": ["图1", "图3", "图4", "图5"]},
                {"id": "S07", "duration": 8, "images": ["图1", "图3", "图4", "图5"]},
                {"id": "S08", "duration": 8, "images": ["图1", "图3", "图4", "图5"]},
            ],
            "feed_units": [
                {"id": "封装单元 1/3", "duration": 22.0, "images": ["图1", "图2", "图5", "图3"]},
                {"id": "封装单元 2/3", "duration": 22.0, "images": ["图1", "图3", "图2", "图5", "图4"]},
                {"id": "封装单元 3/3", "duration": 16.0, "images": ["图1", "图3", "图4", "图5"]},
            ],
        }

    def test_build_groups_real_shape(self):
        spec = self._rich_spec()
        groups = build_groups(spec)

        self.assertEqual(len(groups), 3, "3 个封装稿 → 3 个 group")
        self.assertEqual([g["id"] for g in groups], ["封装单元 1/3", "封装单元 2/3", "封装单元 3/3"])

        # 权威映射：1/3=S01..S03、2/3=S04..S06、3/3=S07..S08。
        self.assertEqual(groups[0]["shots"], ["S01", "S02", "S03"])
        self.assertEqual(groups[1]["shots"], ["S04", "S05", "S06"])
        self.assertEqual(groups[2]["shots"], ["S07", "S08"])

        # 每组时长求和 == 封装稿 duration（22 / 22 / 16）。
        durations = {shot["id"]: float(shot["duration"]) for shot in spec["shots"]}
        unit_durations = {unit["id"]: float(unit["duration"]) for unit in spec["feed_units"]}
        for group in groups:
            total = sum(durations[s] for s in group["shots"])
            self.assertAlmostEqual(total, unit_durations[group["id"]], delta=1e-9)

        # 封装稿的图 = feed.images ∪ 成员分镜 images（保序，unit 先、成员分镜后）。
        self.assertEqual(groups[0]["assets"], ["图1", "图2", "图5", "图3"])
        self.assertIn("图4", groups[1]["assets"])
        self.assertNotIn("图6", groups[0]["assets"] + groups[1]["assets"] + groups[2]["assets"],
                         "未引用的资产不进任何封装稿")

    def test_build_groups_no_feed_units_single_group(self):
        spec = {
            "assets": [{"id": "图1", "prompt": "a"}, {"id": "图2", "prompt": "b"}],
            "shots": [{"id": "S01", "duration": 8, "images": ["图1"]}],
        }
        groups = build_groups(spec)
        self.assertEqual(len(groups), 1, "无 feed_units → 单组")
        group = groups[0]
        self.assertEqual(group["id"], "all")
        self.assertEqual(group["title"], "全片")
        self.assertEqual(group["shots"], ["S01"])
        self.assertEqual(group["assets"], ["图1", "图2"])

    def test_build_groups_empty_spec_no_raise(self):
        # 空 spec / None / 非 dict 都不抛错：空 dict 退化为单个空的「全片」组，其余退化为空列表。
        self.assertEqual(build_groups({}), [{"id": "all", "title": "全片", "shots": [], "assets": []}])
        self.assertEqual(build_groups(None), [])
        self.assertEqual(build_groups("not a spec"), [])

        # 有 feed_units 但无 shots：每组 shots 为空、assets 仍是 feed 自己的 images。
        spec = {"feed_units": [{"id": "封装单元 1/1", "duration": 10, "images": ["图1"]}]}
        groups = build_groups(spec)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["shots"], [])
        self.assertEqual(groups[0]["assets"], ["图1"])

    def test_build_groups_duration_mismatch_falls_back(self):
        # 打包结果组数 != feed_units 时退化为贪心 consecutive，仍不抛错、仍覆盖所有镜头。
        spec = self._rich_spec()
        spec["feed_units"] = [
            {"id": "封装单元 1/4", "duration": 11.0, "images": ["图1"]},
            {"id": "封装单元 2/4", "duration": 11.0, "images": ["图2"]},
            {"id": "封装单元 3/4", "duration": 11.0, "images": ["图3"]},
            {"id": "封装单元 4/4", "duration": 27.0, "images": ["图4"]},
        ]
        groups = build_groups(spec)
        self.assertEqual(len(groups), 4)
        self.assertEqual(sum(len(g["shots"]) for g in groups), 8, "所有镜头都被分到某组")

    def test_seed_skips_missing_ids_and_empty_lists(self):
        canvas = self._canvas()
        spec = {
            "script": "剧本",
            "assets": [{"prompt": "无id资产"}, {"id": "图1", "prompt": "资产一"}],
            "shots": [],
        }
        seed_from_spec(canvas, spec)  # 缺 id 的项跳过、空列表不抛错
        refs = {node["params"]["spec_ref"] for node in canvas["nodes"].values()}
        self.assertEqual(refs, {"script", "图1"})
        self.assertEqual(len(canvas["nodes"]), 2)

        # 没有 assets/shots 键也不抛错，只有 script 节点
        bare = self._canvas()
        seed_from_spec(bare, {"script": "只有剧本"})
        self.assertEqual(len(bare["nodes"]), 1)
        self.assertEqual(find_by_spec_ref(bare, "script")["text"], "只有剧本")
