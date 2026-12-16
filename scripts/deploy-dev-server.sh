#!/usr/bin/env bash
# 把仓库的**已提交代码**同步到阿里云开发机，在服务器上构建并重启 Docker 服务。
# 默认部署 dev-server 分支（自 2026-12-16 起的主分支/部署源，见 docs/branch-policy.md）。
# 部署取已提交代码：未提交改动不会带上；如需其它分支/提交用 --ref 显式指定。
# 不会上传或改服务器上的 .env，也不会同步本机 data/、日志或历史项目。
# 不要对香港那台使用；香港仍走 deploy/deploy.sh。
#
# 用法（默认等价于 --ref dev-server）：
#   ./scripts/deploy-dev-server.sh
#   ./scripts/deploy-dev-server.sh --dry-run
#   ./scripts/deploy-dev-server.sh --no-cache
#   ./scripts/deploy-dev-server.sh --restart-only
#   ./scripts/deploy-dev-server.sh --ref <分支/提交>

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=dev-host-lib.sh
source "$ROOT/scripts/dev-host-lib.sh"
load_dev_host

DRY_RUN=0
NO_CACHE=0
RESTART_ONLY=0
DEPLOY_REF="dev-server"  # 默认部署 dev-server 已提交代码（主分支/部署源）；--ref 可覆盖。用 git worktree 作同步源，不扰动工作分支
SRC_DIR="$ROOT"      # 实际 rsync 源；默认/显式 --ref 都会改指向临时 worktree（已提交代码）
WORKTREE_DIR=""      # 临时 worktree 路径，退出时清理

usage() {
  cat <<'EOF'
用法: deploy-dev-server.sh [选项]

把仓库的已提交代码同步到阿里云开发机并部署。默认部署 dev-server 分支
（自 2026-12-16 起的主分支/部署源，见 docs/branch-policy.md）。
默认会保留服务器上已有的 .env，也不会把本机 data/ 历史项目拷上去。

警示：部署取**已提交代码**（临时 git worktree），未提交改动不会带上。

  --dry-run         只显示将要同步的文件，不改服务器
  --no-cache        强制不使用 Docker 缓存重建镜像
  --restart-only    不同步代码、不构建，只重启容器
  --ref <分支/提交>  部署该分支/提交的已提交代码（临时 worktree，不动当前工作分支）
                    默认 dev-server；显式 --ref 覆盖默认
  -h, --help        显示帮助

主机和路径来自 scripts/dev-host.env。
deploy-main-to-server.sh 为历史兼容入口，现等价于本脚本 --ref dev-server。
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dry-run) DRY_RUN=1 ;;
    --no-cache) NO_CACHE=1 ;;
    --restart-only) RESTART_ONLY=1 ;;
    --ref) DEPLOY_REF="${2:-}"; [ -n "$DEPLOY_REF" ] || fail "--ref 需要一个分支/提交"; shift ;;
    *) fail "未知参数: $1  见 --help" ;;
  esac
  shift
done

# 取 DEPLOY_REF（默认 dev-server）的已提交代码作部署源（git worktree），不切换/不扰动当前工作分支。
# 未提交改动不会带上。deploy-main-to-server.sh 为兼容入口，调本脚本 --ref dev-server。
if [ -n "$DEPLOY_REF" ]; then
  git -C "$ROOT" rev-parse --verify --quiet "$DEPLOY_REF^{commit}" >/dev/null \
    || fail "找不到分支/提交: $DEPLOY_REF"
  WORKTREE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/aivideo-deploy.XXXXXX")"
  # trap 紧跟 mktemp：即便下面 worktree add 失败退出，也能回收临时目录（remove 失败回落 rm）。
  trap 'git -C "$ROOT" worktree remove --force "$WORKTREE_DIR" >/dev/null 2>&1 || rm -rf "$WORKTREE_DIR"' EXIT
  git -C "$ROOT" worktree add --detach "$WORKTREE_DIR" "$DEPLOY_REF" >/dev/null \
    || fail "创建 $DEPLOY_REF 的临时 worktree 失败"
  SRC_DIR="$WORKTREE_DIR"
  echo "==> 部署源：$DEPLOY_REF 的已提交代码（临时 worktree，不动当前工作分支）"
fi

apply_aliyun_mirrors() {
  ssh_run "python3 -" <<'MIRROR_PATCH'
from pathlib import Path
p = Path("/root/aivideo/Dockerfile")
text = p.read_text()
changed = False

old_apt = """RUN apt-get update \\
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl fonts-noto-cjk \\
    && rm -rf /var/lib/apt/lists/*
"""
new_apt = """RUN set -eux; \\
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then sed -i "s|deb.debian.org|mirrors.aliyun.com|g" /etc/apt/sources.list.d/debian.sources; fi; \\
    if [ -f /etc/apt/sources.list ]; then sed -i "s|deb.debian.org|mirrors.aliyun.com|g" /etc/apt/sources.list; fi; \\
    apt-get update; \\
    apt-get install -y --no-install-recommends ffmpeg ca-certificates curl fonts-noto-cjk; \\
    rm -rf /var/lib/apt/lists/*
"""
if "mirrors.aliyun.com" not in text.split("WORKDIR", 1)[0]:
    if old_apt not in text:
        raise SystemExit("Dockerfile apt 段未找到，无法打阿里云镜像补丁")
    text = text.replace(old_apt, new_apt, 1)
    changed = True
    print("APT_MIRROR_PATCHED")
else:
    print("APT_MIRROR_OK")

old_pip = "RUN pip install --no-cache-dir -r requirements.txt"
new_pip = "RUN pip install --no-cache-dir -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com -r requirements.txt"
if "mirrors.aliyun.com/pypi" not in text:
    if old_pip not in text:
        raise SystemExit("Dockerfile pip 行未找到，无法打阿里云镜像补丁")
    text = text.replace(old_pip, new_pip, 1)
    changed = True
    print("PIP_MIRROR_PATCHED")
else:
    print("PIP_MIRROR_OK")

if changed:
    p.write_text(text)
MIRROR_PATCH
}

