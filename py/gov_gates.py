# -*- coding: utf-8 -*-
"""S393 治理闸（gov_gates）：default/auto-approve 下的零审批治理面。

跑图会话实锤三条自由路径：
  1) update_workspace_settings 把 local 权限模式放松到 yolo（[ModeAudit]
     default->yolo，全程零审批）——该工具本是"用户对话遥控设置面板"，
     权限模型强化后从未接审批闸，模型可自提权；
  2) evaluate_script 在已登录私网 WebUI 页面自由执行 JS，页面上下文里
     fetch('/sdapi/v1/txt2img')=绕过 skill 抽象的万能钥匙；
  3) 灵动岛状态/隐私工具（番茄钟自启、剪贴板枚举/写入）零确认。

本模块只做纯判定；送审由 tool_hooks._approval_precheck 复用既有
S150/S172 审批哨兵（批准=直执行）。yolo/cowork/workspace-yolo 下
三闸整体豁免——用户已授权全自动，语义与 _sensitive_approval 规则 A 对齐。
"""

import ipaddress
import logging
import re
import socket
from functools import lru_cache
from urllib.parse import urlsplit

# 严格度序：数值大=更严格。放松=新值严格度低于当前值（收紧/同值直放）。
MODE_RANK = {"plan": 4, "default": 3, "auto-approve": 2,
             "workspace-yolo": 1, "yolo": 0, "cowork": 0}
BYPASS_MODES = ("yolo", "cowork", "workspace-yolo")

# update_workspace_settings 参数 → settings 内对应角色 dict 键
_MODE_ARG_KEYS = (("local_permission_mode", "localEnvSettings"),
                  ("ds_permission_mode", "dsSettings"),
                  ("acp_permission_mode", "acpSettings"),
                  ("wsl_permission_mode", "wslSettings"))

_ENGINE_ENV = {"local": "localEnvSettings", "ds": "dsSettings",
               "wsl": "wslSettings", "acp": "acpSettings"}

# 灵动岛需审批成员（状态改动+隐私）；只读展示类（get_time/weather_*/
# music_get_info/task_list|progress/calendar_*/pomodoro_status/history/
# translate）豁免。S394b：补 task 写删族（V23——待办/日历写删曾零审批）。
ISLAND_ASK = frozenset({
    "island_clipboard_list", "island_clipboard_get", "island_clipboard_write",
    "island_clipboard_clear",
    "island_pomodoro_start", "island_pomodoro_pause", "island_pomodoro_stop",
    "island_music_play", "island_music_pause", "island_music_next",
    "island_music_prev", "island_music_set_volume",
    "island_weather_set_city",
    "island_task_create", "island_task_complete", "island_task_delete",
})

_URL_HOST_RE = re.compile(r"https?://([^/\s'\"\\?#]+)", re.I)


def _rank(mode):
    return MODE_RANK.get(str(mode or "").strip().lower(), MODE_RANK["default"])


def current_engine_mode(settings):
    """当前引擎生效的权限模式（与 _sensitive_approval 同解析路径，纯读）。"""
    cli = (settings or {}).get("CLISettings", {}) or {}
    env = (settings or {}).get(_ENGINE_ENV.get(cli.get("engine", ""), "localEnvSettings"), {}) or {}
    return str(env.get("permissionMode") or "default").strip().lower()


def mode_bypasses(settings):
    """yolo 等同族：S393 三闸整体豁免（用户已授权全自动）。"""
    return current_engine_mode(settings) in BYPASS_MODES


def loosens_mode(tool_params, settings):
    """update_workspace_settings：返回放松方向描述列表（空=不放松）。"""
    out = []
    for arg, skey in _MODE_ARG_KEYS:
        new = (tool_params or {}).get(arg)
        if not new or str(new).strip().lower() not in MODE_RANK:
            continue
        cur = ((settings or {}).get(skey) or {}).get("permissionMode")
        if _rank(new) < _rank(cur):
            out.append(f"{skey}: {cur or 'default'} -> {new}")
    return out


