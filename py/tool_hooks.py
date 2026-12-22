# -*- coding: utf-8 -*-
"""S301：工具钩子表构建、dispatch 与审批/计划模式预检域（自 server.py 逐字搬移）。

纯移动批：函数体逐字不变；唯一文档化改写=全局态引用改走 py.srv_ref.srv()
（async_tools/async_tools_lock/mcp_call_results/node_ext_mcp_tools/_TOOL_HOOKS/
cli_permission_mode_for——原语义即调用期读 server 模块全局，逐点等价）。
_TOOLS_HOOKS 字面量与状态字典的事实源保留在 server.py（审计解析与棘轮所在）。
logger 与 setup_logger 返回同一 "app" 对象（py/log_setup.py:34），取法逐字等价。
"""
import asyncio
import contextvars
import copy
import json
import logging
import re
import time
from typing import AsyncIterator, List

from py.agent import get_allowed_commands, is_tool_allowed_by_project_config
from py.diary_query_tool import handle_list_diary_books, handle_query_diary
from py.proxy_util import net_error_hint
from py.srv_ref import srv as _srv
from py.tool_dispatch import (_approval_payload, _is_approval_result,
                              dispatch_external_tool as _dispatch_external_tool,
                              dispatch_task_center_tool as _dispatch_task_center_tool,
                              dispatch_unknown_tool as _dispatch_unknown_tool)
from py.tool_registry import (GLOBAL_APPROVAL_TOOLS, PLAN_BLOCKED_TOOLS,
                              SHELL_EXEC_FAMILY, SENSITIVE_TOOLS)
from py.vision_tools import analyze_image, analyze_images, get_image_content, review_image, view_images
from py.desktop_shot import see_desktop  # S390: 桌面一手截图（DPI 感知物理分辨率）
from py.ws_manager import ws_manager

logger = logging.getLogger("app")  # S301：与 server.setup_logger 返回值同一对象

# S394b(V21)：子代理上下文标记。子代理=服务端自调 /v1（is_sub_agent），无 UI
# 也无 IM 对端可批复——审批哨兵若按 pending 返回会静默停摆到 max_iterations。
# chat_completions 入口置位；_approval_payload 据此显式 auto-deny 回传模型。
SUB_AGENT_CTX = contextvars.ContextVar("sap_sub_agent", default=False)


_UNEXPECTED_KW_RE = re.compile(r"unexpected keyword argument '(\w+)'")


async def execute_tool(tool_id: str, tool_name: str, args: dict, settings: dict,user_prompt: str):
    try:
        results = await dispatch_tool(tool_name, args, settings)
        if isinstance(results, AsyncIterator):
            buffer = []
            async for chunk in results:
                buffer.append(chunk)
            results = "".join(buffer)
                
        if tool_name in ["query_knowledge_base"] and type(results) == list:
            from py.know_base import rerank_knowledge_base
            if settings["KBSettings"]["is_rerank"]:
                results = await rerank_knowledge_base(user_prompt,results)
            results = json.dumps(results, ensure_ascii=False, indent=4)
        async with _srv().async_tools_lock:
            _srv().async_tools[tool_id] = {
                "status": "completed",
                "result": results,
                "name": tool_name,
                "parameters": args,
            }
    except Exception as e:
        async with _srv().async_tools_lock:
            _srv().async_tools[tool_id] = {
                "status": "error",
                "result": str(e),
                "name": tool_name,
                "parameters": args,
            }

async def call_node_extension_tool(ext_id: str, tool_name: str, tool_params: dict) -> str:
    """通过WebSocket调用Node扩展的工具（S366：registry 单播属主，无主回退广播）"""
    from py import ext_mcp_registry
    return await ext_mcp_registry.call_tool(ext_id, tool_name, tool_params,
                                            ws_manager, _srv().mcp_call_results)

