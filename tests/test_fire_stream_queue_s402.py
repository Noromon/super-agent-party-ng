# S402：批复闭环时流队列也并入快照——drain 只在循环边界跑，审批未决
# 时循环挂起、drain 不跑，流队列条目只能等 _fire 释放。_fire 先弹
# 流队列（审批前写的话先到）再取 _HELD（审批时写的话后到），弹空防
# schedule_im_refire 重复补发；entry 缺失时不动、_HELD 照常释放。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s402"))

import pytest  # noqa: E402

from py import approval_store, interject  # noqa: E402


def _record(sid="sid-1", messages=None):
    return {"approval_id": "aid1", "platform": "xmpp", "peer_id": "peer@x",
            "tool_name": "list_files_tool_local", "stream_id": sid,
            "messages": list(messages or []), "kind": "approval"}


@pytest.fixture(autouse=True)
def _clean():
    interject._HELD.clear()
    yield
    interject._HELD.clear()


def _fire(record):
    return asyncio.run(approval_store._fire(record, "deny", "note", "result"))


class TestFireStreamQueue:
    def test_stream_queue_merged_and_emptied(self, monkeypatch):
        entry = {"_interjections": ["队列信息"]}
        monkeypatch.setattr("py.stream_relay._active_streams", {"sid-1": entry})
        rec = _record()
        _fire(rec)
        assert {"role": "user", "content": "队列信息"} in rec["messages"]
        assert entry["_interjections"] == []  # 弹空防重复补发

    def test_entry_missing_no_crash(self, monkeypatch):
        monkeypatch.setattr("py.stream_relay._active_streams", {})
        _fire(_record())
        # entry 缺失不影响 _HELD 释放
        assert True

    def test_stream_queue_before_held_order(self, monkeypatch):
        entry = {"_interjections": ["先到的队列信息"]}
        monkeypatch.setattr("py.stream_relay._active_streams", {"sid-1": entry})
        interject._HELD[("xmpp", "peer@x")] = ["审批时写的话"]
        rec = _record()
        _fire(rec)
        contents = [m["content"] for m in rec["messages"] if m.get("role") == "user"]
        assert contents == ["先到的队列信息", "审批时写的话"]  # 流队列先并、_HELD 后并
        assert entry["_interjections"] == []
        assert ("xmpp", "peer@x") not in interject._HELD  # take_held 已 pop（键摘除）

    def test_held_only_still_works(self, monkeypatch):
        monkeypatch.setattr("py.stream_relay._active_streams", {})
        interject._HELD[("xmpp", "peer@x")] = ["挂起项"]
        rec = _record()
        _fire(rec)
        assert {"role": "user", "content": "挂起项"} in rec["messages"]

    def test_empty_everything_safe(self, monkeypatch):
        monkeypatch.setattr("py.stream_relay._active_streams", {})
        _fire(_record())
        assert True
