# reyvAI 微信小程序 · 后端契约（CONTRACT）

> 本文件是小程序全部实现 agent 的**后端契约唯一事实来源**。
> 勘察自 `end/server.py`（4295 行）、`end/http_transport.py`、`end/auth.py`、`end/stage_gates.py`、
> `end/stage_runner.py`、`end/script_review.py`、`end/script_repair.py`、`end/repair_units.py`、
> `end/crew.py`、`end/task_queue/queue.py`、`end/workflow_from_spec.py`、`locks.py`、根级
> `storyboard_contract.py`，并参照 `front/rpc.js`、`front/app.js` 的现网交互。
> 有疑义时以 `end/server.py` 源码为准（只读查阅，绝不修改 end/front/AI/Agents）。
> 文中行号均指勘察时的源码行号，供回查。

产品名「reyvAI」，口号「一句话，自动出片」。小程序只做客户端，不引入 npm 依赖。

---

## 0. 共享 util API（core 实现，页面按此调用，签名不得擅改）

| 模块 | 导出 |
| --- | --- |
| `utils/config.js` | `DEFAULT_BASE_URL='http://127.0.0.1:8787'`；`loadBaseUrl()`；`saveBaseUrl(url)` |
| `utils/rpc.js` | `rpc(method, params) → Promise<result>`；`setBaseUrl(url)`；`getBaseUrl()`；`clearSession()`；`hasSession()` |
| `utils/autopilot.js` | `class Autopilot`（**瘦执行器**，决策走服务端 `policy.decide`，见 §5 与仓库 `docs/gate-policy.md`）：`new Autopilot({rpc, brief, aspect, mode, projectId, manual, onState, onDone, onError})`；`start()/stop()/answer(text)/pause()/resume()/retry()/setManual(bool)/renderNow()` |
| `utils/format.js` | `statusLabel(status)`；`phaseLabel(phase)`；`timeAgo(iso)`；`clampPercent(n)` |
| `utils/wxlogin.js` | `getWxid()`（本机 24 位小写 hex 安装标识，storage key `aivideo_wxid`）；`silentLogin() → Promise<user>`（wx.login code + wxid → `auth.wx_login`，见 §1.6） |

约束：
- CommonJS（`require`/`module.exports`），无 TS、无插件；可用 async/await、展开运算符；不用 `??=`、顶层 await。
- **utils 模块顶层不得访问 `wx`**（只在函数体内用），保证 Node 可直接 `require` 做单测。
- `rpc` 失败 reject `Error{code, message, rpcKnown}`（可附 `data`）；**rpc 层不弹 toast**。
- `Autopilot.onState(state)` 规范化快照：
  `{id,status,stage,phase,percent,message,tasks,events(最近30条),auto,pendingQuestion:{text,options}|null,answers:[{question,choice,rule_id,note,at}],hasVideo,videoUrl,error,finished}`。
  `answers` 的 `rule_id/note` 来自服务端 `policy.decide` directive（决策日志，页面 chips 展示 note）；手动 `answer()` 条目无 rule_id/note。
  **映射注意**：后端 question 的正文字段叫 `reply`（不是 `text`），规范化时 `pendingQuestion.text = question.reply`。
- `onDone({id,videoUrl})`：`has_video` 后自动调 `projects.media_urls` 取绝对地址再回调。
- `onError(err)`；`stop()` 必须清定时器；网络错误退避重试。

页面路由（app.json 固定四页）：`pages/index/index`、`pages/task/task`、`pages/result/result`、`pages/login/login`。
跳转约定：index 把 `{brief, aspect}` 写入 `getApp().globalData.pending`，再 `wx.navigateTo('/pages/task/task?auto=1')`；
task 页 `onLoad` 读 `options.id`（已有项目）或 `globalData.pending`（新建）；完成 `redirectTo('/pages/result/result?id=...')`；
历史列表点已完成项直接去 result。

---

## 1. 传输与鉴权

### 1.1 报文格式（end/http_transport.py L717-787，end/server.py L3059-3069）

- 端点：`POST {baseUrl}/rpc`，默认 `http://127.0.0.1:8787/rpc`（HOST/PORT 可由环境变量改，L142-143）。
- 请求头 **必须** `Content-Type: application/json`，否则返回错误码 `415「需要 application/json」`。
- 请求体（JSON-RPC 2.0）：

```json
{ "jsonrpc": "2.0", "method": "projects.tick", "params": { "id": "ab12cd34ef56" }, "id": 1 }
```

  - `jsonrpc` 必须为 `"2.0"`；`method` 必须为字符串；**必须带 `id`**（string/int/float/null，bool 不行），否则 `-32600`。
  - `params` 必须是对象（缺省/`null` 按 `{}` 处理），否则 `-32602`。
  - 建议 `id` 用自增序号（参照 front/rpc.js）。
- **HTTP 状态码恒为 200**（业务错误也在 200 里），响应体：

```json
{ "jsonrpc": "2.0", "result": { }, "id": 1 }
```

  失败时：

```json
{ "jsonrpc": "2.0", "error": { "code": 409, "message": "还在想上一句，或这条片子已经开始做了", "data": { } }, "id": 1 }
```

  - `error` 对象固定 `{code, message}`，`data` 仅在服务端附带时出现（可能为对象）。
  - 响应可能 gzip（`Content-Encoding: gzip`）；wx.request 会自动处理，无需关心。
- Host/Origin 防护（L502-527、L729-735）：Host 必须是回环/IP 字面量，或在 `AIVIDEO_ALLOWED_HOSTS` 白名单内；
  带 Origin 时其 hostname 同样要过白名单，否则 `403「来源不被允许」`。
  小程序 wx.request 的 Host 由 URL 决定：`127.0.0.1`、局域网 IP 均可；**自定义域名**需服务端配白名单。
- 请求体上限 `MAX_RPC_BYTES`（约 45MB，含 base64 素材），超限 `413「内容太大」`。

### 1.2 rpc 层实现要求（utils/rpc.js）

- `wx.request` POST，20s 超时（与 front/rpc.js `RPC_TIMEOUT_MS=20000` 一致）。
- 结果判定：
  - 网络失败/超时/非 JSON：reject `Error{code:0, message:'连接中断…', rpcKnown:false}`。
  - 响应带 `error`：reject `Error{code:error.code, message:error.message, data:error.data||null, rpcKnown:true}`。
  - 否则 resolve `body.result`。
- **401 语义**：只有 `rpcKnown && code===401` 才视为会话失效 → `clearSession()` 并 `wx.redirectTo('/pages/login/login')`
  （当前已在登录页则不跳）。网络中断/超时（rpcKnown=false）**绝不**跳登录（参照 front/rpc.js L50-54、front/app.js L2330-2336）。
- rpc 层不弹 toast；错误文案交给页面。

### 1.3 Cookie 会话（手动 cookie jar）

- Cookie 名：`USER_COOKIE = 'aivideo_user'`（end/server.py L3903）。管理端另有 `aivideo_admin`，小程序不用。
- `auth.login` 成功时响应带 `Set-Cookie`（L3965-3969、L3990-3992）：

```
aivideo_user=<token>; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800
```

  - 用户会话 TTL **7 天**（end/auth.py L25）。`Secure` 仅在 `X-Forwarded-Proto: https` 或 `AIVIDEO_SECURE_COOKIES=1` 时追加。
  - `auth.logout` 下发 `aivideo_user=; … Max-Age=0` 清除。
- **wx.request 不自动管理 cookie**：必须手动 jar——
  1. 每次响应从 `res.header` 里**大小写不敏感**地找 `Set-Cookie`（不同基础库可能是 `Set-Cookie`/`set-cookie`；
     多条时可能被逗号合并成一条字符串），解析出 `aivideo_user=` 的值；
  2. 持久化到 `wx.setStorageSync`（如 key `aivideo_user`）；`Max-Age=0` 或空值时删除；
  3. 后续每个请求带请求头 `Cookie: aivideo_user=<token>`（有值才带）。
- `clearSession()`：清 storage 中的 token；`hasSession()`：是否有 token。
- 服务端按请求 Cookie 解析会话（L4068-4082 `_build_request_ctx`），无状态、可跨重启。

### 1.4 鉴权何时生效（L3908-3916、L4157-4200）

- `_auth_active() = pg_store.enabled() && auth_mode() != 'off'`；
  `auth_mode()` 读环境变量 `AIVIDEO_REQUIRE_AUTH ∈ {off, log, require}`，默认 `off`。
- **SQLite 模式（未配 PostgreSQL）鉴权完全不生效**，所有方法直通；`auth.login/logout` 返回 `503「账户系统未启用（需要 PostgreSQL）」`。
- `log` 模式：记录但不拦截，不会 401。
- `require` 模式：
  - 无用户会话调用任何方法 → `401「需要登录」`；
  - 只有 admin 会话调用 `audience:'user'` 的方法（全部 projects.*）→ `401「用户接口需要用户登录」`；
  - `admin_only` 方法（`projects.logs`、`projects.replay`）无 admin 会话 → `403「仅运营可用」`；
  - **项目归属**：带 `id` 的方法统一过归属门，别人的项目 → `404「没有这个项目」`（不是 403，L3959-3962）。
- 小程序策略：启动先 `auth.me`；`required===true && !user` → **先微信身份静默登录（§1.6）**，
  成功直接进首页，失败才跳登录页（账号密码表单兜底）；`required===false` → 直接可用（本地开发常态）。

### 1.5 auth.* 方法（L3972-4027，end/auth.py）

