# -*- coding: utf-8 -*-
"""S304：IM 批复执行通道（execute_approved_tool）——自 server.py 逐字搬移。

纯移动批；文档化改写仅 _srv() 懒访问：_active_streams（server 全局流表）、
_approval_exec_dedup（S185 幂等状态机及其锁/集合留 server 事实源）。
S356b：本模块内的 _TOOL_HOOKS 副本表已删，执行直读 _srv()._TOOL_HOOKS
单一事实源；parity 测试随之收敛为单表钉。
"""
import logging

from py.agent import add_commands_to_project_config, add_tool_to_project_config
from py.get_setting import load_settings, save_settings
from py.srv_ref import srv as _srv
from py.tool_registry import GLOBAL_APPROVAL_TOOLS


async def record_always_allow(tool_name, settings, cwd, save_fn, tool_params=None):
    """S329: "总是允许"落库路由——插件域工具(GLOBAL_APPROVAL_TOOLS)写全局层
    settings.globalAllowedTools，与工作区(cwd)无关；系统高危类照旧写 cwd
    项目配置(.party/config.json)。返回 (ok, err_msg)。

    S355: shell 三件套改记**子命令前缀**(allowed_commands)而非整工具名——
    对齐 opencode，批一次 git 不开全部 shell。命令不可解析则回退整工具
    落库（旧语义，保证批复总能生效）；路径门(S153)始终独立生效。"""
    if tool_name in GLOBAL_APPROVAL_TOOLS:
        gl = list(settings.get("globalAllowedTools") or [])
        if tool_name not in gl:
            gl.append(tool_name)
            settings["globalAllowedTools"] = gl
            await save_fn(settings)
        return True, None
    if not cwd:
        # S401：cwd 开关关（无工作区）时写专用配置——全局层
        # globalAllowedTools（与工作区无关），不再返回错误。
        gl = list(settings.get("globalAllowedTools") or [])
        if tool_name not in gl:
            gl.append(tool_name)
            settings["globalAllowedTools"] = gl
            await save_fn(settings)
        return True, None
    # S361：r 类（读族）的永续语义=目录项(allowed_dirs caps=r)——工具名条目对
    # 非 SENSITIVE 工具毫无判定作用，不再落库（历史事故：always 一次 list 写进
    # allowed_tools 的废条目误导授权面板）。
    from py.tool_taxonomy import perm_cap
    if perm_cap(tool_name) == "r":
        return True, None
    from py import shell_prefix
    if tool_name in shell_prefix.SHELL_TOOLS:
        _pfx = shell_prefix.command_prefixes_for((tool_params or {}).get("command", ""))
        if _pfx:
            add_commands_to_project_config(cwd, tool_name, _pfx)
            logging.getLogger("app").info(
                f"[Permission] shell always-allow 记前缀 {_pfx} -> {tool_name} ({cwd})")
            return True, None
    add_tool_to_project_config(cwd, tool_name)
    return True, None


