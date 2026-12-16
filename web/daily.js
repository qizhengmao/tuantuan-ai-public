/* Daily inbox, reminder preferences and non-intrusive native sign.
 * These methods are shared by the transparent pet and the roomy desk. */
(function (root) {
  'use strict';
  const tabs = [
    {id:'today', label:'待跟进', short:'今日', icon:'Inbox', caption:'可能漏回的消息'},
    {id:'recent', label:'最近会话', short:'会话', icon:'MessagesSquare', caption:'查看原消息'},
    {id:'reply', label:'回复与含义', short:'助手', icon:'Sparkles', caption:'起草或读懂一句话'},
    {id:'persona', label:'人物画像', short:'人物', icon:'ContactRound', caption:'回顾和谁聊过'},
    {id:'settings', label:'设置', short:'设置', icon:'Settings', caption:'提醒、外观与 AI'},
  ];
  const reminders = {
    reminder_mode:'important', quiet_enabled:false, quiet_start:'23:00', quiet_end:'08:00',
    pause_until:0, mention_name:'', reply_tone:'natural', sync_read:true,
  };
  const UiIcon = {
    props:{name:String, size:{type:[Number,String],default:18}},
    render() {
      const {h} = root.Vue;
      const icon = root.lucide?.[this.name] || root.lucide?.Circle;
      if (!icon) return null;
      const [,attributes,paths] = icon;
      return h('svg',{...attributes, width:this.size,height:this.size,'stroke-width':1.85,'aria-hidden':true,
        class:'ui-icon'},paths.map(([tag,attrs])=>h(tag,attrs)));
    }
  };
  const seconds = () => Math.floor(Date.now()/1000);
  function localMinute(instant) {
    const stamp=new Date(instant);
    return new Date(+stamp-stamp.getTimezoneOffset()*60000).toISOString().slice(0,16);
  }
  function dateOf(value) {
    if (typeof value === 'number' || /^\d{9,13}$/.test(value)) return new Date(+value * (+value > 1e11 ? 1 : 1000));
    return new Date(String(value).replace(' ', 'T'));
  }
  function formatTime(value, now, explicit=false) {
    if (!value) return '';
    const date = dateOf(value);
    if (!Number.isFinite(date.getTime())) return '';
    const today = new Date(now*1000);
    const day = d => Date.UTC(d.getFullYear(),d.getMonth(),d.getDate()) / 86400000;
    const offset = day(today) - day(date);
    const clock = [date.getHours(),date.getMinutes()].map(n=>String(n).padStart(2,'0')).join(':');
    if (!offset) return (explicit ? '今天 ' : '') + clock;
    const name = offset === 1 ? '昨天' : offset === -1 ? '明天' : (date.getMonth()+1)+'月'+date.getDate()+'日';
    return name+(explicit?' '+clock:'');
  }
  function createDaily(win, timers) {
    let signTimer, idleTimer, actionTimer, timeTimer, dueTimer, refreshTimer, pendingCheck, pointerFrame;
    let hoverEvent, idleStep=0, readVersion=0, opening=0, requestedKey='', signalsEnabled=false;
    const desk = ['/', '/daily'].includes(win.location?.pathname);
    const stop = timer => { if (timer != null) timers.clearTimeout(timer); };
    const nudge = (vm, text) => { vm.inboxError = text; if (vm.activeTab !== 'today') vm.toast(text); };
    const shakeOff = vm => { stop(signTimer); vm.signInfo=null; };
    return {
      data: () => ({
        desk, clockNow:seconds(), inboxScope:'', inbox:[], inboxError:'', loadingInbox:false,
        inboxLoaded:false, inboxSection:'open', inboxSearch:'', loadingTarget:'', actionBusy:false, latestAction:null,
        activeItem:'', originTab:'', inboxLimit:20, snoozeItem:null, snoozeError:'', snoozeWhen:'',
        readPending:false, readNote:'', desktopRead:false,
        canOpenDesk:false, openingDesk:false,
        signInfo:null, signalCount:0, signQuiet:false, lastReminderKey:'', signPreviewStatus:'',
        scenery:'idle', gaze:{x:0,y:0}, pointerOver:false, settingsSaving:false,
        peopleLimit:36, onlyUnread:false, hasNewer:false, unseenUpdates:false, threadAnchor:'',
        directoryFingerprint:'', followupFingerprint:'', syncDirty:true, lastNoticeAt:0,
        delays:[[10,'10 分钟后'],[30,'30 分钟后'],[60,'1 小时后'],[180,'3 小时后'],[-1,'明早 9 点'],[1440,'24 小时后']],
        previewActions:[['wave','挥手'],['pat','摸头'],['stretch','伸懒腰'],['look','张望'],['think','思考'],['sign','举牌']],
        settingsTabs:[['reminders','提醒'],['appearance','外观'],['ai','AI 服务'],['sync','同步']],
        inboxSections:[['open','待回'],['later','稍后'],['done','已处理']],
      }),
      computed:{
        menuTabs() { return this.tabs.filter(tab=>tab.id!=='retained'); },
        navTabs() { return this.tabs.filter(tab=>tab.id!=='settings'); },
        pendingItems() { return this.inbox.filter(item=>['due','open'].includes(item.status)); },
        pendingCount() { return this.inboxLoaded ? this.pendingItems.length : this.signalCount; },
        sectionCounts() { return {open:this.pendingCount,later:this.inbox.filter(x=>x.status==='later').length,done:this.inbox.filter(x=>x.status==='done').length}; },
        visibleItems() {
          const list = this.inboxSection==='open' ? this.pendingItems : this.inbox.filter(item=>item.status===this.inboxSection);
          const query = this.inboxSearch.trim().toLowerCase();
          if (!query) return list;
          return list.filter(row=>[this.itemName(row),this.itemGroup(row),row.excerpt,row.reason].some(s=>String(s||'').toLowerCase().includes(query)));
        },
        itemInFocus() { return this.visibleItems.find(item=>item.key===this.activeItem) || this.visibleItems[0]; },
        threadTask() { return this.inbox.find(row=>row.conversation_id===this.selectedId && row.sender_id===this.selectedSenderId && row.status!=='done' && row.message_ids.some(id=>this.selectedMessageIds.includes(id))); },
        progressCount() { return this.pendingItems.filter(item=>item.priority==='important' || item.status==='due').length; },
        totalUnread() { return this.people.reduce((n,p)=>n+(this.unread(p)||0),0); },
        chatList() { return this.onlyUnread && !this.fileLibrary ? this.sortedPeople.filter(p=>this.unread(p)>0) : this.sortedPeople; },
        activeChat() { return this.chatList.find(p=>this.selectedId ? p.id===this.selectedId : p.key===this.selectedKey); },
        preferredSpeaker() {
          const options = this.messages.filter(m=>m.sender_id && !m.is_self && !m.is_mine && m.message_id && !m.is_partial);
          return options.at(-1);
        },
        selectedOthers() { return this.members.filter(m=>!m.is_self); },
        sharedThreads() {
          const ids=new Set(this.selectedPersonaPerson?.conversation_ids || []);
          return this.people.filter(p=>ids.has(p.id) && this.previews[p.key]?.count)
            .sort((a,b)=>String(this.previews[b.key].time).localeCompare(String(this.previews[a.key].time)));
        },
        activeFollowup() { return this.inbox.find(row=>row.key===this.lastReminderKey && ['open','due'].includes(row.status)); },
        quietPaused() { return +this.settings.pause_until > this.clockNow; },
        noInterruptions() { return this.settings.reminder_mode==='off' || this.quietPaused || this.signQuiet; },
        signCaption() {
          const s = this.signInfo;
          if (!s) return '';
          if (s.preview) return '提醒到啦';
          if (s.kind==='due') return s.count>1 ? s.count+' 件到点了' : '提醒到点了';
          return s.kind==='important' ? s.count+' 条先看看' : s.count+' 条可能要回';
        },
        friendAction() {
          if (this.isPetDragging) return 'drag';
          if (this.signInfo && this.mode!=='panel') return 'sign';
          if (this.gestureAction && this.mode!=='panel') return this.gestureAction;
          if (this.scenery!=='idle') return this.scenery;
          if (this.aiBusy || this.pasteBusy || this.personaBusy) return 'think';
          return 'idle';
        },
        petActionAvailable() { return ['builtin-tuan','builtin-ling'].includes(this.effectiveSkin.id); },
        syncUncertain() {
          if (this.online && this.fileLibrary) return !['empty','ready'].includes(this.liveState.history.stage);
          const c = this.liveState.capture;
          return !this.online || this.syncCatchingUp || !!c?.last_error || ['partial_summary','partial_messages','unavailable'].includes(c?.mode) ||
            ['unavailable','stale'].includes(c?.freshness_state);
        },
        pendingTitle() {
          if (this.firstLibrary && !this.pendingCount) return '从一份聊天记录开始';
          if (this.fileLibrary && this.historyBusy && !this.pendingCount) return '正在整理聊天记录';
          if (this.loadingInbox && !this.inboxLoaded) return '正在查看最近的消息';
          if (!this.pendingCount) return this.inboxError ? '暂时读不到待回消息' : this.syncCatchingUp ? '正在核对最近的消息' :
            this.syncUncertain ? '暂时无法确认待回' : '暂时没有待回消息';
          return this.progressCount ? this.progressCount+' 件值得先看' : this.pendingCount+' 件待跟进';
        },
        currentSignSetting() {
          if (this.quietPaused) return '已暂停至 '+this.briefTime(this.settings.pause_until,true);
          if (this.settings.reminder_mode==='off') return '提醒已关闭';
          if (this.signQuiet) return '免打扰时段';
          return ({important:'重要时通知',all:'全部通知',sign:'仅桌宠举牌'})[this.settings.reminder_mode];
        },
        mainStatus() {
          if (!this.online && this.refreshBusy && !this.error) return '正在连接';
          if (!this.online) return '本机服务未连接';
          if (this.fileLibrary) return ({ready:'本机导入模式', empty:'等待导入', partial:'部分记录未导入',
            error:'导入中断', profiling:'正在更新画像', syncing:'正在整理聊天'})[this.liveState.history.stage] || '正在打开历史库';
          if (this.syncCatchingUp) return this.captureLabel;
          if (this.liveState.capture?.mode==='partial_summary') return '仅读到摘要';
          if (!this.liveState.capture?.running && this.liveState.capture?.mode==='unavailable') return '同步未启动';
          return this.captureLabel;
        },
      },
      methods:{
        briefTime(value, explicit=false) { return formatTime(value,this.clockNow,explicit); },
        async openDesk() {
          if (!this.canOpenDesk || this.openingDesk || this.destroyed) return;
          this.openingDesk=true;
          try {
            const opened=await this.native('open_workbench');
            if (!opened?.ok) this.toast(opened?.message || '请使用完整工作台快捷方式');
            else if (!this.destroyed) await this.collapse();
          } catch (_) { this.toast('请使用完整工作台快捷方式'); }
          finally { this.openingDesk=false; }
        },
        badge(count) { return count>99 ? '99+' : String(count); },
        itemName(row) {
          const person = this.conversationById.get(row.private ? row.conversation_id : row.sender_id);
          return row.manual && this.members.find(m=>m.sender_id===row.sender_id)?.is_self ? '我' :
            this.personName({...person, sender_id:row.sender_id, sender:row.sender});
        },
        itemGroup(row) { return row.private ? '' : this.personName(this.conversationById.get(row.conversation_id) || {id:row.conversation_id}); },
        itemAvatar(row) {
          const person=this.conversationById.get(row.private ? row.conversation_id : row.sender_id);
          if (person?.avatar_url) return person;
          const {available,avatar_scope,avatar_revision}=this.wechatState;
          const url=available && avatar_scope && row.sender_id ?
            '/api/avatar?'+new URLSearchParams({identity:row.sender_id,scope:avatar_scope,v:avatar_revision||''}) : '';
          return {id:row.sender_id, avatar_url:url};
        },
        itemLine(row) { return row.status==='due' ? '已到提醒时间' : row.status==='later' ? this.briefTime(row.due,true)+' 提醒' : row.reason; },
        explainItem(row) {
          if (row.manual) return '你主动记下了这条消息，即使会话有了新进展也会保留。';
          if (!row.private) return '在群里找到了与你的昵称匹配的 @ 提及。可以在提醒设置里补充群昵称。';
          return '最近 48 小时有问句或请求，暂时没看到你后续的回复。已在别处处理的话，可以直接标为已处理。';
        },
        chooseList(id) {
          this.inboxSection = id; this.inboxLimit = 20; this.activeItem = ''; this.inboxSearch = '';
          if(this.$refs?.items) this.$refs.items.scrollTop = 0;
        },
        async loadInbox() {
          if (this.destroyed || this.csvPath || this.sourceFormat) return false;
          const version = ++readVersion;
          this.loadingInbox = true;
          try {
            const data = await this.request('/api/followups');
            if (this.destroyed || version !== readVersion || !Array.isArray(data.items) || !data.scope) return false;
            if (this.inboxScope && this.inboxScope !== data.scope) {
              this.forgetDrafts(); this.resetSelection(); this.activeItem=''; this.latestAction=null; this.snoozeItem=null;
              this.personaSenderId=''; this.personaPeople=[]; this.retainedItems=[]; this.lastReminderKey='';
            }
            this.inboxScope = data.scope; this.inbox = data.items;
            this.inboxLoaded = true; this.inboxError=''; this.signQuiet = Boolean(data.quiet);
            this.signalCount=this.pendingItems.length; this.clockNow=seconds();
            if (this.signInfo && !this.signInfo.preview && (!this.signalCount || this.signQuiet ||
                this.signInfo.key && !this.pendingItems.some(item=>item.key===this.signInfo.key))) shakeOff(this);
            this.scheduleDue();
            return true;
          } catch (error) {
            if (version === readVersion && !this.destroyed) {
              this.inboxError=error.message; this.inbox=[]; this.inboxLoaded=false; this.signalCount=0; this.inboxScope='';
              this.snoozeItem=null; shakeOff(this);
            }
            return false;
          } finally { if (version===readVersion) this.loadingInbox=false; }
        },
        scheduleDue() {
          stop(dueTimer);
          const times=this.inbox.filter(row=>row.status==='later' && row.due>0).map(row=>row.due);
          if (this.quietPaused) times.push(this.settings.pause_until);
          if (times.length) dueTimer=timers.setTimeout(()=>this.loadInbox(),Math.max(500,Math.min(86401000, Math.min(...times)*1000-Date.now()+150)));
        },
        async updateItem(row, action, delay=0, dueAt=0) {
          if (this.actionBusy || !row) return;
          if (!this.inboxScope && !await this.loadInbox()) { this.toast('待回列表暂不可用，请稍后再试'); return; }
          this.actionBusy=true; this.snoozeError='';
          const target = row.key ? {key:row.key,token:row.token} :
            {conversation_id:row.conversation_id, sender_id:row.sender_id, message_id:row.message_id};
          try {
            const response = await this.request('/api/followups',{method:'POST',body:JSON.stringify({scope:this.inboxScope,action,delay,due_at:dueAt,...target})});
            this.snoozeItem=null;
            const previous=row.status==='done'?'done':row.status==='later'?'later':!row.key?'remove':'restore';
            this.latestAction=action==='done' || action==='later' ?
              {key:response.key,token:response.token, previous, previousDue:row.due || 0} : null;
            this.toast(({done:'已处理',restore:'已放回待回列表',save:'已加入待回',later:'已设好提醒',remove:'已移除标记'})[action]);
            if (action==='done') this.act('done');
            await this.loadInbox();
          } catch (error) {
            if (this.snoozeItem) this.snoozeError=error.message;
            else this.toast(error.message);
            await this.loadInbox();
          } finally { this.actionBusy=false; }
        },
        async undoUpdate() {
          const last=this.latestAction;
          if (!last || this.actionBusy) return;
          const action=last.previous==='later' && last.previousDue<=seconds()?'restore':last.previous;
          await this.updateItem(last,action,0,action==='later'?last.previousDue:0);
          this.latestAction=null;
        },
        setReminderTime() {
          const stamp=Date.parse(this.snoozeWhen);
          if (!Number.isFinite(stamp) || stamp<=Date.now() || localMinute(stamp)!==this.snoozeWhen) {
            this.snoozeError='请选择一个还没到的提醒时间。'; return;
          }
          return this.updateItem(this.snoozeItem,'later',0,Math.floor(stamp/1000));
        },
        askLater(row) {
          this.notice=''; this.latestAction=null; this.snoozeError=''; this.snoozeItem=row;
          this.snoozeWhen=localMinute(row.due>seconds()+60 ? row.due*1000 : Math.ceil(Date.now()/300000)*300000+1800000);
          this.$nextTick?.(()=>this.$refs?.sheet?.querySelector('.delays button')?.focus());
        },
        markSelected() {
          const target=this.selectedMessages.at(-1) || this.preferredSpeaker;
          if (!target || !target.message_id || !target.sender_id || !this.selectedId) { this.toast('先选择一条完整的消息'); return; }
          this.askLater(this.threadTask || {...target,conversation_id:this.selectedId});
        },
        async openItem(row, goal='thread') {
          if (!row || this.loadingTarget) return;
          const turn=++opening, key=row.key;
          this.loadingTarget=key;
          try {
            if (!this.people.length || !this.conversationById.has(row.conversation_id)) await this.loadPeople();
            const person=this.conversationById.get(row.conversation_id);
            if (turn!==opening || this.destroyed) return;
            if (!person) { nudge(this,'当前会话暂时无法定位，请刷新消息后再试。'); return; }
            this.switchInput(false);
            const changed=this.selectedId!==row.conversation_id;
            const ok=await this.selectConversation(person.key,{anchor:row.message_ids[0],sender:row.sender_id});
            if (turn!==opening || this.selectedId!==row.conversation_id || this.destroyed) return;
            if (!ok) { nudge(this,'未能读取原消息，请刷新后重试。'); return; }
            const ids=row.message_ids.filter(id=>this.messages.some(m=>m.message_id===id && m.sender_id===row.sender_id && !m.is_partial));
            if (!ids.includes(row.message_ids[0])) { nudge(this,'这条消息已不在当前记录内，请查看最新会话。'); return; }
            this.originTab='today'; this.activeItem=key;
            if (changed) this.resumeDraft({sender:row.sender_id,ids});
            const isSame=this.selectedSenderId===row.sender_id && JSON.stringify(this.selectedMessageIds)===JSON.stringify(ids);
            if (!isSame) { this.changeAiMode(); this.inputText=''; }
            this.selectedSenderId=row.sender_id; this.selectedMessageIds=ids;
            const mode=goal==='meaning'?'meaning':'reply';
            if (this.aiMode!==mode) this.switchKind(mode);
            else this.restoreJob();
            if (goal==='thread') {
              await this.openTab('recent');
              this.centerAnchor();
              return;
            }
            await this.openTab('reply');
            if (goal==='profile') return this.goProfile(row.sender_id);
            if (!this.selectedMember || this.selectedMember.is_self) {
              this.toast('请先确认对方的身份'); return;
            }
            if (goal==='draft' || goal==='meaning') {
              if (seconds()-row.occurred > this.contextDays*86400) { this.toast('这条消息超出上下文天数，可在下方调整'); return; }
              if (!this.aiBusy && !this.aiResult) await this.analyze();
            }
          } finally { if(turn===opening) this.loadingTarget=''; }
        },
        centerAnchor(quoteId = '') {
          this.$nextTick?.(()=>{
            const pane=this.$refs?.messages;
            if (!pane) return;
            const el=Array.from(pane.querySelectorAll?.('.message-row')||[]).find(node=>
              quoteId ? node.dataset.mid===quoteId : node.dataset.mid===this.threadAnchor && node.classList.contains('selected'));
            if (el) pane.scrollTop+=el.getBoundingClientRect().top-pane.getBoundingClientRect().top-pane.clientHeight*.36;
          });
        },
        async latestThread() {
          this.threadAnchor=''; this.hasNewer=false; this.unseenUpdates=false;
          await this.loadMessages(); this.lastMessagesFingerprint=this.lastFingerprint;
        },
        backToList() {
          this.showConversation=false; this.originTab=''; this.threadAnchor=''; this.unseenUpdates=false;
        },
        async userOpenChat(person) {
          // Only an explicit click on a conversation in the full desktop
          // workbench may use the existing verified read bridge.
          const scope=this.wechatState.scope, source=this.sourceToken();
          const valid=()=>!this.destroyed && this.activeTab==='recent' && this.showConversation &&
            this.sourceToken()===source && person.id===this.selectedId && person.key===this.selectedKey;
          this.readNote='';
          const loaded=await this.selectConversation(person.key);
          if (!loaded || !valid() || !this.desk || !this.settings.sync_read || !this.desktopRead ||
              this.readPending || !scope || !person.id || !(this.unread(this.currentConversation)>0)) return;
          this.readPending=true; this.readNote='正在向微信核对已读状态…';
          try {
            const result=await this.native('mark_wechat_read',{conversation_id:person.id,conversation:person.key,
              scope,csv_path:this.csvPath||null,source_format:this.sourceFormat||null});
            if (!valid()) return;
            // A native click alone never changes unread counts.
            this.readNote=result?.ok ? '等待微信确认已读' : '未能核对已读，请在微信里查看';
            await this.loadPeople();
          } catch (_) { if (valid()) this.readNote='未能同步已读，请在微信里查看'; }
          finally { this.readPending=false; }
        },
        async visitChat(chat) {
          const sender=this.personaSenderId;
          await this.openTab('recent');
          await this.selectConversation(chat.key);
          if (this.selectedId===chat.id && this.members.some(m=>m.sender_id===sender) && this.selectedSenderId!==sender) {
            this.selectedSenderId=sender; this.memberChanged();
          }
        },
        goProfile(id) { this.personaSenderId=id; this.persona=null; this.personaVersion++; this.personaBusy=false; return this.openTab('persona'); },
        async goTab(id) {
          opening++; this.loadingTarget='';
          shakeOff(this);
          if (id==='today') this.chooseList('open');
          if (id==='recent') { this.showConversation=false; this.originTab=''; }
          if (id==='reply' && !this.selectedId) this.switchInput(true);
          if (id==='settings') this.settingsSection='appearance';
          return this.openTab(id);
        },
        showPreferences(section='reminders') {
          if (this.settingsBusy || this.servicesBusy) return;
          this.settingsSection=section;
          if (section!=='ai') this.clearServiceKey();
          return this.openTab('settings');
        },
        async savePreferences(patch) {
          if (this.settingsSaving || this.settingsBusy) return;
          this.settingsSaving=true;
          const version=++this.settingsVersion;
          try {
            const response=await this.request('/api/pet/settings',{method:'PATCH',body:JSON.stringify(patch)});
            if (version!==this.settingsVersion || this.destroyed) return;
            if (!response.ok || !response.settings) throw new Error('设置保存失败，请重试。');
            this.applySettings(response); this.clockNow=seconds();
            if (patch.reminder_mode==='off'||this.quietPaused) shakeOff(this);
            await this.loadInbox(); this.toast('设置已保存');
          } catch(error) { if (version===this.settingsVersion) { this.settings={...this.savedSettings}; this.toast(error.message); } }
          finally { this.settingsSaving=false; }
        },
        togglePause() { return this.savePreferences({pause_until:this.quietPaused?0:seconds()+3600}); },
        async previewSignal() {
          this.signPreviewStatus='';
          if (this.desk || !this.nativeReady) {
            this.act('sign',4000); this.signPreviewStatus='这里可以预览举牌。请在桌宠内试系统通知。'; return;
          }
          if (this.settings.reminder_mode==='off') { this.toast('请先打开提醒'); return; }
          await this.collapse();
          try {
            const response=await this.native('preview_reminder');
            this.signPreviewStatus=this.settings.reminder_mode==='sign' ? '已预览桌宠举牌。' :
              response?.requested ? '已请求系统通知。若没弹出，请检查通知权限或免打扰。' : '系统通知暂不可用，请检查通知设置。';
            if (!response?.ok) this.receiveSignal({detail:{preview:true,signal:{kind:'important',count:1,preview:true}}});
          } catch (_) { this.signPreviewStatus='试提醒失败，请重新打开桌宠。'; }
        },
        receiveSignal(event) {
          if (this.destroyed) return;
          const detail=event?.detail||{}, signal=detail.signal;
          if (!detail.preview) {
            this.signQuiet=detail.quiet===true;
            if (Number.isInteger(detail.count)) this.signalCount=detail.count;
            if (this.signQuiet || !detail.count) shakeOff(this);
            if (this.mode==='panel' && (this.pendingCount!==detail.count || signal)) this.loadInbox();
          }
          if (!signal || detail.quiet || (!detail.preview && this.noInterruptions)) return;
          const key=/^[0-9a-f]{32}$/.test(signal.key||'') ? signal.key : '';
          this.lastReminderKey=key;
          this.signInfo={key,kind:signal.kind,count:Math.max(1,Math.min(99,signal.count||1)),preview:detail.preview===true};
          this.lastNoticeAt=Date.now(); stop(signTimer);
          signTimer=timers.setTimeout(()=>{this.signInfo=null;},10000);
        },
        async openReminder(key='', preview=false) {
          if (this.destroyed || Date.now()<this.suppressClickUntil) return;
          shakeOff(this); this.lastReminderKey='';
          if (preview) return this.showPreferences();
          const version=++opening;
          requestedKey=key;
          this.chooseList('open'); this.activeTab='today';
          await this.openTab('today');
          if (!key || version!==opening || this.activeTab!=='today') return;
          // A key identifies a conversation and sender. A follow-up from the
          // same person may already have replaced its previous message.
          if (!await this.loadInbox()) return;
          if (version!==opening || this.destroyed || requestedKey!==key || this.activeTab!=='today') return;
          const item=this.pendingItems.find(row=>row.key===key);
          if (item) return this.openItem(item);
          if (!this.inboxError) this.toast('这条提醒已有更新，请查看当前待回。');
        },
        act(name, duration) {
          stop(actionTimer);
          if (this.destroyed) return;
          this.scenery=name;
          const ms=duration || ({stretch:3400,look:3600,sign:4500,think:4200,land:580})[name] || 1650;
          actionTimer=timers.setTimeout(()=>{this.scenery='idle';},ms);
        },
        scheduleIdle() {
          if (this.destroyed || this.desk || this.reducedMotion()) return;
          stop(idleTimer);
          idleTimer=timers.setTimeout(()=>{
            if (this.mode==='collapsed' && !win.document?.hidden && this.friendAction==='idle' && !this.pointerOver && this.petActionAvailable) {
              this.act(idleStep++%2?'stretch':'look');
            }
            this.scheduleIdle();
          },18000+Math.round(Math.random()*18000));
        },
        followPointer(event) {
          if (!this.petActionAvailable || this.isPetDragging || this.reducedMotion() || !win.requestAnimationFrame) return;
          hoverEvent={x:event.clientX,y:event.clientY,el:event.currentTarget};
          if (pointerFrame!=null) return;
          pointerFrame=win.requestAnimationFrame(()=>{
            pointerFrame=null;
            if (!hoverEvent || !this.pointerOver) return;
            const r=hoverEvent.el.getBoundingClientRect();
            const axis=(n,limit)=>Math.round(Math.max(-limit,Math.min(limit,n)));
            const x=axis((hoverEvent.x-r.left-r.width/2)/19,3),y=axis((hoverEvent.y-r.top-43)/26,1.8);
            if (this.gaze.x!==x || this.gaze.y!==y) this.gaze={x,y};
          });
        },
        clearGaze() { this.pointerOver=false; hoverEvent=null; this.gaze={x:0,y:0}; },
        handleKeys(event) {
          if (this.destroyed || this.mode!=='panel' || event.defaultPrevented || event.isComposing) return;
          if (this.snoozeItem && event.key!=='Escape') {
            if (event.key==='Tab') {
              const buttons=Array.from(this.$refs?.sheet?.querySelectorAll('button:not(:disabled),input:not(:disabled)')||[]);
              const index=buttons.indexOf(win.document?.activeElement);
              if (buttons.length && (index<0 || (event.shiftKey ? index===0 : index===buttons.length-1))) {
                event.preventDefault(); buttons[event.shiftKey?buttons.length-1:0].focus();
              }
            }
            return;
          }
          if (event.key==='Escape') {
            if (this.activeTab==='history') { this.$refs?.library?.back(); return; }
            if (this.snoozeItem) { this.snoozeItem=null; return; }
            if (this.serviceEditorOpen && this.activeTab==='settings' && this.settingsSection==='ai') { this.cancelServiceEdit(); return; }
            if (this.showConversation && this.activeTab==='recent') this.backToList();
            else if (!this.desk) this.collapse();
            else this.goTab('today');
          }
          if ((event.ctrlKey||event.metaKey) && event.shiftKey && event.key.toLowerCase()==='f' && this.showHistory) {
            event.preventDefault(); this.openHistory(); return;
          }
          if ((event.ctrlKey||event.metaKey) && event.key.toLowerCase()==='k') {
            event.preventDefault(); this.goTab('recent'); this.$nextTick?.(()=>this.$refs?.searchBox?.focus());
          }
          if ((event.ctrlKey||event.metaKey) && event.key==='Enter' && this.activeTab==='reply' && this.canGenerate) {
            event.preventDefault(); this.analyze();
          }
        },
        scheduleChange(data) {
          if (data.kind==='pet_settings') {
            if (!this.settingsSaving) this.loadSettings();
            this.syncDirty=true;
          }
          if (data.kind==='recalls' && this.mode==='panel' && this.activeTab==='retained') this.loadRetention();
          if (data.kind==='followups') {
            if (this.mode==='panel' && !this.actionBusy) this.loadInbox();
            else this.followupFingerprint='';
            return;
          }
          if (data.kind==='retention' || !data.message_id) this.syncDirty=true;
          if (data.message_id && (!data.conversation_id || data.conversation_id===this.selectedId)) this.refreshMessagesWanted=true;
          if (refreshTimer!=null) return;
          refreshTimer=timers.setTimeout(()=>{ refreshTimer=null; this.refresh(); },this.mode==='panel'?180:1300);
        },
        mountDaily() {
          signalsEnabled=true;
          win.addEventListener?.('tuantuan-notice',this.receiveSignal);
          win.addEventListener?.('keydown',this.handleKeys);
          this.scheduleIdle();
          const tick=()=>{
            if (this.destroyed) return;
            this.clockNow=seconds(); this.checkDraftLifetime();
            if (this.mode==='panel' && this.inboxLoaded && this.inbox.some(item=>!item.manual && item.status==='open' && this.clockNow-item.occurred>172800)) this.loadInbox();
            timeTimer=timers.setTimeout(tick,60000);
          };
          timeTimer=timers.setTimeout(tick,60000);
        },
        disposeDaily() {
          opening++; readVersion++; signalsEnabled=false;
          [idleTimer,actionTimer,signTimer,timeTimer,dueTimer,refreshTimer,pendingCheck].forEach(stop);
          if (pointerFrame!=null) win.cancelAnimationFrame?.(pointerFrame);
          this.disposeDrafts();
          win.removeEventListener?.('tuantuan-notice',this.receiveSignal);
          win.removeEventListener?.('keydown',this.handleKeys);
        },
        async refresh(wantMessages=false) {
          this.refreshMessagesWanted ||= wantMessages;
          if (this.refreshBusy) { this.refreshAgain=true; return; }
          this.refreshBusy=true;
          const force=this.refreshMessagesWanted; this.refreshMessagesWanted=false;
          try {
            const health=await this.request('/api/live-state?'+this.query());
            if (this.destroyed) return;
            if (health.pet_settings_revision && this.liveState.pet_settings_revision &&
                health.pet_settings_revision!==this.liveState.pet_settings_revision && !this.settingsSaving) {
              this.loadSettings(); this.syncDirty=true;
            }
            this.liveState=health;
            const fingerprint=health.messages_fingerprint || health.fingerprint || '';
            const full=health.fingerprint || fingerprint;
            this.lastFingerprint=fingerprint;
            if (this.mode==='panel') {
              const reload=this.syncDirty || !this.online || this.directoryFingerprint!==full || wantMessages;
              const inboxDirty=this.syncDirty || !this.inboxLoaded || this.followupFingerprint!==fingerprint || wantMessages;
              this.syncDirty=false;
              if (reload) {
                await this.loadPeople();
                if (this.online) this.directoryFingerprint=full;
              }
              if (signalsEnabled && inboxDirty && await this.loadInbox()) this.followupFingerprint=fingerprint;
              if (this.selectedKey && !this.loadingMessages && !this.loadingTarget && (force || fingerprint!==this.lastMessagesFingerprint)) {
                const token=this.selectionToken();
                const el=this.$refs?.messages;
                const reading=el && el.scrollHeight-el.scrollTop-el.clientHeight>85;
                if (!wantMessages && (reading || this.hasNewer || this.messages.length>60)) {
                  this.unseenUpdates=true;
                } else if (await this.loadMessages(false,true) && token===this.selectionToken()) {
                  this.lastMessagesFingerprint=fingerprint;
                }
              }
            } else {
              const recovered=!this.online;
              this.online=true;
              if (recovered) this.retryBalanceAfterBackendRecovery();
            }
          } catch (error) {
            this.online=false; this.error=error.message;
            if (!this.inboxLoaded && this.mode==='panel') this.inboxError='暂时读不到本地消息，可先粘贴内容起草。';
          } finally {
            this.refreshBusy=false;
            if (this.refreshAgain && !this.destroyed) { this.refreshAgain=false; this.refresh(); }
          }
        },
      }
    };
  }
  const exports = {tabs,reminders,UiIcon,createDaily,formatTime};
  if (typeof module!=='undefined' && module.exports) module.exports=exports;
  else root.TuanDaily=exports;
})(typeof window==='undefined'?globalThis:window);
