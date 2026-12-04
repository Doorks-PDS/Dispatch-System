(() => {
  const make = (tag, className, text) => {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text) el.textContent = text;
    return el;
  };
  function button(name, className = '') {
    const el = make('button', className, name);
    el.type = 'button';
    return el;
  }
  function snapshot(job) {
    const same = !job.scheduled_date || job.date === job.scheduled_date;
    return {
      id: 'primary', date: job.date || '', crew_note: job.crew_note || '', technician_notes: job.technician_notes || {},
      employee_ids: [...new Set([...(job.assigned_employee_ids || []), ...(job.assigned_technician_ids || []),
        job.assigned_lead_id].filter(Boolean))],
      time: job.published_visit_time ?? (same ? job.scheduled_time || '' : ''),
      order: String(job.published_stop_order ?? (same ? job.stop_order || '' : ''))
    };
  }
  async function write(fetchJSON, id, visit, fields, expected) {
    const url = '/pds-scheduling/jobs/' + encodeURIComponent(id) + '/visits/' + encodeURIComponent(visit);
    const result = await fetchJSON(url, {method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...fields, expected})});
    if (!result.ok || result.job?.id !== id || result.visit_id !== visit) throw Error('Schedule save could not be verified');
    return result.job;
  }
  function editor(job, selectedId, fetchJSON, onSave, openCrew=false) {
    const visits = [snapshot(job), ...(job.schedule_visits || [])];
    let selected = visits.find(v => v.id === selectedId) || visits[0];
    let creating = false, crewIds = [], staff = [], previousNames = {}, busy = false;
    const plan = make('section', 'pds-visit-editor');
    plan.setAttribute('aria-label', 'Ticket schedule');
    const head = make('header', 'pds-visit-head');
    const visitSelect = make('select'); visitSelect.setAttribute('aria-label','Select visit day');
    const add = button('+ Visit day', 'visit-add');
    head.append(make('strong', '', 'Schedule'+(job.job_number?' · #'+job.job_number:'')), visitSelect, add);
    const row = make('div','pds-visit-controls');
    const crew = button('Technician', 'visit-choice'); crew.setAttribute('aria-label','Technicians');
    const dateInput = make('input'); dateInput.type = 'date'; dateInput.required = true;
    dateInput.setAttribute('aria-label','Visit date');
    const timing = button('Time / stop', 'visit-choice'); timing.setAttribute('aria-label','Time or stop order');
    const notifyToggle = button('Notify', 'visit-notify'); notifyToggle.title = 'Notify customer';
    notifyToggle.setAttribute('aria-label','Notify customer'); notifyToggle.setAttribute('aria-expanded','false');
    const save = button('Save', 'visit-save'); save.setAttribute('aria-label','Save schedule');
    row.append(crew, dateInput, timing, notifyToggle, save);
    const roster = make('div','visit-roster'); roster.hidden = true;
    const clock = make('div','visit-clock'); clock.hidden = true;
    const timeInput = make('input'); timeInput.type = 'time';
    const orderInput = window.PdsWork617.stopOrder('');
    const field = (title, input) => {const label = make('label','',title); label.append(input);return label;};
    clock.append(field('Time',timeInput), field('Stop order',orderInput));
    const note = make('small','visit-note'); note.setAttribute('role','status');
    const instructions = make('details', 'visit-instructions');
    const instructionsTitle = make('summary', '', 'Visit note');
    const recipient = make('select');
    const instruction = make('textarea');
    instruction.rows = 1; instruction.maxLength = 600;
    instruction.placeholder = 'Instructions for this visit';
    instructions.append(instructionsTitle, field('Crew or technician', recipient), field('Note for reminders', instruction));
    let crewNote = '', personalNotes = {};
    function showInstructions() {
      const previous = recipient.value;
      recipient.replaceChildren(new Option('Whole crew',''));
      for (const id of crewIds) {
        const name = staff.find(person => person.id === id)?.name || previousNames[id] || 'Previous assignee';
        recipient.add(new Option(name + (personalNotes[id] ? ' · saved' : ''), id));
      }
      recipient.value = crewIds.includes(previous) ? previous : '';
      instruction.value = recipient.value ? personalNotes[recipient.value] || '' : crewNote;
    }
    recipient.onchange = () => { instruction.value = recipient.value ? personalNotes[recipient.value] || '' : crewNote; };
    instruction.oninput = () => {
      if (recipient.value) personalNotes[recipient.value] = instruction.value;
      else crewNote = instruction.value;
    };
    const staffReminder = window.PdsWork617.reminders(fetchJSON, () => dateInput.value, () => {
      const savedNotes = selected.technician_notes || {};
      const dirty = creating || dateInput.value !== selected.date ||
        crewIds.length !== selected.employee_ids.length || crewIds.some(id=>!selected.employee_ids.includes(id)) ||
        timeInput.value !== (selected.time || '') || String(orderInput.value || '') !== String(selected.order || '') ||
        crewNote !== (selected.crew_note || '') || crewIds.some(id=>(personalNotes[id] || '') !== (savedNotes[id] || ''));
      return dirty ? {error:'Save the schedule changes to send this visit’s reminder.'} :
        {job_id:job.id, visit_id:selected.id};
    });
    plan.addEventListener('input', () => staffReminder.syncScope());
    plan.addEventListener('change', () => staffReminder.syncScope());
    plan.append(head,row,roster,clock,instructions,staffReminder,note);
    const fold = (btn, panel, open) => {panel.hidden = !open;btn.setAttribute('aria-expanded', String(open));};
    const formatDay = iso => iso ? new Date(iso+'T12:00:00').toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'}) : 'Undated';
    function options() {
      visitSelect.replaceChildren();
      for (const v of visits.slice().sort((a,b)=>a.date.localeCompare(b.date))) visitSelect.add(new Option(formatDay(v.date),v.id));
      if (creating) visitSelect.add(new Option('New visit',selected.id));
      visitSelect.value = selected.id;
      visitSelect.hidden = visits.length === 1 && !creating;
      add.textContent = creating ? 'Cancel new day' : '+ Visit day';
    }
    function showCrew() {
      const names = crewIds.map(id => staff.find(s=>s.id===id)?.name || previousNames[id] || 'Previous assignee');
      crew.textContent = names.length ? names[0]+(names.length>1?' +'+(names.length-1):'') : 'Technician';
      crew.title = names.join(', ') || 'Select technicians';
      roster.replaceChildren();
      const options = [...staff, ...crewIds.filter(id=>!staff.some(p=>p.id===id)).map(id=>({id,name:previousNames[id] || 'Previous assignee', previous:true}))];
      let addedPrevious=false;
      for (const person of options) {
        if(person.previous && !addedPrevious){
          roster.append(make('small','visit-previous','Previously assigned'));
          addedPrevious=true;
        }
        const checkbox = make('input'); checkbox.type = 'checkbox';checkbox.checked = crewIds.includes(person.id);
        const label = make('label'); label.append(checkbox,document.createTextNode(person.name));roster.append(label);
        checkbox.onchange = () => {
          crewIds = checkbox.checked ? [...crewIds,person.id] : crewIds.filter(id=>id!==person.id);
          showCrew(); [...roster.querySelectorAll('input')][options.indexOf(person)]?.focus();
        };
      }
      showInstructions();
      if (!options.length) roster.textContent = 'No technicians available.';
    }
    function showTime() {
      const order = Number(orderInput.value), value = timeInput.value;
      const ordinals = ['First','Second','Third','Fourth','Fifth','Sixth','Seventh','Eighth','Ninth','Tenth'];
      const parts = [];
      if (order>0) parts.push(ordinals[order-1] ? ordinals[order-1]+' job' : 'Stop '+order);
      if (value) {const [h,m] = value.split(':');parts.push((Number(h)%12||12)+':'+m+(Number(h)<12?' AM':' PM'));}
      timing.textContent = parts.join(' · ') || 'Time / stop';timing.title = timing.textContent;
    }
    function display(v) {
      selected = v;
      crewNote = v.crew_note || '';
      personalNotes = {...v.technician_notes};
      instructions.open = false;
      recipient.value = "";
      const draft = v.id==='primary' && (job.planned_employee_ids?.length || job.planned_employee_id || job.scheduled_time || job.stop_order || job.scheduled_date);
      dateInput.value = draft ? job.scheduled_date || v.date : v.date;
      crewIds = [...(draft && job.planned_employee_ids?.length ? job.planned_employee_ids :
        draft && job.planned_employee_id ? [job.planned_employee_id] : v.employee_ids)];
      timeInput.value = draft ? job.scheduled_time ?? v.time : v.time;
      orderInput.value = draft ? job.stop_order ?? v.order : v.order;
      fold(crew,roster,false);fold(timing,clock,false);
      showCrew();showTime();options();note.textContent='';
      dateInput.dispatchEvent(new Event('change'));
      staffReminder.syncScope();
    }
    crew.onclick = () => {fold(timing,clock,false);fold(crew,roster,roster.hidden);};
    timing.onclick = () => {fold(crew,roster,false);fold(timing,clock,clock.hidden);};
    timeInput.oninput = orderInput.oninput = showTime;
    visitSelect.onchange = () => {
      const v = visits.find(item=>item.id===visitSelect.value);
      if(v){creating=false;display(v);}
    };
    let origin = selected;
    add.onclick = () => {
      if(creating){creating=false;display(origin);return;}
      origin=selected;
      const last=visits.map(v=>v.date).filter(Boolean).sort().pop();
      const next=new Date(last ? last+'T12:00:00' : Date.now()); next.setDate(next.getDate()+1);
      const date=[next.getFullYear(), String(next.getMonth()+1).padStart(2,'0'), String(next.getDate()).padStart(2,'0')].join('-');
      creating=true;display({id:crypto.randomUUID(),date,employee_ids:crewIds.filter(id=>staff.some(p=>p.id===id)),time:'',order:''});
      dateInput.focus();
    };
    save.onclick = async () => {
      if(busy || !dateInput.reportValidity() || !orderInput.reportValidity())return;
      busy=true; instructions.inert=true; row.inert=true;head.inert=true;roster.inert=true;clock.inert=true;
      note.textContent='Saving…';
      try{
        const result=await write(fetchJSON,job.id,selected.id,{
          date:dateInput.value, employee_ids:crewIds, time:timeInput.value, order:Number(orderInput.value)||null,
          crew_note:crewNote, technician_notes:Object.fromEntries(crewIds.filter(id=>personalNotes[id]?.trim()).map(id=>[id,personalNotes[id]]))
        },creating?null:selected);
        await onSave(result,selected.id);
      }catch(error){note.textContent=error.message||String(error);}
      finally{busy=false;instructions.inert=false;row.inert=false;head.inert=false;roster.inert=false;clock.inert=false;}
    };
    display(selected);
    const load=async()=>{
      crew.disabled=true;add.disabled=true;
      try{
        const query=new URLSearchParams({field_only:'true',job_id:job.id});
        const response=await fetchJSON('/pds-scheduling/assignable-staff'+'?'+query);
        previousNames=response.previous_names || {};
        staff=response.staff.sort((a,b)=>a.name.localeCompare(b.name));showCrew();crew.disabled=false;add.disabled=false;if(openCrew){fold(crew,roster,true);openCrew=false;}}
      catch(error){note.textContent='Technicians unavailable. ';const retry=button('Reload staff');retry.onclick=load;note.append(retry);}
    };
    load();
    return {plan, notifyToggle, dateInput, timeInput, note};
  }
  window.PdsDispatchVisits={editor,write};
})();
