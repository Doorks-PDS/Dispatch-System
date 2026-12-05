/* Expanded, paged parts lookup shared by the document generators. */
window.DocumentPartPicker = (() => {
  const size = 25;
  const make = (tag, text) => {
    const element = document.createElement(tag);
    if (text) element.textContent = text;
    return element;
  };
  const number = part => part.Item || part.part_number || part.sku || part.item || part.name || '';
  const description = part => part.Description || part.description || part.name || '';
  function attach(input, {search, choose, purchase = false}) {
    const group = make('span');group.className = 'doc-part-field';
    input.before(group);group.append(input);
    const trigger = make('button');trigger.type = 'button';trigger.className = 'btn doc-part-search';
    trigger.setAttribute('aria-label','Browse parts catalog');trigger.setAttribute('aria-haspopup','dialog');
    trigger.title = 'Browse parts catalog';group.append(trigger);
    trigger.onclick = () => {
      const dlg = make('dialog');dlg.className = 'doc-part-picker';dlg.setAttribute('aria-label','Parts catalog');
      const head = make('header'), close = make('button','×');close.type = 'button';close.className='btn';
      close.setAttribute('aria-label','Close parts catalog');close.onclick = () => dlg.close();
      head.append(make('h3','Parts catalog'),close);
      const field = make('input');field.type='search';field.className='input';field.placeholder='Search part number, description or supplier';
      field.setAttribute('aria-label','Search catalog');field.value=input.value.trim();
      const results = make('div');results.className='doc-part-results';
      const status = make('small');status.setAttribute('role','status');
      const previous = make('button','Previous'), next = make('button','Next');
      const foot=make('footer');for(const button of [previous,next]){button.type='button';button.className='btn';}
      foot.append(previous,status,next);dlg.append(head,field,results,foot);
      let page=0, serial=0, timer;
      async function load(){
        const current=++serial;
        const query=field.value.trim();results.replaceChildren();status.textContent='Searching…';
        previous.disabled=true;next.disabled=true;
        try{
          const parts=await search(query,page*size,size+1);
          if(current!==serial || !dlg.open || query!==field.value.trim())return;
          for(const part of parts.slice(0,size)){
            const item=make('button');item.type='button';item.className='doc-part-option';
            const code=make('strong',number(part)||'Catalog item');
            const rate=purchase ? (part.supplier_cost??part.supplier_rate??part.supplier_price??part.Cost??part.cost) :
              (part.Price??part.customer_price??part.price??part.sale_price);
            const hasRate=rate!==undefined && rate!==null && rate!=='' && Number.isFinite(Number(rate));
            const cost=make('small',hasRate?(purchase?'Cost ':'')+Number(rate).toLocaleString('en-US',{style:'currency',currency:'USD'}):(purchase?'Cost unavailable':'Price unavailable'));
            if(!purchase && part.supplier_rate!=='' && part.supplier_rate!=null && Number.isFinite(Number(part.supplier_rate))){
              const basis=Number(part.supplier_rate),sell=Number(rate);
              cost.textContent='Sell '+(hasRate?'$'+sell.toFixed(2):'unavailable')+' · Cost $'+basis.toFixed(2)
                +(hasRate && sell>0?' · Margin '+((sell-basis)/sell*100).toFixed(1)+'%':'');
            }
            const detail=make('span',description(part));
            item.append(code,cost,detail);
            const vendor=[part.manufacturer,part.supplier].filter(Boolean);
            if(vendor.length)item.append(make('small',[...new Set(vendor)].join(' · ')));
            item.onclick=()=>{dlg.close();if(input.isConnected)choose(part);};
            results.append(item);
          }
          status.textContent=parts.length?'Page '+(page+1):'No matching parts';
          previous.disabled=page===0;next.disabled=parts.length<=size;
        }catch(error){
          if(current===serial && dlg.open){status.textContent='Catalog unavailable';previous.disabled=page===0;
            const retry=make('button','Retry search');retry.type='button';retry.className='btn';retry.onclick=load;results.replaceChildren(retry);}
        }
      }
      previous.onclick=()=>{if(page){page--;load();}};next.onclick=()=>{page++;load();};
      field.oninput=()=>{++serial;page=0;previous.disabled=next.disabled=true;results.replaceChildren();
        status.textContent='Searching…';clearTimeout(timer);timer=setTimeout(load,160);};
      dlg.onclose=()=>{++serial;clearTimeout(timer);dlg.remove();if(trigger.isConnected)trigger.focus({preventScroll:true});};
      dlg.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();dlg.close();}});
      document.body.append(dlg);dlg.showModal();field.focus();load();
    };
  }
  const local = catalog => (query,offset,limit) => {
    const term=query.toLowerCase();
    return catalog.filter(p=>[number(p),description(p),p.manufacturer,p.supplier].some(s=>String(s||'').toLowerCase().includes(term))).slice(offset,offset+limit);
  };
  return {attach,local};
})();