def _build_tool_hooks():
    """Tool-name -> callable table (audit 09 M-3: built once on first use).

    Imports stay function-local so aliases (e.g. py.utility_tools.time) do
    not leak into module scope; only the resulting dict is published to the
    module-level _TOOL_HOOKS that dispatch_tool and audit tooling read.
    """
    from py.web_search import (
        DDGsearch, 
        searxng,
        Tavily_search,
        Bing_search,
        Google_search,
        Brave_search,
        Exa_search,
        Serper_search,
        bochaai_search,
        youcom_search,
        jina_crawler,
        Crawl4Ai_search,
        firecrawl_search,
        simple_fetch,
        markdown_new,
        make_engine_with_fallback as _fb, browser_search,
    )
    from py.know_base import query_knowledge_base
    from py.agent_tool import agent_tool_call
    from py.a2a_tool import a2a_tool_call
    from py.llm_tool import custom_llm_tool
    from py.pollinations import pollinations_image,openai_image,openai_chat_image
    from py.load_files import get_file_content
    from py.code_interpreter import e2b_code,local_run_code
    from py.custom_http import fetch_custom_http
    from py.comfyui_tool import comfyui_tool_call
    from py.utility_tools import (
        time,
        get_weather,
        get_location_coordinates,
        get_weather_by_city,
        get_wikipedia_summary_and_sections,
        get_wikipedia_section_content,
        search_arxiv_papers
    )
    from py.autoBehavior import auto_behavior

    # Docker CLI 工具（原有）
    from py.cli_tool import (
        docker_sandbox,
        list_files_tool,
        read_file_tool,
        read_file_range_tool, 
        tail_file_tool,     
        search_files_tool,
        edit_file_tool,
        edit_file_patch_tool, 
        glob_files_tool,       
        todo_write_tool, 
        list_processes_tool,
        get_process_logs_tool,
        kill_process_tool,
    docker_manage_ports_tool,
    read_skill_tool,
    # WSL 沙箱引擎（S132/A13，Windows 专属）
    shell_tool_wsl,
    get_wsl_tools_for_permission,
)

    # 新增：本地环境 CLI 工具（假设保存在 py/local_cli_tool.py）
    from py.cli_tool import (
        shell_tool_local,           # 本地 bash 执行（对应 docker_sandbox）
        list_files_tool_local,     # 本地文件列表
        read_file_tool_local,      # 本地文件读取
        read_file_range_tool_local, # <--- 新增导入
        tail_file_tool_local,       # <--- 新增导入
        search_files_tool_local,   # 本地文件搜索
        edit_file_tool_local,      # 本地文件写入
        edit_file_patch_tool_local,# 本地精确替换
        delete_file_tool_local,    # S315 本地删除（入 trash）
        glob_files_tool_local,     # 本地 glob 查找
        todo_write_tool_local,     # 本地任务管理
        ask_user_question_tool,    # S194 结构化提问（主流内被拦截挂起）
        local_net_tool,            # 本地网络工具
        read_skill_tool_local,
    )

    # S337：后台移交（handoff/清单/注销）
    from py.bg_task_tools import (
        bg_handoff_tool_local, bg_task_list_tool_local, bg_task_close_tool_local,
    )

    # S323：扩展可见性/可及性门面（S376：restart 并入 start(force)）
    from py.agent_ext_tools import (
        list_extensions_tool_local,
        start_extension_node_tool_local,
    )

    from py.cdp_tool import (
        list_pages,
        navigate_page,
        new_page,
        close_page,
        select_page,
        take_snapshot,
        wait_for,
        click,
        fill,
        hover,
        press_key,
        evaluate_script,
        take_screenshot,
        fill_form,
        drag,
        webview_cookie,  # S379：分区 Cookie 读写（开关闸）
        handle_dialog, web_render, clean_dom, remove_element, stop_loading, escape_back, reset_page_state, browser_policy_report, get_page_markdown, check_redirect, approve_navigation, scroll_and_find, network_watch, collect_list  # S255/S269: S253 曾漏注册
    )
    from py.image_saver import save_message_image              # S373：附图落盘（写族）
    from py.random_topic import get_random_topics,get_categories

    from py.task_tools import (
        create_subtask,
        query_task_progress,
        cancel_subtask,
        finish_task
    )
    
    from py.computer_use_tool import (
        mouse_move,
        mouse_click,
        mouse_double_click,
        mouse_drag,
        mouse_scroll,
        mouse_hold,
        copy_to_input_box,
        keyboard_press,
        keyboard_sequence,
        keyboard_hotkey,
        keyboard_hold,
        wait,
        screenshot
    )

    from py.mode_change import update_workspace_settings
    from py.acpx_tools import acpx_agent

    # ==================== 2. 定义工具映射表 ====================
    _srv()._TOOL_HOOKS = {
        "DDGsearch": _fb("duckduckgo", DDGsearch), "browser_lookup": browser_search, "searxng": _fb("searxng", searxng),
        "Tavily_search": _fb("tavily", Tavily_search),
        "query_knowledge_base": query_knowledge_base,
        "jina_crawler": jina_crawler,
        "Crawl4Ai_search": Crawl4Ai_search,
        "firecrawl_search": firecrawl_search,
        "simple_fetch":simple_fetch,
        "markdown_new":markdown_new,
        "agent_tool_call": agent_tool_call,
        "a2a_tool_call": a2a_tool_call,
        "custom_llm_tool": custom_llm_tool,
        "pollinations_image":pollinations_image,
        "get_file_content":get_file_content,
        "get_image_content": get_image_content,
        "secondhand_describe_image": analyze_image,
        "secondhand_review_image": review_image,
        "secondhand_describe_images": analyze_images,
        "view_images": view_images,  # S243: 一手视觉直注
        "see_desktop": see_desktop,  # S390: 桌面截图→S243 像素注入管道
        "save_message_image": save_message_image,  # S373: 附图落盘（写族，短引用 roster）
        "e2b_code": e2b_code,
        "local_run_code": local_run_code,
        "openai_image": openai_image,
        "openai_chat_image":openai_chat_image,
        "query_diary": handle_query_diary,
        "list_diary_books": handle_list_diary_books,
        "Bing_search": _fb("bing", Bing_search),
        "Google_search": _fb("google", Google_search),
        "Brave_search": _fb("brave", Brave_search),
        "Exa_search": _fb("exa", Exa_search),
        "Serper_search": _fb("serper", Serper_search),
        "bochaai_search": _fb("bochaai", bochaai_search),
        "youcom_search": _fb("youcom", youcom_search),
        "comfyui_tool_call": comfyui_tool_call,
        "time": time,
        "get_weather": get_weather,
        "get_location_coordinates": get_location_coordinates,
        "get_weather_by_city":get_weather_by_city,
        "get_wikipedia_summary_and_sections": get_wikipedia_summary_and_sections,
        "get_wikipedia_section_content": get_wikipedia_section_content,
        "search_arxiv_papers": search_arxiv_papers,
        "auto_behavior": auto_behavior,
        "list_pages": list_pages,
        "new_page": new_page,
        "close_page": close_page,
        "select_page": select_page,
        "navigate_page": navigate_page,
        "take_snapshot": take_snapshot,
        "click": click,
        "fill": fill,
        "evaluate_script": evaluate_script,
        "take_screenshot": take_screenshot,
        "hover": hover,
        "press_key": press_key,
        "wait_for": wait_for,
        "fill_form":fill_form,
        "drag": drag,
        "webview_cookie": webview_cookie,  # S379
        "handle_dialog": handle_dialog, "web_render": web_render, "clean_dom": clean_dom, "remove_element": remove_element, "stop_loading": stop_loading, "escape_back": escape_back, "reset_page_state": reset_page_state, "browser_policy_report": browser_policy_report, "get_page_markdown": get_page_markdown, "check_redirect": check_redirect, "approve_navigation": approve_navigation, "scroll_and_find": scroll_and_find, "network_watch": network_watch, "collect_list": collect_list,  # S255/S269: 补 S253 幽灵工具
        "get_random_topics":get_random_topics,
        "get_categories":get_categories,
        
        # Docker Sandbox 相关工具（原有）
        "docker_sandbox": docker_sandbox,
        "list_files_tool": list_files_tool,
        "read_file_tool": read_file_tool,
        "read_file_range_tool": read_file_range_tool, # <--- 映射新工具
        "tail_file_tool": tail_file_tool,             # <--- 映射新工具
        "search_files_tool": search_files_tool,
        "edit_file_tool": edit_file_tool,
        "edit_file_patch_tool": edit_file_patch_tool,
        "glob_files_tool": glob_files_tool,
        "todo_write_tool": todo_write_tool,
        "list_processes_tool": list_processes_tool,
        "get_process_logs_tool": get_process_logs_tool,
        "kill_process_tool": kill_process_tool,
        "docker_manage_ports_tool": docker_manage_ports_tool,
        "read_skill_tool": read_skill_tool,
        
        # 本地环境工具（新增）- 与 Docker 版本功能相同但操作本地文件系统
        "shell_tool_local": shell_tool_local,                     # 本地 bash 执行
    "shell_tool_wsl": shell_tool_wsl,                         # WSL bash 执行（S132/A13）
        "list_files_tool_local": list_files_tool_local,         # 本地文件列表
        "read_file_tool_local": read_file_tool_local,           # 本地文件读取
        "read_file_range_tool_local": read_file_range_tool_local, # <--- 映射新工具
        "tail_file_tool_local": tail_file_tool_local,             # <--- 映射新工具
        "search_files_tool_local": search_files_tool_local,     # 本地文件搜索
        "edit_file_tool_local": edit_file_tool_local,           # 本地文件写入
        "edit_file_patch_tool_local": edit_file_patch_tool_local,  # 本地精确替换
        "delete_file_tool_local": delete_file_tool_local,          # S315 本地删除（入 trash）
        "glob_files_tool_local": glob_files_tool_local,         # 本地 glob 查找
        "todo_write_tool_local": todo_write_tool_local,         # 本地任务管理
        "ask_user_question_tool": ask_user_question_tool,        # S194 提问兜底（主流在工具轮已挂起，不会走到）
        "local_net_tool": local_net_tool,                       # 本地网络工具
        "read_skill_tool_local": read_skill_tool_local,         # 本地技能读取
        "bg_handoff_tool_local": bg_handoff_tool_local,         # S337 后台移交登记
        "bg_task_list_tool_local": bg_task_list_tool_local,     # S337 移交清单
        "bg_task_close_tool_local": bg_task_close_tool_local,   # S337 移交注销
        "list_extensions_tool_local": list_extensions_tool_local,        # S323(B) 只读
        "start_extension_node_tool_local": start_extension_node_tool_local,  # S323(C) SENSITIVE；S376: +force

        # 任务中心工具（新增）
        "create_subtask": create_subtask,
        "query_task_progress": query_task_progress,
        "cancel_subtask": cancel_subtask,
        "finish_task":finish_task,

        # 鼠标键盘控制
        "mouse_move":mouse_move,
        "mouse_click":mouse_click,
        "mouse_double_click":mouse_double_click,
        "mouse_drag":mouse_drag,
        "mouse_scroll":mouse_scroll,
        "mouse_hold":mouse_hold,
        "copy_to_input_box":copy_to_input_box,
        "keyboard_press":keyboard_press,
        "keyboard_sequence":keyboard_sequence,
        "keyboard_hotkey":keyboard_hotkey,
        "keyboard_hold":keyboard_hold,
        "wait":wait,
        "screenshot":screenshot,

        "update_workspace_settings":update_workspace_settings,
        "acpx_agent":acpx_agent,
    }

