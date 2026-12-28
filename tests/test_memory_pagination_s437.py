# -*- coding: utf-8 -*-
"""S437: 记忆列表服务端分页（limit/offset/q + total）。

事故口径：GET /memory/{id} 每次全量吐全部条目（实测数千行），前端 el-table
无上限一次渲染 → 打开记忆编辑弹窗卡顿。修复=路由可选 limit/offset/q（三参
全无保留旧全量 List 契约；任一存在返回 {results,total,offset,limit,query}），
前端 50 条/页 + 文本过滤 + 翻页后删除回退空页。
"""
import asyncio
import io
import os
import sys
import tempfile
from pathlib import Path

os.environ["SAP_DATA_DIR"] = tempfile.mkdtemp(prefix="sap_s437_")

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import pytest  # noqa: E402

import py.llm_gate as llm_gate  # noqa: E402
import py.routers.memories as mem_ep  # noqa: E402


class _FakeM0:
    def __init__(self, n=120):
        self._n = n

    def get_all(self, user_id=None, limit=None):
        return {"results": [
            {"id": f"u{i}", "memory": f"alpha entry {i}" if i % 3 else f"Beta CAT {i}",
             "created_at": "2026-01-01T00:00:00", "updated_at": None}
            for i in range(self._n)
        ]}


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr(llm_gate, "get_mem0_instance", lambda mid, cm, st: _FakeM0())
    monkeypatch.setattr(llm_gate, "get_memory_backend", lambda mid, cm, st: _FakeM0())

    async def fake_load():
        return {"memories": [{"id": "mid1", "providerId": "p"}]}
    monkeypatch.setattr(mem_ep, "load_settings", fake_load)


def _get(**kw):
    return asyncio.run(mem_ep.read_memory("mid1", **kw))


class TestBackendContract:
    def test_no_params_keeps_legacy_list(self, env):
        out = _get()
        assert isinstance(out, list) and len(out) == 120
        assert [r["idx"] for r in out[:3]] == [0, 1, 2]

    def test_paged_dict_shape(self, env):
        out = _get(limit=50, offset=0)
        assert set(out) == {"results", "total", "offset", "limit", "query"}
        assert out["total"] == 120 and len(out["results"]) == 50
        assert out["results"][0]["idx"] == 0

    def test_offset_second_page_idx_global(self, env):
        out = _get(limit=50, offset=50)
        assert len(out["results"]) == 50
        assert out["results"][0]["idx"] == 50 and out["results"][-1]["uuid"] == "u99"

    def test_tail_page_truncated(self, env):
        out = _get(limit=50, offset=100)
        assert len(out["results"]) == 20

    def test_limit_clamped(self, env):
        assert _get(limit=99999)["limit"] == 1000
        assert _get(limit=-5)["limit"] == 0

    def test_q_filters_before_total(self, env):
        out = _get(q="beta cat", limit=10)
        assert out["total"] == 40  # i%3==0 → 40 条
        assert all("beta cat" in r["text"].lower() for r in out["results"])

    def test_q_paged_combo(self, env):
        out = _get(q="beta cat", limit=10, offset=35)
        assert out["total"] == 40 and len(out["results"]) == 5

    def test_empty_query_string_keeps_all(self, env):
        out = _get(limit=50, q="")
        assert out["total"] == 120


class TestFrontendPins:
    def _read(self, *rel):
        return io.open(_ROOT.joinpath(*rel), encoding="utf-8-sig").read()

    def test_vector_logs_uses_paged_api(self):
        js = self._read("static/js/methods/94_vector_logs.js")
        assert "vectorGoPage" in js and "vectorDoSearch" in js
        assert "limit=${this.vectorPageLimit}&offset=" in js
        assert "data.results" in js and "data.total" in js
        # 删除空页回退
        assert "vectorGoPage(this.vectorPage - 1)" in js

    def test_s446_pager_methods(self):
        js = self._read("static/js/methods/94_vector_logs.js")
        for k in ("vectorJumpPage", "vectorPageCount", "vectorGoFirst", "vectorGoLast"):
            assert k in js, k

    def test_data_fields_declared(self):
        data = self._read("static/js/data/60_cards_options.js")
        for k in ("vectorPage: 0", "vectorPageLimit: 50", "vectorTotal: 0", "vectorQuery: ''"):
            assert k in data

    def test_dialog_has_pager_controls(self):
        html = self._read("static/templates/page_role.html")
        assert "memorySearchPlaceholder" in html
        assert "vectorGoPage(vectorPage-1)" in html and "vectorGoPage(vectorPage+1)" in html

    def test_s446_five_key_layout(self):
        html = self._read("static/templates/page_role.html")
        # 五键+跳转+可达性：搜索独占行在前，导航行 flex-wrap 在后
        assert "vectorGoFirst()" in html and "vectorGoLast()" in html
        assert "fa-angles-left" in html and "fa-angles-right" in html
        assert "vectorJumpPage" in html and ':value="vectorPage+1"' in html
        assert "vectorPageCount()" in html
        assert "flex-wrap:wrap" in html
        assert html.index("vectorDoSearch") < html.index("vectorGoFirst")
        # 旧同行固定宽布局不得回归（搜索框不得再带定宽与按钮同行）
        assert 'style="width:240px"' not in html

    def test_i18n_keys_parity(self):
        for loc in ("zh-CN", "en-US"):
            s = self._read("static/js/locales", f"{loc}.js")
            assert "'memorySearchPlaceholder'" in s, loc
            assert "'memoryPageInfo'" in s, loc
            for k in ("'firstPage'", "'lastPage'", "'prevPage'", "'nextPage'"):
                assert k in s, (loc, k)
