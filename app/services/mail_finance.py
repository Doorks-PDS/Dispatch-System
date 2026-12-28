"""File source-backed inbound accounting evidence. Never initiates a payment or mail delivery."""
from datetime import datetime, timezone
from email.utils import parseaddr
from hashlib import sha256
from pathlib import Path
import json
import re
from uuid import uuid4

from fastapi import HTTPException
from app.services import meta_ad_receipts, pds_bill_reading, pds_center_intake, pds_inquiry_reading, sdc_paid_receipts, sdc_spending, statement_review
from app.services.pds_supplier_archive import write_guard
from app.services.mail_filing_review import stop_requested


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def instrument(text):
    names={'amex':'American Express','american express':'American Express','mastercard':'Mastercard','master card':'Mastercard','visa':'Visa','discover':'Discover'}
    amounts=set()
    for m in re.finditer(r'(?i)\b(american express|amex|master ?card|visa|discover|card)\b[ \t]*(?:(?:card|ending(?: in)?|last (?:four|4)|no\.?)[ \t]*){0,3}[:#*x•·\- \t]*(\d{4,5})(?![\d-]|[ ]\d{3})',text):
        amounts.add((names.get(m[1].casefold(),''),m[2]))
    numbers={n for _,n in amounts};brands={b for b,_ in amounts if b}
    if len(numbers)>1 or len(brands)>1:return '', '', True
    number=next(iter(numbers),'')
    return next(iter(brands),'') or ('Card' if number else ''),number,False


def expense_evidence(subject,body,sender,attachment):
    forward,original,_=pds_inquiry_reading.forward(subject,body,sender)
    clean=pds_inquiry_reading.email_request_text(original or body)
    text='\n'.join((subject,clean,attachment))
    expense=pds_center_intake.expense(subject,clean,attachment,forward.get('original_sender') or sender)
    proven=sdc_paid_receipts.payment(subject,body,sender)
    brand,ending,conflict=instrument(text)
    category=expense.get('category') or ''
    if re.search(r'\b(?:meta (?:platforms|ads)|facebook ads|instagram ads|advertising receipt|ad account)\b',text,re.I):
        category='Advertising'
    facts=dict(vendor=expense.get('vendor',''),date=expense.get('date',''),reference=expense.get('receipt_number',''),
               amount=expense.get('amount',''),category=category)
    for key in facts:
        if proven.get(key) and (key!='vendor' or not facts[key]):facts[key]=proven[key]
    paid=bool(proven or expense.get('payment_evidence')=='Payment shown')
    problem=bool(re.search(r'\b(?:refund|reversed|chargeback|failed|declined|unpaid|not paid|past due|payment pending|scheduled payment|preauthoriz\w*|CAD|AUD|EUR|GBP)\b',text,re.I))
    balances=re.findall(r'\b(?:remaining balance|balance due|amount due)\s*[:|]?\s*\$\s*([\d,.]+)',text,re.I)
    if any((statement_review.cents(b) or 0)>0 for b in balances):problem=True
    facts.update(employee=expense.get('employee',''),card_brand=brand,card_ending=ending,payment_method=' '.join(filter(None,[brand,'••'+ending if ending else ''])),
                 card_conflict=conflict,paid=paid and not problem and not conflict)
    return facts


def receipt_ready(f):
    return (f.get('paid') and f.get('vendor') and f.get('reference') and f.get('category') not in ('','Other',None)
            and sdc_spending.expense_date(f.get('date')) and (statement_review.cents(f.get('amount')) or 0)>0)


