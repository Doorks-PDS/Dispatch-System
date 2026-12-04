(() => {
  'use strict';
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
  function dateAt(day, offset = 0) {
    const date = new Date(day + 'T12:00:00Z');
    date.setUTCDate(date.getUTCDate() + offset);
    return date;
  }
  function schedule(reply, initial, fetchJSON, isCurrent, openJob) {
    const section = el('section', '', 'moses-inline-schedule');
    const title = el('strong');
    const controls = el('div', '', 'moses-card-controls');
    const list = el('div');
    const status = el('small');
    status.setAttribute('role', 'status');
    section.append(title, controls, status, list);
    reply.append(section);
    let card = initial;
    let generation = 0;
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
      status.textContent = '';
      controls.replaceChildren();
      list.replaceChildren();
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
      let lastDay = '';
      for (const row of card.visits) {
        if (week && lastDay !== row.date) {
          list.append(el('h4',dateAt(row.date).toLocaleDateString('en-US',{weekday:'long',month:'short',day:'numeric',timeZone:'UTC'})));
          lastDay = row.date;
        }
        const details = el('details');
        details.append(el('summary',[row.visit_label,row.customer].filter(Boolean).join(' · ')));
        const info = [row.address, row.job_number && 'Job #' + row.job_number, row.status,
          row.crew.join(', ') || (row.assigned ? 'Assigned' : 'Unassigned'),
          [row.contact,row.phone].filter(Boolean).join(' · '), ...(row.instructions || [])];
        if (row.tentative) info.unshift('Tentative');
        for (const value of info.filter(Boolean)) details.append(el('div',value));
        const open = button('Open job ticket', () => {if (isCurrent()) openJob(row,open);});
        details.append(open);
        if (row.visit_snapshot) {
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
                    crew_note:note.value,expected:{...snapshot,crew_note:snapshot.crew_note || ''}})});
                if (isCurrent()) await update(card.mode,0,card.page);
              } catch (err) {
                message.textContent = err.message || 'Visit could not be saved.';
                save.disabled = cancel.disabled = false;
              }
            };
          });
          details.append(edit);
        }
        list.append(details);
      }
    }
    draw();
  }
  function documents(reply, cards) {
    for (const card of cards) {
      const url = new URL(card.url, location.origin);
      if (url.origin !== location.origin || !/^\/(?:receipts\/|documents\/download\/|pds-purchase-orders\/)/.test(url.pathname)) continue;
      const details = el('details','','moses-inline-document');
      details.append(el('summary',[card.title,card.party].filter(Boolean).join(' · ')));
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
  function draft(reply, data, current, sendEdits) {
    const names = {dispatch:'Dispatch',sales_lead:'Sales lead',task:'Calendar task',personal_timecard:'Timecard',form:'Field paperwork'};
    if (!names[data.kind]) return;
    const labels = {customer:'Customer',address:'Jobsite address',contact:'Contact',phone:'Callback number',email:'Email',
      date:'Date',job_notes:'Service requested',title:'Task',notes:'Notes',assignee:'Assigned to',start:'Shift start',end:'Shift end',
      lunch_taken:'Lunch taken',lunch_start:'Lunch start',lunch_end:'Lunch end',door_type:'Door type',door_location:'Door location',
      time_in:'Time on site',time_out:'Time off site',tech_notes:'Work performed',parts_used:'Parts used',
      additional_recommendations:'Additional recommendations',recommendations:'Recommendations',parts_required:'Parts required'};
    const form = el('form','','moses-draft-fields');
    const box = el('details','','moses-draft-card');
    const heading = el('summary','Edit '+names[data.kind].toLowerCase()+' draft'+(data.person?' · '+data.person:''));
    const expand = button('Expand form',()=>{if(current()){dialog.showModal();dialog.append(form);}});
    const dialog = el('dialog','','moses-draft-dialog');
    dialog.setAttribute('aria-label',names[data.kind]+' draft');
    const back = button('Back to chat',()=>dialog.close());
    dialog.append(el('h2',names[data.kind]+' draft'),back);
    box.append(heading,expand,form,dialog);
    dialog.addEventListener('close',()=>{box.insertBefore(form,dialog);expand.focus();});
    box.open = !reply.querySelector('.moses-review-actions [data-voice-review]');
    for (const [key,value] of Object.entries(data.values)) {
      const label = el('label',labels[key]);
      const options = key === 'door_type' ? ['Automatic Door','Man Door','Storefront Door','Herculite Door','Roll Up','Glass','Roll/Swing Gate','Other'] :
        key === 'lunch_taken' ? ['yes','no'] : null;
      const field = el(options ? 'select' : ['job_notes','notes','tech_notes','parts_used','recommendations','parts_required','additional_recommendations'].includes(key) ? 'textarea' : 'input');
      if (options) for(const text of ['',...options]) {const opt=el('option',text || 'Choose…');opt.value=text;field.append(opt);}
      if (field.tagName === 'INPUT') field.type = key === 'date' ? 'date' : ['start','end','time_in','time_out','lunch_start','lunch_end'].includes(key) ? 'time' : 'text';
      field.name=key;field.value=String(value || '');field.maxLength=key==='title'?160:1200;
      label.append(field);form.append(label);
    }
    const review = el('button','Review changes','btn btn-orange');
    review.type='submit';review.disabled=true;
    const changed = ()=>Object.fromEntries([...new FormData(form)].filter(([key,value])=>value!==String(data.values[key]||'')));
    function sync(){
      const dirty=Object.keys(changed()).length>0;
      review.disabled=!dirty;
      box.dataset.dirty=String(dirty);
      const approve=reply.querySelector('.moses-review-actions .btn-orange');
      if(approve)approve.disabled=dirty || !current();
    }
    form.addEventListener('input',sync);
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
  window.PdsMosesCards = {schedule, documents, draft};
})();
