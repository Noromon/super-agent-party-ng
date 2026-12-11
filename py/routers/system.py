# -*- coding: utf-8 -*-
"""System control endpoints (ChromeMCP / Home Assistant / SQL bridges,
shutdown, proxy, ip, storage, language) moved verbatim out of
server.py in the R1 router migration (audit 09 item 6).  S66/RA-14: the
original `_srv` server-module binding was dead here (no handler reads it) and
was removed;  server imports this module, never the other way around.
"""

import logging

from py import app_state
from py.file_utils import (ALLOWED_EXTENSIONS, ALLOWED_IMAGE_EXTENSIONS,
                           ALLOWED_VIDEO_EXTENSIONS, get_internal_ip)
import asyncio
import os
import shutil
import signal
from fastapi import Request
from fastapi.responses import JSONResponse
from py.get_setting import IS_DOCKER, UPLOAD_FILES_DIR, load_settings
from py.mcp_clients import McpClient
from fastapi import APIRouter


router = APIRouter()

@router.post("/start_HA")
async def start_HA(request: Request):
    data = await request.json()
    API_TOKEN = data['data']['api_key']
    ha_config = {
        "type": "sse",
        "url": data['data']['url'].rstrip('/') + "/mcp_server/sse",
        "headers": {"Authorization": f"Bearer {API_TOKEN}"}
    }

    if app_state.HA_client is not None:
        # 已初始化过
        return JSONResponse({"status": "ready", "enabled": True})

    # 用来通知“连接失败”的事件
    conn_failed_event = asyncio.Event()
    failure_reason = None

    async def on_failure(error_message: str):
        nonlocal failure_reason
        failure_reason = error_message
        conn_failed_event.set()

    try:
        app_state.HA_client = McpClient()
        await app_state.HA_client.initialize("HA", ha_config, on_failure_callback=on_failure)

        # 等一小段时间验证连接确实活了
        try:
            # 5 秒内如果事件被 set，说明连接失败
            await asyncio.wait_for(conn_failed_event.wait(), timeout=5.0)
            # 走到这里说明失败了
            raise RuntimeError(f"HA client connection failed: {failure_reason}")
        except asyncio.TimeoutError:
            # 2 秒无事发生，认为连接成功
            pass

        return JSONResponse({"status": "ready", "enabled": True})

    except Exception as e:
        app_state.HA_client = None
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/stop_HA")
async def stop_HA():
    try:
        if app_state.HA_client is not None:
            await app_state.HA_client.close()
            app_state.HA_client = None
            logging.getLogger("app").info(f"HA client stopped")
        return JSONResponse({
            "status": "stopped",
            "enabled": False
        })
    except Exception as e:
        app_state.HA_client = None
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )


