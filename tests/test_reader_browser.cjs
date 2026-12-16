// Disposable loopback-only UI. The test driver controls just the OS picker and prompt.
const { chromium } = require(process.env.PLAYWRIGHT_CORE || '../output/frontend-validation/node_modules/playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const readline = require('node:readline');
if (!/^\d{4,5}$/.test(process.argv[2]||'') || ['8765','8766'].includes(process.argv[2])) throw Error('isolated fixture required');
const base='http://127.0.0.1:'+process.argv[2];
const out=path.resolve(__dirname,'../output');
const input=readline.createInterface({input:process.stdin});
const replies=input[Symbol.asyncIterator]();
async function rpc(args){
  process.stdout.write('bridge '+JSON.stringify(args)+'\n');
  return JSON.parse((await replies.next()).value);
}
(async()=>{
  const errors=[];
  const browser=await chromium.launch({executablePath:process.env.PET_TEST_BROWSER||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1190,height:835},deviceScaleFactor:1});
    page.setDefaultTimeout(12500);
    page.on('pageerror',e=>{errors.push(e.message); console.error(e.message);});
    page.on('request',r=>{
      if(![base,'null'].includes(new URL(r.url()).origin)) errors.push('external request');
      const body=r.postData()||'';
      if(body.includes('.db')||body.includes('password')||body.includes('sqlcipher'))errors.push('sensitive request');
    });
    page.on('response',r=>{if(r.status()>=400)errors.push(new URL(r.url()).pathname+' '+r.status());});
    const $=id=>page.locator('#'+id);
    const snap=async (name,w,h=835)=>{
      await page.setViewportSize({width:w,height:h});
      await page.evaluate(()=>window.scrollTo(0,0));
      await page.waitForTimeout(150);
      const metrics=await page.evaluate(()=>Array.from(document.querySelectorAll('body,section,.workspace,div.entry,.row-controls,.head,.stats,.source-block,.bar')).filter(el=>el.clientWidth&&el.scrollWidth>el.clientWidth+2).map(el=>[el.tagName,el.className,el.clientWidth,el.scrollWidth]));
      assert.deepEqual(metrics,[]);
      await page.screenshot({path:path.join(out,'reader-'+name+'.png'),fullPage:true});
    };
    const status=async (id,t)=>$(id).filter({hasText:t}).waitFor({state:'attached'});
    const response=await page.goto(base+'/reader');
    assert.equal(response.headers()['x-frame-options'],'DENY');
    assert.match(response.headers()['content-security-policy'],/frame-ancestors 'none'/);
    await status('bulkStatus','已连接');
    assert.equal(await $('pickDb').isVisible(),false);
    assert.equal(await $('historyCount').textContent(),'0');
    await page.exposeFunction('nativeRpc',rpc);
    await page.evaluate(()=>{
      window.pywebview={api:{}};
      for(const method of ['current_messages','pick_databases','confirm_databases','discard_databases','database_progress','cancel_database_import']){
        window.pywebview.api[method]=(...args)=>window.nativeRpc([method,...args]);
      }
      window.dispatchEvent(new Event('pywebviewready'));
    });
    await snap('start',1190);
    await snap('narrow',350);
    await page.setViewportSize({width:1100,height:815});
    await $('pickDb').click();
    await page.locator('#reviewDb:visible,#bulkStatus.error').first().waitFor();
    assert.equal(await $('reviewDb').isVisible(),true,await $('bulkStatus').textContent());
    assert.equal(await $('importDb').isEnabled(),false);
    await status('dbTotal','640');
    await snap('preview',1100);
    await $('clearDb').click();
    await $('overview').waitFor();
    assert.equal(await $('historyCount').textContent(),'0');
    await $('pickDb').click();
    await page.locator('#reviewDb:visible,#bulkStatus.error').first().waitFor();
    assert.equal(await $('reviewDb').isVisible(),true,await $('bulkStatus').textContent());
    assert.equal(await $('remember').isChecked(),false);
    await $('own').check();
    await $('importDb').click();
    await status('bulkStatus','新增 640 条');
    await status('historyCount','640');
    await snap('result',1100);
    await $('pasteMode').click();
    await $('current').click();
    await status('total','待核对 2');
    assert.equal(await $('name').inputValue(),'小河');
    assert.equal(await $('save').isEnabled(),false);
    await $('reviewed').check();
    await page.getByLabel('第 2 条内容').fill('可以，十点见');
    assert.equal(await $('reviewed').isChecked(),false);
    await snap('text',1100);
    await snap('phone',390);
    await $('reviewed').check();
    await $('save').click();
    await status('status','已保存 2 条');
    await $('reuse').selectOption('');
    await $('sourceText').fill('小溪 2024-02-27 09:03\n<script>不执行</script>\n我 2024-02-27 09:04\n挺好');
    await $('parse').click();
    await status('total','待核对 2');
    assert.equal(await page.getByLabel('第 1 条内容').inputValue(),'<script>不执行</script>');
    await $('sourceText').fill('我 2024-02-27 10:10\n不同的一段');
    await $('parse').click();
    await $('mismatch').waitFor();
    assert.equal(await $('reviewed').isEnabled(),false);
    await $('discard').click();
    await $('reset').click();
    await page.locator('#discardDialog button[value=clear]').click();
    await $('bulkMode').click();
    await status('historyCount','642');
    await $('files').setInputFiles({name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from('time,sender,type,content,conversation,message_id,sender_id,conversation_id,is_sender,conversation_type\n2024-01-14 17:01:55,我,文本,好啊,小云,item1,owner,cloud,1,private\n')});
    await $('reviewFiles').waitFor();
    await $('ownFiles').check();
    await $('importFiles').click();
    await status('historyCount','643');
    assert.deepEqual(errors,[]);
    console.log('PASS empty library -> encrypted preview -> cancel -> 640 messages -> native text -> edit + save -> 643 records, 350/390/1100/1190 px, loopback only');
  } finally {await browser.close();input.close();process.stdin.unref();}
})().catch(err=>{console.error(err);input.close();process.stdin.unref();process.exitCode=1;});
