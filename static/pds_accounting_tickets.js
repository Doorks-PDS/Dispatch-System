/* PDS-only office ticket drawer. Existing stores and permissions remain authoritative. */
(()=>{'use strict';
 const dollars=v=>Number(v||0).toLocaleString('en-US',{style:'currency',currency:'USD'});
 const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=String(text);return e;};
 const field=(parent,label,value)=>{const d=el('div','pds-accounting-field');d.append(el('strong','',label),el('span','',value===undefined||value===null||value===''?'—':value));parent.append(d);};
 const request=async(url,options)=>{const resp=await fetch(url,{credentials:'same-origin',...options});const body=await resp.json().catch(()=>({}));if(!resp.ok)throw Error(body.detail||`HTTP ${resp.status}`);return body;};
 const personal=tx=>tx.expense_scope==='personal'||PDSReview635.personalCategory(tx.category);
 const hold=tx=>personal(tx)?'Personal · excluded from business expenses':
   tx.exclude_from_expenses?'Excluded from expenses':
   tx.direction_unknown||String(tx.currency||'USD').toUpperCase()!=='USD'?'Review currency or direction':
   tx.category==='Card Payment / Transfer'?'Payment or transfer':tx.category==='Refund / Credit'||Number(tx.amount)<0?'Credit or deposit':'';
 const likely=(tx,receipts)=>{
   const amount=Number(tx.amount);if(!(amount>0)||hold(tx))return[];
   const day=Date.parse(String(tx.date||'').slice(0,10)+'T12:00:00Z');
   return (receipts||[]).filter(r=>{
      if(!r||r.document_type&&r.document_type!=='Receipt'||PDSReview635.receiptSplit(r).business<=0)return false;
      if(!r||r.deleted_at||r.document_type==='Packing Slip'||tx.exclude_from_expenses||Math.round(Number(r.amount)*100)!==Math.round(amount*100))return false;
      for(const key of ['card_last4','receipt_number']){
        const a=String(tx[key]||'').trim().toLowerCase(),b=String(r[key]||'').trim().toLowerCase();
        if(a&&b&&a!==b)return false;
      }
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
      const stats=el('div','pds-accounting-metrics');
      function totals(){
        stats.replaceChildren();
        const sum=list=>dollars(list.reduce((n,t)=>n+Math.round(Number(t.amount||0)*100),0)/100);
        field(stats,'Transactions',txs.length);
        field(stats,'Net card activity',sum(txs));
        const privateCents=txs.reduce((value,t)=>{
          if(personal(t))return value+Math.round(Number(t.amount||0)*100);
          const receipt=t.matched_receipt_id&&receipts.find(r=>r.id===t.matched_receipt_id);
          return value+(receipt&&likely(t,[receipt]).length?PDSReview635.receiptSplit(receipt).personal:0);
        },0);
        field(stats,'Personal share',dollars(privateCents/100));
        field(stats,'Needs category',txs.filter(t=>!hold(t)&&(!t.category||t.category==='Uncategorized')).length);
      }
      totals();
      summary.append(stats);
      const label=el('h3','','Statement transactions & possible receipts');content.append(label);
      const note=el('p','hint','Card activity includes personal charges and transfers. Business reports count only eligible purchases.');content.append(note);
      const categories=[...categoriesSaved,'Uncategorized','Parts & Materials','Tools & Equipment','Fuel','Vehicle Maintenance','Office Supplies','Shipping & Freight','Meals','Travel','Stock / Inventory','Business & Licensing Fees','Other','Card Payment / Transfer','Refund / Credit','Personal / Nonbusiness'];
      const entries=el('div','pds-transaction-entries');content.append(entries);
      function paintCharge(tx,index){
         const card=el('section','card pds-tx-row');
         if(entries.children[index])entries.children[index].replaceWith(card);else entries.append(card);
         const top=el('div','pds-tx-heading');top.append(el('strong','',tx.vendor||'Unidentified transaction'),el('strong','',dollars(tx.amount)));card.append(top);
         field(card,'Date',tx.date);field(card,'Card',tx.card_last4?'•••• '+tx.card_last4:'—');field(card,'Reference',tx.receipt_number);field(card,'Employee',tx.employee);field(card,'Notes',tx.notes);
         const pending=pendingReceipts.find(r=>r.statement_id===record.id&&r.index===index);
         const excludedReason=hold(tx);
         const match=tx.matched_receipt_id||tx.po_number?[]:likely(tx,receipts.filter(r=>!links.some(l=>l.receipt_id===r.id)));
         const matches=el('div','pds-tx-matches');
         const linked=receipts.find(r=>r.id&&r.id===tx.matched_receipt_id);
         const mismatch=tx.matched_receipt_id&&!likely(tx,[linked]).length;
         const result=mismatch?'Check linked receipt · '+(excludedReason||'conflicting details'):
           tx.matched_receipt_id?'Receipt matched':excludedReason||(tx.po_number?'PO '+tx.po_number+' · review purchasing record':
           pending?'Receipt awaiting office review':match.length?'Review possible receipts ('+match.length+')':'Missing receipt');
         matches.append(el('strong','',result));
         if(mismatch)matches.style.background='#fff1d8';
         if(pending&&!tx.matched_receipt_id&&!excludedReason&&!tx.po_number){
           const open=el('button','btn','Review Moses receipt');open.type='button';open.onclick=()=>{dismiss();document.dispatchEvent(new CustomEvent('pds-statement-receipt',{detail:pending.case_id}));};matches.append(open);
         }
         match.slice(0,12).forEach(r=>{const link=el('a','',`${r.vendor||'Receipt'} · ${r.date||''} · ${dollars(r.amount)}`);link.href='/receipts/'+encodeURIComponent(r.id)+'/file';link.target='_blank';link.rel='noopener noreferrer';matches.append(link);const attach=el('button','btn','Link receipt');attach.type='button';attach.onclick=()=>save(r.id);matches.append(attach)});
         if(match.length>12){const more=el('select','input');more.setAttribute('aria-label','Other possible receipts');more.add(new Option('Other possible receipts',''));for(const r of match.slice(12))more.add(new Option([r.vendor,r.date,dollars(r.amount),r.receipt_number].filter(Boolean).join(' · '),r.id));const link=el('button','btn','Link selected receipt');link.type='button';link.disabled=true;more.onchange=()=>{link.disabled=!more.value;};link.onclick=()=>{if(more.value)save(more.value);};matches.append(more,link);}
         if(linked){
           const split=PDSReview635.splitLabel(linked);
           if(split)matches.append(el('small','',split));
           if(linked.authorization_status!=='Authorized')matches.append(el('small','','Receipt awaiting authorization'));
         }
         if(tx.matched_receipt_id){matches.append(el('small','hint','Linked: '+String(linked?.vendor||tx.matched_receipt_id)));const detach=el('button','btn','Unlink receipt');detach.type='button';detach.onclick=()=>save('');matches.append(detach)}
         card.append(matches);
         const edit=el('div','pds-tx-controls');const selector=el('select','input');selector.setAttribute('aria-label','Transaction category');
         for(const val of [...new Set([tx.category||'Uncategorized',...categories])]){const option=el('option','',val);option.value=val;selector.append(option)}selector.value=tx.category||'Uncategorized';
         const exclLabel=el('label','pds-tx-check','Exclude from expense totals');const excluded=el('input');excluded.type='checkbox';excluded.checked=!!tx.exclude_from_expenses;exclLabel.prepend(excluded);
         const scope=el('select','input');scope.setAttribute('aria-label','Expense type');
         for(const [value,label] of [['unclassified','Not classified'],['business','Business'],['personal','Personal']])scope.add(new Option(label,value));
         scope.value=personal(tx)?'personal':tx.expense_scope||'unclassified';
         const status=el('small','hint','');status.setAttribute('role','status');
         edit.append(scope,selector,exclLabel,status);card.append(edit);
         const save=async(receiptId)=>{
           if(card.inert)return;
           card.inert=true;status.textContent='Saving…';
           try{
             const changes={};
             if(receiptId!==undefined)changes.matched_receipt_id=receiptId;
             else{
               if(selector.value!==(tx.category||'Uncategorized')){
                 changes.category=selector.value==='Uncategorized'?'':selector.value;
                 if(PDSReview635.personalCategory(changes.category))changes.expense_scope='personal';
               }
               if(scope.value!==(personal(tx)?'personal':tx.expense_scope||'unclassified')){
                 changes.expense_scope=scope.value;
                 if(scope.value!=='personal'&&PDSReview635.personalCategory(tx.category))changes.category='Other';
               }
               if(excluded.checked!==!!tx.exclude_from_expenses)changes.exclude_from_expenses=excluded.checked;
             }
             txs[index]=await PDSReview635.charge(record.id,index,txs[index],changes);
             if(!card.isConnected)return;
             if(receiptId!==undefined){
               const y=content.scrollTop;await show(kind,record,receipts);
               const current=document.querySelector('.pds-accounting-overlay .drawer-bd');if(current)current.scrollTop=y;
               return;
             }
             totals();paintCharge(txs[index],index);
             entries.children[index].querySelector('[role="status"]').textContent='Saved';
           }catch(e){
             status.textContent='Not saved: '+(e.message||e);
             selector.value=tx.category||'Uncategorized';excluded.checked=!!tx.exclude_from_expenses;
             scope.value=personal(tx)?'personal':tx.expense_scope||'unclassified';
           }finally{card.inert=false;}
         };
         scope.onchange=()=>save();selector.onchange=()=>save();excluded.onchange=()=>save();
      }
      txs.forEach(paintCharge);
      if(!txs.length)content.append(el('p','hint','No individual transactions were saved for this statement. Use the statement editor and Read with AI to extract and review charges from the original.'));
   }else{
      title.textContent=record.vendor||'Receipt details';
      const headline=el('div','pds-receipt-headline');
      headline.append(el('strong','',dollars(record.amount)),el('span','',record.authorization_status||'Pending authorization'));
      summary.append(headline);
      const split=PDSReview635.splitLabel(record);
      if(split)summary.append(el('strong','',split));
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
