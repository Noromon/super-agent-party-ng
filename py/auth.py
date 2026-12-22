# -*- coding: utf-8 -*-
"""Local session-token kernel (M2 / audit X-1/X-2/X-10).

The server binds to loopback, but any local browser page (or DNS-rebound
domain) could otherwise drive state-changing endpoints. Defense layers here:
 - Origin guard: browser requests must originate from loopback origins.
 - Session token: generated at startup, persisted for the local Electron host
   and tests; same-origin pages bootstrap via GET /session_token (sets a
   SameSite=Lax cookie so fetch AND WebSocket handshakes carry it with zero
   frontend patching). Non-browser local clients may send X-SAP-Token header.
/v1 and /mcp outbound-facing surfaces require Bearer <MACHINE_TOKEN> by
default since S394 (opt out via externalApiRequireToken=false or
SAP_EXTERNAL_API_REQUIRE_TOKEN=0); dev escape hatch: SAP_DISABLE_TOKEN=1.
"""
import os
import secrets
from urllib.parse import urlparse

HEADER = "X-SAP-Token"
COOKIE = "sap_token"
TOKEN_FILE_NAME = ".session_token"

# Populated at import; file is written by lifespan once USER_DATA_DIR exists.
SESSION_TOKEN = os.environ.get("SAP_SESSION_TOKEN") or secrets.token_urlsafe(24)
# Machine token: stable identity for local non-browser clients (node
# extensions, headless API consumers); persisted, survives restarts.
MACHINE_TOKEN = os.environ.get("SAP_MACHINE_TOKEN") or ""
DISABLED = os.environ.get("SAP_DISABLE_TOKEN", "") == "1"

# M5：外联 API（/v1 OpenAI 兼容面、/mcp）免 token 开关。S394：默认改为
# **要求** Authorization: Bearer <MACHINE_TOKEN>（token 在数据目录
# .machine_token）——免 token + CORS * 曾让任意网页 drive-by 驱动全 agent
# 工具链（本机 RCE 级）。降级退出：settings.externalApiRequireToken=false
# 或环境变量 SAP_EXTERNAL_API_REQUIRE_TOKEN=0（LAN 脚本兼容，自担风险）。
EXTERNAL_TOKEN_FREE = os.environ.get("SAP_EXTERNAL_API_REQUIRE_TOKEN", "1") == "0"
_TOKENFREE_PREFIXES = ("/v1", "/mcp")

EXEMPT_PREFIXES = (
    "/v1",          # OpenAI-compatible external API (kept token-free by design)
    "/mcp",         # MCP mount (external clients)
    "/docs", "/redoc", "/openapi.json",
    "/session_token",
    "/health",
    "/favicon.ico",
)


def _token_match(got: str) -> bool:
    if not got:
        return False
    for valid in (SESSION_TOKEN, MACHINE_TOKEN):
        if valid and secrets.compare_digest(got, valid):
            return True
    return False


def token_ok(request) -> bool:
    got = request.headers.get(HEADER) or ""
    if not got:
        authz = request.headers.get("authorization") or ""
        if authz.lower().startswith("bearer "):
            # OpenAI 兼容客户端惯例；token-free 关闭后 /v1 /mcp 走此路
            got = authz[7:].strip()
    if not got:
        got = request.cookies.get(COOKIE, "")
    return _token_match(got)


