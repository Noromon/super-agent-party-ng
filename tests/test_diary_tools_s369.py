# -*- coding: utf-8 -*-
"""S369 pins：日记低权限白名单补漏（Bing_search 被拦事故）+ 前端候选/预填 + 漂移双钉。"""
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]  # site-packages py.py shim 让位给仓库包

from py.diary_engine import DIARY_ALLOWED_TOOLS  # noqa: E402

_JS = (_ROOT / "static" / "js" / "methods" / "44_diary.js").read_text(encoding="utf-8")
_PAGE = (_ROOT / "static" / "templates" / "page_role.html").read_text(encoding="utf-8")


def _hook_names():
    """tool_hooks 注册表键名（正则解析 _srv()._TOOL_HOOKS 块）。"""
    src = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")
    i = src.index("_srv()._TOOL_HOOKS = {")
    seg = src[i:]
    m = re.search(r"\n    \}\n", seg)
    seg = seg[:m.start()] if m else seg
    return set(re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:', seg))


def test_blocked_tools_present():
    """确诊钉：searchEngine=bing 被拦 + S255/S269 网页阅读族入名单。"""
    for n in ("Bing_search", "youcom_search", "browser_lookup",
              "web_render", "get_page_markdown", "scroll_and_find",
              "collect_list", "network_watch"):
        assert n in DIARY_ALLOWED_TOOLS, n


def test_whitelist_all_registered():
    """漂移钉①：白名单不得含注册表外幽灵名（改名/漏注册即红）。"""
    hooks = _hook_names()
    dead = [n for n in DIARY_ALLOWED_TOOLS if n not in hooks]
    assert dead == [], dead


def test_js_options_in_sync():
    """漂移钉②：前端 DIARY_TOOL_OPTIONS 与 Python 名单集合相等。"""
    m = re.search(r"const DIARY_TOOL_OPTIONS = \[(.*?)\];", _JS, re.S)
    assert m, "DIARY_TOOL_OPTIONS not found in 44_diary.js"
    names = set(re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"', m.group(1)))
    assert names == set(DIARY_ALLOWED_TOOLS), \
        sorted(names ^ set(DIARY_ALLOWED_TOOLS))


def test_ui_candidates_and_prefill():
    assert "diaryToolOptionsList()" in _PAGE          # 候选项 v-for
    assert "v-for=\"t in diaryToolOptionsList()\"" in _PAGE
    assert "diaryToolOptionsList" in _JS               # 方法存在
    assert "DIARY_TOOL_OPTIONS.slice()" in _JS         # custom 预填
    assert "allow-create" in _PAGE                     # 自由输入保留
