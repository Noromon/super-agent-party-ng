// S394：HTML 净化单点。所有进入 v-html / innerHTML 的不可信内容（markdown 渲染
// 输出、用户消息、工具产物、A2UI、技能正文）必须过 window.sapSanitize。
// 背景：markdown-it html:true + 裸 v-html 曾让一条 IM/网页内容直接执行任意 JS，
// 叠加 preload exec-command = 宿主 RCE（审计报告 E3）。
(function () {
  'use strict';
  function escapeAll(s) {
    // DOMPurify 缺失时的保守回落：宁可不渲染 HTML，不可不净化。
    return String(s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }
  window.sapSanitize = function (html) {
    if (html === null || html === undefined) return '';
    var s = String(html);
    if (typeof window.DOMPurify === 'undefined' || !DOMPurify.isSupported) {
      return escapeAll(s);
    }
    // 默认配置已剥 script/iframe/srcdoc/on*/javascript: 等；保留 KaTeX 的
    // svg/mathml/span+style、task-lists 的 input[checked,disabled]、data-*。
    return DOMPurify.sanitize(s, {
      ADD_ATTR: ['target'],   // 链接管道统一加 target="_blank"，须存活
      ALLOWED_URI_REGEXP: /^(?:(?:(?:f|ht)tps?|mailto|tel|callto|sms|cid|xmpp|matrix):|[^a-z]|[a-z+.\-]+(?:[^a-z+.\-:]|$))/i
    });
  };
})();
