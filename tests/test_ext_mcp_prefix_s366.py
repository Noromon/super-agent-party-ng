# -*- coding: utf-8 -*-
"""S366 pins: 扩展 MCP 工具公告名前缀（纯 SAP 侧，扩展零改动）、反解路由、
属主单播、无头注册开关/端点/前端宿主分支、文案三源同步。"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py shim 让位给仓库包

from py.ext_mcp_registry import (call_tool, forget_owner, headless_enabled,  # noqa: E402
                                 note_owner)
from py.ext_tool_naming import announce_name, resolve_qualified  # noqa: E402


class TestNaming:
    def test_announce_prefix(self):
        assert announce_name("myext", "search") == "myext_search"

    def test_self_prefixed_not_doubled(self):
        n = "sap-tieba-viewer_forum_threads"
        assert announce_name("sap-tieba-viewer", n) == n

    def test_empty_passthrough(self):
        assert announce_name("", "x") == "x"
        assert announce_name("e", "") == ""

    def test_resolve_roundtrip(self):
        reg = {"e1": [{"name": "foo"}], "e2": [{"name": "e2_bar"}]}
        assert resolve_qualified(reg, "e1_foo") == ("e1", "foo")
        # 自我前缀扩展：原名即公告名，反解回原名本身
        assert resolve_qualified(reg, "e2_bar") == ("e2", "e2_bar")
        assert resolve_qualified(reg, "nope") is None
        assert resolve_qualified(reg, "") is None
        assert resolve_qualified(None, "x") is None


class TestDispatch:
    @staticmethod
    def _run(tool_name):
        from py.tool_dispatch import dispatch_unknown_tool
        reg = {"e1": [{"name": "foo"}]}
        calls = []

        async def caller(ext_id, name, params):
            calls.append((ext_id, name))
            return "ok"

        async def scenario():
            return await dispatch_unknown_tool(tool_name, {}, set(), reg, caller, {})
        return asyncio.run(scenario()), calls

    def test_prefixed_routes_with_raw_name(self):
        res, calls = self._run("e1_foo")
        assert res == "ok" and calls == [("e1", "foo")]

    def test_raw_name_fallback(self):
        res, calls = self._run("foo")
        assert res == "ok" and calls == [("e1", "foo")]

    def test_unknown_tool_hint(self):
        res, calls = self._run("zzz_nonexistent")
        assert calls == [] and "Unknown Tool" in res


class TestRegistryUnicast:
    class FakeWS:
        def __init__(self):
            self.sent = []
            self.broadcasted = []

        async def send_json(self, msg, ws):
            self.sent.append((msg, ws))

        async def broadcast(self, msg, **kw):
            self.broadcasted.append(msg)

    def test_unicast_to_owner(self):
        ws = self.FakeWS()
        owner = object()
        note_owner("e1", owner)
        results = {}

        async def scenario():
            task = asyncio.ensure_future(call_tool("e1", "foo", {}, ws, results, timeout=2))
            await asyncio.sleep(0.05)
            call_id = ws.sent[0][0]["data"]["call_id"]
            results[call_id].set_result("done")
            return await task
        try:
            assert asyncio.run(scenario()) == "done"
            assert ws.broadcasted == []
            assert ws.sent[0][1] is owner
        finally:
            forget_owner("e1")

    def test_broadcast_fallback_without_owner(self):
        ws = self.FakeWS()
        results = {}

        async def scenario():
            task = asyncio.ensure_future(call_tool("e9", "foo", {}, ws, results, timeout=2))
            await asyncio.sleep(0.05)
            call_id = ws.broadcasted[0]["data"]["call_id"]
            results[call_id].set_result("b")
            return await task
        assert asyncio.run(scenario()) == "b"
        assert ws.sent == []

    def test_timeout_and_cleanup(self):
        ws = self.FakeWS()
        results = {}
        out = asyncio.run(call_tool("e9", "foo", {}, ws, results, timeout=0.05))
        assert "超时" in out
        assert results == {}  # finally 清理 call_id


class TestHeadlessGate:
    def test_global_on_overrides(self):
        s = {"extMcpAutoRegister": True, "extensionMcpHeadless": {}}
        assert headless_enabled(s, "x") is True

    def test_global_off_per_ext(self):
        s = {"extensionMcpHeadless": {"x": True}}
        assert headless_enabled(s, "x") is True
        assert headless_enabled(s, "y") is False

    def test_both_off_zero_change(self):
        assert headless_enabled({}, "x") is False
        assert headless_enabled({"extensionMcpHeadless": {}}, "x") is False


class TestBackendWiring:
    def test_server_owner_hooks(self):
        s = open("server.py", encoding="utf-8").read()
        assert "ext_mcp_registry.note_owner(ext_id, websocket)" in s
        assert s.count("ext_mcp_registry.forget_owner(ext_id)") >= 2  # 主动注销+断连清理

    def test_tool_hooks_delegates(self):
        s = open("py/tool_hooks.py", encoding="utf-8").read()
        assert "ext_mcp_registry.call_tool" in s
        assert "uuid.uuid4" not in s.split("call_node_extension_tool")[1].split("def ")[0]

    def test_assembly_uses_announce_name(self):
        s = open("py/tool_assembly.py", encoding="utf-8").read()
        assert "announce_name(ext_id, tool_name)" in s

    def test_agent_tools_broadcast_and_display(self):
        s = open("py/agent_ext_tools.py", encoding="utf-8").read()
        assert '"ext_host_load"' in s
        assert "headless_enabled" in s
        assert "announce_name(e['id'], t)" in s

    def test_extensions_endpoints(self):
        s = open("py/extensions.py", encoding="utf-8").read()
        for frag in ('"/mcp-headless/all"', '"/mcp-headless/global"',
                     '{ext_id}/mcp-headless', '{ext_id}/ensure-headless'):
            assert frag in s, frag


class TestFrontendWiring:
    def test_ws_branches(self):
        s = open("static/js/methods/14_ws_client.js", encoding="utf-8").read()
        assert "ext_host_load" in s and "ext_host_unload" in s
        assert "hostExtensionHeadless" in s

    def test_host_methods(self):
        s = open("static/js/methods/88_extensions.js", encoding="utf-8").read()
        for m in ("hostExtensionHeadless", "unhostExtensionHeadless", "ensureExtensionHeadless",
                  "ensureAllHeadless", "toggleExtHeadless", "toggleExtMcpGlobal", "loadExtHeadless"):
            assert m in s, m

    def test_dedup_guards(self):
        s = open("static/js/methods/88_extensions.js", encoding="utf-8").read()
        assert "frames[extId]" in s          # 已宿主去重
        assert "openedExtensions" in s       # 可见标签页去重

    def test_template_switches(self):
        s = open("static/templates/page_api-group.html", encoding="utf-8").read()
        assert "toggleExtMcpGlobal" in s and "toggleExtHeadless" in s
        assert "extHeadless[extension.id]" in s

    def test_init_hook(self):
        s = open("static/js/vue_methods.js", encoding="utf-8").read()
        assert "loadExtHeadless" in s and "ensureAllHeadless" in s

    def test_settings_template(self):
        s = open("config/settings_template.json", encoding="utf-8").read()
        assert '"extMcpAutoRegister": false' in s
        assert '"extensionMcpHeadless": {}' in s

    def test_i18n_top_level_and_fallback(self):
        for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
            s = open(loc, encoding="utf-8").read()
            for k in ("extHeadlessMcp", "extHeadlessMcpTip",
                      "extHeadlessMcpGlobal", "extHeadlessMcpGlobalTip"):
                assert "'%s'" % k in s, (loc, k)
        vm = open("static/js/vue_methods.js", encoding="utf-8").read()
        for k in ("extHeadlessMcp", "extHeadlessMcpGlobal"):
            assert vm.count("'%s'" % k) >= 2  # zh+en 兜底包同步