| 方法 | 参数 | 返回 | 错误 |
| --- | --- | --- | --- |
| `auth.me` | `{}` | `{user: <user>\|null, required: bool}`。**PG 未启用也可调**（user=null、required=false），不报 503 | 无 |
| `auth.login` | `{username, password}` | `<user>` 对象（见下），并 Set-Cookie | 400 格式（登录名 3~32 位小写字母/数字/下划线；密码≥10 位）；401「登录名或密码不对，或账号已停用」；429「尝试次数过多」（同用户名+IP 60s 内失败 5 次）；503 未启用 PG |
| `auth.logout` | `{}` | `{ok:true}`，并清 Cookie | 503 未启用 PG |
| `auth.change_password` | `{old_password, new_password}` | `{ok:true}`，并清 Cookie（改密后需重登） | 401 未登录；400 格式；503 |
| `auth.wx_login` | `{code, wxid}` | `<user>` 对象（与 auth.login 同形态），并 Set-Cookie（见 §1.6） | 400 wxid 非法/code 空；401 code 换取失败/账号停用；502 微信接口异常；503 账户系统未启用或微信登录未配置 |

`<user>` 结构（end/auth.py L79-91）：

```json
{ "id": 1, "username": "alice", "role": "user", "status": "active",
  "must_change_password": false, "last_login_at": "2026-12-02T13:00:00+00:00",
  "prev_login_at": null, "created_at": "2026-11-01T08:00:00+00:00" }
```

登录页先 `auth.wx_login` 静默登录（§1.6），失败才展示 `auth.login` 账号密码表单兜底；
`must_change_password===true` 时可引导改密（非必需）。

### 1.6 auth.wx_login：微信身份静默登录（小程序免账号密码）

产品要求：**微信小程序进去不需要登录名和密码，用微信身份静默登录**；账号密码表单只作兜底。

- method：`auth.wx_login`，params：

```json
{ "code": "<wx.login 返回的 code 字符串>", "wxid": "<24 位小写十六进制字符串>" }
```

- **wxid**：小程序本机持久化的安装标识，storage key **`aivideo_wxid`**；
  不存在则生成 24 位小写 hex 并持久化（`Math.random` 拼接即可，无需 crypto）。
  `utils/wxlogin.js` 的 `getWxid()` 负责读取/生成，`silentLogin()` 负责
  `getWxid() → wx.login（Promise 化，fail 时 reject）→ rpc('auth.wx_login', {code, wxid})`，resolve user。
- **成功**：返回 `<user>` 对象（与 `auth.login` 同形态，见 §1.5），并 `Set-Cookie: aivideo_user=<token>`
  （现有 utils/rpc.js 手动 cookie jar 自动解析持久化，无需改 rpc.js）。
- **失败错误码**：

| code | 含义 |
| --- | --- |
| `503` | 账户系统未启用或微信登录未配置 |
| `400` | wxid 非法（不是 24 位小写 hex）/ code 为空 |
| `401` | code 换取失败 / 账号停用 |
| `502` | 微信接口异常 |

- **后端环境变量**（小程序无需关心，只传 code+wxid）：
  - `WX_APPID` / `WX_SECRET`：生产用小程序 AppID/AppSecret 走微信 `code2Session` 换取 openid，按 openid 建号/登录；
  - `AIVIDEO_WX_DEV_LOGIN`：本地开发降级开关——不走 code2Session，直接按 wxid 建号/登录（mock 同此语义）。

**静默登录动线（启动 / 401 → 静默 → 兜底表单）**：

1. 启动 `app.js onLaunch`：`auth.me` 返回 `required===true && !user` → 先 `silentLogin()`；
   成功 → `wx.reLaunch('/pages/index/index')`（fail 兜底 redirectTo）；失败 → 才 reLaunch 登录页。
   网络 / `auth.me` 失败仍不拦截（后续 401 由 rpc 层处理）。
2. 运行期 401：rpc 层清会话并跳登录页（§1.2，不变）。
3. 登录页 `onLoad`：先展示「微信身份自动登录中…」loading 态并调 `silentLogin()`；
   成功 → `wx.redirectTo('/pages/index/index')`；失败 → 隐藏 loading、展示账号密码表单兜底，
   表单上方说明「微信自动登录不可用时才需账号密码」。服务地址修改入口与返回保留。
4. mock（`dev/mock-server.js --auth`）已实现 `auth.wx_login`（public 方法）：按 wxid 内存创建/复用
   `wx_<wxid>` 用户，Cookie 为 `wxtoken_<wxid>`（`mocktoken` 仍兼容）——**--auth 模式可静默登录，不再必须 demo 密码**。

---

## 2. 方法表（METHODS，end/server.py L4108-4149）

小程序只用下列方法；`admin.*`、`projects.logs/replay`（admin_only）、画布编辑类
（save_content/retouch/rerun/set_asset_image/script_revision.*）一期不用。

### 2.1 projects.create（L3323-3403）

- 参数：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `brief` | string | 必填（除非传 `start`）。一句话需求。空 → `400「先选一个方向」` |
| `model` | string | 可选，文本模型 id（`config.get.models`），缺省用服务端默认 |
| `template` | string | 可选，模板 id（`config.get.templates`） |
| `soundtrack` | string | `'off'`（默认）或 `'narration'`（千问旁白） |
| `mode` | string | 可选，`'fast'`（快出）/`'refine'`（精修，**服务端默认**）。小程序默认传 `fast`。存 `project["mode"]`，tick/get/list 视图回带；见仓库 `docs/gate-policy.md §1` |
| `aspect` | string | 可选，客户端画幅提示（`16:9/9:16/21:9`），供服务端 intake 自动答画幅用；服务端未消费时按策略表默认答（集成注意，见 §5） |
| `hook_required` | bool | 可选，前 10 秒钩子，默认 false；广告/短剧建议 true |
| `route_pack` | string | **新项目必选**（P3 决策，见 §2.14）。取值只能是 `video.packs.list` 投影里的包 id，**客户端不得自己写包名列表**。两种拒绝：① 该端可见包 ≥2 而不传/空串 → `400` + `data.code="ROUTE_PACK_REQUIRED"`；② 传了本端不可见的包（`deprecated` 的 `minih3-15`、别的端专属包、未上架的包）→ `400「这条路线现在不能选：X」`。**唯一例外**：该端只有 1 条可见包时（如 `mini` 只有 `wan3-30`）可以省略，服务端自动落那条唯一包——"必选"的规则是「多包才强制点」，不是「每个端都要多点一下」 |
| `client` | string | 可选，本端标识，小程序固定传 `'mini'`；服务端用它过滤路线（缺省按 `basic`） |
| `materials` | array | 可选，≤8 张图（**现网交付上限**，与路线包的 `limits.ref.image` 厂商天花板、投影 `ref_slots.image` 是三个口径，见 §2.13），每项 `{filename, narration, data_base64}`；单张 ≤8MB（413「图片太大」），支持 `data:` 前缀 |
| `debug_llm`/`debug_stop` | - | 调试用，小程序未暴露时不传 |

- 返回：**完整 public_view**（见 2.4）。初始 `status:'drilling'`、`progress.phase:'drill_think'`、`stage:'正在想方向'`。
- 创建即自动开始「立项钻问」（start_drill），无需再调别的。
- 错误：400（brief 空/素材格式）、413（图片太大）。
- **客户端图素材（首页上传）**：`utils/materials.js` 纯函数负责标签与光标插入。选图后在 brief **记忆光标处**插入
  `【U<n> <title>】`（title 规则同 `end/intake.material_title`：保留字母数字/空格/`_-—`/中文、≤24 字），
  删除素材时移除标签并按剩余顺序重编号 U1..Un；创建时 `materials=buildCreateMaterials(...)`（三字段）。
  服务端/mock 的 `rewrite_brief_material_tokens` 会把 `【filename】/【stem】/【U<n> title】` 归一为官方 `【U<n> title】`。
  光标记忆对齐 web 首页「文件框夺焦后仍落在光标处」：textarea `bindinput/bindblur` 记 `detail.cursor`，插入后 `cursor` 绑定落到标签后。

### 2.2 projects.list（L3225-3228）

- 参数：`{}`。返回：**数组**，`menu_view` 行，按 `created_at DESC`（end/store_rows.py L54）。
- 每行字段（L535-551）：`id, brief, title, status, stage, error, created_at, started_at, updated_at, finished_at,
  debug_llm, debug_stop, progress(含 crew/active_role), worker_state, worker_kind`（waiting 时另有 `worker_wait_position`）。
- **没有** `has_video`、`video_url`、`question`、`messages`。历史列表判「已完成」：
  `status==='done' && progress.phase==='done'`（有片）；`done + prompts_ready` 只是提示词就绪（见 §3）。
- require 模式下只返回当前用户的项目。

### 2.3 projects.tick（L3235-3281）——轻量轮询主力

- 参数：`{id}`。id 非法/不存在/已删除/非本人 → `404「没有这个项目」`。
- 返回字段（**tick 与 public_view 的差异是高频坑**）：

```
id, brief, title, status, stage, error, events, tasks,
created_at, started_at, updated_at, finished_at, prompt_id,
video_file, has_video, has_spec, mode, model, model_label, template, template_label,
debug_llm, debug_stop, progress, can_reply, question,
generation_hold, render_recovery, option_effects, content_revision,
worker_state, worker_kind, worker_queue
```

- **tick 没有**：`messages`、`script`、`storyboard`、`image_prompts`、`assets`、`shots`、`nodes`、`images`、`clips`、
  `materials`、`video_url`、`video_download_url`、`board_url`、`semantic`、`deliverables`、`traces` 等重字段。
- `progress` = 存储的 progress + `crew`（6 个角色固定数组）+ `active_role`（end/crew.py L57-65）。内含：
  `percent, phase, message, current, total, debug_llm, debug_stop, soundtrack, lock_machine, pipeline, question, calls, …`。
- `question` = `_storyboard_question(project)`（L448-470）：取 `progress.question`，
  仅当 `status==='gate' && !pipeline.passed && pipeline.current==='storyboard' && needs_human(report)` 时
  把 options 覆写为 `[FILL]`（分镜是空的/无草稿）或 `[COMPLETE]`。
