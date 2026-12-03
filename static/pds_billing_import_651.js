window.pdsBillingImport651 = function(host, fetchJSON) {
  const el=(tag, text, cls) => {
    const n=document.createElement(tag);
    if(text) n.textContent=text;
    if(cls) n.className=cls;
    return n;
  };
  const button=(text,fn) => {
    const n=el('button',text,'btn');
    n.type='button'; n.addEventListener('click',fn); return n;
  };
  const post=(path, data)=>fetchJSON('/pds-quickbooks/desktop/billing/'+path,{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)
  });
  const details=el('details'), summary=el('summary','Invoice billing recipients');
  const upload=el('input'); upload.type='file'; upload.accept='.csv,text/csv'; upload.className='input';
  upload.setAttribute('aria-label','Customer billing CSV');
  const actions=el('div',null,'qbh-setup-actions'), label=el('label','Billing CSV ');
  label.append(upload);
  const status=el('p',null,'qbh-muted'), review=el('div');
  status.setAttribute('role','status');
  const desktop=button('Review linked QuickBooks customers',()=>preview('desktop'));
  const includeNames=el('input');includeNames.type='checkbox';
  const nameLabel=el('label');nameLabel.append(includeNames,document.createTextNode(' Include unlinked one-to-one exact company names'));
  includeNames.onchange=()=>clear();
  const csv=button('Preview CSV',()=>preview('csv'));
  actions.append(nameLabel,desktop,label,csv);
  details.append(summary,el('p','Fill invoice To and CC from matched QuickBooks customers, or upload a CSV with Company Name, AP Email and Invoice CC. Check any replacements before applying them.'),actions,status,review);
  host.append(details);
  let seq=0, context='', available=false, payload=null, plan=null, page=0, busy=false;
  let selected=new Set(), filter='All';
  const pageSize=40;
  function clear() {
    seq++; plan=null; payload=null; selected.clear(); review.replaceChildren(); status.textContent='';
    busy=false; setButtons();
  }
  function setButtons() { desktop.disabled=busy || !available; csv.disabled=busy || !upload.files?.length; upload.disabled=busy;includeNames.disabled=busy||!available; }
  upload.addEventListener('change',clear);
  function render() {
    review.replaceChildren();
    if(!plan) return;
    const counts=new Map();
    for(const r of plan.items) counts.set(r.status,(counts.get(r.status)||0)+1);
    const menu=el('select'); menu.setAttribute('aria-label','Filter billing rows'); menu.className='input';
    for(const kind of ['All',...counts.keys()]) {
      const opt=el('option',kind+' ('+(kind==='All'?plan.items.length:counts.get(kind))+')'); opt.value=kind; menu.append(opt);
    }
    menu.value=filter;
    menu.onchange=()=>{filter=menu.value;page=0;render();};
    const choose=button('Select ready rows',()=>{for(const r of plan.items) if(r.status==='Ready' && !['Shared billing account','Exact company name'].includes(r.match?.how)) selected.add(r.id); render();});
    const chooseNames=button('Select ready exact names',()=>{for(const r of plan.items) if(r.status==='Ready' && r.match?.how==='Exact company name') selected.add(r.id);render();});
    const clearChoice=button('Clear selection',()=>{selected.clear();render();});
    const controls=el('div',null,'qbh-setup-actions'); controls.append(menu,choose);if(plan.items.some(r=>r.status==='Ready' && r.match?.how==='Exact company name')) controls.append(chooseNames);controls.append(clearChoice);
    const save=button('',apply); save.className='btn btn-orange'; save.disabled=busy || !selected.size;
    const setCount=()=>{save.textContent='Apply '+selected.size+' selected';save.disabled=busy||!selected.size;};
    setCount();
    const rows=plan.items.filter(r=>filter==='All'||r.status===filter);
    review.append(controls);
    for(const r of rows.slice(page*pageSize,(page+1)*pageSize)) {
      const box=el('article',null,'qbh-invoice');
      box.append(el('strong',r.name || 'Unknown customer'),el('small',r.status,'qbh-muted'));
      if(r.match?.how==='Shared billing account') box.append(el('small','Shared payer · '+r.match.qb_name+' · Select this department individually to copy billing recipients.','qbh-muted'));
      if(r.match?.how==='Exact company name'){
        box.append(el('small','Exact company name · QuickBooks '+r.match.qb_name+' · '+r.match.remote,'qbh-muted'));
        if(r.match.qb_address || r.match.billing_address) box.append(el('div','Doorks billing: '+(r.match.billing_address||'—')+' · QuickBooks billing: '+(r.match.qb_address||'—')));
      }
      for(const [key, title] of [['invoice_email','Invoice To'],['invoice_cc','Invoice CC']]) {
        if(r.changes[key]) box.append(el('div',title+' · '+(r.current[key]?r.current[key]+' → ':'')+r.changes[key]));
      }
      if(r.status==='Ready' || r.status==='Review change') {
        const check=el('input');check.type='checkbox';check.checked=selected.has(r.id);
        check.onchange=()=>{if(check.checked) selected.add(r.id); else selected.delete(r.id);setCount();};
        const consent=el('label');consent.append(check,document.createTextNode(r.status==='Ready'?' Apply to this customer':' Replace the displayed saved addresses for this customer'));
        box.append(consent);
      }
      review.append(box);
    }
    if(rows.length>pageSize) {
      const prev=button('Previous',()=>{page--;render();}), next=button('Next',()=>{page++;render();});
      prev.disabled=page===0; next.disabled=(page+1)*pageSize>=rows.length;
      const pager=el('div',null,'qbh-setup-actions');pager.append(prev,el('span','Page '+(page+1)+' of '+Math.ceil(rows.length/pageSize)),next);review.append(pager);
    }
    review.append(save);
  }
  async function preview(source) {
    clear();
    const current=seq;
    busy=true;setButtons();
    try {
      const file=upload.files?.[0];
      if(source==='csv' && (!file || file.size>2000000)) throw Error('Choose a CSV file up to 2 MB.');
      const data={source,include_names:source==='desktop' && includeNames.checked,csv_text:source==='csv'?await file.text():''};
      const p=await post('preview',data);
      if(current!==seq || !host.isConnected) return;
      payload=data;plan=p;page=0;filter='All';
      status.textContent=p.items.length+' billing rows reviewed.'+(p.unmatched_desktop?' '+p.unmatched_desktop+' Desktop customers need a reviewed match or CSV.':'');
      selected=new Set(p.items.filter(r=>r.status==='Ready' && r.match?.how!=='Exact company name').map(r=>r.id));
    } catch(e) {if(current===seq) status.textContent=e.message;}
    finally {if(current===seq){busy=false;setButtons();render();}}
  }
  async function apply() {
    if(busy||!plan||!selected.size) return;
    const current=seq;
    busy=true;setButtons();render();
    try {
      const replace=plan.items.filter(r=>selected.has(r.id) && r.status==='Review change').map(r=>r.id);
      const result=await post('apply',{...payload,revision:plan.revision,selected:[...selected],replace});
      if(seq!==current||!host.isConnected) return;
      clear(); status.textContent='Updated billing recipients for '+result.updated+' customers.';
    } catch(e) {if(seq===current){clear();status.textContent=e.message+' Preview again to continue.';}}
  }
  return {update(state){
    const key=JSON.stringify([state?.company,state?.file,state?.directory?.run]);
    available=Boolean(state?.verified_at && !state?.setup_issue && state?.directory?.run);
    if(key!==context){context=key;clear();}
    setButtons();
  }};
};
