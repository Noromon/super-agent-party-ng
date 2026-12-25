# S406（重构自 S401）：联网工具双免审开关 + 私网判定加固。
# 开关1 alwaysAllowWebTools（默认开=公网免审；公网本就不触 V15）+
# 开关2 alwaysAllowWebToolsPrivate（默认关，仅开关1 开时生效=内网亦免审）。
# 私网/内网目标：默认送审，仅"开关1∧开关2 同开"才免审；host 授权仍会话内生效。
# 私网判定 fail-closed 加固：括号 IPv6 [::1]/裸 IPv6/zone-id/链路本地/未指定址，
# 且 web_render 裸 host（无 scheme）也识别内网。
# 另保留 S401 cwd 开关关时 record_always_allow 写全局层专用配置。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s406"))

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


# ---------- 私网目标免审需双开关同开（四象限） ----------

class TestPrivateNeedsBothSwitches:
    def _private(self, web):
        return gov_gates.s393_gate("web_render",
                                   {"original_url": "http://127.0.0.1:7860/x"},
                                   _settings(web_search=web))

    def test_q1_default_no_key_asks(self):
        # 迁移安全：webSearch 无键=开关1 开、开关2 关 → 私网仍送审（修 S401 fail-open）
        r = self._private(None)
        assert r and "私网" in r

    def test_q1_s1on_s2off_asks(self):
        r = self._private({"alwaysAllowWebTools": True})
        assert r and "私网" in r

    def test_q2_both_on_passes(self):
        assert self._private({"alwaysAllowWebTools": True,
                              "alwaysAllowWebToolsPrivate": True}) is None

    def test_q3_s1off_s2on_asks(self):
        # 开关2 仅在开关1 开时生效：开关1 关 → 内网仍送审
        r = self._private({"alwaysAllowWebTools": False, "alwaysAllowWebToolsPrivate": True})
        assert r and "私网" in r

    def test_q4_both_off_asks(self):
        r = self._private({"alwaysAllowWebTools": False})
        assert r and "私网" in r

    def test_public_never_asks(self):
        # 公网目标：V15 不拦，任意开关组合都放行（用字面公网 IP 避免 DNS 依赖）
        for web in (None, {"alwaysAllowWebTools": True}, {"alwaysAllowWebTools": False},
                    {"alwaysAllowWebTools": True, "alwaysAllowWebToolsPrivate": True}):
            assert gov_gates.s393_gate("web_render",
                                       {"original_url": "http://8.8.8.8/page"},
                                       _settings(web_search=web)) is None


class TestTrackedFamilyFollowsBothSwitches:
    def _fill(self, page_url, web):
        return gov_gates.s393_gate("fill_form", {}, _settings(web_search=web), page_url=page_url)

    def test_default_asks_private_page(self):
        r = self._fill("http://127.0.0.1:7860/form", None)
        assert r and "私网" in r

    def test_both_on_passes(self):
        assert self._fill("http://127.0.0.1:7860/form",
                          {"alwaysAllowWebTools": True, "alwaysAllowWebToolsPrivate": True}) is None

    def test_same_host_grant_passes_even_when_gated(self):
        gov_gates.record_host_grant("fill_form", "127.0.0.1:7860")
        assert self._fill("http://127.0.0.1:7860/form", None) is None

    def test_other_private_host_still_asks(self):
        gov_gates.record_host_grant("fill_form", "127.0.0.1:7860")
        r = self._fill("http://10.0.0.9/form", None)
        assert r and "私网" in r


# ---------- 私网字面量加固（S406b） ----------

