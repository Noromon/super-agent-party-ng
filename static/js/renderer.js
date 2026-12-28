// S100: 代码身份回显——终端 [Version](static 指纹) + 本行([Probe]) 两线对照即证明
// 加载的就是当前仓库前端（曾有整轮修复因"运行的哪份代码存疑"而空转）。
console.warn('[Probe] renderer build=S327 loaded, UI build=' + (window.__UI_BUILD || '?'));

// S103: 长任务归因探针（临时取证，凶手落网后拆）——LoAF 只报
// TimerHandler:setTimeout@:?:? 匿名归属，无法点名。包装 setTimeout：
// 回调耗时 >1s 把源码摘要压入环形缓冲，LongFrame 日志尾部带出。
(function () {
  const origST = window.setTimeout;
  window.__lateTimers = [];
  window.setTimeout = function (cb, ms) {
    if (typeof cb !== 'function') return origST.apply(window, arguments);
    const wrapped = function () {
      const t0 = performance.now();
      try { return cb.apply(this, arguments); } finally {
        const d = performance.now() - t0;
        if (d > 1000) {
          window.__lateTimers.push(Math.round(d) + 'ms ' + (cb.name || 'anon') + '|' +
            String(cb).replace(/\s+/g, ' ').slice(0, 110));
          if (window.__lateTimers.length > 12) window.__lateTimers.shift();
        }
      }
    };
    return origST.call(window, wrapped, ms, ...Array.prototype.slice.call(arguments, 2));
  };
})();

// S106: fetch 归因探针——5s 级 Window.fetch.then 长帧只能说明"某 fetch 延续"，
// 无法点名是哪个调用点。对关键端点记调度栈与 TTFB（低频，一次性取证）。
(function () {
  const of = window.fetch;
  if (!of) return;
  window.fetch = function (input) {
    const url = String((input && input.url) || (typeof input === 'string' ? input : ''));
    if (!/(v1\/chat|execute_tool_manually|api\/compact|v1\/streams|load_file)/.test(url)) return of.apply(window, arguments);
    const t0 = performance.now();
    // S119 收尾票：fetch 调度栈探针拆除（S102-S107 使命完成），
    // TTFB 哨兵阈值 1200→5000ms，仅网络异常时发声。
    return of.apply(window, arguments).then(function (res) {
      const dt = performance.now() - t0;
      if (dt > 5000) console.warn('[Perf] fetch-TTFB ' + Math.round(dt) + 'ms ' + url.slice(0, 70));
      return res;
    });
  };
})();

// 在页面加载完成后添加 content-loaded 类
document.addEventListener('DOMContentLoaded', function() {
  // 设置一个短暂的延迟，确保所有资源都已加载
  setTimeout(function() {
    document.body.classList.add('content-loaded');
  }, 100);
});

