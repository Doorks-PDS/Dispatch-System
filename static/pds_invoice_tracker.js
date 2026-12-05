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
window.pdsInvoiceTracker=async function(host,fetchJSON,receive,activity=false){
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
        await window.pdsInvoiceTracker(host,fetchJSON,receive);
      }catch(err){notice.textContent=err.message;}
    }
    const notice=el('p','','qbh-muted');notice.setAttribute('role','status');
    const tools=el('div','','qbh-toolbar');
    const reminders=button(data.enabled?'Turn reminders off':'Enable reminders',()=>{
      if(data.enabled || confirm('Enable reminders for customers you have switched on? Past-due invoices receive one reminder per day.'))change('reminders',!data.enabled);
    });
    const receiving=button(data.receiving?'Turn receipt posting off':'Enable Desktop item receipts',()=>{
      if(data.receiving || confirm('Create linked QuickBooks item receipts for fully received Doorks orders on the next sync?'))change('receiving',!data.receiving);
    });
    reminders.disabled=receiving.disabled=!data.connected;
    tools.append(reminders,receiving,button('Receive parts in Doorks',receive));

    let mode=host.dataset.trackerMode||'invoice';
    const nav=el('div','','qbh-toolbar');
    const invoicesButton=button('Invoices',()=>select('invoice'));
    const poButton=button('Purchase orders',()=>select('po'));
    nav.append(invoicesButton,poButton);
    body.append(el('h3',activity?'Document history':'Open tracker'),nav);
    if(!activity)body.append(tools);
    body.append(notice);
    const search=el('input',null,'input');search.type='search';search.placeholder='Find invoice, customer, PO or status';search.setAttribute('aria-label',search.placeholder);
    const rows=el('div','','qbh-invoices'),orders=el('div','','qbh-invoices');
    body.append(search,rows,orders);
    function select(value){
      mode=host.dataset.trackerMode=value;
      invoicesButton.setAttribute('aria-pressed',String(mode==='invoice'));poButton.setAttribute('aria-pressed',String(mode==='po'));
      rows.hidden=mode!=='invoice';orders.hidden=mode!=='po';draw();
    }
    async function reload(){
      const fresh=await fetchJSON(path);Object.assign(data,fresh);draw();
    }
    function draw(){
      rows.replaceChildren();orders.replaceChildren();
      const term=search.value.trim().toLowerCase();
      for(const r of data.invoices){
        if(!activity && r.closed)continue;
        if(![r.number,r.qb_number,r.customer,r.status].join(' ').toLowerCase().includes(term))continue;
        const card=el('article','','qbh-batch-card');
        const title=el('strong',r.number+' · '+r.customer);
        card.append(title,el('div',[r.status,r.balance==null?'':'$'+r.balance,r.qb_number?'QB '+r.qb_number:''].filter(Boolean).join(' · ')),
          el('small',[r.terms,r.sent?'Sent '+r.sent:'',r.due?'Due '+r.due:'',r.as_of?'Last sync '+new Date(r.as_of).toLocaleString():''].filter(Boolean).join(' · ')));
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
      for(const r of data.orders){
        if(!activity && r.closed)continue;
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
