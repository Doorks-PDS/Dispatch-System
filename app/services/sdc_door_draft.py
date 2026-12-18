"""Collect a custom Saddleback estimate in one private Atlas thread. No order or send."""
import re
from collections import Counter
from decimal import Decimal

START = re.compile(r"\b(?:draft|create|write|make|put together|prepare|need|start|build)\b.{0,70}?\b(?:quote|estimate|proposal)\b|^(?:atlas[, ]+)?(?:estimate|quote|proposal)\b",re.I)
COUNT = {"a":1, "an":1, "one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"a pair of":2,"pair of":2}
FEATURES = {
    'species': r"white oak|red oak|walnut|oak|pine|alder|maple|cherry|mahogany|birch|poplar|teak|wood",
    'panel': r"rattan|cane|glass|solid panel|reeded glass|slatted|shaker",
    'style': r"sliding|barn|bifold|bi-fold|hinged|pocket|french",
    'finish': r"matte black|unfinished|natural finish|clear coat|clear finish|painted white|primed|satin finish",
    'delivery': r"local pickup|pick[ -]?up|ship(?:ping)?|delivery",
}
DIM = re.compile(r'(?<![\d./-])(\d{1,3}(?:\.\d{1,3})?)\s*(?:"|inches?|in\.?|”)?\s*(?:x|×|by)\s*(\d{1,3}(?:\.\d{1,3})?)\s*(?:"|inches?\b|in\b|”)?(?![\d/]|\.\d)',re.I)
SCOPE = re.compile(r"\b(?:doors?|cane|rattan|bifold|slats?|shaker)\b",re.I)
PICK = re.compile(r"(?:yes[, ]+)?(?:use|choose|go with|select)?\s*(?:the |option |#)?(first|second|third|one|two|three|[123]|that)(?: one| product)?[.! ]*",re.I)


def _clean(text):
    return ' '.join(text.replace('’',"'").split()).strip(' ,.')


def _capture(state, key, values):
    values = list(dict.fromkeys(v for v in values if v))
    if len(values)==1:
        state[key]=values[0]
    elif values:
        state.pop(key,None)


def extract(text, state):
    # Corrections replace one field. Competing values remain unanswered.
    for piece in re.split(r"\b(?:actually|correction|i meant|sorry)\b", text, flags=re.I):
        if not piece.strip():continue
        if re.search(r"\b(?:customer|client)(?:'s)?(?: name)?(?: is|:| named| will be)\s+",piece,re.I):
            name = re.search(r"\b(?:customer|client)(?:'s)?(?: name)?(?: is|:| named| will be)\s+([^,.;!?]{1,90})",piece,re.I)
        else:
            name = re.search(r"\b(?:estimate|quote|proposal) for (?!a\b|an\b|one\b|two\b|three\b|four\b|\d)([^,.;!?]{1,90})",piece,re.I)
        if name:
            value=re.split(r"\s+(?:at|for|and|who|with|wants|needs|address|email|located|it's|is looking)\b",name[1],1,flags=re.I)[0]
            if value and not SCOPE.search(value) and not re.search(r'@|\d|\b(?:unknown|TBD|it|this|them|us|our|me)\b',value,re.I):
                state['customer']=value.strip()
        addr=re.search(r"\b(?:address(?: is|:)?|at|located at|ship to)\s+(\d{1,7}\s+(?!x\b|by\b)[\w ,.'#-]{3,130})",piece,re.I)
        if addr:
            address=re.split(r"(?:\.\s+(?=[A-Z])|[, ]+(?:and|we|they|my|he|she|it|email|i|with|for|customer|the|make|call)\b|(?<=\d{5})[, ])",addr[1],1,flags=re.I)[0]
            state['address']=address.rstrip(',. ')
        emails=re.findall(r"[\w.+'-]+@[\w.-]+\.[a-z]{2,}\b",piece,re.I)
        if re.search(r"\b(?:no email|remove (?:the )?email|don't have (?:an? |the )?email)",piece,re.I):
            state.pop('email',None)
        else:_capture(state,'email',emails)
        # Keep names, addresses and email domains out of the material selection.
        if name and state.get('customer'):
            piece=piece.replace(state['customer'],' ',1)
        if addr:
            piece=piece.replace(state['address'],' ',1)
        for email in emails:
            piece=piece.replace(email,' ')
        for key, pattern in FEATURES.items():
            values=[]
            unsure=False
            for m in re.finditer(r"\b(?:"+pattern+r")\b",piece,re.I):
                if re.search(r"\b(?:maybe|possibly|might be|could be|or|considering|not sure about|undecided on)\s+$",piece[:m.start()],re.I):
                    unsure=True
                    continue
                if re.search(r"\b(?:not|no|without|instead of|don't want)\s+$",piece[:m.start()],re.I):
                    if state.get(key)==m[0].lower():state.pop(key)
                    continue
                values.append(m[0].lower())
            if unsure:state.pop(key,None)
            else:_capture(state,key,values)
        dims=DIM.findall(piece)
        if dims:
            if re.search(r"\b(?:maybe|possibly|about|roughly|around|approximately)\s+\d",piece,re.I):
                state.pop('dimensions',None)
            elif re.search(r"\b(?:cm|mm|feet|meters|foot|ft)\b|\d\s*['′]|\d\s+\d/\d",piece,re.I):
                state.pop('dimensions',None)
            else:
                _capture(state,'dimensions',[f'{w} × {h}'+(' in' if re.search(r'(?:\d ?["”]|\d (?:in\b|inches))',piece,re.I) else '') for w,h in dims if Decimal(w)>0 and Decimal(h)>0])
        cleaned=DIM.sub(' ',piece)
        counts=re.findall(r"\b(a pair of|pair of|one|two|three|four|five|six|an?|\d{1,2})\s+(?:(?:custom|new|interior|exterior|wooden|"+'|'.join(FEATURES.values())+r")\s+){0,6}doors?\b",cleaned,re.I)
        counts+=re.findall(r"\b(?:qty|quantity|make it|make that|change (?:it|quantity) to)[: ]+(one|two|three|four|five|six|\d{1,2})\b",cleaned,re.I)
        if re.search(r"\b(?:maybe|roughly|around|possibly|about|approximately)\s+(?:one|two|three|four|five|six|a pair|\d{1,2})\b",cleaned,re.I) and counts:
            state.pop('quantity',None)
            counts=[]
        _capture(state,'quantity',[COUNT.get(n.lower(),int(n) if n.isdigit() else 0) for n in counts])
        prices=re.findall(r"(?<![\d.,-])\$\s*(\d{1,6}(?:,\d{3})?(?:\.\d\d)?)\s*(?:each|per (?:door|unit)|a door)\b",piece,re.I)
        if '$' in piece:
            state.pop('rate',None)
            if len(prices)==1 and piece.count('$')==1 and not re.search(r"\b(?:maybe|around|possibly|about|cost|budget|might|roughly|approximately|not|if)\b.{0,22}\$",piece,re.I):
                state['rate']=prices[0].replace(',','')
        if re.search(r"\b(?:remove|clear|leave out) (?:the )?(?:price|pricing|rate)\b",piece,re.I):
            state.pop('rate',None)


def choices(request,state):
    from app.routers.workspaces import location, load
    words={state[k] for k in ('species','panel','style') if k in state}
    if not words:return []
    found=[]
    by_sku=Counter()
    for row in load(location(request,'sdc','products')):
        if not isinstance(row,dict) or row.get('active') is False or row.get('archived'):continue
        sku=str(row.get('sku') or row.get('part_number') or '').strip()
        by_sku[sku.casefold()]+=1
        name=str(row.get('name') or '').strip()
        body=' '.join([name,str(row.get('description') or '')]).lower()
        if not sku or not name or not re.search(r'\bdoors?\b',body):continue
        score=sum(bool(re.search(r'\b'+re.escape(w)+r'\b',body)) for w in words)
        incompatible=any(k in state and re.search(r'\b(?:'+FEATURES[k]+r')\b',body)
                         and not re.search(r'\b'+re.escape(state[k])+r'\b',body) for k in ('panel','species','style'))
        if score and not incompatible:
            found.append((score,sku,name[:90]))
    return [dict(sku=s,name=n) for score,s,n in sorted(found,key=lambda f:(-f[0],f[1]))[:3]
            if by_sku[s.casefold()]==1]


def reply(request,payload):
    if (request.session.get('active_platform')!='sdc' or request.state.auth_role!='office_admin'
            or not payload.saved_thread or payload.saved_thread!=getattr(request.state,'jesus_thread',None)):
        return
    text=_clean(payload.message)
    if re.search(r'\b(?:PDS|Moses|QuickBooks|Priority Door Systems|campaign|software|purchase order|invoice)\b',text,re.I):
        return
    previous=getattr(request.state,'sdc_quote',{}) or {}
    start=START.search(text) and SCOPE.search(text)
    resume=re.fullmatch(r"(?:show|resume|continue|open|review)(?: me)? (?:the |my |that )?(?:last |sdc )?(?:door |custom door )?(?:quote|estimate|proposal)(?: draft)?",text,re.I)
    state={} if start else dict(previous)
    if not start and (not state or state.get('paused') and not resume):return
    if start and re.search(r"\b(?:existing|saved|prior|previous|approved) (?:door )?(?:estimate|proposal|quote)\b",text,re.I):return
    def result(answer, nav=None):
        return dict(workspace='sdc',answer=answer,read_only=True,navigation=nav or [],matches=[],sdc_quote=state)
    if re.fullmatch(r"(?:cancel|discard|forget|stop|never ?mind)(?: (?:the |this )?(?:draft|estimate|quote))?",text,re.I):
        state.clear()
        return result('Door estimate closed. No document was saved or sent.')
    state.pop('paused',None)
    ask=re.search(r"\b(?:what(?:'s| else| is| do)|anything|which|how much)\b.*\b(?:missing|needed|left|need|products?|options?|total|price|cost)\b",text,re.I)
    pick=PICK.fullmatch(text) if not start and state.get('options') else None
    if not start and re.fullmatch(r"(?:keep (?:it|this) custom|neither|remove (?:the )?product|custom)",text,re.I):
        state.pop('selected',None)
        state['custom']=True
    elif not start and re.fullmatch(r"(?:please )?(?:send|email|save|approve)(?: it| this| the (?:quote|estimate))?(?: now)?",text,re.I):
        return result('Open the estimate editor to review and save a document. Sending requires separate approval. Say “review my door quote” to reopen the draft.')
    elif pick:
        index={'that':1 if len(state['options'])==1 else 0,'first':1,'second':2,'third':3,**COUNT}.get(pick[1].lower(),int(pick[1]) if pick[1].isdigit() else 0)
        if not 1<=index<=len(state['options']):return result('Which product number should I use?')
        selected=state['options'][index-1]
        if selected not in choices(request,state):
            state.pop('options',None)
            return result('The product list changed. Say “review my door quote” to see current options.')
        state['selected']=selected
    elif start or not (resume or ask):
        if not start and re.search(r'^(?:send|approve|post|pay|save|look up|email (?:this|it|them)|search|show|create|draft)\b',text,re.I):return
        old=dict(state)
        extract(text,state)
        if old==state and not start and not re.search(r"\b(?:finish|quantity|doors?|email|species|dimension|address|price|size|material|customer)\b",text,re.I):return
        if old.get('customer') and old['customer']!=state.get('customer'):
            # A new name must never retain the prior customer's address or price.
            state.clear()
            extract(text,state)
        if any(old.get(k)!=state.get(k) for k in ('species','panel','style','dimensions','finish')):
            state.pop('selected',None)
            if '$' not in text:state.pop('rate',None)
    options=[] if state.get('custom') else choices(request,state)
    state['options']=options
    if state.get('selected') not in options:state.pop('selected',None)
    selection=state.get('selected',{})
    parts=[state[k] for k in ('species','panel','style') if state.get(k)]
    description=' '.join(parts+['door']).capitalize()
    if state.get('dimensions'):description+=' · '+state['dimensions']
    if state.get('finish'):description+=' · '+state['finish']
    if selection:description+=' · '+selection['name']
    qty=state.get('quantity')
    rate=state.get('rate')
    scope='Proposal Includes -\n'+(f'({qty}x) ' if qty else '')+description
    if state.get('delivery'):scope+='\nFulfillment · '+state['delivery'].capitalize()
    answer=['SDC estimate draft · '+state.get('customer','Customer pending'),scope]
    if state.get('address'):answer.append(state['address'])
    if state.get('email'):answer.append('Contact · '+state['email'])
    if rate and qty:answer.append(f'Before tax · ${Decimal(rate)*qty:,.2f} at ${Decimal(rate):,.2f} each')
    if selection:answer.append('Selected product · '+selection['sku'])
    elif options:
        answer.append('Possible SDC products\n'+'\n'.join(f"{i}. {x['name']} · {x['sku']}" for i,x in enumerate(options,1))+'\nChoose a number or keep this custom.')
    missing=[label for key,label in [('customer','customer'),('quantity','quantity'),('dimensions','size and units'),('finish','finish'),('delivery','delivery or pickup'),('rate','unit price')] if not state.get(key)]
    if missing:answer.append('Confirm · '+', '.join(missing))
    if state.get('dimensions') and not state['dimensions'].endswith(' in'):
        answer.append('Check the measurement units and whether the size is for the opening or each door.')
    if not parts and not selection:answer.append('Which material or style should I use?')
    if not state.get('email'):answer.append('You can add the email later.')
    answer.append('Review the draft and tax before saving. Nothing has been sent.')
    draft=dict(customer=state.get('customer',''),address=state.get('address',''),email=state.get('email',''),
               notes=scope,lines=[dict(item=selection.get('sku',''),description=description,quantity=qty or '',rate=rate or '')])
    nav=[dict(target='sdc_door_draft',label='Edit SDC estimate',draft=draft,turn=payload.saved_turn)]
    return result('\n\n'.join(answer),nav)
