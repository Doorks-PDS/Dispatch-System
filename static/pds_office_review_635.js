/* PDS field and office reviews. Draft choices stay local until the existing Save action. */
(() => {
  'use strict';
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(text, action) {
    const b = el('button', text, 'btn'); b.type = 'button'; b.onclick = action; return b;
  }
  async function request(path, options) {
    const r = await fetch(path, {credentials:'same-origin', ...options});
    const body = await r.json();
    if (!r.ok) throw Error(body.detail || 'Record unavailable.');
    return body;
  }
  async function charge(id,index,expected,changes) {
    const url = '/accounting/statements/'+encodeURIComponent(id)+'/charges/'+index;
    return (await request(url,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected,changes})})).charge;
  }
  const personal='Personal / Nonbusiness';
  const personalCategory=value=>['personal','nonbusiness','personalnonbusiness'].includes(
    String(value||'').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,''));
  const personalReceipt=receipt=>receipt.expense_scope==='personal'||personalCategory(receipt.category);
  function expenseChoices(options=[]){
    return [...new Set([...options,'Other',personal].filter(Boolean))];
  }
  function receiptSplit(receipt){
    const total=Math.round(Number(receipt.amount||0)*100);
    const excluded=personalReceipt(receipt)?total:(receipt.expense_lines||[]).reduce((sum,line)=>
      sum+(personalCategory(line.category)?Math.round(Number(line.amount||0)*100):0),0);
    return {business:total-excluded,personal:excluded};
  }
  function splitLabel(receipt){
    const values=receiptSplit(receipt),money=cents=>'$'+(cents/100).toFixed(2);
    if(personalReceipt(receipt))return money(values.personal)+' personal · Entire receipt excluded from business expenses';
    return values.personal?money(values.business)+' business · '+money(values.personal)+' personal':'';
  }
  function receiptEditor(form, original={}) {
    const category = form.elements.category, box = el('section',null,'pds-receipt-charges');
    const header=el('header'), summary=el('strong','Receipt charges'), rows=el('div'), balance=el('p','','hint');
    balance.setAttribute('aria-live','polite');
    const breakdown=el('p','','hint');
    breakdown.setAttribute('aria-live','polite');
    for(const name of expenseChoices())if(![...category.options].some(o=>o.value===name))category.add(new Option(name,name));
    if(original.category)category.value=original.category;
    const hidden = el('input'); hidden.type='hidden'; hidden.name='expense_lines';
    const submit=form.querySelector('[type="submit"]') || form.querySelector('button:not([type])');
    if(submit) (submit.closest('div')?.parentNode===form ? submit.closest('div') : submit).before(box); else form.append(box);
    let manuallyCategorized=false, edited=false;
    category.addEventListener('change',()=>{manuallyCategorized=true;sync();});
    function sync(){
      const lines = [...rows.children].map(row=>({description:row.children[0].value,amount:row.children[1].value,category:row.children[2].value}));
      const remaining = Math.round(Number(form.elements.amount?.value||0)*100)-lines.reduce((sum,l)=>sum+Math.round(Number(l.amount||0)*100),0);
      hidden.value=JSON.stringify(lines);
      const split=splitLabel({category:category.value,amount:form.elements.amount?.value,expense_lines:lines});
      breakdown.textContent=split||(lines.length?'Mark individual personal items below. The main Personal category excludes the entire receipt.':'');
      breakdown.hidden=!breakdown.textContent;
      summary.textContent='Receipt charges'+(lines.length?' ('+lines.length+')':'');
      if (!lines.length) balance.textContent='';
      else if (remaining < 0) balance.textContent='Charges exceed the receipt total by $'+(-remaining/100).toFixed(2)+'.';
      else if (remaining === 0) balance.textContent='Charges match the receipt total.';
      else balance.textContent='$'+(remaining/100).toFixed(2)+' remains in '+(category.value||'the receipt category')+'.';
    }
    function add(item={}){
      const row=el('div',null,'pds635-item');
      const label=el('input');label.className='input';label.placeholder='Item';label.setAttribute('aria-label','Item description');label.value=item.description||'';label.required=true;
      const price=el('input');price.className='input';price.type='number';price.step='0.01';price.placeholder='Amount';price.setAttribute('aria-label','Item amount');price.value=item.amount??'';price.required=true;
      const pick=el('select');pick.className='input';pick.setAttribute('aria-label','Item category');
      pick.add(new Option('Main category',''));
      for(const name of new Set([...category.options].map(o=>o.value).concat(item.category||[]).filter(Boolean)))pick.add(new Option(name,name));
      pick.value=item.category||'';
      const remove=button('Remove',()=>{edited=true;row.remove();sync();});
      row.append(label,price,pick,remove);rows.append(row);
    }
    function display(items){rows.replaceChildren();for(const item of items||[])add(item);sync();}
    const addButton=button('Add charge',()=>{edited=true;add();sync();rows.lastChild.firstChild.focus();});
    header.append(summary,addButton);box.append(header,breakdown,rows,balance,hidden);
    box.oninput=()=>{edited=true;sync();};
    form.elements.amount?.addEventListener('input',sync);
    const type=form.elements.document_type||form.elements.display_type;
    const parcel=el('label','Carrier tracking number'), tracking=el('input');tracking.className='input';tracking.name='tracking_number';tracking.maxLength=160;tracking.value=original.tracking_number||'';parcel.append(tracking);box.before(parcel);
    function toggle(){box.hidden=type?.value==='Packing Slip';parcel.hidden=!box.hidden;tracking.disabled=parcel.hidden;box.querySelectorAll('input,select').forEach(n=>n.disabled=box.hidden);}
    type?.addEventListener('change',toggle);
    form.reviewExpenses=fields=>{
      if(fields.tracking_number&&!tracking.value)tracking.value=fields.tracking_number;
      if(fields.category&&!manuallyCategorized){
        if(![...category.options].some(opt=>opt.value===fields.category))category.add(new Option(fields.category,fields.category));
        category.value=fields.category;
      }
      if(Array.isArray(fields.expense_lines)&&!edited)display(fields.expense_lines);
      toggle();sync();
    };
    function reset(){edited=false;manuallyCategorized=false;tracking.value='';display([]);}
    let previousFile;
    form.elements.file?.addEventListener('change',()=>{
      if(previousFile && previousFile!==form.elements.file.files[0]){reset();category.value='Other';}
      previousFile=form.elements.file.files[0];
    });
    form.addEventListener('reset',()=>queueMicrotask(()=>{reset();previousFile=null;category.value='Other';toggle();}));
    display(original.expense_lines);toggle();
    request('/receipts/categories').then(({items})=>{
      for(const name of items)if(![...category.options].some(o=>o.value===name))category.add(new Option(name,name));
      for(const pick of rows.querySelectorAll('select'))for(const name of items)if(![...pick.options].some(o=>o.value===name))pick.add(new Option(name,name));
    }).catch(()=>{});
    return box;
  }
  function estimateChecks(lines,catalog,rates={}) {
    const rows=lines.filter(l=>Number(l.qty)>0), suggestions=[], notes=[];
    const code=l=>String(l.code||'').trim().toUpperCase();
    const freight=l=>code(l)==='FREIGHT'||/\b(?:freight|shipping)(?: surcharge| charge)?$/i.test(l.description||'');
    const hrs=rows.filter(l=>l.kind==='labor'||['LABOR','CREW'].includes(code(l))).reduce((s,l)=>s+Number(l.qty),0);
    const days=Math.ceil(hrs/8);
    if(days>1){
      for(const type of ['TRIP','FUEL']){
        const existing=rows.filter(l=>code(l)===type||l.kind===type.toLowerCase()).reduce((s,l)=>s+Number(l.qty),0);
        if(existing<days)suggestions.push({code:type,qty:days-existing,label:'Add '+(days-existing)+' '+(type==='TRIP'?'trip charge':'fuel surcharge')+(days-existing===1?'':'s')+' for '+hrs+' labor hours'});
      }
    }
    const needed=new Map();
    for(const line of rows){
      if(line.kind!=='part'||freight(line)||['TRIP','FUEL','LABOR','CREW'].includes(code(line)))continue;
      const matches=catalog.filter(p=>line.catalog_part_id?p.id===line.catalog_part_id:code(line)&&String(p.Item||p.part_number||'').toUpperCase()===code(line));
      const part=matches.length===1?matches[0]:null;
      if(part?.item_type==='service')continue;
      const key=part?.id||code(line)||line.description;
      const entry=needed.get(key)||{part,description:line.description||line.code,qty:0};
      entry.qty+=Number(line.qty);needed.set(key,entry);
    }
    let rate=0;const reasons=[];
    for(const {part,description,qty} of needed.values()){
      if(part?.stock_on_hand!=null && Number(part.stock_on_hand)>=qty)continue;
      const text=String(part?.description||description||'');
      const hardware=/\b(?:closer|arm|roller|hinge|strike|lever|lock|motor|sensor|switch|bracket|pivot|spring|operator|seal|handle|kit|bearing)\b/i.test(text);
      const custom=!hardware&&/\b(?:storefront|hollow metal|rolling steel|security grill|security grille|roll.?up|glass (?:panel|lite)|glass replacement|tempered glass|door slab|new door|door frame|swing gate|sliding gate)\b/i.test(text);
      if(custom){
        if(!part?.supplier_quote_number&&!part?.supplier_quote_id)notes.push('Check supplier pricing and freight for '+description+'.');
        continue;
      }
      const oversize=Number(part?.ship_weight_lb)>=20 || Math.max(...["ship_length_in","ship_width_in","ship_height_in"].map(k=>Number(part?.[k])||0))>=36;
      const medium=oversize || /\b(?:operator|heavy|large|oversize|commercial closer|automatic door drive)\b/i.test(text);
      rate=Math.max(rate,medium?(rates.freight_oversize??50):(rates.freight_standard??35));
      reasons.push(description+(part?.stock_on_hand==null?' (stock unverified)':' (short on stock)'));
    }
    if(rate && !rows.some(l=>freight(l)&&Number(l.rate)>0))suggestions.push({code:'FREIGHT',qty:1,rate,label:'Add $'+rate+' estimated freight',reasons});
    return {suggestions,notes};
  }
  async function reviewEstimate(lines,lookup,kind="estimate",askFreight=true,requiredFreight=false,rates={}) {
    if(kind==='invoice' && !askFreight && !requiredFreight)return [];
    const parts=lines.filter(l=>l.kind==='part'&&Number(l.qty)>0);
    const terms=[...new Set(parts.map(l=>l.code||l.description).filter(Boolean))];
    const catalog=new Map();
    await Promise.all(terms.map(async q=>{
      try{for(const p of await lookup({q,limit:150}))catalog.set(p.id,p);}catch{/* Missing evidence is shown as stock unverified. */}
    }));
    const checks=estimateChecks(lines,[...catalog.values()],rates);
    const suggestions=checks.suggestions.filter(s=>s.code==='FREIGHT'?askFreight:kind==='estimate');
    const notes=askFreight?checks.notes:[];
    if(requiredFreight && !suggestions.some(s=>s.code==='FREIGHT'))suggestions.push({code:'FREIGHT',qty:1,rate:null});
    if(notes.length && !suggestions.some(s=>s.code==='FREIGHT') && !lines.some(l=>Number(l.qty)*Number(l.rate)>0 && /freight|shipping/i.test(l.code+' '+l.description))){
      suggestions.push({code:'FREIGHT',qty:1,rate:null});
    }
    if(!suggestions.length&&!notes.length)return [];
    return new Promise(resolve=>{
      const d=el('dialog',null,'pds635-review pds-charge-flags');const title=el('h3','Review before saving');d.setAttribute('aria-label','Review '+kind);
      d.append(title);const picks=[];
      let amount=null, freight=null;
      for(const s of suggestions){
        if(s.code==='FREIGHT'){
          freight=s;amount=el('input');amount.type='number';amount.min='.01';amount.step='.01';amount.required=true;amount.className='input';amount.value=s.rate??'';
          const label=el('label','Add freight? Enter the shipping charge ($)');label.append(amount);d.append(label);
          continue;
        }
        const label=el('label',null,'pds635-choice'), cb=el('input');cb.type='checkbox';cb.checked=true;
        label.append(cb,document.createTextNode(s.label));d.append(label);picks.push([cb,s]);
      }
      const evidence=[...new Set([...notes,...suggestions.flatMap(s=>s.reasons||[])])];
      if(evidence.length){
        const more=el('details');more.open=!picks.length;
        more.append(el('summary','Review details ('+evidence.length+')'));
        const list=el('ul');for(const note of evidence)list.append(el('li',note));
        more.append(list);d.append(more);
      }
      function close(value){d.close();d.remove();resolve(value);}
      const controls=el('div',null,'pds635-actions');
      const selected=()=>picks.filter(([cb])=>cb.checked).map(([,s])=>s);
      if(freight)controls.append(button('Add freight and continue',()=>{if(amount.reportValidity())close([...selected(),{...freight,rate:amount.valueAsNumber}]);}));
      if(picks.length&&!freight)controls.append(button('Apply selected and save',()=>close(selected())));

      if(!requiredFreight)controls.append(button(freight?'Continue without freight':'Save as entered',()=>close(freight?selected():[])));
      controls.append(button('Back to '+kind,()=>close(null)));
      d.oncancel=event=>{event.preventDefault();close(null);};d.append(controls);document.body.append(d);d.showModal();
    });
  }
  function confirmValue(amount,threshold,currentTerms,depositTerms){
    const usd=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'});
    return new Promise(resolve=>{
      const d=el('dialog',null,'pds635-review pds-charge-flags');d.setAttribute('aria-label','Review estimate total');
      d.append(el('h3','Review estimate total'),el('p',usd.format(amount)+' including tax exceeds your '+usd.format(threshold)+' review threshold.'));
      d.append(el('p','Current terms: '+currentTerms+'.'),el('p','Recommended for high-value work: 100% materials deposit, remainder upon completion.'));
      function finish(value){d.close();d.remove();resolve(value);}
      const controls=el('div',null,'pds635-actions');
      if(currentTerms!==depositTerms)controls.append(button('Use materials deposit and save',()=>finish('deposit')));
      controls.append(button('Keep terms and save',()=>finish('keep')),button('Back to estimate',()=>finish(false)));d.append(controls);
      d.oncancel=e=>{e.preventDefault();finish(false);};document.body.append(d);d.showModal();
    });
  }
  function dispatchRanks(host,job,fetchJSON){
    const section=el('details',null,'pds635-details'),body=el('div');
    section.append(el('summary','Technician preferences'),body);host.append(section);
    const path=job?'/pds-scheduling/dispatch-ranks/'+encodeURIComponent(job.id):'/pds-scheduling/dispatch-ranks-roster';
    let state,ranked=[],size=1,loading=false;
    section.ontoggle=async()=>{
      if(!section.open||loading||state)return;
      loading=true;body.textContent='Loading field staff…';
      try{
        state=await fetchJSON(path);ranked=[...state.ranked];size=state.crew_size;
        body.replaceChildren(el('strong','Preferred lead technician'),el('p','Choose up to three people in order. Tap a selected name to remove it.'));
        const grid=el('div',null,'pds-rank-choices'),info=el('p');info.setAttribute('role','status');
        body.append(grid);
        const people=state.roster.slice();
        for(const id of ranked)if(!people.some(p=>p.id===id))people.push({id,name:'Unavailable staff member',role:''});
        function draw(){
          grid.replaceChildren();
          for(const person of people){
            const rank=ranked.indexOf(person.id);
            const choice=button((rank<0?'':String(rank+1)+'. ')+person.name+(person.role?' · '+person.role:''),()=>{
              if(rank>=0)ranked.splice(rank,1);else ranked.push(person.id);
              draw();info.textContent='';
            });
            choice.setAttribute('aria-pressed',String(rank>=0));choice.disabled=rank<0&&(ranked.length===3||!person.role);
            grid.append(choice);
          }
        }
        draw();
        const label=el('label','Required staffing'),mode=el('select',null,'input');
        mode.add(new Option('Single technician','1'));mode.add(new Option('Crew','crew'));mode.value=size===1?'1':'crew';
        const headLabel=el('label','Total people including lead'),count=el('input',null,'input');
        count.type='number';count.min='2';count.max='99';count.value=String(Math.max(2,size));headLabel.hidden=size===1;
        mode.onchange=()=>{headLabel.hidden=mode.value==='1';size=headLabel.hidden?1:Number(count.value);};
        count.oninput=()=>size=Number(count.value);
        label.append(mode);headLabel.append(count);body.append(label,headLabel,info);
        if(!job)return;
        const save=button('Save preferences',async()=>{
          if(!headLabel.hidden&&!count.reportValidity())return;
          save.disabled=true;
          try{
            const result=await fetchJSON(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({ranked,crew_size:size,previous:state.ranked,previous_size:state.crew_size})});
            state={...state,...result};info.textContent='Preferences saved.';
          }catch(e){info.textContent=e.message;}finally{save.disabled=false;}
        });
        body.append(save);
        if(job.date)body.append(button('Preview day recommendations',async()=>{
          try{
            const result=await fetchJSON('/pds-scheduling/dispatch-ranks/day/'+encodeURIComponent(job.date));
            const row=result.items.find(r=>r.job_id===job.id);
            info.textContent=row?.choice?['Suggested for '+job.date+': '+row.choice.label,...row.choice.helpers,row.choice.shortfall?'Still need '+row.choice.shortfall:''].filter(Boolean).join(' · '):row?'No available ranked or rated technician for this day.':'This ticket is outside the open dispatch queue for this date.';
          }catch(e){info.textContent=e.message;}
        }));
      }catch(e){state=null;body.textContent=e.message;}finally{loading=false;}
    };
    return ()=>{
      if(!state||(!ranked.length&&size===1))return null;
      if(!Number.isInteger(size)||size<1||size>99)throw Error('Enter a valid total crew size.');
      return {ranked:[...ranked],crew_size:size};
    };
  }
  async function teamPanel(card, editors){
    const trigger=button('☷ Pending team To-Dos',show);trigger.classList.add('pds-team-pending');card.append(trigger);
    const endpoint='/pds-scheduling/paperwork';
    const post=body=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const kind=t=>({form:t.form_kind==='recommendation'?'Recommendation form':'Completion form',timecard:'Time card',estimate:'Estimate',invoice:'Invoice',purchase_order:'Purchase order',task:'Task'}[t.kind] || 'To-do');
    let owners=[], statuses=[];
    async function read(){
      const data=await request(endpoint+'/team');
      owners=data.owners||[];statuses=data.statuses||[];
      const groups=[...data.groups];
      if(data.shared.length){
        const office=groups.findIndex(g=>g.employee_id.startsWith('__'));
        groups.splice(office<0?groups.length:office,0,{employee_id:'',name:'Needs an owner',tasks:data.shared});
      }
      const count=groups.reduce((n,group)=>n+group.tasks.length,0);
      trigger.textContent='☷ Pending team To-Dos · '+count;
      return groups;
    }
    function show(){
      window.PDSOfficePanels('Pending team To-Dos',async host=>{
        const search=el('input',null,'input');search.type='search';search.placeholder='Search employees';search.setAttribute('aria-label','Search pending employees');
        const list=el('div',null,'pds654-list');host.append(search,list);
        let groups=await read();
        function draw(){
          list.replaceChildren();
          for(const group of groups.filter(g=>g.name.toLowerCase().includes(search.value.trim().toLowerCase()))){
            const counts=new Map();
            for(const t of group.tasks)counts.set(kind(t),(counts.get(kind(t))||0)+1);
            const open=button('',()=>person(group));open.classList.add('pds654-person');
            open.append(el('strong',group.name),el('span',group.tasks.length+' pending '+(group.tasks.length===1?'item':'items')),
              el('small',[...counts].map(([label,n])=>label+' · '+n).join('   /   ')));
            list.append(open);
          }
          if(!list.children.length)list.append(el('p',groups.length?'No matching employees.':'Everyone is caught up.','hint'));
        }
        search.oninput=draw;draw();
        function person(group){
          window.PDSOfficePanels(group.name+' · Pending To-Dos',async panel=>{
            async function refresh(){
              groups=await read();draw();panel.replaceChildren();
              const current=groups.find(row=>row.employee_id===group.employee_id);
              if(!current){panel.append(el('p','No pending items.','hint'));return;}
              for(const task of current.tasks){
                const row=el('article',null,'pds654-item'),actions=el('div',null,'pds649-actions'),feedback=el('small','','hint');
                feedback.setAttribute('role','status');
                row.append(el('strong',task.customer||task.title||kind(task)),el('span',[kind(task),task.date,task.number&&'#'+task.number,task.slot].filter(Boolean).join(' · ')),actions,feedback);
                function add(label,fn){const btn=button(label,async event=>{
                  if(btn.disabled)return;btn.disabled=true;feedback.textContent='';
                  try{await fn(event);}catch(error){feedback.textContent=error.message||String(error);}finally{btn.disabled=false;}
                });actions.append(btn);}
                if(task.job_id)actions.append(button('Open job',e=>document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:task.job_id,trigger:e.currentTarget}}))));
                if(task.kind==='estimate'||task.kind==='invoice'){
                  const badge=el('span',kind(task),'pds-work-kind '+task.kind);
                  row.prepend(badge);
                  const detail=el('div',[task.address,task.status,task.reference].filter(Boolean).join(' · '),'hint');
                  actions.before(detail);
                  if(task.description)actions.before(el('p',task.description));
                  const owner=el('select',null,'input'),status=el('select',null,'input');
                  owner.setAttribute('aria-label','Assign '+kind(task));status.setAttribute('aria-label','Job status');
                  owner.add(new Option('Choose owner',''));
                  for(const p of owners)owner.add(new Option(p.name,p.id));
                  owner.value=group.employee_id;
                  for(const value of new Set([task.status,...statuses]))status.add(new Option(value,value));
                  status.value=task.status;
                  actions.append(owner,status);
                  add('Save changes',async()=>{
                    const change={kind:task.kind,previous_owner:task.owner,previous_status:task.status};
                    if(owner.value && owner.value!==group.employee_id)change.employee_id=owner.value;
                    if(status.value!==task.status)change.status=status.value;
                    if(!change.employee_id && !change.status){feedback.textContent='Choose an owner or change the status.';return;}
                    await request(endpoint+'/team/jobs/'+encodeURIComponent(task.job_id),post(change));
                    await refresh();
                  });
                }
                if(task.kind==='purchase_order')add('Open purchase order',()=>editors.purchaseOrder(task.po_id));
                if(task.kind==='task'){
                  add('Edit task',()=>window.PDSCalendarTasks.edit(task,true,refresh));
                  add('Mark complete',async()=>{
                    if(!confirm('Mark '+task.title+' complete for '+group.name+' on '+task.date+'?'))return;
                    await request(endpoint+'/tasks/'+encodeURIComponent(task.id)+'/complete?'+new URLSearchParams({revision:task.revision,on:task.date}),post({}));await refresh();
                  });
                }
                if(group.employee_id && ['timecard','form'].includes(task.kind)){
                  const visit=task.kind==='form',label=visit?'Didn’t visit':'Out sick';
                  add(visit?'Fill '+kind(task).toLowerCase():'Fill time card',()=>editors[visit?'form':'timecard'](task,group,refresh));
                  add(label,async()=>{
                    if(!confirm(label+' · '+group.name+' · '+task.date+'?'))return;
                    await request(endpoint+'/'+(visit?'did-not-visit':'out-sick'),post({employee_id:group.employee_id,date:task.date,job_id:task.job_id||'',visit_id:task.visit_id||''}));
                    await refresh();
                  });
                }
                panel.append(row);
              }
            }
            await refresh();
          });
        }
      });
    }
    try{await read();}catch{trigger.title='Open to retry loading the pending count.';}
  }
  function receiptCategoryGroups(receipts){
    const groups=new Map();
    for(const receipt of receipts){
      const main=personalReceipt(receipt)?personal:receipt.category||'Other', amounts=new Map();
      let remaining=Math.round(Number(receipt.amount||0)*100);
      for(const line of main===personal?[]:receipt.expense_lines||[]){
        const category=personalCategory(line.category)?personal:line.category||main, amount=Math.round(Number(line.amount)*100);
        amounts.set(category,(amounts.get(category)||0)+amount);
        remaining-=amount;
      }
      if(remaining || !amounts.size) amounts.set(main,(amounts.get(main)||0)+remaining);
      for(const [name,cents] of amounts){
        if(!groups.has(name))groups.set(name,{name,cents:0,rows:[],amounts:new Map()});
        const group=groups.get(name);
        group.cents+=cents;group.rows.push(receipt);group.amounts.set(receipt,cents);
      }
    }
    return [...groups.values()].sort((a,b)=>b.cents-a.cents||a.name.localeCompare(b.name));
  }
  function allocations(receipts){
    return receiptCategoryGroups(receipts).map(group=>[group.name,group.cents]);
  }
  function businessGroups(receipts){
    return receiptCategoryGroups(receipts).filter(group=>!personalCategory(group.name));
  }
  function businessAllocations(receipts){
    return businessGroups(receipts).map(group=>[group.name,group.cents]);
  }
  const api={charge,expenseChoices,personalCategory,receiptSplit,splitLabel,businessGroups,businessAllocations,receiptCategoryGroups,allocations,receiptEditor,estimateChecks,reviewEstimate,confirmValue,dispatchRanks,teamPanel};
  if(typeof window!=='undefined')window.PDSReview635=api;
  if(typeof module!=='undefined')module.exports=api;
})();