class TestPrivateLiteralHardening:
    @pytest.mark.parametrize("h", [
        "127.0.0.1", "[::1]", "[::1]:7860", "::1", "::", "localhost", "localhost:3000",
        "192.168.1.1", "10.0.0.9", "172.16.0.1", "169.254.169.254", "fc00::1",
        "fe80::1", "0.0.0.0",
    ])
    def test_internal_literal_is_private(self, h):
        assert gov_gates.host_is_private(h)

    @pytest.mark.parametrize("h", ["8.8.8.8", "1.1.1.1"])
    def test_public_literal_not_private(self, h):
        assert not gov_gates.host_is_private(h)

    def test_web_render_bare_host_detected(self):
        # web_render original_url 裸 host（无 scheme）也必须识别内网
        r = gov_gates.s393_gate("web_render", {"original_url": "127.0.0.1:7860/admin"}, _settings())
        assert r and "私网" in r

    def test_ipv6_loopback_gate_asks(self):
        # 默认开关下 [::1] 内网仍送审（曾被括号 IPv6 解析绕过）
        r = gov_gates.s393_gate("navigate_page", {"url": "http://[::1]:7860/"}, _settings())
        assert r and "私网" in r

    def test_page_fetch_ipv6_hits_private(self):
        # S429：evaluate_script 已移除；page_fetch url 含 [::1] 走 URL 参数族口径识别私网
        r = gov_gates.s393_gate("page_fetch", {"url": "http://[::1]:8188/sdapi/v1/txt2img"}, _settings())
        assert r and "私网" in r


# ---------- S407(V15 补全)：读页/操作页全族按跟踪页私网送审 ----------

class TestV15ReadPageFamilyGated:
    @pytest.mark.parametrize("tool", [
        "get_page_markdown", "take_screenshot", "collect_list",
        "scroll_and_find", "press_key", "remove_element",
    ])
    def test_private_page_asks_by_default(self, tool):
        # 默认开关下，读页族在私网跟踪页送审（堵 get_page_markdown 换工具白嫖）
        r = gov_gates.s393_gate(tool, {}, _settings(), page_url="http://127.0.0.1:7860/x")
        assert r and "私网" in r, tool

    @pytest.mark.parametrize("tool", [
        "get_page_markdown", "take_screenshot", "collect_list",
    ])
    def test_public_page_passes(self, tool):
        # 公网跟踪页：browser_gate=False，读页族照常放行（不受补全影响）
        assert gov_gates.s393_gate(tool, {}, _settings(),
                                   page_url="http://8.8.8.8/x") is None, tool

    @pytest.mark.parametrize("tool", ["get_page_markdown", "take_screenshot"])
    def test_both_switches_open_passes(self, tool):
        assert gov_gates.s393_gate(tool, {}, _settings(
            web_search={"alwaysAllowWebTools": True, "alwaysAllowWebToolsPrivate": True}),
            page_url="http://127.0.0.1:7860/x") is None, tool


# ---------- cwd 开关关：写全局层专用配置（S401 保留） ----------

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
        settings = {}
        (ok, _), _saved = self._run("shell_tool_local", settings, None)
        assert ok is True
        assert settings["globalAllowedTools"] == ["shell_tool_local"]


# ---------- 源码钉：双开关默认 + UI + cwd 门控 ----------

def test_switch_default_and_ui():
    core = open(os.path.join(_ROOT, "static", "js", "data", "00_ui_core.js"),
                encoding="utf-8").read()
    assert "alwaysAllowWebTools: true" in core  # 开关1 默认开
    assert "alwaysAllowWebToolsPrivate: false" in core  # 开关2 默认关
    tpl = open(os.path.join(_ROOT, "static", "templates", "page_toolkit.html"),
               encoding="utf-8").read()
    assert "webSearchSettings.alwaysAllowWebTools" in tpl
    assert "webSearchSettings.alwaysAllowWebToolsPrivate" in tpl
    # 开关2 依赖开关1（disabled 绑定）
    assert ":disabled=\"!webSearchSettings.alwaysAllowWebTools\"" in tpl
    for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
        text = open(os.path.join(_ROOT, loc), encoding="utf-8").read()
        assert "webSearchAlwaysAllow" in text
        assert "webSearchAlwaysAllowPrivate" in text


def test_cwd_gated_on_cli_switch():
    src = open(os.path.join(_ROOT, "py", "approval_exec.py"),
               encoding="utf-8").read()
    # cwd 取值按 CLI 开关门控（关时残值不作数）
    assert 'if settings.get("CLISettings", {}).get("enabled") else None' in src
    # 无 cwd 时不再返回错误（全局层写入后返回 True）
    assert 'if not cwd:' in src
    assert "No working directory" not in src.split("if not cwd:")[1].split("def ")[0]
