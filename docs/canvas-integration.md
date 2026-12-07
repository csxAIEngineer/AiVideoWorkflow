# infinite-canvas 融合设计（canvas-integration）

状态：**已被取代**。Pro 改为独立仓库路线（fork infinite-canvas），见 [feed-to-pro-workflow.md](feed-to-pro-workflow.md)；本文仅保留作架构参考。
决策：**多租户产品用户可用**；**画布定位为专家视图，聊天仍是主入口**。
上游：https://github.com/basketikun/infinite-canvas （MIT，pin v1.0.0，本地研究克隆在 `research/infinite-canvas`）。

## 1. 原则

- End 仍是唯一权威后端：密钥、预算上限（B3）、gate policy、机检、幂等续查、ffmpeg 成片编排全部不动。
- 画布是 `spec.json` / `run_state.json` 的可视化投影 + 受控写回，不是第二套项目数据。
- 浏览器不直连任何模型渠道，不保存任何密钥。
- 不引入上游 CLI 本地服务（单用户、无鉴权，与本产品信任模型冲突）。
- 小程序端保持聊天流，不接画布（上游画布移动端未完善）。

## 2. 目标架构

```
浏览器
  front/ 聊天页（主入口，现有）
  canvas/ 画布 SPA（fork 的 workbench 构建产物，End 托管，session 鉴权）
     │ StorageAdapter  → End /rpc canvas.load / canvas.save
     │ ModelAdapter    → End /rpc（复用现有出图出片/单步重跑编排 → Agents image.* / video.* / audio.*）
     │ ChannelAdapter  → End /rpc canvas.channels（只读投影 config/video_catalog.json + config/qwen.json）
     │ NetworkAdapter  → 同源，无外部直连
     ▼
  End（现有）→ Agents → AI → Qwen / MiniMax / OmniRef / wan3
     │ spec.json ↔ 画布文档投影；run_state → 节点状态
     ▼
  ffmpeg 拼接 + 字幕烧录（不变）
```

## 3. Fork 范围

新增顶层目录 `canvas/`（fork 精简后的 pnpm monorepo，独立锁文件，不与 front/end/Agents/AI 互相 import；构建产物输出到 End 托管的静态目录）。

保留：
- `packages/workbench`（画布、页面、store、adapter 接口）
- `packages/shared`（画布 schema、applyOps 纯函数、工具定义）
- `packages/model-runtime`（仅保留媒体转换等纯逻辑；调用脚本执行器不再需要，模型执行在 End）
- `packages/plugin-sdk` + `plugins/director-desk`（P3 再启用）
- `apps/web` 壳（改造为唯一入口，注入 End 版 adapter）

删除/禁用：
- `apps/cli`、`apps/desktop`、`apps/proxy`、`packages/server`
- 赞助商 UI、渠道密钥编辑 UI、URL 导入凭据入口
- 插件市场在线安装（P3 前禁用，供应链风险）、WebDAV/对象存储设置
- 浏览器 localforage 业务存储实现（保留接口，实现换成 HTTP→End）
- 提示词库（可选保留，来源改为服务端代理）

许可纪律：保留上游 LICENSE、关于页原作者署名与前端标识（上游 README 对二开的要求）。

## 4. End 新增 RPC（草案）

| 方法 | 入参 | 出参 | 说明 |
|---|---|---|---|
| `canvas.load` | projectId | `{doc, revision}` | 读画布文档；无文档时由 spec 投影生成初始文档 |
| `canvas.save` | projectId, doc, baseRevision | `{revision}` | 整文档提交，最后保存生效；服务端 zod 等价校验（schemaVersion、节点类型白名单） |
| `canvas.channels` | — | 渠道/分组/模型只读列表 | 投影 video_catalog + qwen 配置；不含密钥与 Base URL |
| `canvas.generate` | projectId, nodeId, params | `{taskId}` | 收口到现有编排：预算/门策略/幂等键照旧；提交≠完成 |
| `canvas.task` | projectId, taskId | 状态/结果引用 | 对接 run_state 与现有远端任务号续查 |

存储：PG 表 `canvas_documents(user_id, project_id, schema_version, doc JSONB, revision, updated_at)`，主键 (user_id, project_id)。SQLite 模式同构落盘。画布文档与 spec 分开存，投影/写回时同步。

## 5. 文档投影契约（spec ↔ 画布）

