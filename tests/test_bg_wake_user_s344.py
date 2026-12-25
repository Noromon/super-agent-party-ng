# -*- coding: utf-8 -*-
"""S344：bg 唤醒注入 user 化 + 锚点防污染。

事故：qwen3.8 等 strict jinja 模板 raise_exception('System message must be
at the beginning')——S337 唤醒尾部 system 注入被引擎拒 500。500 文案跨模板
不统一、匹配自愈不可靠 → 唤醒注入直接 user 化（框架注注入先例：闸门注记/
system_note 均为 user+标记）。连带防线：唤醒 user 消息不得污染任务锚点
（task_anchor F1/F2 判定按 name=bg_wake + WAKE_PREFIX 文本前缀双排除，后者
对 web 历史重放丢 name 的路径鲁棒）。
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py.bg_task_ledger import WAKE_PREFIX, _format_wake  # noqa: E402
from py.task_anchor import (INJECT_NAMES, insert_anchor,  # noqa: E402
                            is_genuine_user_msg, last_genuine_user_text)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _ticket():
    return {"id": "bg-s344", "label": "马拉松挖掘", "heartbeat_seconds": 600}


# ---------------- 注入身份：后端 xmpp 路径 ----------------

def test_xmpp_injects_user_not_system():
    src = _read("py", "xmpp_client.py")
    assert '"role": "user", "name": "bg_wake",' in src
    assert '"content": inject_tail}' in src
    assert "inject_system" not in src  # 旧参数名清零，防止半改状态


def test_frontend_wake_push_is_user():
    src = _read("static", "js", "methods", "10_chat_stream.js")
    blk = src[src.index("async bgWakeTurn"):src.index("async bgWakeTurn") + 900]
    assert "role: 'user'," in blk
    assert "name: 'bg_wake'," in blk
    assert "role: 'system'," not in blk


# ---------------- 锚点防污染（task_anchor） ----------------

def test_wake_msg_not_genuine_user():
    wake = _format_wake(_ticket(), "测试触发")
    assert wake.startswith(WAKE_PREFIX)
    # 带 name 标记（xmpp 直发路径）
    assert not is_genuine_user_msg({"role": "user", "name": "bg_wake",
                                    "content": wake})
    # 丢 name（web 历史 payload 组装只留 role/content）→ 前缀兜底
    assert not is_genuine_user_msg({"role": "user", "content": wake})
    assert "bg_wake" in INJECT_NAMES


def test_real_user_still_genuine():
    assert is_genuine_user_msg({"role": "user", "content": "继续挖掘任务"})
    assert not is_genuine_user_msg({"role": "assistant", "content": "好"})
    assert not is_genuine_user_msg({"role": "user", "content": "  "})


def test_anchor_flow_skips_wake():
    wake = _format_wake(_ticket(), "进程退出")
    msgs = [{"role": "system", "content": "角色设定"},
            {"role": "user", "content": "真正的任务原文"},
            {"role": "assistant", "content": "已挂后台"},
            {"role": "user", "content": wake}]
    assert last_genuine_user_text(msgs) == "真正的任务原文"
    # 唤醒轮不构成锚：纯 wake 列 → F2 判定"缺真实 user" → 锚点可回注
    bare = [{"role": "system", "content": "s"}, {"role": "user", "content": wake}]
    assert last_genuine_user_text(bare) is None
    assert insert_anchor(bare, "任务原文锚") is True
    assert bare[1]["content"] == "任务原文锚"  # system 头部之后


# ---------------- 唤醒文本判据单一事实源（S344 读侧 → S430 读写共用谓词） ----------------

def test_wake_predicate_shared():
    from py.msg_utils import is_bg_wake_text
    import py.task_anchor as ta
    txt = _format_wake(_ticket(), "心跳")
    assert WAKE_PREFIX in txt
    assert is_bg_wake_text(txt)                      # 谓词命中唤醒卡
    assert not ta.is_genuine_user_msg({"role": "user", "content": txt})  # 读侧走同一判定
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "py", "task_anchor.py"), encoding="utf-8") as f:
        assert "is_bg_wake_text" in f.read()          # 读侧确实改用共用谓词
