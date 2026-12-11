# -*- coding: utf-8 -*-
"""S373：会话附图 roster + save_message_image（写族工具）。

背景：agent 手抄附图消息里的长哈希 URL 不稳定——chat_endpoint 入口把
request.messages 的 image parts 扫成 roster 绑请求级 contextvar（与
approval_store IM 上下文同法），短引用 imgN/last/last_user/first/list
零手抄；完整引用（内部 URL/本机等价 URL/本机路径/data-URI/裸文件名）
与 view_images 同链校验。权限门：非本机 URL（局域网/公网）需
networkAccessSettings 任一开关打开。落盘完全对齐 edit_file_tool_local
家族：resolve_strict_path（防逃逸+GRANTS 区外授权）/父目录/.bak/原子写/
[OK]·[No-op]·[Error] 契约。
"""
import base64
import contextvars
import logging
import os
import re
import shutil
from urllib.parse import unquote, urlparse

from py.get_setting import UPLOAD_FILES_DIR, get_host, load_settings
from py import ephemeral as _eph  # S382：无痕轮写盘台账

_CONV_IMAGES = contextvars.ContextVar("sap_conv_images", default=None)

_EXT_BY_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
                "image/webp": "webp", "image/bmp": "bmp"}

_NET_HINT = ("设置→网络访问控制（允许本机等价 URL 或局域网 URL）任一开关打开后重试；"
             "或改用本机引用（附图内部 URL/本机路径/data-URI/roster 本机条目短引用）。")


def _local_hostnames():
    hosts = {"127.0.0.1", "localhost", "0.0.0.0", "::1"}
    try:
        h = str(get_host() or "").lower()
        if h:
            hosts.add(h)
    except Exception:
        pass
    try:
        import socket
        name = socket.gethostname().lower()
        hosts.add(name)
        ip = socket.gethostbyname(name)
        if ip:
            hosts.add(ip)
    except Exception:
        pass
    return hosts


def classify_image_source(url):
    """local|net——本机=data-URI/本机路径/裸文件名/内部上传路由/本机等价 URL；
    net=其余 http(s)（局域网与公网一律按 net 门控，粗闸前置于下游细链）。"""
    s = str(url or "").strip()
    low = s.lower()
    if low.startswith("data:"):
        return "local"
    if not (low.startswith("http://") or low.startswith("https://")):
        return "local"
    try:
        parsed = urlparse(s)
    except Exception:
        return "local"
    path = parsed.path or ""
    if "uploaded_files" in path or "tool_temp" in path:
        return "local"
    host = (parsed.hostname or "").lower()
    if host in _local_hostnames():
        return "local"
    return "net"


def bind_conversation_images(messages):
    """扫 request.messages 全部 image part 建 roster（消息序×消息内序=img1..N）。
    每请求一次；异常=空 roster（工具仍可走完整引用）。"""
    roster = []
    try:
        for mi, msg in enumerate(messages or []):
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            content = msg.get("content")
            parts = content if isinstance(content, list) else []
            texts = []
            if isinstance(content, str):
                if content.strip():
                    texts.append(content.strip())
            for p in parts:
                if isinstance(p, dict) and p.get("type") == "text":
                    t = str(p.get("text") or "").strip()
                    if t:
                        texts.append(t)
            for p in parts:
                if not isinstance(p, dict):
                    continue
                iu = p.get("image_url")
                url = ""
                if isinstance(iu, dict):
                    url = str(iu.get("url") or "")
                elif isinstance(iu, str):
                    url = iu
                if not url:
                    continue
                roster.append({
                    "role": role, "msg_index": mi,
                    "kind": classify_image_source(url),
                    "source": url,
                    "text": (texts[0][:40] if texts else ""),
                })
    except Exception as e:
        logging.getLogger("app").info(f"[ImageSaver] roster 扫描失败: {e!r}")
        roster = []
    for i, e in enumerate(roster):
        e["id"] = f"img{i + 1}"
    _CONV_IMAGES.set(roster)
    return roster