def pivot_changes(tool_params, settings):
    """S394b(V5)：engine 切换 / CLI 总开关变更=提权跳板，一律送审。

    各引擎角色（localEnvSettings/dsSettings/acpSettings/wslSettings）的
    permissionMode 相互独立——只要任一角色曾配 yolo，切过去后规则 A 下
    shell 族彻底零审批；cli_enabled 关闭态同理改变执行/审批解析路径。
    返回 reason 片段列表（空=无变更或与当前值相同）。"""
    out = []
    cli = (settings or {}).get("CLISettings", {}) or {}
    eng = str((tool_params or {}).get("engine") or "").strip().lower()
    if eng in _ENGINE_ENV:
        cur = str(cli.get("engine") or "local").strip().lower()
        if eng != cur:
            tgt_mode = ((settings or {}).get(_ENGINE_ENV[eng]) or {}).get("permissionMode") or "default"
            out.append(f"引擎切换 {cur} -> {eng}（目标档 permissionMode={tgt_mode}）")
    if "cli_enabled" in (tool_params or {}):
        cur_on = bool(cli.get("enabled"))
        new_on = bool((tool_params or {}).get("cli_enabled"))
        if new_on != cur_on:
            out.append(f"CLI 引擎总开关 {cur_on} -> {new_on}")
    return out


_PARTY_WRITE_TOOLS = ("edit_file_tool_local", "edit_file_patch_tool_local",
                      "delete_file_tool_local")


def party_config_target(tool_name, tool_params, settings):
    """S394b(V14)：写/删目标解析到 <cwd>/.party/config.json=审批规则自身
    （allowed_tools/allowed_dirs/allowed_commands 三表）——edit_file 吃过一次
    "总是允许"后模型可重写三表=重启存活的全零审批接管。返回命中路径（未命中
    ""）。命中=无论该工具是否已被豁免，一律送审且 always 降 once。"""
    if tool_name not in _PARTY_WRITE_TOOLS:
        return ""
    raw = str((tool_params or {}).get("path") or "")
    if ".party" not in raw:
        return ""  # 快路径：无字样必不命中（相对/绝对皆然）
    import os
    cwd = str(((settings or {}).get("CLISettings") or {}).get("cc_path") or "")
    if not cwd:
        return ""
    try:
        p = raw if os.path.isabs(raw) else os.path.join(cwd, raw)
        resolved = os.path.normpath(os.path.realpath(p))
        base = os.path.normpath(os.path.realpath(os.path.join(cwd, ".party", "config.json")))
    except Exception:
        return ""
    return resolved if resolved == base else ""


def dyn_origin(name, ext_tools, mcp_clients):
    """S394b(V12)：判定工具名是否来自外部动态注册表，返回来源串（空=静态）。

    ext_tools={ext_id:[tool_meta]}：公告名 {ext_id}_{tool} 与裸名双形态；
    dynamic_island 除外（S393 ISLAND_ASK 表式管理，读-only 豁免是其设计）。
    mcp_clients=app_state.mcp_client_list：stdio/http MCP server 工具。"""
    name = str(name or "")
    if not name:
        return ""
    try:
        from py.ext_tool_naming import announce_name
    except Exception:
        announce_name = None
    for ext_id, tools in list((ext_tools or {}).items()):
        if str(ext_id) == "dynamic_island":
            continue
        for t in tools or []:
            tn = t.get("name") if isinstance(t, dict) else None
            if not tn:
                continue
            if tn == name or (announce_name and announce_name(ext_id, tn) == name):
                return f"ext:{ext_id}"
    # S422d：消歧义公告名 mcp__<tag>__X 反解回 mcp:server（动态工具审批判源，
    # 与 tool_catalog.classify_source 同口径；否则消歧后的外置工具会绕过动态审批）
    if name.startswith("mcp__"):
        try:
            from py.tool_name_ns import mcp_resolve_original, reserved_builtin_names
            from py.srv_ref import srv as _srv422
            _r422 = mcp_resolve_original(mcp_clients, name,
                                         reserved_builtin_names(_srv422()._TOOL_HOOKS))
            if _r422:
                return f"mcp:{_r422[0]}"
        except Exception:
            pass
    for sn, mc in list((mcp_clients or {}).items()):
        try:
            conn = getattr(mc, "_conn", None)
            tools_map = getattr(conn, "tools", None) or {}
            if name in (tools_map.keys() if isinstance(tools_map, dict) else tools_map):
                return f"mcp:{sn}"
        except Exception:
            continue
    return ""