def auto_bill(req,platform,ident,fields,verified_order=None):
    from app.routers import accounting_ledger as ledger,pds_purchase_orders as orders
    vendor,ref=fields.get('vendor','').strip(),fields.get('reference','').strip()
    if not vendor or not ref or not sdc_spending.expense_date(fields.get('date')) or (statement_review.cents(fields.get('amount')) or 0)<=0:
        raise HTTPException(422,'Check supplier, invoice number, invoice date and balance due.')
    actor='Atlas' if platform=='sdc' else 'Moses'
    data=dict(supplier=vendor,bill_number=ref,bill_date=fields['date'],amount=fields['amount'],
              due_date=fields.get('due_date',''),po_number=fields.get('po_number',''),mail_ticket=ident)
    if platform == 'sdc':
        data['category'] = fields.get('category') or 'Uncategorized'
    with write_guard(req,platform),ledger.LOCK:
        if platform=='sdc':
            from app.services.sdc_purchase_mail import verify_finance
            verify_finance(req,fields)
            current, _, _ = sdc_spending.read_sources(req)
            if any(str(r.get('description') or '').casefold() == ('Paid invoice · '+ref).casefold()
                   and sdc_paid_receipts.merchant_key(r.get('vendor')) == sdc_paid_receipts.merchant_key(vendor)
                   for r in current):
                raise HTTPException(409,'Compare this invoice with the paid receipt in Expenses.')
        rows=ledger.load(ledger.path(req,platform,'bills'))
        existing=[r for r in rows if str(r.get('bill_number') or '').strip().casefold()==ref.casefold() and
                  sdc_paid_receipts.merchant_key(r.get('supplier'))==sdc_paid_receipts.merchant_key(vendor)]
        if existing:
            if not verified_order and data['po_number'] and any(
                    str(r.get('po_number') or '').strip().casefold() != data['po_number'].strip().casefold()
                    for r in existing):
                raise HTTPException(409,'Compare the PO on the existing bill.')
            if data['due_date'] and any(r.get('due_date') and r['due_date']!=data['due_date'] for r in existing):
                raise HTTPException(409,'Check the changed due date on the existing supplier bill.')
            if verified_order and any(r.get('po_id')!=verified_order for r in existing):
                raise HTTPException(409,'Compare the PO on the existing bill.')
            if len(existing)==1 and existing[0].get('status')!='Voided' and all((
                (platform!='pds' or existing[0]['supplier'].strip().casefold()==vendor.casefold()),
                statement_review.cents(existing[0].get('amount'))==statement_review.cents(data['amount']),
                existing[0].get('bill_date')==data['bill_date'])):
                return existing[0]['id'],existing[0].get('mail_ticket')==ident
            raise HTTPException(409,'A bill with this supplier and reference already exists. Compare the records.')
        if verified_order and not data['po_number']:
            raise HTTPException(422,'Confirm the purchase order printed on the bill.')
        if platform=='pds':
            from app.services import pds_desktop_references as refs, pds_native_supplier_bills as bills
            from app.services import pds_shipment_inbox as inbox, pds_supplier_notices as notices
            from app.services import pds_quickbooks_numbering as numbering
            profile=refs.company_profile(req)
            snapshot=bills.snapshot(req,profile)
            data['moses_case']=ident
            txn=''
            if data['po_number']:
                pos=orders._read(orders._paths(req,create=False)[0],[])
                number=data['po_number']
                # Resolve the printed alias again under the ledger write guard. A changed
                # order, stale mapping or different Desktop company cannot reuse a match.
                req.state.shipment_index=None
                from app.services import pds_po_evidence
                match=pds_po_evidence.resolve(req,pos,dict(po_number=number,kind='Supplier bill',subject='PO # '+number))
                matches=[match.order] if match.status=='linked' else []
                if (len(matches)!=1 or not notices.billable_order(matches[0])
                        or (verified_order and matches[0]['id']!=verified_order)):
                    raise HTTPException(409,'Review the order on the invoice.')
                order=matches[0]
                supplier=str(order.get('vendor') or order.get('supplier') or '').strip()
                if not supplier or supplier.casefold()!=vendor.casefold():
                    raise HTTPException(409,'Compare the supplier on the invoice with the purchase order.')
                data.update(po_id=order['id'],po_number=order['po_number'])
                txn=order.get('txn')
                if not txn and snapshot.get('scope'):
                    link=numbering._references(req).get('supplier_po:'+order['po_number'],{})
                    if link.get('quickbooks_company_id')==snapshot['scope']:
                        txn=link.get('quickbooks_record_id')
            desktop=[b for b in snapshot['items'] if str(b.get('bill_number','')).strip().casefold()==ref.casefold()
                     and sdc_paid_receipts.merchant_key(b.get('supplier'))==sdc_paid_receipts.merchant_key(vendor)]
            if desktop:
                bill=desktop[0]
                if (len(desktop)!=1 or not bills.same_bill(data,bill) or bill.get('bill_date')!=data['bill_date']
                        or bill.get('local_id') or (data.get('po_id') and bill.get('orders') and
                                                    (not txn or set(bill['orders'])!={txn}))):
                    raise HTTPException(409,'Compare this supplier invoice with the existing QuickBooks bill.')
                # Anchor evidence to the imported bill without creating another local balance.
                return 'qbbill-'+sha256((snapshot['scope']+'|'+bill['txn']).encode()).hexdigest(),False
        elif data['po_number']:
            from app.routers import workspaces
            pos=workspaces.load(workspaces.location(req,platform,'purchase_orders'))
            matches=[p for p in pos if str(p.get('po_number') or '').casefold()==data['po_number'].casefold() and
                     sdc_paid_receipts.merchant_key(p.get('vendor') or p.get('supplier'))==sdc_paid_receipts.merchant_key(vendor)]
            if len(matches)!=1:raise HTTPException(409,'Confirm the supplier and matching purchase order.')
            data.update(po_id=matches[0]['id'],po_number=matches[0]['po_number'])
        record=ledger._store_record(platform,'bills',req,data,dict(name=actor,id=actor.lower()))['item']
        return record['id'],True


def auto_expense(req,platform,ident,f,original):
    if not receipt_ready(f):raise HTTPException(422,'Check payment evidence, merchant, date, reference, amount, category and card.')
    if platform=='sdc':
        from app.routers import workspaces,document_vault
        with workspaces._lock,document_vault._lock:
            from app.services.sdc_purchase_mail import verify_finance
            verify_finance(req,f)
            current,legacy,_=sdc_spending.read_sources(req)
            entries=sdc_spending.canonical_rows(current,legacy,{})[0]
            peers=[r for r in entries if meta_ad_receipts.expense_key(r.get('vendor'))==meta_ad_receipts.expense_key(f['vendor'])]
            same=[r for r in peers if r.get('reference','').casefold()==f['reference'].casefold()]
            matches=sdc_paid_receipts.matches(req,f,entries)
            if f.get('meta_transaction'):
                # Threshold payments can have the same date, amount and card. Only two
                # individually identified transactions can clear this comparison.
                separate = meta_ad_receipts.separate_transactions(current, f['reference'])
                matches = [r for r in matches if r['id'] not in separate]
            if same or matches:
                if len(matches)==len(same)==1 and matches[0]['exact'] and same[0]['date']==f['date'] and not same[0].get('conflict'):
                    if f.get('po_id') and same[0].get('po_id')!=f['po_id']:
                        raise HTTPException(409,'Compare the purchase order on the earlier expense.')
                    brand,old,_=instrument(same[0].get('payment_method',''))
                    ending=f['card_ending']
                    if (not old or not ending or old.endswith(ending) or ending.endswith(old)) and (not brand or brand=='Card' or f['card_brand'] in ('','Card',brand)):
                        rid=same[0]['record_id'] or same[0]['id']
                        return rid,any(r.get('id')==rid and r.get('atlas_ticket_id')==ident for r in current)
                raise HTTPException(409,'Compare the possible existing expense.')
            data={k:f[k] for k in ('vendor','date','amount','category','reference','payment_method')}
            if f.get('meta_transaction'):
                data['description'] = meta_ad_receipts.description(f['reference'])
            elif f.get('paid_invoice'):
                data['description'] = 'Paid invoice · ' + f['paid_invoice']
            data.update(expense_scope='business',request_id='atlas-'+ident)
            record=sdc_spending._write_expense(req,data,None,ident,dict(name='Atlas',id='atlas'),purchase_link=f.get('purchase_link'))['item']
            return record['id'],True
    from app.routers import receipts
    data=dict(vendor=f['vendor'],date=f['date'],amount=float(f['amount']),category=f['category'],
              card_last4=f['card_ending'][-4:],payment_method=f['payment_method'],receipt_number=f['reference'],
              document_type='Receipt',authorization_status='Pending Authorization',moses_case=ident,
              uploaded_by_id='moses',employee='',job_number='',po_number='',customer='',expense_lines=[],notes='')
    data.update({k:f[k] for k in ('employee','job_number','po_number','po_id','job_id','customer','order_match') if f.get(k)})
    with write_guard(req):
        peers=[r for r in receipts._load(receipts._paths(req)[1]) if not r.get('deleted_at') and r.get('document_type','Receipt')=='Receipt' and
               sdc_paid_receipts.merchant_key(r.get('vendor'))==sdc_paid_receipts.merchant_key(data['vendor'])]
        same=[r for r in peers if str(r.get('receipt_number') or '').strip().casefold()==f['reference'].strip().casefold()]
        if same:
            if len(same)==1 and _receipt_compatible(same[0],data):
                return same[0]['id'],same[0].get('moses_case')==ident
            raise HTTPException(409,'Compare the existing receipt with this payment.')
        # A tech may already have uploaded the receipt using a different transaction number.
        if any(r.get('date')==data['date'] and statement_review.cents(r.get('amount'))==statement_review.cents(data['amount'])
               and (not data['card_last4'] or not r.get('card_last4') or data['card_last4']==r['card_last4']) for r in peers):
            raise HTTPException(409,'Compare the matching merchant, date and amount with the earlier receipt before filing.')
        return receipts.save_moses_receipt(req,data,original)['id'],True


