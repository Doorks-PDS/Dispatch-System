(()=>{
  'use strict';
  const view=document.getElementById('view'), status=document.getElementById('status');
  const search=new URLSearchParams(location.search), fragment=new URLSearchParams(location.hash.slice(1));
  const invitation=fragment.get('invite')||'', testPass=fragment.get('test')||'';
  if(location.hash)history.replaceState(null,'',location.pathname+location.search);
  const selected=search.get('product');let catalog,user;
  const byId=(id)=>catalog.courses.find(c=>c.id===id);
  const product=(id)=>catalog.products.find(p=>p.id===id);
  function node(tag,text,parent=view){const n=document.createElement(tag);if(text!=null)n.textContent=text;parent.append(n);return n;}
  function reset(title){view.replaceChildren();status.textContent='';node('h1',title);}
  function message(text){status.textContent=text;}
  function button(text,fn,parent=view){const b=node('button',text,parent);b.type='button';b.onclick=async()=>{
    if(b.disabled)return;b.disabled=true;message('');
    try{await fn();}catch(e){message(e.message);}finally{b.disabled=false;}
  };return b;}
  function link(text,href,parent=view){const a=node('a',text,parent);a.href=href;return a;}
  function input(label,parent,type='text'){const l=node('label',label,parent),i=node('input',null,l);
    i.type=type;return i;}
  async function api(path,body){
    const r=await fetch('/api/atlas-learning/'+path,body===undefined?{cache:'no-store'}:{
      method:'POST',headers:{'Content-Type':'application/json','X-Atlas-Learning':'1'},body:JSON.stringify(body)});
    const d=await r.json();if(!r.ok){const err=Error(typeof d.detail==='string'?d.detail:'Check the fields and try again.');
      err.status=r.status;throw err;}return d;
  }
  function selection(){
    const p=product(selected);if(!p)return;
    const box=node('article');node('h2',p.name,box);
    node('p','$'+p.priceCents/100+' per named learner · 12 months · one payment',box);
    node('p',p.courseIds.map(id=>byId(id).title).join(' · '),box);
    if(user&&user.availableProducts.includes(p.id)){
      const id=crypto.randomUUID();
      button(user.mode==='test'?'Open sandbox checkout':'Continue to Stripe checkout',async()=>{
        const result=await api('checkout',{productId:p.id,requestId:id});location.assign(result.url);},box);
    }else if(user){node('p','Purchase setup is in progress.',box);link('Ask about this course','/software#inquire',box);}
  }
  function login(){
    reset(invitation?'Accept a learner invitation':'My learning');selection();
    const box=node('article');node('h2',invitation?'Claim your seat':'Create a learner account',box);
    if(catalog.mode==='test'&&!invitation&&!testPass)node('p','Sandbox enrollment is open to signed-in Saddleback office admins and invited testers. Try the free lesson from the catalog.',box);
    const name=input('Learner name',box);name.autocomplete='name';name.maxLength=100;
    button(invitation?'Accept seat':'Create account',async()=>{
      const result=await api('register',{name:name.value.trim(),invite:invitation,testPass});
      reset('Save your learning access key');node('p','Use this private key to sign back in from any device. Save it in your password manager.');
      node('code',result.accessKey);button('I saved my key · Continue',dashboard);
    },box);
    const previous=node('article');node('h2','Returning learner',previous);const key=input('Learning access key',previous,'password');
    key.autocomplete='current-password';button('Sign in',async()=>{await api('login',{key:key.value.trim()});await dashboard();},previous);
  }
  async function dashboard(){
    try{user=await api('me');}catch(e){if(e.status===401){user=null;login();return;}throw e;}
    reset('My learning');node('p',user.name);selection();
    if(!user.courses.length)node('p','Your courses will appear here when Stripe confirms payment or you claim a seat.');
    for(const id of user.courses)button(byId(id).title,()=>launch(id));
    if(user.orders.length){node('h2','Orders and team seats');for(const o of user.orders){
      const box=node('article');node('h3',product(o.productId)?.name||o.productId,box);
      node('p',({checkout_ready:'Awaiting payment confirmation',prepared:'Checkout started',paid:'Paid',suspended:'Access suspended',revoked:'Access revoked'}[o.state]||o.state)+
          (o.state==='paid'?' · '+o.assigned+' of '+o.seats+' seats assigned':''),box);
      if(o.state==='paid'&&o.seats>o.assigned)button('Create an invitation',async()=>{
        const result=await api('orders/'+o.id+'/invite',{});const field=input('Share this private seven-day invitation with one learner',box);
        field.value=location.origin+'/learning#invite='+encodeURIComponent(result.invite);field.readOnly=true;field.select();},box);
    }}
    button('Refresh enrollment',dashboard);button('Sign out',async()=>{await api('logout',{});user=null;login();});
  }
  function answers(parent,q,group){
    const f=node('fieldset',null,parent);node('legend',q.question,f);
    q.options.forEach((t,i)=>{const l=node('label',null,f),r=node('input',null,l);r.type='radio';r.name=group;r.value=i;l.append(document.createTextNode(t));});
    return ()=>{const r=f.querySelector(':checked');if(!r)throw Error('Choose an answer for each question.');return Number(r.value);};
  }
  function texts(parent,items){for(const item of items||[])node('p',item,parent);}
  async function launch(id,index){
    const d=await api('courses/'+id), c=d.course,progress=d.progress;
    const next=c.modules.findIndex(m=>!progress.modules[m.id]?.completed);
    const position=index??(next>=0?next:c.modules.length);reset(c.title);button('Back to My learning',dashboard);
    const menu=node('label','Course contents');const select=node('select',null,menu);
    [...c.modules.map((m,i)=>(i+1)+'. '+m.title+(progress.modules[m.id]?.completed?' ✓':'')),'Final assessment'].forEach((t,i)=>{
      const op=node('option',t,select);op.value=i;});select.value=position;select.onchange=()=>launch(id,Number(select.value)).catch(e=>message(e.message));
    link('Download learner workbook','/api/atlas-learning/courses/'+id+'/workbook');
    if(position===c.modules.length){
      node('h2','Final assessment');
      if(progress.completedAt){node('p','Completed '+new Date(progress.completedAt).toLocaleDateString()+' · '+progress.certificateId);
        link('View completion record','/api/atlas-learning/courses/'+id+'/completion?version='+encodeURIComponent(c.version));}
      if(next>=0){node('p','Complete each module check and practice review to unlock the assessment.');button('Continue learning',()=>launch(id,next));return;}
      const getters=c.final.map(q=>[q.id,answers(view,q,'final-'+q.id)]);
      let last='',requestId;
      button('Submit assessment',async()=>{const responses=Object.fromEntries(getters.map(([k,fn])=>[k,fn()]));const signature=JSON.stringify(responses);
        if(signature!==last){last=signature;requestId=crypto.randomUUID();}
        const result=await api('courses/'+id+'/assessment',{version:c.version,responses,requestId});
        if(result.passed)await launch(id,c.modules.length);
        message((result.passed?'Passed':'Review and try again')+' · '+result.scorePercent+'%'+
          (!result.passed?' · Review '+result.reviewModuleIds.map(mid=>c.modules.find(m=>m.id===mid)?.title).join(', '):''));
      });return;
    }
    const m=c.modules[position];node('h2',m.title);node('p',m.summary);texts(view,m.objectives);
    for(const section of m.sections){node('h3',section.heading);texts(view,section.paragraphs);}
    const w=m.worked;const ex=node('article');node('h3',w.title,ex);node('p',w.source,ex);
    for(const s of w.steps){node('strong',s.title,ex);node('p',s.body,ex);}node('p',w.result,ex);
    const practice=node('article');node('h3',m.practice.title,practice);node('p',m.practice.instructions,practice);
    for(const f of m.practice.fields){const l=node('label',f.label,practice);node('textarea',null,l).placeholder=f.placeholder||'';}
    const model=node('details',null,practice);node('summary','Compare your work with the example',model);node('p',m.practice.modelAnswer,model);texts(model,m.practice.rubric);
    const reviewed=input('I reviewed my practice against the example',practice,'checkbox');
    const answer=answers(view,m.check,'check');button('Save module and continue',async()=>{
      const result=await api('courses/'+id+'/modules/'+m.id,{version:c.version,answer:answer(),practiceReviewed:reviewed.checked});
      if(result.completed)await launch(id,position+1);
      else message(result.correct?'Review your practice and check the box to continue.':m.check.explanation);
    });const extra=node('details');node('summary','Takeaways and sources',extra);texts(extra,m.takeaways);
    for(const ref of m.sources){const s=c.sources.find(x=>x.id===ref);if(s&&/^https:\/\//.test(s.url))link(s.title,s.url,node('p',null,extra));}
  }
  (async()=>{catalog=await api('catalog');document.getElementById('mode').textContent=catalog.mode==='test'?'Sandbox · Test payments only':'';
    await dashboard();if(search.has('returned'))message('Checking your enrollment. Refresh enrollment if payment is still processing.');
  })().catch(e=>{reset('My learning');link('Browse courses and try a free lesson','/software#learning');message(e.message);});
})();
