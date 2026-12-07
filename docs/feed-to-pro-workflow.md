# 投喂稿 → Pro 画布工作流（feed-to-pro-workflow）

状态：**P1–P3 与 P4 直连握手已实施**（AiVideo `feat/feed-package`、Pro `feat/feed-workflow`）；P4 回流包未实施；浏览器交互留待人工验收（Pro pending-test.mdx）。
精修握手：AiVideo 画布页「精修」按钮（投喂稿完成后显示）→ feed.package 建包 → 打开 Pro `/canvas?feedPackage=&feedProject=&feedTitle=`；Pro 凭本机 cookie 拉包走现有导入/merge；包路由仅对白名单 Pro origin（`AIVIDEO_PRO_ORIGIN`，默认 http://127.0.0.1:3000）开带凭据 CORS；Pro 地址由 `AIVIDEO_PRO_URL` 经 config.get 下发。提交：AiVideo 516fe34；Pro 5e8c636 及测试提交。
实施记录：AiVideo db2fac6/3b75d4a/2bd478b/f526e5e；Pro 2cda621/93dfc16/8c28133/aee95e6/0b50bf4/640d81b/a67bf4b/c950a1a。
验收：AiVideo feed 测试 17 过 + backend 层 1851 过；Pro feed 测试 14 过 + workbench 全量 233 过 + web build 过；真实项目 0343d06cb946 导出→导入端到端往返断言全过（11 资产/2 单元/场景组/seam 边/参考边序一致/无付费提交）。
遗留 minor（后续处理）：AiVideo CI 机械化全量 schema 校验（需 jsonschema 依赖）；merge 取消后媒体孤儿清理；下载 URL 新鲜度绑定；画布内导入菜单/拖入 zip（设计可选项）；导出器字段头正则与 seam_ledger 部分重叠需同步演进。
前提：Pro 为独立仓库（infinite-canvas fork，`/Users/shaneson/AiVideo-Pro`）；两仓库**只共享数据契约，不共享代码**。
触发：AiVideo 某项目投喂稿完成（feed 阶段过机检、`prompts_ready`）后，用户可把该稿件的**全部素材关系**（资产图、剧情、分镜、衔接）导入 Pro，在画布中生成一个可执行的工作流。

## 1. 现有数据盘点（AiVideo 侧，已核实）

以 `data/web_projects/0343d06cb946` 为样本：

| 来源 | 内容 | 关键字段 |
|---|---|---|
| `spec.json` | 标题、剧本、资产、分镜 | `script`（markdown，场景头 `EP001-SC01`）；`assets[]:{id:"图1", title, prompt, subject_kind, references[], depends_on, view}`；`shots[]:{id:"S01", duration, prompt, images[资产id], dialogue, narration}` |
| `_内部_/feed.md` | **封装单元**（H3 提交单位，≤30s） | 每单元：duration、资产列表、总体描述、参考素材引用、分镜子镜头（带时间码）、台词、画外音、钩子、音效/BGM、风格/情绪、负向清单 |
| `_内部_/分镜衔接.json` | seam_ledger | 每单元：`prev_id`、`video_mode`(reference/first_frame…)、`first_frame_source`、`end_image`、`scene_relation`、`action_continuous`、`plot_continuous`、景别/机位变化、transition |
| `locks.json` / `intake.json` | 锁定项 | 画幅、画风、赛道、动作强度 |
| `outputs/` | 已生成媒体 | `images/`、`clips/`、`joined.mp4`、`字幕.ass` |
| `run_state.json` | 进度 | phase/steps，用于判定"投喂稿完成" |

**粒度决策**：生成单位 = 封装单元（与 AiVideo 出片一致），不是 spec 的 S01 子镜头。子镜头默认折叠进单元节点 metadata，可用命令展开为文本节点。

## 2. 数据契约：feed-package（唯一跨仓库共享物）

ZIP 包，manifest 为 JSON Schema `aivideo-feed-package/1`（schema 文件两仓库各存一份拷贝，视为数据）：

```text
feed-package.zip
  manifest.json
  media/assets/<id>.png        # 资产已生成图（可选）
  media/units/<id>.mp4         # 单元已生成 clip（可选，导出时勾选）
  media/final.mp4              # 成片（可选）
  media/subtitles.ass          # 字幕（可选）
```

