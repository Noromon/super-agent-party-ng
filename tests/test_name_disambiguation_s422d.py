# -*- coding: utf-8 -*-
# S422d 守卫：跨源撞名「内置保留名胜出 + 外置源重命名消歧义」（T2#3 来源倒挂）。
# 旧 _TOOL_HOOKS 名为内置唯一权威执行表，但 classify_source 把 mcp 排在 builtin 之前：
# MCP 暴露与内置同名工具时治理判 mcp、执行器跑内置 hook，且公告层同名重复声明。
# 修复：保留名一律归内置；外置同名公告加 mcp__<tag>__ 前缀；执行/治理按注册表反解回
# (server, 原名)。本批钉死消歧义函数 + 判源 + 公告 + 反解路由。
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s422d"))

import py.tool_allowlist as ta  # noqa: E402
import py.tool_dispatch as td  # noqa: E402
import py.tool_hooks as th  # noqa: E402
from py import tool_catalog as tc  # noqa: E402
from py.tool_assembly import _disambiguate_mcp  # noqa: E402
from py.tool_catalog import SOURCE_BUILTIN, SOURCE_MCP, classify_source  # noqa: E402
from py.tool_name_ns import (mcp_announce_name, mcp_resolve_original,  # noqa: E402
                             reserved_builtin_names)

RESERVED = {"read_file_tool_local"}


class FakeConn:
    def __init__(self, tools):
        self.tools = tools


class FakeMCP:
    def __init__(self, tools):
        self._conn = FakeConn(tools)
        self._config = {}
        self.calls = []

    async def call_tool(self, name, params, timeout=None):
        self.calls.append((name, params, timeout))
        return "MCP-RESULT:" + name


def _settings(cc):
    return {"CLISettings": {"engine": "local", "cc_path": cc, "enabled": True},
            "localEnvSettings": {"permissionMode": "yolo"},
            "HASettings": {"enabled": False},
            "chromeMCPSettings": {"enabled": False, "type": "external"},
            "sqlSettings": {"enabled": False}}


class TestNaming:
    def test_reserved_collision_prefixed(self):
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        assert ann.startswith("mcp__") and ann.endswith("__read_file_tool_local")
        assert ann != "read_file_tool_local"

    def test_non_collision_raw(self):
        assert mcp_announce_name("srv1", "safe_tool", RESERVED) == "safe_tool"

    def test_resolve_roundtrip(self):
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        mcp = {"srv1": FakeMCP({"read_file_tool_local": {}})}
        assert mcp_resolve_original(mcp, ann, RESERVED) == ("srv1", "read_file_tool_local")

    def test_resolve_non_prefixed_none(self):
        assert mcp_resolve_original({"srv1": FakeMCP({"x": {}})}, "read_file_tool_local", RESERVED) is None

    def test_distinct_servers_distinct_tag(self):
        a = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        b = mcp_announce_name("srv2", "read_file_tool_local", RESERVED)
        assert a != b

    def test_reserved_provider(self):
        assert reserved_builtin_names({"a": 1, "b": 2}) == {"a", "b"}


class TestClassifyReservedWins:
    def _mcp(self):
        return {"srv1": FakeMCP({"read_file_tool_local": {}, "safe_tool": {}})}

    def test_reserved_builtin_wins_over_mcp(self):
        src, _ = classify_source("read_file_tool_local", {}, hooks={"read_file_tool_local": object()},
                                 ext_tools={}, mcp_clients=self._mcp())
        assert src == SOURCE_BUILTIN  # 撞名：保留名胜，非 mcp

    def test_announced_resolves_to_mcp(self):
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        src, _ = classify_source(ann, {}, hooks={"read_file_tool_local": object()},
                                 ext_tools={}, mcp_clients=self._mcp())
        assert src == SOURCE_MCP

    def test_normal_mcp_name_still_mcp(self):
        src, _ = classify_source("safe_tool", {}, hooks={"read_file_tool_local": object()},
                                 ext_tools={}, mcp_clients=self._mcp())
        assert src == SOURCE_MCP


