window.AssistantCenters = function({fetchJSON, openChat}) {
  const stack=[];
  const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;};
  const btn=(label,click)=>{const b=node('button',label,'btn');b.type='button';b.onclick=click;return b;};
  const platform=()=>document.body.dataset.platform;
  const name=()=>platform()==='sdc'?'Jesus':'Moses';
  function closeAll(){for(const dialog of [...stack].reverse())dialog.close();}
  new MutationObserver(closeAll).observe(document.body,{attributes:true,attributeFilter:['data-platform']});
  function sheet(title){
    const dialog=node('dialog',null,'assistant-center-sheet');dialog.setAttribute('aria-label',title);
    const header=node('header'), back=btn('×',()=>dialog.close());back.setAttribute('aria-label','Close '+title);
    header.append(node('h2',title),back);
    const body=node('div',null,'assistant-center-body'),status=node('p',null,'hint');status.setAttribute('role','status');
    dialog.append(header,body,status);document.body.append(dialog);stack.push(dialog);
    dialog.onclose=()=>{const i=stack.indexOf(dialog);if(i>=0)stack.splice(i,1);dialog.remove();};
    dialog.showModal();return {dialog,body,status};
  }
  function field(form,label,value,multiline=false){
    const wrap=node('label',label),input=node(multiline?'textarea':'input');input.value=value||'';
    if(multiline)input.rows=4;wrap.append(input);form.append(wrap);return input;
  }
  function section(body,label){const item=node('section');item.append(node('h3',label));body.append(item);return item;}
  const short=path=>path.split(' / ').at(-1);
  const localDate=value=>value?new Date(value).toLocaleString():'Date not recorded';
  function link(body,path,label=short(path)){body.append(btn(label,()=>browse(path)));}
  function api(scope,method,data){
    return fetchJSON('/doorks-assistant/knowledge/'+scope+'/'+method,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  }
  function editor(path,refresh,note,idea='',suggestion=null,lead=null,practice=null){
    const scope=platform(),s=sheet(note?'Edit lesson':'Teach '+name()),form=node('div',null,'assistant-center-form');
    s.body.append(form);
    if(lead)form.append(node('p',lead.title),node('small','Suggested local test · '+lead.test));
    const words=field(form,'What should '+name()+' learn?',idea,true);words.maxLength=6000;
    let related=note?.related||[];
    const interpret=btn('Interpret idea',async()=>{
      if(!words.value.trim())return words.focus();
      interpret.disabled=true;save.disabled=true;s.status.textContent='Preparing a draft…';
      try{
        const d=await api(scope,'interpret',{words:words.value,path});
        if(!s.dialog.open||scope!==platform())return;
        if(!note&&!practice){bin.value=d.path;title.value=d.title;}
        guidance.value=d.guidance;links.value=d.related.filter(p=>p!==bin.value).join('\n');
        s.status.textContent=d.guidance.length>1200?'Shorten the guidance to 1,200 characters before saving.':d.method+' · Review the wording and bin before saving.';
      }catch(e){s.status.textContent=e.message;}finally{interpret.disabled=false;save.disabled=false;}
    });form.append(interpret);
    const bin=field(form,'Bin path',path);bin.placeholder='Business / Estimates / Pricing';bin.readOnly=!!(note||practice);
    const title=field(form,'Lesson title',note?.title||practice?.record_id||suggestion?.title||lead?.title.slice(0,150));title.readOnly=!!(note||practice);
    const guidance=field(form,'Guidance',note?.text||practice?.guidance||suggestion?.proposal,true);guidance.maxLength=1200;
    const citation=field(form,'Source URL (optional)',note?.citation||lead?.url);citation.type='url';
    const links=field(form,'Related bins · one path per line',related.join('\n'),true);
    const choose=node('select');choose.setAttribute('aria-label','Choose a related bin');
    choose.append(new Option('Choose a related bin',''));
    apiPaths();
    async function apiPaths(){
      try{
        const response=await fetchJSON('/doorks-assistant/knowledge/'+scope+'/paths');
        if(s.dialog.open)for(const p of response.paths)choose.append(new Option(p,p));
      }catch(e){if(s.dialog.open)s.status.textContent=e.message;}
    }
    form.append(choose,btn('Add connection',()=>{
      const chosen=choose.value;
      if(!chosen||chosen===bin.value)return;
      const items=new Set(links.value.split('\n').map(p=>p.trim()).filter(Boolean));items.add(chosen);
      if(items.size>8){s.status.textContent='Choose up to eight connections for this lesson.';return;}
      links.value=[...items].join('\n');choose.value='';
    }));
    const save=btn('Save reviewed lesson',async()=>{
      if(!bin.value.trim()||!title.value.trim()||!guidance.value.trim()){s.status.textContent='Enter a bin path, title and guidance.';return;}
      if(guidance.value.length>1200){s.status.textContent='Shorten the guidance to 1,200 characters.';guidance.focus();return;}
      save.disabled=true;
      try{
        const result=await api(scope,suggestion?'suggestions/'+suggestion.id+'/accept':'save',{path:bin.value,title:title.value,guidance:guidance.value,related:links.value.split('\n').map(x=>x.trim()).filter(Boolean),revision:note?.revision||'',citation:citation.value.trim()});
        if(!s.dialog.open||scope!==platform())return;
        s.dialog.close();await refresh();if(lead||suggestion||result.bin!==path)browse(result.bin);
      }catch(e){s.status.textContent=e.message;}finally{save.disabled=false;}
    });form.append(save);
  }
  function showIntake(body,initial,refresh){
    const area=section(body,'Research inbox'),form=node('form',null,'assistant-center-search');
    const input=node('input');input.type='search';input.placeholder='Filter by source or topic';input.setAttribute('aria-label',input.placeholder);
    const submit=node('button','Filter','btn');submit.type='submit';form.append(input,submit);
    const list=node('div',null,'assistant-center-inbox'),status=node('small');status.setAttribute('role','status');
    const checks=node('details');checks.append(node('summary','Feed status'));
    for(const src of initial.checks)checks.append(node('p',src.name+' · '+src.status+(src.last_success?' · '+localDate(src.last_success):'')));
    if(initial.digest?.day)area.append(node('small',initial.digest.day+' · '+initial.digest.status+' · '+initial.digest.processed+' leads processed by AI'));
    area.append(form,status,list,checks);
    let serial=0,query='';
    async function load(offset){
      const id=++serial;
      try{
        const data=await fetchJSON('/doorks-assistant/knowledge/sdc/research-intake?'+new URLSearchParams({q:query,offset:String(offset)}));
        if(id===serial&&area.isConnected)render(data);
      }catch(e){if(id===serial)status.textContent=e.message;}
    }
    function render(data){
      list.replaceChildren();
      status.textContent=data.count?(data.offset+1)+'–'+(data.offset+data.items.length)+' of '+data.count+' research leads':'No matching research leads.';
      for(const lead of data.items){
        const card=node('article'),a=node('a',lead.title);a.href=lead.url;a.target='_blank';a.rel='noopener noreferrer';
        card.append(node('small',lead.source+' · '+(lead.seed?'Starter research question':lead.published?'Published '+localDate(lead.published):'Found '+localDate(lead.seen))),a,
          node('p',lead.test),btn('Review as lesson',()=>editor(lead.path,refresh,null,[lead.title,lead.interpretation,'Suggested local test: '+lead.test].filter(Boolean).join('\n'),null,lead)));
        if(lead.interpretation)card.insertBefore(node('p',lead.interpretation),card.querySelector('button'));
        link(card,lead.path,lead.path);
        if(initial.projects.length)card.append(btn('Start a project trial',()=>{
          const trial=sheet('Start research trial'),project=node('select');project.setAttribute('aria-label','Project');
          for(const name of initial.projects)project.append(new Option(name,name));
          const start=btn('Save trial',async()=>{
            start.disabled=true;
            try{
              const result=await api('sdc','start-trial',{research_id:lead.id,project:project.value});
              if(trial.dialog.open)trial.status.textContent=result.receipt;
            }catch(e){trial.status.textContent=e.message;start.disabled=false;}
          });
          trial.body.append(node('strong',lead.title),node('p',lead.test),project,start);
        }));
        list.append(card);
      }
      if(data.offset)list.append(btn('Previous leads',()=>load(Math.max(0,data.offset-8))));
      if(data.offset+8<data.count)list.append(btn('More leads',()=>load(data.offset+8)));
    }
    form.onsubmit=e=>{e.preventDefault();query=input.value.trim();load(0);};render(initial);
  }
  function browse(path='',initialOffset=0){
    const scope=platform(),s=sheet(path?short(path):name()+' Center');
    let offset=initialOffset,serial=0,query='';
    async function refresh(){
      const id=++serial;
      try{
        const params=new URLSearchParams({path,q:query,offset:String(offset)});
        const data=await fetchJSON('/doorks-assistant/knowledge/'+scope+'/browse?'+params);
        if(!s.dialog.open||id!==serial||platform()!==scope)return;
        const body=s.body;body.replaceChildren();s.status.textContent='';
        if(path)body.append(node('small',path,'hint'));
        const search=node('form',null,'assistant-center-search'),q=node('input');q.type='search';q.placeholder='Search bins and examples';q.setAttribute('aria-label',q.placeholder);q.value=query;
        const go=node('button','Search','btn');go.type='submit';search.append(q,go);
        search.onsubmit=e=>{e.preventDefault();query=q.value.trim();offset=0;refresh();};body.append(search);
        body.append(btn('Add a lesson or bin',()=>editor(path,refresh)));
        if(query){
          const area=section(body,'Search results');
          for(const key of data.matching_bins||[])link(area,key,key);
          for(const row of data.matches||[]){area.append(btn(row.situation,()=>browse(row.bin,row.record_id?row.index:0)));area.append(node('small',row.bin,'hint'));}
          if(!area.querySelector('button'))area.append(node('p','No matching references.'));
          area.append(btn('Clear search',()=>{query='';refresh();}));return;
        }
        if(!path){
          body.append(btn('Technical bins',()=>window.activeAssistantLibrary.bins()),btn('My shortcuts',()=>window.activeAssistantLibrary.shortcuts()));
          const guide=node('details');guide.append(node('summary','How to use these bins'));
          guide.append(node('p','Search in everyday words or paste a practice ID. Open a result to see the rule, its evidence and its connections. Use “Discuss this bin” to take it into chat.'));
          guide.append(node('p',scope==='sdc'?'Open Research library to review the daily inbox. Follow a source into a bin, save a correction or start a project trial when enabled.':'Start in PDS operations for dispatch, estimates, invoices, receiving and QuickBooks handoffs. Open a practice case to review how a rule applies.'));
          body.append(guide);
        }else body.append(btn('Discuss this bin',()=>{closeAll();openChat('Open conversation bin '+path);}));
        if(data.children.length){
          const area=section(body,path?'Sub-bins':'Knowledge bins');
          for(const row of data.children)link(area,row.path,short(row.path)+'  ·  '+row.count.toLocaleString());
        }
        if(data.question)body.append(node('h3',data.question));
        if(data.manufacturer_links){
          const area=section(body,'Manufacturer documents');
          const rows=data.manufacturer_links;
          area.append(node('p',rows.total+' discovery links in the weekly index.'));
          for(const item of rows.items){const a=node('a',item.directory+' · '+item.title);a.href=item.url;a.target='_blank';a.rel='noopener noreferrer';area.append(a);}
        }
        if(data.guidance){body.append(node('p',data.guidance));body.append(node('p','Check '+data.evidence+'.','hint'));}
        if(data.source){
          const area=section(body,'Source and application'),source=data.source;
          if(source.kind)area.append(node('small',source.kind+' · Source checked '+source.checked));
          const anchor=node('a',source.title);anchor.href=source.url;anchor.target='_blank';anchor.rel='noopener noreferrer';area.append(anchor);
          for(const [label,key] of (data.question?[['Finding','finding'],['Local test','test']]:[['Finding','finding'],['Use here','apply'],['Test','test']])){
            const p=node('p');p.append(node('strong',label+' · '),document.createTextNode(source[key]));area.append(p);
          }
        }
        if(data.generated_count)body.append(node('small','1 working reference · '+data.generated_count.toLocaleString()+' generated practice cases'));
        if(data.test&&!data.source)body.append(node('p','Local test · '+data.test));
        if(data.connections?.length){
          const area=section(body,'Connected bins');
          for(const item of data.connections){link(area,item.path,item.path);area.append(node('small',item.reason));}
          const chooser=node('select');chooser.setAttribute('aria-label','Destination bin');
          chooser.append(new Option('Choose a destination bin',''));
          for(const dest of data.destinations)chooser.append(new Option(dest,dest));
          const result=node('div');result.setAttribute('aria-live','polite');
          area.append(chooser,btn('Trace connection',async()=>{
            const destination=chooser.value;if(!destination)return chooser.focus();
            try{
              const params=new URLSearchParams({start:path,destination});
              const route=await fetchJSON('/doorks-assistant/knowledge/'+scope+'/route?'+params);
              if(!s.dialog.open||chooser.value!==destination)return;
              result.replaceChildren();
              if(!route.steps.length)result.append(node('p','No saved connection between these bins.'));
              for(const step of route.steps){link(result,step.path,step.path);result.append(node('small',step.reason));}
            }catch(e){s.status.textContent=e.message;}
          }),result);
        }
        if(data.intake)showIntake(body,data.intake,refresh);
        if(data.notes.length){
          const area=section(body,'Saved lessons');
          for(const note of data.notes){
            const block=node('article');block.append(node('strong',note.title),node('p',note.text),node('small',note.scope.toUpperCase()+' · '+(note.by||'Earlier entry')+' · '+localDate(note.at)));
            if(note.technical_node)block.append(btn('Open connected technical bin',()=>window.activeAssistantLibrary.bins(note.technical_node)));
            if(note.citation){const a=node('a','View source');a.href=note.citation;a.target='_blank';a.rel='noopener noreferrer';block.append(a);}
            if(note.scope===scope)block.append(btn('Edit lesson',()=>editor(path,refresh,note)));
            block.append(btn('History',()=>{
              const log=sheet(note.title+' history');
              for(const revision of [note,...[...(note.history||[])].reverse()]){
                const row=node('article');row.append(node('strong',localDate(revision.at)),node('small',[revision.by,revision.source,revision.path].filter(Boolean).join(' · ')),node('p',revision.text));
                if(revision.citation)row.append(node('small',revision.citation));
                if(revision.related?.length)row.append(node('small',revision.related.join(' · ')));log.body.append(row);
              }
            }));area.append(block);
          }
        }
        if(data.examples?.length){
          const area=section(body,'Practice and references');
          for(const row of data.examples){
            const d=node('details');d.append(node('summary',row.situation),node('p',row.guidance),node('small',[row.kind,row.record_id].filter(Boolean).join(' · ')));
            if(row.record_id){
              const existing=data.notes.find(n=>n.title===row.record_id&&n.scope===scope);
              d.append(btn('Correct this case',()=>editor(path,refresh,existing,'',null,null,row)),
                btn('Open case in chat',()=>{closeAll();openChat('Search the bins for '+row.record_id);}));
            }
            area.append(d);
          }
          area.append(node('small',(offset+1)+'–'+(offset+data.examples.length)+' of '+data.count.toLocaleString()));
          if(data.generated_count){
            const jump=node('input');jump.type='number';jump.min=1;jump.max=data.count;jump.placeholder='Case number';jump.setAttribute('aria-label','Practice case number');
            area.append(jump,btn('Open case',()=>{const n=Number(jump.value);if(Number.isInteger(n)&&n>=1&&n<=data.count){offset=n-1;refresh();}}));
          }
          if(offset>0)area.append(btn('Previous',()=>{offset=Math.max(0,offset-5);refresh();}));
          if(offset+5<data.count)area.append(btn('Next',()=>{offset+=5;refresh();}));
        }
        if(data.pending?.length){
          const area=section(body,'Lessons awaiting approval');
          for(const row of data.pending){
            const block=node('article');block.append(node('strong',row.title),node('p',row.proposal),node('small',row.path+' · '+row.source+' · '+localDate(row.created)));
            block.append(btn('Review lesson',()=>editor(row.path,refresh,null,row.proposal,row)),
              btn('Dismiss',async()=>{try{await api(scope,'suggestions/'+row.id+'/dismiss',{});refresh();}catch(e){s.status.textContent=e.message;}}));
            area.append(block);
          }
        }
        if(data.reviewed?.length){const log=node('details');log.append(node('summary','Suggestion history'));
          for(const row of data.reviewed)log.append(node('p',row.title+' · '+row.status+' · '+row.by+' · '+localDate(row.reviewed)));body.append(log);}
        if(data.suggestions){
          const area=section(body,'Improvement suggestions');
          if(!data.suggestions.length)area.append(node('p','No recurring issues have been flagged yet.'));
          for(const row of data.suggestions){
            const block=node('article');block.append(node('strong',row.title),node('p',row.proposal),node('small',row.evidence||row.count+' observed corrections'));
            block.append(btn('Draft lesson',()=>editor('',refresh,null,row.proposal)));
            if(scope==='sdc')block.append(btn('Prepare code change',()=>{closeAll();openChat(row.command||'Propose code change for doorks: '+row.proposal+' Add a regression test for this issue.');}));
            area.append(block);
          }
        }
        if(data.snapshot){
          const sectionMove=section(body,'Move or rename this bin'),dest=field(sectionMove,'New path',path);
          sectionMove.append(btn('Move bin and sub-bins',async()=>{
            try{const changed=await api(scope,'move',{path,destination:dest.value,snapshot:data.snapshot});if(!s.dialog.open)return;closeAll();browse();browse(changed.path);}
            catch(e){s.status.textContent=e.message;}
          }));
        }
      }catch(e){if(id===serial)s.status.textContent=e.message;}
    }
    refresh();
  }
  return {open:browse};
};