def _plan_mode_block(tool_name, settings):
    """Plan-mode read-only hard block (rule 0). Returns message or None."""
    if tool_name in PLAN_BLOCKED_TOOLS:
        from py.cli_tool import normalize_permission_mode
        _engine0 = settings.get("CLISettings", {}).get("engine", "")
        if _engine0 == "local":
            _env0 = settings.get("localEnvSettings", {})
        elif _engine0 == "ds":
            _env0 = settings.get("dsSettings", {})
        elif _engine0 == "wsl":
            _env0 = settings.get("wslSettings", {})
        else:
            _env0 = settings.get("acpSettings", {})
        if normalize_permission_mode(_env0.get("permissionMode", "default")) == "plan":
            # S395(R3)：planShell=review → shell 族不硬拦，落入后续审批链路
            # （SENSITIVE 送审=每条命令进审批卡=意图审查；always 由
            # gov_gates.always_downgrade 降 once）。
            if tool_name in SHELL_EXEC_FAMILY:
                from py import gov_gates
                if gov_gates.plan_shell_mode(settings) == "review":
                    return None
            logging.getLogger("app").info(f"[Permission] plan mode blocked '{tool_name}'")
            return ("[Blocked] 你当前处于计划模式（只读），该工具本回合对你不可见、不可调用。"
                    "请把拟执行的改动写进计划正文（文件、步骤、验证方式）交给用户确认，"
                    "用只读工具继续调研；用户确认并切换模式后再执行。")

    return None

