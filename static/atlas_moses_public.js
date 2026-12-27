(()=>{'use strict';
 const root=document.getElementById('atlas-moses-chat-widget');if(!root)return;
 const openBtn=root.querySelector('[data-moses-open]'),panel=root.querySelector('[data-moses-panel]');
 const closeBtn=root.querySelector('[data-moses-close]'),log=root.querySelector('[data-moses-log]');
 const form=root.querySelector('form'),input=form.querySelector('input'),send=form.querySelector('button');
 const note=root.querySelector('[data-moses-status]');let history=[],busy=false;
 const customInquiry='Atlas is tailored to your business workflows. Use the short inquiry form on this page to discuss your needs, the scope and a quote. Existing records can be reviewed for import; the options depend on your files and the agreed setup.';
 const examples={
 'Can I try the free online workshop?':'Try Business AI in Practice in 11 languages, with no sign-in. Practice market research, sales and onboarding, then build a pilot plan. Choose “Ask about a workshop” for an on-site visit.',
 'What training does Atlas offer?':'Atlas Learning offers six self-paced business AI courses and three bundles. We also travel to your workplace for hands-on workshops. Choose “Ask about a workshop” and share your location, team size and goals so we can discuss dates, travel and pricing.',
 'What can Atlas do?':'Atlas is tailored software for service businesses. Depending on your setup, it can connect scheduling, work orders, customers, estimates, invoices, purchasing and reporting. The PDS workspace shown here is one example of those workflows in use.',
 'Can I bring my records?':'Existing customer, supplier and parts records can be reviewed for import. We need to check your source files, map their fields and review duplicates. What can be brought across depends on the files and the agreed setup.',
 'Can we keep QuickBooks Desktop?':'Yes. A configured Windows Web Connector can send reviewed invoices and purchase orders. Your office matches customers, suppliers and items first. QuickBooks assigns each transaction number and Atlas keeps the returned reference with the document. Estimates can stay in Atlas.',
 'Show me workflow examples.':'Open the 20 workflow examples on this page for dispatch, field paperwork, estimates, purchase orders, inventory and QuickBooks Desktop. Choose any example to see the request and outcome.',
 'How does Moses help?': 'Moses helps authorized users search records, prepare drafts and proposed actions, and route actions for human approval. It does not bypass workspace permissions.',
 'How do I get started?':'Use the short inquiry form on this page. Share your business, contact details and, if you like, the workflow you want to improve. That gives us a starting point for discussing a tailored setup.'
 };
 const add=(who,body)=>{const div=document.createElement('div');div.className='atlas-moses-bubble '+(who==='You'?'user':'assistant');const strong=document.createElement('strong');strong.textContent=who;const content=document.createElement('span');content.textContent=body;div.append(strong,content);log.append(div);log.scrollTop=log.scrollHeight;};
 const guidance=(kind)=>{
   const locale=encodeURIComponent(document.getElementById('catalog-locale')?.value||'en');
   const workshop='/learning/business?locale='+locale;
   const links={workshop:['Open free workshop',workshop],plan:['Build a pilot plan',workshop+'#plan'],
     courses:['Explore courses','/software/learning?locale='+locale+'#course-list'],visit:['Ask about a workshop','/software/contact?topic=On-site+AI+training&locale='+locale]};
   if(!Object.hasOwn(links,kind))return;
   const row=document.createElement('div');row.style.cssText='display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:8px';
   for(const key of new Set([kind,'workshop','visit'])){
     const a=document.createElement('a');[a.textContent,a.href]=links[key];a.style.color='inherit';row.append(a);
   }
   log.lastElementChild.append(row);log.scrollTop=log.scrollHeight;
 };
 const toggle=(show)=>{panel.hidden=!show;openBtn.setAttribute('aria-expanded',String(show));if(show){input.focus();}else{openBtn.focus();}};
 openBtn.addEventListener('click',()=>toggle(panel.hidden));closeBtn.addEventListener('click',()=>toggle(false));
 document.getElementById('atlas-chat-nav')?.addEventListener('click',e=>{e.preventDefault();toggle(true);});
 const prompts=root.querySelector('[data-moses-prompts]');Object.keys(examples).forEach(q=>{const b=document.createElement('button');b.type='button';b.textContent=q;b.onclick=()=>{toggle(true);input.value=q;form.requestSubmit();};prompts.append(b);});
 add('Moses','Hi! Ask about Atlas, Moses, or bringing existing records into a tailored workspace. This public chat cannot access private business records or execute actions.');
 form.addEventListener('submit',async(e)=>{e.preventDefault();if(busy)return;const question=input.value.trim().slice(0,320);if(!question)return;input.value='';add('You',question);busy=true;send.disabled=true;note.textContent='Moses is answering…';
  try{
   const response=await fetch('/doorks-assistant/public/atlas-chat',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({message:question,history:history.slice(-4)})});
   const data=await response.json();if(!response.ok)throw Error(data.detail||'Live chat not available');
   const answer=String(data.answer||'').trim();if(!answer)throw Error('Empty response');add('Moses',answer);guidance(data.learning);history.push({role:'user',content:question},{role:'assistant',content:answer});note.textContent='Live public product assistant · no account records';
  }catch(err){
   const kind=/\b(?:on[- ]?site|in[- ]person|travel|come to (?:our|my) office)\b/i.test(question)?'visit':
     /\bpilot plan\b/i.test(question)?'plan':/\b(?:workshops?|business ai in practice)\b/i.test(question)?'workshop':
     /\b(?:learning|training|courses?|AI101|SCORM)\b/i.test(question)?'courses':'';
   const answer=examples[question]||(['plan','workshop'].includes(kind)?examples['Can I try the free online workshop?']:null)||(/\b(?:train(?:ing|ers?)?|courses?|learning|AI101|SCORM|workshops?|(?:do|can) you travel|travel to (?:our|my|us)|come to (?:our|my) office)\b/i.test(question)?examples['What training does Atlas offer?']:null)||(/\b(?:quickbooks desktop|web connector)\b/i.test(question)?examples['Can we keep QuickBooks Desktop?']:null)||(/\b(price|prices|pricing|cost|costs|package|packages|tier|tiers|platinum|premium)\b|\bhow\s+much\b/i.test(question)?customInquiry:'Live product chat is temporarily unavailable. Use the short inquiry form on this page to tell us about your business and the workflow you want to improve.');add('Moses',answer);guidance(kind);history=[];note.textContent='Offline product guidance · no live AI connection';}
  finally{busy=false;send.disabled=false;input.focus();}
 });
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!panel.hidden)toggle(false)});
})();
