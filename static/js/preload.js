const { contextBridge, shell, ipcRenderer, webFrame } = require('electron');
const path = require('path');
const { remote } = require('@electron/remote/main')


// 缓存最后一次 VMC 配置（默认关闭）
let vmcCfg = { receive:{enable:false,port:39539,syncExpression: false}, send:{enable:false,host:'127.0.0.1',port:39540} };

// 主进程推送最新配置
ipcRenderer.on('vmc-config-changed', (_, cfg) => { vmcCfg = cfg; });

// 与 main.js 保持一致的服务器配置
const HOST = '127.0.0.1'
const PORT = 3456
// 获取从主进程传递的配置数据
const windowConfig = {
    windowName: "default",
};
// 暴露基本的ipcRenderer给骨架屏页面使用
contextBridge.exposeInMainWorld('electron', {
  isMac: process.platform === 'darwin',
  isWindows: process.platform === 'win32',
  ipcRenderer: {
    on: (channel, func) => {
      // 只允许特定的通道
      const validChannels = ['backend-ready', 'trigger-search', 'hud-toggle-capsule', 'hud-demo', 'hud-cfg',
        // S240：右键菜单动作回传（browser-tab/conversation 原生菜单点击后执行）
        'browser-tab-action', 'conversation-action'];
      if (validChannels.includes(channel)) {
        ipcRenderer.on(channel, (event, ...args) => func(...args));
      }
    }
  },
  // 暴露服务器配置
  server: {
    host: HOST,
    port: PORT
  },
  requestStopQQBot: () => ipcRenderer.invoke('request-stop-qqbot'),
  requestStopFeishuBot : () => ipcRenderer.invoke('request-stop-feishubot'),
  requestStopWechatBot : () => ipcRenderer.invoke('request-stop-wechatbot'),
  requestStopDingtalkBot : () => ipcRenderer.invoke('request-stop-dingtalk'),
  requestStopDiscordBot : () => ipcRenderer.invoke('request-stop-discordbot'),
  requestStopTelegramBot : () => ipcRenderer.invoke('request-stop-telegrambot'),
  requestStopSlackBot : () => ipcRenderer.invoke('request-stop-slackbot'), 
  requestStopWeComBot : () => ipcRenderer.invoke('request-stop-wecombot'),
});

