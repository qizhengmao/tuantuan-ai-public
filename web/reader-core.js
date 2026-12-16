/* Parse clipboard text and accessible list items. No clipboard or filesystem access. */
(function(root) {
  'use strict';
  const pad = n => String(n).padStart(2, '0');
  const dateOf = d => [d.getFullYear(), pad(d.getMonth()+1), pad(d.getDate())].join('-');
  const dateToken='(?:今天|昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天]|(?:\\d{4}[-年/.])?\\d{1,2}[-月/.]\\d{1,2}日?)';
  const timeToken='(?:'+dateToken+'\\s*)?(?:上午|下午|晚上|早上|中午|凌晨)?\\s*\\d{1,2}[:：]\\d{2}(?:[:：]\\d{2})?';
  const absolute = new RegExp('^('+timeToken+')$');
  const named = new RegExp('^(.{1,100}?)\\s+[\\[(【]?('+timeToken+')[\\])】]?(?:[：:]?\\s+(.*))?$');
  const leading = new RegExp('^[\\[(【]?('+timeToken+')[\\])】]?\\s+([^:：\\n]{1,100})[:：]\\s*(.*)$');
  const whoBody=/^([^:：\n]{1,64})[:：]\s*(.*)$/;
  const clean = text => String(text || '').trim().normalize('NFKC').replace(/\s+/gu,'');
  function dayKey(text, reference, now=new Date()) {
    if (!text) return reference || '';
    if (['昨天','前天','今天'].includes(text) || /^(?:周|星期)/.test(text)) {
      const out = new Date(now);
      const day = '日一二三四五六'.indexOf(text.slice(-1).replace('天','日'));
      const ago = ({今天:0,昨天:1,前天:2})[text] ?? ((now.getDay()-day+7)%7);
      out.setDate(out.getDate()-ago);
      return dateOf(out);
    }
    const bits=text.replace(/日$/,'').split(/[.年月/-]/).map(Number);
    if (bits.length===2) {
      if(!reference) return '';
      bits.unshift(Number(reference.slice(0,4)));
    }
    const d=new Date(bits[0],bits[1]-1,bits[2]);
    return d.getFullYear()===bits[0] && d.getMonth()+1===bits[1] && d.getDate()===bits[2] ? dateOf(d) : '';
  }
  function stamp(text, reference, now) {
    text=String(text||'').trim().replaceAll('：',':').replace(/\s+/g,'');
    const m=text.match(new RegExp('^('+dateToken+')?(上午|下午|晚上|早上|中午|凌晨)?(\\d{1,2}):(\\d{2})(?::(\\d{2}))?$'));
    if(!m) return '';
    const day=dayKey(m[1],reference,now);
    let hour=Number(m[3]);
    if(!day || hour>23 || Number(m[4])>59 || Number(m[5]||0)>59) return '';
    if (['下午','晚上'].includes(m[2]) && hour<12) hour+=12;
    if (m[2]==='中午' && hour<8) hour+=12;
    if (['上午','凌晨'].includes(m[2]) && hour===12) hour=0;
    return day+'T'+pad(hour)+':'+m[4]+':'+(m[5]||'00');
  }
  function pasted(text,{date='',mine='',fallback='',now}={}) {
    const rows=[];
    let current=null, when='', day=date, approximate=false;
    const emit=()=>{
      if(!current) return;
      current.text=current.text.trim();
      if(current.text) rows.push(current);
      current=null;
    };
    const assignTime=t=>{
      when=stamp(t,day,now);
      approximate=!/^\d{4}[-年/.]/.test(t.trim());
      if(when) day=when.slice(0,10);
    };
    const start=(author,body='')=>{
      emit();
      const me=author==='我' || (!!mine && author===mine);
      current={sender:author,text:body,mine:author ? me : null, time:when||fallback,
        inferred:!when||approximate, uncertain:!author};
    };
    for(const raw of String(text||'').replace(/^\uFEFF/,'').replace(/\r\n?/g,'\n').split('\n')){
      const line=raw.trim();
      if(!line) { if(current?.text) current.text+='\n'; continue; }
      if(/^(?:以下是.*(?:的聊天记录|的聊天内容)|(?:微信)?聊天记录(?:如下)?|[-—=]{4,}|[-— ]*以下为新消息[-— ]*)[：:]?$/.test(line)) continue;
      if(absolute.test(line)) {
        if(current && !current.text && current.sender){
          assignTime(line);current.time=when||fallback;current.inferred=approximate||!when;continue;
        }
        emit();assignTime(line);continue;
      }
      if(new RegExp('^'+dateToken+'$').test(line)) {emit();day=dayKey(line,day,now);when='';continue;}
      let m=leading.exec(line);
      if (m) {assignTime(m[1]);start(m[2].trim(),m[3]); continue;}
      m=named.exec(line);
      if(m && !m[1].includes('：') && !m[1].includes(':')) {
        assignTime(m[2]);start(m[1].trim(),m[3]); continue;
      }
      m=whoBody.exec(line);
      if(m && !/^(https?|ftp|mailto)$/i.test(m[1]) && !/^\d+$/.test(m[1]) &&
          (!current || current.text || ['我',mine].includes(m[1]))) {
        const author=m[1].trim();
        if(absolute.test(m[2])) {assignTime(m[2]);start(author);continue;}
        start(author,m[2]); continue;
      }
      if(!current) start('');
      current.text+=(current.text?'\n':'')+raw.trimEnd();
    }
    emit();return rows;
  }
  function fromAccessible(items, opts={}) {
    const rows=[];
    let when='';
    for(const value of items){
      const text=String(value||'').trim();
      if(!text) continue;
      if(absolute.test(text)){when=stamp(text,opts.date,opts.now);continue;}
      const parsed=pasted(text,{...opts,fallback:when||opts.fallback});
      if(parsed.length) rows.push(...parsed);
    }
    return rows;
  }
  const same=(a,b)=>a.mine===b.mine && clean(a.text)===clean(b.text) &&
    (!a.sender||!b.sender||a.sender===b.sender) &&
    (!a.time||!b.time||a.time===b.time);
  function merge(prev,page,direction='older') {
    if (!prev.length || !page.length) return {rows:[...prev,...page],overlap:0,unlinked:false};
    const [first,second]=direction==='older'?[page,prev]:[prev,page];
    const limit=Math.min(first.length,second.length);
    let k=limit;
    outer:for(;k>0;k--){
      for(let j=0;j<k;j++) if(!same(first[first.length-k+j],second[j])) continue outer;
      break;
    }
    const uncertain=k===1 && (clean(second[0].text).length<5 || !second[0].time || second[0].mine===null);
    if(!k || uncertain) return {rows:prev,overlap:0,unlinked:true};
    const overlap=second.slice(0,k).map((r,j)=>{
      const other=first[first.length-k+j];
      const checked=direction==='older'?r:other;
      return {...checked, time:(!other.inferred&&other.time)||(!r.inferred&&r.time)||checked.time,
        inferred:!!(other.inferred&&r.inferred)};
    });
    return {rows:first.slice(0,-k).concat(overlap,second.slice(k)),overlap:k,unlinked:false};
  }
  function token() {
    const bytes=new Uint8Array(16);
    globalThis.crypto.getRandomValues(bytes);
    return Array.from(bytes,x=>x.toString(16).padStart(2,'0')).join('');
  }
  const lib={dayKey,dateOf,stamp,pasted,fromAccessible,merge,token};
  if(typeof module!=='undefined' && module.exports) module.exports=lib;
  else root.TuanReader=lib;
})(typeof window!=='undefined'?window:globalThis);
