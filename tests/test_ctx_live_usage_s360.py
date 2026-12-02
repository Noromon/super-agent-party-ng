# -*- coding: utf-8 -*-
"""S360：/ctx 在途实测行（引擎真实负载 vs 下轮重放原料）。

症状：连续生成轮内 /ctx 报 255k/400k 超窗值。口径根因=/ctx 显示的是
memoryList flatten 的"下轮重放原料"（L1 修剪永不回写、L2 摘要轮末才
写回）+calibrated 放大——数字诚实，但回合内引擎实际 prompt（实测
usage）远低于此，用户无从对照。修复=每请求实测 usage 写本流 entry，
/ctx 在途段追加"在途实测"行。
"""
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s360g"))

from py import interject, shortcut_commands  # noqa: E402

_CS = {"enabled": True, "context_window": 262144, "compact_ratio": 0.85}


def _render(running=None, lang="zh"):
    return shortcut_commands.render_ctx_text(
        [{"role": "user", "content": "q"}],
        [{"role": "user", "content": "q"}],
        dict(_CS), running=running, lang=lang)


# ---------------- render ----------------

def test_live_usage_line_rendered():
    out = _render({"stream_id": "abcdef12345", "queued": 0, "held": 0,
                   "last_usage": {"prompt_tokens": 218300, "est_total": 200000,
                                  "ts": __import__("time").time()}})
    assert "在途实测" in out
    assert "218.3k" in out and "262.1k" in out and "222.8k" in out


def test_est_fallback_line_rendered():
    # S360c：provider 无实测（本地引擎实证）→ 估算降级行
    out = _render({"stream_id": "abcdef12345", "queued": 0, "held": 0,
                   "last_usage": {"prompt_tokens": None, "est": 180000,
                                  "ts": __import__("time").time()}})
    assert "在途估算" in out and "在途实测" not in out
    assert "≈180.0k" in out and "provider 未返回实测" in out


def test_no_usage_no_line():
    out = _render({"stream_id": "abcdef12345", "queued": 0, "held": 0})
    assert "在途生成" in out and "在途实测" not in out
    out2 = _render(None)
    assert "在途" not in out2


def test_en_variant():
    out = _render({"stream_id": "ab12", "queued": 0, "held": 0,
                   "last_usage": {"prompt_tokens": 150000, "est_total": 140000,
                                  "ts": __import__("time").time()}},
                  lang="en")
    assert "In-flight actual" in out and "150.0k" in out


# ---------------- ctx_state 透传 ----------------

def test_ctx_state_passes_last_usage(monkeypatch):
    from py.stream_relay import _active_streams
    entry = {"last_usage": {"prompt_tokens": 42, "est_total": 40, "ts": 1.0}}
    monkeypatch.setattr(interject, "_alive", lambda e: True)
    key = ("xmpp", "u@s360")
    interject._IM_TARGETS[key] = "sid-s360"
    _active_streams["sid-s360"] = entry
    try:
        st = interject.ctx_state("xmpp", "u@s360")
        assert st["stream_id"] == "sid-s360"
        assert st["last_usage"]["prompt_tokens"] == 42
    finally:
        interject._IM_TARGETS.pop(key, None)
        _active_streams.pop("sid-s360", None)


def test_ctx_state_no_stream_no_usage(monkeypatch):
    st = interject.ctx_state("xmpp", "ghost@s360")
    assert st["stream_id"] == ""
    assert not st.get("last_usage")


# ---------------- 每请求挂账（S360b：轮内即时） ----------------

def test_note_stream_usage_writes_and_refreshes():
    import time
    from py.stream_relay import _current_stream_entry, note_stream_usage

    entry = {}

    async def _run():
        tok = _current_stream_entry.set(entry)
        try:
            note_stream_usage({"prompt_tokens": 123456, "completion_tokens": 5}, 130000)
            first = dict(entry["last_usage"])
            assert first["prompt_tokens"] == 123456 and first["peak"] == 130000
            await asyncio.sleep(0.01)
            # 即时性契约：每请求调用一次，ts 必须前进（工具轮循环内逐次刷新）
            note_stream_usage({"prompt_tokens": 200000, "completion_tokens": 9}, 210000)
            second = entry["last_usage"]
            assert second["prompt_tokens"] == 200000 and second["ts"] > first["ts"]
        finally:
            _current_stream_entry.reset(tok)
        assert time.time() - second["ts"] < 5

    asyncio.run(_run())


def test_note_stream_usage_silent_skips():
    from py.stream_relay import _current_stream_entry, note_stream_usage

    async def _run():
        tok = _current_stream_entry.set(None)
        try:
            note_stream_usage({"prompt_tokens": 1}, None)   # 无 entry 不炸
            note_stream_usage(None, None)                   # 无 usage 不炸
            note_stream_usage({}, None)                     # 无 prompt_tokens 不炸
        finally:
            _current_stream_entry.reset(tok)
        entry = {}
        tok2 = _current_stream_entry.set(entry)
        try:
            note_stream_usage({"completion_tokens": 3}, None)  # 缺 prompt 不落账
            assert "last_usage" not in entry
            note_stream_usage({"prompt_tokens": 7}, None)
            assert entry["last_usage"]["prompt_tokens"] == 7
        finally:
            _current_stream_entry.reset(tok2)

    asyncio.run(_run())


def test_note_stream_usage_est_fallback():
    # provider 不回 usage（本地引擎实证）→ 降级落 est（与管线同尺估算）
    from types import SimpleNamespace
    from py.stream_relay import _current_stream_entry, note_stream_usage

    entry = {}
    req = SimpleNamespace(messages=[{"role": "user", "content": "x" * 8000}])

    async def _run():
        tok = _current_stream_entry.set(entry)
        try:
            note_stream_usage(None, None, req, [])
            lu = entry["last_usage"]
            assert lu["prompt_tokens"] is None and lu["est"] > 0
            assert lu["est"] >= 500  # 8000 字符 ASCII 估算量级
        finally:
            _current_stream_entry.reset(tok)

    asyncio.run(_run())


def test_note_stream_usage_no_usage_no_request_skips():
    from py.stream_relay import _current_stream_entry, note_stream_usage

    entry = {}

    async def _run():
        tok = _current_stream_entry.set(entry)
        try:
            note_stream_usage(None, None, None, None)  # 两源皆无 → 不落账
            assert "last_usage" not in entry
        finally:
            _current_stream_entry.reset(tok)

    asyncio.run(_run())


# ---------------- 接线钉 ----------------

def _src(path):
    with open(os.path.join(_ROOT, path), encoding="utf-8") as fh:
        return fh.read()


def test_wiring_pins():
    assert 'entry.get("last_usage")' in _src("py/interject.py")
    # S360b：挂点=每 LLM 请求必经的两处 accumulate_usage 之后（首轮+工具轮）
    sr = _src("py/stream_response.py")
    assert sr.count("note_stream_usage(usage_info,") == 2
    assert sr.index("note_stream_usage(usage_info,") < sr.index("async for _c in _stream_second_round")
    # 轮末 usage_event 不再挂账（单源）；断供显性化 WARNING 在位（S360c）
    se = _src("py/stream_engine.py")
    assert "_en_u" not in se
    assert "provider 未返回流式 usage" in se
    assert "在途实测" in _src("py/shortcut_commands.py")
    assert "在途估算" in _src("py/shortcut_commands.py")
