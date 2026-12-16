/* Local desktop companion. No native message composition or sending. */
(function (global) {
  'use strict';
  const clampDays = value => Math.max(1, Math.min(7, Math.round(Number(value) || 3)));
  const isNode = typeof module !== 'undefined' && module.exports;
  const { createDaily, tabs, UiIcon, reminders } = isNode ? require('./daily.js') : global.TuanDaily;
  const { createDrafts } = isNode ? require('./draft-sessions.js') : global.TuanDrafts;
  const { createHistory, HistoryView } = isNode ? require('./history.js') : global.TuanHistory;
  const { LittleFriend, FriendColors } = isNode ? require('./companions.js') : global.TuanFriends;
  const initialSettings = () => ({ ...reminders, skin_id: 'builtin-tuan', skin_url: '', skin_name: '团团', scale: 1, context_days: 3, always_on_top: true });
  const emptyServiceForm = () => ({ id: '', name: '', preset: 'deepseek', base_url: 'https://api.deepseek.com', model: 'deepseek-flash', api_key: '', has_key: false, balance: {mode:'auto', currency:'CNY', amount:'', url:'', path:''} });
  const serviceErrorMessages = {
    key_required_on_origin_change: '服务地址所属站点已改变，请重新填写该站点的 API Key。',
    authentication_failed: '认证未通过，请检查 API Key 和服务商权限。',
    permission_denied: '服务商拒绝访问，请检查账号权限和接口授权。',
    timeout: '服务商响应超时，请稍后重试。',
    connection_failed: '未能连接 AI 服务商，请检查服务地址与网络。',
    backend_unreachable: '本机后台未连接，请重新打开团团。',
    backend_timeout: '本机后台响应超时，请稍后重试。',
    backend_invalid_response: '本机后台返回异常，请重新打开团团。',
    invalid_url: '请填写有效的兼容接口 Base URL。',
    invalid_base_url: '请填写有效的兼容接口 Base URL。',
    invalid_model: '请填写服务商提供的模型名称。',
    invalid_name: '请填写服务名称。',
    key_required: '请填写 API Key。',
    invalid_key: 'API Key 格式不正确，请重新填写。',
    insufficient_balance: '服务余额不足，请在服务商处充值。',
    invalid_balance: '请填写有效的余额和币种。',
    invalid_balance_path: '请填写余额字段路径，例如 data.balance。',
    balance_origin_mismatch: '余额接口需要与 AI 服务使用相同站点，避免密钥发往其他网站。',
    key_unavailable: '本机无法解密这个密钥，请重新填写。',
    not_found: '该服务已不存在，请刷新服务列表。',
    rate_limited: '服务暂时限流，请稍后再测试。',
    model_not_found: '服务未识别这个模型名称，请核对模型标识。',
    storage_error: '服务配置暂时无法保存，请稍后重试。',
    unavailable: 'AI 服务设置暂不可用，请确认已启动新版软件。',
    invalid_response: '服务未返回可识别的结果，请核对兼容接口和模型。',
  };
  const requestFailure = (code, message = serviceErrorMessages[code] || '请求未完成，请稍后重试。') => Object.assign(new Error(message), {code});
  function backendFailure(error, signal, readingResponse = false) {
    const code = error?.name === 'AbortError' || signal.aborted ? 'backend_timeout'
      : readingResponse && error?.name !== 'TypeError' ? 'backend_invalid_response' : 'backend_unreachable';
    return requestFailure(code);
  }
  const builtinSkins = [
    { id:'builtin-tuan', name:'团团', caption:'薄荷云朵帽衫', kind:'tuan', symbol:'mint-friend', builtin:true },
    { id:'builtin-ling', name:'铃音', caption:'青绿双马尾', kind:'ling', symbol:'mint-ling', builtin:true },
    { id: 'builtin', name: '小蓝', caption: '认真陪你的像素伙伴', symbol: 'pixel-bot', eyes: 'pixel-bot-eyes', kind: 'bot', builtin: true },
    { id: 'builtin-cat', name: '奶糖', caption: '耳朵会动的软萌小猫', symbol: 'pixel-cat', eyes: 'pixel-cat-eyes', kind: 'cat', builtin: true },
    { id: 'builtin-orb', name: '云团', caption: '慢慢呼吸的云朵团子', symbol: 'cloud-orb', eyes: 'cloud-orb-eyes', kind: 'orb', builtin: true },
  ];
  const PetSprite = {
    components: {LittleFriend},
    props: { skinId: { type: String, default: 'builtin-tuan' }, animated: Boolean, action:String, gaze:Object, interacting:Boolean },
    data:()=>({loadedKind:'',loadedPose:'',failedPose:''}),
    computed: {
      skin() { return builtinSkins.find(item => item.id === this.skinId) || builtinSkins.find(item => item.id === 'builtin-orb'); },
      idleUrl() {
        return this.animated && global.document?.querySelector('meta[name="idle-'+this.skin.kind+'"]')?.content;
      },
      poseUrl() {
        if (!this.idleUrl || this.interacting || !['look','stretch'].includes(this.action)) return '';
        return global.document?.querySelector('meta[name="'+this.action+'-'+this.skin.kind+'"]')?.content || '';
      },
      resting() {
        const cached = this.poseUrl && this.poseUrl!==this.failedPose;
        return this.loadedKind===this.skin.kind && !this.interacting && (!this.action || this.action==='idle' || cached);
      },
    },
    watch: {
      poseUrl() { this.loadedPose=''; this.failedPose=''; },
    },
    template: `<span v-if="skin.kind==='tuan' || skin.kind==='ling'" class="friend-frame" :class="{resting,posing:poseUrl && loadedPose===poseUrl}">
      <img v-if="idleUrl" class="idle-loop" :key="skin.kind" :src="idleUrl" :alt="skin.name" draggable="false"
        @load="loadedKind=skin.kind" @error="loadedKind=''">
      <img v-if="poseUrl" class="idle-loop automatic-pose" :key="poseUrl" :src="poseUrl" :alt="skin.name" draggable="false"
        @load="loadedPose=$event.target.getAttribute('src')" @error="failedPose=$event.target.getAttribute('src')">
      <little-friend :alternate="skin.kind==='ling'" :animated="animated" :action="action || 'idle'" :gaze="gaze"></little-friend>
    </span><svg v-else :class="['pet-character', 'character-' + skin.kind, {robot:animated}]" role="img" :aria-label="skin.name" viewBox="0 0 100 108"><use :href="'#' + skin.symbol"></use><g v-if="skin.kind === 'cat'" class="cat-ears" aria-hidden="true"><use href="#pixel-cat-ears"></use></g><g class="bot-eyes" aria-hidden="true"><use :href="'#' + skin.eyes"></use></g></svg>`,
  };
  function displayName(value, identities = []) {
    let name = String(value || '').trim();
    for (const id of identities.filter(Boolean)) {
      while (name.endsWith(` [${id}]`)) name = name.slice(0, -String(id).length - 3).trim();
      if (name === String(id)) return '';
    }
    // Old exports sometimes used internal identity keys as names. Do not expose those as a fallback.
    name = name.replace(/\s+\[(?:wxid_[^\]]+|[^\]]+@chatroom|Msg_[a-f\d]+)\]$/i, '').trim();
    return /^(?:wxid_[\w-]+|[\w.-]+@chatroom|Msg_[a-f\d]+)$/i.test(name) ? '' : name;
  }
  const PersonPicker = {
    props: {
      items: { type: Array, default: () => [] }, modelValue: { type: String, default: '' }, identityKey: { type: String, default: 'sender_id' },
      label: { type: String, default: '选择具体的人' }, placeholder: { type: String, default: '选择人物' }, busy: Boolean,
      nameFor: Function, sourceFor: Function, searchFor: Function, avatarFor: Function, avatarKeyFor: Function, failAvatar: Function,
    },
    emits: ['update:modelValue', 'change'],
    data() { return { open: false, query: '', visibleLimit: 24 }; },
    computed: {
      chosen() { return this.items.find(item => item[this.identityKey] === this.modelValue) || null; },
      filtered() { const query = this.query.trim().toLocaleLowerCase(); return this.items.filter(item => !query || (this.searchFor ? this.searchFor(item) : `${this.nameFor(item)} ${this.sourceFor(item)}`).toLocaleLowerCase().includes(query)); },
      visible() { return this.filtered.slice(0, this.visibleLimit); },
    },
    watch: { query() { this.visibleLimit = 24; } },
    methods: {
      toggle() { this.open = !this.open; this.query = ''; this.visibleLimit = 24; if (this.open) this.$nextTick(() => this.$refs.search?.focus()); },
      choose(item) { this.$emit('update:modelValue', item[this.identityKey]); this.$emit('change', item[this.identityKey]); this.open = false; this.$nextTick(() => this.$refs.trigger?.focus()); },
      close(event) { if (!this.$el.contains(event.target)) this.open = false; },
      escape() { this.open = false; this.$refs.trigger?.focus(); },
      initials(item) { return Array.from(this.nameFor(item))[0] || '？'; },
    },
    mounted() { global.document?.addEventListener('pointerdown', this.close); },
    beforeUnmount() { global.document?.removeEventListener('pointerdown', this.close); },
    template: `<div class="person-picker" @keydown.esc.stop="escape">
      <span class="picker-label">{{ label }}</span>
      <button ref="trigger" type="button" class="person-picker-trigger" :aria-label="label + '：' + (chosen ? nameFor(chosen) : placeholder)" aria-haspopup="listbox" :aria-expanded="open" @click="toggle" @keydown.down.prevent="!open && toggle()">
        <span class="avatar picker-avatar"><img v-if="chosen && avatarFor(chosen)" :key="avatarKeyFor(chosen)" :src="avatarFor(chosen)" alt="" @error="failAvatar(chosen)"><span v-else>{{ chosen ? initials(chosen) : '◇' }}</span></span>
        <span class="picker-person-copy"><strong>{{ chosen ? nameFor(chosen) : placeholder }}<span v-if="chosen?.is_self" class="self-tag">我</span></strong><small>{{ chosen ? sourceFor(chosen) : '按微信名称或会话来源查找' }}</small></span><span class="picker-chevron">{{ open ? '⌃' : '⌄' }}</span>
      </button>
      <div v-if="open" class="person-picker-popup">
        <label class="picker-search"><span>⌕</span><input ref="search" v-model="query" placeholder="搜索微信名称、备注或会话来源" :aria-label="'搜索' + label"></label>
        <div class="person-options scroll-area" role="listbox" :aria-label="label">
          <button v-for="item in visible" :key="item[identityKey]" type="button" role="option" :aria-selected="item[identityKey] === modelValue" class="person-option" @click="choose(item)">
            <span class="avatar picker-avatar"><img v-if="avatarFor(item)" :key="avatarKeyFor(item)" :src="avatarFor(item)" alt="" loading="lazy" @error="failAvatar(item)"><span v-else>{{ initials(item) }}</span></span>
            <span class="picker-person-copy"><strong>{{ nameFor(item) }}<span v-if="item.is_self" class="self-tag">我</span></strong><small>{{ sourceFor(item) }}</small></span><span v-if="item[identityKey] === modelValue" class="picker-check">✓</span>
          </button>
          <p v-if="!filtered.length" class="picker-empty">{{ busy ? '正在读取微信人物…' : query ? '没有找到这个名字，试试备注或会话名称。' : '暂时没有可选择的人物。' }}</p>
          <button v-if="filtered.length > visibleLimit" type="button" class="picker-more" @click="visibleLimit += 24">再显示 24 位 · 共 {{ filtered.length }} 位</button>
        </div>
      </div>
    </div>`,
  };
  function apiBase(search) {
    const value = new URLSearchParams(search || '').get('server') || '';
    if (!value) return '';
    try { const url = new URL(value); return /^https?:$/.test(url.protocol) && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) ? url.origin : ''; }
    catch (_) { return ''; }
  }
  function mediaKind(item) {
    const kind = String(item?.kind || item?.type || '').toLowerCase();
    if (['image', '图片', '3'].includes(kind)) return 'image';
    if (['voice', 'audio', '语音', '34'].includes(kind)) return 'voice';
    if (['video', '视频', '43'].includes(kind)) return 'video';
    return '';
  }
  function mediaNotice(evidence) {
    const pending = (evidence || []).filter(item => !['ready', 'partial'].includes(item.status));
    if (!pending.length) return '';
    return pending.every(item => ['queued', 'running'].includes(item.metadata?.background_status))
      ? '媒体仍在后台识别，完成后可重新生成建议。'
      : '部分媒体尚未识别，可先查看或识别附件，再重新生成。';
  }
  function createDefinition(env = {}) {
    const win = env.window || global;
    const fetcher = env.fetch || ((...args) => win.fetch(...args));
    const timers = env.timers || win;
    const paintWaits = new Set();
    const surfaceAnimations = new Map(), surfaceStarts = new WeakMap();
    let gestureAnimation = null;
    const daily = createDaily(win, timers), drafts = createDrafts(timers), history = createHistory(win);
    return {
      components: { PersonPicker, PetSprite, UiIcon, FriendColors, HistoryView },
      data() {
        return {
          ...history.data(),
          ...daily.data(), ...drafts.data(), base: apiBase(env.search ?? win.location?.search), tabs, mode: ['/', '/daily'].includes(win.location?.pathname) ? 'panel' : 'collapsed', activeTab: 'today', showConversation: false,
          settings: initialSettings(), savedSettings: initialSettings(), settingsVersion: 0, settingsReadVersion: 0, settingsStatus: '', skins: [], nativeReady: false, nativeSurfaceKeyed: false, skinFailed: false, settingsBusy: false, skinPreviewFailures: {},
          settingsSection: 'appearance', aiServices: [], activeServiceId: null, servicesLoaded: false, servicesBusy: '', servicesVersion: 0,
          serviceEditorOpen: false, serviceForm: emptyServiceForm(), serviceMessage: '', serviceError: '', serviceDeleteId: '', serviceStorage: '',
          lastSavedServiceId: '', balanceInfo: {status:'unconfigured', label:'设置 API Key', items:[]}, balanceBusy: false, balanceAgain: false, balanceTimer: null, balanceVersion: 0,
          csvPath: '', sourceFormat: '', people: [], previews: {}, wechatState: {}, selectedId: '', selectedKey: '', search: '',
          messages: [], members: [], selectedSenderId: '', isGroup: false, selectedMessageIds: [], hasMore: false, cursor: '',
          liveState: {}, online: false, streamConnected: false, error: '', notice: '', loadingPeople: false, loadingMessages: false,
          loadingMembers: false, failedAvatars: {}, openedMedia: {}, failedMedia: {}, mediaResults: {}, mediaCapabilities: {},
          inputText: '', contextDays: 3, aiMode: 'reply', aiBusy: false, aiResult: null, aiError: '', aiJob: null, persona: null,
          personaPeople: [], personaSenderId: '', personaPeopleVersion: 0, loadingPersonaPeople: false,
          personaJob: null, personaBusy: false, personaError: '', retainedItems: [], retainedTotal: 0, retentionBusy: false,
          retentionError: '', retentionScope: 'all', retentionKind: 'withdrawn', retentionNotice: '',
          peopleVersion: 0, selectionVersion: 0, messagesVersion: 0, aiVersion: 0, personaVersion: 0, retentionVersion: 0,
          refreshBusy: false, refreshAgain: false, refreshMessagesWanted: false, destroyed: false,
          stream: null, pollTimer: null, closeTimer: null, jobTimer: null, aiJobTimer: null, noticeTimer: null, mediaTimers: {},
          drag: null, suppressClickUntil: 0, requestedMode: null, resizeVersion: 0, resizeTask: null, lastFingerprint: '', lastMessagesFingerprint: '',
          gestureAction:'', gestureText: '', gestureVersion: 0, gestureTimer: null, isPetDragging: false,
        };
      },
      computed: {
        ...daily.computed, ...drafts.computed, ...history.computed,
        balanceLabel() { const info = this.balanceInfo; if (info.status === 'hidden') return ''; const first = info.items?.[0]; return first ? `${info.status === 'manual' ? '手动 ' : ''}${first.currency} ${first.amount}` : info.label || '余额待查询'; },
        balanceTitle() { const info = this.balanceInfo; return [info.status === 'manual' ? '手动填写，不会随消费自动扣减' : info.label, ...(info.items || []).map(item => `${item.currency} ${item.amount}`), info.updated_at ? `更新：${this.time(info.updated_at)}` : ''].filter(Boolean).join(' · '); },
        activeServiceName() { return this.activeServiceId ? this.aiServices.find(service => service.id === this.activeServiceId)?.name || '服务状态待确认' : '原有配置'; },
        availableSkins() { const ids = new Set(builtinSkins.map(skin => skin.id)); return [...builtinSkins, ...this.skins.filter(skin => skin.id && !ids.has(skin.id) && ids.add(skin.id)).map(skin => ({ ...skin, builtin: false, caption: '你导入的小伙伴' }))]; },
        currentSkin() { return this.availableSkins.find(skin => skin.id === this.settings.skin_id) || { id: this.settings.skin_id, name: this.settings.skin_name || '小伙伴', url: this.settings.skin_url, builtin: false }; },
        effectiveSkin() { return this.skinFailed ? builtinSkins.find(skin => skin.id === 'builtin-orb') : this.currentSkin; },
        petName() { return this.effectiveSkin.name; },
        currentConversation() { return this.people.find(p => this.selectedId ? p.id === this.selectedId : p.key === this.selectedKey) || null; },
        currentTitle() { return this.currentConversation ? this.personName(this.currentConversation) : '选择一个会话'; },
        currentTab() { return this.activeTab==='history' ? {label:'本机历史'} : tabs.find(tab => tab.id === this.activeTab) || tabs[0]; },
        selectedMember() { return this.members.find(member => member.sender_id === this.selectedSenderId) || null; },
        personById() { const result = new Map(); for (const person of [...this.personaPeople, ...this.members]) if (person.sender_id) result.set(person.sender_id, person); return result; },
        conversationById() { return new Map(this.people.filter(person => person.id).map(person => [person.id, person])); },
        personNameCounts() { const counts = new Map(); for (const person of this.personById.values()) { const name = this.personName(person); counts.set(name, (counts.get(name) || 0) + 1); } return counts; },
        conversationNameCounts() { const counts = new Map(); for (const person of this.people) { const name = this.personName(person); counts.set(name, (counts.get(name) || 0) + 1); } return counts; },
        identityReady() { return Boolean(this.currentConversation?.id && (!this.isGroup || this.selectedMember?.sender_id)); },
        sortedPeople() {
          const query = this.search.trim().toLocaleLowerCase();
          return this.people.filter(p => !query || this.personSearchText(p).toLocaleLowerCase().includes(query) || String(this.previews[p.key]?.content || '').toLocaleLowerCase().includes(query)).slice().sort((a, b) => {
            const ap = this.wechatState.available && a.wechat_state_available && a.is_pinned === true;
            const bp = this.wechatState.available && b.wechat_state_available && b.is_pinned === true;
            return Number(bp) - Number(ap) || (ap && bp ? (a.pin_order ?? 9999) - (b.pin_order ?? 9999) : 0)
              || String(this.previews[b.key]?.time || '').localeCompare(String(this.previews[a.key]?.time || ''));
          });
        },
        captureLabel() {
          if (!this.online) return '连接中断';
          const c = this.liveState.capture || {};
          if (this.syncCatchingUp) return '正在补齐消息';
          if (c.last_error || c.freshness_state === 'unavailable') return '采集需要检查';
          if (c.freshness_state === 'stale') return '当前消息可能较旧';
          if (c.freshness_state === 'live') return '消息正在更新';
          if (c.mode === 'partial_summary') return '仅会话摘要';
          if (this.captureHealthy) return '已同步，等待新消息';
          return '等待新消息';
        },
        syncCatchingUp() {
          const c = this.liveState.capture;
          return !!(this.online && c?.running && c.source_confirmed && c.state === 'reading' && !c.coverage_complete);
        },
        captureHealthy() {
          if (this.fileLibrary) return this.online && this.liveState.history.stage==='ready';
          const c = this.liveState.capture;
          return !!(this.online && c && !c.last_error && !this.syncCatchingUp &&
            (c.freshness_state === 'live' || (c.freshness_state === 'waiting' && c.running &&
              c.source_confirmed && c.coverage_complete && c.mode === 'full_messages')));
        },
        resultReply() { return this.aiResult?.suggested_reply || this.aiResult?.simulated_reply || ''; },
        selectedMessages() { const ids = new Set(this.selectedMessageIds); return this.messages.filter(message => message.sender_id===this.selectedSenderId && ids.has(message.message_id)); },
        artScale() { return Math.max(.8, Math.min(1.6, Number(this.settings.scale) || 1)); },
        skinStyle() { return { transform: `scale(${this.artScale})` }; },
        regionStyle() {
          // Match pet_region in src/pet_desktop.py. The feet stay anchored
          // while enlarging just the native mask and the pointer target.
          const growth = Math.max(0, this.artScale - 1);
          return { '--grow-x':Math.ceil(34*growth-1e-6)+'px', '--grow-y':Math.ceil(104*growth-1e-6)+'px' };
        },
        canAnalyze() { return Boolean(this.currentConversation?.id && this.selectedMember?.sender_id && !this.selectedMember?.is_self && !this.aiBusy); },
        selectedPersonaPerson() { return this.personaPeople.find(person => person.sender_id === this.personaSenderId) || null; },
        personaSections() { return [['communication_style', '沟通风格'], ['traits', '观察到的特点'], ['how_to_communicate', '相处与沟通建议'], ['evidence_and_uncertainty', '依据与不确定性'], ['confidence', '置信度']].filter(([key]) => this.persona?.[key]).map(([key, label]) => ({ key, label, value: this.persona[key] })); },
      },
      methods: {
        ...daily.methods, ...drafts.methods, ...history.methods,
        assetUrl(value) {
          if (!value) return '';
          const text = String(value);
          if (text.startsWith('/api/')) return `${this.base}${text}`;
          try { const url = new URL(text, this.base || win.location?.href || 'http://127.0.0.1'); return url.origin === new URL(this.base || win.location?.href || 'http://127.0.0.1').origin && url.pathname.startsWith('/api/') ? url.href : ''; }
          catch (_) { return ''; }
        },
        query(extra = {}) { const params = new URLSearchParams(extra); if (this.csvPath) params.set('csv_path', this.csvPath); if (this.sourceFormat) params.set('source_format', this.sourceFormat); return params.toString(); },
        sourceToken() { return `${this.csvPath}\u0000${this.sourceFormat}\u0000${this.wechatState.scope || ''}`; },
        selectionToken() { return `${this.sourceToken()}\u0000${this.selectedId}\u0000${this.selectedKey}\u0000${this.selectionVersion}`; },
        async request(path, options = {}) {
          const controller = new AbortController();
          const timeout = timers.setTimeout(() => controller.abort(), options.long ? 180000 : 20000);
          try {
            const { long, ...requestOptions } = options;
            let response;
            const headers = typeof win.FormData === 'function' && requestOptions.body instanceof win.FormData
              ? requestOptions.headers : { 'Content-Type': 'application/json', ...requestOptions.headers };
            try { response = await fetcher(`${this.base}${path}`, { ...requestOptions, headers, signal: controller.signal }); }
            catch (error) { throw backendFailure(error, controller.signal); }
            let body;
            try { body = await response.json(); }
            catch (error) { throw backendFailure(error, controller.signal, true); }
            if (!body || typeof body !== 'object' || Array.isArray(body)) throw requestFailure('backend_invalid_response');
            if (!response.ok) {
              const code = typeof body.detail?.code === 'string' ? body.detail.code : typeof body.error_code === 'string' ? body.error_code : 'request_failed';
              const message = typeof body.detail === 'string' ? body.detail : typeof body.message === 'string' ? body.message : serviceErrorMessages[code] || `请求未完成（${response.status}）`;
              throw requestFailure(code, message);
            }
            return body;
          } finally { timers.clearTimeout(timeout); }
        },
        toast(text) { this.notice = text; timers.clearTimeout(this.noticeTimer); this.noticeTimer = timers.setTimeout(() => { this.notice = ''; }, 4000); },
        async native(method, ...args) { const action = win.pywebview?.api?.[method]; if (typeof action !== 'function') return null; return action(...args); },
        reducedMotion() { return Boolean(win.matchMedia?.('(prefers-reduced-motion: reduce)').matches); },
        surfaceCancelled(element) {
          const record = surfaceAnimations.get(element); if (!record) return;
          const style = win.getComputedStyle?.(element);
          if (style) surfaceStarts.set(element, { opacity: style.opacity, transform: style.transform });
          record.finish();
        },
        surfaceEnter(element, done) { this.animateSurface(element, done, false); },
        surfaceLeave(element, done) { this.animateSurface(element, done, true); },
        animateSurface(element, done, leaving) {
          this.surfaceCancelled(element);
          if (element.style) element.style.pointerEvents = leaving ? 'none' : '';
          const reduced = this.reducedMotion(), duration = reduced ? 110 : 200;
          const end = { opacity: leaving ? 0 : 1, transform: leaving && !reduced ? 'scale(.975)' : 'none' };
          const style = win.getComputedStyle?.(element);
          const start = surfaceStarts.get(element) || (leaving ? { opacity: style?.opacity || 1, transform: style?.transform || 'none' } : { opacity: 0, transform: reduced ? 'none' : 'scale(.975)' });
          surfaceStarts.delete(element);
          if (typeof element.animate !== 'function' || this.destroyed) { done(); return; }
          let resolve;
          const record = { leaving, promise: new Promise(finish => { resolve = finish; }), animation: null, timer: null, finish: null };
          record.finish = () => {
            if (surfaceAnimations.get(element) !== record) return;
            surfaceAnimations.delete(element); timers.clearTimeout(record.timer); record.animation?.cancel(); resolve(); done();
          };
          surfaceAnimations.set(element, record);
          record.animation = element.animate([start, end], { duration, easing: leaving ? 'ease-in' : 'cubic-bezier(.2,.8,.2,1)', fill: 'both' });
          record.animation.finished.then(record.finish, record.finish);
          record.timer = timers.setTimeout(record.finish, duration + 120);
        },
        async waitForSurfaceExit(version) {
          const leaving = [...surfaceAnimations.values()].filter(record => record.leaving);
          if (!leaving.length) return true;
          return new Promise(resolve => {
            const wait = { finish: value => { if (paintWaits.delete(wait)) resolve(value); } };
            paintWaits.add(wait);
            Promise.all(leaving.map(record => record.promise)).then(() => wait.finish(version === this.resizeVersion && !this.destroyed));
          });
        },
        cancelPaintWaits() { for (const wait of [...paintWaits]) wait.finish(false); },
        async paintBeforeMask(version) {
          await this.$nextTick();
          if (version !== this.resizeVersion || this.destroyed || !await this.waitForSurfaceExit(version)) return false;
          for (let frame = 0; frame < 2; frame++) {
            if (version !== this.resizeVersion || this.destroyed) return false;
            const painted = await new Promise(resolve => {
              const wait = { handle: null, usesTimer: typeof win.requestAnimationFrame !== 'function', finish: null };
              wait.finish = value => {
                if (!paintWaits.delete(wait)) return;
                if (wait.usesTimer) timers.clearTimeout(wait.handle); else win.cancelAnimationFrame?.(wait.handle);
                resolve(value);
              };
              paintWaits.add(wait);
              wait.handle = wait.usesTimer ? timers.setTimeout(() => wait.finish(true), 16) : win.requestAnimationFrame(() => wait.finish(true));
            });
            if (!painted) return false;
          }
          return version === this.resizeVersion && !this.destroyed;
        },
        async resize(requestedMode = this.requestedMode || this.mode) {
          const mode = typeof requestedMode === 'boolean' ? (requestedMode ? this.mode === 'menu' ? 'menu' : 'panel' : 'collapsed') : requestedMode;
          if (!['collapsed', 'menu', 'panel'].includes(mode)) return;
          const version = ++this.resizeVersion, previous = this.resizeTask;
          this.requestedMode = mode; this.cancelPaintWaits();
          const sizes = { collapsed: 0, menu: 1, panel: 2 };
          // Shrinking removes the old content immediately; the old native mask
          // stays open until Vue and two animation frames have painted it away.
          if (sizes[mode] < sizes[this.mode]) this.mode = mode;
          const operation = (async () => {
            if (previous) await previous;
            if (version !== this.resizeVersion || this.destroyed) return;
            try {
              const api = win.pywebview?.api;
              if (typeof api?.set_pet_mode !== 'function' && typeof api?.set_pet_expanded !== 'function') { this.mode = mode; return; }
              const expanding = sizes[mode] > sizes[this.mode];
              if (!expanding && !await this.paintBeforeMask(version)) return;
              const response = typeof api?.set_pet_mode === 'function'
                ? await this.native('set_pet_mode', mode)
                : await this.native('set_pet_expanded', mode !== 'collapsed');
              if (response?.ok === false) throw new Error(response.message || '窗口调整未完成，请再试一次');
              // Expansion reveals only transparent canvas until the native mask
              // is ready. A superseded result must never reopen stale content.
              if (version === this.resizeVersion && !this.destroyed) this.mode = mode;
            } catch (error) { if (version === this.resizeVersion) { this.requestedMode = this.mode; this.toast(error.message || '窗口调整未完成，请再试一次'); } }
          })();
          this.resizeTask = operation;
          try { await operation; } finally { if (this.resizeTask === operation) this.resizeTask = null; }
        },
        enterPet() { this.pointerOver=true; timers.clearTimeout(this.closeTimer); if (this.drag) return; if ((this.requestedMode || this.mode) === 'collapsed') { this.playPetGesture('wave'); return this.resize('menu'); } },
        leavePet() { this.clearGaze(); timers.clearTimeout(this.closeTimer); if ((this.requestedMode || this.mode) === 'menu' && !this.drag) this.closeTimer = timers.setTimeout(() => { if ((this.requestedMode || this.mode) === 'menu' && !this.drag) this.collapse(); }, 480); },
        async openTab(id) {
          if (Date.now() < this.suppressClickUntil || this.destroyed) return;
          if (id !== 'settings') this.clearServiceKey();
          timers.clearTimeout(this.closeTimer);
          const needsResize = (this.requestedMode || this.mode) !== 'panel';
          const changed = id !== this.activeTab;
          this.activeTab = id; this.snoozeItem = null;
          const transition = needsResize ? this.resize('panel') : null;
          if (id === 'retained') this.loadRetention();
          if (id === 'persona') this.loadPersonaPeople();
          if (id === 'settings' && this.settingsSection === 'ai') this.loadAIServices();
          if (transition) await transition;
          if (this.mode!=='panel' || this.destroyed || this.activeTab!==id) return;
          if (this.$refs?.page && changed) this.$refs.page.scrollTop=0;
          if (id==='today' || this.syncDirty || !this.people.length) await this.refresh();
        },
        collapse() { if (this.desk) return; this.clearServiceKey(); this.snoozeItem=null; this.clearGaze(); timers.clearTimeout(this.closeTimer); return this.resize('collapsed'); },
        petClick() {
          if (Date.now() < this.suppressClickUntil) return;
          if (this.signInfo) return this.openReminder(this.signInfo.key,this.signInfo.preview);
          if (this.signalCount === 1 && this.lastReminderKey) return this.openReminder(this.lastReminderKey);
          return this.goTab('today');
        },
        petFocus(event) { if (event.currentTarget?.matches?.(':focus-visible')) this.enterPet(); },
        stopPetGesture() { this.gestureVersion++; timers.clearTimeout(this.gestureTimer); gestureAnimation?.cancel(); gestureAnimation = null; this.gestureText = ''; this.gestureAction=''; },
        playPetGesture(kind) {
          this.stopPetGesture(); if (this.destroyed) return;
          if (this.petActionAvailable) this.gestureAction=kind === 'tap' ? 'pat' : kind;
          const version = this.gestureVersion, reduced = this.reducedMotion(), element = this.$refs.petGesture;
          const actions = {
            wave: { text: '嗨～', duration: 680, transforms: ['rotate(0deg)', 'rotate(-8deg)', 'rotate(7deg)', 'rotate(-5deg)', 'rotate(0deg)'] },
            pat: { text: '嘿嘿 ♡', duration: 620, transforms: ['scale(1)', 'translateY(3px) scale(1.08,.9)', 'translateY(-3px) scale(.97,1.04)', 'scale(1)'] },
            tap: { text: '', duration: 170, transforms: ['scale(1)', 'scale(.95)', 'scale(1)'] },
            land: { text: '', duration: 440, transforms: ['translateY(-3px) rotate(-5deg)', 'translateY(3px) scale(1.07,.92)', 'translateY(-2px) scale(.98,1.02)', 'none'] },
          };
          const action = actions[kind] || actions.wave; this.gestureText = action.text;
          const duration = reduced ? 140 : this.petActionAvailable && kind!=='land' ? 1590 : action.duration;
          const finish = () => { if (version === this.gestureVersion) { timers.clearTimeout(this.gestureTimer); gestureAnimation?.cancel(); gestureAnimation = null; this.gestureText = ''; this.gestureAction=''; } };
          if (element?.animate && !this.petActionAvailable) { gestureAnimation = element.animate(reduced ? [{ opacity: .8 }, { opacity: 1 }] : action.transforms.map(transform => ({ transform })), { duration, easing: 'ease-out' }); gestureAnimation.finished.then(finish, finish); }
          this.gestureTimer = timers.setTimeout(finish, duration + 60);
        },
        startDrag(event) {
          if (event.button !== 0 || event.target?.closest?.('button:not(.pet-button),input,select,textarea')) return;
          timers.clearTimeout(this.closeTimer);
          if (event.currentTarget?.classList?.contains('pet-button')) this.playPetGesture('tap');
          this.drag = { x: event.screenX, y: event.screenY, pointerId: event.pointerId, target: event.currentTarget,
            moved: false, pendingX: 0, pendingY: 0, busy: false, frame: null, frameUsesTimer: false };
          try { event.currentTarget?.setPointerCapture?.(event.pointerId); } catch (_) { /* Button-state checks also guard runtimes without capture. */ }
        },
        dragMove(event) {
          const drag = this.drag; if (!drag) return;
          if (drag.pointerId != null && event.pointerId != null && drag.pointerId !== event.pointerId) return;
          if (!(event.buttons & 1)) { this.endDrag(event); return; }
          const dx = event.screenX - drag.x, dy = event.screenY - drag.y;
          if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 5) return;
          if (!drag.moved) { this.stopPetGesture(); this.isPetDragging = true; }
          drag.moved = true; drag.x = event.screenX; drag.y = event.screenY; drag.pendingX += dx; drag.pendingY += dy;
          this.scheduleDrag(drag);
        },
        scheduleDrag(drag) {
          if (drag.frame != null || drag.busy || this.destroyed) return;
          const move = () => { drag.frame = null; this.flushDrag(drag); };
          drag.frameUsesTimer = typeof win.requestAnimationFrame !== 'function';
          drag.frame = drag.frameUsesTimer ? timers.setTimeout(move, 16) : win.requestAnimationFrame(move);
        },
        cancelDragFrame(drag) {
          if (drag?.frame == null) return;
          if (drag.frameUsesTimer) timers.clearTimeout(drag.frame); else win.cancelAnimationFrame?.(drag.frame);
          drag.frame = null;
        },
        async flushDrag(drag) {
          if (drag.busy || this.destroyed || !(drag.pendingX || drag.pendingY)) return; drag.busy = true;
          const dx = drag.pendingX, dy = drag.pendingY; drag.pendingX = 0; drag.pendingY = 0;
          try { await this.native('move_pet', dx, dy); }
          catch (_) { this.toast('暂时无法移动桌宠'); }
          finally { drag.busy = false; if (drag.pendingX || drag.pendingY) this.scheduleDrag(drag); }
        },
        endDrag(event) {
          const drag = this.drag; if (!drag) return;
          if (drag.pointerId != null && event?.pointerId != null && drag.pointerId !== event.pointerId) return;
          this.drag = null; this.cancelDragFrame(drag);
          this.isPetDragging = false;
          if (drag.moved) { this.suppressClickUntil = Date.now() + 400; this.playPetGesture('land'); }
          try { if (drag.target?.hasPointerCapture?.(drag.pointerId)) drag.target.releasePointerCapture(drag.pointerId); } catch (_) { /* Capture may already be lost. */ }
          this.flushDrag(drag);
        },
        async loadSettings() {
          this.loadLoginStart();
          if (this.settingsBusy) return;
          const version = this.settingsVersion, readVersion = ++this.settingsReadVersion;
          try { const response = await this.native('get_pet_settings') || (this.desk || win.document ? await this.request('/api/pet/settings') : null); if (version === this.settingsVersion && readVersion === this.settingsReadVersion && !this.destroyed && response?.ok && response.settings) this.applySettings(response); }
          catch (_) { if (version === this.settingsVersion && readVersion === this.settingsReadVersion) this.toast('外观设置读取失败，已使用默认伙伴'); }
          const wasReady = this.nativeReady;
          this.desktopRead = this.desk && typeof win.pywebview?.api?.mark_wechat_read === 'function';
          this.canOpenDesk = !this.desk && typeof win.pywebview?.api?.open_workbench === 'function';
          this.nativeReady = typeof win.pywebview?.api?.set_pet_mode === 'function' || typeof win.pywebview?.api?.set_pet_expanded === 'function';
          // Focus/hover may occur before pywebviewready. Reconcile the current
          // UI state once native sizing is actually available.
          if (this.nativeReady && !wasReady && !this.desk) await this.resize(this.requestedMode || this.mode);
        },
        applySettings(response) {
          this.settings = { ...initialSettings(), ...response.settings };
          if (!this.selectedId) this.contextDays = clampDays(this.settings.context_days);
          this.skins = response.skins || this.skins; this.skinFailed = false;
          this.savedSettings = { ...this.settings };
          if (Object.prototype.hasOwnProperty.call(response, 'surface')) this.nativeSurfaceKeyed = response.surface?.mode === 'color_key' && response.surface?.applied === true;
        },
        async saveSettings(extra = {}) {
          if (this.settingsBusy || this.settingsSaving || this.destroyed) return false;
          const version = ++this.settingsVersion; this.settingsBusy = true; this.settingsStatus = '正在保存外观…';
          try { const patch = { skin_id:this.settings.skin_id, scale:this.settings.scale, always_on_top:this.settings.always_on_top, ...extra };
            const response = this.desk ? await this.request('/api/pet/settings',{method:'PATCH',body:JSON.stringify(patch)}) : await this.native('save_pet_settings', patch); if (!response) throw new Error('外观保存需要桌面版'); if (!response.ok) throw new Error(response.message || '设置未保存'); if (version !== this.settingsVersion || this.destroyed) return false; this.applySettings(response); this.settingsStatus = '外观已保存'; return true; }
          catch (error) { if (version === this.settingsVersion && !this.destroyed) { this.settings = { ...this.savedSettings }; this.settingsStatus = error.message; this.toast(error.message); } return false; } finally { if (version === this.settingsVersion) this.settingsBusy = false; }
        },
        async selectSkin(id) { if (!this.availableSkins.some(skin => skin.id === id) || this.settingsBusy || id === this.settings.skin_id) return; if (await this.saveSettings({ skin_id: id })) { this.settingsStatus = `已换成${this.petName}`; this.toast(this.settingsStatus); } },
        skinPreviewUrl(skin) { const url = this.assetUrl(skin.url || skin.skin_url); return this.skinPreviewFailures[`${skin.id}:${url}`] ? '' : url; },
        failSkinPreview(skin) { this.skinPreviewFailures = { ...this.skinPreviewFailures, [`${skin.id}:${this.assetUrl(skin.url || skin.skin_url)}`]: true }; },
        async importSkin() {
          if (this.settingsBusy || this.destroyed) return; const version = ++this.settingsVersion; this.settingsBusy = true;
          try { const result = await this.native('import_pet_skin'); if (version !== this.settingsVersion || this.destroyed) return; if (!result) this.toast('请在桌面版导入图片'); else if (result.ok) { this.applySettings(result); this.settingsStatus = `已导入${this.petName}`; } else if (!result.cancelled) throw new Error(result.message || '图片导入失败'); }
          catch (error) { if (version === this.settingsVersion) this.toast(error.message); } finally { if (version === this.settingsVersion) this.settingsBusy = false; }
        },
        clearServiceKey() { this.serviceForm.api_key = ''; },
        onTrayCommand(event) {
          if (this.destroyed) return;
          if (event.detail?.action === 'followup') return this.openReminder(event.detail.key, event.detail.preview === true);
          if (event.detail === 'panel') return this.goTab('today');
          if (event.detail === 'settings') return this.goTab('settings');
        },
        async showAISettings() { this.settingsSection = 'ai'; await this.openTab('settings'); },
        applyServicePreset() { const preset = this.serviceForm.preset; this.serviceForm.api_key = ''; if (preset === 'deepseek') { this.serviceForm.base_url = 'https://api.deepseek.com'; this.serviceForm.model = 'deepseek-flash'; } else if (preset === 'openai') { this.serviceForm.base_url = 'https://api.openai.com/v1'; this.serviceForm.model = ''; } else { this.serviceForm.base_url = ''; this.serviceForm.model = ''; } this.serviceForm.balance = {mode:'auto', currency:'CNY', amount:'', url:'', path:''}; },
        async loadBalance(force = false) {
          if (this.destroyed) return;
          if (this.balanceBusy) { if (force === true) this.balanceAgain = true; return; }
          const version = ++this.balanceVersion; this.balanceBusy = true;
          try { const data = await this.serviceRequest(force === true ? '/balance?force=true' : '/balance'); if (version === this.balanceVersion && !this.destroyed) this.balanceInfo = {status:String(data.status || 'error'), label:String(data.label || '余额待查询'), error_code:typeof data.error_code === 'string' ? data.error_code : '', items:Array.isArray(data.items) ? data.items.filter(item => typeof item.amount === 'string' && typeof item.currency === 'string').map(item => ({amount:item.amount,currency:item.currency})) : [], updated_at:typeof data.updated_at === 'string' ? data.updated_at : ''}; }
          catch (error) { if (version === this.balanceVersion && !this.destroyed) { const code = typeof error?.code === 'string' ? error.code : ''; this.balanceInfo = {status:'error',label:code ? this.serviceErrorText(code) : '余额暂不可用',error_code:code,items:[]}; } }
          finally { this.balanceBusy = false; if (this.balanceAgain && !this.destroyed) { this.balanceAgain = false; this.loadBalance(true); } }
        },
        retryBalanceAfterBackendRecovery() { if (!this.destroyed && !this.balanceBusy && ['backend_unreachable', 'backend_timeout'].includes(this.balanceInfo.error_code)) return this.loadBalance(true); },
        scheduleBalance() { if (this.destroyed) return; this.balanceTimer = timers.setTimeout(async () => { await this.loadBalance(); this.scheduleBalance(); }, 180000); },
        selectSettingsSection(section) { if (this.servicesBusy || this.settingsBusy || !['appearance', 'ai', 'reminders', 'sync'].includes(section)) return; this.clearServiceKey(); this.settingsSection = section; if (section === 'ai') return this.loadAIServices(); },
        serviceErrorText(code) { return serviceErrorMessages[code] || '操作未完成，请检查服务配置后重试。'; },
        applyServiceList(data) {
          // Explicit public fields only. Never copy a returned secret into state.
          this.aiServices = (Array.isArray(data.services) ? data.services : []).filter(item => typeof item.id === 'string').map(item => ({ id: item.id, name: String(item.name || '未命名服务'), base_url: String(item.base_url || ''), model: String(item.model || ''), has_key: item.has_key === true, balance: {mode:item.balance?.mode || 'auto', currency:item.balance?.currency || 'CNY', amount:String(item.balance?.amount || ''),url:String(item.balance?.url || ''),path:String(item.balance?.path || '')} }));
          if (typeof data.saved_id === 'string') this.lastSavedServiceId = data.saved_id;
          this.activeServiceId = typeof data.active_id === 'string' ? data.active_id : null;
          this.serviceStorage = ['dpapi-current-user','macos-keychain'].includes(data.storage) ? data.storage : ''; this.servicesLoaded = true;
        },
        async serviceRequest(path = '', options = {}) {
          const controller = new AbortController(), timeout = timers.setTimeout(() => controller.abort(), 25000);
          try {
            let response;
            try { response = await fetcher(`${this.base}/api/ai/services${path}`, { ...options, headers: { 'Content-Type': 'application/json' }, signal: controller.signal }); }
            catch (error) { throw backendFailure(error, controller.signal); }
            let data;
            try { data = await response.json(); }
            catch (error) { throw backendFailure(error, controller.signal, true); }
            if (!data || typeof data !== 'object' || Array.isArray(data)) throw requestFailure('backend_invalid_response');
            if (!response.ok) throw requestFailure(typeof data.detail?.code === 'string' ? data.detail.code : response.status === 404 ? 'unavailable' : 'operation_failed');
            return data;
          } finally { timers.clearTimeout(timeout); }
        },
        async loadAIServices() {
          if (this.servicesBusy || this.destroyed) return;
          const version = ++this.servicesVersion; this.servicesBusy = 'loading'; this.serviceError = '';
          try { const data = await this.serviceRequest(); if (version === this.servicesVersion && !this.destroyed) { this.applyServiceList(data); this.retryBalanceAfterBackendRecovery(); } }
          catch (error) { if (version === this.servicesVersion && !this.destroyed) this.serviceError = this.serviceErrorText(error.code); }
          finally { if (version === this.servicesVersion) this.servicesBusy = ''; }
        },
        beginServiceEdit(service = null) {
          if (this.servicesBusy) return;
          this.serviceForm = service ? { id: service.id, name: service.name, preset: service.base_url === 'https://api.deepseek.com' ? 'deepseek' : service.base_url === 'https://api.openai.com/v1' ? 'openai' : 'custom', base_url: service.base_url, model: service.model, has_key: service.has_key, api_key: '', balance:{...service.balance} } : emptyServiceForm();
          this.serviceEditorOpen = true; this.serviceDeleteId = ''; this.serviceError = ''; this.serviceMessage = '';
          this.$nextTick(() => this.$refs.serviceKey?.focus());
        },
        cancelServiceEdit() { if (this.servicesBusy) return; this.clearServiceKey(); this.serviceForm = emptyServiceForm(); this.serviceEditorOpen = false; this.serviceDeleteId = ''; this.serviceError = ''; },
        servicePayload(testing = false) {
          const form = this.serviceForm, base_url = form.base_url.trim(), model = form.model.trim();
          try { const url = new URL(base_url); if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error(); }
          catch (_) { this.serviceError = '请填写不含用户名、密码或查询参数的完整 Base URL。'; return null; }
          if (!model) { this.serviceError = '请填写服务商提供的模型名称。'; return null; }
          return { ...(form.id ? { id: form.id } : {}), ...(!testing ? { name: form.name.trim() || new URL(base_url).hostname, balance:{...form.balance} } : {}), base_url, model, ...(form.api_key ? { api_key: form.api_key } : {}) };
        },
        async serviceAction(action, path, payload, success) {
          if (this.servicesBusy || this.destroyed) return false;
          const version = ++this.servicesVersion; this.servicesBusy = action; this.serviceError = ''; this.serviceMessage = '';
          try {
            const data = await this.serviceRequest(path, { method: action === 'delete' ? 'DELETE' : 'POST', body: JSON.stringify(payload) });
            if (version !== this.servicesVersion || this.destroyed) return false;
            if (data.ok === false) { this.serviceError = this.serviceErrorText(data.code); return false; }
            if (action === 'test') this.serviceMessage = '连接测试成功。仅发送了固定测试文本，没有读取聊天。';
            else { this.applyServiceList(data); this.serviceMessage = success; this.balanceVersion++; this.balanceInfo = {status:'loading',label:'余额查询中',items:[]}; this.loadBalance(true); }
            return true;
          } catch (error) { if (version === this.servicesVersion && !this.destroyed) this.serviceError = this.serviceErrorText(error.code); return false; }
          finally { if (version === this.servicesVersion) this.servicesBusy = ''; }
        },
        async saveAIService() {
          if (this.servicesBusy) return; const payload = this.servicePayload(); if (!payload) return;
          if (await this.serviceAction('save', '', payload, '服务已保存。')) { const id = this.lastSavedServiceId; this.clearServiceKey(); this.serviceForm = emptyServiceForm(); this.serviceEditorOpen = false; if (id) await this.activateAIService(id); }
        },
        async testAIService(service = null) { if (this.servicesBusy) return; const payload = service ? { id: service.id } : this.servicePayload(true); if (payload) await this.serviceAction('test', '/test', payload); },
        async activateAIService(id = null) { if (this.servicesBusy || (id !== null && !this.aiServices.some(service => service.id === id))) return; if (await this.serviceAction('activate', '/activate', { id }, id === null ? '已回退到原有 AI 配置。' : '已启用该服务，新分析将使用它。')) { this.clearServiceKey(); this.serviceEditorOpen = false; } },
        askDeleteService(id) { if (!this.servicesBusy) { this.serviceDeleteId = id; this.serviceError = ''; this.serviceMessage = ''; } },
        async deleteAIService(id) { if (this.servicesBusy || id !== this.serviceDeleteId || !this.aiServices.some(service => service.id === id)) return; if (await this.serviceAction('delete', `/${encodeURIComponent(id)}`, {}, '服务已删除；若它正在启用，已回退到原有配置。')) { this.serviceDeleteId = ''; if (this.serviceForm.id === id) { this.clearServiceKey(); this.serviceForm = emptyServiceForm(); this.serviceEditorOpen = false; } } },
        async closePet() { try { if (!await this.native('close_pet')) this.toast('可关闭当前窗口退出'); } catch (error) { this.toast(error.message); } },
        async loadPeople() {
          const version = ++this.peopleVersion, source = this.csvPath, format = this.sourceFormat;
          this.loadingPeople = true;
          try {
            const data = await this.request(`/api/people?${this.query()}`);
            if (version !== this.peopleVersion || source !== this.csvPath || format !== this.sourceFormat) return;
            const previousScope = this.wechatState.scope, recovered = !this.online;
            this.people = (data.conversations || (data.people || []).map(key => ({ id: '', name: key, key }))).map(p => ({ ...p, key: p.key || p.name, name: p.name || p.key }));
            this.previews = data.previews || {}; this.wechatState = data.wechat_state || {}; this.online = true;
            if (previousScope && previousScope !== this.wechatState.scope) { this.forgetDrafts(); this.inbox=[]; this.inboxLoaded=false; this.inboxScope=''; this.resetSelection(); this.personaSenderId = ''; this.personaPeople = []; this.retainedItems = []; this.failedAvatars = {}; }
            if (previousScope !== this.wechatState.scope && this.mode === 'panel' && this.activeTab === 'persona') this.loadPersonaPeople();
            const selected = this.people.find(p => this.selectedId ? p.id === this.selectedId : p.key === this.selectedKey);
            if (selected) this.selectedKey = selected.key;
            else if (this.selectedKey) this.resetSelection();
            this.error = '';
            if (recovered) this.retryBalanceAfterBackendRecovery();
          } catch (error) { if (version === this.peopleVersion) { this.error = error.message; this.online = false; } }
          finally { if (version === this.peopleVersion) this.loadingPeople = false; }
        },
        resetSelection() {
          this.selectionVersion++; this.aiVersion++; this.personaVersion++;
          this.selectedId = ''; this.selectedKey = ''; this.messages = []; this.members = []; this.selectedSenderId = ''; this.selectedMessageIds = [];
          this.aiResult = null; this.aiBusy = false; this.persona = null; this.personaJob = null; this.personaBusy = false; this.inputText = ''; this.showConversation = false; this.aiError = ''; this.personaError = '';
          this.lastMessagesFingerprint = ''; this.threadAnchor=''; this.hasNewer=false; this.unseenUpdates=false;
          this.draftLastId=''; this.editedReply=''; this.draftRetry=false; this.aiJob=null; this.copiedText=''; this.isGroup=false; this.readNote='';
          this.activeHint=''; this.draftUndo=null; this.draftNote=''; this.draftAnchors=[];
          this.loadingMembers=false; this.loadingMessages=false;
          this.openedMedia={}; this.failedMedia={}; this.mediaResults={};
          timers.clearTimeout(this.jobTimer); timers.clearTimeout(this.aiJobTimer);
        },
        async selectConversation(key, target={}) {
          const person=this.people.find(p=>p.key===key); if (!person) return;
          const changed=this.selectedId!==person.id || this.selectedKey!==person.key;
          if (changed) {
            this.keepDraft(); this.resetSelection(); this.selectedId=person.id || ''; this.selectedKey=person.key;
            this.contextDays=clampDays(this.savedSettings.context_days); this.aiMode='reply';
          }
          this.originTab=''; this.showConversation=true; this.error=''; this.threadAnchor=target.anchor || '';
          this.unseenUpdates=false;
          const token=this.selectionToken(), fingerprint=this.lastFingerprint;
          const [loaded]=await Promise.allSettled([this.loadMessages(false,false,target),this.loadMembers()]);
          if (token!==this.selectionToken() || this.destroyed) return;
          if (loaded.value) this.lastMessagesFingerprint=fingerprint;
          if (changed && !target.anchor) this.resumeDraft();
          if (target.anchor && loaded.value) this.centerAnchor();
          return loaded.value === true;
        },
        unread(person) { return this.wechatState.available && person?.wechat_state_available && Number.isInteger(person.unread_count) && person.unread_count >= 0 ? person.unread_count : null; },
        personName(person) {
          if (!person) return '未命名联系人';
          const identities = [person.sender_id, person.id];
          const known = person.sender_id ? this.personById.get(person.sender_id) : null;
          for (const name of [person.remark, person.remark_name, known?.remark, person.display_name, known?.display_name, person.nickname, person.nick_name, known?.nickname, person.name, person.sender]) {
            const friendly = displayName(name, identities); if (friendly) return friendly;
          }
          return person.is_self ? '我' : String(person.id || person.sender_id || '').endsWith('@chatroom') ? '未命名群聊' : '未命名联系人';
        },
        personSource(person) {
          if (!person) return '';
          const ids = [...(person.conversation_ids || []), person.sender_id, person.id];
          const raw = person.source_labels || person.conversation_names || [];
          const labels = [...new Set((Array.isArray(raw) ? raw : []).map(value => displayName(typeof value === 'object' ? value.name : value, ids)).filter(Boolean))];
          if (!labels.length) for (const id of person.conversation_ids || []) { const conversation = this.conversationById.get(id); if (conversation) labels.push(this.personName(conversation)); }
          const origin = labels.length ? `来自 ${labels.slice(0, 2).join(' · ')}${labels.length > 2 ? ` 等 ${labels.length} 个会话` : ''}` : person.is_self ? '我的微信账号' : person.sender_id && person.conversation_ids?.includes(person.sender_id) ? '与你的私聊' : String(person.id || '').endsWith('@chatroom') ? '微信群聊' : person.sender_id ? '暂无会话来源' : '微信会话';
          const duplicate = (person.sender_id ? this.personNameCounts : this.conversationNameCounts).get(this.personName(person)) > 1;
          return duplicate && person.last_message_at ? `${origin} · 最近 ${this.time(person.last_message_at)}` : origin;
        },
        personSearchText(person) { return [this.personName(person), ...[person.remark, person.nickname, person.display_name, person.name].map(value => displayName(value, [person.sender_id, person.id])), this.personSource(person)].join(' '); },
        personAvatarItem(person) {
          const id = person.sender_id || person.id;
          const known = this.conversationById.get(id);
          return { ...person, id, avatar_url: person.avatar_url || known?.avatar_url || '' };
        },
        personAvatar(person) { return this.avatar(this.personAvatarItem(person)); },
        personAvatarKey(person) { return this.avatarKey(this.personAvatarItem(person)); },
        failPersonAvatar(person) { this.failAvatar(this.personAvatarItem(person)); },
        avatarKey(item, message = false) { return `${this.sourceToken()}|${message ? item.sender_id : item.id}|${this.avatarUrl(item, message)}`; },
        avatarUrl(item, message = false) {
          let url = message ? item.sender_avatar_url : item.avatar_url;
          if (!(message ? item.sender_id : item.id)) return '';
          if (url?.startsWith('/api/avatar?') && this.wechatState.avatar_scope) {
            const params = new URLSearchParams(url.split('?')[1]);
            if (params.get('scope') === this.wechatState.avatar_scope && this.wechatState.avatar_revision) { params.set('v', this.wechatState.avatar_revision); url = `/api/avatar?${params}`; }
          }
          return this.assetUrl(url);
        },
        avatar(item, message = false) { return this.failedAvatars[this.avatarKey(item, message)] ? '' : this.avatarUrl(item, message); },
        failAvatar(item, message = false) { this.failedAvatars[this.avatarKey(item, message)] = true; },
        initials(name) { return Array.from(String(name || '？').trim())[0] || '？'; },
        time(value) { if (!value) return ''; const date = new Date(String(value).replace(' ', 'T')); return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }); },
        async loadMessages(older = false, silent = false, target = {}) {
          if (!this.selectedKey) return;
          const token = this.selectionToken(), version = ++this.messagesVersion;
          const pane = this.$refs?.messages, oldHeight=pane?.scrollHeight || 0, oldTop=pane?.scrollTop || 0;
          if (!silent) this.loadingMessages = true;
          try {
            const data = await this.request(`/api/messages?${this.query({ person: this.selectedKey, limit: '60', ...(target.anchor ? {anchor_id:target.anchor,anchor_sender:target.sender||''} : {}), ...(older && this.cursor ? { before: this.cursor } : {}) })}`);
            if (token !== this.selectionToken() || version !== this.messagesVersion) return false;
            const incoming = data.messages || [];
            if (older) { const keys = new Set(this.messages.map(m => m.page_key || m.message_id)); this.messages = [...incoming.filter(m => !keys.has(m.page_key || m.message_id)), ...this.messages]; }
            else {
              this.messages = incoming; this.hasNewer=!!data.has_newer; this.unseenUpdates=false;
              if (!target.anchor && this.selectedMessageIds.some(id=>!incoming.some(m=>m.message_id===id && m.sender_id===this.selectedSenderId))) {
                this.selectedMessageIds=[]; this.changeAiMode();
              }
            }
            this.hasMore = Boolean(data.has_more); this.cursor = data.next_cursor || '';
            if (!target.anchor) this.$nextTick?.(()=>{
              const current=this.$refs?.messages;
              if (current && token===this.selectionToken()) current.scrollTop=older?oldTop+current.scrollHeight-oldHeight:current.scrollHeight;
            });
            return true;
          } catch (error) { if (token === this.selectionToken() && version === this.messagesVersion) this.error = error.message; return false; }
          finally { if (version === this.messagesVersion) this.loadingMessages = false; }
        },
        async loadMembers() {
          if (!this.selectedId) { this.members = []; this.selectedSenderId = ''; return; }
          const token = this.selectionToken(); this.loadingMembers = true;
          try {
            const data = await this.request(`/api/assistant/people?${this.query({ conversation_id: this.selectedId })}`);
            if (token !== this.selectionToken()) return;
            this.members = (data.people || []).filter(member => member && member.sender_id);
            this.isGroup = this.selectedId.endsWith('@chatroom') || this.messages.some(m => m.conversation_type === 'group');
            if (!this.members.some(m => m.sender_id === this.selectedSenderId)) { const others = this.members.filter(m => !m.is_self); this.selectedSenderId = !this.isGroup ? (others.length === 1 ? others[0].sender_id : '') : ''; }
          } catch (error) { if (token === this.selectionToken()) { this.members = []; this.personaError = error.message; this.isGroup = this.selectedId.endsWith('@chatroom'); } }
          finally { if (token === this.selectionToken()) this.loadingMembers = false; }
        },
        memberChanged() { this.changeAiMode(); this.inputText=''; this.selectedMessageIds = this.selectedMessageIds.filter(id => this.messages.some(m => m.message_id === id && m.sender_id === this.selectedSenderId)); },
        toggleMessage(message) {
          if (!message.message_id || message.is_partial || !message.sender_id) { this.toast('这条消息的身份或正文尚未确认，暂不能用于分析'); return; }
          const id = message.message_id; this.changeAiMode();
          if (this.selectedSenderId === message.sender_id && this.selectedMessageIds.includes(id)) { this.selectedMessageIds = this.selectedMessageIds.filter(v => v !== id); return; }
          if (this.selectedSenderId !== message.sender_id) { this.selectedMessageIds = []; this.selectedSenderId = message.sender_id; this.inputText=''; }
          this.selectedMessageIds = [...this.selectedMessageIds, id].slice(-50);
        },
        useMessages() {
          this.switchInput(false);
          if (!this.selectedMessageIds.length && this.preferredSpeaker) this.toggleMessage(this.preferredSpeaker);
          this.restoreJob(); return this.openTab('reply');
        },
        analysisPayload(extra = {}) {
          return { conversation_id: this.selectedId, csv_path: this.csvPath || null, source_format: this.sourceFormat || null,
            sender_id: this.selectedSenderId, context_days: clampDays(this.contextDays), message_ids: [...this.selectedMessageIds], instruction: this.inputText.trim().slice(0, 2000), use_vision: false, ...extra };
        },
        contextChanged() { this.contextDays = clampDays(this.contextDays); this.changeAiMode(); },
        async copy(text) {
          if (!text) return;
          try { if (win.pywebview?.api?.copy_text) { const result = await this.native('copy_text', String(text)); if (result?.ok === false) throw new Error('copy failed'); } else await win.navigator.clipboard.writeText(String(text)); this.copiedText=String(text); this.act('done'); this.toast('已复制，去微信粘贴即可'); }
          catch (_) { this.toast('复制失败，请选中文字手动复制'); }
        },
        mediaNotice, mediaKind,
        evidenceStatus(status) { return ({ ready: '已识别', partial: '部分识别', pending: '尚未识别', unavailable: '附件不可用', error: '识别未完成', failed: '识别未完成' })[status] || '结果待确认'; },
        replyText(value) { return typeof value === 'object' && value ? String(value.text || value.reply || value.content || '') : String(value || ''); },
        replyLabel(value) { return typeof value === 'object' && value ? String(value.label || value.tone || '') : ''; },
        retentionLabel(item) { return item.status === 'retained' ? '已留存' : item.status === 'partial' ? '部分留存' : '未采集原文'; },
        readable(value) { if (value == null) return ''; if (Array.isArray(value)) return value.map(v => typeof v === 'object' ? this.readable(v) : String(v)).join('；'); if (typeof value === 'object') return Object.entries(value).filter(([key]) => !key.startsWith('_')).map(([key, v]) => `${key}：${this.readable(v)}`).join('\n'); return String(value); },
        mediaKey(item) { return `${this.sourceToken()}|${item.message_id || item.id}|${item.media_url || ''}`; },
        openMedia(item) { if (item.media_url) this.openedMedia[this.mediaKey(item)] = true; },
        failMedia(item) { this.failedMedia[this.mediaKey(item)] = true; },
        async recognize(message) {
          const token = this.selectionToken(), key = this.mediaKey(message); if (!message.message_id || this.mediaResults[key]?.busy) return;
          this.mediaResults[key] = { busy: true, text: '已提交本地识别' };
          try {
            const job = await this.request('/api/media-analysis', { method: 'POST', body: JSON.stringify({ person: this.selectedKey, csv_path: this.csvPath || null, source_format: this.sourceFormat || null, message_ids: [message.message_id], use_vision: false }) });
            const poll = async () => {
              if (this.destroyed || token !== this.selectionToken()) return;
              try { const result = await this.request(`/api/media-analysis/${encodeURIComponent(job.id)}`);
                if (token !== this.selectionToken()) return;
                if (result.status === 'completed') { const items = result.results || []; this.mediaResults[key] = { busy: false, text: items.map(i => i.text || this.evidenceStatus(i.status)).join('\n'), warnings: items.flatMap(i => i.warnings || []) }; return; }
                if (result.status === 'failed') throw new Error(result.error || '识别失败');
                this.mediaTimers[key] = timers.setTimeout(poll, 1800);
              } catch (error) { this.mediaResults[key] = { busy: false, text: error.message }; }
            }; poll();
          } catch (error) { if (token === this.selectionToken()) this.mediaResults[key] = { busy: false, text: error.message }; }
        },
        async loadPersonaPeople() {
          const version = ++this.personaPeopleVersion, source = this.sourceToken();
          this.loadingPersonaPeople = true;
          try {
            const data = await this.request(`/api/assistant/people?${this.query()}`);
            if (version !== this.personaPeopleVersion || source !== this.sourceToken()) return;
            this.personaPeople = (data.people || []).filter(person => person.sender_id);
            if (!this.personaPeople.some(person => person.sender_id === this.personaSenderId)) { this.personaSenderId = ''; this.persona = null; }
            if (!this.personaSenderId && this.personaPeople.some(person => person.sender_id === this.selectedSenderId)) this.personaSenderId = this.selectedSenderId;
            if (this.personaSenderId && !this.personaBusy) this.loadPersona();
          } catch (error) { if (version === this.personaPeopleVersion && source === this.sourceToken()) this.personaError = error.message; }
          finally { if (version === this.personaPeopleVersion) this.loadingPersonaPeople = false; }
        },
        personaChanged() { this.personaVersion++; this.persona = null; this.personaJob = null; this.personaBusy = false; this.personaError = ''; timers.clearTimeout(this.jobTimer); this.loadPersona(); },
        async loadPersona() {
          if (!this.personaSenderId) return;
          const source = this.sourceToken(), version = ++this.personaVersion, sender = this.personaSenderId;
          this.personaError = '';
          try {
            const data = await this.request(`/api/assistant/profile?${this.query({ sender_id: sender })}`);
            if (source === this.sourceToken() && version === this.personaVersion && sender === this.personaSenderId) {
              this.persona = data.binding_state === 'matched' && data.exists ? data.profile : null; this.personaError = data.binding_state==='missing' ? '' : data.message || '';
            }
          } catch (error) { if (source === this.sourceToken() && version === this.personaVersion) this.personaError = error.message; }
        },
        async generatePersona() {
          if (!this.personaSenderId || this.personaBusy) return;
          const source = this.sourceToken(), version = ++this.personaVersion, sender = this.personaSenderId;
          const current = () => source === this.sourceToken() && version === this.personaVersion && sender === this.personaSenderId;
          this.personaBusy = true; this.personaError = '';
          try {
            const job = await this.request('/api/assistant/jobs', { method: 'POST', body: JSON.stringify({ kind: 'profile', sender_id: sender, csv_path: this.csvPath || null, source_format: this.sourceFormat || null, use_vision: false }) });
            if (!current()) return;
            this.personaJob = job;
            const poll = async () => {
              if (this.destroyed || !current()) return;
              try { const result = await this.request(`/api/assistant/jobs/${encodeURIComponent(job.id)}?${this.query()}`);
                if (!current()) return;
                this.personaJob = result;
                if (result.status === 'completed') { this.personaBusy = false; await this.loadPersona(); return; }
                if (result.status === 'failed') throw new Error(result.error || '画像生成未完成');
                this.jobTimer = timers.setTimeout(poll, 1800);
              } catch (error) { if (current()) { this.personaError = error.message; this.personaBusy = false; } }
            }; poll();
          } catch (error) { if (current()) { this.personaError = error.message; this.personaBusy = false; } }
        },
        async loadRetention() {
          const version = ++this.retentionVersion, source = this.sourceToken(); this.retentionBusy = true; this.retentionError = '';
          try {
            const params = { limit: '100', ...(this.wechatState.scope ? { scope: this.wechatState.scope } : {}) };
            if (this.retentionScope === 'current' && this.selectedId) params.conversation_id = this.selectedId;
            const data = await this.request(`/api/recalls?${new URLSearchParams(params)}`);
            if (version !== this.retentionVersion || source !== this.sourceToken()) return;
            this.retainedItems = data.items || []; this.retainedTotal = data.total || 0; this.retentionNotice = this.readable(data.limitations) || '';
          } catch (error) { if (version === this.retentionVersion) this.retentionError = error.message; }
          finally { if (version === this.retentionVersion) this.retentionBusy = false; }
        },
        connectEvents() {
          if (!win.EventSource || this.stream) return;
          this.stream = new win.EventSource(`${this.base}/api/events`);
          this.stream.onopen = () => { this.streamConnected = true; };
          this.stream.onerror = () => { this.streamConnected = false; };
          this.stream.addEventListener('messages', event => {
            let data = {}; try { data = JSON.parse(event.data); } catch (_) { /* notification without a payload */ }
            this.scheduleChange(data);
          });
        },
        schedulePoll() { if (this.destroyed) return; this.pollTimer = timers.setTimeout(async () => { await this.refresh(); this.schedulePoll(); }, this.mode === 'panel' ? 6000 : 20000); },
        dispose() { this.destroyed = true; this.disposeDaily(); this.clearServiceKey(); this.servicesVersion++; this.balanceVersion++; timers.clearTimeout(this.balanceTimer); this.cancelPaintWaits(); this.stopPetGesture(); for (const record of [...surfaceAnimations.values()]) record.finish(); this.cancelDragFrame(this.drag); this.drag = null; this.stream?.close(); this.stream = null; for (const key of ['pollTimer', 'closeTimer', 'jobTimer', 'aiJobTimer', 'noticeTimer']) timers.clearTimeout(this[key]); Object.values(this.mediaTimers).forEach(timer => timers.clearTimeout(timer)); win.removeEventListener?.('pywebviewready', this.loadSettings); win.removeEventListener?.('pet-tray-command', this.onTrayCommand); for (const event of ['pointerup','pointercancel','blur']) win.removeEventListener?.(event, this.endDrag); },
      },
      mounted() { this.mountDaily(); this.loadSettings(); this.loadBalance(); this.scheduleBalance(); win.addEventListener?.('pywebviewready', this.loadSettings); win.addEventListener?.('pet-tray-command', this.onTrayCommand); for (const event of ['pointerup','pointercancel','blur']) win.addEventListener?.(event, this.endDrag); this.refresh(); this.connectEvents(); this.schedulePoll(); },
      beforeUnmount() { this.dispose(); },
    };
  }
  const exported = { createDefinition, clampDays, mediaNotice, mediaKind, apiBase };
  if (typeof module !== 'undefined' && module.exports) module.exports = exported;
  else { global.PetUI = exported; if (global.Vue) global.Vue.createApp(createDefinition()).mount('#pet-app'); }
})(typeof window === 'undefined' ? globalThis : window);
