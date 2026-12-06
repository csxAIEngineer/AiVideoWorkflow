# Basic / Pro —— Agent 工作流、验收标准与测试用例

配套：`docs/basic-pro-architecture.md`（架构方案）。
基线：全绿（backend 1898 passed / 1 skipped、mini-e2e 77、RPC manifest 47 methods、import 边 27）。

---

## 1. Agent Teams 工作流

### 1.1 角色

| 角色 | 模型 | 职责 |
|---|---|---|
| `lead`（我） | — | 架构拍板、拆分任务、**验收 + 跑全量测试**、合并冲突裁决 |
| `arch-tier` | deepseek-v4-pro | tier 收敛点 + RPC 门控 + manifest（`end/server.py` 唯一 owner） |
| `basic-path` | deepseek-v4-pro | Basic：成本上限 + 前端驱动测试（`end/gate_policy.py` 唯一 owner） |
| `pro-canvas` | qwen4-max | 节点图纯模块（`end/canvas.py`，新文件） |
| `pro-authority` | deepseek-v4-pro | 确认版本 + 剧情权 + 归属路由（`end/script_authority.py` + `end/stage_runner.py`） |
| `integration` | deepseek-v4-pro | 把 canvas/script_authority 注册进 RPC，tier 门控，重生成 manifest |
| `pro-ui` | qwen4-max | Pro 画布检查器 + Basic 一句话框（`front/`） |
| `docs-guardian` | deepseek-flash | 文档回填 + 过期表述更正（`docs/`） |

### 1.2 波次与写域（同一波次内写域必须互斥）

| 波次 | Agent | 写域 | 依赖 |
|---|---|---|---|
| **W1** | `arch-tier` | `end/tier.py`(新)、`config/tier_capabilities.json`(新)、`end/server.py`、`front/methods.js`(生成)、`tests/test_tier_capabilities.py`(新)、`tests/test_kernel_purity.py`(新) | — |
| **W1** | `basic-path` | `end/gate_policy.py`、`config/gate_policy.json`、`tests/test_fast_budget_ceiling.py`(新)、`tests/test_fast_driver.js`(新) | — |
| **W1** | `pro-canvas` | `end/canvas.py`(新)、`tests/test_canvas_nodes.py`(新) | — |
| **W2** | `pro-authority` | `end/script_authority.py`(新)、`end/stage_runner.py`、`tests/test_script_authority.py`(新) | W1 `arch-tier` |
| **W2** | `integration` | `end/server.py`、`front/methods.js`(生成)、`tests/test_tier_rpc_gate.py`(新) | W1 全部 + W2 `pro-authority` |
| **W3** | `pro-ui` | `front/app.js`、`front/styles.css`、`front/index.html` | W2 `integration` |
| **W3** | `docs-guardian` | `docs/*.md` | 全部 |

**互斥说明（重要）**：
- `end/server.py` 只有 `arch-tier`（W1）和 `integration`（W2）碰，且**不同波次**，天然串行。
- `end/gate_policy.py` 只有 `basic-path` 碰。
- `end/stage_runner.py` 只有 `pro-authority` 碰。
- `end/canvas.py` / `end/script_authority.py` 是**新文件**，各自唯一 owner，无冲突。

### 1.3 每个 Agent 的硬约束（写进 prompt）

1. **additive 优先**：老路径行为不变，既有 1898 个测试一个都不许红。
2. 不许改 `tests/import_baseline.json`、不许改 `pytest.ini`、不许跳过/删除既有测试。
3. 不许手改 `front/methods.js`，必须 `python scripts/gen_rpc_manifest.py` 生成。
4. 不许注册没有实现、或没有测试的 RPC / 能力。
5. 不许在内核模块里 `import` tier 或读 `project["mode"]`。
6. 每步跑定向测试；交付时贴出**实际命令与输出**，不贴「应该能过」。
7. 遇到既有测试与设计冲突：**停下来报告**，不许改测试迁就实现。

---

## 2. 验收标准（我逐条机检）

### T 组 —— tier 架构

