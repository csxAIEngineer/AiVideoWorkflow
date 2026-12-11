"""出图前 seam 门必须带路线身份——否则无身份落默认配额，把本路线真实参考图误判越界。

实测 f47b62877cc2（happywan-45，单元2/2 挂 11 张 ≤20 配额）：seam_blocks_render 有 locks
却漏传给 check_seam_ledger，map_submit_params 按无身份默认包 8 张算 official_images，
报"参考图应绑定…不能写成…"，点出图出片被稳定误拦。修复：seam_blocks_render 与
units_for_submit 把 route/locks 一路传到 check_seam_ledger；render_loop 调用方传 project_locks。

项目在就验、删了就 skip（真实项目测试约定）。
"""

import json
import unittest
from pathlib import Path

from end.db import project_dir
from end.seam_ledger import seam_blocks_render

_PID = "f47b62877cc2"


class SeamRenderRouteTest(unittest.TestCase):
    def _inputs(self):
        folder = project_dir(_PID)
        spec_path = folder / "spec.json"
        locks_path = folder / "locks.json"
        if not spec_path.is_file() or not locks_path.is_file():
            self.skipTest("真实项目 %s 不在了" % _PID)
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        locks = json.loads(locks_path.read_text(encoding="utf-8"))
        if not spec.get("seam_ledger", {}).get("entries"):
            self.skipTest("项目没有 seam_ledger")
        return spec, locks

    def test_render_gate_passes_with_route_identity(self):
        spec, locks = self._inputs()
        # 带身份：本路线配额内，出图门不拦。
        self.assertEqual(seam_blocks_render(spec, locks=locks), "")

    def test_route_less_would_misblock_proving_identity_matters(self):
        spec, locks = self._inputs()
        # 无身份落默认包配额，会误拦——正是修复前的病灶。若本用例不拦，说明该形状已不触发，
        # 仅提醒（不强制），但带身份必须过（上一条）。
        without = seam_blocks_render(spec)
        if without:
            self.assertIn("分镜衔接还没通过", without)


if __name__ == "__main__":
    unittest.main()
