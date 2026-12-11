# -*- coding: utf-8 -*-
"""S380: guest 页内 F12 回传——焦点在网页内容时宿主 window 收不到键的补路。

根因：handleKeyDown 挂宿主 window，焦点在 webview guest（独立渲染进程）时按键
不投递宿主——F12 只在"点过工具栏等宿主元素"后有效。修复：guest 预加载捕获阶段
监听 F12 → sendToHost('devtools-request') → handleWebviewIpcMessage 按
event.target DOM id（webview-{tabId}）定位标签 → _toggleTabDevtools。
三入口（工具栏/宿主 F12、guest 回传、右键菜单）收敛到单一 toggle 实现；
面板目标恒为该标签网页（非 SAP 宿主，用户裁决）。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))


def _read(rel):
    return (_ROOT / rel).read_text(encoding="utf-8")


def test_guest_preload_captures_f12():
    p = _read("static/js/webview-preload.js")
    assert "e.key === 'F12'" in p
    assert "sendToHost('devtools-request')" in p
    assert "e.preventDefault()" in p
    assert "}, true);" in p  # 捕获阶段，页面吞不掉


def test_host_branch_locates_tab_from_dom_id():
    js = _read("static/js/methods/98_browser_tabs.js")
    assert "event.channel === 'devtools-request'" in js
    assert "startsWith('webview-')" in js
    assert "this._toggleTabDevtools(tid)" in js


def test_three_entries_converge_on_single_toggle():
    js = _read("static/js/methods/98_browser_tabs.js")
    assert "_toggleTabDevtools(id)" in js
    assert "this._toggleTabDevtools(tab.id)" in js  # 工具栏/宿主 F12 入口
    r = _read("static/js/renderer.js")
    assert "this._toggleTabDevtools(tabId)" in r    # 右键菜单入口
    # 乐观翻转+错误不翻转的语义在单一实现内
    assert "out.startsWith('Error')" in js and "tab.devtoolsOpen = !tab.devtoolsOpen" in js


def test_host_f12_entry_intact():
    sc = _read("static/js/methods/58_shortcuts_input.js")
    assert "F12" in sc and "toggleTabDevToolsUI" in sc
    # 面板目标=标签网页而非 SAP 宿主：全局无任何宿主窗口 openDevTools 快捷键绑定
    assert "openDevTools({ mode" in _read("static/js/methods/98_browser_tabs.js")
