window.PDSOperations = (() => {
  const el=(tag,text='')=>Object.assign(document.createElement(tag),{textContent:text});
  const button=(label,fn)=>Object.assign(el('button',label),{type:'button',className:'btn',onclick:fn});
  const api=async(path,method='GET',data)=>{
    const response=await fetch(path,{method,credentials:'same-origin',cache:'no-store',headers:data?{'Content-Type':'application/json'}:{},body:data?JSON.stringify(data):undefined});
    const result=await response.json();if(!response.ok)throw Error(Array.isArray(result.detail)?result.detail.map(e=>e.msg).join(' · '):result.detail||'Could not save changes.');return result;
  };
  function panel(title,canClose=()=>true){
    const dlg=el('dialog');dlg.className='ops-editor';dlg.setAttribute('aria-label',title);
    const head=el('header');head.append(el('h2',title),button('Close',()=>{if(canClose())dlg.close()}));
    dlg.oncancel=event=>{if(!canClose())event.preventDefault()};
    const body=el('section'),info=el('p');info.setAttribute('role','status');dlg.append(head,body,info);
    document.body.append(dlg);dlg.onclose=()=>dlg.remove();dlg.showModal();return {body,info,dlg};
  }
  const scope=()=>document.body.dataset.platform;
  // Reorder only the controls already rendered for the signed-in user.
  const loads=new Map();
  function load(platform){if(!loads.has(platform))loads.set(platform,api('/platform-layout/'+platform).catch(e=>{loads.delete(platform);throw e}));return loads.get(platform)}
  function apply(host,group,platform,entries){
    if(!['pds','sdc'].includes(platform))return;
    const controls=[...host.children];
    const items=entries.map((entry,i)=>({key:entry.label,display:entry.displayLabel||entry.label,node:controls[i],title:controls[i]?.querySelector(':scope > span:first-child > span:last-child')}));
    const boards=el("div");boards.className="ops-boards";
    async function update(){
      const data=await load(platform);if(scope()!==platform)return;
      const layout=data.layout[group]||{};host.classList.toggle('ops-compact',layout.density==='compact');
      const saved=new Map((layout.cards||[]).map((c,i)=>[c.key,{...c,index:i}]));
      const ordered=[...items].sort((a,b)=>(saved.get(a.key)?.index??100)-(saved.get(b.key)?.index??100));
      for(const {key,display,node,title} of ordered){if(!node)continue;const card=saved.get(key);node.hidden=!!card?.hidden;
        if(title)title.textContent=card?.label||display;else if(!node.children.length)node.textContent=card?.label||display;
        host.append(node);}
      boards.replaceChildren();
      for(const board of layout.boards||[]){
        const modules=board.cards.filter(c=>!c.hidden&&items.some(i=>i.key===c.key&&i.node));
        if(!modules.length)continue;
        const open=button(board.name,()=>{
          const sheet=panel(board.name),grid=el('div');grid.className='ops-preview';
          for(const c of modules){const item=items.find(i=>i.key===c.key);grid.append(button(c.label||item.display,()=>{sheet.dlg.close();if(scope()===platform && host.isConnected)item.node.click()}));}
          sheet.body.append(grid);
        });boards.append(open);
      }
      if(boards.childElementCount)host.after(boards);else boards.remove();

    }
    host.classList.add('ops-layout-host');host._layoutUpdate=()=>update().catch(()=>{});
    host._layoutUpdate();
  }
  function navigation(host,group,platform){
    if(!host)return;
    const nodes=[...host.children].filter(node=>node.dataset.layoutKey);
    nodes.forEach((node,i)=>{node.dataset.layoutOrder??=String(i)});
    nodes.sort((a,b)=>Number(a.dataset.layoutOrder)-Number(b.dataset.layoutOrder));
    const slots=nodes.map(node=>{
      if(!node._opsSlot){node._opsSlot=document.createComment('Navigation item');node.before(node._opsSlot);}
      return node._opsSlot;
    });
    let boards=host.nextElementSibling;
    if(!boards?.classList.contains('ops-nav-pages')){boards=el('div');boards.className='ops-nav-pages';host.after(boards);}
    async function update(){
      const data=await load(platform);
      if(scope()!==platform || !host.isConnected)return;
      const page=data.layout[group]||{}, saved=new Map((page.cards||[]).map((card,i)=>[card.key,{...card,i}]));
      host.classList.toggle('ops-compact',page.density==='compact');
      const ordered=[...nodes].sort((a,b)=>(saved.get(a.dataset.layoutKey)?.i??100)-(saved.get(b.dataset.layoutKey)?.i??100));
      for(const [index,node] of ordered.entries()){
        const key=node.dataset.layoutKey,card=saved.get(key);
        if(slots[index].nextSibling!==node)slots[index].after(node);
        node.classList.toggle('ops-nav-hidden',!!card?.hidden);

        const label=node.querySelector(':scope > span:first-child')||node;
        label.textContent=card?.label||key;
      }
      boards.replaceChildren();
      for(const board of page.boards||[]){
        const allowed=board.cards.filter(card=>!card.hidden && nodes.some(node=>node.dataset.layoutKey===card.key && !node.hidden && node.style.display!=='none'));
        if(!allowed.length)continue;
        boards.append(button(board.name,()=>{
          const sheet=panel(board.name);
          for(const card of allowed)sheet.body.append(button(card.label||card.key,()=>{
            sheet.dlg.close();
            const node=nodes.find(n=>n.dataset.layoutKey===card.key);
            if(scope()===platform && node.isConnected && !node.hidden && node.style.display!=='none')node.click();
          }));
        }));
      }
    }
    host.classList.add('ops-layout-host');host._layoutUpdate=()=>update().catch(()=>{});host._layoutUpdate();
  }
  function sections(host,platform,group,items){
    const parts=items.filter(item=>item.node && item.title);
    if(!host || !parts.length)return;
    const pages=host._opsPages||el('div');pages.className='ops-nav-pages';host._opsPages=pages;
    async function update(){
      const data=await load(platform);
      if(scope()!==platform || !host.isConnected)return;
      const layout=data.layout[group]||{}, cards=new Map((layout.cards||[]).map((c,i)=>[c.key,{...c,i}]));
      const anchor=[...host.children].find(node=>node!==pages && !parts.some(p=>p.node===node))||null;
      const ordered=[...parts].sort((a,b)=>(cards.get(a.key)?.i??100)-(cards.get(b.key)?.i??100));
      host.classList.toggle('ops-compact',layout.density==='compact');
      for(const part of ordered){
        const card=cards.get(part.key);
        part.node.classList.toggle('ops-nav-hidden',!!card?.hidden);
        part.title.textContent=card?.label||part.original;
        host.insertBefore(part.node,anchor);
      }
      pages.replaceChildren();
      for(const board of layout.boards||[]){
        const entries=board.cards.filter(c=>!c.hidden && parts.some(p=>p.key===c.key && !p.node.hidden && p.node.style.display!=='none'));
        if(entries.length)pages.append(button(board.name,()=>{
          const sheet=panel(board.name);
          for(const c of entries)sheet.body.append(button(c.label||c.key,()=>{
            const part=parts.find(p=>p.key===c.key);
            sheet.dlg.close();
            if(!part.node.isConnected || scope()!==platform || part.node.classList.contains('ops-nav-hidden'))return;
            part.node.scrollIntoView({block:'start'});part.title.tabIndex=-1;part.title.focus({preventScroll:true});
          }));
        }));
      }
      if(pages.childElementCount)host.insertBefore(pages,anchor);else pages.remove();
    }
    for(const item of parts){item.title.dataset.layoutOriginal??=item.title.textContent;item.original=item.title.dataset.layoutOriginal;}
    host.classList.add('ops-layout-host');host._layoutUpdate=()=>update().catch(()=>{});host._layoutUpdate();
  }
  const preferenceLabels={
    ask_availability:'Ask for availability first',
    lead_days:'Scheduling lead time (days)',
    prefers_mornings:'Prefer morning windows',
    adapt_style:'Use learned office reply style',
    greeting:'Greeting',
    request_phrase:'Request wording',
    closing:'Sign-off'
  };
  const preferenceChoices={greeting:['Hello','Hi','Hey'],request_phrase:['Could you','Can you'],closing:['Thank you','Thanks']};
  function describe(snapshot,base){
    if(base.endsWith('/preferences')){
      const list=el('ul');
      for(const [key,label] of Object.entries(preferenceLabels)){
        const value=snapshot[key];
        list.append(el('li',label+' · '+(typeof value==='boolean'?(value?'On':'Off'):value==='auto'?'Automatic':value)));
      }
      return list;
    }
    if(base==='/receipts/categories'){const list=el('ul');for(const name of snapshot.categories)list.append(el('li',name));return list}
    if(base==='/pricing/settings'){
      const list=el('ul');
      for(const [key,label] of Object.entries({trip:'Trip charge',fuel:'Fuel surcharge',labor:'Single technician labor',crew_labor:'Crew labor',tax:'Sales tax',default_terms:'Default terms',billing_terms:'Billing terms',tax_cities:'City rates',document_flags:'Estimate reminders'})){
        const value=snapshot[key];let text=value;
        if(key==='tax_cities')text=(value||[]).map(r=>r.city+' '+r.rate+'%').join(', ');
        if(key==='billing_terms')text=(value||[]).join(', ');
        if(key==='document_flags')text=Object.entries(value||{}).map(([k,v])=>k.replaceAll('_',' ')+' '+(v??'Off')).join(', ');
        list.append(el('li',label+' · '+text));
      }return list;
    }
    if(base.includes('/technicians/')){
      const lines=el('ul');for(const [k,v] of Object.entries(snapshot)){
        const text=k==='ratings'?Object.entries(v).map(([skill,n])=>skill+' '+n+'/10').join(', '):Array.isArray(v)?v.join(', '):v;
        if(text!=='')lines.append(el('li',k.replaceAll('_',' ')+' · '+text));
      }if(!lines.childElementCount)lines.append(el('li','Use company crew defaults'));return lines;
    }
    const list=el('ul');
    if(!Object.keys(snapshot).length)list.append(el('li','Original hub layouts'));
    for(const [key,v] of Object.entries(snapshot)){
      if(v&&typeof v==='object'){
        list.append(el('li',key+' · '+(v.density||'standard')+' · '+(v.cards||[]).filter(c=>!c.hidden).map(c=>c.label||c.key).join(', ')));
        for(const board of v.boards||[])list.append(el('li',board.name+' · '+board.cards.filter(c=>!c.hidden).map(c=>c.label||c.key).join(', ')));
      }else{
        const field=Object.values(fields).flat().find(f=>f[0]===key);list.append(el('li',(field?.[1]||key)+' · '+(typeof v==='boolean'?(v?'On':'Off'):v)));
      }
    }return list;
  }
  async function revisions(body,base,revision,reload,info,requested,canRestore=()=>true){
    const details=el('details');details.append(el('summary','Version history & restore'));body.append(details);
    details.ontoggle=async()=>{
      if(!details.open||details.children.length>1)return;
      try{
        const data=await api(base+'/history');const pick=el('select');pick.setAttribute('aria-label','Revision to restore');
        for(const r of data.items.filter(r=>r.revision!==revision))pick.append(new Option(r.revision===0?'Original defaults':'Version '+r.revision+' · '+r.actor+' · '+new Date(r.saved_at).toLocaleString(),r.revision));
        if(!pick.length){details.append(el('p','No earlier version.'));return}
        if(requested!==undefined)pick.value=String(requested);
        const preview=el('div'),restore=button('Restore selected version',async()=>{
          if(!canRestore())return;
          restore.disabled=true;try{await api(base+'/revert','POST',{revision,restore:Number(pick.value)});await reload();info.textContent='Restored as a new version.'}
          catch(e){info.textContent=e.message}finally{restore.disabled=false}
        });
        const previewVersion=async()=>{const id=pick.value;restore.disabled=true;preview.replaceChildren();
          try{const result=await api(base+'/history/'+id);if(id!==pick.value)return;preview.append(describe(result.data,base));restore.disabled=false}catch(e){info.textContent=e.message}};
        pick.onchange=previewVersion;
        details.append(el('p',base.endsWith('/preferences')?'Restore these draft preferences for this workspace.':base.includes('platform-layout')?'Restore navigation, workspace sections and custom pages to this version.':base.includes('/technicians/')?'Restore this employee’s crew profile.':base==='/receipts/categories'?'Restore category choices for future receipts.':base==='/pricing/settings'?'Restore billing rates, terms, sales tax and reminders to this version.':'Restore scheduling and purchasing rules to this version.'),pick,preview,restore);
        await previewVersion();
      }catch(e){info.textContent=e.message}
    };
    if(requested!==undefined)details.open=true;
  }
  async function preferences(platform=scope(),proposal){
    if(!['pds','sdc'].includes(platform)||platform!==scope())return;
    const base='/platform-layout/'+platform+'/preferences';
    let dirty=()=>false, saving=false;
    const discard=()=>!saving&&(!dirty()||confirm('Discard unsaved draft preferences?'));
    const {dlg,body,info}=panel('Draft preferences',discard);
    async function reload(saved){
      const data=saved||await api(base);
      if(!dlg.open||scope()!==platform)return;
      const current=proposal?.revision===data.revision;
      const restore=current?proposal.restore:undefined;
      const values=current?{...data.values,...proposal.values}:data.values;
      if(proposal)info.textContent=!current?'Preferences have changed. Showing the current saved version.':
        restore!==undefined?'Review the earlier version before restoring.':'Review the proposed changes before saving.';
      proposal=null;
      const form=el('form');form.className='ops-rule-form';
      const inputs={},timing=el('small');
      form.append(el('h3','Scheduling suggestions'));
      for(const [key,text] of Object.entries(preferenceLabels)){
        if(key==='adapt_style')form.append(timing,el('h3','Customer reply wording'));
        const choices=preferenceChoices[key],label=el('label',text),input=el(choices?'select':'input');input.name=key;
        if(choices){
          input.append(new Option('Automatic','auto'));
          for(const choice of choices)input.append(new Option(choice,choice));
          input.value=values[key]||'auto';
        }else if(key==='lead_days'){
          Object.assign(input,{type:'number',min:1,max:14,step:1,required:true,value:values[key]});
        }else{
          input.type='checkbox';input.checked=values[key];
        }
        label.append(input);form.append(label);inputs[key]=input;
        if(key==='adapt_style')form.append(el('small','Automatic uses the standard wording or, when enabled, patterns from office replies. Your selections below take priority.'));
      }
      const read=()=>Object.fromEntries(Object.entries(inputs).map(([key,input])=>[key,input.type==='number'?input.valueAsNumber:input.type==='checkbox'?input.checked:input.value]));
      dirty=()=>Object.entries(read()).some(([key,value])=>value!==data.values[key]);
      const sample=el('p');sample.style.whiteSpace='pre-line';sample.setAttribute('aria-live','polite');
      const preview=()=>{
        const v=read(),automatic=(key,fallback)=>v[key]==='auto'?fallback:v[key];
        timing.textContent=v.ask_availability?
          'When no time was given, ask for a couple of options. Lead time and morning preferences are saved for when this is off.':
          'When no time was given, suggest a flexible window 1 to 14 days out. The office still confirms the visit.';
        sample.textContent=automatic('greeting','Hello')+',\n\n'+automatic('request_phrase','Could you')+
          (v.ask_availability?' share a couple of days and time windows that work for you?':' confirm the site address?')+
          '\n\n'+automatic('closing','Thank you')+',';
      };
      form.oninput=preview;preview();
      form.append(el('strong','Example wording'),sample,
        el('small','Automatic wording can vary. To undo a saved change, open Version history & restore.'));
      const save=button('Save preferences',()=>{});save.type='submit';save.classList.add('btn-orange');
      form.append(save);
      body.replaceChildren(el('p','These settings guide '+(platform==='pds'?'Moses':'Atlas')+' in future '+platform.toUpperCase()+' drafts. Saving never sends a message or books a visit.'),form);
      form.onsubmit=async event=>{
        event.preventDefault();
        if(saving||scope()!==platform||!form.reportValidity())return;
        const values=read();
        saving=true;body.inert=true;info.textContent='Saving preferences…';
        try{
          const saved=await api(base,'PUT',{revision:data.revision,values});
          await reload(saved);info.textContent='Preferences saved for this workspace.';
        }catch(error){info.textContent=error.message}
        finally{saving=false;body.inert=false}
      };
      revisions(body,base,data.revision,reload,info,restore,()=>scope()===platform&&discard());
      if(restore!==undefined)body.querySelector('summary')?.scrollIntoView({block:'start'});
    }
    try{await reload()}catch(error){info.textContent=error.message}
  }

  const tabGroup='Workspace tabs';
  function tabs(side,platform,tools,admin){
    side.querySelector(':scope > .ops-workspace-tabs')?.remove();
    if(!admin())return;
    const host=el('section');host.hidden=true;
    host.className='ops-workspace-tabs ops-layout-host panel';host.dataset.workspace=platform;side.append(host);
    const active=()=>host.isConnected && scope()===platform && admin();
    const update=async()=>{
      const data=await load(platform);
      if(!active())return;
      const section=data.layout[tabGroup],boards=section?.boards||[];
      host.replaceChildren();host.hidden=true;
      if(!boards.length || !data.pages[tabGroup])return;
      const title=el('div',tabGroup);title.className='panel-hd static';
      const links=el('div');links.className='panel-bd';
      for(const board of boards){
        const allowed=board.cards.filter(c=>!c.hidden && Object.hasOwn(tools,c.key));
        if(!allowed.length)continue;
        const open=button(board.name,()=>{
          if(!active())return;
          const sheet=panel(board.name),grid=el('div');
          grid.className='ops-preview'+(section.density==='compact'?' ops-compact':'');
          for(const c of allowed){
            const launch=button(c.label||c.key,()=>{
              sheet.dlg.close();
              if(active() && links.isConnected)tools[c.key]();
            });
            if(c.label && c.label!==c.key)launch.append(el('small',c.key));
            grid.append(launch);
          }
          sheet.body.append(grid,button('Edit tab',()=>{
            sheet.dlg.close();
            if(active())editor(platform,{group:tabGroup,tabName:board.name});
          }));
        });
        open.className=platform==='sdc'?'doorks-side-link':'navbtn';
        open.dataset.workspaceTab=board.name;
        open.setAttribute('aria-haspopup','dialog');links.append(open);
      }
      if(links.children.length){host.append(title,links);host.hidden=false;}
    };
    host._layoutUpdate=()=>update().catch(()=>{});host._layoutUpdate();
  }
  async function editor(platform=scope(),instruction={}){
    if(platform!==scope())return;
    if(instruction.group===tabGroup && instruction.open_tab){
      const host=[...document.querySelectorAll('.ops-workspace-tabs')].find(h=>h.dataset.workspace===platform);
      if(host){
        loads.delete(platform);await host._layoutUpdate();
        if(!host.isConnected || platform!==scope())return;
        const tab=[...host.querySelectorAll('button[data-workspace-tab]')].find(b=>b.dataset.workspaceTab===instruction.open_tab);
        if(tab){tab.click();return;}
      }
    }
    const {body,info}=panel('Platform Editor'),base='/platform-layout/'+platform;
    let group=instruction.group||"Office Flow",phone=false,boardIndex=-1,draft,data;
    const clone=obj=>JSON.parse(JSON.stringify(obj));
    const defaults=()=>({density:'standard',cards:data.pages[group].map(key=>({key,label:'',hidden:false})),boards:[]});
    const normal=page=>{
      const allowed=data.pages[group];
      const normalized=arr=>(arr||[]).filter(c=>allowed.includes(c.key)).map(c=>({key:c.key,label:String(c.label||'').slice(0,60),hidden:!!c.hidden}));
      const cards=normalized(page?.cards);
      for(const key of allowed)if(!cards.some(c=>c.key===key))cards.push({key,label:'',hidden:false});
      return {cards,density:page?.density==='compact'?'compact':'standard',boards:(page?.boards||[]).map(b=>({name:b.name,cards:normalized(b.cards)}))};
    };
    function draw(){
      body.replaceChildren();const tools=el('div');tools.className='ops-toolbar';
      const select=el('select');select.setAttribute('aria-label','Workspace section');
      for(const name of Object.keys(data.pages))select.append(new Option(name,name));select.value=group;
      function openSection(name,board=-1,key){
        if(name!==group){
          if(JSON.stringify(draft)!==JSON.stringify(normal(data.layout[group]))&&!confirm('Discard unpublished changes to '+group+'?')){select.value=group;return;}
          group=name;draft=normal(data.layout[group]);
        }
        boardIndex=board;draw();
        const target=key&&[...body.querySelectorAll('.ops-card-list input')].find(input=>input.getAttribute('aria-label')==='Label for '+key);
        (target||body.querySelector('select[aria-label="Page to edit"]')).focus();
      }
      select.onchange=()=>openSection(select.value);

      const search=el('input');search.type='search';search.placeholder='Find a section, page or card';
      search.setAttribute('aria-label',search.placeholder);search.style.flex='1 1 100%';
      const picker=el('select');picker.setAttribute('aria-label','Matching sections, pages and cards');
      const find=el('form');find.className='ops-toolbar';
      const go=button('Go to match',()=>{});go.type='submit';
      const count=el('small');count.setAttribute('role','status');
      const results=el('div');results.className='ops-toolbar';results.style.width='100%';picker.style.flex='1 1 12rem';
      const matches=[];
      search.oninput=()=>{
        const words=search.value.toLowerCase().trim().split(/\s+/);
        matches.length=0;picker.replaceChildren();
        if(!words[0]){results.remove();return;}
        function add(name,board,path,card){
          const label=[...path,card?.label||card?.key].filter(Boolean).join(' · ');
          const text=(label+' '+(card?.key||'')).toLowerCase();
          if(!words.every(word=>text.includes(word)))return;
          picker.append(new Option(label,matches.length));matches.push([name,board,card?.key]);
        }
        for(const [name,allowed] of Object.entries(data.pages)){
          const layout=name===group?draft:data.layout[name]||{};
          add(name,-1,[name]);
          for(const key of allowed)add(name,-1,[name],layout.cards?.find(c=>c.key===key)||{key});
          (layout.boards||[]).forEach((board,i)=>{
            add(name,i,[name,board.name]);
            for(const card of board.cards)if(allowed.includes(card.key))add(name,i,[name,board.name],card);
          });
        }
        count.textContent=matches.length?(matches.length===1?'1 match':matches.length+' matches'):'No matches. Try a shorter name.';
        results.replaceChildren(count);if(matches.length)results.append(picker,go);find.append(results);
      };
      find.onsubmit=event=>{event.preventDefault();const match=matches[picker.selectedIndex];if(match)openSection(...match)};
      find.append(search);body.append(find);
      const page=el('select');page.setAttribute('aria-label','Page to edit');page.append(new Option('Section layout',-1));
      draft.boards.forEach((b,i)=>page.append(new Option(b.name,i)));page.value=boardIndex;page.onchange=()=>{boardIndex=Number(page.value);draw()};
      const sectionLabel=el('label','Workspace section '),pageLabel=el('label','Page ');
      sectionLabel.append(select);pageLabel.append(page);tools.append(sectionLabel,pageLabel);body.append(tools);
      if(data.pages[tabGroup] && group!==tabGroup){
        const quick=button('Workspace tabs',()=>openSection(tabGroup));
        quick.classList.add('ops-tab-link');tools.append(quick);
      }
      const custom=group===tabGroup;
      if(custom){
        const box=el('section');box.className='ops-tab-intro';
        box.append(el('strong','Office admin shortcuts'),
          el('p','Combine tools from different hubs on one sidebar tab. The original tools and their access rules stay in place.'));
        if(boardIndex<0){
          box.append(el('strong','Start from a template'));
          for(const [title,keys] of Object.entries(data.tab_templates||{})){
            const item=button(title,()=>{
              if(draft.boards.length>=12){info.textContent='Edit an existing tab. This workspace already has twelve.';return;}
              let name=title,n=2;
              while(draft.boards.some(b=>b.name.trim().toLowerCase()===name.toLowerCase()))name=title+' '+n++;
              draft.boards.push({name,cards:keys.map(key=>({key,label:'',hidden:false}))});
              boardIndex=draft.boards.length-1;draw();
            });
            item.append(el('small',keys.join(' · ')));box.append(item);
          }
          if(draft.boards.length)box.append(el('strong','Your sidebar tabs'));
          draft.boards.forEach((b,i)=>{
            const saved=button(b.name,()=>openSection(group,i));
            saved.append(el('small',b.cards.filter(c=>!c.hidden).map(c=>c.label||c.key).join(' · ')));box.append(saved);
          });
        }
        body.append(box);
      }
      const bar=el('div');bar.className='ops-toolbar';
      const copy=button('Copy as new page',()=>{if(draft.boards.length>=12){info.textContent='Each section supports twelve custom pages.';return}
        const source=boardIndex>=0?draft.boards[boardIndex]:{name:group,cards:draft.cards};
        let name=source.name.slice(0,48)+' copy',idx=2;while(draft.boards.some(b=>b.name===name))name=source.name.slice(0,48)+' copy '+idx++;
        draft.boards.push({name,cards:clone(source.cards)});boardIndex=draft.boards.length-1;draw();});
      if(!custom || boardIndex>=0)bar.append(copy);
      bar.append(button(custom?'New blank tab':'New blank page',()=>{
        if(draft.boards.length>=12){info.textContent='Each section supports twelve custom pages.';return;}
        const label=custom?'New tab':'New page';let name=label,number=2;
        while(draft.boards.some(b=>b.name===name))name=label+' '+number++;
        draft.boards.push({name,cards:[]});boardIndex=draft.boards.length-1;draw();
      }));
      if(boardIndex>=0){
        const name=el('input');name.maxLength=60;name.setAttribute('aria-label','Custom page name');name.value=draft.boards[boardIndex].name;
        name.oninput=()=>{draft.boards[boardIndex].name=name.value;page.selectedOptions[0].textContent=name.value};
        if(custom && draft.boards.length>1){
          for(const step of [-1,1]){
            const move=button(step<0?'Move tab up':'Move tab down',()=>{
              const next=boardIndex+step;
              [draft.boards[boardIndex],draft.boards[next]]=[draft.boards[next],draft.boards[boardIndex]];
              boardIndex=next;draw();
            });
            move.disabled=!draft.boards[boardIndex+step];bar.append(move);
          }
        }
        bar.append(name,button(custom?'Remove tab from draft':'Remove page from draft',()=>{draft.boards.splice(boardIndex,1);boardIndex=-1;draw()}));
      }else{
        const density=el('select');density.setAttribute('aria-label','Card density');for(const d of ['Standard','Compact'])density.append(new Option(d,d.toLowerCase()));
        density.value=draft.density;density.onchange=()=>{draft.density=density.value;draw()};bar.append(density);
      }
      body.append(bar);
      const selected=boardIndex<0?draft.cards:draft.boards[boardIndex].cards;
      const edit=el('div');edit.className='ops-card-list';
      const preview=el('section');preview.className='ops-preview'+(phone?' ops-phone':'')+(draft.density==='compact'?' ops-compact':'');preview.setAttribute('aria-label','Layout preview');
      function paint(){preview.replaceChildren();for(const c of selected)if(!c.hidden)preview.append(el('span',c.label||c.key));}
      selected.forEach((c,i)=>{
        const line=el('div'),name=el('input');name.value=c.label||c.key;name.setAttribute('aria-label','Label for '+c.key);name.maxLength=60;name.oninput=()=>{c.label=name.value.trim();paint()};
        const visible=el('input');visible.type='checkbox';visible.checked=!c.hidden;visible.setAttribute('aria-label','Show '+c.key);visible.onchange=()=>{c.hidden=!visible.checked;paint()};
        const move=step=>{[selected[i],selected[i+step]]=[selected[i+step],selected[i]];draw()};
        const up=button('↑',()=>move(-1)),down=button('↓',()=>move(1));up.setAttribute('aria-label','Move '+c.key+' up');down.setAttribute('aria-label','Move '+c.key+' down');up.disabled=!i;down.disabled=i===selected.length-1;
        line.append(visible,name,up,down);
        if(boardIndex>=0){
          const remove=button('Remove',()=>{selected.splice(i,1);draw()});
          remove.classList.add('ops-remove-module');
          remove.setAttribute('aria-label','Remove '+c.key+' from page');line.append(remove);
        }
        if(c.label && c.label!==c.key)line.append(el('small',c.key));
        edit.append(line);
      });
      if(boardIndex>=0){
        const missing=data.pages[group].filter(k=>!selected.some(c=>c.key===k));
        if(missing.length){const mod=el('select');mod.setAttribute('aria-label','Module to add');for(const k of missing)mod.append(new Option(k,k));
          edit.append(mod,button('Add module',()=>{selected.push({key:mod.value,label:'',hidden:false});draw()}));}
      }
      const header=el('div');header.className='ops-toolbar';header.append(el('h3','Preview'),button(phone?'Desktop view':'Phone view',()=>{phone=!phone;draw()}));
      if(!custom || boardIndex>=0){
        body.append(edit,header,preview);paint();
        if(custom){
          preview.before(el('small','Choose Publish layout to save this workspace’s tabs.'));
          if(!selected.length)preview.append(el('small','Add your first tool above.'));
        }
      }
      const publish=button('Publish layout',async()=>{
        if(scope()!==platform){info.textContent='Reopen the editor in the original workspace.';return;}
        if(custom && boardIndex<0 && JSON.stringify(draft)===JSON.stringify(normal(data.layout[group]))){
          info.textContent='Choose a template, add a tab or edit a saved tab.';return;
        }
        const empty=draft.boards.findIndex(b=>!b.cards.some(c=>!c.hidden));
        if(empty>=0){boardIndex=empty;draw();info.textContent='Show at least one module on '+draft.boards[empty].name+' before publishing.';return;}
        publish.disabled=true;
        try{await api(base,'PUT',{page:group,revision:data.revision,layout:draft});instruction={};await reload();info.textContent='Layout published.'}
        catch(e){info.textContent=e.message}finally{publish.disabled=false}
      });
      publish.classList.add('btn-orange');body.append(publish,button('Undo unpublished edits',()=>{draft=normal(data.layout[group]);boardIndex=-1;draw();info.textContent='Saved layout restored in the editor.';}),button('Use default layout',()=>{
        if(!confirm('Replace this section draft with its default layout?'))return;
        draft=defaults();boardIndex=-1;draw();
      }));
      const transfer=el('details');transfer.append(el('summary','Reusable layout template'));body.append(transfer);
      const port=button('Download template',()=>{const url=URL.createObjectURL(new Blob([JSON.stringify({format:'doorks-layout-1',section:group,layout:draft},null,2)],{type:'application/json'}));
        const a=el('a');a.href=url;a.download='hub-layout.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),5000)});
      const pick=el('input');pick.type='file';pick.accept='.json';pick.setAttribute('aria-label','Import layout template');
      pick.onchange=async()=>{try{const file=pick.files[0];if(!file||file.size>100000)throw Error('Choose a layout template under 100 KB.');
        const t=JSON.parse(await file.text());if(t.format!=='doorks-layout-1'||!Array.isArray(t.layout?.cards))throw Error('Choose a Doorks layout template.');
        const compatible=t.layout.cards.filter(c=>data.pages[group].includes(c.key)).length;if(!compatible)throw Error('This section has no matching modules.');
        draft=normal(t.layout);draft.boards=draft.boards.filter(b=>b.cards.length);boardIndex=-1;draw();info.textContent=compatible+' matching modules imported into the draft.';
      }catch(e){info.textContent=e.message}};
      transfer.append(port,pick);revisions(body,base,data.revision,async()=>{instruction={};await reload()},info,instruction.restore);
    }
    async function reload(){
      data=await api(base);if(platform!==scope())return;
      loads.delete(platform);for(const host of document.querySelectorAll('.ops-layout-host'))host._layoutUpdate?.();
      group=Object.hasOwn(data.pages,group)?group:Object.keys(data.pages)[0];if(!group)throw Error('Office Admin access required.');
      const current=instruction.revision===data.revision;
      draft=normal(current && instruction.proposal?instruction.proposal:data.layout[group]);boardIndex=current&&instruction.proposal&&draft.boards.length>(data.layout[group]?.boards||[]).length?draft.boards.length-1:-1;
      if(group===tabGroup && instruction.tabName)boardIndex=draft.boards.findIndex(b=>b.name===instruction.tabName);
      if(current && instruction.proposal && instruction.board)boardIndex=draft.boards.findIndex(b=>b.name===instruction.board);
      if(instruction.revision!==undefined&&!current){info.textContent='The saved layout changed. Review the current version.';instruction={}}
      draw();
    }
    try{await reload()}catch(e){info.textContent=e.message}
  }
  const fields={
    scheduling:[['buffer_minutes','Travel and overrun per stop (minutes)',0,180],['regular_stops','Regular stops per day',1,8],['short_stops','Maximum with short stops',1,10],['flex_count','Unscheduled flexible stops',0,2],['large_first','Plan larger jobs first'],['group_locations','Group stops by city or ZIP']],
    receipts:[['link_receipt_po','Match receipts and packing slips to the job by supplier PO'],['link_slip_tracking','Match packing slips by exact tracking number']],
    accounting:[['link_receipt_po','Link paperwork to the job on a matching supplier PO'],['release_received_jobs','Return jobs to Dispatch after all required orders arrive'],['offer_po_send','Offer supplier PO delivery with estimate approval']]
  };
  async function rules(kind,proposal){
    const {body,info}=panel(kind==='accounting'?'Purchasing & receipts':kind==='receipts'?'Receipt Controls':'Scheduling rules'),base='/pds-scheduling/operations-settings';
    async function reload(){
      const data=await api(base);body.replaceChildren();const f=el('form');f.className='ops-rule-form';const values={...data.rules};
      if(proposal&&fields[kind].some(f=>f[0]===proposal.key)){
        if(proposal.revision===data.revision){values[proposal.key]=proposal.value;info.textContent='Review the proposed change before saving.'}else info.textContent='The rules changed. Review the current settings.';
        proposal=null;
      }
      for(const [key,title,min,max] of fields[kind]){
        const label=el('label',title),input=el('input');
        if(min===undefined){input.type='checkbox';input.checked=values[key];input.onchange=()=>values[key]=input.checked;}
        else{Object.assign(input,{type:'number',min,max,required:true,value:values[key]});input.oninput=()=>values[key]=input.valueAsNumber}
        label.append(input);f.append(label);
      }
      const save=button('Save rules',()=>{});save.type='submit';save.classList.add('btn-orange');f.append(save);body.append(f);
      f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{await api(base,'PUT',{revision:data.revision,rules:values});await reload();info.textContent='Rules saved.'}catch(err){info.textContent=err.message}finally{save.disabled=false}};
      revisions(body,base,data.revision,reload,info,proposal?.revision===data.revision?proposal.restore:undefined);proposal=null;
    }try{await reload()}catch(e){info.textContent=e.message}
  }
  async function approvalOrders(key){
    const result=await api('/document-approvals/'+encodeURIComponent(key)+'/purchase-plan');
    if(!result.orders.length)return {};
    const {dlg,body}=panel('Approve estimate and supplier orders');
    return new Promise((resolve,reject)=>{
      let done=false;dlg.addEventListener('close',()=>{if(!done)reject(Error('Approval cancelled.'))});
      const choices=result.orders.map(o=>{
        const label=el('label'),check=el('input');check.type='checkbox';check.checked=true;
        label.append(check,el('strong',o.number+' · '+o.vendor+' · $'+o.total));body.append(label,el('p',[o.to,o.cc,o.ship_to].filter(Boolean).join(' · ')));
        for(const [description,qty,price] of o.lines)body.append(el('p',qty+' × '+description+' · $'+price));
        return [o,check];
      });
      body.append(button('Approve estimate and send selected orders',()=>{
        done=true;resolve(Object.fromEntries(choices.filter(([,c])=>c.checked).map(([o])=>[o.record_id,o.fingerprint])));dlg.close();
      }));
    });
  }
  return {apply,navigation,sections,tabs,editor,rules,preferences,approvalOrders,revisions};
})();