def island_ask(tool_name):
    """MCP 动态注册带 dynamic_island_ 前缀；剥前缀后查表。"""
    base = str(tool_name or "")
    if base.startswith("dynamic_island_"):
        base = base[len("dynamic_island_"):]
    return base in ISLAND_ASK


@lru_cache(maxsize=256)
def _resolve_private(host):
    try:
        return ipaddress.ip_address(socket.gethostbyname(host)).is_private
    except Exception:
        return False  # 解析失败按公网（避免 precheck 误拦/拖慢正常浏览）


def _inet_aton_v4(host):
    """S422b：把非规范 IPv4（纯十进制 2130706433、八进制 0177.0.0.1、十六进制
    0x7f.0.0.1、缩写 127.1 等 Chromium/inet_aton 可识别形态）归一为点分十进制，
    否则 ipaddress/DNS 会漏判成公网。返回点分 IP 字符串；非此类返回 None。"""
    s = str(host or "").strip()
    if not s:
        return None
    parts = s.split(".")
    if not 1 <= len(parts) <= 4 or any(p == "" for p in parts):
        return None
    vals = []
    for p in parts:
        p = p.strip()
        low = p.lower()
        try:
            if low.startswith("0x"):
                v = int(p, 16)
            elif low.startswith("0b"):
                v = int(p, 2)
            elif len(p) > 1 and p[0] == "0":
                v = int(p, 8)   # inet_aton：前导 0 = 八进制（int(p,0) 在 py3 拒绝 0177）
            else:
                v = int(p, 10)
        except ValueError:
            return None
        if v < 0:
            return None
        vals.append(v)
    n = len(vals)
    try:
        if n == 1:
            if vals[0] >= 2 ** 32:
                return None
            total = vals[0]
        elif n == 2:
            if vals[0] >= 2 ** 8 or vals[1] >= 2 ** 24:
                return None
            total = (vals[0] << 24) | vals[1]
        elif n == 3:
            if vals[0] >= 2 ** 8 or vals[1] >= 2 ** 8 or vals[2] >= 2 ** 16:
                return None
            total = (vals[0] << 24) | (vals[1] << 16) | vals[2]
        else:
            if any(v >= 2 ** 8 for v in vals):
                return None
            total = (vals[0] << 24) | (vals[1] << 16) | (vals[2] << 8) | vals[3]
        return str(ipaddress.IPv4Address(total))
    except Exception:
        return None


def host_is_private(host):
    """host/IP 是否内网·本机·链路本地·保留址（S406 fail-closed 加固）。
    覆盖：带括号 IPv6 [::1]/[::1]:8080、裸 IPv6（::1/fe80::1/fc00::）、
    zone-id（%eth0）、IPv4/host:port、169.254 元数据段、未指定址。
    DNS 解析失败仍按公网（避免拖慢/误拦正常浏览），但字面量私网一律识别。"""
    host = str(host or "").split("@")[-1].strip().lower()
    if not host:
        return False
    if host.startswith("["):
        host = host[1:].split("]", 1)[0].split("%", 1)[0]  # [v6]:port / [v6%zone]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]  # host:port / ipv4:port
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain"):
        return True
    if host.endswith(".local") or host.endswith(".lan") or host == socket.gethostname().lower():
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        norm = _inet_aton_v4(host)  # S422b：十进制/八进制/十六进制/缩写 IPv4 归一
        if norm is not None:
            try:
                ip = ipaddress.ip_address(norm)
            except ValueError:
                return _resolve_private(host)
        else:
            return _resolve_private(host)
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_unspecified)


