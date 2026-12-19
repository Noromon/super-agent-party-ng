# S394a 安全网络边界钉：/v1 默认需 token / WS Origin 闸 / danmu 鉴权 /
# DOMPurify 接入 / webSecurity / CDP remote-allow-origins / IM 发送者白名单。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s394a"))

from py import auth as sap_auth  # noqa: E402


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


class _FakeWS:
    def __init__(self, origin=None, header_token=None, query_token=None, cookie=None):
        self.query_params = {}
        self.headers = {}
        self.cookies = {}
        if origin:
            self.headers["origin"] = origin
        if header_token:
            self.headers["x-sap-token"] = header_token
        if query_token:
            self.query_params["sap_token"] = query_token
        if cookie:
            self.cookies[sap_auth.COOKIE] = cookie


class TestExternalTokenDefault:
    def test_env_default_requires_token(self):
        # S394 语义：默认需 token；仅 SAP_EXTERNAL_API_REQUIRE_TOKEN=0 显式降级
        src = _read("py", "auth.py")
        assert 'os.environ.get("SAP_EXTERNAL_API_REQUIRE_TOKEN", "1") == "0"' in src

    def test_is_exempt_follows_flag(self):
        old = sap_auth.EXTERNAL_TOKEN_FREE
        try:
            sap_auth.EXTERNAL_TOKEN_FREE = False
            assert sap_auth.is_exempt("/v1/chat/completions") is False
            assert sap_auth.is_exempt("/mcp") is False
            sap_auth.EXTERNAL_TOKEN_FREE = True
            assert sap_auth.is_exempt("/v1/chat/completions") is True
        finally:
            sap_auth.EXTERNAL_TOKEN_FREE = old

    def test_template_and_defaults_true(self):
        assert '"externalApiRequireToken": true' in _read("config", "settings_template.json")
        assert "externalApiRequireToken: true" in _read("static", "js", "data", "20_brain_settings.js")

    def test_startup_migration_wired(self):
        src = _read("server.py")
        assert "s394TokenDefaultMigrated" in src
        assert '.get("externalApiRequireToken", True)' in src  # 双处默认 True

    def test_cors_preflight_passthrough_wired(self):
        src = _read("server.py")
        assert 'request.method == "OPTIONS" and request.url.path.startswith(_EXTERNAL_PREFIXES)' in src


class TestWsOriginGate:
    def test_no_origin_allowed(self):
        assert sap_auth.ws_origin_ok(_FakeWS()) is True

    def test_loopback_origin_allowed(self):
        assert sap_auth.ws_origin_ok(_FakeWS(origin="http://127.0.0.1:3456")) is True
        assert sap_auth.ws_origin_ok(_FakeWS(origin="http://localhost:3456")) is True

    def test_foreign_origin_refused(self):
        assert sap_auth.ws_origin_ok(_FakeWS(origin="http://evil.example.com")) is False

    def test_foreign_origin_with_valid_token_still_refused(self):
        ws = _FakeWS(origin="http://evil.example.com", header_token=sap_auth.SESSION_TOKEN)
        assert sap_auth.ws_auth_ok(ws) is False

    def test_no_origin_with_valid_token_ok(self):
        ws = _FakeWS(header_token=sap_auth.SESSION_TOKEN)
        assert sap_auth.ws_auth_ok(ws) is True

    def test_danmu_endpoint_authenticated(self):
        src = _read("py", "live_router.py")
        i = src.index('websocket("/danmu")')
        seg = src[i:i + 600]
        assert "ws_auth_ok" in seg and "close(code=4401)" in seg