manifest 结构（示例取自真实项目，节选）：

```jsonc
{
  "schema": "aivideo-feed-package", "version": 1,
  "project": { "id": "0343d06cb946", "title": "第001集｜…", "exportedAt": "…" },
  "locks": { "aspect": "16:9", "style": "次世代国漫3D半写实…", "track": "…", "readonly": true },
  "script": { "scenes": [{ "id": "SC01", "heading": "EP001-SC01 内景·深夜房间·夜", "text": "…" }] },
  "assets": [{ "id": "图1", "title": "林萧（角色）", "kind": "character",
               "prompt": "#### 图1 · …", "references": [], "depends_on": "",
               "media": { "file": "media/assets/图1.png", "width": 1024, "height": 1024 } }],
  "shots": [{ "id": "S01", "unitId": "U1", "timecode": "00:00.000-00:05.000",
              "duration": 5, "prompt": "…全景，固定机位微俯拍", "images": ["图1","图2"],
              "dialogue": "…", "narration": "无" }],
  "units": [{ "id": "U1", "index": 1, "duration": 30,
              "summary": "唐代长安贡院考场内…", "style": "…", "negative": "不要字幕、不要水印…",
              "sfx": "心跳加速声…", "hook": "冲突前置…",
              "dialogue": ["林萧（OS）：…"], "narration": ["系统提示音（VO）：…"],
              "assetIds": ["图1","图2","图3","图7","图4"], "shotIds": ["S01","S02"],
              "sceneId": "SC01",
              "media": null, "status": "pending" }],
  "seams": [{ "from": "", "to": "U1", "videoMode": "reference", "firstFrameSource": "none",
              "endImage": "", "sceneRelation": "opening",
              "actionContinuous": false, "plotContinuous": false, "transition": "" },
            { "from": "U1", "to": "U2", "videoMode": "first_frame", "firstFrameSource": "U1.end", "…": "…" }],
  "outputs": { "final": null, "subtitles": null }
}
```

规则：
- ID 原样保留（`图1`/`S01`/`U1`/`SC01`），Pro 侧节点 ID 加前缀防冲突。
- `media` 为 null 表示尚未生成；导入后节点 status=idle。
- 包不含任何密钥、渠道配置；locks 只读。
- 导出可选媒体范围：`images-only`（默认，包小）/ `with-clips` / `full`。

## 3. AiVideo 侧：导出器（新增，纯数据序列化）

- 新模块 `end/feed_package.py`：从 spec + feed.md（复用 `end/stages/feed_format.py` 的解析）+ 分镜衔接.json + locks + outputs 组装 manifest；媒体按勾选拷贝进 zip。**不引入 Pro 任何代码**。
- 新 RPC `feed.package(projectId, mediaScope)` → 返回 zip 路径/下载流。
- 触发与入口：feed 阶段过机检后（现有 gate 判定），项目页/看板出现按钮「导出投喂稿包」与「在 Pro 画布打开」（后者 = 下载 zip + 提示去 Pro 导入；P4 再做免下载直连）。
- 校验：manifest 过 JSON Schema；单元资产引用必须存在于 assets；seams 必须构成链（允许分支留待后续）。

## 4. Pro 侧：导入器 → 画布工作流

落点（fork 内新增，不动画布内核）：
- `packages/shared/src/feed-package.ts`：zod schema（与 JSON Schema 同源维护）。
- `packages/workbench/src/lib/canvas/feed-import.ts`：manifest → 一批 `applyOps`（现有事务通道），媒体走现有 uploadImage/媒体存储。
- 入口：画布库页「从投喂稿新建」按钮 + 画布内导入菜单；拖入 zip 亦可。

### 4.1 节点映射

| manifest | 节点 ID | 类型 | 内容 |
|---|---|---|---|
| assets[] | `asset:图1` | image | 资产 prompt、kind、subject 进 metadata；有 media 则落 storageKey，否则 idle 占位 |
| script.scenes[] | `scene:SC01` | text | 场景头 + 剧本文本 |
| units[] | `unit:U1` | video | **喂给视频模型的完整 prompt** = 总体描述+分镜子镜头+台词+画外音+风格+负向（按 feed.md 原顺序拼装）；duration、画幅（locks）、seamIn 信息进 metadata；shotIds 折叠存 metadata |
| shots[]（展开命令可选） | `shot:S01` | text | 子镜头 prompt + 时间码 |
| outputs.final | `final:<exportedAt>` | video | 有成片才建 |
| 场景分组 | `group:SC01` | group | 成员 = scene 文本 + 该场景的 unit 节点 |
| 资产区 | `group:assets` | group | 全部资产节点，按 kind 分列 |