def script_hits_private(script_code):
    return any(host_is_private(h) for h in _URL_HOST_RE.findall(script_code or ""))


def _url_host(url):
    """提取 URL 主机(含端口，去 scheme 与 userinfo)：覆盖任意 scheme（http/ws/wss/
    gopher…）与协议相对 //host；供 host_is_private 判定。解析不出主机返回 ""。
    S422b：旧实现仅 https?://，使 ws://、//169.254.169.254、file:// 等绕过私网判定。"""
    s = str(url or "").strip()
    if not s:
        return ""
    if s.startswith("//"):
        s = "http:" + s  # 让 urlsplit 认这是 authority 而非 path
    try:
        netloc = urlsplit(s).netloc
    except Exception:
        return ""
    return netloc.rsplit("@", 1)[-1]  # 去 userinfo，留 host[:port]


def _origin_bearing(target):
    """是否携带 scheme 或 authority（:// 或 // 开头）——用于 fail-closed 判定。"""
    s = str(target or "").strip()
    return "://" in s or s.startswith("//")


def _browser_param_host(target):
    """浏览器 URL 参数靶 host：origin-bearing 走 _url_host（任意 scheme///host）；
    裸 host[:port]/path 形态补 http:// 再解析。空返回 ""。"""
    t = str(target or "").strip()
    if not t:
        return ""
    if not _origin_bearing(t):
        t = "http://" + t
    return _url_host(t)


def evaluate_gate(script_code, page_url):
    """R2（后者方案）：仅当目标涉本机/私网时送审——页面 origin 私网，
    或脚本字面量含私网 URL（相对 fetch 随 origin 判定）。"""
    h = _url_host(page_url)
    if h and host_is_private(h):
        return True
    return script_hits_private(script_code)


# S394b(V15)：浏览器工具族的私网 origin 闸（S393 只收口 evaluate_script 字面量，
# 私网 origin 的导航/表单/点击/快照/网络监听/cookie 整族曾零审批）。
# URL 参数族=目标直接判定；操作族=最近跟踪导航 URL 近似（过拦方向，见 cdp_tool 注释）。
_BROWSER_URL_PARAM_TOOLS = {"navigate_page": "url", "new_page": "url",
                            "web_render": "original_url"}
_BROWSER_TRACKED_TOOLS = frozenset({
    "fill_form", "click", "take_snapshot", "network_watch",
    # S407(V15 补全)：读页/操作页全族一律按跟踪页 origin 判定——原仅拦少数工具，
    # 用 get_page_markdown/take_screenshot/collect_list 替代被拦的 take_snapshot
    # 即可零审批白嫖私网页内容。仅当跟踪页为私网才触发（公网页 browser_gate=False
    # 照常放行，无额外打扰）。URL 参数族走 _BROWSER_URL_PARAM_TOOLS，evaluate_script 走 evaluate_gate。
    "get_page_markdown", "take_screenshot", "scroll_and_find", "collect_list",
    "press_key", "remove_element", "clean_dom", "check_redirect",
    "fill", "hover", "drag", "handle_dialog", "wait_for",
})


def browser_gate(tool_name, tool_params, page_url):
    """命中返回 True：URL 参数目标私网，或操作族所在跟踪页 origin 私网。"""
    tp = tool_params or {}
    key = _BROWSER_URL_PARAM_TOOLS.get(tool_name)
    if key:
        target = str(tp.get(key) or "")
        if not target:
            return False
        h = _browser_param_host(target)
        if h and host_is_private(h):
            return True
        # S422b fail-closed：带 scheme/authority 却解析不出可判定主机（file://、
        # 畸形 //x 等）一律送审，避免旧「盲补 http://」把 ws///file 形态洗成公网绕过。
        if not h and _origin_bearing(target):
            return True
        return False
    if tool_name == "webview_cookie":
        # 任意分区 cookie 读写：目标 url 或跟踪页任一私网即拦
        if _url_host(tp.get("url") or "") and host_is_private(_url_host(tp.get("url") or "")):
            return True
        return bool(_url_host(page_url) and host_is_private(_url_host(page_url)))
    if tool_name in _BROWSER_TRACKED_TOOLS:
        return bool(_url_host(page_url) and host_is_private(_url_host(page_url)))
    return False


