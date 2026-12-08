# 衔接策略动态选择（continuity-policy）

状态：政策定稿，实施中。两端（AiVideo Python / Pro TS）共用本政策；实现各自落地，语义必须一致。

## 输入
- `D`：本单元输出时长（秒）
- `prev`：上一单元成片是否在盘/已生成
- `temporal`：seam 标明时间承接（`action_continuous` / `plot_continuous` 为真，或 `first_frame_source=previous_tail`，或投喂稿 prose 含"承接/延续/延长"）
- `consistency`：需要角色/音色/运动风格一致（有台词/旁白/音色参考，或 seam 标角色延续）
- `caps`：路由能力 `{extend: bool, reference_video: bool, first_frame: bool}`
  - wan3.0-video：extend ✓ reference_video ✓ first_frame ✓
  - MiniMax-H3 / OmniRef：extend ✗ reference_video ✓ first_frame ✓
- 厂商硬约束（wan3）：reference_video 输入总时长 ≤15s；**输入视频 + 输出 ≤30s**

## 决策树（按序命中即停）
1. `!prev` → **images-only**（reference_image；无图则 text）
2. `temporal && caps.extend && D < 30` → **extend**：尾段 `tail = min(15, 30 - D)`；media = reference_image + reference_video(尾 tail 秒)；prompt 前置延长意图句（"承接上一段尾帧向后延长，保持角色与音色连贯："）；duration = D（tail + D ≤ 30 恒成立）
3. `temporal && (!caps.extend || D >= 30)` → **first_frame**：上一成片尾帧图作 first_frame + reference_image；duration = D
4. `!temporal && consistency && caps.reference_video && D <= 15` → **reference_video**：尾 15s 作 reference_video + reference_image（只参考不接续）；duration = D
5. 其余 → **images-only**

## 落地落点
- AiVideo：`end/render/prompts.py` 新增 `choose_continuity(...)` 纯函数返回 `{strategy, tail_seconds}`；`end/render_loop.py` 提交段按策略组装 media/prompt/mode（extend 复用 `_reference_video_tail` 但 tail 秒数按策略；first_frame 复用 `_require_previous_tail`；reference_video 现有门控改为策略驱动）。
- Pro：`packages/shared/src/canvas/continuity.ts` 纯函数同语义；feed-import 写 `metadata.continuity={strategy,tailSeconds}`；feed-runner/生成上下文按策略：extend→prompt 意图+保留上游成片参考（server 裁尾 cap=tailSeconds）；first_frame→ensureTailFrame+frames；reference_video→保留上游成片（cap 15）；images-only→剔除上游成片。
- Pro server 裁尾 cap 支持按请求覆写：submit options `referenceVideoMaxSeconds`（缺省 env/15），execute 透传 uploadPublicMedia。
- 测试：两端各加决策树单测（5 分支 × caps 组合）+ 裁尾 cap 覆写测试；既有回归不回归。

## 验收
- D=30 + temporal + wan3 → first_frame（现状 U2 行为不变）
- D=25 + temporal + wan3 → extend tail=5
- D=10 + temporal + wan3 → extend tail=15（min(15,20)=15）
- D=10 + !temporal + consistency + wan3 → reference_video tail15
- D=10 + temporal + OmniRef → first_frame（无 extend）
- 无 prev → images-only
