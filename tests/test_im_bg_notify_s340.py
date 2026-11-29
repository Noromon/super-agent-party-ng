# -*- coding: utf-8 -*-
"""S340：bg_task 通知类别保真 + IM /todo 后台移交段 + xmpp /help 劫持移除 + HUD 类别钉。"""
import asyncio
import io
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

from py import notification_center as nc  # noqa: E402
from py import shortcut_commands as sc  # noqa: E402


# ---------------- P3：bg_task 类别白名单保真 ----------------

def test_bg_task_category_survives_emit(tmp_path, monkeypatch):
    import py.get_setting
    monkeypatch.setattr(py.get_setting, "USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(nc, "_items", [])
    assert "bg_task" in nc.CATEGORIES
    rec = nc.emit("bg_task", "已登记后台移交：抓数据",
                  extra={"bg_task_id": "bg-x1", "kind": "registered"})
    assert rec["category"] == "bg_task"
    assert [d["id"] for d in nc.list_items(category="bg_task")] == [rec["id"]]
    assert nc.list_items(category="system") == []  # 不再被归一化污染系统类


# ---------------- P2：/todo 后台移交段 ----------------

@pytest.fixture(autouse=True)
def _no_todos(monkeypatch):
    import py.cli_tool as ct

    async def fake():
        return []

    monkeypatch.setattr(ct, "read_todo_snapshot", fake)


def _fake_tickets(monkeypatch, ts):
    from py import bg_task_ledger

    monkeypatch.setattr(bg_task_ledger, "list_tickets", lambda conv=None: list(ts))


def test_todo_bg_section_with_tickets(monkeypatch):
    _fake_tickets(monkeypatch, [{
        "id": "bg-ab12cd34", "label": "X线挖掘", "todo_ref": "003",
        "pids": [4321], "idle_seconds": 120, "heartbeat_seconds": 600,
        "wake_at": None,
    }])
    txt = asyncio.run(sc.build_im_todo_text("zh", "xmpp", "a@b"))
    assert "在途后台移交 1 项" in txt
    assert "X线挖掘" in txt and "#bg-ab12cd34" in txt and "待办003" in txt
    assert "PID 4321" in txt and "空闲120秒" in txt and "心跳10分" in txt
    assert "/wake" in txt and "/bgstop" in txt


def test_todo_empty_but_bg_present(monkeypatch):
    _fake_tickets(monkeypatch, [{"id": "bg-1", "label": "L", "pids": [],
                                 "idle_seconds": 0, "heartbeat_seconds": 0,
                                 "wake_at": None}])
    txt = asyncio.run(sc.build_im_todo_text("zh", "xmpp", "a@b"))
    assert "没有待办清单" not in txt  # bg 段不被空清单早退吞（S340 核心）
    assert "在途后台移交 1 项" in txt


def test_todo_empty_no_bg_regression_pin():
    txt = asyncio.run(sc.build_im_todo_text("zh", "xmpp", "a@b"))
    assert "没有待办清单" in txt


def test_todo_without_platform_no_bg_section(monkeypatch):
    _fake_tickets(monkeypatch, [{"id": "bg-1", "label": "L", "pids": [],
                                 "idle_seconds": 0, "heartbeat_seconds": 0,
                                 "wake_at": None}])
    txt = asyncio.run(sc.build_im_todo_text("en"))  # 无 platform/peer=不查票据
    assert "No todo list" in txt and "handoff" not in txt


def test_bg_ledger_crash_degrades_to_todo_only(monkeypatch):
    from py import bg_task_ledger

    def boom(conv=None):
        raise RuntimeError("ledger gone")

    monkeypatch.setattr(bg_task_ledger, "list_tickets", boom)
    txt = asyncio.run(sc.build_im_todo_text("zh", "xmpp", "a@b"))
    assert "没有待办清单" in txt  # bg 异常不影响 todo 主链路


# ---------------- P1：xmpp /help 劫持移除 ----------------

def test_xmpp_no_hardcoded_help():
    s = io.open(_ROOT / "py" / "xmpp_client.py", encoding="utf-8-sig").read()
    assert "/new 清空对话  /id" not in s  # 老三样硬编码已删
    assert 'shortcut_commands.build_help_text("zh")' in s  # 归统一链路


# ---------------- HUD 胶囊 bg_task 类别钉 ----------------

def test_hud_capsule_bg_task_wired():
    s = io.open(_ROOT / "static" / "js" / "hud-capsule.js", encoding="utf-8-sig").read()
    assert "bg_task: true" in s and "bg_task: 'fa-clock'" in s
    t = io.open(_ROOT / "static" / "templates" / "page_system.html", encoding="utf-8-sig").read()
    assert 'data-cat="bg_task"' in t


# ---------------- 接线钉：/todo 调用带 platform/peer（10 入口） ----------------

def test_todo_call_sites_pass_conv_args():
    managers = [
        "py/dingtalk_bot_manager.py", "py/discord_bot_manager.py", "py/feishu_bot_manager.py",
        "py/qq_bot_manager.py", "py/slack_bot_manager.py", "py/telegram_client.py",
        "py/wechat_bot_manager.py", "py/wecom_bot_manager.py", "py/xmpp_client.py",
    ]
    total = 0
    for m in managers:
        s = io.open(_ROOT / m, encoding="utf-8-sig").read()
        n = s.count("build_im_todo_text(")
        assert n >= 1, m
        # S340：所有调用点必须带平台实参（"zh"/"en" 后跟逗号+字符串）
        for seg in s.split("build_im_todo_text(")[1:]:
            inner = seg.split(")")[0]
            assert inner.count(",") >= 2, m + ": " + inner[:60]
        total += n
    assert total == 10
