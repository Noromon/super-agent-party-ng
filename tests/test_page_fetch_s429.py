# S429：evaluate_script 整体移除 + 受限 page_fetch（同源只读 GET 接替正路）。
# 钉：schema 注册与族口径、实现层双重同源校验/协议解析/降级回落、
# 私网送审与 host grant 接通、名字在治理/白名单/前端面清场、内部桥 _page_exec 保留。
import asyncio
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s429"))

from py import cdp_tool, gov_gates  # noqa: E402
from py.cdp_tool import page_fetch  # noqa: E402
from py.tool_hooks import _s393_approval  # noqa: E402


def _settings(mode="default"):
    return {"CLISettings": {"engine": "local", "cc_path": "C:/ws"},
            "localEnvSettings": {"permissionMode": mode}}


def _sent(s):
    return isinstance(s, str) and s.startswith('{"__sap_approval_v1__":1,')


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _fake_vue(monkeypatch, pages_info, ret, calls):
    async def _vue(method, args=None, timeout=None, **kw):
        if method == "getPagesInfo":
            if isinstance(pages_info, Exception):
                raise pages_info
            return pages_info
        calls.append((method, args))
        return ret
    monkeypatch.setattr(cdp_tool, "call_vue_method", _vue)


def _live(url):
    return json.dumps([{"id": 1, "index": 0, "url": url, "active": True}])


# ---------- schema/注册面 ----------

def test_schema_and_family_registration():
    names = [t["function"]["name"] for t in cdp_tool.all_cdp_tools]
    assert "page_fetch" in names
    assert "evaluate_script" not in names
    assert gov_gates._BROWSER_URL_PARAM_TOOLS.get("page_fetch") == "url"
    assert gov_gates._registered_covered("page_fetch")  # 族归属→default_gate 兜底不误弹
    src = _read("py", "tool_hooks.py")
    assert '"page_fetch": page_fetch' in src
    assert '"evaluate_script"' not in src


def test_tool_name_purged_everywhere():
    for parts in (("py", "diary_engine.py"), ("py", "stream_prep.py"),
                  ("static", "js", "methods", "44_diary.js")):
        assert "evaluate_script" not in _read(*parts), parts
    assert not hasattr(cdp_tool, "evaluate_script")
    assert hasattr(cdp_tool, "_page_exec")  # Vue 桥保留=仅内部（web_search_browser）


# ---------- 实现行为（Vue 桥 monkeypatch，全离线） ----------

def test_same_origin_ok(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://host.test/list"),
              'S429F|200|application%2Fjson|{"ok":1}', calls)
    out = asyncio.run(page_fetch("https://host.test/api/x"))
    assert out.startswith("[page_fetch] HTTP 200 ctype=application/json")
    assert '{"ok":1}' in out
    assert calls and calls[0][0] == "pageFetch" and calls[0][1][0] == "https://host.test/api/x"


def test_body_pipe_preserved(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://host.test/"),
              "S429F|200|text%2Fplain|a|b|c", calls)
    out = asyncio.run(page_fetch("https://host.test/t"))
    assert out.endswith("a|b|c")  # split("|",3)：body 内竖线不吞


def test_cross_origin_refused_before_vue(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://public.example/"), "S429F|200||x", calls)
    out = asyncio.run(page_fetch("http://127.0.0.1:8188/sdapi/v1/txt2img"))
    assert "不同源" in out and calls == []  # 公网页→本机端点轴被结构性堵死


def test_port_mismatch_refused(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://host.test/"), "S429F|200||x", calls)
    assert "不同源" in asyncio.run(page_fetch("https://host.test:8443/api"))
    assert calls == []


def test_no_active_tab(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, "[]", "S429F|200||x", calls)
    assert "无法确定当前页面" in asyncio.run(page_fetch("https://host.test/api"))


def test_ipc_fail_falls_back_to_tracked(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, RuntimeError("ipc"), 'S429F|200|text%2Fplain|body', calls)
    old = cdp_tool.s393_last_page_url()
    try:
        cdp_tool._s393_track("https://host.test/")
        out = asyncio.run(page_fetch("https://host.test/api"))
        assert out.startswith("[page_fetch] HTTP 200")
    finally:
        cdp_tool._S393_PAGE_URL["url"] = old


def test_page_side_error_passthrough(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://host.test/"),
              "S429E|cross-origin: null vs https://host.test", calls)
    assert "cross-origin" in asyncio.run(page_fetch("https://host.test/api"))


def test_non_http_scheme_refused(monkeypatch):
    calls = []
    _fake_vue(monkeypatch, _live("https://host.test/"), "S429F|200||x", calls)
    assert "http(s)" in asyncio.run(page_fetch("file:///C:/secrets"))
    assert calls == []


# ---------- 治理：送审 + host grant 接通（治"弹窗无限"病） ----------

def test_private_target_asks_public_silent():
    s = _s393_approval("page_fetch", {"url": "http://127.0.0.1:8188/api"}, _settings())
    assert _sent(s) and json.loads(s)["tool_name"] == "page_fetch"
    assert _s393_approval("page_fetch", {"url": "https://example.com/api"}, _settings()) is None


def test_host_grant_roundtrip():
    grants = gov_gates._HOST_GRANTS
    saved = set(grants)
    try:
        grants.discard(("page_fetch", "127.0.0.1:8188"))
        assert gov_gates.s393_gate("page_fetch", {"url": "http://127.0.0.1:8188/a"},
                                   _settings())  # 未批=送审
        gov_gates.record_host_grant("page_fetch", "127.0.0.1:8188")
        assert gov_gates.s393_gate("page_fetch", {"url": "http://127.0.0.1:8188/b"},
                                   _settings()) is None  # 批过=同 host 免审
        assert gov_gates.s393_gate("page_fetch", {"url": "http://127.0.0.1:7860/c"},
                                   _settings())  # 换端口=不同服务仍送审
    finally:
        grants.clear()
        grants.update(saved)


def test_double_allow_switch_releases_private():
    st = _settings()
    st["webSearch"] = {"alwaysAllowWebTools": True, "alwaysAllowWebToolsPrivate": True}
    assert gov_gates.s393_gate("page_fetch", {"url": "http://127.0.0.1:8188/a"}, st) is None