// ==========================================
// 1. 定义 A2UI 渲染组件 (支持 Markdown 渲染)
// ==========================================
const A2UIRendererComponent = {
  name: 'A2UIRenderer',
  components: {}, 
  template: `
    <div :class="['a2ui-root', isSelfContained ? 'a2ui-root-clean' : 'a2ui-root-boxed']">
      
      <!-- 根标题 -->
      <div v-if="uiConfig.props && uiConfig.props.title && !isSelfContained" class="a2ui-title">
        {{ uiConfig.props.title }}
      </div>
      <!-- 根描述 (也支持 MD) -->
      <div 
        v-if="uiConfig.props && uiConfig.props.description && !isSelfContained" 
        class="a2ui-text-content markdown-body" 
        style="color: var(--el-text-color-secondary); font-size: 13px; margin-bottom: 15px;"
        v-html="renderMarkdown(uiConfig.props.description)"
      ></div>

      <el-form :model="formData" label-position="top" size="default" @submit.prevent>
        
        <div :class="containerClass">
          
          <template v-for="(item, index) in normalizedChildren" :key="index">
            
            <!-- 1. Input -->
            <el-form-item 
              v-if="item.type === 'Input'" 
              :label="item.props.label" 
              style="margin-bottom: 15px; flex: 1; min-width: 200px;"
            >
              <el-input 
                v-model="formData[item.props.key || ('input_'+index)]" 
                :placeholder="item.props.placeholder || '请输入...'"
                size="large"
              >
                <template #append v-if="item.props.action === 'search'">
                  <el-button @click="handleAction(item, formData[item.props.key || ('input_'+index)])">
                    <i class="fa-solid fa-magnifying-glass"></i>
                  </el-button>
                </template>
              </el-input>
            </el-form-item>

            <!-- 2. Select -->
            <el-form-item 
              v-if="item.type === 'Select'" 
              :label="item.props.label"
              style="margin-bottom: 15px; flex: 1;"
            >
              <el-select 
                v-model="formData[item.props.key]" 
                :placeholder="item.props.placeholder || '请选择'" 
                style="width: 100%"
                size="large"
              >
                <el-option 
                  v-for="(opt, oIdx) in item.props.options" 
                  :key="oIdx" 
                  :label="isObj(opt) ? opt.label : opt" 
                  :value="isObj(opt) ? opt.value : opt" 
                />
              </el-select>
            </el-form-item>

            <!-- 3. Text (★ 修复点：使用 v-html + Markdown) -->
            <!-- 添加 markdown-body 类以复用你的全局 MD 样式 -->
            <div 
              v-if="item.type === 'Text'" 
              class="a2ui-text-content markdown-body"
              v-html="renderMarkdown(item.props.content)"
            ></div>

            <!-- 4. Divider -->
            <el-divider 
              v-if="item.type === 'Divider'" 
              style="margin: 18px 0; border-color: var(--el-border-color-lighter);" 
            />

            <!-- 5. Group -->
            <div v-if="item.type === 'Group'" class="a2ui-group-container">
               <div v-if="item.props && item.props.title" style="width: 100%; font-weight: bold; margin-bottom: 8px; font-size: 14px;">
                  {{ item.props.title }}
               </div>
              <!-- ★ 修改点：添加 :shared-form-data="formData" -->
              <a2-u-i-renderer 
                v-for="(child, cIdx) in item.children" 
                :key="cIdx" 
                :config="child"
                :shared-form-data="formData" 
                @action="relayAction"
                style="flex: 1; min-width: auto;" 
              />
            </div>

            <!-- 6. List -->
            <div v-if="item.type === 'List'" class="a2ui-list">
              <div 
                v-for="(listItem, lIdx) in item.props.items" 
                :key="lIdx" 
                class="a2ui-list-item"
                @click="handleManualAction('点击条目', listItem.title)"
              >
                <div class="a2ui-list-title">{{ listItem.title }}</div>
                <div class="a2ui-list-desc">{{ listItem.description }}</div>
                <div class="a2ui-list-meta">
                  <span v-if="listItem.source" class="tag">{{ listItem.source }}</span>
                  <span class="time">{{ listItem.timestamp }}</span>
                </div>
              </div>
            </div>

            <!-- 7. Card -->
            <el-card 
              v-if="item.type === 'Card'" 
              shadow="hover" 
              class="a2ui-inner-card"
            >
              <template #header v-if="item.props.title">
                <div style="display: flex; justify-content: space-between; align-items: center;">
                  <span style="font-weight: bold; font-size: 16px;">{{ item.props.title }}</span>
                  <span v-if="item.props.subtitle" style="font-size: 12px; color: #909399; font-weight: normal;">{{ item.props.subtitle }}</span>
                </div>
              </template>
              
              <!-- ★ 修复点 1：独立渲染 Card 的 content，不再使用 v-else -->
              <!-- 这样，无论有没有 children，只要 content 存在就会显示 -->
              <div 
                v-if="item.props.content || item.props.description" 
                class="a2ui-card-desc markdown-body"
                style="margin-bottom: 15px;"
              >
                <div v-if="Array.isArray(item.props.content)">
                    <div v-for="(line, lIdx) in item.props.content" :key="lIdx" v-html="renderMarkdown(line)"></div>
                </div>
                <div v-else-if="item.props.content" v-html="renderMarkdown(item.props.content)"></div>
                <div v-else-if="item.props.description" v-html="renderMarkdown(item.props.description)"></div>
              </div>

              <!-- ★ 修复点 2：独立渲染 Card 的 children -->
              <div v-if="item.children && item.children.length > 0">
                 <!-- ★ 修改点：添加 :shared-form-data="formData" -->
                 <a2-u-i-renderer 
                    v-for="(child, ccIdx) in item.children" 
                    :key="ccIdx" 
                    :config="child"
                    :shared-form-data="formData"
                    @action="relayAction"
                 />
              </div>

              <div class="tags" v-if="item.props.tags" style="margin-top: 12px;">
                <el-tag v-for="tag in item.props.tags" :key="tag" size="default" effect="plain" style="margin-right: 6px;">
                  {{ tag }}
                </el-tag>
              </div>

              <div v-if="item.props.actions" class="a2ui-card-actions">
                <el-button 
                    v-for="(btn, bIdx) in item.props.actions"
                    :key="bIdx"
                    :type="bIdx === item.props.actions.length - 1 ? 'primary' : ''"
                    size="default"
                    @click="handleManualAction(btn.label, item.props.title)"
                >
                    {{ btn.label }}
                </el-button>
              </div>
            </el-card>

            <!-- 8. Button (Description 也支持 Markdown) -->
            <div 
              v-if="item.type === 'Button'" 
              :style="buttonStyle"
            >
              <el-button 
                v-if="item.props.description"
                :type="resolveBtnType(item.props)"
                @click="handleAction(item)" 
                :disabled="isSubmitted"
                size="large"
                style="height: auto; padding: 12px 20px; text-align: left; display: inline-flex; flex-direction: column; align-items: flex-start; line-height: 1.4; width: 100%;"
              >
                <span style="font-weight: 600; font-size: 15px;">{{ item.props.label }}</span>
                <span style="font-size: 12px; opacity: 0.8; font-weight: normal; margin-top: 4px;" v-html="renderMarkdown(item.props.description)"></span>
              </el-button>

              <el-button 
                v-else
                :type="resolveBtnType(item.props)" 
                @click="handleAction(item)" 
                :disabled="isSubmitted"
                size="large" 
                style="width: 100%; font-weight: 500;"
              >
                {{ item.props.label }}
              </el-button>
            </div>

            <!-- 9. Slider (滑块) -->
            <el-form-item 
              v-if="item.type === 'Slider'" 
              :label="item.props.label"
              style="margin-bottom: 15px; flex: 1; min-width: 200px;"
            >
              <div style="display: flex; align-items: center; width: 100%;">
                <el-slider 
                  v-model="formData[item.props.key]" 
                  :min="item.props.min || 0" 
                  :max="item.props.max || 100"
                  :step="item.props.step || 1"
                  show-input
                  size="default"
                  style="flex: 1; margin-right: 10px;"
                />
                <span v-if="item.props.unit" style="font-size: 12px; color: #909399;">{{ item.props.unit }}</span>
              </div>
            </el-form-item>

            <!-- 10. Switch (开关) -->
            <el-form-item 
              v-if="item.type === 'Switch'" 
              :label="item.props.label"
              style="margin-bottom: 15px;"
            >
              <el-switch 
                v-model="formData[item.props.key]" 
                :active-text="item.props.activeText || '开'"
                :inactive-text="item.props.inactiveText || '关'"
              />
            </el-form-item>

            <!-- 11. Radio (单选组) -->
            <el-form-item 
              v-if="item.type === 'Radio'" 
              :label="item.props.label"
              style="margin-bottom: 15px;"
            >
              <el-radio-group v-model="formData[item.props.key]">
                <el-radio 
                  v-for="(opt, oIdx) in item.props.options" 
                  :key="oIdx" 
                  :label="isObj(opt) ? opt.value : opt"
                  border
                >
                  {{ isObj(opt) ? opt.label : opt }}
                </el-radio>
              </el-radio-group>
            </el-form-item>

            <!-- 12. Checkbox (多选组) -->
            <el-form-item 
              v-if="item.type === 'Checkbox'" 
              :label="item.props.label"
              style="margin-bottom: 15px;"
            >
              <el-checkbox-group v-model="formData[item.props.key]">
                <el-checkbox 
                  v-for="(opt, oIdx) in item.props.options" 
                  :key="oIdx" 
                  :label="isObj(opt) ? opt.value : opt"
                >
                  {{ isObj(opt) ? opt.label : opt }}
                </el-checkbox>
              </el-checkbox-group>
            </el-form-item>

            <!-- 13. DatePicker (日期选择) -->
            <el-form-item 
              v-if="item.type === 'DatePicker'" 
              :label="item.props.label"
              style="margin-bottom: 15px;"
            >
              <el-date-picker
                v-model="formData[item.props.key]"
                :type="item.props.subtype || 'date'" 
                :placeholder="item.props.placeholder || '选择日期'"
                value-format="YYYY-MM-DD HH:mm:ss"
                style="width: 100%;"
              />
            </el-form-item>
            
            <!-- 14. Rate (评分) -->
            <el-form-item 
              v-if="item.type === 'Rate'" 
              :label="item.props.label"
              style="margin-bottom: 15px;"
            >
              <el-rate 
                v-model="formData[item.props.key]" 
                allow-half 
                show-text
                :texts="['极差', '失望', '一般', '满意', '惊喜']"
              />
            </el-form-item>

             <!-- 15. Alert (提示条) -->
             <div v-if="item.type === 'Alert'" style="margin-bottom: 15px; width: 100%;">
                <el-alert
                    :title="item.props.title"
                    :type="item.props.variant || 'info'"
                    :show-icon="item.props.showIcon !== false"
                    :closable="false"
                >
                    <template #default v-if="item.props.content">
                        <div v-html="renderMarkdown(item.props.content)"></div>
                    </template>
                </el-alert>
             </div>

            <!-- 16. Code (代码块 - 独立渲染，无额外 wrapper) -->
            <div 
              v-if="item.type === 'Code'" 
              class="a2ui-code-block"
            >
              <div class="code-header">
                <span class="lang-tag">{{ item.props.language || 'text' }}</span>
                <div class="copy-btn" @click="copyToClipboard(item.props.content, $event)">
                  <i class="fa-regular fa-copy"></i>
                  <span>copy</span>
                </div>
              </div>
              <div class="code-body">
                <pre><code>{{ item.props.content }}</code></pre>
              </div>
            </div>

            <!-- 17. Table (表格组件) -->
            <div 
              v-if="item.type === 'Table'" 
              class="a2ui-table-wrapper"
            >
              <div class="a2ui-table-scroll">
                <table class="a2ui-table">
                  <thead>
                    <tr>
                      <th v-for="(head, hIdx) in item.props.headers" :key="hIdx">
                        {{ head }}
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, rIdx) in item.props.rows" :key="rIdx">
                      <!-- 支持简单 HTML 或纯文本 -->
                      <td v-for="(cell, cIdx) in row" :key="cIdx" v-html="renderMarkdown(String(cell))"></td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <!-- 18. 朗读文本块 -->
            <div 
              v-if="item.type === 'TTSBlock'" 
              class="a2ui-tts-block"
              @click="handleTTS(item.props.content, item.props.voice)"
              title="点击播放语音"
            >
              <div class="tts-icon">
                <i class="fa-solid fa-volume-high"></i>
              </div>
              <div class="tts-body">
                <div class="tts-label" v-if="item.props.label">{{ item.props.label }}</div>
                <div class="tts-content markdown-body" v-html="renderMarkdown(item.props.content)"></div>
              </div>
              <div class="tts-action-hint">
                <i class="fa-solid fa-play"></i>
              </div>
            </div>

            <div 
              v-if="item.type === 'Audio'" 
              class="a2ui-audio-player"
              style="margin-bottom: 15px; width: 100%;"
            >
              <div v-if="item.props.title" style="font-weight: bold; margin-bottom: 5px; font-size: 14px;">
                {{ item.props.title }}
              </div>
              <audio controls style="width: 100%; height: 40px;" :src="item.props.src">
                您的浏览器不支持音频元素。
              </audio>
              <div v-if="item.props.description" style="font-size: 12px; color: #909399; margin-top: 4px;">
                {{ item.props.description }}
              </div>
            </div>

          </template>
        </div>
      </el-form>
    </div>
  `,
  props: {
    config: { type: Object, required: true, default: () => ({}) },
    sharedFormData: { type: Object, default: null } 
  },
  data() {
    return { internalFormData: {}, isSubmitted: false };
  },
  computed: {
    activeDownloadCount() {
        return this.downloads.filter(d => d.state === 'progressing').length;
    },
    formData() {
      return this.sharedFormData || this.internalFormData;
    },
    uiConfig() {
      if (Array.isArray(this.config)) return { children: this.config };
      return this.config || {};
    },
    isSelfContained() {
      return ['Card', 'Group', 'List', 'Divider'].includes(this.uiConfig.type);
    },
    normalizedChildren() {
        const conf = this.uiConfig;
        if (conf.children && Array.isArray(conf.children)) {
            return conf.children;
        }
        if (conf.type) {
            return [conf];
        }
        return [];
    },
    containerClass() {
      if (this.uiConfig.type === 'Group') {
        return 'a2ui-group-container';
      }
      return 'a2ui-form-container';
    },
    buttonStyle() {
      if (this.uiConfig.type === 'Group') {
        return { margin: '0 5px', flex: '1' };
      }
      return { textAlign: 'right', marginTop: '10px', width: '100%' };
    }
  },
  created() {
    this.normalizedChildren.forEach((child, idx) => {
      // 需要绑定数据的组件列表
      const formComponents = ['Input', 'Select', 'Slider', 'Switch', 'Radio', 'Checkbox', 'DatePicker', 'Rate'];
      
      if (formComponents.includes(child.type)) {
         const key = (child.props && child.props.key) || (child.type.toLowerCase() + '_' + idx);
         
         if (this.formData[key] === undefined) {
            // 根据组件类型初始化默认值
            if (child.type === 'Checkbox') {
                this.formData[key] = []; // 多选必须初始化为数组
            } else if (child.type === 'Slider' || child.type === 'Rate') {
                this.formData[key] = child.props.min || 0; // 数字类型
            } else if (child.type === 'Switch') {
                this.formData[key] = child.props.defaultValue || false; // 布尔类型
            } else {
                this.formData[key] = ''; // 字符串类型
            }
         }
      }
    });
  },
  methods: {
    resetForm() {
      // 定义递归函数：遍历所有层级寻找表单项
      const traverseAndReset = (items) => {
        if (!Array.isArray(items)) return;

        items.forEach(item => {
          // 递归：如果是容器组件 (Group, Card 等)，继续深入查找
          if (item.children && Array.isArray(item.children)) {
            traverseAndReset(item.children);
          }

          // 处理：如果是表单组件，执行重置
          const formComponents = ['Input', 'Select', 'Slider', 'Switch', 'Radio', 'Checkbox', 'DatePicker', 'Rate'];
          
          if (formComponents.includes(item.type)) {
             // 获取绑定的 key
             const key = (item.props && item.props.key);
             if (!key) return; // 忽略无 key 的组件
             
             // 根据组件类型恢复默认值
             if (item.type === 'Checkbox') {
                 this.formData[key] = []; // 多选 -> 空数组
             } else if (item.type === 'Slider' || item.type === 'Rate') {
                 this.formData[key] = item.props.min || 0; // 数字 -> 0
             } else if (item.type === 'Switch') {
                 this.formData[key] = item.props.defaultValue || false; // 开关 -> false
             } else {
                 this.formData[key] = ''; // 其他文本类 -> 空字符串
             }
          }
        });
      };

      // 从当前组件的根子节点开始递归
      traverseAndReset(this.normalizedChildren);

      // 重置提交状态
      this.isSubmitted = false;
      
      // 界面反馈
      if (typeof showNotification === 'function') {
          showNotification('已重置所有选项', 'success');
      }
    },
    handleTTS(text, voice) {
      // 尝试调用根组件的 ClickToListen 方法
      if (this.$root && typeof this.$root.ClickToListen === 'function') {
        this.$root.ClickToListen(text, voice);
      } else {
        console.warn('A2UI: 根实例上未找到 ClickToListen 方法。');
        this.$emit('action', `TTS播放请求: ${text}`); // 降级处理
      }
    },

    async copyToClipboard(text, event) {
      if (!text) return;
      try {
        await copyText(text);
        
        // 简单的交互反馈：修改按钮文字
        const btn = event.currentTarget;
        const originalHtml = btn.innerHTML;
        const span = btn.querySelector('span');
        if(span) span.innerText = 'Copied!';
        
        setTimeout(() => {
          btn.innerHTML = originalHtml;
        }, 2000);
        
        // 如果你有全局提示组件，也可以用：
        // showNotification('代码已复制', 'success');
      } catch (err) {
        console.error('复制失败:', err);
      }
    },

    // 渲染 Markdown 的核心方法
    renderMarkdown(text) {
        if (!text) return '';
        // S394：A2UI 组件的 markdown 出口统一净化（LLM/工具产物进 v-html）
        if (typeof md !== 'undefined' && md.render) {
            return window.sapSanitize(md.render(text));
        }
        // 兜底：如果没有 md，简单的换行处理
        return window.sapSanitize(text).replace(/\n/g, '<br>');
    },
    isObj(val) {
      return val && typeof val === 'object';
    },
    resolveBtnType(props) {
        if (props.variant === 'primary') return 'primary';
        if (props.variant === 'danger') return 'danger';
        return props.type || 'default';
    },
handleAction(item, extraValue) {
      // ... (保留之前的 Clear/Reset 拦截逻辑) ...
      if (item.props.action === 'clear' || item.props.action === 'reset') {
          if (this.sharedFormData) {
              this.$emit('action', '_A2UI_RESET_ALL_'); 
          } else {
              this.resetForm();
          }
          return; 
      }

      // ---------------------------------------------------------
      // ★ 常规业务逻辑 (Submit / Search)
      // ---------------------------------------------------------
      this.isSubmitted = true;
      let payload = item.props.label;
      
      if (item.props.action === 'search' && extraValue) {
          payload = `搜索：${extraValue}`;
      }
      else if (item.props.action === 'submit') {
        const formDataKeys = Object.keys(this.formData);
        
        // 场景A: 单字段表单，直接发送 "标签：值"
        if (formDataKeys.length === 1 && this.formData[formDataKeys[0]]) {
            const singleValue = this.formData[formDataKeys[0]];
            payload = `${item.props.label}：${singleValue}`;
        } 
        // 场景B: 多字段表单，发送汇总详情
        else {
            let details = [];
            const findFieldLabel = (nodes, targetKey) => {
                for (const node of nodes) {
                    if (node.props && node.props.key === targetKey) return node.props.label;
                    if (node.children) {
                        const found = findFieldLabel(node.children, targetKey);
                        if (found) return found;
                    }
                }
                return targetKey; 
            };

            for (const [key, val] of Object.entries(this.formData)) {
                 if (val === undefined || val === '' || val === null || (Array.isArray(val) && val.length === 0)) continue;
                 
                 const label = findFieldLabel(this.normalizedChildren, key);
                 let displayVal = val;
                 details.push(`${label}：${displayVal}`);
            }
            
            if (details.length > 0) {
                // ============================================================
                // ★ 修复重点在此处 ★
                // 原代码：payload = `表单提交：\n${details.join('\n')}`;
                // 修改为：将按钮名称 (item.props.label) 明确拼接到消息头部
                // ============================================================
                payload = `提交操作：${item.props.label}\n表单数据：\n${details.join('\n')}`;
            } else {
                // 如果表单全是空的，保留按钮名称
                payload = `${item.props.label} (空表单提交)`;
            }
        }
      } 
      else if (item.props.data) {
          payload = `选择操作：${item.props.label} (ID:${item.props.data})`;
      }
      
      // 发送最终 payload 给父级
      this.$emit('action', payload);
    },

    handleManualAction(actionName, title) {
        this.$emit('action', `选择了：${title} - ${actionName}`);
    },
    relayAction(payload) {
        // ★ 拦截特殊信号：_A2UI_RESET_ALL_
        if (payload === '_A2UI_RESET_ALL_') {
            if (this.sharedFormData) {
                // 我还是子组件，继续像接力棒一样往上传
                this.$emit('action', '_A2UI_RESET_ALL_');
            } else {
                // 我是根组件！终于传到我这了，执行清空
                this.resetForm();
            }
            return; // ★ 拦截结束，不触发 sendMessage
        }

        // 普通消息：直接透传给上一层，最终触发 handleA2UIAction
        this.$emit('action', payload);
    }
  }
};

