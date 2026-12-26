// 批 3 F2：自 vue_methods.js 搬移的 methods/22_providers.js 域（Object.assign 装配，
// 加载顺序在宿主之后、renderer 之前）。方法体互调仍走 this。
Object.assign(vue_methods, {
    // 修改后的fetchModels方法
    async fetchModels() {
      this.modelsLoading = true;
      try {
        const response = await fetch(`/v1/models`);
        const result = await response.json();
        
        // 双重解构获取数据
        const { data } = result;
        
        this.models = data.map(item => ({
          id: item.id,
          created: new Date(item.created * 1000).toLocaleDateString(),
        }));
        
      } catch (error) {
        console.error('获取模型数据失败:', error);
        this.modelsError = error.message;
        this.models = []; // 确保清空数据
      } finally {
        this.modelsLoading = false;
      }
    },

    async addProvider() {
      this.modelProviders.push({
        id: Date.now(),
        vendor: this.newProviderTemp.vendor,
        url: this.newProviderTemp.url,
        apiKey: '',
        modelId: '',
        isNew: true
      });
      this.newProviderTemp = { vendor: '', url: '', apiKey: '', modelId: '' };
      await this.autoSaveSettings();
    },

    async fetchModelsForProvider(provider) {
      try {
        const response = await fetch(`/v1/providers/models`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            url: provider.url,
            api_key: provider.apiKey,
            vendor: provider.vendor
          })
        });
        if (!response.ok) {
          throw new Error('Failed to fetch models');
        }
        const data = await response.json();
        provider.models = data.data;
        showNotification(this.t('fetch_models_success'));
      } catch (error) {
        showNotification(this.t('fetch_models_failed'), 'error');
      }
    },

    // S442：选模型弹窗与模型服务页搜索。弹窗=过滤列表；卡片网格=v-show 显隐
    //（保留原数组 index，removeProvider/copyProvider 语义不变）。
    providerMatchesQuery(p) {
      const q = (this.providerCardQuery || '').trim().toLowerCase();
      if (!q) return true;
      return [p && p.name, p && p.modelId, p && p.vendor]
        .some((f) => String(f || '').toLowerCase().includes(q));
    },
    providerCardNoMatch() {
      const q = (this.providerCardQuery || '').trim();
      return !!q && !this.modelProviders.some((p) => this.providerMatchesQuery(p));
    },
    filteredModelDialogProviders() {
      const q = (this.modelDialogQuery || '').trim().toLowerCase();
      const list = this.modelProviders || [];
      if (!q) return list;
      return list.filter((p) => [p.name, p.modelId, p.vendor]
        .some((f) => String(f || '').toLowerCase().includes(q)));
    },

    // 找到原有的 removeProvider 方法，替换为以下代码
    async removeProvider(index) {
      // 获取被删除的供应商信息
      const removedProvider = this.modelProviders[index];
      
      // 从供应商列表中移除
      this.modelProviders.splice(index, 1);

      // 清理所有相关配置中的引用
      const providerId = removedProvider.id;
      
      // 主模型配置清理
      if (this.settings.selectedProvider === providerId) {
        this.settings.selectedProvider = null;
        this.settings.model = '';
        this.settings.base_url = '';
        this.settings.api_key = '';
      }

      // 推理模型配置清理
      if (this.reasonerSettings.selectedProvider === providerId) {
        this.reasonerSettings.selectedProvider = null;
        this.reasonerSettings.model = '';
        this.reasonerSettings.base_url = '';
        this.reasonerSettings.api_key = '';
      }

      // 触发自动保存
      await this.autoSaveSettings();
    },

    confirmAddProvider() {
      if (!this.newProviderTemp.vendor) {
        showNotification(this.t('vendor_required'), 'warning')
        return
      }
      
      const newProvider = {
        id: Date.now(),
        vendor: this.newProviderTemp.vendor,
        url: this.newProviderTemp.url,
        apiKey: this.newProviderTemp.apiKey || '',
        modelId: this.newProviderTemp.modelId || '',
        models: []
      }
      
      this.modelProviders.push(newProvider)
      this.showAddDialog = false
      this.newProviderTemp = { vendor: '', url: '', apiKey: '', modelId: '' }
      this.autoSaveSettings()
    },

    handleVendorChange(value) {
      const defaultUrls = {
        'OpenAI': 'https://api.openai.com/v1',
        'Deepseek': 'https://api.deepseek.com/v1',
        'aliyun': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'ZhipuAI': 'https://open.bigmodel.cn/api/paas/v4',
        'Volcano': 'https://ark.cn-beijing.volces.com/api/v3',
        'moonshot': 'https://api.moonshot.cn/v1',
        'minimax': 'https://api.minimaxi.com/v1',
        'MiMo': 'https://api.xiaomimimo.com/v1',
        'longcat':'https://api.longcat.chat/openai/v1',
        'Ollama': this.isdocker ? 'http://host.docker.internal:11434/v1' : 'http://127.0.0.1:11434/v1',
        'Vllm': this.isdocker ? 'http://host.docker.internal:8000/v1' :'http://127.0.0.1:8000/v1',
        'LMstudio': this.isdocker ? 'http://host.docker.internal:1234/v1' :'http://127.0.0.1:1234/v1',
        'xinference': this.isdocker ? 'http://host.docker.internal:9997/v1' :'http://127.0.0.1:9997/v1',
        'Dify': this.isdocker ? 'http://host.docker.internal/v1' :'http://127.0.0.1/v1',
        'newapi': this.isdocker ? 'http://host.docker.internal:3000/v1' : 'http://127.0.0.1:3000/v1',
        'LocalAI': this.isdocker ? 'http://host.docker.internal:8080/v1' : 'http://127.0.0.1:8080/v1',
        'ttswebui': this.isdocker ? 'http://host.docker.internal:7778/v1' : 'http://127.0.0.1:7778/v1',
        'SGLang': this.isdocker ? 'http://host.docker.internal:3000/v1' : 'http://127.0.0.1:3000/v1', 
        'llama.cpp': this.isdocker ? 'http://host.docker.internal:8080/v1' : 'http://127.0.0.1:8080/v1',
        'Gemini': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'Anthropic': 'https://api.anthropic.com/v1',
        'Grok': 'https://api.groq.com/openai/v1',
        'mistral': 'https://api.mistral.ai/v1',
        'lingyi': 'https://api.lingyiwanwu.com/v1',
        'baichuan': 'https://api.baichuan-ai.com/v1',
        'qianfan': 'https://qianfan.baidubce.com/v2',
        'hunyuan': 'https://api.hunyuan.cloud.tencent.com/v1',
        'siliconflow': 'https://api.siliconflow.cn/v1',
        '302.AI': 'https://api.302ai.cn/v1',
        'stepfun': 'https://api.stepfun.com/v1',
        'o3': 'https://api.o3.fan/v1',
        'aihubmix': 'https://aihubmix.com/v1',
        'ocoolai': 'https://api.ocoolai.com/v1',
        'Github': 'https://models.github.ai/inference',
        'dmxapi': 'https://www.dmxapi.cn/v1',
        'openrouter': 'https://openrouter.ai/api/v1',
        'together': 'https://api.together.xyz/v1',
        'fireworks': 'https://api.fireworks.ai/inference/v1',
        '360': 'https://api.360.cn/v1',
        'Nvidia': 'https://integrate.api.nvidia.com/v1',
        'hyperbolic': 'https://api.hyperbolic.xyz/v1',
        'jina': 'https://api.jina.ai/v1',
        'gitee': 'https://ai.gitee.com/v1',
        'ppinfra': 'https://api.ppinfra.com/v3/openai/v1',
        'perplexity': 'https://api.perplexity.ai',
        'infini': 'https://cloud.infini-ai.com/maas/v1',
        'modelscope': 'https://api-inference.modelscope.cn/v1',
        'tencent': 'https://api.lkeap.cloud.tencent.com/v1',
      }
      
      if (value !== 'custom' && value !== 'customAnthropic' && value !== 'OpenAIResponses') {
        this.newProviderTemp.url = defaultUrls[value] || ''
      }
      if (value === 'Ollama') {
        this.newProviderTemp.apiKey = 'ollama'
      }
      if (value === 'Vllm') {
        this.newProviderTemp.apiKey = 'Vllm'
      }
      if (value === 'LMstudio') {
        this.newProviderTemp.apiKey = 'LMstudio'
      }
      if (value === 'xinference') {
        this.newProviderTemp.apiKey = 'xinference'
      }
      if (value === 'Dify') {
        this.newProviderTemp.modelId = 'dify'
      }
      if (value === 'SGLang') {
        this.newProviderTemp.apiKey = 'SGLang' // 新增
      }
      if (value === 'llama.cpp') {
        this.newProviderTemp.apiKey = 'llamacpp' // 新增
      }
    },

    // rerank供应商
    async selectRankProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.KBSettings.model = provider.modelId;
        this.KBSettings.base_url = provider.url;
        this.KBSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    // 主模型供应商选择
    async selectMainProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      console.log(provider)
      if (provider) {
        console.log("provider")
        this.settings.model = provider.modelId;
        this.settings.base_url = provider.url;
        this.settings.api_key = provider.apiKey;
        if (this.settings.unifiedModel) this.mirrorRolesToMain(provider);
        await this.autoSaveSettings();
      }
    },

    // S224 统一交给主模型：把主模型端点/密钥/供应商镜像进视觉、推理角色（这两页选择器此时置灰），
    // 实现"切换主模型时视觉/推理跟着一起切"。仅用于显示与持久化一致；后端 unifiedModel 已忽略这些 role。
    mirrorRolesToMain(provider) {
      provider = provider || this.modelProviders.find(p => p.id === this.settings.selectedProvider);
      const sp = this.settings.selectedProvider;
      [this.visionSettings, this.reasonerSettings].forEach(function (role) {
        if (!role) return;
        role.selectedProvider = sp;
        if (provider) {
          role.model = provider.modelId;
          role.base_url = provider.url;
          role.api_key = provider.apiKey;
        }
      });
    },

    async handleUnifiedModelToggle() {
      if (this.settings.unifiedModel) this.mirrorRolesToMain();
      await this.autoSaveSettings();
    },

    async selectFastProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      console.log(provider)
      if (provider) {
        console.log("provider")
        this.fastSettings.model = provider.modelId;
        this.fastSettings.base_url = provider.url;
        this.fastSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    // Claude code 供应商选择
    async selectCCProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      let vendor_list = {
        "Anthropic": "https://api.anthropic.com/",
        "Deepseek": "https://api.deepseek.com/anthropic/",
        "siliconflow": "https://api.siliconflow.cn/",
        "ZhipuAI":"https://open.bigmodel.cn/api/anthropic/",
        "moonshot":"https://api.moonshot.cn/anthropic/",
        "aliyun": "https://dashscope.aliyuncs.com/apps/anthropic/",
        "modelscope":"https://api-inference.modelscope.cn/",
        "302.AI":"https://api.302.ai/cc/"
      };

      let cc_url = vendor_list[provider.vendor] || provider.url;

      if (provider) {
        this.ccSettings.model = provider.modelId;
        this.ccSettings.base_url = cc_url;
        this.ccSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    async selectQCProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.qcSettings.model = provider.modelId;
        this.qcSettings.base_url = provider.url;
        this.qcSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    async selectOCProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.ocSettings.model = provider.modelId;
        this.ocSettings.base_url = provider.url;
        this.ocSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    async selectBrainProvider(providerId) {
      // 1. 在供应商列表中查找详细信息
      const provider = this.modelProviders.find(p => p.id === providerId);

      // 2. 校验：确保找到了供应商，且当前有正在编辑的脑区配置
      if (provider && this.currentBrainSettings) {
        // 3. 将供应商的详细信息 (model, url, key) 同步到当前脑区的设置中
        this.currentBrainSettings.model = provider.modelId;
        this.currentBrainSettings.base_url = provider.url;
        this.currentBrainSettings.api_key = provider.apiKey;

        // 4. 打印日志方便调试
        console.log(`[${this.currentEditingKey}] 切换模型为: ${provider.modelId}`);

        // 5. 自动保存
        if (typeof this.autoSaveSettings === 'function') {
          await this.autoSaveSettings();
        }
      }
    },

    // 推理模型供应商选择
    async selectReasonerProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.reasonerSettings.model = provider.modelId;
        this.reasonerSettings.base_url = provider.url;
        this.reasonerSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    async selectVisionProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.visionSettings.model = provider.modelId;
        this.visionSettings.base_url = provider.url;
        this.visionSettings.api_key = provider.apiKey;
        await this.autoSaveSettings();
      }
    },

    async selectText2imgProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.text2imgSettings.model = provider.modelId;
        this.text2imgSettings.base_url = provider.url;
        this.text2imgSettings.api_key = provider.apiKey;
        this.text2imgSettings.vendor = provider.vendor;
        if (this.text2imgSettings.vendor === 'siliconflow') {
          this.text2imgSettings.size = '1024x1024';
        }
        else {
          this.text2imgSettings.size = 'auto';
        }
        await this.autoSaveSettings();
      }
    },

    async selectAsrProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.asrSettings.model = provider.modelId;
        this.asrSettings.base_url = provider.url;
        this.asrSettings.api_key = provider.apiKey;
        this.asrSettings.vendor = provider.vendor;
        await this.autoSaveSettings();
      }
    },

    async selectTTSProvider(providerId) {
      const provider = this.modelProviders.find(p => p.id === providerId);
      if (provider) {
        this.ttsSettings.model = provider.modelId;
        this.ttsSettings.base_url = provider.url;
        this.ttsSettings.api_key = provider.apiKey;
        this.ttsSettings.vendor = provider.vendor;
        await this.autoSaveSettings();
      }
    },

    handleTTSProviderVisibleChange(visible) {
      if (!visible) {
        this.selectTTSProvider(this.ttsSettings.selectedProvider);
      }
    },

    handleAsrProviderVisibleChange(visible) {
      if (!visible) {
        this.selectAsrProvider(this.asrSettings.selectedProvider);
      }
    },

    handleText2imgProviderVisibleChange(visible) {
      if (!visible) {
        this.selectText2imgProvider(this.text2imgSettings.selectedProvider);
      }
    },

    handleRankProviderVisibleChange(visible) {
      if (!visible) {
        this.selectRankProvider(this.KBSettings.selectedProvider);
      }
    },

    // 在methods中添加
    handleMainProviderVisibleChange(visible) {
      if (!visible) {
        this.selectMainProvider(this.settings.selectedProvider);
      }
    },

    handleFastProviderVisibleChange(visible) {
      if (!visible) {
        this.selectFastProvider(this.fastSettings.selectedProvider);
      }
    },

    handleCCProviderVisibleChange(visible) {
      if (!visible) {
        this.selectCCProvider(this.ccSettings.selectedProvider);
      }
    },

    handleQCProviderVisibleChange(visible) {
      if (!visible) {
        this.selectQCProvider(this.qcSettings.selectedProvider);
      }
    },

    handleOCProviderVisibleChange(visible) {
      if (!visible) {
        this.selectOCProvider(this.ocSettings.selectedProvider);
      }
    },

    handleReasonerProviderVisibleChange(visible) {
      if (!visible) {
        this.selectReasonerProvider(this.reasonerSettings.selectedProvider);
      }
    },

    handleVisionProviderVisibleChange(visible) {
      if (!visible) {
        this.selectVisionProvider(this.visionSettings.selectedProvider);
      }
    },

    handleBrainProviderVisibleChange(visible) {
      // 当下拉框关闭 (!visible) 且当前有选中的供应商 ID 时
      if (!visible && this.currentBrainSettings && this.currentBrainSettings.selectedProvider) {
        this.selectBrainProvider(this.currentBrainSettings.selectedProvider);
      }
    },

    async syncProviderConfig(targetConfig) {
      if (targetConfig.selectedProvider) {
        const provider = this.modelProviders.find(
          p => p.id === targetConfig.selectedProvider && !p.disabled
        );
        if (provider) {
          let targetUrl = provider.url;

          // 判断当前同步的对象是否为 ccSettings (通过引用比较)
          // 如果是 CC 配置，则应用特殊的 vendor_list 映射逻辑
          if (targetConfig === this.ccSettings) {
             const vendor_list = {
              "Anthropic": "https://api.anthropic.com/",
              "Deepseek": "https://api.deepseek.com/anthropic/",
              "siliconflow": "https://api.siliconflow.cn/",
              "ZhipuAI":"https://open.bigmodel.cn/api/anthropic/",
              "moonshot":"https://api.moonshot.cn/anthropic/",
              "aliyun": "https://dashscope.aliyuncs.com/apps/anthropic/",
              "modelscope":"https://api-inference.modelscope.cn/",
              "302.AI":"https://api.302.ai/cc/",
              "MiMo":"https://api.xiaomimimo.com/anthropic/",
              "longcat":"https://api.longcat.chat/anthropic/",
              "newapi": provider.url.replace(/\/v1\/?$/, ''),
              "Ollama":provider.url.replace(/\/v1\/?$/, '')
            };
            // 使用映射的 URL，如果没有匹配则回退到默认 url
            targetUrl = vendor_list[provider.vendor] || provider.url;
          }

          // 同步核心配置 (注意：这里比较和赋值时使用 targetUrl)
          const shouldUpdate = 
            targetConfig.model !== provider.modelId ||
            targetConfig.base_url !== targetUrl || // 比较 targetUrl
            targetConfig.api_key !== provider.apiKey;
            
          if (shouldUpdate) {
            targetConfig.model = provider.modelId || '';
            targetConfig.base_url = targetUrl || ''; // 赋值 targetUrl
            targetConfig.api_key = provider.apiKey || '';
            console.log(`已同步 ${provider.vendor} 配置 (CC模式: ${targetConfig === this.ccSettings})`);
            await this.autoSaveSettings();  // S364b：仅真实变化才落盘
          }
        } else {
          // ... (保持原本的清理逻辑不变)
          console.warn('找不到匹配的供应商，已重置配置');
          targetConfig.selectedProvider = null;
          targetConfig.model = '';
          targetConfig.base_url = '';
          targetConfig.api_key = '';
          await this.autoSaveSettings();  // S364b：重置也是一种变化
        }
        // S364b：原先此处无条件 autoSaveSettings——settings_update 广播重触发
        // modelProviders 深度 watcher 时，多客户端互发消息互相触发保存形成
        // ~200ms/轮的保存回声风暴（落盘+代理热切+行为引擎热更猛刷）。无变化不保存。
      }
    },

    copyApiKey(apiKey){
      copyText(apiKey)
        .then(() => {
          showNotification(this.t('copy_success'))
        })
        .catch(() => {
          showNotification(this.t('copy_failed'), 'error')
        })
    },

    // S206：友好名——displayName 优先，缺省回退 vendor - modelId（全选择器统一入口）
    providerLabel(provider) {
      if (!provider) return '';
      const name = (provider.displayName || '').trim();
      if (name) return name;
      const mid = provider.modelId ? ' - ' + provider.modelId : '';
      return `${provider.vendor}${mid}`;
    },

    // S206：主界面当前模型 pill——选中卡片有友好名时显示友好名，否则回退原始 model id
    currentMainModelLabel() {
      if (this.settings.selectedProvider) {
        const p = this.modelProviders.find(x => x.id === this.settings.selectedProvider);
        if (p && (p.displayName || '').trim()) return this.providerLabel(p);
      }
      return this.settings.model;
    },

    copyProvider(provider,index){
      // 在this.modelProviders的index之后插入一个复制版本（S206：id防碰撞+深拷贝params/models+自动命名）
      let newId = Date.now();
      while (this.modelProviders.some(p => p.id === newId)) newId += 1;
      const copy = { ...provider, id: newId };
      if (Array.isArray(provider.models)) copy.models = [...provider.models];
      if (provider.params && typeof provider.params === 'object') {
        copy.params = JSON.parse(JSON.stringify(provider.params));
      }
      const baseName = this.providerLabel(provider);
      copy.displayName = `${baseName} ${this.t('copySuffix')}`;
      delete copy.isNew;
      this.modelProviders.splice(index + 1, 0, copy);
      this.autoSaveSettings();
    },

    // S206：卡片级推理参数（每模型一份；缺省=继承角色默认）
    cardParams(provider) {
      if (!provider.params || typeof provider.params !== 'object') {
        provider.params = {};
      }
      return provider.params;
    },

    paramInherited(provider, key) {
      // S370：继承判据=键不存在（非「值空」）——null 是合法卡级覆盖（S364 语义：
      // null=引擎决定/下拉显式清空）。旧判据把 null 算继承 → reasoning_effort
      // 取消勾选写 null 后立刻弹回勾选态=死勾选框（手指光标照旧、点击无反应）。
      return !(key in this.cardParams(provider));
    },

    setParamInherit(provider, key, inherit) {
      const p = this.cardParams(provider);
      if (inherit) {
        delete p[key];
      } else {
        const defaults = { temperature: 1, top_p: 1, max_tokens: 8192, reasoning_effort: null, contextWindow: 32000, presence_penalty: 0, top_k: 40, min_p: 0, repetition_penalty: 1 };
        p[key] = defaults[key];
      }
      this.autoSaveSettings();
    },

    // ===== S364：采样六参数一等公民（开关=谁决定：SAP 发值 / null=引擎决定；0 是合法值） =====
    samplingRows() {
      return [
        { key: 'temperature', label: this.t('temperature'), min: 0, max: 2, step: 0.01 },
        { key: 'top_p', label: this.t('top_p'), min: 0, max: 1, step: 0.01 },
        { key: 'presence_penalty', label: this.t('presencePenalty'), min: -2, max: 2, step: 0.05 },
        { key: 'top_k', label: this.t('top_k'), min: 0, max: 400, step: 1, ext: true },
        { key: 'min_p', label: this.t('min_p'), min: 0, max: 1, step: 0.01, ext: true },
        { key: 'repetition_penalty', label: this.t('repetitionPenalty'), min: 0.5, max: 2, step: 0.01, ext: true }
      ];
    },
    samplingOn(obj, key) {
      return typeof obj[key] === 'number';
    },
    samplingDefaults() {
      return { temperature: 1, top_p: 0.95, presence_penalty: 0, top_k: 20, min_p: 0, repetition_penalty: 1 };
    },
    setSamplingValue(obj, key, on) {
      obj[key] = on ? this.samplingDefaults()[key] : null;
      this.autoSaveSettings();
    },
    setSamplingNumber(obj, key, v) {
      obj[key] = (typeof v === 'number' && !isNaN(v)) ? v : null;
      this.autoSaveSettings();
    },

    addCardParam(provider) {
      const p = this.cardParams(provider);
      if (!Array.isArray(p.extra_params)) p.extra_params = [];
      p.extra_params.push({ name: '', type: 'string', value: '' });
      this.autoSaveSettings();
    },

    removeCardParam(provider, index) {
      const p = this.cardParams(provider);
      if (Array.isArray(p.extra_params)) p.extra_params.splice(index, 1);
      this.autoSaveSettings();
    },

    updateCardParamType(provider, index) {
      const list = this.cardParams(provider).extra_params;
      if (!list || !list[index]) return;
      const param = list[index];
      const defaults = { string: '', integer: 0, float: 0.5, boolean: false, json: '{}' };
      param.value = defaults[param.type] !== undefined ? defaults[param.type] : '';
      this.autoSaveSettings();
    }
});
