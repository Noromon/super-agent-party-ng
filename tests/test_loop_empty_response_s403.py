# S403：循环内空响应/正文泄漏加固——复用既有 _tcg_reentry/_ns_reentry
# 重入通道与 append_resume_nudge/泄漏自纠注记，不新写续跑判定。
# 触发条件：模型回空（无正文、无工具调用）或把畸形工具调用泄露进正文
# （detect_leaked_calls 命中）时不收尾，注入注记再跑一轮。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s403"))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ---------- 注记工具复用（既有口径，不新写判定） ----------

def test_append_resume_nudge_merges_into_tool_tail():
    from py.stream_prep import append_resume_nudge, RESUME_NUDGE_TEXT
    msgs = [{"role": "tool", "content": "tool result"}]
    out = append_resume_nudge(msgs)
    assert out is msgs
    assert RESUME_NUDGE_TEXT in msgs[-1]["content"]  # S307：并进尾部 tool 结果
    assert len(msgs) == 1  # 不新增 user 消息


def test_append_resume_nudge_non_tool_tail_appends_system_note():
    from py.stream_prep import append_resume_nudge, RESUME_NUDGE_TEXT
    msgs = [{"role": "assistant", "content": ""}]
    out = append_resume_nudge(msgs)
    # 尾部非 tool 结果时函数本身不追加（调用方退回 system_note 追加——
    # S403 非流式加固的兜底路径），断言函数不改动 messages
    assert out is msgs and len(msgs) == 1
    assert RESUME_NUDGE_TEXT not in str(msgs)


def test_detect_leaked_calls_and_correction():
    from py.tool_call_guard import (build_correction_message,
                                    declared_tool_names, detect_leaked_calls)
    text = 'I will call <tool_call>{"name": "shell_tool_local", "arguments": {}}</tool_call>'
    assert detect_leaked_calls(text) == ["shell_tool_local"]
    tools = [{"function": {"name": "shell_tool_local"}}]
    assert "shell_tool_local" in declared_tool_names(tools)
    msg = build_correction_message(["shell_tool_local"], {"shell_tool_local"})
    assert "PLAiN TEXT" in msg or "plain" in msg.lower() or "NOT executed" in msg
    assert detect_leaked_calls("正常正文，没有调用块") == []


# ---------- 流式：循环内泄漏/空响应加固 ----------

def test_stream_loop_leak_and_empty_strengthening():
    src = _read("py/stream_response.py")
    # 从主循环内（while 条件之后）的 full_content 取段——205 行那处在
    # 循环外（首轮装配），窗内查不到加固（S403 循环内判定）
    i_loop = src.find("while tool_calls or search_not_done or _tcg_reentry:")
    i_fc = src.find('full_content = _st["fc"]', i_loop)
    i_tc = src.find("if tool_calls:", i_fc)
    seg = src[i_fc:i_tc]
    # 泄漏分支：复用首轮泄漏注记（不新写判定）
    assert "_stream_first_round_leak_note(_st, request, tools, full_content)" in seg
    assert "_tcg_reentry = True" in seg
    # 空响应分支：append_resume_nudge 并入尾部 tool 结果 / system_note 兜底
    assert "append_resume_nudge(request.messages)" in seg
    assert '"name": "system_note"' in seg
    assert "RESUME_NUDGE_TEXT" in seg
    # 循环条件已含 _tcg_reentry（既有重入通道）
    assert "while tool_calls or search_not_done or _tcg_reentry:" in src
    # 导入 RESUME_NUDGE_TEXT
    assert "RESUME_NUDGE_TEXT" in src.split("from py.stream_prep import")[1].split(")")[0]


# ---------- 非流式：_ns_reentry 重入 + 泄漏自纠 ----------

def test_ns_loop_reentry_flag_and_strengthening():
    src = _read("py/complete_engine.py")
    # 循环条件并入 _ns_reentry（既有重入通道，不新写续跑判定）
    assert "or _ns_reentry" in src.split("while response.choices[0].message")[1][:200]
    # LLM 调用后加固：抽 helper _ns_empty_or_leak_reentry（泄漏自纠 +
    # 空响应注记，复用 detect_leaked_calls/append_resume_nudge 既有口径）
    i_loop = src.find("while response.choices[0].message")
    i_call = src.find('label="s207-_generate_complete_impl")', i_loop)
    seg = src[i_call:i_call + 3000]
    assert "_ns_empty_or_leak_reentry(request, tools, response)" in seg
    assert "_ns_reentry = True" in seg
    # helper 定义含泄漏自纠 + 空响应注记（不新写判定）
    i_helper = src.find("def _ns_empty_or_leak_reentry")
    hseg = src[i_helper:i_helper + 1600]
    assert "detect_leaked_calls" in hseg and "build_correction_message" in hseg
    assert "append_resume_nudge" in hseg and "RESUME_NUDGE_TEXT" in hseg
