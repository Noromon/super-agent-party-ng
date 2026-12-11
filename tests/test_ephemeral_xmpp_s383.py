# -*- coding: utf-8 -*-
"""S383 XMPP 无痕渠道：/无痕 指令 + 白名单持久化 + 落库/锚点/台账旁路。"""
import asyncio
import pathlib
import sys
import types

_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]


def _src(rel):
    return (_ROOT / rel).read_text(encoding="utf-8-sig")


# ---------------- 指令解析 ----------------

def test_parse_ephemeral_command_matrix():
    from py.shortcut_commands import parse_ephemeral_command as p
    assert p("/无痕") == "on"
    assert p("/无痕 off") == "off"
    assert p("/无痕 关闭") == "off"
    assert p("/无痕 状态") == "status"
    assert p("/EPH") == "on"
    assert p("/eph status") == "status"
    assert p("/incognito") == "on"
    assert p("/无痕 随便写点啥") == "status"  # 未知副参数=查询，不误开关
    assert p("/new") is None
    assert p("无痕") is None  # 必须带 /
    assert p("") is None
    assert p(None) is None


def test_specs_and_help_include_ephemeral():
    from py import shortcut_commands as sc
    entry = [s for s in sc.COMMAND_SPECS if s["id"] == "ephemeral"]
    assert entry and entry[0]["scope"] == "im"
    assert "/无痕" in sc.build_help_text("zh")


# ---------------- 客户端行为（make_client 桩具，仿 test_xmpp_channel） ----------------

def _mk_client():
    from py.xmpp_client import XmppClient
    c = XmppClient.__new__(XmppClient)
    c.memoryList = {}
    c.ephemeral_jids = set()
    c.sents = []

    async def _send(jid, text):
        c.sents.append(text)
    c._send_text = _send
    return c


def test_eph_peer_default_safe():
    c = _mk_client()
    del c.ephemeral_jids  # 老 fake/老构造路径无属性也不炸
    assert c._eph_peer("a@b") is False


def test_persist_conv_skipped_for_ephemeral(monkeypatch):
    from py import xmpp_client as xc
    calls = []

    async def _save(k, v):
        calls.append(k)
    monkeypatch.setattr(xc.gs_mod, "save_bot_conv", _save)
    c = _mk_client()
    c.memoryList["j@x"] = [{"role": "user", "content": "m"}]
    c.ephemeral_jids = {"j@x"}
    asyncio.run(c._persist_conv("j@x"))
    assert calls == []
    c2 = _mk_client()  # 普通 JID 照写（闸没吞全局）
    c2.memoryList["n@x"] = [{"role": "user", "content": "m"}]
    asyncio.run(c2._persist_conv("n@x"))
    assert calls == ["bot:xmpp:n@x"]


def test_set_ephemeral_jid_persists_whitelist(monkeypatch):
    from py import xmpp_client as xc
    store = {"xmppBotConfig": {"XmppAgent": "m", "ephemeral_jids": ["z@x"]}}

    async def _load():
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in store.items()}

    async def _save(s):
        store.clear()
        store.update(s)
    monkeypatch.setattr(xc.gs_mod, "load_settings", _load)
    monkeypatch.setattr(xc.gs_mod, "save_settings", _save)
    c = _mk_client()
    asyncio.run(c._set_ephemeral_jid("a@b", True))
    assert "a@b" in c.ephemeral_jids
    assert set(store["xmppBotConfig"]["ephemeral_jids"]) == {"z@x", "a@b"}
    asyncio.run(c._set_ephemeral_jid("a@b", False))
    assert "a@b" not in c.ephemeral_jids
    assert store["xmppBotConfig"]["ephemeral_jids"] == ["z@x"]