def auto_statement(req,platform,ident,files,vendor):
    candidates=[(n,b) for n,b in files if Path(n).suffix.lower() in statement_review.STATEMENT_FILES]
    if len(candidates)!=1:raise HTTPException(422,'Choose the original statement attachment.')
    name,raw=candidates[0]
    tx=statement_review.extract(name,raw)
    if not tx or any(not t.get('date') or not t.get('vendor') or t.get('amount') is None or t.get('direction_unknown') or t.get('currency') not in (None,'','USD') for t in tx):
        raise HTTPException(422,'Review the statement rows or debit and credit direction.')
    if platform=='sdc':
        from app.routers import document_vault as vault
        result=vault._store_document('sdc',req,'statement',vendor,'','','','','',dict(transactions=tx,atlas_ticket_id=ident),'accounting','',Path(name).name,raw,'Atlas')
        return result['item']['id'],result['item'].get('extracted',{}).get('atlas_ticket_id')==ident
    from app.services import pds_statement_activity
    fields=pds_statement_activity.prepare(req,tx)
    fields['issuer']=fields['issuer'] or vendor
    return save_pds_statement(req,ident,name,raw,fields)


def save_pds_statement(req,ident,name,raw,fields):
    from app.routers import accounting
    digest=sha256(raw).hexdigest()
    with write_guard(req),accounting._lock:
        base=accounting.paths(req);statements=accounting.read(base,'statements')
        existing=next((s for s in statements if s.get('statement_digest')==digest and not s.get('deleted_at')),None)
        if existing:return existing['id'],existing.get('moses_case')==ident
        row=dict(fields)
        accounting.check_statement_overlap(row,statements)
        row.update(id=uuid4().hex,statement_digest=digest,moses_case=ident,created_at=timestamp())
        row['attachment']=row['id']+Path(name).suffix.lower()
        row['original_filename']=Path(name).name
        folder=base/'attachments'
        folder.mkdir(exist_ok=True)
        original=folder/row['attachment']
        original.write_bytes(raw)
        try:
            statements.append(row)
            accounting.match_receipts(req,statements)
            accounting.write(base,'statements',statements)
        except Exception:
            original.unlink(missing_ok=True)
            raise
        return row['id'],True


def office_forward(req,email,platform):
    """Only inbound copies from an active office address can enter the automatic register."""
    sender=parseaddr(email.get('from') or '')[1].casefold()
    verdict=email.get('authentication')
    if not sender or not isinstance(verdict,dict) or verdict.get('dmarc')!='pass':
        return False
    users=getattr(req.app.state,'users_store',None)
    roles={'office_admin'} if platform=='sdc' else {'office_admin','office'}
    return bool(users and any(u.get('active',True) and u.get('role') in roles and
                              str(u.get('email') or '').strip().casefold()==sender for u in users.list_users()))


def atlas_automatic(req, email, *, body=None):
    if office_forward(req, email, 'sdc'):
        return True
    # Direct supplier mail may file evidence. Only an office forward can
    # automatically record a payment against an outstanding bill.
    auth = email.get('authentication') or {}
    if not isinstance(auth, dict) or auth.get('dmarc') != 'pass':
        return False
    from app.services.atlas_forwarders import trusted
    sender = email.get('from') or ''
    subject = email.get('subject') or ''
    body = email.get('text') or '' if body is None else body
    if pds_inquiry_reading.FORWARD.match(subject) or pds_inquiry_reading.DIVIDER.search(body):
        forwarded, original, _ = pds_inquiry_reading.forward(subject, body, sender)
        if original and meta_ad_receipts.is_sender(forwarded.get('original_sender')) and trusted(req.app, sender):
            return 'forward'
    return 'direct'


