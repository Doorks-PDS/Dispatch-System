/* Read-only document previews. Never carry display fields into an editor or approval. */
window.BusinessHubSummary=(()=>{
  'use strict';
  const summaries=new WeakMap(), indexes=new WeakMap();
  const clean=v=>typeof v==='string'||typeof v==='number'?String(v).trim():'';
  const node=(tag,cls,text)=>{
    const n=document.createElement(tag);
    if(cls)n.className=cls;
    if(text!=null)n.textContent=text;
    return n;
  };
  const usd=new Intl.NumberFormat('en-US',{style:'currency',currency:'USD'});
  const number=v=>/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(clean(v))&&Number.isFinite(+v)?Number(v):null;
  const money=(v,currency='USD')=>{
    if(number(v)===null)return '';
    if(!currency || currency==='$' || currency==='USD')return usd.format(+v);
    if(!/^[A-Z]{3}$/.test(currency))return '';
    return currency+' '+Number(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
  };
  function separate(rows){
    return rows.map(row=>{
      const {hub_summary,...saved}=row;
      if(hub_summary)summaries.set(saved,hub_summary);
      return saved;
    });
  }
  function fromLine(line,desktop=false){
    const code=clean(line.item||line.code||line.part_number);
    const qty=number(line.quantity??line.qty),rate=number(line.rate??line.unit_cost);
    return {code,label:clean(line.description)||code,qty:qty??'',unit:clean(line.unit),rate,
      amount:desktop?number(line.amount):qty!==null&&rate!==null?qty*rate:null};
  }
  const linesOf=v=>Array.isArray(v)?v.filter(l=>l&&typeof l==='object'): [];
  // Other workspaces store the saved amount directly, separately from the PDS PDF renderer.
  function workspace(doc,kind){
    if(summaries.has(doc))return summaries.get(doc);
    let raw=doc.line_items;
    if(typeof raw==='string'){try{raw=JSON.parse(raw);}catch{raw=null;}}
    const lines=linesOf(raw).map(l=>fromLine(l));
    const purchase=kind==='purchase_order';
    const summary={lines,total:purchase?doc.total??doc.amount:doc.amount,tax:purchase?doc.tax:doc.tax_amount,
      shipping:purchase?doc.shipping:null,source:'saved'};
    summaries.set(doc,summary);return summary;
  }
  function fromDesktop(record){
    return {lines:linesOf(record.lines).map(l=>fromLine(l,true)),source:'quickbooks',total:record.total};
  }
  function keywords(l){return [l.code,l.label,l.kind==='other'?'':l.kind,l.unit].filter(Boolean).join(' ').toLowerCase();}
  function search(doc,kind){
    if(indexes.has(doc))return indexes.get(doc);
    const summary=kind?workspace(doc,kind):summaries.get(doc);
    const fields=doc.extracted||{};
    const index=[doc.date,doc.terms,doc.service_address,doc.source_estimate_number,doc.work,doc.description,
      doc.document_date,fields.customer,fields.scope,fields.total,summary?.total,money(summary?.total),
      ...linesOf(summary?.lines).map(keywords)].map(clean).join(' ').toLowerCase();
    indexes.set(doc,index);
    return index;
  }
  function lineRow(l,format){
    const line=node('div','hub-summary-line');
    const what=node('div','hub-line-label');
    const code=clean(l.code),label=clean(l.label);
    if(code&&code.toLowerCase()!==label.toLowerCase())what.append(node('span','hub-line-code',code),' ');
    what.append(node('span','hub-line-name',label||code||'Unlabeled item'));
    const qty=clean(l.qty), rate=format(l.rate);
    const count=qty?[qty,clean(l.unit)].filter(Boolean).join(' '):'';
    const units=count&&rate?count+' × '+rate:count?'Qty '+count:rate?rate+' each':'';
    const amount=format(l.amount);
    const ext=node('strong','hub-line-amount',amount||'—');
    if(!amount)ext.setAttribute('aria-label','Line total unavailable');
    line.append(what,node('span','hub-line-units',units),ext);
    return line;
  }
  function panel(summary,kind,query='',scope=''){
    const title={purchase_order:'PO total',estimate:'Estimate total',invoice:'Invoice total'}[kind]||'Total';
    const el=node('section','hub-summary');
    el.setAttribute('aria-label',title+' and line items');
    el.dataset.kind=kind;
    const format=v=>money(v,clean(summary.currency).toUpperCase()||'USD');
    const amount=format(summary.total);
    const lines=linesOf(summary.lines);
    const top=node('div','hub-summary-head');
    const label=node('div','hub-summary-title',title);
    if(summary.source==='quickbooks')label.append(node('small','','QuickBooks'));
    else if(summary.source==='import')label.append(node('small','','Imported'));
    else if(lines.length)label.append(node('small','',lines.length+(lines.length===1?' item':' items')));
    top.append(label,node('strong','hub-summary-total',amount||'Total unavailable'));
    if(!amount)el.classList.add('hub-summary-incomplete');
    el.append(top);
    if(lines.length){
      const needle=query.trim().toLowerCase();
      const match=needle?lines.findIndex(l=>keywords(l).includes(needle)):-1;
      const renderLine=l=>{
        const tr=lineRow(l,format);
        if(needle&&keywords(l).includes(needle))tr.classList.add('hub-line-match');
        return tr;
      };
      // A folded match belongs in the preview. Expanding restores document order.
      const preview=lines.slice(0,3).map(renderLine);
      const promoted=match>=3?renderLine(lines[match]):null;
      el.append(...preview);
      if(promoted)preview[2].replaceWith(promoted);
      if(lines.length>3){
        const more=node('details','hub-summary-more');
        const count=lines.length-3;
        const prompt='Show '+count+' more '+(count===1?'item':'items');
        const toggle=node('summary','',prompt);
        more.append(toggle);
        more.ontoggle=()=>{
          toggle.textContent=more.open?'Show fewer items':prompt;
          if(promoted){
            if(more.open)promoted.replaceWith(preview[2]);
            else preview[2].replaceWith(promoted);
          }
          if(more.open&&more.childElementCount===1){
            for(const l of lines.slice(3))more.append(renderLine(l));
          }
        };
        el.append(more);
      }
    }else if(!clean(scope)){
      el.append(node('div','hub-summary-empty',amount?'No item breakdown saved.':'Check the original for pricing and item details.'));
    }
    const foot=node('div','hub-summary-foot');
    for(const [label,key] of [['Subtotal','subtotal'],['Tax','tax'],['Shipping','shipping'],['Freight','freight'],['Our cost','cost']]){
      const formatted=format(summary[key]);
      if(formatted&&(key!=='shipping'||number(summary[key])!==0)){
        const cell=node('span','',label+' ');cell.append(node('b','',formatted));foot.append(cell);
      }
    }
    if(foot.childElementCount)el.append(foot);
    if(summary.source!=='quickbooks'&&format(summary.desktop_total)&&format(summary.desktop_total)!==amount){
      el.append(node('div','hub-summary-warning','QuickBooks shows '+format(summary.desktop_total)+'. Check the linked order.'));
    }
    if(clean(scope)){
      const box=node('details','hub-summary-scope');
      box.append(node('summary','','Scope of work'),node('div','',clean(scope)));
      el.append(box);
    }
    return el;
  }
  function ticket(row,actions,summary,kind,query,scope){
    if(!summary)return;
    const info=node('div','hub-ticket-meta');
    while(row.firstChild)info.append(row.firstChild);
    row.classList.add('hub-ticket');
    actions.classList.add('hub-ticket-actions');
    row.append(info,panel(summary,kind,query,scope),actions);
  }
  function saved(row,doc,actions,kind,query){
    const summary=summaries.get(doc);
    if(!summary)return;
    const purchase=kind==='purchase_order';
    if(!purchase){
      const refs=[doc.date,doc.po_number&&'PO '+doc.po_number,doc.terms,
        doc.source_estimate_number&&'Estimate '+doc.source_estimate_number].filter(Boolean);
      if(refs.length)row.append(node('div','hub-ticket-refs',refs.join(' · ')));
    }
    ticket(row,actions,summary,kind,query,purchase?'':doc.work);
  }
  function external(row,ref){
    const data=ref.extracted||{};
    const actions=row.querySelector('.pds-external-actions');
    if(!actions)return row;
    actions.remove();
    ticket(row,actions,{...data,source:'import',lines:[]},ref.document_type,'',data.scope);
    return row;
  }
  return {separate,search,saved,external,panel,workspace,fromDesktop};
})();