@router.post("/start_ChromeMCP")
async def start_ChromeMCP(request: Request):
    data = await request.json()
    chromeMCPSettings = data.get('data', {})

    # 1. 确定包名
    if chromeMCPSettings.get('mcpName', 'browser-mcp') == 'browser-mcp':
        target_package = "@browsermcp/mcp@latest"
    else:
        target_package = "@playwright/mcp@latest"

    # 2. 准备基础变量
    command = ""
    args = []
    
    # 3. 准备环境变量 (这是解决权限问题的关键！)
    env = os.environ.copy()

    # ★关键设置 A: 指定 Playwright 浏览器下载位置到用户可写目录
    # 避免它尝试写入系统目录或请求 sudo 权限
    # 获取当前应用运行目录下的 'browsers' 文件夹
    browser_storage = os.path.join(os.getcwd(), "browsers")
    if not os.path.exists(browser_storage):
        os.makedirs(browser_storage, exist_ok=True)
    
    env["PLAYWRIGHT_BROWSERS_PATH"] = browser_storage
    
    # ★关键设置 B: 告诉 npx 不要问 "Do you want to install..."
    # 虽然 args 里加了 -y，但设置这个环境变量是双重保险
    env["npm_config_yes"] = "true"

    # 4. 命令探测逻辑
    system_npx = shutil.which("npx")

    if system_npx:
        # --- 方案 A: 系统原生 npx (Docker 或 本地开发) ---
        logging.getLogger("app").info(f"Using system npx: {system_npx}")
        command = system_npx
        # 加上 -y 自动确认安装包
        args = ["-y", target_package] 
    
    else:
        # --- 方案 B: Electron 内部环境 ---
        electron_node = os.environ.get("ELECTRON_NODE_EXEC")
        electron_npm = os.environ.get("ELECTRON_NPM_CLI")
        
        if electron_node and electron_npm:
            logging.getLogger("app").info(f"System npx not found. Falling back to Electron Node.")
            command = electron_node
            # 构造: electron node npm-cli.js exec --yes -- @package
            # --yes 是 npm exec 的参数，表示自动安装缺失的包
            args = [electron_npm, "exec", "--yes", "--", target_package]
            
            # 必须设置，否则 Electron 会弹窗
            env["ELECTRON_RUN_AS_NODE"] = "1"
        else:
            return JSONResponse(
                status_code=500, 
                content={"error": "Node.js runtime not found."}
            )

    # 5. 组装配置
    Chrome_config = {
        "command": command,
        "args": args,
        "env": env
    }

    # ... (后续连接逻辑保持不变) ...
    if app_state.ChromeMCP_client is not None:
        return JSONResponse({"status": "ready", "enabled": True})

    conn_failed_event = asyncio.Event()
    failure_reason = None

    async def on_failure(error_message: str):
        nonlocal failure_reason
        failure_reason = error_message
        conn_failed_event.set()

    try:
        app_state.ChromeMCP_client = McpClient()
        await app_state.ChromeMCP_client.initialize(
            "ChromeMCP", 
            Chrome_config, 
            on_failure_callback=on_failure
        )
        
        # ... (等待连接逻辑) ...
        try:
            await asyncio.wait_for(conn_failed_event.wait(), timeout=5.0)
            raise RuntimeError(f"ChromeMCP client connection failed: {failure_reason}")
        except asyncio.TimeoutError:
            pass

        return JSONResponse({"status": "ready", "enabled": True})

    except Exception as e:
        app_state.ChromeMCP_client = None
        logging.getLogger("app").info(f"Start ChromeMCP Error: {e}")
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/stop_ChromeMCP")
async def stop_ChromeMCP():
    try:
        if app_state.ChromeMCP_client is not None:
            await app_state.ChromeMCP_client.close()
            app_state.ChromeMCP_client = None
            logging.getLogger("app").info(f"ChromeMCP client stopped")
        return JSONResponse({
            "status": "stopped",
            "enabled": False
        })
    except Exception as e:
        app_state.ChromeMCP_client = None
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )


