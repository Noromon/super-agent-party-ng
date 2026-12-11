# -*- coding: utf-8 -*-
"""S377 pins：xmpp 发图统一——三分类/URL 后缀/拉取护栏/上限/S164 闭环不干扰/契约文案。"""
import asyncio
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

import py.xmpp_client as XC  # noqa: E402


class TestSplit:
    def test_three_way(self):
        text = ("![a](https://wx4.sinaimg.cn/orj360/x.jpg)\n"
                "![b](http://127.0.0.1:3456/uploaded_files/view_1.jpg?KID=x)\n"
                "![c](output/a.png)\n"
                "![d](C:\\pics\\b.png)\n"
                "![e](output/note.txt)\n")
        urls, rels = XC.split_md_image_targets(text)
        assert urls == ["https://wx4.sinaimg.cn/orj360/x.jpg",
                        "http://127.0.0.1:3456/uploaded_files/view_1.jpg?KID=x"]
        assert rels == ["output/a.png"]  # 非图片扩展不进桶；绝对路径归第一遍扫描

    def test_dedup_order(self):
        u, _ = XC.split_md_image_targets(
            "![a](https://x/y.png) ![b](https://x/y.png) ![c](https://z/w.png)")
        assert u == ["https://x/y.png", "https://z/w.png"]

    def test_empty(self):
        assert XC.split_md_image_targets("") == ([], [])
        assert XC.split_md_image_targets(None) == ([], [])


class TestSuffix:
    def test_url_ext_wins(self):
        assert XC.url_image_suffix("https://wx4.sinaimg.cn/orj360/x.jpg?KID=a&Expires=1") == "jpg"
        assert XC.url_image_suffix("https://x/y.PNG") == "png"

    def test_jpeg_normalizes(self):
        assert XC.url_image_suffix("https://x/y.jpeg") == "jpg"

    def test_content_type_fallback(self):
        assert XC.url_image_suffix("https://x/img?w=1", "image/webp") == "webp"
        assert XC.url_image_suffix("https://x/img", "image/png; charset=x") == "png"

    def test_default_jpg(self):
        assert XC.url_image_suffix("https://x/img", "text/html") == "jpg"
        assert XC.url_image_suffix("https://x/img", "") == "jpg"


def _fake_session(monkeypatch, status=200, ct="image/jpeg",
                  body=b"\xff\xd8\xff" + b"x" * 50, raises=None):
    class Resp:
        def __init__(self):
            self.status = status
            self.headers = {"Content-Type": ct}
            self._body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def read(self):
            return self._body

    class Sess:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def get(self, url, headers=None):
            if raises:
                raise raises
            return Resp()

    monkeypatch.setattr(XC.aiohttp, "ClientSession", Sess)


class TestFetch:
    def test_ok_tempfile(self, monkeypatch):
        _fake_session(monkeypatch)
        w = XC.XmppClient.__new__(XC.XmppClient)
        path, why = asyncio.run(w._fetch_image_to_temp("https://wx4.sinaimg.cn/orj360/x.jpg?KID=1"))
        assert why == "" and path.endswith(".jpg") and Path(path).stat().st_size > 0
        Path(path).unlink()

    def test_non_image_ct(self, monkeypatch):
        _fake_session(monkeypatch, ct="text/html", body=b"<html>")
        w = XC.XmppClient.__new__(XC.XmppClient)
        path, why = asyncio.run(w._fetch_image_to_temp("https://x/page.png"))
        assert not path and "非图片" in why

    def test_http_error(self, monkeypatch):
        _fake_session(monkeypatch, status=404)
        w = XC.XmppClient.__new__(XC.XmppClient)
        path, why = asyncio.run(w._fetch_image_to_temp("https://x/a.png"))
        assert not path and "404" in why

    def test_exception(self, monkeypatch):
        _fake_session(monkeypatch, raises=TimeoutError("slow"))
        w = XC.XmppClient.__new__(XC.XmppClient)
        path, why = asyncio.run(w._fetch_image_to_temp("https://x/a.png"))
        assert not path and "slow" in why


def _inst(ws_dir):
    w = XC.XmppClient.__new__(XC.XmppClient)
    w.memoryList = {}
    w.extra_outbound_dirs = []
    w._xep0363_supported = True
    w.sent_text = []
    w.uploaded = []

    async def _send_text(jid, text):
        w.sent_text.append(text)

    async def _upload(jid, path):
        w.uploaded.append(path)
        return "u"

    async def _persist(jid):
        pass

    async def _ws_root():
        return str(ws_dir)

    w._send_text = _send_text
    w._upload_and_share = _upload
    w._persist_conv = _persist
    w._workspace_root = _ws_root
    return w


class TestSendLocalImages:
    def test_url_and_rel_unified(self, tmp_path):
        ws = tmp_path / "ws"
        (ws / "output").mkdir(parents=True)
        (ws / "output" / "a.png").write_bytes(b"png")
        w = _inst(ws)

        async def _fetch(url):
            p = tmp_path / ("dl_%d.png" % len(w.uploaded))
            p.write_bytes(b"img")
            return str(p), ""
        w._fetch_image_to_temp = _fetch
        asyncio.run(w._send_local_images(
            "jid@x", "![x](https://wx4.sinaimg.cn/orj360/a.jpg?KID=1) ![y](output/a.png)"))
        assert len(w.uploaded) == 2          # URL 拉取上传 + 相对路径管线各一
        assert not any("被拦截" in t for t in w.sent_text)

    def test_fetch_failure_s164(self, tmp_path):
        w = _inst(tmp_path)

        async def _fail(url):
            return "", "拉取失败"
        w._fetch_image_to_temp = _fail
        asyncio.run(w._send_local_images("jid@x", "![x](https://x/a.jpg)"))
        assert w.uploaded == []
        assert any("被拦截" in t for t in w.sent_text)      # ⚠ 用户简报
        note = w.memoryList.get("jid@x") or []
        assert note and "系统提示" in str(note[-1].get("content"))
        assert "拉取失败" in str(note[-1].get("content"))    # 原因进 system_note（S164 闭环）

    def test_cap_overflow(self, tmp_path):
        w = _inst(tmp_path)

        async def _ok(url):
            p = tmp_path / "o.png"
            p.write_bytes(b"i")
            return str(p), ""
        w._fetch_image_to_temp = _ok
        text = " ".join("![%d](https://x/%d.png)" % (i, i) for i in range(12))
        asyncio.run(w._send_local_images("jid@x", text))
        assert len(w.uploaded) == 10
        assert any("上限" in t for t in w.sent_text)


def test_contract_section():
    s = (_ROOT / "py" / "agent_prompt.py").read_text(encoding="utf-8")
    assert "## Images to the user" in s
    assert "![图](target)" in s
    assert "never describe an image when it could be attached" in s.lower()


def test_s164_note_intact():
    s = (_ROOT / "py" / "xmpp_client.py").read_text(encoding="utf-8")
    assert "【系统提示】你上一条回复中的图片路径被拦截" in s


def test_send_local_images_wired():
    s = (_ROOT / "py" / "xmpp_client.py").read_text(encoding="utf-8")
    assert "split_md_image_targets(full_text)" in s
    assert "await self._fetch_image_to_temp(_url)" in s
    assert "_URL_FETCH_CAP = 10" in s
