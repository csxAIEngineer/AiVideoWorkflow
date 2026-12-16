# 分支策略（2026-12-16 用户决策）

- **自 2026-12-16 起，`dev-server` 取代 `main` 成为主分支**：集成与部署源均以 dev-server 为准。
- 部署取 **dev-server 的已提交代码**：`scripts/deploy-dev-server.sh` 默认 `DEPLOY_REF=dev-server`，
  未给 `--ref` 时取 dev-server 已提交代码走临时 git worktree（不再 rsync 工作树，未提交改动不会带上）；`--ref` 显式覆盖保留。
  `scripts/deploy-main-to-server.sh` 改为 `--ref dev-server` 的薄封装，文件名保留作历史兼容入口；main 不再直接部署。
  **脚本改写已落地（2026-12-16）**：两脚本新语义如上；港机 `deploy/deploy.sh` 与服务器 `.env`/`data/` 同步逻辑未动。
- `main` 保留历史，不再直接部署；是否由 dev-server 回灌 main（merge/fast-forward）另行决定。
- 决策时点状态：main ↔ dev-server 互有 4 提交分歧；当时修复目标文件仅 `front/app.js` 差 1 行，其余一致。
- 留痕同见：`docs/reviews/case-5685c555d477-route-identity-clamp-2026-12-16.md` §10。