@router.post("/start_sql")
async def start_sql(request: Request):
    data = await request.json()
    sql_args = []
    user = str(data['data'].get('user', '')).strip()
    password = str(data['data'].get('password', '')).strip()
    host = str(data['data'].get('host', '')).strip()
    port = str(data['data'].get('port', '')).strip()
    dbname = str(data['data'].get('dbname', '')).strip()
    dbpath = str(data['data'].get('dbpath', '')).strip()
    sql_url = ""
    if (data['data']['engine']=='sqlite'):
        sql_args = ["--from", "mcp-alchemy==2025.8.15.91819",
               "--refresh-package", "mcp-alchemy", "mcp-alchemy"]
        sql_url = f"sqlite:///{dbpath}"
        logging.getLogger("app").info(sql_url)
    elif (data['data']['engine']=='mysql'):
        sql_args = ["--from", "mcp-alchemy==2025.8.15.91819", "--with", "pymysql",
               "--refresh-package", "mcp-alchemy", "mcp-alchemy"]
        sql_url = f"mysql+pymysql://{user}:{password}@{host}:{port}/{dbname}"
    elif (data['data']['engine']=='postgres'):
        sql_args = ["--from", "mcp-alchemy==2025.8.15.91819", "--with", "psycopg2-binary",
               "--refresh-package", "mcp-alchemy", "mcp-alchemy"]
        sql_url = f"postgresql://{user}:{password}@{host}:{port}/{dbname}"
    elif (data['data']['engine']=='mssql'):
        sql_args = ["--from", "mcp-alchemy==2025.8.15.91819", "--with", "pymssql",
               "--refresh-package", "mcp-alchemy", "mcp-alchemy"]
        sql_url = f"mssql+pymssql://{user}:{password}@{host}:{port}/{dbname}"
    elif (data['data']['engine']=='oracle'):
        sql_args = ["--from", "mcp-alchemy==2025.8.15.91819", "--with", "oracledb",
               "--refresh-package", "mcp-alchemy", "mcp-alchemy"]
        sql_url = f"oracle+oracledb://{user}:{password}@{host}:{port}/{dbname}"

    sql_config = {
        "type": "stdio",
        "command": "uvx",
        "args": sql_args,
        "env": {
            "DB_URL": sql_url.strip(),
        }
    }

    if app_state.sql_client is not None:
        # 已初始化过
        return JSONResponse({"status": "ready", "enabled": True})

    # 用来通知“连接失败”的事件
    conn_failed_event = asyncio.Event()
    failure_reason = None

    async def on_failure(error_message: str):
        nonlocal failure_reason
        failure_reason = error_message
        conn_failed_event.set()

    try:
        app_state.sql_client = McpClient()
        await app_state.sql_client.initialize("sqlMCP", sql_config, on_failure_callback=on_failure)

        # 等一小段时间验证连接确实活了
        try:
            # 5 秒内如果事件被 set，说明连接失败
            await asyncio.wait_for(conn_failed_event.wait(), timeout=5.0)
            # 走到这里说明失败了
            raise RuntimeError(f"sqlMCP client connection failed: {failure_reason}")
        except asyncio.TimeoutError:
            # 2 秒无事发生，认为连接成功
            pass

        return JSONResponse({"status": "ready", "enabled": True})
    except Exception as e:
        app_state.sql_client = None
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/stop_sql")
async def stop_sql():
    try:
        if app_state.sql_client is not None:
            await app_state.sql_client.close()
            app_state.sql_client = None
            logging.getLogger("app").info(f"sqlMCP client stopped")
        return JSONResponse({
            "status": "stopped",
            "enabled": False
        })
    except Exception as e:
        app_state.sql_client = None
        return JSONResponse(
            status_code=500,
            content={"error": str(e)}
        )


@router.get("/update_storage")
async def update_storage_endpoint(request: Request):
    settings = await load_settings()
    textFiles = settings.get("textFiles") or []
    imageFiles = settings.get("imageFiles") or []
    videoFiles = settings.get("videoFiles") or []
    # 检查UPLOAD_FILES_DIR目录中的文件，根据ALLOWED_EXTENSIONS、ALLOWED_IMAGE_EXTENSIONS、ALLOWED_VIDEO_EXTENSIONS分类，如果不存在于textFiles、imageFiles、videoFiles中则添加进去
    # 三个列表的元素是字典，包含"unique_filename"和"original_filename"两个键
    
    # B8(b03e7c0e): 列表脏元素（非 dict/缺键）跳过而非 KeyError 崩 500
    def _names(items):
        return {item.get("unique_filename") for item in items if isinstance(item, dict)}

    for file in os.listdir(UPLOAD_FILES_DIR):
        file_path = os.path.join(UPLOAD_FILES_DIR, file)
        if os.path.isfile(file_path):
            file_extension = os.path.splitext(file)[1][1:]
            if file_extension in ALLOWED_EXTENSIONS:
                if file not in _names(textFiles):
                    textFiles.append({"unique_filename": file, "original_filename": file})
            elif file_extension in ALLOWED_IMAGE_EXTENSIONS:
                if file not in _names(imageFiles):
                    imageFiles.append({"unique_filename": file, "original_filename": file})
            elif file_extension in ALLOWED_VIDEO_EXTENSIONS:
                if file not in _names(videoFiles):
                    videoFiles.append({"unique_filename": file, "original_filename": file})

    # 发给前端
    return JSONResponse(content={"textFiles": textFiles, "imageFiles": imageFiles, "videoFiles": videoFiles})


