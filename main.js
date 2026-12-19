const remoteMain = require('@electron/remote/main')
const { app, BrowserWindow, ipcMain, screen, shell, dialog, Tray, Menu, session, webContents, globalShortcut} = require('electron')
const { clipboard, nativeImage,desktopCapturer  } = require('electron')
const { autoUpdater } = require('electron-updater')
const path = require('path')
const { spawn } = require('child_process')
const { exec } = require('child_process');
const { download } = require('electron-dl');
const fs = require('fs')
const os = require('os')
const net = require('net') // 添加 net 模块用于端口检测
const dgram = require('dgram');
const osc = require('osc');
const chokidar = require('chokidar');
let workspaceWatcher = null; // 声明全局的 watcher 变量
// ★ VMC：UDP 收发资源
let vmcUdpPort = null;          // osc.UDPPort 实例
let vmcReceiverActive = false;  // 接收是否运行
let vrmWindows = []; 
const vrmProfiles = new Map(); // S384：profile→窗口登记（default/角色卡名各一窗，连点=聚焦防堆叠）
let thaWindows = []; // S91(THA)：桌宠窗口列表
let minimalWindow = null; // S135(minimal)：极简模式窗口（上游 A4；island 联动行不随迁=R6）
let dynamicIslandWindow = null; // S139(R6)：灵动岛全屏覆盖窗口（上游终态）
let soulxWindows = []; // S136(SoulX)：真人伴侣窗口列表
let shotOverlay = null
let isMac = process.platform === 'darwin';
const vmcSendSocket = dgram.createSocket('udp4'); // 发送复用同一 socket
const MAX_LOG_LINES = 2000; // 保留最近2000行日志
let logBuffer = []; // 内存日志缓冲区
let activeDownloads = new Map(); 
function appendLogToBuffer(source, data) {
  const timestamp = new Date().toLocaleTimeString();
  const lines = data.toString().split(/\r?\n/);
  
  lines.forEach(line => {
    if (line.trim()) {
      logBuffer.push(`[${timestamp}] [${source}] ${line}`);
    }
  });

  // 清理旧日志，防止内存无限增长
  if (logBuffer.length > MAX_LOG_LINES) {
    logBuffer = logBuffer.slice(logBuffer.length - MAX_LOG_LINES);
  }
}
async function cropDesktop(rect) {
  if (!rect || typeof rect.x !== 'number' || typeof rect.y !== 'number' ||
      typeof rect.width !== 'number' || typeof rect.height !== 'number') {
    throw new Error('cropDesktop 需要 {x,y,width,height} 且均为数字')
  }

  const { width, height } = screen.getPrimaryDisplay().bounds
  const sources = await desktopCapturer.getSources({
    types: ['screen'],
    thumbnailSize: { width, height }
  })
  if (!sources.length) throw new Error('无法获取屏幕源')

  // 1. 拿到全屏 PNG 缓冲区
  const pngBuffer = sources[0].thumbnail.toPNG()

  // 2. 用 Electron 自带的 nativeImage 裁
  const img  = nativeImage.createFromBuffer(pngBuffer)
  const cropped = img.crop({
    x: Math.floor(rect.x),
    y: Math.floor(rect.y),
    width: Math.floor(rect.width),
    height: Math.floor(rect.height)
  })

  // 3. 直接返回 Buffer，下游无需改
  return cropped.toPNG()
}

// ★ 替换原来的 startVMCReceiver
function startVMCReceiver(cfg) {
  if (vmcReceiverActive) return;
  vmcUdpPort = new osc.UDPPort({
    // S394c-E9: 曾绑 0.0.0.0 零鉴权 OSC=LAN 任意主机可伪造骨骼/表情驱动
    // nodeIntegration 的 VRM 窗。VMC 为同机软件，收口回环。
    localAddress: '127.0.0.1',
    localPort: cfg.receive.port,
    metadata: true,
  });
  vmcUdpPort.open();
  vmcUdpPort.on('message', (oscMsg) => {

    /* -------- 1. 骨骼 -------- */
    if (oscMsg.address === '/VMC/Ext/Bone/Pos') {
      if (!Array.isArray(oscMsg.args) || oscMsg.args.length < 8) return;
      const [boneName, x, y, z, qx, qy, qz, qw] = oscMsg.args.map(v => v.value ?? v);
      if (typeof boneName !== 'string') return;

      vrmWindows.forEach(w => {
        if (!w.isDestroyed()) {
          w.webContents.send('vmc-bone', { boneName, position:{x,y,z}, rotation:{x:qx,y:qy,z:qz,w:qw} });
          w.webContents.send('vmc-osc-raw', oscMsg);
        }
      });
      return;
    }

    /* -------- 2. 表情 -------- */
    if (oscMsg.address === '/VMC/Ext/Blend/Val') {
      if (!Array.isArray(oscMsg.args) || oscMsg.args.length < 2) return;
      vrmWindows.forEach(w => {
        if (!w.isDestroyed()) w.webContents.send('vmc-osc-raw', oscMsg);
      });
      return;
    }

    /* -------- 3. 表情 Apply -------- */
    if (oscMsg.address === '/VMC/Ext/Blend/Apply') {
      // Apply 不带参数，长度 0 也合法
      vrmWindows.forEach(w => {
        if (!w.isDestroyed()) w.webContents.send('vmc-osc-raw', oscMsg);
      });
    }
  });


  vmcReceiverActive = true;
  console.log(`[VMC] 接收已启动 @ ${cfg.receive.port}`);
}
function stopVMCReceiver() {
  if (!vmcReceiverActive) return;
  vmcUdpPort.close();
  vmcUdpPort = null;
  vmcReceiverActive = false;
  console.log('[VMC] 接收已停止');
}

// 发送 VMC Bone -------------------------------------------------
function sendVMCBoneMain(data) {
  if (!data) return;
  const { boneName, position, rotation } = data;
  if (!boneName || !position || !rotation) return;

  const { host, port } = global.vmcCfg.send;          // ← 面板配置
  const oscMsg = osc.writePacket({
    address: `/VMC/Ext/Bone/Pos`,
    args: [
      { type: 's', value: boneName },
      { type: 'f', value: position.x || 0 },
      { type: 'f', value: position.y || 0 },
      { type: 'f', value: position.z || 0 },
      { type: 'f', value: rotation.x || 0 },
      { type: 'f', value: rotation.y || 0 },
      { type: 'f', value: rotation.z || 0 },
      { type: 'f', value: rotation.w || 1 },
    ],
  });
  vmcSendSocket.send(oscMsg, port, host, (err) => {
    if (err) console.error('VMC send error:', err);
  });
}

// 发送 VMC Blend ------------------------------------------------
function sendVMCBlendMain(data) {
  if (!data) return;
  const { blendName, weight } = data;
  if (typeof blendName !== 'string' || typeof weight !== 'number') return;

  const { host, port } = global.vmcCfg.send;          // ← 面板配置
  const oscMsg = osc.writePacket({
    address: '/VMC/Ext/Blend/Val',
    args: [
      { type: 's', value: blendName },
      { type: 'f', value: Math.max(0, Math.min(1, weight)) },
    ],
  });
  vmcSendSocket.send(oscMsg, port, host, (err) => {
    if (err) console.error('VMC blend send error:', err);
  });
}

// 发送 VMC Blend Apply ------------------------------------------
function sendVMCBlendApplyMain() {
  const { host, port } = global.vmcCfg.send;          // ← 面板配置
  const oscMsg = osc.writePacket({
    address: '/VMC/Ext/Blend/Apply',
    args: [],
  });
  vmcSendSocket.send(oscMsg, port, host);
}

let pythonExec;
let isQuitting = false;

// 判断操作系统
if (os.platform() === 'win32') {
  // Windows
  pythonExec = path.join('.venv', 'Scripts', 'python.exe');
} else {
  // macOS / Linux
  pythonExec = path.join('.venv', 'bin', 'python3');
}


function getCleanUserAgent() {
  const chromeVersion = '124.0.0.0'; // 必须与前端代码中的版本保持一致！
  const baseUA = `Mozilla/5.0 ({os_info}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${chromeVersion} Safari/537.36`;
  
  let osInfo = '';
  // Node.js 环境直接用 process.platform
  switch (process.platform) {
    case 'darwin':
      osInfo = 'Macintosh; Intel Mac OS X 10_15_7';
      break;
    case 'win32':
      osInfo = 'Windows NT 10.0; Win64; x64';
      break;
    case 'linux':
      osInfo = 'X11; Linux x86_64';
      break;
    default:
      osInfo = 'Windows NT 10.0; Win64; x64';
  }

  return baseUA.replace('{os_info}', osInfo);
}

// 提前计算好，供后面使用
const REAL_CHROME_UA = getCleanUserAgent();

let mainWindow
let loadingWindow
let tray = null
let updateAvailable = false
let backendProcess = null
const HOST = '127.0.0.1'
let PORT = 3456 // 改为 let，允许修改
const DEFAULT_PORT = 3456 // 保存默认端口
const isDev = process.env.NODE_ENV === 'development'
const locales = {
  'zh-CN': {
    show: '显示窗口',
    exit: '退出',
    cut: '剪切',
    copy: '复制',
    paste: '粘贴',
    copyImage: '复制图片',
    copyImageLink: '复制图片链接',
    saveImageAs: '图片另存为...',
    supportedFiles: '支持的文件',
    allFiles: '所有文件',
    supportedimages: '支持的图片',
    // 新增项
    openNewTab: '在新标签页打开',
    copyLink: '复制链接地址',
    copyLinkText: '复制链接文本',
    selectAll: '全选',
    inspect: '检查元素',
    // S240：标签条/会话列表右键菜单
    tabReload: '重新加载',
    tabDevtools: '开发者工具(F12)',
    tabCopyUrl: '复制链接地址',
    tabDuplicate: '在旁侧重复新建',
    tabClose: '关闭标签页',
    tabCloseOthers: '关闭其它标签页',
    tabCloseLeft: '关闭左侧标签页',
    tabCloseRight: '关闭右侧标签页',
    tabCloseAll: '关闭全部标签页',
    convRename: '重命名',
    convMoveToGroup: '移动到分组',
    convDelete: '删除'
  },
  'en-US': {
    show: 'Show Window',
    exit: 'Exit',
    cut: 'Cut',
    copy: 'Copy',
    paste: 'Paste',
    copyImage: 'Copy Image',
    copyImageLink: 'Copy Image Link',
    saveImageAs: 'Save Image As...',
    supportedFiles: 'Supported Files',
    allFiles: 'All Files',
    supportedimages: 'Supported Images',
    // 新增项
    openNewTab: 'Open in new tab',
    copyLink: 'Copy link address',
    copyLinkText: 'Copy link text',
    selectAll: 'Select All',
    inspect: 'Inspect',
    // S240: tab bar / conversation list context menus
    tabReload: 'Reload',
    tabDevtools: 'Developer Tools (F12)',
    tabCopyUrl: 'Copy link address',
    tabDuplicate: 'Duplicate tab',
    tabClose: 'Close tab',
    tabCloseOthers: 'Close other tabs',
    tabCloseLeft: 'Close tabs to the left',
    tabCloseRight: 'Close tabs to the right',
    tabCloseAll: 'Close all tabs',
    convRename: 'Rename',
    convMoveToGroup: 'Move to group',
    convDelete: 'Delete'
  }
};
const ALLOWED_EXTENSIONS = [
  // 办公文档
    'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx', 'pdf', 'pages', 
    'numbers', 'key', 'rtf', 'odt', 'epub',
  
  // 编程开发
  'js', 'ts', 'py', 'java', 'c', 'cpp', 'h', 'hpp', 'go', 'rs',
  'swift', 'kt', 'dart', 'rb', 'php', 'html', 'css', 'scss', 'less',
  'vue', 'svelte', 'jsx', 'tsx', 'json', 'xml', 'yml', 'yaml', 
  'sql', 'sh',
  
  // 数据配置
  'csv', 'tsv', 'txt', 'md', 'log', 'conf', 'ini', 'env', 'toml'
  ];
const ALLOWED_IMAGE_EXTENSIONS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'];
const ALLOWED_VIDEO_EXTENSIONS =['mp4', 'webm', 'ogg', 'mov', 'avi'];
let currentLanguage = 'zh-CN';

// 构建菜单项
let menu;

// 配置日志文件路径
const logDir = path.join(app.getPath('userData'), 'logs')
if (!fs.existsSync(logDir)) {
  fs.mkdirSync(logDir, { recursive: true })
}

// S305：config/env/窗口尺寸域逐字搬移至 main_lib/config_store.js——re-export 解构
// 保调用面原样；saveWindowBounds/persistMaximized 留本文件（依赖主窗口引用，体不动）。
const { loadWindowBounds, writeWindowBounds, validBounds,
        loadEnvVariables, saveEnvVariable } = require('./main_lib/config_store')
let rememberWindowSize = true
function saveWindowBounds() {
  if (!rememberWindowSize || !mainWindow || mainWindow.isDestroyed()) return
  if (mainWindow.isMaximized() || mainWindow.isMinimized()) return
  const [x, y] = mainWindow.getPosition()
  const [width, height] = mainWindow.getSize()
  writeWindowBounds({ x, y, width, height, remember: true, maximized: false })
}
function persistMaximized(flag) {
  if (!rememberWindowSize) return
  const b = loadWindowBounds()
  b.remember = true
  b.maximized = !!flag
  writeWindowBounds(b)
}

const globalConfig = loadEnvVariables();

// 定义全局变量
let SESSION_CDP_PORT = 0; // 初始为0
let IS_INTERNAL_MODE_ACTIVE = false;

// 始终启用内置 CDP 调试端口（127.0.0.1 不对外暴露），
// 避免运行时需重启才能使用浏览器控制功能。
// 工具是否可用由 chromeMCPSettings.enabled 前端开关控制。
// ★ 使用端口 '0'，让系统自动分配一个绝对安全的空闲端口
app.commandLine.appendSwitch('remote-debugging-port', '0');
// ★ 显式绑定到 127.0.0.1，防止防火墙报警
app.commandLine.appendSwitch('remote-debugging-address', '127.0.0.1');
// S394：撤掉 remote-allow-origins='*'——它让任意网页（drive-by 扫回环端口）
// 都能 attach DevTools ws 对主窗 Runtime.evaluate=绕过全部 HTTP 鉴权的 RCE。
// 无 Origin 的本地客户端（后端 cdp_tool、node 扩展、browsermcp/playwright）
// 不受影响；内置 F12 DevTools 走内部通道也不依赖本开关。
// 需要远程 chrome://inspect 调试时临时加回 'devtools://devtools'。
IS_INTERNAL_MODE_ACTIVE = true;
console.log('[CDP] 已请求系统自动分配内置浏览器调试端口...');
app.commandLine.appendSwitch('js-flags', '--max-old-space-size=8192'); // 允许使用 8GB 内存
// 新增：检测端口是否可用
function isPortAvailable(port) {
  return new Promise((resolve) => {
    const server = net.createServer()
    server.listen(port, HOST, () => {
      server.once('close', () => resolve(true))
      server.close()
    })
    server.on('error', () => resolve(false))
  })
}

// 创建骨架屏窗口
function createSkeletonWindow() {
  // S142：默认恢复上次窗口尺寸/最大化态；关闭记忆则回到全屏创建
  const saved = loadWindowBounds()
  rememberWindowSize = saved.remember !== false
  const { width, height } = screen.getPrimaryDisplay().workAreaSize
  const sizeOpts = validBounds(saved) ? { x: saved.x, y: saved.y, width: saved.width, height: saved.height } : { width, height }
  mainWindow = new BrowserWindow({
    ...sizeOpts,
    frame: false,
    titleBarStyle: 'hiddenInset', // macOS 特有：隐藏标题栏但仍显示原生按钮
    trafficLightPosition: { x: 10, y: 12 }, // 自定义按钮位置（可选）
    show: true,
    icon: 'static/source/icon.png',
    webPreferences: {
      preload: path.join(__dirname, 'static/js/preload.js'),
      nodeIntegration: false,
      sandbox: false,
      contextIsolation: true,
      enableRemoteModule: false,
      // S394：webSecurity 恢复默认（true）。此前 false 让任一枚 XSS 变成
      // 「带对方 cookie 跨源读写银行/路由器/局域网」的放大器（审计 E1/E3）。
      // 若 html 预览导出（html2canvas 画外链图）遇 canvas taint SecurityError，
      // 属预期代价：按 66_render_preview 的 catch 提示用户，勿再全局关闸。
      devTools: isDev,
      partition: 'persist:main-session',
      webviewTag: true,
    }
  })

  remoteMain.enable(mainWindow.webContents)

  // S142：尺寸变更防抖持久化（拖拽/缩放高频事件，500ms 落盘一次）
  let boundsTimer = null
  const debounceSaveBounds = () => {
    clearTimeout(boundsTimer)
    boundsTimer = setTimeout(saveWindowBounds, 500)
  }
  mainWindow.on('resize', debounceSaveBounds)
  mainWindow.on('move', debounceSaveBounds)
  if (rememberWindowSize && saved.maximized) mainWindow.maximize()

  // 加载骨架屏页面
  mainWindow.loadFile(path.join(__dirname, 'static/skeleton.html'))
  
  // 设置自动更新
  setupAutoUpdater()
  
  // 窗口状态同步
  mainWindow.on('maximize', () => {
    mainWindow.webContents.send('window-state', 'maximized')
    persistMaximized(true)
  })
  mainWindow.on('unmaximize', () => {
    mainWindow.webContents.send('window-state', 'normal')
    persistMaximized(false)
  })
  
  // 窗口关闭事件处理 - 最小化到托盘而不是退出
  mainWindow.on('close', (event) => {
    saveWindowBounds() // S142：退出/隐藏前兜底落盘，防抖未触发的最后一次变更不丢
    if (!app.isQuitting) {
      event.preventDefault()
      mainWindow.hide()
      return false
    }
    return true
  })

  // S95/S98: 挂起诊断探针 + 冻结自动 CPU 采样
  attachFreezeProbe(mainWindow)
}