def _pds_purchase_evidence(kind, text, fields):
    """Reject conflicting evidence before either creating or linking a PDS record."""
    if re.search(r"\b(?:void(?:ed)?|cancel(?:led|ed)|reversal|chargeback|disput\w*|personal (?:expense|purchase|charge|receipt|only)|"
                 r"(?:this|that|it)(?:'s| is) personal|payment (?:scheduled|pending|failed|declined|reversed)|"
                 r"(?:scheduled|pending) payment|already (?:paid|filed|entered|posted)|please (?:review|verify|check)|"
                 r"(?:do not|don['’]t|never) (?:enter|use|file|pay|process|post|record)|duplicate (?:receipt|bill|invoice))\b",text,re.I):
        raise HTTPException(422,'Review this purchase before filing. The message flags a correction, payment or exception.')

    def check_labels(labels, name, value):
        values=re.findall(r'^[ \t]*(?:'+labels+r')[ \t]*:[ \t]*([^\r\n|]+)',text,re.I|re.M)
        keys={' '.join(v.casefold().split()) for v in [*values,value] if v}
        if len(keys)>1:
            raise HTTPException(422,f'The {name} differs across the source documents. Choose the correct one.')

    from app.services import pds_supplier_notices as notices
    from app.services import pds_po_evidence as evidence
    order_numbers=set(notices.PO.findall(text))
    if any(evidence.LIST.match(text, ref.end()) for ref in evidence.REFERENCE.finditer(text)):
        raise HTTPException(422, 'This message names multiple orders. Compare the PO references.')
    if not order_numbers and re.search(r'\b(?:p[./]?o\.?|purchase order)\b(?!\.?\s+box\b)',text,re.I):
        raise HTTPException(422,'Confirm the printed PO number before filing this purchase.')
    if (len(order_numbers)>1 or
            any(re.match(r'\s*(?:,|\+|&|or\b|and\b|through\b)\s*(?:PO-?)?#?\s*\d',text[m.end():],re.I)
                for m in notices.PO.finditer(text))):
        raise HTTPException(422,'More than one purchase order appears in this message. Check the order before filing.')
    if order_numbers and fields.get('po_number') and notices.reference(fields['po_number']) not in order_numbers:
        raise HTTPException(422,'Check the conflicting purchase order numbers.')
    if kind=='Supplier bill' and not fields.get('po_number') and len(order_numbers)==1:
        # Standalone Doorks references (PO-12345) have no preceding field label.
        number=next(iter(order_numbers))
        if re.search(r'\bPO-'+re.escape(number)+r'\b(?![-/])', text, re.I):
            fields['po_number']='PO-'+number
    if kind=='Supplier bill' and re.search(r'\breceipt\s*(?:id|number|no\.?|#)\s*[:#]?\s*'+pds_bill_reading.TOKEN,text,re.I):
        raise HTTPException(422,'Check whether the supplier receipt settles this bill.')
    check_labels(r'merchant|retailer|vendor|sold by|supplier','supplier',fields.get('vendor'))
    # Paid and due amounts have different meanings. Never compare a receipt's
    # zero balance to the purchase price, or item subtotals to the final total.
    totals=re.findall(r'^[ \t]*(?:amount paid|total paid|total charged|grand total|invoice total|bill total|total)'
                      r'[ \t]*[:|=]?[ \t]*(?:USD[ \t]*)?\$?[ \t]*([\d,]+(?:\.\d+)?)(?![\w.])',text,re.M|re.I)
    for amount in totals:
        if (not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{2})?',amount) or
                statement_review.cents(amount)!=statement_review.cents(fields.get('amount'))):
            raise HTTPException(422,'Check the purchase total and the amount shown on the original.')

    if kind=='Expense receipt':
        check_labels(r'employee|purchaser|purchased by|cardholder','employee',fields.get('employee'))
        for label in ('receipt','transaction','payment'):
            refs=re.findall(r'\b'+label+r'[ \t]*(?:id|number|no\.?|#)[ \t]*[:#]?[ \t]*('+pds_bill_reading.TOKEN+r')',text,re.I)
            if len({r.casefold() for r in refs})>1:
                raise HTTPException(422,f'This message shows multiple {label} numbers. Review the original receipt.')
        dates=[(r'(?:transaction|receipt|purchase) date','date')]
    else:
        dates=[(r'(?:bill|invoice) date','date'), (r'(?:payment )?due date','due_date')]
        if fields.get('date') and fields.get('due_date') and fields['due_date']<fields['date']:
            raise HTTPException(422,'The invoice due date is earlier than the invoice date.')
    for label,key in dates:
        for value in re.findall(r'\b'+label+r'[ \t]*[:=]?[ \t]*'+pds_bill_reading.DATE+r'\b',text,re.I):
            day=pds_bill_reading.date_value(value)
            if not day or day!=fields.get(key):
                raise HTTPException(422,'Review the purchase dates. A date is invalid or conflicts with the original.')


def _receipt_compatible(saved, incoming):
    if (saved.get('date')!=incoming['date'] or
            statement_review.cents(saved.get('amount'))!=statement_review.cents(incoming['amount'])):
        return False
    # A repeated forward must not imply it added a PO or job link to an
    # unassigned receipt. Leave that change visible for office review.
    if any(incoming.get(key) and not saved.get(key) for key in ('po_id','job_id')):
        return False
    # A reused reference is not proof when the assignment or card changed.
    for key in ('card_last4','employee','po_id','po_number','job_id','job_number'):
        if saved.get(key) and incoming.get(key) and str(saved[key]).strip().casefold()!=str(incoming[key]).strip().casefold():
            return False
    old, new = (instrument(row.get('payment_method') or '') for row in (saved,incoming))
    if old[2] or new[2] or (old[0] not in ('','Card') and new[0] not in ('','Card') and old[0]!=new[0]):
        return False
    if old[1] and new[1] and not (old[1].endswith(new[1]) or new[1].endswith(old[1])):
        return False
    return True


