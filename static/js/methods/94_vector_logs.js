// 批 3 F2：自 vue_methods.js 搬移的 methods/94_vector_logs.js 域（Object.assign 装配，
// 加载顺序在宿主之后、renderer 之前）。方法体互调仍走 this。
Object.assign(vue_methods, {
    // 打开向量库交互主弹窗
    async openVectorDialog(mid) {
      this.vectorDialogVisible = true
      this.vectorDialogMemoryId = mid
      // 取 memory 名字只是为了标题展示
      this.vectorDialogMemoryName = this.memories.find(m => m.id === mid)?.name || mid
      this.vectorPage = 0
      this.vectorQuery = ''
      this.vectorTotal = 0
      await this.loadVectorTable(mid)
    },

    // 读取记忆内容（S437：服务端分页 limit/offset/q，页大小=vectorPageLimit）
    async loadVectorTable(mid) {
      this.vectorLoading = true
      try {
        const off = this.vectorPage * this.vectorPageLimit
        const url = `/memory/${mid}?limit=${this.vectorPageLimit}&offset=${off}`
          + `&q=${encodeURIComponent(this.vectorQuery || '')}`
        const res = await fetch(url)
        if (!res.ok) throw new Error(await res.text())
        const data = await res.json()
        this.vectorTable = data.results || []
        this.vectorTotal = data.total || 0
      } catch (e) {
        this.vectorTable = []
        this.vectorTotal = 0
        console.error(e)
      } finally {
        this.vectorLoading = false
      }
    },

    vectorGoPage(p) {
      const pages = Math.max(1, Math.ceil(this.vectorTotal / this.vectorPageLimit))
      this.vectorPage = Math.min(Math.max(0, p), pages - 1)
      this.loadVectorTable(this.vectorDialogMemoryId)
    },

    // S446: 五键导航与任意页跳转（页码输入框回车；非法忽略并回显当前页）
    vectorPageCount() {
      return Math.max(1, Math.ceil((this.vectorTotal || 0) / this.vectorPageLimit))
    },

    vectorGoFirst() {
      this.vectorGoPage(0)
    },

    vectorGoLast() {
      this.vectorGoPage(this.vectorPageCount() - 1)
    },

    vectorJumpPage(ev) {
      const v = parseInt(String((ev && ev.target && ev.target.value) || '').trim(), 10)
      const target = Number.isFinite(v)
        ? Math.min(Math.max(1, v), this.vectorPageCount()) - 1
        : this.vectorPage
      if (ev && ev.target) ev.target.value = String(target + 1)
      if (target !== this.vectorPage) this.vectorGoPage(target)
    },

    vectorDoSearch() {
      this.vectorPage = 0
      this.loadVectorTable(this.vectorDialogMemoryId)
    },

    vectorPageInfo() {
      const total = this.vectorTotal
      if (!total) return '0'
      const from = this.vectorPage * this.vectorPageLimit + 1
      const to = Math.min(total, (this.vectorPage + 1) * this.vectorPageLimit)
      return (this.t('memoryPageInfo') || '{from}-{to} / {total}')
        .replace('{from}', from).replace('{to}', to).replace('{total}', total)
    },

    // 新增记忆（S77：上游终态 new_text 主字段；trim 防御=b6a0cd30）
    async addVectorRow() {
      if (!(this.newVectorText || '').trim()) return
      try {
        const mid = this.vectorDialogMemoryId
        const res = await fetch(`/memory/${mid}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ new_text: this.newVectorText.trim() })
        })
        if (!res.ok) throw new Error(await res.text())
        this.newVectorText = ''
        await this.loadVectorTable(mid)
      } catch (e) {
        showNotification(e.message, 'error')
      } finally {
        this.vectorLoading = false
      }
    },

  startEditRow(tableIndex) {
    const row = this.vectorTable[tableIndex]
    this.editRowUuid = row.uuid
    this.editRowText = row.text
    this.editRowVisible = true
  },

  async submitEditRow() {
    if (!this.editRowText.trim()) return
    try {
      const mid = this.vectorDialogMemoryId
      const res = await fetch(`/memory/${mid}/${this.editRowUuid}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ new_text: this.editRowText.trim() })
      })
      if (!res.ok) throw new Error(await res.text())
      this.editRowVisible = false
      await this.loadVectorTable(mid)
    } catch (e) {
      showNotification(e.message, 'error')
    }
  },

  async deleteVectorRow(tableIndex) {
    try {
      const mid = this.vectorDialogMemoryId
      const row = this.vectorTable[tableIndex]
      const res = await fetch(`/memory/${mid}/${row.uuid}`, { method: 'DELETE' })
      if (!res.ok) throw new Error(await res.text())
      await this.loadVectorTable(mid)
      // 删掉本页最后一条后回退一页，避免停在空页（S437）
      if (this.vectorTable.length === 0 && this.vectorPage > 0) {
        this.vectorGoPage(this.vectorPage - 1)
      }
    } catch (e) {
      showNotification(e.message, 'error')
    }
  },

  async openLogDialog() {
    this.showLogDialog = true;
    await this.fetchLogs();
    // 自动滚动到底部
    this.$nextTick(() => {
      if (this.$refs.logContainer) {
        this.$refs.logContainer.scrollTop = this.$refs.logContainer.scrollHeight;
      }
    });
  },

  async fetchLogs() {
    if (window.electronAPI) {
      try {
        this.logContent = await window.electronAPI.getBackendLogs();
      } catch (e) {
        this.logContent = 'Failed to load logs: ' + e.message;
      }
    }
  }
});