- **tick 没有 messages 时选项从哪里拿**（关键）：
  - `lock_wait`、`gate_*`：`progress.question` 已写入，tick 的 `question.options` 可直接用；
  - `drill_wait`、`aspect_wait`：服务端**不写** `progress.question`（L1871-1881、L2080-2090），
    选项只存在于 `messages` 最后一条 assistant 消息里 → **必须调 `projects.get` 取 messages**；
    aspect_wait 的选项是固定的 `["16:9","9:16","21:9","其他"]`（L2074），可直接合成；
  - 注意 `remember()` 合并 progress 时**保留旧 question**（L398-401）：drill_wait/aspect_wait/prompts_ready 时
    tick.question 可能是**上一阶段残留**，不可盲信，一律以 phase 为准（见 §5 决策表）。
- `worker_queue`：全队列快照（L513-525），行如 `{id, worker_state:'running'|'waiting', worker_kind, worker_wait_position?}`，
  可用于历史列表同步排队状态。`worker_state` 三态：`''`（不在队列）/`'waiting'`/`'running'`（end/task_queue/queue.py L123-163）。
- `events`：`[{at, message}]` 全量（可能很长），autopilot 只取最近 30 条。
- `tasks`：`[{id, kind, title, duration, state, detail}]`（end/workflow_from_spec.py L408-470）；
  `kind ∈ image|video|join|audio|subtitles`；`state ∈ pending|running|done|paused|muted`。
- `content_revision`：内容指纹（剧本/分镜/媒体变化会变，progress 变化**不**变）。
  web 端用它决定是否重拉 `projects.get`（front/app.js L2517-2523），小程序同理。

### 2.4 projects.get（L3231-3232）——完整视图 public_view（L554-632）

- 参数：`{id}`。返回 tick 的全部字段**再加**：

```
messages, can_reply, script, storyboard, image_prompts, assets, shots,
has_workflow, has_spec, has_board, board_url, has_video, video_url, video_download_url,
images, clips, materials, semantic, semantic_scope, semantic_status,
delivery_semantic_review:'retired', delivery_blocks_render:false,
nodes, debug_files, debug_trace, traces, deliverables, content_revision, …
```

- `messages`：`[{role:'user'|'assistant', content, options?, choice_kind?, cards?}]`。
  assistant 消息可带 `options`（字符串数组）；`_shown_messages`（L473-502）会在机检失败时把最后一条的
  `["继续"]` 改写为 `[ASSET_REVISE]`，分镜场景再按草稿有无改写为 `[FILL]`/`[COMPLETE]`/`[ASSET_REVISE, STORYBOARD_KEEP]`。
- 取「最后一条带选项的 assistant 消息」的规则（front/app.js L1123-1137）：从后往前找第一条 assistant，
  它有 options 就用它，**没有就返回 null**（不再往前翻）。
- `video_url`/`video_download_url`：见 §6。`board_url`：`/media/projects/{id}/board`（有看板才有）。
- 此接口会装配画布/媒体，**较重**：只在需要 messages/正文/媒体时调，轮询一律用 tick。

### 2.5 projects.send_message（L3445-3498）

- 参数：`{id, text, model?}`。`text` 去空白后为空 → `400「先回答这一个问题」`。
- 前置：`can_reply(project)` 为假 → `409「还在想上一句，或这条片子已经开始做了」`。
- 行为按 phase 分流：
  - `lock_wait` → `answer_lock`：**只接受当前 question.options 里的原文**（空白归一后精确匹配，locks.py L446-517）；
    答错会原样重问（reply 换成错误提示）。`duration` 问接受「45秒」或纯数字；`seam` 问接受「、」分隔的多个选项原文。
  - `status==='gate'` → `answer_gate`（L1294-1513，选项语义见 §5.3）。
  - `aspect_wait` → text 必须是 `16:9/9:16/21:9`，或含「画幅：XX」可被 `locked_aspect` 解析；
    否则重问（options 固定四选）。答对后写画幅 → 若 text 含出片指令（`wants_render`）直接出片，否则进 `prompts_ready`。
  - `prompts_ready` → text 命中 `wants_render`（「出图/出片/出图出片/生成图片/跑图」，且不含「不出图」等否定词，locks.py L12-13、L126-130）
    → 触发出片；否则回一条「提示词已经就绪…」assistant 消息。
  - 其余（drill_wait 等）→ 追加用户消息并重新 `start_drill`。
- 返回：**完整 public_view**（可立即用来更新 UI，不必等下一次 tick）。
- 自动回答统一走此方法；**出片优先用 `projects.render`**（更显式、可拿 409 data）。

### 2.6 projects.render（L3501-3507）

- 参数：`{id}`。
- 允许条件（三选一）：`prompts_ready`；`status==='drilling' && phase==='aspect_wait'`；`render_recovery==='projects.render'`。
  否则 `409「提示词还没就绪」`。
- 内部 `_start_explicit_render`（L2102-2179）还可能：
  - **路线不出片** → 返回「Seedance 只交付提示词。不出图。」视图（不出片）。判据是路线包能力位，
    **不是模型锁值**：`caps.render_allowed === false` 或 `caps.deliver_prompts_only === true`
    （= `video.packs.list` 投影里同名的两个布尔位，见 §2.13）。旧口径「模型锁非 h3 → 只交付提示词」
    已作废（P3-C 起 `locks.model` 只是翻译给闸门用的兼容格）；
  - 画幅未锁 → 转 `aspect_wait`（返回 public_view，**不是错误**）；
  - 技术校验不过 → `409`，`data:{reason:'technical_block', owner, render:false, technical:true,
    generation_hold?:'technical', recovery?:'projects.render'}`，并把项目置为 `gate/gate_machine`（L2129-2135）。
- 成功：`status:'building'`、`phase:'building'`，随后渲染线程推进 `rendering`。返回 public_view。

### 2.7 projects.pause / resume / reset（L3510-3521、L2601-2726）

| 方法 | 前置 | 失败 | 效果 |
| --- | --- | --- | --- |
| `projects.pause` | `status ∈ writing / building / rendering`（PAUSABLE_STATUSES，L144） | 409「现在还不能暂停」 | `status:'paused'`、`phase:'paused'`、`progress.paused_from` 记录原状态 |
| `projects.resume` | `status==='paused'` | 409「现在没有暂停」；分镜与出片冲突时 409 冲突文案；paused_from 出片但无 spec → 409「提示词还没写完，不能继续出片」 | 恢复原流程（可能回 writing/rendering/aspect_wait/prompts_ready） |
| `projects.reset` | `status ∈ paused / error` | 409「只有暂停或失败的步骤可以重置」 | 重置当前出片步骤并重新 rendering（`phase:'images'`）；等价 `reset_current_step`：清 `run_state.paused_by`、该步 `epoch+1` |

- 三者参数均 `{id}`，返回 public_view。
- Autopilot 的 `pause()/resume()` 映射 pause/resume；`retry()` 见 §5.4。
- **`paused` 有两种，视图分不出来**（案例 5695a4053fc5）：渲染循环把「是谁暂停的」写进
  项目目录的 `run_state.json` → 字段 `paused_by ∈ '' | 'user' | 'failure'`
  （`end/render_loop.py` 的 `mark_user_pause` / `pause_for_failure` / `reset_current_step`）。
  - `paused_by='failure'`：某个出片子任务（生图/出镜）上游瞬时失败，`status='paused'`、
    `error` 仍为 null、`progress.phase='paused'`。**恢复动作是 `projects.reset`**
    （重置当前失败步、该步 `epoch+1`、清空 `paused_by`，已完成步骤不重跑、不重复计费）；
    `projects.reset` 前置就是 `status ∈ paused|error`，暂停态可用。
  - `paused_by='user'`：用户手动暂停。**任何自动策略都不得 resume/reset 它**（服务端 fast 表
    只返回 `wait_human`），只有用户点「继续」才走 `projects.resume`。
  - 客户端不需要自己读 `run_state.json`（也读不到）：把 `paused` 交给 `policy.decide`（§2.12），
    服务端按 `paused_by` 决定「有界重置重试」还是「交人工」。

### 2.8 projects.delete（L3406-3442）

- 参数：`{id}`。返回 `{ok:true, id}`。
- 正在出片/排队/有在途 RPC → `409「项目正在停止出片，请稍后重试删除」`（可稍后重试）；不存在 → 404。
- 删除后一切按 id 的调用都 404（墓碑机制）。

### 2.9 projects.media_urls（L3284-3294）

- 参数：`{id}`。返回：

```json
{ "id": "…", "video_url": "/media/projects/…/video", "video_download_url": "/media/projects/…/video?download=1",
  "has_video": true, "clips": [ { "id": "S01", "name": "S01.mp4", "url": "…", "download_url": "…" } ] }
```

- 只重新签名/给出地址，不上传。配置对象存储时 url 可能是绝对 http(s) 签名地址（见 §6）。
- **onDone 前必调**：tick 只有 `has_video`，没有 `video_url`。

### 2.10 config.get（L3103-3125）

- 参数：`{}`。返回（audience:'any'，无需登录）：

```
debug_llm, debug_trace, model(默认文本模型id), models:[{id,label}],
template(默认模板id), templates:[{id,label}], minimax_video, …
```

  鉴权生效且非 admin 时，`minimax_base_url/qwen_env/debug_llm_env/debug_trace_env` 被剔除（D8）。
- 小程序用途：index 页可选模型/模板下拉；一期可只用默认值，不传 model/template。

### 2.11 brief.optimize（L3192-3222，存在）

- 参数：`{text, type?}`。`type ∈ commercial(默认)|comic|short_drama|other`。
- 返回：`{text: 优化后brief, type}`。同步一次 LLM，服务端 14s 超时（< 客户端 20s）。
- 错误：400「先写几句想拍什么」/「暂不支持这个视频类型：X」；502「优化失败：…」。
- 供 index 页「优化一下」类按钮使用；**小程序一期未接入该按钮**（可选增强，mock 已实现该方法）。
  如接入：失败不阻塞创建（可直接用原文）。

