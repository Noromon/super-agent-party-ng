# -*- coding: utf-8 -*-
"""S359：优雅关停 + 重启遗留自愈通知。

事故：后端重载后 LM Studio 孤儿推理空转（半开 TCP 无人消费、
连接池 aclose 炸 Event loop is closed）+ IM 用户对着沉默猜。
A线=关停第一步并发取消活跃流（引擎连接及时关闭止损）+ _SlottedStream.close
循环已关场景的异常自吞；B线=updated_at 早于本进程启动的 #inflight 检查点
=重启遗留事实，xmpp 会话就绪硬通知（touch 防轰炸）、其余平台经
runtime_note 软通知模型交代。
"""
import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s359g"))

from py import stream_relay  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_registry():
    stream_relay._active_streams.clear()
    yield
    stream_relay._active_streams.clear()


# ---------------- A线：关停取消 ----------------

def test_shutdown_cancel_marks_and_cancels():
    async def _hang():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            raise

    async def _run():
        t1 = asyncio.create_task(_hang())
        t2 = asyncio.create_task(_hang())
        stream_relay._active_streams["s1"] = {"task": t1, "buffer": []}
        stream_relay._active_streams["s2"] = {"task": t2, "buffer": []}
        total, not_stopped = await stream_relay.cancel_all_streams_for_shutdown(timeout=3)
        await asyncio.sleep(0)
        return total, not_stopped, t1, t2, dict(stream_relay._active_streams)

    total, not_stopped, t1, t2, streams = asyncio.run(_run())
    assert (total, not_stopped) == (2, 0)
    assert t1.cancelled() and t2.cancelled()
    # 围栏置位（与 S185 同语义）
    assert streams["s1"]["cancelled"] and streams["s1"]["done"]


def test_shutdown_cancel_survives_stuck_task():
    async def _run():
        stop = {"v": False}

        async def _stuck():
            # 吞取消但留退出闸：测完关闸回收，不产生 loop 关停悬挂
            while not stop["v"]:
                try:
                    await asyncio.sleep(0.05)
                except asyncio.CancelledError:
                    pass
        t = asyncio.create_task(_stuck())
        await asyncio.sleep(0.1)  # 先起跑：未起跑的任务被 cancel 会直接终结（不经吞取消闸）
        stream_relay._active_streams["sx"] = {"task": t, "buffer": []}
        t0 = time.monotonic()
        total, not_stopped = await stream_relay.cancel_all_streams_for_shutdown(timeout=0.3)
        elapsed = time.monotonic() - t0
        stop["v"] = True
        try:
            await asyncio.wait_for(t, timeout=2)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        assert total == 1 and not_stopped == 1
        assert elapsed < 2.0  # 总超时封顶，不被卡死任务拖长
    asyncio.run(_run())


def _src(path):
    with open(os.path.join(_ROOT, path), encoding="utf-8") as fh:
        return fh.read()


def test_shutdown_wired_before_bot_stop():
    src = _src("server.py")
    body = src.split("async def _t10_shutdown")[1]
    assert body.index("cancel_all_streams_for_shutdown") < body.index("BotContainer.stop_all")


# ---------------- A线：次防线 close ----------------

def test_slotted_close_drops_coro_when_loop_dead(monkeypatch):
    from py import engine_gate

    captured = {}

    class _S:
        def close(self):
            async def _aclose():
                pass
            coro = _aclose()
            captured["coro"] = coro
            return coro

    def _boom(_coro):
        raise RuntimeError("Event loop is closed")

    monkeypatch.setattr(engine_gate.asyncio, "ensure_future", _boom)
    sl = engine_gate._SlottedStream(_S(), "ek", "tok")
    sl.close()  # 不抛
    import inspect
    assert inspect.getcoroutinestate(captured["coro"]) == "CORO_CLOSED"  # 显式丢弃


def test_slotted_close_swallows_task_exception():
    from py import engine_gate

    class _S:
        def close(self):
            async def _aclose():
                raise RuntimeError("loop race")
            return _aclose()

    async def _run():
        sl = engine_gate._SlottedStream(_S(), "ek", "tok")
        sl.close()
        await asyncio.sleep(0.05)  # 清理任务跑完
    asyncio.run(_run())  # 无 Task exception was never retrieved（callback 已消费）


# ---------------- B线：遗留检查点查询 ----------------