| ID | 标准 | 机检 |
|---|---|---|
| T1 | `end/tier.py` 提供 `BASIC/PRO`、`tier_of`、`capabilities`、`allows`、`require`；BASIC=`"fast"`、PRO=`"refine"` | `tests/test_tier_capabilities.py` |
| T2 | 能力表是数据文件，解释器无 `if tier == "pro"` 式硬编码分支 | 同上 + 代码审查 |
| T3 | **未知能力 → False**（fail-closed）；Basic 拿不到任何 Pro 能力 | `test_unknown_capability_denied`、`test_basic_has_no_pro_capabilities` |
| T4 | **内核不读 tier**：内核模块读到 mode/tier 即异常 | `tests/test_kernel_purity.py` |
| T5 | `METHODS` 42 个既有条目**名字与参数不变**，且 `METHODS` 保持恰好 5 键；`front/methods.js` 保持 4 字段（**不给条目加按 tier 的字段**） | `tests/test_rpc_contract.py`（既有，零改动）+ manifest 一致 |
| T5b | RPC 门控单一真源 `gated_rpcs()`；Pro 命名空间方法必须全部登记（fail-closed at CI） | `test_gated_rpcs_are_pro_only`、`test_no_pro_namespace_method_ungated` |
| T6 | `normalize_mode` 行为不变（只有 `"fast"` 是 fast，`None`/未知 → refine） | `tests/test_gate_policy.py`（既有，不许红） |

### B 组 —— Basic

| ID | 标准 | 机检 |
|---|---|---|
| B1 | 一句话可达：create(fast)+brief → 零人工 → `has_video` | `tests/test_fast_real_flow.py`（Case1–6 + `NoSilentStopTest`，快出零 `wait_human` 端到端；原独立 `test_basic_one_sentence.py` 未单列，其「零人工端到端」口径由此回归覆盖） |
| B2 | 停点全覆盖、出口有界（I1/I2 继承） | `tests/test_gate_policy.py`（既有全绿） |
| B3 | **项目级推进次数上限**：累计派发次数 ≥ 60 → `{"error": true}` 有界错误卡（数据在 config） | `tests/test_fast_budget_ceiling.py` |
| B4 | Basic 调 `canvas.*`/`script_authority.*` 被**语义拒绝**（非 -32601） | `tests/test_tier_rpc_gate.py` |
| B5 | 不静默停（paused/写稿卡死/未知态） | `tests/test_gate_policy.py`（既有） |
| B6 | 完整性底线不放宽 | `tests/test_asset_slot_fill.py` 等（既有） |

### P 组 —— Pro

| ID | 标准 | 机检 |
|---|---|---|
| P1 | 确认版本对象 `{hash, version, source, at}`；正文变即失效 | `tests/test_script_authority.py` |
| P2 | 下游落盘带 `script_version`；不符不标最新 | 同上 |
| P3 | 剧情权结构规则命中 → 退回剧本门 + 差异报告 | 同上（含「抓不住语义」的诚实用例） |
| P4 | 节点 id 稳定 + `patch` 幂等 + 谱系可追 | `tests/test_canvas_nodes.py` |
| P5 | 定向编辑只重跑受影响步骤，未点名工件 revision 不变 | 同上 |
| P6 | 归属路由：`Failure.owner` → 阶段；分不出 → 停门标「未分类」 | `tests/test_script_authority.py` |
| P7 | `revert` 还原到 before | `tests/test_canvas_nodes.py` |
| P8 | 改一节点不得改别的节点的意义 | `tests/test_script_authority.py` |

### R 组 —— 回归（红线）

| ID | 标准 |
|---|---|
| R1 | `scripts/run_tests.sh` 全绿；backend 用例数 **≥ 1898**，不允许靠删测试变绿 |
| R2 | `import` 跨层边 **≤ 27**（只减不增） |
| R3 | `gen_rpc_manifest.py --check` 绿 |
| R4 | mini-e2e 77 项全 PASS（小程序快出不受影响） |
| R5 | `git diff` 里没有 `.skip` / `xfail` / 删除断言 |

---

## 3. 测试用例（实施时照此落地）

### 3.1 T3 / B4 —— 能力门控（`tests/test_tier_capabilities.py`）