### 2.12 policy.decide（门策略决策，瘦执行器的决策大脑）

> 设计契约见仓库 `docs/gate-policy.md`（§2 directive / §6 客户端职责 / §7 矩阵）；
> 策略表是数据 `config/gate_policy.json`（`refine`/`fast` 两张表），服务端通用解释器按表行匹配。
> **客户端不再内置硬编码决策矩阵**，停点决策全部走此方法。

- 参数：`{ id }`（项目 id，走现有 ownership 门；非本人/不存在 → 404）。**需会话**（非 public）。
- 返回 directive（形态严格如下）：

```json
{ "rule_id": "fast-script-exhausted", "note": "…中文…",
  "wait_human": false, "rpc": "projects.send_message",
  "params": { "text": "保持原稿" }, "budget_left": 0 }
```

  - `wait_human===true` 时 `rpc=null`：客户端展示问题卡片等人答（refine 的人工门、手动模式）。
  - `rpc` 非空：客户端用现有公开 RPC 执行，`params` 已含所需字段，**客户端只补 `id`**：
    `rpc(directive.rpc, Object.assign({id}, directive.params))`。
  - `error===true`（可选）：有界硬错误，客户端错误卡 + 重试。
  - `note` 必填中文（可阅读/可审查）；`rule_id` 命中表行 id；`budget_left` 剩余预算（无预算为 null）。
- 服务端在 decide 内维护预算/去重/看门狗，写回 `progress.pipeline.policy`；
  sig = hash(status+phase+question_id+options.join)，**同 sig 同 rule 重复 decide 幂等返回同 directive 不增计数**。
- **失败暂停的 sig 例外**：当 `render_failed` 为真时 sig 追加 `|render:<render_step>|epoch:<render_epoch>`
  （取自 `run_state.json` 的 `current_step` 与该步 `epoch`）。因为 `projects.reset` 会把该步
  `epoch+1`，同一步再次失败就是**新停点**——这样 fast 表 `budget.model` 才真的会耗尽，
  有界重试才会落到错误卡，而不是「同 sig 幂等」无限重置（无限重置 = 无限重复付费）。
- 服务端事实（`end/gate_policy.py normalize`，docs §4）里与渲染相关的三个：
  `render_failed`（= `status==='paused'` 且 `run_state.paused_by==='failure'`；
  **用户手动暂停 `paused_by='user'` 恒为 false**）、`render_step`（失败的那一步 id）、
  `render_epoch`（该步被重置的次数；仅参与 sig）。
- 对应表行（`config/gate_policy.json` → `fast`，紧跟看门狗两行之后）：
  - `fast-render-failed-retry`：`when{status:'paused', render_failed:true, has_video:false}`
    → `do{rpc:'projects.reset'}`，`budget.model=2`，`fallback:'fast-render-failed-error'`。
    已完成步骤不重跑不重复计费；`has_video:false` 是硬保护——**已有成片时绝不自动重置重烧**，
    由 `fast-done` 先交付。
  - `fast-render-failed-error`：同 `when` → `do{error:true}`，同一渲染步连续失败超预算后
    转**有界错误卡**（客户端按 §5.5 同键只 `onError` 一次；用户可手动重试）。
- fast 表**不允许静默停**：末行 `fast-unmatched-human`（`when{status:{not:{in:[drilling,
  writing,building,rendering]}}}` → `wait_human`）兜住一切真·未知停点（含用户手动暂停、
  `done` 却没有成片）；推进中的四个状态由看门狗行 `fast-write-stall-pause/resume` 有界处理。
  若解释器连一行都没命中，也返回 `wait_human=true` 且 `rpc=null`（`rule_id` 空串、不写事件流）。
- 每次 decide 把 `{rule_id, note, rpc, at}` 追加进项目 events/决策日志（可审查回放）。
- 人工审查 CLI（仓库侧，非客户端）：
  `python -m end.gate_policy --explain <录制的 view.json> --mode fast --folder data/web_projects/<id>`
  —— `--folder` 会读该项目 `run_state.json` 出 `render_failed/render_step/render_epoch` 事实，
  直接打印命中的表行（复核案例 5695a4053fc5 这类渲染暂停停点用）。
- mock（`dev/mock-server.js`）已实现该方法（自包含联调）：按脚本状态返回 fast directive，
  intake 自动答默认、script/suspect 接受文本、gate 耗尽 keep、retired→render、technical 返修一次、
  prompts_ready→render、`has_video`→`fast-done`、失败暂停→`fast-render-failed-retry/error`、
  其余（含用户手动暂停）`fast-unmatched-human` wait_human；refine 模式人工门 wait_human。
  mock 用内存字段 `p.runState = {paused_by, current_step, epoch}` 等价真实 `run_state.json`，
  演练关键词：brief 含「模拟生图失败」（首次子任务失败，reset 后成功到 has_video）、
  「模拟生图必败」（每次尝试都失败 → 2 次 reset 后 error directive）。真实表由服务端解释。

### 2.14 `route_pack` 必选（P3 决策）与稳定错误标记

立项必须显式选一条出镜路线。**理由**：段数（`ceil(总时长 / unit_max)`）、画幅、参考配额、字数预算、
出片与否全都由路线决定——不选就发出去，等于让服务端替你决定这些数字，而"没选就落默认包"正是
本仓库一路在消灭的静默推断（同 `pending_question` 的 no inferred default、画幅不默认竖屏）。

服务端返回的稳定标记（**客户端只认 `data.code`，不匹配文案**）：

```json
{"code": 400,
 "message": "先选出镜路线：…（文案会变，别依赖）",
 "data": {"code": "ROUTE_PACK_REQUIRED", "field": "route_pack", "client": "basic"}}
```

| `data.code` | 含义 | 客户端应做 |
| --- | --- | --- |
| `ROUTE_PACK_REQUIRED` | 该端有多条可见包但没选 | 聚焦路线下拉 + 提示"先选出镜路线"，保持发送禁用 |
| （无 `data.code`，message 含「这条路线现在不能选」） | 传了本端不可见的包 | 重新拉 `video.packs.list`，不要重试同一个包 |

三条边界：

1. **单包端可省略**：`packs.length === 1` 时服务端自动落那条唯一包，不报错。前端同样按投影长度判定，
   不写死包名。
2. **只约束新立项**：历史项目（194 份 `locks.json` 只有 `""` 与 `h3`）读取时仍按默认包解释，
   不追溯、不报错。**读取兼容 ≠ 写入放行**，这是两条分开的代码路径。
3. **立项后不改**：路线写进 `locks.route.pack` 后只读。换路线意味着重算单元划分/段缝/预算，
   不在本契约里提供入口。

### 2.13 video.packs.list（路线投影，P3-C 新增；audience:'any'，无需登录）

- 参数：`{client}`。小程序固定传 `'mini'`（未知端 → `400「没有「X」这个端的路线表」`）。
- 返回：`{client, default, packs:[row]}`，`row` 的**每个字段都来自 `config/route_packs.json`**
  （解析器 = 仓库根 `pack_resolver.py`，服务端只做投影），客户端一律照着渲染，**不许自带数字**：

```json
{"client": "mini", "default": "wan3-30", "packs": [
  {"id": "wan3-30", "label": "万相 3.0 · 30 秒",
   "desc": "= 今天的 h3 锁语义（出片走 Wan 3.0，壳用 wan7）。",
   "badge": "默认", "price_hint": "480P 现网档",
   "unit_seconds": [2, 30], "smart_duration": true,
   "total_presets": [15, 30],
   "ref_slots": {"image": 9, "video": 5, "audio": 5},
   "resolutions": ["480P", "720P", "1080P"], "ratios": ["16:9", "9:16", "1:1", "adaptive"],
   "render_allowed": true, "deliver_prompts_only": false, "tier": "paid"}
]}
```

- 字段口径（三件事必须分清，别再混成一套）：
  | 字段 | 含义 | 不是 |
  | --- | --- | --- |
  | `unit_seconds` | **单段**上限窗 `[min,max]`（`smart_duration=true` 表示厂商允许让模型自择） | 成片总时长 |
  | `total_presets` | **成片总时长**预设（前端按钮就渲染这个数组）。可以大于 `unit_seconds[1]`——那意味着必然多段 | 单段上限 |
  | `ref_slots` | 这条路线**在 UI 上给的参考位**（现网交付能力） | 厂商天花板 `limits.ref.image`（不在本投影里） |
- **过滤规则（status 语义）**：只有 `status === "active"` 且 `clients` 含本端的包才出现。
  `base`（内部底座）、`new`（已上架未开放；`happywan-45` 已于 P3 转 `active`——机检与上传张数都按**交付能力** `min(厂商天花板, 8)` 取值，所以选它不会拿到一个兑现不了的参考位配额
  一次挂几十张参考的路线）、`deprecated`（已弃用，如 `minih3-15`，任何端都不出）、
  `removed` 全部过滤。`default` 是「空锁值翻出来的那条包」，由数据侧 `alias_of[""]` 决定，客户端不写死。
- **读不到包表 → `503`「路线表读不到，暂时不能选路线（…）」**。这是红线：服务端**不会**回落一份
  硬编码路线列表，客户端也**不要**自己兜一份，更**不许**"按默认立项"——`projects.create` 此时同样不会
  替你猜包，会一并失败。正确表现是发送区禁用 + 提示"路线列表读不到"，等表可读再发。
- 小程序一期要求（移动端上游本就弱，不要求做选择器）：
  1. 能显示**当前路线**（`default` 那条的 `label` + `badge`，或 `projects.create` 之后
     视图里的 `progress.route_pack` 回指的那条）；
  2. **不写死秒数**：时长输入的建议值/预设取 `total_presets` 与 `unit_seconds`；
  3. `render_allowed === false` 的包 → 文案说「只交付提示词」，不要说「模型不支持」。
- mock（`dev/mock-server.js`）已实现该方法（自包含联调）：返回与上同形的投影，
  `duration` 一问的建议值也从这张表算。真实表由服务端投影。