echo "==> 目标 $SSH_TARGET  目录 $REMOTE_DIR"

if [ "$RESTART_ONLY" -eq 0 ]; then
  echo "==> 同步代码（排除 .env、data/、日志和本机历史项目）"
  rsync_flags=(-az --delete
    --exclude '.git'
    --include '.env.example'
    --exclude '.env'
    --exclude '.env.*'
    --exclude '.env.dev'
    --exclude 'scripts/dev-host.env'
    --exclude 'data/'
    --exclude 'logs/'
    --exclude 'output/'
    --exclude 'outputs/'
    --exclude '.cursor/'
    --exclude '.vscode/'
    --exclude '.workbuddy/'
    # 本机大目录不上开发机：venv/下载/临时/vendored 研究仓/实验图/参考视频（约 380MB）。
    --exclude '.venv*/'
    --exclude '.downloads/'
    --exclude '.om-tmp/'
    --exclude 'research/'
    --exclude 'cartoon_avatar/'
    --exclude 'docs/research/'
    --exclude '__pycache__/'
    --exclude '*.py[cod]'
    --exclude '.DS_Store'
    --exclude '.comfyui-desktop-2/'
    --exclude 'input/'
    --exclude 'workflows/'
    --exclude 'agent-transcripts/'
    --exclude 'DemoAnalyse/runs/'
    # 可再生缓存/依赖目录：不同步也不在服务器侧删除（干净 worktree 没有这些未跟踪目录，
    # 不排除会被 --delete 误删）。
    --exclude '.pnpm-store/'
    --exclude '.npm-cache/'
    --exclude '.pytest_cache/'
    --exclude 'node_modules/'
    # 用户交付文档（docx/xlsx）不是代码：不同步、也不被 --delete 误删服务器上的交付物。
    --exclude '*.docx'
    --exclude '*.xlsx'
  )
  if [ "$DRY_RUN" -eq 1 ]; then
    rsync_flags+=(-n --itemize-changes)
  fi
  rsync "${rsync_flags[@]}" -e "$RSH" "$SRC_DIR/" "$SSH_TARGET:$REMOTE_DIR/"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "==> dry-run 结束，未改服务器，也未构建。"
    exit 0
  fi
  ssh_run "chown -R root:root -- '$REMOTE_DIR' && if [ -f '$REMOTE_DIR/.env' ]; then chmod 600 '$REMOTE_DIR/.env'; fi"
  echo "==> 给服务器 Dockerfile 补上阿里云 apt/pip 镜像（只改服务器副本，不改本机仓库）"
  apply_aliyun_mirrors
  echo "==> 在服务器上构建并启动"
  build_cmd="docker compose build"
  if [ "$NO_CACHE" -eq 1 ]; then
    build_cmd="docker compose build --no-cache"
  fi
  ssh "${SSH_OPTS[@]}" -o ServerAliveInterval=15 -o ServerAliveCountMax=12 "$SSH_TARGET" \
    "set -euo pipefail; cd '$REMOTE_DIR'; $build_cmd; docker compose up -d"
else
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "==> dry-run: 将在 $SSH_TARGET:$REMOTE_DIR 执行 docker compose up -d"
    exit 0
  fi
  echo "==> 只重启容器"
  ssh_run "set -euo pipefail; cd '$REMOTE_DIR'; docker compose up -d"
fi

echo "==> 等待健康检查"
ok=0
for i in 1 2 3 4 5 6 7 8 9 10; do
  if ssh_run "curl -fsS -o /dev/null -w 'local_8787:%{http_code}\n' --connect-timeout 3 --max-time 5 http://127.0.0.1:8787/" 2>/dev/null; then
    ok=1
    break
  fi
  sleep 2
done
ssh_run "cd '$REMOTE_DIR' && docker compose ps"
if [ "$ok" -ne 1 ]; then
  fail "容器已启动，但本机 8787 尚未返回 200。请再跑 ./scripts/dev-server-status.sh 查看日志。"
fi
echo "==> 调试开关（只核对这两项，不改 .env）"
ssh_run "docker compose -f '$REMOTE_DIR/docker-compose.yml' exec -T end sh -c 'printenv | grep -E \"^AIVIDEO_DEBUG_(TRACE|PROMPT)=\"'"
echo "==> 部署完成。公网入口: http://$HOST_ONLY:8787/"
