# S412 Phase1：外部通道族（custom_http/comfyui/HA/ChromeMCP/SQL）统一送审治理。
# 此前这些族在 default 模式经 dispatch_external_tool 在全部审批闸之后直通执行=零审批。
# 现 _external_channel_approval 经 tool_catalog 单一 resolver 命中 EXTERNAL_SOURCES 即送审；
# yolo 豁免、已批过经 grant_suppresses 免审、builtin/mcp/ext 不在此双拦；批复后经
# _run_approved_hook 外部分支执行；未知名仍 "not found"。
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s412"))

import pytest  # noqa: E402

import py.tool_hooks as th  # noqa: E402
import py.approval_exec as ae  # noqa: E402
import py.app_state as _ast  # noqa: E402
import py.tool_allowlist as ta  # noqa: E402

AP = '{"__sap_approval_v1__":1,'


def _settings(mode="default", cc="C:/ws"):
    return {
        "CLISettings": {"engine": "local", "cc_path": cc, "enabled": True},
        "localEnvSettings": {"permissionMode": mode},
        "HASettings": {"enabled": False},
        "chromeMCPSettings": {"enabled": False, "type": "external"},
        "sqlSettings": {"enabled": False},
    }


class TestExternalChannelGate:
    def test_custom_http_sends_approval(self, tmp_path):
        out = th._external_channel_approval("custom_http_foo", {}, _settings(cc=str(tmp_path)))
        assert isinstance(out, str) and out.startswith(AP)
        assert "外部通道" in out and "custom_http" in out

    def test_comfyui_sends_approval(self, tmp_path):
        out = th._external_channel_approval("comfyui_wf", {}, _settings(cc=str(tmp_path)))
        assert out and out.startswith(AP) and "comfyui" in out

    def test_yolo_bypasses(self, tmp_path):
        assert th._external_channel_approval(
            "custom_http_foo", {}, _settings("yolo", str(tmp_path))) is None

    def test_builtin_not_double_gated(self, tmp_path):
        # builtin 由 default_gate/SENSITIVE 管辖，外部族闸不碰
        assert th._external_channel_approval(
            "read_file_tool_local", {}, _settings(cc=str(tmp_path))) is None

    def test_mcp_not_handled_here(self, tmp_path):
        # MCP 由 dyn_origin/_dyn_tool_approval 管辖，外部族闸不碰（不双弹）
        assert th._external_channel_approval(
            "some_mcp_tool", {}, _settings(cc=str(tmp_path))) is None

    def test_grant_suppresses(self, tmp_path, monkeypatch):
        monkeypatch.setattr("py.gov_gates.grant_suppresses", lambda *a, **k: True)
        assert th._external_channel_approval(
            "custom_http_foo", {}, _settings(cc=str(tmp_path))) is None

    def test_home_assistant_sends_approval(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_ast, "HA_client", SimpleNamespace(_tools={"HassTurnOn": {}}))
        st = _settings(cc=str(tmp_path))
        st["HASettings"]["enabled"] = True
        out = th._external_channel_approval("HassTurnOn", {}, st)
        assert out and out.startswith(AP) and "home_assistant" in out

    def test_sql_sends_approval(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_ast, "sql_client", SimpleNamespace(_tools={"sql_query": {}}))
        st = _settings(cc=str(tmp_path))
        st["sqlSettings"]["enabled"] = True
        out = th._external_channel_approval("sql_query", {}, st)
        assert out and out.startswith(AP) and "sql" in out

    def test_disabled_ha_not_resolved(self, tmp_path, monkeypatch):
        monkeypatch.setattr(_ast, "HA_client", SimpleNamespace(_tools={"HassTurnOn": {}}))
        st = _settings(cc=str(tmp_path))  # HASettings disabled
        assert th._external_channel_approval("HassTurnOn", {}, st) is None


