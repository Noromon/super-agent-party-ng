#!/usr/bin/env bash
# ============================================================
# Super Agent Party — S372 一键更新（macOS/Linux 原生，零新依赖）
#
# 八段与 update.ps1 同构：工具链解析 → 更新前指纹 → 杀旧实例 →
# auto-stash → git pull → 功能标记自检 → 条件依赖同步 → 询问启动。
#
# 依赖账本：硬依赖只有 git；python/uv 与 npm 仅在对应锁文件
# 变化时才需要（纯代码更新的机器零组件需求）。不要求安装 node。
# bash 3.2 兼容（macOS 自带 shell）：无负索引/无关联数组/mapfile。
# ============================================================
set -u
REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO" || exit 1

say()  { printf '[update] %s\n' "$1"; }
sec()  { printf '\n== %s ==\n' "$1"; }

# resolve_tool <cmd> [rel...] —— 内置相对路径优先，系统命令回落
resolve_tool() {
  local cmd="$1"; shift
  local p
  for p in "$@"; do
    if [ -f "$REPO/$p" ]; then printf '%s' "$REPO/$p"; return 0; fi
  done
  command -v "$cmd" 2>/dev/null || true
}

# ---------- 0. 工具链解析 ----------
sec "0. 工具链解析"
GIT="$(resolve_tool git Git/cmd/git.exe Git/bin/git.exe)"
if [ -z "$GIT" ]; then say "git not found — hard dependency"; exit 1; fi
say "git      = $GIT"
PY="$(resolve_tool python runtime/python.exe .venv/bin/python3)"
if [ -n "$PY" ]; then say "python   = $PY"; else say "python   = (not found)"; fi
NODEJS="$(resolve_tool node nodejs/node.exe)"
if [ -n "$NODEJS" ]; then say "node     = $NODEJS"; else say "node     = (not found)"; fi

# ---------- 1. 更新前指纹 ----------
sec "1. 更新前指纹"
BRANCH="$("$GIT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
HEAD_BEFORE="$("$GIT" rev-parse --short HEAD 2>/dev/null)"
HEAD_INFO="$("$GIT" log -1 --format='%h %ad %s' --date=format:'%Y-%m-%d %H:%M' 2>/dev/null)"
say "repo     = $REPO"
say "branch   = $BRANCH"
say "HEAD     = $HEAD_INFO"
"$GIT" remote -v 2>/dev/null | sed 's/^/    remote   /'
"$GIT" branch -vv 2>/dev/null | head -5 | sed 's/^/    branch   /'
DIRTY="$("$GIT" status --porcelain 2>/dev/null)"
if [ -n "$DIRTY" ]; then
  N_DIRTY="$(printf '%s\n' "$DIRTY" | wc -l | tr -d ' ')"
  say "dirty    = $N_DIRTY entry(s):"
  printf '%s\n' "$DIRTY" | head -20 | sed 's/^/    /'
else
  say "dirty    = clean"
fi

# ---------- 2. 杀旧实例（托盘僵尸/单实例锁/文件锁三病同治） ----------
# 命中=cwd 或 exe 在本仓库内，或命令行含本仓库路径。
# 刻意不按裸 "server.py/electron" 匹配——同机多副本不误杀。
sec "2. 杀旧实例"
KILLED=""
for pid in $(pgrep -f 'server\.py|start\.js|electron' 2>/dev/null || true); do
  [ "$pid" = "$$" ] && continue
  cwd="$(readlink "/proc/$pid/cwd" 2>/dev/null || lsof -a -d cwd -p "$pid" -Fn 2>/dev/null | sed -n 's/^n//p')"
  exe="$(readlink "/proc/$pid/exe" 2>/dev/null || ps -o comm= -p "$pid" 2>/dev/null | tr -d ' ')"
  cl="$(ps -o command= -p "$pid" 2>/dev/null)"
  hit=0
  case "$cwd" in "$REPO"*) hit=1;; esac
  case "$exe" in "$REPO"*) hit=1;; esac
  case "$cl"  in *"$REPO"*) hit=1;; esac
  if [ "$hit" = "1" ]; then
    say "killing  pid=$pid $exe"
    # 子进程树：先杀直系再杀本体（electron 的 GPU/renderer 随主进程退）
    for child in $(pgrep -P "$pid" 2>/dev/null || true); do kill -9 "$child" 2>/dev/null || true; done
    kill -9 "$pid" 2>/dev/null || true
    KILLED="$KILLED $pid"
  fi