def financial_fields(kind,subject,body,sender,attachment,*,platform=None):
    if platform=='sdc':
        from app.services.sdc_finance_evidence import normalize
        subject,body,attachment=map(normalize,(subject,body,attachment))
    elif platform=='pds':
        from app.services.mail_filing_review import layout
        subject,body,attachment=map(layout,(subject,body,attachment))
    forward,original,cover=pds_inquiry_reading.forward(subject,body,sender)
    clean=pds_inquiry_reading.email_request_text(original or body)
    text='\n'.join((subject,clean,attachment))
    if kind=='Expense receipt':
        totals=re.findall(r'\b(?:amount paid|total paid|charged today|total charged)\s*[:|]?\s*\$?\s*([\d,]+(?:\.\d{2})?)',text,re.I)
        if len({statement_review.cents(x) for x in totals})>1:
            raise HTTPException(422,'This source shows more than one paid amount. Review the receipt.')
    if re.search(r'[€£¥]|\b(?:CAD|AUD|EUR|GBP|MXN|NZD|JPY)\b',text,re.I):
        raise HTTPException(422,'Confirm the currency before filing in USD.')
    f=expense_evidence(subject,body,sender,attachment)
    bills,conflicts=pds_bill_reading.fields(text)
    if kind=='Supplier bill':
        # A paid copy or a promise to pay is not evidence of an outstanding payable.
        balances=re.findall(r'\b(?:remaining balance|balance due|amount due|total due)\s*[:|=]?\s*(?:USD\s*)?\$?\s*([\d,]+(?:\.\d{2})?)',text,re.I)
        if any(statement_review.cents(x)!=statement_review.cents(bills.get('amount')) for x in balances):
            raise HTTPException(422,'The invoice total and remaining balance differ. Review the payment history.')
        if f['paid'] or not re.search(r'\b(?:amount due|balance due|invoice total|total due)\b',text,re.I) or re.search(r'\b(?:paid in full|amount paid|credited|deposit applied|credit memo|refund|CAD|AUD|EUR|GBP)\b',text,re.I):
            raise HTTPException(422,'Check whether this bill is outstanding.')
        f.update(reference=bills.get('bill_number',''),date=bills.get('bill_date',''),amount=bills.get('amount',''),
                 due_date=bills.get('due_date',''),po_number=bills.get('po_number',''))
    if conflicts:
        raise HTTPException(422,'The source contains conflicting dates, references or amounts.')
    merchant=pds_center_intake.capture(r'^\s*(?:merchant|vendor|supplier|sold by)\s*:\s*([^\n|]{2,100})',text)
    f['bill_reference']=bills.get('bill_number','')
    payment=pds_center_intake.capture(r'^\s*(?:receipt|transaction|payment)\s*(?:id|number|no\.?|#)\s*[:#]?\s*([\w.-]*\d[\w.-]*)',text)
    if payment and kind=='Expense receipt':f['reference']=payment
    if not merchant and f.get('vendor') and f['vendor'].casefold()==parseaddr(sender)[0].casefold() and not forward.get('original_sender'):
        raise HTTPException(422,'Identify the merchant from the original receipt or invoice.')
    if merchant:f['vendor']=merchant
    elif not f['vendor']:f['vendor']=parseaddr(forward.get('original_sender',''))[0]
    f['po_number']=bills.get('po_number','')
    if platform=='sdc':
        from app.services.sdc_finance_evidence import verify
        verify(kind,subject,body,sender,attachment,f)
    if platform=='sdc' and kind=='Supplier bill':
        due_dates=re.findall(r'\bdue(?: date)?'+pds_bill_reading.SEP+pds_bill_reading.DATE,text,re.I)
        if (any(not pds_bill_reading.date_value(date) for date in due_dates)
                or f['due_date'] and f['date'] and f['due_date']<f['date']):
            raise HTTPException(422,'Check the invoice and due dates before filing.')
    if platform=='pds':
        # A forwarding note can contradict a document but must never replace
        # its supplier, invoice number, card, date or payable amount.
        if original and cover:
            text=cover+'\n'+text
            if pds_bill_reading.fields(text)[1] or instrument(text)[2]:
                raise HTTPException(422,'Check the forwarding note against the original invoice or card.')
        _pds_purchase_evidence(kind,text,f)
    return f


def supplier_payment(req,platform,ident,f,*,direct=False):
    """Apply confirmed payment evidence only to one identified supplier bill."""
    from app.routers import accounting_ledger as ledger
    with write_guard(req,platform),ledger.LOCK:
        vendor_bills=[b for b in ledger.load(ledger.path(req,platform,'bills')) if
                      sdc_paid_receipts.merchant_key(b.get('supplier'))==sdc_paid_receipts.merchant_key(f.get('vendor'))]
        bills=[b for b in vendor_bills if f.get('bill_reference') and str(b.get('bill_number') or '').casefold()==f['bill_reference'].casefold()]
        if not bills:
            if platform=='sdc' and ((f.get('bill_reference') and not f.get('paid_invoice')) or f.get('po_id') and any(
                    b.get('status')!='Voided' and b.get('po_id')==f['po_id'] for b in vendor_bills)):
                raise HTTPException(409,'Check which supplier bill this receipt pays.')
            if any(b.get('status')!='Voided' and statement_review.cents(b.get('amount'))==statement_review.cents(f.get('amount')) for b in vendor_bills):
                raise HTTPException(409,'A bill from this supplier has the same amount. Confirm its invoice number.')
            return None
        if direct:
            raise HTTPException(409,'Review this receipt against the existing supplier bill.')
        if len(bills)!=1 or bills[0].get('status','Open')!='Open' or not f['paid'] or not f.get('date') or not f['reference'] or f['reference'].casefold()==f['bill_reference'].casefold():
            raise HTTPException(409,'Review the payment against the supplier bill.')
        bill=bills[0]
        if platform=='sdc' and bill.get('po_id') and not f.get('po_number'):
            from app.services.sdc_purchase_mail import current
            link=current(req,dict(po_number=bill.get('po_number'),vendor=f['vendor']))
            if not link or link['id']!=bill['po_id']:
                raise HTTPException(409,'Check the purchase order linked to this supplier bill.')
            f.update(po_id=link['id'],po_number=link['number'],purchase_link=link)
        if platform=='sdc' and f.get('po_number'):
            from app.services.sdc_purchase_mail import verify_finance
            verify_finance(req,f)
            if not f.get('po_id') or f['po_id']!=bill.get('po_id') or f['po_number']!=bill.get('po_number'):
                raise HTTPException(409,'The receipt and bill reference different purchase orders.')
        payments=ledger.load(ledger.path(req,platform,'payments'))
        found=[p for p in payments if p.get('direction')=='sent' and str(p.get('reference_id','')).casefold()==bill['bill_number'].casefold() and
               str(p.get('party','')).casefold()==bill['supplier'].casefold()]
        for p in found:
            if ledger.payment_reference(p)==f['reference'].strip().casefold() and p.get('date')==f['date'] and statement_review.cents(p.get('amount'))==statement_review.cents(f['amount']):
                return p['id'],p.get('mail_ticket')==ident
        if found:raise HTTPException(409,'Confirm this payment alongside earlier allocations.')
        amount=statement_review.cents(f['amount'])
        if not amount or amount<0 or amount!=statement_review.cents(bill.get('amount')):
            raise HTTPException(409,'Review the partial or differing payment amount.')
        actor='Atlas' if platform=='sdc' else 'Moses'
        record=ledger._store_record(platform,'payments',req,dict(direction='sent',method='Card' if f['card_ending'] else 'Other',
              amount=f['amount'],party=bill['supplier'],reference_id=bill['bill_number'],payment_reference=f['reference'],
              date=f['date'],mail_ticket=ident,payment_method=f['payment_method']),dict(name=actor,id=actor.lower()))['item']
        return record['id'],True


