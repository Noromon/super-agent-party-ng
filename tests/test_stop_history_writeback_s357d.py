# -*- coding: utf-8 -*-
"""S357d：/stop 插话事件回写 peer 会话史。

事故语义：/stop 与被打断轮在 peer 会话记忆里零痕迹——下一轮模型把
被掐断的半截输出当成自己已答完。修复=handle_im_stop 返回 (reply, trace)，
确有实际动作且 systemSettings.stopTraceWriteback（默认开）时给出
user:/stop + assistant:实际回执 成对痕迹，由 11 处 bot stop 分支写回
本平台会话记忆（xmpp 同步落库）。
"""
import asyncio
import os
import re
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s357dg"))

from py import stream_stop  # noqa: E402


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


def _switch_on(monkeypatch, value=True):
    async def _enabled():
        return value

    monkeypatch.setattr(stream_stop, "stop_trace_enabled", _enabled)


# ---------------- trace 形态 ----------------

def test_trace_pair_shape():
    tr = stream_stop.build_stop_trace("已停止正在进行的生成。")
    assert isinstance(tr, list) and len(tr) == 2
    assert tr[0] == {"role": "user", "content": "/stop"}
    assert tr[1]["role"] == "assistant"
    assert tr[1]["content"] == "已停止正在进行的生成。"


def test_trace_returned_on_action_and_matches_reply(monkeypatch):
    _fake_stops(monkeypatch, auth=True, ledger=False, pending=2)
    _switch_on(monkeypatch)
    reply, trace = asyncio.run(stream_stop.handle_im_stop("xmpp", "u@x"))
    assert "已停止正在进行的生成" in reply and "已作废 2 个待审批" in reply
    assert trace is not None and trace[1]["content"] == reply


def test_noop_returns_no_trace(monkeypatch):
    from py import shortcut_commands
    _fake_stops(monkeypatch, auth=False, ledger=False)
    _switch_on(monkeypatch)
    reply, trace = asyncio.run(stream_stop.handle_im_stop("xmpp", "ghost@x"))
    assert reply == shortcut_commands.STOP_NONE_ZH
    # 诚实语义：无实际动作=无中断事实，不留痕迹
    assert trace is None


def test_switch_off_keeps_reply_drops_trace(monkeypatch):
    _fake_stops(monkeypatch, auth=True, ledger=False)
    _switch_on(monkeypatch, value=False)
    reply, trace = asyncio.run(stream_stop.handle_im_stop("xmpp", "u@x"))
    assert "已停止正在进行的生成" in reply
    assert trace is None


# ---------------- 开关判定 ----------------

def test_switch_reads_system_settings(monkeypatch):
    import py.get_setting as gs

    def _mk(payload=None, boom=False):
        async def _load(*a, **k):
            if boom:
                raise RuntimeError("db down")
            return payload

        monkeypatch.setattr(gs, "load_settings", _load)

    _mk({})
    assert asyncio.run(stream_stop.stop_trace_enabled()) is True
    _mk({"systemSettings": {"stopTraceWriteback": False}})
    assert asyncio.run(stream_stop.stop_trace_enabled()) is False
    _mk({"systemSettings": {"stopTraceWriteback": True}})
    assert asyncio.run(stream_stop.stop_trace_enabled()) is True
    _mk(boom=True)
    assert asyncio.run(stream_stop.stop_trace_enabled()) is True


# ---------------- 11 处接线静态钉 ----------------

WIRING = [
    ("dingtalk_bot_manager.py", '"dingtalk"', "self.memoryList.setdefault(cid, []).extend(_trace)"),
    ("discord_bot_manager.py", '"discord"', "self.memory.setdefault(cid, []).extend(_trace)"),
    ("feishu_bot_manager.py", '"feishu"', "self.memoryList.setdefault(chat_id, []).extend(_trace)"),
    ("qq_bot_manager.py", '"qq"', "self.memoryList.setdefault(c_id, []).extend(_trace)"),
    ("qq_bot_manager.py", '"qq"', "self.memoryList.setdefault(g_id, []).extend(_trace)"),
    ("slack_bot_manager.py", '"slack"', "self.memory.setdefault(cid, []).extend(_trace)"),
    ("telegram_client.py", '"telegram"', "self.memoryList.setdefault(chat_id, []).extend(_trace)"),
    ("wechat_bot_manager.py", '"wechat"', "self.memoryList.setdefault(chat_id, []).extend(_trace)"),
    ("wecom_bot_manager.py", '"wecom"', "self.memoryList.setdefault(chat_id, []).extend(_trace)"),
    ("xmpp_client.py", '"xmpp"', "self.memoryList.setdefault(frm, []).extend(_trace)"),
]


def _src(fname):
    with open(os.path.join(_ROOT, "py", fname), encoding="utf-8") as fh:
        return fh.read()


def test_all_platform_branches_write_back():
    for fname, plat, ext in WIRING:
        src = _src(fname)
        assert f"_rep, _trace = await stream_stop.handle_im_stop({plat}" in src, (fname, plat)
        assert ext in src, (fname, ext)


def test_xmpp_trace_persisted():
    # xmpp 与 reset 分支同一持久化契约：写回后落库（允许中间夹注释行）
    src = _src("xmpp_client.py")
    m = re.search(r"extend\(_trace\)\n(?:\s*#[^\n]*\n)*\s*await self\._persist_conv\(frm\)", src)
    assert m, "xmpp stop trace 必须紧随 _persist_conv 落库"


def test_handle_im_stop_signature_is_tuple():
    import inspect
    src = inspect.getsource(stream_stop.handle_im_stop)
    assert "return _none_text, None" in src
    assert "return reply, trace" in src
