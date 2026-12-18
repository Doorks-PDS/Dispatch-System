"""Include saved Amex activity in SDC spending and preserve office corrections."""
from collections import Counter, defaultdict
from hashlib import sha256
import re

from app.services import sdc_payers, sdc_spending as spending, statement_review as review
from app.services.statement_categories import category_key, charge_category


def annotate(rows, documents, people):
    """Materialized office edits and existing expenses take precedence over a statement line."""
    by_amount = defaultdict(list)
    prior = defaultdict(list)
    linked = {}
    for row in rows:
        by_amount[review.cents(row['amount'])].append(row)
        if not row.get('conflict'):
            prior[category_key(row['vendor'])].append(row)
        for link in row['document_links']:
            linked[(link['document_id'],link['document_line_id'])]=row
    appearances = defaultdict(list)
    for doc in documents:
        if doc.get('document_type')!='statement' or doc.get('library_scope','accounting')!='accounting':
            continue
        counts=Counter()
        for i, tx in enumerate((doc.get('extracted') or {}).get('transactions',[])):
            if not isinstance(tx,dict) or tx.get('issuer')!='American Express':
                continue
            value=review.cents(tx.get('amount'))
            reason=review.excluded(tx)
            if not value or not review.day(tx.get('date')) or not review.merchant(tx.get('vendor')):
                continue
            if reason and not (reason=='Credit or deposit' and tx.get('refund')):
                continue
            who=spending.text(tx.get('cardholder'),120)
            last=review.card(tx.get('card_last4'))
            fields=(review.day(tx['date']),review.merchant(tx['vendor']),str(value),last,who.casefold())
            if tx.get('transaction_ref'):
                fields=('ref',last,tx['transaction_ref'],review.day(tx['date']),str(value))
            counts[fields]+=1
            token='amex-'+sha256(repr((*fields,counts[fields])).encode()).hexdigest()[:40]
            link={'document_id':doc['id'],'document_line_id':str(tx.get('line_id') or i+1)}
            appearances[token].append((tx,link))
    claimed=Counter()
    options={}
    for token,group in appearances.items():
        tx=group[0][0]
        candidates=[r for r in by_amount[review.cents(tx['amount'])] if r['record_id']!=token and
                    (review.compatible(tx, review.expense_receipt(r)) or
                     (review.cents(tx['amount'])<0 and r['date']==tx['date'] and review.merchant(r['vendor'])==review.merchant(tx['vendor'])))]
        options[token]=candidates
        claimed.update(r['id'] for r in candidates)
    allocated={}
    for token,group in appearances.items():
        tx,first=group[0]
        links=[link for _,link in group]
        saved=next((linked[(l['document_id'],l['document_line_id'])] for l in links if (l['document_id'],l['document_line_id']) in linked),None)
        if saved is None and options[token]:
            if len(options[token])!=1 or claimed[options[token][0]['id']]!=1:
                for row in options[token]:
                    if 'ambiguous_statement' not in row['issue_codes']:
                        row['issue_codes'].append('ambiguous_statement')
                        row['issues'].append('Multiple possible statement matches. Check the card and receipt reference.')
                continue
            saved=options[token][0]
        if saved is not None:
            allocated[token]=saved
            for link in links:
                if link not in saved['document_links']:saved['document_links'].append(link)
            continue
        who=spending.text(tx.get('cardholder'),120)
        person_id=sdc_payers.NAMES.get(sdc_payers.name_key(who), 'unassigned')
        last=review.card(tx.get('card_last4'))
        history=[r for r in prior[category_key(tx['vendor'])] if r['date'] and r['date'] <= review.day(tx['date'])]
        classifications={r['expense_scope'] for r in history if last and review.card(r['payment_method'])==last and r['expense_scope'] in ('business','personal')}
        category=charge_category(tx,history)
        scope=next(iter(classifications)) if len(classifications)==1 else 'unclassified'
        if not classifications and (str(tx.get('category') or '').casefold()=='business services-advertising services' or
                                    re.match(r'^openai(?:\W|$)',str(tx.get('vendor') or ''),re.I)):
            scope='business'
        raw=dict(id=token,date=tx['date'],amount=tx['amount'],vendor=tx['vendor'],category=category,
                 description=tx['vendor'],payment_method='Amex'+(' ending '+last if last else ''),
                 notes=('Statement cardholder: '+who) if who else '',person_id=person_id,
                 expense_scope=scope,
                 document_links=links,**first,authorization_status='Pending Authorization')
        item=spending.normalized(raw,'workspace','expenses',0,people)
        item['statement_charge']=True
        if item['expense_scope']=='unclassified':
            item['issues'].append('Review business or personal use.')
            item['issue_codes'].append('unclassified')
        if item['category']=='Uncategorized':
            item['issues'].append('Choose an expense category.')
            item['issue_codes'].append('missing_category')
        rows.append(item)
        allocated[token]=item

    # Pair receipt uploads in either order. A receipt or charge claimed twice needs office review.
    receipts=defaultdict(list)
    for d in documents:
        if d.get('document_type')!='receipt' or d.get('library_scope','accounting')!='accounting' or (d['id'],'') in linked:
            continue
        facts=d.get('extracted') or {}
        if str(facts.get('currency') or 'USD').upper()!='USD' or facts.get('split_tender') or facts.get('card_brand','').lower() in ('cash','visa','mastercard','discover'):continue
        receipts[review.cents(facts.get('amount'))].append((d['id'],dict(vendor=d.get('vendor') or facts.get('vendor'),
            date=d.get('document_date') or facts.get('document_date'),amount=facts.get('amount'),card_last4=facts.get('card_last4'),receipt_number=d.get('document_number'))))
    choices={};claims=Counter()
    for token,row in allocated.items():
        tx=appearances[token][0][0]
        if any((link['document_id'],'') in linked and not link['document_line_id'] and
               any(d['id']==link['document_id'] and d.get('document_type')=='receipt' for d in documents) for link in row['document_links']):
            continue
        ids=[rid for rid,r in receipts[review.cents(tx['amount'])] if review.compatible(tx,r)]
        choices[token]=ids
        claims.update(ids)
    for token,ids in choices.items():
        if len(ids)==1 and claims[ids[0]]==1:
            allocated[token]['document_links'].append({'document_id':ids[0],'document_line_id':''})
