# -*- coding: utf-8 -*-
"""S85-D：代理配置统一解析与进程级应用。

代理栏接受 http:// https:// socks4:// socks4a:// socks5:// socks5h://
或裸 host:port（默认按 http 代理处理）。normalize 永不抛异常——
无法识别的形态返回 None 并记一条 warning，保证"代理栏填什么都不炸"。

应用三层：
1. env 注入（apply_env_proxy）：**仅 http/https 型**（S87——socks:// 入 env 会让
   httpx trust_env 默认 True 的裸构造点在构造期炸）；none 模式清空，避免陈旧 env。
2. 显式接线（socks 唯一通道）：primp(DDG) 构造参数；aiohttp ProxyConnector；
   web_search 各 requests 点显式 proxies=requests_proxies(settings, url)。
3. SSRF 防护感知（net_guard/load_files/llm_tool/web_search 调用点）：
   代理链激活时域名跳过本地 DNS 预判定（fake-ip/污染解析会误杀），
   字面 IP 与 198.18.0.0/15 永久放行的判定不变。
"""
import ipaddress
import logging
import os
import re
from urllib.parse import urlparse

SUPPORTED_SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
_BARE_RE = re.compile(r"^[A-Za-z0-9_\-.]+:\d{1,5}$")

NO_PROXY_DEFAULT = ("localhost,127.0.0.1,::1,10.0.0.0/8,"
                    "172.16.0.0/12,192.168.0.0/16,169.254.0.0/16")

NET_ERR_HINT = ("【网络提示】目标不可达：可能是本地 DNS 被污染（fake-ip/黑洞解析）"
                "或代理未生效。建议在 设置→系统→代理 填写 socks5h://127.0.0.1:<端口>"
                "（远端解析，绕开本地 DNS）或 http://127.0.0.1:<端口>，"
                "也可检查代理软件是否开启对应协议端口。")

_NET_ERR_TOKENS = ("ConnectError", "ConnectTimeout", "ReadTimeout", "TimeoutError",
                   "ProxyError", "SSLError", "ClientConnectorError", "ClientOSError",
                   "ConnectionRefused", "NetworkError")


def normalize_proxy_url(raw, warn=True):
    """任意用户输入 → 规范代理 URL 或 None。永不 raise。"""
    log = logging.getLogger("app")
    if raw is None:
        return None
    url = str(raw).strip().strip('"\'').strip()
    if not url:
        return None
    if "://" not in url:
        if _BARE_RE.match(url):
            url = "http://" + url
        else:
            if warn:
                log.warning(f"[Proxy] 无法识别的代理地址，已忽略: {raw!r}")
            return None
    try:
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        _ = parsed.port  # 非法端口在这里抛 ValueError → 走下方 warning+None
    except ValueError:
        if warn:
            log.warning(f"[Proxy] 无法识别的代理地址，已忽略: {raw!r}")
        return None
    if scheme not in SUPPORTED_SCHEMES or not parsed.hostname:
        if warn:
            log.warning(f"[Proxy] 不支持的代理协议/缺主机名，已忽略: {raw!r}"
                        f"（支持 {', '.join(SUPPORTED_SCHEMES)}）")
        return None
    try:
        netloc = parsed.netloc
    except Exception:
        return None
    return f"{scheme}://{netloc}"


def is_literal_ip(host):
    try:
        ipaddress.ip_address(host or "")
        return True
    except ValueError:
        return False


def mask_proxy_url(url):
    """S239：日志脱敏——去掉代理 URL 里的 user:pass@ 凭据段。"""
    if not url:
        return url
    return re.sub(r"://[^/@]+@", "://***@", str(url))


def bypass_list(settings):
    """S239：systemSettings.proxyBypass 自定义直连白名单（逗号/分号/空白分隔，
    附加语义=永远叠加在默认内网直连之上）。返回规范化小写条目，永不 raise。"""
    try:
        raw = str(((settings or {}).get("systemSettings", {}) or {})
                  .get("proxyBypass") or "")
        out = []
        for item in re.split(r"[,;\s]+", raw):
            item = item.strip().lower().lstrip("*.").rstrip(".")
            if item:
                out.append(item)
        return out
    except Exception:
        return []


def host_in_bypass(host, items):
    """S239：目标主机命中自定义白名单？条目语义=域名后缀（example.com 同时匹配
    *.example.com）；含 '/' 的条目按 CIDR 只匹配字面 IP。永不 raise。"""
    try:
        if not host or not items:
            return False
        host = str(host).lower().rstrip(".")
        for it in items:
            if "/" in it:
                try:
                    if ipaddress.ip_address(host) in ipaddress.ip_network(it, strict=False):
                        return True
                except ValueError:
                    continue
            elif it == host or host.endswith("." + it):
                return True
    except Exception:
        return False
    return False


