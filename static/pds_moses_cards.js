(() => {
  'use strict';
  let nextListId=0;
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, action) {
    const node = el('button', label, 'btn');
    node.type = 'button';
    node.onclick = action;
    return node;
  }
  function expandLink(label, url) {
    const link=el('a','↗','moses-card-expand');
    link.href=url;link.target='_blank';link.rel='noopener noreferrer';
    link.title=label;link.setAttribute('aria-label',label);
    return link;
  }
  function scheduleUrl(card){
    return '/ui?'+new URLSearchParams({chat_page:'schedule',day:card.day,mode:card.mode,person:card.person||'',page:String(card.page||0)});
  }
  function dateAt(day, offset = 0) {
    const date = new Date(day + 'T12:00:00Z');
    date.setUTCDate(date.getUTCDate() + offset);
    return date;
  }
  // Use the same click-to-call links in job drawers, paperwork and Moses.
  // Keep extensions separate from the dialed number, and never combine two
  // numbers from a legacy free-text field into a single dial string.
  function phoneLinks(row) {
    const first=(...values)=>values.map(v=>String(v??'').trim()).find(Boolean)||'';
    const cell=first(row.cell_phone,row.mobile,row.mobile_phone,row.contact_cell_phone,row.cell);
    const phone=first(row.phone,row.phone_number,row.contact_phone,row.site_contact_phone,row.customer_phone);
    const normalize=value=>value.replace(/\D/g,'').replace(/^1(?=\d{10}$)/,'') || value;
    const links=[];
    for(const [label,value] of [['Phone',phone],['Cell',cell]]){
      if(!value || (label==='Phone' && normalize(value)===normalize(cell)))continue;
      const match=/^(\+?[\d(). -]+?)(?:\s*(?:ext\.?|x|#)\s*(\d{1,8}))?$/i.exec(value);
      const base=match?.[1].replace(/[^+\d]/g,'') || '';
      const dialable=/^\+?\d{7,15}$/.test(base);
      const link=el(dialable?'a':'span',value);
      link.style.overflowWrap='anywhere';
      if(dialable){
        link.href='tel:'+base+(match[2]?';ext='+match[2]:'');
        link.setAttribute('aria-label','Call '+label.toLowerCase()+' '+value);
        window.PdsTicketDirectory?.portable(link);
      }
      links.push([label,link]);
    }
    return links;
  }
  function ticket(row, onExpand, onSelect) {
    const details=el('details','','moses-dispatch-ticket');
    const summary=el('summary');
    const top=el('span','','moses-ticket-top');
    top.append(el('small',[row.position && 'Option '+row.position,row.job_number && '#'+row.job_number].filter(Boolean).join(' · ')));
    if(row.status)top.append(el('small',row.status,'moses-ticket-status'));
    if(onExpand && row.id && row.kind!=='task'){
      const params=new URLSearchParams({chat_page:'job',job:row.id,visit:row.visit_id||''});
      top.append(expandLink('Open job ticket in new tab','/ui?'+params));
    }
    summary.append(top,el('strong',row.customer || row.name || 'Job ticket'));
    if(row.address){
      const site=el('span','','moses-ticket-address');
      site.append(window.PdsTicketDirectory?.maps(row.address)||row.address);summary.append(site);
    }
    const slot=[row.source,row.date,row.visit_label,Array.isArray(row.crew) && row.crew.join(', ')].filter(Boolean).join(' · ');
    if(slot)summary.append(el('small',slot,'moses-ticket-route'));
    if(row.description)summary.append(el('span',row.description,'moses-ticket-scope'));
    details.append(summary);
    const facts=el('dl');
    const field=(label,value)=>{
      if(!value)return;
      facts.append(el('dt',label),el('dd',String(value)));
    };
    field('Work requested',row.description);
    field('Last completion',row.last_completion);
    field('Previous booking',row.previous_date || row.origin);
    field('Crew',Array.isArray(row.crew) && row.crew.join(', '));
    field('Contact',row.contact);
    for(const [label,link] of phoneLinks(row)){
      const value=el('dd');value.append(link);facts.append(el('dt',label),value);
    }
    field('Instructions',(row.instructions || []).join('\n'));
    if(row.tentative)field('Assignment','Tentative');
    if(facts.children.length)details.append(facts);
    const actions=el('div','','moses-ticket-actions');
    if(onSelect){
      const pick=button('Use this ticket',()=>onSelect(pick));
      pick.dataset.mosesSelectTicket='true';actions.append(pick);
    }
    if(onExpand && row.id && row.kind!=='task'){
      const open=button('Open job ticket',()=>onExpand(row,open));
      open.title='Expand in the job drawer';actions.append(open);
    }
    details.append(actions);
    return details;
  }
  function embedded() {
    try{return window.parent!==window && window.frameElement?.dataset.mosesNative==='true';}
    catch{return false;}
  }
  async function mountWorkspace(fetchJSON,enterAccounting) {
    const key=new URLSearchParams(location.search).get('moses_view');
    document.documentElement.classList.add('moses-native-frame');
    try{
      const spec=await fetchJSON('/doorks-assistant/pds/chat-workspaces/'+encodeURIComponent(key));
      const nav=document.getElementById(spec.nav);
      if(!nav || nav.disabled || nav.hidden || nav.style.display==='none')throw Error('This workspace is unavailable for your role.');
      if(spec.key==='technical'){location.replace('/pds/technical-documents');return;}
      if(spec.nav==='navAccounting'){
        const section={receivables:'receivables',payables:'payables',bills:'manual-ledger',tax:'overview'}[spec.key];
        if(section){await enterAccounting(section);return;}
      }
      nav.click();
      if(!spec.section)return;
      const host=document.getElementById('workspaceBody');
      const open=()=>{
        if(spec.nav==='navDataCenter'){
          const tab=Array.from(host.querySelectorAll('.pds-data-center-tabs button')).find(b=>b.textContent.trim()===spec.section);
          if(tab){tab.click();return true;}
          return false;
        }
        const card=Array.from(host.querySelectorAll('#pdsBusinessCards button,#pdsAcctHubCards button')).find(b=>
          b.querySelector('span:first-child>span:last-child')?.textContent.trim()===spec.section);
        if(card){card.click();return true;}
        return false;
      };
      if(!open()){
        // Some hub cards arrive after their workspace data.
        const observer=new MutationObserver(()=>{if(open())observer.disconnect();});
        observer.observe(host,{subtree:true,childList:true});
        window.addEventListener('pagehide',()=>observer.disconnect(),{once:true});
      }
    }catch(error){document.getElementById('workspaceBody').textContent=error.message || 'Could not open this workspace.';}
  }
  function workspace(reply,view,current) {
    const shell=el('section','','moses-native-workspace');
    const bar=el('div','','moses-card-controls');
    const expand=button('Expand workspace',()=>{
      if(!current())return;
      if(shell.classList.contains('moses-native-expanded')){close();return;}
      shell.classList.add('moses-native-expanded');
      if(shell.showPopover){shell.setAttribute('popover','manual');shell.showPopover();}
      expand.textContent='Back to chat';
    });
    function close(){
      if(shell.matches(':popover-open'))shell.hidePopover();
      shell.removeAttribute('popover');shell.classList.remove('moses-native-expanded');
      expand.textContent='Expand workspace';expand.focus({preventScroll:true});
    }
    shell.addEventListener('keydown',e=>{if(e.key==='Escape' && shell.classList.contains('moses-native-expanded')){e.preventDefault();close();}});
    const toggle=button('Close workspace',()=>{
      const frame=shell.querySelector('iframe');
      if(frame){if(frame.dataset.edited==='true' && !window.confirm('Close this workspace and discard any unsaved edits?'))return;
        frame.remove();toggle.textContent='Open in chat';expand.hidden=true;
      }else{load();toggle.textContent='Close workspace';expand.hidden=false;}
    });
    bar.append(expand,toggle,expandLink('Open workspace in new tab','/ui?moses_view='+encodeURIComponent(view.key)));shell.append(bar);reply.append(shell);
    function load(){
      if(!current())return;
      const frame=el('iframe');frame.dataset.mosesNative='true';frame.title=view.title;
      frame.src='/ui?moses_view='+encodeURIComponent(view.key);
      const history=reply.closest('.moses-chat-history');
      if(history && !history.dataset.mosesFrameSizing){
        history.dataset.mosesFrameSizing='true';
        const fit=()=>history.style.setProperty('--moses-frame-height',Math.max(130,Math.min(470,history.clientHeight-82))+'px');
        new ResizeObserver(fit).observe(history);fit();
      }
      frame.addEventListener('load',()=>{try{
        frame.contentDocument.addEventListener('input',()=>{frame.dataset.edited='true';});
        frame.contentDocument.addEventListener('keydown',e=>{if(e.key==='Escape' && shell.classList.contains('moses-native-expanded') && !frame.contentDocument.querySelector('dialog[open],.overlay')){
          e.preventDefault();close();
        }});
      }catch{}});
      shell.append(frame);
      frame.addEventListener('load',()=>{if(current() && !shell.classList.contains('moses-native-expanded'))shell.scrollIntoView({block:'nearest'});},{once:true});
    }
    load();
  }
  function schedule(reply, initial, fetchJSON, isCurrent, openJob, changed, fullPage=false) {
    const section = el('section', '', 'moses-inline-schedule');
    const title = el('strong');
    const controls = el('div', '', 'moses-card-controls');
    const list = el('div');
    const status = el('small');
    status.setAttribute('role', 'status');
    const heading=el('div','','moses-card-heading');
    const expand=expandLink('Open full schedule in new tab',scheduleUrl(initial));
    heading.append(title);
    if(!fullPage)heading.append(expand);
    section.append(heading, controls, status, list);
    reply.append(section);
    let card = initial;
    let generation = 0;
    let drag=null,orderPreview=null;
    async function update(mode, offset, page = 0) {
      const token = ++generation;
      if (!isCurrent()) return;
      const day = dateAt(card.day, offset).toISOString().slice(0,10);
      status.textContent = 'Loading schedule…';
      const query = new URLSearchParams({day, mode, person:card.person || '', page:String(page)});
      try {
        const result = await fetchJSON('/doorks-assistant/pds/chat-schedule?' + query);
        if (generation !== token || !isCurrent()) return;
        card = result;
        draw();
      } catch (err) {
        if (generation === token && isCurrent()) status.textContent = err.message || 'Could not load the schedule.';
      }
    }
    function draw() {
      title.textContent = card.title;
      expand.href=scheduleUrl(card);
      const footer=reply.querySelector('.moses-schedule-link');
      if(footer)footer.href=expand.href;
      status.textContent = card.route_note || '';
      controls.replaceChildren();
      list.replaceChildren();orderPreview?.remove();orderPreview=null;drag=null;
      const week = card.mode === 'week';
      const step = week ? 7 : 1;
      const prev = button('‹', () => update(card.mode, -step));
      const next = button('›', () => update(card.mode, step));
      prev.setAttribute('aria-label','Previous ' + card.mode);
      next.setAttribute('aria-label','Next ' + card.mode);
      controls.append(prev);
      for (const [name, mode] of [['Day','day'],['Week','week']]) {
        const toggle = button(name, () => update(mode, 0));
        toggle.setAttribute('aria-pressed', String(card.mode === mode));
        controls.append(toggle);
      }
      controls.append(next);
      if (!card.visits.length) list.append(el('p','No visits on this schedule.'));
      if (card.total > card.size) {
        const pager = el('div', '', 'moses-card-controls');
        const back = button('Previous visits', () => update(card.mode,0,card.page-1));
        const more = button('More visits', () => update(card.mode,0,card.page+1));
        back.disabled = card.page === 0;
        more.disabled = (card.page + 1) * card.size >= card.total;
        const start = card.page * card.size;
        pager.append(back,el('small',(start + 1) + '–' + (start + card.visits.length) + ' of ' + card.total),more);
        list.append(pager);
      }
      const sameCrew=(a,b)=>a.date===b.date && a.visit_snapshot?.employee_ids?.length && !a.tentative && !b.tentative &&
        JSON.stringify([...a.visit_snapshot.employee_ids].sort())===JSON.stringify([...(b.visit_snapshot?.employee_ids || [])].sort());
      async function propose(a,b,after){
        const token=++generation;
        if(!isCurrent() || !sameCrew(a,b))return;
        orderPreview?.remove();orderPreview=null;
        const move={day:a.date,origin:[a.id,a.visit_id],destination:[b.id,b.visit_id],after};
        const write=approval=>fetchJSON('/pds-scheduling/route-order',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...move,approval})});
        try{
          const result=await write('');
          if(token!==generation || !isCurrent())return;
          const preview=orderPreview=el('section','','moses-route-preview');
          preview.append(el('strong','Proposed stop order · '+a.date));
          const stops=el('ol');
          for(const stop of result.stops)stops.append(el('li',stop.customer+' · #'+stop.number));
          preview.append(stops);
          for(const warning of result.overlaps)preview.append(el('p','Check overlap: '+warning));
          const save=button('Save stop order',async()=>{
            if(!isCurrent() || token!==generation || save.disabled)return;
            save.disabled=true;
            try{await write(result.digest);if(isCurrent()){await update(card.mode,0,card.page);changed?.();}}
            catch(err){save.disabled=false;status.textContent=err.message;}
          });
          preview.append(save,button('Cancel reorder',()=>{preview.remove();orderPreview=null;}));
          section.insertBefore(preview,list);save.focus();
        }catch(err){if(isCurrent() && token===generation)status.textContent=err.message;}
      }
      let lastDay = '';
      for (const row of card.visits) {
        if (week && lastDay !== row.date) {
          list.append(el('h4',dateAt(row.date).toLocaleDateString('en-US',{weekday:'long',month:'short',day:'numeric',timeZone:'UTC'})));
          lastDay = row.date;
        }
        const details=ticket(row,(visit,trigger)=>{if(isCurrent())openJob(visit,trigger);});
        const actions=details.querySelector('.moses-ticket-actions');
        if (row.visit_snapshot) {
          const lane=card.visits.filter(v=>sameCrew(row,v)), position=lane.indexOf(row);
          if(lane.length>1){
            if(position>0)actions.append(button('Move earlier',()=>propose(row,lane[position-1],false)));
            if(position<lane.length-1)actions.append(button('Move later',()=>propose(row,lane[position+1],true)));
            const handle=details.querySelector('summary');handle.draggable=true;
            handle.addEventListener('dragstart',e=>{drag=row;e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',row.job_number || 'visit');});
            handle.addEventListener('dragend',()=>{drag=null;});
            details.addEventListener('dragover',e=>{if(drag && drag!==row && sameCrew(drag,row))e.preventDefault();});
            details.addEventListener('drop',e=>{if(drag && drag!==row && sameCrew(drag,row)){
              e.preventDefault();const source=drag;drag=null;propose(source,row,lane.indexOf(source)<position);
            }});
          }
          const edit = button('Edit visit', () => {
            if (!isCurrent()) return;
            edit.hidden = true;
            const form = el('form', '', 'moses-card-edit');
            const field = (label, type, value) => {
              const wrapper = el('label',label);
              const input = el('input');
              input.type = type; input.value = value || '';
              wrapper.append(input); form.append(wrapper);
              return input;
            };
            const snapshot = row.visit_snapshot;
            const day = field('Visit date','date',snapshot.date);
            day.required = true;
            const time = field('Time','time',snapshot.time);
            const order = field('Stop number','number',snapshot.order);
            order.min = '1'; order.max = '99';
            const note = field('Crew instructions','text',snapshot.crew_note);
            note.maxLength = 600;
            let crew=null;
            const roster=el('fieldset','','moses-visit-crew');
            const choose=button('Change crew',async()=>{
              if(!isCurrent())return;
              choose.disabled=true;
              try{
                const directory=await fetchJSON('/pds-scheduling/assignable-staff?visits_only=true');
                if(!form.isConnected || !isCurrent())return;
                crew=new Set(snapshot.employee_ids);
                roster.replaceChildren(el('legend','Assigned crew'));
                const staff=new Map(directory.staff.map(p=>[p.id,p.name]));
                for(const id of crew)if(!staff.has(id))staff.set(id,'Previously assigned · '+id);
                for(const [id,name] of staff){
                  const label=el('label'),check=el('input');check.type='checkbox';check.checked=crew.has(id);
                  check.onchange=()=>check.checked?crew.add(id):crew.delete(id);label.append(check,el('span',name));roster.append(label);
                }
              }catch(err){choose.disabled=false;message.textContent=err.message;}
            });
            roster.append(choose);form.append(roster);
            const save = el('button','Save visit','btn'); save.type = 'submit';
            const cancel = button('Cancel',() => {form.remove();edit.hidden=false;});
            const message = el('small'); message.setAttribute('role','status');
            form.append(save,cancel,message); details.append(form); day.focus();
            form.onsubmit = async event => {
              event.preventDefault();
              if (!isCurrent() || save.disabled) return;
              save.disabled = cancel.disabled = true;
              try {
                const path = '/pds-scheduling/jobs/' + encodeURIComponent(row.id) + '/visits/' + encodeURIComponent(row.visit_id);
                await fetchJSON(path, {method:'PUT',headers:{'Content-Type':'application/json'},
                  body:JSON.stringify({date:day.value,time:time.value,order:order.value ? Number(order.value) : null,
                    ...(crew ? {employee_ids:[...crew]} : {}),crew_note:note.value,expected:{...snapshot,crew_note:snapshot.crew_note || ''}})});
                if (isCurrent()) {await update(card.mode,0,card.page);changed?.();}
              } catch (err) {
                message.textContent = err.message || 'Visit could not be saved.';
                save.disabled = cancel.disabled = false;
              }
            };
          });
          actions.append(edit);
        }
        list.append(details);
      }
    }
    draw();
    return async function readSchedule() {
      const active = generation;
      const snapshot = card;
      const rows = [];
      try {
        for (let i=0; i<Math.max(1,Math.ceil(snapshot.total/snapshot.size)); i++) {
          if (!isCurrent() || generation!==active) return '';
          let part=snapshot;
          if (i!==snapshot.page) {
            const query=new URLSearchParams({day:snapshot.day,mode:snapshot.mode,person:snapshot.person || '',page:String(i)});
            part=await fetchJSON('/doorks-assistant/pds/chat-schedule?'+query);
          }
          if (!isCurrent() || active!==generation) return '';
          if (part.page!==i || part.total!==snapshot.total) {status.textContent='The schedule changed. Refresh the day before reading it.';return '';}
          rows.push(...part.visits);
        }
      } catch {
        if(isCurrent())status.textContent='Could not load the full schedule. Try again.';
        return '';
      }
      return [snapshot.title,...rows.map(row=>[snapshot.mode==='week' && row.date,row.visit_label,row.customer,row.address,
        row.job_number && 'Job number '+row.job_number,(row.crew||[]).join(', ') || 'Unassigned',row.contact,row.phone,row.cell_phone && 'Cell '+row.cell_phone,...(row.instructions||[])].filter(Boolean).join('. ')),
        !rows.length && 'No matching visits.'].filter(Boolean).join('. ');
    };
  }
  function documents(reply, cards) {
    for (const card of cards) {
      const url = new URL(card.url, location.origin);
      if (url.origin !== location.origin || !/^\/(?:receipts\/|documents\/download\/|pds-purchase-orders\/)/.test(url.pathname)) continue;
      const details = el('details','','moses-inline-document');
      const summary=el('summary',[card.title,card.party].filter(Boolean).join(' · '),'moses-card-heading');
      summary.append(expandLink('Open '+(card.title||'document')+' in new tab',url.href));
      details.append(summary);
      details.append(el('div',[card.job && 'Job #' + card.job,card.date].filter(Boolean).join(' · ')));
      const open = el('a','Open original','btn');
      open.href = url.href; open.target = '_blank'; open.rel = 'noopener noreferrer';
      details.append(open);
      details.addEventListener('toggle', () => {
        if (!details.open || details.querySelector('img,iframe')) return;
        if (card.media === 'image') {
          const img = el('img'); img.alt = card.title; img.src = url.href;
          details.insertBefore(img,open);
        } else if (card.media === 'pdf') {
          const frame = el('iframe'); frame.title = card.title; frame.src = url.href;
          details.insertBefore(frame,open);
        }
      });
      reply.append(details);
      if (cards.length === 1) details.open = true;
    }
  }
  function draft(reply, data, current, sendEdits, loadCustomers, lookup) {
    const names = {dispatch:'Dispatch',sales_lead:'Sales lead',task:'Calendar task',personal_timecard:'Timecard',form:'Field paperwork'};
    if (!names[data.kind]) return;
    const labels = {customer:'Customer',address:'Jobsite address',contact:'On-site contact',phone:'Callback number',email:'Email',
      caller_name:'Called in by',date:'Date',job_notes:'Service requested',title:'Task',notes:'Notes',assignee:'Assigned to',start:'Shift start',end:'Shift end',
      lunch_taken:'Lunch taken',lunch_start:'Lunch start',lunch_end:'Lunch end',door_type:'Door type',door_location:'Door location',
      time_in:'Time on site',time_out:'Time off site',tech_notes:'Work performed',parts_used:'Parts used',
      additional_recommendations:'Additional recommendations',recommendations:'Recommendations',parts_required:'Parts required'};
    const form = el('form','','moses-draft-fields');
    const autoCleared = new Set();
    const box = el('details','','moses-draft-card');
    const heading = el('summary','Edit '+names[data.kind].toLowerCase()+' draft'+(data.person?' · '+data.person:''));
    const expand = button('Expand form',()=>{if(current()){dialog.showModal();dialog.append(form);}});
    const dialog = el('dialog','','moses-draft-dialog');
    dialog.setAttribute('aria-label',names[data.kind]+' draft');
    const back = button('Back to chat',()=>dialog.close());
    dialog.append(el('h2',names[data.kind]+' draft'),back);
    box.append(heading);
    if(data.linked_customer)box.append(el('small','Linked customer · '+data.values.customer,'moses-ticket-subtitle'));
    box.append(expand,form,dialog);
    dialog.addEventListener('close',()=>{box.insertBefore(form,dialog);expand.focus();});
    box.open = !reply.querySelector('.moses-review-actions [data-voice-review]');
    const sameContact=String(data.values.caller_name||'').trim().toLowerCase()===String(data.values.contact||'').trim().toLowerCase();
    for (const [key,value] of Object.entries(data.values)) {
      const label = el('label',labels[key]);
      const options = key === 'door_type' ? ['Automatic Door','Man Door','Storefront Door','Herculite Door','Roll Up','Glass','Roll/Swing Gate','Other'] :
        key === 'lunch_taken' ? ['yes','no'] : null;
      const field = el(options ? 'select' : ['job_notes','notes','tech_notes','parts_used','recommendations','parts_required','additional_recommendations'].includes(key) ? 'textarea' : 'input');
      if (options) for(const text of ['',...options]) {const opt=el('option',text || 'Choose…');opt.value=text;field.append(opt);}
      if (field.tagName === 'INPUT') field.type = key === 'date' ? 'date' : ['start','end','time_in','time_out','lunch_start','lunch_end'].includes(key) ? 'time' : 'text';
      field.name=key;field.value=String(value || '');field.maxLength=key==='title'?160:1200;
      label.append(field);form.append(label);
      if(key==='caller_name' && ['dispatch','sales_lead'].includes(data.kind)){
        const different=el('label','Different caller','jl-different');
        const toggle=el('input');toggle.type='checkbox';different.prepend(toggle);label.before(different);
        toggle.checked=!!value && !sameContact;
        label.hidden=!toggle.checked;
        if(label.hidden)field.value='';
        toggle.addEventListener('change',()=>{label.hidden=!toggle.checked;if(toggle.checked)field.focus();else field.value='';sync();});
      }
      if (['dispatch','sales_lead'].includes(data.kind) && ['customer','address','contact'].includes(key)) {
        const list=el('datalist');list.id='moses-'+key+'-'+(++nextListId);
        field.setAttribute('list',list.id);label.append(list);
        const populate=values=>list.replaceChildren(...values.map(value=>{const opt=el('option');opt.value=value;return opt;}));
        populate(data.choices?.[key] || []);
        if(key==='customer' && loadCustomers) {
          field.addEventListener('focus',async()=>{try {const rows=await loadCustomers();if(current())populate(rows.map(row=>row.company_name).filter(Boolean));}catch{}},{once:true});
          field.addEventListener('input',()=>{
            for (const sub of ['address','contact','phone','email']) {
              const child=form.elements.namedItem(sub);
              if(child){child.value='';child.list?.replaceChildren();autoCleared.add(sub);}
            }
          });
        }
      }
      if(key==='email')field.type='email';
      if(key==='phone')field.type='tel';
    }
    const company=form.elements.namedItem('customer');
    const contact=form.elements.namedItem('contact');
    if(company && contact && lookup){
      let generation=0;
      async function refresh(changedKey){
        const ticket=++generation, name=company.value.trim(), person=contact.value.trim();
        if(!current() || !name)return;
        const fields=changedKey==='customer'?['address','contact','phone','email']:['phone','email'];
        const before=Object.fromEntries(fields.map(k=>[k,form.elements.namedItem(k).value]));
        try{
          const result=await lookup(name,person);
          if(!current() || ticket!==generation || name!==company.value.trim() || person!==contact.value.trim())return;
          for(const [key,choices] of Object.entries(result.choices)){
            const list=form.elements.namedItem(key)?.list;
            if(list)list.replaceChildren(...choices.map(value=>{const option=el('option');option.value=value;return option;}));
          }
          for(const key of fields){
            const input=form.elements.namedItem(key);
            if(input.value===before[key] && (!before[key] || (changedKey==='contact' && before[key]===String(data.values[key] || '')))){
              input.value=result.values[key] || '';
            }
          }
          sync();
        }catch{/* Review changes always performs the authoritative directory lookup. */}
      }
      company.addEventListener('change',()=>refresh('customer'));
      contact.addEventListener('change',()=>refresh('contact'));
    }
    const review = el('button','Review changes','btn btn-orange');
    review.type='submit';review.disabled=true;
    const changed = ()=>Object.fromEntries([...new FormData(form)].filter(([key,value])=>!autoCleared.has(key) && value!==String((key==='caller_name' && sameContact?'':data.values[key])||'')));
    function sync(){
      const dirty=Object.keys(changed()).length>0;
      review.disabled=!dirty;
      box.dataset.dirty=String(dirty);
      const approve=reply.querySelector('.moses-review-actions .btn-orange');
      if(approve)approve.disabled=dirty || !current();
    }
    form.addEventListener('input',event=>{autoCleared.delete(event.target.name);sync();});
    form.append(review);
    form.onsubmit=async event=>{
      event.preventDefault();
      if(!current()){review.disabled=true;return;}
      const edits=changed();
      if(!Object.keys(edits).length)return;
      if(dialog.open)dialog.close();
      review.disabled=true;
      await sendEdits(edits);
      if(current())sync();
    };
    reply.insertBefore(box,reply.querySelector('.moses-review-actions'));
  }
  window.PdsMosesCards = {phoneLinks, schedule, scheduleUrl, documents, draft, ticket, workspace, mountWorkspace, embedded};
})();
