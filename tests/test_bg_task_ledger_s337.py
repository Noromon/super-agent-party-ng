# -*- coding: utf-8 -*-
"""S337：后台移交台账——票据生命周期/四触发/唤醒分发/取消语义/命令接线/唤醒注入保尾。

全部 fake 时钟与 fake 进程面（_pid_alive/_pm_find monkeypatch），不碰真实 OS。
"""
import asyncio
import io
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import bg_task_ledger as ledger  # noqa: E402
from py import shortcut_commands as sc  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    ledger._TICKETS.clear()
    ledger._pm_exit_queue.clear()
    ledger._RECENT_CLOSED.clear()
    monkeypatch.setattr(ledger, "_save", lambda: None)
    monkeypatch.setattr(ledger, "_emit", lambda kind, t, msg: None)

    async def _hb0():
        return 0

    monkeypatch.setattr(ledger, "_heartbeat_minutes", _hb0)
    yield
    ledger._TICKETS.clear()
    ledger._RECENT_CLOSED.clear()


def _mk(**kw):
    kw.setdefault("platform", "testplat")
    kw.setdefault("peer_id", "peerX")
    kw.setdefault("conv", "im:testplat:peerX")
    kw.setdefault("label", "抓数据")
    kw.setdefault("wake_after_seconds", 7200)  # 默认挂远定时满足"至少一条件"，各用例自行覆盖
    r = asyncio.run(ledger.create_ticket(**kw))
    assert r[0] is not None, r[1]
    return r[0]


# ---------------- 生命周期 ----------------

def test_create_requires_label_conv():
    t, msg = asyncio.run(ledger.create_ticket("p", "x", "", ""))
    assert t is None and "必填" in msg


def test_create_needs_one_condition():
    t, msg = asyncio.run(ledger.create_ticket("p", "x", "conv1", "l"))
    assert t is None and "唤醒条件" in msg


def test_create_and_list_and_close():
    t = _mk(conv="c1")
    assert ledger.list_tickets(conv="c1") and ledger.list_tickets(conv="c2") == []
    ok, msg = ledger.close_ticket(t["id"])
    assert ok and "已注销" in msg
    assert ledger.list_tickets() == []


def test_create_rejects_bad_pid():
    t, msg = asyncio.run(ledger.create_ticket("p", "x", "c1", "l", os_pids=["abc"]))
    assert t is None and "整数" in msg


def test_per_conv_ticket_cap():
    for i in range(ledger.MAX_TICKETS_PER_CONV):
        _mk(conv="cap", label="t%d" % i, wake_after_seconds=600)
    t, msg = asyncio.run(ledger.create_ticket("p", "x", "cap", "over", wake_after_seconds=600))
    assert t is None and "上限" in msg


# ---------------- 唤醒与分发 ----------------

def test_wake_dispatch_and_wake_text():
    got = []

    async def handler(tick, wake_text):
        got.append((tick["id"], wake_text))
        return True

    ledger.register_wake_handler("testplat", handler)
    try:
        t = _mk(note="断点在C线")
        out = asyncio.run(ledger.wake_ticket(t["id"], manual=True))
        assert "已唤醒" in out and got and t["id"] == got[0][0]
        assert "抓数据" in got[0][1] and "断点在C线" in got[0][1]
        # 手动唤醒不进处理窗口（block_until 仅自动路径设置）
        assert t.get("block_until", 0) == 0
        # 连点冷却（MIN_MANUAL_GAP）
        out2 = asyncio.run(ledger.wake_ticket(t["id"], manual=True))
        assert "冷却" in out2
    finally:
        ledger._WAKE_HANDLERS.pop("testplat", None)


def test_wake_missing_ticket():
    assert "未找到" in asyncio.run(ledger.wake_ticket("bg-nope", manual=True))


def test_auto_wake_sets_block_window():
    called = []

    async def handler(tick, wake_text):
        called.append(1)
        return True

    ledger.register_wake_handler("testplat", handler)
    try:
        t = _mk(repeat_wake_minutes=1)
        t["next_heartbeat_at"] = time.time() - 1
        asyncio.run(ledger._tick())
        assert called and t["block_until"] > time.time()
        # 处理窗口内自动唤醒不叠加：evaluate 仍触发，fire 由 _tick 层拦截
        t2 = _mk(repeat_wake_minutes=1)
        t2["next_heartbeat_at"] = time.time() - 1
        t2["block_until"] = time.time() + 300
        r = asyncio.run(ledger._evaluate(t2))
        assert r and r[0] == "周期心跳"
        fired2 = len(called)
        t2["next_heartbeat_at"] = time.time() - 1
        t2["block_until"] = time.time() + 300
        asyncio.run(ledger._tick())
        assert len(called) == fired2
    finally:
        ledger._WAKE_HANDLERS.pop("testplat", None)


