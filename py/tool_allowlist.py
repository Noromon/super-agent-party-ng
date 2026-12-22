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
import re

_var = contextvars.ContextVar("tool_allowlist", default=None)


# ==================== S421 描述具名兜底净化（声明集单一权威的同源净化） ====================
# 不变量：模型可见的工具 schema description 里的「其它工具具名」必须 ⊆ 本轮声明集。
# 全声明轮逐字节零改动（保留「已声明就用真名」的清晰指引）；仅当 description 点名了
# 本轮未声明的工具时才动作：能重映射到声明集中的引擎变体（X↔X_local）就改名，否则换成
# 中性占位。外部/动态族（MCP/comfy/custom_http/HA/ChromeMCP）描述由用户/服务端自撰，跳过。

_SAN_EXTRAS = frozenset({
    "browser_lookup", "get_page_markdown", "render_page", "web_render", "markdown_new",
    "get_image_content", "view_images", "network_watch", "scroll_and_find", "collect_list",
    "query_task_progress", "create_subtask", "list_processes_tool", "kill_process_tool",
    "simple_fetch", "wait_for", "take_snapshot", "take_screenshot", "new_page",
    "navigate_page",
})
_SAN_PLACEHOLDER = "[相关工具]"
_SAN_PAT_CACHE = {}


def _san_patterns():
    pats = _SAN_PAT_CACHE.get("pats")
    if pats is None:
        from py import tool_taxonomy as _tax
        names = set()
        for _label, mem in _tax._CATEGORIES.values():
            names |= set(mem)
        names |= _SAN_EXTRAS
        # 只在「判别性」具名上动作（含下划线，外加 browser_lookup）——避开 fill/click/time
        # 等无下划线英文常用词误伤普通描述
        names = {n for n in names if "_" in n or n == "browser_lookup"}
        pats = {n: re.compile(r"(?<![A-Za-z0-9_])" + re.escape(n) + r"(?![A-Za-z0-9_])")
                for n in names}
        _SAN_PAT_CACHE["pats"] = pats
    return pats


def _san_external(name):
    return ("__" in name
            or name.startswith(("custom_http_", "comfyui_", "mcp_", "chrome_mcp", "ha_")))


def _remap_variant(name, declared):
    """未声明名 → 声明集中的引擎变体（X↔X_local）；找不到返 None。"""
    if name in declared:
        return name
    if name.endswith("_local"):
        base = name[:-6]
        if base in declared:
            return base
    elif (name + "_local") in declared:
        return name + "_local"
    return None


def _scrub_text(text, declared):
    if "_" not in text and "browser_lookup" not in text:
        return text  # 快路径：无任何判别性具名字符 → 逐字节返回原串
    pats = _san_patterns()

    def repl(m):
        n = m.group(0)
        if n in declared:
            return n
        r = _remap_variant(n, declared)
        return r if r else _SAN_PLACEHOLDER

    out = text
    for n, p in pats.items():
        if n in declared:
            continue  # 已声明名保留原样
        out = p.sub(repl, out)
    return out


def _scrub_node(node, declared):
    """递归净化 schema 内所有 description 字符串；仅在真有改动时重建该层（其余保持原对象）。"""
    if isinstance(node, dict):
        changed = False
        new = {}
        for k, v in node.items():
            if k == "description" and isinstance(v, str):
                nv = _scrub_text(v, declared)
                if nv != v:
                    changed = True
                    new[k] = nv
                else:
                    new[k] = v
            elif isinstance(v, (dict, list)):
                nv, c = _scrub_node(v, declared)
                new[k] = nv
                changed = changed or c
            else:
                new[k] = v
        return (new if changed else node), changed
    if isinstance(node, list):
        changed = False
        newl = []
        for it in node:
            if isinstance(it, (dict, list)):
                ni, c = _scrub_node(it, declared)
                newl.append(ni)
                changed = changed or c
            else:
                newl.append(it)
        return (newl if changed else node), changed
    return node, False


def scrub_descriptions(tools):
    """S421：就地净化本轮声明工具的 schema description，使其中跨工具具名 ⊆ 声明集。
    就地替换列表元素（新副本），绝不就地改共享 toolkit 原 dict。幂等；全声明轮零改动。"""
    if not tools:
        return tools
    declared = set()
    for t in tools:
        if isinstance(t, dict):
            n = t.get("function", {}).get("name", "")
            if n:
                declared.add(n)
    for i, t in enumerate(tools):
        if not isinstance(t, dict):
            continue
        func = t.get("function")
        if not isinstance(func, dict):
            continue
        nm = func.get("name", "")
        if not nm or _san_external(nm):
            continue
        new_func, changed = _scrub_node(func, declared)
        if changed:
            new_tool = dict(t)
            new_tool["function"] = new_func
            tools[i] = new_tool
    return tools


def bind_from_tools(tools):
    """按本轮最终工具声明绑定白名单。

    tools=None → 不绑定（不约束）；tools=[] → 空集（全拒）。
    绑定前先就地净化本轮工具的 schema description（S421：跨工具具名 ⊆ 声明集，
    全声明轮零改动）——本函数是声明集单一权威，发往 LLM 的即此 tools 列表，
    故在此净化保证「模型可见具名」与「执行边界」同源。
    """
    if tools is None:
        _var.set(None)
        return
    scrub_descriptions(tools)  # S421：兜底净化（就地，仅改本轮列表元素，不动共享 dict）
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
