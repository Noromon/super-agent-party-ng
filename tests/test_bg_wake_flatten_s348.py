# -*- coding: utf-8 -*-
"""S348：bg 唤醒轮展平——工具链连续性 + 真实重量进入口测重 + 防双记账。

根因（凌晨审计）：_bg_wake 直传 memoryList 原始条目，backend_content 链
被模型消息校验丢弃→唤醒轮只见纯文本（模型重复试探状态，LoopGuard 熔断），
且 memoryList 真实重量从不被入口管线测重（222k 自动压缩盲区：整夜马拉松
无人测无人压，晨间首句一次性付 260k/7min L2）。
覆盖：展平装配（链进请求+persist=False）、双记账风险实证（单元）、
_resume_llm persist 双分支行为、源钉。
"""
import asyncio
import io
import sys
import types
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

XMPP = io.open(_ROOT / "py" / "xmpp_client.py", encoding="utf-8-sig").read()

_CHAIN = [
    {"role": "assistant", "content": "",
     "tool_calls": [{"id": "t1", "type": "function",
                     "function": {"name": "shell", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "t1", "content": "OUT-1"},
]


def _entry_with_chain():
    return {"role": "assistant", "content": "步骤完成", "backend_content": _CHAIN}


def _bare_xmpp():
    from py.xmpp_client import XmppClient
    return object.__new__(XmppClient)


class TestBgWakeFlattenAssembly:
    def test_wake_snapshot_contains_chain_pairs(self):
        xm = _bare_xmpp()
        xm.memoryList = {"a@b": [_entry_with_chain()]}
        got = {}

        async def fake_resume(jid, snapshot, result, inject_tail="", **kw):
            got["snapshot"] = snapshot
            got["kw"] = kw

        xm._resume_llm = fake_resume
        ok = asyncio.run(xm._bg_wake({"id": "bg-1", "peer_id": "a@b"}, "W"))
        assert ok is True
        tools = [m for m in got["snapshot"] if m.get("role") == "tool"]
        assert tools and tools[0]["tool_call_id"] == "t1"  # S348：链进唤醒轮请求
        assert got["kw"].get("persist_snapshot_pairs") is False

    def test_plain_entries_flatten_strips_local_fields(self):
        xm = _bare_xmpp()
        xm.memoryList = {"a@b": [{"role": "user", "content": "嗨", "local_junk": 1}]}
        got = []

        async def fake_resume(jid, snapshot, result, inject_tail="", **kw):
            got.append(snapshot)

        xm._resume_llm = fake_resume
        asyncio.run(xm._bg_wake({"id": "bg-1", "peer_id": "a@b"}, "W"))
        assert got[0] == [{"role": "user", "content": "嗨"}]  # 与普通消息路径同装配


class TestDoubleLedgerProof:
    def test_raw_pairs_empty_flattened_keeps(self):
        from py import im_chain
        entries = [_entry_with_chain()]
        # 原行为实证：原始条目提对落空（唤醒轮收尾链丢失的另一半根因）
        assert im_chain.pairs_from_snapshot(entries) == []
        # 双记账风险实证：展平视图可提对——但这些对已在库条目 backend_content
        # 中，再提挂账=同一链双份重放，故唤醒轮必须 persist_snapshot_pairs=False
        flat = im_chain.flatten_memory(entries)
        assert len(im_chain.pairs_from_snapshot(flat)) == 2


def _stub(memory_list):
    async def fake_stream(chat_jid, messages):
        return {"out_buffer": "", "assistant_text": "收尾",
                "chain": [{"role": "tool", "tool_call_id": "t9", "content": "NEW"}],
                "compact_evt": None}

    async def _noop(*a, **k):
        return None

    return types.SimpleNamespace(
        asyncToolsID={}, fileLinks={}, memoryList=memory_list,
        _approval_queue={}, memoryLimit=0,
        _agent_stream_to_peer=fake_stream, _send_text=_noop,
        _persist_conv=_noop, _clear_inflight=_noop,
        _send_local_images=_noop, _apply_compact_writeback=_noop)


class TestResumeLlmPersistGuard:
    def test_wake_mode_entry_only_new_chain(self):
        from py import im_chain
        from py.xmpp_client import XmppClient
        mem = {"p@x": [_entry_with_chain()]}
        fake = _stub(mem)
        flat = im_chain.flatten_memory(mem["p@x"])
        asyncio.run(XmppClient._resume_llm(fake, "p@x", flat, "",
                                           inject_tail="W",
                                           persist_snapshot_pairs=False))
        entry = mem["p@x"][-1]
        assert entry["content"] == "收尾"
        assert entry["backend_content"] == [
            {"role": "tool", "tool_call_id": "t9", "content": "NEW"}]  # 只本轮新链

    def test_approval_mode_keeps_snapshot_pairs(self):
        from py.xmpp_client import XmppClient
        mem = {"p@x": []}
        fake = _stub(mem)
        snap = [_CHAIN[0], _CHAIN[1]]  # 服务端视图快照：链对未落库须提账
        asyncio.run(XmppClient._resume_llm(fake, "p@x", snap, "已批准"))
        entry = mem["p@x"][-1]
        assert len(entry["backend_content"]) == 3  # 快照 2 对 + 本轮新对


class TestSourcePins:
    def test_bg_wake_flatten_and_flag(self):
        start = XMPP.index("async def _bg_wake")
        body = XMPP[start:XMPP.index("async def ", start + 10)]
        assert "im_chain.flatten_memory" in body
        assert "persist_snapshot_pairs=False" in body

    def test_resume_llm_signature_and_guard(self):
        body = XMPP[XMPP.index("async def _resume_llm"):]
        assert "persist_snapshot_pairs: bool = True" in body
        assert "if persist_snapshot_pairs else []" in body
