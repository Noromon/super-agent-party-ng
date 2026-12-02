
import logging
import json
import os
import threading
from pathlib import Path

# T-10：.party/config.json 的读-改-写并发保护（"始终允许"并发点击
# 互覆盖丢白名单）。进程级单锁——写入频率极低，无需按 cwd 细分。
_PROJECT_CONFIG_LOCK = threading.Lock()

def _get_project_config_path(cwd: str) -> Path:
    """获取 .party/config.json 的路径"""
    return Path(cwd) / ".party" / "config.json"

def is_tool_allowed_by_project_config(cwd: str, tool_name: str) -> bool:
    """
    检查项目级配置文件中是否已允许该工具
    """
    if not cwd:
        return False
    
    config_path = _get_project_config_path(cwd)
    if not config_path.exists():
        return False
        
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            allowed_tools = data.get("allowed_tools", [])
            return tool_name in allowed_tools
    except Exception as e:
        logging.getLogger("app").info(f"[Config Error] Failed to read .party config: {e}")
        return False

def add_tool_to_project_config(cwd: str, tool_name: str):
    """
    将工具添加到项目级允许列表中 (创建 .party/config.json)
    """
    if not cwd:
        return
        
    config_path = _get_project_config_path(cwd)
    party_dir = config_path.parent
    
    # 1. 确保文件夹存在
    if not party_dir.exists():
        party_dir.mkdir(parents=True, exist_ok=True)
        # 在 Windows 上隐藏文件夹 (可选)
        try:
            import ctypes
            FILE_ATTRIBUTE_HIDDEN = 0x02
            ctypes.windll.kernel32.SetFileAttributesW(str(party_dir), FILE_ATTRIBUTE_HIDDEN)
        except:
            pass

    # 2/3) 读-改-写同一临界区 + 原子替换（T-10）
    with _PROJECT_CONFIG_LOCK:
        data = {"allowed_tools": []}
        if config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                pass

        if tool_name not in data.get("allowed_tools", []):
            if "allowed_tools" not in data:
                data["allowed_tools"] = []
            data["allowed_tools"].append(tool_name)

        tmp_path = str(config_path) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, config_path)


# ==================== S355: shell 前缀白名单（allowed_commands） ====================
# opencode 对齐：shell "总是允许"只记被批命令的子命令前缀，不记整工具名。
# 与 allowed_tools 并存：存量整项授权不静默收窄（面板/移除走 allowed_tools）。

def get_allowed_commands(cwd: str, tool_name: str) -> list:
    """读 allowed_commands[tool] 前缀表（无配置=空表=不额外放行）。"""
    if not cwd:
        return []
    config_path = _get_project_config_path(cwd)
    if not config_path.exists():
        return []
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return list((data.get("allowed_commands") or {}).get(tool_name) or [])
    except Exception as e:
        logging.getLogger("app").info(f"[Config Error] Failed to read .party config: {e}")
        return []


def add_commands_to_project_config(cwd: str, tool_name: str, prefixes: list):
    """把子命令前缀并入 allowed_commands[tool]（去重；同锁临界区+原子替换）。"""
    if not cwd or not prefixes:
        return
    config_path = _get_project_config_path(cwd)
    party_dir = config_path.parent
    if not party_dir.exists():
        party_dir.mkdir(parents=True, exist_ok=True)
    with _PROJECT_CONFIG_LOCK:
        data = {}
        if config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                pass
        cmds = data.setdefault("allowed_commands", {})
        cur = cmds.setdefault(tool_name, [])
        for p in prefixes:
            p = str(p or "").strip().lower()
            if p and p not in cur:
                cur.append(p)
        tmp_path = str(config_path) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, config_path)