async def execute_approved_tool(tool_name, tool_params, approval_type="once", stream_id=None):
    """S150: 审批通过后执行工具（前端审批卡与 IM /y 批复共用）。返回 {"result": ...}。

    原 execute_tool_manually 函数体原样搬入；端点变薄壳（M-3 棘轮：巨函数只许缩）。
    """
    # 安全围栏：所属生成流已被用户取消时，拒绝执行审批工具
    _appr_stream_id = stream_id
    _appr_entry = _srv()._active_streams.get(_appr_stream_id) if _appr_stream_id else None
    if _appr_entry and _appr_entry.get("cancelled"):
        logging.getLogger("app").info(f"[Cancel] 拒绝执行工具 {tool_name}：其生成流 {_appr_stream_id} 已被取消")
        return {"result": "[Cancelled] 该工具所属的生成已被用户取消，拒绝执行"}
    # S416 Phase3：第二执行通道回灌声明集单一权威——若审批所属生成流带声明集快照
    # （生成轮绑定后由 tool_allowlist.snapshot_into_entry 写入 _active_streams[stream_id]
    # ["_decl_exec"]），被批工具必须落在该集合内。模型只能调用本轮可见工具，故合法批复
    # 永不被误拒；快照缺失（无 stream_id / 生成流已清理 / 生成轮未绑定）向后兼容不约束。
    _decl416 = (_appr_entry or {}).get("_decl_exec")
    if _decl416 is not None:
        from py import tool_allowlist as _tal416
        if tool_name not in _decl416 and _tal416._normalized(tool_name) not in _decl416:
            logging.getLogger("app").warning(
                "[Decl-Exec] 批复执行拒绝：'%s' 不在生成流 %s 的声明集内",
                str(tool_name)[:64], _appr_stream_id)
            return {"result": f"非法工具调用：'{str(tool_name)[:64]}' 不在该次生成的工具声明中"
                              "（批复执行通道与声明集同源校验）。"}
    # S185：审批执行一次性消费（helper 内实现幂等吞掉重复批复）
    _dedup_hit = await _srv()._approval_exec_dedup(_appr_stream_id, tool_name, tool_params, approval_type)
    if _dedup_hit is not None: return _dedup_hit
    settings = await load_settings()
    # S401：cwd 按 CLI 开关门控——开关关时状态应为"没有 workspace"，
    # 不再用残值（上次打开的路径）；关时 record_always_allow 写全局层。
    cwd = settings.get("CLISettings", {}).get("cc_path") \
        if settings.get("CLISettings", {}).get("enabled") else None
    # S396：浏览器族批复登记 host 授权——批过的 (工具, host) 会话内不再重复送审
    # （只放行该 host，换 host 仍送审）。纯登记，零执行副作用，不等执行结果。
    # S408：仅 "always" 登记——once=真仅一次（下次同 host 再送审），给用户真正的
    # 一次性选项。原对任意 approval_type 一律登记=once 与 always 同效（s393_gate 不查
    # allowed_tools），"once" 名不副实，与本仓 S393「治理类审批只许一次性、不落盘持久」原则冲突。
    # turn/session/ttl 走 cap_grants（s393 不读）→ 不登记 host grant=保守再送审。
    try:
        from py import gov_gates as _gg396
        if approval_type == "always" and (
                tool_name in _gg396._BROWSER_URL_PARAM_TOOLS
                or tool_name in _gg396._BROWSER_TRACKED_TOOLS
                or tool_name == "webview_cookie"):
            _page396 = ""
            try:
                # S422c：host grant 按活动标签实时 URL 登记，与送审 gate 同口径
                # （否则「JS 跳私网后批准」会把授权登记到陈旧公网 host=下次仍送审）。
                from py.cdp_tool import s393_live_page_url, s393_last_page_url
                _live396 = await s393_live_page_url(tool_params or {})
                _page396 = _live396 if _live396 is not None else s393_last_page_url()
            except Exception:
                _page396 = ""
            _host396 = _gg396.browser_target_host(tool_name, tool_params or {}, _page396)
            if _host396:
                _gg396.record_host_grant(tool_name, _host396)
    except Exception:
        pass
    # S153: 路径门批复执行——外部/本地直读类注入本次调用的目录授权（grants），
    # 使被批工具内部的 resolve_strict_path 按批复范围放行
    from py import path_scope
    _ps_grants = path_scope.approved_call_grants(tool_name, tool_params or {}, cwd)
    if _ps_grants:
        path_scope.set_grants(_ps_grants)
    # S393：治理类审批只许一次性——update_workspace_settings(改权限模式)/
    # evaluate_script/灵动岛状态族的 "always" 一律降 once，不落盘永久豁免
    # （防一次误点=永久自提权通道）。
    try:
        from py import gov_gates
        if approval_type == "always" and gov_gates.always_downgrade(
                tool_name, tool_params or {}, settings):
            logging.getLogger("app").info(
                f"[Permission] S393：'{tool_name}' 批复降格 always->once（治理类不落盘）")
            approval_type = "once"
    except Exception:
        pass
    # ==================== 核心逻辑：处理 "Always" ====================
    if approval_type == "always":
        # S153: 路径门类"不再询问"→ allowed_dirs 目录白名单（与 allowed_tools 隔离，
        # 工具白名单永远绕不过路径门）
        # S361: v2 caps 化——目录项按被批工具的能力记（r 批 list 不再连写权一并
        # 永久授予；旧事故形态=always 一次整目录全能力）
        if _ps_grants:
            try:
                from py.agent import add_dirs_to_project_config
                from py.tool_taxonomy import perm_cap
                add_dirs_to_project_config(cwd, _ps_grants, caps=perm_cap(tool_name) or "rwd")
                logging.getLogger("app").info(f"[PathScope] allowed_dirs += {_ps_grants} ({cwd})")
            except Exception as e:
                return {"result": f"[System Error] Failed to save dir permission: {str(e)}"}
        # "不再询问"落库：S329 路由——插件域→全局层(无需 cwd)；系统高危→cwd 项目配置
        try:
            _ok, _err = await record_always_allow(tool_name, settings, cwd, save_settings, tool_params=tool_params)
            if not _ok:
                return {"result": _err}
            logging.getLogger("app").info(
                f"[Permission] Always-allow recorded: {tool_name} "
                f"({'global' if tool_name in GLOBAL_APPROVAL_TOOLS else 'project:' + str(cwd)})")
        except Exception as e:
            return {"result": f"[System Error] Failed to save permission: {str(e)}"}

    # S361: 时效能力授权档（turn/session/ttl）——登记后执行：本次直连执行，
    # 登记项在生命周期内使同 (动作,对象) 过闸（C4/路径门），不落盘重启失效。
    if approval_type in ("turn", "session", "ttl"):
        try:
            from py import cap_grants
            _made = cap_grants.register_cap_grant(
                tool_name, tool_params or {}, cwd or "", approval_type, settings)
            if not _made:
                logging.getLogger("app").info(
                    f"[CapGrant] S361 {approval_type} 无可用靶子({tool_name})，按 once 处理")
        except Exception as e:
            return {"result": f"[System Error] Failed to register cap grant: {str(e)}"}

    # ==================== 1/2. 执行：单一事实源主表（S356b 删屠入副本表） ====================
    return await _run_approved_hook(tool_name, tool_params or {}, settings)


