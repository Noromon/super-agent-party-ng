# -*- coding: utf-8 -*-
"""S431：delete→add 覆盖性损坏的墓碑补丁 + 隐形记忆告警。

活库实测：8862 条中 3378 条隐形（11-12 月新记忆约 8 成失明），根因是
provider.delete 弹出 idx2id 挖洞 + insert 以 len(idx2id) 分配 int id，
mem0 update 阶段在缓存实例的活会话里每轮 delete→add 都在滚雪球。
"""
import os
import sys
from types import SimpleNamespace

if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from py.llm_gate import _idx2id_guard_warning, _patch_vs_delete_tombstone  # noqa: E402
from py.memory_store import invisible_count  # noqa: E402

_VS = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]


class TestInvisibleCount:
    def test_basic(self):
        ds = {"a": {}, "b": {}, "c": {}}
        assert invisible_count(ds, {0: "a", 1: "b", 2: "s134-orphan-2"}) == 1
        assert invisible_count(ds, {}) == 3

    def test_tombstone_never_counted(self):
        assert invisible_count({}, {0: "s134-orphan-0"}) == 0


class TestDeleteTombstonePatch:
    def test_delete_then_add_no_overwrite(self, tmp_path):
        from mem0.vector_stores.faiss import FAISS
        vs = FAISS(collection_name="s431t", path=str(tmp_path), embedding_model_dims=4)
        vs.insert(vectors=_VS[:3], payloads=[{"data": f"t{i}"} for i in range(3)],
                  ids=["u1", "u2", "u3"])
        _patch_vs_delete_tombstone(SimpleNamespace(vector_store=vs))
        vs.delete("u2")
        vals = set(vs.index_to_id.values())
        assert "u2" not in vals and "u1" in vals and "u3" in vals
        assert len(vs.index_to_id) == 3  # 洞被墓碑回填，不变式保持
        assert "u2" not in vs.docstore
        vs.insert(vectors=[_VS[3]], payloads=[{"data": "t4"}], ids=["u4"])
        vals = list(vs.index_to_id.values())
        assert {"u1", "u3", "u4"} <= set(vals)  # 新写入没有踩掉任何旧映射
        assert len(vals) == 4 and len(set(v for v in vals if not str(v).startswith("s134-"))) == 3
        assert vs.index.ntotal == 4

    def test_delete_unknown_id_passthrough(self, tmp_path):
        from mem0.vector_stores.faiss import FAISS
        vs = FAISS(collection_name="s431t", path=str(tmp_path), embedding_model_dims=4)
        vs.insert(vectors=_VS[:2], payloads=[{"data": "x"}, {"data": "y"}], ids=["u1", "u2"])
        _patch_vs_delete_tombstone(SimpleNamespace(vector_store=vs))
        vs.delete("ghost")  # 漂移 uuid：provider 只 warning，不应造墓碑/丢映射
        assert len(vs.index_to_id) == 2 and "ghost" not in vs.index_to_id.values()

    def test_patch_is_idempotent(self, tmp_path):
        from mem0.vector_stores.faiss import FAISS
        vs = FAISS(collection_name="s431t", path=str(tmp_path), embedding_model_dims=4)
        ns = SimpleNamespace(vector_store=vs)
        _patch_vs_delete_tombstone(ns)
        _patch_vs_delete_tombstone(ns)
        assert getattr(vs, "_s431_delete_patched", False)


class TestGuardInvisibleWarning:
    def _capture(self, mapping, docstore):
        from py import llm_gate

        vs = SimpleNamespace(index=SimpleNamespace(ntotal=100),
                             docstore=docstore, index_to_id=mapping)
        m0 = SimpleNamespace(vector_store=vs)

        msgs = []
        real = llm_gate.logging.getLogger("app").warning
        llm_gate.logging.getLogger("app").warning = lambda m, *a, **k: msgs.append(m)
        try:
            _idx2id_guard_warning(m0, "deadbeef-1234")
        finally:
            llm_gate.logging.getLogger("app").warning = real
        return msgs

    def test_invisible_triggers_rebuild_hint(self):
        msgs = self._capture({i: f"ghost{i}" for i in range(100)},
                             {str(i): {} for i in range(100)})
        assert msgs and "rebuild_memory_index_s431" in msgs[0]

    def test_healthy_stays_quiet(self):
        msgs = self._capture({i: str(i) for i in range(100)},
                             {str(i): {} for i in range(100)})
        assert msgs == []


class TestSourcePins:
    def test_build_path_wires_patch(self):
        src = open(os.path.join(ROOT, "py", "llm_gate.py"), encoding="utf-8").read()
        assert "m0 = Memory.from_config(config)\n    _patch_vs_delete_tombstone(m0)" in src


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
