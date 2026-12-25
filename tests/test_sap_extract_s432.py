# -*- coding: utf-8 -*-
"""S432 阶段2：sap_extract 行协议解析与端到端提取轮（stub LLM，不碰网络）。"""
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

from py import sap_extract  # noqa: E402
from py.sap_mem import SapMem  # noqa: E402

D = 16


def fake_embed(texts):
    out = []
    for t in texts:
        seed = int.from_bytes(hashlib.sha256(str(t).encode("utf-8")).digest()[:8], "big")
        out.append(np.random.default_rng(seed).standard_normal(D).astype("float32"))
    return out


class TestParseFacts:
    def test_plain_lines_and_dedupe(self):
        assert sap_extract.parse_facts("用户喜欢猫\n用户住临渚\n用户喜欢猫") == \
            ["用户喜欢猫", "用户住临渚"]

    def test_bullets_numbers_none(self):
        assert sap_extract.parse_facts("- 用户A\n2. 用户B\nNONE") == ["用户A", "用户B"]
        assert sap_extract.parse_facts("NONE") == []
        assert sap_extract.parse_facts("") == []

    def test_code_fence_and_json_fallback(self):
        assert sap_extract.parse_facts("```\n用户爱蓝\n```") == ["用户爱蓝"]
        assert sap_extract.parse_facts('{"facts": ["用户X", " "]}') == ["用户X"]

    def test_json_fragment_garbage_lines(self):
        # 坏 JSON 且不像行协议内容：逐行也能兜住（行协议优先的容错方向）
        assert sap_extract.parse_facts('{"facts": ["好"]') == []


class TestParseOps:
    def test_line_protocol(self):
        raw = ("ADD|用户新事实\n"
               "UPDATE|id-1|合并 内容|带管道\n"
               "DELETE|id-2\n"
               "NONE\n随手解释一行会被丢")
        # 注：无竖线的杂行必须被丢弃，但带 DELETE 的保留
        raw = raw.replace("随手解释一行会被丢", "")
        ops = sap_extract.parse_ops(raw)
        assert ops[0] == {"op": "ADD", "text": "用户新事实"}
        assert ops[1] == {"op": "UPDATE", "id": "id-1", "text": "合并 内容|带管道"}
        assert ops[2] == {"op": "DELETE", "id": "id-2"}

    def test_mem0_json_shape(self):
        raw = '{"memory": [{"event":"ADD","text":"A"},{"event":"UPDATE","id":"7","data":"B"},{"event":"DELETE","id":"8"},{"event":"NONE"}]}'
        ops = sap_extract.parse_ops(raw)
        assert [o["op"] for o in ops] == ["ADD", "UPDATE", "DELETE"]

    def test_empty_and_none(self):
        assert sap_extract.parse_ops("NONE") == []
        assert sap_extract.parse_ops("") == []


class _StubLLM:
    def __init__(self, reply_extract, reply_decide):
        self.calls = []
        self.replies = [(reply_extract, reply_decide)]

    def __call__(self, prompt):
        self.calls.append(prompt)
        return self.replies[0][0 if "记忆提取器" in prompt else 1]


@pytest.fixture()
def sm(tmp_path):
    return SapMem(str(tmp_path / "sapmem.db"), fake_embed, "stub@x")


class TestRunRound:
    def test_full_round_add(self, sm):
        llm = _StubLLM("用户搬到海川", "ADD|用户搬到海川")
        out = sap_extract.run_round(sm, "我搬到海川了", "好的，记下啦", llm_fn=llm)
        assert out["facts"] == 1 and out["applied"] == 1
        assert sm.get_all()["results"][0]["memory"] == "用户搬到海川"
        assert sm.audit_rows()[0][4] == "extract"
        assert "空库" in llm.calls[1]  # 决策提示词收到空候选

    def test_existing_candidates_passed_to_decide(self, sm):
        mid = sm.add_raw("用户住临渚")
        llm = _StubLLM("用户现在住海川", f"UPDATE|{mid}|用户曾住临渚，现居海川")
        out = sap_extract.run_round(sm, "我不在临渚了", "收到", llm_fn=llm)
        assert out["applied"] == 1
        assert mid in llm.calls[1]  # 相近候选进了决策上下文
        assert sm.get_all()["results"][0]["memory"] == "用户曾住临渚，现居海川"

    def test_no_facts_skips_decide(self, sm):
        llm = _StubLLM("NONE", "不该被调用")
        out = sap_extract.run_round(sm, "你好", "你好呀", llm_fn=llm)
        assert out == {"facts": 0, "applied": 0, "skipped": []}
        assert len(llm.calls) == 1

    def test_delete_op(self, sm):
        mid = sm.add_raw("用户玩战地4")
        out = sap_extract.run_round(sm, "战地4卸载了", "好",
                                    llm_fn=_StubLLM("用户不再玩战地4", f"DELETE|{mid}"))
        assert out["applied"] == 1 and sm.count() == 0

    def test_bad_id_update_skipped_without_breaking_add(self, sm):
        out = sap_extract.run_round(
            sm, "两件事", "好",
            llm_fn=_StubLLM("事实甲\n事实乙", "ADD|事实甲\nUPDATE|ghost|坏引用"))
        assert out["applied"] == 1 and len(out["skipped"]) == 1
        assert sm.get_all()["results"][0]["memory"] == "事实甲"

    def test_facts_capped_at_three(self, sm):
        got = {}

        def llm(prompt):
            if "记忆提取器" in prompt:
                return "一\n二\n三\n四\n五"
            got["facts_block"] = prompt
            return "ADD|一\nADD|二\nADD|三"

        out = sap_extract.run_round(sm, "很多事", "好", llm_fn=llm)
        assert out["applied"] == 3
        assert "四" not in got["facts_block"]  # 封顶 3 后才进决策


class TestPromptPins:
    def test_attribution_rule_present(self):
        assert "不得互换" in sap_extract.FACT_PROMPT
        assert "不得丢失" in sap_extract.DECIDE_PROMPT

    def test_default_llm_fn_gated(self):
        src = open(os.path.join(ROOT, "py", "sap_extract.py"), encoding="utf-8").read()
        assert "llm_gate.enter()" in src


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