@router.get("/cur_language")
async def cur_language():
    settings = await load_settings()
    target_language = settings["currentLanguage"]
    return {"language": target_language}


@router.post("/api/update_proxy") # 建议改用 POST 表达状态变更
async def update_proxy():
    try:
        from py.get_setting import load_settings  # 确保引用正确
        settings = await load_settings()
        
        if not settings:
            return {"message": "Settings not found", "success": False}

        sys_set = settings.get("systemSettings", {})
        mode = sys_set.get("proxyMode")
        manual_url = sys_set.get("proxy", "").strip()
        is_china_proxy = sys_set.get("isChinaProxy", False)

        # 所有的代理相关环境变量键
        proxy_keys = ['http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'all_proxy']

        # --- 1. 处理 Node.js / UV 镜像源 (与 lifespan 一致) ---
        if is_china_proxy:
            os.environ["npm_config_registry"] = "https://registry.npmmirror.com/"
            os.environ["UV_INDEX_URL"] = "https://mirrors.aliyun.com/pypi/simple/"
        else:
            # 如果关闭了中国加速，移除这些变量（恢复默认）
            os.environ.pop("npm_config_registry", None)
            os.environ.pop("UV_INDEX_URL", None)

        # --- 2. 处理网络代理环境变量 ---
        if mode == "manual" and manual_url:
            # [防御] 如果是 socks，强制清理并警告，防止 httpx 崩溃
            if manual_url.lower().startswith("socks"):
                for key in proxy_keys:
                    os.environ.pop(key, None)
                return {"message": "Detected SOCKS proxy, disabled to prevent crash. Please use HTTP/HTTPS proxy.", "success": False}
            
            # 设置手动代理
            for key in proxy_keys:
                os.environ[key] = manual_url
                
        elif mode == "system":
            # 系统模式：移除 Python 显式设置的环境变量，让底层读取系统全局配置
            for key in proxy_keys:
                os.environ.pop(key, None)
        else:
            # 关闭代理模式：将变量设为空字符串或直接移除
            for key in proxy_keys:
                os.environ[key] = "" 

        # --- 3. [进阶] 尝试动态更新全局 global_http_client ---
        # 注意：修改 os.environ 只对后续创建的子进程有效。
        # 如果你想让当前运行中的 OpenAI 请求也立即切换代理，
        # 最好在这里重新初始化你的 global_http_client（参考下文建议）。

        return {
            "message": "Proxy and mirrors updated successfully", 
            "success": True, 
            "current_mode": mode,
            "china_mirror": is_china_proxy
        }
    except Exception as e:
        return {"message": str(e), "success": False}


@router.get("/api/ip")
def get_ip():
    ip = get_internal_ip()
    return {"ip": ip}


@router.post("/sys/shutdown")
async def shutdown_server():
    """
    接收到此请求后，向自己发送 SIGTERM 信号，
    这将触发 FastAPI 的 lifespan 关闭流程（清理 Node 进程）。
    """
    if IS_DOCKER:
        return {"message": "Not allowed in Docker mode."}

    try:
        from py import ephemeral as _ephem  # S382：退出=一切无痕台账文件销毁（用户语义「退出即销毁」）
        _ephem.purge_all()
    except Exception as _pe:  # noqa: BLE001
        logging.getLogger("app").info(f"[Ephemeral] shutdown purge 失败: {_pe}")
    logging.getLogger("app").info("Received shutdown request via API...")
    # 获取当前进程 ID 并发送终止信号
    # Windows 和 Linux/Mac 都支持 SIGTERM
    os.kill(os.getpid(), signal.SIGTERM)
    return {"message": "Shutting down..."}


@router.post("/api/ephemeral/purge")
async def ephemeral_purge(payload: dict):
    """S382：删除某无痕会话的磁盘台账文件（前端删除无痕会话后调用；幂等）。"""
    from py import ephemeral as _ephem
    cid = str((payload or {}).get("conv_id") or "")
    if not cid:
        return {"ok": False, "reason": "conv_id 必填"}
    return {"ok": True, "removed": _ephem.purge(cid)}



# ==================== S184: 工具输出事后检索 / ripgrep 基建 ====================

@router.get("/tool_output_stats")
async def tool_output_stats():
    """存量统计：当前工作区与全部登记区（文件数/字节）。"""
    from py import tool_output_store as _tos
    settings = await load_settings()
    cur, total = await asyncio.to_thread(_tos.stats_all, settings)
    return {"ok": True, "current": {"files": cur[0], "bytes": cur[1]},
            "all": {"files": total[0], "bytes": total[1]}}


@router.post("/tool_output_cleanup")
async def tool_output_cleanup():
    """手动立即清理（无视保留期，删除全部 tool_* 快照文件）。"""
    from py import tool_output_store as _tos
    settings = await load_settings()
    try:
        files, size, ws_n = await asyncio.to_thread(_tos.cleanup_all, settings, True)
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}
    logging.getLogger("app").info("[ToolOutput] 手动清理: %d 个文件 / %.1f MB", files, size / 1048576.0)
    return {"ok": True, "removedFiles": files, "freedBytes": size, "workspaces": ws_n}


