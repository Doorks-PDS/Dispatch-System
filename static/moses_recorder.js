// One media capture per device tab. Each stopped clip is transcribed once and
// kept locally for playback or an explicit retry until replaced or dismissed.
(() => {
  'use strict';
  let owner = null;
  const formats = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus'];
  const maxBytes = 24000000;
  function mount({button, textarea, status, controls, transmit, scope, active, idleLabel, readyLabel, beforeStart, onState, onTranscript, insertTranscript, explicitStopOnly=false, keepButton=false}) {
    const extra = document.createElement('span');
    extra.className = 'moses-clip-controls';
    const action = (label, fn) => {
      const b = document.createElement('button');
      b.type = 'button'; b.className = 'btn'; b.textContent = label; b.hidden = true;
      b.onclick = fn; extra.append(b); return b;
    };
    const listen = action('Play clip', () => {
      if (!player.paused) { player.pause(); return; }
      beforeStart?.();
      player.play().catch(() => { status.textContent = 'Could not play this recording on this device.'; });
    });
    const retry = action('Retry transcript', () => upload());
    const clear = action('Discard clip', () => reset());
    const player = document.createElement('audio');
    player.onplay = () => { listen.textContent = 'Pause clip'; };
    player.onpause = player.onended = () => { listen.textContent = 'Play clip'; };
    const file = document.createElement('input');
    file.type = 'file'; file.accept = 'audio/*,video/mp4,video/webm'; file.hidden = true;
    extra.append(file); controls.append(extra);
    const meter = document.createElement('span');
    meter.className = 'moses-recording-clock'; meter.hidden = true;
    meter.setAttribute('aria-hidden','true');
    extra.prepend(meter);
    let audioContext, frame;
    function stopMeter() {
      if (frame) cancelAnimationFrame(frame);
      frame = null;
      if (audioContext) audioContext.close().catch(() => {});
      audioContext = null;
      controls.style.removeProperty('--mic-level');
    }
    function startMeter(media) {
      if (!controls.classList.contains('moses-voice-inline') || !window.AudioContext ||
          window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      try {
        audioContext = new AudioContext();
        const analyser = audioContext.createAnalyser();
        analyser.fftSize = 256;
        audioContext.createMediaStreamSource(media).connect(analyser);
        const samples = new Uint8Array(analyser.fftSize);
        const update = () => {
          analyser.getByteTimeDomainData(samples);
          let peak = 0;
          for (const value of samples) peak = Math.max(peak, Math.abs(value - 128));
          controls.style.setProperty('--mic-level', String(Math.min(1, peak / 44)));
          frame = requestAnimationFrame(update);
        };
        update();
      } catch (_) { stopMeter(); }
    }
    let clock;
    if (!keepButton) button.classList.add('moses-mic-icon');
    const canRecord = !!(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
    let explicitlyStopped = false, sendAfterTranscript = null;
    let state = 'idle', token = 0, sessionScope, clip = null, url = '', stream = null;
    let recorder = null, controller = null, limitTimer, observer;
    const current = () => button.isConnected && scope() === sessionScope;
    const setState = value => {
      state = value;
      if (['idle','failed','requesting'].includes(value)) sendAfterTranscript = null;
      button.disabled = value === 'uploading' || value === 'stopping' || value === 'failed';
      const label = ({recording:'Stop recording', requesting:'Cancel microphone',
        stopping:'Finishing…', uploading:'Transcribing…'})[value] ||
        (canRecord ? (clip ? 'Record more' : idleLabel) : 'Choose audio clip');
      button.setAttribute('aria-label', label); button.title = label;
      button.dataset.captureState = value;
      if (!keepButton) button.replaceChildren();
      // The accessible label lives on the button. A text node creates a second grid track.
      clearInterval(clock);
      meter.hidden = value !== 'recording';
      if (!meter.hidden) {
        const started = Date.now();
        const tick = () => {
          const seconds = Math.floor((Date.now() - started) / 1000);
          meter.textContent = '● Recording ' + Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2,'0');
        };
        tick(); clock = setInterval(tick, 1000);
      }
      listen.hidden = !clip; retry.hidden = clear.hidden = value !== 'failed';
      onState?.(value);
    };
    const release = () => {
      stopMeter();
      clearTimeout(limitTimer);
      stream?.getTracks().forEach(track => track.stop()); stream = null;
      if (owner === stop) owner = null;
    };
    function dropClip() {
      player.pause(); player.removeAttribute('src');
      if (url) URL.revokeObjectURL(url);
      clip = null; url = ''; listen.textContent = 'Play clip';
    }
    function reset() {
      sendAfterTranscript = null;
      ++token;
      controller?.abort(); controller = null;
      if (recorder?.state === 'recording') recorder.stop();
      recorder = null; release(); dropClip(); observer?.disconnect(); observer = null;
      document.removeEventListener('visibilitychange', onVisibility);
      file.value = ''; status.textContent = ''; setState('idle');
    }
    function onVisibility() { if (document.hidden) { player.pause(); stop(); } }
    function watch() {
      if (observer) return;
      observer = new MutationObserver(() => {
        if (!current()) reset();
        else if (active && !active()) { player.pause(); stop(); }
      });
      observer.observe(document.body, {childList:true, subtree:true, attributes:true, attributeFilter:['data-platform','hidden']});
      document.addEventListener('visibilitychange', onVisibility);
    }
    async function upload() {
      if (!clip || state === 'uploading' || !current()) return;
      const generation = token;
      controller = new AbortController();
      setState('uploading'); status.textContent = 'Transcribing recording…';
      try {
        const result = await transmit(clip, controller.signal);
        if (generation !== token || !current()) return;
        if (!result?.text?.trim()) throw Error('No speech detected.');
        if (insertTranscript) insertTranscript(result.text.trim());
        else {
          const previous = textarea.value;
          textarea.value = previous + (previous && !/\s$/.test(previous) ? ' ' : '') + result.text.trim();
        }
        textarea.dispatchEvent(new Event('input', {bubbles:true}));
        setState('ready'); status.textContent = readyLabel;
        onTranscript?.(result.text.trim());
        const submit = sendAfterTranscript;
        sendAfterTranscript = null;
        if (submit && current() && (!active || active())) submit();
      } catch (e) {
        if (generation !== token || !current()) return;
        setState('failed'); status.textContent = (e.message || 'Transcription failed.') + ' Your clip is available here.';
      } finally {
        if (generation === token) controller = null;
      }
    }
    function accept(blob) {
      if (!blob.size || blob.size > maxBytes) {
        sendAfterTranscript = null;
        setState(clip ? 'ready' : 'idle');
        status.textContent = blob.size ? 'Use a shorter recording (under 24 MB).' : 'No audio captured. Tap record to try again.';
        return;
      }
      dropClip(); clip = blob; url = URL.createObjectURL(blob); player.src = url;
      upload();
    }
    function stop(explicit=false) {
      if (explicitStopOnly && explicit !== true) {
        reset();
        status.textContent = 'Recording canceled.';
        return;
      }
      explicitlyStopped = explicit === true;
      if (state === 'requesting') { ++token; release(); setState(clip ? 'ready' : 'idle'); status.textContent = 'Microphone stopped.'; }
      if (state === 'recording') {
        setState('stopping');
        if (recorder.state !== 'inactive') recorder.stop();
      }
    }
    function prepare() {
      if (owner && owner !== stop) owner();
      player.pause(); beforeStart?.(); sessionScope = scope(); watch();
    }
    async function start() {
      if (state === 'recording' || state === 'requesting') { stop(true); return; }
      if (button.disabled) return;
      prepare();
      if (!canRecord) { file.click(); return; }
      explicitlyStopped = false; owner = stop;
      const generation = ++token;
      setState('requesting'); status.textContent = 'Waiting for microphone permission…';
      try {
        const media = await navigator.mediaDevices.getUserMedia({audio:true});
        if (generation !== token || !current() || document.hidden || (active && !active())) {
          media.getTracks().forEach(track => track.stop());
          if (generation === token) reset();
          return;
        }
        stream = media;
        const mimeType = formats.find(type => MediaRecorder.isTypeSupported?.(type));
        const r = new MediaRecorder(media, mimeType ? {mimeType} : undefined);
        const chunks = []; let bytes = 0, failed = false;
        r.ondataavailable = ({data}) => {
          if (generation !== token || !data.size) return;
          chunks.push(data); bytes += data.size;
          if (bytes >= maxBytes * 0.9) stop();
        };
        r.onerror = () => { failed = true; stop(); };
        r.onstop = () => {
          if (generation !== token) return;
          release(); recorder = null;
          if (!current() || (explicitStopOnly && (!explicitlyStopped || failed))) { reset(); status.textContent='Recording interrupted. Tap the orb to try again.'; return; }
          if (failed && !chunks.length) { setState('idle'); status.textContent = 'Microphone interrupted. Tap record to try again.'; return; }
          accept(new Blob(chunks, {type:r.mimeType || chunks[0]?.type || mimeType}));
        };
        recorder = r; r.start(1000); setState('recording'); startMeter(media);
        status.textContent = explicitStopOnly ? 'Listening… Tap the orb to send.' : 'Recording. Tap Stop to transcribe.';
        limitTimer = setTimeout(stop, 5 * 60 * 1000);
      } catch (e) {
        if (generation !== token) return;
        release(); setState(clip ? 'ready' : 'idle');
        status.textContent = e.name === 'NotAllowedError'
          ? 'Allow microphone access in the site settings, then tap record again. You can also use keyboard dictation.'
          : 'Microphone unavailable. Check the device microphone or use keyboard dictation.';
      }
    }
    file.onchange = () => { const audio = file.files?.[0]; file.value = ''; if (audio && current()) accept(audio); };
    button.onclick = start;
    setState('idle');
    function finishForSend(submit) {
      if (!['recording','stopping','uploading'].includes(state)) return false;
      sendAfterTranscript ||= submit;
      if (state === 'recording') stop(true);
      return true;
    }
    return {start, stop, reset, finishForSend, pausePlayback:() => player.pause(),
      get busy() { return ['requesting','recording','stopping','uploading','failed'].includes(state); }};
  }
  window.MosesRecorder = {mount};
})();
