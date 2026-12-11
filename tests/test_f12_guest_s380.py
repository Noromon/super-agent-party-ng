# -*- coding: utf-8 -*-
"""S380→S381: webview 内 F12 呼出该标签 DevTools（主进程截胡架构）。

演进：S380 guest preload 捕获回传在实机不吃键（焦点/时序远程不可证因素）→
S381 改主进程 app.on('web-contents-created') 内的 before-input-event：
type=='webview' 的 keyDown F12 → input.preventDefault（guest 页看不到键，无双路
重复）→ hostWebContents.send('devtools-request') → renderer 守卫
(activeMenu==='ai-browser' && currentTab.url) → _toggleTabDevtools。
面板目标恒为该标签网页（非 SAP 宿主，用户裁决）。preload 侧 F12 监听必须
保持缺席（反向钉）：双路同开会造成"开了又关"。
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))


def _read(rel):
    return (_ROOT / rel).read_text(encoding="utf-8")


def test_main_process_intercepts_guest_f12():
    m = _read("main.js")
    assert "contents.getType() === 'webview'" in m
    assert "key === 'F12'" in m
    assert "input.preventDefault = true" in m
    assert "contents.hostWebContents" in m
    assert "host.send('devtools-request')" in m


def test_renderer_guarded_toggle():
    r = _read("static/js/renderer.js")
    assert "on('devtools-request'" in r
    assert "this.activeMenu !== 'ai-browser'" in r
    assert "this._toggleTabDevtools(tab.id)" in r


def test_no_double_path_in_preload_or_tag():
    # S381 反向钉：guest/preload 与 webview ipc-message 均不得再造 F12 通道
    p = _read("static/js/webview-preload.js")
    assert "devtools-request" not in p
    assert "e.key === 'F12'" not in p
    js = _read("static/js/methods/98_browser_tabs.js")
    assert "event.channel === 'devtools-request'" not in js


def test_three_entries_converge_on_single_toggle():
    js = _read("static/js/methods/98_browser_tabs.js")
    assert "_toggleTabDevtools(id)" in js
    assert "this._toggleTabDevtools(tab.id)" in js  # 工具栏/宿主 F12 入口
    # 乐观翻转+错误不翻转的语义在单一实现内
    assert "out.startsWith('Error')" in js and "tab.devtoolsOpen = !tab.devtoolsOpen" in js


def test_host_f12_entry_intact():
    sc = _read("static/js/methods/58_shortcuts_input.js")
    assert "F12" in sc and "toggleTabDevToolsUI" in sc
    # 面板目标=标签网页而非 SAP 宿主：切换实现走 webview 元素 API
    assert "openDevTools({ mode" in _read("static/js/methods/98_browser_tabs.js")
