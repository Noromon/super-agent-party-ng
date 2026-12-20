# S394b 治理闸扩展钉：SENSITIVE 扩容 / engine-cli_enabled 一律送审 / 动态工具
# 继承审批 / .party 写侧强制送审 / 子代理 auto-deny / 私网浏览器全族 / SSRF。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s394b"))

from py import gov_gates  # noqa: E402
from py.tool_registry import (COMPUTER_USE_EXEC_TOOLS, PLAN_BLOCKED_TOOLS,  # noqa: E402
                              SENSITIVE_TOOLS)


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


def _settings(web_search=None):
    s = {"CLISettings": {"engine": "local", "cc_path": "C:/ws", "enabled": True},
         "localEnvSettings": {"permissionMode": "default"}}
    if web_search is not None:
        s["webSearch"] = web_search
    return s


class TestSensitiveExpansion:
    NEW = ["shell_tool_wsl", "local_run_code", "e2b_code", "acpx_agent",
           "auto_behavior", "create_subtask", "agent_tool_call", "see_desktop"]

    def test_new_members_present(self):
        for t in self.NEW:
            assert t in SENSITIVE_TOOLS, t
            assert t in PLAN_BLOCKED_TOOLS, t

    def test_computer_exec_family_default_gated(self):
        # V3：键鼠族进 SENSITIVE=default 亦审批（S221 的 plan 拦截语义不变）
        for t in COMPUTER_USE_EXEC_TOOLS:
            assert t in SENSITIVE_TOOLS, t
        assert len(COMPUTER_USE_EXEC_TOOLS) == 11  # S221 钉不动

    def test_observe_family_stays_open(self):
        # S221 权衡保留：screenshot/wait 观测族不进名单（审计 V16 权衡条）
        assert "screenshot" not in SENSITIVE_TOOLS
        assert "wait" not in SENSITIVE_TOOLS

    def test_locale_desc_covers_all(self):
        import re
        zh = _read("static", "js", "locales", "zh-CN.js")
        en = _read("static", "js", "locales", "en-US.js")
        for text in (zh, en):
            m = re.search(r"'permToolDesc'\s*:\s*\{(.*?)\n\s*\},", text, re.S)
            pairs = dict(re.findall(r"'([A-Za-z0-9_]+)'\s*:\s*'([^']+)'", m.group(1)))
            missing = sorted(t for t in SENSITIVE_TOOLS if t not in pairs)
            assert not missing, missing


class TestEnginePivotGate:
    def test_engine_switch_hit(self):
        d = gov_gates.pivot_changes({"engine": "wsl"}, _settings())
        assert d and "wsl" in d[0]

    def test_engine_same_value_no_hit(self):
        assert gov_gates.pivot_changes({"engine": "local"}, _settings()) == []

    def test_cli_enabled_change_hit(self):
        assert gov_gates.pivot_changes({"cli_enabled": False}, _settings())
        assert gov_gates.pivot_changes({"cli_enabled": True}, _settings()) == []

    def test_s393_gate_covers_pivot(self):
        r = gov_gates.s393_gate("update_workspace_settings", {"engine": "ds"}, _settings())
        assert r and "治理面" in r


class TestIslandTasksGated:
    def test_task_write_delete_members(self):
        for t in ("island_task_create", "island_task_complete", "island_task_delete"):
            assert gov_gates.island_ask(t)
            assert gov_gates.island_ask("dynamic_island_" + t)

    def test_readonly_stays_exempt(self):
        assert not gov_gates.island_ask("island_task_list")
        assert not gov_gates.island_ask("island_get_time")


class _FakeConn:
    def __init__(self, tools):
        self.tools = tools


class _FakeClient:
    def __init__(self, tools):
        self._conn = _FakeConn(tools)


class TestDynOrigin:
    def test_ext_bare_and_announced(self):
        ext = {"myext": [{"name": "do_x"}]}
        assert gov_gates.dyn_origin("do_x", ext, {}) == "ext:myext"
        assert gov_gates.dyn_origin("myext_do_x", ext, {}) == "ext:myext"

    def test_island_exempt_from_dyn_gate(self):
        ext = {"dynamic_island": [{"name": "island_get_time"}]}
        assert gov_gates.dyn_origin("island_get_time", ext, {}) == ""

    def test_mcp_client_hit(self):
        clients = {"srv1": _FakeClient({"tool_a": {}})}
        assert gov_gates.dyn_origin("tool_a", {}, clients) == "mcp:srv1"
        assert gov_gates.dyn_origin("shell_tool_local", {}, clients) == ""

    def test_hook_wired_both_paths(self):
        src = _read("py", "tool_hooks.py")
        assert src.count("_s394_approval(tool_name, tool_params, settings)") >= 2

    def test_no_import_server_shadow(self):
        # S300 实锤雷：`import server` 在 python server.py(__main__) 宿主下二次
        # 执行模块体+制造 sys.modules['server'] 影子实例（settings=None），
        # srv() 随后全部拿错实例。hook 域必须走 srv_ref。
        src = _read("py", "tool_hooks.py")
        code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
        assert "import server" not in code