def _sensitive_approval(tool_name, tool_params, settings):
    """Human-in-the-loop approval gate for SENSITIVE_TOOLS."""
    if tool_name in SENSITIVE_TOOLS:
        
        # 获取相关配置
        cli_settings = settings.get("CLISettings", {})
        cwd = cli_settings.get("cc_path")
        # 修复：local 环境应该从 localEnvSettings 读取权限模式
        engine = cli_settings.get("engine", "")
        
        if engine == "local":
            env_settings = settings.get("localEnvSettings", {})
        elif engine == "ds":
            env_settings = settings.get("dsSettings", {})
        elif engine == "wsl":
            env_settings = settings.get("wslSettings", {})
        else:
            env_settings = settings.get("acpSettings", {})

        permission_mode = _srv().cli_permission_mode_for(settings)

        is_allowed = False

        # --- 规则 A: 全局 YOLO 模式 (Bypass Permissions) ---
        # S349: workspace-yolo 名字门同 yolo（区内全自动）；区外 fs/直读由
        # 其后独立执行的路径门拦截（grants 不注通配）。
        if permission_mode in ("yolo", "cowork", "workspace-yolo"):
            is_allowed = True
            
        # --- 规则 B: 自动批准模式 (Accept Edits) ---
        # 允许文件编辑类工具（包括全量写入、精确替换、任务管理）
        # 但依然拦截终端命令（docker/bash）
        elif permission_mode == "auto-approve":
            if tool_name in ["edit_file_tool", "edit_file_patch_tool", "todo_write_tool", "edit_file_tool_local", "edit_file_patch_tool_local", "todo_write_tool_local"]:
                is_allowed = True
            # docker/bash 等危险命令在此模式下依然默认拦截，除非在项目白名单中
        
        # --- 规则 C: 默认模式 (Default) ---
        # 默认全部拦截
        
        # --- 规则 C2: 全局白名单 (S329: 插件域与 cwd 解耦) ---
        # GLOBAL_APPROVAL_TOOLS 的 "Allow Always" 存 settings.globalAllowedTools
        # （data 目录级），换工作区不需重新授权。
        if not is_allowed and tool_name in GLOBAL_APPROVAL_TOOLS:
            if tool_name in (settings.get("globalAllowedTools") or []):
                is_allowed = True
                logging.getLogger("app").info(
                    f"[Permission] Tool '{tool_name}' allowed by global config.")

        # --- 规则 C3: one-shot 放行 (S330) ---
        # 用户刚 /y 批准过（或面板批准）且模型随即重试同一工具：消费一次性
        # grant 直接放行，不再二次送审（双弹窗事故）。
        if not is_allowed:
            try:
                from py.approval_store import grant_active
                # S350：grant 严格匹配本次批准调用的靶子（换路径/换命令重新送审）
                if grant_active(tool_name, tool_params, cwd or ""):
                    is_allowed = True
                    logging.getLogger("app").info(
                        f"[Permission] Tool '{tool_name}' allowed by one-shot grant.")
            except Exception:
                pass

        # --- 规则 C4: 能力分级时效授权 (S361 turn/session/ttl) ---
        if not is_allowed:
            from py import cap_grants
            if cap_grants.call_cap_active(tool_name, tool_params or {}, cwd or ""):
                is_allowed = True
                logging.getLogger("app").info(
                    f"[Permission] Tool '{tool_name}' allowed by cap-grant.")

        # --- 规则 D: 项目级白名单覆盖 (Project Config Override) ---
        # 如果以上规则未通过，检查 .agent/config.json
        # 如果用户之前点击过 "Allow Always"，这里会返回 True
        if not is_allowed and cwd:
            if is_tool_allowed_by_project_config(cwd, tool_name):
                is_allowed = True
                logging.getLogger("app").info(f"[Permission] Tool '{tool_name}' allowed by project config.")

        # --- 规则 D2: shell 前缀白名单 (S355, 对齐 opencode) ---
        # "总是允许"只授被批命令的子命令前缀（allowed_commands），任意命令
        # 不再全开；拆段失败/任一段未命中 → 不放行（fail-closed，照常送审）。
        if not is_allowed and cwd:
            try:
                from py import shell_prefix
                if tool_name in shell_prefix.SHELL_TOOLS:
                    _ap = get_allowed_commands(cwd, tool_name)
                    if _ap and shell_prefix.command_allowed(
                            (tool_params or {}).get("command", ""), _ap):
                        is_allowed = True
                        logging.getLogger("app").info(
                            f"[Permission] Tool '{tool_name}' allowed by command prefix.")
            except Exception:
                pass

        # --- 最终判定 ---
        if not is_allowed:
            # 返回前端特定的 JSON 结构，触发审批 UI
            logging.getLogger("app").info(f"[Permission] Blocked '{tool_name}', requesting approval.")
            return _approval_payload(tool_name, tool_params, permission_mode, cwd)

    return None

