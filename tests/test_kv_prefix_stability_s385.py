# S385：KV 前缀稳定化钉
# 事故面：秒级时间戳 content_prepend 进 msg[0]、mem0 召回原始 JSON content_append 进
# msg[0]——任何新请求（审批续跑）msg[0] 前缀分叉 → 400k token 全重算。
# 修复：时间/召回改走 append_dynamic_block（会话尾 runtime_note）+ 召回剥噪；
# 入口 purge_runtime_note 清快照重放带回的旧 note（防逐轮累积击穿其后前缀）。
import json
import os
import re
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s385"))

from py import prompt_builders as pb  # noqa: E402
from py.prompt_builders import (RUNTIME_NOTE_NAME, _recall_time_str,  # noqa: E402
                                append_dynamic_block, append_runtime_note,
                                format_recall_memories, purge_runtime_note)

ROOT = Path(_ROOT)


class _Req:
    def __init__(self, msgs):
        self.messages = msgs


def _tail_enabled(monkey, value):
    monkey.setattr(pb, "_srv_settings",
                   lambda: {"systemSettings": {"dynamicTail": value}})


class TestPurgeRuntimeNote:
    def test_removes_stale_copies(self):
        msgs = [{"role": "system", "content": "s"},
                {"role": "user", "name": RUNTIME_NOTE_NAME, "content": "old"},
                {"role": "user", "content": "hi"}]
        assert purge_runtime_note(msgs) == 1
        assert all(m.get("name") != RUNTIME_NOTE_NAME for m in msgs)
        assert len(msgs) == 2

    def test_noop_on_clean_and_bad_input(self):
        msgs = [{"role": "user", "content": "a"}]
        assert purge_runtime_note(msgs) == 0
        assert len(msgs) == 1
        assert purge_runtime_note(None) == 0
        assert purge_runtime_note("not a list") == 0

    def test_purge_then_reinject_has_no_stale_blocks(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
        req = _Req(msgs)
        append_runtime_note(req, "A")
        append_runtime_note(req, "B")
        notes = [m for m in msgs if m.get("name") == RUNTIME_NOTE_NAME]
        assert len(notes) == 1 and "A" in notes[0]["content"]
        purge_runtime_note(msgs)
        append_runtime_note(req, "C")
        notes = [m for m in msgs if m.get("name") == RUNTIME_NOTE_NAME]
        assert len(notes) == 1
        assert notes[0]["content"].count("C") == 1
        assert "A" not in notes[0]["content"] and "B" not in notes[0]["content"]


class TestFormatRecallMemories:
    ITEMS = [{"id": "x", "hash": "h", "score": 0.9, "user_id": "u",
              "created_at": "t", "memory": " 用户偏好 A "},
             {"memory": "B", "metadata": {"timetamp": "2026"}, "hash": "h2"}]

    def test_keeps_only_memory_lines(self):
        out = format_recall_memories({"results": self.ITEMS})
        assert out == "- 用户偏好 A\n- B"
        for noise in ("score", "user_id", "hash", "created_at", "timetamp"):
            assert noise not in out

    def test_accepts_plain_list_and_json_str(self):
        expect = format_recall_memories({"results": self.ITEMS})
        assert format_recall_memories(self.ITEMS) == expect
        assert format_recall_memories(
            json.dumps({"results": self.ITEMS}, ensure_ascii=False)) == expect

    def test_degrades_to_empty(self):
        assert format_recall_memories("not json") == ""
        assert format_recall_memories("") == ""
        assert format_recall_memories([]) == ""
        assert format_recall_memories(None) == ""
        assert format_recall_memories({"results": [{"memory": "  "}, None, 5]}) == "- 5"

    # S386：记录时间回补
    def test_timestamp_prefixed_lines(self):
        out = format_recall_memories({"results": [
            {"memory": "A", "created_at": "2026-10-18T06:37:47.014893-07:00"},
            {"memory": "B", "metadata": {"timetamp": "2026-10-18 21:31:39"}},
        ]})
        pat = re.compile(r"^- \[\d{4}-\d{2}-\d{2} \d{2}:\d{2}\] [AB]$")
        lines = out.splitlines()
        assert len(lines) == 2 and all(pat.match(ln) for ln in lines)

    def test_created_at_preferred_over_timetamp(self):
        from datetime import datetime
        expect = datetime.fromisoformat("2026-01-02T03:04:05+00:00").astimezone().strftime("%Y-%m-%d %H:%M")
        out = format_recall_memories({"results": [
            {"memory": "A", "created_at": "2026-01-02T03:04:05+00:00",
             "metadata": {"timetamp": "2020-12-31 23:59:59"}},
        ]})
        assert out == f"- [{expect}] A"

    def test_same_instant_renders_identically(self):
        a = _recall_time_str({"created_at": "2026-10-18T06:37:47-07:00"})
        b = _recall_time_str({"created_at": "2026-10-18T13:37:47+00:00"})
        assert a == b and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", a)

    def test_z_suffix_accepted(self):
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}",
                            _recall_time_str({"created_at": "2026-10-18T13:37:47Z"}))

    def test_bad_or_missing_time_bare_line(self):
        assert _recall_time_str({}) == ""
        assert _recall_time_str({"created_at": "t"}) == ""
        assert _recall_time_str({"metadata": "not-dict"}) == ""
        assert format_recall_memories({"results": [{"memory": "A", "created_at": "t"}]}) == "- A"


class TestDynamicBlockRouting:
    def test_fallback_to_msg0_when_off(self, monkeypatch):
        _tail_enabled(monkeypatch, False)
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "q"}]
        append_dynamic_block(_Req(msgs), "X")
        assert msgs[0]["content"].endswith("X")
        assert all(m.get("name") != RUNTIME_NOTE_NAME for m in msgs)

    def test_tail_note_when_on(self, monkeypatch):
        _tail_enabled(monkeypatch, True)
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "q"}]
        append_dynamic_block(_Req(msgs), "X")
        assert "X" not in msgs[0]["content"]
        notes = [m for m in msgs if m.get("name") == RUNTIME_NOTE_NAME]
        assert len(notes) == 1 and "X" in notes[0]["content"]


class TestSourcePins:
    def test_time_message_routed_to_dynamic_block(self):
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        assert "append_dynamic_block(request, time_message)" in src
        assert "content_prepend(request.messages, 'system', time_message)" not in src

    def test_recall_sites_slim_and_tail(self):
        for rel in ("py/stream_prep.py", "py/complete_engine.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            assert "format_recall_memories" in src, rel
            assert "之前的相关记忆" in src, rel
            # S386：块头带记录时间说明（一次/块）
            assert "之前的相关记忆（[]内为记录时间）：" in src, rel
            assert "content_append(request.messages, 'system', \"之前的相关记忆" not in src, rel

    def test_entry_purges_note_before_injection(self):
        src = (ROOT / "server.py").read_text(encoding="utf-8")
        i = src.find("purge_runtime_note(")
        j = src.find("note_cap_turn(request)")
        assert 0 < i < j, "入口必须先清旧 note 再注入（否则累积击穿）"

    def test_recall_guard_skips_empty(self):
        # 搜索失败/空结果不再注入空壳块
        for rel in ("py/stream_prep.py", "py/complete_engine.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            i = src.find("之前的相关记忆")
            assert "if slim:" in src[max(0, i - 400):i], rel


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