---

## 3. 状态机

### 3.1 status 全枚举（以源码 remember() 写入为准）

| status | 含义 | 典型 phase |
| --- | --- | --- |
| `drilling` | 立项钻问/锁定中 | drill_think、drill_wait、lock_wait、aspect_wait |
| `writing` | 写剧本/分镜/提示词（含各阶段返修） | writing |
| `building` | 已点出片，准备出片 | building |
| `gate` | 停在某个门，等人回答 | gate_intel/gate_script/gate_asset/gate_storyboard/gate_seam/gate_feed/gate_machine/gate_fail |
| `rendering` | 出片中（生图/出镜/拼接/声轨/字幕） | images、videos、join、audio、subtitles、retry、reconnect |
| `paused` | 用户暂停 | paused（progress.paused_from 记原状态） |
| `done` | 终态之一：**提示词就绪**或**成片完成**，靠 phase 区分 | prompts_ready / done / intent_debug / prompt_debug / image_debug |
| `error` | 失败终态 | error（或保留原 phase），error 字段有文案 |

**没有 `finished` 这个 status**（任务提示中的猜测不成立，源码无此值）。
`done` 不等于有片：`done+prompts_ready` 只是提示词就绪；`done+done` 才是成片完成。

### 3.2 phase 全枚举（源码出现过的值）

- 钻问/锁定：`drill_think`、`drill_wait`、`lock_wait`、`aspect_wait`
- 写作：`writing`、`building`
- 门：`gate_intel`(recon)、`gate_script`、`gate_asset`、`gate_storyboard`、`gate_seam`、`gate_feed`、
  `gate_machine`(机检/技术校验)、`gate_fail`(兜底)（end/stage_gates.py L52-59、L136-140）
- 出片：`images`(生图)、`videos`(出镜)、`join`(拼接)、`audio`(声轨)、`subtitles`(字幕)、`done`(成片)、
  `retry`/`reconnect`(出片服务重试/重连，end/render_loop.py、end/comfy_loop.py)
- 停点：`prompts_ready`、`paused`、`error`
- Debug（小程序未开调试时不会遇到）：`intent_debug`、`prompt_debug`、`image_debug`、`llm_debug`(旧)、`prompt`(retouch)
- 空串 `''`：初始/旧数据兜底。

`phaseLabel/statusLabel` 按上表给中文文案；未知值兜底原文。

### 3.3 关键判定（end/server.py L281-306）

```python
_phase(project)      = project.progress.phase or ''
prompts_ready(p)     = p.status == 'done' and phase == 'prompts_ready'
can_reply(p)         = (status=='drilling' and phase in {drill_wait, aspect_wait, lock_wait})
                    or (status=='gate' and phase.startswith('gate_'))
                    or prompts_ready(p)
```

- **prompts_ready 定义**：`status==='done' && phase==='prompts_ready'`（精确）。
- **has_video 判定**（tick L3244-3249 / public_view L602-603）：
  `video_file` 非空、是纯文件名、且 `projects/{id}/outputs/{video_file}` 真实存在。
  media_urls 的 `has_video = bool(video_url)`。
- **generation_hold**（L1200-1203）：`'technical'` 表示出图前技术校验停点（status gate + pipeline.generation_hold technical）；否则 `''`。
- **render_recovery**（L1206-1207、L628）：值为 `'projects.render'` 或 `''`。
  为 `'projects.render'` 时代表「语义审查已废止的交付门」或「技术停点」，**明确调 projects.render 才是恢复路径**。
- **option_effects**（L1228-1263）：`{选项文案: {effect, reason?, render, recovery?}}`，可能含通配 `'*'`。
  `effect==='reject'` 的选项**点了也没用**（send_message 会 409 拒绝，data.recovery='projects.render'）。
  前端参照 front/app.js L1139-1156：精确匹配优先，其次 `'*'`。
- `progress.pipeline` 关键字段：`current`(recon/script/asset/storyboard/seam/feed)、`passed`(bool)、
  `action`(wait/write/rewrite/…)、`report`/`repair`(机检报告)、`check`('machine')、
  `semantic_scope`('script'|'delivery')、`semantic_status`(passed/suspect/failed/blocked)、
  `generation_hold`('technical')、`retry_write`、`repairs`/`auto_retries`(自动返修计数)。

### 3.4 门（gate）选项字面值常量（务必原样使用）

| 常量 | 字面值 | 出处 |
| --- | --- | --- |
| `ASSET_REVISE` | `根据建议修改` | end/stage_runner.py L1672 |
| `STORYBOARD_KEEP` | `先用这一稿继续` | end/stage_runner.py L1673 |
| `FILL` | `补写分镜` | storyboard_contract.py L12 |
| `COMPLETE` | `补全` | storyboard_contract.py L13 |
| `STYLE_RECOMMEND` | `按你的推荐走` | locks.py L15 |
| 出片指令 | `出图出片/生成图片/跑图/出片/出图` | locks.py L12（wants_render） |
| 画幅 | `16:9 / 9:16 / 21:9`（+问句里的`其他`） | locks.py L11、server L2074 |

各门常见 options（源码归纳）：

- 剧本门机检过：`["继续","精修"]`；语义 passed 同；语义 suspect：`["接受可疑项并继续","根据建议修改"]`；
  语义 failed：`["再审一次","根据建议修改"]`；blocked：`["根据建议修改"]`（end/script_review.py L1343-1357）。
  **suspect 时普通「继续」会被拒**（server L1475-1482「有可疑项。普通继续不能代替『接受可疑项并继续』。」）——
  拒绝方式是 `_repeat_gate` 原门重问（200 视图、reply 换拒绝文案），**非 409**（见 §5.2 说明）。
- 剧本候选（question.id='script_candidate'）：passed → `["采用这版剧本","保持原稿"]`；
  未过/需人工 → `["再修一次"?,"查看未采用候选"?,"保持原稿"]`（end/script_repair.py L206-269，修订有次数预算 MAX_ATTEMPTS）。
- 资产门过：`["继续"]`；recon 过：`["确认","继续"]`；分镜/投喂/衔接过：`["继续"]`（end/stage_gates.py L71-88）。
- 机检失败（asset/storyboard/feed）：`["根据建议修改"]`，分镜有草稿时追加 `"先用这一稿继续"`；
  分镜结构性失败（needs_human：分镜是空的/分镜未完成/镜头不一致）：无草稿 → `["补写分镜"]`，有草稿 → `["补全"]`
  （end/stage_gates.py L92-119、server L448-470）。
- 资产逐块修补（question.id='asset_repair_choice'）：`["仅允许摄影机移动"?,"允许按子区域切换机位"?,"补上「…」"…,"交给模型改这一块"]`
  （end/repair_units.py L300-301、L406-443）。**只接受给出的选项原文**（choice_action，server L1046-1050）。
- 剧本精修（question.id='script_revise'）：`["更贴我写的故事","产品信息写清楚","打斗再收着点","其他"]`（stage_runner L1671、L1682-1689）。
- 技术停点（gate_machine）：`["根据建议修改"]`（server L1146-1148）。
- 写失败门（retry_write）：`["继续"]`（stage_runner L2505）——此时「继续」= 再写一次，是推进。
- 交付语义门已废止（semantic_scope='delivery' 的 gate）：**所有选项 effect=reject**，`option_effects['*'].effect='reject'`，
  `render_recovery='projects.render'` → 只能调 projects.render（server L1266-1277）。

### 3.5 lock_wait 问题序列（`locks.py` 的 `pending_question`，按序逐个问）

`track → narration_kind(仅track③) → source → reference_mode(仅旧锁值 2.5 档才会问，见下) → aspect → duration → seam(仅需段缝) → style → combat → source_landed(仅热点)`

| question.id | kind | options 字面值 | 自动回答建议 |
| --- | --- | --- | --- |
| `track` | single | `① 国内剧 / ② 海外剧 / ③ 解说叙事 / ④ 其他` | 默认第一项；短剧/广告可按 brief 选 |
| `narration_kind` | single | `历史人物志 / 历史事件战役 / 科普知识解说` | 第一项 |
| `source` | single | `① 原创 / ② 改编 / ③ 对标爆款 / ④ 热点速成` | 默认 `① 原创`（第一项） |
| `aspect` | single | `16:9 / 9:16 / 21:9` | **用户选定画幅** |
| `duration` | number | `[]`（无选项） | 数字+秒。**建议值取自路线投影**（§2.13）：默认答 `total_presets` 里那一档，brief 写了时长就用 brief 的；**不要在客户端写死「15~60 秒」这类区间**——单段上限是 `unit_seconds[1]`，超它只是「会被拆成 ⌈总时长/上限⌉ 段」，不是不许写 |
| `seam` | multi | `① 末帧定格承接 / ② 换机位硬切 / ③ 空镜过渡 / ④ 技巧型转场` | 选 `① 末帧定格承接`（①② UI 互斥，单选①最稳） |
| `style` | cards | 首项 `按你的推荐走` + 各导演卡 title | **`按你的推荐走`** |
| `combat` | single | `R1 写实克制 / R2 商业高燃 / R3 玄幻大招` | `R1 写实克制`（第一项） |
| `source_landed` | single | `① 原创 / ③ 对标爆款` | 第一项 |

**铁律**：answer_lock 只接受选项原文（空白归一后精确相等），自造文案会被原样重问
（`locks.py` 的 `apply_selection`「这一问要选给出的选项。」）。

**`model` / `reference_mode` 这两道锁客户端不用管**（P3-C 口径）：
- 页面从不问模型。`projects.create` 传 `route_pack` 就是选路线；锁机侧那格由服务端按
  路线包翻译（`end/server.py` 的 `answer_lock` 兼容分支 + `pack_for_locks`），
  `locks.model` 从此只是**翻译格**，不再是用户可选项，也不是闸门判据（闸门读包 caps）。
