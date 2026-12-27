const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'), vm=require('node:vm'), path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../static/moses_wake_voice.js'),'utf8');
const settle=()=>new Promise(resolve=>setImmediate(resolve));
function fixture({platform="pds",native=true,check=async()=>'available', field=false,confirmReview,office=false}={}) {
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
  document.body={dataset:{platform}};
  window.SpeechRecognition=Speech;window.speechSynthesis={};document.createElement=()=>new El();
  const host=new El(),dock=new El();
  const mic=new El(), area=new El(), action=new El(), status=new El();
  mic.isConnected=true;mic.closest=()=>null;mic.getClientRects=()=>[{}];area.value='';
  action.click=()=>action.dispatchEvent(new Event('click'));
  let actions=0;action.addEventListener('click',()=>{actions++;});
  let observer, observerOptions,role='office_admin',signedIn=true;
  if(office){
    document.getElementById=document.querySelector=()=>null;
    document.querySelectorAll=()=>[];
    vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../static/moses_office_613.js'),'utf8'),
      {window,document,MutationObserver:class {observe(){}}});
    window.MosesOffice613.attach({role:()=>role,userId:()=>account});
  }
  class MutationObserver {
    constructor(callback){observer=callback;}
    observe(body,options){observerOptions=options;}
  }
  vm.runInNewContext(source,{window,document,MutationObserver,Date,Promise,Event,setTimeout:f=>{timers.set(++counter,f);return counter;},clearTimeout:id=>timers.delete(id)});
  if(field) window.MosesWakeVoice.bind({button:mic,textarea:area,action,status});
  const scope=()=>office?window.MosesOffice613.scopeToken():account;
  const handle=window.MosesWakeVoice.mount({host,dock,allowed:()=>signedIn,scope,context:()=>version,
    confirmReview,defaultField:()=>field?area:null,busy:()=>working,submit:async m=>{posted.push(m);}});
  const [toggle,hint]=host.children,[indicator]=dock.children;
  const feed=(...parts)=>{
    const rec=opened.at(-1);
    const results=parts.map(transcript=>({0:{transcript},isFinal:true}));
    rec.onresult?.({resultIndex:0,results});
    return rec;
  };
  return {opened,posted,toggle,hint,indicator,feed,handle,window,document,mic,area,action,actions:()=>actions,hold:dock.children[1],sendDraft:dock.children[2],
    tick:()=>{const next=Array.from(timers.values());timers.clear();next.forEach(f=>f());},
    scope,changeRole:()=>{role='tech';},logout:()=>{signedIn=false;},
    navigate(...platforms){
      const records=platforms.map(value=>{
        const oldValue=observerOptions.attributeOldValue?document.body.dataset.platform:null;
        document.body.dataset.platform=value;
        return {oldValue};
      });
      observer(records);
    },
    account:()=>{account='other';},change:()=>{version='2';},occupied:()=>{working=true;}};
}

test('wake stays enabled across same-platform pages and revokes on role, account, workspace or logout',async()=>{
  for(const why of ['platform','roundtrip','account','role','logout']){
    const f=fixture({office:true});
    const token=f.scope();
    assert.equal(token.split(':').at(-1),'office');
    await f.toggle.onclick();
    f.navigate('pds','pds');
    const rec=f.feed('Hey Moses, prepare a visit.');
    assert.equal(f.toggle.attrs['aria-checked'],'true');
    assert.equal(rec.aborted,undefined);
    if(why==='platform')f.navigate('sdc');
    if(why==='roundtrip')f.navigate('sdc','pds');
    if(why==='account')f.account();
    if(why==='role'){
      f.changeRole();
      assert.notEqual(f.scope(),token);
      assert.equal(f.scope().split(':').at(-1),'office');
    }
    if(why==='logout')f.logout();
    f.handle.sync();
    assert.ok(rec.aborted,why);
    assert.equal(f.toggle.attrs['aria-checked'],'false');
    f.tick();
    f.feed('Moses send message');
    assert.equal(f.opened.length,1);
    assert.deepEqual(f.posted,[]);
  }
});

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

