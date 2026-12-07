# -*- coding: utf-8 -*-
"""S373 pins：save_message_image（写族）——短引用 roster/完整引用链/联网权限门/
落盘契约（[OK]·[No-op]·[Error]+扩展名补全+.bak）/六处接线。"""
import asyncio
import base64
import io
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import image_saver as IS  # noqa: E402


def _png_bytes(color=(255, 0, 0), size=(1, 1)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


PNG1 = _png_bytes((255, 0, 0))
PNG2 = _png_bytes((0, 0, 255), (2, 2))
PNG_URI = "data:image/png;base64," + base64.b64encode(PNG1).decode()


@pytest.fixture()
def cwd_tmp(tmp_path, monkeypatch):
    import py.cli_tool as ct

    async def fake_cwd():
        return str(tmp_path)
    monkeypatch.setattr(ct, "_get_current_cwd", fake_cwd)
    return tmp_path


@pytest.fixture()
def uploads_tmp(tmp_path, monkeypatch):
    d = tmp_path / "uploads"
    d.mkdir()
    monkeypatch.setattr(IS, "UPLOAD_FILES_DIR", str(d))
    return d


def _msgs():
    return [
        {"role": "user", "content": [
            {"type": "text", "text": "看看这张图"},
            {"type": "image_url", "image_url": {"url": PNG_URI}},
            {"type": "image_url", "image_url": {"url": "http://10.99.99.99/a.png"}},
        ]},
        {"role": "assistant", "content": [
            {"type": "image_url", "image_url": {"url": "http://127.0.0.1:3456/uploaded_files/v_1.png"}},
        ]},
        {"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "http://127.0.0.1:3456/uploaded_files/v_2.png"}},
        ]},
    ]


class TestClassify:
    def test_kinds(self):
        assert IS.classify_image_source(PNG_URI) == "local"
        assert IS.classify_image_source("http://127.0.0.1:3456/uploaded_files/x.png") == "local"
        assert IS.classify_image_source("http://127.0.0.1:3456/plain.png") == "local"
        assert IS.classify_image_source("C:\\pics\\x.png") == "local"
        assert IS.classify_image_source("x.png") == "local"
        assert IS.classify_image_source("http://10.99.99.99/a.png") == "net"
        assert IS.classify_image_source("https://example.com/a.png") == "net"


class TestRoster:
    def test_bind_order_and_ids(self):
        roster = IS.bind_conversation_images(_msgs())
        assert [e["id"] for e in roster] == ["img1", "img2", "img3", "img4"]
        assert [e["kind"] for e in roster] == ["local", "net", "local", "local"]
        assert roster[0]["role"] == "user" and roster[3]["role"] == "user"
        assert "看看这张图" in roster[0].get("text", "")

    def test_short_refs(self):
        IS.bind_conversation_images(_msgs())
        roster = IS._CONV_IMAGES.get()
        assert IS._resolve_short("img2", roster)["source"] == "http://10.99.99.99/a.png"
        assert IS._resolve_short("last", roster)["source"].endswith("v_2.png")
        assert IS._resolve_short("last_user", roster)["source"].endswith("v_2.png")
        assert IS._resolve_short("first", roster)["source"] == PNG_URI
        assert IS._resolve_short("list", roster) == {"id": "list"}
        assert IS._resolve_short("img9", roster) is None
        assert IS._resolve_short("", roster) is None

    def test_roster_text_marks_net(self):
        txt = IS.roster_text(IS.bind_conversation_images(_msgs()))
        assert "(联网)" in txt and "img2" in txt and "img1" in txt


