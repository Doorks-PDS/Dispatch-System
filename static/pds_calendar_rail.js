window.PdsCalendarRail = (() => {
  const base = '/pds-scheduling/calendar-queue';
  const titles = {dispatch:'Dispatch',sales_lead:'Sales lead',parts_on_order:'Parts on Order',task:'Task'};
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
  function mount({host,office,fetchJSON,openJob,openInbox,statusPill,paperworkCard,refresh,scope,expanded=false,openExpanded,openInquiries,mountCenter,filters={}}) {
    const details=el(office?'section':'details','','pds-calendar-rail');
    const summary=el(office?'header':'summary','','pds-rail-heading'), count=el('span','','pds-rail-count');
    if(!office)details.open=!matchMedia('(max-width:767px)').matches;
    if(expanded)details.classList.add('pds-expanded-work');
    const title=el('strong',expanded?'Waiting to schedule':office?'Open work':'My day');
    summary.append(title,count);details.append(summary);
    const body=el('div','','pds-rail-body'), content=el('div','','pds-rail-list'), status=el('div','','pds-rail-status');
    status.setAttribute('role','status');details.append(body);host.append(details);
    const search=el('input');search.type='search';search.placeholder='Customer, street or reference';search.setAttribute('aria-label','Search open work');
    const filter=el('select');filter.setAttribute('aria-label','Work type');
    for(const [value,label] of Object.entries({'':'All work',...titles})){
      const opt=el('option',label);opt.value=value;filter.append(opt);
    }
    if(office){
      search.value=filters.q||'';filter.value=filters.kind||'';
      if(!expanded){
        // Put the toolbar and rail in the same grid, including at browser zoom.
        const toolbar=host.previousElementSibling;
        if(host.matches('.pds-office-month') && toolbar?.matches('.pds-planner-toolbar'))host.prepend(toolbar);
        const expand=button('⛶',()=>openExpanded({q:search.value,kind:filter.value}),'pds-rail-action pds-expand-work');
        expand.setAttribute('aria-label','Expand Open work into Ready to schedule');summary.append(expand);
        expand.title='Expand Open Work';
        const menu=button('☰',()=>document.dispatchEvent(new Event('pds-calendar-tools')),'pds-rail-action pds-calendar-menu');
        menu.setAttribute('aria-label','Open workspace menu');menu.title='Workspace menu';summary.append(menu);
      }
      body.append(search,filter);
      if(mountCenter&&!expanded){
        const identity=scope();
        window.CalendarCenters.moses(details,summary,body,title,mountCenter,()=>details.isConnected&&scope()===identity);
      }else if(openInquiries){
        const inboxButton=button('Moses Inquiries',()=>openInquiries(host),'pds-rail-action pds-inquiry-link');
        const badge=el('span','','pds-rail-count');
        inboxButton.append(badge);
        body.append(inboxButton);
        fetchJSON('/pds-moses-center/inquiries').then(inbox=>{
          if(!inboxButton.isConnected || !Number.isInteger(inbox.total))return;
          badge.textContent=String(inbox.total);
          inboxButton.setAttribute('aria-label','Moses Inquiries ('+inbox.total+')');
        }).catch(()=>{ /* The link still opens the inbox when the count is unavailable. */ });
      }
    }
    if(!office){
      const expand=button('Expand',event=>{event.preventDefault();event.stopPropagation();openExpanded();},'pds-rail-action pds-expand-work');
      expand.setAttribute('aria-label','Expand My day into my to-do list');summary.append(expand);
    }
    body.append(status,content);
    let serial=0, dragging=null, saving=false, offset=0, timer;
    const identity=scope();
    const active=()=>details.isConnected && scope()===identity;
    async function place(row,day){
      if(!active() || saving || !day)return false;
      saving=true;
      try{
        await fetchJSON(base+'/'+encodeURIComponent(row.id),{method:'PUT',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({kind:row.kind,previous:row.previous,revision:row.revision,expected_status:row.status,day,
            expected_ticket:row.kind==='task'?null:[row.title,row.address,row.number]})});
        if(active()){
          try{await refresh();}catch{ /* The placement is already saved. */ }
          if(active()){
            status.textContent=row.title+' placed on '+day+'.';
            if(row.kind!=='task'){
              const reopen=()=>openJob(row,true).catch(()=>{if(active())status.textContent='Date saved. Open the ticket to finish scheduling.';});
              try{await openJob(row,true);}catch{
                status.textContent='Date saved. ';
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
    function quickRead(item,row){
      const box=el('div','','pds-work-read');box.hidden=true;
      box.id='queue-read-'+crypto.randomUUID();box.setAttribute('role','status');
      let loaded=false,pending=false;
      const toggle=button('Moses Quick Read',async()=>{
        box.hidden=!box.hidden;toggle.setAttribute('aria-expanded',String(!box.hidden));
        if(box.hidden || pending || loaded)return;
        pending=true;box.textContent='Reading ticket…';
        try{
          const data=await fetchJSON('/calendar/jobs/'+encodeURIComponent(row.id)+'/quick-read');
          if(!active()||!item.isConnected)return;
          const sections=data.sections||[];
          const work=sections.filter(section=>['Requested work','Field notes','Recommendation'].includes(section.label));
          const selected=(work.length?work:sections).filter(section=>section.text).slice(0,3);
          box.replaceChildren();
          for(const section of selected){
            const line=el('p');line.append(el('strong',section.label+' '),document.createTextNode(section.text));
            box.append(line);
          }
          if(!selected.length)box.textContent='No work description or field notes on file.';
          loaded=true;
        }catch(err){box.textContent=err.message||'Quick Read unavailable. Close and reopen to try again.';}
        finally{pending=false;}
      },'pds-rail-action pds-work-read-button');
      toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-controls',box.id);
      return {toggle,box};
    }
    function card(row){
      const item=el('article','','pds-rail-card');item.dataset.kind=row.kind;item.draggable=!expanded && !(row.task?.repeat_months || row.task?.repeat_days);
      const open=button(row.title,async()=>{
        if(!active())return;
        try{if(row.kind==='task')window.PDSCalendarTasks.view(row.task,true,refresh);else await openJob(row);}
        catch(err){status.textContent=err.message;}
      },'pds-rail-title');
      const meta=el('div','','pds-rail-meta');meta.append(row.kind==='task'?el('span',titles.task):statusPill(row.status),el('small',row.number?'#'+row.number:''));
      const handle=el('span','⠿','pds-rail-grip');handle.title='Drag to a calendar day';handle.setAttribute('aria-hidden','true');
      if(item.draggable)meta.prepend(handle);item.append(meta,open);
      if(row.address){
        const caption=expanded?row.address:row.address.split(',')[0];
        const street=el('small','','pds-rail-street');street.title=row.address;
        street.append(window.PdsTicketDirectory?.maps(row.address,caption)||caption);item.append(street);
      }
      if(expanded && row.contact)item.append(el('small','Contact · '+row.contact));
      if(expanded && row.kind!=='task'){
        for(const [label,link] of window.PdsMosesCards?.phoneLinks?.(row)||[]){
          const line=el('small',label+' · ');line.append(link);item.append(line);
        }
      }
      const description=row.kind==='task'?row.task.notes:row.description;
      if(expanded && description)item.append(el('p',description,'pds-work-description'));
      const refs=[['Estimate',row.estimate],['Sent estimate',row.sent_estimate!==row.estimate && row.sent_estimate],['Invoice',row.invoice],['Supplier PO',(row.supplier_pos||[]).join(', ')],['Customer PO',row.customer_po]].filter(([,v])=>v);
      if(refs.length){
        const ref=el(expanded?'div':'details','','pds-rail-refs');if(!expanded)ref.append(el('summary','References'));
        for(const [label,value] of refs)ref.append(el('small',label+' '+value));
        item.append(ref);
      }
      const actions=el('div','','pds-rail-controls');
      if(row.previous){const day=new Date(row.previous+'T12:00:00');actions.append(el('small',(row.kind==='task'?'Overdue · ':'On ')+day.toLocaleDateString('en-US',{month:'short',day:'numeric'})));}
      if(Number.isFinite(row.estimate_total)){
        const money=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'}).format(row.estimate_total);
        const value=button(money,()=>window.PDSOfficePanels('Estimate · '+row.title,panel=>{
          panel.append(el('strong',money+' including sales tax'));
          const show=src=>{
            let frame=panel.querySelector('iframe');
            if(!frame){frame=el('iframe','','pds-estimate-preview');panel.append(frame);}
            frame.title='Estimate '+(src.number||'PDF');frame.src=src.url;
          };
          const sources=row.estimate_sources||[];
          for(const src of sources){
            const line=el('p',src.number||'Linked estimate');panel.append(line);
            if(!src.url){line.append(el('span',' · Original file unavailable'));continue;}
            if(sources.length>1)line.append(button('Preview',()=>show(src),'btn'));
            const link=el('a','Open original','btn');link.href=src.url;link.target='_blank';link.rel='noopener';line.append(' ',link);
          }
          if(sources.length===1 && sources[0].url)show(sources[0]);
        }),'pds-estimate-value');
        value.title='View linked estimate';value.setAttribute('aria-label','View estimate · '+money);meta.insertBefore(value,meta.lastElementChild);
      }
      for(const parcel of row.shipments||[])item.append(window.PDSOfficeTickets.shipmentCard(parcel,'pds-rail-shipment'));
      let moveButton;
      if(row.bucket==='parts_on_order'){
        const label=row.kind==='sales_lead'?'Move to Sales Lead':'Move to Dispatch';
        moveButton=button(label,async event=>{
          event.currentTarget.disabled=true;
          try{await fetchJSON(base+'/'+encodeURIComponent(row.id)+'/reopen',{method:'POST'});await refresh();await load();}
          catch(err){await load();status.textContent=err.message;}
        },'pds-rail-action');
        if(expanded)actions.append(moveButton);
      }
      if(expanded || row.kind==='task'){
        if(expanded)actions.append(button(row.kind==='task'?'Open task':'Open ticket',()=>open.click(),'pds-rail-action'));
        if(!(row.task?.repeat_months || row.task?.repeat_days))actions.append(button('Schedule',()=>picker(row),'pds-rail-action'));
      }
      const age=el('small',Number.isInteger(row.age_days)?row.age_days+(row.age_days===1?' day':' days'):'Age unknown','pds-open-age');
      age.title='Calendar days in Open Work';
      if(row.kind!=='task' && row.open_since && Number.isInteger(row.age_days)){
        const day=new Date(row.open_since.length===10?row.open_since+'T12:00:00-08:00':row.open_since);
        if(Number.isFinite(day.getTime()))age.append(' · '+day.toLocaleDateString('en-US',{timeZone:'America/Los_Angeles',month:'short',day:'numeric'}));
      }
      const footer=el('div','','pds-work-footer');footer.append(age);
      if(row.kind!=='task'){
        const read=quickRead(item,row);
        if(moveButton && !expanded){actions.append(read.toggle);footer.classList.add('pds-parts-footer');footer.append(moveButton);}else footer.append(read.toggle);if(actions.childElementCount)item.append(actions);item.append(footer,read.box);
      }else item.append(actions,footer);
      if(item.draggable){
        item.ondragstart=e=>{if(saving){e.preventDefault();return;}dragging=row;e.dataTransfer.setData('text/plain',row.id);e.dataTransfer.effectAllowed='move';};
        item.ondragend=()=>{dragging=null;host.querySelectorAll('.pds-drop-day').forEach(n=>n.classList.remove('pds-drop-day'));};
      }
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
            fetchJSON('/pds-scheduling/my-jobs?pending_only=true&day='+today),fetchJSON('/notifications?limit=200')]);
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
            const meta=el('div','','pds-rail-meta');meta.append(el('span','Task'),el('small',[task.date||'No date',window.PDSCalendarTasks.formatTime(task.time)].filter(Boolean).join(' · ')));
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
