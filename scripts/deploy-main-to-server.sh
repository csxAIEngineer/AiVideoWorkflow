#!/usr/bin/env bash
# 统一部署入口：把 **main 分支** 部署到阿里云开发机（121.43.227.240）。
#
# 以后统一用 main 分支部署。本脚本是 deploy-dev-server.sh --ref main 的薄封装：
# 取 main 的**已提交代码**（临时 git worktree）同步到服务器构建并重启 Docker，
# 不切换、不扰动你当前的工作分支（dev-server 等），也不上传/改服务器 .env、不同步本机 data/。
#
# 用法：
#   ./scripts/deploy-main-to-server.sh             # 部署 main
#   ./scripts/deploy-main-to-server.sh --dry-run   # 只看将同步哪些文件
#   ./scripts/deploy-main-to-server.sh --no-cache  # 强制无缓存重建
#   ./scripts/deploy-main-to-server.sh --restart-only  # 只重启容器
#
# 前提：要部署的改动已提交到 main（worktree 取的是已提交代码，未提交改动不会带上）。
# 港机仍走 deploy/deploy.sh，别混用。

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec "$ROOT/scripts/deploy-dev-server.sh" --ref main "$@"