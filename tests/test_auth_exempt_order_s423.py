# -*- coding: utf-8 -*-
# S423 守卫：点号（静态扩展名）豁免不得越过任何真实 token 门。
# 两处加固（均延续 S422a「点号豁免只服务展示型静态资源」的不变量）：
#  A) 外联面 /v1 /mcp 永不靠点号豁免——/mcp 由 mcp.mount() 挂为 Mount 子应用，
#     server._matches_api_route 只扫非 Mount 路由看不见它，故 is_exempt 必须
#     对外联前缀先于点号逻辑按 EXTERNAL_TOKEN_FREE 直接定论。否则 /mcp/x.mp3
#     之类会绕过 S394 的 Bearer 要求。
#  B) API 路由的存在性判定按 path 命中（FULL 或 PARTIAL），与 HTTP 动词无关。
#     旧实现只认 FULL→用未注册动词探测带白名单扩展名的状态变更路由（如
#     PUT /delete_audio/<x>.mp3）会退化为 dot-exempt，未鉴权请求收到 405 而非
#     401，形成「无 token 也能区分路径存不存在」的存在性预言机。
import os
import sys

import requests

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s423"))

from py import auth as sap_auth  # noqa: E402
from test_token import tok  # noqa: E402

UUID_MP3 = "11111111-2222-3333-4444-555555555555.mp3"


class TestExternalPrefixNeverDotExempt:
    # 修复 A：外联前缀的免鉴权只由 EXTERNAL_TOKEN_FREE 决定，点号不得越权。
    def test_require_token_external_dot_paths_not_exempt(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "DISABLED", False)
        monkeypatch.setattr(sap_auth, "EXTERNAL_TOKEN_FREE", False)
        assert sap_auth.is_exempt("/mcp/x.mp3") is False
        assert sap_auth.is_exempt("/mcp/sse") is False
        assert sap_auth.is_exempt("/mcp") is False
        assert sap_auth.is_exempt("/v1/y.mp3") is False
        assert sap_auth.is_exempt("/v1/chat/completions") is False

    def test_optout_external_dot_paths_exempt(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "DISABLED", False)
        monkeypatch.setattr(sap_auth, "EXTERNAL_TOKEN_FREE", True)
        # 退出开关仍生效（外联面主动免 token 时按设计放行）
        assert sap_auth.is_exempt("/mcp/x.mp3") is True
        assert sap_auth.is_exempt("/v1/y.mp3") is True

    def test_static_display_still_exempt_unchanged(self, monkeypatch):
        monkeypatch.setattr(sap_auth, "DISABLED", False)
        # 非外联前缀的展示型静态资源仍按白名单扩展名豁免（零回归）
        assert sap_auth.is_exempt("/uploaded_files/a.png") is True
        assert sap_auth.is_exempt("/tool_temp/x.mp4") is True


class TestWrongVerbNoLongerExempt:
    # 修复 B：未注册动词打带白名单扩展名的 API 路由 → 强制鉴权（401），不再 405。
    def test_wrong_verb_no_token_is_401(self, sap):
        # PUT 不在 /delete_audio/{filename} 的方法集内；修复前 dot-exempt→405，
        # 修复后按 path 命中 API 路由→禁点号豁免→401。
        r = requests.put(f"{sap}/delete_audio/{UUID_MP3}", timeout=15)
        assert r.status_code == 401, r.status_code
        r2 = requests.patch(f"{sap}/delete_soulx_image/missing.png", timeout=15)
        assert r2.status_code == 401, r2.status_code

    def test_wrong_verb_with_token_reaches_routing(self, sap):
        # 带 token 过鉴权后进路由：方法不允许→405（非 401/403），证明 401 来自鉴权门
        r = requests.put(f"{sap}/delete_audio/{UUID_MP3}",
                         headers={"X-SAP-Token": tok(sap)}, timeout=15)
        assert r.status_code not in (401, 403), r.status_code
