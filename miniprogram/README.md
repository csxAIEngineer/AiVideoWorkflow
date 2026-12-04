# reyvAI 微信小程序

**一句话，自动出片。**

原生微信小程序客户端（WXML / WXSS / JS，CommonJS），无 npm 依赖、无 TS、无插件。
后端复用现有 reyvAI 服务（Front → End → Agents/AI），小程序只通过 JSON-RPC 与 End 通信。
后端契约的唯一事实来源是 [`docs/CONTRACT.md`](docs/CONTRACT.md)，实现有疑义时以 `end/server.py` 源码为准。
autopilot 是**瘦执行器**：停点决策大脑在服务端 `policy.decide`（声明式门策略表，见仓库
`docs/gate-policy.md` 与 `config/gate_policy.json`），客户端不再内置硬编码决策矩阵。

---

## 1. 快速开始：导入微信开发者工具

1. 打开**微信开发者工具** → 导入项目。
2. 目录选择本仓库的 **`miniprogram/`**（不是仓库根目录）。
3. AppID 已配置为测试号 **`touristappid`**（见 `project.config.json`），无需注册即可编译预览；
   正式发布时换成自己的小程序 AppID。
4. 直接编译即可运行，不需要 `npm install`、不需要构建步骤。

## 2. 本地设置：关闭合法域名校验

本地后端是 `http://127.0.0.1`，不在小程序合法域名内，必须：

> 开发者工具右上角 **详情 → 本地设置** → 勾选
> **「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」**

仓库已在 `project.config.json` / `project.private.config.json` 里预置 `urlCheck: false`，
通常导入即生效；若请求仍报域名错误，手动确认上面的勾选项。

## 3. 连接真实后端（默认）

小程序默认服务地址是 **`http://127.0.0.1:8787`**。先在仓库根目录按根 `README.md` 启动 End：

```bash
python3 -m pip install -r requirements.txt
cp .env.example .env   # 填入 QWEN_API_KEY / MINIMAX_API_KEY 等
python3 -m end.server
```

- **改服务地址**：首页（index）底部可修改服务地址，保存后立即生效（持久化在本地 storage）。
- **真机预览**：手机与电脑连同一局域网，服务地址填电脑的局域网 IP，如 `http://192.168.1.10:8787`
  （End 的 Host 校验允许 IP 字面量）。真机预览同样需要开启「不校验合法域名」（开发版/体验版可在手机上打开调试）。
- **鉴权**：本地 SQLite 模式默认免登录。只有服务端配置了 PostgreSQL 且
  `AIVIDEO_REQUIRE_AUTH=require` 时才会要求登录——此时小程序**先微信身份静默登录**
  （`auth.wx_login`，无需账号密码），失败才回落登录页账号密码表单（见第 6 节与 CONTRACT §1.6）。

## 4. 免后端演示：mock 服务

不想起 Python 后端时，用零依赖的 Node mock 服务演示完整流程：

```bash
cd miniprogram
node dev/mock-server.js                 # 监听 http://127.0.0.1:8790
node dev/mock-server.js --port 8793     # 换端口
node dev/mock-server.js --auth          # 开启鉴权演示：微信静默登录，或 demo / demo1234567 兜底
```

然后在小程序首页底部把服务地址改为 **`http://127.0.0.1:8790`**（或你指定的端口）。

mock 的行为要点：

- **确定性状态脚本**：每个项目按
  `drill_think → drill_wait → lock_wait（track/source/aspect/duration/seam/style/combat 逐问）→ aspect_wait →
  writing（剧本/资产提示词/分镜/投喂稿，percent 递增）→ gate（继续/根据建议修改）→
  done/prompts_ready → rendering（静帧/出镜/旁白/拼接子任务逐个完成）→ done/done + has_video`
  推进。**状态在每次 `projects.tick` 调用时前进一步，不用真实定时器**——自动化 harness 可以秒级跑完全流程；
  在开发者工具里按 2.5s 轮询节奏观察即可。
