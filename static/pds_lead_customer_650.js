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
    if(progress[state]) {info.textContent=progress[state]; return;}
    if(!data.revision) {info.textContent='Reopen this ticket to review the latest customer details.';return;}
    info.textContent='';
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
    const approval=node('input'); approval.type='checkbox'; approval.required=true;
    const review=node('label','','qbd-check');
    review.append(approval,node('span','I reviewed the billing customer and the QuickBooks name.'));
    const save=node('button','Approve customer setup','btn btn-orange'); save.type='submit';
    const actions=node('div','','qbd-actions'); actions.append(save);
    form.append(details); body.insertBefore(form,info);
    const reviewName=field('QuickBooks customer name (up to 41 characters)',qbName);
    const fields=node('div','','qbd-pair');
    fields.append(field('New billing customer name',name),field('Accounts payable email (optional)',email),
      field('Billing address (optional)',address),field('Customer phone (optional)',phone));
    function choose() {
      create=!bound && select.value===createChoice;
      picked=bound || (!create ? select.value : '');
      details.replaceChildren(); approval.checked=false; info.textContent='';
      email.value=''; address.value=''; phone.value=create ? data.phone || '' : '';
      name.value=create ? data.company || '' : customers.get(picked) || (bound ? data.company || '' : '');
      previousName=name.value; qbName.value=name.value;
      if(!picked && !create) return;
      if(create) details.append(fields);
      details.append(reviewName,review,actions);
      if(qbName.value.length>41) info.textContent='Shorten the QuickBooks name to 41 characters or fewer.';
    }
    select.onchange=choose;
    name.oninput=()=>{ if(qbName.value===previousName) qbName.value=name.value; previousName=name.value; };
    form.oninput=e=>{ if(e.target!==approval) approval.checked=false; };
    choose();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(working || !approval.checked || (!picked && !create)) return;
      if(!qbName.value.trim() || qbName.value.trim().length>41) {
        info.textContent='Enter a QuickBooks name between 1 and 41 characters.'; qbName.focus(); return;
      }
      if(create && !name.value.trim()) {info.textContent='Enter the new billing customer name.'; name.focus(); return;}
      working=true; save.disabled=true; form.inert=true;
      const payload={revision:data.revision,customer_id:picked,create,account_name:name.value.trim(),
        qb_name:qbName.value.trim(),billing_email:create ? email.value.trim() : '',
        billing_address:create ? address.value.trim() : '',phone:create ? phone.value.trim() : '',confirm:true};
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
