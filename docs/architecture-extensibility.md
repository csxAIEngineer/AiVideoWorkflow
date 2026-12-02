# AiVideo 扩展性架构梳理（1→2→3→4）与钩子落地

> 分支 `feat/extensibility-and-hook`。原则：**新增可扩展层（additive）**，旧路径保持行为不变
> （1638 测试不回归），新能力（钩子）作为第一个走新层的样板；旧门逐步迁移。

## 背景：本轮 bug 的共同根因
风景片死锁 / RC1 分类缺口 / RC2 修不动 / 子码计数漂移 / 字符预算爆 / 样本漂移，
都是"内容层缺乏一等抽象"的症状：类型隐含假设、失败报告无统一契约、簿记手工、技能散文 monolith。

## P1 统一失败契约（extensibility.py（repo root 共享纯模块）: Failure / compose_repair_brief）
- 所有检查产出结构化 `Failure(owner, code, scope, message, fix_hint)`。
- `compose_repair_brief(failures)` 按 owner 分组组装修复简报，**机检+语义自动合并**，
  加检查即自动进入修复视野（杜绝 RC2 类"修不动"）。
- 旧 `(bool, str)` 门 API 保留；新检查走 Failure，修复简报优先用 composer。

## P2 内容类型注册表（extensibility.py（repo root 共享纯模块）: FILM_TYPES / UPLOAD_SUBJECTS）
- 片型（character / scenery / product / vo…）→ 骨架策略 + 门政策。
- 上传主体（person / animal / product / place…）→ 接线目标（角色/道具/场景）。
- 新类型 = 注册一条策略，不改提取器正则（杜绝风景片 / RC1 类死锁）。
- asset_skeleton / intake 的启发式改为查注册表（行为保持等价）。

## P3 子码单一来源（extensibility.py（repo root 共享纯模块）: SUBCODES + scripts/gen_subcode_registry.py）
- 子码权威清单 = Python `SUBCODES`（code→owner/desc）。
- 生成器把 `SUBCODE-Registry` markdown 块从 SUBCODES 渲染；check_package ㊾ 双向校验仍成立。
- 加子码 = 加一条 SUBCODES + 跑生成器，消除手工计数漂移。
- 字符预算按模块记账（capability 声明 budget），不再硬编码全局阈值。

## P4 能力模块注册表（extensibility.py（repo root 共享纯模块）: CAPABILITIES）
- 一个能力 = {reference 文档, subcodes, fixture 测试, mount 阶段, budget}。
- 校验器测试：每个能力的 reference/测试必须存在、subcode 必须在 SUBCODES。
- 总控 mount 由注册表驱动生成（渐进：先校验+清单，后生成散文行）。
- 钩子 = 第一个注册能力。

## 钩子能力（opening-hook-10s）
- reference: sd-script-engine/references/opening-hook-10s.md（类型库+0-3/3-7/7-10 三段+禁止项）。
- formal-script.md 增加机器可读 `钩子：<类型>：<一句>` 字段（SC01，≤10s）。
- 检查：结构机检（首场≤10s+钩子字段+类型在库）走 Failure+子码；质量靠语义审查维度。
- **opt-in**：由 lock/模板 `hook_required` 开启（广告/短剧新项目），legacy 默认 off → 不回归。
- 注册进 CAPABILITIES + SUBCODES + fixture 测试 + real-flow 案例。

## 迁移路径（渐进，不在本分支强推）
1. 新检查一律走 Failure+注册表（钩子样板）。
2. 旧门（script/asset/storyboard）逐个改产 Failure，修复简报切 composer。
3. 子码/预算全量切单一来源后，删除手工 Registry 维护。
4. mount 散文行改注册表生成。
