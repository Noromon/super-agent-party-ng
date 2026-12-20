# S401：联网工具总授权开关（默认开→任意网址放行）+ cwd 开关关时
# 写全局层专用配置。开关开=s393_gate 浏览器分支直接 return None；
# 开关关=落回 host 粒度（同 host 免审、换 host 仍送审）。
# cwd 开关关（无工作区）时 record_always_allow 写 globalAllowedTools，
# 不再返回错误。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s401"))

import pytest  # noqa: E402

from py import gov_gates  # noqa: E402


def _settings(web_search=None, cli=None):
    s = {"CLISettings": cli or {"engine": "local", "cc_path": "C:/ws", "enabled": True}}
    if web_search is not None:
        s["webSearch"] = web_search
    return s


@pytest.fixture(autouse=True)
def _clear_host_grants():
    gov_gates._HOST_GRANTS.clear()
    yield
    gov_gates._HOST_GRANTS.clear()


# ---------- s393_gate：开关开=直接 return None ----------

class TestSwitchOn:
    def test_private_host_switch_on_no_ask(self):
        # 默认开（webSearch 缺失亦按默认开）→ 私网目标直接放行
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://127.0.0.1:7860/x"},
                                _settings())
        assert r is None

    def test_private_host_switch_explicit_on(self):
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://192.168.1.1:8080/admin"},
                                _settings(web_search={"alwaysAllowWebTools": True}))
        assert r is None

    def test_tracked_family_switch_on(self):
        assert gov_gates.s393_gate("fill_form", {}, _settings(),
                                   page_url="http://127.0.0.1:7860/form") is None


# ---------- 开关关：落回 host 粒度 ----------

class TestSwitchOffHostScoped:
    def test_no_grant_still_asks(self):
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://127.0.0.1:7860/x"},
                                _settings(web_search={"alwaysAllowWebTools": False}))
        assert r and "私网" in r

    def test_same_host_granted_passes(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        assert gov_gates.s393_gate(
            "web_render", {"original_url": "http://127.0.0.1:7860/other"},
            _settings(web_search={"alwaysAllowWebTools": False})) is None

    def test_other_private_host_still_asks(self):
        gov_gates.record_host_grant("web_render", "127.0.0.1:7860")
        r = gov_gates.s393_gate("web_render",
                                {"original_url": "http://10.0.0.9:8080/admin"},
                                _settings(web_search={"alwaysAllowWebTools": False}))
        assert r and "私网" in r

    def test_tracked_family_host_scoped(self):
        gov_gates.record_host_grant("fill_form", "127.0.0.1:7860")
        assert gov_gates.s393_gate("fill_form", {}, _settings(
            web_search={"alwaysAllowWebTools": False}),
            page_url="http://127.0.0.1:7860/form") is None
        r = gov_gates.s393_gate("fill_form", {}, _settings(
            web_search={"alwaysAllowWebTools": False}),
            page_url="http://10.0.0.9/form")
        assert r and "私网" in r


# ---------- cwd 开关关：写全局层专用配置 ----------

class TestRecordAlwaysAllowNoWorkspace:
    def _run(self, tool_name, settings, cwd):
        import py.approval_exec as _ae
        saved = {}

        async def _save(s):
            saved["settings"] = s

        return asyncio.run(_ae.record_always_allow(
            tool_name, settings, cwd, _save)), saved

    def test_no_cwd_writes_global_layer(self):
        settings = {"globalAllowedTools": []}
        (ok, err), saved = self._run("web_render", settings, None)
        assert ok is True and err is None
        assert saved["settings"]["globalAllowedTools"] == ["web_render"]

    def test_no_cwd_dedup(self):
        settings = {"globalAllowedTools": ["web_render"]}
        (ok, _), _saved = self._run("web_render", settings, None)
        assert ok is True
        assert settings["globalAllowedTools"] == ["web_render"]  # 不重复追加

    def test_no_cwd_shell_tool_global_layer(self):
        # shell 工具在无 cwd 时同样写全局层（不查前缀，cwd 门控后无项目配置）
        settings = {}
        (ok, _), _saved = self._run("shell_tool_local", settings, None)
        assert ok is True
        assert settings["globalAllowedTools"] == ["shell_tool_local"]


# ---------- 源码钉：开关默认 + UI + cwd 门控 ----------

def test_switch_default_and_ui():
    core = open(os.path.join(_ROOT, "static", "js", "data", "00_ui_core.js"),
                encoding="utf-8").read()
    assert "alwaysAllowWebTools: true" in core  # 默认开
    tpl = open(os.path.join(_ROOT, "static", "templates", "page_toolkit.html"),
               encoding="utf-8").read()
    assert "webSearchSettings.alwaysAllowWebTools" in tpl
    assert "webSearchAlwaysAllow" in tpl
    for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
        assert "webSearchAlwaysAllow" in open(
            os.path.join(_ROOT, loc), encoding="utf-8").read()


def test_cwd_gated_on_cli_switch():
    src = open(os.path.join(_ROOT, "py", "approval_exec.py"),
               encoding="utf-8").read()
    # cwd 取值按 CLI 开关门控（关时残值不作数）
    assert 'if settings.get("CLISettings", {}).get("enabled") else None' in src
    # 无 cwd 时不再返回错误（全局层写入后返回 True）
    assert 'if not cwd:' in src
    assert "No working directory" not in src.split("if not cwd:")[1].split("def ")[0]
