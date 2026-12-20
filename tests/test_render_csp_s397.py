# S397：CSP 兼容的 DOM 提取——_wvExec 去 eval（宿主侧截断）+ renderOffscreenPage
# 抓取韧性（executeJavaScript 拒绝重试 + 加载中持续探测）+ reuse_partition
# 可选参数（复用同源可见标签分区，默认否）+ 错误诊断带 stage/code/desc。
import asyncio
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.cdp_tool as cdp  # noqa: E402


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _seg(src: str, start: str, end: str) -> str:
    i = src.find(start)
    assert i >= 0, f"not found: {start}"
    j = src.find(end, i)
    return src[i:j if j > 0 else len(src)]


def _patch(monkeypatch, targets, vue_return):
    async def _targets():
        return targets

    async def _vue(method, args=None, timeout=None):
        _vue.last_args = args
        _vue.last_timeout = timeout
        return vue_return

    monkeypatch.setattr(cdp, "get_targets", _targets)
    monkeypatch.setattr(cdp, "call_vue_method", _vue)
    return _vue


# ---------- 前端源码钉 ----------

def test_wvexec_no_eval_direct_execution():
    src = _read("static/js/methods/80_webview_agent.js")
    seg = _seg(src, "_wvExec(wv, script, maxLen)", "getPagesInfo()")
    assert "eval(" not in seg  # S397：CSP 无 'unsafe-eval' 时 eval 必抛，去掉后直执行
    assert "wv.executeJavaScript(script)" in seg


def test_wvexec_host_side_capping():
    src = _read("static/js/methods/80_webview_agent.js")
    seg = _seg(src, "_wvExec(wv, script, maxLen)", "getPagesInfo()")
    assert "__r.length > lim" in seg  # 宿主侧字符串截断（S106 语义保留）
    assert "JSON.stringify(__r)" in seg  # 对象序列化截断
    assert "S106 truncated" in seg


def test_render_offscreen_grab_retries_exec_rejection():
    src = _read("static/js/methods/80_webview_agent.js")
    seg = _seg(src, "renderOffscreenPage(url, opts)", "// --- 14.")
    assert "execKill" in seg  # 抓取改走重试包装
    assert "(attempt || 0) < 2" in seg  # 拒绝重试 2 次（导航中途瞬时失败）
    assert "setTimeout(r, 300)" in seg


def test_render_offscreen_probe_while_loading():
    src = _read("static/js/methods/80_webview_agent.js")
    seg = _seg(src, "renderOffscreenPage(url, opts)", "// --- 14.")
    assert "tries" not in seg  # 旧 5 次计数上限已移除
    assert "if (!wv.isLoading() && !stallSeen) finish" in seg
    assert "else setTimeout(probe, 800)" in seg  # 加载中持续探测到硬计时器


def test_render_offscreen_partition_reuse_optional():
    src = _read("static/js/methods/80_webview_agent.js")
    seg = _seg(src, "renderOffscreenPage(url, opts)", "// --- 14.")
    assert "opts.reusePartition" in seg
    assert "browserTabs" in seg  # 复用同源可见标签的分区
    assert "new URL(t.url).origin" in seg  # 按 origin 匹配同源标签
    assert "_part = _tab.partition" in seg


# ---------- Python 侧：reuse_partition 参数 + 错误诊断 ----------

def test_web_render_reuse_partition_default_false(monkeypatch):
    vue = _patch(monkeypatch, [{"t": 1}],
                 json.dumps({"ok": True, "title": "T", "finalUrl": "http://x/",
                             "html": "<p>Body</p>"}))
    asyncio.run(cdp.web_render("https://x.com"))
    assert vue.last_args[1]["reusePartition"] is False  # 默认否=现状


def test_web_render_reuse_partition_passed_through(monkeypatch):
    vue = _patch(monkeypatch, [{"t": 1}],
                 json.dumps({"ok": True, "title": "T", "finalUrl": "http://x/",
                             "html": "<p>Body</p>"}))
    asyncio.run(cdp.web_render("https://x.com", reuse_partition=True))
    assert vue.last_args[1]["reusePartition"] is True
    assert vue.last_args[0] == "https://x.com"  # URL 归一化不变


def test_web_render_signature_has_reuse_partition():
    assert "reuse_partition" in inspect.signature(cdp.web_render).parameters


def test_web_render_error_carries_stage_code_desc(monkeypatch):
    _patch(monkeypatch, [{"t": 1}],
           json.dumps({"ok": False, "error": "render timeout",
                       "stage": "dom-ready", "code": -3, "desc": "ERR_ABORTED"}))
    out = asyncio.run(cdp.web_render("https://x.com", timeout=30))
    assert out.startswith("[Fetch failed]")
    assert "stage=dom-ready" in out
    assert "code=-3" in out
    assert "desc=ERR_ABORTED" in out


def test_web_render_no_content_hint_mentions_reuse_partition(monkeypatch):
    _patch(monkeypatch, [{"t": 1}],
           json.dumps({"ok": False, "error": "no-content", "stage": "dom-ready"}))
    out = asyncio.run(cdp.web_render("https://x.com"))
    assert "reuse_partition" in out  # 登录墙诊断：复用可见标签分区