// S98: unresponsive 一触发=主进程直接对渲染进程采样 10 秒调用栈（渲染进程忙死时
// DevTools 打不开，必须从外部拿证据）。profile 落 %TEMP%，控制台打 [FreezeDiag] 路径。
// S98b: Electron 39 起 debugger 是 webContents 实例属性（顶层 require('electron').debugger
// 已不存在=顶层解构得 undefined，实测踩爆）。
// S235 证据落盘——渲染侧白名单行与主进程 [FreezeDiag]/[Win*]/[AgentProxy] 诊断行进同一
// frontend-evidence.log 按时序对账（S104：诊断只写开发者终端=不可见即不存在）。
// S298：自 attachFreezeProbe 内部上提为模块级——S239 曾在 probe 外调用函数内符号，
// ReferenceError 被调用点自身 try 吞掉（eslint no-undef 因 flat 迁移漏跑 tha.js 同期失明）。
const evidenceAppend = (msg) => {
  try {
    const logDir = process.env.SAP_LOG_DIR || path.join(app.getPath('userData'), 'logs')
    const fsx = require('fs')
    fsx.mkdirSync(logDir, { recursive: true })
    const f = path.join(logDir, 'frontend-evidence.log')
    try { if (fsx.statSync(f).size > 5 * 1024 * 1024) fsx.renameSync(f, f + '.1') } catch (_) {}
    fsx.appendFileSync(f, new Date().toISOString() + ' ' + msg + '\n')
  } catch (_) {}
}

function attachFreezeProbe(win) {
  // S104: 幂等——历史上两条建窗路径都会 attach，导致每个证据行双份回显
  if (win.__freezeProbeOn) return
  win.__freezeProbeOn = true
  // S367: 活性自证——某点起探针线全灭（Electron 39 回归嫌疑），
  // 主侧直写三checkpoint + body 异常栈，下次启动即可对账死点。
  evidenceAppend('[Probe] main-probe-attached ts=' + new Date().toISOString())
  try {
    attachFreezeProbeBody(win)
  } catch (e) {
    evidenceAppend('[Probe] main-probe-body-THREW ' + ((e && e.stack) || e))
  }
}

function attachFreezeProbeBody(win) {
  // S105: 证据落盘——渲染侧白名单行与主进程自身 [FreezeDiag]/[Win*] 行进同一
  // frontend-evidence.log。S104: 主进程诊断行只写开发者终端（不可见即不存在）。
  // S298: evidenceAppend 已上提模块级（此处直接复用）。
  const fdiag = (msg) => { console.log('[FreezeDiag]', msg); evidenceAppend('[FreezeDiag] ' + msg) }
  const requestCapture = (why) => {
    if (win.__freezeCaptureBusy) return
    win.__freezeCaptureBusy = true
    setTimeout(() => { win.__freezeCaptureBusy = false }, 20000)
    fdiag('渲染饥饿自报（' + why + '），当场抓栈（断点+采样）…')
    tryPauseThenProfile()
  }
  // S119 收尾票：S106 流式期常开 Profiler 拆除（诊断使命完成；120s 采样本身
  // 已成运行时开销）。卡顿取件改由饥饿自报(requestCapture)与 capture-requested 按需触发。
  let profFile = null
  const startProfile = async (opts) => {
    if (profFile) return
    const dbg = win.webContents.debugger
    try {
      if (!dbg.isAttached()) dbg.attach('1.3')
    } catch (e) {
      fdiag('debugger attach 失败（可能被其它调试会话占用）: ' + e.message)
      return
    }
    try {
      await dbg.sendCommand('Profiler.enable')
      await dbg.sendCommand('Profiler.setSamplingInterval', { interval: 1000 })
      await dbg.sendCommand('Profiler.start')
      profFile = path.join(app.getPath('temp'), `sap-freeze-profile-${Date.now()}.json`)
      // S106→S182(P2): profile 滚动保留最近 20 份（3 天限期挡不住误报风暴式
      // 堆积——曾因后台节流误报一夜攒下 1457 份/67MB；现抓取端已冷却，滚动保
      // 留作兜底，文件名含时间戳、字典序=时间序）
      try {
        const tmp = app.getPath('temp')
        const fsx = require('fs')
        const names = fsx.readdirSync(tmp)
          .filter(fn => /^sap-freeze-profile-.*\.json$/.test(fn)).sort()
        for (const fn of names.slice(0, Math.max(0, names.length - 20))) {
          try { fsx.unlinkSync(path.join(tmp, fn)) } catch (_) {}
        }
      } catch (_) {}
      fdiag('冻结 CPU 采样已开始（' + ((opts && opts.hold) || 10000) / 1000 + ' 秒）…')
      setTimeout(stopProfile, (opts && opts.hold) || 10000)
    } catch (e) {
      fdiag('Profiler 启动失败: ' + e.message)
      try { dbg.detach() } catch (_) {}
    }
  }
  const stopProfile = async () => {
    if (!profFile) return
    const file = profFile
    profFile = null
    try {
      const { profile } = await win.webContents.debugger.sendCommand('Profiler.stop')
      require('fs').writeFileSync(file, JSON.stringify(profile))
      fdiag('CPU profile 已保存: ' + file)
    } catch (e) {
      fdiag('Profiler 停止失败: ' + e.message)
    } finally {
      try { win.webContents.debugger.detach() } catch (_) {}
    }
  }
  // S99: 当场断点——Debugger.* 走 debugger 通道，可打断忙死/阻塞的主线程；
  // Profiler.* 命令排主线程的队，只能恢复后生效（实测两次采样全部迟到=88% idle）。
  // 流程：paused 事件→栈落盘→立即 resume→disable→再跑 Profiler 采样(恢复对照)。
  // 四路兜底 resume/disable：paused、超时、通道异常、重复触发(settled)。
  const tryPauseThenProfile = () => {
    const dbg = win.webContents.debugger
    let settled = false
    let timer = null
    const onMsg = (event, params) => {
      if (event !== 'Debugger.paused' || settled) return
      try {
        const frames = (params.callFrames || []).slice(0, 40).map((f) => ({
          fn: f.functionName || '(anonymous)',
          url: f.url,
          line: (f.lineNumber || 0) + 1,
          col: f.columnNumber,
        }))
        const file = path.join(app.getPath('temp'), `sap-freeze-pause-${Date.now()}.json`)
        require('fs').writeFileSync(file, JSON.stringify({ reason: params.reason, frames }, null, 1))
        fdiag('当场断点栈已保存: ' + file)
      } catch (e) {
        fdiag('断点栈落盘失败: ' + e.message)
      }
      dbg.sendCommand('Debugger.resume').catch(() => {})
      dbg.sendCommand('Debugger.disable').catch(() => {})
      finish()
    }
    const finish = () => {
      if (settled) return
      settled = true
      if (timer) clearTimeout(timer)
      dbg.removeListener('message', onMsg)
      startProfile()
    }
    dbg.on('message', onMsg)
    ;(async () => {
      try {
        if (!dbg.isAttached()) dbg.attach('1.3')
        await dbg.sendCommand('Debugger.enable')
        await dbg.sendCommand('Debugger.pause')
        fdiag('断点已下，等待命中（5 秒）…')
        timer = setTimeout(() => {
          fdiag('断点 5 秒未命中（主线程可能不在可中断点）')
          dbg.sendCommand('Debugger.disable').catch(() => {})
          finish()
        }, 5000)
      } catch (e) {
        fdiag('断点通道不可用: ' + e.message)
        finish()
      }
    })()
  }
  win.on('unresponsive', () => {
    const m = '[WinUnresponsive] 主窗口渲染进程无响应（主线程长时间阻塞），等待恢复…'
    console.log(m); evidenceAppend(m)
    tryPauseThenProfile()
  })
  // S104/S105: 渲染侧饥饿心跳主动请抓。双通道：ipc(preload) + console 魔法行
  //（白名单通道已被证明通）——S104 抓取全灭正是单通道静默断裂不可见所致。
  ipcMain.on('sap-freeze-capture', (event) => {
    if (event.sender !== win.webContents) return
    requestCapture('ipc')
  })
  win.on('responsive', () => {
    const m = '[WinResponsive] 主窗口渲染进程已恢复响应'
    console.log(m); evidenceAppend(m)
    stopProfile()
  })
  win.webContents.on('render-process-gone', (e, details) => {
    const m = '[WinRendererGone] 主窗口渲染进程退出: ' + details.reason + ' ' + details.exitCode
    console.log(m); evidenceAppend(m)
  })
  // S100: 渲染侧证据通道转发——渲染进程 console 原本到不了 SAP 控制台，
  // [LongFrame]/[Starve] 等一直"没看到"其实是通道不可见。仅白名单前缀，无噪音。
  win.webContents.on('console-message', (event, levelOrDetails, maybeMessage) => {
    // S367 三形态兼容：(event,msgObj)/(event,level,msgStr)/(event,msgStr)/
    // event 载荷形态——Electron 39 签名回归导致白名单线同窗全灭。
    let msg = ''
    if (typeof levelOrDetails === 'object' && levelOrDetails !== null) msg = String(levelOrDetails.message || '')
    else if (typeof maybeMessage === 'string') msg = maybeMessage
    else if (typeof levelOrDetails === 'string') msg = levelOrDetails
    if (!msg && event && typeof event === 'object') msg = String(event.message || '')
    if (/^\[(Probe|LongFrame|Starve|StreamError|FreezeDiag|Perf)\]/.test(msg)) {
      console.log('[JS]', msg)
      evidenceAppend(msg)
      // S105 魔法行：[FreezeDiag] capture-requested → 当场抓栈
      if (msg.indexOf('capture-requested') !== -1) requestCapture('console')
      // S119: 流式常开 Profiler 钩子已拆（见上），stream-active/idle 仅入证据通道
    }
  })
  evidenceAppend('[Probe] main-probe-listeners-on')
  // S235: 进程热度采样——「整屏定格但主窗口线程空闲」类卡顿（GPU 合成被重页
  // 打满、贴吧图片流式滚动等）现有探针全部盖不到。周期核 CPU，写热进程行进
  // evidence（pid 节流 15s），与 [WvAct] 对账线同文件按时序定罪罪魁进程。
  const _heatLast = new Map()
  // S367: getAppMetrics 形态回退（opts 形态抛错→无参形态）+ 10min 心跳——
  // 采样器活着必留痕，死没死不再靠猜。
  let _metricsForm = null
  let _heatBeat = 0
  const _getMetrics = async () => {
    if (_metricsForm !== 'plain') {
      try { const m = await app.getAppMetrics({ captureValue: 'cpu' }); _metricsForm = 'opts'; return m } catch (_) {}
    }
    const m = await app.getAppMetrics(); _metricsForm = 'plain'; return m
  }
  setInterval(async () => {
    try {
      const metrics = await _getMetrics()
      const _nowB = Date.now()
      if (_nowB - _heatBeat >= 600000) {
        _heatBeat = _nowB
        evidenceAppend('[ProcHeatBeat] sampler alive, procs=' + ((metrics && metrics.length) || 0))
      }
      const pidUrl = new Map()
      try {
        for (const wc of webContents.getAllWebContents()) {
          try {
            const p = wc.getOSProcessId()
            if (p && !pidUrl.has(p)) {
              let u = ''
              try { u = String(wc.getURL() || '').slice(0, 110) } catch (_) {}
              pidUrl.set(p, u)
            }
          } catch (_) {}
        }
      } catch (_) {}
      const nowT = Date.now()
      for (const m of metrics) {
        const pct = Number(m.cpu && m.cpu.percentCPU) || 0
        if (pct <= 75) continue
        const last = _heatLast.get(m.pid) || 0
        if (nowT - last < 15000) continue
        _heatLast.set(m.pid, nowT)
        evidenceAppend('[ProcHeat] type=' + m.type + ' pid=' + m.pid + ' cpu=' + pct.toFixed(1) + '% url=' + (pidUrl.get(m.pid) || '-'))
      }
    } catch (_) {}
  }, 5000).unref?.()
  evidenceAppend('[Probe] main-probe-sampler-on')
}

function getAcpxPath() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'acpx');
  } else {
    return path.join(__dirname, 'node_modules', 'acpx');
  }
}

// S236: agent 浏览器工具代理出口——两个专用分区。agent-direct=直连(mode direct，
// 无视系统代理/PAC，agent 默认：国内/本地站正确且免疫全局翻墙引发的异常)；
// agent-proxy=设置→系统→代理填的地址(backend 经 stdout SAP_PROXY: 协议行下发)。
// 用户手动标签所在 persist:party-browser-session 不动(维持跟系统代理的现状)。
// S237: 必须声明在模块顶层——startBackend 函数体开头与 executor 内 onData 都要引用，
// 曾因误插在 executor 块内令 const 对外不可见而启动即 ReferenceError。
const AGENT_DIRECT_PARTITION = 'persist:agent-direct'
const AGENT_PROXY_PARTITION = 'persist:agent-proxy'
let AGENT_PROXY_URL = ''
let AGENT_PROXY_BYPASS = ''
let _sapLineBuf = ''
// S239：直连通配符 Chromium 合法写法是 '<-'（'<->' 是无效 token 曾被静默吞掉）；
// 自定义条目经 SAP_PROXY_BYPASS: 协议线附加。注意 socks 型代理 Chromium 无视
// bypass 规则（分流靠代理端），文案已在设置页说明。
const AGENT_BYPASS_BASE = 'localhost,127.0.0.1,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,<-'
async function applyAgentProxyConfig() {
  try {
    const sProxy = session.fromPartition(AGENT_PROXY_PARTITION)
    if (AGENT_PROXY_URL) {
      const bypass = AGENT_BYPASS_BASE + (AGENT_PROXY_BYPASS ? ',' + AGENT_PROXY_BYPASS : '')
      await sProxy.setProxy({
        mode: 'fixed_servers', proxyRules: AGENT_PROXY_URL,
        proxyBypassRules: bypass,
      })
      console.log('[AgentProxy] agent-proxy -> ' + AGENT_PROXY_URL + ' (bypass+' + (AGENT_PROXY_BYPASS || 'none') + ')')
      evidenceAppend('[AgentProxy] setProxy ' + AGENT_PROXY_URL.replace(/:\/\/[^@/]+@/, '://***@') + ' bypass=' + (AGENT_PROXY_BYPASS || '仅内置'))
    } else {
      await sProxy.setProxy({ mode: 'direct' })
      console.log('[AgentProxy] agent-proxy -> direct(未配置代理)')
      evidenceAppend('[AgentProxy] setProxy direct(未配置代理)')
    }
  } catch (e) {
    console.error('[AgentProxy] setProxy 失败: ' + e.message)
    evidenceAppend('[AgentProxy] setProxy FAILED ' + e.message)
  }
}
function applyAgentProxyLine(val) {
  AGENT_PROXY_URL = (!val || val === 'null' || val === 'None') ? '' : val
  applyAgentProxyConfig()
}
function applyAgentBypassLine(val) {
  AGENT_PROXY_BYPASS = (!val || val === 'none' || val === 'null' || val === 'None') ? '' : val
  applyAgentProxyConfig()
}

// 修改后的启动后端函数
/**
 * 启动后端服务
 * 逻辑：传 port 0 -> 捕获 REAL_PORT_FOUND -> 返回真实端口
 */
// S328: 复用防护——3456 上已有健康实例（双入口/残留实例抢端口，Windows
// SO_REUSEADDR 下 bind 探测不会失败，会产生"双胞胎 server 随机分连接"）
// 时跳过重复 spawn，窗口照常 loadURL 复用现有实例。
function backendHealthy(port = 3456, timeoutMs = 2500) {
  return new Promise((resolve) => {
    let done = false;
    const fin = (v) => { if (!done) { done = true; resolve(v); } };
    try {
      const http = require('http');
      const req = http.get({ host: '127.0.0.1', port, path: '/health', timeout: timeoutMs }, (res) => {
        res.resume();
        fin(res.statusCode === 200);
      });
      req.on('error', () => fin(false));
      req.on('timeout', () => { req.destroy(); fin(false); });
    } catch (_) { fin(false); }
  });
}

