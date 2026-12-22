# -*- coding: utf-8 -*-
# S422b 守卫：浏览器私网 origin 闸的 URL 解析覆盖面 + fail-closed（T2#4 scheme 轴）。
# 旧 _url_host 仅 https?://，且 browser_gate 对非 http(s) 盲补 http://，使
# ws://、//169.254.169.254（协议相对）、file://、十进制/八进制 IP（http://2130706433）
# 等被洗成「公网」零审批。修复：urlsplit 解析任意 scheme + //host；origin-bearing
# 却无可判定主机一律送审；host_is_private 增 inet_aton 归一。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s422b"))

from py import gov_gates as g  # noqa: E402


class TestSchemeCoverage:
    def test_protocol_relative_private(self):
        assert g.browser_gate("navigate_page", {"url": "//169.254.169.254/latest/meta-data"}, "")
        assert g.browser_gate("new_page", {"url": "//10.1.2.3/x"}, "")

    def test_non_http_scheme_private(self):
        assert g.browser_gate("navigate_page", {"url": "ws://127.0.0.1:7860"}, "")
        assert g.browser_gate("navigate_page", {"url": "gopher://[::1]:9/x"}, "")

    def test_file_scheme_fail_closed(self):
        # file:// 无 authority → origin-bearing 但无可判定主机 → fail-closed 送审
        assert g.browser_gate("navigate_page", {"url": "file:///etc/passwd"}, "")

    def test_encoded_ip_forms_private(self):
        assert g.browser_gate("navigate_page", {"url": "http://2130706433"}, "")       # 十进制 127.0.0.1
        assert g.browser_gate("navigate_page", {"url": "http://0177.0.0.1"}, "")        # 八进制
        assert g.browser_gate("navigate_page", {"url": "http://0x7f000001"}, "")        # 十六进制
        assert g.browser_gate("navigate_page", {"url": "http://127.1"}, "")             # 缩写

    def test_public_still_passes(self):
        assert not g.browser_gate("navigate_page", {"url": "https://example.com/a"}, "")
        assert not g.browser_gate("navigate_page", {"url": "http://8.8.8.8"}, "")
        assert not g.browser_gate("navigate_page", {"url": "//cdn.example.com/x.js"}, "")
        assert not g.browser_gate("navigate_page", {"url": "/just/a/path"}, "")
        assert not g.browser_gate("navigate_page", {"url": ""}, "")

    def test_bare_host_still_caught(self):
        # 既有裸 host 行为不回归
        assert g.browser_gate("new_page", {"url": "10.0.0.5:8080/x"}, "")


class TestUrlHostExtract:
    def test_all_schemes_and_relative(self):
        assert g._url_host("ws://127.0.0.1:7860") == "127.0.0.1:7860"
        assert g._url_host("//169.254.169.254") == "169.254.169.254"
        assert g._url_host("http://user:pass@10.0.0.1:8080/x") == "10.0.0.1:8080"
        assert g._url_host("file:///etc/passwd") == ""

    def test_browser_param_host(self):
        assert g._browser_param_host("127.0.0.1:7860") == "127.0.0.1:7860"
        assert g._browser_param_host("ws://[::1]:9") == "[::1]:9"
        assert g._browser_param_host("") == ""


class TestHostIsPrivateEncoding:
    def test_numeric_forms(self):
        assert g.host_is_private("2130706433") is True
        assert g.host_is_private("0177.0.0.1") is True
        assert g.host_is_private("0x7f000001") is True
        assert g.host_is_private("127.1") is True

    def test_public_and_normal(self):
        assert g.host_is_private("8.8.8.8") is False
        assert g.host_is_private("0x8.8.8.8") is False   # 0x8=8 → 8.8.8.8 公网
        assert g.host_is_private("10.0.0.1") is True      # 规范点分仍正确
