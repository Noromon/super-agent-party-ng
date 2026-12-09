# -*- coding: utf-8 -*-
"""S376 pins：start(force) 合并——门控三态（冷启动有门/在跑免门）、force 语义、
僵尸框自愈三件套（强制重建/alive 判定/ensure=force）、allowlist 指路文案。"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.agent_ext_tools as AET  # noqa: E402


class FakeNM:
    """node_mgr 替身：running 与否可控，start/stop 记录调用。"""

    def __init__(self, running):
        self.exts = {}
        self.started = []
        self.stopped = []
        if running:
            self.exts["demo"] = SimpleNamespace(proc=SimpleNamespace(returncode=None), port=5797)

    async def start(self, eid):
        self.started.append(eid)
        self.exts[eid] = SimpleNamespace(proc=SimpleNamespace(returncode=None), port=5800)
        return 5800

    async def stop(self, eid):
        self.stopped.append(eid)
        self.exts.pop(eid, None)


class FakeWS:
    def __init__(self):
        self.sent = []

    async def broadcast(self, msg, **kw):
        self.sent.append(msg)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """ext/demo/{index.js,node_modules} + 全部替身注入；返回调用器。"""
    ext = tmp_path / "ext" / "demo"
    (ext / "node_modules").mkdir(parents=True)
    (ext / "index.js").write_text("// demo", encoding="utf-8")
    monkeypatch.setattr(AET, "EXT_DIR", str(tmp_path / "ext"))
    monkeypatch.setattr(AET, "scan_extensions", lambda: [])
    monkeypatch.setattr(AET, "invalidate_cache", lambda: None)
    ws = FakeWS()
    import py.ws_manager as wm
    monkeypatch.setattr(wm, "ws_manager", ws)
    import py.ext_mcp_registry as emr
    monkeypatch.setattr(emr, "headless_enabled", lambda s, eid: False)
    import py.get_setting as gs
    async def _ls():
        return {}
    monkeypatch.setattr(gs, "load_settings", _ls)
    state = {"access": {}, "nm": None}

    async def _access():
        return state["access"]
    monkeypatch.setattr(AET, "_load_agent_access", _access)

    async def call(**kw):
        import py.node_runner as nr
        monkeypatch.setattr(nr, "node_mgr", state["nm"])
        return await AET.start_extension_node_tool_local(**kw)
    call.state = state
    return call


class TestSchema:
    def test_force_param(self):
        fn = AET.START_EXTENSION_NODE_TOOL["function"]
        assert fn["name"] == "start_extension_node_tool_local"
        props = fn["parameters"]["properties"]
        assert "force" in props and props["force"]["type"] == "boolean"
        assert fn["parameters"]["required"] == ["ext_id"]
        src = (_ROOT / "py" / "agent_ext_tools.py").read_text(encoding="utf-8")
        assert "async def restart_extension_local" not in src  # S376 退役（docstring 提及除外）


class TestGateThreeStates:
    def test_cold_no_access_gated(self, env):
        env.state["nm"] = FakeNM(running=False)
        env.state["access"] = {}
        out = asyncio.run(env(ext_id="demo"))
        assert "agent access not enabled" in out
        assert env.state["nm"].started == []          # 门在启动之前

    def test_cold_with_access_starts(self, env):
        env.state["nm"] = FakeNM(running=False)
        env.state["access"] = {"demo": True}
        out = asyncio.run(env(ext_id="demo"))
        assert out.startswith("[OK]") and "5800" in out
        assert env.state["nm"].started == ["demo"]

    def test_running_no_access_ungated(self, env):
        """用户裁决核心：在跑=免门（重启与 cwd 无关）。"""
        nm = FakeNM(running=True)
        env.state["nm"] = nm
        env.state["access"] = {}                      # 无授权
        out = asyncio.run(env(ext_id="demo"))
        assert out.startswith("[OK]")                 # 幂等拉起放行
        assert nm.stopped == []                       # 非 force 不杀进程

    def test_force_running_no_access(self, env):
        nm = FakeNM(running=True)
        env.state["nm"] = nm
        env.state["access"] = {}
        out = asyncio.run(env(ext_id="demo", force=True))
        assert "restarted" in out and "5800" in out
        assert nm.stopped == ["demo"] and nm.started == ["demo"]

    def test_force_broadcasts_ext_restart_even_headless_off(self, env):
        """force=刷全部表面与 headless 无关（S366 双关也广播）。"""
        env.state["nm"] = FakeNM(running=True)
        env.state["access"] = {}
        import py.ws_manager as wm
        ws = wm.ws_manager
        out = asyncio.run(env(ext_id="demo", force=True))
        assert out.startswith("[OK]")
        types = [m["type"] for m in ws.sent]
        assert types == ["ext_restart"]

    def test_cold_headless_broadcasts_host_load_with_url(self, env, monkeypatch):
        env.state["nm"] = FakeNM(running=False)
        env.state["access"] = {"demo": True}
        import py.ext_mcp_registry as emr
        monkeypatch.setattr(emr, "headless_enabled", lambda s, eid: True)
        import py.ws_manager as wm
        ws = wm.ws_manager
        asyncio.run(env(ext_id="demo"))
        assert [m["type"] for m in ws.sent] == ["ext_host_load"]
        assert ws.sent[0]["data"]["url"] == "/api/extensions/demo/node/"

    def test_static_extension(self, env, tmp_path, monkeypatch):
        (tmp_path / "ext" / "static-demo").mkdir(parents=True)
        (tmp_path / "ext" / "static-demo" / "index.html").write_text("<i>x</i>", encoding="utf-8")
        monkeypatch.setattr(AET, "EXT_DIR", str(tmp_path / "ext"))
        env.state["nm"] = FakeNM(running=False)
        env.state["access"] = {"demo": True, "static-demo": True}
        out = asyncio.run(env(ext_id="static-demo"))
        assert "static extension" in out

    def test_bad_id(self, env):
        env.state["nm"] = FakeNM(running=False)
        assert "[Error]" in asyncio.run(env(ext_id="a/b"))
        assert "[Error]" in asyncio.run(env(ext_id=".."))


class TestSpaSelfHeal:
    def test_ext_host_load_forces(self):
        s = (_ROOT / "static" / "js" / "methods" / "14_ws_client.js").read_text(encoding="utf-8")
        assert "hostExtensionHeadless(data.data && data.data.ext_id, data.data && data.data.url, true)" in s

    def test_host_force_semantics(self):
        s = (_ROOT / "static" / "js" / "methods" / "88_extensions.js").read_text(encoding="utf-8")
        assert "hostExtensionHeadless(extId, url, force)" in s
        assert "frames[extId] && !force" in s                  # 非 force 才去重
        assert "frames[extId].remove()" in s                   # 僵尸框拆除
        assert "hostExtensionHeadless(ext.id, d.url, true)" in s  # ensure=必重建

    def test_ensure_all_alive_gate(self):
        s = (_ROOT / "static" / "js" / "methods" / "88_extensions.js").read_text(encoding="utf-8")
        assert "__extHostAlive" in s
        assert "frames[ext.id] && alive[ext.id]" in s          # 活框跳过（轮询不抖）


class TestBackendAlive:
    def test_alive_endpoint(self):
        s = (_ROOT / "py" / "extensions.py").read_text(encoding="utf-8")
        assert '"alive": alive' in s
        assert "active_connections" in s
        assert "get_owner" in s


class TestAllowlistHint:
    def test_hint_text(self):
        s = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")
        assert "扩展工具未注册？页面没开就没注册" in s
        assert "start_extension_node_tool_local；改过代码加 force=true" in s

    def test_texts_point_force(self):
        s = (_ROOT / "py" / "agent_ext_tools.py").read_text(encoding="utf-8")
        assert "force=true" in s
