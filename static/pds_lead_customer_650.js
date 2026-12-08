/* Office ticket drawer for promoting a lead to a QuickBooks billing customer. */
window.PDSLeadCustomer650 = function (job, fetchJSON, afterSave) {
  'use strict';
  function node(tag, text, css) {
    const el=document.createElement(tag);
    if(text) el.textContent=text;
    if(css) el.className=css;
    return el;
  }
  function field(label, input) {
    const wrapper=node('label',label);
    wrapper.append(input); return wrapper;
  }
  function input(value='', maxlength=255, required=false) {
    const el=node('input','','input');
    el.value=value || ''; el.maxLength=maxlength; el.required=required; return el;
  }
  const progress={
    queued:'Waiting for the next Web Connector update.',
    issued:'Sent to QuickBooks. Check the result in QuickBooks Hub.',
    created:'QuickBooks created this customer.',
    linked:'This customer is linked to QuickBooks.',
    needs_match:'Open QuickBooks Hub → Setup → Customer and vendor matches to review the existing QuickBooks record.'
  };
  return window.PDSOfficePanels('Set up QuickBooks customer', async host=>{
    const body=node('div','','qbd-records'), info=node('p','Loading billing details…','qbd-status');
    info.setAttribute('role','status'); body.append(info); host.append(body);
    if(!job?.id) {info.textContent='Save the ticket before setting up its billing customer.'; return;}
    const path='/pds-quickbooks/desktop/lead-customer/'+encodeURIComponent(job.id);
    let data;
    try { data=await fetchJSON(path); }
    catch(error) {info.textContent=error.message || 'Billing details are unavailable.'; return;}
    if(!host.isConnected) return;
    const summary=node('section','','qbd-edit');
    summary.append(node('strong',data.company || 'Lead contact and site'),
      node('div',[data.contact,data.email,data.phone].filter(Boolean).join(' · ')),
      node('div',data.address || 'No job site saved.'));
    body.insertBefore(summary,info);
    const state=data.linked ? 'linked' : data.queue_state;
    if(['linked','created','issued'].includes(state)) {info.textContent=data.match_detail || progress[state]; return;}
    if(!data.revision) {info.textContent='Reopen this ticket to review the latest customer details.';return;}
    info.textContent=state==='needs_match' ? data.match_detail || '' : '';
    const form=node('form','','qbd-edit');
    const select=node('select','','input');
    const contacts=Array.isArray(data.customers) ? data.customers : [];
    const customers=new Map(contacts.filter(row=>row.id && row.name).map(row=>[String(row.id),String(row.name)]));
    const bound=String(data.customer_id || '');
    let create=false, picked=bound, working=false, previousName='';
    const createChoice='__new_billing_customer__';
    const details=node('div'), name=input('',255,true), qbName=input('',41,true);
    details.style.display='grid'; details.style.gap='12px';
    const email=input(), address=input('',500), phone=input('',40);
    email.type='email'; email.autocomplete='off'; phone.type='tel';
    if(bound){
      form.append(node('strong','Billing customer · '+(customers.get(bound) || data.company || bound)));
    } else {
      select.required=true; select.append(new Option('Select a customer…',''));
      for(const [id,title] of customers) select.append(new Option(title,id));
      select.append(new Option('Create a new Doorks customer',createChoice));
      form.append(field('Billing customer',select));
    }
    const mode=node('select','','input');
    mode.append(new Option('Link an existing QuickBooks customer','existing'));
    if(state!=='queued') mode.append(new Option('Set up a new QuickBooks customer','new'));
    const search=input(data.company,200); search.type='search'; search.autocomplete='off';
    const matches=node('div','','qbd-records'), searchStatus=node('small','','qbd-status');
    searchStatus.setAttribute('role','status');
    const refresh=node('button','Refresh from QuickBooks','btn'); refresh.type='button';
    const finder=node('div','','qbd-edit');
    finder.append(field('Search QuickBooks customers',search),searchStatus,matches,refresh);
    const choice=node('p','','qbd-status');
    let selected=null, serial=0, timer;
    const approval=node('input'); approval.type='checkbox'; approval.required=true;
    const review=node('label','','qbd-check');
    const reviewText=node('span'); review.append(approval,reviewText);
    const save=node('button','Approve customer setup','btn btn-orange'); save.type='submit';
    const actions=node('div','','qbd-actions'); actions.append(save);
    form.append(details); body.insertBefore(form,info);
    const reviewName=field('QuickBooks customer name (up to 41 characters)',qbName);
    const fields=node('div','','qbd-pair');
    fields.append(field('New billing customer name',name),field('Accounts payable email (optional)',email),
      field('Billing address (optional)',address),field('Customer phone (optional)',phone));
    async function searchDesktop() {
      const generation=++serial;
      matches.replaceChildren(); selected=null; choice.textContent=''; approval.checked=false;
      searchStatus.textContent='Searching QuickBooks customers…';
      try {
        const result=await fetchJSON(path+'/directory?'+new URLSearchParams({term:search.value}));
        if(generation!==serial || !host.isConnected || mode.value!=='existing') return;
        const rows=result.items || [];
        if (!result.run) searchStatus.textContent='No Desktop customer list has been read yet.';
        else {
          const updated=new Date(result.updated_at);
          const date=Number.isNaN(updated.getTime())?'':(' · Updated '+updated.toLocaleDateString());
          searchStatus.textContent=(rows.length?(result.more?'First 40 matches. Type more to narrow the list.':'Choose a QuickBooks customer.'):'No matching QuickBooks customers.')+date;
        }
        if(result.requested) searchStatus.textContent+=' Refresh queued. Run Web Connector, then search again.';
        for(const row of rows) {
          const pick=node('button','','btn'); pick.type='button'; pick.setAttribute('aria-pressed','false');
          pick.style.cssText='display:grid;text-align:left;gap:2px';
          pick.append(node('strong',row.name));
          const details=[row.company!==row.name && row.company,row.address,row.email].filter(Boolean).join(' · ');
          if(details) pick.append(node('small',details));
          pick.onclick=()=>{
            for(const item of matches.children) item.setAttribute('aria-pressed','false');
            pick.setAttribute('aria-pressed','true'); selected={run:result.run,id:row.id,name:row.name,shared:row.billing_links>0};
            reviewText.textContent=selected.shared ? 'Use shared billing account. This department will bill to '+row.name+'.' : 'I reviewed the Doorks billing customer and the selected QuickBooks account.';
            choice.textContent='Selected QuickBooks customer · '+row.name; approval.checked=false;
          };
          matches.append(pick);
        }
      } catch(error) { if(generation===serial) searchStatus.textContent=error.message || 'QuickBooks search failed.'; }
    }
    refresh.onclick=async()=>{
      refresh.disabled=true;
      try {
        await fetchJSON(path+'/directory/read',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:true})});
        await searchDesktop();
      } catch(error) {searchStatus.textContent=error.message;}
      finally {refresh.disabled=false;}
    };
    search.oninput=()=>{
      ++serial; selected=null;choice.textContent='';approval.checked=false;matches.replaceChildren();
      searchStatus.textContent='Searching…';clearTimeout(timer);timer=setTimeout(searchDesktop,180);
    };
    search.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();clearTimeout(timer);searchDesktop();}};
    const modeField=field('QuickBooks action',mode);
    function choose() {
      create=!bound && select.value===createChoice;
      picked=bound || (!create ? select.value : '');
      details.replaceChildren(); approval.checked=false; info.textContent='';
      email.value=''; address.value=''; phone.value=create ? data.phone || '' : '';
      name.value=create ? data.company || '' : customers.get(picked) || (bound ? data.company || '' : '');
      previousName=name.value; qbName.value=name.value;
      ++serial;clearTimeout(timer);selected=null;choice.textContent='';
      details.append(modeField);
      if(mode.value==='existing') {
        details.append(finder,choice);searchDesktop();
        reviewText.textContent='I reviewed the Doorks billing customer and the selected QuickBooks account.';
        save.textContent='Link selected customer';
      } else {
        reviewText.textContent='I reviewed the billing customer and the QuickBooks name.';
        save.textContent='Approve customer setup';
      }
      if(!picked && !create) return;
      if(create) details.append(fields);
      if(mode.value==='new') details.append(reviewName);
      details.append(review,actions);
      if(mode.value==='new' && qbName.value.length>41) info.textContent='Shorten the QuickBooks name to 41 characters or fewer.';
    }
    select.onchange=choose;mode.onchange=choose;
    name.oninput=()=>{ if(qbName.value===previousName) qbName.value=name.value; previousName=name.value; };
    form.oninput=e=>{ if(e.target!==approval) approval.checked=false; };
    choose();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(working || !approval.checked || (!picked && !create)) return;
      if(mode.value==='existing' && !selected) {info.textContent='Select the matching QuickBooks customer first.';search.focus();return;}
      if(mode.value==='new' && (!qbName.value.trim() || qbName.value.trim().length>41)) {
        info.textContent='Enter a QuickBooks name between 1 and 41 characters.'; qbName.focus(); return;
      }
      if(create && !name.value.trim()) {info.textContent='Enter the new billing customer name.'; name.focus(); return;}
      working=true; save.disabled=true; form.inert=true;
      const payload={revision:data.revision,customer_id:picked,create,account_name:name.value.trim(),
        qb_name:selected ? selected.name : qbName.value.trim(),billing_email:create ? email.value.trim() : '',
        billing_address:create ? address.value.trim() : '',phone:create ? phone.value.trim() : '',confirm:true};
      if(selected){payload.desktop_id=selected.id;payload.directory_run=selected.run;payload.shared_billing=selected.shared;}
      try {
        const result=await fetchJSON(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        form.remove();
        const guidance=progress[result.status];
        info.textContent=[result.message,guidance && guidance!==result.message ? guidance : ''].filter(Boolean).join(' ') || 'Customer setup saved.';
        if(typeof afterSave==='function') await afterSave();
      } catch(error) {
        if(form.isConnected) {info.textContent=error.message || 'Unable to save. Reopen the ticket to review the current record.'; approval.checked=false;}
      } finally {working=false;save.disabled=false;form.inert=false;}
    };
  });
};
