# -*- coding: utf-8 -*-
"""S424：基建代理 vs agent 工具/浏览器代理彻底分离。

- 单元：tool_egress / tool_requests_proxies 三挡位（force/optin/direct）语义矩阵。
- 静态：get_image_base64 / vision_tools / web_search / cdp 预检 / server 下发
  全部改走 agent 工具挡位；基建路径（server boot / pollinations / weather）保持
  active_proxy 不被误改；前端新增独立 agentProxy/agentProxyMode 字段与默认值。
"""
import io
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("SAP_DATA_DIR", tempfile.mkdtemp(prefix="sap_s424_"))

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.proxy_util as pu  # noqa: E402


def _read(*p):
    return io.open(_ROOT.joinpath(*p), encoding="utf-8-sig").read()


def _ss(proxy="", pmode="manual", agent="", amode=None):
    s = {"systemSettings": {}}
    if proxy:
        s["systemSettings"]["proxy"] = proxy
    if pmode:
        s["systemSettings"]["proxyMode"] = pmode
    if agent:
        s["systemSettings"]["agentProxy"] = agent
    if amode is not None:
        s["systemSettings"]["agentProxyMode"] = amode
    return s


# ---------------- agent_proxy / agent_proxy_mode 访问器 ----------------

def test_agent_proxy_reads_and_normalizes():
    assert pu.agent_proxy(_ss(agent="socks5h://1.2.3.4:1080")) == "socks5h://1.2.3.4:1080"
    assert pu.agent_proxy(_ss(agent="127.0.0.1:7890")) == "http://127.0.0.1:7890"
    assert pu.agent_proxy(_ss()) is None
    assert pu.agent_proxy(_ss(agent="garbage!!!")) is None
    assert pu.agent_proxy({}) is None


def test_agent_proxy_mode_default_and_illegal_are_force():
    assert pu.agent_proxy_mode(_ss()) == "force"          # 缺省=迁移安全
    assert pu.agent_proxy_mode(_ss(amode="optin")) == "optin"
    assert pu.agent_proxy_mode(_ss(amode="DIRECT")) == "direct"
    assert pu.agent_proxy_mode(_ss(amode="nonsense")) == "force"


# ---------------- tool_egress 三挡位矩阵 ----------------

def test_tool_egress_force_falls_back_to_infra_when_empty():
    # 迁移零破坏：未填 agentProxy 时 force 等价 active_proxy
    assert pu.tool_egress(_ss(proxy="http://127.0.0.1:7890", amode="force")) \
        == "http://127.0.0.1:7890"


def test_tool_egress_force_prefers_agent_over_infra():
    assert pu.tool_egress(_ss(proxy="http://infra:1", agent="http://agent:9", amode="force")) \
        == "http://agent:9"


def test_tool_egress_optin_direct_by_default():
    # 核心修复：optin 默认直连（本地浏览器可用、外网偶发超时的场景）
    assert pu.tool_egress(_ss(proxy="http://infra:1", agent="http://agent:9", amode="optin")) is None


def test_tool_egress_optin_uses_agent_only_when_requested():
    assert pu.tool_egress(_ss(agent="http://agent:9", amode="optin"), True) == "http://agent:9"
    # optin 下即使填了基建代理，单次 use_proxy 也只认 agentProxy（彻底分离）
    assert pu.tool_egress(_ss(proxy="http://infra:1", amode="optin"), True) is None


def test_tool_egress_direct_always_none():
    assert pu.tool_egress(_ss(proxy="http://infra:1", agent="http://agent:9", amode="direct")) is None
    assert pu.tool_egress(_ss(proxy="http://infra:1", agent="http://agent:9", amode="direct"), True) is None


def test_tool_egress_legacy_lib_no_agent_keys_is_force_infra():
    # 老库无 agentProxy/agentProxyMode 两键 → force + 回退基建，行为同改造前
    s = {"systemSettings": {"proxy": "http://127.0.0.1:7890", "proxyMode": "manual"}}
    assert pu.tool_egress(s) == "http://127.0.0.1:7890"