// 暴露安全接口
contextBridge.exposeInMainWorld('electronAPI', {
  onNewTab: (callback) => ipcRenderer.on('create-tab', (_, url) => callback(url)),
  saveScreenshotDirect: (buffer) => ipcRenderer.invoke('save-screenshot-direct', { buffer }),
  // 系统功能
  openExternal: (url) => shell.openExternal(url),
  openPath: (filePath) => shell.openPath(filePath),
  getAppPath: () => ipcRenderer.invoke('get-app-path'),
  getPath: () => remote.app.getPath('downloads'),
  // 窗口控制
  windowAction: (action) => ipcRenderer.invoke('window-action', action),
  onWindowState: (callback) => ipcRenderer.on('window-state', callback),
  setWindowSizeMemory: (flag) => ipcRenderer.invoke('set-window-size-memory', flag),

  // 文件对话框
  openFileDialog: () => ipcRenderer.invoke('open-file-dialog'),
  openImageDialog: () => ipcRenderer.invoke('open-image-dialog'),
  readFile: (filePath) => ipcRenderer.invoke('readFile', filePath),
  // 路径处理
  pathJoin: (...args) => path.join(...args),
  sendLanguage: (lang) => ipcRenderer.send('set-language', lang),
  // 全局缩放（R2-1 外观包）：webFrame 直调，抗锯齿优于 CSS zoom
  setZoomFactor: (factor) => {
    try { webFrame.setZoomFactor(Number(factor) || 1); } catch (e) { /* noop */ }
  },
  getZoomFactor: () => {
    try { return webFrame.getZoomFactor(); } catch (e) { return 1; }
  },

  // 生成完毕系统通知（R2-5，与上游同名通道；勿与页内全局 showNotification 混淆）
  showNotification: (title, body) => ipcRenderer.invoke('show-notification', title, body),

  // 环境检测
  isElectron: true,

  // 自动更新
  checkForUpdates: () => ipcRenderer.invoke('check-for-updates'),
  downloadUpdate: () => ipcRenderer.invoke('download-update'),
  quitAndInstall: () => ipcRenderer.invoke('quit-and-install'),
  onUpdateAvailable: (callback) => ipcRenderer.on('update-available', callback),
  onUpdateNotAvailable: (callback) => ipcRenderer.on('update-not-available', callback),
  onUpdateError: (callback) => ipcRenderer.on('update-error', callback),
  onDownloadProgress: (callback) => ipcRenderer.on('download-progress', callback),
  onUpdateDownloaded: (callback) => ipcRenderer.on('update-downloaded', callback),
  showContextMenu: (menuType, data) => ipcRenderer.invoke('show-context-menu', { menuType, data }),
  //保存环境变量
  setNetworkVisibility: (visible) => ipcRenderer.invoke('set-env', { key: 'networkVisible', value: visible }), 
  
  saveChromeSettings: (settings) => ipcRenderer.invoke('save-chrome-config', settings),
  getInternalCDPInfo: () => ipcRenderer.invoke('get-internal-cdp-info'),
  // S227: 重定向护栏（guardRedirect 开启时生效）——授权/查询/裁决页面自发跳转
  guardAuthorize: (payload) => ipcRenderer.invoke('guard-authorize', payload),
  guardList: () => ipcRenderer.invoke('guard-list'),
  guardDecide: (payload) => ipcRenderer.invoke('guard-decide', payload),
  setGuardFlag: (on) => ipcRenderer.invoke('set-guard-flag', on),
  // S229: 移动端模式（Android UA + 手机视口/触摸仿真），按 guest webContents id 切换
  setWebviewMobile: (payload) => ipcRenderer.invoke('set-webview-mobile', payload),
  webviewCookie: (payload) => ipcRenderer.invoke('webview-cookie', payload), // S379
  // S254: CDP 真输入事件（isTrusted wheel/click，命中测试路由=与人手等价）
  cdpInputWheel: (payload) => ipcRenderer.invoke('cdp-input-wheel', payload),
  cdpInputClick: (payload) => ipcRenderer.invoke('cdp-input-click', payload),
  emulationReset: (wcId) => ipcRenderer.invoke('webview-emulation-reset', wcId),
  setBrowserPolicy: (obj) => ipcRenderer.invoke('set-browser-policy', obj),
  browserPolicyTake: (wcId) => ipcRenderer.invoke('policy-take', wcId),
  //重启app
  restartApp: () => ipcRenderer.invoke('restart-app'),
  // S104: 渲染侧饥饿自证——心跳检测到主线程被长任务冻结时请主进程当场抓断点栈
  requestFreezeCapture: () => ipcRenderer.send('sap-freeze-capture'),
  startVRMWindow: (windowConfig) => ipcRenderer.invoke('start-vrm-window', windowConfig),
  stopVRMWindow: () => ipcRenderer.invoke('stop-vrm-window'),
  // S384：无边框窗自关闭（Electron 39 起 window.close() 对 BrowserWindow 开窗无效）
  closeCurrentWindow: () => ipcRenderer.invoke('close-current-window'),
  // S91(THA)：桌宠窗口
  startTHAWindow: (windowConfig) => ipcRenderer.invoke('start-tha-window', windowConfig),
  stopTHAWindow: () => ipcRenderer.invoke('stop-tha-window'),
  // S136(SoulX)：真人伴侣窗口
  startSoulxWindow: (windowConfig) => ipcRenderer.invoke('start-soulx-window', windowConfig),
  stopSoulxWindow: () => ipcRenderer.invoke('stop-soulx-window'),
  getServerInfo: () => ipcRenderer.invoke('get-server-info'),
  setIgnoreMouseEvents: (ignore, options) => ipcRenderer.invoke('set-ignore-mouse-events', ignore, options),
  getIgnoreMouseStatus: () => ipcRenderer.invoke('get-ignore-mouse-status'),
  getCursorScreenPoint: () => ipcRenderer.invoke('get-cursor-screen-point'),
  hudDiag: () => ipcRenderer.invoke('hud-diag'),
  downloadFile: (payload) => ipcRenderer.invoke('download-file', payload),
  // 修改：添加回调参数
  getWindowConfig: (callback) => {
      if (windowConfig.windowName !== "default") {
          // 如果配置已更新，直接返回
          callback(windowConfig);
      } else {
          // 如果配置未更新，监听更新事件
          const handler = (event) => {
              callback(event.detail);
              window.removeEventListener('window-config-updated', handler);
          };
          window.addEventListener('window-config-updated', handler);
      }
  },

  setVMCConfig: (cfg) => ipcRenderer.invoke('set-vmc-config', cfg),
  getVMCConfig: () => ipcRenderer.invoke('get-vmc-config'),
  onVMCConfigChanged: (cb) => ipcRenderer.on('vmc-config-changed', (_, cfg) => cb(cfg)),
  captureDesktop: () => ipcRenderer.invoke('capture-desktop'), // 👈 桌面截图
  toggleWindowSize: (width, height) => ipcRenderer.invoke('toggle-window-size', { width, height }),
  setAlwaysOnTop: (flag) => ipcRenderer.invoke('set-always-on-top', flag),
  showScreenshotOverlay: (hideWindow) => ipcRenderer.invoke('show-screenshot-overlay', { hideWindow }),
  cropDesktop:        (opts) => ipcRenderer.invoke('crop-desktop', opts),
  cancelScreenshotOverlay: () => ipcRenderer.invoke('cancel-screenshot-overlay'),
  openDirectoryDialog: async () => {
    return ipcRenderer.invoke('dialog:openDirectory');
  },
  execCommand: (command) => ipcRenderer.invoke('exec-command', command),
  getPlatform: () => process.platform,
  openExtensionWindow: (url, extension) => ipcRenderer.invoke('open-extension-window', { url, extension }),
  reloadExtensionWindow: (extId) => ipcRenderer.invoke('reload-extension-window', { ext_id: extId }),   // S375
  closeExtensionWindow: (extId) => ipcRenderer.invoke('close-extension-window', { ext_id: extId }),     // S375
  openMinimalWindow: () => ipcRenderer.invoke('open-minimal-window'),
  closeMinimalWindow: () => ipcRenderer.invoke('close-minimal-window'),
  getMinimalWindowState: () => ipcRenderer.invoke('get-minimal-window-state'),
  onMinimalWindowClosed: (callback) => {
    ipcRenderer.removeAllListeners('minimal-window-closed');
    ipcRenderer.on('minimal-window-closed', () => callback());
  },
  // S139(R6)：灵动岛 + 语言 + 剪切板桥（上游终态逐字）
  openIslandWindow: () => ipcRenderer.invoke('open-island-window'),
  closeIslandWindow: () => ipcRenderer.invoke('close-island-window'),
  getIslandWindowState: () => ipcRenderer.invoke('get-island-window-state'),
  showHudDemo: () => ipcRenderer.invoke('show-hud-demo'),  // S167
  publishHudCfg: (cfg) => ipcRenderer.invoke('hud-cfg-publish', cfg),  // S170
  getHudCfg: () => ipcRenderer.invoke('hud-cfg-get'),  // S170
  onIslandWindowClosed: (callback) => {
    ipcRenderer.removeAllListeners('island-window-closed');
    ipcRenderer.on('island-window-closed', () => callback());
  },
  onLanguageChanged: (callback) => {
    ipcRenderer.removeAllListeners('language-changed');
    ipcRenderer.on('language-changed', () => callback());
  },
  clipboardRead: () => ipcRenderer.invoke('clipboard-read'),
  clipboardWrite: (text) => ipcRenderer.invoke('clipboard-write', text),
  clipboardReadImage: () => ipcRenderer.invoke('clipboard-read-image'),
  clipboardReadFilePaths: () => ipcRenderer.invoke('clipboard-read-file-paths'),
  getBackendLogs: () => ipcRenderer.invoke('get-backend-logs'),

  onRemoteInstall: (callback) => ipcRenderer.on('remote-install-any', (_, payload) => callback(payload)),
  checkPendingInstall: () => ipcRenderer.invoke('check-pending-install'),

  registerGlobalShortcut: (key) => ipcRenderer.invoke('register-global-shortcut', key),
  unregisterGlobalShortcut: () => ipcRenderer.invoke('unregister-global-shortcut'),
  onGlobalShortcutTriggered: (callback) => ipcRenderer.on('global-shortcut-triggered', callback),
  readDirectory: (dirPath) => ipcRenderer.invoke('read-directory', dirPath),
  deleteWorkspaceFile: (filePath) => ipcRenderer.invoke('delete-workspace-file', filePath),
  uploadToWorkspace: (targetDirPath, sourceFilePaths) => ipcRenderer.invoke('upload-to-workspace', { targetDirPath, sourceFilePaths }),
  startWorkspaceWatch: (dirPath) => ipcRenderer.invoke('start-workspace-watch', dirPath),
  stopWorkspaceWatch: () => ipcRenderer.invoke('stop-workspace-watch'),
  onWorkspaceChanged: (callback) => {
    // 先移除可能存在的旧监听，防止组件重复挂载导致多次触发
    ipcRenderer.removeAllListeners('workspace-changed');
    ipcRenderer.on('workspace-changed', (_, data) => callback(data));
  },
});