# ---------------- 四触发 ----------------

def test_trigger_ttl_close():
    t = _mk(wake_after_seconds=999999)
    t["expires_at"] = time.time() - 1
    r = asyncio.run(ledger._evaluate(t))
    assert r and r[2] == "close" and "TTL" in r[0]


def test_trigger_process_exit(monkeypatch):
    monkeypatch.setattr(ledger, "_pid_alive", lambda p: False)
    monkeypatch.setattr(ledger, "_pm_find", lambda p: {"status": "exited(1)"})
    monkeypatch.setattr(ledger, "_tail_log", lambda ent, n=30: "final line")
    t = _mk(os_pids=[123456])
    r = asyncio.run(ledger._evaluate(t))
    assert r and r[0] == "进程退出" and "final line" in r[1] and r[2] == "close"


def test_trigger_exit_via_pm_queue(monkeypatch):
    # 框架内进程退出事件（on_process_exit 入队）即时可见，即便 PID 探测误报存活
    monkeypatch.setattr(ledger, "_pid_alive", lambda p: True)
    monkeypatch.setattr(ledger, "_pm_find", lambda p: None)
    t = _mk(os_pids=[999])
    ledger._pm_exit_queue.add(999)
    r = asyncio.run(ledger._evaluate(t))
    assert r and r[0] == "进程退出"


def test_trigger_idle_output_quiet(monkeypatch):
    fake = {"status": "running", "last_log_ts": time.time() - 300}
    monkeypatch.setattr(ledger, "_pm_find", lambda p: fake)
    monkeypatch.setattr(ledger, "_tail_log", lambda ent, n=15: "quiet tail")
    monkeypatch.setattr(ledger, "_pid_alive", lambda p: True)
    t = _mk(os_pids=[7], idle_seconds=60, on_exit=False)
    t["idle_reset_at"] = time.time() - 600  # 观察窗起点回溯（新票登记即起算属正确语义）
    r = asyncio.run(ledger._evaluate(t))
    assert r and r[0] == "输出空闲" and "quiet tail" in r[1] and r[2] == "keep"
    # 观察窗已重置：静默未过新窗不再报
    assert asyncio.run(ledger._evaluate(t)) is None


def test_trigger_scheduled(monkeypatch):
    t = _mk(wake_after_seconds=1)
    t["wake_at"] = time.time() - 1
    r = asyncio.run(ledger._evaluate(t))
    assert r and "定时" in r[0] and r[2] == "close"


def test_heartbeat_global_source_follows_setting(monkeypatch):
    async def hb3():
        return 3

    monkeypatch.setattr(ledger, "_heartbeat_minutes", hb3)
    t = _mk(label="心跳票")  # 未显式 repeat → hb_source=global
    assert t["hb_source"] == "global"
    assert abs(t["heartbeat_seconds"] - 180) < 2


def test_restart_takeover_wakes_once(monkeypatch):
    fired = []

    async def handler(tick, wake_text):
        fired.append(tick["id"])
        return True

    monkeypatch.setattr(ledger, "_pid_alive", lambda p: False)
    ledger.register_wake_handler("testplat", handler)
    try:
        t = _mk(os_pids=[555])
        t["restart_check_done"] = False
        asyncio.run(ledger._tick())
        assert fired == [t["id"]]
        assert t["id"] not in ledger._TICKETS  # on_exit=True 触发即销票
    finally:
        ledger._WAKE_HANDLERS.pop("testplat", None)


# ---------------- 取消语义 ----------------

def test_cancel_kills_and_closes(monkeypatch):
    killed = []
    monkeypatch.setattr(ledger, "_pid_alive", lambda p: True)
    monkeypatch.setattr(ledger, "_kill_tree", lambda p: killed.append(p) or "killed %s" % p)
    t = _mk(os_pids=[111, 222])
    ok, msg = asyncio.run(ledger.cancel_ticket(t["id"]))
    assert ok and killed == [111, 222] and "已取消" in msg
    assert t["id"] not in ledger._TICKETS