def _setup_covs(monkeypatch, tmp_path):
    import asyncio as _a
    import aiosqlite
    from py import get_setting as gs
    db = str(tmp_path / "covs.db")

    async def _mk():
        async with aiosqlite.connect(db) as d:
            await d.execute(
                "CREATE TABLE conversation_rows (conv_id TEXT PRIMARY KEY, "
                "data TEXT NOT NULL, updated_at REAL, ord INTEGER)")
            now = time.time()
            rows = [
                ("bot:feishu:u1#inflight", json.dumps(
                    [{"role": "tool"}, {"role": "tool"}, {"role": "assistant"}]), now - 500),
                ("bot:xmpp:a:b@x#inflight", "坏的payload{{{", now - 500),
                ("bot:discord:ok1#inflight", json.dumps(
                    [{"role": "user"}]), now + 100000),  # 本进程写的=不遗留
                ("bot:web:c1", json.dumps([]), now - 500),  # 非 inflight 行
            ]
            await d.executemany(
                "INSERT INTO conversation_rows (conv_id, data, updated_at) VALUES (?,?,?)",
                rows)
            await d.commit()
    _a.run(_mk())
    monkeypatch.setattr(gs, "COVS_PATH", db)
    return db


def test_list_stale_inflight(tmp_path, monkeypatch):
    _setup_covs(monkeypatch, tmp_path)
    from py import get_setting as gs
    out = asyncio.run(gs.list_stale_inflight(time.time()))
    got = {(p, peer): n for p, peer, n in out}
    assert got == {("feishu", "u1"): 2, ("xmpp", "a:b@x"): 0}  # 坏 payload 仍上报 n=0


def test_touch_inflight(tmp_path, monkeypatch):
    db = _setup_covs(monkeypatch, tmp_path)
    import aiosqlite
    from py import get_setting as gs
    asyncio.run(gs.touch_inflight("bot:feishu:u1#inflight"))
    now = time.time()
    left = [(p, peer) for p, peer, _n in asyncio.run(gs.list_stale_inflight(now - 60))]
    assert ("feishu", "u1") not in left  # 刷新后不再算遗留（xmpp 坏行仍剩=与本测无关）

    async def _row():
        async with aiosqlite.connect(db) as d:
            cur = await d.execute(
                "SELECT updated_at FROM conversation_rows WHERE conv_id=?",
                ("bot:feishu:u1#inflight",))
            return (await cur.fetchone())[0]
    assert asyncio.run(_row()) > time.time() - 5


# ---------------- B线：通知 ----------------

def test_build_restart_notice():
    from py.xmpp_client import build_restart_notice
    t5 = build_restart_notice(5)
    assert "重启打断" in t5 and "5 步" in t5
    t0 = build_restart_notice(0)
    assert "重启打断" in t0 and "步" not in t0


def _clean_notified():
    from py import chat_endpoint_helpers as ceh
    ceh._STALE_NOTIFIED.clear()


def test_soft_note_injects_once(tmp_path, monkeypatch):
    _setup_covs(monkeypatch, tmp_path)
    _clean_notified()
    from py import chat_endpoint_helpers as ceh
    from py import prompt_builders as pb
    monkeypatch.setattr(pb, "_srv_settings", lambda: {"systemSettings": {}})
    request = SimpleNamespace(is_app_bot=True, platform="feishu", peer_id="u1",
                              messages=[{"role": "system", "content": "S"},
                                        {"role": "user", "content": "继续"}])
    asyncio.run(ceh.note_restart_leftover(request))
    joined = json.dumps(request.messages, ensure_ascii=False)
    assert "重启遗留" in joined
    before = len(request.messages)
    asyncio.run(ceh.note_restart_leftover(request))  # 消耗式：第二轮不再注入
    assert len(request.messages) == before
    ceh._STALE_NOTIFIED.clear()


def test_soft_note_skips_xmpp_and_plain(tmp_path, monkeypatch):
    _setup_covs(monkeypatch, tmp_path)
    _clean_notified()
    from py import chat_endpoint_helpers as ceh
    x = SimpleNamespace(is_app_bot=True, platform="xmpp", peer_id="a:b@x",
                        messages=[{"role": "user", "content": "q"}])
    asyncio.run(ceh.note_restart_leftover(x))
    assert "重启遗留" not in json.dumps(x.messages, ensure_ascii=False)
    w = SimpleNamespace(is_app_bot=False, platform="feishu", peer_id="u1",
                        messages=[{"role": "user", "content": "q"}])
    asyncio.run(ceh.note_restart_leftover(w))
    assert "重启遗留" not in json.dumps(w.messages, ensure_ascii=False)
    # 无遗留的 peer（discord ok1 行 updated_at 未来）不注入
    d = SimpleNamespace(is_app_bot=True, platform="discord", peer_id="ok1",
                        messages=[{"role": "user", "content": "q"}])
    asyncio.run(ceh.note_restart_leftover(d))
    assert "重启遗留" not in json.dumps(d.messages, ensure_ascii=False)
    ceh._STALE_NOTIFIED.clear()


def test_wiring_pins():
    s = _src("server.py")
    assert "await _ceh.note_restart_leftover(request)" in s
    x = _src("py/xmpp_client.py")
    assert "create_task(self._notify_restart_leftover())" in x
    assert "touch_inflight" in x and "PROCESS_START_TS" in x
    g = _src("py/get_setting.py")
    assert "PROCESS_START_TS = time.time()" in g