class TestDispatchAndPrecheckWiring:
    def test_dispatch_impl_gates_external(self, monkeypatch, tmp_path):
        fake = SimpleNamespace(_TOOL_HOOKS={"_x": object()}, node_ext_mcp_tools={})
        monkeypatch.setattr(th, "_srv", lambda: fake)
        ta.bind_from_tools([{"function": {"name": "custom_http_foo"}}])
        try:
            out = asyncio.run(th._dispatch_tool_impl("custom_http_foo", {}, _settings(cc=str(tmp_path))))
        finally:
            ta.bind_from_tools(None)
        assert isinstance(out, str) and out.startswith(AP)

    def test_precheck_gates_external(self, monkeypatch, tmp_path):
        fake = SimpleNamespace(_TOOL_HOOKS={"_x": object()}, node_ext_mcp_tools={})
        monkeypatch.setattr(th, "_srv", lambda: fake)
        out = th._approval_precheck("custom_http_foo", {}, _settings(cc=str(tmp_path)))
        assert out and out.startswith(AP)

    def test_precheck_builtin_not_blocked(self, monkeypatch, tmp_path):
        fake = SimpleNamespace(_TOOL_HOOKS={"read_file_tool_local": object()}, node_ext_mcp_tools={})
        monkeypatch.setattr(th, "_srv", lambda: fake)
        # read 族在 default 模式无路径门外路径 → precheck 应放行（None）
        assert th._approval_precheck("read_file_tool_local", {"path": "a.txt"},
                                     _settings(cc=str(tmp_path))) is None


class TestApprovedExecExternal:
    def test_run_approved_hook_executes_external(self, monkeypatch):
        fake = SimpleNamespace(_TOOL_HOOKS={}, node_ext_mcp_tools={})
        monkeypatch.setattr(ae, "_srv", lambda: fake)
        monkeypatch.setattr(_ast, "mcp_client_list", {}, raising=False)

        async def _fake_ext(name, params, settings):
            return ("foo", "EXT-RESULT")
        monkeypatch.setattr("py.tool_dispatch.dispatch_external_tool", _fake_ext)
        out = asyncio.run(ae._run_approved_hook("custom_http_foo", {}, {}))
        assert out == {"result": "EXT-RESULT"}

    def test_run_approved_hook_unknown_still_not_found(self, monkeypatch):
        fake = SimpleNamespace(_TOOL_HOOKS={}, node_ext_mcp_tools={})
        monkeypatch.setattr(ae, "_srv", lambda: fake)
        monkeypatch.setattr(_ast, "mcp_client_list", {}, raising=False)
        out = asyncio.run(ae._run_approved_hook("ghost_zzz_s412", {}, {}))
        assert "not found" in out["result"]


class TestAuthorizeSingleEntry:
    # S414：五闸折叠进单一 authorize()，行为=原内联序列；dispatch 与 precheck 共用。
    def test_authorize_sends_external(self, tmp_path):
        out = th.authorize("custom_http_foo", {}, _settings(cc=str(tmp_path)))
        assert out and out.startswith(AP) and "外部通道" in out

    def test_authorize_yolo_none(self, tmp_path):
        assert th.authorize("custom_http_foo", {}, _settings("yolo", str(tmp_path))) is None

    def test_authorize_benign_read_none(self, monkeypatch, tmp_path):
        fake = SimpleNamespace(_TOOL_HOOKS={"read_file_tool_local": object()}, node_ext_mcp_tools={})
        monkeypatch.setattr(th, "_srv", lambda: fake)
        assert th.authorize("read_file_tool_local", {"path": "a.txt"}, _settings(cc=str(tmp_path))) is None

    def test_precheck_and_authorize_agree_external(self, monkeypatch, tmp_path):
        fake = SimpleNamespace(_TOOL_HOOKS={"_x": object()}, node_ext_mcp_tools={})
        monkeypatch.setattr(th, "_srv", lambda: fake)
        st = _settings(cc=str(tmp_path))
        assert bool(th._approval_precheck("custom_http_foo", {}, st)) == bool(th.authorize("custom_http_foo", {}, st))


@pytest.fixture(autouse=True)
def _clean_allowlist():
    yield
    ta.bind_from_tools(None)
