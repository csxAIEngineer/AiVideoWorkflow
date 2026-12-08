# Pro 结果自动回传（pro-result-return，回程 hook）

状态：**已实施**（含评审修复）。部署前提：End 与 Pro 必须同机（回环判定）；`AIVIDEO_INTROSPECT_TOKEN` 现同时授权内省与回传写入，爆炸半径变大，运维按密钥管理。账户已共享（feat/shared-auth），本功能补上 **Pro → Basic 的自动回程**：Pro 里对投喂稿单元/资产出图出片成功后，自动写回 Basic 对应项目，Basic 流水线视同自己生成的（落盘即跳过、可拼接出片）。

## 0. 原则
- **自动但显形**：feed 来源节点生成成功即回传，toast 提示"已回传 ReyvAI"；失败不阻断生成，仅警告。可用 env `AIVIDEO_PRO_AUTO_RETURN=0` 全局关。
- **命名与状态权威在 End**：Pro 只送字节+意图（哪个项目、哪个单元/资产），落盘文件名、run_state 更新全由 End 按现有规则算。
- **信任边界复用**：服务端到服务端 = 回环 + `X-Introspect-Token`（与内省同一密钥），不存用户 cookie、不开无鉴权路由。

## 1. 契约

### End 新端点 `POST /pro/result`（http_transport，回环+token 校验）
```
body(JSON): { user_id, project_id, kind: "video"|"image",
              unit_index?: int,        // kind=video：封装单元序号（1 起）
              asset_id?: str,          // kind=image：资产 id（如 图1）
              media_base64: str, mime: str }
```
- video：按 render 命名规则定位 clip（单元 index → 同序号分镜 id → `outputs/clips/<step_id>.mp4`，复用 seam_ledger/render 现成函数）；写盘（原子替换）；run_state 对应 step 置 done/已有则更新；返回 `{ok, path}`。
- image：经现有图片存储通道落盘 `outputs/images/<asset_id>.png`（通道强转 png，扩展名恒为 .png）（幂等覆盖）；返回 `{ok, path}`。
- 校验：project_id 合法、项目存在且非墓碑、unit_index 在封装单元数范围内、asset_id 在 spec.assets 中；不符 400。
- 归属：PG 启用时 owner 必须与 user_id 一致，无归属记录的老行拒绝（fail-closed，对齐账户设计 D3）；未启用账户后端为单机形态放行。
- 日志：记 `[pro-result] user project kind path`，不含媒体内容。

### Pro server 新端点 `POST /api/feed/return`（走内省，req.userId 已知）
```
body: { endProjectId, kind, unitIndex?, assetId?, storageKey }
```
- 从本人工作区 assets 读 storageKey 对应文件 → base64 → POST End `/pro/result`（带 token、user_id=req.userId）。
- 结果缓存幂等：按 (user,project,kind,target,storageKey) 五元组、10 分钟 TTL、上限 500 条；面板手动补传带 force 跳过缓存强制重传。
- 体积预检：读文件前 stat，超过 `CANVAS_RETURN_MAX_MEDIA_BYTES`（默认 64MiB，对齐 End RPC 闸的 base64 余量）返回 413 不读不发；对 End 的 fetch 带 120s 超时。
- End 不可达/非 2xx：502 透传错误码，不重试（由用户重新生成触发）。

### Pro client hook（packages/workbench/src/lib/canvas/feed-return.ts）
- 触发点：结果成功落节点之后——
  - 视频：feed 单元节点（metadata.feed）出片 apply 成功（use-node-generation applyGeneratedVideo 路径与 feed-runner 顺序生成）。
  - 图片：资产节点（id `asset:<图N>` 且 metadata 带 feed 资产标记）生图成功。
- 动作：调 `/api/feed/return`；成功 toast「已回传 ReyvAI（<path>）」；失败 toast warning「回传失败：<原因>，可在生成计划面板重试」。
- 手动补传：生成计划面板每行加「回传」按钮（对已 success 节点）。
- 开关：读 Pro server `/config` 新增 `autoReturn`（env AIVIDEO_PRO_AUTO_RETURN，默认 on）。

## 2. 实施落点
- AiVideo：end/http_transport.py（路由+校验+落盘+run_state）、复用 end/render 命名与 image store；tests/test_pro_result.py（token/归属/越界/落盘/run_state/幂等）。
- Pro：packages/server（/api/feed/return + /config autoReturn）、packages/workbench（feed-return.ts + hook 接线 + 面板按钮）、shared 契约类型；测试：server 路由单测（mock End）、feed-return 纯逻辑单测。
- 端到端（离线）：用 Pro 工作区**已有的 U1 成片**（storageKey file:…）curl 走 Pro `/api/feed/return` → 断言 Basic 项目 `outputs/clips/<S01>.mp4` 出现且 run_state 更新；图片同理用现有资产图。不产生任何模型调用。

## 3. 验收
1. Pro 画布对投喂稿单元出片成功 → 自动回传 toast → Basic 项目页该步骤显示已完成、拼接可直接用。
2. 生成计划面板手动「回传」可用；重复回传幂等。
3. End 离线时生成不受影响，仅回传 warning。
4. `AIVIDEO_PRO_AUTO_RETURN=0` 后不再自动回传。
5. 非 feed 节点（普通画布图）永不触发回传。

## 4. 边界
- Basic 侧不校验"这帧画面质量"，落盘即信任（与人工上传替换同权）。
- 回传只写 outputs/run_state，不改 spec 提示词。
- 多租户：user_id 贯穿，跨用户回传被 403。
