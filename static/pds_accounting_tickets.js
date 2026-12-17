/* PDS-only office ticket drawer. Existing stores and permissions remain authoritative. */
(()=>{'use strict';
 const dollars=v=>Number(v||0).toLocaleString('en-US',{style:'currency',currency:'USD'});
 const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=String(text);return e;};
 const field=(parent,label,value)=>{const d=el('div','pds-accounting-field');d.append(el('strong','',label),el('span','',value===undefined||value===null||value===''?'—':value));parent.append(d);};
 const request=async(url,options)=>{const resp=await fetch(url,{credentials:'same-origin',...options});const body=await resp.json().catch(()=>({}));if(!resp.ok)throw Error(body.detail||`HTTP ${resp.status}`);return body;};
 const likely=(tx,receipts)=>{
   const amount=Number(tx.amount);if(!(amount>0))return[];
   const day=Date.parse(String(tx.date||'').slice(0,10)+'T12:00:00Z');
   return (receipts||[]).filter(r=>{
      if(['Card Payment / Transfer','Refund / Credit','Personal / Nonbusiness'].includes(tx.category))return false;
      if(!r||r.deleted_at||r.document_type==='Packing Slip'||tx.exclude_from_expenses||Math.round(Number(r.amount)*100)!==Math.round(amount*100))return false;
      if(tx.card_last4&&r.card_last4&&String(tx.card_last4)!==String(r.card_last4))return false;
      const d=Date.parse(String(r.date||'').slice(0,10)+'T12:00:00Z');
      if(!Number.isFinite(day)||!Number.isFinite(d)||Math.abs(day-d)>5*86400000)return false;
      return true;
   });
 };
 async function show(kind,record,receipts=[]){
   const prior=document.querySelector('.pds-accounting-overlay');if(prior)prior.remove();
   const overlay=el('div','overlay pds-accounting-overlay');const drawer=el('div','drawer pds-accounting-drawer');
   drawer.setAttribute('role','dialog');drawer.setAttribute('aria-modal','true');drawer.setAttribute('aria-label',kind==='statement'?'Statement ticket':'Receipt ticket');
   const header=el('div','drawer-hd'),title=el('h2','',kind==='statement'?'Statement Details':'Receipt Details');
   const close=el('button','drawer-close','×');close.type='button';close.setAttribute('aria-label','Close ticket');
   header.append(title,close);const content=el('div','drawer-bd');drawer.append(header,content);overlay.append(drawer);document.body.append(overlay);
   const trigger=document.activeElement;close.focus();const dismiss=()=>{overlay.remove();if(trigger?.isConnected)trigger.focus();};overlay.addEventListener('keydown',e=>{if(e.key==='Escape'){e.stopPropagation();dismiss();}});close.onclick=dismiss;overlay.addEventListener('dblclick',event=>{if(event.target===overlay)dismiss()});
   const summary=el('section','card pds-accounting-summary');content.append(summary);
   let links=[],pendingReceipts=[],categoriesSaved=[];
   if(kind==='statement'){
      try{
        const results=await Promise.all([request('/accounting/review/receipt-links'),request('/receipts/categories')]);
        links=results[0].links;pendingReceipts=results[0].pending||[];categoriesSaved=results[1].items;
      }catch(e){content.append(el('p','hint','Could not check linked receipts: '+e.message));return;}
      if(!overlay.isConnected)return;
      field(summary,'Issuer',record.issuer);field(summary,'Statement period',[record.period_start,record.period_end].filter(Boolean).join(' — '));
      field(summary,'Type',record.document_type);field(summary,'Notes',record.notes);
      const txs=Array.isArray(record.transactions)?record.transactions:[];
      const net=txs.filter(t=>!t.exclude_from_expenses).reduce((sum,t)=>sum+Number(t.amount||0),0);
      const stats=el('div','pds-accounting-metrics');
      field(stats,'Transactions',txs.length);field(stats,'Included net activity',dollars(net));
      field(stats,'Needs category',txs.filter(t=>!t.category||t.category==='Other').length);
      summary.append(stats);
      const label=el('h3','','Statement transactions & possible receipts');content.append(label);
      const note=el('p','hint','Review extracted items, categories, and transfers before using these totals. A possible receipt match is not a confirmed reconciliation. Receipts are NOT automatically counted twice.');content.append(note);
      const categories=[...categoriesSaved,'Uncategorized','Parts & Materials','Tools & Equipment','Fuel','Vehicle Maintenance','Office Supplies','Shipping & Freight','Meals','Travel','Stock / Inventory','Business & Licensing Fees','Other','Card Payment / Transfer','Refund / Credit','Personal / Nonbusiness'];
      const entries=el('div','pds-transaction-entries');content.append(entries);
      txs.forEach((tx,index)=>{
         const card=el('section','card pds-tx-row');entries.append(card);
         const top=el('div','pds-tx-heading');top.append(el('strong','',tx.vendor||'Unidentified transaction'),el('strong','',dollars(tx.amount)));card.append(top);
         field(card,'Date',tx.date);field(card,'Card',tx.card_last4?'•••• '+tx.card_last4:'—');field(card,'Reference',tx.receipt_number);field(card,'Employee',tx.employee);field(card,'Notes',tx.notes);
         const pending=pendingReceipts.find(r=>r.statement_id===record.id&&r.index===index);
         const match=tx.matched_receipt_id||tx.po_number?[]:likely(tx,receipts.filter(r=>!links.some(l=>l.receipt_id===r.id)));const matches=el('div','pds-tx-matches');matches.append(el('strong','',tx.matched_receipt_id?'Receipt matched':tx.po_number?'PO '+tx.po_number+' · review purchasing record':tx.exclude_from_expenses?'Excluded from expenses':Number(tx.amount)<0?'Credit or deposit':pending?'Receipt awaiting office review':match.length?'Review possible receipts ('+match.length+')':'Missing receipt'));
         if(pending&&!tx.matched_receipt_id){
           const open=el('button','btn','Review Moses receipt');open.type='button';open.onclick=()=>{dismiss();document.dispatchEvent(new CustomEvent('pds-statement-receipt',{detail:pending.case_id}));};matches.append(open);
         }
         match.slice(0,12).forEach(r=>{const link=el('a','',`${r.vendor||'Receipt'} · ${r.date||''} · ${dollars(r.amount)}`);link.href='/receipts/'+encodeURIComponent(r.id)+'/file';link.target='_blank';link.rel='noopener noreferrer';matches.append(link);const attach=el('button','btn','Link receipt');attach.type='button';attach.onclick=()=>save(r.id);matches.append(attach)});
         if(match.length>12){const more=el('select','input');more.setAttribute('aria-label','Other possible receipts');more.add(new Option('Other possible receipts',''));for(const r of match.slice(12))more.add(new Option([r.vendor,r.date,dollars(r.amount),r.receipt_number].filter(Boolean).join(' · '),r.id));const link=el('button','btn','Link selected receipt');link.type='button';link.disabled=true;more.onchange=()=>{link.disabled=!more.value;};link.onclick=()=>{if(more.value)save(more.value);};matches.append(more,link);}
         const linked=(receipts||[]).find(r=>r.id&&r.id===tx.matched_receipt_id);
         if(tx.matched_receipt_id){matches.append(el('small','hint','Linked: '+String(linked?.vendor||tx.matched_receipt_id)));const detach=el('button','btn','Unlink receipt');detach.type='button';detach.onclick=()=>save('');matches.append(detach)}
         card.append(matches);
         const edit=el('div','pds-tx-controls');const selector=el('select','input');selector.setAttribute('aria-label','Transaction category');
         for(const val of [...new Set([tx.category||'Uncategorized',...categories])]){const option=el('option','',val);option.value=val;selector.append(option)}selector.value=tx.category||'Uncategorized';
         const exclLabel=el('label','pds-tx-check','Exclude from expense totals');const excluded=el('input');excluded.type='checkbox';excluded.checked=!!tx.exclude_from_expenses;exclLabel.prepend(excluded);
         const status=el('small','hint','');edit.append(selector,exclLabel,status);card.append(edit);
         const save=async(receiptId)=>{selector.disabled=excluded.disabled=true;status.textContent='Saving…';try{
           const changes={category:selector.value==='Uncategorized'?'':selector.value,exclude_from_expenses:excluded.checked};
           if(receiptId!==undefined)changes.matched_receipt_id=receiptId;
           txs[index]=await PDSReview635.charge(record.id,index,txs[index],changes);
           if(receiptId!==undefined){show(kind,record,receipts);return;}
           status.textContent='Saved';
         }catch(e){status.textContent='Not saved: '+(e.message||e);selector.value=txs[index].category||'Uncategorized';excluded.checked=!!txs[index].exclude_from_expenses}finally{selector.disabled=excluded.disabled=false;}};
         selector.onchange=()=>save();excluded.onchange=()=>save();
      });
      if(!txs.length)content.append(el('p','hint','No individual transactions were saved for this statement. Use the statement editor and Read with AI to extract and review charges from the original.'));
   }else{
      title.textContent=record.vendor||'Receipt details';
      const headline=el('div','pds-receipt-headline');
      headline.append(el('strong','',dollars(record.amount)),el('span','',record.authorization_status||'Pending authorization'));
      summary.append(headline);
      for(const [key,label] of [['date','Purchase date'],['employee','Submitted by'],['category','Expense category'],['receipt_number','Document #'],['card_last4','Card ending']]){
        if(record[key])field(summary,label,record[key]);
      }
      const related=el('section','card pds-accounting-summary');
      related.append(el('h3','','Job & purchasing'));
      for(const [key,label] of [['job_number','Job #'],['po_number','Purchase order #'],['stock_reference','Stock reference']]){
        if(record[key])field(related,label,record[key]);
      }
      if(related.children.length>1)content.append(related);
      if(record.expense_lines?.length){
        const items=el('section','card pds-accounting-summary');items.append(el('h3','','Purchased items'));
        for(const line of record.expense_lines)field(items,line.description,dollars(line.amount)+' · '+(line.category||record.category||'Other'));
        const remainder=Math.round(Number(record.amount)*100)-record.expense_lines.reduce((v,r)=>v+Math.round(Number(r.amount)*100),0);
        if(remainder)field(items,'Remaining in '+(record.category||'Other'),dollars(remainder/100));
        content.append(items);
      }
      {
        // The server scopes the reverse lookup to an unlocked Accounting Hub.
        request('/accounting/review/receipt-links').then(data=>{
          if(!overlay.isConnected)return;
          const linked=data.links.filter(link=>link.receipt_id===record.id);
          for(const ref of linked){
            const b=el('button','btn',[ref.issuer||'Statement',ref.date,dollars(ref.amount)].filter(Boolean).join(' · '));
            b.type='button';b.onclick=async()=>{try{const list=await request('/accounting/statements');const current=list.items.find(s=>s.id===ref.statement_id);if(current)show('statement',current,receipts);}catch(e){b.textContent=e.message;}};
            related.append(el('strong','','Linked statement charge'),b);if(!related.isConnected)content.append(related);
          }
        }).catch(()=>{});
      }
      if(record.notes){content.append(el('h3','','Notes'),el('p','',record.notes));}
   }
   const file=kind==='statement'&&record.attachment?'/accounting/statements/'+encodeURIComponent(record.id)+'/file':kind==='receipt'&&record.stored_file?'/receipts/'+encodeURIComponent(record.id)+'/file':'';
   if(file){const actions=el('div','pds-accounting-files');const a=el('a','btn','Download Original');a.href=file;a.target='_blank';a.rel='noopener noreferrer';actions.append(a);content.append(actions);
      const filename=String(record.original_filename||record.filename||record.attachment||record.stored_file||'');
      if(/\.(jpg|jpeg|png|webp)$/i.test(filename)){
        const image=el('img','pds-accounting-image');image.src=file+'?inline=1';image.alt='Original '+kind+' attachment';image.onerror=()=>image.remove();content.append(image);
      }
   }
 }
 function shipmentCard(shipment,cls){
   const box=el('section',cls+' pds-shipment');
   if(shipment.status){box.append(el('strong','',shipment.status),el('small','',shipment.po));return box;}
   const carrier=String(shipment.carrier||'').toLowerCase();
   const carriers={fedex:['FedEx','https://www.fedex.com/fedextrack/?trknbr='],ups:['UPS','https://www.ups.com/track?tracknum='],usps:['USPS','https://tools.usps.com/go/TrackConfirmAction?tLabels='],dhl:['DHL','https://www.dhl.com/global-en/home/tracking.html?tracking-id=']};
   const info=Object.hasOwn(carriers,carrier)?carriers[carrier]:null;
   const title=el('strong','','Parts shipment');
   box.append(title,el('small','',shipment.po));
   if(shipment.expected){
     const date=new Date(shipment.expected+'T12:00:00');
     if(Number.isFinite(date.getTime()))box.append(el('b','pds-shipment-date','Expected '+date.toLocaleDateString('en-US',{month:'short',day:'numeric',year:'numeric'})));
   }
   const track=el(info?'a':'span','pds-shipment-track',(info?info[0]:'Tracking')+' '+shipment.tracking);
   if(info){track.href=info[1]+encodeURIComponent(shipment.tracking);track.target='_blank';track.rel='noopener noreferrer';}
   box.append(track);return box;
 }
 async function jobReceipts(container,job){
   const header=container.firstElementChild;
   header?.after(...(job?.shipments||[]).map(shipment=>shipmentCard(shipment,'pds-job-shipment')));
   const number=String(job?.job_number||'').trim();if(!number)return;
   const host=el('section','card pds-job-linked-receipts');host.append(el('h3','','Receipts & packing slips'));
   container.append(host);
   try{const data=await request('/receipts');if(!host.isConnected)return;
     const rows=(data.items||[]).filter(r=>String(r.job_number||'').trim().toLowerCase()===number.toLowerCase());
     if(!rows.length){host.append(el('p','hint','No uploaded receipts or packing slips linked to this job.'));return;}
     rows.forEach(r=>{const line=el('div','pds-job-linked-item');line.append(el('span','',`${r.document_type||'Receipt'} · ${r.vendor||''} · ${r.date||''}`));if(r.amount!=null){
         const b=el('button','btn','View');b.type='button';b.onclick=()=>show('receipt',r,rows);line.append(b);
       }else{
         line.append(el('span','hint',r.authorization_status||'Filed'));
       }
       host.append(line)})
   }catch(_){host.append(el('p','hint','Linked receipts require the appropriate signed-in permissions and, for office users, an unlocked Accounting Hub.'))}
 }
 window.PDSOfficeTickets={show,jobReceipts,shipmentCard};
})();