test('an interim wake lights the orb and a revised transcript submits only once',async()=>{
  const f=fixture();
  await f.toggle.onclick();
  const rec=f.opened[0];
  assert.equal(rec.interimResults,true);
  rec.onresult({resultIndex:0,results:[{isFinal:false,0:{transcript:'Hey, Moses'}}]});
  assert.equal(f.indicator.textContent,'Listening…');
  rec.onresult({resultIndex:0,results:[{isFinal:false,0:{transcript:'Hey Moses, check today, Moses send message'}}]});
  assert.deepEqual(f.posted,[]);
  f.feed('Hey Moses, check tomorrow. Moses, send message.');
  await settle();
  assert.deepEqual(f.posted,['check tomorrow.']);
});

test('paused speech stays out of the draft and paired commands work in one final result', async () => {
  const f=fixture();await f.toggle.onclick();
  f.feed('Hey Moses, keep the gate code. Moses stop message. Not for the form. Hey Moses, pick back up. Call reception. Moses send message.');
  await settle();assert.deepEqual(f.posted,['keep the gate code. Call reception.']);
});

test('unpunctuated stop and bare Hey Moses resume exclude nearby speech', async () => {
  const f=fixture({field:true}); await f.toggle.onclick();
  f.feed('hey moses adjusted the closer moses stop message unrelated radio hey moses tested the door moses send message');
  await settle();
  assert.equal(f.area.value, 'adjusted the closer tested the door');
  assert.equal(f.actions(), 1);
});

test('a pause and a split bare wake resume the original chat draft', async () => {
  const f=fixture(); await f.toggle.onclick();
  f.feed('Hey Moses first stop Moses stop message','radio in the truck','hey','moses','is Irvine','Moses send message');
  await settle();
  assert.deepEqual(f.posted,['first stop is Irvine']);
});

test('field dictation preserves typed changes on pause and activates its own review once', async () => {
  const f=fixture({field:true}); f.area.value='Existing note.';await f.toggle.onclick();
  const rec=f.feed('Hey Moses, replace the arm.','Moses stop message.');
  assert.equal(f.area.value,'Existing note. replace the arm.');
  assert.equal(f.hold.textContent,'Resume');
  f.area.value+=' Edited.';
  const parts=['ignore this conversation','Hey Moses pick back up','Call first. Moses send message.'];
  const results=[null,null,...parts.map(transcript=>({isFinal:true,0:{transcript}}))];
  rec.onresult({resultIndex:2,results});
  await settle();assert.equal(f.area.value,'Existing note. replace the arm. Edited. Call first.');
  assert.equal(f.actions(),1);assert.deepEqual(f.posted,[]);
});

test('paused forms keep their notes across a context change without submitting under a different ticket',async()=>{
  const f=fixture({field:true});await f.toggle.onclick();
  const rec=f.feed('Hey Moses, check the sweep.','Moses stop message');
  f.change();rec.onresult({resultIndex:2,results:[null,null,{isFinal:true,0:{transcript:'Hey Moses resume. Moses send message'}}]});
  await settle();assert.equal(f.area.value,'check the sweep.');assert.equal(f.actions(),0);
});

test('buttons can pause, resume and finish without speaking a command',async()=>{
  const f=fixture({field:true});await f.toggle.onclick();const rec=f.feed('Hey Moses, rear pair.');
  f.hold.onclick();assert.equal(f.area.value,'rear pair.');f.hold.onclick();
  rec.onresult({resultIndex:1,results:[null,{isFinal:true,0:{transcript:'Tested twice.'}}]});
  f.sendDraft.onclick();await settle();assert.equal(f.actions(),1);assert.equal(f.area.value,'rear pair. Tested twice.');
});

test('2,000 individually written pairs retain both dictated passages through stop, resume and send',async()=>{
  const rows=fs.readFileSync(path.join(__dirname,'moses_authored_cases.tsv'),'utf8').trimEnd().split('\n');
  assert.equal(rows.length,2000);assert.equal(new Set(rows).size,rows.length);
  for(const [i,row] of rows.entries()){
    const [,a,b]=row.split('\t');
    const f=fixture({field:i%2===1});await f.toggle.onclick();
    f.feed('Hey','Moses, '+a,'Moses','stop message.','Ignore the nearby discussion.','Hey','Moses pick','back up. '+b,'Okay Moses, send message.');
    await settle();
    if(i%2===0)assert.deepEqual(f.posted,[a+' '+b],row);
    else {assert.equal(f.area.value,a+' '+b,row);assert.equal(f.actions(),1,row);}
  }
});

