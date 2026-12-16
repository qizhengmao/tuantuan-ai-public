// Isolated synthetic UI smoke. Never connects to the live capture or any AI service.
const { chromium } = require(process.env.PLAYWRIGHT_CORE || '../output/frontend-validation/node_modules/playwright-core');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..');
const output = path.join(root, 'output/frontend-validation');
const jobs = new Map(); const profileRequests = []; const assetVersions = {}; let jobCounter = 0;
let savedService = null, activeService = null, serviceTests = 0;
const publicServices = () => ({ok:true,services:savedService?[savedService]:[],active_id:activeService,storage:'dpapi-current-user'});
const now = '2026-11-03 16:20:00';
const conversations = [
  { id: 'demo-river', key: '小河', name: '小河', avatar_url: '/api/avatar?identity=demo-river&scope=demo&v=1', unread_count: 3, is_pinned: true, pin_order: 0, wechat_state_available: true },
  { id: 'demo-design@chatroom', key: '周末灵感小组', name: '周末灵感小组', avatar_url: '/api/avatar?identity=group&scope=demo&v=1', unread_count: 12, wechat_state_available: true },
  { id: 'demo-rain', key: '小雨', name: '小雨', unread_count: 0, wechat_state_available: true },
];
const people = [{ sender_id: 'demo-me', display_name: '我', is_self: true, source_labels: ['我的私聊'] },
  { sender_id: 'demo-river', display_name: '小河', remark: '小河', nickname: '河边散步', source_labels: ['周末灵感小组'], avatar_url: conversations[0].avatar_url },
  { sender_id: 'demo-rain', display_name: '小雨', source_labels: ['读书会'], avatar_url: '/api/avatar?identity=rain&scope=demo&v=1' },
  { sender_id: 'demo-river-other', display_name: '小河', source_labels: ['摄影群'], avatar_url: '/api/avatar?identity=river-other&scope=demo&v=1' },
  { sender_id: 'wxid_hidden_unnamed', display_name: 'wxid_hidden_unnamed', source_labels: ['读书会'] }];
