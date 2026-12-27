"""Prepare a customer-facing response from the newest email and attributable SDC records."""
import re
from fastapi import HTTPException

from app.routers import workspaces
from app.services import document_requests
from app.services import pds_inquiry_reading, sdc_order_documents, reply_windows as windows

ORDER_REFERENCE = re.compile(
    r'\b(?:order|confirmation|reference|ref)\b(?:\s+(?:no|number|id)\b\.?)?(?:\s+is)?'
    r'\s*[:#-]?\s*#?\s*(?=[a-z0-9/-]*\d)([a-z0-9]+(?:[-/][a-z0-9]+)*)', re.I)
QUOTE = re.compile(r'\b(?:estimate|quotes?|quotation|pricing|price|how much|cost)\b',re.I)
CHANGE = re.compile(
    r"\b(?:please |(?:can|could|would) (?:you|we|i) |need to |want to |would like to )"
    r"(?:please )?(?:cancel|hold|pause|stop|change|correct|update(?= (?:the |my |our )?(?:shipping address|delivery address|finish|dimensions|size|hinge side))|switch|modify)\b"
    r"[^.!?]{0,55}\b(?:order|shipment|shipping address|delivery address|finish|dimensions|size|hinge side)\b"
    r"|\b(?:do not|don['’]t) (?:ship|send|start|build)\b|\b(?:refund|cancellation request)\b", re.I)
STATUS = {
    'new': 'in our order queue', 'pending': 'pending', 'confirmed': 'confirmed',
    'in production': 'in production', 'in progress': 'in progress', 'in transit': 'in transit',
    'shipped': 'shipped', 'delivered': 'delivered', 'completed': 'complete',
    'ready for pickup': 'ready for pickup', 'cancelled': 'cancelled', 'canceled': 'cancelled',
}


def email(value):
    return pds_inquiry_reading.mailbox(str(value or ''))[1].casefold().strip()


def billing_question(source):
    if re.search(r'\bhow (?:do|can) (?:we|i) pay\b', source, re.I):
        return True
    if not re.search(r'\b(?:invoices?|payment link)\b', source, re.I):
        return False
    return bool(re.search(
        r'\b(?:(?:can|would|could) you (?:please )?|please )(?:send|re-?send|email|forward|provide|share)\b|'
        r'\b(?:where|how) (?:do|can|should) (?:we|i) (?:view|find|download|pay)\b|'
        r'\b(?:can|could) (?:i|we) (?:get|have)\b|\b(?:i|we) need (?:a |another )?(?:copy|payment link)\b|'
        r'\b(?:what is|check) the status of (?:our|my|the) invoice\b|\b(?:invoice|payment link)\?', source, re.I))


def matching_order(request, source, address):
    if not address or '@' not in address:
        return None
    with workspaces._lock:
        profiles = workspaces.load(workspaces.location(request, 'sdc', 'customers'))
        orders = workspaces.load(workspaces.location(request, 'sdc', 'orders'))
    def names(profile):
        return {str(profile[k]).strip().casefold() for k in ('name','company','customer') if profile.get(k)}
    owners = [p for p in profiles if address in {email(p.get(k)) for k in ('email','customer_email','contact_email')}]
    ids = {p['id'] for p in owners if p.get('id')}
    other_names = {n for p in profiles if p.get('id') not in ids for n in names(p)}
    labels = {n for p in owners for n in names(p)} - other_names
    authorized = []
    for row in orders:
        if not row.get('id'):
            continue
        direct = {email(row.get(k)) for k in ('email','customer_email','contact_email')} - {''}
        linked = row.get('customer_id') in ids if row.get('customer_id') else str(row.get('customer') or row.get('customer_name') or '').strip().casefold() in labels
        if (address in direct if direct else linked):
            authorized.append(row)
    references = {s.casefold() for s in ORDER_REFERENCE.findall(source)}
    def refs(row):
        return {str(row[k]).strip().casefold() for k in ('ref','order_number','work_order_number','job_number') if row.get(k)}
    # An explicit order number wins over a sender-only match, even when it is unknown.
    tokens = set(re.findall(r"[a-z0-9]+(?:[-/][a-z0-9]+)*",source.casefold()))
    mentioned = {ref for row in orders for ref in refs(row) if len(ref)>=3 and any(c.isdigit() for c in ref) and ref in tokens}
    requested = references | mentioned
    matches = [r for r in authorized if requested <= refs(r)]
    return matches[0] if len(matches)==1 else None


