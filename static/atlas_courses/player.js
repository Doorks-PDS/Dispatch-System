(()=>{
  'use strict';
  const view=document.getElementById('view'), status=document.getElementById('status');
  const search=new URLSearchParams(location.search), fragment=new URLSearchParams(location.hash.slice(1));
  const invitation=fragment.get('invite')||'', testPass=fragment.get('test')||'';
  if(location.hash)history.replaceState(null,'',location.pathname+location.search);
  const selected=search.get('product');let catalog,user,locale='en';
  const copy={
    en:['Your selection','Continue to Stripe checkout','Create account','Sign in','Learning access key'],
    es:['Tu selección','Continuar al pago en Stripe','Crear cuenta','Iniciar sesión','Clave de acceso'],
    fr:['Votre sélection','Continuer vers le paiement Stripe','Créer un compte','Se connecter','Clé d’accès'],
    'pt-BR':['Sua seleção','Continuar para o pagamento no Stripe','Criar conta','Entrar','Chave de acesso'],
    'zh-Hans':['已选课程','前往 Stripe 结账','创建账户','登录','学习访问密钥'],
    'zh-Hant':['已選課程','前往 Stripe 結帳','建立帳戶','登入','學習存取金鑰'],
    ja:['選択したコース','Stripe で支払う','アカウントを作成','ログイン','学習アクセスキー'],
    ko:['선택한 과정','Stripe에서 결제하기','계정 만들기','로그인','학습 액세스 키'],
    hi:['आपका चयन','Stripe पर भुगतान करें','खाता बनाएँ','साइन इन करें','लर्निंग एक्सेस कुंजी'],
    id:['Pilihan Anda','Lanjutkan ke pembayaran Stripe','Buat akun','Masuk','Kunci akses belajar'],
    ar:['اختيارك','المتابعة إلى الدفع عبر Stripe','إنشاء حساب','تسجيل الدخول','مفتاح الوصول إلى التعلّم']
  };
  function translated(node){node.lang=locale;node.dir=locale==='ar'?'rtl':'ltr';return node;}
  function courseName(p){return p.courseIds.length===1?byId(p.courseIds[0]).title:p.name;}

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
  const catalogUrl=()=>'/software/learning?locale='+encodeURIComponent(locale);
  const sampleUrl=()=>'/static/atlas_courses/sample.html?locale='+encodeURIComponent(locale)+'&v=805';
  function helpUrl(){
    const p=product(selected);
    return '/software/contact?topic=Atlas+Learning'+(p?'&product='+encodeURIComponent(p.id):'')+'&locale='+encodeURIComponent(locale);
  }
  function selection(){
    if(!selected)return;
    const p=product(selected);
    if(!p){
      node('p','This selection is unavailable. No purchase was started.');
      link('Browse available courses',catalogUrl()+'#course-list');
      return;
    }
    const box=node('article');box.className='order-summary';
    translated(node('small',copy[locale][0],box));
    translated(node('h2',courseName(p),box));
    if(catalog.locales){const language=catalog.locales.find(l=>l.id===locale);node('p','Course language · '+language.native,box);}
    node('p','US$'+p.priceCents/100+' per named learner · 12 months · one payment',box);
    if(p.courseIds.length>1){
      const list=translated(node('ul',null,box));for(const id of p.courseIds)node('li',byId(id).title,list);
    }
    const owned=p.courseIds.filter(id=>user?.courses.includes(id));
    if(owned.length===p.courseIds.length&&(locale==='en'||catalog.translatedCourses)){
      node('p','You already have access. Open your course below.',box);
      return;
    }
    if(owned.length)node('p','Already in your library: '+owned.map(id=>byId(id).title).join(', ')+'. The full bundle price still applies.',box);
    if(!catalog.contentEdition){
      node('p','Full courses are awaiting installation. You can still try the free lesson or ask about enrollment.',box);
    }else if(locale!=='en'&&!catalog.translatedCourses){
      node('p','The full course is currently available only in English.',box);
      link('Review this selection in English','/learning?product='+encodeURIComponent(p.id)+'&locale=en',box);
    }else if(user&&user.availableProducts.includes(p.id)){
      const id=crypto.randomUUID();
      button(user.mode==='test'?'Open sandbox checkout':copy[locale][1],async()=>{
        const result=await api('checkout',{productId:p.id,requestId:id});location.assign(result.url);},box);
    }else if(user){node('p','Online checkout is unavailable for this selection. Contact us for enrollment help.',box);}
    else if(catalog.mode==='test'&&!invitation&&!testPass)node('p','Checkout is in test mode. Contact us to enroll.',box);
    const actions=node('div',null,box);actions.className='selection-actions';
    link('Ask about this selection',helpUrl(),actions);
    link('Try a free lesson',sampleUrl(),actions);
    link('Change selection',catalogUrl()+(p.courseIds.length>1?'#paths':'#course-list'),actions);
  }
  function login(){
    reset(invitation?'Accept a learner invitation':selected?'Course enrollment':'My learning');selection();
    if(!selected&&!invitation){
      link('Browse courses and try a free lesson',catalogUrl());
      if(!catalog.contentEdition){
        node('p','Full courses are awaiting installation.');
        link('Ask about enrollment',helpUrl());
        return;
      }
    }
    if(selected&&!invitation&&(!product(selected)||!catalog.contentEdition||(locale!=='en'&&!catalog.translatedCourses)))return;
    const restricted=catalog.mode==='test'&&!invitation&&!testPass;
    const box=node(restricted?'details':'article');
    if(restricted)node('summary','Office admins and testers',box);
    node('h2',invitation?'Claim your seat':'Create a learner account',box);
    if(selected && !invitation)node('p','Create an account or sign in to connect this purchase to your course library.',box);
    if(restricted)node('p','Sandbox enrollment is open to signed-in Saddleback office admins and invited testers.',box);
    const name=input('Learner name',box);name.autocomplete='name';name.maxLength=100;
    translated(button(invitation?'Accept seat':copy[locale][2],async()=>{
      if(!name.value.trim()){name.focus();throw Error('Enter your name.');}
      const result=await api('register',{name:name.value.trim(),invite:invitation,testPass});
      reset('Save your learning access key');node('p','Use this private key to sign back in from any device. Save it in your password manager.');
      const key=node('code',result.accessKey);
      if(navigator.clipboard)button('Copy access key',async()=>{await navigator.clipboard.writeText(key.textContent);message('Access key copied.');});
      button('I saved my key · Continue',dashboard);
    },box));
    const previous=node('details');node('summary','Already have an access key? '+copy[locale][3],previous);
    const key=input(copy[locale][4],previous,'password');
    key.autocomplete='current-password';button(copy[locale][3],async()=>{await api('login',{key:key.value.trim()});await dashboard();},previous);
  }
  async function dashboard(){
    try{user=await api('me');}catch(e){if(e.status===401){user=null;login();return;}throw e;}
    reset('My learning');node('p',user.name);selection();
    if(!user.courses.length)node('p','Your courses will appear here when Stripe confirms payment or you claim a seat.');
    for(const id of user.courses)translated(button(byId(id).title,()=>launch(id)));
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
  function launch(id){
    location.assign('/learning/course/'+encodeURIComponent(id)+'?locale='+encodeURIComponent(locale));
  }
  async function start(){
    let saved;
    try{saved=localStorage.getItem('atlas-learning-locale');}catch(_){}
    const preferred=search.get('locale')||saved;
    locale=Object.hasOwn(copy,preferred)?preferred:'en';
    try{localStorage.setItem('atlas-learning-locale',locale);}catch(_){}
    catalog=await api('catalog?locale='+encodeURIComponent(locale));
    document.getElementById('catalog-back').href=catalogUrl();
    document.getElementById('course-list-back').href=catalogUrl()+'#course-list';
    document.getElementById('learning-help').href=helpUrl();
    document.getElementById('mode').textContent=catalog.mode==='test'?'Sandbox · Test payments only':'';
    await dashboard();
    if(search.has('returned') && user){
      for(let attempt=0;attempt<5&&user?.orders.some(o=>o.state==='checkout_ready');attempt++){
        message('Waiting for Stripe to confirm payment…');
        await new Promise(resolve=>setTimeout(resolve,2500));
        if(!user)return;
        await dashboard();
      }
      if(user?.orders.some(o=>o.state==='checkout_ready'))message('Payment confirmation is pending. You can come back to My learning.');
    }
  }
  start().catch(e=>{reset('My learning');link('Browse courses and try a free lesson',catalogUrl());message(e.message);});
})();