async function startBackend() {
  // S236: agent-direct 分区启动即钉死直连（Electron webview 默认裸随系统
  // 代理=全局翻墙时行为异常的根源；agent 工具默认走本分区）
  session.fromPartition(AGENT_DIRECT_PARTITION)
    .setProxy({ mode: 'direct' })
    .then(() => session.fromPartition(AGENT_DIRECT_PARTITION).clearCache().catch(() => {}))
    .catch((e) => console.error('[AgentProxy] agent-direct 初始化失败: ' + e.message))
  // S328: 端口上已有健康 server（双入口启动/残留实例）→ 直接复用，
  // 不再 spawn 第二个。Windows SO_REUSEADDR 下两个 server 可同时"拥有"
  // 3456 且新连接被随机分配——曾致前端修复长期看似无效。
  if (await backendHealthy()) {
    console.log('[S328] 3456 已有健康后端实例，复用之（跳过重复 spawn）');
    return;
  }
  return new Promise((resolve, reject) => {
    try {
      console.log('🔍 准备启动后端进程...');
      const npmCliPath = isDev 
        ? path.join(__dirname, 'node_modules', 'npm', 'bin', 'npm-cli.js')
        : path.join(process.resourcesPath, 'npm', 'bin', 'npm-cli.js');
      const spawnOptions = {
        stdio: ['pipe', 'pipe', 'pipe'],
        shell: false,
        env: {
          ...process.env,
          NODE_ENV: isDev ? 'development' : 'production',
          PYTHONIOENCODING: 'utf-8',
          PYTHONUNBUFFERED: '1', // 强制 Python 实时刷新缓冲区
          ELECTRON_NODE_EXEC: process.execPath, 
          ELECTRON_NPM_CLI: npmCliPath,
          ELECTRON_RESOURCES_PATH: app.isPackaged ? process.resourcesPath : path.join(__dirname),
          ELECTRON_ACPM_PATH: getAcpxPath(),
        }
      };

      if (process.platform === 'win32') {
        spawnOptions.windowsHide = !isDev;
      }

      // 获取 Host 配置
      const BACKEND_HOST = (globalConfig?.networkVisible === 'global') ? '0.0.0.0' : '127.0.0.1';

      let execPath = "";
      let backendArgs = [];

      if (isDev) {
        execPath = pythonExec;
        // 使用 -u 确保输出不被缓存，即便在 import 很多库的情况下
        backendArgs = ['-u', 'server.py', '--host', BACKEND_HOST, '--port', '3456'];
      } else {
        const serverExecutable = process.platform === 'win32' ? 'server.exe' : 'server';
        const resourcesPath = process.resourcesPath || path.join(process.execPath, '..', 'resources');
        execPath = path.join(resourcesPath, 'server', serverExecutable);
        backendArgs = ['--host', BACKEND_HOST, '--port', '3456'];
        spawnOptions.cwd = path.dirname(execPath);
      }

      console.log(`🚀 执行路径: ${execPath}`);
      backendProcess = spawn(execPath, backendArgs, spawnOptions);

      let isHandshaked = false;

// 核心监听逻辑
const onData = (data) => {
  const output = data.toString();
  // 1. 依然保留日志缓冲，供前端查看
  appendLogToBuffer('BACKEND', output);

  // S236: SAP_PROXY 协议行（行缓冲解析，跨 chunk 安全）
  _sapLineBuf += output
  for (;;) {
    const nl = _sapLineBuf.indexOf('\n')
    if (nl === -1) break
    const line = _sapLineBuf.slice(0, nl).trim()
    _sapLineBuf = _sapLineBuf.slice(nl + 1)
        if (line.startsWith('SAP_PROXY_BYPASS:')) applyAgentBypassLine(line.slice(17).trim())
        else if (line.startsWith('SAP_PROXY:')) applyAgentProxyLine(line.slice(10).trim())
  }
  if (_sapLineBuf.length > 8192) _sapLineBuf = ''

        if (isDev) {
            // 开发模式下在控制台打印原始输出，方便排查
            process.stdout.write(`[PY] ${output}`);
        }

        // 2. 尝试解析端口握手信号
        const match = output.match(/REAL_PORT_FOUND:(\d+)/);
        if (match && !isHandshaked) {
          const actualPort = parseInt(match[1], 10);
          if (actualPort > 0) {
            isHandshaked = true;
            PORT = actualPort; // 更新全局 PORT 变量
            console.log(`✅ 握手成功！后端运行端口: ${PORT}`);
            resolve(PORT);
          }
        }
      };

      backendProcess.stdout.on('data', onData);
      backendProcess.stderr.on('data', onData);

      // 进程错误处理
      backendProcess.on('error', (err) => {
        console.error('❌ 后端启动失败:', err);
        reject(err);
      });

      // 进程意外退出处理
      backendProcess.on('close', (code) => {
        console.log(`ℹ️ 后端进程已退出 (code ${code})`);
        if (!isHandshaked) {
          reject(new Error(`后端进程在分配端口前已关闭，退出码: ${code}`));
        }
      });

      // 5分钟超时保护
      setTimeout(() => {
        if (!isHandshaked) {
          if (backendProcess) backendProcess.kill();
          reject(new Error('后端启动超时：未能从 Python 日志捕获 REAL_PORT_FOUND 信号'));
        }
      }, 360000*5);

    } catch (err) {
      reject(err);
    }
  });
}

// 修改等待后端函数
async function waitForBackend() {
  const MAX_RETRIES = 60; // 最多等 30 秒
  const RETRY_INTERVAL = 500;
  let retries = 0;

  console.log(`⏳ 正在等待 http://127.0.0.1:${PORT}/health 响应...`);
  console.log(`⏳ 更新后的首次启动时会花费更久的时间，请耐心等待...`);
  console.log(`⏳ The first launch after an update may take longer, please be patient...`);
  while (retries < MAX_RETRIES) {
    try {
      const response = await fetch(`http://127.0.0.1:${PORT}/health`);
      if (response.ok) {
        console.log('✨ 后端健康检查通过！');
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('backend-ready', { port: PORT });
        }
        return;
      }
    } catch (err) {
      retries++;
      await new Promise(resolve => setTimeout(resolve, RETRY_INTERVAL));
    }
  }
  throw new Error('后端已启动但健康检查响应超时');
}
// ---- S277: AI 浏览器行为策略与安全复位（模块级共享：whenReady 回调与事件均在模块求值后运行） ----
// 根因治理：原生另存为/上传框等系统模态会禁用宿主窗口并挂死 CDP/executeJavaScript，
// agent 彻底失去页面控制且触摸/输入状态可能永久残留。默认策略直接接管这些事件。
if (!global.browserPolicy) {
  global.browserPolicy = { enabled: true, download: 'save', fileInput: 'block', jsDialog: 'dismiss', beforeUnload: true, crashReload: true };
  // S278：启动时合并用户持久化（config.json browserPolicySettings，由 set-browser-policy IPC 写入）
  try {
    const saved = (typeof globalConfig === 'object' && globalConfig) ? globalConfig.browserPolicySettings : null;
    if (saved && typeof saved === 'object') {
      if (typeof saved.enabled === 'boolean') global.browserPolicy.enabled = saved.enabled;
      if (['save', 'cancel', 'ask'].includes(saved.download)) global.browserPolicy.download = saved.download;
      if (['block', 'ask'].includes(saved.fileInput)) global.browserPolicy.fileInput = saved.fileInput;
      if (['dismiss', 'accept', 'ask'].includes(saved.jsDialog)) global.browserPolicy.jsDialog = saved.jsDialog;
      if (typeof saved.beforeUnload === 'boolean') global.browserPolicy.beforeUnload = saved.beforeUnload;
      if (typeof saved.crashReload === 'boolean') global.browserPolicy.crashReload = saved.crashReload;
    }
  } catch (_) {}
}
// S305：S277 策略/仿真域逐字搬移至 main_lib/sap_emulation.js——状态对象经导出共享
// 同一实例（无重绑定），main.js 事件处理器继续原位读写，行为逐点等价。
const { _policyLog, _policyNote, _sapUniquePath, _sapMobileDbg,
        _sapInputDbg, _sapDlgDbg, sapWatchDetach, sapResetEmulation, sapHostTouchClear,
        sapEnsureDialogWatch, sapDropDialogWatch,
        sapReconcileDialogWatch } = require('./main_lib/sap_emulation')
// 通用下载处理函数
function handleDownloadItem(event, item, webContents) {
  // S277：AI 浏览器（webview guest）下载策略——默认自动存盘/丢弃，永不弹原生另存为框。
  // 只处置 guest 发起且尚未指定路径的下载；应用自身与已显式设路径的下载零影响。
  try {
    const isGuest = webContents && !webContents.isDestroyed() && webContents.getType && webContents.getType() === 'webview';
    const pol = global.browserPolicy || {};
    if (isGuest && pol.enabled !== false && !item.getSavePath()) {
      const act = String(pol.download || 'save');
      const fname = item.getFilename();
      if (act === 'cancel') {
        _policyNote(webContents.id, 'download', 'auto-discarded: ' + fname);
        item.cancel();
        return;
      }
      if (act === 'save') {
        const dir = path.join(app.getPath('userData'), 'Super-Agent-Party', 'browser_downloads');
        try { fs.mkdirSync(dir, { recursive: true }); } catch (_) {}
        const full = _sapUniquePath(dir, fname);
        item.setSavePath(full);
        _policyNote(webContents.id, 'download', 'auto-saved: ' + full);
      }
      // act === 'ask' → 维持原生另存为（用户显式选择的现状档）
    }
  } catch (_) {}
  // ✅ 修复：直接使用全局定义的 mainWindow，而不是 getAllWindows()[0]
  if (!mainWindow || mainWindow.isDestroyed()) {
      console.log('主窗口不存在或已销毁，无法发送下载状态');
      return;
  }
  const win = mainWindow;

  const downloadId = Date.now().toString();
  
  // 放入 Map 管理 (你原来写好的逻辑)
  activeDownloads.set(downloadId, item);

  const fileName = item.getFilename();
  const filePath = item.getSavePath();

  // 1. 发送开始事件
  win.webContents.send('download-started', {
      id: downloadId,
      filename: fileName,
      totalBytes: item.getTotalBytes(),
      path: filePath
  });

  // 2. 监听状态更新
  item.on('updated', (event, state) => {
      if (state === 'interrupted') {
          win.webContents.send('download-updated', { id: downloadId, state: 'interrupted' });
      } else if (state === 'progressing') {
          if (item.isPaused()) {
              win.webContents.send('download-updated', { id: downloadId, state: 'paused' });
          } else {
              win.webContents.send('download-updated', {
                  id: downloadId,
                  state: 'progressing',
                  receivedBytes: item.getReceivedBytes(),
                  totalBytes: item.getTotalBytes(),
                  progress: item.getTotalBytes() > 0 ? item.getReceivedBytes() / item.getTotalBytes() : 0
              });
          }
      }
  });

  // 3. 监听完成
  item.once('done', (event, state) => {
      win.webContents.send('download-done', {
          id: downloadId,
          state: state,
          path: item.getSavePath()
      });
      // 下载完成，移除引用
      activeDownloads.delete(downloadId);
  });
}

// 2. 修改监听函数，同时监听两个会话
function setupDownloadListener(win) {
    
    // A. 监听主窗口默认会话 (用于应用自身的下载)
    win.webContents.session.on('will-download', (event, item, webContents) => {
        handleDownloadItem(win, event, item, webContents);
    });

    // B. ★★★ 关键修复：监听 Webview 的隔离会话 ★★★
    // 这里的字符串必须和你 HTML 里 <webview partition="..."> 的值一模一样！
    // 你之前的代码里写的是 'persist:party-browser-session'
    const webviewSession = session.fromPartition('persist:party-browser-session');
    
    webviewSession.on('will-download', (event, item, webContents) => {
        // 让主窗口 (win) 去通知渲染进程
        handleDownloadItem(win, event, item, webContents);
    });
}


// 处理前端发来的控制指令 (暂停/继续/取消)
// R2-5：AI 生成完毕系统通知（Electron 后台提醒，与上游同名通道）
ipcMain.handle('show-notification', (e, title, body) => {
  const { Notification } = require('electron');
  new Notification({ title, body }).show();
});

ipcMain.handle('download-control', (event, { id, action }) => {
  // ★ 同样使用顶部的 activeDownloads
  const item = activeDownloads.get(id);
  
  if (!item) {
    console.log(`未找到下载任务 ID: ${id}`);
    return;
  }

  switch (action) {
    case 'pause':
      if (!item.isPaused()) item.pause();
      break;
    case 'resume':
      if (item.canResume()) item.resume();
      break;
    case 'cancel':
      item.cancel();
      break;
  }
});

// 打开文件所在文件夹
ipcMain.handle('show-item-in-folder', (event, filePath) => {
    if(filePath) shell.showItemInFolder(filePath);
});

// 配置自动更新
function setupAutoUpdater() {
  autoUpdater.autoDownload = false; // 先禁用自动下载
  if (isDev) {
    autoUpdater.on('error', (err) => {
      mainWindow.webContents.send('update-error', err.message);
    });
  }
  autoUpdater.on('update-available', (info) => {
    updateAvailable = true;
    // 显示更新按钮并开始下载
    mainWindow.webContents.send('update-available', info);
    autoUpdater.downloadUpdate(); // 自动开始下载
  });
  autoUpdater.on('download-progress', (progressObj) => {
    mainWindow.webContents.send('download-progress', {
      percent: progressObj.percent.toFixed(1),
      transferred: (progressObj.transferred / 1024 / 1024).toFixed(2),
      total: (progressObj.total / 1024 / 1024).toFixed(2)
    });
  });
  autoUpdater.on('update-downloaded', () => {
    mainWindow.webContents.send('update-downloaded');
  });
}

const PROTOCOL = 'sap';

// --- 1. 尽早获取单实例锁 ---
const gotTheLock = app.requestSingleInstanceLock();

// --- 2. 如果不是第一个实例，直接退出，不要执行任何其他代码 ---
if (!gotTheLock) {
  // 在 Windows 上，第二个实例启动是因为点击了协议链接
  // 我们需要解析参数传给第一个实例，然后立即退出
  const startUrl = process.argv.find(arg => arg.startsWith(`${PROTOCOL}://`));
  if (startUrl) {
    // 这里其实不需要做什么，因为 second-instance 事件会在第一个实例触发
    // 第二个实例直接退出即可
    console.log('Second instance detected with URL:', startUrl);
  }
  app.quit();
  return; // ← 关键：直接返回，阻止后续所有代码执行
}

// --- 3. 只有第一个实例才会执行到这里 ---
let pendingExtensionUrl = null;

// Windows 冷启动处理（第一个实例启动时就带有协议参数）
const startUrl = process.argv.find(arg => arg.startsWith(`${PROTOCOL}://`));
if (startUrl) {
  pendingExtensionUrl = startUrl;
}

app.on('second-instance', (event, commandLine) => {
  // 第二个实例启动时触发，在这里激活第一个实例的窗口并处理 URL
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  }
  
  // 解析命令行参数中的 URL
  const url = commandLine.find(arg => arg.startsWith(`${PROTOCOL}://`));
  handleProtocolUrl(url);
});

// 注册协议（只在第一个实例中执行）
if (process.defaultApp) {
  if (process.argv.length >= 2) {
    app.setAsDefaultProtocolClient(PROTOCOL, process.execPath, [path.resolve(process.argv[1])]);
  }
} else {
  app.setAsDefaultProtocolClient(PROTOCOL);
}

ipcMain.handle('get-window-size', (event) => {
  const win = BrowserWindow.fromWebContents(event.sender);
  return win.getSize();
});

