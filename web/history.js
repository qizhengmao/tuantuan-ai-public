/* Local history and writing habits. Search terms stay in a POST body.
   Neither opening the library nor reading context touches WeChat read state. */
(function (global) {
  'use strict';
  const { UiIcon } = typeof module !== 'undefined' && module.exports ? require('./daily.js') : global.TuanDaily;
  const counts = n => Number(n || 0).toLocaleString('zh-CN');
  const busy = s => ['starting','switching','syncing','profiling'].includes(s?.stage);
  function statusText(s) {
    if (!s?.enabled) return '历史库未启用';
    if (s.stage === 'starting') return '正在打开历史库';
    if (s.stage === 'switching') return '正在核对账号';
    if (s.stage === 'syncing') return s.scanned ? '正在补齐 · 已核对 '+counts(s.scanned)+' 条' : '正在核对本机历史';
    if (s.stage === 'profiling') return '正在更新我的表达画像';
    if (s.stage === 'error') return '同步中断，已保存的记录仍可查';
    if (s.stage === 'partial') return '已归档 '+counts(s.total)+' 条 · 部分未能读取';
    if (s.stage === 'empty') return '导入聊天，建立你的本机历史库';
    return counts(s.total)+' 条 · '+counts(s.conversations)+' 个会话';
  }
  const day = (stamp, clock=false) => {
    if (!stamp) return '';
    const date = new Date(typeof stamp === 'number' ? stamp*1000 : stamp);
    const pad = x => String(x).padStart(2,'0');
    return date.getFullYear()+'/'+pad(date.getMonth()+1)+'/'+pad(date.getDate())+
      (clock?' '+pad(date.getHours())+':'+pad(date.getMinutes()):'');
  };
  const boundary = (value, after=false) => {
    if (!value) return null;
    const [y,m,d] = value.split('-').map(Number);
    return new Date(y,m-1,d+Number(after)).getTime()/1000;
  };
  const chapters = {all:'平时',private:'私聊',group:'群聊',work:'谈工作'};

  const HistoryView = {
    components:{ UiIcon },
    props:{ state:Object, request:Function, initial:String, initialRoom:String },
    emits:['back','refresh','reader'],
    data() {
      return { tab:this.initial||'search', room:this.initialRoom||'', query:'', start:'', end:'',
        rooms:[], rows:[], next:null, context:[], focus:0, error:'', notice:'', section:'all',
        loading:false, pending:false, roomFilter:'', showRooms:false, selectedFilter:null,
        serial:0, roomSerial:0, savedScroll:0, dismissSync:null, stale:false, alive:true };
    },
    computed:{
      waiting() { return busy(this.state) || this.pending; },
      status() { return statusText(this.state); },
      range() { return this.state?.first ? day(this.state.first)+' – '+day(this.state.last) : ''; },
      voice() { return this.state?.voice || {}; },
      sample() { return this.voice.sections?.[this.section] || this.voice.sections?.all; },
      sections() { return Object.entries(chapters).filter(([k])=>this.voice.sections?.[k]); },
      currentRoom() { return this.rooms.find(x=>x.id===this.room); },
      roomMatches() {
        const term=this.roomFilter.trim().toLocaleLowerCase();
        return this.rooms.filter(x=>!term || x.name.toLocaleLowerCase().includes(term));
      },
      filter() { return {query:this.query.trim(),room:this.room,start:boundary(this.start),end:boundary(this.end,true)}; },
      hasFilter() { return !!(this.query || this.room || this.start || this.end); },
      incomplete() {
        const s=this.state || {};
        if (s.database?.error) return s.database.error;
        if (s.folder_missing) return '找不到上次选择的文件夹。请在「设置 → 同步」重新选择，已保存的消息仍在。';
        if (s.foreign) return '有 '+s.foreign+' 份记录无法确认所属账号，已跳过。请使用含本人标识的同一账号导出。';
        if (s.failed) return '有 '+s.failed+' 个文件未读入。请检查内容、时间和发送人列。';
        if (s.missing) return '有 '+s.missing+' 个分库暂时不可读。请检查微信是否已登录，稍后再补齐。';
        if (s.stage==='partial') return '目前只能查到已归档的部分。可以重新补齐或导入导出文件。';
        if (s.stage==='error') return '请检查本机存储空间和读写权限后重试。';
        return '';
      },
    },
    watch:{
      'state.scope'() {
        this.serial++; this.roomSerial++; this.context=[]; this.rows=[]; this.rooms=[];
        this.query=this.start=this.end=this.room=this.roomFilter=this.error=this.notice='';
        this.loading=this.showRooms=this.pending=this.stale=false; this.focus=0;
        this.section='all'; this.next=this.selectedFilter=null;
        clearTimeout(this.dismissSync);
        if (this.state.scope) this.initialize();
      },
      'state.checked_at'(value,old) {
        if (!this.state.scope || value===old || !value) return;
        this.pending=false;
        this.getRooms();
        if (!this.context.length && !this.loading) this.search();
        else this.stale=true;
      },
      'state.stage'(value) {
        if (value==='error' || value==='switching') this.pending=false;
      },
    },
    methods:{
      counts, day,
      async post(action, data={}) {
        return this.request('/api/history/'+action,{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({...data,scope:this.state?.scope})});
      },
      initialize() {
        if (!this.state?.scope) return;
        this.getRooms();
        this.search();
      },
      async getRooms() {
        const serial=++this.roomSerial;
        try {
          const result=await this.post('rooms');
          if (serial===this.roomSerial) this.rooms=result.rooms||[];
        } catch (e) { if (serial===this.roomSerial) this.error=e.message; }
      },
      async search(more=false) {
        if (!this.state?.scope || (more && !this.next)) return;
        const filter=more ? this.selectedFilter : this.filter;
        if (filter.start && filter.end && filter.start>=filter.end) { this.error='开始日期不能晚于结束日期'; return; }
        if (!more) {
          this.context=[]; this.focus=0; this.stale=false; this.next=null; this.selectedFilter=filter;
          if (this.$refs.results) this.$refs.results.scrollTop=0;
        }
        const serial=++this.serial;
        this.loading=true; this.error=''; this.showRooms=false;
        try {
          const result=await this.post('search',{...filter,before:more?this.next:null});
          if (serial!==this.serial) return;
          this.rows=more ? this.rows.concat(result.rows) : result.rows; this.next=result.before;
        } catch(e) { if (serial===this.serial) this.error=e.message; }
        finally { if (serial===this.serial) this.loading=false; }
      },
      reset() {
        this.room=this.query=this.start=this.end=''; this.search();
      },
      setRoom(id) {
        this.room=id; this.showRooms=false; this.roomFilter=''; this.search();
      },
      viewRooms() {
        this.showRooms=!this.showRooms;
        if (this.showRooms) this.$nextTick(()=>this.$refs.roomInput?.focus());
      },
      async around(row) {
        const serial=++this.serial;
        this.loading=true; this.error='';
        this.savedScroll=this.$refs.results?.scrollTop||0;
        try {
          const result=await this.post('around',{seq:row.seq});
          if (serial!==this.serial) return;
          this.context=result.rows; this.focus=row.seq;
          await this.$nextTick();
          const el=this.$refs.thread;
          const current=el?.querySelector('[aria-current]');
          if (current) el.scrollTop=current.offsetTop - (el.clientHeight-current.offsetHeight)/2;
        } catch(e) { if (serial===this.serial) this.error=e.message; }
        finally { if (serial===this.serial) this.loading=false; }
      },
      back() {
        if (this.showRooms) { this.showRooms=false; return; }
        if (!this.context.length) { this.$emit('back'); return; }
        this.context=[]; this.focus=0;
        this.$nextTick(()=>{ if (this.$refs.results) this.$refs.results.scrollTop=this.savedScroll; });
      },
      parts(text) {
        const term=this.selectedFilter?.query||'';
        const body=String(text||'');
        const index=term ? body.toLocaleLowerCase().indexOf(term.toLocaleLowerCase()) : -1;
        if (index<0) return [body.slice(0,220)+(body.length>220?'…':''),'',''];
        const tail=body.slice(index+term.length);
        return [(index>70?'…':'')+body.slice(Math.max(0,index-70),index),body.slice(index,index+term.length),
          tail.slice(0,125)+(tail.length>125?'…':'')];
      },
      snippet(row) {
        const term=this.selectedFilter?.query?.toLocaleLowerCase();
        return this.parts(row.transcript && (!row.content || (term && row.transcript.toLocaleLowerCase().includes(term))) ?
          '语音转写  '+row.transcript : row.content);
      },
      afterSubmit(message) {
        this.notice=message;
        clearTimeout(this.dismissSync);
        this.dismissSync=setTimeout(()=>{ this.pending=false; this.notice=''; this.$emit('refresh'); },4000);
        this.$emit('refresh');
      },
      async sync() {
        this.error=''; this.pending=true;
        try { await this.post('sync'); this.afterSubmit('正在检查是否还有遗漏'); }
        catch (e) { this.error=e.message; this.pending=false; }
      },
      async upload(e) {
        const files=Array.from(e.target.files||[]); e.target.value='';
        if (!files.length) return;
        this.pending=true; this.error=this.notice='';
        const scope=this.state.scope;
        try {
          for (const [i,file] of files.entries()) {
            if (!this.alive || this.state.scope!==scope) return;
            this.notice='正在导入 '+(i+1)+' / '+files.length;
            const body=new FormData(); body.append('file',file);
            await this.request('/api/history/import',{method:'POST',long:true,headers:{'X-History-Scope':scope},body});
          }
          if (this.alive && this.state.scope===scope) this.afterSubmit('文件已接收，正在本机核对和去重');
        } catch (e) {
          if (this.alive && this.state.scope===scope) { this.notice=''; this.error=e.message; this.pending=false; }
        }
      },
    },
    mounted(){ this.initialize(); },
    beforeUnmount(){ this.alive=false; this.serial++; this.roomSerial++; clearTimeout(this.dismissSync); },
    template:`
    <section class="page archive-page" @keydown.esc.stop="back">
      <div class="archive-bar">
        <button class="icon-button" aria-label="返回" @click="back"><ui-icon name="ArrowLeft" size="18"></ui-icon></button>
        <div v-if="context.length" class="archive-titles"><strong>{{context[0].name}}</strong><small>前后消息 · 仅查看</small></div>
        <div v-else class="segmented" aria-label="本机历史">
          <button :class="{active:tab==='search'}" @click="tab='search'">聊天记录</button>
          <button :class="{active:tab==='voice'}" @click="tab='voice'">我的表达</button>
        </div>
        <span class="archive-tools">
          <button type="button" class="icon-button" title="重新补齐" aria-label="重新补齐" :disabled="waiting" @click="sync"><ui-icon name="RefreshCw" :class="{rotating:waiting}" size="16"></ui-icon></button>
          <button class="secondary" @click="$refs.file.click()" :disabled="!state?.scope || waiting"><ui-icon name="FileUp" size="15"></ui-icon>导入</button>
        </span>
        <input ref="file" type="file" accept=".tuantuan,.csv,.json,.jsonl,.ndjson" hidden multiple @change="upload">
      </div>
      <div class="archive-feedback" v-if="error || incomplete || notice">
        <p v-if="error" class="inline-error" role="alert">{{error}}</p>
        <p v-else-if="incomplete" class="inline-error">{{incomplete}}</p>
        <p v-else role="status">{{notice}}</p>
      </div>
      <div v-if="context.length" ref="thread" class="archive-thread scroll-area">
        <article v-for="row in context" :key="row.seq" :class="{mine:row.mine}" :aria-current="row.seq===focus?'true':null">
          <small>{{row.sender}} · {{day(row.timestamp,true)}}</small>
          <p>{{row.content}}</p><p v-if="row.transcript">转写　{{row.transcript}}</p>
        </article>
      </div>
      <div v-else-if="tab==='voice'" class="archive-voice scroll-area">
        <div class="voice-hero">
          <div class="voice-mark"><ui-icon name="AudioLines" size="30"></ui-icon></div>
          <h2>{{voice.ready?'我平时怎么说话':'正在认识你的说话方式'}}</h2>
          <p v-if="voice.ready">从 {{counts(voice.conversations)}} 个会话中，整理出你发的 {{counts(voice.samples)}} 条有效表达。</p>
          <p v-else>{{waiting ? status : '至少需要 5 条能确认由你发出的文字或语音转写。'}}</p>
        </div>
        <template v-if="sample">
          <div class="segmented voice-scene" aria-label="画像场景">
            <button v-for="[key,label] in sections" :key="key" :class="{active:section===key}" @click="section=key">{{label}}</button>
          </div>
          <div class="voice-values">
            <div><strong>{{sample.median_length}}<small> 字</small></strong><small>单条中位长度</small></div>
            <div><strong>{{sample.emoji_percent}}<small>%</small></strong><small>带表情</small></div>
            <div><strong>{{sample.punctuation_percent}}<small>%</small></strong><small>有句末标点</small></div>
          </div>
          <article><h3>给回复助手的参考</h3><p v-for="line in sample.notes.slice(1)" :key="line"><ui-icon name="Check" size="15"></ui-icon>{{line}}</p>
          <small>本场景 {{counts(sample.samples)}} 条 · 更新于 {{day(voice.created_at,true)}}</small></article>
        </template>
        <p class="subtle">自动在本机更新，不消耗 API 额度。生成会话回复时会参考这些习惯、你与对方的近期对话和当前意图。旧消息全文不会随这份画像发送。</p>
      </div>
      <template v-else>
        <div class="archive-top">
          <div class="archive-count"><strong>{{status}}</strong><small>{{range}}</small>
            <button class="text-button archive-reader" type="button" @click="$emit('reader')"><ui-icon name="Database" size="15"></ui-icon>从微信读取</button></div>
          <form @submit.prevent="search()" class="archive-form">
            <label class="search-box"><ui-icon name="Search" size="17"></ui-icon>
              <input type="search" maxlength="160" name="keyword" autocomplete="off" v-model="query" placeholder="搜聊天内容或语音转写" aria-label="搜聊天内容或语音转写">
            </label>
            <button class="primary" :disabled="loading || !state?.scope">搜索</button>
          </form>
          <div class="archive-filters">
            <button class="secondary" @click="viewRooms" :aria-expanded="showRooms" title="按会话筛选"><span>{{currentRoom?.name||'全部会话'}}</span><ui-icon name="ChevronDown" size="14"></ui-icon></button>
            <input type="date" aria-label="开始日期" v-model="start" @change="search()"><span>至</span>
            <input type="date" aria-label="结束日期" v-model="end" @change="search()">
            <button class="text-button" v-if="hasFilter" @click="reset">清空</button>
          </div>
        </div>
        <section v-if="showRooms" class="archive-rooms">
          <label class="search-box"><ui-icon name="Search" size="15"></ui-icon><input ref="roomInput" v-model="roomFilter" placeholder="搜索会话名称" aria-label="搜索会话名称"></label>
          <div class="scroll-area">
            <button @click="setRoom('')">全部会话</button>
            <button v-for="item in roomMatches" :key="item.id" @click="setRoom(item.id)">
              <span><strong>{{item.name}}</strong><small>{{item.preview}}</small></span><small>{{day(item.timestamp)}}</small>
            </button>
          </div>
        </section>
        <div v-else ref="results" class="archive-results scroll-area">
          <button v-for="row in rows" :key="row.seq" class="archive-row" @click="around(row)">
            <span><strong>{{row.name}}</strong><small>{{day(row.timestamp,true)}}</small></span>
            <span class="archive-snippet"><b>{{row.sender}}　</b><template v-for="(part,n) in snippet(row)" :key="n"><mark v-if="n===1 && part">{{part}}</mark><template v-else>{{part}}</template></template></span>
            <ui-icon name="ChevronRight" size="15"></ui-icon>
          </button>
          <button v-if="next" class="text-button archive-more" @click="search(true)" :disabled="loading">{{loading?'正在查找…':'更早的记录'}}</button>
          <div v-if="!rows.length" class="archive-empty">
            <ui-icon :name="loading?'Search':'MessagesSquare'" size="33"></ui-icon>
            <h3>{{loading?'正在查找':waiting?status:state.total?'没找到匹配的消息':'从一份聊天记录开始'}}</h3>
            <template v-if="!state.total && !loading && !waiting">
              <p>在上方点「从微信读取」选择数据库，也可直接导入团团历史包、CSV 或 JSON 文件。</p>
              <button class="primary" :disabled="!state?.scope" @click="$refs.file.click()">选择聊天文件</button>
            </template>
            <button v-else-if="hasFilter && !loading && !waiting" class="text-button" @click="reset">清除筛选</button>
          </div>
        </div>
        <p class="archive-foot"><ui-icon name="HardDrive" size="14"></ui-icon>{{state.mode==='files'?'已记住的来源会在启动时和运行中自动补齐':'每次启动自动补齐这台电脑上可读的微信记录'}}</p>
      </template>
    </section>`
  };
  function createHistory(win) {
    return {
      data:()=>({historyBack:'recent',historyStart:'search',historyRoom:'',loginStart:null,loginSaving:false,canChooseFolder:false,canTransfer:false,exportBusy:false}),
      computed:{
        historyStatus(){ return statusText(this.liveState?.history); },
        historyBusy(){ return busy(this.liveState?.history); },
        historyVoice(){ return this.liveState?.history?.voice; },
        showHistory(){ return !!this.liveState?.history?.enabled && !this.csvPath; },
        fileLibrary(){ return this.showHistory && this.liveState.history.mode==='files'; },
        firstLibrary(){ return this.online && this.fileLibrary && this.liveState.history.stage==='empty'; },
      },
      methods:{
        async openChatReader() {
          const api=win.pywebview?.api;
          if (typeof api?.open_chat_reader==='function') {
            try {
              const opened = await api.open_chat_reader();
              if (!opened?.ok) this.toast('请用系统浏览器打开 '+(opened?.url || win.location.origin+'/reader'));
              else this.toast('已打开本机读取工具');
            } catch (_) { this.toast('无法打开浏览器，请在本机打开 '+win.location.origin+'/reader'); }
            return;
          }
          if (win.pywebview) { this.toast('请在本机浏览器打开 '+win.location.origin+'/reader');return; }
          win.open('/reader','_blank','noopener,noreferrer');
        },
        async openHistory(start='search',room='') {
          if (this.activeTab!=='history') this.historyBack=this.activeTab;
          this.historyStart=start; this.historyRoom=room;
          await this.openTab('history');
        },
        async loadLoginStart() {
          const api=win.pywebview?.api;
          this.canChooseFolder=typeof api?.choose_history_folder==='function';
          this.canTransfer=typeof api?.export_history==='function';
          if (typeof api?.get_login_start!=='function') return;
          try { this.loginStart=await api.get_login_start(); }
          catch (_) { this.loginStart={error:'登录项暂时读不到，请稍后重试'}; }
        },
        async exportHistory() {
          if (this.exportBusy || !this.liveState.history?.scope) return;
          this.exportBusy=true;
          try {
            const result=await win.pywebview.api.export_history(this.liveState.history.scope);
            if (result.cancelled) return;
            if (!result.ok) throw new Error(result.error);
            this.toast('已导出 '+counts(result.count)+' 条聊天记录');
          } catch (e) { this.toast(e.message || '导出失败，请重试'); }
          finally { this.exportBusy=false; }
        },
        async chooseHistoryFolder(remove=false) {
          const scope=this.liveState?.history?.scope;
          if (!scope) return;
          try {
            const result=await win.pywebview.api.choose_history_folder(scope,remove);
            if (result.cancelled) return;
            if (!result.ok) throw new Error(result.error);
            await this.request('/api/history/sync',{method:'POST',body:JSON.stringify({scope})});
            this.toast(remove?'已停止检查这个文件夹，已有历史保留':'已选择文件夹，正在检查聊天记录');
            this.refresh();
          } catch (e) { this.toast(e.message || '选择文件夹失败，请重试'); }
        },
        async setLoginStart(value) {
          if (this.loginSaving) return;
          this.loginSaving=true;
          try {
            const status=await win.pywebview.api.set_login_start(value);
            if (!status?.available || status.enabled!==value) throw new Error(status?.error||'登录项设置失败');
            this.loginStart=status;
            this.toast(value?'下次登录会自动启动桌宠':'已关闭登录自启');
          } catch (e) { this.toast(e.message); await this.loadLoginStart(); }
          finally { this.loginSaving=false; }
        },
      },
    };
  }
  const api={ HistoryView, createHistory, statusText, boundary };
  if (typeof module!=='undefined' && module.exports) module.exports=api;
  else global.TuanHistory=api;
})(typeof window==='undefined'?globalThis:window);
