// M-2 静态检查（eslint flat config）：最小实用集 no-undef + no-unused-vars。
// 策略与 ruff 对称：CI 只对 git diff 涉及文件把关（存量 66k 行不阻塞历史），
// 基线豁免名单见本文件 legacyFiles（清除一个文件该类告警后从名单删除即重新收紧）。
"use strict";

const globals = require("globals");

const appGlobals = {
    Vue: "readonly",
    ElementPlus: "readonly",
    _VueOptions: "writable",
    chart: "writable",
    echarts: "readonly",
    marked: "readonly",
    DOMPurify: "readonly",
    Howl: "readonly",
    Howler: "readonly",
    html2canvas: "readonly",
    Chart: "readonly",
    dayjs: "readonly",
    screenfull: "readonly",
    Sortable: "readonly",
    vts: "writable",
    VRM: "writable",
    THREE: "readonly",
    GLTFLoader: "readonly",
    LicenseInfo: "readonly",
    DMGRest: "readonly",
    middleware: "readonly",
    loglevel: "readonly",
    WebsocketIP: "readonly",
    MD5: "readonly",
    ChartJS: "readonly",
    LocalForage: "readonly",
    showNotification: "readonly", // renderer.js 定义的全局通知函数
    copyText: "readonly", // clipboard_util.js 定义的全局复制函数（S434）
    // R1 专域排查确认的跨文件顶层真全局（script 加载顺序保证可见性；
    // R3 模块化时改 import 后逐项移出本表）：
    isElectron: "readonly",         // vue_data.js 顶层 const
    vue_data: "writable",           // vue_data.js 顶层 let
    vue_methods: "readonly",        // vue_methods.js 顶层 const
    backendURL: "readonly",         // vue_data.js 顶层 const
    translations: "readonly",       // locales.js 顶层 const
    md: "readonly",                 // vue_methods.js 顶层 const（markdown-it 实例）
    MAX_RENDERED_BLOCKS: "readonly",// renderer.js 顶层 const
    MAX_DISPLAY_LENGTH: "readonly", // renderer.js 顶层 const
    // S66（外审 BL-01）：批 F1/F2 分片化后新增的跨文件顶层符号（script 加载顺序保证可见）：
    iterateNdjsonLines: "readonly", // stream_client.js 顶层函数
    iterateSse: "readonly",         // stream_client.js 顶层函数
    ALLOWED_EXTENSIONS: "readonly",         // vue_methods.js 顶层 const
    ALL_ALLOWED_EXTENSIONS: "readonly",     // vue_methods.js 顶层 const
    ALLOWED_IMAGE_EXTENSIONS: "readonly",   // vue_methods.js 顶层 const
    ALLOWED_VIDEO_EXTENSIONS: "readonly",   // vue_methods.js 顶层 const
    IMAGE_MIME_WHITELIST: "readonly",       // vue_methods.js 顶层 const
    MIME_WHITELIST: "readonly",             // vue_methods.js 顶层 const
    uuid: "readonly",               // libs/uuid.min.js
    hljs: "readonly",               // libs/highlight.min.js
    mermaid: "readonly",            // libs/mermaid.min.js
    morphdom: "readonly",           // libs/morphdom-umd.min.js
    ElementPlusIconsVue: "readonly",// libs/element-plus-icons.js
    QRCode: "readonly",             // libs/qrcode.min.js
    ExcelJS: "readonly",            // libs/exceljs.min.js
    vad: "readonly",                // libs/bundle.min.js（@ricky0123/vad-web）
    chrome: "readonly",             // Electron renderer 的 chrome.* API
    PIXI: "readonly",               // S298：libs/pixi/pixi.min.js（tha.html 专用窗）
};

module.exports = [
    {
        ignores: [
            "node_modules/**", "static/libs/**", "static/ext/**",
            "Git/**", "browsers/**", "tiktoken_cache/**", "release/**",
            "dist/**", "build/**", "vrm/**", "static/js/vrm.js",
        ],
    },
    {
        files: ["static/js/**/*.js", "main.js", "start.js", "main_lib/**/*.js"],
        languageOptions: {
            ecmaVersion: 2022,
            sourceType: "script",
            globals: { ...globals.browser, ...globals.es2021, ...appGlobals },
        },
        linterOptions: { reportUnusedDisableDirectives: "off" },
        rules: {
            "no-undef": "error",
            "no-unused-vars": ["warn", { args: "none", varsIgnorePattern: "^_" }],
        },
    },
    {
        // Electron / preload 文件运行在 Node 环境
        files: ["main.js", "start.js", "main_lib/**/*.js",
                "static/js/webview-preload.js",
                "static/js/preload.js", "static/js/shotPreload.js"],
        languageOptions: {
            // CommonJS 顶层允许 return（main.js 存在该写法）
            sourceType: "commonjs",
            globals: { ...globals.node, ...appGlobals },
        },
    },
    {
        // S298：tha.js 是 tha.html 的 <script type="module"> 入口（合法 ESM）。
        // flat 初版（3efce0aa）即被 script sourceType 罩住报 Parsing error——CI 只查
        // diff 文件 + 该文件 S91 后零改动 = 从未被 lint 过（RA-37 门禁失明的活样本）。
        // 按真实装载形态豁免为 module；no-undef 保持开启。
        files: ["static/js/tha.js"],
        languageOptions: { sourceType: "module" },
    },
];
