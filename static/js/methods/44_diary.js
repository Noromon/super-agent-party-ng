// A5 日记系统：自上游 vue_methods.js(20458-20671) 移植（S65）。

// S369：低权限白名单候选项（与 Python DIARY_ALLOWED_TOOLS 同源，漂移测试钉住）。
// custom 模式选择器候选 + 切入 custom 时名单为空的合理默认预填。
const DIARY_TOOL_OPTIONS = [
  "DDGsearch", "searxng", "bochaai_search", "Tavily_search", "Google_search",
  "Brave_search", "Exa_search", "Serper_search", "Bing_search", "youcom_search",
  "browser_lookup", "jina_crawler",
  "Crawl4Ai_search", "firecrawl_search", "simple_fetch", "markdown_new",
  "time", "get_weather", "get_location_coordinates", "get_weather_by_city",
  "get_wikipedia_summary_and_sections", "get_wikipedia_section_content",
  "search_arxiv_papers",
  "query_knowledge_base",
  "query_diary", "list_diary_books",
  "list_pages", "new_page", "close_page", "select_page",
  "navigate_page", "take_snapshot", "click", "fill",
  "take_screenshot", "hover", "press_key", "wait_for", "fill_form",
  "drag", "handle_dialog",
  "web_render", "get_page_markdown", "scroll_and_find", "collect_list",
  "network_watch", "check_redirect", "clean_dom", "remove_element",
  "stop_loading", "escape_back", "reset_page_state",
  "browser_policy_report", "approve_navigation"
];

