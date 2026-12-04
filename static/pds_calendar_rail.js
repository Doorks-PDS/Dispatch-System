window.PdsCalendarRail = (() => {
  const base = '/pds-scheduling/calendar-queue';
  const titles = {dispatch:'Dispatch',sales_lead:'Sales lead',task:'Task'};
  function el(tag, text='', cls='') {
    const node=document.createElement(tag);
    if(text)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  }
  function button(label, run, cls='') {
    const b=el('button',label,cls);b.type='button';b.onclick=run;return b;
  }
  function bounds(month, office) {
    const first = new Date(month.getFullYear(),month.getMonth(),1,12);
    const last = new Date(month.getFullYear(),month.getMonth()+1,0,12);
    const firstWeekday = office ? 6 : 0;
    first.setDate(first.getDate()-(first.getDay()-firstWeekday+7)%7);
    last.setDate(last.getDate()+(firstWeekday+6-last.getDay())%7);
    return [first,last];
  }
  function mount({host,office,fetchJSON,openJob,openInbox,statusPill,paperworkCard,refresh,scope}) {
    const details=el('details','','pds-calendar-rail'), summary=el('summary'), count=el('span','','pds-rail-count');
    details.open=!matchMedia('(max-width:767px)').matches;
    summary.append(el('strong',office?'Open work':'My day'),count);details.append(summary);
    const body=el('div','','pds-rail-body'), content=el('div','','pds-rail-list'), status=el('div','','pds-rail-status');
    status.setAttribute('role','status');details.append(body);host.append(details);
    const search=el('input');search.type='search';search.placeholder='Customer, street or reference';search.setAttribute('aria-label','Search open work');
    const filter=el('select');filter.setAttribute('aria-label','Work type');
    for(const [value,label] of Object.entries({'':'All work',...titles})){
      const opt=el('option',label);opt.value=value;filter.append(opt);
    }
    if(office)body.append(el('p','Drag to schedule, or choose a date.','pds-rail-hint'),search,filter);
    body.append(status,content);
    let serial=0, dragging=null, saving=false, offset=0, timer;
    const identity=scope();
    const active=()=>details.isConnected && scope()===identity;
    async function place(row,day){
      if(!active() || saving || !day)return false;
      saving=true;
      try{
        await fetchJSON(base+'/'+encodeURIComponent(row.id),{method:'PUT',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({kind:row.kind,previous:row.previous,revision:row.revision,day,
            expected_ticket:row.kind==='task'?null:[row.title,row.address,row.number]})});
        if(active()){
          try{await refresh();}catch{ /* The placement is already saved. */ }
          if(active()){
            status.textContent=row.title+' scheduled for '+day+'.';
            if(row.kind!=='task'){
              const reopen=()=>openJob(row,true).catch(()=>{if(active())status.textContent='Date saved. Open the ticket to finish scheduling.';});
              try{await openJob(row,true);}catch{
                status.textContent='Date and Scheduled status saved. ';
                status.append(button('Open scheduler',reopen,'pds-rail-action'));
              }
            }
          }
        }
        return true;
      }catch(err){if(active()){await load();status.textContent=err.message || 'Could not schedule this item.';}return false;}
      finally{saving=false;}
    }
    function picker(row){
      const dialog=el('dialog','','pds-date-picker'), form=el('form'), date=el('input');
      dialog.setAttribute('aria-label','Choose a date');date.type='date';date.required=true;date.value=row.previous||'';
      const label=el('label','Calendar date');label.append(date);
      const save=el('button','Save date','btn btn-orange');save.type='submit';
      const message=el('p');message.setAttribute('role','status');
      const actions=el('div','','pds-rail-controls');actions.append(button('Cancel',()=>dialog.close(),'btn'),save);
      form.append(el('h3',row.title),label,message,actions);dialog.append(form);dialog.onclose=()=>dialog.remove();
      form.onsubmit=async e=>{e.preventDefault();save.disabled=true;
        if(await place(row,date.value))dialog.close();else {message.textContent=status.textContent;save.disabled=false;}};
      document.body.append(dialog);dialog.showModal();date.focus();
    }
    function card(row){
      const item=el('article','','pds-rail-card');item.dataset.kind=row.kind;item.draggable=true;
      const open=button(row.title,async()=>{
        if(!active())return;
        try{if(row.kind==='task')window.PDSCalendarTasks.view(row.task,true,refresh);else await openJob(row);}
        catch(err){status.textContent=err.message;}
      },'pds-rail-title');
      const meta=el('div','','pds-rail-meta');meta.append(row.kind==='task'?el('span',titles.task):statusPill(row.status),el('small',row.number?'#'+row.number:''));
      const handle=el('span','⠿','pds-rail-grip');handle.title='Drag to a calendar day';handle.setAttribute('aria-hidden','true');
      meta.prepend(handle);item.append(meta,open);
      if(row.address){
        const street=el('small',row.address.split(',')[0]);street.title=row.address;street.className='pds-rail-street';item.append(street);
      }
      const refs=[['Estimate',row.estimate],['Sent estimate',row.sent_estimate!==row.estimate && row.sent_estimate],['Invoice',row.invoice],['Customer PO',row.customer_po]].filter(([,v])=>v);
      if(refs.length){
        const ref=el('details','','pds-rail-refs');ref.append(el('summary','References'));
        for(const [label,value] of refs)ref.append(el('small',label+' '+value));
        item.append(ref);
      }
      const actions=el('div','','pds-rail-controls');
      if(row.previous){const day=new Date(row.previous+'T12:00:00');actions.append(el('small','On '+day.toLocaleDateString('en-US',{month:'short',day:'numeric'})));}
      actions.append(button('Choose date',()=>picker(row),'pds-rail-action'));item.append(actions);
      item.ondragstart=e=>{if(saving){e.preventDefault();return;}dragging=row;e.dataTransfer.setData('text/plain',row.id);e.dataTransfer.effectAllowed='move';};
      item.ondragend=()=>{dragging=null;host.querySelectorAll('.pds-drop-day').forEach(n=>n.classList.remove('pds-drop-day'));};
      return item;
    }
    async function load(more=false){
      const version=++serial,valid=()=>active()&&version===serial;
      try{
        if(office){
          const from=more?offset:0;
          const params=new URLSearchParams({q:search.value.trim(),offset:from,limit:16});
          if(filter.value)params.set('kind',filter.value);
          const data=await fetchJSON(base+'?'+params);if(!valid())return;
          status.textContent='';
          if(!more)content.replaceChildren();else content.querySelector('.pds-rail-more')?.remove();
          count.textContent=data.total;offset=from+data.items.length;
          for(const row of data.items)content.append(card(row));
          if(offset<data.total)content.append(button('Show more',()=>load(true),'btn pds-rail-more'));
          if(!data.total)content.append(el('p',search.value?'No matching open work.':'No work waiting for a date.','hint'));
        }else{
          const parts=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());
          const calendarDate=Object.fromEntries(parts.map(p=>[p.type,p.value]));
          const today=[calendarDate.year,calendarDate.month,calendarDate.day].join('-');
          const [paper,tasks,visits,inbox]=await Promise.allSettled([fetchJSON('/pds-scheduling/paperwork'),window.PDSCalendarTasks.list(true),
            fetchJSON('/pds-scheduling/my-jobs?day='+today),fetchJSON('/notifications?limit=200')]);
          if(!valid())return;
          const rows=paper.value?.items||[],errands=tasks.value||[];content.replaceChildren();
          const notices=(inbox.value?.items||[]).filter(item=>!item.is_mine&&!item.read);
          const pending=rows.length+errands.length+notices.length;
          count.textContent=pending?pending+' pending':'';
          count.classList.toggle('pds-needs-attention',pending>0);
          content.append(el('h4','Today’s visits'));
          for(const visit of visits.value?.jobs||[]){
            const item=el('article','','pds-rail-card');
            item.dataset.kind=visit.visit_order===1?'first':'visit';
            const meta=el('div','','pds-rail-meta');
            meta.append(el('span',visit.visit_label==='Time open'?'Flexible order':visit.visit_label),el('small','#'+visit.job_number));
            item.append(meta,button(visit.customer,()=>openJob(visit).catch(e=>{status.textContent=e.message;}),'pds-rail-title'),el('small',visit.address));
            for(const note of visit.instructions||[])item.append(el('small',note,'pds-visit-note'));
            content.append(item);
          }
          if(visits.status==='rejected')content.append(el('p','Visits unavailable.','hint'),button('Retry visits',()=>load(),'btn'));
          else if(!visits.value?.jobs?.length)content.append(el('small','No visits assigned today.'));
          if(notices.length){
            const notice=el('article','','pds-rail-card pds-inbox-notice');
            notice.append(button(notices.length+' unread message'+(notices.length===1?'':'s'),openInbox,'pds-rail-title'),
              el('small',notices[0].message.slice(0,120)));content.append(notice);
          }else if(inbox.status==='rejected')content.append(button('Open message inbox',openInbox,'pds-rail-action'));
          content.append(el('h4','Pending paperwork & tasks'));
          for(const row of rows)content.append(paperworkCard(row,load));
          for(const task of errands){
            const item=el('article','','pds-rail-card');item.dataset.kind='task';
            const meta=el('div','','pds-rail-meta');meta.append(el('span','Task'),el('small',task.date||'No date'));
            item.append(meta,button(task.title,()=>window.PDSCalendarTasks.view(task,false,refresh),'pds-rail-title'));
            content.append(item);
          }
          if(paper.status==='rejected'||tasks.status==='rejected'){
            content.append(el('p',[paper.status==='rejected'&&'Paperwork unavailable.',tasks.status==='rejected'&&'Tasks unavailable.'].filter(Boolean).join(' '),'hint'),button('Try again',()=>load(),'btn'));
          }else if(!rows.length&&!errands.length)content.append(el('p','You’re caught up.','hint'));
        }
      }catch(err){if(valid()){content.replaceChildren(el('p',err.message,'hint'),button('Try again',()=>load(),'btn'));count.textContent='';}}
    }
    function filterWork(delay) {
      ++serial;clearTimeout(timer);content.replaceChildren();count.textContent='';
      status.textContent='Finding open work…';timer=setTimeout(()=>load(),delay);
    }
    filter.onchange=()=>filterWork(0);
    search.oninput=()=>filterWork(120);
    if(!office){details.dataset.personalPaperwork='';details.addEventListener('refresh-paperwork',()=>load());}
    function bindDay(cell,day){
      if(!office)return;
      cell.ondragover=e=>{if(dragging && active()){e.preventDefault();e.dataTransfer.dropEffect='move';cell.classList.add('pds-drop-day');}};
      cell.ondragleave=e=>{if(!cell.contains(e.relatedTarget))cell.classList.remove('pds-drop-day');};
      cell.ondrop=e=>{if(!dragging||!active())return;e.preventDefault();cell.classList.remove('pds-drop-day');const row=dragging;dragging=null;void place(row,day);};
    }
    return {load,bindDay};
  }
  return {mount,bounds};
})();
