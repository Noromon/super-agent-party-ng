# -*- coding: utf-8 -*-
"""S345：执行层工具白名单 + 自主轮护栏 + 上下文瘦身。

事故：日记平台请求走 CE 非流式路径，enable_tools 过滤在该路径缺失 →
全量工具声明泄漏给"禁工具"轮，模型被长期记忆任务素材带偏，连发
shell/edit/浏览器工具近一小时，dispatch 照单全收。本测试钉住四道防线：
allowlist 绑定/校验、CE/SR 绑定接线、自主轮上限独立于破限、行为轮瘦身。
"""
import asyncio
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]

from py import tool_allowlist, tool_cap  # noqa: E402
from py.im_chain import autonomy_context_tail  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def _t(name):
    return {"type": "function", "function": {"name": name}}


# ---------------- allowlist 核心语义 ----------------

def test_unbound_allows_all():
    tool_allowlist.bind_from_tools(None)
    assert tool_allowlist.is_allowed("shell") is True
    assert tool_allowlist.current() is None


def test_bound_subset_and_empty():
    tool_allowlist.bind_from_tools([_t("read_file"), _t("web_search")])
    assert tool_allowlist.is_allowed("read_file")
    assert not tool_allowlist.is_allowed("shell")
    tool_allowlist.bind_from_tools([])
    assert not tool_allowlist.is_allowed("read_file")  # 空集=全拒（无工具轮真语义）
    tool_allowlist.bind_from_tools(None)


def test_alias_prefix():
    tool_allowlist.bind_from_tools([_t("read_file")])
    assert tool_allowlist.is_allowed("multi_tool_use.read_file")  # 别名两侧比对
    assert not tool_allowlist.is_allowed("multi_tool_use.shell")
    tool_allowlist.bind_from_tools(None)


def test_dispatch_rejects_out_of_table():
    from py.tool_hooks import dispatch_tool
    tool_allowlist.bind_from_tools([_t("read_file")])
    try:
        out = asyncio.run(dispatch_tool("shell", {"command": "dir"}, {}))
    finally:
        tool_allowlist.bind_from_tools(None)
    # S404：声明集判定（可见性=可达性统一）先于 is_allowed——表外调用直接
    # 以"非法工具调用"拒绝（不论 cap-grant 是否放行），旧 DENY_TEXT 文案
    # 随声明集判定一并退役。
    assert isinstance(out, str) and "非法工具调用" in out and "shell" in out


# ---------------- 接线：绑定调用必须存在于两条引擎路径 ----------------

def test_bindings_wired_in_both_engines():
    sr = _read("py", "stream_response.py")
    ce = _read("py", "complete_engine.py")
    assert "_tool_allowlist.bind_from_tools(tools)" in sr
    assert "_tool_allowlist.bind_from_tools(tools)" in ce
    # CE 非流式路径必须补声明侧过滤（夺舍主 breach：enable_tools 曾在此失守）
    assert "_stream_filter_tools(request, await build_llm_tools(" in ce
    th = _read("py", "tool_hooks.py")
    assert "tool_allowlist.is_allowed(tool_name)" in th


# ---------------- 自主轮迭代上限（破限免疫） ----------------

class _Req:
    def __init__(self, platform="", behavior=False):
        self.platform = platform
        self.behavior_trigger = behavior


def test_autonomy_limit_independent_of_unlimited():
    tool_cap.apply_setting({"systemSettings": {"maxToolIterations": 100,
                                               "toolCapUnlimited": True},
                            "diarySettings": {"maxActionRounds": 12}})
    assert tool_cap.effective_limit() == tool_cap._UNLIMITED_CAP
    assert tool_cap.effective_limit_for(_Req(platform="diary")) == 12
    assert tool_cap.effective_limit_for(_Req(behavior=True)) == 12
    assert tool_cap.effective_limit_for(_Req()) == tool_cap._UNLIMITED_CAP


def test_autonomy_default_and_clamp():
    tool_cap.apply_setting({})
    assert tool_cap.autonomy_limit == tool_cap.DEFAULT_AUTONOMY_LIMIT == 12
    tool_cap.apply_setting({"diarySettings": {"maxActionRounds": 99999}})
    assert tool_cap.autonomy_limit == 100
    tool_cap.apply_setting({"diarySettings": {"maxActionRounds": "abc"}})
    assert tool_cap.autonomy_limit == 12
    # 自主上限受全局上限二次收紧（min 语义）
    tool_cap.apply_setting({"systemSettings": {"maxToolIterations": 5},
                            "diarySettings": {"maxActionRounds": 50}})
    assert tool_cap.effective_limit_for(_Req(platform="diary")) == 5


def test_autonomy_wired_at_loop_boundaries():
    sr = _read("py", "stream_response.py")
    ce = _read("py", "complete_engine.py")
    assert "_tool_cap.effective_limit_for(request)" in sr
    assert "_tool_cap.effective_limit_for(request)" in ce


# ---------------- 行为轮上下文瘦身 ----------------

def test_autonomy_context_tail():
    mem = [
        {"role": "user", "content": "帮我起服务"},
        {"role": "assistant", "content": "好的", "backend_content": [{"x": 1}]},
        {"role": "tool", "content": "cmd ok"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "服务已启动"},
            {"type": "image_url", "image_url": {"url": "x"}}]},
        {"role": "user", "content": "   "},
        {"role": "assistant", "content": "y" * 5000},
    ]
    out = autonomy_context_tail(mem)
    assert [m["role"] for m in out] == ["user", "assistant", "assistant"]
    assert "backend_content" not in out[1]
    assert out[1]["content"] == "服务已启动"       # 多模态扁平化
    assert len(out[-1]["content"]) == 2000         # 单条截断
    assert "tool_calls" not in str(out)


def test_autonomy_context_tail_truncates_to_n():
    mem = [{"role": "user" if i % 2 else "assistant", "content": "m%d" % i}
           for i in range(80)]
    out = autonomy_context_tail(mem, tail=30)
    assert len(out) == 30 and out[-1]["content"] == "m79"


def test_behavior_round_uses_tail():
    xm = _read("py", "xmpp_client.py")
    assert "im_chain.autonomy_context_tail(self.memoryList[chat_jid])" in xm
