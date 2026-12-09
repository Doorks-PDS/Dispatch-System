window.pdsDelivery = function(card, order, actor, reload, fetchJSON, prior=null, scanned=null) {
  const make=(tag,text)=>{const el=document.createElement(tag);if(text)el.textContent=text;return el;};
  const form=make('form'), title=make('h4',prior?'Identify parts for '+prior.quantity+' previously received units':'Receive delivery'), status=make('p');
  form.className='pds-delivery';status.setAttribute('role','status');form.append(title);
  if(order.unallocated_received&&!prior)form.append(make('p',order.unallocated_received+' previously received without part details. Enter only quantities in this new delivery.'));
  const table=make('table'),head=table.createTHead().insertRow();
  for(const text of ['Part','Ordered','Received by part','This delivery','Back order','To warehouse'])head.append(make('th',text));
  const inputs=[],body=table.createTBody();
  for(const row of order.lines){
    const tr=body.insertRow();tr.insertCell().textContent=[row.sku,row.description].filter(Boolean).join(' · ');
    tr.insertCell().textContent=row.ordered;tr.insertCell().textContent=row.received;
    function input(type,label){const el=make('input');el.type=type;el.setAttribute('aria-label',label+' '+(row.sku||row.description));tr.insertCell().append(el);return el;}
    const qty=input('number','Quantity delivered');qty.min=0;qty.max=row.remaining;qty.step='any';qty.value=order.unallocated_received||row.backorder?0:row.remaining;
    const back=input('checkbox','Back ordered');back.checked=row.backorder&&row.remaining>0;back.disabled=!row.remaining;
    back.onchange=()=>{if(back.checked&&+qty.value===row.remaining)qty.value=0;};
    const stock=input('checkbox','Add to warehouse');stock.disabled=Boolean(prior?.to_inventory)||!row.part_id||!['office','office_admin'].includes(actor?.role);
    const line={row,qty,back,stock,catalogId:row.part_id||''};
    stock.checked=!stock.disabled;
    if(!row.part_id&&['office','office_admin'].includes(actor?.role))window.pdsPickReceiptPart(tr.cells[0],fetchJSON,id=>{line.catalogId=id;stock.disabled=!id||Boolean(prior?.to_inventory);stock.checked=!stock.disabled;});
    inputs.push(line);
  }
  const scroller=make('div');scroller.style.overflowX='auto';scroller.append(table);form.append(scroller);
  function field(label,type){const wrap=make('label',label),el=make('input');el.type=type;wrap.append(el);form.append(wrap);return el;}
  const reference=field('Packing slip #','text'),file=field('Attach packing slip','file');file.accept='.jpg,.jpeg,.png,.webp,.heic,.pdf';
  const scan=make('button','Read packing slip'),save=make('button','Confirm receipt'),cancel=make('button','Cancel');
  scan.type=cancel.type='button';save.type='submit';scan.disabled=true;
  for(const btn of [scan,save,cancel])btn.className='btn';save.classList.add('btn-orange');
  const id=crypto.randomUUID();let slipId='',busy=false;
  file.onchange=()=>{slipId='';scan.disabled=!file.files.length;};
  function applySlip(res){
      for(const {qty} of inputs)qty.value=0;
      const lines=res.fields?.shipment_lines||[];
      if(!lines.length)throw Error(res.message||'No shipped quantities found. Enter them from the slip.');
      if(res.fields.po_number && res.fields.po_number.toUpperCase().replace(/[^A-Z0-9]/g,'')!==order.po_number.toUpperCase().replace(/[^A-Z0-9]/g,''))throw Error('The slip shows another PO number. Review the file.');
      const key=v=>String(v||'').toLowerCase().replace(/[^a-z0-9]/g,'');let matched=0;
      for(const {qty,back,row} of inputs){
        const matches=lines.filter(l=>key(l.sku)===key(row.sku)&&key(l.sku));
        qty.value=0;
        if(matches.length!==1 || inputs.filter(i=>key(i.row.sku)===key(row.sku)).length!==1)continue;
        const line=matches[0];if(line.shipped==null||line.shipped>row.remaining)continue;
        qty.value=line.shipped;back.checked=line.backordered>0;matched++;
      }
      reference.value ||= res.fields.receipt_number||'';
      status.textContent=matched+' of '+lines.length+' slip lines matched. Check quantities before confirming.';
  }
  scan.onclick=async()=>{
    const selected=file.files[0];if(!selected)return;
    scan.disabled=save.disabled=true;
    try{
      const fd=new FormData();fd.append('file',selected);const res=await fetchJSON('/receipts/extract',{method:'POST',body:fd});
      if(file.files[0]!==selected)return;
      applySlip(res);
    }catch(e){status.textContent=e.message;}finally{scan.disabled=!file.files.length;save.disabled=false;}
  };
  cancel.onclick=reload;
  form.onsubmit=async ev=>{
    ev.preventDefault();if(busy)return;busy=true;save.disabled=cancel.disabled=true;
    try{
      if(file.files[0]&&!slipId){
        const fd=new FormData();for(const [key,value] of Object.entries({file:file.files[0],date:new Date().toLocaleDateString('en-CA'),employee:actor.name||actor.username,vendor:order.supplier,document_type:'Packing Slip',po_number:order.po_number,job_number:order.job_number||'',amount:0,receipt_number:reference.value}))fd.append(key,value);
        slipId=(await fetchJSON('/receipts',{method:'POST',body:fd})).item.id;
      }
      const lines=inputs.map(({row,qty,back,stock,catalogId})=>({catalog_id:catalogId,key:row.key,quantity:Number(qty.value),backorder:back.checked,stock:stock.checked&&!stock.disabled}));
      await fetchJSON('/pds-purchase-orders/delivery/'+encodeURIComponent(order.po_id),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({request_id:id,allocate_event:prior?.id||'',lines,reference:reference.value,slip_id:slipId})});await reload();
    }catch(e){status.textContent=e.message;}finally{busy=false;save.disabled=cancel.disabled=false;}
  };
  if(prior){reference.value=prior.reference||'';save.textContent='Save allocation';}form.append(scan,save,cancel,status);card.append(form);
  if(scanned){const transfer=new DataTransfer();transfer.items.add(scanned.file);file.files=transfer.files;file.onchange();try{applySlip(scanned.result);}catch(e){status.textContent=e.message;}}
};
