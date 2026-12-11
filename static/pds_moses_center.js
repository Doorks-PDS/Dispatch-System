window.pdsMosesCenter=async function(host,fetchJSON,tools){
  const base='/pds-moses-center', kinds=['Estimate approval','Estimate correspondence','Invoice correspondence','Purchase order correspondence','Customer purchase order','Service request','Estimate request','Question','Supplier bill','Shipment','Order confirmation','Payment inquiry','Spam'];
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(label,fn,primary=false)=>{const b=el('button',label,primary?'btn btn-orange':'btn');b.type='button';b.onclick=fn;return b;};
  const post=(url,data)=>fetchJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const root=el('section','','card moses-intake'),nav=el('nav'),list=el('div'),msg=el('p','','hint');
  document.getElementById('pdsMorningReview')?.remove();
  root.dataset.mosesInbox='true';
  msg.setAttribute('role','status');host.replaceChildren(root);root.append(nav,msg,list);
  let rows=[],tab=tools.initialTab||'Inquiries';
  function field(form,label,value='',type='text',choices=[]){
    const wrap=el('label',label),n=el(choices.length?'select':type==='area'?'textarea':'input');
    if(choices.length)for(const c of choices)n.append(new Option(c,c));
    else if(type!=='area')n.type=type;
    n.className='input';n.value=value||(choices.length?choices[0]:'');wrap.append(n);form.append(wrap);return n;
  }
  const panel=(title,fn)=>window.PDSOfficePanels(title,fn);
  async function reload(){const data=await fetchJSON(base+'/cases');rows=data.items;msg.textContent=data.configured?'':'Receiving setup pending.';draw();}
  const shipping=kind=>['Shipment','Order confirmation'].includes(kind);
  const docBin=kind=>({'Estimate approval':'Estimates','Estimate correspondence':'Estimates','Invoice correspondence':'Invoices','Purchase order correspondence':'Purchase orders'})[kind];
  const suggestedBin=kind=>docBin(kind)||(shipping(kind)?'Parts & shipping':['Supplier bill','Payment inquiry'].includes(kind)?'Accounting':kind==='Spam'?'Spam':'Reception');
  const destination=r=>docBin(r.kind)||(shipping(r.kind)?'Parts & shipping':r.kind==='Spam'?'Spam':r.lane);
  function draw(){
    nav.replaceChildren();list.replaceChildren();
    const group=r=>r.state==='Trash'?'Trash':r.state!=='Review'?'History':r.routing_pending?'Inquiries':destination(r);
    const pending=r=>r.my_reply&&['draft','needs_review'].includes(r.my_reply.status);
    const replies=rows.filter(pending);
    nav.append(button('My replies ('+replies.length+')',()=>{tab='My replies';draw();}));
    const inBin=(r,name)=>group(r)===name||(!r.routing_pending&&r.state==='Review'&&({'Estimate request':'Estimates','Customer purchase order':'Purchase orders','Payment inquiry':'Invoices'})[r.kind]===name);
    for(const name of ['Inquiries','Reception','Estimates','Invoices','Purchase orders','Parts & shipping','Accounting','Spam','History','Trash']){
      const b=button(name+' ('+rows.filter(r=>inBin(r,name)).length+')',()=>{tab=name;draw();});
      const icons={Inquiries:'✉',Reception:'☎',Estimates:'▤',Invoices:'▥','Purchase orders':'▦','Parts & shipping':'▣',Accounting:'$',Spam:'⊘',History:'◷',Trash:'⌫'};
      const icon=el('span',icons[name]);icon.setAttribute('aria-hidden','true');b.prepend(icon);
      b.setAttribute('aria-pressed',String(tab===name));nav.append(b);
    }
    nav.append(button('Enter email manually',manual));
    if(tab==='Reception')list.append(button('Phone intake',tools.phone));
    if(tab==='Accounting')list.append(button('Accounts receivable',tools.ar),button('Accounts payable',tools.ap));
    const visible=tab==='My replies'?replies:rows.filter(r=>inBin(r,tab));
    if(!visible.length)list.append(el('p','No messages in this queue.','hint'));
    const threads=new Map();
    for(const row of visible){
      const key=row.thread_key||row.id;
      if(!threads.has(key))threads.set(key,[]);
      threads.get(key).push(row);
    }
    const containers=new Map();
    for(const r of visible){
      const b=button(r.subject,()=>tab==='My replies'?compose(r):review(r));b.className='moses-case';
      b.append(el('small',[r.sender,r.kind,r.routing_pending?'Suggested: '+destination(r):r.state,r.owner&&'Assigned to '+r.owner].filter(Boolean).join(' · ')));
      if(r.address||r.po_number)b.append(el('small',[r.address,r.po_number&&'PO '+r.po_number].filter(Boolean).join(' · ')));
      if(shipping(r.kind))b.append(el('small',[r.carrier,r.tracking||'Tracking not provided'].filter(Boolean).join(' · ')));
      if(r.work_order_reference)b.append(el('small','Customer work order '+r.work_order_reference));
      if(r.acceptance)b.append(el('strong','Check work order acceptance'));
      const key=r.thread_key||r.id,thread=threads.get(key);
      if(thread.length>1&&!containers.has(key)){
        const folder=el('details','','moses-thread-group');
        folder.append(el('summary',r.subject+' · '+thread.length+' messages'));list.append(folder);containers.set(key,folder);
      }
      const ticket=el('article');ticket.append(b);(containers.get(key)||list).append(ticket);
      ticket.className='moses-inquiry-ticket';
      const actions=el('div','','moses-ticket-actions');ticket.append(actions);
      function quick(label,icon,run,primary=false){
        const btn=button(label,async()=>{
          actions.inert=true;msg.textContent='';
          try{await run();}catch(err){msg.textContent=err.message;}finally{actions.inert=false;}
        },primary);
        const mark=el('span',icon,'moses-action-icon');mark.setAttribute('aria-hidden','true');
        btn.prepend(mark);actions.append(btn);
      }
      if(r.state==='Review'){
        if(r.routing_pending)quick('Approve to '+destination(r),'✓',async()=>{
          await post(base+'/cases/'+r.id,{...r,action:'Approve routing'});
          await reload();tools.onChange?.();
        },true);
        quick('Edit / assign','✎',()=>editRouting(r));
        if(!r.owner)quick('Assign to me','＋',async()=>{
          await post(base+'/cases/'+r.id,{...r,action:'Save review',assign_to_me:true});
          await reload();tools.onChange?.();
        });
        if(!r.reply_id)quick('Trash','⌫',async()=>{
          if(confirm('Move this inquiry to Trash? You can restore it later.')){
            await post(base+'/cases/'+r.id+'/trash',{version:r.version});await reload();tools.onChange?.();
          }
        });
      }else if(r.state==='Trash'){
        quick('Restore','↶',async()=>{await post(base+'/cases/'+r.id+'/trash',{version:r.version,restore:true});await reload();tools.onChange?.();});
      }
    }
  }
  function editRouting(row){panel('Edit inquiry routing',box=>{
    box.classList.add('moses-intake');
    box.append(el('h3',row.subject));
    const form=el('div','','moses-review-fields');box.append(form);
    const lane=field(form,'Destination',suggestedBin(row.kind),'',[...new Set(kinds.map(suggestedBin))].sort());
    const kind=field(form,'Message type',row.kind,'',kinds);
    const owner=field(form,'Assigned to',row.owner);
    const feedback=el('p');feedback.setAttribute('role','status');
    const save=button('Approve routing',async()=>{
      form.inert=save.disabled=true;
      try{
        await post(base+'/cases/'+row.id,{...row,action:'Approve routing',kind:kind.value,owner:owner.value.trim()});
        tab=lane.value;await reload();tools.onChange?.();box.closest('.drawer')?.querySelector('.drawer-close')?.click();
      }catch(err){feedback.textContent=err.message;}finally{form.inert=save.disabled=false;}
    },true);
    function choices(){
      const allowed=kinds.filter(value=>suggestedBin(value)===lane.value);
      kind.replaceChildren(...allowed.map(value=>new Option(value,value)));
      if(allowed.includes(row.kind))kind.value=row.kind;
      else if(allowed.length>1){kind.prepend(new Option('Choose a message type',''));kind.value='';}
      save.textContent='Approve to '+lane.value;save.disabled=!kind.value;
    }
    lane.onchange=choices;kind.onchange=()=>{save.disabled=!kind.value;};choices();box.append(save,feedback);
  });}
  function conversation(row){
    const section=el('section','','moses-thread'),list=el('div');
    section.setAttribute('aria-label','Email conversation');
    section.append(el('h4','Conversation'),list);
    function render(messages){
      list.replaceChildren();
      for(const [index,m] of messages.entries()){
        const card=el('details','','moses-mail');
        card.open=index===messages.length-1;
        const head=el('summary'),who=el('span','','moses-mail-who');
        const name=m.sender||(m.direction==='Sent'?'Priority Door Systems':'Sender unavailable');
        who.append(el('strong',name),el('small',m.direction));
        const when=el('time');
        const date=new Date(m.date);
        if(Number.isFinite(date.getTime())){when.dateTime=date.toISOString();when.textContent=date.toLocaleString(undefined,{month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit'});}
        head.append(who,when);card.append(head);
        const content=el('div','','moses-mail-content');
        if(m.to?.length)content.append(el('small','To '+[].concat(m.to).join(', ')));
        if(m.subject)content.append(el('strong',m.subject));
        const body=m.body||'';
        const quote=/\n(?=\s*(?:-{2,}\s*Original Message\s*-{2,}|On [^\n]+ wrote:|From:[^\n]+\r?\n(?:Sent|Date):|>))/i.exec(body);
        if(quote&&body.slice(0,quote.index).trim()){
          content.append(el('p',body.slice(0,quote.index).trim(),'moses-message'));
          const quoted=el('details');quoted.append(el('summary','Quoted message'),el('p',body.slice(quote.index).trim(),'moses-message'));content.append(quoted);
        }else if(body){content.append(el('p',body,'moses-message'));}
        if(m.files?.length){
          const files=el('div','','moses-mail-files');
          for(const f of m.files){
            const chip=el(f.id?'a':'span',f.name);
            if(f.id){chip.href=base+'/files/'+encodeURIComponent(f.id);}
            files.append(chip);
          }
          content.append(files);
        }
        card.append(content);list.append(card);
      }
    }
    render([{...row,direction:'Received',date:row.received_at||row.created,to:row.mail_to}]);
    fetchJSON(base+'/cases/'+encodeURIComponent(row.id)+'/conversation').then(data=>render(data.messages)).catch(()=>{
      list.append(el('p','Earlier messages could not be loaded. Reopen the ticket to retry.','hint'));
    });
    return section;
  }
  function compose(row){panel('Review Moses reply',async box=>{
    box.classList.add('moses-intake');const feedback=el('p');feedback.setAttribute('role','status');box.append(feedback);
    try{
      const url='/pds-business-mail/'+encodeURIComponent(row.reply_id);
      let draft=await fetchJSON(url);
      let history=conversation(row);const heading=el('h4',draft.status==='submitted'?'Sent reply':'Reply draft');
      box.prepend(history);box.append(heading,el('p','From '+(draft.from||'Sender setup required')+' · Replies to '+draft.reply_to));
      const form=el('div','','moses-review-fields');box.append(form);
      const to=field(form,'To',draft.to.join('; ')),cc=field(form,'CC',draft.cc.join('; ')),subject=field(form,'Subject',draft.subject),body=field(form,'Reply',draft.body,'area');
      const files=el('p');form.append(files);
      const docs=(await fetchJSON(base+'/cases/'+row.id+'/estimates')).items;
      const select=field(form,'Saved estimate','','',['Select an estimate',...docs.map(d=>d.filename)]);
      const preview=el('a','View selected PDF','btn');preview.target='_blank';preview.rel='noopener';form.append(preview);
      const controls=el('div','','moses-case-actions');box.append(controls);
      let reviewed=false;
      const save=async()=>{draft=await fetchJSON(url,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        version:draft.version,to:to.value,cc:cc.value,subject:subject.value,body:body.value,attachment_ids:draft.attachments.map(f=>f.id)})});};
      const act=(label,fn)=>{const b=button(label,async()=>{controls.inert=form.inert=true;
        try{await fn();await reload();}catch(err){feedback.textContent=err.message;reviewed=false;}
        finally{controls.inert=form.inert=false;update();}});controls.append(b);return b;};
      const attach=act('Attach selected estimate',async()=>{await save();draft=await post(base+'/cases/'+row.id+'/estimate-attachment',{version:draft.version,filename:select.value});body.value=draft.body;subject.value=draft.subject;reviewed=false;feedback.textContent='PDF attached. Review the message and save.';});
      const saveButton=act('Save for approval',async()=>{await save();cc.value=draft.cc.join('; ');reviewed=true;feedback.textContent='Saved. Check the recipients, message and attachment before approving.';});
      const send=act('Approve and send',async()=>{draft=await post(url+'/send',{version:draft.version,approve:true});feedback.textContent='Accepted by the email provider.';heading.textContent='Sent reply';const refreshed=conversation(row);history.replaceWith(refreshed);history=refreshed;});
      function update(){
        const editable=draft.status==='draft';
        for(const f of [to,cc,subject,body,select])f.disabled=!editable;
        files.textContent=draft.attachments.length?'Attached: '+draft.attachments.map(f=>f.filename).join(', '):'No attachment';
        preview.hidden=!select.selectedIndex;preview.href=select.selectedIndex?'/documents/download/'+encodeURIComponent(select.value)+'?inline=1':'';
        attach.disabled=!editable||!select.selectedIndex;saveButton.disabled=!editable;send.disabled=!editable||!reviewed;
        if(!editable)feedback.textContent=draft.status==='submitted'?'Accepted by the email provider.':'Check provider delivery before taking further action.';
      }
      form.oninput=()=>{reviewed=false;update();};select.onchange=()=>{reviewed=false;update();};
      if(draft.estimate_file)select.value=draft.estimate_file;
      update();
    }catch(err){feedback.textContent=err.message;}
  });}
  function matchOrders(orders,reference){
    const key=value=>String(value||'').trim().toUpperCase().replace(/^PO[-# ]*(?=\d)/,'').replace(/^0+(?=\d)/,'');
    const wanted=key(reference);
    return wanted?orders.filter(order=>[order.po_number,order.desktop_order?.po_number].some(n=>key(n)===wanted)):[];
  }
  async function readSource(file){
    const resp=await fetch(base+'/files/'+encodeURIComponent(file.id),{credentials:'same-origin'});
    if(!resp.ok)throw Error('The original attachment could not be opened.');
    return new File([await resp.blob()],file.name);
  }
  function manual(){panel('Enter email manually',box=>{
    box.classList.add('moses-intake');
    const lane=field(box,'Inbox',tab==='Accounting'?'Accounting':'Reception','',['Reception','Accounting']);
    const sender=field(box,'From'),title=field(box,'Subject'),body=field(box,'Original email','','area');
    const file=field(box,'Photos or documents','','file');file.multiple=true;
    const status=el('p');box.append(status,button('Add for review',async e=>{
      const b=e.currentTarget;b.disabled=true;
      try{
        const fd=new FormData();for(const [key,v] of Object.entries({lane:lane.value,sender:sender.value,subject:title.value,body:body.value}))fd.append(key,v);
        for(const f of file.files)fd.append('files',f);
        const result=await fetchJSON(base+'/manual',{method:'POST',body:fd});tab=lane.value;
        await reload();box.closest('.drawer').querySelector('.drawer-close').click();review(rows.find(r=>r.id===result.id));
      }catch(err){b.disabled=false;status.textContent=err.message;}
    },true));
  });}
  function review(initial){panel('Review email',box=>{
    box.classList.add('moses-intake');let r=initial;
    function paint(){
      box.replaceChildren();box.append(el('h3',r.subject),el('p',r.sender+' · '+(r.routing_pending?'Inquiries':destination(r))));
      box.append(conversation(r));
      const photos=(r.files||[]).filter(f=>f.photo_type|| (f.photo_type===undefined&&/\.(?:jpg|jpeg|png|gif|webp)$/i.test(f.name)));
      if(photos.length){
        const gallery=el('section','','moses-photos');gallery.setAttribute('aria-label','Attached photos');
        for(const f of photos){
          const photo=el('img');photo.alt=f.name;photo.loading='lazy';
          const view=el('a');view.href=base+'/files/'+encodeURIComponent(f.id)+'?preview=true';view.target='_blank';view.rel='noopener';photo.src=view.href;
          view.append(photo,el('span',f.name));gallery.append(view);
        }
        box.append(gallery);
      }
      for(const w of r.warnings)box.append(el('p',w,'hint'));
      const form=el('div','','moses-review-fields');box.append(form);
      const kind=field(form,'Message type / destination',r.kind,'',kinds),customer=field(form,'Customer or supplier',r.customer),
        address=field(form,'Jobsite',r.address),contact=field(form,'Reply email',r.contact),owner=field(form,'Assigned to',r.owner),
        scope=field(form,'Scope',r.scope,'area'),note=field(form,'Office note',r.note,'area'),
        flag=field(form,'Work order acceptance required','','checkbox');flag.checked=r.acceptance;
      const po=field(form,'PO number',r.po_number);
      const siteContact=field(form,'Site contact',r.site_contact),phone=field(form,'Contact phone',r.phone);
      const senderRule=field(form,'Flag future requests from this sender for acceptance','','checkbox');senderRule.checked=!!r.sender_rule;
      if(r.tracking)box.append(el('p','Tracking reference · '+r.tracking));
      if(r.bill_number||r.po_number||r.due_date)box.append(el('p',[r.bill_number&&'Bill '+r.bill_number,r.po_number&&'PO '+r.po_number,r.due_date&&'Due '+r.due_date].filter(Boolean).join(' · ')));
      const actions=el('div','','moses-case-actions'),status=el('p');status.setAttribute('role','status');box.append(actions,status);
      const add=(name,fn)=>actions.append(button(name,async()=>{
        actions.inert=true;status.textContent='';
        try{await fn();}catch(err){status.textContent=err.message;}finally{actions.inert=false;}
      }));
      const save=async (action,extra={})=>{
        r=await post(base+'/cases/'+r.id,{...extra,action,version:r.version,kind:kind.value,customer:customer.value,address:address.value,
          contact:contact.value,scope:scope.value,owner:owner.value,po_number:po.value,site_contact:siteContact.value,phone:phone.value,note:note.value,acceptance:flag.checked,sender_rule:senderRule.checked});
        await reload();tools.onChange?.();paint();return r;
      };
      if(r.state==='Review'){
        const routeLabel=()=>suggestedBin(kind.value);
        const route=button('',async()=>{
          actions.inert=true;
          try{tab=routeLabel();await save('Approve routing');}catch(err){status.textContent=err.message;}finally{actions.inert=false;}
        },true);
        const updateRoute=()=>{route.textContent='Approve routing to '+routeLabel();route.hidden=!r.routing_pending&&kind.value===r.kind&&r.lane===routeLabel()&&r.kind!=='Spam';};
        kind.onchange=updateRoute;updateRoute();actions.append(route);
        if(['Service request','Estimate request','Question'].includes(r.kind)){
          const files=r.files.filter(f=>/\.(pdf|png|jpe?g|webp|docx|xlsx|txt|eml)$/i.test(f.name));
          const source=field(form,'Prefill from','','',['Email text',...files.map(f=>f.name)]);
          add('Prefill work request',async()=>{
            const fd=new FormData();fd.append('email_text',[r.subject,r.body].join('\n').slice(0,29000));
            if(source.selectedIndex>0)fd.append('file',await readSource(files[source.selectedIndex-1]));
            const result=await fetchJSON('/dispatch-ai/extract',{method:'POST',body:fd});
            const f=result.fields||{};
            for(const [input,value,initial] of [[customer,f.customer,r.customer],[address,f.address,r.address],[scope,f.job_notes,r.scope],[po,f.po_number,r.po_number],[contact,f.email,r.contact],[siteContact,f.contact||f.caller_name,r.site_contact],[phone,f.phone,r.phone]]){
              if(value&&(!input.value||input.value===initial))input.value=value;
            }
            status.textContent=result.clarification||'Review the suggested fields and choose the work destination.';
          });
        }
        if(r.kind==='Estimate request' && /\bcloset\b/i.test(r.scope) && /\bdoor\b/i.test(r.scope)){
          const prompt=el('p','Confirm the requested part. The customer wrote “closet.” If they meant “closer,” update the scope before drafting.');form.append(prompt);
        }
        if(!r.routing_pending){
        add('Save review',()=>save('Save review'));
        if(r.kind==='Estimate approval'){
          add('Review customer approval',async()=>{
            const url=base+'/cases/'+r.id+'/estimate-approval',plan=await fetchJSON(url);
            panel('Review estimate approval',area=>{
              area.classList.add('moses-intake');
              area.append(el('h3',plan.number+' · '+plan.customer),el('p',[plan.address,plan.job_number&&'Job '+plan.job_number,plan.status].filter(Boolean).join(' · ')),el('p',rowText()));
              function rowText(){return r.sender+' · '+r.subject;}
              const email=el('details');email.append(el('summary','Customer reply'),el('p',r.body,'moses-message'));area.append(email);
              const pdf=el('a','View estimate PDF','btn');pdf.href='/documents/download/'+encodeURIComponent(plan.number)+'.pdf?inline=1';pdf.target='_blank';pdf.rel='noopener';area.append(pdf);
              const feedback=el('p');
              const approve=button('Approve · '+plan.action,async()=>{approve.disabled=true;
                try{r=await post(url,{version:r.version,fingerprint:plan.fingerprint});await reload();tools.onChange?.();area.closest('.drawer').querySelector('.drawer-close').click();paint();}
                catch(err){feedback.textContent=err.message;approve.disabled=false;}
              },true);
              area.append(approve,feedback);
            });
          });
        }
        if(r.kind==='Customer purchase order'&&!r.job_id){
          const group=el('section','','moses-po-link'),heading=el('h4','Apply customer purchase order');
          const options=el('div','','moses-case-actions'),searchBox=el('div'),matches=el('div','','moses-po-matches');
          box.insertBefore(group,actions);group.append(heading,options,searchBox);
          const search=field(searchBox,'Find existing job');search.placeholder='Job #, customer, address or estimate #';
          const chosen=el('p');searchBox.append(matches,chosen);
          let mode='new',selected=null,sequence=0;
          const fresh=button('New job',()=>switchMode('new')),existing=button('Existing job',()=>switchMode('existing'));
          const approve=button('',async()=>{
            const target=mode==='existing'?selected:null;
            if(mode==='existing'&&!target)return;
            group.inert=true;actions.inert=true;
            try{
              r=await post(base+'/cases/'+r.id+'/customer-po',{version:r.version,po_number:po.value,job_id:target?.id||'',
                customer:customer.value,address:address.value,scope:scope.value,contact:contact.value,site_contact:siteContact.value,phone:phone.value,note:note.value});
              await reload();tools.onChange?.();paint();
            }catch(err){status.textContent=err.message;}finally{group.inert=false;actions.inert=false;}
          },true);
          options.append(fresh,existing);group.append(approve);
          function update(){
            searchBox.hidden=mode==='new';fresh.setAttribute('aria-pressed',String(mode==='new'));existing.setAttribute('aria-pressed',String(mode==='existing'));
            approve.textContent=mode==='new'?'Approve PO and create job':'Approve PO link'+(selected?' to '+selected.job_number:'');
            approve.disabled=!po.value.trim()||(mode==='existing'&&!selected);
            chosen.textContent=selected?[selected.job_number,selected.customer,selected.address,selected.po_number&&'Current PO '+selected.po_number].filter(Boolean).join(' · '):'';
          }
          function switchMode(next){mode=next;update();if(next==='existing')search.focus();}
          let timer;
          search.oninput=()=>{
            const id=++sequence,q=search.value.trim();clearTimeout(timer);matches.replaceChildren();selected=null;update();
            if(q.length<2)return;
            timer=setTimeout(async()=>{
              try{
                const data=await fetchJSON(base+'/po-jobs?q='+encodeURIComponent(q));
                if(id!==sequence||!box.isConnected)return;
                if(!data.items.length)matches.append(el('p','No matching jobs.'));
                for(const j of data.items)matches.append(button([j.job_number,j.customer,j.address,j.estimate_number||j.sent_quote_number,j.status].filter(Boolean).join(' · '),()=>{
                  selected=j;matches.replaceChildren();update();
                }));
              }catch(err){if(id===sequence)status.textContent=err.message;}
            },180);
          };
          po.addEventListener('input',update);update();
        }
        if(r.revision_filename)add('Open estimate revision',()=>tools.revision(r));
        if(['Service request','Estimate request'].includes(r.kind)&&!r.job_id){
          if(r.suggested_work)form.append(el('p','Suggested destination · '+r.suggested_work,'hint'));
          if(r.kind==='Estimate request')add('Review estimate draft',async()=>{
            if(!customer.value.trim()||!scope.value.trim())throw Error('Enter the customer and requested work to draft the estimate.');
            if(/\bcloset\b/i.test(scope.value)&&/\bdoor\b/i.test(scope.value)&&!confirm('Keep “closet” as written in the estimate scope? Cancel to edit it.'))return;
            await save('Save review');await tools.estimate('',r);
          });
          add('Approve dispatch',()=>save('Approve job'));
          add('Approve sales lead',()=>save('Approve lead'));
          add('Move to Parts on Order',()=>save('Approve parts order'));
          const day=field(form,'Calendar date','','date');
          add('Approve scheduled job',()=>{if(!day.value)throw Error('Choose the calendar date first.');
            return save('Approve schedule',{schedule_day:day.value});});
        }
        if(r.kind==='Payment inquiry'){add('Open accounts receivable',()=>tools.ar());add('Open accounts payable',()=>tools.ap());}
        if(r.kind==='Supplier bill'&&!r.bill_id)add('Review bill & PO',async()=>{await save('Save review');await bill(r);});
        if(shipping(r.kind))add('Review shipment & PO',async()=>{
          await save('Save review');if(!await tools.unlock())return;
          const orders=(await fetchJSON('/pds-purchase-orders?payables=true')).items;
          panel('Review tracking',area=>{
            area.classList.add('moses-intake');const select=field(area,'Purchase order','','',['Choose a purchase order']);
            for(const o of orders)select.append(new Option([o.po_number,o.vendor||o.supplier].filter(Boolean).join(' · '),o.id));
            const matches=matchOrders(orders,r.po_number);
            if(matches.length===1)select.value=matches[0].id;
            const track=field(area,'Tracking number (optional)',r.tracking),feedback=el('p');
            area.append(feedback,button('Approve PO link',async e=>{
              const b=e.currentTarget;b.disabled=true;
              try{r=await post(base+'/cases/'+r.id+'/tracking',{version:r.version,order_id:select.value,tracking:track.value});
                await reload();area.closest('.drawer').querySelector('.drawer-close').click();paint();
              }catch(err){feedback.textContent=err.message;b.disabled=false;}
            },true));
          });
        });

        }
        add('Resolve',()=>save('Resolve'));add('Deny',()=>save('Deny'));
      }else{
        form.querySelectorAll('input,textarea,select').forEach(n=>n.disabled=true);
        if(r.state!=='Trash')add('Reopen',()=>save('Reopen'));
      }
      if(r.job_id){add('Open job '+r.job_number,()=>tools.job(r.job_id));if(r.kind==='Estimate request')add('Draft estimate',()=>tools.estimate(r.job_id,r));}
      if(!r.routing_pending && r.kind!=='Spam' && !['Denied','Trash'].includes(r.state)){
        if(!r.reply_id)add('Draft reply',async()=>{const row=await save('Draft reply');compose(row);});
        else if(rows.find(item=>item.id===r.id)?.my_reply)add('Open email draft',()=>compose(r));
        else actions.append(el('p','Another reviewer owns this reply.'));
      }
      if(r.history.length){const h=el('details');h.append(el('summary','Decision history'));for(const entry of r.history)h.append(el('p',[new Date(entry.at).toLocaleString(),entry.actor,entry.action,entry.owner].filter(Boolean).join(' · ')));box.append(h);}
    }paint();
    async function bill(row){
      if(!await tools.unlock())return;
      const [orders,bills]=await Promise.all(['/pds-purchase-orders?payables=true','/accounting-ledger/pds/bills'].map(async url=>(await fetchJSON(url)).items));
      panel('Review supplier bill',area=>{
        area.classList.add('moses-intake');
        if(bills.length){
          const existing=field(area,'Existing supplier bill','','',['Choose a bill']);
          for(const entry of bills.filter(b=>b.status!=='Voided'))existing.append(new Option([entry.supplier,entry.bill_number,entry.po_number&&'PO '+entry.po_number,entry.amount!=null&&'$'+entry.amount].filter(Boolean).join(' · '),entry.id));
          const feedback=el('p');const link=button('Link selected bill',async()=>{
            link.disabled=true;
            try{r=await post(base+'/cases/'+row.id+'/link-bill',{version:row.version,bill_id:existing.value});await reload();area.closest('.drawer').querySelector('.drawer-close').click();paint();}
            catch(err){feedback.textContent=err.message;link.disabled=false;}
          });
          link.disabled=true;existing.onchange=()=>{link.disabled=existing.selectedIndex===0;};area.append(link,feedback,el('h4','Record a new supplier bill'));
        }
        const select=field(area,'Purchase order','','',['Choose a purchase order']);
        for(const o of orders)select.append(new Option([o.po_number,o.vendor||o.supplier,o.date||o.po_date].filter(Boolean).join(' · '),o.id));
        const matches=matchOrders(orders,row.po_number);
        if(matches.length===1)select.value=matches[0].id;
        const num=field(area,'Supplier invoice #',row.bill_number),amount=field(area,'Bill total',row.amount),
          day=field(area,'Bill date',row.bill_date,'date'),due=field(area,'Due date',row.due_date,'date');
        const difference=el('p','','hint');area.append(difference);
        const compare=()=>{const order=orders.find(o=>o.id===select.value);difference.textContent='';
          if(order&&(order.desktop_order?.total??order.total)!=null&&amount.value&&Number.isFinite(Number(amount.value))){
            const delta=Number(amount.value)-Number(order.desktop_order?.total??order.total);
            difference.textContent='Order total $'+Number(order.desktop_order?.total??order.total).toFixed(2)+(Math.abs(delta)>.005?' · Bill differs by $'+Math.abs(delta).toFixed(2)+'. Review freight and pricing.':' · Matches bill total.');
          }
        };select.onchange=compare;amount.oninput=compare;compare();
        const original=field(area,'Original attachment','','',['No attachment']);
        for(const f of row.files)original.append(new Option(f.name,f.id));const pdfs=row.files.filter(f=>/\.pdf$/i.test(f.name));if(pdfs.length===1)original.value=pdfs[0].id;else if(row.files.length===1)original.selectedIndex=1;
        const status=el('p');
        const read=button('Prefill from attachment',async()=>{
          const file=row.files.find(f=>f.id===original.value);if(!file)return;
          read.disabled=true;
          try{
            const fd=new FormData();fd.append('file',await readSource(file));
            const result=await fetchJSON('/receipts/extract?kind=supplier_bill',{method:'POST',body:fd});
            if(!area.isConnected||original.value!==file.id)return;
            const f=result.fields||{},matches=matchOrders(orders,f.po_number);
            for(const [input,value] of [[num,f.receipt_number],[amount,f.amount],[day,f.date],[due,f.due_date]]){
              if(!input.value&&value!=null)input.value=value;
            }
            if(!select.selectedIndex&&matches.length===1)select.value=matches[0].id;
            compare();status.textContent=[f.vendor,f.po_number&&'PO '+f.po_number,f.receipt_number&&'Bill '+f.receipt_number,f.amount!=null&&'Total $'+f.amount].filter(Boolean).join(' · ')||result.message||'Review the original bill.';
          }catch(err){status.textContent=err.message;}finally{read.disabled=!original.selectedIndex;}
        });
        original.onchange=()=>{read.disabled=!original.selectedIndex;};original.onchange();
        area.append(read,status,button('Approve and record bill',async e=>{
          const b=e.currentTarget;b.disabled=true;try{
            r=await post(base+'/cases/'+row.id+'/supplier-bill',{version:row.version,order_id:select.value,bill_number:num.value,amount:amount.value,
              bill_date:day.value,due_date:due.value,file_id:original.selectedIndex?original.value:''});
            await reload();area.closest('.drawer').querySelector('.drawer-close').click();paint();
          }catch(err){b.disabled=false;status.textContent=err.message;}
        },true));
        if(original.selectedIndex>0&&/\.(pdf|png|jpe?g)$/i.test(original.selectedOptions[0].text)&&(!num.value||!amount.value||!day.value)){
          status.textContent='Reading the selected bill attachment…';read.click();
        }
      });
    }
  });}
  try{
    await reload();
    const initial=tools.caseId && rows.find(row=>row.id===tools.caseId);
    if(initial)review(initial);
  }catch(err){msg.textContent=err.message;}
};

window.pdsMorningReview=(()=>{
  let timer,session='',lastDay='',running=false;
  const clock=new Intl.DateTimeFormat('en-US',{timeZone:'America/Los_Angeles',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',hourCycle:'h23'});
  return function start(identity,request,open){
    clearInterval(timer);
    document.getElementById('pdsMorningReview')?.remove();
    if(session!==identity){session=identity;lastDay='';}
    if(!identity)return;
    async function check(){
      if(document.hidden||running||session!==identity)return;
      const t=Object.fromEntries(clock.formatToParts(new Date()).map(x=>[x.type,x.value]));
      const day=[t.year,t.month,t.day].join('-');
      if(Number(t.hour)<8||day===lastDay)return;
      running=true;
      try{
        const result=await request();
        if(session!==identity)return;
        lastDay=day;
        if(!result.show||document.querySelector('[data-moses-inbox]')?.getClientRects().length)return;
        const box=document.createElement('aside');box.id='pdsMorningReview';box.setAttribute('aria-label','Moses morning review');
        const summary=document.createElement('p');summary.textContent='Moses Center · '+result.inquiries+' new '+(result.inquiries===1?'inquiry':'inquiries')+' · '+result.awaiting_review+' awaiting follow-up';
        box.append(summary);
        const lanes=Object.entries(result.queues||{}).filter(([,count])=>count>0);
        if(result.replies)lanes.push(['My replies',result.replies]);
        if(lanes.length){
          const links=document.createElement('div');links.className='moses-case-actions';box.append(links);
          for(const [name,count] of lanes){
            const link=document.createElement('button');link.type='button';link.className='btn';
            const kinds=Object.entries(result.details?.[name]||{}).map(([kind,n])=>kind+' × '+n);
            link.textContent=name+' ('+count+')';if(kinds.length){const detail=document.createElement('small');detail.textContent=kinds.join(' · ');link.append(detail);}link.onclick=()=>{box.remove();open(name);};links.append(link);
          }
        }else summary.textContent+=' · No replies awaiting approval.';

        for(const [label,fn] of [['Open Moses Center',open],['Dismiss',()=>{}]]){
          const b=document.createElement('button');b.type='button';b.className='btn';b.textContent=label;b.onclick=()=>{box.remove();fn();};box.append(b);
        }
        document.body.append(box);
      }catch{/* Retry while the office session is active. */}finally{running=false;}
    }
    check();timer=setInterval(check,60000);
  };
})();
