(() => {
  'use strict';
  function node(tag, label, cls) {
    const el=document.createElement(tag);
    if(label)el.textContent=label;
    if(cls)el.className=cls;
    if(tag==='button')el.type='button';
    return el;
  }
  const post=(api,url,body)=>api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  let dispatchDay, selectedOn, crewChannel='email';
  function officeDay() {
    return new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
  }
  function tomorrowAtOffice(today=officeDay()) {
    const tomorrow=new Date(today+'T12:00:00Z');
    tomorrow.setUTCDate(tomorrow.getUTCDate()+1);
    return tomorrow.toISOString().slice(0,10);
  }
  function reminderDay(value) {
    const today=officeDay();
    if(value) { dispatchDay=value; selectedOn=today; }
    if(!dispatchDay || selectedOn!==today) {
      dispatchDay=tomorrowAtOffice(today);selectedOn=today;
    }
    return dispatchDay;
  }
  const channelLabel = c => c === 'sms' ? 'Text' : 'Email';
  function counts(rows) {
    return ['email','sms'].map(c => {
      const n = rows.filter(r => r.channel === c).length;
      return n ? n + ' ' + channelLabel(c).toLowerCase() + (n === 1 ? '' : 's') : '';
    }).filter(Boolean).join(' and ');
  }
  function deliveryReview(rows, receipt=false) {
    const ready = rows.filter(r => r.status === 'Ready');
    const submitted = rows.filter(r => r.status === 'Submitted');
    const prior = rows.filter(r => r.status === 'Already submitted');
    const optIn = rows.filter(r => r.status === 'Text opt-in required');
    const issues = rows.filter(r => !['Ready','Submitted','Already submitted','Text opt-in required'].includes(r.status));
    const main = receipt ? submitted : ready;
    const reasons = [], recipients = [];
    const mixed = new Set(main.map(r=>r.channel)).size > 1;
    for (const channel of ['email','sms']) {
      const names = main.filter(r=>r.channel===channel).map(r=>r.employee).sort();
      if (names.length) recipients.push((mixed ? channelLabel(channel)+' · ' : '') + names.join(', '));
    }
    if (prior.length) reasons.push(counts(prior)+' previously submitted');
    if (optIn.length) reasons.push(optIn.length+' '+(optIn.length === 1 ? 'text needs' : 'texts need')+' opt-in');
    if (issues.length) reasons.push(counts(issues)+' to review');
    const canSend = !receipt && ready.length>0;
    let headline = 'Nothing ready to send', button = 'Nothing to send';
    if (receipt) {
      headline = main.length ? 'Submitted '+counts(main) : 'No new submissions confirmed';
      if (main.length) button='Submitted';
    } else if (canSend) {
      headline = 'Ready to send '+counts(ready);
      button = 'Send '+counts(ready);
    }
    return {ready, recipients, reasons, needsOptIn:optIn.length>0, headline, button, canSend};
  }
  function foldButton(label, content) {
    const button=node('button',label,'btn crew-fold');
    content.id ||= 'crew-'+crypto.randomUUID();
    button.setAttribute('aria-controls',content.id);
    function expand(open) {
      content.hidden=!open;
      button.setAttribute('aria-expanded',String(open));
    }
    expand(false);
    button.onclick=()=>expand(content.hidden);
    return button;
  }
  function reminders(api, getDay, getVisit, setDay) {
    const bulk = !getVisit;
    const host = node('div', '', 'pds-reminder-picker');
    const dialog = bulk ? node('dialog', '', 'crew-review-dialog') : null;
    const active = () => bulk ? dialog.open : !panel.hidden;
    const launch = node('button', bulk ? 'Review crew schedules' : 'Notify technicians', 'btn crew-review-launch');
    const panel = node('div', '', 'pds-reminder-composer');
    if (bulk) {
      dialog.setAttribute('aria-label', 'Review crew schedules');
      const head = node('header', '', 'crew-review-heading');
      const close = node('button', 'Close', 'btn');
      close.onclick = () => dialog.close();
      head.append(node('h3', 'Review crew schedules'), close);
      dialog.append(head, panel);
      launch.setAttribute('aria-haspopup', 'dialog');
      host.append(launch, dialog);
    } else {
      panel.hidden=true;
      panel.id='notify-'+crypto.randomUUID();
      launch.setAttribute('aria-controls',panel.id);
      launch.setAttribute('aria-expanded','false');
      host.append(launch,panel);
    }

    const form = node('fieldset');
    const options = node('div', '', 'reminder-options');
    const field = (name, control) => {
      const label = node('label', name, 'reminder-field');
      label.append(control);
      return label;
    };
    const date = node('input');
    date.type = 'date';
    date.value = getDay ? getDay() : reminderDay();
    date.setAttribute('aria-label', 'Crew reminder date');
    const channels=node('div','','crew-channel-picker');
    channels.setAttribute('role','group');channels.setAttribute('aria-label','Reminder delivery');
    let channel=bulk ? crewChannel : 'both';
    function setChannel(value) {
      channel=value;
      for(const btn of channels.children)btn.setAttribute('aria-pressed',String(btn.value===value));
    }
    for(const [label,value] of [['Email','email'],['Text','sms'],['Both','both']]){
      const btn=node('button',label,'btn');btn.value=value;
      btn.onclick=()=>{if(value===channel)return;setChannel(value);if(bulk)crewChannel=value;refreshView();};
      channels.append(btn);
    }
    setChannel(channel);
    if(bulk)options.append(field('Schedule date',date));
    options.append(channels);
    const summary=node('div','','crew-review-summary');
    summary.setAttribute('role','status');
    const delivery=node('section','','crew-review-delivery'),deliveryList=node('div');
    delivery.append(foldButton('Delivery status',deliveryList),deliveryList);
    const customize=node('section','','reminder-customize');
    const people=node('fieldset','','reminder-people');
    const audienceLabel=foldButton('Recipients & individual notes',people);
    customize.append(audienceLabel,people);
    const message=node('textarea');message.rows=2;message.maxLength=600;
    message.placeholder=bulk?'Note for everyone selected':'Note for this visit';
    const commonNote=field(bulk?'Message for everyone selected':'Message for the assigned crew',message);
    const visitsBox=node('section','','crew-stop-list');
    const preview=node('section','','reminder-preview'),examples=node('div');
    preview.append(foldButton('Preview messages',examples),examples);
    const actions = node('div', '', 'crew-review-actions');
    const send = node('button', 'Checking…', 'btn btn-orange');
    const refresh = node('button', 'Refresh', 'btn');
    send.disabled = true;
    actions.append(send, refresh);
    const rosterNotice=node('div','','crew-review-reasons');rosterNotice.setAttribute('role','status');rosterNotice.hidden=true;
    form.append(options,summary,rosterNotice,commonNote,visitsBox,customize,preview,delivery,actions);
    panel.append(form);

    let revision=0, timer, scopeKey, selected=null, roster=[], draft=null, sending=false;
    function scope() {
      return {day:getDay ? getDay() : date.value, ...(getVisit ? getVisit() : {})};
    }
    const personalNotes=new Map();
    const visitNotes=new Map();
    let shownRoster='',shownVisits='',groups=[];
    function payload() {
      const {day, job_id, visit_id} = scope();
      return {day, job_id, visit_id, channels:channel === 'both' ? ['email','sms'] : [channel],
        visit_notes:Object.fromEntries(groups.filter(g=>selected===null || g.people.some(id=>selected.has(id))).map(g=>[g.id,visitNotes.get(g.id)?.trim()]).filter(([,note])=>note)),
        recipient_ids:selected === null ? null : [...selected], quick_message:message.value.trim(),
        personal_notes:Object.fromEntries(roster.filter(p=>selected===null||selected.has(p.id)).map(p=>[p.id,personalNotes.get(p.id)?.trim()]).filter(([,note])=>note))};
    }
    function dayName(day) {
      return new Date(day+'T12:00:00Z').toLocaleDateString('en-US', {timeZone:'UTC',weekday:'short',month:'short',day:'numeric'});
    }
    function showVisits() {
      if(!bulk)return;
      const visible=groups.filter(g=>selected===null || g.people.some(id=>selected.has(id)));
      const names=new Map(roster.map(p=>[p.id,p.name]));
      const rows=visible.map(g=>[g,g.people.filter(id=>selected===null || selected.has(id)).map(id=>names.get(id)||id)]);
      const version=JSON.stringify(rows);
      if(version===shownVisits)return;
      shownVisits=version;
      visitsBox.replaceChildren();
      if(rows.length)visitsBox.append(node('h4','Notes by job'));
      for(const [g,crew] of rows){
        const card=node('article','','crew-stop-card'),caption=node('div','','crew-stop-info');
        caption.append(node('strong',[g.customer,g.number].filter(Boolean).join(' · ')||'Visit'),
          node('span',crew.join(' + ')));
        if(g.address)caption.append(node('small',g.address));
        const note=node('textarea');note.rows=2;note.maxLength=600;note.value=visitNotes.get(g.id)||'';
        note.setAttribute('aria-label','Visit note for '+g.customer+' '+g.number);
        const btn=foldButton(note.value?'Edit note':'Add note',note);
        note.oninput=()=>{visitNotes.set(g.id,note.value);btn.textContent=note.value.trim()?'Edit note':'Add note';queuePreview(240);};
        card.append(caption,btn,note);visitsBox.append(card);
      }
    }
    function showPeople(items) {
      const focused = document.activeElement?.dataset?.recipient;
      const chosen = selected === null ? new Set(items.map(p=>p.id)) : selected;
      audienceLabel.textContent = 'Recipients & individual notes (' + chosen.size + ')';
      const version=JSON.stringify(items.map(p=>[p.id,p.name,chosen.has(p.id)]));
      if(shownRoster===version)return;
      shownRoster=version;
      people.replaceChildren(node('legend', 'Assigned staff'));
      if (items.length > 1) {
        const all = items.every(p => chosen.has(p.id));
        const toggle = node('button', all ? 'Clear selection' : 'Select all', 'btn');
        toggle.onclick = () => { selected = all ? new Set() : null; showPeople(items); showVisits(); queuePreview(); };
        people.append(toggle);
      }
      for (const p of items) {
        const box=node('input');
        box.type='checkbox'; box.checked=chosen.has(p.id); box.dataset.recipient=p.id;
        const entry=node('div','','crew-person'),label=node('label');
        label.append(box,document.createTextNode(p.name));entry.append(label);people.append(entry);
        if(chosen.has(p.id)){
          const note=node('input');note.type='text';note.maxLength=600;note.className='input';
          note.setAttribute('aria-label','Note for '+p.name);note.placeholder='Individual note';note.value=personalNotes.get(p.id)||'';
          note.oninput=()=>{personalNotes.set(p.id,note.value);queuePreview(240);};entry.append(note);
        }
        box.onchange=()=>{
          selected = new Set(chosen);
          if (box.checked) selected.add(p.id); else selected.delete(p.id);
          showPeople(items); showVisits(); queuePreview();
        };
        if (focused === p.id) box.focus();
      }
    }
    function showResults(result, receipt) {
      const rows = result.results;
      const view = deliveryReview(rows, receipt);
      const headline = !rows.length && !receipt
        ? (selected?.size === 0 ? 'Select a technician' : 'No schedules to send for ' + dayName(result.day))
        : view.headline;
      summary.replaceChildren(node('strong', headline));
      for (const names of view.recipients) summary.append(node('div', names, 'crew-ready-names'));
      if (rows.some(r=>r.channel==='email')) {
        for (const r of rows.filter(r=>r.channel==='email' && !['Already submitted','Ready','Submitted'].includes(r.status))) {
          summary.append(node('div',r.employee+' · '+r.status,'crew-review-reasons'));
        }
        if (selected && selected.size < roster.length)
          summary.append(node('div','Selected '+selected.size+' of '+roster.length+' technicians.'));
      }
      if (view.reasons.length) summary.append(node('div', view.reasons.join(' · '), 'crew-review-reasons'));
      deliveryList.replaceChildren();
      if (rows.some(r=>r.submitted_at)) {
        deliveryList.append(node('p','Times shown are provider acceptance times.'));
      }
      if (view.needsOptIn) {
        const number = result.opt_in_number || 'the PDS texting number';
        deliveryList.append(node('p', 'For text reminders, technicians can text START to '+number+' and reply YES.'));
      }
      const groups = new Map();
      for (const row of rows) {
        const key = row.person_id || row.employee;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(row);
      }
      for (const group of [...groups.values()].sort((a,b)=>a[0].employee.localeCompare(b[0].employee))) {
        const line = node('div', '', 'crew-delivery-line');
        line.append(node('strong', group[0].employee));
        for (const r of group) {
          let text = channelLabel(r.channel) + ' · ' + r.status;
          if (r.submitted_at) {
            const stamp = new Date(r.submitted_at);
            if (!Number.isNaN(stamp.getTime())) text += ' · ' + stamp.toLocaleString('en-US',{timeZone:'America/Los_Angeles',month:'short',day:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'});
          }
          const item=node('div','','crew-channel-status');
          item.append(node('span',text));
          if (r.contact_label) item.append(node('small',r.contact_label));
          if (r.provider_reference) {
            const reference=node('div');
            const code=node('code',r.provider_reference);
            reference.append(foldButton('Provider reference',code),code);
            item.append(reference);
          }
          line.append(item);
        }
        deliveryList.append(line);
      }
      delivery.hidden = !rows.length;
      examples.replaceChildren();
      for (const row of view.ready) {
        const message=node('article','','crew-message'),body=node('pre',row.text);
        const btn=foldButton(row.employee+' · '+channelLabel(row.channel),body);
        message.append(btn,body);
        if(view.ready.length===1)btn.click();
        examples.append(message);
      }
      preview.hidden = !view.canSend;
      send.disabled = !view.canSend;
      send.textContent = view.button;
      return view.ready;
    }
    function invalidate(label) {
      clearTimeout(timer); draft=null;
      send.disabled=true; send.textContent='Nothing to send';
      delivery.hidden=true; preview.hidden=true;
      summary.textContent=label;
      return ++revision;
    }
    function reportError(error) {
      invalidate(error.message || String(error));
    }
    async function load(version) {
      const current=scope();
      if (current.error || !current.day) {summary.textContent=current.error || 'Choose a schedule date.'; return;}
      const data=payload();
      try {
        const result = await post(api,'/pds-schedule-notifications/staff/reminder-preview',data);
        if (version!==revision || !active()) return;
        roster=result.recipients;
        groups=result.visit_groups||[];
        showPeople(roster);showVisits();
        const ready=showResults(result,false);
        if (ready.length) {
          // Ticket and quick-note sends bind the exact staff shown in this review.
          if (data.recipient_ids===null && (data.job_id || data.quick_message || Object.keys(data.personal_notes).length || Object.keys(data.visit_notes).length)) data.recipient_ids=roster.map(p=>p.id);
          draft={...data,fingerprint:result.fingerprint,approved_deliveries:ready.map(r=>[r.person_id,r.channel])};
        }
      } catch (error) {if (version===revision && active()) reportError(error);}
    }
    function queuePreview(delay=0) {
      const version=invalidate('Checking schedules…');
      if (active() && !sending) timer=setTimeout(()=>load(version),delay);
    }
    // If the schedule changed, keep only the explicitly chosen people who are still assigned.
    async function refreshView() {
      if (!active() || sending || (selected===null && !visitNotes.size)) {queuePreview(); return;}
      const version=invalidate('Checking recipients…');
      const current=scope();
      if (current.error || !current.day) {summary.textContent=current.error || 'Choose a schedule date.';return;}
      try {
        const result=await post(api,'/pds-schedule-notifications/staff/reminder-preview',
          {...payload(),recipient_ids:null,quick_message:'',personal_notes:{},visit_notes:{}});
        if (version!==revision || !active()) return;
        if(selected)selected=new Set(result.recipients.filter(p=>selected.has(p.id)).map(p=>p.id));
        const previous=groups;
        groups=result.visit_groups||[];
        const currentIds=new Set(groups.map(g=>g.id));
        const changed=previous.filter(g=>visitNotes.get(g.id)?.trim() && !currentIds.has(g.id));
        if(changed.length){
          rosterNotice.hidden=false;
          rosterNotice.textContent='Crew or visit changed. Recheck notes for '+changed.map(g=>[g.customer,g.number].filter(Boolean).join(' ')).join(', ')+'.';
        }
        for(const id of visitNotes.keys())if(!currentIds.has(id))visitNotes.delete(id);
        queuePreview();
      } catch (error) {if (version===revision && active()) reportError(error);}
    }
    host.syncScope=()=>{
      const current=scope(), key=JSON.stringify(current);
      if (bulk) {
        if (getDay) date.value=current.day || '';
        const label=current.day===tomorrowAtOffice() ? 'Review tomorrow’s schedules' : 'Review crew schedules';
        launch.textContent=current.day ? label+' · '+dayName(current.day) : label;
      }
      if (key===scopeKey) return;
      scopeKey=key;selected=null;roster=[];groups=[];personalNotes.clear();visitNotes.clear();
      shownRoster='';shownVisits='';visitsBox.replaceChildren();message.value='';rosterNotice.hidden=true;
      for(const button of [audienceLabel,preview.firstChild,delivery.firstChild]){
        if(button.getAttribute('aria-expanded')==='true')button.click();
      }
      showPeople(roster);queuePreview();
    };
    host.refreshSchedule=()=>{if (JSON.stringify(scope())!==scopeKey) host.syncScope(); else refreshView();};
    function openReview() {
      if (bulk && !getDay) date.value=reminderDay();
      if (bulk) setChannel(crewChannel);
      host.refreshSchedule();
    }
    if (bulk) {
      launch.onclick=()=>{dialog.showModal();openReview();};
      dialog.onclose=()=>{if (!dialog.open) invalidate('');};
      host.syncScope();
    } else {
      launch.onclick=()=>{
        panel.hidden=!panel.hidden;launch.setAttribute('aria-expanded',String(!panel.hidden));
        if(panel.hidden)invalidate('');else openReview();
      };
    }
    date.onchange=()=>{
      if (date.value) {
        reminderDay(date.value);
        if (setDay) setDay(date.value);
      } else if (getDay) {
        date.value=getDay();
      }
      host.syncScope();
    };
    message.oninput=()=>queuePreview(220);
    refresh.onclick=refreshView;
    send.onclick=async()=>{
      if (sending || !draft || send.disabled) return;
      if (JSON.stringify(scope())!==scopeKey) {host.syncScope();return;}
      const approved=draft, version=invalidate('Submitting reminders…');
      sending=true;form.disabled=true;
      try {
        const result=await post(api,'/pds-schedule-notifications/staff/remind',approved);
        if (version===revision && active()) {
          if(result.results.length && result.results.every(row=>['Submitted','Already submitted'].includes(row.status))){
            personalNotes.clear();visitNotes.clear();message.value='';
            shownRoster='';shownVisits='';showPeople(roster);showVisits();
          }
          showResults(result,true);
        }
      } catch (error) {if (version===revision && active()) reportError(error);}
      finally {
        sending=false;form.disabled=false;
        if (version!==revision && active()) refreshView();
      }
    };
    return host;
  }
  function timecard(host,form,record,api) {
    const controls=node('div','','pds-day-reminders'),mic=node('button','','btn'),apply=node('button','Fill times','btn');
    const transcript=node('textarea','','input');transcript.rows=2;transcript.placeholder='Start, finish and lunch times';transcript.setAttribute('aria-label','Spoken time card');
    const status=node('small','','hint');status.setAttribute('role','status');
    const button=node('button','Moses','btn pds-moses-tool');
    button.type='button';button.title='Fill time card';
    host.id='moses-timecard-'+crypto.randomUUID();host.hidden=true;
    button.setAttribute('aria-controls',host.id);button.setAttribute('aria-expanded','false');
    const body=node('div','','pds-dictation-body');
    controls.append(mic,apply);body.append(controls,transcript,status);host.append(body);
    const recorder=record({button:mic,textarea:transcript,status,controls,action:apply,active:()=>host.isConnected && !host.hidden,idleLabel:'Dictate time card',readyLabel:'Record more',onState:mode=>{apply.disabled=!['idle','ready'].includes(mode);}});
    button.onclick=()=>{
      host.hidden=!host.hidden;button.setAttribute('aria-expanded',String(!host.hidden));
      if(host.hidden){recorder.stop();recorder.pausePlayback();}
    };
    apply.onclick=async()=>{
      if(!transcript.value.trim()){status.textContent='Record or enter your times first.';return;}
      apply.disabled=true;
      try{
        const result=await post(api,'/timecards/dictation',{transcript:transcript.value.trim()});
        if(!host.isConnected)return;
        const filled=[];
        for(const [key,v] of Object.entries(result.fields)){
          const field=form.querySelector('#tc_'+key);
          if(field){field.value=v;field.dispatchEvent(new Event('change',{bubbles:true}));filled.push(key.replaceAll('_',' '));}
        }
        status.textContent=filled.length?'Review '+filled.join(', ')+' before saving.':'Include AM, PM or a 24-hour time.';
      }catch(err){status.textContent=err.message;}finally{apply.disabled=false;}
    };
    return {button,clear(){recorder.reset();transcript.value='';status.textContent='';},get busy(){return recorder.busy;}};
  }
  async function scopes(host, forms, previous, source, jobId, api) {
    const path='/documents/estimate-tabs/'+encodeURIComponent(jobId);
    const fresh=()=>({id:crypto.randomUUID(),text:'',form_id:''});
    let data;
    try{data=await api(path);}catch(error){
      host.textContent=error.message;
      return ()=>{throw Error('Reopen the helper to load saved estimate drafts.');};
    }
    let revision=data.revision, index=Math.max(0,data.rows.findIndex(row=>row.id===previous?.id)), tracked=!!data.progress?.tracked;
    const issued=data.issued||{}, rows=data.rows.length?data.rows:[fresh()];
    const tabs=node('div','','pds-estimate-tabs'),title=node('label','Scope','label'),scope=node('textarea','','input');
    const note=node('small','','hint'),add=node('button','+ Estimate','btn'),save=node('button','Save drafts','btn');
    scope.rows=3;title.append(scope);
    const suggest=node('button','Suggest scopes from forms','btn');
    for(const button of [add,save,suggest])button.type='button';
    const count=node('input','','input');count.type='number';count.min=1;count.max=50;
    count.setAttribute('aria-label','Number of estimates required');
    const set=node('button','Set count','btn');set.type='button';
    const included=node('input');included.type='checkbox';
    const inclusion=node('label','Include this estimate in the total');inclusion.prepend(included);
    const progress=node('p','','hint');
    const controls=node('div','','doc-estimate-count');controls.append(count,set);
    const receipt=node('a','Open saved PDF');receipt.target='_blank';receipt.rel='noopener';
    host.replaceChildren(controls,progress,tabs,title,inclusion,receipt,add,save,suggest,note);
    function updateCount(){
      const active=rows.filter(row=>row.included!==false),sent=active.filter(row=>data.progress?.sent_by_id?.[row.id]).length;
      count.value=active.length;
      progress.textContent=active.length>1?sent+' of '+active.length+' estimates sent · '+(active.length-sent)+' remaining':'';
    }
    included.onchange=()=>{
      if(!included.checked && rows.filter(r=>r.included!==false).length===1){included.checked=true;note.textContent='Keep at least one estimate.';return;}
      rows[index].included=included.checked;tracked=true;draw();
    };
    set.onclick=()=>{
      const n=Number(count.value);
      if(!Number.isInteger(n)||n<1||n>50){note.textContent='Choose 1 to 50 estimates.';return;}
      while(rows.length<n)rows.push(fresh());
      const priority=row=>row.included===false?4:data.progress?.sent_by_id?.[row.id]?0:issued[row.id]?1:2;
      const keep=new Set([...rows].sort((a,b)=>priority(a)-priority(b)).slice(0,n).map(row=>row.id));
      rows.forEach(row=>row.included=keep.has(row.id));tracked=true;draw();
      persist().catch(e=>{note.textContent=e.message;});
    };
    const sourceChanged=()=>{rows[index].form_id=forms[Number(source.value.replace(/^idx:/,''))]?.id||'';if(!source.value)rows[index].form_id='';};
    source?.addEventListener('change',sourceChanged);
    function draw(){
      tabs.replaceChildren();
      rows.forEach((r,i)=>{const tab=node('button',issued[r.id]||'Estimate '+(i+1),'btn');
        if(r.included===false)tab.textContent+=' · Optional';
        else if(data.progress?.sent_by_id?.[r.id])tab.textContent+=' · Sent';
        else if(issued[r.id])tab.textContent+=' · Saved';tab.type='button';
        tab.setAttribute('aria-pressed',String(i===index));tab.onclick=()=>{index=i;draw();};tabs.append(tab);});
      scope.value=rows[index].text;scope.disabled=!!issued[rows[index].id];
      if(source && (rows[index].form_id||rows.length>1)){
        const j=forms.findIndex(f=>f.id && f.id===rows[index].form_id);source.value=j<0?'':(source.querySelector('option[value^="idx:"]')?'idx:':'')+j;
      }
      included.checked=rows[index].included!==false;inclusion.hidden=rows.length<=1;
      receipt.hidden=!issued[rows[index].id];if(!receipt.hidden)receipt.href='/documents/download/'+encodeURIComponent(issued[rows[index].id]+'.pdf')+'?inline=1';
      updateCount();
      add.disabled=rows.length>=50;suggest.hidden=!forms.length||rows.length<2||rows.length>12;
    }
    scope.oninput=()=>{rows[index].text=scope.value;note.textContent='';};
    add.onclick=()=>{tracked=true;rows.push(fresh());index=rows.length-1;draw();scope.focus();};
    let writing=false;
    async function persist(){
      if(writing)throw Error('Saving drafts. Try again when finished.');
      writing=true;save.disabled=true;
      try{const result=await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({revision,rows,tracked})});revision=result.revision;data.progress=result.progress;updateCount();note.textContent='Drafts saved.';document.dispatchEvent(new Event('pds-estimate-plan-changed'));}
      finally{writing=false;save.disabled=false;}
    }
    save.onclick=()=>persist().catch(e=>{note.textContent=e.message;});
    suggest.onclick=async()=>{suggest.disabled=true;try{
      const d=await post(api,'/moses-action-center/pds/jobs/'+encodeURIComponent(jobId)+'/scope-suggestions?count='+rows.length,{});
      d.rows.forEach((r,i)=>{if(rows[i]&&!rows[i].text&&!issued[rows[i].id]){rows[i].text=r.text;rows[i].form_id=forms[r.index]?.id||'';}});draw();
    }catch(e){note.textContent=e.message;}finally{suggest.disabled=false;}};
    draw();
    return async()=>{
      const row=rows[index];
      if(issued[row.id])throw Error('Estimate '+issued[row.id]+' is already saved. Open it in Documents to edit.');
      if(!row.text.trim() && rows.length===1 && !row.editor)return null;
      if(row.included===false)throw Error('Include this estimate before opening it.');
      if(!row.text.trim() && !row.editor && !tracked)throw Error('Enter the scope for this estimate.');
      await persist();
      const j=forms.findIndex(f=>f.id && f.id===row.form_id);
      return {rows,index,sourceIndex:j<0?null:j,persist};
    };
  }
  function stopOrder(value){
    const input=node('input','','input');input.type='number';input.min='1';input.max='99';input.step='1';input.placeholder='Optional';input.value=value||'';input.setAttribute('aria-label','Stop order');return input;
  }
  window.PdsWork617={foldButton,reminders,deliveryReview,reminderDay,timecard,scopes,stopOrder};
})();
