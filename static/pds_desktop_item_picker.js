// Search the active Desktop company catalog without loading thousands of items into the form.
window.pdsDesktopItemPicker = function(input, note, search, suggestion='') {
  const box = document.createElement('div');
  box.className = 'qbh-item-options';
  box.hidden = true;
  box.setAttribute('role','listbox');
  box.id = 'qb-choices-'+crypto.randomUUID();
  input.setAttribute('role','combobox');
  input.setAttribute('aria-controls',box.id);
  input.setAttribute('aria-expanded','false');
  input.setAttribute('aria-autocomplete','list');
  input.placeholder = 'Choose or search QuickBooks items';
  note.before(box);
  let version = 0, timer, active = -1, results = [];
  function close() {
    ++version; clearTimeout(timer); active=-1; results=[];
    box.hidden=true; box.replaceChildren();
    input.removeAttribute('aria-activedescendant'); input.setAttribute('aria-expanded','false');
  }
  function choose(index) {
    const row = results[index];
    if (!row) return;
    input.value=row.name; input.dataset.itemId=row.id; note.textContent='Selected QuickBooks item'; close();
    input.dispatchEvent(new CustomEvent('pds-item-selected',{detail:row}));
  }
  function show(term, delay) {
    close();
    const request = version;
    timer=setTimeout(async()=>{
      try {
        const rows=await search(term);
        if(version!==request || !input.isConnected || document.activeElement!==input)return;
        results=rows;
        rows.forEach((row,i)=>{
          const b=document.createElement('button'); b.type='button';b.tabIndex=-1;
          b.id=box.id+'-'+i;b.setAttribute('role','option');
          b.textContent=[row.name,row.part,row.description?.slice(0,110),row.tax_rate && row.tax_rate+'%'].filter(Boolean).join(' · ');
          b.onmousedown=e=>e.preventDefault();b.onclick=()=>choose(i);box.append(b);
        });
        if(!rows.length)box.textContent='No matching active items';
        box.hidden=false;input.setAttribute('aria-expanded','true');
      }catch(e){if(version===request)note.textContent=e.message;}
    },delay);
  }
  input.onfocus=()=>show(input.value||suggestion,0);
  input.onclick=()=>{if(box.hidden)show(input.value||suggestion,0);};
  input.oninput=()=>{input.dataset.itemId='';note.textContent='';show(input.value.trim(),110);};
  input.onblur=close;
  input.onkeydown=e=>{
    if(e.key==='Escape'){close();return;}
    if(e.key==='Enter' && active>=0){e.preventDefault();choose(active);return;}
    if(!['ArrowUp','ArrowDown'].includes(e.key))return;
    e.preventDefault();
    if(box.hidden){show(input.value,0);return;}
    if(!results.length)return;
    active=Math.min(results.length-1,Math.max(0,active+(e.key==='ArrowDown'?1:-1)));
    Array.from(box.children).forEach((b,i)=>b.setAttribute('aria-selected',String(i===active)));
    const option=box.children[active];input.setAttribute('aria-activedescendant',option.id);
    option.scrollIntoView({block:'nearest'});
  };
};
