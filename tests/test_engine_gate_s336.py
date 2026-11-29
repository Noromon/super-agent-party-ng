# -*- coding: utf-8 -*-
"""S336 测试：会话防幽灵（定向接管）+ 引擎并发硬闸 + 跨窗自救援判定。

事故链：SDK 重放/误判瞬断/stop 只杀一链 → 同会话双推理互挤 KV 双 500。
"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import engine_gate as eg  # noqa: E402
from py import llm_recovery  # noqa: E402
from py.stream_stop import StreamStopLedger  # noqa: E402


@pytest.fixture(autouse=True)
def _reset():
    eg._OWNER.clear()
    eg._SLOTS.clear()
    eg._ENGINE_LIMIT = 1
    yield
    eg._OWNER.clear()
    eg._SLOTS.clear()
    eg._ENGINE_LIMIT = 1


class _Req:
    def __init__(self, messages=None, conv="c1"):
        self.messages = messages if messages is not None else []
        self.conversation_id = conv
        self.stream = True


# ---------------- claim_turn / check_alive：方向性 ----------------

def test_claim_takeover_and_ghost_exiled():
    eg.register("c1", "sid-old")
    assert eg.check_alive("c1", "sid-old") is True
    killed = []
    eg.claim_turn("c1", cancel_prev=killed.append)
    assert killed == ["sid-old"]  # 新消息=唯一接管时刻：旧流被定向终结
    eg.register("c1", "sid-new")
    assert eg.check_alive("c1", "sid-old") is False   # 幽灵无接管资格只有退场义务
    assert eg.check_alive("c1", "sid-new") is True
    # 幽灵自查退场后再 claim 不可反埋现任：claim 只杀它自己登记的那条
    killed2 = []
    eg.claim_turn("c1", cancel_prev=killed2.append)
    assert killed2 == ["sid-new"]


def test_no_conv_passthrough():
    killed = []
    eg.claim_turn(None, cancel_prev=killed.append)
    assert killed == []
    assert eg.check_alive(None, "x") is True


# ---------------- cancel_for_takeover：终结+插话移植 ----------------

def test_takeover_cancels_and_drains_interjections(monkeypatch):
    entry = {"id": "s1", "buffer": [], "done": False, "cancelled": False,
             "_interjections": ["插话A", "插话B"]}
    from py import stream_relay as _real_relay
    monkeypatch.setattr(_real_relay, "_active_streams", {"s1": entry}, raising=False)
    req = _Req(messages=[{"role": "user", "content": "旧"},
                         {"role": "assistant", "content": "答"},
                         {"role": "user", "content": "新消息"}])
    eg.cancel_for_takeover("s1", req)
    assert entry["done"] is True and entry["cancelled"] is True
    assert entry["_interjections"] == []
    roles = [m["content"] for m in req.messages]
    # 插话插在最新用户消息之前：顺序=旧,答,插话A,插话B,新消息
    assert roles == ["旧", "答", "插话A", "插话B", "新消息"]


def test_takeover_cancels_live_task(monkeypatch):
    async def _never():
        await asyncio.sleep(30)

    async def _run():
        task = asyncio.create_task(_never())
        await asyncio.sleep(0)
        entry = {"id": "s2", "done": False, "cancelled": False,
                 "_interjections": [], "task": task}
        from py import stream_relay as _real_relay
        orig_streams = _real_relay._active_streams
        _real_relay._active_streams = {"s2": entry}
        try:
            eg.cancel_for_takeover("s2", None)
            await asyncio.sleep(0.02)
            return task.cancelled() or task.done()
        finally:
            task.cancel()
            _real_relay._active_streams = orig_streams

    assert asyncio.run(_run()) is True


# ---------------- interject._alive：尸体流不收插话 ----------------

def test_interject_alive_rejects_finished_task():
    from py import interject

    class _T:
        def done(self):
            return True

    assert interject._alive({"task": _T(), "done": False, "cancelled": False}) is False
    assert interject._alive({"done": False, "cancelled": False}) is True


# ---------------- stream_stop：多流账本一网打尽 ----------------

class _Delta:
    def __init__(self, sid=None):
        if sid is not None:
            self.stream_id = sid


def _mk_ledger(monkeypatch, captured, ok_sids=()):
    import aiohttp

    class _Resp:
        def __init__(self, sid):
            self.status = 200 if sid in ok_sids else 404

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        def __init__(self, **k):
            pass

        def post(self, url):
            captured.append(url)
            return _Resp(url.rsplit("/", 1)[-1])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    monkeypatch.setattr("py.get_setting.get_port", lambda: 59999)


def test_ledger_multi_stream_cancel_all(monkeypatch):
    led = StreamStopLedger()
    led.track("xmpp", "u@x", _Delta("g1"))
    led.track("xmpp", "u@x", _Delta("g2"))  # 幽灵副本并存：旧实现会漏 g1
    assert led.get("xmpp", "u@x") == "g2"
    captured = []
    _mk_ledger(monkeypatch, captured, ok_sids=("g1",))
    assert asyncio.run(led.cancel("xmpp", "u@x")) is True  # 一条成功即 True
    assert any("/cancel/g1" in u for u in captured)
    assert any("/cancel/g2" in u for u in captured)
    assert led.pop_all("xmpp", "u@x") == []


def test_ledger_bounded_and_clear():
    led = StreamStopLedger()
    for i in range(20):
        led.track("xmpp", "u", _Delta("s%d" % i))
    assert len(led._active[("xmpp", "u")]) <= 12
    led.clear("xmpp", "u")
    assert led._active == {}


# ---------------- 引擎并发硬闸 ----------------

def test_slot_serial_then_dispatch():
    async def _run():
        ek = "http://127.0.0.1:1234/v1"
        t1 = await eg.acquire(ek, "convA")
        assert t1 == "convA"
        got = asyncio.Event()

        async def _waiter():
            t = await eg.acquire(ek, "convB")
            if t:
                got.set()
            return t

        w = asyncio.create_task(_waiter())
        await asyncio.sleep(0.02)
        assert not got.is_set()          # limit=1：convB 排队
        assert await eg.acquire(ek, "convA") is None  # 同树重入放行
        eg.release_slot(ek, t1)
        await asyncio.wait_for(got.wait(), 1)
        assert "convB" in eg._slot_state(ek)["held"]
        w.cancel()
    asyncio.run(_run())


def test_slot_live_tree_jumps_anon_queue():
    async def _run():
        ek = "http://127.0.0.1:1234/v1"
        t1 = await eg.acquire(ek, "busy")
        anon_task = asyncio.create_task(eg.acquire(ek, None))
        await asyncio.sleep(0.02)
        live_task = asyncio.create_task(eg.acquire(ek, "convLive"))
        await asyncio.sleep(0.02)
        order = [w[1] for w in eg._slot_state(ek)["waiters"]]
        assert order[0] == "convLive"   # 活树插队首，匿名排队尾
        eg.release_slot(ek, t1)
        t2 = await asyncio.wait_for(live_task, 1)
        assert t2 == "convLive"
        eg.release_slot(ek, t2)
        await asyncio.wait_for(anon_task, 1)
    asyncio.run(_run())


def test_slot_timeout_forced_pass():
    # 强放兜底承诺：waiter 永远等不到派发 → 超时后必须放行（不死锁）。
    # 用真实 acquire 但把超时缩到 0.3s（占槽者不释放）。
    async def _run():
        ek = "http://127.0.0.1:9/v1"
        await eg.acquire(ek, "hog")  # 占死槽位且不释放
        st = eg._slot_state(ek)
        real_wait_for = asyncio.wait_for

        async def _short(fut, timeout=None):
            return await real_wait_for(fut, timeout=0.3)

        import py.engine_gate
        orig = asyncio.wait_for
        py.engine_gate.asyncio.wait_for = _short
        try:
            tok = await eg.acquire(ek, "patient")
        finally:
            py.engine_gate.asyncio.wait_for = orig
        assert tok == "forced:patient"
        eg.release_slot(ek, tok)  # forced token 不污染派发链
        assert "patient" not in st["held"]
    asyncio.run(_run())


# ---------------- context-overflow：非瞬断判定 ----------------

class _Err500(Exception):
    status_code = 500


def test_overflow_not_transient_but_plain_500_is():
    e1 = _Err500("Error code: 500 - {'error': {'message': 'Context size has been exceeded.'}}")
    assert eg.is_context_overflow(e1) is True
    assert llm_recovery.is_transient_transport_error(e1) is False  # 不再重试送死
    e2 = _Err500("server overloaded temporarily")
    assert eg.is_context_overflow(e2) is False
    assert llm_recovery.is_transient_transport_error(e2) is True   # 原瞬断行为保留


def test_force_compact_wraps_failure(monkeypatch):
    async def _boom(*a, **k):
        raise RuntimeError("engine down")
    import py.context_manager as cm
    monkeypatch.setattr(cm, "compact_messages", _boom)
    assert asyncio.run(eg.force_compact([{"role": "user", "content": "x"}],
                                        {}, None, "m")) is None


# ---------------- wrap_client 装闸 ----------------

def test_wrap_client_nonloopback_passthrough():
    calls = []

    class _Completions:
        async def create(self, *a, **k):
            calls.append(k)
            return "resp"

    class _Chat:
        completions = _Completions()

    class _C:
        base_url = "https://api.openai.com/v1"
        chat = _Chat()

    c = eg.wrap_client(_C())
    assert asyncio.run(c.chat.completions.create(model="m")) == "resp"
    assert eg._SLOTS == {}  # 云端不装槽


def test_wrap_client_gates_loopback_engine(monkeypatch):
    monkeypatch.setattr(eg, "_sap_base_marks", lambda: ("127.0.0.1:59999",))
    holder = {}

    class _Completions:
        async def create(self, *a, **k):
            holder["entered"] = True
            if k.get("stream"):
                async def _gen():
                    yield "c1"
                    yield "c2"
                return _gen()
            return "resp"

    class _Chat:
        completions = _Completions()

    class _C:
        base_url = "http://127.0.0.1:1234/v1"
        chat = _Chat()

    eg.wrap_client(_C())

    async def _run():
        c = _C()
        eg.wrap_client(c)
        eg.bind_tree("convZ")
        assert await c.chat.completions.create(model="m") == "resp"
        ek = "http://127.0.0.1:1234/v1"
        assert eg._slot_state(ek)["held"] == set()  # 非流式调用即放
        stream = await c.chat.completions.create(model="m", stream=True)
        assert eg._slot_state(ek)["held"] == {"convZ"}  # 流消费期持槽
        chunks = [x async for x in stream]
        assert chunks == ["c1", "c2"]
        assert eg._slot_state(ek)["held"] == set()  # 迭代尽即放

    asyncio.run(_run())


def test_wrap_client_sap_port_not_engine(monkeypatch):
    monkeypatch.setattr(eg, "_sap_base_marks", lambda: ("127.0.0.1:59999",))

    class _Completions:
        async def create(self, *a, **k):
            return "resp"

    class _Chat:
        completions = _Completions()

    class _C:
        base_url = "http://127.0.0.1:59999/v1"
        chat = _Chat()

    eg.wrap_client(_C())

    async def _run():
        c = _C()
        eg.wrap_client(c)
        assert await c.chat.completions.create(model="m") == "resp"
        assert eg._SLOTS == {}  # SAP 自身 loopback 是入口通道不是引擎

    asyncio.run(_run())
