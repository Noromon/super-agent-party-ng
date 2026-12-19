# S393：治理闸（自提权送审 / evaluate_script 私网 / 灵动岛状态族 / 日志脱敏 / S319 钉）
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s393"))

from py import gov_gates  # noqa: E402
from py.stream_gen_helpers import toolcall_log_preview  # noqa: E402
from py.tool_hooks import _s393_approval  # noqa: E402


def _settings(mode="default"):
    return {"CLISettings": {"engine": "local", "cc_path": "C:/ws"},
            "localEnvSettings": {"permissionMode": mode}}


def _sent(s):
    return isinstance(s, str) and s.startswith('{"__sap_approval_v1__":1,')


# ---------- R1 自提权 ----------

def test_loosens_direction():
    assert gov_gates.loosens_mode({"local_permission_mode": "yolo"}, _settings()) == \
        ["localEnvSettings: default -> yolo"]
    assert gov_gates.loosens_mode({"local_permission_mode": "default"},
                                  _settings("yolo")) == []  # 收紧直放
    assert gov_gates.loosens_mode({"local_permission_mode": "default"}, _settings()) == []
    assert gov_gates.loosens_mode({"cli_enabled": True, "engine": "ds"}, _settings()) == []
    assert gov_gates.loosens_mode({"local_permission_mode": "plan",
                                   "ds_permission_mode": "yolo"},
                                  _settings()) == ["dsSettings: default -> yolo"]


def test_precheck_gate_privilege_escalation():
    s = _s393_approval("update_workspace_settings",
                       {"local_permission_mode": "yolo", "cli_enabled": True}, _settings())
    assert _sent(s)
    obj = json.loads(s)
    assert obj["tool_name"] == "update_workspace_settings"
    assert "放松权限" in obj["reason"]


def test_gate_exempt_under_yolo():
    assert _s393_approval("update_workspace_settings",
                          {"local_permission_mode": "yolo"}, _settings("yolo")) is None
    assert _s393_approval("dynamic_island_island_clipboard_list", {}, _settings("yolo")) is None


def test_tighten_passes():
    assert _s393_approval("update_workspace_settings",
                          {"local_permission_mode": "plan"}, _settings("yolo")) is None


# ---------- R2 evaluate_script 私网 ----------

def test_host_is_private():
    for h in ("127.0.0.1", "localhost", "10.1.2.3", "192.168.0.9", "172.20.5.6",
              "foo.local", "host.lan", "DESKTOP-X.local", "127.0.0.1:7860"):
        assert gov_gates.host_is_private(h), h
    for h in ("8.8.8.8", "example.invalid", "", None):
        assert not gov_gates.host_is_private(h), h


def test_evaluate_gate():
    assert gov_gates.evaluate_gate("function(){return fetch('/sdapi/v1/txt2img')}",
                                   "http://127.0.0.1:7860/") is True   # 相对 fetch 随 origin
    assert gov_gates.evaluate_gate("fetch('http://127.0.0.1:3456/upload')",
                                   "https://example.com/") is True     # 公网页打本机
    assert gov_gates.evaluate_gate("document.title", "https://example.com/") is False
    assert gov_gates.evaluate_gate("document.title", "") is False


def test_precheck_gate_evaluate(monkeypatch):
    from py import cdp_tool
    monkeypatch.setitem(cdp_tool._S393_PAGE_URL, "url", "http://127.0.0.1:7860/")
    s = _s393_approval("evaluate_script", {"script_code": "function(){fetch('/x')}"}, _settings())
    assert _sent(s) and json.loads(s)["tool_name"] == "evaluate_script"
    monkeypatch.setitem(cdp_tool._S393_PAGE_URL, "url", "https://example.com/")
    assert _s393_approval("evaluate_script", {"script_code": "document.title"}, _settings()) is None


def test_cdp_url_track():
    from py import cdp_tool
    old = cdp_tool.s393_last_page_url()
    try:
        cdp_tool._s393_track("http://192.168.1.5:8188/")
        assert cdp_tool.s393_last_page_url() == "http://192.168.1.5:8188/"
        cdp_tool._s393_track(None)
        cdp_tool._s393_track("  ")
        assert cdp_tool.s393_last_page_url() == "http://192.168.1.5:8188/"  # 空不覆盖
    finally:
        cdp_tool._S393_PAGE_URL["url"] = old


# ---------- R3 灵动岛 ----------

def test_island_ask_set():
    assert gov_gates.island_ask("dynamic_island_island_pomodoro_start")
    assert gov_gates.island_ask("island_clipboard_list")
    assert gov_gates.island_ask("dynamic_island_island_music_next")
    assert not gov_gates.island_ask("dynamic_island_island_get_time")
    assert not gov_gates.island_ask("dynamic_island_island_pomodoro_status")
    assert not gov_gates.island_ask("dynamic_island_island_weather_get_current")
    s = _s393_approval("dynamic_island_island_pomodoro_start",
                       {"task_name": "S02"}, _settings())
    assert _sent(s)
    assert _s393_approval("dynamic_island_island_get_time", {}, _settings()) is None


# ---------- R1/R3 治理类 always 降 once ----------

def test_always_downgrade():
    assert gov_gates.always_downgrade("update_workspace_settings",
                                      {"local_permission_mode": "default"}, _settings())
    # S394b(V5)：engine/cli_enabled 变更一律送审且只许一次性（曾是零审批跳板）
    assert gov_gates.always_downgrade("update_workspace_settings",
                                      {"engine": "ds"}, _settings())
    assert gov_gates.always_downgrade("update_workspace_settings",
                                      {"cli_enabled": True}, _settings())
    assert gov_gates.always_downgrade("evaluate_script", {}, _settings())
    assert gov_gates.always_downgrade("dynamic_island_island_clipboard_write", {}, _settings())
    assert not gov_gates.always_downgrade("shell_docker", {"command": "ls"}, _settings())


# ---------- R4 日志脱敏 ----------

def test_log_redact():
    s = toolcall_log_preview('{"api_key":"sk-abc123","password":"hunter2","path":"C:/x"}', True)
    assert "sk-abc123" not in s and "hunter2" not in s
    assert "C:/x" in s and "***" in s
    s2 = toolcall_log_preview('{"Authorization":"Bearer zz","n":1}', False)
    assert "Bearer zz" not in s2
    assert toolcall_log_preview(None, True) == ""


# ---------- R5 S319 措辞钉 ----------

def test_s319_scope_pin():
    src = open(os.path.join(_ROOT, "py", "prompt_builders.py"), encoding="utf-8").read()
    assert "禁止另开浏览器页登录第三方站点充当 API 代理" in src
    assert "既定抽象" in src
