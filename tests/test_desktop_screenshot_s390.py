# S390：桌面一手截图工具（DPI 感知物理分辨率+黑帧重试+注册链钉）
import asyncio
import io
import os
import sys

import pytest
from PIL import Image

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s390"))

from py import desktop_shot  # noqa: E402


def _img(w, h, color=0):
    return Image.new("L", (w, h), color).convert("RGB")


def _noisy(w, h):
    rnd = Image.new("RGB", (w, h))
    px = rnd.load()
    for x in range(w):
        for y in range(h):
            px[x, y] = ((x * 7 + y * 13) % 256, (x * 3) % 256, (y * 5) % 256)
    return rnd


def test_flatness_black_vs_noisy():
    assert desktop_shot.flatness(_img(400, 300, 0)) == 0.0
    assert desktop_shot.flatness(_noisy(400, 300)) > 100


def test_grab_window_crop(monkeypatch):
    big = _noisy(1000, 800)
    monkeypatch.setattr("PIL.ImageGrab.grab", lambda all_screens=True: big)
    monkeypatch.setattr(desktop_shot, "find_window",
                        lambda t: (100, 100, 500, 420, "Proxy Client Rev"))
    data, note = desktop_shot.grab_sync("window", "verge")
    assert data and "window 'Proxy Client Rev'" in note
    out = Image.open(io.BytesIO(data))
    assert out.size == (400, 320)


def test_grab_window_clamped(monkeypatch):
    big = _noisy(1000, 800)
    monkeypatch.setattr("PIL.ImageGrab.grab", lambda all_screens=True: big)
    monkeypatch.setattr(desktop_shot, "find_window",
                        lambda t: (-50, -50, 300, 300, "半窗外窗口"))
    data, note = desktop_shot.grab_sync("window", "半窗")
    assert data and Image.open(io.BytesIO(data)).size == (300, 300)


def test_grab_window_not_found(monkeypatch):
    big = _noisy(1000, 800)
    monkeypatch.setattr("PIL.ImageGrab.grab", lambda all_screens=True: big)
    monkeypatch.setattr(desktop_shot, "find_window", lambda t: None)
    with pytest.raises(RuntimeError):
        desktop_shot.grab_sync("window", "不存在")


def test_grab_black_frame_signal(monkeypatch):
    monkeypatch.setattr("PIL.ImageGrab.grab",
                        lambda all_screens=True: Image.new("RGB", (800, 600), (0, 0, 0)))
    data, note = desktop_shot.grab_sync("full", "")
    assert data is None and "full 800x600" in note


def test_desktop_screenshot_black_retry_success(monkeypatch, tmp_path):
    calls = []

    def fake_grab(target, title):
        calls.append(1)
        if len(calls) == 1:
            return None, "full 100x100"
        buf = io.BytesIO()
        _noisy(200, 150).save(buf, format="JPEG")
        return buf.getvalue(), "full 200x150"

    monkeypatch.setattr(desktop_shot, "grab_sync", fake_grab)
    monkeypatch.setattr(desktop_shot, "privacy_refused", lambda: False)
    import py.get_setting as gs
    monkeypatch.setattr(gs, "UPLOAD_FILES_DIR", str(tmp_path))
    monkeypatch.setattr(gs, "get_host", lambda: "127.0.0.1")
    monkeypatch.setattr(gs, "get_port", lambda: 9999)
    import py.ephemeral as ep
    monkeypatch.setattr(ep, "track", lambda p: None)
    out = asyncio.run(desktop_shot.see_desktop("full"))
    assert len(calls) == 2  # 黑帧重试一次
    assert "uploaded_files/desktop_" in out and "FIRST-HAND" in out
    assert any(f.startswith("desktop_") and f.endswith(".jpg")
               for f in os.listdir(tmp_path))


def test_desktop_screenshot_privacy_refused(monkeypatch):
    monkeypatch.setattr(desktop_shot, "privacy_refused", lambda: True)
    out = asyncio.run(desktop_shot.see_desktop("full"))
    assert "隐私" in out


def test_desktop_screenshot_business_error_passthrough(monkeypatch):
    monkeypatch.setattr(desktop_shot, "privacy_refused", lambda: False)
    import py.get_setting as gs
    monkeypatch.setattr(gs, "UPLOAD_FILES_DIR", "/nonexistent-sap-s390")

    def fake_grab(target, title):
        raise RuntimeError("未找到标题匹配（可见且非空矩形）的窗口: 'zzz'")

    monkeypatch.setattr(desktop_shot, "grab_sync", fake_grab)
    out = asyncio.run(desktop_shot.see_desktop("window", "zzz"))
    assert "未找到" in out


def test_taxonomy_r_domain():
    from py import tool_taxonomy as tt
    assert tt.perm_cap("see_desktop") == "r"
    assert tt.classify("see_desktop") == "media_analysis"


def test_wiring_chain():
    ta = open(os.path.join(_ROOT, "py", "tool_assembly.py"), encoding="utf-8").read()
    assert 'tools.append(tk["see_desktop_tool"])' in ta
    gf = ta.index("settings['tools']['getFile']['enabled']")
    assert ta.index("see_desktop_tool") > gf  # getFile 节内
    th = open(os.path.join(_ROOT, "py", "tool_hooks.py"), encoding="utf-8").read()
    assert '"see_desktop": see_desktop' in th
    se = open(os.path.join(_ROOT, "py", "stream_engine.py"), encoding="utf-8").read()
    assert '"see_desktop"}' in se  # _BROWSER_VISION_TOOLS
    assert "[First-hand desktop]" in se  # 注入前缀分支
    lf = open(os.path.join(_ROOT, "py", "load_files.py"), encoding="utf-8").read()
    assert '"name": "see_desktop"' in lf


def test_dpi_aware_before_heavy_imports():
    sv = open(os.path.join(_ROOT, "server.py"), encoding="utf-8").read()
    i_dpi = sv.index("SetProcessDpiAwarenessContext")
    assert i_dpi < sv.index("from py.cli_tool")
    assert 'ctypes.c_void_p(-4)' in sv