- `reference_mode`（① 全能参考 / ② 首尾帧）**不是模型档位，是每次生成的取舍**：首尾帧与
  参考素材在所有路线上都是**客户端全局互斥**（`AI/qwen_api/video.py` 拼 media 时同请求直接报错，
  与厂商无关；`end/seam_ledger.py` 的 `_first_frame()` 也把 images 写死为空）。
  默认 **auto**（空串 = 由段缝账与素材决定），所以这道锁**不该当必填展示**：
  web 端把它渲染成「按默认继续」一问（`front/app.js` 的 `AUTO_LOCK_QUESTIONS`），
  小程序端一期只会在旧锁值 2.5 档碰到它——照实显示、答第一项即可。
  ⚠ 后端还差一处：`locks.py` 的 `pending_question`/`locks_ready` 仍把 reference_mode 挂在
  `model=="2.5"` 上当必填锁；摘掉之前，服务端 answer_lock 只能把非默认路线回落到默认锁值
  （否则会原地重问、项目卡死）。收尾前客户端别按「这道锁一定不问」写死流程。

---

## 4. tick 快照示例（节选，字段名以此为准）

```json
{
  "id": "ab12cd34ef56",
  "status": "gate",
  "stage": "剧本门",
  "error": null,
  "has_video": false,
  "video_file": "",
  "can_reply": true,
  "question": { "id": "script", "kind": "single",
    "reply": "剧本门。机检已过，没有打回项。继续才进入资产。…",
    "options": ["继续", "精修"], "cards": [] },
  "progress": {
    "percent": 30, "phase": "gate_script", "message": "选一个改法",
    "pipeline": { "current": "script", "passed": true, "action": "wait",
      "semantic_scope": "script", "semantic_status": "passed", "report": "" },
    "crew": [ {"id":"script","name":"编剧"}, … ], "active_role": "script"
  },
  "generation_hold": "",
  "render_recovery": "",
  "option_effects": {},
  "content_revision": "9f86d081…",
  "worker_state": "", "worker_kind": "",
  "events": [ {"at":"2026-12-02T21:15:43+08:00","message":"剧本门"} ],
  "tasks": [ {"id":"图1","kind":"image","title":"产品主体","duration":null,"state":"pending","detail":"MiniMax 生图"} ],
  "worker_queue": []
}
```

时间字段均为 ISO8601 带时区偏移（`now()`，server L167-168），`timeAgo` 直接 `new Date(iso)` 可解析。
项目 id：12 位小写 hex（`valid_id`，L171-172）。

---

## 5. 自动驾驶瘦执行器（决策已移服务端 policy.decide）

> **改造**：客户端不再内置硬编码停点决策矩阵（旧 §5.1 优先级总表、§5.2 选项优先级、§5.3 gate 分场景
> 细则全部移到服务端声明式门策略表）。策略是**数据**，见仓库 `docs/gate-policy.md`（设计契约）与
> `config/gate_policy.json`（fast/refine 两张表）；服务端通用解释器经 `policy.decide`（§2.12）给出决策。
> `utils/autopilot.js` 只做**瘦执行器**。下文 §5.2/§5.3 的选项语义保留为**服务端 fast 表参考**（客户端不再实现）。

输入：每次 `projects.tick` 快照（必要时补 `projects.get`，仅用于 pendingQuestion 展示）。输出：至多一个动作。
`manual===true` 时**不调 decide 自动执行**，只把 `pendingQuestion` 交给页面，等 `answer(text)`；
但 `has_video→onDone`、`error→onError` 的判定仍然生效。

### 5.1 瘦执行器流程（自上而下，命中即执行，每轮只做一个动作）

| # | 条件（按 tick 快照） | 动作 |
| --- | --- | --- |
| 1 | `has_video === true` | 调 `projects.media_urls` → 拼绝对地址 → `onDone({id, videoUrl})`，停轮询 |
| 2 | `status === 'error'` | `onError(Error(error字段))`，停自动决策；等 `retry()`（见 5.4） |
| 3 | `status === 'paused'` | **不自己判断是谁暂停的**：低频（约 15s 窗口）问一次 `policy.decide`，由服务端按 `run_state.paused_by` 分流——瞬时失败→`projects.reset` 有界重试；用户手动暂停→`wait_human` 不动作。客户端**绝不**擅自 `projects.resume`/`projects.reset`（`resume()` 只响应用户点「继续」） |
| 4 | `status==='done' && phase==='done'` 但 `has_video===false` | 异常态：调 `projects.media_urls` 核实；仍无 → onError（文件缺失） |
| 5 | `manual===true` 或熔断（loopBreak） | 不调 decide；pendingQuestion 交页面，「可出片」canRender 交页面按钮 |
| 6 | `can_reply`（含 drill/lock/aspect/prompts_ready）或 `status==='gate'`（phase gate_*） | 调 `policy.decide({id})`，按返回 directive 执行（见下） |
| 7 | 其余（drill_think/writing/building/rendering） | 等待，不动作（writing/building 超 240s 由服务端看门狗行给 `projects.pause`/`projects.resume`，见第 3 行的低频 decide） |

**directive 执行**（`policy.decide` 返回，形态见 §2.12 / docs/gate-policy.md §2）：

- `wait_human===true`（或 `rpc` 为空）：不自动执行，`pendingQuestion` 交页面等人答；
- `rpc` 非空：执行 `rpc(directive.rpc, Object.assign({id}, directive.params))`（params 已含所需字段，
  客户端只补 id）；把 `{rule_id, note}` 与执行内容记入 `answers` 决策日志（页面 chips 展示 note）。
  `rpc==='projects.render'` 仍经 render 一次保护（5.5）；
- `error===true`：有界硬错误 → `onError`（错误卡 + 重试），同键只报一次。

> **集成注意（画幅）**：瘦执行器只向 decide 传 `{id}`，服务端不知道用户选定的画幅。小程序在
> `projects.create` 额外传 `aspect` 提示（mock 已消费，intake 画幅停点按它答）；真实服务端若不消费
> create.aspect，则画幅停点按 fast 表默认答（可能不是用户选定值）。集成者需与服务端约定：
> create 消费 aspect，或 decide 接受 aspect 提示，或 fast 表画幅行读取项目已存画幅。

### 5.2 选项优先级（服务端 fast 表参考；客户端不再实现，在 question.options 内先剔除 option_effects reject 项）

1. **与用户画幅一致的选项**（仅 aspect/aspect_wait 场景：`16:9|9:16|21:9` 等于用户选定值）；
2. **推进类选项**（按此先后）：
   `继续` > `接受可疑项并继续` > `确认` > `接受` > `按你的推荐走` >
   `先用这一稿继续`(STORYBOARD_KEEP) > `补全`(COMPLETE) > `补写分镜`(FILL) >
   `根据建议修改`(ASSET_REVISE) > `采用这版剧本` > `保持原稿`；
3. 以上都没有 → **第一个选项**。

说明：
- 「继续/确认/接受」在**机检已过**的门是推进；在写失败门（options 只有「继续」）也是推进（再写一次）。
- `接受可疑项并继续` 是剧本语义 suspect 时**唯一**能推进的接受类选项。普通「继续」会被**原门重问**：
  返回 200 视图（`_repeat_gate`，server L1065-1084、L1475-1482），reply 换成拒绝文案
  「有可疑项。普通继续不能代替『接受可疑项并继续』。」——**不是 409**；question.reply 变化产生新去重键，
  错误处理不要按 409 做回滚/熔断计数。
- 机检失败时 `根据建议修改`(ASSET_REVISE) 触发**按报告返修**（前进），不是回退；
  `先用这一稿继续`(STORYBOARD_KEEP) 仅在分镜有草稿时出现，直接置 passed 推进（更快但保留瑕疵）。
  自动模式建议优先 KEEP（有则选），无 KEEP 选 ASSET_REVISE；`补全/补写分镜` 是分镜结构性失败的正解（见 5.3）。
- `再审一次` 会再跑一次语义审查，可能原地循环 → 优先级排在推进类之后；仅当没有其它非 reject 选项时才选。
- `精修`、`再修一次`、`查看未采用候选` 属于绕路/消费预算项，自动模式**不主动选**，除非只剩它们。

### 5.3 gate 分场景细则（服务端 fast 表参考，与源码 answer_gate 对齐；客户端不再实现）

- **gate_machine / generation_hold==='technical'**：options 通常 `["根据建议修改"]` → 选它（technical_rewrite 返修）。
  **此时不要直接 projects.render**——技术块未修复会再次 409 technical_block。
  返修完成回到 prompts_ready/过门后再 render。`render_recovery` 此时虽为 'projects.render'，
  它只表示「修好后的恢复入口」，优先级表第 5 行要求「选项全 reject」才直接 render，technical 停点的
  `根据建议修改` effect 是 `technical_rewrite`（非 reject），所以走第 9 行回答。
- **分镜门结构性失败**（pipeline.current='storyboard'、!passed、report 命中 needs_human）：
  tick.question.options 已被服务端覆写为 `["补写分镜"]`（无草稿）或 `["补全"]`（有草稿）→ 直接选唯一项。
  这两个回答会重写/补全分镜（前进）。**不要**在此场景发「继续」。
- **分镜机检失败有草稿**：options `["根据建议修改","先用这一稿继续"]` → 自动选 `先用这一稿继续` 推进。
- **剧本候选门**（question.id='script_candidate'）：passed → `采用这版剧本`（晋升候选并重开剧本门）；
  未过 → 优先 `保持原稿`（回到剧本门，选项变 `["根据建议修改"]` 或 `["查看未采用候选"]`），
  再按优先级走 `根据建议修改`。**修订有预算**（MAX_ATTEMPTS），同一问题反复出现时按 5.5 去重/熔断，避免死循环。
- **资产逐块门**（question.id='asset_repair_choice'）：只接受选项原文；优先 `补上「…」` 类（本地短语修补，不耗模型），
  其次 `交给模型改这一块`；一块答完服务端自动问下一块（question.unit_id 变化 → 新的去重键）。
