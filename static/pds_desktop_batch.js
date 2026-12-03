window.mountPdsDesktopBatch = function(host, fetchJSON, refresh) {
  const prepare = host.querySelector('[data-prepare]');
  const queue = host.querySelector('[data-queue]');
  const status = host.querySelector('[role=status]');
  const details = host.querySelector('details');
  const results = details.querySelector('ul');
  let snapshot;
  let busy = false;
  const post = (url, payload) => fetchJSON('/pds-quickbooks/'+url, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
  });

  function update(state, invoices, orders) {
    const desktop = state?.desktop;
    host.hidden = !(state?.edition==='desktop' && desktop?.company_scope);
    const entries = [...invoices.map(row=>({kind:'invoice',row})), ...orders.map(row=>({kind:'supplier_po',row}))]
      .filter(({kind,row})=>{
        const key=kind+':'+row.number;
        return row.ready && !row.quickbooks_number && (kind!=='invoice' || row.resend_accepted) &&
          !desktop?.postings?.[key] && !['queued','matched','confirmed'].includes(desktop?.number_checks?.[key]?.state);
      });
    snapshot = {scope:desktop?.company_scope, company:desktop?.company,
      pending:entries.filter(({row})=>row.handoff_status==='not_prepared'),
      matched:entries.filter(({row})=>row.handoff_status==='prepared_for_review' && row.matched_account)};
    prepare.textContent='Prepare all ready ('+snapshot.pending.length+')';
    queue.textContent='Queue saved matches ('+snapshot.matched.length+')';
    prepare.disabled=busy || !snapshot.pending.length;
    queue.disabled=busy || !snapshot.matched.length;
  }

  async function run(send) {
    if(busy || !snapshot || !host.isConnected) return;
    const {pending,matched,scope,company}=snapshot;
    const entries=send?matched:pending;
    if(!entries.length) return;
    if(send && !window.confirm('Queue up to '+entries.length+' prepared documents for '+company+'? Web Connector can create them on its next update. Documents needing a new choice stay in review.')) return;
    busy=true; prepare.disabled=true; queue.disabled=true;
    details.hidden=true; details.open=false; results.replaceChildren();
    let count=0, reviewed=0;
    function report(number,message,done) {
      if(done) count++;
      reviewed++;
      if(!done) {
        const item=document.createElement('li');
        item.textContent=number+' · '+message; results.append(item); details.hidden=false;
      }
    }
    function active() { return host.isConnected && snapshot.scope===scope; }
    try {
      if(send) {
        for(const {kind,row} of entries) {
          if(!active()) break;
          status.textContent='Checking '+row.number+' ('+(reviewed+1)+' of '+entries.length+')…';
          const url='desktop/posting/'+kind+'/'+encodeURIComponent(row.number);
          try {
            const current=await fetchJSON('/pds-quickbooks/'+url);
            if(!active()) break;
            if(current.company_scope!==scope || current.document_version!==row.fingerprint ||
                current.party!==row.matched_list_id || current.total!==row.total || !current.saved_settings) {
              report(row.number,'Open the individual posting review for this account and its item or tax choices.',false);
              continue;
            }
            await post(url,{confirm:true,use_saved_matches:true,save_returned_number:true,
              token:current.token,items:current.lines.map(l=>l.match.name),item_ids:current.lines.map(l=>l.match.id),
              item_run:current.item_catalog.run,...current.saved_settings});
            report(row.number,'Queued',true);
          } catch(err) { report(row.number,err.message+' · Check Activity before retrying.',false); }
        }
      } else {
        for(let i=0;i<entries.length && active();i+=100) {
          status.textContent='Preparing '+(i+1)+'–'+Math.min(i+100,entries.length)+' of '+entries.length+'…';
          const documents=entries.slice(i,i+100).map(({kind,row})=>({kind,number:row.number,fingerprint:row.fingerprint}));
          const response=await post('prepare-batch',{confirm:true,company_scope:scope,documents});
          for(const result of response.documents) report(result.number,result.result,result.result==='Prepared');
        }
      }
      status.textContent=count+(send?' queued for Web Connector':' prepared')+' · '+(reviewed-count)+' to review.';
    } catch(err) {
      status.textContent=err.message+' · '+count+' confirmed in this batch. Refresh to see the remaining documents.';
    } finally {
      busy=false;
      if(host.isConnected) await refresh(false);
    }
  }
  prepare.onclick=()=>run(false);
  queue.onclick=()=>run(true);
  return update;
};
