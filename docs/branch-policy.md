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