def _src_tail(source):
    s = str(source or "")
    if s.startswith("data:"):
        m = re.match(r"data:([^;,]+)", s)
        return "data-URI(%s)" % (m.group(1) if m else "?")
    try:
        base = os.path.basename(urlparse(s).path or "")
    except Exception:
        base = ""
    return (base or s)[:48]


def roster_text(roster=None):
    rs = roster if roster is not None else (_CONV_IMAGES.get() or [])
    if not rs:
        return ("[空清单] 本会话历史暂无附图——直接给完整引用（URL/data-URI/文件名/"
                "本机路径），或等用户附图后再试。")
    lines = ["会话附图清单（短引用：imgN / last / last_user / first）："]
    for e in rs:
        mark = "" if e["kind"] == "local" else "(联网)"
        txt = " 「%s」" % e["text"] if e.get("text") else ""
        lines.append(("%s = %s · msg#%d · %s%s %s" % (
            e["id"], e["role"], e["msg_index"], _src_tail(e["source"]), txt, mark)).rstrip())
    lines.append("用法：save_message_image(image='imgN', path='...')——(联网) 条目需网络访问控制开启。")
    return "\n".join(lines)


def _resolve_short(ref, roster):
    """imgN/last/last_user/first/list → roster 条目或 {"id":"list"} 哨兵；无匹配 None。"""
    s = str(ref or "").strip().lower()
    if not s:
        return None
    if s == "list":
        return {"id": "list"}
    if re.fullmatch(r"img\d{1,3}", s):
        n = int(s[3:])
        return roster[n - 1] if 1 <= n <= len(roster) else None
    if s == "last":
        return roster[-1] if roster else None
    if s in ("last_user", "user_last"):
        for e in reversed(roster):
            if e.get("role") == "user":
                return e
        return None
    if s == "first":
        return roster[0] if roster else None
    return None


def _magic_ok(raw):
    try:
        from py.vision_tools import _image_magic_ok
        return _image_magic_ok(raw[:16])
    except Exception:
        return bool(raw[:4])


async def _read_source_bytes(source):
    """完整引用 → (raw_bytes, ext)。内部 URL/本机路径查存在+大小；公网/局域网
    走 get_image_base64 下载链（SSRF/robots 原样）；data-URI 解码。"""
    s = str(source or "").strip()
    low = s.lower()
    if low.startswith("data:"):
        head, _, b64 = s.partition(",")
        mime = head[5:].split(";")[0] or "image/png"
        try:
            raw = base64.b64decode(b64)
        except Exception as e:
            raise ValueError("data-URI 解码失败: %r" % (e,))
        return raw, _EXT_BY_MIME.get(mime, "")
    if low.startswith(("http://", "https://")):
        parsed = urlparse(s)
        path = parsed.path or ""
        host = (parsed.hostname or "").lower()
        if ("uploaded_files" in path or "tool_temp" in path) and (
                host in ("", "127.0.0.1", "localhost", "0.0.0.0", "::1")
                or host == str(get_host() or "").lower()):
            fname = os.path.basename(unquote(path))
            fpath = os.path.join(UPLOAD_FILES_DIR, fname)
            if not os.path.isfile(fpath) or os.path.getsize(fpath) == 0:
                raise ValueError("内部图片不存在或为 0 字节: %s" % fname)
            with open(fpath, "rb") as f:
                return f.read(), os.path.splitext(fname)[1].lstrip(".").lower()
        from py.llm_tool import get_image_base64, sniff_media_type_from_base64
        b64 = await get_image_base64(s)
        if not b64:
            raise ValueError("图片读取失败或为空")
        raw = base64.b64decode(b64)
        return raw, _EXT_BY_MIME.get(sniff_media_type_from_base64(b64) or "", "")
    # 本机路径 / 裸文件名
    cand = [s]
    if not os.path.isabs(s) and not re.match(r"^[a-zA-Z]:[\\/]", s):
        cand.append(os.path.join(UPLOAD_FILES_DIR, s))
        cand.append(os.path.join(UPLOAD_FILES_DIR, os.path.basename(s)))
    for p in cand:
        p2 = os.path.abspath(os.path.expanduser(p))
        if os.path.isfile(p2) and os.path.getsize(p2) > 0:
            with open(p2, "rb") as f:
                return f.read(), os.path.splitext(p2)[1].lstrip(".").lower()
    raise ValueError("文件不存在或为 0 字节: %s" % s[:80])


