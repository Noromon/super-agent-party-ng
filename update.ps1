# ============================================================
# Super Agent Party — S372 一键更新（Windows 原生，零新依赖）
#
# 八段：工具链解析 → 更新前指纹 → 杀旧实例 → auto-stash →
#       git pull → 功能标记自检 → 条件依赖同步 → 询问启动。
#
# 依赖账本：硬依赖只有 git；python/uv 与 npm 仅在对应锁文件
#   变化时才需要（纯代码更新的机器零组件需求）。PowerShell 为
#   Windows 自带组件——本脚本不要求安装 node。
# 旧「一键更新(update).bat」原样保留；新入口=双击 update.bat。
# ============================================================

$Repo = $PSScriptRoot
if (-not $Repo) { $Repo = Split-Path -Parent $MyInvocation.MyCommand.Path }
Set-Location $Repo

function Say([string]$m, [string]$c = 'Gray') { Write-Host "[update] $m" -ForegroundColor $c }
function Sec([string]$m) { Write-Host ""; Write-Host "== $m ==" -ForegroundColor Cyan }

function Resolve-Tool {
    param([string[]]$RelPaths, [string]$CmdName)
    foreach ($r in $RelPaths) {
        if ($r) { $p = Join-Path $Repo $r; if (Test-Path $p) { return $p } }
    }
    $cmd = Get-Command $CmdName -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

# ---------- 0. 工具链解析（内置优先、系统回落） ----------
Sec "0. 工具链解析"
$Git = Resolve-Tool @("Git\cmd\git.exe", "Git\bin\git.exe") "git"
if (-not $Git) { Say "git not found — hard dependency" Red; exit 1 }
Say "git      = $Git"
$Py = Resolve-Tool @("runtime\python.exe", ".venv\Scripts\python.exe", ".venv\bin\python3") "python"
if (-not $Py) { $Py = Resolve-Tool @() "python3" }
if ($Py) { Say "python   = $Py" } else { Say "python   = (not found)" Yellow }
$NodeJs = Resolve-Tool @("nodejs\node.exe") "node"
if ($NodeJs) { Say "node     = $NodeJs" } else { Say "node     = (not found)" Yellow }

# ---------- 1. 更新前指纹 ----------
Sec "1. 更新前指纹"
$Branch = (& $Git rev-parse --abbrev-ref HEAD) 2>$null
$HeadBefore = (& $Git rev-parse --short HEAD) 2>$null
$HeadInfo = (& $Git log -1 --format="%h %ad %s" --date=format:"%Y-%m-%d %H:%M") 2>$null
Say "repo     = $Repo"
Say "branch   = $Branch"
Say "HEAD     = $HeadInfo"
& $Git remote -v 2>$null | ForEach-Object { Write-Host "    remote   $_" }
& $Git branch -vv 2>$null | Select-Object -First 5 | ForEach-Object { Write-Host "    branch   $_" }
$Dirty = @(& $Git status --porcelain 2>$null)
if ($Dirty.Count) {
    Say "dirty    = $($Dirty.Count) entry(s):" Yellow
    $Dirty | Select-Object -First 20 | ForEach-Object { Write-Host "    $_" }
} else {
    Say "dirty    = clean"
}

# ---------- 2. 杀旧实例（托盘僵尸/单实例锁/文件锁三病同治） ----------
# 命中=可执行文件在本仓库内，或命令行含本仓库路径。
# 刻意不按裸 "server.py/electron" 匹配——同机多副本（v0.3.6/v0.3.7）
# 与无关 python（如 本地引擎 serve）不误杀。
Sec "2. 杀旧实例"
$Killed = @()
Get-CimInstance Win32_Process | ForEach-Object {
    $p = $_
    if ($p.ProcessId -eq $PID) { return }
    if ($p.Name -and ($p.Name -match '^(powershell|pwsh|cmd|conhost)$')) { return }
    $cl = [string]$p.CommandLine
    $ep = [string]$p.ExecutablePath
    $hit = ($ep -and $ep.StartsWith($Repo, 'OrdinalIgnoreCase')) -or
           ($cl -and $cl.Contains($Repo))
    if ($hit) {
        Say "killing  pid=$($p.ProcessId) $($p.Name)" Yellow
        & taskkill /T /F /PID $p.ProcessId 2>&1 | Out-Null
        $Killed += $p.ProcessId
    }
}
if ($Killed.Count -eq 0) { Say "no old instances found" }
else { Say "killed: $($Killed -join ', ')" }

# ---------- 3. auto-stash（破「更新脚本弄脏自己→下次 pull 被挡」自锁循环） ----------
# 脏源实况：旧 bat 删 tracked 锁文件 / uv sync+npm install 重写锁文件 /
# CRLF-LF 换血幻影。用户无本地修改印象 → stash 留档最安全。
$Stashed = $false
if ($Dirty.Count) {
    Sec "3. auto-stash"
    $Msg = "auto-update $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
    & $Git stash push -u -m $Msg 2>&1 | ForEach-Object { Write-Host ("    " + $_.ToString()) }
    if ($LASTEXITCODE -eq 0) {
        $Stashed = $true
        Say "stashed ($($Dirty.Count) entries) → 'auto-update …'（留档，验证无恙后可 git stash drop）" Green
    } else {
        Say "stash failed — pulling anyway" Yellow
    }
} else {
    Sec "3. auto-stash"
    Say "tree clean — nothing to stash"
}

# ---------- 4. git pull（无 upstream 时自动探测远端同名分支） ----------
# 本机 main-ng 曾无 tracking → 裸 git pull rc=1 整段跳过。回退链：
# upstream → origin/<branch> → 任意远端同名分支（for-each-ref 首个）。
Sec "4. git pull"
$PullArgs = @()
$Up = & $Git rev-parse --abbrev-ref '@{u}' 2>$null
if (-not $Up) {
    & $Git show-ref --verify --quiet "refs/remotes/origin/$Branch"
    if ($LASTEXITCODE -eq 0) {
        $PullArgs = @('origin', $Branch)
    } else {
        # S394c-K3：回退链优先 origin；仍无才取任意远端并醒目警告（防拉错源投毒）
        $Cands = @(& $Git for-each-ref --format='%(refname:short)' "refs/remotes/*/$Branch" 2>$null)
        $Cand = $Cands | Where-Object { $_ -like 'origin/*' } | Select-Object -First 1
        if (-not $Cand) { $Cand = $Cands | Select-Object -First 1 }
        if ($Cand -and $Cand -notlike 'origin/*') {
            Say "!! pulling from NON-origin remote '$Cand' — make sure this is the repo you intend" Yellow
        }
        if ($Cand) { $PullArgs = @([string]($Cand -split '/')[0], $Branch) }
    }
    if ($PullArgs.Count) { Say "no upstream — auto-pull $($PullArgs[0]) $Branch" Yellow }
    else { Say "no upstream and no remote branch '$Branch' found — set tracking or pull manually" Yellow }
}
$PullOut = & $Git pull @PullArgs 2>&1
$PullRc = $LASTEXITCODE
$PullOut | ForEach-Object { Write-Host ("    " + $_.ToString()) }
$HeadAfter = (& $Git rev-parse --short HEAD) 2>$null
if ($PullRc -ne 0) {
    Say "git pull failed (rc=$PullRc)" Red
    if ($Stashed) {
        Say "restoring stash…"
        & $Git stash pop 2>&1 | ForEach-Object { Write-Host ("    " + $_.ToString()) }
    }
    Say "fix the tree (see above) and re-run — nothing else was touched." Yellow
    exit 1
}
if ($HeadAfter -eq $HeadBefore) {
    Say "already up to date — HEAD unchanged ($HeadBefore)" Yellow
    Say "缺新功能？核对上方 branch/remote 是否就是带新功能的那台机器的来源" Yellow
} else {
    Say "HEAD  $HeadBefore -> $HeadAfter" Green
}
Sec "recent commits"
& $Git log -5 --format="%h %ad %s" --date=format:"%m-%d %H:%M" 2>$null | ForEach-Object { Write-Host "    $_" }

# ---------- 5. 功能标记自检（代码落没落盘一目了然） ----------
Sec "5. 功能标记自检"
$Checks = @(
    @('S365 shadow transcript', 'py/bot_transcript.py', 'transcript_delta'),
    @('S366 prefix announce', 'py/ext_tool_naming.py', 'announce_name'),
    @('S368 tool-call log', 'py/stream_gen_helpers.py', 'toolcall_log_preview'),
    @('S371 speak multi-frame', 'static/js/locales/zh-CN.js', 'screenWatchFrameMode')
)
$MarkersOk = $true
foreach ($c in $Checks) {
    $p = Join-Path $Repo $c[1]
    $ok = (Test-Path $p) -and [bool](Select-String -Path $p -Pattern $c[2] -SimpleMatch -Quiet)
    if ($ok) { Say "$($c[0]): OK" Green }
    else { Say "$($c[0]): MISSING ($($c[1]))" Red; $MarkersOk = $false }
}

# ---------- 6. 条件依赖同步（仅锁文件变化才动） ----------
Sec "6. 条件依赖同步"
if ($HeadAfter -ne $HeadBefore) {
    $Changed = @(& $Git diff --name-only $HeadBefore $HeadAfter 2>$null)
} else {
    $Changed = @()
}
$NeedUv = [bool]($Changed | Where-Object { $_ -in @('uv.lock', 'pyproject.toml') })
$NeedNpm = [bool]($Changed | Where-Object { $_ -in @('package-lock.json', 'package.json') })
if (-not $NeedUv -and -not $NeedNpm) {
    Say "no lockfile changes — skipped (zero-component update)" Green
}
if ($NeedUv) {
    $UvOk = $false
    if ($Py) {
        # S394c-K3：--frozen=严格按已提交的 uv.lock 安装，禁止更新链静默重解析依赖
        Say "uv sync --frozen via $Py -m uv"
        & $Py -m uv sync --frozen 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "    $_" }
        if ($LASTEXITCODE -eq 0) { $UvOk = $true }
    }
    if (-not $UvOk) {
        $sysUv = Get-Command uv -ErrorAction SilentlyContinue
        if ($sysUv) {
            Say "uv sync --frozen via system uv"
            & uv sync --frozen 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "    $_" }
            if ($LASTEXITCODE -eq 0) { $UvOk = $true }
        }
    }
    if (-not $UvOk) { Say "uv sync failed/missing — re-run setup_and_run?" Red }
}
if ($NeedNpm) {
    $NpmCli = Join-Path $Repo "nodejs\node_modules\npm\bin\npm-cli.js"
    $NpmOk = $false
    # S394c-K3：有 lock 用 ci（严格按锁、清装）+ --ignore-scripts（禁包 install 钩子
    # 在更新链里执行任意命令）；无 lock 才退回 install --ignore-scripts。
    $HasLock = Test-Path (Join-Path $Repo "package-lock.json")
    $NpmMode = if ($HasLock) { @('ci', '--ignore-scripts') } else { @('install', '--ignore-scripts') }
    if (-not $HasLock) { Say "no package-lock.json — falling back to install --ignore-scripts" Yellow }
    if ($NodeJs -and (Test-Path $NpmCli)) {
        Say "npm $($NpmMode -join ' ') via bundled nodejs"
        & $NodeJs $NpmCli @NpmMode 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "    $_" }
        if ($LASTEXITCODE -eq 0) { $NpmOk = $true }
    }
    if (-not $NpmOk) {
        $npm = Get-Command npm -ErrorAction SilentlyContinue
        if ($npm) {
            Say "npm $($NpmMode -join ' ') via system npm"
            & npm @NpmMode 2>&1 | Select-Object -Last 3 | ForEach-Object { Write-Host "    $_" }
            if ($LASTEXITCODE -eq 0) { $NpmOk = $true }
        }
    }
    if (-not $NpmOk) { Say "npm install failed/missing — re-run setup_and_run?" Red }
}

