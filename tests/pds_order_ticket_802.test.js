const {test}=require('node:test');
const assert=require('node:assert/strict');
const source=require('node:fs').readFileSync(require.resolve('../static/pds_desktop_order_ticket.js'),'utf8');

function openOrder(order){
  const document={createElement:tag=>({tag})};
  let title;
  const window={PDSOfficePanels:name=>{title=name;}};
  require('node:vm').runInNewContext(source,{window,document});
  const info={}, card={classList:{add(){}},append(button){button.onclick();}};
  window.pdsDesktopOrderTicket(card,order,info,String);
  return {title,subtitle:info.textContent};
}
const remote={id:'qbpo-1',po_number:'00482',po_date:'2026-12-01',status:'On order',total:'125.00'};

test('a linked local order keeps its own ticket title',()=>{
  const ticket=openOrder({id:'po1',po_number:'PO-00123',desktop_order:remote});
  assert.equal(ticket.title,'Doorks PO-00123');
  assert.match(ticket.subtitle,/^QuickBooks reference 00482/);
});

test('a Desktop-only order stays a QuickBooks order',()=>{
  const ticket=openOrder({...remote,desktop_order:remote});
  assert.equal(ticket.title,'QuickBooks PO 00482');
  assert.match(ticket.subtitle,/^QuickBooks PO 00482/);
});
