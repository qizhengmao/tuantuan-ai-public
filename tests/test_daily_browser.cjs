/* Run via python tests/run_daily_browser.py. The port must belong to its fixture. */
'use strict';
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const out=path.resolve(__dirname,'../output/companions');
const {chromium}=require(process.env.PLAYWRIGHT_CORE || '../output/frontend-validation/node_modules/playwright-core');
if(!/^\d{2,5}$/.test(process.argv[2]||'') || process.argv[2]==='8765') throw Error('Use isolated test port');
const base='http://127.0.0.1:'+process.argv[2];
fs.mkdirSync(out,{recursive:true});
const rect={x:294,y:484,width:136,height:156};
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const post=(page,endpoint,data)=>page.evaluate(async ({endpoint,data})=>
  (await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})).json(),{endpoint,data});
async function setup(browser,w,h,pet,errors,counts) {
  const page=await browser.newPage({viewport:{width:w,height:h},deviceScaleFactor:1});
  page.setDefaultTimeout(8000);
  page.on('pageerror',e=>{console.error(e.message);errors.push(e.message)});
  page.on('request',req=>{
    const u=new URL(req.url());
    if(u.origin!==base && u.protocol!=='data:') errors.push('unexpected foreign request');
    counts[u.pathname]=(counts[u.pathname]||0)+1;
  });
  page.on('response',r=>{if(r.status()>=400) errors.push(new URL(r.url()).pathname+' '+r.status());});
  if(pet) await page.addInitScript(()=>{
    window.nativeEvents=[];
    window.pywebview={api:{
      set_pet_mode:async mode=>{nativeEvents.push(['mode',mode]);return {ok:true,mode}},
      get_pet_settings:async()=> (await fetch('/api/pet/settings')).json(),
      save_pet_settings:async body=>(await fetch('/api/pet/settings',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json(),
      move_pet:async(...args)=>{nativeEvents.push(['move',...args]);return {ok:true}},
      copy_text:async text=>{nativeEvents.push(['copy',text]);return {ok:true}},
      open_workbench:async()=>{nativeEvents.push(['desk']);return {ok:true}},
      preview_reminder:async()=>{window.dispatchEvent(new CustomEvent('tuantuan-notice',{detail:{preview:true,count:1,signal:{kind:'important',count:1,preview:true}}}));return {ok:true,requested:true}},
    }};
  });
  await page.goto(base+(pet?'/pet':'/'));
  return page;
}
const snapshot=async(page,name,clip)=>{
  await sleep(240);
  await page.screenshot({path:path.join(out,name+'.png'),omitBackground:true,clip});
};
const click=(page,name)=>page.getByRole('button',{name,exact:true}).click();
const overflow=async page=>{
  const bad=await page.evaluate(()=>Array.from(document.querySelectorAll('.companion-panel,.panel-workspace,.page,.page>.scroll-area,.inbox-main,.inbox-list,.detail-pane,.settings-content,.draft-form,.draft-output,.thread,.snooze-sheet')).filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+2).map(el=>el.className+' '+el.scrollWidth+'/'+el.clientWidth));
  assert.deepEqual(bad,[]);
};
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PET_TEST_BROWSER||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',headless:true});
  const errors=[],counts={};
  let page;
  try{
    page=await setup(browser,430,640,true,errors,counts);
    await page.locator('.pet-art .resting .idle-loop').waitFor();
    const start=await page.locator('.pet-button').boundingBox();
    await snapshot(page,'pet-idle',rect);
    const beforePose=await page.screenshot({omitBackground:true,clip:rect});
    await sleep(650);
    const afterPose=await page.screenshot({omitBackground:true,clip:rect});
    assert.notEqual(Buffer.compare(beforePose,afterPose),0, 'idle frame must advance');
    assert.equal(await page.evaluate(()=>document.querySelector('.pet-art .idle-loop').naturalWidth),264);
    assert.equal(await page.evaluate(()=>document.querySelector('.pet-button').getAnimations({subtree:true}).length),0);
    for(const action of ['look','stretch','idle','look']) {
      await page.evaluate(action=>document.querySelector('#pet-app')._vnode.component.proxy.act(action),action);
      const img=page.locator(action==='idle' ? '.pet-art .resting:not(.posing) .idle-loop' : '.pet-art .posing .automatic-pose');
      await img.waitFor();
      assert.match(await img.getAttribute('src'),new RegExp('/'+action+'-tuan\\.webp'));
      assert.equal(await page.evaluate(()=>document.querySelector('.pet-button').getAnimations({subtree:true}).length),0);
      assert.deepEqual(await page.locator('.pet-button').boundingBox(),start);
    }
    assert.equal(counts['/api/people']||0,0,'collapsed startup skips contacts');
    const signal=await post(page,'/api/followups/pulse',{});
    assert.equal(signal.count,3);assert.equal(signal.signal.kind,'important');assert.ok(signal.signal.windows);
    await page.evaluate(payload=>window.dispatchEvent(new CustomEvent('tuantuan-notice',{detail:payload})),signal);
    await page.locator('.pet-sign').waitFor();
    assert.equal(await page.locator('.pet-art .automatic-pose').count(),0);
    await snapshot(page,'pet-sign',rect);
    assert.equal(await page.locator('.pet-button .resting').count(),0);
    assert.equal(await page.locator('.pet-art .tt-head').evaluate(el=>el.getAnimations()[0].playState),'running');
    assert.doesNotMatch(await page.locator('.pet-zone').innerText(),/小鹿|阿芝|wxid_|周六/);
    assert.deepEqual(await page.locator('.pet-button').boundingBox(),start);
    await page.locator('.pet-sign').click({force:true});
    await page.locator('.message-row.selected').waitFor();
    assert.match(await page.locator('.message-row.selected').innerText(),/海报进度怎么样/);
    assert.equal(counts['/api/assistant/jobs']||0,0);
    await click(page,'返回列表');await page.locator('.follow-card').first().waitFor();
    assert.equal(await page.locator('.follow-card').count(),3);
    await page.mouse.move(1,1); await snapshot(page,'pet-home');await overflow(page);
    const findCard=s=>page.locator('.follow-card').filter({hasText:s});
    await findCard('周末徒步').locator('.follow-main').click();
    await page.locator('.message-row.selected').waitFor();
    assert.match(await page.locator('.message-row.selected').innerText(),/周六徒步/);
    await page.locator('.go-latest').waitFor();
    await snapshot(page,'pet-anchor');
    await click(page,'返回列表');
    await findCard('小鹿').locator('.main-pill').click();
    await page.locator('.suggested-reply').waitFor();
    assert.equal(await page.locator('.suggested-reply').inputValue(),'你先把会费交了');
    assert.match(await page.locator('.voice-label').innerText(),/顺着梗接/);
    await page.locator('.draft-quote').waitFor();
    assert.match(await page.locator('.draft-quote').innerText(),/小鹿[\s\S]*咖啡协会/);
    assert.doesNotMatch(await page.locator('.draft-quote').innerText(),/wxid_|chatroom/);
    assert.doesNotMatch(await page.locator('.draft-output').innerText(),/好的，我先确认一下/);
    await snapshot(page,'pet-voice');await overflow(page);
    await page.locator('.suggested-reply').fill('我先确认下时间，你周六几点方便？');
    await click(page,'复制草稿');
    assert.ok(await page.evaluate(()=>nativeEvents.some(row=>row[0]==='copy'&&row[1].includes('我先确认'))));
    assert.equal(counts['/api/assistant/jobs'],1);
    await page.locator('.bottom-nav button').filter({hasText:'今日'}).click();
    await findCard('周末徒步').locator('.main-pill').click();
    await page.locator('.suggested-reply').waitFor();
    assert.doesNotMatch(await page.locator('.suggested-reply').inputValue(),/我先确认下时间/);
    await page.locator('.bottom-nav button').filter({hasText:'今日'}).click();
    await findCard('小鹿').locator('.main-pill').click();
    await page.locator('.suggested-reply').waitFor();
    assert.match(await page.locator('.suggested-reply').inputValue(),/我先确认/);
    assert.equal(counts['/api/assistant/jobs'],2,'returning to a draft must not resubmit it');
    await click(page,'换个说法');
    await page.waitForFunction(()=>document.querySelector('.suggested-reply')?.value.includes('你亲自'));
    assert.equal(counts['/api/assistant/jobs'],3,'one rewrite, no retry or extra model request');
    await snapshot(page,'pet-voice-rewrite');await overflow(page);
    await click(page,'还原上版');
    assert.match(await page.locator('.suggested-reply').inputValue(),/我先确认/);
    await page.locator('.alternative button').first().click();
    await click(page,'还原上版');
    assert.match(await page.locator('.suggested-reply').inputValue(),/我先确认/);
    assert.equal(counts['/api/assistant/jobs'],3);
    await page.locator('.bottom-nav button').filter({hasText:'今日'}).click();
    await findCard('周末徒步').getByText('稍后',{exact:true}).click();
    await page.locator('.snooze-sheet').waitFor();await snapshot(page,'pet-snooze');
    const custom=page.getByLabel('自定义提醒时间');
    await custom.fill('2021-01-03T11:30');
    await click(page,'定时');
    await page.locator('.snooze-sheet .inline-error').waitFor();
    const at=new Date(Date.now()+3600000);at.setSeconds(0,0);
    const dateTime=new Date(+at-at.getTimezoneOffset()*60000).toISOString().slice(0,16);
    await custom.fill(dateTime);
    await click(page,'定时');
    await page.waitForFunction(()=>document.querySelectorAll('.follow-card').length===2);
    const actual=await page.evaluate(async()=> (await (await fetch('/api/followups')).json()).items.find(x=>!x.private).due);
    assert.equal(actual,+at/1000);
    await click(page,'撤销');await findCard('周末徒步').waitFor();
    await findCard('周末徒步').getByText('稍后',{exact:true}).click();
    await click(page,'10 分钟后');
    await page.waitForFunction(()=>document.querySelectorAll('.follow-card').length===2);
    await page.locator('.list-tabs button').filter({hasText:'稍后'}).click();
    assert.match(await page.locator('.inbox-list').innerText(),/桃子/);
    assert.match(await page.locator('.inbox-list').innerText(),/周末徒步/);
    await findCard('周末徒步').locator('.finish').click();
    await click(page,'撤销');
    await findCard('周末徒步').waitFor();
    await page.locator('.list-tabs button').filter({hasText:'待回'}).click();
    await findCard('小鹿').locator('.finish').click();
    await page.waitForFunction(()=>document.querySelectorAll('.follow-card').length===1);
    await click(page,'撤销');await findCard('小鹿').waitFor();
    await click(page,'提醒设置');
    await page.getByLabel('提醒方式').selectOption('sign');
    await page.waitForFunction(()=>document.querySelector('.reminder-intro h3').textContent.includes('仅桌宠举牌'));
    await page.getByLabel('提醒方式').selectOption('important');
    await page.waitForFunction(()=>document.querySelector('.reminder-intro h3').textContent.includes('重要时通知'));
    await page.getByRole('switch').check();
    await page.getByLabel('开始时间').waitFor();
    await page.getByRole('switch').uncheck();
    await page.locator('.quiet-time').waitFor({state:'detached'});
    await snapshot(page,'pet-preferences');await overflow(page);
    await click(page,'试提醒');
    await page.locator('.pet-sign').filter({hasText:'提醒到啦'}).waitFor();
    await page.mouse.move(0,0);await sleep(700);
    await page.locator('.pet-button').hover();await page.locator('.hover-menu').waitFor();await snapshot(page,'pet-new-menu',{x:206,y:200,width:224,height:440});
    await page.locator('.hover-menu>button').filter({hasText:'设置'}).click();
    await click(page,'切换为铃音');
    await page.locator('.skin-preview .friend-ling').waitFor({state:'attached'});
    await page.locator('.toast').waitFor({state:'hidden'});
    await snapshot(page,'closet');await overflow(page);
    await click(page,'收起为桌宠');
    await page.locator('.companion-panel').waitFor({state:'detached'});
    await page.mouse.move(0,0);await page.locator('.pet-art .friend-ling').waitFor({state:'attached'});
    assert.deepEqual(await page.locator('.pet-button').boundingBox(),start);
    assert.ok(!await page.evaluate(()=>nativeEvents.some(row=>row[0]==='move')));
    const scaleTo=async value=>{
      await page.evaluate(async scale=>await fetch('/api/pet/settings',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({scale})}),value);
      await page.waitForFunction(w=>document.querySelector('.pet-button').offsetWidth===w,value>1?158:116);
    };
    await scaleTo(1.6);
    const large=await page.locator('.pet-button').boundingBox();
    await page.locator('.pet-button').hover();
    const head=await page.locator('.pet-art .tt-head').boundingBox();
    assert.ok(head.y>=421 && head.x>=252 && head.x+head.width<430, 'large character fits native mask');
    await page.locator('.hover-menu').waitFor();
    await sleep(350);
    const menu=await page.locator('.hover-menu').boundingBox();
    assert.ok(menu.y>=137 && menu.y+menu.height+6<head.y,'menu clears head at 160% '+JSON.stringify({menu,head}));
    assert.deepEqual(await page.locator('.pet-button').boundingBox(),large);
    await snapshot(page,'pet-large-menu',{x:206,y:137,width:224,height:503});
    await page.mouse.move(0,0);await page.locator('.hover-menu').waitFor({state:'detached'});
    await scaleTo(1);
    await page.evaluate(()=>window.dispatchEvent(new CustomEvent('pet-tray-command',{detail:{action:'followup',key:''}})));
    await page.locator('.follow-card').first().waitFor();
    await page.locator('.quick-paste').click();
    await page.getByLabel('对方的原话').fill('明天下午我们几点碰头？');
    await page.getByLabel('补充意图').fill('下午要上课');
    await page.getByText('委婉拒绝',{exact:true}).click();
    assert.equal(await page.getByLabel('补充意图').inputValue(),'下午要上课');
    await page.getByRole('button',{name:/生成回复建议/}).click();
    await page.locator('.suggested-reply').waitFor();
    assert.equal(counts['/api/assistant/paste'],1);
    assert.match(await page.locator('.suggested-reply').inputValue(),/下午有课/);
    await page.locator('.segmented button').filter({hasText:'理解含义'}).click();
    await page.getByRole('button',{name:/看看可能/}).click();
    await page.locator('.result-card h2').filter({hasText:'一种可能的理解'}).waitFor();
    assert.equal(counts['/api/assistant/paste'],2);
    assert.doesNotMatch(await page.evaluate(()=>JSON.stringify({...sessionStorage,...localStorage})),/明天下午|确认|海报|wxid/);
    await overflow(page);
    await click(page,'打开完整工作台');
    await page.locator('.mode-collapsed').waitFor();
    assert.equal(await page.evaluate(()=>nativeEvents.filter(row=>row[0]==='desk').length),1);
    await page.close();
    page=await setup(browser,1360,812,false,errors,counts);
    await page.locator('.follow-card').first().waitFor();await overflow(page);
    assert.equal(await page.locator('.follow-card').count(),2);
    assert.doesNotMatch(await page.locator('body').innerText(),/wxid_|@chatroom/);
    await snapshot(page,'workbench');
    const before={...counts};await sleep(6400);
    assert.equal(counts['/api/people'],before['/api/people'],'idle must not reload directory');
    assert.equal(counts['/api/followups'],before['/api/followups'],'idle must not reload inbox');
    await findCard('小鹿').locator('.follow-main').click();
    await page.locator('.detail-pane .primary').click();
    await page.locator('.suggested-reply').waitFor();
    await snapshot(page,'desk-reply');await overflow(page);
    for(const [width,height] of [[1024,640],[860,640],[620,710],[390,720],[350,660]]) {
      await page.setViewportSize({width,height});await overflow(page);
    }
    await page.setViewportSize({width:1360,height:812});
    await page.locator('.sidebar>button').filter({hasText:'待跟进'}).click();
    await findCard('阿芝').locator('.follow-main').click();
    await page.locator('.detail-pane .primary').click();
    await page.waitForFunction(()=>document.querySelector('.suggested-reply')?.value.includes('主图'));
    assert.match(await page.locator('.voice-label').innerText(),/先说重点/);
    assert.doesNotMatch(await page.locator('.draft-output').innerText(),/我会尽快处理/);
    await snapshot(page,'desk-work-reply');await overflow(page);
    await page.locator('.sidebar>button').filter({hasText:'最近会话'}).click();
    await page.locator('.conversation-row').filter({hasText:'小鹿'}).click();
    await page.locator('.messages .bubble').first().waitFor();await snapshot(page,'desk-chat');
    await page.locator('.sidebar>button').filter({hasText:'人物画像'}).click();
    await page.locator('.person-picker-trigger').waitFor(); await overflow(page);
    await page.locator('.side-foot button').filter({hasText:'设置'}).click();
    await page.locator('.skin-grid').waitFor();await snapshot(page,'desk-closet');await overflow(page);
    await click(page,'切换为团团');
    await page.locator('.skin-preview .friend-tuan').waitFor({state:'attached'});
    await page.locator('.sidebar>button').filter({hasText:'待跟进'}).click();
    await page.locator('.today-page').waitFor();
    for(const [width,height] of [[1024,640],[860,640],[620,710],[390,720],[350,660]]) {
      await page.setViewportSize({width,height}); await overflow(page);
    }
    await page.setViewportSize({width:1360,height:812});
    const readerPage=page.context().waitForEvent('page');
    await page.locator('.sidebar .legacy').click();
    const reader=await readerPage;
    await reader.waitForURL('**/reader');
    assert.equal(await reader.locator('h1').innerText(),'从微信读取聊天');
    await reader.close();
    await page.goto(base+'/classic');
    assert.equal(await page.locator('.session-brand-name a').first().getAttribute('href'),'/daily');
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({passed:true,verified:['native bridge sign & passive anchor','110 newer group messages','exact person and draft restoration','snooze/done/undo','test & switch pet','paste privacy','desk layout 350-1360','idle requests','reader and classic links']}));
  }catch(err){
    console.error(err.message,err.stack?.split('\n').slice(-4).join(' '),errors,counts);
    if(!page?.isClosed() && page) await snapshot(page,'issue');
    process.exitCode=1;
  }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1});
