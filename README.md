# AiVideo

漫剧的聊天入口。先锁定赛道、素材来源、画幅（16:9 / 9:16 / 21:9）、画风和动作强度。锁定之后按剧本、资产提示词、分镜、投喂稿分阶段写完，跑机检，生成离线看板，然后停在「提示词已就绪」。只有点「出图出片」，或消息里出现「出图」「生成图片」「跑图」「出片」，才会用 MiniMax-H3-Image 生静帧、MiniMax H3 出镜，再用 ffmpeg 拼接并把 `字幕.ass` 烧进成片。没有锁定画幅时不会默认竖屏。

页面到成片的路径是 Front → End → AI。Front 和 End、End 和 AI 都只走 JSON-RPC，三个目录互不 import。AI 里面是 LangGraph → Agent → 千问：追问走意图图，写稿走文本图。出片不进这个布局，仍由 End 在本机编排，生图、出镜和旁白的 HTTP 调用发给 AI。模型工人数量用 `AIVIDEO_AGENT_WORKERS`，默认 4。进程重启时，还停在「正在想方向」或「正在写提示词」的项目会重新入队。

## 运行

需要 Python 3.9。在项目根目录：

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 里填写测试用的 `QWEN_API_KEY`、生产用的 `TOKE_PLAN_QWEN_API_KEY`，以及静帧用的 `MINIMAX_API_KEY`，然后：

```bash
python3 -m end.server
```

End 会在本机拉起 Agents（`python3 -m Agents.server`，`http://127.0.0.1:8791/rpc`）。已经单独启动时，设置 `AIVIDEO_AI_URL`。不要让 End 再拉起一份时，设置 `AIVIDEO_AI_AUTOSTART=0`。

打开 http://127.0.0.1:8787 。

画幅跟立项时锁下的 16:9、9:16 或 21:9 走。资产和镜头按故事需要增减。单次视频生成是 4 到 15 秒。写完的项目目录里有 `project.md`、`feed.md`、`board.html` 和 `spec.json`。出片进度写在 `run_state.json`。已经落盘的图和视频会跳过。页面上可以暂停、继续，或重置当前失败的那一步。网络中断时，已有远端任务号就继续查状态；还没有任务号就用同一个幂等键再提交。

命令行导演室（同一套入口：先按当前模版做意图补充，确认后用该模版写提示词。文本模型是 `qwen3.8-flash`）：

```bash
python3 front/studio/chat.py
```

## 千问

`AI/qwen_api/` 按当前千问环境选密钥。测试用 `QWEN_API_KEY`，Token Plan 生产用 `TOKE_PLAN_QWEN_API_KEY`。密钥只从项目根目录的 `.env` 读取。测试环境是 `https://maas.qianwenaiapi.com/compatible-mode/v1`，生产环境是 `https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1`。千问环境写在 `config/qwen.json`。没有这份文件时才用 `QWEN_BASE_URL`。没配当前环境的密钥时，读图写成「尚未读图」，其它调用报未配置对应的变量。

文本和意图用 `qwen3.8-flash`，固定走 Token Plan `https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1` 的 Responses API，密钥变量是 `TOKE_PLAN_QWEN_API_KEY`。这台主机不跟 `config/qwen.json` 的生图主机走。意图图只调用函数 `submit_intent`。请求带 `enable_thinking: false`，并且不传 `reasoning.effort`。解析仍用 `AI/script.py` 的 `parse_drill_text`。

读图用 `qwen3.8-flash`，请求带 `enable_thinking: false`。生产 Token Plan 不提供 `qwen3.8-omni-flash`。静帧用 `MiniMax-H3-Image`：没有参考图走 `POST /v1/images/generations`，有参考图（含「参考图」）走 `POST /v1/images/edits`。密钥是 `MINIMAX_API_KEY`，超时 600 秒，不自动重试。返回的地址 24 小时过期，下载后写入现有图片库。出镜用 `MiniMax/MiniMax-H3`，一个模型覆盖文生、首帧、首尾帧和参考素材，`resolution` 为 `768P`，`watermark` 关闭。`16:9`、`9:16`、`21:9` 原样传入，其它比例用 `adaptive`。提交参数有 `preview` 和 `generate` 两套，结构相同，默认值也相同。出片走 `generate`。`video.submit` 不传 `mode` 时同样按 `generate` 提交。云端出镜走当前千问主机，仍是 `768P`。页面选「出镜：本地 MiniMax-H3」时，同一套提交和查询改打 OmniRef Ref2VA，见下一节。旁白用 `qwen-audio-3.0-tts-flash`，音色默认 `longanhuan_v3.6`，可用 `QWEN_TTS_VOICE` 覆盖。没有对等的器乐模型，`audio.compose` 直接失败，不再请求别的供应商。

出镜带 `X-DashScope-Async: enable` 提交，再用 `GET /api/v1/tasks/{task_id}` 查状态。出镜把 `SUCCEEDED` 看成 `completed`，`FAILED` 看成 `failed`。轮询节奏仍由 End 掌握。静帧是同步接口，提交返回后即可下载，不会再打一发生图。

## 本地 MiniMax-H3

出镜可以不走千问，改打 OmniRef Ref2VA（FastH3-Omni-FP8，`local_api --mode ref2va`）。文本、读图和旁白仍用上面的千问环境。静帧走 `MINIMAX_API_KEY`，不跟这个本地出镜地址走。