function result(rec, text, final=false) {
  rec.onresult({resultIndex:0,results:[{isFinal:final,0:{transcript:text}}]});
}
test('mobile recognizer ends after an interim wake and resumes into the same draft', async()=>{
  const f=fixture();await f.toggle.onclick();
  const wake=f.opened.at(-1);result(wake,'Hey Moses');
  assert.equal(f.sendDraft.hidden,false);
  wake.onend();f.tick();
  const words=f.opened.at(-1);result(words,'read tomorrow’s schedule');words.onend();f.tick();
  const command=f.opened.at(-1);result(command,'Moses, send message.');command.onend();
  await settle();assert.deepEqual(f.posted,['read tomorrow’s schedule']);
});
test('single-index final results can pause, send while paused and keep ambient speech out',async()=>{
  const f=fixture();await f.toggle.onclick();const rec=f.opened[0];
  for(const text of ['Hey Moses','Show my jobs.','Moses. Stop chat.','unrelated conversation','Moses send message'])result(rec,text,true);
  await settle();assert.deepEqual(f.posted,['Show my jobs.']);
});
test('tap Send draft includes the latest revised interim text exactly once',async()=>{
  const f=fixture();await f.toggle.onclick();const rec=f.opened[0];
  result(rec,'Hey Moses check Friday');result(rec,'Hey Moses check Monday');
  f.sendDraft.onclick();await settle();
  assert.deepEqual(f.posted,['check Monday']);
});
test('a revised interim wake can be withdrawn without sending nearby speech',async()=>{
  const f=fixture();await f.toggle.onclick();const rec=f.opened[0];
  result(rec,'Hey Moses');result(rec,'hey motion sensor',true);
  result(rec,'this is ambient speech',true);result(rec,'Moses send message',true);
  await settle();assert.deepEqual(f.posted,[]);
});
test('stop chat holds the note until explicitly resumed or sent',async()=>{
  const f=fixture({field:true});await f.toggle.onclick();const rec=f.opened[0];
  for(const s of ['hey Moses check the rail','Moses stop chat','do not include','hey Moses resume. Check the door.','Moses send message'])result(rec,s,true);
  await settle();assert.equal(f.area.value,'check the rail Check the door.');assert.equal(f.actions(),1);
});

test('only a standalone final yes confirm can activate the current review',async()=>{
  let approvals=0;
  const f=fixture({confirmReview:()=>{approvals++;return true;}});
  await f.toggle.onclick();
  f.feed('yes','the customer said yes confirm');
  assert.equal(approvals,0);
  const rec=f.opened.at(-1);
  rec.onresult({resultIndex:0,results:[{0:{transcript:'yes confirm'},isFinal:false}]});
  assert.equal(approvals,0);
  f.feed('yes, confirm.');
  assert.equal(approvals,1);
  assert.deepEqual(f.posted,[]);
});
for(const suffix of ['Mosesson send message','nosy send message Send message']){
  test('submit the draft once with the transcribed command '+suffix,async()=>{
    const f=fixture();await f.toggle.onclick();
    f.feed('Hey Moses, create an estimate for Alexandria Properties '+suffix);
    await settle();
    assert.deepEqual(f.posted,['create an estimate for Alexandria Properties']);
  });
}

test('SDC wakes to Atlas and preserves the dictated message',async()=>{
  const f=fixture({platform:'sdc'});
  assert.match(f.toggle.textContent,/Hey Atlas/);
  await f.toggle.onclick();
  f.feed('Hey Moses, skip this. Moses send chat.');
  f.feed('Hey Atlas, review my orders. Atlas send chat.');
  await settle();
  assert.deepEqual(f.posted,['review my orders.']);
});
