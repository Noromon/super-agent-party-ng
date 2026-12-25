# S230：浏览器流程摩擦修复（evaluate_script 导航写护栏 / navigate_page 等待加载 / markdown 截断与清洗 / wait_for 措辞）
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.cdp_tool as cdp  # noqa: E402


def _read(*p):
    return ROOT.joinpath(*p).read_text(encoding="utf-8")


def _tool(name):
    for t in cdp.all_cdp_tools:
        if t.get("function", {}).get("name") == name:
            return t["function"]
    return None


def _capture(monkeypatch, ret="ok"):
    calls = []

    async def _vue(method, args=None, timeout=None):
        calls.append((method, args, timeout))
        return ret

    monkeypatch.setattr(cdp, "call_vue_method", _vue)
    return calls


# ---------------- P0: evaluate_script 导航写护栏 ----------------
# S429：evaluate_script 整体移除（裸 JS 执行面=历史滥用实锤点），
# S230 写护栏随之退役；本段只钉"工具本体与旧吞值话术都不再存在"。

def test_eval_script_fully_gone():
    src = _read("py", "cdp_tool.py")
    assert "Command scheduled" not in src
    assert "[Navigation scheduled]" not in src
    assert "async def evaluate_script" not in src
    assert '"name": "evaluate_script"' not in src
    assert not hasattr(cdp, "evaluate_script")


# ---------------- P1a: navigate_page 等待加载 ----------------

def test_navigate_default_timeout_8(monkeypatch):
    calls = _capture(monkeypatch)
    asyncio.run(cdp.navigate_page("url", "https://x.com"))
    assert calls[0][0] == "browserNavigate"
    assert calls[0][1] == ["url", "https://x.com", False, 8]
    assert calls[0][2] == 28  # t + 20


def test_navigate_timeout_zero_no_wait(monkeypatch):
    calls = _capture(monkeypatch)
    asyncio.run(cdp.navigate_page("reload", timeout=0))
    assert calls[0][1] == ["reload", None, False, 0]
    assert calls[0][2] == 20


def test_navigate_timeout_clamped(monkeypatch):
    calls = _capture(monkeypatch)
    asyncio.run(cdp.navigate_page("url", "https://x.com", timeout=999))
    assert calls[0][1][3] == 30
    assert calls[0][2] == 50


def test_navigate_schema_documents_timeout():
    fn = _tool("navigate_page")
    assert "timeout" in fn["parameters"]["properties"]
    desc = fn["description"]
    assert "WAITS" in desc and "timeout=0" in desc


def test_snapshot_schema_documents_partial():
    desc = _tool("take_snapshot")["description"]
    assert "PARTIAL" in desc or "partial" in desc


# ---------------- 渲染层 JS 接线（静态断言） ----------------

def test_js_wait_load_stop_wired():
    src = _read("static", "js", "methods", "80_webview_agent.js")
    assert "_waitLoadStop" in src
    assert "(loaded)" in src and "(still loading)" in src
    assert "page still loading" in src  # snapshot 尾注与 wait_for 措辞
    assert "Not found: " in src


def test_js_markdown_path_cleaning_and_cap():
    src = _read("static", "js", "methods", "80_webview_agent.js")
    assert "maxLen || 60000" in src
    assert "400000" in src
    assert "img[src^=" in src and "data:" in src
    assert src.count("AD_SOFT_SEL") >= 3  # 定义 + _applyAdblock + getPageHtml


def test_snapshot_no_hard_loading_error_for_agent_flow():
    # 快照路径不再有硬拒绝（getPageHtml 保留 isLoading 拒绝属预期，不计快照）
    src = _read("static", "js", "methods", "80_webview_agent.js")
    i = src.index("getWebviewSnapshot")
    seg = src[i:i + 600]
    assert 'return "Error: Page is loading..."' not in seg
