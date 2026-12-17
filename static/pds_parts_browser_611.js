/* PDS internal catalog browsing only. Filters never edit catalog metadata. */
(function () {
  'use strict';
  const PAGE_SIZE = 40;
  const CATEGORY_ORDER = ['Automatic Doors','Exit Devices','Door Closers','Hinges & Pivots',
    'Locks & Latches','Smart Locks & Electronics','Gate & Garage Hardware','Levers & Knobs',
    'Deadbolts','Spring Hinges','Thresholds & Seals','Pocket & Sliding Door',
    'Storefront & Glass','Accessories & Hardware','Services','Uncategorized'];
  const text = value => value == null ? '' : String(value).trim();
  const first = (part, names) => names.map(key => text(part[key])).find(Boolean) || '';
  const normalize = value => text(value).normalize('NFKD').replace(/[\u0300-\u036f]/g,'')
    .toLowerCase().replace(/&/g,' and ').replace(/[^a-z0-9]+/g,' ').trim();
  const categoryAliases = new Map(CATEGORY_ORDER.map(name => [normalize(name),name]));
  for (const alias of ['Thresholds & Weatherseals','Thresholds and Weather Seals']) categoryAliases.set(normalize(alias),'Thresholds & Seals');
  categoryAliases.set('closers','Door Closers');
  categoryAliases.set('hinges and pivots','Hinges & Pivots');
  const partNumber = part => first(part,['part_number','Item','item','sku']);
  const manufacturer = part => first(part,['manufacturer','Manufacturer','brand']);
  const description = part => first(part,['description','Description','name','title']);

  function browseCategory(part) {
    if (part.item_type === 'service') return 'Services';
    const saved = text(part.category);
    if (saved) return categoryAliases.get(normalize(saved)) || saved;
    // Legacy items have no category. Only recognizable hardware terms are used;
    // manufacturer names alone never classify a product. Original data is untouched.
    const words = normalize([partNumber(part),description(part),part.name].join(' '));
    if (/\b(?:garage door|garage opener|gate operator|gate opener|slide gate|swing gate)\b/.test(words)) return 'Gate & Garage Hardware';
    const doorWords = words.replace(/\bautomatic door (?:bottoms?|sweeps?|seals?)\b/g,'door seal');
    if (/\b(?:automatic (?:door|sliding|swing)|pedestrian door|door operator|swing operator|sliding operator|handicap opener|low energy operator|activation sensor|presence sensor)\b/.test(doorWords)) return 'Automatic Doors';
    if (/\b(?:exit device|panic|crash bar|push bar|pushbar|rim device|latch retraction|mlrk\w*)\b/.test(words)) return 'Exit Devices';
    if (/\b(?:door closer|closer|closer arm|hold open arm|parallel arm|soffit plate|drop plate)\b/.test(words)) return 'Door Closers';
    if (/\b(?:spring hinge|self closing hinge)\b/.test(words)) return 'Spring Hinges';
    if (/\b(?:hinge|hinges|pivot|pivots)\b/.test(words)) return 'Hinges & Pivots';
    if (/\b(?:electric strike|electrical strike|electrified trim|magnetic lock|maglock|power supply|power supplies|card reader|keypad|access control|door position|smart lock|request to exit)\b/.test(words)) return 'Smart Locks & Electronics';
    if (/\b(?:deadbolt|dead lock)\b/.test(words)) return 'Deadbolts';
    if (/\b(?:lever|knob|handleset|passage set|privacy set)\b/.test(words)) return 'Levers & Knobs';
    if (/\b(?:lock|latch|strike|cylinder)\b/.test(words)) return 'Locks & Latches';
    if (/\b(?:threshold|weatherstrip|weather seal|door sweep|door bottom|drop seal)\b/.test(words)) return 'Thresholds & Seals';
    if (/\b(?:pocket door|barn door|sliding door track)\b/.test(words)) return 'Pocket & Sliding Door';
    if (/\b(?:fasteners?|shims?|lubricant|screws?|bolts?|door stops?|kick plates?)\b/.test(words)) return 'Accessories & Hardware';
    return 'Uncategorized';
  }

  function profile(part) {
    const segment = text(part.store_segment).toLowerCase();
    const category = browseCategory(part);
    const values = [manufacturer(part),partNumber(part),description(part),part.name,part.title,
      part.supplier,part.Supplier,part['Preferred Vendor'],part.supplier_quote_number,category,
      part.category,part.store_segment,part.item_type,part.finish,part.function,part.notes,
      ...(part.qb_items||[]).flatMap(r=>[r.name,r.part_number,r.list_id,r.posted_name])];
    return {part,segment,category,search:normalize(values.join(' ')),sku:normalize(partNumber(part)).replace(/ /g,'')};
  }
  const inSegment = (row, segment) => segment === 'all' ||
    (segment === 'unassigned' ? !['commercial','residential','both'].includes(row.segment) : row.segment === segment || row.segment === 'both');
  function matches(row, state) {
    return inSegment(row,state.segment) && (state.category === 'all' || row.category === state.category) &&
      normalize(state.query).replace(/\b(?:bondues|vonduprin)\b/g,'von duprin').replace(/\badams? (?:wrights?|rites?)\b/g,'adams rite').replace(/\bl +(?=9\d)/g,'l').split(/ +/).filter(Boolean).every(word => row.search.includes(word) || row.sku.includes(word));
  }
  function safeImage(value) {
    const url = text(value);
    if (/^\/moses\/part-image\/pds\/[0-9a-f]{32}\.(?:jpg|jpeg|png|webp)$/i.test(url)) return url;
    try { const parsed = new URL(url); return parsed.protocol === 'https:' && !parsed.username && !parsed.password ? parsed.href : ''; }
    catch (_) { return ''; }
  }
  function amount(value) {
    if (value == null || text(value) === '') return null;
    const number = Number(value);
    return Number.isFinite(number) && number >= 0 ? number : null;
  }
  function el(tag, className, value) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value != null) node.textContent = value;
    return node;
  }
  function button(label, className, handler) {
    const node = el('button',className,label); node.type='button'; node.addEventListener('click',handler); return node;
  }

  function mount(options) {
    const {host,searchInput} = options;
    if (!host || !searchInput) throw new Error('Catalog host and search input are required');
    const state = {segment:'all',category:'all',query:'',visible:PAGE_SIZE};
    let rows=[], tracked=new Map(), warning='', error='', loading=false;
    host.replaceChildren(); host.classList.add('pds-parts-browser');
    const filterBar=el('div','pds-parts-filters');
    const segments=el('div','pds-parts-segments'); segments.setAttribute('role','group');segments.setAttribute('aria-label','Parts storefront');
    const categoryLabel=el('label','pds-parts-category'); categoryLabel.append(el('span',null,'Category'));
    const select=el('select','input'); select.setAttribute('aria-label','Parts category'); categoryLabel.append(select);
    const reset=button('Clear filters','btn pds-parts-reset',()=>{state.segment='all';state.category='all';state.query='';state.visible=PAGE_SIZE;searchInput.value='';render();searchInput.focus();});
    filterBar.append(segments,categoryLabel,reset);
    const status=el('p','pds-parts-count');status.setAttribute('role','status');status.setAttribute('aria-live','polite');
    const notice=el('div','pds-parts-notice');notice.hidden=true;notice.setAttribute('role','status');
    const grid=el('div','pds-parts-grid');grid.setAttribute('aria-label','Saved parts');
    const more=button('Show more parts','btn pds-parts-more',()=>{const before=state.visible;state.visible+=PAGE_SIZE;renderCards();const next=grid.children[before]?.querySelector('button');if(next)next.focus();});
    const reference=el('details','commercial-reference');
    const models=[
      ['Von Duprin','98 99','Rim exit device'],
      ['Von Duprin','9827 9927','Surface vertical rod exit device'],
      ['Von Duprin','9857 9957','Three-point latch exit device'],
      ['Von Duprin','9875 9975','Mortise exit device'],
      ['Von Duprin','9847 9947','Concealed vertical rod exit device'],
      ['Adams Rite','4510','Standard deadlatch'],
      ['Adams Rite','4900','Heavy duty deadlatch'],
      ['Adams Rite','MS1850S','Deadlock'],
      ['Adams Rite','4560','Deadlatch handle'],
      ['Adams Rite','4590','Deadlatch paddle'],
      ['Adams Rite','8600','Concealed vertical rod exit device'],
      ['Adams Rite','P8800','Pullman rim exit device'],
      ['Schlage','L9010','Passage mortise lockset'],
      ['Schlage','L9050','Entrance / office mortise lockset'],
      ['Schlage','L9070','Classroom mortise lockset'],
      ['Schlage','L9080','Storeroom mortise lockset'],
      ['Schlage','L9453','Entrance / office mortise lockset with deadbolt'],
      ['Schlage','L9456','Corridor mortise lockset'],
      ['Schlage','L9473','Dormitory / bedroom mortise lockset'],
      ['Schlage','L9485','Faculty / hotel restroom mortise lockset']
    ].flatMap(([Manufacturer,codes,Description])=>codes.split(' ').map(Item=>profile({
      Manufacturer,Item,Description,id:'',store_segment:'commercial',
      category:Description.includes('exit device')?'Exit Devices':'Locks & Latches'
    })));
    function references(){
      const saved=new Set(rows.map(r=>r.sku));
      const choices=models.filter(m=>!saved.has(m.sku)&&matches(m,state));
      reference.hidden=loading||!!error||!choices.length;
      reference.open=!!state.query.trim()&&choices.length<=12;
      reference.replaceChildren(el('summary','','Commercial model guide · '+choices.length),
        el('small','','Reference only. Verify function, size, handing and finish before ordering.'));
      for(const {part} of choices){
        const row=el('div');
        row.append(el('span','',part.Manufacturer+' '+part.Item+' · '+part.Description));
        if(!options.readOnly&&options.onEdit)row.append(button('Add part','btn',()=>options.onEdit({...part})));
        reference.append(row);
      }
    }
    host.append(filterBar,status,notice,reference,grid,more);
    searchInput.setAttribute('aria-label','Search saved parts');
    searchInput.placeholder=options.readOnly?'Search part #, description or manufacturer':'Search part #, QuickBooks item, manufacturer or supplier';
    searchInput.type='search';

    function createCard(row) {
      const part=row.part, sku=partNumber(part), brand=manufacturer(part), name=description(part);
      const card=el('article','pds-part-card');card.dataset.partId=text(part.id);
      const top=el('div','pds-part-top'), identity=el('div','pds-part-identity');
      if (brand) identity.append(el('div','pds-part-brand',brand));
      const title=el('h3','pds-part-sku',sku || part.name || 'Part details');
      identity.append(title); top.append(identity);
      const imageUrl=safeImage(part.image_url);
      if(imageUrl){const image=el('img','pds-part-thumb');image.src=imageUrl;image.alt='';image.loading='lazy';image.decoding='async';image.setAttribute('referrerpolicy','no-referrer');image.addEventListener('error',()=>image.remove(),{once:true});top.append(image);}
      const detail=el('p','pds-part-description',name || 'Description not entered');detail.title=name;
      const tags=el('div','pds-part-tags');tags.append(el('span',null,row.category));
      if(part.stock_low)tags.append(el('span','pds-part-low','Low stock'));
      const price=el('div','pds-part-price'), value=amount(part.Price == null || text(part.Price)==='' ? part.price : part.Price);
      price.append(el('span',null,'Customer price'),el('strong',null,value==null?'Not entered':'$'+value.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})));
      const stock=el('div','pds-part-stock');
      if(part.item_type==='service') stock.textContent='Non-stock service';
      else {
        const balance=tracked.get(text(part.id));
        if(balance){
          stock.append(el('span',null,'Warehouse '+(balance.stock_recorded?text(balance.warehouse):'not counted')),
            el('span',null,'Vans '+text(balance.van_total)),el('span',null,'Tracked total '+text(balance.total_tracked)));
        } else stock.textContent=part.stock_recorded?'Warehouse '+text(part.stock_on_hand??0):'Warehouse not counted';
      }
      const supplier=first(part,['supplier','Supplier','Preferred Vendor']), cost=amount(part.supplier_rate);
      const supply=el('div','pds-part-supplier');
      if(supplier)supply.append(el('span',null,supplier));
      if(cost!=null)supply.append(el('span',null,'Cost $'+cost.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2})));
      if(part.supplier_quote_number)supply.append(el('span',null,'Quote '+text(part.supplier_quote_number)));
      for(const ref of part.qb_items||[]){
        const label=ref.kind==='invoice'?'QB invoice item':'QB PO item';
        supply.append(el('span',null,label+' · '+ref.name+(ref.part_number?' · Part #'+ref.part_number:'')));
      }
      const actions=el('div','pds-part-actions');
      const edit=button('View / Edit','btn',()=>options.onEdit?.(part)); edit.title='View / Edit Part';edit.setAttribute('aria-label','View or edit '+(sku||name||'part'));
      const adjust=button('Stock','btn',()=>options.onAdjustStock?.(part));adjust.title='Adjust Stock';adjust.setAttribute('aria-label','Adjust stock for '+(sku||name||'part'));adjust.disabled=part.item_type==='service';
      if(adjust.disabled)adjust.title='Services have no physical inventory';
      const docs=button('Docs','btn',()=>options.onDocuments?.(part));docs.title='Manuals & Technical Documents';docs.setAttribute('aria-label','Documents for '+(sku||name||'part'));
      if (!options.readOnly) actions.append(edit,adjust);
      actions.append(docs);
      card.append(top,detail,tags);
      if (!options.readOnly) card.append(price);
      card.append(stock);
      if(!options.readOnly && supply.childNodes.length)card.append(supply);
      const product=safeImage(part.product_url);
      if(!options.readOnly && product.startsWith('https:')){const link=el('a','pds-part-product','Product website ↗');link.href=product;link.target='_blank';link.rel='noopener noreferrer';card.append(link);}
      card.append(actions);return card;
    }

    function renderCards() {
      references();
      const selected=rows.filter(row=>matches(row,state));
      const visible=selected.slice(0,state.visible);
      grid.replaceChildren(...visible.map(createCard));
      if(!rows.length&&!loading&&!error)grid.append(el('p','pds-parts-empty','No saved parts yet. Add a part or import your catalog to get started.'));
      else if(!selected.length&&!loading&&!error)grid.append(el('p','pds-parts-empty','No parts match these filters. Try another search or clear the filters.'));
      status.textContent=loading?'Loading parts…':error?'Parts could not be refreshed.':`Showing ${visible.length.toLocaleString()} of ${selected.length.toLocaleString()} matching parts · ${rows.length.toLocaleString()} saved`;
      more.hidden=selected.length<=state.visible||loading||!!error;
      more.textContent='Show next '+Math.min(PAGE_SIZE,Math.max(0,selected.length-state.visible))+' parts';
      grid.setAttribute('aria-busy',String(loading));
      notice.replaceChildren();notice.hidden=!warning&&!error;
      if(error){notice.append(el('span',null,error));if(options.onRetry)notice.append(button('Retry','btn',()=>options.onRetry()));}
      else if(warning)notice.textContent=warning;
      reset.hidden=state.segment==='all'&&state.category==='all'&&!state.query;
    }
    function render() {
      segments.replaceChildren();
      const segmentOptions=[['all','All Parts'],['commercial','Commercial'],['residential','Residential']];
      if(rows.some(row=>inSegment(row,'unassigned'))||state.segment==='unassigned')segmentOptions.push(['unassigned','Unassigned']);
      for(const [value,label] of segmentOptions){
        const count=rows.filter(row=>inSegment(row,value)).length;
        const tab=button(label,'pds-parts-segment',()=>{state.segment=value;state.visible=PAGE_SIZE;render();});
        tab.append(el('span','pds-parts-segment-count',count.toLocaleString()));tab.setAttribute('aria-pressed',String(state.segment===value));segments.append(tab);
      }
      const categories=[...new Set(rows.map(row=>row.category))];
      if(state.category!=='all'&&!categories.includes(state.category))categories.push(state.category);
      categories.sort((a,b)=>{const ai=CATEGORY_ORDER.indexOf(a),bi=CATEGORY_ORDER.indexOf(b);return (ai<0?999:ai)-(bi<0?999:bi)||a.localeCompare(b);});
      select.replaceChildren(new Option('All categories','all'));
      for(const category of categories){const count=rows.filter(row=>row.category===category&&inSegment(row,state.segment)).length;select.add(new Option(category+' ('+count.toLocaleString()+')',category));}
      select.value=state.category;renderCards();
    }
    select.addEventListener('change',()=>{state.category=select.value;state.visible=PAGE_SIZE;renderCards();});
    const onSearch=()=>{state.query=searchInput.value;state.visible=PAGE_SIZE;renderCards();};
    const onEnter=event=>{if(event.key==='Enter'){event.preventDefault();onSearch();}};
    searchInput.addEventListener('input',onSearch);searchInput.addEventListener('keydown',onEnter);
    render();
    return {
      setLoading(){loading=true;error='';renderCards();},
      setError(message){loading=false;error=text(message)||'Parts could not be loaded. Please retry.';renderCards();},
      setItems(items,details={}){rows=(Array.isArray(items)?items:[]).filter(part=>part&&typeof part==='object').map(profile);tracked=details.tracked instanceof Map?details.tracked:new Map();warning=text(details.warning);error='';loading=false;render();},
      destroy(){searchInput.removeEventListener('input',onSearch);searchInput.removeEventListener('keydown',onEnter);host.replaceChildren();},
    };
  }
  window.PDSPartsBrowser={mount};
})();
