window.pdsDesktopOrderTicket=function(card,order,info,money,review,expanded=false){
  const qb=order.desktop_order;
  const node=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n;};
  card.classList.add('pds-breakdown-ticket');
  const local=order.id!==qb.id && order.po_number;
  const qbLabel=local?'QuickBooks reference ':'QuickBooks PO ';
  info.textContent=[qbLabel+(qb.po_number||'—'),qb.po_date,qb.status,money(qb.total)].join(' · ');
  const title=local?'Doorks '+local:'QuickBooks PO '+(qb.po_number||order.po_number||'');
  function render(box){
    const supplier=qb.vendor||qb.supplier||order.vendor||order.supplier;
    box.append(node('h3',supplier||'Supplier unspecified'),node('p',info.textContent));
    for(const [label,value] of [['Expected',qb.expected_date],['Ship to',qb.ship_to],['Order notes',qb.memo]]){
      if(value)box.append(node('strong',label),node('p',value));
    }
    if(local)box.append(node('p',title+' · '+order.status+' · '+money(order.total)));
    for(const update of order.shipping_updates||[]){
      const event=update.packing_source&&!update.tracking?'Packing slip linked':
        update.auto_notice?(update.kind==='Will-call pickup'?'Ready for pickup':update.kind==='Shipment'?'Shipment update':'Order confirmed'):'';
      box.append(node('strong',update.subject),node('p',event||[update.carrier,update.tracking||'Tracking not provided'].filter(Boolean).join(' · ')));
      if(update.packing_file){
        const link=node('a','View packing slip');link.href='/pds-moses-center/files/'+encodeURIComponent(update.packing_file)+'?preview=true';
        link.target='_blank';link.rel='noopener';box.append(link);
      }else if(update.packing_slip_id){
        const link=node('a','View packing slip');link.href='/receipts/'+encodeURIComponent(update.packing_slip_id)+'/file';
        link.target='_blank';link.rel='noopener';box.append(link);
      }
    }
    box.append(node('h3','Order lines'));
    for(const [index,line] of (qb.lines||[]).entries()){
      const item=String(line.item||'').trim(),description=String(line.description||'').trim();
      const generic=!item||/^order line$/i.test(item);
      const instruction=/^(?:please\s+)?(?:ship\s+(?:via|ups|fedex|ground|to)|use\s+(?:ups|fedex))\b/i;
      const instructionOnly=instruction.test(item)||(generic&&instruction.test(description));
      const matchable=!instructionOnly&&(!generic||Boolean(line.item_id));
      const note=instructionOnly||(!matchable&&!Number(line.amount)&&!Number(line.quantity));
      const section=node('section','');section.className='card';
      section.append(node('strong',note?'Order note':('Line '+(index+1)+' · '+(!generic?item:description||'Charge'))));
      if(description&&description!==item)section.append(node('p',description));
      else if(note&&item&&!generic)section.append(node('p',item));
      const fields=[['Quantity',line.quantity],['Received',line.received],['Unit price',line.rate],['Line total',line.amount]];
      const details=fields.filter(([,v])=>v!=null&&v!=='').map(([label,v])=>label+' '+(['Unit price','Line total'].includes(label)?money(v):v));
      if(details.length&&!note)section.append(node('p',details.join(' · ')));
      if(review&&matchable){const b=node('button','Catalog match');b.type='button';b.className='btn';b.onclick=()=>review(line,order);section.append(b);}
      box.append(section);
    }
    if(qb.synced)box.append(node('small','Last Web Connector sync '+new Date(qb.synced).toLocaleString()));
  }
  if(expanded){render(card);return;}
  const open=node('button','View order details');open.type='button';open.className='btn';
  open.onclick=()=>window.PDSOfficePanels(title,render);card.append(open);
};

window.pdsOrderMonthFilter=function(search,orders,money,refresh){
  const date=order=>(order.desktop_order?.po_date||order.po_date||order.date||'').slice(0,7);
  const months=[...new Set(orders.map(date).filter(Boolean))].sort().reverse();
  const select=document.createElement('select');
  select.className='input';select.setAttribute('aria-label','Purchase order month');
  select.append(new Option('All order dates',''));
  for(const month of months)select.append(new Option(month,month));
  const summary=document.createElement('small');summary.setAttribute('role','status');
  search.after(select,summary);
  select.onchange=refresh;
  return function(filterOrders){
    const visible=select.value?filterOrders.filter(o=>date(o)===select.value):filterOrders;
    const cents=visible.reduce((sum,o)=>sum+Math.round(Number(o.desktop_order?.total??o.total??o.amount??0)*100),0);
    summary.textContent=visible.length+' '+(visible.length===1?'order':'orders')+' · '+money(cents/100);
    return visible;
  };
};
