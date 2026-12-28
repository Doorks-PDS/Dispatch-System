/* Customer PO replies are matched by the server. A review cannot upload or send on its own. */
(() => {
  'use strict';
  const path='/moses-action-center/pds/billing-board/po-replies';
  function el(tag,text,cls){
    const node=document.createElement(tag);
    if(text!=null)node.textContent=text;
    if(cls)node.className=cls;
    return node;
  }
  function button(text,click,primary=false){
    const b=el('button',text,primary?'btn btn-orange':'btn');
    b.type='button';b.onclick=click;
    return b;
  }
  function link(text,url){
    const a=el('a',text,'btn');a.target='_blank';a.rel='noopener noreferrer';a.href=url;
    return a;
  }
  const money=value=>Number(value).toLocaleString('en-US',{style:'currency',currency:'USD'});
  const title=r=>[r.customer,r.job_number && 'Job '+r.job_number,r.number && 'Invoice '+r.number,
    r.invoice_reference && r.invoice_reference!==r.number && 'QuickBooks '+r.invoice_reference].filter(Boolean).join(' · ');
  const token=()=>window.MosesOffice613?.scopeToken();
  window.pdsPOReplies=async function({host,invoices,showInvoices,openCase,reload,reserve}){
    const api=window.PDSBillingBoard.api, owner=token();
    const current=()=>host.isConnected && document.body.dataset.platform==='pds' && token()===owner;
    const read=async()=> (await api(path,undefined,'GET')).items;
    const list=el('section',null,'pds-po-inbox');
    list.setAttribute('aria-label','Customer PO replies');
    list.hidden=true;
    host.append(list);
    let busy=false;
    async function refresh(){
      try{
        const items=await read();
        if(!current())return;
        list.hidden=!items.length;list.replaceChildren();
        if(!items.length)return;
        const header=el('header');
        header.append(el('strong','Customer PO replies ('+items.length+')'));
        header.append(button(invoices?'Refresh replies':'View invoice replies',invoices?()=>{if(!busy)refresh();}:showInvoices));
        list.append(header);
        if(!invoices)return;
        for(const r of items){
          const card=el('div',null,'pds-po-reply');
          const text=el('div');
          text.append(el('strong',title(r)||'Check invoice match'),el('small',r.sender||r.subject));
          const note=r.blocked || (r.status==='reupload'?'PO '+r.po_number+' saved · Awaiting portal confirmation':
            r.status==='unmatched'?r.warning:'Invoice PO '+(r.current_po||'not entered')+' → '+(r.po_number||'Check reply'));
          text.append(el('span',note,r.blocked||r.status==='unmatched'?'billing-board-flag':''));
          const buttons=el('div',null,'pds-po-actions');
          buttons.append(button(r.status==='unmatched'?'Check reply':r.status==='reupload'?'View details':'Review PO',
            ()=>{if(!busy&&current())review(r);},r.status==='review'&&!r.blocked));
          if(r.status==='reupload'&&!r.blocked)buttons.append(button('Reupload invoice',()=>openUpload(r),true));
          card.append(text,buttons);list.append(card);
        }
      }catch(e){
        if(current()){
          list.hidden=false;list.replaceChildren(el('small',e.message||'Could not check PO replies.'),button('Retry PO replies',refresh));
        }
      }
    }
    function openUpload(result,tab=null){
      if(!current()||busy){tab?.close();return;}
      busy=true;
      const id=result.reply_id||result.id;
      const row={...result,kind:'invoice',reuploadVersion:result.upload_version};
      const beforeUpload=async doc=>{
        const pending=(await read()).find(r=>r.id===id);
        if(!current()||!pending||pending.blocked||pending.status!=='reupload'||pending.number!==doc.number||
          pending.job_id!==doc.job_id||pending.upload_version!==result.upload_version||pending.po_number!==doc.po_number)
          throw Error('Check the latest invoice and PO reply before reuploading.');
        return true;
      };
      document.dispatchEvent(new CustomEvent('pds-billing-deliver',{detail:{
        row,mode:'upload',reservedTab:tab,beforeUpload,reload:()=>{busy=false;if(current())return reload();}
      }}));
    }
    function review(r){
      const dialog=el('dialog',null,'billing-confirm pds-po-dialog');
      const heading=r.status==='reupload'?'Reviewed customer PO':'Review customer PO';
      dialog.setAttribute('aria-label',heading);
      dialog.append(el('h3',heading),el('strong',title(r)||'No verified invoice match'));
      if(r.address)dialog.append(el('small',r.address));
      const source=el('div',null,'pds-po-source');
      const at=new Date(r.received_at);
      source.append(el('strong',r.subject),el('small',[r.sender,Number.isNaN(+at)?'':at.toLocaleString()].filter(Boolean).join(' · ')),
        el('div',r.evidence||'Open the original email to check the customer’s instructions.'));
      const attachments=el('div',null,'pds-po-actions');
      for(const file of r.files||[])attachments.append(link(file.name,'/pds-moses-center/files/'+encodeURIComponent(file.id)+'?preview=true'));
      attachments.append(button('View in Moses Center',()=>{if(!busy&&current()){dialog.close();openCase(r.id);}}));
      source.append(attachments);dialog.append(source);
      if(r.number && r.current_po!==undefined){
        const compare=el('dl',null,'pds-po-compare');
        const field=(name,value)=>compare.append(el('dt',name),el('dd',value||'Not provided'));
        field('Job PO',r.job_po);field('Invoice PO',r.current_po);
        if(r.invoice_amount)field('Invoice total',money(r.invoice_amount));
        if(r.amount)field('Customer amount',money(r.amount));
        dialog.append(compare,link('View saved invoice PDF','/documents/download/'+encodeURIComponent(r.number)+'.pdf?inline=1'));
      }
      const message=el('p','');message.setAttribute('role','status');
      if(r.warning||r.blocked)dialog.append(el('div',r.blocked||r.warning,'billing-board-flag'));
      const footer=el('footer');
      const cancel=button('Cancel',()=>dialog.close());
      const po=el('input',null,'input'), verified=el('input');
      verified.type='checkbox';
      const ack=el('label');ack.append(verified,' I checked the PO and amount against the original reply.');
      const controls=el('fieldset');
      controls.append(footer);
      if(r.status==='review' && !r.blocked){
        const name=el('label','Revised customer PO');
        po.value=r.po_number||'';po.maxLength=80;po.autocomplete='off';name.append(po);
        const apply=button('Update PO & open upload',()=>save('apply'),true);
        const update=()=>{
          ack.hidden=!r.warning && po.value.trim()===r.po_number;
          apply.disabled=!po.value.trim()||(!ack.hidden&&!verified.checked);
        };
        po.oninput=()=>{verified.checked=false;update();};verified.onchange=update;update();
        controls.prepend(name,ack,el('small','Updates this job and invoice. Charges and invoice number stay the same. Confirm the reupload after the portal accepts the PDF.'));
        if(!r.po_number&&r.current_po){
          name.after(button('Use invoice PO '+r.current_po,()=>{po.value=r.current_po;po.oninput();}));
        }
        footer.append(apply);
      }else if(r.status==='reupload'&&!r.blocked){
        footer.append(button('Reupload invoice',()=>{dialog.close();openUpload(r);},true));
      }
      if(r.status!=='reupload'||r.blocked)footer.append(button('Set aside',()=>save('dismiss')));
      footer.append(cancel);dialog.append(controls,message);
      dialog.oncancel=e=>{if(busy)e.preventDefault();};
      dialog.onclose=()=>dialog.remove();
      list.append(dialog);dialog.showModal();
      async function save(decision){
        if(!current()||busy)return;
        if(decision==='dismiss'&&!confirm(r.status==='reupload'?
          'Set aside this outdated reminder? The saved PO and email stay on file. This will not confirm an upload.':
          'Remove this suggestion from the Draft Board? The original email stays in Moses Center.'))return;
        busy=true;controls.disabled=true;
        const tab=decision==='apply'?reserve():null;
        message.textContent=decision==='apply'?'Checking the saved invoice and PO…':'Saving…';
        try{
          const result=await api(path+'/'+encodeURIComponent(r.id)+'/decision',
            {revision:r.revision,decision,po_number:po.value.trim(),verified:verified.checked});
          if(!current()){tab?.close();return;}
          dialog.close();busy=false;
          if(decision==='apply')openUpload(result,tab);
          else await reload();
        }catch(e){
          tab?.close();busy=false;controls.disabled=false;
          message.replaceChildren(el('span',e.message||'Check the original PO before continuing.'),
            button('Refresh board',()=>{dialog.close();reload();}));
        }
      }
    }
    await refresh();
  };
})();