# ---------------- tool_requests_proxies：私网直连 ----------------

def test_tool_requests_proxies_private_bypass():
    s = _ss(agent="http://agent:9", amode="optin")
    assert pu.tool_requests_proxies(s, "http://127.0.0.1:8848/x", True) is None
    assert pu.tool_requests_proxies(s, "http://192.168.1.5:8080", True) is None
    assert pu.tool_requests_proxies(s, "https://public.example.com", True) == {
        "http": "http://agent:9", "https": "http://agent:9"}
    # optin 默认（use_proxy=False）→ 直连
    assert pu.tool_requests_proxies(s, "https://public.example.com") is None


# ---------------- 源码接线：agent 工具改走挡位 ----------------

def test_get_image_base64_uses_tool_egress_and_use_proxy():
    lt = _read("py", "llm_tool.py")
    assert "async def get_image_base64(image_url: str, use_proxy: bool = False)" in lt
    assert "_tool_egress(_st, use_proxy)" in lt


def test_vision_tools_thread_use_proxy():
    vt = _read("py", "vision_tools.py")
    assert "use_proxy" in vt
    assert vt.count("use_proxy") >= 5  # get_image_content/analyze/review/view 全线程化
    assert "get_image_base64(" in vt


def test_web_search_wiring_pins():
    ws = _read("py", "web_search.py")
    assert "from py.proxy_util import http_ua, tool_egress, tool_requests_proxies" in ws
    assert "active_proxy" not in ws                      # web_search 不再直接吃基建代理
    # 历史强制代理的引擎现走挡位；默认直连（optin）修复被强制走代理的超时
    assert ws.count("proxies=tool_requests_proxies(") >= 6
    assert "proxies = tool_requests_proxies(" in ws      # youcom 两路
    assert ws.count('"use_proxy"') >= 7                  # DDG/searxng/bocha/jina/simple_fetch/markdown/youcom schema


def test_cdp_precheck_uses_tool_egress():
    cdp = _read("py", "cdp_tool.py")
    assert "from py.proxy_util import tool_egress" in cdp
    assert "if not tool_egress(await load_settings(), True):" in cdp


def test_server_announce_uses_agent_tier_but_boot_keeps_infra():
    srv = _read("server.py")
    # agent-proxy 分区下发改走 agent 挡位
    _i = srv.index("def _announce_agent_proxy")
    _body = srv[_i + len("def _announce_agent_proxy"):]
    _body = _body[:_body.index("def ")]
    assert "px = tool_egress(settings, True)" in _body
    # 基建 boot 仍用 active_proxy（global_http_client / env 注入不受影响）
    assert "proxy_url = active_proxy(settings)" in srv


# ---------------- 基建路径未被误改（保持 active_proxy） ----------------

def test_infra_paths_still_active_proxy():
    pol = _read("py", "pollinations.py")
    assert "requests_proxies(" in pol
    util = _read("py", "utility_tools.py")
    assert "requests_proxies(_st, base_url)" in util


# ---------------- 前端独立配置 + 默认值 ----------------

def test_frontend_has_independent_agent_proxy_fields():
    html = _read("static", "templates", "page_system.html")
    assert 'v-model="systemSettings.agentProxyMode"' in html
    assert 'v-model="systemSettings.agentProxy"' in html
    assert '"force"' in html and '"optin"' in html and '"direct"' in html


def test_frontend_defaults_are_force_empty():
    js = _read("static", "js", "data", "20_brain_settings.js")
    assert "agentProxy: ''" in js
    assert "agentProxyMode: 'force'" in js


def test_locales_have_agent_proxy_keys():
    for loc in ("zh-CN", "en-US"):
        s = _read("static", "js", "locales", f"{loc}.js")
        assert "agentProxySection" in s
        assert "agentProxyMode" in s
        assert "agentProxyPlaceholder" in s