| spec / 项目数据 | 画布节点 | 规则 |
|---|---|---|
| 分镜 shot | video 节点 | 确定性 ID `shot:<shot_id>`；prompt、duration、画幅进 metadata |
| 资产（角色/场景图） | image 节点 | ID `asset:<asset_id>` |
| 投喂稿/剧本文本 | text 节点 | ID `feed:<stage>` |
| `reference_image` 关系 | 连线 | 资产/首帧 → shot |
| run_state 步骤状态 | 节点 status | idle/loading/success/error 映射 |
| 成片 | video 节点 | ID `final:<revision>` |

- **幂等重投影**：内容字段以 spec 为准覆盖，位置/尺寸/用户布局以画布文档为准保留；spec 删除的 shot 对应节点标记删除。
- **写回规则**：画布可改 shot prompt、参考关系、时长建议 → `canvas.save` 后 End 校验并走现有 revise/repair 通道写 spec；**已锁定字段（赛道/画幅/画风/动作强度）在画布只读**，改动必须回聊天入口走锁定流程。
- 出图出片触发权仍在聊天/现有按钮；画布节点级"重试"对接现有单步重跑。

## 6. 生成链路

- 画布发起生成 → `canvas.generate` → End 现有编排（预算、gate、机检不绕过）→ Agents `image.submit` / `video.submit` → 轮询由 End 掌握（与现状一致）。
- 借鉴上游机制反哺 End：任务快照保存提交时参数与脚本/路由版本；连接指纹（渠道+密钥+路由哈希）防止换配置后冒领旧任务；刷新/重启凭远端任务号续查（现有能力，对齐语义）。
- 成片拼接、字幕烧录、交付仍由 End 本机编排，画布只展示结果节点。

## 7. 鉴权与托管

- 画布 SPA 与 front 同源，由 End 静态托管（如 `/canvas/`），复用现有 session（`end/auth.py`）；未登录跳转 login.html。
- 所有 canvas.* RPC 校验 session 与项目归属（user_id），拒绝跨用户读写。
- 上游"回环+同源"边界不适用本产品；多租户隔离完全由 End 承担。

## 8. 上游同步策略

- pin v1.0.0 tag；上游处于快速重构期（1.0 不兼容 0.x 数据），**不追 main**。
- 每季度评估一次上游 CHANGELOG，cherry-pick 画布交互修复与性能优化；schema 变更必须过投影契约评审。
- fork 内保留上游 LICENSE 与署名；我们的修改集中在 adapter 注入层与裁剪，尽量不侵入画布内核，降低合并成本。

## 9. 测试接入

- `scripts/run_tests.sh` 新增 `canvas-web` 层：构建产物冒烟 + adapter 契约测试（离线 mock End RPC）+ 投影幂等性测试（spec→doc→spec 往返）。
- 上游画布内核无测试，投影/写回/鉴权路径的测试由我们自建，列为合并闸门。
- Docker：新增 Node 22+ 多阶段构建（build canvas → 产物拷贝进 End 镜像），End 镜像本身不装 Node 运行时。

## 10. 里程碑

| 阶段 | 内容 | 验收 | 预估 |
|---|---|---|---|
| P0 | fork 精简 + 构建 + End 托管 + 登录打通 | 登录用户能打开空画布，未登录被拒 | ~1 周 |
| P1 | canvas.load/save + spec 只读投影 + run_state 状态映射 | 现有项目打开即见分镜画布，进度实时 | ~2 周 |
| P2 | 写回 spec + canvas.generate/task + 节点级重试 | 画布改 prompt→出图出片全链路闭环，预算/门策略生效 | ~2–3 周 |
| P3（可选） | director-desk 3D 预演插件、Agents 经 MCP 工具操作画布、提示词库 | 预演截帧成为 shot 参考图 | 另议 |

## 11. 风险清单

1. **第二技术栈维护成本**（React/TS/pnpm/Node 构建链）——最大长期成本；裁剪面越大成本越低，P0 严格按第 3 节执行。
2. 上游 volatile：schema/交互随时可能重构，靠 pin + 季度 cherry-pick + 投影契约测试兜底。
3. 双权威冲突：画布文档与 spec 不一致时以 spec 为准（投影幂等 + 写回校验），文档中明确"最后保存生效"仅适用于画布布局层。
4. 画布不是剪辑器：不承诺时间线/剪辑能力，成片始终在 End。
5. 多租户隔离是新写的代码（上游无此能力），鉴权与项目归属校验必须进测试闸门。
