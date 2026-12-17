(() => {
  'use strict';
  const api = '/pds/technical-documents/api/field-parts';
  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  function source(form, type) {
    if (!form) return '';
    if (type === 'invoice') return [form.parts_used, form.tech_notes].filter(Boolean).join('\n');
    const planned=(form.tech_notes||form.work_performed||'').split(/(?<=[.!?])\s+|[;\n]/).filter(line=>/\b(?:recommend\w*|needs?|should|quote|return to)\b/i.test(line));
    return [form.parts_required,form.recommendations,form.additional_recommendations,...planned].filter(Boolean).join('\n')
      || (form.form_kind==='recommendation' ? form.tech_notes||'' : '');
  }
  function sources(forms,type) {
    const lines=forms.filter(form=>type!=='invoice'||form.form_kind!=='recommendation')
      .flatMap(form=>source(form,type).split('\n')).map(line=>line.trim()).filter(Boolean);
    return [...new Set(lines)].join('\n');
  }
  function panel(host, {read, intent, select, has, fetchJSON, showUnmatched=false, compact=false, openMatches=false}) {
    const output = el('div'), state = el('small', '', 'hint'), actions = el('div', undefined, 'field-part-actions');
    host.classList.add('field-parts-review');
    state.setAttribute('role', 'status');
    output.className='field-part-results';
    const refine = el('button', 'Refine with Moses', 'btn'); refine.type='button';
    const heading=el(compact?'summary':'strong','Suggested catalog parts');
    if(compact){
      const disclosure=el('details');disclosure.className='doc-catalog-suggestions';
      actions.append(refine);disclosure.append(heading,state,output,actions);host.append(disclosure);
    }else{
      actions.append(heading,refine);host.append(actions,state,output);
    }
    let version = 0, timer;
    async function refresh(useAI = false) {
      clearTimeout(timer);
      const current = ++version, original = read().trim();
      output.replaceChildren(); host.hidden = !original;
      if (!original) return;
      if (original.length>16000) {state.textContent='Select a shorter source or search the Parts List.';return;}
      state.textContent = useAI ? 'Reviewing catalog choices…' : 'Looking in the Parts List…';
      try {
        const result = await fetchJSON(api, {method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({notes:original,intent:intent(),refine:useAI})});
        if (current !== version || original !== read().trim()) return;
        let groups = 0;
        for (const group of result.groups) {
          if(group.allowance){
            groups++;
            const part={code:'MISC',description:'Miscellaneous parts',price:group.allowance.rate,id:''};
            const box=el('div',undefined,'field-part-group');
            box.append(el('strong','Miscellaneous parts'),el('small',group.line,'field-part-evidence'));
            if(has(part,group))box.append(el('small','Already on this draft. Check the amount before saving.'));
            else if(group.allowance.large)box.append(el('small',group.allowance.reason));
            else{
              const label=el('label'),check=el('input'),add=el('button','Add $25','btn');
              check.type='checkbox';add.type='button';add.disabled=true;
              label.append(check,document.createTextNode(' One charge covers these supplies'));
              check.onchange=()=>{add.disabled=!check.checked;};
              add.onclick=()=>{if(check.checked&&version===current&&original===read().trim()&&!has(part,group)){
                add.disabled=true;select(part,group);refresh();
              }};
              box.append(label,add);
            }
            output.append(box);continue;
          }
          if (!group.options.length && !showUnmatched) continue;
          groups++;
          const box=el('div',undefined,'field-part-group');
          box.append(el('span',group.line,'field-part-evidence'));
          if (!group.options.length) box.append(el('small','No catalog match. Your wording is kept.','hint'));
          for (const part of group.options) {
            const row=el('div',undefined,'field-part-option');
            const already=has(part,group), button=el('button',already?'Added':'Add '+group.quantity+' ×','btn');
            button.type='button';button.disabled=already || !Number.isSafeInteger(group.quantity) || group.quantity<1 || group.quantity>100000;
            const words=el('span'); words.append(el('strong',part.code),el('small',part.description));
            const details=[part.manufacturer, group.match==='description'?'Check model and fit':group.match==='Moses description'?'Moses suggestion · verify fit':group.match];
            if(part.price!=null) details.push('$'+Number(part.price).toFixed(2));
            if(part.quickbooks?.length) details.push('QB · '+part.quickbooks.join(', '));
            words.append(el('small',details.filter(Boolean).join(' · '),'hint'));
            const manual=el('a','Manuals');manual.href='/pds/technical-documents?part_id='+encodeURIComponent(part.id);manual.target='_blank';manual.rel='noopener';
            button.setAttribute('aria-label',(already?'Added ':'Add ')+part.code+' for '+group.line);
            button.onclick=()=>{if(!has(part,group)){select(part,group);refresh();}};
            row.append(words,manual,button);box.append(row);
          }
          if(group.total>group.options.length)box.append(el('small','More matches in the Parts List. Add the model or finish to narrow the choices.','hint'));
          output.append(box);
        }
        if(compact)heading.textContent=groups?'Suggested catalog parts ('+groups+')':'Find catalog parts';
        if(compact && openMatches && !groups && !result.truncated)host.hidden=true;
        state.textContent=(result.truncated?'Showing the first 40 lines. ':'')+(useAI&&!result.refined?'Showing catalog matches. ':'')+(groups?'':compact?'No catalog matches in these notes.':'No material matches for this source.');
      } catch (_) {
        if (current===version) state.textContent='Parts lookup unavailable. Your notes and manual part search are still available.';
      }
    }
    refine.onclick=()=>refresh(true);
    function update() {++version;clearTimeout(timer);output.replaceChildren();host.hidden=!read().trim();state.textContent='';timer=setTimeout(()=>refresh(),350);}
    update();
    return update;
  }
  const selections=new WeakMap();
  function savedText(parts){
    const pins=selections.get(parts)||new Map();
    return parts.value.trim().split('\n').map(line=>pins.get(line)||line).join('\n');
  }
  function attachField(card,parts,notes,intent,fetchJSON){
    if(!parts)return;
    parts.rows=2;parts.style.minHeight='3rem';
    const pick=el('select');pick.className='input';pick.hidden=true;
    pick.setAttribute('aria-label','Matching catalog parts');parts.after(pick);
    const pins=new Map();selections.set(parts,pins);
    let timer,sequence=0;
    parts.oninput=()=>{
      const seq=++sequence;clearTimeout(timer);pick.hidden=true;
      const lines=parts.value.split('\n');
      for(const label of pins.keys())if(!lines.includes(label))pins.delete(label);
      const query=lines.filter(l=>l.trim()&&!pins.has(l)).join('\n');
      if(!query.trim())return;
      timer=setTimeout(async()=>{
        try{
          const data=await fetchJSON(api,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({notes:query,intent,refine:false})});
          if(seq!==sequence)return;
          pick.replaceChildren(new Option('Choose a catalog match…',''));
          const choices=[];
          for(const group of data.groups)for(const part of group.options){
            choices.push({group,part});pick.add(new Option(group.quantity+' × '+part.code+' — '+part.description,String(choices.length)));
          }
          pick.hidden=!choices.length;
          pick.onchange=()=>{
            const choice=choices[Number(pick.value)-1];if(!choice)return;
            const {part,group}=choice,lines=parts.value.split('\n');
            const index=lines.findIndex(l=>l.trim()===group.line.trim());if(index<0)return;
            const label=group.line+' · '+part.code;
            pins.set(label,group.line+' · Catalog: '+part.code+' ['+part.id+']');lines[index]=label;
            parts.value=lines.join('\n');parts.dispatchEvent(new Event('input',{bubbles:true}));
          };
        }catch{pick.hidden=true;}
      },300);
    };
  }
  window.PdsFieldParts={source,sources,panel,attachField,savedText};
})();
