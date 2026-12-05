window.pdsReminderSwitch=function(label,checked,save){
  const box=document.createElement('label');box.className='pds-reminder-choice';
  const input=document.createElement('input');input.type='checkbox';input.setAttribute('role','switch');input.checked=checked;
  const state=document.createElement('small');state.setAttribute('role','status');
  box.append(input,document.createTextNode(label),state);
  input.onchange=async()=>{
    const value=input.checked;input.disabled=true;state.textContent='';
    try{await save(value);}catch(err){input.checked=!value;state.textContent=err.message||'Could not save';}
    finally{input.disabled=false;}
  };
  return box;
};
window.pdsCustomerReminderSwitch=function(fetchJSON,id,enabled,name,updated){
  return window.pdsReminderSwitch('Email reminders for '+(name||'this customer'),enabled,async value=>{
    await fetchJSON('/pds-quickbooks/desktop/reminder-customers/'+encodeURIComponent(id),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:value})});
    if(updated)await updated();
  });
};
window.pdsInvoiceReminderControls=function(host,fetchJSON,row,updated){
  if(row.customer_id)host.append(window.pdsCustomerReminderSwitch(fetchJSON,row.customer_id,row.customer_enabled,row.customer,updated));
  else host.append(document.createTextNode('Link a customer to enable reminders.'));
  host.append(window.pdsReminderSwitch('Pause only '+row.number,row.paused,async value=>{
    await fetchJSON('/pds-quickbooks/desktop/reminder-invoices/'+encodeURIComponent(row.number),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled:!value})});
    if(updated)await updated();
  }));
};
window.pdsInvoiceTracker=async function(host,fetchJSON,receive,activity=false,fixedMode=null,openMail=null,onlyNumber=null){
  const path='/pds-quickbooks/desktop/tracker';
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(label,fn)=>{const b=el('button',label,'btn');b.type='button';b.onclick=fn;return b;};
  const body=el('div','Loading tracker…');
  host.replaceChildren(body);
  try{
    const data=await fetchJSON(path);
    if(!body.isConnected)return;
    body.replaceChildren();
    async function change(feature,enabled,number=''){
      try{
        await fetchJSON(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({feature,enabled,number,company_scope:data.company_scope})});
        await window.pdsInvoiceTracker(host,fetchJSON,receive,activity,fixedMode,openMail);
      }catch(err){notice.textContent=err.message;throw err;}
    }
    const notice=el('p','','qbh-muted');notice.setAttribute('role','status');
    const tools=el('div','','qbh-toolbar');
    const reminders=window.pdsReminderSwitch('Automatic invoice reminders',data.enabled,value=>change('reminders',value));
    const receiving=window.pdsReminderSwitch('Post completed item receipts to Desktop',data.receiving,value=>change('receiving',value));
    for(const control of [reminders,receiving])control.querySelector('input').disabled=!data.connected;
    if(fixedMode!=='po')tools.append(reminders);
    if(fixedMode!=='invoice')tools.append(receiving);
    if(receive)tools.append(button('Receive parts in Doorks',receive));

    let mode=fixedMode||host.dataset.trackerMode||'invoice';
    const nav=el('div','','qbh-toolbar');
    const invoicesButton=button('Invoices',()=>select('invoice'));
    const poButton=button('Purchase orders',()=>select('po'));
    nav.append(invoicesButton,poButton);
    body.append(el('h3',activity?'Document history':mode==='po'?'Awaiting parts':'QuickBooks receivables'));
    if(!fixedMode)body.append(nav);
    const metrics=el('div','','pds-tracker-metrics');body.append(metrics);
    let amounts=[],reportError='';
    if(fixedMode==='invoice' && !activity){
      try{amounts=(await fetchJSON('/accounting/reports/invoices')).invoices;}
      catch(err){reportError='Invoice totals unavailable';}
    }
    if(!activity)body.append(tools);
    body.append(notice);
    const search=el('input',null,'input');search.type='search';search.placeholder='Find invoice, customer, PO or status';search.setAttribute('aria-label',search.placeholder);
    const rows=el('div','','qbh-invoices'),orders=el('div','','qbh-invoices');
    if(!onlyNumber)body.append(search);
    body.append(rows,orders);
    function select(value){
      mode=host.dataset.trackerMode=value;
      invoicesButton.setAttribute('aria-pressed',String(mode==='invoice'));poButton.setAttribute('aria-pressed',String(mode==='po'));
      rows.hidden=mode!=='invoice';orders.hidden=mode!=='po';draw();
    }
    async function reload(){
      const fresh=await fetchJSON(path);Object.assign(data,fresh);draw();
    }
    function draw(){
      rows.replaceChildren();orders.replaceChildren();metrics.replaceChildren();
      const linked=data.invoices.filter(r=>r.qb_number);
      const open=linked.filter(r=>!r.closed);
      const near=r=>r.due_in!=null && r.due_in>=0 && r.due_in<=2;
      const late=r=>r.due_in!=null && r.due_in<0;
      const currency=n=>n.toLocaleString('en-US',{style:'currency',currency:'USD'});
      const total=(items,field)=>items.reduce((sum,r)=>sum+Math.round(Number(r[field]||0)*100),0)/100;
      function tile(label,value,members){
        metrics.append(button(label+' · '+value,()=>window.PDSOfficePanels(label,panel=>{
          for(const r of members)panel.append(el('p',[r.number,r.customer||r.supplier,r.amount!=null?currency(Number(r.amount)):'',r.date||'',r.due?'Due '+r.due:''].filter(Boolean).join(' · ')));
          if(!members.length)panel.append(el('p','No matching documents.'));
        })));
      }
      if(fixedMode==='invoice' && !activity){
        const verified=open.filter(r=>r.balance!=null);
        tile('Outstanding balance',currency(total(verified,'balance')),verified);
        tile('Awaiting payment',open.length,open);
        tile('Due within 2 days',open.filter(near).length,open.filter(near));
        tile('Past due',open.filter(late).length,open.filter(late));
        const unpaidUnknown=open.filter(r=>r.balance==null);
        if(unpaidUnknown.length)tile('Awaiting balance sync',unpaidUnknown.length,unpaidUnknown);
        const payments=linked.flatMap(r=>(r.payments||[]).filter(p=>window.__doorksAcctInPeriod(p.date))
          .map(p=>({number:r.number,customer:r.customer,amount:p.amount,date:p.date})));
        tile('Period payments received',currency(total(payments,'amount')),payments);
        const ids=new Set(linked.map(r=>r.number));
        const period=amounts.filter(r=>ids.has(r.number)&&r.calculation_verified&&window.__doorksAcctInPeriod(r.date));
        if(reportError)metrics.append(el('p',reportError));
        else{
          tile('Period billed before tax',currency(total(period,'subtotal')),period);
          tile('Period sales tax billed',currency(total(period,'tax')),period);
          const dates=new Set(period.map(r=>r.number));
          const due=verified.filter(r=>dates.has(r.number));
          tile('Period invoices still owed',currency(total(due,'balance')),due);
        }
      }else if(fixedMode==='po' && !activity){
        const awaiting=data.orders.filter(r=>!r.closed);
        tile('Awaiting parts',awaiting.length,awaiting);
        const partial=awaiting.filter(r=>Number(r.received)>0);
        tile('Partially received',partial.length,partial);
      }
      const term=search.value.trim().toLowerCase();
      for(const r of (fixedMode==='po'?[]:fixedMode==='invoice'?linked:data.invoices)){
        if(onlyNumber && r.number!==onlyNumber || !activity && r.closed)continue;
        if(![r.number,r.qb_number,r.customer,r.status].join(' ').toLowerCase().includes(term))continue;
        const card=el('article','','qbh-batch-card');
        const title=el('strong',r.number+' · '+r.customer);
        card.append(title,el('div',[r.status,r.balance==null?'':'$'+r.balance,r.qb_number?'QB '+r.qb_number:''].filter(Boolean).join(' · ')),
          el('small',[r.terms,r.sent?'Sent '+r.sent:'',r.due?'Due '+r.due:'',r.as_of?'Last sync '+new Date(r.as_of).toLocaleString():''].filter(Boolean).join(' · ')));
        if(!r.closed && fixedMode==='invoice' && near(r))card.append(el('strong',r.due_in===0?'⚑ Due today':'⚑ Due in '+r.due_in+'d'));
        if(!r.closed && openMail){
          const draft=button('Send reminder',async()=>{
            draft.disabled=true;
            try{const result=await fetchJSON(path+'/'+encodeURIComponent(r.number)+'/reminder-draft',{method:'POST'});openMail(result.id);}
            catch(err){notice.textContent=err.message;draft.disabled=false;}
          });
          card.append(draft);
        }
        if(!r.closed){
          const active=data.enabled && r.customer_enabled && !r.paused;
          const countdown=!active?'Reminders off':!r.to.length?'No invoice email':!r.next_date?'Review terms':
            r.days_left===0?'Reminder due today':'Next reminder in '+r.days_left+'d';
          card.append(el('small',countdown+(active && r.next_date?' · '+r.next_date:'')));
        }
        if(!activity){
          const controls=el('div','','pds-reminder-controls');
          window.pdsInvoiceReminderControls(controls,fetchJSON,r,reload);card.append(controls);
        }
        card.append(button('Details & history',()=>window.PDSOfficePanels(r.number,host=>{
          host.append(el('h3',r.customer),el('p',r.status+' · '+(r.due?'Due '+r.due:'No due date recorded')));
          if(r.to.length)host.append(el('p','To '+r.to.join(', ')+(r.cc.length?' · CC '+r.cc.join(', '):'')));
          if(r.sent)host.append(el('p','Invoice emailed · '+r.sent));
          for(const h of r.history)host.append(el('p',[new Date(h.at).toLocaleString(),h.subject,h.delivery_status||h.state,'To '+h.to.join(', '),h.cc?.length?'CC '+h.cc.join(', '):''].filter(Boolean).join(' · ')));
          for(const mark of r.payment_history)host.append(el('p',(mark.paid?'Marked paid':'Reopened')+' · '+mark.actor+' · '+new Date(mark.at).toLocaleString()));
          if(!['Paid','No balance due'].includes(r.status)){
            const action=button(r.office_paid?'Reopen tracker invoice':'Mark paid in Doorks',async()=>{
              if(!confirm(r.office_paid?'Resume tracking this invoice?':'Mark this invoice paid in Doorks and stop its reminders?'))return;
              action.disabled=true;
              try{
                await fetchJSON(path+'/office-payment/'+encodeURIComponent(r.number),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({paid:!r.office_paid})});
                await reload();action.replaceWith(el('p',r.office_paid?'Invoice reopened.':'Office marked paid · awaiting Desktop confirmation'));
              }catch(err){action.disabled=false;host.append(el('p',err.message));}
            });host.append(action);
          }
        })));rows.append(card);
      }
      for(const r of (fixedMode==='invoice'?[]:data.orders)){
        if(onlyNumber && r.number!==onlyNumber || !activity && r.closed)continue;
        if(![r.number,r.reference,r.local,r.status,r.supplier].join(' ').toLowerCase().includes(term))continue;
        const card=el('article','','qbh-batch-card');card.append(el('strong',r.number+' · '+r.supplier),el('span','QB '+r.reference+' · '+r.receiving_status+' · Desktop '+r.status));
        card.append(button('Receiving details',()=>window.PDSOfficePanels(r.number,host=>{
          host.append(el('h3',r.supplier),el('p','Ordered '+r.ordered+' · Received '+r.received+' · Outstanding '+r.outstanding));
          for(const h of r.history)host.append(el('p',[h.created_at?.slice(0,10),h.quantity+' received',h.reference].filter(Boolean).join(' · ')));
          const files=el('div');host.append(files);
          fetchJSON('/receipts').then(result=>{
            const slips=result.items.filter(item=>item.document_type==='Packing Slip' && String(item.po_number||'').trim().toUpperCase()===r.number);
            for(const item of slips){
              const a=el('a','Packing slip · '+(item.receipt_number||item.filename||item.date),'btn');
              a.href='/receipts/'+encodeURIComponent(item.id)+'/file';a.target='_blank';a.rel='noopener';files.append(a);
            }
          }).catch(()=>{files.textContent='Open Accounting to view linked packing slips.';});
          if(!r.closed && r.outstanding>0){
            const slip=el('input',null,'input');slip.placeholder='Packing slip / delivery reference';slip.setAttribute('aria-label',slip.placeholder);
            const qty=el('input',null,'input');qty.type='number';qty.min='0.0001';qty.step='any';qty.max=qty.value=r.outstanding;qty.setAttribute('aria-label','Quantity received');
            const requestId=crypto.randomUUID();
            const save=button('Record received quantity',async()=>{
              if(!qty.checkValidity() || !Number(qty.value)){qty.reportValidity();return;}
              save.disabled=true;
              try{
                await fetchJSON('/pds-purchase-orders/receiving/pds/'+encodeURIComponent(r.po_id),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({quantity:Number(qty.value),reference:slip.value.trim(),request_id:requestId})});
                await reload();save.replaceWith(el('p','Receipt saved.'));qty.disabled=slip.disabled=true;
              }catch(err){host.append(el('p',err.message));save.disabled=false;}
            });host.append(el('p','Quantity received'),qty,slip,save);
          }
        })));orders.append(card);
      }
      if(!rows.childElementCount)rows.textContent='No matching sent invoices.';
      if(!orders.childElementCount)orders.textContent='No matching synced purchase orders.';
    }
    search.oninput=draw;select(mode);
  }catch(err){body.textContent=err.message;}
};
