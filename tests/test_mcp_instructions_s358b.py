# -*- coding: utf-8 -*-
"""S358b：MCP initialize.instructions 捕获与注入。

此前 session.initialize() 返回值整体丢弃——MCP spec 的 server 自述使用
规约（instructions 字段）零消费。修复=ConnectionManager 存值（[:4000]
截断防病态超大值），McpClient.get_instructions() 锁内读取（断连空串），
tools_change_messages 静态区按 server 名排序注入 system 块（无则零变化）。
"""
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s358bg"))

from py import mcp_clients, prompt_builders  # noqa: E402


# ---------------- 捕获层 ----------------

def test_connection_manager_has_instructions_field():
    cm = mcp_clients.ConnectionManager()
    assert cm.instructions == ""


def test_capture_and_truncate_logic():
    # connect 内捕获逻辑的等价演练：getattr 兜底 + strip + 4000 截断
    _init = SimpleNamespace(instructions="  " + "x" * 5000 + "  ")
    val = str(getattr(_init, "instructions", "") or "").strip()[:4000]
    assert val == "x" * 4000
    _none = SimpleNamespace()
    assert str(getattr(_none, "instructions", "") or "").strip()[:4000] == ""


def _src(name):
    with open(os.path.join(_ROOT, "py", name), encoding="utf-8") as fh:
        return fh.read()


def test_connect_wires_capture():
    src = _src("mcp_clients.py")
    assert "_init = await self.session.initialize()" in src
    assert 'getattr(_init, "instructions", "")' in src


def test_get_instructions_from_conn_or_empty():
    async def _run(conn):
        client = mcp_clients.McpClient()
        client._conn = conn
        return await client.get_instructions()

    assert asyncio.run(_run(SimpleNamespace(instructions="用前先 ping"))) == "用前先 ping"
    assert asyncio.run(_run(None)) == ""
    assert asyncio.run(_run(SimpleNamespace())) == ""
    assert asyncio.run(_run(SimpleNamespace(instructions=None))) == ""


# ---------------- 注入层 ----------------

class _FakeClient:
    def __init__(self, ins=None, boom=False):
        self._ins = ins
        self._boom = boom

    async def get_instructions(self):
        if self._boom:
            raise RuntimeError("conn reset")
        return self._ins or ""


def _install_clients(monkeypatch, clients):
    import py.srv_ref as srv_ref
    fake_srv = SimpleNamespace(app_state=SimpleNamespace(mcp_client_list=clients))
    monkeypatch.setattr(srv_ref, "srv", lambda: fake_srv)


def _sys0(request):
    return request.messages[0]["content"]


def test_injects_sorted_and_skips_empty(monkeypatch):
    _install_clients(monkeypatch, {
        "zeta": _FakeClient("Z 规约"),
        "alpha": _FakeClient(""),
        "beta": _FakeClient("B 规约"),
    })
    request = SimpleNamespace(messages=[{"role": "system", "content": "base"}])
    asyncio.run(prompt_builders._append_mcp_instructions(request))
    content = _sys0(request)
    assert "MCP 服务「beta」使用说明" in content
    assert "MCP 服务「zeta」使用说明" in content
    assert "MCP 服务「alpha」" not in content
    assert content.index("「beta」") < content.index("「zeta」")  # 排序稳定=前缀缓存友好


def test_one_failure_does_not_block_others(monkeypatch):
    _install_clients(monkeypatch, {
        "bad": _FakeClient(boom=True),
        "good": _FakeClient("正常规约"),
    })
    request = SimpleNamespace(messages=[{"role": "system", "content": "base"}])
    asyncio.run(prompt_builders._append_mcp_instructions(request))
    content = _sys0(request)
    assert "正常规约" in content
    assert "「bad」" not in content


def test_no_app_state_noop(monkeypatch):
    import py.srv_ref as srv_ref
    monkeypatch.setattr(srv_ref, "srv", lambda: SimpleNamespace())
    request = SimpleNamespace(messages=[{"role": "system", "content": "base"}])
    asyncio.run(prompt_builders._append_mcp_instructions(request))
    assert _sys0(request) == "base"


def test_empty_list_noop(monkeypatch):
    _install_clients(monkeypatch, {})
    request = SimpleNamespace(messages=[{"role": "system", "content": "base"}])
    asyncio.run(prompt_builders._append_mcp_instructions(request))
    assert _sys0(request) == "base"


# ---------------- 接线钉 ----------------

def test_server_wires_injection():
    with open(os.path.join(_ROOT, "server.py"), encoding="utf-8") as fh:
        src = fh.read()
    assert "await _append_mcp_instructions(request)" in src
    assert "_append_mcp_instructions" in src.split("async def tools_change_messages")[0]