def get_project_config_data(cwd: str) -> dict:
    """S324 授权管理面板：读 allowed_tools/allowed_dirs（无配置=双空表）。"""
    if not cwd:
        return {"allowed_tools": [], "allowed_dirs": []}
    config_path = _get_project_config_path(cwd)
    if not config_path.exists():
        return {"allowed_tools": [], "allowed_dirs": []}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logging.getLogger("app").info(f"[Config Error] Failed to read .party config: {e}")
        return {"allowed_tools": [], "allowed_dirs": []}
    return {"allowed_tools": list(data.get("allowed_tools") or []),
            "allowed_dirs": list(data.get("allowed_dirs") or [])}


def _remove_from_project_config(cwd: str, field: str, value: str) -> bool:
    """S324：从白名单移除一项（锁内读-改-写+原子替换，T-10 同款）。返回是否有变更。"""
    if not cwd or not value:
        return False
    config_path = _get_project_config_path(cwd)
    if not config_path.exists():
        return False
    with _PROJECT_CONFIG_LOCK:
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return False
        items = data.get(field) or []
        def _hit(v, item):
            # S361 v2：dict 项按 path 字段匹配；旧串项按值匹配
            ip = item.get("path") if isinstance(item, dict) else item
            return str(ip or "") == str(value)
        if not any(_hit(value, it) for it in items):
            return False
        data[field] = [v for v in items if not _hit(value, v)]
        tmp_path = str(config_path) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, config_path)
    logging.getLogger("app").info(f"[Permission] S324 revoked {field}: {value!r} ({cwd})")
    return True


def remove_tool_from_project_config(cwd: str, tool_name: str) -> bool:
    return _remove_from_project_config(cwd, "allowed_tools", tool_name)


def remove_dir_from_project_config(cwd: str, target_dir: str) -> bool:
    from py.path_scope import path_norm
    return _remove_from_project_config(cwd, "allowed_dirs", path_norm(target_dir))


# ==================== S153: 目录级白名单（allowed_dirs） ====================
# 与 allowed_tools 相互独立：工具"总是允许"永远绕不过路径门（opencode
# external_directory 语义）。匹配=前缀+分隔符边界（path_within，normcase）。
# S361 v2：项=旧串（全能力 rwd，向后兼容）或 {"path":..., "caps":"r|w|d"}。

def _dir_entry_path(e):
    return e.get("path") if isinstance(e, dict) else e


def _dir_entry_caps(e):
    return str(e.get("caps") or "rwd") if isinstance(e, dict) else "rwd"


def is_dir_allowed_by_project_config(cwd: str, target_dir: str, cap: str = None) -> bool:
    if not cwd or not target_dir:
        return False
    from py.path_scope import path_within
    config_path = _get_project_config_path(cwd)
    if not config_path.exists():
        return False
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            allowed_dirs = data.get("allowed_dirs", []) or []
        return any(path_within(target_dir, _dir_entry_path(d))
                   and (cap is None or cap in _dir_entry_caps(d))
                   for d in allowed_dirs)
    except Exception as e:
        logging.getLogger("app").info(f"[Config Error] Failed to read .party config: {e}")
        return False


def add_dirs_to_project_config(cwd: str, dirs, caps: str = "rwd"):
    """把目录（str 或 list[str]）永久加入项目 allowed_dirs（读-改-写同一临界区+原子替换，T-10 同款）。
    S361：新项写 v2 形态 {path, caps}；同 path 的旧 v1 串项存在则不重复追加。"""
    if not cwd or not dirs:
        return
    if isinstance(dirs, str):
        dirs = [dirs]
    from py.path_scope import path_norm
    config_path = _get_project_config_path(cwd)
    party_dir = config_path.parent
    if not party_dir.exists():
        party_dir.mkdir(parents=True, exist_ok=True)
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(party_dir), 0x02)
        except Exception:
            pass

    with _PROJECT_CONFIG_LOCK:
        data = {"allowed_tools": []}
        if config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                pass
        allowed = data.setdefault("allowed_dirs", [])
        have = {str(_dir_entry_path(x) or "") for x in allowed}
        for d in dirs:
            dn = path_norm(d)
            if dn and dn not in have:
                allowed.append({"path": dn, "caps": caps or "rwd"})
                have.add(dn)
        tmp_path = str(config_path) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(tmp_path, config_path)