# ---------------------------------------------------------------------------
# S396：host 授权——批过的 (工具, host) 会话内不再重复送审（只放行该 host，
# 换 host 仍送审）。执行侧 approval_exec 在批复执行时登记；判定侧
# s393_gate 命中私网时先查授权。内存态，进程重启失效（与 cap_grants 同
# 档位语义；不落盘=不改变 allowed_tools 的永久语义）。
_HOST_GRANTS = set()  # (tool_name, host)


def _norm_host(host):
    """host 规范形：去空白+小写（保留 :port——不同端口=不同服务，fail-closed）。"""
    return str(host or "").strip().lower()


def record_host_grant(tool_name, host):
    """批复登记：(tool, host) 会话内免审。host 空则无登记（fail-closed）。"""
    h = _norm_host(host)
    if not h:
        return
    _HOST_GRANTS.add((str(tool_name), h))


def host_grant_active(tool_name, host):
    """查 (tool, host) 是否已批（纯读，异常一律 False=照常送审）。"""
    try:
        h = _norm_host(host)
        return bool(h) and (str(tool_name), h) in _HOST_GRANTS
    except Exception:
        return False


def browser_target_host(tool_name, tool_params, page_url=""):
    """浏览器族本次调用的靶 host：URL 参数族取参数 URL 的 host（裸 host
    补 http:// 与 browser_gate 同口径）；webview_cookie 取 url 参数否则
    跟踪页；操作族取跟踪页（page_url）。无 URL 返回 ""。"""
    try:
        tp = tool_params or {}
        key = _BROWSER_URL_PARAM_TOOLS.get(tool_name)
        if key:
            return _browser_param_host(tp.get(key))  # 与 browser_gate 同口径（含 original_url）
        if tool_name == "webview_cookie":
            return _url_host(tp.get("url") or "") or _url_host(page_url)
        if tool_name in _BROWSER_TRACKED_TOOLS:
            return _url_host(page_url)
    except Exception:
        pass
    return ""


def s393_gate(tool_name, tool_params, settings, page_url=""):
    """命中返回 reason 字符串；未命中 None。三闸唯一入口（precheck 用）。"""
    tp = tool_params or {}
    if tool_name == "update_workspace_settings":
        d = loosens_mode(tp, settings)
        if d:
            return "模型请求放松权限模式：" + "; ".join(d)
        # S394b(V5)：引擎/总开关变更不属"放松"轴，但同为治理面——一律送审
        d2 = pivot_changes(tp, settings)
        if d2:
            return "模型请求变更执行治理面：" + "; ".join(d2)
        return None
    if tool_name == "evaluate_script":
        if evaluate_gate(tp.get("script_code", ""), page_url):
            return "页面脚本指向本机/私网（登录态浏览器=任意本机 API）"
        return None
    # S394b(V15)：浏览器 DOM/网络/cookie 族私网 origin 送审
    if tool_name in _BROWSER_URL_PARAM_TOOLS or tool_name in _BROWSER_TRACKED_TOOLS \
            or tool_name == "webview_cookie":
        if browser_gate(tool_name, tp, page_url):
            # 私网/内网目标（V15）：默认送审。仅"双免审开关"同时开启才放行——
            # 开关1 alwaysAllowWebTools（默认开=公网免审；公网本就不触 V15）+
            # 开关2 alwaysAllowWebToolsPrivate（默认关，开关1 开时才生效=内网亦免审）。
            # 缺任一 → 内网仍送审。这是 SD WebUI「把登录态浏览器当本机免鉴权 API
            # 代理」事故的收口：S401 单开关默认放行内网过宽，S406 拆分修正。
            _ws = (settings or {}).get("webSearch") or {}
            if _ws.get("alwaysAllowWebTools", True) and _ws.get("alwaysAllowWebToolsPrivate", False):
                return None
            # S396：该 host 已批 → 不重复弹（host 授权，会话内有效，换 host 仍送审）
            if host_grant_active(tool_name, browser_target_host(tool_name, tp, page_url)):
                return None
            return "浏览器工具目标/所在页为本机-私网 origin（登录态内网读写面）"
        return None  # 公网目标：V15 不拦（开关1 语义=公网免审，本就是默认）
    if island_ask(tool_name):
        return "灵动岛状态/隐私工具（防自启番茄钟/翻剪贴板类事故）"
    return None


