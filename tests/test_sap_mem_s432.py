# -*- coding: utf-8 -*-
"""S432：sap_mem——SQLite 单库真相 + numpy 暴力召回 + mem0 影子镜像。

embed_fn 全部注入确定性伪嵌入（按文本哈希播种），测试不碰网络。
"""
import hashlib
import os
import sys

import numpy as np
import pytest

if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from py import sap_mem  # noqa: E402

D = 16


def fake_embed(texts):
    out = []
    for t in texts:
        seed = int.from_bytes(hashlib.sha256(str(t).encode("utf-8")).digest()[:8], "big")
        out.append(np.random.default_rng(seed).standard_normal(D).astype("float32"))
    return out


def boom_embed(texts):
    raise RuntimeError("embed endpoint down")


def make(tmp_path, embed=fake_embed, tag="test-model@x"):
    return sap_mem.SapMem(str(tmp_path / "sapmem.db"), embed, tag)


class TestStore:
    def test_add_and_get_all_shape(self, tmp_path):
        sm = make(tmp_path)
        mid = sm.add_raw("用户喜欢猫", timetamp="2026-12-01 10:00:00")
        got = sm.get_all()
        assert isinstance(got, dict) and "results" in got
        row = got["results"][0]
        assert row["id"] == mid and row["memory"] == "用户喜欢猫"
        assert row["hash"] and row["created_at"] and "updated_at" in row

    def test_fingerprint_guard(self, tmp_path):
        make(tmp_path)
        with pytest.raises(ValueError, match="指纹"):
            make(tmp_path, tag="another-model@y")

    def test_search_self_hit_and_order_matches_bruteforce(self, tmp_path):
        sm = make(tmp_path)
        texts = [f"记忆条目 {i} 号内容" for i in range(100)]
        ids = [sm.add_raw(t) for t in texts]
        q = texts[42]
        top = sm.search(q, limit=5)["results"]
        assert top[0]["id"] == ids[42]
        M = np.stack(fake_embed(texts))
        d2 = [float(np.sum((fake_embed([q])[0] - v) ** 2)) for v in M]
        expect = [ids[i] for i in np.argsort(d2)[:5]]
        assert [r["id"] for r in top] == expect

    def test_embed_failure_is_atomic(self, tmp_path):
        sm = make(tmp_path)
        sm.add_raw("旧条目")
        with pytest.raises(RuntimeError):
            sap_mem.SapMem(str(tmp_path / "b2.db"), boom_embed, "t2").add_raw("新条目")
        assert sm.count() == 1 and len(sm.audit_rows()) == 1

    def test_update_changes_vec_and_audits(self, tmp_path):
        sm = make(tmp_path)
        mid = sm.add_raw("用户住在临渚")
        assert sm.update(mid, "用户搬到海川")
        top = sm.search("用户搬到海川", limit=1)["results"]
        assert top[0]["id"] == mid and top[0]["memory"] == "用户搬到海川"
        ev = sm.audit_rows(5)
        upd = [r for r in ev if r[1] == "UPDATE"]
        assert upd and upd[0][2] == "用户住在临渚" and upd[0][3] == "用户搬到海川"
        assert sm.update("ghost", "x") is False

    def test_delete_removes_everything_but_audit(self, tmp_path):
        sm = make(tmp_path)
        mid = sm.add_raw("临时条目")
        assert sm.delete(mid)
        assert sm.get_all()["results"] == []
        assert sm.search("临时条目")["results"] == []
        assert any(r[1] == "DELETE" and r[2] == "临时条目" for r in sm.audit_rows())
        assert sm.delete(mid) is False

    def test_cache_invalidated_after_write(self, tmp_path):
        sm = make(tmp_path)
        sm.add_raw("第一条")
        assert len(sm.search("第一条", limit=5)["results"]) == 1
        sm.add_raw("第二条")
        assert sm.count() == 2
        assert len(sm.search("第二条", limit=5)["results"]) == 2


