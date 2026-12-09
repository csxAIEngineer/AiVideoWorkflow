# HappyWan Prime 格式支线（45 秒一次成片 · overlay · ★只写差异）

> **定位**：本文件是 `happywan-45` 路线包的 overlay，只写「与万相 3.0 / Seedance 不同」的部分。
> P0~P3 全流程、资产链、台词原文、表演与分镜纪律一律以总控 SKILL 与 `sd-feed-engine` 三门径为准，此处不复制、不改写。
> 数值口径的唯一来源是 `config/route_packs.json → happywan-45.limits`；本文件中的数字是它的可读副本，冲突时以 pack 为准。

## 一、接口事实（单次成片档）

- **时长**：单请求 2–45 秒，另支持 `duration=-1`（智能时长）。默认 `fps=24`；分辨率 `480P / 720P / 1080P`；`ratio` 取 `21:9 / 16:9 / 4:3 / 1:1 / 3:4 / 9:16 / adaptive`。
- **参考素材上限**：`reference_image ≤ 50`；`reference_video ≤ 10` 段（单段 2–45s、总时长 ≤45s、单文件 ≤200MB、源帧率 24–60）；`reference_audio ≤ 10` 段（总时长 ≤45s、单文件 ≤15MB、仅 wav/mp3）。
- **互斥铁则**：`first_frame` / `last_frame` 与 `reference_image` / `reference_video` / `reference_audio` **不能同请求**。混发必被拒，官方错误原文：`Do not pass reference_xx and first_frame/last_frame at the same time`。选了首尾帧就没有参考素材位，反之亦然。
- **素材编号按类分别计数**：第 1 个 `reference_image` = 图1，第 1 个 `reference_video` = 视频1，第 1 个 `reference_audio` = 音频1。提示词里只用「图1 / 视频1 / 音频1」指代，且**顺序必须与 media 数组一致**——不要跨类连号（不存在"图5、视频6"）。

## 二、`parameters.reference_task_type` 四态

| 取值 | 用途 | 硬约束 |
|---|---|---|
| `auto` | 文生视频 / 图生视频 | 这两种玩法**必须** auto，不得手选别的态 |
| `reference` | 参考生视频（图/视频/音频混合参考） | `ratio` 与 `duration` 无额外限制 |
| `edit` | 对已有视频改写 | 必须 `ratio=adaptive` **且** `duration=-1` |
| `extend` | 续写上一段 | 必须 `ratio=adaptive`；media **只能**是 `reference_video`；`duration` 指**延长段**时长；输入视频与输出**都计费** |

## 三、其它参数与生命周期

- `audio`：默认 `true`（出音轨），不要为省时长关掉。
- `return_last_frame`：`true` 时返回一张 **JPEG 尾帧 URL**，可直接作为下一段的首帧素材——**不需要本地抽帧**（对应 pack 的 `caps.tail_source = return_last_frame`）。注意：与参考素材互斥规则同样适用。
- `output_format`：`mp4` / `mov`；`watermark`：默认 `false`。
- `prompt` ≤ **25000 字符**；结果 URL **24h 过期**，`task_id` 查询有效期 **24h**；轮询建议 **15s** 一次。过期未回存的素材按丢失处理。

## 四、写作纪律（只写与「45s 一次成片」相关者）

1. **单条封装单元 ≈ 整片**（`caps.unit_is_film = true`）：一个单元就是一条交付，不再"3 段拼 1 片"。
2. **多镜头与切镜写进分镜起止秒**，不要靠拆单元表达：`分镜1（00:00-00:06）`…`分镜6（00:37-00:45）`，切镜动词沿用总控分镜口径。
3. **段缝门不适用**（`caps.seam_gate = none`）：没有跨单元接缝，不要写"上一段尾帧无缝衔接"这类缝合句；跨段一致性靠参考素材（图/视频/音频）承担。
4. **字幕与旁白按分镜时码锚定**（`caps.subtitle_anchor = shot`）：逐条对准分镜起止秒写，**不按单元时长均摊**——单元≈整片时均摊等于全错。
5. 单元仍是 45 秒上限，超时的剧本要回 P3 分镜阶段砍镜，不要在 P4 靠"再发一次 extend"偷偷续（`extend` 是输入+输出双向计费的成本决策，须显式批准）。
