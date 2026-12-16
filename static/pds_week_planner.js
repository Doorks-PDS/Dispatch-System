window.PDSWeekPlanner = function(api, showWeek, nextWeek=true) {
  const node=(tag,text='')=>Object.assign(document.createElement(tag),{textContent:text});
  function button(text,action) {
    const b=node('button',text);b.type='button';b.className='btn';b.onclick=action;return b;
  }
  function select(label,options,value) {
    const s=node('select');s.setAttribute('aria-label',label);
    for(const [name,id] of options)s.append(new Option(name,id));
    s.value=value;return s;
  }
  const dateLabel=day=>new Date(day+'T12:00:00').toLocaleDateString('en-US',{weekday:'short',month:'short',day:'numeric'});
  return button('✦ Moses Scheduler',()=>{
    const dialog=node('dialog'),title=node('h3','Moses Scheduler');
    dialog.className='pds-week-proposal';dialog.setAttribute('aria-label','Moses Scheduler');
    const week=select('Planning week',[['Next week','true'],['This week','false']],String(nextWeek));
    const flex=select('Flexible stops to hold',[[0,0],[1,1],[2,2]],2);
    const label=node('label','Hold for emergencies ');label.append(flex);
    const list=node('div'),message=node('p'),close=button('Close',()=>dialog.close());
    list.className='pds-proposal-results';
    message.setAttribute('role','status');
    let current,choices=[],sequence=0,customHold=false;
    const save=button('Save reviewed schedule',async()=>{
      const rows=choices.filter(r=>r.include.checked).map(r=>({job:r.job,day:r.day.value,staff:r.members.map(s=>s.value)}));
      if(!rows.length){message.textContent='Select at least one job.';return}
      save.disabled=week.disabled=flex.disabled=true;list.inert=true;
      try{
        const result=await api('/pds-scheduling/week-proposal/'+current.start,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:current.revision,flex_count:current.flex_count,rows})});
        list.replaceChildren();history.replaceChildren(summary);message.textContent=result.scheduled+(result.scheduled===1?' job scheduled.':' jobs scheduled.');showWeek(current.start);
      }catch(e){message.textContent=e.message;save.disabled=false}finally{week.disabled=flex.disabled=list.inert=false}
    });
    const refresh=button('Refresh draft',()=>preview());
    async function preview(){
      const n=++sequence;save.disabled=true;choices=[];list.replaceChildren();message.textContent='Checking open work and crew availability…';
      try{
        const plan=await api('/pds-scheduling/week-proposal?next_week='+week.value+(customHold?'&flex_count='+flex.value:''));
        if(n!==sequence||!dialog.open)return;
        current=plan;flex.value=plan.flex_count;showWeek(plan.start);
        message.textContent=plan.rows.length?'Draft for '+dateLabel(plan.start)+' · travel and overrun allowance included.':'No additional visits fit this week.';
        const groups=new Map();
        const calendar=node('div');calendar.className='pds-proposal-calendar';list.append(calendar);
        for(const d of plan.days){
          const section=node('section');section.append(node('h4',dateLabel(d)));calendar.append(section);groups.set(d,section);
          const busy=plan.staff.filter(p=>plan.reserved[d][p.id][1]);
          if(busy.length)section.append(node('small','Already booked · '+busy.map(p=>p.name+' ('+plan.reserved[d][p.id][1]+')').join(', ')));
        }
        for(const row of plan.rows){
          const line=node('fieldset'),heading=node('legend'),include=node('input');
          include.type='checkbox';include.checked=true;include.setAttribute('aria-label','Include '+row.label);
          heading.append(include,' '+row.label);line.append(heading,node('small',[row.reason,row.hours+' hr on site','Proposed stop '+row.stop,row.area].filter(Boolean).join(' · ')));
          if(row.scope){const details=node('details');details.append(node('summary','Job scope'),node('p',row.scope));line.append(details);}
          const day=select('Visit date',plan.days.filter(d=>!row.other_dates.includes(d)).map(d=>[dateLabel(d),d]),row.day);
          const picker=node('div');line.append(day,picker);
          const selection={include,day,members:[],job:row.job};
          function crew(ids){
            picker.replaceChildren();selection.members=[];
            ids.forEach((id,i)=>{
              const wrap=node('label',i===0?(ids.length===1?'Technician ':'Lead '):'Partner ');
              const matesNeedLead=ids.slice(1).some(uid=>plan.staff.some(p=>p.id===uid&&p.needs_partner));
              const qualified=plan.staff.some(p=>p.id===ids[0]&&p.mentor);
              const options=plan.staff.filter(p=>(i===0?!matesNeedLead||p.mentor:!p.needs_partner||qualified) && !plan.away[day.value].includes(p.id) && (!ids.includes(p.id)||p.id===id) &&
                (i>0 || (ids.length===1?!p.needs_partner:p.can_lead))).map(p=>[p.name,p.id]);
              const input=select('Crew member '+(i+1),[['Choose…',''],...options],id);
              selection.members.push(input);wrap.append(input);picker.append(wrap);
              input.onchange=()=>crew(selection.members.map(s=>s.value));
              if(i>0 && ids.length>row.minimum_staff)picker.append(button('Remove partner '+i,()=>crew(ids.filter((_,j)=>j!==i))));
            });
            if(ids.length<Math.min(plan.staff.length,30))picker.append(button('Add crew member',()=>crew([...ids,''])));
          }
          crew(row.staff);day.onchange=()=>{groups.get(day.value).append(line);crew(selection.members.map(s=>s.value));};
          groups.get(row.day).append(line);choices.push(selection);
        }
        for (const section of groups.values()) {
          if (!section.querySelector('fieldset')) section.append(node('small','No proposed visits'));
        }
        for(const [name,items] of [['Held on Dispatch / Sales Leads',plan.held],['Needs scheduling review',plan.unplaced]]){
          if(!items.length)continue;
          const details=node('details');details.append(node('summary',name+' ('+items.length+')'));
          for(const item of items)details.append(node('p',[item.label,item.reason].filter(Boolean).join(' · ')));
          list.append(details);
        }
        save.disabled=!choices.length;
      }catch(e){if(n===sequence)message.textContent=e.message}
    }
    const history=node('details'),summary=node('summary','Approved schedules & restore');history.append(summary);
    history.ontoggle=async()=>{if(!history.open)return;history.replaceChildren(summary);
      try{const {items}=await api('/pds-scheduling/approved-weeks');
        for(const b of items){const box=node('details'),line=node('summary',new Date(b.created_at).toLocaleString()+' · '+b.actor+' · '+b.visits.length+' visits');box.append(line);
          for(const v of b.visits)box.append(node('p',dateLabel(v.day)+' · '+v.label));
          if(b.restored_at)box.append(node('p','Restored by '+b.restored_by));else{const undo=button('Restore visits to prior schedule',async()=>{undo.disabled=true;try{
            const saved=await api('/pds-scheduling/approved-weeks/'+b.id+'/restore',{method:'POST'});
            await preview();history.open=false;message.textContent=saved.restored+' visits restored.';
          }catch(e){message.textContent=e.message}finally{undo.disabled=false}});box.append(undo)}
          history.append(box);
        }if(!items.length)history.append(node('p','No approved weekly schedules yet.'));
      }catch(e){message.textContent=e.message}};
    week.onchange=preview;flex.onchange=()=>{customHold=true;preview()};dialog.append(title,week,label,message,list,save,refresh,history,close);
    document.body.append(dialog);dialog.onclose=()=>dialog.remove();dialog.showModal();preview();
  });
};