@router.get("/ripgrep_status")
async def ripgrep_status():
    from py import tool_output_store as _tos
    st = await asyncio.to_thread(_tos.ripgrep_status)
    return {"ok": True, **st}


@router.post("/ripgrep_install")
async def ripgrep_install():
    """一键安装 pin 版 ripgrep 到 <SAP_DATA_DIR>/bin（失败返回手动方案提示键）。"""
    from py import tool_output_store as _tos
    url = _tos.rg_download_url()
    if not url:
        return {"ok": False, "error": "unsupported_platform"}
    try:
        info = await asyncio.to_thread(_rg_install_download, url)
    except Exception as e:
        logging.getLogger("app").warning("[Ripgrep] 安装失败: %r", e)
        return {"ok": False, "error": "download_failed", "detail": str(e)[:200]}
    logging.getLogger("app").info("[Ripgrep] 安装成功: %s (%s)", info["path"], info["version"])
    return {"ok": True, **info}


def _rg_install_download(url):
    """下载 pin 版 zip → 解出 rg 二进制到 <data>/bin → --version 验收（同步，调用方 to_thread）。"""
    import io
    import ssl
    import urllib.request
    import zipfile
    from py import tool_output_store as _tos
    req = urllib.request.Request(url, headers={"User-Agent": "super-agent-party"})
    with urllib.request.urlopen(req, timeout=120, context=ssl.create_default_context()) as resp:
        blob = resp.read()
    if len(blob) < 100000:
        raise RuntimeError("downloaded file too small")
    target_dir = _tos.rg_bin_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    rgname = "rg.exe" if os.name == "nt" else "rg"
    found = None
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for name in zf.namelist():
            if name.replace("\\", "/").rsplit("/", 1)[-1] == rgname:
                with zf.open(name) as src, open(target_dir / rgname, "wb") as dst:
                    dst.write(src.read())
                found = target_dir / rgname
                break
    if found is None:
        raise RuntimeError("rg binary not found in archive")
    os.chmod(found, 0o755)
    ver = _tos.rg_version(str(found))
    if not ver:
        raise RuntimeError("rg --version check failed")
    return {"path": str(found), "version": ver}
