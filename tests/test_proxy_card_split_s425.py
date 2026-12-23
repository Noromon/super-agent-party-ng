# -*- coding: utf-8 -*-
"""S425：「代理设置」卡片只留网络代理；无关开关拆入独立「通用设置」卡片。

结构断言（按卡片区间，非全局存在性——拆卡不破坏既有零散 presence 钉，这里补分区钉）：
- 代理卡片区间：含 proxyMode/proxy/proxyBypass + agent 代理（都是网络代理），
  不含 enableShortcutsGlobal/dynamicTail/contentSafety/islandFetchRace/httpUserAgent/
  imageInjectMaxSide/approvalTtlMinutes/stopTraceWriteback 等无关项。
- 通用卡片区间（generalSettings 之后）：含上述无关项。
- isChinaProxy 按裁决留在代理卡片。
"""
import io
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _read():
    return io.open(_ROOT / "static" / "templates" / "page_system.html", encoding="utf-8-sig").read()


_PROXY_ONLY = ("proxyMode", "proxyBypass", "agentProxyMode")
_GENERAL_MOVED = ("enableShortcutsGlobal", "stopTraceWriteback", "dynamicTail",
                  "imageInjectMaxSide", "imageInjectMaxPixels", "approvalTtlMinutes",
                  "contentSafety", "islandFetchRace", "httpUserAgent")


def _regions(html):
    p = html.index("t('proxySettings')")
    g = html.index("t('generalSettings')")
    assert p < g, "通用设置卡片应在代理设置之后"
    return html[p:g], html[g:]


def test_proxy_card_has_no_unrelated_toggles():
    proxy_card, _ = _regions(_read())
    for k in _PROXY_ONLY:
        assert "t('" + k + "')" in proxy_card, f"代理卡片缺 {k}"
    assert "systemSettings.proxy" in proxy_card and "systemSettings.agentProxy" in proxy_card
    assert "systemSettings.isChinaProxy" in proxy_card  # 裁决：留代理
    for k in _GENERAL_MOVED:
        assert "t('" + k + "')" not in proxy_card, f"无关项未拆出代理卡片: {k}"


def test_general_card_has_moved_toggles():
    _, general_card = _regions(_read())
    for k in _GENERAL_MOVED:
        assert "t('" + k + "')" in general_card, f"通用卡片缺 {k}"


def test_general_card_header_icon_and_locale():
    html = _read()
    assert "{{ t('generalSettings') }}" in html
    assert 'fa-solid fa-sliders' in html
    for loc in ("zh-CN", "en-US"):
        s = io.open(_ROOT / "static" / "js" / "locales" / f"{loc}.js", encoding="utf-8-sig").read()
        assert "'generalSettings'" in s
