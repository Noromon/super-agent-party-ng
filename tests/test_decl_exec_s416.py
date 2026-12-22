# S416 Phase3：批复执行通道（第二执行路径）回灌声明集单一权威。
# 生成流绑定后把声明集快照进 entry（_active_streams[stream_id]["_decl_exec"]）；
# 批复执行端点（独立任务上下文、contextvar 不回流）经 stream_id 取回并强制。
# 模型只能调用本轮可见工具，故被批工具必在其内——合法批复永不被误拒。
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s416"))

from py import approval_exec as ae  # noqa: E402
from py import tool_allowlist as ta  # noqa: E402


def _read(*parts):
    return open(os.path.join(_ROOT, *parts), encoding="utf-8").read()


class TestSnapshotIntoEntry:
    def setup_method(self):
        ta._var.set(None)

    def teardown_method(self):
        ta._var.set(None)

    def test_writes_current_set(self):
        ta.bind_from_tools([{"function": {"name": "shell_tool_local"}}])
        e = {"id": "s1"}
        ta.snapshot_into_entry(e)
        assert e["_decl_exec"] == frozenset({"shell_tool_local"})

    def test_unbound_writes_nothing(self):
        # current()=None（生成轮未绑定=无约束）不得写快照
        e = {"id": "s1"}
        ta.snapshot_into_entry(e)
        assert "_decl_exec" not in e

    def test_empty_set_is_snapshotted(self):
        ta.bind_from_tools([])  # 空集=全拒
        e = {}
        ta.snapshot_into_entry(e)
        assert e["_decl_exec"] == frozenset()

    def test_non_dict_skipped(self):
        ta.bind_from_tools([{"function": {"name": "x"}}])
        ta.snapshot_into_entry(None)  # 不抛


class _Srv:
    def __init__(self, streams):
        self._active_streams = streams

    @staticmethod
    async def _approval_exec_dedup(*a, **k):
        return None


def _wire(monkeypatch, streams):
    monkeypatch.setattr(ae, "_srv", lambda: _Srv(streams))
    monkeypatch.setattr(ae, "load_settings",
                        lambda: asyncio.sleep(0, result={"CLISettings": {}}))
    monkeypatch.setattr(ae, "_run_approved_hook",
                        lambda tool_name, tool_params, settings=None:
                        asyncio.sleep(0, result={"result": "EXEC:" + tool_name}))


class TestExecChannelEnforcement:
    def test_tool_in_snapshot_executes(self, monkeypatch):
        _wire(monkeypatch, {"S": {"id": "S", "_decl_exec": frozenset({"shell_tool_local"})}})
        out = asyncio.run(ae.execute_approved_tool(
            "shell_tool_local", {}, "once", "S"))
        assert out["result"] == "EXEC:shell_tool_local"

    def test_alias_in_snapshot_executes(self, monkeypatch):
        # multi_tool_use. 前缀归一化后在集内 → 放行
        _wire(monkeypatch, {"S": {"_decl_exec": frozenset({"shell_tool_local"})}})
        out = asyncio.run(ae.execute_approved_tool(
            "multi_tool_use.shell_tool_local", {}, "once", "S"))
        assert out["result"] == "EXEC:multi_tool_use.shell_tool_local"

    def test_tool_out_of_snapshot_rejected(self, monkeypatch):
        _wire(monkeypatch, {"S": {"_decl_exec": frozenset({"read_file_tool_local"})}})
        out = asyncio.run(ae.execute_approved_tool(
            "shell_tool_local", {}, "once", "S"))
        assert "不在该次生成的工具声明中" in out["result"]

    def test_empty_snapshot_rejects_any(self, monkeypatch):
        # 空集快照=该轮全拒（如 behavior 零工具轮），任何批复执行都拒
        _wire(monkeypatch, {"S": {"_decl_exec": frozenset()}})
        out = asyncio.run(ae.execute_approved_tool(
            "shell_tool_local", {}, "once", "S"))
        assert "不在该次生成的工具声明中" in out["result"]

    def test_no_snapshot_backward_compatible(self, monkeypatch):
        # entry 存在但无 _decl_exec（生成流未走快照路径）→ 不约束
        _wire(monkeypatch, {"S": {"id": "S"}})
        out = asyncio.run(ae.execute_approved_tool(
            "shell_tool_local", {}, "once", "S"))
        assert out["result"] == "EXEC:shell_tool_local"

    def test_no_stream_id_not_constrained(self, monkeypatch):
        _wire(monkeypatch, {"S": {"_decl_exec": frozenset()}})
        out = asyncio.run(ae.execute_approved_tool(
            "shell_tool_local", {}, "once"))  # 无 stream_id
        assert out["result"] == "EXEC:shell_tool_local"

    def test_cancelled_stream_still_cancelled(self, monkeypatch):
        # 取消优先：cancelled entry 返回 Cancelled（既有语义不变）
        _wire(monkeypatch, {"S": {"cancelled": True, "_decl_exec": frozenset({"x"})}})
        out = asyncio.run(ae.execute_approved_tool("shell_tool_local", {}, "once", "S"))
        assert "[Cancelled]" in out["result"]


class TestWiringPins:
    def test_stream_response_snapshots(self):
        sr = _read("py", "stream_response.py")
        assert "snapshot_into_entry(_st.get(\"_entry\"))" in sr

    def test_complete_engine_snapshots(self):
        ce = _read("py", "complete_engine.py")
        assert "snapshot_into_entry(_current_stream_entry.get())" in ce
        # 快照须在绑定之后（同 _ns_bind_final helper 内）
        i_bind = ce.index("_tool_allowlist.bind_from_tools(tools)")
        i_snap = ce.index("_tool_allowlist.snapshot_into_entry(_current_stream_entry.get())")
        assert i_bind < i_snap

    def test_approval_exec_enforces(self):
        ax = _read("py", "approval_exec.py")
        assert '_decl_exec' in ax
        assert "不在该次生成的工具声明中" in ax
        assert "批复执行通道与声明集同源校验" in ax
