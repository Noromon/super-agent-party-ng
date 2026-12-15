# -*- coding: utf-8 -*-
"""S387：代理本机直连 + 引擎静默哨兵。

事故：socks5 单一 transport 把本机引擎（http://DESKTOP-XXX:1234）请求也塞进
隧道，2MB 多模态 body 被拖 ~220s=引擎端「没收到请求」假死；且 _is_gated_engine
只认 127.0.0.1/localhost 字面量，主机名形态旁路了 S336 硬闸。
"""
import asyncio
import logging
import os
import socket
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s387"))

import httpx  # noqa: E402
import pytest  # noqa: E402

from py import engine_gate as eg  # noqa: E402
from py import proxy_util as pu  # noqa: E402
from py.proxy_client import ProxiedAsyncClient  # noqa: E402


@pytest.fixture(autouse=True)
def _fake_hostname(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "DESKTOP-TEST")


class TestHostJudgement:
    def test_host_is_self(self):
        assert pu.host_is_self("localhost")
        assert pu.host_is_self("DESKTOP-TEST")
        assert pu.host_is_self("desktop-test")          # 大小写不敏感
        assert pu.host_is_self("DESKTOP-TEST.local") is False  # 仅短名/全名
        assert not pu.host_is_self("8.8.8.8")
        assert not pu.host_is_self("example.com")
        assert not pu.host_is_self("")

    def test_host_prefers_direct(self):
        for h in ("127.0.0.1", "::1", "10.1.2.3", "192.168.50.7",
                  "172.20.0.4", "169.254.9.9", "0.0.0.0",
                  "localhost", "DESKTOP-TEST"):
            assert pu.host_prefers_direct(h), h
        for h in ("8.8.8.8", "api.openai.com", "github.com"):
            assert not pu.host_prefers_direct(h), h

    def test_custom_bypass_suffix(self):
        assert pu.host_prefers_direct("intranet.corp.example",
                                      bypass_items=["corp.example"])
        assert not pu.host_prefers_direct("evil-corp.example",
                                          bypass_items=["corp.example"])

    def test_never_raises(self):
        assert pu.host_prefers_direct(None) is False
        assert pu.host_prefers_direct(object()) is False
        assert pu.host_is_self(None) is False


class TestProxiedClientRouting:
    def _mk(self):
        c = ProxiedAsyncClient(timeout=httpx.Timeout(None), trust_env=False)
        c._transport = "PROXY"
        c._direct_transport = "DIRECT"
        return c

    def test_local_direct_public_proxy(self):
        c = self._mk()
        assert c._transport_for_url(httpx.URL("http://127.0.0.1:3456/x")) == "DIRECT"
        assert c._transport_for_url(httpx.URL("http://DESKTOP-TEST:1234/v1")) == "DIRECT"
        assert c._transport_for_url(httpx.URL("http://192.168.1.9:1234/v1")) == "DIRECT"
        assert c._transport_for_url(httpx.URL("https://api.openai.com/v1")) == "PROXY"
        assert c._transport_for_url(httpx.URL("http://8.8.8.8/v1")) == "PROXY"

    def test_bypass_items_hot(self):
        c = self._mk()
        assert c._transport_for_url(httpx.URL("http://a.corp.local/x")) == "PROXY"
        c._bypass_items = ["corp.local"]
        assert c._transport_for_url(httpx.URL("http://a.corp.local/x")) == "DIRECT"

    def test_ctor_ignores_transport_kwarg(self):
        # transport 由本类接管（swap 写 _transport）；构造传 transport 不炸
        c = ProxiedAsyncClient(timeout=None, trust_env=False,
                               transport=httpx.AsyncHTTPTransport())
        assert not isinstance(c._transport, str)
        assert c._direct_transport is not None


class TestGatedEngine:
    def test_hostname_engine_gated(self):
        assert eg._is_gated_engine("http://DESKTOP-TEST:1234/v1") is True
        assert eg._is_gated_engine("http://127.0.0.1:1234/v1") is True
        assert eg._is_gated_engine("https://api.openai.com/v1") is False
        # 局域网引擎维持旧语义（不受单机 KV 硬闸管辖）
        assert eg._is_gated_engine("http://192.168.1.40:1234/v1") is False


class TestStallWatch:
    def test_logs_when_silent(self, caplog):
        async def _run():
            ready, task = eg._start_stall_watch(
                "http://127.0.0.1:9/v1", {"messages": [{"role": "user", "content": "x"}]},
                watch_at=(0.05, 0.10))
            await asyncio.sleep(0.16)
            ready.set()
            await task
        with caplog.at_level(logging.INFO, logger="app"):
            asyncio.run(_run())
        hits = [r for r in caplog.records if "S387" in r.getMessage()]
        assert len(hits) == 2
        assert "无响应" in hits[0].getMessage()

    def test_silent_when_first_chunk_arrives(self, caplog):
        async def _run():
            ready, task = eg._start_stall_watch(
                "http://127.0.0.1:9/v1", {}, watch_at=(0.05, 0.10))
            await asyncio.sleep(0.01)
            ready.set()
            await asyncio.sleep(0.16)
            await task
        with caplog.at_level(logging.INFO, logger="app"):
            asyncio.run(_run())
        assert not [r for r in caplog.records if "S387" in r.getMessage()]


class TestSlottedActivityStamp:
    def test_first_chunk_sets_ready_and_touches_entry(self):
        async def _gen():
            yield "c1"
            yield "c2"

        async def _run():
            ready = asyncio.Event()
            entry = {}
            sl = eg._SlottedStream(_gen(), "ek", None, ready, entry)
            out = [c async for c in sl]
            assert out == ["c1", "c2"]
            assert ready.is_set()
            assert float(entry.get("last_activity") or 0) > 0
        asyncio.run(_run())


class TestSourcePins:
    def test_server_wires_proxied_client(self):
        src = open(os.path.join(_ROOT, "server.py"), encoding="utf-8").read()
        assert "ProxiedAsyncClient(" in src
        # S239 兼容：swap 仍原地写 _transport；S387：同步 bypass 白名单
        assert "client._transport = _build_proxy_transport(px)" in src
        assert "client._bypass_items = list(bypass_items)" in src
        assert "_swap_global_http_proxy(px, _bl(settings))" in src

    def test_ctx_shows_last_activity(self):
        sc = open(os.path.join(_ROOT, "py", "shortcut_commands.py"),
                  encoding="utf-8").read()
        assert "引擎最近回包" in sc and "last_activity" in sc
        ij = open(os.path.join(_ROOT, "py", "interject.py"), encoding="utf-8").read()
        assert '"last_activity": entry.get("last_activity")' in ij


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
