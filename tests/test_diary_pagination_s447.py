# -*- coding: utf-8 -*-
"""S447-A：日记列表客户端分页+五键导航（源码钉，纯前端）。"""
import io
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _read(*rel):
    return io.open(_ROOT.joinpath(*rel), encoding="utf-8-sig").read()


def test_data_fields():
    d = _read("static/js/data/60_cards_options.js")
    assert "diaryPage: 0" in d and "diaryPageLimit: 50" in d


def test_computed_paged():
    r = _read("static/js/renderer.js")
    assert "pagedDiaryEntries()" in r
    assert "this.filteredDiaryEntries" in r
    # 越界钳制
    seg = r[r.index("pagedDiaryEntries()"):]
    assert "Math.min(Math.max(0, this.diaryPage)" in seg[:400]


def test_methods():
    js = _read("static/js/methods/44_diary.js")
    for k in ("diaryPageCount", "diaryGoPage", "diaryGoFirst", "diaryGoLast",
              "diaryJumpPage", "diaryPageInfo"):
        assert k in js, k
    # 换本重置页 / 删空回退
    assert "this.diaryPage = 0;  // S447" in js
    assert "this.diaryPage = pages - 1" in js


def test_template_wiring():
    h = _read("static/templates/page_role.html")
    assert "v-for=\"entry in pagedDiaryEntries\"" in h
    assert "@input=\"diaryPage = 0\"" in h
    assert "diaryGoFirst()" in h and "diaryGoLast()" in h
    assert "diaryJumpPage" in h and ':value="diaryPage+1"' in h
    assert "diaryPageCount()" in h
    # S448：导航置顶——搜索 < 导航 < 时间流（不再滚到底才见）
    assert h.index("diarySearchQuery") < h.index("diaryGoFirst()")
    assert h.index("diaryGoFirst()") < h.index("v-for=\"entry in pagedDiaryEntries\"")
    # S448：日记页显示侧面滚动条
    assert 'class="page mcp-container diary-scrollable"' in h


def test_s448_side_scrollbar_css():
    css = _read("static/css/styles.css")
    assert ".page.diary-scrollable::-webkit-scrollbar" in css
    assert "display: block" in css[css.index(".page.diary-scrollable"):]
    assert "scrollbar-width: thin" in css
