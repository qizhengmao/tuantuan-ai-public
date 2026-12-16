/* Text stays in the current renderer. Jobs follow the exact source, conversation,
   sender and selected turn, even if the user visits another conversation. */
(function (root) {
  'use strict';
  const tones = {
    natural: '', short: '平时偏好短句。', warm: '平时语气温和。', formal: '平时偏好得体、克制的措辞。',
  };
  const styles = {'接个梗':'playful', '说重点':'direct', '短一点':'brief', '委婉拒绝':'decline', '温和点':'warm'};
  const scenes = {playful:'顺着梗接', work:'先说重点', care:'认真听', casual:'自然接话'};
  const sceneLabel = info => info?.scene === 'care' && info?.style === 'playful' ? scenes.care
    : Object.keys(styles).find(key => styles[key] === info?.style) || scenes[info?.scene] || '';
  const ttl = 30 * 60 * 1000;
  const idOf = vm => JSON.stringify([vm.sourceToken(), vm.selectedId, vm.selectedSenderId, vm.aiMode]);
  // Defaults for future requests (such as tone) must not detach an in-flight
  // result. The submitted instruction is already fixed in the job payload.
  const turnOf = vm => JSON.stringify([vm.selectedMessageIds, vm.contextDays, vm.inputText]);
  const extract = data => String(data?.suggested_reply || data?.simulated_reply || data?.reply || '');
  const latest = vm => vm.messages.filter(m => m.sender_id === vm.selectedSenderId && !m.is_partial).at(-1)?.message_id || '';
  const optionsOf = data => [extract(data), ...(Array.isArray(data?.alternative_replies) ? data.alternative_replies : [])];
  // Only send the model's own previous choices on an explicit rewrite. A
  // hand-edited draft never joins a request, including one for pasted text.
  function previousChoices(vm, variation) {
    if (!variation || vm.currentMode !== 'reply' || !vm.currentResult || vm.draftStale) return [];
    return [...new Set(optionsOf(vm.currentResult).map(v => vm.replyText(v).trim()).filter(Boolean))]
      .slice(0,3).map(v => Array.from(v).slice(0,500).join(''));
  }
  const snapshot = (result, edited, last='', anchors=[]) => result ? {result,edited,last,anchors} : null;
  function createDrafts(timers) {
    const drafts = new Map(), recent = new Map();
    let pasteTicket = 0;
    function prune(all = false) {
      const expiry = Date.now() - ttl;
      for (const [id, d] of drafts) {
        if (all || d.time < expiry || drafts.size > 20) {
          timers.clearTimeout(d.timer);
          drafts.delete(id);
        }
      }
      for (const [id, d] of recent) if (all || d.time < expiry || recent.size > 20) recent.delete(id);
    }
    function synchronize(vm, d, force = false) {
      if (vm.destroyed || vm.pasteMode || drafts.get(d.id) !== d || idOf(vm) !== d.id) return;
      if (!force && (vm.aiVersion !== d.version || turnOf(vm) !== d.turn)) return;
      vm.aiBusy = d.busy; vm.aiJob = d.job; vm.aiError = d.error;
      vm.aiResult = d.result; vm.editedReply = d.edited;
      vm.draftLastId = d.last; vm.draftAnchors = d.anchors; vm.draftRetry = d.retry;
      vm.draftUndo = d.undo; vm.draftNote = d.note;
      if (d.result && !force && !d.busy) vm.showDraftResult();
    }
    const active = (vm, d) => !vm.destroyed && drafts.get(d.id) === d && vm.sourceToken() === d.source;
    async function poll(vm, d) {
      if (!active(vm, d)) return;
      try {
        const job = await vm.request(d.url);
        if (!active(vm, d)) return;
        d.job = job;
        if (job.status === 'completed') {
          const data = job.result;
          if (!data || data.sender_id !== d.sender || data.conversation_id !== d.conversation) {
            d.error = '返回结果的身份已变化，请重新选择'; d.busy = false;
          } else if ((data.reply_unchanged || data.reply_blocked) && d.result) {
            d.note = data.reply_blocked ? data.safety_note + ' 已保留原稿。' : '这次说法差不多，已保留原稿。';
            d.busy = false;
          } else {
            d.undo = snapshot(d.result,d.edited,d.last,d.anchors);
            d.result = data; d.edited = extract(data); d.busy = false;
            d.last = d.requestLast; d.anchors = d.requestAnchors;
          }
        } else if (job.status === 'failed') {
          d.error = job.error || '分析未完成'; d.busy = false;
        } else if (Date.now() - d.time >= ttl) {
          d.error = '生成等待时间过长，请稍后重新查看。'; d.busy = false;
        } else d.timer = timers.setTimeout(() => poll(vm, d), 1250);
      } catch (error) {
        d.busy = false; d.error = error.message; d.retry = true;
      }
      synchronize(vm, d);
    }
    return {
      data: () => ({
        pasteMode: false, pasteText: '', pasteInstruction: '', pasteResult: null, pasteError: '',
        pasteBusy: false, pasteEdited: '', pasteKind: 'reply', pasteTime: 0,
        editedReply: '', draftLastId: '', draftRetry: false, activeHint: '', pasteHint: '', copiedText: '',
        draftUndo:null, pasteUndo:null, draftNote:'', pasteNote:'', draftAnchors:[],
      }),
      computed: {
        currentMode() { return this.pasteMode ? this.pasteKind : this.aiMode; },
        currentResult() { return this.pasteMode ? this.pasteResult : this.aiResult; },
        currentProblem() { return this.pasteMode ? this.pasteError : this.aiError; },
        currentBusy() { return this.pasteMode ? this.pasteBusy : this.aiBusy; },
        currentHint() { return this.pasteMode ? this.pasteHint : this.activeHint; },
        currentUndo() { return this.pasteMode ? this.pasteUndo : this.draftUndo; },
        currentNote() { return this.pasteMode ? this.pasteNote : this.draftNote; },
        draftQuote() {
          if (this.pasteMode || !this.currentResult || !this.draftAnchors.length) return '';
          const ids = new Set(this.draftAnchors);
          const rows = this.messages.filter(m => m.sender_id === this.selectedSenderId && !m.is_partial && ids.has(m.message_id));
          if (rows.length !== ids.size) return '这条消息已不在列表中，请核对原对话';
          return rows.map(m => m.transcript || m.content || '[媒体消息]').join(' / ').slice(0,160);
        },
        voiceLabel() {
          const v = this.currentResult?.reply_voice;
          if (!v) return '';
          const history = !this.pasteMode && this.currentResult.style_context?.history_voice;
          const scope = this.currentResult.style_context?.voice_scope;
          const learned = history ? (scope==='和这个人私聊' || scope==='和这个人谈工作'
            ? '参考你和对方的说话习惯' : '参考我的表达画像') : '';
          const base = this.pasteMode ? '只看粘贴内容' : v.pairs
            ? (v.group ? '参考群里相邻的 ' : '参考你们的 ') + v.pairs + ' 次来回'
            : learned ? '' : '暂无合适的对话样本';
          return [base, sceneLabel(v), learned].filter(Boolean).join(' · ');
        },
        generationLabel() {
          if (this.currentBusy) return '正在生成…';
          if (this.currentMode === 'meaning') return '看看可能的含义';
          if (!this.currentResult) return '生成回复建议';
          if (this.currentHint && styles[this.currentHint] !== this.currentResult.reply_voice?.style) {
            return '按「' + this.currentHint + '」改写';
          }
          if (this.draftStale) return this.selectedMessageIds.length ? '结合新消息改写' : '根据新消息重新生成';
          return '再生成一版';
        },
        draftOptions() {
          const result=this.currentResult;
          if (!result) return [];
          const options=Array.isArray(result.reply_options) && result.reply_options.length ? result.reply_options : optionsOf(result);
          return options.filter(v=>this.replyText(v).trim() && this.replyText(v).trim()!==this.draftText.trim());
        },
        draftText() { return this.pasteMode ? this.pasteEdited : this.editedReply; },
        draftStale() { return !this.pasteMode && !!this.aiResult && !!this.draftLastId && !!latest(this) && this.draftLastId !== latest(this); },
        canGenerate() { return this.pasteMode ? !this.pasteBusy && !!this.pasteText.trim() : this.canAnalyze; },
        draftChoices() {
          return this.currentMode === 'meaning'
            ? ['对方在等什么', '哪里需要确认', '怎么问更自然']
            : ['自动', ...Object.keys(styles)];
        },
        originalSelection() {
          if (this.selectedMessages.length) return this.selectedMessages.map(m => m.transcript || m.content || '[媒体消息]').join(' / ');
          const last = this.messages.filter(m => m.sender_id === this.selectedSenderId && !m.is_partial).at(-1);
          return last?.transcript || last?.content || '';
        },
      },
      methods: {
        viewQuote(anchor) {
          if (this.pasteMode || !this.selectedMember) return;
          const id = anchor || latest(this);
          this.activeTab = 'recent'; this.showConversation = true;
          if (id && this.messages.some(m => m.message_id === id && m.sender_id === this.selectedSenderId)) {
            this.centerAnchor(id);
          } else this.toast('请在原对话中核对消息');
        },
        writeDraft(value) {
          if (this.pasteMode) { this.pasteEdited = value; this.pasteTime = Date.now(); this.pasteNote = ''; }
          else {
            this.editedReply = value; this.draftNote = '';
            const record = drafts.get(idOf(this));
            if (record) { record.edited = value; record.note = ''; record.time = Date.now(); }
          }
          this.copiedText = '';
        },
        adoptReply(value) {
          if (this.currentBusy || !value || value === this.draftText) return;
          const backup = snapshot(this.currentResult, this.draftText, this.draftLastId, this.draftAnchors);
          if (this.pasteMode) this.pasteUndo = backup;
          else {
            const record = drafts.get(idOf(this));
            if (record) record.undo = backup;
            this.draftUndo = backup;
          }
          this.writeDraft(value);
        },
        undoReply() {
          const prior = this.currentUndo;
          if (!prior || this.currentBusy) return;
          if (this.pasteMode) {
            this.pasteResult = prior.result; this.pasteUndo = null; this.pasteError = '';
          } else {
            const record = drafts.get(idOf(this));
            if (!record || record.turn !== turnOf(this)) return;
            Object.assign(record,prior,{undo:null,error:'',retry:false});
            this.aiResult = prior.result; this.draftLastId = prior.last; this.draftAnchors = prior.anchors;
            this.draftUndo = null; this.aiError = ''; this.draftRetry = false;
          }
          this.writeDraft(prior.edited);
        },
        showDraftResult() {
          if (this.activeTab !== 'reply' || this.mode !== 'panel') return;
          this.$nextTick?.(() => {
            const box = this.$refs?.result;
            if (box) box.scrollIntoView({block:'start', behavior:this.reducedMotion() ? 'auto' : 'smooth'});
          });
        },
        forgetDrafts() { prune(true); this.changeAiMode(); this.clearPaste(); },
        clearPaste() {
          pasteTicket++; this.pasteTime = 0; this.pasteText = ''; this.pasteInstruction = ''; this.pasteEdited = '';
          this.pasteError = ''; this.pasteBusy = false; this.pasteResult = null; this.copiedText = '';
          this.pasteHint = ''; this.pasteUndo = null; this.pasteNote = '';
        },
        invalidatePaste(resetHint=false) {
          pasteTicket++; this.pasteTime = Date.now(); this.pasteResult = null; this.pasteEdited = '';
          this.pasteBusy = false; this.pasteError = ''; this.copiedText = '';
          this.pasteUndo = null; this.pasteNote = '';
          if (resetHint === true) this.pasteHint = '';
        },
        checkDraftLifetime() {
          prune();
          if (this.pasteTime && Date.now() - this.pasteTime > ttl && !this.pasteBusy && !this.pasteFocused()) this.clearPaste();
          if ((this.aiResult || this.aiBusy) && !drafts.has(idOf(this)) && !this.pasteFocused()) this.changeAiMode();
        },
        pasteFocused() { return Boolean(this.$refs?.draftForm?.contains?.(root.document?.activeElement)); },
        disposeDrafts() { pasteTicket++; prune(true); },
        keepDraft() {
          if (!this.selectedId || !this.selectedSenderId) return;
          const session = drafts.get(idOf(this));
          if (session && session.version === this.aiVersion) session.edited = this.editedReply;
          recent.set(JSON.stringify([this.sourceToken(), this.selectedId]), {
            sender:this.selectedSenderId, ids:[...this.selectedMessageIds], text:this.inputText, days:this.contextDays,
            mode:this.aiMode, hint:this.activeHint, time:Date.now(),
          });
          prune();
        },
        resumeDraft(target=null) {
          prune();
          const d = recent.get(JSON.stringify([this.sourceToken(), this.selectedId]));
          if (!d || !this.members.some(m => m.sender_id === d.sender)) return;
          if (target && (d.sender !== target.sender || JSON.stringify(d.ids) !== JSON.stringify(target.ids))) return;
          if (d.ids.some(id => !this.messages.some(m => m.sender_id === d.sender && m.message_id === id))) return;
          this.selectedSenderId = d.sender; this.selectedMessageIds = [...d.ids]; this.contextDays = d.days;
          this.inputText = d.text; this.aiMode = d.mode; this.activeHint = d.hint;
          this.restoreJob();
          return true;
        },
        restoreJob() {
          prune();
          const d = drafts.get(idOf(this));
          if (!d || d.turn !== turnOf(this)) return;
          d.version = this.aiVersion; synchronize(this, d, true);
        },
        changeAiMode(resetHint=true) {
          this.aiVersion++; this.aiBusy = false; this.aiResult = null; this.aiError = ''; this.aiJob = null;
          this.draftLastId = ''; this.draftAnchors = []; this.editedReply = ''; this.copiedText = ''; this.draftRetry = false;
          if (resetHint) this.activeHint = '';
          this.draftUndo = null; this.draftNote = '';
        },
        switchKind(mode) {
          if (this.currentMode === mode) return;
          if (this.pasteMode) { this.pasteKind = mode; this.invalidatePaste(true); return; }
          this.changeAiMode(); this.aiMode = mode; this.restoreJob();
          if (this.aiResult || this.aiBusy) this.activeHint = drafts.get(idOf(this))?.hint || '';
        },
        switchInput(paste) {
          if (this.pasteMode === paste) return;
          this.pasteMode = paste; this.copiedText = '';
          if (!paste) this.restoreJob();
          else this.$nextTick?.(() => this.$refs?.pasted?.focus());
        },
        openPaste() { this.switchInput(true); return this.openTab('reply'); },
        applyIntention(value) {
          if (this.currentBusy || !this.draftChoices.includes(value)) return;
          const hint = value === '自动' || this.currentHint === value ? '' : value;
          if (this.pasteMode) this.pasteHint = hint;
          else this.activeHint = hint;
        },
        draftParams(variation) {
          const prompt = this.pasteMode ? this.pasteInstruction : this.inputText;
          const focus = this.currentMode === 'meaning' ? this.currentHint : '';
          const limit = this.pasteMode ? 1000 : 2000;
          const tone = this.currentHint ? '' : tones[this.settings.reply_tone];
          const instruction = [prompt.trim(), focus, tone].filter(Boolean).join('\n');
          return {instruction:instruction.length <= limit ? instruction : prompt.trim().slice(0,limit),
            reply_style:styles[this.currentHint] || 'auto', avoid_replies:previousChoices(this,variation)};
        },
        async pasteGenerate(variation=false) {
          if (!this.pasteText.trim() || this.pasteBusy) return;
          const ticket = ++pasteTicket;
          this.pasteTime = Date.now(); this.pasteBusy = true; this.pasteError = ''; this.copiedText = ''; this.pasteNote = '';
          const draft = {kind:this.pasteKind === 'meaning' ? 'interpret' : 'recommend',
                         text:this.pasteText.trim().slice(0,4000), ...this.draftParams(variation)};
          try {
            const result = await this.request('/api/assistant/paste', {long:true, method:'POST',body:JSON.stringify(draft)});
            if (ticket !== pasteTicket || this.destroyed) return;
            if ((result.reply_unchanged || result.reply_blocked) && this.pasteResult) {
              this.pasteNote = result.reply_blocked ? result.safety_note + ' 已保留原稿。' : '这次说法差不多，已保留原稿。';
            }
            else {
              this.pasteUndo = snapshot(this.pasteResult,this.pasteEdited);
              this.pasteResult = result; this.pasteEdited = extract(result);
            }
            if (this.pasteMode) this.showDraftResult();
          } catch (error) { if (ticket === pasteTicket) this.pasteError = error.message; }
          finally { if (ticket === pasteTicket) this.pasteBusy = false; }
        },
        async analyze(variation = false) {
          const rewrite = variation === true || (this.currentMode === 'reply' && !!this.currentResult);
          if (this.pasteMode) return this.pasteGenerate(rewrite);
          if (!this.canAnalyze) return;
          const id = idOf(this), previous = drafts.get(id);
          if (previous?.busy && previous.turn === turnOf(this)) { this.restoreJob(); return; }
          if (previous) timers.clearTimeout(previous.timer);
          const payload = this.analysisPayload({ kind:this.aiMode === 'meaning' ? 'interpret' : 'recommend',
                                                  ...this.draftParams(rewrite) });
          // Pin the displayed quote even when the picker is on “latest”.
          // Sync may receive another message while this request is in flight.
          if (!payload.message_ids.length && latest(this)) payload.message_ids = [latest(this)];
          const keep = !!this.aiResult && previous?.turn === turnOf(this);
          const d = {id, turn:turnOf(this), time:Date.now(), source:this.sourceToken(), version:++this.aiVersion,
            conversation:this.selectedId, sender:this.selectedSenderId, last:keep ? this.draftLastId : '', job:null, timer:null,
            anchors:keep ? this.draftAnchors : [], requestAnchors:payload.message_ids,
            hint:this.activeHint, requestLast:latest(this), note:'', undo:keep ? this.draftUndo : null,
            error:'', result:keep ? this.aiResult : null, edited:keep ? this.editedReply : '',
            busy:true, retry:false, url:''};
          drafts.delete(id); drafts.set(id,d); this.copiedText = ''; prune(); synchronize(this,d);
          const query = this.query();
          try {
            const response = await this.request('/api/assistant/jobs',{method:'POST',body:JSON.stringify(payload)});
            if (!active(this,d)) return;
            if (!response.id) throw new Error('未收到有效的任务编号，请检查本地连接。');
            d.job = response; d.url = '/api/assistant/jobs/' + encodeURIComponent(response.id) + '?' + query;
            synchronize(this,d); await poll(this,d);
          } catch(error) {
            d.busy = false; d.error = error.message; synchronize(this,d);
          }
        },
        async retryDraftRead() {
          const d = drafts.get(idOf(this));
          if (!d?.retry || !d.url || d.busy || d.turn !== turnOf(this)) return;
          d.busy = true; d.retry = false; d.error = ''; synchronize(this,d);
          return poll(this,d);
        },
      }
    };
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {createDrafts};
  else root.TuanDrafts = {createDrafts};
})(typeof window === 'undefined' ? globalThis : window);
