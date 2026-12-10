(() => {
  'use strict';

  const base='/pds-scheduling/paperwork/reminders';
  const scope=()=>document.body?.dataset.platform==='pds' && window.MosesOffice613?.scopeToken().split(':').at(-1)
    ? window.MosesOffice613.scopeToken() : '';
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const btn=(title,fn,cls='btn')=>{const b=el('button',title,cls);b.type='button';b.onclick=fn;return b;};
  const format=v=>new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',timeZoneName:'short'}).format(new Date(v));
  const labels={created:'Created',hour:'Snoozed one hour',day:'Snoozed one day',acknowledge:'Acknowledged'};
  async function api(path,body){
    const context=scope();
    if(!context)throw Error('Sign in to PDS.');
    const r=await fetch(base+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),cache:'no-store'}:{cache:'no-store'});
    if(scope()!==context)throw Error('Workspace changed.');
    const data=await r.json();if(!r.ok){const e=Error(typeof data.detail==='string'?data.detail:'Check the reminder fields.');e.status=r.status;throw e;}return data;
  }
  function dialog(title,modal=true){
    const d=el('dialog',null,'pds-reminder-dialog pds635-review');
    d.dataset.reminderScope=scope();d.setAttribute('aria-label',title);const head=el('header',null,'pds-task-head');
    head.append(el('h3',title));if(modal)head.append(btn('Close',()=>d.close()));
    d.append(head);d.onclose=()=>d.remove();document.body.append(d);d.showModal();return d;
  }
  let dueDialog=null, checking=false;
  async function check(){
    document.querySelectorAll('dialog[data-reminder-scope]').forEach(d=>{if(d.dataset.reminderScope!==scope())d.close();});
    if(!scope() || checking || document.hidden || dueDialog?.open)return;
    checking=true;
    try{
      const {items}=await api('/due');if(!items.length || document.hidden)return;
      const row=items[0],d=dialog('Reminder',false);dueDialog=d;
      d.oncancel=e=>e.preventDefault();const status=el('div');status.setAttribute('role','status');
      d.append(el('strong',row.title),el('small','From '+row.creator+' · '+format(row.due)));
      if(row.references?.length)d.append(el('p',row.references.join(' · ')));
      const actions=el('div',null,'pds635-actions');
      for(const [caption,action] of [['Acknowledge','acknowledge'],['Remind in 1 hour','hour'],['Remind in 1 day','day']]){
        actions.append(btn(caption,async()=>{
          [...actions.children].forEach(b=>b.disabled=true);
          try{await api('/'+row.id+'/respond',{revision:row.revision,action});d.close();}
          catch(e){if(e.status===409)d.close();else status.textContent=e.message;}
          finally{[...actions.children].forEach(b=>b.disabled=false);}
        },action==='acknowledge'?'btn btn-orange':'btn'));
      }
      d.append(actions,status);d.onclose=()=>{d.remove();dueDialog=null;setTimeout(check,0);};
    }catch{/* Offline reminders stay pending on the server. */}
    finally{checking=false;}
  }
  function field(form,title,input){const label=el('label',title);label.append(input);form.append(label);return input;}
  function newReminder(data,reload){
    const d=dialog('New reminder'),form=el('form'),title=field(form,'Reminder',el('textarea'));title.required=true;title.maxLength=700;
    const who=el('select');who.append(new Option('Myself',''));if(data.office){for(const p of data.staff)who.append(new Option(p.name,p.id));field(form,'Assigned to',who);}
    const when=field(form,'When',el('select'));when.append(new Option('Next active sign-in',''),new Option('Date and time','dated'));
    const day=field(form,'Date',el('input'));day.type='date';const clock=field(form,'Pacific time',el('input'));clock.type='time';
    const freq=field(form,'Frequency',el('select'));for(const v of ['once','daily','weekdays','weekly','monthly'])freq.add(new Option(v[0].toUpperCase()+v.slice(1),v));
    const sync=()=>{const dated=when.value==='dated';for(const n of [day,clock]){n.parentElement.hidden=!dated;n.required=dated;}freq.disabled=!dated;if(!dated)freq.value='once';};when.onchange=sync;sync();
    const status=el('div');status.setAttribute('role','status');const save=el('button','Save reminder','btn btn-orange');save.type='submit';const id=crypto.randomUUID();
    form.append(status,save);d.append(form);form.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{
      await api('',{id,title:title.value,recipient:who.value,day:when.value?day.value:null,clock:when.value?clock.value:null,frequency:freq.value});
      d.close();await reload();await check();
    }catch(err){status.textContent=err.message;save.disabled=false;}};
  }
  async function show(){
    const d=dialog('Assignments & reminders'),body=el('section');d.append(body);
    async function refresh(){
      try{
        const data=await api('');if(!d.open)return;body.replaceChildren();
        const bar=el('div',null,'pds635-actions');bar.append(btn('+ Reminder',()=>newReminder(data,refresh),'btn btn-orange'));
        if(data.office)bar.append(btn('+ Calendar task',()=>window.PDSCalendarTasks.edit(null,true,refresh)));body.append(bar,el('h4','Reminders'));
        if(!data.items.length)body.append(el('p','No reminders.'));
        for(const r of data.items){
          const item=el('article',null,'pds-reminder-ticket');item.append(el('strong',r.title),el('div',r.assignee+' · '+r.status));
          item.append(el('small',(r.closed?'Last due ':'Due ')+format(r.due)+' · '+r.frequency));
          if(r.references?.length)item.append(el('div',r.references.join(' · ')));
          const history=el('details');history.append(el('summary','History ('+r.history.length+')'));
          for(const h of [...r.history].reverse())history.append(el('div',labels[h.action]+' · '+format(h.at)+(h.action==='created'?' · '+r.creator:['hour','day'].includes(h.action)?' → '+format(h.due):'')));
          item.append(history);body.append(item);
        }
        body.append(el('h4','Calendar tasks'));
        if(!data.tasks.length)body.append(el('p','No calendar tasks.'));
        for(const t of data.tasks){
          const item=el('article',null,'pds-reminder-ticket');item.append(el('strong',t.title),el('div',[t.assignee||'Unassigned',t.done?'Completed':'Open',t.date,t.po_number,t.job_number&&'#'+t.job_number].filter(Boolean).join(' · ')));
          const open=(row)=>window.PDSCalendarTasks.view(row,data.office,refresh);
          if(!t.done && (t.repeat_days||t.repeat_months)){
            if(t.next_date)item.append(btn('Open '+t.next_date,()=>open({...t,date:t.next_date,series_start:t.date})));
            const days=Object.keys(t.completed_dates||{}).sort().reverse();
            if(days.length){const details=el('details');details.append(el('summary','Completed ('+days.length+')'));for(const day of days)details.append(btn(day,()=>open({...t,done:true,date:day,series_start:t.date})));item.append(details);}
          }else item.append(btn('Open task',()=>open(t)));
          body.append(item);
        }
      }catch(e){body.textContent=e.message;}
    }await refresh();
  }
  async function create(){
    try{newReminder(await api(''),async()=>{});}catch(error){const d=dialog('New reminder');d.append(el('p',error.message));}
  }
  async function mine(){const uid=scope().split(':').at(-1);return (await api('')).items.filter(r=>!r.closed&&r.recipient_id===uid);}
  window.PDSStaffReminders={show,create,mine,button:()=>btn('Assignments & reminders',show),check};
  if(window.frameElement?.id === 'pdsSecondFrame')return;
  document.addEventListener('visibilitychange',check);window.addEventListener('focus',check);
  new MutationObserver(check).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  setTimeout(check,1200);setInterval(check,30000);
})();
