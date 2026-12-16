'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');
const { createDefinition, clampDays, mediaNotice, apiBase } = require('../web/pet.js');

function deferred() { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; }
function app({ fetch } = {}) {
  const pending = new Map(); let timer = 0;
  const timers = { setTimeout(fn, ms) { pending.set(++timer, { fn, ms }); return timer; }, clearTimeout(id) { pending.delete(id); } };
  const calls = [];
  const window = { location: { href: 'http://127.0.0.1:8765/pet', search: '' }, navigator: { clipboard: { writeText: async text => calls.push(['clipboard', text]) } },
    pywebview: { api: new Proxy({}, { get: (_, key) => async (...args) => { calls.push([key, ...args]); return { ok: true }; } }) },
    removeEventListener() {}, requestAnimationFrame: fn=>setImmediate(fn), cancelAnimationFrame: id=>clearImmediate(id), ...timers };
  const definition = createDefinition({ window, timers, fetch });
  const instance = { ...definition.data(), $refs: {}, $nextTick: fn => Promise.resolve().then(fn) };
  for (const [key, method] of Object.entries(definition.methods)) instance[key] = method.bind(instance);
  for (const [key, getter] of Object.entries(definition.computed)) Object.defineProperty(instance, key, { get: getter.bind(instance) });
  instance._timers = pending; instance._calls = calls; instance._window = window;
  return instance;
}
function selected(a, id = 'person-a') {
  a.people = [{ id, key: 'A', name: '同名', avatar_url: '/api/avatar?scope=s&identity=a&v=1', wechat_state_available: true, unread_count: 4 }];
  a.wechatState = { available: true, scope: 's', avatar_scope: 's', avatar_revision: '1' };
  a.selectedId = id; a.selectedKey = 'A'; a.selectedSenderId = 'sender-a';
  a.members = [{ sender_id: 'sender-a', display_name: '同名' }];
}

test('initial file setup, processing and errors are distinct from missing live capture', () => {
  const a=app();
  a.online=true;
  const h=a.liveState.history={mode:'files',enabled:true,stage:'empty'};
  assert.equal(a.firstLibrary,true);
  assert.equal(a.syncUncertain,false);
  assert.match(a.pendingTitle,/聊天记录/);
  h.stage='syncing'; assert.equal(a.mainStatus,'正在整理聊天');
  h.stage='profiling'; assert.equal(a.mainStatus,'正在更新画像');
  h.stage='partial'; assert.equal(a.mainStatus,'部分记录未导入');
  h.stage='error'; assert.equal(a.mainStatus,'导入中断');
  h.stage='ready'; assert.equal(a.mainStatus,'本机导入模式');
  assert.equal(a.captureHealthy,true);
  a.online=false; assert.equal(a.captureHealthy,false);
});

test('a verified quiet source, initial backfill and stale reads have distinct status', () => {
  const a=app();
  a.online=true;
  const c=a.liveState.capture={running:true,source_confirmed:true,state:'reading',
      coverage_complete:false,mode:'partial_summary',freshness_state:'unavailable',last_error:'仅读到摘要'};
  assert.equal(a.syncUncertain,true);
  assert.equal(a.captureHealthy,false);
  assert.equal(a.mainStatus,'正在补齐消息');
  Object.assign(c,{state:'waiting',last_error:'',mode:'full_messages',freshness_state:'waiting',coverage_complete:true});
  assert.equal(a.mainStatus,'已同步，等待新消息');
  assert.equal(a.captureHealthy,true);
  assert.equal(a.syncUncertain,false);
  Object.assign(c,{source_confirmed:false,freshness_state:'stale'});
  assert.equal(a.captureHealthy,false);
  assert.equal(a.syncUncertain,true);
  assert.equal(a.pendingTitle,'暂时无法确认待回');
  a.online=false;
  assert.equal(a.mainStatus,'本机服务未连接');
});

test('tray opens the existing panel or settings without resetting chat state', async () => {
  const a=app(), calls=[]; selected(a); a.inputText='unsent draft'; a.openTab=async id=>calls.push(id);
  await a.onTrayCommand({detail:'panel'}); await a.onTrayCommand({detail:'settings'});
  await a.onTrayCommand({detail:'send'}); a.destroyed=true; await a.onTrayCommand({detail:'panel'});
  assert.deepEqual(calls,['today','settings']); assert.equal(a.inputText,'unsent draft'); assert.equal(a.selectedId,'person-a');
});

test('API secrets never populate the service list or persisted form and clear when leaving settings', async () => {
  const a = app();
  a.applyServiceList({active_id:'saved', services:[{id:'saved',name:'Demo',base_url:'https://demo.invalid/v1',model:'demo',has_key:true,api_key:'must-not-copy',secret:'encrypted'}]});
  assert.doesNotMatch(JSON.stringify(a.aiServices), /must-not-copy|encrypted|api_key/);
  a.beginServiceEdit(a.aiServices[0]);
  assert.equal(a.serviceForm.api_key, ''); assert.equal(a.serviceForm.has_key,true);
  a.serviceForm.api_key='fake-unsaved'; a.selectSettingsSection('appearance'); assert.equal(a.serviceForm.api_key,'');
  a.serviceForm.api_key='fake-unsaved'; a.cancelServiceEdit(); assert.equal(a.serviceForm.api_key,'');
  a.serviceForm.api_key='fake-unsaved'; a.dispose(); assert.equal(a.serviceForm.api_key,'');
});

test('save and use activates the saved profile, clears secret and refreshes balance', async () => {
  const a=app(), calls=[]; let balances=0;
  a.beginServiceEdit(); a.serviceForm.api_key='fake-test-key';
  a.loadBalance=async()=>balances++;
  a.serviceRequest=async(route,options)=>{const payload=JSON.parse(options.body);calls.push([route,payload]);return {ok:true,saved_id:'one',active_id:route==='/activate'?'one':null,services:[{id:'one',name:'Demo',model:'demo',base_url:'https://api.deepseek.com',has_key:true}]};};
  await a.saveAIService();
  assert.deepEqual(calls.map(call=>call[0]),['','/activate']); assert.equal(calls[0][1].api_key,'fake-test-key');
  assert.equal(calls[1][1].id,'one'); assert.equal(a.activeServiceId,'one'); assert.equal(a.serviceForm.api_key,''); assert.equal(a.serviceEditorOpen,false); assert.equal(balances,2);
});

test('connection test sends only configuration and displays sanitized failures', async () => {
  const a=app(); selected(a); a.inputText='private-chat'; a.beginServiceEdit(); a.serviceForm.api_key='fake-test-key';
  a.serviceRequest=async(route,options)=>{assert.equal(route,'/test'); assert.doesNotMatch(options.body,/private-chat|sender_id|conversation_id/); throw Object.assign(new Error('fake-test-key private-provider-body'),{code:'authentication_failed'});};
  await a.testAIService(); assert.doesNotMatch(a.serviceError,/fake-test-key|private-provider-body/); assert.ok(a.serviceError);
});

test('local fetch rejection is distinct from a provider error and shows how to reconnect', async () => {
  const a = app({fetch: async () => { throw Object.assign(new TypeError('synthetic private transport detail'), {code:'ECONNREFUSED'}); }});
  await a.loadBalance();
  assert.equal(a.balanceInfo.error_code, 'backend_unreachable');
  assert.match(a.balanceLabel, /本机后台未连接/);
  assert.match(a.balanceTitle, /重新打开团团/);
  assert.doesNotMatch(JSON.stringify(a.balanceInfo), /synthetic private|ECONNREFUSED|API Key/);
  assert.equal(a._timers.size, 0);
});

test('local request deadline keeps backend_timeout distinct from provider timeout', async () => {
  const a = app({fetch: async (_url, options) => new Promise((_, reject) => {
    options.signal.addEventListener('abort', () => reject(Object.assign(new Error('synthetic abort detail'), {name:'AbortError'})));
  })});
  const pending = a.loadBalance();
  [...a._timers.values()].find(timer => timer.ms === 25000).fn();
  await pending;
  assert.equal(a.balanceInfo.error_code, 'backend_timeout');
  assert.match(a.balanceLabel, /本机后台响应超时/);
  assert.doesNotMatch(JSON.stringify(a.balanceInfo), /synthetic abort/);
  assert.equal(a._timers.size, 0);
});

