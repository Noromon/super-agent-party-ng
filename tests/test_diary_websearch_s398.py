# S398：可见性=可用性统一——web 搜索工具声明恒追加（enable_web_search 时
# 与 engine 解耦）+ 绑定单点化（setup 之后，以终态 tools 为唯一事实源）。
import asyncio
import os
import sys
from types import SimpleNamespace

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if "py" in sys.modules and not hasattr(sys.modules["py"], "__path__"):
    del sys.modules["py"]
os.environ.setdefault("SAP_DATA_DIR", os.path.join(os.environ.get("TEMP", "/tmp"), "sap-s398"))

import py.complete_engine as ce  # noqa: E402
import py.stream_prep as sp  # noqa: E402


def _settings(engine="tavily", when="after_thinking", crawler="mdnew", enabled=False):
    return {"webSearch": {"enabled": enabled, "engine": engine,
                          "when": when, "crawler": crawler}}


def _names(tools):
    return [t.get("function", {}).get("name") for t in tools]


def _req():
    return SimpleNamespace(messages=[])


# ---------- complete_engine._complete_web_search_setup ----------

class TestCompleteWebSearchSetup:
    def _run(self, settings, enable_web_search):
        tools = []
        asyncio.run(ce._complete_web_search_setup(
            _req(), settings, "示例查询", tools, enable_web_search))
        return tools

    def test_diary_action_appends_browser_lookup_engine_decoupled(self):
        # 日记 webSearch 动作：engine=tavily 时声明恒追加（拒绝根因修复）
        tools = self._run(_settings(engine="tavily"), enable_web_search=True)
        assert "browser_lookup" in _names(tools)
        assert "Tavily_search" in _names(tools)  # 引擎链追加不受影响

    def test_no_enable_web_search_no_append(self):
        tools = self._run(_settings(engine="tavily"), enable_web_search=False)
        assert "browser_lookup" not in _names(tools)

    def test_browser_engine_dedup(self):
        # engine=browser 时引擎链已追加，去重检查防重复
        tools = self._run(_settings(engine="browser"), enable_web_search=True)
        assert _names(tools).count("browser_lookup") == 1

    def test_web_search_enabled_also_appends(self):
        # settings 开启联网搜索 + 日记动作时同样追加（追加门槛=enable_web_search）
        tools = self._run(_settings(engine="tavily", enabled=True),
                          enable_web_search=True)
        assert "browser_lookup" in _names(tools)


# ---------- stream_prep._stream_web_search_pre ----------

class TestStreamWebSearchPre:
    def _run(self, settings, enable_web_search):
        tools = []

        async def _drain():
            async for _ in sp._stream_web_search_pre(
                    _req(), settings, "示例查询", tools, enable_web_search):
                pass
        asyncio.run(_drain())
        return tools

    def test_diary_action_appends_browser_lookup(self):
        tools = self._run(_settings(engine="tavily"), enable_web_search=True)
        assert "browser_lookup" in _names(tools)

    def test_no_enable_web_search_no_append(self):
        tools = self._run(_settings(engine="tavily"), enable_web_search=False)
        assert "browser_lookup" not in _names(tools)


# ---------- 绑定单点化（源码顺序钉） ----------

def test_bind_after_setup_single_point():
    src = open(os.path.join(_ROOT, "py", "complete_engine.py"),
               encoding="utf-8").read()
    # S398：正常路径单点绑定（helper 内，无早期过期快照）；
    # S415：behavior 零工具轮在 tools=[] 后空集重绑，共两处（第二处=零工具轮收口全拒）。
    assert src.count("_tool_allowlist.bind_from_tools(tools)") == 2
    assert "tools = []\n            _tool_allowlist.bind_from_tools(tools)" in src
    # 绑定调用 _ns_bind_final 在 _complete_web_search_setup 调用之后（终态声明为准）
    i_setup = src.find("await _complete_web_search_setup(request")
    i_call = src.find("_ns_bind_final(request, tools)", i_setup)
    assert 0 <= i_setup < i_call
    # 纪律注入同样在 helper 内、setup 调用之后触发（终态声明集）
    i_disc = src.find("_srv()._inject_tool_discipline(request, tools)",
                      src.find("def _ns_bind_final"))
    assert i_disc > 0 and "S398" in src[src.find("def _ns_bind_final"):i_disc]


def test_stream_response_defensive_rebind():
    src = open(os.path.join(_ROOT, "py", "stream_response.py"),
               encoding="utf-8").read()
    # 防御性重绑在 web 搜索预处理之后（预处理已追加声明时绑定含 browser_lookup）
    i_pre = src.find("async for _c in _stream_web_search_pre")
    i_rebind = src.find("_tool_allowlist.bind_from_tools(tools)",
                        i_pre)
    assert 0 <= i_pre < i_rebind
