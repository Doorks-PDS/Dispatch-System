/* Atlas Learning multilingual player. Original source; no external runtime service. */
(() => {
'use strict';
const B=window.AtlasBundle, H=window.AtlasHost||null, $=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// Isolate arithmetic in RTL prose so the numerator, operators and result retain LTR order.
const mathText=v=>{let raw=String(v??'');if(locale==='ar')raw=raw.replace(/[$]?\d+(?:[.,]\d+)*(?:\s*(?:×|÷|\+|=|−|→|\/|-)\s*[$]?\d+(?:[.,]\d+)*%?)+/g,x=>'\u2066'+x+'\u2069');return esc(raw);};
const stages=['learn','example','practice','check'];
const cache={...B.courses}, locales=B.locales, allowed=new Set(locales.map(x=>x.id));
let locale='en', C=cache.en, S, lms=null, dirty=false, closed=false, readError=false, busy=false, remember=false, lastResult=null, showOriginal=false;
const drafts={}, revealed=new Set(), rubrics={}, checked={}, attempts={};
let statusKey='', statusArgs={}, statusOK=true, hostRequestId='', hostRequestSignature='';
const int=(v,a,b)=>Number.isInteger(v)&&v>=a&&v<=b;
const t=(key,args={})=>(B.ui[locale]?.[key]??B.ui.en[key]??key).replace(/\{(\w+)\}/g,(_,k)=>String(args[k]??'{'+k+'}'));
const txt=(key,args)=>esc(t(key,args));
const p=xs=>(xs||[]).map(x=>'<p>'+mathText(x)+'</p>').join('');
const btn=(id,key,secondary=false,disabled=false,args={})=>'<button type="button" id="'+id+'"'+(secondary?' class="secondary"':'')+(disabled?' disabled':'')+'>'+txt(key,args)+'</button>';
const stateKey=()=> 'atlas-learning-'+C.version+'-'+C.id;
function empty(){return {v:3,course:C.id,revision:C.version,page:-1,stage:0,m:Array(C.modules.length).fill(0),checks:Array(C.modules.length).fill(-1),example:Array(C.modules.length).fill(0),exam:Array(C.final.length).fill(-1),attempt:0,submitted:false,best:null,last:null,passed:false,active:0,locale};}
function valid(x){return x&&x.v===3&&x.course===C.id&&x.revision===C.version&&int(x.page,-3,C.modules.length)&&int(x.stage,0,3)&&Array.isArray(x.m)&&x.m.length===C.modules.length&&x.m.every(v=>int(v,0,15))&&Array.isArray(x.checks)&&x.checks.length===C.modules.length&&x.checks.every((v,i)=>int(v,-1,C.modules[i].check.options.length-1))&&Array.isArray(x.example)&&x.example.length===C.modules.length&&x.example.every((v,i)=>int(v,0,C.modules[i].worked.steps.length-1))&&Array.isArray(x.exam)&&x.exam.length===C.final.length&&x.exam.every((v,i)=>int(v,-1,C.final[i].options.length-1))&&int(x.attempt,0,9999)&&typeof x.submitted==='boolean'&&typeof x.passed==='boolean'&&(x.best===null||(Number.isFinite(x.best)&&x.best>=0&&x.best<=100))&&(x.last===null||(Number.isFinite(x.last)&&x.last>=0&&x.last<=100))&&Number.isFinite(x.active)&&x.active>=0;}
function say(key,ok=true,args={}){statusKey=key;statusArgs=args;statusOK=ok;const el=$('save-status');el.textContent=t(key,args);el.className=ok?'':'error-message';}
function complete(){return S.m.filter(x=>x===15).length;}
function nextUnfinished(){let i=S.m.findIndex(x=>x!==15);return i<0?[C.modules.length,0]:[i,stages.findIndex((_,j)=>!(S.m[i]&(1<<j)))];}
function progressFromHost(prog){if(!prog)return;for(let i=0;i<C.modules.length;i++){if(prog.modules?.[C.modules[i].id]?.completed)S.m[i]=15;}if(prog.completedAt)S.passed=true;if(prog.attempts?.length){const a=prog.attempts.at(-1);S.submitted=true;S.last=a.scorePercent;S.best=Math.max(...prog.attempts.map(x=>x.scorePercent));lastResult=a;}}
function save(announce=true){
 if(H){if(announce)say(statusKey==='saveFailed'?'saveFailed':'saved',statusKey!=='saveFailed');return !readError;}
 if(readError||closed){if(announce)say(readError?'readFailed':'alreadyClosed',false);return false;}
 S.locale=locale;const packed={...S,page:S.page===-3?-2:S.page};let r=lms.save(packed);
 if(lms.kind==='preview'&&remember){try{localStorage.setItem(stateKey(),JSON.stringify(packed));r={ok:true,key:'previewSaved'};}catch(_){r={ok:false,key:'storageFailed'};}}
 if(announce||!r.ok)say(r.key,r.ok);if(r.ok)dirty=false;return r.ok;
}
function nav(){
 $('progress').max=C.modules.length;$('progress').value=complete();$('progress-text').textContent=t('progress',{done:complete(),total:C.modules.length});
 $('modules').innerHTML=C.modules.map((m,i)=>'<button type="button" data-module="'+i+'" '+(S.page===i?'aria-current="page"':'')+'><span class="module-number '+(S.m[i]===15?'done':'')+'" aria-hidden="true">'+(S.m[i]===15?'✓':i+1)+'</span><span>'+esc(m.title)+(S.m[i]===15?'<span class="visually-hidden"> · '+txt('complete')+'</span>':'')+'</span></button>').join('')+'<button type="button" data-module="'+C.modules.length+'" '+(S.page===C.modules.length?'aria-current="page"':'')+'>'+txt('final')+'</button>';
 $('modules').querySelectorAll('button').forEach(b=>b.onclick=()=>go(Number(b.dataset.module),0));
}
function shell(){
 document.documentElement.lang=locale;document.documentElement.dir=locale==='ar'?'rtl':'ltr';document.title=C.title+' · Atlas Learning';
 document.querySelectorAll('[data-i18n]').forEach(el=>{el.textContent=t(el.dataset.i18n);});
 $('language').value=locale;$('course-code').textContent=C.id;$('mode').textContent=t(H?'hosted':lms.kind==='lms'?'lms':'preview');
 $('rail').setAttribute('aria-label',t('menu'));$('modules').setAttribute('aria-label',t('path'));
 $('progress').setAttribute('aria-label',t('completedModules'));
 $('account').hidden=!H; $('save').hidden=!!H; // Module/assessment saves remain server-confirmed in hosted mode.
 if(statusKey)say(statusKey,statusOK,statusArgs);
 const fault=readError?'readFailed':lms?.faultKey;
 $('connection-banner').hidden=!fault;if(fault)$('connection-banner').textContent=t(fault);
}
function focusTitle(){const el=$('view-title');if(el){el.focus({preventScroll:true});el.scrollIntoView({block:'start',behavior:'instant'});}}
function go(page,stage=0){if(closed||busy||!int(page,-3,C.modules.length)||!int(stage,0,3))return;S.page=page;S.stage=stage;showOriginal=false;dirty=true;save(false);render(true);$('rail').classList.remove('open');$('toc-toggle').setAttribute('aria-expanded','false');}
function advance(){if(S.stage<3)go(S.page,S.stage+1);else go(S.page+1,0);}
function overview(){
 $('view').innerHTML='<div class="eyebrow">'+esc(C.id)+' · '+txt(C.catalogEdition==='government'?'government':'business')+'</div><h1 id="view-title" tabindex="-1">'+esc(C.title)+'</h1><p class="intro">'+esc(C.description)+'</p><div class="course-meta"><span class="pill">'+txt('selfPaced')+'</span><span class="pill">'+txt('price')+'</span></div><p class="small">'+txt('languagesIncluded')+'</p><div class="hero-figure">'+['learn','practice','check'].map((x,i)=>'<div><span class="num" aria-hidden="true">0'+(i+1)+'</span><strong>'+txt(x)+'</strong></div>').join('')+'</div><section class="card"><h2>'+txt('outcomes')+'</h2><div class="objectives">'+C.outcomes.map(o=>'<div class="objective">'+esc(o)+'</div>').join('')+'</div><h3>'+txt('how')+'</h3><p>'+txt('method',{pass:C.passingPercent||80})+'</p><p>'+txt('timing')+'</p><div class="callout"><p>'+txt('safePractice')+'</p></div><p class="small">'+esc(C.courseNote||'')+'</p>'+btn('start',S.m.some(Boolean)?'continue':'start')+'</section>'+(!H&&lms.kind==='preview'?'<section class="card"><p>'+txt('previewNote')+'</p><label class="ack-label"><input id="remember" type="checkbox" '+(remember?'checked':'')+'>'+txt('remember')+'</label><p class="small">'+txt('rememberNote')+'</p>'+btn('clear','clear',true)+'</section>':'')+(locale!=='en'?'<p class="small">'+txt('translationNote')+'</p>':'');
 $('start').onclick=()=>go(...nextUnfinished());
 if($('remember'))$('remember').onchange=e=>{remember=e.target.checked;if(!remember){try{localStorage.removeItem(stateKey());}catch(_){}}save();};
 if($('clear'))$('clear').onclick=()=>{try{localStorage.removeItem(stateKey());}catch(_){}remember=false;S=empty();lastResult=null;for(const d of [drafts,rubrics,checked,attempts])Object.keys(d).forEach(k=>delete d[k]);revealed.clear();go(-1);say('cleared');};
}
function activityFrame(m){
 $('view').innerHTML='<div class="module-header"><div><div class="eyebrow">'+txt('module',{current:S.page+1,total:C.modules.length})+'</div><h2 id="view-title" tabindex="-1">'+esc(m.title)+'</h2><p class="intro">'+esc(m.summary)+'</p></div><span class="duration">'+txt('minutes',{minutes:m.minutes})+'</span></div><nav id="stages" aria-label="'+txt('learningActivities')+'">'+stages.map((key,i)=>'<button type="button" data-stage="'+i+'" '+(S.stage===i?'aria-current="step"':'')+'>'+txt(key)+((S.m[S.page]&(1<<i))?'<span aria-hidden="true"> ✓</span><span class="visually-hidden"> · '+txt('complete')+'</span>':'')+'</button>').join('')+'</nav><section class="card" id="activity"></section>';
 $('stages').querySelectorAll('button').forEach(b=>b.onclick=()=>go(S.page,Number(b.dataset.stage)));
}
function sourcesFor(m){return '<details class="module-sources"><summary>'+txt('lessonSources')+'</summary><p class="small">'+txt('sourceLanguage')+'</p><ul>'+C.sources.filter(s=>m.sources.includes(s.id)).map(s=>'<li><a href="'+esc(/^https:\/\//.test(s.url)?s.url:'#')+'" rel="noopener noreferrer" target="_blank" lang="en" dir="ltr">'+esc(s.title)+'</a> — <bdi>'+esc(s.organization)+'</bdi></li>').join('')+'</ul></details>';}
// This optional exercise never reads or alters the graded activity or progress.
function transferExercise(m){
 const extra=window.AtlasLanguage;
 const item=H && extra?.practice(locale)?.[C.id]?.[m.id];
 if(!item || !extra.ui(locale))return '';
 const strings=extra.labels(extra.ui(locale),'lesson');
 return `<details class="transfer-lab">
  <summary>${strings.more} <span>${strings.optional}</span></summary>
  <p>${mathText(item.exercise)}</p>
  <details><summary>${strings.compareReason}</summary><p>${mathText(item.model)}</p></details>
  <p><strong>${strings.team}</strong> ${esc(item.transfer)}</p>
 </details>`;
}
function lesson(m){
 $('activity').innerHTML='<h3>'+txt('objectives')+'</h3><ul>'+m.objectives.map(o=>'<li>'+esc(o)+'</li>').join('')+'</ul><div class="reading">'+m.sections.map(s=>'<section><h3>'+esc(s.heading)+'</h3>'+p(s.paragraphs)+'</section>').join('')+'</div><h3>'+txt('keep')+'</h3><div class="takeaways">'+m.takeaways.map(x=>'<div>'+esc(x)+'</div>').join('')+'</div>'+transferExercise(m)+sourcesFor(m)+(locale!=='en'?'<div class="lesson-actions">'+btn('original',showOriginal?'originalHide':'original',true)+'</div><section id="english-reference" lang="en" dir="ltr" '+(showOriginal?'':'hidden')+'></section>':'')+'<div class="lesson-actions">'+btn('next','example')+'</div>';
 $('next').onclick=()=>{S.m[S.page]|=1;advance();};
 if($('original'))$('original').onclick=async event=>{
  const control=event.currentTarget,course=C,page=S.page;
  // A reference response may arrive after navigation or a language change.
  const current=()=>!closed&&C===course&&S.page===page&&S.stage===0&&$('original')===control;
  control.disabled=true;
  try{if(!cache.en&&H)cache.en=(await H.getCourse('en')).course;if(current()){showOriginal=!showOriginal;lesson(m);}}
  catch(_){if(current())say('languageFailed',false);}finally{if(current())control.disabled=false;}
 };
 if(showOriginal&&$('english-reference')){const original=cache.en.modules.find(x=>x.id===m.id);$('english-reference').innerHTML='<h3>'+esc(B.ui.en.originalLabel)+'</h3>'+original.sections.map(s=>'<h4>'+esc(s.heading)+'</h4>'+p(s.paragraphs)).join('');}
}
function example(m){
 const w=m.worked,step=S.example[S.page],s=w.steps[step];
 $('activity').innerHTML='<div class="eyebrow">'+txt('fictional')+'</div><h3>'+esc(w.title)+'</h3><div class="source-box"><strong>'+txt('information')+'</strong><p>'+mathText(w.source)+'</p></div><p class="small">'+txt('stepsHelp')+'</p><nav class="step-track" aria-label="'+txt('example')+'">'+w.steps.map((x,i)=>'<button type="button" data-example="'+i+'" aria-label="'+esc(t('step',{current:i+1,total:w.steps.length})+': '+x.title)+'" '+(i===step?'aria-current="step"':'')+'>'+(i+1)+'</button>').join('')+'</nav><div id="step-panel" class="step-panel" tabindex="-1"><div class="step-caption">'+txt('step',{current:step+1,total:w.steps.length})+'</div><h3>'+esc(s.title)+'</h3><p>'+mathText(s.body)+'</p></div><div class="step-actions">'+btn('step-back','previous',true,step===0)+btn('step-next','nextStep',false,step===w.steps.length-1)+'</div>'+(step===w.steps.length-1?'<h3>'+txt('result')+'</h3><div class="result-box">'+mathText(w.result)+'</div>':'')+'<div class="lesson-actions">'+btn('next','try',false,step!==w.steps.length-1)+'</div>';
 const set=i=>{S.example[S.page]=i;save(false);example(m);$('step-panel').focus({preventScroll:true});};
 $('activity').querySelectorAll('[data-example]').forEach(b=>b.onclick=()=>set(Number(b.dataset.example)));
 $('step-back').onclick=()=>set(step-1);$('step-next').onclick=()=>set(step+1);$('next').onclick=()=>{S.m[S.page]|=2;advance();};
}
function practice(m){
 const pr=m.practice,rub=rubrics[m.id]||Array(pr.rubric.length).fill(false),shown=revealed.has(m.id);
 $('activity').innerHTML='<h3>'+esc(pr.title)+'</h3>'+(pr.source?'<div class="source-box"><strong>'+txt('practiceRecord')+'</strong><p>'+mathText(pr.source)+'</p></div>':'')+'<p>'+mathText(pr.instructions)+'</p><p class="small">'+txt('practiceHelp')+'</p>'+pr.fields.map((f,i)=>'<div class="practice-field"><label for="practice-'+i+'">'+esc(f.label)+'</label><textarea id="practice-'+i+'" dir="auto" maxlength="2500" placeholder="'+esc(f.placeholder)+'">'+esc(drafts[m.id]?.[i]||'')+'</textarea></div>').join('')+'<div class="lesson-actions">'+btn('reveal',shown?'modelShown':'compare',true)+'</div><div id="practice-model" '+(shown?'':'hidden')+' tabindex="-1"><h3>'+txt('model')+'</h3><div class="result-box">'+mathText(pr.modelAnswer)+'</div><div class="rubric"><h3>'+txt('review')+'</h3><p class="small">'+txt('rubricHelp')+'</p>'+pr.rubric.map((x,i)=>'<label><input type="checkbox" data-rubric="'+i+'" '+(rub[i]?'checked':'')+'><span>'+esc(x)+'</span></label>').join('')+'</div>'+btn('practice-done','practiceDone',false,!rub.every(Boolean))+'</div>';
 pr.fields.forEach((_,i)=>{$('practice-'+i).oninput=e=>{(drafts[m.id]||=Array(pr.fields.length).fill(''))[i]=e.target.value;};});
 $('reveal').onclick=()=>{revealed.add(m.id);$('practice-model').hidden=false;$('reveal').textContent=t('modelShown');$('practice-model').focus({preventScroll:true});};
 $('activity').querySelectorAll('[data-rubric]').forEach(el=>el.onchange=()=>{rubrics[m.id]=Array.from($('activity').querySelectorAll('[data-rubric]')).map(x=>x.checked);$('practice-done').disabled=!rubrics[m.id].every(Boolean);});
 $('practice-done').onclick=()=>{S.m[S.page]|=4;advance();};
}
function choices(q,opts,name,selected){return '<fieldset class="choice-set"><legend>'+mathText(q)+'</legend>'+opts.map((x,i)=>'<label class="choice"><input type="radio" name="'+name+'" value="'+i+'" '+(selected===i?'checked':'')+'><span>'+mathText(typeof x==='string'?x:x.text)+'</span></label>').join('')+'</fieldset>';}
function check(m){
 const a=S.checks[S.page], prior=checked[m.id];
 $('activity').innerHTML=choices(m.check.question,m.check.options,'check',a)+btn('check-answer','checkAnswer')+'<div id="feedback" role="status"></div><div class="lesson-actions">'+btn('next',S.page===C.modules.length-1?'final':'nextModule',false,S.m[S.page]!==15)+'<span class="small">'+txt(S.m[S.page]===15?'complete':'finishStages')+'</span></div>';
 const display=(selected,correct)=>{$('feedback').className='feedback '+(correct?'':'incorrect');$('feedback').innerHTML='<h3>'+txt(correct?'strongest':'consider')+'</h3><p>'+mathText(m.check.options[selected].feedback)+'</p><p><strong>'+txt('why')+':</strong> '+mathText(m.check.explanation)+'</p><p><strong>'+txt('transfer')+':</strong> '+mathText(m.check.transfer)+'</p>'+(!correct?'<p>'+txt('tryAgain')+'</p>':'');};
 if(prior)display(prior.answer,prior.correct);
 $('activity').querySelectorAll('input[name="check"]').forEach(el=>el.onchange=()=>{S.checks[S.page]=Number(el.value);save(false);});
 $('check-answer').onclick=async()=>{if(busy)return;const sel=$('activity').querySelector('input[name="check"]:checked');if(!sel){say('choose',false);return;}const answer=Number(sel.value);S.checks[S.page]=answer;let correct=answer===m.check.correct;const ready=(S.m[S.page]&7)===7;
  const inputs=Array.from($('activity').querySelectorAll('input[name="check"]'));
  busy=true;$('check-answer').disabled=true;inputs.forEach(el=>el.disabled=true);
  try{if(H){const response=await H.saveModule(m.id,answer,ready);correct=response.correct;if(response.completed)S.m[S.page]=15;}else if(correct&&ready)S.m[S.page]|=8;checked[m.id]={answer,correct};display(answer,correct);save(!H);if(H)say('saved');$('next').disabled=S.m[S.page]!==15;nav();}
  catch(_){say('hostError',false);}finally{busy=false;inputs.forEach(el=>el.disabled=false);if($('check-answer'))$('check-answer').disabled=false;}
 };
 $('next').onclick=()=>go(S.page+1,0);
}
function exam(){
 const ready=complete()===C.modules.length;
 $('view').innerHTML='<div class="eyebrow">'+txt('final')+'</div><h2 id="view-title" tabindex="-1">'+txt('final')+'</h2><p class="intro">'+txt('examIntro',{count:C.final.length,pass:C.passingPercent||80})+'</p>'+(!ready?'<div class="callout"><p>'+txt('examLocked')+'</p>'+btn('continue-learning','continue')+'</div>':'<p>'+txt('examHelp')+'</p><div id="exam-questions">'+C.final.map((q,i)=>'<section class="exam-question"><h3>'+txt('questionNumber',{current:i+1,total:C.final.length})+'</h3>'+choices(q.question,q.options,'q'+i,S.exam[i])+'</section>').join('')+'</div><div class="lesson-actions">'+btn('submit','submit',false,S.submitted)+'</div>')+'<div id="exam-result" role="status"></div>';
 if(!ready){$('continue-learning').onclick=()=>go(...nextUnfinished());return;}
 C.final.forEach((_,i)=>{$('view').querySelectorAll('input[name="q'+i+'"]').forEach(el=>{el.disabled=S.submitted;el.onchange=()=>{S.exam[i]=Number(el.value);save(false);};});});
 $('submit').onclick=async()=>{if(busy)return;if(S.exam.some(x=>x<0)){say('allAnswers',false);const i=S.exam.findIndex(x=>x<0);$('view').querySelector('input[name="q'+i+'"]').focus();return;}
  const submittedAnswers=S.exam.slice();busy=true;$('submit').disabled=true;$('exam-questions').querySelectorAll('input[type="radio"]').forEach(el=>el.disabled=true);say('busy');
  try{let result;if(H){const responses=Object.fromEntries(C.final.map((q,i)=>[q.id,submittedAnswers[i]]));const signature=JSON.stringify(responses);if(signature!==hostRequestSignature){hostRequestSignature=signature;hostRequestId=crypto.randomUUID();}result=await H.submitFinal(responses,hostRequestId);}else{const count=C.final.filter((q,i)=>q.correct===submittedAnswers[i]).length;result={scorePercent:Math.round(count*100/C.final.length),passed:count*100>=(C.passingPercent||80)*C.final.length,reviewModuleIds:[...new Set(C.final.filter((q,i)=>q.correct!==submittedAnswers[i]).map(q=>q.moduleId))]};}
   S.exam=submittedAnswers;lastResult=result;S.submitted=true;S.attempt++;S.last=result.scorePercent;S.best=Math.max(S.best||0,S.last);S.passed=S.passed||result.passed;save(!H);if(H)say(result.passed?'passedSaved':'saved');exam();nav();$('exam-result').setAttribute('tabindex','-1');$('exam-result').focus({preventScroll:true});
  }catch(_){say('hostError',false);}finally{busy=false;$('exam-questions')?.querySelectorAll('input[type="radio"]').forEach(el=>el.disabled=S.submitted);if($('submit'))$('submit').disabled=S.submitted;}
 };
 if(S.submitted)showExamResult();
}
function showExamResult(){
 const r=lastResult||{passed:S.passed,scorePercent:S.last,reviewModuleIds:[]};
 $('exam-result').innerHTML='<section class="exam-result"><h3>'+txt(r.passed?'passed':'notPassed')+'</h3><p class="score">'+txt('score',{score:r.scorePercent??S.best??0})+'</p><p>'+txt('best',{score:S.best??0})+'</p>'+(r.passed?'<p>'+txt('completion')+'</p>':'<h4>'+txt('reviewModules')+'</h4><ul>'+(r.reviewModuleIds||[]).map(id=>'<li>'+esc(C.modules.find(m=>m.id===id)?.title||id)+'</li>').join('')+'</ul>')+btn('retake','retake',true)+'</section>'+(!H?'<details class="card"><summary>'+txt('answerReview')+'</summary><ol>'+C.final.map((q,i)=>'<li><strong>'+txt(S.exam[i]===q.correct?'correct':'revisit')+': '+mathText(q.question)+'</strong><p>'+mathText(q.explanation)+'</p></li>').join('')+'</ol></details>':'');
 $('retake').onclick=()=>{S.exam.fill(-1);S.submitted=false;lastResult=null;hostRequestSignature='';hostRequestId='';save(false);exam();focusTitle();};
}
function resources(){
 $('view').innerHTML='<h2 id="view-title" tabindex="-1">'+txt('resources')+'</h2><section class="card"><h3>'+txt('workbook')+'</h3><p>'+txt('printHelp')+'</p>'+btn('open-workbook','workbook')+'</section><section class="card"><h3>'+txt('crossLanguage')+'</h3><p>'+txt('crossLanguageText')+'</p><h4>'+txt('labTitle')+'</h4><div class="comparison"><div><strong>'+txt('source')+'</strong><p>'+txt('labSource')+'</p></div><div><strong>'+txt('draft')+'</strong><p>'+txt('labDraft')+'</p></div></div>'+choices(t('labQuestion'),[t('labWrong'),t('labRight')],'lab',attempts.lab??-1)+btn('lab-check','checkAnswer')+'<div id="lab-feedback" role="status"></div></section><section class="card references"><h3>'+txt('sources')+'</h3><p class="small">'+txt('sourceLanguage')+'</p><ul>'+C.sources.map(s=>'<li><a href="'+esc(/^https:\/\//.test(s.url)?s.url:'#')+'" rel="noopener noreferrer" target="_blank" lang="en" dir="ltr">'+esc(s.title)+'</a> — <bdi>'+esc(s.organization)+'</bdi></li>').join('')+'</ul></section>';
 const extra=window.AtlasLanguage;
 if(H && extra?.practice(locale)?.[C.id] && extra.ui(locale)){
  const strings=extra.labels(extra.ui(locale),'lesson');
  const scenario={AI101:'sales',RAI101:'people',AI201:'sales',AI202:'market',AI203:'people',AI301:'pilot'}[C.id];
  if(scenario)$('open-workbook').parentElement.insertAdjacentHTML('afterend',
   `<section class="card"><h3>${strings.workshop}</h3>
   <p>${strings.practiceNote}</p>
   <a target="_blank" rel="noopener noreferrer" href="/learning/business?locale=${encodeURIComponent(locale)}#${scenario}">${strings.relatedTab} ↗</a></section>`);
 }
 $('open-workbook').onclick=()=>go(-3);
 $('view').querySelectorAll('input[name="lab"]').forEach(el=>el.onchange=()=>{attempts.lab=Number(el.value);});
 $('lab-check').onclick=()=>{if(attempts.lab===undefined){say('choose',false);return;}$('lab-feedback').className='feedback '+(attempts.lab===1?'':'incorrect');$('lab-feedback').textContent=t(attempts.lab===1?'strongest':'consider')+' '+t('labFeedback');};
}
function workbook(){
 $('view').innerHTML='<h2 id="view-title" tabindex="-1">'+txt('workbook')+' · '+esc(C.title)+'</h2><p>'+txt('printHelp')+'</p><div class="lesson-actions">'+btn('print','print')+btn('back-course','backCourse',true)+'</div>'+C.modules.map((m,i)=>'<section class="card workbook-module"><h3>'+(i+1)+'. '+esc(m.practice.title)+'</h3>'+(m.practice.source?'<div class="source-box"><p>'+mathText(m.practice.source)+'</p></div>':'')+'<p>'+mathText(m.practice.instructions)+'</p>'+m.practice.fields.map((f,j)=>'<h4>'+esc(f.label)+'</h4><div class="worksheet-answer">'+esc(drafts[m.id]?.[j]||'')+'</div>').join('')+'<h4>'+txt('review')+'</h4><ul>'+m.practice.rubric.map(x=>'<li>'+esc(x)+'</li>').join('')+'</ul></section>').join('');
 $('print').onclick=()=>window.print();$('back-course').onclick=()=>go(-1);
}
function render(focus=false){shell();nav();if(closed){$('view').innerHTML='<h1 id="view-title" tabindex="-1">'+txt('closed')+'</h1>';return;}if(S.page===-3)workbook();else if(S.page===-2)resources();else if(S.page===-1)overview();else if(S.page===C.modules.length)exam();else{const m=C.modules[S.page];activityFrame(m);[lesson,example,practice,check][S.stage](m);}if(focus)focusTitle();}
async function changeLanguage(value){
 if(!allowed.has(value)||value===locale||busy){$('language').value=locale;return;}busy=true;$('language').disabled=true;
 try{if(!cache[value]){if(!H)throw Error('missing locale');const result=await H.getCourse(value);if(result.locale!==value&&result.course.locale!==value)throw Error('unexpected locale');cache[value]=result.course;}
  const candidate=cache[value];if(candidate.id!==C.id||candidate.version!==C.version||candidate.modules.map(x=>x.id).join()!==C.modules.map(x=>x.id).join()||candidate.final.map(x=>x.id).join()!==C.final.map(x=>x.id).join())throw Error('incompatible locale');
  if(H && !window.AtlasLanguage?.ui(value))await window.AtlasLanguage?.load(value);
  locale=value;C=candidate;S.locale=locale;showOriginal=false;try{localStorage.setItem('atlas-learning-locale',locale);}catch(_){}save(false);render(false);say('languageChanged');
 }catch(_){say('languageFailed',false);$('language').value=locale;}finally{busy=false;$('language').disabled=false;}
}
async function boot(){
 let preferred=new URLSearchParams(location.search).get('locale');if(!preferred){try{preferred=localStorage.getItem('atlas-learning-locale');}catch(_){}}
 if(!allowed.has(preferred))preferred='en';
 if(H){const initial=B.initial||await H.getCourse(preferred);cache[initial.locale||preferred]=initial.course;C=initial.course;locale=initial.locale||preferred;S=empty();progressFromHost(initial.progress);S.page=nextUnfinished()[0];}
 else {C=cache.en;S=empty();lms=new window.AtlasLMS();let raw='';if(lms.kind==='lms'){raw=lms.read('cmi.suspend_data');if(raw){try{const parsed=JSON.parse(raw);if(!valid(parsed))throw Error('version');S=parsed;}catch(_){readError=true;}}if(lms.read('cmi.core.credit')==='no-credit')lms.readOnly=true;if(lms.read('cmi.core.lesson_status')==='passed'){S.passed=true;const score=Number(lms.read('cmi.core.score.raw'));if(Number.isFinite(score)&&score>=80&&score<=100)S.best=score;}}
  else if(lms.kind==='preview'){try{raw=localStorage.getItem(stateKey());if(raw){const parsed=JSON.parse(raw);if(valid(parsed)){S=parsed;remember=true;}}}catch(_){}}
  if(!new URLSearchParams(location.search).has('locale')&&allowed.has(S.locale))preferred=S.locale;
  if(cache[preferred]){locale=preferred;C=cache[locale];}S.locale=locale;
 }
 if(H && !window.AtlasLanguage?.ui(locale))await window.AtlasLanguage?.load(locale);
 $('language').innerHTML=locales.map(x=>'<option value="'+esc(x.id)+'" lang="'+esc(x.id)+'" dir="'+(x.id==='ar'?'rtl':'ltr')+'">'+esc(x.native)+'</option>').join('');
 $('language').onchange=e=>changeLanguage(e.target.value);$('overview').onclick=()=>go(-1);$('resources').onclick=()=>go(-2);$('save').onclick=()=>save();$('account').onclick=()=>{location.assign('/learning');};
 $('exit').onclick=()=>{if(busy)return;if(H){closed=true;render(true);say('closed');return;}if(readError){say('readFailed',false);return;}const r=lms.finish({...S,page:S.page===-3?-2:S.page});say(r.key,r.ok);if(r.ok){closed=true;render(true);}};
 $('toc-toggle').onclick=()=>{const open=$('rail').classList.toggle('open');$('toc-toggle').setAttribute('aria-expanded',String(open));};
 render();if(readError||lms?.faultKey)say(readError?'readFailed':lms.faultKey,false);else say(H?'saved':lms.kind==='preview'?'previewHeld':'saved');
 if(!H){setInterval(()=>{if(!closed&&!readError)save(false);},20000);window.addEventListener('pagehide',()=>{if(!closed&&!readError)lms.finish({...S,page:S.page===-3?-2:S.page});});window.addEventListener('pageshow',e=>{if(e.persisted&&lms.closed){closed=true;render(true);say('closed');}});}
 window.AtlasReview={getState:()=>structuredClone(S),getLocale:()=>locale,getDrafts:()=>structuredClone(drafts),changeLanguage};
}
boot().catch(()=>{document.getElementById('view').textContent=(B.ui.en.hostError);});
})();
