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
    const crew = button('Staff', 'visit-choice'); crew.setAttribute('aria-label','Assigned staff');
    const dateInput = make('input'); dateInput.type = 'date'; dateInput.required = true;
    dateInput.setAttribute('aria-label','Visit date');
    const timing = button('Time / stop', 'visit-choice'); timing.setAttribute('aria-label','Time or stop order');
    const notifyToggle = button('Customer', 'visit-notify'); notifyToggle.title = 'Notify customer';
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
    const instructions = make('section', 'visit-instructions');
    const noteFields = make('div','visit-note-fields');
    const instructionsTitle = window.PdsWork617.foldButton('Visit instructions',noteFields);
    const choices = make('div','crew-channel-picker');
    choices.setAttribute('role','group');choices.setAttribute('aria-label','Instructions for');
    const instruction = make('textarea');
    instruction.rows=2;instruction.maxLength=600;instruction.placeholder='Instructions for this visit';
    noteFields.append(choices,field('Saved with the schedule',instruction));
    instructions.append(instructionsTitle,noteFields);
    let crewNote='',personalNotes={},recipient='';
    function showInstructions() {
      if(!crewIds.includes(recipient))recipient='';
      choices.replaceChildren();
      for(const id of ['',...crewIds]){
        const label=id?(staff.find(person=>person.id===id)?.name || previousNames[id] || 'Previous assignee'):'Whole crew';
        const choice=button(label,'btn');
        choice.setAttribute('aria-pressed',String(id===recipient));
        choice.onclick=()=>{recipient=id;showInstructions();instruction.focus();};
        choices.append(choice);
      }
      instruction.value=recipient ? personalNotes[recipient]||'' : crewNote;
    }
    instruction.oninput=()=>{
      if(recipient)personalNotes[recipient]=instruction.value;
      else crewNote=instruction.value;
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
    if(job.visit_note_history?.length){
      const history=document.createElement('details');
      history.append(make('summary','','Previous visit instructions'));
      for(const visit of [...job.visit_note_history].reverse()){
        history.append(make('strong','',visit.date));
        if(visit.crew_note)history.append(make('p','','Crew: '+visit.crew_note));
        for(const [id,text] of Object.entries(visit.technician_notes||{})){
          history.append(make('p','',(previousNames[id]||staff.find(p=>p.id===id)?.name||'Individual instruction')+' · '+text));
        }
      }
      plan.append(history);
    }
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
      crew.textContent = names.length ? names[0]+(names.length>1?' +'+(names.length-1):'') : 'Staff';
      crew.title = names.join(', ') || 'Select staff';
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
      if (!options.length) roster.textContent = 'No staff available.';
    }
    function showTime() {
      const order = Number(orderInput.value), value = timeInput.value;
      const ordinals = ['First','Second','Third','Fourth','Fifth','Sixth','Seventh','Eighth','Ninth','Tenth'];
      const parts = [];
      if (order>0) parts.push(ordinals[order-1] ? ordinals[order-1]+' job' : 'Stop '+order);
      if (value) {const [h,m] = value.split(':');parts.push((Number(h)%12||12)+':'+m+(Number(h)<12?' AM':' PM'));}
      timing.textContent = parts.join(' · ') || 'Time / stop';timing.title = timing.textContent;
    }
    const dayNotes=new Map();
    let editingDay='';
    dateInput.addEventListener('change',()=>{
      if(dateInput.value===editingDay)return;
      dayNotes.set(editingDay,{crewNote,personalNotes:{...personalNotes}});
      editingDay=dateInput.value;
      const prior=dayNotes.get(editingDay);
      crewNote=prior?.crewNote||'';personalNotes={...prior?.personalNotes};
      showInstructions();
    });
    function display(v) {
      dayNotes.clear();editingDay=v.date;
      selected = v;
      crewNote = v.crew_note || '';
      personalNotes = {...v.technician_notes};
      if(!noteFields.hidden)instructionsTitle.click();
      recipient="";
      const draft = v.id==='primary' && (job.planned_employee_ids?.length || job.planned_employee_id || job.scheduled_time || job.stop_order || job.scheduled_date);
      dateInput.value = v.id==='primary' ? (job.calendar_visit_date ?? (draft ? job.scheduled_date || v.date : v.date)) : v.date;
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
      creating=true;display({id:crypto.randomUUID(),date:'',employee_ids:crewIds.filter(id=>staff.some(p=>p.id===id)),time:'',order:''});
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
        const query=new URLSearchParams({visits_only:'true',job_id:job.id});
        const response=await fetchJSON('/pds-scheduling/assignable-staff'+'?'+query);
        previousNames=response.previous_names || {};
        staff=response.staff.sort((a,b)=>a.name.localeCompare(b.name));showCrew();crew.disabled=false;add.disabled=false;if(openCrew){fold(crew,roster,true);openCrew=false;}}
      catch(error){note.textContent='Staff unavailable. ';const retry=button('Reload staff');retry.onclick=load;note.append(retry);}
    };
    load();
    const notificationVisit=()=>{
      if (creating || !dateInput.value || dateInput.value!==selected.date ||
          timeInput.value!==(selected.time||''))return null;
      return {id:selected.id,date:dateInput.value,time:timeInput.value};
    };
    return {plan, notifyToggle, dateInput, timeInput, note, notificationVisit};
  }
  window.PdsDispatchVisits={editor,write};
})();