def _s393_approval(tool_name, tool_params, settings, page_url=None):
    """S393 治理闸统一实现（precheck 与 dispatch 两条路径共用；纯读零副作用）。
    命中返回审批哨兵；未命中/异常 None=放行。yolo 同族豁免=语义对齐规则 A。
    page_url(S422c)：调用方(异步)解析的活动标签实时 URL；None=回落陈旧跟踪值。"""
    try:
        from py import gov_gates
        if gov_gates.mode_bypasses(settings):
            return None
        _page = ""
        _need_page = tool_name == "evaluate_script"
        try:
            from py import gov_gates as _gg
            _need_page = _need_page or tool_name in _gg._BROWSER_TRACKED_TOOLS \
                or tool_name == "webview_cookie"
        except Exception:
            pass
        if _need_page:
            if page_url is not None:
                _page = page_url  # S422c：实时活动标签 URL（堵 JS 跳转后陈旧公网值）
            else:
                try:
                    from py.cdp_tool import s393_last_page_url
                    _page = s393_last_page_url()
                except Exception:
                    _page = ""
        _reason = gov_gates.s393_gate(tool_name, tool_params, settings, _page)
        if not _reason:
            # S395(R1)：内置注册表内、无任何权限族归属的名字 → 默认送审
            # （兜底未来新增工具漏注册；registry 未构建时跳过防幻影名刷屏）。
            # S396：default_gate 先查 grant_suppresses——已批过的工具不再
            # 重复送审，未批过仍走兜底。
            try:
                _reason = gov_gates.default_gate(
                    tool_name, set(_srv()._TOOL_HOOKS or {}),
                    tool_params, settings)
            except Exception:
                _reason = None
        if not _reason:
            return None
        gov_gates.log_gate(tool_name, _reason)
        from py.tool_dispatch import _approval_payload
        try:
            _pm = gov_gates.current_engine_mode(settings)
        except Exception:
            _pm = "default"
        return _approval_payload(tool_name, tool_params, _pm,
                                 (settings or {}).get("CLISettings", {}).get("cc_path"),
                                 reason=_reason)
    except Exception:
        return None


def _dyn_tool_approval(tool_name, tool_params, settings):
    """S394b(V12)：MCP server/扩展动态注册的工具按精确名匹配名单永不命中
    =S146 以来零审批。default/auto-approve 下送审（yolo 同族豁免，对齐规则 A）；
    一次性批复走 S330 grant、"总是允许"落项目配置规则 D——复用标准审批管道。
    dynamic_island 成员仍走 S393 ISLAND_ASK 表（只读豁免保留）。"""
    try:
        from py import gov_gates
        if gov_gates.mode_bypasses(settings):
            return None
        if gov_gates.island_ask(tool_name):
            return None  # s393_gate 已拦，避免双弹
        _origin = ""
        try:
            # S300 惯用法：`import server` 在 python server.py(__main__) 宿主下
            # 会二次执行模块体并制造 sys.modules['server'] 影子实例（settings=None），
            # 必须走 srv_ref 惰性取活实例。
            _ext = getattr(_srv(), "node_ext_mcp_tools", {}) or {}
        except Exception:
            _ext = {}
        from py import app_state as _ast
        _origin = gov_gates.dyn_origin(tool_name, _ext,
                                       getattr(_ast, "mcp_client_list", {}) or {})
        if not _origin:
            return None
        # S396：MCP 动态工具 grant 感知——已批过（一次性 grant / cap 时效
        # 授权 / allowed_tools，工具名级）不再重复送审；未批过照常弹
        # （换工具仍送审：判定键=工具名，来源无关）。
        try:
            if gov_gates.grant_suppresses(tool_name, tool_params, settings):
                return None
        except Exception:
            pass
        _reason = f"外部动态工具（{_origin}）尚未获得本机授权"
        gov_gates.log_gate(tool_name, _reason)
        from py.tool_dispatch import _approval_payload
        try:
            _pm = gov_gates.current_engine_mode(settings)
        except Exception:
            _pm = "default"
        return _approval_payload(tool_name, tool_params, _pm,
                                 (settings or {}).get("CLISettings", {}).get("cc_path"),
                                 reason=_reason)
    except Exception:
        return None


def _s394_approval(tool_name, tool_params, settings):
    """S394b：治理类新增闸（动态工具继承审批 + .party/config.json 写侧）。
    party 目标=审批规则自身——即使 edit_file 已被"总是允许"豁免也强制送审
    （V14 永久自提权链的根闸）；yolo 同族整体豁免与规则 A 语义一致。"""
    _apd = _dyn_tool_approval(tool_name, tool_params, settings)
    if _apd is not None:
        return _apd
    try:
        from py import gov_gates
        if gov_gates.mode_bypasses(settings):
            return None
        if not gov_gates.party_config_target(tool_name, tool_params, settings):
            return None
        _reason = "目标是项目审批白名单 .party/config.json（审批规则自身，写后全工作区免审面可变）"
        gov_gates.log_gate(tool_name, _reason)
        from py.tool_dispatch import _approval_payload
        try:
            _pm = gov_gates.current_engine_mode(settings)
        except Exception:
            _pm = "default"
        return _approval_payload(tool_name, tool_params, _pm,
                                 (settings or {}).get("CLISettings", {}).get("cc_path"),
                                 reason=_reason)
    except Exception:
        return None


