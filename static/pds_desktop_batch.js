// Office review of prepared handoffs for the currently connected Desktop company.
window.mountPdsDesktopBatch = function(host, fetchJSON, refresh, openRecord) {
  const prepare = host.querySelector('[data-prepare]');
  const queue = host.querySelector('[data-queue]');
  const review = host.querySelector('[data-results]');
  const status = host.querySelector('[role=status]');
  const workspace=host.querySelector('[data-workbench]');
  let snapshot, outcomes = [], busy = false;
  function closePanel(){
    workspace.hidden=true; workspace.replaceChildren();
  }
  function panel(title, draw){
    closePanel();workspace.hidden=false;workspace.setAttribute('aria-label',title);
    const header=node('header','','qbh-workbench-head');
    const heading=node('h4',title),close=node('button','Close','btn');
    close.type='button';close.onclick=()=>{closePanel();(review.hidden ? prepare : review).focus();};
    header.append(heading,close);
    const body=node('div','','qbh-workbench-body');workspace.append(header,body);
    draw(body);heading.tabIndex=-1;heading.focus({preventScroll:true});
  }

  function node(tag, text, cls='') {
    const el=document.createElement(tag); el.textContent=text; el.className=cls;
    return el;
  }
  const post = (url, data) => fetchJSON('/pds-quickbooks/'+url, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  function update(state, invoices, orders) {
    const desktop=state?.desktop;
    host.hidden=!(state?.edition==='desktop' && desktop?.company_scope);
    if(snapshot && snapshot.scope!==desktop?.company_scope){
      outcomes=[];review.hidden=true;status.textContent='';closePanel();
    }
    const entries=[...invoices.map(row=>({kind:'invoice',row})),...orders.map(row=>({kind:'supplier_po',row}))].filter(({kind,row})=>{
      const key=kind+':'+row.number;
      return !row.quickbooks_number && !desktop?.postings?.[key] && !['queued','matched','confirmed'].includes(desktop?.number_checks?.[key]?.state);
    });
    snapshot={scope:desktop?.company_scope, company:desktop?.company,
      pending:entries.filter(({row})=>row.handoff_status==='not_prepared' && (row.ready || row.can_prepare_without_email)),
      prepared:entries.filter(({row})=>row.ready && row.handoff_status==='prepared_for_review')};
    prepare.textContent='Prepare all ready ('+snapshot.pending.length+')';
    queue.textContent='Queue saved matches ('+snapshot.prepared.length+')';
    prepare.disabled=busy || !snapshot.pending.length;
    queue.disabled=busy || !snapshot.prepared.length;
  }
  function identity({row}) {
    return [row.number,row.vendor||row.customer,'$'+row.total].filter(Boolean).join(' · ');
  }
  function resultsPanel() {
    panel('QuickBooks handoff results',panel=>{
      for(const {entry,message,done} of [...outcomes].sort((a,b)=>Number(a.done)-Number(b.done))){
        const card=node('article','','qbh-batch-card');
        const description=node('span',message);card.append(node('strong',identity(entry)),description);
        if(!done && openRecord) {
          const inspect=node('button','Review document','btn');
          const details=node('div','','qbh-result-document');details.hidden=true;
          inspect.setAttribute('aria-expanded','false');
          inspect.onclick=()=>{
            details.hidden=!details.hidden;inspect.setAttribute('aria-expanded',String(!details.hidden));
            if(!details.hidden)openRecord(entry,details,(row,receipt)=>{
              if(!row.matched_account && !receipt)return;
              const result=outcomes.find(item=>item.entry===entry);
              if(!result)return;
              if(receipt && ['queued','issued','created'].includes(receipt.state)){
                result.done=true;
                result.message={queued:'Queued for the next Web Connector update.',issued:'Awaiting QuickBooks receipt.',created:'Created in QuickBooks.'}[receipt.state];
                const count=outcomes.filter(item=>item.done).length;
                status.textContent=count+' queued for Web Connector · '+(outcomes.length-count)+' to review.';
              }else if(row.matched_account && message.startsWith('Match the ')){
                result.message='Linked to '+row.matched_account+'. Review items or queue with saved matches.';
              }
              description.textContent=result.message;
            });
          };
          card.append(inspect,details);
        }
        panel.append(card);
      }
    });
  }
  review.onclick=resultsPanel;
  function consent(send) {
    if(busy)return;
    const entries=send?snapshot.prepared:snapshot.pending;
    const scope=snapshot.scope;
    panel(send?'Queue for QuickBooks':'Prepare for QuickBooks',panel=>{
      const checked=new Set(entries.filter(({row})=>send||row.ready));
      const run=node('button','','btn btn-orange');
      const label=()=>{run.textContent=(send?'Check and queue':'Prepare selected')+' ('+checked.size+')';run.disabled=!checked.size;};
      panel.append(node('p',send?'Queue matching documents for '+snapshot.company+' on the next Web Connector update.':'Review the documents to prepare for '+snapshot.company+'.'));
      for(const group of (send?[entries]:[entries.filter(e=>!e.row.ready),entries.filter(e=>e.row.ready)])){
        if(!group.length)continue;
        if(!send)panel.append(node('h3',group[0].row.ready?'Ready to prepare':'Confirm documents handled outside Doorks'));
        for(const entry of group){
          const field=node('label','','qbh-batch-card qbh-batch-choice'),box=document.createElement('input');
          box.type='checkbox';box.checked=checked.has(entry);
          const info=node('span','');info.append(node('strong',identity(entry)));
          if(!send && !entry.row.ready){
            info.append(node('small',entry.kind==='invoice'?'I confirm this invoice is ready without a Doorks email.':'I confirm this order was placed with the supplier.'));
          }
          if(send && !entry.row.matched_account)info.append(node('small','Account match needed'));
          box.onchange=()=>{if(box.checked)checked.add(entry);else checked.delete(entry);label();};
          field.append(box,info);panel.append(field);
        }
      }
      label();panel.append(run);
      run.onclick=()=>{if(busy || snapshot.scope!==scope || !host.isConnected)return;closePanel();execute(send,[...checked],scope);};
    });
  }
  async function execute(send, entries, scope) {
    busy=true;prepare.disabled=true;queue.disabled=true;review.hidden=true;outcomes=[];
    const active=()=>host.isConnected && snapshot.scope===scope;
    function report(entry,message,done=false){outcomes.push({entry,message,done});}
    try {
      if(send){
        for(const entry of entries){
          if(!active())break;
          const {kind,row}=entry;
          status.textContent='Checking '+row.number+' ('+(outcomes.length+1)+' of '+entries.length+')…';
          if(!row.matched_account){report(entry,'Match the '+(kind==='invoice'?'customer':'supplier')+' in QuickBooks.');continue;}
          const path='desktop/posting/'+kind+'/'+encodeURIComponent(row.number);
          try {
            const current=await fetchJSON('/pds-quickbooks/'+path);
            if(!active())break;
            if(current.company_scope!==scope || current.document_version!==row.fingerprint || current.party!==row.matched_list_id || current.total!==row.total){
              report(entry,'The company, account or document changed. Refresh and review.');continue;
            }
            if(!current.saved_settings){
              const needed=current.lines.filter(l=>!l.match || !(l.match.verified_code || ['Previously used','Approved catalog link','Saved charge match'].includes(l.match.reason)));
              report(entry,needed.length?'Review item matches: '+needed.map(l=>l.code||l.description).join(', '):'Review payment terms or sales tax settings for this invoice.');continue;
            }
            await post(path,{confirm:true,use_saved_matches:true,save_returned_number:true,
              token:current.token,items:current.lines.map(l=>l.match.name),item_ids:current.lines.map(l=>l.match.id),
              item_run:current.item_catalog.run,...current.saved_settings});
            report(entry,'Queued for the next Web Connector update.',true);
          } catch(err){report(entry,err.message);}
        }
      }else{
        for(let i=0;i<entries.length && active();i+=100){
          const chunk=entries.slice(i,i+100);
          status.textContent='Preparing '+(i+1)+'–'+(i+chunk.length)+' of '+entries.length+'…';
          const documents=chunk.map(({kind,row})=>({kind,number:row.number,without_email:!row.ready,
            fingerprint:!row.ready && kind==='invoice'?row.document_version:row.fingerprint}));
          const response=await post('prepare-batch',{confirm:true,company_scope:scope,documents});
          for(const result of response.documents){
            const entry=chunk.find(e=>e.kind===result.kind && e.row.number===result.number);
            if(entry)report(entry,result.result,['Prepared','Already prepared'].includes(result.result));
          }
        }
      }
      if(active()){
        const count=outcomes.filter(r=>r.done).length;
        status.textContent=count+(send?' queued for Web Connector':' prepared')+' · '+(entries.length-count)+' to review.';
      }
    }catch(err){status.textContent='Batch interrupted: '+err.message+' · '+outcomes.filter(r=>r.done).length+' confirmed.';}
    finally{
      busy=false;
      if(active()){
        review.hidden=!outcomes.length;
        if(outcomes.some(r=>!r.done))resultsPanel();
        try{await refresh(false);}catch(err){status.textContent+=' Refresh the hub to check activity.';}
        prepare.disabled=!snapshot.pending.length;queue.disabled=!snapshot.prepared.length;
      }
    }
  }
  prepare.onclick=()=>consent(false);
  queue.onclick=()=>consent(true);
  return update;
};
