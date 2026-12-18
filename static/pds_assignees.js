/* Use the same active office accounts the ticket editor uses. Keep the saved
   value until an edit is made, including older initials and custom entries. */
window.PdsAssignees=(()=>{
  let sequence=0;
  const fold=s=>String(s||'').trim().toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/\s+/g,' ');
  function source(load){
    let pending;
    return ()=>pending||=load().then(people=>people
      .filter(p=>p.active!==false&&p.login_active!==false&&['office','office_admin'].includes(p.role)&&p.name?.trim())
      .map(p=>({name:p.name.trim(),key:fold(p.name)}))
      .sort((a,b)=>a.key.localeCompare(b.key))
      .filter((p,i,all)=>p.key!==all[i-1]?.key)).catch(e=>{pending=null;throw e});
  }
  function attach(input,people,saveOnPick=false){
    if(!input||input.dataset.staffOptions)return;
    const menu=document.createElement('div');
    input.dataset.staffOptions='1';
    input.autocomplete='off';
    input.removeAttribute('list');
    menu.hidden=true;menu.className='pds-owner-menu';
    menu.id='pds-owner-list-'+(++sequence);
    menu.setAttribute('role','listbox');
    menu.setAttribute('aria-label','Office staff');
    input.setAttribute('role','combobox');
    input.setAttribute('aria-autocomplete','list');
    input.setAttribute('aria-controls',menu.id);
    input.setAttribute('aria-expanded','false');
    input.after(menu);
    let choices=[],index=-1,revision=0,start=input.value;
    function close(){
      ++revision;index=-1;menu.hidden=true;menu.replaceChildren();choices=[];
      input.removeAttribute('aria-activedescendant');
      input.setAttribute('aria-expanded','false');
    }
    function pick(person){
      if(!person||!input.isConnected||input.disabled||document.body.dataset.platform!=='pds')return;
      input.value=person.name;close();
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.dispatchEvent(new Event('change',{bubbles:true}));
      close();
      if(saveOnPick)input.blur();
    }
    function move(i){
      index=(i+choices.length)%choices.length;
      Array.from(menu.children).forEach((row,j)=>row.setAttribute('aria-selected',String(index===j)));
      const current=menu.children[index];
      input.setAttribute('aria-activedescendant',current.id);
      current.scrollIntoView({block:'nearest'});
    }
    async function suggest(step=0){
      const seq=++revision,q=fold(input.value);
      let rows;
      try{rows=await people()}catch{if(seq===revision)close();return}
      if(seq!==revision||!input.isConnected||document.activeElement!==input||document.body.dataset.platform!=='pds')return;
      const words=q.split(' ');
      choices=rows.filter(p=>words.every(w=>p.key.includes(w))||
        p.key.split(' ').map(w=>w[0]).join('')===q).sort((a,b)=>Number(b.key.startsWith(q))-Number(a.key.startsWith(q)));
      index=-1;menu.replaceChildren();input.removeAttribute('aria-activedescendant');
      if(!choices.length){close();return}
      choices.forEach((person,i)=>{
        const option=document.createElement('button');
        option.type='button';option.id=menu.id+'-'+i;option.tabIndex=-1;
        option.setAttribute('role','option');option.textContent=person.name;
        option.onmousedown=e=>e.preventDefault();
        option.onclick=e=>{e.preventDefault();e.stopPropagation();pick(person)};
        menu.append(option);
      });
      input.setAttribute('aria-expanded','true');menu.hidden=false;
      if(step)move(step>0?0:choices.length-1);
    }
    input.addEventListener('focus',()=>{start=input.value;suggest()});
    input.addEventListener('input',()=>suggest());
    input.addEventListener('blur',close);
    input.addEventListener('keydown',e=>{
      if(e.isComposing)return;
      if(['ArrowDown','ArrowUp'].includes(e.key)){
        e.preventDefault();const d=e.key==='ArrowDown'?1:-1;
        if(!choices.length)suggest(d);else move(index<0&&d<0?choices.length-1:index+d);
      }else if(e.key==='Enter'&&choices.length&&(index>=0||choices.length===1)){
        e.preventDefault();e.stopImmediatePropagation();pick(choices[Math.max(0,index)]);
      }else if(e.key==='Escape'&&!menu.hidden){
        e.preventDefault();e.stopImmediatePropagation();input.value=start;
        input.dispatchEvent(new Event('input',{bubbles:true}));close();
      }
    },true);
  }
  return {source,attach};
})();
