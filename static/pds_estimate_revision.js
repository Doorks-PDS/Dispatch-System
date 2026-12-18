window.PdsEstimateRevision=(()=>{
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n;};
  function field(host,label,tag='input'){
    const wrap=el('label',label),input=el(tag);input.className='input';wrap.append(input);host.append(wrap);return input;
  }
  function button(label,fn){const b=el('button',label);b.type='button';b.className='btn';b.onclick=fn;return b;}
  const clean=value=>String(value??'').trim().replace(/\s+/g,' ').toLowerCase();
  const isPart=line=>['part','parts'].includes(line.kind);
  const title=line=>[line.code,line.description].filter(Boolean).join(' · ');
  const code=p=>p.Item||p.part_number, description=p=>p.Description||p.description;
  const match=(name,sku,desc)=>[sku,desc].some(v=>clean(v)&&clean(v)===clean(name));
  const operation={add:'Add',remove:'Remove line',subtract:'Subtract',increase:'Increase by',set:'Set total to',multiply:'Multiply by'};

  function attach(host,tools){
    if(tools.locked)return;
    const section=el('details');section.className='doc-work-options';section.open=!!tools.instruction;
    section.append(el('summary',tools.name+' · Revise estimate '+tools.number));
    const instruction=field(section,'What changed on site?','textarea');instruction.value=tools.instruction||'';
    instruction.maxLength=1200;
    instruction.placeholder='Add two hinges, remove one roller and double the closers';
    const options=el('section'),notice=el('p');notice.setAttribute('role','status');
    let version=0;
    instruction.oninput=()=>{version++;options.replaceChildren();notice.textContent='';prepare.disabled=false;};
    const prepare=button('Review changes',async()=>{
      options.replaceChildren();notice.textContent='';prepare.disabled=true;
      const request=instruction.value.trim(),seq=++version;
      const original=tools.lines(),stamp=JSON.stringify(original);
      const current=()=>version===seq&&instruction.value.trim()===request;
      const unchanged=()=>current()&&JSON.stringify(tools.lines())===stamp;
      const stale='Estimate or instruction changed. Review changes again.';
      function sendForReview(){
        if(!tools.request||tools.canApply)return;
        options.append(button('Send revision request to reception',async e=>{
          if(!unchanged()){notice.textContent=stale;return;}
          e.currentTarget.disabled=true;
          try{await tools.request(request);if(current()){options.replaceChildren();notice.textContent='Sent to Moses Center for office review.';}}
          catch(err){if(current()){notice.textContent=err.message;options.replaceChildren();}}
        }));
      }
      try{
        if(!request||request.length>1200){notice.textContent='Describe the changes in 1–1,200 characters.';return;}
        const plan=await tools.plan(request);
        if(!current())return;
        if(plan.reference&&clean(plan.reference)!==clean(tools.number)){
          notice.textContent='The request names '+plan.reference+'. Open that estimate to review it.';return;
        }
        if(plan.review?.length||!Array.isArray(plan.operations)){
          notice.textContent=plan.review?.join(' ')||'Reopen this estimate to review changes.';sendForReview();return;
        }
        const controls=el('div'),edits=[];
        const catalog=await Promise.all(plan.operations.map(op=>{
          if(op.action!=='add'||(!plan.all_parts&&original.some(l=>isPart(l)&&match(op.part,l.code,l.description))))return [];
          return tools.search(op.part);
        }));
        if(!unchanged()){if(current())notice.textContent=stale;return;}
        for(const [index,op] of plan.operations.entries()){
          if(op.action==='remove_all'){
            controls.append(el('strong','Remove all quoted parts. Labor and fees stay on the estimate.'));
            continue;
          }
          const label=operation[op.action]+' '+(op.action==='remove'?'':op.quantity+' · ')+op.part;
          const pick=field(controls,label,'select');
          const matches=[];
          pick.append(new Option('Select the matching part',''));
          if(!plan.all_parts)original.forEach((line,i)=>{
            if(!isPart(line))return;
            pick.append(new Option('Line '+(i+1)+' · '+title(line)+' × '+line.qty,String(i)));
            if(match(op.part,line.code,line.description))matches.push(String(i));
          });
          const found=catalog[index];
          for(const [i,p] of found.entries()){
            const key='new:'+i;
            pick.append(new Option(['Catalog',code(p),description(p),'$'+(p.Price??p.price??'—')].join(' · '),key));
            if(match(op.part,code(p),description(p)))matches.push(key);
          }
          if(matches.length===1)pick.value=matches[0];
          if(!matches.length)controls.append(el('small','No exact match for '+op.part+'. Check the line or use the catalog code in your request.'));
          if(matches.length>1)controls.append(el('small','Several lines match. Choose one before previewing.'));
          edits.push({op,pick,found});
        }
        let labor;
        if(plan.hours!=null){
          labor=field(controls,'Set total labor to '+plan.hours+' hr','select');
          labor.append(new Option('Select the labor line',''));
          original.forEach((l,i)=>{if(l.kind==='labor')labor.append(new Option(title(l)+' · '+l.qty+' hr',i));});
          if(labor.options.length===2)labor.selectedIndex=1;
        }
        const preview=el('div');
        const selections=()=>JSON.stringify([...controls.querySelectorAll('select')].map(e=>e.value));
        options.append(controls,button('Preview revised price',()=>{
          preview.replaceChildren();notice.textContent='';
          if(!unchanged()){notice.textContent=stale;return;}
          const selected=selections(),after=original.map(l=>({...l})),removed=new Set(),used=new Set(),changes=[];
          if(plan.all_parts)original.forEach((line,i)=>{if(isPart(line))removed.add(i);});
          if(labor){
            if(!labor.value||!(plan.hours>0)){notice.textContent='Select the quoted labor line.';return;}
            const line=after[Number(labor.value)];
            changes.push(title(line)+' · '+line.qty+' → '+plan.hours+' hr');line.qty=plan.hours;
          }
          for(const {op,pick,found} of edits){
            if(!pick.value){notice.textContent='Choose the matching part for '+op.part+'.';return;}
            const part=pick.value.startsWith('new:')?found[Number(pick.value.slice(4))]:null;
            const key=part?'catalog:'+clean(part.id||code(part)):pick.value;
            if(used.has(key)){notice.textContent='Two changes target the same part. Enter one final quantity.';return;}
            used.add(key);
            if(part){
              const rate=part.Price??part.price;
              if(!code(part)||part.catalog_archived||part.item_type==='service'||rate==null||!String(rate).trim()||!Number.isFinite(Number(rate))||Number(rate)<0){
                notice.textContent='Check the catalog part and its selling price.';return;
              }
              if(after.some((l,i)=>!removed.has(i)&&isPart(l)&&((part.id&&l.catalog_part_id===part.id)||clean(code(part))===clean(l.code)))){
                notice.textContent='This catalog part is already quoted. Use its exact code to revise the quantity.';return;
              }
              after.push({catalog_part_id:part.id,code:code(part),description:description(part),qty:op.quantity,
                rate:Number(rate),kind:'part',taxable:true});
              changes.push('Add '+code(part)+' × '+op.quantity);
              continue;
            }
            const i=Number(pick.value),line=after[i],before=Number(line.qty);
            if(!Number.isSafeInteger(before)||before<1||op.prior!=null&&op.prior!==before){
              notice.textContent='Check the current quantity for '+title(line)+' before revising it.';return;
            }
            const qty=({add:before+op.quantity,increase:before+op.quantity,subtract:before-op.quantity,
                        set:op.quantity,multiply:before*op.quantity,remove:0})[op.action];
            if(!Number.isSafeInteger(qty)||qty<0||qty>999||qty===before||
               op.direction==='up'&&qty<before||op.direction==='down'&&qty>before){
              notice.textContent='Check the direction and quantity for '+title(line)+'. Current count is '+before+'.';return;
            }
            if(qty===0)removed.add(i);
            else{line.qty=qty;changes.push(title(line)+' · '+before+' → '+qty);}
          }
          for(const i of removed)changes.push('Remove '+title(original[i])+' × '+original[i].qty);
          const proposed=after.filter((_,i)=>!removed.has(i));
          if(!proposed.length||JSON.stringify(proposed)===stamp){notice.textContent='Keep at least one line and choose a change.';return;}
          const before=tools.total(original),afterTotal=tools.total(proposed);
          if(!Number.isFinite(before)||!Number.isFinite(afterTotal)){notice.textContent='Check line prices and tax.';return;}
          preview.append(el('h4','Current $'+before.toFixed(2)+' → Revised $'+afterTotal.toFixed(2)));
          for(const text of changes)preview.append(el('p',text));
          preview.append(el('strong','Revised lines'));
          for(const line of proposed)preview.append(el('p',[line.code,line.description,'× '+line.qty,'$'+(line.qty*line.rate).toFixed(2)].join(' · ')));
          if(tools.canApply)preview.append(button('Apply to estimate draft',()=>{
            if(!unchanged()||selections()!==selected||tools.total(original)!==before||tools.total(proposed)!==afterTotal){
              notice.textContent=stale;preview.replaceChildren();return;
            }
            tools.apply(proposed);options.replaceChildren();notice.textContent='Revision applied to this draft. Check the description before saving. Nothing was sent.';
          }));
        }),preview);
        controls.oninput=controls.onchange=()=>preview.replaceChildren();
        sendForReview();
      }catch(e){if(current())notice.textContent=e.message;}finally{if(current())prepare.disabled=false;}
    });
    section.append(prepare,notice,options);host.before(section);
    if(tools.instruction)prepare.click();
  }
  return {attach};
})();