def atlas_receivable(req, subject, body, sender, *, direct):
    """Attach inbound correspondence to an issued invoice without changing its balance."""
    from app.routers import workspaces
    from app.services.sdc_accounting_overview import read_list
    forward, original, _ = pds_inquiry_reading.forward(subject, body, sender)
    address = parseaddr(sender if direct else forward.get('original_sender') or sender)[1].casefold()
    clean = pds_inquiry_reading.email_request_text(original or body)
    if not address or not re.search(r'\b(?:your invoice|we (?:have )?paid|remittance|payment (?:for|on)|invoice (?:received|approved))\b',clean,re.I):
        return None
    base = Path(req.app.state.data_dir) / 'business_workspaces/sdc'
    matches = []
    with workspaces._lock:
        for collection in ('estimates_invoices','receivables'):
            for row in read_list(base / (collection+'.json'),'SDC invoices'):
                if not isinstance(row,dict):continue
                if collection=='estimates_invoices' and str(row.get('document_type')).lower()!='invoice':
                    continue
                number = str(row.get('document_number') or row.get('invoice_number') or '').strip()
                contacts = {parseaddr(str(row.get(k) or ''))[1].casefold() for k in ('billing_email','customer_email','email')}
                if (address in contacts and number and row.get('id') and
                    re.search(r'(?<![\w-])'+re.escape(number)+r'(?![\w-])',subject+' '+clean,re.I)):
                    matches.append((collection,row['id'],number))
    if len(matches)!=1:
        raise HTTPException(422,'Match the customer and invoice number in accounts receivable.')
    collection, rid, number = matches[0]
    return dict(record=collection+':'+str(rid),created=False,collection='receivables',fields={'reference':number})


def finance_result(req,platform,ident,kind,subject,body,sender,files,warnings,*,direct=False,verified_order=None,paired_receipt=None,issued_on='',configured_forward=False):
    from app.routers.pds_moses_center import read_attachment
    if stop_requested(subject+'\n'+body):
        raise HTTPException(422,'Review the filing instructions in the email before posting.')
    header=body.split('---------- Forwarded',1)[0].split('From:',1)[0]
    if re.search(r"\b(?:do not|don't|never) (?:file|record|post)|\b(?:hold (?:this|off)|disput(?:e|ing)|wrong (?:amount|charge|card)|charged (?:me |us )?twice|please (?:reply|respond|check)|can you (?:check|explain|refund|reply))\b",subject+' '+header,re.I):
        raise HTTPException(422,'The sender asked for a review. Check the message before filing.')
    if platform=='pds':
        _,original,cover=pds_inquiry_reading.forward(subject,body,sender)
        note=cover if original else pds_inquiry_reading.email_request_text(body)
        if re.search(r'\?|\b(?:hold (?:off|this|for)|disputed|duplicate|wrong (?:bill|invoice)|(?:do not|don.t) (?:pay|post|file|process|record)|incorrect)\b',note,re.I):
            raise HTTPException(422,'Check the question or correction in the message before filing.')
    if platform=='sdc' and kind=='Inquiry':
        return atlas_receivable(req,subject,body,sender,direct=direct)
    if kind in ('Statement','Financial statement'):
        if any('original email' in w or 'Additional attachments' in w for w in warnings):
            raise HTTPException(422,'Review the complete original statement attachments.')
        vendor=statement_review.portal(sender,subject,body)
        issuer=(vendor or {}).get('name') or re.sub(r'^(?:fw[d]?:\s*)+','',subject,flags=re.I)[:150]
        rid,created=auto_statement(req,platform,ident,files,issuer)
        return dict(record=rid,created=created,collection='statements')
    if kind not in ('Expense receipt','Supplier bill'):return None
    if warnings:raise HTTPException(422,'Review the original document before filing.')
    readings=[]
    for name,raw in files:
        text,_=read_attachment(name,raw,[])
        if text:readings.append(text)
    if platform=='sdc':
        from app.services import sdc_finance_evidence as evidence
        if evidence.wrong_company('\n'.join((subject,body,*readings))):
            raise HTTPException(422,'Review the company on the original purchase.')
    paired = (platform=='sdc' and not direct and kind=='Expense receipt' and paired_receipt
              and evidence.paired(readings,paired_receipt))
    if len(readings)>1 and not paired:
        raise HTTPException(422,'Compare the attached documents before filing.')
    if any(stop_requested(text) for text in readings):
        raise HTTPException(422,'Check the filing instructions on the original document before posting.')
    attachment = '\n'.join(readings)
    ad = meta_ad_receipts.read(subject, body, sender, attachment, issued_on=issued_on)
    if ad:
        if kind != 'Expense receipt' or (platform == 'sdc' and direct and not meta_ad_receipts.is_sender(sender) and not configured_forward):
            raise HTTPException(422, 'Verify the original Meta sender and expense before filing.')
        if ad.get('auto_reason'):
            raise HTTPException(422, ad['auto_reason'])
        brand, ending, conflict = instrument(ad['payment_method'])
        f = dict(ad, paid=True, card_brand=brand, card_ending=ending, card_conflict=conflict,
                 po_number='', bill_reference='')
        if platform == 'pds':
            _pds_purchase_evidence(kind, '\n'.join((subject, body, attachment)), f)
    else:
        f=financial_fields(kind,subject,body,sender,attachment,platform=platform)
    if platform == 'sdc':
        from app.services.sdc_mail_intake import expense_category
        f['category'] = expense_category('\n'.join((subject, body, *readings)), f.get('category'))
        from app.services.sdc_purchase_mail import prepare_finance
        prepare_finance(req,f,subject,body,sender,readings)
        verified_order=f.get('po_id')
        if paired:
            if (not f.get('bill_reference') or f.get('po_number') or not f['paid']
                    or f['reference'].casefold()!=paired_receipt['reference'].casefold()
                    or sdc_paid_receipts.merchant_key(f['vendor'])!=sdc_paid_receipts.merchant_key(paired_receipt['vendor'])):
                raise HTTPException(422,'Compare the paid invoice and receipt with the original purchase.')
            f['paid_invoice']=f['bill_reference']
    def filing_fields(*keys):
        if platform=='sdc' and f.get('purchase_link'):
            keys+=('purchase_link','po_number')
        return {k:f[k] for k in keys if f.get(k)}
    if kind=='Supplier bill':
        rid,created=auto_bill(req,platform,ident,f,verified_order);collection='bills'
    else:
        if platform=='pds':
            direct=True
            from app.services import pds_receipt_register, pds_supplier_notices
            printed='\n'.join([subject,body,*readings])
            if receipt_ready(f) and not f.get('bill_reference') and not re.search(r'\b(?:invoice|bill)\b',printed,re.I):
                pds_receipt_register.infer_order(req,f,printed)
                if pds_supplier_notices.PO.search(printed) and not f.get('po_id'):
                    raise HTTPException(422,'Verify the printed PO, job and supplier before filing.')
        if direct and (platform=="sdc" or not f.get("po_id")) and (f.get("po_number") or f.get("bill_reference") or re.search(r"\b(?:invoice|bill)\s*(?:#|no\.|number)",subject+" "+body,re.I)):
            raise HTTPException(422,"Review this receipt against the supplier bill.")
        payment=supplier_payment(req,platform,ident,f,direct=direct)
        if payment:
            return dict(record=payment[0],created=payment[1],collection='payments',fields=filing_fields('vendor','date','amount','reference','payment_method'))
        if f.get('po_number') and not f.get('po_id'):
            raise HTTPException(422,'Confirm the PO and whether this receipt settles a supplier bill.')
        original=next(((n,b) for n,b in files if Path(n).suffix.lower() in ('.pdf','.png','.jpg','.jpeg')),('Receipt email.txt',body.encode()))
        rid,created=auto_expense(req,platform,ident,f,original);collection='expenses'
    return dict(record=rid,created=created,collection=collection,fields=filing_fields('vendor','date','reference','category','amount','payment_method'))


