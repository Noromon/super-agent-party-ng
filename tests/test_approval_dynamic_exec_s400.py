# S400：批复执行内联查找动态工具（ext/MCP）——_run_approved_hook 只查
# _TOOL_HOOKS 时动态工具永不执行（"not found" 卡壳根因）。内联查找：
# MCP 客户端（_conn.tools）→ Node 扩展（S366 公告名反解 + 裸名匹配）；
# 两处皆无保留 C-19 提示。本地钩子路径行为不变。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s400"))

import py.approval_exec as ae  # noqa: E402


class _FakeSrv:
    def __init__(self, hooks=None, ext_tools=None):
        self._TOOL_HOOKS = hooks or {}
        self.node_ext_mcp_tools = ext_tools or {}


def _wire(monkeypatch, hooks=None, ext_tools=None):
    fake = _FakeSrv(hooks, ext_tools)
    monkeypatch.setattr(ae, "_srv", lambda: fake)
    return fake


class _FakeConn:
    def __init__(self, tools):
        self.tools = tools


class _FakeMcpClient:
    def __init__(self, tools, result="mcp-ok"):
        self._conn = _FakeConn(tools)
        self._config = {"callTimeout": 42}
        self._result = result
        self.calls = []

    async def call_tool(self, name, params, timeout=None):
        self.calls.append((name, params, timeout))
        return self._result


class TestDynamicExec:
    def test_ext_tool_via_qualified_name(self, monkeypatch):
        # 公告名 sap-weibo-viewer_hot 反解到 (sap-weibo-viewer, hot)
        _wire(monkeypatch, ext_tools={
            "sap-weibo-viewer": [{"name": "hot"}, {"name": "search"}]})
        import py.tool_hooks as th
        seen = {}

        async def _fake_call(ext_id, tool_name, tool_params):
            seen.update(ext_id=ext_id, tool_name=tool_name, params=tool_params)
            return "weibo-hot-result"

        monkeypatch.setattr(th, "call_node_extension_tool", _fake_call)
        out = asyncio.run(ae._run_approved_hook(
            "sap-weibo-viewer_hot", {"kw": "test"}, {}))
        assert out == {"result": "weibo-hot-result"}
        assert seen == {"ext_id": "sap-weibo-viewer", "tool_name": "hot",
                        "params": {"kw": "test"}}

    def test_ext_tool_bare_name(self, monkeypatch):
        _wire(monkeypatch, ext_tools={"myext": [{"name": "do_x"}]})
        import py.tool_hooks as th

        async def _fake_call(ext_id, tool_name, tool_params):
            return f"{ext_id}:{tool_name}"

        monkeypatch.setattr(th, "call_node_extension_tool", _fake_call)
        out = asyncio.run(ae._run_approved_hook("do_x", {}, {}))
        assert out == {"result": "myext:do_x"}

    def test_mcp_client_path(self, monkeypatch):
        _wire(monkeypatch)
        import py.app_state as _ast
        client = _FakeMcpClient({"some_mcp_tool": {}})
        monkeypatch.setattr(_ast, "mcp_client_list", {"srv1": client})
        out = asyncio.run(ae._run_approved_hook(
            "some_mcp_tool", {"q": 1}, {"mcpCallTimeout": 99}))
        assert out == {"result": "mcp-ok"}
        # 超时三级解析：客户端 _config.callTimeout 优先于全局 mcpCallTimeout
        assert client.calls == [("some_mcp_tool", {"q": 1}, 42)]

    def test_unknown_tool_hint(self, monkeypatch):
        _wire(monkeypatch)
        import py.app_state as _ast
        monkeypatch.setattr(_ast, "mcp_client_list", {})
        out = asyncio.run(ae._run_approved_hook("ghost_tool", {}, {}))
        assert "not found" in out["result"]


class TestLocalHookRegression:
    def test_local_hook_still_executes(self, monkeypatch):
        async def _fake_hook(path):
            return f"read:{path}"

        _wire(monkeypatch, hooks={"read_file_tool_local": _fake_hook})
        out = asyncio.run(ae._run_approved_hook(
            "read_file_tool_local", {"path": "a.txt"}, {}))
        assert out == {"result": "read:a.txt"}

    def test_execute_approved_tool_passes_settings(self, monkeypatch):
        # execute_approved_tool 透传 settings 到 _run_approved_hook
        import py.approval_exec as _ae

        async def _fake_run(tool_name, tool_params, settings=None):
            return {"result": f"{tool_name}:{settings.get('mcpCallTimeout')}"}

        monkeypatch.setattr(_ae, "_run_approved_hook", _fake_run)
        monkeypatch.setattr(_ae, "load_settings",
                            lambda: asyncio.sleep(0, result={
                                "CLISettings": {"cc_path": "C:/ws"},
                                "mcpCallTimeout": 77}))
        class _Srv:
            _active_streams = {}

            @staticmethod
            async def _approval_exec_dedup(*a, **k):
                return None
        monkeypatch.setattr(_ae, "_srv", lambda: _Srv())
        out = asyncio.run(_ae.execute_approved_tool(
            "do_x", {}, "once"))
        assert out == {"result": "do_x:77"}
