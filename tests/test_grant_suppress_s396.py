# S396：grant 感知治理闸——web_render host 授权（批过 host 免审、换 host
# 仍送审）+ MCP 动态工具工具名级 grant + default_gate 接 grant_suppresses。
import asyncio
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s396"))

import pytest  # noqa: E402

from py import gov_gates  # noqa: E402
from py import tool_hooks as th  # noqa: E402


def _settings(mode="default", cc_path=None, web_search=None):
    cli = {"engine": "local", "cc_path": cc_path or "C:/ws", "enabled": True}
    s = {"CLISettings": cli, "localEnvSettings": {"permissionMode": mode}}
    if web_search is not None:
        s["webSearch"] = web_search
    return s


def _sent(s):
    return isinstance(s, str) and s.startswith('{"__sap_approval_v1__":1,')


@pytest.fixture(autouse=True)
def _clear_host_grants():
    gov_gates._HOST_GRANTS.clear()
    yield
    gov_gates._HOST_GRANTS.clear()


# ---------- host 授权登记/查询 ----------

class TestHostGrant:
    def test_record_and_active(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        assert gov_gates.host_grant_active("web_render", "127.0.0.1:7860")
        assert gov_gates.host_grant_active("web_render", " 127.0.0.1:7860 ")

    def test_different_host_not_active(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        assert not gov_gates.host_grant_active("web_render", "127.0.0.1:7861")
        assert not gov_gates.host_grant_active("web_render", "192.168.1.1:7860")
        assert not gov_gates.host_grant_active("new_page", "127.0.0.1:7860")

    def test_empty_host_never_active(self):
        gov_gates.record_host_grant("web_render", "")
        assert not gov_gates.host_grant_active("web_render", "")
        assert not gov_gates.host_grant_active("web_render", None)

    def test_browser_target_host_extraction(self):
        assert gov_gates.browser_target_host(
            "web_render", {"original_url": "http://127.0.0.1:7860/x"}) == "127.0.0.1:7860"
        assert gov_gates.browser_target_host(
            "new_page", {"url": "example.com/path"}) == "example.com"
        assert gov_gates.browser_target_host(
            "fill_form", {}, "https://192.168.1.5:8443/form") == "192.168.1.5:8443"
        assert gov_gates.browser_target_host(
            "webview_cookie", {}, "http://10.0.0.2/") == "10.0.0.2"
        assert gov_gates.browser_target_host("web_render", {}) == ""


# ---------- s393_gate host 免审 ----------

class TestBrowserHostGrant:
    def test_private_host_no_grant_asks(self):
        # S401：开关关时落回 host 粒度——无授权仍送审
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://127.0.0.1:7860/x"},
                                _settings(web_search={"alwaysAllowWebTools": False}))
        assert r and "私网" in r

    def test_private_host_granted_passes(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        assert gov_gates.s393_gate(
            "web_render", {"original_url": "http://127.0.0.1:7860/other"},
            _settings()) is None

    def test_other_private_host_still_asks(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        # S401：开关关时落回 host 粒度——换 host 仍送审
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://192.168.1.1:8080/admin"},
                                _settings(web_search={"alwaysAllowWebTools": False}))
        assert r and "私网" in r

    def test_tracked_family_host_grant(self):
        gov_gates.record_host_grant("fill_form", "127.0.0.1:7860")
        assert gov_gates.s393_gate("fill_form", {}, _settings(
            web_search={"alwaysAllowWebTools": False}),
            page_url="http://127.0.0.1:7860/form") is None
        r = gov_gates.s393_gate("fill_form", {}, _settings(
            web_search={"alwaysAllowWebTools": False}),
            page_url="http://10.0.0.9/form")
        assert r and "私网" in r

    def test_public_url_unaffected(self):
        assert gov_gates.s393_gate(
            "web_render", {"original_url": "https://example.com/page"},
            _settings()) is None


# ---------- grant_suppresses 统一判定 ----------

class TestGrantSuppresses:
    def test_grant_active_hit(self, monkeypatch):
        monkeypatch.setattr("py.approval_store.grant_active", lambda *a, **k: True)
        assert gov_gates.grant_suppresses("do_x", {}, _settings())

    def test_cap_grant_hit(self, monkeypatch):
        monkeypatch.setattr("py.cap_grants.call_cap_active", lambda *a, **k: True)
        assert gov_gates.grant_suppresses("do_x", {}, _settings())

    def test_allowed_tools_hit(self, tmp_path):
        (tmp_path / ".party").mkdir()
        (tmp_path / ".party" / "config.json").write_text(
            json.dumps({"allowed_tools": ["do_x"]}), encoding="utf-8")
        assert gov_gates.grant_suppresses("do_x", {}, _settings(cc_path=str(tmp_path)))

    def test_no_grant_false(self):
        assert not gov_gates.grant_suppresses("do_x", {}, _settings())

    def test_default_gate_grant_aware(self, monkeypatch):
        monkeypatch.setattr("py.approval_store.grant_active", lambda *a, **k: True)
        assert gov_gates.default_gate("brand_new_tool", {"brand_new_tool"},
                                      {}, _settings()) is None

    def test_default_gate_ungranted_still_asks(self):
        r = gov_gates.default_gate("brand_new_tool", {"brand_new_tool"}, {}, _settings())
        assert r and "S395" in r


# ---------- _dyn_tool_approval grant 感知 ----------

class _FakeSrv:
    node_ext_mcp_tools = {"myext": [{"name": "do_x"}]}


class TestDynGrantAware:
    def _wire(self, monkeypatch, ext_tools=None):
        fake = _FakeSrv()
        fake.node_ext_mcp_tools = ext_tools if ext_tools is not None else \
            {"myext": [{"name": "do_x"}]}
        monkeypatch.setattr(th, "_srv", lambda: fake)
        import py.app_state as _ast
        monkeypatch.setattr(_ast, "mcp_client_list", {})

    def test_grant_active_suppresses(self, monkeypatch):
        self._wire(monkeypatch)
        monkeypatch.setattr("py.approval_store.grant_active", lambda *a, **k: True)
        assert th._dyn_tool_approval("do_x", {}, _settings()) is None

    def test_allowed_tools_suppresses(self, monkeypatch, tmp_path):
        self._wire(monkeypatch)
        (tmp_path / ".party").mkdir()
        (tmp_path / ".party" / "config.json").write_text(
            json.dumps({"allowed_tools": ["do_x"]}), encoding="utf-8")
        assert th._dyn_tool_approval("do_x", {}, _settings(cc_path=str(tmp_path))) is None

    def test_ungranted_still_asks(self, monkeypatch):
        self._wire(monkeypatch)
        assert _sent(th._dyn_tool_approval("do_x", {}, _settings()))

    def test_static_tool_unaffected(self, monkeypatch):
        self._wire(monkeypatch)
        assert th._dyn_tool_approval("read_file_tool_local", {}, _settings()) is None


# ---------- approval_exec 批复即登记 host 授权 ----------

class TestApprovalExecHostGrant:
    def _run(self, monkeypatch, hook_result="ok"):
        import py.approval_exec as _ae
        class _Srv:
            _active_streams = {}

            @staticmethod
            async def _approval_exec_dedup(*a, **k):
                return None
        monkeypatch.setattr(_ae, "_srv", lambda: _Srv())

        async def _fake_hook(tool_name, tool_params, settings=None):
            return {"result": hook_result}
        monkeypatch.setattr(_ae, "_run_approved_hook", _fake_hook)
        monkeypatch.setattr(_ae, "load_settings",
                            lambda: asyncio.sleep(0, result=_settings()))

        # S408：always 测试隔离落盘副作用——只钉 host grant 语义，不真写 allowed_tools
        async def _noop_always(*a, **k):
            return True, None
        monkeypatch.setattr(_ae, "record_always_allow", _noop_always)
        return _ae

    def test_once_does_not_grant_host(self, monkeypatch):
        # S408：once=真仅一次，不登记会话级 host grant（下次同 host 再送审）
        ae = self._run(monkeypatch)
        out = asyncio.run(ae.execute_approved_tool(
            "web_render", {"original_url": "http://127.0.0.1:7860/x"}, "once"))
        assert out == {"result": "ok"}
        assert not gov_gates.host_grant_active("web_render", "127.0.0.1:7860")

    def test_always_grants_host(self, monkeypatch):
        # S408：仅 always 登记会话级 host grant
        ae = self._run(monkeypatch)
        out = asyncio.run(ae.execute_approved_tool(
            "web_render", {"original_url": "http://127.0.0.1:7860/x"}, "always"))
        assert out == {"result": "ok"}
        assert gov_gates.host_grant_active("web_render", "127.0.0.1:7860")

    def test_records_even_when_hook_fails(self, monkeypatch):
        # always 登记在执行之前（执行失败也不回滚：批复本身=用户对该 host 的授权）
        ae = self._run(monkeypatch, hook_result="boom")
        asyncio.run(ae.execute_approved_tool(
            "web_render", {"original_url": "http://127.0.0.1:7860/x"}, "always"))
        assert gov_gates.host_grant_active("web_render", "127.0.0.1:7860")
