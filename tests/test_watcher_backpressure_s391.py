# S391：观察链止损（上限兜底/流式断连/关闭撤销/TTL/背压）
import asyncio
import os
import sys
import time

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s391"))

from py import engine_gate  # noqa: E402
from py import screen_speak  # noqa: E402
from py.screen_watcher import ScreenWatcher  # noqa: E402


@pytest.fixture()
def w():
    w = ScreenWatcher()
    for attr in ("_vlm", "_grab", "_cancel_speak_tasks"):
        w.__dict__.pop(attr, None)  # 清除其他测试在单例上泄漏的实例属性遮蔽
    w.config = {}
    w._cooldown_until = 0.0
    w._enabled_last_on = False
    for t in list(w._speak_tasks):
        t.cancel()
    w._speak_tasks.clear()
    yield w
    for t in list(w._speak_tasks):
        t.cancel()
    w._speak_tasks.clear()


# ---------- C: 关闭连带撤销 ----------

async def _a_test_disable_edge_cancels_inflight(w):
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(30)

    w._enabled_last_on = True
    t = asyncio.create_task(slow())
    w._speak_tasks.add(t)
    t.add_done_callback(w._speak_tasks.discard)
    await started.wait()
    w.update_config({"enabled": False})
    await asyncio.sleep(0.02)
    assert t.cancelled() or t.done()
    assert not w._speak_tasks


def test_no_edge_no_cancel(w, monkeypatch):
    called = []
    w._enabled_last_on = False
    monkeypatch.setattr(w, "_cancel_speak_tasks", lambda reason: called.append(reason), raising=False)
    w.update_config({"enabled": False})
    assert called == []


# ---------- C: TTL 丢帧 ----------

async def _a_test_stale_event_not_spoken(w, monkeypatch, caplog):
    w.config = {"speak": {"enabled": True}, "speakMaxAgeSeconds": 90}
    monkeypatch.setattr(screen_speak, "load_state",
                        lambda: (_ for _ in ()).throw(AssertionError("不应进入发言闸门")))
    ev = {"ts": time.time(), "took_s": 200, "importance": 5, "summary": "打团"}
    with caplog.at_level("INFO"):
        await w._maybe_speak(ev, None, None, "single")
    assert "画面过期" in caplog.text


async def _a_test_fresh_event_passes_ttl(w, monkeypatch):
    w.config = {"speak": {"enabled": True}}
    entered = {"gate": False}

    def boom_state():
        entered["gate"] = True
        raise AssertionError("sentinel")

    monkeypatch.setattr(screen_speak, "load_state", boom_state)
    ev = {"ts": time.time(), "took_s": 10, "importance": 5, "summary": "打团"}
    await w._maybe_speak(ev, None, None, "single")  # 异常被内部吞
    assert entered["gate"] is True  # 新鲜帧进入发言闸门（TTL 放行）


# ---------- C: 在途任务登记 ----------

async def _a_test_speak_task_registered_and_discarded(w, monkeypatch):
    import py.behavior_engine as be
    w.config = {"speak": {"enabled": True}}

    ok = asyncio.Event()

    async def handler(chat_id, item):
        await ok.wait()

    monkeypatch.setattr(screen_speak, "load_state", lambda: {})
    monkeypatch.setattr(screen_speak, "should_speak", lambda *a: (True, "go"))
    monkeypatch.setattr(screen_speak, "target_platforms", lambda *a: ["island"])
    monkeypatch.setattr(screen_speak, "build_behavior_item",
                        lambda ev, multi_frames=False: type("I", (), {})())
    monkeypatch.setattr(screen_speak, "record_sent", lambda *a: None)
    monkeypatch.setattr(screen_speak, "save_state", lambda *a: None)
    monkeypatch.setattr(be.global_behavior_engine, "handlers", {"island": handler}, raising=False)
    ev = {"ts": time.time(), "took_s": 1, "importance": 5, "summary": "x"}
    await w._maybe_speak(ev, None, None, "single")
    assert len(w._speak_tasks) == 1
    ok.set()
    await asyncio.sleep(0.05)
    assert not w._speak_tasks


# ---------- D: 背压判据 ----------

def test_engine_slot_busy(w):
    ek = "http://127.0.0.1:8080/v1"
    assert ScreenWatcher._engine_slot_busy(ek) is False
    st = engine_gate._slot_state(ek)
    st["held"].add("tok")
    try:
        assert ScreenWatcher._engine_slot_busy(ek + "/") is True  # rstrip 归一
    finally:
        st["held"].discard("tok")
    assert ScreenWatcher._engine_slot_busy(ek) is False