class TestSaveTool:
    def test_list_when_empty(self):
        IS._CONV_IMAGES.set([])
        out = asyncio.run(IS.save_message_image("list", ""))
        assert "空清单" in out

    def test_data_uri_short_ref_saves(self, cwd_tmp):
        IS.bind_conversation_images(_msgs())
        out = asyncio.run(IS.save_message_image("img1", "sub/out.png"))
        assert out.startswith("[OK]") and "img1" in out
        assert (cwd_tmp / "sub" / "out.png").read_bytes() == PNG1

    def test_extension_auto_completed(self, cwd_tmp):
        IS.bind_conversation_images([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": PNG_URI}}]}])
        out = asyncio.run(IS.save_message_image("img1", "shot"))
        assert out.startswith("[OK]")
        assert (cwd_tmp / "shot.png").read_bytes() == PNG1

    def test_noop_then_overwrite_with_backup(self, cwd_tmp):
        IS.bind_conversation_images([
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": PNG_URI}}]},
        ])
        p = "a.png"
        assert asyncio.run(IS.save_message_image("img1", p)).startswith("[OK]")
        assert asyncio.run(IS.save_message_image("img1", p)).startswith("[No-op]")
        # 换一张图（data-URI 直连）→ 覆盖 + .bak
        uri2 = "data:image/png;base64," + base64.b64encode(PNG2).decode()
        IS._CONV_IMAGES.set([{"id": "img1", "role": "user", "msg_index": 0,
                              "kind": "local", "source": uri2, "text": ""}])
        out = asyncio.run(IS.save_message_image("img1", p))
        assert out.startswith("[OK]") and "备份" in out
        assert (cwd_tmp / "a.png").read_bytes() == PNG2
        assert (cwd_tmp / "a.png.bak").exists()   # with_suffix 语义同 edit_file_tool_local

    def test_bare_filename_and_internal_url(self, cwd_tmp, uploads_tmp):
        (uploads_tmp / "abc123.png").write_bytes(PNG1)
        out = asyncio.run(IS.save_message_image("abc123.png", "x.png"))
        assert out.startswith("[OK]") and (cwd_tmp / "x.png").read_bytes() == PNG1
        out = asyncio.run(IS.save_message_image(
            "http://127.0.0.1:3456/uploaded_files/abc123.png", "y.png"))
        assert out.startswith("[OK]") and (cwd_tmp / "y.png").exists()

    def test_net_gate_off_rejects(self, cwd_tmp, monkeypatch):
        monkeypatch.setattr(IS, "load_settings",
                            lambda: _async({"networkAccessSettings": {}}))
        out = asyncio.run(IS.save_message_image("http://example.com/a.png", "z.png"))
        assert "[Error]" in out and "联网权限" in out and "网络访问控制" in out

    def test_net_gate_on_downloads(self, cwd_tmp, monkeypatch):
        monkeypatch.setattr(IS, "load_settings",
                            lambda: _async({"networkAccessSettings": {"allowLanUrls": True}}))
        import py.llm_tool as lt
        monkeypatch.setattr(lt, "get_image_base64",
                            _async_ret(base64.b64encode(PNG1).decode()))
        out = asyncio.run(IS.save_message_image("http://example.com/a.png", "z.png"))
        assert out.startswith("[OK]") and (cwd_tmp / "z.png").read_bytes() == PNG1

    def test_local_free_with_gate_off(self, cwd_tmp, monkeypatch):
        calls = []

        async def spy(_s):
            calls.append(1)
            return {}
        monkeypatch.setattr(IS, "load_settings", spy)
        IS.bind_conversation_images([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": PNG_URI}}]}])
        out = asyncio.run(IS.save_message_image("img1", "q.png"))
        assert out.startswith("[OK]") and calls == []   # 本机源不查门

    def test_error_shapes(self, cwd_tmp):
        IS.bind_conversation_images([])
        assert "[Error]" in asyncio.run(IS.save_message_image("", "a.png"))
        assert "[Error]" in asyncio.run(IS.save_message_image("img9", "a.png"))
        IS._CONV_IMAGES.set([{"id": "img1", "role": "user", "msg_index": 0,
                              "kind": "local", "source": PNG_URI, "text": ""}])
        assert "[Error] path" in asyncio.run(IS.save_message_image("img1", ""))


async def _async(val):
    return val


def _async_ret(val):
    async def f(_s):
        return val
    return f


class TestAnnouncementMatrix:
    """S374：三引擎×函数族——写模式全公告，plan 全隐藏。
    （mode 系函数 cowork 落穿=只读是既有语义，不入矩阵；permission 系 cowork 全量。）"""

    @staticmethod
    def _names(tools):
        return {t["function"]["name"] for t in tools}

    def test_local_both_families(self):
        import py.cli_tool as ct
        # mode 系既有语义：default=只读，auto-approve/yolo=含 edit
        for m in ("auto-approve", "yolo"):
            assert "save_message_image" in self._names(ct.get_local_tools_for_mode(m)), m
        assert "save_message_image" not in self._names(ct.get_local_tools_for_mode("default"))
        for p in ("default", "auto-approve", "yolo", "cowork", "workspace-yolo"):
            assert "save_message_image" in self._names(ct.get_local_tools_for_permission(p)), p
        assert "save_message_image" not in self._names(ct.get_local_tools_for_permission("plan"))
        assert "save_message_image" not in self._names(ct.get_local_tools_for_mode("plan"))

    def test_docker_family(self):
        import py.cli_tool as ct
        for m in ("auto-approve", "yolo"):
            assert "save_message_image" in self._names(ct.get_tools_for_mode(m)), m
        for p in ("default", "auto-approve", "yolo", "cowork"):
            assert "save_message_image" in self._names(ct.get_tools_for_permission(p)), p
        assert "save_message_image" not in self._names(ct.get_tools_for_permission("plan"))

    def test_wsl_family(self):
        import py.cli_tool as ct
        for m in ("default", "auto-approve", "yolo", "cowork"):
            assert "save_message_image" in self._names(ct.get_wsl_tools_for_permission(m)), m
        assert "save_message_image" not in self._names(ct.get_wsl_tools_for_permission("plan"))

    def test_plan_hide_layer_consistency(self):
        from py.tool_registry import PLAN_BLOCKED_TOOLS
        assert "save_message_image" in PLAN_BLOCKED_TOOLS


class TestWiringPins:
    def test_sensitive_and_plan_blocked(self):
        from py.tool_registry import PLAN_BLOCKED_TOOLS, SENSITIVE_TOOLS
        assert "save_message_image" in SENSITIVE_TOOLS
        assert "save_message_image" in PLAN_BLOCKED_TOOLS

    def test_taxonomy_and_perm(self):
        from py.tool_taxonomy import classify, perm_cap
        assert classify("save_message_image") == "file_write"
        assert perm_cap("save_message_image") == "w"

    def test_path_scope(self):
        from py.path_scope import PATH_SCOPED_TOOLS
        assert PATH_SCOPED_TOOLS["save_message_image"] == ("fs", ["path"])

    def test_registry_declaration(self):
        from py.cli_tool import LOCAL_TOOLS_REGISTRY
        decl = LOCAL_TOOLS_REGISTRY["save_message_image_local"]
        fn = decl["function"]
        assert fn["name"] == "save_message_image"
        assert fn["parameters"]["required"] == ["image", "path"]
        assert "list" in fn["description"] and "imgN" in fn["description"]

    def test_hook_and_bind(self):
        th = (_ROOT / "py" / "tool_hooks.py").read_text(encoding="utf-8")
        assert '"save_message_image": save_message_image' in th
        sv = (_ROOT / "server.py").read_text(encoding="utf-8")
        assert "bind_conversation_images" in sv
