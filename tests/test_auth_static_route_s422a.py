# -*- coding: utf-8 -*-
# S422a 守卫：末段带白名单扩展名的「API 路由」必须鉴权。
# 背景（T2#1 高危）：is_exempt 的「末段=静态扩展名即豁免」曾对**所有**路径生效，
# 使 DELETE /delete_audio/<uuid>.mp3（以及 /delete_soulx_image/<x>.png 等）这类
# 末段携带白名单扩展名的状态变更端点零鉴权（任意本机页面可删文件）。
# 修复：auth_guard 路由感知——命中 APIRoute 时禁用点号豁免（强制既有
# 「动态 API 末段禁含点」约定），StaticFiles 挂载资产仍免 token。
import os
import sys

import requests

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s422a"))

from py import auth as sap_auth  # noqa: E402
from test_token import tok  # noqa: E402

UUID_MP3 = "11111111-2222-3333-4444-555555555555.mp3"


class TestIsExemptRouteAware:
    def test_default_static_still_exempt(self):
        # 默认（静态挂载面口径）不变：白名单扩展名仍豁免
        assert sap_auth.is_exempt("/uploaded_files/a.png") is True
        assert sap_auth.is_exempt("/ext/foo/index.html") is True
        assert sap_auth.is_exempt("/delete_audio/x.mp3", static_ext_allowed=True) is True

    def test_api_route_disables_dot_exemption(self):
        # 命中 API 路由（static_ext_allowed=False）→ 点号不再豁免
        assert sap_auth.is_exempt("/delete_audio/x.mp3", static_ext_allowed=False) is False
        assert sap_auth.is_exempt("/delete_soulx_image/a.png", static_ext_allowed=False) is False

    def test_route_check_is_lazy(self):
        hits = []

        def chk():
            hits.append(1)
            return False

        # 无点末段：绝不应触发 API 路由扫描（零额外开销）
        assert sap_auth.is_exempt("/api/something", static_ext_allowed=chk) is False
        assert hits == []
        # 白名单扩展名末段：仅触发一次扫描
        assert sap_auth.is_exempt("/uploaded_files/a.png", static_ext_allowed=chk) is False
        assert len(hits) == 1

    def test_non_whitelist_ext_never_exempt(self):
        assert sap_auth.is_exempt("/uploaded_files/a.txt", static_ext_allowed=True) is False
        assert sap_auth.is_exempt("/uploaded_files/.machine_token", static_ext_allowed=True) is False


class TestDeleteAudioRequiresToken:
    def test_no_token_is_401(self, sap):
        # 修复前：点号豁免→直通 handler→404（文件不存在）；修复后：强制鉴权→401
        r = requests.delete(f"{sap}/delete_audio/{UUID_MP3}", timeout=15)
        assert r.status_code == 401, r.status_code

    def test_with_token_passes_auth(self, sap):
        # 过鉴权后进入 handler：文件不存在→404（非 401/403）
        r = requests.delete(f"{sap}/delete_audio/{UUID_MP3}",
                            headers={"X-SAP-Token": tok(sap)}, timeout=15)
        assert r.status_code not in (401, 403), r.status_code

    def test_static_asset_stays_token_free(self, sap):
        # 静态挂载（StaticFiles）末段带白名单扩展名→仍免 token（非 401/403；不存在→404）
        r = requests.get(f"{sap}/uploaded_files/__s422a_missing__.png", timeout=15)
        assert r.status_code not in (401, 403), r.status_code
