# -*- coding: utf-8 -*-
"""S445：IM /compact 手动上下文压缩——解析/帮助收录/10 入口接线钉/handler 三分支。

handler 全 fake（compact_messages/内部通道/interject），不触真 LLM。
"""
import asyncio
import io
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import shortcut_commands as sc  # noqa: E402


# ---------------- parse ----------------

def test_parse_compact_aliases():
    assert sc.parse_im_action("/compact") == "compact"
    assert sc.parse_im_action("/COMPACT 保留路径") == "compact"
    assert sc.parse_im_action("/压缩") == "compact"
    assert sc.parse_im_action("compact") is None


def test_parse_compact_focus():
    assert sc.parse_compact_focus("/compact") == ""
    assert sc.parse_compact_focus("/Compact Keep-Path XyZ  重点") == "Keep-Path XyZ  重点"


# ---------------- help 收录 ----------------

def test_help_lists_compact():
    zh = sc.build_help_text("zh")
    assert "/compact" in zh and "压缩本会话上下文" in zh and "/压缩" in zh
    en = sc.build_help_text("en")
    assert "/compact" in en and "Compact this session" in en


# ---------------- 10 入口接线钉 ----------------

def test_compact_wired_all_im_entries():
    managers = [
        "py/dingtalk_bot_manager.py", "py/discord_bot_manager.py", "py/feishu_bot_manager.py",
        "py/qq_bot_manager.py", "py/slack_bot_manager.py", "py/telegram_client.py",
        "py/wechat_bot_manager.py", "py/wecom_bot_manager.py", "py/xmpp_client.py",
    ]
    total = 0
    for m in managers:
        s = io.open(_ROOT / m, encoding="utf-8-sig").read()
        n = s.count('_act == "compact"')
        assert n >= 1, m
        assert "handle_compact_command" in s, m
        total += n
    assert total == 10  # 9 平台 + qq 双入口（C2C + 群）


def test_xmpp_compact_persists():
    s = io.open(_ROOT / "py/xmpp_client.py", encoding="utf-8-sig").read()
    seg = s[s.index('_act == "compact"'):]
    seg = seg[:seg.index("return")]
    assert "_persist_conv" in seg  # 仅 XMPP 有持久化契约


# ---------------- handler 三分支 ----------------

_SETTINGS = {"model": "m1",
             "contextManagement": {"enabled": False, "contextWindow": 8000,
                                   "compactRatio": 0.8, "keepRecentDialog": 4}}


def _stub_env(monkeypatch, cm_fake, ctx_running=None):
    async def _settings():
        return dict(_SETTINGS)
    monkeypatch.setattr(sc, "_load_settings_safe", _settings)
    import py.context_manager as ctxmod
    monkeypatch.setattr(ctxmod, "compact_messages", cm_fake)
    import py.internal_api as ia
    monkeypatch.setattr(ia, "internal_token", lambda: "tk")
    import py.get_setting as gs
    monkeypatch.setattr(gs, "get_port", lambda: 1)
    import py.interject as ij
    monkeypatch.setattr(ij, "ctx_state",
                        lambda p, pr: dict(ctx_running or {"stream_id": "", "queued": 0, "held": 0}))


def _big_entries(n=3, size=6000):
    out = []
    for i in range(n):
        out.append({"role": "user" if i % 2 == 0 else "assistant",
                    "content": ("内容%d " % i) * (size // 6)})
    return out


def test_handler_busy_guard(monkeypatch):
    async def never(client, model, messages, **kw):  # pragma: no cover
        raise AssertionError("busy 时不得调 LLM")
    _stub_env(monkeypatch, never, ctx_running={"stream_id": "sid-9", "queued": 0, "held": 0})
    txt, new = asyncio.run(sc.handle_compact_command(_big_entries(), "zh", "", "xmpp", "peer"))
    assert new is None and "/stop" in txt


def test_handler_nothing_to_compact(monkeypatch):
    async def none_res(client, model, messages, **kw):
        return None
    _stub_env(monkeypatch, none_res)
    txt, new = asyncio.run(sc.handle_compact_command(_big_entries(), "zh", "", "xmpp", "peer"))
    assert new is None and ("较短" in txt or "Nothing" in txt)


def test_handler_success_writes_head_and_counts(monkeypatch):
    seen = {}

    async def ok(client, model, messages, **kw):
        seen["focus"] = kw.get("focus")
        seen["keep"] = kw.get("keep_recent_dialog")
        return {"messages": messages, "summary": "要点SUM", "task_mode": "agent", "compacted_count": 2}
    _stub_env(monkeypatch, ok)
    entries = _big_entries()
    txt, new = asyncio.run(sc.handle_compact_command(entries, "zh", "保留 K", "xmpp", "peer"))
    assert seen["focus"] == "保留 K" and seen["keep"] == 4
    assert new is not None and new[0].get("is_compact_summary") is True
    assert "要点SUM" in new[0]["content"]
    assert "已压缩" in txt and "2 条" in txt
    assert entries[0].get("is_compact_summary") is None  # 原表未被就地改


def test_handler_failure_reports(monkeypatch):
    async def boom(client, model, messages, **kw):
        raise RuntimeError("上游炸了")
    _stub_env(monkeypatch, boom)
    txt, new = asyncio.run(sc.handle_compact_command(_big_entries(), "zh", "", "xmpp", "peer"))
    assert new is None and "压缩失败" in txt and "上游炸了" in txt
