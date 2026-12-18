# -*- coding: utf-8 -*-
"""S215 旁观者内核：亚实时屏幕视觉观察 → 结构化事件 → jsonl。

总规划（用户已批）：采集→视觉理解→情景记忆(S216)→对话注入(S217)→主动发言(S218)。
本期内核约束：默认关闭；aHash 场景门控——画面未变不调 VLM（成本命门）；前台窗口
标题命中隐私黑名单直接跳帧（密码管理器等，敏感画面不进 VLM）；视觉严格用
settings['vision'] 卡，不回退主卡（主卡常为纯文本）；pyautogui/PIL 可选导入
（Docker/无头自动禁用，沿用 computer_use_tool 语义）；截图只看，绝不碰键鼠。
循环未启用时空转（仿 diary_engine），保存设置经 update_config 热更新。
"""
import asyncio
import base64
import ctypes
import datetime
import io
import json
import logging
import os
import time
from typing import Optional

from py import llm_gate
from py import screen_memory
from py import screen_observe
from py import screen_speak
from py.get_setting import SCREEN_WATCH_DIR, load_settings, vision_max_kwargs
from py.llm_recovery import acreate

GUI_AVAILABLE = False
try:
    import pyautogui
    from PIL import Image
    GUI_AVAILABLE = True
except Exception as _e:  # 无头环境不 crash，观察功能自动不可用
    logging.getLogger("app").info(f"⚠️ [ScreenWatcher] 屏幕采集不可用 (缺 pyautogui/PIL): {_e}")

DEFAULT_PRIVACY_KEYWORDS = ("1password", "keepass", "lastpass", "bitwarden",
                            "dashlane", "密码管理器", "凭据管理")
_VLM_PROMPT = (
    "这是用户桌面的当前屏幕截图。分析前景窗口内容，严格只输出 JSON（不要代码围栏、"
    '不要任何其他文字）：{"summary": "用中文一句话描述前景内容与关键信息(80字内)", '
    '"activity": "在 coding|browsing|chatting|meeting|gaming|idle|other 中选一个", '
    '"importance": 1到5的整数（5=用户可能需关注，如报错弹窗/任务完成/异常；'
    "1=常规无信息量）}"
)


def foreground_window_title() -> str:
    """Windows 前台窗口标题（ctypes user32，零新依赖）；非 win32/失败返回 ""。"""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        return buf.value or ""
    except Exception:
        return ""


def privacy_blocked(title: Optional[str], keywords) -> bool:
    """前台标题命中隐私黑名单（大小写不敏感子串）→ 该帧不进 VLM。"""
    t = (title or "").lower()
    return any(str(k).strip().lower() in t for k in (keywords or ()) if str(k).strip())


def compute_ahash(img) -> int:
    """8x8 均值哈希（PIL 灰度缩放，零新依赖），返回 64 位 int。"""
    gray = img.convert("L").resize((8, 8), Image.BILINEAR)
    px = list(gray.getdata())
    avg = sum(px) / len(px)
    h = 0
    for p in px:
        h = (h << 1) | (1 if p > avg else 0)
    return h


