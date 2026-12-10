window.pdsDesktopOrderTicket=function(card,order,info,money,review){
  const qb=order.desktop_order;
  const node=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n;};
  card.classList.add('pds-breakdown-ticket');
  info.textContent=['QuickBooks PO '+(qb.po_number||'—'),qb.po_date,qb.status,money(qb.total)].join(' · ');
  const detail=node('details','');
  detail.append(node('summary','Order details'));
  if(qb.expected_date)detail.append(node('p','Expected '+qb.expected_date));
  if(order.id!==qb.id)detail.append(node('p','Doorks PO '+order.po_number+' · '+order.status+' · '+money(order.total)));
  for(const value of [qb.ship_to,qb.memo])if(value)detail.append(node('p',value));
  for(const line of qb.lines){
    const label=[line.item,line.description].filter(Boolean).join(' · ')||'Order line';
    detail.append(node('p',[label,line.quantity && 'Qty '+line.quantity,line.received && 'Received '+line.received,
      line.amount && money(line.amount)].filter(Boolean).join(' · ')));
    if(review){const b=node('button','Catalog match');b.type='button';b.className='btn';b.onclick=()=>review(line,order);detail.append(b);}
  }
  detail.append(node('small','Last Web Connector sync '+new Date(qb.synced).toLocaleString()));
  card.append(detail);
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