// S142：开关「记住窗口大小」——写盘 remember 标记，关闭时保留尺寸供重新开启后用
ipcMain.handle('set-window-size-memory', (event, flag) => {
  rememberWindowSize = !!flag
  const b = loadWindowBounds()
  b.remember = !!flag
  if (flag && mainWindow && !mainWindow.isDestroyed() && !mainWindow.isMaximized()) {
    const [x, y] = mainWindow.getPosition()
    const [width, height] = mainWindow.getSize()
    Object.assign(b, { x, y, width, height })
  }
  writeWindowBounds(b)
  return true
});
const CHROME_VERSION = '124.0.0.0';
const CHROME_MAJOR = '124';
app.commandLine.appendSwitch('disable-blink-features', 'AutomationControlled');
app.commandLine.appendSwitch('enable-features', 'NetworkService,NetworkServiceInProcess');
app.commandLine.appendSwitch('disable-features', 'CrossOriginOpenerPolicy,SameSiteByDefaultCookies,CookiesWithoutSameSiteMustBeSecure,LogAds');
app.commandLine.appendSwitch('ignore-gpu-blocklist');
// 只有在获得锁（第一个实例）时才执行初始化
app.whenReady().then(async () => {
  try {


    const partySession = session.fromPartition('persist:party-browser-session');

    // 拦截请求头，进行深度伪装
    partySession.webRequest.onBeforeSendHeaders({ urls: ['*://*/*'] }, (details, callback) => {
        const headers = details.requestHeaders;
        
        // 1. 强制 UA
        headers['User-Agent'] = REAL_CHROME_UA;

        // 2. 伪造 Sec-Ch-Ua (Client Hints)
        // 这是 Google 检查的重点
        const brand = `"Chromium";v="${CHROME_MAJOR}", "Google Chrome";v="${CHROME_MAJOR}", "Not-A.Brand";v="99"`;
        headers['Sec-Ch-Ua'] = brand;
        headers['Sec-Ch-Ua-Mobile'] = '?0';
        headers['Sec-Ch-Ua-Full-Version'] = `"${CHROME_VERSION}"`;
        headers['Sec-Ch-Ua-Full-Version-List'] = brand;
        
        // 3. 平台伪装 (根据 process.platform 动态设置)
        let platform = 'Windows';
        if (process.platform === 'darwin') platform = 'macOS';
        else if (process.platform === 'linux') platform = 'Linux';
        headers['Sec-Ch-Ua-Platform'] = `"${platform}"`;

        // 4. 删除 Electron 特征头
        delete headers['Sec-Ch-Ua-Model']; // 桌面端通常没有 Model
        delete headers['Electron-Major-Version'];
        delete headers['X-Electron-App-Name'];

        callback({ requestHeaders: headers });
    });
    app.on('session-created', (sess) => {
        // console.log('发现新 Session 创建:', sess.getUserAgent()); 
        
        // 给每一个新创建的会话（包括 webview 的）都挂上下载监听
        sess.on('will-download', (event, item, webContents) => {
            console.log('捕获到下载请求 (来自 Webview/Session):', item.getFilename());
            handleDownloadItem(event, item, webContents);
        });
        // S278：权限请求显式化——行为与 Electron 默认一致（一律拒绝），但对 AI 浏览器
        // guest 的请求额外记账，让 agent 通过 browser_policy_report 知道"页面要过权限被拒"。
        try {
            sess.setPermissionRequestHandler((wc, permission, callback, details) => {
                try {
                    if (wc && !wc.isDestroyed() && wc.getType && wc.getType() === 'webview'
                        && (global.browserPolicy || {}).enabled !== false) {
                        _policyNote(wc.id, 'permission', 'denied: ' + String(permission || '')
                            + (details && details.requestingUrl ? ' <- ' + String(details.requestingUrl).slice(0, 80) : ''));
                    }
                } catch (_) {}
                callback(false);
            });
        } catch (_) {}
    });
    session.defaultSession.on('will-download', (event, item, webContents) => {
        console.log('捕获到下载请求 (来自主窗口):', item.getFilename());
        handleDownloadItem(event, item, webContents);
    });    
      // 默认配置
    global.vmcCfg = {
      receive: { enable: false, port: 39539,syncExpression: false },
      send:    { enable: false, host: '127.0.0.1', port: 39540 }
    };
    ipcMain.handle('get-vmc-config', () => {
      // 保证字段存在，避免 undefined
      global.vmcCfg.receive.syncExpression ??= false;
      return global.vmcCfg;
    });
    // 创建骨架屏窗口
    createSkeletonWindow()
    if (global.vmcCfg.receive.enable) startVMCReceiver(global.vmcCfg);
    // 启动后端服务（现在会自动查找可用端口）
    await startBackend()
    ipcMain.handle('get-backend-logs', () => {
      return logBuffer.join('\n');
    });
    // 等待后端服务准备就绪
    await waitForBackend()
    
    // 后端服务准备就绪后，加载完整内容
    console.log(`Backend server is running at http://${HOST}:${PORT}`)

    if (IS_INTERNAL_MODE_ACTIVE) {
        try {
            // Electron 会将活动端口写入 userData 目录下的 DevToolsActivePort 文件
            const portFile = path.join(app.getPath('userData'), 'DevToolsActivePort');
            
            // 给一点点时间确保文件写入（通常 Ready 时已经有了，为了稳妥可以用个简单的轮询，这里直接读通常没问题）
            // 如果读取失败，尝试等待 500ms
            if (!fs.existsSync(portFile)) {
                await new Promise(r => setTimeout(r, 500));
            }
            
            if (fs.existsSync(portFile)) {
                const content = fs.readFileSync(portFile, 'utf8');
                // 文件格式第一行是端口号，第二行是路径
                const realPort = parseInt(content.split('\n')[0], 10);
                
                if (!isNaN(realPort)) {
                    SESSION_CDP_PORT = realPort;
                    console.log(`✅ [CDP] 成功获取系统分配内置浏览器调试端口: ${SESSION_CDP_PORT}`);
                }
            } else {
                console.error('❌ [CDP] 未找到 DevToolsActivePort 文件，无法获取端口');
            }
        } catch (e) {
            console.error('❌ [CDP] 读取端口文件失败:', e);
        }
    }

    ipcMain.handle('get-app-path', () => {
      return app.getAppPath();
    });

    // 1. 获取 CDP 状态 (前端初始化用)
    ipcMain.handle('get-internal-cdp-info', () => {
      return {
        active: IS_INTERNAL_MODE_ACTIVE,
        port: SESSION_CDP_PORT
      };
    });

    // 3. 处理 Chrome 配置保存 (也是调用 saveEnvVariable)
    // 前端传来的 settings 是一个对象，saveEnvVariable 现在能处理它了
    ipcMain.handle('save-chrome-config', async (event, settings) => {
      saveEnvVariable('chromeMCPSettings', settings);
      return true;
    });

    // S227: 重定向护栏 IPC —— 默认 guardRedirect=false 时挂起表恒空，工具查询恒空
    ipcMain.handle('set-guard-flag', (e, on) => { global.guardRedirect = !!on; return true; });
    ipcMain.handle('guard-authorize', (e, payload) => {
      const url = payload && payload.url;
      _guardAuthorizeUrl(url, payload && payload.ttl);
      return true;
    });
    ipcMain.handle('guard-list', () => Object.keys(_guardPending).map((id) => ({ id: Number(id), url: _guardPending[id] })));
    ipcMain.handle('guard-decide', (e, payload) => {
      const id = payload && payload.id;
      const allow = !!(payload && payload.allow);
      if (id == null || !(_guardPending[id])) return false;
      const url = _guardPending[id];
      delete _guardPending[id];
      if (allow) {
        const wc = webContents.fromId(Number(id));
        if (wc) { _guardAuthorizeUrl(url); try { wc.loadURL(url); } catch (_) {} }
      }
      return true;
    });

    // S229: 内置浏览器移动端仿真（Android Chrome UA + 手机视口 + 触摸）。
    // 优先走 CDP Emulation（真视口/触摸）；调试器被 DevTools 占用时回退为仅 setUA，渲染层会另设 414 宽视口。
    const SAP_MOBILE_UA = 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36';
    ipcMain.handle('set-webview-mobile', async (e, payload) => {
      try {
        const wcId = Number(payload && payload.wcId);
        const mobile = !!(payload && payload.mobile);
        const desktopUA = (payload && payload.desktopUA) || '';
        if (!wcId) return { ok: false, err: 'no-wcid' };
        const wc = webContents.fromId(wcId);
        if (!wc || wc.isDestroyed()) return { ok: false, err: 'no-webcontents' };
        if (mobile) {
          let touchOn = false;
          try { wc.setUserAgent(SAP_MOBILE_UA); } catch (_) {}
          try {
            if (!wc.debugger.isAttached()) {
              wc.debugger.attach('1.3');
              _sapMobileDbg.add(wcId);
              sapWatchDetach(wc);
              wc.once('destroyed', () => { _sapMobileDbg.delete(wcId); });
              touchOn = true;  // S321：语义=「本地 attach 成功，覆盖可能落地」——后续任一失败须强制全量复位
            }
            await wc.debugger.sendCommand('Emulation.setUserAgentOverride', { userAgent: SAP_MOBILE_UA, acceptLanguage: 'zh-CN,zh;q=0.9,en;q=0.8', platform: 'Android' });
            // S249: dsf 必须用系统默认(3x 缓冲 vs 屏 dpr 不符 → 页面只可见 ~dpr/3 且鼠标坐标错位，人工验证码都点不中)；
            // 高度取真实可视 DIP（钉死 896 在缩放下会把页面下截裁掉且不滚动）
            let _vh = 896;
            try { const _sz = wc.getContentSize(); if (_sz && _sz[1] > 240) _vh = Math.round(_sz[1]); } catch (_) {}
            await wc.debugger.sendCommand('Emulation.setDeviceMetricsOverride', { width: 414, height: _vh, deviceScaleFactor: 0, mobile: true, screenOrientation: { type: 'portraitPrimary', angle: 0 } });
            // S321（贴吧 new_page(mobile) 事故）：触摸仿真全局停发——guest 的
            // setTouchEmulationEnabled(true) 会翻转整个窗口的触摸模式（经 NativeWindowKit
            // 与宿主共享），guest 销毁不复位，主 UI 点击须双击+光标变触摸点，只能重启解。
            // 移动内容靠 UA+视口即可拿到；此处顺带显式清掉 guest 上旧会话可能残留的触摸覆盖。
            try { await wc.debugger.sendCommand('Emulation.setEmitTouchEventsForMouse', { enabled: false }); } catch (_) {}
            try { await wc.debugger.sendCommand('Emulation.setTouchEmulationEnabled', { enabled: false, maxTouchPoints: 0 }); } catch (_) {}
            return { ok: true, cdp: true, touch: 'off-by-policy' };
          } catch (ce) {
            // S277：CDP 覆盖已落地但后续步骤失败 → 立即全量补偿复位并如实报错，
            // 杜绝"渲染层以为成功、实际残留覆盖态"。未触及覆盖的失败仍走 S229 UA 降级。
            if (touchOn) {
              try { await sapResetEmulation(wc, wcId, { force: true }); } catch (_) {}
              try { if (desktopUA) wc.setUserAgent(desktopUA); } catch (_) {}
              return { ok: false, cdp: false, err: 'emulation-failed-touch-reset: ' + String((ce && ce.message) || ce) };
            }
            return { ok: true, cdp: false, err: 'emulation-fallback: ' + String((ce && ce.message) || ce) };
          }
        } else {
          // S263 → S277：复位改为无条件助手调用（记账命中即可强制补 attach），失败如实
          // 携带 reset-err 上报渲染层，不再静默吞——触摸残留事故的直接封堵。
          const rr = await sapResetEmulation(wc, wcId, { detachInput: true });
          try { if (desktopUA) wc.setUserAgent(desktopUA); } catch (_) {}
          return { ok: true, cdp: false, reset: rr.ok ? 'ok' : ('reset-failed: ' + (rr.err || '?')) };
        }
      } catch (err) {
        return { ok: false, err: String((err && err.message) || err) };
      }
    });

    // S254: CDP 真输入事件派发（isTrusted，浏览器命中测试路由——与人手操作等价）。
    // 解决 AI 侧 window.scrollBy 滚不动内层容器（如贴吧 uniapp .uni-frs）、el.click()
    // untrusted 卡片无响应的人机差异问题。DevTools 占用调试器时返回 devtools-busy 由渲染层回退。
    const _sapInputErr = (e) => String((e && e.message) || e || '').slice(0, 140);
    // S263: wheel/click 的临时 attach 用独立集合（_sapInputDbg，S277 起为模块级）——混进
    // _sapMobileDbg 会让 desktop off 误认 mobile 来源，且原 off 双条件闸不命中时整套复位
    // 被跳过（touch 残留事故根因之一）。
    ipcMain.handle('cdp-input-wheel', async (e, payload) => {
      try {
        const wcId = Number(payload && payload.wcId);
        const wc = wcId ? webContents.fromId(wcId) : null;
        if (!wc || wc.isDestroyed()) return { ok: false, err: 'no-webcontents' };
        const x = Math.max(0, Math.round(Number(payload.x) || 0));
        const y = Math.max(0, Math.round(Number(payload.y) || 0));
        const dy = Math.round(Number(payload.deltaY) || 300);
        const steps = Math.max(1, Math.min(12, Number(payload.steps) || 6));
        try {
          if (!wc.debugger.isAttached()) { wc.debugger.attach('1.3'); _sapInputDbg.add(wcId); sapWatchDetach(wc); wc.once('destroyed', () => { _sapInputDbg.delete(wcId); }); }
        } catch (ae) { return { ok: false, err: 'devtools-busy: ' + _sapInputErr(ae) }; }
        const per = Math.round(dy / steps);
        for (let i = 0; i < steps; i++) {
          try {
            await wc.debugger.sendCommand('Input.dispatchMouseEvent', { type: 'mouseWheel', x, y, deltaX: 0, deltaY: per });
          } catch (se) { return { ok: i > 0, partial: true, err: _sapInputErr(se) }; }
          await new Promise((r) => setTimeout(r, 16));
        }
        return { ok: true, steps, deltaY: dy };
      } catch (err) { return { ok: false, err: _sapInputErr(err) }; }
    });
    ipcMain.handle('cdp-input-click', async (e, payload) => {
      try {
        const wcId = Number(payload && payload.wcId);
        const wc = wcId ? webContents.fromId(wcId) : null;
        if (!wc || wc.isDestroyed()) return { ok: false, err: 'no-webcontents' };
        const x = Math.max(0, Math.round(Number(payload.x) || 0));
        const y = Math.max(0, Math.round(Number(payload.y) || 0));
        try {
          if (!wc.debugger.isAttached()) { wc.debugger.attach('1.3'); _sapInputDbg.add(wcId); sapWatchDetach(wc); wc.once('destroyed', () => { _sapInputDbg.delete(wcId); }); }
        } catch (ae) { return { ok: false, err: 'devtools-busy: ' + _sapInputErr(ae) }; }
        const base = { x, y, button: 'left', clickCount: 1 };
        try {
          await wc.debugger.sendCommand('Input.dispatchMouseEvent', Object.assign({ type: 'mouseMoved' }, base));
          await wc.debugger.sendCommand('Input.dispatchMouseEvent', Object.assign({ type: 'mousePressed' }, base));
          await wc.debugger.sendCommand('Input.dispatchMouseEvent', Object.assign({ type: 'mouseReleased' }, base));
        } catch (se) { return { ok: false, err: _sapInputErr(se) }; }
        return { ok: true, x, y };
      } catch (err) { return { ok: false, err: _sapInputErr(err) }; }
    });

    // S379：agent webview_cookie——读写 webview 所属分区 Cookie（含 httpOnly，
    // document.cookie 的超集）。session 从 wcId 解析：Cookie 属分区不属标签。
    // 开关闸在 python 侧（chromeMCPSettings.agentCookies 双闸），这里只管执行。
    ipcMain.handle('webview-cookie', async (e, payload) => {
      try {
        const wcId = Number(payload && payload.wcId);
        const wc = wcId ? webContents.fromId(wcId) : null;
        if (!wc || wc.isDestroyed()) return { ok: false, err: 'no-webcontents' };
        const ses = wc.session;
        const action = String((payload && payload.action) || '');
        const d = (payload && payload.details) || {};
        if (action === 'set') {
          if (!d.url || !d.name) return { ok: false, err: 'set requires url+name' };
          const det = { url: String(d.url), name: String(d.name), value: String(d.value || '') };
          if (d.domain) det.domain = String(d.domain);
          if (d.path) det.path = String(d.path);
          det.secure = !!d.secure;
          det.httpOnly = !!d.httpOnly;
          if (d.sameSite) det.sameSite = String(d.sameSite);
          if (d.expirationDate) det.expirationDate = Number(d.expirationDate);
          await ses.cookies.set(det);
          return { ok: true, partition: ses.partition, name: det.name,
                   domain: det.domain || '(derived from url)', path: det.path || '/' };
        }
        if (action === 'list') {
          const filter = {};
          if (d.url) filter.url = String(d.url);
          if (d.domain) filter.domain = String(d.domain);
          if (!filter.url && !filter.domain) return { ok: false, err: 'list requires url or domain' };
          const all = await ses.cookies.get(filter);
          const rows = all.slice(0, 50).map((c) => ({
            name: c.name, value: String(c.value || '').slice(0, 200),
            domain: c.domain, path: c.path, secure: !!c.secure, httpOnly: !!c.httpOnly,
            sameSite: c.sameSite, session: !!c.session, expirationDate: c.expirationDate || 0,
          }));
          return { ok: true, partition: ses.partition, total: all.length,
                   returned: rows.length, cookies: rows,
                   note: all.length > rows.length ? '超出 50 条已截断——缩小 url/domain 范围再查' : '' };
        }
        if (action === 'delete') {
          if (!d.url || !d.name) return { ok: false, err: 'delete requires url+name' };
          await ses.cookies.remove(String(d.url), String(d.name));
          return { ok: true, partition: ses.partition };
        }
        return { ok: false, err: 'unknown action' };
      } catch (err) { return { ok: false, err: _sapInputErr(err) }; }
    });

    // S277：应急仿真复位（agent 工具 reset_page_state / 设置页自救按钮共用）。
    // force：无视记账强制清全套 CDP 覆盖并恢复默认 UA——专治"移动端早已关掉但光标仍是
    // 触摸点/点击要双击"的残留态。
    ipcMain.handle('webview-emulation-reset', async (e, wcId) => {
      try {
        const id = Number(wcId);
        if (id === 0) { // S321：宿主清扫（wcId=0）——标签全关也能解「点击要双击」残局
          const win = (mainWindow && !mainWindow.isDestroyed()) ? mainWindow : (BrowserWindow.getAllWindows()[0] || null);
          return await sapHostTouchClear(win ? win.webContents : null);
        }
        if (!id) return { ok: false, err: 'no-wcid' };
        const wc = webContents.fromId(id);
        if (!wc || wc.isDestroyed()) return { ok: false, err: 'no-webcontents' };
        const rr = await sapResetEmulation(wc, id, { force: true, defaultUA: true, detachInput: true });
        if (rr.ok) _policyNote(id, 'reset', 'reset_page_state executed (emulation cleared, stale debugger detached)');
        return rr;
      } catch (err) { return { ok: false, err: String((err && err.message) || err) }; }
    });

    // S321：启动自愈——旧版本 guest 泄漏的宿主触摸模式（点击须双击/光标触摸点，
    // 关标签不复原）在下次启动即自动清掉；DevTools 占用等情况静默跳过。
    setTimeout(() => {
      try {
        const w = (mainWindow && !mainWindow.isDestroyed()) ? mainWindow : (BrowserWindow.getAllWindows()[0] || null);
        if (w) sapHostTouchClear(w.webContents).catch(() => {});
      } catch (_) {}
    }, 2000);

    // S278：行为策略热更新 + 持久化（渲染层设置页调用；config.json 落盘供下次启动）
    ipcMain.handle('set-browser-policy', (e, raw) => {
      try {
        const pol = global.browserPolicy;
        const o = (raw && typeof raw === 'object') ? raw : {};
        pol.enabled = o.enabled !== false;
        pol.download = ['save', 'cancel', 'ask'].includes(o.download) ? o.download : 'save';
        pol.fileInput = ['block', 'ask'].includes(o.fileInput) ? o.fileInput : 'block';
        pol.jsDialog = ['dismiss', 'accept', 'ask'].includes(o.jsDialog) ? o.jsDialog : 'dismiss';
        pol.beforeUnload = o.beforeUnload !== false;
        pol.crashReload = o.crashReload !== false;
        try {
          saveEnvVariable('browserPolicySettings', { enabled: pol.enabled, download: pol.download, fileInput: pol.fileInput, jsDialog: pol.jsDialog, beforeUnload: pol.beforeUnload, crashReload: pol.crashReload });
        } catch (_) {}
        sapReconcileDialogWatch();
        return true;
      } catch (err) { console.error('set-browser-policy failed:', err); return false; }
    });

    // S278：取走并清空某 guest 的自动决策记账（browser_policy_report 工具后端）
    ipcMain.handle('policy-take', (e, wcId) => {
      try {
        const id = Number(wcId) || 0;
        if (!id) {
          const all = [];
          _policyLog.forEach((arr, k) => { arr.forEach((x) => all.push(Object.assign({ wc: k }, x))); });
          _policyLog.clear();
          return all;
        }
        const a = _policyLog.get(id) || [];
        _policyLog.delete(id);
        return a;
      } catch (_) { return []; }
    });

    // 添加获取端口信息的 IPC 处理
    ipcMain.handle('get-server-info', () => {
      return {
        port: PORT,
        defaultPort: DEFAULT_PORT,
        isDefaultPort: PORT === DEFAULT_PORT
      }
    })

    ipcMain.handle('set-env', async (event, arg) => {
      saveEnvVariable(arg.key, arg.value);
    });
    //重启应用
    ipcMain.handle('restart-app', () => {
      app.relaunch();
      app.exit();
    })

    ipcMain.handle('save-screenshot-direct', async (event, { buffer }) => {
      // S238：S236 曾把 Uint8Array 跨 contextBridge 直传——到达本进程时长度为 0，
      // 写出 0 字节假图被当图片喂给上游模型吃 400。改传 base64 字符串（跨桥可靠），
      // 此处解码并拒空：空数据抛错让调用方拿到 Screenshot Error 而非假 URL。
      let buf = null;
      try {
        if (typeof buffer === 'string') buf = Buffer.from(buffer, 'base64');
        else if (buffer && buffer.length) buf = Buffer.from(buffer);
      } catch (_) { buf = null; }
      if (!buf || !buf.length) {
        console.error('[Screenshot] 空截图载荷，拒绝落盘 (typeof=' + typeof buffer + ')');
        throw new Error('empty screenshot payload');
      }
      // 1. 确定保存路径: userData/uploaded_files
      // 确保这个路径和 Python 后端挂载的静态目录一致
      const uploadDir = path.join(app.getPath('userData'),'Super-Agent-Party', 'uploaded_files');
      
      // 2. 确保目录存在
      if (!fs.existsSync(uploadDir)) {
        fs.mkdirSync(uploadDir, { recursive: true });
      }

      // 3. 生成文件名
      const filename = `screenshot-${Date.now()}-${Math.random().toString(36).substr(2, 6)}.jpg`;
      const filePath = path.join(uploadDir, filename);

      // 4. 写入文件
      fs.writeFileSync(filePath, buf);
      
      // 5. 只返回文件名，由前端拼接 URL
      return filename;
    });

    // 在 main.js 的 app.whenReady().then(async () => { 中添加以下代码

    // S375：扩展窗注册表——同插件复用一窗（聚焦+loadURL 新版）而非每次新开窗；
    // reload/close-extension-window 供卡片按钮与 agent restart_extension_local 刷表面。
    const extensionWindows = new Map();

    ipcMain.handle('open-extension-window', async (_, { url, extension }) => {
      const eid = String((extension && extension.id) || '');
      const existing = eid ? extensionWindows.get(eid) : null;
      if (existing && !existing.isDestroyed()) {
        existing.show();
        existing.focus();
        await existing.loadURL(url);   // S375：复用同窗=加载新版本
        return existing.id;
      }
      const { width, height } = screen.getPrimaryDisplay().workAreaSize;
      
      // 根据扩展配置决定窗口属性
      const windowConfig = {
        width: extension.width || 800,
        height: extension.height || 600,
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: false,
          // S394：webSecurity 恢复默认（true）——扩展窗 preload 同为全量 API，
          // 跨源读写放大面不再敞开（同主窗 395 处说明）。
          webviewTag: true,
          devTools: isDev,
          preload: path.join(__dirname, 'static/js/preload.js')
        }
      };

      // 如果扩展需要透明和无边框
      if (extension.transparent) {
        Object.assign(windowConfig, {
          frame: false,
          transparent: true,
          alwaysOnTop: true,
          skipTaskbar: false,
          hasShadow: false,
          backgroundColor: 'rgba(0, 0, 0, 0)',
        });
      } else {
        // 普通窗口配置
        Object.assign(windowConfig, {
          frame: true,
          transparent: false,
          titleBarStyle: isMac ? 'hiddenInset' : 'default',
          icon: 'static/source/icon.png'
        });
      }

      const extensionWindow = new BrowserWindow(windowConfig);

      // S375：登记进注册表（closed 即清）
      if (eid) {
        extensionWindows.set(eid, extensionWindow);
        extensionWindow.on('closed', () => { extensionWindows.delete(eid); });
      }

      // 启用远程模块
      remoteMain.enable(extensionWindow.webContents);
      
      // 加载URL
      await extensionWindow.loadURL(url);
      
      // 如果是透明窗口，设置一些特殊行为
      if (extension.transparent) {
        // 可以根据需要设置鼠标穿透等行为
        // extensionWindow.setIgnoreMouseEvents(false);
      }
      
      return extensionWindow.id;
    });

    // S375：扩展窗重载/关闭（卡片 重启/关闭 按钮 + agent restart_extension_local 刷表面）
    ipcMain.handle('reload-extension-window', (_, { ext_id }) => {
      const w = extensionWindows.get(String(ext_id || ''));
      if (w && !w.isDestroyed()) { w.show(); w.webContents.reload(); return true; }
      return false;
    });
    ipcMain.handle('close-extension-window', (_, { ext_id }) => {
      const w = extensionWindows.get(String(ext_id || ''));
      if (w && !w.isDestroyed()) { w.close(); return true; }
      return false;
    });


ipcMain.handle('upload-to-workspace', async (event, { targetDirPath, sourceFilePaths }) => {
  try {
    if (!fs.existsSync(targetDirPath)) {
      return { success: false, error: '目标路径不存在' };
    }

    for (const source of sourceFilePaths) {
      const fileName = path.basename(source);
      const destPath = path.join(targetDirPath, fileName);
      
      // 原生同步拷贝（不支持直接拷贝整个文件夹，仅支持文件）
      fs.copyFileSync(source, destPath);
    }
    return { success: true };
  } catch (error) {
    console.error('上传失败:', error);
    return { success: false, error: error.message };
  }
});

    ipcMain.handle('start-vrm-window', async (_, windowConfig = {}) => {
      // S384：按 profile 去重（仿 SoulX 单例先例）——同 profile 已存在=聚焦；
      // 多角色卡各自成窗的能力保留，连点不再堆叠窗群
      const profile = String(windowConfig.profile || 'default');
      const prevWin = vrmProfiles.get(profile);
      if (prevWin && !prevWin.isDestroyed()) {
        if (prevWin.isMinimized()) prevWin.restore();
        prevWin.show();
        prevWin.focus();
        return prevWin.id;
      }
      const { width, height } = screen.getPrimaryDisplay().workAreaSize;

      // 使用传入的配置或默认值
      const windowWidth = windowConfig.width || 540;
      const windowHeight = windowConfig.height || 960;

      const x = windowConfig.x !== undefined ? windowConfig.x : width - windowWidth - 40;
      // 修复：当屏幕高度小于窗口高度时，避免y坐标为负数
      let defaultY;
      if (height >= windowHeight) {
        defaultY = height - windowHeight; // 屏幕够高时，放在底部
      } else {
        defaultY = 0; // 屏幕不够高时，放在顶部，避免窗口超出屏幕
      }
      const y = windowConfig.y !== undefined ? windowConfig.y : defaultY;

      const vrmWindow = new BrowserWindow({
        width: windowWidth,
        height: windowHeight,
        x,
        y,
        transparent: true,
        frame: false,
        alwaysOnTop: true,
        skipTaskbar: true,
        hasShadow: false,
        acceptFirstMouse: true,
        backgroundColor: 'rgba(0, 0, 0, 0)',
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: true,
          enableRemoteModule: true,
          sandbox: false,
          webgl: true,
          devTools: isDev,
          webAudio: true,
          autoplayPolicy: 'no-user-gesture-required',
          preload: path.join(__dirname, 'static/js/preload.js')
        }
      });

      // 加载页面
      await vrmWindow.loadURL(`http://${HOST}:${PORT}/vrm.html`);
      // 默认设置（不穿透，可以交互）
      vrmWindow.setIgnoreMouseEvents(false);
      vrmWindow.setAlwaysOnTop(true);
      // 保存窗口引用
      vrmWindows.push(vrmWindow);
      vrmProfiles.set(profile, vrmWindow);

      // 窗口关闭处理
      vrmWindow.on('closed', () => {
        vrmWindows = vrmWindows.filter(w => w !== vrmWindow);
        if (vrmProfiles.get(profile) === vrmWindow) vrmProfiles.delete(profile);  // S384
      });

      return vrmWindow.id;  // 可选：返回窗口 ID 用于后续操作
    });
    // S91(THA)：桌宠窗口（透明置顶无边框，仿 vrm 窗先例，参数随上游终态）
    ipcMain.handle('start-tha-window', async (_, windowConfig = {}) => {
      // S384：单例复用（仿 SoulX 先例）——连点聚焦已有窗，不再堆叠
      thaWindows = thaWindows.filter(w => !w.isDestroyed());
      if (thaWindows.length > 0) {
        const existing = thaWindows[0];
        if (existing.isMinimized()) existing.restore();
        existing.show();
        existing.focus();
        return existing.id;
      }
      const { width, height } = screen.getPrimaryDisplay().workAreaSize;
      const windowWidth = windowConfig.width || 540;
      const windowHeight = windowConfig.height || 540;

      const x = windowConfig.x !== undefined ? windowConfig.x : width - windowWidth - 40;
      let defaultY;
      if (height >= windowHeight) {
        defaultY = height - windowHeight;
      } else {
        defaultY = 0;
      }
      const y = windowConfig.y !== undefined ? windowConfig.y : defaultY;

      const thaWindow = new BrowserWindow({
        width: windowWidth,
        height: windowHeight,
        x,
        y,
        transparent: true,
        frame: false,
        alwaysOnTop: true,
        skipTaskbar: true,
        hasShadow: false,
        acceptFirstMouse: true,
        backgroundColor: 'rgba(0, 0, 0, 0)',
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: true,
          enableRemoteModule: true,
          sandbox: false,
          devTools: isDev,
          webAudio: true,
          autoplayPolicy: 'no-user-gesture-required',
          preload: path.join(__dirname, 'static/js/preload.js')
        }
      });

      await thaWindow.loadURL(`http://${HOST}:${PORT}/tha.html`);
      thaWindow.setIgnoreMouseEvents(false);
      thaWindow.setAlwaysOnTop(true);
      thaWindows.push(thaWindow);

      thaWindow.on('closed', () => {
        thaWindows = thaWindows.filter(w => w !== thaWindow);
      });

      return thaWindow.id;
    });

    ipcMain.handle('stop-tha-window', (_, windowId) => {
      if (windowId !== undefined) {
        const win = thaWindows.find(w => w.id === windowId);
        if (win && !win.isDestroyed()) {
          win.close();
        }
        thaWindows = thaWindows.filter(w => w.id !== windowId);
      } else {
        thaWindows.forEach(win => {
          if (!win.isDestroyed()) {
            win.close();
          }
        });
        thaWindows = [];
      }
    });
    // === S136(SoulX)：真人伴侣窗口（上游终态：单例复用 + 透明置顶 + 免手势自动播放） ===
    ipcMain.handle('start-soulx-window', async (_, windowConfig = {}) => {
      // 单例：已有 SoulX 窗口则聚焦复用，避免多窗口同时播放音频
      soulxWindows = soulxWindows.filter(w => !w.isDestroyed());
      if (soulxWindows.length > 0) {
        const existing = soulxWindows[0];
        if (existing.isMinimized()) existing.restore();
        existing.show();
        existing.focus();
        return existing.id;
      }

      const { width, height } = screen.getPrimaryDisplay().workAreaSize;
      const windowWidth = windowConfig.width || 540;
      const windowHeight = windowConfig.height || 540;

      const x = windowConfig.x !== undefined ? windowConfig.x : width - windowWidth - 40;
      let defaultY;
      if (height >= windowHeight) {
        defaultY = height - windowHeight;
      } else {
        defaultY = 0;
      }
      const y = windowConfig.y !== undefined ? windowConfig.y : defaultY;

      const soulxWindow = new BrowserWindow({
        width: windowWidth,
        height: windowHeight,
        x,
        y,
        transparent: true,
        frame: false,
        alwaysOnTop: true,
        skipTaskbar: true,
        hasShadow: false,
        acceptFirstMouse: true,
        backgroundColor: 'rgba(0, 0, 0, 0)',
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: true,
          enableRemoteModule: true,
          sandbox: false,
          webgl: true,
          devTools: isDev,
          webAudio: true,
          autoplayPolicy: 'no-user-gesture-required',
          preload: path.join(__dirname, 'static/js/preload.js')
        }
      });

      await soulxWindow.loadURL(`http://${HOST}:${PORT}/soulx.html`);
      soulxWindow.setIgnoreMouseEvents(false);
      soulxWindow.setAlwaysOnTop(true);
      soulxWindows.push(soulxWindow);

      soulxWindow.on('closed', () => {
        soulxWindows = soulxWindows.filter(w => w !== soulxWindow);
      });

      return soulxWindow.id;
    });

    ipcMain.handle('stop-soulx-window', (_, windowId) => {
      if (windowId !== undefined) {
        const win = soulxWindows.find(w => w.id === windowId);
        if (win && !win.isDestroyed()) {
          win.close();
        }
        soulxWindows = soulxWindows.filter(w => w.id !== windowId);
      } else {
        soulxWindows.forEach(win => {
          if (!win.isDestroyed()) {
            win.close();
          }
        });
        soulxWindows = [];
      }
    });
    // === S135(minimal)：极简模式窗口（上游 A4 终态；灵动岛通知一行不随迁） ===
    ipcMain.handle('open-minimal-window', async () => {
      if (minimalWindow && !minimalWindow.isDestroyed()) {
        minimalWindow.close();
        minimalWindow = null;
      }

      const { width: screenW, height: screenH } = screen.getPrimaryDisplay().workAreaSize;
      const winW = 520;
      const winH = 420;

      minimalWindow = new BrowserWindow({
        width: winW,
        height: winH,
        x: Math.round((screenW - winW) / 2),
        y: Math.round(screenH - winH - 40),
        frame: false,
        transparent: true,
        alwaysOnTop: true,
        skipTaskbar: false,
        hasShadow: false,
        resizable: true,
        backgroundColor: 'rgba(0, 0, 0, 0)',
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: false,
          devTools: isDev,
          preload: path.join(__dirname, 'static/js/preload.js')
        }
      });

      remoteMain.enable(minimalWindow.webContents);
      await minimalWindow.loadURL(`http://${HOST}:${PORT}/minimal.html`);

      minimalWindow.on('closed', () => {
        minimalWindow = null;
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('minimal-window-closed');
        }
        // S139(R6)：通知灵动岛极简模式已关闭（上游终态，S135 遗留随迁）
        if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
          dynamicIslandWindow.webContents.send('minimal-window-closed');
        }
      });

      return true;
    });

    ipcMain.handle('close-minimal-window', async () => {
      if (minimalWindow && !minimalWindow.isDestroyed()) {
        minimalWindow.close();
        minimalWindow = null;
      }
      return true;
    });

    ipcMain.handle('get-minimal-window-state', async () => {
      return !!(minimalWindow && !minimalWindow.isDestroyed());
    });

    // === S285: HUD 胶囊看门狗（主进程兜底）+ 岛窗 console 转发 ===
    // 岛窗穿透态下光标进入胶囊热点矩形 → 临时解除穿透。主进程轮询不依赖岛页 JS
    // 新旧/Blink 事件转发是否可靠（S282 页内双保险在部分机器上双双失效，见排障
    // 记录）；他人（island-app/HUD 页）自行解除的穿透完全不介入——"自己放的自己收"。
    const _hudWatch = { cfg: null, cfgMtime: 0, releasedBy: null, timer: null, probeTs: 0, probeHold: false, geom: null, geomTs: 0 };
    function _hudWatchCfg() {
      let st = null;
      try { st = fs.statSync(path.join(app.getPath('userData'), 'hud_cfg.json')); } catch (e) {}
      if (st && st.mtimeMs !== _hudWatch.cfgMtime) {
        try {
          _hudWatch.cfg = JSON.parse(fs.readFileSync(path.join(app.getPath('userData'), 'hud_cfg.json'), 'utf8'));
          _hudWatch.cfgMtime = st.mtimeMs;
        } catch (e) { _hudWatch.cfg = null; }
      }
      // 文件缺失=前端 DEFAULTS（enabled/capsule 开、se 角）
      const c = _hudWatch.cfg || {};
      const pos = ['nw', 'ne', 'sw', 'se', 'n', 's'];
      return {
        enabled: c.enabled !== false,
        capsule: c.capsule !== false,
        position: pos.indexOf(c.position) >= 0 ? c.position : 'se',
      };
    }
    function _rectHas(r, p) { return p.x >= r.x && p.x <= r.x + r.w && p.y >= r.y && p.y <= r.y + r.h; }
    function _hudHotspot(b, position) {
      // CSS 契约：.hud-pos-* 偏移 12px，胶囊 18px；容差 10px 补偿边缘悬停丢失
      const PAD = 10, SIZE = 18, OFF = 12;
      let x, y;
      if (position === 'n' || position === 's') x = b.x + Math.round(b.width / 2 - SIZE / 2);
      else if (position === 'ne' || position === 'se') x = b.x + b.width - OFF - SIZE;
      else x = b.x + OFF;
      if (position === 'nw' || position === 'n' || position === 'ne') y = b.y + OFF;
      else y = b.y + b.height - OFF - SIZE;
      return { x: x - PAD, y: y - PAD, w: SIZE + PAD * 2, h: SIZE + PAD * 2 };
    }
    function _hudZone(b, position) {
      // 释放判定大区：覆盖胶囊+历史面板（面板 320 宽 / 62vh 高 + 头部余量）
      const W = 360, H = Math.round(b.height * 0.66) + 40;
      if (position === 'n' || position === 's') {
        return { x: b.x + b.width / 2 - W / 2, y: position === 'n' ? b.y : b.y + b.height - H, w: W, h: H };
      }
      return {
        x: position === 'nw' || position === 'sw' ? b.x : b.x + b.width - W,
        y: position === 'nw' || position === 'n' || position === 'ne' ? b.y : b.y + b.height - H,
        w: W, h: H,
      };
    }
    function _hudGeomProbe(win) {
      // S286：取页面实测几何（胶囊 rect + 视口 inner），供光标→CSS 空间的比例映射；2.5s 缓存
      _hudWatch.geomTs = Date.now();
      win.webContents.executeJavaScript('(window.__hudDiagLite ? __hudDiagLite() : null)')
        .then((g) => { _hudWatch.geom = (g && g.rect && Array.isArray(g.inner) && g.inner[0] > 0) ? g : null; })
        .catch(() => { _hudWatch.geom = null; });
    }
    function _hudCssPoints(cur, b, g) {
      // 光标可能处在物理像素或 DIP 坐标系（高 DPI 机器上 getCursorScreenPoint 实测返回物理值）；
      // 三候选：原值平移、除以 scaleFactor、按 inner/bounds 实测比例缩放——任一命中即认可。
      const out = [{ x: cur.x - b.x, y: cur.y - b.y }];
      let sf = 1;
      try { sf = (screen.getDisplayMatching(b) || screen.getPrimaryDisplay()).scaleFactor || 1; } catch (e) {}
      out.push({ x: (cur.x - b.x) / sf, y: (cur.y - b.y) / sf });
      if (g && b.width > 0 && b.height > 0) {
        out.push({ x: (cur.x - b.x) * g.inner[0] / b.width, y: (cur.y - b.y) * g.inner[1] / b.height });
      }
      return out;
    }
    function _hudCssHit(r, pts, pad) {
      return pts.some((c) => c.x >= r.l - pad && c.x <= r.l + r.w + pad && c.y >= r.t - pad && c.y <= r.t + r.h + pad);
    }
    function hudCapsuleWatchdogTick() {
      try {
        const win = dynamicIslandWindow;
        if (!win || win.isDestroyed() || !app.isReady()) return;
        const cfg = _hudWatchCfg();
        if (!cfg.enabled || !cfg.capsule) return;
        let ignore = false;
        try { ignore = win.isIgnoreMouseEvents(); } catch (e) { return; }
        const cur = screen.getCursorScreenPoint();
        if (!win.webContents.isDestroyed()) {
          const gts = Date.now() - _hudWatch.geomTs;
          if (!_hudWatch.geom ? gts > 2500 : gts > 8000) _hudGeomProbe(win); // 无几何勤探，有几何 8s 保鲜
        }
        const g = (Date.now() - _hudWatch.geomTs < 15000) ? _hudWatch.geom : null;
        if (!ignore) {
          if (_hudWatch.releasedBy !== 'watchdog') return; // 别人解除的穿透不抢管
          const b = win.getBounds();
          let inZone;
          if (g) { // S286：角落大区按页面视口坐标算（面板 320 宽 / 62vh+40 高），候选映射裁决
            const iw = g.inner[0], ih = g.inner[1];
            const W = Math.min(360, iw), H = Math.round(ih * 0.66) + 40;
            const p = g.pos || cfg.position;
            const zl = (p === 'n' || p === 's') ? iw / 2 - W / 2 : (p === 'nw' || p === 'sw') ? 0 : iw - W;
            const zt = (p === 'nw' || p === 'n' || p === 'ne') ? 0 : ih - H;
            inZone = _hudCssHit({ l: zl, t: zt, w: W, h: H }, _hudCssPoints(cur, b, g), 8);
          } else {
            inZone = _rectHas(_hudZone(b, cfg.position), cur);
          }
          if (inZone) return; // 角落大区=用户可能正在用面板
          const now = Date.now();
          if (now - _hudWatch.probeTs > 400) {
            _hudWatch.probeTs = now;
            win.webContents.executeJavaScript('!!window.__sapHudHoldMouse')
              .then((hold) => { _hudWatch.probeHold = !!hold; })
              .catch(() => { _hudWatch.probeHold = false; });
          }
          if (!_hudWatch.probeHold) {
            try {
              win.setIgnoreMouseEvents(true, { forward: true });
              _hudWatch.releasedBy = null;
              console.log('[HudWatch] 光标离开角落且页面无持握 → 恢复穿透');
            } catch (e) {}
          }
          return;
        }
        const b = win.getBounds();
        let hit;
        if (g && g.rect) {
          hit = _hudCssHit(g.rect, _hudCssPoints(cur, b, g), 12); // 实测 rect±12 CSS px
        } else {
          hit = _rectHas(_hudHotspot(win.getBounds(), cfg.position), cur); // 页面几何不可用=退回 CSS 契约常量
        }
        if (hit) {
          try {
            win.setIgnoreMouseEvents(false);
            _hudWatch.releasedBy = 'watchdog';
            console.log('[HudWatch] 胶囊热点命中 → 解除穿透 (' + cur.x + ',' + cur.y + ')' + (g ? ' [geom]' : ' [css]'));
          } catch (e) {}
        }
      } catch (e) {}
    }

    // === S139(R6)：灵动岛窗口 (全屏覆盖层)，上游终态；webSecurity:false 已剥离（S137 cookie 教训） ===
    let islandOpening = false;
    ipcMain.handle('open-island-window', async () => {
      if (islandOpening) return true;  // S170：loadURL 期间防重入（预览连点曾造出泄漏窗口群）
      islandOpening = true;
      try {
        if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
          dynamicIslandWindow.close();
          dynamicIslandWindow = null;
        }

        const primaryDisplay = screen.getPrimaryDisplay();
        const { x, y, width: screenW, height: screenH } = primaryDisplay.bounds;
        const isWindows = process.platform === 'win32';
        const isLinux = process.platform === 'linux';
        const windowType = isWindows ? 'toolbar' : 'panel';

        const win = dynamicIslandWindow = new BrowserWindow({
          width: screenW,
          height: screenH,
          x: x,
          y: y,
          frame: false,
          transparent: true,
          alwaysOnTop: true,
          skipTaskbar: true,
          hasShadow: false,
          resizable: false,
          backgroundColor: '#00000000',
          type: windowType,
          webPreferences: {
            contextIsolation: true,
            nodeIntegration: false,
            sandbox: false,
            devTools: isDev,
            preload: path.join(__dirname, 'static/js/preload.js')
          }
        });

        remoteMain.enable(win.webContents);

        win.webContents.on('render-process-gone', (event, details) => {
          console.error('[Island] Render process gone:', details.reason, details.exitCode);
          if (dynamicIslandWindow === win) {
            dynamicIslandWindow = null;
            if (!win.isDestroyed()) win.close();
          }
        });

        win.on('unresponsive', () => {
          console.warn('[Island] Renderer unresponsive, restoring mouse forwarding');
          if (!win.isDestroyed()) {
            if (isLinux) {
              win.setIgnoreMouseEvents(true);
            } else {
              win.setIgnoreMouseEvents(true, { forward: true });
            }
          }
        });

        // S285：岛窗 console 转发到终端——岛窗生产构建无 devtools，[HudHold]/[HudRev] 等
        // 前端诊断日志全靠这条路可见（debug 级不转，防爆量）
        win.webContents.on('console-message', (a, b, c) => {
          try {
            const modern = !!(a && typeof a === 'object' && typeof a.message === 'string');
            const lvl = modern ? a.level : b;
            if (lvl === 'debug' || lvl === 'verbose') return;
            console.log('[Island:' + lvl + '] ' + (modern ? a.message : c));
          } catch (e) {}
        });

        if (isLinux) {
          win.setIgnoreMouseEvents(true);
        } else {
          win.setIgnoreMouseEvents(true, { forward: true });
        }

        await win.loadURL(`http://${HOST}:${PORT}/island.html`);

        // S170：岛页就绪后推送已持久化的 HUD 配置（ipc 主通道，localStorage 仅兜底）
        try {
          const savedCfg = fs.readFileSync(path.join(app.getPath('userData'), 'hud_cfg.json'), 'utf8');
          win.webContents.send('hud-cfg', JSON.parse(savedCfg));
        } catch (e) {}

        // S166：游戏 HUD——screen-saver 层压过无边框全屏游戏 + 30s 轻重申（防焦点抢层）
        win.setAlwaysOnTop(true, 'screen-saver', 1);
        try { win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true }); } catch (e) {}
        const _islandReassert = setInterval(() => {
          if (dynamicIslandWindow === win && !win.isDestroyed()) {
            win.setAlwaysOnTop(true, 'screen-saver', 1);
          } else {
            clearInterval(_islandReassert);
          }
        }, 30000);

        // S285：胶囊看门狗（全进程单例；tick 内部对岛窗存活/开关态自守卫）
        if (!_hudWatch.timer) _hudWatch.timer = setInterval(hudCapsuleWatchdogTick, 120);

        // S166：Alt+Shift+H 全局切换胶囊模式（无焦点可用；独占全屏的 raw input 抓取下可能失效，属平台限制）
        try {
          globalShortcut.unregister('Alt+Shift+H');
          globalShortcut.register('Alt+Shift+H', () => {
            if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
              dynamicIslandWindow.webContents.send('hud-toggle-capsule');
            }
          });
        } catch (e) { console.warn('[Island] HUD 快捷键注册失败:', e); }

        win.on('closed', () => {
          clearInterval(_islandReassert);
          // S170 身份守卫：旧窗迟到的 closed 不得清空新窗引用/注销新窗快捷键（曾致岛失控群）
          if (dynamicIslandWindow !== win) return;
          dynamicIslandWindow = null;
          try { globalShortcut.unregister('Alt+Shift+H'); } catch (e) {}
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send('island-window-closed');
          }
        });

        // S170：岛为 click-through 覆盖层，创建即抢焦点无意义——把焦点还给主窗口
        if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isMinimized()) {
          mainWindow.focus();
        }

        return true;
      } finally {
        islandOpening = false;
      }
    });

    ipcMain.handle('close-island-window', async () => {
      if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
        dynamicIslandWindow.close();
        dynamicIslandWindow = null;
      }
      return true;
    });

    ipcMain.handle('get-island-window-state', async () => {
      return !!(dynamicIslandWindow && !dynamicIslandWindow.isDestroyed());
    });

    // S167：设置卡「预览 HUD」——岛存活即发，页面未加载完则 did-finish-load 兜底补发一次
    ipcMain.handle('show-hud-demo', async () => {
      if (!dynamicIslandWindow || dynamicIslandWindow.isDestroyed()) return false;
      const send = () => {
        if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
          dynamicIslandWindow.webContents.send('hud-demo');
        }
      };
      if (dynamicIslandWindow.webContents.isLoading()) {
        dynamicIslandWindow.webContents.once('did-finish-load', send);
      } else {
        send();
      }
      return true;
    });

    // S170：HUD 配置主进程通道——持久化 + 转发岛窗（storage 事件跨窗不可靠，localStorage 仅兜底）
    ipcMain.handle('hud-cfg-publish', async (event, cfg) => {
      try { fs.writeFileSync(path.join(app.getPath('userData'), 'hud_cfg.json'), JSON.stringify(cfg || {}), 'utf8'); } catch (e) {}
      if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
        dynamicIslandWindow.webContents.send('hud-cfg', cfg);
      }
      return true;
    });
    ipcMain.handle('hud-cfg-get', async () => {
      try { return JSON.parse(fs.readFileSync(path.join(app.getPath('userData'), 'hud_cfg.json'), 'utf8')); } catch (e) { return null; }
    });

    // S139(R6)：剪切板 IPC（island-app 消费，上游终态逐字）
    ipcMain.handle('clipboard-read', async () => {
      try {
        return clipboard.readText() || '';
      } catch (e) { return ''; }
    });
    ipcMain.handle('clipboard-write', async (event, text) => {
      try {
        clipboard.writeText(String(text || ''));
        return { success: true };
      } catch (e) { return { success: false, error: e.message }; }
    });
    ipcMain.handle('clipboard-read-image', async () => {
      try {
        const img = clipboard.readImage();
        if (img.isEmpty()) return null;
        return img.toDataURL();
      } catch (e) { return null; }
    });
    ipcMain.handle('clipboard-read-file-paths', async () => {
      try {
        let paths = clipboard.readFilePaths() || [];
        if (!paths.length) {
          const fileUrl = clipboard.read('public.file-url');
          if (fileUrl) {
            const url = require('url');
            const fp = url.fileURLToPath(fileUrl.trim());
            if (fp && fs.existsSync(fp)) paths = [fp];
          }
        }
        return paths;
      } catch (e) { return []; }
    });

    // 👈 桌面截图
    ipcMain.handle('capture-desktop', async () => {
      const sources = await desktopCapturer.getSources({
        types: ['screen'],
        thumbnailSize: { width: 1920, height: 1080 } // 可按需改
      })
      if (!sources.length) throw new Error('无法获取屏幕源')
      const pngBuffer = sources[0].thumbnail.toPNG() // 返回原生 Buffer
      return pngBuffer // 给渲染进程
    })

    ipcMain.handle('crop-desktop', async (e, { rect }) => {
      const png = await cropDesktop(rect)          // 不管是 sharp 还是 nativeImage
      return png.buffer.slice(png.byteOffset, png.byteOffset + png.byteLength)
    })

    ipcMain.handle('show-screenshot-overlay', async (_, { hideWindow = true } = {}) => {
      // 1. 根据 hideWindow 参数决定是否隐藏主窗口
      if (hideWindow) {
        if (mainWindow && !mainWindow.isDestroyed()) mainWindow.hide()
      }

      // 2. 创建全屏无框透明窗口
      const { width, height } = screen.getPrimaryDisplay().bounds
      shotOverlay = new BrowserWindow({
        x: 0, y: 0, width, height,
        frame: false, 
        transparent: true, 
        alwaysOnTop: true,
        skipTaskbar: true, 
        resizable: false, 
        movable: false,
        enableLargerThanScreen: true,
        webPreferences: {
          contextIsolation: true,
          preload: path.join(__dirname, 'static/js/shotPreload.js')
        }
      })
      
      shotOverlay.setIgnoreMouseEvents(false)
      shotOverlay.loadFile(path.join(__dirname, 'static/shotOverlay.html'))
      shotOverlay.webContents.on('did-finish-load', () => {
        shotOverlay.webContents.send('set-shot-language', currentLanguage)
      })

      shotOverlay.setVisibleOnAllWorkspaces(true)

      return new Promise((resolve) => {
        ipcMain.once('screenshot-selected', (e, rect) => {
          shotOverlay.close()
          shotOverlay = null
          resolve(rect)
        })
      })
    })

    ipcMain.handle('cancel-screenshot-overlay', () => {
      if (shotOverlay && !shotOverlay.isDestroyed()) {
        shotOverlay.close()
        shotOverlay = null
      }
    })


    // 添加IPC处理器
    ipcMain.handle('set-ignore-mouse-events', (event, ignore, options) => {
        const win = BrowserWindow.fromWebContents(event.sender);
        win.setIgnoreMouseEvents(ignore, options);
    });
    // S282：HUD 胶囊持握兜底——渲染层以 OS 光标真相对照自身命中区（穿透态下合成事件可能整体失灵）
    ipcMain.handle('get-cursor-screen-point', () => {
        try { return screen.getCursorScreenPoint(); } catch (e) { return null; }
    });
    // S285：胶囊诊断——主窗一键取岛窗 HUD 状态快照；旧缓存页无 __hudDiag 时返回 HUD_REV_ABSENT
    ipcMain.handle('hud-diag', async () => {
      const win = dynamicIslandWindow;
      if (!win || win.isDestroyed()) return { ok: false, reason: 'island_window_absent' };
      try {
        const diag = await Promise.race([
          win.webContents.executeJavaScript('(window.__hudDiag ? window.__hudDiag() : "HUD_REV_ABSENT")'),
          new Promise((_, rej) => setTimeout(() => rej(new Error('diag_timeout')), 1500)),
        ]);
        return { ok: true, diag, watchdog: { releasedBy: _hudWatch.releasedBy } };
      } catch (e) { return { ok: false, reason: String((e && e.message) || e) }; }
    });
    ipcMain.handle('dialog:openDirectory', async () => {
      const { dialog } = require('electron');
      const result = await dialog.showOpenDialog({
        properties: ['openDirectory']
      });
      return result;
    });
    // 添加新的IPC处理器
    ipcMain.handle('get-ignore-mouse-status', (event) => {
        const win = BrowserWindow.fromWebContents(event.sender);
        return win.isIgnoreMouseEvents();
    });
    // S384：无边框悬浮窗自关闭通道——Electron 39 起 renderer 的 window.close()
    // 对非 window.open 开窗静默无效（桌宠×成死键的病根）；主窗不在授权面
    ipcMain.handle('close-current-window', (event) => {
      const win = BrowserWindow.fromWebContents(event.sender);
      if (win && win !== mainWindow && !win.isDestroyed()) win.close();
      return true;
    });
    ipcMain.handle('stop-vrm-window', (_, windowId) => {
      if (windowId !== undefined) {
        const win = vrmWindows.find(w => w.id === windowId);
        if (win && !win.isDestroyed()) {
          win.close();
        }
        vrmWindows = vrmWindows.filter(w => w.id !== windowId);
      } else {
        // 关闭所有窗口
        vrmWindows.forEach(win => {
          if (!win.isDestroyed()) {
            win.close();
          }
        });
        vrmWindows = [];
      }
    });
    // 统一处理下载
    ipcMain.handle('download-file', async (event, payload) => {

      const { url, filename } = payload;   // 这里再解构即可
      const dlItem = await download(mainWindow, url, {
        filename,
        saveAs: true,
        openFolderWhenDone: true
      });
      return { success: true, savePath: dlItem.getSavePath() };
    });
    // 检查更新IPC
    ipcMain.handle('check-for-updates', async () => {
      if (isDev) {
        console.log('Auto updates are disabled in development mode.')
        return { updateAvailable: false }
      }
      try {
        const result = await autoUpdater.checkForUpdates()
        // 只返回必要的可序列化数据
        return {
          updateAvailable: updateAvailable,
          updateInfo: result ? {
            version: result.updateInfo.version,
            releaseDate: result.updateInfo.releaseDate
          } : null
        }
      } catch (error) {
        console.error('检查更新出错:', error)
        return { 
          updateAvailable: false, 
          error: error.message 
        }
      }
    })

    // 下载更新IPC
    ipcMain.handle('download-update', () => {
      if (updateAvailable) {
        return autoUpdater.downloadUpdate()
      }
    })

    // 安装更新IPC
    ipcMain.handle('quit-and-install', () => {
      setTimeout(() => autoUpdater.quitAndInstall(), 500);
    });
            
    // 加载主页面
    await mainWindow.loadURL(`http://${HOST}:${PORT}`)
    ipcMain.on('set-language', (_, lang) => {
      if (lang === 'auto') {
        // 获取系统设置，默认是'en-US'，如果系统语言是中文，则设置为'zh-CN'
        const systemLang = app.getLocale().split('-')[0];
        lang = systemLang === 'zh' ? 'zh-CN' : 'en-US';
      }
      currentLanguage = lang;
      updateTrayMenu();
      updatecontextMenu();
      // S139(R6)：语言切换转发灵动岛（上游终态）
      if (dynamicIslandWindow && !dynamicIslandWindow.isDestroyed()) {
        dynamicIslandWindow.webContents.send('language-changed');
      }
    });
    // 创建系统托盘
    createTray();
    updatecontextMenu();
    // ★ 下面这段就是你要放的「主进程 IPC + 默认配置」
    ipcMain.handle('set-vmc-config', async (_, cfg) => {
      if (cfg.receive.enable) {
        if (!vmcReceiverActive || cfg.receive.port !== global.vmcCfg?.receive.port) {
          if (vmcReceiverActive) stopVMCReceiver();
          startVMCReceiver(cfg);
        }
      } else {
        stopVMCReceiver();
      }
      global.vmcCfg = cfg;
      BrowserWindow.getAllWindows().forEach(w => {
        if (!w.isDestroyed()) w.webContents.send('vmc-config-changed', cfg);
      });
      return { success: true };
    });

    ipcMain.handle('send-vmc-frame', (event, frameData) => {
      if (!global.vmcCfg?.send.enable) return;

      const { host, port } = global.vmcCfg.send;
      const { bones, blends } = frameData;
      const packets = [];

      // 1. 发送 Root (保持之前修正后的归零逻辑)
      packets.push({
        address: '/VMC/Ext/Root/Pos',
        args: [
          { type: 's', value: 'root' },
          { type: 'f', value: 0 }, { type: 'f', value: 0 }, { type: 'f', value: 0 },
          { type: 'f', value: 0 }, { type: 'f', value: 0 }, { type: 'f', value: 0 }, { type: 'f', value: 1 }
        ]
      });

      // 2. 发送骨骼 (★ 核心修复在这里)
      bones.forEach(b => {
        if (b.name === 'root') return;

        // ★ Warudo 强制要求 PascalCase (大驼峰)
        // Three.js 是 "hips", Warudo 要 "Hips"
        // Three.js 是 "leftUpperArm", Warudo 要 "LeftUpperArm"
        const vmcName = b.name.charAt(0).toUpperCase() + b.name.slice(1);

        packets.push({
          address: '/VMC/Ext/Bone/Pos',
          args: [
            { type: 's', value: vmcName },  // <--- 这里用转换后的大写名字
            { type: 'f', value: b.pos.x },
            { type: 'f', value: b.pos.y },
            { type: 'f', value: b.pos.z },
            { type: 'f', value: b.rot.x },
            { type: 'f', value: b.rot.y },
            { type: 'f', value: b.rot.z },
            { type: 'f', value: b.rot.w }
          ]
        });
      });

      // 3. 发送表情 (BlendShape 名字通常也需要对应)
      blends.forEach(blend => {
        // 表情名字我们在 vrm.js 里已经通过映射表转过了(Joy, A, I...), 这里直接用
        packets.push({
          address: '/VMC/Ext/Blend/Val',
          args: [
            { type: 's', value: blend.name },
            { type: 'f', value: blend.weight }
          ]
        });
      });

      // 4. Apply
      if (blends.length > 0) {
        packets.push({ address: '/VMC/Ext/Blend/Apply', args: [] });
      }

      // 5. OK (Warudo 必须)
      packets.push({ 
        address: '/VMC/Ext/OK', 
        args: [{ type: 'i', value: 1 }] 
      });

      // ... 发送逻辑保持不变 ...
      try {
        const bundleBuffer = osc.writePacket({
          timeTag: osc.timeTag(0),
          packets: packets
        });
        vmcSendSocket.send(bundleBuffer, port, host, (err) => {
            if (err) console.error(err);
        });
      } catch (e) { console.error(e); }
    });

    // 窗口控制事件
    ipcMain.handle('window-action', (_, action) => {
      switch (action) {
        case 'show':
          mainWindow.show()
          break
        case 'hide':
          mainWindow.hide()
          break
        case 'minimize':
          mainWindow.minimize()
          break
        case 'maximize':
          mainWindow.isMaximized() ? mainWindow.unmaximize() : mainWindow.maximize()
          break
        case 'close':
          mainWindow.close()
          break
      }
    })
    ipcMain.handle('toggle-window-size', async (event, { width, height }) => {
      const win = BrowserWindow.fromWebContents(event.sender);

      if (win.isMaximized()) {
        // 1. 开始还原
        win.unmaximize();

        if (isMac){
          // 2. 等到连续 50 ms 内尺寸不再变化，才算“真正还原完成”
          let last = win.getNormalBounds();
          for (let i = 0; i < 10; i++) {          // 最多 500 ms
            await new Promise(r => setTimeout(r, 50));
            const curr = win.getNormalBounds();
            if (curr.width === last.width && curr.height === last.height) break;
            last = curr;
          }
        }else {
          // 2. 等窗口“彻底”变成普通状态
          for (let i = 0; i < 20; i++) {          // 最多 1 s
            await new Promise(r => setTimeout(r, 50));
            if (!win.isMaximized()) break;        // 真正退出后即可跳出
          }
        }


        // 3. 现在再改助手尺寸，系统不会再覆盖
        win.setSize(width, height, true);
      } else {
        if (isMac) {
            win.maximize();
        }else{
            win.setSize(width, height, true);
        }
      }
    });

    ipcMain.handle('set-always-on-top', (e, flag) => {
      const win = BrowserWindow.fromWebContents(e.sender);
      win.setAlwaysOnTop(flag, 'screen-saver');
    });
    // 窗口状态同步
    mainWindow.on('maximize', () => {
      mainWindow.webContents.send('window-state', 'maximized')
    })
    mainWindow.on('unmaximize', () => {
      mainWindow.webContents.send('window-state', 'normal')
    })
    
    // 窗口关闭事件处理 - 最小化到托盘而不是退出
    mainWindow.on('close', (event) => {
      if (!app.isQuitting) {
        event.preventDefault()
        mainWindow.hide()
        return false
      }
      return true
    })
    mainWindow.on('resize', () => {
      const size = mainWindow.getSize();
      mainWindow.webContents.send('window-resized', size);
    });
    // S95/S98: 挂起诊断探针 + 冻结自动 CPU 采样（与 createWindow 路径一致）
    attachFreezeProbe(mainWindow)

    // ★ 新增：增强型复制函数（同时支持粘贴为图片和粘贴为文件）
    function copyImageToClipboardWithFile(image) {
      try {
        // 1. 保存图片到临时目录
        const tempDir = os.tmpdir();
        // 生成带时间戳的文件名，避免冲突
        const fileName = `image_${Date.now()}.png`;
        const filePath = path.join(tempDir, fileName);
        
        // 将 nativeImage 转换为 buffer 并写入磁盘
        const buffer = image.toPNG();
        fs.writeFileSync(filePath, buffer);

        // 2. 准备剪贴板数据对象
        const clipboardData = {
          image: image, // 写入位图数据 (用于粘贴到聊天框/PS)
        };

        // 3. 根据系统添加文件路径数据 (用于粘贴到文件夹)
        if (process.platform === 'win32') {
          // --- Windows (CF_HDROP) ---
          // 构造 DROPFILES 结构体
          // 结构: offset(4) + pt(8) + fNC(4) + fWide(4) + path(UTF16) + double-null
          const pathBuffer = Buffer.from(filePath, 'ucs2');
          const dropFiles = Buffer.alloc(20 + pathBuffer.length + 4);
          
          dropFiles.writeUInt32LE(20, 0); // pFiles (offset)
          dropFiles.writeUInt32LE(1, 16); // fWide (Unicode flag)
          pathBuffer.copy(dropFiles, 20); // 写入路径
          dropFiles.writeUInt32LE(0, 20 + pathBuffer.length); // 结尾的双 null

          clipboardData['CF_HDROP'] = dropFiles;
          
        } else if (process.platform === 'darwin') {
          // --- macOS (NSFilenamesPboardType) ---
          // 写入 Property List XML
          const plist = `
            <?xml version="1.0" encoding="UTF-8"?>
            <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
            <plist version="1.0">
              <array>
                <string>${filePath}</string>
              </array>
            </plist>
          `;
          clipboardData['NSFilenamesPboardType'] = plist;
        }
        // Linux 通常支持 text/uri-list，这里暂从略，如有需要可补充

        // 4. 一次性写入所有格式
        clipboard.write(clipboardData);
        
        console.log(`已复制图片及文件路径: ${filePath}`);

      } catch (err) {
        console.error('增强复制失败，回退到普通复制:', err);
        // 如果出错，至少尝试写入纯图片
        clipboard.writeImage(image);
      }
    }

    // 修改 show-context-menu 的 IPC 处理

    ipcMain.handle('show-context-menu', async (event, { menuType, data }) => {
      let menuTemplate = [];
      const win = BrowserWindow.fromWebContents(event.sender);
      
      // 直接使用 locales[currentLanguage]
      const lang = locales[currentLanguage]; 

      // --- A. 图片菜单 ---
      if (menuType === 'image') {
        menuTemplate = [
          {
            label: lang.openNewTab,
            click: () => {
              win.webContents.send('create-tab', data.src);
            }
          },
          { type: 'separator' },
          {
            label: lang.copyImageLink,
            click: () => clipboard.writeText(data.src)
          },
          {
            label: lang.copyImage,
            click: async () => {
              try {
                if (data.src.startsWith('data:')) {
                  const image = nativeImage.createFromDataURL(data.src);
                  clipboard.writeImage(image);
                } else if (data.src.startsWith('http')) {
                  const response = await fetch(data.src);
                  const blob = await response.blob();
                  const buffer = await blob.arrayBuffer();
                  const image = nativeImage.createFromBuffer(Buffer.from(buffer));
                  clipboard.writeImage(image);
                } else {
                  const image = nativeImage.createFromPath(data.src);
                  clipboard.writeImage(image);
                }
              } catch (error) {
                console.error('复制图片失败:', error);
              }
            }
          },
          {
            label: lang.saveImageAs,
            click: async () => {
              try {
                let buffer = null;
                let defaultExtension = 'png';

                if (data.src.startsWith('data:')) {
                  const image = nativeImage.createFromDataURL(data.src);
                  buffer = image.toPNG();
                } else if (data.src.startsWith('http')) {
                  const response = await fetch(data.src);
                  const blob = await response.blob();
                  buffer = Buffer.from(await blob.arrayBuffer());
                  const lowerSrc = data.src.toLowerCase();
                  if (lowerSrc.endsWith('.jpg') || lowerSrc.endsWith('.jpeg')) defaultExtension = 'jpg';
                  else if (lowerSrc.endsWith('.gif')) defaultExtension = 'gif';
                  else if (lowerSrc.endsWith('.webp')) defaultExtension = 'webp';
                } else {
                  buffer = fs.readFileSync(data.src);
                  defaultExtension = path.extname(data.src).replace('.', '') || 'png';
                }

                const { filePath } = await dialog.showSaveDialog(win, {
                  title: lang.saveImageAs,
                  defaultPath: `image_${Date.now()}.${defaultExtension}`,
                  filters: [
                    { name: 'Images', extensions: ['png', 'jpg', 'jpeg', 'gif', 'webp'] },
                    { name: 'All Files', extensions: ['*'] }
                  ]
                });

                if (filePath) {
                  fs.writeFileSync(filePath, buffer);
                }
              } catch (error) {
                console.error('图片另存为失败:', error);
                dialog.showErrorBox('保存失败', '无法保存该图片: ' + error.message);
              }
            }
          }
        ];
      } 
      // --- B. 链接菜单 ---
      else if (menuType === 'link') {
        menuTemplate = [
          {
            label: lang.openNewTab,
            click: () => {
              win.webContents.send('create-tab', data.url);
            }
          },
          { type: 'separator' },
          {
            label: lang.copyLink,
            click: () => clipboard.writeText(data.url)
          },
          {
            label: lang.copyLinkText,
            click: () => clipboard.writeText(data.text || '')
          }
        ];
      }
      // --- C. 纯文本/选区菜单 ---
      else if (menuType === 'text') {
        menuTemplate = [
          { label: lang.copy, role: 'copy' },
          { 
            label: `Search "${data.text.length > 15 ? data.text.slice(0, 15) + '...' : data.text}"`,
            click: () => {
               win.webContents.send('trigger-search', `Search "${data.text}"`);
            } 
          },
          { type: 'separator' },
          { label: lang.selectAll, role: 'selectAll' }
        ];
      }
      // --- D. 标签条右键菜单（S240：动作回 renderer 执行，主进程只画菜单）---
      else if (menuType === 'browser-tab') {
        const act = (action) => () => win.webContents.send('browser-tab-action', { action, tabId: data.tabId });
        const hasUrl = !!data.url;
        menuTemplate = [
          { label: lang.tabReload, click: act('reload') },
          { label: lang.tabCopyUrl, enabled: hasUrl, click: act('copyUrl') },
          { label: lang.tabDuplicate, enabled: hasUrl, click: act('duplicate') },
          { label: lang.tabDevtools, enabled: hasUrl, click: act('devtools') },
          { type: 'separator' },
          { label: lang.tabClose, click: act('close') },
          { label: lang.tabCloseOthers, click: act('closeOthers') },
          { label: lang.tabCloseLeft, click: act('closeLeft') },
          { label: lang.tabCloseRight, click: act('closeRight') },
          { label: lang.tabCloseAll, click: act('closeAll') }
        ];
      }
      // --- E. 会话列表右键菜单（S240：复用既有对话操作方法）---
      else if (menuType === 'conversation') {
        const actConv = (action, extra) => () => win.webContents.send('conversation-action',
          Object.assign({ action, convId: data.convId }, extra || {}));
        menuTemplate = [
          { label: lang.convRename, click: actConv('rename') },
        ];
        const groups = Array.isArray(data.groups) ? data.groups : [];
        if (groups.length) {
          menuTemplate.push({
            label: lang.convMoveToGroup,
            submenu: groups.map(g => ({ label: String(g.name || g.id), click: actConv('move', { groupId: g.id }) }))
          });
        }
        menuTemplate.push({ type: 'separator' });
        menuTemplate.push({ label: lang.convDelete, click: actConv('delete') });
      }
      // --- F. 默认/空白处菜单 ---
      else {
        menuTemplate = [
          { label: lang.cut, role: 'cut' },
          { label: lang.copy, role: 'copy' },
          { label: lang.paste, role: 'paste' },
          { type: 'separator' },
          { label: lang.selectAll, role: 'selectAll' }
        ];
      }

      // --- E. 开发模式下添加检查元素 ---
      if (isDev) {
        menuTemplate.push({ type: 'separator' });
        menuTemplate.push({
          label: lang.inspect,
          click: () => {
            win.webContents.openDevTools({ mode: 'detach' });
          }
        });
      }

      menu = Menu.buildFromTemplate(menuTemplate);
      menu.popup({ window: win });
    });

    // 监听关闭事件
    ipcMain.handle('request-stop-qqbot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopQQBotHandler && window.stopQQBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-feishubot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopFeishuBotHandler && window.stopFeishuBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-wechatbot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopWechatBotHandler && window.stopWechatBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-wecombot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopWeComBotHandler && window.stopWeComBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-dingtalk', async (event) => {
      const win = BrowserWindow.getAllWindows()[0];
      if (win && !win.isDestroyed()) {
        // 执行渲染进程(Vue)中挂载的清理方法
        await win.webContents.executeJavaScript(`
          window.stopDingtalkBotHandler && window.stopDingtalkBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-telegrambot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopTelegramBotHandler && window.stopTelegramBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-discordbot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
      if (win && !win.isDestroyed()) {
        // 通过webContents执行渲染进程方法
        await win.webContents.executeJavaScript(`
          window.stopDiscordBotHandler && window.stopDiscordBotHandler()
        `);
      }
    });
    ipcMain.handle('request-stop-slackbot', async (event) => {
      const win = BrowserWindow.getAllWindows()[0];
      if (win && !win.isDestroyed()) {
        await win.webContents.executeJavaScript(`
          window.stopSlackBotHandler && window.stopSlackBotHandler()
        `);
      }
    });
    ipcMain.handle('exec-command', (event, command) => {
      return new Promise((resolve, reject) => {
        exec(command, (error, stdout, stderr) => {
          if (error) reject(error);
          else resolve(stdout);
        });
      });
    });
    // 其他IPC处理...
    ipcMain.on('open-external', (event, url) => {
      shell.openExternal(url)
        .then(() => console.log(`Opened ${url} in the default browser.`))
        .catch(err => console.error(`Error opening ${url}:`, err))
    })
    ipcMain.handle('readFile', async (_, path) => {
      return fs.promises.readFile(path);
    });
    // 文件对话框处理器
    ipcMain.handle('open-file-dialog', async (options) => {
      const allAllowed = [...ALLOWED_EXTENSIONS, ...ALLOWED_IMAGE_EXTENSIONS, ...ALLOWED_VIDEO_EXTENSIONS];
      const result = await dialog.showOpenDialog({
        properties: ['openFile', 'multiSelections'],
        filters: [
          { name: locales[currentLanguage].supportedFiles, extensions: allAllowed },
          { name: locales[currentLanguage].allFiles, extensions: ['*'] }
        ]
      })
      return result
    })
    ipcMain.handle('open-image-dialog', async () => {
      const result = await dialog.showOpenDialog({
        properties: ['openFile'],
        filters: [
          { name: locales[currentLanguage].supportedimages, extensions: ALLOWED_IMAGE_EXTENSIONS },
          { name: locales[currentLanguage].allFiles, extensions: ['*'] }
        ]
      })
      // 返回包含文件名和路径的对象数组
      return result
    });
    ipcMain.handle('check-path-exists', (_, path) => {
      return fs.existsSync(path)
    })

  } catch (err) {
    console.error('启动失败:', err)
    if (loadingWindow && !loadingWindow.isDestroyed()) {
      loadingWindow.close()
    }
    dialog.showErrorBox('启动失败', `服务启动失败: ${err.message}`)
    app.quit()
  }


  let currentGlobalKey = null;

  ipcMain.handle('unregister-global-shortcut', () => {
    if (currentGlobalKey) {
      globalShortcut.unregister(currentGlobalKey);
      currentGlobalKey = null;
    }
    return true;
  });

  ipcMain.handle('register-global-shortcut', (event, key) => {
    // 如果之前有注册过的，先注销
    if (currentGlobalKey) {
      globalShortcut.unregister(currentGlobalKey);
    }
    try {
      // 注册新的快捷键
      const success = globalShortcut.register(key, () => {
        // 当全局快捷键被按下时，通知主窗口前端
        BrowserWindow.getAllWindows().forEach(w => {
          if (!w.isDestroyed()) w.webContents.send('global-shortcut-triggered');
        });
      });
      
      if (success) {
        currentGlobalKey = key;
        console.log(`[ASR] 全局快捷键 ${key} 注册成功`);
        return true;
      } else {
        console.warn(`[ASR] 全局快捷键 ${key} 注册失败，可能被系统或其他软件占用`);
        return false;
      }
    } catch (e) {
      console.error('[ASR] 全局快捷键异常:', e);
      return false;
    }
  });
// ================= [新增：工作区文件树后台逻辑] =================
    // 1. 读取目录内容 (懒加载)
    ipcMain.handle('read-directory', async (event, dirPath) => {
      try {
        if (!fs.existsSync(dirPath)) {
          return { success: false, error: 'Directory does not exist' };
        }
        const items = await fs.promises.readdir(dirPath, { withFileTypes: true });
        
        const result = items.map(item => ({
          name: item.name,
          path: path.join(dirPath, item.name),
          isDirectory: item.isDirectory()
        }));

        // 排序规则：文件夹排在前面，按字母顺序排列
        result.sort((a, b) => {
          if (a.isDirectory === b.isDirectory) {
            return a.name.localeCompare(b.name);
          }
          return a.isDirectory ? -1 : 1;
        });

        return { success: true, data: result };
      } catch (error) {
        console.error('读取目录失败:', error);
        return { success: false, error: error.message };
      }
    });

    // 2. 删除文件或文件夹 (移动到回收站以保安全)
    ipcMain.handle('delete-workspace-file', async (event, filePath) => {
      try {
        await shell.trashItem(filePath); // 移动到系统回收站，比 fs.rm 更安全
        return { success: true };
      } catch (error) {
        console.error('删除文件失败:', error);
        return { success: false, error: error.message };
      }
    });
    // ==============================================================

// ================= [新增：实时监听工作区文件变化] =================
ipcMain.handle('start-workspace-watch', (event, dirPath) => {
  console.log(`[Chokidar] 请求开始监听工作区: ${dirPath}`);
  
  if (!fs.existsSync(dirPath)) {
    console.log('[Chokidar] 目录不存在，监听失败');
    return { success: false, error: 'Directory does not exist' };
  }

  // 如果已经有监听器，先关闭
  if (workspaceWatcher) {
    workspaceWatcher.close();
  }

  workspaceWatcher = chokidar.watch(dirPath, {
    ignored: /(^|[\/\\])\..|node_modules/, 
    persistent: true,
    ignoreInitial: true, 
    awaitWriteFinish: {  
      stabilityThreshold: 100,
      pollInterval: 50
    }
  });

  // ⚠️ 关键修复：直接获取应用的主窗口，而不是依赖 event.sender，确保消息绝对能发出去
  const notifyRenderer = (action, filePath) => {
    console.log(`[Chokidar] 检测到文件变化: ${action} -> ${filePath}`);
    const win = BrowserWindow.getAllWindows()[0]; // 获取主窗口
    if (win && !win.isDestroyed()) {
      win.webContents.send('workspace-changed', { action, path: filePath });
    }
  };

  workspaceWatcher
    .on('add', path => notifyRenderer('add', path))
    .on('unlink', path => notifyRenderer('unlink', path))
    .on('addDir', path => notifyRenderer('addDir', path))
    .on('unlinkDir', path => notifyRenderer('unlinkDir', path));

  console.log('[Chokidar] 监听已成功启动');
  return { success: true };
});

ipcMain.handle('stop-workspace-watch', () => {
  if (workspaceWatcher) {
    workspaceWatcher.close();
    workspaceWatcher = null;
    console.log('[Chokidar] 监听已停止');
  }
  return { success: true };
});
// ==============================================================

})

app.on('will-quit', () => {
  globalShortcut.unregisterAll();
});

// 应用退出处理
app.on('before-quit', async (event) => {
  // 防止重复处理退出事件
  if (isQuitting) return;
  
  // 标记退出状态并阻止默认退出行为 (以便我们执行异步操作)
  isQuitting = true;
  event.preventDefault();
  
  console.log('正在准备退出应用...');

  try {
    const mainWindow = BrowserWindow.getAllWindows()[0];
    
    // 1. 停止前端的机器人 (保留你原有的逻辑)
    if (mainWindow && !mainWindow.isDestroyed()) {
      // S94：渲染进程繁忙时 executeJavaScript 会无限排队——3 秒超时直接放弃
      // 前端清理继续退出流程（退出指令不再被卡死的渲染进程劫持）
      await Promise.race([
        mainWindow.webContents.executeJavaScript(`
          if (window.stopQQBotHandler) window.stopQQBotHandler();
          if (window.stopFeishuBotHandler) window.stopFeishuBotHandler();
          if (window.stopWechatBotHandler) window.stopWechatBotHandler();
          if (window.stopDingtalkBotHandler) window.stopDingtalkBotHandler();
          if (window.stopDiscordBotHandler) window.stopDiscordBotHandler();
          if (window.stopTelegramBotHandler) window.stopTelegramBotHandler();
          if (window.stopSlackBotHandler) window.stopSlackBotHandler();
          if (window.stopWeComBotHandler) window.stopWeComBotHandler();
        `).catch(() => {}),
        new Promise(resolve => setTimeout(resolve, 3000)),
      ]);
      // 给前端一点时间清理
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    
    // 2. ★★★ 新增：通知 Python 后端优雅退出 ★★★
    // 只要 PORT 存在，就尝试发送 HTTP 请求
    if (PORT && backendProcess) {
      try {
        console.log('通知后端执行优雅关闭...');
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 2000); // 2秒超时

        await fetch(`http://${HOST}:${PORT}/sys/shutdown`, { 
          method: 'POST',
          signal: controller.signal
        });
        clearTimeout(timeoutId);

        // 给 Python 1.5 秒的时间去执行 lifespan 中的 node_mgr.stop()
        console.log('等待后端清理资源...');
        await new Promise(resolve => setTimeout(resolve, 1500));
      } catch (err) {
        console.log('后端优雅关闭请求失败或超时 (可能后端已关闭):', err.message);
      }
    }

    // 3. 最后的补刀 (保留你原有的逻辑，作为保险)
    // 如果 Python 还没死透，或者出错了，强制杀死它
    if (backendProcess) {
      console.log('执行强制进程清理...');
      if (process.platform === 'win32') {
        spawn('taskkill', ['/pid', backendProcess.pid, '/f', '/t']);
      } else {
        backendProcess.kill('SIGKILL');
      }
      backendProcess = null;
    }

  } catch (error) {
    console.error('退出时发生错误:', error);
  } finally {
    // 4. 最终退出 Electron
    app.exit(0);
  }
});


