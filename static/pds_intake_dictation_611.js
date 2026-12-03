/* PDS dispatch intake dictation. Speech is handled by the user's browser.
   Only finalized text is appended; this module never reads with AI or saves. */
(function (root) {
  'use strict';
  const mounted = new WeakMap();
  let nextId = 0;
  let activeController = null;
  const FALLBACK = 'Use your keyboard microphone or type in the notes box.';
  const ERRORS = {
    'not-allowed': 'Microphone access was not allowed. Enable it in your browser’s site settings to use Dictate.',
    'service-not-allowed': 'Speech recognition is unavailable in this browser.',
    'audio-capture': 'No working microphone was found.',
    'network': 'Speech recognition could not connect. Check your internet connection.',
    'no-speech': 'No speech was detected. Tap Dictate and try again.',
    'language-not-supported': 'English dictation is unavailable in this browser.',
    'aborted': 'Dictation stopped.'
  };

  function mount({host, textarea, readButton} = {}) {
    if (!host || !textarea || !readButton) return null;
    if (mounted.has(host)) return mounted.get(host);
    const doc = host.ownerDocument;
    const Speech = root.SpeechRecognition || root.webkitSpeechRecognition;
    const supported = Boolean(Speech) && root.isSecureContext !== false;
    const limit = Math.min(textarea.maxLength > 0 ? textarea.maxLength : 30000, 30000);
    const controls = doc.createElement('div');
    controls.className = 'pds-intake-dictation';
    const button = doc.createElement('button');
    button.type = 'button';
    button.className = 'btn pds-intake-dictation-button';
    button.setAttribute('aria-pressed', 'false');
    button.setAttribute('aria-label', 'Dictate notes to Moses intake');
    button.title = 'Speech is handled by your browser and may use its speech service. PDS does not save an audio recording.';
    const icon = doc.createElement('span');
    icon.className = 'pds-intake-dictation-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = '<svg viewBox="0 0 24 24" focusable="false"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M8 22h8"/></svg>';
    const label = doc.createElement('span');
    label.textContent = 'Dictate';
    button.append(icon, label);
    const hint = doc.createElement('span');
    hint.className = 'pds-intake-dictation-help';
    hint.textContent = 'Speak your notes, then review the text before Read with AI.';
    const status = doc.createElement('p');
    status.id = 'pds-intake-voice-status-' + (++nextId);
    status.className = 'pds-intake-dictation-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    status.setAttribute('aria-atomic', 'true');
    status.hidden = true;
    button.setAttribute('aria-describedby', status.id);
    const interim = doc.createElement('p');
    interim.className = 'pds-intake-dictation-interim';
    interim.hidden = true;
    controls.append(button, hint, status, interim);
    textarea.insertAdjacentElement('afterend', controls);

    let current = null;
    let destroyed = false;
    const details = host.tagName === 'DETAILS' ? host : host.closest('details');
    const say = (text) => { status.textContent = text; status.hidden = !text; };
    const overflow = () => textarea.value.length > limit;
    const overLimitMessage = () => 'These notes exceed ' + limit.toLocaleString('en-US') + ' characters. Shorten the text before Read with AI.';
    const paint = () => {
      const busy = Boolean(current);
      const finishing = current?.phase === 'stopping';
      label.textContent = finishing ? 'Finishing…' : (busy ? 'Stop' : 'Dictate');
      button.disabled = !supported || finishing || (!busy && (overflow() || readButton.disabled));
      button.setAttribute('aria-pressed', String(busy));
      button.setAttribute('aria-label', busy ? 'Stop dictating notes' : 'Dictate notes to Moses intake');
      controls.classList.toggle('is-listening', busy);
    };
    const valid = session => !destroyed && current === session && !session.ended;
    const clearInterim = () => { interim.textContent = ''; interim.hidden = true; };

    function finish(session, complete, reason, message) {
      if (session.ended) return;
      session.ended = true;
      root.clearTimeout(session.stopTimer);
      root.clearTimeout(session.startTimer);
      const changed = session.stopText !== null && textarea.value !== session.stopText;
      if (current === session) current = null;
      if (activeController === controller) activeController = null;
      clearInterim();
      if (!destroyed) {
        say(overflow() ? overLimitMessage() : message);
        paint();
      }
      session.resolve({complete: complete && !overflow(), changed, text: textarea.value, reason: overflow() ? 'too-long' : reason});
    }

    function cancel(reason = 'closed', message = 'Dictation stopped. Your added text is still in the notes box.') {
      const session = current;
      if (!session) return;
      // Detach first so late browser results cannot refill a closed/replaced form.
      finish(session, false, reason, message);
      try { session.recognition.abort(); } catch (_error) {}
    }

    function appendFinal(session, text) {
      const value = String(text || '').trim();
      if (!value) return;
      const selected = doc.activeElement === textarea;
      const selection = selected ? [textarea.selectionStart, textarea.selectionEnd, textarea.selectionDirection] : null;
      const scrollTop = textarea.scrollTop;
      const before = textarea.value;
      textarea.value = before + (before && !/\s$/.test(before) ? ' ' : '') + value;
      session.added = true;
      textarea.dispatchEvent(new root.Event('input', {bubbles: true}));
      if (selection) textarea.setSelectionRange(...selection);
      textarea.scrollTop = scrollTop;
    }

    function start() {
      if (destroyed || !supported || !host.isConnected || host.closest('[hidden]') || (details && !details.open)) return;
      if (readButton.disabled) { say('Wait for Moses to finish reading before adding more dictation.'); return; }
      if (overflow()) { say(overLimitMessage()); paint(); return; }
      if (current) { void stop(); return; }
      // A second intake cannot leave another intake microphone running.
      if (activeController && activeController !== controller) activeController.cancel('another-intake');
      let recognition;
      try { recognition = new Speech(); }
      catch (_error) { say('Unable to start dictation. ' + FALLBACK); return; }
      const session = {recognition, phase: 'starting', ended: false, added: false,
        seen: new Set(), stopText: null, stopTimer: null, startTimer: null, resolve: null};
      session.done = new Promise(resolve => { session.resolve = resolve; });
      current = session;
      activeController = controller;
      recognition.lang = 'en-US';
      recognition.continuous = !/Android/i.test(root.navigator?.userAgent || '');
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;
      recognition.onstart = () => {
        if (!valid(session)) return;
        root.clearTimeout(session.startTimer);
        if (session.phase !== 'stopping') {
          session.phase = 'listening';
          say('Listening… speak the customer, service location, and work needed.');
          paint();
        }
      };
      recognition.onresult = event => {
        if (!valid(session)) return;
        const pending = [];
        for (let index = 0; index < event.results.length; index++) {
          const result = event.results[index];
          const text = String(result?.[0]?.transcript || '').trim();
          if (result?.isFinal) {
            // Final results are stable for the session. Browsers can repeat them.
            if (!session.seen.has(index)) {
              session.seen.add(index);
              appendFinal(session, text);
            }
          } else if (text) pending.push(text);
        }
        interim.textContent = pending.length ? 'Hearing: ' + pending.join(' ') : '';
        interim.hidden = !pending.length;
        if (overflow()) {
          say(overLimitMessage());
          void stop();
        }
      };
      recognition.onerror = event => {
        if (!valid(session)) return;
        const code = String(event.error || 'unknown');
        const message = (ERRORS[code] || 'Dictation could not finish.') + ' Your existing text is preserved. ' + FALLBACK;
        finish(session, false, code, message);
        try { recognition.abort(); } catch (_error) {}
      };
      recognition.onend = () => {
        if (!valid(session)) return;
        finish(session, true, 'ended', session.added
          ? 'Dictation added. Review the text, then select Read with AI.'
          : 'No speech was added. Tap Dictate to try again, or type your notes.');
      };
      paint();
      say('Starting microphone… allow access if your browser asks.');
      try {
        recognition.start();
        if (valid(session) && session.phase === 'starting') {
          session.startTimer = root.setTimeout(() => {
            if (!valid(session)) return;
            finish(session, false, 'start-timeout', 'The microphone did not start. Check site permissions or use your keyboard microphone.');
            try { recognition.abort(); } catch (_error) {}
          }, 25000);
        }
      } catch (_error) {
        finish(session, false, 'start-failed', 'Unable to start dictation. Your existing text is preserved. ' + FALLBACK);
        try { recognition.abort(); } catch (_ignored) {}
      }
    }

    function stop() {
      const session = current;
      if (!session) return Promise.resolve({complete: !overflow(), changed: false, text: textarea.value, reason: overflow() ? 'too-long' : 'idle'});
      if (session.phase === 'stopping') return session.done;
      session.stopText = textarea.value;
      session.phase = 'stopping';
      root.clearTimeout(session.startTimer);
      say(overflow() ? overLimitMessage() : 'Finishing dictation…');
      paint();
      session.stopTimer = root.setTimeout(() => {
        if (!valid(session)) return;
        finish(session, false, 'stop-timeout', 'Dictation could not finish. Review the text for a missing final phrase before trying Read with AI again.');
        try { session.recognition.abort(); } catch (_error) {}
      }, 4500);
      try { session.recognition.stop(); }
      catch (_error) {
        finish(session, false, 'stop-failed', 'Dictation could not finish. Review the text, then try Read with AI again.');
        try { session.recognition.abort(); } catch (_ignored) {}
      }
      return session.done;
    }

    root.MosesWakeVoice?.bind({button,textarea,status,action:readButton,active:()=>!destroyed && (!details || details.open)});
    const onClick = () => { if (current) void stop(); else start(); };
    const onToggle = () => { if (!details.open) cancel('collapsed'); };
    const onHidden = () => { if (doc.hidden) cancel('page-hidden'); };
    const onPageHide = () => cancel('page-hidden');
    const onInput = () => { if (!current) paint(); };
    button.addEventListener('click', onClick);
    textarea.addEventListener('input', onInput);
    details?.addEventListener('toggle', onToggle);
    doc.addEventListener('visibilitychange', onHidden);
    root.addEventListener('pagehide', onPageHide);
    const observer = new root.MutationObserver(records => {
      if (!host.isConnected) { destroy(); return; }
      if (host.closest('[hidden]')) cancel('hidden');
      if (records.some(record => record.target === readButton && record.attributeName === 'disabled')) paint();
    });
    observer.observe(doc.documentElement, {childList: true, subtree: true, attributes: true, attributeFilter: ['hidden', 'disabled']});

    function destroy() {
      if (destroyed) return;
      destroyed = true;
      cancel('closed');
      observer.disconnect();
      button.removeEventListener('click', onClick);
      textarea.removeEventListener('input', onInput);
      details?.removeEventListener('toggle', onToggle);
      doc.removeEventListener('visibilitychange', onHidden);
      root.removeEventListener('pagehide', onPageHide);
      mounted.delete(host);
      controls.remove();
    }

    const controller = {stop, destroy, cancel, supported};
    mounted.set(host, controller);
    if (!supported) {
      hint.textContent = 'Dictation is unavailable in this browser. ' + FALLBACK;
      button.title = hint.textContent;
    }
    paint();
    return controller;
  }

  root.PDSIntakeDictation = {mount};
})(window);
