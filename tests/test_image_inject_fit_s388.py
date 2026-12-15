# S388：进模型图片降采样（事故 1919x4709+1080x7923 全量像素拖死引擎）
import base64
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
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s388"))

from py.llm_tool import _fit_image_for_server, image_inject_limits  # noqa: E402


def _png_b64(w, h, mode="RGB"):
    color = (200, 30, 30) if mode == "RGB" else (200, 30, 30, 128)
    img = Image.new(mode, (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8"), "image/png"


def _decode_size(b64):
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    return img.size, img.mode


@pytest.fixture()
def caps(monkeypatch):
    monkeypatch.setattr("py.llm_tool.image_inject_limits", lambda: (4096, 4_000_000))


def test_side_cap_downscales(caps):
    b64, mime = _png_b64(200, 9000)
    out, out_mime = _fit_image_for_server(b64, mime)
    (w, h), _ = _decode_size(out)
    assert max(w, h) <= 4096 and out_mime == "image/jpeg"


def test_pixel_cap_downscales(caps):
    b64, mime = _png_b64(3000, 3000)
    out, _ = _fit_image_for_server(b64, mime)
    (w, h), _ = _decode_size(out)
    assert w * h <= 4_000_000 + 4096


def test_small_image_untouched(caps):
    b64, mime = _png_b64(400, 300)
    assert _fit_image_for_server(b64, mime) == (b64, mime)


def test_zero_limits_passthrough(monkeypatch):
    monkeypatch.setattr("py.llm_tool.image_inject_limits", lambda: (0, 0))
    b64, mime = _png_b64(200, 9000)
    assert _fit_image_for_server(b64, mime) == (b64, mime)


def test_alpha_stays_png(caps):
    b64, mime = _png_b64(100, 9000, mode="RGBA")
    out, out_mime = _fit_image_for_server(b64, mime)
    (w, h), mode = _decode_size(out)
    assert max(w, h) <= 4096 and out_mime == "image/png" and mode == "RGBA"


def test_animated_gif_skipped(caps):
    f0 = Image.new("RGB", (100, 8000), (10, 20, 30))
    f1 = Image.new("RGB", (100, 8000), (200, 210, 220))
    buf = io.BytesIO()
    f0.save(buf, format="GIF", save_all=True, append_images=[f1], duration=50, loop=0)
    b64 = base64.b64encode(buf.getvalue()).decode("utf-8")
    assert _fit_image_for_server(b64, "image/gif") == (b64, "image/gif")


def test_broken_data_passthrough(caps):
    assert _fit_image_for_server("###notbase64###", "image/png") == ("###notbase64###", "image/png")


def test_limits_default_when_srv_broken(monkeypatch):
    import py.srv_ref as srv_ref

    def _boom():
        raise RuntimeError("srv not ready")

    monkeypatch.setattr(srv_ref, "srv", _boom)
    assert image_inject_limits() == (4096, 4_000_000)


def test_limits_read_from_settings(monkeypatch):
    import py.srv_ref as srv_ref

    class _S:
        settings = {"systemSettings": {"imageInjectMaxSide": 2048, "imageInjectMaxPixels": 0}}

    monkeypatch.setattr(srv_ref, "srv", lambda: _S())
    assert image_inject_limits() == (2048, 0)


def test_wired_in_images_in_messages():
    src = open(os.path.join(_ROOT, "py", "vision_tools.py"), encoding="utf-8").read()
    assert "_normalize_image_for_server(base64_data, mime_type)" in src
    assert "_fit_image_for_server(base64_data, mime_type)" in src
    assert src.index("_fit_image_for_server(base64_data, mime_type)") > src.index(
        "_normalize_image_for_server(base64_data, mime_type)")


def test_frontend_wired():
    page = open(os.path.join(_ROOT, "static", "templates", "page_system.html"), encoding="utf-8").read()
    assert "systemSettings.imageInjectMaxSide" in page and "systemSettings.imageInjectMaxPixels" in page
    zh = open(os.path.join(_ROOT, "static", "js", "locales", "zh-CN.js"), encoding="utf-8").read()
    en = open(os.path.join(_ROOT, "static", "js", "locales", "en-US.js"), encoding="utf-8").read()
    for k in ("imageInjectMaxSide", "imageInjectMaxSideHint", "imageInjectMaxPixels", "imageInjectMaxPixelsHint"):
        assert f"'{k}'" in zh and f"'{k}'" in en
    data = open(os.path.join(_ROOT, "static", "js", "data", "20_brain_settings.js"), encoding="utf-8").read()
    assert "imageInjectMaxSide: 4096" in data and "imageInjectMaxPixels: 4000000" in data
