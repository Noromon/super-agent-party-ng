# -*- coding: utf-8 -*-
"""S375 pins：扩展卡片 关闭/重启 按钮 + restart_extension_local agent 工具 +
ext_restart 广播刷表面 + Electron 窗复用/reload/close IPC + preload 透出。"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]


def _read(*p):
    return (_ROOT.joinpath(*p)).read_text(encoding="utf-8")


EXT_JS = _read("static", "js", "methods", "88_extensions.js")
WS_JS = _read("static", "js", "methods", "14_ws_client.js")
MAIN = _read("main.js")
PRELOAD = _read("static", "js", "preload.js")
TPL = _read("static", "templates", "page_api-group.html")
AET = _read("py", "agent_ext_tools.py")
SRV = _read("server.py")
TA = _read("py", "tool_assembly.py")
TR = _read("py", "tool_registry.py")
TH = _read("py", "tool_hooks.py")


class TestCardButtons:
    def test_two_new_buttons(self):
        assert "restartExtension(extension)" in TPL and "closeExtension(extension)" in TPL
        assert "fa-rotate" in TPL and "fa-power-off" in TPL
        assert "t('extRestart')" in TPL and "t('extClose')" in TPL


class TestJsMethods:
    def test_methods_exist(self):
        for m in ("closeExtension(ext)", "restartExtension(ext)",
                  "restartExtensionSurfaces(ext)", "_extBrowserWins()"):
            assert m in EXT_JS, m

    def test_restart_order_stop_before_start(self):
        i = EXT_JS.index("async restartExtension(ext)")
        body = EXT_JS[i:i + 700]
        assert body.index("stop-node") < body.index("start-node")
        assert "restartExtensionSurfaces(ext)" in body

    def test_close_stops_all_surfaces(self):
        i = EXT_JS.index("async closeExtension(ext)")
        body = EXT_JS[i:i + 900]
        for frag in ("closeExtensionTab", "unhostExtensionHeadless",
                     "closeExtensionWindow", "stop-node"):
            assert frag in body, frag

    def test_surfaces_reload_all_four(self):
        i = EXT_JS.index("restartExtensionSurfaces(ext)")
        body = EXT_JS[i:i + 1200]
        for frag in ("closeExtensionTab", "switchExtension", "reloadExtensionWindow",
                     "location.reload", "ensureExtensionHeadless"):
            assert frag in body, frag

    def test_browser_handle_capture(self):
        assert EXT_JS.count("_extBrowserWins()[extension.id] = w") >= 2


class TestWsBranch:
    def test_ext_restart_branch(self):
        assert "ext_restart" in WS_JS and "restartExtensionSurfaces" in WS_JS


class TestMainJs:
    def test_registry_and_reuse(self):
        assert "extensionWindows = new Map()" in MAIN
        assert "existing.loadURL(url)" in MAIN
        assert "extensionWindows.set(eid, extensionWindow)" in MAIN

    def test_ipc_handlers(self):
        assert "ipcMain.handle('reload-extension-window'" in MAIN
        assert "ipcMain.handle('close-extension-window'" in MAIN

    def test_preload_exposes(self):
        assert "reloadExtensionWindow" in PRELOAD and "closeExtensionWindow" in PRELOAD


class TestAgentTool:
    def test_impl(self):
        # S376：restart 退役并入 start(force)——正钉反转
        assert "async def restart_extension_local" not in AET
        assert "RESTART_EXTENSION_TOOL" not in AET
        assert 'start_extension_node_tool_local(ext_id: str = "", force: bool = False)' in AET
        assert '"ext_restart"' in AET and '"ext_host_load"' in AET
        assert "invalidate_cache()" in AET
        assert "node_mgr.stop" in AET and "node_mgr.start" in AET

    def test_wiring(self):
        assert "START_EXTENSION_NODE_TOOL" in SRV
        assert "RESTART_EXTENSION_TOOL" not in SRV
        assert '"restart_extension_tool"' not in SRV
        assert "restart_extension_tool" not in TA
        assert "restart_extension_local" not in TH
        assert '"restart_extension_local"' not in TR


class TestSemanticsSets:
    def test_registry_sets(self):
        from py.tool_registry import (GLOBAL_APPROVAL_TOOLS, PLAN_BLOCKED_TOOLS,
                                      SENSITIVE_TOOLS)
        from py.tool_taxonomy import _X_TOOLS, perm_cap
        # S376：restart 退役，start(force) 独承 SENSITIVE+GLOBAL+x 域
        assert "start_extension_node_tool_local" in SENSITIVE_TOOLS
        assert "start_extension_node_tool_local" in GLOBAL_APPROVAL_TOOLS
        assert "start_extension_node_tool_local" not in PLAN_BLOCKED_TOOLS
        assert perm_cap("start_extension_node_tool_local") == "x"
        assert "restart_extension_local" not in SENSITIVE_TOOLS
        assert "restart_extension_local" not in GLOBAL_APPROVAL_TOOLS
        assert "restart_extension_local" not in _X_TOOLS


class TestI18n:
    def test_keys(self):
        for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
            s = _read(*loc.split("/"))
            for k in ("extRestart", "extClose", "extRestarted", "extClosed"):
                assert "'%s'" % k in s, (loc, k)
            # S376：permToolDesc 的 restart 孤儿条目已清
            assert "'restart_extension_local'" not in s, loc