def proxy_bypass_rules(settings):
    """S239：自定义白名单 → 下发 Electron 的逗号串（''=仅用内置内网规则）。"""
    return ",".join(bypass_list(settings))


def host_is_self(host) -> bool:
    """S387：目标是否本机（localhost / 本机主机名及其短形式）。自建引擎的
    base_url 常写主机名字面量（DESKTOP-XXX:1234），字面 IP 判定会漏。"""
    try:
        if not host:
            return False
        h = str(host).lower().strip("[]").rstrip(".")
        if h == "localhost" or h.endswith(".localhost"):
            return True
        import socket
        hn = str(socket.gethostname() or "").lower().rstrip(".")
        return bool(hn) and (h == hn or h == hn.split(".")[0])
    except Exception:
        return False


def host_prefers_direct(host, bypass_items=()) -> bool:
    """S387：目标应否直连（绕开代理）——回环/RFC1918/link-local/未指定字面
    IP、本机、自定义 proxyBypass 白名单命中 → True；公网 IP/域名 False。
    本机引擎流量绝不允许进代理隧道（S387 事故：2MB 多模态请求被 socks5
    拖成 ~220s，引擎端呈现"根本没收到请求"）。永不 raise。"""
    try:
        if not host:
            return False
        if host_is_self(host):
            return True
        h = str(host).lower().strip("[]").rstrip(".")
        if is_literal_ip(h):
            ip = ipaddress.ip_address(h)
            if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified:
                return True
        return host_in_bypass(h, bypass_items or ())
    except Exception:
        return False


def http_ua(settings, default=""):
    """S88：全局抓取 User-Agent。systemSettings.httpUserAgent 非空 → 覆盖
    抓取/搜索族的 UA（DDG/jina/searxng/markdown.new/网页与图片下载/robots）；
    留空返回 default（各站保持原行为，零变更）。"""
    try:
        ua = str(((settings or {}).get("systemSettings", {}) or {})
                 .get("httpUserAgent") or "").strip()
        return ua or default
    except Exception:
        return default


def _system_proxy_probe():
    """system 模式下探测"真代理"是否存在：env 优先，其次 Windows WinINET。"""
    log = logging.getLogger("app")
    for k in ("ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY"):
        v = os.environ.get(k) or os.environ.get(k.lower())
        n = normalize_proxy_url(v, warn=False)
        if n:
            return n
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            if winreg.QueryValueEx(k, "ProxyEnable")[0] == 1:
                srv = winreg.QueryValueEx(k, "ProxyServer")[0]
                return normalize_proxy_url(
                    srv if "://" in srv else f"http://{srv}", warn=False)
    except Exception as e:
        log.info(f"[Proxy] 系统代理探测失败（按无代理处理）: {e}")
    return None


def active_proxy(settings):
    """当前生效出口代理（已规范化）或 None。永不 raise。"""
    try:
        ss = (settings or {}).get("systemSettings", {}) or {}
        mode = str(ss.get("proxyMode") or "").lower()
        raw_proxy = ss.get("proxy", "")
        if mode == "manual":
            return normalize_proxy_url(raw_proxy)
        if mode == "" and str(raw_proxy or "").strip():
            # 兼容旧库（无 proxyMode 字段）：填了 proxy 即按 manual 透传，
            # 与 S85 之前行为一致，升级用户代理不静默失效。
            return normalize_proxy_url(raw_proxy)
        if mode == "system":
            return _system_proxy_probe()
    except Exception as e:
        logging.getLogger("app").warning(f"[Proxy] active_proxy 异常: {e}")
    return None


# ---------------------------------------------------------------------------
# S424：agent 联网工具/浏览器的代理出口与「基建」（LLM/模型 API、provider API）
# 完全分开配置——各自独立的代理地址（systemSettings.agentProxy）与模式
# （systemSettings.agentProxyMode）。基建侧继续用 active_proxy（proxyMode 不变）。
# ---------------------------------------------------------------------------
AGENT_PROXY_MODES = ("force", "optin", "direct")


def agent_proxy(settings):
    """agent 工具独立代理地址（systemSettings.agentProxy），已规范化。
    与基建 systemSettings.proxy 互不影响；未填/非法 → None。永不 raise。"""
    try:
        return normalize_proxy_url(
            ((settings or {}).get("systemSettings", {}) or {}).get("agentProxy", ""))
    except Exception:
        return None


