(() => {
  'use strict';
  const child = window.parent !== window && location.search.includes('pds-panel=1');
  const $ = selector => document.querySelector(selector);
  const elem = (tag, label, cls) => {
    const n=document.createElement(tag); if(label)n.textContent=label; if(cls)n.className=cls; return n;
  };
  const button=(label,fn)=>{const b=elem('button',label,'btn');b.type='button';b.onclick=fn;return b;};
  if(child){
    document.documentElement.classList.add('pds-secondary');
    // The embedded view uses the signed-in workspace and its normal role checks.
    const watch=()=>document.documentElement.classList.toggle('panel-calendar',$('#workspaceTitle')?.textContent.trim()==='Calendar');
    const title=$('#workspaceTitle');
    if(title)new MutationObserver(watch).observe(title,{childList:true,subtree:true,characterData:true});
    watch();return;
  }
  if(window!==window.top)return;
  const header=$('.topbar');
  if(header){
    const measure=()=>document.documentElement.style.setProperty('--pds-header-height',header.getBoundingClientRect().height+'px');
    new ResizeObserver(measure).observe(header);measure();
  }
  const desktop=matchMedia('(min-width:1100px) and (pointer:fine)');
  const root=elem('aside',null,'second-screen');root.hidden=true;root.setAttribute('aria-label','Workspace tools');
  const bar=elem('header'),menu=elem('nav'),heading=elem('strong','Workspace tools');
  const open=button('‹‹‹',()=>toggle());open.classList.add('second-handle');open.hidden=true;open.title='Open workspace tools';open.setAttribute('aria-label',open.title);
  const choose=button('Menu',()=>{menu.hidden=Boolean(frame)&&!menu.hidden;if(!menu.hidden)build();choose.setAttribute('aria-expanded',String(!menu.hidden));});
  const wide=button('Expand',()=>resize(!root.classList.contains('wide')));
  const close=button('Collapse',()=>hide());
  function icon(b,glyph,label){b.textContent=glyph;b.setAttribute('aria-label',label);b.title=label;b.classList.add('panel-icon');}
  icon(choose,'☰','Menu');icon(close,'×','Collapse');
  bar.append(choose,heading,wide,close);root.append(bar,menu);document.body.append(root,open);
  let admin=false,frame,context,reference,selector='',profile='',allowed=false,checked='';
  function resize(on){root.classList.toggle('wide',on);document.body.classList.toggle('second-wide',on&&!root.hidden);icon(wide,on?'⊡':'⛶',on?'Split view':'Expand');}
  function hide(){root.hidden=true;document.body.classList.remove('second-active','second-wide');open.setAttribute('aria-expanded','false');}
  function show(){root.hidden=false;document.body.classList.add('second-active');resize(root.classList.contains('wide'));open.setAttribute('aria-expanded','true');}
  function hideFrame(){frame?.remove();frame=null;selector='';heading.textContent='Workspace tools';resize(false);}
  function destinations(){return [...document.querySelectorAll('#pdsSidebar button.navbtn[id]')].filter(b=>b.getClientRects().length&&!b.disabled&&b.id!=='navReceptionist'&&!/calendar|logout|platform/i.test(b.id));}
  function build(){
    menu.replaceChildren();
    menu.append(button('New Intake',()=>navigate('intake','New Intake')),button('Open Work',()=>navigate('open-work','Open Work')));
    if(admin)menu.append(button('Moses Center',()=>navigate('navReceptionist','Moses Center')));
    if(reference)menu.append(button(reference.getAttribute('aria-label'),()=>{
      hide();
      if(reference.hidden){
        const reveal=[...context.querySelectorAll('button')].find(b=>b.textContent.trim()===reference.getAttribute('aria-label'));
        reveal?.click();
      }
    }));
    for(const section of document.querySelectorAll('#pdsSidebar .panel')){
      const options=destinations().filter(b=>section.contains(b));if(!options.length)continue;
      menu.append(elem('h4',section.querySelector('.panel-hd')?.textContent.trim()));
      for(const b of options){const label=b.querySelector('span:first-child')?.textContent.trim()||b.textContent.trim();menu.append(button(label,()=>navigate(b.id,label)));}
    }
  }
  function navigate(id,label){
    if(!allowed || (id==='navReceptionist'?!admin:!['intake','open-work'].includes(id) && !destinations().some(b=>b.id===id)))return;
    selector=id;heading.textContent=label;menu.hidden=true;show();
    if(!frame){frame=elem('iframe');frame.id='pdsSecondFrame';frame.title='Secondary PDS workspace';frame.src='/ui?pds-panel=1';root.append(frame);}
    const target=frame;let retries=0;
    function route(){
      if(frame!==target||selector!==id)return;
      const doc=target.contentDocument,nav=doc?.getElementById(id);
      const launch=id==='intake'?target.contentWindow.openPdsToolsIntake:id==='open-work'?target.contentWindow.openPdsToolsWork:null;
      if(launch?.(()=>{
        document.querySelector('.cal-grid,[data-weekly-dispatch]')?.dispatchEvent(new Event('pds-visit-saved'));
      }))return;
      if(['intake','open-work'].includes(id)||!doc||!nav||!target.contentWindow.MosesOffice613?.canUseOfficePanel()){
        if(++retries<160)setTimeout(route,125);else{heading.textContent='Unable to open workspace';menu.hidden=false;build();}return;
      }
      if(id==='navReceptionist'&&(!admin||nav.style.display==='none')){
        if(admin&&++retries<160)setTimeout(route,125);else{hideFrame();menu.hidden=false;build();}return;
      }
      nav.click();
    }route();
  }
  function toggle(){if(!root.hidden){hide();return;}show();menu.hidden=!!context&&!!frame;if(!menu.hidden)build();choose.setAttribute('aria-expanded',String(!menu.hidden));}
  function sync(){
    const token=window.MosesOffice613?.scopeToken()||'';
    document.body.classList.toggle('pds-workspace-menu-ready', Boolean(allowed && profile===token && desktop.matches));
    if(!window.MosesOffice613?.canUseOfficePanel()){if(profile||frame){hide();hideFrame();}profile=checked='';allowed=admin=false;menu.replaceChildren();context=null;open.hidden=true;return;}
    if(profile!==token){hide();hideFrame();context=null;profile=token;allowed=admin=false;menu.replaceChildren();checked='';}
    if(checked!==token){checked=token;fetch('/auth/me').then(r=>r.json()).then(r=>{if(profile===token){admin=r.active_platform==='pds'&&r.user?.role==='office_admin';allowed=r.active_platform==='pds'&&['office','office_admin'].includes(r.user?.role);}}).catch(()=>{checked='';});}
    if(!allowed)return;
    if(!desktop.matches){hide();open.hidden=true;return;}
    const editor=[...document.querySelectorAll('.overlay,#upoEditor')].filter(n=>n.getClientRects().length&&(n.querySelector('#doc_type')||n.id==='upoEditor')).at(-1);
    const current=editor||null;
    const calendar=$('#workspaceTitle')?.textContent.trim()==='Calendar';
    open.hidden=calendar&&!editor&&root.hidden;
    if(open.hidden){hide();context=null;return;}
    if(context!==current){
      context=current;hide();reference=editor?.querySelector('.doc-field-reference,.pds-po-catalog');
      if(editor&&!editor.dataset.threadSource&&!reference&&editor.querySelector('#doc_type')&&!frame?.contentDocument?.querySelector('.overlay:not([hidden]),#upoEditor:not([hidden])'))navigate('navAllJobs','All Jobs');
    }

  }
  document.addEventListener('pds-thread-source-ready',event=>{
    if(event.target===context && !context.dataset.threadSource){context=null;sync();}
  });
  document.addEventListener('pds-calendar-tools',()=>{
    if(!allowed || !desktop.matches || !document.querySelector('.pds-office-month'))return;
    context=null;show();build();menu.hidden=false;choose.setAttribute('aria-expanded','true');
  });
  document.querySelector('#headerCalendarBtn')?.addEventListener('click',hide);
  const calendarObserver=new MutationObserver(records=>{
    if(records.some(record=>Array.from(record.addedNodes).some(n=>n.nodeType===1 && (n.matches('.pds-office-month') || n.querySelector('.pds-office-month')))))hide();
  });
  const body=document.querySelector('#workspaceBody');
  if(body)calendarObserver.observe(body,{subtree:true,childList:true});
  document.addEventListener('visibilitychange',sync);setInterval(sync,400);sync();
})();