class TestXssChokePoints:
    def test_purify_vendored_and_loaded(self):
        for p in (os.path.join("static", "libs", "purify.min.js"),
                  os.path.join("static", "js", "sanitize.js")):
            assert os.path.exists(os.path.join(_ROOT, p)), p
        for page in ("index.html", "chat.html", "minimal.html", "island.html"):
            html = _read("static", page)
            assert "purify.min.js" in html, page

    def test_format_message_sanitized(self):
        src = _read("static", "js", "methods", "08_message_render.js")
        assert "return window.sapSanitize(rendered);" in src
        assert "sanitizeHtml(content)" in src

    def test_user_msg_vhtml_wrapped(self):
        for page in ("page_chat_main.html", "page_ai-browser.html", "page_home.html"):
            html = _read("static", "templates", page)
            assert 'v-html="sanitizeHtml(message.content)"' in html, page
            assert 'v-html="sanitizeHtml(index===0' in html, page
            # 反向钉：不得残留裸 user-msg v-html
            assert 'v-html="message.content" class="user-msg"' not in html, page

    def test_a2ui_and_capsule_and_minimal_sanitized(self):
        assert "window.sapSanitize(md.render(text))" in _read("static", "js", "renderer.js")
        assert "window.sapSanitize ? window.sapSanitize(html)" in _read("static", "js", "hud-capsule.js")
        assert "window.sapSanitize(md.render(filtered))" in _read("static", "minimal.html")
        assert "window.sapSanitize(window.md.render(contentToRender))" in _read("static", "chat.html")

    def test_no_websecurity_false_in_main(self):
        # 主窗+扩展窗 webSecurity 全部恢复默认；岛窗 S137 已剥离。全文件反向钉。
        assert "webSecurity: false" not in _read("main.js")

    def test_cdp_allow_origins_star_removed(self):
        src = _read("main.js")
        assert "appendSwitch('remote-allow-origins', '*')" not in src


class TestImSenderAllowlist:
    def _settings(self, roster):
        return {"imPeerSettings": {"roster": roster}}

    def test_empty_roster_allows(self):
        from py.im_access import sender_allowed
        ok, _ = sender_allowed("telegram", "u1", self._settings({}))
        assert ok is True
        ok, _ = sender_allowed("telegram", "u1", self._settings({"telegram": {}}))
        assert ok is True

    def test_roster_enforces_membership(self):
        from py.im_access import sender_allowed
        s = self._settings({"telegram": {"111": {"alias": "owner"}}})
        assert sender_allowed("telegram", "111", s)[0] is True
        ok, reason = sender_allowed("telegram", "999", s)
        assert ok is False and "999" in reason
        # 其他平台的空名录不受影响
        assert sender_allowed("discord", "999", s)[0] is True

    def test_record_and_check_sees_sender(self, tmp_path, monkeypatch):
        from py import peer_identity, im_access
        monkeypatch.setattr(peer_identity, "PEERS_SEEN_FILE", str(tmp_path / "seen.json"))
        monkeypatch.setattr(peer_identity, "_seen", {})
        monkeypatch.setattr(peer_identity, "_dirty", False)
        s = self._settings({"telegram": {"111": {}}})
        assert im_access.record_and_check("telegram", "999", s)[0] is False
        assert "999" in peer_identity.get_seen().get("telegram", {})
        assert im_access.record_and_check("telegram", "111", s)[0] is True
        assert "111" in peer_identity.get_seen().get("telegram", {})

    def test_all_managers_wired(self):
        managers = ["telegram_client.py", "xmpp_client.py", "qq_bot_manager.py",
                    "wechat_bot_manager.py", "wecom_bot_manager.py", "dingtalk_bot_manager.py",
                    "feishu_bot_manager.py", "slack_bot_manager.py", "discord_bot_manager.py"]
        for m in managers:
            assert "record_and_check" in _read("py", m), m

    def test_approver_gate_flipped(self, monkeypatch):
        import py.get_setting as gs
        from py import approval_im

        async def run(settings, peer):
            real = gs.load_settings

            async def fake():
                return settings
            monkeypatch.setattr(gs, "load_settings", fake)
            try:
                return await approval_im.approver_gate("telegram", peer)
            finally:
                monkeypatch.setattr(gs, "load_settings", real)

        # 空名录 → 向后兼容放行
        assert asyncio.run(run({"imPeerSettings": {"roster": {}}}, "u1")) == (True, "")
        # 名录非空、无 approver → 拒绝（S394 翻转）
        ok, msg = asyncio.run(run(self._settings({"telegram": {"u1": {"alias": "a"}}}), "u1"))
        assert ok is False and "审批人" in msg
        # 有 approver 且命中 → 放行
        ok, _ = asyncio.run(run(self._settings({"telegram": {"u1": {"approver": True}}}), "u1"))
        assert ok is True
        # 有 approver 但未命中 → 拒绝
        ok, _ = asyncio.run(run(self._settings({"telegram": {"u1": {"approver": True}}}), "u2"))
        assert ok is False