- **停点语义与真实后端一致**：`can_reply` 为假时 `send_message` 返回 409；
  `lock_wait` 只接受选项原文（答错原样重问）；`aspect_wait` 只认 `16:9 / 9:16 / 21:9`（答「其他」会重问）；
  `projects.render` 允许条件与真实后端一致（prompts_ready / aspect_wait / render_recovery 三选一），
  否则 409「提示词还没就绪」；技术停点未返修时 render 409 `technical_block`；
  `prompts_ready` 阶段发「出图」也能触发出片。
- **pause / resume / reset** 改变可观察状态；`paused` 时 tick 不推进；删除忙碌（出片中）返回 409。
- **门策略决策 `policy.decide`**（需会话）：按项目 `mode` 与脚本状态返回 fast directive
  （`{rule_id, note, wait_human, rpc, params, budget_left}`，形态严格按 `docs/gate-policy.md §2`）；
  `projects.create` 接收 `mode`（`fast`/`refine`，默认 `refine`，与真实服务端一致）与 `aspect`
  （客户端画幅提示，供 intake 自动答画幅），tick/get/list 视图带 `mode` 字段。小程序 autopilot
  是瘦执行器，决策全部走此方法（mock 自包含；真实策略表在 `config/gate_policy.json` 由服务端解释）。
  brief 含「模拟决策错误」→ gate 停点 decide 返回 `error` directive，演练瘦执行器 `onError`。
- **失败演练**：brief 里包含「模拟失败」的项目会在进入出片阶段时置为 `error`，
  用于演练 autopilot 的 `onError` 与 `retry()`（reset 后重新出片直至完成）。
- **决策表危险路径演练**（brief 关键词触发，替换默认资产门）：
  - 「模拟可疑」→ 剧本门语义 suspect：选项 `接受可疑项并继续 / 根据建议修改`；
    普通「继续」被原门重问（200，reply 换拒绝文案，`_repeat_gate` 语义，非 409）。
  - 「模拟交付门」→ 废止交付语义门：`option_effects['*'].effect='reject'`、`render_recovery='projects.render'`，
    一切 `send_message` 409（`data.reason='delivery_review_retired'`），只能 `projects.render`；
    手动模式下页面出片按钮（`canRender`）是脱困出口。
  - 「模拟技术块」→ `gate_machine` 技术停点：`generation_hold='technical'`，直接 render 409 `technical_block`；
    答「根据建议修改」返修后才能出片。
- **成片**：`projects.media_urls` 与真实后端一致返回**相对路径** `/media/projects/<id>/video`
  （下载 `?download=1`）；`GET` 拼上服务地址后返回一段**最小合法 MP4 字节**（ftyp+free+mdat 头，支持 Range）。
  它能通过下载/保存链路，但**没有真实画面**，播放器里黑屏/报错属预期。
- `--auth` 模式：**微信静默登录可用，不再必须 demo 密码**——`auth.wx_login`（public 方法）校验
  wxid 为 24 位小写 hex、code 非空（否则 400），按 wxid 内存创建/复用 `wx_<wxid>` 用户并
  `Set-Cookie: aivideo_user=wxtoken_<wxid>`（本地降级语义：不调微信 code2Session）；
  账号密码兜底 `auth.login` 仍校验 `demo / demo1234567` 并种 `mocktoken`（两种会话均兼容）。
  之后所有 `projects.*` 与 `/media/` 都要求 Cookie，缺失返回 401——用于演练静默登录、登录页兜底表单、
  手动 cookie jar 与成片页「相对路径拼 baseUrl + downloadFile 带 Cookie」的完整媒体链路
  （harness 场景 F/G 自动验证）。
- 内存存储，进程退出无残留；`Ctrl+C` 即停。

与真实后端的已知差异（演示用，勿当契约）：默认免鉴权时 `auth.login` 直接放行（真实后端未配 PostgreSQL 会 503）；
不实现画布编辑、admin 类方法；门变体只覆盖 suspect/废止交付/技术停点三类（候选门、逐块修补等未模拟）。

