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
  host.append(window.pdsReminderSwitch('Pause only '+(row.desktop?'QB #'+row.qb_number:row.number),row.paused,async value=>{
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
    reminders.title='For enabled customers with a verified balance. Checks every 15 minutes from 7 AM to 5 PM Pacific.';
    reminders.append(el('small','2 days before due · Due date · Daily while overdue','qbh-muted'));
    const receiving=window.pdsReminderSwitch('Create QuickBooks item receipts for fully received POs',data.receiving,value=>change('receiving',value));
    for(const control of [reminders,receiving])control.querySelector('input').disabled=!data.connected;
    if(fixedMode!=='po')tools.append(reminders);
    if(fixedMode!=='invoice')tools.append(receiving);
    if(receive)tools.append(button('Receive parts in Doorks',receive));

    let mode=fixedMode||host.dataset.trackerMode||'invoice';
    const nav=el('div','','qbh-toolbar');
    const invoicesButton=button('Invoices',()=>select('invoice'));
    const poButton=button('Purchase orders',()=>select('po'));
    nav.append(invoicesButton,poButton);
    if(activity)body.append(el('h3','Document history'));
    if(!fixedMode)body.append(nav);
    const metrics=el('div','','pds-tracker-metrics');body.append(metrics);
    if(fixedMode==='invoice'&&!activity)metrics.classList.add('pds-ar-metrics');
    let amounts=[],billedTax=[],reportError='';
    if(fixedMode==='invoice' && !activity){
      try{const report=await fetchJSON('/pds-quickbooks/desktop/receivables-tax');amounts=report.invoices;billedTax=report.billed_tax;}
      catch(err){reportError='Invoice totals unavailable';}
    }
    if(!activity)body.append(tools);
    if(!activity && fixedMode==='invoice'){
      const schedule=el('details');
      schedule.append(el('summary','When are reminders sent?'),
        el('p',reminders.title+' Only opted-in customers with an open balance verified in the last 24 hours qualify. A missed check never sends several reminders for the same invoice at once.'));
      body.append(schedule);
    }
    body.append(notice);
    const search=el('input',null,'input');search.type='search';search.placeholder='Find invoice, customer, PO or status';search.setAttribute('aria-label',search.placeholder);
    const rows=el('div','','qbh-invoices'),orders=el('div','','qbh-invoices');
    if(fixedMode==='invoice' && !activity)body.append(el('h3','Open invoices'));
    if(!onlyNumber)body.append(search);
    body.append(rows,orders);
    function termsPanel(card, actions, row){
      if(row.desktop || row.closed || !(row.terms_sync || row.terms_review || row.terms_can_sync))return;
      const sync=row.terms_sync||{}, stop=sync.state==='queued';
      const note=el('div','','hint');
      note.setAttribute('role','status');
      const line=text=>note.append(el('div',text));
      if(row.terms_mismatch)line(['QuickBooks still shows',row.qb_terms,row.qb_due?'due '+row.qb_due:''].filter(Boolean).join(' ')+'.');
      if(sync.message)line(sync.message);
      if(row.reissue_required)line('Reminders paused. Once the terms match, send the corrected invoice to the customer.');
      card.append(note);
      if(!data.connected || !(stop || row.terms_can_sync))return;
      const action=button(stop?'Stop terms sync':'Sync invoice terms',async()=>{
        const target=row.number+' · QuickBooks #'+row.qb_number;
        if(!confirm(stop?'Stop the pending terms update for '+target+'?':
            'Update '+target+' to '+row.terms+', due '+row.due+' on the next Web Connector run? Only this invoice will change.'))return;
        action.disabled=true;
        let result;
        try{
          result=await fetchJSON('/pds-quickbooks/desktop/invoice-terms/'+encodeURIComponent(row.number)+(stop?'/stop':'/queue'),{
            method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify(stop?{check_id:sync.id}:{terms:row.terms,due_date:row.due,qb_number:row.qb_number,confirm:true})
          });
        }catch(err){
          note.textContent=err.message || 'Refresh and check the terms in QuickBooks Hub.';
          action.disabled=false;
          return;
        }
        note.textContent=result.message || (stop?'Terms sync stopped.':'Check the next Web Connector run.');
        if(body.isConnected)await window.pdsInvoiceTracker(host,fetchJSON,receive,activity,fixedMode,openMail,onlyNumber);
      });
      actions.append(action);
    }
    function pdfButton(name,url,meta=[]){
      const title=button(name,()=>window.PDSOfficePanels(name,panel=>{
        if(meta.length)panel.append(el('p',meta.join(' · ')));
        const link=el('a','Open PDF','btn');link.href=url;link.target='_blank';link.rel='noopener';panel.append(link);
        const frame=el('iframe');frame.title=name;frame.className='pds-tracker-document';frame.src=url;panel.append(frame);
      }));
      title.className='pds-tracker-title';
      return title;
    }
    function documentTitle(row,kind){
      if(row.desktop)return el('strong',[row.customer,'QuickBooks #'+row.qb_number].join(' · '));
      const invoice=kind==='invoice';
      const name=[row.number,invoice?row.customer:row.supplier].filter(Boolean).join(' · ');
      const url=invoice?'/documents/download/'+encodeURIComponent(row.number+'.pdf')+'?inline=1':
        '/pds-purchase-orders/'+encodeURIComponent(row.po_id)+'/document.pdf';
      const reference=invoice?row.qb_number:row.reference;
      return pdfButton(name,url,[reference?'QuickBooks #'+reference:'',row.job_number?'Job #'+row.job_number:'',row.jobsite,row.description].filter(Boolean));
    }
    function jobButton(r){
      const label=r.job_number?'Job #'+r.job_number:'Open job';
      if(!r.job_id)return r.job_number?el('span',label):null;
      const job=button(label,()=>document.dispatchEvent(new CustomEvent('moses-open-pds-job',{detail:{job_id:r.job_id,trigger:job}})));
      return job;
    }
    function select(value){
      mode=host.dataset.trackerMode=value;
      invoicesButton.setAttribute('aria-pressed',String(mode==='invoice'));poButton.setAttribute('aria-pressed',String(mode==='po'));
      rows.hidden=mode!=='invoice';orders.hidden=mode!=='po';draw();
    }
    let paymentPanel;
    async function reload(){
      const fresh=await fetchJSON(path);Object.assign(data,fresh);draw();
    }
    function billingLink(row){
      const title=(row.qb_number?'QuickBooks invoice #'+row.qb_number:row.number)+' · '+row.customer;
      return button(row.customer_id?'Change billing customer':'Link a QuickBooks customer',()=>window.PDSOfficePanels(title,(panel,overlay)=>{
        const search=el('input'),picker=el('select'),notice=el('p');
        search.type='search';search.placeholder='Search Doorks customer or address';
        search.setAttribute('aria-label',search.placeholder);picker.setAttribute('aria-label','Billing customer');
        notice.setAttribute('role','status');
        const initial=row.customer_id||'';
        function list(value){
          const term=search.value.trim().toLowerCase();
          picker.replaceChildren(new Option('Choose a Doorks billing customer',''));
          for(const c of data.billing_customers||[]){
            const label=[c.name,c.address].filter(Boolean).join(' · ');
            if(label.toLowerCase().includes(term))picker.add(new Option(label,c.id));
          }
          picker.value=value;
        }
        const save=button('Save billing customer',async()=>{
          if(!picker.value)return;
          save.disabled=true;
          try{
            await fetchJSON(path+'/'+encodeURIComponent(row.number)+'/billing-customer',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({customer_id:picker.value})});
            await reload();
            const fresh=[...data.invoices,...data.desktop_invoices].find(r=>r.number===row.number);
            panel.replaceChildren(el('p','Billing customer saved for '+title+'.'));
            if(fresh?.customer_id)panel.append(directoryButton(fresh),notice);
            if(fresh&&!fresh.closed){
              panel.append(window.pdsCustomerReminderSwitch(fetchJSON,fresh.customer_id,fresh.customer_enabled,picker.selectedOptions[0].textContent,reload));
              if(!fresh.to.length)panel.append(el('p','Enter a one-time address in the reminder draft or save the invoice email on this customer for automatic reminders.'));
              if(!data.enabled)panel.append(el('p','Automatic invoice reminders are off in Accounts Receivable.'));
            }
          }catch(error){notice.textContent=error.message;save.disabled=false;}
        });
        list(initial);save.disabled=!picker.value;
        search.oninput=()=>{list('');save.disabled=true;};
        picker.onchange=()=>{save.disabled=!picker.value;};
        function directoryButton(customer){
          const directory=button('Match customer in QuickBooks',async()=>{
            directory.disabled=true;
            try{
              const status=await fetchJSON('/pds-quickbooks/status');
              if(!status.desktop?.verified_at || status.desktop.setup_issue)throw Error('Verify the company in the QuickBooks Hub first.');
              const box=el('div');panel.append(box);
              const matches=window.pdsDesktopMatches(box,fetchJSON,reload,true);
              matches.update(status.desktop);await matches.open('customers',customer.customer,customer.customer_id);
            }catch(error){notice.textContent=error.message;directory.disabled=false;}
          });
          return directory;
        }
        if(row.customer_id)panel.append(directoryButton(row));
        panel.append(el('p','Choose the Doorks customer that should receive reminders for this invoice.'),search,picker,save,notice);
      }));
    }
    function draw(){
      rows.replaceChildren();orders.replaceChildren();metrics.replaceChildren();
      const periodLabel={month:'Monthly',year:'Annual',custom:'Selected period',all:'All-time'}[window.__doorksAcctPeriod?.mode]||'Monthly';
      const native=data.desktop_invoices||[];
      const byDue=(a,b)=>(a.due||'9999').localeCompare(b.due||'9999') ||
        (a.invoice_date||'').localeCompare(b.invoice_date||'') || a.number.localeCompare(b.number);
      const linked=[...data.invoices.filter(r=>r.qb_number||r.local_receivable),...native].sort(byDue);
      const open=linked.filter(r=>!r.closed&&!r.awaiting_issue);
      function showDue(target,r){
        if(r.closed||r.awaiting_issue)return;
        const days=r.due_in;
        const count=Math.abs(days);
        const unit=count===1?' day':' days';
        const label=days==null?'Due date unknown':days===0?'Due today':days<0?'Past due by '+count+unit:'Due in '+count+unit;
        const badge=el('strong',label,'pds-due-countdown');
        badge.dataset.state=days==null?'unknown':days<0?'late':'current';
        target.append(badge);
      }
      const near=r=>r.due_in!=null && r.due_in>=0 && r.due_in<=2;
      const late=r=>r.due_in!=null && r.due_in<0;
      const currency=n=>n.toLocaleString('en-US',{style:'currency',currency:'USD'});
      const total=(items,field)=>items.reduce((sum,r)=>sum+Math.round(Number(r[field]||0)*100),0)/100;
      const invoices=new Map(linked.map(r=>[r.number,r]));
      const verifiedAmounts=new Map(amounts.filter(r=>r.calculation_verified).map(r=>[r.number,r]));
      function detailsButton(r){
        return button('Details & history',()=>window.PDSOfficePanels(r.desktop?'QuickBooks #'+r.qb_number:r.number,host=>{
          host.append(el('h3',r.customer),el('p',r.status+' · '+(r.due?'Due '+r.due:'No due date recorded')));
          showDue(host,r);
          if(r.desktop&&(r.po_number||r.terms))host.append(el('p',[r.po_number&&'Customer PO · '+r.po_number,r.terms&&'Terms · '+r.terms].filter(Boolean).join(' · ')));
          if(data.connected)host.append(billingLink(r));
          if(r.to.length)host.append(el('p','To '+r.to.join(', ')+(r.cc.length?' · CC '+r.cc.join(', '):'')));
          if(r.automatic_hold)host.append(el('p','Reminder on hold · '+r.automatic_hold));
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
        }));
      }
      function tile(label,value,members,measure='Balance due',field='balance',unconfirmed=[]){
        const paymentView=field==='amount';
        function renderPanel(panel){
          const priorSearch=panel.querySelector('input[type=search]')?.value||'';
          if(paymentView)paymentPanel=panel;
          panel.replaceChildren();
          const header=el('div','','pds-breakdown-heading');
          const units=paymentView?['invoice','invoices']:['entry','entries'];
          header.append(el('strong',String(value)),el('span',members.length+' '+units[members.length===1?0:1]));
          panel.append(header);
          const tickets=[];
          let filter;
          if(paymentView && members.length+unconfirmed.length>1){
            filter=el('input',null,'input');
            filter.type='search';
            filter.placeholder='Search customer, invoice or PO';
            filter.setAttribute('aria-label','Search payments by customer, invoice or PO');
            panel.append(filter);
          }
          const fill=(entry,container,unverified=false)=>{
            const invoice=fixedMode==='invoice',r=invoice?(invoices.get(entry.number)||entry):entry;
            const card=el('article','','pds-breakdown-ticket');
            card.append(documentTitle(r,invoice?'invoice':'po'));
            const facts=el('dl');
            function fact(term,value){
              if(value==null || value==='')return;
              facts.append(el('dt',term),el('dd',String(value)));
            }
            if(invoice){
              if(invoices.has(r.number))showDue(card,r);
              const saved=verifiedAmounts.get(r.number);
              const primary=field==='balance'?r.balance:entry[field];
              if(!unverified)fact(measure,primary==null?'Awaiting sync':currency(Number(primary)));
              if(paymentView && !unverified){
                if(entry.receipts.length===1)fact('Payment date',entry.date);
                else for(const p of entry.receipts)fact(p.date,currency(Number(p.amount)));
              }
              if(saved){
                fact('Invoice total',currency(Number(saved.total)));
                fact('Before tax',currency(Number(saved.subtotal)));
                if(field!=='tax')fact('Sales tax',currency(Number(saved.tax)));
              }
              else if(paymentView && r.document_total!=null)fact('Invoice total',currency(Number(r.document_total)));
              if(field!=='balance')fact('Balance due',r.balance==null?'Awaiting sync':currency(Number(r.balance)));
              if(!r.desktop)fact('QuickBooks invoice',r.qb_number);
              if(r.automatic_hold)fact('Reminder on hold',r.automatic_hold);
              fact('Customer PO',r.po_number);fact('Terms',r.terms);fact('Status',r.status);fact('Due date',r.due);
            }else{
              fact('Remaining',r.outstanding);fact('Ordered',r.ordered);fact('Received',r.received);fact('QuickBooks PO',r.reference);
            }
            card.append(facts);
            if(r.jobsite)card.append(el('small',r.jobsite));
            const related=el('div','','pds-ticket-actions'),job=jobButton(r);
            if(job)related.append(job);
            if(invoice && invoices.has(r.number))termsPanel(card,related,r);
            if(paymentView || (invoice && r.automatic_hold))related.append(detailsButton(r));
            else if(invoice && data.connected && invoices.has(r.number))related.append(billingLink(r));
            for(const estimate of r.estimates||[]){
              const name=(estimate.source?'Source estimate ':'Job estimate ')+estimate.number+(estimate.total==null?'':' · '+currency(estimate.total));
              related.append(pdfButton(name,'/documents/download/'+encodeURIComponent(estimate.number+'.pdf')+'?inline=1'));
            }
            if(r.external_estimate_id)related.append(pdfButton('Uploaded estimate '+(r.external_estimate_number||''),'/document-vault/pds/'+encodeURIComponent(r.external_estimate_id)+'/file?inline=true'));
            if(related.childElementCount)card.append(related);
            container.append(card);
            if(filter)tickets.push({card,keys:[r.customer,r.number,r.qb_number,r.po_number,r.job_number,r.jobsite,r.status].join(' ').toLowerCase()});
          };
          for(const entry of members)fill(entry,panel);
          if(!members.length)panel.append(el('p',paymentView?'No dated QuickBooks payments in this period.':'No matching documents.'));
          let pending;
          if(unconfirmed.length){
            pending=el('details');
            pending.append(el('summary','Other closed invoices · all dates ('+unconfirmed.length+')'),
              el('p','No confirmed QuickBooks payment in this period. Excluded from the total above.','hint'));
            panel.append(pending);
            for(const r of unconfirmed)fill(r,pending,true);
          }
          if(filter){
            const empty=el('p','No matching invoices.');empty.hidden=true;panel.append(empty);
            filter.oninput=()=>{
              const needle=filter.value.trim().toLowerCase();
              for(const item of tickets)item.card.hidden=!item.keys.includes(needle);
              if(pending){
                pending.hidden=!tickets.some(x=>!x.card.hidden && pending.contains(x.card));
                if(needle)pending.open=!pending.hidden;
              }
              empty.hidden=tickets.some(x=>!x.card.hidden);
            };
            if(priorSearch){filter.value=priorSearch;filter.oninput();}
          }
        }
        // Reopening an office-marked invoice also refreshes the drawer underneath.
        if(paymentView && paymentPanel?.isConnected)renderPanel(paymentPanel);
        else if(paymentView)paymentPanel=null;
        const metric=button(label+' · '+value,()=>window.PDSOfficePanels(label,renderPanel));
        if(metrics.classList.contains('pds-ar-metrics')){
          metric.setAttribute('aria-label',label+' · '+value);
          metric.replaceChildren(el('span',label),el('strong',String(value)));
        }
        metrics.append(metric);
      }
      if(fixedMode==='invoice' && !activity){
        const verified=open.filter(r=>r.balance!=null);
        tile('Outstanding balance',currency(total(verified,'balance')),verified);
        tile('Awaiting payment',open.length,open);
        const waiting=linked.filter(r=>r.awaiting_issue);
        if(waiting.length)tile('Not sent',waiting.length,waiting,'Saved amount','document_total');
        tile('Due within 2 days',open.filter(near).length,open.filter(near));
        tile('Past due',open.filter(late).length,open.filter(late));
        const held=open.filter(r=>r.automatic_hold);
        if(held.length)tile('Reminders on hold',held.length,held);
        const unpaidUnknown=open.filter(r=>r.balance==null);
        if(unpaidUnknown.length)tile('Awaiting sync',unpaidUnknown.length,unpaidUnknown);
        const payments=[],unconfirmed=[];
        for(const r of linked){
          const dated=(r.payments||[]).filter(p=>p.date && Number(p.amount)>0);
          const receipts=dated.filter(p=>window.__doorksAcctInPeriod(p.date)).sort((a,b)=>b.date.localeCompare(a.date));
          if(receipts.length)payments.push({number:r.number,amount:total(receipts,'amount'),date:receipts[0].date,receipts});
          else if(r.closed && (!dated.length || r.status==='Office marked paid'))unconfirmed.push(r);
        }
        payments.sort((a,b)=>b.date.localeCompare(a.date));
        tile(periodLabel+' payments received',currency(total(payments,'amount')),payments,'Payment received','amount',unconfirmed);
        const period=billedTax.filter(r=>window.__doorksAcctInPeriod(r.date));
        const issued=linked.filter(r=>!r.awaiting_issue && r.invoice_date>='2026-12-01' && window.__doorksAcctInPeriod(r.invoice_date));
        const billed=issued.map(r=>({...r,billed:r.document_total??verifiedAmounts.get(r.number)?.total})).filter(r=>r.billed!=null);
        tile(periodLabel+' invoices issued',issued.length,issued);
        tile(periodLabel+' amount billed',currency(total(billed,'billed')),billed,'Invoice total','billed');
        const owing=issued.filter(r=>!r.closed && r.balance!=null);
        tile('Still owed on period invoices',currency(total(owing,'balance')),owing);
        if(reportError)metrics.append(el('p',reportError));
        else{
          tile(periodLabel+' sales tax billed',currency(total(period,'tax')),period,'Sales tax billed','tax');
        }
      }else if(fixedMode==='po' && !activity){
        const awaiting=data.orders.filter(r=>!r.closed);
        tile('Awaiting parts',awaiting.length,awaiting);
        const partial=awaiting.filter(r=>Number(r.received)>0);
        tile('Partially received',partial.length,partial);
      }
      const term=search.value.trim().toLowerCase();
      for(const r of (fixedMode==='po'?[]:fixedMode==='invoice'?linked:[...data.invoices,...native].sort(byDue))){
        if(onlyNumber && r.number!==onlyNumber || !activity && (r.closed || fixedMode==='invoice' && r.awaiting_issue))continue;
        if(![r.number,r.qb_number,r.po_number,r.job_number,r.customer,r.jobsite,r.status,r.automatic_hold && 'reminder on hold '+r.automatic_hold].join(' ').toLowerCase().includes(term))continue;
        const card=el('article','','qbh-batch-card');
        const title=documentTitle(r,'invoice');
        const actions=el('div','','pds-ticket-actions');
        card.append(title,el('div',r.jobsite),el('div',[r.status,r.document_total!=null?'Invoice '+currency(Number(r.document_total)):'',r.balance==null?'':'Balance '+currency(Number(r.balance)),r.qb_number?'QB '+r.qb_number:''].filter(Boolean).join(' · ')),
          el('small',[r.terms,r.sent?'Sent '+r.sent:r.invoice_date?'Dated '+r.invoice_date:'',r.due?'Due '+r.due:'',r.as_of?'Last sync '+new Date(r.as_of).toLocaleString():''].filter(Boolean).join(' · ')));
        if(fixedMode==='invoice')showDue(card,r);
        termsPanel(card,actions,r);
        if(data.connected)actions.append(billingLink(r));
        if(!r.closed && !r.awaiting_issue && openMail && !r.terms_review){
          const resultNote=el('p','','hint');
          resultNote.setAttribute('role','status');resultNote.hidden=true;
          card.append(resultNote);
          const draft=button('Send reminder',async()=>{
            draft.disabled=true;
            resultNote.hidden=false;resultNote.textContent='Checking the invoice and preparing your draft…';
            try{
              const result=await fetchJSON(path+'/'+encodeURIComponent(r.number)+'/reminder-draft',{method:'POST'});
              if(card.isConnected)await openMail(result.id);
            }catch(err){
              resultNote.textContent=err.message||'Refresh Accounts Receivable and try again.';
              resultNote.scrollIntoView({block:'nearest'});draft.disabled=false;
            }
          });
          actions.append(draft);
        }
        if(!r.closed && !r.awaiting_issue){
          const active=data.enabled && r.customer_enabled && !r.paused;
          const hold=active && r.automatic_hold;
          const state=el('span',hold?'Reminder on hold':active?'Reminders on':'Reminders off','pds-reminder-badge');
          state.dataset.enabled=String(Boolean(active && !hold));card.append(state);
          const reason=hold || (!data.connected?'Connect QuickBooks to verify balances.':
            !data.enabled?'Automatic reminders are off in Accounts Receivable.':
            r.paused?'Paused for this invoice.':!r.customer_id?'Link a billing customer.':
            !r.customer_enabled?'Customer reminders are off.':!r.to.length?'Check the invoice email.':
            !r.next_date?'Review payment terms.':'');
          const countdown=r.days_left===0?'Reminder due today':'Next reminder in '+r.days_left+'d';
          card.append(el('small',reason || countdown+' · '+r.next_date));
        }
        if(!activity && !r.awaiting_issue){
          const controls=el('div','','pds-reminder-controls');
          window.pdsInvoiceReminderControls(controls,fetchJSON,r,reload);card.append(controls);
        }
        actions.prepend(detailsButton(r));card.append(actions);rows.append(card);
      }
      for(const r of (fixedMode==='invoice'?[]:data.orders)){
        if(onlyNumber && r.number!==onlyNumber || !activity && r.closed)continue;
        if(![r.number,r.reference,r.local,r.status,r.supplier].join(' ').toLowerCase().includes(term))continue;
        const card=el('article','','qbh-batch-card');card.append(documentTitle(r,'po'),el('span','QB '+r.reference+' · '+r.receiving_status+' · Desktop '+r.status));
        card.append(button('Receiving details',()=>window.PDSOfficePanels(r.desktop?'QuickBooks #'+r.qb_number:r.number,host=>{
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
      if(!rows.childElementCount)rows.textContent=fixedMode==='invoice' && !activity?
        (term?'No matching open invoices.':'No open invoices.')+' See payments received for paid invoices.':'No matching sent invoices.';
      if(!orders.childElementCount)orders.textContent='No matching synced purchase orders.';
    }
    search.oninput=draw;select(mode);
  }catch(err){body.textContent=err.message;}
};