// 自动退出处理
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit()
  }
})

// 处理渲染进程崩溃
app.on('render-process-gone', (event, webContents, details) => {
  console.error('渲染进程崩溃:', JSON.stringify(details));
  if (!webContents || webContents.isDestroyed()) return;
  // 自动 reload 自愈（带防重入标记）：每次崩溃只重载一次，避免反复崩溃时死循环
  if (!webContents._crashReloaded) {
    webContents._crashReloaded = true;
    console.log('尝试自动重载渲染进程...');
    try { webContents.reload(); } catch (e) { console.error('自动重载失败:', e); }
  } else {
    dialog.showErrorBox('应用崩溃', `渲染进程异常: ${details.reason}（已尝试自动恢复，若仍白屏请重启应用）`);
  }
});

// 处理主进程未捕获异常
process.on('uncaughtException', (err) => {
  console.error('未捕获异常:', err)
  if (loadingWindow && !loadingWindow.isDestroyed()) {
    loadingWindow.close()
  }
  dialog.showErrorBox('致命错误', `未捕获异常: ${err.message}`)
  app.quit()
})

function createTray() {
  const iconPath = path.join(__dirname, 'static/source/icon_tray.png');
  if (!tray) {
    tray = new Tray(iconPath);
    tray.setToolTip('Super Agent Party NG');
    tray.on('click', () => {
    if (mainWindow) {
      if (mainWindow.isVisible()) {
        if (mainWindow.isMinimized()) mainWindow.restore();
          mainWindow.focus();
        } else {
          mainWindow.show();
        }
      }
    });
  }
  updateTrayMenu();
}
function updateTrayMenu() {
  const contextMenu = Menu.buildFromTemplate([
    {
      label: locales[currentLanguage].show,
      click: () => {
        if (mainWindow) {
          mainWindow.show()
          mainWindow.focus()
        }
      }
    },
    { type: 'separator' },
    {
      label: locales[currentLanguage].exit,
      click: () => {
        app.isQuitting = true
        app.quit()
      }
    }
  ])
  
  tray.setContextMenu(contextMenu);
}