手工冒烟（curl）：

```bash
curl -s -X POST http://127.0.0.1:8790/rpc -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","method":"projects.create","params":{"brief":"一句话介绍窄缝收纳车"},"id":1}'
# 取返回 result.id，反复 projects.tick 推进；停点用 projects.send_message 回答；
# prompts_ready 后 projects.render；has_video 后 projects.media_urls 取成片地址。
```

## 5. 自动出片流程（产品动线）

1. **首页**：输入一句话需求，选择画幅（16:9 / 9:16 / 21:9），点「一键生成」。
   （`brief.optimize` 润色按钮一期未接入，后端方法已存在，见 CONTRACT §2.11。）
2. **任务页**：autopilot 是**瘦执行器**——决策大脑在服务端 `policy.decide`（门策略表见仓库
   `docs/gate-policy.md` 与 `config/gate_policy.json`），客户端不再内置硬编码停点决策矩阵：
   - 创建透传 `mode:'fast'`（小程序默认快出）与用户画幅；tick 显示 `can_reply` 或 gate 且非手动时
     调 `policy.decide`，按返回 directive 执行（自动答立项/锁参数/门、提示词就绪后自动出片），
     并把 `{rule_id, note}` 记入决策日志（任务页 chips 展示 note）；
   - `wait_human` directive → 问题卡片交页面等人答；`error` directive → 错误卡 + 重试；
   - 保留保护：render 一次、sig 去重（同 `rule_id+sig` 不重复执行）、死循环熔断转人工、
     网络抖动退避重试、暂停 / 继续 / 失败重试 / 停表。
3. **成片页**：完成后自动跳转，可预览、**保存到相册**（需授权）、分享。
4. 任务页可切换**手动模式**自己回答每个问题，也可暂停 / 继续 / 失败重试；
   首页历史列表点已完成项目直接看成片。

## 6. 生产部署注意

- **HTTPS + 备案域名**：正式环境的 request / downloadFile 合法域名必须是 HTTPS 且 ICP 备案，
  在小程序后台「开发管理 → 开发设置 → 服务器域名」配置。`127.0.0.1` 只能开发用。
- **Host/Origin 白名单**：End 对自定义域名有 Host/Origin 校验，服务端需配置 `AIVIDEO_ALLOWED_HOSTS`。
- **鉴权开启时**（PostgreSQL + `AIVIDEO_REQUIRE_AUTH=require`）：
  - **微信身份静默登录优先**（CONTRACT §1.6）：启动 `auth.me` 返回 `required===true` 且未登录 →
    先 `silentLogin()`（`wx.login` code + 本机 wxid → `auth.wx_login`），成功直接进首页；
    失败才跳登录页。登录页 onLoad 也先展示「微信身份自动登录中…」再静默尝试，
    失败才显示账号密码表单（`auth.login` 兜底，表单上方注明「微信自动登录不可用时才需账号密码」）。
    会话 Cookie `aivideo_user`，TTL 7 天。
  - **wxid**：本机持久化安装标识，storage key `aivideo_wxid`，24 位小写 hex（`utils/wxlogin.js getWxid()`）。
  - **后端微信登录配置**：生产配 `WX_APPID` / `WX_SECRET`，走微信 `code2Session` 换取 openid 建号/登录；
    本地开发可开 `AIVIDEO_WX_DEV_LOGIN` 降级——不走 code2Session，直接按 wxid 建号（mock 同此语义）。
    小程序无需关心这些变量，只传 code+wxid。错误码：503 未启用/未配置、400 wxid 非法、
    401 code 换取失败/账号停用、502 微信接口异常。
  - `wx.request` 不自动管理 Cookie，小程序内置手动 cookie jar（解析 Set-Cookie、storage 持久化、请求带 Cookie 头）。
  - **只有 `rpcKnown && code===401` 才清会话跳登录**；网络中断/超时不会误跳。
  - require 模式下 `<video src>` 不带 Cookie 会 401：成片播放走 `wx.downloadFile` 带 Cookie 头下载后播本地临时文件，
    或服务端配置对象存储后直接使用签名绝对 URL（签名过期会重取 `projects.media_urls`）。