- **交付语义门**（semantic_scope='delivery'）：一切回答 409（data.recovery='projects.render'）→ 直接 projects.render。
- **gate 但 question 为空/残留**：以 `pipeline.current/passed` 兜底——passed 发「继续」；
  !passed 发「根据建议修改」；仍不确定 → `projects.get` 看 messages 最后一条 assistant 的 options。

### 5.4 error 与 retry()

- `status==='error'` → `onError`，error 文案取 tick.error。
- `retry()`：
  - `render_recovery === 'projects.render'` → 调 `projects.render`（技术停点/废止交付门的恢复入口）；
  - 否则 → 调 `projects.reset`（仅 paused/error 可用，重置当前步骤重新出片）。
  - reset 若 409（状态已变）→ 重新 tick 再决策。
- 出片中的网络抖动（retry/reconnect phase）不是 error，继续轮询。

### 5.5 去重、防重复 render、熔断（必须实现）

- **directive sig 去重**：去重键 = `directive.rule_id + '|' + sig`，sig 对齐服务端语义
  （`status + phase + question.id + options.join + pipeline.current + passed`，**不含 updated_at/events 长度**——
  服务端每次 decide 追加决策日志事件，若把 events 计入 sig 会把同停点误判为「已变化」而重复执行）。
  同 `rule_id+sig` 已执行 → **不重复执行**，等快照（sig）变化再决策。服务端 decide 自身也按 sig 幂等（docs §5）。
  directive.rpc 的返回本身就是新 public_view，可立即更新状态。
- **循环熔断（客户端兜底）**：服务端预算/去重是第一道；客户端另按 `rule_id+questionKey` 计数，
  同问题在状态变化后反复出现累计 ≥3 次仍原地 → 停止自动执行，把 pendingQuestion 交页面（等效 manual）
  并 onError/提示，防服务端异常时客户端死循环。
- **render 只触发一次**：维护 `renderRequested` 标志——
  - 调 projects.render 前置位；成功且 phase 离开 prompts_ready（进入 building/rendering）后保持；
  - render 返回 409（technical_block 等）→ 复位标志，允许返修后再次触发；
  - 项目重新回到 prompts_ready 且 `content_revision` 变化 → 复位标志（新内容允许再出片）。
  同一 content_revision 下绝不连续重复 render。
- **stop()**：清定时器 + 递增 generation token，使在途 tick 响应作废（参照 front/app.js watch.token 做法）。
- 401 由 rpc 层统一处理（清会话跳登录），autopilot 收到 401 错误直接停表。
- 404（项目被删）→ onError 并停表。

### 5.6 manual 模式与 answer(text)

- `manual===true`：不调 `policy.decide` 自动执行（5.1 第 5 行），也不自动 render；「可出片」canRender 交页面按钮。
- `pendingQuestion` 规范化：`{text: question.reply, options: question.options||[]}`；
  drill_wait/aspect_wait 时 tick.question 不可靠 → 用 projects.get 的 messages 合成（aspect_wait 可直接用固定四选项）。
- `answer(text)`：调 `projects.send_message`，记录 `answers.push({question, choice:text, at})`，用返回视图更新状态。
- `setManual(bool)` 切换；切回 auto 时立即按当前快照重新决策。

---

## 6. 媒体地址

### 6.1 地址形态（end/server.py L2434-2450、L2383-2431；end/http_transport.py L550-673）

| 资源 | 形态 |
| --- | --- |
| 成片播放 | `/media/projects/{id}/video`（**相对路径**）；配置对象存储时可能是绝对 `http(s)` 签名 URL（带 Expires 等查询参数） |
| 成片下载 | 同上 + `?download=1`（Content-Disposition: attachment） |
| 分镜片段 | `/media/projects/{id}/clips/{name}`（+`?download=1`），clips 数组含 `{id,name,url,download_url}` |
| 图片 | `/media/projects/{id}/images/{name}?v={mtime}`（v 是缓存版本号） |
| 看板 | `/media/projects/{id}/board`（HTML，小程序一期不用） |

### 6.2 拼接规则（utils 内实现纯函数，便于 Node 测试）

```
absoluteUrl(base, url):
  url 为空 → ''
  url 以 http:// 或 https:// 开头 → 原样返回（签名地址，勿改查询参数）
  否则 → base.replace(/\/+$/,'') + url   （url 以 / 开头）
```

- baseUrl 默认 `http://127.0.0.1:8787`，**不带尾斜杠**；用户可改（config.saveBaseUrl）。
- 签名 URL 可能过期（Expires 查询参数）：播放/下载失败时重调 `projects.media_urls` 重新取址
  （参照 front/app.js requestMediaUrlRefresh，30s 冷却）。

### 6.3 播放与下载注意

- `/media/` 支持 Range 断点（L360-414），`<video>` 拖动进度可用。
- **鉴权 require 模式下 /media/ 也要会话**（L529-548）：无 Cookie → 401；非本人 → 404。
  `<video src>` 不会带 Cookie 头 → 两种做法：
  1. `wx.downloadFile({url, header:{Cookie:…}})` 下到临时文件再播本地路径（推荐，兼做缓存）；
  2. 服务端配对象存储时直接用签名绝对 URL（无需 Cookie）。
  本地开发（鉴权 off）直接拼 URL 播放即可。
- 保存相册：`wx.downloadFile`（download_url）→ `wx.saveVideoToPhotosAlbum`（需 `scope.writePhotosAlbum` 授权，
  拒绝后引导 `wx.openSetting`）。
- **生产**：request/downloadFile 合法域名必须是 **HTTPS + ICP 备案域名**，在小程序后台配置；
  `127.0.0.1` 只能开发用。**开发者工具勾选「不校验合法域名、web-view（业务域名）、TLS 版本以及 HTTPS 证书」**方可连本地 HTTP。
- 真机预览连本机后端：手机与电脑同局域网，baseUrl 填电脑局域网 IP（如 `http://192.168.x.x:8787`），
  服务端 Host 校验允许 IP 字面量（L502-516）。

---

## 7. 轮询与容错建议

- **间隔**：autopilot 轮询 `projects.tick` 约 **2500ms**（web 端 2000ms，front/app.js L2626；小程序略放宽）。
- **防重叠**：busy 标志，上一次 tick 未返回不发下一次（front/app.js L2554）。
- **停表条件**：`onDone`/`onError` 后停；`stop()` 停；页面 `onHide`/`onUnload` 必须停表，`onShow` 恢复（若项目仍活跃）。
  web 的 keepWatching（L2373-2377）：`status ∉ {done,error}` 才轮询；
  **小程序 autopilot 例外**：`done+prompts_ready` 仍需决策（render），不能照搬停表。
- **退避**：仅对 `rpcKnown===false`（网络/超时）退避——间隔 ×2，上限 30s；成功即复位 2500ms。
  连续失败 ≥3 次给页面「连接中断，正在重试」提示（参照 web watch.fails）。
  `rpcKnown===true` 的错误按语义处理（401 跳登录、404 停表、409 状态冲突重新决策），**不退避**。
- **重拉 full view**：tick 的 `content_revision` 变化且页面需要正文/messages 时，补一次 `projects.get`。
- **generation token**：start/stop/换项目时递增，作废在途响应，防止旧项目快照覆盖新项目。
- 历史列表：进入 index 时 `projects.list`；可用 tick.worker_queue 同步排队态；不做常驻轮询。
- 所有定时器句柄集中管理，`stop()` 一次性清空（铁律）。

---

## 8. 错误码速查

| code | 场景 |
| --- | --- |
| `-32700` | 请求体不是合法 JSON |
| `-32600` | 缺 jsonrpc/method/id 或 id 类型不对 |
| `-32601` | 没有这个接口（方法名拼错先查 METHODS 表） |
| `-32602` | params 不是对象 |
| `-32603` | 服务端内部错误 |
| `400` | 参数/内容格式（brief 空、text 空、素材格式、用户名密码格式、不支持的视频类型、wx_login wxid 非法/code 空） |
| `401` | 需要登录（仅 require 模式）；auth.login 凭证错误；auth.wx_login code 换取失败/账号停用。**rpcKnown 才跳登录** |
| `403` | 来源不被允许（Host/Origin）；仅运营可用（admin_only） |
| `404` | 没有这个项目（id 非法/不存在/已删/非本人） |
| `409` | 状态冲突：can_reply 假、提示词未就绪、暂停/恢复/重置前置不满足、删除忙碌、technical_block（看 data）、废止交付门拒绝回答（data.recovery） |
| `413` | 内容太大 / 图片太大 |
| `415` | 需要 application/json |
| `429` | 登录尝试过多（60s 内 5 次失败） |
| `502` | brief.optimize 大模型失败；auth.wx_login 微信接口异常 |
| `503` | 账户系统未启用（需要 PostgreSQL）；auth.wx_login 微信登录未配置（WX_APPID/WX_SECRET） |
| `0`（客户端） | 网络中断/超时，rpcKnown=false |

---

## 9. 实现者易踩坑清单（逐条）

> 注：停点**决策**（第 7~11 条的选项选择/门细则）已移服务端 `policy.decide`（见 §5 与仓库
> `docs/gate-policy.md`、`config/gate_policy.json`）；客户端只执行 directive，并保留去重/render 一次/熔断保护。
> 下列选项语义保留为服务端策略表参考。

