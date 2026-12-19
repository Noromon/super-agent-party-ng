# -*- coding: utf-8 -*-
"""E-1：工具元数据单一事实源（首片=权限清单；终态=ToolSpec(handler, schema,
permission, mode_mask) 注册表，dispatch/提示词/权限三处由本模块生成）。

新增敏感/受限工具时只改本文件；server.dispatch_tool 与一切权限判定从此导入。
"""

# 计划模式（只读）硬拦截集合的组成部分之一：桌面控制执行类（S221）。
# S221 对齐 opencode：todo_write_tool(_local) 移出——plan 模式允许 todo 做计划可视化，
# 它是任务态呈现而非文件写入；screenshot/wait 只读无副作用不拦截（S394b 维持：
# 观测族语义见审计报告 V16 权衡条）。
COMPUTER_USE_EXEC_TOOLS = frozenset({
    "mouse_move", "mouse_click", "mouse_double_click", "mouse_drag",
    "mouse_hold", "mouse_scroll", "copy_to_input_box",
    "keyboard_press", "keyboard_sequence", "keyboard_hotkey", "keyboard_hold",
})

# 需要执行前权限检查（审批/permissionMode）的敏感工具
SENSITIVE_TOOLS = [
    "docker_sandbox",
    "edit_file_tool",
    "edit_file_patch_tool",
    "shell_tool_local",
    "edit_file_tool_local",
    "edit_file_patch_tool_local",
    "delete_file_tool_local",
    "list_processes_tool",
    "get_process_logs_tool",
    "kill_process_tool",
    "docker_manage_ports_tool",
    "local_net_tool",
    # S323(C)：起扩展 node 服务=进程级副作用——default/auto-approve 审批弹窗，
    # yolo/cowork 直通。S329：插件域与工作区(cwd)解耦——"总是允许"存全局层
    # (globalAllowedTools)，且不再被 PLAN_BLOCKED_TOOLS 连坐（拉起插件与
    # 工作区只读语义无关；门槛=扩展卡片 opt-in 开关本身）。
    "start_extension_node_tool_local",
    # S373：附图落盘=写族（同 edit_file_tool_local 待遇：审批+plan 硬拦截）
    "save_message_image",
    # ---- S394b：default 零审批高危面收编（审计 V1-V8/V16）----
    # V1：WSL shell=宿主 interop+/mnt/c 全 NTFS；黑名单拦不住 certutil/New-Object
    "shell_tool_wsl",
    # V2：任意代码执行器（local runner=宿主权限；e2b=任意执行+外传面）
    "local_run_code",
    "e2b_code",
    # V4：acpx=外部编码 agent 委派，cwd/args/extra_env 模型自由填
    "acpx_agent",
    # V6：behaviorSettings 写+跨平台持久自主注入循环（重启存活）
    "auto_behavior",
    # V7/V8：子代理/跨 agent 调用=全工具集外延（审批入口收在派生点）
    "create_subtask",
    "agent_tool_call",
    # V16（部分）：全屏一手截图——后台窗凭据可进上下文
    "see_desktop",
] + sorted(COMPUTER_USE_EXEC_TOOLS)  # V3：键鼠注入族 default 亦需审批（一次性"总是允许"可用）

# S329：审批"总是允许"落全局层（settings.globalAllowedTools）而非 cwd 项目
# 配置的工具集——这些操作本质与当前工作区无关（插件是用户装的、跑在 EXT_DIR）。
# S376：restart_extension_local 退役并入 start(force=true)——门控=冷启动吃
# agent-access、在跑免门（S324「在飞不受限」规则），不再单列。
GLOBAL_APPROVAL_TOOLS = frozenset({"start_extension_node_tool_local"})

# 计划模式（只读）硬拦截集合：敏感工具（键鼠族已随 SENSITIVE 并入）+ 桌面执行类
# + 设置/委派写族。声明层同集合隐藏（py/tool_assembly._plan_hide_blocked_tools），
# 本集仍为 dispatch 兜底。
PLAN_BLOCKED_TOOLS = (
    frozenset(t for t in SENSITIVE_TOOLS if t not in GLOBAL_APPROVAL_TOOLS)
    | COMPUTER_USE_EXEC_TOOLS
    | {"acpx_agent", "update_workspace_settings"}
)

# S395(R3)：plan 模式 shell 开关（CLISettings.planShell）的管控全族
# （与 tool_taxonomy shell_exec 类别同成员=提示词分组一致）：
#   block（缺省）=plan 下整族隐藏+硬拦（现状，成员本就全部 PLAN_BLOCKED）；
#   review=整族可见、每次调用送审命令内容（意图审查），批复 always 降 once。
SHELL_EXEC_FAMILY = frozenset({
    "shell_tool_local", "shell_tool_wsl", "docker_sandbox",
    "list_processes_tool", "get_process_logs_tool", "kill_process_tool",
    "docker_manage_ports_tool", "local_net_tool",
})
