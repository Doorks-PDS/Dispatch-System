window.PDSWeekPlanner = function(api, showWeek) {
  const node=(tag,text)=>Object.assign(document.createElement(tag),{textContent:text||''});
  function button(text,action) {
    const b=node('button',text);b.type='button';b.className='btn';b.onclick=action;return b;
  }
  return button('✦ Moses Scheduler',()=>{
    const dialog=node('dialog'),title=node('h3','Moses Scheduler'),week=node('select');
    dialog.className='pds-week-proposal';dialog.setAttribute('aria-label','Moses Scheduler');
    week.setAttribute('aria-label','Planning week');week.append(new Option('Next week','true'),new Option('This week','false'));
    const list=node('div'),message=node('p'),close=button('Close',()=>dialog.close());
    message.setAttribute('role','status');
    let current,choices=[],sequence=0;
    const save=button('Save reviewed schedule',async()=>{
      const rows=choices.filter(r=>r.include.checked).map(r=>({job:r.job,day:r.day.value,staff:r.staff.map(s=>s.value)}));
      if(!rows.length){message.textContent='Select at least one job.';return}
      save.disabled=week.disabled=true;
      try{
        const result=await api('/pds-scheduling/week-proposal/'+current.start,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:current.revision,rows})});
        list.replaceChildren();message.textContent=result.scheduled+(result.scheduled===1?' job scheduled.':' jobs scheduled.');showWeek(current.start);
      }catch(e){message.textContent=e.message;save.disabled=false}finally{week.disabled=false}
    });
    async function preview(){
      const n=++sequence;save.disabled=true;choices=[];list.replaceChildren();message.textContent='Checking open work and crew availability…';
      try{
        const plan=await api('/pds-scheduling/week-proposal?next_week='+week.value);
        if(n!==sequence||!dialog.open)return;
        current=plan;showWeek(plan.start);
        message.textContent=plan.rows.length?'Draft for the week of '+plan.start+'. Review the dates and crew before saving.':'No eligible jobs fit the available crew this week.';
        for(const row of plan.rows){
          const line=node('fieldset'),heading=node('legend'),include=node('input'),day=node('select');
          include.type='checkbox';include.checked=true;include.setAttribute('aria-label','Include '+row.label);
          heading.append(include,' '+(row.label||'Dispatch'));line.append(heading,node('small',row.reason+' · '+row.hours+' hr per person'));
          if(row.scope)line.append(node('p',row.scope));
          day.setAttribute('aria-label','Visit date');for(const d of plan.days)day.append(new Option(d,d));day.value=row.day;line.append(day);
          const staff=row.staff.map((id,i)=>{const s=node('select');s.setAttribute('aria-label','Crew member '+(i+1));for(const p of plan.staff)s.append(new Option(p.name,p.id));s.value=id;line.append(s);return s});
          list.append(line);choices.push({include,day,staff,job:row.job});
        }
        save.disabled=!choices.length;
      }catch(e){if(n===sequence)message.textContent=e.message}
    }
    week.onchange=preview;dialog.append(title,week,message,list,save,close);document.body.append(dialog);dialog.onclose=()=>dialog.remove();dialog.showModal();preview();
  });
};
