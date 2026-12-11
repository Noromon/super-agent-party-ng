# -*- coding: utf-8 -*-
"""S382 无痕对话：台账模块行为 + 全链路闸门静态钉。"""
import ast
import asyncio
import os
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.ephemeral as eph  # noqa: E402


class _Req:
    def __init__(self, ephemeral=False, cid="c1"):
        self.ephemeral = ephemeral
        self.conversation_id = cid
        self.is_quarantined = False


@pytest.fixture(autouse=True)
def _sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(eph, "TOOL_TEMP_DIR", str(tmp_path))
    eph._LEDGER.clear()
    eph._CONV_IDS.clear()
    tok = eph._EPHEMERAL.set("")
    yield
    eph._EPHEMERAL.reset(tok)
    eph._LEDGER.clear()
    eph._CONV_IDS.clear()


def test_no_context_track_is_noop():
    f = Path(eph.TOOL_TEMP_DIR) / "x.png"
    f.write_bytes(b"x")
    eph.track(str(f))
    assert f.exists()
    assert not eph._LEDGER
    assert not os.path.exists(eph._journal_path())


def test_arm_sets_quarantine_and_registers():
    r = _Req(ephemeral=True, cid="cX")
    tok = eph.arm(r)
    assert r.is_quarantined is True
    assert eph.is_ephemeral() is True
    assert eph.is_conv_ephemeral("cX")
    eph._EPHEMERAL.reset(tok)
    assert eph.is_ephemeral() is False
    # 非无痕请求：一切原样
    r2 = _Req(ephemeral=False)
    assert eph.arm(r2) is None
    assert r2.is_quarantined is False


def test_track_ledgers_and_journals():
    eph.arm(_Req(ephemeral=True, cid="c1"))
    f = Path(eph.TOOL_TEMP_DIR) / "gen.png"
    f.write_bytes(b"secret")
    eph.track(str(f))
    assert os.path.abspath(str(f)) in eph._LEDGER["c1"]
    assert "c1" in Path(eph._journal_path()).read_text(encoding="utf-8")


def test_purge_deletes_files_and_rows():
    eph.register_conv("c1")
    f = Path(eph.TOOL_TEMP_DIR) / "gen.png"
    f.write_bytes(b"secret")
    eph.arm(_Req(ephemeral=True, cid="c1"))
    eph.track(str(f))
    eph._EPHEMERAL.set("")
    assert eph.purge("c1") == 1
    assert not f.exists()
    assert not eph.is_conv_ephemeral("c1")
    assert not os.path.exists(eph._journal_path())
    assert eph.purge("c1") == 0  # 幂等


def test_purge_preserves_other_conv_journal():
    f1 = Path(eph.TOOL_TEMP_DIR) / "a.png"
    f1.write_bytes(b"a")
    f2 = Path(eph.TOOL_TEMP_DIR) / "b.png"
    f2.write_bytes(b"b")
    eph.arm(_Req(ephemeral=True, cid="c1"))
    eph.track(str(f1))
    eph._EPHEMERAL.set("c2")
    eph.track(str(f2))
    eph._EPHEMERAL.set("")
    eph.purge("c1")
    assert not f1.exists()
    assert f2.exists()  # 另一无痕会话不动
    assert "c2" in Path(eph._journal_path()).read_text(encoding="utf-8")


def test_purge_all_removes_everything():
    f = Path(eph.TOOL_TEMP_DIR) / "z.png"
    f.write_bytes(b"z")
    eph.arm(_Req(ephemeral=True, cid="c1"))
    eph.track(str(f))
    eph._EPHEMERAL.set("")
    assert eph.purge_all() == 1
    assert not f.exists()
    assert not eph._LEDGER
    assert not os.path.exists(eph._journal_path())


def test_sweep_journal_cleans_crash_residue():
    f = Path(eph.TOOL_TEMP_DIR) / "residue.png"
    f.write_bytes(b"r")
    with open(eph._journal_path(), "w", encoding="utf-8") as fh:
        fh.write("c1\t" + os.path.abspath(str(f)) + "\n")
    assert eph.sweep_journal() == 1
    assert not f.exists()
    assert not os.path.exists(eph._journal_path())
    assert eph.sweep_journal() == 0  # 无 journal 静默


