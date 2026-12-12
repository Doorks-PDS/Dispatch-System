window.PdsDesktopReview = (() => {
  function node(tag, text, cls) {
    const n=document.createElement(tag);
    n.textContent=text??'';
    if(cls)n.className=cls;
    return n;
  }
  function action(text, click) {
    const b=node('button',text,'btn');
    b.type='button'; b.onclick=click;
    return b;
  }
  const usd=n=>Number(n).toLocaleString('en-US',{style:'currency',currency:'USD'});
  const searchable=r=>[r.customer,r.number,r.date,r.jobsite,r.billing_address,r.memo,
    ...(r.lines||[]).map(l=>[l.item,l.description].join(' '))].join(' ').toLowerCase();
  function estimates(host,rows,open) {
    const group=node('details'),heading=node('summary','QuickBooks estimates ('+rows.length+')');
    const input=node('input','','input'),results=node('div');
    input.type='search';input.placeholder='Customer, address, item or estimate #';
    input.setAttribute('aria-label','Search QuickBooks estimates');input.style.maxWidth='23rem';
    group.open=open;group.append(heading,input,results);host.append(group);
    function draw(){
      results.replaceChildren();
      for(const r of rows.filter(r=>searchable(r).includes(input.value.trim().toLowerCase()))){
        const item=node('details');
        item.append(node('summary',[r.number&&'#'+r.number,r.customer,r.date,r.total!=null&&usd(r.total)].filter(Boolean).join(' · ')));
        for(const [label,value] of [['Jobsite',r.jobsite],['Billing address',r.billing_address],['Memo',r.memo]]){
          if(value)item.append(node('p',label+' · '+value));
        }
        for(const l of r.lines||[])item.append(node('p',[l.item,l.description,l.quantity&&'Qty '+l.quantity,l.amount&&usd(l.amount)].filter(Boolean).join(' · ')));
        if(!r.lines)item.append(node('p','Run Web Connector to refresh estimate details.'));
        results.append(item);
      }
      if(!results.childElementCount)results.append(node('p','No matching QuickBooks estimates.'));
    }
    input.oninput=draw;draw();
  }

  function payables({search,metrics,orders,bills,billError,money,refresh,openBill,showOrder,fetchJSON}){
    const today=new Date();
    const currentMonth=today.getFullYear()+'-'+String(today.getMonth()+1).padStart(2,'0');
    const bar=node('section','','card pds-report-period pds-ap-period'),modes=node('div','','pds-period-modes');
    modes.setAttribute('role','group');modes.setAttribute('aria-label','Reporting period');
    bar.append(node('strong','Reporting period'),modes);
    function input(type,label,value=''){
      const box=node('input','','input');box.type=type;box.value=value;box.setAttribute('aria-label',label);
      bar.append(box);return box;
    }
    const month=input('month','Report month',currentMonth),year=input('number','Report year',String(today.getFullYear()));
    year.min='1900';year.max='2100';
    const from=input('date','Period start'),through=node('span','to');bar.append(through);
    const to=input('date','Period end'),errorText=node('small');errorText.setAttribute('role','status');bar.append(errorText);
    let mode='month';
    for(const [key,label] of Object.entries({month:'Month',year:'Year',custom:'Custom',all:'All time'})){
      const pick=action(label,()=>{mode=key;refresh();});pick.dataset.mode=key;modes.append(pick);
    }
    metrics.before(bar);
    const orderDate=o=>(o.desktop_order?.po_date||o.po_date||o.date||o.created_at||'').slice(0,10);
    const summary=node('small');summary.setAttribute('role','status');
    const source=node('select','','input'),billList=node('div'),sync=node('small');
    source.setAttribute('aria-label','Bill source');
    source.add(new Option('Doorks supplier bills','local'));source.add(new Option('QuickBooks supplier bills','qb'));
    const orderSource=node('select','','input');orderSource.setAttribute('aria-label','Order source');
    for(const [value,label] of [['','All purchase orders'],['qb','QuickBooks purchase orders'],['local','Doorks purchase orders']])orderSource.add(new Option(label,value));
    const qbOrders=new Map(orders.filter(o=>o.desktop_order).map(o=>[o.desktop_order.txn,o]));
    const filters=node('div','','pds-ap-filters');
    const field=(title,input)=>{const label=node('label',title);label.append(input);filters.append(label);return label;};
    field('Purchase orders',orderSource);field('Supplier bills',source);
    const status=node('select','','input');
    for(const text of ['All statuses','Unpaid','Partially paid','Paid','Balance unavailable','Voided'])status.add(new Option(text,text));
    field('Bill status',status);
    summary.classList.add('pds-po-count');search.parentElement.after(filters,billList,summary);
    let qbBills=[],company='',synced='',error='',userSelectedSource=false;
    fetchJSON('/accounting-ledger/pds/desktop-supplier-bills').then(data=>{
      qbBills=data.items;synced=data.synced;company=data.scope;
      if(synced&&!userSelectedSource)source.value='qb';
    }).catch(e=>{error=e.message;}).finally(()=>{if(source.isConnected)refresh();});
    const inspect=b=>window.PDSOfficePanels('QuickBooks supplier bill '+(b.bill_number||''),box=>{
      box.append(node('p',[b.supplier,b.bill_date,b.due_date&&'Due '+b.due_date].filter(Boolean).join(' · ')),
        node('p',[b.payment_status,'Bill '+money(b.amount),b.balance!=null&&'Balance '+money(b.balance)].filter(Boolean).join(' · ')));
      if(b.terms||b.memo)box.append(node('p',[b.terms&&'Terms · '+b.terms,b.memo].filter(Boolean).join(' · ')));
      const normalized=value=>String(value||'').trim().toLowerCase();
      const local=bills.find(row=>row.id===b.local_id);
      if(local){
        box.append(node('p','Linked Doorks bill '+local.bill_number));
      }else if(!b.local_id){
        const candidates=bills.filter(row=>row.status!=='Voided'&&normalized(row.bill_number)&&normalized(row.bill_number)===normalized(b.bill_number)
          &&normalized(row.supplier)===normalized(b.supplier)&&Number(row.amount)===Number(b.amount));
        if(!candidates.length)box.append(node('p','No matching Doorks bill with this supplier, bill number and amount.'));
        for(const candidate of candidates){
          const message=node('p'),button=action('Link Doorks bill '+candidate.bill_number,async()=>{
            button.disabled=true;
            try{
              const result=await fetchJSON('/accounting-ledger/pds/desktop-supplier-bills/link',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({scope:company,local_id:candidate.id,txn:b.txn})});
              b.local_id=result.local_id;message.textContent='Linked Doorks bill '+candidate.bill_number;button.hidden=true;refresh();
            }catch(error){message.textContent=error.message;button.disabled=false;}
          });
          box.append(button,message);
        }
      }
      for(const id of b.orders||[]){const o=qbOrders.get(id);if(o)box.append(action('Open PO '+o.po_number,()=>showOrder(box,o)));}
    });
    function includes(day){
      if(mode==='all')return true;
      if(!day)return false;
      if(mode==='month')return !!month.value&&day.slice(0,7)===month.value;
      if(mode==='year')return year.checkValidity()&&day.slice(0,4)===year.value;
      return (!from.value||day>=from.value)&&(!to.value||day<=to.value);
    }
    function filter(list){
      for(const b of modes.children)b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
      month.hidden=mode!=='month';year.hidden=mode!=='year';
      from.hidden=through.hidden=to.hidden=mode!=='custom';
      from.max=to.value;to.min=from.value;
      errorText.textContent=mode==='custom'&&from.value&&to.value&&from.value>to.value?'End date must be on or after the start date.':'';
      const sourceMatches=o=>!orderSource.value||(orderSource.value==='qb'?!!o.desktop_order:o.id!==o.desktop_order?.id);
      const filtered=list.filter(o=>includes(orderDate(o))&&sourceMatches(o));
      const sum=(list,key)=>list.reduce((n,r)=>n+Math.round(100*Number(key(r)||0)),0)/100;
      const total=o=>o.desktop_order?.total??o.total??o.amount;
      const qb=source.value==='qb',available=qb?Boolean(synced):!billError;
      const remoteByLocal=new Map(qbBills.filter(b=>b.local_id).map(b=>[b.local_id,b]));
      const periodBills=(qb?qbBills:bills.map(b=>{
        const remote=remoteByLocal.get(b.id);
        return remote&&b.status!=='Voided'?{...b,balance:remote.balance,payment_status:remote.payment_status,desktopBill:remote}:b;
      })).filter(b=>includes(b.bill_date)&&(status.value==='All statuses'||b.payment_status===status.value));
      sync.textContent=qb?(error|| (synced?'QuickBooks balances as of '+new Date(synced).toLocaleString():'Awaiting first complete QuickBooks bill sync.')):'';
      billList.replaceChildren();
      {
        const disclosure=node('details'),needle=search.value.trim().toLowerCase();
        const visible=periodBills.filter(b=>[b.supplier,b.bill_number,b.payment_status].join(' ').toLowerCase().includes(needle));
        disclosure.append(node('summary',(qb?'QuickBooks bills (':'Doorks bills (')+visible.length+')'));disclosure.open=Boolean(needle);
        if(qb){sync.className='pds-bill-asof';disclosure.firstChild.append(' ',sync);}
        for(const b of visible)disclosure.append(action([b.supplier,b.bill_number,b.payment_status,b.balance!=null&&money(b.balance),b.desktopBill&&'QuickBooks balance'].filter(Boolean).join(' · '),()=>qb||b.desktopBill?inspect(b.desktopBill||b):openBill(b)));
        billList.append(disclosure);
      }
      const billRows=periodBills.filter(b=>includes(b.bill_date)&&['Unpaid','Partially paid'].includes(b.payment_status));
      const all=orders.filter(o=>includes(orderDate(o))&&sourceMatches(o));
      const draft=o=>String(o.status||'draft').toLowerCase()==='draft';
      const groups=[billRows,billRows,all.filter(o=>!draft(o)),all.filter(draft)];
      const values=[billRows.length,money(sum(billRows,r=>r.balance)),money(sum(groups[2],total)),groups[3].length];
      [...metrics.children].forEach((card,i)=>{
        const label=card.firstElementChild.textContent;
        card.lastElementChild.textContent=i<2&&!available?'Unavailable':values[i];
        card.tabIndex=0;card.setAttribute('role','button');
        card.onclick=()=>window.PDSOfficePanels(label,box=>{
          if(i<2&&!available){box.append(node('p',sync.textContent||billError));return;}
          if(!groups[i].length)box.append(node('p','No records for this period.'));
          for(const r of groups[i])box.append(i<2?action([r.supplier,r.bill_number,money(r.balance)].join(' · '),()=>qb||r.desktopBill?inspect(r.desktopBill||r):openBill(r)):
            action([r.po_number,r.vendor||r.supplier,money(total(r))].join(' · '),()=>showOrder(box,r)));
        });
        card.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();card.click();}};
      });
      summary.textContent=filtered.length+' '+(filtered.length===1?'order':'orders')+' · '+money(sum(filtered,total));
      return filtered;
    }
    source.onchange=()=>{userSelectedSource=true;refresh();};
    status.onchange=orderSource.onchange=month.onchange=year.onchange=from.onchange=to.onchange=refresh;
    return filter;
  }

  function catalog(line,order,{listParts,edit,fetchJSON}){
    window.PDSOfficePanels('Catalog match · '+(line.item||'PO line'),box=>{
      const input=node('input','','input'),matches=node('div'),msg=node('p');
      input.value=(line.item||'').split(':').pop();input.setAttribute('aria-label','Find a Doorks catalog record');
      const seed={id:'',Item:input.value,Description:line.description||line.item,supplier:order.supplier||order.vendor,
        supplier_rate:line.rate||'',item_type:/freight|shipping|labor|delivery/i.test(line.item)?'service':'part'};
      const search=action('Find existing',async()=>{
        try{
          const rows=await listParts({q:input.value,limit:40});matches.replaceChildren();
          if(!rows.length)matches.append(node('p','No matching catalog records.'));
          for(const r of rows)matches.append(action('Review '+(r.Item||r.part_number||r.id),async()=>{
            try{
              const data=await fetchJSON('/pds-quickbooks/desktop/parts/'+encodeURIComponent(r.id)+'/match?term='+encodeURIComponent(line.item||''));
              const targets=data.items.filter(x=>line.item_id?x.id===line.item_id:x.name.toLowerCase()===(line.item||'').toLowerCase());
              if(targets.length!==1){msg.textContent='Refresh the QuickBooks item list and verify the exact item in QuickBooks Hub.';return;}
              const remote=targets[0];matches.replaceChildren();
              if(data.previous===remote.id){msg.textContent='Already linked to '+remote.name;return;}
              msg.textContent='Doorks '+(r.Item||r.part_number)+' → QuickBooks '+remote.name+(data.previous?' · Replaces existing link':'');
              matches.append(action('Confirm item link',async e=>{
                e.currentTarget.disabled=true;
                try{await fetchJSON('/pds-quickbooks/desktop/parts/link',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({local:r.id,run:data.run,revision:data.revision,previous:data.previous,remote:remote.id})});matches.replaceChildren();msg.textContent='Catalog link saved.';}catch(err){msg.textContent=err.message;search.click();}
              }));
            }catch(err){msg.textContent=err.message;}
          }));
        }catch(err){msg.textContent=err.message;}
      });
      box.classList.add('pds-catalog-match');
      box.append(input,search,matches,action('Create part or service from this line',()=>{box.closest('.drawer')?.querySelector('.drawer-close')?.click();edit(seed);}),msg);search.click();
    });
  }
  function purchaseOrders(host,fetchJSON,review,money){
    const group=node('details'),heading=node('summary','QuickBooks purchase orders'),input=node('input','','input'),list=node('div');
    input.type='search';input.placeholder='Supplier, PO #, address or part';input.setAttribute('aria-label','Search QuickBooks purchase orders');
    group.append(heading,input,list);host.before(group);
    let rows=null,loading=false;
    const draw=()=>{
      list.replaceChildren();
      const needle=input.value.trim().toLowerCase();
      for(const o of rows||[]){
        const qb=o.desktop_order;
        if(!qb||![qb.supplier,qb.po_number,qb.ship_to,qb.memo,...qb.lines.flatMap(l=>[l.item,l.description])].join(' ').toLowerCase().includes(needle))continue;
        const card=node('article','','card'),info=node('p');card.append(node('strong',qb.supplier),info);
        window.pdsDesktopOrderTicket(card,o,info,money,review);list.append(card);
      }
      if(!list.childElementCount)list.append(node('p','No matching QuickBooks purchase orders.'));
    };
    group.ontoggle=async()=>{
      if(!group.open||rows||loading)return;
      loading=true;
      try{rows=(await fetchJSON('/pds-purchase-orders?payables=true')).items;draw();}
      catch(e){list.textContent=e.message;}
      finally{loading=false;}
    };
    input.oninput=draw;
  }
  return {estimates,searchable,payables,catalog,purchaseOrders};
})();
