# S404：可见性=可达性统一——以 agent 本轮之可见（绑定声明集）为调用
# 操作唯一可达之判定：可达者必在工具列表中可见，可见者必由可达性筛出。
# 未绑定（None）也拒绝——等效"根本没有这个工具"，即使模型虚空捏造
# 碰撞攻击给它碰上了也直接以非法工具调用拒绝。扩展工具（ext/MCP）
# 用告知信息拒绝（S376 扩展指路 + MCP 客户端已注册提示）。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s404"))

import pytest  # noqa: E402

from py import tool_allowlist, tool_hooks as th  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_allowlist():
    tool_allowlist._var.set(None)
    yield
    tool_allowlist._var.set(None)


def _bind(*names):
    tool_allowlist.bind_from_tools(
        [{"function": {"name": n}} for n in names])


def _settings():
    return {"custom_http": {}, "HASettings": {"enabled": False},
            "chromeMCPSettings": {"enabled": False, "type": ""},
            "sqlSettings": {"enabled": False},
            "CLISettings": {"engine": "local", "cc_path": "C:/ws", "enabled": True},
            "localEnvSettings": {"permissionMode": "default"}}


def _run(tool_name, params=None, settings=None):
    return asyncio.run(th._dispatch_tool_impl(tool_name, params or {},
                                              settings if settings is not None else _settings()))


class TestDeclarationGate:
    def test_unbound_rejects_illegal(self):
        # 未绑定（None）也拒绝——等效"根本没有这个工具"
        out = _run("edit_file_tool_local", {"path": "x.py"})
        assert "非法工具调用" in str(out)
        assert "不在本次对话的工具声明中" in str(out)

    def test_out_of_set_rejects(self):
        _bind("read_file_tool_local")
        out = _run("edit_file_tool_local", {"path": "x.py"})
        assert "非法工具调用" in str(out)

    def test_normalized_alias_in_set_passes_gate(self, monkeypatch):
        # multi_tool_use. 前缀归一化后在声明集内 → 不拒绝（走既有闸门）
        _bind("read_file_tool_local")
        monkeypatch.setattr(th, "_srv", lambda: type("S", (), {
            "_TOOL_HOOKS": {"read_file_tool_local": _fake_hook}})())
        out = _run("multi_tool_use.read_file_tool_local", {"path": "x.py"})
        assert "非法工具调用" not in str(out)


async def _fake_hook(**kw):
    return "hook-ok"


class TestExtensionHint:
    def test_ext_tool_informative_hint(self, monkeypatch):
        _bind("read_file_tool_local")
        monkeypatch.setattr("py.agent_ext_tools.scan_extensions",
                            lambda: [{"id": "sap-weibo-viewer"}])
        out = _run("sap-weibo-viewer_hot", {"kw": "test"})
        assert "非法工具调用" in str(out)
        assert "扩展工具未注册" in str(out)  # S376 指路：页面没开/force=true
        assert "start_extension_node_tool_local" in str(out)

    def test_ext_tool_no_hint_when_not_extension(self, monkeypatch):
        _bind("read_file_tool_local")
        monkeypatch.setattr("py.agent_ext_tools.scan_extensions", lambda: [])
        out = _run("sap-weibo-viewer_hot", {"kw": "test"})
        assert "非法工具调用" in str(out)
        assert "扩展工具未注册" not in str(out)


class TestMcpHint:
    def test_mcp_client_registered_hint(self, monkeypatch):
        _bind("read_file_tool_local")
        import py.app_state as _ast
        class _Conn:
            tools = {"some_mcp_tool"}
        monkeypatch.setattr(_ast, "mcp_client_list",
                            {"srv1": type("C", (), {"_conn": _Conn()})()})
        out = _run("some_mcp_tool", {"q": 1})
        assert "非法工具调用" in str(out)
        assert "MCP 客户端已注册" in str(out)

    def test_no_hint_when_mcp_unregistered(self, monkeypatch):
        _bind("read_file_tool_local")
        import py.app_state as _ast
        monkeypatch.setattr(_ast, "mcp_client_list", {})
        out = _run("some_mcp_tool", {"q": 1})
        assert "非法工具调用" in str(out)
        assert "MCP 客户端已注册" not in str(out)


def test_datetime_fix_source_pin():
    src = open(os.path.join(_ROOT, "py", "complete_engine.py"),
               encoding="utf-8").read()
    # S404：datetime 是模块导入（line 16），datetime.now() 必抛
    # AttributeError——_mem_job 每次静默失败实证。改 datetime.datetime.now()，
    # 键名 timetamp 不动（memory_store 注明历史拼写前端契约）。
    assert '"timetamp": datetime.datetime.now()' in src
    assert '"timetamp": datetime.now()' not in src