def preview(request, row, omit_tracking=False):
    from app.services.customer_request_parse import parse
    if row['fields'].get('mail_signal')=='promotion':
        raise HTTPException(409,'Possible promotion. Check the original before replying.')
    if row['kind'] == 'Payment notice':
        raise HTTPException(409, 'This card payment notice is for review only.')
    text = pds_inquiry_reading.reply_request(row['subject'],row['body'],row['sender'])
    subject = re.sub(r'^(?:(?:re|fw|fwd):\s*)+', '', row['subject'], flags=re.I)
    source = subject+'\n'+text
    matched = None
    evidence = ''
    if (row['fields'].get('auto_filing') or {}).get('collection')=='receivables':
        intent = 'Invoice correspondence'
        reference = row['fields'].get('reference') or ''
        wording = 'Thanks for the update on invoice '+reference+'. We’ve attached your message to the invoice.'
        evidence = 'Matched SDC receivable · '+reference
    elif row['kind'] in ('Supplier bill','Expense receipt','Statement'):
        intent = row['kind']
        doc = {'Supplier bill':'invoice','Expense receipt':'receipt','Statement':'statement'}[intent]
        reference = row['fields'].get('reference') or ''
        wording = f'Thanks for sending the {doc}'+(f' ({reference})' if reference else '')+'. We’ve received it.'
        evidence = 'Original '+doc
    elif not text and re.match(r'^\s*(?:(?:fw|fwd):\s*)*re:',row['subject'],re.I):
        intent = 'Review conversation'
        wording = 'Thanks for getting back to us.'
        evidence = 'Check the latest message before replying. Earlier requests may already be resolved.'
    elif row['kind']=='Inquiry' and (info:=document_requests.intent(row['subject'],row['body'],row.get('sender',''))):
        intent='Estimate revision' if info['kind']=='estimate' else 'Billing correction'
        wording=document_requests.wording(info)
        evidence='Review the requested change in the document editor. Nothing has been saved or sent.'
    elif row['kind'] == 'Inquiry' and (change := parse(row['subject'], row['body'])):
        intent = 'Billing correction'
        topic = {'payment_terms':'your payment terms','invoice_email':'where to send your invoices','billing_address':'your default bill-to address'}[change['field']]
        wording = f'Thanks for letting us know. We’ll check {topic} with our office and follow up with you.'
        evidence = 'Verify the requested change separately. This reply leaves the customer record unchanged.'
    elif CHANGE.search(text):
        intent = 'Order change request'
        matched = matching_order(request,source,email(row['original_sender']))
        wording = 'Thanks for letting us know. We’ll check what’s still possible and follow up before making any changes.'
        if not matched and not ORDER_REFERENCE.search(source):
            wording += ' Could you confirm your order number?'
        evidence = 'Review the requested change with the order team. No order changes made.'
    elif re.search(r'\b(?:arrived damaged|shipping damage|cracked|split panel|wrong (?:size|finish)|damaged (?:door|panel|shipment))\b',source,re.I):
        intent = 'Order concern'
        matched = matching_order(request,source,email(row['original_sender']))
        wording = 'Thanks for letting us know. '+('Could you send ' + ('your order number and ' if not matched else '') + 'a photo of the issue so we can review it?'
                    if not row.get('attachments') else ('Could you confirm your order number so we can review the issue?' if not matched else 'We’ll review the attachment against your order and follow up about the next step.'))
        evidence = 'Original customer concern'+(' · Matching SDC order' if matched else '')
    elif billing_question(source):
        intent = 'Billing question'
        if re.search(r'\binvoice\s*(?:number|no\.?)?\s*[:#]?\s*[a-z-]*\d', source, re.I):
            wording = 'We’ll check the billing details for the invoice you mentioned and follow up with you.'
        else:
            matched = matching_order(request,source,email(row['original_sender']))
            wording = ('We’ll check the billing details for your order and follow up with you.' if matched else
                       'Could you send your order or invoice number so we can pull up the right billing details?')
        evidence = 'Original billing request'
    elif re.search(r'\b(?:we |i )(?:have )?(?:received|paid) your invoice\b|\bremittance advice\b',source,re.I):
        intent = 'Invoice correspondence'
        wording = 'Thanks for the update. We’ll check our billing records.'
        evidence = 'Original invoice correspondence'
    elif pds_inquiry_reading.QUOTE_FOLLOWUP.search(text) and not re.search(r'\b(?:revised|another|additional|new quote|order status)\b', text, re.I):
        intent = 'Quote follow-up'
        wording = 'Thanks for checking in. We’ll review the quote request with our team and get back to you with an update.'
        evidence = 'Check the existing quote before asking for measurements again.'
    elif (row['kind'] == 'Inquiry' and windows.checking(text) and not QUOTE.search(text)
          and not row['fields'].get('mail_signal') and not re.search(r'\b(?:tracking|shipment|invoice|payment)\b', text, re.I)):
        intent = 'Appointment follow-up'
        wording = 'Thanks for checking in. We’ll verify the current window with our team and get back to you.'
        evidence = 'Check the existing appointment before offering any changes.'
    elif (row['kind'] == 'Inquiry' and not QUOTE.search(text) and row['fields'].get('mail_signal') != 'paperwork'
          and windows.requested(offer := windows.counteroffer(text))
          and not re.search(r"\b(?:unsubscribe|no longer|payment|invoice|refund)\b", offer, re.I)):
        text = offer
        moving = windows.MOVE.search(text)
        intent = 'Schedule change' if moving else 'Schedule request'
        slot = windows.preference(text)
        if slot:
            wording = f'Thanks for letting us know. We’ll check availability for {slot} and get back to you.'
        elif windows.UNCLEAR.search(text):
            wording = 'Could you confirm which day and time window would work for you? We’ll check with our team before making any changes.'
        elif windows.TIMING.search(text):
            wording = 'Thanks for sharing your timing. We’ll check what works with our team and follow up.'
        else:
            wording = 'Thanks for reaching out. ' + windows.question(request, 'sdc') + ' We’ll check availability and follow up.'
        evidence = 'Requested timing only. No appointment has changed.'
    elif (re.search(r'\b(?:track(?:ing)?|delivery|ship(?:ped|ping|ment)?|status|update|progress|production|ready for pickup|'
                    r'when (?:will|can|should) (?:my|our|the) order)\b',source,re.I)
          and not QUOTE.search(source)
          and not re.search(r'\b(?:store hours|business hours|store open|do you (?:offer|deliver|ship)|lead time)\b',source,re.I)):
        intent = 'Order update'
        matched = matching_order(request,source,email(row['original_sender']))
        wording = 'Could you confirm your order number so we can check the latest update for you?'
        if matched:
            ref = sdc_order_documents.order_reference(matched)
            if ref == str(matched['id']):
                ref = ''
            status = STATUS.get(str(matched.get('status','')).strip().casefold())
            wording = ('Our records show '+('order '+ref if ref else 'your order')+' is '+status+'.') if status else 'We found your order. We’ll check its current status and get back to you.'
            tracker = str(matched.get('tracking_number') or '').strip()
            if not omit_tracking and status in ('shipped','in transit','delivered') and re.fullmatch(r'[a-zA-Z0-9-]{5,60}',tracker):
                wording += ' Your tracking number is '+tracker+'.'
            evidence = 'SDC order '+(ref or '')+(' · '+status if status else '')
        else:
            evidence = 'No single order verified for the original sender'
    elif re.search(r'\b(?:we processed your payment|thank you for your (?:card )?payment)\b',subject,re.I):
        intent = 'Payment confirmation'
        wording = 'Thanks for the payment confirmation. We’ll use this notice to check our card records.'
        evidence = 'Card payment acknowledgment'
    elif row['fields'].get('mail_signal')=='paperwork':
        intent='Invoice correspondence'
        wording='Thanks for letting us know. We’ll check the invoice and signed paperwork and follow up.'
        evidence='Invoice and signature request'
    elif row['kind']=='Inquiry' and not row['fields'].get('mail_signal') and re.search(
            r'\b(?:atlas learning|(?:business |responsible )?AI (?:training|workshops?|courses?|sessions?)|(?:training|workshops?) (?:about|on|for) AI)\b',text,re.I):
        intent='Training inquiry'
        evidence='Public Atlas Learning catalog. Confirm availability before proposing an on-site date.'
        if re.search(r'\b(?:online|virtual|languages?|sample|self[- ]paced)\b',text,re.I):
            wording=('You can try Business AI in Practice online for free in 11 languages. The workshop covers market research, sales, onboarding and planning a pilot. '
                     'What would you like your team to practice?')
        else:
            details=[]
            if not re.search(r'\b\d+\s*(?:people|participants|attendees|employees|staff|seats|learners)\b',text,re.I):
                details.append('the approximate group size')
            if not re.search(r'\b(?:located in|in [A-Z][a-z]+|[0-9]{5})\b',text):
                details.append('the city')
            ask='Could you share '+' and '.join(details)+'?' if details else 'Which dates would work for you?'
            wording='Thanks for asking about an AI workshop. We can tailor the exercises to the work your team does. '+ask
    elif row['kind']=='Inquiry' and not row['fields'].get('mail_signal') and re.search(
            r'\b(?:software demo|atlas software|workflow automation|demo of atlas|quickbooks desktop integration)\b',text,re.I):
        intent='Software inquiry'
        evidence='Confirm the workflow, system and scope before proposing software or an integration.'
        wording=('Thanks for your interest in Atlas. Which part of your workflow takes the most time today, and what software do you use for it? '
                 'That will help us choose a useful example for a walkthrough.')
    elif QUOTE.search(source):
        intent = 'Quote request'
        missing = []
        if not re.search(r'\d+(?:[./]\d+)?\s*(?:["″]|in(?:ches)?|ft|feet)?\s*(?:[x×]|by)\s*\d+',source,re.I):
            missing.append('the opening dimensions')
        if not re.search(r'\b(?:rattan|oak|maple|walnut|paint.grade|mahogany|cherry|alder|birch|pine)\b',source,re.I):
            missing.append('your preferred material or finish')
        postal_text = re.sub(r'\b(?:order|quote|ref(?:erence)?|invoice|sku)(?:\s+(?:number|no\.?))?\s*[#:-]?\s*\d{5}\b','',text,flags=re.I)
        if not re.search(r'(?<![\w-])\d{5}(?:-\d{4})?(?![\w-])',postal_text):
            missing.append('the delivery ZIP code')
        ask = ', '.join(missing[:-1])+', and '+missing[-1] if len(missing)>2 else ' and '.join(missing)
        wording = ('Thanks for reaching out. Could you send '+ask+' so we can put together a quote?') if missing else 'Thanks for the dimensions, material details, and ZIP code. We’ll review them and put together a quote.'
        evidence = 'Original quote request'
    else:
        intent = 'Customer inquiry'
        wording = 'Thanks for reaching out. We’ve received your message and will follow up with you.'
        evidence = 'Original email'
    greeting,closing='Hi','Thank you'
    from app.services.office_preferences import adapt_style
    if (row['kind']=='Inquiry' and getattr(getattr(getattr(request,'app',None),'state',None),'data_dir',None)
            and adapt_style(request, 'sdc')):
        from app.services import sdc_mail_intake, pds_reply_style
        from pathlib import Path
        if (Path(request.app.state.data_dir)/'business_workspaces'/'sdc'/'atlas_inbox.sqlite').is_file():
            with sdc_mail_intake.database(request) as db:
                drafts=[v[0] for v in db.execute('''SELECT DISTINCT json_extract(r.data,'$.body') FROM replies r
                    LEFT JOIN inbox_folders f ON f.ticket=r.ticket
                    WHERE json_extract(r.data,'$.status')='Accepted' AND coalesce(f.folder,'')!='Trash'
                    ORDER BY r.rowid DESC LIMIT 400''') if v[0]]
            examples=[]
            for draft in drafts:
                g=re.match(r'(?i)^\s*(Hi|Hey|Hello)\b',draft)
                c=re.search(r'(?im)^\s*(Thank you|Thanks)[,!]?\s*$',draft)
                q=re.search(r'(?i)\b(Can you|Could you)\b',draft)
                examples.append(dict(greeting=g[1].title() if g else '',thanks=c[1].capitalize() if c else '',
                                     request=q[1].capitalize() if q else '',short=len(draft.split())<70))
            prefs=pds_reply_style.preferences(examples)
            greeting=prefs['greeting'] or greeting
            closing=prefs['thanks'] or closing
            if prefs['request']:
                wording=wording.replace('Could you send',prefs['request']+' send')
    from app.services.office_preferences import draft_wording
    body = greeting+',\n\n'+wording+'\n\n'+closing+','
    if row['kind']=='Inquiry':
        body = draft_wording(request, 'sdc', body)
    return dict(intent=intent,body=body+'\nSaddleback Design Co.',evidence=evidence,
                order_id=matched['id'] if matched else '')