def test_track_survives_to_thread():
    async def run():
        eph.arm(_Req(ephemeral=True, cid="c1"))
        f = Path(eph.TOOL_TEMP_DIR) / "t.png"
        await asyncio.to_thread(f.write_bytes, b"t")
        await asyncio.to_thread(eph.track, str(f))
    asyncio.run(run())
    assert os.path.abspath(str(Path(eph.TOOL_TEMP_DIR) / "t.png")) in eph._LEDGER["c1"]


def test_filter_rows():
    eph.register_conv("e1")
    rows = [{"id": "e1"}, {"id": "n1"}]
    out = eph.filter_rows(rows)
    assert out == [{"id": "n1"}]


# ---------- 静态钉：接线不可回退 ----------

def _src(rel):
    return (_ROOT / rel).read_text(encoding="utf-8-sig")


def test_server_wiring():
    s = _src("server.py")
    assert "ephemeral: bool = False" in s
    assert "_ephem.arm(request)" in s
    assert "_ephem.sweep_journal()" in s
    assert s.count("_ephem.filter_rows(") == 2  # 全量+delta 双保险
    assert "_ephem.arm_conv(" in s


def test_system_router_wiring():
    s = _src("py/routers/system.py")
    assert "/api/ephemeral/purge" in s
    assert "_ephem.purge_all()" in s


def test_persistence_gates():
    assert 'or _eph.is_ephemeral()' in _src("py/stream_engine.py")
    se = _src("py/stream_engine.py")
    tree = ast.parse(se)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == "_stream_finalize_jobs")
    stmts = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    assert isinstance(stmts[0], ast.If)  # 文档串后即闸（顶部第一执行语句）
    src_seg = ast.get_source_segment(se, stmts[0])
    assert "is_quarantined" in src_seg and "return" in src_seg
    ce = _src("py/complete_engine.py")
    assert "_eph.is_ephemeral()" in ce and "shadow_append" in ce
    ta = _src("py/task_anchor.py")
    assert "remember_anchor(cid, live)" in ta and "_eph.is_ephemeral()" in ta
    sp = _src("py/stream_prep.py")
    assert "_eph.is_ephemeral()" in sp


def test_track_points_present():
    for rel, needle in [
        ("py/routers/files.py", "_eph.track(destination)"),
        ("py/stream_engine.py", "_eph.track(desktop_img_path)"),
        ("py/stream_prep.py", "_eph.track(desktop_img_path)"),
        ("py/vision_tools.py", "_eph.track(dest)"),
        ("py/cdp_tool.py", "_eph.track(filePath)"),
        ("py/cdp_tool.py", "_eph.track(fp2)"),
        ("py/image_saver.py", "_eph.track(str(target))"),
        ("py/pollinations.py", "_eph.track(f\"{UPLOAD_FILES_DIR}/{image_id}.png\")"),
        ("py/comfyui_tool.py", "_eph.track(os.path.join(UPLOAD_FILES_DIR"),
    ]:
        assert needle in _src(rel), rel


def test_frontend_wiring():
    js = _src("static/js/methods/15_conversations.js")
    assert "convIsEphemeral(id)" in js and "toggleEphemeralChat()" in js
    assert "ephemeral: this.ephemeralMode || undefined" in js
    assert "filter(conv => !conv.ephemeral)" in js
    assert "!conv.ephemeral" in js
    assert "ephemeral: this.convIsEphemeral(this.conversationId)" in _src("static/js/methods/10_chat_stream.js")
    assert "/api/ephemeral/purge" in _src("static/js/methods/64_conversation_groups.js")
    assert "convIsEphemeral(this.conversationId)" in _src("static/js/methods/64_conversation_groups.js")
    assert "ephemeralMode: false" in _src("static/js/data/00_ui_core.js")
    for tpl in ("static/templates/page_chat_main.html", "static/templates/page_home.html"):
        t = _src(tpl)
        assert "toggleEphemeralChat()" in t and "fa-user-secret" in t
        assert "conv.ephemeral ? 'fa-solid fa-user-secret item-icon'" in t
    for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
        s = _src(loc)
        assert "ephemeralOnTip" in s and "ephemeralOffTip" in s


def test_group_memory_extract_skipped_for_ephemeral():
    js = _src("static/js/methods/64_conversation_groups.js")
    # 字符串序钉：guard 必须先于 fetch
    i_guard = js.find("convIsEphemeral(this.conversationId)) return")
    i_fetch = js.find("/api/group-memory/extract")
    assert 0 < i_guard < i_fetch
