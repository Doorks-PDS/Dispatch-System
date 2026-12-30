window.PdsCustomerDelivery=function({fetchJSON,scope,listDocuments,canManage,documentTotal,reviewInvoice}){
  let clickedTab=null;
  let cached=null,stamp=0,pending=null,lastScope='',generation=0;
  const base='/crm/document-delivery';
  const clean=value=>String(value||'').trim().toLowerCase();
  const el=(tag,text)=>{const n=document.createElement(tag);if(text)n.textContent=text;return n;};
  const btn=text=>{const b=el('button',text);b.type='button';b.className='btn';return b;};
  const invalidate=()=>{generation++;cached=null;pending=null;stamp=0;};
  async function all(fresh=false){
    const token=scope();if(!token)throw Error('Open the PDS workspace.');
    if(lastScope!==token){invalidate();lastScope=token;}
    if(!fresh&&cached&&Date.now()-stamp<15000)return cached;
    if(pending)return pending;
    const version=generation;
    const call=fetchJSON(base).then(r=>{
      if(scope()!==token||version!==generation)throw Error('Customer settings changed. Reopen the action.');
      cached=r.items;stamp=Date.now();return cached;
    });
    pending=call;
    try{return await call;}finally{if(pending===call)pending=null;}
  }
  async function find(doc,kind,fresh=false){
    if(!scope()||!['estimate','invoice'].includes(kind))return null;
    const rows=await all(fresh);
    const id=String(doc.customer_id||'');
    if(id){
      const row=rows.find(c=>c.id===id);
      if(!row)throw Error('The customer profile could not be found. Check the saved document’s customer before delivery.');
      return row;
    }
    const hits=rows.filter(c=>clean(c.name)===clean(doc.customer));
    if(hits.length>1&&hits.some(c=>c[kind]))throw Error('Multiple customers share that name. Select the specific customer before delivering this document.');
    return hits.length===1?hits[0]:null;
  }
  function invoiceEmail(save,run){
    const b=btn(save?'Save & email':'Email');
    b.title='Review an invoice copy or request an updated PO before sending.';
    b.onclick=async event=>{
      event.stopPropagation();
      if(b.disabled||!b.isConnected||!canManage())return;
      b.disabled=true;
      try{await run();}
      catch(error){alert(error.message);}
      finally{b.disabled=false;}
    };
    return b;
  }
  function bind(button,getDoc,getKind,save=false,saveReview){
    const token=scope(),original=button.textContent;if(!token)return ()=>{};
    if(!save)button.addEventListener('click',()=>{
      if(button.dataset.delivery==='upload'&&button.dataset.portal==='yes'){
        const tab=reserve();clickedTab=tab;queueMicrotask(()=>{if(clickedTab===tab){clickedTab=null;tab?.close();}});
      }
    },true);
    let serial=0,extra;
    async function refresh(){
      const seq=++serial,doc=getDoc(),kind=getKind();
      extra?.remove();extra=null;
      // The original control may become Upload. Never expose it temporarily
      // as Email while checking the delivery preference for a saved invoice.
      if(!save && kind==='invoice'){
        button.inert=true;
        button.textContent='Checking delivery…';
      }
      try{
        const customer=await find(doc,kind);
        if(seq!==serial||scope()!==token)return;
        if(kind==='invoice' && customer?.invoice && canManage() && reviewInvoice && (!save||saveReview)){
          extra=invoiceEmail(save,()=>{
            if(button.disabled||seq!==serial||scope()!==token||getKind()!==kind)return;
            if(save)return saveReview('invoice-copy');
            return reviewInvoice(doc,{invoiceCopy:true});
          });
          if(button.parentElement)button.parentElement.style.flexWrap='wrap';
          button.after(extra);
        }
        button.textContent=customer?.[kind]?(save?'Save & Upload':'Upload'):original;
        button.dataset.delivery=customer?.[kind]?'upload':'email';button.dataset.portal=customer?.url?'yes':'no';
      }catch(e){if(seq===serial){button.textContent=save?'Save & deliver':'Deliver';button.dataset.delivery='unknown';button.title=e.message;}}
      finally{if(!save && seq===serial && scope()===token)button.inert=false;}
    }
    refresh();return refresh;
  }
  async function patch(id,fields,first=false){
    const token=scope(),row=await fetchJSON(base+'/'+encodeURIComponent(id)+(first?'?first_url=true':''),{
      method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(fields)});
    invalidate();if(!token||token!==scope())throw Error('Workspace changed.');return row;
  }
  async function profile(host,customer){
    const fieldset=el('fieldset'),legend=el('legend','Document delivery'),status=el('small');status.setAttribute('role','status');
    fieldset.className='pds-delivery-preferences';fieldset.append(legend);host.append(fieldset);
    try{
      const c=await find({customer_id:customer.id},'estimate',true);if(!c)throw Error('Customer unavailable.');
      for(const kind of ['estimate','invoice']){
        const label=el('label'),input=el('input');input.type='checkbox';input.setAttribute('role','switch');input.checked=c[kind];
        label.append(input,document.createTextNode(' Upload '+kind+'s'));fieldset.append(label);
        input.onchange=async()=>{fieldset.disabled=true;try{await patch(c.id,{[kind]:input.checked});status.textContent='Saved.';}
          catch(e){input.checked=!input.checked;status.textContent=e.message;}finally{fieldset.disabled=false;}};
      }
      const label=el('label','Upload portal URL'),url=el('input');url.type='url';url.placeholder='https://';url.value=c.url;url.className='input';
      const save=btn('Save portal URL');label.append(url);fieldset.append(label,save,status);
      save.onclick=async()=>{if(!url.reportValidity())return;fieldset.disabled=true;try{await patch(c.id,{url:url.value.trim()});status.textContent='Saved.';}
        catch(e){status.textContent=e.message;}finally{fieldset.disabled=false;}};
    }catch(e){fieldset.append(status);status.textContent=e.message;}
  }
  function reserve(){
    const tab=window.open('about:blank','_blank');
    if(tab){tab.opener=null;tab.document.title='Customer upload portal';tab.document.body.textContent='Preparing your saved document. The customer portal will open here.';}
    return tab;
  }
  async function handoff(doc,kind,c,tab,after,reuploadVersion){
    const token=scope(),number=String(doc.number||doc[kind+'_number']||'');
    if(!doc.filename){
      const hits=(await listDocuments({type:kind})).filter(r=>r.number===number&&(!doc.job_id||doc.job_id===r.job_id)&&clean(doc.customer)===clean(r.customer));
      if(hits.length!==1||!hits[0].filename)throw Error('Open the saved PDF from the document library before uploading.');
      doc=hits[0];
    }
    if(!token||token!==scope())throw Error('Workspace changed.');
    const endpoint='/moses-action-center/pds/billing-board/'+kind+'/documents/'+encodeURIComponent(number)+'/upload-status';
    const reviewed=reuploadVersion?await fetchJSON(endpoint):null;
    if(reuploadVersion && (scope()!==token || reviewed.version!==reuploadVersion || reviewed.uploaded))
      throw Error('The PO review or upload changed. Reopen the invoice on the Draft Board.');
    const download='/documents/download/'+encodeURIComponent(doc.filename)+(reuploadVersion?'?revision='+reuploadVersion:'');
    const dialog=el('dialog'),heading=el('h2',kind==='estimate'?'Estimate ready to upload':'Invoice ready to upload');
    dialog.className='pds-upload-handoff';dialog.setAttribute('aria-label',heading.textContent);
    const copy=el('dl');
    const amount=doc.total??(doc.items?.length ? documentTotal?.(doc.items,doc.tax_rate) : null);
    const price=amount==null||!Number.isFinite(Number(amount))?'':Number(amount).toLocaleString('en-US',{style:'currency',currency:'USD'});
    for(const [name,value] of [['Customer',doc.customer||c.name],['Document number',number],['Job number',doc.job_number],['PO number',doc.po_number],['Service address',doc.service_address||doc.address],['Date',doc.date],['Amount',price],['Scope',doc.work]]){
      if(value!==undefined&&value!==null&&value!=='')copy.append(el('dt',name),el('dd',String(value)));
    }
    const file=el('a','Download PDF');file.className='btn';file.href=download;file.download=doc.filename;
    const preview=el('a','View PDF');preview.className='btn';preview.href=download+(reuploadVersion?'&':'?')+'inline=1';preview.target='_blank';preview.rel='noopener noreferrer';
    const pdf=el('iframe');pdf.title='Saved '+kind+' PDF';pdf.src=preview.href;
    const details=el('details');details.append(el('summary','Preview saved PDF'));details.ontoggle=()=>{if(details.open&&!pdf.isConnected)details.append(pdf);};
    const status=el('p');status.setAttribute('role','status');
    const close=btn('Done');close.onclick=()=>dialog.close();
    dialog.append(heading,file,preview,copy,details,status);
    let reviewing=false;
    if(canManage()){
      if(kind==='invoice' && reviewInvoice){
        dialog.append(invoiceEmail(false,()=>{
          if(scope()!==token||reviewing)return;
          reviewing=true;
          dialog.close();
          return reviewInvoice(doc,{invoiceCopy:true,afterClose:after});
        }));
      }
      const label=reuploadVersion?'Mark reuploaded':'Mark already uploaded';
      const mark=btn(label);mark.disabled=true;dialog.append(mark);
      (reviewed?Promise.resolve(reviewed):fetchJSON(endpoint)).then(receipt=>{
        if(!dialog.isConnected || token!==scope())return;
        mark.disabled=receipt.uploaded;mark.textContent=receipt.uploaded?'Marked uploaded':label;
        mark.onclick=async()=>{
          if(token!==scope() || !confirm('Confirm '+number+' was uploaded to the customer portal?'))return;
          mark.disabled=true;
          try{await fetchJSON(endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:receipt.version,uploaded:true})});
            mark.textContent='Marked uploaded';document.dispatchEvent(new Event('pds-job-work-changed'));
          }catch(error){status.textContent=error.message;mark.disabled=false;}
        };
      }).catch(()=>{mark.remove();});
    }
    function portal(url){
      const link=el('a','Open upload portal');link.className='btn';link.href=url;link.target='_blank';link.rel='noopener noreferrer';dialog.insertBefore(link,close);
      if(tab&&!tab.closed){tab.location.replace(url);tab=null;}else link.click();
      status.textContent='The PDF is saved. Complete the upload in the customer portal. If a new tab did not open, use Open upload portal.';
    }
    if(!c.url&&!canManage()){
      tab?.close();tab=null;
      status.textContent='Your PDF is ready. Ask Office or Office Admin to set up this customer’s portal address.';
    }else if(!c.url){
      tab?.close();tab=null;
      const form=el('form'),label=el('label','Customer portal or sign-in URL'),url=el('input'),go=el('button','Save URL & open portal');
      if(!c.id)go.textContent='Open portal for this document';
      url.required=true;url.type='url';url.className='input';url.placeholder='https://';go.className='btn btn-orange';label.append(url);form.append(label,go);dialog.append(form);
      form.onsubmit=async e=>{e.preventDefault();tab=reserve();go.disabled=true;
        try{const target=new URL(url.value.trim());if(target.protocol!=='https:'||target.username||target.password)throw Error('Enter an HTTPS portal URL without credentials.');const updated=c.id?await patch(c.id,{url:target.href},true):{url:target.href};if(!dialog.open||token!==scope()){tab?.close();return;}form.remove();portal(updated.url);}
        catch(err){tab?.close();tab=null;status.textContent=err.message;}finally{go.disabled=false;}};
      status.textContent=!c.id?'Enter the portal address for this upload. Link a customer profile to remember it.':'Enter this customer’s portal address once. It will be available for their next upload.';
    }
    dialog.append(close);document.body.append(dialog);dialog.showModal();file.click();
    dialog.onclose=()=>{dialog.remove();if(!reviewing)after?.();};
    if(c.url)portal(c.url);
  }
  function takeTab(){const tab=clickedTab;clickedTab=null;return tab;}
  return {bind,find,profile,reserve,handoff,takeTab};
};