- 媒体相对路径拼服务地址时去尾斜杠；绝对签名 URL 原样使用，勿改查询参数。

## 7. 目录结构与开发工具

```
miniprogram/
├── app.js / app.json / app.wxss     # 全局入口、四页路由、全局样式
├── project.config.json              # appid=touristappid，urlCheck=false
├── sitemap.json
├── pages/
│   ├── index/                       # 首页：一句话输入、画幅选择、历史列表、服务地址设置
│   ├── task/                        # 任务页：autopilot 进度、问答、暂停/继续/重试
│   ├── result/                      # 成片页：预览、保存相册、分享
│   └── login/                       # 登录页（鉴权开启时：先微信静默登录，失败才账号密码兜底）
├── utils/
│   ├── config.js                    # DEFAULT_BASE_URL / loadBaseUrl / saveBaseUrl
│   ├── rpc.js                       # JSON-RPC 客户端 + 手动 cookie jar + 401 处理
│   ├── autopilot.js                 # 自动驾驶瘦执行器（决策走服务端 policy.decide，见 docs/gate-policy.md）
│   ├── wxlogin.js                   # getWxid / silentLogin（auth.wx_login 微信静默登录）
│   └── format.js                    # statusLabel / phaseLabel / timeAgo / clampPercent
├── docs/
│   └── CONTRACT.md                  # 后端契约唯一事实来源（先读它）
└── dev/
    ├── mock-server.js               # 免后端演示 / 联调 mock（本目录，零依赖）
    ├── check.js                     # 静态自检脚本（语法/JSON/路由/require/WXML/util 契约）
    ├── harness.js                   # 自动化联调 harness（自管 mock 进程，场景 A~H 断言）
    └── demo.js                      # 终端演示：真实 autopilot 连 mock，打印全自动出片时间线
```

开发约定（详见 `docs/CONTRACT.md`）：

- CommonJS（`require` / `module.exports`）；可用 async/await、展开运算符；不用 `??=`、顶层 await 等过新语法。
- **utils 模块顶层不访问 `wx`**（只在函数体内用），保证 Node 可直接 `require` 做单测。
- rpc 层不弹 toast；错误文案交给页面。
- 页面 `onHide` / `onUnload` 必须停轮询；`stop()` 清全部定时器并作废在途响应。
- `dev/check.js` 与 `dev/harness.js`（QA agent 提供，零依赖）：前者做语法/JSON/路由/require/WXML/util 契约静态自检；
  后者自管 mock 进程，跑全自动（A）、手动切换（B）、容错停表（C）、cookie jar 与成片页取证（D）、
  门危险路径变体（E：suspect/废止交付门/技术停点）、`--auth` 媒体链路（F）、
  `--auth` 微信静默登录（G：getWxid 持久化/silentLogin/免 auth.login/非法 wxid 400）、
  瘦执行器 policy.decide（H：decide 驱动/directive 执行/rule_id+note/sig 去重/manual 不调 decide/
  wait_human 交页面/error→onError）断言。
  用法：在 `miniprogram/` 下 `node dev/check.js`、`node dev/harness.js`；有 FAIL 即 exit 1。
- `dev/demo.js`：不开开发者工具也能看自动化效果——先起 mock，再 `node dev/demo.js [port] [brief] [aspect]`，
  终端逐步打印「自动回答 → 写稿 → 过机检 → 自动出片 → 成片地址」时间线（约 50 秒）。
- 端口提示：本机 8790 若被其他服务占用，mock 会拒绝启动并提示换端口（如 `--port 8792`），
  小程序首页底部的服务地址要跟着改成同一端口。

## 8. 卡死保障与真实案例（给评审 / 使用者的一句话摘要）

一句话：**快出（fast）不会静默停——每个停点都有自动出口，且每个出口都有次数上限；上限用完就变成一张可重试的错误卡，而不是无限空转。**
精修（refine）停在问题卡片等人回答是**设计上的逃生口**（`wait_human`），不算卡死。