Object.assign(vue_methods, {
    handleDiaryTabChange(tabName) {
      if (tabName === 'data') {
        this.refreshDiaryView();
      }
    },

    // 刷新整个日记本视图（先拉本子列表，再拉当前本子内容）
    async refreshDiaryView() {
      await this.fetchDiaryBooks();
      await this.fetchDiaryData();
    },

    async fetchDiaryBooks() {
      try {
        const response = await fetch('/api/diary/books');
        if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
        const data = await response.json();
        this.diaryBooks = (data && Array.isArray(data.books)) ? data.books : [];
        // 当前选中的本子若已不存在，回落到 default
        if (!this.diaryBooks.some(b => b.bookId === this.diaryCurrentBook)) {
          this.diaryCurrentBook = 'default';
        }
      } catch (error) {
        console.error("获取日记本列表失败:", error);
      }
    },

    async fetchDiaryData() {
      try {
        const bookId = this.diaryCurrentBook || 'default';
        const response = await fetch(`/api/diary/get_data?book_id=${encodeURIComponent(bookId)}`);
        if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
        const data = await response.json();
        this.diaryEntries = (data && Array.isArray(data.entries)) ? data.entries : [];
      } catch (error) {
        console.error("获取日记数据失败:", error);
        if (this.$message) this.$message.error("无法加载日记数据，请检查后端是否正常运行");
      }
    },

    // 切换查看的日记本
    switchDiaryBook(bookId) {
      if (!bookId || bookId === this.diaryCurrentBook) return;
      this.diaryCurrentBook = bookId;
      this.diaryEntries = [];
      this.diaryPage = 0;  // S447
      this.fetchDiaryData();
    },

    // S266：导出当前日记本（json/md，含归档）——浏览器直接下载
    exportDiaryBook(format) {
      const bookId = this.diaryCurrentBook || 'default';
      window.location.href = `/api/diary/export?book_id=${encodeURIComponent(bookId)}`
        + `&format=${format === 'md' ? 'md' : 'json'}&include_archive=true`;
    },

    // S266：打开归档查看弹窗（溢出的旧条目，只读）
    async openDiaryArchive() {
      this.diaryArchiveVisible = true;
      await this.fetchDiaryArchive();
    },

    async fetchDiaryArchive() {
      try {
        const bookId = this.diaryCurrentBook || 'default';
        const response = await fetch(`/api/diary/archive?book_id=${encodeURIComponent(bookId)}`);
        if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
        const data = await response.json();
        this.diaryArchiveItems = (data && Array.isArray(data.entries)) ? data.entries : [];
        this.diaryArchiveCount = this.diaryArchiveItems.length;
      } catch (error) {
        console.error("获取归档失败:", error);
        this.diaryArchiveItems = [];
        this.diaryArchiveCount = 0;
      }
    },

    // ---- S268：导入（JSON 文件 / 归档并入主本），超限先弹确认 ----
    triggerDiaryImport() {
      const el = this.$refs && this.$refs.diaryImportInput;
      if (el) el.click();
    },

    async onDiaryImportFile(ev) {
      const input = ev.target;
      const file = input && input.files && input.files[0];
      if (input) input.value = '';
      if (!file) return;
      let parsed;
      try {
        parsed = JSON.parse(await file.text());
      } catch (e) {
        if (this.$message) this.$message.error(this.t('diaryImportBadJson') || '文件不是有效的 JSON');
        return;
      }
      const entries = Array.isArray(parsed) ? parsed
        : (parsed && Array.isArray(parsed.entries)) ? parsed.entries : null;
      if (!entries || !entries.length) {
        if (this.$message) this.$message.error(this.t('diaryImportNoEntries') || '文件里没有可导入的日记条目');
        return;
      }
      await this.diaryImportFlow(entries, this.t('diaryImportSourceFile') || 'JSON 文件导入');
    },

    // S268：归档条目并入主本
    async mergeDiaryArchiveToBook() {
      if (!this.diaryArchiveItems.length) return;
      await this.diaryImportFlow(this.diaryArchiveItems, this.t('diaryImportSourceArchive') || '归档并入主本');
    },

    // 统一导入流：dry_run 预检 → 溢出弹确认（归档/删除两种措辞）→ 确认后落盘
    async diaryImportFlow(entries, sourceLabel) {
      const bookId = this.diaryCurrentBook || 'default';
      const post = async (dryRun) => {
        const response = await fetch('/api/diary/import', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ book_id: bookId, entries: entries, dry_run: dryRun }),
        });
        if (!response.ok) {
          let detail = '';
          try { detail = (await response.json()).detail || ''; } catch (e) { /* ignore */ }
          throw new Error(detail || ('HTTP ' + response.status));
        }
        return response.json();
      };
      try {
        const plan = await post(true);
        if (plan.overflow > 0) {
          const base = (this.t('diaryImportOverflowArchive') || '导入后共 {total} 条，超出上限 {limit} 条：最旧的 {n} 条将自动移入归档。')
            .replace('{total}', plan.total).replace('{n}', plan.overflow);
          let msg = plan.dropped_mode === 'drop'
            ? (this.t('diaryImportOverflowDrop') || '导入后共 {total} 条，超出上限：最旧的 {n} 条将被永久删除（自动归档已关闭）！')
              .replace('{total}', plan.total).replace('{n}', plan.overflow)
            : base;
          // 归档并入场景上限未调大 → 旧条目会原样挤回归档，等于没变
          if (plan.added > 0 && plan.overflow >= plan.added
              && entries.length === this.diaryArchiveItems.length && this.diaryArchiveVisible) {
            msg += ' ' + (this.t('diaryImportNoopHint') || '当前上限下并入后旧条目将退回归档；如需真正全部留在主本，请先在系统配置调大上限或设为 0（无上限）。');
          }
          try {
            await this.$confirm(msg, this.t('diaryImportConfirmTitle') || '导入将触发溢出处理，确认继续？', {
              type: 'warning',
              confirmButtonText: this.t('confirm') || '确认导入',
              cancelButtonText: this.t('cancel') || '取消',
            });
          } catch (e) { return; }
        }
        const res = await post(false);
        if (this.$message) {
          this.$message.success((this.t('diaryImportDone') || '导入完成：新增 {n} 条')
            .replace('{n}', res.added)
            + (res.overflow > 0
              ? (res.dropped_mode === 'drop'
                ? '，' + (this.t('diaryImportDoneDrop') || '最旧 {n} 条已删除').replace('{n}', res.overflow)
                : '，' + (this.t('diaryImportDoneArchive') || '最旧 {n} 条已移入归档').replace('{n}', res.overflow))
              : ''));
        }
        this.diaryArchiveVisible = false;
        await this.refreshDiaryView();
      } catch (error) {
        console.error('导入日记失败:', error);
        if (this.$message) this.$message.error((this.t('diaryImportFailed') || '导入失败') + ': ' + (error.message || error));
      }
    },

    // 日记本的显示名称：优先用角色卡当前名，其次本子里存的名字，default 用兜底文案
    diaryBookLabel(book) {
      if (!book) return '';
      if (book.isDefault || book.bookId === 'default') {
        return this.t('diaryDefaultBook') || '默认日记本';
      }
      const mem = (this.memories || []).find(m => String(m.id) === String(book.characterId || book.bookId));
      if (mem && mem.name) return mem.name;
      if (book.characterName) return book.characterName;
      return this.t('diaryUnknownRole') || '未知角色';
    },

    // 日记本头像：从角色卡解析，没有则用默认头像
    diaryBookAvatar(book) {
      if (!book || book.isDefault || book.bookId === 'default') return '';
      const mem = (this.memories || []).find(m => String(m.id) === String(book.characterId || book.bookId));
      if (mem && mem.avatar) return mem.avatar;
      return '';
    },

    openDiaryDetail(entry) {
      this.diaryDetailEntry = entry;
      this.diaryDetailVisible = true;
    },

    closeDiaryDetail() {
      this.diaryDetailVisible = false;
      this.diaryDetailEntry = null;
    },

    // S447：日记列表五键导航+页码回车直达（客户端分页，语义对齐 94_vector_logs）
    diaryPageCount() {
      return Math.max(1, Math.ceil((this.filteredDiaryEntries || []).length / this.diaryPageLimit));
    },

    diaryGoPage(p) {
      this.diaryPage = Math.min(Math.max(0, p), this.diaryPageCount() - 1);
    },

    diaryGoFirst() {
      this.diaryGoPage(0);
    },

    diaryGoLast() {
      this.diaryGoPage(this.diaryPageCount() - 1);
    },

    diaryJumpPage(ev) {
      const v = parseInt(String((ev && ev.target && ev.target.value) || '').trim(), 10);
      const target = Number.isFinite(v)
        ? Math.min(Math.max(1, v), this.diaryPageCount()) - 1
        : this.diaryPage;
      if (ev && ev.target) ev.target.value = String(target + 1);
      this.diaryGoPage(target);
    },

    diaryPageInfo() {
      const total = (this.filteredDiaryEntries || []).length;
      if (!total) return '0';
      const from = this.diaryPage * this.diaryPageLimit + 1;
      const to = Math.min(total, (this.diaryPage + 1) * this.diaryPageLimit);
      return (this.t('memoryPageInfo') || '{from}-{to} / {total}')
        .replace('{from}', from).replace('{to}', to).replace('{total}', total);
    },

    deleteDiaryEntryById(id) {
      this.$confirm(this.t('confirmDelete') || '确认删除这篇日记吗？', this.t('warning') || '警告', {
        confirmButtonText: this.t('confirm') || '确定',
        cancelButtonText: this.t('cancel') || '取消',
        type: 'warning'
      }).then(async () => {
        try {
          const response = await fetch('/api/diary/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id, book_id: this.diaryCurrentBook || 'default' })
          });
          if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
          this.diaryEntries = this.diaryEntries.filter(e => e.id !== id);
          // S447：删空当前页则回退一页
          const pages = Math.max(1, Math.ceil(this.filteredDiaryEntries.length / this.diaryPageLimit));
          if (this.diaryPage > pages - 1) this.diaryPage = pages - 1;
          if (this.diaryDetailEntry && this.diaryDetailEntry.id === id) this.closeDiaryDetail();
          this.fetchDiaryBooks();
          if (this.$message) this.$message.success(this.t('deleted') || '已删除');
        } catch (error) {
          console.error("删除日记失败:", error);
          if (this.$message) this.$message.error("删除日记失败");
        }
      }).catch(() => {});
    },

    // 用户手动切换日记动作开关时，自动开启对应的底层工具
    async onDiaryActionToggle(key) {
      const enabled = this.diarySettings.actions[key].enabled;
      // 先保存日记配置
      await this.autoSaveSettings();

      if (!enabled) return;

      try {
        switch (key) {
          case 'webSearch':
            this.webSearchSettings.enabled = true;
            await this.autoSaveSettings();
            showNotification(this.t('diaryAutoTool_webSearch') || '联网搜索工具已被自动开启', 'success');
            break;

          case 'knowledge':
            if (!this.knowledgeBases || this.knowledgeBases.length === 0) {
              showNotification(this.t('diaryAutoTool_noKb') || '没有已配置的知识库，请先在知识库设置中添加', 'warning');
              break;
            }
            if (!this.knowledgeBases.some(kb => kb.enabled)) {
              this.knowledgeBases[0].enabled = true;
            }
            await this.autoSaveSettings();
            showNotification(this.t('diaryAutoTool_knowledge') || '知识库工具已被自动开启', 'success');
            break;

          case 'browserControl':
            this.chromeMCPSettings.enabled = true;
            this.chromeMCPSettings.type = 'internal';
            if (this.isElectron && window.electronAPI) {
              const cdpInfo = await window.electronAPI.getInternalCDPInfo();
              if (cdpInfo.active) {
                this.chromeMCPSettings.CDPport = cdpInfo.port;
              }
            }
            await this.autoSaveSettings();
            showNotification(this.t('diaryAutoTool_browser') || '浏览器控制工具（内建 CDP）已被自动开启', 'success');
            break;

          case 'smartHome':
            if (!this.HASettings.api_key) {
              showNotification(this.t('diaryAutoTool_noHaKey') || '未配置 Home Assistant API Key，请先在智能家居设置中填写', 'warning');
              this.diarySettings.actions[key].enabled = false;
              await this.autoSaveSettings();
              break;
            }
            this.HASettings.enabled = true;
            await this.autoSaveSettings();
            const haResp = await fetch('/start_HA', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ data: this.HASettings })
            });
            if (haResp.ok) {
              showNotification(this.t('diaryAutoTool_smartHome') || '智能家居工具已被自动开启', 'success');
            } else {
              this.HASettings.enabled = false;
              this.diarySettings.actions[key].enabled = false;
              await this.autoSaveSettings();
              const errText = await haResp.text().catch(() => '');
              showNotification(this.t('diaryAutoTool_smartHomeFail') || ('智能家居工具开启失败：' + (errText || '请检查 HA 配置')), 'error');
            }
            break;
        }
      } catch (e) {
        console.error('[Diary] 自动开启工具失败:', e);
        showNotification(this.t('diaryAutoTool_error') || ('开启对应工具失败: ' + (e.message || '未知错误')), 'error');
      }
    },

    // 动作类型的图标/标签颜色（供模板使用）
    diaryMeta(type) {
      return (this.diaryActionMeta && this.diaryActionMeta[type]) || { icon: 'fa-solid fa-book', type: 'info' };
    },

    // 将后端推送的日记原样展示到当前对话
    pushDiaryToChat(content, actionType) {
      // 若正在查看日记本，顺手刷新一下列表
      if (this.subMenu === 'diary' && this.activeDiaryTab === 'data') {
        this.refreshDiaryView();
      }
      if (!Array.isArray(this.messages)) return;
      const diaryContent = content || '';
      const entry = {
        id: Date.now() + Math.random(),
        role: 'assistant',
        agentName: (this.t('DiarySystem') || '日记'),
        content: diaryContent,
        pure_content: diaryContent,
        // 使用标准新架构 displayBlocks，与普通助手消息一致
        displayBlocks: [{ type: 'text', content: diaryContent, segments: [{ type: 'text', content: diaryContent }] }],
        segments: [{ type: 'text', content: diaryContent }],
        isDiary: true,
        diaryType: actionType || 'think',
        generationFinished: true,
        timestamp: Date.now()
      };
      this.messages.push(entry);
      // 同步回当前对话，确保持久化与主对话界面正确显示
      const conv = this.conversations.find(c => c.id === this.conversationId);
      if (conv) {
        conv.messages = this.messages;
      }
      if (typeof this.saveConversations === 'function') {
        this.saveConversations();
      }
      this.$nextTick(() => { if (typeof this.scrollToBottom === 'function') this.scrollToBottom(); });
    },

    // ---- S74：每动作工具策略（lowpriv 默认/none/inherit/custom）----
    onDiaryActionToolsMode(key, mode) {
      const a = this.diarySettings.actions[key] || (this.diarySettings.actions[key] = {});
      a.tools_mode = mode;
      if (mode !== 'custom') a.tools_list = [];
      else if (!Array.isArray(a.tools_list) || !a.tools_list.length) {
        // S369：切入 custom 且名单为空=预填合理默认（低权限白名单同源）
        a.tools_list = DIARY_TOOL_OPTIONS.slice();
      }
      this.autoSaveSettings();
    },

    // S369：custom 工具名单选择器的候选项（模板 v-for 数据源）
    diaryToolOptionsList() {
      return DIARY_TOOL_OPTIONS;
    },

    onDiaryActionToolsList(key, list) {
      const a = this.diarySettings.actions[key] || (this.diarySettings.actions[key] = {});
      a.tools_list = Array.isArray(list) ? list : [];
      this.autoSaveSettings();
    },

    // ---- S71：日记主动推送目标（imTargetMap {platform:[ids]}；空/缺省 = 自动取触发时主会话）----
    diaryTargetPlatformsList() {
      const list = this.diarySettings && this.diarySettings.imTargets;
      if (!Array.isArray(list)) return [];
      const seen = new Set();
      const out = [];
      for (const tgt of list) {
        const p = typeof tgt === 'string' ? tgt : (tgt && tgt.platform);
        if (p && p !== 'chat' && !seen.has(p)) { seen.add(p); out.push(p); }
      }
      return out;
    },

    diaryPlatformLabel(p) {
      const map = {
        wechat: '微信', feishu: '飞书', dingtalk: '钉钉', wecom: '企业微信',
        telegram: 'Telegram', discord: 'Discord', slack: 'Slack', xmpp: 'XMPP',
      };
      return map[p] || p;
    },

    diaryImTargetOptionLabel(o) {
      if (!o || !o.id) return '';
      let label = o.id;
      if (o.is_main) {
        label += this.t('diaryImTargetMainSuffix') || '（当前激活主会话）';
      } else if (o.last_active) {
        const d = new Date(o.last_active * 1000);
        label += ' · ' + String(d.getHours()).padStart(2, '0') + ':'
          + String(d.getMinutes()).padStart(2, '0');
      }
      return label;
    },

    async onDiaryImTargetsChange() {
      // 移除未再勾选渠道的目标残留，避免无效配置常驻 settings
      const keep = new Set(this.diaryTargetPlatformsList());
      const map = this.diarySettings.imTargetMap || (this.diarySettings.imTargetMap = {});
      for (const p of Object.keys(map)) {
        if (!keep.has(p)) delete map[p];
      }
      if (keep.size) this.requestDiaryImTargets();
      await this.autoSaveSettings();
    },

    onDiaryImTargetChange(platform, ids) {
      if (!this.diarySettings.imTargetMap) this.diarySettings.imTargetMap = {};
      this.diarySettings.imTargetMap[platform] = Array.isArray(ids) ? ids : [];
      this.autoSaveSettings();
    },

    requestDiaryImTargets() {
      if (this.ws && this.ws.readyState === 1) {
        this.ws.send(JSON.stringify({ type: 'get_diary_im_targets' }));
      }
    },

    applyDiaryImTargetOptions(payload) {
      this.diaryImTargetOptions = (payload && payload.targets) || {};
    },

    // 处理单击文件自动添加 @ 快捷方式
});