### 4.2 连线（关系即工作流）

- `asset → unit`：参考图连线，顺序 = units.assetIds（生成时按现有参考规则展开）。
- `scene → unit`：剧情上下文连线。
- `unit → unit`：seam 衔接边；衔接模式（reference/first_frame/end_image）存目标节点 `metadata.seamIn`，画布连线标签显示模式。
- `shot → unit`（仅展开后）：prompt 来源边。
- 组可作为生成参考（上游现有能力），场景组一键整组参考。

### 4.3 自动布局

分层：资产区最左 → 场景组按剧情顺序自左向右 → 组内 unit 按 seam 链纵向排列 → final 最右。确定性坐标（由 index 计算），重导入不漂移用户已移动节点（见 4.5）。

### 4.4 工作流执行（生成计划面板）

- 新侧栏页签「生成计划」：按 seam 拓扑序列出 unit 行（状态/时长/参考数/模型选择），单行「生成」= 现有节点生成（autoRun 语义），**导入时不提交任何付费生成**。
- 「顺序生成」 runner：reference 模式可并行；first_frame 模式等前置 unit 完成 → 取其 clip **尾帧**（现有截帧能力）作为首帧参考再提交；失败暂停队列，可单步重试（对接画布现有重试）。
- 模型/渠道用 Pro 自己的配置；locks 的画幅/风格作为默认参数注入，用户可单节点覆盖。
- 单元状态写回节点 metadata.status；面板与画布节点状态同源。

### 4.5 重导入同步（稿件修订后）

- 项目 metadata 存 `feedSource:{projectId, exportedAt, manifestHash}`。
- 同 projectId 再导入 = merge：同 ID 节点更新 prompt/media（内容以包为准），新增节点按布局补位，包中消失的节点标删除待确认；**用户布局、手动连线、生成结果保留**；输出 diff 摘要供确认。
- 不同 projectId = 新建画布。

## 5. 回流（P4，可选）

Pro 生成的 unit clips 导出 `result-package.zip`（manifest 同 schema 的 results 段：unitId → media + 参数快照）→ AiVideo `outputs/clips/` 接收 → 现有 ffmpeg 拼接/字幕烧录不变。**成片能力始终留在 AiVideo**。

## 6. 免下载直连（P4，可选）

End 增加回环只读端点 `GET /feed-package/:projectId`（同源 session 校验 + 对 Pro origin 的 CORS 白名单）；Pro 导入入口填 `http://127.0.0.1:8787` 拉包。仍只传数据，不共享代码；默认路径仍是 zip 文件。

## 7. 阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P1 | schema 定稿 + AiVideo 导出器 + RPC + 按钮 | 真实项目导出 zip 过 schema；媒体勾选生效 |
| P2 | Pro 导入器 + 入口 + 布局 | 导入 0343d06cb946 包：11 资产节点、2 单元节点、场景组、seam 边齐全；无付费提交 |
| P3 | 生成计划面板 + 顺序生成 + 重导入 merge | first_frame 链自动尾帧接续；修订稿重导入保留布局 |
| P4 | 回流包 / 回环直连 | Pro clip 回 AiVideo 拼接成片 |

## 8. 风险与边界

1. feed.md 是 markdown 约定格式，解析复用现有 `feed_format.py`，导出器不新写解析逻辑；格式变更时 schema 版本递增。
2. 子镜头与单元双粒度：默认单元级生成，避免 14 个 shot 节点刷屏；展开命令满足精修。
3. 包体积：clips 可选；images-only 默认控制在几十 MB。
4. 单向为主：P1–P3 画布改 prompt 不回写 AiVideo（修订走 AiVideo 重导出 + merge）；避免双权威。
5. 中文 ID（图1）作为节点 ID 后缀合法（上游 ID 为受控字符串），导入时校验字符集。
6. 不共享代码纪律：schema 文件是唯一双存物；导出器（Python）与导入器（TS）各自实现、各自测试。
