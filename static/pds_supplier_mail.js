/* Keep the job, estimate or PO underneath one RFQ editor and its exact send preview. */
window.PdsSupplierMail=(()=>{
  const base='/pds-supplier-quotes';
  const el=(tag,text='',cls='')=>Object.assign(document.createElement(tag),{textContent:text,className:cls});
  const button=(text,onclick,primary=false)=>Object.assign(el('button',text,'btn'+(primary?' btn-orange':'')),{type:'button',onclick});
  function summary(row){
    if(row?.status==='awaiting_supplier')return 'Supplier quote request submitted to '+row.sent_to+'.';
    if(row?.status==='send_uncertain')return 'Unconfirmed submission. Check the email provider before retrying.';
    return 'Supplier quote request saved as draft. Resume in Job Flow → Supplier Pricing.';
  }
  function compose(fetchJSON,initial={},reviewFirst=false){
    return new Promise(resolve=>{
      const original=initial.id?initial:null;
      let saved=original,busy=false,dirty=false,edited=false,finished=false;
      let vendors=[],info={},pending=[];
      const dialog=el('dialog','','pds-rfq');
      dialog.setAttribute('aria-label','＋ Supplier Quote Request');
      const heading=el('h3','Supplier quote request'),head=el('header'),status=el('div','','hint');
      const form=el('form'),review=el('section'),actions=el('footer');
      const close=button('×',cancel);
      close.setAttribute('aria-label','Close without saving');
      status.setAttribute('role','status');head.append(heading,close);
      dialog.append(head,form,review,status,actions);
      const choose=el('select','','input'),to=el('input','','input'),choices=el('div','','rfq-choices');
      const cc=el('small'),toHelp=el('small','Choose a saved address or type one for this request only.');
      const subject=el('input','','input'),job=el('input','','input'),description=el('textarea','','input');
      const field=(title,name,node,value,limit)=>{
        const wrap=el('label',title);node.name=name;wrap.append(node);
        if(value!=null)node.value=value;
        if(limit)node.maxLength=limit;
        form.append(wrap);
      };
      choose.add(new Option('Select saved supplier…',''));choose.required=true;
      field('Supplier / Vendor','supplier_id',choose);
      to.type='email';to.autocomplete='off';to.spellcheck=false;to.placeholder='Recipient email';
      field('To','recipient_email',to,'',254);form.append(toHelp,choices,cc);
      field('Job # (internal, optional)','job_number',job,initial.job_number||'',100);
      field('Email subject','email_subject',subject,initial.email_subject||'PDS Supplier Pricing Request',180);
      field('Description / What we need quoted','description',description,initial.description||'',2500);
      description.required=true;description.rows=5;description.placeholder='Include quantity, dimensions, finish and any questions.';
      if(initial.catalog){
        const quantity=Object.assign(el('input','','input'),{type:'number',min:'1',max:'100000',required:true});
        field('Catalog quantity (internal)','quantity',quantity,initial.quantity||1);
      }
      for(const [name,title] of [['notes','Notes included in email'],['email_message','Additional message']]){
        if(initial[name]||(name==='notes'&&initial.catalog))field(title,name,el('textarea','','input'),initial[name],2000);
      }
      const upload=el('input','','input'),files=el('section');
      upload.type='file';upload.multiple=true;upload.accept='.pdf,.jpg,.jpeg,.png,.webp';upload.dataset.pdsRfqUpload='1';
      const label=el('label','Attach photos, drawings or PDFs');label.append(upload);
      form.append(label,files);
      const requests=row=>(row?.attachments||[]).filter(a=>(a.purpose||'request')==='request');
      const path=()=>base+'/'+encodeURIComponent(saved.id);
      const active=()=>dialog.open&&document.body.dataset.platform==='pds';
      const json=(method,data)=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
      const save=button('Save Draft',()=>persist(false)),check=button('Review & send',()=>persist(true),true);
      function finish(){
        dialog.close();dialog.remove();scope.disconnect();
        resolve(edited?saved:null);
      }
      function cancel(){
        if(busy)return;
        if(!dirty||confirm('Discard unsaved changes to the request?'))finish();
      }
      const scope=new MutationObserver(()=>{if(!active())finish()});
      dialog.oncancel=e=>{e.preventDefault();cancel()};
      function message(text){status.textContent=text;if(text)status.scrollIntoView({block:'nearest'})}
      function lock(val){
        busy=val;form.inert=val;actions.inert=val;close.disabled=val;
        dialog.setAttribute('aria-busy',String(val));
      }
      function drawFiles(host,items){
        host.replaceChildren();
        for(const a of items){
          const link=el('a',a.filename);
          link.href=path()+'/attachments/'+encodeURIComponent(a.id);
          link.target='_blank';link.rel='noopener';host.append(link);
        }
      }
      function edit(){
        heading.textContent='Supplier quote request';close.setAttribute('aria-label',edited?'Close':'Close without saving');
        review.hidden=true;form.hidden=false;review.replaceChildren();
        actions.replaceChildren(save,check);message('');
        drawFiles(files,requests(saved));
        if(pending.length){
          files.append(el('small','Still to upload'),...pending.map(f=>el('span',f.name)));
          files.append(button('Clear pending files',()=>{pending=[];upload.value='';edit()}));
        }
        dialog.scrollTop=0;
      }
      function copies(){
        const same=info.staff_copy&&info.staff_copy.toLowerCase()===to.value.trim().toLowerCase();
        cc.textContent='CC · '+(same?'Already in To':info.staff_copy||'No email on your profile')+'   /   Replies · '+(info.reply_to||'See preview');
      }
      function vendor(first=false){
        const selected=vendors.find(v=>String(v.id)===choose.value);
        const address=selected?.email||'';
        to.value=first&&initial.recipient_email!=null?initial.recipient_email:address;
        choices.replaceChildren();
        if(selected){
          const list=[address,...String(selected.contact_emails||'').split(/[,;\n]/)].map(s=>s.trim()).filter(Boolean);
          for(const email of new Set(list)){
            choices.append(button(email,()=>{to.value=email;dirty=true;copies();to.focus()}));
          }
        }
        copies();
      }
      choose.onchange=()=>{dirty=true;vendor()};to.oninput=copies;
      form.oninput=()=>dirty=true;
      form.onsubmit=e=>{e.preventDefault();persist(true)};
      upload.onchange=()=>{pending=[...upload.files];dirty=true;edit()};
      async function persist(preview){
        if(busy||!active()||finished)return;
        to.required=preview;
        if(!form.reportValidity())return;
        const values=Object.fromEntries(new FormData(form));
        if(!values.recipient_email?.trim()&&preview)return to.focus();
        values.quantity=Number(values.quantity||initial.quantity||1);
        const existing=requests(saved);
        if(existing.length+pending.length>8||pending.some(f=>!f.size||f.size>4*1024*1024)||
          [...existing,...pending].reduce((n,f)=>n+f.size,0)>12*1024*1024){
          return message('Check the attachments. Up to 8 files, 4 MB each and 12 MB total.');
        }
        if(saved)values.expected_update=saved.updated_at||'';
        lock(true);message('Saving request…');
        try{
          const result=await fetchJSON(saved?path()+'/draft':base,json(saved?'PUT':'POST',values));
          saved=result.item;edited=true;dirty=false;
          while(pending.length&&active()){
            const data=new FormData();data.append('file',pending[0]);data.append('purpose','request');
            const response=await fetch(path()+'/attachments',{method:'POST',body:data,credentials:'same-origin'});
            const out=await response.json().catch(()=>({}));
            if(!response.ok||!out.item)throw Error(out.detail||'Attachment could not be saved.');
            saved=out.item;pending.shift();
          }
          upload.value='';
          if(!active())return;
          if(preview)await openPreview();else finish();
        }catch(err){
          if(edited&&pending.length){dirty=true;edit();message('Draft saved. Check pending attachments before sending. '+err.message)}
          else message(err.message||'Check Supplier Pricing before trying again.');
        }finally{lock(false)}
      }
      async function openPreview(){
        const p=await fetchJSON(path()+'/email-preview');
        if(!active())return;
        if(p.status!=='draft'||p.updated_at!==saved.updated_at)throw Error('This request changed. Reopen it from Supplier Pricing.');
        heading.textContent='Review supplier email';review.hidden=false;form.hidden=true;files.replaceChildren();
        const meta=el('section','','rfq-meta'),links=el('section');
        for(const [title,value] of [['To',p.to||'Choose a recipient'],['CC',p.cc.join(', ')||'No additional copy'],['From',p.from],['Reply to',p.reply_to],['Subject',p.subject]]){
          meta.append(el('strong',title),el('span',value));
        }
        drawFiles(links,p.attachments);
        review.replaceChildren(meta,el('p',p.text,'rfq-text'),el('strong','Attachments ('+p.attachments.length+')'),links);
        const send=button('Send email',async()=>{
          if(busy||!active()||finished||send.disabled)return;
          lock(true);message('Submitting supplier request…');
          try{
            const out=await fetchJSON(path()+'/send',json('POST',{approve:true,preview_key:p.preview_key}));
            saved=out.item||{...saved,status:'send_uncertain'};
            edited=true;finished=true;heading.textContent=out.sent?'Request submitted':'Check submission';
            message(summary(saved));
          }catch(err){
            finished=true;heading.textContent='Check submission';
            message('Send not confirmed. Check Supplier Pricing before trying again. '+err.message);
            saved={...saved,status:'send_uncertain'};edited=true;
          }finally{
            actions.replaceChildren(button('Done',finish,true));lock(false);
            close.setAttribute('aria-label','Close');status.scrollIntoView({block:'center'});
          }
        },true);
        send.disabled=!p.send_ready||!p.recipient_verified;
        actions.replaceChildren(button('Edit request',edit),button('Keep draft',finish),send);
        close.setAttribute('aria-label','Close');
        message(p.setup_issues.join(' ')||(!p.to?'Edit the request and choose the recipient.':'Draft saved. Nothing sent yet.'));
        dialog.scrollTop=0;
      }
      document.body.append(dialog);dialog.showModal();scope.observe(document.body,{attributes:true,attributeFilter:['data-platform']});
      edit();lock(true);message('Loading supplier contacts…');
      Promise.all([fetchJSON('/pds-purchase-orders/suppliers'),fetchJSON(base+'/config')]).then(async([directory,config])=>{
        if(!active())return;
        vendors=directory.items.filter(v=>!v.deactivated_at);info=config;
        for(const row of vendors)choose.add(new Option(row.name,row.id));
        const matches=vendors.filter(v=>initial.supplier_id?String(v.id)===String(initial.supplier_id):
          initial.supplierName&&v.name.toLowerCase()===initial.supplierName.toLowerCase());
        if(matches.length===1)choose.value=matches[0].id;
        vendor(true);message('');
        if(reviewFirst&&saved)await openPreview();
      }).catch(err=>message(err.message||'Could not load supplier details.')).finally(()=>lock(false));
    });
  }
  return {compose,summary};
})();
