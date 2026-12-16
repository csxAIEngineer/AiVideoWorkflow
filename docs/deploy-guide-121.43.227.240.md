# AiVideo 部署指南（阿里云开发机 121.43.227.240）

> 适用：`root@121.43.227.240`（杭州），仓库目录 `/root/aivideo`，实例内网 IP `172.22.143.127`。
> 公网入口 `http://121.43.227.240/`（80）。本文基于仓库实际脚本整理，非凭空。

---

## 1. 架构一览

```
公网 :80 ──nginx反代──> 127.0.0.1:8787 (end 容器, 页面+RPC)
                              │  AIVIDEO_AI_URL=http://ai:8791
                              ▼
                        ai 容器 (Agents.server, :8791 仅容器内)
                              │
                        db 容器 (postgres:16, profile=pg, :5432 仅本机)
数据：named volume aivideo-data（项目/产物） + aivideo-pgdata（账户库）
```

| 组件 | 容器名 | 端口 | 说明 |
|---|---|---|---|
| End 后端 | `aivideo` | 8787 **只绑 127.0.0.1** | 页面 + RPC；公网必须走 nginx |
| AI/Agents | `aivideo-ai` | 8791 仅容器内 | 模型调用、技能图 |
| 账户库 | postgres:16 | 5432 仅本机 | `--profile pg` 才启动 |

**关键安全设计**：compose 里 8787 只绑 loopback，RPC/`/media` 不匿名暴露公网；公网访问由 nginx 承接 + 应用账号系统鉴权。

---

## 2. 日常部署（最常用）

> **自 2026-12-16 起统一用 dev-server 分支部署**（[branch-policy.md](branch-policy.md)）。入口 `deploy-main-to-server.sh`（历史入口名保留兼容）或 `deploy-dev-server.sh`。

```bash
./scripts/deploy-main-to-server.sh             # 部署 dev-server 已提交代码（统一入口，推荐；历史入口名保留）
./scripts/deploy-main-to-server.sh --dry-run   # 只看将同步哪些文件，不动服务器
./scripts/deploy-main-to-server.sh --no-cache  # 强制无缓存重建
./scripts/deploy-main-to-server.sh --restart-only  # 只重启容器
```

- 它是 `deploy-dev-server.sh --ref dev-server` 的薄封装：取 **dev-server 的已提交代码**（临时 git worktree）同步构建，**不切换/不扰动你当前工作分支**。
- ⚠️ 要部署的改动**必须先提交到 dev-server**（worktree 取已提交代码，未提交改动不会带上）。
- `deploy-dev-server.sh [--ref <分支/提交>]`：不带 `--ref` **默认部署 dev-server 已提交代码**（2026-12-16 起不再 rsync 当前工作树），带 `--ref` 显式覆盖。需本地存在 dev-server 分支；全新 clone 只有 origin/dev-server 时用 `--ref origin/dev-server`。

脚本做的事（`scripts/dev-host.env` 提供主机/路径）：
1. rsync 同步代码，**排除** `.env`、`data/`、`logs/`、`.venv*`、缓存目录、本机历史项目/大目录。
2. **保留服务器已有 `.env`**（不上传、不覆盖）；`chmod 600`。
3. 给**服务器副本** Dockerfile 打阿里云 apt/pip 镜像补丁（不改本机仓库）。
4. 服务器上 `docker compose build` + `up -d`，等本机 8787 返回 200。

> ⚠️ 港机 `43.132.225.71` 走另一条 `deploy/deploy.sh`（本地 buildx 构建 + docker load），**别对开发机用**。

---

## 3. 首次部署 / 配置清单

### 3.1 服务器 `.env`（不会被同步，必须在服务器上配齐）
| 变量 | 用途 | 缺了会怎样 |
|---|---|---|
| `ICREAT_API_KEY` | 生图（stills） | 生图失败 |
| `CR_API_KEY` | MiniMax H3 出镜（video） | 出片失败 |
| `QWEN_API_KEY` | 千问文本（test 环境） | 剧本/资产/分镜/封装失败 |
| `TOKE_PLAN_QWEN_API_KEY` | 千问 token-plan（prod） | prod 路线失败 |
| `DEEPSEEK_API_KEY` | 写剧本 | 剧本生成失败 |
| `AIVIDEO_PG_DSN` / `AIVIDEO_PG_PASSWORD` | 账户库（PG 模式） | 账户系统不可用 |
| `AIVIDEO_REQUIRE_AUTH` | `off→log→require` | 鉴权档位 |