async def save_message_image(image: str, path: str) -> str:
    """S373：把本会话附图的源文件存到指定路径（写族，同 edit_file_tool_local 家族）。

    image：短引用（imgN/last/last_user/first/list）或完整引用（内部 URL/公网/
    局域网 URL/本机路径/data-URI/裸文件名）。path：绝对或工作区相对（区外走
    path_scope GRANTS 审批）。非本机 URL 需网络访问控制任一开关开启。
    """
    roster = _CONV_IMAGES.get() or []
    ref = str(image or "").strip()
    hit = _resolve_short(ref, roster)
    if hit is not None and hit.get("id") == "list":
        return roster_text(roster)
    if hit is not None:
        source = hit["source"]
        src_desc = "%s·%s·%s" % (hit["id"], hit["role"], _src_tail(source))
        kind = hit["kind"]
    else:
        source = ref
        src_desc = _src_tail(ref) or ref[:60]
        kind = classify_image_source(ref)
    if not source:
        return ("[Error] image 为空——给短引用（imgN/last/last_user/first/list）"
                "或完整引用（URL/data-URI/文件名/本机路径）")
    if kind == "net":
        st = await load_settings()
        nas = (st or {}).get("networkAccessSettings") or {}
        if not (nas.get("allowLocalEquivalentUrls") or nas.get("allowLanUrls")):
            return ("[Error] %s 为非本机 URL——需联网权限开启：%s" % (src_desc, _NET_HINT))
    try:
        raw, ext = await _read_source_bytes(source)
    except Exception as e:
        return "[Error] 图片源读取失败（%s）：%s" % (src_desc, e)
    if not raw:
        return "[Error] 图片源为空字节（%s）" % src_desc
    if not _magic_ok(raw):
        return "[Error] 首字节非图片魔数（疑似 HTML/污染文件：%s）" % src_desc
    dest = str(path or "").strip().strip("<>")
    if not dest:
        return "[Error] path 为空——给目标文件路径（绝对或工作区相对）"
    if not os.path.splitext(dest)[1] and ext:
        dest = "%s.%s" % (dest, ext)  # S373：扩展名自动补全
    try:
        from py.cli_tool import _get_current_cwd, resolve_strict_path
        cwd = await _get_current_cwd()
        target = resolve_strict_path(cwd, dest, check_symlink=True)
        os.makedirs(str(target.parent), exist_ok=True)
        backup_msg = ""
        if target.exists():
            if target.read_bytes() == raw:
                return ("[No-op] '%s' 已是同一张图（%d 字节）；无需重写，勿重发此调用。"
                        % (dest, len(raw)))
            try:
                bak = target.with_suffix(target.suffix + ".bak")
                shutil.copy2(str(target), str(bak))
                _eph.track(str(bak))  # S382：无痕轮备份件登记台账
                backup_msg = "（备份 %s）" % bak.name
            except Exception:
                backup_msg = ""
        tmp = target.with_suffix(target.suffix + ".tmp.%s" % os.urandom(3).hex())
        with open(str(tmp), "wb") as f:
            f.write(raw)
        os.replace(str(tmp), str(target))
        _eph.track(str(target))  # S382：无痕轮落盘图登记台账
    except Exception as e:
        return "[Error] 落盘失败（%s → %s）：%s" % (src_desc, dest, e)
    return ("[OK] Saved '%s' → '%s'（%d 字节%s）%s。本调用只落盘了这一张图——"
            "继续后续任务步骤并核验结果。" % (
                src_desc, str(target), len(raw),
                (", " + ext) if ext else "", backup_msg))
