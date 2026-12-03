# -*- coding: utf-8 -*-
"""S365 pins: /new archives instead of destroying (M5 wiring gap), clear
archives first, and the append-only bot_transcript shadow survives context
compaction overwrites. Also source-level pins for the wiring points."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py shim 让位给仓库包

from test_row_store import load_gs  # noqa: E402

import py.bot_transcript as bt  # noqa: E402


def M(t):
    return {"role": "user", "content": t}


class TestTranscriptDelta:
    def test_all_new(self):
        assert bt.transcript_delta([], [M("a"), M("b")]) == \
            [json.dumps(M("a"), ensure_ascii=False), json.dumps(M("b"), ensure_ascii=False)]

    def test_fully_recorded_noop(self):
        stored = [bt._dump(M("a")), bt._dump(M("b"))]
        assert bt.transcript_delta(stored, [M("a"), M("b")]) == []

    def test_tail_append(self):
        stored = [bt._dump(M("a"))]
        assert bt.transcript_delta(stored, [M("a"), M("b")]) == \
            [json.dumps(M("b"), ensure_ascii=False)]

    def test_compaction_shrink_keeps_new_tail(self):
        stored = [bt._dump(M(x)) for x in "abcd"]
        cur = [{"role": "user", "is_compact_summary": True, "content": "【对话摘要·已压缩】..."},
               M("c"), M("d"), M("e")]
        assert bt.transcript_delta(stored, cur) == [json.dumps(M("e"), ensure_ascii=False)]

    def test_invalid_entries_skipped(self):
        assert bt.transcript_delta([], [{}, "junk", None, M("ok")]) == \
            [json.dumps(M("ok"), ensure_ascii=False)]

    def test_reset_starts_fresh_append(self):
        stored = [bt._dump(M("old1")), bt._dump(M("old2"))]
        out = bt.transcript_delta(stored, [M("new1"), M("new2")])
        assert len(out) == 2 and "new1" in out[0]


class TestShadowMaintain:
    def _setup(self, tmp_path):
        gs = load_gs(tmp_path)
        bt.COVS_PATH = gs.COVS_PATH
        return gs

    def test_append_then_idempotent(self, tmp_path):
        gs = self._setup(tmp_path)

        async def scenario():
            await gs.save_bot_conv("bot:xmpp:a@x", [M("1"), M("2")])
            assert await bt.maintain("bot:xmpp:a@x", [M("1"), M("2")]) == 2
            assert await bt.maintain("bot:xmpp:a@x", [M("1"), M("2")]) == 0
            assert [m["content"] for m in await bt.load_bot_transcript("bot:xmpp:a@x")] == ["1", "2"]
        asyncio.run(scenario())

    def test_compaction_never_rewrites_shadow(self, tmp_path):
        gs = self._setup(tmp_path)

        async def scenario():
            await gs.save_bot_conv("bot:xmpp:a@x", [M("1"), M("2"), M("3")])
            await bt.maintain("bot:xmpp:a@x", [M("1"), M("2"), M("3")])
            shrunk = [{"role": "user", "is_compact_summary": True, "content": "摘要"},
                      M("3"), M("4")]
            assert await bt.maintain("bot:xmpp:a@x", shrunk) == 1
            got = [m["content"] for m in await bt.load_bot_transcript("bot:xmpp:a@x")]
            assert got == ["1", "2", "3", "4"]   # 摘要不入影子；原始全程保留
        asyncio.run(scenario())

    def test_empty_noop(self, tmp_path):
        self._setup(tmp_path)
        assert asyncio.run(bt.maintain("bot:xmpp:a@x", [])) == 0
        assert asyncio.run(bt.load_bot_transcript("bot:xmpp:missing")) == []


class TestClearArchivesS365:
    """Endpoint-level: clear must move content into an archive row, not shred."""

    @pytest.fixture()
    def patched_gs(self, tmp_path, monkeypatch):
        import py.get_setting as g
        monkeypatch.setattr(g, "COVS_PATH", str(tmp_path / "covs.db"))
        monkeypatch.setattr(g, "_covs_db_init_done", False)
        return g

    def test_clear_active_archives(self, patched_gs):
        from py.routers.bot_conversations import clear_bot_conversation

        async def scenario():
            await patched_gs.save_bot_conv("bot:xmpp:a@x", [M("precious")])
            res = await clear_bot_conversation({"id": "bot:xmpp:a@x"})
            assert res["success"] is True
            assert await patched_gs.load_bot_conv("bot:xmpp:a@x") == []
            arch = [it for it in await patched_gs.list_bot_convs() if it["archived"]]
            assert len(arch) == 1 and arch[0]["count"] == 1
        asyncio.run(scenario())

    def test_clear_empty_creates_no_archive(self, patched_gs):
        from py.routers.bot_conversations import clear_bot_conversation

        async def scenario():
            await patched_gs.save_bot_conv("bot:xmpp:a@x", [])
            assert (await clear_bot_conversation({"id": "bot:xmpp:a@x"}))["success"] is True
            assert [it for it in await patched_gs.list_bot_convs() if it["archived"]] == []
        asyncio.run(scenario())

    def test_clear_archive_row_truly_wipes(self, patched_gs):
        from py.routers.bot_conversations import clear_bot_conversation

        async def scenario():
            await patched_gs.save_bot_conv("bot:xmpp:a@x::123", [M("old")])
            assert (await clear_bot_conversation({"id": "bot:xmpp:a@x::123"}))["success"] is True
            assert await patched_gs.load_bot_conv("bot:xmpp:a@x::123") == []
        asyncio.run(scenario())


class TestWiringPins:
    def test_xmpp_new_archives(self):
        src = open("py/xmpp_client.py", encoding="utf-8").read()
        assert "async def _archive_and_reset" in src
        assert src.count("await self._archive_and_reset(frm)") == 2
        # 旧的裸清空持久化路径必须消失（quickRestart 与统一 reset 两分支）
        assert "self.memoryList[frm] = []\n            await self._persist_conv(frm)" not in src
        assert "self.memoryList[frm] = []\n                    await self._persist_conv(frm)" not in src
        assert "RESET_ARCHIVED_MSG_ZH" in src

    def test_reset_archived_messages_defined(self):
        from py import shortcut_commands as sc
        assert sc.RESET_ARCHIVED_MSG_ZH and sc.RESET_ARCHIVED_MSG_EN

    def test_transcript_endpoint_and_bypass(self):
        rsrc = open("py/routers/bot_conversations.py", encoding="utf-8").read()
        assert '/bot_conversation/transcript' in rsrc
        xsrc = open("py/xmpp_client.py", encoding="utf-8").read()
        assert "bot_transcript.maintain" in xsrc
        gsrc = open("py/get_setting.py", encoding="utf-8").read()
        assert "CREATE TABLE IF NOT EXISTS bot_transcript" in gsrc

    def test_frontend_full_view_wired(self):
        js = open("static/js/methods/51_bots_conversations.js", encoding="utf-8").read()
        assert "switchBotDetailMode" in js and "botConvRecovered" in js
        assert "/bot_conversation/transcript" in js
        for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
            s = open(loc, encoding="utf-8").read()
            for k in ("xmppSessRecovered", "xmppSessViewActive", "xmppSessViewFull"):
                assert "'%s'" % k in s, (loc, k)
