const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname,'../static/moses_recorder.js'),'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));

function recorderFixture(quick, transmit) {
  class Element extends EventTarget {
    constructor() {
      super();
      this.style={removeProperty(){}};
      this.dataset={};this.classList={add(){},contains(){return false;}};
      this.isConnected=true;this.value='';
    }
    setAttribute() {} removeAttribute() {} append() {} prepend() {} replaceChildren() {} pause() {}
  }
  const document=new Element();
  document.createElement=()=>new Element();
  const tracks=[], submissions=[];
  class MediaRecorder {
    static isTypeSupported() {return true;}
    start() {this.state='recording';}
    stop() {
      this.state='inactive';
      this.ondataavailable({data:new Blob(['test microphone audio'])});
      queueMicrotask(()=>this.onstop());
    }
  }
  const window={MediaRecorder};
  const mediaDevices={async getUserMedia(){
    const track={stopped:false,stop(){this.stopped=true;}};tracks.push(track);
    return {getTracks:()=>[track]};
  }};
  const env={window,document,navigator:{mediaDevices},MediaRecorder,Blob,URL,AbortController,Event,
    setTimeout,clearTimeout,setInterval,clearInterval,MutationObserver:class{observe(){} disconnect(){}}};
  vm.runInNewContext(source,env);
  const button=new Element(),textarea=new Element(),status=new Element();
  let uploads=0;
  const capture=window.MosesRecorder.mount({button,textarea,status,controls:new Element(),
    explicitStopOnly:quick,keepButton:quick,scope:()=>'office',active:()=>true,
    transmit:async()=>{uploads++;return transmit?transmit():{text:'Yes.'};},
    onTranscript:quick?text=>submissions.push(text):undefined});
  return {button,textarea,document,tracks,submissions,capture,uploads:()=>uploads};
}

test('a deliberate second tap submits a single transcript and releases the microphone',async()=>{
  const s=recorderFixture(true);
  await s.button.onclick();
  assert.equal(s.button.dataset.captureState,'recording');
  assert.equal(s.uploads(),0);
  await s.button.onclick();
  await settle();
  assert.equal(s.uploads(),1);
  assert.deepEqual(s.submissions,['Yes.']);
  assert.ok(s.tracks[0].stopped);
  s.capture.reset();
});

test('closing, backgrounding or losing mic ownership discards quick speech',async()=>{
  for(const reason of ['dismiss','background','stop']){
    const s=recorderFixture(true);
    await s.button.onclick();
    if(reason==='dismiss')s.capture.reset();
    if(reason==='stop')s.capture.stop();
    if(reason==='background'){s.document.hidden=true;s.document.dispatchEvent(new Event('visibilitychange'));}
    await settle();
    assert.equal(s.uploads(),0);
    assert.equal(s.submissions.length,0);
    assert.ok(s.tracks[0].stopped);
  }
});

test('a late transcript after dismissal cannot approve a pending task',async()=>{
  let complete;
  const s=recorderFixture(true,()=>new Promise(resolve=>{complete=resolve;}));
  await s.button.onclick();await s.button.onclick();await settle();
  s.capture.reset();complete({text:'Yes.'});await settle();
  assert.deepEqual(s.submissions,[]);
});

test('the microphone inside the full composer still appends editable text',async()=>{
  const s=recorderFixture(false);
  s.textarea.value='Existing draft.';
  await s.button.onclick();await s.button.onclick();await settle();
  assert.equal(s.textarea.value,'Existing draft. Yes.');
  assert.deepEqual(s.submissions,[]);
  s.capture.reset();
});
