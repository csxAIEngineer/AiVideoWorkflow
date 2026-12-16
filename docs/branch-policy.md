# 分支策略（2026-12-16 用户决策）

- **自 2026-12-16 起，`dev-server` 取代 `main` 成为主分支**：集成与部署源均以 dev-server 为准。
- 部署取 **dev-server 的已提交代码**：`scripts/deploy-dev-server.sh`（默认当前分支／`--ref dev-server`）。
  `scripts/deploy-main-to-server.sh`（`--ref main` 薄封装）**不再作为部署入口**；脚本改写/退役待后续任务执行，本次未动脚本。
- `main` 保留历史，不再直接部署；是否由 dev-server 回灌 main（merge/fast-forward）另行决定。
- 决策时点状态：main ↔ dev-server 互有 4 提交分歧；当时修复目标文件仅 `front/app.js` 差 1 行，其余一致。
- 留痕同见：`docs/reviews/case-5685c555d477-route-identity-clamp-2026-12-16.md` §10。
