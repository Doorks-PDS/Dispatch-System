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
  function reminders(api, getDay, getVisit, setDay) {
    const bulk = !getVisit;
    const host = node(bulk ? 'div' : 'details', '', 'pds-reminder-picker');
    const dialog = bulk ? node('dialog', '', 'crew-review-dialog') : null;
    const active = () => bulk ? dialog.open : host.open;
    const launch = bulk ? node('button', 'Review crew schedules', 'btn crew-review-launch') : null;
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
      host.append(node('summary', 'Staff reminder', 'btn'), panel);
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
    const channels = node('select');
    channels.setAttribute('aria-label', 'Reminder delivery');
    for (const [label, value] of [['Email','email'], ['Text','sms'], ['Email + text','both']])
      channels.add(new Option(label, value));
    channels.value = bulk ? crewChannel : 'both';
    if (bulk) options.append(field('Schedule date', date));
    options.append(field('Send by', channels));

    const summary = node('div', '', 'crew-review-summary');
    summary.setAttribute('role','status');
    const delivery = node('details', '', 'crew-review-delivery');
    const deliveryList = node('div');
    delivery.append(node('summary', 'Delivery details'), deliveryList);
    const customize = node('details', '', 'reminder-customize');
    const audienceLabel = node('summary', 'Recipients & quick note');
    const people = node('fieldset', '', 'reminder-people');
    const message = node('textarea');
    message.rows = 1;
    message.maxLength = 600;
    message.placeholder = 'Pick up the hinges at the shop before your first stop.';
    customize.append(audienceLabel, people, field('Quick note (optional)', message));
    const preview = node('details', '', 'reminder-preview');
    const examples = node('div');
    preview.append(node('summary', 'Preview messages'), examples);
    const actions = node('div', '', 'crew-review-actions');
    const send = node('button', 'Checking…', 'btn btn-orange');
    const refresh = node('button', 'Refresh', 'btn');
    send.disabled = true;
    actions.append(send, refresh);
    form.append(options, summary, delivery, customize, preview, actions);
    panel.append(form);

    let revision=0, timer, scopeKey, selected=null, roster=[], draft=null, sending=false;
    function scope() {
      return {day:getDay ? getDay() : date.value, ...(getVisit ? getVisit() : {})};
    }
    function payload() {
      const {day, job_id, visit_id} = scope();
      return {day, job_id, visit_id, channels:channels.value === 'both' ? ['email','sms'] : [channels.value],
        recipient_ids:selected === null ? null : [...selected], quick_message:message.value.trim()};
    }
    function dayName(day) {
      return new Date(day+'T12:00:00Z').toLocaleDateString('en-US', {timeZone:'UTC',weekday:'short',month:'short',day:'numeric'});
    }
    function showPeople(items) {
      const focused = document.activeElement?.dataset?.recipient;
      const chosen = selected === null ? new Set(items.map(p=>p.id)) : selected;
      audienceLabel.textContent = 'Recipients (' + chosen.size + ') & quick note';
      people.replaceChildren(node('legend', 'Assigned staff'));
      if (items.length > 1) {
        const all = items.every(p => chosen.has(p.id));
        const toggle = node('button', all ? 'Clear selection' : 'Select all', 'btn');
        toggle.onclick = () => { selected = all ? new Set() : null; showPeople(items); queuePreview(); };
        people.append(toggle);
      }
      for (const p of items) {
        const box=node('input');
        box.type='checkbox'; box.checked=chosen.has(p.id); box.dataset.recipient=p.id;
        const label=node('label'); label.append(box, document.createTextNode(p.name)); people.append(label);
        box.onchange=()=>{
          selected = new Set(chosen);
          if (box.checked) selected.add(p.id); else selected.delete(p.id);
          showPeople(items); queuePreview();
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
        summary.append(node('div','Each technician receives their own schedule. Reception receives a copy.'));
        for (const r of rows.filter(r=>r.channel==='email' && !['Already submitted','Ready','Submitted'].includes(r.status))) {
          summary.append(node('div',r.employee+' · '+r.status,'crew-review-reasons'));
        }
        if (selected && selected.size < roster.length)
          summary.append(node('div','Selected '+selected.size+' of '+roster.length+' technicians.'));
      }
      if (view.reasons.length) summary.append(node('div', view.reasons.join(' · '), 'crew-review-reasons'));
      deliveryList.replaceChildren();
      if (rows.some(r=>r.submitted_at)) {
        deliveryList.append(node('p','Submission times show when the provider accepted a reminder. Inbox and handset delivery are unconfirmed.'));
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
            const reference=node('details');
            reference.append(node('summary','Provider reference'),node('code',r.provider_reference));
            item.append(reference);
          }
          line.append(item);
        }
        deliveryList.append(line);
      }
      delivery.hidden = !rows.length;
      examples.replaceChildren();
      for (const row of view.ready) examples.append(node('strong',row.employee+' · '+channelLabel(row.channel)), node('pre',row.text));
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
        showPeople(roster);
        const ready=showResults(result,false);
        if (ready.length) {
          // Ticket and quick-note sends bind the exact staff shown in this review.
          if (data.recipient_ids===null && (data.job_id || data.quick_message)) data.recipient_ids=roster.map(p=>p.id);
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
      if (selected===null || !active() || sending) {queuePreview(); return;}
      const version=invalidate('Checking recipients…');
      const current=scope();
      if (current.error || !current.day) {summary.textContent=current.error || 'Choose a schedule date.';return;}
      try {
        const result=await post(api,'/pds-schedule-notifications/staff/reminder-preview',
          {...payload(),recipient_ids:null,quick_message:''});
        if (version!==revision || !active()) return;
        selected=new Set(result.recipients.filter(p=>selected.has(p.id)).map(p=>p.id));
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
      scopeKey=key;selected=null;roster=[];message.value='';customize.open=false;preview.open=false;delivery.open=false;
      showPeople(roster);queuePreview();
    };
    host.refreshSchedule=()=>{if (JSON.stringify(scope())!==scopeKey) host.syncScope(); else refreshView();};
    function openReview() {
      if (bulk && !getDay) date.value=reminderDay();
      if (bulk) channels.value=crewChannel;
      host.refreshSchedule();
    }
    if (bulk) {
      launch.onclick=()=>{dialog.showModal();openReview();};
      dialog.onclose=()=>{if (!dialog.open) invalidate('');};
      host.syncScope();
    } else {
      host.ontoggle=()=>{if(host.open) openReview(); else invalidate('');};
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
    channels.onchange=()=>{if (bulk) crewChannel=channels.value; refreshView();};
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
          if (result.results.some(row=>row.status==='Submitted')) message.value='';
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
    const summary=node('summary','Moses · Dictate time card');
    const body=node('div','','pds-dictation-body');
    controls.append(mic,apply);body.append(controls,transcript,status);host.append(summary,body);
    const recorder=record({button:mic,textarea:transcript,status,controls,action:apply,active:()=>host.isConnected && host.open,idleLabel:'Dictate time card',readyLabel:'Record more',onState:mode=>{apply.disabled=!['idle','ready'].includes(mode);}});
    host.addEventListener('toggle',()=>{if(!host.open){recorder.stop();recorder.pausePlayback();}});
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
    return {clear(){recorder.reset();transcript.value='';status.textContent='';},get busy(){return recorder.busy;}};
  }
  function scopes(host, forms, previous, source, jobId, api) {
    let index=previous?.index||0;
    const rows=(previous?.rows||[{text:'',index:null}]).map(r=>({...r}));
    const label=node('label','Estimates ','label'),count=node('input','','input');count.type='number';count.min='1';count.max='50';count.value=String(rows.length);count.disabled=index>0;
    label.append(count);const list=node('div','','pds-scope-list');host.append(label,list);
    function draw(){
      list.replaceChildren();if(rows.length<2)return;
      list.append(node('strong','Estimate '+(index+1)+' of '+rows.length));
      rows.forEach((row,i)=>{
        const wrap=node('label','Scope '+(i+1),'label'),field=node('textarea','','input');field.rows=2;field.value=row.text;field.disabled=i<index;field.oninput=()=>row.text=field.value;
        wrap.append(field);
        if(forms.length>1){const pick=node('select','','input');pick.setAttribute('aria-label','Source for scope '+(i+1));
          pick.add(new Option('Choose source form',''));forms.forEach((f,j)=>pick.add(new Option('Form '+(j+1)+(f.door_location?' · '+f.door_location:''),String(j))));
          pick.value=row.index==null?'':String(row.index);pick.disabled=i<index;pick.onchange=()=>{row.index=pick.value===''?null:Number(pick.value);if(i===index&&row.index!==null)source.value=pick.value;};wrap.append(pick);}
        list.append(wrap);
      });
      if(!index && jobId && forms.length && rows.length<=12){
        const suggest=node('button','Suggest scopes from forms','btn'),msg=node('small','','hint');
        suggest.onclick=async()=>{suggest.disabled=true;try{const data=await post(api,'/moses-action-center/pds/jobs/'+encodeURIComponent(jobId)+'/scope-suggestions?count='+rows.length,{});
          if(!suggest.isConnected)return;
          if(data.rows.length!==rows.length){msg.textContent='Enter the scope for each estimate.';return;}
          data.rows.forEach((r,i)=>{if(!rows[i].text.trim())Object.assign(rows[i],r);});draw();
        }catch(err){msg.textContent=err.message;}finally{suggest.disabled=false;}};
        list.append(suggest,msg);
      }
    }
    count.onchange=()=>{const n=Math.min(50,Math.max(1,Math.floor(Number(count.value)||1)));count.value=String(n);while(rows.length<n)rows.push({text:'',index:forms.length===1?0:null});rows.length=n;draw();};draw();
    return ()=> rows.length===1?null:{index,rows:rows.map(r=>({...r,text:r.text.trim()}))};
  }
  function stopOrder(value){
    const input=node('input','','input');input.type='number';input.min='1';input.max='99';input.step='1';input.placeholder='Optional';input.value=value||'';input.setAttribute('aria-label','Stop order');return input;
  }
  window.PdsWork617={reminders,deliveryReview,reminderDay,timecard,scopes,stopOrder};
})();