def origin_ok(request) -> bool:
    """No Origin header (non-browser / same-origin GET nav) passes;
    if present it must be a loopback http(s) origin."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    try:
        u = urlparse(origin)
    except Exception:
        return False
    if u.scheme not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def host_ok(request) -> bool:
    """DNS-rebinding defense: domain-form Host only accepted for loopback
    names; IP-form Host (any, incl. LAN setups the user chose to expose)
    passes since browsers treat it as cross-origin-isolated anyway."""
    host = (request.headers.get("host") or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):
        hostpart = host[1:host.index("]")] if "]" in host else host[1:]
    elif host.count(":") == 1:
        hostpart = host.rsplit(":", 1)[0]
    else:
        hostpart = host
    if hostpart in ("127.0.0.1", "localhost", "::1"):
        return True
    try:
        import ipaddress
        ipaddress.ip_address(hostpart)
        return True
    except ValueError:
        return False


def ws_origin_ok(websocket) -> bool:
    """S394: cross-site WebSocket hijacking defense. Browsers always send
    Origin on WS handshakes; a foreign page (evil.com) must not ride the
    SameSite=Lax session cookie into /ws. No Origin (node clients, native
    tools, curl) keeps the local-client semantics and passes."""
    origin = websocket.headers.get("origin") or ""
    if not origin:
        return True
    try:
        u = urlparse(origin)
    except Exception:
        return False
    if u.scheme not in ("http", "https"):
        return False
    host = (u.hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1")


def ws_auth_ok(websocket) -> bool:
    """WebSocket handshakes carry the cookie automatically; non-browser local
    clients (node extensions, headless tools) send the X-SAP-Token header or
    use ?sap_token= . S394: foreign Origin is refused regardless of token."""
    if DISABLED:
        return True
    if not ws_origin_ok(websocket):
        return False
    got = websocket.query_params.get("sap_token") or ""
    if not got:
        got = websocket.headers.get("x-sap-token") or ""
    if not got:
        got = websocket.cookies.get(COOKIE, "")
    return _token_match(got)


# S394c-F4：点号豁免收紧为**静态资源扩展名白名单**——原“末段含点即豁免”
# 打穿 /uploaded_files/*（用户全部上传）、/tool_temp/*（执行产物）、/ext/*
# （扩展全源码）与 /api/extensions/{id}/node/{path}（带点=免 token 全方法
# HTTP 代理）。白名单外（.txt/.json/.machine_token/无扩展名等）一律要 token；
# 展示链（<img> 图片/媒体/字体/脚本）不受影响。
_STATIC_EXTS = frozenset({
    ".js", ".mjs", ".css", ".html", ".htm", ".map", ".wasm",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp", ".avif",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".mp4", ".webm", ".wav", ".ogg", ".m4a",
})


def is_exempt(path: str, static_ext_allowed=True) -> bool:
    if DISABLED:
        return True
    # 静态资源（StaticFiles 挂载面）按“最后一段=白名单扩展名”豁免。
    # 约定：动态 API 路由的最后一段禁止含点号；/ext 与 /api 子树内的
    # node 代理（.../node/...）虽带扩展名也必须走鉴权，单独排除。
    # S422a：该约定此前只是注释、无强制——DELETE /delete_audio/<x>.mp3 这类
    # 末段带白名单扩展名的状态变更 API 路由曾因此零鉴权（可任意删文件）。
    # static_ext_allowed 现由调用方（auth_guard 路由感知）在“本次请求命中
    # API 路由”时置 False/返回 False：命中 API 路由即禁止靠点号豁免，
    # 落到下方前缀逻辑（这些 API 路径不在豁免前缀内 → 强制鉴权）。
    # 默认 True 保持纯路径单测与静态挂载面口径不变。
    if path == "/":
        return True
    if path.startswith("/ext/") and "/node/" in path:
        return False
    if path.startswith("/api/extensions/") and "/node/" in path:
        return False
    # S423：外联面（/v1 OpenAI 兼容、/mcp）是 API 面、永不作为展示型静态资源
    # 出现——其免鉴权**只由 EXTERNAL_TOKEN_FREE 决定**，必须先于「末段点号=静态
    # 扩展名」豁免判定。否则形如 /mcp/x.mp3（/mcp 由 mcp.mount() 挂为子应用 Mount，
    # server._matches_api_route 只扫非 Mount 路由、看不见它）这类带白名单扩展名的
    # 外联路径，会在下方 S394 前缀 token 门前被 dot 检查抢先 return True，绕过
    # Bearer 要求。这里对这两个前缀直接按开关返回，dot/路由匹配都不得越权。
    for _tp in _TOKENFREE_PREFIXES:
        if path == _tp or path.startswith(_tp + "/"):
            return EXTERNAL_TOKEN_FREE
    last = path.rsplit("/", 1)[-1]
    if "." in last:
        import posixpath
        if posixpath.splitext(last)[1].lower() in _STATIC_EXTS:
            allowed = static_ext_allowed() if callable(static_ext_allowed) else static_ext_allowed
            if allowed:
                return True
            # 带白名单扩展名但命中 API 路由：不豁免，落前缀逻辑（强制鉴权）。
    for p in EXEMPT_PREFIXES:
        if path == p or path.startswith(p + "/"):
            if p in _TOKENFREE_PREFIXES and not EXTERNAL_TOKEN_FREE:
                return False
            return True
    return False


def path_under(path, roots) -> bool:
    """Realpath containment (X-6/X-7): candidate must live inside one of roots."""
    import os
    try:
        rp = os.path.realpath(str(path))
    except Exception:
        return False
    for r in roots:
        try:
            rr = os.path.realpath(str(r))
        except Exception:
            continue
        try:
            if os.path.commonpath([rp, rr]) == rr:
                return True
        except ValueError:
            continue
    return False


def write_token_file(data_dir) -> str:
    path = os.path.join(str(data_dir), TOKEN_FILE_NAME)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(SESSION_TOKEN)
    except OSError:
        pass
    return path


def ensure_machine_token(data_dir) -> str:
    """Load or first-run-generate the persistent local machine token."""
    global MACHINE_TOKEN
    if MACHINE_TOKEN:
        return MACHINE_TOKEN
    path = os.path.join(str(data_dir), ".machine_token")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                stored = f.read().strip()
            if stored:
                MACHINE_TOKEN = stored
                return MACHINE_TOKEN
    except OSError:
        pass
    MACHINE_TOKEN = secrets.token_urlsafe(32)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(MACHINE_TOKEN)
    except OSError:
        pass
    return MACHINE_TOKEN
