// Foreground, opt-in speech for the existing Moses conversation.
(() => {
  'use strict';
  const wake = /(?:^|[\s,.;!?])hey[\s,.!?:–—-]+moses\b[\s,.:;!?–—-]*/i;
  const finish = /(?:^|[\s,.;!?–—-])(?:(?:okay|ok)[, ]+)?(?:moses|mosesson|moseson|nosy|mosey)[\s,.:;!?–—-]+send\s+(?:(?:the|this|my)\s+)?(?:chat|message)(?:[\s,.!?]+send\s+(?:the\s+)?message)*[\s,.!?]*$/i;
  const pause = /(?:^|[\s,.;!?–—-])(?:(?:okay|ok)[, ]+)?moses[\s,.:;!?–—-]+(?:stop|pause)\s+(?:(?:the|this|my)\s+)?(?:message|chat|dictation)\b/i;
  const resume = /(?:^|[\s,.;!?–—-])hey[\s,.!?-]+moses[, ]+(?:pick\s+back\s+up|resume(?:\s+(?:the\s+)?message)?)\b[\s,.:;!?–—-]*/i;
  const assistantName=()=>document.body.dataset.platform==='sdc'?'Atlas':'Moses';
  const spokenPattern=pattern=>assistantName()==='Atlas'
    ? new RegExp(pattern.source.replace(/moses\|mosesson\|moseson\|nosy\|mosey|moses/g,'atlas'),pattern.flags)
    : pattern;
  const fields = new WeakMap();
  let controller;
  function bind(options) {
    const {button, textarea, action} = options;
    if (!button || !textarea) return;
    fields.set(textarea, options);
    button.addEventListener('click', event => {
      if (controller?.tap(options)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }, true);
    action?.addEventListener('click', event => {
      if (controller?.finishField(options)) {
        event.preventDefault();
        event.stopImmediatePropagation();
      }
    }, true);
  }
  function visible(target) {
    return !target || (target.button.isConnected && !target.button.disabled && !target.textarea.disabled &&
      !target.button.closest('[hidden], details:not([open])') && target.button.getClientRects().length > 0 &&
      (!target.active || target.active()));
  }
  function mount({host, dock, allowed, scope, context, busy, submit, confirmReview, onListening, onQuickDraft, defaultField, revealChat}) {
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
    const hold=document.createElement('button'), sendDraft=document.createElement('button');
    hold.type=sendDraft.type='button';
    hold.className=sendDraft.className='btn moses-dictation-control';
    sendDraft.textContent='Send draft';
    host.append(button,hint);
    dock.append(hold,sendDraft);
    dock.prepend(indicator);
    let enabled=false, checking=false, fallback=false, local=false, owner='', capture=null;
    let lastHey=false, epoch=0, session=null, timer=null, sending=false, startedAt=0, failures=0;
    // An interim result is replaced by its final result, never appended to it.
    let interim='', interimWake=false;
    function activeField() {
      const focused=fields.get(document.activeElement);
      return visible(focused) && focused ? focused : fields.get(defaultField?.());
    }
    const set=(status='', provisional=false)=>{
      status=status.startsWith('Dictating · ')?status:status.replaceAll('Moses',assistantName());
      button.setAttribute('aria-label','Hands-free Hey '+assistantName());
      button.setAttribute('aria-checked',String(enabled));
      button.textContent=checking?'Checking microphone…':fallback?'Use browser speech':enabled?'Hey Moses · On':'Hey Moses · Off';
      button.textContent=button.textContent.replace('Moses',assistantName());
      hint.textContent=status;
      indicator.hidden=!enabled;
      const paused=!!capture?.paused;
      const listening=!paused && (!!capture || provisional);
      const controls=capture?.target?.chat && capture.target.controls || dock;
      if ((controls!==dock || hold.parentElement) && hold.parentElement!==controls) controls.append(hold,sendDraft);
      hold.hidden=sendDraft.hidden=!capture;
      const currentStatus=capture?.target?.status;
      if(currentStatus) currentStatus.textContent=status;
      onQuickDraft?.(!!capture && !capture.target, status, paused);
      hold.textContent=paused?'Resume':'Pause';
      sendDraft.textContent=capture?.target && !capture.target.chat?'Finish dictation':'Send draft';
      onListening?.(listening);
      dock.setAttribute('data-wake-state',paused?'paused':listening?'capturing':enabled?'waiting':'off');
      indicator.textContent=paused?'Draft paused':listening?'Listening…':sending?'Sending…':enabled?'Hey '+assistantName()+' on':'';
      indicator.setAttribute('aria-label', listening?'Listening to your command. Turn off hands-free speech':'Waiting for Hey '+assistantName()+'. Turn off hands-free speech');
    };
    // Navigation can rewrite the same platform. Stop only on real changes,
    // including a switch away and back in the same batch of mutations.
    new MutationObserver(records=>{
      if(records.some(record=>record.oldValue!==document.body.dataset.platform))off();
    }).observe(document.body,{attributes:true,attributeOldValue:true,attributeFilter:['data-platform']});
    function endSession() {
      const rec=session;
      session=null;lastHey=false;interim='';interimWake=false;
      if (rec) {
        rec.onresult=rec.onend=rec.onerror=null;
        try {rec.abort();} catch (_) {}
      }
    }
    function off(status='') {
      ++epoch;clearTimeout(timer);endSession();
      if(capture?.target?.status) capture.target.status.textContent='';
      capture=null;enabled=checking=fallback=sending=false;failures=0;owner='';
      set(status);
    }
    function schedule() {
      clearTimeout(timer);
      if (enabled) timer=setTimeout(loop,200);
    }
    function discard() {
      if(capture?.target?.status) capture.target.status.textContent='';
      capture=null;lastHey=false;interim='';interimWake=false;
      set('Listening for “Hey Moses”.');
    }
    function loop() {
      if (!enabled) return;
      if (!allowed() || owner!==scope() || document.hidden) { off();return; }
      if (sending || blocked(capture?.target || activeField()) || window.speechSynthesis?.speaking || window.speechSynthesis?.pending) {
        if (capture) discard();
        endSession();if(!sending){set('Listening pauses during playback or while the message box contains a draft.');indicator.textContent='Mic paused';}
        schedule();return;
      }
      if (capture && (!valid() || (!capture.paused && Date.now()-startedAt>120000))) discard();
      if (!session) start();
      schedule();
    }
    function blocked(target=capture?.target) {
      return busy(target);
    }
    function valid() {
      return capture && capture.context===context() && visible(capture.target) && owner===scope() && !document.hidden && allowed();
    }
    function beginWake() {
      revealChat?.();
      const target=activeField();
      if(!visible(target) || blocked(target)) return false;
      begin(target);return true;
    }
    function begin(target) {
      capture={text:'', target, context:context(), paused:false, tail:''};
      startedAt=Date.now();
      set('Dictating. Say “Moses stop chat” to pause or “Moses send message” to finish.');
    }
    function write(text, target) {
      if (!text || !target) return;
      const area=target.textarea;
      if (target.insertTranscript) target.insertTranscript(text);
      else area.value=[area.value.trimEnd(),text].filter(Boolean).join(' ');
      area.dispatchEvent(new Event('input',{bubbles:true}));
    }
    function flush() {
      if (capture.target && capture.text) {
        write(capture.text,capture.target);
        capture.text='';
      }
    }
    function previewText(raw) {
      if (!interimWake) return raw.trim();
      const incoming=(lastHey?'hey ':'')+raw;
      const match=spokenPattern(wake).exec(incoming);
      return match ? incoming.slice(match.index+match[0].length).trim() : '';
    }
    function takePreview() {
      if(interim && capture && !capture.paused) {
        const draft=[capture.text,previewText(interim)].filter(Boolean).join(' ');
        const command=spokenPattern(pause).exec(draft) || spokenPattern(finish).exec(draft);
        capture.text=(command ? draft.slice(0,command.index) : draft).trim();
      }
      interim='';interimWake=false;
    }
    function holdDraft() {
      if (!valid()) {discard();return;}
      takePreview();flush();capture.paused=true;capture.tail='';
      set('Draft paused. Say “Hey Moses, pick back up” to continue.');
      if(capture.target?.status) capture.target.status.textContent='Dictation paused. Your notes are ready to edit.';
    }
    function continueDraft() {
      if (!valid()) {discard();return;}
      capture.paused=false;capture.tail='';startedAt=Date.now();
      set('Dictating. Say “Moses send message” when you finish.');
    }
    function finishDraft(activate=true) {
      if (!valid()) {discard();return;}
      takePreview();
      const {target,context:capturedContext}=capture;
      const message=capture.text.trim();
      flush();discard();endSession();
      if (!activate || !(target ? target.textarea.value.trim() : message)) {schedule();return;}
      sending=true;set(target && !target.chat?'Preparing draft…':'Sending to Moses…');
      const generation=epoch;
      Promise.resolve().then(()=>{
        if (generation!==epoch || !enabled || document.hidden || owner!==scope() ||
            capturedContext!==context() || blocked(target) || !visible(target)) return;
        if (!target) return submit(message);
        if (target.submit) return target.submit();
        if (target.action && !target.action.disabled) target.action.click();
        else if (target.status) target.status.textContent='Dictation added. Review the text.';
      }).catch(()=>{if (generation===epoch) off('Check the draft before trying again.');}).finally(()=>{
        if (generation===epoch) {sending=false;discard();schedule();}
      });
    }
    function hear(raw) {
      let text=raw.trim();
      if (!text) return;
      if (!capture) {
        const incoming=(lastHey?'hey ':'')+text;
        const match=spokenPattern(wake).exec(incoming);
        lastHey=/\bhey[,!. ]*$/i.test(text);
        if (!match) return;
        lastHey=false;
        text=incoming.slice(match.index+match[0].length);
        if (!beginWake()) return;
      }
      if (!valid()) {discard();return;}
      if (capture.paused) {
        const phrase=[capture.tail,text].filter(Boolean).join(' ');
        const restart=spokenPattern(resume).exec(phrase) || spokenPattern(wake).exec(phrase);
        if (!restart) {
          if (spokenPattern(finish).exec(phrase)?.index===0) {finishDraft();return;}
          // Keep only a possible command prefix. Ambient conversation never enters the draft.
          capture.tail=phrase.match(spokenPattern(/(?:\bhey(?:[\s,]+moses(?:[\s,]+pick(?:\s+back)?)?)?|\bmoses(?:[\s,]+send)?)\s*[,!.]?$/i))?.[0] || '';
          return;
        }
        text=phrase.slice(restart.index+restart[0].length);
        // The recognizer can split "Hey Moses pick back up" across events.
        // Keep the prefix until the next words distinguish the command from dictation.
        if (!spokenPattern(resume).test(restart[0]) && /^(?:pick(?:\s+back)?)?$/i.test(text.trim())) {
          capture.tail=phrase.slice(restart.index).trim();
          if (!text.trim()) set('Ready to resume. Continue your message.');
          return;
        }
        continueDraft();
      }
      capture.text=[capture.text,text].filter(Boolean).join(' ');
      // Dictation engines may join a pause, background speech and a resume into
      // one unpunctuated result. Only the portions while dictating belong in the draft.
      const stop=spokenPattern(pause).exec(capture.text);
      const remaining=stop ? capture.text.slice(stop.index+stop[0].length).replace(/^[\s,.!?;]+/, '') : '';
      const end=stop || spokenPattern(finish).exec(capture.text);
      if (end) capture.text=capture.text.slice(0,end.index).trim().replace(/[,;:]+$/,'').trim();
      const target=capture.target;
      const limit=target?.textarea.maxLength>0?target.textarea.maxLength:target && !target.chat?30000:24000;
      if (capture.text.length+(target?.textarea.value.length||0)>limit) {
        discard();set('Dictation limit reached. Review the field before continuing.');return;
      }
      if (stop) {
        holdDraft();
        if (remaining) hear(remaining);
      }
      else if (end) finishDraft();
      else set(capture.text?'Dictating · '+capture.text:'Dictating. Say “Moses send message” when you finish.');
    }
    function start() {
      let rec;
      try {
        rec=new Speech();
        if (local) rec.processLocally=true;
        rec.lang='en-US';rec.continuous=true;rec.interimResults=true;session=rec;
        let cursor=0, lastFinal='', heardSpeech=false;
        const began=Date.now();
        function finalResult(raw, final=true) {
          if(final && (!capture || interimWake && !capture.text) &&
             spokenPattern(/^(?:hey[ ,]+moses[ ,]+)?yes[ ,]+confirm[.! ]*$/i).test(raw.trim()) && confirmReview?.()) {
            endSession();discard();schedule();return;
          }
          interim='';
          if(interimWake) {
            // Replay the corrected wake result with its original target and context.
            if(!valid()){discard();return;}
            const phrase=(lastHey?'hey ':'')+raw;
            const match=spokenPattern(wake).exec(phrase);
            interimWake=false;
            if(!match) {discard();hear(raw);return;}
            lastHey=false;
            hear(phrase.slice(match.index+match[0].length));
          } else hear(raw);
        }
        rec.onresult=e=>{
          if (rec!==session || !enabled) return;
          if (document.hidden || !allowed() || owner!==scope()) {off();return;}
          if (blocked(capture?.target || activeField()) || window.speechSynthesis?.speaking || window.speechSynthesis?.pending) {discard();endSession();return;}
          if(capture && !valid()){discard();endSession();return;}
          // Some mobile engines deliver a replacement one-result list for each new phrase.
          if(cursor>=1 && e.resultIndex===0 && e.results.length===1 &&
             (!e.results[0].isFinal || e.results[0][0].transcript!==lastFinal)) cursor=0;
          for (let i=Math.max(cursor,e.resultIndex);i<e.results.length && rec===session;i++) {
            const result=e.results[i];
            if (!result.isFinal) {
              interim=Array.from(e.results).slice(i).map(part=>part[0].transcript).join(' ').trim();
              if(!interim) break;
              heardSpeech=true;failures=0;
              if(!capture && spokenPattern(wake).test((lastHey?'hey ':'')+interim)) {
                if(beginWake()) interimWake=true;
              }
              if(capture && !capture.paused) {
                const text=[capture.text,previewText(interim)].filter(Boolean).join(' ');
                set(text?'Dictating · '+text:'Dictating. Say your message.');
              }
              break;
            }
            cursor=i+1;heardSpeech=true;failures=0;lastFinal=result[0].transcript;
            finalResult(lastFinal);
          }
        };
        rec.onerror=e=>{
          if (rec!==session) return;
          if (e.error==='no-speech') return;
          off(e.error==='not-allowed'?'Microphone access was denied. Check this site’s microphone permission.':'Voice listening stopped. Tap Hey Moses to try again.');
        };
        rec.onend=()=>{
          if (rec!==session) return;
          if (document.hidden || !allowed() || owner!==scope()) {off();return;}
          if(capture && (!valid() || blocked(capture.target) || window.speechSynthesis?.speaking || window.speechSynthesis?.pending)) discard();
          // A natural end can be the only completion signal on a phone. Keep the
          // last hypothesis across a restart. An explicit abort never reaches here.
          if(interim && capture) finalResult(interim,false);
          interim='';interimWake=false;session=null;
          if(!capture && !sending)set('Listening for “Hey Moses”.');
          if (!heardSpeech && !capture && Date.now()-began<1000 && ++failures>=3) off('The browser ended listening. Tap Hey Moses to try again.');
          else schedule();
        };
        rec.start();
        if(!capture)set('Listening for “Hey Moses”.');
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
    hold.onclick=()=>capture?.paused?continueDraft():holdDraft();
    sendDraft.onclick=()=>finishDraft();
    controller={
      tapChat() {
        if (!enabled || sending || !allowed() || blocked()) return false;
        if (capture && !capture.target && valid()) finishDraft();
        else {if (valid()) flush();begin(null);}
        return true;
      },
      tap(target) {
        if (!enabled || sending || !allowed() || !visible(target) || blocked(target)) return false;
        if (capture?.target===target && valid()) {
          if (capture.paused) continueDraft(); else holdDraft();
        } else {
          if (valid()) flush();
          begin(target);
        }
        return true;
      },
      finishField(target) {
        if (!enabled || capture?.target!==target) return false;
        finishDraft(!!target.chat);
        return !!target.chat;
      }
    };
    button.onclick=toggle;indicator.onclick=()=>off();
    document.addEventListener('visibilitychange',()=>{if (document.hidden) off();});
    window.addEventListener('pagehide',()=>off());
    set();
    return {off, sync(){button.hidden=hint.hidden=!allowed();if (!allowed()||enabled && owner!==scope()) off();}};
  }
  window.MosesWakeVoice={mount,bind,tapChat:()=>controller?.tapChat()};
})();