class TestAssemblyDisambiguation:
    def test_renames_only_collision_no_mutation(self):
        funcs = [{"type": "function", "function": {"name": "read_file_tool_local"}},
                 {"type": "function", "function": {"name": "safe_tool"}}]
        out = _disambiguate_mcp(funcs, "srv1", RESERVED)
        assert out[0]["function"]["name"].startswith("mcp__")
        assert out[1]["function"]["name"] == "safe_tool"
        # 原列表（客户端缓存）逐字未动
        assert funcs[0]["function"]["name"] == "read_file_tool_local"
        assert funcs[1]["function"]["name"] == "safe_tool"

    def test_no_reserved_no_change(self):
        funcs = [{"type": "function", "function": {"name": "read_file_tool_local"}}]
        assert _disambiguate_mcp(funcs, "srv1", None) is funcs


class TestDispatchReverse:
    def test_announced_routes_to_original(self, monkeypatch):
        fake = FakeMCP({"read_file_tool_local": {}})
        monkeypatch.setattr(td.app_state, "mcp_client_list", {"srv1": fake}, raising=False)
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        out = asyncio.run(td.dispatch_unknown_tool(
            ann, {"path": "a.txt"}, set(RESERVED), {}, (lambda *a: None), settings={}))
        assert out == "MCP-RESULT:read_file_tool_local"
        assert fake.calls and fake.calls[0][0] == "read_file_tool_local"  # 原名调用

    def test_candidate_pool_includes_announced(self, monkeypatch):
        fake = FakeMCP({"read_file_tool_local": {}})
        monkeypatch.setattr(td.app_state, "mcp_client_list", {"srv1": fake}, raising=False)
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        # 调一个近似但不存在的名字，纠错候选池应含消歧义公告名
        out = asyncio.run(td.dispatch_unknown_tool(
            "read_file_tool_loca", {}, set(RESERVED), {}, (lambda *a: None), settings={}))
        assert ann in out  # 候选提示含消歧义公告名


class TestEndToEndRouting:
    def test_reserved_name_runs_builtin_not_mcp(self, monkeypatch, tmp_path):
        async def _fake(path):
            return "READ:" + path
        monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(
            _TOOL_HOOKS={"read_file_tool_local": _fake}, node_ext_mcp_tools={}))
        monkeypatch.setattr(tc, "_runtime_hooks", lambda: {"read_file_tool_local": object()})
        fake = FakeMCP({"read_file_tool_local": {}})
        monkeypatch.setattr(tc, "_runtime_registries", lambda: {
            "mcp_clients": {"srv1": fake}, "ha_client": None,
            "chrome_client": None, "sql_client": None})
        ta.bind_from_tools([{"function": {"name": "read_file_tool_local"}}])
        out = asyncio.run(th._dispatch_tool_impl(
            "read_file_tool_local", {"path": "a.txt"}, _settings(str(tmp_path))))
        assert out == "READ:a.txt"   # 内置胜出
        assert fake.calls == []      # MCP 未被调用

    def test_announced_name_runs_mcp(self, monkeypatch, tmp_path):
        fake = FakeMCP({"read_file_tool_local": {}})
        monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(
            _TOOL_HOOKS={"read_file_tool_local": (lambda path: "READ:" + path)},
            node_ext_mcp_tools={}))
        monkeypatch.setattr(tc, "_runtime_hooks", lambda: {"read_file_tool_local": object()})
        monkeypatch.setattr(tc, "_runtime_registries", lambda: {
            "mcp_clients": {"srv1": fake}, "ha_client": None,
            "chrome_client": None, "sql_client": None})
        monkeypatch.setattr(td.app_state, "mcp_client_list", {"srv1": fake}, raising=False)
        ann = mcp_announce_name("srv1", "read_file_tool_local", RESERVED)
        ta.bind_from_tools([{"function": {"name": ann}}])
        out = asyncio.run(th._dispatch_tool_impl(
            ann, {"path": "a.txt"}, _settings(str(tmp_path))))
        assert out == "MCP-RESULT:read_file_tool_local"
        assert fake.calls[0][0] == "read_file_tool_local"
