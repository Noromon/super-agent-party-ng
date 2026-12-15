# S389：IM 流终结未消费插话自动补发新轮（用户拍板：不静默丢弃）
import asyncio
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s389"))

from py import interject  # noqa: E402


@pytest.fixture(autouse=True)
def _clean():
    interject._STREAM_IM.clear()
    interject._REFIRE.clear()
    yield
    interject._STREAM_IM.clear()
    interject._REFIRE.clear()


def test_register_stream_records_reverse_map():
    class R:
        is_app_bot, platform, peer_id = True, "xmpp", "a@b"
    entry = {}
    interject.register_stream(R(), "sid1", entry)
    assert interject._STREAM_IM.get("sid1") == ("xmpp", "a@b")


def test_web_stream_not_registered():
    class R:
        is_app_bot, platform, peer_id = False, "", ""
    interject.register_stream(R(), "sid2", {})
    assert "sid2" not in interject._STREAM_IM


async def _test_natural_end_refires():
    got = []

    async def fn(peer, texts):
        got.append((peer, texts))

    interject.register_refire("xmpp", fn)
    interject._STREAM_IM["s3"] = ("xmpp", "u@x")
    entry = {"_interjections": ["m1", "m2"], "done": True}
    assert interject.schedule_im_refire("s3", entry) == 2
    assert entry["_interjections"] == []
    assert "s3" not in interject._STREAM_IM
    await asyncio.sleep(0.05)
    assert got == [("u@x", ["m1", "m2"])]

def test_natural_end_refires():
    asyncio.run(_test_natural_end_refires())



async def _test_cancelled_stream_discards():
    got = []

    async def fn(peer, texts):
        got.append(texts)

    interject.register_refire("xmpp", fn)
    interject._STREAM_IM["s4"] = ("xmpp", "u@x")
    entry = {"_interjections": ["m1"], "done": True, "cancelled": True}
    assert interject.schedule_im_refire("s4", entry) == 0
    await asyncio.sleep(0.02)
    assert got == []

def test_cancelled_stream_discards():
    asyncio.run(_test_cancelled_stream_discards())



async def _test_unregistered_platform_discards():
    interject._STREAM_IM["s5"] = ("other", "u")
    entry = {"_interjections": ["m1"], "done": True}
    assert interject.schedule_im_refire("s5", entry) == 0
    await asyncio.sleep(0.02)

def test_unregistered_platform_discards():
    asyncio.run(_test_unregistered_platform_discards())



def test_empty_queue_noop():
    interject._STREAM_IM["s6"] = ("xmpp", "u")
    assert interject.schedule_im_refire("s6", {"_interjections": []}) == 0


def test_refire_outside_loop_discards_quietly():
    interject._STREAM_IM["s7"] = ("xmpp", "u")
    entry = {"_interjections": ["m1"], "done": True}
    # 无运行中事件循环：create_task RuntimeError → 0，不抛出
    assert interject.schedule_im_refire("s7", entry) == 0


async def _test_refire_exception_swallowed():
    async def boom(peer, texts):
        raise RuntimeError("engine down")

    interject.register_refire("xmpp", boom)
    interject._STREAM_IM["s8"] = ("xmpp", "u")
    assert interject.schedule_im_refire("s8", {"_interjections": ["m1"], "done": True}) == 1
    await asyncio.sleep(0.05)  # 异常在任务内吞掉，不外泄

def test_refire_exception_swallowed():
    asyncio.run(_test_refire_exception_swallowed())



def test_unregister_guards_new_owner():
    async def f1(peer, texts):
        pass

    async def f2(peer, texts):
        pass

    interject.register_refire("xmpp", f1)
    interject.register_refire("xmpp", f2)  # 覆盖=新实例接管
    interject.unregister_refire("xmpp", f1)  # 旧实例退出不得摘新
    assert interject._REFIRE["xmpp"] is f2
    interject.unregister_refire("xmpp", f2)
    assert "xmpp" not in interject._REFIRE


def test_wired_in_producer_finally():
    src = open(os.path.join(_ROOT, "py", "stream_relay.py"), encoding="utf-8").read()
    fin = src.index("def _stream_producer_wrapper")
    body = src[fin:src.index("async def _stream_consumer_generator")]
    assert "schedule_im_refire(stream_id, entry)" in body
    assert body.index("schedule_im_refire") < body.index("_cleanup_stream")


def test_xmpp_channel_registered():
    src = open(os.path.join(_ROOT, "py", "xmpp_client.py"), encoding="utf-8").read()
    assert 'register_refire("xmpp", self._refire_interjections)' in src
    assert 'unregister_refire("xmpp", self._refire_interjections)' in src
    assert "await self._on_bot_loop(lambda: self._process_llm(peer, text, []))" in src


async def _test_refire_merges_and_delegates():
    from py.xmpp_client import XmppClient
    seen = {}

    class Fake:
        def _on_bot_loop(self, factory):
            seen["bridged"] = True
            return factory()

        async def _process_llm(self, peer, text, extra):
            seen["args"] = (peer, text, extra)

    await XmppClient._refire_interjections(Fake(), "a@b", ["one", "", "two"])
    assert seen["bridged"] is True
    assert seen["args"] == ("a@b", "one\ntwo", [])

def test_refire_merges_and_delegates():
    asyncio.run(_test_refire_merges_and_delegates())