def mean_rgb(img):
    """8x8 RGB 通道均值。纯色帧 aHash 恒为 0（黑屏与蓝屏同哈希）——
    场景变化门控必须叠加本值差，纯色/大面积换色才不会漏检。"""
    px = list(img.convert("RGB").resize((8, 8), Image.BILINEAR).getdata())
    return tuple(sum(p[i] for p in px) // len(px) for i in range(3))


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def rgb_shift(a, b) -> int:
    """两组 RGB 均值的最大通道绝对差（0-255）。"""
    return max(abs(x - y) for x, y in zip(a, b))


def scene_changed(prev_hash, prev_rgb, cur_hash, cur_rgb,
                  threshold: int, rgb_threshold: int) -> bool:
    """场景是否变化：aHash 汉明距离达标 或 RGB 均值大幅漂移（救纯色/大面积换色
    盲区——纯色帧 aHash 恒 0，仅靠汉明距离会把黑屏换蓝屏误判为"未变"）。"""
    if prev_hash is None or prev_rgb is None:
        return True
    return (hamming(prev_hash, cur_hash) >= threshold
            or rgb_shift(prev_rgb, cur_rgb) >= rgb_threshold)


def encode_jpeg_data_uri(img, max_width: int) -> str:
    """缩放到限宽 JPEG data URI：VLM 只喂压缩帧，控制 token 成本。"""
    if max_width and img.width > max_width:
        img = img.resize((max_width, max(1, int(img.height * max_width / img.width))),
                         Image.LANCZOS)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def parse_vlm_json(text: Optional[str]) -> dict:
    """VLM 输出 → 事件字段。容错：剥围栏/首尾大括号提取；失败整段降为 summary。"""
    t = (text or "").strip()
    s, e = t.find("{"), t.rfind("}")
    if s != -1 and e > s:
        try:
            d = json.loads(t[s:e + 1])
            if isinstance(d, dict):
                imp = d.get("importance")
                return {"summary": str(d.get("summary") or "").strip()[:200],
                        "activity": str(d.get("activity") or "").strip()[:40],
                        "importance": imp if isinstance(imp, int) and 1 <= imp <= 5 else None}
        except Exception:
            pass
    return {"summary": t[:200], "activity": "", "importance": None}


class ScreenWatcher:
    """常驻观察循环：门控截图→vision 卡 VLM→事件 jsonl 追加。未启用零动作。"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._inited = False
        return cls._instance

    def __init__(self):
        if self._inited:
            return
        self._inited = True
        self.config = {}
        self.is_running = False
        self._stop_event = None
        self._observe_task = None
        self._last_capture = 0.0
        self._last_hash = None
        self._last_rgb = None
        self._cooldown_until = 0.0
        self._last_maintain = 0.0
        self._vlm_missing_warned = False
        self._warmup_since = 0.0
        self._warmup_last_on = False
        self._enabled_last_on = False
        self._speak_tasks = set()  # S391: 在途发言任务登记表（关闭连带撤销+背压计数）

    def _cancel_speak_tasks(self, reason):
        """S391：撤销全部在途发言生成（曾裸 create_task 无登记，关闭开关后
        发言仍继续打主链——关闭后引擎猛跑事故链之一）。"""
        if not self._speak_tasks:
            return
        n = len(self._speak_tasks)
        for t in list(self._speak_tasks):
            t.cancel()
        self._speak_tasks.clear()
        logging.getLogger("app").info(f"[S391] {reason}，撤销在途旁观发言 ×{n}")

    def update_config(self, cfg):
        self.config = dict(cfg) if isinstance(cfg, dict) else {}
        self._vlm_missing_warned = False
        # S290：配置保存=用户手动干预——观察退避立即清零（曾故障：远端错误后
        # 300s 退避期内拨开关完全无效，用户只能干等或重启）
        if self.config.get("enabled") and self._cooldown_until:
            self._cooldown_until = 0.0
            logging.getLogger("app").info("[ScreenWatcher] 配置已更新，观察退避已清除（即时重试）")
        # S391：enabled 降沿（开→关）=用户静默意愿——在途发言立即撤销
        if self._enabled_last_on and not self.config.get("enabled"):
            self._cancel_speak_tasks("旁观已关闭")

    def _cfg_int(self, name, default):
        try:
            v = int(self.config.get(name, default) or default)
            return v if v > 0 else default
        except (TypeError, ValueError):
            return default

    def _interval(self):
        return max(2, self._cfg_int("intervalSeconds", 5))

    def _warmup_seconds(self):
        # S275：预热冷静期时长（0-600 秒；0=立即开始观察）。
        try:
            v = int(self.config.get("warmupSeconds", 30))
        except (TypeError, ValueError):
            return 30
        return min(600, max(0, v))

    def _privacy_keywords(self):
        kws = self.config.get("privacyKeywords")
        return kws if isinstance(kws, list) else list(DEFAULT_PRIVACY_KEYWORDS)

    # ---------------- S371 发言多帧（看视频效果） ----------------

    def _burst_cfg(self):
        """(mode, count, step) 钳制：mode∈{single,burstBefore,burstAfter}，
        count∈[2,8]，step∈[0.3,3.0]；非法/缺失= single（零回归默认）。"""
        sp = self.config.get("speak")
        sp = sp if isinstance(sp, dict) else {}
        mode = str(sp.get("frameMode") or "single")
        if mode not in ("burstBefore", "burstAfter"):
            mode = "single"
        try:
            n = int(sp.get("frameCount", 5))
        except (TypeError, ValueError):
            n = 5
        try:
            step = float(sp.get("frameStepSeconds", 1.0))
        except (TypeError, ValueError):
            step = 1.0
        return mode, min(8, max(2, n)), min(3.0, max(0.3, step))

    async def _sample_burst(self, first_img=None):
        """连采 frameCount 帧（间隔 frameStepSeconds，仅截图零 VLM）。
        first_img=起始帧（burstBefore 用刚过门控的那帧，i=0 直接复用）。
        返回 (frames, last_img)：frames=旧→新 b64 列表（**相邻 aHash 去重**，
        静止画面自动退化 1 帧不浪费 token）；last_img=最新一帧 PIL（水印/VLM 用）。
        总耗时=(count-1)×step。"""
        _mode, n, step = self._burst_cfg()
        maxw = self._cfg_int("maxImageWidth", 768)
        frames, last_img, last_hk = [], None, None
        img = first_img
        for i in range(n):
            if i > 0 or img is None:
                img = self._grab()
            last_img = img
            b64 = encode_jpeg_data_uri(img, maxw).split(",", 1)[1]
            # 去重键=aHash+RGB 均值（S215 注释：纯色帧 aHash 恒 0，须叠加 rgb）
            hk = (compute_ahash(img), mean_rgb(img))
            if last_hk is None or hk != last_hk:
                frames.append(b64)
            last_hk = hk
            if i < n - 1:
                await asyncio.sleep(step)
        return frames, last_img

    # ---------------- 生命周期（仿 diary_engine） ----------------

    async def start(self):
        self._stop_event = asyncio.Event()
        self.is_running = True
        self._warmup_since = time.time()  # S275：引擎启动即进入预热冷静期
        logging.getLogger("app").info(
            f"[ScreenWatcher] 旁观引擎已启动 (GUI可用: {GUI_AVAILABLE}, 默认未启用)")
        try:
            while not self._stop_event.is_set():
                try:
                    await self._tick()
                except Exception as e:
                    logging.getLogger("app").error(f"[ScreenWatcher] tick 异常: {e}")
                await asyncio.sleep(1)
        finally:
            self.is_running = False
            logging.getLogger("app").info("[ScreenWatcher] 旁观引擎已退出")

    def stop(self):
        self.is_running = False
        if self._stop_event:
            self._stop_event.set()
        if self._observe_task and not self._observe_task.done():
            self._observe_task.cancel()
        self._cancel_speak_tasks("旁观引擎停止")  # S391

    # ---------------- 循环 ----------------

    async def _tick(self):
        # S216：记忆层维护（48h 明细清理/30 天摘要清理/昨日摘要）——不受 enabled
        # 支配：旁观停用后存量数据仍照常到期清理。每小时节流，失败仅告警。
        now = time.time()
        if now - self._last_maintain >= self._cfg_int("maintainSeconds", 3600):
            self._last_maintain = now
            try:
                await asyncio.to_thread(screen_memory.maintain, self.config)
            except Exception as e:
                logging.getLogger("app").warning(f"[ScreenWatcher] 记忆层维护异常: {e}")
        # S275：预热冷静期——开启后前 N 秒完全不采集（不截图/不进 VLM/不发言），
        # 防止刚拨开关就被上一秒的残留画面触发观察/发言。start、观察总开关上升沿、
        # warmupEnabled 上升沿都会重置计时；关闭期间不计时（重新打开必经历完整冷静期）。
        enabled_on = bool(self.config.get("enabled", False))
        warm_on = bool(self.config.get("warmupEnabled", False))
        if enabled_on and warm_on and (not self._warmup_last_on or not self._enabled_last_on):
            self._warmup_since = now
        self._warmup_last_on = warm_on
        self._enabled_last_on = enabled_on
        if not enabled_on or not GUI_AVAILABLE:
            return
        if warm_on and now - self._warmup_since < self._warmup_seconds():
            return
        # S290：退避到期显式复归并留痕（曾静默，用户无从判断引擎死活）
        if self._cooldown_until and now >= self._cooldown_until:
            self._cooldown_until = 0.0
            logging.getLogger("app").info("[ScreenWatcher] 退避到期，恢复观察尝试")
        if now < self._cooldown_until or now - self._last_capture < self._interval():
            return
        if self._observe_task is not None and not self._observe_task.done():
            return  # 单飞：一次观察未完不叠任务
        self._last_capture = now
        self._observe_task = asyncio.create_task(self._observe_once())

    async def _observe_once(self):
        # S290：场景水印快照——失败时回滚。曾死锁：hash 在调 VLM 前已更新，
        # 失败退避期间画面未变 → 到期重试被场景门控吞掉，静止画面下永不重试。
        _prev_pair = (self._last_hash, self._last_rgb)
        try:
            settings = await load_settings()
            # S226：观察/判断 VLM 的路由与请求参数独立解析；auto 模式完全委托 vision_model_cfg
            # （＝现状 unified 语义，零回归），main/vlm/custom 显式接管端点。
            vision = screen_observe.resolve_observe_cfg(settings)
            if not vision.get("enabled"):
                self._warn_vlm_missing()
                return
            observe_extra = screen_observe.build_observe_extra_body(settings)
            title = self._title()
            if privacy_blocked(title, self._privacy_keywords()):
                logging.getLogger("app").debug(
                    f"[ScreenWatcher] 隐私黑名单跳帧: {title[:80]}")
                return
            shot = self._grab()
            h = compute_ahash(shot)
            cur_rgb = mean_rgb(shot)
            if not scene_changed(self._last_hash, self._last_rgb, h, cur_rgb,
                                 self._cfg_int("changeThreshold", 6),
                                 self._cfg_int("rgbShiftThreshold", 24)):
                return  # 场景未变：跳过 VLM——成本命门，画面不动零调用
            # S371 burstBefore：决定发言的时刻先爆发连采——最后一帧（最新）=
            # VLM 输入与场景水印（事件描述与视频尾帧一致），整套=发言「视频」帧。
            _mode, _bn, _bs = self._burst_cfg()
            burst_frames = None
            vlm_img = shot
            if _mode == "burstBefore":
                burst_frames, vlm_img = await self._sample_burst(first_img=shot)
                h, cur_rgb = compute_ahash(vlm_img), mean_rgb(vlm_img)
            # S391 背压：引擎槽被主链占用、或在途旁观发言≥2 → 本轮跳过（不记失败
            # 不退避，水印回滚，下个 interval 自然重试）。实时观察宁可跳帧不排队
            # ——10s 间隔对慢引擎雪崩积压，关掉开关后引擎还要替积压烧很久。
            if len(self._speak_tasks) >= 2 or self._engine_slot_busy(vision.get("base_url")):
                self._last_hash, self._last_rgb = _prev_pair
                logging.getLogger("app").debug("[S391] 背压：引擎忙/发言在途≥2，本轮观察跳过")
                return
            self._last_hash, self._last_rgb = h, cur_rgb
            data_uri = encode_jpeg_data_uri(vlm_img, self._cfg_int("maxImageWidth", 768))
            # S225：附截图开关 + unifiedModel 双开时复用本次观察帧（VLM 已编码，零额外编码）取裸
            # base64，否则 None；局部变量随调用结束释放，内存≤1帧、绝不落盘。server 端二次门控兜底。
            _sp = self.config.get("speak")
            attach_on = isinstance(_sp, dict) and bool(_sp.get("attachScreenshot")) and bool(settings.get("unifiedModel"))
            attach_b64 = data_uri.split(",", 1)[1] if attach_on else None
            t0 = time.time()
            parsed = parse_vlm_json(await self._vlm(vision, data_uri, observe_extra))
            self._cooldown_until = 0.0
            now = time.time()
            ev = {"ts": round(now, 1),
                  "iso": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                  "title": (title or "")[:120], "took_s": round(now - t0, 1), **parsed}
            await asyncio.to_thread(self._append_event, ev)
            await self._maybe_speak(ev, attach_b64, burst_frames, _mode)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._last_hash, self._last_rgb = _prev_pair  # S290：回滚，退避到期必再进 VLM
            cd = self._cfg_int("vlmFailCooldownSeconds", 300)
            self._cooldown_until = time.time() + cd
            logging.getLogger("app").warning(
                f"[ScreenWatcher] 观察失败，冷却 {cd}s 再试: {e!r}")

    def _warn_vlm_missing(self):
        self._cooldown_until = time.time() + self._cfg_int("vlmFailCooldownSeconds", 300)
        if not self._vlm_missing_warned:
            self._vlm_missing_warned = True
            logging.getLogger("app").warning(
                "[ScreenWatcher] vision 角色未启用/未配置，旁观已退避"
                "（请在设置→视觉模型 配置后自动恢复）")

    def _append_event(self, ev):
        os.makedirs(SCREEN_WATCH_DIR, exist_ok=True)
        with open(os.path.join(SCREEN_WATCH_DIR, "screen_log.jsonl"), "a",
                  encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    async def _maybe_speak(self, ev, attach_b64=None, burst_frames=None, mode="single"):
        """S218：高重要度事件主动发言——防骚扰闸门为 screen_speak 纯函数；发送
        复用 behavior 平台 handler 契约（空 chat_id=平台展开用户配置的行为目标，
        频道配置体验与行为系统一致）。发言失败绝不影响观察主链路。
        S225：attach_b64 非空（attachScreenshot+unifiedModel 双开且本帧可用）时随发言项附帧，
        仅注入本次发言生成调用，绝不进输出/记忆/落盘。
        S371 多帧：burstBefore 用决策时已采的 burst_frames；burstAfter 在决定发言后
        （should_speak+platforms 双闸通过=不发言零采样）才连采；>1 帧走 screen_images
        （旧→新），并让 prompt 声明连续帧语义。"""
        cfg = self.config.get("speak")
        if not isinstance(cfg, dict) or not cfg.get("enabled", False):
            return
        # S391 TTL：分析链路过慢=画面早已翻篇（VLM 无限生成/引擎排队时尤甚）——
        # 单帧采集+分析耗时超过 maxAge 只存档不发言，防陈旧解说炸出。
        max_age = self._cfg_int("speakMaxAgeSeconds", 90)
        try:
            took = float(ev.get("took_s") or 0)
        except (TypeError, ValueError):
            took = 0.0
        if took > max_age:
            logging.getLogger("app").info(
                f"[旁观发言] 分析过慢（{took:.0f}s>{max_age}s），画面过期只存档不发言")
            return
        try:
            from py.behavior_engine import global_behavior_engine
            state = await asyncio.to_thread(screen_speak.load_state)
            ok, reason = screen_speak.should_speak(cfg, ev, state, time.time())
            if not ok:
                if screen_speak.is_busy_reason(reason):
                    logging.getLogger("app").info(f"[旁观发言] 本次不发: {reason}")
                return
            platforms = screen_speak.target_platforms(
                cfg, list(global_behavior_engine.handlers.keys()))
            if not platforms:
                logging.getLogger("app").warning(
                    "[旁观发言] 无可用平台 handler（对应 bot 未启用？）")
                return
            # S371：burstAfter=发言前爆发（此刻才采，零浪费）
            frames = burst_frames
            if mode == "burstAfter" and attach_b64:
                frames, _last = await self._sample_burst()
            multi = bool(frames and len(frames) > 1)
            item = screen_speak.build_behavior_item(ev, multi_frames=multi)
            if multi:
                item.screen_images = frames
            elif attach_b64:
                item.screen_image = attach_b64
            for p in platforms:
                # S391：登记在途任务（关闭连带撤销+背压计数；done 回调自摘除）
                t = asyncio.create_task(global_behavior_engine.handlers[p]("", item))
                self._speak_tasks.add(t)
                t.add_done_callback(self._speak_tasks.discard)
            screen_speak.record_sent(state, time.time())
            await asyncio.to_thread(screen_speak.save_state, state)
            logging.getLogger("app").info(
                f"[旁观发言] 已投递行为通道: {platforms}"
                + (f"（连续帧 ×{len(frames)}）" if multi else ""))
        except Exception as e:
            logging.getLogger("app").warning(f"[旁观发言] 投递失败: {e}")

    # ---------------- 真机接缝（单测整体替换，零真机依赖） ----------------

    @staticmethod
    def _engine_slot_busy(base_url) -> bool:
        """S391：观察目标引擎是否被主链占用（背压判据；观察 VLM 与主模型常同引擎
        直连不经闸门，这里主动查询共享槽位）。异常=不背压（放行观察）。"""
        try:
            from py import engine_gate
            return engine_gate.slot_busy(str(base_url or "").rstrip("/"))
        except Exception:
            return False

    def _grab(self):
        return pyautogui.screenshot()

    def _title(self):
        return foreground_window_title()

    @llm_gate.gated
    async def _vlm(self, vision, data_uri, extra_body=None):
        from openai import AsyncOpenAI
        client = AsyncOpenAI(api_key=vision.get("api_key"),
                             base_url=vision.get("base_url"),
                             timeout=self._cfg_int("vlmTimeoutSeconds", 60))
        extra = {}
        eb = dict(extra_body or {})
        # S226：思考/引擎参数经 extra_body（顶层 body 字段，LM Studio/llama.cpp/vLLM 由
        # 模板或引擎读取）；temperature 仍具名下发，除非预设/自定义参数已含 temperature。
        temp = vision.get("temperature")
        if isinstance(temp, (int, float)) and temp != 1 and "temperature" not in eb:
            extra["temperature"] = temp
        # S391→S392：①max_tokens=vision.max_tokens（与全部二手视觉共用单键，
        # 缺省 8192、0=无上限）；曾不设上限——冗长模型单发生成 200k+ token
        # 吃满上下文不止。②stream=True：非流式下客户端 60s 超时放手后引擎无从
        # abort，僵尸生成继续烧（事故链主责之一）；流式断开即传导引擎中断。
        resp = await acreate(
            lambda: client.chat.completions.create(
                model=vision.get("model"),
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": _VLM_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}}]}],
                stream=True,
                extra_body=eb, **vision_max_kwargs(vision), **extra),
            attempts=1, base_delay=1.0, label="s215-screen-watcher")
        parts = []
        try:
            async for ch in resp:
                if ch.choices and ch.choices[0].delta and ch.choices[0].delta.content:
                    parts.append(ch.choices[0].delta.content)
        finally:
            try:
                await resp.close()
            except Exception:
                pass
        return "".join(parts)


global_screen_watcher = ScreenWatcher()
