# -*- coding: utf-8 -*-
"""M5-XMPP 第九 bot 通道（收编 xmpp-bridge 扩展，直连 /v1 agent 内核）。

家族结构照搬 TelegramClient：memoryList + AsyncOpenAI 自调用本机 /v1
（asyncToolsID/fileLinks/is_app_bot 契约）+ 分隔符分段发送。
XMPP 侧：slixmpp（TCP 5222 / TLS 5223；wss 传输不支持并给出明确报错）、
XEP-0066 OOB 与内联 base64 收图、XEP-0363 HTTP Upload + SIMS 发图。
安全：外发本地图片仅限 UPLOAD_FILES_DIR / TOOL_TEMP_DIR / KB_DIR 围栏内；
扩展的 local-image?path= 任意文件读 fallback 已废除（上传失败只发文字，
S72 起附具体原因；363 服务多候选重试、CA 证书直放、同指纹证书免复审）。
"""
import asyncio
import base64
import logging
import os
import re
import time
import uuid
from typing import Dict, List, Optional
from urllib.parse import urlparse

import aiohttp
import slixmpp
from openai import AsyncOpenAI
from slixmpp.xmlstream import ET

from py.internal_api import internal_token  # S394d: 自调用带真凭据
from py.behavior_engine import BehaviorItem
from py import xmpp_trust
from py.auth import path_under
from py import get_setting as gs_mod
from py import im_chain
from py.get_setting import (KB_DIR, TOOL_TEMP_DIR, UPLOAD_FILES_DIR,
                            get_port, load_settings)

UPLOAD_NS = "urn:xmpp:http:upload:0"
SIMS_NS = "urn:xmpp:sims:1"
REF_NS = "urn:xmpp:reference:0"
FT_NS = "urn:xmpp:jingle:apps:file-transfer:5"
OOB_NS = "jabber:x:oob"
DISCO_ITEMS_NS = "http://jabber.org/protocol/disco#items"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
# 表示“该候选 JID 上没有 363 服务”的 stanza 错误条件：换下一个候选；全中才判服务器缺失
NO_SERVICE = frozenset(("service-unavailable", "remote-server-not-found",
                        "item-not-found", "feature-not-implemented"))


def resolve_workspace_rel(target, workspace):
    """S214: markdown 图片的工作区相对路径 → (绝对路径, "")；失败 ("", 原因)。
    仅解析到工作区 cc_path 内：realpath 严格包含挡 ../ 逃逸与符号链接外指，
    且必须实存。工作区未启用 / 围栏外 / 文件不存在 三类失败原因进 S164 反馈。"""
    if not workspace:
        return "", "工作区未启用（相对路径需启用工作区）"
    cand = os.path.normpath(os.path.join(workspace, target))
    if not path_under(cand, [workspace]):
        return "", "围栏外"
    if not os.path.isfile(cand):
        return "", "文件不存在"
    return cand, ""


# ==================== S377：markdown 图片目标三分类 + URL 拉取 ====================
# 背景：公网外链/sinaimg 直发依赖手机客户端渲染，本机托管 URL（127.0.0.1:3456
# uploaded_files/截图/生成图/扩展服务）手机根本解析不了——统一改服务端拉取+
# XEP-0363 上传为附件：客户端零依赖、离家用手机也不裂，失败进 S164 闭环。

_EXT_BY_CT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif",
              "image/webp": "webp", "image/bmp": "bmp"}


def split_md_image_targets(full_text):
    """markdown 图片目标三分（纯函数）：url=http(s)（S377 统一拉取+上传）、
    rel=工作区相对路径（resolve_workspace_rel 管线）、绝对路径不入桶（第一遍
    绝对路径扫描已覆盖，避免双发）。URL 去重保序。"""
    urls, rels = [], []
    seen = set()
    for m in re.finditer(r"!\[[^\]]*\]\(\s*([^()\s]+)\s*\)", full_text or ""):
        t = m.group(1)
        if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*://", t):
            if t not in seen:
                seen.add(t)
                urls.append(t)
        elif t.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", t):
            continue
        elif t.lower().endswith(tuple(IMAGE_EXTS)):
            rels.append(t)
    return urls, rels


def url_image_suffix(url, content_type=""):
    """URL→图片扩展名：URL 路径扩展名优先（带 query 的 sinaimg 签名 URL 也中），
    非图片扩展再看 Content-Type，兜底 jpg。"""
    path = urlparse(url).path or ""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in ("jpg", "jpeg", "png", "gif", "webp", "bmp"):
        return "jpg" if ext == "jpeg" else ext
    ct = (content_type or "").split(";")[0].strip().lower()
    return _EXT_BY_CT.get(ct, "jpg")


def pick_upload_services(items, domain):
    """S72: ordered XEP-0363 service candidates. items = [(jid, name), ...]
    disco hits first (in disco order), then the three conventional names."""
    hit = [jid for jid, nm in items
           if jid and ("upload" in jid.lower() or "upload" in (nm or "").lower())]
    out = list(dict.fromkeys(hit))
    for c in (f"httpfileupload.{domain}", f"fileupload.{domain}", f"upload.{domain}"):
        if c not in out:
            out.append(c)
    return out


def build_slot_request(name, size):
    """<size> dual form: XEP-strict servers read the attribute, local XMPP server
    reads the text (probe-proven); attribute-only gets a 400 there."""
    req = ET.Element("{%s}request" % UPLOAD_NS)
    fn = ET.SubElement(req, "filename", {"name": name})
    fn.text = name
    sz = ET.SubElement(req, "size", {"size": str(size)})
    sz.text = str(size)
    return req


def build_file_share(url, name, size, mime):
    """S76: 与桥接 ext/xmpp-bridge 同构的附件结构（reference/media-sharing
    + 顶层 jabber:x:oob）——用户客户端按此检测附件；XEP 样例的
    <share><preview> 写法客户端不认（20:01 实测只收到 body 文字）。
    子元素显式标同父命名空间 = 桥接原始串里默认命名空间继承的等价形式。"""
    ref = ET.Element("{%s}reference" % REF_NS, {"type": "data"})
    media = ET.SubElement(ref, "{%s}media-sharing" % SIMS_NS)
    file_el = ET.SubElement(media, "{%s}file" % FT_NS)
    ET.SubElement(file_el, "{%s}name" % FT_NS).text = name
    ET.SubElement(file_el, "{%s}media-type" % FT_NS).text = mime
    ET.SubElement(file_el, "{%s}size" % FT_NS).text = str(size)
    sources = ET.SubElement(media, "{%s}sources" % SIMS_NS)
    ET.SubElement(sources, "{%s}reference" % REF_NS, {"uri": url, "type": "data"})
    oob = ET.Element("{%s}x" % OOB_NS)
    ET.SubElement(oob, "{%s}url" % OOB_NS).text = url
    ET.SubElement(oob, "{%s}size" % OOB_NS).text = str(size)
    ET.SubElement(oob, "{%s}name" % OOB_NS).text = name
    return [ref, oob]


def slot_error_kind(xml) -> str:
    """'noservice' -> try next candidate; 'error' -> one-shot failure."""
    try:
        err = xml.find("{*}error")
    except Exception:
        return "error"
    if err is None:
        return "error"
    for child in err:
        if (child.tag.rsplit("}", 1)[-1] or "").lower() in NO_SERVICE:
            return "noservice"
    return "error"


def system_tls_ok(host, port) -> bool:
    """Endpoint validates against the OS trust store (CA-issued cert) ->
    pass the HTTPS gate without TOFU review."""
    import socket
    import ssl
    try:
        with socket.create_connection((host, port), 8) as s:
            with ssl.create_default_context().wrap_socket(s, server_hostname=host):
                return True
    except Exception:
        return False



from py import llm_gate
from py.im_empty_guard import empty_reply_msg, error_from_delta, log_empty_reply


