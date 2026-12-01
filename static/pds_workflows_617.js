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
  function reminders(api, getDay) {
    const host=node('details','','pds-reminder-picker');
    host.append(node('summary','🔔 Reminders','btn'));
    const panel=node('div','','pds-day-reminders');host.append(panel);
    const date=node('input','','input');date.type='date';date.setAttribute('aria-label','Crew reminder date');
    const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Los_Angeles'}).format(new Date());
    const next=new Date(today+'T12:00:00Z');next.setUTCDate(next.getUTCDate()+1);date.value=next.toISOString().slice(0,10);
    const channels=node('select','','input');channels.setAttribute('aria-label','Reminder delivery');
    for(const [label,value] of [['Email + text','both'],['Email','email'],['Text','sms']])channels.add(new Option(label,value));
    const send=node('button','Send reminders','btn');const status=node('div','','hint');status.setAttribute('role','status');
    if(!getDay)panel.append(date);panel.append(channels,send,status);
    send.onclick=async()=>{
      const day=getDay?getDay():date.value;
      if(!day){status.textContent='Choose a schedule date.';return;}
      send.disabled=true;status.textContent='Sending staff schedules…';
      try{
        const result=await post(api,'/pds-schedule-notifications/staff/remind',{day,channels:channels.value==='both'?['email','sms']:[channels.value]});
        status.replaceChildren();
        if(!result.results.length){status.textContent='No assigned stops or changes for '+day+'.';return;}
        const details=node('details');const n=result.results.filter(r=>r.status==='Submitted').length;
        details.append(node('summary',n+' submitted · '+day+' · View results'));
        result.results.forEach(r=>details.append(node('div',[r.employee,r.channel,r.status].join(' · '))));status.append(details);
      }catch(err){status.textContent=err.message;}finally{send.disabled=false;}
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
  window.PdsWork617={reminders,timecard,scopes,stopOrder};
})();