class TestPartyConfigGate:
    def test_relative_and_absolute_hit(self):
        s = _settings()
        assert gov_gates.party_config_target("edit_file_tool_local",
                                             {"path": ".party/config.json"}, s)
        assert gov_gates.party_config_target("edit_file_patch_tool_local",
                                             {"path": "C:/ws/.party/config.json"}, s)
        assert gov_gates.party_config_target("delete_file_tool_local",
                                             {"path": ".party/./config.json"}, s)

    def test_other_targets_miss(self):
        s = _settings()
        assert gov_gates.party_config_target("edit_file_tool_local",
                                             {"path": "src/main.py"}, s) == ""
        assert gov_gates.party_config_target("edit_file_tool_local",
                                             {"path": ".party/other.json"}, s) == ""
        assert gov_gates.party_config_target("read_file_tool_local",
                                             {"path": ".party/config.json"}, s) == ""

    def test_always_downgraded(self):
        assert gov_gates.always_downgrade("edit_file_tool_local",
                                          {"path": ".party/config.json"}, _settings())

    def test_gate_returns_sentinel(self):
        from py import tool_hooks
        ap = tool_hooks._s394_approval("edit_file_tool_local",
                                       {"path": ".party/config.json"}, _settings())
        assert ap is not None
        assert "party" in ap or "审批" in ap


class TestSubAgentAutoDeny:
    def test_payload_denied_in_sub_agent_ctx(self):
        from py import tool_hooks
        from py.tool_dispatch import _approval_payload
        tok = tool_hooks.SUB_AGENT_CTX.set(True)
        try:
            import json
            p = json.loads(_approval_payload("shell_tool_wsl", {}, "default", "C:/ws",
                                             reason="测试"))
            assert p["type"] == "approval_denied_sub_agent"
            assert p["auto_denied"] is True
            assert "主代理" in p["reason"]
        finally:
            tool_hooks.SUB_AGENT_CTX.reset(tok)

    def test_payload_pending_outside_ctx(self):
        from py.tool_dispatch import _approval_payload
        import json
        p = json.loads(_approval_payload("shell_tool_local", {}, "default", "C:/ws"))
        assert p["type"] == "approval_required"
        assert not p.get("auto_denied")

    def test_entry_sets_ctx(self):
        src = _read("server.py")
        assert "_SCTX.set(bool(getattr(request, \"is_sub_agent\", False)))" in src
        assert "_SCTX.reset(_sctx_tok)" in src


class TestBrowserPrivateGate:
    def test_url_param_tools(self):
        assert gov_gates.browser_gate("navigate_page", {"url": "http://192.168.1.10/admin"}, "")
        assert gov_gates.browser_gate("new_page", {"url": "10.0.0.5:8080/x"}, "")  # 裸 host
        assert not gov_gates.browser_gate("navigate_page", {"url": "https://example.com"}, "")

    def test_tracked_tools(self):
        assert gov_gates.browser_gate("fill_form", {}, "http://192.168.0.9/form")
        assert gov_gates.browser_gate("take_snapshot", {}, "http://127.0.0.1:8188/queue")
        assert gov_gates.browser_gate("network_watch", {}, "http://10.1.2.3/api")
        assert gov_gates.browser_gate("click", {}, "http://localhost:3000/admin")
        assert not gov_gates.browser_gate("fill_form", {}, "https://example.com/f")

    def test_webview_cookie(self):
        assert gov_gates.browser_gate("webview_cookie", {"url": "http://192.168.5.5"}, "")
        assert gov_gates.browser_gate("webview_cookie", {"action": "get"}, "http://192.168.5.5")
        assert not gov_gates.browser_gate("webview_cookie", {"url": "https://ok.com"}, "")

    def test_s393_gate_integration(self):
        # S401：开关关时落回 host 粒度——无授权仍送审
        r = gov_gates.s393_gate("navigate_page", {"url": "http://192.168.1.1"},
                                _settings(web_search={"alwaysAllowWebTools": False}))
        assert r and "私网" in r
        r2 = gov_gates.s393_gate("fill_form", [{"x": 1}], _settings(
            web_search={"alwaysAllowWebTools": False}),
            page_url="http://192.168.1.1")
        assert r2 and "私网" in r2

    def test_select_page_tracks_url(self):
        # tab_id 路径：复用 resolve 查询顺带更新跟踪（漏网方向修复）；
        # pageIdx 路径保持 S247 零额外查询钉。
        import asyncio
        import json
        import py.cdp_tool as cdp
        pages = json.dumps([{"index": 0, "id": 7, "url": "http://127.0.0.1:8188"},
                            {"index": 1, "id": 8, "url": "https://pub.example"}])

        async def fake(method, args, **kw):
            return pages if method == "getPagesInfo" else "ok"
        orig = cdp.call_vue_method
        cdp.call_vue_method = fake
        try:
            tok = cdp._S393_PAGE_URL["url"]
            try:
                asyncio.run(cdp.select_page(tab_id=8))
                assert cdp.s393_last_page_url() == "https://pub.example"
                asyncio.run(cdp.select_page(tab_id=7))
                assert cdp.s393_last_page_url() == "http://127.0.0.1:8188"
            finally:
                cdp._S393_PAGE_URL["url"] = tok
        finally:
            cdp.call_vue_method = orig


class TestSsrfNails:
    def test_a2a_url_pinned_to_config(self):
        import asyncio
        import py.srv_ref as srv_ref
        import py.a2a_tool as a2a

        class _F:
            settings = {"a2aServers": {"http://cfg/agent": {"enabled": True}}}

        real = srv_ref.srv
        srv_ref.srv = lambda: _F()
        try:
            out = asyncio.run(a2a.a2a_tool_call("http://169.254.169.254/latest", "hi"))
            assert "拒绝" in out
        finally:
            srv_ref.srv = real

    def test_comfyui_image_input_guard(self):
        src = _read("py", "comfyui_tool.py")
        assert "url_public_ok(image_url)" in src
        assert "image_input 拒绝" in src

    def test_note_owner_takeover_warning(self):
        src = _read("py", "ext_mcp_registry.py")
        assert "属主被重新登记" in src