class XmppClient:
    PLUGINS = ("xep_0030", "xep_0066", "xep_0199")

    def __init__(self):
        self.XmppAgent = "super-model"
        self.memoryLimit = 10
        self.memoryList: Dict[str, List[Dict]] = {}     # bare jid -> messages
        self.asyncToolsID: Dict[str, List[str]] = {}
        self.fileLinks: Dict[str, List[str]] = {}
        self.separators = ["。", "\n", "？", "！"]
        self.reasoningVisible = False
        self.quickRestart = True
        self.wakeWord = None
        self.bot_username = ""
        self.bot_password = ""
        self.domain = "localhost"
        self.service_url = "tcp://localhost:5222"
        self.ignore_cert_hosts = []
        self.extra_outbound_dirs = []
        self.tools_mode = "inherit"      # inherit | whitelist | blacklist
        self.tools_list = []
        self.image_resize_mode = "downscale_only"   # off | fit | downscale_only
        self.image_max_side = 1024
        self.image_oversize_action = "reject"   # off | reject | shrink
        self.image_max_mb = 20
        self.config = None
        self._is_ready = False
        self._manager_ref = None
        self.behaviorTargetJids: List[str] = []
        self._ready_callback = None
        self._shutdown_requested = False
        self.xmpp: Optional[slixmpp.Client] = None
        self.session: Optional[aiohttp.ClientSession] = None
        self._upload_service_jid: Optional[str] = None
        self._xep0363_supported = True
        self._ready_future: Optional[asyncio.Future] = None
        self._approval_queue: Dict[str, List] = {}    # S150: 审批挂起期同 peer 消息排队
        self._bot_loop: Optional[asyncio.AbstractEventLoop] = None  # S155

        from py.behavior_engine import global_behavior_engine
        global_behavior_engine.register_handler("xmpp", self.execute_behavior_event)
        # S150: IM 审批闭环——挂起通知与原位续流接线（resolve 后快照重放 /v1）
        from py import approval_store
        approval_store.register_handlers("xmpp", self._on_approval_notify,
                                         self._on_approval_resolved)
        # S337：后台移交唤醒 handler（ledger 触发→原位续流注入 user 唤醒轮）
        from py import bg_task_ledger as _bg337
        _bg337.register_wake_handler("xmpp", self._bg_wake)

    # -------------------- 生命周期 --------------------
    async def run(self):
        if not self.bot_username or not self.bot_password or not self.domain:
            raise RuntimeError("XMPP 配置不完整（需要用户名/密码/域名）")
        jid = f"{self.bot_username}@{self.domain}"
        host, port, use_ssl = self._parse_service(self.service_url)  # fail before any I/O
        self._bot_loop = asyncio.get_running_loop()  # S155：审批回调桥接的目的地
        # S191：重启恢复挂起审批（快照落盘重建，用户仍可 /y /n 批复续跑）
        from py import approval_store as _as
        _as._spawn(_as.restore_pending())
        # TLS verification is delegated to the application-level TOFU hook
        # (ssl_cert); connector ssl=False lets every request carry its own ssl ctx.
        self._tls_key = f"{host}:{port}"
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=60),
            # ThreadedResolver: aiodns (slixmpp dep) skips hosts files and
            # NetBIOS names — plain socket resolution is what users expect.
            connector=aiohttp.TCPConnector(ssl=False, resolver=aiohttp.ThreadedResolver()))

        # S154：connect() 之后的一切出口（就绪超时/认证失败/停止/异常）都必须
        # 走 _teardown——否则 slixmpp 重连任务与 aiohttp session 泄漏，
        # 僵尸重试永动且管理器线程无法真正收敛
        try:
            self.xmpp = slixmpp.ClientXMPP(jid, self.bot_password,
                                           ssl_context=xmpp_trust.insecure_client_context())
            for plug in self.PLUGINS:
                self.xmpp.register_plugin(plug)  # disco(0030) / OOB(0066) / keepalive(0199)
            self.xmpp.auto_reconnect = True
            self.xmpp.add_event_handler("session_start", self._on_session_start)
            self.xmpp.add_event_handler("ssl_cert", self._on_ssl_cert)
            self.xmpp.add_event_handler("message", self._on_message)
            self.xmpp.add_event_handler("disconnected", self._on_disconnected)

            self._ready_future = asyncio.get_running_loop().create_future()
            # slixmpp 1.17: TLS via switches; connect(host, port) returns a
            # background retry future (never await it) — readiness comes from
            # session_start, bounded by the 30 s wait below.
            self.xmpp.enable_direct_tls = bool(use_ssl)
            self.xmpp.enable_starttls = not use_ssl
            self.xmpp.enable_plaintext = False
            self.xmpp.connect(host=host, port=port)
            await asyncio.wait_for(self._ready_future, timeout=30)

            while not self._shutdown_requested:
                await asyncio.sleep(0.5)
        finally:
            await self._teardown()

    async def _teardown(self):
        """杀 slixmpp 重连僵尸 + 关 aiohttp session + 清扫本 loop 残留任务。

        在 bot loop 内执行（run() 的 finally / 协作取消路径），取消可正常投递。
        """
        self._tearing_down = True
        try:  # S389：注销补发渠道（新实例接管后旧实例退出不得摘新）
            from py import interject as _ij389
            _ij389.unregister_refire("xmpp", self._refire_interjections)
        except Exception:
            pass
        try:
            xmpp = getattr(self, "xmpp", None)
            if xmpp is not None:
                xmpp.disconnect()  # slixmpp 默认 preserve=False
        except Exception:
            pass
        if self.session:
            try:
                await self.session.close()
            except Exception:
                pass
            self.session = None
        cur = asyncio.current_task()
        mgr = self._manager_ref() if self._manager_ref else None
        skip = {cur, getattr(mgr, "_main_task", None)}
        for t in asyncio.all_tasks():
            if t not in skip:
                t.cancel()
        self._bot_loop = None  # S155：桥接目的地失效，后续回调走直连路径

    @staticmethod
    def _parse_service(service_url: str):
        u = urlparse(service_url if "://" in service_url else "tcp://" + service_url)
        if u.scheme in ("ws", "wss"):
            raise RuntimeError(
                f"XMPP WebSocket 传输 ({service_url}) 暂不支持，请改用 tcp://host:5222 或 xmpps://host:5223")
        default_port = 5223 if u.scheme == "xmpps" else 5222
        return u.hostname or "localhost", u.port or default_port, u.scheme == "xmpps"

    async def _on_session_start(self, _event):
        try:
            await self.xmpp.get_roster()
        except Exception:
            pass
        # S155：presence 在 roster 处理完成后宣告（标准客户端时序）；
        # 曾出现「会话已建但服务器侧不见在线、消息不路由」，presence 时序提前嫌疑最大
        self.xmpp.send_presence()
        self._is_ready = True
        logging.getLogger("app").info("XMPP bot 会话就绪并已宣告 presence: %s@%s",
                                      self.bot_username, self.domain)
        if self._manager_ref:
            manager = self._manager_ref()
            if manager:
                manager._ready_complete.set()
                manager.is_running = True
        if self._ready_future and not self._ready_future.done():
            self._ready_future.set_result(True)
        # S389: 注册插话补发渠道（本进程唯一持有者语义：直接覆盖）
        try:
            from py import interject as _ij389
            _ij389.register_refire("xmpp", self._refire_interjections)
        except Exception:
            pass
        # S359: 会话就绪后主动交代重启遗留的未闭合轮（用户不该对着沉默猜）
        asyncio.create_task(self._notify_restart_leftover())

    async def _refire_interjections(self, peer: str, texts):
        """S389：未消费插话合并成一条用户消息补发新轮（对端 JID 即 peer）。
        补发任务在 server 主 loop 调度——S155 桥回 bot loop（transport/session 归属地）。"""
        text = "\n".join(t for t in texts if t)
        if not text:
            return
        await self._on_bot_loop(lambda: self._process_llm(peer, text, []))

    async def _notify_restart_leftover(self):
        """S359: 扫描上一进程遗留的 #inflight 检查点（updated_at 早于本进程
        启动=重启打断事实的唯一持久痕迹），向对端硬通知；发后 touch
        updated_at 防轰炸（同进程重连不再重发）。"""
        try:
            from py.get_setting import (PROCESS_START_TS, list_stale_inflight,
                                        touch_inflight)
            stale = await list_stale_inflight(PROCESS_START_TS)
        except Exception as e:
            logging.warning("[S359] xmpp 遗留扫描失败: %r", e)
            return
        for platform, peer, n_steps in stale:
            if platform != "xmpp":
                continue
            try:
                await self._send_text(peer, build_restart_notice(n_steps))
                await touch_inflight(f"bot:xmpp:{peer}#inflight")
                logging.info("[S359] xmpp 遗留已通知: %s (n=%d)", peer, n_steps)
            except Exception as e:
                logging.warning("[S359] xmpp 遗留通知失败 %s: %r", peer, e)

    def _on_disconnected(self, _event):
        self._is_ready = False
        if getattr(self, "_tearing_down", False):
            return  # 收尾阶段的断开是主动的，不是掉线
        logging.getLogger("app").warning("XMPP bot 连接断开（slixmpp 将自动重连）")

    # -------------------- TLS / TOFU --------------------
    def _on_ssl_cert(self, pem):
        """Application-level certificate enforcement (fail-closed)."""
        try:
            key = getattr(self, "_tls_key", "") or "?"
            host = key.split(":")[0]
            if xmpp_trust.host_allowed(host, self.ignore_cert_hosts):
                logging.warning("XMPP TLS: %s 命中证书豁免白名单（用户显式配置）", key)
                return
            fp = xmpp_trust.fingerprint_pem(pem)
            if xmpp_trust.get_store().check(key, fp) == "match":
                return
            if xmpp_trust.ONCE.is_granted(key):
                return
            xmpp_trust.PENDING.add(key, fp, pem)
            logging.warning("XMPP 证书未获信任，已断开待审阅: %s %s", key, fp)
            self.xmpp.disconnect()
        except Exception:
            logging.exception("XMPP ssl_cert 处理异常，按不可信处理")
            try:
                self.xmpp.disconnect()
            except Exception:
                pass

    def _aio_ssl(self, url: str):
        """Per-request ssl ctx for XEP-0363 PUTs: TOFU-known or whitelisted
        hosts get a non-verifying context; everything else verifies normally."""
        host = urlparse(url).hostname or ""
        if (xmpp_trust.host_allowed(host, self.ignore_cert_hosts)
                or xmpp_trust.get_store().knows_host(host)):
            return xmpp_trust.insecure_client_context()
        return True

    async def _gate_https(self, url: str) -> bool:
        """TOFU gate for ad-hoc HTTPS endpoints (file upload/download host).
        Whitelisted or already-trusted hosts pass; an unknown certificate is
        probed and queued into the same review store as the XMPP connection,
        and the request is refused until reviewed."""
        u = urlparse(url)
        if u.scheme != "https":
            return True
        host, port = u.hostname or "", u.port or 443
        key = f"{host}:{port}"
        if xmpp_trust.host_allowed(host, self.ignore_cert_hosts):
            return True
        # host-level trust carries to sibling ports on the same machine
        # (Typical: prosody 5222 + http-upload 7443 share one self-signed cert)
        if xmpp_trust.get_store().knows_host(host):
            return True
        # S72: CA 证书（系统信任链可验）直接放行，无需 TOFU 审阅
        if await asyncio.to_thread(system_tls_ok, host, port):
            return True
        try:
            _r, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port,
                                        ssl=xmpp_trust.insecure_client_context()), 10)
            try:
                der = writer.get_extra_info("ssl_object").getpeercert(True)
                pem = ("-----BEGIN CERTIFICATE-----\n"
                       + base64.encodebytes(der).decode()
                       + "-----END CERTIFICATE-----\n")
            finally:
                writer.close()
            fp = xmpp_trust.fingerprint_pem(pem)
        except Exception as e:
            logging.getLogger("app").warning("XMPP TLS 探测失败 %s: %r", key, e)
            return False
        if (xmpp_trust.get_store().check(key, fp) == "match"
                or xmpp_trust.ONCE.is_granted(key)):
            return True
        # S72: 同一张已审阅过的证书（同指纹）出现在其它 host:port（local XMPP server
        # slot 回机器名:7443 而非连接用的 localhost:5222）——视为已信任
        if any((v.get("fingerprint") or "") == fp
               for v in xmpp_trust.get_store().entries().values()):
            return True
        xmpp_trust.PENDING.add(key, fp, pem)
        logging.getLogger("app").warning("XMPP 文件主机证书待审阅: %s %s", key, fp)
        return False
        if (xmpp_trust.get_store().check(key, fp) == "match"
                or xmpp_trust.ONCE.is_granted(key)):
            return True
        xmpp_trust.PENDING.add(key, fp, pem)
        logging.warning("XMPP 文件主机证书待审阅: %s %s", key, fp)
        return False

    # -------------------- 会话持久化（"手机"行级存储） --------------------
    @staticmethod
    def _conv_key(chat_jid: str) -> str:
        return f"bot:xmpp:{chat_jid}"

    def _eph_peer(self, chat_jid: str) -> bool:
        # S383：无痕 JID（设置白名单 ∪ /无痕 会话内开启）；bot 线程 contextvar 不可见，一切显式查
        return chat_jid in getattr(self, "ephemeral_jids", ())

    async def _restore_conv(self, chat_jid: str) -> list:
        try:
            saved = await gs_mod.load_bot_conv(self._conv_key(chat_jid))
            if saved:
                logging.info("XMPP 会话从持久化恢复: %s (%d 条)", chat_jid, len(saved))
                return saved
        except Exception:
            logging.warning("XMPP 会话恢复失败（转纯内存模式）", exc_info=True)
        return []

    async def _set_ephemeral_jid(self, chat_jid: str, on: bool):
        """S383：/无痕 开关=白名单持久化（只存 JID）+ 本实例热更；关闭即销毁台账。"""
        if on:
            self.ephemeral_jids.add(chat_jid)
        else:
            self.ephemeral_jids.discard(chat_jid)
        try:
            settings = await gs_mod.load_settings()
            cfg = dict(settings.get("xmppBotConfig") or {})
            cur = {str(x) for x in (cfg.get("ephemeral_jids") or [])}
            (cur.add if on else cur.discard)(chat_jid)
            cfg["ephemeral_jids"] = sorted(cur)
            settings["xmppBotConfig"] = cfg
            await gs_mod.save_settings(settings)
        except Exception:
            logging.warning("[XMPP] 无痕白名单落盘失败（本进程内仍生效）", exc_info=True)

    async def _persist_conv(self, chat_jid: str):
        if self._eph_peer(chat_jid):  # S383：无痕 JID——会话行/影子记录/mem0 侧一切不落盘
            return
        try:
            await gs_mod.save_bot_conv(self._conv_key(chat_jid),
                                       self.memoryList.get(chat_jid, []))
        except Exception:
            logging.warning("XMPP 会话持久化失败（本回合仅内存）", exc_info=True)
        try:
            # S365 影子完整记录：只追加新原始消息，压缩/覆盖永不回删
            from py import bot_transcript
            await bot_transcript.maintain(self._conv_key(chat_jid),
                                          self.memoryList.get(chat_jid, []))
        except Exception:
            logging.debug("XMPP 影子记录旁路失败（忽略）", exc_info=True)

    async def _archive_and_reset(self, chat_jid: str) -> bool:
        """S365：/new 语义修正——旧会话先归档（:: 行），再清空内存行。
        返回是否真有内容被归档（空会话/归档失败=退回纯清空）。"""
        if self._eph_peer(chat_jid):  # S383：无痕 JID 的 /new=产物销毁+纯清空内存（无归档可言）
            from py import ephemeral as _eph
            self.memoryList[chat_jid] = []
            _eph.purge("im:xmpp:" + chat_jid)
            return False
        archived = None
        try:
            archived = await gs_mod.archive_bot_conv(self._conv_key(chat_jid))
        except Exception:
            logging.warning("XMPP 归档旧会话失败（退回纯清空）", exc_info=True)
        self.memoryList[chat_jid] = []
        if archived is None:
            await self._persist_conv(chat_jid)
        return archived is not None

    # S191：轮内 inflight 检查点——server 每 5 工具轮把服务端消息视图写入
    # "<conv_key>#inflight" 行；正常回合结束即清除；进程崩溃后下一轮并入历史尾
    # （悬挂未闭合的工具对由服务端 sanitize 天然抹平）。
    async def _merge_inflight(self, chat_jid: str):
        try:
            infl = await gs_mod.load_bot_conv(self._conv_key(chat_jid) + "#inflight")
            if not infl:
                return
            ent = im_chain.merge_inflight(self.memoryList[chat_jid], infl)
            if ent is not None:
                logging.info("[XMPP] inflight 检查点并入: %s (%d 条链消息)",
                             chat_jid, len(ent["backend_content"]))
            await gs_mod.delete_bot_conv(self._conv_key(chat_jid) + "#inflight")
        except Exception:
            logging.warning("[XMPP] inflight 并入失败（跳过）", exc_info=True)

    async def _clear_inflight(self, chat_jid: str):
        try:
            await gs_mod.delete_bot_conv(self._conv_key(chat_jid) + "#inflight")
        except Exception:
            pass

    # -------------------- 收图内联（本地模型不会拉远程 url） --------------------
    @staticmethod
    def _resize_if_needed(data: bytes, ctype: str, mode: str, max_side: int):
        """Scale the image that goes into the model request only (the copy
        saved to disk keeps the original bytes).
        mode: off | fit (force long side to max_side) | downscale_only
        (never enlarge). Any failure falls through to the original bytes."""
        if mode not in ("fit", "downscale_only") or max_side < 16:
            return data, ctype
        try:
            import io as _io
            from PIL import Image
            img = Image.open(_io.BytesIO(data))
            img.load()
            w, h = img.size
            longest = max(w, h)
            if longest <= 0:
                return data, ctype
            if mode == "downscale_only" and longest <= max_side:
                return data, ctype
            if mode == "fit" and longest == max_side:
                return data, ctype
            scale = max_side / longest
            nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
            img = img.resize((nw, nh), Image.LANCZOS)
            has_alpha = (img.mode in ("RGBA", "LA", "PA")
                         or (img.mode == "P" and "transparency" in img.info))
            buf = _io.BytesIO()
            if has_alpha or ctype == "image/png":
                if img.mode != "RGBA":
                    img = img.convert("RGBA")
                img.save(buf, "PNG")
                out_ctype = "image/png"
            else:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img.save(buf, "JPEG", quality=85)
                out_ctype = "image/jpeg"
            out = buf.getvalue()
            if mode == "downscale_only" and len(out) >= len(data):
                return data, ctype   # 重编码无收益，保留原图
            return out, out_ctype
        except Exception:
            logging.warning("图片缩放跳过（PIL 失败），按原图进入请求", exc_info=True)
            return data, ctype

    _HARD_MAX_BYTES = 512 * 1024 * 1024   # 内存安全垫（仅 off 模式生效）

    @staticmethod
    def _validate_image(data: bytes) -> bool:
        """Strict decode check + container-level end signature (PIL is far
        too lenient about truncated PNG/GIF). Fail-closed on any doubt."""
        try:
            import io as _io
            from PIL import Image
            img = Image.open(_io.BytesIO(data))
            img.load()
        except Exception:
            return False
        try:
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                return b"IEND" in data[-16:]
            if data[:2] == b"\xff\xd8":                      # JPEG: EOI near EOF
                return b"\xff\xd9" in data[-32:]
            if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                declared = int.from_bytes(data[4:8], "little") + 8
                return abs(declared - len(data)) <= 1        # RIFF length invariant
            if data[:3] == b"GIF":
                return data[-1:] == b"\x3b"                  # GIF trailer
            if data[:2] == b"BM" and len(data) >= 6:
                declared = int.from_bytes(data[2:6], "little")
                return declared == 0 or abs(declared - len(data)) <= 1024
        except Exception:
            return False
        return True

    @staticmethod
    def _shrink_to_bytes(data: bytes, max_bytes: int):
        """Lossless-PNG downsweep (LANCZOS x0.7 steps, long-side floor 256)
        until the image fits max_bytes; the result is treated as the new
        'original' for every downstream step. None = could not fit / broken."""
        import io as _io
        from PIL import Image
        try:
            img = Image.open(_io.BytesIO(data))
            img.load()
            has_alpha = (img.mode in ("RGBA", "LA", "PA")
                         or (img.mode == "P" and "transparency" in img.info))
            if has_alpha and img.mode != "RGBA":
                img = img.convert("RGBA")
            for _ in range(12):
                buf = _io.BytesIO()
                img.save(buf, "PNG")
                out = buf.getvalue()
                if len(out) <= max_bytes:
                    return out, "image/png"
                w, h = img.size
                longest = max(w, h)
                if longest <= 256:
                    return None
                scale = max(256.0 / longest, 0.7)
                img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                                 Image.LANCZOS)
            return None
        except Exception:
            logging.warning("无损缩至门槛失败", exc_info=True)
            return None

    async def _download_as_data_uri(self, url: str):
        """Returns (data_uri, saved_filename); (None, None) on any refusal.
        Streams to completion (aiohttp content.read(n) is a partial read!),
        then gate -> oversize policy -> disk -> request-resize."""
        if not await self._gate_https(url):
            return None, None
        action = self.image_oversize_action if self.image_oversize_action in ("off", "reject", "shrink") else "reject"
        max_bytes = max(1, int(self.image_max_mb or 20)) * 1024 * 1024
        try:
            async with self.session.get(url, ssl=self._aio_ssl(url)) as resp:
                if resp.status != 200:
                    return None, None
                ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
                if not ctype.startswith("image/"):
                    ctype = "image/jpeg"
                buf = bytearray()
                async for chunk in resp.content.iter_chunked(65536):
                    buf.extend(chunk)
                    if action == "reject" and len(buf) > max_bytes:
                        logging.warning("XMPP 图片超门槛拒绝(读取掐断) %s: >%d bytes", url, max_bytes)
                        return None, None
                    if len(buf) > self._HARD_MAX_BYTES:
                        logging.warning("XMPP 图片超内存安全垫拒绝 %s: >%d bytes", url, self._HARD_MAX_BYTES)
                        return None, None
                data = bytes(buf)
        except Exception as e:
            logging.warning("XMPP 图片下载失败 %s: %s", url, e)
            return None, None
        # 完整性闸门（fail-closed）：截断/坏图不进落盘、不进请求
        if not self._validate_image(data):
            logging.warning("XMPP 图片完整性校验失败(%d bytes)，已丢弃: %s", len(data), url)
            return None, None
        # 超限缩小：无损 PNG 迭代缩至门槛内，此后当"原图"用
        if action == "shrink" and len(data) > max_bytes:
            shrunk = self._shrink_to_bytes(data, max_bytes)
            if shrunk is None:
                logging.warning("XMPP 图片无法无损缩至门槛(%d bytes)，已拒绝: %s", max_bytes, url)
                return None, None
            data, ctype = shrunk
        # keep a copy in UPLOAD_FILES_DIR so tools/history can re-open it
        fname = None
        try:
            fname = f"xmpp_in_{int(time.time() * 1000)}.{ctype.rsplit('/', 1)[-1]}"
            with open(os.path.join(UPLOAD_FILES_DIR, fname), "wb") as f:
                f.write(data)
        except OSError:
            fname = None
        send_data, send_ctype = self._resize_if_needed(
            data, ctype, self.image_resize_mode, self.image_max_side)
        return (f"data:{send_ctype};base64,"
                + base64.b64encode(send_data).decode()), fname

    async def _inline_remote_images(self, content):
        """http(s) image parts -> downloaded base64 data URIs; failures keep
        an explicit text notice instead of a url the model cannot open."""
        if not isinstance(content, list):
            return content
        out = []
        for part in content:
            url = None
            if isinstance(part, dict) and part.get("type") == "image_url":
                url = str((part.get("image_url") or {}).get("url", ""))
            if url and url.lower().startswith(("http://", "https://")):
                data_uri, fname = await self._download_as_data_uri(url)
                if data_uri:
                    out.append({"type": "image_url", "image_url": {"url": data_uri},
                                "_saved": fname or ""})
                else:
                    out.append({"type": "text", "text":
                                f"[图片下载失败（可能原因：自签名主机需先在 SAP 设置→XMPP 卡片信任证书、"
                                f"图片截断损坏、或超出大小门槛）。原始URL: {url}]"})
            else:
                out.append(part)
        return out

    @staticmethod
    def _redact_media_for_store(content, text: str = "") -> dict:
        """DB/history copy of a multimodal turn: heavy base64 dropped, short
        marker kept (with the saved filename so tools can re-open the image).
        The full data URI only ever lives in the live request."""
        if not isinstance(content, list):
            return {"role": "user", "content": content}
        parts, names = [], []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "image_url":
                if p.get("_saved"):
                    names.append(p["_saved"])
                continue
            parts.append(p)
        txt = " ".join(x.get("text", "") for x in parts
                       if isinstance(x, dict) and x.get("type") == "text").strip()
        body = txt or text or ""
        if len(parts) < len(content):  # images were dropped
            tag = "[用户发送了图片" + (f"，已存文件: {', '.join(names)}" if names else "") + "]"
            body = f"{tag} {body}".strip()
        return {"role": "user", "content": body or "[图片消息]"}

    # -------------------- 工具环境分离（本渠道降级） --------------------
    def _tools_override(self) -> dict:
        lst = [t for t in (self.tools_list or []) if t]
        if lst and self.tools_mode == "whitelist":
            return {"enable_tools": lst}
        if lst and self.tools_mode == "blacklist":
            return {"disable_tools": lst}
        return {}

    # -------------------- 消息入口 --------------------
    def _on_message(self, msg):
        try:
            task = asyncio.create_task(self._handle_message(msg))
            task.add_done_callback(self._log_task_error)  # S155：静默死亡归案
        except RuntimeError:
            logging.getLogger("app").warning("XMPP 消息处理未启动（事件循环不可用）")

    @staticmethod
    def _log_task_error(task):
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logging.getLogger("app").exception(
                "XMPP 消息处理任务异常终止", exc_info=exc)

    async def _handle_message(self, msg):
        if msg.get("type") == "groupchat":
            return
        frm = str(msg.get_from().bare) if msg.get_from() else ""
        if not frm or frm.split("@")[0] == self.bot_username:
            return
        text = (msg.get("body") or "").strip()

        # S394：JID 白名单（roster 配置即收紧；含审批批复在内的一切入口前置）
        from py.im_access import record_and_check
        from py.get_setting import load_settings
        _ok, _r = record_and_check("xmpp", frm, await load_settings())
        if not _ok:
            logging.getLogger("app").info("[IMAccess] xmpp 拒绝发送者: %s", _r)
            return

        from py.behavior_engine import global_behavior_engine
        global_behavior_engine.report_activity("xmpp", frm)

        # S150: 斜杠审批批复（/y /n /a）——独立于快捷指令总开关（安全闭环）
        from py import approval_im, approval_store
        _apcmd = approval_im.parse_approval_command(text)
        if _apcmd:
            reply = await approval_im.resolve_and_resume("xmpp", frm, _apcmd[0], _apcmd[1])
            await self._send_text(frm, reply)
            return

        # S383：无痕会话指令（xmpp 独有，置于快捷指令链之前；批复 /y 等已在上方先行）
        from py import shortcut_commands as _sc383
        _eph_cmd = _sc383.parse_ephemeral_command(text)
        if _eph_cmd:
            if _eph_cmd == "on":
                await self._set_ephemeral_jid(frm, True)
                await self._send_text(frm, _sc383.EPHEMERAL_ON_MSG_ZH)
            elif _eph_cmd == "off":
                await self._set_ephemeral_jid(frm, False)
                from py import ephemeral as _eph_off
                _eph_off.purge("im:xmpp:" + frm)
                await self._send_text(frm, _sc383.EPHEMERAL_OFF_MSG_ZH)
            else:
                await self._send_text(
                    frm, _sc383.EPHEMERAL_STATUS_ON_ZH if self._eph_peer(frm)
                    else _sc383.EPHEMERAL_STATUS_OFF_ZH)
            return
        if self.quickRestart and text in {"/restart", "/重启", "/new"}:
            # S365：先归档再清空（M5 归档功能当时漏接聊天 /new）
            from py import shortcut_commands
            _had = await self._archive_and_reset(frm)
            await self._send_text(
                frm, shortcut_commands.RESET_ARCHIVED_MSG_ZH if _had
                else shortcut_commands.RESET_MSG_ZH)
            return
        if text.lower() == "/id":
            await self._send_text(frm, f"当前 JID（用于自主行为目标列表）:\n{frm}")
            return
        # S340：删 /help 抢先硬编码（老三样劫持），归统一链路 build_help_text 全量表
        # A11 IM 快捷指令（S162：/stop 经 stream_stop 真实停止生成）
        from py import shortcut_commands, stream_stop
        if await shortcut_commands.im_shortcuts_enabled():
            _act = shortcut_commands.parse_im_action(text)
            if _act:
                if _act == "stop":
                    # S162：S150 审批作废 + 活跃生成流取消（Web 停止键同一通道）
                    _rep, _trace = await stream_stop.handle_im_stop("xmpp", frm)
                    await self._send_text(frm, _rep)
                    if _trace:
                        # S357d：痕迹写回并落库（与 reset 分支同一持久化契约）
                        self.memoryList.setdefault(frm, []).extend(_trace)
                        await self._persist_conv(frm)
                elif _act == "reset":
                    # S365：xmpp 持久化在案，重置必须先归档（补 M5 接线遗漏）
                    _had = await self._archive_and_reset(frm)
                    await self._send_text(
                        frm, shortcut_commands.RESET_ARCHIVED_MSG_ZH if _had
                        else shortcut_commands.RESET_MSG_ZH)
                elif _act == "help":
                    await self._send_text(frm, shortcut_commands.build_help_text("zh"))
                elif _act == "skills":
                    await self._send_text(frm, await shortcut_commands.build_skills_text("zh"))
                elif _act == "model":
                    await self._send_text(frm, await shortcut_commands.handle_model_command(text, "zh"))
                elif _act == "personality":
                    await self._send_text(frm, await shortcut_commands.handle_personality_command(text, "zh"))
                elif _act == "retry":
                    await self._send_text(frm, shortcut_commands.retry_hint("zh"))
                elif _act == "mode":
                    await self._send_text(frm, await shortcut_commands.build_mode_info_text("zh"))
                elif _act == "todo":  # S338：待办进度查询
                    await self._send_text(frm, await shortcut_commands.build_im_todo_text("zh", "xmpp", frm))
                elif _act in ("wake", "bgstop"):  # S337：后台移交手动继续/取消
                    await self._send_text(frm, await shortcut_commands.handle_bg_command(text, "xmpp", frm, "zh"))
                elif _act == "ctx":  # S347：实时上下文用量（懒加载契约同消息路径）
                    if frm not in self.memoryList:
                        self.memoryList[frm] = await self._restore_conv(frm)
                    _mem = self.memoryList.get(frm) or []
                    await self._send_text(frm, await shortcut_commands.build_im_ctx_text(
                        _mem, im_chain.flatten_memory(_mem), "zh", "xmpp", frm))
                elif _act == "compact":  # S445：手动上下文压缩（懒加载契约同 /ctx；成功才落库）
                    if frm not in self.memoryList:
                        self.memoryList[frm] = await self._restore_conv(frm)
                    _rep, _new = await shortcut_commands.handle_compact_command(
                        self.memoryList.get(frm) or [], "zh",
                        shortcut_commands.parse_compact_focus(text), "xmpp", frm)
                    if _new is not None:
                        self.memoryList[frm] = _new
                        await self._persist_conv(frm)
                    await self._send_text(frm, _rep)
                return
        # S194/S196：提问卡待答——本条文本消息即答案（逐题解析，解不全则追问不销账）。
        # 置于 wakeWord 门禁之前：挂起期间的作答消息天然面向提问者，无需唤醒词。
        _ask_rec = approval_store.latest_pending_ask("xmpp", frm)
        if _ask_rec and text:
            from py import ask_flow
            _ans, _missing = ask_flow.parse_answers(_ask_rec, text)
            logging.info("[Ask] IM 收到作答 xmpp:%s 已解=%s 缺=%s",
                         frm, sorted(_ans.keys()), _missing)
            if _missing:
                await self._send_text(frm, ask_flow.build_reask_notice(_ask_rec, _missing))
                return
            _popped, _e = await approval_store.resolve("xmpp", frm, "answers", kind="ask")
            if _popped is None:
                await self._send_text(frm, "ℹ️ 提问卡已失效，请直接重新发送消息。")
                return
            asyncio.create_task(approval_store._fire(
                _popped, "answers", "", ask_flow.format_result_text(_ask_rec, _ans)))
            return

        if self.wakeWord and self.wakeWord not in text:
            return

        images, text = self._extract_incoming_images(msg, text)
        if images:
            content = [{"type": "image_url", "image_url": {"url": uri}} for uri in images]
            content.append({"type": "text", "text": text or "用户发送了一张图片"})
            item = ("", content)
        else:
            item = (text, [])
        # S150: 审批挂起期同 peer 新消息排队，批复闭环后依序处理
        if approval_store.has_pending("xmpp", frm):
            self._approval_queue.setdefault(frm, []).append(item)
            await self._send_text(
                frm, "⏳ 本会话有任务正等待审批，你的消息已排队，批复后依序处理"
                     "（/y 批准 · /n 拒绝 · /a 批准并加白名单）。")
            return
        await self._process_llm(frm, item[0], item[1])

    _IMG_URL_RE = re.compile(
        r"https?://[^\s<>\"'\)\]]+"
        r"(?:\.(?:jpg|jpeg|png|gif|webp|bmp)(?:\?[^\s<>\"'\)\]]*)?|/httpfileupload[^\s<>\"'\)\]]*)",
        re.IGNORECASE)

    def _extract_incoming_images(self, msg, text):
        """Collect image URIs (OOB extension, body text, inline base64).
        Many mobile clients embed upload links in the plain body instead of
        XEP-0066 — body links are stripped so the model never sees raw urls
        it cannot resolve; the download+inline pipeline handles them."""
        uris: List[str] = []
        try:  # XEP-0066 OOB
            oob = msg.get("oob", None)
            if oob is not None:
                for url in oob.get("urls", []) or []:
                    if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
                        uris.append(url)
        except Exception:
            pass
        if text:
            for m in self._IMG_URL_RE.finditer(text):
                if m.group(0) not in uris:
                    uris.append(m.group(0))
                text = text.replace(m.group(0), " ")
        for m in re.finditer(r"data:image/(\w+);base64,([A-Za-z0-9+/=]{200,})", text or ""):
            uris.append(m.group(0))
            text = text.replace(m.group(0), " ")
        text = re.sub(r"\s{2,}", " ", text or "").strip()
        return uris[:4], text

    # -------------------- LLM 内核（/v1 自调用，全 agent 能力） --------------------
    @llm_gate.gated
    async def _process_llm(self, chat_jid: str, text: str, extra_content: List[dict]):
        if chat_jid not in self.memoryList:
            self.memoryList[chat_jid] = await self._restore_conv(chat_jid)
            await self._merge_inflight(chat_jid)
        self.asyncToolsID.setdefault(chat_jid, [])
        self.fileLinks.setdefault(chat_jid, [])
        extra_content = await self._inline_remote_images(extra_content)
        if self._eph_peer(chat_jid):  # S383：无痕轮收图落盘件登记台账（purge/退出/启动补删兜底）
            from py import ephemeral as _eph_ledger
            for _p in (extra_content if isinstance(extra_content, list) else []):
                if isinstance(_p, dict) and _p.get("_saved"):
                    _eph_ledger.track_for("im:xmpp:" + chat_jid,
                                          os.path.join(UPLOAD_FILES_DIR, _p["_saved"]))
        if extra_content:
            store_msg = self._redact_media_for_store(extra_content)
            send_content = [{k: v for k, v in p.items() if k != "_saved"}
                            if isinstance(p, dict) else p for p in extra_content]
            user_msg = {"role": "user", "content": send_content}
        else:
            user_msg = store_msg = {"role": "user", "content": text}
        # S89-C：上一轮空回复后重发同文本 → 不在历史里重复堆积（三连重试 ×N 膨胀）
        _flags = self.__dict__.setdefault("_empty_reply_flags", {})
        _last = self.memoryList[chat_jid][-1] if self.memoryList[chat_jid] else None
        if not (_last is not None and _last.get("role") == "user"
                and _last.get("content") == store_msg.get("content")
                and _flags.get(chat_jid)):
            self.memoryList[chat_jid].append(store_msg)
        # 当前轮用未脱敏 user_msg（媒体部件模型当轮可见）；历史轮走展平重放
        history = im_chain.flatten_memory(self.memoryList[chat_jid][:-1])
        history.append(user_msg)
        # S320：登记 im 任务锚点（与 web 同语义）——审批续跑快照被历史盲剪
        # 丢真实 user 时，服务端 F2 防线按 im:{platform}:{peer_id} 键回注原文
        try:
            from py.task_anchor import last_genuine_user_text, remember_anchor
            _at = last_genuine_user_text([user_msg])
            if _at and not self._eph_peer(chat_jid):  # S383：无痕轮锚点不落盘
                await remember_anchor(f"im:xmpp:{chat_jid}", _at)
        except Exception as _ane:
            logging.debug("XMPP 锚点登记失败（忽略）: %r", _ane)

        try:
            res = await self._agent_stream_to_peer(chat_jid, history)
        except Exception as e:
            logging.error(f"XMPP LLM 调用失败: {e}")
            await self._send_text(chat_jid, f"⚠️ Agent 调用失败: {e}")
            return

        # S150/S200：本轮被挂起掐断（审批或提问卡，kind=None 不限型）——不写历史、
        # 不闭合回合（批复/作答续流后补 assistant），仅把已流出的半句先发出去。
        # S200：提问卡轮本就无正文是合规形态，走空回复兜底会秒发误报警告
        from py import approval_store
        if approval_store.has_pending("xmpp", chat_jid, kind=None):
            if res["out_buffer"].strip():
                await self._send_text(chat_jid, res["out_buffer"].strip())
            # S191：审批挂起掐断的半轮——已完成的工具对先落链持久化，
            # 批复续流正常收尾时替换本条；进程重启也不丢中断前进度
            _pairs = res.get("chain") or []
            if _pairs:
                self.memoryList[chat_jid].append(im_chain.finalize_entry(_pairs, ""))
            # S347：挂起早退不得蒸发本轮 L2 成果——01:16 轮压缩 785 条后被
            # 提问卡挂起跳过写回，下一轮 261k 全量重放再压一遍（白工循环）。
            # compact_memory 保尾，刚落的半链条目在保留尾内不受影响。
            _had_evt = bool((res.get("compact_evt") or {}).get("summary"))
            if _had_evt:
                await self._apply_compact_writeback(chat_jid, res)
            if _pairs or _had_evt:
                await self._persist_conv(chat_jid)
            return

        out_buffer = res["out_buffer"]
        assistant_text = res["assistant_text"]
        if not assistant_text.strip():
            log_empty_reply("xmpp", chat_jid, res["reasoning_chars"], res["finish_reason"])
            # S89-B/C：带流内错误摘要如实告知；标记本轮空回复供重发去重
            self.__dict__.setdefault("_empty_reply_flags", {})[chat_jid] = True
            # S191：空回复也保留已完成工具轮（重试时模型知道自己做过什么）
            _pairs = res.get("chain") or []
            if _pairs:
                self.memoryList[chat_jid].append(im_chain.finalize_entry(_pairs, ""))
            _had_evt = bool((res.get("compact_evt") or {}).get("summary"))  # S347 同上
            if _had_evt:
                await self._apply_compact_writeback(chat_jid, res)
            if _pairs or _had_evt:
                await self._persist_conv(chat_jid)
            await self._send_text(chat_jid, empty_reply_msg(res["err_text"]))
            return
        self.__dict__.setdefault("_empty_reply_flags", {})[chat_jid] = False
        self.memoryList[chat_jid].append(
            im_chain.finalize_entry(res.get("chain") or [], assistant_text))
        await self._apply_compact_writeback(chat_jid, res)  # S332：L2 摘要持久写回
        # S332：摘要头存在=L2 接管 token 防线（opencode 语义），条目计数窗让位，
        # 否则 pair-pop 会把摘要头弹出、写回形同虚设
        if self.memoryLimit > 0 and not (self.memoryList[chat_jid]
                                         and self.memoryList[chat_jid][0].get("is_compact_summary")):
            im_chain.trim_memory("xmpp", chat_jid, self.memoryList[chat_jid],
                                 self.memoryLimit * 2, pair=True)
        await self._persist_conv(chat_jid)
        await self._clear_inflight(chat_jid)  # S191：回合闭合，检查点作废

        if out_buffer.strip():
            await self._send_text(chat_jid, out_buffer.strip())
        await self._send_local_images(chat_jid, assistant_text)

    @llm_gate.gated  # S150：create 已移入本 helper，gate 计数器可重入，外层再套无害
    async def _agent_stream_to_peer(self, chat_jid: str, history: List[dict]) -> Dict:
        """调 /v1 agent 内核并按分隔符分段外发，返回账目元组。
        S150：新一轮（_process_llm）与审批原位续流（_resume_llm）共用。"""
        settings = await load_settings()
        client = AsyncOpenAI(api_key=internal_token(),
                             base_url=f"http://127.0.0.1:{get_port()}/v1")
        out_buffer = ""
        full_text = []
        reasoning_chars = 0
        finish_reason = ""
        err_text = ""
        chain = None  # S191：轮内 canonical 链（call/tool_result 帧增量累积）
        err_noticed = set()  # S322：type=error 重大提示同标题流内去重
        compact_evt = None  # S332：引擎 L2 摘要事件（context_compact）→ 轮末写回 memoryList
        own_sid = ""  # S346：本段流 sid（停止账本精确清账用）
        from py import stream_stop
        from py.base_bot import ToolProgressLedger
        ledger = ToolProgressLedger(mode=getattr(self, "progress_mode", "off"))
        stream = await client.chat.completions.create(
            model=self.XmppAgent,
            messages=history,
            stream=True,
            extra_body={
                "asyncToolsID": self.asyncToolsID[chat_jid],
                "fileLinks": self.fileLinks[chat_jid],
                "is_app_bot": True,
                "platform": "xmpp",
                "peer_id": chat_jid,  # S145：对端身份注入
                "ephemeral": self._eph_peer(chat_jid),  # S383：无痕轮——arm 置 is_quarantined+台账 contextvar
                "conversation_id": f"im:xmpp:{chat_jid}",  # S383：与 req_key 同键（台账/审批认领不踩 anon）
                **self._tools_override(),
            },
        )
        async for chunk in stream:
            _mx = getattr(chunk, "model_extra", None) or {}
            if _mx.get("type") == "context_compact" or getattr(chunk, "type", "") == "context_compact":
                # S332：无 choices 的非增量事件帧（SDK extra 字段透传），嗅探摘要
                compact_evt = {"summary": str(_mx.get("summary")
                                             or getattr(chunk, "summary", "") or "")}
            if not chunk.choices:
                continue
            finish_reason = chunk.choices[0].finish_reason or finish_reason
            delta = chunk.choices[0].delta
            stream_stop.registry.track("xmpp", chat_jid, delta)  # S162：/stop 真实停止记账
            # S346：本段流 sid——轮末只摘自己的账（resume/续接轮与新段循环
            # 收尾竞态下整键 clear 曾抹掉新段刚记的账，/stop 空账根因）
            own_sid = own_sid or stream_stop.sniff_stream_id(delta)
            content = getattr(delta, "content", "") or ""
            reasoning = getattr(delta, "reasoning_content", "") or ""
            reasoning_chars += len(reasoning)
            tool_link = getattr(delta, "tool_link", "") or ""
            async_tool_id = getattr(delta, "async_tool_id", "") or ""
            if not err_text:
                err_text = error_from_delta(delta)  # S89-B：流内错误帧不再沉默
            if tool_link and settings["tools"]["toolMemorandum"]["enabled"]:
                self.fileLinks[chat_jid].append(tool_link)
            if async_tool_id:
                lst = self.asyncToolsID[chat_jid]
                if async_tool_id in lst:
                    lst.remove(async_tool_id)
                else:
                    lst.append(async_tool_id)
            # S152：块级封口+进度行——正文块被工具打断即封口发出
            tc = getattr(delta, "tool_content", None)
            if tc is not None:
                chain = im_chain.chain_update(
                    chain, tc, getattr(delta, "tool_call_id", "") or "")
                _tt = ToolProgressLedger.field(tc, "type")
                _tn = ToolProgressLedger.field(tc, "title")
                if _tt == "call":
                    if ledger.on_call(_tn) and out_buffer.strip():
                        await self._send_text(chat_jid, out_buffer.strip())
                        out_buffer = ""
                elif _tt == "tool_result":
                    _line = ledger.on_result(_tn, ToolProgressLedger.field(tc, "content"))
                    if _line:
                        await self._send_text(chat_jid, _line)
                elif _tt == "error":
                    # S322：闸门放行/畸形拦截等重大提示必达 IM——无视
                    # progress_mode（exhaust 通知被 off 模式吞掉，
                    # 用户视角=agent 跑一半擅自停手）；先封口缓冲再发，同标题去重
                    if _tn and _tn not in err_noticed:
                        err_noticed.add(_tn)
                        if out_buffer.strip():
                            await self._send_text(chat_jid, out_buffer.strip())
                            out_buffer = ""
                        await self._send_text(
                            chat_jid,
                            f"{_tn}\n{ToolProgressLedger.field(tc, 'content')}".strip())
            seg = reasoning if (self.reasoningVisible and reasoning) else content
            full_text.append(content)
            if seg:
                out_buffer += seg
                out_buffer, ready = self._flush_segments(out_buffer)
                for piece in ready:
                    await self._send_text(chat_jid, piece)
        stream_stop.registry.clear("xmpp", chat_jid, sid=own_sid)  # S162：流终清账（S346：只摘本段）
        _summ = ledger.summary_line()
        if _summ:
            await self._send_text(chat_jid, _summ)
        return {"assistant_text": "".join(full_text), "out_buffer": out_buffer,
                "reasoning_chars": reasoning_chars, "finish_reason": finish_reason,
                "err_text": err_text, "chain": chain or [], "compact_evt": compact_evt}

    async def _apply_compact_writeback(self, chat_jid: str, res: Dict):
        """S332（对齐 opencode compaction boundary）：引擎 L2 摘要事件写回
        memoryList——老条目替换为摘要头，后续轮次/重启天然继承「摘要+近期尾」，
        不再每轮全量重放巨链（旧缺口：compact 只改当轮请求，XMPP 无写回路径）。"""
        evt = res.get("compact_evt") or {}
        if not (evt.get("summary") or "").strip():
            return
        from py.context_manager import get_context_settings
        _cs = get_context_settings(await load_settings())
        _tgt = max(2048, int(_cs["context_window"] * _cs["compact_ratio"] * 0.3))
        _n0 = len(self.memoryList.get(chat_jid) or [])
        self.memoryList[chat_jid], _dn = im_chain.compact_memory(
            self.memoryList.get(chat_jid) or [], evt["summary"], _tgt)
        if _dn:
            logging.info("[MemTrim] plat=xmpp L2 摘要写回：%d 条目→摘要头（保留 %d）",
                         _n0, len(self.memoryList[chat_jid]))

    # -------------------- S150 审批闭环（通知 / 批复续流 / 排队） --------------------
    def _on_bot_loop(self, coro_factory):
        """S155：审批回调的跨 loop 桥。approval_store 的挂起通知与 TTL 超时
        在 server 主 loop 上调度，而 slixmpp transport 与 aiohttp session 都
        归 bot loop——跨线程写 transport 会静默丢消息。桥回 bot loop 执行；
        已在 bot loop（/y /n 批复路径）则直接执行。"""
        try:
            cur = asyncio.get_running_loop()
        except RuntimeError:
            cur = None
        loop = self._bot_loop
        if loop is not None and loop.is_running() and cur is not loop:
            return asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(coro_factory(), loop))
        return coro_factory()

    async def _on_approval_notify(self, record: Dict):
        from py import approval_im
        if record.get("kind") == "ask":  # S194：提问卡（纯文本系统卡，与正文区分）
            from py import ask_flow
            await self._on_bot_loop(
                lambda: self._send_text(record["peer_id"],
                                        ask_flow.build_notice(record)))
            return
        await self._on_bot_loop(
            lambda: self._send_text(record["peer_id"],
                                    approval_im.build_notice(record, "zh")))

    async def _bg_wake(self, ticket, wake_text) -> bool:
        """S337: 后台移交唤醒——memoryList 快照尾注入 user 唤醒消息起推理，
        结果照常分段回推同一会话并链条落库（复用审批续流通道；S344：system
        注入被 strict jinja 模板拒 500，唤醒文本改 user 角色+bg_wake 标记）。
        S348：快照改 flatten_memory 展平——原样条目 backend_content 被模型校验
        丢弃，唤醒轮只见纯文本（重复试探状态根因），memoryList 真实重量不进
        入口管线测重（222k 盲区：夜间膨胀无人测无人压，晨间首句一次性付 L2）。
        展平后唤醒轮获得工具链连续性，越限自动 L1+L2+轮末写回（L1129 现成）；
        收尾只落本轮新链（persist_snapshot_pairs=False，历史对已在库防双份）。"""
        jid = ticket.get("peer_id") or ""
        if not jid:
            return False
        # S341：记忆懒加载对齐——重启后 memoryList 为空表，必须与消息路径同契约
        # 先从持久化恢复；否则 snapshot=[] 起零上下文裸轮，回复与任务无关
        if jid not in self.memoryList:
            self.memoryList[jid] = await self._restore_conv(jid)
        snapshot = im_chain.flatten_memory(self.memoryList.get(jid) or [])  # S348
        if not snapshot:
            # 仍为空=该会话无历史可续（或恢复失败）：不起裸轮，降级文本提示
            logging.warning("[S341] bg 唤醒无会话历史（ticket=%s jid=%s），不起裸轮",
                            ticket.get("id"), jid)
            return False
        await self._resume_llm(jid, snapshot, "", inject_tail=wake_text,
                               persist_snapshot_pairs=False)
        return True

    async def _on_approval_resolved(self, record: Dict, decision: str,
                                    note: str, result_text: str):
        await self._on_bot_loop(
            lambda: self._approval_resolved_impl(record, decision, note, result_text))

    async def _approval_resolved_impl(self, record: Dict, decision: str,
                                      note: str, result_text: str):
        from py import approval_store
        jid = record["peer_id"]
        if record.get("kind") == "ask":  # S194：提问卡续流——答案/超时/作废三条路
            from py import ask_flow
            logging.info("[Ask] IM 续流触发 kind=ask decision=%s jid=%s", decision, jid)
            if decision == "stop":
                await self._send_text(jid, "🚫 未答复的提问卡已作废。")
                return
            if decision == "timeout":
                await self._send_text(jid, "⌛ 提问超时未获答复，按未答复继续任务…")
            await self._resume_llm(jid, record.get("messages") or [], result_text)
            return
        if decision == "stop":
            self._approval_queue.pop(jid, None)
            await self._send_text(jid, "⏹ 任务与待审批已取消。")
            return
        if decision == "timeout":
            await self._send_text(jid, "⌛ 审批超时无人批复，工具未执行，正在继续收尾任务…")
        await self._resume_llm(jid, record.get("messages") or [], result_text)
        if not approval_store.has_pending("xmpp", jid):
            queued = self._approval_queue.pop(jid, []) or []
            for _t, _extra in queued:
                await self._process_llm(jid, _t, _extra)

    @llm_gate.gated
    async def _resume_llm(self, chat_jid: str, snapshot: List[dict], result_text: str,
                          inject_tail: str = "", persist_snapshot_pairs: bool = True):
        """原位续流：审批结果替换快照内哨兵 tool 消息后重放 /v1（与前端
        backend_content 重放同构），续写文本照常分段回推同一会话。
        S337：inject_tail=后台移交唤醒——快照尾注入唤醒消息（非哨兵替换）；
        S344：注入角色 user+name=bg_wake（strict jinja 模板拒尾部 system）。
        S348：persist_snapshot_pairs=False=唤醒轮快照已展平，链对在库条目中，
        收尾不再提对（防同一链双份重放）；审批/ask 快照链对未落库须保持 True。"""
        from py import approval_im, approval_store
        self.asyncToolsID.setdefault(chat_jid, [])
        self.fileLinks.setdefault(chat_jid, [])
        messages = [dict(m) for m in snapshot]
        # S196：两类哨兵前缀互斥——先按审批替换，未命中回落 ask 替换。
        # 原实现只有审批替换器，ask 续流的答复 result_text 被静默丢弃
        # （XMPP「答复后卡手/模型多嘴再问」根因，见 ledger）。
        if inject_tail:  # S337: 唤醒轮=快照尾注入 user 唤醒（无哨兵）
            messages.append({"role": "user", "name": "bg_wake",
                             "content": inject_tail})
        elif not approval_im.replace_sentinel_content(messages, result_text):
            from py import ask_flow
            if not ask_flow.replace_ask_sentinel(messages, result_text):
                logging.warning("[Ask] 续流快照内未找到任何哨兵，结果文本未注入（按原样继续）")
        try:
            res = await self._agent_stream_to_peer(chat_jid, messages)
        except Exception as e:
            logging.error(f"XMPP 审批续流失败: {e}")
            await self._send_text(chat_jid, f"⚠️ 续跑失败: {e}")
            return
        if res["out_buffer"].strip():
            await self._send_text(chat_jid, res["out_buffer"].strip())
        if approval_store.has_pending("xmpp", chat_jid):
            return  # 嵌套新审批：继续挂起等待批复，队列保留
        assistant_text = res["assistant_text"]
        if assistant_text.strip():
            self.memoryList.setdefault(chat_jid, [])
            # S191：审批前快照中的工具对 + 续流新增对，一并挂到收尾条目；
            # 挂起期已落库的空文本链条目（若有）被本条替换，不重复计入
            # S348：唤醒轮展平快照的历史链对已在各条 memoryList 条目
            # backend_content 中，再提一遍=同一链双份重放；审批/ask 须保留。
            _pairs = ((im_chain.pairs_from_snapshot(snapshot)
                       if persist_snapshot_pairs else [])
                      + (res.get("chain") or []))
            _entry = im_chain.finalize_entry(_pairs, assistant_text)
            _lst = self.memoryList[chat_jid]
            _last = _lst[-1] if _lst else None
            if (_last and _last.get("role") == "assistant"
                    and not str(_last.get("content") or "").strip()
                    and _last.get("backend_content")):
                _lst[-1] = _entry  # 仅替换挂起期落库的空文本链条目
            else:
                _lst.append(_entry)
            await self._apply_compact_writeback(chat_jid, res)  # S332：续流轮同样写回
            if self.memoryLimit > 0 and not (self.memoryList[chat_jid]
                                             and self.memoryList[chat_jid][0].get("is_compact_summary")):
                im_chain.trim_memory("xmpp", chat_jid, self.memoryList[chat_jid],
                                     self.memoryLimit * 2, pair=True)
            await self._persist_conv(chat_jid)
            await self._clear_inflight(chat_jid)  # S191：续流闭合，检查点作废
            await self._send_local_images(chat_jid, assistant_text)

    def _flush_segments(self, buffer: str):
        """切出可直接发送的完整片段，返回 (剩余缓冲, 就绪片段)。"""
        ready = []
        if len(buffer) > 3500:  # 过长：在分隔符边界强切
            cut = -1
            for sep in self.separators:
                idx = buffer.rfind(sep, 0, 3500)
                if idx != -1:
                    cut = max(cut, idx + len(sep))
            cut = cut if cut != -1 else 3500
            ready.append(buffer[:cut])
            buffer = buffer[cut:]
        if buffer.count("```") % 2 == 0:  # 代码块闭合才按分隔符切完整句
            best = -1
            for sep in self.separators:
                idx = buffer.rfind(sep)
                if idx != -1:
                    best = max(best, idx + len(sep))
            if best != -1:
                ready.append(buffer[:best])
                buffer = buffer[best:]
        return buffer, [r.strip() for r in ready if r.strip()]

    # -------------------- 发送封装 --------------------
    async def _send_text(self, chat_jid: str, text: str):
        if not self.xmpp or not text.strip():
            return
        try:
            self.xmpp.send_message(mto=chat_jid, mbody=text.strip(), mtype="chat")
        except Exception as e:
            logging.getLogger("app").error(f"XMPP 发送失败: {e}")

    def _fence_ok(self, path: str, extra_roots=()) -> bool:
        roots = [UPLOAD_FILES_DIR, TOOL_TEMP_DIR, KB_DIR] + [r for r in extra_roots if r]
        return path_under(path, roots)

    async def _fence_roots(self):
        roots = [os.getcwd()]
        roots += [str(d).strip() for d in (self.extra_outbound_dirs or []) if str(d).strip()]
        try:
            settings = await load_settings()
            cc = str(((settings.get("CLISettings") or {}).get("cc_path") or "")).strip()
            if cc:
                roots.append(cc)
        except Exception:
            pass
        return roots

    async def _workspace_root(self):
        """S214: markdown 相对路径图片的解析基准——仅工作区 cc_path（不含服务器 cwd）。"""
        try:
            settings = await load_settings()
            return str(((settings.get("CLISettings") or {}).get("cc_path") or "")).strip()
        except Exception:
            return ""

    async def _fetch_image_to_temp(self, url):
        """S377：拉一张 http(s) 图 → (temp_path, "")；失败 ("", 原因)。
        10s 超时 + 25MB 上限 + Content-Type 须 image（防盗链 HTML 页拦下）。"""
        import tempfile
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as sess:
                async with sess.get(url, headers={"User-Agent": "SAP-XMPP-Image/1.0"}) as resp:
                    if resp.status != 200:
                        return "", f"HTTP {resp.status}"
                    ct = (resp.headers.get("Content-Type") or "").lower()
                    if ct and not ct.startswith("image/"):
                        return "", "非图片(%s)" % ct.split(";")[0]
                    data = await resp.read()
        except Exception as e:
            return "", str(e)[:120]
        if not data:
            return "", "空响应"
        if len(data) > 25 * 1024 * 1024:
            return "", "超25MB"
        suffix = url_image_suffix(url, ct)
        fd, path = tempfile.mkstemp(prefix="xmpp_img_", suffix="." + suffix)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return path, ""

    async def _send_local_images(self, chat_jid: str, full_text: str):
        roots = await self._fence_roots()
        blocked = []  # S164：(原因, 路径) 收集——静默拦截会让模型以为图已发出
        # S214：ASCII lookbehind 断头——旧版会把 http://x/a.png 抓成 "p://x/a.png"、  # sec-audit:allow
        # 把 markdown 相对目标 out/a.png 抓成 "/a.png" 造成误拦与误报；仅允许词首的
        # 真绝对路径（盘符或 / 开头且前面不是 ASCII 词字符/./:/斜杠）进入本管道。
        for m in re.finditer(r"(?<![A-Za-z0-9_.:/\\-])([A-Za-z]:[\\/][^\s|\"'<>\[\]]+|/[^\s|\"'<>\[\]]+)"
                             r"(" + "|".join(re.escape(e) for e in IMAGE_EXTS) + r")",
                             full_text, re.IGNORECASE):
            raw = m.group(0)
            if not self._fence_ok(raw, roots):
                logging.getLogger("app").warning("[XMPP] 拒绝外发围栏外路径: %s", raw)
                blocked.append(("围栏外", raw))
                continue
            if not os.path.isfile(raw):
                blocked.append(("文件不存在", raw))
                continue
            if not self._xep0363_supported:
                await self._send_text(chat_jid, f"（图片暂无法上传：{os.path.basename(raw)}，"
                                                "服务器 XEP-0363 不可用）")
                continue
            try:
                url = await self._upload_and_share(chat_jid, raw)
                if not url:
                    # 具体原因已由 _upload_and_share 发文字并记 app 日志
                    pass
            except Exception as e:
                logging.getLogger("app").error("[XMPP] 图片外发失败: %r", e, exc_info=True)
                await self._send_text(chat_jid, f"（图片上传失败：{os.path.basename(raw)}，{e}）")
        # S377：markdown 图片目标三分类（split_md_image_targets）——http(s) 统一
        # 服务端拉取+XEP-0363 上传（本机/局域网/公网外链同管线：手机客户端零依赖、
        # 离家用不裂图，防盗链/过期失败进 blocked 走 S164 闭环）；工作区相对路径
        # 走 S214 原管线；绝对路径第一遍扫描已覆盖，避免双发。单条上限 10 张。
        url_targets, md_targets = split_md_image_targets(full_text)
        _URL_FETCH_CAP = 10
        _overflow = max(0, len(url_targets) - _URL_FETCH_CAP)
        for _url in url_targets[:_URL_FETCH_CAP]:
            if not self._xep0363_supported:
                await self._send_text(chat_jid, f"（图片暂无法上传：{_url[:60]}，"
                                                "服务器 XEP-0363 不可用）")
                continue
            _path, _why = await self._fetch_image_to_temp(_url)
            if not _path:
                logging.getLogger("app").warning("[XMPP] URL 图拉取失败: %s（%s）", _url[:100], _why)
                blocked.append(("拉取失败", _url))
                continue
            try:
                await self._upload_and_share(chat_jid, _path)
            except Exception as e:
                logging.getLogger("app").error("[XMPP] URL 图外发失败: %r", e, exc_info=True)
                blocked.append(("上传失败", _url))
            finally:
                try:
                    os.remove(_path)
                except OSError:
                    pass
        if _overflow:
            await self._send_text(chat_jid,
                                  f"（本条另有 {_overflow} 张图超单条 {_URL_FETCH_CAP} 张上限，"
                                  "以 URL 原文直发未转附件）")
        if md_targets:
            ws = await self._workspace_root()
            for target in md_targets:
                resolved, why = resolve_workspace_rel(target, ws)
                if not resolved:
                    logging.getLogger("app").warning("[XMPP] 拒绝相对路径图片: %s（%s）", target, why)
                    blocked.append((why, target))
                    continue
                if not self._xep0363_supported:
                    await self._send_text(chat_jid, f"（图片暂无法上传：{os.path.basename(resolved)}，"
                                                    "服务器 XEP-0363 不可用）")
                    continue
                try:
                    url = await self._upload_and_share(chat_jid, resolved)
                    if not url:
                        pass  # 具体原因已由 _upload_and_share 发文字并记 app 日志
                except Exception as e:
                    logging.getLogger("app").error("[XMPP] 相对路径图片外发失败: %r", e, exc_info=True)
                    await self._send_text(chat_jid, f"（图片上传失败：{os.path.basename(resolved)}，{e}）")
        if not blocked:
            return
        # S164 外发闭环：拦截必须反馈——注入提醒让下一轮模型自愈重发，
        # 用户侧同步简报（此前静默 continue 使模型对丢图毫无感知）。
        seen, uniq = set(), []
        for why, p in blocked:
            if p not in seen:
                seen.add(p)
                uniq.append((why, p))
        detail = "; ".join(f"{why}: {p}" for why, p in uniq[:4])
        names = "、".join(os.path.basename(p) for _, p in uniq[:4])
        self.memoryList.setdefault(chat_jid, []).append({
            "role": "user",
            "name": "system_note",  # S166：元频道注记（会话卡渲染过滤，模型上下文保留）
            "content": ("【系统提示】你上一条回复中的图片路径被拦截，图片没有发出（"
                        + detail + ("；另有若干" if len(uniq) > 4 else "") + "）。"
                        "这些文件不存在或位于允许外发目录之外。"
                        "工作区内的文件可直接用工作区相对路径外发（如 ![图](output/a.png)）；"
                        "区外文件请先用 list_files 等工具确认文件的真实绝对路径"
                        "（必须指向实际存在的文件），再以 markdown 图片语法重新发送；"
                        "若本就不需要发图则忽略本提示。"),
        })
        await self._persist_conv(chat_jid)
        await self._send_text(chat_jid, f"⚠ 有 {len(uniq)} 个图片路径被拦截（{names}），"
                                        "已提醒模型修正路径后重发（工作区内图片可用相对路径）。")

    async def _upload_and_share(self, chat_jid: str, file_path: str) -> Optional[str]:
        size = os.path.getsize(file_path)
        name = os.path.basename(file_path)
        mime = "image/" + name.rsplit(".", 1)[-1].lower().replace("jpg", "jpeg")
        app = logging.getLogger("app")
        reasons = []
        for service in await self._discover_upload_services():
            put_url, get_url, kind = await self._request_slot(service, name, size)
            if not put_url:
                reasons.append(f"{service}:{kind or 'no-slot'}")
                continue
            if not await self._gate_https(put_url):
                u = urlparse(put_url)
                hp = f"{u.hostname}:{u.port or 443}"
                app.warning("[XMPP] 图片上传被拒：上传主机 %s 证书未获信任（已入待审阅）", hp)
                await self._send_text(chat_jid, f"（图片上传被拒：上传主机 {hp} 证书未获信任，"
                                                "请在 SAP 设置→XMPP 卡片完成证书审阅，"
                                                "或将其加入证书豁免白名单）")
                return None
            with open(file_path, "rb") as f:
                data = f.read()
            async with self.session.put(put_url, data=data,
                                        ssl=self._aio_ssl(put_url),
                                        headers={"Content-Type": "application/octet-stream"}) as resp:
                if resp.status not in (200, 201):
                    app.warning("[XMPP] XEP-0363 PUT 返回 HTTP %s（%s）", resp.status, name)
                    await self._send_text(chat_jid, f"（图片上传失败：存储服务器返回 HTTP {resp.status}）")
                    return None
            self._upload_service_jid = service
            app.info("[XMPP] 图片已上传: %s (%s)", get_url, name)
            self._send_sims(chat_jid, get_url, name, size, mime)
            return get_url
        if reasons and all(r.endswith(":noservice") for r in reasons):
            self._xep0363_supported = False
            why = "服务器未启用 XEP-0363"
        else:
            why = "上传服务暂不可用"
        app.warning("[XMPP] 图片上传失败：%s（%s）", why, "; ".join(reasons))
        await self._send_text(
            chat_jid, f"（图片上传失败：{why}；{'，'.join(r.split(':')[0] for r in reasons[:3])}）")
        return None

    async def _discover_upload_services(self) -> List[str]:
        """S72: 候选顺序表（disco 命中优先+惯例名），逐候选试到成功，不再一次失败定死。"""
        if self._upload_service_jid:
            return [self._upload_service_jid]
        items = []
        try:
            disco = await self.xmpp.plugin["xep_0030"].get_items(jid=self.domain, timeout=10)
            for it in disco.xml.findall(".//{%s}item" % DISCO_ITEMS_NS):
                items.append((it.get("jid"), it.get("name")))
        except Exception as e:
            logging.getLogger("app").info("XEP-0363 disco 发现失败（改用惯例名）: %r", e)
        return pick_upload_services(items, self.domain)

    async def _request_slot(self, service_jid: str, name: str, size: int):
        iq = self.xmpp.Iq(stype="get", sto=service_jid)
        iq.xml.append(build_slot_request(name, size))
        try:
            resp = await iq.send(timeout=15)
        except Exception as e:
            xml = getattr(getattr(e, "iq", None), "xml", None)
            kind = slot_error_kind(xml) if xml is not None else "error"
            logging.getLogger("app").info("XEP-0363 slot 请求失败(%s): %r", service_jid, e)
            return None, None, kind
        slot = resp.xml.find("{%s}slot" % UPLOAD_NS)
        if slot is None:
            return None, None, "noservice"
        put = slot.find("{%s}put" % UPLOAD_NS)
        get = slot.find("{%s}get" % UPLOAD_NS)
        return (put.get("url") if put is not None else None,
                get.get("url") if get is not None else None,
                None if put is not None else "noservice")

    def _send_sims(self, chat_jid: str, url: str, name: str, size: int, mime: str):
        # S75: slixmpp 1.17 StanzaBase 无 m*/b* kwargs 魔法（bto= 直接 TypeError，
        # 潜伏自 M5，S72 打通上传后首次暴露）——改显式属性赋值。
        # S76: 附件三件套与桥接同构（客户端只认 reference/media-sharing+oob），
        # body 置于附件元素之后（桥接实证的对现代客户端顺序模式）。
        msg = self.xmpp.Message()
        msg["to"] = chat_jid
        msg["type"] = "chat"
        for el in build_file_share(url, name, size, mime):
            msg.xml.append(el)
        msg["body"] = f"📎 {name}\n{url}"
        msg.send()
        logging.getLogger("app").info("[XMPP] 附件消息已发: %s → %s (%s)", name, chat_jid, url)

    # -------------------- 行为引擎（主动事件） --------------------
    async def execute_behavior_event(self, chat_jid: str, behavior_item: BehaviorItem):
        # S71：空 chat_jid（diary/behavior 引擎空目标语义）-> 展开已配置目标；仍空则告警跳过。
        if not chat_jid:
            targets = [t for t in (self.behaviorTargetJids or []) if t]
            if not targets:
                logging.getLogger("app").warning(
                    "[XMPP] 行为事件无目标 JID（未配置行为目标），跳过本次事件")
                return
            for t in dict.fromkeys(targets):
                await self.execute_behavior_event(t, behavior_item)
            return
        # S71：slixmpp 流绑定 bot 线程 loop，而行为/日记派发在 server 主 loop ->
        # 整个事件协程桥接回 bot loop 执行（run_coroutine_threadsafe，对齐 feishu 先例）。
        bot_loop = None
        ref = self._manager_ref() if self._manager_ref else None
        if ref is not None:
            bot_loop = getattr(ref, "loop", None)
        if bot_loop is not None and not bot_loop.is_closed():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not bot_loop:
                fut = asyncio.run_coroutine_threadsafe(
                    self._execute_behavior_event(chat_jid, behavior_item), bot_loop)
                await asyncio.wrap_future(fut)
                return
        await self._execute_behavior_event(chat_jid, behavior_item)

    @llm_gate.gated
    async def _execute_behavior_event(self, chat_jid: str, behavior_item: BehaviorItem):
        prompt_content = await self._resolve_behavior_prompt(behavior_item)
        if not prompt_content:
            return
        if chat_jid not in self.memoryList:
            self.memoryList[chat_jid] = await self._restore_conv(chat_jid)
        instruction = (f"[system]: {prompt_content}\n"
                       "（框架自主行动轮：只做上面这一件事并纯文本回复，"
                       "不要延续或恢复此前会话里的任何任务。）")
        # S345：瘦身上下文——剥离工具链条目、仅留近期纯文本尾部，
        # 马拉松任务历史挟惯性压倒弱指令是夺舍事故的入口
        messages = im_chain.autonomy_context_tail(self.memoryList[chat_jid]) \
            + [{"role": "user", "content": instruction}]
        self.memoryList[chat_jid].append({"role": "user", "content": instruction})
        try:
            client = AsyncOpenAI(api_key=internal_token(),
                                 base_url=f"http://127.0.0.1:{get_port()}/v1")
            resp = await client.chat.completions.create(
                model=self.XmppAgent, messages=messages, stream=False,
                extra_body={"is_app_bot": True, "platform": "xmpp",
                            "behavior_trigger": True,
                            "ephemeral": self._eph_peer(chat_jid),  # S383：无痕 JID 行为轮同闸
                            "conversation_id": f"im:xmpp:{chat_jid}",
                            **self._tools_override(),
                            **behavior_item.tools_override()})
            reply = (resp.choices[0].message.content or "").strip()
            if not reply:
                log_empty_reply("xmpp-behavior", chat_jid)
                return
            self.memoryList[chat_jid].append({"role": "assistant", "content": reply})
            await self._send_text(chat_jid, reply)
            await self._send_local_images(chat_jid, reply)
            await self._persist_conv(chat_jid)
        except Exception as e:
            logging.getLogger("app").error(f"XMPP 行为事件失败: {e}")

    async def _resolve_behavior_prompt(self, behavior_item: BehaviorItem) -> Optional[str]:
        try:
            content = getattr(behavior_item, "content", None)
            if content:
                return content
            prompt = getattr(getattr(behavior_item, "action", None), "prompt", None)
            return prompt or None
        except Exception:
            return None


def build_restart_notice(n_steps: int) -> str:
    """S359: 重启遗留硬通知文案（xmpp=唯一有 _merge_inflight 进度回补的平台，
    措辞可以承诺继续；其他平台走服务端软通知见 chat_endpoint_helpers）。"""
    if n_steps > 0:
        return (f"⚠️ 上一轮被后端重启打断：已完成约 {n_steps} 步工具调用的进度已保留，"
                "发任意消息即可在已有进度上继续。")
    return ("⚠️ 上一轮被后端重启打断（未完成部分无进度保留），"
            "发任意消息可重新开始。")