# ---------- 7. 可选启动（默认 Y） ----------
Sec "7. 启动"
$ans = Read-Host "Launch SAP now? [Y/n]"
if ([string]::IsNullOrWhiteSpace($ans) -or $ans -match '^[Yy]') {
    if ($NodeJs) {
        $bundled = Join-Path $Repo 'nodejs'
        if (Test-Path $bundled) { $env:PATH = "$bundled;$env:PATH" }
        $env:SAP_LOG_DIR = Join-Path $Repo 'logs'
        Start-Process -FilePath $NodeJs -ArgumentList 'start.js' -WorkingDirectory $Repo
        Say "started start.js（新进程=新代码；旧托盘僵尸已在第 2 段清掉）" Green
    } else {
        Say "node not found — launch manually（一键启动(start).bat）" Yellow
    }
} else {
    Say "skipped launch — run 一键启动(start).bat anytime"
}

# ---------- 汇总 ----------
Sec "Summary"
Say "HEAD: $HeadBefore -> $HeadAfter"
Say "killed: $($Killed.Count) process(es)"
if ($MarkersOk) { Say "markers: all OK" } else { Say "markers: MISSING (see section 5)" }
if ($Stashed) { Say "stash: 'auto-update …' kept — verify then git stash drop" }
Say "done." Green
