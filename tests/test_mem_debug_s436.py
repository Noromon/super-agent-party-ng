# -*- coding: utf-8 -*-
"""S436: memorySettings.debug 观测开关（[MemDbg] 检索/写入日志）。"""
import io
import logging
import os
import sys
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s436_")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py.mem_debug import (  # noqa: E402
    backend_name, memdbg, memory_debug_on, preview, top_score,
)


def _s(debug=False, backend=None):
    ms = {"debug": debug}
    if backend:
        ms["backend"] = backend
    return {"memorySettings": ms}


class TestHelpers:
    def test_debug_on_nested_missing_safe(self):
        assert memory_debug_on(_s(True)) is True
        assert memory_debug_on(_s(False)) is False
        assert memory_debug_on({}) is False
        assert memory_debug_on(None) is False
        assert memory_debug_on({"memorySettings": None}) is False

    def test_preview_compress_and_truncate(self):
        assert preview("a\n b   c") == "a b c"
        assert preview("x" * 100, 80).startswith("x" * 80)
        assert preview("x" * 100, 80).endswith("…")
        assert preview(None) == ""

    def test_backend_name_default(self):
        assert backend_name({}) == "mem0"
        assert backend_name(_s(backend="sap_mem")) == "sap_mem"

    def test_top_score_shapes(self):
        assert top_score({"results": [{"score": 0.123456}]}) == 0.1235
        assert top_score([{"score": 0.5}]) == 0.5
        assert top_score({"results": []}) is None
        assert top_score(None) is None
        assert top_score({"results": [{"score": None}]}) is None


class TestMemdbg:
    def test_off_is_silent(self, caplog):
        with caplog.at_level(logging.DEBUG, logger="app"):
            memdbg(_s(False), "search", hits=3)
        assert caplog.records == []

    def test_on_emits_tagged_line(self, caplog):
        with caplog.at_level(logging.INFO, logger="app"):
            memdbg(_s(True), "search", backend="sap_mem", hits=3, top=None, err=None)
        line = caplog.records[-1].getMessage()
        assert line.startswith("[MemDbg] search")
        assert "backend=sap_mem" in line and "hits=3" in line
        assert "top=" not in line and "err=" not in line  # None 字段剔除


class TestCallSitePins:
    def _read(self, rel):
        return io.open(_ROOT / rel, encoding="utf-8-sig").read()

    def test_search_sites_instrumented(self):
        for rel in ("py/complete_engine.py", "py/stream_prep.py"):
            src = self._read(rel)
            assert '"search_error"' in src, rel
            assert "memdbg(settings" in src, rel
            assert "top=_mscore(relevant_memories)" in src, rel

    def test_add_sites_instrumented(self):
        for rel in ("py/complete_engine.py", "py/stream_engine.py"):
            assert '"add_done"' in self._read(rel), rel

    def test_frontend_switch_and_defaults(self):
        data = self._read("static/js/data/50_bots_translate.js")
        assert "debug: false," in data
        html = self._read("static/templates/page_chat_main.html")
        assert 'v-model="memorySettings.debug"' in html
        assert "memoryDebugLabel" in html

    def test_i18n_parity(self):
        for loc in ("zh-CN", "en-US"):
            assert "'memoryDebugLabel'" in self._read(f"static/js/locales/{loc}.js"), loc
