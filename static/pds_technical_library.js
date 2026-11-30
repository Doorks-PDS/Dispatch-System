/* PDS 6.02: authenticated technical references. Document text is never HTML. */
(() => {
  'use strict';
  const API = '/pds/technical-documents/api';
  const $ = (id) => document.getElementById(id);
  const TYPES = {
    installation_manual: 'Installation manual', service_manual: 'Service manual',
    user_manual: 'Owner / user manual', parts_breakdown: 'Parts breakdown',
    technical_catalog: 'Technical catalog', wiring_diagram: 'Wiring diagram',
    datasheet: 'Data sheet', instruction_sheet: 'Instruction sheet', template: 'Template'
  };
  const RELATIONS = {exact_part:'Exact part / model',system_manual:'Host system manual',family_reference:'Family reference'};
  const state = {partId:new URLSearchParams(location.search).get('part_id') || '',part:null,canManage:false,
    scope:'part',offset:0,limit:24,total:0,items:[],generation:0,detail:null,reviewLink:null};
  const node = (tag, className, text) => {const el=document.createElement(tag);if(className)el.className=className;if(text!==undefined)el.textContent=String(text);return el;};
  const button = (text, cls, click) => {const el=node('button','button '+(cls||'secondary'),text);el.type='button';if(click)el.addEventListener('click',click);return el;};
  const safeUrl = (value) => {try {const url=new URL(String(value||''),location.origin);return (url.origin===location.origin && url.pathname.startsWith('/pds/technical-documents/')) || url.protocol==='https:' ? url.href : '';} catch(_){return '';}};
  const externalLink = (label, value, cls='button secondary') => {const href=safeUrl(value);if(!href)return null;const a=node('a',cls,label);a.href=href;a.target='_blank';a.rel='noopener noreferrer';return a;};
  const fileUrl = (doc,page) => (doc.file_url || API+'/documents/'+encodeURIComponent(doc.id)+'/file')+(page?'#page='+page:'');
  const isVerified = link => link.verification==='verified';
  const isSeed = link => link.origin==='reviewed_seed';
  const size = b => Number(b)>=1048576?(Number(b)/1048576).toFixed(1)+' MB':Math.max(1,Math.round(Number(b||0)/1024))+' KB';
  const status = (id,message,error=false) => {$(id).textContent=message||'';$(id).classList.toggle('error',error);};
  async function request(path, options={}) {
    const response=await fetch(path.startsWith('/data/')?path:API+path,{credentials:'same-origin',...options});
    const payload=await response.json().catch(()=>({}));
    if(!response.ok){let message=payload.detail||payload.error||response.statusText;if(Array.isArray(message))message=message.map(x=>x.msg||'Invalid input').join('; ');if(typeof message==='object')message=JSON.stringify(message);throw Error(response.status===401?'Sign in to PDS, then reopen the technical library.':response.status===403?'This library is available to authorized staff in the PDS workspace.':message);}
    return payload;
  }
  function populateOptions(select, values, label) {
    const chosen=select.value;select.replaceChildren(new Option(label,''));
    for(const value of values){const v=typeof value==='string'?value:value.value||value.id;select.append(new Option(TYPES[v]||v,v));}
    if([...select.options].some(x=>x.value===chosen))select.value=chosen;
  }
  populateOptions($('document-type'),Object.keys(TYPES),'All document types');
  populateOptions($('upload-form').elements.document_type,Object.keys(TYPES),'Choose a document type');
  for(const el of document.querySelectorAll('[data-close]'))el.addEventListener('click',()=>$(el.dataset.close).close());
  function openModal(id){$(id).showModal();}
  function linkedForPart(doc){return (doc.links||[]).filter(l=>!state.part || (l.part_id && String(l.part_id)===state.partId) || ((l.manufacturer||'').trim().toLowerCase()===state.part.manufacturer.trim().toLowerCase()&&(l.part_number||'').trim().toLowerCase()===state.part.part_number.trim().toLowerCase()));}
  function renderPart(){
    const el=$('part-context');el.replaceChildren();el.hidden=!state.part;
    $('upload-document').hidden=!state.canManage;
    $('upload-document').textContent=state.part?'＋ Upload document':'＋ Attach a document';
    if(!state.part){$('scope-note').textContent='Shared documents appear once. Each part link keeps its own model, revision, and page references.';return;}
    const copy=node('div','part-copy');copy.append(node('small','',state.scope==='part'?'DOCUMENTS FOR THIS SAVED PART':'FIND A DOCUMENT TO LINK'),node('strong','',state.part.manufacturer+' · '+state.part.part_number),node('p','',state.part.description||''));
    const actions=node('div','part-buttons');actions.append(button(state.scope==='part'?'Find another document':'Show linked documents','secondary',()=>{state.scope=state.scope==='part'?'all':'part';state.offset=0;load();}),button('Clear part','quiet',()=>{state.partId='';state.part=null;state.scope='all';const url=new URL(location.href);url.searchParams.delete('part_id');history.replaceState(null,'',url);state.offset=0;load();}));
    el.append(copy,actions);
    $('scope-note').textContent=state.scope==='part'?'Showing links for this exact manufacturer and part number. Read each link’s model and revision limits.':'Browse the library, open a document, and attach it to the selected part after checking the match.';
  }
  function filterLocal(items){
    const query=$('search').value.trim().toLowerCase(),maker=$('manufacturer').value,type=$('document-type').value;
    return items.filter(d=>(!maker||d.manufacturer===maker)&&(!type||d.document_type===type)&&(!query||[d.title,d.manufacturer,d.document_number,...(d.models||[]),...(d.links||[]).map(l=>l.part_number)].join(' ').toLowerCase().includes(query)));
  }
  async function load(){
    const generation=++state.generation;status('status','Loading documents…');
    try{
      let result;
      if(state.partId && state.scope==='part'){
        result=await request('/parts/'+encodeURIComponent(state.partId));if(generation!==state.generation)return;
        state.part=result.part;const filtered=filterLocal(result.items||[]);state.total=filtered.length;state.items=filtered.slice(state.offset,state.offset+state.limit);
        if(result.items?.length)populateOptions($('manufacturer'),[...new Set(result.items.map(d=>d.manufacturer))].sort(),'All manufacturers');
      }else{
        if(state.partId && !state.part){const p=await request('/parts/'+encodeURIComponent(state.partId));if(generation!==state.generation)return;state.part=p.part;}
        const qs=new URLSearchParams({q:$('search').value.trim(),manufacturer:$('manufacturer').value,document_type:$('document-type').value,offset:state.offset,limit:state.limit});
        result=await request('/documents?'+qs);if(generation!==state.generation)return;state.total=result.total||0;state.items=result.items||[];
        if(result.manufacturers)populateOptions($('manufacturer'),result.manufacturers,'All manufacturers');
      }
      state.canManage=!!result.can_manage;renderPart();renderCards();status('status','');
    }catch(error){if(generation!==state.generation)return;status('status',error.message,true);$('result-count').textContent='Library unavailable';$('documents').replaceChildren();}
  }
  function renderCards(){
    $('result-count').textContent=state.total.toLocaleString()+' document'+(state.total===1?'':'s');
    $('result-context').textContent=state.part&&state.scope==='part'?'Exact part links':'Browse by manufacturer and model';
    const grid=$('documents');grid.replaceChildren();
    for(const doc of state.items){
      const card=node('article','document-card');const top=node('div','doc-top');top.append(node('div','doc-symbol','PDF'),node('span','doc-type',TYPES[doc.document_type]||doc.document_type));
      const title=node('h3','doc-title',doc.title);const meta=[doc.revision?'Rev '+doc.revision:'Revision not stated',doc.page_count+' pages',size(doc.byte_size)].join(' · ');
      const models=node('div','model-list');for(const model of (doc.models||[]).slice(0,4))models.append(node('span','model-chip',model));if((doc.models||[]).length>4)models.append(node('span','model-chip','+'+(doc.models.length-4)+' models'));
      const links=state.part?linkedForPart(doc):(doc.links||[]),verified=links.filter(isVerified),pending=links.filter(l=>!isVerified(l));
      let label=verified.length?(state.part?'Reviewed part link':'Reviewed links for '+verified.length+' part'+(verified.length===1?'':'s')):'Model reference · check applicability';
      if(pending.length)label=verified.length?label+' · '+pending.length+' needs review':'Needs review before Moses uses this link';
      const mapping=node('p','mapping-state'+(!verified.length&&pending.length?' pending':''),label);
      const actions=node('div','card-actions');const pdf=externalLink('Open PDF ↗',fileUrl(doc),'button open-pdf');if(pdf)actions.append(pdf);actions.append(button('Details & pages','secondary',()=>showDetail(doc)));
      card.append(top,node('div','maker',doc.manufacturer),title,node('p','doc-meta',meta),models,mapping,actions);grid.append(card);
    }
    if(!state.items.length){const empty=node('div','empty-state');empty.append(node('h3','',state.part?'No linked documents found':'No matching documents'),node('p','',state.part?'Try “Find another document” to look for a verified model reference, or upload a PDF for review.':'Try a different part number, model or manufacturer.'));grid.append(empty);}
    $('previous').hidden=state.offset===0;$('next').hidden=state.offset+state.limit>=state.total;$('page-label').textContent=state.total?`${state.offset+1}–${Math.min(state.offset+state.limit,state.total)} of ${state.total}`:'';
  }
  function fact(dl,title,value){const box=node('div');box.append(node('dt','',title),node('dd','',value||'Not stated'));dl.append(box);}
  function showDetail(doc){
    state.detail=doc;const body=$('document-detail');body.replaceChildren();const header=node('div','detail-header');header.append(node('div','maker',doc.manufacturer),node('h2','',doc.title));
    const actions=node('div','detail-links');const file=externalLink('Open original PDF ↗',fileUrl(doc),'button primary');if(file)actions.append(file);const source=externalLink('Manufacturer / source ↗',doc.source_page_url||doc.source_url);if(source)actions.append(source);
    if(state.part&&state.canManage)actions.append(button('Link to '+state.part.part_number,'secondary',()=>attachExisting(doc)));
    const facts=node('dl','detail-facts');fact(facts,'Document type',TYPES[doc.document_type]);fact(facts,'Document number',doc.document_number);fact(facts,'Revision',doc.revision);fact(facts,'Publication date',doc.publication_date);fact(facts,'Models listed',(doc.models||[]).join(', '));fact(facts,'Source checked',doc.checked_date);fact(facts,'PDF',doc.page_count+' pages · '+size(doc.byte_size));fact(facts,'Text extraction',doc.text_status==='image_only'?'Image-only PDF — read the original':doc.text_status||'Not stated');
    if(doc.source_class)fact(facts,'Source',doc.source_class==='public_archive_manufacturer_original'?'Archived manufacturer document':['manufacturer_public_original','official_public_manufacturer'].includes(doc.source_class)?'Public manufacturer document':doc.source_class);
    body.append(header,actions,facts);
    if(doc.source_class==='public_archive_manufacturer_original')body.append(node('p','review-notice','Archived reference: verify the equipment generation and document revision. This is not a statement that these are the latest service instructions.'));
    if(doc.text_status==='ocr_search_aid')body.append(node('p','review-notice','Scanned document: extracted text is a search aid. Read the original drawing for dimensions, wiring values and procedures.'));
    if(doc.notes)body.append(node('p','muted',doc.notes));
    const section=node('section','detail-section');section.append(node('h3','',state.part?'Links for this part':'Reviewed part mappings'));
    const links=state.part?linkedForPart(doc):(doc.links||[]);
    for(const link of links){const box=node('article','link-item'+(!isVerified(link)?' pending':''));box.append(node('strong','',link.manufacturer+' · '+link.part_number),node('p','',(isVerified(link)?'Reviewed':'Needs review')+' · '+(RELATIONS[link.relation]||link.relation)),node('p','',link.applicability||''));if(link.evidence)box.append(node('p','',link.evidence));
      const row=node('div','link-actions');for(const page of link.pages||[]){const pageLink=externalLink('PDF p. '+page,fileUrl(doc,page),'page-link');if(pageLink)row.append(pageLink);}
      if(state.canManage&&!isSeed(link)){row.append(button(isVerified(link)?'Review again':'Review & confirm','secondary',()=>openReview(doc,link)),button('Remove this link','quiet',()=>removeLink(link)));}
      box.append(row);section.append(box);
    }
    if(!links.length)section.append(node('p','muted','No reviewed link to this part. Matching a manufacturer alone does not establish compatibility.'));
    const pageSection=node('section','detail-section');pageSection.append(node('h3','','Read a PDF page'));
    const toolbar=node('div','page-toolbar'),pageInput=node('input');pageInput.type='number';pageInput.min='1';pageInput.max=String(doc.page_count);pageInput.value=String(links[0]?.pages?.[0]||1);pageInput.setAttribute('aria-label','PDF page number');const text=node('div','page-text','Select a PDF page to read its extracted text. Open the original for diagrams and printed scales.');text.setAttribute('role','region');text.setAttribute('aria-label','Extracted PDF page');
    const read=button('Read page','secondary',async()=>{const page=Number(pageInput.value);if(!Number.isInteger(page)||page<1||page>doc.page_count){text.textContent='Enter a page between 1 and '+doc.page_count+'.';return;}read.disabled=true;text.textContent='Loading page…';try{const data=await request('/documents/'+encodeURIComponent(doc.id)+'/pages?page='+page);const row=data.pages?.find(p=>p.page===page)||data;const extracted=row.text||data.text||'';text.textContent=extracted||'No extractable text on this page. Open the original PDF to read the image or diagram.';}catch(error){text.textContent=error.message;}finally{read.disabled=false;}});toolbar.append(pageInput,read,node('span','muted','PDF viewer page number'));pageSection.append(toolbar,text);body.append(section,pageSection);if(!$('document-dialog').open)openModal('document-dialog');
  }
  function attachExisting(doc){
    if(!state.part||!state.canManage)return;
    state.detail=doc;$('link-form').reset();$('link-document-label').textContent=doc.title+' → '+state.part.manufacturer+' '+state.part.part_number;status('link-status','');openModal('link-dialog');
  }
  $('link-form').addEventListener('submit',async e=>{e.preventDefault();const form=e.currentTarget,submit=form.querySelector('[type=submit]');submit.disabled=true;try{await request('/links',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({document_id:state.detail.id,part_id:state.partId,relation:form.elements.relation.value,applicability:form.elements.applicability.value.trim()})});$('link-dialog').close();$('document-dialog').close();state.scope='part';state.offset=0;await load();status('status','Document linked. Open Details & pages to review and confirm the match.');}catch(error){status('link-status',error.message,true);}finally{submit.disabled=false;}});
  async function removeLink(link){
    if(!confirm('Remove this document link from '+link.part_number+'? The PDF and links to other parts will stay in the library.'))return;
    try{await request('/links/'+encodeURIComponent(link.id),{method:'DELETE'});$('document-dialog').close();await load();}catch(error){alert(error.message);}
  }
  function openReview(doc,link){
    state.reviewLink=link;const form=$('review-form');form.reset();form.elements.pages.value=(link.pages||[]).join(', ');form.elements.applicability.value=link.applicability||'';form.elements.evidence.value=link.evidence||'';$('review-document-label').textContent=doc.title+' · '+link.manufacturer+' '+link.part_number;$('review-file').href=fileUrl(doc);status('review-status','');openModal('review-dialog');
  }
  $('review-form').addEventListener('submit',async e=>{
    e.preventDefault();const form=e.currentTarget,submit=form.querySelector('[type=submit]');const raw=form.elements.pages.value.trim();if(!/^\d+(\s*,\s*\d+)*$/.test(raw)){status('review-status','Enter PDF page numbers separated by commas, such as 1, 4, 7.',true);return;}const pages=[...new Set(raw.split(',').map(Number))];submit.disabled=true;
    try{await request('/links/'+encodeURIComponent(state.reviewLink.id)+'/verify',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pages,applicability:form.elements.applicability.value.trim(),evidence:form.elements.evidence.value.trim(),confirmation:form.elements.confirmation.checked})});$('review-dialog').close();$('document-dialog').close();await load();status('status','Reviewed link saved. Moses can now use its cited document pages.');}catch(error){status('review-status',error.message,true);}finally{submit.disabled=false;}
  });
  $('choose-part').addEventListener('click',()=>{openModal('part-dialog');$('part-search').focus();});
  let partTimer,partGeneration=0;
  $('part-search').addEventListener('input',()=>{clearTimeout(partTimer);const gen=++partGeneration;partTimer=setTimeout(async()=>{const query=$('part-search').value.trim();$('part-results').replaceChildren();if(query.length<2){status('part-search-status','Enter at least two characters.');return;}status('part-search-status','Finding saved parts…');try{const data=await request('/data/parts?'+new URLSearchParams({q:query,limit:20}));if(gen!==partGeneration)return;const parts=data.items||[];status('part-search-status',parts.length?'Select the exact manufacturer and part number.':'No saved parts match. Save the part in Parts List first.');for(const p of parts){const maker=p.Manufacturer||p.manufacturer||'',mpn=p.Item||p.item||p.part_number||'';const choose=node('button','part-pick');choose.type='button';choose.append(node('strong','',maker+' · '+mpn),node('span','',p.Description||p.description||''));choose.addEventListener('click',()=>{state.partId=String(p.id);state.part=null;state.scope='part';state.offset=0;$('search').value='';$('manufacturer').value='';$('document-type').value='';const url=new URL(location.href);url.searchParams.set('part_id',state.partId);history.replaceState(null,'',url);$('part-dialog').close();load();});$('part-results').append(choose);}}catch(error){if(gen===partGeneration)status('part-search-status',error.message,true);}},250);});
  $('upload-document').addEventListener('click',()=>{if(!state.part){openModal('part-dialog');$('part-search').focus();return;}$('upload-form').reset();$('upload-form').elements.manufacturer.value=state.part.manufacturer;$('upload-part-label').textContent=state.part.manufacturer+' · '+state.part.part_number;status('upload-status','');openModal('upload-dialog');});
  $('upload-form').addEventListener('submit',async e=>{
    e.preventDefault();const form=e.currentTarget,file=form.elements.file.files[0],submit=form.querySelector('[type=submit]');if(!file||file.size>50*1024*1024){status('upload-status','Choose a PDF no larger than 50 MB.',true);return;}const data=new FormData(form);data.set('part_id',state.partId);submit.disabled=true;status('upload-status','Uploading and reading PDF pages…');
    try{await request('/uploads',{method:'POST',body:data});$('upload-dialog').close();state.scope='part';state.offset=0;await load();status('status','Upload saved. Open Details & pages to review its model match and supporting pages.');}catch(error){status('upload-status',error.message,true);}finally{submit.disabled=false;}
  });
  let queryTimer;$('search').addEventListener('input',()=>{clearTimeout(queryTimer);queryTimer=setTimeout(()=>{state.offset=0;load();},250);});
  for(const id of ['manufacturer','document-type'])$(id).addEventListener('change',()=>{state.offset=0;load();});
  $('clear-filters').addEventListener('click',()=>{$('search').value='';$('manufacturer').value='';$('document-type').value='';state.offset=0;load();});
  $('previous').addEventListener('click',()=>{state.offset=Math.max(0,state.offset-state.limit);load();});$('next').addEventListener('click',()=>{state.offset+=state.limit;load();});
  load();
})();
