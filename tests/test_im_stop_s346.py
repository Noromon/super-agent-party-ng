# -*- coding: utf-8 -*-
"""S346：IM /stop 真停修复。

事故：xmpp 三条 /stop 均回"已停止当前输出。"而 LMS 仍在生成——①该回执是
handle_im_stop 无条件基础文案（撒谎回执）；②registry 账本空（旧段循环收尾
整键 clear 与 resume/续接轮 track 竞态，把新段刚记的账抹掉），cancel 从未
发出。修复：服务端 _IM_TARGETS 权威取消端点 + handle_im_stop 权威优先与
诚实回执 + 插话层逃逸 /stop 执行兜底 + 账本精确清账 + 记账/取消全链路留痕。
"""
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s346g"))

from py import interject, stream_stop  # noqa: E402


def _req(text, stream=True):
    return SimpleNamespace(platform="xmpp", peer_id="u@x", is_app_bot=True,
                           model="m", stream=stream,
                           messages=[{"role": "user", "content": text}])


def _entry(task=None):
    return {"id": "s", "done": False, "cancelled": False, "task": task,
            "buffer": [], "_interjections": []}


def _mk_alive_task():
    async def _forever():
        await asyncio.sleep(300)
    return asyncio.ensure_future(_forever())


# ---------------- 账本精确清账（竞态根因） ----------------

def test_clear_sid_only_removes_own_entry():
    r = stream_stop.StreamStopLedger()
    r._active[("xmpp", "p")] = []
    r.track("xmpp", "p", {"stream_id": "sid-old"})
    r.track("xmpp", "p", {"stream_id": "sid-new"})
    r.clear("xmpp", "p", sid="sid-old")   # 旧段收尾只摘自己
    assert r.get("xmpp", "p") == "sid-new"  # 新段账不被抹掉
    r.clear("xmpp", "p")                    # 无 sid=整键清空（旧语义兼容）
    assert r.get("xmpp", "p") == ""


# ---------------- 权威取消端点 ----------------

def test_cancel_by_peer_hits_live_stream(monkeypatch):
    from py.routers import tasks

    async def _noop_cleanup(*a, **k):
        return None

    monkeypatch.setattr(tasks, "_cleanup_stream", _noop_cleanup)

    async def _run():
        task = _mk_alive_task()
        entry = _entry(task=task)
        tasks._active_streams["sid-auth"] = entry
        interject._IM_TARGETS[("xmpp", "u@x")] = "sid-auth"
        try:
            resp = await tasks.cancel_by_peer_endpoint(
                tasks.PeerCancelRequest(platform="xmpp", peer="u@x"))
            assert isinstance(resp, dict) and resp.get("cancelled") is True
            assert entry["cancelled"] is True and entry["done"] is True
        finally:
            task.cancel()
            tasks._active_streams.pop("sid-auth", None)
            interject._IM_TARGETS.pop(("xmpp", "u@x"), None)
    asyncio.run(_run())


def test_cancel_by_peer_stale_target_cleans_up(monkeypatch):
    from py.routers import tasks

    async def _run():
        entry = _entry()
        entry["done"] = True  # 尸体流
        tasks._active_streams["sid-dead"] = entry
        interject._IM_TARGETS[("xmpp", "u@x")] = "sid-dead"
        try:
            resp = await tasks.cancel_by_peer_endpoint(
                tasks.PeerCancelRequest(platform="xmpp", peer="u@x"))
            assert getattr(resp, "status_code", 200) == 404
            assert ("xmpp", "u@x") not in interject._IM_TARGETS
        finally:
            tasks._active_streams.pop("sid-dead", None)
    asyncio.run(_run())


def test_cancel_by_peer_no_target_404():
    from py.routers import tasks

    async def _run():
        resp = await tasks.cancel_by_peer_endpoint(
            tasks.PeerCancelRequest(platform="xmpp", peer="ghost@x"))
        assert getattr(resp, "status_code", 200) == 404
    asyncio.run(_run())


# ---------------- 插话层逃逸 /stop 执行兜底 ----------------

def test_escaped_stop_command_cancels_not_queues(monkeypatch):
    async def _noop(a, b, c):
        return 0

    monkeypatch.setattr("py.approval_im.cancel_pending", _noop)

    async def _run():
        entry = _entry()
        interject._IM_TARGETS[("xmpp", "u@x")] = "sid-1"
        from py import stream_relay
        stream_relay._active_streams["sid-1"] = entry

        async def _noop_cleanup(*a, **k):
            return None

        import py.routers.tasks as tasks
        monkeypatch.setattr(tasks, "_cleanup_stream", _noop_cleanup)
        try:
            rep = await interject.im_intercept(_req("/stop 别跑了"))
            content = rep["choices"][0]["message"]["content"]
            assert "已停止" in content
            assert entry["cancelled"] is True
            assert entry["_interjections"] == []  # 指令吞掉，不进队列不起轮
        finally:
            interject._IM_TARGETS.pop(("xmpp", "u@x"), None)
            stream_relay._active_streams.pop("sid-1", None)
    asyncio.run(_run())


def test_normal_text_still_queues(monkeypatch):
    async def _noop(a, b, c):
        return False

    monkeypatch.setattr("py.approval_store.has_pending", lambda *a: False)

    async def _run():
        entry = _entry()
        interject._IM_TARGETS[("xmpp", "u@x")] = "sid-2"
        from py import stream_relay
        stream_relay._active_streams["sid-2"] = entry
        try:
            rep = await interject.im_intercept(_req("帮我看看进展"))
            assert "[已排队]" in rep["choices"][0]["message"]["content"]
            assert entry["_interjections"] == ["帮我看看进展"]
        finally:
            interject._IM_TARGETS.pop(("xmpp", "u@x"), None)
            stream_relay._active_streams.pop("sid-2", None)
    asyncio.run(_run())


# ---------------- 诚实回执 ----------------

def _fake_stops(monkeypatch, auth, ledger, pending=0):
    import py.approval_im as _ai

    async def _cp(*a, **k):
        return pending

    async def _cbp(*a, **k):
        return auth

    async def _rc(*a, **k):
        return ledger

    monkeypatch.setattr(_ai, "cancel_pending", _cp)
    monkeypatch.setattr(stream_stop, "cancel_by_peer", _cbp)
    monkeypatch.setattr(stream_stop.registry, "cancel", _rc)


def test_stop_receipt_honest_when_nothing_stopped(monkeypatch):
    from py import shortcut_commands
    _fake_stops(monkeypatch, auth=False, ledger=False)
    out, _trace = asyncio.run(stream_stop.handle_im_stop("xmpp", "u@x"))
    assert out == shortcut_commands.STOP_NONE_ZH
    assert "已停止当前输出" not in out


def test_stop_receipt_reports_auth_hit(monkeypatch):
    _fake_stops(monkeypatch, auth=True, ledger=False, pending=2)
    out, _trace = asyncio.run(stream_stop.handle_im_stop("xmpp", "u@x"))
    assert "已停止正在进行的生成" in out and "已作废 2 个待审批" in out


def test_wire_points():
    # server 调用点必须 await（im_intercept 已转 async）
    with open(os.path.join(_ROOT, "server.py"), encoding="utf-8-sig") as f:
        assert "await _interject.im_intercept(request)" in f.read()
    # xmpp 轮末精确清账
    with open(os.path.join(_ROOT, "py", "xmpp_client.py"), encoding="utf-8-sig") as f:
        assert 'registry.clear("xmpp", chat_jid, sid=own_sid)' in f.read()