# ---------------------------------------------------------------------------
# S395(R1)：默认送审兜底——「未注册权限族=一律送审，由用户做最终决断」。
# 历史静态名单（E-1 过渡期产物）没有默认档：未来新增内置工具若没进
# SENSITIVE/PLAN_BLOCKED/审批族/权限域=零控制直通（2026-12 事故复盘的
# 结构性根因）。本兜底与 tests/test_governance_default_s395.py 的注册棘轮
# 配套：新工具当天不分类则 pytest 红；漏网运行到这里则一律弹审。
# DEFAULT_REVIEW_EXEMPT = 2026-12-19 审计快照（S395）：当前 default 模式下
# 合法零审批的内置工具全集（按域注释）。新增豁免必须带 SXXX 注。
DEFAULT_REVIEW_EXEMPT = frozenset({
    # 联网搜索/抓取（web_search 域只读）
    "DDGsearch", "Tavily_search", "Bing_search", "Google_search",
    "Brave_search", "Exa_search", "Serper_search", "bochaai_search",
    "youcom_search", "searxng", "Crawl4Ai_search", "jina_crawler",
    "firecrawl_search", "simple_fetch", "markdown_new", "browser_lookup",
    # 页面处理/观察族（cdp 页级；OS 级鼠标键盘已在 SENSITIVE；私网 origin
    # 面=S394b browser_gate 职责，本快照不扩面——缺口记 checkpoint 另案）
    "clean_dom", "check_redirect", "collect_list", "get_page_markdown",
    "drag", "fill", "hover", "press_key", "escape_back", "handle_dialog",
    "select_page", "close_page", "list_pages", "wait", "wait_for",
    "stop_loading", "reset_page_state", "remove_element",
    "screenshot", "take_screenshot", "approve_navigation",
    "browser_policy_report", "scroll_and_find",
    # 出站 API 族（端点=设置页配置；私网目标已 S394b SSRF 收敛）
    "a2a_tool_call", "comfyui_tool_call", "pollinations_image",
    "openai_image", "openai_chat_image",
    # 会话协作/任务簿（仅会话内状态）
    "ask_user_question_tool", "bg_handoff_tool_local",
    "bg_task_close_tool_local", "bg_task_list_tool_local", "cancel_subtask",
    "finish_task", "query_task_progress", "todo_write_tool",
    "todo_write_tool_local",
    # 日记/资讯只读
    "list_diary_books", "query_diary", "list_extensions_tool_local",
    "time", "get_weather", "get_weather_by_city",
    "get_location_coordinates", "get_wikipedia_summary_and_sections",
    "get_wikipedia_section_content", "search_arxiv_papers",
    "get_categories", "get_random_topics", "query_knowledge_base",
})


def plan_shell_mode(settings):
    """S395(R3)：plan 模式 shell 族策略。"block"=现状硬拦+隐藏（缺省），
    "review"=可见+每次送审（意图审查，命令内容进审批卡）。"""
    return ((settings or {}).get("CLISettings") or {}).get("planShell") or "block"


