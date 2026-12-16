'use strict';
const fs = require('node:fs'), path=require('node:path'), assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_CORE || '../output/frontend-validation/node_modules/playwright-core');
if(!/^\d{2,5}$/.test(process.argv[2]||'') || process.argv[2]==='8765') throw Error('Use the isolated fixture');
const base='http://127.0.0.1:'+process.argv[2];
const out=path.resolve(__dirname,'../output/companions');
fs.mkdirSync(out,{recursive:true});
(async()=>{
 const errors=[];
 const browser=await chromium.launch({executablePath:process.env.PET_TEST_BROWSER||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',headless:true});
 try {
  const page=await browser.newPage({viewport:{width:1280,height:805},deviceScaleFactor:1});
  page.on('pageerror',e=>{errors.push(e.message);console.error(e.message)});
  page.on('response',r=>{if(r.status()>=400) errors.push(new URL(r.url()).pathname+' '+r.status())});
  page.on('request',r=>{if(![base,'null'].includes(new URL(r.url()).origin)) errors.push('external request')});
  page.setDefaultTimeout(9800);
  await page.addInitScript(()=>{
    let item=false;
    window.pywebview={api:{
        get_login_start:async()=>({enabled:item,current:item,available:true}),
        set_login_start:async enabled=>({enabled:item=enabled,available:true,current:enabled}),
        choose_history_folder:async()=>({cancelled:true}),
        export_history:async()=>({cancelled:true}),
        set_pet_mode:async mode=>({mode,ok:true}),
        get_pet_settings:async()=> (await fetch('/api/pet/settings')).json(),
        save_pet_settings:async body=>(await fetch('/api/pet/settings',{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json(),
    }};
  });
  const btn=name=>page.getByRole('button',{name,exact:true});
  const snap=async name=>{
    await page.waitForTimeout(250);
    const bad=await page.evaluate(()=>Array.from(document.querySelectorAll('.companion-panel,.panel-workspace,.page,.archive-results,.archive-top,.archive-thread,.archive-voice,.archive-bar,.archive-filters,.archive-rooms,.history-banner,.settings-content')).filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+2).map(el=>el.className+' '+el.scrollWidth+'/'+el.clientWidth));
    assert.deepEqual(bad,[]);
    await page.screenshot({path:path.join(out,'history-'+name+'.png'),omitBackground:true});
  };
  await page.goto(base+'/');
  await page.locator('.history-banner').waitFor();
  await btn('导入聊天记录').waitFor();
  assert.equal(await page.locator('.sync-tip').count(),0);
  assert.equal(await page.getByText('暂时无法确认待回').count(),0);
  await snap('first');
  await page.locator('.history-banner').click();
  await btn('选择聊天文件').waitFor();
  await page.locator('.archive-page input[type=file]').setInputFiles(process.argv[3]);
  await page.locator('.archive-count').filter({hasText:'600 条'}).waitFor({timeout:8000}).catch(async e=>{
    console.error(errors,await page.locator('.archive-page').innerText().catch(()=>''),await page.evaluate(async()=>await (await fetch('/api/history/status')).json()));
    throw e;
  });
  assert.equal(await page.locator('.archive-row').count(),40);
  await page.getByRole('searchbox').fill('去看展');
  await btn('搜索').click();
  await page.locator('mark').first().waitFor();
  await snap('results');
  await btn('更早的记录').click();
  await page.locator('.archive-row').nth(79).waitFor();
  await page.locator('.archive-row').nth(68).click();
  await page.locator('.archive-thread [aria-current]').waitFor();
  await snap('thread');
  await btn('返回').click();
  await page.locator('.archive-filters .secondary').click();
  await page.getByLabel('搜索会话名称').fill('阿芝');
  await page.locator('.archive-rooms button').filter({hasText:'阿芝'}).first().click();
  await page.locator('.archive-filters').filter({hasText:'阿芝'}).waitFor();
  await page.waitForTimeout(280);
  assert((await page.locator('.archive-row strong').allTextContents()).every(t=>t==='阿芝'));
  await page.getByLabel('开始日期').fill('2020-02-02');
  await page.getByLabel('结束日期').fill('2020-02-03');
  await page.getByText('没找到匹配的消息').waitFor();
  await btn('清空').click();
  await page.locator('.archive-row').first().waitFor();
  await btn('我的表达').click();
  await btn('谈工作').click();
  await page.locator('.voice-values').waitFor();
  await snap('voice');
  await page.setViewportSize({width:350,height:670});
  await snap('smallvoice');
  await btn('聊天记录').click();
  await snap('smallresults');
  await page.setViewportSize({width:1280,height:805});
  await page.locator('.side-foot button').filter({hasText:'设置'}).click();
  await btn('同步').click();
  await page.getByRole('switch',{name:'登录时启动团团'}).click();
  assert(await page.getByRole('switch',{name:'登录时启动团团'}).isChecked());
  await btn('选择导入文件夹').click();
  await page.getByText('迁移到另一台电脑').click();
  await btn('导出团团历史包').click();
  await snap('settings');
  await page.setViewportSize({width:430,height:640});
  await page.goto(base+'/pet');
  await page.locator('.pet-hit,.pet-button,.pet-anchor button,.pet-main').first().waitFor({timeout:1000}).catch(()=>{});
  await page.waitForFunction(()=>document.querySelector('#pet-app')?.__vue_app__?._instance?.proxy?.showHistory || document.querySelector('#pet-app')?.__vue_app__?._container?._vnode?.component?.proxy?.showHistory);
  await page.evaluate(()=>document.querySelector('#pet-app').__vue_app__._container._vnode.component.proxy.openTab('recent'));
  await btn('全部历史').click();
  await page.locator('.archive-row').first().waitFor();
  await snap('pet');
  await btn('我的表达').click();
  await snap('petvoice');
  assert.deepEqual(errors,[]);
  console.log('PASS synthetic import, pagination, rooms, context, dates, own voice, login control, 350/430/1280px');
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