async def _run_approved_hook(tool_name, tool_params, settings=None):
    """S150 时代的本地 _TOOL_HOOKS 副本表（122 项 import+映射）已于 S356b 删除：
    执行直连 tool_hooks._build_tool_hooks() 绑定的 _srv()._TOOL_HOOKS（S323 后
    新工具只进主表，副本滞后是 S330 审批执行 "not found" 事故根源；
    双表一致性钉 test_tool_registry_parity_s255 随之收敛）。
    S400：本地钩子未命中时内联查找动态工具（MCP 客户端 / Node 扩展）——
    不走 dispatch_unknown_tool（未知工具提示路径是未来工具的补漏兜底，
    动态工具常规走内联查找）；两处皆无则保留 C-19 风格提示。"""
    hooks = getattr(_srv(), "_TOOL_HOOKS", None) or {}
    tool_func = hooks.get(tool_name)
    if tool_func is None:
        # S400：动态工具内联查找——MCP 客户端优先（_conn.tools 含工具名），
        # 再查 Node 扩展（S366 公告名反解 + 裸名精确匹配）。
        from py import app_state as _ast
        for _mc in (_ast.mcp_client_list or {}).values():
            if hasattr(_mc, '_conn') and _mc._conn and tool_name in _mc._conn.tools:
                _timeout = (getattr(_mc, '_config', None) or {}).get("callTimeout") \
                    or (settings or {}).get("mcpCallTimeout")
                _r = await _mc.call_tool(tool_name, tool_params, timeout=_timeout)
                return {"result": _r if isinstance(_r, str) else str(_r)}
        from py.ext_tool_naming import resolve_qualified
        from py.tool_hooks import call_node_extension_tool
        _ext_tools = getattr(_srv(), "node_ext_mcp_tools", None) or {}
        _hit = resolve_qualified(_ext_tools, tool_name)
        if _hit:
            _r = await call_node_extension_tool(_hit[0], _hit[1], tool_params)
            return {"result": _r if isinstance(_r, str) else str(_r)}
        for _ext_id, _tools in _ext_tools.items():
            for _t in _tools or []:
                if isinstance(_t, dict) and _t.get('name') == tool_name:
                    _r = await call_node_extension_tool(_ext_id, tool_name, tool_params)
                    return {"result": _r if isinstance(_r, str) else str(_r)}
        # S412：外部通道族（custom_http/comfyui/HA/ChromeMCP/SQL）批复后执行——它们不在
        # 上面三张表内；Phase1 起这些族先经统一送审，批复后必须能跑，否则审批反而废掉这些
        # 工具。仅当 tool_catalog 判为 EXTERNAL_SOURCES 才走统一执行器（避免误伤未知名）。
        try:
            from py import tool_catalog
            _sp412 = tool_catalog.resolve(tool_name, settings)
            if _sp412 is not None and _sp412.source in tool_catalog.EXTERNAL_SOURCES:
                from py.tool_dispatch import dispatch_external_tool
                _n412, _ext412 = await dispatch_external_tool(tool_name, tool_params or {}, settings or {})
                if _ext412 is not None:
                    return {"result": _ext412 if isinstance(_ext412, str) else str(_ext412)}
        except Exception as _e412:
            return {"result": f"Error executing {tool_name}: {str(_e412)}"}
        return {"result": f"Tool {tool_name} not found in backend registry."}
    try:
        if tool_name in ("shell_tool_local", "docker_sandbox", "shell_tool_wsl"):
            # 异步生成器：调用即返回 AsyncIterator，无需 await
            result = tool_func(**tool_params)
        else:
            result = await tool_func(**tool_params)

        # 流式输出消耗完成字符串返回前端一次性显示（手动执行无打字机）
        if hasattr(result, "__aiter__"):
            output_buffer = []
            async for chunk in result:
                output_buffer.append(chunk)
            return {"result": "".join(output_buffer)}

        return {"result": str(result)}

    except Exception as e:
        return {"result": f"Error executing {tool_name}: {str(e)}"}
