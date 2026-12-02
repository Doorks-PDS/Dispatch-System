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
  let dispatchDay, selectedOn, crewChannel='both';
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
  function reminders(api, getDay, getVisit) {
    const bulk = !getVisit;
    const host = node(bulk ? 'section' : 'details', '', 'pds-reminder-picker');
    const active = () => bulk || host.open;
    if(bulk) {host.classList.add('crew-day-send');host.setAttribute('aria-label','Scheduled crew reminders');}
    else host.append(node('summary', 'Staff reminder', 'btn'));
    const panel = node('div', '', 'pds-reminder-composer');
    const form = node('fieldset');
    const field = (name, control) => {
      const label = node('label', name, 'reminder-field');
      label.append(control);
      return label;
    };
    const date = node('input');
    date.type = 'date';
    date.value = reminderDay();
    date.setAttribute('aria-label', 'Crew reminder date');
    const channels = node('select');
    channels.setAttribute('aria-label', 'Reminder delivery');
    for (const [name,value] of [['Email + text','both'], ['Email','email'], ['Text','sms']])
      channels.add(new Option(name,value));
    if(bulk)channels.value=crewChannel;
    const options = node('div', '', 'reminder-options');
    if (!getDay) options.append(field('Dispatch date', date));
    options.append(field('Send by', channels));
    const people = node('fieldset', '', 'reminder-people');
    const message = node('textarea');
    message.rows = 1;
    message.maxLength = 600;
    message.placeholder = 'Pick up the hinges at the shop before your first stop.';
    const recipientNames=node('div','','hint reminder-recipient-names');
    const preview = node('details', '', 'reminder-preview');
    const previewText = node('div');
    preview.append(node('summary','Preview reminders'), previewText);
    const send = node('button','Send reminders','btn');
    const status = node('div','','hint');
    status.setAttribute('role','status');
    const optionsPanel = node('details', '', 'reminder-customize');
    const audienceLabel = node('summary', 'Recipients and optional message');
    optionsPanel.append(audienceLabel, people, field('Quick message (optional)',message));
    if(bulk) {
      send.classList.add('btn-orange');
      options.append(send);
      form.append(options,recipientNames,optionsPanel,preview);
    } else form.append(options, optionsPanel, preview, send);
    panel.append(form,status);
    host.append(panel);
    let revision = 0, timer, scopeKey, selected = null, lastPreview, sending = false, customAudience = false;
    function scope() {
      return {day:getDay ? getDay() : date.value, ...(getVisit ? getVisit() : {})};
    }
    function payload() {
      const {day,job_id,visit_id} = scope();
      return {day,job_id,visit_id,channels:channels.value === 'both' ? ['email','sms'] : [channels.value],
        recipient_ids:selected === null || !customAudience && !job_id && !message.value.trim() ? null : [...selected], quick_message:message.value.trim()};
    }
    function showPeople(items) {
      const previousFocus = document.activeElement?.dataset?.recipient;
      audienceLabel.textContent = selected.size + (selected.size === 1 ? ' technician' : ' technicians') + ' · Customize';
      if(bulk){
        const names=items.filter(person=>selected.has(person.id)).map(person=>person.name);
        recipientNames.textContent=names.length ? 'To '+names.join(', ') : '';
      }
      people.replaceChildren(node('legend','Send to'));
      if (items.length > 2) {
        const all = selected.size === items.length;
        const toggleAll=node('button',all ? 'Clear selection' : 'Select all','btn');
        toggleAll.onclick=()=>{
          customAudience=true;selected=new Set(all ? [] : items.map(p=>p.id));
          showPeople(items);queuePreview();
        };
        people.append(toggleAll);
      }
      for (const person of items) {
        const box = node('input'); box.type='checkbox'; box.checked=selected.has(person.id);
        box.dataset.recipient=person.id;
        const label=node('label');label.append(box,document.createTextNode(person.name));people.append(label);
        box.onchange=()=>{
          customAudience=true;
          if (box.checked) selected.add(person.id); else selected.delete(person.id);
          showPeople(items);
          queuePreview();
        };
        if (previousFocus===person.id) box.focus();
      }
    }
    const channelLabel = value => value === 'sms' ? 'Text' : 'Email';
    function describe(row) { return [row.employee, channelLabel(row.channel), row.status].join(' · '); }
    async function load(version) {
      const current = scope();
      const error = current.error || (!current.day && 'Choose a schedule date.');
      if (error) { status.textContent=error; return; }
      const dayLabel=new Date(current.day+'T12:00:00').toLocaleDateString('en-US',{weekday:'short',month:'short',day:'numeric'});
      if(bulk){
        const today=officeDay();
        const label=current.day===tomorrowAtOffice(today) ? 'Send tomorrow’s schedule'
          : current.day===today ? 'Send today’s schedule' : 'Send schedule';
        send.textContent=label+' · '+dayLabel;
      }
      const data = payload();
      try {
        const result = await post(api,'/pds-schedule-notifications/staff/reminder-preview',data);
        if (version !== revision || !active()) return;
        if (selected === null || !customAudience) selected=new Set(result.recipients.map(p=>p.id));
        showPeople(result.recipients);
        previewText.replaceChildren();
        for (const row of result.results) {
          previewText.append(node('strong',describe(row)),node('pre',row.text));
        }
        preview.hidden = result.results.length===0;
        lastPreview = {payload:{...data,recipient_ids:customAudience || data.job_id || data.quick_message ? [...selected] : null}, fingerprint:result.fingerprint};
        const ready = result.results.filter(row=>row.status==='Ready').length;
        send.disabled = !ready;
        if (!result.recipients.length) status.textContent = 'No published crew assignments for '+dayLabel+'.';
        else if (!selected.size) status.textContent = 'Select at least one technician.';
        else if (!ready) status.textContent = result.results.map(describe).join('\n') || 'No reminders for this delivery method.';
        else status.textContent=result.results.filter(row=>row.status!=='Ready').map(describe).join('\n');
      } catch (error) {
        if (version === revision) {
          status.textContent=error.message || String(error);
          retry.hidden=false;
        }
      }
    }
    function queuePreview(delay=0) {
      clearTimeout(timer);
      const version=++revision;
      lastPreview=null;send.disabled=true;preview.hidden=true;retry.hidden=true;
      if (!active() || sending) return;
      status.textContent='Checking reminders…';
      timer=setTimeout(()=>load(version),delay);
    }
    const retry=node('button','Refresh recipients','btn');
    retry.hidden=true;panel.append(retry);
    // Reload the roster without broadening a prior explicit selection after a change.
    async function refreshRoster() {
      clearTimeout(timer);
      const version=++revision;
      lastPreview=null;send.disabled=true;retry.hidden=true;preview.hidden=true;
      try {
        const current=scope();
        if(current.error) {status.textContent=current.error;return;}
        const result=await post(api,'/pds-schedule-notifications/staff/reminder-preview',
          {...payload(),recipient_ids:null,quick_message:''});
        if(version!==revision || !active())return;
        const available=result.recipients.map(p=>p.id);
        selected=new Set(available.filter(id=>selected===null || selected.has(id)));
        showPeople(result.recipients);
        queuePreview();
      } catch (error) {
        if(version===revision){status.textContent=error.message || String(error);retry.hidden=false;}
      }
    }
    retry.onclick=refreshRoster;
    host.syncScope=()=>{
      const key=JSON.stringify(scope());
      if (key===scopeKey) return;
      scopeKey=key;recipientNames.textContent='';selected=null;customAudience=false;optionsPanel.open=false;message.value='';people.replaceChildren();
      queuePreview();
    };
    host.refreshSchedule=()=>{
      if(scopeKey!==JSON.stringify(scope())) { host.syncScope(); return; }
      if(!customAudience) selected=null;
      if(customAudience && active()) refreshRoster(); else queuePreview();
    };
    if(!bulk)host.ontoggle=()=>{
      const same=scopeKey===JSON.stringify(scope());
      host.syncScope();
      if(same)queuePreview();
    };
    if(bulk)queueMicrotask(host.syncScope);
    date.onchange=()=>{if(bulk && date.value)reminderDay(date.value);host.syncScope();};
    channels.onchange=()=>{if(bulk)crewChannel=channels.value;queuePreview();};
    message.oninput=()=>queuePreview(220);
    send.disabled=true;
    send.onclick=async()=>{
      if(sending || !lastPreview) return;
      const key=JSON.stringify(scope());
      if(key!==scopeKey){host.syncScope();return;}
      const draft=lastPreview, version=++revision;
      sending=true;form.disabled=true;send.disabled=true;lastPreview=null;
      status.textContent='Sending…';
      try {
        const result=await post(api,'/pds-schedule-notifications/staff/remind',
          {...draft.payload,fingerprint:draft.fingerprint});
        if(version===revision) {
          status.textContent=result.results.map(describe).join('\n');
          preview.hidden=true;
        }
      } catch (error) {
        if(version===revision){status.textContent=error.message || String(error);retry.hidden=false;}
      } finally {
        sending=false;form.disabled=false;
        if(version!==revision && active())queuePreview();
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
    const recorder=record({button:mic,textarea:transcript,status,controls,active:()=>host.isConnected && host.open,idleLabel:'Dictate time card',readyLabel:'Record more',onState:mode=>{apply.disabled=!['idle','ready'].includes(mode);}});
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
  window.PdsWork617={reminders,reminderDay,timecard,scopes,stopOrder};
})();
