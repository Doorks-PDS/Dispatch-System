// The orb and the open chat share one thread and the same server-side approvals.
(() => {
  'use strict';
  const element = (tag, cls, text) => {
    const el=document.createElement(tag);
    if (cls) el.className=cls;
    if (text) el.textContent=text;
    if (tag==='button') el.type='button';
    return el;
  };
  function mount({launch, panel, record, available, canTalk, busy, syncThread, scope, context, view, submit, speak, silence, openChat}) {
    const name=()=>document.body.dataset.platform==='sdc'?'Atlas':'Moses';
    const dock=element('div','moses-quick-dock');
    launch.before(dock);
    const orb=element('button','moses-quick-orb');
    orb.id='mosesQuickOrb';
    const sphere=element('span','moses-orb');
    sphere.setAttribute('aria-hidden','true');
    orb.append(sphere);
    const card=element('section','moses-quick-card');
    card.id='mosesQuickTurn';card.hidden=true;card.setAttribute('aria-label',name()+' quick talk');
    orb.setAttribute('aria-controls',card.id);
    const head=element('div','moses-quick-head');
    const title=element('strong','',name());
    new MutationObserver(()=>{title.textContent=name();card.setAttribute('aria-label',name()+' quick talk');}).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
    const sound=element('button','moses-quick-link','Voice on');
    const close=element('button','moses-quick-close','×');
    close.setAttribute('aria-label','Dismiss quick talk');
    head.append(title,sound,close);
    const text=element('div','moses-quick-text');
    const heard=element('p','moses-quick-heard'), answer=element('p','moses-quick-answer');
    answer.setAttribute('role','status');
    text.append(heard,answer);
    const status=element('small','moses-quick-status');
    status.setAttribute('role','status');
    const extras=element('div','moses-quick-extras');
    const actions=element('div','moses-quick-actions');
    const decisions=element('div','moses-quick-decisions');
    const expand=element('button','moses-quick-link','Open full chat');
    const replay=element('button','moses-quick-link','Play reply');
    replay.hidden=true;
    let spokenReply='';
    let readSchedule;
    replay.onclick=async()=>{const token=generation;const full=readSchedule?await readSchedule():spokenReply;if(active() && token===generation && full)speak(full,true);};
    actions.append(decisions,replay,expand);
    card.append(head,text,status,extras,actions);
    dock.append(orb,launch,card);

    let generation=0, ownerScope='', recordingContext='', reviewContext='', working=false, handoff=false;
    let voiceOn=true;
    sound.hidden=!window.speechSynthesis;
    sound.setAttribute('aria-pressed','true');
    sound.setAttribute('aria-label','Spoken quick replies');
    sound.onclick=()=>{
      voiceOn=!voiceOn;sound.textContent=voiceOn?'Voice on':'Voice off';
      sound.setAttribute('aria-pressed',String(voiceOn));
      if (!voiceOn) silence();
    };
    const active=()=>!card.hidden && panel.hidden && available() && canTalk() && !document.hidden && scope()===ownerScope;
    function mode(name) {
      sphere.dataset.mode=name;
      orb.setAttribute('aria-pressed',String(name==='listening'));
    }
    const scratch=element('textarea');
    const capture=record({
      button:orb, textarea:scratch, status, controls:extras,
      explicitStopOnly:true, keepButton:true, scope:context, active, beforeStart:silence,
      idleLabel:'Talk to '+name(),readyLabel:'',
      onState(state) {
        const recording=state==='recording';
        const transitioning=['stopping','uploading'].includes(state);
        mode(recording?'listening':(transitioning || working?'thinking':'idle'));
        orb.setAttribute('aria-expanded',String(!card.hidden));
        const label=recording?'Stop and send to '+name():state==='requesting'?'Cancel microphone request':
          transitioning?'Transcribing recording':'Talk to '+name();
        orb.setAttribute('aria-label',label);orb.title=label;
        for(const button of decisions.children)button.disabled=working || !['idle','ready'].includes(state);
      },
      onTranscript(value) {
        scratch.value='';
        if (!active() || recordingContext!==context()) return;
        void turn(value);
      }
    });
    function dismiss(focus=false) {
      ++generation;card.hidden=true;handoff=false;working=false;reviewContext='';recordingContext='';
      capture.reset();scratch.value='';replay.hidden=true;spokenReply='';silence();heard.textContent='';answer.textContent='';
      decisions.replaceChildren();orb.setAttribute('aria-expanded','false');
      if (focus && available()) orb.focus();
    }
    function show() {
      if (card.hidden) {card.hidden=false;ownerScope=scope();}
      orb.setAttribute('aria-expanded','true');
    }
    function full() {
      dismiss();
      openChat();
    }
    function requireChat(message) {
      handoff=true;decisions.replaceChildren();
      answer.textContent=message;
      status.textContent='Continue in the full chat.';
    }
    async function turn(message) {
      if (!active() || working || busy()) return;
      if (reviewContext && reviewContext!==context()) {
        requireChat('The ticket or conversation changed. Review the current request in chat.');
        return;
      }
      if (message.length>24000) {
        answer.textContent='That recording exceeds the 24,000-character message limit. Tap the orb for a shorter request.';
        status.textContent='';
        return;
      }
      const current=++generation, originalView=view();
      replay.hidden=true;spokenReply='';capture.reset();working=true;orb.disabled=true;mode('thinking');heard.textContent=message;answer.textContent='';
      decisions.replaceChildren();status.textContent=name()+' is working…';
      capture.pausePlayback();
      try {
        const result=await submit(message);
        if (current!==generation || !active()) return;
        if (!result) {requireChat('The conversation changed. Check the latest reply in chat.');return;}
        if (result.decision && originalView!==view()) {
          requireChat('The view changed while Moses was working. Open chat to review the request.');return;
        }
        const value=result.answer || 'Open chat to review this reply.';
        const large=result.rich || value.length>540 || value.split('\n').length>9;
        handoff=large;
        reviewContext=result.decision?context():'';
        answer.textContent=large && value.length>220?value.slice(0,217).trimEnd()+'…':value;
        status.textContent=large?'Continue in the full chat.':'';
        if (result.decision && !large) {
          for (const [reply, label] of [['yes',result.decision.approve],['no',result.decision.decline]]) {
            const b=element('button','btn',label || reply);
            b.onclick=()=>{if (!capture.busy) void turn(reply);};
            decisions.append(b);
          }
        }
        readSchedule=result.readSchedule;
        const playback=result.playback || window.MosesSpokenText.playback(value);
        spokenReply=value;replay.textContent=playback.label;replay.hidden=!voiceOn || playback.label==='Read aloud';
        if (voiceOn) speak(playback.text);
      } catch (error) {
        if (current===generation && active()) requireChat(error.message || 'The request could not be confirmed.');
      } finally {
        if (current===generation) {working=false;orb.disabled=false;mode('idle');}
      }
    }
    orb.onclick=()=>{
      if (!available() || !canTalk() || !panel.hidden) return;
      syncThread();show();
      if (working || busy()) {status.textContent='Finish the current chat turn first.';return;}
      if (handoff) {full();return;}
      if (['recording','requesting'].includes(orb.dataset.captureState)) {capture.start();return;}
      if (reviewContext && reviewContext!==context()) {
        requireChat('The ticket or conversation changed. Review the current request in chat.');return;
      }
      if (window.MosesWakeVoice?.tapChat()) return;
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        status.textContent='Microphone recording is unavailable here. Open full chat to type your request.';return;
      }
      recordingContext=context();scratch.value='';status.textContent='';
      capture.start();
    };
    expand.onclick=full;
    close.onclick=()=>dismiss(true);
    document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!card.hidden){e.preventDefault();e.stopPropagation();dismiss(true);}},true);
    function sync() {
      const allowed=available();
      dock.hidden=!allowed;orb.hidden=!panel.hidden || !canTalk();
      if (!card.hidden && (!allowed || !canTalk() || !panel.hidden || scope()!==ownerScope)) dismiss();
    }
    new MutationObserver(sync).observe(panel,{attributes:true,attributeFilter:['hidden']});
    new MutationObserver(sync).observe(launch,{attributes:true,attributeFilter:['hidden']});
    new MutationObserver(sync).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
    const background=()=>{if (!card.hidden) dismiss();};
    document.addEventListener('visibilitychange',()=>{if (document.hidden) background();});
    window.addEventListener('pagehide',background);
    dock.hidden=launch.hidden;
    let wakeStatus=false;
    return {sync, active, dock, wakeDraft(listening, message, paused) {
      if(listening && panel.hidden && available() && canTalk() && !working) {
        show();wakeStatus=true;status.textContent=message;mode(paused?'idle':'listening');
      } else if(wakeStatus) {
        wakeStatus=false;status.textContent='';mode('idle');
      }
    }, recording:()=>capture.busy, async spokenTurn(message){
      if (!available() || !canTalk() || !panel.hidden || working || busy()) return;
      syncThread();show();
      if (handoff && !window.MosesSpokenText.wantsFullRead(message)) {full();return;}
      await turn(message);
    }, playbackFailed(){if (active() && spokenReply && voiceOn) replay.hidden=false;}};
  }
  window.MosesQuickTalk={mount};
})();
