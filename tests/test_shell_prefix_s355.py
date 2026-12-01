# -*- coding: utf-8 -*-
"""S355（对齐 opencode）：shell "总是允许"从前缀粒度——落库/校验/路由。

旧语义批一次 shell=allowed_tools 记整工具名=任意命令全开（全链路最粗
权限洞）。新语义：批命令拆段（&& || ; |），只记各子命令前两 token 前缀
到 allowed_commands[tool]；校验要求**全部**段命中，任一段未命中/不可解析
→ 送审（fail-closed）。存量 allowed_tools 整项授权保留（不静默收窄）。
"""
import asyncio
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import agent  # noqa: E402
from py import shell_prefix as SP  # noqa: E402

AE_SRC = (_ROOT / "py" / "approval_exec.py").read_text(encoding="utf-8")
TH_SRC = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")


class TestParse:
    def test_simple_and_chain(self):
        assert SP.split_subcommands("git status") == [["git", "status"]]
        segs = SP.split_subcommands("git add . && git commit -m x ; ls")
        assert segs == [["git", "add", "."], ["git", "commit", "-m", "x"], ["ls"]]

    def test_operator_in_quotes_not_split(self):
        segs = SP.split_subcommands("git commit -m 'a && b'")
        assert segs is not None and len(segs) == 1

    def test_unparseable_fail_closed(self):
        assert SP.split_subcommands("") is None
        assert SP.split_subcommands('git commit -m "unclosed') is None
        assert SP.split_subcommands("echo $(whoami)") is None
        assert SP.split_subcommands("cat f `id`") is None


class TestPrefix:
    def test_env_stripped_sudo_kept(self):
        assert SP.command_prefix(["FOO=1", "NODE_ENV=x", "git", "commit"]) == "git commit"
        assert SP.command_prefix(["sudo", "rm"]) == "sudo rm"
        assert SP.command_prefix([]) is None

    def test_prefixes_for_chain(self):
        assert SP.command_prefixes_for("FOO=1 git add . && ls") == ["git add", "ls"]

    def test_allowed_requires_all_segments(self):
        ok = ["git commit", "git push"]
        assert SP.command_allowed("git commit -m x && git push", ok) is True
        assert SP.command_allowed("git commit -m x && rm -rf /", ok) is False
        assert SP.command_allowed("rm -rf x", ["git"]) is False
        assert SP.command_allowed("echo $(pwd)", ["echo pwd"]) is False  # 不可解析=不放行
        assert SP.command_allowed("ls", []) is False


class TestConfig:
    def test_roundtrip_dedupe_coexist(self, tmp_path):
        cwd = str(tmp_path)
        agent.add_tool_to_project_config(cwd, "edit_tool_local")
        agent.add_commands_to_project_config(cwd, "shell_tool_local", ["git commit", "git commit", " ls "])
        assert agent.get_allowed_commands(cwd, "shell_tool_local") == ["git commit", "ls"]
        cfg = json.loads((tmp_path / ".party" / "config.json").read_text(encoding="utf-8"))
        assert cfg["allowed_tools"] == ["edit_tool_local"]  # 存量整项不受影响
        assert cfg["allowed_commands"]["shell_tool_local"] == ["git commit", "ls"]

    def test_missing_everything_empty(self, tmp_path):
        assert agent.get_allowed_commands(str(tmp_path), "shell_tool_local") == []
        agent.add_commands_to_project_config("", "t", ["x"])  # 空 cwd 静默 no-op
        assert agent.get_allowed_commands(str(tmp_path), "t") == []


class TestRecordRouting:
    def test_shell_records_prefix_not_tool(self, tmp_path):
        from py.approval_exec import record_always_allow
        saved = []
        ok, err = asyncio.run(record_always_allow(
            "shell_tool_local", {}, str(tmp_path), lambda s: asyncio.sleep(0, saved.append(s)),
            tool_params={"command": "git commit -m ok"}))
        assert (ok, err) == (True, None)
        assert agent.get_allowed_commands(str(tmp_path), "shell_tool_local") == ["git commit"]
        assert not agent.is_tool_allowed_by_project_config(str(tmp_path), "shell_tool_local")

    def test_unparseable_falls_back_to_full_tool(self, tmp_path):
        from py.approval_exec import record_always_allow
        ok, err = asyncio.run(record_always_allow(
            "shell_tool_local", {}, str(tmp_path), lambda s: asyncio.sleep(0),
            tool_params={"command": "echo $(id)"}))
        assert ok
        assert agent.is_tool_allowed_by_project_config(str(tmp_path), "shell_tool_local")
        assert agent.get_allowed_commands(str(tmp_path), "shell_tool_local") == []

    def test_missing_params_falls_back(self, tmp_path):
        from py.approval_exec import record_always_allow
        ok, _ = asyncio.run(record_always_allow(
            "shell_tool_wsl", {}, str(tmp_path), lambda s: asyncio.sleep(0)))
        assert ok
        assert agent.is_tool_allowed_by_project_config(str(tmp_path), "shell_tool_wsl")


class TestWiringPins:
    def test_hooks_rule_d2(self):
        assert "shell_prefix.SHELL_TOOLS" in TH_SRC
        assert "command_allowed" in TH_SRC
        assert "get_allowed_commands" in TH_SRC

    def test_exec_routes_prefix(self):
        assert "add_commands_to_project_config" in AE_SRC
        assert "command_prefixes_for" in AE_SRC

    def test_shell_tools_set(self):
        assert SP.SHELL_TOOLS == {"shell_tool_local", "shell_tool_wsl", "docker_sandbox"}