class TestMirror:
    def test_apply_mem0_results_all_events(self, tmp_path):
        sm = make(tmp_path)
        a = sm.apply_mem0_results({"results": [
            {"id": "u1", "memory": "事实一", "event": "ADD"},
            {"id": "u2", "memory": "事实二", "event": "ADD"},
            {"id": "x", "memory": "忽略", "event": "NONE"},
        ]}, metadata={"timetamp": "tt"})
        assert a == 2
        sm.apply_mem0_results({"results": [{"id": "u1", "memory": "事实一改", "event": "UPDATE"}]})
        assert sm.get_all()["results"]
        assert any(r["memory"] == "事实一改" for r in sm.get_all()["results"])
        n = sm.apply_mem0_results({"results": [{"id": "u2", "event": "DELETE"}]})
        assert n == 1 and sm.count() == 1

    def test_duplicate_add_falls_back_to_update(self, tmp_path):
        sm = make(tmp_path)
        sm.add_raw("原文", mid="dup")
        sm.apply_mem0_results({"results": [{"id": "dup", "memory": "新文", "event": "ADD"}]})
        assert sm.count() == 1
        assert sm.get_all()["results"][0]["memory"] == "新文"


class TestQueryInstruct:
    def test_wraps_and_persists(self, tmp_path):
        seen = []

        def rec(texts):
            seen.extend(texts)
            return fake_embed(texts)

        p = os.path.join(str(tmp_path), "qi.db")
        sm = sap_mem.SapMem(p, rec, "t@x")
        sm.add_raw("甲")
        sm.set_query_instruct("INSTRUCT: ")
        sm.search("甲")
        assert seen[-1] == "INSTRUCT: 甲"
        sm.close()
        sm2 = sap_mem.SapMem(p, rec, "t@x")
        assert sm2.query_instruct == "INSTRUCT: "
        sm2.close()


class TestImportRaw:
    def test_import_and_dedup(self, tmp_path):
        sm = make(tmp_path)
        v = fake_embed(["甲"])[0]
        mid = sm.import_raw("甲", v, mid="fixed-id", created_at="2026-01-02T03:04:05")
        assert mid == "fixed-id"
        assert sm.import_raw("甲 ", v) == ""  # 同文 hash 去重
        assert sm.count() == 1
        r = sm.search("甲", limit=1)["results"][0]
        assert r["memory"] == "甲"
        row = sm._conn.execute(
            "SELECT created_at, dims FROM memories m JOIN vec v ON m.id=v.mid "
            "WHERE m.id='fixed-id'").fetchone()
        assert str(row[0]).startswith("2026-01-02") and row[1] == len(v)
        sm.close()

    def test_outer_transaction(self, tmp_path):
        sm = make(tmp_path)
        v = fake_embed(["乙"])[0]
        sm._conn.execute("BEGIN")
        sm.import_raw("乙", v)
        assert sm.count() == 1  # 外层事务未提交前本连接可见
        sm._conn.rollback()
        assert sm.count() == 0


class TestFacadeAndSwitch:
    def _fac(self, tmp_path):
        sm = make(tmp_path)
        return sap_mem.SapMemFacade(sm, {"model": "m", "base_url": "u"}, {}), sm

    def test_add_infer_false(self, tmp_path):
        f, sm = self._fac(tmp_path)
        res = f.add("用户喜欢茶", user_id="u", metadata={"timetamp": "tt"}, infer=False)
        assert res["results"][0]["event"] == "ADD"
        assert sm.get_all()["results"][0]["memory"] == "用户喜欢茶"

    def test_add_infer_true_uses_extract_pipeline(self, tmp_path, monkeypatch):
        from py import sap_extract
        monkeypatch.setattr(sap_extract, "default_llm_fn",
                            lambda s: (lambda p: "用户爱喝咖啡" if "记忆提取器" in p
                                       else "ADD|用户爱喝咖啡"))
        f, sm = self._fac(tmp_path)
        out = f.add([{"role": "user", "content": "我爱咖啡"},
                     {"role": "assistant", "content": "记住"}], infer=True)
        assert out["applied"] == 1
        assert sm.get_all()["results"][0]["memory"] == "用户爱喝咖啡"

    def test_backend_selector(self, tmp_path, monkeypatch):
        from py import llm_gate
        sm = make(tmp_path)
        monkeypatch.setattr(sap_mem, "get_sapmem", lambda *a, **k: sm)
        fac = llm_gate.get_memory_backend("m" * 20, {}, {"memorySettings": {"backend": "sap_mem"}})
        assert isinstance(fac, sap_mem.SapMemFacade)

    def test_invalidate_clears_sap_instances(self, monkeypatch):
        from py import llm_gate
        key = ("gone-id", "m", "u")
        sap_mem._instances[key] = "dummy"
        llm_gate.invalidate_memory_cache("gone-id")
        assert key not in sap_mem._instances

    def test_remove_memory_invalidates(self):
        src = open(os.path.join(ROOT, "py", "routers", "memories.py"), encoding="utf-8").read()
        assert "shutil.rmtree(memory_dir)\n            llm_gate.invalidate_memory_cache" in src