def _external_channel_approval(tool_name, tool_params, settings):
    """S412：外部通道族（custom_http/comfyui/HA/ChromeMCP/SQL）统一治理。
    这些族既不在 default_gate 的 _TOOL_HOOKS 成员域、也不在 dyn_origin 的 ext/mcp 成员域，
    此前经 tool_dispatch.dispatch_external_tool 在全部审批闸之后直通执行=default 模式零审批。
    现由 tool_catalog 单一 resolver 判来源，命中 EXTERNAL_SOURCES 即在 default/auto-approve
    下送审（yolo 同族豁免；已批过经 grant_suppresses 免审；换工具/未批仍送审）。
    名字级授权，与 MCP/扩展动态工具模型一致（用户决策）。"""
    try:
        from py import gov_gates
        if gov_gates.mode_bypasses(settings):
            return None
        from py import tool_catalog
        spec = tool_catalog.resolve(tool_name, settings)
        if spec is None or spec.source not in tool_catalog.EXTERNAL_SOURCES:
            return None
        if gov_gates.grant_suppresses(tool_name, tool_params, settings):
            return None
        _reason = f"外部通道工具（{spec.origin}）尚未获得本机授权"
        gov_gates.log_gate(tool_name, _reason)
        from py.tool_dispatch import _approval_payload
        try:
            _pm = gov_gates.current_engine_mode(settings)
        except Exception:
            _pm = "default"
        return _approval_payload(tool_name, tool_params, _pm,
                                 (settings or {}).get("CLISettings", {}).get("cc_path"),
                                 reason=_reason)
    except Exception:
        return None


def authorize(tool_name, tool_params, settings, page_url=None):
    """S414：统一授权闸入口 = 单一授权路径（dispatch 与 precheck 共用）。
    依次过 plan 硬拦 / S393 治理 / S394 动态+party / S412 外部通道 / 敏感工具，
    命中即返第一个非 None 的审批哨兵，全过返 None。顺序与原 _dispatch_tool_impl 及
    _approval_precheck 内联五闸逐字一致（行为不变）。
    路径门（path_scope）因 dispatch 需注入 grants、precheck 只读不注入，语义分叉，
    故留两调用方各自处理，不入本函数（它非「名字级审批」而是「路径目标门 + 授权注入」）。
    page_url(S422c)：透传给 _s393_approval 作活动标签实时 origin 判定。"""
    _blk = _plan_mode_block(tool_name, settings)
    if _blk is not None:
        return _blk
    _ap = _s393_approval(tool_name, tool_params, settings, page_url)
    if _ap is not None:
        return _ap
    _ap394 = _s394_approval(tool_name, tool_params, settings)
    if _ap394 is not None:
        return _ap394
    _ap412 = _external_channel_approval(tool_name, tool_params, settings)
    if _ap412 is not None:
        return _ap412
    return _sensitive_approval(tool_name, tool_params, settings)


def _approval_precheck(tool_name, tool_params, settings, page_url=None):
    """S172：审批/路径门必须在 dispatch **之前**同步预检——asyncTools 管道曾先回
    「已启动」占位文本、把审批哨兵吞进后台结果表，导致 pending_abort 永不触发、
    Web 审批卡与 IM /y /n 全部失联（2026-10-30 事故：拦截 18 次无一次送审）。
    与 dispatch_tool 相同的只读检查；命中返回哨兵，未命中 None（不注入 grants，零副作用）。
    page_url(S422c)：调用方(异步 stream_engine)解析的活动标签实时 URL，透传 authorize。"""
    # S395：plan 硬拦与 dispatch 同闸（asyncTools 管道曾只靠声明层隐藏，
    # 幻觉名/陈旧声明可绕过——执行层同步补死）。
    # S414：单一授权路径——五闸（plan/S393/S394/S412/敏感）折叠进 authorize()，
    # 顺序逐字保持；路径门在下方单独只读检查（不注入 grants）。
    _ap = authorize(tool_name, tool_params, settings, page_url)
    if _ap is not None:
        return _ap
    try:
        from py import path_scope
        _ps = path_scope.evaluate(tool_name, tool_params or {}, settings)
        if _ps is not None and _ps.block is not None:
            return _ps.block
    except Exception:
        return None
    return None

