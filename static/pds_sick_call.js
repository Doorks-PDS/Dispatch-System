(() => {
  'use strict';
  // Both the office shortcut and Moses submit the same approved time-off record.
  async function show(host, draft, {request, scope, onSaved}) {
    const token = scope();
    const valid = () => host.isConnected && token === scope();
    const card = document.createElement('form');
    card.className = 'pds-sick-review';
    const heading = document.createElement('strong'); heading.textContent = 'Out sick';
    const status = document.createElement('small'); status.setAttribute('role','status');
    card.append(heading, status); host.append(card);
    status.textContent = 'Loading employees…';
    const labeled = (text, element) => {
      const label = document.createElement('label'); label.append(text, element); card.insertBefore(label, status);
      element.className = 'input'; element.setAttribute('aria-label', text); return label;
    };
    const button = (text, type, handler) => {
      const b = document.createElement('button'); b.type = type; b.className = 'btn'; b.textContent = text;
      if (handler) b.onclick = handler; return b;
    };
    try {
      const options = await request('/timeoff/out-sick');
      if (!valid()) { card.remove(); return; }
      const employee = document.createElement('select'); employee.required = true;
      employee.add(new Option('Select employee', ''));
      for (const row of options.employees) employee.add(new Option(row.name, row.id));
      employee.value = draft?.employee_id || (!options.office && options.employees[0]?.id) || '';
      if(!options.office)employee.disabled=true;
      labeled('Employee', employee);
      const extra=document.createElement('details');
      if(options.office && options.employees.length>1){
        const title=document.createElement('summary');title.textContent='Add employees';extra.append(title);
        for(const person of options.employees){
          const entry=document.createElement('label'),box=document.createElement('input');
          box.type='checkbox';box.value=person.id;entry.append(box,' '+person.name);extra.append(entry);
        }
        card.insertBefore(extra,status);
      }
      const start = document.createElement('input'); start.type = 'date'; start.required = true;
      start.value = draft ? draft.start_date : options.today; labeled('Start date', start);
      const end = document.createElement('input'); end.type = 'date';
      end.value = draft?.end_date || start.value; end.min = start.value;
      const endLabel = labeled('Last day out', end);
      const longer = button('Multiple days', 'button', () => {
        endLabel.hidden = !endLabel.hidden; longer.textContent = endLabel.hidden ? 'Multiple days' : 'One day';
        end.required = !endLabel.hidden; end.value = start.value; if (end.required) end.focus();
      });
      endLabel.hidden = !end.value || end.value === start.value;
      end.required = !endLabel.hidden;
      if (end.required) longer.textContent = 'One day';
      start.oninput = () => { end.min = start.value; if (endLabel.hidden || end.value < start.value) end.value = start.value; };
      const submit = button('Record out sick', 'submit'); submit.className += ' btn-orange';
      const cancel = button('Cancel', 'button', () => card.remove());
      const actions = document.createElement('div'); actions.className = 'pds-sick-actions';
      actions.append(longer, submit, cancel); card.insertBefore(actions, status); status.textContent = '';
      card.onsubmit = async event => {
        event.preventDefault();
        if (submit.disabled || !valid() || !card.reportValidity()) return;
        const payload = {employee_id:employee.value, start_date:start.value, end_date:endLabel.hidden ? start.value : end.value};
        payload.employee_ids=[...extra.querySelectorAll('input:checked')].map(box=>box.value);
        const fields = [...card.elements].filter(el=>!el.disabled); fields.forEach(el => el.disabled = true);
        status.textContent = 'Saving…';
        try {
          const result = await request('/timeoff/out-sick', {method:'POST', headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
          if (!valid()) return;
          const row = result.item;
          if (!['pending','approved'].includes(row?.status) || !result.items?.some(r=>r.employee_id===payload.employee_id) ||
              row.start_date !== payload.start_date || row.end_date !== payload.end_date) throw Error('Check the time-off list before retrying.');
          const dates = row.start_date + (row.end_date !== row.start_date ? ' through ' + row.end_date : '');
          status.textContent = result.items.map(r=>r.employee_name).join(', ')+' · '+dates+' · '+row.status+'. Out sick appears in Time Off and Time Card.';
          card.replaceChildren(heading,status); onSaved?.(row);
        } catch (error) {
          if (valid()) { status.textContent = error.message; fields.forEach(el => el.disabled = false); }
        }
      };
    } catch (e) {
      status.textContent = 'Could not load employees. ' + e.message;
      card.append(button('Retry', 'button', () => { card.remove(); if (valid()) show(host,draft,{request,scope,onSaved}); }));
    }
  }
  window.PDSSickCall = {show};
})();