function updatecontextMenu() {
  menu = Menu.buildFromTemplate([
    {
      label: locales[currentLanguage].cut,
      role: 'cut'
    },
    {
      label: locales[currentLanguage].copy,
      role: 'copy'
    },
    {
      label: locales[currentLanguage].paste,
      role: 'paste'
    }
  ]);
}

// === S227: 重定向护栏（guardRedirect 默认关闭；关闭时本段对所有导航零影响）===
// 仅对内置浏览器（persist:party-browser-session）的页面自发顶层跳转生效：
// agent 主动 navigate/new_page 的 URL 经 guard-authorize 临时授权放行；其余跳转
// preventDefault 挂起，回报后端，等待 agent redirect_decision(allow|block)。
global.guardRedirect = false;
const _guardAuthUrls = {};   // url -> expireTs（agent 主动导航的短时授权）
const _guardPending = {};    // webContentsId -> url（被挂起的跳转）
const _GUARD_URL_TTL = 20000;

function _guardAuthorizeUrl(url, ttl) {
  if (!url) return;
  _guardAuthUrls[url] = Date.now() + (ttl || _GUARD_URL_TTL);
}
function _guardConsume(url) {
  const exp = _guardAuthUrls[url];
  if (exp == null) return false;
  delete _guardAuthUrls[url];
  return exp >= Date.now();
}
function setupRedirectGuard() {
  let ps = null;
  try { ps = session.fromPartition('persist:party-browser-session'); } catch (_) { return; }
  app.on('web-contents-created', (event, contents) => {
    try { if (!ps || contents.session !== ps) return; } catch (_) { return; }
    const onNav = (e, url) => {
      if (!global.guardRedirect) return;                 // 关闭：完全放行
      if (!url || !/^https?:/i.test(url)) return;         // 非 http(s)（如 about/data）放行
      if (_guardConsume(url)) return;                     // agent 主动导航已授权
      try { e.preventDefault(); } catch (_) {}
      _guardPending[contents.id] = url;
      try { contents.send('redirect-held', { url }); } catch (_) {}
      try { if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send('redirect-held', { id: contents.id, url }); } catch (_) {}
    };
    try { contents.on('will-navigate', onNav); } catch (_) {}
    try { contents.on('will-redirect', onNav); } catch (_) {}  // 老版本无此事件则忽略
  });
}
setupRedirectGuard();