test('HTTP provider failures retain their safe code without exposing upstream bodies', async () => {
  for (const code of ['authentication_failed', 'permission_denied', 'connection_failed', 'timeout']) {
    const a = app({fetch: async () => ({ok:false, status:400, json:async () => ({detail:{code,body:'synthetic upstream body'}})})});
    await a.loadBalance();
    assert.equal(a.balanceInfo.error_code, code);
    assert.equal(a.balanceLabel, a.serviceErrorText(code));
    assert.doesNotMatch(JSON.stringify(a.balanceInfo), /synthetic upstream|backend_/);
  }
});

test('a successful HTTP response with invalid JSON cannot claim a successful connection test', async () => {
  const a = app({fetch: async () => ({ok:true, status:200, json:async () => { throw new SyntaxError('synthetic private HTML response'); }})});
  a.beginServiceEdit(); a.serviceForm.api_key = 'synthetic-test-key';
  await a.testAIService();
  assert.match(a.serviceError, /本机后台返回异常/);
  assert.equal(a.serviceMessage, '');
  assert.doesNotMatch(a.serviceError, /synthetic private|synthetic-test-key/);
});

test('manual balance refresh reaches the backend while scheduled reads keep the cache', async () => {
  const routes = [], a = app();
  a.serviceRequest = async route => { routes.push(route); return {status:'ready',label:'余额',items:[{currency:'CNY',amount:'0'}]}; };
  await a.loadBalance(); await a.loadBalance(true);
  assert.deepEqual(routes, ['/balance', '/balance?force=true']);
  assert.equal(a.balanceLabel, 'CNY 0');
  const html = fs.readFileSync(path.join(__dirname, '../web/pet.html'), 'utf8');
  assert.match(html, /@click="loadBalance\(true\)"[^>]*>更新余额/);
});

test('balance results retain the backend safe error code and fixed label', async () => {
  const a = app();
  a.serviceRequest = async () => ({status:'error',error_code:'authentication_failed',label:'余额查询认证失败',items:[]});
  await a.loadBalance();
  assert.equal(a.balanceInfo.error_code, 'authentication_failed');
  assert.equal(a.balanceLabel, '余额查询认证失败');
});

test('changing provider while a balance request is pending rejects its result and queues one refresh', async () => {
  const a=app(), pending=deferred(), routes=[]; let count=0;
  a.serviceRequest=route=>{routes.push(route);return ++count===1?pending.promise:Promise.resolve({status:'manual',items:[{currency:'USD',amount:'0'}]});};
  const old=a.loadBalance(); a.balanceVersion++; a.balanceInfo={status:'loading',items:[]}; await a.loadBalance(true); await a.loadBalance(true);
  pending.resolve({status:'ready',items:[{currency:'CNY',amount:'99'}]}); await old; await Promise.resolve();
  assert.equal(count,2); assert.equal(a.balanceLabel,'手动 USD 0'); assert.match(a.balanceTitle,/不会随消费自动扣减/);
  assert.deepEqual(routes, ['/balance', '/balance?force=true']);
});

test('reopening AI settings after backend recovery refreshes its failed balance once', async () => {
  const a = app(), routes = [], pending = deferred();
  a.balanceInfo = {status:'error',error_code:'backend_unreachable',items:[]};
  a.serviceRequest = async route => { routes.push(route || ''); return route ? pending.promise : {ok:true,services:[]}; };
  await a.loadAIServices(); await a.loadAIServices();
  assert.deepEqual(routes, ['', '/balance?force=true', '']);
  pending.resolve({status:'ready',label:'余额',items:[{currency:'CNY',amount:'12'}]});
  await new Promise(resolve => setImmediate(resolve));
  await a.loadAIServices();
  assert.deepEqual(routes, ['', '/balance?force=true', '', '']);
  assert.equal(a.balanceLabel, 'CNY 12');
});

test('existing offline to online recovery refreshes balance without polling provider errors', async () => {
  const a = app(), forces = [];
  a.request = async () => ({conversations:[],wechat_state:{}});
  a.balanceInfo = {status:'error',error_code:'backend_timeout',items:[]};
  a.loadBalance = async force => forces.push(force);
  await a.loadPeople(); await a.loadPeople();
  assert.deepEqual(forces, [true]);
  a.online = false; a.balanceInfo.error_code = 'connection_failed';
  await a.loadPeople();
  assert.deepEqual(forces, [true]);
  assert.equal(a._timers.size, 0);
});

test('a stale balance failure cannot replace a newer service state', async () => {
  const a=app(); let reject;
  a.serviceRequest=()=>new Promise((_,fail)=>{reject=fail;});
  const old=a.loadBalance(); a.balanceVersion++; a.balanceInfo={status:'hidden',items:[]}; reject(new Error('failed')); await old;
  assert.equal(a.balanceLabel,'');
});

test('general requests translate local transport failures without blaming the API key', async () => {
  for (const message of ['Failed to fetch', 'NetworkError when attempting to fetch resource.']) {
    const a = app({fetch: async () => { throw Object.assign(new TypeError(message), {code:'authentication_failed'}); }});
    await assert.rejects(a.request('/api/people'), error => {
      assert.equal(error.code, 'backend_unreachable');
      assert.match(error.message, /本机后台未连接.*重新打开团团/);
      assert.doesNotMatch(error.message, /Failed to fetch|NetworkError|API Key|认证/);
      return true;
    });
    assert.equal(a._timers.size, 0);
  }
});

test('conversation profile recall and AI views all display the same local disconnect guidance', async () => {
  const a = app({fetch: async () => { throw new TypeError('Failed to fetch'); }});
  selected(a); a.personaSenderId = 'sender-a';
  for (const [action, field] of [['loadPeople','error'], ['loadMessages','error'], ['loadMembers','personaError'], ['loadPersonaPeople','personaError'], ['loadPersona','personaError'], ['loadRetention','retentionError'], ['analyze','aiError'], ['generatePersona','personaError']]) {
    selected(a); a.personaSenderId = 'sender-a';
    a[field] = ''; await a[action]();
    assert.match(a[field], /本机后台未连接/, action);
    assert.doesNotMatch(a[field], /Failed to fetch|API Key/, action);
  }
  const item = {message_id:'synthetic-media'};
  await a.recognize(item);
  assert.match(a.mediaResults[a.mediaKey(item)].text, /本机后台未连接/);
  assert.equal(a.online, false); assert.equal(a.aiBusy, false); assert.equal(a.personaBusy, false);
  assert.equal(a._timers.size, 0);
});

test('normal and long general request deadlines use the local backend timeout code', async () => {
  for (const long of [false, true]) {
    const a = app({fetch: async (_url, options) => new Promise((_, reject) => {
      assert.equal(Object.hasOwn(options, 'long'), false);
      options.signal.addEventListener('abort', () => reject(Object.assign(new Error('synthetic abort'), {name:'AbortError'})));
    })});
    const pending = a.request('/api/people', {long});
    const assertion = assert.rejects(pending, error => {
      assert.equal(error.code, 'backend_timeout'); assert.match(error.message, /本机后台响应超时/); return true;
    });
    [...a._timers.values()].find(timer => timer.ms === (long ? 180000 : 20000)).fn();
    await assertion; assert.equal(a._timers.size, 0);
  }
});

test('network loss while reading JSON differs from an invalid backend response', async () => {
  for (const [error, code] of [[new TypeError('Failed to fetch'), 'backend_unreachable'], [new SyntaxError('synthetic private response'), 'backend_invalid_response']]) {
    const a = app({fetch: async () => ({ok:true, status:200, json:async () => {throw error;}})});
    await assert.rejects(a.request('/api/people'), value => {
      assert.equal(value.code, code); assert.match(value.message, /本机后台/); assert.doesNotMatch(value.message, /Failed to fetch|synthetic private/); return true;
    });
    assert.equal(a._timers.size, 0);
  }
});

test('general requests preserve returned provider codes and business error explanations', async () => {
  for (const code of ['authentication_failed', 'connection_failed', 'timeout']) {
    const a = app({fetch: async () => ({ok:false, status:400, json:async () => ({detail:{code}})})});
    await assert.rejects(a.request('/api/assistant/jobs'), error => {
      assert.equal(error.code, code); assert.equal(error.message, a.serviceErrorText(code)); assert.doesNotMatch(error.message, /本机后台/); return true;
    });
  }
  const message = '账号来源已经变化，请刷新';
  const a = app({fetch: async () => ({ok:false, status:409, json:async () => ({detail:message})})});
  await assert.rejects(a.request('/api/assistant/profile'), error => error.message === message);
});

