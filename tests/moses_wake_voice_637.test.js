const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'), vm=require('node:vm'), path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../static/moses_wake_voice.js'),'utf8');
const settle=()=>new Promise(resolve=>setImmediate(resolve));
function fixture({native=true,check=async()=>'available'}={}) {
  class El extends EventTarget {
    constructor(){super();this.children=[];this.attrs={};}
    append(...items){this.children.push(...items);}
    prepend(...items){this.children.unshift(...items);}
    setAttribute(k,v){this.attrs[k]=v;}
  }
  const opened=[],posted=[],timers=new Map();
  let counter=0, account='office',version='1',working=false;
  class Speech{
    constructor(){if(native)this.processLocally=false;}
    static available=check;
    start(){opened.push(this);}
    abort(){this.aborted=true;}
  }
  const window=new El(), document=new El();
  window.SpeechRecognition=Speech;window.speechSynthesis={};document.createElement=()=>new El();
  const host=new El(),dock=new El();
  vm.runInNewContext(source,{window,document,Date,Promise,setTimeout:f=>{timers.set(++counter,f);return counter;},clearTimeout:id=>timers.delete(id)});
  const handle=window.MosesWakeVoice.mount({host,dock,allowed:()=>true,scope:()=>account,context:()=>version,
    busy:()=>working,submit:async m=>{posted.push(m);}});
  const [toggle,hint]=host.children,[indicator]=dock.children;
  const feed=(...parts)=>{
    const rec=opened.at(-1);
    const results=parts.map(transcript=>({0:{transcript},isFinal:true}));
    rec.onresult?.({resultIndex:0,results});
    return rec;
  };
  return {opened,posted,toggle,hint,indicator,feed,handle,window,document,
    tick:()=>{const next=Array.from(timers.values());timers.clear();next.forEach(f=>f());},
    account:()=>{account='other';},change:()=>{version='2';},occupied:()=>{working=true;}};
}

test('off initially, locally wake, keep embedded send request, submit exactly at Moses send chat',async()=>{
  const f=fixture();assert.equal(f.opened.length,0);await f.toggle.onclick();
  assert.equal(f.opened[0].processLocally,true);
  const rec=f.feed('Talking about the phone bill.','Hey Moses,','send a message to Alfredo to check in at the shop.');
  assert.deepEqual(f.posted,[]);assert.match(f.hint.textContent,/Dictating/);
  rec.onresult({resultIndex:3,results:[null,null,null,{isFinal:false,0:{transcript:'Moses send chat'}}]});
  assert.deepEqual(f.posted,[]);
  rec.onresult({resultIndex:3,results:[null,null,null,{isFinal:true,0:{transcript:'Okay, Moses, send chat.'}}]});
  await settle();assert.deepEqual(f.posted,['send a message to Alfredo to check in at the shop.']);assert.ok(rec.aborted);
  f.tick();
  f.feed('Moses, send chat.','yes','Nearby conversation');
  assert.equal(f.posted.length,1);
});
test('wake and terminal phrase may each cross segments or share one utterance',async()=>{
  const f=fixture();await f.toggle.onclick();
  f.feed('Hey', 'Moses, check the schedule.','Okay Moses,','send chat');
  await settle();assert.deepEqual(f.posted,['check the schedule.']);f.tick();
  f.feed('hey Moses, yes. Moses send chat.');
  await settle();assert.deepEqual(f.posted,['check the schedule.','yes.']);
});
test('background, switched account, changed ticket, busy audio and disabling drop partial turns',async()=>{
  for(const why of ['hidden','switch','ticket','busy','toggle','playback']){
    const f=fixture();await f.toggle.onclick();const rec=f.feed('Hey Moses yes');
    if(why==='hidden'){f.document.hidden=true;f.document.dispatchEvent(new Event('visibilitychange'));}
    if(why==='switch')f.account();
    if(why==='ticket')f.change();
    if(why==='busy')f.occupied();
    if(why==='toggle')f.indicator.onclick();
    if(why==='playback')f.window.speechSynthesis.speaking=true;
    rec.onresult?.({resultIndex:1,results:[null,{isFinal:true,0:{transcript:'Moses send chat'}}]});
    await settle();assert.equal(f.posted.length,0,why);
  }
});
test('browser speech is a separate opt-in, late capability callback cannot start the microphone',async()=>{
  const f=fixture({native:false});await f.toggle.onclick();
  assert.equal(f.opened.length,0);assert.match(f.hint.textContent,/browser’s speech service/);
  await f.toggle.onclick();assert.equal(f.opened.length,1);
  let resolve;const g=fixture({check:()=>new Promise(done=>resolve=done)});
  const checking=g.toggle.onclick();g.document.hidden=true;g.document.dispatchEvent(new Event('visibilitychange'));
  resolve('available');await checking;assert.equal(g.opened.length,0);
});
test('regular send, a quoted send request with more words, and an empty wake turn never submit',async()=>{
  const f=fixture();await f.toggle.onclick();
  f.feed('Hey Moses','send chat','Moses send chat to Alfredo when I approve');
  await settle();assert.deepEqual(f.posted,[]);
  f.indicator.onclick();await f.toggle.onclick();f.feed('Hey Moses, okay Moses send chat');
  await settle();assert.deepEqual(f.posted,[]);
});