```python
"""Basic 是 Pro 的能力子集；未知能力 fail-closed（架构 §2）。"""
import unittest
from end import tier


class TierCapabilityTest(unittest.TestCase):
    def test_wire_values_unchanged(self):
        # 不许重命名 wire 值：42 RPC / 小程序 autopilot 依赖它。
        self.assertEqual(tier.BASIC, "fast")
        self.assertEqual(tier.PRO, "refine")

    def test_basic_is_subset_of_pro(self):
        self.assertTrue(tier.capabilities(tier.BASIC) <= tier.capabilities(tier.PRO))

    def test_basic_has_no_pro_capabilities(self):
        for cap in ("canvas.patch", "canvas.get", "canvas.revert",
                    "script_authority.get", "script_authority.escalate"):
            self.assertFalse(tier.allows(tier.BASIC, cap), cap)
            self.assertTrue(tier.allows(tier.PRO, cap), cap)

    def test_unknown_capability_denied(self):
        # fail-closed：拼错的能力名不能因为「没找到」变成放行。
        self.assertFalse(tier.allows(tier.PRO, "canvas.nonexistent"))
        self.assertFalse(tier.allows(tier.BASIC, ""))

    def test_unknown_mode_is_pro(self):
        # 与 gate_policy.normalize_mode 同口径：未知/None → refine（安全默认）。
        self.assertEqual(tier.tier_of({"mode": None}), tier.PRO)
        self.assertEqual(tier.tier_of({}), tier.PRO)
        self.assertEqual(tier.tier_of({"mode": "FAST"}), tier.BASIC)

    def test_capability_table_is_data(self):
        import json, pathlib
        path = pathlib.Path("config/tier_capabilities.json")
        self.assertTrue(path.is_file())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {tier.BASIC, tier.PRO})
```

### 3.2 T4 —— 内核纯度（`tests/test_kernel_purity.py`）

```python
"""内核不读 tier/mode。先例：tests/test_asset_slot_fill.py:261。"""
import unittest
from end import gate_policy as g


class PoisonedProject(dict):
    """读 mode/tier 即抛：内核若真的读，测试会红而不是静默通过。"""
    def __getitem__(self, key):
        if key in ("mode", "tier"):
            raise AssertionError("内核不许读 %r" % key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key in ("mode", "tier"):
            raise AssertionError("内核不许读 %r" % key)
        return super().get(key, default)


class KernelPurityTest(unittest.TestCase):
    def test_noop_accounting_ignores_tier(self):
        from end import stage_gates
        # 槽位补全 / no-op 分账是 mode-agnostic 底座，两模式行为必须一致。
        self.assertTrue(callable(stage_gates.auto_gate_action))

    def test_gate_policy_table_read_is_not_kernel(self):
        # 策略层【允许】读 mode；这条是反面锚点，防止有人把 tier 判断下沉到内核。
        self.assertEqual(g.normalize_mode("fast"), "fast")
```

> 实施补充：对内核纯函数逐个用 `PoisonedProject` 喂入；只对**纯函数/无副作用入口**做，避免为了测试改造生产签名。

### 3.3 B3 —— 项目级成本上限（`tests/test_fast_budget_ceiling.py`）

```python
"""Basic 是无人值守产品：必须有项目级天花板（架构 §3 B3）。"""
import unittest
from end import gate_policy as g


class ProjectBudgetCeilingTest(unittest.TestCase):
    def test_total_model_calls_bounded(self):
        # 逐行刷预算的病态项目：跨 5 个不同停点各花满预算 → 仍必须收敛到有界错误。
        ...

    def test_ceiling_error_is_sticky_not_flickering(self):
        # 超限后同 sig 重复 decide 不重复报错（沿用 I5）。
        ...

    def test_user_pause_never_counts_or_autoresumes(self):
        # 用户手动暂停不计预算、也不被自动恢复（I8）。
        ...
```

### 3.4 B1 —— 一句话直达（并入 `tests/test_fast_real_flow.py`）

> 实施落点：未单列 `test_basic_one_sentence.py`；「零人工端到端」由 `tests/test_fast_real_flow.py`
> 的 `FlowCase.assertNotHuman`（快出全程 `wait_human` 为假）与 `NoSilentStopTest`（每个录制停点都有命中行、
> 未知 status 也不静默）覆盖。下列是设计时的用例意图，保留作验收口径。