本轮用真实模型（快出 + 精修、含 MiniMax 出图/出片）跑通链路时，实际遇到并修掉的 6 类卡死：

| 现象（用户视角） | 现在怎么保证不再发生 |
| --- | --- |
| 明明点过「确认剧本」，出图前却反复报「确认后正文/上下文已变」 | 机器自己追加的注记（画幅标签、素材读图说明、过程日志）**不再进入确认哈希**；正文没变时自动刷新确认，不死锁 |
| 技术校验停点上「接受原稿」报 409，唯一选项只会重写剧本、永远确认不了 | 该停点被认定为剧本停点，快出先**按原稿重新确认一次**解除暂停，再走返修 / 出片，各有 1 次上限 |
| 资产门反复失败、错误卡刷屏、最后报错 | 语义被判定「有硬伤」的剧本快出**先有界返修一次**再接受；资产填写槽改为**模型补全兜底（快出/精修同一套，最多 1 次）**；「无可改项」的空转轮不再烧返修预算；同一错误对同一停点**粘滞幂等**（报一次，不再刷计数、不再刷屏） |
| 写剧本/写分镜时既不弹问题也不报错，任务页一直转圈 | 服务端有**看门狗事实** `stage_age_s`：同阶段停留超 240s → 自动 `pause` 再 `resume` 重踢一次，仍卡则转成有界错误卡；小程序对 writing/building/paused 会低频问一次 `policy.decide` |
| 单步生图上游失败（如「no image generated」）后停在「已暂停」没人管 | 失败暂停标记为 `paused_by=failure`（读 `run_state.json`），快出会**自动重置失败步并重踢，最多 2 次**，用尽后转明确错误卡（可手动重试 / 转精修）；**已有成片时绝不自动重置重烧**（先交付）。用户手动点「暂停」（`paused_by=user`）**永不被自动继续或重置** |
| 出现没预料到的停点（状态组合没见过） | 表末行兜底：任何「不在推进中」的停点一律 `wait_human` 交人工展示；即使一行都没命中，服务端也返回 `wait_human`——**快出没有「静默停住」这条路** |
| 决策过程看不见、没法复盘 | 每次命中都写进决策日志（`rule_id` + 中文 note），任务页 chips 实时展示；表 `config/gate_policy.json` 进 git，diff 就是策略变更 |

完整案例目录（含症状 / 根因 / 修复 commit / 表行 / 事实 / 回归测试的文件行号）、保障矩阵与
「保证不卡死」的 10 条不变式清单：见仓库 **[docs/gate-policy.md](../docs/gate-policy.md)**
（§9 真实案例目录、§10 保障矩阵、§11 不变式）。契约侧的速查附录见 [docs/CONTRACT.md §11](docs/CONTRACT.md)。

配套回归（改动门策略后请跑这些）：

```bash
python -m pytest tests/test_fast_real_flow.py tests/test_gate_policy.py \
  tests/test_confirm_drift.py tests/test_confirm_context_hash.py \
  tests/test_asset_slot_fill.py tests/test_noop_repair_accounting.py -q   # 真实案例 + 表结构
node dev/harness.js    # 小程序端到端：场景 H7a~H7f 是「生图失败暂停」的有界恢复演练
```

> 已知待办（诚实记录）：本套保障在**小程序 autopilot 上端到端生效**（它对 `writing/building/paused`
> 会低频问一次 `policy.decide`）。web 快出驱动把「已暂停」当人工干预、暂不问 `policy.decide`
> （`front/fast-driver.js` 的 `humanBusy`），所以案例 5/6 的自动恢复在 web 页面上还需一行放行；
> 表与事实无需改动。详见 docs/gate-policy.md §11 末。

---

产品名「reyvAI」 · 口号「一句话，自动出片」 · 浅色底 `#F5F6FA` / 主色 `#3D5AFE` / 白卡片圆角 24rpx。
