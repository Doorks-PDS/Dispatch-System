window.PdsEstimateRevision=(()=>{
  const el=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n;};
  function field(host,label,tag='input'){
    const wrap=el('label',label),input=el(tag);input.className='input';wrap.append(input);host.append(wrap);return input;
  }
  function button(label,fn){const b=el('button',label);b.type='button';b.className='btn';b.onclick=fn;return b;}
  function attach(host,tools){
    const section=el('details');section.className='doc-work-options';section.open=!!tools.instruction;
    section.append(el('summary',tools.name+' · Revise estimate '+tools.number));
    const instruction=field(section,'What changed on site?','textarea');instruction.value=tools.instruction||'';
    const options=el('section'),notice=el('p');notice.setAttribute('role','status');
    const prepare=button('Review changes',async()=>{
      options.replaceChildren();notice.textContent='';prepare.disabled=true;
      const original=tools.lines(),stamp=JSON.stringify(original);
      try{
        const plan=await tools.plan(instruction.value.trim());
        const remove=new Set();options.append(el('strong','Remove from estimate'));
        original.forEach((line,i)=>{
          if(!['part','parts'].includes(line.kind))return;
          const label=el('label'),check=el('input');check.type='checkbox';
          check.checked=plan.all_parts||[line.code,line.description].some(v=>v&&v.toLowerCase()===plan.remove.toLowerCase());
          if(check.checked)remove.add(i);
          check.onchange=()=>{if(check.checked)remove.add(i);else remove.delete(i);};
          label.append(check,document.createTextNode(' '+line.code+' '+line.description+' × '+line.qty));options.append(label,el('br'));
        });
        const term=field(options,'New catalog part');term.value=plan.add;
        const parts=field(options,'Catalog match','select');let results=[],sequence=0;
        async function lookup(){
          const id=++sequence;results=[];parts.replaceChildren(new Option('No part to add',''));
          if(!term.value.trim())return;
          const found=await tools.search(term.value.trim());if(sequence!==id)return;
          results=found;for(const [i,p] of found.entries())parts.append(new Option([p.Item||p.part_number,p.Description||p.description,'$'+(p.Price??p.price??'—')].join(' · '),String(i)));
          if(found.length===1)parts.selectedIndex=1;
        }
        term.oninput=()=>lookup().catch(e=>notice.textContent=e.message);await lookup();
        const qty=field(options,'Quantity to add');qty.type='number';qty.min='1';qty.value=plan.quantity;
        const labor=field(options,'Labor line to revise','select');labor.append(new Option('Keep quoted labor',''));
        original.forEach((l,i)=>{if(l.kind==='labor')labor.append(new Option(l.description+' · '+l.qty+' hr',i));});
        if(plan.hours!=null&&labor.options.length===2)labor.selectedIndex=1;
        const hours=field(options,'Revised total labor hours');hours.type='number';hours.min='0';hours.step='any';hours.value=plan.hours??'';
        const preview=el('div');
        options.append(button('Preview revised price',()=>{
          preview.replaceChildren();notice.textContent='';
          if(JSON.stringify(tools.lines())!==stamp){notice.textContent='Estimate changed. Review changes again.';return;}
          if(plan.remove&&!remove.size){notice.textContent='Select the original part to remove before previewing.';return;}
          const after=original.map(l=>({...l}));
          if(labor.value!==''){
            if(!hours.value||!hours.validity.valid){notice.textContent='Enter total labor hours.';return;}
            after[Number(labor.value)].qty=Number(hours.value);
          }else if(hours.value){notice.textContent='Select the labor line or clear the hours.';return;}
          const proposed=after.filter((_,i)=>!remove.has(i));
          const part=parts.value===''?null:results[Number(parts.value)];
          if(term.value.trim()&&!part){notice.textContent='Choose a catalog match or clear the part search.';return;}
          if(part){
            const rate=part.Price??part.price;
            if(rate==null||rate===''||!Number.isFinite(Number(rate))||!qty.validity.valid||!qty.value){notice.textContent='Check the catalog selling price and quantity.';return;}
            proposed.push({catalog_part_id:part.id,code:part.Item||part.part_number,description:part.Description||part.description,qty:Number(qty.value),rate:Number(rate),kind:part.item_type==='service'?'service':'part',taxable:part.item_type!=='service'});
          }
          if(JSON.stringify(proposed)===stamp){notice.textContent='Choose a change first.';return;}
          const before=tools.total(original),afterTotal=tools.total(proposed);
          preview.append(el('h4','Current $'+before.toFixed(2)+' → Revised $'+afterTotal.toFixed(2)));
          for(const line of proposed)preview.append(el('p',[line.code,line.description,'× '+line.qty,'$'+(line.qty*line.rate).toFixed(2)].join(' · ')));
          if(tools.canApply)preview.append(button('Apply to estimate draft',()=>{
            if(JSON.stringify(tools.lines())!==stamp||tools.total(original)!==before||tools.total(proposed)!==afterTotal){notice.textContent='Estimate changed. Review again.';preview.replaceChildren();return;}
            tools.apply(proposed);options.replaceChildren();notice.textContent='Revision applied. Review the description and save the estimate.';
          }));else if(tools.request)preview.append(button('Send revision request to reception',async e=>{
            e.currentTarget.disabled=true;
            try{await tools.request(instruction.value);options.replaceChildren();notice.textContent='Sent to Moses Center for office review.';}
            catch(err){notice.textContent=err.message;preview.replaceChildren();}
          }));
        }),preview);
        options.oninput=e=>{if(!preview.contains(e.target))preview.replaceChildren();};
      }catch(e){notice.textContent=e.message;}finally{prepare.disabled=false;}
    });
    section.append(prepare,notice,options);host.before(section);
    if(tools.instruction)prepare.click();
  }
  return {attach};
})();