def process(req,platform,source,*,recover_meta=False):
    from app.services import sdc_mail_intake as atlas
    from app.routers import pds_moses_center as moses
    with (atlas.database(req) if platform=='sdc' else moses.database(req)) as db:
        db.execute('BEGIN IMMEDIATE')
        if platform=='sdc':
            if recover_meta:
                items = atlas.retry_meta_forwards(req, db)
            else:
                atlas.sdc_paid_receipts.refresh_pending(req,db)
                items=db.execute("SELECT id FROM tickets WHERE (source=? OR substr(source,1,?)=?) AND state='Review' AND json_extract(fields,'$.auto_intake')='pending'",(source,len(source)+1,source+':')).fetchall()
            for item in items:
                row=atlas.ticket(db,item[0]);fields=row['fields']
                files=db.execute('SELECT name,content FROM originals WHERE ticket=? ORDER BY idx',(row['id'],)).fetchall()
                try:
                    if row['kind']=='Expense receipt':
                        conflict = meta_ad_receipts.transaction_conflict(db, row)
                        if conflict:
                            raise HTTPException(409, conflict)
                        historic = meta_ad_receipts.suggestions(db, app=req.app) if fields.get('meta_ad_receipt') else {}
                        for other in db.execute("""SELECT id,fields,kind FROM tickets WHERE id<>? AND (kind='Expense receipt' OR ?)
                            AND state='Review' AND COALESCE(json_extract(fields,'$.auto_intake'),'')!='pending' """,(row['id'], bool(historic))):
                            if other['kind'] != 'Expense receipt' and other['id'] not in historic:
                                continue
                            prior=historic.get(other['id']) or json.loads(other['fields'])
                            same_merchant=meta_ad_receipts.expense_key(fields.get('vendor'))==meta_ad_receipts.expense_key(prior.get('vendor'))
                            same_ref=bool(fields.get('reference') and str(prior.get('reference','')).casefold()==str(fields['reference']).casefold())
                            same_charge=bool(fields.get('date') and fields['date']==prior.get('date') and fields.get('amount') and statement_review.cents(fields['amount'])==statement_review.cents(prior.get('amount')))
                            # Ads can reach the same payment threshold several times on a single day.
                            if (same_charge and not same_ref and fields.get('meta_transaction') and prior.get('meta_transaction')
                                    and fields.get('reference') and prior.get('reference')):
                                continue
                            if fields.get('vendor') and same_merchant and (same_ref or same_charge):
                                fields['related_ticket']=other['id']
                                raise HTTPException(409,'An earlier receipt for this purchase is waiting for review.')
                    paired=fields if len(files)==2 and db.execute(
                        "SELECT 1 FROM tickets WHERE record_id=? AND state='Supporting copy'",(row['id'],)).fetchone() else None
                    result=finance_result(req,platform,row['id'],row['kind'],row['subject'],row['body'],row['sender'],files,row['warnings'],
                                          direct=bool(fields.get('direct_delivery') or fields.get('atlas_forward')),paired_receipt=paired,
                                          issued_on=fields.get('meta_issued_on',''),configured_forward=bool(fields.get('atlas_forward')))
                except HTTPException as exc:
                    if exc.status_code>=500:raise
                    result=None;fields['auto_reason']=str(exc.detail)
                fields['auto_intake']='checked'
                if result:
                    fields.pop('auto_reason',None)
                    snapshot(req,platform,result)
                    fields.update(result.get('fields',{}),auto_filing=result)
                    state='Linked expense' if result['collection']=='expenses' and not result['created'] else 'Filed'
                    db.execute('UPDATE tickets SET state=?,record_id=?,reviewed_by=? WHERE id=?',(state,result['record'],'Atlas',row['id']))
                db.execute('UPDATE tickets SET fields=?,version=version+1 WHERE id=?',(json.dumps(fields),row['id']))
        else:
            raw=db.execute('SELECT data FROM cases WHERE source=?',(source,)).fetchone()
            if not raw:return
            row=json.loads(raw[0])
            if row.get('auto_intake')!='pending' or row['state']!='Review':return
            files=db.execute('SELECT name,content FROM files WHERE case_id=?',(row['id'],)).fetchall()
            try:
                if row.get('payment_confirmation'):
                    from app.services.pds_payment_evidence import link
                    result=link(req,row)
                else:
                    result=finance_result(req,platform,row['id'],row['kind'],row['subject'],row['body'],row['sender'],files,row['warnings'],direct=bool(row.get('evidence_only')),verified_order=row.get('verified_order'))
            except HTTPException as exc:
                if exc.status_code>=500:raise
                result=None;row['auto_reason']=str(exc.detail)
            row['auto_intake']='checked'
            if result:
                snapshot(req,platform,result)
                key={'expenses':'expense_id','bills':'bill_id','statements':'statement_id','payments':'payment_id'}[result['collection']]
                row.update(state='Approved',routing_pending=False,lane='Accounting',auto_filing=result,**{key:result['record']})
                row['history'].append(dict(at=timestamp(),actor='Moses',action=('Filed' if result['created'] else 'Linked existing')+' accounting record'))
            row['version']+=1
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),row['id']))


