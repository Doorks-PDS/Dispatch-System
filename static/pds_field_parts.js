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
    return [form.parts_required, form.recommendations, form.additional_recommendations].filter(Boolean).join('\n')
      || [form.parts_used, form.tech_notes].filter(Boolean).join('\n');
  }
  function panel(host, {read, intent, select, has, fetchJSON, showUnmatched=false, compact=false}) {
    const output = el('div'), state = el('small', '', 'hint'), actions = el('div', undefined, 'field-part-actions');
    host.classList.add('field-parts-review');
    state.setAttribute('role', 'status');
    const refine = el('button', 'Refine with Moses', 'btn'); refine.type='button';
    const heading=el(compact?'summary':'strong','Catalog suggestions');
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
          if (!group.options.length && !showUnmatched) continue;
          groups++;
          const box=el('div',undefined,'field-part-group');
          box.append(el('span',group.line,'field-part-evidence'));
          if (!group.options.length) box.append(el('small','No catalog match. Your wording is kept.','hint'));
          for (const part of group.options) {
            const row=el('div',undefined,'field-part-option');
            const already=has(part,group), button=el('button',already?'✓ Selected':'✓ Select','btn');
            button.type='button';button.disabled=already || !Number.isSafeInteger(group.quantity) || group.quantity<1 || group.quantity>100000;
            const words=el('span'); words.append(el('strong',part.code),el('small',part.description));
            const details=[part.manufacturer, group.match==='description'?'Check model and fit':group.match==='Moses description'?'Moses suggestion · verify fit':group.match];
            if(part.price!=null) details.push('$'+Number(part.price).toFixed(2));
            if(part.quickbooks?.length) details.push('QB · '+part.quickbooks.join(', '));
            words.append(el('small',details.filter(Boolean).join(' · '),'hint'));
            const manual=el('a','Manuals');manual.href='/pds/technical-documents?part_id='+encodeURIComponent(part.id);manual.target='_blank';manual.rel='noopener';
            button.setAttribute('aria-label',(already?'Selected ':'Select ')+part.code+' for '+group.line);
            button.onclick=()=>{if(!has(part,group)){select(part,group);refresh();}};
            row.append(words,manual,button);box.append(row);
          }
          if(group.total>group.options.length)box.append(el('small','More matches in the Parts List. Add the model or finish to narrow the choices.','hint'));
          output.append(box);
        }
        if(compact)heading.textContent=groups?'Catalog suggestions ('+groups+')':'Find suggestions with Moses';
        state.textContent=(result.truncated?'Showing the first 40 lines. ':'')+(useAI&&!result.refined?'Showing catalog matches. ':'')+(groups?'Choose the exact part and check the quantity.':compact?'No catalog matches in these notes.':'No material matches for this source.');
      } catch (_) {
        if (current===version) state.textContent='Parts lookup unavailable. Your notes and manual part search are still available.';
      }
    }
    refine.onclick=()=>refresh(true);
    function update() {++version;clearTimeout(timer);output.replaceChildren();host.hidden=!read().trim();state.textContent='';timer=setTimeout(()=>refresh(),350);}
    update();
    return update;
  }
  function attachField(card, parts, notes, intent, fetchJSON) {
    if (!parts) return;
    const host=el('div');parts.after(host);
    const read=()=>[parts.value,notes?.value].filter(Boolean).join('\n');
    const update=panel(host,{read,intent:()=>intent,fetchJSON,showUnmatched:true,
      has:(p,g)=>g.line.endsWith('['+p.id+']') || parts.value.split('\n').some(l=>l.startsWith(g.line+' · Catalog:')&&l.endsWith('['+p.id+']')),
      select:(p,g)=>{
        const clean=g.line.replace(/\s*· Catalog: [^\n]+ \[[^\]]+\]$/,'');
        const entry=clean+' · Catalog: '+p.code+' ['+p.id+']';
        const lines=parts.value.split('\n'), index=lines.findIndex(l=>l.trim()===g.line||l.trim().startsWith(clean+' · Catalog:'));
        if(index>=0) lines[index]=entry;else lines.push(entry);
        parts.value=lines.filter((l,i)=>i||l).join('\n');parts.dispatchEvent(new Event('input',{bubbles:true}));
      }});
    parts.addEventListener('input',update); notes?.addEventListener('input',update);
  }
  window.PdsFieldParts={source,panel,attachField};
})();
