// Select CCs, then review the exact server-generated envelope before approving it.
window.PDSPOEmailReview = async function ({record, base, request, current, accounting}) {
  const url = base + '/' + encodeURIComponent(record.id);
  const contacts = await request(url + '/email-recipients');
  if (!current()) return;
  function node(tag, value, cls) {
    const el = document.createElement(tag);
    if (value) el.textContent = value;
    if (cls) el.className = cls;
    return el;
  }
  const dialog = node('dialog', '', 'pds635-review pds-po-mail');
  dialog.setAttribute('aria-label', 'Purchase order email');
  const heading = node('h3','Recipients for '+record.po_number);
  const fields = node('div','', 'pds654-details');
  function detail(label, value) {
    const row=node('div'); row.append(node('strong',label),node('span',value||'—')); fields.append(row);
  }
  detail('Vendor',contacts.to);
  detail('Sender copy',contacts.to.toLowerCase()===contacts.sender.toLowerCase()?'Already included in To':contacts.sender);
  const others = contacts.required_cc.filter(v=>v.toLowerCase()!==contacts.sender.toLowerCase());
  if (others.length) detail('Purchasing copies',others.join(', '));
  const select = node('fieldset'), legend=node('legend','Add recipients'); select.append(legend);
  for (const row of contacts.choices) {
    const label=node('label'), input=node('input'); input.type='checkbox';input.value=row.email;
    label.append(input,node('span',[row.name,row.email,row.group].filter(Boolean).join(' · '))); select.append(label);
  }
  select.hidden=!contacts.choices.length;
  const actions=node('div','','pds649-actions'), cancel=node('button','Close','btn'), go=node('button',contacts.resend_of?'Review resend':'Review email','btn btn-orange');
  const note=node('p','','hint');note.setAttribute('role','status');
  cancel.type=go.type='button'; cancel.onclick=()=>dialog.close();
  actions.append(cancel,go);dialog.append(heading,fields,select,note,actions);document.body.append(dialog);
  const done=new Promise(resolve=>dialog.addEventListener('close',()=>{dialog.remove();resolve();},{once:true}));
  let proposal, sent=false;
  const post=(path,body)=>request(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  go.onclick=async()=>{
    if(!current()){dialog.close();return;}
    go.disabled=true; note.textContent='';
    try {
      if(!proposal) {
        const selected_cc=[...select.querySelectorAll(':checked')].map(e=>e.value);
        const result=await post(url+'/email-proposal',{selected_cc,resend_of:contacts.resend_of||""});
        if(!current() || !dialog.open) return;
        if(!result.proposal?.id || result.proposal.number!==record.po_number || result.proposal.record_id!==record.id)
          throw Error('The order changed. Close this review and reopen the purchase order.');
        proposal=result.proposal;
        heading.textContent='Review purchase order email';fields.replaceChildren();select.hidden=true;
        for(const [label,value] of [['To',proposal.to],['CC',proposal.cc],['Reply to',proposal.reply_to],['Subject',proposal.subject],['Attachment',proposal.attachment_filename],['Total',proposal.total]]) detail(label,String(value||''));
        if(proposal.quickbooks_number && proposal.quickbooks_number!==proposal.number)
          detail('QuickBooks reference',proposal.quickbooks_number);
        if(accounting && !contacts.resend_of && !proposal.quickbooks_number)note.textContent=accounting.notice;
        go.textContent='Approve & Send';go.disabled=false;
      } else {
        const result=await post(base+'/email-proposal/'+encodeURIComponent(proposal.id)+'/decision',{approve:true});
        sent=result.sent===true;go.remove();note.textContent=result.sent?'Email provider accepted '+proposal.number+' for '+proposal.to+'. '+(result.followup||''):'Delivery status: '+result.state+'. Check email history before retrying.';
        if(sent && current())accounting?.show(note,result,()=>dialog.close());
      }
    } catch(error){ note.textContent=error.message||String(error); if(!proposal)go.disabled=false; }
  };
  dialog.showModal();await done;return sent;
};
