(() => {
  'use strict';
  const endpoint='/pds-scheduling/paperwork/document-routing';
  function node(tag,text,cls){
    const n=document.createElement(tag);
    if(text)n.textContent=text;
    if(cls)n.className=cls;
    return n;
  }
  function button(text,run,cls='btn'){
    const n=node('button',text,cls);n.type='button';n.onclick=run;return n;
  }
  function toggle(text){
    const label=node('label',null,'pds-owner-switch');
    const box=node('input',null,'billing-switch');box.type='checkbox';box.setAttribute('role','switch');
    label.append(box,document.createTextNode(text));return {label,box};
  }
  function selection(kind,bar,openBoard,fetchJSON){
    const all=toggle('Select all'), boxes=new Map(), status=node('small'), title=kind==='invoice'?'invoices':'estimates';
    status.setAttribute('role','status');
    const draft=button('Moses · Draft '+title,async()=>{
      const ids=new Set([...boxes].filter(([,b])=>b.checked).map(([id])=>id));
      if(!ids.size)return;
      draft.disabled=all.box.disabled=true;
      boxes.forEach(b=>b.disabled=true);
      status.textContent='';
      try{
        const board=await fetchJSON('/moses-action-center/pds/billing-board?personal=true');
        if(!bar.isConnected)return;
        const rows=board.rows.filter(r=>r.kind===kind && ids.has(r.job_id) && !r.draft && !r.number && !r.multi && r.bucket==='To prepare');
        const selected=rows.length?await window.PDSBillingBoard.confirmJobs(kind,rows,bar):[];
        if(rows.length && !selected.length)return;
        const failures=[];
        for(const row of selected){
          if(!bar.isConnected || document.body.dataset.platform!=='pds')return;
          try{await window.PDSBillingBoard.api(window.PDSBillingBoard.url(row,'/prepare')+'?personal=true',window.PDSBillingBoard.draftBody(row));}
          catch(error){failures.push(row.customer+' · '+error.message);}
        }
        if(!bar.isConnected)return;
        const skipped=ids.size-new Set(rows.map(r=>r.job_id)).size;
        if(skipped)failures.push(skipped+' already drafted or needing individual review.');
        openBoard(kind,failures.join(' '),selected.length>0 || board.rows.some(r=>r.kind===kind && ids.has(r.job_id) && (r.draft||r.number)));
      }catch(error){status.textContent=error.message;}
      finally{boxes.forEach(b=>b.disabled=false);sync();}
    },'btn pds-moses-tool pds-moses-draft');
    function sync(){
      const count=[...boxes.values()].filter(b=>b.checked).length;
      draft.disabled=!count;all.box.disabled=!boxes.size;all.box.checked=boxes.size>0 && count===boxes.size;
      all.box.indeterminate=count>0 && count<boxes.size;
    }
    all.box.onchange=()=>{boxes.forEach(b=>b.checked=all.box.checked);sync();};
    const group=node('div',null,'pds-todo-draft-actions');group.append(draft,all.label);bar.append(group,status);sync();
    return (job,heading)=>{
      const item=toggle('Draft');item.label.classList.add('pds-ticket-toggle');
      item.box.setAttribute('aria-label','Include '+job.customer+' '+(job.job_number||'')+' in '+title);
      item.box.onchange=sync;boxes.set(job.id,item.box);heading.append(item.label);sync();
    };
  }
  async function settings(host,back,fetchJSON){
    host.replaceChildren(button('← Business Settings',back));
    const card=node('form',null,'card pds-routing-settings'),status=node('p');
    host.append(card);card.append(node('h3','Document assignments'),status);status.setAttribute('role','status');
    try{
      const {settings:config,staff,doors}=await fetchJSON(endpoint);if(!host.isConnected)return;
      const enabled=toggle('Automatically assign documents');enabled.box.checked=config.enabled;
      card.append(enabled.label);
      function ownerSelect(label,value,empty){
        const field=node('label',null,'pds-owner-field'),sel=node('select',null,'input');
        sel.setAttribute('aria-label',label);sel.append(new Option(empty,''));
        for(const p of staff)sel.append(new Option(p.name,p.id));
        sel.value=value||'';field.append(node('span',label),sel);return {field,sel};
      }
      const invoice=ownerSelect('Invoice owner',config.invoice_owner,'Unassigned');
      card.append(invoice.field,node('h4','Estimate owners'));
      const grid=node('div',null,'pds-owner-grid'), owners=new Map();
      for(const door of doors){const item=ownerSelect(door,config.specialties[door],'Use rotation');grid.append(item.field);owners.set(door,item.sel);}
      card.append(grid,node('h4','Rotate remaining estimates'));
      const rotation=node('div',null,'pds-owner-roster'),members=new Map();
      const ordered=[...config.rotation,...staff.map(p=>p.id).filter(id=>!config.rotation.includes(id))];
      for(const id of ordered){const person=staff.find(p=>p.id===id);if(!person)continue;
        const item=toggle(person.name);item.box.checked=config.rotation.includes(id);rotation.append(item.label);members.set(id,item.box);
      }
      const save=button('Save assignments',null,'btn btn-orange');save.type='submit';card.append(rotation,save,status);
      let revision=config.revision;
      card.onsubmit=async e=>{
        e.preventDefault();save.disabled=true;
        const specialties=Object.fromEntries([...owners].map(([d,s])=>[d,s.value]).filter(([,v])=>v));
        try{const result=await fetchJSON(endpoint,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
          enabled:enabled.box.checked,invoice_owner:invoice.sel.value,specialties,rotation:[...members].filter(([,b])=>b.checked).map(([id])=>id),revision
        })});revision=result.settings.revision;status.textContent='Assignments saved.';
        if(enabled.box.checked)await fetchJSON(endpoint+'/apply',{method:'POST'});
        }catch(error){status.textContent=error.message;}finally{save.disabled=false;}
      };
    }catch(error){status.textContent=error.message;}
  }
  function billingList(card,id,heading,fields){
    const source=card.querySelector(id), box=node('section',null,'pds-billing-options');
    const block=source.parentElement;block.hidden=true;
    const top=node('div',null,'pds-draft-toolbar'), rows=node('div',null,'pds-option-rows');
    const get=()=>[...rows.children].map(row=>[...row.querySelectorAll('input')].map(i=>i.value.trim()));
    const sync=()=>{source.value=get().filter(v=>v.some(Boolean)).map(v=>v.join(' | ')).join('\n');source.dispatchEvent(new Event('change'));};
    function row(values){
      const line=node('div',null,'pds-option-row');
      fields.forEach((name,i)=>{const input=node('input',null,'input');input.setAttribute('aria-label',name);input.placeholder=name;
        if(name==='Rate %'){input.type='number';input.min='0';input.max='100';input.step='any';}
        input.value=values[i]||'';input.oninput=sync;line.append(input);});
      line.append(button('Remove',()=>{line.remove();sync();}));rows.append(line);return line;
    }
    top.append(node('h4',heading),button(fields.length>1?'+ City':'+ Term',()=>row([]).firstChild.focus()));
    box.append(top,rows);block.after(box);
    return {load(){rows.replaceChildren();for(const s of source.value.split('\n').filter(Boolean))row(s.split('|').map(v=>v.trim()));},
      validate(){return get().every(v=>v.every(Boolean) && (fields.length===1 || (Number.isFinite(+v[1]) && +v[1]>=0 && +v[1]<=100)));}};
  }
  window.PDSOfficeWorkflow={selection,settings,billingList,endpoint};
})();
