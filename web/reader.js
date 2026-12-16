/* Offline reader. Credentials stay in the desktop file dialog and native prompts. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const api = window.TuanReader;
  const today=api.dateOf(new Date());
  $('date').max=today; $('date').value=today;
  const state={scope:'',batch:api.token(),rooms:[],rows:[],pending:null,busy:false,saving:false,
    mode:'bulk',database:null,files:[],history:{},monitor:null,importing:null};
  const bridge=()=>window.pywebview?.api;
  const text = (el,t) => {el.textContent=t;};
  const toggle = (id,yes) => {$(id).hidden=!yes;};
  const note = (s,isError=false) => {text($('status'),s); $('status').classList.toggle('error', isError);};
  function invalidated(){ $('reviewed').checked=false; buttons(); }
  const options=()=>({
    mine:$('self').value.trim(), date:$('date').value,
    group:$('group').value==='group',
    fallback:$('fallback').value && $('date').value ? $('date').value+'T'+$('fallback').value : ''
  });
  const msg=(e,other)=>e instanceof Error && e.name==='UserError'?e.message:other;
  function failure(value){const e=new Error(value);e.name='UserError';return e;}
  async function call(path,body=null,signal) {
    const headers={'X-History-Scope':state.scope};
    if(body) headers['Content-Type']='application/json';
    const res=await fetch('/api/'+path,{cache:'no-store',credentials:'same-origin',method:body?'POST':'GET',
      headers, body:body?JSON.stringify(body):undefined,signal});
    const data=await res.json();
    if(!res.ok) throw failure(typeof data.detail==='string'?data.detail:'本机服务暂不可用，请返回团团重新打开');
    return data;
  }
  async function boot(){
    try {
      const r=await call('history/status');
      if(!r.enabled) throw failure('请先在团团启用本机历史。');
      if(!r.scope && ['starting','switching','syncing'].includes(r.stage)) {
        setTimeout(boot,600); return;
      }
      if(!r.scope) throw failure('本机历史库尚未就绪，请返回团团检查。');
      state.scope=r.scope; showLibrary(r);await refreshRooms();
      bulkNote('已连接本机历史库。');
      note('已连接本机历史库。预览不会自动保存。');
    } catch (e) {
      state.scope='';toggle('connection',true);
      text($('connection'),msg(e,'无法连接本机历史库，请打开团团后刷新此页。'));note('暂时无法导入',true);
    } finally {buttons();}
  }
  async function refreshRooms(selected=''){
    const r=await call('reader/rooms');
    state.rooms=r.rooms;
    const picker=$('reuse');
    picker.replaceChildren(new Option('新建独立会话（即使同名也不合并）',''));
    r.rooms.forEach(room=>{
      const when=new Date(room.last*1000);
      const t=api.dateOf(when)+' '+when.toTimeString().slice(0,5);
      picker.add(new Option(room.name+' · '+(room.group?'群聊':'私聊')+' · '+t+' · '+room.count+' 条',room.id));
    });
    toggle('reuseField',!!r.rooms.length);
    picker.value=selected;
    chooseRoom();
  }
  function chooseRoom(){
    const room=state.rooms.find(r=>r.id===$('reuse').value);
    if(room){ $('name').value=room.name;$('group').value=room.group?'group':'private'; }
    $('name').disabled=$('group').disabled=!!room || state.saving;
    toggle('groupHelp',options().group);
    invalidated();
  }
  function buttons(){
    const blocked=!state.scope||state.busy||!!state.pending||state.saving;
    const total=state.rows.length;
    $('parse').disabled=$('current').disabled=blocked;
    $('reviewed').disabled=blocked||!total;
    $('save').disabled=blocked||!total||!$('reviewed').checked;
    $('reset').hidden=!total&&!state.pending;
    $('reset').disabled=state.saving;
    $('reuse').disabled=!!total||!!state.pending||state.saving;
    $('group').disabled=!!$('reuse').value||!!total||state.saving;
    $('name').disabled=!!$('reuse').value||state.saving;
    $('direction').disabled=!!state.pending||state.busy;
    $('fill').hidden=!state.rows.some(row=>!row.time);
    $('sort').hidden=total<2;
    $('fill').disabled=$('sort').disabled=blocked;
    $('bulkMode').disabled=$('pasteMode').disabled=state.busy||state.saving||!!state.pending;
    $('save').textContent=state.saving?'正在保存…':'保存到本机历史'+(total?' · '+total+' 条':'');
    bulkButtons();
    toggle('empty',!total); text($('total'),'待核对 '+total+' 条');
    toggle('groupHelp',options().group);
    $('rows').inert=state.saving;
  }
  function render(){
    const list=$('rows');
    const scroll=list.scrollTop;
    const fragment=document.createDocumentFragment();
    state.rows.forEach((r,i)=>{
      const card=document.createElement('div');
      card.className='entry';card.dataset.mine=String(r.mine);
      card.classList.toggle('needs',!!(r.uncertain||r.inferred||r.mine===null||!r.time));
      const line=document.createElement('div');line.className='row-controls';
      const side=document.createElement('select');
      side.setAttribute('aria-label','第 '+(i+1)+' 条发言人');
      side.add(new Option('谁说的','unknown'));side.add(new Option('我','mine'));side.add(new Option(options().group?'群成员':'对方','peer'));
      side.value=r.mine===null?'unknown':r.mine?'mine':'peer';
      side.onchange=()=>{r.mine=side.value==='unknown'?null:side.value==='mine'; r.uncertain=false;
        if (!r.mine && r.sender==='我') r.sender='';
        invalidated();render();};
      const stamp=document.createElement('input');
      stamp.type='datetime-local';stamp.step=1;stamp.value=r.time||'';
      stamp.setAttribute('aria-label','第 '+(i+1)+' 条时间');
      stamp.oninput=()=>{r.time=stamp.value;r.inferred=false;invalidated();};
      const del=document.createElement('button');text(del,'移除');del.className='link';
      del.setAttribute('aria-label','移除第 '+(i+1)+' 条');del.onclick=()=>{state.rows.splice(i,1);invalidated();render();};
      line.append(side,stamp,del);card.append(line);
      if(options().group && r.mine===false){
        const who=document.createElement('input');who.maxLength=100;who.value=r.sender||'';
        who.placeholder='填写这条消息的群成员名';who.setAttribute('aria-label','第 '+(i+1)+' 条群成员名');
        who.oninput=()=>{r.sender=who.value;invalidated();};card.append(who);
      }
      const body=document.createElement('textarea');body.rows=Math.min(6,Math.max(1,r.text.split('\n').length));
      body.value=r.text;body.maxLength=12000;body.setAttribute('aria-label','第 '+(i+1)+' 条内容');
      body.oninput=()=>{r.text=body.value;invalidated();};card.append(body);
      const flags=[r.uncertain?'请确认发言人':'',r.inferred?(r.time?'时间待核对':'请补时间'):''].filter(Boolean);
      if(flags.length){
        const tip=document.createElement('small');text(tip,flags.join(' · '));card.append(tip);
      }
      fragment.append(card);
    });
    list.replaceChildren(fragment);list.scrollTop=scroll;buttons();
  }
  function pending(page,reason){
    state.pending=page;toggle('mismatch',true);
    text($('mismatchText'),reason);
    $('pendingRows').replaceChildren(...page.map(line=>{
      const p=document.createElement('p');text(p,(line.mine===true?'我':line.mine===false?'对方':'待确认')+' · '+line.text);return p;
    }));
    invalidated();note('请核对这页与上一次读取的内容。',true);
  }
  function cancelPending(){
    state.pending=null;toggle('mismatch',false);$('pendingRows').replaceChildren();buttons();
  }
  function combine(page,force=false){
    if(!page.length){note('没读到完整原文。请确认已选择聊天内容。',true);return false;}
    if(page.length+state.rows.length>2000){note('一次最多整理 2,000 条，先核对保存，再继续。',true);return false;}
    let merged=api.merge(state.rows,page,$('direction').value);
    if(!force && merged.unlinked){
      pending(page,'两段原文缺少可靠的重叠。请确认是同一会话且没有重复，再按所选方向拼接。');return false;
    }
    if(force) merged={overlap:0,rows:$('direction').value==='older'?[...page,...state.rows]:[...state.rows,...page]};
    state.rows=merged.rows;
    invalidated();render();
    text($('total'),'待核对 '+state.rows.length+' 条');
    note('新增 '+(page.length-merged.overlap)+' 条，识别到 '+merged.overlap+' 条重叠。'+
      '检查后勾选确认，再保存。');
    return true;
  }
  function change(mode){
    if(state.mode===mode||state.busy||state.saving||state.database||state.files.length)return;
    state.mode=mode;
    toggle('bulk',mode==='bulk');toggle('textMode',mode==='text');
    $('bulkMode').setAttribute('aria-pressed',String(mode==='bulk'));
    $('pasteMode').setAttribute('aria-pressed',String(mode==='text'));
    if(mode==='bulk')refreshState();
    else if(state.rows.length===0)refreshRooms().catch(()=>note('请检查团团是否仍在运行。',true));
  }
  async function current(){
    if(!state.scope||state.busy||state.pending||state.saving)return;
    state.busy=true;buttons();note('正在请求微信提供本次可见的原文…');
    try {
      const r=await bridge().current_messages();
      if(r.cancelled){note('已取消读取。');return;}
      if(!r.ok)throw failure(r.error);
      const page=api.fromAccessible(r.items,options());
      consider(page);
    } catch(e){note(msg(e,'读取未完成。可以直接粘贴微信复制的原文。'),true);}
    finally{state.busy=false;buttons();}
  }
  function consider(page){
    if(!page.length){note('请先粘贴至少一条消息。',true);return false;}
    const names=new Set(page.filter(r=>r.mine===false).map(r=>r.sender));
    if(!options().group && names.size>1){
      note('检测到多个发言人。请填写自己的名称，或切换为群聊后再整理。',true);return false;
    }
    if(!options().group && !$('name').value.trim() && names.size===1)$('name').value=[...names][0];
    return combine(page);
  }
  function paste(){
    if(!state.scope||state.pending||state.saving)return;
    if(consider(api.pasted($('sourceText').value,options())))$('sourceText').value='';
  }
  function clearRows(){
    state.rows=[];state.batch=api.token();cancelPending();
    $('reviewed').checked=false;render();
  }
  async function save(){
    if($('save').disabled||state.saving||!state.rows.length||!$('reviewed').checked)return;
    const name=$('name').value.trim(),group=options().group,room=$('reuse').value;
    if(!name){$('name').focus();note('请填写会话名称。',true);return;}
    for(const [i,r] of state.rows.entries()){
      if(r.mine===null || !r.time || !r.text.trim() || (group && !r.mine && !r.sender.trim())){
        note('请补全第 '+(i+1)+' 条的时间、发言人和正文。',true);
        $('rows').children[i]?.scrollIntoView({block:'nearest'});return;
      }
    }
    const payload={batch:state.batch, name,group,room,reviewed:true,
      rows:state.rows.map(({time,mine,text,sender})=>({time,mine,text,sender}))};
    state.saving=true;buttons();note('正在写入当前电脑的历史库…');
    try{
      const r=await call('reader/save',payload);
      clearRows();$('sourceText').value='';
      try{await refreshRooms(r.room);}
      catch(_){ $('reuse').add(new Option(name,r.room));$('reuse').value=r.room;toggle('reuseField',true); }
      note('已保存 '+r.added+' 条，跳过 '+r.skipped+' 条重复。回到团团的「本机历史」即可搜索。');
    } catch(e){note(msg(e,'保存结果暂时无法确认。请保留此页，检查团团后重试。'),true);}
    finally{state.saving=false;buttons();}
  }
  $('bulkMode').onclick=()=>change('bulk');$('pasteMode').onclick=()=>change('text');
  $('current').onclick=current;
  $('parse').onclick=paste;
  $('example').onclick=()=>{
    if($('sourceText').value.trim()){note('请清空输入框后再载入示例。',true);return;}
    $('sourceText').value='小河 2026-01-01 09:00\n周六一起爬山吗？\n\n我 2026-01-01 09:01\n好呀，几点出发\n\n小河 2026-01-01 09:02\n八点地铁口见？';
  };
  $('reviewed').onchange=buttons;$('save').onclick=save;
  $('name').oninput=$('self').oninput=invalidated;
  $('group').onchange=chooseRoom;
  $('reuse').onchange=()=>{if(!$('reuse').value)$('name').value='';chooseRoom();};
  $('date').oninput=$('fallback').oninput=invalidated;
  $('fill').onclick=()=>{
    const value=options().fallback;
    if(!value){note('请先填写日期和「没有时间时使用」的时分。',true);return;}
    state.rows.forEach(r=>{if(!r.time){r.time=value;r.inferred=true;}});
    invalidated();render();note('已补齐缺失的时间，请检查是否准确。');
  };
  $('sort').onclick=()=>{
    if(state.rows.some(r=>!r.time)){note('请先补齐缺失的时间。',true);return;}
    state.rows.sort((a,b)=>new Date(a.time)-new Date(b.time));invalidated();render();
  };
  $('keep').onclick=()=>{const page=state.pending;cancelPending();if(page&&combine(page,true))$('sourceText').value='';};
  $('discard').onclick=()=>{cancelPending();note('已丢弃本段，已有预览保留。');};
  $('reset').onclick=()=>{$('discardDialog').showModal();};
  $('discardDialog').onclose=()=>{
    if($('discardDialog').returnValue!=='clear')return;
    $('discardDialog').returnValue='';
    clearRows();$('sourceText').value='';$('reuse').value='';$('name').value='';chooseRoom();note('预览已清空。');
  };
  addEventListener('beforeunload',e=>{
    if(state.rows.length||state.pending||state.saving||state.busy||state.database){e.preventDefault();e.returnValue='';}
  });
  addEventListener('pagehide',()=>{clearTimeout(state.monitor); if(state.database)bridge()?.discard_databases?.(state.database.preview);state.database=null;state.files=[];clearRows();$('sourceText').value='';$('name').value='';$('self').value='';});
  addEventListener('pageshow',e=>{if(e.persisted)boot();});
  const counts=n=>Number(n||0).toLocaleString('zh-CN');
  const bulkNote=(s,error=false)=>{ text($('bulkStatus'),s);$('bulkStatus').classList.toggle('error',error); };
  function bulkButtons(){
    const native=typeof bridge()?.pick_databases==='function';
    const off=!state.scope||state.busy||state.saving;
    const review=!!state.database||!!state.files.length;
    toggle('nativeDb',native);
    toggle('access',typeof bridge()?.current_messages==='function');
    toggle('back',!window.pywebview);
    toggle('watch',typeof bridge()?.choose_history_folder==='function');
    text($('databaseHint'),native?'支持 SQLite 及已有数据库口令的标准 SQLCipher 快照。不能自动获取微信密钥。':'在桌面版可选择本机数据库。浏览器支持导入导出文件和粘贴原文。');
    $('pickDb').disabled=$('pickFiles').disabled=$('watch').disabled=off||review;
    $('refresh').disabled=off;
    $('clearDb').disabled=$('clearFiles').disabled=off;
    $('importDb').disabled=off||!state.database||!$('own').checked;
    $('importFiles').disabled=off||!state.files.length||!$('ownFiles').checked;
    $('own').disabled=$('remember').disabled=$('ownFiles').disabled=off;
    $('forget').disabled=off||review||!native;
    $('unwatch').disabled=off||review||!bridge()?.choose_history_folder;
    $('pasteMode').disabled=state.saving||state.busy||!!state.pending||review;
    toggle('reviewDb',!!state.database&&!state.importing);toggle('reviewFiles',!!state.files.length);
    toggle('overview',!review);
  }
  function showLibrary(r){
    state.history=r;
    text($('historyCount'),counts(r.total));text($('historyRooms'),counts(r.conversations));
    text($('historyVoice'),counts(r.voice?.samples));
    toggle('emptyDb',!r.total&&!r.database?.selected&&!r.folder_selected);
    toggle('dbState',!!r.database?.selected);
    toggle('folderState',!!r.folder_selected);
    text($('dbDesc'),r.database?.error||('已连接 '+counts(r.database?.files)+' 份数据库，停止后保留已导入的聊天。'));
    text($('folderDesc'),r.folder_missing?'暂时找不到上次选择的文件夹。':'启动时及每 5 分钟检查一次变化。');
    const hint=({starting:'正在打开历史库…',syncing:'正在核对 '+counts(r.scanned)+' 条消息…',
       profiling:'正在更新我的表达习惯…',error:'上次核对未完成，已保存的历史不受影响。',
       partial:r.database?.error||'部分来源未能读取，请返回本机历史查看原因。'})[r.stage];
    text($('libraryDesc'),hint||(r.total?'已保存的聊天可以在团团「本机历史」里搜索。':'可一次导入多个会话。'));
    $('libraryDesc').classList.toggle('error',['error','partial'].includes(r.stage));
  }
  async function refreshState(again=false,tries=0){
    clearTimeout(state.monitor);
    try{
      if(again)await call('history/sync',{scope:state.scope});
      const r=await call('history/status');
      if(r.scope!==state.scope)throw failure('历史库已切换，请重新打开本页。');
      showLibrary(r);
      if(tries<60&&(again||['starting','syncing','profiling'].includes(r.stage))){
        state.monitor=setTimeout(()=>refreshState(false,tries+1),again?600:950);
      }
      return r;
    }catch(e){bulkNote(msg(e,'历史库暂时不可用，稍后点刷新查看结果。'),true);}
  }
  function discard(){
    state.database=null;state.files=[];$('own').checked=$('remember').checked=$('ownFiles').checked=false;
    text($('dbOwner'),'');text($('dbDates'),'');text($('dbTotal'),'');text($('dbDetails'),'');buttons();
  }
  async function action(task){
    if(state.busy||!state.scope||state.saving)return;
    state.busy=true;buttons();
    try{await task();}
    catch(e){bulkNote(msg(e,'操作未完成，请检查是否已打开团团桌面版。'),true);}
    finally{state.busy=false;buttons();}
  }
  async function chooseDatabase(){
    bulkNote('请选择同一账号的完整快照，必要时会出现本机口令输入框。');
    const r=await bridge().pick_databases(state.scope);
    if(r.cancelled){bulkNote('已取消选择，没有写入记录。');return;}
    if(!r.ok)throw failure(r.error);
    const v=state.database=r.review;
    text($('dbTotal'),counts(v.count)+' 条消息 · '+counts(v.conversations)+' 个会话');
    text($('dbDetails'),v.files+' 份文件，其中 '+v.encrypted+' 份已加密 · 可用联系人名称 '+counts(v.contacts)+' 个');
    text($('dbDates'),v.first+' 至 '+v.last);
    text($('dbOwner'),v.owner_label?'本人名称为「'+v.owner_label+'」':'请确认这几份文件都属于你本人。');
    bulkNote('预览保留 3 分钟，尚未导入。');
  }
  function importProgress(review){
    const task={timer:null,preview:review.preview,stopping:false};
    state.importing=task;
    const total=review.count;
    const meter=$('importMeter');
    meter.max=total;meter.removeAttribute('value');
    text($('progressCount'),'正在检查快照…');
    $('stopImport').disabled=true;
    toggle('importProgress',true);bulkButtons();
    async function poll(){
      try{
        const status=await bridge().database_progress(task.preview);
        if(state.importing!==task)return;
        if(status.ok){
          const n=Math.min(total,Math.max(0,Number(status.scanned)||0));
          task.stopping=task.stopping||status.cancelling;
          if(n)meter.value=n;
          $('stopImport').disabled=task.stopping||status.committing;
          text($('progressCount'),task.stopping?'正在取消，撤销本批记录…':
            status.committing?'正在保存…':n?'已核对 '+counts(n)+' / '+counts(total)+' 条':'正在检查快照…');
        }
      }catch{}
      if(state.importing===task)task.timer=setTimeout(poll,400);
    }
    task.timer=setTimeout(poll,180);
    return task;
  }
  $('stopImport').onclick=async()=>{
    const task=state.importing;
    if(!task||task.stopping)return;
    task.stopping=true;$('stopImport').disabled=true;
    text($('progressCount'),'正在请求取消…');
    try{
      const r=await bridge().cancel_database_import(task.preview);
      if(state.importing!==task)return;
      task.stopping=!!r.ok;
      if(!r.ok)text($('progressCount'),'正在确认最终结果…');
    }catch{
      task.stopping=false;
      if(state.importing===task)bulkNote('未收到取消确认，请稍后重试或等待完成。',true);
    }
  };
  async function saveDatabase(){
    if(!state.database||!$('own').checked)return;
    const review=state.database;
    bulkNote('正在本机导入 '+counts(review.count)+' 条消息，完成前请不要关闭窗口。');
    const task=importProgress(review);
    let r;
    try{r=await bridge().confirm_databases(state.scope,$('remember').checked,task.preview);}
    finally{
      clearTimeout(task.timer);state.importing=null;
      toggle('importProgress',false);discard();
    }
    if(r.cancelled){bulkNote('已取消本次导入，原有历史不变。');return;}
    if(!r.ok)throw failure(r.error||'导入未完成，请刷新本机状态后核对。');
    bulkNote('核对 '+counts(r.read)+' 条，新增 '+counts(r.added)+' 条。'+(r.warning||(r.remembered?'已启用自动补齐。':'本次未保存新连接。')),!!r.warning);
    await refreshState(true);
  }
  async function commitFiles(){
    if(!state.files.length||!$('ownFiles').checked)return;
    const previous=state.history.total||0;
    let submitted=0;
    for(const file of state.files){
      const body=new FormData();body.append('file',file);
      bulkNote('正在传给本机服务 '+(submitted+1)+' / '+state.files.length);
      const res=await fetch('/api/history/import',{headers:{'X-History-Scope':state.scope},
        method:'POST',credentials:'same-origin',cache:'no-store',body});
      const result=await res.json();
      if(!res.ok)throw failure('已接收 '+submitted+' 份。'+(typeof result.detail==='string'?result.detail:'请核对文件格式后重试。'));
      submitted++;
    }
    discard();
    bulkNote('本机已接收 '+submitted+' 份文件，正在核对。导入前有 '+counts(previous)+' 条。');
    await refreshState(true);
  }
  async function watch(remove){
    const r=await bridge().choose_history_folder(state.scope,remove);
    if(r.cancelled)return;
    if(!r.ok)throw failure(r.error||'没有选择文件夹。');
    bulkNote(remove?'已停止检查文件夹，保留已导入的历史。':'已选择同一账号的导出目录，正在检查。');
    await refreshState(true);
  }
  $('pickDb').onclick=()=>action(chooseDatabase);
  $('pickFiles').onclick=()=>$('files').click();
  $('files').onchange=e=>{
    const files=Array.from(e.target.files||[]);e.target.value='';
    if(!files.length||state.busy||state.database)return;
    if(files.some(f=>!/\.(csv|json|jsonl|ndjson|tuantuan)$/i.test(f.name)||!f.size||f.size>512*1024*1024)){
      bulkNote('请选择非空、每份 512 MB 以内的聊天记录文件。',true);return;
    }
    state.files=files;$('ownFiles').checked=false;
    text($('fileTotal'),files.length+' 份聊天文件 · '+(files.reduce((n,f)=>n+f.size,0)/1048576).toFixed(2)+' MB');
    bulkNote('将保留文件副本，尚未导入。');buttons();
  };
  $('refresh').onclick=()=>action(async()=>{if(await refreshState())bulkNote('已刷新本机状态。');});
  $('clearDb').onclick=()=>action(async()=>{await bridge().discard_databases(state.database.preview);discard();bulkNote('已取消导入。');});
  $('clearFiles').onclick=()=>{discard();bulkNote('已取消导入。');};
  $('watch').onclick=()=>action(()=>watch(false));$('unwatch').onclick=()=>action(()=>watch(true));
  $('forget').onclick=()=>action(async()=>{
    const r=await bridge().forget_databases(state.scope);
    if(!r.ok)throw failure(r.error||'未能停止自动补齐。');
    bulkNote('已忘记数据库连接，保留已导入的历史。');
    await refreshState(true);
  });
  $('own').onchange=$('ownFiles').onchange=buttons;
  $('importDb').onclick=()=>action(saveDatabase);
  $('importFiles').onclick=()=>action(commitFiles);
  addEventListener('pywebviewready',buttons);
  buttons();boot();
})();
