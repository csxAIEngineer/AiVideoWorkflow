#!/usr/bin/env bash
# 供开发机脚本共用：读取 scripts/dev-host.env，拼出 SSH 参数。
# 只能被 source，不要直接执行。

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  echo "dev-host-lib.sh 需要被 source，不要直接执行。" >&2
  exit 1
fi

: "${ROOT:=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"

fail() { echo "错误: $*" >&2; exit 1; }

load_env_file() {
  local file="$1"
  [ -f "$file" ] || return 0
  local line key val
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      ''|\#*) continue ;;
    esac
    line="${line#export }"
    case "$line" in
      *[=]*) ;;
      *) continue ;;
    esac
    key="${line%%=*}"
    val="${line#*=}"
    key="$(printf '%s' "$key" | tr -d '[:space:]')"
    case "$key" in
      *[!A-Za-z0-9_]*|'') continue ;;
    esac
    val="${val%"${val##*[![:space:]]}"}"
    val="${val#"${val%%[![:space:]]*}"}"
    if [ "${val#\"}" != "$val" ] && [ "${val%\"}" != "$val" ]; then
      val="${val#\"}"
      val="${val%\"}"
    elif [ "${val#\'}" != "$val" ] && [ "${val%\'}" != "$val" ]; then
      val="${val#\'}"
      val="${val%\'}"
    fi
    if eval "[ -z \"\${$key+x}\" ]"; then
      printf -v "$key" '%s' "$val"
      export "$key"
    fi
  done < "$file"
}

# 不要用 case ~/* 或未加引号的 ${p#~/}：bash 会先把 ~ 展开成 $HOME。
expand_path() {
  local p="$1"
  if [ "${p:0:2}" = "~/" ]; then
    printf '%s\n' "$HOME/${p:2}"
  else
    printf '%s\n' "$p"
  fi
}

load_dev_host() {
  load_env_file "$ROOT/scripts/dev-host.env"
  load_env_file "$ROOT/.env.dev"

  HOST="${AIVIDEO_DEV_HOST:-${DEV_HOST:-}}"
  SSH_USER="${DEV_SSH_USER:-${AIVIDEO_DEV_USER:-}}"
  SSH_PORT="${DEV_SSH_PORT:-22}"
  SSH_KEY="${DEV_SSH_KEY:-${AIVIDEO_DEV_SSH_KEY:-}}"
  REMOTE_DIR="${AIVIDEO_DEV_REMOTE_DIR:-}"
  DOCKER_CONTAINER="${AIVIDEO_DEV_DOCKER_CONTAINER:-aivideo}"
  DOCKER_VOLUME="${AIVIDEO_DEV_DOCKER_VOLUME:-aivideo-data}"

  [ -n "$HOST" ] || fail "未配置开发机。请编辑 scripts/dev-host.env，或 export AIVIDEO_DEV_HOST=user@ip"
  case "$HOST" in
    *@*)
      [ -n "$SSH_USER" ] || SSH_USER="${HOST%@*}"
      SSH_TARGET="$HOST"
      HOST_ONLY="${HOST#*@}"
      ;;
    *)
      [ -n "$SSH_USER" ] || fail "只写了 IP 时请同时设置 DEV_SSH_USER，或改成 user@ip"
      SSH_TARGET="$SSH_USER@$HOST"
      HOST_ONLY="$HOST"
      ;;
  esac
  [ -n "$REMOTE_DIR" ] || fail "未设置 AIVIDEO_DEV_REMOTE_DIR（阿里云开发机是 /root/aivideo）"

  if [ -n "$SSH_KEY" ]; then
    SSH_KEY="$(expand_path "$SSH_KEY")"
    [ -f "$SSH_KEY" ] || fail "找不到 SSH 私钥: $SSH_KEY"
  fi

  SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -p "$SSH_PORT")
  RSH="ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -p $SSH_PORT"
  if [ -n "$SSH_KEY" ]; then
    SSH_OPTS+=(-o IdentitiesOnly=yes -i "$SSH_KEY")
    RSH="$RSH -o IdentitiesOnly=yes -i $SSH_KEY"
  fi
}

ssh_run() {
  # shellcheck disable=SC2029
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}