路线没写平台时，用 `config/video_catalog.json` 的 `default_video`。`cloud` 走当前千问主机上的 `MiniMax/MiniMax-H3`，`local` 走 `MINIMAX_H3_BASE_URL` 的 OmniRef，并在云端四个字段之外再带 `preset:fast`。不传 `width` 和 `height`，片长仍用这一镜的 `duration`。当前文件里的 preview 和 generate 路线是 token-plan，不看这个回退。页面只显示这两项，改文件才生效。

`MINIMAX_H3_BASE_URL` 指向 OmniRef 服务。本仓库是 `http://121.196.162.203:8765`。没设这个变量时回退到 `http://127.0.0.1:8765`。AI 进程向这个地址发和云端相同的两步：

- `POST /api/v1/services/aigc/video-generation/video-synthesis`，头 `X-DashScope-Async: enable`
- `GET /api/v1/tasks/{task_id}`

本地提交仍带云端那四个字段（`768P` 标签、画幅、4–15 秒、`watermark: false`），再追加 `preset:fast`。`preview` 和 `generate` 的默认值都是这一套。出镜登记在仓库里的 `config/video_catalog.json`，进程直接读它。`preview` 走 token-plan 上的 `wan3.0-video`、`480P`，`generate` 走同一平台和模型、`480P`。片长按这个模型是 2–30 秒，或 `-1`。带图时画幅仍写成 `adaptive`。`watermark` 和 `preset` 不发给 wan3。`prompt_extend` 只有参数档里写了才带上。MiniMax-H3、`qwen`、`omniref` 和原来的 `768P` 参数档 `minimax` 都还在，把 `routes` 指回去就能用。密钥用 `.env` 里的 `TOKE_PLAN_QWEN_API_KEY`。不传 `width`、`height`、`frames`。不传宽高时 16:9 是 832×480。显式宽高会盖掉这套画布。`preset:fast` 只是被接受，不会改步数。`resolution` 必须仍是 `768P`。`duration` 必填。至少要有一条 `reference_image` 或 `reference_video`。`reference_audio` 可以附在后面，不能单独提交。纯文本、`first_frame`、`last_frame` 会在发出前被拒绝。提示词是普通字符串，服务端不检查 `<Picture 1>` 这类标签。

成片仍是对结果里的 `output.video_url` 做一次普通下载，地址形如 `http://<host>/api/v1/videos/<task_id>.mp4`。没配 `MINIMAX_H3_API_KEY` 时请求带 `Authorization: Bearer local`。OmniRef 不校验这个头。Docker 里的 AI 容器访问不到宿主机的 `127.0.0.1`，把 `MINIMAX_H3_BASE_URL` 指到容器能访问的地址。

```python
from AI.minimax_api.image import MiniMaxImageClient

client = MiniMaxImageClient()
task = client.submit_image("雨夜车站里的女人", size="9:16")
client.download_image(task.url, "hero.png")
```

## 目录

代码只有三个目录，互相不 import：

- `front/`：聊天页面，以及命令行编剧室 `front/studio/chat.py`。页面只请求 End 的 `/rpc`。编剧室只请求 AI 的 `/rpc`
- `end/`：项目接口、任务队列、图片地址和本机出片编排。需要模型、技能或供应商时只发 JSON-RPC
- `Agents/`：End 和编剧室调用的 JSON-RPC。`python3 -m Agents.server` 听 `8791`。资产写稿走 P2 生成-审查-机检。其余方法转到同进程里的 `AI/`
- `AI/`：技能、读图、千问客户端，以及原来的 JSON-RPC。Agents 在进程内调用它，End 不再直接拉起 `python3 -m AI.server`

`workflows/` 是可拖进 Comfy Desktop 的示例工作流。`pipeline/` 只留岷江未晚示例 JSON。

技能只有一套模版 `short-drama-director`。追问稿在 `AI/skills/short-drama-director/host/`。写稿按阶段读取同目录下的 `sd-*-engine`。上游原文来自 https://github.com/lixiaoxiao9888-create/manju-laoli-skill ，`main` 的 `a06451b07acc2a24a2dc909f88b4469e2495eb32`。页面默认停在提示词和看板，出图是另一步。

## 测试

全量测试封装为固定流程，单一入口 `scripts/run_tests.sh`（零新依赖，默认全离线、不调真实模型/后端）：

```bash
scripts/run_tests.sh          # manifest / backend / web / mini-static / mini-e2e 五层
scripts/run_tests.sh --real   # 追加真实模型流程验证（止于 feed，耗额度）
scripts/run_tests.sh --list   # 测试点清单
scripts/run_tests.sh --only backend
```

分层与测试点详见 [docs/testing.md](docs/testing.md)。本分支新增的测试层：backend 侧
`tests/test_tier_capabilities.py`（tier 能力门控）、`tests/test_kernel_purity.py`（内核不读 tier）、
`tests/test_canvas_nodes.py`（画布节点模型）、`tests/test_script_authority.py`（确认版本/剧情权/归属路由）、
`tests/test_tier_rpc_gate.py`（RPC 门控）、`tests/test_fast_budget_ceiling.py`（项目级成本上限 B3）；web 侧
`tests/test_fast_driver.js`（快出 paused 低频通道）、`tests/test_canvas_graph.js`（节点图画布纯函数）；
另有只读机检器 `scripts/verify_basic_pro.py`（无副作用，lead 的第二意见）。
门策略/快出/精修"不卡机检"的案例与保障矩阵见 [docs/gate-policy.md](docs/gate-policy.md) §9–§11；Basic/Pro 架构见 [docs/basic-pro-architecture.md](docs/basic-pro-architecture.md)，画布节点模型见 [docs/canvas-model.md](docs/canvas-model.md)。
