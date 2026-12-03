(() => {
  'use strict';
  const node=(tag,text)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;return n;};
  function button(text,fn){const b=node('button',text);b.type='button';b.className='btn';b.onclick=fn;return b;}
  function check(container,text,value,checked){
    const label=node('label'), input=node('input');input.type='checkbox';input.value=value;input.checked=checked;
    label.append(input,document.createTextNode(text));container.append(label);return input;
  }
  async function open(host,fetchJSON,today) {
    const form=node('div');form.className='holiday-entry';host.replaceChildren(form);
    const msg=node('div','Loading employees…');msg.setAttribute('role','status');form.append(msg);
    let roster;
    try {roster=await fetchJSON('/timeoff/holiday-staff');}catch(e){msg.textContent=e.message;return;}
    form.innerHTML='<label>Holiday name<input class="input" name="label" maxlength="120" value="Holiday"></label><div class="grid2"><label>First date<input class="input" name="start" type="date"></label><label>Last date<input class="input" name="end" type="date"></label></div><fieldset><legend>Paid dates</legend><div class="holiday-choices" data-days></div></fieldset><label>Hours per employee per selected day<input name="hours" class="input" type="number" value="8" min=".25" max="24" step=".25"></label><fieldset><legend>Employees</legend><div class="holiday-choices" data-groups></div><div class="holiday-choices" data-staff></div></fieldset>';
    const input=name=>form.querySelector('[name="'+name+'"]'),days=form.querySelector('[data-days]'),staff=form.querySelector('[data-staff]'),groups=form.querySelector('[data-groups]');
    const dates=()=>[...days.querySelectorAll('input:checked')].map(b=>b.value);
    const start=input('start'),end=input('end');start.value=end.value=today;
    function fillDays(){
      days.replaceChildren();
      if(!start.value||!end.value||end.value<start.value)return;
      const first=Date.parse(start.value+'T00:00:00Z'),last=Date.parse(end.value+'T00:00:00Z');
      if(last-first>30*86400000){days.textContent='Choose a period of up to 31 days.';return;}
      for(let t=first;t<=last;t+=86400000){const day=new Date(t).toISOString().slice(0,10);check(days,day,day,true);}
    }
    fillDays();
    start.onchange=()=>{if(end.value<start.value)end.value=start.value;fillDays();};end.onchange=fillDays;
    const members=roster.people.map(p=>({role:p.role,box:check(staff,p.name,p.id,!roster.office)}));
    if(!roster.office&&members.length===1)members[0].box.disabled=true;
    const review=node('div');review.className='holiday-preview';
    let pending=null, operation=crypto.randomUUID(), busy=false;
    const confirm=button('Record holiday timecards',()=>submit(true));
    const preview=button('Review holiday time',()=>submit(false));confirm.classList.add('btn-orange');
    const invalidate=()=>{pending=null;operation=crypto.randomUUID();confirm.hidden=true;review.replaceChildren();msg.textContent='';};
    if(roster.office){
      for(const [role,label] of [['','Everyone'],['tech','Techs'],['lead','Leads'],['hybrid','Hybrids']]){
        const list=members.filter(m=>!role||m.role===role);
        if(list.length)groups.append(button(label,()=>{const value=!list.every(m=>m.box.checked);list.forEach(m=>m.box.checked=value);invalidate();}));
      }
    }
    const assist=node('details'), title=node('summary','Fill from a note with Moses'), note=node('textarea');
    note.setAttribute('aria-label','Holiday note');note.maxLength=1000;
    note.placeholder='Christmas Eve, 2026-12-24, four hours per person';note.className='input';
    const fill=button('Fill holiday fields',async()=>{
      if(!note.value.trim())return;
      fill.disabled=true;const token=operation;
      try{
        const {draft}=await fetchJSON('/timeoff/holiday-draft',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:note.value})});
        if(token!==operation)return;
        for(const key of ['label','hours','start','end'])if(draft[key]!=null)input(key).value=draft[key];
        if(draft.start&&!draft.end)end.value=start.value;
        fillDays();invalidate();msg.textContent=Object.keys(draft).length?'Check the suggested fields and select employees.':'Add the date and paid hours to the note.';
      }catch(e){msg.textContent=e.message;}finally{fill.disabled=false;}
    });
    assist.append(title,note,fill);form.prepend(assist);
    form.append(preview,msg,review,confirm);invalidate();
    form.addEventListener('input',invalidate);
    async function submit(post){
      if(busy || (post&&!pending))return;
      const payload={label:input('label').value.trim(),dates:dates(),hours:Number(input('hours').value),employee_ids:members.filter(m=>m.box.checked).map(m=>m.box.value),operation_id:operation};
      if(!payload.label||!payload.dates.length||!payload.employee_ids.length||!(payload.hours>0&&payload.hours<=24&&Number.isInteger(payload.hours*4))){msg.textContent='Choose employees, dates and valid hours in quarter-hour increments.';return;}
      const token=operation;
      busy=true;preview.disabled=confirm.disabled=true;
      try{
        const result=await fetchJSON('/timeoff/holiday-batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...payload,revision:post?pending:''})});
        if(token!==operation)return;
        review.replaceChildren();
        for(const r of result.rows){
          const action=r.action==='create'?'New holiday entry':r.action==='absorb'?'Office entry absorbs existing holiday pay ('+r.existing+' h)':'Already recorded';
          review.append(node('p',r.name+' · '+r.date+' · '+r.hours+' h · '+action));
        }
        msg.textContent=(result.posted?'Recorded. ':'Review before recording. ')+result.new_cards+' new timecard(s) · '+result.net_hours+' net holiday hours.';
        pending=result.revision;confirm.hidden=result.posted;
        if(result.posted){preview.hidden=true;for(const n of form.querySelectorAll('input,button'))n.disabled=true;}
      }catch(e){if(token===operation){msg.textContent=e.message;pending=null;confirm.hidden=true;}}
      finally{busy=false;if(!preview.hidden)preview.disabled=confirm.disabled=false;}
    }
  }
  window.PdsHolidays={open};
})();
