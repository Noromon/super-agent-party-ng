# -*- coding: utf-8 -*-
"""S355（对齐 opencode shell 审批粒度）：shell "总是允许"从前缀落库与校验。

旧语义：批复 shell 一次 → allowed_tools 存整工具名 = 任意命令全开（全链路
最粗权限洞）。opencode：按控制操作符拆子命令，always 只存子命令前缀
（如 "git commit"）。存储位 .party/config.json 的 allowed_commands:
{tool: [prefix,...]}；与 allowed_tools 并存——存量整项授权不静默收窄。
"""
import os
import shlex

SHELL_TOOLS = {"shell_tool_local", "shell_tool_wsl", "docker_sandbox"}

# 复杂结构（命令替换/重定向替换）直接判不可解析 → fail-closed 送审
_COMPLEX = ("`", "$(", "<(", ">(")


def split_subcommands(command):
    """按 && || ; | ( ) 拆段。返回 list[list[token]]；引号不闭合/复杂结构 → None。"""
    s = str(command or "").strip()
    if not s:
        return None
    for ch in _COMPLEX:
        if ch in s:
            return None
    try:
        lexer = shlex.shlex(s, posix=(os.name != "nt"), punctuation_chars=True)
        tokens = list(lexer)
    except ValueError:
        return None
    segs, cur = [], []
    for t in tokens:
        if t in ("&&", "||", ";", "|", "(", ")"):
            if cur:
                segs.append(cur)
                cur = []
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    return segs or None


def command_prefix(tokens):
    """子命令 token → 前缀键：剥 env 赋值前缀（FOO=bar cmd），取前两 token，小写。"""
    toks = list(tokens)
    while toks and "=" in toks[0] and not toks[0].startswith(("-", ".", "/")):
        toks = toks[1:]
    # sudo 是提权而非实现细节：不剥，让 "sudo xx" 单独成前缀送审
    return " ".join(toks[:2]).lower() if toks else None


def command_prefixes_for(command):
    """落库形态：本轮命令全部子命令的前缀列表；不可解析 → None（调用方兜底）。"""
    segs = split_subcommands(command)
    if not segs:
        return None
    out = []
    for seg in segs:
        p = command_prefix(seg)
        if not p:
            return None
        if p not in out:
            out.append(p)
    return out or None


def command_allowed(command, allowed_prefixes) -> bool:
    """全部子命令前缀都命中白名单才 True；任一段不可解析/未命中 → False。"""
    allowed = {str(p).strip().lower() for p in allowed_prefixes or [] if str(p).strip()}
    if not allowed:
        return False
    segs = split_subcommands(command)
    if not segs:
        return False
    for seg in segs:
        p = command_prefix(seg)
        if not p or p not in allowed:
            return False
    return True
