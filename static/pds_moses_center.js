window.pdsMosesCenter=async function(host,fetchJSON,tools){
  const base='/pds-moses-center', kinds=['Service request','Estimate request','Question','Supplier bill','Shipment','Payment inquiry','Spam'];
  const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const button=(label,fn,primary=false)=>{const b=el('button',label,primary?'btn btn-orange':'btn');b.type='button';b.onclick=fn;return b;};
  const post=(url,data)=>fetchJSON(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const root=el('section','','card moses-intake'),nav=el('nav'),list=el('div'),msg=el('p','','hint');
  msg.setAttribute('role','status');host.replaceChildren(root);root.append(nav,msg,list);
  let rows=[],tab='Reception';
  function field(form,label,value='',type='text',choices=[]){
    const wrap=el('label',label),n=el(choices.length?'select':type==='area'?'textarea':'input');
    if(choices.length)for(const c of choices)n.append(new Option(c,c));
    else if(type!=='area')n.type=type;
    n.className='input';n.value=value||'';wrap.append(n);form.append(wrap);return n;
  }
  const panel=(title,fn)=>window.PDSOfficePanels(title,fn);
  async function reload(){const data=await fetchJSON(base+'/cases');rows=data.items;msg.textContent=data.receiving_address?'Forward moses@prioritydoors.com to '+data.receiving_address+(data.configured?' for Reception and Accounting review.':'. Receiving setup is pending.'):data.configured?'':'Moses inbox setup pending. Use Add email to review a message.';draw();}
  function draw(){
    nav.replaceChildren();list.replaceChildren();
    const group=r=>r.state!=='Review'?'History':r.kind==='Spam'?'Spam':r.lane;
    for(const name of ['Reception','Accounting','Spam','History']){
      const b=button(name+' ('+rows.filter(r=>group(r)===name).length+')',()=>{tab=name;draw();});
      b.setAttribute('aria-pressed',String(tab===name));nav.append(b);
    }
    nav.append(button('Add email',manual,true));
    if(tab==='Reception')list.append(button('Phone intake',tools.phone));
    if(tab==='Accounting')list.append(button('Accounts receivable',tools.ar),button('Accounts payable',tools.ap));
    const visible=rows.filter(r=>group(r)===tab);
    if(!visible.length)list.append(el('p','No messages in this queue.','hint'));
    for(const r of visible){
      const b=button(r.subject,()=>review(r));b.className='moses-case';
      b.append(el('small',[r.sender,r.kind,r.state,r.owner&&'Assigned to '+r.owner].filter(Boolean).join(' · ')));
      if(r.address||r.po_number)b.append(el('small',[r.address,r.po_number&&'PO '+r.po_number].filter(Boolean).join(' · ')));
      if(r.acceptance)b.append(el('strong','Check work order acceptance'));
      list.append(b);
    }
  }
  function manual(){panel('Add email',box=>{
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
      box.replaceChildren();box.append(el('h3',r.subject),el('p',r.sender+' · '+r.lane));
      const original=el('details');original.open=true;original.append(el('summary','Original email'),el('p',r.body,'moses-message'));
      for(const f of r.files){const link=el('a',f.name,'btn');link.href=base+'/files/'+encodeURIComponent(f.id);original.append(link);}
      for(const w of r.warnings)original.append(el('p',w));box.append(original);
      const form=el('div','','moses-review-fields');box.append(form);
      const kind=field(form,'Proposed action',r.kind,'',kinds),customer=field(form,'Customer or supplier',r.customer),
        address=field(form,'Jobsite',r.address),contact=field(form,'Reply email',r.contact),owner=field(form,'Assigned to',r.owner),
        scope=field(form,'Scope',r.scope,'area'),note=field(form,'Office note',r.note,'area'),
        flag=field(form,'Work order acceptance required','','checkbox');flag.checked=r.acceptance;
      const senderRule=field(form,'Flag future requests from this sender for acceptance','','checkbox');senderRule.checked=!!r.sender_rule;
      if(r.tracking)box.append(el('p','Tracking reference · '+r.tracking));
      if(r.bill_number||r.po_number||r.due_date)box.append(el('p',[r.bill_number&&'Bill '+r.bill_number,r.po_number&&'PO '+r.po_number,r.due_date&&'Due '+r.due_date].filter(Boolean).join(' · ')));
      const actions=el('div','','moses-case-actions'),status=el('p');status.setAttribute('role','status');box.append(actions,status);
      const add=(name,fn)=>actions.append(button(name,async()=>{
        actions.inert=true;status.textContent='';
        try{await fn();}catch(err){status.textContent=err.message;}finally{actions.inert=false;}
      }));
      const save=async action=>{
        r=await post(base+'/cases/'+r.id,{action,version:r.version,kind:kind.value,customer:customer.value,address:address.value,
          contact:contact.value,scope:scope.value,owner:owner.value,note:note.value,acceptance:flag.checked,sender_rule:senderRule.checked});
        await reload();paint();return r;
      };
      if(r.state==='Review'){
        add('Save review',()=>save('Save review'));
        if(['Service request','Estimate request'].includes(r.kind)&&!r.job_id){
          add('Approve job',()=>save('Approve job'));
          add('Approve sales lead',()=>save('Approve lead'));
        }
        if(r.kind==='Supplier bill'&&!r.bill_id)add('Review bill & PO',async()=>{await save('Save review');await bill(r);});
        if(r.kind==='Shipment')add('Review tracking',async()=>{
          await save('Save review');if(!await tools.unlock())return;
          const orders=(await fetchJSON('/pds-purchase-orders')).items;
          panel('Review tracking',area=>{
            area.classList.add('moses-intake');const select=field(area,'Purchase order','','',['Choose a purchase order']);
            for(const o of orders)select.append(new Option([o.po_number,o.vendor].filter(Boolean).join(' · '),o.id));
            const matches=orders.filter(o=>r.po_number&&o.po_number===r.po_number);
            if(matches.length===1)select.value=matches[0].id;
            const track=field(area,'Tracking number',r.tracking),feedback=el('p');
            area.append(feedback,button('Save tracking to order',async e=>{
              const b=e.currentTarget;b.disabled=true;
              try{r=await post(base+'/cases/'+r.id+'/tracking',{version:r.version,order_id:select.value,tracking:track.value});
                await reload();area.closest('.drawer').querySelector('.drawer-close').click();paint();
              }catch(err){feedback.textContent=err.message;b.disabled=false;}
            },true));
          });
        });
        if(r.kind!=='Spam')add('Draft reply',async()=>{const row=await save('Draft reply');tools.mail(row.reply_id);});
        add('Resolve',()=>save('Resolve'));add('Deny',()=>save('Deny'));
      }else{
        form.querySelectorAll('input,textarea,select').forEach(n=>n.disabled=true);
        add('Reopen',()=>save('Reopen'));
      }
      if(r.job_id){add('Open job '+r.job_number,()=>tools.job(r.job_id));if(r.kind==='Estimate request')add('Draft estimate',()=>tools.estimate(r.job_id));}
      if(r.reply_id)add('Open email draft',()=>tools.mail(r.reply_id));
      if(r.history.length){const h=el('details');h.append(el('summary','Decision history'));for(const entry of r.history)h.append(el('p',[new Date(entry.at).toLocaleString(),entry.actor,entry.action,entry.owner].filter(Boolean).join(' · ')));box.append(h);}
    }paint();
    async function bill(row){
      if(!await tools.unlock())return;
      const orders=(await fetchJSON('/pds-purchase-orders?payables=true')).items;
      panel('Review supplier bill',area=>{
        area.classList.add('moses-intake');
        const select=field(area,'Purchase order','','',['Choose a purchase order']);
        for(const o of orders)select.append(new Option([o.po_number,o.vendor||o.supplier,o.date||o.po_date].filter(Boolean).join(' · '),o.id));
        const matches=orders.filter(o=>row.po_number&&[o.po_number,o.desktop_order?.po_number].some(n=>n?.toLowerCase()===row.po_number.toLowerCase()));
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
        for(const f of row.files)original.append(new Option(f.name,f.id));if(row.files.length===1)original.selectedIndex=1;
        const status=el('p');area.append(status,button('Approve and record bill',async e=>{
          const b=e.currentTarget;b.disabled=true;try{
            r=await post(base+'/cases/'+row.id+'/supplier-bill',{version:row.version,order_id:select.value,bill_number:num.value,amount:amount.value,
              bill_date:day.value,due_date:due.value,file_id:original.selectedIndex?original.value:''});
            await reload();area.closest('.drawer').querySelector('.drawer-close').click();paint();
          }catch(err){b.disabled=false;status.textContent=err.message;}
        },true));
      });
    }
  });}
  try{await reload();}catch(err){msg.textContent=err.message;}
};
