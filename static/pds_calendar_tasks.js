window.PDSCalendarTasks=(()=>{
  const base='/pds-scheduling/paperwork/tasks';
  function el(tag,text=''){const n=document.createElement(tag);n.textContent=text;return n;}
  function btn(text,fn){const b=el('button',text);b.type='button';b.className='btn';b.onclick=fn;return b;}
  async function request(path,body){
    const r=await fetch(path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
    const data=await r.json();if(!r.ok)throw Error(typeof data.detail==='string'?data.detail:'Check the task fields.');return data;
  }
  const list=(mine,start,end)=>{
    const q=new URLSearchParams({mine:String(mine)});
    if(start && end){q.set('date_from',start);q.set('date_to',end);}
    return request(base+'?'+q).then(data=>data.items);
  };
  function formatTime(value){
    if(!value)return '';
    const [hour,minute]=value.split(':');
    return (Number(hour)%12 || 12)+':'+minute+(Number(hour)<12?' AM':' PM');
  }
  const label=r=>[r.title,formatTime(r.time),r.job_number && '#'+r.job_number,r.assignee||'Unassigned'].filter(Boolean).join(' · ');
  function header(title, dialog) {
    const head=el('header');head.className='pds-task-head';
    const close=btn('×',()=>dialog.close());
    close.setAttribute('aria-label','Close task');
    head.append(el('h3',title),close);
    return head;
  }
  function view(row,office,refresh){
    const dlg=el('dialog');dlg.className='pds635-review pds-calendar-task-dialog';
    dlg.setAttribute('aria-label','Saved task');
    const details=el('dl');details.className='pds-task-details';
    for(const [name,value] of [['Date',row.date || 'Ready to schedule'],['Assigned to',row.assignee||'Unassigned'],
      ['Arrival time',formatTime(row.time)],['Stop',row.stop_order],['Job',row.job_number],['Repeat',row.repeat_months && 'Every '+row.repeat_months+' month(s)'],
      ['Through',row.until],['Instructions',row.notes]]){
      if(value)details.append(el('dt',name),el('dd',value));
    }
    const actions=el('div');actions.className='pds635-actions';
    const status=el('p');status.setAttribute('role','status');
    const updated=async()=>{dlg.close();await refresh();};
    if(office)actions.append(btn('Edit',()=>edit(row,true,updated)));
    const complete=btn(row.repeat_months?'Complete '+row.date:'Mark complete',async()=>{
      complete.disabled=true;
      try{await request(base+'/'+row.id+'/complete?revision='+row.revision+(row.repeat_months?'&on='+row.date:''),{});await updated();}
      catch(error){status.textContent=error.message;complete.disabled=false;}
    });
    actions.append(complete);
    if(office && row.job_id)actions.append(btn('Open job #'+row.job_number,()=>{
      dlg.close();document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:row.job_id}}));
    }));
    dlg.append(header(row.title,dlg),details,status,actions);
    dlg.onclose=()=>dlg.remove();document.body.append(dlg);dlg.showModal();
  }
  async function edit(row,office,refresh){
    const dlg=el('dialog');dlg.className='pds635-review pds-calendar-task-dialog';dlg.setAttribute('aria-label',row?'Calendar task':'New task');
    const form=el('form'); const fields={};
    function field(name,caption,tag,value){const l=el('label',caption);const n=el(tag);n.className='input';
      l.dataset.field=name;n.value=value||'';n.disabled=!office;l.append(n);form.append(l);fields[name]=n;return n;}
    form.append(header(row?.repeat_months ? 'Edit recurring task' : row?'Edit task':'New task',dlg));
    const title=field('title','Task','input',row?.title);title.required=true;title.maxLength=160;
    const day=field('date',row?.repeat_months?'Series start':'Date (optional)','input','');day.type='date';
    day.value=row?.series_start || row?.date || '';
    const time=field('time','Time (optional)','input','');time.type='time';time.value=row?.time || '';
    const order=field('stop_order','Stop order (optional)','input',row?.stop_order);
    order.type='number';order.min='1';order.max='99';order.step='1';
    const frequency=field('repeat_months','Frequency','select','');
    for(const [v,name] of [[0,'Once'],[1,'Every month'],[3,'Every 3 months'],[6,'Every 6 months'],[12,'Every year'],[-1,'Custom interval']])frequency.add(new Option(name,String(v)));
    const months=field('interval','Repeat every (months)','input','');months.type='number';months.min='1';months.max='120';
    const interval=row?.repeat_months||0;
    frequency.value=String([0,1,3,6,12].includes(interval)?interval:-1);months.value=String(interval||3);
    const until=field('until','End date (optional)','input','');until.type='date';until.value=row?.until||'';
    function sync(){
      const custom=frequency.value==='-1';
      const repeats=frequency.value!=='0';
      day.required=repeats || !!time.value;
      months.parentElement.hidden=!custom;
      months.disabled=!office || !custom;
      months.required=custom;
      until.parentElement.hidden=!repeats;
      until.disabled=!office || !repeats;
      until.min=day.value;
    }
    frequency.onchange=day.oninput=time.oninput=sync;sync();
    field('job_number','Related job # (optional)','input',row?.job_number);
    const staff=field('employee_id','Assigned to','select','');staff.append(new Option(row?.assignee||'Unassigned',row?.employee_id||''));
    field('notes','Instructions','textarea',row?.notes).maxLength=1600;
    const feedback=el('p');feedback.setAttribute('role','status');
    const save=el('button','Save task');save.type='submit';save.className='btn btn-orange';save.disabled=true;
    const close=btn(row?'Cancel':'Close',()=>dlg.close());const actions=el('div');actions.className='pds635-actions';actions.append(close);
    if(office && row?.job_id)actions.append(btn('Open job #'+row.job_number,()=>{
      dlg.close();
      document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:row.job_id}}));
    }));
    if(office){if(row?.repeat_months)save.textContent='Save series';actions.append(save);}
    let working=false;
    async function apply(fn){if(working)return;working=true;
      try{await fn();dlg.close();await refresh();}catch(e){feedback.textContent=e.message;}finally{working=false;}}
    if(row)actions.append(btn(row.repeat_months?'Complete '+row.date:'Mark complete',()=>apply(()=>request(
      base+'/'+row.id+'/complete?revision='+row.revision+(row.repeat_months?'&on='+row.date:''),{}))));
    if(row && office){
      const remove=btn(row.repeat_months?'Delete series':'Delete task',()=>{
        const question=row.repeat_months?'Delete this series and all remaining reminders?':'Delete this task?';
        if(window.confirm(question))apply(()=>request(base+'/'+row.id+'/delete?revision='+row.revision,{}));
      });
      actions.append(remove);
    }
    const id=row?.id||crypto.randomUUID();
    form.onsubmit=e=>{e.preventDefault();if(!office || save.disabled)return;
      const values=Object.fromEntries(Object.entries(fields).map(([k,n])=>[k,n.value]));
      values.date=day.value||null;
      values.stop_order=order.value ? Number(order.value) : null;
      values.repeat_months=Number(frequency.value==='-1'?months.value:frequency.value);
      values.until=values.repeat_months && until.value?until.value:null;delete values.interval;
      apply(()=>request(base,{id,revision:row?.revision||0,...values}));};
    form.append(feedback,actions);dlg.append(form);dlg.onclose=()=>dlg.remove();document.body.append(dlg);dlg.showModal();
    if(office)try{const data=await request('/pds-scheduling/assignable-staff');
      staff.replaceChildren(new Option('Unassigned',''));for(const p of data.staff)staff.append(new Option(p.name,p.id));
      if(row?.employee_id && !Array.from(staff.options).some(o=>o.value===row.employee_id))staff.append(new Option(row.assignee,row.employee_id));
      staff.value=row?.employee_id||'';save.disabled=false;
    }catch(e){feedback.textContent=e.message;}
  }
  return {list,view,edit,label,btn,formatTime};
})();