test('a returned failed analysis job keeps its provider explanation and never retries it', async () => {
  const message = '服务商拒绝访问，请检查账号权限和接口授权。'; let calls = 0;
  const a = app({fetch: async () => ({ok:true, status:200, json:async () => ++calls === 1 ? {id:'synthetic-job'} : {status:'failed',error:message,error_code:'permission_denied'}})});
  selected(a); await a.analyze();
  assert.equal(a.aiError, message); assert.equal(a.aiBusy, false); assert.equal(calls, 2); assert.equal(a._timers.size, 0);
});

test('normal refresh clears disconnect guidance when the local backend responds again', async () => {
  let connected = false;
  const a = app({fetch: async () => {
    if (!connected) throw new TypeError('Failed to fetch');
    return {ok:true, status:200, json:async () => ({conversations:[],wechat_state:{}})};
  }});
  await a.loadPeople(); assert.match(a.error, /本机后台未连接/); assert.equal(a.online, false);
  connected = true; await a.loadPeople();
  assert.equal(a.error, ''); assert.equal(a.online, true); assert.equal(a._timers.size, 0);
});

test('pet asset URLs change with shipped contents so persistent WebView caches cannot retain an old release', () => {
  const html=fs.readFileSync(path.join(__dirname,'../web/pet.html'),'utf8');
  for(const name of ['pet.css','daily.css','companions.css','pet.js','companions.js','daily.js','draft-sessions.js','pet-diagnostics.js','vendor/lucide.js','vendor/vue.global.prod.js','idle-tuan.webp','idle-ling.webp']) {
    const hash=createHash('sha256').update(fs.readFileSync(path.join(__dirname,'../web',name))).digest('hex').slice(0,16);
    assert.ok(html.includes(`/static/${name}?v=${hash}"`),`Update pet.html asset URL to /static/${name}?v=${hash} after changing this asset`);
    assert.ok(!html.includes(`/static/${name}"`),`${name} must not have an unversioned fallback`);
  }
});

test('server URL accepts only local HTTP origins and range stays within 1..7', () => {
  assert.equal(apiBase('?server=http%3A%2F%2F127.0.0.1%3A8766%2Fbad'), 'http://127.0.0.1:8766');
  assert.equal(apiBase('?server=https://evil.example'), ''); assert.equal(apiBase('?server=file:///tmp'), '');
  assert.equal(clampDays(99), 7); assert.equal(clampDays(-2), 1); assert.equal(clampDays('x'), 3);
});
test('stable conversation ID survives renamed and newly duplicate display names', async () => {
  const a = app(); selected(a);
  a.request = async () => ({ conversations: [{ id: 'other', key: 'A', name: '同名' }, { id: 'person-a', key: '同名 [a]', name: '同名' }], wechat_state: { scope: 's' } });
  await a.loadPeople(); assert.equal(a.selectedId, 'person-a'); assert.equal(a.selectedKey, '同名 [a]');
});
test('out of order people responses never roll back new identities', async () => {
  const a = app(), first = deferred(), second = deferred(); let n = 0;
  a.request = () => ++n === 1 ? first.promise : second.promise;
  const old = a.loadPeople(), fresh = a.loadPeople(); second.resolve({ conversations: [{ id: 'new', key: 'new' }] }); await fresh;
  first.resolve({ conversations: [{ id: 'old', key: 'old' }] }); await old;
  assert.equal(a.people[0].id, 'new');
});
test('account scope change clears old conversation, profile and recall displays', async () => {
  const a = app(); selected(a); a.personaSenderId = 'sender-a'; a.personaPeople = [{ sender_id: 'sender-a' }]; a.persona = { overview: 'old' }; a.retainedItems = [{ content: 'old' }];
  a.request = async () => ({ conversations: [{ id: 'person-a', key: 'A' }], wechat_state: { scope: 'new' } });
  await a.loadPeople(); assert.equal(a.selectedId, ''); assert.equal(a.persona, null); assert.equal(a.personaSenderId, ''); assert.deepEqual(a.retainedItems, []);
});
test('selection does not manufacture a read receipt or clear WeChat unread', async () => {
  const a = app(); selected(a); a.loadMessages = async () => {}; a.loadMembers = async () => {};
  await a.selectConversation('A'); assert.equal(a.unread(a.people[0]), 4); assert.equal(a._calls.length, 0);
  a.wechatState.available = false; assert.equal(a.unread(a.people[0]), null);
});
test('avatar failures belong to stable ID, source, and full image revision', () => {
  const a = app(); selected(a); const person = a.people[0];
  a.failAvatar(person); assert.equal(a.avatar(person), ''); assert.notEqual(a.avatar({ ...person, id: 'other' }), '');
  a.wechatState.avatar_revision = '2'; assert.match(a.avatar(person), /v=2/);
  assert.equal(a.avatar({ ...person, id: '' }), '');
});
test('late message response cannot populate another conversation', async () => {
  const a = app(); selected(a); const response = deferred(); a.request = () => response.promise;
  const loading = a.loadMessages(); a.resetSelection(); a.selectedId = 'new'; a.selectedKey = 'New';
  response.resolve({ messages: [{ message_id: 'old' }] }); await loading; assert.deepEqual(a.messages, []);
});
test('private two-person conversation is not mistaken for a group', async () => {
  const a = app(); selected(a);
  a.request = async url => { assert.match(url, /assistant\/people/); return { people: [{ sender_id: 'me', is_self: true }, { sender_id: 'remote', display_name: 'A' }] }; };
  await a.loadMembers(); assert.equal(a.isGroup, false); assert.equal(a.selectedSenderId, 'remote');
});
test('group requires choosing one exact sender and selections cannot mix people', async () => {
  const a = app(); selected(a, 'group@chatroom'); a.selectedSenderId = '';
  a.request = async () => ({ people: [{ sender_id: 'a', display_name: '同名' }, { sender_id: 'b', display_name: '同名' }] });
  await a.loadMembers(); assert.equal(a.canAnalyze, false);
  a.toggleMessage({ message_id: 'm1', sender_id: 'a' }); a.toggleMessage({ message_id: 'm2', sender_id: 'b' });
  assert.deepEqual(a.selectedMessageIds, ['m2']); assert.equal(a.selectedSenderId, 'b');
  a.toggleMessage({ message_id: 'unknown', sender: '同名' }); assert.deepEqual(a.selectedMessageIds, ['m2']);
});
test('shortcut style is specific to this conversation, never overwrites intent or auto submits', async () => {
  const a=app();selected(a);a.inputText='这周去不了，别说原因'; a.selectedMessageIds=['1'];
  const requests=[];
  a.request=async (url,opts)=>{
    if (opts?.method==='POST') {requests.push(JSON.parse(opts.body));return {id:'1'};}
    return {status:'completed',result:{sender_id:'sender-a',conversation_id:'person-a',suggested_reply:'这周我去不了啦',
      reply_voice:{scene:'casual',pairs:2,style:'playful'}}};
  };
  a.applyIntention('接个梗');
  assert.equal(a.inputText,'这周去不了，别说原因');assert.equal(a.currentHint,'接个梗');assert.equal(requests.length,0);
  a.applyIntention('说重点');a.applyIntention('自动');assert.equal(a.currentHint,'');
  a.applyIntention('接个梗');await a.analyze();
  assert.equal(requests[0].reply_style,'playful');assert.equal(requests[0].instruction,a.inputText);
  assert.match(a.voiceLabel,/2 次来回 · 接个梗/);
  a.currentResult.style_context={history_voice:true,voice_scope:'和这个人私聊'};
  assert.match(a.voiceLabel,/你和对方/);
  a.currentResult.reply_voice.pairs=0;
  assert.doesNotMatch(a.voiceLabel,/暂无/);
  a.switchKind('meaning');assert.equal(a.currentHint,'');
  a.switchKind('reply');assert.equal(a.currentHint,'接个梗');
  a.keepDraft();a.resetSelection();assert.equal(a.currentHint,'');assert.equal(a.currentUndo,null);
  assert.equal(a.voiceLabel,'');assert.equal(a.inputText,'');
});

