/* Render the same animated components with no server, personal data or external fonts.
 * node tools/preview_companions.cjs [--video] */
const path = require('node:path');
const fs = require('node:fs');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const root = path.resolve(__dirname, '..');
const read = name => fs.readFileSync(path.join(root, 'web', name),'utf8');
const output = path.join(root, 'output', 'companions');
fs.mkdirSync(output, {recursive:true});
const doc = `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>团团和铃音 · 动作预览</title>
<style>${read('companions.css')}
*{box-sizing:border-box}html,body{margin:0;background:#f8faf6;color:#173e38;font:15px "Microsoft YaHei UI","Microsoft YaHei",sans-serif}
#app{max-width:964px;margin:0 auto;padding:24px 30px}header,main,nav,.labels{display:flex;align-items:center}header{margin-bottom:18px;gap:9px}
header svg{width:29px;height:29px}header strong{font-size:19px}header span{margin-left:auto;font-size:13px;color:#527269}
main{gap:18px}article{flex:1;position:relative;overflow:hidden;padding:30px 22px 22px;border:1px solid #cfe9df;border-radius:28px;background:linear-gradient(167deg,#ddf7e4,#f0f9ee 77%)}
article+article{background:linear-gradient(167deg,#d9eeef,#f1f8f6 77%);border-color:#d3e8e5}
article:before,article:after{content:"";position:absolute;inset:9% 16% 9%;background:radial-gradient(ellipse,#fff9ddaa,transparent 65%);pointer-events:none}
article:after{background:linear-gradient(#fff8,#fff4);border-radius:50%;top:66%;left:-24%;width:152%;height:84%}
.scene{position:relative;width:min(238px,72%);margin:0 auto;z-index:1;cursor:pointer}
.scene:after{content:"";height:6.5%;position:absolute;width:57%;background:radial-gradient(ellipse,#29665135,#2966510c 68%,transparent 72%);bottom:-1%;left:21%;z-index:-1}
.scene>svg{aspect-ratio:160/184;position:relative;z-index:1}
.scene>i,.scene>b{position:absolute;color:#68b984;top:22%;left:-8%;font-size:20px;font-style:normal}
.scene>b{top:68%;left:101%;font-size:17px;color:#edb962}
.sign{position:absolute;font-size:clamp(11px,2vw,18px);text-align:center;font-weight:650;left:5%;right:5%;bottom:14%;background:#fffef5;color:#176d50;border:3px solid #2d7b65;padding:7px 2px;border-radius:12px;z-index:2;box-shadow:0 4px #13584625}
.sign:before,.sign:after{content:"";position:absolute;bottom:4px;width:14px;height:17px;border-radius:55%;background:#ffe9ca;border:2px solid #7d5341;left:-8px}
.sign:after{left:auto;right:-8px}
.labels{position:relative;z-index:3;justify-content:center;gap:11px;margin-top:21px}.labels strong{font-size:24px}.labels span{color:#476e61;background:#fff9;border:1px solid #cfe9df;border-radius:22px;padding:5px 12px;font-size:13px}
nav{margin-top:20px;gap:5px;background:#e8f1eb;border-radius:17px;padding:5px;flex-wrap:wrap}
button{font:inherit;background:none;flex:1;border:0;white-space:nowrap;border-radius:13px;cursor:pointer;color:#30574a;padding:10px 12px}button:hover{background:#ffffffaa}button.on{background:#217c60;color:white}
@media(max-width:600px){#app{padding:16px 12px}main{gap:10px}article{padding:28px 7px 14px;border-radius:18px}.labels{flex-direction:column;gap:6px}.labels strong{font-size:19px}.labels span{font-size:11px;padding:4px 8px}button{font-size:13px}}
</style></head><body><div id="app">
<friend-colors style="position:absolute"></friend-colors>
<header><svg viewBox="0 0 32 32"><rect fill="#238267" width="32" height="32" rx="10"/><path fill="#fff" d="M7 22a5 5 0 010-10q2-7 10-4 5-2 7 5a5 5 0 011 10H8Z"/><path d="M12 15v2m8-2v2" stroke="#238267" stroke-width="2.5" stroke-linecap="round"/></svg><strong>团团的衣橱</strong><span>点小人试试互动</span></header>
<main><article v-for="(person,i) in names" :key="i"><div class="scene" @click="choose('pat')">
<i>✦</i><b>✦</b><little-friend :key="serial" :alternate="!!i" animated :action="action"></little-friend>
<div class="sign" v-if="action==='sign'">有 2 条可能要回</div></div>
<div class="labels"><strong>{{person[0]}}</strong><span>{{person[1]}}</span></div>
</article></main><nav><button v-for="(name,key) in actions" :class="{on:action===key}" @click="choose(key)">{{name}}</button></nav></div>
<script>${read('vendor/vue.global.prod.js').replace(/<\/script/gi,'<\\/script')}</script>
<script>${read('companions.js')}</script>
<script>let t; window.preview=Vue.createApp({
 components:TuanFriends,
 data:()=>({names:[['团团','薄荷云朵帽衫'],['铃音','青绿双马尾']],action:'idle',serial:0,actions:{idle:'待机',wave:'挥手',pat:'摸头',look:'张望',stretch:'伸懒腰',think:'思考',sign:'举牌',done:'开心'}}),
 methods:{choose(key,stay=false){clearTimeout(t);this.action=key;this.serial++;if(!stay&&key!=='idle')t=setTimeout(()=>this.choose('idle'),({stretch:3400,look:3600,think:5000,sign:5000})[key]||1680)}}
}).mount('#app');</script></body></html>`;
const html = path.join(output,'团团和铃音.html');
fs.writeFileSync(html,doc);
if (process.argv.includes('--html-only')) process.exit();
const { chromium } = require(process.env.PLAYWRIGHT_CORE || path.join(root,'output/frontend-validation/node_modules/playwright-core'));
(async()=>{
  const browser = await chromium.launch({executablePath:process.env.PET_TEST_BROWSER || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', headless:true});
  try {
    const page = await browser.newPage({viewport:{width:936,height:554},deviceScaleFactor:1});
    page.on('pageerror',e=>console.error(e.message));
    await page.goto(require('node:url').pathToFileURL(html).href);
    await page.locator('.scene .tt-head').first().waitFor({timeout:3000});
    const set = async (key,ms=0,reset=false)=>page.evaluate(async ({key,ms,reset})=>{
      if(reset){preview.choose(key,true);await Vue.nextTick()}
      for (const anim of document.getAnimations()) { anim.pause();anim.currentTime=ms; }
    }, {key,ms,reset});
    for (const [key,ms] of [['idle',450],['wave',335],['sign',280],['pat',420],['think',1500],['stretch',1150]]) {
      await set(key,ms,true);
      await page.screenshot({path:path.join(output,key+'.png')});
    }
    if(process.argv.includes('--video')){
      const ff = spawn(process.env.FFMPEG || path.join(root,'tools/WeChatMsg_fix-main/exporter/resources/ffmpeg.exe'),
       ['-loglevel','error','-y','-f','image2pipe','-vcodec','png','-framerate','24','-i','-','-c:v','libx264','-preset','fast','-pix_fmt','yuv420p','-crf','17','-movflags','+faststart',path.join(output,'团团和铃音.mp4')],
       { windowsHide:true, stdio:['pipe','ignore','inherit'] });
      const end=once(ff,'exit');
      for(const [key,n] of [['idle',58],['wave',40],['pat',36],['look',86],['stretch',82],['think',54],['sign',68],['done',40],['idle',23]]){
        for(let i=0;i<n;i++){
          await set(key,i*1000/24,!i);
          if(!ff.stdin.write(await page.screenshot())) await once(ff.stdin,'drain');
        }
      }
      ff.stdin.end();
      if((await end)[0]!==0) throw new Error('Video encoding failed');
    }
    console.log(output);
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
