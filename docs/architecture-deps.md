# 分层依赖方向（R0 冻结，AR-01）

**目标方向：`end → Agents → AI`，单向。** 跨层共享的纯函数模块放仓库根级
（`locks.py`、`json_object.py`、`storyboard_contract.py`、`product_names.py` 等），
三层均可直接 import，不算跨层边。

## 现状（2026-11-27 冻结基线）

`tests/import_baseline.json` 冻结了 **27 条包级跨层边**（对应约 130 处函数内
延迟 import；扫描器 `tests/import_edges.py`，契约测试 `tests/test_import_contract.py`）：

| 方向 | 边数 | 性质 |
|---|---|---|
| end → Agents | 8 | 反向（end 进程内调 Agents worker 逻辑） |
| end → AI | 5 | 反向（revise/script_repair/render_loop 等进程内调 AI） |
| Agents → end | 6 | 反向（seam/script/script_skeleton/feed.debug 顶层 import end） |
| Agents → AI | 5 | **符合目标方向** |
| AI → Agents | 3 | 反向（api.py、suite_graph.py） |
| AI → end | 0 | 干净 |

## 规则

1. **基线只减不增**：任何新增跨层边使 `test_import_contract` 红。模块在
   同层内拆分/移动（批次 4）不产生新边——源按顶层层名归一。
2. 确需变更依赖时，先评审，再 `python scripts/scan_import_edges.py` 重生成
   基线并在提交信息说明理由。
3. 解环路线（报告 R6/R7，批次 5+）：
   - `stage_runner → server.remember` 改注入式 `status_writer`；
   - `rerun/retouch/revise/script_opinion/script_revision` 对 `submit_agent_task`
     的反调改任务队列接口注入；
   - 模型调用统一走 `ai_client` JSON-RPC，或正式承认 in-process 并删除
     `end/ai_client.py` 头部的虚假进程隔离声明；
   - `AI → Agents` 反调上移到 `Agents.api` 层。
4. 每完成一步解环，重生成基线（边数应下降），契约测试持续钉住。

## 拆分纪律（批次 4 执行中）

- 先冻结（本文件 + 契约测试），再抽纯函数，后动状态。
- 旧模块保留 re-export 门面：`tests/` 中 326 处 `patch("end.…")` 目标不变。
- 每步全量 pytest 全绿后才进入下一步。