// app.on('web-contents-created', (e, webContents) => {
//   webContents.on('new-window', (event, url) => {
//   event.preventDefault();
//   shell.openExternal(url);
//   });
// });

app.on('web-contents-created', (event, contents) => {
  // S278：AI 浏览器 guest 的失控事件策略化处置（上传框/离页确认/JS 弹窗），全部记账回报。
  try {
    if (contents.getType && contents.getType() === 'webview') {
      contents.on('file-input', (ev) => {
        const pol = global.browserPolicy || {};
        if (pol.enabled !== false && pol.fileInput === 'block') {
          try { ev.preventDefault(); } catch (_) {}
          _policyNote(contents.id, 'fileinput', 'file picker auto-blocked (需人工上传时请用户操作或改用 fill)');
        }
      });
      contents.on('will-prevent-unload', (ev) => {
        const pol = global.browserPolicy || {};
        if (pol.enabled !== false && pol.beforeUnload) {
          try { ev.allow(); } catch (_) {}
          _policyNote(contents.id, 'unload', 'beforeunload auto-allowed (放行离页)');
        }
      });
      // CDP watch 未建立（devtools 忙等）时的兜底：只能自动关闭（confirm 视作取消）
      contents.on('javascript-dialog-opening', (ev) => {
        const pol = global.browserPolicy || {};
        if (pol.enabled === false || pol.jsDialog === 'ask') return;
        if (_sapDlgDbg.has(contents.id)) return; // CDP 主管中
        try { ev.cancel(); } catch (_) {}
        _policyNote(contents.id, 'jsdialog', 'auto-closed(fallback) ' + String(ev.type || '') + ': ' + String(ev.messageText || ev.message || '').slice(0, 80));
      });
      contents.once('destroyed', () => { _sapDlgDbg.delete(contents.id); });
      // S279：guest 进程异常看门狗。崩溃：记账 + 自动重载一次（30s 防循环，可经策略关闭）；
      // 挂起/恢复：记账（agent 可 reset_page_state reload=true 自救）。一切经 policy_report 可见。
      let _sapGoneAt = 0;
      contents.on('render-process-gone', (ev, details) => {
        const reason = String((details && details.reason) || '') + '/' + String((details && typeof details.exitCode !== 'undefined') ? details.exitCode : '?');
        _policyNote(contents.id, 'crash', 'render process gone: ' + reason);
        const pol = global.browserPolicy || {};
        if (pol.crashReload === false) return;
        const nowG = Date.now();
        if (nowG - _sapGoneAt < 30000) { _policyNote(contents.id, 'crash', 'auto-reload skipped (30s anti-loop)'); return; }
        _sapGoneAt = nowG;
        try { contents.reload(); _policyNote(contents.id, 'crash', 'auto-reload issued'); } catch (_) {}
      });
      contents.on('unresponsive', () => {
        _policyNote(contents.id, 'freeze', 'renderer unresponsive (可 reset_page_state reload=true 自救)');
      });
      contents.on('responsive', () => {
        _policyNote(contents.id, 'freeze', 'renderer responsive again');
      });
      const pol0 = global.browserPolicy || {};
      if (pol0.enabled !== false && pol0.jsDialog !== 'ask') sapEnsureDialogWatch(contents);
    }
  } catch (_) {}

  // 拦截所有新窗口请求（包括 <webview> 内部的 window.open 和 target="_blank"）
  contents.setWindowOpenHandler((details) => {
    const { url } = details;
    
    // 如果主窗口还在，就通知主窗口里的 Vue 页面去创建新标签
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send('create-tab', url);
    }
    
    // 坚决阻止 Electron 创建原生弹窗
    return { action: 'deny' };
  });

  // (保留你原有的代码：拦截侧键后退等)
  contents.on('input-event', (_ev, input) => {
    if (input.type === 'mouseDown' && (input.button === 3 || input.button === 4)) {
      contents.stopNavigation();
    }
  });
  contents.on('before-input-event', (_ev, input) => {
    const { alt, key } = input;
    if (alt && (key === 'Left' || key === 'Right')) {
      input.preventDefault = true;
    }
    // S381：webview guest 内按 F12 浏览器进程级截胡→回传宿主窗口切当前标签 DevTools。
    // 不依赖 guest preload/焦点路由，页面吞不掉；preventDefault 后 guest 页自身看不到 F12
    // （无双路重复，S380 preload 监听已撤）。宿主窗自身的 F12 走渲染层 58_shortcuts。
    if (input.type === 'keyDown' && key === 'F12' && contents.getType() === 'webview') {
      input.preventDefault = true;
      const host = contents.hostWebContents;
      if (host && !host.isDestroyed()) host.send('devtools-request');
    }
  });
});
app.commandLine.appendSwitch('disable-http-cache');