const MAX_DISPLAY_LENGTH = 50000;   // 工具结果/错误信息前端显示截断长度
const MAX_RENDERED_BLOCKS = 60;
// ==========================================
// 2. 创建 Vue 应用
// ==========================================
const app = Vue.createApp({
  data() {
    return vue_data
  },
  // 在组件销毁时清除定时器
  beforeDestroy() {
    this.stopEdgeScroll();
    if (this.behaviorTimeTimer)   clearInterval(this.behaviorTimeTimer)
    if (this.behaviorNoInputTimer) clearInterval(this.behaviorNoInputTimer)
    if (this.vrmPollTimer) clearInterval(this.vrmPollTimer)
    clearInterval(this.behaviorCycleTimer);
    this.cycleTimers.forEach(timer => {
      if (timer) clearInterval(timer);
    });
    if (this.statusInterval) {
      clearInterval(this.statusInterval);
    }
    window.removeEventListener('keydown', this.handleKeyDown);
    window.removeEventListener('keyup', this.handleKeyUp);
    window.removeEventListener('resize', this.checkMobile);
    this.shouldReconnectWs = false; // 设置标志位
    this.stopDanmuProcessor(); // 停止弹幕处理器
    this.disconnectWebSocket();
  },
  async mounted() {
    try {
      // 只在 Electron 环境中注册全局快捷键
      if (isElectron && window.electronAPI?.onGlobalShortcutTriggered) {
          window.electronAPI.onGlobalShortcutTriggered(async () => {
            // 只有启用了 ASR 且模式为全局快捷键时才生效
            if (this.asrSettings.interactionMethod !== 'globalKeyTriggered') return;

            if (!this.isGlobalRecording) {
              // 第 1 次按下组合键：开始录音
              this.isGlobalRecording = true;
              await this.handlePttPress(); 
              // 可选：给个提示，让用户知道在后台录音开始了
              showNotification(this.t('globalRecordingStarted'), 'success')
            } else {
              // 第 2 次按下组合键：结束录音
              this.isGlobalRecording = false;
              await this.handlePttRelease(); 
            }
          });
        }

      // 只在 Electron 环境中注册 IPC 监听
      if (isElectron && window.electron && window.electron.ipcRenderer) {
          window.electron.ipcRenderer.on('trigger-search', (text) => {
              // 1. 将选中的文本填入地址栏变量
              this.urlInput = text;
              
              // 2. 直接调用你现有的回车处理逻辑
              // 这样就会完全复用你的正则判断、Google/Bing/Party 引擎选择逻辑
              this.handleUrlEnter();
          });
          // S240：标签条/会话列表右键菜单动作回传（菜单本体是主进程原生 Menu）
          window.electron.ipcRenderer.on('browser-tab-action', (payload) => {
              const { action, tabId } = payload || {};
              if (!action) return;
              if (action === 'close' || action === 'closeOthers' || action === 'closeLeft'
                  || action === 'closeRight' || action === 'closeAll') {
                  this.closeTabsAction(action, tabId);
              } else if (action === 'reload') {
                  this.tabReloadOne(tabId);
              } else if (action === 'copyUrl') {
                  this.tabCopyUrl(tabId);
              } else if (action === 'duplicate') {
                  this.tabDuplicate(tabId);
              } else if (action === 'devtools') {
                  // S379/S380：右键菜单 toggle DevTools（与工具栏/guest 回传共用 _toggleTabDevtools）
                  this._toggleTabDevtools(tabId);
              }
          });
          // S381：guest 内按 F12 由主进程 before-input-event 截胡后回传——切当前标签面板。
          // 焦点在网页里时宿主 window 收不到键（S380 preload 方案的根治替代）。
          window.electron.ipcRenderer.on('devtools-request', () => {
              if (this.activeMenu !== 'ai-browser') return;
              const tab = this.currentTab;
              if (!tab || !tab.url) return;
              this._toggleTabDevtools(tab.id);
          });
          window.electron.ipcRenderer.on('conversation-action', (payload) => {
              const { action, convId, groupId } = payload || {};
              if (action) this.handleConversationAction(action, convId, groupId);
          });
      }
      
      this.audioCtx = new (window.AudioContext || window.webkitAudioContext)({
        sampleRate: 24000
      });
      this.audioStartTime = this.audioCtx.currentTime;
      
      // 只在 Electron 环境中获取 app 路径
      let fileUrl = '';
      if (isElectron && window.electronAPI) {
        const appPath = await window.electronAPI.getAppPath();
        // 拼接路径： App根目录 + static/js/webview-preload.js
        const fullPath = await window.electronAPI.pathJoin(appPath, 'static', 'js', 'webview-preload.js');
        
        // 2. 转换为 file:// 协议 URL
        // 注意：Windows 下路径是反斜杠 \，需要替换为正斜杠 / 才能用于 URL
        fileUrl = 'file://' + (this.isWindows ? '/' : '') + fullPath.replace(/\\/g, '/');
        
        console.log('Webview Preload URL:', fileUrl); // 调试用
      }
      
      this.webviewPreloadPath = fileUrl;
      
    } catch (e) {
      console.error('获取 Preload 路径失败:', e);
    }

    // S227: 把重定向护栏开关同步到主进程（默认关；延迟再推一次以覆盖设置加载后的持久值）
    const _pushGuardFlag = () => {
      try {
        if (window.electronAPI && window.electronAPI.setGuardFlag) {
          window.electronAPI.setGuardFlag(this.chromeMCPSettings && this.chromeMCPSettings.guardRedirect === true);
        }
      } catch (e) {}
    };
    _pushGuardFlag();
    setTimeout(_pushGuardFlag, 2000);

    // S278：AI 浏览器行为策略同步主进程（同款双推：立即 + 设置加载后）
    const _pushBrowserPolicy = () => {
      try {
        if (window.electronAPI && window.electronAPI.setBrowserPolicy) {
          window.electronAPI.setBrowserPolicy(JSON.parse(JSON.stringify(this.browserPolicySettings || {})));
        }
      } catch (e) {}
    };
    _pushBrowserPolicy();
    setTimeout(_pushBrowserPolicy, 2000);

    window.handleToolApproval = (toolCallId, action) => {
        console.log('Global approval triggered:', toolCallId, action); // 调试日志
        this.processToolApproval(toolCallId, action);
    };
    
    // ★ 监听主进程发来的“开新标签”指令（仅 Electron）
    if (isElectron && window.electronAPI && window.electronAPI.onNewTab) {
        window.electronAPI.onNewTab((url) => {
            console.log('收到新标签页请求:', url);
            this.openUrlInNewTab(url);
        });
    }
    
    // 监听下载事件（仅 Electron）
    if (isElectron && window.downloadAPI) {
        window.downloadAPI.onDownloadStarted((data) => {
            console.log('🔥前端已收到下载任务:', data);
            // 新增下载项放到最前面
            this.downloads.unshift({
                ...data,
                state: 'progressing',
                receivedBytes: 0,
                progress: 0
            });
            // 自动打开下拉框提示用户 (可选)
            // this.showDownloadDropdown = true; 
        });

        window.downloadAPI.onDownloadUpdated((data) => {
            const item = this.downloads.find(d => d.id === data.id);
            if (item) {
                Object.assign(item, data); // 更新状态和进度
            }
        });

        window.downloadAPI.onDownloadDone((data) => {
            const item = this.downloads.find(d => d.id === data.id);
            if (item) {
                item.state = data.state;

                if (data.path) {
                    item.path = data.path; 
                }
                if (data.state === 'completed') {
                    item.progress = 1;
                    item.receivedBytes = item.totalBytes;
                }
            }
        });
    }
    
    await this.probeNode();
    await this.probeUv(); 
    await this.probeDocker();
    this.checkMobile();
    this.loadSherpaStatus();
    this.loadMossStatus();
    this.minilmModelStatus();
    window.addEventListener('resize', this.handleResize);
    
    if (isElectron) {
      this.checkServerPort();
    }
    
    window.addEventListener('keydown', this.handleKeyDown)
    window.addEventListener('keyup', this.handleKeyUp)
    window.addEventListener('resize', this.checkMobile);
    this.pollVRMStatus()   // 启动轮询
    
    if (isElectron) {
      this.isMac = window.electron.isMac;
      this.isWindows = window.electron.isWindows;
    }

    // S132/A13(c427eee9): 非 Windows 平台不提供 WSL 沙箱，误配置回退本地引擎
    if (!this.isWindows && this.CLISettings.engine === 'wsl') {
      this.CLISettings.engine = 'local';
    }

    this.initWebSocket();
    this.highlightCode();
    this.initDownloadButtons();
    
    if (isElectron) {
      // 检查更新
      this.checkForUpdates();
      // 监听更新事件
      window.electronAPI.onUpdateAvailable((_, info) => {
        this.updateAvailable = true;
        this.updateInfo = info;
        showNotification(this.t('updateAvailable'), 'info');
      });
      window.electronAPI.onUpdateNotAvailable(() => {
        this.updateAvailable = false;
        this.updateInfo = null;
      });
      window.electronAPI.onUpdateError((_, err) => {
        showNotification(err, 'error');
      });
      window.electronAPI.onDownloadProgress((_, progress) => {
        this.downloadProgress = progress.percent;
        this.updateIcon = 'fa-solid fa-spinner fa-spin';
      });
      window.electronAPI.onUpdateDownloaded(() => {
        this.updateDownloaded = true;
        this.updateIcon = 'fa-solid fa-rocket';
      });
    }
    
    this.$nextTick(() => {
      this.initPreviewButtons();
    });
    this.$nextTick(() => {               // 保证 DOM 已渲染
      document.addEventListener('click', this._toggleHighlight, false);
    });
    document.documentElement.setAttribute('data-theme', this.systemSettings.theme);
    
    if (isElectron) {
      window.stopQQBotHandler = this.requestStopQQBotIfRunning;
      window.stopFeishuBotHandler = this.requestFeishuBotStopIfRunning;
      window.stopWechatBotHandler = this.requestWechatBotStopIfRunning;
      window.stopDingtalkBotHandler = this.requestDingtalkBotStopIfRunning;
      window.stopDiscordBotHandler = this.requestDiscordBotStopIfRunning;
      window.stopTelegramBotHandler = this.requestTelegramBotStopIfRunning;
      window.stopXmppBotHandler = this.requestXmppBotStopIfRunning;
      window.stopSlackBotHandler = this.requestSlackBotStopIfRunning;
      window.stopWeComBotHandler = this.requestWeComBotStopIfRunning;
      window.electronAPI.onWindowState((_, state) => {
        this.isMaximized = state === 'maximized'
      });
    }
    
    this.initTTSWebSocket();
    if (isElectron) {
      window.aiBrowser = this;
      this.$nextTick(() => {
        this.generateQRCode(); // 生成二维码
      });
    }

    // S99: 冻结取证通道 B——长动画帧归因 + 主线程饥饿心跳（warn 不计 console.log 棘轮）。
    // 冻结结束后 long-animation-frame 自带肇事脚本归因（invoker+sourceLocation），
    // 直接打进控制台，无需 DevTools。
    try {
      if (typeof PerformanceObserver !== 'undefined') {
        let loafCount = 0;
        const loafObs = new PerformanceObserver((list) => {
          for (const e of list.getEntries()) {
            // S115: 阈值 500→400ms，流式期掉帧任务从此有名有姓。
            if ((e.duration || 0) < 400) continue;
            const scripts = (e.scripts || []).slice()
              .sort((a, b) => (b.duration || 0) - (a.duration || 0)).slice(0, 5).map((s) => {
                const loc = s.sourceLocation || {};
                const f = (loc.url || '').split('/').pop();
                return (s.invoker || '?') + '@' + f + ':' + (loc.lineNumber || '?') + '=' + Math.round(s.duration || 0) + 'ms';
              }).join(' | ');
            // S104 探针 v2: 帧相位分解（renderStart 前=脚本+微任务，后=渲染），
            // forcedSL=脚本强制同步布局合计；每 10 报带一次规模读数 dom/msgs 验证
            // 巨型 DOM/大列表假设。
            const pre = e.renderStart ? Math.round(e.renderStart - e.startTime) : Math.round(e.duration);
            const ren = e.renderStart ? Math.round(e.startTime + e.duration - e.renderStart) : 0;
            const forced = Math.round((e.scripts || []).reduce((a, s) => a + (s.forcedStyleAndLayoutDuration || 0), 0));
            let size = '';
            if (++loafCount % 10 === 1) {
              size = ' dom=' + document.getElementsByTagName('*').length +
                ' msgsDom=' + document.querySelectorAll('.message *').length +
                ' msgs=' + (this.messages ? this.messages.length : -1);
            }
            console.warn('[LongFrame] duration=' + Math.round(e.duration) + 'ms blocking=' + Math.round(e.blockingDuration || 0) +
              'ms phases[script=' + pre + 'ms render=' + ren + 'ms forcedSL=' + forced + 'ms]' + size +
              ' scripts=' + (scripts || '(无脚本归因，疑似原生/样式回归)') +
              ' typing=' + (this.isTyping ? 1 : 0) +
              ((window.__lateTimers && window.__lateTimers.length) ? ' timers[' + window.__lateTimers.slice(-2).join(' || ') + ']' : ''));
          }
        });
        loafObs.observe({ type: 'long-animation-frame', durationThreshold: 400 });
      }
    } catch (e) { console.warn('[LongFrame] observer 注册失败:', e && e.message); }
    // S99/S100: 饥饿心跳。除定时器外，keydown/mousemove 活动戳互补——泵外阻塞
    // （同步 IPC/存储锁类）连定时器一起冻结时，冻结期间按下的键在恢复瞬间补发，
    // 回调里的 gap 检测照样报出精确饥饿时长。
    // S182(P1): 后台节流误报修复——窗口隐藏后 Chromium 把定时器节流到约 1 次/分，
    // gap≈60s 曾被整夜误判为饥饿并每分钟触发一轮抓栈（实测 profile 98% idle）。
    // hidden 时只重置基线、按节流签名降级为 [TimerThrottle]；恢复可见先重置基线。
    try {
      let hbPrev = Date.now();
      let hbLastCapture = 0;
      const hbCheck = () => {
        const now = Date.now();
        const gap = now - hbPrev;
        if (document.hidden) {
          if (gap > 2000) console.info('[TimerThrottle] 后台节流间隙（非饥饿） ' + gap + 'ms');
          hbPrev = now;
          return;
        }
        if (gap > 2000) console.warn('[Starve] 主线程饥饿 ' + gap + 'ms');
        // S104: 饥饿 >2.5s 请主进程 Debugger.pause 当场抓栈（不受挂死看门狗阈值
        // 限制）。S182(P2): 冷却 30s→10 分钟且仅限可见态（hidden 分支已在上方
        // 短路，双保险）——抓栈+10s 采样本身是开销，宁可漏抓不可轰炸。
        if (gap > 2500 && now - hbLastCapture > 600000) {
          hbLastCapture = now;
          // S105: 双通道请抓——console 魔法行走已被证明能通的白名单转发；
          // preload/ipc 通道保留作第二腿（S104 单通道静默断裂全灭的教训）
          console.warn('[FreezeDiag] capture-requested');
          try { window.electron.requestFreezeCapture(); } catch (_) {}
        }
        hbPrev = now;
      };
      const hbTick = () => { hbCheck(); setTimeout(hbTick, 100); };
      setTimeout(hbTick, 100);
      window.addEventListener('keydown', hbCheck, { passive: true });
      window.addEventListener('mousemove', hbCheck, { passive: true, capture: true });
      // S182(P1): 回到前台的瞬间把基线对齐到当下，隐藏期节流间隙不结转成饥饿
      document.addEventListener('visibilitychange', () => { hbPrev = Date.now(); });
      // S105/S106: 抓取通道能力自检（进证据文件）——electron 整体缺失与
      // 函数缺失是两种故障，分开回显
      console.warn('[Probe] capture-channels electron=' + typeof window.electron +
        ' fn=' + (window.electron && typeof window.electron.requestFreezeCapture));
    } catch (_) {}
    // S104: 消息容器上翻到顶 → 显示窗口再放 30 条（capture 收所有滚动源，
    // 只对当前活跃页的 messagesContainer 生效）
    try {
      document.addEventListener('scroll', (e) => {
        const el = e.target;
        if (el && el === this.$refs.messagesContainer && el.scrollTop < 160) this.expandMsgWindow();
      }, { passive: true, capture: true });
    } catch (_) {}
    
    // 1. 时间触发器
    this.behaviorTimeTimer = setInterval(() => {
      if (!this.behaviorSettings.enabled) return
      const now = new Date()
      const hm = now.toLocaleTimeString('zh-CN', { hour12: false }) 
      const d  = now.getDay() 
      this.behaviorSettings.behaviorList.forEach(b => {
        // 关键改动：使用 isTargetPlatform 检查是否属于当前网页端(chat)任务
        if (!b.enabled || b.trigger.type !== 'time' || !this.isTargetPlatform(b, 'chat')) return
        const tv = b.trigger.time.timeValue
        const ds = b.trigger.time.days
        if (tv === hm) {
          if (ds.length === 0 || ds.includes(d)) {
            this.runBehavior(b)
            this.disableOnceBehavior(b)
          }
        }
      })
    }, 1000)

    // 2. 无输入触发器
    this.noInputSec = 0 
    this.behaviorNoInputTimer = setInterval(() => {
      if (!this.behaviorSettings.enabled) return
      this.behaviorSettings.behaviorList.forEach(b => {
        // 关键改动：检查平台
        if (!b.enabled || b.trigger.type !== 'noInput' || !this.isTargetPlatform(b, 'chat')) return
        const need = b.trigger.noInput.latency
        if (this.noInputFlag) {
          this.noInputSec++
          if (this.noInputSec >= need) {
            this.runBehavior(b)
            this.noInputSec = 0 
          }
        } else {
          this.noInputSec = 0
        }
      })
    }, 1000)

    // 3. 周期触发器
    this.behaviorCycleTimer = setInterval(() => {
      // 核心防御：层层判断
      if (!this.behaviorSettings) return;
      if (this.behaviorSettings.enabled !== true) return;
      if (!Array.isArray(this.behaviorSettings.behaviorList)) return;

      this.behaviorSettings.behaviorList.forEach((b, index) => {
        // 检查 b 及其 trigger 是否存在，防止读取 b.trigger.type 报错
        if (!b || !b.enabled || !b.trigger) return;
        
        // 只处理周期类型的任务
        if (b.trigger.type !== 'cycle') return;

        // 检查平台 (这里会调用上面的安全函数)
        if (!this.isTargetPlatform(b, 'chat')) return;

        // 确保存储定时器的数组存在
        if (!this.cycleTimers) this.cycleTimers = [];

        if (!this.cycleTimers[index]) {
          this.initCycleTimer(b, index);
        }
      });
    }, 1000);

    this.scanExtensions(); // 扫描扩展
    if (this.ttsSettings && this.ttsSettings.engine === 'systemtts') {
      this.fetchSystemVoices();
    }
    document.addEventListener('click', (e) => {
        const selector = document.querySelector('.engine-selector');
        if (selector && !selector.contains(e.target)) {
            this.showEngineDropdown = false;
        }
    });
    this.loadFavorites();

    const handleRemoteInstall = (data) => {
      // 1. 根据 type 自动切换菜单和子菜单
      if (data.type === 'mcp') {
          this.handleRemoteMCPInstall(data);
          return;
      }
      const { repo, type } = data;
      if (!repo) return;
      if (type === 'skill') {
        this.activeMenu = 'toolkit'; // 假设 Skills 在这个组
        this.subMenu = 'CLI';      // 切换到 Skills 子菜单
        this.activeCLITab = 'skills';
        this.newSkillUrl = repo;      
      } else {
        this.activeMenu = 'api-group';
        this.subMenu = 'extension';
        this.newExtensionUrl = repo;
      }

      // 2. 确认弹窗
      const confirmMsg = type === 'skill' 
        ? `${this.t('confirmInstallSkillFrom')}：\n${repo}`
        : `${this.t('confirmInstallExtensionFrom')}：\n${repo}`;

      this.$confirm(
        confirmMsg, 
        this.t('confirmInstall'), 
        { 
          confirmButtonText: this.t('confirm'), 
          cancelButtonText: this.t('cancel'),
          type: 'info' 
        }
      ).then(() => {
        // 3. 执行对应的安装方法
        if (type === 'skill') {
          this.installSkillFromGithub();
        } else {
          this.addExtension(); // 执行安装 Extension 的方法
        }
      }).catch(() => {
        console.log('用户取消了安装');
      });
    };

    // --- 挂载监听（仅 Electron）---
    if (isElectron && window.electronAPI) {
      // 软件运行中触发
      window.electronAPI.onRemoteInstall((payload) => {
        // 这里的 payload 包含 { repo, type }
        handleRemoteInstall(payload);
      });

      // 软件启动时检查
      setTimeout(async () => {
        const pendingData = await window.electronAPI.checkPendingInstall();
        if (pendingData) {
          handleRemoteInstall(pendingData);
        }
      }, 1000);
    }

    this.$nextTick(() => {
      setTimeout(() => {
        if (isElectron) {
          this.updateGlobalShortcut();
        }
      }, 1000); // 延迟 500ms 确保主进程完全 Ready
    });
  },
  beforeUnmount() {
    this.stopEdgeScroll();
    this.stopSkillsPolling();
    this.stopExtensionsPolling();
    clearInterval(this.nodeTimer);
    clearInterval(this.uvTimer); 
    if (window.electronAPI?.unregisterGlobalShortcut) {
      window.electronAPI.unregisterGlobalShortcut();
    }
    if (isElectron) {
      delete window.stopQQBotHandler;
      delete window.stopFeishuBotHandler;
      delete window.stopWechatBotHandler;
      delete window.stopDingtalkBotHandler;
      delete window.stopDiscordBotHandler;
      delete window.stopTelegramBotHandler;
      delete window.stopXmppBotHandler;
      delete window.stopSlackBotHandler;
      delete window.stopWeComBotHandler;
    }
    if (this.ttsWebSocket) {
      this.ttsWebSocket.close();
    }
    document.removeEventListener('click', this._toggleHighlight, false);
    window.removeEventListener('resize', this.handleResize);
    if (window.electronAPI && window.electronAPI.stopWorkspaceWatch) {
      window.electronAPI.stopWorkspaceWatch();
    }

  },
  watch: {
    // S106: 流式期常开 CPU profiler——卡顿中途抓栈结构性不可行（心跳本身被冻），
    // 改为主进程在流式窗口持续采样（魔法行走已证明能通的 console 通道）
    isTyping(v) {
      try { console.warn('[Probe] ' + (v ? 'stream-active' : 'stream-idle')); } catch (_) {}
      // S121: rAF 帧距探针——LongFrame(400ms) 盲区（<400ms 连帧掉帧）取证。
      // 流式期 rAF 逐帧记距，idle 时汇报一行 frames/p95/max（每轮一行，低频）。
      try {
        if (v) {
          window.__rafFrames = [performance.now()];
          const tick = () => {
            if (!this.isTyping) return;
            window.__rafFrames.push(performance.now());
            if (window.__rafFrames.length > 60000) window.__rafFrames.shift();
            window.__rafHandle = requestAnimationFrame(tick);
          };
          window.__rafHandle = requestAnimationFrame(tick);
        } else if (window.__rafHandle) {
          cancelAnimationFrame(window.__rafHandle);
          window.__rafHandle = 0;
          const ts = window.__rafFrames || [];
          if (ts.length > 10) {
            const d = [];
            for (let i = 1; i < ts.length; i++) d.push(ts[i] - ts[i - 1]);
            d.sort((a, b) => a - b);
            console.warn('[Perf] raf frames=' + ts.length +
              ' p95=' + Math.round(d[Math.floor(d.length * 0.95)]) + 'ms' +
              ' max=' + Math.round(d[d.length - 1]) + 'ms');
          }
        }
      } catch (_) {}
    },

    'CLISettings.cc_path': {
      handler(newPath) {
        // 单一 watcher：同时负责工作区文件监听与项目技能状态刷新
        // （历史上此处有两个同键 watcher，对象形被函数形静默覆盖，文件监听失效）
        if (newPath) {
          console.log('工作区路径更新，准备启动文件监听:', newPath);
          this.setupWorkspaceWatcher(newPath);
          this.fetchProjectSkillsStatus();
        } else if (window.electronAPI && window.electronAPI.stopWorkspaceWatch) {
          window.electronAPI.stopWorkspaceWatch();
        }
      },
      immediate: true
    },

    showHistorySidebar() {
      this.$nextTick(() => {
        // 如果侧边栏消失/出现，聊天区和侧边栏应该保持原有比例填满剩下空间
        this.updatePanelWidths();
      });
    },

    'asrSettings.interactionMethod': {
      handler() { this.updateGlobalShortcut(); }
    },
    'asrSettings.enabled': {
      handler() { this.updateGlobalShortcut(); }
    },

    sidePanelOpen(val) {
        if (!val && this.taskRefreshTimer) {
            clearInterval(this.taskRefreshTimer);
        } else if (val && this.activeSideView === 'tasks') {
            this.fetchTasks();
            this.taskRefreshTimer = setInterval(this.fetchTasks, 3000);
        }
    },
    'tempBehavior.trigger.cycle.cycleValue'(newVal) {
      if (newVal === '00:00:00') {
        this.tempBehavior.trigger.cycle.cycleValue = '00:00:01';
      }
    },
    activeMenu(newVal) {
      this.handleExtensionsPolling(newVal, this.subMenu);
      this.handleSkillsPolling(newVal, this.subMenu, this.activeCLITab);
      this.handleAutoLoadOnMenu(newVal, this.subMenu);
    },
    // 监听子菜单
    subMenu(newVal) {
      this.handleExtensionsPolling(this.activeMenu, newVal);
      this.handleSkillsPolling(this.activeMenu,newVal, this.activeCLITab);
      this.handleAutoLoadOnMenu(this.activeMenu, newVal);
    },
    // 监听 CLI 内部的 Tab
    activeCLITab(newVal) {
      this.handleSkillsPolling(this.activeMenu,this.subMenu, newVal);
    },
    'searchEngine': function(newVal) {
      if (newVal === 'party') {
        this.searchEngineplaceholder = this.t('searchWithParty')
      }else if (newVal === 'bing') {
        this.searchEngineplaceholder = this.t('searchWithBing')
      }else if (newVal === 'google') {
        this.searchEngineplaceholder = this.t('searchWithGoogle')
      }
    },
    currentTheme: {
      handler(newVal) {
        // 等待 DOM 更新，确保 CSS 变量已变更
        this.$nextTick(() => {
          // 遍历所有标签页，更新样式
          this.browserTabs.forEach(tab => {
            this.updateWebviewTheme(tab.id);
          });
        });
      },
      immediate: false // 初始化时不需要立即执行，因为 dom-ready 会处理
    },
    'ttsSettings.engine': function(newVal) {
      if (newVal === 'systemtts') {
        // 如果列表为空，则去获取
        if (this.systemVoices.length === 0) {
          this.fetchSystemVoices();
        }
      }
    },
    'readConfig.longText': {
      immediate: true,
      async handler(val) {          // ← 加 async
        await this.$nextTick();     // ← 保证组件完成上一轮渲染
        if (!val?.trim()) {
          this.clearSegments();
          return;
        }
        this.reSegment();
      }
    },
    selectedCodeLang() {
      this.highlightCode();
    },
    modelProviders: {
      deep: true,
      handler(newProviders) {
        const existingIds = new Set(newProviders.map(p => p.id));
        let mpDirty = false;  // S364b：本 watcher 是否改动了角色配置（原先靠 sync 无条件保存兜底，改条件化后需自标记）
        // 自动清理无效的 selectedProvider
        [this.settings, this.reasonerSettings,this.visionSettings,
          this.KBSettings,this.text2imgSettings,this.ccSettings,
          this.qcSettings,this.fastSettings
        ].forEach(config => {
          if (config.selectedProvider && !existingIds.has(config.selectedProvider)) {
            config.selectedProvider = null;
            // 可选项：同时重置相关字段
            config.model = '';
            config.base_url = '';
            config.api_key = '';
            mpDirty = true;
          }
          if (!config.selectedProvider && newProviders.length > 0) {
            config.selectedProvider = newProviders[0].id;
            mpDirty = true;
          }
        });
        if (mpDirty) this.autoSaveSettings();  // S364b：清理/自动选中是真实变化，落盘一次
        [this.settings, this.reasonerSettings,this.visionSettings,
          this.KBSettings,this.text2imgSettings,this.ccSettings,
          this.qcSettings,this.fastSettings
        ].forEach(config => {
          if (config.selectedProvider) this.syncProviderConfig(config);
        });
      }
    },
    'systemSettings.theme': {
      handler(newVal) {
        document.documentElement.setAttribute('data-theme', newVal);
        
        // 更新 mermaid 主题
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme : ['dark','midnight','neon'].includes(newVal) ? 'dark' : 'default'
        });

        // 完整的主题色映射
        const themeColors = {
          light: '#21859c',      // 默认
          dark: '#ee7e00',       // 橙色
          midnight: '#21859c',   // 午夜蓝
          desert: '#d98236',     // 沙漠黄
          neon: '#ff2d95' ,       // 霓虹粉
          marshmallow: '#f5a5c3',  // Marshmallow 粉色
          ink: '#2c3e50',        // 墨水蓝
          party: '#ed7d00',        // 派对黄
          rainbow: '#845ec2',        // 彩虹
        };

        // 获取当前主题色
        const themeColor = themeColors[newVal] || themeColors.light;
        const root = document.documentElement;

        // 设置主色及其衍生色（Element Plus 需要完整的色系）
        root.style.setProperty('--el-color-primary', themeColor);
        root.style.setProperty('--el-color-primary-light-9', this.colorBlend(themeColor, '#ffffff', 0.1));
        root.style.setProperty('--el-color-primary-light-8', this.colorBlend(themeColor, '#ffffff', 0.2));
        root.style.setProperty('--el-color-primary-light-7', this.colorBlend(themeColor, '#ffffff', 0.3));
        root.style.setProperty('--el-color-primary-light-6', this.colorBlend(themeColor, '#ffffff', 0.4));
        root.style.setProperty('--el-color-primary-light-5', this.colorBlend(themeColor, '#ffffff', 0.5));
        root.style.setProperty('--el-color-primary-light-4', this.colorBlend(themeColor, '#ffffff', 0.6));
        root.style.setProperty('--el-color-primary-light-3', this.colorBlend(themeColor, '#ffffff', 0.7));
        root.style.setProperty('--el-color-primary-light-2', this.colorBlend(themeColor, '#ffffff', 0.8));
        root.style.setProperty('--el-color-primary-light-1', this.colorBlend(themeColor, '#ffffff', 0.9));
        root.style.setProperty('--el-color-primary-dark-1', this.colorBlend(themeColor, '#000000', 0.3));
        root.style.setProperty('--el-color-primary-dark-2', this.colorBlend(themeColor, '#000000', 0.2));
        root.style.setProperty('--el-color-primary-dark-3', this.colorBlend(themeColor, '#000000', 0.1));

        // 强制刷新 Element Plus 主题
        if (window.__ELEMENT_PLUS_INSTANCE__) {
          window.__ELEMENT_PLUS_INSTANCE__.config.globalProperties.$ELEMENT.reload();
        }
      },
      immediate: true
    },
    'systemSettings.language': {
      handler(newVal) {
        if (this.isElectron) {
          window.electronAPI.sendLanguage(newVal);
        }
      },
      immediate: true
    },
    // ===== R2-1 外观包：背景图 / CSS 注入 / 全局与代码字号 =====
    'systemSettings.backgroundURL': {
      handler(newUrl) {
        if (newUrl) {
          document.body.style.backgroundImage = `url(${newUrl})`;
          document.body.style.backgroundSize = 'cover';
          document.body.style.backgroundPosition = 'center center';
          document.body.style.backgroundAttachment = 'fixed';
          document.body.classList.add('has-custom-bg');
        } else {
          document.body.style.backgroundImage = '';
          document.body.classList.remove('has-custom-bg');
        }
      },
      immediate: true
    },
    'systemSettings.customCSS': {
      handler(css) {
        let styleEl = document.getElementById('custom-css-injection');
        if (css) {
          if (!styleEl) {
            styleEl = document.createElement('style');
            styleEl.id = 'custom-css-injection';
            document.head.appendChild(styleEl);
          }
          styleEl.textContent = css;
        } else if (styleEl) {
          styleEl.remove();
        }
      },
      immediate: true
    },
    'systemSettings.fontScale': {
      handler(newVal) {
        const safe = Math.max(0.85, Math.min(1.5, Number(newVal) || 1));
        if (this.isElectron && window.electronAPI?.setZoomFactor) {
          try { window.electronAPI.setZoomFactor(safe); } catch (e) { document.documentElement.style.zoom = safe; }
        } else {
          document.documentElement.style.zoom = safe;
        }
        document.documentElement.style.setProperty('--app-zoom', String(safe));
      },
      immediate: true
    },
    'systemSettings.codeFontScale': {
      handler(newVal) {
        const safe = Math.max(0.83, Math.min(1.67, Number(newVal) || 1));
        document.documentElement.style.setProperty('--code-zoom', String(safe));
      },
      immediate: true
    },
  },
  computed: {

    selectedSoulxImage() {
      const imgs = (this.SoulxConfig && this.SoulxConfig.images) || [];
      return imgs.find(i => i.id === this.SoulxConfig.selectedImageId) || null;
    },

    // ===== R2-1 外观包：字号 px <-> scale 换算（基准 14px / 12px） =====
    currentFontPx() {
      return Math.round((Number(this.systemSettings.fontScale) || 1) * 14);
    },
    currentCodeFontPx() {
      return Math.round((Number(this.systemSettings.codeFontScale) || 1) * 12);
    },
    fontPxModel: {
      get() { return this.currentFontPx; },
      set(px) { this.handleFontScaleChange(px / 14); }
    },
    codeFontPxModel: {
      get() { return this.currentCodeFontPx; },
      set(px) { this.handleCodeFontScaleChange(px / 12); }
    },
    fontSizeOptions() {
      return [12, 13, 14, 15, 16, 17, 18, 19, 20, 21];
    },
    codeFontSizeOptions() {
      return [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20];
    },

    // ===== R2-5 vendor_params：供应商推荐参数 =====
    // 数据源=vendor_params.js 的 window.vendorSuggestedParams（静态字典，直读免挂载 data）
    mainVendorName() {
      if (!this.settings.selectedProvider) return null;
      const provider = this.modelProviders.find(p => p.id === this.settings.selectedProvider);
      return provider ? provider.vendor : null;
    },
    fastVendorName() {
      if (!this.fastSettings.selectedProvider) return null;
      const provider = this.modelProviders.find(p => p.id === this.fastSettings.selectedProvider);
      return provider ? provider.vendor : null;
    },
    mainSuggestedParams() {
      const vendor = this.mainVendorName;
      const dict = window.vendorSuggestedParams || {};
      if (!vendor || !dict[vendor]) return [];
      return dict[vendor].filter(p => !this.paramExistsInMain(p.name));
    },
    fastSuggestedParams() {
      const vendor = this.fastVendorName;
      const dict = window.vendorSuggestedParams || {};
      if (!vendor || !dict[vendor]) return [];
      return dict[vendor].filter(p => !this.paramExistsInFast(p.name));
    },

    // ✨ 新增：主页面扩展列表过滤逻辑 ✨
    filteredManageExtensions() {
      if (!this.searchManageExtensionQuery) {
        return this.extensions;
      }
      const query = this.searchManageExtensionQuery.toLowerCase();
      return this.extensions.filter(ext => {
        const matchName = ext.name && ext.name.toLowerCase().includes(query);
        const matchDesc = ext.description && ext.description.toLowerCase().includes(query);
        const matchAuthor = ext.author && ext.author.toLowerCase().includes(query);
        return matchName || matchDesc || matchAuthor; // 增加作者匹配
      });
    },

    // ✨ 新增：弹窗远程插件列表过滤逻辑 ✨
    filteredRemotePlugins() {
      if (!this.searchRemotePluginQuery) {
        return this.remotePlugins;
      }
      const query = this.searchRemotePluginQuery.toLowerCase();
      return this.remotePlugins.filter(plugin => {
        const matchName = plugin.name && plugin.name.toLowerCase().includes(query);
        const matchDesc = plugin.description && plugin.description.toLowerCase().includes(query);
        return matchName || matchDesc;
      });
    },

    // 动态返回过滤后的扩展列表
    filteredExtensions() {
      // 如果搜索框为空，直接返回原有的扩展列表
      if (!this.searchExtensionQuery) {
        return this.extensions; 
      }
      
      const query = this.searchExtensionQuery.toLowerCase();
      
      // 根据扩展的名称或描述进行模糊匹配
      return this.extensions.filter(ext => {
        const matchName = ext.name && ext.name.toLowerCase().includes(query);
        const matchDesc = ext.description && ext.description.toLowerCase().includes(query);
        return matchName || matchDesc;
      });
    },

  favoriteExtensions() {
    return this.extensions.filter(ext => this.favoriteExtensionIds.includes(ext.id));
  },

    // 动态过滤表格数据
    filteredAffectionData() {
      console.log("计算属性触发，当前数据长度:", this.affectionDataList.length);
      // 检查基础数据是否存在
      if (!this.affectionDataList || this.affectionDataList.length === 0) {
        return [];
      }
      
      // 如果没有搜索词，直接返回全量数组
      if (!this.affectionSearchQuery) {
        return this.affectionDataList;
      }
      
      const query = this.affectionSearchQuery.toLowerCase();
      return this.affectionDataList.filter(item => {
        // 确保 userName 存在再进行过滤
        return item.userName && item.userName.toLowerCase().includes(query);
      });
    },
    computedSkillsList() {
      const skillMap = new Map();
      
      // 1. 灌入全局技能
      this.skillsList.forEach(skill => {
        skillMap.set(skill.id, {
          ...skill,
          isGlobal: true,
          isProject: false
        });
      });

      // 2. 灌入项目技能 (补充全局没有的，或者标记项目存在的)
      this.projectSkillsDetails.forEach(skill => {
        if (skillMap.has(skill.id)) {
          skillMap.get(skill.id).isProject = true;
        } else {
          skillMap.set(skill.id, {
            ...skill,
            isGlobal: false,
            isProject: true
          });
        }
      });

      return Array.from(skillMap.values());
    },
    hasWorkspacePath() {
        return this.CLISettings && 
               this.CLISettings.cc_path && 
               this.CLISettings.cc_path.trim() !== '';
    },
    dynamicUserAgent() {
      // 1. 定义一个较新的 Chrome 版本号 (定期更新这个版本号可以保持最佳兼容性)
      // 目前 Chrome 124+ 是比较通用的
      const chromeVersion = '124.0.0.0'; 
      
      // 2. 基础模板
      const baseUA = `Mozilla/5.0 ({os_info}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${chromeVersion} Safari/537.36`;
      
      // 3. 获取当前平台
      // 在 Electron Renderer 中，通常可以通过 global.process 或 navigator 判断
      let platform = '';
      
      // 尝试使用 node 的 process.platform (最准确)
      if (typeof window.process !== 'undefined' && window.process.platform) {
        platform = window.process.platform;
      } else {
        // 降级方案：分析 navigator.userAgent
        const navUA = navigator.userAgent.toLowerCase();
        if (navUA.indexOf('mac') > -1) platform = 'darwin';
        else if (navUA.indexOf('win') > -1) platform = 'win32';
        else platform = 'linux';
      }

      // 4. 根据平台设置对应的 OS 信息
      let osInfo = '';
      switch (platform) {
        case 'darwin': // macOS
          // 模拟 macOS Intel/M1 通用标识
          osInfo = 'Macintosh; Intel Mac OS X 10_15_7';
          break;
        case 'win32': // Windows
          // 模拟 Windows 10/11 64位
          osInfo = 'Windows NT 10.0; Win64; x64';
          break;
        case 'linux': // Linux
          // 模拟标准 Linux x64
          osInfo = 'X11; Linux x86_64';
          break;
        default:
          // 默认回退到 Windows
          osInfo = 'Windows NT 10.0; Win64; x64';
      }

      // 5. 返回替换后的完整字符串
      return baseUA.replace('{os_info}', osInfo);
    },

    isCurrentTabFavorite() {
        // 如果没有当前标签或当前标签没有URL（比如是新标签页），返回 false
        if (!this.currentTab || !this.currentTab.url) return false;
        // 检查当前 URL 是否存在于收藏列表中
        return this.favorites.some(f => f.url === this.currentTab.url);
    },

    sidePanelText() {
      if (this.messages.length === 0) {
        return '';
      }
      
      // 过滤出所有助手消息并按时间倒序排列
      const assistantMessages = this.messages
        .filter(msg => msg.role === 'assistant')
        .reverse();
      
      // 找到第一个非空消息
      for (const msg of assistantMessages) {
        if (msg.pure_content && msg.pure_content.trim() !== '') {
          return msg.pure_content;
        }
      }
      
      // 如果没有找到符合条件的消息
      return '';
    },
    currentViewName() {
      return this.currentExtension ? this.currentExtension.name : this.t('defaultView');
    },
    /* 计算属性：默认模板 */
    defaultSidePanelHTML() {
      // 如果用户已给出自定义模板，就直接用
      if (this.sidePanelHTML) return this.sidePanelHTML;

      return `
        <div class="side-panel-default">
          <div class="side-panel-content markdown-body" v-data-mjx-disabled="true">
            ${this.formatMessage(this.sidePanelText)}
          </div>
        </div>`;
    },
    noInputFlag() {
      return !this.TTSrunning &&
             !this.ASRrunning &&
             !this.isInputting &&
             !this.isTyping &&
             !this.isOmniPlaying
    },
    // 计算处理百分比
    processingPercentage() {
      if (this.totalChunksCount === 0) return 0;
      return Math.round((this.audioChunksCount / this.totalChunksCount) * 100);
    },
    
    // 生成进度文本
    processingProgressText() {
      if (this.totalChunksCount === 0) return this.t('waiting');
      
      return `${this.audioChunksCount} / ${this.totalChunksCount} (${this.processingPercentage}%)`;
    },
    
    // 根据状态设置进度条颜色
    progressStatus() {
      if (this.isReadRunning || this.isConvertingAudio) {
        if (this.processingPercentage >= 90) return 'success';
        if (this.processingPercentage >= 50) return '';
        return 'exception';
      }
      return 'success';
    },

    allChecked: {
      get() {
        return this.textFiles.length > 0 && this.selectedFiles.length === this.textFiles.length;
      },
      set(val) {
        this.selectedFiles = val ? this.textFiles.map(f => f.unique_filename) : [];
      }
    },
    indeterminate() {
      return (
        this.selectedFiles.length > 0 &&
        this.selectedFiles.length < this.textFiles.length
      );
    },
    // 图片全选状态
    allImagesChecked: {
      get() {
        return this.imageFiles.length > 0 && 
              this.selectedImages.length === this.imageFiles.length
      },
      set(val) {
        this.selectedImages = val 
          ? this.imageFiles.map(i => i.unique_filename) 
          : []
      }
    },
    
    // 图片半选状态：选中数量大于0且小于总数
    indeterminateImages() {
      return (
        this.selectedImages.length > 0 &&
        this.selectedImages.length < this.imageFiles.length
      );
    },

    // 视频全选状态
    allVideosChecked: {
      get() {
        return this.videoFiles.length > 0 && 
              this.selectedVideos.length === this.videoFiles.length
      },
      set(val) {
        this.selectedVideos = val 
          ? this.videoFiles.map(v => v.unique_filename) 
          : []
      }
    },
    // 全选框的半选状态
    indeterminateVideos() {
      return (
        this.selectedVideos.length > 0 &&
        this.selectedVideos.length < this.videoFiles.length
      );
    },
    sidebarStyle() {
      return {
        width: this.isMobile ? 
          (this.sidebarVisible ? '200px' : '0') : 
          (this.isCollapse ? '64px' : '200px')
      }
    },
    filteredSeparators() {
      const current = this.qqBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    filteredClaudeModelProviders() {
      let vendors = ["Anthropic", "Deepseek", "siliconflow", "ZhipuAI", "moonshot", "aliyun", "modelscope","302.AI","MiMo","newapi","Ollama"];
      // this.modelProviders中，vendor在vendors中的，添加到filteredClaudeModelProviders
      return this.modelProviders.filter((item) => vendors.includes(item.vendor));
    },

    // 计算属性，判断配置是否有效
    isQQBotConfigValid() {
        return this.qqBotConfig.appid && this.qqBotConfig.secret;
    },
    isfeishuBotConfigValid() {
      return this.feishuBotConfig.appid && this.feishuBotConfig.secret;
    },
    filteredFeishuSeparators() {
      const current = this.feishuBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    isWechatBotConfigValid() {
      // 微信 SDK 原生扫码，无需类似 APP ID/Secret 的强制输入限制
      return true; 
    },
    filteredWechatSeparators() {
      const current = this.wechatBotConfig.separators || [];
      const defaults = this.defaultSeparators ||[];
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...defaults, ...custom];
    },

      isWeComBotConfigValid() {
        return this.weComBotConfig.bot_id && this.weComBotConfig.secret;
      },
      filteredWeComSeparators() {
        // 逻辑与飞书完全相同（原版漏抄 custom 计算=调用即 ReferenceError）
        const current = this.weComBotConfig.separators || [];
        const defaults = this.defaultSeparators || [];
        const custom = current
          .filter(s => !defaults.some(d => d.value === s))
          .map(s => ({
            label: `(${this.formatSeparator(s)})`,
            value: s
          }));
        return [...this.defaultSeparators, ...custom];
      },

  // 校验配置是否填写完整
  isdingtalkBotConfigValid() {
    return this.dingtalkBotConfig.appKey && this.dingtalkBotConfig.appSecret;
  },
  
  // 处理分隔符列表展示
  filteredDingtalkSeparators() {
    const current = this.dingtalkBotConfig.separators || [];
    const defaults = this.defaultSeparators || []; // 假设你有默认分隔符定义
    const custom = current
      .filter(s => !defaults.some(d => d.value === s))
      .map(s => ({
        label: `(${this.formatSeparator(s)})`,
        value: s
      }));
    return [...defaults, ...custom];
  },
    isTelegramBotConfigValid() {
      return this.telegramBotConfig.bot_token;
    },
    isXmppBotConfigValid() {
      return !!(this.xmppBotConfig.bot_username && this.xmppBotConfig.bot_password && this.xmppBotConfig.domain);
    },
    filteredXmppSeparators() {
      const current = this.xmppBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    filteredTelegramSeparators() {
      const current = this.telegramBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    isDiscordBotConfigValid() {
      return !!this.discordBotConfig.token;
    },
    filteredDiscordSeparators() {
      const current = this.discordBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    isSlackBotConfigValid() {
      // Slack 需要同时拥有这两个 token 才能运行
      return !!this.slackBotConfig.bot_token && !!this.slackBotConfig.app_token;
    },
    filteredSlackSeparators() {
      const current = this.slackBotConfig.separators;
      const defaults = this.defaultSeparators;
      const custom = current
        .filter(s => !defaults.some(d => d.value === s))
        .map(s => ({
          label: `(${this.formatSeparator(s)})`,
          value: s
        }));
      return [...this.defaultSeparators, ...custom];
    },
    // isWXBotConfigValid() {
    //     return this.WXBotConfig.nickNameList && this.WXBotConfig.nickNameList.length > 0;
    // },
    isLiveConfigValid() {
        if (this.liveConfig.bilibili_enabled) {
            // if(this.liveConfig.bilibili_type === 'web'){
            //     return this.liveConfig.bilibili_room_id && this.liveConfig.bilibili_room_id.trim() !== '';
            // }
            // else if(this.liveConfig.bilibili_type === 'open_live'){
                return this.liveConfig.bilibili_ACCESS_KEY_ID !== '' &&
                this.liveConfig.bilibili_SECRET_ACCESS_KEY !== '' &&
                this.liveConfig.bilibili_APP_ID !== '' &&
                this.liveConfig.bilibili_ROOM_OWNER_AUTH_CODE !== '';
            // }
        }
        else if (this.liveConfig.youtube_enabled) {
          return this.liveConfig.youtube_video_id !== '' &&
          this.liveConfig.youtube_api_key !== '';
        }
        else if (this.liveConfig.twitch_enabled) {
          return this.liveConfig.twitch_channel !== '' &&
          this.liveConfig.twitch_access_token !== '';
        }
        return false;
    },
    updateButtonText() {
      if (this.updateDownloaded) return this.t('installNow');
      if (this.downloadProgress > 0) return this.t('downloading');
      return this.t('updateAvailable');
    },
    allItems() {
      return [
        ...this.files.map(file => ({ ...file, type: 'file' })),
        ...this.images.map(image => ({ ...image, type: 'image' }))
      ];
    },
    sortedConversations() {
      return [...this.conversations].sort((a, b) => b.timestamp - a.timestamp);
    },
    filteredConversations() {
        const keyword = (this.searchKeyword || '').toLowerCase();
        // 1. 确保 conversations 存在且是数组
        if (!Array.isArray(this.conversations)) return [];

        return [...this.conversations]
            .filter(conv => {
                if (!conv) return false;
                // 2. 安全检查 title
                const titleMatch = (conv.title || '').toLowerCase().includes(keyword);
                
                // 3. 【核心修复】安全检查 messages 数组及其内容
                const contentMatch = (conv.messages || []).some(msg => 
                    msg && msg.content && String(msg.content).toLowerCase().includes(keyword)
                );
                
                return titleMatch || contentMatch;
            })
            .sort((a, b) => (b.timestamp || 0) - (a.timestamp || 0));
    },
    groupedFilteredConversations() {
      const groups = Array.isArray(this.conversationGroups) ? this.conversationGroups : [];
      const conversations = Array.isArray(this.filteredConversations) ? this.filteredConversations : [];
      const keyword = (this.searchKeyword || '').trim().toLowerCase();

      return groups
        .map(group => ({
          ...group,
          conversations: conversations.filter(conv => (conv.groupId || 'default') === group.id)
        }))
        .filter(group => {
          if (!keyword) return true;
          return group.conversations.length > 0 || (group.name || '').toLowerCase().includes(keyword);
        });
    },
    iconClass() {
      return this.isExpanded ? 'fa-solid fa-compress' : 'fa-solid fa-expand';
    },
    hasEnabledA2AServers() {
      return Object.values(this.a2aServers).some(server => server.enabled);
    },
    hasEnabledLLMTools() {
      return this.llmTools.some(tool => tool.enabled);
    },
    hasEnabledKnowledgeBases() {
      return this.knowledgeBases.some(kb => kb.enabled)
    },
    hasEnabledMCPServers() {
      // 检查this.mcpServers中的sever中是否有disable为false的
      return Object.values(this.mcpServers).some(server => !server.disabled);
    },
    hasEnabledHttpTools() {
      return this.customHttpTools.some(tool => tool.enabled);
    },
    hasEnabledComfyUI() {
      return this.workflows.some(tool => tool.enabled);
    },
    hasEnabledStickerPacks() {
      return this.stickerPacks.some(pack => pack.enabled);
    },
    hasFiles() {
      return this.files.length > 0
    },
    hasImages() {
      return this.images.length > 0
    },
    formValid() {
      return !!this.newLLMTool.name && !!this.newLLMTool.type
    },
    isEditingBehavior() {
      return this.currentBehaviorIndex !== -1;
    },
    defaultBaseURL() {
      switch(this.newLLMTool.type) {
        case 'openai': 
          return 'https://api.openai.com/v1'
        case 'ollama':
          return this.isdocker ? 
            'http://host.docker.internal:11434' : 
            'http://127.0.0.1:11434'
        default:
          return ''
      }
    },
    defaultApikey() {
      switch(this.newLLMTool.type) {
        case 'ollama':
          return 'ollama'
        default:
          return ''
      }
    },
    validProvider() {
      if (!this.newProviderTemp.vendor) return false
      if (this.newProviderTemp.vendor === 'custom' || this.newProviderTemp.vendor === 'customAnthropic' || this.newProviderTemp.vendor === 'OpenAIResponses') {
        return this.newProviderTemp.url.startsWith('http')
      }
      return true
    },
    vendorOptions() {
      return this.vendorValues.map(value => ({
        label: this.t(`vendor.${value}`), // 使用统一的翻译键
        value
      }));
    },
  // 新增：根据搜索词和分类过滤后的供应商列表
  filteredVendorOptions() {
    return this.vendorOptions.filter(item => {
      // 1. 搜索过滤 (不区分大小写匹配 value 或 翻译后的 label)
      const keyword = this.searchQuery.toLowerCase();
      const matchSearch = 
        item.value.toLowerCase().includes(keyword) || 
        item.label.toLowerCase().includes(keyword);

      // 2. 分类过滤
      const isLocal = this.localVendors.includes(item.value);
      let matchCategory = true;
      
      if (this.activeCategory === 'local') {
        matchCategory = isLocal;
      } else if (this.activeCategory === 'cloud') {
        matchCategory = !isLocal;
      }

      // 同时满足搜索和分类条件
      return matchSearch && matchCategory;
    });
  },

    // A5 日记本：按时间倒序 + 搜索过滤
    filteredDiaryEntries() {
      let list = Array.isArray(this.diaryEntries) ? this.diaryEntries.slice() : [];
      list.sort((a, b) => new Date(b.time) - new Date(a.time));
      if (this.diarySearchQuery) {
        const q = this.diarySearchQuery.toLowerCase();
        list = list.filter(e =>
          (e.content && e.content.toLowerCase().includes(q)) ||
          (e.title && e.title.toLowerCase().includes(q)) ||
          (e.type && e.type.toLowerCase().includes(q))
        );
      }
      return list;
    },
    // S447：分页切片（页码越界自动钳制，搜索过滤变化无需手动重置也不空白）
    pagedDiaryEntries() {
      const list = this.filteredDiaryEntries || [];
      const pages = Math.max(1, Math.ceil(list.length / this.diaryPageLimit));
      const p = Math.min(Math.max(0, this.diaryPage), pages - 1);
      return list.slice(p * this.diaryPageLimit, (p + 1) * this.diaryPageLimit);
    },
    // A5 日记触发间隔范围（供 el-slider range 双向绑定）
    diaryIntervalRange: {
      get() {
        return [this.diarySettings.minMinutes, this.diarySettings.maxMinutes];
      },
      set(val) {
        if (!Array.isArray(val)) return;
        this.diarySettings.minMinutes = val[0];
        this.diarySettings.maxMinutes = val[1];
        this.autoSaveSettings();
      }
    },

    MCPvendorOptions() {
      return this.MCPvendorValues.map(value => ({
        label: this.t(`MCPvendor.${value}`), // 使用统一的翻译键
        value
      }));
    },
    PromptOptions() {
      return this.promptValues.map(value => ({
        label: this.t(`prompt.${value}`), // 使用统一的翻译键
        value
      }));
    },
    CardOptions() {
      return this.cardValues.map(value => ({
        label: this.t(`card.${value}`), // 使用统一的翻译键
        value
      }));
    },
    themeOptions() {
      return this.themeValues.map(value => ({
        label: this.t(`theme.${value}`),
        value // 保持原始值（推荐）
      }));
    },
    hasAgentChanges() {
      return this.mainAgent !== 'super-model' || 
        Object.values(this.agents).some(a => a.enabled)
    },
    // 获取所有唯一的语言
    uniqueLanguages() {
      const languages = [...new Set(this.edgettsvoices.map(voice => voice.language))];
      return languages.sort();
    },
    
    // 根据选择的语言获取可用的性别
    uniqueGenders() {
      const voicesForLanguage = this.edgettsvoices.filter(voice => 
        voice.language === this.edgettsLanguage
      );
      const genders = [...new Set(voicesForLanguage.map(voice => voice.gender))];
      return genders.sort();
    },
    
    // 根据选择的语言和性别过滤语音
    filteredVoices() {
      return this.edgettsvoices.filter(voice => 
        voice.language === this.edgettsLanguage && 
        voice.gender === this.edgettsGender
      );
    },
    uniqueNewLanguages() {
      const languages = [...new Set(this.edgettsvoices.map(voice => voice.language))];
      return languages.sort();
    },
    uniqueNewGenders() {
      const voicesForLanguage = this.edgettsvoices.filter(voice => 
        voice.language === this.newTTSConfig.edgettsLanguage
      );
      const genders = [...new Set(voicesForLanguage.map(voice => voice.gender))];
      return genders.sort();
    },
    filteredNewVoices() {
      return this.edgettsvoices.filter(voice => 
        voice.language === this.newTTSConfig.edgettsLanguage && 
        voice.gender === this.newTTSConfig.edgettsGender
      );
    },
    selectedVendor() {
      return this.modelProviders.find(
        p => p.id === this.settings.selectedProvider
      );
    },
    currentTab() {
        return this.browserTabs.find(t => t.id === this.currentTabId);
    },
    allItems() {
      // 1. 文档类
      const filesWithType = (this.files || []).map(f => ({
        ...f,
        uiCategory: 'file' // 改个名字，避免跟 file.type 冲突
      }));

      // 2. 视觉类（包含图片和视频）
      const visualsWithType = (this.images || []).map(img => ({
        ...img,
        uiCategory: 'image' 
      }));

      return [...filesWithType, ...visualsWithType];
    },
    hasAttachments() {
      return this.allItems && this.allItems.length > 0;
    },
  },
  methods: {
    ...vue_methods,
  },
  directives: {
    morph: {
      mounted(el, binding, vnode) {
        const vm = binding.instance;
        el._pending = null;
        el._timer = 0;
        el._lastRun = 0;
        el._minInterval = 0;
        el._render = (content) => {
          // S92: 记录上轮 formatMessage+morph 耗时，超预算则本实例自动降频
          const t0 = performance.now();
          const html = vm.formatMessage(content, -1);
          const wrapper = document.createElement('div');
          wrapper.innerHTML = html;
          morphdom(el, wrapper, {
              childrenOnly: true,
              onBeforeElUpdated: (fromEl, toEl) => {
                  if (fromEl.tagName === 'PRE' && fromEl.isEqualNode(toEl)) return false;
                  return true;
              }
          });
          el._minInterval = (performance.now() - t0) > 50 ? 150 : 0;
          if (vm && typeof vm.requestScrollToBottom === 'function') {
              vm.requestScrollToBottom();
          } else if (vm && typeof vm.scrollToBottom === 'function') {
              vm.scrollToBottom();
          }
        };
        el._flush = () => {
          el._timer = 0;
          const now = performance.now();
          const wait = Math.max(0, el._minInterval - (now - el._lastRun));
          if (wait > 0) { el._timer = setTimeout(el._flush, wait); return; }
          if (el._pending === null) return;
          const content = el._pending;
          el._pending = null;
          el._lastRun = now;
          el._render(content);
        };
        // S92: rAF 合帧——同帧多次 token 变更只渲染最新值
        el._schedule = (content) => {
          el._pending = content;
          if (el._timer) return;
          el._timer = requestAnimationFrame(el._flush);
        };
        el._schedule(binding.value);
      },
      updated(el, binding) {
        if (binding.value !== binding.oldValue) {
           el._schedule(binding.value);
        }
      },
      unmounted(el) {
        if (el._timer) { cancelAnimationFrame(el._timer); clearTimeout(el._timer); el._timer = 0; }
        el._pending = null;
      }
    }
},
  created() {
      if (this.browserTabs.length > 0) {
          this.currentTabId = this.browserTabs[0].id;
      }
      this.scrollInterval = null;
  },
});

// FontAwesome 图标映射
const NOTIFICATION_ICONS = {
    success: 'fa-solid fa-circle-check',
    error: 'fa-solid fa-circle-xmark',
    warning: 'fa-solid fa-triangle-exclamation',
    info: 'fa-solid fa-circle-info'
};

let notificationTimeout;

function showNotification(message, type = 'success', title = '') {
    // 移除旧通知 (单例模式，避免右上角堆叠过多)
    const existingNotification = document.querySelector('.notification');
    if (existingNotification) {
        existingNotification.remove();
        clearTimeout(notificationTimeout);
    }

    const iconClass = NOTIFICATION_ICONS[type] || NOTIFICATION_ICONS.info;
    const duration = (type === 'error'|| type === 'warning') ? 5000 : 3000;

    const notification = document.createElement('div');
    notification.className = `notification ${type}`;
    
    // S394：title/message 可携带后端回显/注入内容，进 innerHTML 前净化
    const _st = window.sapSanitize ? window.sapSanitize(title || '') : String(title || '');
    const _sm = window.sapSanitize ? window.sapSanitize(message || '') : String(message || '');
    notification.innerHTML = `
        <div class="notif-icon-box">
            <i class="${iconClass}"></i>
        </div>
        <div class="notif-content">
            ${title ? `<div class="notif-title">${_st}</div>` : ''}
            <div class="notif-desc" style="${!title ? 'color: var(--el-text-color-primary);' : ''}">${_sm}</div>
        </div>
        <div class="notif-progress" style="transition-duration: ${duration}ms"></div>
    `;

    document.body.appendChild(notification);
    
    // 强制重绘
    void notification.offsetWidth;

    requestAnimationFrame(() => {
        notification.classList.add('show');
    });

    notificationTimeout = setTimeout(() => {
        notification.classList.remove('show');
        notification.classList.add('hide');
        setTimeout(() => {
            if (notification.parentNode) notification.remove();
        }, 400); 
    }, duration);
}

// 兼容旧代码调用方式 (如果你的代码里只传了 message)
// showNotification("保存成功"); -> 默认为 success
// showNotification("保存失败", "error");
function removeNonAsciiTags(html) {
  // 匹配所有标签（包括开始标签和结束标签）
  // 例如：<旁白> 和 </旁白>
  const regex = /<\/?([^\s>]+)[^>]*>/g;
  
  return html.replace(regex, (match, tagName) => {
    // 检查标签名是否包含非 ASCII 字符
    const hasNonAscii = [...tagName].some(char => char.charCodeAt(0) > 127);
    
    // 如果标签名包含非 ASCII 字符，删除标签（但保留内容）
    if (hasNonAscii) {
      return '';
    }
    
    // 否则，保留标签
    return match;
  });
}

// 修改图标注册方式（完整示例）
app.use(ElementPlus);

// ==========================================
// ★ 修改点：注册 A2UI 组件
// ==========================================
app.component('a2-u-i-renderer', A2UIRendererComponent);

// 正确注册所有图标（一次性循环注册）
for (const [key, component] of Object.entries(ElementPlusIconsVue)) {
  app.component(key, component)
}

// 挂载应用（F3：外置页面模板注入完成后挂载；无模板装载器的页面直接挂载）
// S107/S108 临时取证（凶手落网后拆）：flush 频率+热点组件普查+root 自激侦测。
// ElButton 20.9万更新/5s 而业务代码自耗≈0=纯框架空转；root 速率单列区分
// "根组件自激渲染循环(S96 家族)"与"el-popper 链自更新风暴"，自激即自动抓栈。
(function () {
  const buckets = {};
  const suspects = {};
  let rootCount = 0;
  let lastReport = Date.now();
  let lastCapture = 0;
  const ctxOf = (el) => {
    try {
      const out = [];
      let cur = el && el.parentElement;
      for (let d = 0; cur && out.length < 4 && d < 8; d++, cur = cur.parentElement) {
        const cl = cur.classList && cur.classList.length ? '.' + cur.classList[0] : (cur.id ? '#' + cur.id : '');
        if (cl) out.push(cl);
      }
      return out.join('>');
    } catch (_) { return '?'; }
  };
  const compChain = (vm) => {
    const out = [];
    let i = vm.$;
    for (let d = 0; i && d < 5; d++, i = i.parent) {
      out.push((i.type && (i.type.name || i.type.__name)) || '?');
    }
    return out.join('<');
  };
  app.mixin({
    updated() {
      let n = 'root';
      const isRoot = this.$root === this;
      if (isRoot) rootCount++;
      try { n = (this.$ && this.$.type && (this.$.type.name || this.$.type.__name)) || (this.$options && this.$options.name) || 'root'; } catch (_) {}
      buckets[n] = (buckets[n] || 0) + 1;
      // S119: 哨兵阈值 300→1200（历史风暴 3-8 万仍远超，真实循环照样点名）
      if (buckets[n] > 1200) {
        if (!suspects[n]) suspects[n] = [];
        if (suspects[n].length < 3) {
          // S111-S113: 组件链 @ DOM 链 @ outerHTML 原形；弹层实例附内容文本=功能名
          let tag = compChain(this) + ' @ ' + ctxOf(this.$el);
          try { tag += ' # ' + (this.$el && this.$el.outerHTML || '').replace(/\s+/g, ' ').slice(0, 90); } catch (_) {}
          if (n.indexOf('Popper') >= 0 || n.indexOf('Tooltip') >= 0 || n.indexOf('Dropdown') >= 0) {
            try { tag += ' "' + (this.$el && this.$el.textContent || '').trim().slice(0, 20) + '"'; } catch (_) {}
          }
          suspects[n].push(tag);
        }
      }
      const now = Date.now();
      if (now - lastReport > 5000) {
        let total = 0;
        for (const k in buckets) total += buckets[k];
        // S114 追赶仪表：接收-落账字符差（>0=显示落后于后端）
        let pend = 0;
        try { pend = (this.$root._streamRecvChars || 0) - (this.$root._streamFlushChars || 0); } catch (_) {}
        // S119 收尾票：哨兵模式——默认静默（历史基线 70-210/5s），仅异常超阈发声。
        if (total > 800 || pend >= 25) {
          const top = Object.keys(buckets).sort((a, b) => buckets[b] - buckets[a]).slice(0, 5)
            .map((k) => k + 'x' + buckets[k]).join(' ');
          console.warn('[Perf!] updates/5s=' + total + ' root=' + rootCount + '/5s pending=' + pend + ' top=' + top);
          const sus = Object.keys(suspects).map((k) => k + '{' + suspects[k].join(' | ') + '}').join(' ');
          if (sus) console.warn('[Perf] loop-suspect ' + sus);
          // S108: root>150/5s=调度器自激（正常 12Hz×5=60 封顶）→ 当场抓栈点名触发者
          if (rootCount > 150 && now - lastCapture > 60000) {
            lastCapture = now;
            console.warn('[FreezeDiag] capture-requested');
          }
        }
        for (const k in buckets) delete buckets[k];
        for (const k in suspects) delete suspects[k];
        rootCount = 0;
        lastReport = now;
      }
    },
  });
})();

const __mountApp = () => app.mount('#app');
if (window.__templatesReady) {
  window.__templatesReady.then(__mountApp);
} else {
  __mountApp();
}
