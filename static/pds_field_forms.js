/* Mobile controls shared by PDS completion and recommendation forms. */
(() => {
  'use strict';
  function parseTime(text, period) {
    const compact = String(text).trim().match(/^(\d{1,2})(\d{2})\s*([ap]\.?m\.?)?$/i);
    if (compact) text=compact[1]+":"+compact[2]+(compact[3]||"");
    const match = String(text).trim().match(/^(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?$/i);
    if (!match) return '';
    let hour = Number(match[1]);
    const minute = Number(match[2] || 0);
    const suffix = (match[3] || period || '').toUpperCase().replaceAll('.', '');
    if (minute > 59 || hour > 23) return '';
    if (suffix && hour >= 1 && hour <= 12) hour = hour % 12 + (suffix === 'PM' ? 12 : 0);
    else if (match[3] || (hour >= 1 && hour <= 12)) return '';
    return String(hour).padStart(2, '0') + ':' + String(minute).padStart(2, '0');
  }
  function roundedClock(time) {
    const minutes = (time.getHours() * 60 + time.getMinutes() + 15);
    const halfHours = Math.floor(minutes / 30) % 48;
    return String(Math.floor(halfHours / 2)).padStart(2, '0') + (halfHours % 2 ? ':30' : ':00');
  }

  function clock(original, label) {
    const host = document.createElement('div');
    host.className = 'pds-field-clock';
    const entry = document.createElement('input');
    entry.type = 'text';
    entry.inputMode = 'numeric';
    entry.className = 'input';
    entry.placeholder = '830';
    entry.autocomplete = 'off';
    entry.setAttribute('aria-label', label);
    const toggles = ['AM', 'PM'].map(period => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = period;
      button.setAttribute('aria-label', label + ' ' + period);
      button.onclick = () => { chosen = period; sync(); };
      return button;
    });
    const now = document.createElement('button');
    now.type = 'button';
    now.textContent = 'Now';
    now.setAttribute('aria-label', 'Use current time for ' + label);
    let chosen = '';
    const paint = () => toggles.forEach(b => b.setAttribute('aria-pressed', String(b.textContent === chosen)));
    function set(value) {
      if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(value)) return;
      const [h, m] = value.split(':');
      chosen = Number(h) >= 12 ? 'PM' : 'AM';
      entry.value = (Number(h) % 12 || 12) + ':' + m;
      sync();
    }
    function sync() {
      const value = parseTime(entry.value, chosen);
      original.value = value;
      original.dispatchEvent(new Event('change', {bubbles:true}));
      paint();
    }
    now.onclick = () => {
      set(roundedClock(new Date()));
    };
    entry.oninput = sync;
    entry.onblur = () => { if (original.value) set(original.value); };
    host.append(entry, ...toggles, now);
    const initial = original.value;
    original.type = 'hidden';
    original.after(host);
    if (initial) set(initial); else paint();
    return {set, entry};
  }

  // Only consider an explicit clock range. A labor duration or an estimate cannot supply visit times.
  function spokenRange(text) {
    const stamp = String.raw`(\d{1,2}(?::\d{2})?\s*(?:[ap]\.?\s*m\.?)?)`;
    const range = new RegExp(String.raw`(?:\b(?:from|arrived(?: at)?|started(?: at)?|time in(?: was| at)?)\s+|\b)` + stamp +
      String.raw`\s*(?:to|until|through|and(?=\s+\d)|[-–]|(?:,?\s*(?:and\s+)?(?:left|finished|time out)(?: was| at)?))\s*` + stamp + String.raw`(?![\d:]|\s*(?:hours?|minutes?)\b)`, 'gi');
    // Exclude future appointments, part-size ranges, and estimated labor from visit times.
    text = String(text).replace(/\b([ap])\.\s*m\.?/gi,'$1m');
    const matches = [...text.matchAll(range)].filter(hit => {
      const prior=text.slice(0,hit.index).split(/[!?.\n]/).pop();
      const after=text.slice(hit.index+hit[0].length);
      if (/^\s*(?:tomorrow|next (?:week|month|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday))\b/i.test(after)) return false;
      return !/\b(?:estimate[ds]?|tomorrow|schedule[ds]?|return(?:ing)?|recommend(?:ed)?|will (?:arrive|return))\b/i.test(prior);
    });
    if (matches.length !== 1) return null;
    const [start,end] = matches[0].slice(1).map(v => parseTime(v.replace(/\s/g,''),''));
    return start && end && start !== end ? [start,end] : null;
  }

  function sectionLinks(card, sections) {
    const nav = document.createElement('nav');
    nav.className = 'pds-field-sections';
    nav.setAttribute('aria-label', 'Field form sections');
    for (const [label,target] of sections) {
      if (!target) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = label;
      button.onclick = () => {
        target.scrollIntoView({block:'center'});
        target.focus({preventScroll:true});
      };
      nav.append(button);
    }
    card.prepend(nav);
  }

  function makeId() {
    if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID();
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6]&15)|64;
    bytes[8] = (bytes[8]&63)|128;
    const h = Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('');
    return [h.slice(0,8),h.slice(8,12),h.slice(12,16),h.slice(16,20),h.slice(20)].join('-');
  }
  function fileSelection(input) {
    const selected = [];
    const list = document.createElement('ul');
    list.className = 'pds-field-file-list';
    const label = document.createElement('label');
    const originals = document.createElement('input');
    originals.type = 'checkbox';
    label.append(originals, ' Keep original photo resolution');
    input.after(label,list);
    function refresh() {
      list.replaceChildren();
      selected.forEach(file => {
        const li = document.createElement('li');
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.textContent = 'Remove';
        remove.setAttribute('aria-label','Remove '+file.name);
        remove.onclick = () => { selected.splice(selected.indexOf(file),1); refresh(); };
        li.append(document.createTextNode(file.name+' '),remove);
        list.append(li);
      });
      label.hidden = !selected.length;
    }
    input.addEventListener('change', () => {
      for (const file of input.files || []) selected.push(file);
      input.value = '';
      refresh();
    });
    refresh();
    return {files:selected, originals};
  }
  async function optimize(file) {
    if (file.size < 600*1024 || !(/\.(?:jpe?g|heic|heif|webp)$/i.test(file.name) ||
          /^image\/(?:jpeg|heic|heif|webp)$/i.test(file.type))) return file;
    const url = URL.createObjectURL(file);
    const img = new Image();
    let canvas;
    try {
      await new Promise((ok,fail) => { img.onload=ok; img.onerror=fail; img.src=url; });
      const scale = Math.min(1,2560/Math.max(img.naturalWidth,img.naturalHeight));
      canvas = document.createElement('canvas');
      canvas.width = Math.max(1,Math.round(img.naturalWidth*scale));
      canvas.height = Math.max(1,Math.round(img.naturalHeight*scale));
      canvas.getContext('2d').drawImage(img,0,0,canvas.width,canvas.height);
      const blob = await new Promise(resolve => canvas.toBlob(resolve,'image/jpeg',0.86));
      if (!blob || blob.size > file.size*0.9) return file;
      const name = /\.jpe?g$/i.test(file.name) ? file.name : file.name.replace(/\.[^.]+$/,'')+'.jpg';
      return new File([blob],name,{type:'image/jpeg',lastModified:file.lastModified});
    } catch { return file; }
    finally { URL.revokeObjectURL(url); img.removeAttribute('src'); if (canvas) {canvas.width=0;canvas.height=0;} }
  }
  function send(url, entry, update) {
    return new Promise((resolve,reject) => {
      const xhr = new XMLHttpRequest();
      const payload = new FormData();
      payload.append('files',entry.prepared);
      xhr.open('POST',url);
      xhr.setRequestHeader('X-Photo-Request',entry.id);
      let idle;
      function ping() { clearTimeout(idle); idle=setTimeout(()=>xhr.abort(),90000); }
      xhr.upload.onprogress = e => {ping(); if(e.lengthComputable) update(Math.round(100*e.loaded/e.total));};
      xhr.onloadend = () => clearTimeout(idle);
      xhr.onerror = xhr.onabort = () => reject(new Error('Connection interrupted'));
      xhr.onload = () => {
        let response;
        try {response=JSON.parse(xhr.responseText);} catch {}
        if (xhr.status >= 200 && xhr.status < 300 && response?.files?.length === 1) resolve();
        else reject(new Error(response?.detail || (xhr.status===413?'File is too large':'Upload failed ('+xhr.status+')')));
      };
      ping();xhr.send(payload);
    });
  }
  function upload(jobId,formId,files,keepOriginals=false) {
    const entries = Array.from(files,file=>({file,name:file.name,id:makeId(),state:'Waiting',prepared:null}));
    if (!entries.length) return Promise.resolve(true);
    const panel = document.createElement('section');
    panel.className = 'pds-field-transfer';
    const headline = document.createElement('strong');
    headline.setAttribute('role','status');
    const detail = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = 'File details';
    const list=document.createElement('ul');
    for (const entry of entries) {
      entry.row=document.createElement('li');
      entry.row.textContent=entry.name+' — Waiting';
      list.append(entry.row);
    }
    detail.append(summary,list);
    const retry = document.createElement('button');
    retry.type='button';retry.textContent='Retry missing files';retry.hidden=true;
    const close = document.createElement('button');
    close.type='button';close.hidden=true;close.textContent='Dismiss';
    panel.append(headline,detail,retry,close);
    let dock = document.getElementById('pds-field-transfers');
    if (!dock) {dock=document.createElement('aside');dock.id='pds-field-transfers';document.body.append(dock);}
    dock.append(panel);
    const leave = event=>{event.preventDefault();event.returnValue='';};
    window.addEventListener('beforeunload',leave);
    function status(entry,state) {entry.state=state;entry.row.textContent=entry.name+' — '+state;}
    function progress() {
      const done=entries.filter(e=>e.state==='Attached').length;
      headline.textContent='Form saved · '+done+' of '+entries.length+' files attached';
    }
    async function run() {
      retry.hidden=true;close.hidden=true;
      let preparation=Promise.resolve();
      const todo=entries.filter(e=>e.state!=='Attached');
      async function worker() {
        while(todo.length) {
          const entry=todo.shift();
          try {
            if (!entry.prepared) {
              const prepare=preparation.then(async()=>{
                status(entry,'Preparing');
                entry.prepared=keepOriginals?entry.file:await optimize(entry.file);
              });
              preparation=prepare.catch(()=>{});
              await prepare;
            }
            status(entry,'Uploading');
            await send('/calendar/jobs/'+encodeURIComponent(jobId)+'/completion/'+encodeURIComponent(formId)+'/attachments',
                       entry,n=>status(entry,n===100?'Saving on server':n+'% uploaded'));
            status(entry,'Attached');
            entry.file=null;entry.prepared=null;
          } catch(error) {status(entry,error.message || 'Upload interrupted');}
          progress();
        }
      }
      progress();
      await Promise.all([worker(),worker()]);
      const done=entries.every(e=>e.state==='Attached');
      close.hidden=false;
      if(done) {
        window.removeEventListener('beforeunload',leave);
        setTimeout(()=>panel.remove(),6000);
      } else {
        retry.hidden=false;detail.open=true;
        headline.textContent+=' · Keep this page open to retry';
      }
      window.dispatchEvent(new CustomEvent('pds-field-files-saved',{detail:{jobId,formId}}));
      return done;
    }
    close.onclick=()=>{
      if (!retry.hidden && !window.confirm('Stop retrying the missing files? You can add them from the saved form later.')) return;
      window.removeEventListener('beforeunload',leave);panel.remove();
    };
    retry.onclick=run;
    return run();
  }
  function recommendedTime(words){
    const count=String.raw`(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|an?)`;
    const duration=new RegExp(String.raw`\b(?:(?:half (?:an? )?hour|(?:a )?half[- ]hour|(?:a )?quarter (?:of )?an hour)|${count}(?:\s*(?:to|[-–])\s*${count})?\s*(?:hours?|hrs?|minutes?|mins?)(?: and a half)?)(?!\w)`,'gi');
    const durations=new Set();
    for(const clause of words.split(/(?<!\d)[.!?;\n]|[.!?;\n](?!\d)/)){
      for(const hit of clause.matchAll(duration)){
        const before=clause.slice(0,hit.index).trim(),after=clause.slice(hit.index+hit[0].length).trim();
        const cue=/\b(?:allow|allot|budget|quote|estimate|recommend|put|need(?:s)?|(?:will|would|should|could) take|going to take|time (?:needed|required)|labor(?: time)?|plan (?:on|for)|figure(?: on)?|give (?:it|us))\b[^,.;!?]{0,42}$/i;
        const past=/\b(?:spent|took|wait(?:ed|ing)|worked|was there|were there|on[- ]site for|already|ago)\b/i;
        const standalone=!before.replace(/^(?:about|approximately|roughly|another|around|maybe)\b/i,'').trim();
        if(!cue.test(before)&&!(standalone&&!past.test(after))&&!/^\s*(?:of (?:shop |field )?labor|for (?:the |a )?(?:return|repair|install)|should (?:do|cover) it)\b/i.test(after))continue;
        if(past.test(before.split(/(?:,|\bbut\b)/i).at(-1))&&!cue.test(before.split(/(?:,|\bbut\b)/i).at(-1)))continue;
        const names={a:'1',an:'1',one:'1',two:'2',three:'3',four:'4',five:'5',six:'6',seven:'7',eight:'8',nine:'9',ten:'10',eleven:'11',twelve:'12'};
        let value=hit[0].toLowerCase();
        if(/half.*hour/.test(value))value='0.5 hours';
        else if(value.includes('quarter'))value='0.25 hours';
        else if(/^(?:an?|one|1) hour and a half$/.test(value))value='1.5 hours';
        else value=value.replace(/\b(?:an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b/g,w=>names[w]);
        const crew=(before+' '+after).match(/\b(?:two|2|one|1|single)\s+(?:tech(?:nician)?s?|men|guys?)\b|\b(?:two[- ]person )?crew\b/i);
        durations.add(value+(crew?' · '+crew[0]:''));
      }
    }
    return durations.size===1?[...durations][0]:'';
  }

  function bindRecommendedTime(transcript,field){
    let automatic='',edited=false;
    field.addEventListener('input',()=>{edited=true;});
    const sync=()=>{
      if(edited||field.value!==automatic)return;
      automatic=recommendedTime(transcript.value);field.value=automatic;
    };
    transcript.addEventListener('input',sync);
    return sync;
  }

  function bindNarrative(transcript, field) {
    let previous='', prefix=field.value.trim(), written=field.value, canOrganize=true;
    const write=text=>{
      field.value=text;
      written=text;
      field.dispatchEvent(new Event('input',{bubbles:true}));
    };
    function sync(){
      const text=transcript.value.trim();
      if(!text || text===previous)return;
      let addition=text;
      if(field.value!==written || !canOrganize){
        prefix=field.value.trim();
        if(previous && !text.startsWith(previous)){previous=text;canOrganize=false;return;}
        addition=text.slice(previous.length).trim();
        if(previous)canOrganize=false;
      }
      if(addition)write([prefix,addition].filter(Boolean).join('\n\n'));
      previous=text;
    }
    transcript.addEventListener('input',sync);
    return {sync,organize(source,text){
      if(text && source===transcript.value.trim() && canOrganize && field.value===written)
        write([prefix,text].filter(Boolean).join('\n\n'));
    }};
  }
  const api={recommendedTime,bindRecommendedTime,bindNarrative,clock,roundedClock,parseTime,spokenRange,sectionLinks,fileSelection,upload,makeId};
  if(typeof module!=='undefined' && module.exports) module.exports=api;
  else window.PdsFieldForms=api;
})();