done
if [ -z "$KILLED" ]; then say "no old instances found"; else say "killed:$KILLED"; fi

# ---------- 3. auto-stash ----------
# 脏源实况：旧 bat 删 tracked 锁文件 / uv sync+npm install 重写锁文件 /
# CRLF-LF 换血幻影。用户无本地修改印象 → stash 留档最安全。
STASHED=0
if [ -n "$DIRTY" ]; then
  sec "3. auto-stash"
  MSG="auto-update $(date '+%Y-%m-%d %H:%M:%S')"
  "$GIT" stash push -u -m "$MSG" && STASHED=1 && say "stashed → '$MSG'（留档，验证无恙后可 git stash drop）"
else
  sec "3. auto-stash"
  say "tree clean — nothing to stash"
fi

# ---------- 4. git pull（无 upstream 时自动探测远端同名分支） ----------
# 回退链：upstream → origin/<branch> → 任意远端同名分支（for-each-ref 首个）。
sec "4. git pull"
PULL_ARGS=""
UP="$("$GIT" rev-parse --abbrev-ref '@{u}' 2>/dev/null)"
if [ -z "$UP" ]; then
  if "$GIT" show-ref --verify --quiet "refs/remotes/origin/$BRANCH"; then
    PULL_ARGS="origin $BRANCH"
  else
    CAND="$("$GIT" for-each-ref --format='%(refname:short)' "refs/remotes/*/$BRANCH" 2>/dev/null | head -1)"
    [ -n "$CAND" ] && PULL_ARGS="${CAND%/*} $BRANCH"
  fi
  if [ -n "$PULL_ARGS" ]; then say "no upstream — auto-pull $PULL_ARGS"
  else say "no upstream and no remote branch '$BRANCH' — set tracking or pull manually"; fi
fi
# shellcheck disable=SC2086
"$GIT" pull $PULL_ARGS
RC=$?
HEAD_AFTER="$("$GIT" rev-parse --short HEAD 2>/dev/null)"
if [ "$RC" -ne 0 ]; then
  say "git pull failed (rc=$RC)"
  if [ "$STASHED" = "1" ]; then
    say "restoring stash…"
    "$GIT" stash pop
  fi
  say "fix the tree (see above) and re-run — nothing else was touched."
  exit 1
fi
if [ "$HEAD_AFTER" = "$HEAD_BEFORE" ]; then
  say "already up to date — HEAD unchanged ($HEAD_BEFORE)"
  say "缺新功能？核对上方 branch/remote 是否就是带新功能的那台机器的来源"
else
  say "HEAD  $HEAD_BEFORE -> $HEAD_AFTER"
fi
sec "recent commits"
"$GIT" log -5 --format='%h %ad %s' --date=format:'%m-%d %H:%M' 2>/dev/null | sed 's/^/    /'

# ---------- 5. 功能标记自检 ----------
sec "5. 功能标记自检"
MARKERS_OK=1
check_marker() {  # <label> <file> <needle>
  if [ -f "$REPO/$2" ] && grep -qF -- "$3" "$REPO/$2"; then
    say "$1: OK"
  else
    say "$1: MISSING ($2)"; MARKERS_OK=0
  fi
}
check_marker "S365 shadow transcript" "py/bot_transcript.py" "transcript_delta"
check_marker "S366 prefix announce" "py/ext_tool_naming.py" "announce_name"
check_marker "S368 tool-call log" "py/stream_gen_helpers.py" "toolcall_log_preview"
check_marker "S371 speak multi-frame" "static/js/locales/zh-CN.js" "screenWatchFrameMode"

# ---------- 6. 条件依赖同步（仅锁文件变化才动） ----------
sec "6. 条件依赖同步"
if [ "$HEAD_AFTER" != "$HEAD_BEFORE" ]; then
  CHANGED="$("$GIT" diff --name-only "$HEAD_BEFORE" "$HEAD_AFTER" 2>/dev/null)"
else
  CHANGED=""
fi
NEED_UV=0; NEED_NPM=0
case "$CHANGED" in *uv.lock*|*pyproject.toml*) NEED_UV=1;; esac
case "$CHANGED" in *package-lock.json*|*package.json*) NEED_NPM=1;; esac
if [ "$NEED_UV" = "1" ]; then
  UV_OK=0
  # S409（对齐 update.ps1 S394c-K3）：--frozen=严格按已提交的 uv.lock 安装，
  # 禁止更新链静默重解析依赖（漂移=不可复现+可被上游新版本污染）。
  if [ -n "$PY" ] && "$PY" -m uv sync --frozen; then UV_OK=1; fi
  if [ "$UV_OK" = "0" ] && command -v uv >/dev/null 2>&1 && uv sync --frozen; then UV_OK=1; fi
  if [ "$UV_OK" = "1" ]; then say "uv sync --frozen OK"; else say "uv sync --frozen failed/missing — re-run setup_and_run?"; fi
fi
if [ "$NEED_NPM" = "1" ]; then
  NPM_OK=0
  NPM_CLI="$REPO/nodejs/node_modules/npm/bin/npm-cli.js"
  # S409（对齐 update.ps1 S394c-K3）：有 lock 用 ci（严格按锁、清装）+ --ignore-scripts
  # （禁包 install 钩子在更新链里执行任意命令=供应链 RCE 面）；无 lock 才退回 install
  # --ignore-scripts。--ignore-scripts 两态都加，仅子命令 ci/install 随锁切换。
  if [ -f "$REPO/package-lock.json" ]; then NPM_SUB="ci"; else NPM_SUB="install"; say "no package-lock.json — falling back to install --ignore-scripts"; fi
  if [ -n "$NODEJS" ] && [ -f "$NPM_CLI" ] && "$NODEJS" "$NPM_CLI" "$NPM_SUB" --ignore-scripts; then NPM_OK=1; fi
  if [ "$NPM_OK" = "0" ] && command -v npm >/dev/null 2>&1 && npm "$NPM_SUB" --ignore-scripts; then NPM_OK=1; fi
  if [ "$NPM_OK" = "1" ]; then say "npm $NPM_SUB --ignore-scripts OK"; else say "npm install failed/missing — re-run setup_and_run?"; fi
fi
if [ "$NEED_UV" = "0" ] && [ "$NEED_NPM" = "0" ]; then
  say "no lockfile changes — skipped (zero-component update)"
fi

# ---------- 7. 可选启动（默认 Y） ----------
sec "7. 启动"
printf 'Launch SAP now? [Y/n] '
read -r ANS || ANS="y"
case "$ANS" in
  ''|[Yy]*)
    if [ -n "$NODEJS" ]; then
      [ -d "$REPO/nodejs" ] && PATH="$REPO/nodejs:$PATH"
      export PATH
      SAP_LOG_DIR="$REPO/logs" nohup "$NODEJS" start.js >/dev/null 2>&1 &
      say "started start.js（detached；新进程=新代码）"
    else
      say "node not found — launch manually（npm run dev）"
    fi
    ;;
  *)
    say "skipped launch — run ./update.sh / npm run dev anytime"
    ;;
esac

# ---------- 汇总 ----------
sec "Summary"
say "HEAD: $HEAD_BEFORE -> $HEAD_AFTER"
say "killed:${KILLED:- none}"
if [ "$MARKERS_OK" = "1" ]; then say "markers: all OK"; else say "markers: MISSING (see section 5)"; fi
if [ "$STASHED" = "1" ]; then say "stash: 'auto-update …' kept — verify then git stash drop"; fi
say "done."
exit 0