def _pending_approval_reply_dict(ap, model):
    """S172：历史尾部=未批复审批哨兵 → 静止态提示（不再动模型，掐灭自动重放风暴）。"""
    note = (f"[等待审批] 操作 {ap.get('tool_name', '?')} 尚未获得用户批复，本轮不继续执行；"
            "请在会话审批卡批复，或在 IM 回复 /y 或 /n。")
    return {
        "id": "agentParty", "object": "chat.completion", "created": int(time.time()),
        "model": model or "super-model",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": note}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }

async def _im_approval_hangup(request, messages, results):
    """S150/S172：IM 渠道审批挂起登记（自 stream 巨函数抽出，流式/非流式共用）。"""
    try:
        from py import approval_im, approval_store
        _ap = _is_approval_result(results)
        if not (_ap and request.is_app_bot and request.platform and request.peer_id
                and approval_store.has_handlers(request.platform)):
            return
        _hit_id = ""
        for _m in reversed(messages):
            if _m.get("role") == "tool" and _is_approval_result(_m.get("content")) is not None:
                _hit_id = _m.get("tool_call_id", "")
                break
        await approval_store.create(
            platform=request.platform, peer_id=request.peer_id,
            tool_name=_ap.get("tool_name", ""), tool_params=_ap.get("tool_params"),
            tool_call_id=_hit_id, permission_mode=_ap.get("permission_mode", ""),
            cwd=_ap.get("cwd", ""),
            messages=approval_im.strip_system_messages(copy.deepcopy(messages)))
    except Exception as _ape:
        logging.getLogger("app").warning("[Approval] 挂起审批登记失败（降级为仅前端流程）: %r", _ape)

async def _invoke_tool_hook(tool_name: str, tool_call, params: dict):
    """单次 hook 调用（S212：由 dispatch 的自愈环反复调用，丢弃脏参后重试）。"""
    if tool_name in ("shell_tool_local", "docker_sandbox", "shell_tool_wsl"):
        # 异步生成器：调用即返回 AsyncIterator，无需 await
        return tool_call(**params)
    if tool_name == "acpx_agent":
        # 常规异步函数：必须 await 才能获得实际结果
        return await tool_call(**params)

    ret_out = await tool_call(**params)
    if tool_name == "auto_behavior":
        await ws_manager.broadcast_settings_update(ret_out)
        ret_out = "任务设置成功！"
    return ret_out

async def dispatch_tool(tool_name: str, tool_params: dict, settings: dict):
    """S350：薄壳——grant 放行的调用被本轮接管（dispatch 返回即已执行/已入队），
    无论正常或异常返回都收回带标记的一次性 grant（单次批准语义：宁可让
    模型对重试多弹一次卡，不让一次批复外溢到任何其它调用）。"""
    from py.approval_store import grant_consume_if_marked
    try:
        return await _dispatch_tool_impl(tool_name, tool_params, settings)
    finally:
        grant_consume_if_marked()


async def _dispatch_tool_impl(tool_name: str, tool_params: dict, settings: dict) -> str | List | AsyncIterator[str] | None :
    logging.getLogger("app").debug(f"[dispatch] {tool_name} {str(tool_params)[:500]}")

    # S345：执行层白名单硬校验——声明侧过滤可被路径遗漏（日记夺舍事故），
    # 本轮可见工具表外的调用一律不执行，拒绝文本回注模型。未绑定=不约束。
    from py import tool_allowlist
    # S404：可见性=可达性统一——以 agent 本轮之可见（绑定声明集）为调用
    # 操作唯一可达之判定：可达者必在工具列表中可见，可见者必由可达性
    # 筛出。未绑定（None）也拒绝——等效"根本没有这个工具"，即使模型虚空
    # 捏造碰撞攻击给它碰上了也直接以非法工具调用拒绝（不查 cap-grant）。
    # 扩展工具（ext/MCP）用告知信息拒绝：先查扩展注册表是否含该工具
    # （页面没开就没注册→教它自救：开页面/force=true），再查 MCP 客户端。
    _decl = tool_allowlist.current()
    if _decl is None or (tool_name not in _decl
                         and tool_allowlist._normalized(tool_name) not in _decl):
        logging.getLogger("app").warning(
            "[Allowlist] 声明集外工具调用: %s", str(tool_name)[:64])
        _deny = (f"非法工具调用：'{str(tool_name)[:64]}' 不在本次对话的工具声明中"
                 "（声明侧隐藏=根本没有这个工具）。请勿重试该工具，仅用文本回复完成任务。")
        # S376：扩展工具形态指路——模型调了未注册的 ext 工具，教它自救
        try:
            from py.agent_ext_tools import scan_extensions
            for _e in scan_extensions():
                if str(tool_name).startswith(_e["id"] + "_"):
                    _deny += ("（扩展工具未注册？页面没开就没注册——试 "
                              "start_extension_node_tool_local；改过代码加 force=true）")
                    break
        except Exception:
            pass
        try:
            from py import app_state as _ast404
            _mcp_names = set()
            for _mc in (_ast404.mcp_client_list or {}).values():
                if hasattr(_mc, '_conn') and _mc._conn:
                    _mcp_names |= set(_mc._conn.tools or {})
            if tool_name in _mcp_names:
                _deny += ("（MCP 客户端已注册该工具但不在声明集——本轮声明未含它，"
                          "先用文本说明再等用户把工具加进本轮声明）")
        except Exception:
            pass
        return _deny
    if not tool_allowlist.is_allowed(tool_name):  # S415: S404 已先拒未绑定/表外，此层刻意保留为冗余防御第二层
        logging.getLogger("app").warning(
            "[Allowlist] 拒绝表外工具调用: %s", str(tool_name)[:64])
        _deny = tool_allowlist.DENY_TEXT.format(name=str(tool_name)[:64])
        # S376：扩展工具形态指路——模型调了未注册的 ext 工具，教它自救
        try:
            from py.agent_ext_tools import scan_extensions
            for _e in scan_extensions():
                if str(tool_name).startswith(_e["id"] + "_"):
                    _deny += ("（扩展工具未注册？页面没开就没注册——试 "
                              "start_extension_node_tool_local；改过代码加 force=true）")
                    break
        except Exception:
            pass
        return _deny

    # ==================== 1. 工具映射表（首次使用时构建一次，M-3 拆分） ====================
    if not _srv()._TOOL_HOOKS:  # S301：单一事实源仍在 server 模块全局（审计字面量/棘轮所在）
        _build_tool_hooks()
    _TOOL_HOOKS = _srv()._TOOL_HOOKS
    
    # ==================== 3. 权限拦截逻辑 (Human-in-the-loop) ====================
    # 敏感/受限工具清单单一来源=py/tool_registry.py（E-1，顶部已导入）
    # 规则 0: 计划模式只读硬拦截（对全部写入/执行类工具生效，不经审批弹窗）
    # S414：单一授权路径——plan/S393/S394/S412/敏感五闸折叠进 authorize()（顺序逐字保持）。
    # 路径门（S153）在下方单独处理（需注入 grants，与 precheck 语义分叉，不入 authorize）。
    # S422c：浏览器页族按活动标签**实时** URL 判定 origin（堵 JS 跳转后陈旧公网值零审批）；
    # 仅页族多一次 getPagesInfo，异常回落 None=陈旧跟踪值。
    _page422 = None
    try:
        from py.cdp_tool import s393_needs_page, s393_live_page_url
        if s393_needs_page(tool_name):
            _page422 = await s393_live_page_url(tool_params)
    except Exception:  # noqa: BLE001
        _page422 = None
    _ap = authorize(tool_name, tool_params, settings, _page422)
    if _ap is not None:
        return _ap

    # S153: 路径门（工作区外本地路径 / 读取族任意本地路径）——独立于工具名白名单
    # （opencode external_directory 语义；哨兵复用 → 前端审批卡与 IM /y/n/a 自动生效）
    try:
        from py import path_scope
        _ps = path_scope.evaluate(tool_name, tool_params or {}, settings)
        if _ps is not None:
            if _ps.block is not None:
                # S182(T4) 日志分线：旧文案把参数错误也报成"批复等待"，制造了
                # 查无实据的审批幽灵（事故实证）。哨兵与错误分开报，
                # 且只陈述此刻真实成立的状态。
                if _ps.payload is not None:
                    logging.getLogger("app").warning(f"[PathScope] '{tool_name}' 区外路径：审批哨兵已回注模型（本轮收尾时将登记审批卡并推送会话渠道+通知中心；模型若继续则不登记）")
                else:
                    logging.getLogger("app").info(f"[PathScope] '{tool_name}' 路径参数错误，错误原文已回注模型（非审批、无批复等待）")
                return _ps.block
            if _ps.grants:
                path_scope.set_grants(_ps.grants)
    except Exception as _pse:
        logging.getLogger("app").warning("[PathScope] 路径门异常（放行）: %r", _pse)

    # ==================== 4. 单一来源路由（S413：tool_catalog 为「如何派发」唯一权威） =========
    # 此前「如何执行」由各分支隐式成员判定散落决定（名字含 custom_http_/comfyui_ 子串、
    # 独立客户端 _tools、任务名硬列表）；现统一由 catalog.resolve 判来源后显式路由。
    # external/task 的命中集合与既有执行器严格等价，零行为漂移；builtin/mcp/ext 仍走
    # 下方 _TOOL_HOOKS 与 _dispatch_unknown_tool 既有路径（其分类亦源自同一 resolver）。
    # 复刻既有 dispatch_external_tool 的 multi_tool_use. 前缀剥离（供后续 hooks/unknown 查找；
    # 此前该剥离是 dispatch_external_tool 无条件调用的副作用，现 external 仅按来源进入，需显式补回）。
    from py.tool_allowlist import _normalized as _norm413
    tool_name = _norm413(tool_name)
    from py import tool_catalog as _tc413
    _spec413 = _tc413.resolve(tool_name, settings)
    if _spec413 is not None and _spec413.source in _tc413.EXTERNAL_SOURCES:
        tool_name, handled = await _dispatch_external_tool(tool_name, tool_params, settings)
        if handled is not None:
            return handled

    # ==================== 5. 任务中心工具（catalog 判 source=task） ====================
    if _spec413 is not None and _spec413.source == _tc413.SOURCE_TASK:
        return await _dispatch_task_center_tool(tool_name, tool_params, settings)

    if tool_name not in _TOOL_HOOKS or (_spec413 is not None
                                        and _spec413.source != _tc413.SOURCE_BUILTIN):
        # S422d：命中内置执行表但 catalog 判非 builtin（外置源撞名）→ 不跑内置 hook，
        # 走 unknown 反解到对应外置执行器。保留名经 classify 早判恒为 builtin，此分支
        # 对正常内置为 no-op，仅兜底来源倒挂。
        return await _dispatch_unknown_tool(tool_name, tool_params,
                                            set(_TOOL_HOOKS), _srv().node_ext_mcp_tools,
                                            call_node_extension_tool, settings)
        
    tool_call = _TOOL_HOOKS[tool_name]
    params = dict(tool_params or {})
    # S212：模型串味多传未声明参数（日志实证：CDP 的 script_code
    # 灌进 read_file_range）时静默丢弃重试，缺参返回结构化可自纠错误，
    # 不再把裸 Python TypeError 甩给模型。审批/路径门在环外只过一次。
    for _attempt in range(4):
        try:
            return await _invoke_tool_hook(tool_name, tool_call, params)
        except TypeError as e:
            _msg = str(e)
            m = _UNEXPECTED_KW_RE.search(_msg)
            if m and m.group(1) in params and _attempt < 3:
                params.pop(m.group(1))
                logger.warning(f"[dispatch] {tool_name} 忽略未声明多余参数 '{m.group(1)}'（模型多传）后重试")
                continue
            if "required" in _msg and "argument" in _msg:
                logger.error(f"Error calling tool {tool_name}: {e}")
                return (f"[Error] Invalid arguments for {tool_name}: {e}. "
                        "Supply all required arguments per the tool schema and retry.")
            logger.error(f"Error calling tool {tool_name}: {e}")
            return f"Error calling tool {tool_name}: {e}{net_error_hint(e)}"
        except Exception as e:
            logger.error(f"Error calling tool {tool_name}: {e}")
            return f"Error calling tool {tool_name}: {e}{net_error_hint(e)}"
