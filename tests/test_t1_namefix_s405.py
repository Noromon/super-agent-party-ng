# S405 确证缺陷修复钉：LLM 可见文案里的错名清零、cancel_by_peer 携带凭据、
# cowork 两引擎对齐（complete 路径镜像 orchestrator 重置）。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s405"))


def _read(*parts):
    with open(os.path.join(_ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


class TestWrongNamesGone:
    def test_kill_process_name_in_close_description(self):
        src = _read("py", "cli_tool.py")
        assert "use kill_process_tool for that" in src
        assert "kill_process_tool_local" not in src  # 该名不存在（真名 kill_process_tool）

    def test_bg_task_close_name_in_ledger_notes(self):
        src = _read("py", "bg_task_ledger.py")
        assert "bg_task_close_tool_local 销掉" in src
        assert "bg_task_close_tool_local 注销" in src
        assert "bg_task_close_tool " not in src  # 缺 _local 的真名错写清零

    def test_get_process_logs_tool_in_bash_hints(self):
        src = _read("py", "cli_tool.py")
        # docker + local 系背景/超时提示必须用真名 get_process_logs_tool
        assert "check get_process_logs_tool before relying" in src
        assert "call get_process_logs_tool with this PID" in src
        assert src.count("poll get_process_logs_tool") == 4  # 2x poll)+2x instead
        # 裸错名（后跟空格/右括号）不残留
        assert "check get_process_logs " not in src
        assert "call get_process_logs " not in src
        assert "poll get_process_logs)" not in src
        assert "poll get_process_logs instead" not in src

    def test_read_file_range_names(self):
        src = _read("py", "cli_tool.py")
        assert "continue with read_file_range_tool;" in src  # docker 版描述
        assert "continue with read_file_range_tool_local;" in src  # local 版描述
        # S420a：截断提示不再写死单变体，改按声明集择引擎正确名
        assert "_trunc_hint()" in src and 'pick("read_file_range_tool", "read_file_range_tool_local")' in src
        assert "Use 'read_file_range_tool_local' to explore" not in src
        # 缺 tool 的真名错写（描述/提示内）清零
        assert "continue with read_file_range;" not in src
        assert "continue with read_file_range_local;" not in src
        assert "'read_file_range_local' to explore" not in src


class TestCancelByPeerCarriesToken:
    def test_authorization_header_present(self, monkeypatch):
        from py import stream_stop

        class _Resp:
            def __init__(self, status):
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        captured = {}

        class _Session:
            def __init__(self, timeout=None, headers=None, **kw):
                captured["headers"] = headers

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def post(self, url, **kw):
                captured["url"] = url
                return _Resp(200)

        from py import auth
        monkeypatch.setattr(auth, "MACHINE_TOKEN", "mt-cap-s405")
        monkeypatch.setattr("py.get_setting.get_port", lambda: "9999")
        monkeypatch.setattr(stream_stop.aiohttp, "ClientSession", _Session)
        ok = asyncio.run(stream_stop.cancel_by_peer("xmpp", "peerX"))
        assert ok is True
        assert captured["headers"] == {"Authorization": "Bearer mt-cap-s405"}


class TestCoworkEngineParity:
    def test_stream_declares_orchestrator(self):
        sr = _read("py", "stream_response.py")
        # stream 路径既有实现：cowork 重置为纯编排器三件套
        assert 'permission_mode == "cowork"' in sr
        assert "tools.append(create_subtask_tool)" in sr

    def test_complete_engine_mirrors_cowork_reset(self):
        ce = _read("py", "complete_engine.py")
        # S405：complete 路径必须经 helper 镜像 cowork orchestrator 重置
        assert "def _ns_cowork_align(" in ce
        assert '_perm == "cowork"' in ce
        assert "tools = [_cs_tool, _qt_tool, _cx_tool]" in ce
        assert "from py.task_tools import" in ce
        # 且必须在绑定终态之前调用（可见性=可达性同源）；S415：kb 追加插于二者之间，
        # 故相邻字面钉改顺序钉——cowork 重置仍在绑定之前。
        assert "tools = _ns_cowork_align(request, settings, tools)" in ce
        assert ce.index("tools = _ns_cowork_align(request, settings, tools)") \
            < ce.index("_ns_bind_final(request, tools)  # S398")