def test_archive_reset_ephemeral_purges_no_archive(monkeypatch):
    from py import xmpp_client as xc
    import py.ephemeral as eph
    archived = []
    purged = []

    async def _arch(k):
        archived.append(k)
        return {}
    monkeypatch.setattr(xc.gs_mod, "archive_bot_conv", _arch)
    monkeypatch.setattr(eph, "purge", lambda cid: purged.append(cid) or 0)
    c = _mk_client()
    c.ephemeral_jids = {"j@x"}
    c.memoryList["j@x"] = [{"role": "user", "content": "secret"}]
    assert asyncio.run(c._archive_and_reset("j@x")) is False
    assert archived == []
    assert purged == ["im:xmpp:j@x"]
    assert c.memoryList["j@x"] == []
    # 普通 JID 归档路径原样
    c2 = _mk_client()
    c2.memoryList["n@x"] = [{"role": "user", "content": "ok"}]
    assert asyncio.run(c2._archive_and_reset("n@x")) is True
    assert archived == ["bot:xmpp:n@x"]


def test_inbound_image_tracked_for_ephemeral(monkeypatch):
    """_process_llm：无痕轮收图落盘件 track_for；普通轮不 track。"""
    from py.xmpp_client import XmppClient
    import py.ephemeral as eph
    tracked = []
    monkeypatch.setattr(eph, "track_for", lambda cid, p: tracked.append((cid, p)))

    def _fake_self(eph_on):
        async def _boom(jid, hist):
            raise RuntimeError("stop-here")  # track 已发生在前，流不用真跑
        return types.SimpleNamespace(
            asyncToolsID={}, fileLinks={}, memoryList={}, memoryLimit=0,
            _restore_conv=lambda jid: asyncio.sleep(0, []),
            _merge_inflight=lambda jid: asyncio.sleep(0),
            _inline_remote_images=lambda ec: asyncio.sleep(0, [
                {"type": "image_url", "image_url": {"url": "data:x"}, "_saved": "xmpp_in_1.png"}]),
            _agent_stream_to_peer=_boom,
            _send_text=lambda jid, t: asyncio.sleep(0),
            _persist_conv=lambda jid: asyncio.sleep(0),
            _redact_media_for_store=XmppClient._redact_media_for_store,
            _eph_peer=lambda jid: bool(eph_on))

    asyncio.run(XmppClient._process_llm.__wrapped__(_fake_self(True), "j@x", "hi", []))
    assert tracked and tracked[0][0] == "im:xmpp:j@x" and tracked[0][1].endswith("xmpp_in_1.png")
    tracked.clear()
    asyncio.run(XmppClient._process_llm.__wrapped__(_fake_self(False), "n@x", "hi", []))
    assert tracked == []


# ---------------- 配置兼容 ----------------

def test_config_backcompat_default_empty():
    from py.xmpp_bot_manager import XmppBotConfig
    cfg = XmppBotConfig(XmppAgent="m", bot_username="u", bot_password="p")
    assert cfg.ephemeral_jids == []


# ---------------- 静态钉 ----------------

def test_xmpp_client_wiring_pins():
    s = _src("py/xmpp_client.py")
    assert s.count('"ephemeral": self._eph_peer(chat_jid)') == 2  # 对话轮+行为轮
    assert s.count('"conversation_id": f"im:xmpp:{chat_jid}"') == 2
    assert "if self._eph_peer(chat_jid):  # S383：无痕 JID——会话行/影子记录" in s
    assert "S383：无痕 JID 的 /new=产物销毁" in s
    assert "if _at and not self._eph_peer(chat_jid)" in s
    assert "track_for" in s and "_saved" in s
    assert "parse_ephemeral_command" in s


def test_server_side_gates_pins():
    assert "not request.is_quarantined" in _src("py/stream_response.py")
    assert _src("py/approval_im.py").count("_eph_arm.arm_conv(") == 2
    bm = _src("py/xmpp_bot_manager.py")
    assert "ephemeral_jids: List[str]" in bm
    assert bm.count("set(config.ephemeral_jids or [])") == 2  # build+热更


def test_frontend_pins():
    assert "xmppBotConfig.ephemeral_jids" in _src("static/templates/page_deploy-bot.html")
    assert "ephemeral_jids: []" in _src("static/js/data/40_tts_voice.js")
    for loc in ("static/js/locales/zh-CN.js", "static/js/locales/en-US.js"):
        s = _src(loc)
        assert "xmppEphemeralJids" in s and "xmppEphemeralJidsHint" in s