def test_cancel_missing():
    ok, msg = asyncio.run(ledger.cancel_ticket("bg-none"))
    assert not ok and "未找到" in msg


# ---------------- 命令面 ----------------

def test_parse_wake_bgstop_aliases():
    assert sc.parse_im_action("/wake") == "wake"
    assert sc.parse_im_action("/唤醒 x") == "wake"
    assert sc.parse_im_action("/bgstop") == "bgstop"
    assert sc.parse_im_action("/后台停止") == "bgstop"


def test_help_lists_bg_commands():
    zh = sc.build_help_text("zh")
    assert "/wake" in zh and "/bgstop" in zh
    en = sc.build_help_text("en")
    assert "/wake" in en and "/bgstop" in en


def test_handle_bg_command_empty(monkeypatch):
    out = asyncio.run(sc.handle_bg_command("/wake", "xmpp", "a@b", "zh"))
    assert "没有在途" in out


def test_handle_bg_command_wake_earliest_cancel_all(monkeypatch):
    calls = []

    async def fake_wake(tid, manual=False):
        calls.append(("wake", tid, manual))
        return "ok"

    async def fake_cancel(tid, by="user"):
        calls.append(("cancel", tid, by))
        return True, "ok"

    monkeypatch.setattr(ledger, "wake_ticket", fake_wake)
    monkeypatch.setattr(ledger, "cancel_ticket", fake_cancel)
    t1 = _mk(platform="xmpp", peer_id="a@b", conv="im:xmpp:a@b", label="old")
    t1["created_at"] = 100
    t2 = _mk(platform="xmpp", peer_id="a@b", conv="im:xmpp:a@b", label="new")
    t2["created_at"] = 200
    out = asyncio.run(sc.handle_bg_command("/wake", "xmpp", "a@b", "zh"))
    assert out == "ok" and calls == [("wake", t1["id"], True)]  # 只唤最早一张
    calls.clear()
    asyncio.run(sc.handle_bg_command("/bgstop", "xmpp", "a@b", "zh"))
    assert {c[1] for c in calls} == {t1["id"], t2["id"]}  # 取消全部


# ---------------- 接线钉（与 S338 同构：9 平台 + qq 双入口） ----------------

def test_bg_commands_wired_all_im_entries():
    managers = [
        "py/dingtalk_bot_manager.py", "py/discord_bot_manager.py", "py/feishu_bot_manager.py",
        "py/qq_bot_manager.py", "py/slack_bot_manager.py", "py/telegram_client.py",
        "py/wechat_bot_manager.py", "py/wecom_bot_manager.py", "py/xmpp_client.py",
    ]
    total = 0
    for m in managers:
        s = io.open(_ROOT / m, encoding="utf-8-sig").read()
        n = s.count('_act in ("wake", "bgstop")')
        assert n >= 1, m
        assert "handle_bg_command" in s, m
        total += n
    assert total == 10


# ---------------- 唤醒注入身份=system 的链路保尾 ----------------

def test_l1_prune_keeps_wake_system():
    from py import context_manager as cm
    msgs = [
        {"role": "system", "content": "角色prompt"},
        {"role": "user", "content": "开工"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "O" * 9000},
        {"role": "user", "content": "继续"},
        {"role": "system", "content": "[后台移交唤醒] 票据 bg-x｜任务：抓数据"},
    ]
    new, _n = cm.prune_tool_results(msgs, keep_recent_tools=1, tool_output_budget=10)
    assert new[-1]["role"] == "system" and "后台移交唤醒" in new[-1]["content"]


def test_l2_compact_keeps_wake_system():
    from py import context_manager as cm

    class _M:
        content = "SUMMARY-OK"

    class _Msg:
        message = _M()

    class _Resp:
        choices = [_Msg()]

    class _CC:
        async def create(self, **kw):
            return _Resp()

    class _Chat:
        completions = _CC()

    class _Client:
        chat = _Chat()

    msgs = [{"role": "system", "content": "角色prompt"}]
    for i in range(10):
        msgs.append({"role": "user", "content": "u%d" % i})
        msgs.append({"role": "assistant", "content": "a%d" % i})
    msgs.append({"role": "system", "content": "[后台移交唤醒] 票据 bg-x"})
    out = asyncio.run(cm.compact_messages(_Client(), "m", msgs))
    assert out is not None
    tail = out["messages"][-1]
    assert tail["role"] == "system" and "后台移交唤醒" in tail["content"]  # 不被摘要吞掉


