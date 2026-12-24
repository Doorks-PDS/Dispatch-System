/* Public bootstrap. Paid content is fetched only through authenticated host API. */
(async()=>{
 'use strict';
 const D=window.AtlasUI,params=new URLSearchParams(location.search);
 const id=decodeURIComponent(location.pathname.split('/').filter(Boolean).at(-1));
 const allowed=new Set(D.locales.map(x=>x.id));let locale=params.get('locale');
 if(!locale){try{locale=localStorage.getItem('atlas-learning-locale');}catch(_){}}
 if(!allowed.has(locale))locale='en';
 const ui=D.ui[locale],view=document.getElementById('view');
 document.documentElement.lang=locale;document.documentElement.dir=locale==='ar'?'rtl':'ltr';
 document.querySelectorAll('[data-i18n]').forEach(el=>el.textContent=ui[el.dataset.i18n]||D.ui.en[el.dataset.i18n]);
 const loading=document.createElement('h1');loading.id='view-title';loading.textContent=ui.loading;view.append(loading);
 async function api(path,body){const r=await fetch('/api/atlas-learning/'+path,body===undefined?{cache:'no-store',credentials:'same-origin'}:{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-Atlas-Learning':'1'},body:JSON.stringify(body)});if(!r.ok){const e=Error('host action failed');e.status=r.status;throw e;}return r.json();}
 try{
  const initial=await api('courses/'+encodeURIComponent(id)+'?locale='+encodeURIComponent(locale));
  const version=initial.course.version;
  window.AtlasBundle={release:D.release,locales:D.locales,ui:D.ui,courses:{[locale]:initial.course},initial};
  window.AtlasHost={getCourse:loc=>api('courses/'+encodeURIComponent(id)+'?locale='+encodeURIComponent(loc)),saveModule:(mid,answer,practiceReviewed)=>api('courses/'+encodeURIComponent(id)+'/modules/'+encodeURIComponent(mid),{version,answer,practiceReviewed}),submitFinal:(responses,requestId)=>api('courses/'+encodeURIComponent(id)+'/assessment',{version,responses,requestId})};
  const script=document.createElement('script');script.src='/static/atlas_courses/player.i18n.js?v=business1';script.onerror=()=>{view.textContent=ui.hostError;};document.body.append(script);
 }catch(e){view.replaceChildren();const h=document.createElement('h1');h.id='view-title';h.textContent=ui.hostError;view.append(h);const a=document.createElement('a');a.href='/learning';a.textContent=ui.account;view.append(a);}
})();