contextBridge.exposeInMainWorld('vmcAPI', {
  onVMCBone: (callback) => ipcRenderer.on('vmc-bone', (_, data) => callback(data)),

  onVMCOscRaw: (cb) => ipcRenderer.on('vmc-osc-raw', (_, oscMsg) => cb(oscMsg)),

  sendVMCBone: (data) => {
    if (!vmcCfg.send.enable) return;
    return ipcRenderer.invoke('send-vmc-bone', data);
  },
  sendVMCBlend: (data) => {
    if (!vmcCfg.send.enable) return;
    return ipcRenderer.invoke('send-vmc-blend', data);
  },
  sendVMCBlendApply: () => {
    if (!vmcCfg.send.enable) return;
    return ipcRenderer.invoke('send-vmc-blend-apply');
  },
  sendVMCFrame: (data) => ipcRenderer.invoke('send-vmc-frame', data),
});

contextBridge.exposeInMainWorld('downloadAPI', {
    // 监听下载事件
    onDownloadStarted: (cb) => ipcRenderer.on('download-started', (_, data) => cb(data)),
    onDownloadUpdated: (cb) => ipcRenderer.on('download-updated', (_, data) => cb(data)),
    onDownloadDone: (cb) => ipcRenderer.on('download-done', (_, data) => cb(data)),
    
    // 发送控制指令
    controlDownload: (id, action) => ipcRenderer.invoke('download-control', { id, action }),
    showItemInFolder: (path) => ipcRenderer.invoke('show-item-in-folder', path)
});

// 在文件末尾添加以下代码来接收主进程传递的配置
ipcRenderer.on('set-window-config', (event, config) => {
    Object.assign(windowConfig, config);
    console.log('收到窗口配置:', windowConfig);
    
    // 添加：配置更新后发送事件通知页面
    window.dispatchEvent(new CustomEvent('window-config-updated', {
        detail: windowConfig
    }));
});
