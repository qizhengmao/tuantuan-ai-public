const {test}=require("node:test");
const assert=require("node:assert/strict");
const api=require("../web/reader-core.js");
const opts={date:"2024-02-28",now:new Date(2024,1,29,18,5),mine:"小鹿"};
test("local dates and valid 24-hour clocks",()=>{
  assert.equal(api.stamp("昨天 下午2：08",opts.date,opts.now),"2024-02-28T14:08:00");
  assert.equal(api.stamp("2022年1月3日 上午12:00"),"2022-01-03T00:00:00");
  assert.equal(api.stamp("2月29日 09:08",opts.date),"2024-02-29T09:08:00");
  assert.equal(api.stamp("2026-02-29 10:20"),"");
  assert.equal(api.stamp("24:01",opts.date),"");
  assert.equal(api.stamp("06:99",opts.date),"");
});
test("paste headers, emoji, line breaks and URLs",()=>{
  const rows=api.pasted("以下是小河和小鹿的聊天记录：\r\n小河 2024-02-26 16:30:21\r\n看一下\r\nhttps://example.invalid/\r\n\r\n小鹿 2024-02-26 16:31\r\n可以 🧋",opts);
  assert.equal(rows.length,2);
  assert.equal(rows[0].text,"看一下\nhttps://example.invalid/");
  assert.equal(rows[0].time,"2024-02-26T16:30:21");
  assert.equal(rows[1].text,"可以 🧋");
  assert.equal(rows[1].mine,true);
  assert.equal(rows[1].inferred,false);
});
test("separate dates, missing dates and plain text never guess mine",()=>{
  const rows=api.pasted("2024年1月3日\n小河：09:03\n早\n我：早啊",opts);
  assert.equal(rows.length,2);
  assert.equal(rows[0].time,"2024-01-03T09:03:00");
  assert.equal(rows[0].inferred,true);
  assert.equal(rows[1].mine,true);
  const plain=api.pasted("我去问问",opts)[0];
  assert.equal(plain.mine,null);assert.equal(plain.time,'');
  assert.equal(api.pasted("我：今天来吗\n小河：我会来",opts).length,2);
});
test("accessible list text stays separated",()=>{
  const rows=api.fromAccessible(["15:35","小河：我到啦","我：我也到了","抓紧！"],opts);
  assert.deepEqual(rows.map(r=>r.mine),[false,true,null]);
  assert.equal(rows[2].time,"2024-02-28T15:35:00");
});
test("overlap direction and same short text do not cause silent loss",()=>{
  const a={text:"来了",mine:false,time:"2024-03-01T08:00:00"};
  const b={text:"我现在出发",mine:true,time:"2024-03-01T08:01:00"};
  const c={text:"ok",mine:false,time:"2024-03-01T08:02:00"};
  assert.ok(api.merge([a],[a]).unlinked);
  assert.ok(api.merge([b],[{...b,sender:"小河",mine:false}]).unlinked);
  assert.ok(api.merge([b],[{...b,time:c.time}]).unlinked);
  const repeat=api.merge([a,b],[a,b,c],"newer");
  assert.equal(repeat.overlap,2);
  assert.deepEqual(repeat.rows.map(r=>r.text),[a.text,b.text,c.text]);
  assert.deepEqual(api.merge([b,c],[a,b],"older").rows.map(r=>r.text),[a.text,b.text,c.text]);
});
