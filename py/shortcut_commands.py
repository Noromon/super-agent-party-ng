"""统一快捷指令（Shortcut Commands）模块。

这是快捷指令的"单一事实来源（single source of truth）"。

- 后端注入管线（server.py: tools_change_messages）使用 is_shortcuts_enabled() 进行总开关判断。
- 各 IM 平台（飞书 / QQ / Telegram / Discord / Slack / 微信 / 企业微信 / 钉钉）
  使用 parse_im_action() 与 build_help_text() 实现统一的控制类指令。
- Web 前端的快捷指令目录（catalog）镜像于 static/js/vue_data.js 的 shortcutCommands 数组，
  描述文案位于 static/js/locales/*.js，需与本文件中的 COMMAND_SPECS 保持一致。

控制类指令（control）会在 IM 平台被拦截处理；注入类指令（/<skill>、#memory）以及
前端文件引用（@path）仍在 server.py 的消息管线 / 前端处理，且需要工作区路径。
"""

# ==================== 指令目录（单一事实来源） ====================
# scope: web | im | both | workspace
# kind:  control | inject | info
COMMAND_SPECS = [
    {
        "id": "help",
        "syntax": "/help",
        "aliases": ["/help", "/帮助", "/?"],
        "scope": "both",
        "kind": "control",
        "label_zh": "查看指令", "label_en": "Help",
        "desc_zh": "列出所有可用的快捷指令。",
        "desc_en": "List all available shortcut commands.",
    },
    {
        "id": "new",
        "syntax": "/new",
        "aliases": ["/new", "/reset", "/重启", "/新建", "/restart"],
        "scope": "both",
        "kind": "control",
        "label_zh": "新建对话", "label_en": "New conversation",
        "desc_zh": "清空当前对话并开始新的会话。",
        "desc_en": "Clear the current conversation and start fresh.",
    },
    {
        "id": "stop",
        "syntax": "/stop",
        "aliases": ["/stop", "/停止"],
        "scope": "both",
        "kind": "control",
        "label_zh": "停止输出", "label_en": "Stop",
        "desc_zh": "停止当前正在进行的回复。",
        "desc_en": "Stop the response that is currently being generated.",
    },
    {
        "id": "retry",
        "syntax": "/retry",
        "aliases": ["/retry", "/重试"],
        "scope": "web",
        "kind": "control",
        "label_zh": "重新生成", "label_en": "Retry",
        "desc_zh": "重新生成上一条回复（仅聊天界面）。",
        "desc_en": "Regenerate the last reply (chat UI only).",
    },
    {
        "id": "approval_approve",
        "syntax": "/y [批语]",
        "aliases": ["/y", "/yes", "/批准", "/同意", "/批准"],
        "scope": "im",
        "kind": "control",
        "label_zh": "批准审批", "label_en": "Approve",
        "desc_zh": "批准当前挂起的敏感操作审批并继续任务。",
        "desc_en": "Approve the pending sensitive-action request and continue.",
    },
    {
        "id": "approval_always",
        "syntax": "/a [批语]",
        "aliases": ["/a", "/always", "/总是", "/一直允许"],
        "scope": "im",
        "kind": "control",
        "label_zh": "批准并加白名单", "label_en": "Approve always",
        "desc_zh": "批准本次并将该工具写入项目白名单（不再询问）。",
        "desc_en": "Approve and add the tool to the project whitelist.",
    },
    {
        "id": "approval_deny",
        "syntax": "/n [批语]",
        "aliases": ["/n", "/no", "/拒绝", "/否决"],
        "scope": "im",
        "kind": "control",
        "label_zh": "拒绝审批", "label_en": "Deny",
        "desc_zh": "拒绝当前挂起的审批请求，模型将改用其他方案。",
        "desc_en": "Deny the pending request; the model will adjust its plan.",
    },
    {
        "id": "model",
        "syntax": "/model [provider:model]",
        "aliases": ["/model", "/模型"],
        "scope": "both",
        "kind": "control",
        "label_zh": "切换模型", "label_en": "Model",
        "desc_zh": "查看当前模型与可用列表；IM 端仅显示，切换请在聊天界面操作。",
        "desc_en": "Show the current model and available list; IM shows only, switch in the chat UI.",
    },
    {
        "id": "personality",
        "syntax": "/personality [name]",
        "aliases": ["/personality", "/角色", "/persona"],
        "scope": "both",
        "kind": "control",
        "label_zh": "切换人格", "label_en": "Personality",
        "desc_zh": "查看当前人格与可用角色卡；IM 端仅显示，切换请在聊天界面操作。",
        "desc_en": "Show the current personality and character cards; IM shows only, switch in the chat UI.",
    },
    {
        "id": "skills",
        "syntax": "/skills",
        "aliases": ["/skills", "/技能"],
        "scope": "both",
        "kind": "control",
        "label_zh": "浏览技能", "label_en": "Skills",
        "desc_zh": "查看可用技能列表。",
        "desc_en": "Browse the list of available skills.",
    },
    {
        "id": "id",
        "syntax": "/id",
        "aliases": ["/id"],
        "scope": "im",
        "kind": "info",
        "label_zh": "会话ID", "label_en": "Session ID",
        "desc_zh": "查看当前会话/频道的 ChatID（用于主动消息推送配置）。",
        "desc_en": "Show the current session/channel ChatID (for proactive push config).",
    },
    {
        # S338：IM 待办进度查询（帮助表 build_help_text 按 scope 自动收录）
        "id": "todo",
        "syntax": "/todo",
        "aliases": ["/todo", "/待办"],
        "scope": "im",
        "kind": "info",
        "label_zh": "待办进度", "label_en": "Todo status",
        "desc_zh": "查看当前工作区待办清单执行情况。",
        "desc_en": "Show the current workspace todo list progress.",
    },
    {
        # S337：后台移交手动唤醒（唤醒最早一张在途票据）
        "id": "bg_wake",
        "syntax": "/wake",
        "aliases": ["/wake", "/唤醒"],
        "scope": "im",
        "kind": "control",
        "label_zh": "继续后台任务", "label_en": "Wake handoff",
        "desc_zh": "立即唤醒一张在途后台移交任务继续处理（框架监视条件之外的手动触发）。",
        "desc_en": "Wake one in-flight background handoff now (manual trigger beyond watched conditions).",
    },
    {
        # S347：IM 实时上下文用量查询（与压缩管线同口径）
        "id": "ctx",
        "syntax": "/ctx",
        "aliases": ["/ctx", "/上下文"],
        "scope": "im",
        "kind": "info",
        "label_zh": "上下文用量", "label_en": "Context usage",
        "desc_zh": "实时查询本会话上下文：重放预估 token、预算占比、摘要与在途流状态。",
        "desc_en": "Show live context usage: replay token estimate, budget share, summary and in-flight stream status.",
    },
    {
        # S445：IM 手动上下文压缩（对齐 Web /compact 与 POST /api/compact）
        "id": "compact",
        "syntax": "/compact [focus]",
        "aliases": ["/compact", "/压缩"],
        "scope": "im",
        "kind": "control",
        "label_zh": "压缩上下文", "label_en": "Compact context",
        "desc_zh": "立即压缩本会话上下文为摘要（无视自动压缩开关；可附 focus 指定保留要点）。",
        "desc_en": "Compact this session into a summary now (ignores auto-compact switch; optional focus hint).",
    },
    {
        # S337：取消后台移交=终止登记进程+销票
        "id": "bg_stop",
        "syntax": "/bgstop",
        "aliases": ["/bgstop", "/后台停止"],
        "scope": "im",
        "kind": "control",
        "label_zh": "取消后台任务", "label_en": "Cancel handoff",
        "desc_zh": "取消本会话全部后台移交：终止登记的后台进程并注销票据。",
        "desc_en": "Cancel all background handoffs here: kill watched processes and close tickets.",
    },
    {
        "id": "sub",
        "syntax": "/sub",
        "aliases": ["/sub", "/订阅"],
        "scope": "im",
        "kind": "control",
        "label_zh": "订阅主动消息", "label_en": "Subscribe",
        "desc_zh": "将当前会话加入主动消息列表（接收主动推送）。",
        "desc_en": "Add the current session to the proactive message list.",
    },
    {
        "id": "unsub",
        "syntax": "/unsub",
        "aliases": ["/unsub", "/取消订阅"],
        "scope": "im",
        "kind": "control",
        "label_zh": "取消订阅", "label_en": "Unsubscribe",
        "desc_zh": "将当前会话移出主动消息列表（停止主动推送）。",
        "desc_en": "Remove the current session from the proactive message list.",
    },
    {
        "id": "mode_plan",
        "syntax": "/plan",
        "aliases": ["/plan", "/计划"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "计划模式", "label_en": "Plan mode",
        "desc_zh": "切换到计划模式（只读，先规划再执行）。",
        "desc_en": "Switch to plan mode (read-only, plan before acting).",
    },
    {
        "id": "mode_read",
        "syntax": "/read",
        "aliases": ["/read", "/只读"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "只读模式", "label_en": "Read mode",
        "desc_zh": "切换到默认只读模式（每步需确认）。",
        "desc_en": "Switch to default read-only mode (confirm each action).",
    },
    {
        "id": "mode_edit",
        "syntax": "/edit",
        "aliases": ["/edit", "/编辑"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "编辑模式", "label_en": "Edit mode",
        "desc_zh": "切换到接受编辑模式（允许写入，禁危险操作）。",
        "desc_en": "Switch to accept-edits mode (allow writes, deny destructive ops).",
    },
    {
        "id": "mode_yolo",
        "syntax": "/yolo",
        "aliases": ["/yolo"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "Yolo 模式", "label_en": "Yolo mode",
        "desc_zh": "切换到 Yolo 模式（最高权限，无需确认）。",
        "desc_en": "Switch to Yolo mode (full autonomy, no confirmation).",
    },
    {
        "id": "mode_wyolo",
        "syntax": "/wyolo",
        "aliases": ["/wyolo", "/区内"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "区内 Yolo 模式", "label_en": "Workspace Yolo mode",
        "desc_zh": "切换到区内 Yolo 模式（工作区内全自动，区外路径仍需审批；仅 local 引擎）。",
        "desc_en": "Workspace-only yolo: full autonomy inside the workspace, outside paths still need approval (local engine only).",
    },
    {
        "id": "mode_cowork",
        "syntax": "/cowork",
        "aliases": ["/cowork", "/协作"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "协作模式", "label_en": "Cowork mode",
        "desc_zh": "切换到协作模式（子智能体协作）。",
        "desc_en": "Switch to cowork mode (sub-agent collaboration).",
    },
    {
        "id": "mode_goal",
        "syntax": "/goal",
        "aliases": ["/goal", "/目标"],
        "scope": "both",
        "kind": "mode",
        "requiresCli": True,
        "label_zh": "目标模式", "label_en": "Goal mode",
        "desc_zh": "切换到目标完成模式（自主迭代直至完成）。",
        "desc_en": "Switch to goal mode (autonomous loop until done).",
    },
    {
        "id": "skill",
        "syntax": "/<skill-name>",
        "aliases": [],
        "scope": "both",
        "kind": "inject",
        "requiresCli": True,
        "label_zh": "注入技能", "label_en": "Inject skill",
        "desc_zh": "以 / 加技能名注入对应技能说明（需开启命令行控制并配置工作区）。",
        "desc_en": "Type / + a skill name to inject that skill (requires CLI control + workspace).",
    },
    {
        "id": "memory",
        "syntax": "#<text>",
        "aliases": [],
        "scope": "both",
        "kind": "inject",
        "requiresCli": True,
        "label_zh": "保存记忆", "label_en": "Save memory",
        "desc_zh": "以 # 开头保存工作区记忆（需开启命令行控制并配置工作区）。",
        "desc_en": "Start with # to save workspace memory (requires CLI control + workspace).",
    },
    {
        "id": "file",
        "syntax": "@<path>",
        "aliases": [],
        "scope": "web",
        "kind": "inject",
        "requiresCli": True,
        "label_zh": "文件引用", "label_en": "File reference",
        "desc_zh": "以 @ 开头引用工作区文件（需开启命令行控制并配置工作区）。",
        "desc_en": "Start with @ to reference a workspace file (requires CLI control + workspace).",
    },
    {
        "id": "ephemeral",
        "syntax": "/无痕 [off|状态]",
        "aliases": ["/incognito", "/eph"],
        "scope": "im",
        "kind": "control",
        "requiresCli": False,
        "label_zh": "无痕会话（XMPP）", "label_en": "Ephemeral chat (XMPP)",
        "desc_zh": "XMPP 专用：/无痕 开启、/无痕 off 关闭、/无痕 状态 查询；开启后本 JID 会话不落库/记忆，产物在关闭或退出时销毁。",
        "desc_en": "XMPP only: /eph on, /eph off, /eph status. Skips history/memory; artifacts destroyed on off or exit.",
    },
]

# ==================== IM 控制指令别名表 ====================
_STOP_ALIASES = {"/stop", "/停止"}
_RESET_ALIASES = {"/new", "/reset", "/restart", "/重启", "/新建"}
_HELP_ALIASES = {"/help", "/帮助", "/?"}
_SKILLS_ALIASES = {"/skills", "/技能"}
_MODEL_ALIASES = {"/model", "/模型"}
_PERSONALITY_ALIASES = {"/personality", "/角色", "/persona"}
_RETRY_ALIASES = {"/retry", "/重试"}
_SUB_ALIASES = {"/sub", "/订阅"}
_UNSUB_ALIASES = {"/unsub", "/取消订阅"}
_TODO_ALIASES = {"/todo", "/待办"}  # S338
_WAKE_ALIASES = {"/wake", "/唤醒"}  # S337
_BGSTOP_ALIASES = {"/bgstop", "/后台停止"}  # S337
_CTX_ALIASES = {"/ctx", "/上下文"}  # S347
_COMPACT_ALIASES = {"/compact", "/压缩"}  # S445
# S383：XMPP 无痕会话指令（xmpp 侧专用解析器，不占 parse_im_action 共享面）
_EPHEMERAL_ALIASES = {"/无痕", "/incognito", "/eph"}
_EPHEMERAL_OFF = {"off", "关", "关闭", "退出"}
_EPHEMERAL_STATUS = {"状态", "status", "state"}

# 平台 -> 设置中的机器人配置键（用于主动消息列表 behaviorTargetChatIds 的读写）
# 注意：仅包含支持主动消息推送的平台；QQ 无主动消息能力，故不在其中。
PLATFORM_CONFIG_KEY = {
    "feishu": "feishuBotConfig",
    "wechat": "wechatBotConfig",
    "wecom": "weComBotConfig",
    "dingtalk": "dingtalkBotConfig",
    "telegram": "telegramBotConfig",
    "discord": "discordBotConfig",
    "slack": "slackBotConfig",
}

# 模式切换指令 -> permissionMode 值（需开启电脑命令行控制）
MODE_COMMAND_MAP = {
    "/plan": "plan", "/计划": "plan",
    "/read": "default", "/只读": "default",
    "/edit": "auto-approve", "/编辑": "auto-approve",
    "/yolo": "yolo",
    "/wyolo": "workspace-yolo", "/区内": "workspace-yolo",
    "/cowork": "cowork", "/协作": "cowork",
    "/goal": "goal", "/目标": "goal",
}
_MODE_ALIASES = set(MODE_COMMAND_MAP)

# 统一回复文案
STOP_MSG_ZH = "已停止当前输出。"
STOP_MSG_EN = "Stopped current output."
# S346：诚实回执——无在途生成/审批时不再谎报"已停止"
STOP_NONE_ZH = "未找到进行中的生成（可能已结束）。"
STOP_NONE_EN = "No ongoing generation found (it may have already finished)."
RESET_MSG_ZH = "对话记录已重置。"
RESET_MSG_EN = "Conversation history has been reset."
# S365：xmpp 有持久化，/new 语义=先归档再清空（补 M5 接线遗漏）
RESET_ARCHIVED_MSG_ZH = "旧会话已归档，开始新话题吧。"
RESET_ARCHIVED_MSG_EN = "Previous conversation archived; starting a new one."

# S383：无痕会话回执文案
EPHEMERAL_ON_MSG_ZH = ("无痕模式已开启：本 JID 起会话不落库/影子记录/记忆/锚点，"
                       "期间产生的文件在 /无痕 off、/new 或退出程序时销毁（云端 API 侧不受本地控制）。")
EPHEMERAL_OFF_MSG_ZH = "无痕模式已关闭：无痕期间产生的文件已销毁，恢复正常持久化。"
EPHEMERAL_STATUS_ON_ZH = "当前 JID：无痕=开启（会话不落库，产物退出即删）。"
EPHEMERAL_STATUS_OFF_ZH = "当前 JID：无痕=关闭（/无痕 开启，/无痕 off 关闭）。"


def parse_ephemeral_command(text):
    """S383：解析 /无痕 [off|状态] → "on"|"off"|"status"|None。

    未知副参数按 status 处理（宁查询不误开关）；xmpp 侧专用。"""
    if not text:
        return None
    s = text.strip().lower()
    if not s.startswith("/"):
        return None
    parts = s.split()
    if parts[0] not in _EPHEMERAL_ALIASES:
        return None
    if len(parts) == 1:
        return "on"
    if parts[1] in _EPHEMERAL_OFF:
        return "off"
    return "status"


def is_shortcuts_enabled(settings) -> bool:
    """读取全局快捷指令总开关，默认开启。"""
    try:
        return bool((settings or {}).get("systemSettings", {}).get("enableShortcuts", True))
    except Exception:
        return True


async def im_shortcuts_enabled() -> bool:
    """IM 平台用：异步读取全局快捷指令总开关。"""
    try:
        from py.get_setting import load_settings
        settings = await load_settings()
        return is_shortcuts_enabled(settings)
    except Exception:
        return True


def parse_im_action(text):
    """解析 IM 平台的控制类快捷指令。

    返回 "stop" / "reset" / "help" / "skills" / "model" / "personality" / "retry" / None。
    匹配首个 token，因此 "/model gpt-4o" 仍可识别为 model。
    """
    if not text:
        return None
    cmd = text.strip().lower()
    if not cmd.startswith("/"):
        return None
    first = cmd.split()[0]
    if first in _STOP_ALIASES:
        return "stop"
    if first in _RESET_ALIASES:
        return "reset"
    if first in _HELP_ALIASES:
        return "help"
    if first in _SKILLS_ALIASES:
        return "skills"
    if first in _MODEL_ALIASES:
        return "model"
    if first in _PERSONALITY_ALIASES:
        return "personality"
    if first in _RETRY_ALIASES:
        return "retry"
    if first in _MODE_ALIASES:
        return "mode"
    if first in _TODO_ALIASES:
        return "todo"
    if first in _WAKE_ALIASES:
        return "wake"
    if first in _BGSTOP_ALIASES:
        return "bgstop"
    if first in _CTX_ALIASES:
        return "ctx"
    if first in _COMPACT_ALIASES:
        return "compact"
    return None


def parse_subscribe_action(text):
    """解析 IM 平台的主动消息订阅指令。

    返回 "sub" / "unsub" / None。匹配首个 token。
    """
    if not text:
        return None
    cmd = text.strip().lower()
    if not cmd.startswith("/"):
        return None
    first = cmd.split()[0]
    if first in _SUB_ALIASES:
        return "sub"
    if first in _UNSUB_ALIASES:
        return "unsub"
    return None


def build_help_text(lang="zh") -> str:
    """构建 IM 平台 /help 的回复文本。"""
    zh = str(lang).lower().startswith("zh")
    title = "可用快捷指令：" if zh else "Available shortcut commands:"
    lines = [title]
    for spec in COMMAND_SPECS:
        if spec["scope"] not in ("im", "both"):
            continue
        if spec["kind"] == "inject":
            continue
        syntax = spec["syntax"]
        desc = spec["desc_zh"] if zh else spec["desc_en"]
        aliases = [a for a in spec["aliases"] if a != syntax.split()[0]]
        alias_str = ("（" + " ".join(aliases) + "）") if (aliases and zh) else \
                    ((" (" + " ".join(aliases) + ")") if aliases else "")
        lines.append(f"{syntax}{alias_str} - {desc}")
    return "\n".join(lines)


# ==================== IM 信息类指令（只读，不改全局状态） ====================
async def _load_settings_safe():
    try:
        from py.get_setting import load_settings
        return (await load_settings()) or {}
    except Exception:
        return {}


def _extract_md_field(text, field):
    import re
    m = re.search(r'^\s*' + field + r'\s*:\s*(.+?)\s*$', text, re.M | re.I)
    if m:
        return m.group(1).strip().strip('"\'')
    return None


def _scan_skills_dir(base):
    from pathlib import Path
    out = []
    try:
        base = Path(base)
        if not base.exists():
            return out
        for item in sorted(base.iterdir()):
            if not item.is_dir() or item.name.startswith('.'):
                continue
            name = item.name
            desc = ""
            for fn in ["SKILL.md", "skill.md", "SKILLS.md", "skills.md"]:
                p = item / fn
                if p.exists():
                    try:
                        content = p.read_text(encoding="utf-8", errors="ignore")
                        nm = _extract_md_field(content, "name")
                        ds = _extract_md_field(content, "description")
                        if nm:
                            name = nm
                        if ds:
                            desc = ds
                    except Exception:
                        pass
                    break
            out.append((name, desc))
    except Exception:
        pass
    return out


async def build_skills_text(lang="zh"):
    """构建 IM /skills 的回复文本（全局技能 + 工作区项目技能）。"""
    zh = str(lang).lower().startswith("zh")
    from pathlib import Path
    skills = {}
    try:
        from py.get_setting import SKILLS_DIR
        for name, desc in _scan_skills_dir(SKILLS_DIR):
            skills[name] = desc
    except Exception:
        pass
    try:
        settings = await _load_settings_safe()
        cwd = (settings.get("CLISettings", {}) or {}).get("cc_path")
        if cwd:
            for name, desc in _scan_skills_dir(Path(cwd) / ".agent" / "skills"):
                skills.setdefault(name, desc)
    except Exception:
        pass
    if not skills:
        return "暂无可用技能。" if zh else "No skills available."
    lines = ["可用技能：" if zh else "Available skills:"]
    for name, desc in skills.items():
        lines.append(f"/{name}" + (f" - {desc}" if desc else ""))
    lines.append("（发送 /技能名 + 你的需求 即可调用；CLI 关闭时仅全局技能可见）" if zh
                 else "(Send /skill-name + your request to use it. With CLI off, only global skills are visible.)")
    return "\n".join(lines)


def _bg_ticket_lines_zh(ts):
    """S340：在途后台移交票据行（监视摘要用中性短词，zh/en 头尾各自分支）。"""
    import time as _t
    out = []
    for t in ts:
        watch = []
        if t.get("pids"):
            watch.append("PID %s" % ",".join(map(str, t["pids"])))
        if int(t.get("idle_seconds") or 0) > 0:
            watch.append("空闲%d秒" % int(t["idle_seconds"]))
        if int(t.get("heartbeat_seconds") or 0) > 0:
            watch.append("心跳%d分" % (int(t["heartbeat_seconds"]) // 60))
        if t.get("wake_at"):
            watch.append("定时+%.0f分" % max(0, (t["wake_at"] - _t.time()) / 60))
        ref = (" · 待办%s" % t["todo_ref"]) if t.get("todo_ref") else ""
        out.append("- %s (#%s%s)%s" % (t.get("label", ""), t["id"], ref,
                                       ("  监视: " + " ".join(watch)) if watch else ""))
    return out


def _fmt_k(n) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(int(n))


def render_ctx_text(entries_raw, flat, cs, running=None, lang="zh",
                    platform="", peer="") -> str:
    """S347：/ctx 纯渲染（可单测）。entries_raw=memoryList 原始条目（结构
    统计）；flat=flatten_memory 重放视图（下轮请求实口径，与压缩管线同一把
    尺 estimate_tokens_calibrated）；cs=get_context_settings 结果；
    running=interject.ctx_state(...) 或 None。"""
    from py.context_manager import estimate_tokens_calibrated
    zh = str(lang).lower().startswith("zh")
    entries_raw = entries_raw or []
    flat = flat or []
    lines = [(f"【会话上下文】{platform} · {peer}" if zh
              else f"[Context] {platform} · {peer}").rstrip(" ·")]
    if not cs.get("enabled", True):
        lines.append("上下文管理已禁用（不会自动修剪/摘要）。" if zh
                     else "Context management disabled (no auto prune/compact).")
        return "\n".join(lines)
    est = estimate_tokens_calibrated(flat)
    budget = int(cs.get("context_window", 0) * cs.get("compact_ratio", 0)) or 1
    pct = min(999, round(est * 100 / budget))
    lines.append((f"重放预估: {_fmt_k(est)} tok / 预算 {_fmt_k(budget)}（占用 {pct}%）" if zh
                  else f"Replay estimate: {_fmt_k(est)} tok / budget {_fmt_k(budget)} ({pct}%)"))
    if est > budget:
        st_zh = "超预算 → 下轮入口将自动修剪(L1)+摘要压缩(L2)"
        st_en = "over budget -> auto prune(L1)+compact(L2) at next turn entry"
    elif est >= budget * 0.85:
        st_zh, st_en = "接近预算（≥85%）", "approaching budget (>=85%)"
    else:
        st_zh, st_en = "余量充足", "headroom ok"
    lines.append(("状态: " + st_zh) if zh else ("Status: " + st_en))
    n_tool = sum(1 for e in entries_raw if isinstance(e, dict) and e.get("backend_content"))
    has_sum = any(isinstance(e, dict) and e.get("is_compact_summary") for e in entries_raw)
    tool_est = estimate_tokens_calibrated(
        [m for m in flat if str(m.get("role")) == "tool"])
    if zh:
        lines.append(f"记忆: {len(entries_raw)} 条目 | 工具链 {n_tool}"
                     f"（工具输出 ≈{_fmt_k(tool_est)} tok） | 摘要头: {'有' if has_sum else '无'}")
    else:
        lines.append(f"Memory: {len(entries_raw)} entries | tool chains {n_tool}"
                     f" (tool output ~{_fmt_k(tool_est)} tok) | summary head:"
                     f" {'yes' if has_sum else 'no'}")
    if running and running.get("stream_id"):
        lines.append((f"在途生成: stream {running['stream_id'][:8]}"
                      f"（排队插话 {running.get('queued', 0)}）" if zh else
                      f"In-flight: stream {running['stream_id'][:8]}"
                      f" (queued interjections {running.get('queued', 0)})"))
        # S387：引擎最近回包——一眼分辨「在算图/在途」与「真没流量」
        _la = running.get("last_activity")
        import time as _t
        if _la:
            _laage = max(0, int(_t.time() - float(_la)))
            lines.append(f"引擎最近回包: {_laage}s 前" if zh
                         else f"Last engine chunk: {_laage}s ago")
        else:
            lines.append("引擎尚无回包（连接/排队/预填中）" if zh
                         else "No engine chunks yet (connecting/queued/prefilling)")
        # S360/S360c：在途流当次请求量（实测优先；provider 不回 usage 时
        # 降级为发送前估算=与 [Context] 管线日志同尺；重放预估行是下轮原料）
        _lu = running.get("last_usage") or {}
        _pt = int(_lu.get("prompt_tokens") or 0)
        _estv = int(_lu.get("est") or 0)
        if _pt or _estv:
            import time
            _win = int(cs.get("context_window", 0))
            _bud = int(cs.get("context_window", 0) * cs.get("compact_ratio", 0))
            _age = max(0, int(time.time() - float(_lu.get("ts") or 0)))
            _v = _fmt_k(_pt or _estv)
            if zh:
                if _pt:
                    lines.append(f"在途实测: prompt {_v} tok / 窗口 {_fmt_k(_win)}"
                                 f"（预算 {_fmt_k(_bud)}，{_age}s 前的请求）")
                else:
                    lines.append(f"在途估算: prompt ≈{_v} tok / 窗口 {_fmt_k(_win)}"
                                 f"（预算 {_fmt_k(_bud)}，{_age}s 前的请求；"
                                 "provider 未返回实测）")
            else:
                if _pt:
                    lines.append(f"In-flight actual: prompt {_v} tok / window"
                                 f" {_fmt_k(_win)} (budget {_fmt_k(_bud)}, {_age}s ago)")
                else:
                    lines.append(f"In-flight estimated: prompt ~{_v} tok / window"
                                 f" {_fmt_k(_win)} (budget {_fmt_k(_bud)}, {_age}s ago;"
                                 " provider returned no usage)")
    if running and running.get("held"):
        lines.append((f"审批挂起消息: {running['held']}" if zh
                      else f"Held (awaiting approval): {running['held']}"))
    return "\n".join(lines)


async def build_im_ctx_text(entries_raw, flat, lang="zh", platform="", peer="") -> str:
    """S347：/ctx 信息指令——实时上下文用量报告（数据即取即算，无缓存）。"""
    from py.context_manager import get_context_settings
    cs = get_context_settings(await _load_settings_safe())
    running = None
    try:
        from py import interject
        running = interject.ctx_state(platform, peer)
    except Exception:
        pass
    return render_ctx_text(entries_raw, flat, cs, running, lang, platform, peer)


def parse_compact_focus(text) -> str:
    """S445：/compact [focus] 提取 focus 参数（保留原大小写；lower 只用于命令词匹配）。"""
    parts = str(text or "").strip().split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


COMPACT_BUSY_ZH = "本会话有生成在途：先 /stop 终止当前输出，再执行 /compact。"
COMPACT_BUSY_EN = "A generation stream is in flight; run /stop first, then /compact."
COMPACT_NONE_ZH = "会话较短或无可摘要内容，未做改动。"
COMPACT_NONE_EN = "Nothing worth compacting yet; no changes."
COMPACT_FAIL_ZH = "压缩失败：{}"
COMPACT_FAIL_EN = "Compaction failed: {}"
COMPACT_DONE_ZH = "🗜️ 已压缩上下文：{} 条早前消息被摘要替换。"
COMPACT_DONE_EN = "🗜️ Context compacted: {} older entries replaced by a summary."


async def handle_compact_command(entries, lang="zh", focus="", platform="", peer=""):
    """S445：IM /compact 手动 L2 压缩（对齐 POST /api/compact：直接调 compact_messages，
    天然无视 enabled/autoAgentCompact 自动开关；接 reasoner 与否不影响正确性）。
    入参 entries=本会话 memoryList 条目表。返回 (回复文本, 新表或 None)：None=表未变，
    成功=新表（含摘要头）由调用方替换 self.memoryList[...] 并落库（XMPP _persist_conv，
    其余平台本为纯内存）。防冲突：在途生成流直接拒压（防轮末自动写回覆盖手动结果）。"""
    try:
        from py import interject
        if platform and (interject.ctx_state(platform, peer) or {}).get("stream_id"):
            return (COMPACT_BUSY_EN if lang == "en" else COMPACT_BUSY_ZH), None
    except Exception:
        pass
    settings = await _load_settings_safe()
    try:
        from openai import AsyncOpenAI
        from py.internal_api import internal_token
        from py.get_setting import get_port
        from py.context_manager import get_context_settings, compact_messages
        from py.im_chain import flatten_memory, compact_memory
        cm = get_context_settings(settings)
        flat = flatten_memory(entries or [])
        client = AsyncOpenAI(api_key=internal_token(),
                             base_url=f"http://127.0.0.1:{get_port()}/v1")
        res = await compact_messages(client, settings.get("model"), flat,
                                     focus=(focus or None),
                                     keep_recent_dialog=cm["keep_recent_dialog"])
        if not res or not (res.get("summary") or "").strip():
            return (COMPACT_NONE_EN if lang == "en" else COMPACT_NONE_ZH), None
        target = max(2048, int(cm["context_window"] * cm["compact_ratio"] * 0.3))
        new_entries, dropped = compact_memory(entries or [], res["summary"], target)
        if dropped <= 0:
            return (COMPACT_NONE_EN if lang == "en" else COMPACT_NONE_ZH), None
        try:  # L3 任务检查点（同 /api/compact；无痕豁免在 _write_context_state 内部）
            from types import SimpleNamespace
            from py.stream_prep import _write_context_state
            from py.ephemeral import is_conv_ephemeral
            conv_id = f"im:{platform}:{peer}"
            _write_context_state(settings, SimpleNamespace(
                conversation_id=conv_id, is_quarantined=False,
                ephemeral=bool(is_conv_ephemeral(conv_id)) if platform else False), res)
        except Exception:
            pass
        tpl = COMPACT_DONE_EN if lang == "en" else COMPACT_DONE_ZH
        return tpl.format(dropped), new_entries
    except Exception as e:
        tpl = COMPACT_FAIL_EN if lang == "en" else COMPACT_FAIL_ZH
        return tpl.format(str(e)[:120]), None


async def build_im_todo_text(lang="zh", platform="", peer="") -> str:
    """S338：IM /todo 指令回复——工作区 todo 快照进度 + 未完成明细（只读）。
    S340：追加本会话在途后台移交票据段（todo 清单为空时也输出，不被早退吞）。"""
    zh = str(lang).lower().startswith("zh")
    bg_lines = []
    try:
        if platform and peer:
            from py import bg_task_ledger
            ts = bg_task_ledger.list_tickets(conv="im:%s:%s" % (platform, peer))
            bg_lines = _bg_ticket_lines_zh(ts)
    except Exception:
        bg_lines = []

    def _finish(todo_part):
        parts = [todo_part] if todo_part else []
        if bg_lines:
            parts.append(("── 在途后台移交 %d 项 ──" if zh else "-- Active background handoffs: %d --")
                         % len(bg_lines))
            parts.extend(bg_lines)
            parts.append("唤醒继续 /wake；取消（杀进程+销票）/bgstop" if zh
                         else "Wake: /wake | Cancel (kill + close): /bgstop")
        return "\n".join(parts)

    todos = []
    try:
        from py.cli_tool import read_todo_snapshot
        todos = await read_todo_snapshot() or []
    except Exception:
        todos = []
    todos = [t for t in todos if isinstance(t, dict)]
    if not todos:
        return _finish("" if bg_lines else
                       ("当前工作区没有待办清单。" if zh else "No todo list in the current workspace."))
    from py.cli_tool import format_todo_snapshot_line
    done = sum(1 for t in todos if t.get("status") == "done")
    lines = [("待办进度：%d/%d 完成" if zh else "Todo progress: %d/%d done") % (done, len(todos))]
    snap = format_todo_snapshot_line(todos)
    if snap:
        lines.append(snap)
    pend = [t for t in todos if t.get("status") != "done"]
    if pend:
        lines.append("未完成：" if zh else "Outstanding:")
        for t in pend[:10]:
            lines.append("#%s [%s] %s" % (t.get("id"), t.get("status", "?"), str(t.get("content") or "")[:80]))
        if len(pend) > 10:
            lines.append("...(+%d)" % (len(pend) - 10))
    else:
        lines.append("全部完成。" if zh else "All done.")
    return _finish("\n".join(lines))


async def handle_bg_command(text, platform, peer, lang="zh"):
    """S337：/wake=唤醒最早一张在途移交票据继续处理（单张，防连环起轮）；
    /bgstop=取消本会话全部移交（终止登记进程+销票）。"""
    zh = str(lang).lower().startswith("zh")
    first = (text or "").strip().lower().split()[0]
    try:
        from py import bg_task_ledger
    except Exception:
        return None
    conv = "im:%s:%s" % (platform, peer)
    ts = [t for t in bg_task_ledger.list_tickets()
          if t.get("conv") == conv or (t.get("peer_id") == peer and t.get("platform") == platform)]
    if not ts:
        return "当前会话没有在途后台移交任务（bg_handoff 登记后可用）。" if zh \
            else "No in-flight background handoff in this conversation."
    ts.sort(key=lambda t: t.get("created_at", 0))
    if first in _WAKE_ALIASES:
        return await bg_task_ledger.wake_ticket(ts[0]["id"], manual=True)
    if first in _BGSTOP_ALIASES:
        outs = []
        for t in ts:
            _ok, msg = await bg_task_ledger.cancel_ticket(t["id"], by="im")
            outs.append(msg)
        return "\n".join(outs)
    return None


def _provider_label(p):
    """无空格的模型标签：vendor/modelId（方便用户直接复制）。"""
    vendor = (p.get("vendor") or "").strip()
    mid = (p.get("modelId") or "").strip()
    return (vendor + "/" + mid) if vendor else mid


async def build_model_info_text(lang="zh"):
    """构建 IM /model 的回复文本（只读：当前模型 + 可用列表）。"""
    zh = str(lang).lower().startswith("zh")
    settings = await _load_settings_safe()
    providers = settings.get("modelProviders", []) or []
    cur_model = settings.get("model") or ""
    sel = settings.get("selectedProvider")
    cur_label = cur_model
    for p in providers:
        if p.get("id") == sel:
            cur_label = _provider_label(p) or cur_model
            break
    lines = [("当前模型：" if zh else "Current model: ") + (cur_label or ("未设置" if zh else "not set"))]
    listed = []
    for p in providers:
        label = _provider_label(p)
        if not (p.get("modelId") or ""):
            continue
        listed.append("- " + label)
    if listed:
        lines.append("可用模型：" if zh else "Available models:")
        lines.extend(listed)
    lines.append("（发送 /model 模型名 切换）" if zh else "(Send /model <name> to switch.)")
    return "\n".join(lines)


async def build_personality_info_text(lang="zh"):
    """构建 IM /personality 的回复文本（只读：当前人格 + 可用角色卡）。"""
    zh = str(lang).lower().startswith("zh")
    settings = await _load_settings_safe()
    ms = settings.get("memorySettings", {}) or {}
    memories = settings.get("memories", []) or []
    cur = None
    if ms.get("is_memory") and ms.get("selectedMemory"):
        for m in memories:
            if m.get("id") == ms.get("selectedMemory"):
                cur = m.get("name")
                break
    lines = [("当前人格：" if zh else "Current personality: ") + (cur or ("未启用" if zh else "none"))]
    names = [m.get("name") for m in memories if m.get("name")]
    if names:
        lines.append("可用角色卡：" if zh else "Available personalities:")
        lines.extend("- " + n for n in names)
    lines.append("（发送 /personality 名称 切换；/personality 未启用 可关闭）" if zh
                 else "(Send /personality <name> to switch; /personality none to disable.)")
    return "\n".join(lines)


def retry_hint(lang="zh"):
    zh = str(lang).lower().startswith("zh")
    return "重新生成仅在聊天界面可用。" if zh else "Retry is only available in the chat UI."


async def build_mode_info_text(lang="zh"):
    """构建 IM /plan /read /edit /yolo /cowork /goal 的回复文本（只读：当前模式 + 可用列表）。"""
    zh = str(lang).lower().startswith("zh")
    settings = await _load_settings_safe()
    cli = settings.get("CLISettings", {}) or {}
    engine = cli.get("engine", "local")
    key = {"local": "localEnvSettings", "ds": "dsSettings", "acp": "acpSettings"}.get(engine, "localEnvSettings")
    cur = (settings.get(key, {}) or {}).get("permissionMode", "default")
    lines = []
    if not cli.get("enabled"):
        lines.append("⚠ 电脑命令行控制未开启。" if zh else "⚠ Computer CLI control is not enabled.")
    lines.append(("当前模式：" if zh else "Current mode: ") + cur)
    lines.append("可用模式：" if zh else "Available modes:")
    lines.append("/plan /read /edit /yolo /wyolo /cowork /goal")
    lines.append("（需开启电脑命令行控制；切换请在聊天界面操作）" if zh
                 else "(Requires CLI control; switch in the chat UI.)")
    return "\n".join(lines)


# ==================== IM 切换类指令（/model、/personality 可切换全局设置） ====================
_PERSONALITY_OFF = {"未启用", "不启用", "关闭", "无", "none", "off", "disable", "disabled"}


def _command_arg(text):
    parts = (text or "").strip().split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


async def _save_and_broadcast(settings):
    from py.get_setting import save_settings
    await save_settings(settings)
    try:
        from py.ws_manager import ws_manager
        await ws_manager.broadcast_settings_update(settings)
    except Exception:
        pass


async def handle_model_command(text, lang="zh"):
    """IM /model：无参显示信息，有参切换全局模型（匹配忽略空格，支持 vendor/modelId）。"""
    zh = str(lang).lower().startswith("zh")
    arg = _command_arg(text)
    if not arg:
        return await build_model_info_text(lang)
    settings = await _load_settings_safe()
    providers = settings.get("modelProviders", []) or []
    q = arg.lower().replace(" ", "")
    target = None
    for p in providers:
        vendor = (p.get("vendor") or "").lower().replace(" ", "")
        mid = (p.get("modelId") or "").lower().replace(" ", "")
        if q and q in {mid, vendor, vendor + "/" + mid, vendor + ":" + mid}:
            target = p
            break
    if not target:
        for p in providers:
            mid = (p.get("modelId") or "").lower().replace(" ", "")
            if q and mid and q in mid:
                target = p
                break
    if not target:
        return (("未找到匹配的模型：" if zh else "No matching model: ") + arg)
    settings["model"] = target.get("modelId", "")
    settings["base_url"] = target.get("url", "")
    settings["api_key"] = target.get("apiKey", "")
    settings["selectedProvider"] = target.get("id")
    await _save_and_broadcast(settings)
    return (("已切换模型：" if zh else "Model switched: ") + _provider_label(target))


async def handle_personality_command(text, lang="zh"):
    """IM /personality：无参显示信息，有参切换全局人格（可切到未启用）。"""
    zh = str(lang).lower().startswith("zh")
    arg = _command_arg(text)
    if not arg:
        return await build_personality_info_text(lang)
    settings = await _load_settings_safe()
    ms = settings.get("memorySettings", {}) or {}
    if arg.strip().lower() in _PERSONALITY_OFF or arg.strip() in _PERSONALITY_OFF:
        ms["is_memory"] = False
        settings["memorySettings"] = ms
        await _save_and_broadcast(settings)
        return ("已关闭人格（未启用）。" if zh else "Personality disabled (none).")
    memories = settings.get("memories", []) or []
    q = arg.lower()
    target = None
    for m in memories:
        if (m.get("name") or "").lower() == q:
            target = m
            break
    if not target:
        for m in memories:
            if q and q in (m.get("name") or "").lower():
                target = m
                break
    if not target:
        return (("未找到匹配的角色卡：" if zh else "No matching personality: ") + arg)
    ms["is_memory"] = True
    ms["selectedMemory"] = target.get("id")
    settings["memorySettings"] = ms
    await _save_and_broadcast(settings)
    return (("已切换人格：" if zh else "Personality switched: ") + (target.get("name") or ""))


# ==================== IM 主动消息订阅指令（/sub、/unsub） ====================
async def handle_subscribe_command(platform, chat_id, subscribe: bool, lang="zh"):
    """IM /sub、/unsub：把当前会话 chat_id 加入 / 移出该平台的主动消息列表。

    - 持久化到 settings[<平台配置键>]["behaviorTargetChatIds"] 并广播；
    - 热更新行为引擎的 platform_targets，使其无需重启即时生效。
    仅支持具备主动消息能力的平台（见 PLATFORM_CONFIG_KEY），其余平台返回 None。
    """
    zh = str(lang).lower().startswith("zh")
    chat_id = str(chat_id) if chat_id is not None else ""
    if not chat_id:
        return None
    config_key = PLATFORM_CONFIG_KEY.get(platform)
    if not config_key:
        return None

    settings = await _load_settings_safe()
    bot_cfg = settings.get(config_key, {}) or {}
    targets = list(bot_cfg.get("behaviorTargetChatIds", []) or [])

    if subscribe:
        if chat_id in targets:
            return ("ℹ️ 本会话已在主动消息列表中。" if zh
                    else "ℹ️ This session is already in the proactive message list.")
        targets.append(chat_id)
        reply = (f"✅ 已将本会话加入主动消息列表：\n`{chat_id}`" if zh
                 else f"✅ Added this session to the proactive message list:\n`{chat_id}`")
    else:
        if chat_id not in targets:
            return ("ℹ️ 本会话不在主动消息列表中。" if zh
                    else "ℹ️ This session is not in the proactive message list.")
        targets = [t for t in targets if t != chat_id]
        reply = (f"✅ 已将本会话移出主动消息列表：\n`{chat_id}`" if zh
                 else f"✅ Removed this session from the proactive message list:\n`{chat_id}`")

    bot_cfg["behaviorTargetChatIds"] = targets
    settings[config_key] = bot_cfg
    await _save_and_broadcast(settings)

    try:
        from py.behavior_engine import global_behavior_engine
        global_behavior_engine.platform_targets[platform] = targets
    except Exception:
        pass

    return reply