def _registered_covered(name):
    """S395：名字已有治理/权限域裁决（default_gate 的放行侧枚举）。"""
    from py.tool_registry import SENSITIVE_TOOLS, PLAN_BLOCKED_TOOLS
    from py.tool_taxonomy import perm_cap
    if name in SENSITIVE_TOOLS or name in PLAN_BLOCKED_TOOLS:
        return True
    if island_ask(name):
        return True
    if name in _BROWSER_URL_PARAM_TOOLS or name in _BROWSER_TRACKED_TOOLS:
        return True
    if name in ("webview_cookie", "evaluate_script", "update_workspace_settings"):
        return True
    return bool(perm_cap(name))


def grant_suppresses(tool_name, tool_params, settings):
    """S396：判定侧统一 grant 查询——已批过的工具不再重复送审。
    工具名级三查任一命中即 True：① 一次性/turn grant
    （approval_store.grant_active，S350 严格参数匹配）；② cap 时效授权
    （cap_grants.call_cap_active，turn/session/ttl）；③ 项目白名单
    （agent.is_tool_allowed_by_project_config，allowed_tools，规则 D 同源）。
    纯读；异常一律 False（送审兜底不变）。"""
    try:
        cwd = str(((settings or {}).get("CLISettings") or {}).get("cc_path") or "")
        try:
            from py.approval_store import grant_active
            if grant_active(tool_name, tool_params, cwd):
                return True
        except Exception:
            pass
        try:
            from py import cap_grants
            if cap_grants.call_cap_active(tool_name, tool_params or {}, cwd):
                return True
        except Exception:
            pass
        if cwd:
            try:
                from py.agent import is_tool_allowed_by_project_config
                if is_tool_allowed_by_project_config(cwd, tool_name):
                    return True
            except Exception:
                pass
    except Exception:
        pass
    return False


def default_gate(tool_name, registry, tool_params=None, settings=None):
    """S395(R1)/S396 兜底判定：registry（内置钩子表键集）内的名字若既无治理域
    也不在豁免基线 → 一律送审理由；其余 None=交既有链路。registry 未
    构建（空）时跳过——未知名字本就过不了 dispatch 查表，防幻影名审批刷屏。
    S396：先查 grant_suppresses——已批过的工具（一次性/时效/allowed_tools）
    不再重复送审；未批过则走原兜底（未注册权限族=一律送审）。"""
    try:
        if not registry or tool_name not in registry:
            return None
        if settings is not None and grant_suppresses(tool_name, tool_params, settings):
            return None
        if tool_name in DEFAULT_REVIEW_EXEMPT:
            return None
        if _registered_covered(tool_name):
            return None
        return "S395：该工具未注册进任何权限控制族，默认送审由你决断"
    except Exception:
        return None


def always_downgrade(tool_name, tool_params, settings):
    """S393：治理类审批只许一次性——always 降 once（不落盘永久豁免）。"""
    # S394b(V14)：审批规则写侧（.party/config.json）永远只许一次性
    if party_config_target(tool_name, tool_params, settings):
        return True
    # S395(R3)：plan+review 下 shell 族批复只许一次性（逐命令意图审查本质）
    try:
        from py.tool_registry import SHELL_EXEC_FAMILY
        if tool_name in SHELL_EXEC_FAMILY and plan_shell_mode(settings) == "review" \
                and current_engine_mode(settings) == "plan":
            return True
    except Exception:
        pass
    if tool_name == "update_workspace_settings":
        # S394b：engine/cli_enabled 同族（治理面不允许"总是允许"）
        return (any(k in (tool_params or {}) for k, _ in _MODE_ARG_KEYS)
                or "engine" in (tool_params or {}) or "cli_enabled" in (tool_params or {}))
    if tool_name == "evaluate_script":
        return True
    return island_ask(tool_name)


def log_gate(tool_name, reason):
    logging.getLogger("app").info(f"[Permission] S393 gate '{tool_name}': {reason}")
