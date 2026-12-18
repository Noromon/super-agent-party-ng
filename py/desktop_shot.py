# -*- coding: utf-8 -*-
"""S390: 一手桌面截图工具（物理分辨率+黑帧自检）。

事故：模型手搓 PowerShell .NET CopyFromScreen 截屏——DPI 不感知进程被 DWM
虚拟化（高分屏高缩放只截到一部分像素，GUI 小字糊成一团），且 BitBlt 撞窗口转换
瞬间截到全黑帧，模型拿烂图幻觉解说连截 6 张绕圈。server 主进程已在
server.py 顶部声明 DPI 感知（S390-A），本模块 ImageGrab 直取物理像素；
窗口裁剪、黑帧重试、隐私前台窗护栏内置，结果落 uploaded_files 走
S243 一手像素注入管道（see_desktop 已入 _BROWSER_VISION_TOOLS）。
"""
import asyncio
import hashlib
import io
import logging
import os

logger = logging.getLogger("app")

FLAT_VAR = 1.0  # 亮度方差阈值：低于=纯色/黑帧（BitBlt 采集时机失败的签名）


def flatness(img) -> float:
    small = img.convert("L").resize((32, 32))
    px = list(small.getdata())
    if not px:
        return 0.0
    mean = sum(px) / len(px)
    return sum((v - mean) ** 2 for v in px) / len(px)


def find_window(title_substr):
    """标题子串匹配（大小写不敏感）首个可见非空矩形窗口。
    返回 (l, t, r, b, title)（物理像素）或 None。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []
    needle = (title_substr or "").casefold()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _l):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        t = buf.value or ""
        if needle and needle in t.casefold():
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                if r.right - r.left > 1 and r.bottom - r.top > 1:
                    found.append((r.left, r.top, r.right, r.bottom, t))
                    return False
        return True

    user32.EnumWindows(_cb, 0)
    return found[0] if found else None


def grab_sync(target, window_title):
    """同步抓取体（线程内执行）。返回 (jpeg_bytes, note)；
    纯色帧返回 (None, note)；业务性失败 raise RuntimeError(原因)。"""
    from PIL import ImageGrab
    img = ImageGrab.grab(all_screens=True)
    note = f"full {img.width}x{img.height}"
    if str(target or "full").lower() == "window":
        rect = find_window(window_title)
        if not rect:
            raise RuntimeError(f"未找到标题匹配（可见且非空矩形）的窗口: {window_title!r}")
        wl, wt, wr, wb, wtitle = rect
        bbox = getattr(img, "bbox", None) or (0, 0, 0, 0)
        left, top = max(wl - bbox[0], 0), max(wt - bbox[1], 0)
        right, bottom = min(wr - bbox[0], img.width), min(wb - bbox[1], img.height)
        if right - left < 40 or bottom - top < 40:
            raise RuntimeError(f"窗口 {wtitle!r} 几乎不在屏幕范围内，无可裁剪内容")
        img = img.crop((left, top, right, bottom))
        note = f"window {wtitle!r} {img.width}x{img.height}"
    if flatness(img) < FLAT_VAR:
        return None, note
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=88)
    return buf.getvalue(), note


def privacy_refused() -> bool:
    """护栏：前台窗口命中旁观引擎隐私关键词 → 拒截（S371 同语义）。
    判定链任何异常=放行（与旧行为兼容）。"""
    try:
        from py import screen_watcher as _sw
        from py.srv_ref import srv as _srv
        cfg = ((_srv().settings or {}).get("screenWatchSettings") or {})  # S391: 键名修正（S390 误读了 Watcher 变体拼法）
        kws = cfg.get("privacyKeywords")
        kws = kws if isinstance(kws, list) else list(_sw.DEFAULT_PRIVACY_KEYWORDS)
        return bool(_sw.privacy_blocked(_sw.foreground_window_title(), kws))
    except Exception:
        return False


async def see_desktop(target: str = "full", window_title: str = "") -> str:
    """桌面截图工具入口：永不 raise。黑帧（纯色图）300ms 后自动重试一次
    （窗口转换/合成未就绪属瞬态，实证 3 秒后重截即正常）。"""
    try:
        from py.get_setting import UPLOAD_FILES_DIR
    except Exception:
        return "错误：截图存储目录不可用"
    if privacy_refused():
        return "已拒绝截图：当前前台窗口命中隐私关键词（屏幕观察隐私保护机制，可在屏幕旁观设置中调整关键词）"
    data = note = None
    for attempt in (1, 2):
        try:
            data, note = await asyncio.to_thread(grab_sync, target, window_title)
        except RuntimeError as e:
            return f"错误：{e}"
        except Exception as e:
            logger.warning("[S390] desktop_screenshot 抓取异常: %r", e)
            return f"错误：抓取异常 {e!r}"
        if data is not None:
            break
        if attempt == 1:
            logger.info("[S390] 截图为纯色黑帧，300ms 后自动重试一次")
            await asyncio.sleep(0.3)
    if data is None:
        return ("错误：两次抓取均为纯色画面（可能为 GPU 独占/受保护渲染或屏幕瞬态），"
                "请让用户直接查看屏幕，或稍后再试")
    try:
        os.makedirs(UPLOAD_FILES_DIR, exist_ok=True)
        unique = "desktop_" + hashlib.md5(data).hexdigest()[:16] + ".jpg"
        dest = os.path.join(UPLOAD_FILES_DIR, unique)
        with open(dest, "wb") as f:
            f.write(data)
        from py import ephemeral as _eph
        _eph.track(dest)  # S382：无痕会话落盘件进台账
    except Exception as e:
        return f"错误：截图落盘失败 {e!r}"
    from py.get_setting import get_host, get_port
    url = f"http://{get_host()}:{get_port()}/uploaded_files/{unique}"
    return (f"Images attached for direct viewing: {url}\n"
            f"(FIRST-HAND 桌面截图 {note}：实际像素将随本轮直接附上，请据图亲自判断并作答；"
            "若画面文字仍不清，用 target=window + window_title 缩小到目标窗口再截。)")
