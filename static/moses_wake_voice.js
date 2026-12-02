// Foreground, opt-in speech for the existing Moses conversation.
(() => {
  'use strict';
  const wake = /(?:^|[\s,.;!?])hey[, ]+moses\b[\s,.:;!?–—-]*/i;
  const finish = /(?:^|[\s,.;!?–—-])(?:(?:okay|ok)[, ]+)?moses[, ]+send\s+chat[\s,.!?]*$/i;
  function mount({host, dock, allowed, scope, context, busy, submit}) {
    const Speech=window.SpeechRecognition || window.webkitSpeechRecognition;
    const button=document.createElement('button');
    const indicator=document.createElement('button');
    const hint=document.createElement('small');
    button.type=indicator.type='button';
    button.className='moses-wake-switch';
    button.setAttribute('role','switch');
    button.setAttribute('aria-label','Hands-free Hey Moses');
    indicator.className='moses-wake-indicator';
    indicator.title='Turn off hands-free listening';
    hint.className='moses-wake-hint';
    hint.setAttribute('role','status');
    host.append(button,hint);
    dock.prepend(indicator);
    let enabled=false, checking=false, fallback=false, local=false, owner='', capture=null;
    let lastHey=false, epoch=0, session=null, timer=null, sending=false, startedAt=0, failures=0;
    const set=(status='')=>{
      button.setAttribute('aria-checked',String(enabled));
      button.textContent=checking?'Checking microphone…':fallback?'Use browser speech':enabled?'Hey Moses · On':'Hey Moses · Off';
      hint.textContent=status;
      indicator.hidden=!enabled;
      indicator.textContent=capture?'Dictating · Off':enabled?'Mic on · Off':'';
    };
    function endSession() {
      const rec=session;
      session=null;lastHey=false;
      if (rec) {
        rec.onresult=rec.onend=rec.onerror=null;
        try {rec.abort();} catch (_) {}
      }
    }
    function off(status='') {
      ++epoch;clearTimeout(timer);endSession();
      capture=null;enabled=checking=fallback=sending=false;failures=0;owner='';
      set(status);
    }
    function schedule() {
      clearTimeout(timer);
      if (enabled) timer=setTimeout(loop,200);
    }
    function discard() {
      capture=null;lastHey=false;
      set('Listening for “Hey Moses”.');
    }
    function loop() {
      if (!enabled) return;
      if (!allowed() || owner!==scope() || document.hidden) { off();return; }
      if (sending || busy() || window.speechSynthesis?.speaking || window.speechSynthesis?.pending) {
        if (capture) discard();
        endSession();schedule();return;
      }
      if (capture && (capture.context!==context() || Date.now()-startedAt>120000)) discard();
      if (!session) start();
      schedule();
    }
    function hear(raw) {
      let text=raw.trim();
      if (!text) return;
      if (!capture) {
        const incoming=(lastHey?'hey ':'')+text;
        const match=wake.exec(incoming);
        lastHey=/\bhey[,!. ]*$/i.test(text);
        if (!match) return;
        lastHey=false;
        text=incoming.slice(match.index+match[0].length);
        capture={text:'',context:context()};
        startedAt=Date.now();
        set('Dictating. Say “Moses, send chat” when you finish.');
      }
      if (capture.context!==context()) {discard();return;}
      capture.text=[capture.text,text].filter(Boolean).join(' ');
      const end=finish.exec(capture.text);
      if (capture.text.length>6050) {discard();set('Turn was too long. Start a shorter turn with “Hey Moses”.');return;}
      if (!end) return;
      const message=capture.text.slice(0,end.index).trim().replace(/[,;:]+$/,'').trim();
      const capturedContext=capture.context;
      discard();
      if (!message || message.length>6000) return;
      sending=true;endSession();set('Sending to Moses…');
      const generation=epoch;
      Promise.resolve().then(()=>{
        if (generation===epoch && enabled && !document.hidden && owner===scope() && capturedContext===context() && !busy())
          return submit(message);
      }).catch(()=>{if (generation===epoch) off('Open Moses to check your latest turn.');}).finally(()=>{
        if (generation===epoch) {sending=false;discard();schedule();}
      });
    }
    function start() {
      let rec;
      try {
        rec=new Speech();
        if (local) rec.processLocally=true;
        rec.lang='en-US';rec.continuous=true;rec.interimResults=false;session=rec;
        let cursor=0;
        const began=Date.now();
        rec.onresult=e=>{
          if (rec!==session || !enabled) return;
          if (document.hidden || !allowed() || owner!==scope()) {off();return;}
          if (busy() || window.speechSynthesis?.speaking || window.speechSynthesis?.pending) {discard();endSession();return;}
          for (let i=Math.max(cursor,e.resultIndex);i<e.results.length && rec===session;i++) {
            if (!e.results[i].isFinal) break;
            cursor=i+1;failures=0;
            hear(e.results[i][0].transcript);
          }
        };
        rec.onerror=e=>{
          if (rec!==session) return;
          if (e.error==='no-speech') return;
          off(e.error==='not-allowed'?'Microphone access was denied. Check this site’s microphone permission.':'Voice listening stopped. Tap Hey Moses to try again.');
        };
        rec.onend=()=>{
          if (rec!==session) return;
          session=null;
          if (Date.now()-began<1000 && ++failures>=3) off('The browser ended listening. Tap Hey Moses to try again.');
          else schedule();
        };
        rec.start();
      } catch (_) {off('Microphone unavailable. Use the orb to dictate.');}
    }
    async function toggle() {
      if (enabled || checking) {off();return;}
      if (!allowed() || document.hidden) return;
      if (!Speech) {off('Hands-free speech is unavailable in this browser. Use the Moses orb.');return;}
      const generation=++epoch, initialScope=scope(), useBrowser=fallback;
      checking=true;set();
      let onDevice=false;
      if (!useBrowser && typeof Speech.available==='function') {
        try {
          onDevice=('processLocally' in new Speech()) &&
            await Speech.available({langs:['en-US'],processLocally:true})==='available';
        } catch (_) {}
      }
      if (generation!==epoch) return;
      if (initialScope!==scope() || !allowed() || document.hidden) {off();return;}
      checking=false;
      if (!onDevice && !useBrowser) {
        fallback=true;
        set('On-device speech is unavailable. While enabled, browser speech may send microphone audio to your browser’s speech service. Tap Use browser speech to enable it.');
        return;
      }
      local=onDevice;fallback=false;enabled=true;owner=scope();discard();loop();
    }
    button.onclick=toggle;indicator.onclick=()=>off();
    document.addEventListener('visibilitychange',()=>{if (document.hidden) off();});
    window.addEventListener('pagehide',()=>off());
    set();
    return {off, sync(){button.hidden=hint.hidden=!allowed();if (!allowed()||enabled && owner!==scope()) off();}};
  }
  window.MosesWakeVoice={mount};
})();