# ---------------- S341：重启后唤醒的懒加载对齐与热身 ----------------

def test_monitor_first_tick_warmup():
    assert ledger.WAKE_WARMUP_SECONDS >= 45
    src = io.open(_ROOT / "py" / "bg_task_ledger.py", encoding="utf-8-sig").read()
    assert "WAKE_WARMUP_SECONDS if first else TICK_SECONDS" in src


def _bare_xmpp():
    from py.xmpp_client import XmppClient
    return object.__new__(XmppClient)


def test_bg_wake_lazy_restores_memory(monkeypatch):
    xm = _bare_xmpp()
    xm.memoryList = {}
    calls = []

    async def fake_restore(jid):
        return [{"role": "user", "content": "马拉松进度"}]

    async def fake_resume(jid, snapshot, result, inject_tail="", **kw):
        calls.append((jid, snapshot, inject_tail))

    xm._restore_conv = fake_restore
    xm._resume_llm = fake_resume
    ok = asyncio.run(xm._bg_wake({"id": "bg-1", "peer_id": "a@b"}, "WAKE-TXT"))
    assert ok is True
    assert calls == [("a@b", [{"role": "user", "content": "马拉松进度"}], "WAKE-TXT")]
    assert xm.memoryList.get("a@b")  # 恢复结果缓存回位


def test_bg_wake_empty_history_no_bare_turn():
    xm = _bare_xmpp()
    xm.memoryList = {}
    calls = []

    async def fake_restore(jid):
        return []  # 无历史/恢复失败

    async def fake_resume(jid, snapshot, result, inject_tail="", **kw):
        calls.append(1)

    xm._restore_conv = fake_restore
    xm._resume_llm = fake_resume
    ok = asyncio.run(xm._bg_wake({"id": "bg-1", "peer_id": "a@b"}, "WAKE-TXT"))
    assert ok is False and calls == []  # 不起零上下文裸轮，交回 fallback 文本


def test_bg_wake_uses_cached_memory_without_restore():
    xm = _bare_xmpp()
    xm.memoryList = {"a@b": [{"role": "user", "content": "热"}]}
    got = []

    async def boom_restore(jid):
        raise AssertionError("不应再走磁盘恢复")

    async def fake_resume(jid, snapshot, result, inject_tail="", **kw):
        got.append(snapshot)

    xm._restore_conv = boom_restore
    xm._resume_llm = fake_resume
    ok = asyncio.run(xm._bg_wake({"id": "bg-1", "peer_id": "a@b"}, "W"))
    assert ok is True and got[0][0]["content"] == "热"


# ---------------- S343：工具层 async 约定（dispatch 全表 await） ----------------

def test_all_tool_hooks_are_coroutines():
    """hook 表约定=协程/异步生成器（dispatch 统一 await，tool_hooks L518）；
    S343 事故：list/close 误写同步 def → await str TypeError。全表扫描防复发。"""
    import inspect
    import server
    from py.tool_hooks import _build_tool_hooks
    _build_tool_hooks()
    bad = [n for n, fn in server._TOOL_HOOKS.items()
           if not (inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn))]
    assert not bad, "同步工具混入 await 全表: %s" % bad


def test_bg_tools_direct_call_smoke():
    from py import bg_task_tools as bt
    txt = asyncio.run(bt.bg_task_list_tool_local())  # fixture 清空=无票
    assert "没有在途" in txt
    msg = asyncio.run(bt.bg_task_close_tool_local(task_id=""))
    assert "未找到" in msg


def test_endpoint_funcs_smoke(monkeypatch):
    from py.routers import notifications as nt
    t = _mk(conv="cX")
    d = asyncio.run(nt.bg_tasks_list(conv="cX"))
    assert [i["id"] for i in d["items"]] == [t["id"]]
    d2 = asyncio.run(nt.bg_tasks_list(conv="other"))
    assert d2["items"] == []

    async def fake_wake(tid, manual=False):
        return "已唤醒（%s）" % tid

    async def fake_cancel(tid, by="user"):
        return True, "已取消"

    monkeypatch.setattr(ledger, "wake_ticket", fake_wake)
    monkeypatch.setattr(ledger, "cancel_ticket", fake_cancel)
    r = asyncio.run(nt.bg_tasks_wake(nt.BgTaskReq(task_id=t["id"])))
    assert r["success"]
    r2 = asyncio.run(nt.bg_tasks_cancel(nt.BgTaskReq(task_id=t["id"])))
    assert r2["success"]
