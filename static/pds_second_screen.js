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
  const desktop=matchMedia('(min-width:1100px) and (pointer:fine)');
  const root=elem('aside',null,'second-screen');root.hidden=true;root.setAttribute('aria-label','Second screen');
  const bar=elem('header'),menu=elem('nav'),heading=elem('strong','Second screen');
  const open=button('‹ Second screen',()=>toggle());open.classList.add('second-handle');open.hidden=true;
  const choose=button('Menu',()=>{menu.hidden=!menu.hidden;if(!menu.hidden)build();});
  const wide=button('Expand',()=>resize(!root.classList.contains('wide')));
  const close=button('Collapse',()=>hide());
  bar.append(choose,heading,wide,close);root.append(bar,menu);document.body.append(root,open);
  let frame,context,reference,selector='',profile='',allowed=false,checked='',autoWide=false;
  function resize(on){root.classList.toggle('wide',on);document.body.classList.toggle('second-wide',on&&!root.hidden);wide.textContent=on?'Split view':'Expand';}
  function hide(){root.hidden=true;document.body.classList.remove('second-active','second-wide');open.setAttribute('aria-expanded','false');}
  function show(){root.hidden=false;document.body.classList.add('second-active');resize(root.classList.contains('wide'));open.setAttribute('aria-expanded','true');}
  function hideFrame(){frame?.remove();frame=null;selector='';autoWide=false;resize(false);}
  function destinations(){return [...document.querySelectorAll('#pdsSidebar button.navbtn[id]')].filter(b=>b.getClientRects().length&&!b.disabled&&!/calendar|logout|platform/i.test(b.id));}
  function build(){
    menu.replaceChildren();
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
    if(!destinations().some(b=>b.id===id))return;
    selector=id;heading.textContent=label;menu.hidden=true;show();
    if(!frame){frame=elem('iframe');frame.id='pdsSecondFrame';frame.title='Secondary PDS workspace';frame.src='/ui?pds-panel=1';root.append(frame);}
    const target=frame;let retries=0;
    function route(){
      if(frame!==target||selector!==id)return;
      const doc=target.contentDocument,nav=doc?.getElementById(id);
      if(!doc||!nav||!target.contentWindow.MosesOffice613?.isAdmin()){
        if(++retries<160)setTimeout(route,125);else{heading.textContent='Unable to open workspace';menu.hidden=false;build();}return;
      }
      nav.click();
    }route();
  }
  function toggle(){if(!root.hidden){hide();return;}show();menu.hidden=!!frame;if(!menu.hidden)build();}
  function sync(){
    const token=window.MosesOffice613?.scopeToken()||'';
    if(!window.MosesOffice613?.isAdmin()){if(profile||frame){hide();hideFrame();}profile=checked='';allowed=false;context=null;open.hidden=true;return;}
    if(profile!==token){hide();hideFrame();context=null;profile=token;allowed=false;checked='';}
    if(checked!==token){checked=token;fetch('/auth/me').then(r=>r.json()).then(r=>{if(profile===token)allowed=r.active_platform==='pds'&&r.user?.role==='office_admin'&&r.user?.name?.trim().toLowerCase()==='jason brewster';}).catch(()=>{checked='';});}
    if(!allowed)return;
    if(!desktop.matches){hide();open.hidden=true;return;}
    const editor=[...document.querySelectorAll('.overlay,#upoEditor')].filter(n=>n.getClientRects().length&&(n.querySelector('#doc_type')||n.id==='upoEditor')).at(-1);
    const current=editor||null;
    const calendar=$('#workspaceTitle')?.textContent.trim()==='Calendar';
    open.hidden=calendar&&!editor;
    if(open.hidden){hide();context=null;return;}
    if(context!==current){
      context=current;hide();reference=editor?.querySelector('.doc-field-reference,.pds-po-catalog');
      if(editor&&!reference&&editor.querySelector('#doc_type')&&!frame?.contentDocument?.querySelector('.overlay:not([hidden]),#upoEditor:not([hidden])'))navigate('navAllJobs','All Jobs');
    }
    if(!root.hidden && frame?.contentDocument){
      const inside=frame.contentDocument;
      const editing=[...inside.querySelectorAll('#doc_type,#upoEditor')].some(e=>e.getClientRects().length);
      if(editing&&!autoWide)resize(true);
      autoWide=editing;
    }
  }
  document.addEventListener('visibilitychange',sync);setInterval(sync,400);sync();
})();
