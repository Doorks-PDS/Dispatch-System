/* SDC mail and its accounting records share the same review drawer. */
window.SdcAtlasInbox = function ({fetchJSON, reviewDocument, openBills, openExpenses, openAccounting, openKnowledge, openOrder, openPo, openStatement}) {
  const api = '/sdc/accounting/inbox';
  const kinds = ['Supplier bill','Expense receipt','Statement','Inquiry'];
  const adQueue='Meta receipts';
  const queueKinds = [...kinds,adQueue,'Payment notice','PO updates','Draft replies'];
  function mailPreview(value) {
    // Keep the unabridged source separate from this reading view.
    const parts=[];
    for(const raw of String(value||'').split(/\r?\n/)){
      const line=raw.replace(/\[(?:image:|cid:)[^\]]*\]/ig,'').trim();
      if(/^(?:unsubscribe\b|manage (?:your )?email preferences\b)/i.test(line) && parts.length)break;
      if(/^(?:_{5,}|-{3,}\s*(?:forwarded|original) message|(?:from|to|sent|cc|subject):\s|Get Outlook for (?:iOS|Android)|https?:\/\/\S{90})/i.test(line))continue;
      if(line || parts.at(-1))parts.push(line);
    }
    const text=parts.join('\n').trim();
    return text.length>700 ? text.slice(0,699).trimEnd()+'…' : text;
  }
  const active = () => document.body.dataset.platform === 'sdc';
  const el = (tag, value='', cls='') => {
    const node = document.createElement(tag);
    node.className=cls; node.textContent=value;
    return node;
  };
  function button(label, click, primary=false) {
    const b=el('button',label,primary?'btn btn-orange':'btn');
    b.type='button'; b.onclick=click; return b;
  }
  const stack=[];
  function closeAll(){for(const d of [...stack].reverse())d.close();}
  new MutationObserver(closeAll).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  function sheet(title){
    const d=el('dialog','','assistant-center-sheet atlas-mail-sheet');d.setAttribute('aria-label',title);
    const head=el('header'),body=el('div','','assistant-center-body'),status=el('p','','hint');
    status.setAttribute('role','status');head.append(el('h2',title),button('Close',()=>d.close()));
    d.append(head,body,status);document.body.append(d);stack.push(d);
    d.addEventListener('close',()=>{const i=stack.indexOf(d);if(i>=0)stack.splice(i,1);d.remove();},{once:true});
    d.showModal();return {d,body,status};
  }
  async function detail(id,refresh=()=>{},options={}){
    if(!active())return;
    const {d,body,status}=sheet('Atlas ticket');
    let ticketChanged=false,replyChanged=false;
    const mayLeave=()=>!(ticketChanged||replyChanged)||confirm('Discard your unsaved changes to this ticket or reply?');
    d.querySelector('header button').onclick=()=>{if(mayLeave())d.close();};
    d.oncancel=event=>{if(!mayLeave())event.preventDefault();};
    async function load(row){
      if(!d.open || !active())return;
      ticketChanged=replyChanged=false;
      body.oninput=null;
      body.replaceChildren(el('h3',row.subject),el('small',[row.original_sender || row.sender,row.state].filter(Boolean).join(' · ')));
      if(row.original_sender && row.sender!==row.original_sender)body.append(el('small','Forwarded by '+row.sender));
      const filing=el('div','','atlas-mail-actions');
      async function move(folder){
        if(!mayLeave())return;
        if(folder==='Trash' && !confirm('Move this email to Trash? You can restore it later.'))return;
        filing.inert=true;
        try{
          await fetchJSON(api+'/'+encodeURIComponent(id)+'/filing',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({version:row.version,folder})});
          await refresh();d.close();
        }catch(error){status.textContent=error.message;filing.inert=false;}
      }
      if(['Reviewed','Trash'].includes(row.inbox_folder))filing.append(button('Return to inbox',()=>move('Inbox')));
      else filing.append(button('Move to Reviewed',()=>move('Reviewed')));
      if(row.inbox_folder!=='Trash')filing.append(button('Move to Trash',()=>move('Trash')));
      body.append(filing);
      if(row.customer_order && openOrder){
        body.append(button('Open order '+row.customer_order.number,()=>{
          if(!mayLeave())return;
          closeAll();openOrder(row.customer_order.id);
        }));
      }
      const finance=row.fields.auto_filing;
      const facts=el('section','','atlas-finance-summary');
      if(row.kind!=='Inquiry'){
        const info=[['Merchant',row.fields.vendor],['Amount',row.fields.amount?'$'+row.fields.amount:''],['Transaction date',row.fields.date],['Paid with',row.fields.payment_method||(row.kind==='Expense receipt'?'Not identified':'')]];
        for(const [label,value] of info){if(value){const part=el('div');part.append(el('small',label),el('strong',value));facts.append(part)}}
        body.append(facts);
      }
      if(finance)body.append(el('p',(finance.created?'Automatically filed in ':'Matched an existing record in ')+finance.collection+'.','atlas-filed'));
      if(row.fields.related_ticket)body.append(button('Review earlier receipt',()=>detail(row.fields.related_ticket,refresh)));
      if(row.fields.purchase_notice){
        const f=row.fields;
        body.append(el('strong',[f.purchase_stage||f.purchase_notice,f.vendor,f.po_number].filter(Boolean).join(' · ')));
        const trace=[f.vendor_order_number&&'Order '+f.vendor_order_number,f.tracking_number&&'Tracking '+f.tracking_number].filter(Boolean);
        if(trace.length)body.append(el('small',trace.join(' · ')));
      }
      if(row.purchase_order){
        if(row.fields.purchase_notice)body.append(el('p','Linked as PO evidence. Confirm any delivery in Receiving.','atlas-filed'));
        body.append(button('Open '+row.purchase_order.number,()=>{if(mayLeave()){closeAll();openPo(row.purchase_order.id);}}));
      }
      if(row.fields.auto_reason)body.append(el('p',row.fields.auto_reason,'atlas-mail-warning'));
      for(const line of row.warnings)body.append(el('p',line,'atlas-mail-warning'));
      // Only the server can identify a verified, eligible forwarder. Never infer one from the email text.
      const trusted=Boolean(row.trusted_forwarder);
      const sender=trusted?row.trusted_forwarder:row.trust_forwarder;
      if(typeof sender==='string'&&sender){
        const section=el('section','',trusted?'atlas-filed':'atlas-mail-comparison');
        const who=el('strong',sender);
        who.dir='ltr';
        const scope='Atlas can automatically file verified Meta ad receipts forwarded by this address, including eligible receipts already in Atlas Center. This never authorizes payments or grants mailbox access.';
        const stop='Atlas will stop automatically filing forwards under this permission. Existing accounting records will stay in place.';
        const change=button(trusted?'Stop trusting this forwarder':'Trust this forwarder',async()=>{
          if(!active()||!d.open||body.inert||!change.isConnected)return;
          if(ticketChanged||replyChanged){status.textContent='Save your edits before changing forwarder permissions.';return;}
          if(!confirm((trusted?'Stop trusting ':'Trust ')+sender+'?\n\n'+(trusted?stop:scope)))return;
          body.inert=true;
          status.textContent=trusted?'Removing permission…':'Checking eligible forwards…';
          try{
            const path=api+'/'+encodeURIComponent(id)+(trusted?'/untrust-forwarder':'/trust-forwarder');
            const updated=await fetchJSON(path,{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({version:row.version,sender})});
            if(!active())return;
            if(d.open&&change.isConnected){
              await load(updated);
              status.textContent=trusted?'Forwarder permission removed. Existing records are unchanged.':
                'Forwarder trusted.'+(updated.state==='Review'?' This email still needs review.':'');
            }
            await refresh();
          }catch(error){
            if(d.open&&active())status.textContent=error.message+' Reopen the ticket to check the current permission.';
          }finally{body.inert=false;}
        });
        section.append(el('small',trusted?'Trusted forwarder · ':'Forwarding address · '),who,el('p',scope),change);
        body.append(section);
      }
      const preview=mailPreview(row.body);
      if(preview)body.append(el('p',preview,'atlas-mail-preview'));
      if(row.fields.purchase_notice&&row.kind==='Inquiry'&&row.inbox_folder!=='Trash'){
        const picker=el('details','','atlas-po-picker'),find=el('input'),choices=el('div'),hint=el('small');
        picker.open=!row.purchase_order;
        find.type='search';find.placeholder='Search supplier, project, item or PO';find.setAttribute('aria-label',find.placeholder);
        hint.setAttribute('role','status');
        picker.append(el('summary',row.purchase_order?'Change linked PO':'Compare purchase orders'),find,hint,choices);
        body.append(picker);
        const url=api+'/'+encodeURIComponent(id)+'/purchases';
        let timer,sequence=0;
        async function link(item){
          if(!active()||!d.open||!picker.isConnected)return;
          if(ticketChanged||replyChanged){hint.textContent='Save your edits before linking a PO.';return;}
          picker.inert=true;
          try{
            const updated=await fetchJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({version:row.version,order_id:item.id,stamp:item.stamp})});
            if(!active()||!d.open||!picker.isConnected)return;
            await load(updated);
            body.scrollTop=0;
            status.textContent='Linked to '+item.number+'.';
            await refresh();
          }catch(error){picker.inert=false;hint.textContent=status.textContent=error.message;}
        }
        async function search(){
          if(!active()||!d.open||!picker.isConnected)return;
          const request=++sequence;
          hint.textContent='Checking orders…';
          try{
            const results=await fetchJSON(url+'?q='+encodeURIComponent(find.value));
            if(!active()||!d.open||!picker.isConnected||sequence!==request)return;
            choices.replaceChildren();
            hint.textContent=results.total?(results.total>results.items.length?'Showing '+results.items.length+' of '+results.total:''):'No matching orders.';
            for(const item of results.items){
              const card=el('article');
              card.append(el('strong',[item.number,item.vendor].join(' · ')));
              for(const line of [[item.project,item.order,item.site],[item.description],[item.status,item.date,item.tracking]]){
                const label=line.filter(Boolean).join(' · ');
                if(label)card.append(el('small',label));
              }
              if(row.purchase_order?.id===item.id)card.append(el('small','Currently linked'));
              else card.append(button('Link '+item.number,()=>link(item)));
              choices.append(card);
            }
          }catch(error){if(sequence===request)hint.textContent=error.message;}
        }
        find.oninput=()=>{++sequence;clearTimeout(timer);choices.replaceChildren();timer=setTimeout(search,180);};
        picker.ontoggle=()=>{if(picker.open)search();};
      }
      body.oninput=event=>{if(event.target.closest('.atlas-finance-editor,.atlas-mail-comparison'))ticketChanged=true;};
      const source=el('details');source.append(el('summary','Original email and attachments'),el('pre',row.body));
      const canReadStatement=name=>/\.(?:pdf|xlsx|ods|tsv|csv|txt|docx|odt)$/i.test(name);
      if(row.kind==='Statement'){
        const hasStatement=row.attachments.some(a=>canReadStatement(a.name));
        const actions=el('div','','atlas-mail-actions');
        if(row.statement_portal?.url && !hasStatement){
          const link=el('a','Open '+row.statement_portal.name,'btn btn-orange');
          link.href=row.statement_portal.url;link.target='_blank';link.rel='noopener noreferrer';actions.append(link);
        }
        if(!hasStatement)actions.append(button('Upload downloaded statement',()=>{if(mayLeave()){closeAll();openStatement();}}));
        if(!row.attachments.length)body.append(el('p','This is a statement notice. Download the statement to review its transactions.'));
        body.append(actions);
      }
      for(const a of row.attachments){
        const link=el('a',a.name,'btn');link.href=api+'/'+id+'/files/'+a.idx;link.download=a.name;source.append(link);
        if(row.kind==='Statement' && canReadStatement(a.name)){
          const review=button('Review charges in '+a.name,async()=>{
            review.disabled=true;
            try{
              const original=await fetch(link.href,{credentials:'same-origin'});
              if(!original.ok)throw Error('Could not load the original statement.');
              const form=new FormData();form.append('document_type','statement');form.append('library_scope','accounting');
              form.append('vendor',row.fields.vendor||'');form.append('file',await original.blob(),a.name);
              const saved=await fetchJSON('/document-vault/sdc',{method:'POST',body:form});
              if(d.open&&active())await statementReview(saved.item.id);
            }catch(error){status.textContent=error.message;}finally{review.disabled=false;}
          });body.append(review);
        }
        if(row.state==='Review' && kinds.slice(0,2).includes(row.kind) && /\.(?:pdf|png|jpg|jpeg|webp)$/i.test(a.name)){
          const read=button('Read '+a.name+' with Atlas',async()=>{
            read.disabled=true;status.textContent='Reading the original…';
            try{
              const resp=await fetch(link.href,{credentials:'same-origin'});if(!resp.ok)throw new Error('Original unavailable');
              const data=new FormData();data.append('document_type',type.value==='Supplier bill'?'vendor_bill':'receipt');
              data.append('file',await resp.blob(),a.name);
              const result=await fetchJSON('/document-vault/sdc/preview-file',{method:'POST',body:data});
              if(!d.open||!active()||!read.isConnected)return;
              const v=result.fields||{};
              for(const [key,value] of Object.entries({vendor:v.vendor,reference:v.document_number,date:v.document_date,
                due_date:v.due_date,po_number:v.po_number,amount:v.currency&&v.currency!=='USD'?'':v.amount,notes:v.notes})){
                if(value&&!form[key].value){form[key].value=value;ticketChanged=true;}
              }
              status.textContent=v.currency&&v.currency!=='USD'?'This document uses '+v.currency+'. Review the currency before filing.':'Review the suggested fields, then save your draft.';
            }catch(error){if(d.open)status.textContent=error.message;}finally{read.disabled=false;}
          });source.append(read);
        }
      }
      if(row.kind==='Payment notice'){
        body.append(el('p','This confirms a card payment. No new expense or bill was created.','atlas-filed'),source);
        return;
      }
      const fields=el('div','','atlas-mail-fields'),controls=el('div','','atlas-mail-actions');
      const form={};let kind=row.kind;
      function input(key,label,type='text'){
        const wrap=el('label',label),entry=el(key==='notes'?'textarea':'input');if(key!=='notes')entry.type=type;
        entry.value=row.fields[key]||'';entry.readOnly=row.state!=='Review';wrap.append(entry);fields.append(wrap);form[key]=entry;
      }
      const wrap=el('label','Message type'),type=el('select');wrap.append(type);fields.append(wrap);
      kinds.forEach(k=>type.add(new Option(k,k)));type.value=kind;type.disabled=row.state!=='Review';
      input('vendor','Vendor or sender');input('reference','Invoice or receipt number');input('amount','Amount');
      input('date','Document date','date');input('due_date','Due date','date');input('po_number','Purchase order');input('category','Expense category');input('payment_method','Payment method / card ending');input('notes','Review notes');
      const paidLabel=el('label','','atlas-mail-paid'),paid=el('input');paid.type='checkbox';
      paidLabel.append(paid,document.createTextNode('I verified this expense was paid.'));
      const file=button('',()=>save(kind==='Supplier bill'||kind==='Expense receipt'?'file':'complete'),true);
      function types(){
        kind=type.value;
        for(const key of ['amount','reference','date'])form[key].parentElement.hidden=!kinds.slice(0,2).includes(kind);
        form.payment_method.parentElement.hidden=kind!=='Expense receipt';form.category.parentElement.hidden=kind!=='Expense receipt';form.due_date.parentElement.hidden=kind!=='Supplier bill';
        form.po_number.parentElement.hidden=kind!=='Supplier bill';paidLabel.hidden=kind!=='Expense receipt'||row.state!=='Review';
        file.textContent=kind==='Expense receipt'?'File paid expense':kind==='Supplier bill'?'File open supplier bill':'Mark reviewed';
      }
      const comparisons=el('div','','atlas-mail-comparison'),distinct=el('input');distinct.type='checkbox';
      const matches=row.expense_matches||[];
      if(matches.length){
        comparisons.append(el('strong',matches.some(m=>m.exact)?'Receipt already in Expenses':'Possible existing expense'));
        for(const m of matches){
          comparisons.append(el('p',[m.vendor,m.date,'$'+m.amount,m.reference,m.category].filter(Boolean).join(' · ')),
            button('Use this existing expense',()=>save('link_existing',m.id)));
        }
        if(matches.every(m=>!m.exact)){
          const label=el('label');label.append(distinct,document.createTextNode(' I verified this is a separate charge.'));comparisons.append(label);
        }
      }
      if(row.state==='Supporting copy'){
        comparisons.append(button('Open the paid receipt',()=>{d.close();detail(row.record_id,refresh);}));
      }
      if(row.state==='Linked expense')comparisons.append(el('p','Linked to the existing SDC expense.'),button('Open linked expense',()=>{closeAll();openExpenses(row.record_id);}));
      async function save(action,existing_id=''){
        if(replyChanged&&!confirm('Discard unsaved reply edits and save the ticket?'))return;
        if(body.inert)return;
        body.inert=true;
        for(const b of controls.querySelectorAll('button'))b.disabled=true;
        status.textContent='Saving…';
        try{
          const values=Object.fromEntries(Object.entries(form).map(([k,v])=>[k,v.value]));
          const result=await fetchJSON(api+'/'+id,{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({...values,action,kind,version:row.version,paid:paid.checked,existing_id,separate_expense:distinct.checked})});
          if(!d.open||!active())return;
          await load(result.state==='Review'?await fetchJSON(api+'/'+id):result);status.textContent=result.state==='Filed'?'Filed in SDC Accounting.':result.state==='Linked expense'?'Linked to the existing expense.':result.state==='Reviewed'?'Review complete.':'Draft saved.';
          await refresh();
        }catch(error){status.textContent=error.message;for(const b of controls.querySelectorAll('button'))b.disabled=false;}
        finally{body.inert=false;}
      }
      type.onchange=types;types();
      if(row.state==='Review')controls.append(button('Save draft',()=>save('save')),file);
      if(finance){
        if(finance.collection==='statements')controls.append(button('Review statement charges',()=>statementReview(finance.record),true));
        if(finance.collection==='receivables')controls.append(button('Open Accounting Hub',()=>{closeAll();openAccounting();}));
        if(finance.collection==='payments')controls.append(button('Open Accounting Hub',()=>{closeAll();openAccounting();}));
        const undo=button(finance.created?'Revoke filing':'Remove ticket link',async()=>{
          if(!mayLeave()||!confirm(finance.created?'Return this filing to review and remove its unmodified accounting entry?':'Remove the link and return this ticket to review?'))return;
          undo.disabled=true;
          try{await fetchJSON(api+'/'+id+'/retract',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:row.version})});await load(await fetchJSON(api+'/'+id));await refresh();}
          catch(e){status.textContent=e.message;undo.disabled=false}
        });controls.append(undo);
      }
      if(row.state==='Filed'&&(!finance||['expenses','bills'].includes(finance.collection)))controls.append(button(row.kind==='Supplier bill'?'Open supplier bills':'Open expenses',()=>{if(!mayLeave())return;closeAll();if(row.kind==='Supplier bill')openBills();else openExpenses(row.record_id);},true));
      const editor=el('details','','atlas-finance-editor');editor.open=row.state==='Review'&&row.kind!=='Inquiry';
      editor.append(el('summary',row.state==='Review'?'Edit ticket details':'Filed details'),fields,paidLabel);
      if(row.meta_check){
        body.append(el('p','Possible Meta receipt · '+row.meta_check,'atlas-mail-warning'));
        source.open=true;
        body.append(source);
        if(row.kind==='Inquiry'){
          const review=button('Review as expense',()=>{
            type.value='Expense receipt';types();editor.open=true;ticketChanged=true;
            form.vendor.focus();
          });
          body.append(review);
        }
      }
      body.append(comparisons,editor,controls);
      if(!row.meta_check)body.append(source);
      const reply=el('details','','atlas-reply-review'),saved=row.reply||{};reply.append(el('summary',saved.status?'Reply · '+saved.status:'Reply by email'));
      const locked=['Accepted','Sending','Check delivery'].includes(saved.status);
      if(saved.status==='Accepted')reply.append(CenterReview.delivery(fetchJSON,'sdc',id));
      if(['Sending','Check delivery'].includes(saved.status)){
        body.insertBefore(el('p',saved.status==='Sending'?'Sending in progress. Refresh to check delivery.':'Delivery unconfirmed. Verify the reply in Resend before contacting the customer again.','atlas-mail-warning'),filing);
      }
      const rf=el('div','','atlas-mail-fields'),entries={};
      reply.append(el('p','From '+(row.sender_address||'Awaiting configuration')+' · Replies return to '+(row.reply_address||'Atlas')),rf);
      for(const [key,label,value] of [['to','To',saved.to||row.reply_recipient],['subject','Subject',saved.subject||'Re: '+row.subject.replace(/^(?:(?:re|fw|fwd):\s*)+/i,'')],['body','Reply',saved.body||'']]){
        const wrap=el('label',label),entry=el(key==='body'?'textarea':'input');entry.value=value;entry.readOnly=locked;wrap.append(entry);rf.append(wrap);entries[key]=entry;
      }
      if(!locked){
        const actions=el('div','','atlas-mail-actions');
        const saveReply=button('Save reply draft',()=>replyAction('save')),send=button('Approve and send',()=>replyAction('send'),true);
        const reviewLine=el('div','','atlas-filed');
        reviewLine.setAttribute('aria-live','polite');
        const original=row.reply_recipient||'';
        const restore=button('Use original recipient',()=>{
          entries.to.value=original;
          entries.to.dispatchEvent(new Event('input',{bubbles:true}));
          entries.to.focus();
        });
        const matches=()=>saved.status==='Draft'&&Object.entries(entries).every(([k,v])=>v.value===saved[k]);
        const dirty=()=>{
          const changed=original && entries.to.value.trim().toLowerCase()!==original.toLowerCase();
          restore.hidden=!changed;
          send.disabled=!matches();
          send.classList.toggle('btn-orange',!send.disabled);
          saveReply.classList.toggle('btn-orange',send.disabled);
          reviewLine.className=changed?'atlas-mail-warning':send.disabled?'hint':'atlas-filed';
          reviewLine.replaceChildren();
          if(changed)reviewLine.append(el('div','Recipient changed. The original was '+original+'.'));
          if(!send.disabled){
            reviewLine.append(el('strong','Ready for '+saved.to),el('div','Subject · '+saved.subject));
          }else{
            const missing=Object.values(entries).find(field=>!field.value.trim());
            reviewLine.append(missing?'Enter the recipient, subject and reply.':'Save the reply to review it before sending.');
          }
        };
        for(const e of Object.values(entries))e.oninput=dirty;
        dirty();actions.append(restore,saveReply,send);reply.append(reviewLine,actions);
        async function replyAction(action){
          if(body.inert||!d.open||!active()||!reply.isConnected)return;
          if(action==='send'&&!matches()){dirty();return;}
          if(ticketChanged&&!confirm('Discard unsaved ticket details and continue with this reply?'))return;
          body.inert=true;
          saveReply.disabled=send.disabled=true;
          const submitted=Object.fromEntries(Object.entries(entries).map(([k,v])=>[k,v.value]));
          async function showResult(data){
            if(!d.open||!active()||!reply.isConnected)return;
            await load({...data,customer_order:row.customer_order,purchase_order:row.purchase_order});
            if(d.open&&active()){
              body.lastElementChild.open=true;
              status.textContent=data.reply?.status==='Accepted'?'Resend accepted the reply.':'Reply saved. Review the recipient and wording before sending.';
              body.lastElementChild.scrollIntoView({block:'nearest'});
            }
            await refresh();
          }
          try{
            const data=await fetchJSON(api+'/'+id+'/reply',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({version:row.version,action,...submitted})});
            await showResult(data);
          }catch(error){
            if(!d.open||!active()||!reply.isConnected)return;
            if(action!=='send'){
              // A lost save response can leave the UI one revision behind. Recover only our exact draft.
              const latest=await fetchJSON(api+'/'+encodeURIComponent(id)).catch(()=>null);
              if(!d.open||!active()||!reply.isConnected)return;
              if(latest?.version===row.version+1&&latest.reply?.status==='Draft'&&
                  Object.entries(submitted).every(([k,v])=>v.trim()===latest.reply[k])){
                await showResult(latest);return;
              }
              status.textContent=error.message;saveReply.disabled=false;dirty();return;
            }
            // The provider may have accepted a message even if the response was lost.
            // Re-read the server status before enabling any further submission.
            for(const field of Object.values(entries))field.readOnly=true;
            const check=async()=>{
              const latest=await fetchJSON(api+'/'+encodeURIComponent(id));
              if(!d.open||!active())return;
              await load(latest);body.lastElementChild.open=true;
              status.textContent=latest.reply?.status==='Accepted'?'Resend accepted the reply.':error.message;
              await refresh();
            };
            try{await check();}catch(failed){CenterReview.retry(status,failed,check,'Check delivery before retrying.');}
          }finally{body.inert=false;}
        }
      }
      body.append(reply);if(locked&&options.review_reply)reply.open=true;
      if (!locked) {
        const review = button(saved.body?'Review saved reply':'Review suggested reply', prepare, true);
        body.insertBefore(review,editor);
        const evidence=el('p','','hint');
        reply.insertBefore(evidence,rf);
        async function prepare(){
          reply.open=true;
          if(saved.body || entries.body.value){entries.body.focus();return;}
          const initial=entries.body.value;
          review.disabled=true;evidence.textContent='Checking the original and related records…';
          try{
            const data=await fetchJSON(api+'/'+id+'/reply-preview'+(options.omit_tracking?'?omit_tracking=true':''));
            if(!d.open || !review.isConnected || !active())return;
            if(entries.body.value===initial){
              entries.body.value=data.body;
              entries.body.oninput?.();
            }
            evidence.textContent=data.evidence;
            if(data.order_id && openOrder && !row.customer_order){
              evidence.append(' ',button('Open related order',()=>{if(mayLeave()){closeAll();openOrder(data.order_id);}}));
            }
            entries.body.focus();
          }catch(error){if(d.open){evidence.textContent='';status.textContent=error.message;}}finally{review.disabled=false;}
        }
        const initialValues=Object.values(entries).map(field=>field.value);
        reply.addEventListener('input',()=>{
          replyChanged=Object.values(entries).some((field,i)=>field.value!==initialValues[i]);
        });
        window.OfficePreferences?.correction(review,'sdc',row,fetchJSON,text=>{
          if(entries.body.value && entries.body.value!==text && !confirm('Use the confirmation in place of the current draft?'))return;
          reply.open=true;entries.body.value=text;entries.body.dispatchEvent(new Event('input',{bubbles:true}));
          evidence.textContent='Saved customer change. Review the reply and recipient before sending.';entries.body.focus();
        },reviewDocument&& (args=>reviewDocument({...args,leave:()=>{
          if(!args.leave()||!mayLeave())return false;
          closeAll();return true;
        }})));
        if(options.review_reply){options={...options,review_reply:false};await prepare();}
      }
    }
    const read=async()=>{
      const ticket=await fetchJSON(api+'/'+encodeURIComponent(id));
      status.textContent='';await load(ticket);
    };
    status.textContent='Loading ticket…';
    try{await read();}catch(error){if(d.open)CenterReview.retry(status,error,read);}
  }
  function advertising(view){
    if(active())return window.SdcEmailCampaigns({sheet,button,el,fetchJSON,view});
  }
  async function open(filter=''){
    if(!active())return;
    if (filter==='campaigns' || filter==='research') return advertising(filter);
    const {d,body,status}=sheet('Atlas Center');
    d.classList.add('atlas-queue-sheet');
    const actions=el('div','','atlas-mail-actions'),address=el('p'),nav=el('div','','atlas-mail-actions'),search=el('input'),list=el('div','','atlas-mail-list');
    search.type='search';search.placeholder='Find mail, POs or tracking';search.setAttribute('aria-label','Search vendor, sender, subject, PO or tracking');
    let selected=[...queueKinds,'Filed by Atlas','Reviewed','Trash','History'].includes(filter)?filter:'Needs review',items=[],sequence=0;
    const finder=CenterReview.search(search,row=>[
      row.vendor,row.reference,row.po_number&&'PO '+row.po_number,row.purchase_notice,row.purchase_stage,row.tracking_number,row.vendor_order_number,
      row.subject,row.original_sender,row.payment_method,row.date,row.kind,row.amount,row.reply_status,row.filed_in,row.auto_reason
    ],draw);
    actions.append(button('Marketing Hub',()=>advertising('campaigns')),button('Accounting Hub',()=>{closeAll();openAccounting();}),button('Knowledge bins',()=>{closeAll();openKnowledge();}));
    nav.classList.add("atlas-queues");
    const toolbar=el('div','','atlas-queue-toolbar'),heading=el('div','','atlas-result-heading');
    const refresh=button('Refresh inbox',()=>load());
    toolbar.append(address,refresh,CenterReview.delivery(fetchJSON,'sdc'));
    body.append(toolbar,actions,nav,search,heading,list);
    // Keep existing saved positions, custom labels, pages and visibility.
    window.PDSOperations?.apply(actions,'Atlas Center tools','sdc',[...actions.children].map(b=>
      b.textContent==='Marketing Hub'?{label:'Email campaigns',displayLabel:b.textContent}:{label:b.textContent}));
    const uncertain=row=>['Sending','Check delivery'].includes(row.reply_status);
    function inQueue(row,label){
      if(label==='Filed by Atlas')return row.inbox_folder!=='Trash'&&Boolean(row.filed_in||row.purchase_link);
      if(label==='Trash')return row.inbox_folder==='Trash';
      if(label==='Reviewed')return row.inbox_folder==='Reviewed'||!row.inbox_folder&&row.state==='Reviewed';
      if(row.inbox_folder==='Trash')return false;
      if(label===adQueue)return row.state==='Review'&&row.inbox_folder!=='Reviewed'&&(row.meta_ad_receipt===true||Boolean(row.meta_check));
      if(label==='Check delivery')return uncertain(row);
      if(label==='Draft replies')return row.reply_status==='Draft';
      if(label==='History')return row.state!=='Review';
      if(label==='Needs review')return row.inbox_folder?row.inbox_folder==='Inbox':row.state==='Review'||row.reply_status==='Draft'||uncertain(row);
      if(row.kind==='Inquiry'&&row.purchase_notice)return label==='PO updates';
      return row.kind===label&&row.state!=='Supporting copy';
    }
    function draw(){
      list.replaceChildren();nav.replaceChildren();
      const results=finder.filter(items,items.filter(row=>inQueue(row,selected)),row=>row.inbox_folder==='Trash');
      const filters=el('details','','atlas-type-filters'),types=el('div','','atlas-mail-actions');filters.append(el('summary','Filter by type or history'),types);
      for(const label of ['Needs review','Filed by Atlas','Reviewed','Draft replies','Check delivery',...queueKinds.filter(v=>v!=='Draft replies'),'History','Trash']){
        const b=button(label,()=>{selected=label;finder.reset();draw();});const count=items.filter(row=>inQueue(row,label)).length;
        if((label==='Check delivery'||label===adQueue)&&!count&&selected!==label)continue;
        b.append(el('span',String(count),'atlas-queue-count'));b.setAttribute('aria-label',label);b.setAttribute('aria-description',count+' items');b.setAttribute('aria-pressed',String(!results.across&&label===selected));
        if(label==='Check delivery')b.classList.add('atlas-delivery-alert');
        if(['Needs review','Filed by Atlas','Reviewed','Draft replies','Check delivery',adQueue].includes(label))nav.append(b);
        else {types.append(b);if(selected===label)filters.open=true;}
      }
      nav.append(filters);
      const rows=results.rows;
      heading.replaceChildren(el('strong',results.across?'All except Trash':selected));
      finder.controls(results,heading,selected);
      for(const row of rows){
        const b=button('',()=>detail(row.id,load,{review_reply:uncertain(row)||(!results.across&&selected==='Draft replies')}));b.className='atlas-mail-ticket';b.dataset.kind=row.kind;
        const reviewed=inQueue(row,'Reviewed');
        const disposition=reviewed?'Reviewed':row.filed_in?'Filed · '+row.filed_in:row.purchase_link?'Linked PO':row.state;
        const type=row.purchase_stage||row.purchase_notice||row.kind;
        const summary=el('span','','atlas-ticket-tags');
        summary.append(el('span',type));
        if(disposition && disposition!==type && !(disposition==='Review'&&selected==='Needs review'&&!results.across))summary.append(el('span',disposition));
        if(row.reply_status)summary.append(el('span',row.reply_status==='Draft'?'Review saved reply':row.reply_status==='Accepted'?'Reply accepted':row.reply_status));
        CenterReview.timestamp(summary,row.received);
        const info=el('small',[row.vendor||row.original_sender,row.po_number,row.reference,row.payment_method].filter(Boolean).join(' · '));
        if(row.amount)info.append(el('strong','$'+row.amount,'atlas-ticket-amount'));
        b.append(summary,el('strong',row.subject||'(No subject)'),info);
        if(row.meta_check)b.append(el('small','Possible Meta receipt · '+row.meta_check));
        if(row.meta_ad_receipt&&row.state==='Review'&&!reviewed){
          const missing=(row.meta_missing||[]).map(k=>({date:'date',reference:'transaction ID',amount:'amount'})[k]).filter(Boolean);
          b.append(el('small',missing.length?'Check '+missing.join(', '):'Compare with original before filing'));
        }
        const card=el('article','','atlas-inbox-card');card.append(b);list.append(card);
        card.dataset.attention=uncertain(row)?'delivery':reviewed?'reviewed':row.filed_in||row.purchase_link?'filed':
          row.expense_match_count>0||row.auto_reason?'check':row.reply_status==='Draft'?'draft':'';
        if(uncertain(row)){
          card.append(button('View delivery status',()=>detail(row.id,load,{review_reply:true}),true));
        }else if(!results.across&&selected==='Needs review'){
          if(row.purchase_notice){
            if(row.auto_reason)card.append(el('small',row.auto_reason));
            card.append(button(row.purchase_link?'Open update':'Compare orders',()=>detail(row.id,load),true));
          }
          else if(row.meta_check){
            card.append(button('Check original',()=>detail(row.id,load),true));
          }
          else if(row.kind==='Inquiry'){
            if(row.auto_reason)card.append(el('small',row.auto_reason));
            card.append(button(row.reply_status==='Accepted'?'View reply':row.reply_status==='Draft'?'Resume draft':'Draft reply',()=>detail(row.id,load,{review_reply:true}),true));
          }
          else {
            const compare=row.expense_match_count>0;
            const reason=compare?(row.expense_reference_match?'An expense has the same merchant, amount and receipt number.':
              'An expense has a similar merchant and the same date and amount.'):row.auto_reason;
            if(reason)card.append(el('small',reason));
            const label=compare?'Compare expense':{'Supplier bill':'Review supplier bill','Expense receipt':'Review expense','Statement':'Review statement','Payment notice':'Review notice'}[row.kind];
            if(label)card.append(button(label,()=>detail(row.id,load),true));
          }
          card.append(button('Mark reviewed',async()=>{
            card.inert=true;
            try{
              await fetchJSON(api+'/'+encodeURIComponent(row.id)+'/filing',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:row.version,folder:'Reviewed'})});
              // Keep other tickets usable if the write succeeds but the next read fails.
              items=items.filter(item=>item.id!==row.id);
              await load('Moved to Reviewed. Refresh for updated totals.');
            }catch(error){status.textContent=error.message;}finally{card.inert=false;}
          }));
        }

      }
      if(!status.querySelector('button'))status.textContent=rows.length===1?'1 ticket':rows.length+' tickets';
      if(!rows.length)list.append(el('p',search.value.trim()?'No matching tickets.':'No tickets in this queue.'));
    }
    async function load(saved=''){
      if(!d.open||!active())return;
      const request=++sequence;
      refresh.disabled=true;
      status.textContent='Loading inbox…';
      try{
        const data=await fetchJSON(api);if(request!==sequence||!d.open||!active())return;
        items=data.items;address.replaceChildren();
        if(data.receiving_address){address.append('Forward SDC bills and receipts to ',el('strong',data.receiving_address));}
        else address.textContent='Atlas receiving mail is awaiting configuration.';
        draw();
      }catch(error){
        if(d.open&&request===sequence){
          if(saved)draw();
          CenterReview.retry(status,error,()=>load(saved),saved);
        }
      }finally{if(request===sequence)refresh.disabled=false;}
    }
    search.oninput=draw;await load();
  }
  function correctReceipt(endpoint,doc,afterSave){
    const {d,body,status}=sheet('Correct receipt');
    const facts=doc.extracted||{}, inputs={};
    function field(host,label,value,type='text'){
      const wrap=el('label',label), input=el('input');
      input.type=type;input.value=value??'';
      if(type==='number')input.step='0.01';
      wrap.append(input);host.append(wrap);return input;
    }
    const details=el('div','','atlas-mail-fields');body.append(details);
    for(const [key,label,type] of [
      ['vendor','Merchant'],['document_date','Transaction date','date'],['document_number','Receipt number'],
      ['city','City'],['state','State'],['po_number','Purchase order'],['purchaser','Printed purchaser'],
      ['card_brand','Payment method'],['card_last4','Last four digits'],['currency','Currency'],
      ['amount','Total paid','number'],['subtotal','Subtotal','number'],['sales_tax','Sales tax','number'],
      ['donation','Round-up / donation','number'],['fees','Fees','number'],['tip','Tip','number'],['discount','Discount','number']
    ])inputs[key]=field(details,label,doc[key]??facts[key],type);
    inputs.card_last4.maxLength=4;inputs.currency.maxLength=3;
    const split=field(details,'Split tender','','checkbox');split.checked=Boolean(facts.split_tender);
    body.append(el('h3','Receipt lines'));
    const lines=el('section');body.append(lines);
    const rows=[];
    function addLine(line={}){
      const wrap=el('fieldset','','atlas-mail-fields'), row={wrap};
      for(const [key,label,type] of [['description','Item'],['quantity','Quantity'],['category','Category'],['amount','Extended amount','number']]){
        row[key]=field(wrap,label,line[key],type);
      }
      wrap.append(button('Remove line',()=>{rows.splice(rows.indexOf(row),1);wrap.remove();}));
      rows.push(row);lines.append(wrap);
    }
    for(const line of facts.items||[])addLine(line);
    body.append(button('Add line',()=>addLine()));
    if(doc.attachment){const link=el('a','Compare original','btn');link.href=endpoint+'/file?inline=true';link.target='_blank';link.rel='noopener';body.append(link);}
    const save=button('Save verified details',async()=>{
      if(!active()||!d.open)return;
      const fields=Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.value.trim()]));
      fields.split_tender=split.checked;
      fields.items=rows.map(row=>Object.fromEntries(['description','quantity','category','amount'].map(k=>[k,row[k].value.trim()])));
      save.disabled=true;
      try{await fetchJSON(endpoint+'/receipt-review',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:doc.receipt_revision||0,fields})});
        d.close();await afterSave();
      }catch(e){status.textContent=e.message;save.disabled=false;}
    },true);
    body.append(save);
  }
  async function evidence(id,refresh){
    if(!active())return;
    const {d,body,status}=sheet('Receipt & purchasing details');
    const endpoint='/document-vault/sdc/'+encodeURIComponent(id);
    let changed=false;
    if(refresh)d.addEventListener('close',()=>{if(changed&&active())refresh();},{once:true});
    async function loadEvidence(){
      try{
        const result=await fetchJSON(endpoint+'/evidence');
        if(!active()||!d.open)return;
        const doc=result.item,facts=doc.extracted||{};
        body.replaceChildren(el('h3',doc.vendor||doc.original_filename||'Saved document'));
        body.append(el('p',[doc.document_date,[facts.city,facts.state].filter(Boolean).join(', '),doc.document_number].filter(Boolean).join(' · ')));
        const receipt=doc.document_type==='receipt';
        if(receipt){
          const info=el('section','','atlas-finance-summary');
          const card=[facts.card_brand,facts.card_last4&&'ending '+facts.card_last4].filter(Boolean).join(' ');
          const amounts=[['Total paid',facts.amount],['Subtotal',facts.subtotal],['Sales tax',facts.sales_tax],['Round-up / donation',facts.donation],['Tip',facts.tip],['Fees',facts.fees],['Discount',facts.discount]];
          for(const [name,value] of [['Payment',card],['Purchaser on receipt',facts.purchaser],...amounts.map(([n,v])=>[n,v!==''&&v!=null?String(v)+(facts.currency?' '+facts.currency:''):''])]){
            if(value){const box=el('div');box.append(el('small',name),el('strong',value));info.append(box);}
          }
          body.append(info,button('Correct receipt',()=>correctReceipt(endpoint,doc,async()=>{changed=true;await loadEvidence();})));
          if(facts.items?.length){body.append(el('h4','Receipt items'));for(const line of facts.items){
            const entry=el('div','','atlas-statement-line');
            entry.append(el('strong',line.description),el('small',[line.quantity&&('Qty '+line.quantity),line.category,line.amount].filter(Boolean).join(' · ')));body.append(entry);
          }}
          if(doc.receipt_read_status!=='Itemized'&&!doc.receipt_verified){
            body.append(el('p',doc.receipt_read_error||'Check item prices and totals against the original.','hint'));
            const read=button('Read original with Atlas',async()=>{read.disabled=true;status.textContent='Reading the original…';try{await fetchJSON(endpoint+'/read-receipt',{method:'POST'});changed=true;await loadEvidence();}catch(e){status.textContent=e.message;read.disabled=false;}});body.append(read);
          }
          body.append(el('h4','Statement charge'));
          if(!result.charges.length)body.append(el('p','No uniquely matched charge on file.','hint'));
          for(const charge of result.charges){body.append(el('p',[charge.vendor,charge.date,charge.amount,charge.paid_by&&'Paid by '+charge.paid_by].filter(Boolean).join(' · ')));
            if(charge.id)body.append(button('Open expense',()=>{closeAll();openExpenses(charge.id);}));
            for(const st of charge.statements)body.append(button('View statement charge',()=>statementReview(st.id,st.line)));
          }
        }
        if(result.po)body.append(button('Open '+result.po.number,()=>{closeAll();openPo(result.po.id);}));
        else if(doc.po_number)body.append(el('p','PO '+doc.po_number+' · check purchase order match'));
        for(const related of result.related)body.append(button('Related document · '+related.label,()=>evidence(related.id)));
        if(doc.attachment){const link=el('a','Open original','btn');link.href=endpoint+'/file?inline=true';link.target='_blank';link.rel='noopener';body.append(link);
          if(/\.(?:png|jpe?g|webp)$/i.test(doc.original_filename||'')){const img=el('img');img.alt='Original receipt or packing slip';img.src=link.href;img.style.maxWidth='100%';body.append(img);}}
        status.textContent='';
      }catch(e){status.textContent=e.message;}
    }
    await loadEvidence();
  }
  async function learningSettings(){
    if(!active())return;
    const {d,body,status}=sheet('Atlas Learning checkout');
    const visit=el('a','Open My learning');visit.href='/learning';visit.target='_blank';visit.rel='noopener';
    const label=el('label','Install the course handoff ZIP'),file=el('input');
    file.type='file';file.accept='.zip';label.append(file);
    const submit=button('Install verified courses',async()=>{
      if(!file.files[0]){status.textContent='Choose the Atlas Learning handoff ZIP.';return;}
      const form=new FormData();form.append('archive',file.files[0]);submit.disabled=true;
      try{
        const result=await fetch('/api/atlas-learning/admin/import',{method:'POST',headers:{'X-Atlas-Learning':'1'},body:form});
        const data=await result.json();if(!result.ok)throw Error(data.detail||'Upload failed');
        status.textContent=data.installed+' courses installed · '+data.version;
      }catch(error){status.textContent=error.message;}finally{submit.disabled=false;}
    },true);
    body.append(visit,label,submit);
  }
  async function purchaseEvidence(id,host){
    try{const result=await fetchJSON('/document-vault/sdc/purchase-evidence/'+encodeURIComponent(id));if(!host.isConnected||!active())return;
      if(result.mail?.length){
        host.append(el('h4','Atlas Center · PO updates ('+result.mail.length+')'));
        for(const mail of result.mail){
          host.append(button(mail.label,()=>detail(mail.id)));
          const info=[mail.stage,mail.tracking].filter(Boolean).join(' · ');
          if(info)host.append(el('small',info));
        }
      }
      if(!result.items.length)return;
      host.append(el('h4','Receipts and packing slips'));for(const item of result.items)host.append(button(item.label,()=>evidence(item.id)));
    }catch(e){if(host.isConnected)host.textContent='Could not load purchasing documents: '+e.message;}
  }
  async function statementReview(id,focusLine){
    if(!active())return;
    const {d,body,status}=sheet('Statement charges');
    const list=el('div','','atlas-statement-lines'),summary=el('p');
    const reload=button('Refresh matches',load),missing=el('input'),filter=el('label','');
    missing.type='checkbox';filter.append(missing,document.createTextNode(' Show missing receipts only'));
    body.append(summary,filter,reload,list);let rows=[];
    function draw(){
      list.replaceChildren();
      for(const row of rows.filter(r=>!missing.checked||r.status.toLowerCase().includes('missing'))){
        const card=el('article','','atlas-statement-line');
        card.append(el('strong',row.vendor||'Merchant needs review'),el('span',[row.date,row.amount==null?'Amount needs review':String(row.amount)].filter(Boolean).join(' · ')));
        card.append(el('small',row.status,row.status==='Receipt matched'?'atlas-statement-matched':'atlas-statement-status'));
        const payer=row.paid_by && row.paid_by!=='Unassigned'?'Paid by '+row.paid_by:'';
        const sourceName=!payer && row.cardholder?'On statement: '+row.cardholder:'';
        const details=[payer||sourceName,row.card_last4 && 'Card ending '+row.card_last4,row.category,row.scope].filter(Boolean);
        if(details.length)card.append(el('small',details.join(' · ')));
        if(focusLine && row.line===focusLine){card.tabIndex=-1;requestAnimationFrame(()=>{if(d.open&&card.isConnected){card.scrollIntoView({block:'center'});card.focus({preventScroll:true});}});}
        for(const rid of row.receipt_ids||[])card.append(button('Receipt details',()=>evidence(rid)));
        const source=row.source;
        if(row.expense_id && source?.target!=='expense')card.append(button('Edit expense',()=>{closeAll();openExpenses(row.expense_id);}));
        if(source?.target==='atlas')card.append(button('Open receipt',()=>detail(source.id)));
        if(source?.target==='expense')card.append(button('Open expense',()=>{closeAll();openExpenses(source.id);}));
        if(source?.target==='document'){
          const link=el('a','Open original receipt','btn');link.href='/document-vault/sdc/'+encodeURIComponent(source.id)+'/file?inline=true';
          link.target='_blank';link.rel='noopener noreferrer';card.append(link);
        }
        list.append(card);
      }
      if(!list.children.length)list.append(el('p',rows.length?'No missing receipts in these rows.':'No transactions could be read. Open the original or upload a CSV export with transaction dates, descriptions and debit/credit amounts.'));
    }
    async function load(){
      reload.disabled=true;status.textContent='Checking receipts…';
      try{
        const result=await fetchJSON('/sdc/accounting/statements/'+encodeURIComponent(id)+'/reconciliation');
        if(!d.open||!active())return;
        rows=result.items;summary.textContent=[rows.length+' rows read',...Object.entries(result.counts).map(([label,n])=>label+' ('+n+')')].join(' · ');
        draw();status.textContent='Compare the rows read with the original statement.';
      }catch(error){status.textContent=error.message;}finally{reload.disabled=false;}
    }
    missing.onchange=draw;await load();
  }
  return {open,detail,statementReview,evidence,purchaseEvidence,learningSettings,uploadStatement:openStatement};
};