const directory = [...people, ...Array.from({ length: 3346 }, (_, i) => ({ sender_id: `demo-extra-${i}`, display_name: `演示朋友 ${i}`, source_labels: ['合成测试通讯录'], avatar_url: `/api/avatar?identity=extra-${i}&scope=demo&v=1` }))];
const messages = [
  { message_id: 'm1', page_key: '1', sender_id: 'demo-river', sender: '小河', conversation_id: 'demo-river', type: 'text', time: now, content: '周末一起去河边走走吧？听说那家小店的咖啡不错。', sender_avatar_url: conversations[0].avatar_url },
  { message_id: 'm2', page_key: '2', sender_id: 'demo-me', sender: '我', conversation_id: 'demo-river', is_self: true, type: 'text', time: now, content: '听起来很不错，我看看时间～' },
  { message_id: 'm3', page_key: '3', sender_id: 'demo-river', sender: '小河', conversation_id: 'demo-river', type: 'image', time: now, content: '[图片]', media_url: '/api/demo-image', sender_avatar_url: conversations[0].avatar_url },
  { message_id: 'm4', page_key: '4', sender_id: 'demo-river', sender: '小河', conversation_id: 'demo-river', type: 'text', time: now, content: '不着急，等你有空再说。', sender_avatar_url: conversations[0].avatar_url },
];
const profile = { overview: '表达温和、直接，常用轻松的邀请给对方留下选择空间。', communication_style: ['喜欢用具体的小计划开启话题', '会主动照顾对方的安排'], traits: ['从现有表达看，倾向于耐心沟通'], how_to_communicate: '直接说明自己的时间，同时表达对邀请的回应。', evidence_and_uncertainty: '样本只覆盖部分日常聊天，不代表所有情境下的性格。', confidence: '中等', coverage: { analyzed_message_count: 128, conversation_count: 3, available_history_complete: true } };
const json = (res, value) => { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); };
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  if (url.pathname.startsWith('/api/ai/services')) {
    if (url.pathname.endsWith('/balance')) return json(res, !activeService ? {status:'unconfigured',label:'配置 AI',items:[]} : {status:savedService.balance.mode==='manual'?'manual':'ready',label:'余额',items:[{amount:savedService.balance.amount || '12.34',currency:'CNY'}],updated_at:'2026-11-04T06:00:00Z'});
    if (req.method==='GET') return json(res,publicServices());
    let text=''; for await (const chunk of req) text+=chunk; const body=JSON.parse(text);
    if (url.pathname.endsWith('/test')) { serviceTests++; assert.deepEqual(Object.keys(body).sort(),['api_key','base_url','model']); return json(res,{ok:true}); }
    if (url.pathname.endsWith('/activate')) { activeService=body.id; return json(res,publicServices()); }
    if (req.method==='DELETE') { savedService=null;activeService=null; return json(res,publicServices()); }
    savedService={id:'synthetic-service',name:body.name,model:body.model,base_url:body.base_url,has_key:true,balance:body.balance};
    return json(res,{...publicServices(),saved_id:savedService.id});
  }
  if(url.pathname==='/cache-primer') { res.writeHead(200,{'Content-Type':'text/html'});res.end('<link rel="stylesheet" href="/static/pet.css"><script src="/static/pet.js"></script>');return; }
  if (url.pathname === '/pet' || url.pathname.startsWith('/static/')) {
    const file = url.pathname === '/pet' ? path.join(root, 'web/pet.html') : path.join(root, 'web', url.pathname.slice(8));
    if (!file.startsWith(path.join(root, 'web') + path.sep) || !fs.existsSync(file)) { res.writeHead(404); res.end(); return; }
    if(['/static/pet.js','/static/pet.css'].includes(url.pathname)&&!url.searchParams.get('v')) {
      res.writeHead(200,{'Content-Type':file.endsWith('.css')?'text/css':'text/javascript','Cache-Control':'public,max-age=31536000,immutable'});
      res.end(file.endsWith('.css')?'html,body{background:rgb(239,239,239)!important}':'window.stalePetBundle=true;');return;
    }
    if(url.pathname.startsWith('/static/')) assetVersions[url.pathname]=url.searchParams.get('v');
    res.writeHead(200, { 'Content-Type': file.endsWith('.html') ? 'text/html; charset=utf-8' : file.endsWith('.webp') ? 'image/webp' : file.endsWith('.css') ? 'text/css' : 'text/javascript' }); res.end(fs.readFileSync(file)); return;
  }
  if (url.pathname === '/api/events') { res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('event: messages\ndata: {"revision":1}\n\n'); return; }
  if (url.pathname === '/api/followups') return json(res,{scope:'demo', items:[]});
  if (url.pathname === '/api/people') return json(res, { conversations, previews: { 小河: { time: now, content: '不着急，等你有空再说。' }, 周末灵感小组: { time: now, content: '分享了一个新的设计灵感' }, 小雨: { time: now, content: '今天的天气真好呀' } }, wechat_state: { available: true, scope: 'demo', avatar_scope: 'demo', avatar_revision: '1' } });
  if (url.pathname === '/api/live-state') return json(res, { messages_fingerprint: '1', capture: { freshness_state: 'live', mode: 'full_messages', source_latest_at: now, observed_message_latest_at: now } });
  if (url.pathname === '/api/messages') return json(res, { messages, total: messages.length });
  if (url.pathname === '/api/assistant/people') return json(res, { people: url.searchParams.get('conversation_id') === 'demo-river' ? people.slice(0, 2) : directory });
  if (url.pathname === '/api/assistant/profile') { profileRequests.push(url.searchParams.get('sender_id')); return json(res, { exists: true, profile, binding_state: 'matched' }); }
  if (url.pathname === '/api/recalls') return json(res, { total: 2, items: [{ id: 'r1', sender: '小河', conversation: '小河', recalled_at: now, content_available: true, original_captured: true, content: '周末如果有空的话，一起散步吗？', status: 'retained', type: 'text' }, { id: 'r2', sender: '小雨', conversation: '小雨', recalled_at: now, content_available: false, content: '', status: 'missing', type: 'image', media_state: 'missing', reason: '捕获到撤回事件时，原消息已经不可读取。' }] });
  if (url.pathname === '/api/assistant/jobs' && req.method === 'POST') {
    let text = ''; for await (const chunk of req) text += chunk; const body = JSON.parse(text); const id = String(++jobCounter); jobs.set(id, body); return json(res, { id, status: 'queued' });
  }
  if (url.pathname.startsWith('/api/assistant/jobs/')) { const body = jobs.get(url.pathname.split('/').pop()); return json(res, { status: 'completed', result: { sender_id: body.sender_id, conversation_id: body.conversation_id, suggested_reply: '听起来很棒！我这周末有点安排，等我确定时间再和你说，好不好？', style_notes: '参考了你轻松、简短的表达方式。', confidence: '中等', likely_meaning: '可能是在表达体谅，并把决定时间的空间留给你。', alternative_readings: ['也可能只是礼貌结束这一轮邀约。'], evidence_and_uncertainty: '措辞没有催促意味，但仅凭一句话无法确认真实期待。', reply_options: ['好呀，谢谢你理解，我确认好时间就告诉你。'], context: { days: body.context_days, message_count: 28 }, media: { missing: 1 } } }); }
  if (url.pathname === '/api/avatar' || url.pathname === '/api/demo-image') { res.writeHead(200, { 'Content-Type': 'image/svg+xml' }); res.end('<svg xmlns="http://www.w3.org/2000/svg" width="240" height="160"><rect width="240" height="160" fill="#dcebf1"/><circle cx="177" cy="37" r="20" fill="#f8eacb"/><path d="M0 110L80 50L150 120L190 85L240 120V160H0" fill="#92b9ba"/></svg>'); return; }
  res.writeHead(404); res.end('{}');
});
(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.PET_TEST_BROWSER || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', headless: true });
    const page = await browser.newPage({ viewport: { width: 430, height: 640 }, deviceScaleFactor: 1 });
    const errors = []; page.setDefaultTimeout(8500); page.on('pageerror', error => { errors.push(error.message); console.error(error.message); });
    await page.addInitScript(() => { window.nativeCalls = []; window.pywebview = { api: {
      get_pet_settings: async () => ({ ok: true, settings: window.demoSettings || { skin_id: 'builtin', skin_name: '小蓝', scale: 1, context_days: 3, always_on_top: true }, skins: [{id:'demo-imported',name:'自定义小伙伴',url:'/api/demo-image'}], ...(window.demoSurface?{surface:window.demoSurface}:{}) }),
      save_pet_settings: async settings => {window.nativeCalls.push(['save',settings.skin_id]);if(window.demoHoldSave){window.demoHoldSave=false;await new Promise(resolve=>{window.demoSaveRelease=resolve;});}if(window.demoSaveFail)return{ok:false,message:'合成保存失败'};window.demoSettings={...settings,skin_name:({'builtin':'小蓝','builtin-cat':'奶糖','builtin-orb':'云团','builtin-ling':'铃音','builtin-tuan':'团团','demo-imported':'自定义小伙伴'})[settings.skin_id],skin_url:settings.skin_id==='demo-imported'?'/api/demo-image':''};return{ok:true,settings:window.demoSettings,skins:[{id:'demo-imported',name:'自定义小伙伴',url:'/api/demo-image'}]};},
      set_pet_mode: async mode => { const current=document.querySelector('.pet-app');window.nativeCalls.push(['mode', mode, {dom_mode:['collapsed','menu','panel'].find(value=>current?.classList.contains('mode-'+value)),menu_present:!!document.querySelector('.hover-menu'),panel_present:!!document.querySelector('.companion-panel')}]);if(mode==='menu'&&window.demoHoldMenu){window.demoHoldMenu=false;await new Promise(resolve=>{window.demoModeRelease=resolve;});}const sizes={collapsed:[136,156],menu:[224,440],panel:[430,640]},[width,height]=sizes[mode];return { ok: true, mode,canvas_width:430,canvas_height:640,active_x:430-width,active_y:640-height,active_width:width,active_height:height }; },
      set_pet_expanded: async value => { window.nativeCalls.push(['legacy-expand', value]); return { ok: true }; },
      move_pet: async (...args) => { window.nativeCalls.push(['move', ...args]); return { ok: true }; }, copy_text: async text => { window.nativeCalls.push(['copy', text]); return { ok: true }; },
    } }; });
    const origin=`http://127.0.0.1:${server.address().port}`;
    await page.goto(`${origin}/cache-primer`); assert.equal(await page.evaluate(()=>window.stalePetBundle),true);
    await page.goto(`${origin}/pet`); await page.locator('.pet-button').waitFor();
    assert.equal(await page.evaluate(()=>Boolean(window.stalePetBundle)),false);
    for(const file of ['/static/pet.js','/static/pet.css','/static/vendor/vue.global.prod.js']) assert.match(assetVersions[file],/^[a-f0-9]{16}$/);
    const animationEvidence=await page.evaluate(()=>{
      const robot=window.demoPetNode=document.querySelector('.pet-art .robot'),eyes=robot.querySelector('.bot-eyes');
      window.demoPetFloat=robot.getAnimations()[0];window.demoPetBlink=eyes.getAnimations()[0];
      const rect=document.querySelector('.pet-button').getBoundingClientRect();
      return {float:getComputedStyle(robot).animationName,blink:getComputedStyle(eyes).animationName,
        floatState:window.demoPetFloat?.playState,blinkState:window.demoPetBlink?.playState,
        anchor:{right:innerWidth-rect.right,bottom:innerHeight-rect.bottom},rect:{left:rect.left,top:rect.top,right:rect.right,bottom:rect.bottom}};
    });
    assert.equal(animationEvidence.float,'pet-idle');assert.equal(animationEvidence.blink,'pet-blink');
    assert.equal(animationEvidence.floatState,'running');assert.equal(animationEvidence.blinkState,'running');
    await page.evaluate(()=>{for(const animation of document.getAnimations())animation.pause();window.demoPetFloat.currentTime=0;window.demoPetBlink.currentTime=0;});
    const openEyes=await page.locator('.pet-art .robot').screenshot({path:path.join(output,'pet-synthetic-eyes-open.png'),omitBackground:true});
    await page.evaluate(()=>{window.demoPetBlink.currentTime=1800;});
    const closedEyes=await page.locator('.pet-art .robot').screenshot({path:path.join(output,'pet-synthetic-eyes-closed.png'),omitBackground:true});
    assert.notEqual(Buffer.compare(openEyes,closedEyes),0,'visible SVG eyes must change pixels during a blink');
    assert.ok(await page.locator('.pet-art .bot-eyes').evaluate(el=>new DOMMatrixReadOnly(getComputedStyle(el).transform).d<.1));
    await page.evaluate(()=>{for(const animation of document.getAnimations())animation.play();});
    await page.screenshot({ path: path.join(output, 'pet-synthetic-collapsed.png'), clip:{x:294,y:484,width:136,height:156}, omitBackground: true });
    await page.evaluate(()=>{window.demoHoldMenu=true;});await page.locator('.pet-button').hover();
    await page.waitForFunction(()=>typeof window.demoModeRelease==='function');
    assert.equal(await page.locator('.hover-menu').count(),0,'menu must remain absent while native expansion is pending');
    await page.mouse.move(10,10);await page.waitForTimeout(550);await page.evaluate(()=>window.demoModeRelease());
    await page.waitForFunction(()=>window.nativeCalls.at(-1)?.[0]==='mode'&&window.nativeCalls.at(-1)?.[1]==='collapsed');
    assert.equal(await page.locator('.hover-menu').count(),0,'late expansion must not reopen a menu after pointer leave');
    await page.locator('.pet-button').hover(); await page.locator('.hover-menu').waitFor();
    const menuGeometry=await page.locator('.hover-menu').evaluate(el=>{
      const menu=el.getBoundingClientRect(), pet=document.querySelector('.pet-button').getBoundingClientRect();
      return {menu:{left:menu.left,top:menu.top,right:menu.right,bottom:menu.bottom},pet:{left:pet.left,top:pet.top,right:pet.right,bottom:pet.bottom},
        backgrounds:[document.documentElement,document.body,document.querySelector('#pet-app'),document.querySelector('.pet-app'),document.querySelector('.pet-zone')].map(node=>getComputedStyle(node).backgroundColor)};
    });
    assert.equal(await page.locator('.hover-menu>button').count(),5);
    for(const rect of [menuGeometry.menu,menuGeometry.pet]) { assert.ok(rect.left>=206&&rect.top>=200&&rect.right<=430&&rect.bottom<=640); }
    assert.deepEqual(menuGeometry.backgrounds,Array(5).fill('rgba(0, 0, 0, 0)'));
    assert.deepEqual({right:430-menuGeometry.pet.right,bottom:640-menuGeometry.pet.bottom},animationEvidence.anchor);
    assert.deepEqual(menuGeometry.pet,animationEvidence.rect,'hover cannot change the pet position on a fixed surface');
    assert.equal(await page.locator('.mode-menu .pet-zone').evaluate(el=>el.getBoundingClientRect().height),440);
    assert.ok((await page.evaluate(()=>window.nativeCalls)).some(call=>call[0]==='mode'&&call[1]==='menu'));
    await page.screenshot({ path: path.join(output, 'pet-synthetic-menu.png'), clip:{x:206,y:200,width:224,height:440}, omitBackground: true });
    const collapsedBeforeReverse=await page.evaluate(()=>window.nativeCalls.filter(call=>call[0]==='mode'&&call[1]==='collapsed').length);
    await page.mouse.move(10,10);await page.waitForFunction(()=>document.querySelector('.hover-menu')?.style.pointerEvents==='none');
    // Locator.hover waits for several stable frames, which can outlast the
    // entire exit on a busy machine. Re-enter the already measured button now.
    const petRect=animationEvidence.rect;
    await page.mouse.move((petRect.left+petRect.right)/2, (petRect.top+petRect.bottom)/2);
    await page.waitForFunction(()=>document.querySelector('.mode-menu .hover-menu')&&getComputedStyle(document.querySelector('.hover-menu')).opacity==='1');
    assert.equal(await page.evaluate(()=>window.nativeCalls.filter(call=>call[0]==='mode'&&call[1]==='collapsed').length),collapsedBeforeReverse,'reenter during exit must cancel the pending shrinking mask');
    const movedBeforePat=await page.evaluate(()=>window.nativeCalls.filter(call=>call[0]==='move').length);
    await page.getByRole('button',{name:'摸摸小伙伴',exact:true}).click();await page.locator('.pet-reaction').filter({hasText:'嘿嘿'}).waitFor();
    await page.screenshot({path:path.join(output,'pet-synthetic-pat.png'),clip:{x:206,y:200,width:224,height:440},omitBackground:true});
    assert.equal(await page.evaluate(()=>window.nativeCalls.filter(call=>call[0]==='move').length),movedBeforePat);
    assert.equal(await page.locator('.robot').evaluate(el=>getComputedStyle(el).filter),'none');
    await page.evaluate(()=>{window.demoSurface={mode:'color_key',applied:true};window.dispatchEvent(new Event('pywebviewready'));});
    await page.locator('.pet-app.native-color-key').waitFor();
    const keyedStyles=await page.evaluate(()=>({robot:getComputedStyle(document.querySelector('.robot')).filter,menu:getComputedStyle(document.querySelector('.hover-menu')).boxShadow,ground:getComputedStyle(document.querySelector('.pet-shadow')).visibility}));
    assert.deepEqual(keyedStyles,{robot:'none',menu:'none',ground:'hidden'});
    await page.screenshot({path:path.join(output,'pet-synthetic-color-key-menu.png'),clip:{x:206,y:200,width:224,height:440},omitBackground:true});
    await page.evaluate(()=>{window.demoSurface={mode:'transparent',applied:true};window.dispatchEvent(new Event('pywebviewready'));});
    await page.locator('.pet-app.native-color-key').waitFor({state:'hidden'});
    assert.equal(await page.locator('.robot').evaluate(el=>getComputedStyle(el).filter),'none');
    await page.locator('.hover-menu button').filter({ hasText: '最近会话' }).click(); await page.locator('.conversation-row').first().waitFor();
    assert.deepEqual(await page.evaluate(()=>({sameNode:window.demoPetNode===document.querySelector('.pet-art .robot'),sameAnimation:window.demoPetFloat===window.demoPetNode.getAnimations()[0],visibility:getComputedStyle(document.querySelector('.pet-zone')).visibility})),{sameNode:true,sameAnimation:true,visibility:'hidden'});
    assert.ok((await page.evaluate(()=>window.nativeCalls)).some(call=>call[0]==='mode'&&call[1]==='panel'));
    assert.equal(await page.locator('.conversation-row').count(), 3);
    await page.screenshot({ path: path.join(output, 'pet-synthetic-conversations.png'), omitBackground: true });
    await page.locator('.conversation-row').first().click(); await page.locator('.message-row').first().waitFor();
    await page.locator('.message-row').last().locator('.bubble').click();
    await page.screenshot({ path: path.join(output, 'pet-synthetic-chat.png'), omitBackground: true });
    await page.locator('.selection-toolbar button').filter({hasText:'帮我回'}).click(); await page.locator('button.wide').filter({ hasText: '生成回复建议' }).click();
    await page.locator('.suggested-reply').waitFor(); await page.locator('.copy-button').click();
    assert.ok((await page.evaluate(() => window.nativeCalls)).some(call => call[0] === 'copy'));
    await page.screenshot({ path: path.join(output, 'pet-synthetic-reply.png'), omitBackground: true });
    await page.locator('.toast').waitFor({ state: 'hidden' });
    await page.locator('.segmented button').filter({ hasText: '理解含义' }).click(); await page.locator('button.wide').filter({ hasText: '看看可能' }).click(); await page.locator('.result-card h2').filter({ hasText: '一种可能' }).waitFor();
    await page.locator('.bottom-nav button').filter({ hasText: '人物' }).click(); await page.locator('.persona-card').waitFor();
    await page.locator('.person-picker-trigger').click();
    assert.equal(await page.locator('.person-option').count(), 24);
    assert.ok(await page.locator('.person-option .avatar img').count() >= 3);
    assert.doesNotMatch(await page.locator('.tool-page').innerText(), /demo-river|wxid_hidden/);
    await page.screenshot({ path: path.join(output, 'pet-synthetic-person-picker.png'), omitBackground: true });
    await page.locator('.picker-more').click(); assert.equal(await page.locator('.person-option').count(), 48);
    const searchingAt = Date.now(); await page.locator('.picker-search input').fill('演示朋友 3345');
    await page.locator('.person-option').filter({ hasText: '演示朋友 3345' }).waitFor(); const searchMs = Date.now() - searchingAt;
    assert.equal(await page.locator('.person-option').count(), 1);
    await page.locator('.picker-search input').fill('摄影群'); await page.locator('.person-option').click();
    await page.waitForFunction(() => document.querySelector('.person-picker-trigger')?.textContent.includes('摄影群'));
    assert.equal(profileRequests.at(-1), 'demo-river-other');
    await page.locator('.person-picker-trigger').click(); await page.locator('.picker-search input').fill('wxid_hidden_unnamed'); assert.equal(await page.locator('.person-option').count(), 0);
    await page.locator('.picker-search input').fill('未命名联系人'); assert.equal(await page.locator('.person-option').count(), 1);
    await page.locator('.picker-search input').fill('周末灵感小组'); await page.locator('.person-option').click();
    await page.screenshot({ path: path.join(output, 'pet-synthetic-persona.png'), omitBackground: true });
    await page.getByRole('button',{name:'从微信读取',exact:true}).first().waitFor();
    assert.equal(await page.locator('.bottom-nav button').filter({hasText:'留存'}).count(),0);
    await page.getByRole('button',{name:'设置', exact:true}).click(); await page.locator('.skin-preview').waitFor();
    await page.screenshot({ path: path.join(output, 'pet-synthetic-settings.png'), omitBackground: true });
    const bounds = await page.locator('.companion-panel').evaluate(el => ({ width: el.getBoundingClientRect().width, height: el.getBoundingClientRect().height, horizontalOverflow: el.scrollWidth > el.clientWidth }));
    assert.equal(bounds.horizontalOverflow, false); assert.deepEqual(errors, []);
    await page.keyboard.press('Tab');await page.locator('.panel-header button').first().focus();
    const formFocus=await page.locator('.panel-header button').first().evaluate(el=>getComputedStyle(el).outlineWidth);
    assert.equal(formFocus,'2px','normal form controls keep a visible keyboard focus ring');
    const exitingAt=Date.now();await page.getByRole('button',{name:'收起为桌宠'}).click();
    assert.equal(await page.locator('.companion-panel').count(),1,'content remains mounted during its exit animation');
    await page.locator('.companion-panel').waitFor({state:'detached'});
    const exitMs=Date.now()-exitingAt;assert.ok(exitMs>=170);
    await page.waitForFunction(()=>window.nativeCalls.at(-1)?.[0]==='mode'&&window.nativeCalls.at(-1)?.[1]==='collapsed');
    assert.equal(await page.evaluate(()=>window.nativeCalls.at(-1)[2].panel_present),false,'native mask shrinks after panel exit removes the DOM');
    assert.equal(await page.locator('.companion-panel').count(),0,'panel content must unmount after its exit animation');
    assert.deepEqual(await page.evaluate(()=>({sameNode:window.demoPetNode===document.querySelector('.pet-art .robot'),sameAnimation:window.demoPetFloat===window.demoPetNode.getAnimations()[0],visibility:getComputedStyle(document.querySelector('.pet-zone')).visibility})),{sameNode:true,sameAnimation:true,visibility:'visible'});
    assert.deepEqual(await page.locator('.pet-button').evaluate(el=>{const r=el.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom};}),animationEvidence.rect);
    const maskSequencing=await page.evaluate(()=>({menu:window.nativeCalls.find(call=>call[0]==='mode'&&call[1]==='menu')?.[2]?.dom_mode,panel:window.nativeCalls.find(call=>call[0]==='mode'&&call[1]==='panel')?.[2]?.dom_mode,contractions:window.nativeCalls.filter(call=>call[0]==='mode'&&call[1]==='collapsed').every(call=>call[2]?.dom_mode==='collapsed')}));
    assert.deepEqual(maskSequencing,{menu:'collapsed',panel:'menu',contractions:true});
    await page.keyboard.press('Tab');await page.locator('.pet-button').focus();
    assert.equal(await page.locator('.pet-button').evaluate(el=>getComputedStyle(el).outlineStyle),'none');
    await page.emulateMedia({reducedMotion:'reduce'});
    const reducedMotion=await page.locator('.pet-art .robot').evaluate(el=>({body:getComputedStyle(el).animationName,eyes:getComputedStyle(el.querySelector('.bot-eyes')).animationName,bodyState:el.getAnimations()[0]?.playState,eyesState:el.querySelector('.bot-eyes').getAnimations()[0]?.playState}));
    assert.deepEqual(reducedMotion,{body:'pet-breathe',eyes:'pet-blink',bodyState:'running',eyesState:'running'});
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.locator('.hover-menu').waitFor();await page.locator('.hover-menu>button').filter({hasText:'设置'}).click();await page.locator('.skin-grid').waitFor();
    assert.equal(await page.locator('.skin-card').count(),6);
    assert.ok(await page.locator('.skin-card .bot-eyes').evaluateAll(elements=>elements.every(el=>el.getAnimations().length===0)),'gallery eye previews are static');
    await page.screenshot({path:path.join(output,'pet-synthetic-character-gallery.png'),omitBackground:true});
    await page.evaluate(()=>{window.demoPetButton=document.querySelector('.pet-button');window.demoHoldSave=true;});
    await page.getByRole('button',{name:'切换为奶糖',exact:true}).click();await page.waitForFunction(()=>typeof window.demoSaveRelease==='function');
    assert.equal(await page.locator('.settings-page .setting-row input:disabled,.settings-page .setting-row select:disabled').count(),2);assert.equal(await page.locator('.skin-card:disabled').count(),6);
    assert.equal(await page.getByRole('button',{name:'切换为小蓝',exact:true}).getAttribute('aria-pressed'),'true');
    await page.evaluate(()=>window.demoSaveRelease());await page.waitForFunction(()=>document.querySelector('.skin-card[aria-label="切换为奶糖"]')?.getAttribute('aria-pressed')==='true');
    await page.evaluate(()=>{window.demoSaveFail=true;});await page.getByRole('button',{name:'切换为云团',exact:true}).click();await page.locator('.skin-save-status').filter({hasText:'合成保存失败'}).waitFor();
    assert.equal(await page.getByRole('button',{name:'切换为奶糖',exact:true}).getAttribute('aria-pressed'),'true');await page.evaluate(()=>{window.demoSaveFail=false;});
    await page.getByRole('button',{name:'收起为桌宠'}).click();await page.locator('.companion-panel').waitFor({state:'detached'});
    assert.equal(await page.locator('.pet-art .robot').evaluate(el=>getComputedStyle(el).animationName),'pet-cat-idle');
    await page.screenshot({path:path.join(output,'pet-synthetic-cat.png'),clip:{x:294,y:484,width:136,height:156},omitBackground:true});
    await page.locator('.pet-button').hover();await page.locator('.hover-menu>button').filter({hasText:'设置'}).click();
    await page.getByRole('button',{name:'切换为云团',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.skin-card[aria-label="切换为云团"]')?.getAttribute('aria-pressed')==='true');
    await page.getByRole('button',{name:'收起为桌宠'}).click();await page.locator('.companion-panel').waitFor({state:'detached'});
    assert.equal(await page.locator('.pet-art .robot').evaluate(el=>getComputedStyle(el).animationName),'pet-orb-idle');
    await page.screenshot({path:path.join(output,'pet-synthetic-orb.png'),clip:{x:294,y:484,width:136,height:156},omitBackground:true});
    assert.equal(await page.evaluate(()=>window.demoPetButton===document.querySelector('.pet-button')),true);
    assert.deepEqual(await page.locator('.pet-button').evaluate(el=>{const r=el.getBoundingClientRect();return {left:r.left,top:r.top,right:r.right,bottom:r.bottom};}),animationEvidence.rect);
    await page.locator('.pet-button').hover();await page.locator('.hover-menu>button').filter({hasText:'设置'}).click();
    await page.getByRole('button',{name:'切换为自定义小伙伴',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.skin-card[aria-label="切换为自定义小伙伴"]')?.getAttribute('aria-pressed')==='true');
    assert.match(await page.locator('.pet-gesture>img').getAttribute('src'),/api\/demo-image/);
    assert.equal(await page.evaluate(()=>window.demoPetButton===document.querySelector('.pet-button')),true);
    await page.getByRole('button',{name:'切换为云团',exact:true}).click();
    await page.locator('.toast').waitFor({state:'hidden'});
    await page.getByRole('button',{name:'AI 服务',exact:true}).click();
    await page.getByRole('button',{name:'＋ 添加 API Key',exact:true}).click();
    assert.equal(await page.locator('.ai-advanced').getAttribute('open'),null);
    await page.getByLabel('API Key',{exact:true}).fill('synthetic-ui-key');
    assert.equal(await page.getByLabel('API Key',{exact:true}).getAttribute('type'),'password');
    const saveRect=await page.getByRole('button',{name:'保存并使用',exact:true}).boundingBox();
    assert.ok(saveRect.y+saveRect.height<574,'default save action is visible without scrolling');
    await page.screenshot({path:path.join(output,'pet-ai-simple-settings.png'),omitBackground:true});
    await page.getByRole('button',{name:'测试连接',exact:true}).click();
    await page.locator('.status-note').filter({hasText:'连接测试成功'}).waitFor();
    assert.equal(serviceTests,1);
    await page.getByRole('button',{name:'保存并使用',exact:true}).click();
    await page.locator('.service-active').waitFor();
    await page.waitForFunction(()=>document.querySelector('.ai-current')?.textContent.includes('12.34'));
    assert.doesNotMatch(await page.locator('.ai-settings').innerText(),/synthetic-ui-key/);
    assert.doesNotMatch(await page.evaluate(()=>JSON.stringify({local:{...localStorage},session:{...sessionStorage}})),/synthetic-ui-key/);
    await page.getByRole('button',{name:'编辑',exact:true}).click();
    assert.equal(await page.getByLabel('API Key',{exact:true}).inputValue(),'');
    await page.locator('.ai-advanced summary').click();
    await page.locator('.ai-advanced label').filter({hasText:'桌宠余额提示'}).locator('select').selectOption('manual');
    await page.getByLabel('当前余额',{exact:true}).fill('42.50');
    await page.screenshot({path:path.join(output,'pet-ai-manual-balance.png'),omitBackground:true});
    await page.getByRole('button',{name:'保存并使用',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.ai-current')?.textContent.includes('手动 CNY 42.50'));
    await page.getByRole('button',{name:'收起为桌宠'}).click();
    await page.locator('.companion-panel').waitFor({state:'detached'});
    const balanceBounds=await page.locator('.pet-balance').evaluate(el=>{const r=el.getBoundingClientRect();return{x:r.x,y:r.y,right:r.right,bottom:r.bottom};});
    assert.ok(balanceBounds.x>=294&&balanceBounds.y>=484&&balanceBounds.right<=430&&balanceBounds.bottom<=640);
    await page.mouse.move(0,0);await page.waitForTimeout(550);
    await page.screenshot({path:path.join(output,'pet-ai-balance-badge.png'),clip:{x:294,y:484,width:136,height:156},omitBackground:true});
    await page.getByRole('button',{name:'查看 AI 余额和设置'}).click();
    await page.locator('.ai-current').waitFor();
    await page.getByRole('button',{name:'删除',exact:true}).click();
    await page.getByRole('button',{name:'确认删除',exact:true}).click();
    await page.waitForFunction(()=>document.querySelector('.ai-current')?.textContent.includes('原有配置'));
    fs.writeFileSync(path.join(output,'pet-ai-settings-smoke.json'),JSON.stringify({synthetic_only:true,secret_masked:true,secret_absent_from_browser_storage:true,save_and_activate:true,edit_preserves_blank_key:true,test_only_configuration:true,manual_balance_marked:true,balance_within_mask:balanceBounds,badge_opens_settings:true,delete_active_falls_back:true,screenshots:3},null,2));
    assert.deepEqual(errors,[]);
    assert.ok(!(await page.evaluate(()=>window.nativeCalls)).some(call=>call[0]==='legacy-expand'));
    fs.writeFileSync(path.join(output, 'pet-synthetic-smoke.json'), JSON.stringify({ synthetic_only: true, javascript_errors: errors, stale_cache_bypassed:true,asset_versions:assetVersions,conversation_count: 3, native_copy_verified: true, friendly_person_picker_verified: true, same_name_selection_verified: true, person_count: directory.length, first_page: 24, search_ms: searchMs, canvas_viewport:{width:430,height:640},menu_active_rect:{x:206,y:200,width:224,height:440},maskSequencing,late_hover_expansion_cancelled:true,exit_animation_ms:exitMs,exit_animation_before_mask:true,reverse_during_exit_cancelled:true,character_switch_and_save_failure_verified:true,previews_static:true,menu_geometry:menuGeometry,color_key_styles:keyedStyles,animationEvidence,reducedMotion,pet_node_and_animation_preserved:true,blink_pixels_changed:true,pet_focus_outline_removed:true,other_focus_outline_preserved:true,bounds, screenshots: 16 }, null, 2));
    console.log(JSON.stringify({ passed: true, synthetic_only: true, javascript_errors: errors.length, stale_cache_bypassed:true,screenshots: 16, person_count: directory.length, first_page: 24, search_ms: searchMs, canvas_viewport:{width:430,height:640},menu_active_rect:{x:206,y:200,width:224,height:440},maskSequencing,late_hover_expansion_cancelled:true,exit_animation_ms:exitMs,exit_animation_before_mask:true,reverse_during_exit_cancelled:true,character_switch_and_save_failure_verified:true,previews_static:true,color_key_styles:keyedStyles,animationEvidence,reducedMotion,bounds }));
  } finally { if (browser) await browser.close(); server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); }
})().catch(error => { console.error(error); process.exitCode = 1; });
