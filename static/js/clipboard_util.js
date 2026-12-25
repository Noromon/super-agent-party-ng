// 统一复制入口（S434）：三级回退。
// ① Electron IPC（主进程 clipboard，不受焦点/安全上下文限制）
// ② 异步 Clipboard API（安全上下文可用时）
// ③ textarea + execCommand('copy')（浏览器/非安全上下文兜底）
window.copyText = function (text) {
  text = String(text == null ? '' : text);
  if (window.electronAPI && window.electronAPI.clipboardWrite) {
    try {
      return Promise.resolve(window.electronAPI.clipboardWrite(text));
    } catch (e) { /* 继续下一级 */ }
  }
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise(function (resolve, reject) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      var ok = document.execCommand('copy');
      document.body.removeChild(ta);
      ok ? resolve() : reject(new Error('execCommand copy failed'));
    } catch (e) {
      reject(e);
    }
  });
};
