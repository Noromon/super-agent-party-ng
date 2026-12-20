# S399：插话注入挂循环顶部（下一次 LLM 请求前无条件 drain）+ 立即发送
# = 打断当前生成再直发（cancel_all 围栏）。原 drain 只在 if tool_calls:
# 块内（纯文本轮永不注入）；前端 _flushInterjects 的 isSending 守卫静默
# 吞点击（立即发送无反应）。
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s399"))

from py import interject  # noqa: E402


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ---------- drain_inject 功能 ----------

class TestDrainInject:
    def test_injects_into_messages_and_acks(self):
        entry = {"_interjections": ["第一条", "第二条"]}
        req = type("R", (), {"messages": []})()
        frames = interject.drain_inject({"_entry": entry}, req)
        assert [m["content"] for m in req.messages] == ["第一条", "第二条"]
        assert all(m["role"] == "user" for m in req.messages)
        assert entry["_interjections"] == []  # 弹空
        assert len(frames) == 2
        assert json.loads(frames[0].split("data: ", 1)[1])["choices"][0]["delta"]["interject"]["content"] == "第一条"

    def test_empty_queue_returns_no_frames(self):
        entry = {"_interjections": []}
        req = type("R", (), {"messages": []})()
        assert interject.drain_inject({"_entry": entry}, req) == []

    def test_missing_entry_safe(self):
        req = type("R", (), {"messages": []})()
        assert interject.drain_inject({"_entry": None}, req) == []
        assert interject.drain_inject({}, req) == []


# ---------- 流式：drain 在块外（每轮无条件） ----------

def test_stream_drain_outside_tool_calls_block():
    src = _read("py/stream_response.py")
    # drain 不再只在 if tool_calls: 块内——块外（_stream_second_round 之前）也有一处
    i_second = src.find("async for _c in _stream_second_round")
    seg = src[:i_second]
    assert seg.count("drain_inject(_st, request)") >= 1
    # 块外 drain 位于 if tool_calls: 块之后（12 空格缩进，块内是 16 空格）
    i_block = src.find("if tool_calls:")
    assert "            for _ij_c in _interject.drain_inject(_st, request)" in src[i_block:]
    # 循环顶部/块外语义钉：drain 在 _stream_second_round 之前（下一次 LLM 请求前）
    assert src.find("drain_inject(_st, request)", i_block) < i_second


# ---------- 非流式：drain 在 _ns_tool_round 之后 ----------

def test_ns_drain_after_tool_round():
    src = _read("py/complete_engine.py")
    i_round = src.find("abort = await _ns_tool_round(")
    # S399：drain 已抽 helper _ns_drain_interjects（定义在函数前）——
    # 主函数内以 helper 调用形式在 _ns_tool_round 之后、管线之前触发
    i_drain = src.find("_ns_drain_interjects(request)", i_round)
    i_pipe = src.find("_run_context_pipeline(request, settings, client", i_round)
    assert 0 <= i_round < i_drain < i_pipe
    # helper 内以 _current_stream_entry 垫片调 drain_inject（entry 缺失安全）
    i_helper = src.find("def _ns_drain_interjects")
    assert "_current_stream_entry.get()" in src[i_helper:i_helper + 400]
    assert "drain_inject(" in src[i_helper:i_helper + 400]


# ---------- 前端：去守卫 + 立即发送打断 ----------

def test_flush_interjects_no_guard():
    src = _read("static/js/methods/10_chat_stream.js")
    seg = src[src.find("async _flushInterjects()"):]
    seg = seg[:seg.find("updateUIBlock")]
    assert "if (this.isSending || this.isTyping) return" not in seg  # 守卫已删
    assert "this.isSending" in seg and "interjectSend" in seg  # 生成中走后端队列


def test_send_now_interrupts_then_sends():
    src = _read("static/js/methods/10_chat_stream.js")
    seg = src[src.find("async _sendNowInterjects()"):]
    seg = seg[:seg.find("updateUIBlock")]
    assert "/v1/streams/cancel/" in seg  # 当前流围栏取消
    assert "/v1/streams/cancel_all" in seg  # 会话级全停
    assert "abortController.abort()" in seg
    assert "this.isSending = false" in seg and "this.isTyping = false" in seg
    assert "_flushInterjects()" in seg  # 打断后直发


def test_buttons_call_send_now():
    for rel in ("static/templates/page_home.html", "static/templates/page_chat_main.html"):
        src = _read(rel)
        assert '_click="_sendNowInterjects()"' in src.replace("'", '"') or \
            '@click="_sendNowInterjects()"' in src
        assert "interjectSendNow" in src