class _FakeSM:
    def __init__(self):
        self.calls = []
        self.db_path = ""

    def apply_mem0_results(self, res, metadata=None):
        self.calls.append(("add", res))
        return 3

    def update(self, mid, text, source=""):
        self.calls.append(("update", mid, text))
        return True

    def delete(self, mid, source=""):
        self.calls.append(("delete", mid))
        return True

    def search(self, q, limit=10):
        return {"results": [{"id": "b"}, {"id": "a"}]}


class _FakeM0:
    def __init__(self):
        self.search_ret = {"results": [{"id": "a"}, {"id": "b"}]}

    def add(self, *a, **kw):
        return {"results": [{"id": "z1", "memory": "m", "event": "ADD"}]}

    def update(self, memory_id=None, data=None, **kw):
        return {"ok": 1}

    def delete(self, memory_id=None, **kw):
        return {"ok": 1}

    def search(self, query, **kw):
        return self.search_ret


def _wire_fake(monkeypatch, tmp_path, fake_sm, env="1"):
    monkeypatch.setenv("SAP_SHADOW_MEM", env)
    monkeypatch.setattr(sap_mem, "get_sapmem", lambda *a, **k: fake_sm)
    m0 = _FakeM0()
    sap_mem.wire(m0, "x" * 20, {"model": "t", "base_url": "u"})
    return m0


class TestWire:
    def test_env_off_passthrough_no_side_effects(self, monkeypatch, tmp_path):
        monkeypatch.delenv("SAP_SHADOW_MEM", raising=False)
        m0 = _FakeM0()
        monkeypatch.setattr(sap_mem, "get_sapmem",
                            lambda *a, **k: pytest.fail("影子关闭却构建了 sap_mem"))
        sap_mem.wire(m0, "x" * 20, {})
        assert m0.add("m")["results"][0]["id"] == "z1"
        assert m0.update(memory_id="i", data="d") == {"ok": 1}
        assert m0.delete(memory_id="i") == {"ok": 1}
        assert m0.search("q") is m0.search_ret

    def test_env_on_mirrors_all_ops(self, monkeypatch, tmp_path):
        fake = _FakeSM()
        m0 = _wire_fake(monkeypatch, tmp_path, fake)
        assert m0.add("msgs", user_id="u")["results"]
        assert fake.calls[-1][0] == "add"
        m0.update(memory_id="i7", data="新文")
        assert ("update", "i7", "新文") in fake.calls
        m0.delete(memory_id="i7")
        assert ("delete", "i7") in fake.calls

    def test_search_diff_written_and_never_breaks(self, monkeypatch, tmp_path):
        fake = _FakeSM()
        fake.db_path = str(tmp_path / "sapmem.db")
        fake.search_ret = None
        m0 = _wire_fake(monkeypatch, tmp_path, fake)
        m0.search_ret = {"results": [{"id": "a"}]}  # 与 fake 的 [b,a] 序不同
        res = m0.search("查询")
        assert res == {"results": [{"id": "a"}]}
        p = tmp_path / "shadow_diff.jsonl"
        assert p.exists() and "query" in p.read_text(encoding="utf-8")

    def test_shadow_exception_never_breaks_main(self, monkeypatch, tmp_path):
        class Bad(_FakeSM):
            def apply_mem0_results(self, res, metadata=None):
                raise RuntimeError("sap down")

        monkeypatch.setenv("SAP_SHADOW_MEM", "1")
        monkeypatch.setattr(sap_mem, "get_sapmem", lambda *a, **k: Bad())
        m0 = _FakeM0()
        sap_mem.wire(m0, "x" * 20, {})
        assert m0.add("m")["results"][0]["id"] == "z1"

    def test_build_path_wires_shadow(self):
        src = open(os.path.join(ROOT, "py", "llm_gate.py"), encoding="utf-8").read()
        assert "_wire_sap_shadow(m0, memory_id, cur_memory)" in src


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