### 3.2 nginx 反代（`deploy/nginx-aivideo.conf` → `/etc/nginx/conf.d/aivideo.conf`）
- `listen 80 default_server` → `proxy_pass http://127.0.0.1:8787`。
- 停用 `sites-enabled/default`（否则 80 是 nginx 欢迎页）。
- 兼容入口 `listen 172.22.143.127:8787`（**内网 IP，实例变更需同步改**）。
- `client_max_body_size 200m`、`proxy_read_timeout 600s`（上传/长任务）。
- 开放访问，nginx 不做 Basic Auth，鉴权交给应用账号系统。

### 3.3 阿里云安全组
- **入方向放行 TCP 80**（否则公网 timeout；未放行前走 8787 兼容入口）。
- 如保留 8787 兼容入口，也需放行对应端口。

### 3.4 PG 模式（账户系统）
```bash
docker compose --profile pg up -d   # 才启动 db 容器
```
- end 经 compose 网络以主机名 `db` 访问；密码只在服务器 `.env`。
- 镜像需 `psycopg[binary]`、`psycopg_pool`、`argon2-cffi`（requirements 已含）。

---

## 4. 关键细节 / 易踩的坑

1. **`.env` 与 `data/` 不同步**：部署只更新代码。密钥在服务器 `.env`；项目数据在 named volume `aivideo-data`，跨部署保留，**不会**把本机 `data/` 拷上去。
2. **8787 只绑 loopback**：别改 compose 把 8787 暴露公网；公网一律走 nginx 80。
3. **`config/gate_policy.json` 必须随镜像**：每个项目 RPC 都读它，缺了 `projects.list` 失败（部署后历史菜单空）。Dockerfile 已 COPY。
4. **`config/qwen.json` env=test**：容器里不要让它覆盖 `QWEN_BASE_URL`/key 选择（Dockerfile 注释明示）。
5. **内网 IP 绑定**：nginx 兼容入口绑 `172.22.143.127`；实例内网 IP 变了要同步改，否则公网流量接不住。
6. **模型配额**：prod token-plan 月度配额会耗尽（本会话实测 12/24 才重置）；test 环境正常。出片前确认对应 key 有额度。
7. **路线身份**：本会话修了一族"有 locks 没传到判据"的暗渠（编号/配额/出图 seam 门）。**务必部署最新代码**，否则换路线/出图会被误拦。
8. **重启续跑语义**：`rendering` 状态项目启动自动续跑；`gate/drilling` 等待态不受影响；机器门拦下的旧项目启动会重评（能过就推进）。
9. **RPC/media 公网可达**：nginx 开放访问后这些接口随之可达，收紧需在应用层或 nginx 加鉴权/限访。

---

## 5. 日常运维

```bash
./scripts/dev-server-status.sh                 # 查容器/健康/日志
ssh root@121.43.227.240 'cd /root/aivideo && docker compose ps'
ssh root@121.43.227.240 'cd /root/aivideo && docker compose logs -f end'   # End 日志
ssh root@121.43.227.240 'cd /root/aivideo && docker compose logs -f ai'    # AI 日志
ssh root@121.43.227.240 'cd /root/aivideo && docker compose restart end'   # 只重启 end
```
- 本机调试用 `./restart.sh [restart|stop|status]`（nohup 双进程，非 Docker；与服务器部署互不影响）。
- 健康检查：end `curl http://127.0.0.1:8787/`；ai `POST :8791/rpc ping`。

---

## 6. 验证部署成功
1. `docker compose ps` 三容器（或两容器，未开 pg）healthy。
2. 服务器本机 `curl http://127.0.0.1:8787/` 返回 200。
3. 公网 `http://121.43.227.240/` 能开页面（安全组 80 已放行）。
4. 建一个项目跑通到 prompts_ready；点出图出片不被 seam/编号机检误拦（本会话修复点）。