def record_store(req,platform,collection):
    from app.routers import accounting,accounting_ledger as ledger,document_vault as vault,receipts,workspaces
    if collection in ('bills','payments'):return ledger.LOCK,ledger.path(req,platform,collection)
    if collection=='expenses':
        return (workspaces._lock,sdc_spending.paths(req)[0]) if platform=='sdc' else (receipts._lock,receipts._paths(req)[1])
    return (vault._lock,vault.paths(req,'sdc')[1]) if platform=='sdc' else (accounting._lock,accounting.paths(req)/'statements.json')


def snapshot(req,platform,result):
    if result and result['created']:
        lock,path=record_store(req,platform,result['collection'])
        with lock:
            target=next((r for r in json.loads(path.read_text()) if r.get('id')==result['record']),None)
            if target:result['fingerprint']=fingerprint(target)


def fingerprint(record):
    return sha256(json.dumps(record,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def retract(req,platform,ident,version,actor):
    from app.routers import accounting_ledger as ledger,pds_moses_center as center,receipts
    from app.services import sdc_mail_intake as atlas
    from app.services.file_transaction import atomic_write_text
    with (atlas.database(req) if platform=='sdc' else center.database(req)) as db:
        db.execute('BEGIN IMMEDIATE')
        if platform=='sdc':
            row=atlas.ticket(db,ident);fields=row['fields']
        else:
            stored=db.execute('SELECT data FROM cases WHERE id=?',(ident,)).fetchone()
            if not stored:raise HTTPException(404,'Ticket unavailable.')
            row=fields=json.loads(stored[0])
        result=fields.get('auto_filing')
        if row['version']!=version or not result:raise HTTPException(409,'Refresh the ticket before undoing a filing.')
        if result['created']:
            # A second forward may now point to this record. Preserve that shared record.
            others=(db.execute("SELECT 1 FROM tickets WHERE id!=? AND record_id IN (?,?) LIMIT 1",(ident,result['record'],'workspace:'+result['record'])).fetchone() if platform=='sdc' else
                    db.execute("SELECT 1 FROM cases WHERE id!=? AND (? IN (json_extract(data,'$.expense_id'),json_extract(data,'$.bill_id'),json_extract(data,'$.statement_id'),json_extract(data,'$.payment_id'))) LIMIT 1",(ident,result['record'])).fetchone())
            if others:raise HTTPException(409,'Another ticket uses this record. Review the linked tickets first.')
            collection=result['collection'];lock,path=record_store(req,platform,collection)
            with write_guard(req,platform),lock:
                records=json.loads(path.read_text())
                target=next((r for r in records if r.get('id')==result['record']),None)
                archive=Path(req.app.state.data_dir)/'mail_filing_history'/platform/(ident+'-'+result['record']+'.json')
                if target is None and not archive.exists():raise HTTPException(409,'Review this record in Accounting.')
                if target:
                    if fingerprint(target)!=result.get('fingerprint'):raise HTTPException(409,'This record changed after filing. Review it in Accounting.')
                    if collection=='bills' and float(ledger.bill_balances([target],ledger.load(ledger.path(req,platform,'payments')))[0]['paid_amount']):
                        raise HTTPException(409,'A payment is allocated to this bill.')
                    if collection=='expenses' and platform=='pds':receipts.check_statement_links(req,target,deleting=True)
                    if collection=='statements':
                        if platform=='sdc':
                            current,_,_=sdc_spending.read_sources(req)
                            if any(link['document_id']==target['id'] for r in current for link in sdc_spending.raw_links(r)):
                                raise HTTPException(409,'An expense uses this statement. Review its links in Accounting.')
                        elif any(t.get('matched_receipt_id') for t in target.get('transactions',[])):
                            raise HTTPException(409,'Review the linked receipts before retracting the statement.')
                    atomic_write_text(archive,json.dumps(dict(record=target,at=timestamp(),actor=actor)))
                    atomic_write_text(path,json.dumps([r for r in records if r['id']!=target['id']],indent=2))
        fields.pop('auto_filing')
        fields['auto_reason']='Returned to review by '+actor
        if platform=='sdc':
            fields.pop('purchase_link',None)
            db.execute("UPDATE tickets SET fields=?,state='Review',record_id='',version=version+1,reviewed_by=? WHERE id=?",(json.dumps(fields),actor,ident))
        else:
            row.pop('verified_order',None)
            for key in ('expense_id','bill_id','statement_id','payment_id'):row.pop(key,None)
            row.update(state='Review',routing_pending=False,version=version+1)
            row['history'].append(dict(at=timestamp(),actor=actor,action='Returned accounting filing to review'))
            db.execute('UPDATE cases SET data=? WHERE id=?',(json.dumps(row),ident))
    return {'ok':True}