def agent_proxy_mode(settings):
    """agent 工具代理挡位：force（默认/迁移）/optin（配置但不强制）/direct。
    非法值归一为 force（最保守=保持既有强制语义）。永不 raise。"""
    try:
        m = str(((settings or {}).get("systemSettings", {}) or {})
                .get("agentProxyMode") or "").strip().lower()
    except Exception:
        return "force"
    return m if m in AGENT_PROXY_MODES else "force"


def tool_egress(settings, use_proxy=False):
    """agent 联网工具/浏览器本次调用的出口代理 URL 或 None。永不 raise。

    agentProxyMode：
      - direct：永远直连（use_proxy 也忽略）。
      - optin：默认直连；仅当本次调用 use_proxy=true 才走独立 agentProxy。
      - force（默认/迁移安全）：优先独立 agentProxy；未填则回退基建 active_proxy
        （=改造前行为，老库零破坏）。

    基建流量（global_http_client/pollinations/comfyui/openai_image/island/provider）
    不走本函数，继续用 active_proxy。"""
    try:
        mode = agent_proxy_mode(settings)
        if mode == "direct":
            return None
        ap = agent_proxy(settings)
        if mode == "optin":
            return ap if use_proxy else None
        # force：独立 agentProxy 优先，缺省回退基建 active_proxy
        return ap or active_proxy(settings)
    except Exception:
        return None


def tool_requests_proxies(settings, target_url=None, use_proxy=False):
    """requests 风格 proxies dict（agent 工具族）。目标本机/私网/白名单 → 直连。"""
    px = tool_egress(settings, use_proxy)
    if not px:
        return None
    if target_url:
        try:
            host = urlparse(target_url).hostname
        except Exception:
            host = None
        if host and host_prefers_direct(host, bypass_list(settings)):
            return None
    return {"http": px, "https": px}


def requests_proxies(settings, target_url=None):
    """requests 风格 proxies dict。目标为本机/字面私网 IP 时直连。"""
    px = active_proxy(settings)
    if not px:
        return None
    if target_url:
        try:
            host = urlparse(target_url).hostname
        except Exception:
            host = None
        if host:
            if host == "localhost" or is_literal_ip(host):
                try:
                    ip = ipaddress.ip_address(host)
                except ValueError:
                    ip = None
                if ip is None or ip.is_private or ip.is_loopback \
                        or ip.is_link_local or ip.is_unspecified:
                    return None
            # S239：自定义 proxyBypass 白名单（附加于默认内网直连之上）→ 直连
            if host_in_bypass(host, bypass_list(settings)):
                return None
    return {"http": px, "https": px}


def apply_env_proxy(settings):
    """按代理模式写/清进程 env（manual=注入，system=探测到则注入，none=清除）。

    S87：SOCKS 型绝不入 env——httpx trust_env 默认 True 的裸构造点（全仓 20+ 处
    AsyncOpenAI 回连本地 LLM）会在**构造期**建 SOCKS transport：缺 socksio 直接
    ImportError，装上也会让本地回连被迫绕代理软件。socks 只走显式通道
    （DDG/primp、aiohttp ProxyConnector、requests 显式 proxies 接线点）。
    """
    px = active_proxy(settings)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(k, None)
    if px and px.split("://", 1)[0] in ("http", "https"):
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                  "http_proxy", "https_proxy", "all_proxy"):
            os.environ[k] = px
        # S239：NO_PROXY=默认内网段+自定义 proxyBypass（附加语义）
        extra = ",".join(bypass_list(settings))
        no_proxy = NO_PROXY_DEFAULT + ("," + extra if extra else "")
        os.environ.setdefault("NO_PROXY", no_proxy)
        os.environ.setdefault("no_proxy", no_proxy)
    elif px:
        logging.getLogger("app").info(
            f"[Proxy] {px.split('://', 1)[0]}:// 型代理不注入 env"
            "（防 httpx 构造期炸/本地回连绕行），仅显式接线点生效")
    return px


def net_error_hint(exc):
    """网络类异常附加提示文案；非网络类返回空串。"""
    try:
        name = type(exc).__name__
        msg = str(exc)
    except Exception:
        return ""
    if any(t in name for t in _NET_ERR_TOKENS) \
            or "getaddrinfo failed" in msg or "Connection refused" in msg \
            or "error sending request for url" in msg \
            or "Cannot connect to host" in msg:
        return "\n" + NET_ERR_HINT
    return ""
