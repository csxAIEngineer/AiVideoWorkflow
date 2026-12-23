# 分支策略（2026-12-16 用户决策）

- **自 2026-12-16 起，`dev-server` 取代 `main` 成为主分支**：集成与部署源均以 dev-server 为准。
- 部署取 **dev-server 的已提交代码**：`scripts/deploy-dev-server.sh` 默认 `DEPLOY_REF=dev-server`，
  未给 `--ref` 时取 dev-server 已提交代码走临时 git worktree（不再 rsync 工作树，未提交改动不会带上）；`--ref` 显式覆盖保留。
  `scripts/deploy-main-to-server.sh` 改为 `--ref dev-server` 的薄封装，文件名保留作历史兼容入口；main 不再直接部署。
  **脚本改写已落地（2026-12-16）**：两脚本新语义如上；港机 `deploy/deploy.sh` 与服务器 `.env`/`data/` 同步逻辑未动。
- `main` 保留历史，不再直接部署。**回灌已落地（2026-12-16）**：dev-server merge 进 main（merge commit `9e212c7`，独立 worktree 操作、未 push）；
  冲突仅两个 deploy 脚本，按本策略取 dev-server 新版；main 独有 `c237417 FEED_TO_PRO_UI=false` 与 dev-server nonce 加固在 `front/app.js` 自动合并共存。
  此后 dev-server 新提交如需同步 main，另行 merge。
- 决策时点状态：main ↔ dev-server 互有 4 提交分歧；当时修复目标文件仅 `front/app.js` 差 1 行，其余一致。
- 留痕同见：`docs/reviews/case-5685c555d477-route-identity-clamp-2026-12-16.md` §10。

## 2026-12-17 合并＋生产部署（用户指令）

- **dev-server 合并进 main**：merge commit `af45519`（独立 worktree，无冲突）；main 自此含全部修复（一/二/三轮＋option-a 预切＋方案 B 旁白）。`FEED_TO_PRO_UI` 保留 main 的 `false`（c237417 生产隐藏 Pro UI 决策；dev-server 为 true）。
- **main 部署到生产**（阿里云开发机 121.43.227.240）：`scripts/deploy-dev-server.sh --ref main`（注意 deploy-main-to-server.sh 现指向 dev-server，故部署 main 用 `--ref main`）。rsync 已提交代码→服务器构建→`docker compose up -d`。
- **部署验证**：aivideo/aivideo-ai healthy，**aivideo-db-1 未重启（Up 2 weeks，数据保留）**；公网 8787 200（0.13s）；修复代码已上线（预切/接线/旁白兜底 grep 命中）；FEED_TO_PRO_UI=false。
- 部署取已提交代码，预存 3 处未提交修改（hint-contracts/http_transport/test_introspect）未带上。
+- **已 push 远端（2026-12-17）**：dev-server `c512679..e149cb2` 快进推送；main 推送前 fetch 发现 origin/main 有用户 12-15 的 2 个实验提交（`129fa1b`/`9f06563`，experiments/narrative_code/comparison_experiments 纯新增），先 merge origin/main 进本地 main（`a15efb2`，无冲突、实验完整保留）再推 `9f06563..a15efb2`。两分支与远端完全同步。

## 2026-12-23 开启 Pro UI 并合并部署（用户指令）

- **开启 `FEED_TO_PRO_UI`**：main 由 `false` 改为 `true`（dev-server 原本即 `true`），线上开放「精修 / 导出投喂稿包」；同时把 `front/app.js` 的缓存版本从 `v=100` 升到 `v=101`，刷新客户端缓存。
- **dev-server 合并进 main**：带入测试修正 `74e0797`（内省非本机来源测试改用真正的公网地址）。
- **推送与部署**：push `dev-server`、`main`；服务器按 `main` 部署，验证 `FEED_TO_PRO_UI=true` 且 `aivideo` / `aivideo-ai` healthy。
