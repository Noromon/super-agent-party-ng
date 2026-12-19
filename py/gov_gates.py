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
# music_get_info/task_*/calendar_*/pomodoro_status/history/translate）豁免。
ISLAND_ASK = frozenset({
    "island_clipboard_list", "island_clipboard_get", "island_clipboard_write",
    "island_clipboard_clear",
    "island_pomodoro_start", "island_pomodoro_pause", "island_pomodoro_stop",
    "island_music_play", "island_music_pause", "island_music_next",
    "island_music_prev", "island_music_set_volume",
    "island_weather_set_city",
})

_URL_HOST_RE = re.compile(r"https?://([^/\s'\"\\?#]+)", re.I)
_PORT_RE = re.compile(r":\d+$")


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


def host_is_private(host):
    host = _PORT_RE.sub("", str(host or "").split("@")[-1].strip().lower())
    if not host:
        return False
    if host in ("localhost", "localhost.localdomain"):
        return True
    if host.endswith(".local") or host.endswith(".lan") or host == socket.gethostname().lower():
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return _resolve_private(host)


def script_hits_private(script_code):
    return any(host_is_private(h) for h in _URL_HOST_RE.findall(script_code or ""))


def evaluate_gate(script_code, page_url):
    """R2（后者方案）：仅当目标涉本机/私网时送审——页面 origin 私网，
    或脚本字面量含私网 URL（相对 fetch 随 origin 判定）。"""
    m = re.match(r"\s*https?://([^/\s]+)", str(page_url or ""), re.I)
    if m and host_is_private(m.group(1)):
        return True
    return script_hits_private(script_code)


def s393_gate(tool_name, tool_params, settings, page_url=""):
    """命中返回 reason 字符串；未命中 None。三闸唯一入口（precheck 用）。"""
    tp = tool_params or {}
    if tool_name == "update_workspace_settings":
        d = loosens_mode(tp, settings)
        if d:
            return "模型请求放松权限模式：" + "; ".join(d)
        return None
    if tool_name == "evaluate_script":
        if evaluate_gate(tp.get("script_code", ""), page_url):
            return "页面脚本指向本机/私网（登录态浏览器=任意本机 API）"
        return None
    if island_ask(tool_name):
        return "灵动岛状态/隐私工具（防自启番茄钟/翻剪贴板类事故）"
    return None


def always_downgrade(tool_name, tool_params, settings):
    """S393：治理类审批只许一次性——always 降 once（不落盘永久豁免）。"""
    if tool_name == "update_workspace_settings":
        return any(k in (tool_params or {}) for k, _ in _MODE_ARG_KEYS)
    if tool_name == "evaluate_script":
        return True
    return island_ask(tool_name)


def log_gate(tool_name, reason):
    logging.getLogger("app").info(f"[Permission] S393 gate '{tool_name}': {reason}")
