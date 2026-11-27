"""SK-02 守护：归档文件不得被任何路由组合挂载，运行时读取方文件必须留在活体套件。

可达集口径与 AI/skills/_archive/README.md 一致：resolve_files 全组合
（6阶段×4赛道×4动作档×3模型×4来源×2预演）+ suite_files 静态任务清单。
"""

import itertools
import unittest
from pathlib import Path

from AI.skills.registry import SUITE, _slice_module, suite_files

ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "AI" / "skills"
ARCHIVE = SKILLS / "_archive"


def _routed_union():
    slice_mod = _slice_module()
    union = set()
    for stage, track, combat, model, source, previs in itertools.product(
        ["P0", "P1", "P2", "P3", "P4", "P5"],
        ["1", "2", "3", "4"],
        ["none", "R1", "R2", "R3"],
        ["2.5", "2.0", "h3"],
        ["1", "2", "3", "4"],
        [False, True],
    ):
        union.update(slice_mod.resolve_files(
            stage, track=track, combat=combat, model=model, source=source, previs=previs))
    for task in ("lock", "script", "board", "route"):
        union.update(suite_files(task, "任务：x"))
    return union


class SkillArchiveGuardTest(unittest.TestCase):
    def test_every_routed_original_exists_and_none_is_archived(self):
        for rel in sorted(_routed_union()):
            if rel.startswith("host/"):
                path = SKILLS / "short-drama-director" / "host" / rel[len("host/"):]
            else:
                path = SUITE / rel
            self.assertTrue(path.is_file(), "路由原文缺失：%s" % rel)
            self.assertNotIn("_archive", path.parts, "路由指向归档文件：%s" % rel)

    def test_live_readers_keep_their_files_outside_the_archive(self):
        # locks._catalog_cards 运行时读取画风卡目录；locks._recommend_module 加载推荐引擎。
        catalog = SUITE / "short-drama-director/references/style-bible/director-style-catalog-74.md"
        recommend = SUITE / "short-drama-director/scripts/style-lock-recommend.py"
        self.assertTrue(catalog.is_file())
        self.assertTrue(recommend.is_file())
        # 测试钉住的备份不得移入归档。
        backup = SKILLS / "_backups/sd-script-engine/source-registration.md"
        self.assertTrue(backup.is_file())

    def test_archive_keeps_the_original_structure(self):
        self.assertTrue(ARCHIVE.is_dir())
        archived = [p for p in ARCHIVE.rglob("*.md") if p.name != "README.md"]
        self.assertTrue(archived, "归档目录不应为空")
        for path in archived:
            rel = path.relative_to(ARCHIVE)
            self.assertFalse((SKILLS / rel).exists(), "归档文件仍留在活体套件：%s" % rel)


if __name__ == "__main__":
    unittest.main()
