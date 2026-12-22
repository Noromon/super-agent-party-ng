# -*- coding: utf-8 -*-
"""S345: 执行层工具白名单硬校验（夺舍事故的执行侧防线）。

事故：日记平台请求经非流式 CE 路径执行，该路径
未应用 enable_tools 过滤，模型拿到全量工具声明；日记提示词的"禁止调用工具"
仅是软约束，模型被长期记忆里的任务素材带偏后连发 shell/edit/浏览器工具，
dispatch 照单全收——低权限轮实际执行了写文件、起服务等特权操作。

设计：
- 请求任务上下文绑定「本轮可见工具名集」（contextvar，与 approval_store
  的 IM 上下文同法），由流式/非流式引擎在工具表终态处 bind_from_tools()；
- dispatch_tool 执行前查表：表外工具名不执行，返回拒绝文本回注模型；
- 未绑定（None）= 不约束——兼容未迁移入口，行为回退旧状；
- 空集 = 全拒（"无工具"轮的真语义，S73 声明侧语义的执行侧收口）。
"""
import contextvars

_var = contextvars.ContextVar("tool_allowlist", default=None)


def bind_from_tools(tools):
    """按本轮最终工具声明绑定白名单。

    tools=None → 不绑定（不约束）；tools=[] → 空集（全拒）。
    """
    if tools is None:
        _var.set(None)
        return
    names = set()
    for t in tools:
        try:
            n = t.get("function", {}).get("name", "")
        except AttributeError:
            continue
        if n:
            names.add(n)
    _var.set(frozenset(names))


def current():
    return _var.get()


def available(*names):
    """S419 提示词清洗：返回 names 中本轮真正声明(绑定集内)者；current()=None(未绑定=不确定)
    返回空集。与 is_allowed 的「未绑定=放行」相反——运行时提示宁缺不致幻影名，未绑定一律不可用。"""
    allow = _var.get()
    if allow is None:
        return frozenset()
    return frozenset(n for n in names if (n in allow or _normalized(n) in allow))


def is_declared(name):
    """S419：该工具本轮是否真声明。未绑定=False（不确定即不点名，杜绝可见性泄漏）。"""
    return bool(available(name))


def pick(*names):
    """S419：返回 names 中第一个本轮已声明者，否则 None——用于按引擎挑正确工具名
    （如 read_file_range_tool_local vs docker 的 read_file_range_tool）。"""
    for n in names:
        if is_declared(n):
            return n
    return None


def snapshot_into_entry(entry):
    """S416 Phase3：把本轮绑定的声明集快照进生成流 entry（_active_streams[stream_id]）。

    批复执行通道在独立任务上下文运行、contextvar 不回流，故经 stream_id 取回此快照
    并强制——把第二执行通道回灌到声明集单一权威。current()=None（生成轮未绑定=无约束）
    不写；entry 非 dict 静默跳过（快照缺失=执行端向后兼容，不额外约束）。
    """
    if not isinstance(entry, dict):
        return
    cur = _var.get()
    if cur is not None:
        entry["_decl_exec"] = cur


def _normalized(name):
    n = str(name or "")
    if "multi_tool_use." in n:
        n = n.replace("multi_tool_use.", "")
    return n


def is_allowed(name):
    """表内=放行。未绑定=放行（兜底回退）。前缀别名两侧都比对。"""
    allow = _var.get()
    if allow is None:
        return True
    n = _normalized(name)
    return name in allow or n in allow


DENY_TEXT = ("[Tool Not Enabled] '{name}' 未在当前上下文的工具表中启用"
             "（本轮为受限工具白名单/无工具轮）。请勿重试该工具，"
             "仅用文本回复完成任务。")