def test_backpressure_wired_before_vlm():
    src = open(os.path.join(_ROOT, "py", "screen_watcher.py"), encoding="utf-8").read()
    bp = src.index("背压：引擎忙")
    assert src.index("self._last_hash, self._last_rgb = h, cur_rgb") > bp
    assert src.index("await self._vlm(") > bp
    assert "_speak_tasks) >= 2" in src


# ---------- A+B: _vlm 上限+流式 ----------

class _FakeStreamResp:
    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self._chunks:
            yield c

    async def close(self):
        self.closed = True


def _delta(text):
    class D:
        pass

    d = D()
    d.choices = [type("C", (), {"delta": type("DL", (), {"content": text})()})()]
    return d


async def _a_test_vlm_streams_and_caps_tokens(w, monkeypatch):
    import openai

    captured = {}

    class FakeCompletions:
        async def create(self, **kw):
            captured.update(kw)
            return _FakeStreamResp([_delta('{"a":'), _delta("1}")])

    class FakeClient:
        def __init__(self, *a, **k):
            self.chat = type("Ch", (), {"completions": FakeCompletions()})()

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    out = await w._vlm({"base_url": "http://x/v1", "model": "m"}, "data:,")
    assert out == '{"a":1}'
    assert captured.get("stream") is True
    assert captured.get("max_tokens") == 8192  # S392: vision 未配置 → 单键兜底
    out2 = await w._vlm({"base_url": "http://x/v1", "model": "m", "max_tokens": 999}, "data:,")
    assert captured.get("max_tokens") == 999  # 配置优先
    assert out2 == '{"a":1}'


# ---------- B: island 流式 ----------

async def _a_test_island_generate_streams(monkeypatch):
    import openai
    import py.island_channel as ic

    captured = {}
    closed = {"v": False}

    class FakeS(_FakeStreamResp):
        async def close(self):
            closed["v"] = True

    class FakeCompletions:
        async def create(self, **kw):
            captured.update(kw)
            return FakeS([_delta("你好"), _delta("主人")])

    class FakeClient:
        def __init__(self, *a, **k):
            self.chat = type("Ch", (), {"completions": FakeCompletions()})()

    async def _ls():
        return {"model": "m"}

    monkeypatch.setattr(openai, "AsyncOpenAI", FakeClient)
    monkeypatch.setattr("py.get_setting.load_settings", _ls)

    class Item:
        tools_override = lambda self: {}  # noqa: E731

        class action:
            prompt = "点评一下"

    out = await ic._generate(Item())
    assert out == "你好主人"
    assert captured.get("stream") is True
    assert closed["v"] is True


# ---------- 源码钉：diary 流式 + 全局兜底 + E 键名 ----------

def test_diary_stream_pin():
    src = open(os.path.join(_ROOT, "py", "diary_chat_integration.py"), encoding="utf-8").read()
    assert '"stream": True' in src
    assert "aiter_lines" in src


def test_global_max_tokens_floor_pin():
    for rel in ("py/stream_gen_helpers.py", "py/complete_engine.py"):
        src = open(os.path.join(_ROOT, rel), encoding="utf-8").read()
        assert "_eff_main.get('max_tokens') or 8192" in src


def test_desktop_shot_key_fixed():
    src = open(os.path.join(_ROOT, "py", "desktop_shot.py"), encoding="utf-8").read()
    assert '"screenWatchSettings"' in src
    assert "screenWatcherSettings" not in src


def test_disable_edge_cancels_inflight(w):
    asyncio.run(_a_test_disable_edge_cancels_inflight(w))


def test_stale_event_not_spoken(w, monkeypatch, caplog):
    asyncio.run(_a_test_stale_event_not_spoken(w, monkeypatch, caplog))


def test_fresh_event_passes_ttl(w, monkeypatch):
    asyncio.run(_a_test_fresh_event_passes_ttl(w, monkeypatch))


def test_speak_task_registered_and_discarded(w, monkeypatch):
    asyncio.run(_a_test_speak_task_registered_and_discarded(w, monkeypatch))


def test_vlm_streams_and_caps_tokens(w, monkeypatch):
    asyncio.run(_a_test_vlm_streams_and_caps_tokens(w, monkeypatch))


def test_island_generate_streams(monkeypatch):
    asyncio.run(_a_test_island_generate_streams(monkeypatch))
