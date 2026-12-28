# -*- coding: utf-8 -*-
"""S444: 工具可信度三病回归（SAP 自诊实证驱动）。

① search 假阴性：rg 默认 gitignore+hidden 双过滤把 .opencode 工作区内容整片吞掉
   （「搜 0 / files_scanned=1」悖论）；py 引擎剪枝同禁点目录，且 os.walk 对显式
   单文件目标不产出。② glob 假阴性：Python 3.13 pathlib 尾 '/**' 只匹配目录，
   工具 is_file 过滤后恒 0。③ read 截断被当 EOF：无总行数、无「非 EOF」声明。
"""
import asyncio
import io
import os
import sys
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s444_")

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import cli_tool  # noqa: E402
from py.tool_output_store import find_ripgrep  # noqa: E402


def _mk_tree(root: Path):
    (root / ".opencode" / "plans").mkdir(parents=True)
    (root / ".opencode" / "plans" / "x.md").write_text("# 标题\n### A2 端点/端口\n", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "y.md").write_text("也有 端口 一词\n", encoding="utf-8")
    (root / ".private").mkdir()
    (root / ".private" / "z.md").write_text("隐藏组 端口\n", encoding="utf-8")
    (root / ".cache").mkdir()
    (root / ".cache" / "w.md").write_text("缓存组 端口\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text("doc a\n", encoding="utf-8")


def _patch_cwd(monkeypatch, root):
    async def fake_cwd():
        return str(root)
    monkeypatch.setattr(cli_tool, "_get_current_cwd", fake_cwd)


class TestSearchDotDirTrust:
    def test_py_engine_hits_opencode_content(self, monkeypatch, tmp_path):
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        monkeypatch.setattr("py.tool_output_store.find_ripgrep", lambda: None)
        r = asyncio.run(cli_tool._search_one("端口", "."))
        assert ".opencode/plans/x.md" in r, f"py 引擎仍漏 .opencode: {r[:200]}"
        assert "sub/y.md" in r
        assert ".private" in r and ".cache" not in r  # S445：点目录放行，skip 目录照旧

    def test_py_engine_single_file_target(self, monkeypatch, tmp_path):
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        monkeypatch.setattr("py.tool_output_store.find_ripgrep", lambda: None)
        r = asyncio.run(cli_tool._search_one("端口", ".opencode/plans/x.md"))
        assert "0 matches" not in r and ".opencode/plans/x.md" in r

    def test_rg_engine_hits_opencode_content(self, monkeypatch, tmp_path):
        rg = find_ripgrep()
        if not rg:
            pytest.skip("no ripgrep")
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        r = asyncio.run(cli_tool._search_one("端口", "."))
        assert ".opencode/plans/x.md" in r, f"rg 引擎仍漏 .opencode: {r[:200]}"
        assert ".private" in r and ".cache" not in r  # S445：与 py 引擎同口径

    def test_rg_engine_no_whitelist_poison(self, monkeypatch, tmp_path):
        # S445 根因钉：曾有正向 glob → rg 白名单模式把普通目录整片清零
        rg = find_ripgrep()
        if not rg:
            pytest.skip("no ripgrep")
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        r = asyncio.run(cli_tool._search_one("端口", "."))
        assert "sub/y.md" in r, f"白名单模式复发（普通目录被清零）: {r[:200]}"
        assert "files_scanned=0" not in r


class TestRgArgv:
    class _Proc:
        def __init__(self, cmd):
            self.cmd = cmd
            self.stdout = iter([])
            self.stderr = io.StringIO("")
            self.returncode = 0

        def poll(self):
            return 0

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    def _capture(self, monkeypatch, fn, *args):
        seen = {}

        def fake_popen(cmd, **kw):
            seen["cmd"] = cmd
            return TestRgArgv._Proc(cmd)

        monkeypatch.setattr(cli_tool.subprocess, "Popen", fake_popen)
        fn(*args)
        return seen["cmd"]

    def test_search_cmd_negatives_only_no_whitelist(self, monkeypatch):
        cmd = self._capture(monkeypatch, cli_tool._rg_search_collect,
                            "rg", ".", "T", "pat", "", False, 10)
        assert "--hidden" in cmd and "--no-ignore" in cmd
        assert "-I" not in cmd, "-I=--no-filename 会丢路径前缀，行解析器整片丢弃"
        gvals = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--glob"]
        assert gvals, "skip globs 丢失"
        assert all(g.startswith("!") for g in gvals), f"出现正向 glob（白名单模式毒根）: {gvals}"

    def test_files_count_cmd_same_parity(self, monkeypatch):
        cmd = self._capture(monkeypatch, cli_tool._rg_files_count, "rg", ".", "T")
        assert "--hidden" in cmd and "--no-ignore" in cmd
        gvals = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--glob"]
        assert all(g.startswith("!") for g in gvals)


class TestGlobTrust:
    @pytest.mark.parametrize("raw,expect", [
        ("**", "**/*"),
        ("docs/**", "docs/**/*"),
        ("d/", "d/*"),
        ("**.py", "**/*.py"),
        ("a/b.md", "a/b.md"),
    ])
    def test_normalize(self, raw, expect):
        assert cli_tool._normalize_glob_pattern(raw, os.getcwd()) == expect

    def test_docs_doublestar_returns_files(self, monkeypatch, tmp_path):
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        r = asyncio.run(cli_tool.glob_files_tool_local("docs/**"))
        assert "docs/a.md" in r

    def test_opencode_files_globbable(self, monkeypatch, tmp_path):
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        r = asyncio.run(cli_tool.glob_files_tool_local("**/*.md"))
        assert ".opencode/plans/x.md" in r
        assert ".private" in r and ".cache" not in r  # S445：仅 skip 目录被排除

    def test_no_match_echoes_as_run_pattern(self, monkeypatch, tmp_path):
        _mk_tree(tmp_path)
        _patch_cwd(monkeypatch, tmp_path)
        r = asyncio.run(cli_tool.glob_files_tool_local("zzz/**"))
        assert "as-run: 'zzz/**/*'" in r


class TestReadTruncationTransparency:
    def test_read_declares_total_and_not_eof(self, monkeypatch, tmp_path):
        _patch_cwd(monkeypatch, tmp_path)
        f = tmp_path / "big.md"
        f.write_text("\n".join(f"L{i}" for i in range(1, 1501)), encoding="utf-8")
        r = asyncio.run(cli_tool.read_file_tool_local("big.md"))
        assert "TRUNCATED at line 1000 of 1500 total" in r
        assert "NOT end of file" in r
        assert "start_line=1001" in r

    def test_range_declares_not_eof(self, monkeypatch, tmp_path):
        _patch_cwd(monkeypatch, tmp_path)
        f = tmp_path / "wide.md"
        f.write_text("\n".join("x" * 1500 + str(i) for i in range(60)), encoding="utf-8")
        r = asyncio.run(cli_tool.read_file_range_tool_local("wide.md", 1, None))
        assert "NOT end of file" in r
        assert "Continue with start_line=" in r
