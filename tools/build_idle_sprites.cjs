/* Cache the original SVG poses at build time. No external artwork, network, or AI. */
'use strict';
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_CORE || '../output/frontend-validation/node_modules/playwright-core');
const web=path.resolve(__dirname,'../web');
const read=file=>fs.readFileSync(path.join(web,file),'utf8');
// Animated WebP stores independent encoded frames as nested RIFF chunks.
// Each frame replaces all pixels, including the transparent background.
function animation(frames,width,height) {
  function u24(value){
    const b=Buffer.alloc(3); b.writeUIntLE(value,0,3); return b;
  }
  function chunk(tag,payload){
    const size=Buffer.alloc(4); size.writeUInt32LE(payload.length);
    return Buffer.concat([Buffer.from(tag),size,payload,Buffer.alloc(payload.length%2)]);
  }
  const dims=Buffer.concat([u24(width-1),u24(height-1)]);
  const chunks=[chunk('VP8X',Buffer.concat([Buffer.from([18,0,0,0]),dims])),chunk('ANIM',Buffer.alloc(6))];
  for(const frame of frames){
    if(!frame.startsWith('data:image/webp;')) throw Error('WebP encoder unavailable');
    const webp=Buffer.from(frame.split(',')[1],'base64');
    const body=[Buffer.alloc(6),dims,u24(50),Buffer.from([2])];
    for(let i=12;i<webp.length;){
      const type=webp.toString('ascii',i,i+4),n=webp.readUInt32LE(i+4);
      const end=i+8+n+(n%2);
      if(['ALPH','VP8 ','VP8L'].includes(type)) body.push(webp.subarray(i,end));
      i=end;
    }
    if(body.length===4)throw Error('Missing frame');
    chunks.push(chunk('ANMF',Buffer.concat(body)));
  }
  return chunk('RIFF',Buffer.concat([Buffer.from('WEBP'),...chunks]));
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.PET_TEST_BROWSER||'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe', headless:true});
  try {
    const page=await browser.newPage({viewport:{width:320,height:380}});
    await page.setContent(`<style>body{margin:0}#root{width:160px;height:184px}svg.svg-defs{position:absolute}${read('companions.css')}</style>
<div id="root"><friend-colors></friend-colors><little-friend :key="pose + ling" :action="pose" :alternate="ling" animated></little-friend></div>`);
    await page.addScriptTag({path:path.join(web,'vendor/vue.global.prod.js')});
    await page.addScriptTag({path:path.join(web,'companions.js')});
    await page.evaluate(()=>{ window.demo=Vue.createApp({components:TuanFriends,data:()=>({ling:false,pose:'idle'})}).mount('#root'); });
    for(const name of ['tuan','ling']) for (const [pose,count] of [['idle',name==='tuan'?75:90],['look',72],['stretch',68]]) {
      if(process.argv.includes('--gestures-only') && pose==='idle')continue;
      const data=await page.evaluate(async ({name,count,pose})=>{
        demo.ling=name==='ling';demo.pose=pose;await Vue.nextTick();
        const svg=document.querySelector('.little-friend');
        const motions=svg.getAnimations({subtree:true});
        for (const m of motions) m.pause();
        // An 8-unit margin around the viewBox leaves room for the sprout.
        const width=264,height=300,frames=[];
        const cache=document.createElement('canvas');
        cache.width=width;cache.height=height;
        const ctx=cache.getContext('2d');
        const defs=document.querySelector('.svg-defs defs');
        const required={idle:'tt-blink',look:'tt-peek',stretch:'tt-stretch'}[pose];
        if(!defs || !motions.some(m=>m.animationName===required)) throw Error('Missing '+required);
        for(let frame=0; frame<count; frame++){
          for(const m of motions){
            let progress=frame/count;
            if(m.animationName==='tt-blink'){
              // One quick blink per cycle, using the original eyelid curve.
              const local=frame-Math.floor(count*.43);
              m.currentTime=local>=-3 && local<=3 ? 1825+local*50 : 0;
            } else {
              const repetitions=m.animationName==='tt-swing'?2:1;
              m.currentTime=m.effect.getTiming().duration*progress*repetitions;
            }
          }
          const clone=svg.cloneNode(true);
          clone.setAttribute('viewBox','-8 -8 176 200');
          clone.setAttribute('width',width); clone.setAttribute('height',height);
          clone.removeAttribute('style');
          const from=[...svg.querySelectorAll('*')],to=[...clone.querySelectorAll('*')];
          for(let i=0;i<from.length;i++){
            const s=getComputedStyle(from[i]);
            if(s.display==='none')to[i].setAttribute('display','none');
            if(s.transform!=='none' && s.animationName!=='none'){
              const [ox,oy]=s.transformOrigin.split(' ').map(parseFloat);
              const pose=new DOMMatrix().translate(ox,oy).multiply(new DOMMatrix(s.transform)).translate(-ox,-oy);
              to[i].setAttribute('transform',pose.toString());
            }
          }
          clone.insertBefore(defs.cloneNode(true),clone.firstChild);
          const source=new XMLSerializer().serializeToString(clone);
          const url=URL.createObjectURL(new Blob([source],{type:'image/svg+xml'}));
          const image=new Image();image.src=url;await image.decode();
          ctx.clearRect(0,0,width,height);
          ctx.drawImage(image,0,0,width,height);
          frames.push(cache.toDataURL('image/webp',pose==='idle'?.94:.91));
          URL.revokeObjectURL(url);
        }
        return {frames,width,height};
      },{name,count,pose});
      const bytes=animation(data.frames,data.width,data.height);
      fs.writeFileSync(path.join(web,pose+'-'+name+'.webp'),bytes);
      console.log(pose,name,count,bytes.length);
    }
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1});