```python
"""create(fast)+brief → 零人工 → has_video（全部录制视图，离线）。"""
import unittest


class OneSentenceToVideoTest(unittest.TestCase):
    def test_no_human_input_needed(self):
        # 驱动 decide 循环直到 has_video；断言全程 wait_human 次数 == 0。
        ...

    def test_every_stop_has_rule(self):
        # 基线 NoSilentStopTest 的 Basic 版：任何停点都有命中行。
        ...

    def test_error_before_video_is_bounded(self):
        # 不允许无限重试；预算尽 → error 卡。
        ...
```

### 3.5 P1/P2/P3 —— 确认版本与剧情权（`tests/test_script_authority.py`）

```python
"""Pro P0：确认版本 + 结构化的剧情权规则（不做语义裁判）。"""
import unittest


class ConfirmVersionTest(unittest.TestCase):
    def test_confirm_records_hash_version_source_time(self):
        ...

    def test_text_change_invalidates_until_reconfirm(self):
        ...

    def test_downstream_carries_version_and_mismatch_is_not_current(self):
        ...


class NarrativeAuthorityTest(unittest.TestCase):
    def test_downstream_cannot_write_script(self):
        ...

    def test_quoted_dialogue_removed_is_flagged(self):
        ...

    def test_character_name_added_or_removed_is_flagged(self):
        ...

    def test_semantic_rewrite_is_NOT_detected_HONEST_BOUNDARY(self):
        # 诚实边界：动机改写但句子保留 → 规则抓不住，必须返回通过。
        # 这条测试的作用是【禁止】把结构规则宣传成语义保证。
        ...


class OwnershipRoutingTest(unittest.TestCase):
    def test_failure_owner_routes_to_right_stage(self):
        ...

    def test_unclassified_stops_at_gate_not_in_place_rewrite(self):
        ...
```

### 3.6 P4/P5/P7 —— 节点图（`tests/test_canvas_nodes.py`）

```python
"""Pro 可寻址工件模型：无限画布的地基。"""
import unittest


class NodeGraphTest(unittest.TestCase):
    def test_node_ids_are_stable_across_reads(self):
        ...

    def test_patch_is_idempotent(self):
        # 同样 patch 两次 → revision 只前进一次（或第二次 no-op），不重复计费。
        ...

    def test_node_carries_provenance(self):
        # 谁的、依据哪版输入、哪个模型。
        ...


class DirtySetTest(unittest.TestCase):
    def test_patching_one_shot_reruns_only_its_steps(self):
        ...

    def test_unaddressed_artifacts_keep_revision(self):
        # 未点名工件 revision 不变（P5 的核心断言）。
        ...


class RevertTest(unittest.TestCase):
    def test_revert_restores_before_snapshot(self):
        ...
```

### 3.7 B4/T5 —— RPC 门控（`tests/test_tier_rpc_gate.py`）

```python
"""tier 门控在统一路由处拦一次，不在每个 handler 里手写。"""
import unittest


class TierRpcGateTest(unittest.TestCase):
    def test_basic_calling_pro_rpc_is_denied_semantically(self):
        # 不是 -32601（那是「接口不存在」，会误导客户端），而是明确的 tier 拒绝。
        ...

    def test_pro_calling_pro_rpc_is_allowed(self):
        ...

    def test_all_legacy_methods_default_to_basic(self):
        # 42 个既有方法不能被新门控误伤。
        ...
```

---

## 4. 我的验收动作（不接受「应该能过」）

1. 每个 Agent 交付后：读 `git diff`，逐条对 §2 的 ID 找『代码落点 + 测试落点』。
2. 独立跑：`scripts/run_tests.sh`（全量，约 8 分钟）+ `scripts/run_tests.sh --list` 核对用例数不降。
3. 反例攻击：空 brief、超长 brief、损坏 `run_state.json`、`folder=None`、未知 status、重复 patch、并发 patch。
4. 红/绿对照：把新测试的关键断言临时改错，确认测试真的会红（防「永远绿」的假测试）。
5. 汇总验收表：T1–T6 / B1–B6 / P1–P8 / R1–R5 逐条给「通过 / 不通过 + 证据」。