1. **question 正文字段是 `reply` 不是 `text`**；规范化 pendingQuestion 时做映射。
2. **tick 没有 messages/video_url**：drill_wait 选项要 projects.get；成片地址要 projects.media_urls。
3. **drill_wait/aspect_wait/prompts_ready 的 tick.question 可能是残留旧值**（remember 合并保留），一律以 phase 判定。
4. **done ≠ 有片**：`done+prompts_ready` 要 render；`done+done` 才是成片。没有 `finished` status。
5. **lock_wait 只接受选项原文**，自造文案会原地重问；duration 要「N秒」；seam 用「、」连接选项原文。
6. **aspect_wait 答「其他」会原地重问**，必须答 16:9/9:16/21:9 之一。
7. **剧本 suspect 门普通「继续」被拒**，要「接受可疑项并继续」。
8. **机检失败选「根据建议修改」是返修前进**；分镜结构性失败只认「补写分镜/补全」；有草稿可选「先用这一稿继续」直接推进。
9. **option_effects reject 的选项不要点**（含通配 `'*'`）；交付语义门只能 projects.render。
10. **technical 停点先答「根据建议修改」返修，再 render**；直接 render 会 409 technical_block。
11. **render 只触发一次**（按 content_revision 复位）；同一问题去重 + 循环熔断，防「再审一次/保持原稿」死循环。
12. **401 只有 rpcKnown 才跳登录**；网络失败误跳登录是最常见事故。
13. **wx.request 不自动带/存 Cookie**，手动 jar；Set-Cookie 头大小写不敏感、可能逗号合并。
14. **require 模式 <video> 不带 Cookie**：downloadFile 带 header 或签名 URL；本地开发勾选「不校验合法域名」。
15. **相对媒体路径拼 baseUrl**（去尾斜杠）；绝对签名 URL 原样用、过期重取。
16. **onHide/onUnload 停表**，stop() 清全部定时器；generation token 作废在途响应。
17. **utils 顶层不碰 wx**（Node 可 require）；JS 不用过新语法。
18. **send_message/render/pause/resume/reset 返回的都是完整 public_view**，可立即更新 UI，不必等 tick。
19. **projects.list 行没有 has_video**，判完成用 `status==='done' && progress.phase==='done'`。
20. **别人的项目/已删项目是 404 不是 403**；删除忙碌是 409 可重试。
21. **静默登录优先**（§1.6）：启动/401 进登录页先 `auth.wx_login`（code+wxid），失败才账号密码兜底；
    wxid 持久化在 storage `aivideo_wxid`（24 位小写 hex），不要每次启动重新生成（会换账号）。

---

## 10. 源码索引（回查用）

| 主题 | 位置 |
| --- | --- |
| _phase/prompts_ready/can_reply | end/server.py L281-306 |
| remember（progress 合并、question 保留、events 追加） | end/server.py L347-428 |
| _storyboard_question/_shown_messages | end/server.py L448-502 |
| menu_view/public_view | end/server.py L535-632 |
| generation_hold/render_recovery/option_effects | end/server.py L1179-1263 |
| answer_gate | end/server.py L1294-1513 |
| _start_explicit_render/aspect_wait | end/server.py L2027-2179 |
| pause/resume/reset | end/server.py L2601-2726 |
| _public_film_urls/images/clips | end/server.py L2383-2450 |
| rpc_config/rpc_optimize_brief | end/server.py L3103-3222 |
| list/get/tick/media_urls/create/delete/send_message/render/control | end/server.py L3225-3569 |
| RpcError/_rpc_body | end/server.py L3051-3069 |
| 会话/cookie/auth._auth_rpc | end/server.py L3899-4082 |
| METHODS/rpc_call（401/403/404 门） | end/server.py L4108-4200 |
| POST /rpc、Set-Cookie、/media/ 守卫与路由 | end/http_transport.py L417-787 |
| 登录/用户结构/TTL/限流 | end/auth.py L23-201 |
| 门选项/phase 表 | end/stage_gates.py L52-168 |
| ASSET_REVISE/STORYBOARD_KEEP/精修选项 | end/stage_runner.py L1671-1689、L2496-2514 |
| FILL/COMPLETE/needs_human | storyboard_contract.py L12-13、L97-102 |
| 剧本语义门选项 | end/script_review.py L1301-1382 |
| 候选门/修订预算 | end/script_repair.py L202-269 |
| 资产逐块选项 | end/repair_units.py L296-443 |
| 锁问题序列/选项常量/wants_render | locks.py L11-29、L100-130、L368-517 |
| crew/active_role | end/crew.py |
| worker 队列状态 | end/task_queue/queue.py L123-163 |
| task_plan | end/workflow_from_spec.py L408-470 |
| web 轮询/keepWatching/选项渲染/出片按钮 | front/app.js L1109-1175、L2373-2377、L2485-2627、L501-533、L3525-3557 |
| rpcKnown/401 判定参照 | front/rpc.js |
| 门策略事实/解释器（render_failed、render_step、render_epoch、compute_sig） | end/gate_policy.py `normalize`/`_render_facts`/`compute_sig`/`decide` |
| 渲染暂停归属（run_state.paused_by） | end/render_loop.py `empty_state`(L382)、`mark_user_pause`(L689)、`pause_for_failure`(L1322)、`reset_current_step`(L614)、`resume_paused`(L779) |
| 快出回归（真实卡死案例 1-6 的 decide 序列） | tests/test_gate_policy.py、tests/test_fast_real_flow.py |

## 11. 案例目录（附录）

> 本附录是**速查索引**，唯一事实来源是仓库 `docs/gate-policy.md` §9（真实案例目录）、§10（保障矩阵）、
> §11（不卡死不变式清单）：[../../docs/gate-policy.md](../../docs/gate-policy.md)。
> 表行以 `config/gate_policy.json` 为准；决策语义见 §2.12 `policy.decide`、瘦执行器见 §5。
> 下列 6 例均来自本会话真实模型链路（快出 + 精修）。案例 1–5 的修复已进 git（commit 短 hash 可 `git show`）；
> 案例 6 的事实与表行在**本轮未提交的工作区**（`config/gate_policy.json` 的 fast 表现已 33 行）。
> 端到端回归：`tests/test_fast_real_flow.py`（Case1…Case6 + NoSilentStopTest）、`tests/test_gate_policy.py`。

| 案例（项目 id） | 症状 | 修复 commit | 契约侧含义（小程序/web 要做什么） |
| --- | --- | --- | --- |
| `fcdca5a27e1a` | 出图前技术校验恒报「剧本尚未人工确认，或确认后正文/上下文已变」 | `08a80ae`、`709af56` | 无客户端改动：确认哈希已排除机器注记（画幅标签、素材读图块）。客户端**不要**把 `brief` 字段当用户原文直接回显成「你改过需求」的依据 |
| `b32e23494005` | 同类「确认后上下文已变」（过程日志自漂移） | `12082cf` | 同上；`story_context` 默认只含用户意图 + 稳定上游，`rich=True` 仅服务端审查展示用，不进任何对外字段 |
| `fcdca`（同案例 1） | 技术 hold 上「接受原稿」返回 **409 `invalid_phase`**，唯一选项只重写剧本 → 死循环 | `cf97196` | `projects.script_revision.accept_as_is` 现在对 `phase=gate_machine` + `generation_hold=technical` + `question.id=script` 也合法（见 §8 错误码 409）；快出由表行 `fast-technical-script-confirm` 自动重确认，客户端仍按 directive 执行即可 |
| `ad1a00622062` | 资产门反复失败 + 错误卡刷屏 + 最终 gate error | `caa73e2`、`3124e21`、`cd71185`、`9934108`、`426f4cf` | 有界错误对同一 `sig` **粘滞幂等**：`policy.decide` 重复调用返回同 directive 且不再写事件；客户端仍需按 §5.5 用 `rule_id+sig` 去重、同错误只 `onError` 一次 |
| 写稿静默卡死（无门无错误） | writing/building worker 耗尽或挂起，既不弹问题也不报错 | `6159faf` | 新事实 `stage_age_s` / `stall_paused` + 表行 `fast-write-stall-pause` → `fast-write-stall-resume`。**客户端配合**：`status∈{writing,building,paused}` 且无门时要低频问一次 `policy.decide`（约 15s 窗口，`worker_exhausted` 立即问；见 `miniprogram/utils/autopilot.js` 的 idle 分支）。用户手动暂停不会被自动 resume（decide 返回 no-op） |
| `5695a4053fc5` | 单步生图上游失败（`no image generated`）→ `run_state.paused_by=failure` 停在「已暂停」，fast 表当时无该停点 → 静默停（当时人工重置单步恢复） | 底座：`end/render_loop.py` 的 `pause_for_failure` / `resume_paused`（失败暂停重置该步 attempts 后可续）；**本轮已落地**：事实 `render_failed` / `render_step` / `render_epoch`（见 §2.12，`end/gate_policy.py` normalize 读 `run_state.json`）+ 表行 `fast-render-failed-retry`（`projects.reset`，`budget.model=2`，`has_video:false` 硬保护）→ `fast-render-failed-error`（有界错误卡）+ 末行 `fast-unmatched-human`（fast 绝不静默停） | `paused` 不再等于「只能等人」：快出会走有界重置重试（最多 2 次，之后错误卡）；`paused_by=user` 的暂停仍必须留给用户（§5.1 第 3 行不得自动 resume/reset）。回归：`tests/test_fast_real_flow.py::Case6RenderFailureTest`、harness H7a~H7f、mock 关键词「模拟生图失败/模拟生图必败」 |

阅读顺序建议：本附录 → `docs/gate-policy.md` §9（每条含根因 / 表行 / 事实 / 回归测试的文件行号）→ §10 保障矩阵
（卡死类 × fast 机制 × refine 处理 × 测试）→ §11 十条不变式（改表 / 改解释器时的 review 清单）。

**唯一客户端待办（诚实记录）**：`front/fast-driver.js` 的 `humanBusy(view)` 把 `status === 'paused'`
判为「人工干预中」，所以 **web 快出不会对暂停项目问 `policy.decide`** —— 案例 5 的重踢与案例 6 的有界重置
目前只在小程序 autopilot（idle 含 `paused`，§5.1 第 3 行）端到端生效。表行与事实已就绪，web 只需放行
`paused`（或按 `render_failed` 放行）即可对齐；客户端**始终不得**自己决定 resume/reset，只执行 directive。