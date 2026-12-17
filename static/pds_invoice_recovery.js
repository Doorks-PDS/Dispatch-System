// Office-admin recovery always uses a fresh, server-versioned invoice snapshot.
window.pdsInvoiceRecovery = function ({number, request, refresh, current, reason}) {
  if(!current() || !/^JS\d+$/i.test(number))return;
  const path='/pds-quickbooks/desktop/invoices/'+encodeURIComponent(number)+'/recovery';
  const el=(tag,text,style)=>{
    const n=document.createElement(tag);
    if(text)n.textContent=text;
    if(style)n.style.cssText=style;
    return n;
  };
  const button=(label,click)=>{
    const b=el('button',label,'white-space:normal;min-width:0;max-width:100%');
    b.type='button';b.className='btn';b.onclick=click;return b;
  };
  const dialog=el('dialog','','width:min(520px,94vw);max-height:90dvh;box-sizing:border-box;overflow:auto;overflow-wrap:anywhere;border:1px solid #cbd5e1;border-radius:16px;padding:18px;color:#203746;background:white;box-shadow:0 12px 50px #0f172a4d');
  const title='Fix QuickBooks link · '+number;
  dialog.setAttribute('aria-label',title);
  const bar=el('header','','display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px');
  const close=button('Close',()=>dialog.close());
  bar.append(el('h3',title,'margin:0'),close);
  const status=el('p','','font-size:14px;line-height:1.45');
  status.setAttribute('role','status');
  const body=el('section','','display:grid;grid-template-columns:minmax(0,1fr);gap:12px');
  const reload=button('Refresh status',()=>load());
  dialog.append(bar);
  if(reason)dialog.append(el('p',reason,'color:#8a4513'));
  dialog.append(status,body,reload);
  document.body.append(dialog);
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  dialog.showModal();
  let busy=false;
  const active=()=>dialog.open && current();
  const pending=value=>{
    busy=value;
    reload.disabled=value;
    body.inert=value;
  };
  function announce(text,error=false){
    status.textContent=text;
    status.style.color=error?'#992020':'#22543d';
  }
  async function load(message=''){
    if(busy || !active())return;
    pending(true);
    body.replaceChildren();
    announce(message || 'Checking the current invoice…');
    try{
      const info=await request(path,{cache:'no-store'});
      if(!active())return;
      if(info?.number!==number || !info.version)throw Error('Invoice changed. Refresh the document before continuing.');
      announce(message || info.message || 'Review this invoice and the current QuickBooks link.');
      render(info);
    }catch(e){announce([message,e.message].filter(Boolean).join(' '),true);}
    finally{pending(false);}
  }
  function render(info){
    const total=info.total!=null && info.total!=='' && Number.isFinite(Number(info.total))?
      Number(info.total).toLocaleString('en-US',{style:'currency',currency:'USD'}):'Unavailable';
    const summary=el('div','','padding:12px;border-radius:10px;background:#eff5f7;display:grid;gap:5px');
    summary.append(el('strong',(info.customer || 'Customer unavailable')+' · '+total),
      el('span','Doorks '+number+' · '+(info.quickbooks_number?'QuickBooks #'+info.quickbooks_number:'No linked QuickBooks number')),
      el('span','Status · '+String(info.state||'Unknown').replaceAll('_',' ')));
    body.append(summary);
    if(info.conflict)body.append(el('strong',info.conflict,'color:#943d11'));
    if(info.blocker){
      body.append(el('strong',info.blocker,'color:#943d11'));
      return;
    }
    const label=el('label','Existing QuickBooks invoice number','font-weight:600;display:grid;gap:6px');
    const input=el('input','','width:100%;box-sizing:border-box;font-size:16px');
    input.type='text';input.className='input';input.autocomplete='off';input.value=info.reference||'';
    label.append(input);
    const check=button('Check existing invoice',()=>{
      const ref=input.value.trim();
      if(!ref || ref.length>11 || /[\x00-\x1f\x7f]/.test(ref)){
        announce('Enter the exact QuickBooks invoice number, up to 11 characters.',true);input.focus();return;
      }
      submit('check',ref);
    });
    body.append(label,el('small','Web Connector will look up this number without editing QuickBooks. Your current link stays in place until you confirm a match.'),check);
    if(info.matched===true && info.reference && !info.conflict){
      const confirmLink=button('Confirm link',()=>submit('confirm'));
      confirmLink.classList.add('btn-orange');
      const match=el('strong','Verified match · QuickBooks #'+info.reference);
      input.oninput=()=>{confirmLink.disabled=input.value.trim()!==info.reference;};
      body.append(match,confirmLink);
    }
    const remove=button('Delete from Doorks only',()=>{
      if(!active() || busy)return;
      const identity=number+' · '+(info.customer||'Customer unavailable')+' · '+total;
      const link=info.quickbooks_number?'release the link to QuickBooks #'+info.quickbooks_number:'release any local link';
      if(window.confirm('Delete '+identity+' from Doorks only?\n\nThis will archive the Doorks invoice and '+link+'. The invoice in QuickBooks will stay untouched.'))
        submit('remove');
    });
    remove.style.color='#992020';
    body.append(el('div','Archive this invoice and release its local link. QuickBooks stays unchanged.',
      'border-top:1px solid #d5dfe3;padding-top:12px;font-size:13px;color:#5a6973'),remove);
    async function submit(action,reference){
      if(busy || !active() || !body.contains(input) || info.blocker)return;
      if(action==='confirm' && (!info.matched || !info.reference || info.conflict || input.value.trim()!==info.reference))return;
      pending(true);
      close.disabled=true;
      dialog.oncancel=e=>e.preventDefault();
      announce('Saving your request…');
      const payload={version:info.version,action,confirm:true};
      if(action==='check')payload.reference=reference;
      try{
        const result=await request(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        if(!active())return;
        body.replaceChildren();
        const message=result?.message || 'Request saved.';
        announce(message);
        if(action==='remove')reload.hidden=true;
        try{await refresh();}
        catch{announce(message+' Reopen the invoice list to refresh it.');}
        if(action==='check'){
          pending(false);
          await load(message);
        }
      }catch(error){
        // On an uncertain response, read a fresh version before another action.
        body.replaceChildren();
        announce((error.message||String(error))+' Refresh status before trying again.',true);
      }finally{
        pending(false);
        close.disabled=false;
        dialog.oncancel=null;
      }
    }
  }
  return load();
};