test('variation only shares generated options and can undo into the hand edited version', async () => {
  const a=app();selected(a);a.inputText='不想约具体时间';a.selectedMessageIds=['1'];
  a.messages=[{sender_id:'sender-a',message_id:'1',content:'PRIVATE INCOMING'}];
  const posts=[],data=[
    {suggested_reply:'不一定诶',alternative_replies:[{label:'轻松',text:'得看情况'},'没准']},
    {suggested_reply:'真说不准',alternative_replies:['再看看']},
    {reply_unchanged:true, suggested_reply:''},
  ];
  a.request=async (url,opts)=>{
    if(opts?.method==='POST') {posts.push(JSON.parse(opts.body));return {id:'a'};}
    return {status:'completed',result:{sender_id:'sender-a',conversation_id:'person-a',...data.shift()}};
  };
  await a.analyze();a.writeDraft('PRIVATE EDIT');
  a.applyIntention('短一点');assert.equal(a.generationLabel,'按「短一点」改写');await a.analyze();
  assert.equal(a.draftText,'真说不准');assert.deepEqual(posts[1].avoid_replies,['不一定诶','得看情况','没准']);
  assert.equal(posts[1].instruction,a.inputText);assert.equal(posts[1].reply_style,'brief');
  assert.doesNotMatch(JSON.stringify(posts),/PRIVATE/);
  a.undoReply();assert.equal(a.draftText,'PRIVATE EDIT');assert.equal(a.currentUndo,null);
  a.adoptReply('得看情况');assert.equal(a.draftText,'得看情况');
  assert.ok(!a.draftOptions.some(r=>a.replyText(r)==='得看情况'));a.undoReply();assert.equal(a.draftText,'PRIVATE EDIT');
  await a.analyze(true);assert.match(a.currentNote,/保留原稿/);assert.equal(a.draftText,'PRIVATE EDIT');
  assert.equal(posts.length,3);
  a.request=async()=>{throw new Error('断线')};
  await a.analyze(true);assert.match(a.currentProblem,/断线/);assert.equal(a.draftText,'PRIVATE EDIT');
});

test('a blocked rewrite keeps a hand edit across navigation and clears on changing accounts', async () => {
  const a=app();selected(a);a.selectedMessageIds=['1'];a.messages=[{message_id:'1',sender_id:'sender-a'}];
  const results=[{suggested_reply:'我这次不去啦',reply_voice:{scene:'casual',pairs:3,style:'auto'}},
    {suggested_reply:'',reply_blocked:true,safety_note:'请检查决定。'}];
  let count=0;
  a.request=async (url,opts)=>opts?{id:String(++count)}:{status:'completed',
    result:{sender_id:'sender-a',conversation_id:'person-a',...results.shift()}};
  await a.analyze();a.writeDraft('手改稿');a.applyIntention('说重点');await a.analyze(true);
  assert.equal(a.draftText,'手改稿');assert.match(a.currentNote,/已保留原稿/);
  a.keepDraft();a.resetSelection();selected(a);a.messages=[{message_id:'1',sender_id:'sender-a'}];
  a.resumeDraft();assert.equal(a.draftText,'手改稿');assert.equal(a.currentHint,'说重点');
  assert.match(a.currentNote,/请检查决定/);assert.equal(count,2);
  a.forgetDrafts();assert.equal(a.currentHint,'');assert.equal(a.draftText,'');
  assert.equal(a.currentNote,'');assert.equal(a.currentUndo,null);
});

test('rewrites never move a draft to a newer message or another person on failure', async () => {
  const a=app();selected(a);a.selectedMessageIds=['m'];a.messages=[{sender_id:'sender-a',message_id:'m'}];
  let call=0;
  a.request=async (path,opts)=>{
    if (opts) {call++;if (call>1) {assert.deepEqual(JSON.parse(opts.body).avoid_replies,[]);throw Error('断线')} return {id:'j'};}
    return {status:'completed',result:{sender_id:'sender-a',conversation_id:'person-a',suggested_reply:'之前那版'}};
  };
  await a.analyze();a.applyIntention('接个梗');
  a.messages.push({sender_id:'sender-a',message_id:'m2'});
  assert.equal(a.draftStale,true);await a.analyze(true);
  assert.equal(a.draftStale,true);assert.equal(a.draftText,'之前那版');
  a.toggleMessage({message_id:'b',sender_id:'sender-b'});assert.equal(a.draftText,'');assert.equal(a.currentHint,'');
  assert.equal(a.currentUndo,null);assert.deepEqual(a.draftParams(true).avoid_replies,[]);
});

test('paste variations and choices are isolated and forget previous drafts when content changes', async () => {
  const a=app();selected(a);a.pasteMode=true;a.pasteText='还去吗';a.pasteInstruction='不想去';
  const posts=[];
  a.request=async (url,opts)=>{
    posts.push(JSON.parse(opts.body));return {suggested_reply:posts.length===1?'我不去啦':'这次就算啦',
      reply_voice:{scene:'casual',style:'decline',pairs:0},alternative_replies:['今天不去啦']};
  };
  a.applyIntention('委婉拒绝');await a.analyze();assert.equal(posts[0].instruction,'不想去');
  assert.equal(posts[0].reply_style,'decline');assert.match(a.voiceLabel,/只看粘贴内容/);
  a.writeDraft('自己改过的版本');await a.analyze(true);assert.doesNotMatch(JSON.stringify(posts),/自己改/);
  assert.equal(a.draftText,'这次就算啦');a.undoReply();assert.equal(a.draftText,'自己改过的版本');
  a.adoptReply('今天不去啦');a.switchInput(false);assert.equal(a.currentHint,'');assert.equal(a.currentUndo,null);
  a.switchInput(true);a.invalidatePaste(true);assert.equal(a.currentHint,'');assert.equal(a.currentUndo,null);
  assert.deepEqual(a.draftParams(true).avoid_replies,[]);assert.equal(posts.length,2);
});

