# S413 Phase2：tool_catalog 作为 _dispatch_tool_impl「如何派发」的唯一权威。
# 在 yolo（闸门豁免）下验证 catalog 分类驱动路由：external→dispatch_external_tool、
# task→dispatch_task_center_tool、builtin→_TOOL_HOOKS 调用。零行为漂移（命中集合等价）。
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s413"))

import py.tool_hooks as th  # noqa: E402
import py.tool_allowlist as ta  # noqa: E402


def _settings(cc):
    return {"CLISettings": {"engine": "local", "cc_path": cc, "enabled": True},
            "localEnvSettings": {"permissionMode": "yolo"},
            "HASettings": {"enabled": False},
            "chromeMCPSettings": {"enabled": False, "type": "external"},
            "sqlSettings": {"enabled": False}}


def test_routing_external_to_dispatch_external(monkeypatch, tmp_path):
    monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(_TOOL_HOOKS={"_x": object()}, node_ext_mcp_tools={}))
    called = {}

    async def _fake_ext(name, params, settings):
        called["ext"] = name
        return ("foo", "EXT-OK")
    monkeypatch.setattr(th, "_dispatch_external_tool", _fake_ext)
    ta.bind_from_tools([{"function": {"name": "custom_http_foo"}}])
    out = asyncio.run(th._dispatch_tool_impl("custom_http_foo", {}, _settings(str(tmp_path))))
    assert out == "EXT-OK" and called.get("ext") == "custom_http_foo"


def test_routing_task_to_task_center(monkeypatch, tmp_path):
    monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(_TOOL_HOOKS={"_x": object()}, node_ext_mcp_tools={}))
    called = {}

    async def _fake_task(name, params, settings):
        called["task"] = name
        return "TASK-OK"
    monkeypatch.setattr(th, "_dispatch_task_center_tool", _fake_task)
    ta.bind_from_tools([{"function": {"name": "query_task_progress"}}])
    out = asyncio.run(th._dispatch_tool_impl("query_task_progress", {}, _settings(str(tmp_path))))
    assert out == "TASK-OK" and called.get("task") == "query_task_progress"


def test_routing_builtin_invokes_hook(monkeypatch, tmp_path):
    async def _fake(path):
        return "READ:" + path
    monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(
        _TOOL_HOOKS={"read_file_tool_local": _fake}, node_ext_mcp_tools={}))
    ta.bind_from_tools([{"function": {"name": "read_file_tool_local"}}])
    out = asyncio.run(th._dispatch_tool_impl("read_file_tool_local", {"path": "a.txt"}, _settings(str(tmp_path))))
    assert out == "READ:a.txt"


def test_routing_external_takes_precedence_over_unknown(monkeypatch, tmp_path):
    # custom_http_ 名不在 hooks；catalog 判 external → 不误落 _dispatch_unknown_tool
    monkeypatch.setattr(th, "_srv", lambda: SimpleNamespace(_TOOL_HOOKS={}, node_ext_mcp_tools={}))
    called = {}

    async def _fake_ext(name, params, settings):
        called["ext"] = True
        return ("foo", "EXT2")
    monkeypatch.setattr(th, "_dispatch_external_tool", _fake_ext)
    ta.bind_from_tools([{"function": {"name": "custom_http_zz"}}])
    out = asyncio.run(th._dispatch_tool_impl("custom_http_zz", {}, _settings(str(tmp_path))))
    assert out == "EXT2" and called.get("ext")