// --- [修改后的 3] 协议处理核心函数 & IPC ---

// 处理 URL 的逻辑
// main.js 里的 handleProtocolUrl 关键部分
function handleProtocolUrl(url) {
  if (!url) return;
  try {
    const urlObj = new URL(url);
    if (urlObj.hostname === 'install') {
      const type = urlObj.searchParams.get('type'); // 'mcp'
      const repo = urlObj.searchParams.get('repo');
      const mcpType = urlObj.searchParams.get('mcpType'); // 'stdio' / 'sse'
      const config = urlObj.searchParams.get('config'); // JSON 字符串

      if (repo || config) {
        const payload = { type, repo, mcpType, config };
        if (mainWindow && mainWindow.webContents && !mainWindow.webContents.isLoading()) {
          mainWindow.webContents.send('remote-install-any', payload); 
        } else {
          pendingExtensionUrl = url; 
        }
      }
    }
  } catch (e) { console.error('协议解析失败:', e); }
}

// 对应的 check-pending-install 也要改
ipcMain.handle('check-pending-install', () => {
  if (pendingExtensionUrl) {
    try {
      const urlObj = new URL(pendingExtensionUrl);
      const res = {
        type: urlObj.searchParams.get('type'),
        repo: urlObj.searchParams.get('repo'),
        config: urlObj.searchParams.get('config'),
        mcpType: urlObj.searchParams.get('mcpType') // 新增
      };
      pendingExtensionUrl = null;
      return res;
    } catch (e) { return null; }
  }
  return null;
});

// macOS 监听 (Mac 下点击链接触发这里)
app.on('open-url', (event, url) => {
  event.preventDefault();
  handleProtocolUrl(url);
});