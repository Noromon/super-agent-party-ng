# S430：唤醒轮伪 user 信封（S344）的写侧豁免——mem0 长期记忆与 DiaryChat
# 闲时总结缓冲都不许把唤醒卡（agent 自写移交备注等）当用户话语提取，
# 否则产出「用户将/用户约定」张冠李戴记忆/日记（日记还会回注上下文）。
# 钉：msg_utils.is_bg_wake_text 谓词行为（str/parts/空白/残缺前缀）+
# 读写两侧都接同一谓词（源码门控钉，同 S230/S422c 惯例——门点所在巨函数
# 依赖面过大，行为由谓词单测+同源判定覆盖）。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s430"))

from py.bg_task_ledger import _format_wake  # noqa: E402
from py.msg_utils import is_bg_wake_text  # noqa: E402


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _wake_text():
    return _format_wake({"id": "T1", "label": "跑评测", "heartbeat_seconds": 600,
                         "todo_ref": "评测/收尾", "note": "用户约定：完成后我来汇总"},
                        "心跳到期")


# ---------- 谓词行为 ----------

def test_predicate_hit_and_miss():
    wake = _wake_text()
    assert is_bg_wake_text(wake)
    assert is_bg_wake_text("   \n" + wake)  # 前置空白仍命中（同 task_anchor 旧口径）
    assert is_bg_wake_text([{"type": "text", "text": wake}])  # content-parts 兼容
    assert not is_bg_wake_text("帮我看看后台任务")
    assert not is_bg_wake_text("[后台移交] 少了唤醒二字残缺前缀")
    assert not is_bg_wake_text("")
    assert not is_bg_wake_text(None)
    assert not is_bg_wake_text([{"type": "image_url", "image_url": {}}])


# ---------- 写侧门控（mem0 两条路径 + DiaryChat 缓冲两侧） ----------

def test_stream_engine_gates():
    src = _read("py", "stream_engine.py")
    assert "from py.msg_utils import content_append, is_bg_wake_text" in src
    hit = [ln for ln in src.splitlines() if "if m0 and not hold_abort" in ln]
    assert len(hit) == 1 and "is_bg_wake_text(user_prompt)" in hit[0]
    ls = src.splitlines()
    idx = [i for i, ln in enumerate(ls) if "diary_settings_inner.get(\"enabled\"" in ln]
    assert len(idx) == 1
    block = ls[idx[0]] + ls[idx[0] + 1]  # 条件折行：子句在续行上
    assert "is_bg_wake_text(user_prompt)" in block


def test_complete_engine_mem0_gate():
    src = _read("py", "complete_engine.py")
    hit = [ln for ln in src.splitlines() if "if m0 and not request.is_sub_agent" in ln]
    assert len(hit) == 1 and "is_bg_wake_text(user_prompt)" in hit[0]


def test_diary_buffer_user_side_gate():
    src = _read("py", "stream_response.py")
    assert "is_bg_wake_text" in src
    ls = src.splitlines()
    idx = [i for i, ln in enumerate(ls) if 'last_msg.get("role") == "user"' in ln]
    assert len(idx) == 1
    block = ls[idx[0]] + ls[idx[0] + 1]  # 条件折行：S430 子句在续行上
    assert "is_bg_wake_text" in block
    assert "system_note" in block  # S166 既有豁免不扰动


# ---------- 读侧同源（is_genuine_user_msg 走同一谓词） ----------

def test_read_side_same_predicate():
    from py.task_anchor import is_genuine_user_msg
    assert not is_genuine_user_msg({"role": "user", "content": _wake_text()})
    assert is_genuine_user_msg({"role": "user", "content": "真正的用户消息"})
