# -*- coding: utf-8 -*-
"""S372 pins：一键更新三件套——八段同构 / 薄壳零 node 依赖 / BOM /
标记自检四哨兵 / 条件依赖同步。"""
import shutil
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
PS1_P = _ROOT / "update.ps1"
SH_P = _ROOT / "update.sh"
BAT_P = _ROOT / "update.bat"

PS1 = PS1_P.read_text(encoding="utf-8-sig")
SH = SH_P.read_text(encoding="utf-8")
BAT = BAT_P.read_text(encoding="utf-8")

# 四代功能哨兵（两段脚本的标记自检表必须同表）
SENTINELS = ("transcript_delta", "announce_name",
             "toolcall_log_preview", "screenWatchFrameMode")


def _bash():
    b = shutil.which("bash")
    if b:
        return b
    for rel in (r"Git\bin\bash.exe", r"Git\usr\bin\bash.exe"):
        p = _ROOT / rel
        if p.exists():
            return str(p)
    return None


def test_files_exist():
    for p in (PS1_P, SH_P, BAT_P):
        assert p.is_file(), p.name


def test_bat_thin_shim():
    assert "update.ps1" in BAT and "pause" in BAT
    assert "node update.js" not in BAT          # 入口零 node 依赖


def test_ps1_bom():
    # PS 5.1 中文输出依赖 UTF-8 BOM（无 BOM 按 ANSI 解码=乱码）
    assert PS1_P.read_bytes()[:3] == b"\xef\xbb\xbf"


def test_sh_syntax():
    b = _bash()
    if not b:
        return                                   # 本机无 bash=跳过（仓库自带 Git\bin\bash）
    r = subprocess.run([b, "-n", str(SH_P)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_ps1_parses():
    ps = (
        "$t=$null;$e=$null;"
        f"[System.Management.Automation.Language.Parser]::ParseFile('{PS1_P}',[ref]$t,[ref]$e)|Out-Null;"
        "$e|ForEach-Object{Write-Host $_.Message};"
        "if($e.Count){exit 1}"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_ps1_stages():
    for frag in ("stash push", "taskkill /T /F", "$Git pull", "Read-Host",
                 "start.js", "-m uv sync", "npm-cli.js", "uv.lock",
                 "package-lock.json", "rev-parse --abbrev-ref",
                 "Get-CimInstance Win32_Process",
                 "for-each-ref", "show-ref --verify"):
        assert frag in PS1, frag
    for s in SENTINELS:
        assert s in PS1, s


def test_sh_stages():
    for frag in ("stash push", "pgrep", "kill -9", '"$GIT" pull', "read -r",
                 "start.js", "-m uv sync", "npm-cli.js", "uv.lock",
                 "package-lock.json", "rev-parse --abbrev-ref",
                 "for-each-ref", "show-ref --verify"):
        assert frag in SH, frag
    for s in SENTINELS:
        assert s in SH, s
