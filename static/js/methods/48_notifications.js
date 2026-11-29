// S151：通知中心域——顶栏铃铛、抽屉面板、分类筛选与 IM 挂起审批的双向批复。
Object.assign(vue_methods, {
  async openNotificationsPanel() {
    this.notificationsOpen = true;
    await this.fetchNotifications();
    // 打开即视为已读（未读角标清零；待审批仍单独计数）
    this.notifMarkAllRead();
  },

  closeNotificationsPanel() {
    this.notificationsOpen = false;
  },

  async fetchNotifications() {
    this.notifLoading = true;
    try {
      const res = await fetch('/api/notifications?limit=100');
      const json = await res.json();
      this.notificationItems = Array.isArray(json.items) ? json.items : [];
    } catch (e) {
      console.error('获取通知失败', e);
    }
    this.notifLoading = false;
    this.refreshBgTasks();
  },

  // ===== S337: 后台移交（通知中心按钮 / 待办面板移交条 / web 唤醒自动起轮） =====
  async refreshBgTasks() {
    try {
      const res = await fetch('/api/bg_tasks');
      const json = await res.json();
      this.bgTasksList = Array.isArray(json.items) ? json.items : [];
    } catch { /* 面板下次刷新兜底 */ }
  },

  // 仅票据最新一条事件行挂操作按钮（票据在途时才显示）
  notifBgAlive(item) {
    const ex = item.extra || {};
    const tid = ex.bg_task_id;
    if (!tid || (ex.kind || '') === 'closed' || (ex.kind || '') === 'cancelled') return false;
    if (!(this.bgTasksList || []).some(t => t.id === tid)) return false;
    const latest = this.notificationItems.find(d => (d.extra || {}).bg_task_id === tid);
    return !!(latest && latest.id === item.id);
  },

  async notifBgAction(item, act) {
    const ex = item.extra || {};
    try {
      const res = await fetch('/api/bg_tasks/' + act, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ task_id: ex.bg_task_id }),
      });
      const json = await res.json();
      showNotification(json.message || (json.success ? 'OK' : 'failed'), json.success ? 'success' : 'error');
    } catch (e) {
      showNotification(String((e && e.message) || e), 'error');
    }
    await this.refreshBgTasks();
  },

  // 待办面板移交条：只列当前会话的在途票据
  bgTasksHere() {
    const cur = this.stringifyEntityId ? String(this.stringifyEntityId(this.conversationId) || '') : '';
    return (this.bgTasksList || []).filter(t => String(t.conv || '') === cur);
  },

  onWsNotification(rec) {
    if (!rec || !rec.id) return;
    if (this.notificationItems.some(d => d.id === rec.id)) return;
    this.notificationItems.unshift(rec);
    if (this.notificationItems.length > 200) this.notificationItems.splice(200);
    // S265：审批/提问待处理 → 宿主(Windows)通知中心弹系统 toast 提醒（人不在
    // SAP 前也能看见）。窗口聚焦时站内卡本身可见不弹（防打扰）；resolved 不弹。
    const ex = rec.extra || {};
    if (rec.category === 'approval' && ex.status === 'pending' && !document.hasFocus()) {
      try {
        window.electronAPI?.showNotification?.('等待审批 - Super Agent Party', rec.msg || '有审批正等待你的处理');
      } catch (e) {}
    }
    // S337：后台移交事件→刷新在途票据；web 会话唤醒=自动起一轮（输出实时可见）
    if (rec.category === 'bg_task') {
      this.refreshBgTasks();
      const curConv = this.stringifyEntityId ? String(this.stringifyEntityId(this.conversationId) || '') : '';
      if (ex.kind === 'woken' && !(ex.platform || '') && curConv && String(ex.conv || '') === curConv
          && typeof this.bgWakeTurn === 'function') {
        this.bgWakeTurn(ex);
      }
    }
  },

  notifFilteredItems() {
    if (!this.notificationFilter) return this.notificationItems;
    return this.notificationItems.filter(d => d.category === this.notificationFilter);
  },

  // pending 判定：approval 挂起事件尚未被同 pending_key 的决策事件销账
  notifIsPending(item) {
    const ex = item.extra || {};
    if (item.category !== 'approval' || ex.status !== 'pending') return false;
    const key = ex.pending_key || '';
    return !this.notificationItems.some(d => {
      const e2 = d.extra || {};
      return e2.status === 'resolved' && (e2.pending_key || '') === key && key !== '';
    });
  },

  notifBadgeCount() {
    let n = 0;
    for (const d of this.notificationItems) {
      if (this.notifIsPending(d)) { n += 1; continue; }
      if (!d.read) n += 1;
    }
    return n;
  },

  notifCatLabel(item) {
    const m = {
      approval: 'notifCatApproval', generation: 'notifCatGeneration',
      bot: 'notifCatBot', error: 'notifCatError', system: 'notifCatSystem',
    };
    const k = m[item.category];
    return k ? this.t(k) : item.category;
  },

  notifTime(item) {
    try { return new Date((item.ts || 0) * 1000).toLocaleString(); } catch (e) { return ''; }
  },

  async notifMarkAllRead() {
    this.notificationItems.forEach(d => { d.read = true; });
    try {
      await fetch('/api/notifications/read', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: null }),
      });
    } catch (e) { /* 下次打开面板兜底 */ }
  },

  async notifClearAll() {
    try {
      await fetch('/api/notifications/clear', { method: 'POST' });
    } catch (e) { /* ignore */ }
    this.notificationItems = [];
  },

  async notifDecision(item, decision) {
    const ex = item.extra || {};
    if (ex.source !== 'im') { this.notifGoChat(); return; }
    try {
      const res = await fetch('/api/notifications/im_decision', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ approval_id: ex.approval_id || ex.pending_key, decision, note: '' }),
      });
      const json = await res.json();
      showNotification(json.message || (json.success ? this.t('notifDecided') : this.t('notifDecideFailed')),
        json.success ? 'success' : 'error');
    } catch (e) {
      showNotification(this.t('notifDecideFailed'), 'error');
    }
    await this.fetchNotifications();
  },

  // Web 来源挂起审批：引导回会话审批卡处理（唯一能正确回写会话历史的路径）
  notifGoChat() {
    this.notificationsOpen = false;
    this.activeMenu = 'home';
  },
});