test('recommendation submits source/IDs/days/instruction, never client supplied chat text', async () => {
  const a = app(); selected(a); a.csvPath = 'source.csv'; a.sourceFormat = 'native'; a.contextDays = 7;
  a.messages = [{ message_id: 'm1', sender_id: 'sender-a', content: 'DO NOT TRANSMIT RAW CHAT' }]; a.selectedMessageIds = ['m1']; a.inputText = '请礼貌拒绝';
  const requests = []; a.request = async (url, opts) => { requests.push([url, opts]); return opts ? { id: 'j', status: 'queued' } : { status: 'completed', result: { sender_id: 'sender-a', conversation_id: 'person-a', suggested_reply: '谢谢邀请' } }; };
  await a.analyze(); const body = JSON.parse(requests[0][1].body);
  assert.deepEqual(body.message_ids, ['m1']); assert.equal(body.sender_id, 'sender-a'); assert.equal(body.conversation_id, 'person-a');
  assert.equal(body.context_days, 7); assert.equal(body.csv_path, 'source.csv'); assert.equal(body.instruction, '请礼貌拒绝'); assert.equal(body.kind, 'recommend');
  assert.ok(!requests[0][1].body.includes('DO NOT TRANSMIT')); assert.match(requests[1][0], /csv_path=source.csv/);
  assert.equal(a.resultReply, '谢谢邀请'); assert.equal(a.aiBusy, false);
});
test('implicit latest binds the displayed quote to a request and follows new arrivals only on a fresh click', async () => {
  const a=app(); selected(a);
  a.messages=[{sender_id:'sender-a',message_id:'shown',content:'Address sent'},
              {sender_id:'sender-a',message_id:'pending',is_partial:true}];
  const posts=[];
  a.request=async (path,opts)=>{
    if (opts) {
      posts.push(JSON.parse(opts.body));
      if (posts.length===1) a.messages.push({sender_id:'sender-a',message_id:'next',content:'Corrected address'});
      return {id:'j'};
    }
    return {status:'completed',result:{sender_id:'sender-a',conversation_id:'person-a',suggested_reply:'收到'}};
  };
  await a.analyze();
  assert.deepEqual(posts[0].message_ids,['shown']);assert.equal(a.draftStale,true);
  assert.equal(a.draftQuote,'Address sent');
  const visits=[];a.centerAnchor=id=>visits.push(id);
  a.viewQuote(a.draftAnchors[0]);assert.deepEqual(visits,['shown']);
  assert.equal(a.generationLabel,'根据新消息重新生成');
  await a.analyze();
  assert.deepEqual(posts[1].message_ids,['next']);assert.deepEqual(posts[1].avoid_replies,[]);
  assert.deepEqual(a.selectedMessageIds,[]);assert.equal(a.draftStale,false);
  assert.equal(a.draftQuote,'Corrected address');a.undoReply();
  assert.equal(a.draftQuote,'Address sent');assert.equal(a.draftStale,true);
  a.messages.shift();assert.match(a.draftQuote,/已不在/);
  a.switchInput(true);assert.equal(a.draftQuote,'');
});
test('late AI result and foreign result identity are rejected', async () => {
  const a = app(); selected(a); const delayed = deferred(); a.request = async (_, opts) => opts ? { id: 'job' } : delayed.promise;
  const running = a.analyze(); await Promise.resolve(); await Promise.resolve(); a.memberChanged(); delayed.resolve({ status: 'completed', result: { suggested_reply: 'old' } }); await running;
  assert.equal(a.aiResult, null);
  a.request = async (_, opts) => opts ? { id: 'next' } : { status: 'completed', result: { sender_id: 'wrong', suggested_reply: 'wrong' } };
  await a.analyze(); assert.equal(a.aiResult, null); assert.match(a.aiError, /身份/);
});
test('failed job stays failed without automatically submitting another AI request', async () => {
  const a = app(); selected(a); let submissions = 0;
  a.request = async (_, opts) => opts ? (submissions++, { id: 'job' }) : { status: 'failed', error: '模型暂不可用' };
  await a.analyze(); assert.equal(submissions, 1); assert.equal(a.aiBusy, false); assert.equal(a.aiError, '模型暂不可用'); assert.equal(a.aiJobTimer, null);
});
test('editing unrelated preferences never detaches an in-flight request', async () => {
  const a=app(); selected(a); const finished=deferred();
  a.contextDays=6; a.inputText='给我点时间'; a.selectedMessageIds=['1'];
  let sent=0;
  a.request=async (path,opts)=>{
    if(opts?.method==='POST') { sent++;return {id:'a'}; }
    return finished.promise;
  };
  const running=a.analyze(); await Promise.resolve();
  a.applySettings({settings:{skin_id:'builtin-ling',context_days:1,reply_tone:'short'}});
  assert.equal(a.contextDays,6); assert.equal(a.aiBusy,true);
  finished.resolve({status:'completed',result:{conversation_id:'person-a',sender_id:'sender-a',suggested_reply:'我看下安排。'}});
  await running;
  assert.equal(sent,1); assert.equal(a.aiBusy,false); assert.equal(a.draftText,'我看下安排。');
  a.writeDraft('我过会看下安排。'); a.switchKind('meaning');
  assert.equal(a.currentResult,null); assert.equal(a.draftText,'');
  a.switchKind('reply'); assert.equal(a.draftText,'我过会看下安排。');
});
test('failed result lookup retries a GET without a new AI submission', async () => {
  const a=app(); selected(a); let post=0,read=0;
  a.request=async (url,opts)=>{
    if (opts?.method==='POST') { post++;return {id:'a'}; }
    assert.match(url,/jobs\/a\?/);
    if (++read===1) throw new Error('断开');
    return {status:'completed',result:{conversation_id:'person-a',sender_id:'sender-a',suggested_reply:'明天。'}};
  };
  await a.analyze(); assert.equal(a.draftRetry,true); await a.retryDraftRead();
  assert.equal(a.draftText,'明天。'); assert.equal(a.draftRetry,false); assert.equal(post,1); assert.equal(read,2);
});
test('new pasted text invalidates the previous response before it arrives', async () => {
  const a=app(), old=deferred(); a.pasteMode=true;
  a.pasteText='周六吗？'; a.request=()=>old.promise;
  const running=a.pasteGenerate(); a.pasteText='几点？'; a.invalidatePaste();
  old.resolve({suggested_reply:'周六吧。'}); await running;
  assert.equal(a.pasteText,'几点？'); assert.equal(a.draftText,''); assert.equal(a.currentBusy,false);
});
test('an active edit renews its lifetime and the draft still expires when unused', async t => {
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const a=app();selected(a);
  a.request=async (_,opts)=>opts ? {id:'a'} : {status:'completed',
    result:{conversation_id:'person-a',sender_id:'sender-a',suggested_reply:'再看看'}};
  await a.analyze();
  now+=29*60000; a.writeDraft('我再确认下');
  now+=2*60000; a.checkDraftLifetime();
  assert.equal(a.draftText,'我再确认下');
  now+=30*60000; a.checkDraftLifetime();
  assert.equal(a.draftText,'');
});
test('private, group-only and renamed contacts prefer bound display names and avatars', () => {
  const a=app();selected(a);
  const group={private:false,conversation_id:'some@chatroom',sender_id:'wxid_abc', sender:'小鹿'};
  assert.equal(a.itemName(group),'小鹿');
  assert.match(a.itemAvatar(group).avatar_url,/identity=wxid_abc&scope=s&v=1/);
  a.wechatState.available=false;
  assert.equal(a.itemAvatar(group).avatar_url,'');
  a.people[0].display_name='新备注';
  assert.equal(a.itemName({private:true,conversation_id:'person-a',sender_id:'person-a',sender:'旧名'}),'新备注');
});
test('a shared message ID is only selected for its exact group sender', () => {
  const a=app();selected(a);
  a.messages=['sender-a','sender-b'].map((sender_id,i)=>({sender_id,content:String(i),message_id:'duplicate'}));
  a.toggleMessage(a.messages[0]);assert.equal(a.originalSelection,'0');
  a.inputText='他们不能见到这个'; a.toggleMessage(a.messages[1]);
  assert.equal(a.originalSelection,'1'); assert.equal(a.inputText,''); assert.equal(a.selectedSenderId,'sender-b');
});
test('clicking a native sign fetches the newest turn for that sender, never a cached old one', async () => {
  const a=app(), key='a'.repeat(32); a.inbox=[{key,token:'old',status:'open'}]; a.inboxLoaded=true;
  a.openTab=async()=>{}; a.request=async()=>({items:[{key,token:'new',status:'open'}],scope:'example'});
  let target; a.openItem=async row=>{target=row;};
  await a.openReminder(key); assert.equal(target.token,'new');
  a.request=async()=>({items:[],scope:'example'}); target=null;
  await a.openReminder(key); assert.equal(target,null);
});
test('only the explicit full desktop chat opener can request read sync, and never zeroes counts optimistically', async () => {
  const a=app(); selected(a); const chat=a.people[0];a.activeTab='recent';a.showConversation=true;
  a.selectConversation=async()=>true; a.loadPeople=async()=>{}; a.desktopRead=true;
  const marks=()=>a._calls.filter(([kind])=>kind==='mark_wechat_read');
  await a.userOpenChat(chat);assert.equal(marks().length,0);
  a.desk=true; a.settings.sync_read=false; await a.userOpenChat(chat);assert.equal(marks().length,0);
  a.settings.sync_read=true; await a.userOpenChat(chat);assert.equal(marks().length,1);
  assert.equal(marks()[0][1].conversation_id,'person-a'); assert.equal(marks()[0][1].scope,'s');
  assert.equal(a.unread(chat),4);
  a.selectConversation=async()=>{a.selectedId='someone-else';return true;};
  await a.userOpenChat(chat);assert.equal(marks().length,1);
});
test('profile lookup uses selected sender ID and rejects unmatched reports', async () => {
  const a = app(); selected(a); a.personaSenderId = 'second-same-name'; let url;
  a.request = async value => { url = value; return { exists: true, binding_state: 'mismatched', profile: { overview: 'wrong' }, message: '来源不匹配' }; };
  await a.loadPersona(); assert.match(url, /sender_id=second-same-name/); assert.equal(a.persona, null);
});
test('late profile cannot overwrite another selected person', async () => {
  const a = app(); a.personaSenderId = 'a'; const pending = deferred(); a.request = () => pending.promise;
  const old = a.loadPersona(); a.personaSenderId = 'b'; a.personaVersion++;
  pending.resolve({ exists: true, binding_state: 'matched', profile: { overview: 'A' } }); await old; assert.equal(a.persona, null);
});
test('recall request binds scope and stable conversation ID; uncollected content stays unavailable', async () => {
  const a = app(); selected(a); a.retentionScope = 'current'; let requested;
  a.request = async url => { requested = url; return { total: 1, items: [{ id: 'r', original_captured: false, content_available: false, content: '', status: 'missing' }] }; };
  await a.loadRetention(); assert.match(requested, /api\/recalls/); assert.match(requested, /conversation_id=person-a/); assert.match(requested, /scope=s/);
  assert.equal(a.retainedItems[0].content_available, false);
});
test('unknown media status never claims background processing', () => {
  assert.match(mediaNotice([{ status: 'pending', metadata: { background_status: 'running' } }]), /仍在后台/);
  assert.doesNotMatch(mediaNotice([{ status: 'pending' }]), /仍在后台/);
  assert.equal(mediaNotice([{ status: 'partial' }]), '');
});
test('object reply variants copy only their actual text, not labels or field names', async () => {
  const a = app(), option = { label: '最像你', text: '谢谢你理解。' };
  assert.equal(a.replyLabel(option), '最像你'); await a.copy(a.replyText(option));
  assert.deepEqual(a._calls, [['copy_text', '谢谢你理解。']]);
});
test('captured media without text is still accurately labelled retained', () => {
  const a = app(); assert.equal(a.retentionLabel({ status: 'retained', media_state: 'ready', content_available: false }), '已留存');
  assert.equal(a.retentionLabel({ status: 'missing', content_available: false }), '未采集原文');
});
test('losing a verified source cannot leave an old AI task stuck as active', async () => {
  const a = app(); selected(a); a.aiBusy = true; a.aiResult = { suggested_reply: 'old' };
  a.request = async () => ({ conversations: [], wechat_state: { available: false, scope: '' } });
  await a.loadPeople(); assert.equal(a.aiBusy, false); assert.equal(a.aiResult, null); assert.equal(a.selectedId, '');
});
test('hover menu has a cancellable travel delay and opens panel without another native capability', async () => {
  const a = app(); a.people = [{ id: 'a', key: 'A' }]; await a.enterPet(); assert.equal(a.mode, 'menu');
  a.leavePet(); const id = a.closeTimer; assert.equal(a._timers.get(id).ms, 480); a.enterPet(); assert.ok(!a._timers.has(id));
  await a.openTab('reply'); await a.resizeTask; assert.equal(a.mode, 'panel'); a.leavePet(); assert.ok(!a._timers.has(a.closeTimer));
  a.collapse(); await a.resizeTask; assert.equal(a.mode, 'collapsed'); assert.deepEqual(a._calls, [['set_pet_mode','menu'],['set_pet_mode','panel'],['set_pet_mode','collapsed']]);
});
test('drag suppresses accidental click and only moves the companion window', async () => {
  const a = app(); a.startDrag({ button: 0, screenX: 100, screenY: 100 }); a.dragMove({ buttons:1, screenX: 120, screenY: 109 }); await Promise.resolve(); a.endDrag(); a.petClick();
  assert.equal(a.mode, 'collapsed'); assert.equal(a._calls[0][0], 'move_pet'); assert.deepEqual(a._calls[0].slice(1), [20, 9]);
});
test('copy uses native clipboard only; desktop pet source has no send action', async () => {
  const a = app(); await a.copy('建议文本'); assert.deepEqual(a._calls, [['copy_text', '建议文本']]);
  const source = fs.readFileSync(path.join(__dirname, '../web/pet.js'), 'utf8');
  assert.doesNotMatch(source, /send_wechat|send_message|insert_text|submit_draft|send-attempts/);
});
test('shutdown closes event stream and every pending poll', () => {
  const a = app(); let closed = false; a.stream = { close() { closed = true; } }; a.schedulePoll(); a.enterPet(); a.leavePet(); a.toast('test'); a.dispose();
  assert.equal(closed, true); assert.equal(a._timers.size, 0);
});
test('failed message read retries on the next poll without waiting for a new event', async () => {
  const a = app(); selected(a); a.mode = 'panel'; let reads = 0;
  a.loadPeople = async () => {};
  a.request = async url => url.startsWith('/api/live-state') ? { messages_fingerprint: 'new' } : (++reads === 1 ? Promise.reject(new Error('temporary')) : { messages: [{ message_id: 'new' }] });
  await a.refresh(); assert.equal(a.lastMessagesFingerprint, ''); assert.equal(reads, 1);
  await a.refresh(); assert.equal(a.lastMessagesFingerprint, 'new'); assert.equal(reads, 2); assert.equal(a.messages[0].message_id, 'new');
  await a.refresh(); assert.equal(reads, 2, 'unchanged metadata does not reload history');
});
test('opening the companion after collapsed notifications reads current messages', async () => {
  const a = app(); selected(a); let reads = 0; a.loadPeople = async () => {};
  a.request = async url => url.startsWith('/api/live-state') ? { messages_fingerprint: 'while-collapsed' } : (++reads, { messages: [] });
  await a.refresh(); assert.equal(reads, 0);
  a.mode = 'panel'; await a.refresh(); assert.equal(reads, 1);
});
test('person names prefer remarks and never fall back to raw identity keys', () => {
  const a = app();
  assert.equal(a.personName({ sender_id: 'wxid_hidden', remark: '小河的备注', nickname: '小河', display_name: '旧名字' }), '小河的备注');
  assert.equal(a.personName({ sender_id: 'wxid_hidden', display_name: 'wxid_hidden' }), '未命名联系人');
  assert.equal(a.personName({ sender_id: 'custom-wechat-id', display_name: 'custom-wechat-id' }), '未命名联系人');
  assert.equal(a.personName({ sender_id: 'wxid_hidden', display_name: '小河 [wxid_hidden]' }), '小河');
  assert.equal(a.personName({ sender_id: 'wxid_me', is_self: true }), '我');
  assert.equal(a.personName({ sender_id: 'wxid_hidden', display_name: '摄影群里的小河', nickname: '小河' }), '摄影群里的小河', 'backend group display name retains the group remark');
});
test('person search matches nickname and friendly sources without indexing internal IDs', () => {
  const a = app(), person = { sender_id: 'wxid_hidden', remark: '工作搭档', nickname: '小河', source_labels: ['摄影群', 'wxid_hidden'], conversation_ids: ['group@chatroom'] };
  const text = a.personSearchText(person);
  assert.match(text, /工作搭档/); assert.match(text, /小河/); assert.match(text, /摄影群/); assert.doesNotMatch(text, /wxid_hidden|group@chatroom/);
});
test('same-name people use friendly origins while remaining separate stable identities', async () => {
  const a = app();
  a.personaPeople = [{ sender_id: 'a', display_name: '小河', source_labels: ['家人群'] }, { sender_id: 'b', display_name: '小河', source_labels: ['摄影群'] }];
  assert.equal(a.personName(a.personaPeople[0]), a.personName(a.personaPeople[1])); assert.notEqual(a.personSource(a.personaPeople[0]), a.personSource(a.personaPeople[1]));
  a.personaSenderId = 'b'; let request;
  a.request = async url => { request = url; return { exists: false, binding_state: 'missing' }; };
  await a.loadPersona(); assert.match(request, /sender_id=b/); assert.equal(a.selectedPersonaPerson.source_labels[0], '摄影群');
});
test('person avatars resolve only through exact ID and recover on new URL revisions', () => {
  const a = app(); selected(a); a.people[0].id = 'sender-a';
  const first = { sender_id: 'sender-a', display_name: '同名' }, second = { sender_id: 'sender-b', display_name: '同名' };
  assert.notEqual(a.personAvatar(first), ''); assert.equal(a.personAvatar(second), '');
  a.failPersonAvatar(first); assert.equal(a.personAvatar(first), '');
  a.wechatState.avatar_revision = '2'; assert.match(a.personAvatar(first), /v=2/);
});
test('person picker filters names instead of exposing ID matches', () => {
  const a = app(), picker = createDefinition().components.PersonPicker;
  const item = { sender_id: 'wxid_hidden', nickname: '小雨', source_labels: ['读书会'] };
  const state = { items: [item], query: 'wxid_hidden', nameFor: a.personName, sourceFor: a.personSource, searchFor: a.personSearchText };
  assert.deepEqual(picker.computed.filtered.call(state), []);
  state.query = '读书会'; assert.deepEqual(picker.computed.filtered.call(state), [item]);
});
test('large person directory renders bounded pages and resets the page after searching', () => {
  const picker = createDefinition().components.PersonPicker;
  const state = { ...picker.data(), filtered: Array.from({ length: 3351 }, (_, i) => ({ sender_id: `internal-${i}` })) };
  assert.equal(picker.computed.visible.call(state).length, 24);
  state.visibleLimit += 24; assert.equal(picker.computed.visible.call(state).length, 48);
  picker.watch.query.call(state); assert.equal(state.visibleLimit, 24);
});
for (const mode of ['menu','panel']) test(`late desktop bridge resizes an already open ${mode}`, async () => {
  const a = app(); a._window.pywebview = undefined; a.mode = mode;
  await a.resize(true); assert.equal(a._calls.length,0);
  const sizing=[];
  a._window.pywebview={api:{get_pet_settings:async()=>({ok:true,settings:{skin_id:'builtin'}}),set_pet_expanded:async expanded=>{sizing.push(expanded);return {ok:true};}}};
  await a.loadSettings(); assert.equal(a.nativeReady,true); assert.deepEqual(sizing,[true]);
});
test('desktop readiness does not reopen a pet collapsed while settings were loading', async () => {
  const a=app(), settings=deferred(), sizing=[]; a.mode='menu';
  a._window.pywebview={api:{get_pet_settings:()=>settings.promise,set_pet_expanded:async expanded=>{sizing.push(expanded);return {ok:true};}}};
  const loading=a.loadSettings(); a.collapse(); settings.resolve({ok:true,settings:{skin_id:'builtin'}}); await loading;
  assert.equal(a.mode,'collapsed'); assert.deepEqual(sizing,[false]);
});
test('a reloaded collapsed page reconciles a previously expanded native window', async () => {
  const a=app(); let nativeExpanded=true; const sizing=[];
  a._window.pywebview={api:{get_pet_settings:async()=>({ok:true,settings:{skin_id:'builtin'}}),set_pet_expanded:async expanded=>{sizing.push(expanded);nativeExpanded=expanded;return {ok:true};}}};
  assert.equal(a.mode,'collapsed'); await a.loadSettings();
  assert.equal(nativeExpanded,false); assert.deepEqual(sizing,[false]);
});
test('native resize refusal is visible and stale resize errors do not overwrite newer actions', async () => {
  const a=app(); a._window.pywebview={api:{set_pet_expanded:async()=>({ok:false,message:'桌宠窗口尚未就绪'})}};
  await a.resize(true); assert.equal(a.notice,'桌宠窗口尚未就绪');
  const old=deferred(); a.notice=''; let calls=0;
  a._window.pywebview.api.set_pet_expanded=()=>++calls===1?old.promise:Promise.resolve({ok:true});
  const expanding=a.resize(true), collapsing=a.resize(false); old.resolve({ok:false,message:'old failure'}); await Promise.all([expanding,collapsing]);
  assert.equal(a.notice,'');
});
for (const mode of ['collapsed','menu','panel']) test(`new bridge readiness synchronizes exact ${mode} mode`, async () => {
  const a=app(); a._window.pywebview=undefined; a.mode=mode;
  await a.resize(mode);
  const modes=[]; a._window.pywebview={api:{get_pet_settings:async()=>({ok:true,settings:{skin_id:'builtin'}}),set_pet_mode:async value=>{modes.push(value);return {ok:true,mode:value};}}};
  await a.loadSettings(); assert.equal(a.nativeReady,true); assert.deepEqual(modes,[mode]);
});
test('rapid menu panel collapse requests finish in the latest mode without parallel native calls', async () => {
  const a=app(), first=deferred(), modes=[];
  a._window.pywebview={api:{set_pet_mode:mode=>{modes.push(mode);return modes.length===1?first.promise:Promise.resolve({ok:true,mode});}}};
  const menu=a.resize('menu'), panel=a.resize('panel'), collapsed=a.resize('collapsed');
  assert.deepEqual(modes,['menu']); first.resolve({ok:true,mode:'menu'});
  await Promise.all([menu,panel,collapsed]); assert.deepEqual(modes,['menu','collapsed']); assert.equal(a.resizeTask,null);
});
test('legacy expanded bridge remains compatible with all three front-end modes', async () => {
  const a=app(), expanded=[];
  a._window.pywebview={api:{set_pet_expanded:async value=>{expanded.push(value);return {ok:true};}}};
  await a.resize('menu'); await a.resize('panel'); await a.resize('collapsed'); assert.deepEqual(expanded,[true,true,false]);
});
test('mode refusal is displayed and never invokes the legacy method a second time', async () => {
  const a=app(); let fallback=0;
  a._window.pywebview={api:{set_pet_mode:async()=>({ok:false,message:'菜单窗口尚未就绪'}),set_pet_expanded:async()=>{fallback++;return {ok:true};}}};
  await a.resize('menu'); assert.equal(a.notice,'菜单窗口尚未就绪'); assert.equal(fallback,0);
});
test('color-key surface styling is explicit and survives settings responses without surface metadata', () => {
  const a=app(); assert.equal(a.nativeSurfaceKeyed,false);
  a.applySettings({settings:{skin_id:'builtin'},surface:{mode:'color_key',applied:true}}); assert.equal(a.nativeSurfaceKeyed,true);
  a.applySettings({settings:{skin_id:'builtin',scale:1.2}}); assert.equal(a.nativeSurfaceKeyed,true);
  a.applySettings({settings:{skin_id:'builtin'},surface:{mode:'color_key',applied:false}}); assert.equal(a.nativeSurfaceKeyed,false);
  a.applySettings({settings:{skin_id:'builtin'},surface:{mode:'transparent',applied:true}}); assert.equal(a.nativeSurfaceKeyed,false);
});
test('hover after a missed pointer-up clears stale drag without moving the pet', () => {
  const a=app(); a.startDrag({button:0,pointerId:7,screenX:100,screenY:100});
  a.dragMove({buttons:0,pointerId:7,screenX:400,screenY:500});
  assert.equal(a.drag,null); assert.deepEqual(a._calls,[]);
});
test('pointer movement from a different pointer cannot move a captured pet', () => {
  const a=app(); a.startDrag({button:0,pointerId:7,screenX:100,screenY:100});
  a.dragMove({buttons:1,pointerId:8,screenX:400,screenY:500});
  assert.equal(a.drag.moved,false); assert.deepEqual(a._calls,[]); a.endDrag();
});
test('drag movement is coalesced per frame and release flushes the final delta', async () => {
  const a=app(); a._window.requestAnimationFrame=undefined; a.startDrag({button:0,pointerId:1,screenX:100,screenY:100});
  a.dragMove({buttons:1,pointerId:1,screenX:112,screenY:104});
  a.dragMove({buttons:1,pointerId:1,screenX:120,screenY:109});
  assert.deepEqual(a._calls,[]); assert.equal(a._timers.size,1);
  const [id,frame]=[...a._timers][0]; assert.equal(frame.ms,16); a._timers.delete(id); frame.fn(); await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(a._calls,[['move_pet',20,9]]);
  a.dragMove({buttons:1,pointerId:1,screenX:125,screenY:110}); a.endDrag({pointerId:1});
  assert.deepEqual(a._calls,[['move_pet',20,9],['move_pet',5,1]]); assert.equal(a._timers.size,1); assert.equal(a._timers.get(a.gestureTimer).ms,500); assert.equal(a.drag,null); a.stopPetGesture(); assert.equal(a._timers.size,0);
});
test('lost pointer capture ends the gesture and ordinary hovering cannot resume it', () => {
  const a=app(); let releases=0;
  a.startDrag({button:0,pointerId:1,screenX:100,screenY:100,currentTarget:{setPointerCapture(){},hasPointerCapture(){return true;},releasePointerCapture(){releases++;}}});
  a.endDrag({pointerId:1}); a.dragMove({buttons:0,pointerId:1,screenX:300,screenY:400});
  assert.equal(releases,1); assert.deepEqual(a._calls,[]);
});
test('mouse focus does not independently expand the window; keyboard focus still opens the menu', async () => {
  const a=app(); a.petFocus({currentTarget:{matches:()=>false}}); assert.equal(a.mode,'collapsed'); assert.deepEqual(a._calls,[]);
  a.petFocus({currentTarget:{matches:()=>true}}); await a.resizeTask; assert.equal(a.mode,'menu'); assert.deepEqual(a._calls,[['set_pet_mode','menu']]);
});
test('switching panel tabs does not resize the native window again', async () => {
  const a=app(); a.people=[{id:'demo',key:'演示'}]; a.loadRetention=()=>{};a.loadPersonaPeople=()=>{};
  await a.openTab('recent'); await a.resizeTask;
  await a.openTab('persona');await a.openTab('retained');await a.openTab('settings');
  assert.equal(a.activeTab,'settings');assert.deepEqual(a._calls,[['set_pet_mode','panel']]);
  a.collapse();await a.resizeTask;await a.openTab('recent');await a.resizeTask;
  assert.deepEqual(a._calls,[['set_pet_mode','panel'],['set_pet_mode','collapsed'],['set_pet_mode','panel']]);
});
function controlledFrames(a) {
  const frames=new Map();let id=0;
  a._window.requestAnimationFrame=fn=>{frames.set(++id,fn);return id;};
  a._window.cancelAnimationFrame=handle=>frames.delete(handle);
  return {frames,async advance(){await new Promise(resolve=>setImmediate(resolve));assert.equal(frames.size,1);const [handle,fn]=[...frames][0];frames.delete(handle);fn();await new Promise(resolve=>setImmediate(resolve));}};
}
test('expansion waits for the native mask before mounting new menu content', async () => {
  const a=app(), native=deferred();a._window.pywebview={api:{set_pet_mode:()=>native.promise}};
  const opening=a.enterPet();assert.equal(a.requestedMode,'menu');assert.equal(a.mode,'collapsed');
  native.resolve({ok:true});await opening;assert.equal(a.mode,'menu');
});
test('contraction hides old content before Vue paint and two frames, then shrinks the mask', async () => {
  const a=app(), tick=deferred(), raf=controlledFrames(a);a.mode='menu';a.$nextTick=()=>tick.promise;
  const closing=a.collapse();assert.equal(a.mode,'collapsed');assert.equal(raf.frames.size,0);assert.deepEqual(a._calls,[]);
  tick.resolve();await raf.advance();assert.deepEqual(a._calls,[]);
  await raf.advance();await closing;assert.deepEqual(a._calls,[['set_pet_mode','collapsed']]);
});
test('leaving before delayed hover expansion resolves cannot reopen the menu', async () => {
  const a=app(), native=deferred(), modes=[];
  a._window.pywebview={api:{set_pet_mode:mode=>{modes.push(mode);return modes.length===1?native.promise:Promise.resolve({ok:true});}}};
  const opening=a.enterPet();a.leavePet();const closingTimer=a._timers.get(a.closeTimer);assert.equal(closingTimer.ms,480);
  a._timers.delete(a.closeTimer);closingTimer.fn();const closing=a.resizeTask;
  native.resolve({ok:true});await Promise.all([opening,closing]);
  assert.equal(a.mode,'collapsed');assert.equal(a.requestedMode,'collapsed');assert.deepEqual(modes,['menu','collapsed']);
});
test('reentering during paint delay cancels the obsolete shrinking mask', async () => {
  const a=app(),raf=controlledFrames(a);a.mode='menu';const closing=a.collapse();
  await new Promise(resolve=>setImmediate(resolve));assert.equal(raf.frames.size,1);
  const reopening=a.enterPet();await Promise.all([closing,reopening]);
  assert.equal(raf.frames.size,0);assert.equal(a.mode,'menu');assert.deepEqual(a._calls,[['set_pet_mode','menu']]);
});
test('disposing during paint wait releases the pending transition without changing native mask', async () => {
  const a=app(),raf=controlledFrames(a);a.mode='menu';const closing=a.collapse();
  await new Promise(resolve=>setImmediate(resolve));assert.equal(raf.frames.size,1);
  a.dispose();await closing;assert.equal(raf.frames.size,0);assert.deepEqual(a._calls,[]);
});
test('browser preview without a desktop bridge still opens and closes normally', async () => {
  const a=app();a._window.pywebview=undefined;a.people=[{id:'demo',key:'演示'}];
  await a.enterPet();assert.equal(a.mode,'menu');await a.openTab('recent');assert.equal(a.mode,'panel');
  await a.collapse();assert.equal(a.mode,'collapsed');assert.deepEqual(a._calls,[]);
});
function animatedElement() {
  let resolve,reject;const calls=[];
  const finished=new Promise((yes,no)=>{resolve=yes;reject=no;});
  const animation={finished,cancel(){calls.push('cancel');reject(new Error('cancelled'));}};
  return {style:{},animate(frames,options){calls.push({frames,options});return animation;},calls,resolve,reject};
}
test('native mask waits for exit animation completion before its two paint frames', async () => {
  const a=app(),raf=controlledFrames(a),element=animatedElement();a.mode='menu';let done=0;a.surfaceLeave(element,()=>done++);
  const closing=a.collapse();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(raf.frames.size,0);assert.deepEqual(a._calls,[]);assert.equal(element.style.pointerEvents,'none');
  element.resolve();await raf.advance();assert.equal(done,1);assert.deepEqual(a._calls,[]);
  await raf.advance();await closing;assert.deepEqual(a._calls,[['set_pet_mode','collapsed']]);assert.equal(a._timers.size,0);
});
test('reenter cancels exit waiting and its late animation cannot shrink the new menu', async () => {
  const a=app(),element=animatedElement();a.mode='menu';let done=0;a.surfaceLeave(element,()=>done++);
  const closing=a.collapse();await new Promise(resolve=>setImmediate(resolve));
  const reopening=a.enterPet();await Promise.all([closing,reopening]);assert.equal(a.mode,'menu');
  a.surfaceCancelled(element);element.resolve();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(done,1);assert.deepEqual(a._calls,[['set_pet_mode','menu']]);a.stopPetGesture();assert.equal(a._timers.size,0);
});
for(const ending of ['resolve','reject','timeout'])test(`surface animation ${ending} finishes once and releases its bounded timer`,async()=>{
  const a=app(),element=animatedElement();let done=0;a.surfaceEnter(element,()=>done++);
  if(ending==='timeout'){const [id,timer]=[...a._timers][0];assert.equal(timer.ms,320);a._timers.delete(id);timer.fn();}
  else if(ending==='reject')element.reject(new Error('cancelled'));else element.resolve();
  await new Promise(resolve=>setImmediate(resolve));a.surfaceCancelled(element);assert.equal(done,1);assert.equal(a._timers.size,0);
});
test('reduced motion surface transition uses only a short fade',()=>{
  const a=app(),element=animatedElement();a._window.matchMedia=()=>({matches:true});a.surfaceEnter(element,()=>{});
  assert.equal(element.calls[0].options.duration,110);assert.ok(element.calls[0].frames.every(frame=>frame.transform==='none'));a.dispose();
});
test('gesture replacement cancels its old timer and delayed completion cannot clear the new reaction',()=>{
  const a=app();a.playPetGesture('wave');const old=a._timers.get(a.gestureTimer);a.playPetGesture('pat');
  assert.equal(a._timers.size,1);assert.equal(a.gestureText,'嘿嘿 ♡');old.fn();assert.equal(a.gestureText,'嘿嘿 ♡');
  a.dispose();assert.equal(a._timers.size,0);assert.equal(a.gestureText,'');
});
test('five trusted builtins and imported skins share one bounded identity based catalogue',()=>{
  const a=app();a.skins=[{id:'builtin-cat',name:'server duplicate'},{id:'custom-a',name:'我的图片',url:'/api/pet/skins/custom-a/asset'},{id:'custom-a',name:'duplicate'}];
  assert.deepEqual(a.availableSkins.map(skin=>skin.id),['builtin-tuan','builtin-ling','builtin','builtin-cat','builtin-orb','custom-a']);
  assert.equal(a.availableSkins[3].symbol,'pixel-cat');assert.equal(a.availableSkins[4].symbol,'cloud-orb');
});
test('character selection changes only after successful persistence and ignores concurrent clicks',async()=>{
  const a=app(),saving=deferred();let saves=0;
  a._window.pywebview={api:{save_pet_settings:settings=>{saves++;assert.equal(settings.skin_id,'builtin-cat');return saving.promise;}}};
  const select=a.selectSkin('builtin-cat');assert.equal(a.settings.skin_id,'builtin-tuan');assert.equal(a.settingsBusy,true);
  await a.selectSkin('builtin-orb');assert.equal(saves,1);
  saving.resolve({ok:true,settings:{skin_id:'builtin-cat',skin_name:'奶糖'}});await select;
  assert.equal(a.settings.skin_id,'builtin-cat');assert.equal(a.petName,'奶糖');assert.equal(a.settingsBusy,false);assert.equal(a.settingsStatus,'已换成奶糖');
});
test('failed character persistence retains the saved companion and an unknown id is never saved',async()=>{
  const a=app();let saves=0;a._window.pywebview={api:{save_pet_settings:async()=>{saves++;return{ok:false,message:'磁盘写入未完成'};}}};
  await a.selectSkin('untrusted');assert.equal(saves,0);await a.selectSkin('builtin-cat');assert.equal(a.settings.skin_id,'builtin-tuan');assert.equal(a.settingsStatus,'磁盘写入未完成');assert.equal(a.settingsBusy,false);
});
test('a delayed settings read cannot overwrite a character saved after it began',async()=>{
  const a=app(),reading=deferred();a._window.pywebview={api:{get_pet_settings:()=>reading.promise,save_pet_settings:async settings=>({ok:true,settings})}};
  const load=a.loadSettings();await a.selectSkin('builtin-cat');reading.resolve({ok:true,settings:{skin_id:'builtin'}});await load;
  assert.equal(a.settings.skin_id,'builtin-cat');assert.equal(a.petName,'奶糖');
});
test('bridge readiness during a settings save does not invalidate that save or leave busy state stuck',async()=>{
  const a=app(),saving=deferred();a._window.pywebview={api:{save_pet_settings:()=>saving.promise,get_pet_settings:()=>{throw new Error('must not race the write');}}};
  const select=a.selectSkin('builtin-cat');await a.loadSettings();saving.resolve({ok:true,settings:{skin_id:'builtin-cat'}});await select;
  assert.equal(a.settingsBusy,false);assert.equal(a.settings.skin_id,'builtin-cat');
});
