# Pro 共享账户鉴权（pro-shared-auth，方案 A 内省式）

状态：**已实施并部署**（End feat/shared-auth、Pro feat/shared-auth）。隔离验证 CDP 23/23（双用户隔离/登出锁定）；真实栈已起：End 8787（含 /auth/introspect）、Pro 3000（共享账户模式，数据归位 users/4=shaneson）。合并前修复：logout Location CRLF 注入、canvas presence 路由内省+所有权、clientId 防抢占、内省 5s 超时。
遗留：stdio MCP 桥需 cookie 转发（后续）；登出→Pro 上锁最长 30s 缓存窗口；生产父域 cookie/HTTPS 与 GET 登出 CSRF 收紧（§6）。
目标：ReyvAI Pro 与 ReyvAI **共用同一账户系统**（End 的 Argon2id + PG 会话）。Pro 不建账户/会话/密码逻辑，只问 End"这个 cookie 是谁、还有效吗"。

## 0. 契约（两侧共同遵守）

- 会话 cookie：`aivideo_user`（HttpOnly，host/父域级、不分端口 → 同 host 跨端口自动共享）。
- 内省接口：End `GET /auth/introspect`
  - 仅回环来源 + 请求头 `X-Introspect-Token` 等于双方共享密钥（env `AIVIDEO_INTROSPECT_TOKEN`）才受理；否则 403。
  - 转发浏览器 cookie 中的 `aivideo_user` 值（服务端到服务端，不经浏览器 JS）。
  - 200 → `{user_id, username, expires_at}`；会话无效/过期/登出 → 401。
- Pro 缓存：按 `sha256(cookie)` 缓存内省结果 30s；401 不缓存。
- Pro 环境变量：`AIVIDEO_END_URL`（默认 `http://127.0.0.1:8787`）、`AIVIDEO_INTROSPECT_TOKEN`。
- Pro 每用户数据布局：`<data-dir>/users/<user_id>/{projects,assets,private,library,scripts,records,chats,plugins}`（沿用 FsStorage 目录契约，仅加用户层）；旧单工作区数据用一次性脚本归位到指定用户。
- Pro 新增 `GET /api/me` → 当前内省用户信息（供顶栏显示/登出）。
- 未登录：Pro `/api/*` 回 401；Web 客户端捕获 401 → 重定向 `${AIVIDEO_END_URL}/login.html?next=<pro url>`；登录成功 cookie 生效回跳。

## 1. End 侧（AiVideo，分支 feat/shared-auth）

- `end/http_transport.py` 新增 `/auth/introspect` 路由：回环+token 校验 → 读 cookie → `auth.session_user(token,"user")` → 200/401；不写会话以外的状态（session_user 自带 last_seen 更新，沿用）。
- 不动现有登录/登出/会话表/Argon2id。
- 测试：回环测试服务器模式；覆盖 无 token 403、错 token 403、无 cookie 401、有效 200、登出后 401、过期 401。

## 2. Pro server 侧（克隆实施，分支 feat/shared-auth）

- `packages/server/src/server/http.ts` 鉴权中间件：`/api/*`、`/mcp`、`/api/tools`、WebSocket upgrade 先内省（缓存 30s）→ 注入 `userId`；失败 401（WS 拒绝）。
- 存储/渠道/任务/工作区配置/插件数据全部按 `users/<userId>/` 分域（FsStorage 根切换）；工作区锁改为按用户目录。
- `GET /api/me`；静态页不鉴权（SPA 自行重定向）。
- 同源/回环边界保持；内省失败不静默回落匿名。
- 一次性迁移脚本 `research/migrate-workspace-to-user.mjs`：旧根目录数据 → `users/<uid>/`，幂等。

## 3. Pro Web 客户端

- 启动/请求 401 → 重定向 End 登录（带 next）；顶栏显示用户名 + 登出（调 End 登出后回 Pro）。
- 其余 UI 无感（仍只认同源 /api）。

## 4. 验证（不碰用户真实库）

- 独立测试 End：新建 PG 库 `aivideo_pro_test`（用 .env 凭据 createdb），独立 data-dir，端口 8788；`auth.create_user` 建两个测试账号。
- Pro server 指向 8788 内省；CDP（GPT Chrome 9222）：
  1 清 cookie → Pro 401/重定向登录；
  2 登录 userA → Pro 进 userA 画布/渠道；
  3 建画布/渠道 → 落 `users/<A>/`；
  4 登录 userB → 看不到 A 的数据；
  5 End 登出 → Pro 30s 内 401。
- 既有 node/pytest 回归不回归。

## 5. 验收标准

ReyvAI 登录一次 Pro 直接进同一账户；两用户数据隔离；登出即锁；密钥仍 server 私有按用户保管；旧数据可归位。

## 6. 后续（不在本轮）

账户级预算/门策略贯通 End；canvas↔spec 桥接加 user 维度；生产父域 cookie 与 HTTPS；`/config` 跨域收紧。
